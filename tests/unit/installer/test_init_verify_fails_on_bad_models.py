# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""`gaia init` must not report success when model verification finds broken models.

Model verification used to print remove-and-redownload instructions for a model
that failed its inference test and then return success, so `gaia init` exited 0
with a model that could not answer. The softer cases — Lemonade not reporting
the context size it loaded, and Windows Installer's process check failing —
must stay non-fatal but be visible.
"""

import io
import logging
import subprocess
import threading
from unittest.mock import MagicMock, patch

import pytest

from gaia.installer.init_command import InitCommand, MemoryShortfall
from gaia.installer.lemonade_installer import LemonadeInstaller
from gaia.ui.build import WebuiBuildResult, WebuiBuildStatus


@pytest.fixture(autouse=True)
def _isolate_remote_env(monkeypatch):
    """Strip LEMONADE_BASE_URL so InitCommand doesn't auto-flip to remote mode."""
    monkeypatch.delenv("LEMONADE_BASE_URL", raising=False)


@pytest.fixture(autouse=True)
def _fixed_window(monkeypatch):
    """The mocked server and config report no memory; size every window at 64K."""
    monkeypatch.setattr(
        "gaia.llm.lemonade_client.resolve_ctx_size", lambda *_a, **_k: 65536
    )
    monkeypatch.setattr(
        "gaia.llm.lemonade_client.fit_ctx_to_free_memory",
        lambda _model, ctx, *_a, **_k: ctx,
    )


def _healthy_client():
    client = MagicMock()
    client.health_check.return_value = {"status": "ok"}
    client.check_model_available.return_value = True
    return client


def _run_init(inference, config_cls=None):
    """Run `gaia init --profile minimal --yes` with every step but verification stubbed."""
    cmd = InitCommand(profile="minimal", yes=True)
    config_cls = config_cls or MagicMock()
    config_cls.load.return_value.vision_model = None
    config_cls.load.return_value.llamacpp_backend = None
    with (
        patch.object(cmd, "_ensure_lemonade_ready", return_value=True),
        patch.object(cmd, "_download_models", return_value=True),
        patch.object(cmd, "_test_model_inference", side_effect=inference),
        patch.object(cmd, "_test_vision", return_value=(True, None)),
        patch(
            "gaia.ui.build.ensure_webui_built",
            return_value=WebuiBuildResult(status=WebuiBuildStatus.SKIPPED),
        ),
        patch("gaia.config.GaiaConfig", config_cls),
        patch(
            "gaia.llm.lemonade_client.LemonadeClient", return_value=_healthy_client()
        ),
        patch(
            "gaia.llm.lemonade_manager.LemonadeManager.ensure_ready",
            return_value=True,
        ),
        patch("sys.stdout", new_callable=io.StringIO) as stdout,
    ):
        rc = cmd.run()
    return rc, stdout.getvalue()


def test_failed_model_makes_init_exit_nonzero_with_fix_steps():
    rc, out = _run_init(lambda _client, _model: (False, "llama-server crashed"))

    assert rc == 1
    assert "llama-server crashed" in out
    assert "gaia init --profile minimal --force-models --yes" in out
    assert "gaia uninstall" not in out
    assert "Model verification failed for:" in out
    assert "GAIA initialization complete!" not in out


def test_failed_verification_still_saves_the_profile():
    """A transient verification failure must not leave the user on the default profile."""
    config_cls = MagicMock()
    saved = MagicMock(default_model=None)
    config_cls.update.side_effect = lambda mutate, **_kw: mutate(saved)
    rc, out = _run_init(lambda _client, _model: (False, "timed out"), config_cls)

    assert rc == 1
    config_cls.update.assert_called_once()
    assert saved.profile == "minimal"
    assert "re-run `gaia init` first" in out


def test_all_models_passing_keeps_init_successful():
    rc, out = _run_init(lambda _client, _model: (True, None))

    assert rc == 0
    assert "Model verification failed" not in out


