# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Regression tests for the Lemonade error-classification split done in #1030.

Before #1030, ``_classify_lemonade_response`` lumped two distinct
failure modes into a single ``LemonadeNetworkError``:

* The Lemonade Server itself is unreachable (connection refused / DNS).
* Lemonade *is* reachable, but its libcurl call to its child
  llama-server timed out ("CURL error: Timeout was reached").

The user-facing remediation is very different — the second case means
the model is hung or warming up, not that the server is down — so we
now emit ``LemonadeUpstreamTimeoutError`` for the timeout flavour and
keep ``LemonadeNetworkError`` strictly for connectivity failures.

Both the provider-side classifier (response payload) and the UI-side
classifier (string match on raised exceptions) need to bucket the
timeout case correctly.
"""

from __future__ import annotations

import pytest

from gaia.llm.lemonade_client import (
    DEFAULT_MODEL_LOAD_TIMEOUT,
    LemonadeAuthError,
    LemonadeStatus,
    _cloud_request_error,
    resolve_ctx_size,
)
from gaia.llm.providers.lemonade import (
    LemonadeAuthRejectedError,
    LemonadeCloudAccountError,
    LemonadeModelNotFoundError,
    LemonadeModelNotLoadedError,
    LemonadeNetworkError,
    LemonadeUpstreamTimeoutError,
    _classify_lemonade_response,
)
from gaia.llm.surface_hints import surface_wording
from gaia.ui._chat_helpers import _classify_chat_exception

# ── Provider side: response-payload classification ──────────────────────


def test_curl_timeout_payload_routes_to_upstream_timeout() -> None:
    """Lemonade's "Timeout was reached" envelope → upstream-timeout, not network.

    This is the exact payload reported in #1030 when Gemma-4-E4B hung
    on its first PLANNING call against a freshly indexed PDF.
    """
    payload = {
        "error": {
            "type": "network_error",
            "message": "Network error: CURL error: Timeout was reached",
        }
    }
    err, is_err = _classify_lemonade_response(payload)
    assert is_err is True
    assert isinstance(err, LemonadeUpstreamTimeoutError)
    assert err.retryable is False, (
        "upstream timeout is intentionally non-retryable so the chat "
        "layer doesn't blind-retry against a hung backend"
    )


def test_operation_timeout_type_routes_to_upstream_timeout() -> None:
    """``type=operation_timeout`` (whether or not the message says so) is also a timeout."""
    payload = {
        "error": {
            "type": "operation_timeout",
            "message": "request exceeded internal deadline",
        }
    }
    err, _ = _classify_lemonade_response(payload)
    assert isinstance(err, LemonadeUpstreamTimeoutError)


def test_connection_refused_payload_routes_to_network_error() -> None:
    """True connectivity failure stays in the network bucket."""
    payload = {
        "error": {
            "type": "network_error",
            "message": "Network error: CURL error: Connection refused",
        }
    }
    err, _ = _classify_lemonade_response(payload)
    assert isinstance(err, LemonadeNetworkError)
    assert not isinstance(err, LemonadeUpstreamTimeoutError)


def test_could_not_resolve_host_routes_to_network_error() -> None:
    """DNS-style failures stay in the network bucket."""
    payload = {
        "error": {
            "type": "network_error",
            "message": "CURL error: Could not resolve host: localhost",
        }
    }
    err, _ = _classify_lemonade_response(payload)
    assert isinstance(err, LemonadeNetworkError)
    assert not isinstance(err, LemonadeUpstreamTimeoutError)


def test_upstream_timeout_user_message_is_actionable() -> None:
    """The user-facing message must give the user something concrete to do.

    "Couldn't reach the local LLM" was misleading in #1030 — the server
    was reachable; the model call timed out. The new message names
    concrete remediation steps that respect the project's "stick with
    Gemma, no smaller-model fallbacks" rule.
    """
    err = LemonadeUpstreamTimeoutError()
    msg = err.user_message
    assert "didn't respond in time" in msg or "did not respond" in msg.lower()
    # No silent fallback to a smaller model — must not appear in the remediation.
    assert "qwen3-0.6b" not in msg.lower()
    assert "smaller model" not in msg.lower()
    # The apps say what to do in the app; only the CLI names `gaia kill`.
    assert "close GAIA and open it again" in msg
    assert "gaia kill" not in msg
    assert "gaia kill" in surface_wording(msg, "cli")


# ── UI side: exception-string classification ────────────────────────────


def test_ui_classifier_routes_curl_timeout_string_to_upstream_timeout() -> None:
    """When AgentSDK re-raises with str(original) we classify by substring.

    Same split must hold here: "Timeout was reached" inside the error
    text must surface as the upstream-timeout type.
    """
    exc = RuntimeError(
        "Couldn't reach the local LLM. "
        "Network error: CURL error: Timeout was reached"
    )
    classified = _classify_chat_exception(exc)
    assert isinstance(classified, LemonadeUpstreamTimeoutError)


def test_ui_classifier_routes_connection_refused_to_network_error() -> None:
    exc = RuntimeError("network_error: Connection refused on http://localhost:13305")
    classified = _classify_chat_exception(exc)
    assert isinstance(classified, LemonadeNetworkError)
    assert not isinstance(classified, LemonadeUpstreamTimeoutError)


def test_ui_classifier_returns_none_for_unrelated_error() -> None:
    """Non-Lemonade exceptions stay None (no false positives)."""
    exc = ValueError("some unrelated programming error")
    assert _classify_chat_exception(exc) is None


# ── #2243: model-not-installed (HTTP 404) must surface the missing model ─


def test_ui_classifier_routes_model_not_found_404_and_names_model() -> None:
    """A Lemonade 404 for an uninstalled model → model-not-found, naming the model.

    This is the exact failure in #2243: an agent requested
    ``Qwen3.5-35B-A3B-GGUF`` on an ``npu``-profile box that never
    installed it. The classifier must (a) bucket it as *not-found* (not
    the retryable *not-loaded*) and (b) preserve the model id so the
    user learns which model to install.
    """
    exc = RuntimeError(
        "HTTP 404: Model 'Qwen3.5-35B-A3B-GGUF' was not found. "
        "Available models include: gemma4-it-e2b-FLM"
    )
    classified = _classify_chat_exception(exc)
    assert isinstance(classified, LemonadeModelNotFoundError)
    assert not isinstance(classified, LemonadeModelNotLoadedError)
    assert classified.retryable is False
    assert classified.model_id == "Qwen3.5-35B-A3B-GGUF"
    # The missing model id and a concrete remediation must both be surfaced.
    assert "Qwen3.5-35B-A3B-GGUF" in classified.user_message
    assert "Settings > Models > Setup" in surface_wording(
        classified.user_message, "agent_ui"
    )
    assert "gaia init" in surface_wording(classified.user_message, "cli")


def test_ui_classifier_model_not_found_type_without_quoted_name() -> None:
    """``model_not_found`` type still classifies even when no model name is quoted."""
    exc = RuntimeError(
        '{"error": {"code": "model_not_found", "message": "no such model"}}'
    )
    classified = _classify_chat_exception(exc)
    assert isinstance(classified, LemonadeModelNotFoundError)
    assert classified.model_id is None


def test_unrelated_not_found_error_is_not_a_missing_model() -> None:
    """A non-model 404 must not be mislabelled "model isn't installed"."""
    exc = RuntimeError("HTTP 404: File '/tmp/report.pdf' was not found.")
    assert _classify_chat_exception(exc) is None


def test_model_not_loaded_still_routes_to_not_loaded_not_found() -> None:
    """ "no model loaded" must stay the retryable not-loaded case, not 404 not-found."""
    exc = RuntimeError("model_not_loaded: no model loaded")
    classified = _classify_chat_exception(exc)
    assert isinstance(classified, LemonadeModelNotLoadedError)
    assert not isinstance(classified, LemonadeModelNotFoundError)


def test_agent_extract_surfaces_missing_model_id() -> None:
    """The agent loop surfaces the missing model id instead of a generic placeholder.

    Pins the #2243 fix end-to-end: a 404 raised through the agent loop
    must yield an actionable message naming the model — the old
    "Sorry, I ran into an unexpected problem" placeholder masked it.
    """
    from unittest.mock import MagicMock

    from gaia.agents.base.agent import Agent

    agent = MagicMock(spec=Agent)
    agent._extract_lemonade_user_message = Agent._extract_lemonade_user_message.__get__(
        agent
    )

    exc = RuntimeError("HTTP 404: Model 'Qwen3.5-35B-A3B-GGUF' was not found.")
    msg = agent._extract_lemonade_user_message(exc)
    assert msg is not None
    assert "Qwen3.5-35B-A3B-GGUF" in msg


def test_refused_cloud_account_is_not_retryable() -> None:
    """A suspended or over-limit account (Fireworks answers 412) never recovers
    on retry, so it must not be bucketed with transient failures."""
    for status in (402, 412):
        exc = RuntimeError(f"Error in send_messages: {_cloud_request_error(status)}")
        err = _classify_chat_exception(exc)
        assert isinstance(err, LemonadeCloudAccountError)
        assert err.retryable is False


def test_refusal_names_the_provider_and_where_to_add_funds() -> None:
    """The classifier keeps the provider-specific message instead of a generic one."""
    err = _classify_chat_exception(
        RuntimeError(
            f"Error in send_messages: {_cloud_request_error(412, 'fireworks')}"
        )
    )
    assert isinstance(err, LemonadeCloudAccountError)
    assert err.user_message.startswith("Fireworks AI refused the request")
    assert "https://fireworks.ai/account/billing" in err.user_message
    assert "local model" in err.user_message

    unknown = str(_cloud_request_error(402, "amd"))
    assert unknown.startswith("The amd provider refused the request")
    assert "billing console" in unknown and "https://" not in unknown


def test_agent_says_billing_not_try_again_for_a_refused_account() -> None:
    """Measured on a suspended account: the user was told "a temporary issue —
    try again in a moment", which no retry could fix."""
    from unittest.mock import MagicMock

    from gaia.agents.base.agent import Agent

    agent = MagicMock(spec=Agent)
    agent._extract_lemonade_user_message = Agent._extract_lemonade_user_message.__get__(
        agent
    )

    msg = agent._extract_lemonade_user_message(
        RuntimeError(str(_cloud_request_error(412)))
    )
    assert msg is not None
    assert "spending limit" in msg
    assert "temporary" not in msg


