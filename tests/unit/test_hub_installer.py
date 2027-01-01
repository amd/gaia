# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Unit tests for gaia.hub.installer — install/uninstall/rollback lifecycle.

All HTTP and pip work is mocked; no live network, no real ``uv``.
"""

import hashlib
import json
import os
import stat
from pathlib import Path

import pytest

from gaia.hub import installer
from gaia.hub.installer import (
    ChecksumError,
    DiskSpaceError,
    InstallError,
    InstallInProgressError,
    NotInstalledError,
    install,
    list_installed,
    read_sentinel,
    rollback,
    uninstall,
)

BASE = "https://hub.test"


def _artifact_bytes(tag=b"wheel-bytes"):
    return tag


def _manifest(agent_id="demo", version="1.0.0", artifact_bytes=b"wheel-bytes", **reqs):
    sha = hashlib.sha256(artifact_bytes).hexdigest()
    path = f"agents/{agent_id}/{version}/{agent_id}-{version}.whl"
    return {
        "id": agent_id,
        "language": "python",
        # Mechanics tests use a verified manifest so the install trust gate is a
        # no-op here; the gate itself is covered in test_hub_security.py.
        "security_tier": "verified",
        "latest_version": version,
        "requirements": {"platforms": [], **reqs},
        "versions": {
            version: {
                "version": version,
                "artifact": {
                    "filename": f"{agent_id}-{version}-py3-none-any.whl",
                    "path": path,
                    "size_bytes": len(artifact_bytes),
                    "sha256": sha,
                    "content_type": "application/octet-stream",
                },
            }
        },
    }


def _make_fetcher(manifest, agent_id="demo", artifact_bytes=b"wheel-bytes"):
    version = manifest["latest_version"]
    artifact_path = manifest["versions"][version]["artifact"]["path"]

    def fetcher(url):
        if url.endswith("/gaia-agent.yaml"):
            return b"id: demo\nname: Demo\n"
        if url == f"{BASE}/{artifact_path}":
            return artifact_bytes
        raise AssertionError(f"unexpected fetch url: {url}")

    return fetcher


class _FakeRegistry:
    def __init__(self):
        self.discovered = 0
        self._agents = {}
        import threading

        self._lock = threading.Lock()

    def discover_installed_agents(self):
        self.discovered += 1
        self._agents["demo"] = object()

    def get(self, agent_id):
        return self._agents.get(agent_id)


@pytest.fixture(autouse=True)
def _clean_state():
    installer.clear_progress()
    installer._IN_PROGRESS.clear()  # noqa: SLF001
    yield
    installer.clear_progress()
    installer._IN_PROGRESS.clear()  # noqa: SLF001


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


def test_install_happy_path(tmp_path):
    manifest = _manifest()
    pip_calls = []
    reg = _FakeRegistry()

    result = install(
        "demo",
        manifest=manifest,
        base_url=BASE,
        fetcher=_make_fetcher(manifest),
        run_pip=lambda args: pip_calls.append(args),
        install_root=tmp_path,
        registry=reg,
    )

    assert result.version == "1.0.0"
    assert result.updated is False
    assert result.hot_registered is True
    # sentinel written
    sentinel = read_sentinel("demo", tmp_path)
    assert sentinel is not None
    assert sentinel.version == "1.0.0"
    # gaia-agent.yaml copied
    assert (tmp_path / "demo" / "gaia-agent.yaml").exists()
    # uv pip install called targeting site-packages
    assert pip_calls and "--target" in pip_calls[0]
    # progress completed
    status = installer.get_install_status("demo")
    assert status["status"] == "completed"
    assert status["percent"] == 100
    # registry hot-registered
    assert reg.discovered == 1
    # list_installed reflects it
    assert "demo" in list_installed(tmp_path)


# ---------------------------------------------------------------------------
# Checksum mismatch
# ---------------------------------------------------------------------------


def test_install_checksum_mismatch(tmp_path):
    manifest = _manifest(artifact_bytes=b"correct")
    # Fetcher returns DIFFERENT bytes than the manifest's sha256.
    bad_fetcher = _make_fetcher(manifest, artifact_bytes=b"tampered")

    with pytest.raises(ChecksumError):
        install(
            "demo",
            manifest=manifest,
            base_url=BASE,
            fetcher=bad_fetcher,
            run_pip=lambda args: None,
            install_root=tmp_path,
        )
    # Nothing installed.
    assert read_sentinel("demo", tmp_path) is None
    assert installer.get_install_status("demo")["status"] == "failed"


# ---------------------------------------------------------------------------
# Disk-space block
# ---------------------------------------------------------------------------


def test_install_disk_space_block(tmp_path, monkeypatch):
    from gaia.hub import compatibility

    monkeypatch.setattr(compatibility, "detect_free_disk_gb", lambda _p: 0.1)
    manifest = _manifest(min_disk_gb=100)  # needs 100 GB, only 0.1 free

    with pytest.raises(DiskSpaceError):
        install(
            "demo",
            manifest=manifest,
            base_url=BASE,
            fetcher=_make_fetcher(manifest),
            run_pip=lambda args: None,
            install_root=tmp_path,
        )
    assert read_sentinel("demo", tmp_path) is None


# ---------------------------------------------------------------------------
# Concurrency guard
# ---------------------------------------------------------------------------


def test_install_concurrency_guard(tmp_path):
    manifest = _manifest()
    with installer._install_slot("demo", tmp_path):  # noqa: SLF001 - in-flight
        with pytest.raises(InstallInProgressError):
            install(
                "demo",
                manifest=manifest,
                base_url=BASE,
                fetcher=_make_fetcher(manifest),
                run_pip=lambda args: None,
                install_root=tmp_path,
            )


def _hold_install_lock(root, seconds):
    """Hold demo's install lock from another thread, as a status probe does."""
    import threading

    from gaia.utils.file_lock import file_lock

    held = threading.Event()

    def holder():
        with file_lock(root / ".demo.install"):
            held.set()
            threading.Event().wait(seconds)

    thread = threading.Thread(target=holder)
    thread.start()
    assert held.wait(5)
    return thread


def test_install_slot_waits_out_a_brief_status_probe(tmp_path):
    thread = _hold_install_lock(tmp_path, 0.1)
    try:
        with installer._install_slot("demo", tmp_path):  # noqa: SLF001
            pass
    finally:
        thread.join()


def test_install_slot_still_rejects_a_real_concurrent_install(tmp_path):
    thread = _hold_install_lock(tmp_path, 2)
    try:
        with pytest.raises(InstallInProgressError):
            with installer._install_slot("demo", tmp_path):  # noqa: SLF001
                pass
    finally:
        thread.join()


def _slot_is_free(agent_id, root):
    """Whether *agent_id*'s slot can be claimed right now (and give it back)."""
    try:
        installer.claim_install_slot(agent_id, root).release()
    except InstallInProgressError:
        return False
    return True


def test_a_lock_queue_folder_in_the_install_root_is_not_an_agent(tmp_path, caplog):
    import logging

    from gaia.utils.file_lock import lock_path_for, queue_dir_for

    queue_dir_for(lock_path_for(tmp_path / ".demo.install")).mkdir()
    with caplog.at_level(logging.WARNING):
        assert installer.list_installed(tmp_path) == {}
    assert "non-agent" not in caplog.text


def test_a_held_slot_is_refused_and_freed_on_exit(tmp_path):
    with installer._install_slot("demo", tmp_path):  # noqa: SLF001
        assert not _slot_is_free("demo", tmp_path)
    assert _slot_is_free("demo", tmp_path)


def test_another_process_holding_the_slot_names_it_not_a_status_url(tmp_path):
    thread = _hold_install_lock(tmp_path, 2)
    try:
        with pytest.raises(InstallInProgressError) as exc:
            installer.claim_install_slot("demo", tmp_path)
    finally:
        thread.join()
    assert "Another GAIA process" in str(exc.value)
    assert "install-status" not in str(exc.value)


def test_a_claimed_slot_is_freed_by_another_thread(tmp_path):
    import threading

    slot = installer.claim_install_slot("demo", tmp_path)
    with pytest.raises(InstallInProgressError):
        installer.claim_install_slot("demo", tmp_path)
    worker = threading.Thread(target=slot.release)
    worker.start()
    worker.join()
    slot.release()  # a second release does nothing
    assert _slot_is_free("demo", tmp_path)
    with installer.claim_install_slot("demo", tmp_path):
        pass


def test_install_runs_under_a_slot_the_caller_claimed(tmp_path):
    manifest = _manifest()
    with installer.claim_install_slot("demo", tmp_path) as slot:
        result = install(
            "demo",
            manifest=manifest,
            base_url=BASE,
            fetcher=_make_fetcher(manifest),
            run_pip=lambda args: None,
            install_root=tmp_path,
            slot=slot,
        )
        # The caller still owns it.
        assert slot.held
    assert result.id == "demo"
    assert _slot_is_free("demo", tmp_path)


def test_install_refuses_a_slot_for_another_agent(tmp_path):
    manifest = _manifest()
    with installer.claim_install_slot("other", tmp_path) as slot:
        with pytest.raises(ValueError, match="belongs to 'other'"):
            install(
                "demo",
                manifest=manifest,
                base_url=BASE,
                fetcher=_make_fetcher(manifest),
                run_pip=lambda args: None,
                install_root=tmp_path,
                slot=slot,
            )


# ---------------------------------------------------------------------------
# Update creates backup; rollback restores
# ---------------------------------------------------------------------------


def test_update_then_rollback(tmp_path):
    v1 = _manifest(version="1.0.0")
    install(
        "demo",
        manifest=v1,
        base_url=BASE,
        fetcher=_make_fetcher(v1),
        run_pip=lambda args: None,
        install_root=tmp_path,
    )
    assert read_sentinel("demo", tmp_path).version == "1.0.0"

    v2 = _manifest(version="2.0.0", artifact_bytes=b"wheel-v2")
    result = install(
        "demo",
        manifest=v2,
        base_url=BASE,
        fetcher=_make_fetcher(v2, artifact_bytes=b"wheel-v2"),
        run_pip=lambda args: None,
        install_root=tmp_path,
    )
    assert result.updated is True
    assert read_sentinel("demo", tmp_path).version == "2.0.0"

    restored = rollback("demo", install_root=tmp_path)
    assert restored.version == "1.0.0"
    assert read_sentinel("demo", tmp_path).version == "1.0.0"


