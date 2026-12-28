# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Model-facing conversation history, budgeted without splitting tool groups."""

import functools
import json
import re
import threading
from collections import deque
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Callable, Optional

from gaia.agents.base.turn_metrics import count_tokens
from gaia.folder_note import without_folder_note
from gaia.llm.context_choice import cloud_context_window
from gaia.logger import get_logger

logger = get_logger(__name__)

#: Prefix of the loop's answer checks (grounding, completion, edits, ...).
CHECK_TAG = "[check:"


def without_superseded_drafts(turn: list[dict]) -> list[dict]:
    """*turn* without its answer checks and the draft answers they replaced.

    The user never saw either. Replayed in a later turn they read as a question
    still being worked on, and the model answers it again instead of the new one.
    """
    kept: list[dict] = []
    for message in turn:
        content = message.get("content")
        if (
            message.get("role") == "user"
            and isinstance(content, str)
            and content.startswith(CHECK_TAG)
        ):
            if (
                kept
                and kept[-1].get("role") == "assistant"
                and not kept[-1].get("tool_calls")
            ):
                kept.pop()
            continue
        kept.append(message)
    return kept


class TurnMessages(list):
    """Keep the original evidence when overflow recovery shrinks model input."""

    def __init__(self):
        super().__init__()
        self.recorded: list[dict] = []

    def append(self, message):
        super().append(message)
        self.recorded.append(deepcopy(message))

    def append_transient(self, message):
        """Send *message* this turn without recording it in the saved history."""
        super().append(message)

    def extend(self, messages):
        for message in messages:
            self.append(message)

    def finish(self, answer: str) -> list[dict]:
        """Close unfinished native calls truthfully before the final answer."""
        result = []
        pending = {}

        def close_pending():
            for call_id, name in pending.items():
                result.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "name": name,
                        "content": "No result was recorded: the run stopped before "
                        "this call completed. Do not assume it succeeded.",
                    }
                )
            pending.clear()

        for message in without_superseded_drafts(deepcopy(self.recorded)):
            if message.get("role") != "tool":
                close_pending()
            if message.get("tool_calls"):
                pending.update(
                    (call["id"], call["function"]["name"])
                    for call in message["tool_calls"]
                )
            if message.get("role") == "tool":
                call_id = message.get("tool_call_id")
                if call_id not in pending:
                    close_pending()
                    # Legacy plan execution never advertised a native call.
                    message = {
                        "role": "user",
                        "content": "[Recorded tool result: "
                        + message.get("name", "unknown")
                        + "] "
                        + json.dumps(message.get("content"), ensure_ascii=False),
                    }
                else:
                    pending.pop(call_id)

            result.append(message)
        close_pending()
        if (
            result
            and result[-1].get("role") == "assistant"
            and not result[-1].get("tool_calls")
        ):
            result[-1] = {"role": "assistant", "content": answer}
        else:
            result.append({"role": "assistant", "content": answer})
        return result


@dataclass(frozen=True)
class HistoryCut:
    """Turns the latest completed turn pushed out of the model's view."""

    turns: int
    tokens: int

    @property
    def notice(self) -> str:
        noun = "turn" if self.turns == 1 else "turns"
        return (
            f"Older messages are now out of the model's view ({self.turns} {noun}). "
            "Ask me to recall them if you need them."
        )


class CutReporter:
    """Remembers how many turns one conversation's last view hid.

    A smaller budget (a model switch, a long prompt) hides turns the newest
    turn did not push out; comparing with the last view catches those too.
    Before it has seen a view it falls back to the newest-turn check, so a
    restart does not re-announce a stable cut.
    """

    def __init__(self) -> None:
        self.hidden: Optional[int] = None

    def update(
        self,
        hidden: int,
        hidden_before_newest: int,
        tokens: int,
        on_cut: Optional[Callable[[HistoryCut], None]],
    ) -> None:
        baseline = hidden_before_newest if self.hidden is None else self.hidden
        self.hidden = hidden
        if on_cut is not None and hidden > baseline:
            on_cut(HistoryCut(turns=hidden, tokens=tokens))


def select_history(
    turns: list[list[dict[str, Any]]],
    budget: int,
    on_cut: Optional[Callable[[HistoryCut], None]] = None,
    reporter: Optional[CutReporter] = None,
) -> list[dict]:
    """Replay whole turns, evicting to half the estimated budget on overflow.

    The flat message list :func:`fit_turns` keeps.
    """
    return [
        message
        for turn in fit_turns(turns, budget, on_cut, reporter)
        for message in turn
    ]


def fit_turns(
    turns: list[list[dict[str, Any]]],
    budget: int,
    on_cut: Optional[Callable[[HistoryCut], None]] = None,
    reporter: Optional[CutReporter] = None,
) -> list[list[dict[str, Any]]]:
    """The whole turns that fit *budget*, evicting to half of it on overflow.

    A turn larger than the whole budget is replayed shortened, never dropped
    while its question and answer can fit: long tool results become stubs,
    then its longest texts are cut with a marker the model sees. Only a turn
    that still does not fit is left out.

    Replaying the same prefix makes eviction deterministic across restarts.
    The persistent transcript is never shortened. *on_cut* fires only when
    more turns are hidden than before, so a stable cut is reported once, not
    per turn; a shortened turn is still in view and is only logged. Without a
    *reporter*, "before" means without the newest turn.
    """
    reporter = reporter if reporter is not None else CutReporter()
    if budget <= 0:
        logger.warning(
            "No context budget remains for history; replaying none of the %d "
            "stored turn(s). Full evidence remains in the session database.",
            len(turns),
        )
        reporter.update(
            len(turns),
            max(len(turns) - 1, 0),
            sum(_turn_cost(t) for t in turns),
            on_cut,
        )
        return []
    plan = _plan_history(turns, budget)
    if plan.evicted or plan.unreplayable or plan.shortened:
        logger.warning(
            "Context budget excluded %d older turn(s), shortened %d turn(s) "
            "larger than the whole history budget and dropped %d that still did "
            "not fit; full evidence remains in the session database (history "
            "budget: %d estimated tokens).",
            plan.evicted,
            plan.shortened,
            plan.unreplayable,
            budget,
        )
    reporter.update(
        plan.evicted + plan.unreplayable,
        plan.hidden_before_newest,
        plan.hidden_tokens,
        on_cut,
    )
    kept = [plan.turn(index) for index, _ in plan.retained]
    if plan.evicted or plan.unreplayable:
        kept = _note_hidden_turns(kept)
    return kept


