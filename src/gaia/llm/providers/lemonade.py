# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Lemonade provider - supports ALL methods."""

import json
import logging
import math
import re
import time
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Dict,
    Iterable,
    Iterator,
    List,
    Optional,
    Tuple,
    Union,
)

from gaia.llm.local_only import CloudDisabledError
from gaia.utils import perf_trace

from ..base_client import LLMClient
from ..inference_location import provider_phrase
from ..lemonade_client import (
    CONTEXT_OVERFLOW_PHRASES,
    CONVERSATION_SLOT,
    DEFAULT_MODEL_NAME,
    FULL_TOOLS_SLOT,
    KV_CACHE_SHARED_PHRASES,
    OUTPUT_CORRUPTED_MESSAGE,
    CloudContentFilteredError,
    CloudContextOverflowError,
    CloudModelUnavailableError,
    CloudProviderDisconnectedError,
    CloudProviderUnreachableError,
    GaiaLemonadeStartError,
    LemonadeAuthError,
    LemonadeClient,
    LemonadeClientError,
    LemonadeServerDownError,
    ModelOutputCorruptedError,
    active_profile_ctx_size,
    cloud_model_provider,
    is_tool_calling_model,
    lemonade_log_hint,
    local_sampling_defaults,
    requested_thinking,
    resolve_ctx_size,
    resolve_local_chat_model,
    runs_on_npu,
)
from ..lemonade_launcher import describe_client_hint
from ..retry import StreamStalledError
from ..surface_hints import (
    APP_WEDGED_SERVER_HINT,
    TUI_MODEL_SWITCH_HINT,
    TUI_PROVIDER_AUTH_HINT,
    TUI_PROVIDER_SETTINGS,
    TUI_SETUP_HINT,
)

if TYPE_CHECKING:
    from gaia.audio.lemonade_asr import Transcript

logger = logging.getLogger(__name__)

# Sentinel key used to encode native tool_calls inside a JSON string so that
# the response type stays `str` everywhere (no callers need updating).
_NATIVE_TC_KEY = "__tool_calls__"

#: A response string starting with this is the sentinel envelope, not prose.
#: Public because the streaming seam has to tell a control frame from answer
#: text before it shows anything to a user.
NATIVE_TOOL_CALLS_PREFIX = '{"' + _NATIVE_TC_KEY + '":'

#: Wordings of "the server could not be reached", across OSes, curl, urllib3
#: and httpx. Shared with the agent loop so both agree on what "down" means.
#: A connect timeout belongs here: the server never answered, so it is not the
#: slow-model upstream timeout (#1030).
CONNECTION_FAILURE_RE = re.compile(
    r"connection (?:refused|reset|aborted|error)|connecterror|not reachable"
    r"|unreachable|could not connect|couldn't connect|failed to establish"
    r"|max retries exceeded|name or service not known|getaddrinfo"
    r"|could not resolve host|no route to host"
    # urllib3 puts the host in the middle: "Connection to <host> timed out.
    # (connect timeout=5)", so the two words are never adjacent.
    r"|connect(?:ion)?(?: to \S+)? timed out|connecttimeouterror"
    # Windows: "No connection could be made because the target machine
    # actively refused it" (WinError 10061).
    r"|no connection could be made|actively refused|connection attempt failed"
    r"|winerror 1006\d",
    re.IGNORECASE,
)

#: A read timeout means bytes were already exchanged — the server is up and the
#: model is slow, which is the #1030 distinction. It can still arrive wrapped in
#: a ``MaxRetryError``, whose "max retries exceeded" wording is a connection
#: failure above, so it has to win over that.
READ_TIMEOUT_RE = re.compile(r"read timed out|readtimeouterror", re.IGNORECASE)


def _reasoning_tokens(usage: dict) -> Optional[int]:
    """Reasoning tokens from an OpenAI-shape ``usage``, when reported.

    Nested under ``*_details`` (OpenAI, Fireworks), or top-level as the AMD
    gateway streams it for DeepSeek.
    """
    for details in (
        usage.get("completion_tokens_details"),
        usage.get("output_tokens_details"),
        usage,
    ):
        if isinstance(details, dict):
            value = details.get("reasoning_tokens")
            if isinstance(value, int) and not isinstance(value, bool):
                return value
    return None


#: ``x_lemonade_context`` counts a request carries (Lemonade's chat_completions schema).
_LEMONADE_CONTEXT_FIELDS = (
    "last_prompt_tokens",
    "evaluated_prompt_tokens",
    "cached_prompt_tokens",
    "uncached_prompt_tokens",
    "capacity_tokens",
    "retained_context_tokens",
    "slot_id",
)


def _whole(value: Any) -> Optional[int]:
    """*value* when it is a whole count above zero, else ``None``."""
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def _prompt_counts(own: dict, context: Optional[dict]) -> set[int]:
    """The counts ``/stats`` may give as this request's ``prompt_tokens``.

    Lemonade's ``prompt_tokens`` is the whole prompt from the backend's usage,
    cache included. A backend whose usage names none leaves it the evaluated
    part (llama.cpp ``timings.prompt_n``), which leaves a prefix-cache hit out.
    Both of ours count, so a cache hit can't make the request look foreign.
    """
    counts = set()
    whole = _whole(own.get("prompt_tokens"))
    if whole is not None:
        counts.add(whole)
        cached = own.get("cached_tokens")
        if isinstance(cached, int) and not isinstance(cached, bool):
            uncached = _whole(whole - cached)
            if uncached is not None:
                counts.add(uncached)
    for key in (
        "last_prompt_tokens",
        "evaluated_prompt_tokens",
        "uncached_prompt_tokens",
    ):
        count = _whole((context or {}).get(key))
        if count is not None:
            counts.add(count)
    return counts


def _stats_are_this_request(
    server: dict, own: dict, context: Optional[dict] = None
) -> bool:
    """Whether Lemonade's ``/stats`` describes the request *own* is the usage of.

    ``/stats`` is the last request the server finished, from any client. Its
    output count must match ours, and its prompt count, when it reports one,
    must be one of this request's (see :func:`_prompt_counts`).
    """
    written = server.get("output_tokens")
    if not isinstance(written, int) or written != own.get("completion_tokens"):
        return False
    prompt = server.get("prompt_tokens")
    return prompt is None or prompt in _prompt_counts(own, context)


def _server_timing(usage: dict, timings: Optional[dict]) -> dict:
    """The ttft and writing speed the backend sent with a response.

    Read as Lemonade's ``/stats`` reads them (llama.cpp ``timings``, or the
    usage fields FastFlowLM sends), but from this response, so a parallel
    request can't stand in for it.
    """
    timing: dict = {}
    timings = timings if isinstance(timings, dict) else {}
    prompt_ms = timings.get("prompt_ms")
    ttft = prompt_ms / 1000.0 if _seconds(prompt_ms) else None
    if ttft is None and _seconds(usage.get("prefill_duration_ttft")):
        ttft = float(usage["prefill_duration_ttft"])
    if ttft is not None:
        timing["time_to_first_token"] = ttft
    speed = timings.get("predicted_per_second")
    if not _seconds(speed) or not speed:
        speed = usage.get("decoding_speed_tps")
    if _seconds(speed) and speed:
        timing["tokens_per_second"] = float(speed)
    return timing


