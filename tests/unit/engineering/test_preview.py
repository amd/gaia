# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Exercise verified-only preview ownership and the disposable launch contract."""

import errno
import gc
import subprocess
import sys
import threading
import time
import weakref
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from gaia.engineering import isolation, preview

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
        revision=REVISION,
        verified=REVISION,
        verification_version=preview.checks.VERIFICATION_VERSION,
    )
    repairs = SimpleNamespace(
        require=require,
        workers=isolation.Workers(keep_previews=True),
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

    def build(folder, env):
        assert env["VITE_GAIA_REPAIR_PREVIEW"] == "1"
        dist = folder / preview.checks.UI / "dist"
        (dist / "assets").mkdir(parents=True)
        (dist / "index.html").write_text("built", encoding="utf-8")
        (dist / "assets/chat.js").write_bytes(b"original")
        return SimpleNamespace(status="passed")

    monkeypatch.setattr(preview.visual, "build_ui", build)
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


@pytest.mark.parametrize("cloud_model", [False, True])
def test_disposable_profile_disables_the_os_credential_store(monkeypatch, cloud_model):
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "private.backend")
    with preview.isolated_profile(cloud_model=cloud_model) as env:
        assert env["PYTHON_KEYRING_BACKEND"] == "keyring.backends.null.Keyring"
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                "import keyring; print(type(keyring.get_keyring()).__module__)",
            ],
            cwd=env["HOME"],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
            check=True,
        )
        assert result.stdout.strip() == "keyring.backends.null"


def test_sample_mail_is_readable_without_credentials_and_contains_distinct_threads(
    monkeypatch,
):
    monkeypatch.setenv("GAIA_EVAL_MAILBOX", "private-mailbox")
    monkeypatch.setattr(preview.developer_mode, "interpreter", lambda: sys.executable)
    source = Path(__file__).resolve().parents[3]
    with preview.isolated_profile() as env:
        python = preview._preview_python(source, env)
        sample = preview.sample_mailbox(Path(env["HOME"]))
        assert sample.parent == Path(env["HOME"])
        env["GAIA_EVAL_MAILBOX"] = str(sample)
        code = """
from gaia.mail_service import MailService
service = MailService()
assert service.dispatch("mailbox_readable", {}) == {"readable": True}
def call(method, **args):
    response = service.dispatch(method, {"turn": 1, "surface": "ui", "args": args})
    assert response["success"]
    return response["messages"]
messages = call("list_inbox", limit=20)
assert len(messages) == 6
assert len({m["thread_id"] for m in messages}) == 5
threads = [m["thread_id"] for m in messages if "Cedar reservation" in m["subject"]]
assert len(threads) == 3 and len(set(threads)) == 2
thread = next(t for t in threads if threads.count(t) == 2)
assert len(call("get_thread", thread_id=thread)) == 2
"""
        result = subprocess.run(
            [python, "-I", "-B", "-c", code],
            cwd=env["HOME"],
            env=env,
            capture_output=True,
            text=True,
            timeout=40,
        )
        assert result.returncode == 0, result.stderr
    assert not sample.exists()


def test_preview_build_is_immutable_scoped_and_forgotten_on_opt_out(source, tmp_path):
    repairs, patch = source
    ui = preview.checks.UI
    origin = tmp_path / "origin"
    preview.visual.build_ui(origin, {"VITE_GAIA_REPAIR_PREVIEW": "1"})
    bundle = preview.visual.PreviewBuild.read(tmp_path, patch, origin)
    # Chat and CLI helpers cannot serve previews in this process.
    detached = isolation.Workers()
    detached.remember_preview(bundle)
    assert detached.preview_build is None
    repairs.workers.remember_preview(bundle)
    (origin / ui / "dist/assets/chat.js").write_bytes(b"written by a later test")
    empty = tmp_path / "fresh"
    empty.mkdir()
    assert not bundle.restore(tmp_path / "other", patch, empty)
    assert not bundle.restore(
        tmp_path, SimpleNamespace(key="e" * 32, tree=patch.tree), empty
    )
    assert not bundle.restore(
        tmp_path, SimpleNamespace(key=patch.key, tree="b" * 40), empty
    )
    assert not list(empty.iterdir())
    assert bundle.restore(tmp_path, patch, empty)
    dist = empty / ui / "dist"
    assert (dist / "assets/chat.js").read_bytes() == b"original"
    assert (dist / "index.html").read_bytes() == b"built"
    with pytest.raises(FileExistsError):
        bundle.restore(tmp_path, patch, empty)
    assert repairs.workers.preview_build is bundle
    repairs.workers.close()
    assert repairs.workers.preview_build is None
    with pytest.raises(PermissionError):
        repairs.workers.remember_preview(bundle)


