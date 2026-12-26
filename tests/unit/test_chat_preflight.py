# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Unit tests for _maybe_load_expected_model pre-flight check in _chat_helpers.py.

LemonadeManager, LemonadeClient, and httpx are imported lazily (inside the
try-block) so patches must target their source modules, not _chat_helpers.
"""

import threading
from unittest.mock import MagicMock, patch

import httpx
import pytest
import requests
import urllib3

from gaia.ui._chat_helpers import _maybe_load_expected_model
from gaia.ui.error_wording import looks_like_raw_exception

# ---------------------------------------------------------------------------
# Patch targets
# ---------------------------------------------------------------------------
_HTTPX_GET = "httpx.get"
_LEMONADE_MANAGER = "gaia.llm.lemonade_manager.LemonadeManager"
_LEMONADE_CLIENT = "gaia.llm.lemonade_client.LemonadeClient"
_BASE_URL = "http://localhost:13305/api/v1"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _sse():
    """An SSE handler stand-in whose turn has not been stopped."""
    sse = MagicMock()
    sse.cancelled = threading.Event()
    return sse


def _health_ok(all_models):
    """Mock httpx.Response for a 200 /health reply."""
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = 200
    resp.json.return_value = {"all_models_loaded": all_models, "model_loaded": None}
    return resp


def _model(type_, name=None, ctx_size=32768):
    """Build an ``all_models_loaded`` entry.

    ``name`` defaults to a non-matching ``test-<type>`` so callers must opt
    in to the "right model loaded" fast path by passing the expected
    model_id explicitly. ``ctx_size`` defaults to the 32K floor the
    pre-flight requires; pass a smaller value to exercise the small-ctx
    reload branch.
    """
    return {
        "type": type_,
        "model_name": name if name is not None else f"test-{type_}",
        "recipe_options": {"ctx_size": ctx_size},
    }


# Constant used by fast-path tests below: the model_name *must* match the
# expected model passed to ``_maybe_load_expected_model`` for the new
# right-model + right-ctx pre-flight to short-circuit.
_EXPECTED_LLM = "Qwen3.5-35B-A3B-GGUF"


# ---------------------------------------------------------------------------
# 1. No model loaded → load_model called
# ---------------------------------------------------------------------------


def test_no_model_loaded_triggers_load():
    """Empty all_models_loaded → load_model must be called once."""
    health = _health_ok([])

    with (
        patch(_LEMONADE_MANAGER) as mock_mgr,
        patch(_HTTPX_GET, return_value=health),
        patch(_LEMONADE_CLIENT) as mock_cls,
    ):
        mock_mgr.get_base_url.return_value = _BASE_URL
        mock_instance = MagicMock()
        mock_cls.return_value = mock_instance

        _maybe_load_expected_model("Qwen3.5-35B-A3B-GGUF")

        mock_instance.load_model.assert_called_once()
        assert mock_instance.load_model.call_args.args[0] == "Qwen3.5-35B-A3B-GGUF"


# ---------------------------------------------------------------------------
# 2. Embedding model only → load_model called
# ---------------------------------------------------------------------------


def test_embedding_only_triggers_load():
    """Embedding-only Lemonade state → load_model must be called once."""
    health = _health_ok([_model("embedding")])

    with (
        patch(_LEMONADE_MANAGER) as mock_mgr,
        patch(_HTTPX_GET, return_value=health),
        patch(_LEMONADE_CLIENT) as mock_cls,
    ):
        mock_mgr.get_base_url.return_value = _BASE_URL
        mock_instance = MagicMock()
        mock_cls.return_value = mock_instance

        _maybe_load_expected_model("Qwen3.5-35B-A3B-GGUF")

        mock_instance.load_model.assert_called_once()


# ---------------------------------------------------------------------------
# 2b. Right model loaded but ctx_size < 32K → load_model IS called (reload)
# ---------------------------------------------------------------------------


def test_right_model_wrong_ctx_triggers_reload():
    """Right model name but ctx_size below the 32K floor must still
    trigger a reload — Lemonade may have auto-loaded the model at its
    default 4096 ctx, which silently truncates ChatAgent's >7K-token
    system prompt and produces empty streams.

    Negative coverage for the fast-path tests above: they confirm the
    skip; this confirms the reload happens whenever ctx is too small,
    even if the model name matches.
    """
    health = _health_ok([_model("llm", name=_EXPECTED_LLM, ctx_size=4096)])

    with (
        patch(_LEMONADE_MANAGER) as mock_mgr,
        patch(_HTTPX_GET, return_value=health),
        patch(_LEMONADE_CLIENT) as mock_cls,
    ):
        mock_mgr.get_base_url.return_value = _BASE_URL
        mock_instance = MagicMock()
        mock_cls.return_value = mock_instance

        _maybe_load_expected_model(_EXPECTED_LLM)

        # load_model must be called with the 32K ctx_size, not whatever
        # Lemonade was holding the model at.
        mock_instance.load_model.assert_called_once()
        kwargs = mock_instance.load_model.call_args.kwargs
        assert (
            kwargs.get("ctx_size") == 32768
        ), f"Expected reload at ctx_size=32768, got {kwargs.get('ctx_size')!r}"


# ---------------------------------------------------------------------------
# 3. LLM active (fast path) → load_model NOT called
# ---------------------------------------------------------------------------


def test_llm_active_skips_load():
    """Right LLM + ctx >= 32K → fast path; LemonadeClient must NOT be instantiated."""
    health = _health_ok([_model("llm", name=_EXPECTED_LLM)])

    with (
        patch(_LEMONADE_MANAGER) as mock_mgr,
        patch(_HTTPX_GET, return_value=health),
        patch(_LEMONADE_CLIENT) as mock_cls,
    ):
        mock_mgr.get_base_url.return_value = _BASE_URL

        _maybe_load_expected_model(_EXPECTED_LLM)

        mock_cls.assert_not_called()


# ---------------------------------------------------------------------------
# 4. VLM active (fast path) → load_model NOT called
# ---------------------------------------------------------------------------


def test_vlm_active_skips_load():
    """Right VLM + ctx >= 32K → fast path; LemonadeClient must NOT be instantiated."""
    health = _health_ok([_model("vlm", name=_EXPECTED_LLM)])

    with (
        patch(_LEMONADE_MANAGER) as mock_mgr,
        patch(_HTTPX_GET, return_value=health),
        patch(_LEMONADE_CLIENT) as mock_cls,
    ):
        mock_mgr.get_base_url.return_value = _BASE_URL

        _maybe_load_expected_model(_EXPECTED_LLM)

        mock_cls.assert_not_called()


# ---------------------------------------------------------------------------
# 5. Lemonade returns non-200 → load_model NOT called; the turn says why
# ---------------------------------------------------------------------------


def test_non_200_health_ends_the_turn():
    """Non-200 /health → the turn fails saying so; nothing is loaded."""
    bad = MagicMock(spec=httpx.Response)
    bad.status_code = 503

    with (
        patch(_LEMONADE_MANAGER) as mock_mgr,
        patch(_HTTPX_GET, return_value=bad),
        patch(_LEMONADE_CLIENT) as mock_cls,
    ):
        mock_mgr.get_base_url.return_value = _BASE_URL

        with pytest.raises(RuntimeError, match="HTTP 503"):
            _maybe_load_expected_model("Qwen3.5-35B-A3B-GGUF")

        mock_cls.assert_not_called()


# ---------------------------------------------------------------------------
# 6. Health check raises ConnectError → no crash, load_model NOT called
# ---------------------------------------------------------------------------


def test_connect_error_ends_the_turn_with_what_to_do():
    """httpx.ConnectError during /health → the turn fails saying what to do."""
    with (
        patch(_LEMONADE_MANAGER) as mock_mgr,
        patch(_HTTPX_GET, side_effect=httpx.ConnectError("refused")),
        patch(_LEMONADE_CLIENT) as mock_cls,
    ):
        mock_mgr.get_base_url.return_value = _BASE_URL

        with pytest.raises(RuntimeError, match="close GAIA and open it again") as exc:
            _maybe_load_expected_model("Qwen3.5-35B-A3B-GGUF")
        assert "gaia init" not in str(exc.value)

        mock_cls.assert_not_called()


# ---------------------------------------------------------------------------
# 7. model_id is empty/None → no HTTP calls made
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("model_id", ["", None])
def test_empty_model_id_no_http(model_id):
    """Empty or None model_id → return immediately; httpx.get must NOT be called."""
    with patch(_HTTPX_GET) as mock_get:
        _maybe_load_expected_model(model_id)
        mock_get.assert_not_called()


# ---------------------------------------------------------------------------
# 8. load_model raises → the turn fails; it never answers on a missing model
# ---------------------------------------------------------------------------


def test_load_model_exception_ends_the_turn():
    """If load_model raises, the turn fails with the reason, not a quiet warning."""
    health = _health_ok([])

    with (
        patch(_LEMONADE_MANAGER) as mock_mgr,
        patch(_HTTPX_GET, return_value=health),
        patch(_LEMONADE_CLIENT) as mock_cls,
    ):
        mock_mgr.get_base_url.return_value = _BASE_URL
        mock_instance = MagicMock()
        mock_instance.load_model.side_effect = RuntimeError("load failed")
        mock_cls.return_value = mock_instance

        with pytest.raises(RuntimeError, match="load failed"):
            _maybe_load_expected_model("Qwen3.5-35B-A3B-GGUF", sse_handler=_sse())


def _load_fails_with(error):
    """Run a pre-flight whose load raises *error*, as LemonadeClient wraps it."""
    from gaia.llm.lemonade_client import LemonadeClientError

    def load(*_a, **_k):
        try:
            raise error
        except requests.exceptions.RequestException as e:
            raise LemonadeClientError(f"Request failed: {str(e)}") from e

    with (
        patch(_LEMONADE_MANAGER) as mock_mgr,
        patch(_HTTPX_GET, return_value=_health_ok([])),
        patch(_LEMONADE_CLIENT) as mock_cls,
    ):
        mock_mgr.get_base_url.return_value = _BASE_URL
        mock_cls.return_value.load_model.side_effect = load
        _maybe_load_expected_model(_EXPECTED_LLM, sse_handler=_sse())


def test_a_model_server_that_drops_the_load_says_so_plainly():
    """#11028: the server died mid-load; the user reads a sentence, not a repr."""
    from gaia.ui._chat_helpers import ModelServerStoppedError

    reset = ConnectionResetError(10054, "An existing connection was forcibly closed")
    dropped = requests.exceptions.ConnectionError(
        urllib3.exceptions.ProtocolError("Connection aborted.", reset)
    )
    with pytest.raises(ModelServerStoppedError) as exc:
        _load_fails_with(dropped)
    said = str(exc.value)
    assert said.startswith(
        f"The model server stopped while loading {_EXPECTED_LLM}. Try again."
    )
    assert exc.value.failure == "model_server_down"
    assert not looks_like_raw_exception(said)


