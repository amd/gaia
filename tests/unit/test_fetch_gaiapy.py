# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Unit tests for installer/tui/fetch_gaiapy.py.

This script is the integrity boundary for a binary that ends up inside a signed
installer, so every branch is exercised offline: the committed lock is replaced
with a temp one and urlopen is stubbed. Nothing here touches the network.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "installer" / "tui" / "fetch_gaiapy.py"
_spec = importlib.util.spec_from_file_location("fetch_gaiapy", _SCRIPT)
fetch_gaiapy = importlib.util.module_from_spec(_spec)  # type: ignore[arg-type]
sys.modules["fetch_gaiapy"] = fetch_gaiapy
_spec.loader.exec_module(fetch_gaiapy)  # type: ignore[union-attr]

PLACEHOLDER = "PENDING-replace-with-real-sha256"
VERSION = "0.1.1"
WIN_KEY = "win32-x64"
WIN_FILE = "gaia-agent-win32-x64.exe"

BODY = b"\x4d\x5a" + b"pretend this is a signed sidecar" * 8
BODY_SHA = hashlib.sha256(BODY).hexdigest()
# A well-formed digest that is deliberately NOT the body's.
DECOY_SHA = "a" * 64


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


_OMIT = object()  # pass as a value to drop that key from the lock entry


def _platform_entry(**overrides) -> dict:
    entry = {
        "filename": WIN_FILE,
        "executable": "gaia-agent.exe",
        "sha256": BODY_SHA,
        "size": len(BODY),
    }
    entry.update(overrides)
    return {k: v for k, v in entry.items() if v is not _OMIT}


def _lock(platforms: dict, *, version: str = VERSION) -> dict:
    return {
        "components": {"sidecar": {"componentVersion": version, "platforms": platforms}}
    }


@pytest.fixture
def write_lock(tmp_path, monkeypatch):
    """Point the script at a temp repo root; return a writer for its lock."""
    monkeypatch.setattr(fetch_gaiapy, "_repo_root", lambda: tmp_path)

    def _write(lock: dict) -> Path:
        path = tmp_path / fetch_gaiapy.BINARIES_LOCK
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(lock), encoding="utf-8")
        return path

    return _write


class _FakeResponse:
    """Just enough of an http.client.HTTPResponse for the two call sites."""

    def __init__(self, payload: bytes):
        self._payload = payload
        self._sent = False

    def read(self, _size=None) -> bytes:
        if self._sent:
            return b""
        self._sent = True
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def _manifest(*, filename: str = WIN_FILE, sha256: str = DECOY_SHA) -> dict:
    """A hub manifest whose digest deliberately disagrees with the lock."""
    return {
        "versions": {
            VERSION: {
                "artifacts": [
                    {
                        "filename": filename,
                        "path": f"/agents/gaia/{VERSION}/{filename}",
                        "sha256": sha256,
                    }
                ]
            }
        }
    }


@pytest.fixture
def serve(monkeypatch):
    """Stub urlopen; return the list of URLs the script asked for."""

    def _serve(*, manifest: dict | None = None, body: bytes = BODY) -> list[str]:
        asked: list[str] = []
        payload = json.dumps(_manifest() if manifest is None else manifest).encode()

        def _urlopen(request, timeout=None):  # noqa: ARG001
            url = request.full_url
            asked.append(url)
            return _FakeResponse(payload if url.endswith("manifest.json") else body)

        monkeypatch.setattr(fetch_gaiapy.urllib.request, "urlopen", _urlopen)
        return asked

    return _serve


def run_main(monkeypatch, *argv) -> int:
    monkeypatch.setattr(sys, "argv", ["fetch_gaiapy.py", *[str(a) for a in argv]])
    return fetch_gaiapy.main()


def exit_status(excinfo) -> int:
    """The status the interpreter would exit with for this SystemExit."""
    code = excinfo.value.code
    return code if isinstance(code, int) else 1


# ---------------------------------------------------------------------------
# _expected_sha256 -- the lock must carry a real digest or nothing proceeds
# ---------------------------------------------------------------------------