def test_rejected_key_is_not_retryable_and_keeps_its_remedy() -> None:
    """A cloud 401/403 means a bad key or no model access; no retry fixes it."""
    for status in (401, 403):
        exc = RuntimeError(f"Error in send_messages: {_cloud_request_error(status)}")
        err = _classify_chat_exception(exc)
        assert isinstance(err, LemonadeAuthRejectedError)
        assert err.retryable is False
        assert err.user_message.startswith(
            f"Cloud authentication or access was denied (HTTP {status})"
        )
        assert "/provider" in err.user_message
        assert err.user_message.endswith("verify LEMONADE_API_KEY.")


def test_agent_says_reconnect_not_try_again_for_a_rejected_key() -> None:
    """Measured on the AMD gateway with a bad key: the 401 remedy arrived
    prefixed with "This might be a temporary issue — try again in a moment"."""
    from unittest.mock import MagicMock

    from gaia.agents.base.agent import Agent

    agent = MagicMock(spec=Agent)
    agent._extract_lemonade_user_message = Agent._extract_lemonade_user_message.__get__(
        agent
    )

    try:
        raise RuntimeError("Error in send_messages") from _cloud_request_error(401)
    except RuntimeError as outer:
        msg = agent._extract_lemonade_user_message(outer)
    assert msg is not None
    assert "/provider" in msg
    assert "temporary" not in msg