def test_a_refused_load_names_the_refusal_without_the_repr():
    refused = requests.exceptions.ConnectionError(
        "HTTPConnectionPool(host='127.0.0.1', port=13305): Max retries exceeded "
        "(Caused by NewConnectionError('<urllib3.connection.HTTPConnection>: "
        "Failed to establish a new connection: [WinError 10061]'))"
    )
    with pytest.raises(RuntimeError) as exc:
        _load_fails_with(refused)
    said = str(exc.value)
    assert (
        f"Could not load {_EXPECTED_LLM} before answering: the connection was refused."
        in said
    )
    assert not looks_like_raw_exception(said)


# ---------------------------------------------------------------------------
# 9. The SSE handler names the model while it loads
# ---------------------------------------------------------------------------


def test_sse_loading_message_emitted():
    """A triggered load shows the loading_model phase the chat's live line reads."""
    health = _health_ok([])
    sse = _sse()

    with (
        patch(_LEMONADE_MANAGER) as mock_mgr,
        patch(_HTTPX_GET, return_value=health),
        patch(_LEMONADE_CLIENT) as mock_cls,
    ):
        mock_mgr.get_base_url.return_value = _BASE_URL
        mock_cls.return_value = MagicMock()

        _maybe_load_expected_model("Qwen3.5-35B-A3B-GGUF", sse_handler=sse)

    sse.report_phase.assert_any_call(
        "loading_model", "Loading Qwen3.5-35B-A3B-GGUF into memory"
    )