def test_preview_build_excludes_linked_or_oversize_outputs(
    source, tmp_path, monkeypatch
):
    _, patch = source
    preview.visual.build_ui(tmp_path, {"VITE_GAIA_REPAIR_PREVIEW": "1"})
    dist = tmp_path / preview.checks.UI / "dist"
    extra = dist / "other.js"
    extra.hardlink_to(dist / "assets/chat.js")
    with pytest.raises(ValueError, match="preview assets"):
        preview.visual.PreviewBuild.read(tmp_path, patch, tmp_path)
    extra.unlink()
    monkeypatch.setattr(preview.visual, "MAX_PREVIEW_BYTES", 8)
    assert preview.visual.PreviewBuild.read(tmp_path, patch, tmp_path) is None


def test_reopening_verifies_the_tree_again_and_reuses_only_static_files(
    source, monkeypatch
):
    repairs, patch = source
    view = preview.Preview(lambda path: "unused")
    seen = []
    released = []

    def serve(folder, env, native, require):
        dist = folder / preview.checks.UI / "dist"
        seen.append((folder, env["HOME"], (dist / "assets/chat.js").read_bytes()))
        (dist / "assets/chat.js").write_bytes(b"preview side effect")
        if len(seen) == 2:
            # Eviction while serving must release the old build immediately.
            old = weakref.ref(repairs.workers.preview_build)
            repairs.workers.remember_preview(None)
            gc.collect()
            released.append(old() is None)

    monkeypatch.setattr(view, "_serve", serve)
    view.start(repairs, KEY, REVISION)
    view._thread.join(10)
    assert view.status() is None and len(seen) == 1
    monkeypatch.setattr(preview.visual, "build_ui", lambda *_: pytest.fail("rebuilt"))
    view.start(repairs, KEY, REVISION)
    view._thread.join(10)
    assert view.status() is None and len(seen) == 2
    assert seen[0][0] != seen[1][0] and seen[0][1] != seen[1][1]
    assert seen[0][2] == seen[1][2] == b"original"
    assert released == [True]
    repairs.get(KEY)["status"] = "edited"
    with pytest.raises(ValueError, match="verified"):
        view.start(repairs, KEY, REVISION)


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


def test_preview_reports_progress_while_git_checks_and_refuses_a_changed_tree(
    source, monkeypatch
):
    repairs, patch = source
    caller = threading.current_thread()
    blocked = threading.Event()
    resume = threading.Event()
    exported = threading.Event()

    def check(*args):
        assert threading.current_thread() is not caller
        blocked.set()
        assert resume.wait(10)
        raise ValueError("The repair changed")

    monkeypatch.setattr(preview, "current", check)
    patch.export = lambda *args: exported.set()
    view = preview.Preview(lambda path: "unused")
    try:
        assert view.start(repairs, KEY, REVISION)["status"] == "building"
        assert blocked.wait(10)
        assert view.status()["status"] == "building"
        with pytest.raises(ValueError, match="unavailable"):
            view.open(repairs, KEY)
    finally:
        resume.set()
    assert until(view, "failed")["stage"] == "building"
    assert not exported.is_set() and repairs.workers.preview_build is None