def _verify(profile, inference):
    cmd = InitCommand(profile=profile, yes=True)
    cmd.console = MagicMock()

    def _fake(client, model_id):
        return inference(cmd, model_id)

    with (
        patch(
            "gaia.llm.lemonade_client.LemonadeClient", return_value=_healthy_client()
        ),
        patch(
            "gaia.llm.lemonade_manager.LemonadeManager.ensure_ready",
            return_value=True,
        ),
        patch.object(cmd, "_test_model_inference", side_effect=_fake),
        patch.object(cmd, "_test_vision", return_value=(True, None)),
    ):
        result = cmd._verify_setup()
    printed = "\n".join(
        str(c.args[0]) for c in cmd.console.print.call_args_list if c.args
    )
    return result, printed


def test_unverified_context_passes_with_actionable_warning():
    def llm_no_ctx(cmd, _model_id):
        cmd._ctx_verified = None
        return (True, None)

    result, printed = _verify("chat", llm_no_ctx)

    assert result is True
    assert "did not report a context size" in printed
    assert "re-run `gaia init --profile chat --yes`" in printed


def test_unreported_ctx_size_is_logged(caplog):
    cmd = InitCommand(profile="chat", yes=True)
    client = MagicMock()
    client.check_model_loaded.return_value = False
    client.health_check.return_value = {
        "all_models_loaded": [
            {"model_name": "Gemma-4-E4B-it-GGUF", "type": "llm", "recipe_options": {}}
        ]
    }
    client.chat_completions.return_value = {"choices": [{"message": {"content": "ok"}}]}

    with caplog.at_level(logging.WARNING, logger="gaia.installer.init_command"):
        ok, error = cmd._test_model_inference(client, "Gemma-4-E4B-it-GGUF")

    assert (ok, error) == (True, None)
    assert cmd._ctx_verified is None
    assert any(
        "did not report ctx_size for Gemma-4-E4B-it-GGUF" in r.getMessage()
        for r in caplog.records
    )


def test_msi_check_failure_is_announced_not_silent(caplog, capsys):
    installer = LemonadeInstaller()
    installer.system = "windows"

    with (
        patch(
            "subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd="tasklist", timeout=5),
        ),
        caplog.at_level(logging.WARNING, logger="gaia.installer.lemonade_installer"),
    ):
        assert installer.wait_for_msi_mutex(timeout=5) is True

    assert "Could not check for other Windows Installer operations" in (
        capsys.readouterr().out
    )
    assert any("msiexec" in r.getMessage() for r in caplog.records)


_SHORT = MemoryShortfall(
    "Not enough free memory to load Gemma-4-E4B-it-GGUF with a 32,768-token "
    "window: it needs about 7.8 GB and only 6.1 GB is free."
)


def test_a_model_short_of_memory_is_not_called_corrupted():
    """rc10 on a 16 GB Mac: told to delete every model for a memory shortfall."""
    rc, out = _run_init(lambda _client, _model: (False, _SHORT))
    out = " ".join(out.split())  # Rich wraps the console at its own width.

    assert rc == 1
    assert "not have enough free memory" in out
    assert "nothing needs re-downloading" in out
    assert "may be corrupted" not in out
    assert "--force-models" not in out


def test_a_broken_model_beside_a_short_one_still_gets_the_re_download_steps():
    def inference(_client, model_id):
        if "embed" in model_id:
            return (False, "Empty embedding")
        return (False, _SHORT)

    cmd = InitCommand(profile="chat", yes=True)
    cmd.console = MagicMock()
    with (
        patch(
            "gaia.llm.lemonade_client.LemonadeClient", return_value=_healthy_client()
        ),
        patch(
            "gaia.llm.lemonade_manager.LemonadeManager.ensure_ready",
            return_value=True,
        ),
        patch.object(cmd, "_test_model_inference", side_effect=inference),
    ):
        assert cmd._verify_setup() is False
    printed = "\n".join(
        str(c.args[0]) for c in cmd.console.print.call_args_list if c.args
    )
    assert "not have enough free memory" in printed
    assert "may be corrupted" in printed
    assert "embeddinggemma" in printed.split("may be corrupted")[1]


