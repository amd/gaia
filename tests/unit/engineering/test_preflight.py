# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Developer mode checks never send account details or credentials to the agent."""

import json
import os
import subprocess
from types import SimpleNamespace

import pytest

from gaia import developer_mode
from gaia.engineering import preflight


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(preflight.shutil, "which", lambda command: command)
    monkeypatch.setattr(preflight, "find_gaiacpp", lambda: "gaiacpp")
    monkeypatch.setattr(preflight.local_only, "cloud_blocked", lambda: False)
    monkeypatch.setattr(preflight.cloud_keys, "env_key", lambda _: "private-credential")
    monkeypatch.setattr(preflight.cloud_keys, "recall_key", lambda _: None)


def test_a_legacy_binary_is_blocked_before_checkout(monkeypatch, tmp_path):
    from gaia.engineering import coder

    monkeypatch.setenv("GAIA_DEVELOPER_MODE", "1")
    monkeypatch.setattr(preflight, "_capable", lambda binary: False)
    info = preflight.readiness()
    assert not info["gaiacpp"] and not info["repair_prerequisites"]
    assert "upgrade" in info["missing"]
    with pytest.raises(RuntimeError, match="Update gaiacpp"):
        coder.start_fix(
            "input validation",
            coder="gaia",
            model=developer_mode.RECOMMENDED_MODEL,
            repo=tmp_path,
            worktrees_dir=tmp_path / "test",
        )
    assert not (tmp_path / "test").exists()


@pytest.mark.parametrize("code, expected", [(0, True), (2, False)])
def test_native_probe_has_no_model_or_user_context(code, expected, monkeypatch):
    monkeypatch.setenv("FIREWORKS_API_KEY", "private-credential")

    def run(cmd, **args):
        assert cmd == ["synthetic", "--repair-worktree", "--version"]
        assert args["stdin"] is subprocess.DEVNULL
        assert args["env"]["GAIA_DEVELOPER_MODE"] == "0"
        assert "FIREWORKS_API_KEY" not in args["env"]
        return SimpleNamespace(returncode=code, stdout=b"gaiacpp 1")

    monkeypatch.setattr(preflight.subprocess, "run", run)
    assert preflight._probe("synthetic", code, 1) is expected


def test_replacing_the_native_binary_invalidates_the_probe(tmp_path, monkeypatch):
    native = tmp_path / "gaiacpp"
    native.write_bytes(b"one")
    stamp = native.stat().st_mtime_ns
    calls = []

    def probe(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout=b"gaiacpp 1")

    monkeypatch.setattr(preflight.subprocess, "run", probe)
    assert preflight._capable(native) and preflight._capable(native)
    assert len(calls) == 1
    native.write_bytes(b"longer")
    os.utime(native, ns=(stamp, stamp))
    assert preflight._capable(native) and len(calls) == 2
    os.utime(native, ns=(stamp, stamp + 5_000_000_000))
    assert preflight._capable(native) and len(calls) == 3


def test_older_worker_support_does_not_imply_inbox_benchmark_support(
    tmp_path, monkeypatch
):
    native = tmp_path / "gaiacpp"
    native.write_bytes(b"test")
    monkeypatch.setattr(preflight, "find_gaiacpp", lambda: native)

    def probe(cmd, **kw):
        assert cmd[-1] == "--version"
        return SimpleNamespace(
            returncode=0 if cmd[1] == "--repair-worktree" else 1, stdout=b"gaiacpp 1"
        )

    monkeypatch.setattr(preflight.subprocess, "run", probe)
    assert preflight.repair_binary() == native
    with pytest.raises(RuntimeError, match="inbox benchmark"):
        preflight.inbox_binary()


@pytest.fixture
def capable(monkeypatch):
    monkeypatch.setattr(preflight, "_capable", lambda binary: True)