@pytest.mark.parametrize("reason", ["stop", "expire", "disable", "crash"])
def test_private_preview_grants_cleanup_and_revoke(source, monkeypatch, reason):
    repairs, patch = source
    saved = {}
    stopped = threading.Event()
    crashed = threading.Event()
    monkeypatch.setenv("GAIA_PRIVATE_ACCOUNT", "private-0404")
    monkeypatch.setenv("GAIA_EVAL_MAILBOX", "private-0404")
    monkeypatch.setenv("FIREWORKS_API_KEY", "private-0404")
    monkeypatch.setenv("GAIA_DEVELOPER_MODE", "1")
    monkeypatch.setattr(preview, "_preview_python", lambda *_: "python")
    if reason == "expire":
        monkeypatch.setattr(preview, "MAX_LIFETIME", 0.8)

    def launch(argv, cwd, env, **kwargs):
        saved.update(env=env, cwd=cwd, command=argv)
        return SimpleNamespace(poll=lambda: 1 if crashed.is_set() else None)

    monkeypatch.setattr(preview.subprocess, "Popen", launch)
    monkeypatch.setattr(preview.process_tree, "sample_descendants", lambda *_: None)
    monkeypatch.setattr(
        preview.process_tree, "kill_tree", lambda _, seen: stopped.set()
    )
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
        assert Path(env["GAIA_EVAL_MAILBOX"]).parent == home
        assert Path(env["GAIA_EVAL_MAILBOX"]).is_file()
        assert Path(env["GAIA_UI_TOKEN_FILE"]).is_relative_to(home)
        assert Path(env["GAIA_HOME"]).is_relative_to(home)
        assert "local_ai_only" in Path(env["GAIA_POLICY_FILE"]).read_text()
        assert "VITE_GAIA_REPAIR_PREVIEW" not in env
        assert "npm_config_cache" not in env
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


def test_shutdown_waits_for_cleanup_and_warns_on_overrun(source, monkeypatch, caplog):
    repairs, _ = source
    view = preview.Preview(lambda path: "unused")
    waiting, release = threading.Event(), threading.Event()

    def cleanup(*args):
        waiting.set()
        release.wait(5)

    monkeypatch.setattr(view, "_serve", cleanup)
    monkeypatch.setattr(preview, "SHUTDOWN_TIMEOUT", 0.01)
    view.start(repairs, KEY, REVISION)
    try:
        assert waiting.wait(3)
        view.stop()
        assert not caplog.records
        view.stop(wait=True)
        assert "Preview cleanup exceeded" in caplog.text
        assert view.status()["status"] == "stopping"
    finally:
        release.set()
        monkeypatch.setattr(preview, "SHUTDOWN_TIMEOUT", 5)
        view.stop(wait=True)
    assert view.status() is None


def test_ordinary_workers_keep_their_short_shutdown_budget(monkeypatch):
    pauses = []

    def busy():
        raise PermissionError(errno.EACCES, "private-output")

    def directory(prefix):
        return SimpleNamespace(name=prefix, cleanup=busy)

    monkeypatch.setattr(
        isolation, "tempfile", SimpleNamespace(TemporaryDirectory=directory)
    )
    monkeypatch.setattr(isolation, "time", SimpleNamespace(sleep=pauses.append))
    with pytest.raises(isolation.CleanupError, match="still in use"):
        with isolation.temporary_directory("gaia-coder-"):
            pass
    # Native shutdown allows five seconds for both a job and its profile.
    assert 0 < sum(pauses) <= 1.5


@pytest.mark.parametrize("held_prefix", ["gaia-preview-", "gaia-dev-"])
@pytest.mark.parametrize("held_for", [0.05, 2.5, float("inf")])
def test_preview_retries_cleanup_and_reports_files_left_after_stop(
    source, monkeypatch, caplog, held_for, held_prefix
):
    repairs, _ = source
    view = preview.Preview(lambda path: "unused")
    original = isolation.tempfile.TemporaryDirectory
    attempts = []
    folders = []
    pauses = []

    def directory(prefix):
        folder = original(prefix=prefix)
        folders.append(folder)
        if prefix != held_prefix:
            return folder

        def cleanup():
            attempts.append(True)
            if sum(pauses) < held_for:
                raise PermissionError(errno.EACCES, "private-0147")
            folder.cleanup()

        return SimpleNamespace(name=folder.name, cleanup=cleanup)

    def hold(*args):
        view._set("ready")
        assert view._cancel.wait(5)

    monkeypatch.setattr(
        isolation, "tempfile", SimpleNamespace(TemporaryDirectory=directory)
    )
    monkeypatch.setattr(isolation, "time", SimpleNamespace(sleep=pauses.append))
    monkeypatch.setattr(view, "_serve", hold)
    try:
        view.start(repairs, KEY, REVISION)
        until(view, "ready")
        view.stop(wait=True)
        assert 1 < len(attempts) <= 6
        assert 0 < sum(pauses) < 8
        if held_for == float("inf"):
            assert view.status() == dict(
                fix_id=KEY, revision=REVISION, status="failed", stage="cleanup"
            )
            assert "Could not remove" in caplog.text
            assert "private-0147" not in caplog.text
        else:
            assert view.status() is None
            assert not any(Path(folder.name).exists() for folder in folders)
    finally:
        view.stop(wait=True)
        for folder in folders:
            folder.cleanup()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows job object lifetime")
