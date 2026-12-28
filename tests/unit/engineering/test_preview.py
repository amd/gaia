# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Exercise verified-only preview ownership and the disposable launch contract."""

import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from gaia.engineering import preview

KEY = "f" * 32
REVISION = "a" * 40


@pytest.fixture
def source(tmp_path, monkeypatch):
    active = threading.Event()
    active.set()

    def require():
        if not active.is_set():
            raise PermissionError("Off")

    repo = SimpleNamespace(root=tmp_path)
    job = dict(
        status="verified",
        verified=REVISION,
        verification_version=preview.checks.VERIFICATION_VERSION,
    )
    repairs = SimpleNamespace(
        require=require,
        active=active,
        service=SimpleNamespace(repository=repo),
        get=lambda _: job,
    )
    patch = SimpleNamespace(
        key=KEY,
        tree=REVISION,
        files=["src/gaia/example.py"],
        export=lambda r, folder: folder.mkdir(),
    )

    def current(manager, key, revision):
        assert manager is repairs
        if (key, revision) != (KEY, REVISION):
            raise ValueError("Revision changed")
        return patch

    monkeypatch.setattr(preview, "current", current)
    monkeypatch.setattr(preview, "find_gaiacpp", lambda: "gaiacpp")
    monkeypatch.setattr(preview.visual, "free_port", lambda: 41337)
    monkeypatch.setattr(
        preview.visual, "build_ui", lambda *_: SimpleNamespace(status="passed")
    )
    return repairs, patch


def until(view, status):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        state = view.status()
        if state and state["status"] == status:
            return state
        time.sleep(0.01)
    pytest.fail(f"Preview never reached {status}")


