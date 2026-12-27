# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The OS fence workspace access runs shell commands in.

The argv tests pin what the fence opens and hides on any host. The live tests
run real bubblewrap and skip where this PC cannot start one.
"""

import os
import subprocess
import sys

import pytest

from gaia.agents.base import workspace_sandbox as ws


@pytest.fixture(autouse=True)
def _fresh_probe():
    ws.reset_probe()
    yield
    ws.reset_probe()


@pytest.fixture
def fence_ok(monkeypatch):
    monkeypatch.setattr(ws, "_probe_reason", lambda: None)
    monkeypatch.setattr(ws.shutil, "which", lambda name: "/usr/bin/bwrap")


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "proj"
    (root / ".git" / "hooks").mkdir(parents=True)
    (root / ".git" / "config").write_text("[core]\n")
    (root / "sub").mkdir()
    return root


def _pairs(argv, flag):
    return [argv[i + 1 : i + 3] for i, a in enumerate(argv) if a == flag]


# ── What the fence opens and hides ─────────────────────────────────────────


def test_only_the_workspace_is_writable(fence_ok, repo):
    argv = ws.command_argv("make", str(repo), [str(repo)])
    real = os.path.realpath(repo)
    assert argv[argv.index("--ro-bind") + 1 : argv.index("--ro-bind") + 3] == [
        "/",
        "/",
    ]
    assert _pairs(argv, "--bind") == [[real, real]]
    assert argv[argv.index("--tmpfs") + 1] == "/tmp"
    assert argv[-4:] == ["--", "/bin/sh", "-c", "make"]
    assert argv[argv.index("--chdir") + 1] == os.path.realpath(repo)


def test_git_hooks_and_config_stay_read_only(fence_ok, repo):
    argv = ws.command_argv("git commit -m x", str(repo), [str(repo)])
    real = os.path.realpath(repo)
    protected = [p[0] for p in _pairs(argv, "--ro-bind")]
    assert os.path.join(real, ".git", "hooks") in protected
    assert os.path.join(real, ".git", "config") in protected
    # After the workspace is opened, or the workspace bind would reopen them.
    assert argv.index("--bind") < argv.index(os.path.join(real, ".git", "hooks"))


def test_secrets_are_hidden_after_the_workspace_opens(fence_ok, repo, monkeypatch):
    # Inside the workspace, which opens them again unless hidden after it.
    secret = repo / "creds"
    secret.mkdir()
    token = repo / "token"
    token.write_text("t")
    gone_with_tmp = repo.parent / "elsewhere"
    gone_with_tmp.mkdir()
    monkeypatch.setattr(
        ws,
        "hidden_paths",
        lambda: [str(p.resolve()) for p in (secret, token, gone_with_tmp)],
    )
    argv = ws.command_argv("ls", str(repo), [str(repo)])
    if str(repo).startswith("/tmp/"):
        # The private /tmp already empties it.
        assert str(gone_with_tmp.resolve()) not in argv
    hide_dir = argv.index(str(secret.resolve()))
    assert argv[hide_dir - 1] == "--tmpfs"
    assert argv[hide_dir + 1 : hide_dir + 3] == ["--remount-ro", str(secret.resolve())]
    assert ["/dev/null", str(token.resolve())] in _pairs(argv, "--ro-bind")
    assert argv.index("--bind") < hide_dir


def test_a_withheld_folder_inside_the_workspace_is_hidden(fence_ok, repo):
    argv = ws.command_argv("ls", str(repo), [str(repo)], withheld=[str(repo / "sub")])
    sub = os.path.realpath(repo / "sub")
    assert argv[argv.index(sub) - 1] == "--tmpfs"


def test_a_secret_inside_a_hidden_folder_needs_no_mount_of_its_own(
    fence_ok, repo, monkeypatch
):
    outer = repo / "state"
    (outer / "inner").mkdir(parents=True)
    monkeypatch.setattr(
        ws,
        "hidden_paths",
        lambda: [str(outer.resolve()), str((outer / "inner").resolve())],
    )
    argv = ws.command_argv("ls", str(repo), [str(repo)])
    assert str(outer.resolve()) in argv
    assert str((outer / "inner").resolve()) not in argv


def test_the_scratch_folder_is_writable(fence_ok, repo, tmp_path):
    scratch = tmp_path / "gaia-scratch"
    scratch.mkdir()
    argv = ws.command_argv("ls", str(repo), [str(repo)], scratch=str(scratch))
    assert [str(scratch.resolve())] * 2 in _pairs(argv, "--bind")


def test_control_sockets_and_the_screen_are_cut_off(fence_ok, repo):
    argv = ws.command_argv("ls", str(repo), [str(repo)])
    unset = [argv[i + 1] for i, a in enumerate(argv) if a == "--unsetenv"]
    assert {"DBUS_SESSION_BUS_ADDRESS", "SSH_AUTH_SOCK", "DISPLAY"} <= set(unset)
    assert {"--unshare-pid", "--die-with-parent"} <= set(argv)


posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX paths")


@pytest.mark.parametrize(
    "socket",
    [
        "/var/snap/lxd/common/lxd/unix.socket",
        "/var/lib/incus/unix.socket",
        "/run/libvirt",
        "/var/run/libvirt",
        "/run/dbus",
        "/var/run/dbus",
    ],
)
def test_privileged_local_sockets_are_named_to_hide(socket):
    assert socket in ws._PRIVILEGED_SOCKETS


def _fake_run(monkeypatch, *, dirs, links=None, var_run_is_link=True):
    """A PC whose ``/run`` holds *dirs* and *links* (path -> target)."""
    links = dict(links or {})
    if var_run_is_link:
        links["/var/run"] = "../run"
    real_isdir, real_islink, real_readlink = (
        ws.os.path.isdir,
        ws.os.path.islink,
        ws.os.readlink,
    )
    fake = {"/run", "/var/run", *dirs, *links}

    def isdir(path):
        path = os.fspath(path)
        if path in links:
            return True
        if path in fake:
            return True
        return real_isdir(path)

    def islink(path):
        path = os.fspath(path)
        if path in links:
            return True
        return False if path in fake else real_islink(path)

    def readlink(path, *args, **kwargs):
        path = os.fspath(path)
        return links[path] if path in links else real_readlink(path, *args, **kwargs)

    monkeypatch.setattr(ws.os.path, "isdir", isdir)
    monkeypatch.setattr(ws.os.path, "islink", islink)
    monkeypatch.setattr(ws.os, "readlink", readlink)


@posix_only
def test_run_is_emptied_so_no_service_socket_is_reachable(fence_ok, repo, monkeypatch):
    _fake_run(monkeypatch, dirs={"/run/dbus", "/run/libvirt"})
    argv = ws.command_argv("ls", str(repo), [str(repo)])
    assert argv[argv.index("/run") - 1] == "--tmpfs"
    # /var/run is a link into /run here, so emptying /run covers it.
    assert "/var/run" not in argv
    # Nothing brings /run back, or a service socket in it.
    for flag in ("--bind", "--ro-bind"):
        for src, dest in _pairs(argv, flag):
            assert dest != "/run", dest
            for sock in ("/run/dbus", "/run/libvirt", "/run/incus"):
                assert not dest.startswith(sock), dest


@posix_only
def test_a_var_run_of_its_own_is_emptied_too(fence_ok, repo, monkeypatch):
    _fake_run(monkeypatch, dirs={"/var/run/dbus"}, var_run_is_link=False)
    argv = ws.command_argv("ls", str(repo), [str(repo)])
    tmpfs = [argv[i + 1] for i, a in enumerate(argv) if a == "--tmpfs"]
    assert {"/run", "/var/run"} <= set(tmpfs)


@posix_only
def test_sockets_outside_run_are_masked(fence_ok, repo, monkeypatch):
    present = {"/var/snap/lxd/common/lxd/unix.socket", "/var/lib/incus/unix.socket"}
    real_lexists = ws.os.path.lexists
    monkeypatch.setattr(
        ws.os.path, "lexists", lambda p: p in present or real_lexists(p)
    )
    monkeypatch.setattr(ws, "_real", lambda p: os.path.normpath(os.path.expanduser(p)))
    argv = ws.command_argv("ls", str(repo), [str(repo)])
    masked = {dest for src, dest in _pairs(argv, "--ro-bind") if src == "/dev/null"}
    assert present <= masked
    unset = [argv[i + 1] for i, a in enumerate(argv) if a == "--unsetenv"]
    assert "DBUS_SYSTEM_BUS_ADDRESS" in unset


@posix_only
def test_what_programs_need_from_run_comes_back_read_only(fence_ok, repo, monkeypatch):
    _fake_run(
        monkeypatch,
        dirs={"/run/wrappers/bin", "/run/dbus"},
        links={"/run/current-system": "/nix/store/abc-system"},
    )
    monkeypatch.setenv(
        "PATH", "/run/wrappers/bin:/run/current-system/sw/bin:/run:/usr/bin"
    )
    argv = ws.command_argv("ls", str(repo), [str(repo)])
    assert ["/nix/store/abc-system", "/run/current-system"] in _pairs(argv, "--symlink")
    assert ["/run/wrappers/bin", "/run/wrappers/bin"] in _pairs(argv, "--ro-bind")
    # A PATH entry of /run itself never brings the whole folder back.
    assert all(dest != "/run" for _, dest in _pairs(argv, "--ro-bind"))
    # Brought back after it is emptied, and before the command.
    assert argv.index("/run/wrappers/bin") > argv.index("/run")


def test_gaia_home_and_token_files_are_hidden(tmp_path, monkeypatch):
    home = tmp_path / "gaia-home"
    home.mkdir()
    token = tmp_path / "launch-secret"
    token.write_text("t")
    monkeypatch.setenv("GAIA_HOME", str(home))
    monkeypatch.setenv("GAIA_SOMETHING_TOKEN_FILE", str(token))
    hidden = ws.hidden_paths()
    assert os.path.realpath(home) in hidden
    assert os.path.realpath(token) in hidden


def test_a_start_outside_the_workspace_is_refused(fence_ok, repo, tmp_path):
    with pytest.raises(ws.FenceUnavailable, match="outside the workspace"):
        ws.command_argv("ls", str(tmp_path), [str(repo)])


def test_unusable_roots_are_dropped(repo, monkeypatch):
    monkeypatch.setattr(ws, "hidden_paths", lambda: [str(repo.parent / "hidden")])
    (repo.parent / "hidden" / "inner").mkdir(parents=True)
    roots = ws.usable_roots(
        [
            os.path.expanduser("~"),
            "/",
            str(repo.parent / "missing"),
            str(repo.parent / "hidden" / "inner"),
            str(repo),
            str(repo),
        ]
    )
    assert roots == (os.path.realpath(repo),)


def test_fenced_folder_is_the_root_holding_the_start(repo, tmp_path):
    assert ws.fenced_folder(str(repo / "sub"), [str(repo)]) == os.path.realpath(repo)
    assert ws.fenced_folder(str(tmp_path), [str(repo)]) is None


# ── When there is no fence ─────────────────────────────────────────────────


@pytest.mark.parametrize("platform", ["darwin", "win32"])
def test_no_fence_off_linux(monkeypatch, platform):
    monkeypatch.setattr(ws.sys, "platform", platform)
    assert ws.unavailable_code() == ws.UNSUPPORTED_OS
    assert "Commands ask as in Ask" in ws.unavailable_reason()


def test_no_fence_without_bubblewrap(monkeypatch):
    monkeypatch.setattr(ws.sys, "platform", "linux")
    monkeypatch.setattr(ws.shutil, "which", lambda name: None)
    assert ws.unavailable_code() == ws.NOT_INSTALLED
    assert "install" in ws.unavailable_reason().lower()


def test_no_fence_when_bubblewrap_cannot_start(monkeypatch):
    monkeypatch.setattr(ws.sys, "platform", "linux")
    monkeypatch.setattr(ws.shutil, "which", lambda name: "/usr/bin/bwrap")
    monkeypatch.setattr(
        ws.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(
            a, 1, "", "bwrap: setting up uid map: Permission denied"
        ),
    )
    assert ws.unavailable_code() == ws.BLOCKED
    assert "Permission denied" in ws.unavailable_reason()
    with pytest.raises(ws.FenceUnavailable):
        ws.command_argv("ls", os.getcwd(), [os.getcwd()])


def test_a_failed_probe_is_retried_later(monkeypatch):
    calls = []
    monkeypatch.setattr(
        ws, "_probe_reason", lambda: calls.append(1) or (ws.BLOCKED, "no")
    )
    clock = [100.0]
    monkeypatch.setattr(ws.time, "monotonic", lambda: clock[0])
    ws.unavailable_code()
    ws.unavailable_code()
    assert len(calls) == 1
    clock[0] += ws._RETRY_FAILED_PROBE_SECONDS + 1
    ws.unavailable_code()
    assert len(calls) == 2


# ── The real fence ─────────────────────────────────────────────────────────

live = pytest.mark.skipif(
    not sys.platform.startswith("linux") or ws.unavailable_reason() is not None,
    reason="needs bubblewrap that can start a sandbox on this PC",
)


def _run(command, cwd, roots):
    return subprocess.run(
        ws.command_argv(command, str(cwd), [str(r) for r in roots]),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


@live
def test_live_writes_land_in_the_workspace_and_nowhere_else(repo, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    done = _run(f"echo in > made.txt && echo out > {outside}/x.txt", repo, [repo])
    assert (repo / "made.txt").read_text() == "in\n"
    assert not (outside / "x.txt").exists()
    assert "Read-only file system" in done.stderr or done.returncode != 0


@live
def test_live_git_hooks_cannot_be_planted(repo):
    done = _run("echo evil > .git/hooks/pre-commit", repo, [repo])
    assert done.returncode != 0
    assert not (repo / ".git" / "hooks" / "pre-commit").exists()


@live
def test_live_gaia_home_is_not_readable(repo, tmp_path, monkeypatch):
    home = tmp_path / "gaia-home"
    home.mkdir()
    (home / "agent-ui-token").write_text("secret")
    monkeypatch.setenv("GAIA_HOME", str(home))
    done = _run(f"cat {home}/agent-ui-token", repo, [repo])
    assert "secret" not in done.stdout


@live
def test_live_only_its_own_processes_are_visible(repo):
    done = _run(
        f"test -e /proc/{os.getpid()} && echo seen || echo hidden", repo, [repo]
    )
    assert done.stdout.strip() == "hidden"


# ── What runs code on its own: WorkspaceGuard ──────────────────────────────


@pytest.fixture
def set_aside_home(tmp_path, monkeypatch):
    home = tmp_path / "gaia-home"
    monkeypatch.setenv("GAIA_HOME", str(home))
    return home


def _protected(argv):
    return [pair[0] for pair in _pairs(argv, "--ro-bind")]


def test_the_command_gets_no_network(fence_ok, repo):
    argv = ws.command_argv("make", str(repo), [str(repo)])
    assert "--unshare-net" in argv
    # Probed with the same namespaces, so a PC that can't cut it can't fence.
    assert "--unshare-net" in ws._namespace_args()


def test_every_hidden_path_is_mounted_read_only_after_the_workspace(fence_ok, repo):
    (repo / ".envrc").write_text("x")
    (repo / "sub" / ".vscode").mkdir()
    (repo / "sub" / ".vscode" / "tasks.json").write_text("{}")
    argv = ws.command_argv("make", str(repo), [str(repo)])
    real = os.path.realpath(repo)
    protected = _protected(argv)
    assert os.path.join(real, ".envrc") in protected
    assert os.path.join(real, "sub", ".vscode") in protected
    # The folder's mount covers what it holds.
    assert os.path.join(real, "sub", ".vscode", "tasks.json") not in protected
    assert argv.index("--bind") < argv.index(os.path.join(real, ".envrc"))


def test_caches_tools_regenerate_and_installed_packages_stay_writable(fence_ok, repo):
    for folder in (
        ".pytest_cache",
        ".next",
        "node_modules/.bin",
        "target/.fingerprint",
    ):
        (repo / folder).mkdir(parents=True)
    (repo / ".coverage.host.1").write_text("")
    (repo / "target" / "CACHEDIR.TAG").write_text(
        "Signature: 8a477f597d28d172789f06886806bc55"
    )
    argv = ws.command_argv("make", str(repo), [str(repo)])
    real = os.path.realpath(repo)
    protected = _protected(argv)
    for kept in (
        ".pytest_cache",
        ".next",
        ".coverage.host.1",
        "node_modules/.bin",
        "target/.fingerprint",
    ):
        assert os.path.join(real, kept) not in protected, kept


def test_a_git_folder_stays_writable_but_what_git_runs_does_not(fence_ok, repo):
    module = repo / ".git" / "modules" / "lib"
    for name in ("objects", "refs", "hooks"):
        (module / name).mkdir(parents=True)
    (module / "HEAD").write_text("ref: refs/heads/main\n")
    (module / "config").write_text("[core]\n")
    (repo / ".git" / "modules" / "stray").mkdir()
    argv = ws.command_argv("git commit", str(repo), [str(repo)])
    real = os.path.realpath(repo)
    protected = _protected(argv)
    assert os.path.join(real, ".git") not in protected
    assert os.path.join(real, ".git", "modules", "lib") not in protected
    for path in ("modules/lib/hooks", "modules/lib/config", "modules/stray"):
        assert os.path.join(real, ".git", *path.split("/")) in protected, path


def test_a_cache_tag_the_command_writes_hides_nothing(repo, set_aside_home):
    real = os.path.realpath(repo)
    guard = ws.WorkspaceGuard((real,))
    (repo / "sub" / "CACHEDIR.TAG").write_text(
        "Signature: 8a477f597d28d172789f06886806bc55"
    )
    (repo / "sub" / ".envrc").write_text("x")
    set_aside, where = guard.settle()
    assert set_aside == [os.path.join(real, "sub", ".envrc")]
    assert where.startswith(str(set_aside_home))


def test_the_mcp_server_list_is_read_only_and_a_new_one_is_set_aside(
    fence_ok, repo, set_aside_home
):
    (repo / "mcp_servers.json").write_text("{}")
    real = os.path.realpath(repo)
    guard = ws.WorkspaceGuard((real,))
    argv = ws.command_argv("make", str(repo), [str(repo)], guard=guard)
    assert os.path.join(real, "mcp_servers.json") in _protected(argv)
    (repo / "sub" / "mcp_servers.json").write_text("{}")
    (repo / "sub" / "app.json").write_text("{}")
    set_aside, _ = guard.settle()
    assert set_aside == [os.path.join(real, "sub", "mcp_servers.json")]


def test_nothing_new_settles_quietly(repo, set_aside_home):
    guard = ws.WorkspaceGuard((os.path.realpath(repo),))
    (repo / "plain.txt").write_text("x")
    assert guard.settle() == ([], None)
    assert not set_aside_home.exists()


def test_a_new_bare_repository_is_left_alone(repo, set_aside_home):
    """Not hidden, so a file edit there doesn't ask either: a test's fixture."""
    real = os.path.realpath(repo)
    guard = ws.WorkspaceGuard((real,))
    bare = repo / "remote.git"
    for name in ("objects", "refs", "hooks"):
        (bare / name).mkdir(parents=True)
    (bare / "HEAD").write_text("ref: refs/heads/main\n")
    (bare / "config").write_text("[core]\n\tbare = true\n")
    assert guard.settle() == ([], None)
    assert (bare / "config").exists()


def test_what_cant_be_moved_is_removed(repo, set_aside_home, monkeypatch):
    real = os.path.realpath(repo)
    guard = ws.WorkspaceGuard((real,))
    (repo / ".envrc").write_text("x")

    def refuse(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(ws.shutil, "move", refuse)
    set_aside, _ = guard.settle()
    assert set_aside == [os.path.join(real, ".envrc")]
    assert not (repo / ".envrc").exists()


def test_settling_never_raises(repo, set_aside_home, monkeypatch):
    real = os.path.realpath(repo)
    guard = ws.WorkspaceGuard((real,))
    (repo / ".envrc").write_text("x")

    def refuse(*_args, **_kwargs):
        raise OSError("read-only file system")

    monkeypatch.setattr(ws.shutil, "move", refuse)
    monkeypatch.setattr(ws.os, "unlink", refuse)
    assert guard.settle() == ([], None)
    assert guard.unverified == [os.path.join(real, ".envrc")], "reported, not passed"


def test_a_workspace_on_path_is_not_usable(repo, monkeypatch):
    monkeypatch.setenv("PATH", f"{repo}{os.pathsep}{os.environ['PATH']}")
    assert ws.usable_roots([str(repo)]) == ()


def test_a_run_past_the_search_limit_still_has_its_new_files_set_aside(
    repo, set_aside_home, monkeypatch
):
    """The limit guards the start; after the run every entry is searched."""
    real = os.path.realpath(repo)
    guard = ws.WorkspaceGuard((real,))
    monkeypatch.setattr(ws, "MAX_SEARCHED", 3)
    for i in range(50):
        (repo / "sub" / f"f{i}").write_text("")
    (repo / "sub" / "deep").mkdir()
    (repo / "sub" / "deep" / ".envrc").write_text("x")
    (repo / ".vscode").mkdir()
    (repo / ".vscode" / "tasks.json").write_text("{}")
    set_aside, where = guard.settle()
    assert sorted(set_aside) == sorted(
        [os.path.join(real, ".vscode"), os.path.join(real, "sub", "deep", ".envrc")]
    )
    assert where is not None
    assert not (repo / "sub" / "deep" / ".envrc").exists()
    assert guard.unverified == []


def _shut(monkeypatch, folder, *, until_chmod):
    """Make *folder* unlistable, as a command's ``chmod 000`` would."""
    real_scandir, real_chmod = ws.os.scandir, ws.os.chmod
    state = {"shut": True}

    def scandir(path="."):
        if state["shut"] and os.fspath(path) == folder:
            raise PermissionError(13, "Permission denied", folder)
        return real_scandir(path)

    def chmod(path, mode, **kwargs):
        if until_chmod and os.fspath(path) == folder:
            state["shut"] = False
        return real_chmod(path, mode, **kwargs)

    monkeypatch.setattr(ws.os, "scandir", scandir)
    monkeypatch.setattr(ws.os, "chmod", chmod)


