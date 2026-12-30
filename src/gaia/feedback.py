# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Send feedback to the GAIA team at amd-gaia.ai.

The Agent UI's Send feedback dialog and ``gaia feedback`` both end here. The
message, the app details the user left in and anything they attached are
redacted on this PC (secrets and the home folder) and posted to the intake that
the amd-gaia.ai admin dashboard triages (``workers/admin``). Files and images go
as they are (:mod:`gaia.feedback_files`). Nothing identifies
the person or the install, and nothing is sent except when they press Send.
"""

from __future__ import annotations

import json
import os
import platform
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple
from urllib.parse import urlparse

from gaia.this_pc import proxies_for

FEEDBACK_URL = "https://amd-gaia.ai/api/feedback"
#: Where people write about issues, collaboration or feature requests (as the README says).
HELP_EMAIL = "gaia@amd.com"
ISSUES_URL = "https://github.com/amd/gaia/issues"
KINDS = ("bug", "idea", "comment")
#: The details that go with a report unless the user leaves one out.
META_FIELDS = ("app_version", "os", "model", "harness", "surface")
# The intake's own limits (workers/admin/src/feedback.ts); checked here so the
# user hears about them before anything is sent.
MAX_MESSAGE = 5000
MAX_EMAIL = 254
MAX_META = 200
MAX_TRANSCRIPT = 200_000
MAX_LOGS = 100_000
MAX_SYSTEM = 20_000
#: The text of a request, in UTF-8 bytes; a long chat is trimmed further to fit.
MAX_TEXT_BODY = 1_500_000
#: The whole request: the text and the files as base64.
MAX_BODY = 5_600_000
#: How many of a chat's newest messages a transcript covers.
TRANSCRIPT_MESSAGES = 200
#: The newest lines of each log a report carries.
LOG_LINES = 200
LOG_SOURCES = ("gaia", "agent")
TIMEOUT_S = 20

_TRIMMED = "[earlier part of the chat left out to fit]\n\n"
_EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")
# An address inside a chat, a log or the settings: the reply email is the only one sent.
_EMAIL_IN_TEXT = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}")
_EMAIL_MASK = "[email]"
# What the intake strips (CONTROLS in workers/admin/src/feedback.ts); done here
# too, so the preview shows the text as the team will get it.
_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
# Settings whose value can name a computer, an account or a place on disk.
_PLACE_KEY = re.compile(
    r"url|host|path|dir|folder|file|checkpoint|mmproj|source|email|account|user|name|auth_header",
    re.IGNORECASE,
)
# Settings whose value is a model id ("chat" is the model of a run mode).
_MODEL_KEY = re.compile(r"model|^(id|chat)$", re.IGNORECASE)
# A setting's own name at the top level of config.json.
_SETTING_NAME = re.compile(r"[a-z][a-z0-9_]*")
# The names GAIA itself uses inside a setting; any other key there is data, such
# as a model id, even when it is one plain word.
_NESTED_NAMES = frozenset(
    "local cloud gateway chat id name display_name base_url auth_header_name "
    "auth_header_prefix checkpoint mmproj recipe size_gb labels source source_url "
    "vision reasoning".split()
)
_THINKING_LEVELS = frozenset({"off", "on", "auto", "low", "medium", "high"})
#: The cloud providers GAIA ships with; one the user added can name a company.
BUILT_IN_PROVIDERS = frozenset({"amd", "fireworks"})
_SET = "(set)"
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


def masking_gap() -> bool:
    """Whether GAIA couldn't read its saved Lemonade key, so can't mask it by value."""
    from gaia.llm.lemonade_logs import known_secrets

    return known_secrets()[1] is not None


def _known_secrets() -> Tuple[str, ...]:
    """GAIA's saved keys and secret env values, removed even where no pattern spots them."""
    from gaia.llm.lemonade_logs import known_secrets

    secrets, _note = known_secrets()
    return tuple(secrets)


def _redact(text: str) -> str:
    from gaia.llm.failure_record import redact

    return redact(text, _known_secrets())


def _redact_attachment(text: str) -> str:
    """An attachment (chat, logs, settings) without secrets, the home folder or email addresses."""
    return _EMAIL_IN_TEXT.sub(_EMAIL_MASK, _redact(text))


def _trim(text: str) -> str:
    """Match the dialog and inbox's trim(), including pasted byte order marks.

    Python's strip() leaves U+FEFF at the edges. Preserve it within the text.
    """
    start, end = 0, len(text)
    while start < end and (text[start].isspace() or text[start] == "\ufeff"):
        start += 1
    while end > start and (text[end - 1].isspace() or text[end - 1] == "\ufeff"):
        end -= 1
    return text[start:end]