def test_preview_closes_a_helper_created_between_process_samples(monkeypatch):
    # The daemon can start in the last instant before a preview closes.
    # Deliberately give the host no opportunity to sample a descendant.
    code = """
import subprocess, sys, time
from pathlib import Path
from gaia.utils.terminal import background_popen_kwargs, popen_outliving_job
helper = '''
import os, time
from pathlib import Path
Path('pid').write_text(str(os.getpid()))
Path('pid').replace('started')
time.sleep(60)
'''
popen_outliving_job([sys.executable, "-I", "-c", helper],
    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    **background_popen_kwargs())
while not Path('exit').exists():
    time.sleep(.05)
"""
    monkeypatch.setattr(preview, "_BOOT", code)
    monkeypatch.setattr(preview.developer_mode, "interpreter", lambda: sys.executable)
    source = Path(__file__).resolve().parents[3]
    with preview.isolated_profile(preview=True) as env:
        work = Path(env["HOME"]) / "work"
        started = work / "started"
        proc = preview._start_server(source, env, 0, Path(sys.executable))
        helper = None
        try:
            deadline = time.monotonic() + 30
            while not started.exists():
                assert proc.poll() is None, "Preview launcher exited"
                assert time.monotonic() < deadline, "Preview helper did not start"
                time.sleep(0.05)
            child = psutil.Process(int(started.read_text()))
            assert Path(child.cwd()).samefile(work)
            helper = child
            (work / "exit").touch()
            assert proc.wait(timeout=15) == 0
            if helper.is_running():
                helper.wait(timeout=4)
            assert not helper.is_running()
        finally:
            preview.process_tree.kill_tree(proc)
            if helper and helper.is_running():
                helper.kill()
                helper.wait(timeout=5)


def test_preview_crash_reaps_a_detached_helper(source, monkeypatch, tmp_path):
    repairs, _ = source
    view = preview.Preview(lambda path: "unused")
    server = []
    exit_now = tmp_path / "exit"
    code = """
import subprocess, sys, time
from pathlib import Path
subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(60)"],
    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    start_new_session=sys.platform != "win32",
    creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
while not Path(sys.argv[1]).exists():
    time.sleep(.05)
"""

    def launch(folder, env, *_):
        proc = subprocess.Popen(
            [sys.executable, "-I", "-c", code, str(exit_now)],
            cwd=env["HOME"],
            env=env,
            **preview.process_tree.popen_kwargs(),
        )
        server.append(proc)
        return proc

    monkeypatch.setattr(preview, "_start_server", launch)
    monkeypatch.setattr(preview, "_launch_path", lambda *_: "/")
    view.start(repairs, KEY, REVISION)
    children = {}
    try:
        until(view, "ready")
        parent = psutil.Process(server[0].pid)
        deadline = time.monotonic() + 8
        # Keep our own observed identities to release the fixture on failure.
        while time.monotonic() < deadline:
            children = {p.pid: p for p in parent.children(recursive=True)}
            if any("time.sleep(60)" in p.cmdline()[-1] for p in children.values()):
                break
            time.sleep(0.05)
        else:
            pytest.fail("The detached helper did not start")
        time.sleep(1.1)
        exit_now.touch()
        assert until(view, "failed")["stage"] == "ready"
        assert server[0].returncode == 0
        assert not [
            p
            for p in children.values()
            if p.is_running() and p.status() != psutil.STATUS_ZOMBIE
        ]
    finally:
        view.stop(wait=True)
        if server:
            preview.process_tree.kill_tree(server[0], seen=children)


def test_preview_failure_logs_only_the_host_stage(source, monkeypatch, caplog):
    repairs, _ = source

    def fail(folder, env):
        raise RuntimeError("private-build-marker")

    monkeypatch.setattr(preview.visual, "build_ui", fail)
    view = preview.Preview(lambda path: "unused")
    view.start(repairs, KEY, REVISION)
    try:
        assert until(view, "failed")["stage"] == "building"
    finally:
        view.stop(wait=True)
    assert "Repair preview failed during building" in caplog.text
    assert "private-build-marker" not in caplog.text
    assert all(not entry.exc_info for entry in caplog.records)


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
