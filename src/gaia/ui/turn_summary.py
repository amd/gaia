# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""What one chat turn used, wrote, and sent off this PC (#5222).

The Agent UI's side rail reads this summary: the pages and document passages
the answer drew on, the files the turn wrote, where the model ran, which sites
the web tools contacted, and what the turn cost. It is built from the tool
events the SSE handler already sees plus the turn's inference location, so it
describes what happened rather than what the configuration implies.
"""

from __future__ import annotations

import json
import os
import re
import time
from itertools import zip_longest
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple
from urllib.parse import urlparse

from gaia.agents.base import file_snapshots
from gaia.agents.base.verification import EXECUTED_KEY
from gaia.agents.tools.browser_tools import PRIMARY_SOURCE_MARKER
from gaia.llm.inference_location import InferenceLocation
from gaia.logger import get_logger
from gaia.ui.event_narration import private_memory_detail
from gaia.upload_names import display_file_name
from gaia.utils.markdown_text import strip_markdown_links

logger = get_logger(__name__)

#: Tools that fetch live data from the internet, keyed to the argument naming
#: the address they contact.
LIVE_DATA_TOOLS: Dict[str, Optional[str]] = {
    "search_web": None,
    "fetch_page": "url",
    "fetch_webpage": "url",
    "download_file": "url",
    "browser_open": "url",
}

#: Tools whose result is the page itself, so a success means the page was read.
_PAGE_TOOLS = frozenset({"fetch_page", "fetch_webpage", "browser_open"})

#: Tools that write a file named by their ``file_path`` argument.
WRITE_TOOLS = frozenset(
    {
        "write_file",
        "edit_file",
        "write_markdown_file",
        "write_python_file",
        "edit_python_file",
        "replace_function",
        "update_gaia_md",
    }
)

#: Tools whose ``results`` list carries document passages (``gaiacpp`` shape).
_DOCUMENT_QUERY_TOOLS = frozenset(
    {"query_documents", "query_specific_file", "search_documents"}
)

#: Indexing tools, keyed to the argument naming what they indexed.
_INDEX_TOOLS = {"index_document": "file_path", "index_directory": "directory_path"}

_SHELL_TOOLS = frozenset({"run_shell_command", "run_command"})

#: ``gaia schedule add`` run from the shell creates a scheduled task.
_SCHEDULE_ADD_RE = re.compile(
    r"\bgaia\s+schedule\s+add\b(?:.*?--name[ =](?:\"(?P<name>[^\"]+)\"|'(?P<n2>[^']+)'|(?P<n3>\S+)))?"
)

#: The host the built-in ``search_web`` sends its queries to (``WebClient``).
_SEARCH_HOST = "duckduckgo.com"

_AUDIO_TOOLS = frozenset({"generate_music", "generate_sound_effect"})

#: File types the rail may hand to the default app: nothing that runs code,
#: so no scripts or programs, and no HTML, SVG or XML, which can open in a browser.
OPENABLE_SUFFIXES = frozenset(
    {
        ".md",
        ".txt",
        ".csv",
        ".tsv",
        ".json",
        ".yaml",
        ".yml",
        ".log",
        ".pdf",
        ".docx",
        ".xlsx",
        ".pptx",
        ".odt",
        ".ods",
        ".odp",
        ".rtf",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".bmp",
        ".wav",
        ".mp3",
    }
)

_MAX_PAGES = 12
_MAX_DOCUMENTS = 12
_MAX_FILES = 30
_PAGE_TITLE_RE = re.compile(r"^Page:\s*(?P<title>.+)$", re.MULTILINE)
_SEARCH_HIT_RE = re.compile(
    r"^\d+\.\s+(?P<title>.+)\n\s+(?P<url>https?://\S+)", re.MULTILINE
)


def is_openable(path: str) -> bool:
    """Whether *path* is a type the default app can open without running code."""
    return Path(path).suffix.lower() in OPENABLE_SUFFIXES


def search_hits(text: str) -> List[Dict[str, str]]:
    """The ``title``/``url`` of each hit in a ``search_web`` text result."""
    return [
        {
            "title": m.group("title").strip().removesuffix(PRIMARY_SOURCE_MARKER),
            "url": m.group("url"),
        }
        for m in _SEARCH_HIT_RE.finditer(text)
    ]


def _search_sources(data: Any) -> Optional[List[Any]]:
    """A ``search_web`` result's hits, from its text, from the summary a
    relayed turn carries, or from ``gaiacpp``'s structured ``results`` list;
    None when it is none of those."""
    if isinstance(data, str):
        return search_hits(data)
    if isinstance(data, dict):
        if isinstance(data.get("sources"), list):
            return data["sources"]
        if isinstance(data.get("results"), list):
            return data["results"]
    return None


def _payload(data: Any) -> Any:
    """A tool result as a dict when it is JSON, else as given."""
    if isinstance(data, str) and data.lstrip().startswith("{"):
        try:
            return json.loads(data)
        except ValueError:
            return data
    return data


def _host(url: Any) -> Optional[str]:
    if not isinstance(url, str):
        return None
    host = urlparse(url.strip()).hostname
    if not host:
        return None
    return host[4:] if host.startswith("www.") else host


def _ran(call: Mapping[str, Any]) -> bool:
    """Whether the tool body ran, so a refused or denied call contacted nothing."""
    data = call.get("data")
    if not isinstance(data, dict):
        return True
    return data.get(EXECUTED_KEY) is not False and data.get("status") != "denied"


def _web_url(url: Any) -> bool:
    """Whether *url* is an http(s) address the rail may link to."""
    return (
        isinstance(url, str)
        and urlparse(url.strip()).scheme.lower() in ("http", "https")
        and _host(url) is not None
    )


def _path_key(path: str) -> str:
    """Compare reported paths without opening any more files."""
    return os.path.normcase(os.path.normpath(path))


class TurnLedger:
    """Collects one turn's tool calls as the SSE handler sees them."""

    def __init__(self) -> None:
        self._calls: List[Dict[str, Any]] = []
        self._temporary: set[Path] = set()
        self._file_error = False
        self._pending_changes: Optional[List[str]] = None

    def tool_started(self, tool: str) -> None:
        self._calls.append({"tool": tool, "args": {}, "done": False})

    def tool_args(self, args: Mapping[str, Any]) -> None:
        if self._calls and not self._calls[-1]["done"]:
            self._calls[-1]["args"] = dict(args)

    def skill_files(self, tool: str, paths: List[Any]) -> None:
        """Attach the worker's confirmed writes only to that open skill call."""
        if (
            not self._calls
            or self._calls[-1]["done"]
            or self._calls[-1]["tool"] != tool
        ):
            return
        self._calls[-1]["skill_files"] = [
            path
            for path in paths
            if isinstance(path, str) and "\x00" not in path and os.path.isabs(path)
        ]

    def tool_result(self, data: Any, success: bool) -> None:
        if not self._calls or self._calls[-1]["done"]:
            return
        call = self._calls[-1]
        call["success"] = success
        call["data"] = _payload(data)
        # An unmarked repeat can turn out to be private. Outputs uses the
        # original arguments, so apply the same correction as the step.
        if success and (masked := private_memory_detail(call["tool"], call["data"])):
            call["args"] = masked
        call["done"] = True

    # ── Aggregation ─────────────────────────────────────────────────────

    def _finished(self) -> Iterable[Dict[str, Any]]:
        return (c for c in list(self._calls) if c.get("done"))

    def _pages(self) -> List[Dict[str, Any]]:
        read: Dict[str, Dict[str, Any]] = {}
        hits: Dict[str, Dict[str, Any]] = {}
        for call in self._finished():
            if not call["success"]:
                continue
            tool, data = call["tool"], call["data"]
            if tool in _PAGE_TOOLS:
                url = call["args"].get("url")
                if isinstance(data, dict):
                    url = data.get("url") or url
                if not _web_url(url):
                    continue
                title = data.get("title") if isinstance(data, dict) else None
                if title is None and isinstance(data, str):
                    match = _PAGE_TITLE_RE.search(data)
                    title = match.group("title").strip() if match else None
                read.setdefault(url, {"url": url, "title": title, "kind": "page"})
            elif tool == "search_web":
                for hit in _search_sources(data) or []:
                    url = hit.get("url") if isinstance(hit, dict) else None
                    if not _web_url(url):
                        continue
                    title = hit.get("title")
                    hits.setdefault(
                        url,
                        {
                            "url": url,
                            "title": title if isinstance(title, str) else None,
                            "kind": "search_result",
                        },
                    )
        # Search hits stand in only when the agent opened no page.
        pages = list(read.values()) or list(hits.values())
        return pages[:_MAX_PAGES]

    def _documents(self, display_names: Mapping[str, str]) -> List[Dict[str, Any]]:
        docs: Dict[str, Dict[str, Any]] = {}
        seen: set = set()
        for call in self._finished():
            data = call["data"]
            if not call["success"] or not isinstance(data, dict):
                continue
            chunks = data.get("chunks")
            if not isinstance(chunks, list) and call["tool"] in _DOCUMENT_QUERY_TOOLS:
                chunks = data.get("results")
            if not isinstance(chunks, list):
                continue
            for chunk in chunks:
                if not isinstance(chunk, dict):
                    continue
                source = chunk.get("source_file") or chunk.get("file")
                if not source:
                    continue
                path = str(source)
                base = Path(path).name
                entry = docs.setdefault(
                    path,
                    {
                        "name": display_names.get(base) or display_file_name(path),
                        "path": path,
                        "pages": [],
                        "passages": 0,
                    },
                )
                page = chunk.get("page")
                # Two queries in one turn often return the same passage.
                body = chunk.get("content")
                if body is None:
                    body = chunk.get("text")
                if body is None:
                    body = chunk.get("chunk_index")
                body = body if isinstance(body, (str, int)) else None
                key = (path, page if isinstance(page, int) else None, body)
                if body is None or key not in seen:
                    seen.add(key)
                    entry["passages"] += 1
                if isinstance(page, int) and page not in entry["pages"]:
                    entry["pages"].append(page)
        for entry in docs.values():
            entry["pages"].sort()
        return list(docs.values())[:_MAX_DOCUMENTS]

    def _sites(self) -> List[str]:
        sites: List[str] = []
        for call in self._finished():
            tool = call["tool"]
            if tool not in LIVE_DATA_TOOLS or not _ran(call):
                continue
            arg = LIVE_DATA_TOOLS[tool]
            if arg is None:
                # Only the built-in search (text result) has a known backend.
                searched = _search_sources(call["data"]) is not None
                host = _SEARCH_HOST if searched else None
            else:
                host = _host(call["args"].get(arg))
            if host and host not in sites:
                sites.append(host)
        return sites

    def written_files(self) -> List[str]:
        """Unique absolute paths written by finished tool calls so far in this turn."""
        return list(dict.fromkeys(self._written()))

    def has_file_results(self) -> bool:
        """A native write or index may have named a working copy."""
        return any(
            call["success"]
            and (
                call["tool"] in WRITE_TOOLS
                or call["tool"] in _INDEX_TOOLS
                or call["tool"] == "generate_3d_model"
                or call.get("skill_files")
            )
            for call in self._finished()
        )

    def finish_native_files(
        self, session_id: str, turn_id: str, *, stopped: bool = False
    ) -> None:
        """Save only delivered results. My work can outlive Undo history."""
        try:
            # Stop closes the relay before the sidecar finishes saving Undo.
            # This runs off the event loop. Only a stopped, pending write waits.
            pending: List[str] = []
            for delay in (0, 0.025, 0.075, 0.150):
                if delay:
                    time.sleep(delay)
                try:
                    hidden = file_snapshots.temporary_paths_for_turn(
                        session_id, turn_id
                    )
                except file_snapshots.SnapshotInProgress as exc:
                    if not stopped:
                        raise
                    pending = exc.paths
                    continue
                self._temporary = {Path(os.path.realpath(p)) for p in hidden}
                return
            # The tool results are already confirmed. Keep those files and the
            # rest of the stopped answer even if working copies may be among them.
            # Prioritize the last reports so early drafts cannot fill every slot.
            self._pending_changes = pending
            logger.warning(
                "Undo still pending after the answer was cut short. Keeping reported files."
            )
        except (file_snapshots.SnapshotError, OSError, ValueError) as exc:
            logger.error("Could not check this turn's file list: %s", exc)
            self._file_error = True

    def _written(self) -> List[str]:
        paths: List[str] = []
        for call in self._finished():
            if not call["success"]:
                continue
            paths.extend(call.get("skill_files", ()))
            data = call["data"]
            if call["tool"] == "generate_3d_model":
                # Only the saved GLB belongs in Outputs, never the input image.
                if isinstance(data, dict) and data.get("status") == "success":
                    model = data.get("model_path")
                    if (
                        isinstance(model, str)
                        and os.path.isabs(model)
                        and model.lower().endswith(".glb")
                    ):
                        paths.append(model)
                continue
            if call["tool"] not in WRITE_TOOLS:
                continue
            path = call["args"].get("file_path")
            if isinstance(data, dict):
                resolved = data.get("file_path") or data.get("path")
                if isinstance(resolved, str):
                    path = resolved
            if isinstance(path, str) and os.path.isabs(path):
                paths.append(path)
        return paths

    @staticmethod
    def _collect_indexed_result(data: Any, found: Dict[str, int]) -> None:
        if not isinstance(data, dict) or data.get("status") != "success":
            return
        path = data.get("file_path")
        if isinstance(path, str) and os.path.isabs(path):
            chunks = data.get("num_chunks")
            # An "already indexed" retry can omit the count reported on completion.
            found[path] = chunks if isinstance(chunks, int) else found.get(path, 0)
        TurnLedger._collect_indexed_items(data.get("indexed"), found)

    @staticmethod
    def _collect_indexed_items(indexed: Any, found: Dict[str, int]) -> None:
        if not isinstance(indexed, list):
            return
        for item in indexed:
            if not isinstance(item, dict):
                continue
            item_path = item.get("file")
            if isinstance(item_path, str) and os.path.isabs(item_path):
                chunks = item.get("chunks")
                found[item_path] = chunks if isinstance(chunks, int) else 0

    def indexed_documents(self) -> List[Tuple[str, int]]:
        """``(path, chunks)`` for each file ``index_document`` indexed this turn.

        The path is the tool's resolved one; a call whose result names none
        (it failed, or it is still indexing in the background) is left out.
        """
        found: Dict[str, int] = {}
        for call in self._finished():
            data = call["data"]
            if call["tool"] == "index_documents" and isinstance(data, dict):
                # The batch names what it indexed even when another file failed.
                self._collect_indexed_items(data.get("indexed"), found)
                continue
            if not call["success"]:
                continue
            if call["tool"] == "index_document":
                self._collect_indexed_result(data, found)
            elif call["tool"] == "index_documents" and isinstance(data, list):
                for entry in data:
                    if isinstance(entry, dict):
                        self._collect_indexed_result(entry.get("result"), found)
        return list(found.items())

    def unreadable_documents(self) -> List[Tuple[str, str]]:
        """``(path, reason)`` for each file ``index_document`` failed on this turn.

        A file a later call in the turn did index is left out.
        """
        failed: Dict[str, str] = {}
        for call in self._finished():
            if call["tool"] != "index_document":
                continue
            data = call["data"]
            path = call["args"].get("file_path") or call["args"].get("path")
            if isinstance(data, dict) and isinstance(data.get("file_path"), str):
                path = data["file_path"]
            if not isinstance(path, str) or not os.path.isabs(path):
                continue
            ok = call["success"] and not (
                isinstance(data, dict) and data.get("status") == "error"
            )
            if ok:
                failed.pop(path, None)
                continue
            reason = data.get("error") if isinstance(data, dict) else data
            failed[path] = str(reason or "").removeprefix("error: ").strip()
        return list(failed.items())

    def _reported_after_stop(self, candidates: Dict[str, str]) -> Iterable[str]:
        """Rank only tool-confirmed paths. A pending change is never proof of a write."""

        # Undo includes command results, but keeps each path at its first
        # change. Direct tools report re-edits. Take turns so neither list
        # can use up all 30 slots before the other contributes.
        def matches(paths: List[str]) -> Iterable[str]:
            for path in reversed(paths):
                key = _path_key(path)
                if key in candidates:
                    yield key

        changes = matches(self._pending_changes or [])
        writes = matches(self._written())
        for pair in zip_longest(changes, writes):
            for key in pair:
                if key is not None and key in candidates:
                    yield candidates.pop(key)
        yield from candidates.values()

    def _produced(self, attached_documents: Iterable[str]) -> List[Dict[str, Any]]:
        """Things the turn made besides files: images, indexed documents,
        memories and schedules, for the session panel's Outputs (#5277)."""
        out: List[Dict[str, Any]] = []
        # Inputs and temporary indexes do not take up a delivered document's slot.
        seen_documents = {Path(os.path.realpath(p)) for p in attached_documents}
        seen_documents.update(self._temporary)
        documents_left = _MAX_FILES
        pending_index: Dict[str, str] = {}

        def add_documents(paths: Iterable[Any]) -> None:
            nonlocal documents_left
            for path in paths:
                if not documents_left:
                    break
                if not isinstance(path, str) or not path:
                    continue
                path = os.path.expanduser(path)
                key = Path(os.path.realpath(path))
                if key in seen_documents:
                    continue
                seen_documents.add(key)
                documents_left -= 1
                out.append({"kind": "document", "name": key.name, "path": path})

        for call in self._finished():
            tool, args, data = call["tool"], call["args"], call["data"]
            status = data.get("status") if isinstance(data, dict) else None
            if not call["success"] or status in ("error", "skipped"):
                continue
            if tool in ("generate_image", "edit_image", "upscale_image") and isinstance(
                data, dict
            ):
                # The preview names the first result. Outputs lists the entire
                # batch exactly once, without exposing the user's source file.
                paths = data.get("image_paths")
                images = [data.get("image_path")]
                if isinstance(paths, list):
                    images.extend(paths)
                for path in dict.fromkeys(
                    p for p in images if isinstance(p, str) and p
                ):
                    if path != data.get("source_image"):
                        out.append(
                            {
                                "kind": "image",
                                "name": Path(path).name,
                                "path": path,
                                "detail": args.get("prompt"),
                            }
                        )
            elif tool in _AUDIO_TOOLS and isinstance(data, dict):
                kept = data.get("audio_path")
                saved = data.get("saved_to")
                # The user's copy is the one to open; GAIA's own is for the player.
                path = saved if isinstance(saved, str) and saved else kept
                if isinstance(path, str) and path:
                    item = {
                        "kind": "audio",
                        "name": Path(path).name,
                        "path": path,
                        "detail": args.get("prompt"),
                    }
                    if path != kept and isinstance(kept, str):
                        item["copy_of"] = kept
                    out.append(item)
            elif tool == "dictate_document" and isinstance(data, dict):
                kept = data.get("audio_path")
                path = data.get("file_path") or kept
                if isinstance(path, str) and path:
                    source = args.get("file_path")
                    item = {
                        "kind": "audio",
                        "name": Path(path).name,
                        "path": path,
                        "detail": (
                            Path(source).name if isinstance(source, str) else None
                        ),
                    }
                    if path != kept and isinstance(kept, str):
                        item["copy_of"] = kept
                    out.append(item)
            elif tool in _INDEX_TOOLS and status != "in_progress":
                if self._file_error:
                    continue
                indexed: Dict[str, int] = {}
                if tool == "index_document":
                    self._collect_indexed_result(data, indexed)
                # The native tool accepts a folder and reports each file it indexed.
                candidates = indexed or (args.get(_INDEX_TOOLS[tool]),)
                if self._pending_changes is None:
                    add_documents(candidates)
                else:
                    for path in candidates:
                        if isinstance(path, str) and path:
                            pending_index[_path_key(path)] = path
            elif tool == "remember" and isinstance(args.get("fact"), str):
                out.append(
                    {
                        "kind": "memory",
                        "name": args["fact"][:120],
                        "detail": args.get("category"),
                        "ref": (
                            data.get("knowledge_id") if isinstance(data, dict) else None
                        ),
                    }
                )
            elif tool == "schedule_send":
                out.append(
                    {
                        "kind": "schedule",
                        "name": str(args.get("subject") or "Scheduled email"),
                        "detail": args.get("send_at"),
                    }
                )
            elif tool in _SHELL_TOOLS:
                command = args.get("command")
                match = (
                    _SCHEDULE_ADD_RE.search(command)
                    if isinstance(command, str)
                    else None
                )
                if match:
                    out.append(
                        {
                            "kind": "schedule",
                            "name": match.group("name")
                            or match.group("n2")
                            or match.group("n3")
                            or "Scheduled task",
                            "detail": command[:200],
                        }
                    )
        if pending_index:
            add_documents(self._reported_after_stop(pending_index))
        # A folder can fill the document allowance in one call. Preserve the
        # order of the other results and give them their own allowance.
        other_left = _MAX_FILES
        kept = []
        for item in out:
            if item["kind"] != "document":
                if not other_left:
                    continue
                other_left -= 1
            kept.append(item)
        return kept

    def live_data(self) -> Dict[str, int]:
        calls = [
            c for c in self._finished() if c["tool"] in LIVE_DATA_TOOLS and _ran(c)
        ]
        return {
            "attempted": len(calls),
            "failed": sum(1 for c in calls if not c["success"]),
        }

    def summary(
        self,
        *,
        location: Optional[InferenceLocation],
        written_files: Iterable[str] = (),
        attached_documents: Iterable[str] = (),
        display_names: Optional[Mapping[str, str]] = None,
        usage: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        """The turn summary the side rail renders.

        ``location`` is where this turn's model actually ran; ``None`` when it
        could not be determined, which the rail reports rather than assuming
        this PC. ``written_files`` are paths the agent's own completion
        evidence saw written (scripts included); ``display_names`` maps an
        upload copy's file name to the name the user attached it under.
        ``attached_documents`` are the files the chat had before this turn.
        """
        documents = self._documents(display_names or {})
        files: List[Dict[str, Any]] = []
        seen = set()
        # Match resolved paths as the Outputs panel does, before the summary's
        # file limit. Otherwise intermediate copies can crowd out the result.
        paths: Iterable[str] = [*written_files, *self._written()]
        if self._pending_changes is not None:
            paths = self._reported_after_stop({_path_key(path): path for path in paths})
        for path in paths:
            if self._file_error or len(files) == _MAX_FILES:
                break
            key = _path_key(path)
            if key in seen or not os.path.isfile(path):
                continue
            seen.add(key)
            if self._temporary and Path(os.path.realpath(path)) in self._temporary:
                continue
            files.append(
                {
                    "path": path,
                    "name": Path(path).name,
                    "openable": is_openable(path),
                    "mtime": os.path.getmtime(path),
                }
            )
        out: Dict[str, Any] = {
            "pages": self._pages(),
            "documents": documents,
            "files": files,
            "sites": self._sites(),
            "outputs": self._produced(attached_documents),
            "live_data": self.live_data(),
            "cost": _cost(location, usage or {}),
        }
        if self._file_error:
            out["error"] = "GAIA couldn’t verify which files this answer produced."
        if location is not None:
            out["model"] = {
                "remote": location.remote,
                "provider": location.provider,
                "provider_name": location.display,
                "name": location.model_name,
            }
        return out


def _cost(
    location: Optional[InferenceLocation], usage: Mapping[str, Any]
) -> Dict[str, Any]:
    """What the turn cost: nothing on this PC, a list-price estimate in the cloud."""
    if location is None:
        return {"kind": "unknown"}
    if not location.remote:
        return {"kind": "local"}
    # Only Fireworks publishes a rate card GAIA carries.
    if location.provider != "fireworks":
        return {"kind": "unknown"}
    # Lazy: the rate card lives with the benchmark's metering code.
    from gaia.eval.bench.metering import price, rate_card

    input_tokens = usage.get("input_tokens")
    output_tokens = usage.get("tokens")
    if not isinstance(input_tokens, int) or not isinstance(output_tokens, int):
        # A stopped stream ends before the provider reports its usage.
        return {"kind": "unreported" if rate_card(location.model) else "unknown"}
    cached = usage.get("cached_tokens")
    cached = cached if isinstance(cached, int) else 0
    usd = price(location.model, input_tokens, cached, output_tokens)
    if usd is None:
        return {"kind": "unknown"}
    return {"kind": "estimate", "usd": round(usd, 6)}


def upload_display_names(message: str) -> Dict[str, str]:
    """Upload copy file name -> the name the user attached it as (#5183).

    The composer links each attachment as ``[original.pdf](<uploads>/<copy>.pdf)``,
    so the link label is the only place the original name survives.
    """
    from gaia.ui.utils import uploads_dir

    root = os.path.normcase(str(uploads_dir().resolve())) + os.sep
    names: Dict[str, str] = {}

    def remember(label: str, target: str) -> None:
        # The old pattern required a non-empty, single-line label.
        if not label or "\n" in label:
            return
        base = re.split(r"[\\/]", target)[-1]
        # A Windows link may use either slash and any letter case.
        local = os.path.normcase(os.path.normpath(target)).startswith(root)
        if local or target.startswith("/api/files/uploads/"):
            names[base] = label.strip()

    strip_markdown_links(message, target_allows_whitespace=False, on_link=remember)
    return names
