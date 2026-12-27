"""The tree kills launch System32's taskkill, never one found in the cwd."""

import ast
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from gaia.agents.tools import command_timeouts
from gaia.agents.tools.command_timeouts import terminate_process_tree
from gaia.utils import process_tree
from gaia.utils.process_tree import taskkill_exe


class _FakeProcess:
    pid = 4242

    def kill(self):
        pass

    def wait(self, timeout=None):
        return 0

    def communicate(self, timeout=None):
        return "", ""


def _fake_root(tmp_path, with_exe=True):
    system32 = tmp_path / "Windows" / "System32"
    system32.mkdir(parents=True)
    if with_exe:
        (system32 / "taskkill.exe").write_bytes(b"")
    return tmp_path / "Windows"


def test_taskkill_is_resolved_under_systemroot(tmp_path, monkeypatch):
    root = _fake_root(tmp_path)
    monkeypatch.setenv("SystemRoot", str(root))
    assert taskkill_exe() == os.path.join(str(root), "System32", "taskkill.exe")
    assert os.path.isabs(taskkill_exe())


@pytest.mark.parametrize("root", ["", None])
def test_missing_systemroot_fails_loudly(monkeypatch, root):
    if root is None:
        monkeypatch.delenv("SystemRoot", raising=False)
    else:
        monkeypatch.setenv("SystemRoot", root)
    with pytest.raises(FileNotFoundError, match="SystemRoot"):
        taskkill_exe()


def test_taskkill_in_cwd_is_never_used(tmp_path, monkeypatch):
    """A taskkill.exe planted in the working folder must not be the one run."""
    root = _fake_root(tmp_path, with_exe=False)
    planted = tmp_path / "project"
    planted.mkdir()
    (planted / "taskkill.exe").write_bytes(b"")
    monkeypatch.chdir(planted)
    monkeypatch.setenv("SystemRoot", str(root))
    with pytest.raises(FileNotFoundError, match="System32"):
        taskkill_exe()


def test_tree_kill_passes_absolute_argv0(tmp_path, monkeypatch):
    root = _fake_root(tmp_path)
    monkeypatch.setenv("SystemRoot", str(root))
    monkeypatch.setattr(command_timeouts.os, "name", "nt")
    calls = []

    def _run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(command_timeouts.subprocess, "run", _run)
    terminate_process_tree(_FakeProcess())
    assert calls, "taskkill was never launched"
    argv0 = calls[0][0]
    assert os.path.isabs(argv0)
    assert argv0.lower().endswith(os.path.join("system32", "taskkill.exe").lower())
    assert calls[0][1:] == ["/F", "/T", "/PID", "4242"]


def test_unresolvable_taskkill_logs_and_still_kills_child(monkeypatch, caplog):
    monkeypatch.delenv("SystemRoot", raising=False)
    monkeypatch.setattr(command_timeouts.os, "name", "nt")
    monkeypatch.setattr(
        command_timeouts.subprocess,
        "run",
        lambda *a, **k: pytest.fail("taskkill must not run by bare name"),
    )
    killed = []
    proc = _FakeProcess()
    proc.kill = lambda: killed.append(True)
    with caplog.at_level("WARNING"):
        terminate_process_tree(proc)
    assert killed == [True]
    assert "Could not kill the process tree" in caplog.text


@pytest.mark.skipif(os.name != "nt", reason="taskkill runs only on Windows")
def test_kill_tree_runs_system32_taskkill_not_the_cwd_one(tmp_path, monkeypatch):
    """`gaia -p --attempts` and the eval runner kill trees from the user's folder."""
    planted = tmp_path / "project"
    planted.mkdir()
    (planted / "taskkill.exe").write_bytes(b"")
    monkeypatch.chdir(planted)
    real_run = subprocess.run
    calls = []

    def _run(argv, **kwargs):
        calls.append(argv)
        return real_run(argv, **kwargs)

    monkeypatch.setattr(process_tree.subprocess, "run", _run)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    process_tree.kill_tree(proc)
    assert proc.poll() is not None
    assert calls, "taskkill was never launched"
    assert os.path.isabs(calls[0][0])
    assert os.path.dirname(calls[0][0]).lower().endswith("system32")


def test_kill_tree_without_taskkill_still_kills_the_child(monkeypatch, caplog):
    monkeypatch.delenv("SystemRoot", raising=False)
    monkeypatch.setattr(
        process_tree.subprocess,
        "run",
        lambda *a, **k: pytest.fail("taskkill must not run by bare name"),
    )
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    with caplog.at_level("ERROR"):
        process_tree.kill_tree(proc)
    assert proc.poll() is not None
    if os.name == "nt":
        assert "taskkill unavailable" in caplog.text


_REPO = Path(__file__).resolve().parents[2]
_JS_BARE_LAUNCH = re.compile(
    r"\b(?:spawn|spawnSync|execFile|execFileSync|exec|execSync)\s*\(\s*['\"`]taskkill(?:\.exe)?['\"`\s]",
    re.IGNORECASE,
)