def _clean(text: str) -> str:
    return _trim(_CONTROLS.sub("", text))


def _safe_key(key: str, setting: str) -> str:
    """A settings key; one that is data (a model id, a server address) is masked like a value."""
    from gaia.harness_modes import PARTS

    if not setting:
        known = _SETTING_NAME.fullmatch(key) is not None
    else:
        known = key in _NESTED_NAMES or (setting == "harness_parts" and key in PARTS)
    if known:
        return key
    return _SET if "://" in key else _model_name(key)


def _without_places(value: Any, key: str = "", setting: str = "") -> Any:
    """*value* (parsed config.json) with addresses, accounts, paths and the names
    of added models and providers masked. *setting* is the top-level key it is in."""
    if isinstance(value, dict):
        safe: Dict[str, Any] = {}
        for k, v in value.items():
            name = base = _safe_key(str(k), setting)
            n = 1
            while name in safe:
                n += 1
                name = f"{base} {n}"
            safe[name] = _without_places(v, str(k), setting or str(k))
        return safe
    if isinstance(value, list):
        return [_without_places(v, key, setting) for v in value]
    if isinstance(value, str) and value:
        if setting == "thinking_levels":
            return value if value in _THINKING_LEVELS else _SET
        if "provider" in setting:
            return (
                value if value in BUILT_IN_PROVIDERS | {"local", "lemonade"} else _SET
            )
        if _PLACE_KEY.search(key):
            return _SET
        if _MODEL_KEY.search(key):
            return _model_name(value)
        if key != setting:
            # Free text inside a setting: only a top-level one is GAIA's own word.
            return _SET
    return value


def _clip(value: Optional[str], limit: int = MAX_META) -> Optional[str]:
    if value is None:
        return None
    return _trim(_clean(str(value))[:limit]) or None


def _harness() -> str:
    from gaia.config import GaiaConfig, GaiaConfigError
    from gaia.harnesses import default_harness

    try:
        return GaiaConfig.load().flagship_agent or default_harness()
    except GaiaConfigError:
        # A broken config is often the very thing being reported; its error can name a path.
        return "unknown (config.json unreadable)"


def _model_name(model: str) -> str:
    """*model* when it is GAIA's own or a built-in provider's, without the account
    path a hosted id can carry; one the user added, or one from a provider or an
    account they added, can name a file, a project or a company."""
    from gaia.llm.hybrid import HYBRID_MODEL_ID
    from gaia.llm.lemonade_client import MODELS, LemonadeClient

    known = {m.model_id for m in MODELS.values()}
    known.update(LemonadeClient.SD_MODELS, (HYBRID_MODEL_ID,))
    if model in known:
        return model
    provider, _, upstream = model.partition(".")
    path = upstream.rstrip("/").split("/")
    own_account = path[0] == "accounts" and path[1:2] != [provider]
    if provider not in BUILT_IN_PROVIDERS or not path[-1] or own_account:
        return "custom model"
    return f"{provider}.{path[-1]}"


def system_meta(surface: str, model: Optional[str] = None) -> Dict[str, Optional[str]]:
    """The app details a report carries; the user can leave out any of them."""
    from gaia.version import __version__

    system = platform.system()
    os_name = f"{system} {platform.release()}".strip()
    if system == "Darwin":
        os_name = f"macOS {platform.mac_ver()[0]}"
    return {
        "app_version": _clip(__version__),
        "os": _clip(f"{os_name} ({platform.machine()})"),
        "model": _clip(_model_name(model)) if model else None,
        "harness": _clip(_harness()),
        "surface": _clip(surface),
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
    text = _redact_attachment("\n".join(parts)).strip()
    if len(text) > MAX_TRANSCRIPT:
        text = _TRIMMED + text[-(MAX_TRANSCRIPT - len(_TRIMMED)) :]
    return text


def error_text(error: str) -> str:
    """The error the user is reporting on its own, redacted."""
    return f"Error shown:\n{_redact_attachment(error.strip())}"


def recent_logs(error: Optional[str] = None) -> str:
    """The error the user saw, then the newest lines of GAIA's logs, redacted."""
    from gaia.log_reader import read_log_file
    from gaia.log_sources import find_file

    secrets = _known_secrets()
    # Keep the reported error even when the newest log lines fill the attachment.
    prefix = ""
    if error and error.strip():
        prefix = error_text(error) + "\n\n"
    parts: List[str] = []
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
    text = _redact_attachment("\n\n".join(parts)).strip()
    room = MAX_LOGS - len(prefix)
    if len(text) > room:
        keep = room - len(_TRIMMED_LOGS)
        if keep <= 0:
            return prefix[:MAX_LOGS].rstrip()
        text = _TRIMMED_LOGS + text[-keep:]
    return prefix + text


def _cpu_name() -> Optional[str]:
    """The processor's marketing name, which ``platform.processor()`` rarely gives."""
    system = platform.system()
    if system == "Windows":
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            ) as key:
                return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
        except OSError:
            return platform.processor() or None
    if system == "Linux":
        try:
            with open("/proc/cpuinfo", encoding="utf-8") as f:
                for line in f:
                    if line.lower().startswith("model name"):
                        return line.split(":", 1)[1].strip()
        except OSError:
            return platform.processor() or None
    return platform.processor() or None