def _seconds(value: Any) -> bool:
    """Whether *value* is a finite, non-negative number."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value >= 0
    )


_THINK_TAG_RE = re.compile(r"<(/?)think>", re.IGNORECASE)


def _defang_think_tags(text: str) -> str:
    """*text* with ``<think>`` / ``</think>`` broken up.

    Streamed reasoning is wrapped in those tags for the agent to split off. A
    tag inside the reasoning itself would end the block early and leak the rest
    (a tool-call-shaped line included) into the parsed answer.
    """
    return _THINK_TAG_RE.sub(r"< \1think>", text)


#: Seconds between progress reports while a tool call's arguments stream in.
TOOL_CALL_PROGRESS_INTERVAL_S = 3.0
#: Argument characters before a tool call is long enough to report on.
TOOL_CALL_PROGRESS_MIN_CHARS = 1500
#: Seconds between live drafts of a tool call's arguments.
TOOL_CALL_DRAFT_INTERVAL_S = 0.25
#: Seconds between word counts while the model reasons.
REASONING_PROGRESS_INTERVAL_S = 1.0
#: Seconds between writing-speed reports while the model writes.
WRITING_SPEED_INTERVAL_S = 0.5


def counts_one_token_per_delta(model: Optional[str]) -> bool:
    """Whether each streamed delta from *model* is exactly one token.

    True for llama.cpp's GGUF builds, measured against the server's own count;
    a cloud provider can batch tokens into one delta, and FastFlowLM is unmeasured.
    """
    return bool(model) and str(model).strip().upper().endswith("-GGUF")


def _accumulate_tool_calls(acc: dict, deltas: Optional[List[dict]]) -> None:
    """Fold one frame's ``tool_calls`` fragments into ``acc``, keyed by index.

    Streamed tool calls arrive split: the first frame carries ``id`` and the
    function name, later frames carry one slice of the JSON arguments each. Only
    the concatenation is a valid call, so nothing can be acted on until the
    stream ends.
    """
    if not deltas:
        return
    for fragment in deltas:
        if not isinstance(fragment, dict):
            continue
        slot = acc.setdefault(
            fragment.get("index") or 0,
            {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
        )
        if fragment.get("id"):
            slot["id"] = fragment["id"]
        if fragment.get("type"):
            slot["type"] = fragment["type"]
        function = fragment.get("function") or {}
        if function.get("name"):
            slot["function"]["name"] = function["name"]
        if function.get("arguments"):
            slot["function"]["arguments"] += function["arguments"]


# ── Typed errors ────────────────────────────────────────────────────────
#
# Lemonade returns structured errors as ``{"error": {"type": ..., "message": ...}}``.
# We translate the well-known transient failure modes into typed exceptions
# so the chat layer can decide whether to retry (after a model reload, etc.)
# vs. surface a friendly message immediately. Anything we don't recognise
# falls through to ``LemonadeError`` with the raw payload preserved.


class LemonadeError(ValueError):
    """Base class for Lemonade-side failures.

    Carries the raw response payload (when available) on ``.payload`` so
    higher layers can log it for diagnostics; ``.user_message`` is the
    short, plain-English text we'd show the end user.
    """

    retryable: bool = False
    user_message: str = "Something went wrong talking to the local LLM."

    def __init__(
        self,
        user_message: Optional[str] = None,
        payload: Optional[dict] = None,
    ):
        if user_message is not None:
            self.user_message = user_message
        self.payload = payload
        super().__init__(self.user_message)


class LemonadeModelNotLoadedError(LemonadeError):
    retryable = True
    user_message = (
        "The model was unloaded before it could answer. Send your message again: "
        "GAIA loads it first."
    )


class LemonadeContextOverflowError(LemonadeError):
    """Raised when the prompt + history exceeds the loaded model's ctx.

    ``retryable`` is dynamic — set in ``_classify_lemonade_response`` based
    on the reported ``n_ctx``. When n_ctx is smaller than the active device
    profile's window (``active_profile_ctx_size``), the model was loaded with
    the wrong ctx_size; the next turn's pre-flight reloads it at the right
    size, so sending the message again works (``reloadable``). When n_ctx is
    already at the profile's full size, this is a genuine "conversation too
    big" situation and sending it again won't help.
    """

    retryable = False  # set True dynamically below the profile's window
    user_message = (
        "This conversation got too long for the model's context window. "
        "Start a fresh task to keep going."
    )

    def mark_reloadable(self) -> "LemonadeContextOverflowError":
        """The model was loaded with too small a window: say to send it again."""
        self.retryable = True
        self.user_message = (
            "The model was loaded with a smaller context window than GAIA uses. "
            "Send your message again: GAIA reloads it at the right size first."
        )
        return self


class LemonadeKVCacheSharedError(LemonadeError):
    """Requests running at once on one model outgrew its shared KV cache.

    Not a long conversation: llama.cpp fails every request active at that
    moment, and the same request fits once the other one ends. The client has
    already retried it; trimming the history would not help.
    """

    retryable = True
    user_message = (
        "The model ran out of working memory, most likely because another "
        "request was using it at the same time. Send your message again; if "
        "it keeps happening, the conversation may be too long for the model."
    )


def _loaded_below_profile(n_ctx: int, model: Optional[str] = None) -> bool:
    """Was the model loaded below the window GAIA loads it with?

    With *model*, that model's own window (``resolve_ctx_size``); without, the
    active profile's. Classifiers run inside ``except`` handlers, so an
    unreadable config must not raise here and replace the error the user
    actually hit; log it and leave the overflow non-retryable rather than
    promise a reload.
    """
    from gaia.config import GaiaConfigError

    try:
        expected = resolve_ctx_size(model=model) if model else active_profile_ctx_size()
    except (GaiaConfigError, LemonadeClientError) as exc:
        logger.error("Cannot size the expected context window: %s", exc)
        return False
    return 0 < n_ctx < expected


class LemonadeNetworkError(LemonadeError):
    """Lemonade Server is unreachable (connection refused / DNS / TLS).

    Distinct from :class:`LemonadeUpstreamTimeoutError`, which is when
    Lemonade *is* reachable but its child llama-server didn't respond in
    time. Don't auto-retry indefinitely — surface the connectivity issue.
    """

    retryable = True
    user_message = (
        "Couldn't reach the local LLM. It may be loading or briefly busy "
        "— try sending the message again."
    )


class LemonadeModelUnavailableError(LemonadeError):
    """The chat model can't run on this PC until something on the PC changes.

    Sending the message again fails the same way, so the message says what
    to fix rather than to try again.
    """

    retryable = False


class LemonadeServerUnreachableError(LemonadeNetworkError):
    """Nothing accepts a connection at the Lemonade address.

    Unlike its parent, which also covers a dropped request to a running
    server, this is the server being down: a resend fails the same way until
    it is started, and a cloud model behind it was never reached.
    """

    retryable = False
    user_message = (
        "The local model server isn't answering. Start the model server, then "
        "send the message again."
    )

    def __init__(
        self,
        user_message: Optional[str] = None,
        endpoint: Optional[str] = None,
    ):
        self.endpoint = endpoint
        super().__init__(user_message=user_message)


class LemonadeEngineStartError(LemonadeError):
    """GAIA's own model server is down and the daemon could not start it.

    Not :class:`LemonadeNetworkError`: the daemon's reason often quotes
    refused connections, but resending repeats the same failed start.
    """

    retryable = False
    headline = "GAIA's AI engine couldn't start"

    def __init__(
        self,
        reason: Optional[str] = None,
        log_file: Optional[Path] = None,
        payload: Optional[dict] = None,
    ):
        if log_file is None:
            from gaia.daemon.paths import log_path

            log_file = log_path()
        self.reason = (reason or "").strip().rstrip(".") or None
        self.log_file = log_file
        #: What to do; :data:`TUI_SETUP_HINT` stays verbatim for ``surface_wording``.
        self.advice = (
            "Sending the message again won't help until it is repaired. "
            f"{TUI_SETUP_HINT} Details are in the daemon log at {log_file}"
        )
        detail = f": {self.reason}" if self.reason else ""
        super().__init__(
            user_message=f"{self.headline}{detail}. {self.advice}", payload=payload
        )


#: :class:`~gaia.llm.lemonade_client.GaiaLemonadeStartError`'s wording, once a
#: wrapper flattened it. Other daemon failures share only its first clause.
_ENGINE_START_RE = re.compile(
    r"could not start gaia's lemonade server: "
    r"the daemon could not start lemonade server: (?P<reason>.+)",
    re.IGNORECASE | re.DOTALL,
)

#: How a failed turn names this cause to a front-end, which offers the fix.
MODEL_SERVER_DOWN = "model_server_down"

#: How these messages name the local server.
_LOCAL_SERVER_RE = re.compile(r"\bthe local (?:LLM|model)(?: server)?\b", re.IGNORECASE)

#: The cloud-disconnect messages open with "GAIA's AI engine lost its ...". Only
#: that phrase is swapped, so "GAIA's AI engine couldn't start" (a server GAIA
#: runs) is never rewritten.
_ENGINE_LOST_RE = re.compile(r"\bGAIA's AI engine(?= lost its\b)")


def wording_for_model(message: str, model_id: Optional[str]) -> str:
    """*message* as a chat on *model_id* should read it.

    A cloud chat still goes through a Lemonade on this side, so a failure
    there is real, but "the local LLM" would tell the user their model runs
    here. The server is named as GAIA's only when GAIA runs it.
    """
    if not message or cloud_model_provider(model_id) is None:
        return message
    if not _user_chose_the_server():
        return _LOCAL_SERVER_RE.sub("GAIA's AI engine", message)

    def _own_server(match: "re.Match[str]") -> str:
        return (
            "Your model server" if match.group()[0].isupper() else "your model server"
        )

    message = _LOCAL_SERVER_RE.sub(_own_server, message)
    # "GAIA's AI engine lost its cloud provider connection": the user's own
    # server lost it, so it is not GAIA's engine.
    return _ENGINE_LOST_RE.sub(
        lambda m: ("Your model server" if m.start() == 0 else "your model server"),
        message,
    )


def _user_chose_the_server() -> bool:
    """True when the model server is the user's own, not one GAIA runs."""
    from ..lemonade_choice import LemonadeChoiceError
    from ..lemonade_client import configured_lemonade_url

    try:
        return configured_lemonade_url() is not None
    except LemonadeChoiceError:
        # "Use the one I have" saved without an address: still not GAIA's.
        return True


#: The wording of :class:`LemonadeServerDownError`, once a wrapper flattened it.
_SERVER_DOWN_RE = re.compile(
    r"the (?:local )?model server(?: at (\S+))? isn't answering[^\n]*",
    re.IGNORECASE,
)