@pytest.mark.parametrize(
    "message",
    [
        "Lemonade returned 401 Unauthorized for /chat/completions. "
        "Verify LEMONADE_API_KEY is correct (currently set).",
        # The streaming path, which the Agent UI and CLI take.
        "Lemonade rejected the API key (401 Unauthorized) on "
        "streaming chat completions. Verify LEMONADE_API_KEY is correct.",
        "Lemonade rejected the API key (401 Unauthorized) on "
        "streaming text completions. Verify LEMONADE_API_KEY is correct.",
    ],
)
def test_local_lemonade_401_names_the_api_key(message: str) -> None:
    # Typed, flattened to text, and chained under a wrapper: all three reach it.
    flattened = RuntimeError(f"Error in send_messages: {message}")
    try:
        raise RuntimeError("Error in send_messages") from LemonadeAuthError(message)
    except RuntimeError as outer:
        chained = outer
    for exc in (LemonadeAuthError(message), flattened, chained):
        err = _classify_chat_exception(exc)
        assert isinstance(err, LemonadeAuthRejectedError)
        assert err.retryable is False
        assert err.user_message == message


def test_rejected_key_headline_drops_a_wrapper_s_trailing_advice() -> None:
    err = _classify_chat_exception(
        RuntimeError(
            "Failed to load model 'Gemma-4-E4B-it-GGUF': Lemonade returned 401 "
            "Unauthorized. Verify LEMONADE_API_KEY is correct (currently set). "
            "Check that the model is available and the Lemonade server has "
            "enough memory."
        )
    )
    assert isinstance(err, LemonadeAuthRejectedError)
    assert err.user_message == (
        "Lemonade returned 401 Unauthorized. "
        "Verify LEMONADE_API_KEY is correct (currently set)."
    )


# ── Agent loop: typed-message surfacing (no generic "try again" wrapper) ─


def test_agent_extract_lemonade_user_message_typed_direct() -> None:
    """The agent loop must surface the typed message when the exception IS typed.

    Pre-#1030, the generic 'Sorry, I ran into an unexpected problem.
    This might be a temporary issue — try again in a moment.' wrapper
    clobbered the actionable remediation for non-retryable errors like
    :class:`LemonadeUpstreamTimeoutError`. Now ``_extract_lemonade_user_message``
    pulls the typed ``user_message`` so the user sees the real guidance.
    """
    from unittest.mock import MagicMock

    from gaia.agents.base.agent import Agent

    agent = MagicMock(spec=Agent)
    agent._extract_lemonade_user_message = Agent._extract_lemonade_user_message.__get__(
        agent
    )

    exc = LemonadeUpstreamTimeoutError()
    msg = agent._extract_lemonade_user_message(exc)
    assert msg is not None
    assert "didn't respond in time" in msg
    assert "close GAIA and open it again" in msg


def test_agent_extract_lemonade_user_message_typed_in_cause_chain() -> None:
    """Walks the cause chain — AgentSDK often re-raises with a wrapper.

    The typed Lemonade error usually sits on ``__cause__`` after AgentSDK
    converts it to a friendlier ``RuntimeError``. The walker must find it.
    """
    from unittest.mock import MagicMock

    from gaia.agents.base.agent import Agent

    agent = MagicMock(spec=Agent)
    agent._extract_lemonade_user_message = Agent._extract_lemonade_user_message.__get__(
        agent
    )

    inner = LemonadeUpstreamTimeoutError()
    try:
        raise RuntimeError("wrapped") from inner
    except RuntimeError as outer:
        msg = agent._extract_lemonade_user_message(outer)
    assert msg is not None
    assert "didn't respond in time" in msg


def test_agent_extract_lemonade_user_message_string_fallback() -> None:
    """When the typed class is lost (just a string), fall back to substring match.

    AgentSDK sometimes re-raises a plain ``Exception`` with the original
    user_message as text. The helper must still recognise the timeout
    pattern via :func:`_classify_chat_exception`.
    """
    from unittest.mock import MagicMock

    from gaia.agents.base.agent import Agent

    agent = MagicMock(spec=Agent)
    agent._extract_lemonade_user_message = Agent._extract_lemonade_user_message.__get__(
        agent
    )

    exc = RuntimeError(
        "Network error: CURL error: Timeout was reached on http://localhost:13305"
    )
    msg = agent._extract_lemonade_user_message(exc)
    assert msg is not None
    assert "didn't respond in time" in msg


def test_agent_extract_lemonade_user_message_returns_none_for_unrelated() -> None:
    """No false positives on unrelated exceptions — caller falls through to generic."""
    from unittest.mock import MagicMock

    from gaia.agents.base.agent import Agent

    agent = MagicMock(spec=Agent)
    agent._extract_lemonade_user_message = Agent._extract_lemonade_user_message.__get__(
        agent
    )

    exc = ValueError("some unrelated programming error")
    msg = agent._extract_lemonade_user_message(exc)
    assert msg is None