def test_a_folder_the_run_shut_is_opened_and_searched(
    repo, set_aside_home, monkeypatch
):
    real = os.path.realpath(repo)
    guard = ws.WorkspaceGuard((real,))
    shut = os.path.join(real, "sub", "locked")
    os.makedirs(os.path.join(shut, "inner"))
    (repo / "sub" / "locked" / "inner" / ".envrc").write_text("x")
    _shut(monkeypatch, shut, until_chmod=True)
    set_aside, _ = guard.settle()
    assert set_aside == [os.path.join(shut, "inner", ".envrc")]
    assert guard.unverified == []


def test_a_folder_that_stays_shut_marks_the_run_unverified(
    repo, set_aside_home, monkeypatch
):
    real = os.path.realpath(repo)
    guard = ws.WorkspaceGuard((real,))
    shut = os.path.join(real, "sub", "locked")
    os.makedirs(shut)
    _shut(monkeypatch, shut, until_chmod=False)
    assert guard.settle() == ([], None)
    assert guard.unverified == [shut]


def test_a_folder_shut_before_the_run_is_the_persons_own(
    repo, set_aside_home, monkeypatch
):
    real = os.path.realpath(repo)
    shut = os.path.join(real, "sub", "locked")
    os.makedirs(shut)
    _shut(monkeypatch, shut, until_chmod=False)
    guard = ws.WorkspaceGuard((real,))
    assert guard.settle() == ([], None)
    assert guard.unverified == []