class LemonadeUpstreamTimeoutError(LemonadeError):
    """Lemonade Server is reachable but its upstream model call timed out.

    This is the failure mode reported in #1030 — Lemonade's libcurl call
    to its child llama-server returns "CURL error: Timeout was reached"
    after the model takes too long to produce its first token. The
    server itself is fine; it's the model inference that hung. This
    typically happens when:

    * The prompt is too large for the loaded model on this hardware
      (heavy system prompt + huge tools schema).
    * The model was just loaded and is still initialising the KV cache.
    * Lemonade was just told to swap models and the swap is in flight.
    * The user is on Windows with iGPU and Gemma 4 E4B (~4.5B params)
      and the first inference cold-start exceeds Lemonade's internal
      upstream timeout.

    We mark this *non-retryable* because sending it again hits the same
    hung backend; surface a useful remediation instead.
    """

    retryable = False
    user_message = (
        "The local model didn't respond in time. The Lemonade Server is "
        "running, but its model call timed out — usually because the "
        "model is still warming up (cold KV cache) or the prompt is too "
        "large for the current hardware on a fresh load. Try:\n"
        "  • Wait 30s and resend the same query — KV cache will be primed.\n"
        # Never name a launch command here: `lemonade-server serve` was dropped
        # in 10.7 and the surviving forms differ per machine (CLAUDE.md).
        "  • Close other GPU/NPU-heavy apps competing for the device.\n"
        f"  • {APP_WEDGED_SERVER_HINT}"
    )


class LemonadeToolCallFloodError(LemonadeError):
    """A streamed reply began more tool calls than one reply may carry.

    The rest of the stream is not read, and none of the calls run: the ones
    past the limit are cut off part-way, so the batch is not whole. The agent
    asks again, telling the model the limit (mirrors gaiacpp's ToolCallFlood).
    """

    user_message = (
        "The model's reply kept starting tool calls past the limit, so it was "
        "cut off and none of them ran. The model is repeating itself; ask for "
        "a smaller step."
    )

    def __init__(self, limit: int) -> None:
        self.limit = limit
        super().__init__()


class LemonadeStreamCutOffError(LemonadeError):
    """A streamed reply ended before the server said the reply was finished.

    The stream closed with no ``finish_reason`` and no usage chunk, so what
    arrived is a fragment — half an answer, or half a tool call — and must
    never be used as if it were the whole reply.
    """

    user_message = (
        "The model's reply stopped partway through: the connection closed "
        "before the model finished. Send the message again. If it keeps "
        "happening, check the model server or gateway log for dropped streams."
    )


class LemonadeReplyStalledError(LemonadeStreamCutOffError):
    """A streamed reply went quiet partway through: a fragment, like any cut-off."""


def _stalls_as_cut_offs(stream):
    """Yield *stream*, turning a stall after the reply began into a cut-off."""
    try:
        yield from stream
    except LemonadeClientError as e:
        stall = e.__cause__
        if isinstance(stall, StreamStalledError) and not stall.before_output:
            raise LemonadeReplyStalledError(str(e)) from e
        raise


class LemonadeOutputCorruptedError(LemonadeError):
    """The reply turned into noise and was stopped before it was shown.

    Not retried automatically: the client unloaded the model, and the user
    decides whether to send the message again.
    """

    user_message = OUTPUT_CORRUPTED_MESSAGE


class LemonadeModelNotFoundError(LemonadeError):
    """The requested model is not installed on this Lemonade Server (HTTP 404).

    Distinct from :class:`LemonadeModelNotLoadedError` (the model is present
    but not yet loaded — transient, retryable). A 404 means the model was
    never pulled, so retrying will never help; surface the missing model id
    and remediation instead of the generic "try again in a moment" copy (#2243).
    """

    retryable = False
    user_message = (
        "The model this agent needs isn't installed on the local LLM server. "
        f"{TUI_SETUP_HINT}"
    )

    def __init__(
        self,
        model_id: Optional[str] = None,
        payload: Optional[dict] = None,
    ):
        self.model_id = model_id
        message = None
        if model_id:
            pull = describe_client_hint("pull", model_id).instruction.rstrip(".")
            message = (
                f"The model this agent needs (`{model_id}`) isn't installed on "
                f"the local LLM server. {pull}. Or: {TUI_SETUP_HINT}"
            )
        super().__init__(user_message=message, payload=payload)


class LemonadeUnknownModelError(LemonadeError):
    """The model server lists no model by this name, so there is nothing to download.

    A typed or stale model id: a download never starts, so neither a resend nor
    setup helps. The fix is another model.
    """

    retryable = False
    user_message = (
        "The model server doesn't list this model, so it can't be downloaded. "
        f"{TUI_MODEL_SWITCH_HINT}"
    )

    def __init__(
        self,
        model_id: Optional[str] = None,
        payload: Optional[dict] = None,
    ):
        self.model_id = model_id
        message = None
        if model_id:
            message = (
                f"There is no model called `{model_id}` to download: the model "
                "server doesn't list it. Check the name for a typo. "
                f"{TUI_MODEL_SWITCH_HINT}"
            )
        super().__init__(user_message=message, payload=payload)


class LemonadeCloudAccountError(LemonadeError):
    """The cloud provider refused the account itself (HTTP 402 or 412, or a
    400 or 429 that says so).

    Suspended, out of credit, or over a spending limit. No retry can succeed,
    so the generic "temporary issue — try again" copy is wrong here.
    """

    retryable = False
    user_message = (
        "Your cloud provider refused the request: the account may be suspended, "
        "out of credit, or over its spending limit. Retrying won't help — check "
        "billing in the provider's console, then send the message again."
    )


class LemonadeCloudContentFilteredError(LemonadeError):
    """A cloud provider's content filter refused the prompt (often HTTP 403).

    A verdict on the text, not the account: resending it is refused again.
    """

    retryable = False


class LemonadeCloudModelUnavailableError(LemonadeError):
    """The cloud provider answered 404 for the model (not deployed, renamed,
    or no access). Retrying the same model can never succeed."""

    retryable = False

    def __init__(
        self,
        model_id: Optional[str] = None,
        provider: Optional[str] = None,
        payload: Optional[dict] = None,
    ):
        self.model_id = model_id
        self.provider = provider
        model = f"`{model_id}`" if model_id else "The selected cloud model"
        where = provider_phrase(provider) if provider else "its cloud provider"
        super().__init__(
            user_message=(
                f"{model} isn't available on {where} (HTTP 404): it isn't "
                "deployed there, was renamed, or your account has no access "
                f"to it. Trying again won't help. {TUI_MODEL_SWITCH_HINT}"
            ),
            payload=payload,
        )


class LemonadeCloudDisconnectedError(LemonadeError):
    """GAIA's model server restarted, lost the cloud provider, and GAIA could
    not reconnect it. The message names the fix; a resend fails the same way."""

    retryable = False
    user_message = (
        "GAIA's AI engine lost its cloud provider connection (it may have "
        "restarted). "
        f"Reconnect the provider {TUI_PROVIDER_SETTINGS}, then send your message "
        "again."
    )


class LemonadeAuthRejectedError(LemonadeError):
    """The key was rejected (HTTP 401/403) by the cloud provider or Lemonade.

    A wrong key or missing model access never recovers on retry; the message
    raised by the client already names the fix, so it is carried verbatim.
    """

    retryable = False
    user_message = f"The request was rejected as unauthorized. {TUI_PROVIDER_AUTH_HINT}"


class LemonadeLocalOnlyError(LemonadeError):
    """Local only refused a cloud model. Not a fault: no retry can change it,
    and the refusal already says how to turn it off, so it is carried as-is."""

    retryable = False
    user_message = "Local only is on, so GAIA won't use a cloud AI model."


#: Lemonade error codes meaning the model could not be loaded (Lemonade's API
#: docs, "Errors" tables). The cause persists, so a resend fails the same way.
MODEL_LOAD_ERROR_CODES = frozenset(
    {
        "model_load_error",
        "model_load_refused",
        "model_not_supported",
        "slots_pinned_error",
        "router_residency_conflict",
    }
)

_URL_RE = re.compile(r"https?://[^\s'\"<>()\[\]]+")
# Lemonade appends its NPU driver page to every FLM validation failure; for a
# memlock failure the driver is fine and the fix is GAIA's locked-memory step.
_MEMLOCK_RE = re.compile(r"\bmemlock\b", re.IGNORECASE)
NPU_MEMLOCK_GUIDE_URL = "https://amd-gaia.ai/docs/guides/npu#the-locked-memory-limit"
_LOAD_PREFIX_RE = re.compile(
    r"^failed to load(?: model)? ['\"`]?([^'\"`:\s]+)['\"`]?(?: on \S+)?\s*:\s*",
    re.IGNORECASE,
)
_QUOTED_MODEL_RE = re.compile(r"\bmodel ['\"`]([^'\"`]+)['\"`]", re.IGNORECASE)
_WRAPPER_MODEL_RE = re.compile(
    r"failed to load(?: model)? ['\"`]?([^'\"`:\s]+)['\"`]?", re.IGNORECASE
)
_UNKNOWN_MODEL_RE = re.compile(
    r"model name must include the [`'\"]?user[`'\"]? namespace", re.IGNORECASE
)
_ERROR_ENVELOPE_RE = re.compile(r"\{\s*['\"]error['\"]\s*:")
_HTTP_STATUS_RE = re.compile(r"(?:status|error code:?)\s*\(?(\d{3})\b", re.IGNORECASE)