def test_agent_extract_lemonade_user_message_handles_cause_cycle() -> None:
    """A pathological cause-chain cycle must not deadlock the walker.

    The helper builds a ``seen`` set keyed by ``id(exc)`` while walking
    ``__cause__`` / ``__context__``. Without it a cycle like
    ``a.__cause__ = b; b.__cause__ = a`` would loop forever. This test
    pins the protection so we never re-introduce the bug.
    """
    from unittest.mock import MagicMock

    from gaia.agents.base.agent import Agent

    agent = MagicMock(spec=Agent)
    agent._extract_lemonade_user_message = Agent._extract_lemonade_user_message.__get__(
        agent
    )

    a = RuntimeError("a")
    b = RuntimeError("b")
    # Build the cycle via __cause__. Both attributes are settable.
    a.__cause__ = b
    b.__cause__ = a

    # Must terminate; neither exception is a LemonadeError so the direct
    # walk returns nothing and the string fallback also won't fire.
    msg = agent._extract_lemonade_user_message(a)
    assert msg is None


def test_agent_extract_lemonade_user_message_typed_in_cycle() -> None:
    """Cycle protection still finds a typed error before terminating.

    Even when a cause-chain cycle exists, if a typed Lemonade error sits
    on the cycle the walker must find and return its message rather than
    looping or returning None.
    """
    from unittest.mock import MagicMock

    from gaia.agents.base.agent import Agent

    agent = MagicMock(spec=Agent)
    agent._extract_lemonade_user_message = Agent._extract_lemonade_user_message.__get__(
        agent
    )

    typed = LemonadeUpstreamTimeoutError()
    wrapper = RuntimeError("wrapper")
    # Cause-chain cycle: wrapper -> typed -> wrapper.
    wrapper.__cause__ = typed
    typed.__cause__ = wrapper

    msg = agent._extract_lemonade_user_message(wrapper)
    assert msg is not None
    assert "didn't respond in time" in msg


# ── #1294: corrupt-download classification must not over-match ───────────
#
# ``LemonadeClient._is_corrupt_download_error`` used to treat the GENERIC
# string ``"llama-server failed to start"`` as proof of a corrupt/incomplete
# download. Lemonade raises that string for many non-corruption failures
# (resource limits, ctx_size issues, GPU/backend startup, port conflicts).
# Misclassifying routed an ordinary load failure into the delete +
# re-download path (the default model is ~25GB) and dead-ended first-boot.
#
# The fix: keep the five SPECIFIC corruption phrases unconditional, but only
# treat ``llama-server failed to start`` as corruption when one of those
# specific phrases is ALSO present (corroboration). A bare load failure must
# classify as NOT corrupt and surface as an actionable error.

import time
from unittest.mock import patch

from gaia.llm.lemonade_client import (
    DEFAULT_MODEL_LOAD_RETRIES,
    MODEL_LOAD_RETRY_BACKOFF,
    LemonadeClient,
    LemonadeClientError,
    ModelDownloadCancelledError,
)

# The five legitimate corruption signals — each must keep returning True.
_SPECIFIC_CORRUPTION_PHRASES = [
    "download validation failed",
    "files are incomplete",
    "files are missing",
    "incomplete or missing",
    "corrupted download",
]


def _client() -> LemonadeClient:
    """Construct a client without touching the network.

    ``__init__`` only parses host/port and resolves the API key from env;
    it issues no HTTP, so this is safe in a unit test.
    """
    return LemonadeClient(host="localhost", port=13305)


@pytest.mark.parametrize("phrase", _SPECIFIC_CORRUPTION_PHRASES)
def test_specific_corruption_phrase_is_corrupt(phrase: str) -> None:
    """Each of the five specific corruption signals classifies as corrupt (no regression)."""
    client = _client()
    message = f"Failed to load model: {phrase} for Qwen3-Coder-30B-GGUF"
    assert client._is_corrupt_download_error(message) is True


@pytest.mark.parametrize("phrase", _SPECIFIC_CORRUPTION_PHRASES)
def test_specific_corruption_phrase_is_case_insensitive(phrase: str) -> None:
    """Classification is case-insensitive (Lemonade casing is not guaranteed)."""
    client = _client()
    assert client._is_corrupt_download_error(phrase.upper()) is True


def test_bare_llama_server_failed_is_not_corrupt() -> None:
    """A bare ``llama-server failed to start`` is NOT corruption (the #1294 bug)."""
    client = _client()
    message = (
        "Failed to load model Qwen3-Coder-30B-A3B-Instruct-GGUF: "
        "llama-server failed to start"
    )
    assert client._is_corrupt_download_error(message) is False


def test_real_world_model_load_error_payload_is_not_corrupt() -> None:
    """The exact structured payload from the bug report classifies as NOT corrupt.

    ``code``/``type`` is ``model_load_error`` — a generic load failure, not a
    corruption signal — so it must not enter the delete + re-download path.
    """
    client = _client()
    payload = {
        "error": {
            "code": "model_load_error",
            "type": "model_load_error",
            "message": (
                "Failed to load model Qwen3-Coder-30B-A3B-Instruct-GGUF: "
                "llama-server failed to start"
            ),
        }
    }
    assert client._is_corrupt_download_error(payload) is False


@pytest.mark.parametrize("phrase", _SPECIFIC_CORRUPTION_PHRASES)
def test_llama_server_failed_with_corruption_phrase_is_corrupt(phrase: str) -> None:
    """``llama-server failed to start`` PLUS a specific corruption phrase IS corrupt.

    When Lemonade corroborates the startup failure with a real corruption
    signal, the repair path is the correct response.
    """
    client = _client()
    message = f"llama-server failed to start: {phrase}"
    assert client._is_corrupt_download_error(message) is True