def test_placeholder_digest_is_a_hard_stop(write_lock):
    lock_path = write_lock(_lock({WIN_KEY: _platform_entry(sha256=PLACEHOLDER)}))
    sidecar, _ = fetch_gaiapy._sidecar_lock()
    with pytest.raises(SystemExit) as e:
        fetch_gaiapy._expected_sha256(sidecar, WIN_KEY, lock_path)
    message = str(e.value)
    assert PLACEHOLDER in message
    assert fetch_gaiapy.LOCK_GENERATOR in message
    assert "flagship-lock/v" in message  # names the fix: merge the lock PR
    assert "origin verifying itself" in message  # rules out the tempting fallback


def test_truncated_digest_is_a_hard_stop(write_lock):
    lock_path = write_lock(_lock({WIN_KEY: _platform_entry(sha256=BODY_SHA[:32])}))
    sidecar, _ = fetch_gaiapy._sidecar_lock()
    with pytest.raises(SystemExit) as e:
        fetch_gaiapy._expected_sha256(sidecar, WIN_KEY, lock_path)
    assert fetch_gaiapy.LOCK_GENERATOR in str(e.value)


def test_missing_sha256_key_is_a_hard_stop(write_lock):
    lock_path = write_lock(_lock({WIN_KEY: _platform_entry(sha256=_OMIT)}))
    sidecar, _ = fetch_gaiapy._sidecar_lock()
    with pytest.raises(SystemExit) as e:
        fetch_gaiapy._expected_sha256(sidecar, WIN_KEY, lock_path)
    assert "no real sha256" in str(e.value)
    assert "cannot be verified" in str(e.value)


def test_absent_platform_is_not_an_error_but_a_distinct_signal(write_lock):
    lock_path = write_lock(_lock({"linux-x64": _platform_entry()}))
    sidecar, _ = fetch_gaiapy._sidecar_lock()
    with pytest.raises(fetch_gaiapy.NoSidecarForPlatform):
        fetch_gaiapy._expected_sha256(sidecar, WIN_KEY, lock_path)


def test_digest_case_is_normalized(write_lock):
    lock_path = write_lock(_lock({WIN_KEY: _platform_entry(sha256=BODY_SHA.upper())}))
    sidecar, _ = fetch_gaiapy._sidecar_lock()
    assert fetch_gaiapy._expected_sha256(sidecar, WIN_KEY, lock_path) == BODY_SHA


def test_unreadable_lock_names_the_path_and_the_generator(tmp_path, monkeypatch):
    monkeypatch.setattr(fetch_gaiapy, "_repo_root", lambda: tmp_path)
    with pytest.raises(SystemExit) as e:
        fetch_gaiapy._sidecar_lock()
    assert str(fetch_gaiapy.BINARIES_LOCK.name) in str(e.value)
    assert fetch_gaiapy.LOCK_GENERATOR in str(e.value)


# ---------------------------------------------------------------------------
# _download_and_verify -- a mismatch leaves nothing behind
# ---------------------------------------------------------------------------


def test_digest_mismatch_deletes_the_partial_and_stops(tmp_path, serve):
    serve()
    dest = tmp_path / "gaia-agent.exe"
    with pytest.raises(SystemExit) as e:
        fetch_gaiapy._download_and_verify(
            "https://hub.amd-gaia.ai/x", dest, DECOY_SHA, None
        )
    assert exit_status(e) == 1
    assert "SHA-256 mismatch" in str(e.value)
    assert "flagship-lock/v" in str(e.value)  # a stale lock names its fix
    assert not dest.exists()
    assert list(tmp_path.iterdir()) == []  # no .partial left for a later step


def test_size_mismatch_deletes_the_partial_and_stops(tmp_path, serve):
    serve()
    dest = tmp_path / "gaia-agent"
    with pytest.raises(SystemExit) as e:
        fetch_gaiapy._download_and_verify(
            "https://hub.amd-gaia.ai/x", dest, BODY_SHA, len(BODY) + 1
        )
    assert "size mismatch" in str(e.value)
    assert list(tmp_path.iterdir()) == []


def test_verified_download_replaces_any_existing_file(tmp_path, serve):
    serve()
    dest = tmp_path / "gaia-agent"
    dest.write_bytes(b"stale")
    fetch_gaiapy._download_and_verify(
        "https://hub.amd-gaia.ai/x", dest, BODY_SHA, len(BODY)
    )
    assert dest.read_bytes() == BODY
    assert list(tmp_path.iterdir()) == [dest]


# ---------------------------------------------------------------------------
# main() -- the lock is the authority, not the origin
# ---------------------------------------------------------------------------