def _plain_reason(message: str, limit: int = 240) -> Tuple[Optional[str], List[str]]:
    """Lemonade's error message as one plain sentence, plus the links in it.

    Keeps the first line only (what follows is a trace or a log dump), moves
    links out of the sentence, and folds inner sentence breaks so the agent's
    cause/advice split keeps the reason in one piece.
    """
    urls = [u.rstrip(".,;:") for u in _URL_RE.findall(message or "")]
    first = next((ln.strip() for ln in (message or "").splitlines() if ln.strip()), "")
    reason = _URL_RE.sub("", first)
    reason = re.sub(r"\.\s+(?=[A-Z])", "; ", reason)
    reason = re.sub(r"\s+", " ", reason).strip(" .;:-")
    if len(reason) > limit:
        reason = reason[: limit - 1].rstrip() + "…"
    return reason or None, urls


class LemonadeModelLoadError(LemonadeError):
    """Lemonade has the model but could not load it (``model_load_error`` and kin).

    The NPU driver, memory or the model itself is at fault, so sending the
    message again fails the same way — except a backend that crashed at start,
    which is intermittent. Lemonade's own reason is carried.
    """

    retryable = False
    user_message = f"The model couldn't load. {TUI_MODEL_SWITCH_HINT}"

    def __init__(
        self,
        model_id: Optional[str] = None,
        reason: Optional[str] = None,
        help_url: Optional[str] = None,
        log_hint: Optional[str] = None,
        payload: Optional[dict] = None,
        crashed_at_start: bool = False,
        fix_hint: Optional[str] = None,
    ):
        self.model_id = model_id
        self.reason = reason
        self.help_url = help_url
        # The backend process crashing at start is intermittent on some iGPUs.
        self.retryable = crashed_at_start
        name = f"The model `{model_id}`" if model_id else "The model"
        parts = [
            (
                f"{name} couldn't load: {reason}."
                if reason
                else f"{name} couldn't load, and Lemonade gave no reason."
            ),
            (
                "Its backend sometimes fails to start; send the message again."
                if crashed_at_start
                else "Sending the message again will fail the same way until "
                "that is fixed."
            ),
        ]
        if fix_hint:
            parts.append(fix_hint)
        elif help_url:
            parts.append(f"Lemonade's help for this error: {help_url}.")
        parts.append(TUI_MODEL_SWITCH_HINT)
        if log_hint:
            parts.append(log_hint)
        super().__init__(user_message=" ".join(parts), payload=payload)


class LemonadeServerError(LemonadeError):
    """Lemonade answered with an HTTP 5xx that names no lasting cause.

    The server is reachable, so this is never "couldn't reach the local LLM";
    nothing says the cause persists, so sending it again may work.
    """

    retryable = True
    user_message = (
        "The local LLM server answered with an error. Send the message again."
    )

    def __init__(
        self,
        status: Optional[int] = None,
        detail: Optional[str] = None,
        log_hint: Optional[str] = None,
        payload: Optional[dict] = None,
    ):
        self.status = status
        code = f" (HTTP {status})" if status else ""
        said = f": {detail}" if detail else ""
        message = (
            f"The local LLM server answered with an error{code}{said}. "
            "Send the message again."
        )
        if log_hint:
            message = f"{message} {log_hint}"
        super().__init__(user_message=message, payload=payload)


def _balanced_braces(text: str, start: int) -> Optional[str]:
    """The ``{...}`` starting at *start*, honouring quoted strings."""
    depth = 0
    quote = None
    escaped = False
    for i in range(start, len(text)):
        ch = text[i]
        if quote:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


def _embedded_error(text: str) -> Optional[dict]:
    """The ``error`` object of a Lemonade envelope quoted inside *text*.

    ``requests`` paths quote the body as JSON; the OpenAI SDK quotes it as a
    Python dict repr (``Error code: 500 - {'error': {...}}``).
    """
    import ast

    for match in _ERROR_ENVELOPE_RE.finditer(text):
        start = match.start()
        try:
            payload, _end = json.JSONDecoder().raw_decode(text, start)
        except ValueError:
            chunk = _balanced_braces(text, start)
            if chunk is None:
                continue
            try:
                payload = ast.literal_eval(chunk)
            except (ValueError, SyntaxError, MemoryError, RecursionError):
                continue
        if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
            return payload["error"]
    return None


def lemonade_error_envelope(
    exc: BaseException,
) -> Optional[Tuple[Optional[int], dict]]:
    """``(http_status, error_object)`` of the Lemonade error behind *exc*.

    Reads the OpenAI SDK's parsed ``body`` when the cause chain has one, else
    the envelope quoted in an exception's text. None when there is none.
    """
    cur: Optional[BaseException] = exc
    seen: set = set()
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        body = getattr(cur, "body", None)
        if isinstance(body, dict):
            err = body.get("error", body)
            # Newer SDKs hand over the bare error object, sometimes with only a message.
            if isinstance(err, dict) and (
                err.get("code") or err.get("type") or err.get("message")
            ):
                status = getattr(cur, "status_code", None)
                return (status if isinstance(status, int) else None), err
        text = str(cur)
        err = _embedded_error(text)
        if err is not None:
            status_match = _HTTP_STATUS_RE.search(text)
            return (int(status_match.group(1)) if status_match else None), err
        cur = cur.__cause__ or cur.__context__
    return None


def _envelope_codes(err: dict) -> List[Tuple[str, dict]]:
    """``(code_or_type, owning_object)`` pairs of an envelope and its nested error."""
    found = []
    details = err.get("details")
    response = details.get("response") if isinstance(details, dict) else None
    nested = response.get("error") if isinstance(response, dict) else None
    for obj in (err, nested):
        if not isinstance(obj, dict):
            continue
        for key in ("code", "type"):
            value = obj.get(key)
            if isinstance(value, str) and value:
                found.append((value.lower(), obj))
    return found


def _model_load_error(
    err: dict,
    context: str = "",
    model: Optional[str] = None,
    payload: Optional[dict] = None,
) -> Optional[LemonadeModelLoadError]:
    """A :class:`LemonadeModelLoadError` when *err* is one of Lemonade's load codes."""
    owner = next(
        (obj for code, obj in _envelope_codes(err) if code in MODEL_LOAD_ERROR_CODES),
        None,
    )
    if owner is None:
        return None
    message = str(owner.get("message") or err.get("message") or "")
    first = next((ln.strip() for ln in message.splitlines() if ln.strip()), "")
    named = _LOAD_PREFIX_RE.match(first)
    if named:
        model = model or named.group(1)
        message = message.replace(first, first[named.end() :], 1)
    else:
        quoted = _QUOTED_MODEL_RE.search(first)
        if quoted:
            model = model or quoted.group(1)
    if not model:
        wrapper = _WRAPPER_MODEL_RE.search(context)
        model = wrapper.group(1) if wrapper else None
    reason, urls = _plain_reason(message)
    memlock = bool(_MEMLOCK_RE.search(message))
    return LemonadeModelLoadError(
        model_id=model,
        reason=reason,
        help_url=None if memlock else (urls[0] if urls else None),
        fix_hint=(
            "The NPU needs a higher locked-memory limit; GAIA's NPU guide shows "
            f"how to raise it: {NPU_MEMLOCK_GUIDE_URL}."
            if memlock
            else None
        ),
        log_hint=lemonade_log_hint(),
        payload=payload,
        crashed_at_start=bool(
            re.search(r"llama[-_]server failed to start", message, re.IGNORECASE)
        ),
    )


