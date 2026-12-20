#!/usr/bin/env python3
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""
Gaia Agent SDK - Unified text chat integration with conversation history
"""

import json
import logging
import os
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from gaia.chat.prompts import Prompts
from gaia.daemon.broker_client import LeaseWaitCancelled, lease_cancel_scope
from gaia.llm import create_client
from gaia.llm.base_client import LLMClient
from gaia.llm.claude_defaults import DEFAULT_CLAUDE_MODEL
from gaia.llm.context_choice import cloud_context_window
from gaia.llm.exceptions import NotSupportedError
from gaia.llm.lemonade_client import (
    LemonadeClient,
    cloud_model_info,
    cloud_model_provider,
    resolve_ctx_size,
    resolve_local_chat_model,
)
from gaia.llm.providers.lemonade import _NATIVE_TC_KEY, NATIVE_TOOL_CALLS_PREFIX
from gaia.llm.reasoning import ReasoningOnlyReplyError, ReasoningStreamFilter
from gaia.llm.retry import stopped_by_user
from gaia.logger import get_logger
from gaia.utils import perf_trace

#: Threads inside ``AgentSDK.side_request``; their calls are not the turn's.
_SIDE_CALLS = threading.local()


def _is_tool_call_envelope(chunk: str, tools: Optional[List[Dict]]) -> bool:
    """Whether *chunk* is the provider's native tool-call envelope, not prose.

    A cloud model on the in-text tool format gets no ``tools`` yet can still
    call one natively; then only a whole JSON envelope counts, so a model
    merely quoting the prefix stays text.
    """
    if not chunk.startswith(NATIVE_TOOL_CALLS_PREFIX):
        return False
    if tools:
        return True
    try:
        envelope = json.loads(chunk)
    except ValueError:
        return False
    return isinstance(envelope, dict) and isinstance(envelope.get(_NATIVE_TC_KEY), list)


class LLMCallCancelled(Exception):
    """The caller cancelled a model call; nothing it produced is returned."""


class RequestRefused(Exception):
    """``before_llm_call`` declined to send a request. Not an error to log."""


def _usage_as_stats(usage: Any) -> Dict[str, Any]:
    """An OpenAI-shape ``usage`` dict as per-call stats, cached count lifted out."""
    if not isinstance(usage, dict):
        return {}
    stats = dict(usage)
    details = usage.get("prompt_tokens_details")
    if "cached_tokens" not in stats and isinstance(details, dict):
        cached = details.get("cached_tokens")
        if cached is not None:
            stats["cached_tokens"] = cached
    details = usage.get("completion_tokens_details")
    if "reasoning_tokens" not in stats and isinstance(details, dict):
        reasoning = details.get("reasoning_tokens")
        if reasoning is not None:
            stats["reasoning_tokens"] = reasoning
    return stats


class RAGContextError(RuntimeError):
    """Document context could not be added, so the question was not sent."""


#: Below this many tokens of document context a RAG answer is not grounded.
_MIN_RAG_CONTEXT_TOKENS = 500

_TROUBLESHOOTING_URL = "https://amd-gaia.ai/docs/reference/troubleshooting"

#: How to get a larger window, by where the window came from.
_LARGER_WINDOW_HINT = {
    "local": ", or load the model with a larger window (GAIA_CTX_SIZE)",
    "pin": ", or raise the client's ctx_size_override",
    "cloud": ", or raise max_context_tokens if you capped it (gaia config set)",
}


@dataclass
class AgentConfig:
    """Configuration for AgentSDK."""

    # The PC's default from setup: a small PC never downloads Gemma.
    model: str = field(default_factory=resolve_local_chat_model)
    max_tokens: int = 512
    temperature: Optional[float] = None
    top_p: Optional[float] = None  # None = the provider's default
    system_prompt: Optional[str] = None
    max_history_length: int = 4  # Number of conversation pairs to keep
    show_stats: bool = False
    logging_level: str = "INFO"
    use_claude: bool = False  # Use Claude API
    use_local_llm: bool = (
        True  # Use local LLM (computed as not use_claude if not explicitly set)
    )
    claude_model: str = DEFAULT_CLAUDE_MODEL  # Claude model when use_claude=True
    base_url: Optional[str] = (
        None  # Lemonade server base URL (None = use LEMONADE_BASE_URL env var)
    )
    assistant_name: str = "gaia"  # Name to use for the assistant in conversations


@dataclass
class AgentResponse:
    """Response from chat operations."""

    text: str
    history: Optional[List[str]] = None
    stats: Optional[Dict[str, Any]] = None
    is_complete: bool = True
    # Token usage from the provider's completion response, when it carried
    # one (#1891) — additive field alongside ``stats``, which stays exactly
    # as it was (the polled ``/stats`` measurement). ``None`` for providers/
    # calls that don't expose per-call usage.
    usage: Optional[Dict[str, Any]] = None
    # Why the reply ended, as the provider reported it; ``"length"`` means
    # the output-token limit cut it off.
    finish_reason: Optional[str] = None
    # The model's reasoning for this reply, kept apart from ``text``.
    reasoning: Optional[str] = None


class AgentSDK:
    """
    Gaia Agent SDK - Unified text chat integration with conversation history.

    This SDK provides a simple interface for integrating Gaia's text chat
    capabilities with conversation memory into applications.

    Example usage:
        ```python
        from gaia.chat.sdk import AgentSDK, AgentConfig

        # Create SDK instance
        config = AgentConfig(show_stats=True)
        chat = AgentSDK(config)

        # Single message (synchronous — send() is a regular def)
        response = chat.send("Hello, how are you?")
        print(response.text)

        # Streaming chat (synchronous generator)
        for chunk in chat.send_stream("Tell me a story"):
            print(chunk.text, end="", flush=True)

        # Get conversation history
        history = chat.get_history()
        ```
    """

    def __init__(
        self,
        config: Optional[AgentConfig] = None,
        llm_client: Optional[LLMClient] = None,
    ):
        """
        Initialize the AgentSDK.

        Args:
            config: Configuration options. If None, uses defaults.
            llm_client: The model client to use. When given, no other client
                is built and ``config.model`` is the id sent to it.
        """
        self.config = config or AgentConfig()
        self.log = get_logger(__name__)
        self.log.setLevel(getattr(logging, self.config.logging_level))

        self._host_client = llm_client is not None
        if llm_client is not None:
            self.llm_client = llm_client
        else:
            # Initialize LLM client - factory auto-detects provider and validates
            self.llm_client = create_client(
                use_claude=self.config.use_claude,
                model=(
                    self.config.claude_model
                    if self.config.use_claude
                    else self.config.model
                ),
                base_url=self.config.base_url,
                # The SDK supplies per-request prompts, including runtime overrides.
                system_prompt=None,
            )

        # Store conversation history
        self.chat_history = deque(maxlen=self.config.max_history_length * 2)
        # Cloud models whose window this client already looked up in the catalog.
        self._catalog_read_for: set = set()

        # RAG support
        self.rag = None
        self.rag_enabled = False

        self.log.debug("AgentSDK initialized")

    @property
    def effective_model(self) -> str:
        """Model id actually sent to the provider.

        With ``use_claude`` the configured local model id would 404 against
        Anthropic, so the claude model wins.
        """
        if self.config.use_claude:
            return self.config.claude_model
        return self.config.model

    def _format_history_for_context(self) -> str:
        """Format chat history for inclusion in LLM context using model-specific formatting."""
        history_list = list(self.chat_history)
        return Prompts.format_chat_history(
            self.config.model,
            history_list,
            self.config.assistant_name,
            self.config.system_prompt,
        )

    def _warn_if_budget_exhausted(
        self, text: Any, finish_reason: Any, max_tokens: Any
    ) -> None:
        """Name the cause when the token limit ended the reply before any answer."""
        if finish_reason != "length" or (isinstance(text, str) and text.strip()):
            return
        self.log.warning(
            "Model %s hit max_tokens=%s before writing any answer, so the reply "
            "is empty (a reasoning model can spend the whole budget thinking — "
            "see AgentResponse.reasoning). Raise max_tokens in AgentConfig or "
            "pass max_tokens=... to this call.",
            self.effective_model,
            max_tokens,
        )

    def _generate_conversation(
        self,
        full_prompt: str,
        enhanced_message: str,
        *,
        no_history: bool = False,
        **kwargs,
    ):
        """Keep custom instructions in the provider's native system channel."""
        if not self.config.system_prompt:
            return self.llm_client.generate(
                full_prompt, model=self.effective_model, **kwargs
            )
        messages = [{"role": "system", "content": self.config.system_prompt}]
        if not no_history:
            for entry in self.get_formatted_history():
                # Stored assistant prefixes can outlive a display-name change.
                role = "user" if entry["role"] == "user" else "assistant"
                messages.append({"role": role, "content": entry["message"]})
            if len(messages) > 1:
                messages[-1] = {"role": "user", "content": enhanced_message}
            else:
                messages.append({"role": "user", "content": enhanced_message})
        else:
            messages.append({"role": "user", "content": enhanced_message})
        return self.llm_client.chat(messages, model=self.effective_model, **kwargs)

    def _normalize_message_content(self, content: Any) -> str:
        """
        Convert message content into a string for prompt construction, handling structured payloads.
        """
        if content is None:
            return ""
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = []
            for entry in content:
                if isinstance(entry, dict):
                    if entry.get("type") == "text":
                        parts.append(entry.get("text", ""))
                    else:
                        parts.append(json.dumps(entry))
                else:
                    parts.append(str(entry))
            return "\n".join(part for part in parts if part)
        if isinstance(content, dict):
            return json.dumps(content)
        return str(content)

    def _prepare_messages_for_llm(
        self, messages: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """
        Ensure messages are safe to send to the LLM.

        Tool messages become provider-appropriate history in send_messages /
        send_messages_stream, so no extra "continue" sentinel is needed here.
        """
        if not messages:
            return []

        return list(messages)

    def _structure_history_message(self, msg: Dict[str, Any]) -> Dict[str, Any]:
        """Convert one history entry to the provider's message shape.

        Native tool calls stay native for every backend. Flattened to text,
        the call would vanish from its (empty) assistant turn and the result
        would read as something the user said.
        """
        role = msg.get("role", "user")
        content = self._normalize_message_content(msg.get("content", ""))
        if role == "assistant":
            entry: Dict[str, Any] = {"role": "assistant", "content": content}
            if msg.get("tool_calls"):
                entry["content"] = content if msg.get("content") else None
                entry["tool_calls"] = msg["tool_calls"]
            if (
                msg.get("reasoning_content")
                and self.llm_client.accepts_reasoning_history
            ):
                entry["reasoning_content"] = msg["reasoning_content"]
            return entry
        if role == "tool":
            entry = {
                "role": "tool",
                "content": content,
                "tool_call_id": msg.get("tool_call_id"),
            }
            if self.config.use_claude:
                entry["name"] = msg.get("name", "tool")
            return entry
        return {"role": role, "content": content}

    @staticmethod
    def _tool_result_as_text(msg: Dict[str, Any], name: str) -> Dict[str, Any]:
        """A tool result with no native call to answer, sent as plain text."""
        return {
            "role": "user",
            "content": f"[Tool result: {msg.get('name', name)}] {msg.get('content', '')}",
        }

    def _pair_tool_history(
        self, structured: List[Dict[str, Any]], names: Dict[int, str]
    ) -> List[Dict[str, Any]]:
        """Send a call and its result natively only when both halves match.

        OpenAI-style servers reject an unanswered call and a result that answers
        no call in the turn directly before it. Matched pairs go native,
        unanswered calls are dropped, and any other result is sent as text.
        """
        out: List[Dict[str, Any]] = []
        i, n = 0, len(structured)
        while i < n:
            msg = structured[i]
            if msg.get("role") == "assistant" and msg.get("tool_calls"):
                j = i + 1
                while j < n and structured[j].get("role") == "tool":
                    j += 1
                block = list(range(i + 1, j))
                result_ids = {structured[k].get("tool_call_id") for k in block}
                calls = [
                    tc
                    for tc in msg["tool_calls"]
                    if tc.get("id") and tc.get("id") in result_ids
                ]
                call_ids = {tc["id"] for tc in calls}
                dropped = len(msg["tool_calls"]) - len(calls)
                if dropped:
                    self.log.warning(
                        "Dropping %d of %d tool call(s) from an assistant turn: "
                        "no result follows them directly.",
                        dropped,
                        len(msg["tool_calls"]),
                    )
                if calls:
                    out.append({**msg, "tool_calls": calls})
                else:
                    bare = {k: v for k, v in msg.items() if k != "tool_calls"}
                    out.append({**bare, "content": msg.get("content") or ""})
                answered = set()
                leftover = []
                for k in block:
                    tid = structured[k].get("tool_call_id")
                    if tid in call_ids and tid not in answered:
                        answered.add(tid)
                        out.append(structured[k])
                    else:
                        leftover.append(k)
                if leftover:
                    self.log.debug(
                        "Sending %d tool result(s) as text: they answer no call "
                        "in the turn before them.",
                        len(leftover),
                    )
                # Text results go after the native block on purpose: a text
                # message inside it would split the pairs the server checks.
                out.extend(
                    self._tool_result_as_text(structured[k], names.get(k, "tool"))
                    for k in leftover
                )
                i = j
                continue
            if msg.get("role") == "tool":
                out.append(self._tool_result_as_text(msg, names.get(i, "tool")))
            else:
                out.append(msg)
            i += 1
        return out

    def _structure_history(
        self, messages: List[Dict[str, Any]], effective_system_prompt: Optional[str]
    ) -> List[Dict[str, Any]]:
        """System prompt, then the history in the provider's shape, paired."""
        structured: List[Dict[str, Any]] = []
        names: Dict[int, str] = {}
        if effective_system_prompt:
            structured.append({"role": "system", "content": effective_system_prompt})
        for msg in messages:
            if msg.get("role", "user") == "system":
                self.log.warning(
                    "Dropping system-role message from conversation history; "
                    "system prompt already prepended."
                )
                continue
            if msg.get("role") == "tool":
                names[len(structured)] = msg.get("name", "tool")
            structured.append(self._structure_history_message(msg))
        return self._pair_tool_history(structured, names)

    # ── per-turn performance recording (dev mode, opt-in) ──────────────────
    #
    # Hooked here, not at the agent's call sites: every backend request funnels
    # through this class, so one pair of hooks covers all four of them.

    #: Set by the agent loop per turn; ``None`` disables all recording.
    turn_recorder: Optional[Any] = None

    #: Step index stamped onto the next recorded call, set by the agent loop.
    turn_step: int = 0

    #: Receives one timing dict per model request; set by the agent loop.
    llm_call_sink: Optional[Callable[[Dict[str, Any]], None]] = None

    #: Called with a request's keyword arguments before it is sent. It may
    #: lower ``max_tokens``, or raise to refuse the request. Set by the agent
    #: loop for a turn with a budget.
    before_llm_call: Optional[Callable[[Dict[str, Any]], None]] = None

    #: Called once per finished request with ``{"usage", "ok", "seconds",
    #: "finish_reason"}``; ``usage`` is None for a request that failed.
    after_llm_call: Optional[Callable[[Dict[str, Any]], None]] = None

    #: True when the caller passed its own client: its errors and requests are
    #: left exactly as it wrote them.
    _host_client: bool = False

    def _gate_llm_call(self, kwargs: Dict[str, Any]) -> None:
        gate = self.before_llm_call
        if gate is not None and not getattr(_SIDE_CALLS, "active", False):
            gate(kwargs)

    @staticmethod
    @contextmanager
    def side_request():
        """Keep this thread's model calls out of the user turn's metrics.

        A background call (memory extraction) can run while a turn is open;
        recorded into it, its stats and timing replace the turn's own call's.
        """
        previous = getattr(_SIDE_CALLS, "active", False)
        _SIDE_CALLS.active = True
        try:
            yield
        finally:
            _SIDE_CALLS.active = previous

    def _turn_recorder(self) -> Optional[Any]:
        return None if getattr(_SIDE_CALLS, "active", False) else self.turn_recorder

    def _report_llm_call(self, started: float, *, streamed: bool, ok: bool) -> None:
        """Hand the sink this request's wall time, ttft, finish reason, and
        the tokens from the response's own usage (never ``/stats``)."""
        seconds = time.perf_counter() - started
        after = self.after_llm_call
        if after is not None and not getattr(_SIDE_CALLS, "active", False):
            after(
                {
                    "usage": self.llm_client.get_last_usage() if ok else None,
                    "ok": ok,
                    "seconds": seconds,
                    "finish_reason": (
                        self.llm_client.get_last_finish_reason() if ok else None
                    ),
                }
            )
        sink = self.llm_call_sink
        if sink is None or getattr(_SIDE_CALLS, "active", False):
            return
        usage = self.llm_client.get_last_usage() if ok else None
        usage = usage if isinstance(usage, dict) else {}
        ttft = self.llm_client.get_last_ttft_seconds() if streamed and ok else None
        finish = self.llm_client.get_last_finish_reason() if ok else None
        sink(
            {
                "seconds": seconds,
                "ttft_seconds": ttft if isinstance(ttft, (int, float)) else None,
                "finish_reason": finish if isinstance(finish, str) else None,
                "completion_tokens": usage.get("completion_tokens"),
                "reasoning_tokens": usage.get("reasoning_tokens"),
            }
        )

    def _recorder_begin(
        self, structured: List[Dict[str, Any]], tools: Optional[List[Dict]]
    ) -> None:
        recorder = self._turn_recorder()
        if recorder is None:
            return
        try:
            # Proxy for what the server renders, and the ORDER matters: chat
            # templates inject the tool schemas alongside the system block at
            # the front, not after the conversation. Appending them last made
            # the shared prefix stop at the first history message, so a turn
            # whose whole 12.2k system+tools header was reusable reported 27%
            # cache hit instead of ~99%.
            head = json.dumps(structured[:1], default=str) if structured else ""
            if tools:
                head += json.dumps(tools, default=str)
            rendered = head + json.dumps(structured[1:], default=str)
            recorder.start_llm_call(self.turn_step, rendered)
        except Exception as e:  # noqa: BLE001 - diagnostics must not fail a turn
            self.log.warning("turn recorder (begin) failed: %s", e)

    def _recorder_mark(self) -> None:
        """Stop the clock on the open call before its stats are fetched."""
        recorder = self._turn_recorder()
        if recorder is None:
            return
        try:
            recorder.mark_llm_call_end()
        except Exception as e:  # noqa: BLE001 - diagnostics must not fail a turn
            self.log.warning("turn recorder (mark) failed: %s", e)

    def _timed_stats(self) -> Dict[str, Any]:
        """``get_stats()``, booked on the open call as ``stats_fetch_s``."""
        started = time.perf_counter()
        try:
            return self.get_stats()
        finally:
            perf_trace.note_wait("stats_fetch_s", time.perf_counter() - started)

    def _recorder_end(self, stats: Optional[Dict[str, Any]] = None) -> None:
        """Close the open call. A no-op once closed, so a ``finally`` can back
        up a normal close without recording the call twice."""
        recorder = self._turn_recorder()
        if recorder is None:
            return
        try:
            recorder.mark_llm_call_end()
            recorder.end_llm_call(stats if stats is not None else self.get_stats())
        except Exception as e:  # noqa: BLE001 - diagnostics must not fail a turn
            self.log.warning("turn recorder (end) failed: %s", e)

    def send_messages(
        self,
        messages: List[Dict[str, Any]],
        system_prompt: Optional[str] = None,
        tools: Optional[List[Dict]] = None,
        cancel: Optional[threading.Event] = None,
        **kwargs,
    ) -> AgentResponse:
        """
        Send a full conversation history and get a response.

        Args:
            messages: List of message dicts with 'role' and 'content' keys
            system_prompt: Optional system prompt to use (overrides config)
            cancel: When given, the reply is streamed and the call is abandoned
                as soon as the event is set, also while it waits for the model
                slot, and ``LLMCallCancelled`` is raised.
            **kwargs: Additional arguments for LLM generation

        Returns:
            AgentResponse with the complete response

        Raises:
            LLMCallCancelled: *cancel* was set before the reply finished.
        """
        if cancel is not None:
            return self._send_messages_cancellable(
                messages, system_prompt, tools, cancel, **kwargs
            )
        try:
            messages = self._prepare_messages_for_llm(messages)

            # Build structured messages for the LLM (no manual ChatML formatting —
            # the provider/server applies the chat template exactly once).
            effective_system_prompt = system_prompt or self.config.system_prompt
            structured = self._structure_history(messages, effective_system_prompt)

            # Debug logging
            self.log.debug(f"Structured messages: {len(structured)} entries")
            self.log.debug(
                f"System prompt used: {effective_system_prompt[:100] if effective_system_prompt else 'None'}..."
            )

            # Set appropriate stop tokens based on model (safety net)
            model_lower = self.effective_model.lower() if self.effective_model else ""
            if self._host_client:
                # Chat-template stop tokens are a local-server matter.
                model_lower = ""
            if "qwen" in model_lower:
                kwargs.setdefault("stop", ["<|im_end|>", "<|im_start|>"])
            elif "llama" in model_lower:
                kwargs.setdefault("stop", ["<|eot_id|>", "<|start_header_id|>"])

            if "temperature" not in kwargs and self.config.temperature is not None:
                kwargs["temperature"] = self.config.temperature
            if "top_p" not in kwargs and self.config.top_p is not None:
                kwargs["top_p"] = self.config.top_p
            if "max_tokens" not in kwargs:
                kwargs["max_tokens"] = self.config.max_tokens

            # ``tools`` only when present — ``tools: null`` in a request body is
            # rejected by the non-Lemonade providers.
            if tools:
                kwargs["tools"] = tools

            self._gate_llm_call(kwargs)
            self._recorder_begin(structured, tools)
            call_started = time.perf_counter()
            call_ok = False
            try:
                response = self.llm_client.chat(
                    messages=structured,
                    model=self.effective_model,
                    stream=False,
                    **kwargs,
                )
                call_ok = True
            finally:
                self._report_llm_call(call_started, streamed=False, ok=call_ok)
                self._recorder_end()

            # Prepare response data
            stats = None
            if self.config.show_stats:
                stats = self.get_stats()

            # Additive (#1891) — no extra call, just an attribute read.
            usage = self.llm_client.get_last_usage()
            finish_reason = self.llm_client.get_last_finish_reason()
            self._warn_if_budget_exhausted(
                response, finish_reason, kwargs["max_tokens"]
            )

            return AgentResponse(
                text=response,
                stats=stats,
                usage=usage,
                is_complete=True,
                finish_reason=finish_reason,
                reasoning=self.llm_client.get_last_reasoning(),
            )

        except ConnectionError as e:
            if self._host_client:
                raise
            # Re-raise connection errors with additional context
            self.log.error(f"LLM connection error in send_messages: {e}")
            raise ConnectionError(f"Failed to connect to LLM server: {e}") from e
        except RequestRefused:
            raise
        except Exception as e:
            if stopped_by_user(e):
                self.log.info(f"send_messages stopped by the user: {e}")
            else:
                self.log.error(f"Error in send_messages: {e}")
            raise

    def _send_messages_cancellable(
        self,
        messages: List[Dict[str, Any]],
        system_prompt: Optional[str],
        tools: Optional[List[Dict]],
        cancel: threading.Event,
        **kwargs,
    ) -> AgentResponse:
        """``send_messages`` over a stream, checking *cancel* between chunks."""
        if cancel.is_set():
            raise LLMCallCancelled("model call cancelled before it started")
        parts: List[str] = []
        final: Optional[AgentResponse] = None
        stream = self.send_messages_stream(
            messages, system_prompt=system_prompt, tools=tools, **kwargs
        )
        try:
            # A call cancelled while queued for the model must never be sent:
            # on the NPU, hanging up on it once it streams restarts the engine.
            with lease_cancel_scope(cancel):
                for chunk in stream:
                    if cancel.is_set():
                        raise LLMCallCancelled("model call cancelled mid-reply")
                    if chunk.is_complete:
                        final = chunk
                    else:
                        parts.append(chunk.text)
        except LeaseWaitCancelled as e:
            raise LLMCallCancelled(str(e)) from e
        finally:
            # Ends the HTTP stream: cut off on a GPU, read to its end on the NPU.
            stream.close()
        if final is None:
            raise RuntimeError("model stream ended without a final chunk")
        return AgentResponse(
            text="".join(parts) + final.text,
            stats=final.stats,
            usage=self.llm_client.get_last_usage(),
            is_complete=True,
            finish_reason=final.finish_reason,
            reasoning=final.reasoning,
        )

    def send_messages_stream(
        self,
        messages: List[Dict[str, Any]],
        system_prompt: Optional[str] = None,
        tools: Optional[List[Dict]] = None,
        **kwargs,
    ):
        """
        Send a full conversation history and get a streaming response.

        Unlike ``send_stream``, chunks carry the provider's raw stream: the
        agent loop shows reasoning live from its ``<think>`` block, so callers
        that display ``text`` must drop it (``gaia.llm.reasoning``).

        Args:
            messages: List of message dicts with 'role' and 'content' keys
            system_prompt: Optional system prompt to use (overrides config)
            **kwargs: Additional arguments for LLM generation

        Yields:
            AgentResponse chunks as they arrive
        """
        call_started: Optional[float] = None
        call_reported = False
        try:
            messages = self._prepare_messages_for_llm(messages)

            # Build structured messages for the LLM (no manual ChatML formatting —
            # the provider/server applies the chat template exactly once).
            effective_system_prompt = system_prompt or self.config.system_prompt
            structured = self._structure_history(messages, effective_system_prompt)

            # Debug logging
            self.log.debug(f"Structured messages: {len(structured)} entries")
            self.log.debug(
                f"System prompt used: {effective_system_prompt[:100] if effective_system_prompt else 'None'}..."
            )

            # Set appropriate stop tokens based on model (safety net)
            model_lower = self.effective_model.lower() if self.effective_model else ""
            if self._host_client:
                # Chat-template stop tokens are a local-server matter.
                model_lower = ""
            if "qwen" in model_lower:
                kwargs.setdefault("stop", ["<|im_end|>", "<|im_start|>"])
            elif "llama" in model_lower:
                kwargs.setdefault("stop", ["<|eot_id|>", "<|start_header_id|>"])

            if "temperature" not in kwargs and self.config.temperature is not None:
                kwargs["temperature"] = self.config.temperature
            if "top_p" not in kwargs and self.config.top_p is not None:
                kwargs["top_p"] = self.config.top_p
            if "max_tokens" not in kwargs:
                kwargs["max_tokens"] = self.config.max_tokens

            # ``tools`` is forwarded only when present: the non-Lemonade
            # providers take it through **kwargs straight to their own API,
            # which rejects an OpenAI-shaped tools array.
            if tools:
                kwargs["tools"] = tools

            self._gate_llm_call(kwargs)
            self._recorder_begin(structured, tools)
            call_started = time.perf_counter()
            for chunk in self.llm_client.chat(
                messages=structured, model=self.effective_model, stream=True, **kwargs
            ):
                # A tool-calling turn ends with the sentinel envelope rather than
                # more prose. It is a control frame — surfacing it as answer text
                # would print raw JSON at the user — so it terminates the stream
                # as the complete response, which is the shape the agent loop's
                # native tool_calls branch already parses.
                if _is_tool_call_envelope(chunk, tools):
                    self._recorder_mark()
                    call_reported = True
                    self._report_llm_call(call_started, streamed=True, ok=True)
                    tool_call_stats = self._timed_stats()
                    self._recorder_end(tool_call_stats)
                    yield AgentResponse(
                        text=chunk,
                        stats=tool_call_stats,
                        is_complete=True,
                        reasoning=self.llm_client.get_last_reasoning(),
                    )
                    return
                yield AgentResponse(text=chunk, is_complete=False)

            # Send final response with stats
            # Always get stats for token tracking (show_stats controls display, not collection)
            self._recorder_mark()
            call_reported = True
            self._report_llm_call(call_started, streamed=True, ok=True)
            stats = self._timed_stats()
            self._recorder_end(stats)

            yield AgentResponse(
                text="",
                stats=stats,
                is_complete=True,
                finish_reason=self.llm_client.get_last_finish_reason(),
                reasoning=self.llm_client.get_last_reasoning(),
            )

        except LeaseWaitCancelled:
            raise  # the caller stopped waiting: not an error
        except ConnectionError as e:
            if self._host_client:
                raise
            # Re-raise connection errors with additional context
            self.log.error(f"LLM connection error in send_messages_stream: {e}")
            raise ConnectionError(
                f"Failed to connect to LLM server (streaming): {e}"
            ) from e
        except RequestRefused:
            raise
        except Exception as e:
            if stopped_by_user(e):
                self.log.info(f"send_messages_stream stopped by the user: {e}")
            else:
                self.log.error(f"Error in send_messages_stream: {e}")
            raise
        finally:
            # Cancelling closes this generator at the yield; without this the
            # call stays open and its seconds read as agent overhead. Empty
            # stats, never a fetch — a cancel must start no HTTP request.
            if call_started is not None and not call_reported:
                self._report_llm_call(call_started, streamed=True, ok=False)
            self._recorder_end(stats={})

    def send(
        self, message: str, *, no_history: bool = False, **kwargs
    ) -> AgentResponse:
        """
        Send a message and get a complete response with conversation history.

        Failed turns restore the conversation history to its pre-call state.

        Args:
            message: The message to send
            no_history: When True, bypass stored chat history and send only this prompt
            **kwargs: Additional arguments for LLM generation

        Returns:
            AgentResponse with the complete response and updated history
        """
        original_history = list(self.chat_history)
        completed = False
        try:
            if not message.strip():
                raise ValueError("Message cannot be empty")

            # Enhance message with RAG context if enabled
            enhanced_message, _rag_metadata = self._enhance_with_rag(
                message.strip(), no_history=no_history
            )

            if no_history:
                # Build a prompt using only the current enhanced message
                full_prompt = Prompts.format_chat_history(
                    model=self.config.model,
                    chat_history=[f"user: {enhanced_message}"],
                    assistant_name=self.config.assistant_name,
                    system_prompt=self.config.system_prompt,
                )
            else:
                # Add user message to history (use original message for history)
                self.chat_history.append(f"user: {message.strip()}")

                # Prepare prompt with conversation context (use enhanced message for LLM)
                # Temporarily replace the last message with enhanced version for formatting
                if self.rag_enabled and enhanced_message != message.strip():
                    # Save original and replace with enhanced version
                    original_last = self.chat_history.pop()
                    self.chat_history.append(f"user: {enhanced_message}")
                    full_prompt = self._format_history_for_context()
                    # Restore original for history
                    self.chat_history.pop()
                    self.chat_history.append(original_last)
                else:
                    full_prompt = self._format_history_for_context()

            # Generate response
            generate_kwargs = dict(kwargs)
            if "max_tokens" not in generate_kwargs:
                generate_kwargs["max_tokens"] = self.config.max_tokens
            if (
                "temperature" not in generate_kwargs
                and self.config.temperature is not None
            ):
                generate_kwargs["temperature"] = self.config.temperature
            if "top_p" not in generate_kwargs and self.config.top_p is not None:
                generate_kwargs["top_p"] = self.config.top_p

            # Note: Retry logic is now handled at the LLM client level
            response = self._generate_conversation(
                full_prompt,
                enhanced_message,
                no_history=no_history,
                **generate_kwargs,
            )

            # Add assistant message to history when tracking conversation
            if not no_history:
                self.chat_history.append(f"{self.config.assistant_name}: {response}")

            # Prepare response data
            stats = None
            if self.config.show_stats:
                stats = self.get_stats()

            history = (
                list(self.chat_history)
                if kwargs.get("include_history", False)
                else None
            )

            finish_reason = self.llm_client.get_last_finish_reason()
            self._warn_if_budget_exhausted(
                response, finish_reason, generate_kwargs["max_tokens"]
            )

            result = AgentResponse(
                text=response,
                history=history,
                stats=stats,
                is_complete=True,
                finish_reason=finish_reason,
                reasoning=self.llm_client.get_last_reasoning(),
            )
            completed = True
            return result

        except Exception as e:
            self.log.error(f"Error in send: {e}")
            raise
        finally:
            if not completed:
                self.chat_history.clear()
                self.chat_history.extend(original_history)

    def send_stream(self, message: str, **kwargs):
        """
        Send a message and get a streaming response with conversation history.

        Failure or cancellation before the final chunk restores prior history.
        Closing after the final chunk preserves the completed turn.

        Only the answer reaches ``text`` and the history: the model's reasoning
        is on the final chunk's ``reasoning``. While the model reasons, chunks
        arrive with empty ``text``.

        Args:
            message: The message to send
            **kwargs: Additional arguments for LLM generation

        Yields:
            AgentResponse chunks as they arrive

        Raises:
            ReasoningOnlyReplyError: The model reasoned and wrote no answer,
                typically because ``max_tokens`` ran out first.
        """
        original_history = list(self.chat_history)
        completed = False
        try:
            if not message.strip():
                raise ValueError("Message cannot be empty")

            # Enhance message with RAG context if enabled
            enhanced_message, _rag_metadata = self._enhance_with_rag(message.strip())

            # Add user message to history (use original message for history)
            self.chat_history.append(f"user: {message.strip()}")

            # Prepare prompt with conversation context (use enhanced message for LLM)
            # Temporarily replace the last message with enhanced version for formatting
            if self.rag_enabled and enhanced_message != message.strip():
                # Save original and replace with enhanced version
                original_last = self.chat_history.pop()
                self.chat_history.append(f"user: {enhanced_message}")
                full_prompt = self._format_history_for_context()
                # Restore original for history
                self.chat_history.pop()
                self.chat_history.append(original_last)
            else:
                full_prompt = self._format_history_for_context()

            # Generate streaming response
            generate_kwargs = dict(kwargs)
            if "max_tokens" not in generate_kwargs:
                generate_kwargs["max_tokens"] = self.config.max_tokens
            if (
                "temperature" not in generate_kwargs
                and self.config.temperature is not None
            ):
                generate_kwargs["temperature"] = self.config.temperature
            if "top_p" not in generate_kwargs and self.config.top_p is not None:
                generate_kwargs["top_p"] = self.config.top_p

            answer = ReasoningStreamFilter()
            full_response = ""
            for chunk in self._generate_conversation(
                full_prompt, enhanced_message, stream=True, **generate_kwargs
            ):
                shown = answer.feed(chunk)
                full_response += shown
                # Yielded even when empty, so a long think still reads as progress.
                yield AgentResponse(text=shown, is_complete=False)
            shown = answer.flush()
            if shown:
                full_response += shown
                yield AgentResponse(text=shown, is_complete=False)

            finish_reason = self.llm_client.get_last_finish_reason()
            if answer.saw_reasoning and not full_response.strip():
                raise ReasoningOnlyReplyError(
                    generate_kwargs["max_tokens"],
                    (
                        "Raise max_tokens in AgentConfig or pass max_tokens=... "
                        "to send_stream()."
                        if finish_reason in (None, "length")
                        else "Send the message again."
                    ),
                    finish_reason,
                )
            self._warn_if_budget_exhausted(
                full_response, finish_reason, generate_kwargs["max_tokens"]
            )

            # Add complete assistant message to history
            self.chat_history.append(f"{self.config.assistant_name}: {full_response}")

            # Send final response with stats and history if requested
            stats = None
            if self.config.show_stats:
                stats = self.get_stats()

            history = (
                list(self.chat_history)
                if kwargs.get("include_history", False)
                else None
            )

            result = AgentResponse(
                text="",
                history=history,
                stats=stats,
                is_complete=True,
                finish_reason=finish_reason,
                reasoning=self.llm_client.get_last_reasoning(),
            )
            completed = True
            yield result

        except Exception as e:
            self.log.error(f"Error in send_stream: {e}")
            raise
        finally:
            if not completed:
                self.chat_history.clear()
                self.chat_history.extend(original_history)

    def get_history(self) -> List[str]:
        """
        Get the current conversation history.

        Returns:
            List of conversation entries in "role: message" format
        """
        return list(self.chat_history)

    def clear_history(self) -> None:
        """Clear the conversation history."""
        self.chat_history.clear()
        self.log.debug("Chat history cleared")

    def get_formatted_history(self) -> List[Dict[str, str]]:
        """
        Get conversation history in structured format.

        Returns:
            List of dictionaries with 'role' and 'message' keys
        """
        formatted = []
        assistant_prefix = f"{self.config.assistant_name}: "

        for entry in self.chat_history:
            if entry.startswith("user: "):
                role, message = "user", entry[6:]
                formatted.append({"role": role, "message": message})
            elif entry.startswith(assistant_prefix):
                role, message = (
                    self.config.assistant_name,
                    entry[len(assistant_prefix) :],
                )
                formatted.append({"role": role, "message": message})
            elif ": " in entry:
                # Fallback for any other format
                role, message = entry.split(": ", 1)
                formatted.append({"role": role, "message": message})
            else:
                formatted.append({"role": "unknown", "message": entry})
        return formatted

    def get_stats(self) -> Dict[str, Any]:
        """
        Get performance statistics.

        Returns:
            Dictionary of performance stats
        """
        try:
            try:
                return self.llm_client.get_performance_stats() or {}
            except NotSupportedError:
                # A client that reports usage only: the same counts, per call.
                return _usage_as_stats(self.llm_client.get_last_usage())
        except Exception as e:
            self.log.warning(f"Failed to get stats: {e}")
            return {}

    def get_system_prompt(self) -> Optional[str]:
        """
        Get the current system prompt.

        Returns:
            Current system prompt or None if not set
        """
        return self.config.system_prompt

    def set_system_prompt(self, system_prompt: Optional[str]) -> None:
        """
        Set the system prompt for future conversations.

        Args:
            system_prompt: New system prompt to use, or None to clear it
        """
        self.config.system_prompt = system_prompt
        self.log.debug(
            f"System prompt updated: {system_prompt[:100] if system_prompt else 'None'}..."
        )

    def display_stats(self, stats: Optional[Dict[str, Any]] = None) -> None:
        """
        Display performance statistics in a formatted way.

        Args:
            stats: Optional stats dictionary. If None, gets current stats.
        """
        if stats is None:
            stats = self.get_stats()

        if stats:
            print("\n" + "=" * 30)
            print("Performance Statistics:")
            print("=" * 30)
            for key, value in stats.items():
                if isinstance(value, float):
                    if "time" in key.lower():
                        print(f"  {key}: {value:.3f}s")
                    elif "tokens_per_second" in key.lower():
                        print(f"  {key}: {value:.2f} tokens/s")
                    else:
                        print(f"  {key}: {value:.4f}")
                elif isinstance(value, int):
                    if "tokens" in key.lower():
                        print(f"  {key}: {value:,} tokens")
                    else:
                        print(f"  {key}: {value}")
                else:
                    print(f"  {key}: {value}")
            print("=" * 30)
        else:
            print("No statistics available.")

    async def start_interactive_session(self) -> None:
        """
        Start an interactive chat session with conversation history.

        This provides a full CLI-style interactive experience with commands
        for managing conversation history and viewing statistics.
        """
        print("=" * 50)
        print("Interactive Chat Session Started")
        print(f"Using model: {self.config.model}")
        print("Type 'quit', 'exit', or 'bye' to end the conversation")
        print("Commands:")
        print("  /clear    - clear conversation history")
        print("  /history  - show conversation history")
        print("  /stats    - show performance statistics")
        print("  /help     - show this help message")
        print("=" * 50)

        while True:
            try:
                user_input = input("\nYou: ").strip()

                if user_input.lower() in ["quit", "exit", "bye"]:
                    print("\nGoodbye!")
                    break
                elif user_input.lower() == "/clear":
                    self.clear_history()
                    print("Conversation history cleared.")
                    continue
                elif user_input.lower() == "/history":
                    history = self.get_formatted_history()
                    if not history:
                        print("No conversation history.")
                    else:
                        print("\n" + "=" * 30)
                        print("Conversation History:")
                        print("=" * 30)
                        for entry in history:
                            print(f"{entry['role'].title()}: {entry['message']}")
                        print("=" * 30)
                    continue
                elif user_input.lower() == "/stats":
                    self.display_stats()
                    continue
                elif user_input.lower() == "/help":
                    print("\n" + "=" * 40)
                    print("Available Commands:")
                    print("=" * 40)
                    print("  /clear    - clear conversation history")
                    print("  /history  - show conversation history")
                    print("  /stats    - show performance statistics")
                    print("  /help     - show this help message")
                    print("\nTo exit: type 'quit', 'exit', or 'bye'")
                    print("=" * 40)
                    continue
                elif not user_input:
                    print("Please enter a message.")
                    continue

                print(f"\n{self.config.assistant_name.title()}: ", end="", flush=True)

                # Generate and stream response
                for chunk in self.send_stream(user_input):
                    if not chunk.is_complete:
                        print(chunk.text, end="", flush=True)
                    else:
                        # Show stats if configured and available
                        if self.config.show_stats and chunk.stats:
                            self.display_stats(chunk.stats)
                print()  # Add newline after response

            except KeyboardInterrupt:
                print("\n\nChat interrupted. Goodbye!")
                break
            except Exception as e:
                print(f"\nError: {e}")
                raise

    def update_config(self, **kwargs) -> None:
        """
        Update configuration dynamically.

        Args:
            **kwargs: Configuration parameters to update
        """
        # Update our config
        for key, value in kwargs.items():
            if hasattr(self.config, key):
                setattr(self.config, key, value)

        # Handle special cases
        if "max_history_length" in kwargs:
            # Create new deque with updated maxlen
            old_history = list(self.chat_history)
            new_maxlen = kwargs["max_history_length"] * 2
            self.chat_history = deque(old_history, maxlen=new_maxlen)

        if "assistant_name" in kwargs:
            # Assistant name change affects history display but not underlying storage
            # since we dynamically parse the history based on current assistant_name
            pass

    @property
    def history_length(self) -> int:
        """Get the current number of conversation entries."""
        return len(self.chat_history)

    @property
    def conversation_pairs(self) -> int:
        """Get the number of conversation pairs (user + assistant)."""
        return len(self.chat_history) // 2

    def enable_rag(self, documents: Optional[List[str]] = None, **rag_kwargs) -> bool:
        """
        Enable RAG (Retrieval-Augmented Generation) for document-based chat.

        Args:
            documents: List of PDF file paths to index
            **rag_kwargs: Additional RAG configuration options

        Returns:
            True when RAG is enabled and every requested document was indexed;
            False when one or more documents could not be indexed.
        """
        try:
            from gaia.rag.sdk import RAGSDK, RAGConfig
        except ImportError:
            raise ImportError(
                'RAG dependencies not installed. Install with: uv pip install -e ".[rag]"'
            )

        # Create RAG config matching chat config
        rag_kwargs.setdefault("base_url", self.config.base_url)
        rag_config = RAGConfig(
            model=self.config.model,
            show_stats=self.config.show_stats,
            use_local_llm=self.config.use_local_llm,
            **rag_kwargs,
        )

        self.rag = RAGSDK(rag_config)
        self.rag_enabled = True

        # Index documents if provided
        document_count = len(documents) if documents else 0
        indexed_count = 0
        if documents:
            for doc_path in documents:
                self.log.info(f"Indexing document: {doc_path}")
                result = self._index_named_document(doc_path)

                if isinstance(result, dict) and result.get("success") is True:
                    indexed_count += 1
                    self.log.info(f"Successfully indexed: {doc_path}")
                else:
                    reason = (
                        result.get("error") if isinstance(result, dict) else None
                    ) or f"unexpected index result {result!r}"
                    self.log.warning(f"Failed to index document {doc_path}: {reason}")

        if indexed_count == document_count:
            self.log.info(f"RAG enabled with {document_count} documents")
        else:
            self.log.warning(
                f"RAG enabled but indexed {indexed_count} of "
                f"{document_count} documents"
            )
        return indexed_count == document_count

    def disable_rag(self):
        """Disable RAG functionality."""
        self.rag = None
        self.rag_enabled = False
        self.log.info("RAG disabled")

    def add_document(self, document_path: str) -> bool:
        """
        Add a document to the RAG index.

        Args:
            document_path: Path to PDF file to index

        Returns:
            True if indexing succeeded
        """
        if not self.rag_enabled or not self.rag:
            raise ValueError("RAG not enabled. Call enable_rag() first.")

        return bool(self._index_named_document(document_path).get("success"))

    def _index_named_document(self, document_path: str) -> dict:
        """Index a file the caller named, granting read access to that file only."""
        # The RAG validator defaults to the working directory; naming the file is the grant.
        if os.path.isfile(document_path):
            self.rag.path_validator.add_allowed_path(document_path)
        return self.rag.index_document(document_path)

    def _estimate_tokens(self, text: str) -> int:
        """
        Estimate the number of tokens in text.
        Uses :func:`gaia.rag.text_units.estimate_tokens`.

        Args:
            text: The text to estimate tokens for

        Returns:
            Estimated token count
        """
        # Local: gaia.rag imports this module.
        from gaia.rag.text_units import estimate_tokens

        return estimate_tokens(text)

    def _truncate_rag_context(self, context: str, max_tokens: int) -> str:
        """
        Truncate RAG context to fit within token budget.

        Args:
            context: The RAG context to truncate
            max_tokens: Maximum tokens allowed

        Returns:
            Truncated context with ellipsis if needed
        """
        estimated_tokens = self._estimate_tokens(context)

        if estimated_tokens <= max_tokens:
            return context

        # Chars per token as estimated: 4 for plain text, fewer for CJK.
        chars_per_token = 4
        if estimated_tokens:
            chars_per_token = min(4, len(context) / estimated_tokens)
        target_chars = int(max_tokens * chars_per_token)

        # Truncate and add ellipsis
        truncated = context[: target_chars - 20]  # Leave room for ellipsis
        truncated += "\n... [context truncated for length]"

        self.log.warning(
            f"RAG context truncated from ~{estimated_tokens} to ~{max_tokens} tokens"
        )
        return truncated

    def _context_window(self) -> tuple:
        """(tokens, source) of the window the answering model runs in.

        *source* is ``"claude"``, ``"cloud"``, ``"pin"`` or ``"local"``.
        """
        if self.config.use_claude:
            # Imported here: the module loads the Anthropic SDK.
            from gaia.llm.providers.claude import CLAUDE_CTX_SIZE

            return CLAUDE_CTX_SIZE, "claude"
        model = self.config.model
        backend = getattr(self.llm_client, "_backend", None)
        lemonade = isinstance(backend, LemonadeClient)
        cloud = (
            backend.cloud_model_provider(model)
            if lemonade
            else cloud_model_provider(model)
        )
        if cloud:
            read = self._catalog_read_for
            if lemonade and model not in read and cloud_model_info(model) is None:
                # Read once: an id the catalog never lists would re-read it every turn.
                backend.refresh_cloud_models()
                read.add(model)
            # The same window the agent's own history budget is admitted with.
            return cloud_context_window(model), "cloud"
        if lemonade:
            pin = backend.ctx_size_override
            if isinstance(pin, int) and not isinstance(pin, bool) and pin > 0:
                return pin, "pin"
        base_url = backend.current_base_url() if lemonade else self.config.base_url
        return resolve_ctx_size(model=model, base_url=base_url), "local"

    def _enhance_with_rag(self, message: str, *, no_history: bool = False) -> tuple:
        """
        Enhance user message with relevant document context using RAG.

        Args:
            message: Original user message
            no_history: The turn is sent without stored history, so it takes
                no room from the document budget

        Returns:
            Tuple of (enhanced_message, metadata_dict)

        Raises:
            RAGContextError: Retrieval failed, or the model's window leaves no
                room for document context. The question is never sent
                without the documents it asked about.
        """
        if not self.rag_enabled or not self.rag:
            return message, None

        try:
            rag_response = self.rag.query(message, include_metadata=True)
        except Exception as e:
            raise RAGContextError(
                f"Document retrieval failed, so the question was not sent: {e}. "
                "Fix that cause (if the index is damaged, re-index with "
                "add_document()), or call disable_rag() to chat without the "
                f"documents. See {_TROUBLESHOOTING_URL}"
            ) from e

        if not rag_response.chunks:
            self.log.debug("No relevant document context found")
            return message, {"rag_used": True, "chunks_retrieved": 0}

        # Build context with source information
        context_parts = []
        if rag_response.chunk_metadata:
            for i, (chunk, metadata) in enumerate(
                zip(rag_response.chunks, rag_response.chunk_metadata)
            ):
                context_parts.append(
                    f"Context {i+1} (from {metadata['source_file']}, relevance: {metadata['relevance_score']:.2f}):\n{chunk}"
                )
        else:
            context_parts = [
                f"Context {i+1}:\n{chunk}"
                for i, chunk in enumerate(rag_response.chunks)
            ]

        context = "\n\n".join(context_parts)

        # Check token limits
        context_window, window_source = self._context_window()
        system_tokens = self._estimate_tokens(self.config.system_prompt or "")
        message_tokens = self._estimate_tokens(message)
        template_tokens = 150  # Template text overhead
        # A cloud reply is written into the provider's own, larger window.
        response_tokens = 0 if window_source == "cloud" else self.config.max_tokens
        history_tokens = (
            0 if no_history else self._estimate_tokens(str(self.chat_history))
        )
        available_for_rag = (
            context_window
            - system_tokens
            - message_tokens
            - template_tokens
            - response_tokens
            - history_tokens
        )

        if available_for_rag < _MIN_RAG_CONTEXT_TOKENS:
            raise RAGContextError(
                f"No room for document context: {self.effective_model} is loaded "
                f"with a {context_window}-token window, and the system prompt "
                f"(~{system_tokens}), history (~{history_tokens}), question "
                f"(~{message_tokens}) and reply reserve ({response_tokens}) leave "
                f"{available_for_rag} tokens, under the {_MIN_RAG_CONTEXT_TOKENS} "
                "needed. Shorten the system prompt, call clear_history() or lower "
                f"max_tokens{_LARGER_WINDOW_HINT.get(window_source, '')}. "
                f"See {_TROUBLESHOOTING_URL}"
            )

        # Truncate context if needed
        context = self._truncate_rag_context(context, available_for_rag)

        # Build enhanced message
        enhanced_message = f"""Based on the provided documents, please answer the following question. Use the context below to inform your response.

Context from documents:
{context}

User question: {message}

Note: When citing information, please mention which context number it came from."""

        # Prepare metadata for return
        metadata = {
            "rag_used": True,
            "chunks_retrieved": len(rag_response.chunks),
            "estimated_context_tokens": self._estimate_tokens(context),
            "available_tokens": available_for_rag,
            "context_window": context_window,
            "context_truncated": len(context)
            < sum(len(c) for c in rag_response.chunks),
        }

        # Add query metadata if available
        if rag_response.query_metadata:
            metadata["query_metadata"] = rag_response.query_metadata

        self.log.debug(
            f"Enhanced message with {len(rag_response.chunks)} chunks from "
            f"{len(set(rag_response.source_files)) if rag_response.source_files else 0} documents, "
            f"~{metadata['estimated_context_tokens']} context tokens"
        )
        return enhanced_message, metadata


class SimpleChat:
    """
    Ultra-simple interface for quick chat integration.

    Example usage:
        ```python
        from gaia.chat.sdk import SimpleChat

        chat = SimpleChat()

        # Simple question-answer (synchronous — ask() is a regular def)
        response = chat.ask("What's the weather like?")
        print(response)

        # Chat with memory
        response1 = chat.ask("My name is John")
        response2 = chat.ask("What's my name?")  # Remembers previous context
        ```
    """

    def __init__(
        self,
        system_prompt: Optional[str] = None,
        model: Optional[str] = None,
        assistant_name: Optional[str] = None,
    ):
        """
        Initialize SimpleChat with minimal configuration.

        Args:
            system_prompt: Optional system prompt for the AI
            model: Model to use (defaults to the PC's default chat model)
            assistant_name: Name to use for the assistant (defaults to "gaia")
        """
        config = AgentConfig(
            model=model or resolve_local_chat_model(),
            system_prompt=system_prompt,
            assistant_name=assistant_name or "gaia",
            show_stats=False,
            logging_level="WARNING",  # Minimal logging
        )
        self._sdk = AgentSDK(config)

    def ask(self, question: str) -> str:
        """
        Ask a question and get a text response with conversation memory.

        Args:
            question: The question to ask

        Returns:
            The AI's response as a string
        """
        response = self._sdk.send(question)
        return response.text

    def ask_stream(self, question: str):
        """
        Ask a question and get a streaming response with conversation memory.

        Args:
            question: The question to ask

        Yields:
            Response chunks as they arrive
        """
        for chunk in self._sdk.send_stream(question):
            if not chunk.is_complete:
                yield chunk.text

    def clear_memory(self) -> None:
        """Clear the conversation memory."""
        self._sdk.clear_history()

    def get_conversation(self) -> List[Dict[str, str]]:
        """Get the conversation history in a readable format."""
        return self._sdk.get_formatted_history()


_SESSION_OVERRIDE_KEYS = frozenset(
    {
        "model",
        "max_tokens",
        "system_prompt",
        "max_history_length",
        "show_stats",
        "logging_level",
        "use_claude",
        "assistant_name",
    }
)


class AgentSession:
    """
    Session-based chat interface for managing multiple separate conversations.

    Example usage:
        ```python
        from gaia.chat.sdk import AgentSession

        # Create session manager
        sessions = AgentSession()

        # Each session returns an AgentSDK (not a SimpleChat)
        work_chat = sessions.create_session(
            "work", system_prompt="You are a professional assistant"
        )
        personal_chat = sessions.create_session(
            "personal", system_prompt="You are a friendly companion"
        )

        # Chat in different contexts — AgentSDK.send() is synchronous
        work_response = work_chat.send("Draft an email to my team").text
        personal_response = personal_chat.send("What's a good recipe for dinner?").text
        ```
    """

    def __init__(self, default_config: Optional[AgentConfig] = None):
        """Initialize the session manager."""
        self.default_config = default_config or AgentConfig()
        self.sessions: Dict[str, AgentSDK] = {}
        self.log = get_logger(__name__)

    def create_session(
        self, session_id: str, config: Optional[AgentConfig] = None, **config_kwargs
    ) -> AgentSDK:
        """
        Create a new chat session.

        Args:
            session_id: Unique identifier for the session
            config: Optional configuration (uses default if not provided)
            **config_kwargs: Configuration parameters to override

        Returns:
            AgentSDK instance for the session
        """
        unknown = sorted(set(config_kwargs) - _SESSION_OVERRIDE_KEYS)
        if unknown:
            raise TypeError(
                f"create_session() got unexpected keyword argument(s): "
                f"{', '.join(unknown)}. Allowed: "
                f"{', '.join(sorted(_SESSION_OVERRIDE_KEYS))}."
            )
        if config is not None and config_kwargs:
            raise TypeError(
                "create_session() takes either config or keyword overrides, "
                f"not both (got config and {', '.join(sorted(config_kwargs))})."
            )
        if config is None:
            # Create config from defaults with overrides
            config = AgentConfig(
                model=config_kwargs.get("model", self.default_config.model),
                max_tokens=config_kwargs.get(
                    "max_tokens", self.default_config.max_tokens
                ),
                system_prompt=config_kwargs.get(
                    "system_prompt", self.default_config.system_prompt
                ),
                max_history_length=config_kwargs.get(
                    "max_history_length", self.default_config.max_history_length
                ),
                show_stats=config_kwargs.get(
                    "show_stats", self.default_config.show_stats
                ),
                logging_level=config_kwargs.get(
                    "logging_level", self.default_config.logging_level
                ),
                use_claude=config_kwargs.get(
                    "use_claude", self.default_config.use_claude
                ),
                assistant_name=config_kwargs.get(
                    "assistant_name", self.default_config.assistant_name
                ),
            )

        session = AgentSDK(config)
        self.sessions[session_id] = session
        self.log.debug(f"Created chat session: {session_id}")
        return session

    def get_session(self, session_id: str) -> Optional[AgentSDK]:
        """Get an existing session by ID."""
        return self.sessions.get(session_id)

    def delete_session(self, session_id: str) -> bool:
        """Delete a session."""
        if session_id in self.sessions:
            del self.sessions[session_id]
            self.log.debug(f"Deleted chat session: {session_id}")
            return True
        return False

    def list_sessions(self) -> List[str]:
        """List all active session IDs."""
        return list(self.sessions.keys())

    def clear_all_sessions(self) -> None:
        """Clear all sessions."""
        self.sessions.clear()
        self.log.debug("Cleared all chat sessions")


# Convenience functions for one-off usage
def quick_chat(
    message: str,
    system_prompt: Optional[str] = None,
    model: Optional[str] = None,
    assistant_name: Optional[str] = None,
) -> str:
    """
    Quick one-off text chat without conversation memory.

    Args:
        message: Message to send
        system_prompt: Optional system prompt
        model: Optional model to use
        assistant_name: Name to use for the assistant

    Returns:
        AI response
    """
    config = AgentConfig(
        model=model or resolve_local_chat_model(),
        system_prompt=system_prompt,
        assistant_name=assistant_name or "gaia",
        show_stats=False,
        logging_level="WARNING",
        max_history_length=2,  # Small history for quick chat
    )
    sdk = AgentSDK(config)
    response = sdk.send(message)
    return response.text


def quick_chat_with_memory(
    messages: List[str],
    system_prompt: Optional[str] = None,
    model: Optional[str] = None,
    assistant_name: Optional[str] = None,
) -> List[str]:
    """
    Quick multi-turn chat with conversation memory.

    Args:
        messages: List of messages to send sequentially
        system_prompt: Optional system prompt
        model: Optional model to use
        assistant_name: Name to use for the assistant

    Returns:
        List of AI responses
    """
    config = AgentConfig(
        model=model or resolve_local_chat_model(),
        system_prompt=system_prompt,
        assistant_name=assistant_name or "gaia",
        show_stats=False,
        logging_level="WARNING",
    )
    sdk = AgentSDK(config)

    responses = []
    for message in messages:
        response = sdk.send(message)
        responses.append(response.text)

    return responses
