# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Agent Hub catalog: fetch, cache, and merge with the local registry.

The catalog is served by the Cloudflare R2 Worker (``workers/agent-hub/``, see
#1095) as two JSON documents:

* ``GET {hub}/index.json`` — the lightweight catalog: one entry per agent
  summarising its latest published version (schema
  ``workers/agent-hub/schemas/index.schema.json``).
* ``GET {hub}/agents/<id>/manifest.json`` — the per-agent aggregate manifest
  with every published version + artifact (sha256, R2 path, size).

This module fetches ``index.json`` with a short in-memory TTL cache, persists a
copy to ``catalog-cache.json`` in GAIA's home so the UI still renders when offline,
and merges the remote catalog with the live :class:`AgentRegistry` to produce a
unified per-agent view with a ``status`` of ``installed`` / ``available`` /
``update_available``.

Fail-loudly (CLAUDE.md): :func:`load_index` raises :class:`CatalogError` naming
what to try when it can produce no remote catalog at all. The unified
:func:`build_catalog` then degrades to the *local registry alone* so the UI
stays usable offline — and every offline path is flagged (`offline=True`)
rather than hidden. Installing from the hub still fails loudly (you cannot pull
an artifact from an unreachable hub).

Offline is supported; pretending offline data is current is not. The disk cache
records when it was last refreshed, and every result carries ``age_seconds``
plus a ``stale`` flag once :data:`CACHE_STALE_AFTER_SECONDS` has passed, so a
caller can say "3 months old" instead of rendering it as today's catalog.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from gaia.logger import get_logger
from gaia.this_pc import proxies_for

logger = get_logger(__name__)

# Default hub origin. Overridable via GAIA_HUB_URL so dev/CI can point at a
# local Worker (`wrangler dev`) or a file:// fixture host. No trailing slash.
DEFAULT_HUB_URL = "https://hub.amd-gaia.ai"

# In-memory cache TTL for index.json. The UI polls the catalog whenever the
# discover panel opens; 5 minutes keeps it fresh without hammering R2.
CACHE_TTL_SECONDS = 300

# How old the on-disk cache may get before serving it is worth a warning. The
# hub rewrites index.json on every publish, so a week without a successful fetch
# means new skills are invisible, unpublished ones still listed, and a
# security-tier change unseen. Offline still works — it just says how old it is.
CACHE_STALE_AFTER_SECONDS = 7 * 24 * 60 * 60

# When the disk cache was last refreshed from the network, stamped into the
# cached document. Underscore-prefixed so it cannot collide with a hub field.
CACHE_STAMP_KEY = "_gaia_cached_at"

# Request header carrying this GAIA core's version on every hub fetch.
CORE_VERSION_HEADER = "X-GAIA-Core-Version"

# HTTP timeout for catalog fetches (seconds). Short — the catalog is small and
# the offline cache covers a slow/absent network.
_HTTP_TIMEOUT = 10

# Fetcher signature: a callable taking a URL and returning the raw response
# bytes, or raising on any transport/HTTP error. Injected in tests.
Fetcher = Callable[[str], bytes]


class CatalogError(RuntimeError):
    """Raised when the catalog cannot be produced (no network and no cache).

    The message names what failed, what to do, and where to look, per the
    project's fail-loudly rule.
    """


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def get_hub_base_url() -> str:
    """Return the hub origin, honouring ``GAIA_HUB_URL`` (no trailing slash)."""
    return os.environ.get("GAIA_HUB_URL", DEFAULT_HUB_URL).rstrip("/")


def default_cache_path() -> Path:
    """Path of the on-disk offline catalog cache, in GAIA's home."""
    from gaia.home import gaia_home

    return gaia_home() / "catalog-cache.json"


def index_url(base_url: Optional[str] = None) -> str:
    return f"{base_url or get_hub_base_url()}/index.json"


def manifest_url(agent_id: str, base_url: Optional[str] = None) -> str:
    return f"{base_url or get_hub_base_url()}/agents/{agent_id}/manifest.json"


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------


def fetch_bytes(url: str, timeout: int = _HTTP_TIMEOUT) -> bytes:
    """Default fetcher: GET *url* and return the raw body bytes.

    Supports ``file://`` URLs so tests and offline mirrors can point
    ``GAIA_HUB_URL`` at a local directory. Raises on any error (fail loudly).
    """
    if url.startswith("file://"):
        from urllib.parse import urlparse
        from urllib.request import url2pathname

        local = Path(url2pathname(urlparse(url).path))
        return local.read_bytes()

    import requests

    # Lets the hub tell this client from a GAIA 0.24.1-or-older one, which
    # sends no version and installs whatever latest_version says.
    headers = {CORE_VERSION_HEADER: _running_core_version()}
    resp = requests.get(url, timeout=timeout, headers=headers, proxies=proxies_for(url))
    resp.raise_for_status()
    return resp.content


class ArtifactDownloadError(RuntimeError):
    """An artifact download failed on every attempt, or ran out of time."""


class _ShortBody(Exception):
    """The server closed the connection before the whole body arrived."""


# Artifact downloads (the flagship binary is ~150 MB) get their own budget: a
# stall ends one attempt, a dropped connection is retried, and the whole
# download has a deadline so setup never sits on "Downloading" forever.
ARTIFACT_CONNECT_TIMEOUT_SECONDS = 15.0
ARTIFACT_READ_TIMEOUT_SECONDS = 30.0
ARTIFACT_DOWNLOAD_ATTEMPTS = 4
ARTIFACT_BACKOFF_SECONDS = 2.0
ARTIFACT_DEADLINE_SECONDS = 30 * 60.0
_ARTIFACT_CHUNK_BYTES = 1 << 20
_CONTENT_RANGE = re.compile(r"bytes\s+(\d+)-\d+/(\d+|\*)")


def download_artifact(
    url: str,
    *,
    attempts: int = ARTIFACT_DOWNLOAD_ATTEMPTS,
    deadline_seconds: float = ARTIFACT_DEADLINE_SECONDS,
    backoff_seconds: float = ARTIFACT_BACKOFF_SECONDS,
    read_timeout: float = ARTIFACT_READ_TIMEOUT_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> bytes:
    """Download a large artifact, retrying dropped or stalled connections.

    A retry asks for the rest with a ``Range`` request and keeps what it has
    when the server answers ``206`` from the right offset; any other answer
    restarts from zero. Fails with :class:`ArtifactDownloadError` once
    *attempts* are spent or *deadline_seconds* pass. HTTP errors other than
    5xx/429 are not retried. The caller still verifies the checksum.
    """
    if url.startswith("file://"):
        return fetch_bytes(url)

    import requests

    retryable = (
        requests.ConnectionError,
        requests.Timeout,
        requests.exceptions.ChunkedEncodingError,
        _ShortBody,
    )
    started = clock()
    body = bytearray()
    last_error: Optional[BaseException] = None

    def out_of_time() -> bool:
        return clock() - started > deadline_seconds

    for attempt in range(1, attempts + 1):
        headers = {
            CORE_VERSION_HEADER: _running_core_version(),
            # Byte offsets must refer to the stored bytes, not a gzip stream.
            "Accept-Encoding": "identity",
        }
        if body:
            headers["Range"] = f"bytes={len(body)}-"
        try:
            with requests.get(
                url,
                headers=headers,
                stream=True,
                timeout=(ARTIFACT_CONNECT_TIMEOUT_SECONDS, read_timeout),
                proxies=proxies_for(url),
            ) as resp:
                if resp.status_code in (416, 429) or resp.status_code >= 500:
                    body.clear()
                    raise requests.ConnectionError(
                        f"HTTP {resp.status_code} from {url}"
                    )
                resp.raise_for_status()
                expected_total: Optional[int] = None
                if body and resp.status_code == 206:
                    match = _CONTENT_RANGE.match(resp.headers.get("Content-Range", ""))
                    if not match or int(match.group(1)) != len(body):
                        body.clear()
                        raise _ShortBody(
                            f"{url} answered the resume from the wrong offset"
                        )
                    if match.group(2) != "*":
                        expected_total = int(match.group(2))
                else:
                    if body:
                        logger.info(
                            "hub: %s does not resume downloads; starting over", url
                        )
                    body.clear()
                    length = resp.headers.get("Content-Length")
                    if length and length.isdigit():
                        expected_total = int(length)
                for chunk in resp.iter_content(_ARTIFACT_CHUNK_BYTES):
                    body.extend(chunk)
                    if out_of_time():
                        break
                if out_of_time():
                    break
                if expected_total is not None and len(body) != expected_total:
                    raise _ShortBody(
                        f"{len(body)} of {expected_total} bytes arrived from {url}"
                    )
                return bytes(body)
        except retryable as exc:
            last_error = exc
            logger.warning(
                "hub: download attempt %d/%d of %s failed (%s; %d bytes kept)",
                attempt,
                attempts,
                url,
                exc,
                len(body),
            )
        if attempt == attempts or out_of_time():
            break
        delay = backoff_seconds * (2 ** (attempt - 1))
        if clock() - started + delay > deadline_seconds:
            break
        sleep(delay)

    if out_of_time():
        raise ArtifactDownloadError(
            f"The download of {url} did not finish within "
            f"{deadline_seconds / 60:.0f} minutes, so it was stopped. Check your "
            f"internet connection and try again."
        ) from last_error
    raise ArtifactDownloadError(
        f"Couldn't download {url}: the connection failed {attempt} time(s), "
        f"last with: {last_error}. Check your internet connection and try again."
    ) from last_error


def _fetch_json(url: str, fetcher: Fetcher) -> Any:
    raw = fetcher(url)
    return json.loads(raw)


# ---------------------------------------------------------------------------
# Index validation
# ---------------------------------------------------------------------------


def _validate_index(data: Any) -> List[Dict[str, Any]]:
    """Validate the parsed ``index.json`` and return its ``agents`` list."""
    if not isinstance(data, dict):
        raise CatalogError(
            "Hub index.json is malformed (expected a JSON object). The hub may "
            "be misconfigured; check GAIA_HUB_URL or try again later."
        )
    agents = data.get("agents")
    if not isinstance(agents, list):
        raise CatalogError(
            "Hub index.json is missing the 'agents' array. The hub may be "
            "misconfigured; check GAIA_HUB_URL."
        )
    return [a for a in agents if isinstance(a, dict) and a.get("id")]


# ---------------------------------------------------------------------------
# In-memory TTL cache
# ---------------------------------------------------------------------------


@dataclass
class _MemCache:
    base_url: Optional[str] = None
    raw: Optional[Dict[str, Any]] = None
    fetched_at: float = 0.0


_MEM = _MemCache()


def clear_cache() -> None:
    """Drop the in-memory catalog cache (test/maintenance hook)."""
    global _MEM
    _MEM = _MemCache()


# ---------------------------------------------------------------------------
# Disk cache
# ---------------------------------------------------------------------------


def _write_disk_cache(cache_path: Path, data: Dict[str, Any]) -> None:
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        # Stamp a copy: the caller keeps the hub's document, and the in-memory
        # cache never picks up a field the hub did not send.
        stamped = {**data, CACHE_STAMP_KEY: _utc_now_iso()}
        cache_path.write_text(json.dumps(stamped, indent=2), encoding="utf-8")
    except OSError as exc:
        # Cache write failure must not break a successful live fetch; log it.
        logger.warning("catalog: could not write cache %s: %s", cache_path, exc)


def _read_disk_cache(cache_path: Path) -> Optional[Dict[str, Any]]:
    if not cache_path.exists():
        return None
    try:
        return json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("catalog: could not read cache %s: %s", cache_path, exc)
        return None


def _utc_now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_stamp(value: Any) -> Optional[float]:
    """Epoch seconds for an ISO-8601 stamp, or ``None`` if it is unusable."""
    from datetime import datetime, timezone

    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        logger.warning("catalog: cache stamp %r is not an ISO-8601 time", value)
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def cache_age_seconds(
    cache_path: Optional[Path] = None,
    cached: Optional[Dict[str, Any]] = None,
) -> Optional[float]:
    """How long ago the disk cache was last refreshed from the network.

    Reads the stamp this module writes. A cache written by an older GAIA has no
    stamp, so its file mtime is used instead — a real measurement of the same
    fact, not a guess, and the only alternative is claiming an unknown age is
    fresh. ``None`` means there is no cache at all.
    """
    path = Path(cache_path) if cache_path else default_cache_path()
    document = cached if cached is not None else _read_disk_cache(path)
    if document is None:
        return None
    if not isinstance(document, dict):
        raise CatalogError(
            f"Offline GAIA Agent Hub cache at {path} is not a valid catalog "
            "index. Delete it and reconnect to refresh the catalog."
        )

    stamped = _parse_stamp(document.get(CACHE_STAMP_KEY))
    if stamped is not None:
        return max(0.0, time.time() - stamped)

    try:
        return max(0.0, time.time() - path.stat().st_mtime)
    except OSError as exc:
        logger.warning("catalog: could not stat cache %s: %s", path, exc)
        return None


def describe_age(age_seconds: Optional[float]) -> str:
    """``age_seconds`` as something a person reads ("3 days ago")."""
    if age_seconds is None:
        return "unknown"
    if age_seconds < 90:
        return "just now"
    minutes = age_seconds / 60
    if minutes < 90:
        return f"{round(minutes)} minutes ago"
    hours = minutes / 60
    if hours < 36:
        return f"{round(hours)} hours ago"
    return f"{round(hours / 24)} days ago"


# ---------------------------------------------------------------------------
# Catalog fetch
# ---------------------------------------------------------------------------


@dataclass
class CatalogResult:
    """The fetched catalog plus provenance flags."""

    agents: List[Dict[str, Any]]
    offline: bool
    source: str  # "memory" | "network" | "cache"
    generated_at: Optional[str] = None
    #: Seconds since this data last came off the network. 0 for a live fetch,
    #: ``None`` only when the age genuinely cannot be established.
    age_seconds: Optional[float] = None
    #: True once :data:`CACHE_STALE_AFTER_SECONDS` has passed. Offline still
    #: works — the caller is told how old the answer is, not refused one.
    stale: bool = False

    @property
    def age_text(self) -> str:
        """The age as a phrase, for anything user-facing."""
        return describe_age(self.age_seconds)


def load_index(
    *,
    base_url: Optional[str] = None,
    fetcher: Optional[Fetcher] = None,
    cache_path: Optional[Path] = None,
    force: bool = False,
) -> CatalogResult:
    """Fetch ``index.json`` with TTL + offline-cache fallback.

    Order of resolution:

    1. Fresh in-memory cache (within :data:`CACHE_TTL_SECONDS`) unless *force*.
    2. Live network fetch → refreshes both caches, ``offline=False``.
    3. On network/parse failure, the on-disk cache → ``offline=True``.
    4. If none of the above yield data, raises :class:`CatalogError`.

    Every result carries ``age_seconds`` and ``stale``. Serving a cache past
    :data:`CACHE_STALE_AFTER_SECONDS` logs a warning and sets ``stale`` — going
    offline is supported, presenting months-old data as current is not.
    """
    base_url = (base_url or get_hub_base_url()).rstrip("/")
    fetcher = fetcher or fetch_bytes
    cache_path = Path(cache_path) if cache_path else default_cache_path()

    now = time.monotonic()
    if (
        not force
        and _MEM.raw is not None
        and _MEM.base_url == base_url
        and (now - _MEM.fetched_at) < CACHE_TTL_SECONDS
    ):
        data = _MEM.raw
        return CatalogResult(
            agents=_validate_index(data),
            offline=False,
            source="memory",
            generated_at=data.get("generated_at"),
            # Bounded by CACHE_TTL_SECONDS, so never stale by construction.
            age_seconds=now - _MEM.fetched_at,
            stale=False,
        )

    try:
        data = _fetch_json(index_url(base_url), fetcher)
        agents = _validate_index(data)
    except CatalogError:
        raise
    except Exception as exc:  # noqa: BLE001 - any transport/parse error → fallback
        logger.warning("catalog: live fetch failed (%s); trying offline cache", exc)
        cached = _read_disk_cache(cache_path)
        if cached is None:
            raise CatalogError(
                "Could not reach the GAIA Agent Hub and no offline cache is "
                f"available. Check your internet connection or GAIA_HUB_URL "
                f"(currently {base_url}). Original error: {exc}"
            ) from exc
        try:
            cached_agents = _validate_index(cached)
        except CatalogError as cache_exc:
            raise CatalogError(
                f"Offline GAIA Agent Hub cache at {cache_path} is not a valid "
                "catalog index. Delete it and reconnect to refresh the catalog."
            ) from cache_exc
        age = cache_age_seconds(cache_path, cached=cached)
        stale = age is not None and age >= CACHE_STALE_AFTER_SECONDS
        if stale:
            logger.warning(
                "catalog: serving the offline cache %s, last refreshed %s (%s). "
                "Newly published packages are missing and unpublished ones are "
                "still listed. Reconnect and re-run to refresh, or check "
                "GAIA_HUB_URL (currently %s).",
                cache_path,
                describe_age(age),
                cached.get(CACHE_STAMP_KEY) or "no timestamp; using the file mtime",
                base_url,
            )
        return CatalogResult(
            agents=cached_agents,
            offline=True,
            source="cache",
            generated_at=cached.get("generated_at"),
            age_seconds=age,
            stale=stale,
        )

    # Live fetch succeeded — refresh both caches.
    _MEM.base_url = base_url
    _MEM.raw = data
    _MEM.fetched_at = now
    _write_disk_cache(cache_path, data)
    return CatalogResult(
        agents=agents,
        offline=False,
        source="network",
        generated_at=data.get("generated_at"),
        age_seconds=0.0,
        stale=False,
    )


def cached_index_agents(cache_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Return the ``agents`` list from the on-disk catalog cache, or ``[]``.

    Offline-only: never touches the network. Used to enrich locally-installed
    agents (that aren't in the live registry) with the name/description/icon the
    hub last published, so the agent picker renders a real card even when the
    hub is unreachable. A missing or malformed cache yields ``[]`` — the caller
    falls back to a minimal entry rather than failing.
    """
    cache_path = Path(cache_path) if cache_path else default_cache_path()
    cached = _read_disk_cache(cache_path)
    if cached is None:
        return []
    try:
        return _validate_index(cached)
    except CatalogError as exc:
        logger.warning("catalog: cached index is malformed (%s); ignoring", exc)
        return []


def fetch_manifest(
    agent_id: str,
    *,
    base_url: Optional[str] = None,
    fetcher: Optional[Fetcher] = None,
) -> Dict[str, Any]:
    """Fetch the per-agent aggregate manifest (``agents/<id>/manifest.json``).

    Raises:
        CatalogError: the manifest is not the shape the installer reads; the
            message names the URL and the first field that is wrong.
    """
    fetcher = fetcher or fetch_bytes
    url = manifest_url(agent_id, base_url)
    data = _fetch_json(url, fetcher)
    if not isinstance(data, dict) or not data.get("versions"):
        raise CatalogError(
            f"Hub manifest for '{agent_id}' is malformed or has no published "
            f"versions. Try again later or check GAIA_HUB_URL."
        )
    problem = _manifest_shape_problem(data)
    if problem:
        raise CatalogError(
            f"The hub manifest at {url} is malformed: {problem}. Check "
            "GAIA_HUB_URL, or report it at https://github.com/amd/gaia/issues."
        )
    return data


_ARTIFACT_KEYS = ("filename", "path", "sha256")


def _artifact_shape_problem(artifact: Any, where: str, required) -> Optional[str]:
    if not isinstance(artifact, dict):
        return f"{where} is {type(artifact).__name__}, not an object"
    for key in _ARTIFACT_KEYS:
        if key not in artifact:
            if key in required:
                return f"{where} has no '{key}'"
            continue
        if not isinstance(artifact[key], str):
            return f"{where}.{key} is {type(artifact[key]).__name__}, not a string"
    size = artifact.get("size_bytes")
    if size is not None and (isinstance(size, bool) or not isinstance(size, int)):
        return f"{where}.size_bytes is {type(size).__name__}, not a number"
    return None


def _manifest_shape_problem(data: Dict[str, Any]) -> Optional[str]:
    """The first field the installer would misread, or None for a good manifest."""
    for key in ("id", "language", "latest_version", "min_gaia_version"):
        if data.get(key) is not None and not isinstance(data[key], str):
            return f"'{key}' is {type(data[key]).__name__}, not a string"
    requirements = data.get("requirements")
    if requirements is not None:
        if not isinstance(requirements, dict):
            return f"'requirements' is {type(requirements).__name__}, not an object"
        platforms = requirements.get("platforms")
        if platforms is not None and (
            not isinstance(platforms, list)
            or not all(isinstance(p, str) for p in platforms)
        ):
            return "'requirements.platforms' is not a list of strings"
    versions = data["versions"]
    if not isinstance(versions, dict):
        return f"'versions' is {type(versions).__name__}, not an object"
    for version, entry in versions.items():
        where = f"versions['{version}']"
        if not isinstance(entry, dict):
            return f"{where} is {type(entry).__name__}, not an object"
        floor = entry.get("min_gaia_version")
        if floor is not None and not isinstance(floor, str):
            return f"{where}.min_gaia_version is {type(floor).__name__}, not a string"
        artifacts = entry.get("artifacts")
        if artifacts is not None:
            if not isinstance(artifacts, list):
                return f"{where}.artifacts is {type(artifacts).__name__}, not a list"
            for i, artifact in enumerate(artifacts):
                problem = _artifact_shape_problem(
                    artifact, f"{where}.artifacts[{i}]", _ARTIFACT_KEYS
                )
                if problem:
                    return problem
        if entry.get("artifact") is not None:
            problem = _artifact_shape_problem(
                entry["artifact"], f"{where}.artifact", ()
            )
            if problem:
                return problem
    return None


# ---------------------------------------------------------------------------
# SemVer comparison
# ---------------------------------------------------------------------------


def _prerelease_key(pre: str):
    """Sortable key for a prerelease string, by SemVer identifier precedence.

    Identifiers are compared dot-part by dot-part; a numeric one compares
    numerically (``rc.2`` < ``rc.10``, which plain string order gets backwards)
    and ranks below an alphanumeric one. A shorter identifier list sorts lower,
    which tuple comparison gives for free.
    """
    key = []
    for identifier in pre.split("."):
        if identifier.isascii() and identifier.isdigit():
            key.append((0, int(identifier), ""))
        else:
            key.append((1, 0, identifier))
    return tuple(key)


def _parse_version(version: str):
    """Parse ``MAJOR.MINOR.PATCH[-prerelease][+build]`` into a sortable key.

    A release sorts above its prereleases (1.0.0 > 1.0.0-rc.1) and build
    metadata is ignored, matching the precedence the hub itself publishes
    ``latest_version`` with (``workers/agent-hub/src/manifest.ts``).

    Unreadable pieces are coerced rather than rejected: this is the catalog's
    sort comparator, and it must order whatever the index happens to contain.
    """
    core, _, pre = version.partition("+")[0].partition("-")
    parts = []
    for piece in core.split("."):
        try:
            parts.append(int(piece))
        except ValueError:
            parts.append(0)
    while len(parts) < 3:
        parts.append(0)
    # Release (no prerelease) ranks higher: use 1 for release, 0 for prerelease.
    return (
        parts[0],
        parts[1],
        parts[2],
        1 if not pre else 0,
        _prerelease_key(pre) if pre else (),
    )


def compare_versions(a: str, b: str) -> int:
    """Return -1/0/1 for *a* <, ==, > *b* by SemVer precedence."""
    ka, kb = _parse_version(a), _parse_version(b)
    if ka < kb:
        return -1
    if ka > kb:
        return 1
    return 0


# ---------------------------------------------------------------------------
# Core-version gate (min_gaia_version)
# ---------------------------------------------------------------------------

#: What a pip-installed GAIA runs to get a newer core.
CORE_UPGRADE_COMMAND = "pip install --upgrade amd-gaia"


def core_upgrade_hint() -> str:
    """How to get a newer GAIA core, true for this kind of install.

    The apps ship a frozen gaia that pip cannot touch; it updates with them.
    """
    if getattr(sys, "frozen", False):
        return (
            "update GAIA (the app updates itself, or download the latest from "
            "https://amd-gaia.ai/#install)"
        )
    return (
        f"`{CORE_UPGRADE_COMMAND}` (or re-run the installer from https://amd-gaia.ai)"
    )


# The core's own version is PEP 440 (0.25.0, 0.25.0rc3, 0.25.0.dev1, ...).
_CORE_VERSION_RE = re.compile(
    r"^v?(\d+)\.(\d+)\.(\d+)"
    r"(?P<pre>(?:a|b|rc)\d+)?(?:\.post\d+)?(?P<dev>\.dev\d+)?(?:\+\S*)?$",
    re.IGNORECASE,
)
# min_gaia_version is SemVer, which the hub worker validates on publish.
_FLOOR_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?P<pre>-[0-9A-Za-z.-]+)?(?:\+\S*)?$")


def _running_core_version() -> str:
    from gaia.version import __version__

    return __version__


def core_satisfies(min_gaia_version: Optional[str], core_version: str) -> bool:
    """Whether *core_version* is at least *min_gaia_version*.

    A release candidate or dev build ranks BELOW its release (PEP 440), so
    ``0.25.0rc3`` does not satisfy ``0.25.0``: an agent built for a final core
    is not offered to a candidate that may lack what it needs. A candidate
    installs the flagship from its own pre-release instead (see
    :mod:`gaia.hub.prerelease`). A floor that is itself a prerelease
    (``0.25.0-rc.1``) is met by every build of ``0.25.0``.

    Raises:
        ValueError: either version is not in a form this check can compare.
    """
    if not min_gaia_version:
        return True
    floor = _FLOOR_RE.match(min_gaia_version.strip())
    if floor is None:
        raise ValueError(
            f"min_gaia_version {min_gaia_version!r} is not a SemVer version "
            f"(MAJOR.MINOR.PATCH)."
        )
    core = _CORE_VERSION_RE.match(core_version.strip())
    if core is None:
        raise ValueError(
            f"GAIA core version {core_version!r} is not a PEP 440 release, "
            f"candidate, or dev version."
        )
    floor_release = tuple(int(floor.group(i)) for i in (1, 2, 3))
    core_release = tuple(int(core.group(i)) for i in (1, 2, 3))
    if core_release != floor_release:
        return core_release > floor_release
    core_is_final = not (core.group("pre") or core.group("dev"))
    return core_is_final or bool(floor.group("pre"))


def version_floors(document: Dict[str, Any]) -> Dict[str, Optional[str]]:
    """Each published version of *document* mapped to its ``min_gaia_version``.

    *document* is a per-agent manifest (``versions[v].min_gaia_version``) or an
    ``index.json`` entry (``min_gaia_versions``). The top-level
    ``min_gaia_version`` is the latest version's own, so it fills in the latest
    when the per-version value was never recorded. An older version with no
    recorded floor is ``None``: it was published before the hub kept one, and
    every GAIA client before this check installed it without one.
    """
    latest = document.get("latest_version")
    versions = document.get("versions")
    if isinstance(versions, dict):
        # A manifest lists exactly what is published; a latest_version it does
        # not publish is not installable, so it gets no entry.
        floors = {
            v: (e.get("min_gaia_version") if isinstance(e, dict) else None) or None
            for v, e in versions.items()
        }
    else:
        mapped = document.get("min_gaia_versions")
        floors = (
            {v: m or None for v, m in mapped.items()}
            if isinstance(mapped, dict)
            else {}
        )
        if latest:
            floors.setdefault(latest, None)
    if latest in floors and floors[latest] is None:
        floors[latest] = document.get("min_gaia_version") or None
    return floors


@dataclass(frozen=True)
class CoreGate:
    """Which version of an agent this core can install.

    ``installable_version`` is the newest published version whose
    ``min_gaia_version`` this core satisfies (``None`` when there is none).
    ``requires_gaia_version`` is set when the latest version needs a newer core:
    it names the core version to upgrade to.
    """

    installable_version: Optional[str]
    requires_gaia_version: Optional[str]


def core_gate(document: Dict[str, Any], core_version: Optional[str] = None) -> CoreGate:
    """Resolve *document* (manifest or index entry) against this GAIA core.

    Raises:
        CatalogError: the hub published a ``min_gaia_version`` that is not SemVer.
        ValueError: *core_version* is not a version this check can compare.
    """
    core_version = core_version or _running_core_version()
    core_satisfies("0.0.0", core_version)  # reject a malformed core up front
    agent_id = document.get("id", "?")
    floors = version_floors(document)
    blocked: Dict[str, str] = {}
    for version, floor in floors.items():
        try:
            if not core_satisfies(floor, core_version):
                blocked[version] = floor
        except ValueError as exc:
            raise CatalogError(
                f"Agent Hub entry for '{agent_id}' version {version}: {exc} "
                f"Report it at https://github.com/amd/gaia/issues."
            ) from exc
    runnable = [v for v in floors if v not in blocked]
    installable = max(runnable, key=_parse_version) if runnable else None
    requires = blocked.get(document.get("latest_version") or "")
    return CoreGate(installable_version=installable, requires_gaia_version=requires)


def listing_core_gate(
    entry: Dict[str, Any], core_version: Optional[str] = None
) -> Tuple[CoreGate, Optional[str]]:
    """:func:`core_gate` for one row of a listing, plus the error that row hit.

    One malformed entry is reported on its own row (logged, and returned as the
    error) and offers nothing to install, instead of failing the whole listing.
    A release candidate's flagship installs from its own pre-release, so the
    hub's floor does not apply to it (see :mod:`gaia.hub.prerelease`).
    """
    from gaia.hub import prerelease

    core = core_version or _running_core_version()
    if entry.get("id") == prerelease.FLAGSHIP_AGENT_ID and (
        prerelease.release_candidate_tag(core) is not None
    ):
        return CoreGate(entry.get("latest_version"), None), None
    try:
        return core_gate(entry, core), None
    except (CatalogError, ValueError) as exc:
        logger.error(
            "catalog: cannot check '%s' against this core: %s", entry.get("id"), exc
        )
        return CoreGate(None, None), str(exc)


# ---------------------------------------------------------------------------
# Merge with local registry
# ---------------------------------------------------------------------------

STATUS_INSTALLED = "installed"
STATUS_AVAILABLE = "available"
STATUS_UPDATE_AVAILABLE = "update_available"

# Package-kind discriminator (#1716). Kept in sync with
# ``gaia.hub.manifest.DEFAULT_TYPE`` — the merge defaults to it when the catalog
# entry predates the field and for registry-only agents.
DEFAULT_PACKAGE_TYPE = "agent"

# The marketplace skills lane (#2467). Skills share ``index.json`` with agents,
# apps, and components but are NOT agent packages: they install into
# ``~/.gaia/skills/`` via ``gaia skill install`` and are composed by an agent at
# runtime. Any reader that treats every catalog entry as an installable agent
# must filter this out.
SKILL_PACKAGE_TYPE = "skill"


def entry_package_type(entry: Dict[str, Any]) -> str:
    """Catalog lane of one ``index.json`` entry.

    Defaults to ``agent`` for entries published before the discriminator existed
    (#1716) — that is what they were.
    """
    return entry.get("type") or DEFAULT_PACKAGE_TYPE


def is_skill_entry(entry: Dict[str, Any]) -> bool:
    """Whether a catalog entry belongs to the skills lane (#2467)."""
    return entry_package_type(entry) == SKILL_PACKAGE_TYPE


def skill_entries(index_agents: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The skills lane of a catalog, in catalog order.

    The reader-side counterpart of :func:`merge_with_registry`, which serves the
    agent lanes. ``gaia skill search`` / ``list`` and the Agent UI's Skills panel
    consume this.
    """
    return [entry for entry in index_agents if is_skill_entry(entry)]


def agent_entries(index_agents: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Every catalog entry that is an installable package, i.e. not a skill."""
    return [entry for entry in index_agents if not is_skill_entry(entry)]


def _requires_trust(security_tier: str) -> bool:
    """Whether a catalog entry needs an explicit trust opt-in to install.

    Any agent outside the ``verified`` tier runs third-party code from a
    non-AMD-verified publisher; the UI prompts before installing.
    """
    return security_tier != "verified"


def merge_with_registry(
    index_agents: List[Dict[str, Any]],
    registry: Any,
    installed_versions: Optional[Dict[str, str]] = None,
    *,
    include_deprecated: bool = False,
    core_version: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Merge the remote catalog with the live registry into a unified list.

    Args:
        index_agents: The ``agents`` list from ``index.json``.
        registry: The live :class:`AgentRegistry` (provides ``list()``).
        installed_versions: Map of ``agent_id -> version`` for hub-installed
            agents, read from install sentinels (see
            :func:`gaia.hub.installer.list_installed`). Builtin/custom agents
            present in the registry but absent here are treated as installed
            with an unknown version.
        include_deprecated: When False (default), deprecated agents that are not
            already installed are excluded from the listing. Installed agents are
            always shown so a user can still see/manage what they have.
        core_version: GAIA core version to gate ``min_gaia_version`` against;
            defaults to the running core.

    Returns:
        One dict per agent (union of registry + catalog), each carrying a
        ``status``, ``installed_version`` / ``latest_version``, and a
        ``requires_trust`` flag, plus ``installable_version`` and
        ``requires_gaia_version`` (see :class:`CoreGate`; both ``None`` for an
        agent the hub does not list), and ``core_gate_error`` on a row whose
        published floor is unreadable. ``update_available`` means an update
        this core can run, never one whose ``min_gaia_version`` it does not
        meet. Skills-lane entries (#2467) are excluded — they are not agent
        packages and install through ``gaia skill install``; read
        them with :func:`skill_entries`. Registry-only agents marked ``hidden``
        are excluded too, for the same reason the UI picker drops them.
    """
    installed_versions = installed_versions or {}

    registered = {}
    if registry is not None:
        for reg in registry.list():
            registered[reg.id] = reg

    by_id: Dict[str, Dict[str, Any]] = {}

    # 1. Catalog entries (remote source of truth for latest_version). Skills are
    #    dropped here rather than in every caller: the agent install/update path
    #    cannot act on one, so surfacing it would offer a broken install button.
    for entry in agent_entries(index_agents):
        agent_id = entry["id"]
        latest = entry.get("latest_version")
        reg = registered.get(agent_id)
        installed_ver = installed_versions.get(agent_id)
        gate, gate_error = listing_core_gate(entry, core_version)
        installable = gate.installable_version

        if installed_ver:
            # Only an update this core can run counts as one.
            if installable and compare_versions(installable, installed_ver) > 0:
                status = STATUS_UPDATE_AVAILABLE
            else:
                status = STATUS_INSTALLED
        elif reg is not None:
            status = STATUS_INSTALLED
        else:
            status = STATUS_AVAILABLE

        language = entry.get("language", "python")
        security_tier = entry.get("security_tier", "experimental")
        merged: Dict[str, Any] = {
            "id": agent_id,
            "name": entry.get("name", agent_id),
            "description": entry.get("description", ""),
            "category": entry.get("category", "general"),
            # Package kind (#1716): agent | app | component — never "skill",
            # which the loop above already filtered out. Drives the Hub page's
            # lanes; defaults to "agent" for entries predating the discriminator.
            "type": entry_package_type(entry),
            "icon": entry.get("icon", ""),
            "language": language,
            "author": entry.get("author", ""),
            "security_tier": security_tier,
            "requires_trust": _requires_trust(security_tier),
            # Declared permission scopes (``<domain>:<action>``) shown in the
            # install trust gate. Absent from older entries / local-only agents.
            "permissions": entry.get("permissions", []),
            "download_size_bytes": entry.get("download_size_bytes", 0),
            "requirements": entry.get("requirements", {"platforms": []}),
            "deprecated": entry.get("deprecated", False),
            "latest_version": latest,
            # Newest version this core can install, and the core the latest
            # needs when it is newer than this one (None when it is not).
            "installable_version": installable,
            "requires_gaia_version": gate.requires_gaia_version,
            "installed_version": installed_ver,
            "status": status,
            "source": (reg.source if reg is not None else "hub"),
        }
        if gate_error:
            merged["core_gate_error"] = gate_error
        # Optional eval scorecard fields — absent from older catalog entries and
        # from builtin/custom agents that haven't run a benchmark yet.
        if "eval_score" in entry:
            merged["eval_score"] = entry["eval_score"]
        if "eval_scorecard_url" in entry:
            merged["eval_scorecard_url"] = entry["eval_scorecard_url"]
        if "eval_score_version" in entry:
            merged["eval_score_version"] = entry["eval_score_version"]
        by_id[agent_id] = merged

    # 2. Registry-only agents (builtins / custom not published to the hub).
    for agent_id, reg in registered.items():
        if agent_id in by_id:
            continue
        # Hidden means "not offered as a choice" — the same reason it is absent
        # from the UI picker keeps it out of the browse listing. Lookups above
        # still see it, so a published hidden agent stays marked installed.
        if reg.hidden:
            continue
        reg_tier = "verified" if reg.source == "builtin" else "experimental"
        by_id[agent_id] = {
            "id": agent_id,
            "name": reg.name,
            "description": reg.description,
            "category": reg.category,
            # Registry-only agents (builtins / custom) are always "agent" —
            # apps and components only exist as published hub packages.
            "type": DEFAULT_PACKAGE_TYPE,
            "icon": reg.icon,
            "language": reg.language,
            "author": "",
            "security_tier": reg_tier,
            "requires_trust": _requires_trust(reg_tier),
            "permissions": [],
            "download_size_bytes": 0,
            "requirements": {"platforms": []},
            "deprecated": False,
            "latest_version": installed_versions.get(agent_id),
            "installable_version": None,
            "requires_gaia_version": None,
            "installed_version": installed_versions.get(agent_id),
            "status": STATUS_INSTALLED,
            "source": reg.source,
        }

    # Hide deprecated, not-yet-installed agents from the default listing. They
    # remain installable via include_deprecated (the UI confirms before install).
    if not include_deprecated:
        by_id = {
            aid: a
            for aid, a in by_id.items()
            if not (a["deprecated"] and a["status"] == STATUS_AVAILABLE)
        }

    return sorted(by_id.values(), key=lambda a: a["id"])


@dataclass
class UnifiedCatalog:
    """The merged catalog returned by :func:`build_catalog`."""

    agents: List[Dict[str, Any]] = field(default_factory=list)
    #: The skills lane (#2467), straight from ``index.json`` — skills have no
    #: local registry to merge against and install through
    #: ``gaia skill install``, so they are a sibling list rather than entries in
    #: ``agents``. Empty until the hub has published skills.
    skills: List[Dict[str, Any]] = field(default_factory=list)
    offline: bool = False
    generated_at: Optional[str] = None
    #: Seconds since this data last came off the network (see
    #: :class:`CatalogResult`). Surfaced so the UI can say how old the list is
    #: instead of rendering a months-old catalog as the current one.
    age_seconds: Optional[float] = None
    stale: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "agents": self.agents,
            "skills": self.skills,
            "offline": self.offline,
            "generated_at": self.generated_at,
            "age_seconds": self.age_seconds,
            "age_text": describe_age(self.age_seconds),
            "stale": self.stale,
            "total": len(self.agents),
        }


def build_catalog(
    registry: Any,
    *,
    base_url: Optional[str] = None,
    fetcher: Optional[Fetcher] = None,
    cache_path: Optional[Path] = None,
    installed_versions: Optional[Dict[str, str]] = None,
    force: bool = False,
    include_deprecated: bool = False,
) -> UnifiedCatalog:
    """Fetch the catalog and merge it with the registry into a unified view.

    When the hub is unreachable and no offline cache exists, the catalog
    degrades to the local registry alone (builtin/installed agents), flagged
    ``offline=True`` — the UI stays usable instead of erroring out. Remote-only
    "available" agents simply aren't listed until the hub is reachable again.
    """
    try:
        result = load_index(
            base_url=base_url, fetcher=fetcher, cache_path=cache_path, force=force
        )
        index_agents = result.agents
        offline = result.offline
        generated_at = result.generated_at
        age_seconds = result.age_seconds
        stale = result.stale
    except CatalogError as exc:
        # No remote catalog AND no cache: still show what's installed locally.
        logger.warning(
            "catalog: no remote catalog available (%s); showing local registry only",
            exc,
        )
        index_agents = []
        offline = True
        generated_at = None
        age_seconds = None
        stale = False

    merged = merge_with_registry(
        index_agents,
        registry,
        installed_versions,
        include_deprecated=include_deprecated,
    )
    return UnifiedCatalog(
        agents=merged,
        skills=skill_entries(index_agents),
        offline=offline,
        generated_at=generated_at,
        age_seconds=age_seconds,
        stale=stale,
    )
