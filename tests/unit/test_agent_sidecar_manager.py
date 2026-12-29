# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""AgentSidecarManager: spec-driven mode select, ephemeral port, spawn-arg
shape, health, tree-kill, secret delivery and resolved_mode capture (#2142 T1)."""

import argparse
import dataclasses
import os
import stat as _stat
import sys
import threading
import time as _t
from pathlib import Path

import pytest

pytestmark = pytest.mark.allow_network

from gaia.daemon.sidecars import manager as mgr
from gaia.daemon.sidecars.errors import (
    BinaryNotFoundError,
    HealthTimeoutError,
    IntegrityError,
    PlatformError,
    RouteNotAvailableError,
    SidecarError,
    SidecarHTTPError,
    SidecarSpawnError,
    VersionMismatchError,
)
from gaia.daemon.sidecars.spec import AgentSidecarSpec, builtin_specs

_REAL_POPEN = mgr.subprocess.Popen
_REAL_SIGNAL_TREE = mgr.AgentSidecarManager._signal_tree


@pytest.fixture(autouse=True)
def _never_signal_a_fake_pid(monkeypatch):
    """Tree-kill only real children: a fake proc's pid belongs to a stranger."""

    def _signal_tree(proc, sig):
        if isinstance(proc, _REAL_POPEN):
            _REAL_SIGNAL_TREE(proc, sig)

    monkeypatch.setattr(
        mgr.AgentSidecarManager, "_signal_tree", staticmethod(_signal_tree)
    )


# ---------------------------------------------------------------------------
# spec.py — AgentSidecarSpec + builtin_specs()
# ---------------------------------------------------------------------------


def test_spec_is_frozen():
    spec = builtin_specs()["gaia"]
    with pytest.raises(dataclasses.FrozenInstanceError):
        spec.agent_id = "not-gaia"


def test_builtin_specs_has_a_gaia_entry():
    specs = builtin_specs()
    assert "gaia" in specs
    gaia = specs["gaia"]
    assert gaia.agent_id == "gaia"
    assert gaia.service_id == "gaia-agent-gaia"
    assert gaia.expected_api_major == "2"
    assert gaia.cache_dir_name == "gaia"


def test_builtin_gaia_spec_mode_env_var():
    assert builtin_specs()["gaia"].mode_env_var == "GAIA_GAIA_AGENT_MODE"


def test_gaia_spec_dev_src_dir_resolves_under_repo_root():
    # tests/unit/test_agent_sidecar_manager.py -> repo root is parents[2].
    repo_root = Path(__file__).resolve().parents[2]
    expected = repo_root / "hub" / "agents" / "gaia" / "python"
    assert builtin_specs()["gaia"].dev_src_dir == expected


def test_flagship_in_dev_mode_requires_a_verified_native_binary(monkeypatch):
    """A missing binary must not start uvicorn, including from a checkout."""
    monkeypatch.setenv("GAIA_GAIA_AGENT_MODE", "dev")
    monkeypatch.setattr(mgr.fetch, "verified_native_flagship", lambda: None)
    manager = mgr.AgentSidecarManager(builtin_specs()["gaia"])
    with pytest.raises(SidecarSpawnError, match="gaiacpp.*gaia init"):
        manager.build_spawn_command(port=9127)


# ---------------------------------------------------------------------------
# errors.py — relocated hierarchy + backward-compat shim
# ---------------------------------------------------------------------------


def test_error_hierarchy_relocated_verbatim():
    assert issubclass(SidecarError, Exception)
    for cls in (
        PlatformError,
        IntegrityError,
        BinaryNotFoundError,
        HealthTimeoutError,
        SidecarSpawnError,
        RouteNotAvailableError,
        SidecarHTTPError,
        VersionMismatchError,
    ):
        assert issubclass(cls, SidecarError)
    err = SidecarHTTPError(502, "boom", path="/v1/x")
    assert err.status_code == 502
    assert err.detail == "boom"
    assert err.path == "/v1/x"
    assert "502" in str(err) and "boom" in str(err) and "/v1/x" in str(err)


def test_ui_sidecar_package_reexports_daemon_errors():
    # Identity, not equality: an `except SidecarError` in the UI must catch
    # what the daemon raises.
    import gaia.daemon.sidecars.errors as daemon_errors
    import gaia.ui.sidecar as ui_pkg

    assert ui_pkg.SidecarError is daemon_errors.SidecarError
    assert ui_pkg.VersionMismatchError is daemon_errors.VersionMismatchError
    assert ui_pkg.SidecarSpawnError is daemon_errors.SidecarSpawnError


# ---------------------------------------------------------------------------
# manager.py — find_free_port / mode / build_spawn_command
# ---------------------------------------------------------------------------

_TOY_SPEC = AgentSidecarSpec(
    agent_id="toy",
    service_id="gaia-agent-toy",
    display_name="Toy Agent",
    expected_api_major="1",
    token_env_var="GAIA_TOY_SIDECAR_TOKEN",
    mode_env_var="GAIA_TOY_AGENT_MODE",
    cache_dir_name="toy",
)


def _python_spec():
    """Non-flagship Hub agents retain the Python dev and release launch paths.

    Reuse GAIA's token and API contract to exercise the same manager branches.
    """
    return dataclasses.replace(builtin_specs()["gaia"], agent_id="python-fixture")


def _python_spec_with_src(src_dir: Path) -> AgentSidecarSpec:
    return dataclasses.replace(_python_spec(), dev_src_dir=src_dir)


def test_find_free_port_never_4001():
    for _ in range(20):
        assert mgr.find_free_port() != 4001


def test_mode_defaults_to_user(monkeypatch):
    monkeypatch.delenv("GAIA_GAIA_AGENT_MODE", raising=False)
    assert mgr.AgentSidecarManager(builtin_specs()["gaia"]).mode == "user"


def test_mode_reads_env(monkeypatch):
    monkeypatch.setenv("GAIA_GAIA_AGENT_MODE", "dev")
    assert mgr.AgentSidecarManager(builtin_specs()["gaia"]).mode == "dev"


def test_invalid_mode_raises(monkeypatch):
    monkeypatch.setenv("GAIA_GAIA_AGENT_MODE", "bananas")
    with pytest.raises(SidecarSpawnError, match="GAIA_GAIA_AGENT_MODE"):
        mgr.AgentSidecarManager(builtin_specs()["gaia"]).mode


def test_invalid_mode_error_names_the_spec_mode_env_var_not_another(monkeypatch):
    """A toy spec's invalid-mode error must be truly spec-driven — no
    hardcoded 'GAIA_GAIA_AGENT_MODE' string anywhere in the message."""
    monkeypatch.delenv("GAIA_GAIA_AGENT_MODE", raising=False)
    monkeypatch.setenv("GAIA_TOY_AGENT_MODE", "bananas")
    with pytest.raises(SidecarSpawnError) as exc_info:
        mgr.AgentSidecarManager(_TOY_SPEC).mode
    msg = str(exc_info.value)
    assert "GAIA_TOY_AGENT_MODE" in msg
    assert "GAIA_GAIA_AGENT_MODE" not in msg


def test_user_mode_spawn_command_uses_fetched_binary(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_GAIA_AGENT_MODE", "user")
    fake_binary = tmp_path / "gaia-agent"
    fake_binary.write_bytes(b"x")

    class _Res:
        binary_path = fake_binary
        version = "0.6.0"

    monkeypatch.setattr(mgr.fetch, "fetch_binary", lambda **kw: _Res())
    m = mgr.AgentSidecarManager(_python_spec())
    argv, kwargs = m.build_spawn_command(port=9123)
    assert argv[0] == str(fake_binary)
    assert "4001" not in argv

    # The binary's own `serve` parser must accept every argument the daemon
    # passes; a mismatch exits the sidecar with code 2 at spawn.
    server = pytest.importorskip("gaia_reference.server")
    sidecar_parser = argparse.ArgumentParser()
    server._add_serve_args(sidecar_parser)
    parsed = sidecar_parser.parse_args(argv[1:])
    assert parsed.port == 9123
    assert parsed.host == m.host


def test_user_mode_fetch_failure_raises_with_remedy(monkeypatch):
    monkeypatch.setenv("GAIA_GAIA_AGENT_MODE", "user")

    def _boom(**kw):
        raise RuntimeError("placeholder sha256")

    monkeypatch.setattr(mgr.fetch, "fetch_binary", _boom)
    m = mgr.AgentSidecarManager(_python_spec())
    with pytest.raises(SidecarSpawnError, match="GAIA_GAIA_AGENT_MODE=dev"):
        m.build_spawn_command(port=9123)


def test_user_mode_failure_names_working_remedies(monkeypatch):
    """The user-mode failure must name remedies that actually work today (#2347):
    the agent install (with a headless one-liner), dev mode, the log dir,
    and the docs URL — and must NOT wrap the original fetch cause."""
    monkeypatch.setenv("GAIA_GAIA_AGENT_MODE", "user")

    def _boom(**kw):
        raise RuntimeError("cannot read the sidecar binary lock at /x")

    monkeypatch.setattr(mgr.fetch, "fetch_binary", _boom)
    m = mgr.AgentSidecarManager(_python_spec())
    with pytest.raises(SidecarSpawnError) as exc_info:
        m.build_spawn_command(port=9123)
    msg = str(exc_info.value)
    # Working remedies, spec-driven.
    assert "no 'python-fixture' download" in msg
    assert "Agent Hub" not in msg
    assert "`gaia init`" not in msg
    assert "GAIA_GAIA_AGENT_MODE=dev" in msg
    assert "Sidecar logs:" in msg
    assert "https://amd-gaia.ai/docs/guides/gaia" in msg
    # The original cause is preserved for debugging.
    assert "cannot read the sidecar binary lock" in msg


def test_user_mode_failure_is_spec_driven_no_other_agent_leak(monkeypatch):
    """A toy spec's failure must be truly generic — its own agent_id and mode
    env var, no hardcoded flagship strings, and no docs line when the spec
    declares no docs_url."""
    monkeypatch.delenv("GAIA_GAIA_AGENT_MODE", raising=False)
    monkeypatch.setenv("GAIA_TOY_AGENT_MODE", "user")

    def _boom(**kw):
        raise RuntimeError("no binary")

    monkeypatch.setattr(mgr.fetch, "fetch_binary", _boom)
    m = mgr.AgentSidecarManager(_TOY_SPEC)
    with pytest.raises(SidecarSpawnError) as exc_info:
        m.build_spawn_command(port=9123)
    msg = str(exc_info.value)
    # Only the flagship is published, so a toy agent gets no install command.
    assert "no 'toy' download" in msg
    assert "gaia hub" not in msg and "gaia init" not in msg
    assert "GAIA_TOY_AGENT_MODE=dev" in msg
    assert "GAIA_GAIA_AGENT_MODE" not in msg
    assert "Docs:" not in msg  # _TOY_SPEC has no docs_url


def test_user_mode_spawns_hub_installed_binary_despite_placeholder_lock(
    monkeypatch, tmp_path
):
    # #2095: a Hub-installed, checksum-verified binary must spawn even while
    # binaries.lock.json still ships placeholder SHAs. Real fetch, no mocks —
    # exercises the new gaia.daemon.sidecars.fetch module for real.
    import hashlib
    import json

    monkeypatch.setenv("GAIA_GAIA_AGENT_MODE", "user")
    cache = tmp_path / "gaia"
    cache.mkdir()
    data = b"hub-verified-binary"
    binary = cache / "gaia-agent"
    binary.write_bytes(data)
    (cache / ".installed").write_text(
        json.dumps(
            {
                "id": "gaia",
                "version": "0.5.0",
                "language": "python",
                "installed_at": "2026-07-15T00:00:00+00:00",
                "artifact_sha256": hashlib.sha256(data).hexdigest(),
                "artifact_kind": "binary",
                "executable": "gaia-agent",
            }
        )
    )
    lock = tmp_path / "binaries.lock.json"
    lock.write_text(
        json.dumps(
            {
                "schemaVersion": "1.0",
                "agentVersion": "0.5.0",
                "baseUrl": "https://r2.example",
                "binaries": {
                    "darwin-arm64": {
                        "filename": "gaia-agent-darwin-arm64",
                        "executable": "gaia-agent",
                        "sha256": "PENDING-1648-replace-with-real-sha256",
                        "size": 0,
                    }
                },
            }
        )
    )
    m = mgr.AgentSidecarManager(_python_spec(), cache_dir=cache, lock_path=lock)
    argv, kwargs = m.build_spawn_command(port=9126)
    assert argv[0] == str(binary)
    assert "--port" in argv and "9126" in argv


def test_dev_mode_spawn_command_is_uvicorn_app_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_GAIA_AGENT_MODE", "dev")
    src = tmp_path / "gaia"
    (src / "packaging").mkdir(parents=True)
    m = mgr.AgentSidecarManager(_python_spec_with_src(src))
    argv, kwargs = m.build_spawn_command(port=9124)
    assert argv[0] == sys.executable
    assert "uvicorn" in argv
    # Loaded as TOP-LEVEL module `server` via --app-dir, NOT `packaging.server:app`
    # (which would resolve to the PyPI packaging library).
    assert "server:app" in argv
    assert "packaging.server:app" not in argv
    # No --reload: the daemon supervises the sidecar; uvicorn's own spawn-based
    # reload supervisor is what fails on macOS with "Empty module name" (#2441).
    assert "--reload" not in argv
    assert "--app-dir" in argv
    app_dir = argv[argv.index("--app-dir") + 1]
    assert app_dir == str(src / "packaging")


def test_dev_mode_missing_src_dir_raises(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_GAIA_AGENT_MODE", "dev")
    m = mgr.AgentSidecarManager(_python_spec_with_src(tmp_path / "does-not-exist"))
    with pytest.raises(SidecarSpawnError, match="uv pip install -e"):
        m.build_spawn_command(port=9125)


def test_spawn_port_4001_rejected(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_GAIA_AGENT_MODE", "dev")
    src = tmp_path / "gaia"
    (src / "packaging").mkdir(parents=True)
    m = mgr.AgentSidecarManager(_python_spec_with_src(src))
    with pytest.raises(ValueError, match="4001"):
        m.build_spawn_command(port=4001)


# ---------------------------------------------------------------------------
# start() / shutdown() with a faked Popen + faked HTTP
# ---------------------------------------------------------------------------


class _FakeProc:
    def __init__(self, pid=4242):
        self.pid = pid
        self.returncode = None

    def poll(self):
        return None  # still running

    def wait(self, timeout=None):
        self.returncode = 0
        return 0


class _FakeResp:
    def __init__(self, payload, status=200):
        self._payload, self.status_code = payload, status
        self.text = str(payload)

    def json(self):
        return self._payload


def _install_fake_spawn(monkeypatch, tmp_path, *, spec=None, version_payload=None):
    """Wire a manager with a fake Popen + fake HTTP so start() runs without a
    real subprocess. Returns (manager, captured) where captured records calls."""
    monkeypatch.setenv("GAIA_GAIA_AGENT_MODE", "dev")
    src = tmp_path / "gaia"
    (src / "packaging").mkdir(parents=True)
    spec = spec or _python_spec_with_src(src)
    captured = {"popen_kwargs": None, "atexit": []}

    def _fake_popen(argv, **kwargs):
        captured["popen_kwargs"] = kwargs
        captured["argv"] = argv
        return _FakeProc()

    monkeypatch.setattr(mgr.subprocess, "Popen", _fake_popen)
    # The fake pid is not ours: never signal it (killpg/taskkill) or probe it.
    captured["signals"] = []
    monkeypatch.setattr(
        mgr.AgentSidecarManager,
        "_signal_tree",
        staticmethod(lambda proc, sig: captured["signals"].append(sig)),
    )
    monkeypatch.setattr(
        mgr.AgentSidecarManager, "_group_alive", staticmethod(lambda pgid: False)
    )
    monkeypatch.setattr(
        mgr.atexit, "register", lambda fn: captured["atexit"].append(fn)
    )
    monkeypatch.setattr(mgr.atexit, "unregister", lambda fn: None)

    m = mgr.AgentSidecarManager(spec, cache_dir=tmp_path, log_dir=tmp_path / "logs")

    vp = version_payload or {"apiVersion": "1.0", "agentVersion": "0.2.2"}

    def _fake_http_get(url, timeout):
        if url.endswith("/health"):
            return _FakeResp({"status": "ok", "service": spec.service_id})
        if url.endswith("/version"):
            return _FakeResp(vp)
        raise AssertionError(url)

    monkeypatch.setattr(m, "_http_get", _fake_http_get)
    return m, captured


def test_spawn_redirects_output_to_logfile_not_pipe(monkeypatch, tmp_path):
    # The deadlock fix: stdout must go to a real file (has fileno), stderr merged
    # — NOT subprocess.PIPE, which would deadlock once the buffer fills.
    m, captured = _install_fake_spawn(monkeypatch, tmp_path)
    m.start()
    kwargs = captured["popen_kwargs"]
    assert kwargs["stdout"] is not mgr.subprocess.PIPE
    assert hasattr(kwargs["stdout"], "fileno")  # an open file object
    assert kwargs["stderr"] == mgr.subprocess.STDOUT
    assert (tmp_path / "logs").is_dir()


def test_start_registers_atexit_reaper(monkeypatch, tmp_path):
    m, captured = _install_fake_spawn(monkeypatch, tmp_path)
    m.start()
    assert m.shutdown in captured["atexit"]


def test_dev_mode_delivers_secret_via_0600_file_never_env(monkeypatch, tmp_path):
    # #2149: dev mode runs from source (which reads the secret file), so the
    # token reaches the sidecar as a 0600 owner-only file — its PATH is in the
    # env, the secret itself is not, and it never appears on the command line.
    spec = _python_spec()
    monkeypatch.delenv(spec.token_env_var, raising=False)
    m, captured = _install_fake_spawn(monkeypatch, tmp_path)
    m.start()
    env = captured["popen_kwargs"]["env"]
    assert m.secret_delivery == "file"
    secret_path = Path(env[spec.token_file_env_var])
    assert secret_path.read_text(encoding="utf-8") == m.auth_token
    if os.name != "nt":
        assert _stat.S_IMODE(secret_path.stat().st_mode) == 0o600
        assert _stat.S_IMODE(secret_path.parent.stat().st_mode) == 0o700
    # The secret VALUE is absent from the spawn env and argv.
    assert spec.token_env_var not in env
    assert m.auth_token not in env.values()
    assert all(m.auth_token not in str(a) for a in captured["argv"])
    # The inherited environment is preserved (merged, not replaced).
    assert "PATH" in env or "Path" in env
    m.shutdown()


def test_secret_file_is_removed_on_shutdown(monkeypatch, tmp_path):
    # The 0600 file must not outlive the sidecar — removal hangs off the same
    # shutdown/reap path that tree-kills the process (atexit covers crashes).
    spec = _python_spec()
    m, captured = _install_fake_spawn(monkeypatch, tmp_path)
    m.start()
    secret_path = Path(captured["popen_kwargs"]["env"][spec.token_file_env_var])
    assert secret_path.exists()
    m.shutdown()
    # A clean stop: one SIGTERM to the tree, no SIGKILL escalation.
    assert captured["signals"] == [15]
    assert not secret_path.exists()
    assert not secret_path.parent.exists()  # the private 0700 dir goes too


def _install_fake_user_spawn(monkeypatch, tmp_path, *, version):
    """User-mode twin of _install_fake_spawn: fake fetched binary at *version*."""
    monkeypatch.setenv("GAIA_GAIA_AGENT_MODE", "user")
    fake_binary = tmp_path / "gaia-agent"
    fake_binary.write_bytes(b"x")

    class _Res:
        binary_path = fake_binary

    _Res.version = version
    monkeypatch.setattr(mgr.fetch, "fetch_binary", lambda **kw: _Res())
    captured = {}

    def _fake_popen(argv, **kwargs):
        captured["popen_kwargs"] = kwargs
        captured["argv"] = argv
        return _FakeProc()

    monkeypatch.setattr(mgr.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(mgr.atexit, "register", lambda fn: None)
    monkeypatch.setattr(mgr.atexit, "unregister", lambda fn: None)
    m = mgr.AgentSidecarManager(
        _python_spec(), cache_dir=tmp_path, log_dir=tmp_path / "logs"
    )
    monkeypatch.setattr(
        m,
        "_http_get",
        lambda url, timeout: _FakeResp(
            {"status": "ok", "service": "gaia-agent-gaia"}
            if url.endswith("/health")
            else {"apiVersion": "2.0", "agentVersion": version or "?"}
        ),
    )
    return m, captured


def test_user_mode_new_binary_negotiates_file_delivery(monkeypatch, tmp_path):
    # Negotiation is keyed off the INSTALLED binary's version (known pre-spawn),
    # not the runtime /version probe (which answers only after spawn).
    m, captured = _install_fake_user_spawn(monkeypatch, tmp_path, version="0.6.0")
    m.start()
    spec = _python_spec()
    env = captured["popen_kwargs"]["env"]
    assert m.secret_delivery == "file"
    assert spec.token_file_env_var in env
    assert spec.token_env_var not in env
    m.shutdown()


def test_user_mode_binary_older_than_file_delivery_is_refused(monkeypatch, tmp_path):
    # No bare-env leg: a binary that predates file delivery has no safe way to
    # receive its secret, so it is never spawned.
    m, captured = _install_fake_user_spawn(monkeypatch, tmp_path, version="0.0.9")
    with pytest.raises(SidecarSpawnError, match="predates secret-file delivery"):
        m.start()
    assert captured.get("popen_kwargs") is None  # never spawned


def test_a_spec_without_a_secret_file_contract_is_refused(monkeypatch, tmp_path):
    spec = dataclasses.replace(
        _python_spec_with_src(tmp_path / "gaia"), secret_file_min_version=None
    )
    m, captured = _install_fake_spawn(monkeypatch, tmp_path, spec=spec)
    with pytest.raises(SidecarSpawnError, match="no secret-file"):
        m.start()
    assert captured.get("popen_kwargs") is None


def test_user_mode_unknown_binary_version_fails_loudly(monkeypatch, tmp_path):
    # No version in the install metadata → the manager cannot know which leg
    # the binary understands. Refuse loudly; never guess a delivery channel.
    m, captured = _install_fake_user_spawn(monkeypatch, tmp_path, version=None)
    with pytest.raises(SidecarSpawnError, match="version is unknown"):
        m.start()
    assert captured.get("popen_kwargs") is None  # never spawned


def test_secret_file_creation_failure_is_spawn_error_not_env_fallback(
    monkeypatch, tmp_path
):
    # Fail-loudly rule: if the 0600 file cannot be created, that is a startup
    # error — the manager must NOT quietly fall back to bare-env delivery.
    m, captured = _install_fake_spawn(monkeypatch, tmp_path)

    def _boom(prefix=None):
        raise OSError("disk full")

    monkeypatch.setattr(mgr.tempfile, "mkdtemp", _boom)
    with pytest.raises(SidecarSpawnError, match="launch-secret"):
        m.start()
    assert captured.get("popen_kwargs") is None  # never spawned, no env leg


def test_version_tuple_parses_and_rejects_garbage():
    assert mgr._version_tuple("0.6.0") == (0, 6, 0)
    assert mgr._version_tuple("v1.2") == (1, 2)
    assert mgr._version_tuple("0.10.0") > mgr._version_tuple("0.6.0")
    with pytest.raises(SidecarSpawnError, match="cannot parse"):
        mgr._version_tuple("not-a-version")


def test_version_tuple_ignores_build_metadata():
    # A release candidate's flagship installs as <agent>+<rc tag>.
    assert mgr._version_tuple("0.3.0+v0.25.0-rc3") == (0, 3, 0)


def test_user_mode_release_candidate_binary_spawns(monkeypatch, tmp_path):
    m, captured = _install_fake_user_spawn(
        monkeypatch, tmp_path, version="0.6.0+v0.25.0-rc3"
    )
    m.start()
    assert captured["popen_kwargs"] is not None
    assert m.secret_delivery == "file"
    m.shutdown()


def test_start_captures_version(monkeypatch, tmp_path):
    m, captured = _install_fake_spawn(
        monkeypatch,
        tmp_path,
        version_payload={"apiVersion": "1.3", "agentVersion": "0.9"},
    )
    m.start()
    assert m.api_version == "1.3"
    assert m.agent_version == "0.9"


def test_version_major_mismatch_raises(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_GAIA_AGENT_MODE", "dev")
    src = tmp_path / "gaia"
    (src / "packaging").mkdir(parents=True)
    monkeypatch.setattr(mgr.subprocess, "Popen", lambda argv, **kw: _FakeProc())
    monkeypatch.setattr(mgr.atexit, "register", lambda fn: None)

    m = mgr.AgentSidecarManager(
        _python_spec_with_src(src),
        cache_dir=tmp_path,
        log_dir=tmp_path / "logs",
        expected_api_version="2.0",
    )
    # shutdown is called on failure; stub it so the fake proc isn't tree-killed.
    monkeypatch.setattr(m, "shutdown", lambda *a, **k: None)
    monkeypatch.setattr(
        m,
        "_http_get",
        lambda url, timeout: _FakeResp(
            {"status": "ok", "service": "gaia-agent-gaia"}
            if url.endswith("/health")
            else {"apiVersion": "1.0"}
        ),
    )
    with pytest.raises(VersionMismatchError, match="major"):
        m.start()


def test_old_sidecar_logs_are_pruned(monkeypatch, tmp_path):
    # Per-port log files accumulate across restarts (ephemeral ports differ).
    # Opening a new log prunes the oldest, keeping only the most recent few.
    logs = tmp_path / "logs"
    logs.mkdir()
    for p in range(9000, 9000 + 10):
        (logs / f"sidecar-{p}.log").write_text("old")
    m, _ = _install_fake_spawn(monkeypatch, tmp_path)
    m.log_dir = logs
    m.start()
    remaining = sorted(logs.glob("sidecar-*.log"))
    assert len(remaining) <= mgr._MAX_SIDECAR_LOGS
    # The just-opened log for the live port must survive the prune.
    assert (logs / f"sidecar-{m.port}.log").exists()


def test_context_manager_starts_and_shuts_down(monkeypatch, tmp_path):
    m, captured = _install_fake_spawn(monkeypatch, tmp_path)
    shut = {"called": 0}
    real_shutdown = m.shutdown

    def _spy(*a, **k):
        shut["called"] += 1
        return real_shutdown(*a, **k)

    monkeypatch.setattr(m, "shutdown", _spy)
    with m as started:
        assert started is m
        assert m.is_running
    assert shut["called"] >= 1


def test_health_rejects_foreign_server_on_port(monkeypatch, tmp_path):
    # A non-GAIA server returning {"status":"ok"} must NOT be accepted as our
    # sidecar — require the service identity (spec.service_id).
    monkeypatch.setenv("GAIA_GAIA_AGENT_MODE", "dev")
    src = tmp_path / "gaia"
    (src / "packaging").mkdir(parents=True)
    monkeypatch.setattr(mgr.subprocess, "Popen", lambda argv, **kw: _FakeProc())
    monkeypatch.setattr(mgr.atexit, "register", lambda fn: None)
    monkeypatch.setattr(mgr.atexit, "unregister", lambda fn: None)
    monkeypatch.setattr(mgr.os, "killpg", lambda *a: None, raising=False)
    monkeypatch.setattr(mgr.os, "getpgid", lambda pid: pid, raising=False)
    m = mgr.AgentSidecarManager(
        _python_spec_with_src(src),
        cache_dir=tmp_path,
        log_dir=tmp_path / "logs",
        health_timeout=0.3,
    )
    # Foreign server: status ok but no/wrong service identity.
    monkeypatch.setattr(
        m,
        "_http_get",
        lambda url, timeout: _FakeResp({"status": "ok", "service": "nginx"}),
    )
    with pytest.raises(HealthTimeoutError):
        m.start()


def test_pinned_version_with_missing_apiversion_fails(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_GAIA_AGENT_MODE", "dev")
    src = tmp_path / "gaia"
    (src / "packaging").mkdir(parents=True)
    monkeypatch.setattr(mgr.subprocess, "Popen", lambda argv, **kw: _FakeProc())
    monkeypatch.setattr(mgr.atexit, "register", lambda fn: None)
    monkeypatch.setattr(mgr.atexit, "unregister", lambda fn: None)
    monkeypatch.setattr(mgr.os, "killpg", lambda *a: None, raising=False)
    monkeypatch.setattr(mgr.os, "getpgid", lambda pid: pid, raising=False)
    m = mgr.AgentSidecarManager(
        _python_spec_with_src(src),
        cache_dir=tmp_path,
        log_dir=tmp_path / "logs",
        expected_api_version="1.0",
    )
    monkeypatch.setattr(m, "shutdown", lambda *a, **k: None)
    monkeypatch.setattr(
        m,
        "_http_get",
        lambda url, timeout: _FakeResp(
            {"status": "ok", "service": "gaia-agent-gaia"}
            if url.endswith("/health")
            else {"agentVersion": "0.2"}  # apiVersion intentionally absent
        ),
    )
    with pytest.raises(VersionMismatchError, match="apiVersion"):
        m.start()


def test_concurrent_start_spawns_only_one_sidecar(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_GAIA_AGENT_MODE", "dev")
    src = tmp_path / "gaia"
    (src / "packaging").mkdir(parents=True)
    spawn_count = {"n": 0}

    def _fake_popen(argv, **kwargs):
        spawn_count["n"] += 1
        return _FakeProc()

    # Widen the pre-spawn window so both threads would race past the is_running
    # check if start() were not serialized — the lock must collapse it to one.
    def _slow_free_port(host="127.0.0.1"):
        _t.sleep(0.2)
        return 50000 + spawn_count["n"]

    monkeypatch.setattr(mgr, "find_free_port", _slow_free_port)
    monkeypatch.setattr(mgr.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(mgr.atexit, "register", lambda fn: None)
    monkeypatch.setattr(mgr.atexit, "unregister", lambda fn: None)
    m = mgr.AgentSidecarManager(
        _python_spec_with_src(src), cache_dir=tmp_path, log_dir=tmp_path / "logs"
    )
    monkeypatch.setattr(
        m,
        "_http_get",
        lambda url, timeout: _FakeResp(
            {"status": "ok", "service": "gaia-agent-gaia"}
            if url.endswith("/health")
            else {"apiVersion": "1.0", "agentVersion": "0.2"}
        ),
    )

    results = []

    def _run():
        try:
            results.append(m.start())
        except Exception as e:  # noqa: BLE001
            results.append(e)

    t1, t2 = threading.Thread(target=_run), threading.Thread(target=_run)
    t1.start()
    t2.start()
    t1.join(10)
    t2.join(10)
    # Only one spawn despite two concurrent start() calls; both got the base_url.
    assert spawn_count["n"] == 1, spawn_count
    assert all(isinstance(r, str) for r in results), results


class _ExitedProc:
    """A proc that exited early (e.g. uvicorn lost a port race on bind)."""

    def __init__(self, pid=1, code=1):
        self.pid = pid
        self.returncode = code

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode


def test_start_retries_on_early_exit_then_succeeds(monkeypatch, tmp_path):
    # Port-race mitigation: if the sidecar exits early (bind failure), start()
    # retries with a fresh port instead of surfacing a spurious failure.
    monkeypatch.setenv("GAIA_GAIA_AGENT_MODE", "dev")
    src = tmp_path / "gaia"
    (src / "packaging").mkdir(parents=True)
    procs = [_ExitedProc(), _FakeProc()]  # first dies, second lives
    ports = []

    def _fake_popen(argv, **kwargs):
        ports.append(argv[argv.index("--port") + 1])
        return procs.pop(0)

    monkeypatch.setattr(mgr.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(mgr.atexit, "register", lambda fn: None)
    monkeypatch.setattr(mgr.atexit, "unregister", lambda fn: None)
    # Answer the group-alive probe (killpg(pgid, 0)) without touching a real pid.
    monkeypatch.setattr(mgr.os, "killpg", lambda *a: None, raising=False)
    monkeypatch.setattr(mgr.os, "getpgid", lambda pid: pid, raising=False)

    m = mgr.AgentSidecarManager(
        _python_spec_with_src(src), cache_dir=tmp_path, log_dir=tmp_path / "logs"
    )
    monkeypatch.setattr(
        m,
        "_http_get",
        lambda url, timeout: _FakeResp(
            {"status": "ok", "service": "gaia-agent-gaia"}
            if url.endswith("/health")
            else {"apiVersion": "1.0"}
        ),
    )
    base = m.start()
    assert base.startswith("http://127.0.0.1:")
    assert m.api_version == "1.0"
    assert len(ports) == 2  # retried once with a fresh port


def test_start_does_not_retry_on_health_timeout(monkeypatch, tmp_path):
    # A genuine hang (process alive but never healthy) must NOT be retried —
    # retrying a 30s timeout would multiply latency. Fail loudly, once.
    monkeypatch.setenv("GAIA_GAIA_AGENT_MODE", "dev")
    src = tmp_path / "gaia"
    (src / "packaging").mkdir(parents=True)
    spawns = []

    def _fake_popen(argv, **kwargs):
        spawns.append(argv)
        return _FakeProc()

    monkeypatch.setattr(mgr.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(mgr.atexit, "register", lambda fn: None)
    monkeypatch.setattr(mgr.atexit, "unregister", lambda fn: None)
    monkeypatch.setattr(mgr.os, "killpg", lambda *a: None, raising=False)
    monkeypatch.setattr(mgr.os, "getpgid", lambda pid: pid, raising=False)

    m = mgr.AgentSidecarManager(
        _python_spec_with_src(src),
        cache_dir=tmp_path,
        log_dir=tmp_path / "logs",
        health_timeout=0.3,
    )

    class _Boom:
        status_code = 503
        text = "starting"

        def json(self):
            return {"status": "starting"}

    monkeypatch.setattr(m, "_http_get", lambda url, timeout: _Boom())
    with pytest.raises(HealthTimeoutError):
        m.start()
    assert len(spawns) == 1  # no retry on timeout


def test_a_failed_start_names_its_saved_problem_report(monkeypatch, tmp_path):
    # The Agent UI shows the daemon's error text, so the report's id has to be in it.
    from gaia.llm import failure_record

    monkeypatch.setattr(
        failure_record,
        "record_local_failure",
        lambda *a, **k: "GF-20261130-001904-b74e",
    )
    monkeypatch.setenv("GAIA_GAIA_AGENT_MODE", "dev")
    m = mgr.AgentSidecarManager(
        _python_spec_with_src(tmp_path / "missing"), cache_dir=tmp_path
    )

    with pytest.raises(SidecarSpawnError) as caught:
        m.start()

    assert str(caught.value).endswith(
        "A problem report for this was saved on this PC as "
        "GF-20261130-001904-b74e; nothing was sent anywhere."
    )
    assert caught.value.kind == "start_failed"


# ---------------------------------------------------------------------------
# NEW in this generalization: resolved_mode is captured at spawn time, not
# recomputed live from the (spec-driven) mode property.
# ---------------------------------------------------------------------------


def test_resolved_mode_captures_spawn_time_mode_not_live_env(monkeypatch, tmp_path):
    """After a successful start(), resolved_mode reports the mode that was
    ACTUALLY used to spawn — captured once, not live-recomputed. Changing the
    env var after start() must move .mode (the live property) but leave
    .resolved_mode unchanged."""
    m, captured = _install_fake_spawn(monkeypatch, tmp_path)  # spawns in "dev"
    m.start()
    assert m.resolved_mode == "dev"

    monkeypatch.setenv("GAIA_GAIA_AGENT_MODE", "user")
    assert m.mode == "user"
    assert m.resolved_mode == "dev"


def test_builtin_gaia_spec_token_env_vars_match_the_hub_wheel_contract():
    # Cross-repo literal: must equal gaiapy.caller_auth's values. The
    # flagship sidecar exposes shell and file tools, so a drifted
    # literal means the daemon mints a token the sidecar never reads and the
    # port silently falls back to unauthenticated.
    gaia = builtin_specs()["gaia"]
    assert gaia.token_env_var == "GAIA_GAIA_SIDECAR_TOKEN"
    assert gaia.token_file_env_var == "GAIA_GAIA_SIDECAR_TOKEN_FILE"


def test_gaia_spec_literals_match_the_installed_caller_auth_module():
    # The real assertion, when the hub wheel is importable.
    caller_auth = pytest.importorskip("gaiapy.caller_auth")
    gaia = builtin_specs()["gaia"]
    assert gaia.token_env_var == caller_auth.TOKEN_ENV_VAR
    assert gaia.token_file_env_var == caller_auth.TOKEN_FILE_ENV_VAR


def test_the_flagship_gets_time_for_a_cold_first_start():
    """30 s timed out a first start on a cold Windows runner before it answered."""
    assert builtin_specs()["gaia"].health_timeout >= 120.0


# ---------------------------------------------------------------------------
# LEMONADE_BASE_URL the Agent UI chose GAIA's own over (#6671)
# ---------------------------------------------------------------------------

_DEAD_ENV_URL = "http://127.0.0.1:59999/api/v1"


def _ignore_env_url(monkeypatch, tmp_path, *, gaia_running=True):
    """The daemon inherited LEMONADE_BASE_URL; setup then chose GAIA's own."""
    import json

    from gaia.config import GaiaConfig

    home = tmp_path / "gaia-home"
    monkeypatch.setenv("GAIA_HOME", str(home))
    monkeypatch.delenv("GAIA_LEMONADE_EMBEDDED", raising=False)
    monkeypatch.setenv("LEMONADE_BASE_URL", _DEAD_ENV_URL)
    monkeypatch.setenv("LEMONADE_API_KEY", "dead-server-key")
    GaiaConfig.save_keys(
        {"lemonade_mode": "gaia", "lemonade_env_url_ignored": _DEAD_ENV_URL}
    )
    if gaia_running:
        state = home / "lemonade" / "state.json"
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps({"port": 63207, "api_key": "k"}), encoding="utf-8")


def test_a_sidecar_never_inherits_an_ignored_lemonade_base_url(monkeypatch, tmp_path):
    # The agent binary is built separately and may not read the saved choice.
    _ignore_env_url(monkeypatch, tmp_path)
    m, captured = _install_fake_spawn(monkeypatch, tmp_path)
    # The launch secret is pinned by its own tests; this pins the Lemonade env.
    monkeypatch.setattr(m, "_apply_secret_delivery", lambda env: None)
    m.start()
    env = captured["popen_kwargs"]["env"]
    assert env["LEMONADE_BASE_URL"] == "http://localhost:63207/api/v1"
    assert env["GAIA_LEMONADE_EMBEDDED"] == "1"
    assert "LEMONADE_API_KEY" not in env
    assert m.uses_ignored_lemonade is False
    m.shutdown()


def test_a_sidecar_gets_no_url_while_gaias_own_is_not_running(monkeypatch, tmp_path):
    _ignore_env_url(monkeypatch, tmp_path, gaia_running=False)
    m, captured = _install_fake_spawn(monkeypatch, tmp_path)
    # The launch secret is pinned by its own tests; this pins the Lemonade env.
    monkeypatch.setattr(m, "_apply_secret_delivery", lambda env: None)
    m.start()
    env = captured["popen_kwargs"]["env"]
    assert "LEMONADE_BASE_URL" not in env and "LEMONADE_API_KEY" not in env
    m.shutdown()


def test_a_sidecar_spawned_before_the_switch_is_marked_stale(monkeypatch, tmp_path):
    from gaia.config import GaiaConfig

    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia-home"))
    monkeypatch.delenv("GAIA_LEMONADE_EMBEDDED", raising=False)
    monkeypatch.setenv("LEMONADE_BASE_URL", _DEAD_ENV_URL)
    m, captured = _install_fake_spawn(monkeypatch, tmp_path)
    # The launch secret is pinned by its own tests; this pins the Lemonade env.
    monkeypatch.setattr(m, "_apply_secret_delivery", lambda env: None)
    m.start()
    assert captured["popen_kwargs"]["env"]["LEMONADE_BASE_URL"] == _DEAD_ENV_URL
    assert m.uses_ignored_lemonade is False
    GaiaConfig.save_key("lemonade_env_url_ignored", _DEAD_ENV_URL)
    assert m.uses_ignored_lemonade is True
    m.shutdown()


@pytest.mark.parametrize("agent_id", sorted(builtin_specs()))
def test_every_builtin_sidecar_declares_a_token_file_channel(agent_id):
    # A sidecar refuses to start without a token, so the daemon must always
    # have a file leg to hand one over.
    spec = builtin_specs()[agent_id]
    assert spec.token_env_var
    assert spec.token_file_env_var
    assert spec.secret_file_min_version


@pytest.mark.parametrize("agent_id", sorted(builtin_specs()))
@pytest.mark.parametrize("installed_version", [None, "99.0.0"])
def test_every_builtin_sidecar_launch_carries_the_token_file(
    agent_id, installed_version, tmp_path
):
    spec = builtin_specs()[agent_id]
    m = mgr.AgentSidecarManager(spec, cache_dir=tmp_path, log_dir=tmp_path / "logs")
    m.resolved_mode = "user" if installed_version else "dev"
    m.installed_binary_version = installed_version
    env = {spec.token_env_var: "stale-inherited-token"}
    m._apply_secret_delivery(env)
    try:
        assert m.secret_delivery == "file"
        secret = Path(env[spec.token_file_env_var])
        assert secret.read_text(encoding="utf-8") == m.auth_token
        assert spec.token_env_var not in env
    finally:
        m._cleanup_secret_file()


# ---------------------------------------------------------------------------
# Re-ensuring a running sidecar: gaiacpp has no dev variant, the Python agent does.
# ---------------------------------------------------------------------------


def _registry_around(m):
    from gaia.daemon.sidecars.registry import SidecarRegistry

    reg = SidecarRegistry({m.spec.agent_id: m.spec})
    reg._manager_factory = lambda spec, **kwargs: m
    return reg


def test_a_dev_caller_reattaches_to_a_running_gaiacpp(monkeypatch, tmp_path):
    from gaia.daemon.sidecars import fetch

    binary = tmp_path / fetch.native_flagship_executable_name()
    binary.write_bytes(b"not a real program")
    monkeypatch.setattr(fetch, "chosen_flagship", lambda: fetch.NATIVE_FLAGSHIP)
    monkeypatch.setattr(fetch, "verified_native_flagship", lambda: binary)
    monkeypatch.setattr(fetch, "native_flagship_version", lambda b: "0.1.0")
    m, captured = _install_fake_spawn(
        monkeypatch, tmp_path, spec=builtin_specs()["gaia"]
    )  # caller env is "dev"
    reg = _registry_around(m)
    checkout = str(m.spec.dev_src_dir)

    first = reg.ensure("gaia", mode="dev", dev_src_dir=checkout)
    assert captured["argv"][0] == str(binary)
    assert first["mode"] == "user"

    second = reg.ensure("gaia", mode="dev", dev_src_dir=checkout)
    assert second["state"] == "running"
    assert second["pid"] == first["pid"]
    assert reg.ensure("gaia", mode="user")["pid"] == first["pid"]


def test_a_python_dev_sidecar_still_refuses_another_mode_or_checkout(
    monkeypatch, tmp_path
):
    from gaia.daemon.sidecars.errors import ModeConflictError

    m, captured = _install_fake_spawn(monkeypatch, tmp_path)
    reg = _registry_around(m)
    checkout = str(m.spec.dev_src_dir)

    first = reg.ensure(m.spec.agent_id, mode="dev", dev_src_dir=checkout)
    assert "uvicorn" in captured["argv"]
    assert (
        reg.ensure(m.spec.agent_id, mode="dev", dev_src_dir=checkout)["pid"]
        == first["pid"]
    )

    with pytest.raises(ModeConflictError, match="'dev' mode but 'user'"):
        reg.ensure(m.spec.agent_id, mode="user")
    elsewhere = tmp_path / "other" / "hub" / "agents" / m.spec.agent_id / "python"
    with pytest.raises(ModeConflictError, match="not the caller's checkout"):
        reg.ensure(m.spec.agent_id, mode="dev", dev_src_dir=str(elsewhere))


def test_native_flagship_forwards_saved_feature_tier_unless_env_wins(
    monkeypatch, tmp_path
):
    from gaia.config import GaiaConfig
    from gaia.daemon.sidecars import fetch

    binary = tmp_path / fetch.native_flagship_executable_name()
    binary.write_bytes(b"not a real program")
    monkeypatch.setattr(fetch, "chosen_flagship", lambda: fetch.NATIVE_FLAGSHIP)
    monkeypatch.setattr(fetch, "verified_native_flagship", lambda: binary)
    monkeypatch.setattr(fetch, "native_flagship_version", lambda b: "0.1.0")
    monkeypatch.setenv("GAIA_HOME", str(tmp_path))
    monkeypatch.delenv("GAIA_FEATURE_TIER", raising=False)
    monkeypatch.delenv("GAIA_DEVELOPER_MODE", raising=False)

    m = mgr.AgentSidecarManager(
        builtin_specs()["gaia"], cache_dir=tmp_path, log_dir=tmp_path / "logs"
    )

    # Saved feature_tier is ignored while developer_mode is off.
    GaiaConfig.save_key("developer_mode", False)
    GaiaConfig.save_key("feature_tier", "compact")
    argv, _ = m.build_spawn_command(port=45678)
    assert "--feature-tier" not in argv

    # With developer_mode on, config.json feature_tier is forwarded via --feature-tier.
    GaiaConfig.save_key("developer_mode", True)
    argv, _ = m.build_spawn_command(port=45678)
    assert argv[-2:] == ["--feature-tier", "compact"]

    # GAIA_FEATURE_TIER in the environment keeps precedence over config.json.
    monkeypatch.setenv("GAIA_FEATURE_TIER", "full")
    argv, _ = m.build_spawn_command(port=45678)
    assert "--feature-tier" not in argv


@pytest.mark.parametrize(
    "requested, program",
    [(None, "gaiacpp"), ("gaiapy", "gaiacpp"), ("gaiacpp", "gaiacpp")],
)
def test_the_flagship_starts_on_the_requested_program_and_records_it(
    monkeypatch, tmp_path, requested, program
):
    from gaia.daemon.sidecars import fetch

    binary = tmp_path / fetch.native_flagship_executable_name()
    binary.write_bytes(b"not a real program")
    monkeypatch.setattr(fetch, "saved_flagship", lambda: fetch.NATIVE_FLAGSHIP)
    monkeypatch.setattr(fetch, "chosen_flagship", lambda: fetch.NATIVE_FLAGSHIP)
    monkeypatch.setattr(fetch, "verified_native_flagship", lambda: binary)
    monkeypatch.setattr(fetch, "native_flagship_version", lambda b: "0.1.0")
    m, _ = _install_fake_spawn(monkeypatch, tmp_path, spec=builtin_specs()["gaia"])
    m.resolved_mode = m.mode
    m.requested_program = requested

    argv, _ = m.build_spawn_command(port=40123)

    assert m.program == program
    assert (argv[0] == str(binary)) is (program == "gaiacpp")


# ---------------------------------------------------------------------------
# gaiacpp can't read GAIA's credential store: it is handed the saved key of the
# user's own Lemonade, scoped to that server, and restarted when the server changes.
# ---------------------------------------------------------------------------


def _native_manager(monkeypatch, tmp_path):
    from gaia.daemon.sidecars import fetch

    binary = tmp_path / fetch.native_flagship_executable_name()
    binary.write_bytes(b"not a real program")
    monkeypatch.setattr(fetch, "chosen_flagship", lambda: fetch.NATIVE_FLAGSHIP)
    monkeypatch.setattr(fetch, "verified_native_flagship", lambda: binary)
    monkeypatch.setattr(fetch, "native_flagship_version", lambda b: "0.1.0")
    monkeypatch.setenv("GAIA_HOME", str(tmp_path))
    # Exercise key forwarding independently of the launcher's installation path.
    monkeypatch.setattr(mgr, "_own_gaia_cli", lambda: None)
    for var in ("LEMONADE_API_KEY", "LEMONADE_BASE_URL", "GAIA_LEMONADE_EMBEDDED"):
        monkeypatch.delenv(var, raising=False)
    return mgr.AgentSidecarManager(
        builtin_specs()["gaia"], cache_dir=tmp_path, log_dir=tmp_path / "logs"
    )


def _use_users_server(monkeypatch, url="http://10.0.0.5:13305", key="users-key"):
    from gaia.config import GaiaConfig

    GaiaConfig.save_key("lemonade_mode", "external")
    GaiaConfig.save_key("lemonade_base_url", url)
    GaiaConfig.save_key("lemonade_api_key_stored", bool(key))
    monkeypatch.setattr(
        "gaia.connectors.store.peek_secret",
        lambda name: key if name == "lemonade_api_key" else None,
    )


def _helper_environment():
    from gaia.browser.driver import installed

    env = {
        "GAIA_SKILL_PYTHON": sys.executable,
        "GAIA_MAIL_PYTHON": sys.executable,
        "GAIA_DATA_PYTHON": sys.executable,
        "GAIA_MEDIA_PYTHON": sys.executable,
    }
    if installed():
        env["GAIA_BROWSER_PYTHON"] = sys.executable
    if sys.platform == "linux":
        env["GAIA_WORKSPACE_PYTHON"] = sys.executable
    return env


def test_gaiacpp_gets_the_key_of_the_users_own_lemonade_with_its_address(
    monkeypatch, tmp_path
):
    m = _native_manager(monkeypatch, tmp_path)
    _use_users_server(monkeypatch)
    _argv, kwargs = m.build_spawn_command(port=45678)
    assert kwargs["env"] == {
        **_helper_environment(),
        "LEMONADE_BASE_URL": "http://10.0.0.5:13305/api/v1",
        "LEMONADE_API_KEY": "users-key",
        "GAIA_LEMONADE_EMBEDDED": "",
    }
    assert not m.uses_ignored_lemonade


def test_gaiacpp_is_restarted_once_gaia_uses_another_server(monkeypatch, tmp_path):
    from gaia.config import GaiaConfig

    m = _native_manager(monkeypatch, tmp_path)
    _use_users_server(monkeypatch)
    m.build_spawn_command(port=45678)
    GaiaConfig.save_key("lemonade_base_url", "http://10.0.0.9:13305")
    assert m.uses_ignored_lemonade, "the key it holds is for a server GAIA left"
    GaiaConfig.save_key("lemonade_mode", "gaia")
    assert m.uses_ignored_lemonade


def test_gaiacpp_gets_no_key_without_a_saved_one(monkeypatch, tmp_path):
    m = _native_manager(monkeypatch, tmp_path)
    assert m.build_spawn_command(port=45678)[1].get("env", {}) == _helper_environment()
    _use_users_server(monkeypatch, key="")
    assert m.build_spawn_command(port=45678)[1].get("env", {}) == _helper_environment()
    assert not m.uses_ignored_lemonade


def test_the_users_own_lemonade_key_in_the_environment_wins(monkeypatch, tmp_path):
    m = _native_manager(monkeypatch, tmp_path)
    _use_users_server(monkeypatch)
    monkeypatch.setenv("LEMONADE_API_KEY", "from-the-shell")
    assert m.build_spawn_command(port=45678)[1].get("env", {}) == _helper_environment()
    # GAIA's own export is not the user's key: the saved one still goes.
    monkeypatch.setenv("GAIA_LEMONADE_EMBEDDED", "1")
    assert (
        m.build_spawn_command(port=45678)[1]["env"]["LEMONADE_API_KEY"] == "users-key"
    )


def test_a_saved_key_the_store_cannot_return_stops_the_start_loudly(
    monkeypatch, tmp_path
):
    m = _native_manager(monkeypatch, tmp_path)
    _use_users_server(monkeypatch)
    monkeypatch.setattr("gaia.connectors.store.peek_secret", lambda name: None)
    with pytest.raises(mgr.SidecarSpawnError, match="credential store"):
        m.build_spawn_command(port=45678)