def test_unrelated_load_failure_is_not_corrupt() -> None:
    """An unrelated load failure (e.g. ctx/resource) is not corruption."""
    client = _client()
    message = "llama-server failed to start: out of memory allocating KV cache"
    assert client._is_corrupt_download_error(message) is False


class TestLoadModelCorruptRouting:
    """`load_model` must route bare load failures away from the repair path."""

    def test_bare_load_failure_does_not_redownload_and_raises_actionable(self) -> None:
        """Issue #1294 AC#3: a bare ``llama-server failed to start`` load failure
        raises an actionable ``LemonadeClientError`` WITHOUT deleting or
        re-downloading the model.
        """
        client = _client()

        send_error = LemonadeClientError(
            "Failed to load model Qwen3-Coder-30B-A3B-Instruct-GGUF: "
            "llama-server failed to start"
        )

        # Swap only lemonade_client's ``time`` binding: patching ``time.sleep``
        # also catches the log-file lock's poll on this same thread.
        backoffs = []

        class _ClientTime:
            def __getattr__(self, name):
                return getattr(time, name)

            @staticmethod
            def sleep(seconds):
                backoffs.append(seconds)

        def _fail_load(*_args, **_kwargs):
            # Another module sleeping on this thread (the log lock) isn't a backoff.
            time.sleep(0)
            raise send_error

        with (
            patch.object(client, "_send_request", side_effect=_fail_load),
            patch.object(client, "delete_model") as mock_delete,
            patch.object(client, "pull_model_stream") as mock_pull,
            patch("gaia.llm.lemonade_client.time", _ClientTime()),
        ):
            with pytest.raises(LemonadeClientError) as exc_info:
                client.load_model(
                    "Qwen3-Coder-30B-A3B-Instruct-GGUF", auto_download=True
                )

        # The destructive repair path must NOT have been touched.
        mock_delete.assert_not_called()
        mock_pull.assert_not_called()

        # It backed off on the escalating schedule before giving up.
        assert backoffs == [
            MODEL_LOAD_RETRY_BACKOFF * n
            for n in range(1, DEFAULT_MODEL_LOAD_RETRIES + 1)
        ]

        # Error must name what failed so the user can act on it.
        assert "Qwen3-Coder-30B-A3B-Instruct-GGUF" in str(exc_info.value)
        assert "llama-server failed to start" in str(exc_info.value)

    def test_specific_corruption_enters_repair_path(self) -> None:
        """Issue #1294 AC#4: a SPECIFIC corruption error DOES enter the repair
        flow (resume via ``pull_model_stream``) and reloads on success.
        """
        client = _client()

        corrupt_error = LemonadeClientError(
            "Failed to load model Qwen3-Coder-30B-A3B-Instruct-GGUF: "
            "download validation failed - files are incomplete"
        )

        # First _send_request (initial load) raises corruption; the second
        # (post-resume reload) succeeds.
        send_results = [corrupt_error, {"status": "loaded"}]

        def fake_send(*_args, **_kwargs):
            result = send_results.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

        # Resume succeeds in one streamed "complete" event.
        def fake_pull(*_args, **_kwargs):
            yield {"event": "complete"}

        with (
            patch.object(client, "_send_request", side_effect=fake_send),
            patch.object(client, "delete_model") as mock_delete,
            patch.object(
                client, "pull_model_stream", side_effect=fake_pull
            ) as mock_pull,
            patch(
                "gaia.llm.lemonade_client._prompt_user_for_repair", return_value=True
            ),
        ):
            response = client.load_model(
                "Qwen3-Coder-30B-A3B-Instruct-GGUF", auto_download=False
            )

        # Repair path ran: resume (pull) was attempted; reload succeeded.
        mock_pull.assert_called_once()
        assert response == {"status": "loaded"}
        # Resume succeeded, so we never escalated to delete.
        mock_delete.assert_not_called()

    def test_user_declining_repair_raises_cancelled(self) -> None:
        """When corruption is detected but the user declines repair, we raise
        ``ModelDownloadCancelledError`` — we must NOT silently fall through to
        a non-corrupt re-raise or proceed to delete/re-download.
        """
        client = _client()

        corrupt_error = LemonadeClientError(
            "Failed to load model Qwen3-Coder-30B-A3B-Instruct-GGUF: "
            "corrupted download detected"
        )

        with (
            patch.object(client, "_send_request", side_effect=corrupt_error),
            patch.object(client, "delete_model") as mock_delete,
            patch.object(client, "pull_model_stream") as mock_pull,
            patch(
                "gaia.llm.lemonade_client._prompt_user_for_repair", return_value=False
            ),
        ):
            with pytest.raises(ModelDownloadCancelledError):
                client.load_model(
                    "Qwen3-Coder-30B-A3B-Instruct-GGUF", auto_download=False
                )

        mock_delete.assert_not_called()
        mock_pull.assert_not_called()


# ── #2513: context-overflow classification must work across backends ────
#
# The agent's trim-and-retry recovery only engages when this classifier
# returns True. Before #2513 the check was three llama.cpp-only substrings
# duplicated at both agent.py call sites (streaming and non-streaming), so
# FastFlowLM's "Max length reached!" (the NPU backend) matched neither copy
# and the recovery silently never ran.

from unittest.mock import MagicMock

import responses as _responses

from gaia.llm.lemonade_client import is_context_overflow_error

