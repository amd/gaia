# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Evict stale tool results from the context re-sent to the model.

Not compaction: nothing is summarised or dropped. An evicted result is
archived whole in the agent's :class:`~gaia.agents.base.artifacts.ArtifactStore`
and its message in the *sent* list becomes a one-line stub naming the handle
that fetches it; the turn's conversation log is never touched.

Limits are shares of the window the model is loaded with, so a 32K local
window evicts at 16K while a 256K cloud window waits for 128K; an explicit
token count (argument or ``GAIA_EVICT_*`` env) replaces the share.

Every eviction changes the prompt prefix, so the next call re-reads everything
after it uncached once. The policy therefore fires rarely: only when the last
measured prompt is over the threshold, only for results older than
``keep_steps`` steps (or older ones past the keep budget), and only when those
add up to the minimum batch -- then all of them go in one batch. Eligibility is decided from each message's
own text (already a stub, or not), not a remembered id: a result replayed at
full size from conversation history on a later turn -- the turn log keeps the
pre-eviction copy, so history always replays results whole -- is eligible
again once it re-ages past ``keep_steps``.
"""

from __future__ import annotations

import json
import math
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from gaia.agents.base.tool_outcome import tool_result_dict
from gaia.agents.base.turn_metrics import count_tokens
from gaia.llm.cache_pricing import AUTO_EVICTION_MIN_RATIO, cached_input_price_ratio
from gaia.logger import get_logger

logger = get_logger(__name__)

CONTEXT_EVICTION_ENV_VAR = "GAIA_CONTEXT_EVICTION"
EVICT_THRESHOLD_ENV_VAR = "GAIA_EVICT_THRESHOLD"
EVICT_KEEP_ENV_VAR = "GAIA_EVICT_KEEP"
EVICT_MIN_BATCH_ENV_VAR = "GAIA_EVICT_MIN_BATCH"

CONTEXT_EVICTION_MODES = ("off", "on", "auto")
DEFAULT_EVICT_KEEP_STEPS = 3
#: Start evicting once the measured prompt passes this share of the window.
EVICT_THRESHOLD_FRACTION = 0.5
#: Evict only when the batch frees this share: a cache break must pay for itself.
EVICT_MIN_BATCH_FRACTION = 0.15
#: Recent steps stay whole only up to this share of the threshold; the latest always does.
EVICT_KEEP_BUDGET_OF_THRESHOLD = 0.5
#: A stub runs ~200 chars, so evicting a short result would grow the prompt.
MIN_EVICTED_CHARS = 400
#: Tokens a stub costs at most: the call, its size and the output handle.
STUB_TOKENS = 200

#: Token estimate for text the backend has not measured.
CHARS_PER_TOKEN = 3.6

#: A worker's answer is the parent's only view of it.
PROTECTED_TOOLS = frozenset({"delegate_task"})

#: Characters of the latest step's large result an overflow retry still shows.
OVERFLOW_PREVIEW_CHARS = 2000

_SUMMARY_VALUE_CHARS = 40
_SUMMARY_CHARS = 100
_OUTCOME_CHARS = 100

#: Marks a message as already evicted. Checked against the message's own
#: text rather than a remembered id: history keeps the pre-eviction copy, so
#: a result replayed on a later turn comes back full-size under its original
#: tool_call_id and must be judged fresh, not skipped as "already done".
_EVICTED_STUB_PREFIX = "[evicted: "
#: What the overflow retry leaves in place of a result it moved out.
_PUT_AWAY_PREFIX = "[Not shown, put away to save context: "
_SHORTENED_PREFIX = "[shortened to fit the context window: "
#: Every field a ``read_tool_output`` page carries.
_PAGE_KEYS = frozenset(
    {
        "artifact",
        "content",
        "offset",
        "next_offset",
        "total_chars",
        "remaining",
        "entry",
        "to_entry",
        "next_entry",
    }
)


def context_eviction_from_env() -> Optional[str]:
    """``GAIA_CONTEXT_EVICTION`` as a mode, or ``None`` when unset; malformed fails loudly."""
    raw = os.getenv(CONTEXT_EVICTION_ENV_VAR)
    if raw is None:
        return None
    value = raw.strip().lower()
    if value in CONTEXT_EVICTION_MODES:
        return value
    raise ValueError(
        f"{CONTEXT_EVICTION_ENV_VAR} must be one of "
        f"{', '.join(CONTEXT_EVICTION_MODES)}, got {raw!r}"
    )


def _positive_int_from_env(name: str) -> Optional[int]:
    raw = os.getenv(name)
    if raw is None:
        return None
    try:
        value = int(raw)
    except ValueError as e:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from e
    if value < 1:
        raise ValueError(f"{name} must be at least 1, got {value}")
    return value


def evict_threshold_from_env() -> Optional[int]:
    """``GAIA_EVICT_THRESHOLD`` parsed, or ``None``; malformed fails loudly."""
    return _positive_int_from_env(EVICT_THRESHOLD_ENV_VAR)


def evict_keep_from_env() -> Optional[int]:
    """``GAIA_EVICT_KEEP`` parsed, or ``None``; malformed fails loudly."""
    return _positive_int_from_env(EVICT_KEEP_ENV_VAR)


def evict_min_batch_from_env() -> Optional[int]:
    """``GAIA_EVICT_MIN_BATCH`` parsed, or ``None``; malformed fails loudly."""
    return _positive_int_from_env(EVICT_MIN_BATCH_ENV_VAR)


def resolve_context_eviction(mode: str, model_id: Optional[str], cloud: bool) -> bool:
    """Whether early eviction runs: ``on``/``off`` as said, ``auto`` by model.

    ``auto`` is on for a local model: its window is small enough that one
    turn's tool output overflows it, and a cache break costs only a local
    re-read. On a cloud model, early eviction is a cost choice: on only when
    the cached/uncached input price ratio is known and at least
    :data:`AUTO_EVICTION_MIN_RATIO`. When it returns ``False`` in ``auto``
    mode, :class:`Agent` still runs fit-to-window clearing
    (:meth:`ContextEvictor.evict_to_fit`) so a context cap holds mid-task.
    """
    if mode not in CONTEXT_EVICTION_MODES:
        raise ValueError(
            f"context_eviction must be one of {', '.join(CONTEXT_EVICTION_MODES)}, "
            f"got {mode!r}"
        )
    if mode != "auto":
        return mode == "on"
    if not cloud:
        logger.info("context_eviction=auto: on for local model %s", model_id)
        return True
    ratio = cached_input_price_ratio(model_id)
    if ratio is None:
        logger.info(
            "context_eviction=auto: off, no cached-input price ratio known for %s",
            model_id,
        )
        return False
    enabled = ratio >= AUTO_EVICTION_MIN_RATIO
    logger.info(
        "context_eviction=auto: %s for %s (cached/uncached input price %.2f)",
        "on" if enabled else "off",
        model_id,
        ratio,
    )
    return enabled


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def _message_text(message: Dict[str, Any]) -> Optional[str]:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list) and all(
        isinstance(b, dict)
        and b.get("type") == "text"
        and isinstance(b.get("text"), str)
        for b in content
    ):
        return "".join(b["text"] for b in content)
    return None


def _arg_summary(arguments: str) -> str:
    """``k=v`` pairs on one line, values clipped, for the stub."""
    try:
        parsed = json.loads(arguments) if arguments else {}
    except ValueError:
        parsed = None
    if not isinstance(parsed, dict):
        pairs = [arguments.replace("\n", " ")]
    else:
        pairs = []
        for key, value in parsed.items():
            text = (
                value
                if isinstance(value, str)
                else json.dumps(value, ensure_ascii=False)
            )
            if len(text) > _SUMMARY_VALUE_CHARS:
                text = text[: _SUMMARY_VALUE_CHARS - 1] + "…"
            pairs.append(f"{key}={text.replace(chr(10), ' ')}")
    summary = ", ".join(pairs)
    if len(summary) > _SUMMARY_CHARS:
        summary = summary[: _SUMMARY_CHARS - 1] + "…"
    return summary


def is_stub(text: str) -> bool:
    """Whether *text* is what eviction or the overflow retry left for a result."""
    return text.startswith((_EVICTED_STUB_PREFIX, _PUT_AWAY_PREFIX, _SHORTENED_PREFIX))


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _arguments_by_position(messages: List[Dict[str, Any]]) -> Dict[int, str]:
    """Each tool result's call arguments, from the nearest call before it with its id.

    Keyed by position: some backends reuse a ``tool_call_id`` across responses.
    """
    calls: Dict[str, str] = {}
    found: Dict[int, str] = {}
    for i, message in enumerate(messages):
        if message.get("role") == "assistant":
            for call in message.get("tool_calls") or []:
                function = call.get("function") or {}
                if isinstance(call.get("id"), str):
                    calls[call["id"]] = function.get("arguments") or ""
        elif message.get("role") == "tool":
            found[i] = calls.get(message.get("tool_call_id") or "", "")
    return found


def _outcome_line(text: str) -> str:
    """What the result said, in a few words: its status and message, or its first line."""
    parsed = tool_result_dict(text)
    if parsed is not None:
        parts = []
        status = parsed.get("status")
        if isinstance(status, str):
            parts.append(status)
        for key in ("error", "message", "summary", "answer"):
            value = parsed.get(key)
            if isinstance(value, str) and value.strip():
                parts.append(value)
                break
        for key, value in parsed.items():
            if isinstance(value, list) and value:
                parts.append(f"{len(value)} {key}")
                break
        if parts:
            return _clip(", ".join(parts), _OUTCOME_CHARS)
    stripped = text.lstrip()
    if stripped.startswith("["):
        try:
            items = json.loads(stripped)
        except ValueError:
            items = None
        if isinstance(items, list):
            return f"{len(items)} items"
    for line in text.splitlines():
        if line.strip():
            return _clip(line, _OUTCOME_CHARS)
    return "empty"


def _reread_page(text: str, store) -> Optional[Tuple[str, str]]:
    """``(handle, call)`` that reads a ``read_tool_output`` page again, from its own fields."""
    parsed = tool_result_dict(text)
    if parsed is None:
        return None
    handle, offset, content = (
        parsed.get("artifact"),
        parsed.get("offset"),
        parsed.get("content"),
    )
    if not (
        set(parsed) <= _PAGE_KEYS
        and isinstance(handle, str)
        and store.has(handle)
        and isinstance(offset, int)
        and not isinstance(offset, bool)
        and isinstance(content, str)
    ):
        return None
    try:
        archived = store.text(handle)
    except ValueError:
        return None
    # Only a true page re-reads to the same text; anything else is archived whole.
    if archived[offset:][: len(content)] != content:
        return None
    first, last = parsed.get("entry"), parsed.get("to_entry")
    if all(isinstance(n, int) and not isinstance(n, bool) for n in (first, last)):
        # A run of entries can be longer than one offset page.
        return handle, (
            f"read_tool_output(artifact={handle}, entry={first}, to_entry={last})"
        )
    return handle, (
        f"read_tool_output(artifact={handle}, offset={offset}, "
        f"limit={max(1, len(content))})"
    )


def is_protected_result(message: Dict[str, Any]) -> bool:
    """A refusal or a worker's answer: the model must keep seeing it whole."""
    if message.get("name") in PROTECTED_TOOLS:
        return True
    text = _message_text(message)
    parsed = tool_result_dict(text) if text is not None else None
    if parsed is None:
        return False
    return (
        parsed.get("status") == "denied"
        or parsed.get("executed") is False
        or "governance_decision" in parsed
    )


