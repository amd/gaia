# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""`gaia init` judges each model alone when memory is short (#7129).

Setup loads the chat model at its full window, then tests the embedder with the
chat model still resident. On a low-memory PC that test was refused for free
memory although both models fit on their own, and init exited 1.
"""

from unittest.mock import MagicMock, patch

import pytest

from gaia.installer.init_command import InitCommand, MemoryShortfall
from gaia.llm.lemonade_client import InsufficientMemoryError, LemonadeClientError

CHAT = "Qwen3-0.6B-GGUF"
EMBED = "user.embeddinggemma-300m-GGUF"
SHORT = MemoryShortfall("needs about 1.3 GB and only 1.0 GB is free")


@pytest.fixture(autouse=True)
def _gaia_owned_server(monkeypatch):
    monkeypatch.delenv("LEMONADE_BASE_URL", raising=False)
    monkeypatch.setattr(InitCommand, "_uses_saved_server", staticmethod(lambda: False))


class _Server:
    """Lemonade as /health, /unload and a load that fits only when it is alone."""

    def __init__(self, *loaded, fits_beside=()):
        self.loaded = list(loaded)
        self.fits_beside = set(fits_beside)
        self.unloaded = []
        self.client = MagicMock()
        self.client.health_check.side_effect = lambda *a, **k: {
            "status": "ok",
            "all_models_loaded": [{"model_name": m} for m in self.loaded],
        }
        self.client.unload_model.side_effect = self._unload
        self.client._wait_model_state.return_value = None

    def _unload(self, name, **_kw):
        self.unloaded.append(name)
        self.loaded.remove(name)

    def test(self, calls):
        def run(_client, model_id):
            calls.append(model_id)
            others = [m for m in self.loaded if m != model_id]
            if any(m not in self.fits_beside for m in others):
                return (False, SHORT)
            self.loaded.append(model_id)
            return (True, None)

        return run


def _cmd():
    return InitCommand(profile="gaia", yes=True)


def test_the_embedder_is_retested_alone_after_the_chat_model_is_unloaded():
    server, calls = _Server(CHAT), []
    ok, error = _cmd()._test_alone_when_short(server.test(calls), server.client, EMBED)
    assert (ok, error) == (True, None)
    assert server.unloaded == [CHAT]
    assert calls == [EMBED, EMBED]
    server.client._wait_model_state.assert_called_once_with(
        CHAT, present=False, deadline_s=pytest.approx(120.0)
    )


def test_still_short_alone_is_reported_as_a_shortfall_after_one_retry():
    server = _Server(CHAT)
    calls = []

    def never_fits(_client, model_id):
        calls.append(model_id)
        return (False, SHORT)

    ok, error = _cmd()._test_alone_when_short(never_fits, server.client, EMBED)
    assert ok is False and isinstance(error, MemoryShortfall)
    assert calls == [EMBED, EMBED]


def test_a_pass_costs_no_health_check_or_unload():
    server, calls = _Server(CHAT, fits_beside={CHAT}), []
    assert _cmd()._test_alone_when_short(server.test(calls), server.client, EMBED)[0]
    server.client.health_check.assert_not_called()
    server.client.unload_model.assert_not_called()


@pytest.mark.parametrize(
    "error", ["llama-server crashed", "Empty embedding", None], ids=str
)
def test_a_failure_that_is_not_memory_is_never_retried(error):
    server = _Server(CHAT)
    calls = []

    def broken(_client, model_id):
        calls.append(model_id)
        return (False, error)

    assert _cmd()._test_alone_when_short(broken, server.client, EMBED) == (
        False,
        error,
    )
    assert calls == [EMBED]
    server.client.unload_model.assert_not_called()


def test_with_nothing_else_loaded_the_shortfall_stands_untried():
    server, calls = _Server(), []

    def short(_client, model_id):
        calls.append(model_id)
        return (False, SHORT)

    assert _cmd()._test_alone_when_short(short, server.client, EMBED) == (
        False,
        SHORT,
    )
    assert calls == [EMBED]


@pytest.mark.parametrize("resident", [EMBED, "embeddinggemma-300m-GGUF"])
def test_the_model_under_test_is_never_unloaded_as_another(resident):
    server, calls = _Server(resident), []

    def short(_client, model_id):
        calls.append(model_id)
        return (False, SHORT)

    _cmd()._test_alone_when_short(short, server.client, EMBED)
    server.client.unload_model.assert_not_called()
    assert calls == [EMBED]


def test_a_users_own_server_keeps_its_models(monkeypatch):
    monkeypatch.setenv("LEMONADE_BASE_URL", "http://127.0.0.1:1")
    cmd = _cmd()
    assert cmd._lemonade_base_url
    server, calls = _Server(CHAT), []
    assert cmd._test_alone_when_short(server.test(calls), server.client, EMBED) == (
        False,
        SHORT,
    )
    server.client.unload_model.assert_not_called()
    assert server.loaded == [CHAT]


def test_a_saved_use_mine_server_keeps_its_models(monkeypatch):
    monkeypatch.setattr(InitCommand, "_uses_saved_server", staticmethod(lambda: True))
    server, calls = _Server(CHAT), []
    assert _cmd()._test_alone_when_short(server.test(calls), server.client, EMBED)[
        1
    ] == (SHORT)
    server.client.unload_model.assert_not_called()


def test_an_unload_that_fails_is_raised_not_swallowed():
    server = _Server(CHAT)
    server.client.unload_model.side_effect = LemonadeClientError("unload refused")
    with pytest.raises(LemonadeClientError, match="unload refused"):
        _cmd()._test_alone_when_short(server.test([]), server.client, EMBED)


def test_init_passes_on_a_low_memory_pc_where_each_model_fits_alone():
    """The real model test: the chat model ensure_ready left loaded starves the embedder."""
    server = _Server(CHAT)

    def load_model(model_id, **_kw):
        if any(m != model_id for m in server.loaded):
            raise InsufficientMemoryError(
                f"Not enough free memory to load {model_id}: needs about 1.3 GB "
                "and only 1.0 GB is free."
            )
        server.loaded.append(model_id)

    server.client.load_model.side_effect = load_model
    server.client.check_model_available.return_value = True
    server.client.check_model_loaded.side_effect = lambda m: m in server.loaded
    server.client.embeddings.return_value = {"data": [{"embedding": [0.1]}]}
    server.client.chat_completions.return_value = {
        "choices": [{"message": {"content": "ok"}}]
    }

    cmd = InitCommand(profile="minimal", yes=True)
    cmd.console = MagicMock()
    config = MagicMock()
    config.load.return_value.vision_model = None
    with (
        patch("gaia.llm.lemonade_client.LemonadeClient", return_value=server.client),
        patch(
            "gaia.llm.lemonade_manager.LemonadeManager.ensure_ready",
            return_value=True,
        ),
        patch("gaia.config.GaiaConfig", config),
        patch.object(cmd, "_test_vision", return_value=(True, None)),
        patch.object(cmd, "_chat_model", return_value=CHAT),
        patch(
            "gaia.installer.init_command.INIT_PROFILES",
            {"minimal": {"models": [EMBED], "agent": None}},
        ),
        patch(
            "gaia.installer.init_command.with_chat_model",
            lambda _profile, ids, _choice: ids,
        ),
    ):
        assert cmd._verify_setup() is True
    assert server.unloaded == [CHAT]
    assert server.loaded == [EMBED]


def test_a_retest_from_the_app_also_judges_the_model_alone():
    from gaia.installer import init_command

    server = _Server(CHAT)

    def load_model(model_id, **_kw):
        if any(m != model_id for m in server.loaded):
            raise InsufficientMemoryError(f"Not enough free memory to load {model_id}")
        server.loaded.append(model_id)

    server.client.load_model.side_effect = load_model
    server.client.embeddings.return_value = {"data": [{"embedding": [0.1]}]}
    passed, error, kind = init_command.retest_model(server.client, EMBED)
    assert (passed, error, kind) == (True, None, None)
    assert server.unloaded == [CHAT]


def test_busy_model_on_health_is_skipped_while_idle_models_unload():
    """Only idle loaded models are unloaded; an in-flight model stays loaded."""
    idle = "kokoro-v1"
    server = _Server(CHAT, idle, fits_beside={CHAT})
    server.client.health_check.side_effect = lambda *a, **k: {
        "status": "ok",
        "all_models_loaded": [
            {"model_name": m, "is_busy": m == CHAT} for m in server.loaded
        ],
    }
    calls = []
    ok, error = _cmd()._test_alone_when_short(
        server.test(calls), server.client, EMBED, active_chats=[]
    )
    assert (ok, error) == (True, None)
    assert server.unloaded == [idle]
    assert CHAT in server.loaded
    assert calls == [EMBED, EMBED]


def test_shortfall_due_to_streaming_chat_names_the_chat_instead_of_unloading():
    """Say why and name the chat when memory stays short without its model."""
    from gaia.installer.init_command import MemoryInUseShortfall, kind_of_test_failure

    server = _Server(CHAT)
    calls = []
    ok, error = _cmd()._test_alone_when_short(
        server.test(calls),
        server.client,
        EMBED,
        active_chats=[("Quarterly Plan", CHAT)],
    )
    assert ok is False
    assert isinstance(error, MemoryInUseShortfall)
    assert kind_of_test_failure(error) == "memory_in_use"
    assert error.models == (CHAT,)
    assert error.chats == ("Quarterly Plan",)
    assert CHAT in error
    assert "Quarterly Plan" in error
    assert server.unloaded == []
    assert calls == [EMBED]


def test_health_is_streaming_without_chat_names_still_protects_model():
    """Standalone `gaia init` sees `is_streaming` on `/health` and skips that model."""
    server = _Server(CHAT)
    server.client.health_check.side_effect = lambda *a, **k: {
        "status": "ok",
        "all_models_loaded": [
            {"model_name": m, "is_streaming": m == CHAT} for m in server.loaded
        ],
    }
    ok, error = _cmd()._test_alone_when_short(
        server.test([]), server.client, EMBED, active_chats=[]
    )
    assert ok is False
    assert isinstance(error, MemoryShortfall)
    assert CHAT in error
    assert "streaming" in error.lower()
    assert server.unloaded == []


def test_retest_model_reads_active_chats_from_run_manager(monkeypatch):
    from gaia.installer import init_command
    from gaia.ui import database, run_manager

    server = _Server(CHAT)

    def load_model(model_id, **_kw):
        if any(m != model_id for m in server.loaded):
            raise InsufficientMemoryError(f"Not enough free memory to load {model_id}")
        server.loaded.append(model_id)

    server.client.load_model.side_effect = load_model
    monkeypatch.setattr(
        run_manager.run_manager, "active_sessions", lambda: ["sess-1234"]
    )
    fake_db = MagicMock()
    fake_db.get_session.return_value = {"title": "Design Review", "model": CHAT}
    monkeypatch.setattr(database, "ChatDatabase", lambda: fake_db)

    passed, error, kind = init_command.retest_model(server.client, EMBED)
    assert passed is False
    assert isinstance(error, init_command.MemoryInUseShortfall)
    assert error.models == (CHAT,)
    assert error.chats == ("Design Review",)
    assert kind == "memory_in_use"
    assert CHAT in error
    assert "Design Review" in error
    assert server.unloaded == []


def test_unmatched_active_chat_model_protects_loaded_non_target_models():
    """A chat whose stored model differs from Lemonade's loaded model id still blocks unload."""
    from gaia.installer.init_command import MemoryInUseShortfall, kind_of_test_failure

    server = _Server(CHAT)
    ok, error = _cmd()._test_alone_when_short(
        server.test([]),
        server.client,
        EMBED,
        active_chats=[("Aliased Chat", "different-alias-id")],
    )
    assert ok is False
    assert isinstance(error, MemoryInUseShortfall)
    assert kind_of_test_failure(error) == "memory_in_use"
    assert "Aliased Chat" in error
    assert CHAT in error
    assert server.unloaded == []


def test_active_streaming_chats_logs_db_failure_and_keeps_fallback_entry(
    monkeypatch, caplog
):
    """DB read errors are logged (not swallowed) and preserve fallback session protection."""
    import logging

    from gaia.installer import init_command
    from gaia.ui import database, run_manager

    monkeypatch.setattr(
        run_manager.run_manager, "active_sessions", lambda: ["abcdef12-9999"]
    )

    def _boom():
        raise RuntimeError("db locked")

    monkeypatch.setattr(database, "ChatDatabase", _boom)
    with caplog.at_level(logging.WARNING):
        chats = init_command._active_streaming_chats()

    assert chats == [("chat abcdef12", None)]
    assert "Could not open chat database" in caplog.text


def test_format_in_use_shortfall_pluralizes_multiple_models():
    from gaia.installer.init_command import _format_in_use_shortfall

    err = _format_in_use_shortfall(
        EMBED, [("Model-A", ("Chat One",)), ("Model-B", ("Chat Two",))]
    )
    assert "which are in use by chats 'Chat One', 'Chat Two'" in err
    assert err.models == ("Model-A", "Model-B")
    assert err.chats == ("Chat One", "Chat Two")