def test_happy_path_verifies_against_the_lock_not_the_manifest(
    tmp_path, write_lock, serve, monkeypatch, capsys
):
    write_lock(_lock({WIN_KEY: _platform_entry()}))
    # The manifest advertises a different digest; the lock's must be the one used.
    asked = serve(manifest=_manifest(sha256=DECOY_SHA))
    out = tmp_path / "payload"

    assert run_main(monkeypatch, "--platform", "win-x64", "--out", out) == 0
    assert (out / "gaia-agent.exe").read_bytes() == BODY
    assert BODY_SHA in capsys.readouterr().out
    assert any(WIN_FILE in url for url in asked)


def test_lock_digest_wins_even_when_the_manifest_matches_the_bytes(
    tmp_path, write_lock, serve, monkeypatch
):
    write_lock(_lock({WIN_KEY: _platform_entry(sha256=DECOY_SHA)}))
    serve(manifest=_manifest(sha256=BODY_SHA))
    with pytest.raises(SystemExit) as e:
        run_main(monkeypatch, "--platform", "win-x64", "--out", tmp_path / "payload")
    assert "SHA-256 mismatch" in str(e.value)


def test_absent_platform_exits_three_and_placeholder_exits_one(
    tmp_path, write_lock, serve, monkeypatch, capsys
):
    # The workflow skips an installer only on exit 3, so these must not converge.
    write_lock(_lock({"linux-x64": _platform_entry(filename="gaia-agent-linux-x64")}))
    serve()
    assert (
        run_main(monkeypatch, "--platform", "win-x64", "--out", tmp_path / "a")
        == fetch_gaiapy.EXIT_NO_SIDECAR_FOR_PLATFORM
    )
    assert "Build no installer for win-x64" in capsys.readouterr().err

    write_lock(_lock({WIN_KEY: _platform_entry(sha256=PLACEHOLDER)}))
    with pytest.raises(SystemExit) as e:
        run_main(monkeypatch, "--platform", "win-x64", "--out", tmp_path / "b")
    assert exit_status(e) == 1
    assert not (tmp_path / "b").exists()  # nothing staged


def test_version_disagreeing_with_the_lock_is_refused(
    tmp_path, write_lock, serve, monkeypatch
):
    write_lock(_lock({WIN_KEY: _platform_entry()}))
    serve()
    with pytest.raises(SystemExit) as e:
        run_main(
            monkeypatch,
            "--platform",
            "win-x64",
            "--out",
            tmp_path / "payload",
            "--version",
            "9.9.9",
        )
    assert "9.9.9" in str(e.value)
    assert VERSION in str(e.value)
    assert not (tmp_path / "payload").exists()


def test_lock_without_a_component_version_is_refused(
    tmp_path, write_lock, serve, monkeypatch
):
    write_lock(_lock({WIN_KEY: _platform_entry()}, version=""))
    serve()
    with pytest.raises(SystemExit) as e:
        run_main(monkeypatch, "--platform", "win-x64", "--out", tmp_path / "payload")
    assert "componentVersion" in str(e.value)


# ---------------------------------------------------------------------------
# The artifact name comes from the lock, not from a rebuilt string
# ---------------------------------------------------------------------------


def test_artifact_name_is_read_from_the_lock(tmp_path, write_lock, serve, monkeypatch):
    renamed = "gaia-agent-flagship-win32-x64.exe"
    write_lock(_lock({WIN_KEY: _platform_entry(filename=renamed)}))
    asked = serve(manifest=_manifest(filename=renamed))

    assert (
        run_main(monkeypatch, "--platform", "win-x64", "--out", tmp_path / "payload")
        == 0
    )
    assert any(renamed in url for url in asked)


def test_missing_filename_in_the_lock_is_a_hard_stop(
    tmp_path, write_lock, serve, monkeypatch
):
    lock_path = write_lock(_lock({WIN_KEY: _platform_entry(filename=_OMIT)}))
    serve()
    with pytest.raises(SystemExit) as e:
        run_main(monkeypatch, "--platform", "win-x64", "--out", tmp_path / "payload")
    assert str(lock_path) in str(e.value)
    assert fetch_gaiapy.LOCK_GENERATOR in str(e.value)