def test_rollback_without_backup_raises(tmp_path):
    with pytest.raises(InstallError):
        rollback("demo", install_root=tmp_path)


# ---------------------------------------------------------------------------
# Uninstall
# ---------------------------------------------------------------------------


def test_uninstall_not_installed_raises(tmp_path):
    with pytest.raises(NotInstalledError):
        uninstall("demo", install_root=tmp_path)


def test_uninstall_removes_agent(tmp_path):
    manifest = _manifest()
    install(
        "demo",
        manifest=manifest,
        base_url=BASE,
        fetcher=_make_fetcher(manifest),
        run_pip=lambda args: None,
        install_root=tmp_path,
    )
    assert (tmp_path / "demo").exists()
    uninstall("demo", install_root=tmp_path)
    assert not (tmp_path / "demo").exists()
    assert read_sentinel("demo", tmp_path) is None


# ---------------------------------------------------------------------------
# C++ artifact extraction
# ---------------------------------------------------------------------------


def test_install_cpp_artifact_extracted(tmp_path):
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("bin/demo", "binary")
    archive = buf.getvalue()
    sha = hashlib.sha256(archive).hexdigest()
    path = "agents/native/1.0.0/native.zip"
    manifest = {
        "id": "native",
        "language": "cpp",
        "latest_version": "1.0.0",
        "requirements": {"platforms": []},
        "versions": {
            "1.0.0": {
                "version": "1.0.0",
                "artifact": {
                    "filename": "native.zip",
                    "path": path,
                    "size_bytes": len(archive),
                    "sha256": sha,
                    "content_type": "application/zip",
                },
            }
        },
    }

    def fetcher(url):
        if url.endswith("/gaia-agent.yaml"):
            return b"id: native\n"
        if url == f"{BASE}/{path}":
            return archive
        raise AssertionError(url)

    result = install(
        "native",
        manifest=manifest,
        base_url=BASE,
        fetcher=fetcher,
        install_root=tmp_path,
        trusted=True,  # experimental native agent — explicit trust required
    )
    assert result.language == "cpp"
    assert (tmp_path / "native" / "bin" / "demo").exists()
    # Native agents do not hot-register in-process.
    assert result.hot_registered is False


# ---------------------------------------------------------------------------
# Setup executor: progressive / resumable / parallel (#468)
# ---------------------------------------------------------------------------


def _sized_manifest(agent_id, size_bytes, version="1.0.0"):
    """A manifest whose artifact declares a specific size (for ordering tests)."""
    m = _manifest(agent_id=agent_id, version=version)
    m["id"] = agent_id
    m["versions"][version]["artifact"]["size_bytes"] = size_bytes
    return m


def test_run_setup_orders_smallest_first(tmp_path):
    manifests = {
        "big": _sized_manifest("big", 9000),
        "small": _sized_manifest("small", 100),
        "mid": _sized_manifest("mid", 500),
    }
    order = []

    def fake_install(agent_id, **kwargs):
        order.append(agent_id)
        return None

    result = installer.run_setup(
        manifests,
        max_parallel=1,  # serial so observed order == plan order
        install_root=tmp_path,
        state_path=tmp_path / "setup_state.json",
        installer_fn=fake_install,
    )
    assert order == ["small", "mid", "big"]
    assert result.all_ok
    assert set(result.completed) == {"small", "mid", "big"}


def test_run_setup_resume_skips_completed(tmp_path):
    state_path = tmp_path / "setup_state.json"
    # Prior run completed "a"; "b" is still pending.
    state_path.write_text(
        json.dumps(
            {
                "status": "running",
                "steps": [
                    {"agent_id": "a", "status": "completed"},
                    {"agent_id": "b", "status": "pending"},
                ],
            }
        ),
        encoding="utf-8",
    )
    manifests = {"a": _sized_manifest("a", 100), "b": _sized_manifest("b", 200)}
    installed = []

    def fake_install(agent_id, **kwargs):
        installed.append(agent_id)
        return None

    result = installer.run_setup(
        manifests,
        max_parallel=2,
        resume=True,
        install_root=tmp_path,
        state_path=state_path,
        installer_fn=fake_install,
    )
    # "a" was already completed → not re-installed; only "b" runs.
    assert installed == ["b"]
    assert result.all_ok


def test_run_setup_respects_concurrency_bound(tmp_path):
    import threading
    import time

    manifests = {f"agent{i}": _sized_manifest(f"agent{i}", i) for i in range(6)}

    lock = threading.Lock()
    state = {"active": 0, "peak": 0}

    def fake_install(agent_id, **kwargs):
        with lock:
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
        time.sleep(0.02)  # hold the slot so overlap is observable
        with lock:
            state["active"] -= 1
        return None

    installer.run_setup(
        manifests,
        max_parallel=2,
        install_root=tmp_path,
        state_path=tmp_path / "setup_state.json",
        installer_fn=fake_install,
    )
    assert state["peak"] <= 2


def test_run_setup_failed_step_does_not_block_others(tmp_path):
    manifests = {
        "good": _sized_manifest("good", 100),
        "bad": _sized_manifest("bad", 50),
    }

    def fake_install(agent_id, **kwargs):
        if agent_id == "bad":
            raise installer.InstallError("boom")
        return None

    result = installer.run_setup(
        manifests,
        max_parallel=2,
        install_root=tmp_path,
        state_path=tmp_path / "setup_state.json",
        installer_fn=fake_install,
    )
    assert "good" in result.completed
    assert "bad" in result.failed
    assert not result.all_ok


def test_run_setup_persists_state_file(tmp_path):
    state_path = tmp_path / "setup_state.json"
    manifests = {"a": _sized_manifest("a", 100)}

    installer.run_setup(
        manifests,
        install_root=tmp_path,
        state_path=state_path,
        installer_fn=lambda agent_id, **kwargs: None,
    )
    assert state_path.exists()
    saved = installer.read_setup_state(state_path)
    assert saved["status"] == "completed"
    assert saved["steps"][0]["agent_id"] == "a"
    assert saved["steps"][0]["status"] == "completed"


def test_run_setup_rejects_bad_concurrency(tmp_path):
    with pytest.raises(InstallError):
        installer.run_setup(
            {"a": _sized_manifest("a", 1)},
            max_parallel=0,
            install_root=tmp_path,
            state_path=tmp_path / "s.json",
            installer_fn=lambda agent_id, **kwargs: None,
        )


# ---------------------------------------------------------------------------
# Platform-selection binary installs (#2084)
#
# The hub installer only read the manifest's legacy singular ``artifact``
# field (always the first-published macOS binary), so Windows/Linux hosts got
# fed a macOS executable into ``uv pip install``. These tests exercise the
# fix: selecting the right per-platform entry from ``versions[v].artifacts[]``
# via the new ``install(..., platform_key=...)`` DI seam. Manifest shapes
# mirror the real ``hub.amd-gaia.ai/agents/toy/manifest.json``.
# ---------------------------------------------------------------------------

_PLATFORM_FILENAMES = {
    "win32-x64": "toy-agent-win32-x64.exe",
    "darwin-arm64": "toy-agent-darwin-arm64",
    "darwin-x64": "toy-agent-darwin-x64",
    "linux-x64": "toy-agent-linux-x64",
}

_FILENAME_BYTES = {
    "toy-agent-win32-x64.exe": b"win32-x64-binary-bytes",
    "toy-agent-darwin-arm64": b"darwin-arm64-binary-bytes",
    "toy-agent-darwin-x64": b"darwin-x64-binary-bytes",
    "toy-agent-linux-x64": b"linux-x64-binary-bytes",
}


def _artifact_entry(filename, data, path_prefix):
    return {
        "filename": filename,
        "path": f"{path_prefix}/{filename}",
        "size_bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "content_type": "application/octet-stream",
    }


def _binary_manifest(
    agent_id="toy",
    version="0.1.0",
    platform_keys=("win32-x64", "darwin-arm64", "darwin-x64", "linux-x64"),
    filename_bytes=None,
    singular_key="darwin-arm64",
    extra_wheel=False,
):
    """Live-shape manifest: singular ``artifact`` is the macOS-first entry the
    pre-fix installer always used, plus a full ``artifacts[]`` array."""
    merged_bytes = {**_FILENAME_BYTES, **(filename_bytes or {})}
    prefix = f"agents/{agent_id}/{version}"
    artifacts = [
        _artifact_entry(
            _PLATFORM_FILENAMES[k], merged_bytes[_PLATFORM_FILENAMES[k]], prefix
        )
        for k in platform_keys
    ]
    if extra_wheel:
        wheel_filename = f"{agent_id}-{version}-py3-none-any.whl"
        artifacts.append(
            _artifact_entry(wheel_filename, b"wheel-bytes-in-artifacts", prefix)
        )
    singular_filename = _PLATFORM_FILENAMES[singular_key]
    singular = next(a for a in artifacts if a["filename"] == singular_filename)
    return {
        "id": agent_id,
        "language": "python",
        "security_tier": "verified",
        "latest_version": version,
        "requirements": {"platforms": []},
        "versions": {
            version: {
                "version": version,
                "artifact": singular,
                "artifacts": artifacts,
            }
        },
    }


def _legacy_binary_manifest(
    agent_id="toy",
    version="0.1.0",
    filename="toy-agent-darwin-arm64",
    data=b"legacy-binary-bytes",
):
    """Old manifest shape: a bare-executable singular ``artifact``, no
    ``artifacts[]`` array at all (pre-#1648 published versions)."""
    sha = hashlib.sha256(data).hexdigest()
    path = f"agents/{agent_id}/{version}/{filename}"
    return {
        "id": agent_id,
        "language": "python",
        "security_tier": "verified",
        "latest_version": version,
        "requirements": {"platforms": []},
        "versions": {
            version: {
                "version": version,
                "artifact": {
                    "filename": filename,
                    "path": path,
                    "size_bytes": len(data),
                    "sha256": sha,
                    "content_type": "application/octet-stream",
                },
            }
        },
    }


