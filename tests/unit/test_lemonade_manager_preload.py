# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Unit tests for `LemonadeManager._try_preload_with_ctx` (issue #839).

The preload helper closes the gap in `_try_reload_with_ctx` (which only fires
when `context_size > 0`): when the Lemonade server is up but **idle** — no
model loaded, no context size reported — GAIA must proactively load the default
model with the required `ctx_size` instead of asking the user to run a manual
`lemonade-server serve --ctx-size N` command.
"""

import logging
import threading
import time
from io import StringIO
from unittest.mock import MagicMock, patch

import pytest

from gaia.llm.lemonade_client import LemonadeClientError, LemonadeStatus
from gaia.llm.lemonade_manager import DEFAULT_CONTEXT_SIZE, LemonadeManager
from gaia.version import LEMONADE_VERSION

# A co-loaded non-LLM model. Its tiny ctx_size must never be mistaken for the
# server's, and its presence must never be mistaken for "a chat model is up".
TRANSCRIPTION_MODEL = {
    "id": "Whisper-Large-v3-Turbo",
    "model_name": "Whisper-Large-v3-Turbo",
    "type": "transcription",
    "labels": [],
    "recipe_options": {"ctx_size": 4096},
}


@pytest.fixture(autouse=True)
def _reset_manager():
    """Reset the singleton's class state before AND after every test.

    Without this, a test that successfully initialises the manager poisons the
    next test (it hits the `_initialized=True` fast path and skips re-checking
    server state). pytest-xdist would also flake otherwise.
    """
    LemonadeManager.reset()
    yield
    LemonadeManager.reset()


def _status(running=True, context_size=0, loaded_models=None):
    return LemonadeStatus(
        version=LEMONADE_VERSION,
        running=running,
        context_size=context_size,
        loaded_models=[] if loaded_models is None else loaded_models,
    )


def _make_client_mock(status):
    """Build a LemonadeClient mock returning the given status from get_status()."""
    client = MagicMock()
    client.base_url = "http://localhost:13305/api/v1"
    client.get_status.return_value = status
    # Ceiling unknown by default (#2992) — most tests aren't exercising the
    # clamp, and an unconfigured MagicMock return value would break the
    # int/None comparisons in `resolve_effective_ctx_size`.
    client.get_model_max_context_window.return_value = None
    return client


@pytest.mark.parametrize("cloud_marker", [{"recipe": "cloud"}, {"labels": ["cloud"]}])
def test_context_ceiling_selection_ignores_cloud_model(cloud_marker):
    status = _status(
        loaded_models=[
            {"id": "cloud-model", "type": "llm", **cloud_marker},
            {"id": "local-gguf", "type": "llm"},
        ]
    )
    client = _make_client_mock(status)
    client.get_model_max_context_window.return_value = 32768

    assert LemonadeManager._find_loaded_llm_id(status) == "local-gguf"
    assert LemonadeManager._honest_context_size(client, status, 65536) == 32768
    client.get_model_max_context_window.assert_called_once_with(
        "local-gguf", status=status
    )
    assert LemonadeManager._context_ceiling_model == "local-gguf"


@pytest.mark.parametrize("cloud_marker", [{"recipe": "cloud"}, {"labels": ["cloud"]}])
def test_context_ceiling_selection_with_only_cloud_models(cloud_marker):
    status = _status(
        loaded_models=[{"id": "cloud-model", "type": "llm", **cloud_marker}]
    )
    client = _make_client_mock(status)

    assert LemonadeManager._find_loaded_llm_id(status) is None
    assert LemonadeManager._honest_context_size(client, status, 65536) == 65536
    client.get_model_max_context_window.assert_not_called()


def test_context_ceiling_selection_accepts_null_labels():
    status = _status(loaded_models=[{"id": "legacy-local", "labels": None}])

    assert LemonadeManager._find_loaded_llm_id(status) == "legacy-local"


@pytest.mark.parametrize("model_type", ["embedding", "image", "transcription"])
def test_context_ceiling_selection_excludes_non_llm_models(model_type):
    status = _status(
        loaded_models=[
            {"id": "non-llm", "type": model_type},
            {"model_name": "local-gguf", "type": "llm"},
        ]
    )

    assert LemonadeManager._find_loaded_llm_id(status) == "local-gguf"


def test_context_ceiling_selection_with_no_loaded_models():
    assert LemonadeManager._find_loaded_llm_id(_status()) is None


# ---------------------------------------------------------------------------
# Case 1 — idle server: preload must fire with ctx_size + auto_download=True
# ---------------------------------------------------------------------------


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_idle_server_triggers_preload_with_ctx_size(mock_cls):
    """server running, no model loaded → load_model(DEFAULT_MODEL_NAME, ctx_size=N, auto_download=True)."""
    client = _make_client_mock(_status(running=True, context_size=0, loaded_models=[]))
    # After load_model, get_status should report the new ctx_size so callers can
    # observe the change (mirrors the real Lemonade response).
    client.get_status.side_effect = [
        _status(running=True, context_size=0, loaded_models=[]),  # first call (init)
        _status(
            running=True,
            context_size=32768,
            loaded_models=[{"id": "Gemma-4-E4B-it-GGUF"}],
        ),  # post-load probe
    ]
    mock_cls.return_value = client

    ok = LemonadeManager.ensure_ready(min_context_size=32768, quiet=True)

    assert ok is True
    client.load_model.assert_called_once()
    call = client.load_model.call_args
    # Model name passed positionally in the helper; assert by either path.
    args = call.args
    kwargs = call.kwargs
    assert (args and args[0] == "Gemma-4-E4B-it-GGUF") or kwargs.get(
        "model_name"
    ) == "Gemma-4-E4B-it-GGUF"
    assert kwargs.get("ctx_size") == 32768  # Literal — catch value-drift regressions.
    assert kwargs.get("prompt") is False
    assert kwargs.get("auto_download") is True, (
        "auto_download=True is required so first-run users (no model on disk) "
        "get a download instead of a silent failure (AC3)."
    )
    assert LemonadeManager.get_context_size() >= 32768


# ---------------------------------------------------------------------------
# Case 2 — happy path: ctx already big enough, no model load
# ---------------------------------------------------------------------------


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_sufficient_ctx_skips_preload(mock_cls):
    client = _make_client_mock(
        _status(
            running=True,
            context_size=32768,
            loaded_models=[{"id": "Gemma-4-E4B-it-GGUF"}],
        )
    )
    mock_cls.return_value = client

    ok = LemonadeManager.ensure_ready(min_context_size=32768, quiet=True)

    assert ok is True
    client.load_model.assert_not_called()


# ---------------------------------------------------------------------------
# Case 3 — model loaded with too-small ctx routes through existing reload, not preload
# ---------------------------------------------------------------------------


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_small_ctx_with_loaded_model_uses_existing_reload(mock_cls):
    """Existing `_try_reload_with_ctx` owns this path; new preload helper must NOT fire."""
    client = _make_client_mock(
        _status(
            running=True,
            context_size=8192,
            loaded_models=[{"id": "Gemma-4-E4B-it-GGUF"}],
        )
    )
    # Reload path: load_model is called with the existing model id.
    client.get_status.side_effect = [
        _status(
            running=True,
            context_size=8192,
            loaded_models=[{"id": "Gemma-4-E4B-it-GGUF"}],
        ),
        _status(
            running=True,
            context_size=32768,
            loaded_models=[{"id": "Gemma-4-E4B-it-GGUF"}],
        ),
    ]
    mock_cls.return_value = client

    ok = LemonadeManager.ensure_ready(min_context_size=32768, quiet=True)

    assert ok is True
    # load_model is called by the EXISTING reload path with the loaded model id,
    # NOT by the new preload helper with DEFAULT_MODEL_NAME (which here happens to
    # be the same string — distinguish by the *call-site*: the reload path does
    # not pass auto_download).
    assert client.load_model.called
    kwargs = client.load_model.call_args.kwargs
    # Existing _try_reload_with_ctx does not pass auto_download — that is the
    # signature distinguishing it from the new preload helper.
    assert "auto_download" not in kwargs or kwargs.get("auto_download") is False


# ---------------------------------------------------------------------------
# Case 4 — preload failure raises LemonadeClientError with actionable message
#          and leaves the singleton in a retryable state
# ---------------------------------------------------------------------------


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_preload_failure_raises_actionable_and_does_not_poison_singleton(mock_cls):
    """If load_model raises, the helper re-raises a LemonadeClientError carrying
    the three actionable substrings AND `_initialized` stays False so a retry
    will reattempt initialisation (per adversarial reflection C1).

    The recovery command must be the one that exists on THIS machine — a
    modern install told to run the removed ``lemonade-server`` CLI has no way
    forward (issue #1867)."""
    from gaia.llm.lemonade_launcher import LemonadeTooling

    client = _make_client_mock(_status(running=True, context_size=0, loaded_models=[]))
    client.load_model.side_effect = LemonadeClientError("server returned 500")
    mock_cls.return_value = client

    with (
        patch("platform.system", return_value="Linux"),
        patch(
            "gaia.llm.lemonade_launcher.resolve_lemonade",
            return_value=LemonadeTooling(
                found=True,
                kind="modern",
                client_path="/usr/bin/lemonade",
                server_launcher="/usr/bin/lemond",
            ),
        ),
        # The install here is the server in use: none other was chosen.
        patch("gaia.llm.lemonade_client.configured_lemonade_url", return_value=None),
        patch("gaia.llm.lemonade_launcher.gaia_runs_lemonade", return_value=False),
        pytest.raises(LemonadeClientError) as exc_info,
    ):
        LemonadeManager.ensure_ready(min_context_size=32768, quiet=True)

    msg = str(exc_info.value)
    assert "Lemonade" in msg
    assert "ctx_size=32768" in msg or "32768" in msg
    assert "server returned 500" in msg, "the load's own error must reach the CLI"
    assert "systemctl --user start lemond" in msg
    assert "lemonade-server" not in msg

    # Singleton must NOT be in the broken (initialized=True, ctx=0) state.
    assert (
        LemonadeManager.is_initialized() is False
    ), "Singleton must allow retry after a failed preload (adversarial reflection C1)."

    # And the lock must be released.
    assert LemonadeManager._lock.acquire(timeout=1.0) is True
    LemonadeManager._lock.release()


# ---------------------------------------------------------------------------
# Case 5 — server not running: existing print_server_error path, no preload
# ---------------------------------------------------------------------------


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_server_not_running_skips_preload(mock_cls):
    client = _make_client_mock(_status(running=False))
    mock_cls.return_value = client

    ok = LemonadeManager.ensure_ready(min_context_size=32768, quiet=True)

    assert ok is False
    client.load_model.assert_not_called()


# ---------------------------------------------------------------------------
# Case 6 — server returns loaded_models=None (defensive: don't crash on null JSON)
# ---------------------------------------------------------------------------


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_loaded_models_none_does_not_crash(mock_cls):
    """Some Lemonade versions can return `loaded_models: null`. We must not
    `TypeError` from iterating None — the new guard normalises to []."""
    bad_status = _status(running=True, context_size=0, loaded_models=[])
    bad_status.loaded_models = None  # simulate a server returning null
    client = _make_client_mock(bad_status)
    client.get_status.side_effect = [
        bad_status,
        _status(
            running=True,
            context_size=32768,
            loaded_models=[{"id": "Gemma-4-E4B-it-GGUF"}],
        ),
    ]
    mock_cls.return_value = client

    ok = LemonadeManager.ensure_ready(min_context_size=32768, quiet=True)

    assert ok is True
    client.load_model.assert_called_once()


# ---------------------------------------------------------------------------
# Case 7 — concurrent ensure_ready() callers preload exactly once
# ---------------------------------------------------------------------------


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_concurrent_ensure_ready_loads_model_once(mock_cls):
    """Two threads racing into ensure_ready() on an idle server — one /load."""
    loaded = threading.Event()

    def _get_status():
        # The server stays idle until the (slow) load actually completes.
        if loaded.is_set():
            return _status(
                running=True,
                context_size=32768,
                loaded_models=[{"id": "Gemma-4-E4B-it-GGUF"}],
            )
        return _status(running=True, context_size=0, loaded_models=[])

    def _load_model(*_args, **_kwargs):
        time.sleep(0.5)
        loaded.set()

    client = _make_client_mock(_status(running=True, context_size=0, loaded_models=[]))
    client.get_status.side_effect = _get_status
    client.load_model.side_effect = _load_model
    mock_cls.return_value = client

    results = []
    barrier = threading.Barrier(2)

    def _go():
        barrier.wait()
        results.append(LemonadeManager.ensure_ready(min_context_size=32768, quiet=True))

    threads = [threading.Thread(target=_go) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)

    assert results == [True, True]
    assert client.load_model.call_count == 1


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_failed_preload_releases_waiting_callers(mock_cls):
    """A caller waiting on a failing preload must not hang, and must see the error."""

    def _load_model(*_args, **_kwargs):
        time.sleep(0.3)
        raise RuntimeError("download failed")

    client = _make_client_mock(_status(running=True, context_size=0, loaded_models=[]))
    client.load_model.side_effect = _load_model
    mock_cls.return_value = client

    errors = []
    barrier = threading.Barrier(2)

    def _go():
        barrier.wait()
        try:
            LemonadeManager.ensure_ready(min_context_size=32768, quiet=True)
        except LemonadeClientError as e:
            errors.append(e)

    threads = [threading.Thread(target=_go) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)

    assert not any(t.is_alive() for t in threads)
    assert len(errors) == 2
    assert LemonadeManager._preload_in_flight is None
    assert LemonadeManager.is_initialized() is False


def test_reset_releases_a_preload_that_will_never_finish():
    """`reset()` must not leave a waiter parked on an event nobody will set.

    A concurrency test that aborts mid-load leaves the preload thread behind —
    `join(timeout=...)` does not stop it. The autouse reset fixture then runs,
    and without this the next `ensure_ready` waits on that event forever: the
    whole session hangs with no failure report.
    """
    orphaned = threading.Event()
    LemonadeManager._preload_in_flight = orphaned

    LemonadeManager.reset()

    assert LemonadeManager._preload_in_flight is None
    # Waiters captured the object itself, so clearing the slot is not enough.
    assert orphaned.is_set()
    assert orphaned.wait(timeout=1.0) is True


# ---------------------------------------------------------------------------
# Case 8 —sanity: DEFAULT_CONTEXT_SIZE constant matches expected literal
# ---------------------------------------------------------------------------


def test_default_context_size_literal():
    """Belt-and-braces: assert the *literal* 32768 — testing-against-the-import
    is circular and would silently accept a value-drift regression."""
    assert DEFAULT_CONTEXT_SIZE == 32768


# ---------------------------------------------------------------------------
# Case 9 — idle preload clamps to a KNOWN ceiling below the request (#2992)
# ---------------------------------------------------------------------------


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_idle_preload_clamps_to_known_ceiling(mock_cls):
    """DEFAULT_MODEL_NAME's max_context_window (40960) is below the
    requested 65536: load_model must be called with the CLAMPED value, and
    the cached context size must be the real (clamped) value, not the
    requested one — this is the reporting-accuracy bug from #2992."""
    client = _make_client_mock(_status(running=True, context_size=0, loaded_models=[]))
    client.get_model_max_context_window.return_value = 40960
    client.get_status.side_effect = [
        _status(running=True, context_size=0, loaded_models=[]),
        _status(
            running=True,
            context_size=65536,  # Lemonade's config echo of the request
            loaded_models=[
                {
                    "id": "Gemma-4-E4B-it-GGUF",
                    "model_name": "Gemma-4-E4B-it-GGUF",
                    "max_context_window": 40960,
                }
            ],
        ),
    ]
    mock_cls.return_value = client

    ok = LemonadeManager.ensure_ready(min_context_size=65536, quiet=True)

    assert ok is True
    client.load_model.assert_called_once()
    kwargs = client.load_model.call_args.kwargs
    assert kwargs.get("ctx_size") == 40960, (
        "GAIA must request the model's real ceiling, not the flat device "
        "profile value, once the ceiling is known."
    )
    assert LemonadeManager.get_context_size() == 40960, (
        "The reported/cached ctx must be the value actually in force, not "
        "an echo of what was requested (#2992)."
    )


@pytest.mark.parametrize(
    "ceiling, blames_model",
    [(131072, False), (None, False), (32768, True)],
)
@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_preload_blames_the_model_only_at_its_ceiling(
    mock_cls, capsys, ceiling, blames_model
):
    """A window GAIA chose below the device profile is not the model's limit."""
    model = "Gemma-4-E4B-it-GGUF"
    client = _make_client_mock(_status())
    client.get_model_max_context_window.return_value = ceiling
    client.get_status.side_effect = [
        _status(),
        _status(
            context_size=32768,
            loaded_models=[{"id": model, "model_name": model}],
        ),
    ]
    mock_cls.return_value = client

    with (
        patch(
            "gaia.llm.lemonade_manager.resolve_ctx_size",
            side_effect=lambda model=None, **_: 32768 if model else 65536,
        ),
        patch(
            "gaia.llm.lemonade_manager.fit_ctx_to_free_memory",
            side_effect=lambda _model, ctx, _url: ctx,
        ),
        patch.object(LemonadeManager, "_log"),
    ):
        assert LemonadeManager.ensure_ready(quiet=False, model=model) is True

    client.load_model.assert_called_once()
    assert client.load_model.call_args.kwargs["ctx_size"] == 32768
    assert LemonadeManager.get_context_size() == 32768
    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert ("trained context" in output) is blames_model
    assert ("regardless of configuration" in output) is blames_model


# ---------------------------------------------------------------------------
# Case 10 — reload path clamps to a known ceiling and reports honestly
# ---------------------------------------------------------------------------


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_reload_clamps_to_known_ceiling_and_reports_honestly(mock_cls):
    """A model already loaded at a too-small ctx, whose real ceiling
    (40960) is below the device-profile request (65536): the reload must
    request the clamped value and cache/report it honestly, not lie that
    the full 65536 is in force."""
    client = _make_client_mock(
        _status(
            running=True,
            context_size=8192,
            loaded_models=[
                {
                    "id": "Qwen3-0.6B-GGUF",
                    "model_name": "Qwen3-0.6B-GGUF",
                    "max_context_window": 40960,
                }
            ],
        )
    )
    client.get_model_max_context_window.return_value = 40960
    client.get_status.side_effect = [
        _status(
            running=True,
            context_size=8192,
            loaded_models=[
                {
                    "id": "Qwen3-0.6B-GGUF",
                    "model_name": "Qwen3-0.6B-GGUF",
                    "max_context_window": 40960,
                }
            ],
        ),
        _status(
            running=True,
            context_size=40960,  # server actually honored the clamped value
            loaded_models=[
                {
                    "id": "Qwen3-0.6B-GGUF",
                    "model_name": "Qwen3-0.6B-GGUF",
                    "max_context_window": 40960,
                }
            ],
        ),
    ]
    mock_cls.return_value = client

    ok = LemonadeManager.ensure_ready(min_context_size=65536, quiet=True)

    assert ok is True
    kwargs = client.load_model.call_args.kwargs
    assert kwargs.get("ctx_size") == 40960
    assert LemonadeManager.get_context_size() == 40960


# ---------------------------------------------------------------------------
# Case 11 — a known ceiling below the request must not trigger a reload
#           storm: once discovered, subsequent ensure_ready() calls accept
#           the capped reality instead of retrying forever (#2992).
# ---------------------------------------------------------------------------


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_known_ceiling_stops_repeat_reload_attempts(mock_cls):
    client = _make_client_mock(_status(running=True, context_size=0, loaded_models=[]))
    client.get_model_max_context_window.return_value = 40960
    loaded = _status(
        running=True,
        context_size=65536,
        loaded_models=[
            {
                "id": "Gemma-4-E4B-it-GGUF",
                "model_name": "Gemma-4-E4B-it-GGUF",
                "max_context_window": 40960,
            }
        ],
    )
    # The third status answers the second call's re-check.
    client.get_status.side_effect = [
        _status(running=True, context_size=0, loaded_models=[]),
        loaded,
        loaded,
    ]
    mock_cls.return_value = client

    ok = LemonadeManager.ensure_ready(min_context_size=65536, quiet=True)
    assert ok is True
    assert client.load_model.call_count == 1

    # Force past the rate limiter so a second call would otherwise recheck.
    LemonadeManager._last_recheck_time = 0.0
    ok2 = LemonadeManager.ensure_ready(min_context_size=65536, quiet=True)

    assert ok2 is True
    assert client.load_model.call_count == 1, (
        "Once the model's real ceiling is known and already reached, "
        "ensure_ready must not keep retrying a reload that can't succeed."
    )


# ---------------------------------------------------------------------------
# Case 12 — unknown ceiling: no clamp, but a warning is logged (fail loudly,
#           not silently) — and the flat request still goes through.
# ---------------------------------------------------------------------------


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_idle_preload_unknown_ceiling_warns_and_proceeds_unclamped(mock_cls, caplog):
    client = _make_client_mock(_status(running=True, context_size=0, loaded_models=[]))
    client.get_model_max_context_window.return_value = None
    client.get_status.side_effect = [
        _status(running=True, context_size=0, loaded_models=[]),
        _status(
            running=True,
            context_size=32768,
            loaded_models=[{"id": "Gemma-4-E4B-it-GGUF"}],
        ),
    ]
    mock_cls.return_value = client

    with caplog.at_level("WARNING", logger="gaia.llm.lemonade_manager"):
        ok = LemonadeManager.ensure_ready(min_context_size=32768, quiet=True)

    assert ok is True
    kwargs = client.load_model.call_args.kwargs
    assert kwargs.get("ctx_size") == 32768
    assert any(
        "max_context_window" in rec.message for rec in caplog.records
    ), "Missing ceiling must be surfaced, not silently assumed absent (#2992)."


# ---------------------------------------------------------------------------
# Case 13 — the clamp applies under the NPU profile too, not just GPU_CTX_SIZE
# ---------------------------------------------------------------------------


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_idle_preload_clamps_under_npu_profile(mock_cls):
    """NPU_CTX_SIZE (32768) is the requested value here — a ceiling below it
    (16384) must clamp exactly like the GPU/CPU 65536 case. The clamp helper
    is profile-agnostic, but this pins the NPU-scale number explicitly so a
    future regression that special-cases GPU_CTX_SIZE gets caught."""
    client = _make_client_mock(_status(running=True, context_size=0, loaded_models=[]))
    client.get_model_max_context_window.return_value = 16384
    client.get_status.side_effect = [
        _status(running=True, context_size=0, loaded_models=[]),
        _status(
            running=True,
            context_size=32768,
            loaded_models=[{"id": "Gemma-4-E4B-it-GGUF", "max_context_window": 16384}],
        ),
    ]
    mock_cls.return_value = client

    ok = LemonadeManager.ensure_ready(min_context_size=32768, quiet=True)

    assert ok is True
    kwargs = client.load_model.call_args.kwargs
    assert kwargs.get("ctx_size") == 16384
    assert LemonadeManager.get_context_size() == 16384


# ---------------------------------------------------------------------------
# Case 14 — a model already loaded reporting an ECHOED ctx_size that already
#           satisfies min_context_size must still be cross-checked against
#           its real ceiling. Found via hardware verification: Lemonade will
#           report back recipe_options.ctx_size == the request even when it
#           silently capped the actual window lower, so "already sufficient"
#           must not be trusted without checking max_context_window (#2992).
# ---------------------------------------------------------------------------


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_already_sufficient_echo_is_cross_checked_against_ceiling(mock_cls):
    """A model loaded with recipe_options.ctx_size=65536 (the echo matches
    the request) but whose real max_context_window is 40960 must be
    detected and reported honestly on the very first `ensure_ready` call —
    not just on a reload-triggered path."""
    client = _make_client_mock(
        _status(
            running=True,
            context_size=65536,  # config echo already looks "sufficient"
            loaded_models=[
                {
                    "id": "Qwen3-0.6B-GGUF",
                    "model_name": "Qwen3-0.6B-GGUF",
                    "max_context_window": 40960,
                    "recipe_options": {"ctx_size": 65536},
                }
            ],
        )
    )
    client.get_model_max_context_window.return_value = 40960
    client.get_status.side_effect = [
        _status(
            running=True,
            context_size=65536,
            loaded_models=[
                {
                    "id": "Qwen3-0.6B-GGUF",
                    "model_name": "Qwen3-0.6B-GGUF",
                    "max_context_window": 40960,
                    "recipe_options": {"ctx_size": 65536},
                }
            ],
        ),
        _status(
            running=True,
            context_size=40960,
            loaded_models=[
                {
                    "id": "Qwen3-0.6B-GGUF",
                    "model_name": "Qwen3-0.6B-GGUF",
                    "max_context_window": 40960,
                }
            ],
        ),
    ]
    mock_cls.return_value = client

    ok = LemonadeManager.ensure_ready(min_context_size=65536, quiet=True)

    assert ok is True
    assert LemonadeManager.get_context_size() == 40960, (
        "A config echo that merely repeats the request must never be "
        "trusted as 'sufficient' without checking the model's real ceiling."
    )
    # The model is already at its honest ceiling (40960) — reloading it at
    # the same clamped value cannot change anything and must not be
    # attempted (#2992).
    client.load_model.assert_not_called()


# ---------------------------------------------------------------------------
# Case 15 — a reload that CANNOT raise the effective context (resident model
#           already at its known ceiling) must not fire at all: no
#           load_model call, no "Reloading..." message, just the honest
#           capped-context report emitted exactly once.
# ---------------------------------------------------------------------------


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_reload_skipped_when_already_at_known_ceiling(mock_cls, caplog):
    """Qwen3-0.6B-GGUF already resident at its real ceiling (40960), GPU
    profile requests 65536: a reload can only reproduce the identical
    40960 result, so it must be skipped entirely — not attempted once."""
    client = _make_client_mock(
        _status(
            running=True,
            context_size=40960,
            loaded_models=[
                {
                    "id": "Qwen3-0.6B-GGUF",
                    "model_name": "Qwen3-0.6B-GGUF",
                    "max_context_window": 40960,
                    "recipe_options": {"ctx_size": 40960},
                }
            ],
        )
    )
    client.get_model_max_context_window.return_value = 40960
    client.get_status.return_value = _status(
        running=True,
        context_size=40960,
        loaded_models=[
            {
                "id": "Qwen3-0.6B-GGUF",
                "model_name": "Qwen3-0.6B-GGUF",
                "max_context_window": 40960,
                "recipe_options": {"ctx_size": 40960},
            }
        ],
    )
    mock_cls.return_value = client

    with caplog.at_level("WARNING", logger="gaia.llm.lemonade_manager"):
        ok = LemonadeManager.ensure_ready(min_context_size=65536, quiet=True)

    assert ok is True
    client.load_model.assert_not_called()
    capped_msgs = [
        rec.message
        for rec in caplog.records
        if "capped by" in rec.message and "trained context" in rec.message
    ]
    assert (
        len(capped_msgs) == 1
    ), f"Expected exactly one honest capped-context report, got {capped_msgs}"
    assert LemonadeManager.get_context_size() == 40960


# ---------------------------------------------------------------------------
# Case 16 — the ceiling message must NOT reuse print_context_message's
# server-remediation text (stop the server, restart it) — none of that can
# raise a GGUF's trained context. It must instead name the shortfall as a
# property of the model and point at the only real remedy: a bigger model.
# ---------------------------------------------------------------------------


def test_print_ceiling_message_has_no_server_remediation_text():
    stderr_capture = StringIO()
    with patch("sys.stderr", stderr_capture):
        LemonadeManager.print_ceiling_message(40960, 65536)

    output = stderr_capture.getvalue()
    assert "To fix this issue" not in output
    assert "Stop the Lemonade server" not in output
    assert "gaia init" not in output
    assert "40960" in output
    assert "65536" in output
    assert "trained context" in output
    assert "larger trained context" in output


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_first_discovery_of_ceiling_skips_restart_advice(mock_cls, capsys):
    """A reload that *just discovered* the ceiling (not one already known
    before the attempt) must not fall through to "Restart Lemonade Server"
    — that advice cannot raise a GGUF's trained context either, and the
    reload path already printed the correct ceiling message once (#2992)."""
    client = _make_client_mock(
        _status(
            running=True,
            context_size=8192,
            loaded_models=[{"id": "Qwen3-0.6B-GGUF", "model_name": "Qwen3-0.6B-GGUF"}],
        )
    )
    # Ceiling unresolved before the reload, discovered only afterwards.
    client.get_model_max_context_window.side_effect = [None, None, 40960]
    client.get_status.side_effect = [
        _status(
            running=True,
            context_size=8192,
            loaded_models=[{"id": "Qwen3-0.6B-GGUF", "model_name": "Qwen3-0.6B-GGUF"}],
        ),
        _status(
            running=True,
            context_size=40960,
            loaded_models=[
                {
                    "id": "Qwen3-0.6B-GGUF",
                    "model_name": "Qwen3-0.6B-GGUF",
                    "max_context_window": 40960,
                    "recipe_options": {"ctx_size": 40960},
                }
            ],
        ),
    ]
    mock_cls.return_value = client

    # Count only what the user sees: a stray log handler can write to stderr too.
    with patch.object(LemonadeManager, "_log"):
        ok = LemonadeManager.ensure_ready(min_context_size=65536, quiet=False)
    captured = capsys.readouterr()
    output = captured.out + captured.err

    assert ok is True
    assert "Restart Lemonade Server" not in output
    assert "To fix this issue" not in output
    assert LemonadeManager.get_context_size() == 40960
    # The reload path already announced the cap once — the fall-through
    # must not print a second, separate ceiling message.
    assert (
        output.count("trained context") == 1
    ), f"Expected exactly one ceiling announcement, got:\n{output}"


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_ceiling_does_not_stick_after_switching_to_a_roomier_model(mock_cls):
    """A long-lived process (e.g. gaia.ui.server) caches a small model's
    ceiling, then the server switches to a model with real headroom. The
    cached ceiling must not keep capping `_context_size` forever just
    because it was true for the PREVIOUS model (#2992)."""
    client = _make_client_mock(
        _status(
            running=True,
            context_size=40960,
            loaded_models=[
                {
                    "id": "Qwen3-0.6B-GGUF",
                    "model_name": "Qwen3-0.6B-GGUF",
                    "max_context_window": 40960,
                    "recipe_options": {"ctx_size": 40960},
                }
            ],
        )
    )
    client.get_model_max_context_window.return_value = 40960
    mock_cls.return_value = client

    ok = LemonadeManager.ensure_ready(min_context_size=65536, quiet=True)
    assert ok is True
    assert LemonadeManager.get_context_size() == 40960
    assert LemonadeManager._context_ceiling == 40960
    assert LemonadeManager._context_ceiling_model == "Qwen3-0.6B-GGUF"

    # The server switches to a roomier model. Force past the rate limiter
    # so the next ensure_ready() call actually re-checks live status
    # instead of trusting the stale small-model ceiling.
    LemonadeManager._last_recheck_time = 0.0
    client.get_model_max_context_window.return_value = 131072
    client.get_status.return_value = _status(
        running=True,
        context_size=65536,
        loaded_models=[
            {
                "id": "Gemma-4-E4B-it-GGUF",
                "model_name": "Gemma-4-E4B-it-GGUF",
                "max_context_window": 131072,
                "recipe_options": {"ctx_size": 65536},
            }
        ],
    )

    ok2 = LemonadeManager.ensure_ready(min_context_size=65536, quiet=True)

    assert ok2 is True
    assert LemonadeManager.get_context_size() == 65536, (
        "The new model's real (larger) context must replace the stale "
        "cached ceiling from the previously loaded model."
    )
    assert LemonadeManager._context_ceiling_model == "Gemma-4-E4B-it-GGUF"


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_ensure_ready_ceiling_path_prints_no_server_remediation(mock_cls):
    """End-to-end through `ensure_ready`, not just the message function
    directly: a model already at its known ceiling must surface the
    model-property message on stderr, never the "stop the server / restart
    it" text meant for an actually-too-small server configuration."""
    client = _make_client_mock(
        _status(
            running=True,
            context_size=40960,
            loaded_models=[
                {
                    "id": "Qwen3-0.6B-GGUF",
                    "model_name": "Qwen3-0.6B-GGUF",
                    "max_context_window": 40960,
                    "recipe_options": {"ctx_size": 40960},
                }
            ],
        )
    )
    client.get_model_max_context_window.return_value = 40960
    client.get_status.return_value = _status(
        running=True,
        context_size=40960,
        loaded_models=[
            {
                "id": "Qwen3-0.6B-GGUF",
                "model_name": "Qwen3-0.6B-GGUF",
                "max_context_window": 40960,
                "recipe_options": {"ctx_size": 40960},
            }
        ],
    )
    mock_cls.return_value = client

    stderr_capture = StringIO()
    with patch("sys.stderr", stderr_capture):
        ok = LemonadeManager.ensure_ready(min_context_size=65536, quiet=False)

    output = stderr_capture.getvalue()
    assert ok is True
    assert "To fix this issue" not in output
    assert "Stop the Lemonade server" not in output
    assert "trained context is 40960 tokens" in output
    assert "larger trained context" in output


# ---------------------------------------------------------------------------
# Case 17 — only a non-LLM model loaded: init path must preload a real LLM
# ---------------------------------------------------------------------------


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_only_non_llm_model_loaded_triggers_preload(mock_cls):
    """A transcription model is not a chat model. The loose "not an image
    model" check counted it as an LLM, so GAIA skipped the preload and ran
    with nothing to answer from."""
    client = _make_client_mock(
        _status(running=True, context_size=0, loaded_models=[TRANSCRIPTION_MODEL])
    )
    client.get_status.side_effect = [
        _status(running=True, context_size=0, loaded_models=[TRANSCRIPTION_MODEL]),
        _status(
            running=True,
            context_size=32768,
            loaded_models=[
                TRANSCRIPTION_MODEL,
                {"id": "Gemma-4-E4B-it-GGUF", "type": "llm"},
            ],
        ),
    ]
    mock_cls.return_value = client

    ok = LemonadeManager.ensure_ready(min_context_size=32768, quiet=True)

    assert ok is True
    client.load_model.assert_called_once()
    assert client.load_model.call_args.kwargs.get("ctx_size") == 32768


# ---------------------------------------------------------------------------
# Case 18 — only a non-LLM model loaded on re-check: warn loudly, never assume
# ---------------------------------------------------------------------------


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_recheck_with_only_non_llm_model_warns_loudly(mock_cls, caplog, capsys):
    """On the already-initialised re-check path, a non-LLM-only server reports
    context_size=0. That must produce an actionable warning — not a silent
    "context is fine" that caches min_context_size."""
    client = _make_client_mock(
        _status(running=True, context_size=0, loaded_models=[TRANSCRIPTION_MODEL])
    )
    mock_cls.return_value = client

    LemonadeManager._initialized = True
    LemonadeManager._context_size = 0
    LemonadeManager._last_recheck_time = 0.0

    with caplog.at_level(logging.WARNING, logger="gaia.llm.lemonade_manager"):
        ok = LemonadeManager.ensure_ready(min_context_size=32768, quiet=False)

    assert ok is True
    client.load_model.assert_not_called()

    # The loud part: what failed, what to do, where to look.
    for surface in (caplog.text, capsys.readouterr().err):
        assert "no LLM loaded" in surface
        assert "Whisper-Large-v3-Turbo" in surface
        assert "gaia init" in surface
        assert "log has the full error" in surface

    # The silent part that must NOT happen: caching min_context_size as if a
    # chat model were up.
    assert LemonadeManager.get_context_size() == 0


# ---------------------------------------------------------------------------
# Case 19 — the shared predicate is the single source of truth
# ---------------------------------------------------------------------------


def test_is_llm_model_entry_rejects_non_llm_types():
    from gaia.llm.lemonade_client import is_llm_model_entry

    assert is_llm_model_entry({"type": "llm"}) is True
    assert is_llm_model_entry(TRANSCRIPTION_MODEL) is False
    assert is_llm_model_entry({"type": "embedding"}) is False
    assert is_llm_model_entry({"type": "image"}) is False
    # Catalog-derived rows carry no ``type`` — fall back to labels.
    assert is_llm_model_entry({"id": "Gemma-4-E4B-it-GGUF"}) is True
    assert is_llm_model_entry({"labels": ["embeddings"]}) is False
    # Explicit JSON null for labels must not raise TypeError.
    assert is_llm_model_entry({"id": "X", "labels": None}) is True


@pytest.mark.parametrize(
    "configured,expected",
    [
        ("user.Qwen3.8-Flash-Next-GGUF", "user.Qwen3.8-Flash-Next-GGUF"),
    ],
)
@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_idle_preload_loads_this_machines_default_model(mock_cls, configured, expected):
    """On a PC whose `gaia init` picked a larger model, the idle-server preload
    must seed that model — not download and load Gemma the agent never uses."""
    from gaia.config import GaiaConfig

    cfg = GaiaConfig()
    cfg.default_model = configured
    cfg.save()
    client = _make_client_mock(_status(running=True, context_size=0, loaded_models=[]))
    client.get_status.side_effect = [
        _status(running=True, context_size=0, loaded_models=[]),
        _status(running=True, context_size=65536, loaded_models=[{"id": expected}]),
    ]
    mock_cls.return_value = client

    assert LemonadeManager.ensure_ready(min_context_size=65536, quiet=True) is True
    assert client.load_model.call_args.args[0] == expected


# ---------------------------------------------------------------------------
# A cloud chat model never seeds a local one
# ---------------------------------------------------------------------------

CLOUD_MODEL = "fireworks.deepseek-v4p1-flash"


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_cloud_model_on_idle_server_loads_nothing(mock_cls, caplog):
    """The Agent UI on a Fireworks model must not load Gemma at boot."""
    client = _make_client_mock(_status(running=True, context_size=0, loaded_models=[]))
    mock_cls.return_value = client

    with caplog.at_level(logging.DEBUG, logger="gaia.llm.lemonade_manager"):
        ok = LemonadeManager.ensure_ready(
            min_context_size=0, quiet=True, model=CLOUD_MODEL
        )

    assert ok is True
    client.load_model.assert_not_called()
    assert LemonadeManager.get_base_url() == client.base_url
    assert any(
        "not preloading" in r.getMessage() and CLOUD_MODEL in r.getMessage()
        for r in caplog.records
    )


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_cloud_default_model_loads_nothing(mock_cls):
    """No model passed and default_model is cloud: the CLI must not seed Gemma."""
    from gaia.config import GaiaConfig

    cfg = GaiaConfig()
    cfg.default_model = CLOUD_MODEL
    cfg.save()
    client = _make_client_mock(_status(running=True, context_size=0, loaded_models=[]))
    mock_cls.return_value = client

    assert LemonadeManager.ensure_ready(quiet=True) is True
    client.load_model.assert_not_called()


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_cloud_caller_repeat_calls_skip_status_and_warnings(mock_cls, caplog):
    """A cloud caller's later calls neither re-probe nor warn "no LLM loaded"."""
    client = _make_client_mock(_status(running=True, context_size=0, loaded_models=[]))
    mock_cls.return_value = client

    LemonadeManager.ensure_ready(quiet=True, model=CLOUD_MODEL)
    probes = client.get_status.call_count
    with caplog.at_level(logging.WARNING):
        assert LemonadeManager.ensure_ready(quiet=True, model=CLOUD_MODEL) is True

    assert client.get_status.call_count == probes
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    client.load_model.assert_not_called()


# Lemonade keeps cloud keys in memory only, so a server this process just
# reached may have none: without a replay every gateway model 404s.
GATEWAY_MODEL = "amd.DeepSeek-V4.1-Flash"


@pytest.mark.parametrize("model", [CLOUD_MODEL, GATEWAY_MODEL])
@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_cloud_caller_replays_the_kept_key(mock_cls, model):
    client = _make_client_mock(_status(running=True, context_size=0, loaded_models=[]))
    mock_cls.return_value = client

    assert LemonadeManager.ensure_ready(quiet=True, model=model) is True

    client._replay_cloud_key.assert_called_once_with(model)


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_cloud_key_is_replayed_after_an_autostart(mock_cls):
    client = _make_client_mock(_status(running=False))
    client.get_status.side_effect = [
        _status(running=False),
        _status(running=True, context_size=0, loaded_models=[]),
    ]
    mock_cls.return_value = client

    with patch.object(LemonadeManager, "_autostart", return_value=True) as start:
        assert LemonadeManager.ensure_ready(quiet=True, model=GATEWAY_MODEL) is True

    start.assert_called_once()
    client._replay_cloud_key.assert_called_once_with(GATEWAY_MODEL)


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_cloud_key_is_not_replayed_when_the_autostart_fails(mock_cls):
    client = _make_client_mock(_status(running=False))
    mock_cls.return_value = client

    with patch.object(LemonadeManager, "_autostart", return_value=False):
        assert LemonadeManager.ensure_ready(quiet=True, model=GATEWAY_MODEL) is False

    client._replay_cloud_key.assert_not_called()


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_cloud_key_replay_runs_once_per_ready_server(mock_cls):
    client = _make_client_mock(_status(running=True, context_size=0, loaded_models=[]))
    mock_cls.return_value = client

    LemonadeManager.ensure_ready(quiet=True, model=GATEWAY_MODEL)
    LemonadeManager.ensure_ready(quiet=True, model=GATEWAY_MODEL)

    client._replay_cloud_key.assert_called_once()


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_local_caller_never_replays_a_cloud_key(mock_cls):
    client = _make_client_mock(_status(running=True, context_size=0, loaded_models=[]))
    client.get_status.side_effect = [
        _status(running=True, context_size=0, loaded_models=[]),
        _status(
            running=True,
            context_size=65536,
            loaded_models=[{"id": "Gemma-4-E4B-it-GGUF"}],
        ),
    ]
    mock_cls.return_value = client

    LemonadeManager.ensure_ready(
        min_context_size=65536, quiet=True, model="Gemma-4-E4B-it-GGUF"
    )

    client._replay_cloud_key.assert_not_called()


@patch("gaia.llm.cloud_keys.ensure_authenticated")
@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_failed_key_replay_still_leaves_the_server_ready(mock_cls, ensure_auth, caplog):
    """The replay is best-effort: the turn's own 404 then names the model."""
    import types as _types

    from gaia.llm.cloud_keys import CloudKeyError
    from gaia.llm.lemonade_client import LemonadeClient as RealClient

    client = _make_client_mock(_status(running=True, context_size=0, loaded_models=[]))
    client.model = None
    client.log = logging.getLogger("gaia.llm.lemonade_client")
    client.cloud_model_provider.return_value = "amd"
    client._replay_cloud_key = _types.MethodType(RealClient._replay_cloud_key, client)
    ensure_auth.side_effect = CloudKeyError("no kept key")
    mock_cls.return_value = client

    with caplog.at_level(logging.WARNING, logger="gaia.llm.lemonade_client"):
        assert LemonadeManager.ensure_ready(quiet=True, model=GATEWAY_MODEL) is True

    ensure_auth.assert_called_once_with("amd", client=client)
    assert any("no kept key" in r.getMessage() for r in caplog.records)


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_local_caller_after_cloud_caller_still_gets_preload(mock_cls):
    """Switching the UI from a cloud to a local model keeps the #839 preload."""
    client = _make_client_mock(_status(running=True, context_size=0, loaded_models=[]))
    client.get_status.side_effect = [
        _status(running=True, context_size=0, loaded_models=[]),  # cloud caller
        _status(running=True, context_size=0, loaded_models=[]),  # local init
        _status(
            running=True,
            context_size=65536,
            loaded_models=[{"id": "Gemma-4-E4B-it-GGUF"}],
        ),
    ]
    mock_cls.return_value = client

    LemonadeManager.ensure_ready(quiet=True, model=CLOUD_MODEL)
    client.load_model.assert_not_called()

    assert (
        LemonadeManager.ensure_ready(
            min_context_size=65536, quiet=True, model="Gemma-4-E4B-it-GGUF"
        )
        is True
    )
    client.load_model.assert_called_once()
    assert client.load_model.call_args.args[0] == "Gemma-4-E4B-it-GGUF"
    assert client.load_model.call_args.kwargs["ctx_size"] == 65536


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_reachability_check_preloads_selected_local_model_at_its_window(mock_cls):
    """``min_context_size=0`` (the UI boot check) used to seed the default model
    at ctx_size=0 — Lemonade's own small default. A local selection is seeded
    at its own window instead, so the first chat does not reload it."""
    from gaia.llm.lemonade_client import resolve_ctx_size

    selected = "user.Qwen3.8-Flash-Next-GGUF"
    client = _make_client_mock(_status(running=True, context_size=0, loaded_models=[]))
    client.get_status.side_effect = [
        _status(running=True, context_size=0, loaded_models=[]),
        _status(running=True, context_size=65536, loaded_models=[{"id": selected}]),
    ]
    mock_cls.return_value = client

    assert (
        LemonadeManager.ensure_ready(min_context_size=0, quiet=True, model=selected)
        is True
    )

    client.load_model.assert_called_once()
    assert client.load_model.call_args.args[0] == selected
    ctx = client.load_model.call_args.kwargs["ctx_size"]
    assert ctx == resolve_ctx_size(model=selected) and ctx > 0


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_preload_false_is_reachability_only(mock_cls, caplog):
    """``preload=False`` (the UI boot check) loads and downloads nothing on an
    idle server, and leaves the manager for the next caller to initialise."""
    client = _make_client_mock(_status(running=True, context_size=0, loaded_models=[]))
    mock_cls.return_value = client

    with caplog.at_level(logging.INFO, logger="gaia.llm.lemonade_manager"):
        ok = LemonadeManager.ensure_ready(min_context_size=0, quiet=True, preload=False)

    assert ok is True
    client.load_model.assert_not_called()
    assert LemonadeManager._initialized is False
    assert any("preload disabled" in r.getMessage() for r in caplog.records)


@patch("gaia.llm.lemonade_manager.LemonadeClient")
def test_local_caller_on_cloud_default_machine_still_preloads(mock_cls):
    """An agent pinned to a local model must keep its preload even when
    default_model is cloud — the caller's model decides, not the config."""
    from gaia.config import GaiaConfig

    cfg = GaiaConfig()
    cfg.default_model = CLOUD_MODEL
    cfg.save()
    local = "gemma4-it-e2b-FLM"
    client = _make_client_mock(_status(running=True, context_size=0, loaded_models=[]))
    client.get_status.side_effect = [
        _status(running=True, context_size=0, loaded_models=[]),
        _status(running=True, context_size=32768, loaded_models=[{"id": local}]),
    ]
    mock_cls.return_value = client

    assert (
        LemonadeManager.ensure_ready(min_context_size=32768, quiet=True, model=local)
        is True
    )
    assert client.load_model.call_args.args[0] == local
    assert client.load_model.call_args.kwargs["ctx_size"] == 32768