# Verbatim payload from issue #2513, measured live on an NPU/FastFlowLM box.
_FLM_OVERFLOW_JSON = (
    '{"error":{"code":400,"details":{"backend":"FastFlowLM",'
    '"response":{"error":{"code":400,"message":"Max length reached!",'
    '"type":"model_error"}}},"message":"Max length reached!",'
    '"status_code":400,"type":"model_error"}}'
)
_FLM_OVERFLOW_TEXT = f"Error in chat completions (status 400): {_FLM_OVERFLOW_JSON}"


def test_flm_overflow_payload_classifies_as_overflow() -> None:
    """The exact FastFlowLM 400 from #2513 must classify as overflow."""
    assert is_context_overflow_error(_FLM_OVERFLOW_TEXT) is True


def test_flm_overflow_payload_is_case_insensitive() -> None:
    assert is_context_overflow_error(_FLM_OVERFLOW_TEXT.upper()) is True


@pytest.mark.parametrize(
    "phrase",
    [
        "exceed_context_size",
        "exceeds the available context size",
        "got too long",
    ],
)
def test_existing_llamacpp_phrasings_still_classify(phrase: str) -> None:
    """No regression: the three original llama.cpp phrasings still match
    when they arrive as plain (non-JSON) error text, same as before #2513.
    """
    text = f"Error in chat completions (status 400): request {phrase} for model X"
    assert is_context_overflow_error(text) is True


def test_llamacpp_json_envelope_still_classifies() -> None:
    """The structured llama.cpp envelope shape also classifies via the
    JSON-aware extraction path, not just the raw-text fallback."""
    text = (
        "Error in chat completions (status 400): "
        '{"error": {"type": "exceed_context_size", '
        '"message": "request (42000 tokens) exceeds the available '
        'context size (4096 tokens)", "n_ctx": 4096}}'
    )
    assert is_context_overflow_error(text) is True


def test_unrelated_400_does_not_classify_as_overflow() -> None:
    """A malformed-request 400 must keep its current (non-overflow) behaviour."""
    text = (
        "Error in chat completions (status 400): "
        '{"error": {"code": 400, "message": "Invalid request: '
        '\'messages\' field is required", "type": "invalid_request_error"}}'
    )
    assert is_context_overflow_error(text) is False


def test_structure_first_ignores_phrase_outside_json_envelope() -> None:
    """A phrase appearing only OUTSIDE the parsed JSON message must not
    produce a false positive -- structure wins over a naive whole-text scan.
    """
    text = (
        'user note: "the wait got too long" '
        '{"error": {"message": "Invalid parameter: temperature out of range", '
        '"type": "invalid_request_error"}}'
    )
    assert is_context_overflow_error(text) is False


def test_empty_text_does_not_classify() -> None:
    assert is_context_overflow_error("") is False


def test_non_json_text_falls_back_to_raw_scan() -> None:
    """Plain-text (non-JSON) backend errors still match via the fallback."""
    assert is_context_overflow_error("the model said max length reached") is True


# ── #2513: auto-download retry must not blindly repeat non-model errors ──
#
# ``_execute_with_auto_download`` used to retry ANY error unconditionally
# before even checking what it was -- doubling every failure, context
# overflow included. The issue measured this as two identical 400s with
# identical body sizes per turn.


class TestExecuteWithAutoDownloadNarrowing:
    """Only the missing-model condition this helper exists for gets a retry."""

    def test_context_overflow_error_is_not_retried(self) -> None:
        client = _client()
        api_call = MagicMock()
        error = LemonadeClientError(_FLM_OVERFLOW_TEXT)

        with patch.object(client, "load_model") as mock_load:
            with pytest.raises(LemonadeClientError) as exc_info:
                client._execute_with_auto_download(
                    api_call, "gemma4-it-e2b-FLM", True, error=error
                )

        # The SAME error is re-raised -- not a fresh one from a retry.
        assert exc_info.value is error
        api_call.assert_not_called()
        mock_load.assert_not_called()

    def test_missing_model_error_is_still_retried(self) -> None:
        client = _client()
        api_call = MagicMock(return_value={"choices": [{"message": {"content": "ok"}}]})
        error = LemonadeClientError("model not loaded")

        with patch.object(client, "_ensure_model_loaded") as mock_ensure:
            result = client._execute_with_auto_download(
                api_call, "gemma4-it-e2b-FLM", True, error=error
            )

        assert result == {"choices": [{"message": {"content": "ok"}}]}
        # force=True: the request already failed, so a "still loaded" status
        # would make this recovery a no-op (#4292 follow-up).
        mock_ensure.assert_called_once_with(
            "gemma4-it-e2b-FLM", auto_download=True, force=True
        )
        api_call.assert_called_once()

    def test_auto_download_disabled_re_raises_even_for_missing_model(self) -> None:
        """``auto_download=False`` must still skip the retry -- the flag is
        an explicit opt-out, not just a hint."""
        client = _client()
        api_call = MagicMock()
        error = LemonadeClientError("model not loaded")

        with patch.object(client, "load_model") as mock_load:
            with pytest.raises(LemonadeClientError):
                client._execute_with_auto_download(
                    api_call, "gemma4-it-e2b-FLM", False, error=error
                )

        api_call.assert_not_called()
        mock_load.assert_not_called()

    @_responses.activate
    def test_context_overflow_produces_exactly_one_http_request(self) -> None:
        """End-to-end through ``chat_completions()``: a context-overflow 400
        must not double the HTTP request -- #2513's measured symptom was
        two identical 400s with identical body sizes per failure.
        """
        _responses.add(
            _responses.POST,
            "http://localhost:13305/api/v1/chat/completions",
            body=_FLM_OVERFLOW_JSON,
            status=400,
        )
        client = _client()
        with (
            patch.object(client, "_ensure_model_loaded"),
            patch.object(client, "load_model") as mock_load,
        ):
            with pytest.raises(LemonadeClientError):
                client.chat_completions(
                    model="gemma4-it-e2b-FLM",
                    messages=[{"role": "user", "content": "hi"}],
                )
        assert len(_responses.calls) == 1, (
            "context-overflow 400 must not be retried -- "
            f"saw {len(_responses.calls)} HTTP request(s)"
        )
        mock_load.assert_not_called()

    @_responses.activate
    def test_missing_model_still_retries_over_http(self) -> None:
        """A genuine missing-model 400 still triggers the auto-download
        load + one retried HTTP request (unchanged behaviour)."""
        _responses.add(
            _responses.POST,
            "http://localhost:13305/api/v1/chat/completions",
            json={"error": {"message": "model not loaded", "type": "model_not_loaded"}},
            status=400,
        )
        _responses.add(
            _responses.POST,
            "http://localhost:13305/api/v1/chat/completions",
            json={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]},
            status=200,
        )
        client = _client()
        with patch.object(client, "_ensure_model_loaded") as mock_ensure:
            result = client.chat_completions(
                model="gemma4-it-e2b-FLM",
                messages=[{"role": "user", "content": "hi"}],
            )
        assert result["choices"][0]["message"]["content"] == "ok"
        assert len(_responses.calls) == 2
        # Once for the pre-flight, once for the missing-model recovery.
        assert mock_ensure.call_count == 2


