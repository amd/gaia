# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""
CodeIndexSDK — semantic code search over source-code repositories.

Reuses GAIA's Lemonade Server embedding infrastructure (AMD NPU/GPU accelerated)
and exact (brute-force) vector search.
"""

import fnmatch
import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from gaia.llm.lemonade_client import DEFAULT_EMBEDDING_MODEL, LemonadeClientError
from gaia.llm.lemonade_launcher import describe_client_hint, describe_start_hint
from gaia.logger import get_logger
from gaia.security import PathValidator, is_credential_file_name
from gaia.tool_cancellation import raise_if_cancelled
from gaia.utils.hashing import sha256_file as _file_sha256
from gaia.utils.vector_index import METRIC_L2, FlatIndex, read_faiss_flat_index


def _missing_deps_msg() -> str:
    from gaia.agents.install_hints import missing_extra_hint

    return f"code_index dependencies missing. {missing_extra_hint('rag')}"


def _check_dependencies() -> None:
    """Fail before embedding when the code-index runtime is incomplete."""
    try:
        import numpy  # noqa: F401  # pylint: disable=unused-import
    except ImportError as exc:
        raise ImportError(_missing_deps_msg()) from exc


# ---------------------------------------------------------------------------
# Configuration and response dataclasses
# ---------------------------------------------------------------------------

# Exact filenames (matched against the full filename, case-insensitive)
_SENSITIVE_EXACT = {
    ".env",
    ".htpasswd",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
}

# Prefixes that mark a file as sensitive (e.g. .env.local, .env.production)
_SENSITIVE_PREFIXES = (".env.",)

# Extensions that are always sensitive
_SENSITIVE_EXTENSIONS = {".pem", ".key", ".pfx", ".p12", ".jks", ".keystore"}


def _is_sensitive_file(filename: str) -> bool:
    """Return True if *filename* matches a sensitive file pattern.

    Covers every name and extension the file tools refuse to read
    (:func:`gaia.security.is_credential_file_name`), plus the ``.env.*``
    family and key stores.
    """
    name = filename.lower()
    if name in _SENSITIVE_EXACT or is_credential_file_name(name):
        return True
    if any(name.startswith(p) for p in _SENSITIVE_PREFIXES):
        return True
    ext = os.path.splitext(name)[1]
    return ext in _SENSITIVE_EXTENSIONS


def _gitignored(rel_path: str, is_dir: bool, patterns: List[str]) -> bool:
    """Whether *rel_path* (POSIX, repo-relative) matches a ``.gitignore`` pattern.

    Covers the common subset: ``dir/`` matches directories only, a leading or
    inner ``/`` anchors the pattern to the repo root, anything else matches the
    basename at any depth. Negation (``!``) is not supported and is skipped.
    """
    name = rel_path.rsplit("/", 1)[-1]
    for pattern in patterns:
        if pattern.startswith("!"):
            continue
        dir_only = pattern.endswith("/")
        core = pattern.rstrip("/")
        anchored = "/" in core
        core = core.lstrip("/")
        if not core or (dir_only and not is_dir):
            continue
        if fnmatch.fnmatch(rel_path if anchored else name, core):
            return True
    return False


@dataclass
class CodeIndexConfig:
    """Configuration for CodeIndexSDK."""

    repo_path: str
    max_files: int = 5000
    #: Ceiling on directory entries the discovery walk may enumerate (counted
    #: after pruning). max_files caps what gets INDEXED; without this, walking
    #: a huge non-repo root could burn the whole tool timeout just listing.
    max_walk_entries: int = 200_000
    max_file_size_mb: float = 1
    chunk_overlap: int = 50
    embedding_model: str = DEFAULT_EMBEDDING_MODEL
    cache_dir: str = "~/.gaia/code_index"
    embedding_base_url: Optional[str] = None


@dataclass
class CodeChunk:
    """A semantic chunk of source code."""

    content: str
    file_path: str
    language: str
    start_line: int
    end_line: int
    symbol_name: Optional[str] = None
    symbol_type: Optional[str] = None
    docstring: Optional[str] = None
    imports: List[str] = field(default_factory=list)


@dataclass
class SearchResult:
    """A single search result."""

    chunk: CodeChunk
    score: float
    result_type: str  # "code"


@dataclass
class IndexResult:
    """Result of indexing a repository."""

    files_indexed: int
    chunks_created: int
    duration_seconds: float
    #: Chunks whose embedding failed and were left out of the index. Their
    #: files are also left un-hashed so the next index retries them.
    chunks_dropped: int = 0


# ---------------------------------------------------------------------------
# Cache metadata schema version — bump when structure changes
# ---------------------------------------------------------------------------

# v2: chunk splitting moved to the embed window (parsers._MAX_CHUNK_CHARS)
# with per-part line ranges. Old caches hold ~20K-char chunks that are ~94%
# unembedded; reusing them would keep that content unsearchable forever, so
# the version bump forces a one-time full re-index.
_CACHE_VERSION = 2

#: The vectors, one float32 row per chunk in metadata order (``.npy`` format).
INDEX_FILE = "index.npy"
#: What GAIA wrote before it dropped faiss; converted to ``INDEX_FILE`` on load.
LEGACY_FAISS_INDEX_FILE = "index.faiss"

# Tries, and the pause between them, for a batch the embedder answers with no
# vectors while it is still loading. The same as RAG's EMBED_WARMUP_* values.
_EMBED_WARMUP_ATTEMPTS = 3
_EMBED_WARMUP_PAUSE_S = 2


class CodeIndexCacheError(RuntimeError):
    """The on-disk index and its metadata do not belong together."""


class _LegacyIndexConverted(RuntimeError):
    """index.faiss vanished mid-read because another process converted it."""


# ---------------------------------------------------------------------------
# CodeIndexSDK
# ---------------------------------------------------------------------------


class CodeIndexSDK:
    """
    Semantic code search over source-code repositories.

    Uses Lemonade Server (AMD NPU/GPU) for hardware-accelerated embeddings
    and an exact L2 index (:class:`~gaia.utils.vector_index.FlatIndex`).

    Cache layout (in ``~/.gaia/code_index/<repo_hash>/``):
    - ``metadata.json``  — chunk metadata + file hashes + model version
    - ``index.npy``      — the chunk vectors

    Both files are written atomically (temp → rename). An ``index.faiss`` left
    by an older GAIA is converted to ``index.npy`` on first load, without
    re-embedding.
    """

    def __init__(self, config: CodeIndexConfig):
        self.config = config
        self.log = get_logger(f"{__name__}.{self.__class__.__name__}")

        # Validate repo path
        repo = Path(config.repo_path).resolve()
        if not repo.exists():
            raise ValueError(f"repo_path does not exist: {config.repo_path}")
        if not repo.is_dir():
            raise ValueError(f"repo_path is not a directory: {config.repo_path}")
        self._repo_root = repo

        self._path_validator = PathValidator(allowed_paths=[str(self._repo_root)])

        # Cache directory
        self._cache_dir = Path(config.cache_dir).expanduser() / self._repo_hash()
        self._meta_path = self._cache_dir / "metadata.json"
        self._index_path = self._cache_dir / INDEX_FILE
        self._legacy_index_path = self._cache_dir / LEGACY_FAISS_INDEX_FILE

        # Lazy-loaded state
        self._vector_index = None
        self._metadata: Optional[Dict[str, Any]] = None
        self._embedder = None
        self._llm_client = None
        #: Chunks embedded so far by the running index build, of how many.
        self.progress: Dict[str, int] = {"embedded": 0, "to_embed": 0}

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def index_repository(self) -> IndexResult:
        """
        Index the repository: discover files, parse, embed, build the index,
        persist atomically.
        """
        self.progress = {"embedded": 0, "to_embed": 0}
        start = time.time()

        self.log.info(f"Indexing repository: {self._repo_root}")

        # Fail before the embedding pass, not after it at index construction.
        _check_dependencies()

        # Load existing metadata (for incremental indexing)
        existing_meta = self._load_metadata()
        existing_file_hashes = {}
        existing_chunks = []
        if existing_meta and existing_meta.get("version") == _CACHE_VERSION:
            if existing_meta.get("embedding_model") == self.config.embedding_model:
                existing_file_hashes = existing_meta.get("file_hashes", {})
                existing_chunks = [
                    self._dict_to_chunk(c) for c in existing_meta.get("chunks", [])
                ]

        # Discover source files
        source_files, discovery_truncated = self._discover_files()
        self.log.info(f"Discovered {len(source_files)} source files")

        # Lazy import parsers
        from gaia.code_index.parsers import chunk_code_file

        # Parse files — incremental: skip unchanged
        reused_chunks: List[CodeChunk] = []
        new_chunks: List[CodeChunk] = []
        new_file_hashes: Dict[str, str] = {}
        files_indexed = 0
        unreadable_files = []

        for file_path in source_files:
            # A build the agent stopped waiting for must stop, not race the
            # next one for the same embedder (#2600). Nothing is persisted yet.
            raise_if_cancelled()
            rel_path = str(Path(file_path).relative_to(self._repo_root))
            try:
                content = self._read_file_safe(file_path)
            except OSError as error:
                unreadable_files.append(f"{rel_path}: {error}")
                self.log.warning(f"Could not read {rel_path}: {error}")
                continue
            if content is None:
                continue

            file_hash = hashlib.sha256(
                content.encode("utf-8", errors="replace")
            ).hexdigest()
            new_file_hashes[rel_path] = file_hash

            if existing_file_hashes.get(rel_path) == file_hash:
                # File unchanged — reuse existing chunks (and their embeddings)
                reused = [
                    c
                    for c in existing_chunks
                    if isinstance(c, CodeChunk) and c.file_path == rel_path
                ]
                reused_chunks.extend(reused)
                continue

            # Parse changed/new file — honor the configured size cap, not the
            # parser's hardcoded 1MB default (discovery already filtered by
            # config, so a caller who raised max_file_size_mb shouldn't have
            # the parser silently re-reject the same files it let through).
            parsed = chunk_code_file(
                rel_path, content, max_size_mb=self.config.max_file_size_mb
            )
            new_chunks.extend(parsed)
            files_indexed += 1

        all_chunks = reused_chunks + new_chunks
        if not all_chunks:
            if unreadable_files:
                raise RuntimeError(
                    "Cannot confirm an empty code index: source files could not "
                    "be read. The previous index was retained. Check "
                    f"permissions and retry: {', '.join(unreadable_files[:5])}"
                )
            if discovery_truncated:
                raise RuntimeError(
                    "Cannot confirm an empty code index: discovery reached its "
                    "scan limit. The previous index was retained. Raise "
                    "max_walk_entries or max_files, or narrow repo_path, and retry."
                )
            self.clear_index()
            self.log.warning("No chunks to index")
            return IndexResult(
                files_indexed=0,
                chunks_created=0,
                duration_seconds=time.time() - start,
            )

        try:
            import numpy as np
        except ImportError as e:
            raise ImportError(_missing_deps_msg()) from e

        # Reuse existing embeddings for unchanged chunks. Matching is keyed on
        # (file_path, start_line, content) with each cache row consumed at
        # most once — an oversized chunk split into parts gives every part
        # the SAME (file_path, start_line), so a position-only match handed
        # parts 2..N part 1's embedding. Matching is per-chunk: a chunk that
        # misses the cache is re-embedded on its own instead of discarding
        # reuse for every other chunk in the repo, and the keyed map makes
        # the scan O(n) instead of O(reused x existing).
        reused_embeddings = None
        matched_chunks: List[CodeChunk] = []
        missed_chunks: List[CodeChunk] = [
            c for c in reused_chunks if isinstance(c, CodeChunk)
        ]
        if reused_chunks and existing_meta:
            existing_chunk_dicts = existing_meta.get("chunks", [])
            rows_by_key: Dict[tuple, List[int]] = {}
            for i, cd in enumerate(existing_chunk_dicts):
                if cd.get("chunk_type") == "code":
                    key = (cd.get("file_path"), cd.get("start_line"), cd.get("content"))
                    rows_by_key.setdefault(key, []).append(i)

            reused_indices: List[int] = []
            missed_chunks = []
            for rc in reused_chunks:
                if not isinstance(rc, CodeChunk):
                    continue
                rows = rows_by_key.get((rc.file_path, rc.start_line, rc.content))
                if rows:
                    reused_indices.append(rows.pop(0))
                    matched_chunks.append(rc)
                else:
                    missed_chunks.append(rc)

            if missed_chunks:
                self.log.warning(
                    f"{len(missed_chunks)}/{len(reused_chunks)} unchanged "
                    "chunks missed the embedding cache — re-embedding only "
                    "those"
                )
            try:
                cache_loaded = bool(reused_indices) and self._ensure_index_loaded()
            except CodeIndexCacheError as e:
                # Rebuilding is the remedy; the unchanged chunks re-embed below.
                self.log.warning(f"Not reusing embeddings: {e}")
                cache_loaded = False
            if cache_loaded:
                try:
                    reused_embeddings = np.array(
                        [self._vector_index.reconstruct(i) for i in reused_indices],
                        dtype=np.float32,
                    )
                except IndexError as e:
                    # A stale chunk-id map: the cache lost sync with the index,
                    # so log and re-embed from scratch.
                    self.log.warning(
                        f"Could not reuse embeddings (cache desync, will re-embed): {e}"
                    )
                    reused_embeddings = None
        if reused_embeddings is None:
            # No index to reconstruct from (or it desynced): every unchanged
            # chunk goes through the re-embed path.
            matched_chunks = []
            missed_chunks = [c for c in reused_chunks if isinstance(c, CodeChunk)]

        # Embed only new/changed chunks
        chunks_to_embed = new_chunks
        if chunks_to_embed:
            self.log.info(
                f"Embedding {len(chunks_to_embed)} new chunks "
                f"(reusing {len(reused_chunks)} unchanged)..."
            )
            texts = [self._chunk_to_embed_text(c) for c in chunks_to_embed]
            new_embeddings, valid_new_chunks = self._encode_texts_with_sync(
                texts, chunks_to_embed
            )
        else:
            self.log.info(
                f"All {len(reused_chunks)} chunks unchanged, reusing embeddings"
            )
            new_embeddings = np.array([], dtype=np.float32).reshape(0, 0)
            valid_new_chunks = []

        # Combine reused + new embeddings
        valid_chunks = []
        embedding_parts = []
        if reused_embeddings is not None and reused_embeddings.size > 0:
            valid_chunks.extend(matched_chunks)
            embedding_parts.append(reused_embeddings)
        if missed_chunks:
            self.log.info(
                f"Re-embedding {len(missed_chunks)} unchanged chunk(s) the "
                "cache could not supply"
            )
            texts = [self._chunk_to_embed_text(c) for c in missed_chunks]
            reused_emb, valid_reused = self._encode_texts_with_sync(
                texts, missed_chunks
            )
            if valid_reused:
                valid_chunks.extend(valid_reused)
                embedding_parts.append(reused_emb)

        if valid_new_chunks:
            valid_chunks.extend(valid_new_chunks)
            embedding_parts.append(new_embeddings)

        if not valid_chunks:
            # All embeddings failed AND there were chunks to embed. We already
            # checked `if not all_chunks: return IndexResult(0, 0, …)` above
            # for the empty-repo case, so reaching here means the embedding
            # backend is broken. Returning IndexResult(0) here would lie —
            # the caller can't tell empty-repo from Lemonade-down. Fail loudly.
            raise RuntimeError(
                f"Indexing aborted: all embedding calls failed for "
                f"{len(new_chunks) + len(reused_chunks)} chunks. "
                "Check that Lemonade Server is reachable and that "
                f"{self.config.embedding_model!r} is loaded. "
                f"{describe_client_hint('load', self.config.embedding_model).instruction}"
            )

        # Embedding raises rather than dropping a chunk, so this is now a guard;
        # chunks_dropped stays in IndexResult for the callers that report it.
        # A file that lost even one chunk to a failed embedding must NOT have
        # its hash recorded: the hash marks it "indexed", every later run
        # would skip it as unchanged, and the missing chunks would stay
        # unsearchable until someone wiped the cache. Un-hashed, the next
        # index re-parses and re-embeds it.
        from collections import Counter

        wanted = Counter(c.file_path for c in all_chunks if isinstance(c, CodeChunk))
        kept = Counter(c.file_path for c in valid_chunks if isinstance(c, CodeChunk))
        incomplete = sorted(p for p, n in wanted.items() if kept.get(p, 0) != n)
        chunks_dropped = sum(wanted.values()) - sum(kept.values())
        if incomplete:
            self.log.warning(
                f"{chunks_dropped} chunk(s) across {len(incomplete)} file(s) "
                f"lost their embeddings and were left out of the index; those "
                f"files stay un-hashed so the next index_codebase retries "
                f"them: {', '.join(incomplete[:5])}"
                + ("…" if len(incomplete) > 5 else "")
            )
            for rel in incomplete:
                new_file_hashes.pop(rel, None)

        embeddings = np.concatenate(embedding_parts, axis=0)
        index = self._build_flat_index(embeddings)

        # Persist atomically
        meta = {
            "version": _CACHE_VERSION,
            "embedding_model": self.config.embedding_model,
            "embedding_dim": embeddings.shape[1],
            "file_hashes": new_file_hashes,
            "chunks": [self._chunk_to_dict(c) for c in valid_chunks],
            "created_at": time.time(),
        }
        self._save_atomic(index, meta)

        # Update in-memory state
        self._vector_index = index
        self._metadata = meta

        duration = time.time() - start
        code_chunks = sum(1 for c in valid_chunks if isinstance(c, CodeChunk))
        self.log.info(f"Indexed {code_chunks} code chunks in {duration:.1f}s")

        return IndexResult(
            files_indexed=files_indexed,
            chunks_created=len(valid_chunks),
            duration_seconds=duration,
            chunks_dropped=chunks_dropped,
        )

    def search(
        self,
        query: str,
        scope: str = "all",
        top_k: int = 10,
    ) -> List[SearchResult]:
        """
        Semantic search over indexed code.

        Args:
            query: Natural language or code query.
            scope: "all" | "code" (retained for forward compatibility).
            top_k: Maximum results to return.

        Returns:
            List of SearchResult ordered by descending relevance.
        """
        if not self._ensure_index_loaded():
            return []

        # Verify embedding model matches index. Mixing query embeddings from
        # one model against an index built with another silently returns
        # garbage rankings — fail loudly instead of returning [].
        meta = self._metadata or {}
        indexed_model = meta.get("embedding_model", "")
        if indexed_model and indexed_model != self.config.embedding_model:
            raise ValueError(
                f"Embedding-model mismatch: index built with "
                f"{indexed_model!r}, current config is "
                f"{self.config.embedding_model!r}. Re-run "
                "`index_repository()` (or `clear_index()` first) to rebuild "
                "with the new model."
            )

        # Encode query — surface failures so callers can distinguish
        # "Lemonade down" from "no matches found".
        self._load_embedder()
        try:
            query_emb = self._encode_texts([query])
        except (RuntimeError, ConnectionError, TimeoutError, LemonadeClientError) as e:
            raise RuntimeError(
                f"Query encoding failed against "
                f"{self.config.embedding_model!r}: {e}. "
                "Verify Lemonade Server is reachable and the embedding "
                "model is loaded."
            ) from e

        if query_emb.size == 0:
            return []

        try:
            import numpy as np
        except ImportError as e:
            raise ImportError(_missing_deps_msg()) from e

        query_vec = query_emb[0:1].astype(np.float32)

        ntotal = self._vector_index.ntotal
        if ntotal == 0:
            return []

        fetch_k = min(top_k, ntotal)
        distances, indices = self._vector_index.search(query_vec, fetch_k)

        chunks = [self._dict_to_chunk(c) for c in meta.get("chunks", [])]
        results = []
        for dist, idx in zip(distances[0], indices[0]):
            if idx < 0 or idx >= len(chunks):
                continue
            chunk = chunks[idx]
            if scope not in ("all", "code"):
                continue
            # An index built before a name was excluded must not return it.
            if _is_sensitive_file(os.path.basename(chunk.file_path or "")):
                continue
            # Convert L2 distance to a similarity score in [0, 1]
            score = float(1.0 / (1.0 + dist))
            results.append(SearchResult(chunk=chunk, score=score, result_type="code"))
            if len(results) >= top_k:
                break

        return results

    def is_indexed(self) -> bool:
        """Is a usable index on disk for this repository?

        Presence only — it does not read the metadata, and so does not detect a
        cache written by an older ``_CACHE_VERSION`` (which ``index_repository``
        rebuilds anyway). Callers that need the version or the chunk counts want
        :meth:`get_status`, which parses the whole metadata file: on a large
        repo that is tens of megabytes of JSON, far too much to spend on
        "is there an index?".
        """
        return self._meta_path.exists() and self._index_file_present()

    def get_status(self) -> Dict[str, Any]:
        """Return index statistics; "indexed" means loadable and consistent."""
        try:
            loaded = self._ensure_index_loaded()
        except RuntimeError as e:
            return {
                "indexed": False,
                "repo_path": str(self._repo_root),
                "error": str(e),
                "cache_path": str(self._cache_dir),
            }
        if not loaded:
            return {"indexed": False, "repo_path": str(self._repo_root)}
        meta = self._metadata

        chunks = meta.get("chunks", [])
        code_count = sum(1 for c in chunks if c.get("chunk_type") == "code")

        return {
            "indexed": True,
            "repo_path": str(self._repo_root),
            "embedding_model": meta.get("embedding_model"),
            "total_chunks": len(chunks),
            "code_chunks": code_count,
            "files_tracked": len(meta.get("file_hashes", {})),
            "created_at": meta.get("created_at"),
            "cache_path": str(self._cache_dir),
        }

    def clear_index(self):
        """Remove the cached index for this repository."""
        import shutil

        if self._cache_dir.exists():
            shutil.rmtree(self._cache_dir)
            self.log.info(f"Cleared index at {self._cache_dir}")

        self._vector_index = None
        self._metadata = None

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _repo_hash(self) -> str:
        """SHA-256 of the resolved repo path — used as cache subdirectory."""
        return hashlib.sha256(str(self._repo_root).encode()).hexdigest()[:16]

    def _discover_files(self) -> Tuple[List[str], bool]:
        """
        Walk the repository, respecting .gitignore patterns and size/binary limits.
        Returns absolute file paths and whether a scan limit stopped the walk.
        """
        # Read .gitignore patterns
        ignore_patterns = self._read_gitignore_patterns()

        # Common directories to always skip
        always_skip = {
            ".git",
            ".hg",
            ".svn",
            "node_modules",
            "__pycache__",
            ".venv",
            "venv",
            "env",
            "dist",
            "build",
            ".tox",
            ".eggs",
            ".pytest_cache",
            ".mypy_cache",
            ".ruff_cache",
        }

        # Supported code extensions
        code_extensions = {
            ".py",
            ".pyw",
            ".js",
            ".jsx",
            ".ts",
            ".tsx",
            ".go",
            ".rs",
            ".java",
            ".c",
            ".h",
            ".cpp",
            ".hpp",
            ".v",
            ".vh",
            ".sv",
            ".svh",
            ".vhd",
            ".vhdl",
            ".cs",
            ".rb",
            ".php",
            ".swift",
            ".kt",
            ".scala",
            ".sh",
            ".bash",
            ".zsh",
            ".fish",
            ".yaml",
            ".yml",
            ".toml",
            ".json",
            ".md",
            ".mdx",
            ".txt",
            ".rst",
        }

        result = []
        max_size_bytes = int(self.config.max_file_size_mb * 1024 * 1024)

        # Bound the WALK, not just the result list: max_files caps how many
        # files are indexed, but enumerating a huge non-repo root (a home
        # directory, a whole drive) could burn the entire tool timeout just
        # listing entries. A cap, not an error — a legitimate repo with a
        # giant assets/ subtree indexes what was found, exactly like the
        # max_files cap below, and the truncation is logged loudly.
        entries_seen = 0
        truncated = False

        def fail_discovery(error: OSError) -> None:
            # An incomplete scan cannot establish that the index is empty.
            raise RuntimeError(
                f"Code index scan of {self._repo_root} failed: {error}. "
                "The previous index was retained. Check that the repository "
                "is available and readable, then retry."
            ) from error

        for root, dirs, files in os.walk(str(self._repo_root), onerror=fail_discovery):
            rel_root = Path(root).relative_to(self._repo_root)

            # Filter out skipped directories in-place
            dirs[:] = [
                d
                for d in dirs
                if d not in always_skip
                and not d.endswith(".egg-info")
                and not d.startswith(".")
                and not _gitignored((rel_root / d).as_posix(), True, ignore_patterns)
            ]

            # Counted AFTER pruning, so node_modules/.git and gitignored
            # trees cost nothing against the budget. Checked at the END of
            # the loop body (files from this directory are kept), so one
            # directory can overshoot by its own listing — which os.walk
            # already paid for — but partial results always survive.
            entries_seen += len(dirs) + len(files)

            if len(result) >= self.config.max_files:
                truncated = True
                break

            for fname in files:

                abs_path = os.path.join(root, fname)
                rel_path = str(rel_root / fname)

                # Check extension
                ext = Path(fname).suffix.lower()
                if ext not in code_extensions:
                    continue

                # Check sensitive file patterns
                if _is_sensitive_file(fname):
                    self.log.debug(f"Skipping sensitive file: {rel_path}")
                    continue

                # A link that leads out of the repository is not the repo's file.
                if os.path.islink(abs_path) and not self._inside_repo(abs_path):
                    self.log.debug(f"Skipping link out of the repository: {rel_path}")
                    continue

                # Check gitignore patterns
                if _gitignored((rel_root / fname).as_posix(), False, ignore_patterns):
                    continue

                # Check size
                try:
                    size = os.path.getsize(abs_path)
                except FileNotFoundError:
                    # Vanished files and dangling symlinks are genuinely absent.
                    continue
                except OSError as error:
                    fail_discovery(error)
                if size > max_size_bytes:
                    self.log.debug(f"Skipping large file ({size} bytes): {rel_path}")
                    continue

                result.append(abs_path)

            if entries_seen > self.config.max_walk_entries:
                truncated = True
                self.log.warning(
                    f"discovery stopped after {entries_seen} directory "
                    f"entries under {self._repo_root} (max_walk_entries="
                    f"{self.config.max_walk_entries}) — indexing the "
                    f"{len(result)} files found so far. If this is a code "
                    "repository, raise max_walk_entries; if not, point "
                    "repo_path at the repository root."
                )
                break

        return result, truncated

    def _read_gitignore_patterns(self) -> List[str]:
        """Read .gitignore patterns from repo root."""
        gitignore = self._repo_root / ".gitignore"
        patterns = []
        if gitignore.exists():
            try:
                text = gitignore.read_text(encoding="utf-8", errors="replace")
            except OSError as error:
                # Indexing without it would embed files the repo marks ignored.
                raise RuntimeError(
                    f"Could not read {gitignore}: {error}. Fix its permissions "
                    "and retry; the code index will not scan without it."
                ) from error
            for line in text.splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    patterns.append(line)
        return patterns

    def _inside_repo(self, path: str) -> bool:
        """Whether *path*, links followed, is in the repository being indexed."""
        real = Path(os.path.realpath(path))
        return real == self._repo_root or self._repo_root in real.parents

    def _read_file_safe(self, file_path: str) -> Optional[str]:
        """Read text; return None for absent/policy-skipped files, raise I/O errors."""
        # Validate the path is within the repo root
        if not self._path_validator.is_path_allowed(file_path, prompt_user=False):
            self.log.warning(f"Path outside allowed scope: {file_path}")
            return None
        # Checked again at read time: a link can be swapped after discovery.
        if not self._inside_repo(file_path):
            self.log.warning(f"Skipping link out of the repository: {file_path}")
            return None
        if _is_sensitive_file(Path(os.path.realpath(file_path)).name):
            self.log.warning(f"Skipping sensitive file: {file_path}")
            return None

        try:
            with open(file_path, "rb") as f:
                raw = f.read(8192)
            if b"\x00" in raw:
                return None  # Binary file
            # Try UTF-8 first, then latin-1 fallback
            try:
                return Path(file_path).read_text(encoding="utf-8")
            except UnicodeDecodeError:
                return Path(file_path).read_text(encoding="latin-1")
        except FileNotFoundError:
            return None

    def _chunk_to_embed_text(self, chunk: CodeChunk) -> str:
        """Extract the text to embed (first MAX_EMBED_CHARS chars for search)."""
        from gaia.code_index.parsers import MAX_EMBED_CHARS

        prefix = ""
        if chunk.symbol_name:
            prefix = f"{chunk.symbol_type or 'symbol'}: {chunk.symbol_name}\n"
        return (prefix + chunk.content)[:MAX_EMBED_CHARS]

    def _load_embedder(self):
        """Load the Lemonade embedding model if not already loaded.

        Uses an additive load (no unload) since Lemonade Server supports multiple
        models simultaneously. Checks the health endpoint's ``all_models_loaded``
        list (actually running models) rather than ``/v1/models`` (which only lists
        downloaded models) to decide whether a ``load_model`` call is needed.

        The ``--split-mode none`` flag is required for multi-GPU ROCm systems where
        the embedding model's MoE kernels may crash on secondary GPU devices.
        """
        if self._embedder is not None:
            return

        from gaia.llm.lemonade_client import MODELS, LemonadeClient

        if self._llm_client is None:
            kwargs = {}
            if self.config.embedding_base_url:
                kwargs["base_url"] = self.config.embedding_base_url
            self._llm_client = LemonadeClient(**kwargs)

        try:
            # Register + download custom (``user.``) embedders on first use —
            # they aren't Lemonade built-ins and need checkpoint + recipe + the
            # embedding label to install (built-ins are pulled by name at load).
            mr = next(
                (
                    m
                    for m in MODELS.values()
                    if m.model_id == self.config.embedding_model
                ),
                None,
            )
            if mr and self.config.embedding_model.startswith("user."):
                self._llm_client.ensure_model_downloaded(
                    self.config.embedding_model,
                    checkpoint=mr.checkpoint,
                    recipe=mr.recipe,
                    embedding=mr.embedding,
                )

            # Use health endpoint to check actually running models, not just
            # downloaded ones (list_models/get_status returns all downloaded).
            health = self._llm_client.health_check()
            running = [m.get("id", "") for m in health.get("all_models_loaded", [])]
            if self.config.embedding_model not in running:
                self._llm_client.load_model(
                    self.config.embedding_model,
                    llamacpp_args="--ubatch-size 2048 --split-mode none",
                )
        except (ConnectionError, TimeoutError, RuntimeError, LemonadeClientError) as e:
            # Re-raise with an actionable hint. Swallowing this caused
            # opaque downstream encode failures — surface the root cause
            # so the caller knows whether Lemonade is down vs. the model
            # name is wrong vs. some other transport issue.
            raise RuntimeError(
                f"Could not load embedding model "
                f"{self.config.embedding_model!r}: {e}. "
                f"Verify Lemonade Server is running "
                f"({describe_start_hint().instruction}) and that the model is "
                f"downloaded "
                f"({describe_client_hint('pull', self.config.embedding_model).instruction})."
            ) from e

        self._embedder = self._llm_client

    def _embed_batch_call(self, batch: List[str]) -> List[list]:
        """One HTTP call to the embeddings endpoint. Raises on transport failure."""
        # Document indexing reloads the shared embedder; wait that out.
        from gaia.rag.sdk import _EMBEDDER_SWAP

        with _EMBEDDER_SWAP.request():
            response = self._embedder.embeddings(
                batch, model=self.config.embedding_model, timeout=180
            )
        return [item.get("embedding", []) for item in (response or {}).get("data", [])]

    def _embed_batch(self, batch: List[str]) -> List[list]:
        """One embeddings call for *batch*: a vector for every text, or an error.

        The only repeat is a short wait while the model is still loading
        (no vectors at all, no error), as RAG does. A failed call or a short
        batch is raised at once: sending it again won't fix a dead backend
        or a wrong model name.
        """
        model = self.config.embedding_model
        attempt = 1
        while True:
            try:
                vectors = self._embed_batch_call(batch)
            except Exception as e:  # noqa: BLE001 — re-raised with the remedy
                reason = str(e).rstrip(". ") or type(e).__name__
                raise RuntimeError(
                    f"Embedding a batch of {len(batch)} chunk(s) with {model!r} "
                    f"failed: {reason}. Check that Lemonade Server is reachable "
                    f"and that {model!r} is loaded. "
                    f"{describe_client_hint('load', model).instruction}"
                ) from e
            if not any(vectors) and attempt < _EMBED_WARMUP_ATTEMPTS:
                attempt += 1
                self.log.warning(
                    f"No embeddings back from {model!r}: it is still loading; "
                    f"try {attempt}/{_EMBED_WARMUP_ATTEMPTS} in "
                    f"{_EMBED_WARMUP_PAUSE_S}s."
                )
                time.sleep(_EMBED_WARMUP_PAUSE_S)
                continue
            if len(vectors) != len(batch) or not all(vectors):
                got = sum(1 for v in vectors if v)
                raise RuntimeError(
                    f"Embedding backend returned {got}/{len(batch)} vectors from "
                    f"{model!r}. Verify Lemonade Server is reachable and the "
                    "model is fully loaded, then index again. No partial batch "
                    "was kept."
                )
            return vectors

    def _encode_texts(self, texts: List[str]):
        """Encode texts using Lemonade embeddings. Returns numpy array.

        Raises RuntimeError when a batch can't be embedded, so search() never
        mistakes a dead backend for "no matches".
        """
        import numpy as np

        self._load_embedder()

        from gaia.code_index.parsers import MAX_EMBED_CHARS

        BATCH_SIZE = 25
        safe_texts = [t[:MAX_EMBED_CHARS] for t in texts]

        all_embeddings: List[list] = []
        for batch_start in range(0, len(safe_texts), BATCH_SIZE):
            raise_if_cancelled()
            batch = safe_texts[batch_start : batch_start + BATCH_SIZE]
            all_embeddings.extend(self._embed_batch(batch))

        return np.array(all_embeddings, dtype=np.float32)

    def _encode_texts_with_sync(self, texts: List[str], chunks: List):
        """
        Encode texts and return (embeddings, chunks) in lockstep.

        Raises RuntimeError on the first batch that can't be embedded, so an
        index is never built with chunks silently missing.
        """
        import numpy as np

        self._load_embedder()

        from gaia.code_index.parsers import MAX_EMBED_CHARS

        BATCH_SIZE = 25

        embeddings: List[list] = []
        self.progress = {"embedded": 0, "to_embed": len(texts)}

        for batch_start in range(0, len(texts), BATCH_SIZE):
            raise_if_cancelled()
            self.progress["embedded"] = batch_start
            batch_texts = texts[batch_start : batch_start + BATCH_SIZE]
            safe_texts = [t[:MAX_EMBED_CHARS] for t in batch_texts]
            embeddings.extend(self._embed_batch(safe_texts))

        self.progress["embedded"] = len(texts)
        if not embeddings:
            return np.array([], dtype=np.float32), []

        return np.array(embeddings, dtype=np.float32), list(chunks)

    def _build_flat_index(self, embeddings) -> FlatIndex:
        """Build an exact L2 index from an embeddings array."""
        index = FlatIndex(embeddings.shape[1], METRIC_L2)
        index.add(embeddings)
        return index

    def _index_file_present(self) -> bool:
        return self._index_path.exists() or self._legacy_index_path.exists()

    def _save_atomic(self, index: FlatIndex, meta: dict):
        """
        Atomically persist the index and metadata JSON.
        Writes to temp files, then renames both.
        """
        self._cache_dir.mkdir(parents=True, exist_ok=True)

        tmp_meta = self._meta_path.with_suffix(".tmp.json")
        tmp_index = self._cache_dir / "index.tmp.npy"

        try:
            index.save(tmp_index)
            meta["index_sha256"] = _file_sha256(tmp_index)
            tmp_meta.write_text(json.dumps(meta, indent=2), encoding="utf-8")
            # Metadata first: a crash between the renames leaves new metadata
            # whose index_sha256 the old index fails, never an unchecked pair.
            # Path.replace (not .rename) — on Windows, rename() raises
            # FileExistsError when the destination already exists, so every
            # re-index after the first would crash here. replace() atomically
            # overwrites on both Windows and POSIX.
            tmp_meta.replace(self._meta_path)
            tmp_index.replace(self._index_path)
            self.log.debug(f"Index saved to {self._cache_dir}")
        except Exception as e:
            self.log.error(f"Failed to save index: {e}")
            for tmp in (tmp_meta, tmp_index):
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
            raise
        # index.npy wins on load, so a leftover index.faiss only wastes disk.
        try:
            self._legacy_index_path.unlink(missing_ok=True)
        except OSError as e:
            self.log.warning(
                f"Saved {INDEX_FILE} but could not delete the old "
                f"{self._legacy_index_path}: {e}. It is unused; delete it by hand."
            )

    def _load_metadata(self) -> Optional[Dict[str, Any]]:
        """Load metadata JSON from cache. Returns None if missing or corrupt."""
        if not self._meta_path.exists():
            return None
        try:
            meta = json.loads(self._meta_path.read_text(encoding="utf-8"))
            # Validate consistency: check that index file also exists
            if not self._index_file_present():
                self.log.warning(
                    "Metadata exists but the vector index is missing — cache "
                    "corrupt, ignoring"
                )
                return None
            if meta.get("version") != _CACHE_VERSION:
                self.log.info("Cache version mismatch — will rebuild")
                return None
            return meta
        except (json.JSONDecodeError, OSError) as e:
            self.log.warning(f"Failed to load cache metadata: {e}")
            return None

    def _ensure_index_loaded(self) -> bool:
        """Load the index into memory; False when none exists.

        Raises CodeIndexCacheError when the index and metadata on disk do not
        match, so a corrupt cache is never reported as "no results".
        """
        if self._vector_index is not None and self._metadata is not None:
            return True

        try:
            loaded = self._load_metadata_and_index()
        except _LegacyIndexConverted:
            # Its metadata changed too, so start over from the new pair; a
            # second vanishing raises (it is a RuntimeError naming the path).
            loaded = self._load_metadata_and_index()
        if loaded is None:
            self.log.warning("No index found. Run index_repository() first.")
            return False
        meta, index, path, legacy = loaded
        if index.metric != METRIC_L2:
            raise CodeIndexCacheError(self._cache_error(f"{path} is not an L2 index"))
        expected = len(meta.get("chunks", []))
        if index.ntotal != expected:
            raise CodeIndexCacheError(
                self._cache_error(
                    f"the index holds {index.ntotal} vectors but the metadata "
                    f"lists {expected} chunks"
                )
            )
        if legacy:
            meta = self._convert_legacy_index(index, meta, path)
        self._vector_index = index
        self._metadata = meta
        return True

    def _load_metadata_and_index(self):
        """``(meta, index, path, legacy)`` read from disk, or None with no index."""
        meta = self._load_metadata()
        if not meta:
            return None
        return (meta, *self._read_verified_index(meta.get("index_sha256")))

    def _read_index_file(self, path: Path, legacy: bool, stored_sha):
        """``(index, sha)`` read from *path*; RuntimeError when unreadable."""
        try:
            actual_sha = _file_sha256(path) if stored_sha else None
            if legacy:
                return read_faiss_flat_index(path), actual_sha
            return FlatIndex.load(path, METRIC_L2), actual_sha
        except (ValueError, OSError) as e:
            # Unreadable means unusable; reporting "no results" would hide it.
            raise RuntimeError(
                f"Failed to load the code index at {path}: {e}. "
                "The cache may be corrupt; run `clear_index()` and re-index."
            ) from e

    def _read_verified_index(self, stored_sha) -> Tuple[FlatIndex, Path, bool]:
        """The index file that matches the metadata: ``(index, path, legacy)``.

        index.npy is preferred. When it fails the checksum but an index.faiss
        passes it, an older GAIA sharing this cache rewrote the index after us,
        so the index.faiss is the current one.
        """
        if self._index_path.exists():
            index, sha = self._read_index_file(self._index_path, False, stored_sha)
            if not stored_sha or sha == stored_sha:
                return index, self._index_path, False
            if self._legacy_index_path.exists():
                legacy, legacy_sha = self._read_index_file(
                    self._legacy_index_path, True, stored_sha
                )
                if legacy_sha == stored_sha:
                    return legacy, self._legacy_index_path, True
        else:
            try:
                index, sha = self._read_index_file(
                    self._legacy_index_path, True, stored_sha
                )
            except RuntimeError as e:
                if not (
                    isinstance(e.__cause__, FileNotFoundError)
                    and self._index_path.exists()
                ):
                    raise
                raise _LegacyIndexConverted(str(e)) from e
            if not stored_sha or sha == stored_sha:
                return index, self._legacy_index_path, True
        raise CodeIndexCacheError(
            self._cache_error("the index file does not match its metadata")
        )

    def _convert_legacy_index(self, index: FlatIndex, meta: dict, path: Path) -> dict:
        """Write *index* as index.npy; the metadata to keep in memory.

        A cache that cannot be written (read-only, a locked file) keeps
        serving the verified index from memory; the next save converts it.
        """
        converted = dict(meta)
        try:
            self._save_atomic(index, converted)
        except OSError as e:
            self.log.warning(
                f"Loaded {path} but could not convert it to "
                f"{self._index_path}: {e}. Searching the verified index from "
                "memory; the next index save converts it."
            )
            return meta
        self.log.info(
            f"Converted the code index at {self._cache_dir} from "
            f"{LEGACY_FAISS_INDEX_FILE} to {INDEX_FILE} (no re-embedding)"
        )
        return converted

    def _cache_error(self, detail: str) -> str:
        return (
            f"Code index cache at {self._cache_dir} is inconsistent: {detail}. "
            "Re-index the repository (the index_codebase tool, or "
            "CodeIndexSDK.index_repository()) to rebuild it."
        )

    # ------------------------------------------------------------------
    # Serialization helpers
    # ------------------------------------------------------------------

    def _chunk_to_dict(self, chunk: CodeChunk) -> Dict:
        if not isinstance(chunk, CodeChunk):
            raise ValueError(f"Unknown chunk type: {type(chunk)}")
        return {
            "chunk_type": "code",
            "content": chunk.content,
            "file_path": chunk.file_path,
            "language": chunk.language,
            "start_line": chunk.start_line,
            "end_line": chunk.end_line,
            "symbol_name": chunk.symbol_name,
            "symbol_type": chunk.symbol_type,
            "docstring": chunk.docstring,
            "imports": chunk.imports,
        }

    def _dict_to_chunk(self, d: Dict) -> CodeChunk:
        t = d.get("chunk_type", "code")
        if t != "code":
            raise ValueError(f"Unknown chunk_type: {t}")
        return CodeChunk(
            content=d["content"],
            file_path=d["file_path"],
            language=d["language"],
            start_line=d["start_line"],
            end_line=d["end_line"],
            symbol_name=d.get("symbol_name"),
            symbol_type=d.get("symbol_type"),
            docstring=d.get("docstring"),
            imports=d.get("imports", []),
        )