def _classify_lemonade_response(
    response: dict, model: Optional[str] = None
) -> Tuple[Optional[LemonadeError], bool]:
    """Inspect a Lemonade response dict for a known error shape.

    Returns ``(error_instance_or_None, is_error)``. ``is_error=True`` with
    ``None`` means we saw an error envelope but couldn't classify it —
    caller should fall back to the generic ``LemonadeError``.
    """
    if not isinstance(response, dict):
        return None, False
    err = response.get("error")
    if not isinstance(err, dict):
        return None, False

    load_error = _model_load_error(err, model=model, payload=response)
    if load_error is not None:
        return load_error, True

    # Lemonade may nest the upstream llama-server error inside
    # ``details.response.error`` for ``backend_error`` envelopes.
    nested = (
        (err.get("details") or {}).get("response", {}).get("error")
        if isinstance(err.get("details"), dict)
        else None
    )
    candidate_types = []
    candidate_messages = []
    if isinstance(nested, dict):
        candidate_types.append((nested.get("type") or "").lower())
        candidate_messages.append(nested.get("message") or "")
    candidate_types.append((err.get("type") or "").lower())
    candidate_messages.append(err.get("message") or "")

    type_blob = " ".join(t for t in candidate_types if t)
    msg_blob = " ".join(m for m in candidate_messages if m).lower()

    if "model_not_loaded" in type_blob or "no model loaded" in msg_blob:
        return LemonadeModelNotLoadedError(payload=response), True
    if any(phrase in msg_blob for phrase in KV_CACHE_SHARED_PHRASES):
        return LemonadeKVCacheSharedError(payload=response), True
    if any(
        phrase in type_blob or phrase in msg_blob for phrase in CONTEXT_OVERFLOW_PHRASES
    ):
        # Mark retryable when the model was loaded with an unexpectedly
        # small ctx (typical: 4096 from a pre-restart leftover, or 32K
        # from a Lemonade `lemonade load Gemma-4-E4B-it-GGUF` without
        # ``--ctx-size``). The next turn's pre-flight reloads at the
        # expected ctx, so sending it again works. The threshold is the ACTIVE
        # profile's window, not a flat 64K: on NPU a correct load is 32K,
        # so a flat GPU threshold makes every real overflow look
        # retryable (#2884). NOTE (#1892): a client running under an
        # exact ctx pin (LemonadeClient.ctx_size_override)
        # legitimately sits below this threshold; the retryable hint is
        # wrong there, but the pinned eval path never consumes it.
        n_ctx_reported = 0
        if isinstance(nested, dict):
            n_ctx_reported = nested.get("n_ctx") or 0
        if not n_ctx_reported and isinstance(err, dict):
            n_ctx_reported = err.get("n_ctx") or 0
        err_instance = LemonadeContextOverflowError(payload=response)
        if _loaded_below_profile(n_ctx_reported, model):
            err_instance.mark_reloadable()
        return err_instance, True
    # Distinguish "upstream model call timed out" (reachable Lemonade,
    # hung llama-server child) from "Lemonade unreachable" (true network
    # error). #1030 — both used to be lumped together so the user got
    # "couldn't reach the local LLM" even when the server was fine.
    is_timeout = (
        "timeout was reached" in msg_blob
        or "timed out" in msg_blob
        or "operation_timeout" in type_blob
    )
    is_unreachable = bool(CONNECTION_FAILURE_RE.search(msg_blob)) and not (
        READ_TIMEOUT_RE.search(msg_blob)
    )

    if is_timeout and not is_unreachable:
        return LemonadeUpstreamTimeoutError(payload=response), True

    if "network_error" in type_blob or "curl error" in msg_blob or is_unreachable:
        return LemonadeNetworkError(payload=response), True

    # Recognised the error envelope but couldn't bucket it specifically.
    user_text = candidate_messages[0] if candidate_messages else ""
    return (
        LemonadeError(
            user_message=(
                "The local LLM hit an unexpected error. "
                f"{user_text[:200] if user_text else 'Try again in a moment.'}"
            ),
            payload=response,
        ),
        True,
    )


def classify_lemonade_exception(exc: BaseException) -> Optional[LemonadeError]:
    """Return a typed ``LemonadeError`` for *exc*, or ``None`` if unrelated.

    Lives here rather than in the chat layer so every surface can reach it —
    ``gaia.ui`` needs fastapi, which the plain CLI does not have (#2884).

    AgentSDK and the agent loop wrap LLM errors in their own exception types,
    so a provider-raised ``LemonadeError`` often arrives as a plain
    ``ValueError``/``RuntimeError`` carrying only the original text. Walk the
    cause chain first, then pattern-match the message, so a retry decision
    never depends on the exception type bubbling through unchanged.
    """
    # Walk both ``__cause__`` (explicit ``raise ... from e``) and ``__context__``
    # (implicit ``raise ...`` inside an ``except`` block) so we don't lose the
    # typed-class metadata (e.g. ``LemonadeContextOverflowError.retryable``)
    # for handlers that re-raise without ``from``.
    #
    # Cycle protection: tracking visited ids defends against pathological
    # exception graphs where ``a.__cause__ = b`` and ``b.__cause__ = a``.
    cur: Optional[BaseException] = exc
    seen: set = set()
    chain_text: List[str] = []
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, LemonadeError):
            return cur
        if isinstance(cur, GaiaLemonadeStartError):
            return LemonadeEngineStartError(cur.reason, cur.log_file)
        if isinstance(cur, LemonadeServerDownError):
            return LemonadeServerUnreachableError(str(cur), cur.endpoint)
        if isinstance(cur, LemonadeAuthError):
            return LemonadeAuthRejectedError(user_message=str(cur))
        if isinstance(cur, ModelOutputCorruptedError):
            return LemonadeOutputCorruptedError()
        if isinstance(
            cur, (CloudProviderDisconnectedError, CloudProviderUnreachableError)
        ):
            return LemonadeCloudDisconnectedError(user_message=str(cur))
        if isinstance(cur, CloudModelUnavailableError):
            return LemonadeCloudModelUnavailableError(cur.model_id, cur.provider)
        if isinstance(cur, CloudContentFilteredError):
            return LemonadeCloudContentFilteredError(user_message=str(cur))
        if isinstance(cur, CloudContextOverflowError):
            # A hosted model has no wrong-size load to fix: never reloadable.
            return LemonadeContextOverflowError()
        if isinstance(cur, CloudDisabledError):
            return LemonadeLocalOnlyError(user_message=str(cur))
        chain_text.append(str(cur))
        cur = cur.__cause__ or cur.__context__

    raw = str(exc)
    text = raw.lower()
    # A CloudDisabledError flattened to text by a wrapper: keep its own words,
    # or a "couldn't read the catalog" refusal reads as a network outage.
    local_only = re.search(r"Local only is on[^\n]*", "\n".join(chain_text))
    if local_only:
        return LemonadeLocalOnlyError(user_message=local_only.group(0).strip())
    # Wording from ``lemonade_client._cloud_request_error`` for an unpaid account. The
    # message itself is kept: it names the provider and where to add funds.
    refused = re.search(
        r"[^\n:]*refused the request \(http 4\d\d\):[^\n]*", raw, re.IGNORECASE
    )
    if refused:
        return LemonadeCloudAccountError(user_message=refused.group(0).strip())
    # ``CloudContentFilteredError`` flattened to text; its advice is kept whole.
    filtered = re.search(
        r"[^\n:]*content filter blocked this request[^\n]*?another model\.",
        "\n".join(chain_text),
        re.IGNORECASE,
    )
    if filtered:
        return LemonadeCloudContentFilteredError(user_message=filtered.group(0).strip())
    # ``CloudModelUnavailableError`` flattened to text by a wrapper.
    if "selected cloud model is unavailable (http 404)" in " ".join(chain_text).lower():
        return LemonadeCloudModelUnavailableError()
    # A ``LemonadeAuthError`` flattened to text by a wrapper; stop at the sentence
    # naming LEMONADE_API_KEY so a wrapper's own trailing advice is dropped.
    rejected = re.search(
        r"(?:cloud authentication or access was denied \(http 40[13]\)"
        r"|lemonade returned 401 unauthorized"
        r"|lemonade rejected the api key \(401 unauthorized\))"
        r"[^\n]*?lemonade_api_key[^\n.]*\.",
        "\n".join(chain_text),
        re.IGNORECASE,
    )
    if rejected:
        return LemonadeAuthRejectedError(user_message=rejected.group(0).strip())
    # Lemonade's refusal to pull a name outside its catalog, enveloped or not.
    if _UNKNOWN_MODEL_RE.search(raw):
        m = re.search(r"Received:\s*([^\s'\"`]+)", raw) or _QUOTED_MODEL_RE.search(raw)
        return LemonadeUnknownModelError(model_id=m.group(1) if m else None)
    # Lemonade's own error code beats any wording or status below.
    envelope = lemonade_error_envelope(exc)
    if envelope is not None:
        load_error = _model_load_error(envelope[1], context=raw)
        if load_error is not None:
            return load_error
    engine_start = _ENGINE_START_RE.search(raw)
    if engine_start:
        return LemonadeEngineStartError(engine_start.group("reason"))
    down = _SERVER_DOWN_RE.search(raw)
    if down:
        return LemonadeServerUnreachableError(down.group(0).strip(), down.group(1))
    if OUTPUT_CORRUPTED_MESSAGE.lower() in text:
        return LemonadeOutputCorruptedError()
    if "no model loaded" in text or "model_not_loaded" in text:
        return LemonadeModelNotLoadedError()
    # Model genuinely not installed (Lemonade HTTP 404 / model_not_found) — the
    # model was never pulled, so this is NOT retryable and NOT the same as
    # "not loaded". Naming the missing model is actionable (#2243).
    # "was not found" is anchored to a nearby "model" token so an unrelated
    # 404 ("file X was not found") isn't mislabelled as a missing model.
    if (
        "model_not_found" in text
        or re.search(r"\bmodel\b[^\n]{0,80}?\bwas not found\b", text)
        or ("model not found" in text and "not loaded" not in text)
    ):
        m = re.search(r"[Mm]odel ['\"]([^'\"]+)['\"]", raw)
        return LemonadeModelNotFoundError(model_id=m.group(1) if m else None)
    if any(phrase in text for phrase in KV_CACHE_SHARED_PHRASES):
        return LemonadeKVCacheSharedError()
    if any(phrase in text for phrase in CONTEXT_OVERFLOW_PHRASES):
        err = LemonadeContextOverflowError()
        m = re.search(r"context size \((\d+) tokens?\)", text)
        if not m:
            m = re.search(r"n_ctx['\"]?\s*[:=]\s*(\d+)", text)
        # Same threshold as ``_classify_lemonade_response``: below the active
        # profile's window the model was loaded wrong and a reload fixes it.
        if m and _loaded_below_profile(int(m.group(1))):
            err.mark_reloadable()
        return err
    # Distinguish upstream model-call timeouts (Lemonade reachable, llama-server
    # hung) from real connectivity failures (#1030). The user-facing remediation
    # is very different.
    is_timeout = (
        "timeout was reached" in text
        or "timed out" in text
        or "operation_timeout" in text
    )
    is_unreachable = bool(CONNECTION_FAILURE_RE.search(text)) and not (
        READ_TIMEOUT_RE.search(text)
    )
    if is_timeout and not is_unreachable:
        return LemonadeUpstreamTimeoutError()
    if "network_error" in text or "curl error" in text or is_unreachable:
        return LemonadeNetworkError()
    # An HTTP 5xx means the server answered, so it is never "couldn't reach".
    status = envelope[0] if envelope is not None else None
    if status is None:
        status_match = re.search(
            r"(?:failed with status|\(status|error code:?)\s*(5\d\d)\b", text
        )
        status = int(status_match.group(1)) if status_match else None
    if (status is not None and 500 <= status < 600) or any(
        phrase in text
        for phrase in (
            "internal server error",
            "service unavailable",
            "bad gateway",
            "gateway timeout",
        )
    ):
        detail = None
        if envelope is not None:
            detail, _urls = _plain_reason(str(envelope[1].get("message") or ""), 200)
        return LemonadeServerError(
            status=status, detail=detail, log_hint=lemonade_log_hint()
        )
    return None