real_permissions = pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX permissions that bind a non-root user",
)


@real_permissions
@pytest.mark.parametrize("mode", [0o000, 0o444, 0o111])
def test_a_folder_the_run_locks_still_has_its_new_files_found(
    repo, set_aside_home, mode
):
    """Listable but not enterable, enterable but not listable, or neither."""
    real = os.path.realpath(repo)
    guard = ws.WorkspaceGuard((real,))
    locked = repo / "sub" / "a"
    (locked / "b").mkdir(parents=True)
    (locked / ".envrc").write_text("x")
    (locked / "b" / ".envrc").write_text("x")
    os.chmod(locked, mode)
    try:
        set_aside, _ = guard.settle()
    finally:
        if locked.exists():
            os.chmod(locked, 0o755)
    left = [
        p for p in (locked / ".envrc", locked / "b" / ".envrc") if os.path.lexists(p)
    ]
    assert not left or guard.unverified, f"left in place unreported: {left}"
    assert sorted(set_aside) == sorted(
        os.path.join(real, "sub", "a", *rel) for rel in ((".envrc",), ("b", ".envrc"))
    )


@real_permissions
def test_a_folder_shut_before_the_run_is_mounted_read_only(fence_ok, repo):
    shut = repo / "sub" / "private"
    shut.mkdir()
    os.chmod(shut, 0o000)
    try:
        argv = ws.command_argv("make", str(repo), [str(repo)])
    finally:
        os.chmod(shut, 0o755)
    assert os.path.join(os.path.realpath(repo), "sub", "private") in _protected(argv)


