# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""`gaia init --agent-only`: the desktop app's agent refresh after an update.

It updates the native engine and any existing managed launcher. A failed
launcher update reports its cause and permits native chat while it awaits retry.
"""

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from gaia import cli
from gaia.hub import catalog as hub_catalog
from gaia.hub import installer as hub_installer
from gaia.hub import prerelease
from gaia.installer import init_command
from gaia.installer.init_command import InitCommand, run_agent_refresh


def installed(sha="old"):
    return hub_installer.InstalledAgent(
        id="gaia",
        version="0.25.3",
        path=Path("/nowhere"),
        installed_at="2026-01-01T00:00:00Z",
        language="binary",
        artifact_sha256=sha,
    )


@pytest.fixture
def hub(monkeypatch):
    """A final-release hub that publishes `new`, with `old` installed."""
    monkeypatch.setattr(prerelease, "flagship_source", lambda *a, **k: None)
    monkeypatch.setattr(hub_installer, "read_sentinel", lambda *a: installed())
    monkeypatch.setattr(
        hub_installer, "published_artifact_sha256", lambda *a, **k: "new"
    )
    monkeypatch.setattr(InitCommand, "_restart_replaced_agent", lambda *a: None)
    # gaiacpp's own step is covered in test_init_gaiacpp_default.py.
    monkeypatch.setattr(InitCommand, "_ensure_native_flagship", lambda self: None)
    index = MagicMock(agents=[{"id": "gaia"}])
    monkeypatch.setattr(hub_catalog, "load_index", lambda: index)
    install = MagicMock(return_value=MagicMock(path="not-a-real-path"))
    monkeypatch.setattr(hub_installer, "install", install)
    return install


def test_a_stale_agent_is_replaced_and_no_setup_step_runs(hub, monkeypatch):
    for step in ("_choose_lemonade", "_ensure_lemonade_ready", "_download_models"):
        monkeypatch.setattr(
            InitCommand, step, MagicMock(side_effect=AssertionError(step))
        )
    assert run_agent_refresh() == 0
    hub.assert_called_once_with("gaia", trusted=True)


def test_a_current_agent_is_left_alone(hub, monkeypatch):
    monkeypatch.setattr(
        hub_installer, "published_artifact_sha256", lambda *a, **k: "old"
    )
    assert run_agent_refresh() == 0
    hub.assert_not_called()


def test_a_machine_with_no_build_is_not_a_failure(hub):
    hub.side_effect = hub_installer.UnsupportedPlatformError("no build for arm64")
    assert run_agent_refresh() == 0


@pytest.mark.parametrize(
    "broken, cause",
    [
        ("published_artifact_sha256", "Could not compare"),
        ("load_index", "Could not reach"),
        ("not_listed", "does not list"),
        ("install", "disk full"),
    ],
)
def test_every_failure_exits_nonzero_with_its_cause_last(
    hub, monkeypatch, capsys, broken, cause
):
    boom = hub_installer.InstallError("disk full")
    if broken == "published_artifact_sha256":
        monkeypatch.setattr(
            hub_installer,
            broken,
            MagicMock(side_effect=hub_installer.InstallError("x")),
        )
    elif broken == "load_index":
        monkeypatch.setattr(hub_catalog, broken, MagicMock(side_effect=OSError("down")))
    elif broken == "not_listed":
        monkeypatch.setattr(hub_catalog, "load_index", lambda: MagicMock(agents=[]))
    else:
        hub.side_effect = boom

    # The native engine is available. Retry the optional launcher later.
    assert run_agent_refresh() == init_command.AGENT_KEPT_EXIT

    last = capsys.readouterr().err.strip().splitlines()[-1]
    assert cause in last
    assert "gaia init" not in last


def test_a_broken_release_candidate_fails_loudly(hub, monkeypatch, capsys):
    monkeypatch.setattr(
        prerelease,
        "flagship_source",
        MagicMock(side_effect=prerelease.PrereleaseFlagshipError("bad manifest")),
    )
    assert run_agent_refresh() == init_command.AGENT_KEPT_EXIT
    assert "bad manifest" in capsys.readouterr().err


def test_a_native_refresh_error_is_fatal_before_optional_updates(
    hub, monkeypatch, capsys
):
    monkeypatch.setattr(
        InitCommand, "_ensure_native_flagship", MagicMock(side_effect=OSError("denied"))
    )
    assert run_agent_refresh() == 1
    assert "denied" in capsys.readouterr().err
    hub.assert_not_called()


def _offline_candidate(cause):
    error = prerelease.PrereleaseFlagshipError("could not read the release")
    error.__cause__ = cause
    return MagicMock(side_effect=error)


def test_an_offline_release_candidate_keeps_the_installed_agent(hub, monkeypatch):
    import requests

    monkeypatch.setattr(
        prerelease,
        "flagship_source",
        _offline_candidate(requests.ConnectionError("no network")),
    )
    assert run_agent_refresh() == init_command.AGENT_KEPT_EXIT
    hub.assert_not_called()


def test_launcher_removed_during_offline_refresh_is_not_reported_kept(
    hub, monkeypatch, capsys
):
    import requests

    # The launcher exists when refresh starts but disappears during lookup.
    sentinel = MagicMock(side_effect=[installed(), None])
    monkeypatch.setattr(hub_installer, "read_sentinel", sentinel)
    monkeypatch.setattr(
        prerelease,
        "flagship_source",
        _offline_candidate(requests.Timeout("slow")),
    )
    warn = MagicMock()
    monkeypatch.setattr(InitCommand, "_print_warning", warn)

    assert run_cli(monkeypatch, "--agent-only") == init_command.AGENT_KEPT_EXIT
    assert "could not read the release" in capsys.readouterr().err
    assert sentinel.call_count == 2
    warn.assert_not_called()
    hub.assert_not_called()


def test_a_missing_release_candidate_launcher_is_retryable(hub, monkeypatch):
    import requests

    monkeypatch.setattr(
        prerelease,
        "flagship_source",
        _offline_candidate(requests.HTTPError("404 Not Found")),
    )
    assert run_agent_refresh() == init_command.AGENT_KEPT_EXIT


def run_cli(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["gaia", "init", *argv])
    with pytest.raises(SystemExit) as exit_info:
        cli.main()
    return exit_info.value.code


def test_the_flag_reaches_the_refresh_and_carries_its_exit_code(monkeypatch):
    monkeypatch.setattr(init_command, "run_agent_refresh", lambda: 7)
    monkeypatch.setattr(init_command, "run_init", MagicMock(side_effect=AssertionError))
    assert run_cli(monkeypatch, "--agent-only") == 7


@pytest.mark.parametrize("extra", [("--minimal",), ("--check",), ("-p", "npu")])
def test_the_flag_refuses_options_it_would_ignore(monkeypatch, capsys, extra):
    assert run_cli(monkeypatch, "--agent-only", *extra) == 2
    assert "--agent-only" in capsys.readouterr().err