#: Opens the oldest turn the model still sees once earlier ones were left out.
HIDDEN_TURNS_NOTE = (
    "[GAIA note: earlier turns of this chat are no longer shown to you; if asked "
    "about them, say you can no longer see them, not that they never happened.]"
)


def _note_hidden_turns(kept: list[list[dict[str, Any]]]) -> list[list[dict[str, Any]]]:
    """*kept* with ``HIDDEN_TURNS_NOTE`` opening its oldest user question.

    The stored turns are left as they are: only the noted message is copied.
    A tool result recorded as a user message is passed over, since its prefix
    is parsed. With no question left in view there is nothing to carry it.
    """
    for at, turn in enumerate(kept):
        for index, message in enumerate(turn):
            content = message.get("content")
            if message.get("role") != "user":
                continue
            if isinstance(content, str):
                if content.startswith(_RECORDED_RESULT_PREFIX):
                    continue
                if content.startswith(HIDDEN_TURNS_NOTE):
                    return kept
                noted: Any = f"{HIDDEN_TURNS_NOTE}\n\n{content}"
            elif isinstance(content, list):
                opening = {"type": "text", "text": HIDDEN_TURNS_NOTE}
                if content and content[0] == opening:
                    return kept
                noted = [opening, *content]
            else:
                continue
            copy = list(turn)
            copy[index] = {**message, "content": noted}
            return [*kept[:at], copy, *kept[at + 1 :]]
    logger.warning(
        "Older turns were left out, but no user message is in view to tell the "
        "model so; it may deny what they said."
    )
    return kept


def _turn_cost(turn: list[dict[str, Any]]) -> int:
    return count_tokens(json.dumps(turn, ensure_ascii=False))


#: Tool results this short stay whole in a shortened turn; a stub saves little.
_STUB_MIN_CHARS = 500
_LEFT_OUT_PREFIX = "[Left out of the conversation history to fit the context window: "


def clip_marker(cut: int, total: int) -> str:
    return (
        f"\n\n[GAIA cut the last {cut:,} of this message's {total:,} characters "
        "to fit the model's context window; that part is not visible to you.]"
    )


def _clip_message(turn: list[dict], index: int, budget: int) -> int:
    """Keep the longest head of ``turn[index]`` that lets *turn* fit *budget*.

    The rest is replaced by a marker; returns how many characters were cut.
    """
    text = turn[index]["content"]

    def clipped(keep: int) -> str:
        return text[:keep] + clip_marker(len(text) - keep, len(text))

    low, high = 0, len(text) - 1
    while low < high:
        mid = (low + high + 1) // 2
        turn[index]["content"] = clipped(mid)
        if _turn_cost(turn) <= budget:
            low = mid
        else:
            high = mid - 1
    turn[index]["content"] = clipped(low)
    return len(text) - low


def _is_protected(message: dict) -> bool:
    """A refusal or worker answer, as a tool message or as recorded text."""
    from gaia.agents.base.context_eviction import is_protected_result

    content = message.get("content")
    if message.get("role") == "tool":
        return is_protected_result(message)
    if (
        message.get("role") == "user"
        and isinstance(content, str)
        and content.startswith(_RECORDED_RESULT_PREFIX)
    ):
        name, _, text = content[len(_RECORDED_RESULT_PREFIX) :].partition("] ")
        return is_protected_result({"name": name, "content": text})
    return False


def clip_turn(turn: list[dict], budget: int) -> tuple[list[dict], list[tuple]]:
    """Cut the turn's longest text messages until it fits *budget*, marking each cut.

    Returns the turn and ``(index, cut, total)`` for every message cut.
    """

    def length(i: int) -> int:
        content = turn[i].get("content")
        return len(content) if isinstance(content, str) else 0

    turn = [dict(m) for m in turn]
    clips = []
    # Refusals and worker answers are cut last: a refusal cut mid-JSON stops reading as one.
    for index in sorted(
        range(len(turn)), key=lambda i: (_is_protected(turn[i]), -length(i))
    ):
        if _turn_cost(turn) <= budget:
            break
        total = length(index)
        if total <= len(clip_marker(total, total)):
            continue
        clips.append((index, _clip_message(turn, index, budget), total))
    return turn, clips


def _left_out_stub(
    name: str, arguments: str, text: str, *, compact: bool = False
) -> str:
    from gaia.agents.base.context_eviction import _arg_summary, _outcome_line

    if compact:
        return f"{_LEFT_OUT_PREFIX}{name}, {len(text)} chars.]"
    summary = _arg_summary(arguments)
    call = f"{name} {summary}" if summary else name
    return (
        f"{_LEFT_OUT_PREFIX}{call}; summary: {_outcome_line(text)}; "
        f"{len(text)} chars. Run the tool again if you need its text.]"
    )


def _stub_tool_results(
    turn: list[dict[str, Any]], *, compact: bool = False
) -> list[dict[str, Any]]:
    """The turn with each long tool result replaced by a one-line stub.

    Call ids, the question, every assistant message, refusals and worker
    answers stay as they were.
    """
    from gaia.agents.base.context_eviction import (
        _arguments_by_position,
        is_protected_result,
    )

    arguments = _arguments_by_position(turn)
    result = []
    for index, message in enumerate(turn):
        content = message.get("content")
        if isinstance(content, str) and len(content) > _STUB_MIN_CHARS:
            if message.get("role") == "tool" and not is_protected_result(message):
                stub = _left_out_stub(
                    message.get("name") or "tool",
                    arguments.get(index, ""),
                    content,
                    compact=compact,
                )
                message = {**message, "content": stub}
            elif message.get("role") == "user" and content.startswith(
                _RECORDED_RESULT_PREFIX
            ):
                # A tool result as text_tool_history renders it.
                name, _, text = content[len(_RECORDED_RESULT_PREFIX) :].partition("] ")
                if not is_protected_result({"name": name, "content": text}):
                    stub = _left_out_stub(name, "", text, compact=compact)
                    message = {
                        **message,
                        "content": f"{_RECORDED_RESULT_PREFIX}{name}] {stub}",
                    }
        result.append(message)
    return result