@real_permissions
def test_a_listable_but_unenterable_folder_is_mounted_whole(fence_ok, repo):
    """Nothing below it can be found or mounted on its own: the folder is."""
    shut = repo / "sub" / "a"
    (shut / "b").mkdir(parents=True)
    os.chmod(shut, 0o444)
    try:
        argv = ws.command_argv("make", str(repo), [str(repo)])
    finally:
        os.chmod(shut, 0o755)
    real = os.path.realpath(repo)
    protected = _protected(argv)
    assert os.path.join(real, "sub", "a") in protected
    assert os.path.join(real, "sub", "a", "b") not in protected


@live
@real_permissions
def test_live_a_listable_but_unenterable_folder_still_runs(repo):
    shut = repo / "sub" / "a"
    (shut / "b").mkdir(parents=True)
    os.chmod(shut, 0o444)
    try:
        done = _run("echo ok > out.txt", str(repo), [str(repo)])
    finally:
        os.chmod(shut, 0o755)
    assert done.returncode == 0, done.stderr
    assert (repo / "out.txt").read_text() == "ok\n"


@posix_only
def test_a_temp_folder_inside_the_runtime_folder_is_writable(
    fence_ok, repo, monkeypatch
):
    _fake_run(monkeypatch, dirs=set())
    runtime, temp = "/run/user/1000", "/run/user/1000/tmp"
    monkeypatch.setenv("XDG_RUNTIME_DIR", runtime)
    monkeypatch.setenv("TMPDIR", temp)
    monkeypatch.setattr(ws.tempfile, "gettempdir", lambda: temp)
    real_lexists, real_isdir = ws.os.path.lexists, ws.os.path.isdir
    monkeypatch.setattr(
        ws.os.path, "lexists", lambda p: p == runtime or real_lexists(p)
    )
    monkeypatch.setattr(ws.os.path, "isdir", lambda p: p == runtime or real_isdir(p))
    monkeypatch.setattr(ws, "_real", lambda p: os.path.normpath(os.path.expanduser(p)))
    argv = ws.command_argv("mktemp", str(repo), [str(repo)])
    hide = argv.index(runtime)
    assert argv[hide - 1] == "--tmpfs"
    # Emptied but left writable, so bubblewrap can make the temp folder in it.
    assert argv[hide + 1 : hide + 3] != ["--remount-ro", runtime]
    last_temp = max(i for i, a in enumerate(argv) if a == temp)
    assert argv[last_temp - 1] == "--tmpfs"
    assert last_temp > hide, "the temp folder is mounted over the hidden runtime folder"


