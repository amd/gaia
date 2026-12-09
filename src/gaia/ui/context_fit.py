# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Whether a chat's history fits a smaller context window, and folding it so it does.

The session panel asks before it shrinks a local model's window: a chat whose
replayed history no longer fits would lose its oldest turns from the model's
view. Where summaries run, the chat's older turns are folded now, with the
chat's own model, into the summary its next turn replays.

The turns are built the way the agent that answers the chat builds them, so
the stored summary's chain keys match and the next turn reuses it.
"""

from __future__ import annotations

from contextlib import ExitStack
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

from gaia.logger import get_logger

logger = get_logger(__name__)

#: Why summaries can't fold this chat's older turns, as the panel names it.
BLOCKER_HARNESS = "harness"
BLOCKER_LOCKED = "locked"
BLOCKER_LIGHT = "light"
BLOCKER_OFF = "off"

_BLOCKER_TEXT = {
    BLOCKER_HARNESS: (
        "Fast and light (gaiacpp) doesn't summarize older turns. Switch to "
        "Full-featured in Settings > Agent & model to summarize them first."
    ),
    BLOCKER_LOCKED: (
        "Chat summaries are off because GAIA_HISTORY_COMPACTION is set to off. "
        "Unset it and restart GAIA to summarize older turns first."
    ),
    BLOCKER_LIGHT: (
        "Light mode doesn't summarize older turns. Leave Light mode in Settings > "
        "Features to summarize them first."
    ),
    BLOCKER_OFF: (
        "Chat summaries are off. Turn on Summarize long chats in Settings > "
        "Memory to summarize older turns first."
    ),
}


class ContextFitError(Exception):
    """A check or fold that cannot run; ``status`` is the HTTP status to answer with."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def summaries_blocker(agent_type: str) -> Optional[str]:
    """Why this chat's older turns can't be summarized, or None when they can."""
    from gaia import harness_modes
    from gaia.agents.base.history_compaction import (
        UNSUMMARIZED_MODE,
        compaction_enabled,
        compaction_env_override,
    )
    from gaia.daemon.sidecars import fetch

    from ._chat_helpers import _turn_program

    if _turn_program(agent_type) == fetch.NATIVE_FLAGSHIP:
        return BLOCKER_HARNESS
    if compaction_enabled():
        return None
    if compaction_env_override() is False:
        return BLOCKER_LOCKED
    if harness_modes.current().mode == UNSUMMARIZED_MODE:
        return BLOCKER_LIGHT
    return BLOCKER_OFF


def _target(db, session_id: str) -> Tuple[dict, Any, Optional[str]]:
    """The chat, its in-process agent if one is cached, and the model it runs."""
    from ._chat_helpers import (
        cached_session_agent,
        get_agent_registry,
        resolve_session_model,
    )

    session = db.get_session(session_id)
    if not session:
        raise ContextFitError(404, "Session not found")
    agent = cached_session_agent(session_id)
    model = getattr(agent, "model_id", None) if agent is not None else None
    if not model:
        model = resolve_session_model(
            session,
            session.get("agent_type") or "chat",
            db.get_setting("custom_model"),
            get_agent_registry(),
        )[0]
    return session, agent, model


def _chat_turns(db, session_id: str, agent: Any, model: str) -> List[list]:
    """The chat's whole transcript as the agent answering it reads it."""
    from gaia.agents.base.history import text_tool_history, transcript_turns
    from gaia.llm.lemonade_client import uses_native_tool_calls

    from ._chat_helpers import model_context_messages, model_turns

    if agent is not None:
        return model_turns(agent, db, session_id)
    # As the relay sends them and the sidecar reads them (``_as_model_turns``).
    turns = transcript_turns(model_context_messages(db, session_id))
    return turns if uses_native_tool_calls(model) else text_tool_history(turns)


def _overhead(session_id: str, agent: Any) -> Tuple[int, bool]:
    """Tokens the agent's prompt and tool schemas take, and whether they were measured.

    A relayed chat's agent measures them each turn; before its first turn
    since GAIA started, nothing is known and the history may take half the
    window, as the relay itself assumes.
    """
    from gaia.agents.base.history import history_overhead

    from ._chat_helpers import relayed_context

    if agent is not None:
        return history_overhead(agent, ""), True
    usage = (relayed_context(session_id) or {}).get("usage")
    if not usage:
        return 0, False
    tools = usage.get("tool_definitions", usage.get("tools", 0))
    return int(usage.get("system", 0)) + int(tools), True


def _hidden(turns: List[list], budget: int) -> int:
    from gaia.agents.base.history import fit_turns

    return len(turns) - len(fit_turns(turns, budget)) if turns else 0


def _sizing_errors() -> tuple:
    from gaia.config import GaiaConfigError
    from gaia.llm.lemonade_client import LemonadeClientError
    from gaia.llm.model_fit import ModelFitError

    return (LemonadeClientError, ModelFitError, GaiaConfigError)


def _local(model: Optional[str]) -> bool:
    from ._chat_helpers import _ui_cloud_provider

    return bool(model) and not _ui_cloud_provider(model)