def system_details(devices: Optional[Mapping[str, Any]] = None) -> str:
    """This PC's specs and GAIA's settings, redacted: what a bug often turns on.

    *devices* is what the model server reported (``gpu_name``, ``gpu_vram_gb``,
    ``npu_detected``, ``lemonade_running``); without it the GPU and NPU read
    "not read". The hostname and user name are never included.
    """
    import shutil

    import psutil

    from gaia.config import GaiaConfig
    from gaia.home import gaia_home
    from gaia.llm.failure_record import redact_value

    cpu = _cpu_name() or "unknown"
    cores = os.cpu_count()
    lines = [
        "PC",
        f"- OS: {platform.system()} {platform.release()} ({platform.version()}), {platform.machine()}",
        f"- Processor: {cpu}" + (f", {cores} logical cores" if cores else ""),
        f"- Memory: {psutil.virtual_memory().total / 1024**3:.0f} GB",
    ]
    try:
        free = shutil.disk_usage(gaia_home()).free / 1024**3
        lines.append(f"- Free disk where GAIA keeps its files: {free:.0f} GB")
    except OSError as e:
        lines.append(f"- Free disk where GAIA keeps its files: not read ({e})")
    if devices is None:
        lines.append("- GPU and NPU: not read")
    else:
        gpu = devices.get("gpu_name")
        vram = devices.get("gpu_vram_gb")
        npu = devices.get("npu_detected")
        if gpu:
            lines.append(f"- GPU: {gpu}" + (f", {vram:g} GB" if vram else ""))
        else:
            lines.append("- GPU: not reported by the model server")
        lines.append(
            "- NPU: " + ("not reported" if npu is None else "yes" if npu else "no")
        )
        running = "answering" if devices.get("lemonade_running") else "not answering"
        lines.append(f"- Model server: {running}")

    path = GaiaConfig.config_path()
    lines += ["", "GAIA settings (config.json)"]
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        lines.append("No config.json yet: every setting is at its default.")
    except (OSError, ValueError) as e:
        # An unreadable config is often the bug itself, so say what is wrong with it.
        lines.append(f"config.json could not be read: {e}")
    else:
        safe = redact_value(_without_places(raw), _known_secrets())
        lines.append(json.dumps(safe, indent=2, ensure_ascii=False, sort_keys=True))
    text = _redact_attachment("\n".join(lines)).strip()
    return text[:MAX_SYSTEM]