class LemonadeProvider(LLMClient):
    """Lemonade provider - local AMD-optimized inference."""

    # llama.cpp ignores unknown message fields; a proxied model that rejects one 400s by name.
    accepts_reasoning_history = True

    #: Called as (tool_name, argument_chars) while a long tool call streams:
    #: its arguments arrive as silent deltas, minutes of nothing to show.
    tool_call_progress: Optional[Callable[[str, int], None]] = None

    #: Called as (tool_name, arguments_so_far) while a tool call streams, so a
    #: client can show what is being written before the call is complete.
    tool_call_draft: Optional[Callable[[str, str], None]] = None

    #: Most tool calls one streamed reply may begin; 0 means no cap. Set by the
    #: agent each turn (mirrors gaiacpp's setMaxToolCallsPerReply): a looping
    #: model is cut off instead of being read to its token limit.
    max_tool_calls_per_reply: int = 0

    #: The ttft and writing speed the latest response carried (_server_timing).
    _last_server_timing: Optional[dict] = None

    #: Called with the reasoning word count so far while a thinking model
    #: reasons. Its text is held back a line at a time, so a one-paragraph
    #: thought otherwise shows nothing until it is finished.
    reasoning_progress: Optional[Callable[[int], None]] = None

    #: Called as (tokens, seconds) while a model that streams one token per
    #: delta writes: tokens after the first, and seconds since the first.
    writing_speed: Optional[Callable[[int, float], None]] = None

    def __init__(
        self,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        host: Optional[str] = None,
        port: Optional[int] = None,
        system_prompt: Optional[str] = None,
        api_key: Optional[str] = None,
        model_metadata: Optional[Iterable[Dict[str, Any]]] = None,
        **kwargs,
    ):
        """*model_metadata*: ``/models`` entries the caller already read, so
        ``cloud_model_provider`` knows them without another catalog request."""
        # Build kwargs for LemonadeClient, only including non-None values
        backend_kwargs = {}
        if model is not None:
            backend_kwargs["model"] = model
        if base_url is not None:
            backend_kwargs["base_url"] = base_url
        if host is not None:
            backend_kwargs["host"] = host
        if port is not None:
            backend_kwargs["port"] = port
        if api_key is not None:
            backend_kwargs["api_key"] = api_key
        backend_kwargs.update(kwargs)

        self._backend = LemonadeClient(**backend_kwargs)
        if model_metadata is not None:
            self._backend.remember_model_metadata(model_metadata)
        self._model = model
        self._last_model = model
        self._system_prompt = system_prompt
        # Token usage from the most recent non-streaming ``chat()`` call
        # (#1891) — the OpenAI-compatible ``/chat/completions`` response's
        # ``usage`` field, captured here since ``chat()`` itself returns
        # just the message content/tool-call envelope as ``str``.
        self._last_usage: Optional[dict] = None
        # Lemonade's ``x_lemonade_context`` for the same request, when it sent one.
        self._last_context: Optional[dict] = None
        self._last_reasoning: Optional[str] = None
        self._last_finish_reason: Optional[str] = None
        self._last_ttft_seconds: Optional[float] = None
        self._last_streamed = False

    @property
    def provider_name(self) -> str:
        return "Lemonade"

    def cloud_model_provider(self, model: Optional[str] = None) -> Optional[str]:
        """Cloud provider serving *model* (default: the live one), or None.

        Goes through the backend, which carries the catalog metadata, so a
        provider discovered at runtime is recognised as well as the two whose
        id prefixes are known up front. Names a runtime-discovered provider
        only once this client holds its catalog entry (``model_metadata`` at
        construction, or any call that reads ``list_models``); before that, a
        model another client discovered counts as cloud under its id prefix.
        """
        return self._backend.cloud_model_provider(
            model or self._last_model or self._model or DEFAULT_MODEL_NAME
        )

    def current_base_url(self) -> str:
        """The Lemonade URL this client talks to now (see ``LemonadeClient``)."""
        return self._backend.current_base_url()

    @property
    def follows_gaia_lemonade(self) -> bool:
        """Whether this client is aimed at GAIA's own server (see ``LemonadeClient``)."""
        return self._backend.follows_gaia_lemonade

    def gaia_lemonade_stopped(self) -> bool:
        """Whether GAIA's own server stopped answering (see ``LemonadeClient``)."""
        return self._backend.gaia_lemonade_stopped()

    def wait_for_gaia_lemonade(
        self,
        model: Optional[str] = None,
        *,
        on_status: Optional[Callable[[str], None]] = None,
    ) -> bool:
        """Wait for GAIA's own server to answer again (see ``LemonadeClient``)."""
        return self._backend.wait_for_gaia_lemonade(model, on_status=on_status)

    def generate(
        self,
        prompt: str,
        model: str | None = None,
        stream: bool = False,
        **kwargs,
    ) -> Union[str, Iterator[str]]:
        # Use chat endpoint (completions endpoint not available in Lemonade v9.1+)
        return self.chat(
            [{"role": "user", "content": prompt}],
            model=model,
            stream=stream,
            **kwargs,
        )

    def chat(
        self,
        messages: list[dict],
        model: str | None = None,
        stream: bool = False,
        tools: Optional[List[dict]] = None,
        tool_choice: Optional[Union[str, dict]] = None,
        **kwargs,
    ) -> Union[str, dict, Iterator[str]]:
        # Reset from any previous call — these are per-call, not cumulative.
        self._last_usage = None
        self._last_context = None
        self._last_server_timing = None
        self._last_reasoning = None
        self._last_finish_reason = None
        self._last_ttft_seconds = None
        self._last_streamed = stream
        request_started = time.perf_counter()

        # Provided model, instance model, else the PC's default from setup.
        effective_model = model or self._model or resolve_local_chat_model()
        self._last_model = effective_model
        tool_capable = is_tool_calling_model(effective_model)

        # Prepend system prompt if set
        if self._system_prompt:
            messages = [{"role": "system", "content": self._system_prompt}] + list(
                messages
            )

        # Local models get their card's sampling, else GAIA's low-temperature
        # anti-looping profile. Cloud models get neither: near-greedy sampling
        # and the penalties both send a reasoning model's thinking into a
        # runaway, so they get the client's standard 0.7.
        if not self._backend.cloud_model_provider(effective_model):
            wanted = kwargs.get("id_slot")
            if wanted == FULL_TOOLS_SLOT:
                # An evicted model reports one slot; the turn would then re-read
                # on the wrong slot, and again on the right one.
                self._backend._ensure_model_loaded(effective_model)
            if wanted not in (None, CONVERSATION_SLOT) and wanted >= (
                self._backend.slot_count(effective_model)
            ):
                # One slot means one cache anyway; pinning would hang the call.
                kwargs.pop("id_slot")
            kwargs.setdefault("id_slot", CONVERSATION_SLOT)
            defaults = local_sampling_defaults(
                effective_model,
                requested_thinking(effective_model, kwargs.get("chat_template_kwargs")),
            )
            for key, value in defaults.items():
                kwargs.setdefault(key, value)

        # Tools no longer force non-streaming: ``_handle_stream`` reassembles the
        # tool_call delta frames and emits the same sentinel envelope the
        # non-streaming branch below returns, so the caller sees one shape either
        # way. Without this a tool-capable agent could never stream its prose,
        # because it always sends a tools array.
        effective_stream = stream
        effective_tools = tools if tool_capable else None
        if tool_choice is not None:
            if not tools:
                raise ValueError(
                    f"tool_choice={tool_choice!r} was passed without tools; it "
                    "only applies to a request that offers tools. Pass tools= "
                    "as well, or drop tool_choice."
                )
            # Governs the tools, so it is withheld along with them.
            if effective_tools:
                kwargs["tool_choice"] = tool_choice

        response = self._backend.chat_completions(
            model=effective_model,
            messages=messages,
            stream=effective_stream,
            tools=effective_tools,
            **kwargs,
        )
        if effective_stream:
            return self._handle_stream(response, request_started)

        # Handle error responses — classify into typed exceptions so the
        # chat layer can decide whether to auto-retry vs. surface a
        # friendly message. Raw payload is preserved on the exception
        # for diagnostic logging.
        if not isinstance(response, dict) or "choices" not in response:
            classified, _is_err = _classify_lemonade_response(
                response if isinstance(response, dict) else {}, effective_model
            )
            if classified is not None:
                logger.warning(
                    "Lemonade error: type=%s payload=%r",
                    type(classified).__name__,
                    response,
                )
                raise classified
            # Truly unrecognised shape (no error envelope, no choices) —
            # last-resort generic.
            logger.warning("Unexpected Lemonade response: %r", response)
            raise LemonadeError(
                user_message=(
                    "The local LLM returned an unexpected response. "
                    "Try the message again."
                ),
                payload=response if isinstance(response, dict) else {"raw": response},
            )

        # Capture usage before the choice-shaping logic below discards the
        # raw response dict (#1891) — enriched with the decode-rate timing
        # llama.cpp reports alongside ``usage`` (absent from the OpenAI-shape
        # ``usage`` object itself) so downstream aggregation gets equal-or-
        # better fidelity than the polled ``/stats`` endpoint, with no extra
        # HTTP round-trip and no last-request race.
        usage = response.get("usage")
        if isinstance(usage, dict):
            self._capture_usage(usage, response.get("timings"))
        self._capture_context(response.get("x_lemonade_context"))

        if not response["choices"] or len(response["choices"]) == 0:
            raise ValueError("Empty choices in response from Lemonade Server")

        choice = response["choices"][0]
        message = choice.get("message", {})
        finish_reason = choice.get("finish_reason", "")
        self._last_finish_reason = finish_reason or None
        tool_calls = message.get("tool_calls")
        reasoning = message.get("reasoning_content") or None
        self._last_reasoning = reasoning

        if tool_calls:
            logger.debug(
                "tool_call_path=native model_id=%s tool_calling_flag=%s "
                "finish_reason=%s n_tool_calls=%d",
                effective_model,
                tool_capable,
                finish_reason,
                len(tool_calls),
            )
            # Some tool-calling models (e.g. Gemma-4-E4B) emit assistant text
            # alongside tool_calls in the same response. Surface that text in
            # the envelope so the agent loop can attach it to the assistant
            # message and not silently drop it. Per OpenAI spec, ``content``
            # may be null when only tool_calls are emitted — pass it through
            # unchanged so callers can distinguish "no content" from "empty
            # string content".
            tc_content = message.get("content")
            # Encode as JSON string so callers can keep treating responses as str.
            return json.dumps(
                {
                    _NATIVE_TC_KEY: tool_calls,
                    "finish_reason": finish_reason,
                    "content": tc_content,
                }
            )

        content = message.get("content") or ""
        if (
            not content
            and finish_reason == "stop"
            and reasoning
            and not self._backend.cloud_model_provider(effective_model)
        ):
            # Some llama.cpp builds route a completed answer into
            # ``reasoning_content``. A reply cut off by the token limit
            # (``finish_reason="length"``) is left empty on purpose — that text
            # is an unfinished thought, not an answer. A cloud provider's
            # reasoning is never the answer: parsed, it could run a tool.
            logger.warning(
                "Lemonade returned empty 'content' with finish_reason=stop; "
                "treating 'reasoning_content' as the answer (model=%s)",
                effective_model,
            )
            content = reasoning
            self._last_reasoning = None
        logger.debug(
            "tool_call_path=%s model_id=%s tool_calling_flag=%s finish_reason=%s",
            "plain_text",
            effective_model,
            tool_capable,
            finish_reason,
        )
        return content

    def embed(self, texts: list[str], **kwargs) -> list[list[float]]:
        response = self._backend.embeddings(texts, **kwargs)
        return [item["embedding"] for item in response["data"]]

    def vision(self, images: list[bytes], prompt: str, **kwargs) -> str:
        # Delegate to VLMClient
        from ..vlm_client import VLMClient

        vlm = VLMClient(
            base_url=self._backend.base_url, api_key=self._backend.given_api_key
        )
        return vlm.extract_from_image(images[0], prompt=prompt)

    def generate_image(self, prompt: str, **kwargs) -> dict:
        """Generate an image; see :meth:`LemonadeClient.generate_image`."""
        return self._backend.generate_image(prompt, **kwargs)

    def edit_image(self, image_path: str, prompt: str, **kwargs) -> dict:
        """Edit an image through the provider interface."""
        return self._backend.edit_image(image_path, prompt, **kwargs)

    def upscale_image(self, image_path: str, **kwargs) -> dict:
        """Upscale an image through the provider interface."""
        return self._backend.upscale_image(image_path, **kwargs)

    def transcribe_audio(
        self, audio_path: str, model: Optional[str] = None, **kwargs
    ) -> "Transcript":
        """Transcribe a 16 kHz mono WAV on this provider's Lemonade server.

        *model* defaults to ``DEFAULT_ASR_MODEL``; other keyword arguments go to
        :meth:`LemonadeASRClient.transcribe`.
        """
        from gaia.audio.lemonade_asr import DEFAULT_ASR_MODEL, LemonadeASRClient

        asr = LemonadeASRClient(
            base_url=self._backend.base_url,
            model=DEFAULT_ASR_MODEL if model is None else model,
            api_key=self._backend.api_key,
        )
        return asr.transcribe(audio_path, **kwargs)

    def create_image_variation(self, image_path: str, **kwargs) -> dict:
        """Vary a PNG; see :meth:`LemonadeClient.create_image_variation`."""
        return self._backend.create_image_variation(image_path, **kwargs)

    def get_performance_stats(self) -> dict:
        if self._backend.cloud_model_provider(self._last_model or DEFAULT_MODEL_NAME):
            # Server-global stats can belong to a concurrent local or cloud request.
            return self._own_stats(
                {
                    key: value
                    for key, value in (self._last_usage or {}).items()
                    if key != "tokens_per_second"
                }
            )
        # A non-streaming local call carries its own usage. /stats counts only
        # the uncached part of whichever request the server served last.
        if self._last_usage and not self._last_streamed:
            return self._own_stats(dict(self._last_usage))
        server = self._backend.get_stats() or {}
        if not self._last_usage:
            return server
        # A streamed call's counts come from its own usage chunk: with parallel
        # requests /stats may be another one. Its ttft and speed come from the
        # backend's timings on that chunk, which /stats reads them from too.
        # What the chunk lacked is borrowed from /stats only when its counts
        # are this request's.
        own = dict(self._last_usage)
        timing = self._last_server_timing or {}
        if "time_to_first_token" in timing:
            own["time_to_first_token"] = timing["time_to_first_token"]
        if not own.get("tokens_per_second") and timing.get("tokens_per_second"):
            own["tokens_per_second"] = timing["tokens_per_second"]
        if _stats_are_this_request(server, own, self._last_context):
            if (
                "time_to_first_token" not in own
                and server.get("time_to_first_token") is not None
            ):
                own["time_to_first_token"] = server["time_to_first_token"]
            if not own.get("tokens_per_second") and server.get("tokens_per_second"):
                own["tokens_per_second"] = server["tokens_per_second"]
            if "cached_tokens" not in own and "cache_tokens" in server:
                # /stats' input_tokens is the uncached part, read with cache_tokens.
                for key in ("cache_tokens", "input_tokens"):
                    if key in server:
                        own[key] = server[key]
        return self._own_stats(own)

    def _own_stats(self, stats: dict) -> dict:
        """This request's own *stats*, with Lemonade's context for it when sent."""
        if self._last_context:
            stats["context"] = dict(self._last_context)
            if (
                "cached_tokens" not in stats
                and "cached_prompt_tokens" in stats["context"]
            ):
                stats["cached_tokens"] = stats["context"]["cached_prompt_tokens"]
        return stats

    def _capture_context(self, context: Any) -> None:
        """Keep the counts of Lemonade's ``x_lemonade_context`` that are whole numbers."""
        if not isinstance(context, dict):
            return
        kept = {
            key: context[key]
            for key in _LEMONADE_CONTEXT_FIELDS
            if isinstance(context.get(key), int)
            and not isinstance(context.get(key), bool)
            and context[key] >= 0
        }
        if kept:
            self._last_context = kept

    def _capture_usage(self, usage: dict, timings: Optional[dict]) -> None:
        """Record one response's token accounting.

        Shared by the streamed and non-streamed paths so the two cannot report
        different shapes for the same turn.

        cached/reasoning ride the nested ``*_details`` objects and appear only
        when the backend actually sent them. A reported 0 is a measurement —
        the prompt was not served from a cache — so it is kept; a backend that
        said nothing leaves the key out rather than having a 0 invented for it.
        """
        if not isinstance(usage, dict):
            return
        captured = {
            "prompt_tokens": int(usage.get("prompt_tokens") or 0),
            "completion_tokens": int(usage.get("completion_tokens") or 0),
            "total_tokens": int(usage.get("total_tokens") or 0),
        }
        cached = usage.get("prompt_tokens_details")
        if isinstance(cached, dict) and cached.get("cached_tokens") is not None:
            captured["cached_tokens"] = int(cached["cached_tokens"])
        reasoning = _reasoning_tokens(usage)
        if reasoning is not None:
            captured["reasoning_tokens"] = reasoning
        captured["tokens_per_second"] = float(
            (timings or {}).get("predicted_per_second") or 0.0
        )
        self._last_usage = captured
        self._last_server_timing = _server_timing(usage, timings)
        perf_trace.note_server_timings(timings)

    def get_last_usage(self) -> Optional[dict]:
        """Token-usage dict from the most recent non-streaming ``chat()``
        call (#1891), or the usage a stream carried on its last chunk. ``None``
        when the server sent none."""
        return self._last_usage

    def get_last_reasoning(self) -> Optional[str]:
        return self._last_reasoning

    def get_last_finish_reason(self) -> Optional[str]:
        return self._last_finish_reason

    def get_last_ttft_seconds(self) -> Optional[float]:
        return self._last_ttft_seconds

    def get_last_retry_count(self) -> Optional[int]:
        """Retries the backend needed for the most recent request; a stream's
        count is final once it has been consumed."""
        count = getattr(self._backend, "last_request_retries", None)
        return count if isinstance(count, int) else None

    def load_model(self, model_name: str, **kwargs) -> None:
        self._backend.load_model(model_name, **kwargs)
        self._model = model_name

    def unload_model(self, model_name: Optional[str] = None) -> None:
        self._backend.unload_model(model_name)

    def ensure_model_loaded(self, model_name: str) -> None:
        """Load *model_name* as a request's own pre-flight would (same window,
        same lease), or do nothing when it is already resident."""
        # pylint: disable=protected-access
        self._backend._ensure_model_loaded(model_name)

    def _handle_stream(self, response, request_started: float) -> Iterator[str]:
        """Yield prose as it arrives; end with the tool_calls sentinel if any.

        A tool-calling turn is only recognisable once the stream is over — the
        model can emit reasoning, then prose, then decide to call a tool — so
        the fragments are accumulated alongside the text and the envelope is
        yielded last, byte-identical to what the non-streaming branch returns.
        """
        in_thinking = False
        thought = ""  # reasoning held back until a line is whole (see below)
        tool_calls: dict[int, dict] = {}
        next_progress = time.perf_counter()
        next_draft = next_progress
        next_reasoning_progress: Optional[float] = None
        finish_reason = ""
        usage_seen = False
        text_seen: list[str] = []
        reasoning_seen: list[str] = []
        ran_past_call = False
        # Writing speed: deltas counted as tokens, only where that is exact.
        speed_report = (
            self.writing_speed if counts_one_token_per_delta(self._last_model) else None
        )
        written = 0
        first_written: Optional[float] = None
        next_speed = 0.0

        def close_thinking():
            nonlocal in_thinking, thought
            out = _defang_think_tags(thought) + "</think>"
            in_thinking, thought = False, ""
            return out

        for chunk in _stalls_as_cut_offs(response):
            # The usage chunk arrives last and carries no choices. It is the
            # only token accounting a streamed turn gets — see the
            # stream_options request in lemonade_client.
            if chunk.get("usage"):
                usage_seen = True
                self._capture_usage(chunk["usage"], timings=chunk.get("timings"))
            # Lemonade puts it on the final choice chunk, ahead of the usage one.
            self._capture_context(chunk.get("x_lemonade_context"))
            if "choices" in chunk and chunk["choices"]:
                choice = chunk["choices"][0]
                finish_reason = choice.get("finish_reason") or finish_reason
                delta = choice.get("delta", {})
                if self._last_ttft_seconds is None and (
                    delta.get("content")
                    or delta.get("reasoning_content")
                    or delta.get("tool_calls")
                    or choice.get("text")
                ):
                    self._last_ttft_seconds = time.perf_counter() - request_started
                if delta.get("tool_calls"):
                    # A tool call's argument deltas aren't one token each.
                    speed_report = None
                elif speed_report is not None and (
                    delta.get("content") or delta.get("reasoning_content")
                ):
                    now = time.perf_counter()
                    if first_written is None:
                        first_written, next_speed = now, now + WRITING_SPEED_INTERVAL_S
                    else:
                        written += 1
                        if now >= next_speed:
                            speed_report(written, now - first_written)
                            next_speed = now + WRITING_SPEED_INTERVAL_S
                _accumulate_tool_calls(tool_calls, delta.get("tool_calls"))
                if (
                    self.max_tool_calls_per_reply
                    and len(tool_calls) > self.max_tool_calls_per_reply
                ):
                    # Distinct calls by index, as gaiacpp counts them. Cut the
                    # stream at once: nothing from a partial batch may run.
                    raise LemonadeToolCallFloodError(self.max_tool_calls_per_reply)
                # tool_calls stays empty when a frame holds only non-dict fragments.
                if (
                    delta.get("tool_calls")
                    and tool_calls
                    and self.tool_call_draft is not None
                    and time.perf_counter() >= next_draft
                ):
                    latest = tool_calls[max(tool_calls)]["function"]
                    self.tool_call_draft(latest["name"], latest["arguments"])
                    next_draft = time.perf_counter() + TOOL_CALL_DRAFT_INTERVAL_S
                if (
                    delta.get("tool_calls")
                    and self.tool_call_progress is not None
                    and time.perf_counter() >= next_progress
                ):
                    chars = sum(
                        len(tc["function"]["arguments"]) for tc in tool_calls.values()
                    )
                    if chars >= TOOL_CALL_PROGRESS_MIN_CHARS:
                        name = tool_calls[max(tool_calls)]["function"]["name"]
                        self.tool_call_progress(name, chars)
                        next_progress = (
                            time.perf_counter() + TOOL_CALL_PROGRESS_INTERVAL_S
                        )
                # Thinking models (e.g. Qwen3.5) stream reasoning in a
                # separate field. Wrap in <think> tags so the UI can display it
                # in a collapsible section. Read before content: a
                # non-streaming reply arrives as one delta carrying both.
                reasoning = delta.get("reasoning_content")
                if reasoning:
                    reasoning_seen.append(reasoning)
                    now = time.perf_counter()
                    if next_reasoning_progress is None:
                        next_reasoning_progress = now + REASONING_PROGRESS_INTERVAL_S
                    elif (
                        self.reasoning_progress is not None
                        and now >= next_reasoning_progress
                    ):
                        self.reasoning_progress(len("".join(reasoning_seen).split()))
                        next_reasoning_progress = now + REASONING_PROGRESS_INTERVAL_S
                    if not in_thinking:
                        yield "<think>"
                        in_thinking = True
                    # Released a line at a time, never a token at a time:
                    # every surface renders a thought as ONE replaced line,
                    # so per-token reasoning blanks the sentence before it
                    # and the status line reads as ". / just / `." churn.
                    # A tag has no newline, so no cut can split one. Only the
                    # new piece is searched: a long line stays linear.
                    cut = reasoning.rfind("\n")
                    if cut >= 0:
                        yield _defang_think_tags(thought + reasoning[: cut + 1])
                        thought = reasoning[cut + 1 :]
                    else:
                        thought += reasoning
                content = delta.get("content")
                if (
                    tool_calls
                    and (content or choice.get("text"))
                    and runs_on_npu(self._last_model)
                ):
                    # FastFlowLM does not stop at a tool call: what follows is an
                    # invented tool result, then an answer from it.
                    ran_past_call = True
                    finish_reason = finish_reason or "tool_calls"
                    break
                if content:
                    # Close thinking block before yielding actual content
                    if in_thinking:
                        yield close_thinking()
                    text_seen.append(content)
                    yield content
                elif not reasoning and "text" in choice:
                    text = choice["text"]
                    if text:
                        if in_thinking:
                            yield close_thinking()
                        text_seen.append(text)
                        yield text
        if ran_past_call:
            logger.warning(
                "%s kept writing after its tool call; stopped the stream there",
                self._last_model,
            )
            # On the NPU, the client reads out the rest: cutting FastFlowLM off restarts it.
            close = getattr(response, "close", None)
            if close is not None:
                close()
        self._last_reasoning = "".join(reasoning_seen) or None
        self._last_finish_reason = finish_reason or None
        if not finish_reason and not usage_seen:
            # Before the tool_calls envelope: a half-built call must never run.
            logger.warning(
                "Stream from %s ended with no finish_reason and no usage after "
                "%d text, %d reasoning and %d tool-call fragments",
                self._last_model,
                len(text_seen),
                len(reasoning_seen),
                len(tool_calls),
            )
            raise LemonadeStreamCutOffError()
        # Close any unclosed thinking block at end of stream
        if in_thinking:
            yield close_thinking()
        if tool_calls:
            # Same envelope as the non-streaming branch, including any assistant
            # text emitted alongside the calls — Gemma-4 does that routinely and
            # dropping it loses the model's own framing of why it called a tool.
            yield json.dumps(
                {
                    _NATIVE_TC_KEY: [tool_calls[i] for i in sorted(tool_calls)],
                    "finish_reason": finish_reason,
                    "content": "".join(text_seen) or None,
                }
            )
