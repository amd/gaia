# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Scenario-local diagnostics for synthetic CI runs, never a raw prompt dump."""

import asyncio
import os
import re
import sys
from itertools import zip_longest

import aiohttp
import requests

from gaia.eval.provider_fault import CONTROL_PREFIX, PROVIDER_FAULT_URL_ENV, user_key
from gaia.llm.lemonade_logs import read_log_stream

_READ_ERRORS = (
    requests.RequestException,
    aiohttp.ClientError,
    OSError,
    asyncio.TimeoutError,
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
)


def _get(url):
    # No proxy, redirects or .netrc credentials on this loopback control path.
    with requests.Session() as session:
        session.trust_env = False
        response = session.get(url, timeout=3, allow_redirects=False)
        response.raise_for_status()
        return response.json()


def _is_integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _snapshot(url, port, after):
    async def read():
        return await asyncio.wait_for(read_log_stream(url, port, None, after=after), 5)

    entries = asyncio.run(read())
    if any(not _is_integer(row.get("seq")) for row in entries):
        raise ValueError("Missing server log sequence")
    return sorted(
        (row for row in entries if row["seq"] > after), key=lambda r: r["seq"]
    )


def _server_event(row):
    # Even tags, timestamps and error details can be free text. Emit fixed
    # labels only, never fragments extracted from a shared server's output.
    severity = row.get("severity")
    line = row.get("line")
    return {
        "seq": row["seq"],
        "severity": (
            severity
            if severity in ("Info", "Warn", "Warning", "Error", "Debug")
            else "other"
        ),
        "event": next(
            (
                label
                for label in (
                    "chat/completions",
                    "prompt eval time",
                    "eval time",
                    "cache",
                )
                if isinstance(line, str) and label in line
            ),
            "other",
        ),
    }


def _matches(requests_seen, turns):
    by_key = {}
    for index, turn in enumerate(turns, 1):
        text = turn.get("user_message")
        if isinstance(text, str) and text:
            by_key.setdefault(user_key(text), []).append(index)
    records = []
    for row in requests_seen:
        public = {
            key: row[key]
            for key in (
                "seq",
                "status",
                "pending",
                "upstream_error",
                "bytes",
                "messages",
                "stream",
                "memory_context",
            )
            if isinstance(row.get(key), (int, bool))
        }
        public["matching_turns"] = by_key.get(row.get("user_key"), [])
        records.append(public)
    return records


def begin(tags=()):
    """Take cursors before the driver starts. Local and live evals opt out."""
    url = os.environ.get(PROVIDER_FAULT_URL_ENV, "")
    if (
        "live" in tags
        or not os.environ.get("EVAL_LANE")
        or url != os.environ.get("LEMONADE_BASE_URL")
        or not re.fullmatch(r"http://127\.0\.0\.1:\d+", url)
    ):
        return None
    cursor = {"url": url}
    try:
        state = _get(url + CONTROL_PREFIX + "/state")
        if not state.get("recording_id"):
            return None
        cursor.update(
            request_seq=state["request_seq"], recording_id=state["recording_id"]
        )
        port = _get(url + "/api/v1/health").get("websocket_port")
        if _is_integer(port) and 0 < port <= 65535:
            entries = _snapshot(url, port, 0)
            cursor.update(port=port, after=max((r["seq"] for r in entries), default=0))
        else:
            cursor["reason"] = "no_stream"
    except _READ_ERRORS as exc:
        cursor["reason"] = type(exc).__name__
    return cursor


def record_driver(cursor, scenario, result):
    """Compare the original report before the runner sets its own scenario id."""
    if cursor is None or result.get("status") not in (
        "PASS",
        "FAIL",
        "BLOCKED_BY_ARCHITECTURE",
    ):
        return
    planned = scenario.get("turns", [])
    reported = result.get("turns", [])
    if not isinstance(planned, list) or not isinstance(reported, list):
        return
    check = {
        "scenario_id_matches": result.get("scenario_id") == scenario["id"],
        "expected_turns": len(planned),
        "reported_turns": len(reported),
    }
    # matching_turns refers to list positions. Never copy a driver's arbitrary
    # turn label, scenario id or text into the diagnostic.
    for position, pair in enumerate(zip_longest(planned, reported), 1):
        if any(
            not isinstance(turn, dict)
            or not _is_integer(turn.get("turn"))
            or turn["turn"] != position
            for turn in pair
        ):
            check["first_turn_mismatch"] = position
            break
    cursor["driver"] = check


def finish(cursor, result):
    """Keep partial evidence and report missing data without altering scores."""
    result.pop("model_log", None)  # The driver cannot supply this evidence.
    if cursor is None:
        return
    url = cursor["url"]
    log = result["model_log"] = {}
    if "driver" in cursor:
        log["driver"] = cursor["driver"]
    try:
        seq = cursor["request_seq"]
        state = _get(url + CONTROL_PREFIX + "/state")
        if (
            state["recording_id"] != cursor["recording_id"]
            or state["request_seq"] < seq
        ):
            raise ValueError("Eval proxy restarted")
        seen = [r for r in state["requests"] if r["seq"] > seq]
        log["requests"] = _matches(seen, result.get("turns", []))
        log["requests_dropped"] = state["request_seq"] - seq - len(seen)
        if not seen:
            log["request_error"] = "no_forwarded_requests"
    except _READ_ERRORS as exc:
        log["request_error"] = type(exc).__name__
    if "reason" in cursor:
        log["server_error"] = cursor["reason"]
    else:
        try:
            entries = _snapshot(url, cursor["port"], cursor["after"])
            log["server"] = [_server_event(row) for row in entries[-256:]]
            if entries:
                log["server_dropped"] = (
                    entries[-1]["seq"] - cursor["after"] - len(log["server"])
                )
            else:
                log["server_error"] = "empty_snapshot"
        except _READ_ERRORS as exc:
            log["server_error"] = type(exc).__name__
    for source in ("request", "server"):
        if reason := log.get(source + "_error"):
            print(
                f"[WARN] Eval model {source} log unavailable ({reason})",
                file=sys.stderr,
            )
