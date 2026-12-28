# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Everything one chat produced, for the session panel's Outputs (#5277).

Built from what is already recorded per turn — each answer's turn summary
(files, images, indexed documents, memories, schedules) and the undo
snapshots (created, edited and deleted files, and whether the turn was
undone). Documents the user attached are inputs, so they stay out. Nothing is
polled: the panel asks when it opens and when a turn ends.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from gaia.agents.base import file_snapshots

from .database import ChatDatabase
from .turn_summary import is_openable

_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg"})
#: Documents and data meant to leave GAIA: reports, tables, slides.
_EXPORT_SUFFIXES = frozenset(
    {".pdf", ".docx", ".xlsx", ".pptx", ".csv", ".tsv", ".odt", ".ods", ".odp", ".rtf"}
)


def _file_kind(path: str) -> str:
    suffix = Path(path).suffix.lower()
    if suffix in _IMAGE_SUFFIXES:
        return "image"
    if suffix in _EXPORT_SUFFIXES:
        return "export"
    return "file"


def _ts(value: Optional[str]) -> Optional[str]:
    """One UTC format for every source: ``YYYY-MM-DD HH:MM:SS``."""
    return value.replace("T", " ")[:19] if value else None


def _key(path: str) -> str:
    # Undo records the resolved path, including junctions on Windows.
    if os.path.isabs(path):
        path = os.path.realpath(path)
    return os.path.normcase(os.path.normpath(path))


def _file_order(item: Dict[str, Any]) -> tuple[bool, str, int]:
    # Only show an undone write when the chat has no live change left for this path.
    return item["state"] != "undone", item["created_at"] or "", item["message_id"] or 0


def _item(
    kind: str,
    name: str,
    *,
    message_id: Optional[int],
    created_at: Optional[str],
    path: Optional[str] = None,
    detail: Optional[str] = None,
    change: Optional[str] = None,
    undone: bool = False,
    ref: Optional[str] = None,
) -> Dict[str, Any]:
    exists = os.path.exists(path) if path else None
    if undone:
        state = "undone"
    elif path and change != "deleted" and not exists:
        state = "gone"
    else:
        state = "present"
    on_disk = bool(path) and kind in ("file", "export", "image", "audio", "document")
    return {
        "id": f"{kind}:{message_id}:{_key(path) if path else ref or name}",
        "kind": kind,
        "name": name,
        "path": path,
        "detail": detail,
        "message_id": message_id,
        "created_at": _ts(created_at),
        "change": change,
        "state": state,
        # Opening runs nothing: scripts and web pages only show in their folder.
        "openable": on_disk and state == "present" and is_openable(path),
        "revealable": on_disk and state == "present" and bool(exists),
    }