# ---------------------------------------------------------------------------
# 10. SSE handler NOT called on fast path
# ---------------------------------------------------------------------------


def test_sse_not_called_on_fast_path():
    """Right LLM + ctx >= 32K (fast path) → SSE handler must NOT be called."""
    health = _health_ok([_model("llm", name=_EXPECTED_LLM)])
    sse = _sse()

    with (
        patch(_LEMONADE_MANAGER) as mock_mgr,
        patch(_HTTPX_GET, return_value=health),
    ):
        mock_mgr.get_base_url.return_value = _BASE_URL

        _maybe_load_expected_model(_EXPECTED_LLM, sse_handler=sse)

    sse._emit.assert_not_called()


# ---------------------------------------------------------------------------
# 11. Concurrent calls: second thread skips load_model after re-check shows LLM
# ---------------------------------------------------------------------------


def test_concurrent_second_thread_skips_load():
    """Double-check inside the lock: if another thread already loaded the
    expected model with a sufficient context window, the current thread
    skips load_model entirely."""
    # First call (before lock): empty → triggers load path
    # Second call (inside lock re-check): right model + 32K ctx → skip
    empty_health = _health_ok([])
    loaded_health = _health_ok([_model("llm", name=_EXPECTED_LLM)])

    with (
        patch(_LEMONADE_MANAGER) as mock_mgr,
        patch(_HTTPX_GET, side_effect=[empty_health, loaded_health]),
        patch(_LEMONADE_CLIENT) as mock_cls,
    ):
        mock_mgr.get_base_url.return_value = _BASE_URL

        _maybe_load_expected_model(_EXPECTED_LLM)

        # load_model must NOT be called because re-check found the right
        # model loaded with a sufficient context window.
        mock_cls.assert_not_called()