def encode(payload: Mapping[str, Any]) -> bytes:
    """The request body: UTF-8 as is, so Arabic costs 2 bytes a letter, not 6."""
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _fit(payload: Dict[str, Any]) -> None:
    """Trim the oldest part of the chat, then of the logs, until the text fits MAX_TEXT_BODY."""
    for field, marker in (("transcript", _TRIMMED), ("logs", _TRIMMED_LOGS)):
        while field in payload and len(encode(payload)) > MAX_TEXT_BODY:
            over = len(encode(payload)) - MAX_TEXT_BODY
            text = payload[field]
            # A character is at most 4 bytes, so over // 4 is the fewest to drop.
            cut = max(over // 4 + len(marker), 1024)
            if cut >= len(text):
                del payload[field]
            else:
                payload[field] = marker + text[cut:]
    if len(encode(payload)) > MAX_TEXT_BODY:
        raise FeedbackError(
            f"The feedback is over {MAX_TEXT_BODY:,} bytes even without attachments."
        )


def build_payload(
    message: str,
    *,
    kind: Optional[str] = None,
    email: Optional[str] = None,
    transcript: Optional[str] = None,
    logs: Optional[str] = None,
    system: Optional[str] = None,
    meta: Optional[Mapping[str, Optional[str]]] = None,
    require_message: bool = True,
) -> Dict[str, Any]:
    """The JSON the intake accepts; raises FeedbackError (400) on what it would refuse.

    A preview of a message not written yet passes ``require_message=False`` and
    gets the rest without a ``message``.
    """
    text = _clean(_redact(message or ""))
    if not text and require_message:
        raise FeedbackError("Write what happened or what you'd like before sending.")
    if len(text) > MAX_MESSAGE:
        raise FeedbackError(
            f"The message is {len(text):,} characters; shorten it to {MAX_MESSAGE:,} or fewer."
        )
    if kind is not None and kind not in KINDS:
        raise FeedbackError(f"kind must be one of {', '.join(KINDS)}, not {kind!r}.")
    payload: Dict[str, Any] = {"message": text} if text else {}
    if kind:
        payload["kind"] = kind
    email = _trim(email or "")
    if email:
        # The intake's own rule (workers/admin/src/feedback.ts EMAIL).
        if len(email) > MAX_EMAIL or not _EMAIL.fullmatch(email):
            raise FeedbackError(f"{email!r} doesn't look like an email address.")
        payload["email"] = email
    transcript, logs, system = (_clean(t or "") for t in (transcript, logs, system))
    if transcript:
        payload["transcript"] = _trim(transcript[-MAX_TRANSCRIPT:])
    if logs:
        payload["logs"] = _trim(logs[-MAX_LOGS:])
    if system:
        payload["system"] = _trim(system[:MAX_SYSTEM])
    kept = {k: v for k, v in (meta or {}).items() if v}
    if kept:
        payload["meta"] = kept
    _fit(payload)
    return payload


def send(payload: Mapping[str, Any]) -> FeedbackResult:
    """Posts *payload* (from :func:`build_payload`); raises FeedbackError saying why it wasn't taken."""
    import requests

    _require_online()
    url = feedback_url()
    host = urlparse(url).netloc
    try:
        resp = requests.post(
            url,
            data=encode(payload),
            proxies=proxies_for(url),
            timeout=TIMEOUT_S,
            # A redirect could hand the text to another host, or drop it as a GET.
            allow_redirects=False,
            # No version here: the user may have left it out of the report.
            headers={
                "content-type": "application/json; charset=utf-8",
                "user-agent": "gaia",
            },
        )
    except requests.RequestException as e:
        raise FeedbackError(
            f"Couldn't reach {host} to send feedback ({type(e).__name__}). "
            "It isn't confirmed as sent; check the internet connection and try again.",
            status=502,
        ) from e
    body = _json_body(resp)
    if resp.status_code in (200, 201) and isinstance(body.get("id"), int):
        return FeedbackResult(id=body["id"], duplicate=bool(body.get("duplicate")))
    if 300 <= resp.status_code < 400 or resp.status_code in (404, 405, 501):
        raise FeedbackError(
            f"The GAIA team's feedback inbox at {host} isn't open yet, so nothing was "
            f"sent. Report it at {ISSUES_URL} instead.",
            status=501,
        )
    reason = _reason(resp, body)
    if resp.status_code == 403:
        # A web filter or Cloudflare turned it away; the inbox itself never answers 403.
        raise FeedbackError(
            f"{host} was reached but refused the connection (HTTP 403), so nothing was "
            "sent. A company network or web filter can do this. Report it at "
            f"{ISSUES_URL} instead.",
            status=403,
        )
    if resp.status_code == 507:
        raise FeedbackError(f"Not sent: {reason}", status=413)
    if resp.status_code == 429:
        raise FeedbackError(f"Not sent: {reason}", status=429)
    if resp.status_code in (400, 413, 415):
        raise FeedbackError(f"{host} refused the feedback: {reason}", status=400)
    if resp.status_code == 503:
        # The intake answered: it is paused or not set up, which is not a network problem.
        raise FeedbackError(f"Not sent: {reason}", status=503)
    raise FeedbackError(
        f"{host} couldn't take the feedback right now ({reason}). Try again later, "
        f"or report it at {ISSUES_URL}.",
        status=502,
    )


def _json_body(resp: Any) -> Dict[str, Any]:
    try:
        body = resp.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _reason(resp: Any, body: Mapping[str, Any]) -> str:
    error = body.get("error")
    if isinstance(error, str) and error.strip():
        return error.strip()
    return f"HTTP {resp.status_code} {resp.reason or ''}".strip()


def blocked_by() -> Optional[str]:
    """The privacy setting that keeps feedback on this PC: ``offline``, ``local_only`` or None."""
    from gaia.llm.local_only import NetworkPolicy, effective_policy

    policy = effective_policy()
    if policy is NetworkPolicy.CLOUD_ALLOWED:
        return None
    return "offline" if policy is NetworkPolicy.OFFLINE else "local_only"


def _require_online() -> None:
    blocked = blocked_by()
    if blocked:
        setting = "Offline" if blocked == "offline" else "Local only"
        raise FeedbackError(
            f"{setting} is on, so GAIA sends nothing off this PC, feedback included. "
            "Turn it off in Settings › Safety and privacy (or run `gaia config set network_policy "
            f"cloud_allowed`), or report it at {ISSUES_URL}.",
            status=409,
        )