def output_history(
    db: ChatDatabase, session_id: str
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Match each file tool write to Undo before showing it as an output or document."""
    turns = file_snapshots.list_turns(session_id, include_temporary_paths=True)
    hidden: Dict[int, set[str]] = {}
    for turn in turns:
        for path in turn.get("temporary_paths", ()):
            hidden.setdefault(turn["message_id"], set()).add(_key(path))
    answers = db.get_turn_summaries(session_id)
    # Another answer may have delivered a file at the same path.
    for answer in answers:
        paths = hidden.get(answer["id"])
        summary = answer["summary"]
        if paths and summary.get("files"):
            summary["files"] = [
                f for f in summary["files"] if _key(f["path"]) not in paths
            ]
    return turns, answers


def command_outputs(turn: Dict[str, Any]) -> List[str]:
    """Files seen changing in a command's folder, possibly written by another app."""
    return [
        path
        for work in turn["untracked"]
        if work["kind"] == "shell"
        for path in work.get("paths") or ()
    ]


def changes_with_aliases(db: ChatDatabase, session_id: str) -> List[Dict[str, Any]]:
    """Link a summary spelling only to a path recorded in that same answer."""
    turns = file_snapshots.list_turns(session_id)
    messages = [
        turn["message_id"]
        for turn in turns
        if turn["message_id"] and (turn["files"] or command_outputs(turn))
    ]
    reported = db.reported_file_paths(session_id, messages)
    for turn in turns:
        paths = reported.get(turn["message_id"])
        if not paths:
            continue
        recorded = [f["path"] for f in turn["files"]] + command_outputs(turn)
        targets = {os.path.normcase(os.path.normpath(p)): p for p in recorded}
        for path in paths:
            if not os.path.isabs(path) or "\0" in path:
                continue
            if os.path.normcase(os.path.normpath(path)) in targets:
                continue
            # Undo already stores resolved paths. Only consult the filesystem
            # for a different spelling, never once per generated file.
            target = targets.get(_key(path))
            if target:
                turn.setdefault("aliases", {})[path] = target
    return turns


def list_outputs(db: ChatDatabase, session_id: str) -> Dict[str, Any]:
    """Everything the chat produced, newest first."""
    times = db.get_message_times(session_id)
    turns, answers = output_history(db, session_id)
    # Per answer: what each file went through, and whether the turn was undone.
    changes: Dict[tuple, Dict[str, Any]] = {}
    for turn in turns:
        for f in turn["files"]:
            changes[(turn["message_id"], _key(f["path"]))] = {
                "path": f["path"],
                # A running turn reports "pending" until it ends.
                "change": f["change"] if f["change"] != "pending" else None,
                "undone": bool(turn["restored_at"]),
                "at": turn["finished_at"] or turn["started_at"],
            }
        for path in command_outputs(turn):
            changes.setdefault(
                (turn["message_id"], _key(path)),
                {
                    "path": path,
                    "change": None,
                    "observed_only": True,
                    "undone": False,
                    "at": turn["finished_at"] or turn["started_at"],
                },
            )

    items: List[Dict[str, Any]] = []
    newest_file: Dict[str, Dict[str, Any]] = {}
    observed: Dict[str, Dict[str, Any]] = {}
    spellings: Dict[str, set[str]] = {}
    seen_writes = set()
    cached_media = set()

    def keep_file(key: str, item: Dict[str, Any]) -> None:
        target = observed if item.get("observed_only") else newest_file
        current = target.get(key)
        if current is None or _file_order(item) >= _file_order(current):
            target[key] = item

    def add_file(
        path: str,
        message_id: Optional[int],
        at: Optional[str],
        *,
        observed_only: bool = False,
    ) -> None:
        key = _key(path)
        # A summary can name a linked folder while Undo records its target.
        # Match here, before deduplication, without resolving user input from
        # a client or asking the renderer to guess from a leaf name.
        spellings.setdefault(key, set()).add(path)
        # Two spellings in one turn share one undo record.
        if (message_id, key) in seen_writes:
            return
        seen_writes.add((message_id, key))
        recorded = changes.pop((message_id, key), None)
        if recorded:
            path = recorded["path"]
            spellings[key].add(path)
        item = _item(
            _file_kind(path),
            Path(path).name,
            path=path,
            message_id=message_id,
            created_at=at,
            change=recorded["change"] if recorded else None,
            undone=bool(recorded and recorded["undone"]),
        )
        if observed_only:
            item["observed_only"] = True
        keep_file(key, item)

    for answer in answers:
        mid, at, summary = answer["id"], answer["created_at"], answer["summary"]
        # Keep the media row and its undo state even when the file list
        # also includes the same write or its cached original.
        for out in summary.get("outputs") or []:
            undone = False
            media_key = None
            if out["kind"] in ("image", "audio") and out.get("path"):
                media_key = _key(out["path"])
                key = (mid, media_key)
                recorded = changes.pop(key, None)
                undone = bool(recorded and recorded["undone"])
                seen_writes.add(key)
                if out.get("copy_of"):
                    original = (mid, _key(out["copy_of"]))
                    seen_writes.add(original)
                    changes.pop(original, None)
                    if not undone:
                        cached_media.add(original[1])
            item = _item(
                out["kind"],
                out["name"],
                path=out.get("path"),
                detail=out.get("detail"),
                message_id=mid,
                created_at=at,
                ref=out.get("ref"),
                undone=undone,
            )
            if media_key is not None:
                keep_file(media_key, item)
            else:
                items.append(item)
        for f in summary.get("files") or []:
            add_file(f["path"], mid, at)
    # Files a turn changed that its summary doesn't list: deletions, and work
    # whose summary was not recorded.
    for (mid, _), recorded in list(changes.items()):
        # A tool summary or an Undo entry is stronger evidence than a
        # directory timestamp. Only unmatched observations need the label.
        add_file(
            recorded["path"],
            mid,
            times.get(mid) if mid else recorded["at"],
            observed_only=recorded.get("observed_only", False),
        )
    # Files written during a still-running turn, before its record is finished.
    from ._chat_helpers import active_turn_written_files

    active_paths = active_turn_written_files(session_id)
    if active_paths:
        now_ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        for path in active_paths:
            existing = newest_file.get(_key(path))
            if existing is None or existing["message_id"] is not None:
                add_file(path, None, now_ts)
    # A later folder scan must not displace a recorded write. A new file
    # at a path GAIA deleted is a separate file, with no recorded author.
    for key, item in observed.items():
        if key in cached_media:
            continue
        current = newest_file.get(key)
        if (
            current is None
            or current["state"] == "undone"
            or (
                current["change"] == "deleted"
                and item["state"] == "present"
                and _file_order(item) > _file_order(current)
            )
        ):
            newest_file[key] = item
    # An index points to the same file. Keep its write, with Open here and Undo.
    items = [
        item
        for item in items
        if item["kind"] != "document"
        or not item["path"]
        or _key(item["path"]) not in newest_file
    ]
    for key, item in newest_file.items():
        names = spellings.get(key)
        if names:
            names.discard(item["path"])
            if names:
                item["aliases"] = sorted(names)
        items.append(item)

    items.sort(
        key=lambda i: (i["created_at"] or "", i["message_id"] or 0), reverse=True
    )
    return {"session_id": session_id, "items": items}