# ---------------------------------------------------------------------------
# 11b. Another chat model resident → left loaded. The load's own free-memory
#      check decides whether both fit (see test_model_slot_discipline.py).
# ---------------------------------------------------------------------------


def test_another_resident_model_is_left_loaded():
    """Another app or chat may be answering on it: never unload it to load ours."""
    other = _health_ok([_model("llm", name="Gemma-4-E4B-it-GGUF")])

    with (
        patch(_LEMONADE_MANAGER) as mock_mgr,
        patch(_HTTPX_GET, return_value=other),
        patch(_LEMONADE_CLIENT) as mock_cls,
    ):
        mock_mgr.get_base_url.return_value = _BASE_URL
        mock_instance = MagicMock()
        mock_cls.return_value = mock_instance

        _maybe_load_expected_model(_EXPECTED_LLM)

        mock_instance.unload_model.assert_not_called()
        mock_instance.load_model.assert_called_once()


# ---------------------------------------------------------------------------
# 11c. Nothing resident → load WITHOUT a wasteful unload
# ---------------------------------------------------------------------------


def test_no_resident_model_skips_unload():
    """Fresh Lemonade (no chat model resident) → load_model is called but
    unload_model is NOT (nothing to evict)."""
    health = _health_ok([])

    with (
        patch(_LEMONADE_MANAGER) as mock_mgr,
        patch(_HTTPX_GET, return_value=health),
        patch(_LEMONADE_CLIENT) as mock_cls,
    ):
        mock_mgr.get_base_url.return_value = _BASE_URL
        mock_instance = MagicMock()
        mock_cls.return_value = mock_instance

        _maybe_load_expected_model(_EXPECTED_LLM)

        mock_instance.load_model.assert_called_once()
        mock_instance.unload_model.assert_not_called()