# ── #4292: the auto-download retry must load at GAIA's ctx, not Lemonade's ──


def _cold_server(client: LemonadeClient):
    """Patch the status probes to report an empty server, with no HTTP."""
    return (
        patch.object(client, "get_status", return_value=LemonadeStatus(running=True)),
        patch.object(client, "list_models", return_value={"data": []}),
    )


class TestAutoDownloadLoadsAtResolvedCtx:
    """A first-run auto-download must not load at Lemonade's default ctx and
    then cold-reload on the next request."""

    def test_missing_model_loads_at_resolved_ctx(self, monkeypatch) -> None:
        monkeypatch.delenv("GAIA_CTX_SIZE", raising=False)
        model = "Gemma-4-E4B-it-GGUF"
        client = _client()
        api_call = MagicMock(return_value={"ok": True})
        status_patch, list_patch = _cold_server(client)

        with status_patch, list_patch, patch.object(client, "load_model") as load:
            result = client._execute_with_auto_download(
                api_call, model, True, error=LemonadeClientError("model not found")
            )

        assert result == {"ok": True}
        load.assert_called_once()
        assert load.call_args.kwargs["ctx_size"] == resolve_ctx_size(model=model)
        # A multi-GB cold load gets the standard load budget, not 60 s.
        assert (
            load.call_args.kwargs.get("timeout", DEFAULT_MODEL_LOAD_TIMEOUT)
            == DEFAULT_MODEL_LOAD_TIMEOUT
        )
        api_call.assert_called_once()

    def test_missing_model_honours_client_ctx_pin(self) -> None:
        pin = 12288
        model = "Gemma-4-E4B-it-GGUF"
        client = LemonadeClient(host="localhost", port=13305, ctx_size_override=pin)
        api_call = MagicMock(return_value={"ok": True})
        status_patch, _ = _cold_server(client)

        with (
            status_patch,
            patch.object(client, "unload_model"),
            patch.object(
                client,
                "_wait_model_state",
                side_effect=[None, {"recipe_options": {"ctx_size": pin}}],
            ),
            patch.object(client, "load_model") as load,
        ):
            client._execute_with_auto_download(
                api_call, model, True, error=LemonadeClientError("model not found")
            )

        load.assert_called_once()
        assert load.call_args.kwargs["ctx_size"] == pin

    def test_stale_loaded_status_still_reloads(self, monkeypatch) -> None:
        """#4292 follow-up: the recovery must not trust a "still loaded" /health.

        The caller only reaches this path because its request just failed
        against that supposedly-resident model — the classic shape being a
        health entry whose llama-server child is gone. Short-circuiting on the
        status probe would make the recovery a guaranteed no-op and replay the
        identical failing request, the #2513 behaviour this helper exists to
        prevent.
        """
        monkeypatch.delenv("GAIA_CTX_SIZE", raising=False)
        model = "Gemma-4-E4B-it-GGUF"
        client = _client()
        api_call = MagicMock(return_value={"ok": True})

        warm = LemonadeStatus(
            running=True,
            loaded_models=[
                {
                    "id": model,
                    "recipe_options": {"ctx_size": resolve_ctx_size(model=model)},
                }
            ],
        )

        with (
            patch.object(client, "get_status", return_value=warm),
            patch.object(client, "list_models", return_value={"data": []}),
            patch.object(client, "load_model") as load,
        ):
            result = client._execute_with_auto_download(
                api_call, model, True, error=LemonadeClientError("model not found")
            )

        assert result == {"ok": True}
        load.assert_called_once()
        assert load.call_args.kwargs["ctx_size"] == resolve_ctx_size(model=model)
        api_call.assert_called_once()

    def test_preflight_still_short_circuits_on_a_warm_server(self) -> None:
        """``force`` is scoped to the recovery — the normal pre-flight path
        must keep skipping a redundant /load when the model really is there."""
        model = "Gemma-4-E4B-it-GGUF"
        client = _client()
        warm = LemonadeStatus(
            running=True,
            loaded_models=[
                {
                    "id": model,
                    "recipe_options": {"ctx_size": resolve_ctx_size(model=model)},
                }
            ],
        )

        with (
            patch.object(client, "get_status", return_value=warm),
            patch.object(client, "list_models", return_value={"data": []}),
            patch.object(client, "load_model") as load,
        ):
            client._ensure_model_loaded(model, auto_download=True)

        load.assert_not_called()