_LAUNCHERS = {
    "run",
    "Popen",
    "call",
    "check_call",
    "check_output",
    "system",
    "popen",
    "create_subprocess_exec",
    "create_subprocess_shell",
}


def _bare_python_launches(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        func = node.func
        name = getattr(func, "attr", None) or getattr(func, "id", None) or ""
        if name not in _LAUNCHERS and not name.startswith("spawn"):
            continue
        first = node.args[0]
        if isinstance(first, (ast.List, ast.Tuple)) and first.elts:
            first = first.elts[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            program = first.value.strip().split(" ")[0].lower()
            if program in ("taskkill", "taskkill.exe"):
                yield node.lineno


def test_no_shipped_python_launches_taskkill_by_bare_name():
    offenders = [
        f"{path.relative_to(_REPO)}:{line}"
        for path in sorted((_REPO / "src" / "gaia").rglob("*.py"))
        if "node_modules" not in path.parts
        for line in _bare_python_launches(path)
    ]
    assert (
        not offenders
    ), "Launch taskkill through gaia.utils.process_tree.taskkill_exe(): " + ", ".join(
        offenders
    )


def test_no_shipped_node_code_launches_taskkill_by_bare_name():
    roots = [
        _REPO / "src" / "gaia" / "apps" / "webui" / "services",
        _REPO / "src" / "gaia" / "apps" / "webui" / "e2e",
        _REPO / "hub" / "agents" / "gaia" / "npm" / "src",
    ]
    offenders = [
        f"{path.relative_to(_REPO)}:{text.count(chr(10), 0, m.start()) + 1}"
        for root in roots
        for path in sorted(root.rglob("*"))
        if path.suffix in {".cjs", ".js", ".ts"} and "node_modules" not in path.parts
        for text in [path.read_text(encoding="utf-8")]
        for m in _JS_BARE_LAUNCH.finditer(text)
    ]
    assert not offenders, "Launch taskkill through taskkillExe(): " + ", ".join(
        offenders
    )


@pytest.mark.parametrize(
    "source, expected",
    [
        ("subprocess.run(['taskkill', '/PID', p])", 1),
        ("subprocess.run(('TASKKILL.EXE', '/PID', p))", 1),
        ("subprocess.Popen('taskkill /F /PID 1', shell=True)", 1),
        ("subprocess.run([taskkill_exe(), '/PID', p])", 0),
        ("os.system('taskkill /F /PID 1')", 1),
        ("asyncio.create_subprocess_exec('taskkill', '/PID', p)", 1),
        ("print('taskkill /PID 1')", 0),
        ("log.info('taskkill failed')", 0),
    ],
)
def test_bare_launch_scan_catches_variants(tmp_path, source, expected):
    probe = tmp_path / "probe.py"
    probe.write_text(source, encoding="utf-8")
    assert len(list(_bare_python_launches(probe))) == expected


@pytest.mark.parametrize(
    "source, hit",
    [
        ('spawnSync("taskkill", ["/PID", p])', True),
        ("execFile('taskkill.exe', args)", True),
        ("spawn(`taskkill`, args)", True),
        ('exec("taskkill /F /PID 1")', True),
        ("spawnSync(taskkillExe(), args)", False),
        ("log(`taskkill /PID ${pid} failed`)", False),
    ],
)
def test_js_scan_catches_variants(source, hit):
    assert bool(_JS_BARE_LAUNCH.search(source)) is hit


def _system32_root(tmp_path, monkeypatch):
    root = _fake_root(tmp_path)
    monkeypatch.setenv("SystemRoot", str(root))
    return os.path.join(str(root), "System32", "taskkill.exe")


def test_ports_terminate_pid_uses_system32(tmp_path, monkeypatch):
    from gaia import ports

    expected = _system32_root(tmp_path, monkeypatch)
    monkeypatch.setattr(ports.sys, "platform", "win32")
    calls = []
    monkeypatch.setattr(ports.subprocess, "run", lambda argv, **kw: calls.append(argv))
    ports.terminate_pid(4242)
    assert calls == [[expected, "/PID", "4242", "/F"]]


def test_stale_sidecar_kill_uses_system32_and_reports_failure(
    tmp_path, monkeypatch, caplog
):
    from gaia.daemon.sidecars import ledger

    expected = _system32_root(tmp_path, monkeypatch)
    monkeypatch.setattr(ledger.os, "name", "nt")
    calls = []
    monkeypatch.setattr(ledger.subprocess, "run", lambda argv, **kw: calls.append(argv))
    ledger._tree_kill(4242)
    assert calls[0][0] == expected

    monkeypatch.delenv("SystemRoot")
    with caplog.at_level("WARNING"):
        ledger._tree_kill(4242)
    assert len(calls) == 1, "taskkill must not run by bare name"
    assert "Could not kill the stale sidecar pid 4242" in caplog.text


def test_kill_hint_names_system32_taskkill(tmp_path, monkeypatch):
    from gaia.daemon.sidecars import install

    expected = _system32_root(tmp_path, monkeypatch)
    monkeypatch.setattr(install.os, "name", "nt")
    assert install.kill_command([1, 2]) == f"{expected} /F /PID 1 /PID 2"