# ---------------------------------------------------------------------------
# 12. Re-check inside lock returns non-200 → load_model still called
# ---------------------------------------------------------------------------


def test_recheck_non200_proceeds_to_load():
    """If the re-check inside the lock returns non-200, load_model is still called
    (we cannot confirm another thread loaded the model, so we proceed)."""
    empty_health = _health_ok([])
    bad = MagicMock(spec=httpx.Response)
    bad.status_code = 503

    with (
        patch(_LEMONADE_MANAGER) as mock_mgr,
        patch(_HTTPX_GET, side_effect=[empty_health, bad]),
        patch(_LEMONADE_CLIENT) as mock_cls,
    ):
        mock_mgr.get_base_url.return_value = _BASE_URL
        mock_instance = MagicMock()
        mock_cls.return_value = mock_instance

        _maybe_load_expected_model("Qwen3.5-35B-A3B-GGUF")

        mock_instance.load_model.assert_called_once()


# ---------------------------------------------------------------------------
# 13. Re-check inside lock raises exception → outer handler catches, no crash
# ---------------------------------------------------------------------------


def test_recheck_exception_ends_the_turn_and_frees_the_load_lock():
    """If the re-check inside the lock raises (e.g. ConnectError), the turn
    fails with what to check, and the load lock is not left held."""
    from gaia.ui._chat_helpers import model_load_lock

    empty_health = _health_ok([])

    with (
        patch(_LEMONADE_MANAGER) as mock_mgr,
        patch(
            _HTTPX_GET,
            side_effect=[empty_health, httpx.ConnectError("refused")],
        ),
        patch(_LEMONADE_CLIENT) as mock_cls,
    ):
        mock_mgr.get_base_url.return_value = _BASE_URL

        with pytest.raises(RuntimeError, match="refused"):
            _maybe_load_expected_model("Qwen3.5-35B-A3B-GGUF", sse_handler=_sse())

        mock_cls.assert_not_called()
    assert not model_load_lock.locked()


# ---------------------------------------------------------------------------
# Cloud models and reload scope
# ---------------------------------------------------------------------------

_RESOLVE_CTX = "gaia.llm.lemonade_client.resolve_ctx_size"


def _cloud(name, ctx_size=4096):
    return {
        "type": "llm",
        "model_name": name,
        "recipe": "cloud",
        "recipe_options": {"ctx_size": ctx_size},
    }


def test_a_resident_cloud_model_is_never_reloaded_or_evicts_local_models():
    """Lemonade reports a small ctx for cloud models; that is not a reason to reload."""
    health = _health_ok(
        [
            _cloud("fireworks.deepseek-v4p1-flash"),
            _model("llm", "Qwen4-35B-A3B-GGUF", ctx_size=65536),
            _model("embedding", "embeddinggemma-300m-GGUF"),
        ]
    )
    with (
        patch(_LEMONADE_MANAGER) as mock_mgr,
        patch(_HTTPX_GET, return_value=health),
        patch(_LEMONADE_CLIENT) as mock_cls,
    ):
        mock_mgr.get_base_url.return_value = _BASE_URL
        _maybe_load_expected_model("fireworks.deepseek-v4p1-flash")
    mock_cls.assert_not_called()


def test_a_cloud_model_not_yet_resident_still_loads_nothing_locally():
    with (
        patch(_LEMONADE_MANAGER) as mock_mgr,
        patch(_HTTPX_GET, return_value=_health_ok([])),
        patch(_LEMONADE_CLIENT) as mock_cls,
    ):
        mock_mgr.get_base_url.return_value = _BASE_URL
        _maybe_load_expected_model("fireworks.deepseek-v4p1-flash")
    mock_cls.assert_not_called()