def test_empty_filename_in_the_lock_is_a_hard_stop(
    tmp_path, write_lock, serve, monkeypatch
):
    write_lock(_lock({WIN_KEY: _platform_entry(filename="")}))
    serve()
    with pytest.raises(SystemExit) as e:
        run_main(monkeypatch, "--platform", "win-x64", "--out", tmp_path / "payload")
    assert "filename" in str(e.value)


def test_artifact_missing_from_the_manifest_names_what_is_published(
    tmp_path, write_lock, serve, monkeypatch
):
    write_lock(_lock({WIN_KEY: _platform_entry()}))
    serve(manifest=_manifest(filename="something-else.exe"))
    with pytest.raises(SystemExit) as e:
        run_main(monkeypatch, "--platform", "win-x64", "--out", tmp_path / "payload")
    assert "something-else.exe" in str(e.value)
    assert "do not build one" in str(e.value)


# ---------------------------------------------------------------------------
# Platforms the flagship has no build for are rejected by argparse
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("platform", ["win-arm64", "linux-arm64"])
def test_platforms_without_a_flagship_build_are_argparse_errors(
    tmp_path, write_lock, monkeypatch, platform
):
    write_lock(_lock({WIN_KEY: _platform_entry()}))
    with pytest.raises(SystemExit) as e:
        run_main(monkeypatch, "--platform", platform, "--out", tmp_path / "payload")
    assert exit_status(e) == 2
    assert platform not in fetch_gaiapy.PLATFORM_KEYS


def test_platform_has_sidecar_reflects_the_lock(write_lock):
    write_lock(_lock({WIN_KEY: _platform_entry()}))
    assert fetch_gaiapy.platform_has_sidecar("win-x64") is True
    assert fetch_gaiapy.platform_has_sidecar("linux-x64") is False


# ---------------------------------------------------------------------------
# The install record -- what the daemon checks the packaged agent against
# ---------------------------------------------------------------------------

HOST_KEY = {"win32": "win-x64", "darwin": "darwin-arm64"}.get(sys.platform, "linux-x64")


def test_the_record_name_is_the_one_the_daemon_reads():
    from gaia.daemon.sidecars import fetch

    assert fetch_gaiapy.INSTALL_RECORD_NAME == fetch.INSTALL_RECORD_NAME


def test_a_verified_download_is_recorded_with_the_lock_version_and_digest(
    tmp_path, write_lock, serve, monkeypatch
):
    write_lock(_lock({WIN_KEY: _platform_entry()}))
    serve()
    out = tmp_path / "payload"
    assert run_main(monkeypatch, "--platform", "win-x64", "--out", out) == 0
    record = json.loads((out / fetch_gaiapy.INSTALL_RECORD_NAME).read_text())
    assert record == {"id": "gaia", "version": VERSION, "sha256": BODY_SHA}
    assert sorted(p.name for p in out.iterdir()) == [
        "gaia-agent.exe",
        fetch_gaiapy.INSTALL_RECORD_NAME,
    ]


def test_a_rejected_download_writes_no_record(tmp_path, write_lock, serve, monkeypatch):
    write_lock(_lock({WIN_KEY: _platform_entry()}))
    serve(body=BODY + b"tampered")
    out = tmp_path / "payload"
    with pytest.raises(SystemExit, match="SHA-256 mismatch"):
        run_main(monkeypatch, "--platform", "win-x64", "--out", out)
    assert not (out / fetch_gaiapy.INSTALL_RECORD_NAME).exists()


@pytest.mark.parametrize(
    "version, sha", [("", BODY_SHA), (VERSION, PLACEHOLDER), (VERSION, BODY_SHA[:63])]
)
def test_a_record_is_never_written_without_a_version_and_a_digest(
    tmp_path, version, sha
):
    with pytest.raises(SystemExit):
        fetch_gaiapy.write_install_record(tmp_path / "gaia-agent", version, sha)
    assert list(tmp_path.iterdir()) == []