def test_preview_helpers_import_the_candidate_even_with_isolated_python(
    tmp_path, monkeypatch
):
    package = tmp_path / "src/gaia"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text('MARKER = "synthetic"\n')
    monkeypatch.setattr(preview.developer_mode, "interpreter", lambda: sys.executable)
    with preview.isolated_profile() as env:
        python = preview._preview_python(tmp_path, env)
        result = subprocess.run(
            [python, "-I", "-B", "-c", "import gaia; print(gaia.MARKER)"],
            cwd=env["HOME"],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        assert result.stdout.strip() == "synthetic"
    assert not Path(python).exists()


def test_edited_skill_shadows_embedded_copy_only_in_preview(tmp_path, monkeypatch):
    native = tmp_path / "installed/gaiacpp"
    native.parent.mkdir()
    native.write_text("binary")
    path = "hub/skills/example/SKILL.md"
    (tmp_path / path).parent.mkdir(parents=True)
    (tmp_path / path).write_text("candidate")
    monkeypatch.setattr(preview, "find_gaiacpp", lambda: native)
    with preview.isolated_profile() as env:
        copy = preview._preview_agent(tmp_path, env, [path])
        assert copy != native
        assert copy.read_text() == native.read_text()
        assert (copy.parent / "skills/example/SKILL.md").read_text() == "candidate"
        assert not (native.parent / "skills").exists()
    assert not copy.exists()


def test_only_verified_current_tree_can_start(source):
    repairs, _ = source
    view = preview.Preview(lambda path: "unused")
    with pytest.raises(ValueError, match="Revision"):
        view.start(repairs, KEY, "1" * 40)
    for state, revision in [
        ("edited", REVISION),
        ("verified", None),
        ("verified", "b" * 40),
    ]:
        repairs.get(KEY).update(status=state, verified=revision)
        with pytest.raises(ValueError, match="verified"):
            view.start(repairs, KEY, REVISION)
    assert view.status() is None


@pytest.mark.parametrize("reason", ["stop", "expire", "disable", "crash"])
def test_private_preview_grants_cleanup_and_revoke(source, monkeypatch, reason):
    repairs, patch = source
    saved = {}
    stopped = threading.Event()
    crashed = threading.Event()
    monkeypatch.setenv("GAIA_PRIVATE_ACCOUNT", "private-0404")
    monkeypatch.setenv("FIREWORKS_API_KEY", "private-0404")
    monkeypatch.setenv("GAIA_DEVELOPER_MODE", "1")
    monkeypatch.setattr(preview, "_preview_python", lambda *_: "python")
    if reason == "expire":
        monkeypatch.setattr(preview, "MAX_LIFETIME", 0.8)

    def launch(argv, cwd, env, **kwargs):
        saved.update(env=env, cwd=cwd, command=argv)
        return SimpleNamespace(poll=lambda: 1 if crashed.is_set() else None)

    monkeypatch.setattr(preview.subprocess, "Popen", launch)
    monkeypatch.setattr(preview.process_tree, "kill_tree", lambda _: stopped.set())
    calls = []

    def link(port, token):
        assert port == 41337 and token
        calls.append(True)
        return "/?launch=" + str(len(calls)) * 32

    monkeypatch.setattr(preview, "_launch_path", link)
    view = preview.Preview(lambda path: "synthetic-preview")
    view.start(repairs, KEY, REVISION)
    try:
        assert until(view, "ready") == dict(
            fix_id=KEY, revision=REVISION, status="ready"
        )
        with pytest.raises(ValueError, match="Stop"):
            view.start(repairs, KEY, REVISION)
        with pytest.raises(ValueError, match="unavailable"):
            view.open(repairs, "c" * 32)
        first, second = view.open(repairs, KEY), view.open(repairs, KEY)
        assert first.startswith(f"http://gaia-{KEY}.localhost:41337/?launch=")
        assert first != second
        env = saved["env"]
        assert "private-0404" not in str(saved)
        assert "FIREWORKS_API_KEY" not in env
        assert env["GAIA_DEVELOPER_MODE"] == "0"
        assert env["GAIA_ALLOWED_PATHS"] == env["GAIA_WORKING_DIR"] == str(saved["cwd"])
        home = Path(env["HOME"])
        assert Path(env["GAIA_UI_TOKEN_FILE"]).is_relative_to(home)
        assert Path(env["GAIA_HOME"]).is_relative_to(home)
        assert "local_ai_only" in Path(env["GAIA_POLICY_FILE"]).read_text()
        assert env["VITE_GAIA_REPAIR_PREVIEW"] == "1"
        if reason == "stop":
            view.stop(wait=True)
        elif reason == "disable":
            repairs.active.clear()
            with pytest.raises(PermissionError):
                view.open(repairs, KEY)
        elif reason == "crash":
            crashed.set()
        assert stopped.wait(4)
        if reason == "crash":
            assert until(view, "failed")["stage"] == "ready"
    finally:
        view.stop(wait=True)
    assert view.status() is None
    assert not home.exists()
    repairs.active.set()
    with pytest.raises(ValueError):
        view.open(repairs, KEY)


def test_preview_build_failure_never_starts_another_agent(source, monkeypatch):
    repairs, patch = source
    patch.files = ["cpp/src/sample.cpp"]
    monkeypatch.setattr(
        preview.checks, "build_native", lambda *args: ("build_failed", None)
    )
    monkeypatch.setattr(
        preview, "_start_server", lambda *args: pytest.fail("wrong agent")
    )
    view = preview.Preview(lambda path: "unused")
    view.start(repairs, KEY, REVISION)
    assert until(view, "failed") == dict(
        fix_id=KEY, revision=REVISION, status="failed", stage="compiling"
    )
    view.stop(wait=True)
    assert not view.status()


@pytest.mark.parametrize(
    "path",
    [
        "https://elsewhere.invalid/",
        "/?launch=x",
        "/?launch=" + "x" * 18 + "&redirect=1",
    ],
)
def test_launch_path_rejects_redirects_and_arbitrary_urls(path, monkeypatch):
    class Client:
        def __init__(self, **kwargs):
            assert kwargs["trust_env"] is False

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def post(self, url, headers):
            assert url == "http://127.0.0.1:41337/api/auth/launch-code"
            assert headers["X-Gaia-UI"] == "1"
            return SimpleNamespace(
                raise_for_status=lambda: None, json=lambda: {"path": path}
            )

    monkeypatch.setattr(preview.httpx, "Client", Client)
    with pytest.raises(ValueError, match="Unexpected"):
        preview._launch_path(41337, "synthetic")
