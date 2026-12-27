# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A packaged GAIA can serve the OpenAI API with a separate native executable."""

from __future__ import annotations

import sys
from argparse import Namespace
from unittest.mock import MagicMock

import pytest

from gaia.api.flagship import FROZEN_API_UNAVAILABLE, api_unavailable_reason


@pytest.fixture(params=["frozen", "wheel"])
def installed(request, monkeypatch, tmp_path):
    from gaia import version

    if request.param == "frozen":
        monkeypatch.setattr(sys, "frozen", True, raising=False)
    else:
        module = tmp_path / "site-packages" / "gaia" / "version.py"
        monkeypatch.setattr(version, "__file__", str(module))


@pytest.fixture
def no_flagship(monkeypatch):
    monkeypatch.setattr("gaia.daemon.sidecars.fetch.native_flagship", lambda: None)


def _start_args(**overrides):
    args = dict(
        subcommand="start",
        host="127.0.0.1",
        port=8080,
        no_lemonade_check=False,
        base_url=None,
        debug=False,
        show_prompts=False,
        streaming=False,
    )
    args.update(overrides)
    return Namespace(**args)


def _assert_one_honest_message(text: str) -> None:
    assert "gaiacpp" in text
    assert "gaia agent-program download" in text
    assert "pip install" not in text


def test_installed_build_without_the_agent_explains_the_remedy(installed, no_flagship):
    assert api_unavailable_reason() == FROZEN_API_UNAVAILABLE
    _assert_one_honest_message(FROZEN_API_UNAVAILABLE)


@pytest.mark.parametrize("packaged", [True, False])
def test_old_binary_is_rejected_before_api_startup(packaged, monkeypatch, tmp_path):
    from gaia.daemon.sidecars import fetch

    monkeypatch.setattr(sys, "frozen", packaged, raising=False)
    old = tmp_path / "gaiacpp"
    monkeypatch.setattr(fetch, "verified_native_flagship", lambda: old)
    monkeypatch.setattr(fetch, "native_flagship_flags", lambda binary: {"--stdio"})
    reason = api_unavailable_reason()
    _assert_one_honest_message(reason)
    assert str(old) in reason
    assert "--api-request" in reason


def test_unverified_agent_is_never_probed(installed, monkeypatch):
    from gaia.daemon.sidecars import fetch
    from gaia.daemon.sidecars.errors import IntegrityError

    def corrupt():
        raise IntegrityError("checksum mismatch")

    monkeypatch.setattr(fetch, "verified_native_flagship", corrupt)
    monkeypatch.setattr(
        fetch, "native_flagship_flags", lambda _: pytest.fail("unverified process")
    )
    reason = api_unavailable_reason()
    _assert_one_honest_message(reason)
    assert "checksum mismatch" in reason


def test_an_installed_build_needs_no_python_agent(installed, monkeypatch, tmp_path):
    from gaia.api.agent_registry import AgentRegistry
    from gaia.api.native_agent import NativeApiAgent

    monkeypatch.setitem(sys.modules, "gaiapy", None)
    monkeypatch.setattr(
        "gaia.daemon.sidecars.fetch.verified_native_flagship",
        lambda: tmp_path / "gaiacpp",
    )
    monkeypatch.setattr(
        "gaia.daemon.sidecars.fetch.native_flagship_flags",
        lambda _: {"--stdio", "--api-request"},
    )
    assert api_unavailable_reason() is None
    agent = AgentRegistry().get_agent("gaia")
    assert isinstance(agent, NativeApiAgent)
    agent.close()


@pytest.mark.parametrize("no_lemonade_check", [False, True])
def test_start_refuses_before_touching_lemonade_or_binding(
    installed, no_flagship, no_lemonade_check, monkeypatch, capsys
):
    import uvicorn

    from gaia import cli

    init = MagicMock(return_value=(True, None))
    run = MagicMock()
    monkeypatch.setattr(cli, "initialize_lemonade_for_agent", init)
    monkeypatch.setattr(uvicorn, "run", run)
    with pytest.raises(SystemExit) as exc:
        cli.handle_api_command(_start_args(no_lemonade_check=no_lemonade_check))
    assert exc.value.code == 1
    init.assert_not_called()
    run.assert_not_called()
    captured = capsys.readouterr()
    assert FROZEN_API_UNAVAILABLE in captured.err
    _assert_one_honest_message(captured.err + captured.out)


def test_source_install_without_the_agent_still_starts(no_flagship, monkeypatch):
    import uvicorn

    from gaia import cli

    run = MagicMock()
    monkeypatch.setattr(uvicorn, "run", run)
    cli.handle_api_command(_start_args(no_lemonade_check=True))
    run.assert_called_once()


def test_start_server_refuses_too(installed, no_flagship, monkeypatch):
    import uvicorn

    from gaia.api import app

    run = MagicMock()
    monkeypatch.setattr(uvicorn, "run", run)
    with pytest.raises(RuntimeError, match="requires gaiacpp"):
        app.start_server("127.0.0.1", 8080)
    run.assert_not_called()


def test_a_request_gets_the_same_message_not_a_spliced_one(installed, no_flagship):
    from gaia.api.agent_registry import AgentRegistry

    with pytest.raises(ValueError) as exc:
        AgentRegistry().get_agent("gaia")
    message = str(exc.value)
    assert FROZEN_API_UNAVAILABLE in message
    _assert_one_honest_message(message)


def test_the_freeze_smoke_test_checks_this_refusal():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[3] / "installer" / "core" / "smoke_test.py"
    spec = importlib.util.spec_from_file_location("core_smoke_api", path)
    smoke = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(smoke)
    assert smoke.API_REFUSAL in FROZEN_API_UNAVAILABLE
    assert "smoke.api_start()" in path.read_text(encoding="utf-8")


def test_start_exits_nonzero_when_the_model_server_is_unreachable(monkeypatch):
    import uvicorn

    from gaia import cli

    run = MagicMock()
    monkeypatch.setattr(
        cli, "initialize_lemonade_for_agent", MagicMock(return_value=(False, None))
    )
    monkeypatch.setattr(uvicorn, "run", run)
    with pytest.raises(SystemExit) as exc:
        cli.handle_api_command(_start_args(base_url="http://127.0.0.1:1/api/v1"))
    assert exc.value.code == 1
    run.assert_not_called()


def test_start_still_runs_when_the_model_server_answers(monkeypatch):
    import uvicorn

    from gaia import cli

    run = MagicMock()
    monkeypatch.setattr(
        cli,
        "initialize_lemonade_for_agent",
        MagicMock(return_value=(True, "http://127.0.0.1:13305/api/v1")),
    )
    monkeypatch.setattr(uvicorn, "run", run)
    cli.handle_api_command(_start_args())
    run.assert_called_once()


def test_no_lemonade_check_skips_the_check_even_when_it_would_fail(monkeypatch):
    import uvicorn

    from gaia import cli

    check = MagicMock(return_value=(False, None))
    run = MagicMock()
    monkeypatch.setattr(cli, "initialize_lemonade_for_agent", check)
    monkeypatch.setattr(uvicorn, "run", run)
    cli.handle_api_command(_start_args(no_lemonade_check=True))
    check.assert_not_called()
    run.assert_called_once()