def _shorten_turn(turn: list[dict[str, Any]], target: int) -> list[dict[str, Any]]:
    """Stub the turn's tool results, then cut its longest text, toward *target*."""
    stubbed = _stub_tool_results(turn)
    if _turn_cost(stubbed) <= target:
        return stubbed
    # A clip marker alone can be longer than a short omission notice.
    # Preserve the tool name and original size on very small windows.
    if any(before is not after for before, after in zip(turn, stubbed)):
        brief = _stub_tool_results(turn, compact=True)
        if _turn_cost(brief) <= target:
            return brief
    return clip_turn(stubbed, target)[0]


@dataclass
class _HistoryPlan:
    """Which turns ``select_history`` replays, as ``(index, cost)`` pairs.

    ``replacements`` maps a turn's index to the stubbed, cut copy replayed in
    its place because the whole turn was larger than the budget.
    """

    turns: list[list[dict[str, Any]]]
    retained: list[tuple[int, int]]
    evicted: int
    unreplayable: int
    hidden_tokens: int
    hidden_before_newest: int
    replacements: dict[int, list[dict[str, Any]]]

    @property
    def shortened(self) -> int:
        return len(self.replacements)

    def turn(self, index: int) -> list[dict[str, Any]]:
        return self.replacements.get(index, self.turns[index])