def test_github_is_opt_in_and_only_returns_readiness(monkeypatch, capable):
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        assert kwargs["env"]["GH_HOST"] == "github.com"
        assert kwargs["env"]["GH_PROMPT_DISABLED"] == "1"
        assert kwargs["stdin"] is subprocess.DEVNULL
        assert "GIT_DIR" not in kwargs["env"]
        if cmd == ["gh", "api", "user", "--jq", "{login,id}"]:
            body = {"login": "private-user", "id": 123}
        else:
            assert cmd == ["gh", "api", "repos/private-user/gaia"]
            body = dict(
                fork=True,
                full_name="private-user/gaia",
                parent={"full_name": "amd/gaia"},
                permissions={"push": True},
                archived=False,
            )
        return SimpleNamespace(returncode=0, stdout=json.dumps(body))

    monkeypatch.setenv("GIT_DIR", "other")
    monkeypatch.setattr(preflight.subprocess, "run", run)
    assert preflight.readiness()["github_signed_in"] is None
    assert not calls
    ready = preflight.readiness(check_github=True)
    assert len(calls) == 2
    assert ready["repair_prerequisites"] and ready["publication_prerequisites"]
    assert "private-" not in json.dumps(ready)
    assert preflight.account().email == "123+private-user@users.noreply.github.com"


@pytest.mark.parametrize("disable", ["git", "gh", "gaiacpp", "key", "policy"])
def test_local_work_does_not_need_a_github_login(monkeypatch, disable, capable):
    monkeypatch.setattr(
        preflight.shutil, "which", lambda name: None if name == disable else name
    )
    if disable == "key":
        monkeypatch.setattr(preflight.cloud_keys, "env_key", lambda _: None)
        with pytest.raises(RuntimeError, match="FIREWORKS_API_KEY"):
            preflight.fireworks_key()
    if disable == "policy":
        monkeypatch.setattr(preflight.local_only, "cloud_blocked", lambda: True)
        monkeypatch.setattr(preflight, "github", lambda *args: pytest.fail("network"))
        with pytest.raises(RuntimeError, match="Local only"):
            preflight.fireworks_key()
    if disable == "gaiacpp":

        def missing():
            raise preflight.GaiacppNotFoundError("sensitive path")

        monkeypatch.setattr(preflight, "find_gaiacpp", missing)
    result = preflight.readiness(check_github=disable == "policy")
    assert result["repair_prerequisites"] == (disable == "gh")
    assert result["actions"]
    assert "sensitive" not in str(result)


def test_credentials_and_cli_stderr_never_reach_status(monkeypatch, capable):
    monkeypatch.setattr(
        preflight.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=1, stderr="private-token"),
    )
    state = preflight.readiness(check_github=True)
    assert not state["github_signed_in"] and not state["writable_fork"]
    assert "gh auth status" in str(state)
    assert "private-" not in str(state)


@pytest.mark.parametrize(
    "override",
    [
        {"fork": False},
        {"full_name": "elsewhere/gaia"},
        {"parent": {"full_name": "some/other"}},
        {"permissions": {"push": False}},
        {"archived": True},
    ],
)
def test_publication_requires_the_owners_actual_writable_fork(monkeypatch, override):
    owner = preflight.Account("developer", 123)
    repo = {
        "fork": True,
        "full_name": "developer/gaia",
        "parent": {"full_name": "amd/gaia"},
        "permissions": {"push": True},
        "archived": False,
    }
    monkeypatch.setattr(preflight, "github", lambda *args: json.dumps(repo | override))
    with pytest.raises(RuntimeError, match="writable fork"):
        owner.require_fork()


def test_a_saved_non_boolean_never_enables_engineering(monkeypatch):
    monkeypatch.delenv(developer_mode.ENV_VAR, raising=False)
    monkeypatch.setattr(
        "gaia.config.GaiaConfig.load", lambda: SimpleNamespace(developer_mode="false")
    )
    with pytest.raises(ValueError, match="true or false"):
        developer_mode.require()
    monkeypatch.setenv(developer_mode.ENV_VAR, "0")
    with pytest.raises(PermissionError, match="locked off"):
        developer_mode.require(explicit=True)