def test_a_load_refused_for_memory_comes_back_whole_and_marked():
    from gaia.llm.lemonade_client import InsufficientMemoryError

    message = "Not enough free memory to load X: " + "detail " * 30
    client = MagicMock()
    client.load_model.side_effect = InsufficientMemoryError(message)
    cmd = InitCommand(profile="minimal", yes=True)

    ok, error = cmd._test_model_inference(client, "Gemma-4-E4B-it-GGUF")

    assert ok is False
    assert isinstance(error, MemoryShortfall)
    assert error == message


def test_the_cache_folder_is_found_whatever_its_case(tmp_path):
    """The hub stores Gemma as models--unsloth--gemma-4-E4B-it-GGUF."""
    (tmp_path / "models--unsloth--gemma-4-E4B-it-GGUF").mkdir()

    with patch("gaia.installer.init_command._hf_hub_cache", return_value=str(tmp_path)):
        _result, printed = _verify(
            "chat", lambda _cmd, _model: (False, "llama-server crashed")
        )

    assert "models--unsloth--gemma-4-E4B-it-GGUF" in printed


def _verify_one_model_that_reads_images(image_ok):
    """(result, printed lines, successes, warnings, errors) for one model and its image test."""
    cmd = InitCommand(profile="minimal", yes=True)
    cmd.console = MagicMock()
    successes, warnings, errors = [], [], []
    cmd._print_success = successes.append
    cmd._print_warning, cmd._print_error = warnings.append, errors.append
    with (
        patch(
            "gaia.llm.lemonade_client.LemonadeClient", return_value=_healthy_client()
        ),
        patch(
            "gaia.llm.lemonade_manager.LemonadeManager.ensure_ready",
            return_value=True,
        ),
        patch.object(cmd, "_test_model_inference", return_value=(True, None)),
        patch.object(cmd, "_vision_test_model", return_value="Gemma-4-E4B-it-GGUF"),
        patch.object(
            cmd,
            "_test_vision",
            return_value=(image_ok, None if image_ok else "answered blue"),
        ),
        patch(
            "gaia.installer.init_command.INIT_PROFILES",
            {"minimal": {"models": ["Gemma-4-E4B-it-GGUF"]}},
        ),
    ):
        result = cmd._verify_setup()
    printed = "\n".join(
        str(c.args[0]) for c in cmd.console.print.call_args_list if c.args
    )
    return result, printed, successes, warnings, errors


def test_a_passed_image_test_is_shown_so_the_count_adds_up():
    ok, printed, successes, _, _ = _verify_one_model_that_reads_images(True)
    assert ok is True
    assert printed.count("✓") == 2
    assert "reads images" in printed
    assert successes[-1] == "All 2 check(s) passed"


def test_a_failed_image_test_is_counted_and_not_called_corrupted():
    """One model, loaded fine, failed its image test: 1 of 2 checks, no re-download."""
    ok, printed, _, warnings, errors = _verify_one_model_that_reads_images(False)
    assert ok is False
    assert "Checks passed: 1 of 2" in warnings
    assert "failed the image test" in printed
    assert "may be corrupted" not in printed
    assert "Not found in cache" not in printed
    assert "--force-models" not in printed
    assert errors and "nothing needs re-downloading" in errors[-1]


def _refused():
    from gaia.llm.lemonade_client import ADMIN_KEY_REQUIRED, AdminKeyRequiredError

    return AdminKeyRequiredError(ADMIN_KEY_REQUIRED)


def test_a_load_the_server_refuses_for_its_admin_key_comes_back_whole_and_marked():
    """#10220: the remedy names the admin key; cutting it at 100 characters lost it."""
    from gaia.installer.init_command import ServerRefused, kind_of_test_failure
    from gaia.llm.lemonade_client import ADMIN_KEY_REQUIRED

    client = MagicMock()
    client.load_model.side_effect = _refused()
    cmd = InitCommand(profile="minimal", yes=True)

    ok, error = cmd._test_model_inference(client, "Gemma-4-E4B-it-GGUF")

    assert ok is False
    assert isinstance(error, ServerRefused)
    assert error == ADMIN_KEY_REQUIRED
    assert kind_of_test_failure(error) == "refused"