def context_fit(db, session_id: str, ctx_size: Optional[int] = None) -> Dict[str, Any]:
    """How much history this chat replays, and whether it fits *ctx_size* tokens."""
    from gaia.agents.base.history import local_history_budget, model_context_window
    from gaia.agents.base.history_compaction import (
        CompactionError,
        replayed_cost,
        strip_summary,
    )

    session, agent, model = _target(db, session_id)
    blocker = summaries_blocker(session.get("agent_type") or "chat")
    summaries = {"available": blocker is None, "blocker": blocker}
    if not _local(model):
        return {"model": model, "local": False, "summaries": summaries}
    turns = _chat_turns(db, session_id, agent, model)
    overhead, measured = _overhead(session_id, agent)
    try:
        window = model_context_window(model)
        history = replayed_cost(f"session:{session_id}", turns)
    except CompactionError as e:
        raise ContextFitError(503, f"Couldn't read this chat's summary: {e}") from e
    except _sizing_errors() as e:
        raise ContextFitError(
            503, f"Couldn't read {model}'s context window: {e}"
        ) from e
    budget_now = local_history_budget(window, overhead)
    view: Dict[str, Any] = {
        "model": model,
        "local": True,
        "window": window,
        "turns": len(turns),
        "history_tokens": history,
        "history_budget": budget_now,
        "overhead_measured": measured,
        "summaries": summaries,
    }
    if ctx_size is not None:
        if ctx_size <= 0:
            raise ContextFitError(422, "ctx_size must be a positive token count.")
        budget = local_history_budget(ctx_size, overhead)
        stripped = [strip_summary(t) for t in turns]
        view["fit"] = {
            "ctx_size": ctx_size,
            "history_budget": budget,
            "fits": history <= budget,
            # Turns a switch would newly put out of view were they dropped, not summarized.
            "turns_hidden": max(
                0, _hidden(stripped, budget) - _hidden(stripped, budget_now)
            ),
        }
    return view


class _FoldChat:
    """The chat's model, asked through the UI backend's own client for a summary."""

    def __init__(self, model: str, client: Any):
        self.effective_model = model
        self._client = client

    def send_messages(
        self,
        messages: List[Dict[str, Any]],
        system_prompt: Optional[str] = None,
        max_tokens: Optional[int] = None,
        temperature: float = 0.2,
        **kwargs: Any,
    ) -> SimpleNamespace:
        sent = [{"role": "system", "content": system_prompt}] if system_prompt else []
        data = self._client.chat_completions(
            self.effective_model,
            [*sent, *messages],
            max_tokens=max_tokens,
            temperature=temperature,
            stream=False,
            timeout=900,
            auto_download=False,
            **kwargs,
        )
        choice = (data.get("choices") or [{}])[0]
        return SimpleNamespace(text=(choice.get("message") or {}).get("content") or "")


def _is_loaded(client: Any, model: str) -> bool:
    loaded = client.health_check(timeout=5.0).get("all_models_loaded", [])
    return any((m.get("model_name") or "").lower() == model.lower() for m in loaded)


def compact_chat(db, session_id: str, ctx_size: int) -> Dict[str, Any]:
    """Summarize this chat's older turns so its history fits a *ctx_size* window. Blocking.

    Runs the chat's own model, loaded at its current window. Raises
    :class:`ContextFitError` when summaries can't run here or the summary
    call fails; nothing is changed then.
    """
    from gaia.agents.base.history import local_history_budget
    from gaia.agents.base.history_compaction import CompactionError, compact_now
    from gaia.daemon.broker_client import BrokerUnavailableError, model_lease
    from gaia.llm.lemonade_client import LemonadeClient
    from gaia.llm.lemonade_manager import LemonadeManager

    from ._chat_helpers import _maybe_load_expected_model

    if ctx_size <= 0:
        raise ContextFitError(422, "ctx_size must be a positive token count.")
    session, agent, model = _target(db, session_id)
    if not _local(model):
        raise ContextFitError(
            422, "A cloud model's context window is its provider's; nothing to fit."
        )
    blocker = summaries_blocker(session.get("agent_type") or "chat")
    if blocker is not None:
        raise ContextFitError(409, _BLOCKER_TEXT[blocker])
    turns = _chat_turns(db, session_id, agent, model)
    overhead, _ = _overhead(session_id, agent)
    budget = local_history_budget(ctx_size, overhead)
    client = LemonadeClient(base_url=LemonadeManager.get_base_url(), verbose=False)
    fold_agent = SimpleNamespace(
        model_id=model,
        chat=_FoldChat(model, client),
        _history_scope=f"session:{session_id}",
    )
    try:
        with ExitStack() as lease:
            lease.enter_context(model_lease(model, priority="interactive"))
            _maybe_load_expected_model(model)
            # Unloaded, Lemonade would load it at its own, smaller window.
            if not _is_loaded(client, model):
                raise ContextFitError(
                    503,
                    f"{model} could not be loaded to summarize this chat, often "
                    "because there is not enough free memory. Close other apps "
                    "and try again; gaia.log says why. The context size was not "
                    "changed.",
                )
            done = compact_now(fold_agent, turns, budget)
    except CompactionError as e:
        logger.error("Summarizing chat %s before a resize failed: %s", session_id, e)
        raise ContextFitError(
            503,
            f"Couldn't summarize this chat's older turns: {e}. The context size "
            f"was not changed. Check that {model} runs in Settings > Agent & "
            "model, then try again; gaia.log has the details.",
        ) from e
    except (BrokerUnavailableError, RuntimeError, *_sizing_errors()) as e:
        logger.error("Loading %s to summarize chat %s failed: %s", model, session_id, e)
        raise ContextFitError(
            503,
            f"{model} could not be loaded to summarize this chat: {e}. The "
            "context size was not changed.",
        ) from e
    return {
        "ctx_size": ctx_size,
        "history_budget": budget,
        "turns_folded": done.turns,
        "tokens_before": done.tokens_before,
        "tokens_after": done.tokens_after,
        "summary_tokens": done.summary_tokens,
        "fits": done.tokens_after <= budget,
    }