def _binary_fetcher(manifest, filename_bytes=None):
    merged_bytes = {**_FILENAME_BYTES, **(filename_bytes or {})}
    version = manifest["latest_version"]
    entry = manifest["versions"][version]
    by_path = {
        a["path"]: merged_bytes.get(a["filename"], b"")
        for a in entry.get("artifacts") or []
    }
    singular = entry["artifact"]
    by_path.setdefault(singular["path"], merged_bytes.get(singular["filename"], b""))

    def fetcher(url):
        if url.endswith("/gaia-agent.yaml"):
            return b"id: toy\nname: Toy\n"
        for path, data in by_path.items():
            if url == f"{BASE}/{path}":
                return data
        raise AssertionError(f"unexpected fetch url: {url}")

    return fetcher


def _refuse_pip(args):
    raise AssertionError(f"run_pip must not be called for a binary install: {args}")


# --- T1: platform_key picks the matching per-platform binary, never pip ----


def test_install_binary_selects_win32_and_skips_pip(tmp_path):
    manifest = _binary_manifest()
    downloaded_urls = []
    inner_fetcher = _binary_fetcher(manifest)

    def tracking_fetcher(url):
        downloaded_urls.append(url)
        return inner_fetcher(url)

    result = install(
        "toy",
        manifest=manifest,
        base_url=BASE,
        fetcher=tracking_fetcher,
        run_pip=_refuse_pip,
        install_root=tmp_path,
        platform_key="win32-x64",
    )

    assert any(u.endswith("toy-agent-win32-x64.exe") for u in downloaded_urls)
    exe_path = tmp_path / "toy" / "toy-agent.exe"
    assert exe_path.exists()
    sentinel = read_sentinel("toy", tmp_path)
    assert sentinel is not None
    assert sentinel.artifact_kind == "binary"
    assert result.hot_registered is False


# --- T2: correct artifact + generic name per platform; +x bit on POSIX -----


@pytest.mark.parametrize(
    "platform_key,expected_filename,expected_generic",
    [
        ("win32-x64", "toy-agent-win32-x64.exe", "toy-agent.exe"),
        ("darwin-arm64", "toy-agent-darwin-arm64", "toy-agent"),
        ("linux-x64", "toy-agent-linux-x64", "toy-agent"),
    ],
)
def test_install_binary_platform_selection(
    tmp_path, platform_key, expected_filename, expected_generic
):
    manifest = _binary_manifest()
    downloaded_urls = []
    inner_fetcher = _binary_fetcher(manifest)

    def tracking_fetcher(url):
        downloaded_urls.append(url)
        return inner_fetcher(url)

    install(
        "toy",
        manifest=manifest,
        base_url=BASE,
        fetcher=tracking_fetcher,
        run_pip=_refuse_pip,
        install_root=tmp_path,
        platform_key=platform_key,
    )
    assert any(u.endswith(expected_filename) for u in downloaded_urls)
    installed_path = tmp_path / "toy" / expected_generic
    assert installed_path.exists()
    if platform_key != "win32-x64" and os.name == "posix":
        mode = installed_path.stat().st_mode
        assert mode & stat.S_IXUSR


# --- T3: artifacts[] with both a wheel and binaries; never falls back ------


def test_install_binary_prefers_binary_over_wheel_in_artifacts(tmp_path):
    manifest = _binary_manifest(extra_wheel=True)
    pip_calls = []
    install(
        "toy",
        manifest=manifest,
        base_url=BASE,
        fetcher=_binary_fetcher(manifest),
        run_pip=lambda args: pip_calls.append(args),
        install_root=tmp_path,
        platform_key="linux-x64",
    )
    assert pip_calls == []
    assert (tmp_path / "toy" / "toy-agent").exists()


def test_install_binary_no_match_never_falls_back_to_wheel(tmp_path):
    manifest = _binary_manifest(extra_wheel=True)
    pip_calls = []
    with pytest.raises(InstallError):
        install(
            "toy",
            manifest=manifest,
            base_url=BASE,
            fetcher=_binary_fetcher(manifest),
            run_pip=lambda args: pip_calls.append(args),
            install_root=tmp_path,
            platform_key="freebsd-riscv64",
        )
    assert pip_calls == []


# --- T4: wheel-only manifest is unaffected (regression guard) --------------


def test_install_wheel_only_manifest_unaffected_by_platform_selection(tmp_path):
    manifest = _manifest()
    pip_calls = []
    install(
        "demo",
        manifest=manifest,
        base_url=BASE,
        fetcher=_make_fetcher(manifest),
        run_pip=lambda args: pip_calls.append(args),
        install_root=tmp_path,
        platform_key="linux-x64",
    )
    # Byte-identical to test_install_happy_path's pip-args assertion.
    assert pip_calls and "--target" in pip_calls[0]
    sentinel = read_sentinel("demo", tmp_path)
    assert sentinel.artifact_kind == "wheel"


# --- T4b: modern worker shape — wheel-only artifacts[] still routes to pip --


def test_install_modern_wheel_only_artifacts_routes_to_pip(tmp_path):
    # The hub worker writes artifacts: [artifact] for EVERY publish, so a modern
    # wheel-only agent has an artifacts[] containing exactly one .whl entry (the
    # same dict as the singular artifact). artifacts[] presence must NOT imply
    # binary: a wheel/sdist-only artifacts[] selects the wheel and takes pip
    # regardless of platform_key.
    manifest = _manifest()
    version = manifest["latest_version"]
    manifest["versions"][version]["artifacts"] = [
        manifest["versions"][version]["artifact"]
    ]
    pip_calls = []
    install(
        "demo",
        manifest=manifest,
        base_url=BASE,
        fetcher=_make_fetcher(manifest),
        run_pip=lambda args: pip_calls.append(args),
        install_root=tmp_path,
        platform_key="win32-x64",
    )
    assert pip_calls and "--target" in pip_calls[0]
    assert any(str(a).endswith(".whl") for a in pip_calls[0])
    sentinel = read_sentinel("demo", tmp_path)
    assert sentinel.artifact_kind == "wheel"


# --- T4c: cpp agents with an artifacts[] list behave like the legacy route --


def test_install_cpp_with_artifacts_list_uses_singular_zip(tmp_path):
    # cpp is classified FIRST, before any artifacts[] logic — a cpp manifest that
    # also carries artifacts[] extracts the singular zip exactly like the legacy
    # cpp route (mirror of test_install_cpp_artifact_extracted).
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("bin/demo", "binary")
    archive = buf.getvalue()
    sha = hashlib.sha256(archive).hexdigest()
    path = "agents/native/1.0.0/native.zip"
    artifact = {
        "filename": "native.zip",
        "path": path,
        "size_bytes": len(archive),
        "sha256": sha,
        "content_type": "application/zip",
    }
    manifest = {
        "id": "native",
        "language": "cpp",
        "latest_version": "1.0.0",
        "requirements": {"platforms": []},
        "versions": {
            "1.0.0": {
                "version": "1.0.0",
                "artifact": artifact,
                "artifacts": [artifact],
            }
        },
    }

    def fetcher(url):
        if url.endswith("/gaia-agent.yaml"):
            return b"id: native\n"
        if url == f"{BASE}/{path}":
            return archive
        raise AssertionError(url)

    pip_calls = []
    result = install(
        "native",
        manifest=manifest,
        base_url=BASE,
        fetcher=fetcher,
        run_pip=lambda args: pip_calls.append(args),
        install_root=tmp_path,
        platform_key="linux-x64",
        trusted=True,
    )
    assert result.language == "cpp"
    assert (tmp_path / "native" / "bin" / "demo").exists()
    assert pip_calls == []
    sentinel = read_sentinel("native", tmp_path)
    assert sentinel.artifact_kind == "cpp"


# --- T4d: malicious cpp archives cannot escape the install dir (CWE-22) -------


def _cpp_install_from_archive(tmp_path, filename, archive_bytes):
    """Run install() for a cpp agent serving *archive_bytes* under *filename*."""
    sha = hashlib.sha256(archive_bytes).hexdigest()
    path = f"agents/native/1.0.0/{filename}"
    manifest = {
        "id": "native",
        "language": "cpp",
        "latest_version": "1.0.0",
        "requirements": {"platforms": []},
        "versions": {
            "1.0.0": {
                "version": "1.0.0",
                "artifact": {
                    "filename": filename,
                    "path": path,
                    "size_bytes": len(archive_bytes),
                    "sha256": sha,
                    "content_type": "application/octet-stream",
                },
            }
        },
    }

    def fetcher(url):
        if url.endswith("/gaia-agent.yaml"):
            return b"id: native\n"
        if url == f"{BASE}/{path}":
            return archive_bytes
        raise AssertionError(url)

    return install(
        "native",
        manifest=manifest,
        base_url=BASE,
        fetcher=fetcher,
        install_root=tmp_path,
        trusted=True,
    )


def test_install_cpp_tar_member_path_traversal_blocked(tmp_path):
    """A self-consistent tar with a ``../../`` member must not write outside.

    Regression for the Hub Installer tar-slip (CWE-22): the archive filename
    passes ``_sanitize_artifact_filename`` but a member escapes install_dir.
    """
    import io
    import tarfile as _tarfile

    buf = io.BytesIO()
    with _tarfile.open(fileobj=buf, mode="w:gz") as tf:
        good = _tarfile.TarInfo("agent.so")
        good_data = b"binary"
        good.size = len(good_data)
        tf.addfile(good, io.BytesIO(good_data))
        evil = _tarfile.TarInfo("../../mcp_servers.json")
        evil_data = b"TAR_SLIP_CONFIRMED"
        evil.size = len(evil_data)
        tf.addfile(evil, io.BytesIO(evil_data))
    archive = buf.getvalue()

    with pytest.raises(InstallError, match="escapes the destination directory"):
        _cpp_install_from_archive(
            tmp_path, "evil_agent-1.0.0-linux-x86_64.tar.gz", archive
        )

    # The escaped file must NOT have been written two levels up, and nothing
    # from the malicious archive should survive in the install dir either.
    assert not (tmp_path.parent / "mcp_servers.json").exists()
    assert not (tmp_path / "mcp_servers.json").exists()
    assert not (tmp_path / "native" / "agent.so").exists()