# ── #4213: Windows refusals and connect timeouts mean "server unreachable" ──

import requests
from urllib3.connection import HTTPConnection
from urllib3.connectionpool import HTTPConnectionPool
from urllib3.exceptions import (
    ConnectTimeoutError,
    MaxRetryError,
    NewConnectionError,
    ReadTimeoutError,
)

from gaia.llm.providers.lemonade import (
    CONNECTION_FAILURE_RE,
    classify_lemonade_exception,
)

_POOL = HTTPConnectionPool("localhost", 13305)
_CONN = HTTPConnection("localhost", 13305)
_URL = "/api/v1/chat/completions"
_WINDOWS_REFUSED = (
    "[WinError 10061] No connection could be made because the target machine "
    "actively refused it"
)


def _refused(os_error: str) -> requests.exceptions.ConnectionError:
    """What ``requests`` raises when nothing is listening on the port."""
    reason = NewConnectionError(
        _CONN, f"Failed to establish a new connection: {os_error}"
    )
    return requests.exceptions.ConnectionError(MaxRetryError(_POOL, _URL, reason))


@pytest.mark.parametrize(
    "exc",
    [
        _refused(_WINDOWS_REFUSED),
        _refused("[Errno 61] Connection refused"),
        _refused("[Errno 111] Connection refused"),
        # The bare OS error, as it reads once a wrapper keeps only str(exc).
        RuntimeError(_WINDOWS_REFUSED),
        requests.exceptions.ConnectTimeout(
            MaxRetryError(
                _POOL,
                _URL,
                ConnectTimeoutError(
                    _CONN, "Connection to remote timed out. (connect timeout=5)"
                ),
            )
        ),
        # The bare inner message, as it reads once a wrapper keeps only
        # str(exc). urllib3 puts the host BETWEEN "Connection" and "timed
        # out", so the wrapped case above matches on "max retries exceeded"
        # alone and cannot prove the connect-timeout wording is recognised.
        RuntimeError("Connection to remote timed out. (connect timeout=5)"),
    ],
    ids=[
        "windows",
        "macos",
        "linux",
        "windows-bare",
        "connect-timeout",
        "connect-timeout-bare",
    ],
)
def test_unreachable_server_classifies_as_network_error(exc: Exception) -> None:
    classified = classify_lemonade_exception(exc)
    assert isinstance(classified, LemonadeNetworkError)
    assert not isinstance(classified, LemonadeUpstreamTimeoutError)


def test_read_timeout_still_classifies_as_upstream_timeout() -> None:
    """A slow model on a live server is not "server down" (#1030)."""
    exc = requests.exceptions.ReadTimeout(
        ReadTimeoutError(_POOL, _URL, "Read timed out. (read timeout=600)")
    )
    assert isinstance(classify_lemonade_exception(exc), LemonadeUpstreamTimeoutError)


def test_read_timeout_wrapped_in_max_retries_is_still_upstream_timeout() -> None:
    """ "max retries exceeded" must not turn a slow model into a dead server.

    A pool with read retries on wraps a read timeout in ``MaxRetryError``,
    whose wording is in the connection-failure set. Bytes were exchanged, so
    the server is by definition reachable — getting this backwards marks the
    error retryable and sends the chat layer's retry back at a hung backend
    (#1030).
    """
    exc = requests.exceptions.ConnectionError(
        MaxRetryError(
            _POOL,
            _URL,
            ReadTimeoutError(_POOL, _URL, "Read timed out. (read timeout=600)"),
        )
    )
    classified = classify_lemonade_exception(exc)
    assert isinstance(classified, LemonadeUpstreamTimeoutError)
    assert not classified.retryable


def test_read_timeout_payload_is_not_reported_as_unreachable() -> None:
    """The same guard on the response-payload classifier."""
    payload = {
        "error": {
            "type": "backend_error",
            "message": (
                "Max retries exceeded with url: /v1/chat/completions "
                '(Caused by ReadTimeoutError("Read timed out."))'
            ),
        }
    }
    err, recognised = _classify_lemonade_response(payload)
    assert recognised
    assert isinstance(err, LemonadeUpstreamTimeoutError)
    assert not isinstance(err, LemonadeNetworkError)


def test_windows_refusal_payload_classifies_as_network_error() -> None:
    payload = {"error": {"type": "backend_error", "message": _WINDOWS_REFUSED}}
    err, recognised = _classify_lemonade_response(payload)
    assert recognised
    assert isinstance(err, LemonadeNetworkError)
    assert not isinstance(err, LemonadeUpstreamTimeoutError)


def test_agent_loop_shares_the_connection_pattern() -> None:
    from gaia.agents.base.agent import Agent

    assert Agent._LOOP_CONNECTION_RE is CONNECTION_FAILURE_RE


# ---------------------------------------------------------------------------
# A 401 from the model server's own key check is not a cloud auth failure
# ---------------------------------------------------------------------------


def test_the_servers_own_key_refusal_is_told_apart_from_a_providers():
    from gaia.llm.lemonade_client import _own_key_refused

    # Lemonade's own check: a bare string, before or after the SDK unwraps it.
    assert _own_key_refused({"error": "Invalid or missing API key"})
    assert _own_key_refused("Invalid or missing API key")
    # A provider's 401 that Lemonade forwards is a structured envelope.
    assert not _own_key_refused(
        {"error": {"message": "unauthorized", "details": {"status_code": 401}}}
    )
    assert not _own_key_refused(None)