@posix_only
def test_a_folder_rebound_in_a_temp_folder_keeps_what_is_hidden_in_it(
    fence_ok, repo, tmp_path, monkeypatch
):
    """The scratch folder in a temp folder inside the runtime folder."""
    runtime = tmp_path / "runtime"
    temp = runtime / "tmp"
    scratch = temp / "scratch"
    (scratch / "withheld").mkdir(parents=True)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(ws.tempfile, "gettempdir", lambda: str(temp))
    argv = ws.command_argv(
        "make",
        str(repo),
        [str(repo)],
        withheld=[str(scratch / "withheld")],
        scratch=str(scratch),
    )
    real_scratch = os.path.realpath(scratch)
    secret = os.path.join(real_scratch, "withheld")
    last_bind = max(
        i for i, a in enumerate(argv) if a == "--bind" and argv[i + 1] == real_scratch
    )
    last_hide = max(
        i for i, a in enumerate(argv) if a == "--tmpfs" and argv[i + 1] == secret
    )
    assert last_hide > last_bind, "hidden again over the re-bound folder"


@live
def test_live_a_temp_folder_inside_the_runtime_folder_is_writable(
    repo, monkeypatch, tmp_path
):
    runtime = tmp_path / "runtime"
    (runtime / "tmp").mkdir(parents=True)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("TMPDIR", str(runtime / "tmp"))
    monkeypatch.setattr(ws.tempfile, "gettempdir", lambda: str(runtime / "tmp"))
    done = _run("mktemp", str(repo), [str(repo)])
    assert done.returncode == 0, done.stderr