def test_a_reload_uses_the_agents_ctx_and_keeps_the_embedder():
    """Loading below the agent's window made it reload again on its first turn."""
    from gaia.ui._chat_helpers import note_model_loaded

    expected = "Qwen4-35B-A3B-GGUF"
    note_model_loaded(expected)  # This UI loaded it, at the smaller window.
    health = _health_ok(
        [
            _model("llm", expected, ctx_size=32768),
            _model("embedding", "embeddinggemma-300m-GGUF"),
        ]
    )
    with (
        patch(_LEMONADE_MANAGER) as mock_mgr,
        patch(_HTTPX_GET, return_value=health),
        patch(_LEMONADE_CLIENT) as mock_cls,
        patch(_RESOLVE_CTX, return_value=65536),
    ):
        mock_mgr.get_base_url.return_value = _BASE_URL
        client = MagicMock()
        mock_cls.return_value = client
        _maybe_load_expected_model(expected)

    client.unload_model.assert_called_once_with(expected, ignore_if_not_loaded=True)
    client.load_model.assert_called_once()
    assert client.load_model.call_args.kwargs["ctx_size"] == 65536


def test_a_load_refused_for_memory_tells_the_user_what_to_close():
    """Not "check that Lemonade is running": Lemonade is fine, memory is not."""
    from gaia.llm.lemonade_client import InsufficientMemoryError

    refusal = InsufficientMemoryError(
        "Not enough free memory to load Gemma-4-E4B-it-GGUF with a 32,768-token "
        "window: it needs about 7.8 GB and only 6.0 GB is free. Close apps..."
    )
    with (
        patch(_LEMONADE_MANAGER) as mock_mgr,
        patch(_HTTPX_GET, return_value=_health_ok([])),
        patch(_LEMONADE_CLIENT) as mock_cls,
    ):
        mock_mgr.get_base_url.return_value = _BASE_URL
        mock_cls.return_value.load_model.side_effect = refusal

        with pytest.raises(InsufficientMemoryError) as raised:
            _maybe_load_expected_model("Gemma-4-E4B-it-GGUF", sse_handler=_sse())

    assert raised.value is refusal
    assert "Lemonade is running" not in str(raised.value)


def test_a_load_is_recorded_with_how_long_it_took():
    """The Context & performance panel lists each load and how long it took."""
    health = _health_ok([_model("llm", "Other-GGUF")])
    loads = []

    with (
        patch(_LEMONADE_MANAGER) as mock_mgr,
        patch(_HTTPX_GET, return_value=health),
        patch(_LEMONADE_CLIENT) as mock_cls,
    ):
        mock_mgr.get_base_url.return_value = _BASE_URL
        mock_cls.return_value = MagicMock()

        _maybe_load_expected_model(_EXPECTED_LLM, loads=loads)

    assert len(loads) == 1
    assert loads[0]["model"] == _EXPECTED_LLM
    # Another app's model stays resident, so nothing was replaced.
    assert loads[0]["replaced"] == []
    assert loads[0]["seconds"] >= 0


def test_no_load_records_nothing():
    health = _health_ok([_model("llm", _EXPECTED_LLM, ctx_size=262144)])
    loads = []

    with patch(_LEMONADE_MANAGER) as mock_mgr, patch(_HTTPX_GET, return_value=health):
        mock_mgr.get_base_url.return_value = _BASE_URL
        _maybe_load_expected_model(_EXPECTED_LLM, loads=loads)

    assert loads == []


# ---------------------------------------------------------------------------
# A custom (user.) model is listed by Lemonade without its namespace
# ---------------------------------------------------------------------------

#: Lemonade reports ``user.X`` in /health as ``X`` (seen on v2026.40.0).
_CUSTOM = "user.Qwen3.8-Flash-Next-GGUF"
_CUSTOM_AS_LISTED = "Qwen3.8-Flash-Next-GGUF"


def _preflight(*health_replies):
    with (
        patch(_LEMONADE_MANAGER) as mock_mgr,
        patch(_HTTPX_GET, side_effect=list(health_replies)),
        patch(_LEMONADE_CLIENT) as mock_cls,
        patch("gaia.llm.lemonade_client.resolve_ctx_size", return_value=65536),
    ):
        mock_mgr.get_base_url.return_value = _BASE_URL
        _maybe_load_expected_model(_CUSTOM)
        return mock_cls