def _installed_package(tmp_path, monkeypatch, write_lock, serve, *, on_path):
    """A terminal package's layout: gaia-agent and its record, the frozen gaia.

    ``on_path``: the .deb/.rpm/.pkg layout (agent in a bin dir on PATH, gaia in
    lib/); otherwise the Windows setup's (everything in one folder).
    """
    from gaia.daemon.sidecars import fetch
    from gaia.daemon.sidecars import platform as plat

    write_lock(_lock({fetch_gaiapy.PLATFORM_KEYS[HOST_KEY]: _platform_entry()}))
    serve()
    agent_dir = tmp_path / "pkg" / ("bin" if on_path else "Programs")
    gaia_dir = tmp_path / "pkg" / "lib" if on_path else agent_dir
    gaia_dir.mkdir(parents=True, exist_ok=True)
    name = fetch.flagship_executable_name()
    assert (
        run_main(
            monkeypatch,
            "--platform",
            HOST_KEY,
            "--out",
            agent_dir,
            "--name",
            name,
        )
        == 0
    )
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "fresh-home"))
    monkeypatch.setattr(
        fetch,
        "native_flagship_candidates",
        lambda: [agent_dir / fetch.native_flagship_executable_name()],
    )
    engine = agent_dir / fetch.native_flagship_executable_name()
    engine.write_bytes(b"native engine")
    monkeypatch.setattr(fetch, "native_flagship_stamp", lambda _binary: "0.28.2")
    engine.chmod(0o755)
    monkeypatch.setenv("PATH", str(agent_dir if on_path else tmp_path / "empty"))
    monkeypatch.setattr(
        plat, "default_lock_path", lambda agent_id="email": tmp_path / "no.lock"
    )
    monkeypatch.setattr("gaia.frozen.is_frozen", lambda: True)
    exe = "gaia.exe" if sys.platform == "win32" else "gaia"
    monkeypatch.setattr(sys, "executable", str(gaia_dir / exe))
    return agent_dir / name


@pytest.mark.parametrize("on_path", [True, False], ids=["deb-rpm-pkg", "win-setup"])
def test_a_verified_packaged_launcher_needs_the_native_engine(
    tmp_path, monkeypatch, write_lock, serve, on_path
):
    from gaia.installer.init_command import _agent_ready_for_check

    agent = _installed_package(
        tmp_path, monkeypatch, write_lock, serve, on_path=on_path
    )
    from gaia.daemon.sidecars import fetch

    launcher = fetch.installer_verified_binary("gaia")
    assert launcher.binary_path == agent
    assert launcher.version == VERSION
    assert _agent_ready_for_check("gaia") is True
    (agent.parent / fetch.native_flagship_executable_name()).unlink()
    assert _agent_ready_for_check("gaia") is False


@pytest.mark.parametrize("on_path", [True, False], ids=["deb-rpm-pkg", "win-setup"])
def test_verification_refuses_a_packaged_launcher_changed_after_install(
    tmp_path, monkeypatch, write_lock, serve, on_path
):
    from gaia.daemon.sidecars import fetch
    from gaia.daemon.sidecars.errors import IntegrityError
    from gaia.installer.init_command import _agent_ready_for_check

    agent = _installed_package(
        tmp_path, monkeypatch, write_lock, serve, on_path=on_path
    )
    with agent.open("ab") as f:
        f.write(b"\0")
    with pytest.raises(IntegrityError, match="does not match the SHA-256"):
        fetch.installer_verified_binary("gaia")
    assert _agent_ready_for_check("gaia") is True


def test_a_missing_wrapper_record_does_not_block_a_verified_engine(
    tmp_path, monkeypatch, write_lock, serve
):
    """The launcher needs an install record even when the native engine is present."""
    from gaia.installer.init_command import _agent_ready_for_check

    agent = _installed_package(tmp_path, monkeypatch, write_lock, serve, on_path=True)
    from gaia.daemon.sidecars import fetch

    (agent.parent / fetch_gaiapy.INSTALL_RECORD_NAME).unlink()
    assert fetch.installer_verified_binary("gaia") is None
    assert _agent_ready_for_check("gaia") is True


def test_a_record_naming_another_build_is_refused(
    tmp_path, monkeypatch, write_lock, serve
):
    from gaia.installer.init_command import _agent_ready_for_check

    agent = _installed_package(tmp_path, monkeypatch, write_lock, serve, on_path=True)
    from gaia.daemon.sidecars import fetch
    from gaia.daemon.sidecars.errors import IntegrityError

    fetch_gaiapy.write_install_record(agent, VERSION, DECOY_SHA)
    with pytest.raises(IntegrityError):
        fetch.installer_verified_binary("gaia")
    assert _agent_ready_for_check("gaia") is True