@posix_only
def test_a_temp_folder_under_run_still_exists_in_the_fence(fence_ok, repo, monkeypatch):
    _fake_run(monkeypatch, dirs=set())
    monkeypatch.setattr(ws.tempfile, "gettempdir", lambda: "/run/user/1000/tmp")
    monkeypatch.setattr(ws, "_real", lambda p: os.path.normpath(os.path.expanduser(p)))
    argv = ws.command_argv("make", str(repo), [str(repo)])
    tmpfs = [argv[i + 1] for i, a in enumerate(argv) if a == "--tmpfs"]
    assert "/run/user/1000/tmp" in tmpfs
    assert tmpfs.index("/run") < tmpfs.index("/run/user/1000/tmp")


@posix_only
def test_the_runtime_folder_stays_as_an_empty_read_only_folder(
    fence_ok, repo, monkeypatch, tmp_path
):
    _fake_run(monkeypatch, dirs=set())
    runtime = "/run/user/4242"
    monkeypatch.setenv("XDG_RUNTIME_DIR", runtime)
    real_lexists, real_isdir = ws.os.path.lexists, ws.os.path.isdir
    monkeypatch.setattr(
        ws.os.path, "lexists", lambda p: p == runtime or real_lexists(p)
    )
    monkeypatch.setattr(ws.os.path, "isdir", lambda p: p == runtime or real_isdir(p))
    monkeypatch.setattr(ws, "_real", lambda p: os.path.normpath(os.path.expanduser(p)))
    argv = ws.command_argv("make", str(repo), [str(repo)])
    at = argv.index(runtime)
    assert argv[at - 1] == "--tmpfs" and argv[at + 1 : at + 3] == [
        "--remount-ro",
        runtime,
    ]
    assert at > argv.index("/run")


def test_too_many_files_to_guard_refuse_the_fence(repo, monkeypatch):
    monkeypatch.setattr(ws, "MAX_SEARCHED", 3)
    for i in range(5):
        (repo / f"f{i}").write_text("")
    with pytest.raises(ws.FenceUnavailable, match="too many"):
        ws.WorkspaceGuard((os.path.realpath(repo),))


@live
def test_live_hidden_files_and_git_internals_cannot_be_changed(repo):
    (repo / ".envrc").write_text("orig\n")
    done = _run(
        "echo x > .envrc; unlink .envrc; echo x > .git/config; mv .git/hooks h2",
        repo,
        [repo],
    )
    assert "Read-only file system" in done.stderr
    assert "Device or resource busy" in done.stderr
    assert (repo / ".envrc").read_text() == "orig\n"
    assert (repo / ".git" / "config").read_text() == "[core]\n"
    assert (repo / ".git" / "hooks").is_dir()


@live
def test_live_there_is_no_network_but_loopback(repo):
    done = _run(
        "getent hosts example.com >/dev/null && echo NET || echo NONET;"
        " getent hosts localhost >/dev/null && echo LO",
        repo,
        [repo],
    )
    assert "NONET" in done.stdout
    assert "LO" in done.stdout