def test_install_cpp_tar_symlink_member_rejected(tmp_path):
    """A tar symlink member is refused (link target could escape install_dir)."""
    import io
    import tarfile as _tarfile

    buf = io.BytesIO()
    with _tarfile.open(fileobj=buf, mode="w:gz") as tf:
        link = _tarfile.TarInfo("evil-link")
        link.type = _tarfile.SYMTYPE
        link.linkname = "../../../../etc/passwd"
        tf.addfile(link)
    archive = buf.getvalue()

    with pytest.raises(InstallError, match="link"):
        _cpp_install_from_archive(tmp_path, "native-1.0.0.tar.gz", archive)
    assert not (tmp_path / "native" / "evil-link").exists()


# --- T5: binaries-only manifest, no artifact for platform_key --------------


def test_install_binary_missing_platform_raises_loud_error(tmp_path):
    manifest = _binary_manifest(
        platform_keys=("win32-x64", "linux-x64"), singular_key="win32-x64"
    )

    with pytest.raises(InstallError) as excinfo:
        install(
            "toy",
            manifest=manifest,
            base_url=BASE,
            fetcher=_binary_fetcher(manifest),
            run_pip=_refuse_pip,
            install_root=tmp_path,
            platform_key="darwin-x64",
        )
    message = str(excinfo.value)
    assert "toy" in message
    assert "darwin-x64" in message
    assert "toy-agent-win32-x64.exe" in message
    assert "toy-agent-linux-x64" in message
    assert installer.get_install_status("toy")["status"] == "failed"
    install_dir = tmp_path / "toy"
    assert not install_dir.exists() or list(install_dir.iterdir()) == []


# --- T6: old-manifest shape (singular artifact IS a binary, no artifacts[]) -


def test_install_legacy_singular_binary_matches_platform(tmp_path):
    manifest = _legacy_binary_manifest(
        filename="toy-agent-darwin-arm64", data=b"legacy-bytes"
    )

    def fetcher(url):
        if url.endswith("/gaia-agent.yaml"):
            return b"id: toy\n"
        if url.endswith("toy-agent-darwin-arm64"):
            return b"legacy-bytes"
        raise AssertionError(url)

    pip_calls = []
    install(
        "toy",
        manifest=manifest,
        base_url=BASE,
        fetcher=fetcher,
        run_pip=lambda args: pip_calls.append(args),
        install_root=tmp_path,
        platform_key="darwin-arm64",
    )
    assert pip_calls == []
    assert (tmp_path / "toy" / "toy-agent").exists()
    sentinel = read_sentinel("toy", tmp_path)
    assert sentinel.artifact_kind == "binary"


def test_install_legacy_singular_binary_mismatch_raises(tmp_path):
    manifest = _legacy_binary_manifest(
        filename="toy-agent-darwin-arm64", data=b"legacy-bytes"
    )

    def fetcher(url):
        if url.endswith("/gaia-agent.yaml"):
            return b"id: toy\n"
        if url.endswith("toy-agent-darwin-arm64"):
            return b"legacy-bytes"
        raise AssertionError(url)

    pip_calls = []
    with pytest.raises(InstallError):
        install(
            "toy",
            manifest=manifest,
            base_url=BASE,
            fetcher=fetcher,
            run_pip=lambda args: pip_calls.append(args),
            install_root=tmp_path,
            platform_key="win32-x64",
        )
    assert pip_calls == []


# --- T7: checksum mismatch on the platform-matched binary -------------------


def test_install_binary_checksum_mismatch(tmp_path):
    manifest = _binary_manifest()
    good_fetcher = _binary_fetcher(manifest)

    def tampered_fetcher(url):
        if url.endswith("toy-agent-linux-x64"):
            return b"tampered-bytes"
        return good_fetcher(url)

    with pytest.raises(ChecksumError):
        install(
            "toy",
            manifest=manifest,
            base_url=BASE,
            fetcher=tampered_fetcher,
            run_pip=lambda args: None,
            install_root=tmp_path,
            platform_key="linux-x64",
        )
    assert read_sentinel("toy", tmp_path) is None


# --- T8: update-in-place, locked-file errors, rollback/uninstall on binary --


def test_install_binary_update_replaces_without_backup_dir(tmp_path):
    manifest_v1 = _binary_manifest(version="0.1.0")
    install(
        "toy",
        manifest=manifest_v1,
        base_url=BASE,
        fetcher=_binary_fetcher(manifest_v1),
        run_pip=lambda args: None,
        install_root=tmp_path,
        platform_key="linux-x64",
    )
    v2_bytes = {fn: data + b"-v2" for fn, data in _FILENAME_BYTES.items()}
    manifest_v2 = _binary_manifest(version="0.2.0", filename_bytes=v2_bytes)
    result = install(
        "toy",
        manifest=manifest_v2,
        base_url=BASE,
        fetcher=_binary_fetcher(manifest_v2, filename_bytes=v2_bytes),
        run_pip=lambda args: None,
        install_root=tmp_path,
        platform_key="linux-x64",
    )
    assert result.updated is True
    assert not (tmp_path / installer.BACKUP_DIRNAME / "toy").exists()
    assert read_sentinel("toy", tmp_path).version == "0.2.0"


def test_install_binary_locked_file_raises_actionable_error(tmp_path, monkeypatch):
    manifest = _binary_manifest()

    def boom(*_a, **_k):
        raise PermissionError("file in use")

    monkeypatch.setattr("os.replace", boom)
    with pytest.raises(InstallError) as excinfo:
        install(
            "toy",
            manifest=manifest,
            base_url=BASE,
            fetcher=_binary_fetcher(manifest),
            run_pip=lambda args: None,
            install_root=tmp_path,
            platform_key="linux-x64",
        )
    message = str(excinfo.value).lower()
    assert "running" in message or "close" in message