def test_a_resident_custom_model_is_not_reloaded_every_turn():
    """It was: every gpt-oss-20b turn paid a ~20 s unload and reload."""
    resident = _health_ok([_model("llm", name=_CUSTOM_AS_LISTED, ctx_size=65536)])
    # Both /health reads answered, so a wrong verdict reaches load_model.
    mock_cls = _preflight(resident, resident)
    mock_cls.return_value.load_model.assert_not_called()
    mock_cls.return_value.unload_model.assert_not_called()


def test_a_custom_model_loaded_by_another_thread_is_recognised_after_the_lock():
    empty = _health_ok([])
    loaded = _health_ok([_model("llm", name=_CUSTOM_AS_LISTED, ctx_size=65536)])
    _preflight(empty, loaded).assert_not_called()


def test_a_resident_custom_model_with_too_small_a_window_is_still_reloaded():
    small = _health_ok([_model("llm", name=_CUSTOM_AS_LISTED, ctx_size=4096)])
    mock_cls = _preflight(small, small)
    mock_cls.return_value.load_model.assert_called_once()
    assert mock_cls.return_value.load_model.call_args.args[0] == _CUSTOM
    # The too-small copy is unloaded under its listed name, not loaded twice.
    mock_cls.return_value.unload_model.assert_called_once_with(
        _CUSTOM_AS_LISTED, ignore_if_not_loaded=True
    )


def test_a_different_model_sharing_the_custom_name_as_a_prefix_is_still_replaced():
    other = _health_ok([_model("llm", name=f"{_CUSTOM_AS_LISTED}-v2", ctx_size=65536)])
    mock_cls = _preflight(other, other)
    assert mock_cls.return_value.load_model.call_args.args[0] == _CUSTOM


def test_a_built_in_model_is_still_matched_when_listed_with_a_namespace():
    listed = _health_ok(
        [_model("llm", name="user.Gemma-4-E4B-it-GGUF", ctx_size=65536)]
    )
    with (
        patch(_LEMONADE_MANAGER) as mock_mgr,
        patch(_HTTPX_GET, side_effect=[listed, listed]),
        patch(_LEMONADE_CLIENT) as mock_cls,
        patch("gaia.llm.lemonade_client.resolve_ctx_size", return_value=65536),
    ):
        mock_mgr.get_base_url.return_value = _BASE_URL
        _maybe_load_expected_model("Gemma-4-E4B-it-GGUF")
    mock_cls.return_value.load_model.assert_not_called()


# ---------------------------------------------------------------------------
# A model the Settings list marks unavailable fails before any load
# ---------------------------------------------------------------------------


def test_a_turn_on_a_blocked_npu_model_says_why_instead_of_try_again(monkeypatch):
    """Fedora, memlock still 8 MB: the chat said "try again" while Settings said why."""
    from gaia.llm import npu_linux
    from gaia.llm.providers.lemonade import (
        LemonadeModelUnavailableError,
        classify_lemonade_exception,
    )
    from gaia.ui.routers import providers

    from .test_npu_linux import MEMLOCK, linux_system_info

    model = "gemma4-it-e4b-FLM"
    monkeypatch.setattr(npu_linux, "_on_linux", lambda: True)
    monkeypatch.setattr(npu_linux, "problems", lambda: list(MEMLOCK))
    monkeypatch.setattr(npu_linux, "_reported_npu_is_this_pcs", lambda: True)
    answers = {
        "system-info": linux_system_info(),
        "health": {"all_models_loaded": []},
        "models?show_all=true": {
            "data": [{"id": model, "downloaded": True, "recipe": "flm", "labels": []}]
        },
    }
    monkeypatch.setattr(
        providers, "_lemonade", lambda _method, path, **_kw: (200, answers[path])
    )

    with (
        patch(_LEMONADE_MANAGER) as mock_mgr,
        patch(_HTTPX_GET, return_value=_health_ok([])),
        patch(_LEMONADE_CLIENT) as mock_cls,
    ):
        mock_mgr.get_base_url.return_value = _BASE_URL
        with pytest.raises(LemonadeModelUnavailableError) as raised:
            _maybe_load_expected_model(model, sse_handler=_sse())

    mock_cls.return_value.load_model.assert_not_called()
    wrapper = RuntimeError("agent wrapped it")
    wrapper.__cause__ = raised.value
    classified = classify_lemonade_exception(wrapper)
    assert classified is raised.value
    assert classified.retryable is False
    message = classified.user_message
    assert "locked-memory limit" in message and "8 MB" in message
    assert "Settings" in message
    assert "try" not in message.lower()


