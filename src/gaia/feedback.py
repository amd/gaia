# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Send feedback to the GAIA team at amd-gaia.ai.

The Agent UI's Send feedback dialog and ``gaia feedback`` both end here. The
message, the system details and, only when the user ticks the box, the current
chat are redacted on this PC (secrets and the home folder) and posted to the
intake that the amd-gaia.ai admin dashboard triages (``workers/admin``).
"""

from __future__ import annotations

import json
import os
import platform
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple
from urllib.parse import urlparse

FEEDBACK_URL = "https://amd-gaia.ai/api/feedback"
#: Where people write about issues, collaboration or feature requests (as the README says).
HELP_EMAIL = "gaia@amd.com"
KINDS = ("bug", "idea", "praise")
# The intake's own limits (workers/admin/src/feedback.ts); checked here so the
# user hears about them before anything is sent.
MAX_MESSAGE = 5000
MAX_EMAIL = 254
MAX_META = 200
MAX_TRANSCRIPT = 200_000
MAX_LOGS = 100_000
#: The whole request, in UTF-8 bytes; a long chat is trimmed further to fit.
MAX_BODY = 1_500_000
#: How many of a chat's newest messages a transcript covers.
TRANSCRIPT_MESSAGES = 200
#: The newest lines of each log a report carries.
LOG_LINES = 200
LOG_SOURCES = ("gaia", "agent")
TIMEOUT_S = 20

_TRIMMED = "[earlier part of the chat left out to fit]\n\n"
_EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")
_TRIMMED_LOGS = "[earlier log lines left out to fit]\n\n"


class FeedbackError(Exception):
    """Feedback was not sent; *status* is the HTTP status a UI should answer with."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@dataclass
class FeedbackResult:
    id: int
    duplicate: bool


def feedback_url() -> str:
    """Where feedback goes: amd-gaia.ai, or ``GAIA_FEEDBACK_URL`` for a local intake."""
    url = os.environ.get("GAIA_FEEDBACK_URL", "").strip() or FEEDBACK_URL
    parsed = urlparse(url)
    local = parsed.hostname in ("localhost", "127.0.0.1", "::1")
    if parsed.scheme != "https" and not (parsed.scheme == "http" and local):
        raise FeedbackError(
            f"GAIA_FEEDBACK_URL={url!r} is not an https URL (plain http is allowed "
            "only for localhost). Unset it to send to amd-gaia.ai.",
            status=500,
        )
    return url


def _known_secrets() -> Tuple[str, ...]:
    """GAIA's saved keys and secret env values, removed even where no pattern spots them."""
    from gaia.llm.lemonade_logs import known_secrets

    secrets, _note = known_secrets()
    return tuple(secrets)


def _redact(text: str) -> str:
    from gaia.llm.failure_record import redact

    return redact(text, _known_secrets())


def _clip(value: Optional[str], limit: int = MAX_META) -> Optional[str]:
    if value is None:
        return None
    value = str(value).strip()
    return value[:limit] or None


def _harness() -> str:
    from gaia.config import GaiaConfig, GaiaConfigError

    try:
        return GaiaConfig.load().flagship_agent or "gaiapy"
    except GaiaConfigError as e:
        # A broken config is often the very thing being reported; say so instead of guessing.
        return f"unknown (config.json unreadable: {e})"


def system_meta(
    surface: str, locale: Optional[str] = None, model: Optional[str] = None
) -> Dict[str, Optional[str]]:
    """The non-personal details sent with every report."""
    from gaia.version import __version__

    system = platform.system()
    os_name = f"{system} {platform.release()}".strip()
    if system == "Windows":
        os_name = f"Windows {platform.version()}"
    elif system == "Darwin":
        os_name = f"macOS {platform.mac_ver()[0]}"
    return {
        "app_version": _clip(__version__),
        "os": _clip(os_name),
        "arch": _clip(platform.machine()),
        "model": _clip(_redact(model)) if model else None,
        "harness": _clip(_redact(_harness())),
        "surface": _clip(surface),
        "locale": _clip(locale),
    }


def _message_text(msg: Mapping[str, Any]) -> str:
    content = msg.get("content") or ""
    steps = msg.get("agent_steps") or []
    tools = [
        s.get("tool")
        for s in steps
        if isinstance(s, dict) and s.get("type") == "tool" and s.get("tool")
    ]
    errors = [
        s.get("label") or s.get("detail")
        for s in steps
        if isinstance(s, dict) and s.get("type") == "error"
    ]
    if tools:
        content = f"{content}\n(tools used: {', '.join(dict.fromkeys(tools))})".strip()
    for err in filter(None, errors):
        content = f"{content}\n(error: {err})".strip()
    return content


def format_transcript(
    messages: Iterable[Mapping[str, Any]], title: Optional[str] = None
) -> str:
    """A chat as plain text, redacted, newest part kept when it is too long."""
    parts: List[str] = []
    if title:
        parts.append(f"Chat: {title}\n")
    for msg in messages:
        role = msg.get("role") or "?"
        when = (msg.get("created_at") or "")[:19].replace("T", " ")
        parts.append(
            f"--- {role}{f' ({when})' if when else ''}\n{_message_text(msg)}\n"
        )
    text = _redact("\n".join(parts)).strip()
    if len(text) > MAX_TRANSCRIPT:
        text = _TRIMMED + text[-(MAX_TRANSCRIPT - len(_TRIMMED)) :]
    return text