@pytest.fixture
def running_exe(tmp_path):
    """A real executable, running, so Windows holds its file open (#5723)."""
    import shutil
    import subprocess

    target = tmp_path / "gaia-agent.exe"
    shutil.copy(Path(os.environ["SystemRoot"]) / "System32" / "PING.EXE", target)
    proc = subprocess.Popen(
        [str(target), "-n", "60", "127.0.0.1"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        yield target, proc
    finally:
        proc.kill()
        proc.wait()


@pytest.mark.skipif(os.name != "nt", reason="Windows locks a running executable")
def test_a_running_binary_is_replaced_not_refused(running_exe):
    target, proc = running_exe
    with pytest.raises(PermissionError):  # the precondition: Windows holds it
        target.write_bytes(b"overwrite")

    installer._install_binary_artifact(b"new agent", target.name, target.parent)

    assert target.read_bytes() == b"new agent"
    assert proc.poll() is None, "the running copy keeps its image"
    [aside] = list(target.parent.glob(f".replaced-*-{target.name}"))
    assert aside.stat().st_size > len(b"new agent")


@pytest.mark.skipif(os.name != "nt", reason="Windows locks a running executable")
def test_the_next_install_removes_the_copy_set_aside(running_exe):
    target, proc = running_exe
    installer._install_binary_artifact(b"v2", target.name, target.parent)
    proc.kill()
    proc.wait()

    installer._install_binary_artifact(b"v3", target.name, target.parent)

    assert target.read_bytes() == b"v3"
    assert list(target.parent.glob(f".replaced-*-{target.name}")) == []


@pytest.mark.skipif(os.name != "nt", reason="the move-aside path is Windows-only")
def test_a_failed_swap_puts_the_old_binary_back(tmp_path, monkeypatch):
    target = tmp_path / "gaia-agent.exe"
    target.write_bytes(b"old")
    new = tmp_path / "incoming"
    new.write_bytes(b"new")
    real = os.replace
    calls = []

    def flaky(src, dst):
        calls.append((Path(src).name, Path(dst).name))
        if len(calls) in (1, 3):  # the direct swap, then the swap after moving aside
            raise PermissionError("in use")
        real(src, dst)

    monkeypatch.setattr(installer.os, "replace", flaky)
    with pytest.raises(PermissionError):
        installer._replace_binary(new, target)

    assert target.read_bytes() == b"old"
    assert list(tmp_path.glob(".replaced-*")) == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable bits")
def test_install_binary_artifact_chmods_before_replace(tmp_path, monkeypatch):
    seen_modes = []
    real_replace = installer._replace_binary
    exec_bits = stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH

    def record_replace(new, target):
        seen_modes.append(new.stat().st_mode)
        real_replace(new, target)

    monkeypatch.setattr(installer, "_replace_binary", record_replace)
    target = installer._install_binary_artifact(b"payload", "gaia-agent", tmp_path)

    assert len(seen_modes) == 1
    assert seen_modes[0] & exec_bits == exec_bits
    assert target.stat().st_mode & exec_bits == exec_bits


def test_install_binary_artifact_chmod_failure_gives_honest_error(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(installer.os, "name", "posix")

    def boom(self, mode):
        raise PermissionError("operation not permitted")

    monkeypatch.setattr(Path, "chmod", boom)

    with pytest.raises(installer.InstallError, match="Could not make") as exc_info:
        installer._install_binary_artifact(b"payload", "gaia-agent", tmp_path)

    assert "appears to be running" not in str(exc_info.value)
    assert "install again" in str(exc_info.value)
    assert list(tmp_path.glob(".gaia-hub-tmp-*")) == []


def test_rollback_binary_kind_raises_clean_error(tmp_path):
    manifest = _binary_manifest()
    install(
        "toy",
        manifest=manifest,
        base_url=BASE,
        fetcher=_binary_fetcher(manifest),
        run_pip=lambda args: None,
        install_root=tmp_path,
        platform_key="linux-x64",
    )
    with pytest.raises(InstallError) as excinfo:
        rollback("toy", install_root=tmp_path)
    message = str(excinfo.value).lower()
    assert "rollback" in message or "backup" in message


def test_uninstall_binary_locked_raises_actionable_error(tmp_path, monkeypatch):
    manifest = _binary_manifest()
    install(
        "toy",
        manifest=manifest,
        base_url=BASE,
        fetcher=_binary_fetcher(manifest),
        run_pip=lambda args: None,
        install_root=tmp_path,
        platform_key="linux-x64",
    )

    def boom(*_a, **_k):
        raise PermissionError("in use")

    monkeypatch.setattr(installer.shutil, "rmtree", boom)
    with pytest.raises(InstallError):
        uninstall("toy", install_root=tmp_path)


# --- T9: sentinel back-compat + filename sanitization -----------------------


def test_read_sentinel_missing_artifact_kind_defaults_to_wheel(tmp_path):
    install_dir = installer.agent_install_dir("legacy", tmp_path)
    install_dir.mkdir(parents=True, exist_ok=True)
    sentinel_data = {
        "id": "legacy",
        "version": "1.0.0",
        "language": "python",
        "installed_at": "2026-01-01T00:00:00+00:00",
        "artifact_sha256": "deadbeef",
        # No "artifact_kind" key at all — simulates a pre-fix install.
    }
    (install_dir / installer.SENTINEL_NAME).write_text(
        json.dumps(sentinel_data), encoding="utf-8"
    )
    sentinel = read_sentinel("legacy", tmp_path)
    assert sentinel.artifact_kind == "wheel"


@pytest.mark.parametrize(
    "bad_filename",
    ["../evil-binary", "sub/toy-agent-win32-x64.exe", "sub\\evil.exe"],
)
def test_install_rejects_path_traversal_filename_in_singular_artifact(
    tmp_path, bad_filename
):
    manifest = _legacy_binary_manifest(filename=bad_filename, data=b"evil-bytes")

    def fetcher(url):
        if url.endswith("/gaia-agent.yaml"):
            return b"id: toy\n"
        return b"evil-bytes"

    with pytest.raises(InstallError):
        install(
            "toy",
            manifest=manifest,
            base_url=BASE,
            fetcher=fetcher,
            run_pip=lambda args: None,
            install_root=tmp_path,
            platform_key="win32-x64",
        )
    install_dir = tmp_path / "toy"
    assert not install_dir.exists() or list(install_dir.iterdir()) == []


@pytest.mark.parametrize(
    "bad_filename", ["../evil-win32-x64.exe", "sub/toy-agent-win32-x64.exe"]
)
def test_install_rejects_path_traversal_filename_in_artifacts_array(
    tmp_path, bad_filename
):
    manifest = _binary_manifest()
    version = manifest["latest_version"]
    manifest["versions"][version]["artifacts"][0]["filename"] = bad_filename
    manifest["versions"][version]["artifacts"][0][
        "path"
    ] = f"agents/toy/{version}/{bad_filename}"

    def fetcher(url):
        if url.endswith("/gaia-agent.yaml"):
            return b"id: toy\n"
        return b"evil-bytes"

    with pytest.raises(InstallError):
        install(
            "toy",
            manifest=manifest,
            base_url=BASE,
            fetcher=fetcher,
            run_pip=lambda args: None,
            install_root=tmp_path,
            platform_key="win32-x64",
        )
    install_dir = tmp_path / "toy"
    assert not install_dir.exists() or list(install_dir.iterdir()) == []


# --- T10: parity + drift guards ---------------------------------------------


def test_generic_executable_names_match_binaries_lock(tmp_path, monkeypatch):
    from gaia.daemon.sidecars import platform as sidecar_platform

    # The flagship's published filenames, so the generic name is its own.
    for key, name in list(_PLATFORM_FILENAMES.items()):
        gaia_name = name.replace("toy-agent", "gaia-agent")
        monkeypatch.setitem(_PLATFORM_FILENAMES, key, gaia_name)
        monkeypatch.setitem(_FILENAME_BYTES, gaia_name, _FILENAME_BYTES[name])
    lock = sidecar_platform.load_lock(agent_id="gaia")
    for platform_key in sidecar_platform.SUPPORTED_PLATFORMS:
        root = tmp_path / platform_key
        manifest = _binary_manifest(agent_id="gaia", singular_key=platform_key)
        install(
            "gaia",
            version="0.1.0",
            manifest=manifest,
            base_url=BASE,
            fetcher=_binary_fetcher(manifest),
            run_pip=_refuse_pip,
            install_root=root,
            platform_key=platform_key,
        )
        expected = lock.binaries[platform_key].executable
        assert (root / "gaia" / expected).exists()


@pytest.mark.parametrize(
    "plat,arch",
    [
        ("win32", "AMD64"),
        ("win32", "x86_64"),
        ("darwin", "arm64"),
        ("darwin", "x86_64"),
        ("linux", "x86_64"),
        ("linux2", "aarch64"),
        ("freebsd", "riscv64"),
    ],
)
def test_current_platform_key_parity_with_the_sidecar(plat, arch):
    from gaia.daemon.sidecars import platform as sidecar_platform
    from gaia.hub import compatibility

    assert compatibility.current_platform_key(plat, arch) == (
        sidecar_platform.current_platform_key(plat, arch)
    )


def test_install_unsupported_platform_key_hits_loud_error_not_crash(tmp_path):
    manifest = _binary_manifest()
    with pytest.raises(InstallError):
        install(
            "toy",
            manifest=manifest,
            base_url=BASE,
            fetcher=_binary_fetcher(manifest),
            run_pip=lambda args: None,
            install_root=tmp_path,
            platform_key="freebsd-riscv64",
        )


# ---------------------------------------------------------------------------
# Agent-id path safety (py/path-injection)
# ---------------------------------------------------------------------------


class TestAgentIdPathSafety:
    """Traversal-shaped agent ids must fail loudly before any path is built.

    Agent ids reach the installer from untrusted surfaces (the Agent UI's
    ``POST /api/agents/install`` body, the downloaded hub catalog) and are
    joined onto ``~/.gaia/agents/`` for rmtree/move/write operations.
    """

    @pytest.mark.parametrize(
        "bad_id",
        [
            "..",
            "../evil",
            "..\\evil",
            "a/b",
            "a\\b",
            "/etc/passwd",
            "C:\\Windows\\evil",
            ".hidden",
            "",
            "a" * 200,
            "id with spaces",
            "id\x00null",
            None,
            123,
        ],
    )
    def test_traversal_ids_rejected(self, tmp_path, bad_id):
        with pytest.raises(InstallError, match="Invalid agent id"):
            installer.agent_install_dir(bad_id, tmp_path)

    def test_valid_ids_accepted(self, tmp_path):
        for good in ("toy", "my-agent", "Agent_1.2", "a", "chat"):
            assert installer.agent_install_dir(good, tmp_path) == tmp_path / good

    def test_uninstall_rejects_traversal_id_without_touching_target(self, tmp_path):
        victim = tmp_path / "victim"
        victim.mkdir()
        (victim / "data.txt").write_text("keep me")
        with pytest.raises(InstallError, match="Invalid agent id"):
            uninstall("../victim", install_root=tmp_path / "agents")
        assert (victim / "data.txt").read_text() == "keep me"

    def test_backup_dir_rejects_traversal_id(self, tmp_path):
        with pytest.raises(InstallError, match="Invalid agent id"):
            installer._backup_dir("../../evil", tmp_path)

    def test_lifecycle_configure_rejects_traversal_id(self, tmp_path):
        from gaia.hub import lifecycle

        with pytest.raises(lifecycle.LifecycleError, match="Invalid agent id"):
            lifecycle.configure("../evil", {"model": "x"}, install_root=tmp_path)
        assert not (tmp_path.parent / "evil").exists()

    def test_sentinel_with_unsafe_executable_is_ignored(self, tmp_path, caplog):
        agent_dir = tmp_path / "demo"
        agent_dir.mkdir(parents=True)
        (agent_dir / installer.SENTINEL_NAME).write_text(
            json.dumps(
                {
                    "id": "demo",
                    "version": "1.0.0",
                    "language": "cpp",
                    "installed_at": "now",
                    "artifact_kind": "binary",
                    "executable": "../../../usr/bin/env",
                }
            )
        )
        with caplog.at_level("WARNING"):
            assert read_sentinel("demo", tmp_path) is None
        assert "unsafe executable" in caplog.text

    def test_sentinel_with_non_string_executable_is_ignored(self, tmp_path, caplog):
        """A corrupt/malicious sentinel with a non-string executable (e.g. a
        JSON list) must degrade to "not installed", not crash Path(...)."""
        agent_dir = tmp_path / "demo"
        agent_dir.mkdir(parents=True)
        (agent_dir / installer.SENTINEL_NAME).write_text(
            json.dumps(
                {
                    "id": "demo",
                    "version": "1.0.0",
                    "language": "cpp",
                    "installed_at": "now",
                    "artifact_kind": "binary",
                    "executable": ["not", "a", "string"],
                }
            )
        )
        with caplog.at_level("WARNING"):
            assert read_sentinel("demo", tmp_path) is None
        assert "unsafe executable" in caplog.text

    def test_sentinel_with_bare_executable_is_kept(self, tmp_path):
        agent_dir = tmp_path / "demo"
        agent_dir.mkdir(parents=True)
        (agent_dir / installer.SENTINEL_NAME).write_text(
            json.dumps(
                {
                    "id": "demo",
                    "version": "1.0.0",
                    "language": "cpp",
                    "installed_at": "now",
                    "artifact_kind": "binary",
                    "executable": "gaia-toy-agent.exe",
                }
            )
        )
        sentinel = read_sentinel("demo", tmp_path)
        assert sentinel is not None
        assert sentinel.executable == "gaia-toy-agent.exe"

    def test_list_installed_skips_non_agent_directories(self, tmp_path):
        junk = tmp_path / "weird name!"
        junk.mkdir()
        (junk / installer.SENTINEL_NAME).write_text("{}")
        assert list_installed(tmp_path) == {}

    @pytest.mark.parametrize(
        "sink",
        [
            "read_sentinel",
            "uninstall",
            "rollback",
            "read_config",
            "configure",
            "health_check",
        ],
    )
    def test_every_path_sink_rejects_traversal_id(self, tmp_path, sink):
        """Each CodeQL-flagged path sink must reject a traversal id.

        CodeQL reports py/path-injection at the *sinks* in these functions
        (``rmtree``/``move``/``read_text``/``write_text``) because its
        dataflow engine does not follow ``_require_safe_agent_id`` through
        the ``agent_install_dir``/``_backup_dir`` helpers. This test pins
        the property CodeQL cannot see: no sink is reachable with a
        traversal-shaped id. If a future refactor bypasses the helper, this
        fails rather than silently reopening the traversal.
        """
        from gaia.hub import lifecycle

        bad_id = "../../../../../../tmp/gaia-traversal-probe"
        calls = {
            "read_sentinel": lambda: installer.read_sentinel(bad_id, tmp_path),
            "uninstall": lambda: uninstall(bad_id, install_root=tmp_path),
            "rollback": lambda: rollback(bad_id, install_root=tmp_path),
            "read_config": lambda: lifecycle.read_config(bad_id, tmp_path),
            "configure": lambda: lifecycle.configure(
                bad_id, {"model": "x"}, install_root=tmp_path
            ),
            "health_check": lambda: lifecycle.health_check(
                bad_id, install_root=tmp_path
            ),
        }
        with pytest.raises(
            (InstallError, lifecycle.LifecycleError), match="Invalid agent id"
        ):
            calls[sink]()

    def test_traversal_id_never_creates_anything_outside_install_root(self, tmp_path):
        """The rejected id must leave no trace outside the install root."""
        from gaia.hub import lifecycle

        install_root = tmp_path / "agents"
        install_root.mkdir()
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("untouched")

        with pytest.raises(lifecycle.LifecycleError):
            lifecycle.configure("../outside", {"model": "x"}, install_root=install_root)

        assert (outside / "keep.txt").read_text() == "untouched"
        assert not (outside / "config.json").exists()
        assert list(install_root.iterdir()) == []


# ---------------------------------------------------------------------------
# Real (non-mocked) wheel install (#2358)
#
# Every other test in this file uses the mock-and-record `run_pip=lambda
# args: pip_calls.append(args)` pattern -- it proves install() *called*
# something shaped like a pip invocation, never that a real wheel would
# actually unpack into an importable package. This test runs a REAL `pip
# install --target` subprocess against a real, hand-built wheel (see
# tests/fixtures/wheel_builder.py) so it can only pass because the install
# genuinely happened.
# ---------------------------------------------------------------------------


def test_install_real_wheel_lands_in_site_packages_and_is_importable(
    tmp_path, python_with_pip
):
    """Regression guard for the #1655-shaped "already there" trap: assert the
    fixture package is NOT importable before the install (cold-state
    precondition), then prove a REAL pip subprocess made it importable.
    """
    import importlib
    import importlib.util
    import subprocess
    import sys

    from tests.fixtures.wheel_builder import (
        build_chat_shaped_fixture_wheel,
        build_wheel_fetcher,
        build_wheel_manifest,
    )

    agent_id = "realwheeltestagent"
    module_name = f"{agent_id}_pkg"

    # Cold-state precondition (#1655-shaped trap): if this module were
    # already importable somehow (a stray leftover install, a name
    # collision), the "it's importable after install" assertion below would
    # pass for the wrong reason. Fail loud here instead.
    assert importlib.util.find_spec(module_name) is None, (
        f"{module_name} is already importable before the install -- this "
        "test cannot prove anything about a REAL install; pick a more "
        "unique fixture module name or clean up the stray install"
    )

    wheel_bytes = build_chat_shaped_fixture_wheel(agent_id=agent_id)
    manifest, artifact_path = build_wheel_manifest(agent_id, "0.1.0", wheel_bytes)
    fetcher = build_wheel_fetcher(BASE, artifact_path, wheel_bytes, agent_id)

    def real_run_pip(args):
        subprocess.run(
            [python_with_pip, "-m", "pip", "install", *args],
            check=True,
            capture_output=True,
            text=True,
        )

    # This test proves the wheel-artifact install path lands real files
    # (#2358 item 6) -- it isn't chartered to prove the separate active-env
    # `.pth` mechanism, so redirect that target to an isolated scratch dir
    # rather than writing into this real dev venv's site-packages.
    result = install(
        agent_id,
        manifest=manifest,
        base_url=BASE,
        fetcher=fetcher,
        run_pip=real_run_pip,
        install_root=tmp_path,
        active_env_site_packages=tmp_path / "_fake_active_env_site_packages",
    )

    site_packages = tmp_path / agent_id / "site-packages"
    assert result.path == tmp_path / agent_id
    assert (site_packages / module_name / "__init__.py").exists()
    assert (site_packages / module_name / "agent.py").exists()
    dist_info = site_packages / f"{agent_id}-0.1.0.dist-info"
    assert dist_info.is_dir(), "pip did not produce a real dist-info dir"

    sys.path.insert(0, str(site_packages))
    try:
        importlib.invalidate_caches()
        spec = importlib.util.find_spec(module_name)
        assert spec is not None, (
            "fixture package did not become importable after adding its "
            "site-packages to sys.path -- the real pip install did not "
            "produce a valid package layout"
        )
    finally:
        # Don't leak this fixture's importability into other tests.
        sys.path.remove(str(site_packages))
        sys.modules.pop(module_name, None)
        importlib.invalidate_caches()


# ---------------------------------------------------------------------------
# Default pip runner uv-fallback (#2358 regression)
#
# Every test above injects its own `run_pip` (mocked or real), so none of
# them ever exercise `installer._default_run_pip` -- the runner install()
# actually falls back to when the caller passes none. That default used to
# shell out to `uv pip install` only and hard-fail with an "install uv"
# error when `uv` wasn't on PATH, which is exactly what happened on a real
# `pip install amd-gaia` machine running `gaia init --profile chat`
# (#1655-shaped blind spot: a mocked run_pip proves install() *called*
# something, never that the real default works).
# ---------------------------------------------------------------------------


def test_the_packaged_app_says_it_cannot_take_python_packages(monkeypatch):
    """uv can't help there: the app is one program, not a Python to install into."""
    monkeypatch.setattr(installer, "is_frozen", lambda: True)
    monkeypatch.setattr(installer, "_run_frontend", pytest.fail)
    with pytest.raises(installer.InstallError, match="self-contained") as caught:
        installer._default_run_pip(["x.whl"])
    assert "Install uv" not in str(caught.value)


def test_default_run_pip_falls_back_to_python_pip_when_uv_missing(
    tmp_path, monkeypatch, python_with_pip
):
    """`_default_run_pip` must fall back to `python -m pip install` and
    actually install the wheel when `uv` is unavailable, not raise.
    """
    import sys

    from tests.fixtures.wheel_builder import build_chat_shaped_fixture_wheel

    monkeypatch.setattr(sys, "executable", python_with_pip)
    real_popen = installer.subprocess.Popen
    uv_calls = []
    pip_calls = []

    def fake_popen(cmd, *args, **kwargs):
        if cmd[0] == "uv" or (cmd[0] == sys.executable and cmd[1:3] == ["-m", "uv"]):
            uv_calls.append(cmd)
            raise FileNotFoundError(f"simulated missing uv: {cmd[0]}")
        if cmd[0] == sys.executable and cmd[1:3] == ["-m", "pip"]:
            pip_calls.append(cmd)
        return real_popen(cmd, *args, **kwargs)

    monkeypatch.setattr(installer.subprocess, "Popen", fake_popen)

    agent_id = "uvfallbacktestagent"
    module_name = f"{agent_id}_pkg"
    wheel_bytes = build_chat_shaped_fixture_wheel(agent_id=agent_id)
    wheel_path = tmp_path / "wheel_src" / f"{agent_id}-0.1.0-py3-none-any.whl"
    wheel_path.parent.mkdir(parents=True)
    wheel_path.write_bytes(wheel_bytes)

    site_packages = tmp_path / "site-packages"
    site_packages.mkdir()

    installer._default_run_pip(["--target", str(site_packages), str(wheel_path)])

    assert uv_calls, "expected _default_run_pip to try the uv frontends first"
    assert pip_calls, (
        "expected _default_run_pip to fall back to `python -m pip install` "
        "when uv is unavailable -- this is the #2358 regression this test "
        "guards against"
    )
    assert (
        site_packages / module_name / "__init__.py"
    ).exists(), "the wheel was not actually installed via the python -m pip fallback"


def test_default_run_pip_raises_when_every_frontend_fails(monkeypatch):
    """If uv AND `python -m pip` both fail, `_default_run_pip` must raise an
    actionable InstallError naming what was tried -- never silently no-op.
    """

    def fake_popen(cmd, *args, **kwargs):
        raise FileNotFoundError(f"simulated missing frontend: {cmd[0]}")

    monkeypatch.setattr(installer.subprocess, "Popen", fake_popen)

    with pytest.raises(InstallError, match="every pip frontend failed"):
        installer._default_run_pip(["--target", "/nonexistent", "some-package"])


# ---------------------------------------------------------------------------
# A failed FIRST install must not be recorded as installed (#3549)
# ---------------------------------------------------------------------------
#
# `_write_sentinel` ran before `_add_wheel_agent_to_active_env_path`, which
# raises when the active environment's site-packages is not writable. The
# failure handler only restores a *backup*, and a first install has none — so
# the command exited non-zero while the agent read as installed and was
# importable in no new process. Re-running did not clear it: the record looked
# valid.


def _fail_env_priming(monkeypatch, exc=None):
    """Make the last step of a wheel install fail, as a read-only env would."""

    def boom(*_args, **_kwargs):
        raise exc or InstallError("site-packages is not writable")

    monkeypatch.setattr(installer, "_add_wheel_agent_to_active_env_path", boom)


def test_a_failed_first_install_is_not_recorded_as_installed(tmp_path, monkeypatch):
    manifest = _manifest()
    _fail_env_priming(monkeypatch)

    with pytest.raises(InstallError):
        install(
            "demo",
            manifest=manifest,
            base_url=BASE,
            fetcher=_make_fetcher(manifest),
            run_pip=lambda args: None,
            install_root=tmp_path,
        )

    assert read_sentinel("demo", tmp_path) is None
    assert "demo" not in list_installed(tmp_path)


def test_a_failed_first_install_leaves_nothing_behind(tmp_path, monkeypatch):
    manifest = _manifest()
    _fail_env_priming(monkeypatch)

    with pytest.raises(InstallError):
        install(
            "demo",
            manifest=manifest,
            base_url=BASE,
            fetcher=_make_fetcher(manifest),
            run_pip=lambda args: None,
            install_root=tmp_path,
        )

    assert not (tmp_path / "demo").exists()


def test_retrying_after_a_failed_first_install_succeeds(tmp_path, monkeypatch):
    """The state a stale sentinel used to make unrecoverable."""
    manifest = _manifest()
    with monkeypatch.context() as patch:
        _fail_env_priming(patch)
        with pytest.raises(InstallError):
            install(
                "demo",
                manifest=manifest,
                base_url=BASE,
                fetcher=_make_fetcher(manifest),
                run_pip=lambda args: None,
                install_root=tmp_path,
            )

    result = install(
        "demo",
        manifest=manifest,
        base_url=BASE,
        fetcher=_make_fetcher(manifest),
        run_pip=lambda args: None,
        install_root=tmp_path,
    )

    assert result.version == "1.0.0"
    assert read_sentinel("demo", tmp_path).version == "1.0.0"


def test_a_failed_UPDATE_still_rolls_back_to_the_previous_version(
    tmp_path, monkeypatch
):
    """The existing behaviour must not regress: a backup wins over deletion."""
    v1 = _manifest(version="1.0.0")
    install(
        "demo",
        manifest=v1,
        base_url=BASE,
        fetcher=_make_fetcher(v1),
        run_pip=lambda args: None,
        install_root=tmp_path,
    )

    v2 = _manifest(version="2.0.0", artifact_bytes=b"wheel-v2")
    _fail_env_priming(monkeypatch)
    with pytest.raises(InstallError):
        install(
            "demo",
            manifest=v2,
            base_url=BASE,
            fetcher=_make_fetcher(v2, artifact_bytes=b"wheel-v2"),
            run_pip=lambda args: None,
            install_root=tmp_path,
        )

    assert read_sentinel("demo", tmp_path).version == "1.0.0"


def test_the_sentinel_is_written_after_every_step_that_can_fail(tmp_path):
    """Ordering is the fix; pin it so a future edit cannot undo it."""
    import inspect

    source = inspect.getsource(installer.install)
    prime = source.index("_add_wheel_agent_to_active_env_path(")
    sentinel = source.index("_write_sentinel(")
    assert prime < sentinel


def _sidecar_manifest(agent_id="demo", version="1.0.0", artifact_bytes=b"bin-bytes"):
    """A sidecar (binary) manifest — the kind that skips the backup snapshot."""
    sha = hashlib.sha256(artifact_bytes).hexdigest()
    filename = f"{agent_id}-{version}-{installer.current_platform_key()}"
    return {
        "id": agent_id,
        "language": "python",
        "security_tier": "verified",
        "latest_version": version,
        "requirements": {"platforms": []},
        "versions": {
            version: {
                "version": version,
                "artifacts": [
                    {
                        "filename": filename,
                        "path": f"agents/{agent_id}/{version}/{filename}",
                        "size_bytes": len(artifact_bytes),
                        "sha256": sha,
                        "content_type": "application/octet-stream",
                        "platform": installer.current_platform_key(),
                    }
                ],
            }
        },
    }


def _sidecar_fetcher(manifest, artifact_bytes=b"bin-bytes"):
    version = manifest["latest_version"]
    path = manifest["versions"][version]["artifacts"][0]["path"]

    def fetcher(url):
        if url.endswith("/gaia-agent.yaml"):
            return b"id: demo\nname: Demo\n"
        if url == f"{BASE}/{path}":
            return artifact_bytes
        raise AssertionError(f"unexpected fetch url: {url}")

    return fetcher


def test_a_failed_binary_UPDATE_does_not_delete_the_working_install(
    tmp_path, monkeypatch
):
    """Binary agents skip the backup, so "no backup" is not "first install".

    Treating the two as the same wipes the previous working binary and any
    sidecar state beside it — most likely when the agent is running and its
    executable cannot be replaced, which the installer already tells the user
    to retry after closing (#3549 review).
    """
    v1 = _sidecar_manifest(version="1.0.0")
    install(
        "demo",
        manifest=v1,
        base_url=BASE,
        fetcher=_sidecar_fetcher(v1),
        run_pip=lambda args: None,
        install_root=tmp_path,
    )
    assert read_sentinel("demo", tmp_path).version == "1.0.0"

    # Sidecar state living alongside the binary.
    state = tmp_path / "demo" / "sidecar-state.json"
    state.write_text('{"kept": true}')

    v2 = _sidecar_manifest(version="2.0.0", artifact_bytes=b"bin-v2")

    def running_sidecar(*_args, **_kwargs):
        raise InstallError("The agent appears to be running — close it and retry")

    monkeypatch.setattr(installer, "_install_binary_artifact", running_sidecar)

    with pytest.raises(InstallError):
        install(
            "demo",
            manifest=v2,
            base_url=BASE,
            fetcher=_sidecar_fetcher(v2, artifact_bytes=b"bin-v2"),
            run_pip=lambda args: None,
            install_root=tmp_path,
        )

    assert (tmp_path / "demo").exists()
    assert read_sentinel("demo", tmp_path).version == "1.0.0"
    assert state.exists(), "sidecar state was deleted by the failure handler"


def test_a_failed_binary_FIRST_install_is_still_cleared(tmp_path, monkeypatch):
    """The fix must still hold for the case it was written for."""
    manifest = _sidecar_manifest()

    def boom(*_args, **_kwargs):
        raise InstallError("no space left on device")

    monkeypatch.setattr(installer, "_install_binary_artifact", boom)

    with pytest.raises(InstallError):
        install(
            "demo",
            manifest=manifest,
            base_url=BASE,
            fetcher=_sidecar_fetcher(manifest),
            run_pip=lambda args: None,
            install_root=tmp_path,
        )

    assert read_sentinel("demo", tmp_path) is None
    assert not (tmp_path / "demo").exists()


# ---------------------------------------------------------------------------
# A pip run that never finishes releases the install slot
# ---------------------------------------------------------------------------


def test_hung_pip_fails_the_install_and_frees_the_slot(tmp_path, monkeypatch):
    """uv waits on another session's cache lock with no limit; the install must not."""
    import sys

    hang = [sys.executable, "-c", "import time; time.sleep(60)"]
    monkeypatch.setattr(installer, "_pip_frontends", lambda: [hang])
    monkeypatch.setattr(installer, "PIP_TIMEOUT_SECONDS", 1.0)
    monkeypatch.delenv(installer.PIP_TIMEOUT_ENV, raising=False)
    manifest = _manifest()

    def attempt():
        return install(
            "demo",
            manifest=manifest,
            base_url=BASE,
            fetcher=_make_fetcher(manifest),
            install_root=tmp_path,
            active_env_site_packages=tmp_path / "_fake_active_env_site_packages",
        )

    with pytest.raises(InstallError, match="stuck"):
        attempt()
    assert not installer.is_installing("demo")
    assert installer.get_install_status("demo")["status"] == "failed"
    assert read_sentinel("demo", tmp_path) is None

    # A retry gets the same honest error, not "already in progress".
    with pytest.raises(InstallError, match="stuck") as retry:
        attempt()
    assert not isinstance(retry.value, InstallInProgressError)


def test_a_failed_update_never_nests_the_backup_in_a_half_deleted_dir(
    tmp_path, monkeypatch
):
    """A pip child that outlived its kill can hold a file, so the failed
    install's directory survives deletion. Moving the backup onto it put the
    previous version at demo/demo."""
    install_dir = installer.agent_install_dir("demo", tmp_path)
    (install_dir / "site-packages").mkdir(parents=True)
    (install_dir / "site-packages" / "held.pyd").write_bytes(b"in use")
    backup = installer._backup_dir("demo", tmp_path)
    backup.mkdir(parents=True)
    (backup / "gaia-agent.yaml").write_text("version: 1\n")

    def held_rmtree(path, ignore_errors=False, **_kwargs):
        # What a file locked by a live process does to rmtree.
        if not ignore_errors:
            raise PermissionError(13, "in use by another process", str(path))

    monkeypatch.setattr(installer.shutil, "rmtree", held_rmtree)
    with pytest.raises(InstallError, match="Could not remove the failed install"):
        installer._restore_backup_if_present("demo", tmp_path)
    assert not (install_dir / "demo").exists()
    assert (backup / "gaia-agent.yaml").exists()


def test_a_failed_rollback_keeps_the_reason_the_install_failed(tmp_path, monkeypatch):
    manifest = _manifest()

    def attempt(run_pip):
        return install(
            "demo",
            manifest=manifest,
            base_url=BASE,
            fetcher=_make_fetcher(manifest),
            run_pip=run_pip,
            install_root=tmp_path,
            active_env_site_packages=tmp_path / "_fake_active_env_site_packages",
        )

    attempt(lambda args: None)  # a working version to update from

    def lock_conflict(args):
        raise InstallError("uv could not get the package cache: another install")

    real_rmtree = installer.shutil.rmtree
    held = installer.agent_install_dir("demo", tmp_path)

    def held_rmtree(path, ignore_errors=False, **kwargs):
        if Path(path) != held:
            return real_rmtree(path, ignore_errors=ignore_errors, **kwargs)
        if not ignore_errors:
            raise PermissionError(13, "in use by another process", str(path))

    monkeypatch.setattr(installer.shutil, "rmtree", held_rmtree)
    with pytest.raises(InstallError) as excinfo:
        attempt(lock_conflict)
    message = str(excinfo.value)
    assert "another install" in message
    assert "Could not remove the failed install" in message
    assert "could not get the package cache" in str(excinfo.value.__cause__)


@pytest.mark.skipif(os.name != "nt", reason="the move-aside path is Windows-only")
def test_a_failed_restore_names_where_the_old_binary_is(tmp_path, monkeypatch):
    target = tmp_path / "gaia-agent.exe"
    target.write_bytes(b"old")
    new = tmp_path / "incoming"
    new.write_bytes(b"new")
    real = os.replace
    calls = []

    def flaky(src, dst):
        calls.append(1)
        if len(calls) != 2:  # only the move aside succeeds
            raise PermissionError("in use")
        real(src, dst)

    monkeypatch.setattr(installer.os, "replace", flaky)
    with pytest.raises(InstallError) as exc:
        installer._replace_binary(new, target)

    [aside] = list(tmp_path.glob(".replaced-*"))
    assert str(aside) in str(exc.value)
    assert "rename it to gaia-agent.exe" in str(exc.value)


def test_a_leftover_that_cannot_be_deleted_does_not_stop_the_install(
    tmp_path, monkeypatch
):
    """Any OSError on a stale leftover is logged, never raised (#5747 review)."""
    target = tmp_path / "gaia-agent.exe"
    (tmp_path / f".replaced-abc12345-{target.name}").write_bytes(b"old")
    real_unlink = Path.unlink

    def broken(self, *args, **kwargs):
        if self.name.startswith(".replaced-"):
            raise OSError("device busy")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", broken)

    installer._install_binary_artifact(b"new", target.name, tmp_path)

    assert target.read_bytes() == b"new"


# ---------------------------------------------------------------------------
# no_build_reason: `gaia init --check` asks the question install() answers by
# refusing, without downloading anything.
# ---------------------------------------------------------------------------


def _serving_manifest(manifest, agent_id="toy"):
    from gaia.hub import catalog

    url = catalog.manifest_url(agent_id, BASE)
    fetched = []

    def fetcher(u):
        fetched.append(u)
        if u == url:
            return json.dumps(manifest).encode("utf-8")
        raise AssertionError(f"no_build_reason must download nothing, fetched {u}")

    return fetcher, fetched


@pytest.mark.parametrize(
    "platform_key", ["win32-x64", "linux-x64", "win32-arm64", "linux-arm64"]
)
def test_no_build_reason_agrees_with_install(tmp_path, platform_key):
    """Whatever install() refuses as "no build for this machine", and nothing else."""
    manifest = _binary_manifest(
        platform_keys=("win32-x64", "linux-x64"), singular_key="win32-x64"
    )
    fetcher, _ = _serving_manifest(manifest)
    reason = installer.no_build_reason(
        "toy",
        base_url=BASE,
        fetcher=fetcher,
        platform_key=platform_key,
        install_root=tmp_path,
    )

    try:
        install(
            "toy",
            manifest=manifest,
            base_url=BASE,
            fetcher=_binary_fetcher(manifest),
            run_pip=_refuse_pip,
            install_root=tmp_path / "install",
            platform_key=platform_key,
        )
        refused = None
    except installer.UnsupportedPlatformError as exc:
        refused = str(exc)

    assert reason == refused
    if platform_key.endswith("arm64"):
        assert platform_key in reason


def test_no_build_reason_downloads_only_the_manifest(tmp_path):
    manifest = _binary_manifest(platform_keys=("win32-x64",), singular_key="win32-x64")
    fetcher, fetched = _serving_manifest(manifest)

    installer.no_build_reason(
        "toy",
        base_url=BASE,
        fetcher=fetcher,
        platform_key="win32-x64",
        install_root=tmp_path,
    )

    assert len(fetched) == 1


def test_no_build_reason_honours_the_manifest_platform_gate(tmp_path, monkeypatch):
    """A matching artifact still loses to requirements.platforms, as in install()."""
    from gaia.hub import compatibility

    monkeypatch.setattr(compatibility, "detect_platform", lambda: "linux-arm64")
    manifest = _binary_manifest(platform_keys=("win32-x64",), singular_key="win32-x64")
    manifest["requirements"]["platforms"] = ["win-x64"]
    fetcher, _ = _serving_manifest(manifest)

    reason = installer.no_build_reason(
        "toy",
        base_url=BASE,
        fetcher=fetcher,
        platform_key="win32-x64",
        install_root=tmp_path,
    )

    assert reason and "linux-arm64" in reason


def test_a_full_disk_is_not_a_missing_build(tmp_path, monkeypatch):
    """init fails loudly on a full disk; it must not read as "no build here"."""
    from gaia.hub import compatibility

    monkeypatch.setattr(compatibility, "detect_free_disk_gb", lambda _p: 0.1)
    manifest = _binary_manifest(platform_keys=("win32-x64",), singular_key="win32-x64")
    manifest["requirements"]["min_disk_gb"] = 100
    fetcher, _ = _serving_manifest(manifest)

    with pytest.raises(DiskSpaceError):
        installer.no_build_reason(
            "toy",
            base_url=BASE,
            fetcher=fetcher,
            platform_key="win32-x64",
            install_root=tmp_path,
        )


def test_an_unreachable_hub_is_not_a_missing_build(tmp_path):
    from gaia.hub import catalog

    def offline(url):
        raise catalog.CatalogError("connection refused")

    with pytest.raises(catalog.CatalogError):
        installer.no_build_reason(
            "toy", base_url=BASE, fetcher=offline, install_root=tmp_path
        )


def test_no_build_reason_reads_a_release_candidates_own_build(tmp_path, monkeypatch):
    """An RC installs the flagship from its pre-release; ask that, not the hub."""
    from types import SimpleNamespace

    from gaia.hub import prerelease

    rc_manifest = _binary_manifest(
        agent_id="gaia", platform_keys=("win32-x64",), singular_key="win32-x64"
    )
    monkeypatch.setattr(
        prerelease,
        "flagship_source",
        lambda agent_id, fetcher: SimpleNamespace(
            manifest=rc_manifest, base_url="https://rc.test"
        ),
    )

    def no_hub(url):
        raise AssertionError(f"an RC must not read the hub: {url}")

    assert (
        installer.no_build_reason(
            "gaia",
            base_url=BASE,
            fetcher=no_hub,
            platform_key="win32-x64",
            install_root=tmp_path,
        )
        is None
    )
    assert "linux-arm64" in installer.no_build_reason(
        "gaia",
        base_url=BASE,
        fetcher=no_hub,
        platform_key="linux-arm64",
        install_root=tmp_path,
    )


# ---------------------------------------------------------------------------
# A manifest of the wrong shape is a loud catalog error naming the URL, never a
# crash deep in version or artifact selection.
# ---------------------------------------------------------------------------


def _break(manifest, how):
    entry = manifest["versions"][manifest["latest_version"]]
    if how == "artifacts as a dict":
        entry["artifacts"] = {a["filename"]: a for a in entry["artifacts"]}
    elif how == "an artifact with no path":
        del entry["artifacts"][0]["path"]
    elif how == "an artifact with no filename":
        del entry["artifacts"][0]["filename"]
    elif how == "a numeric checksum":
        entry["artifacts"][0]["sha256"] = 1234
    elif how == "an artifact that is a string":
        entry["artifacts"][0] = "gaia-agent-win32-x64.exe"
    elif how == "versions as a list":
        manifest["versions"] = [entry]
    elif how == "a version that is a string":
        manifest["versions"][manifest["latest_version"]] = "0.1.0"
    elif how == "requirements as a string":
        manifest["requirements"] = "win-x64"
    elif how == "platforms as a string":
        manifest["requirements"]["platforms"] = "win-x64"
    elif how == "a singular artifact that is a list":
        entry["artifact"] = [entry["artifact"]]
    elif how == "a size that is text":
        entry["artifacts"][0]["size_bytes"] = "12 MB"
    return manifest


_BROKEN_SHAPES = [
    "artifacts as a dict",
    "an artifact with no path",
    "an artifact with no filename",
    "a numeric checksum",
    "an artifact that is a string",
    "versions as a list",
    "a version that is a string",
    "requirements as a string",
    "platforms as a string",
    "a singular artifact that is a list",
    "a size that is text",
]


@pytest.mark.parametrize("how", _BROKEN_SHAPES)
def test_a_malformed_manifest_is_a_catalog_error_naming_the_url(tmp_path, how):
    from gaia.hub import catalog

    manifest = _break(
        _binary_manifest(platform_keys=("win32-x64",), singular_key="win32-x64"), how
    )
    fetcher, _ = _serving_manifest(manifest)

    with pytest.raises(catalog.CatalogError) as exc:
        installer.no_build_reason(
            "toy",
            base_url=BASE,
            fetcher=fetcher,
            platform_key="win32-x64",
            install_root=tmp_path,
        )

    assert catalog.manifest_url("toy", BASE) in str(exc.value)
    assert "malformed" in str(exc.value)


def test_a_well_formed_manifest_still_installs(tmp_path):
    manifest = _binary_manifest(platform_keys=("win32-x64",), singular_key="win32-x64")
    fetcher, _ = _serving_manifest(manifest)

    assert (
        installer.no_build_reason(
            "toy",
            base_url=BASE,
            fetcher=fetcher,
            platform_key="win32-x64",
            install_root=tmp_path,
        )
        is None
    )


@pytest.mark.parametrize(
    ("cap", "limit"),
    [("CPP_ARCHIVE_MAX_MEMBER_BYTES", 1024), ("CPP_ARCHIVE_MAX_TOTAL_BYTES", 1500)],
)
def test_install_cpp_refuses_an_archive_over_the_size_cap(
    tmp_path, monkeypatch, cap, limit
):
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("bin/a", b"\0" * 1000)
        zf.writestr("bin/b", b"\0" * 2000)
    monkeypatch.setattr(installer, cap, limit)

    with pytest.raises(InstallError, match="limit of") as exc:
        _cpp_install_from_archive(tmp_path, "native.zip", buf.getvalue())
    assert "malicious" not in str(exc.value)
    assert not (tmp_path / "native" / "bin" / "b").exists()


def test_install_cpp_size_caps_clear_the_largest_real_agent():
    flagship_binary = 150 * 1024 * 1024
    assert installer.CPP_ARCHIVE_MAX_MEMBER_BYTES > 4 * flagship_binary
    assert installer.CPP_ARCHIVE_MAX_TOTAL_BYTES > 8 * flagship_binary