def test_a_turn_on_an_npu_model_that_may_not_fit_still_loads(monkeypatch):
    """A ready NPU with less RAM than the estimate: load and let Lemonade say."""
    from gaia.llm import npu_linux
    from gaia.ui.routers import providers

    from .test_npu_linux import linux_system_info

    model = "gemma4-it-e4b-FLM"
    monkeypatch.setattr(npu_linux, "_on_linux", lambda: False)
    info = linux_system_info(flm_state="installed")
    info["Physical Memory"] = "4.00 GB"
    answers = {
        "system-info": info,
        "health": {"all_models_loaded": []},
        "models?show_all=true": {
            "data": [{"id": model, "downloaded": True, "recipe": "flm", "labels": []}]
        },
    }
    monkeypatch.setattr(
        providers, "_lemonade", lambda _method, path, **_kw: (200, answers[path])
    )

    with (
        patch(_LEMONADE_MANAGER) as mock_mgr,
        patch(_HTTPX_GET, return_value=_health_ok([])),
        patch(_LEMONADE_CLIENT) as mock_cls,
    ):
        mock_mgr.get_base_url.return_value = _BASE_URL
        _maybe_load_expected_model(model, sse_handler=_sse())

    mock_cls.return_value.load_model.assert_called_once()


# ---------------------------------------------------------------------------
# 10. A gaiacpp (sidecar) turn loads its model here first, so the wait shows
# ---------------------------------------------------------------------------


def _sidecar_status(loaded):
    status = MagicMock(running=True)
    client = MagicMock()
    client.get_status.return_value = status
    client._find_loaded_entry.return_value = {"model_name": loaded} if loaded else None
    return client


@pytest.mark.sidecar_preload
@pytest.mark.parametrize("model", ["fireworks.deepseek-v4p1-flash", "hybrid", None, ""])
def test_sidecar_turn_loads_nothing_for_a_cloud_or_hybrid_model(model):
    from gaia.ui._chat_helpers import _load_for_sidecar_turn

    with (
        patch(_LEMONADE_CLIENT, return_value=_sidecar_status(None)),
        patch("gaia.ui._chat_helpers._maybe_load_expected_model") as load,
        patch(
            "gaia.ui._chat_helpers._ui_cloud_provider",
            side_effect=lambda m: (
                "fireworks" if str(m).startswith("fireworks.") else None
            ),
        ),
    ):
        _load_for_sidecar_turn(model, _sse(), threading.Event())
    load.assert_not_called()


@pytest.mark.sidecar_preload
def test_sidecar_turn_leaves_a_loaded_model_alone():
    from gaia.ui._chat_helpers import _load_for_sidecar_turn

    with (
        patch(_LEMONADE_CLIENT, return_value=_sidecar_status("gemma4-it-e4b-FLM")),
        patch("gaia.ui._chat_helpers._maybe_load_expected_model") as load,
    ):
        _load_for_sidecar_turn("gemma4-it-e4b-FLM", _sse(), threading.Event())
    load.assert_not_called()


@pytest.mark.sidecar_preload
def test_sidecar_turn_loads_an_unloaded_model_with_the_turn_watching():
    from gaia.ui._chat_helpers import _load_for_sidecar_turn

    sse, cancel = _sse(), threading.Event()
    with (
        patch(_LEMONADE_CLIENT, return_value=_sidecar_status(None)),
        patch("gaia.ui._chat_helpers._maybe_load_expected_model") as load,
    ):
        _load_for_sidecar_turn("gemma4-it-e4b-FLM", sse, cancel)
    load.assert_called_once_with("gemma4-it-e4b-FLM", sse, cancel)