def _archive(text: str, store) -> Tuple[str, str]:
    """``(handle, fetch call)`` for *text*: a page points back at its range."""
    reread = _reread_page(text, store)
    if reread is not None:
        store.touch(reread[0])
        return reread
    handle = store.put_result(text)
    return handle, _whole_fetch(handle)


def _whole_fetch(handle: str) -> str:
    return f"read_tool_output(artifact={handle}, entry=1)"


def _text_tokens(messages: List[Dict[str, Any]]) -> int:
    return sum(estimate_tokens(_message_text(m) or "") for m in messages)


def message_tokens(message: Dict[str, Any]) -> int:
    """Leans high on purpose: cl100k undercounts JSON and CJK (#5066)."""
    text = json.dumps(message, ensure_ascii=False, default=str)
    return max(count_tokens(text), -(-len(text.encode("utf-8", "surrogatepass")) // 3))


def request_tokens(messages: List[Dict[str, Any]], system_prompt: str, tools) -> int:
    """Count of everything a request carries, leaning high."""
    overhead = count_tokens(system_prompt or "") + count_tokens(
        json.dumps(tools or [], ensure_ascii=False, default=str)
    )
    return overhead + sum(message_tokens(m) for m in messages)


def _put_away_item(message, name: str, summary: str, handle: str, text: str) -> dict:
    return {
        "tool": name,
        "summary": summary,
        "artifact": handle,
        "chars": len(text),
        "tokens": message_tokens(message),
    }


def put_away_stub(
    message: Dict[str, Any], arguments: str, store
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """``(stub message, item)`` for one result, archiving it whole first."""
    text = _message_text(message) or ""
    name = message.get("name") or "tool"
    handle, fetch = _archive(text, store)
    summary = _arg_summary(arguments)
    call = f"{name} {summary}" if summary else name
    # Say outright the text is absent: a 4B model otherwise answers from the summary.
    stub = (
        f"{_PUT_AWAY_PREFIX}{call}; summary: {_outcome_line(text)}; "
        f"{len(text)} chars. Call {fetch} to read it.]"
    )
    item = _put_away_item(message, name, summary, handle, text)
    return {**message, "content": [{"type": "text", "text": stub}]}, item


def shortened_result(
    message: Dict[str, Any], arguments: str, store
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """The latest result cut to a head preview, the rest one call away."""
    text = _message_text(message) or ""
    name = message.get("name") or "tool"
    handle = store.put_result(text)
    summary = _arg_summary(arguments)
    call = f"{name} {summary}" if summary else name
    head = (
        f"{_SHORTENED_PREFIX}{call}; showing the first {OVERFLOW_PREVIEW_CHARS} of "
        f"{len(text)} chars; read_tool_output(artifact={handle}, "
        f"offset={OVERFLOW_PREVIEW_CHARS}) continues]\n"
    )
    item = _put_away_item(message, name, summary, handle, text)
    preview = head + text[:OVERFLOW_PREVIEW_CHARS]
    return {**message, "content": [{"type": "text", "text": preview}]}, item


_OVERFLOW_NUMBERS = (
    re.compile(
        r"request \((\d+) tokens\) exceeds the available context size \((\d+) tokens\)"
    ),
    re.compile(r"n_prompt_tokens\W+(\d+).*?n_ctx\W+(\d+)", re.DOTALL),
)


def overflow_numbers(error_text: str) -> Optional[Tuple[int, int]]:
    """``(requested, available)`` tokens from a backend's overflow error, if it says."""
    for pattern in _OVERFLOW_NUMBERS:
        match = pattern.search(error_text or "")
        if match:
            return int(match.group(1)), int(match.group(2))
    return None


def shrink_for_overflow(
    messages: List[Dict[str, Any]], store
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Every older result put away, the latest step's large ones cut to a preview.

    The last-resort path after the backend refused a request as too long. It
    keeps refusals, worker answers and already-stubbed results as they are, and
    every byte it moves out stays readable through ``read_tool_output`` (#2780).
    Returns ``(new messages, items put away)``; *messages* is not mutated.
    """
    arguments = _arguments_by_position(messages)
    last_assistant = max(
        (i for i, m in enumerate(messages) if m.get("role") == "assistant"), default=-1
    )
    shrunk: List[Dict[str, Any]] = []
    items: List[Dict[str, Any]] = []
    for i, message in enumerate(messages):
        text = _message_text(message) if message.get("role") == "tool" else None
        if text is None or is_stub(text) or is_protected_result(message):
            shrunk.append(message)
            continue
        latest = i > last_assistant
        if latest and message.get("name") == "read_tool_output":
            # Already a bounded page; cutting it would undo the re-read just made.
            shrunk.append(message)
            continue
        if len(text) <= (
            OVERFLOW_PREVIEW_CHARS if latest else OVERFLOW_PREVIEW_CHARS // 4
        ):
            # Short enough to keep: a stub would save little or nothing.
            shrunk.append(message)
            continue
        try:
            new, item = (shortened_result if latest else put_away_stub)(
                message, arguments.get(i, ""), store
            )
        except ValueError as e:
            # The archive is full: keep this result whole rather than lose it.
            logger.warning("Cannot put a tool result away: %s", e)
            shrunk.append(message)
            continue
        shrunk.append(new)
        items.append(item)
    return shrunk, items


def request_room(window: int, reply_tokens: int) -> int:
    """Tokens a request may take in a *window*-token model once room for the reply is kept."""
    return window - min(max(reply_tokens, 0), window // 2)


def eviction_limits(
    window: int,
    threshold_tokens: Optional[int] = None,
    min_batch_tokens: Optional[int] = None,
) -> Tuple[int, int, int]:
    """``(threshold, min batch, keep budget)`` in tokens for a *window*-token model.

    An explicit threshold or batch replaces its share. The keep budget is half
    the threshold, so an explicit threshold alone behaves like a smaller
    window. A window that is not a positive count fails loudly: limits guessed
    for the wrong window either never fire or thrash.
    """
    if isinstance(window, bool) or not isinstance(window, int) or window < 1:
        raise ValueError(
            "Context eviction needs the model's loaded context window in tokens, "
            f"got {window!r}. Set {EVICT_THRESHOLD_ENV_VAR} and "
            f"{EVICT_MIN_BATCH_ENV_VAR}, or {CONTEXT_EVICTION_ENV_VAR}=off."
        )
    threshold = threshold_tokens or int(window * EVICT_THRESHOLD_FRACTION)
    return (
        threshold,
        min_batch_tokens or int(window * EVICT_MIN_BATCH_FRACTION),
        int(threshold * EVICT_KEEP_BUDGET_OF_THRESHOLD),
    )


class ContextEvictor:
    """Per-agent eviction state: which results were sent when, and which are gone."""

    def __init__(
        self,
        keep_steps: int = DEFAULT_EVICT_KEEP_STEPS,
        threshold_tokens: Optional[int] = None,
        min_batch_tokens: Optional[int] = None,
    ):
        for name, value, optional in (
            ("threshold_tokens", threshold_tokens, True),
            ("keep_steps", keep_steps, False),
            ("min_batch_tokens", min_batch_tokens, True),
        ):
            if optional and value is None:
                continue
            # keep_steps 0 would mean nothing, since the latest step always stays whole.
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(
                    f"ContextEvictor {name} must be a positive integer, got {value!r}."
                )
        #: ``None`` takes a share of the window (:func:`eviction_limits`).
        self.threshold_tokens = threshold_tokens
        self.keep_steps = keep_steps
        self.min_batch_tokens = min_batch_tokens
        #: The last measured prompt size, less what was evicted since.
        self.live_tokens = 0
        #: Message-text estimate when ``live_tokens`` was last set; ``None`` until the next step.
        self._measured_text: Optional[int] = None
        #: Request-token estimate of the call in flight, and of the last call the server counted.
        self._sent_request_tokens: Optional[int] = None
        self._measured_request_tokens: Optional[int] = None
        self.total_evicted = 0
        self._result_step: Dict[Tuple[str, int], int] = {}
        #: This turn's stubs: stub text -> (handle, original message, is a page).
        self._stubs: Dict[str, Tuple[str, Dict[str, Any], bool]] = {}
        #: The turn's first step (0 until it runs); results already there came
        #: from earlier turns. ``None`` before any :meth:`begin_turn`.
        self._first_step: Optional[int] = None

    def begin_turn(self) -> None:
        """Steps restart per turn; evictions carry over via each stub's own text.

        A result replayed from history (still full text -- the turn log keeps
        the pre-eviction copy) is present at the turn's first step and counts
        as older than ``keep_steps``, so it can leave the turn's first request.
        """
        self.live_tokens = 0
        self._measured_text = None
        self._sent_request_tokens = None
        self._measured_request_tokens = None
        self._result_step.clear()
        self._stubs.clear()
        self._first_step = 0

    def _keep_stubs_live(self, messages: List[Dict[str, Any]], store) -> None:
        """Restart the TTL of every handle a stub sent this turn names.

        A turn can outlast the store's TTL. A whole result that expired anyway
        is archived again under the same content-hash handle; one that cannot
        be (archive full, or a page whose source expired) goes back whole.
        """
        for i, message in enumerate(messages):
            text = _message_text(message) if message.get("role") == "tool" else None
            if text is None or text not in self._stubs:
                continue
            handle, original, is_page = self._stubs[text]
            try:
                if store.has(handle):
                    store.touch(handle)
                elif is_page:
                    raise ValueError(f"Expired output handle {handle}.")
                else:
                    store.put_result(_message_text(original) or "")
            except ValueError as e:
                logger.warning(
                    "Evicted tool result restored whole, its archive is gone: %s", e
                )
                messages[i] = original

    def note_sent_request_tokens(self, tokens: int) -> None:
        """Record the estimated tokens of the request about to be sent."""
        if isinstance(tokens, int) and not isinstance(tokens, bool) and tokens > 0:
            self._sent_request_tokens = tokens

    def note_prompt_tokens(self, stats: Optional[Dict[str, Any]]) -> None:
        sent = self._sent_request_tokens
        self._sent_request_tokens = None
        if not isinstance(stats, dict):
            return
        value = stats.get("prompt_tokens") or stats.get("input_tokens")
        if (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and value > 0
        ):
            self.live_tokens = int(value)
            self._measured_text = None
            self._measured_request_tokens = sent

    def _collect_live(
        self, messages: List[Dict[str, Any]], step: int
    ) -> List[Tuple[int, Tuple[str, int], str]]:
        if self._first_step == 0:
            self._first_step = step
        live: List[Tuple[int, Tuple[str, int], str]] = []
        for i, message in enumerate(messages):
            if message.get("role") != "tool":
                continue
            call_id = message.get("tool_call_id")
            text = _message_text(message)
            # Some backends reuse call ids across responses; the text tells the results apart.
            key = (call_id if isinstance(call_id, str) else f"#{i}", hash(text))
            if key not in self._result_step:
                self._result_step[key] = (
                    step - 1
                    if self._first_step is None or step > self._first_step
                    else step - self.keep_steps - 1
                )
            if (
                message.get("name") in PROTECTED_TOOLS
                or text is None
                or is_stub(text)
                or len(text) <= MIN_EVICTED_CHARS
            ):
                continue
            live.append((i, key, text))
        return live

    def _evict_candidates(
        self,
        messages: List[Dict[str, Any]],
        candidates: List[Tuple[int, Tuple[str, int], str]],
        store,
    ) -> Tuple[int, int]:
        arguments = _arguments_by_position(messages)
        evicted, evicted_tokens = 0, 0
        for i, _key, text in candidates:
            message = messages[i]
            name = message.get("name") or "tool"
            try:
                handle, fetch = _archive(text, store)
            except ValueError as e:
                # Archive full: keep it whole, since a stub naming no archive would lose it.
                logger.warning("Cannot evict a tool result, keeping it whole: %s", e)
                continue
            summary = _arg_summary(arguments.get(i, ""))
            stub = (
                f"{_EVICTED_STUB_PREFIX}{name} {summary}; {len(text)} chars; "
                f"{fetch} fetches it]"
                if summary
                else f"{_EVICTED_STUB_PREFIX}{name}; {len(text)} chars; {fetch} fetches it]"
            )
            self._stubs[stub] = (handle, message, fetch != _whole_fetch(handle))
            messages[i] = {**message, "content": [{"type": "text", "text": stub}]}
            evicted += 1
            evicted_tokens += estimate_tokens(text)
        return evicted, evicted_tokens

    def select_to_fit(
        self,
        messages: List[Dict[str, Any]],
        step: int,
        est_tokens: int,
        room_tokens: int,
    ) -> List[Tuple[int, Tuple[str, int], str]]:
        """Results to clear so a request of *est_tokens* fits *room_tokens*.

        For a model whose cached input is too cheap to clear early: returns
        nothing while the request fits. Otherwise clears older results oldest
        first down to half the room so the prompt cache breaks seldom, then
        clears earlier results from the newest step down to the room; the
        newest step's last evictable result always stays.
        """
        live = self._collect_live(messages, step)
        if est_tokens <= room_tokens:
            return []
        chosen: List[Tuple[int, Tuple[str, int], str]] = []
        chosen_indices: set[int] = set()
        for entry in live:
            i, key, _text = entry
            age = step - self._result_step[key]
            tokens = message_tokens(messages[i])
            if age > 1 and est_tokens > room_tokens // 2 and tokens > STUB_TOKENS:
                chosen.append(entry)
                chosen_indices.add(i)
                est_tokens -= tokens - STUB_TOKENS
        for entry in live[:-1]:
            i, key, _text = entry
            if i in chosen_indices:
                continue
            age = step - self._result_step[key]
            tokens = message_tokens(messages[i])
            if age <= 1 and est_tokens > room_tokens and tokens > STUB_TOKENS:
                chosen.append(entry)
                est_tokens -= tokens - STUB_TOKENS
        return chosen

    def evict_to_fit(
        self,
        messages: List[Dict[str, Any]],
        step: int,
        store,
        *,
        window: int,
        reply_tokens: int,
        system_prompt: str = "",
        tools: Any = None,
        extra_tokens: int = 0,
        update_state: bool = True,
    ) -> Optional[Dict[str, int]]:
        """Clear results only when the next request would pass *window* less reply room."""
        if isinstance(window, bool) or not isinstance(window, int) or window < 0:
            raise ValueError(
                "Context eviction needs a non-negative context window in tokens, "
                f"got {window!r}."
            )
        if window == 0:
            return None
        self._keep_stubs_live(messages, store)
        current = request_tokens(messages, system_prompt, tools) + extra_tokens
        if self.live_tokens and self._measured_request_tokens is not None:
            est = self.live_tokens + (current - self._measured_request_tokens)
        else:
            est = current
        room = request_room(window, reply_tokens)
        candidates = self.select_to_fit(messages, step, est, room)
        if not candidates:
            if est > room:
                logger.warning(
                    "Request still exceeds context cap with nothing left to clear "
                    "(%d est tokens > %d room in %d-token window) at step %d; "
                    "sending anyway",
                    est,
                    room,
                    window,
                    step,
                )
            return None
        evicted, evicted_tokens = self._evict_candidates(messages, candidates, store)
        if not evicted:
            if est > room:
                logger.warning(
                    "Request still exceeds context cap after clearing "
                    "(%d est tokens > %d room in %d-token window) at step %d; "
                    "sending anyway",
                    est,
                    room,
                    window,
                    step,
                )
            return None
        after = request_tokens(messages, system_prompt, tools) + extra_tokens
        adjusted = est - (current - after)
        if adjusted > room:
            logger.warning(
                "Request still exceeds context cap after clearing "
                "(%d est tokens > %d room in %d-token window) at step %d; "
                "sending anyway",
                adjusted,
                room,
                window,
                step,
            )
        if update_state:
            self.total_evicted += evicted
            if self.live_tokens and self._measured_request_tokens is not None:
                if adjusted > 0:
                    self.live_tokens = adjusted
                    self._measured_request_tokens = after
                else:
                    # Token estimate overshot server usage (e.g. dense JSON/CJK);
                    # re-measure cleanly on the next call instead of clamping to 1.
                    self.live_tokens = 0
                    self._measured_request_tokens = None
        logger.info(
            "Evicted %d tool results (~%d tokens) to fit context cap at step %d; "
            "each stays readable via read_tool_output",
            evicted,
            evicted_tokens,
            step,
        )
        return {
            "evicted_results": evicted,
            "evicted_tokens_est": evicted_tokens,
        }

    def evict(
        self, messages: List[Dict[str, Any]], step: int, store, *, window: int
    ) -> Optional[Dict[str, int]]:
        """Replace every evictable result in ``messages`` with its stub, or nothing.

        Called at the head of ``step`` before the model is asked, with the
        *window* the model is loaded with. A result first seen now was
        produced in the previous step and is always kept; older ones within
        ``keep_steps`` are kept while they fit the keep budget. Returns the
        batch's ``evicted_results`` and ``evicted_tokens_est`` when it fired.
        """
        threshold, min_batch, keep_budget = eviction_limits(
            window, self.threshold_tokens, self.min_batch_tokens
        )
        self._keep_stubs_live(messages, store)
        live = self._collect_live(messages, step)
        text_tokens = _text_tokens(messages)
        if not self.live_tokens:
            # A server that reports no usage is measured from the text instead.
            live_tokens = text_tokens
        else:
            if self._measured_text is None:
                self._measured_text = text_tokens
            # Plan steps run with no model call: add what they appended since.
            live_tokens = self.live_tokens + max(0, text_tokens - self._measured_text)
        if live_tokens <= threshold or not live:
            return None
        # Newest first, so recent steps claim the keep budget before older ones.
        candidates: List[Tuple[int, Tuple[str, int], str]] = []
        kept_tokens = 0
        for i, key, text in reversed(live):
            age = step - self._result_step[key]
            tokens = estimate_tokens(text)
            if age <= 1 or (
                age <= self.keep_steps and kept_tokens + tokens <= keep_budget
            ):
                kept_tokens += tokens
                continue
            candidates.append((i, key, text))
        candidates.reverse()
        if not candidates:
            return None
        batch_tokens = sum(estimate_tokens(text) for _, _, text in candidates)
        if batch_tokens < min_batch:
            return None

        evicted, evicted_tokens = self._evict_candidates(messages, candidates, store)
        if not evicted:
            return None

        self.total_evicted += evicted
        if self.live_tokens:
            # Keep the measured overhead (system prompt, tools) for the next plan step.
            after = _text_tokens(messages)
            self.live_tokens = max(1, live_tokens - (text_tokens - after))
            self._measured_text = after
        logger.info(
            "Evicted %d tool results (~%d tokens) from the sent context at step %d; "
            "each stays readable via read_tool_output",
            evicted,
            evicted_tokens,
            step,
        )
        return {
            "evicted_results": evicted,
            "evicted_tokens_est": evicted_tokens,
        }