def recent_logs(error: Optional[str] = None) -> str:
    """The error the user saw, then the newest lines of GAIA's logs, redacted."""
    from gaia.log_reader import read_log_file
    from gaia.log_sources import find_file

    secrets = _known_secrets()
    parts: List[str] = []
    if error and error.strip():
        parts.append(f"Error shown:\n{error.strip()}")
    for source in LOG_SOURCES:
        found = find_file(source, None)
        if found is None:
            parts.append(f"--- {source} log: nothing written yet")
            continue
        read = read_log_file(found.path, limit=LOG_LINES, secrets=secrets)
        if not read.available:
            parts.append(
                f"--- {source} log ({found.name}): {read.reason or 'unreadable'}"
            )
            continue
        lines = "\n".join(line.text for line in read.lines)
        parts.append(
            f"--- {source} log ({found.name}), last {len(read.lines)} lines\n{lines}"
        )
    text = _redact("\n\n".join(parts)).strip()
    if len(text) > MAX_LOGS:
        text = _TRIMMED_LOGS + text[-(MAX_LOGS - len(_TRIMMED_LOGS)) :]
    return text


def encode(payload: Mapping[str, Any]) -> bytes:
    """The request body: UTF-8 as is, so Arabic costs 2 bytes a letter, not 6."""
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _fit(payload: Dict[str, Any]) -> None:
    """Trim the oldest part of the chat, then of the logs, until the body fits MAX_BODY."""
    for field, marker in (("transcript", _TRIMMED), ("logs", _TRIMMED_LOGS)):
        while field in payload and len(encode(payload)) > MAX_BODY:
            over = len(encode(payload)) - MAX_BODY
            text = payload[field]
            # A character is at most 4 bytes, so over // 4 is the fewest to drop.
            cut = max(over // 4 + len(marker), 1024)
            if cut >= len(text):
                del payload[field]
            else:
                payload[field] = marker + text[cut:]
    if len(encode(payload)) > MAX_BODY:
        raise FeedbackError(
            f"The feedback is over {MAX_BODY:,} bytes even without attachments."
        )


def build_payload(
    message: str,
    *,
    kind: Optional[str] = None,
    email: Optional[str] = None,
    transcript: Optional[str] = None,
    logs: Optional[str] = None,
    meta: Optional[Mapping[str, Optional[str]]] = None,
) -> Dict[str, Any]:
    """The JSON the intake accepts; raises FeedbackError (400) on what it would refuse."""
    text = _redact((message or "").strip())
    if not text:
        raise FeedbackError("Write what happened or what you'd like before sending.")
    if len(text) > MAX_MESSAGE:
        raise FeedbackError(
            f"The message is {len(text):,} characters; shorten it to {MAX_MESSAGE:,} or fewer."
        )
    if kind is not None and kind not in KINDS:
        raise FeedbackError(f"kind must be one of {', '.join(KINDS)}, not {kind!r}.")
    payload: Dict[str, Any] = {"message": text}
    if kind:
        payload["kind"] = kind
    email = (email or "").strip()
    if email:
        # The intake's own rule (workers/admin/src/feedback.ts EMAIL).
        if len(email) > MAX_EMAIL or not _EMAIL.fullmatch(email):
            raise FeedbackError(f"{email!r} doesn't look like an email address.")
        payload["email"] = email
    if transcript:
        payload["transcript"] = transcript[-MAX_TRANSCRIPT:]
    if logs:
        payload["logs"] = logs[-MAX_LOGS:]
    if meta:
        payload["meta"] = {k: v for k, v in meta.items() if v}
    _fit(payload)
    return payload


def send(payload: Mapping[str, Any]) -> FeedbackResult:
    """Posts *payload* (from :func:`build_payload`); raises FeedbackError saying why it wasn't taken."""
    import requests

    from gaia.llm.local_only import NetworkPolicy, effective_policy
    from gaia.version import __version__

    if effective_policy() is NetworkPolicy.OFFLINE:
        raise FeedbackError(
            "GAIA is set to Offline, so it sends nothing off this PC, feedback included. "
            "Change the network setting in Settings › Privacy, or report it at "
            "https://github.com/amd/gaia/issues.",
            status=409,
        )
    url = feedback_url()
    host = urlparse(url).netloc
    try:
        resp = requests.post(
            url,
            data=encode(payload),
            timeout=TIMEOUT_S,
            headers={
                "content-type": "application/json; charset=utf-8",
                "user-agent": f"gaia/{__version__}",
            },
        )
    except requests.RequestException as e:
        raise FeedbackError(
            f"Couldn't reach {host} to send feedback ({type(e).__name__}). "
            "Check the internet connection and try again; nothing was sent.",
            status=502,
        ) from e
    try:
        body = resp.json()
    except ValueError:
        body = {}
    if resp.status_code in (200, 201) and isinstance(body.get("id"), int):
        return FeedbackResult(id=body["id"], duplicate=bool(body.get("duplicate")))
    reason = body.get("error") if isinstance(body, dict) else None
    reason = reason or f"HTTP {resp.status_code} {resp.reason or ''}".strip()
    if resp.status_code == 429:
        raise FeedbackError(f"Not sent: {reason}", status=429)
    if resp.status_code in (400, 413, 415):
        raise FeedbackError(f"{host} refused the feedback: {reason}", status=400)
    raise FeedbackError(
        f"{host} couldn't take the feedback right now ({reason}). Try again later, "
        "or report it at https://github.com/amd/gaia/issues.",
        status=502,
    )