def test_a_refused_key_is_not_called_corrupted_and_still_fails_setup():
    """#10220: told to delete and re-download models the server merely refused."""
    from gaia.installer.init_command import ServerRefused

    refused = ServerRefused(str(_refused()))
    rc, out = _run_init(lambda _client, _model: (False, refused))
    out = " ".join(out.split())

    assert rc == 1
    assert "refused GAIA's key" in out
    assert "LEMONADE_ADMIN_API_KEY" in out
    assert "nothing needs re-downloading" in out
    assert "may be corrupted" not in out
    assert "--force-models" not in out


def test_the_load_check_marks_a_refused_key_too():
    """The Agent UI's load check reports the same kind, so its Retry tests again."""
    from gaia.installer.init_command import _load_model_once

    client = MagicMock()
    client.get_model_info.return_value = {"size_gb": 1.0}
    client._ensure_model_loaded.side_effect = _refused()

    load = _load_model_once(client, "Gemma-4-E4B-it-GGUF")

    assert load.loaded is False and load.kind == "refused"
    assert "LEMONADE_ADMIN_API_KEY" in load.error


def test_a_refused_context_preload_fails_the_chat_test_as_refused():
    """#10220: the context preload met the 403 first and stopped as "Verification failed"."""
    cmd = InitCommand(profile="chat", yes=True)
    cmd.console = MagicMock()
    cmd.events = MagicMock()
    errors = []
    cmd._print_error = errors.append
    client = _healthy_client()
    with (
        patch("gaia.llm.lemonade_client.LemonadeClient", return_value=client),
        patch(
            "gaia.llm.lemonade_manager.LemonadeManager.ensure_ready",
            side_effect=_refused(),
        ),
        patch("gaia.llm.lemonade_client.fit_ctx_to_free_memory", return_value=65536),
        patch.object(cmd, "_chat_model", return_value="Gemma-4-E4B-it-GGUF"),
        patch.object(cmd, "_test_model_inference") as tested,
    ):
        assert cmd._verify_setup() is False

    tested.assert_not_called()
    chat = [
        c.kwargs
        for c in cmd.events.emit.call_args_list
        if c.kwargs.get("job") == "chat"
    ]
    assert chat and chat[-1]["state"] == "failed" and chat[-1]["kind"] == "refused"
    assert "LEMONADE_ADMIN_API_KEY" in chat[-1]["error"]
    assert errors and "nothing needs re-downloading" in errors[-1]
    assert not any("Verification failed" in e for e in errors)


def test_the_preload_passes_a_refused_key_through_without_a_restart_hint():
    from gaia.llm.lemonade_client import LemonadeAuthError
    from gaia.llm.lemonade_manager import LemonadeManager

    client = MagicMock()
    client.base_url = "http://127.0.0.1:8000/api/v1"
    client.get_model_max_context_window.return_value = 131072
    client.load_model.side_effect = _refused()

    lock = threading.Lock()
    with pytest.raises(LemonadeAuthError) as raised:
        with lock:
            LemonadeManager._try_preload_with_ctx(
                client, 65536, True, lock, model="Gemma-4-E4B-it-GGUF"
            )
    assert "restart" not in str(raised.value)


def test_a_wrong_api_key_is_not_called_an_admin_key_refusal():
    """A plain 401 needs the server's regular key fixed, not its admin key."""
    from gaia.installer.init_command import ServerRefused
    from gaia.llm.lemonade_client import LemonadeAuthError

    client = MagicMock()
    client.load_model.side_effect = LemonadeAuthError(
        "Lemonade returned 401 Unauthorized."
    )
    cmd = InitCommand(profile="minimal", yes=True)

    ok, error = cmd._test_model_inference(client, "Gemma-4-E4B-it-GGUF")

    assert ok is False
    assert not isinstance(error, ServerRefused)