def _plan_history(turns: list[list[dict[str, Any]]], budget: int) -> _HistoryPlan:
    retained: deque = deque()
    used = 0
    evicted = 0
    unreplayable = 0
    hidden_tokens = 0
    hidden_before_newest = 0
    replacements: dict[int, list[dict[str, Any]]] = {}
    for index, turn in enumerate(turns):
        if index == len(turns) - 1:
            hidden_before_newest = evicted + unreplayable
        cost = _turn_cost(turn)
        if cost > budget:
            # To half, where overflow evicts down to, so the next turn keeps it.
            shortened = _shorten_turn(turn, budget // 2)
            shortened_cost = _turn_cost(shortened)
            if shortened_cost > budget:
                unreplayable += 1
                hidden_tokens += cost
                continue
            replacements[index] = shortened
            cost = shortened_cost
        retained.append((index, cost))
        used += cost
        if used > budget:
            target = budget // 2
            while len(retained) > 1 and used > target:
                _, removed = retained.popleft()
                used -= removed
                hidden_tokens += removed
                evicted += 1
    kept = {index for index, _ in retained}
    return _HistoryPlan(
        turns,
        list(retained),
        evicted,
        unreplayable,
        hidden_tokens,
        hidden_before_newest,
        {i: t for i, t in replacements.items() if i in kept},
    )


def transcript_turns(messages: list[dict]) -> list[list[dict]]:
    """Restore persisted model messages, or text for legacy completed turns."""
    turns = []
    pending = None
    for message in messages:
        role = message.get("role")
        if role == "user":
            # A message added mid-turn is saved as its own row; without a
            # recorded turn (stopped, failed) it must not replace the question.
            content = message["content"]
            if pending is not None:
                content = pending["content"] + "\n\n" + content
            pending = {"role": "user", "content": content}
        elif role in ("assistant", "autonomous"):
            recorded = message.get("model_messages")
            if recorded is not None:
                # Turns saved before checks were dropped at record time.
                turns.append(without_superseded_drafts(recorded))
            elif role == "assistant" and pending is not None:
                turns.append(
                    [pending, {"role": "assistant", "content": message["content"]}]
                )
            pending = None
    return turns


def text_tool_history(turns: list[list[dict]]) -> list[list[dict]]:
    """Render recorded native tool evidence for a model without native tools."""
    result = deepcopy(turns)
    for turn in result:
        for index, message in enumerate(turn):
            if message.get("tool_calls"):
                calls = json.dumps(message["tool_calls"], ensure_ascii=False)
                content = message.get("content") or ""
                if not isinstance(content, str):
                    content = json.dumps(content, ensure_ascii=False)
                turn[index] = {
                    "role": "assistant",
                    "content": content + "\n[Recorded tool calls] " + calls,
                }
            elif message.get("role") == "tool":
                content = message.get("content")
                turn[index] = {
                    "role": "user",
                    "content": "[Recorded tool result: "
                    + message.get("name", "unknown")
                    + "] "
                    + (
                        content
                        if isinstance(content, str)
                        else json.dumps(content, ensure_ascii=False)
                    ),
                }
    return result


def _is_cloud(agent: Any) -> bool:
    from gaia.llm.lemonade_client import LemonadeClient, cloud_model_provider

    model = getattr(agent, "model_id", None)
    provider = getattr(getattr(agent, "chat", None), "llm_client", None)
    backend = getattr(provider, "_backend", None)
    return bool(
        backend.cloud_model_provider(model)
        if isinstance(backend, LemonadeClient)
        else cloud_model_provider(model)
    )


#: Reply room reserved when the answering agent's own setting is not known.
DEFAULT_REPLY_TOKENS = 8192


def model_context_window(
    model: Optional[str],
    *,
    device: Optional[str] = None,
    claude: bool = False,
    cloud: bool = False,
) -> int:
    """The context window, in tokens, a turn on *model* is admitted with."""
    from gaia.llm.lemonade_client import resolve_ctx_size

    if claude:
        from gaia.llm.context_choice import capped
        from gaia.llm.providers.claude import CLAUDE_CTX_SIZE

        return capped(CLAUDE_CTX_SIZE)
    if cloud:
        return cloud_context_window(model)
    return resolve_ctx_size(model=model, device=device)


def context_window(agent: Any) -> int:
    """The context window, in tokens, the agent's model is admitted with.

    Re-read each call: the user or a client pin can change it, and the reply
    cap (``Agent._max_output_tokens``) is sized from this same value.
    """
    from gaia.llm.lemonade_client import LemonadeClient

    claude = bool(getattr(agent, "_use_claude", False))
    cloud = not claude and _is_cloud(agent)
    if not (claude or cloud):
        chat = getattr(agent, "chat", None)
        backend = getattr(getattr(chat, "llm_client", None), "_backend", None)
        model = getattr(chat, "effective_model", None)
        if not (isinstance(model, str) and model):
            model = getattr(agent, "model_id", None)
        # GAIA never reloads on the user's server, so its loaded window is the budget.
        if isinstance(backend, LemonadeClient) and isinstance(model, str) and model:
            loaded = backend.users_server_window(model)
            if isinstance(loaded, int) and not isinstance(loaded, bool) and loaded > 0:
                return loaded
        # A client pinned to an exact window loads every model at that size.
        pin = getattr(backend, "ctx_size_override", None)
        if (
            isinstance(backend, LemonadeClient)
            and isinstance(pin, int)
            and not isinstance(pin, bool)
            and pin > 0
        ):
            return pin
        # The model actually sent, so a mid-session switch is sized correctly.
        effective = getattr(chat, "effective_model", None)
        if isinstance(effective, str) and effective:
            return model_context_window(
                effective, device=getattr(agent, "device", None)
            )
    return model_context_window(
        getattr(agent, "model_id", None),
        device=getattr(agent, "device", None),
        claude=claude,
        cloud=cloud,
    )


def _reply_reserve(agent: Any) -> int:
    # History takes at most half a cloud window, so the reply needs no reserve here.
    if _is_cloud(agent) and not getattr(agent, "_use_claude", False):
        return 0
    # The cap actually sent per reply, which grows with a large local window.
    max_output = getattr(agent, "_max_output_tokens", None)
    if callable(max_output):
        value = max_output()
        # Only a real positive count; a stand-in agent falls back to the config.
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            # A client cap near the window size must not leave history no room.
            return min(value, context_window(agent) // 2)
    config = getattr(getattr(agent, "chat", None), "config", None)
    return getattr(config, "max_tokens", DEFAULT_REPLY_TOKENS)


def prompt_text(agent: Any) -> str:
    """System prompt plus the session context sent in the first user message."""
    parts = (
        getattr(agent, "system_prompt", "") or "",
        getattr(agent, "session_context", "") or "",
    )
    return "\n\n".join(p for p in parts if isinstance(p, str) and p)


def _budget_in_window(ctx: int, overhead: int, reply_reserve: int) -> int:
    return min(ctx // 2, ctx - overhead - reply_reserve - 2048)


def history_overhead(agent: Any, query: str) -> int:
    """Tokens the prompt, tool schemas and *query* take beside the history."""
    prompt = prompt_text(agent)
    # Looked up on the class so a test double's auto-attributes don't count.
    budgeted = getattr(type(agent), "_history_tool_schemas", None)
    tools = budgeted(agent) if budgeted else getattr(agent, "_openai_tools", [])
    return count_tokens(json.dumps([prompt, tools, query], ensure_ascii=False))


def history_budget(agent: Any, query: str) -> int:
    """Reserve prompt, tools, output and safety margin for any transport."""
    ctx = context_window(agent)
    return _budget_in_window(ctx, history_overhead(agent, query), _reply_reserve(agent))


def local_history_budget(ctx: int, overhead: int) -> int:
    """The history budget a local model's agent gets at a *ctx*-token window.

    The reply reserve is the cap the agent sends per reply at that window, so a
    caller can size a window before the model is loaded at it.
    """
    from gaia.agents.base.agent import local_max_output_tokens

    reserve = min(local_max_output_tokens(ctx), ctx // 2)
    return max(0, _budget_in_window(ctx, overhead, reserve))


def relayed_history_budget(model: Optional[str], query: str, *, cloud: bool) -> int:
    """History budget for a turn another process answers with *model*.

    That agent's prompt and tools are not visible here, so only the query is
    reserved; the ``ctx // 2`` cap leaves the other half of the window for
    them, as in process. *cloud* is whether *model* is a Lemonade cloud model.
    """
    claude = bool(model) and model.startswith("claude-")
    cloud = cloud and not claude
    ctx = model_context_window(model, claude=claude, cloud=cloud)
    reserve = 0 if cloud else DEFAULT_REPLY_TOKENS
    return _budget_in_window(ctx, count_tokens(query), reserve)


def fit_pushed_history(
    agent: Any,
    messages: list[dict[str, Any]],
    query: str,
    on_cut: Optional[Callable[[HistoryCut], None]] = None,
) -> list[dict]:
    """Fit history another process pushed into *agent*'s own budget.

    The sender sized it without this agent's prompt, tools or reply cap, so it
    can overflow a small window. Each user message starts a turn; only whole
    older turns are dropped.
    """
    if not messages:
        return []
    from gaia.agents.base.history_compaction import pin_turns

    turns = pin_turns(
        agent, pushed_turns(messages), history_budget(agent, query), on_cut
    )
    return [message for turn in turns for message in turn]


def fit_history_to_turn(
    agent: Any, messages: list[dict[str, Any]], query: str
) -> list[dict[str, Any]]:
    """Admitted history re-fit once this turn's own inputs are known.

    Transports budget before the turn starts; the memory context framed into
    *query* and this turn's skills and tool filter are only resolved inside
    ``process_query``, so older turns they no longer leave room for drop here.
    """
    if not messages:
        return messages
    turns = pushed_turns(messages)
    budget = history_budget(agent, query)
    if sum(_turn_cost(turn) for turn in turns) <= budget:
        return messages
    from gaia.agents.base.history_compaction import pin_turns

    return [m for turn in pin_turns(agent, turns, budget) for m in turn]


def fit_agent_turns(
    agent: Any,
    turns: list[list[dict[str, Any]]],
    budget: int,
    on_cut: Optional[Callable[[Any], None]] = None,
    reporter: Optional[CutReporter] = None,
    cancel: Optional[threading.Event] = None,
    defer: bool = False,
) -> list[list[dict[str, Any]]]:
    """``fit_turns`` over a chat's whole transcript, summarizing when that is on.

    Only a caller holding every turn, first turn first, may use this; a
    re-fit of a view already chosen uses ``pin_turns``. *cancel* is this
    turn's Stop, which ends a summary the turn is waiting for. *defer* moves
    a due summary to the background, for a re-fit after the answer.
    """
    from gaia.agents.base.history_compaction import compact_turns

    return compact_turns(agent, turns, budget, on_cut, reporter, cancel, defer)


def pushed_turns(messages: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Group a flat message list into turns: each user message starts one."""
    turns: list[list[dict[str, Any]]] = []
    for message in messages:
        if message.get("role") == "user" or not turns:
            turns.append([])
        turns[-1].append(message)
    return turns


def turn_cost(turn: list[dict[str, Any]]) -> int:
    """Estimated tokens one turn takes in the history budget."""
    return _turn_cost(turn)


#: Tools whose results are document text, so the meter can show what files cost.
DOCUMENT_TOOLS = frozenset(
    {
        "query_documents",
        "query_specific_file",
        "search_indexed_chunks",
        "summarize_document",
        "dump_document",
        "read_file",
        "file_read",
    }
)

#: History this full warns that the next turns will push the oldest out.
HISTORY_WARN_FRACTION = 0.75

_RECORDED_RESULT_PREFIX = "[Recorded tool result: "


def _message_kind(message: dict[str, Any]) -> str:
    """``documents``, ``tools`` or ``history`` for one replayed message."""
    role = message.get("role")
    if role == "tool":
        return "documents" if message.get("name") in DOCUMENT_TOOLS else "tools"
    if message.get("tool_calls"):
        return "tools"
    content = message.get("content")
    if role == "user" and isinstance(content, str):
        if content.startswith(_RECORDED_RESULT_PREFIX):
            name = content[len(_RECORDED_RESULT_PREFIX) :].split("]", 1)[0]
            return "documents" if name in DOCUMENT_TOOLS else "tools"
    return "history"


#: Opens the per-turn memory block ``MemoryMixin`` prepends to a user message.
MEMORY_CONTEXT_HEADER = "[GAIA Memory Context]"

#: Closes that block, so a short user message never reads as its last line.
MEMORY_CONTEXT_FOOTER = (
    "[End GAIA Memory Context — the rest of this message is from the user]"
)

_FOOTER_BREAK = MEMORY_CONTEXT_FOOTER + "\n\n"

# Stored memories can quote or imitate the boundary. Treat separator, case,
# and dash variants as the same marker so none can close the user-message fence.
_FOOTER_SEPARATOR = r"(?:[^\S\n]|[-_‐-―−])*"
_FOOTER_LIKE_LINE = re.compile(
    rf"^.*\bend{_FOOTER_SEPARATOR}gaia{_FOOTER_SEPARATOR}memory"
    rf"{_FOOTER_SEPARATOR}context\b.*(?:\n|$)",
    re.IGNORECASE | re.MULTILINE,
)


def frame_user_message(context: str, user_input: str) -> str:
    """*user_input* behind the per-turn context block, fenced off from it."""
    if not context:
        return user_input
    # A stored note quoting the footer, or a near-copy, must not end the block
    # early.
    context = _FOOTER_LIKE_LINE.sub("", context).rstrip()
    if not context.startswith(MEMORY_CONTEXT_HEADER):
        context = f"{MEMORY_CONTEXT_HEADER}\n{context}"
    return f"{context}\n{_FOOTER_BREAK}{user_input}"


#: Opens the per-session prompt text that rides in the first user message.
SESSION_CONTEXT_HEADER = "[GAIA Session Context]"

#: Closes that block, so nothing inside it reads as the user's words.
SESSION_CONTEXT_FOOTER = (
    "[End GAIA Session Context — the rest of this message is from the user]"
)

_SESSION_FOOTER_LIKE_LINE = re.compile(
    rf"^.*\bend{_FOOTER_SEPARATOR}gaia{_FOOTER_SEPARATOR}session"
    rf"{_FOOTER_SEPARATOR}context\b.*(?:\n|$)",
    re.IGNORECASE | re.MULTILINE,
)


def frame_session_context(context: str, content: Any) -> Any:
    """*content* (text or content parts) behind the fenced session context."""
    if not context:
        return content
    # Memories and skill bodies can quote either fence; neither may close it early.
    context = _FOOTER_LIKE_LINE.sub("", context)
    context = _SESSION_FOOTER_LIKE_LINE.sub("", context).rstrip()
    block = f"{SESSION_CONTEXT_HEADER}\n{context}\n{SESSION_CONTEXT_FOOTER}"
    if isinstance(content, list):
        return [{"type": "text", "text": block}, *content]
    return f"{block}\n\n{content or ''}"


def with_session_context(
    messages: list[dict[str, Any]], context: str
) -> list[dict[str, Any]]:
    """A copy of *messages* whose first user question opens with *context*.

    Only the framed message is copied; *messages* itself is left as it is, so
    the block never reaches stored history and is rebuilt for every request.
    """
    if not context:
        return messages
    first_user = None
    for index, message in enumerate(messages):
        if message.get("role") != "user":
            continue
        content = message.get("content")
        if first_user is None:
            first_user = index
        if isinstance(content, list) or (
            isinstance(content, str) and not content.startswith(_RECORDED_RESULT_PREFIX)
        ):
            first_user = index
            break
    if first_user is None:
        raise ValueError(
            "A model request with session context has no user message to carry "
            "it; the memory, skills and working-directory text would be lost. "
            "Every agent request must include the user's message."
        )
    message = messages[first_user]
    framed = {
        **message,
        "content": frame_session_context(context, message.get("content")),
    }
    return [*messages[:first_user], framed, *messages[first_user + 1 :]]


#: Opens the note GAIA puts before a huge message (``_with_long_message_file``).
LONG_MESSAGE_NOTE_HEAD = "[GAIA: the user's message is "
#: Ends it; the user's words follow after a blank line.
LONG_MESSAGE_NOTE_TAIL = "never copy the message into a tool call.]"
_LONG_MESSAGE_BREAK = LONG_MESSAGE_NOTE_TAIL + "\n\n"


def user_text_of(content: str) -> str:
    """The user's own words in a message GAIA framed.

    Drops the note GAIA puts before a huge message, then the per-turn memory
    block ``frame_user_message`` adds, then the Agent UI's folder note.
    """
    if content.startswith(LONG_MESSAGE_NOTE_HEAD) and _LONG_MESSAGE_BREAK in content:
        content = content.partition(_LONG_MESSAGE_BREAK)[2]
    if content.startswith(MEMORY_CONTEXT_HEADER) and _FOOTER_BREAK in content:
        content = content.partition(_FOOTER_BREAK)[2]
    return without_folder_note(content)


def _turn_preview(turn: list[dict[str, Any]], limit: int = 60) -> str:
    for message in turn:
        content = message.get("content")
        if message.get("role") == "user" and isinstance(content, str) and content:
            content = content.removeprefix(HIDDEN_TURNS_NOTE).lstrip("\n")
            text = " ".join(user_text_of(content).split())
            if not text:
                continue
            return text if len(text) <= limit else text[: limit - 1] + "…"
    return "(a turn with no question text)"


#: System-prompt fragments the context breakdown names on their own.
_SKILL_FRAGMENTS = ("get_skill_catalog_system_prompt", "get_skills_system_prompt")
_MEMORY_FRAGMENTS = ("get_memory_system_prompt",)


def _fragments(agent: Any, prompt: str, methods: tuple) -> str:
    """The composed prompt's fragments that *methods* produced, joined."""
    origins = getattr(agent, "_mixin_prompt_origins", None) or {}
    return "\n\n".join(
        text for text, origin in origins.items() if origin in methods and text in prompt
    )


def _message_text(message: dict[str, Any]) -> str:
    """The text of one replayed message that reaches the model."""
    parts = []
    content = message.get("content")
    if isinstance(content, str):
        parts.append(content)
    elif isinstance(content, list):
        parts.extend(
            p.get("text", "") for p in content if isinstance(p, dict) and p.get("text")
        )
    for call in message.get("tool_calls") or []:
        function = call.get("function") or {}
        parts.append(f"{function.get('name', '')} {function.get('arguments', '')}")
    return "\n".join(p for p in parts if p)


def context_usage(
    agent: Any,
    turns: list[list[dict[str, Any]]],
    query: str = "",
    count: Callable[[str], int] = count_tokens,
) -> dict[str, Any]:
    """What the next model call holds, by kind, and which turns go next.

    Mirrors ``select_history`` without reporting a cut, so it can be asked as
    often as the chat likes. Which turns are in view is decided with
    ``count_tokens``, as ``select_history`` decides it; the sizes reported are
    measured with *count*, which may be the loaded model's own tokenizer.

    ``skills`` and ``memory`` are the parts of ``system`` those fragments
    take; ``tool_definitions`` is the part of ``tools`` the schemas take, the
    rest being tool calls and results replayed from earlier turns.
    """
    window = context_window(agent)
    budget = history_budget(agent, query)
    prompt = prompt_text(agent)
    schemas = getattr(agent, "_openai_tools", None) or []
    tool_definitions = count(json.dumps(schemas, ensure_ascii=False)) if schemas else 0
    usage = {
        "window": window,
        "reply_reserve": _reply_reserve(agent),
        "system": count(prompt),
        "skills": count(_fragments(agent, prompt, _SKILL_FRAGMENTS)),
        "memory": count(_fragments(agent, prompt, _MEMORY_FRAGMENTS)),
        "tools": tool_definitions,
        "tool_definitions": tool_definitions,
        "documents": 0,
        "history": 0,
        "query": count(query) if query else 0,
        "thinking": 0,
        "history_budget": max(budget, 0),
        "history_used": 0,
        "turns_in_view": 0,
        "turns_hidden": len(turns),
        "turns_summarized": 0,
        "at_risk": [],
        "at_risk_tokens": 0,
    }
    if budget > 0:
        from gaia.agents.base.history_compaction import (
            CompactionError,
            stored_summary,
            strip_summary,
            summary_cost,
            with_summary,
        )

        # Measure what the next turn replays: a stored summary, then the turns after it.
        record = stored_summary(agent, turns, budget)
        view = turns
        plan = None
        if record is not None and summary_cost(record) < budget:
            rest = [strip_summary(t) for t in turns[record.boundary :]]
            plan = _plan_history(rest, budget - summary_cost(record))
            try:
                kept = with_summary(
                    [plan.turn(i) for i, _ in plan.retained], record.text
                )
            except CompactionError:
                # Nothing left carries it, so the next turn drops the summary too.
                plan = None
            else:
                view = rest
                usage["turns_summarized"] = record.boundary
                replayed = [(i, turn_cost(t)) for (i, _), t in zip(plan.retained, kept)]
        if plan is None:
            plan = _plan_history(turns, budget)
            kept = [plan.turn(i) for i, _ in plan.retained]
            replayed = plan.retained
        turns = view
        usage["turns_in_view"] = len(plan.retained)
        usage["turns_hidden"] = plan.evicted + plan.unreplayable
        texts: dict[str, list[str]] = {
            "documents": [],
            "tools": [],
            "history": [],
            "thinking": [],
        }
        # Earlier turns' reasoning is stripped before sending unless resent.
        resent = bool(getattr(agent, "resend_reasoning_across_requests", False))
        for (_, cost), turn in zip(replayed, kept):
            usage["history_used"] += cost
            for message in turn:
                texts[_message_kind(message)].append(_message_text(message))
                if resent:
                    texts["thinking"].append(_reasoning_text(message))
        # One count per kind: *count* may be a request to the model server.
        for kind, parts in texts.items():
            if parts:
                usage[kind] += count("\n".join(parts))
        if usage["history_used"] >= budget * HISTORY_WARN_FRACTION:
            # Overflow evicts the oldest turns down to half the budget.
            remaining = usage["history_used"]
            for index, cost in replayed[:-1]:
                if remaining <= budget // 2:
                    break
                remaining -= cost
                usage["at_risk"].append(_turn_preview(turns[index]))
                usage["at_risk_tokens"] += cost
    agent._context_forecast = {key: deepcopy(usage[key]) for key in _FORECAST_FIELDS}
    return _with_latest_load(agent, usage)


# ── The load on the model server ─────────────────────────────────────────────

#: The parts of one request the meter itemizes; together they are the estimate.
LOAD_PARTS = ("system", "tools", "documents", "history", "query", "thinking")
#: Parts inside parts: skills and memory are in ``system``, schemas in ``tools``.
_SUB_PARTS = ("skills", "memory", "tool_definitions")
#: ``context_usage`` fields about the next turn's history, not one request.
_FORECAST_FIELDS = (
    "reply_reserve",
    "history_budget",
    "history_used",
    "turns_in_view",
    "turns_hidden",
    "turns_summarized",
    "at_risk",
    "at_risk_tokens",
)
#: The fields a measured request sets in a later ``context_usage``.
_LOAD_FIELDS = (
    ("window", "used", "estimated_used", "other", "measured") + LOAD_PARTS + _SUB_PARTS
)


def _reasoning_text(message: dict[str, Any]) -> str:
    reasoning = message.get("reasoning_content")
    return reasoning if isinstance(reasoning, str) else ""


def _whole(value: Any) -> Optional[int]:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def sent_model(agent: Any) -> Optional[str]:
    """The model the agent's requests go to: a mid-session switch counts."""
    model = getattr(getattr(agent, "chat", None), "effective_model", None)
    if isinstance(model, str) and model:
        return model
    model = getattr(agent, "model_id", None)
    return model if isinstance(model, str) and model else None


def context_measurement(stats: Any, model: Optional[str]) -> Optional[dict[str, Any]]:
    """Lemonade's own count of one request, from that step's backend *stats*.

    Only ``x_lemonade_context`` (``stats["context"]``) is taken: it belongs to
    the request, while ``/stats`` is whichever request the server finished
    last. None for any other server; the meter estimates there.
    """
    context = stats.get("context") if isinstance(stats, dict) else None
    if not isinstance(context, dict):
        return None
    prompt = _whole(context.get("last_prompt_tokens"))
    if not prompt:
        # Zero can mean "fully cached, not counted", never an empty prompt.
        return None
    measured: dict[str, Any] = {
        "source": "lemonade",
        "model": model,
        "prompt_tokens": prompt,
        "completion_tokens": _whole(stats.get("completion_tokens")) or 0,
    }
    window = _whole(context.get("capacity_tokens"))
    if window:
        measured["window"] = window
    cached = _whole(context.get("cached_prompt_tokens"))
    if cached is not None:
        measured["cached_tokens"] = cached
    slot = _whole(context.get("slot_id"))
    if slot is not None:
        measured["slot"] = slot
    return measured


def _with_load(
    usage: dict[str, Any], measured: Optional[dict[str, Any]]
) -> dict[str, Any]:
    """*usage* totalled: the server's count when *measured*, else the estimate.

    The parts stay estimates. When they add up to more than the server
    counted they are scaled down to fit; what they leave over is ``other``:
    chat formatting and whatever else the estimate cannot itemize.
    """
    estimated = sum(usage[key] for key in LOAD_PARTS)
    usage["estimated_used"] = estimated
    usage["other"] = 0
    usage["measured"] = measured
    if measured is None:
        usage["used"] = estimated
        return usage
    total = measured["prompt_tokens"] + measured["completion_tokens"]
    if estimated > total:
        for key in LOAD_PARTS + _SUB_PARTS:
            usage[key] = usage[key] * total // estimated
    usage["other"] = total - sum(usage[key] for key in LOAD_PARTS)
    usage["used"] = total
    if measured.get("window"):
        usage["window"] = measured["window"]
    return usage


def _with_latest_load(agent: Any, usage: dict[str, Any]) -> dict[str, Any]:
    """*usage*, showing the server's count of the chat's latest request if it has one.

    Until the next request goes out the server holds that one, so the meter
    shows its load and parts. The forecast fields (history budget, turns at
    risk) stay this estimate's own. A count taken before a switch of model or
    window describes another load and is not used.
    """
    latest = getattr(agent, "_request_context", None)
    if (
        isinstance(latest, dict)
        and isinstance(latest.get("measured"), dict)
        and latest["measured"].get("model") == sent_model(agent)
        and getattr(agent, "_request_context_window", None) == usage["window"]
    ):
        usage.update({key: deepcopy(latest[key]) for key in _LOAD_FIELDS})
        return usage
    return _with_load(usage, None)


def _request_counter(agent: Any) -> Callable[[str], int]:
    """``count_tokens`` remembering the texts of the agent's last request.

    A turn re-sends everything before its newest step, so each request only
    counts what is new. Only the texts this request sends are kept.
    """
    previous = getattr(agent, "_request_token_counts", None) or {}
    current: dict[str, int] = {}
    agent._request_token_counts = current

    def count(text: str) -> int:
        if not text:
            return 0
        tokens = current.get(text)
        if tokens is None:
            tokens = previous.get(text)
            if tokens is None:
                tokens = count_tokens(text)
            current[text] = tokens
        return tokens

    return count


def request_context_usage(
    agent: Any,
    messages: list[dict[str, Any]],
    measured: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """What one request held, by kind: the ``context_usage`` shape, live in a turn.

    *messages* are the ones sent with the reply they got; reasoning sent back
    inside a turn is ``thinking``. With *measured* (:func:`context_measurement`)
    the total is the server's count of the prompt and the reply. The forecast
    fields are the latest ``context_usage`` estimate's, as they concern the
    next turn.
    """
    count = _request_counter(agent)
    forecast = getattr(agent, "_context_forecast", None)
    if not isinstance(forecast, dict):
        forecast = {
            "reply_reserve": _reply_reserve(agent),
            "history_budget": 0,
            "history_used": 0,
            "turns_in_view": 0,
            "turns_hidden": 0,
            "turns_summarized": 0,
            "at_risk": [],
            "at_risk_tokens": 0,
        }
    prompt = prompt_text(agent)
    schemas = getattr(agent, "_openai_tools", None) or []
    definitions = count(json.dumps(schemas, ensure_ascii=False)) if schemas else 0
    usage: dict[str, Any] = {
        "window": context_window(agent),
        **deepcopy(forecast),
        "system": count(prompt),
        "skills": count(_fragments(agent, prompt, _SKILL_FRAGMENTS)),
        "memory": count(_fragments(agent, prompt, _MEMORY_FRAGMENTS)),
        "tools": definitions,
        "tool_definitions": definitions,
        "documents": 0,
        "history": 0,
        "query": 0,
        "thinking": 0,
    }
    for message in messages:
        usage[_message_kind(message)] += count(_message_text(message))
        usage["thinking"] += count(_reasoning_text(message))
    return _with_load(usage, measured)


def _locked(method):
    """Run *method* under the history's lock: a host may run turns on any thread."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)

    return wrapper


#: Ends the stand-in of a turn that was cut short, so a resumed
#: conversation knows that turn never finished.
INTERRUPTED_NOTE = "This answer was interrupted when GAIA closed."


def with_interrupted_note(messages: list[dict]) -> list[dict]:
    """*messages* ending with :data:`INTERRUPTED_NOTE`, in the last reply when
    there is one, so roles still alternate."""
    last = messages[-1] if messages else None
    if (
        last
        and last.get("role") == "assistant"
        and isinstance(last.get("content"), str)
    ):
        text = last["content"].strip()
        noted = f"{text}\n\n{INTERRUPTED_NOTE}" if text else INTERRUPTED_NOTE
        return [*messages[:-1], {**last, "content": noted}]
    return [*messages, {"role": "assistant", "content": INTERRUPTED_NOTE}]


class SessionHistory(list):
    """A bounded model view backed by a complete, optionally durable transcript.

    ``clear`` also erases the archive so clearing a TUI session cannot resurrect
    earlier evidence. Each append is committed before the next turn starts.
    """

    def __init__(self, path=None):
        import sqlite3
        from pathlib import Path

        super().__init__()
        #: Names this transcript's conversation for its stored chat summaries.
        self.scope: Optional[str] = (
            f"transcript:{Path(path).resolve()}" if path is not None else None
        )
        if path is not None:
            path = Path(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            # Transcripts contain local file contents; keep new archives private.
            import os

            try:
                os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            except FileExistsError:
                pass  # existing transcript, or another process just created it
        self._lock = threading.RLock()
        # Turns may run on a thread other than the one that opened the history.
        self._db = sqlite3.connect(
            str(path) if path is not None else ":memory:", check_same_thread=False
        )
        # owner: the process running a stand-in turn (gaia.utils.process_owner);
        # NULL once the turn is recorded.
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS turns "
            "(id INTEGER PRIMARY KEY, messages TEXT NOT NULL, owner TEXT)"
        )
        columns = {row[1] for row in self._db.execute("PRAGMA table_info(turns)")}
        if "owner" not in columns:
            try:
                self._db.execute("ALTER TABLE turns ADD COLUMN owner TEXT")
            except sqlite3.OperationalError as exc:
                # Another process migrated the same archive first.
                if "duplicate column" not in str(exc):
                    raise
        self._db.commit()
        self._cuts = CutReporter()
        self._pending: Optional[int] = None

    @_locked
    def begin(self, messages: list[dict]) -> None:
        """Save a stand-in for the turn now starting, so the transcript has it
        even if the process is killed before the turn ends.

        The next :meth:`record` replaces it; :meth:`discard_pending` drops it.
        It is marked as this process's, so a process sharing the file leaves a
        turn that is still running out of its model view.
        """
        from gaia.utils.process_owner import current_owner

        with self._db:
            cursor = self._db.execute(
                "INSERT INTO turns(messages, owner) VALUES (?, ?)",
                (json.dumps(messages, ensure_ascii=False), current_owner()),
            )
        self._pending = cursor.lastrowid

    @_locked
    def keep_pending(self) -> None:
        """Leave the stand-in as the turn's entry: it never finished."""
        if self._pending is not None:
            with self._db:
                self._db.execute(
                    "UPDATE turns SET owner = NULL WHERE id = ?", (self._pending,)
                )
        self._pending = None

    @_locked
    def discard_pending(self) -> None:
        """Drop the stand-in of a turn that ended without being recorded."""
        if self._pending is None:
            return
        with self._db:
            self._db.execute("DELETE FROM turns WHERE id = ?", (self._pending,))
        self._pending = None

    @_locked
    def record(self, messages: list[dict]) -> None:
        """Persist a complete turn without modifying its native tool IDs."""
        payload = json.dumps(messages, ensure_ascii=False)
        with self._db:
            replaced = 0
            if self._pending is not None:
                replaced = self._db.execute(
                    "UPDATE turns SET messages = ?, owner = NULL WHERE id = ?",
                    (payload, self._pending),
                ).rowcount
            if not replaced:
                # No stand-in (or another process cleared the session since).
                self._db.execute("INSERT INTO turns(messages) VALUES (?)", (payload,))
        self._pending = None

    @_locked
    def prepare(
        self,
        agent: Any,
        query: str,
        on_cut: Optional[Callable[[HistoryCut], None]] = None,
        defer: bool = False,
    ) -> None:
        """Rebuild the bounded view for the currently selected model.

        *defer* is for a rebuild nobody watches (after the answer, or when a
        session opens): a due summary is written in the background and the
        next turn's rebuild announces it.
        """
        turns = self.turns(agent)
        agent._history_scope = self.scope
        # Only a reporting rebuild moves the baseline; the others tell nobody.
        self[:] = [
            message
            for turn in fit_agent_turns(
                agent,
                turns,
                history_budget(agent, query),
                on_cut,
                self._cuts if on_cut is not None else None,
                defer=defer,
            )
            for message in turn
        ]

    @_locked
    def turns(self, agent: Any) -> list[list[dict]]:
        """Every finished turn, in the form the model view is chosen from."""
        from gaia.utils.process_owner import owner_is_gone

        # A running turn's stand-in, ours or another live process's, is for
        # the transcript, not the model; a dead owner's never finished.
        turns = [
            json.loads(messages)
            for row_id, messages, owner in self._db.execute(
                "SELECT id, messages, owner FROM turns ORDER BY id"
            )
            if row_id != self._pending and (owner is None or owner_is_gone(owner))
        ]
        if (
            hasattr(agent, "_uses_native_tool_calls")
            and not agent._uses_native_tool_calls()
        ):
            turns = text_tool_history(turns)
        return turns

    @_locked
    def clear(self) -> None:
        with self._db:
            self._db.execute("DELETE FROM turns")
        if self.scope is not None:
            from gaia.agents.base.history_compaction import forget_chat

            forget_chat(self.scope)
        super().clear()
        self._cuts = CutReporter()
        self._pending = None

    @_locked
    def close(self) -> None:
        self._db.close()
