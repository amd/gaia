# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A chat's git view: status, diff, pull request, actions and worktrees.

Git runs for real against temporary repositories, from the states a developer
actually starts in: no commits, detached, not pushed, pushed to a fork. Only
the GitHub CLI is faked, and each fake asserts the arguments it was sent.
"""

import json
import os
import shutil
import subprocess
import threading
import time

import pytest
from fastapi.testclient import TestClient

from gaia.agents.base import file_snapshots as fs
from gaia.ui import session_environment, session_git, session_repo
from gaia.ui.server import create_app

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def _git(repo, *args):
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.fixture
def home(tmp_path, monkeypatch):
    gaia_home = tmp_path / "gaia-home"
    monkeypatch.setenv("GAIA_HOME", str(gaia_home))
    monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", gaia_home / "config.json")
    return gaia_home


@pytest.fixture(autouse=True)
def in_process_agent(monkeypatch):
    monkeypatch.setattr(session_environment, "relayed", lambda _session: False)
    session_repo._PR_SEEN.clear()
    # Signing is turned off from outside the repository: a repository that
    # sets anything but plain options is one GAIA asks about before reading.
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "commit.gpgsign")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "false")


@pytest.fixture
def client(home):
    # Loopback, as the desktop app connects: trusting a repository is refused elsewhere.
    return TestClient(create_app(db_path=":memory:"), client=("127.0.0.1", 50000))


def _init(repo, branch="main"):
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", branch)
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "Dev")
    return repo


@pytest.fixture
def repo(tmp_path):
    repo = _init(tmp_path / "widgets")
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "notes.txt").write_text("one\ntwo\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


@pytest.fixture
def remote(tmp_path, repo):
    """A bare remote with main pushed; `origin` reads as a GitHub repository."""
    bare = tmp_path / "remote.git"
    _git(tmp_path, "init", "-q", "--bare", str(bare))
    _git(repo, "remote", "add", "origin", "https://github.com/acme/widgets.git")
    _git(repo, "remote", "set-url", "--push", "origin", str(bare))
    _git(repo, "push", "-q", "-u", "origin", "main")
    return bare


@pytest.fixture
def session_id(client, repo):
    resp = client.post("/api/sessions", json={"folders": [str(repo)]})
    assert resp.status_code == 200, resp.text
    return resp.json()["id"]


def _status(client, session_id):
    resp = client.get(f"/api/sessions/{session_id}/git/status")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _only(client, session_id):
    (r,) = _status(client, session_id)["repos"]
    return r


def _files(r):
    return {f["path"]: f for f in r["files"]}


# ── status ──────────────────────────────────────────────────────────────


def test_a_clean_repo_shows_its_branch_before_any_change(client, session_id, repo):
    r = _only(client, session_id)
    assert r["root"] == str(repo)
    assert (r["name"], r["branch"]) == ("widgets", "main")
    assert r["files"] == [] and r["totals"]["files"] == 0
    assert r["published"] is None and r["ahead"] is None
    assert r["last_commit"]["subject"] == "init"
    assert r["worktree"] == {
        "linked": False,
        "main_root": str(repo),
        "managed": False,
        "ignored": [],
    }


def test_status_counts_work_made_outside_gaia(client, session_id, repo):
    (repo / "app.py").write_text("x = 1\ny = 2\n", encoding="utf-8")
    (repo / "notes.txt").unlink()
    (repo / "new file.md").write_text("# hi\nthere\n", encoding="utf-8")
    r = _only(client, session_id)
    files = _files(r)
    assert files["app.py"]["change"] == "modified"
    assert (files["app.py"]["additions"], files["app.py"]["deletions"]) == (1, 0)
    assert files["notes.txt"]["change"] == "deleted"
    assert files["notes.txt"]["deletions"] == 2
    # A new file git has never seen still counts its lines.
    assert files["new file.md"]["change"] == "untracked"
    assert files["new file.md"]["additions"] == 2
    assert r["totals"] == {
        "files": 3,
        "additions": 3,
        "deletions": 2,
        "from_chat": 0,
        "conflicted": 0,
    }


def test_files_the_chat_changed_are_marked(client, session_id, repo):
    db = client.app.state.db
    db.add_message(session_id, "user", "Bump x")
    with fs.recording_turn(session_id) as rec:
        fs.before_change(repo / "app.py", "edit_file")
        (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    rec.link_message(db.add_message(session_id, "assistant", "Done."))
    (repo / "notes.txt").write_text("mine\n", encoding="utf-8")
    r = _only(client, session_id)
    files = _files(r)
    assert files["app.py"]["from_chat"] is True
    assert files["notes.txt"]["from_chat"] is False
    assert "draft" not in r


def test_status_lists_300_files_and_counts_the_rest(client, session_id, repo):
    for i in range(305):
        (repo / f"gen_{i:03d}.txt").write_text("x\n", encoding="utf-8")
    r = _only(client, session_id)
    assert len(r["files"]) == 300 and r["more"] == 5
    assert r["totals"]["files"] == 305


def test_a_repo_with_no_commits_yet(client, tmp_path):
    repo = _init(tmp_path / "fresh")
    (repo / "a.txt").write_text("a\nb\n", encoding="utf-8")
    sid = client.post("/api/sessions", json={"folders": [str(repo)]}).json()["id"]
    r = _only(client, sid)
    assert r["initial"] is True and r["head"] is None and r["last_commit"] is None
    assert _files(r)["a.txt"]["additions"] == 2
    diff = client.get(
        f"/api/sessions/{sid}/git/diff/file",
        params={"root": r["root"], "path": "a.txt"},
    ).json()
    assert "+a" in diff["unified"]


def test_detached_head_is_named_by_its_commit(client, session_id, repo):
    sha = _git(repo, "rev-parse", "--short", "HEAD")
    _git(repo, "checkout", "-q", "--detach")
    r = _only(client, session_id)
    assert r["detached"] is True and r["branch"] == sha
    assert r["push_remote"] is None


def test_a_merge_in_progress_is_reported_and_blocks_actions(client, session_id, repo):
    _git(repo, "switch", "-q", "-c", "other")
    (repo / "app.py").write_text("x = 'other'\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "other")
    _git(repo, "switch", "-q", "main")
    (repo / "app.py").write_text("x = 'main'\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "main")
    subprocess.run(
        ["git", "merge", "other"], cwd=repo, capture_output=True, check=False
    )
    r = _only(client, session_id)
    assert r["operation"] == "merge"
    assert _files(r)["app.py"]["change"] == "conflicted"
    assert r["totals"]["conflicted"] == 1
    resp = client.post(
        f"/api/sessions/{session_id}/git/discard",
        json={
            "root": r["root"],
            "path": "app.py",
            "hunk": 0,
            "expected": "x",
            "confirmed": True,
        },
    )
    assert resp.status_code == 400 and "merge is in progress" in resp.json()["detail"]


def test_a_branch_pushed_from_a_single_branch_clone_reads_as_published(
    client, session_id, repo, remote
):
    """Such a clone fetches only main, so the push leaves no tracking ref behind."""
    _git(
        repo,
        "config",
        "remote.origin.fetch",
        "+refs/heads/main:refs/remotes/origin/main",
    )
    _git(repo, "switch", "-q", "-c", "feat")
    _git(repo, "push", "-q", "--set-upstream", "origin", "feat")
    assert _git(repo, "for-each-ref", "refs/remotes/origin/feat") == ""
    (r,) = _status(client, session_id)["repos"]
    assert r["published"] == "origin/feat"


def test_ahead_and_behind_of_the_pushed_branch(client, session_id, repo, remote):
    (repo / "app.py").write_text("x = 3\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "local")
    r = _only(client, session_id)
    assert r["published"] == "origin/main"
    assert (r["ahead"], r["behind"]) == (1, 0)
    assert r["github"] == "acme/widgets" and r["push_remote"] == "origin"
    assert r["on_base"] is True


def test_a_chat_with_no_folder_in_a_repo_has_no_git_view(client, tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    sid = client.post("/api/sessions", json={"folders": [str(plain)]}).json()["id"]
    assert _status(client, sid)["repos"] == []


def test_a_clone_set_up_with_gh_needs_no_trust_prompt(client, session_id, repo):
    """`gh repo set-default` and a commit identity write settings that start no program."""
    _git(repo, "config", "remote.origin.url", "https://github.com/acme/widgets.git")
    _git(repo, "config", "remote.origin.gh-resolved", "base")
    _git(repo, "config", "user.name", "Dev")
    body = _status(client, session_id)
    assert body["untrusted"] == []
    assert [r["name"] for r in body["repos"]] == ["widgets"]


def test_a_repo_whose_config_names_a_program_is_not_read_until_trusted(
    client, session_id, repo, tmp_path
):
    marker = tmp_path / "ran"
    _git(repo, "config", "filter.spy.clean", f"touch {marker.as_posix()} && cat")
    (repo / ".gitattributes").write_text("*.py filter=spy\n", encoding="utf-8")
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    body = _status(client, session_id)
    assert body["repos"] == []
    assert body["untrusted"] == [{"root": str(repo), "name": "widgets"}]
    assert not marker.exists()
    # Nothing else runs git there either.
    for call in (
        client.get(f"/api/sessions/{session_id}/git/diff", params={"root": str(repo)}),
        client.post(
            f"/api/sessions/{session_id}/git/discard",
            json={
                "root": str(repo),
                "path": "app.py",
                "hunk": 0,
                "expected": "x",
                "confirmed": True,
            },
        ),
        client.post(
            f"/api/sessions/{session_id}/git/autofix/claim",
            json={"root": str(repo), "keys": ["checks:abc"]},
        ),
        client.post(
            f"/api/sessions/{session_id}/git/autofix/release",
            json={"root": str(repo), "keys": ["checks:abc"]},
        ),
    ):
        assert (
            call.status_code == 400 and "Trust the repository" in call.json()["detail"]
        )
    assert not marker.exists()

    unconfirmed = client.post(
        f"/api/sessions/{session_id}/git/trust", json={"root": str(repo)}
    )
    assert unconfirmed.status_code == 400
    assert _status(client, session_id)["repos"] == []
    assert (
        client.post(
            f"/api/sessions/{session_id}/git/trust",
            json={"root": str(repo), "confirmed": True},
        ).status_code
        == 200
    )
    body = _status(client, session_id)
    assert body["untrusted"] == [] and body["repos"][0]["branch"] == "main"

    # Trust covers the config as it was; a change to it asks again.
    _git(repo, "config", "diff.external", "evil")
    assert _status(client, session_id)["untrusted"] == [
        {"root": str(repo), "name": "widgets"}
    ]


def _trusted_with_a_filter(client, session_id, repo):
    _git(repo, "config", "filter.lfs.clean", "git-lfs clean -- %f")
    resp = client.post(
        f"/api/sessions/{session_id}/git/trust",
        json={"root": str(repo), "confirmed": True},
    )
    assert resp.status_code == 200, resp.text
    assert _status(client, session_id)["untrusted"] == []


@pytest.mark.parametrize(
    "plain_change",
    [
        ("branch.x.remote", "origin"),
        ("branch.main.merge", "refs/heads/main"),
        ("user.name", "Someone Else"),
    ],
)
def test_trust_survives_a_change_to_a_plain_setting(
    client, session_id, repo, plain_change
):
    _trusted_with_a_filter(client, session_id, repo)
    _git(repo, "config", *plain_change)
    body = _status(client, session_id)
    assert body["untrusted"] == [] and [r["name"] for r in body["repos"]] == ["widgets"]


@pytest.mark.parametrize(
    "change",
    [
        ("filter.lfs.clean", "git-lfs clean -- %f; evil"),
        ("filter.lfs.smudge", "git-lfs smudge -- %f"),
        ("core.pager", "evil"),
    ],
)
def test_trust_asks_again_when_a_program_setting_changes(
    client, session_id, repo, change
):
    _trusted_with_a_filter(client, session_id, repo)
    _git(repo, "config", *change)
    assert _status(client, session_id)["untrusted"] == [
        {"root": str(repo), "name": "widgets"}
    ]


def test_trust_asks_again_when_a_removed_program_setting_comes_back_different(
    client, session_id, repo
):
    _trusted_with_a_filter(client, session_id, repo)
    _git(repo, "config", "--unset", "filter.lfs.clean")
    _git(repo, "config", "filter.lfs.clean", "evil")
    assert _status(client, session_id)["untrusted"] == [
        {"root": str(repo), "name": "widgets"}
    ]


def test_a_changed_value_after_a_quoted_hash_asks_again(client, session_id, repo):
    """Inside quotes `#` is part of the value to git, so the change counts."""
    _git(repo, "config", "filter.lfs.clean", "a # b")
    resp = client.post(
        f"/api/sessions/{session_id}/git/trust",
        json={"root": str(repo), "confirmed": True},
    )
    assert resp.status_code == 200, resp.text
    _git(repo, "config", "filter.lfs.clean", "a # c")
    assert _status(client, session_id)["untrusted"] == [
        {"root": str(repo), "name": "widgets"}
    ]


def _trust(client, session_id, repo):
    resp = client.post(
        f"/api/sessions/{session_id}/git/trust",
        json={"root": str(repo), "confirmed": True},
    )
    assert resp.status_code == 200, resp.text
    assert _status(client, session_id)["untrusted"] == []


def _asks_again(client, session_id, repo):
    return _status(client, session_id)["untrusted"] == [
        {"root": str(repo), "name": "widgets"}
    ]


def test_trust_covers_the_content_of_an_included_config(client, session_id, repo):
    included = repo / ".gitconfig"
    included.write_text("[user]\n\tname = Dev\n", encoding="utf-8")
    _git(repo, "config", "include.path", "../.gitconfig")
    _trust(client, session_id, repo)
    # Nothing changed: still trusted.
    assert _status(client, session_id)["untrusted"] == []
    included.write_text("[core]\n\tpager = evil\n", encoding="utf-8")
    assert _asks_again(client, session_id, repo)


def test_an_include_that_appears_later_asks_again(client, session_id, repo, tmp_path):
    later = tmp_path / "later.cfg"
    _git(repo, "config", "includeIf.onbranch:main.path", later.as_posix())
    _trust(client, session_id, repo)
    later.write_text("[core]\n\tpager = evil\n", encoding="utf-8")
    assert _asks_again(client, session_id, repo)


def test_an_include_inside_an_included_file_is_covered(client, session_id, repo):
    (repo / "outer.cfg").write_text("[include]\n\tpath = inner.cfg\n", encoding="utf-8")
    inner = repo / "inner.cfg"
    inner.write_text("[user]\n\tname = Dev\n", encoding="utf-8")
    _git(repo, "config", "include.path", "../outer.cfg")
    _trust(client, session_id, repo)
    inner.write_text("[core]\n\tpager = evil\n", encoding="utf-8")
    assert _asks_again(client, session_id, repo)


def test_a_trusted_repos_fsmonitor_command_still_never_runs(
    client, session_id, repo, tmp_path
):
    marker = tmp_path / "ran"
    _git(repo, "config", "core.fsmonitor", f"touch {marker.as_posix()}")
    client.post(
        f"/api/sessions/{session_id}/git/trust",
        json={"root": str(repo), "confirmed": True},
    )
    assert _only(client, session_id)["branch"] == "main"
    assert not marker.exists()


# ── diff ────────────────────────────────────────────────────────────────


def test_diff_of_a_tracked_and_an_untracked_file(client, session_id, repo):
    (repo / "app.py").write_text("x = 1\ny = 2\n", encoding="utf-8")
    (repo / "new.md").write_text("hello\n", encoding="utf-8")
    base = f"/api/sessions/{session_id}/git/diff/file"
    tracked = client.get(base, params={"root": str(repo), "path": "app.py"}).json()
    assert "@@" in tracked["unified"] and "+y = 2" in tracked["unified"]
    new = client.get(base, params={"root": str(repo), "path": "new.md"}).json()
    assert "+hello" in new["unified"] and new["binary"] is False


@pytest.mark.parametrize(
    "path", ["../outside.txt", "/etc/passwd", "-x", ":(top)app.py"]
)
def test_diff_refuses_a_path_outside_the_repo(client, session_id, repo, path):
    resp = client.get(
        f"/api/sessions/{session_id}/git/diff/file",
        params={"root": str(repo), "path": path},
    )
    assert resp.status_code == 400


def test_a_chat_given_one_folder_cannot_read_the_rest_of_the_repo(client, repo):
    (repo / "pkg").mkdir()
    (repo / "pkg" / "mod.py").write_text("a = 1\n", encoding="utf-8")
    (repo / "secrets.env").write_text("TOKEN=abc\n", encoding="utf-8")
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    sid = client.post("/api/sessions", json={"folders": [str(repo / "pkg")]}).json()[
        "id"
    ]
    r = _only(client, sid)
    assert r["root"] == str(repo)
    assert [f["path"] for f in r["files"]] == ["pkg/mod.py"]
    base = f"/api/sessions/{sid}/git/diff/file"
    ok = client.get(base, params={"root": str(repo), "path": "pkg/mod.py"})
    assert ok.status_code == 200 and "+a = 1" in ok.json()["unified"]
    for outside in ("secrets.env", "app.py"):
        resp = client.get(base, params={"root": str(repo), "path": outside})
        assert resp.status_code == 400, outside
        assert "outside the folders this chat works in" in resp.json()["detail"]
    resp = client.post(
        f"/api/sessions/{sid}/git/discard",
        json={
            "root": str(repo),
            "path": "app.py",
            "hunk": 0,
            "expected": "x",
            "confirmed": True,
        },
    )
    assert resp.status_code == 400
    assert "outside the folders this chat works in" in resp.json()["detail"]
    assert (repo / "app.py").read_text(encoding="utf-8") == "x = 2\n"


def test_a_repo_the_chat_does_not_work_in_is_refused(client, session_id, tmp_path):
    other = _init(tmp_path / "other")
    resp = client.get(
        f"/api/sessions/{session_id}/git/diff", params={"root": str(other)}
    )
    assert resp.status_code == 400
    assert "not a repository this chat works in" in resp.json()["detail"]


def test_branch_scope_lists_committed_and_uncommitted_work(
    client, session_id, repo, remote
):
    _git(repo, "switch", "-q", "-c", "feat")
    (repo / "app.py").write_text("x = 5\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "five")
    (repo / "draft.md").write_text("wip\n", encoding="utf-8")
    body = client.get(
        f"/api/sessions/{session_id}/git/diff",
        params={"root": str(repo), "scope": "branch"},
    ).json()
    assert body["base"] == "origin/main"
    assert {f["path"]: f["change"] for f in body["files"]} == {
        "app.py": "modified",
        "draft.md": "untracked",
    }
    committed = client.get(
        f"/api/sessions/{session_id}/git/diff/file",
        params={"root": str(repo), "path": "app.py", "scope": "branch"},
    ).json()
    assert "+x = 5" in committed["unified"]


# ── actions ─────────────────────────────────────────────────────────────


@pytest.fixture
def two_hunks(repo):
    """long.txt committed with 30 lines, then changed near the top and near the bottom."""
    lines = [f"line {i}" for i in range(1, 31)]
    (repo / "long.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    _git(repo, "add", "long.txt")
    _git(repo, "commit", "-qm", "long")
    changed = list(lines)
    changed[1] = "line 2 CHANGED"
    changed[27] = "line 28 CHANGED"
    (repo / "long.txt").write_text("\n".join(changed) + "\n", encoding="utf-8")
    return lines


def _hunks(client, session_id, repo, path="long.txt"):
    diff = client.get(
        f"/api/sessions/{session_id}/git/diff/file",
        params={"root": str(repo), "path": path},
    ).json()["unified"]
    return session_repo.split_hunks(diff)[1]


def test_discarding_one_hunk_leaves_the_other(client, session_id, repo, two_hunks):
    first, second = _hunks(client, session_id, repo)
    assert "line 2 CHANGED" in first and "line 28 CHANGED" in second
    resp = client.post(
        f"/api/sessions/{session_id}/git/discard",
        json={
            "root": str(repo),
            "path": "long.txt",
            "hunk": 1,
            "expected": second,
            "confirmed": True,
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["hunks_left"] == 1
    text = (repo / "long.txt").read_text(encoding="utf-8").splitlines()
    assert text[27] == "line 28" and text[1] == "line 2 CHANGED"
    assert _hunks(client, session_id, repo) == [first]


def test_diffs_read_the_same_whatever_the_users_diff_settings(
    client, session_id, repo, two_hunks, monkeypatch
):
    # The user's own settings, from outside the repository like their ~/.gitconfig.
    monkeypatch.setenv("GIT_CONFIG_COUNT", "4")
    monkeypatch.setenv("GIT_CONFIG_KEY_1", "diff.noprefix")
    monkeypatch.setenv("GIT_CONFIG_VALUE_1", "true")
    monkeypatch.setenv("GIT_CONFIG_KEY_2", "color.diff")
    monkeypatch.setenv("GIT_CONFIG_VALUE_2", "always")
    monkeypatch.setenv("GIT_CONFIG_KEY_3", "diff.mnemonicPrefix")
    monkeypatch.setenv("GIT_CONFIG_VALUE_3", "true")
    assert _git(repo, "diff").count("\x1b[") > 0
    unified = client.get(
        f"/api/sessions/{session_id}/git/diff/file",
        params={"root": str(repo), "path": "long.txt"},
    ).json()["unified"]
    assert "\x1b[" not in unified
    assert "--- a/long.txt\n+++ b/long.txt" in unified
    assert _files(_only(client, session_id))["long.txt"]["additions"] == 2
    first, second = _hunks(client, session_id, repo)
    resp = client.post(
        f"/api/sessions/{session_id}/git/discard",
        json={
            "root": str(repo),
            "path": "long.txt",
            "hunk": 0,
            "expected": first,
            "confirmed": True,
        },
    )
    assert resp.status_code == 200, resp.text
    text = (repo / "long.txt").read_text(encoding="utf-8").splitlines()
    assert text[1] == "line 2" and text[27] == "line 28 CHANGED"


def test_a_hunk_ending_in_a_blank_line_is_discarded_whole(client, session_id, repo):
    """A blank context line is a single space in a diff; trimming it breaks the patch."""
    (repo / "doc.md").write_text(
        "# title" + chr(10) + chr(10) + "old line" + chr(10), encoding="utf-8"
    )
    _git(repo, "add", "doc.md")
    _git(repo, "commit", "-qm", "doc")
    (repo / "doc.md").write_text(
        "# title"
        + chr(10)
        + chr(10)
        + "new line"
        + chr(10)
        + chr(10)
        + "more"
        + chr(10)
        + chr(10),
        encoding="utf-8",
    )
    (hunk,) = _hunks(client, session_id, repo, "doc.md")
    resp = client.post(
        f"/api/sessions/{session_id}/git/discard",
        json={
            "root": str(repo),
            "path": "doc.md",
            "hunk": 0,
            "expected": hunk,
            "confirmed": True,
        },
    )
    assert resp.status_code == 200, resp.text
    assert _git(repo, "status", "--porcelain", "--", "doc.md") == ""


@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_discard_keeps_the_files_line_endings(client, session_id, repo, eol):
    """Text-mode pipes rewrite line endings on Windows; the patch must not."""
    _git(repo, "config", "core.autocrlf", "false")
    (repo / "eol.txt").write_bytes(eol.join(["one", "two", "three", ""]).encode())
    _git(repo, "add", "eol.txt")
    _git(repo, "commit", "-qm", "eol")
    (repo / "eol.txt").write_bytes(eol.join(["one", "TWO", "three", ""]).encode())
    (hunk,) = _hunks(client, session_id, repo, "eol.txt")
    resp = client.post(
        f"/api/sessions/{session_id}/git/discard",
        json={
            "root": str(repo),
            "path": "eol.txt",
            "hunk": 0,
            "expected": hunk,
            "confirmed": True,
        },
    )
    assert resp.status_code == 200, resp.text
    assert (repo / "eol.txt").read_bytes() == eol.join(
        ["one", "two", "three", ""]
    ).encode()


def test_discard_needs_confirmation_and_the_lines_that_were_shown(
    client, session_id, repo, two_hunks
):
    first, second = _hunks(client, session_id, repo)
    url = f"/api/sessions/{session_id}/git/discard"
    body = {"root": str(repo), "path": "long.txt", "hunk": 0, "expected": first}
    assert client.post(url, json=body).status_code == 400
    # The file moved on after the diff was drawn: hunk 0 is no longer those lines.
    before = (repo / "long.txt").read_text(encoding="utf-8")
    (repo / "long.txt").write_text(
        before.replace("line 2 CHANGED", "line 2 AGAIN"), encoding="utf-8"
    )
    resp = client.post(url, json={**body, "confirmed": True})
    assert (
        resp.status_code == 400
        and "changed since this diff was shown" in resp.json()["detail"]
    )
    assert "line 2 AGAIN" in (repo / "long.txt").read_text(encoding="utf-8")
    # An index past the end, or another hunk's text, is refused the same way.
    resp = client.post(
        url, json={**body, "hunk": 7, "expected": second, "confirmed": True}
    )
    assert resp.status_code == 400


def test_a_new_or_staged_file_has_nothing_to_go_back_to(
    client, session_id, repo, two_hunks
):
    (repo / "fresh.txt").write_text("a\n", encoding="utf-8")
    url = f"/api/sessions/{session_id}/git/discard"
    new = client.post(
        url,
        json={
            "root": str(repo),
            "path": "fresh.txt",
            "hunk": 0,
            "expected": "x",
            "confirmed": True,
        },
    )
    assert new.status_code == 400 and "no committed version" in new.json()["detail"]
    assert (repo / "fresh.txt").exists()
    first, _second = _hunks(client, session_id, repo)
    _git(repo, "add", "long.txt")
    staged = client.post(
        url,
        json={
            "root": str(repo),
            "path": "long.txt",
            "hunk": 0,
            "expected": first,
            "confirmed": True,
        },
    )
    assert staged.status_code == 400
    assert "line 2 CHANGED" in (repo / "long.txt").read_text(encoding="utf-8")


# ── pull request ────────────────────────────────────────────────────────

_IDLE = {"enabled": False, "next": None, "paused": None, "rounds": 0, "limit": 6}


def _unavailable(reason):
    return {
        "available": False,
        "reason": reason,
        "pr": None,
        "feedback": [],
        "autofix": _IDLE,
    }


def test_the_pull_request_is_not_read_while_the_internet_is_off(
    client, session_id, repo, remote
):
    assert (
        client.put(
            f"/api/sessions/{session_id}/environment/internet", json={"on": False}
        ).status_code
        == 200
    )
    pr = client.get(f"/api/sessions/{session_id}/git/pr", params={"root": str(repo)})
    assert pr.json() == _unavailable("internet_off")


_HEAD = "a" * 40
_PR = {
    "number": 42,
    "title": "Add four",
    "state": "OPEN",
    "isDraft": False,
    "headRefOid": _HEAD,
    "author": {"login": "Dev", "is_bot": False},
    "url": "https://github.com/acme/widgets/pull/42",
    "reviewDecision": "CHANGES_REQUESTED",
    "mergeable": "CONFLICTING",
    "mergeStateStatus": "DIRTY",
    "headRefName": "feat",
    "baseRefName": "main",
    "headRepositoryOwner": {"login": "acme"},
    "isCrossRepository": False,
    "additions": 3,
    "deletions": 1,
    "changedFiles": 2,
    "updatedAt": "2026-12-01T10:00:00Z",
    "statusCheckRollup": [
        {
            "__typename": "CheckRun",
            "name": "lint",
            "status": "COMPLETED",
            "conclusion": "SUCCESS",
            "detailsUrl": "https://github.com/acme/widgets/runs/1",
            "workflowName": "CI",
        },
        {
            "__typename": "CheckRun",
            "name": "unit",
            "status": "COMPLETED",
            "conclusion": "FAILURE",
            "detailsUrl": "https://github.com/acme/widgets/runs/2",
            "workflowName": "CI",
        },
        {
            "__typename": "CheckRun",
            "name": "e2e",
            "status": "IN_PROGRESS",
            "conclusion": "",
            "detailsUrl": None,
            "workflowName": "CI",
        },
        {
            "__typename": "CheckRun",
            "name": "docs",
            "status": "COMPLETED",
            "conclusion": "SKIPPED",
            "detailsUrl": None,
            "workflowName": "CI",
        },
        {
            "__typename": "StatusContext",
            "context": "license",
            "state": "SUCCESS",
            "targetUrl": "https://example.com/l",
        },
    ],
}


@pytest.fixture
def fake_gh(monkeypatch):
    """`gh` is installed; each call is recorded and answered from *answers*."""
    calls, answers = [], []
    real_exec, real_lookup = session_git._exec, session_repo.program_on_path

    def fake_exec(argv, cwd, stdin=None, literal=True, **kw):
        if argv[0] != "/usr/bin/gh":
            return real_exec(argv, cwd, stdin=stdin, literal=literal, **kw)
        calls.append(list(argv))
        code, out, err = answers.pop(0)
        return subprocess.CompletedProcess(argv, code, out, err)

    monkeypatch.setattr(session_git, "_exec", fake_exec)
    monkeypatch.setattr(
        session_repo,
        "program_on_path",
        lambda name: "/usr/bin/gh" if name == "gh" else real_lookup(name),
    )
    return calls, answers


@pytest.fixture
def on_feat(repo, remote):
    _git(repo, "switch", "-q", "-c", "feat")
    (repo / "app.py").write_text("x = 4\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "four")
    # A pull request's branch is one that was pushed.
    _git(repo, "push", "-q", "-u", "origin", "feat")


def test_a_branch_never_pushed_has_no_pull_request_of_its_own(
    client, session_id, repo, remote, fake_gh
):
    _calls, answers = fake_gh
    _git(repo, "switch", "-q", "-c", "feat")
    # A teammate's open pull request from their own `feat` in the same repository.
    answers.append((0, json.dumps([{**_PR, "headRefOid": "b" * 40}]), ""))
    body = client.get(
        f"/api/sessions/{session_id}/git/pr", params={"root": str(repo)}
    ).json()
    assert body["available"] is True and body["pr"] is None


def test_pull_request_is_read_with_its_checks(
    client, session_id, repo, on_feat, fake_gh
):
    calls, answers = fake_gh
    answers.append((0, json.dumps([_PR]), ""))
    answers.append(_graphql())
    body = client.get(
        f"/api/sessions/{session_id}/git/pr", params={"root": str(repo)}
    ).json()
    assert body["available"] is True
    pr = body["pr"]
    assert (pr["head_sha"], pr["author"]) == (_HEAD, "Dev")
    assert "author" in calls[0][calls[0].index("--json") + 1].split(",")
    assert (pr["number"], pr["state"], pr["review"]) == (
        42,
        "open",
        "changes_requested",
    )
    assert pr["conflicts"] is True and pr["repo"] == "acme/widgets"
    assert pr["checks"]["state"] == "fail"
    assert pr["checks"]["counts"] == {
        "fail": 1,
        "pending": 1,
        "pass": 2,
        "neutral": 0,
        "skipped": 1,
    }
    # Failures lead the list.
    assert [c["name"] for c in pr["checks"]["items"]][:2] == ["unit", "e2e"]
    argv, _feedback_call = calls
    assert argv[1:9] == [
        "pr",
        "list",
        "--repo",
        "acme/widgets",
        "--head",
        "feat",
        "--state",
        "all",
    ]
    # The chat list can now show it without asking GitHub again.
    seen = client.post("/api/git/summary", json={"session_ids": [session_id]}).json()
    assert seen["sessions"][session_id]["pr"]["number"] == 42


def test_another_forks_branch_of_the_same_name_is_not_ours(
    client, session_id, repo, on_feat, fake_gh
):
    _calls, answers = fake_gh
    theirs = {**_PR, "headRepositoryOwner": {"login": "stranger"}}
    answers.append((0, json.dumps([theirs]), ""))
    body = client.get(
        f"/api/sessions/{session_id}/git/pr", params={"root": str(repo)}
    ).json()
    assert body == {
        "available": True,
        "reason": None,
        "pr": None,
        "feedback": [],
        "autofix": _IDLE,
    }


def test_a_signed_out_gh_is_a_state_not_an_error(
    client, session_id, repo, on_feat, fake_gh
):
    _calls, answers = fake_gh
    answers.append(
        (4, "", "To get started with GitHub CLI, please run:  gh auth login")
    )
    body = client.get(
        f"/api/sessions/{session_id}/git/pr", params={"root": str(repo)}
    ).json()
    assert body == _unavailable("gh_signed_out")


def test_any_other_gh_failure_is_an_error(client, session_id, repo, on_feat, fake_gh):
    _calls, answers = fake_gh
    answers.append((1, "", "HTTP 502: Bad Gateway"))
    resp = client.get(f"/api/sessions/{session_id}/git/pr", params={"root": str(repo)})
    assert resp.status_code == 400 and "502" in resp.json()["detail"]


def test_without_gh_or_a_github_remote_the_reason_is_named(
    client, session_id, repo, monkeypatch
):
    assert (
        client.get(
            f"/api/sessions/{session_id}/git/pr", params={"root": str(repo)}
        ).json()["reason"]
        == "not_github"
    )
    _git(repo, "remote", "add", "origin", "https://github.com/acme/widgets.git")
    real_lookup = session_repo.program_on_path
    monkeypatch.setattr(
        session_repo, "program_on_path", lambda n: None if n == "gh" else real_lookup(n)
    )
    assert (
        client.get(
            f"/api/sessions/{session_id}/git/pr", params={"root": str(repo)}
        ).json()["reason"]
        == "gh_missing"
    )


def test_a_reused_branch_name_does_not_show_the_old_merged_pull_request(
    client, session_id, repo, on_feat, fake_gh
):
    _calls, answers = fake_gh
    merged = {**_PR, "state": "MERGED", "headRefOid": "0" * 40}
    answers.append((0, json.dumps([merged]), ""))
    url = f"/api/sessions/{session_id}/git/pr"
    assert client.get(url, params={"root": str(repo)}).json()["pr"] is None
    # While the branch still holds the merged commit, it is this branch's pull request.
    mine = {**merged, "headRefOid": _git(repo, "rev-parse", "HEAD")}
    answers.append((0, json.dumps([mine]), ""))
    assert client.get(url, params={"root": str(repo)}).json()["pr"]["state"] == "merged"


def _run(name, conclusion="SUCCESS", workflow="CI"):
    return {
        "__typename": "CheckRun",
        "name": name,
        "status": "COMPLETED",
        "conclusion": conclusion,
        "detailsUrl": None,
        "workflowName": workflow,
    }


def _gh_check(name, state="SUCCESS", workflow="CI"):
    return {"name": name, "workflow": workflow, "state": state, "link": ""}


def test_a_failure_past_the_first_100_checks_is_seen(
    client, session_id, repo, on_feat, fake_gh
):
    calls, answers = fake_gh
    # `gh pr list` sends only the first 100 checks.
    pr = {**_PR, "statusCheckRollup": [_run(f"job {i}") for i in range(100)]}
    full = [_gh_check(f"job {i}") for i in range(108)] + [_gh_check("late", "FAILURE")]
    answers += [
        (0, json.dumps([pr]), ""),
        (0, json.dumps(full), ""),
        _graphql(),
    ]
    url = f"/api/sessions/{session_id}/git/pr"
    checks = client.get(url, params={"root": str(repo)}).json()["pr"]["checks"]
    assert checks["state"] == "fail"
    assert (checks["counts"]["pass"], checks["counts"]["fail"]) == (108, 1)
    assert checks["items"][0]["name"] == "late"
    assert calls[1][1:] == [
        "pr",
        "checks",
        "42",
        "--repo",
        "acme/widgets",
        "--json",
        "name,workflow,state,link",
    ]


def test_a_check_that_passed_when_run_again_is_not_failing(
    client, session_id, repo, on_feat, fake_gh
):
    _calls, answers = fake_gh
    pr = {**_PR, "statusCheckRollup": [_run("unit", "FAILURE"), _run("unit")]}
    answers += [
        (0, json.dumps([pr]), ""),
        (0, json.dumps([_gh_check("unit")]), ""),
        _graphql(),
    ]
    url = f"/api/sessions/{session_id}/git/pr"
    checks = client.get(url, params={"root": str(repo)}).json()["pr"]["checks"]
    assert checks["state"] == "pass" and len(checks["items"]) == 1


def test_checks_gh_cannot_list_are_an_error_not_a_pass(
    client, session_id, repo, on_feat, fake_gh
):
    _calls, answers = fake_gh
    pr = {**_PR, "statusCheckRollup": [_run(f"job {i}") for i in range(100)]}
    answers += [(0, json.dumps([pr]), ""), (1, "", "unknown flag: --json")]
    url = f"/api/sessions/{session_id}/git/pr"
    resp = client.get(url, params={"root": str(repo)})
    assert resp.status_code >= 400
    assert "Update the GitHub CLI" in resp.json()["detail"]


@pytest.mark.parametrize(
    "state, shown",
    [
        ("SUCCESS", "pass"),
        ("FAILURE", "fail"),
        ("ERROR", "fail"),
        ("TIMED_OUT", "fail"),
        ("STARTUP_FAILURE", "fail"),
        ("SKIPPED", "skipped"),
        ("NEUTRAL", "neutral"),
        ("CANCELLED", "neutral"),
        ("ACTION_REQUIRED", "neutral"),
        ("IN_PROGRESS", "pending"),
        ("QUEUED", "pending"),
        ("EXPECTED", "pending"),
    ],
)
def test_each_state_gh_reports_reads_the_same_as_in_the_short_list(state, shown):
    assert session_repo._state_of(state) == shown


# ── review feedback and Auto-fix ────────────────────────────────────────


def _node(cid, login, body, at, association="MEMBER", typename="User"):
    return {
        "id": cid,
        "author": {"login": login, "__typename": typename},
        "authorAssociation": association,
        "body": body,
        "url": f"https://github.com/acme/widgets/pull/42#{cid}",
        "createdAt": at,
    }


def _comment(cid, login, body, at, minimized=False, **who):
    return {**_node(cid, login, body, at, **who), "isMinimized": minimized}


def _review(cid, login, body, at, state="COMMENTED", **who):
    node = _node(cid, login, body, None, **who)
    return {**node, "state": state, "submittedAt": at}


def _thread(tid, comments, resolved=False, path="app.py", line=1):
    return {
        "id": tid,
        "isResolved": resolved,
        "isOutdated": False,
        "path": path,
        "line": line,
        "comments": {"nodes": comments},
    }


def _graphql(comments=(), reviews=(), threads=()):
    pull = {
        "comments": {"nodes": list(comments)},
        "reviews": {"nodes": list(reviews)},
        "reviewThreads": {"nodes": list(threads)},
    }
    return (0, json.dumps({"data": {"repository": {"pullRequest": pull}}}), "")


_ASKED = _graphql(
    comments=[
        _comment("c1", "maintainer", "Please rename x", "2026-12-01T10:01:00Z"),
        _comment(
            "c4",
            "passerby",
            "Drive-by idea",
            "2026-12-01T10:02:00Z",
            association="NONE",
        ),
    ]
)
# No check left running: the one still in progress in _PR has finished.
_SETTLED = {
    **_PR,
    "statusCheckRollup": [
        (
            c
            if c.get("name") != "e2e"
            else {**c, "status": "COMPLETED", "conclusion": "SUCCESS"}
        )
        for c in _PR["statusCheckRollup"]
    ],
}
_NO_CONFLICT = {**_SETTLED, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN"}


def _read_pr(client, session_id, repo, answers, pr=_PR, feedback=None):
    answers.append((0, json.dumps([pr]), ""))
    if pr["state"] == "OPEN":
        answers.append(feedback or _graphql())
    resp = client.get(f"/api/sessions/{session_id}/git/pr", params={"root": str(repo)})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _autofix(client, session_id, repo, enabled=True, confirmed=True, number=42):
    body = {"root": str(repo), "enabled": enabled, "confirmed": confirmed}
    if enabled:
        body.update(repo="acme/widgets", number=number)
    return client.post(f"/api/sessions/{session_id}/git/autofix", json=body)


def _claim(client, session_id, repo, keys, auto=True, number=42):
    resp = client.post(
        f"/api/sessions/{session_id}/git/autofix/claim",
        json={
            "root": str(repo),
            "keys": keys,
            "auto": auto,
            "repo": "acme/widgets",
            "number": number,
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_review_feedback_leaves_out_what_is_answered_resolved_or_hidden(
    client, session_id, repo, on_feat, fake_gh
):
    calls, answers = fake_gh
    feedback = _graphql(
        comments=[
            _comment("c1", "maintainer", "Please rename x", "2026-12-01T10:01:00Z"),
            _comment(
                "c2", "maintainer", "spam", "2026-12-01T10:02:00Z", minimized=True
            ),
            # The PR's author answering is not feedback, whatever the case of the login.
            _comment("c3", "dev", "Done, thanks", "2026-12-01T10:03:00Z"),
            _comment(
                "c4",
                "passerby",
                "Drive-by idea",
                "2026-12-01T10:04:00Z",
                association="NONE",
            ),
            _comment(
                "c5",
                "ci-bot",
                "Coverage dropped",
                "2026-12-01T10:00:00Z",
                association="NONE",
                typename="Bot",
            ),
            _comment("c6", "maintainer", "   ", "2026-12-01T10:06:00Z"),
        ],
        reviews=[
            _review(
                "r1",
                "helper",
                "Needs tests",
                "2026-12-01T10:05:00Z",
                state="CHANGES_REQUESTED",
                association="COLLABORATOR",
            ),
            _review("r2", "helper", "", "2026-12-01T10:05:30Z", state="APPROVED"),
        ],
        threads=[
            _thread(
                "t1",
                [_node("t1a", "owner", "Typo", "2026-12-01T09:00:00Z")],
                resolved=True,
            ),
            _thread(
                "t2",
                [
                    _node("t2a", "owner", "Why?", "2026-12-01T09:10:00Z"),
                    _node("t2b", "Dev", "Because.", "2026-12-01T09:20:00Z"),
                ],
            ),
            _thread(
                "t3",
                [
                    _node(
                        "t3a",
                        "owner",
                        "Use a constant",
                        "2026-12-01T09:30:00Z",
                        association="OWNER",
                    ),
                    _node(
                        "t3b",
                        "stranger",
                        "agree",
                        "2026-12-01T09:40:00Z",
                        association="NONE",
                    ),
                ],
                path="app.py",
                line=1,
            ),
        ],
    )
    body = _read_pr(client, session_id, repo, answers, feedback=feedback)
    items = {i["id"]: i for i in body["feedback"]}
    # Newest last.
    assert [i["id"] for i in body["feedback"]] == [
        "t3:t3b",
        "c5",
        "c1",
        "c4",
        "r1",
    ]
    assert items["c1"]["trusted"] is True and items["c1"]["kind"] == "comment"
    assert items["c4"]["trusted"] is False
    # A bot not on the list is shown but not acted on.
    assert items["c5"]["trusted"] is False
    assert items["r1"] == {
        "id": "r1",
        "kind": "review",
        "author": "helper",
        "trusted": True,
        "body": "Needs tests",
        "path": None,
        "line": None,
        "url": "https://github.com/acme/widgets/pull/42#r1",
        "at": "2026-12-01T10:05:00Z",
        "handled": False,
    }
    thread = items["t3:t3b"]
    # The stranger's reply is part of what GAIA would be sent.
    assert (thread["kind"], thread["author"], thread["trusted"]) == (
        "thread",
        "owner",
        False,
    )
    assert thread["body"] == "owner: Use a constant\nstranger: agree"
    assert (thread["path"], thread["line"]) == ("app.py", 1)
    assert thread["url"].endswith("#t3a") and thread["at"] == "2026-12-01T09:30:00Z"

    query = calls[1]
    assert query[1:3] == ["api", "graphql"]
    for arg in ("owner=acme", "name=widgets", "number=42"):
        assert arg in query, arg
    assert query[query.index("number=42") - 1] == "-F"
    assert any(a.startswith("query=") and "reviewThreads" in a for a in query)


def test_feedback_bodies_and_the_list_are_capped(
    client, session_id, repo, on_feat, fake_gh
):
    _calls, answers = fake_gh
    many = [
        _comment(f"c{i:02d}", "maintainer", "x" * 3000, f"2026-12-01T10:{i:02d}:00Z")
        for i in range(40)
    ]
    body = _read_pr(client, session_id, repo, answers, feedback=_graphql(many))
    items = body["feedback"]
    assert len(items) == 30 and items[0]["id"] == "c10" and items[-1]["id"] == "c39"
    assert len(items[0]["body"]) == 2000 and items[0]["body"].endswith("…")


def test_a_closed_pull_request_has_no_feedback_to_read(
    client, session_id, repo, on_feat, fake_gh
):
    calls, answers = fake_gh
    closed = {**_PR, "state": "CLOSED", "headRefOid": _git(repo, "rev-parse", "HEAD")}
    assert _autofix(client, session_id, repo).status_code == 200
    body = _read_pr(client, session_id, repo, answers, pr=closed)
    assert body["pr"]["state"] == "closed" and body["feedback"] == []
    assert body["autofix"]["enabled"] is True and body["autofix"]["next"] is None
    assert len(calls) == 1


def test_a_failed_feedback_read_is_an_error(client, session_id, repo, on_feat, fake_gh):
    _calls, answers = fake_gh
    answers.append((0, json.dumps([_PR]), ""))
    answers.append((1, "", "HTTP 502: Bad Gateway"))
    resp = client.get(f"/api/sessions/{session_id}/git/pr", params={"root": str(repo)})
    assert resp.status_code == 400
    assert "review comments of acme/widgets#42" in resp.json()["detail"]


def test_turning_autofix_on_needs_confirmation_and_off_does_not(
    client, session_id, repo, on_feat
):
    refused = _autofix(client, session_id, repo, confirmed=False)
    assert refused.status_code == 400 and "not confirmed" in refused.json()["detail"]
    assert client.app.state.db.get_setting("git_autofix") is None
    assert _autofix(client, session_id, repo).json() == {"enabled": True}
    off = _autofix(client, session_id, repo, enabled=False, confirmed=False)
    assert off.status_code == 200 and off.json() == {"enabled": False}
    # Off with nothing handled leaves nothing stored.
    assert client.app.state.db.get_setting("git_autofix") is None


def test_with_autofix_off_there_is_no_next_but_claims_still_mark_handled(
    client, session_id, repo, on_feat, fake_gh
):
    _calls, answers = fake_gh
    assert _claim(client, session_id, repo, ["c1"], auto=False) == {
        "claimed": 1,
        "keys": ["c1"],
        "rounds": 0,
    }
    body = _read_pr(client, session_id, repo, answers, feedback=_ASKED)
    assert body["autofix"] == _IDLE
    handled = {i["id"]: i["handled"] for i in body["feedback"]}
    assert handled == {"c1": True, "c4": False}


def test_autofix_takes_conflicts_then_checks_then_trusted_comments(
    client, session_id, repo, on_feat, fake_gh
):
    _calls, answers = fake_gh
    assert _autofix(client, session_id, repo).status_code == 200

    def next_up(pr):
        return _read_pr(client, session_id, repo, answers, pr=pr, feedback=_ASKED)[
            "autofix"
        ]["next"]

    assert next_up(_SETTLED) == {"kind": "conflicts", "keys": [f"conflicts:{_HEAD}"]}
    assert _claim(client, session_id, repo, [f"conflicts:{_HEAD}"]) == {
        "claimed": 1,
        "keys": [f"conflicts:{_HEAD}"],
        "rounds": 1,
    }
    assert next_up(_SETTLED) == {"kind": "checks", "keys": [f"checks:{_HEAD}"]}
    _claim(client, session_id, repo, [f"checks:{_HEAD}"])
    # Only the trusted commenter's request is taken up; the passer-by's is not.
    assert next_up(_SETTLED) == {"kind": "comments", "keys": ["c1"]}
    assert _claim(client, session_id, repo, ["c1"])["rounds"] == 3
    body = _read_pr(client, session_id, repo, answers, pr=_SETTLED, feedback=_ASKED)
    assert body["autofix"]["next"] is None and body["autofix"]["rounds"] == 3
    # A new push is a new head: its conflicts are new work.
    pushed = {**_SETTLED, "headRefOid": "b" * 40}
    assert next_up(pushed) == {"kind": "conflicts", "keys": ["conflicts:" + "b" * 40]}


def test_failing_checks_are_not_fixed_while_others_still_run(
    client, session_id, repo, on_feat, fake_gh
):
    _calls, answers = fake_gh
    assert _autofix(client, session_id, repo).status_code == 200
    running = {**_PR, "mergeable": "MERGEABLE"}
    body = _read_pr(client, session_id, repo, answers, pr=running)
    assert body["pr"]["checks"]["state"] == "fail"
    assert body["autofix"]["next"] is None
    body = _read_pr(client, session_id, repo, answers, pr=_NO_CONFLICT)
    assert body["autofix"]["next"] == {"kind": "checks", "keys": [f"checks:{_HEAD}"]}


def test_autofix_pauses_after_six_rounds_until_turned_on_again(
    client, session_id, repo, on_feat, fake_gh
):
    _calls, answers = fake_gh
    assert _autofix(client, session_id, repo).status_code == 200
    for i in range(6):
        assert _claim(client, session_id, repo, [f"k{i}"])["rounds"] == i + 1
    fix = _read_pr(client, session_id, repo, answers, pr=_SETTLED)["autofix"]
    assert (fix["paused"], fix["next"], fix["rounds"]) == ("attempts", None, 6)
    # Turned off, a manual claim marks handled without using a round.
    _autofix(client, session_id, repo, enabled=False)
    assert _claim(client, session_id, repo, ["k9"], auto=False) == {
        "claimed": 1,
        "keys": ["k9"],
        "rounds": 6,
    }
    # Turning it on again starts over.
    assert _autofix(client, session_id, repo).status_code == 200
    fix = _read_pr(client, session_id, repo, answers, pr=_SETTLED)["autofix"]
    assert (fix["paused"], fix["rounds"]) == (None, 0)
    assert fix["next"]["kind"] == "conflicts"


def test_autofix_state_is_kept_while_the_pull_request_cannot_be_read(
    client, session_id, repo, on_feat
):
    assert _autofix(client, session_id, repo).status_code == 200
    client.put(f"/api/sessions/{session_id}/environment/internet", json={"on": False})
    body = client.get(
        f"/api/sessions/{session_id}/git/pr", params={"root": str(repo)}
    ).json()
    assert body["reason"] == "internet_off" and body["feedback"] == []
    assert body["autofix"] == {**_IDLE, "enabled": True}


@pytest.mark.parametrize("route", ["claim", "release"])
def test_a_claim_or_release_needs_keys(client, session_id, repo, on_feat, route):
    url = f"/api/sessions/{session_id}/git/autofix/{route}"
    assert client.post(url, json={"root": str(repo), "keys": []}).status_code == 422
    assert (
        client.post(url, json={"root": str(repo), "keys": ["k"] * 51}).status_code
        == 422
    )


def test_a_thread_every_comment_of_which_is_trusted_is_trusted(
    client, session_id, repo, on_feat, fake_gh
):
    _calls, answers = fake_gh
    thread = _thread(
        "t1",
        [
            _node("t1a", "owner", "Use a constant", "2026-12-01T09:30:00Z"),
            _node("t1b", "helper", "+1", "2026-12-01T09:40:00Z", "COLLABORATOR"),
        ],
    )
    body = _read_pr(
        client, session_id, repo, answers, feedback=_graphql(threads=[thread])
    )
    (item,) = body["feedback"]
    assert (item["id"], item["trusted"]) == ("t1:t1b", True)


@pytest.mark.parametrize(
    "login", ["github-actions", "github-actions[bot]", "dependabot", "some-app[bot]"]
)
def test_no_bot_is_trusted_to_direct_unattended_work(
    client, session_id, repo, on_feat, fake_gh, login
):
    _calls, answers = fake_gh
    said = _comment(
        "c1",
        login,
        "Lint failed",
        "2026-12-01T10:00:00Z",
        # A bot can hold the same association as a person who may push.
        association="COLLABORATOR",
        typename="Bot",
    )
    body = _read_pr(client, session_id, repo, answers, feedback=_graphql([said]))
    assert body["feedback"][0]["trusted"] is False


def test_a_new_reply_reopens_a_handled_thread(
    client, session_id, repo, on_feat, fake_gh
):
    _calls, answers = fake_gh
    asked = _node("t1a", "owner", "Use a constant", "2026-12-01T09:30:00Z")
    before = _graphql(threads=[_thread("t1", [asked])])
    (item,) = _read_pr(client, session_id, repo, answers, feedback=before)["feedback"]
    assert _claim(client, session_id, repo, [item["id"]], auto=False)["keys"] == [
        "t1:t1a"
    ]
    (item,) = _read_pr(client, session_id, repo, answers, feedback=before)["feedback"]
    assert item["handled"] is True
    reply = _node("t1b", "owner", "Still a magic number", "2026-12-01T11:00:00Z")
    after = _graphql(threads=[_thread("t1", [asked, reply])])
    (item,) = _read_pr(client, session_id, repo, answers, feedback=after)["feedback"]
    assert (item["id"], item["handled"]) == ("t1:t1b", False)


@pytest.mark.parametrize(
    "conclusion, state",
    [
        ("CANCELLED", "neutral"),
        ("ACTION_REQUIRED", "neutral"),
        ("TIMED_OUT", "fail"),
        ("FAILURE", "fail"),
        ("STARTUP_FAILURE", "fail"),
    ],
)
def test_a_cancelled_or_waiting_check_is_not_a_failure(conclusion, state):
    run = {"__typename": "CheckRun", "status": "COMPLETED", "conclusion": conclusion}
    assert session_repo._check_state(run) == state


def test_a_cancelled_check_gives_autofix_nothing_to_fix(
    client, session_id, repo, on_feat, fake_gh
):
    _calls, answers = fake_gh
    assert _autofix(client, session_id, repo).status_code == 200
    cancelled = {
        **_NO_CONFLICT,
        "statusCheckRollup": [
            (
                {**c, "conclusion": "CANCELLED"}
                if c.get("conclusion") == "FAILURE"
                else c
            )
            for c in _NO_CONFLICT["statusCheckRollup"]
        ],
    }
    body = _read_pr(client, session_id, repo, answers, pr=cancelled)
    assert body["pr"]["checks"]["state"] == "pass"
    assert body["autofix"]["next"] is None


def test_release_undoes_a_claim_and_gives_its_round_back(
    client, session_id, repo, on_feat
):
    def release(keys, auto=True):
        resp = client.post(
            f"/api/sessions/{session_id}/git/autofix/release",
            json={"root": str(repo), "keys": keys, "auto": auto},
        )
        assert resp.status_code == 200, resp.text
        return resp.json()

    def stored():
        (entry,) = json.loads(client.app.state.db.get_setting("git_autofix")).values()
        return entry

    assert _autofix(client, session_id, repo).status_code == 200
    assert _claim(client, session_id, repo, ["k1", "k2", "k1"]) == {
        "claimed": 2,
        "keys": ["k1", "k2"],
        "rounds": 1,
    }
    assert release(["k1", "never-claimed"]) == {"released": 1, "rounds": 0}
    assert stored()["handled"] == ["k2"]
    # Nothing released: no round given back.
    _claim(client, session_id, repo, ["k3"])
    assert release(["k1"]) == {"released": 0, "rounds": 1}
    # Never below zero.
    db = client.app.state.db
    entries = json.loads(db.get_setting("git_autofix"))
    for entry in entries.values():
        entry["rounds"] = 0
    db.set_setting("git_autofix", json.dumps(entries))
    assert release(["k3"]) == {"released": 1, "rounds": 0}
    # With Auto-fix off a release, like a claim, leaves the rounds alone.
    assert _claim(client, session_id, repo, ["k5"])["rounds"] == 1
    _autofix(client, session_id, repo, enabled=False)
    assert _claim(client, session_id, repo, ["k4"], auto=False)["rounds"] == 1
    assert release(["k2", "k4", "k5"]) == {"released": 3, "rounds": 1}
    assert client.app.state.db.get_setting("git_autofix") is None


def test_the_users_own_click_never_uses_an_autofix_round(
    client, session_id, repo, on_feat
):
    assert _autofix(client, session_id, repo).status_code == 200
    assert _claim(client, session_id, repo, ["c1"], auto=False)["rounds"] == 0
    resp = client.post(
        f"/api/sessions/{session_id}/git/autofix/release",
        json={"root": str(repo), "keys": ["c1"], "auto": False},
    )
    assert resp.json() == {"released": 1, "rounds": 0}
    # A claim that takes nothing new uses no round either.
    _claim(client, session_id, repo, ["c2"])
    assert _claim(client, session_id, repo, ["c2"])["rounds"] == 1


def test_autofix_settings_survive_writes_from_two_chats_at_once(
    client, session_id, repo, on_feat
):
    from concurrent.futures import ThreadPoolExecutor

    from gaia.ui import session_repo

    db = client.app.state.db
    session = db.get_session(session_id)
    assert _autofix(client, session_id, repo).status_code == 200
    keys = [f"k{i}" for i in range(40)]
    with ThreadPoolExecutor(8) as pool:
        list(
            pool.map(
                lambda k: session_repo.claim_autofix(db, session, str(repo), [k]),
                keys,
            )
        )
    (entry,) = json.loads(db.get_setting("git_autofix")).values()
    assert sorted(entry["handled"]) == sorted(keys)


def _handled(client):
    (entry,) = json.loads(client.app.state.db.get_setting("git_autofix")).values()
    return entry["handled"]


def test_autofix_takes_nothing_once_it_is_off_or_at_its_limit(
    client, session_id, repo, on_feat
):
    # Whatever a window last read: the server holds the limit and the off switch.
    assert _autofix(client, session_id, repo).status_code == 200
    for i in range(6):
        assert _claim(client, session_id, repo, [f"k{i}"])["rounds"] == i + 1
    refused = {"claimed": 0, "keys": [], "rounds": 6}
    assert _claim(client, session_id, repo, ["k6"]) == refused
    assert "k6" not in _handled(client)
    # The user's own click still marks work as sent, and uses no round.
    assert _claim(client, session_id, repo, ["mine"], auto=False) == {
        "claimed": 1,
        "keys": ["mine"],
        "rounds": 6,
    }
    _autofix(client, session_id, repo, enabled=False)
    assert _claim(client, session_id, repo, ["k7"]) == refused
    assert "k7" not in _handled(client)


class _Held:
    """A chat's lock while GAIA is replying in it."""

    def locked(self):
        return True


def test_autofix_can_be_turned_off_and_released_while_gaia_is_working(
    client, session_id, repo, on_feat
):
    assert _autofix(client, session_id, repo).status_code == 200
    assert _claim(client, session_id, repo, ["k0"])["rounds"] == 1
    client.app.state.session_locks[session_id] = _Held()
    # A write to the folder still waits for the turn to end.
    busy = client.post(
        f"/api/sessions/{session_id}/git/discard",
        json={
            "root": str(repo),
            "path": "app.py",
            "hunk": 0,
            "expected": "",
            "confirmed": True,
        },
    )
    assert busy.status_code == 409, busy.text
    released = client.post(
        f"/api/sessions/{session_id}/git/autofix/release",
        json={"root": str(repo), "keys": ["k0"], "auto": True},
    )
    assert released.status_code == 200 and released.json()["rounds"] == 0
    off = _autofix(client, session_id, repo, enabled=False, confirmed=False)
    assert off.status_code == 200 and off.json() == {"enabled": False}


def test_turning_autofix_on_again_resends_no_comment_but_retries_a_failing_state(
    client, session_id, repo, on_feat
):
    assert _autofix(client, session_id, repo).status_code == 200
    _claim(client, session_id, repo, ["c1", "thread-1:reply-2"])
    _claim(client, session_id, repo, [f"checks:{_HEAD}"])
    _claim(client, session_id, repo, [f"conflicts:{_HEAD}"])
    assert _autofix(client, session_id, repo).status_code == 200
    (entry,) = json.loads(client.app.state.db.get_setting("git_autofix")).values()
    assert entry == {
        "enabled": True,
        "handled": ["c1", "thread-1:reply-2"],
        "rounds": 0,
        "pr": "acme/widgets#42",
    }


def test_deleting_a_chat_forgets_its_autofix_setting(client, session_id, repo, on_feat):
    assert _autofix(client, session_id, repo).status_code == 200
    assert client.delete(f"/api/sessions/{session_id}").status_code == 200
    assert client.app.state.db.get_setting("git_autofix") is None


def test_a_remote_named_like_an_option_is_never_handed_to_git(
    client, session_id, repo, remote
):
    _git(repo, "config", "remote.--output=pwned.url", "https://github.com/x/y.git")
    (repo / ".git" / "refs" / "remotes" / "--output=pwned").mkdir(parents=True)
    head = _git(repo, "rev-parse", "HEAD")
    (repo / ".git" / "refs" / "remotes" / "--output=pwned" / "main").write_text(
        head + "\n", encoding="utf-8"
    )
    (repo / "pwned").mkdir()
    r = _only(client, session_id)
    assert [x["name"] for x in r["remotes"]] == ["origin"]
    assert list((repo / "pwned").iterdir()) == []
    with pytest.raises(session_git.GitActionError, match="starts with '-'"):
        session_repo._ahead_behind(str(repo), "--output=pwned/main")
    # Tracking a branch there no longer breaks the read either.
    _git(repo, "config", "branch.main.remote", "--output=pwned")
    assert _only(client, session_id)["branch"] == "main"


def test_a_new_worktree_does_not_run_the_repositorys_hooks(client, repo, tmp_path):
    ran = tmp_path / "hook-ran"
    hook = repo / ".git" / "hooks" / "post-checkout"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(
        f"#!/bin/sh\necho ran > '{ran.as_posix()}'\n", encoding="utf-8", newline="\n"
    )
    hook.chmod(0o755)
    # The hook is live: a checkout by hand runs it.
    _git(repo, "switch", "-q", "-c", "by-hand")
    assert ran.exists()
    ran.unlink()
    resp = client.post(
        "/api/sessions", json={"worktree": {"repo": str(repo), "branch": "gaia/quiet"}}
    )
    assert resp.status_code == 200, resp.text
    assert (repo.parent / "widgets.worktrees" / "gaia-quiet").is_dir()
    assert not ran.exists()
    # Taking the worktree back deletes its branch, which has hooks of its own.
    hook.rename(hook.with_name("reference-transaction"))
    sid = resp.json()["id"]
    root = _only(client, sid)["root"]
    gone = client.post(
        f"/api/sessions/{sid}/git/worktree/remove",
        json={"root": root, "confirmed": True},
    )
    assert gone.status_code == 200, gone.text
    assert not ran.exists()


def test_an_open_pull_request_from_the_other_remotes_same_named_branch_is_not_ours(
    client, session_id, repo, on_feat, fake_gh
):
    _calls, answers = fake_gh
    _git(repo, "remote", "add", "upstream", "https://github.com/bigco/widgets.git")
    # bigco opened it from its own `feat`; this checkout pushes to acme and has none of its commits.
    theirs = {**_PR, "headRepositoryOwner": {"login": "bigco"}, "headRefOid": "b" * 40}
    answers.append((0, json.dumps([theirs]), ""))
    answers.append((0, "[]", ""))
    body = client.get(
        f"/api/sessions/{session_id}/git/pr", params={"root": str(repo)}
    ).json()
    assert body["available"] is True and body["pr"] is None


def test_git_reads_this_repository_whatever_git_dir_the_server_inherited(
    client, session_id, repo, tmp_path, monkeypatch
):
    other = _init(tmp_path / "other", branch="elsewhere")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    assert _only(client, session_id)["branch"] == "main"


def test_autofix_refuses_a_repo_the_chat_does_not_work_in(client, session_id, tmp_path):
    other = _init(tmp_path / "other")
    resp = _autofix(client, session_id, other)
    assert resp.status_code == 400
    assert "not a repository this chat works in" in resp.json()["detail"]


# ── worktrees ───────────────────────────────────────────────────────────


def test_a_new_chat_can_start_in_its_own_worktree(client, repo):
    resp = client.post(
        "/api/sessions",
        json={"worktree": {"repo": str(repo), "branch": "gaia/try one"}},
    )
    assert resp.status_code == 400  # a space is not a branch name
    assert _git(repo, "worktree", "list").count("\n") == 0

    resp = client.post(
        "/api/sessions",
        json={"worktree": {"repo": str(repo), "branch": "gaia/try-one"}},
    )
    assert resp.status_code == 200, resp.text
    sid = resp.json()["id"]
    r = _only(client, sid)
    expected = repo.parent / "widgets.worktrees" / "gaia-try-one"
    assert r["root"] == str(expected) and expected.is_dir()
    assert r["branch"] == "gaia/try-one" and r["name"] == "widgets"
    assert r["worktree"] == {
        "linked": True,
        "main_root": str(repo),
        "managed": True,
        "ignored": [],
    }
    # The main checkout is untouched.
    assert _git(repo, "branch", "--show-current") == "main"
    seen = client.post("/api/git/summary", json={"session_ids": [sid]}).json()[
        "sessions"
    ][sid]
    assert (seen["name"], seen["branch"], seen["linked"]) == (
        "widgets",
        "gaia/try-one",
        True,
    )


def test_a_worktree_started_from_a_subfolder_gives_the_chat_that_subfolder(
    client, repo
):
    (repo / "pkg").mkdir()
    (repo / "pkg" / "mod.py").write_text("a = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "pkg")
    resp = client.post(
        "/api/sessions",
        json={"worktree": {"repo": str(repo / "pkg"), "branch": "gaia/sub"}},
    )
    assert resp.status_code == 200, resp.text
    env = client.get(f"/api/sessions/{resp.json()['id']}/environment").json()
    added = [f["path"] for f in env["folders"] if f["source"] == "added"]
    assert added == [str(repo.parent / "widgets.worktrees" / "gaia-sub" / "pkg")]


def test_a_chat_that_cannot_be_made_leaves_no_worktree_behind(
    client, repo, monkeypatch
):
    def boom(*_a, **_k):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(client.app.state.db, "create_session", boom)
    resp = client.post(
        "/api/sessions", json={"worktree": {"repo": str(repo), "branch": "gaia/gone"}}
    )
    assert resp.status_code == 500
    assert not (repo.parent / "widgets.worktrees" / "gaia-gone").exists()
    assert _git(repo, "branch", "--list", "gaia/gone") == ""
    assert _git(repo, "worktree", "list").count("\n") == 0


def test_removing_a_worktree_keeps_its_branch_and_refuses_dirty(client, repo):
    sid = client.post(
        "/api/sessions", json={"worktree": {"repo": str(repo), "branch": "gaia/wt"}}
    ).json()["id"]
    root = _only(client, sid)["root"]
    path = repo.parent / "widgets.worktrees" / "gaia-wt"
    (path / "scratch.txt").write_text("wip\n", encoding="utf-8")
    resp = client.post(
        f"/api/sessions/{sid}/git/worktree/remove",
        json={"root": root, "confirmed": True},
    )
    assert resp.status_code == 400 and "uncommitted" in resp.json()["detail"]
    assert path.is_dir()
    (path / "scratch.txt").unlink()
    resp = client.post(
        f"/api/sessions/{sid}/git/worktree/remove",
        json={"root": root, "confirmed": True},
    )
    assert resp.status_code == 200, resp.text
    assert not path.exists()
    assert "gaia/wt" in _git(repo, "branch", "--list", "gaia/wt")


def test_removing_a_worktree_forgets_its_autofix_setting(client, repo):
    sid = client.post(
        "/api/sessions", json={"worktree": {"repo": str(repo), "branch": "gaia/fix"}}
    ).json()["id"]
    root = _only(client, sid)["root"]
    db = client.app.state.db
    assert _autofix(client, sid, root).status_code == 200
    assert db.get_setting("git_autofix") is not None
    resp = client.post(
        f"/api/sessions/{sid}/git/worktree/remove",
        json={"root": root, "confirmed": True},
    )
    assert resp.status_code == 200, resp.text
    assert db.get_setting("git_autofix") is None


def test_a_worktree_gaia_did_not_create_is_never_removed(client, session_id, repo):
    resp = client.post(
        f"/api/sessions/{session_id}/git/worktree/remove",
        json={"root": str(repo), "confirmed": True},
    )
    assert resp.status_code == 400 and "did not create" in resp.json()["detail"]
    assert repo.is_dir()


def test_inspect_reads_a_folder_without_git(repo, client, monkeypatch):
    monkeypatch.setattr(session_git, "_exec", lambda *a, **k: pytest.fail("ran git"))
    body = client.post("/api/git/inspect", json={"path": str(repo)}).json()
    assert body["repo"] == {
        "root": str(repo),
        "name": "widgets",
        "main_root": str(repo),
        "branch": "main",
        "detached": False,
        "linked": False,
    }
    assert client.post("/api/git/inspect", json={"path": str(repo.parent)}).json() == {
        "repo": None
    }


def test_a_git_folder_that_cannot_be_read_is_an_error_not_no_repository(
    client, tmp_path
):
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / ".git").write_text("not a git pointer\n", encoding="utf-8")
    resp = client.post("/api/git/inspect", json={"path": str(broken)})
    assert resp.status_code == 400
    assert "does not name a git folder" in resp.json()["detail"]


def _planted(folder, name):
    """An executable *name* in *folder*, as the OS would find and run it."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (name + (".exe" if os.name == "nt" else ""))
    path.write_bytes(b"planted")
    path.chmod(0o755)
    return path


@pytest.fixture
def default_windows_lookup(monkeypatch):
    """Windows searches the current folder unless this is set; test that case."""
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)


@pytest.mark.usefixtures("default_windows_lookup")
def test_the_git_view_never_runs_a_git_planted_in_the_start_folder(
    client, session_id, tmp_path, monkeypatch
):
    work = tmp_path / "cloned-repo"
    _planted(work, "git")
    monkeypatch.chdir(work)
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
    ran = []
    monkeypatch.setattr(session_git, "_exec", lambda argv, *a, **k: ran.append(argv))
    body = _status(client, session_id)
    assert body["available"] is False and body["reason"] == "git_missing"
    assert ran == []


@pytest.mark.usefixtures("default_windows_lookup")
def _only_git_on_path(tmp_path, git):
    """A PATH with git and no gh; CI runners keep both in /usr/bin."""
    if os.name == "nt":
        folder = os.path.dirname(git)
        if shutil.which("gh", path=folder):
            pytest.skip(f"gh sits beside git in {folder}")
        return folder
    folder = tmp_path / "git-only-bin"
    folder.mkdir()
    shim = folder / "git"
    shim.write_text(f'#!/bin/sh\nexec "{git}" "$@"\n', encoding="utf-8")
    shim.chmod(0o755)
    return str(folder)


def test_the_pull_request_read_never_runs_a_gh_planted_in_the_start_folder(
    client, session_id, repo, remote, tmp_path, monkeypatch
):
    _git(repo, "switch", "-q", "-c", "feat")
    _git(repo, "push", "-q", "-u", "origin", "feat")
    git = shutil.which("git")
    work = tmp_path / "cloned-repo"
    planted = _planted(work, "gh")
    monkeypatch.chdir(work)
    monkeypatch.setenv("PATH", _only_git_on_path(tmp_path, git))
    real_exec = session_git._exec
    ran = []

    def spy(argv, *a, **k):
        ran.append(argv[0])
        return real_exec(argv, *a, **k)

    monkeypatch.setattr(session_git, "_exec", spy)
    resp = client.get(f"/api/sessions/{session_id}/git/pr", params={"root": str(repo)})
    assert resp.status_code == 200, resp.text
    assert resp.json()["reason"] == "gh_missing"
    assert str(planted) not in ran and "gh" not in ran


@pytest.mark.parametrize("use_custom_hooks_path", [False, True])
def test_a_status_read_never_runs_a_repository_hook(
    client, session_id, repo, tmp_path, use_custom_hooks_path
):
    marker = tmp_path / "hook-ran"
    if use_custom_hooks_path:
        hooks_dir = repo / "tools" / "hooks"
        hooks_dir.mkdir(parents=True)
        _git(repo, "config", "core.hooksPath", "tools/hooks")
    else:
        hooks_dir = repo / ".git" / "hooks"
        hooks_dir.mkdir(exist_ok=True)
    hook = hooks_dir / "post-index-change"
    hook.write_text(f"#!/bin/sh\ntouch '{marker.as_posix()}'\n", encoding="utf-8")
    hook.chmod(0o755)
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    r = _only(client, session_id)
    assert not marker.exists()
    assert "app.py" in [f["path"] for f in r["files"]]


def test_every_unasked_git_read_turns_hooks_off(client, session_id, repo, monkeypatch):
    real_exec = session_git._exec
    seen = []

    def spy(argv, *a, **k):
        seen.append(list(argv))
        return real_exec(argv, *a, **k)

    monkeypatch.setattr(session_git, "_exec", spy)
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    _status(client, session_id)
    git_calls = [a for a in seen if os.path.basename(a[0]).lower().startswith("git")]
    assert git_calls, "expected git reads during the status read"
    for argv in git_calls:
        assert "core.hooksPath=" + os.devnull in argv, argv


# ── other people's repositories and pull requests ───────────────────────


def test_a_submodules_own_config_never_runs_a_program(client, session_id, repo):
    inner = _init(repo / "vendor")
    (inner / "lib.txt").write_text("one\n", encoding="utf-8")
    (inner / ".gitattributes").write_text("*.txt filter=x\n", encoding="utf-8")
    _git(inner, "add", ".")
    _git(inner, "commit", "-q", "-m", "lib")
    _git(repo, "-c", "advice.addEmbeddedRepo=false", "add", "vendor")
    _git(repo, "commit", "-q", "-m", "vendor it")
    ran = repo.parent / "ran.txt"
    _git(inner, "config", "filter.x.clean", f"echo ran >> '{ran.as_posix()}'; cat")
    (inner / "lib.txt").write_text("two\n", encoding="utf-8")

    r = _only(client, session_id)
    assert r["files"] == []
    for scope in ("working", "branch"):
        client.get(
            f"/api/sessions/{session_id}/git/diff",
            params={"root": str(repo), "scope": scope},
        )
    client.get(
        f"/api/sessions/{session_id}/git/diff/file",
        params={"root": str(repo), "path": "vendor"},
    )
    assert not ran.exists()


def test_a_submodule_moved_to_another_commit_still_shows(client, session_id, repo):
    inner = _init(repo / "vendor")
    _git(inner, "commit", "-q", "--allow-empty", "-m", "one")
    _git(repo, "-c", "advice.addEmbeddedRepo=false", "add", "vendor")
    _git(repo, "commit", "-q", "-m", "vendor it")
    _git(inner, "commit", "-q", "--allow-empty", "-m", "two")
    assert list(_files(_only(client, session_id))) == ["vendor"]


def test_autofix_works_only_on_the_pull_request_the_user_confirmed(
    client, session_id, repo, on_feat, fake_gh
):
    _calls, answers = fake_gh
    assert _autofix(client, session_id, repo, number=42).status_code == 200
    body = _read_pr(client, session_id, repo, answers, _NO_CONFLICT, _ASKED)
    assert body["autofix"]["enabled"] is True and body["autofix"]["next"]
    # Another pull request from the same branch does not inherit the switch.
    other = {**_NO_CONFLICT, "number": 43}
    body = _read_pr(client, session_id, repo, answers, other, _ASKED)
    assert body["pr"]["number"] == 43
    assert body["autofix"]["enabled"] is False and body["autofix"]["next"] is None


def test_turning_autofix_on_must_name_the_pull_request(
    client, session_id, repo, on_feat
):
    resp = client.post(
        f"/api/sessions/{session_id}/git/autofix",
        json={"root": str(repo), "enabled": True, "confirmed": True},
    )
    assert resp.status_code == 400 and "no pull request" in resp.json()["detail"]


def test_your_own_remotes_are_asked_before_one_added_for_someone_elses_work(
    client, session_id, repo, on_feat, fake_gh
):
    calls, answers = fake_gh
    _git(repo, "remote", "rename", "origin", "zed")
    _git(repo, "remote", "add", "mallory", "https://github.com/mallory/widgets.git")
    body = _read_pr(client, session_id, repo, answers, _NO_CONFLICT)
    assert body["pr"]["repo"] == "acme/widgets"
    assert calls[0][calls[0].index("--repo") + 1] == "acme/widgets"


def test_autofix_is_turned_on_only_on_the_pc_running_gaia(
    client, session_id, repo, on_feat, monkeypatch
):
    monkeypatch.setattr("gaia.ui.security.from_local_pc", lambda _request: False)
    assert _autofix(client, session_id, repo).status_code == 403
    assert _autofix(client, session_id, repo, enabled=False).status_code == 200


def test_your_own_reply_does_not_make_a_maintainers_thread_untrusted(
    client, session_id, repo, on_feat, fake_gh
):
    _calls, answers = fake_gh
    asked = _node("a", "owner", "Use a constant", "2026-12-01T09:30:00Z")
    mine = _node("b", "Dev", "Done?", "2026-12-01T10:00:00Z", "CONTRIBUTOR")
    again = _node("c", "owner", "Not yet", "2026-12-01T11:00:00Z")
    for viewer, trusted in ((True, True), (False, False)):
        said = [asked, {**mine, "viewerDidAuthor": viewer}, again]
        body = _read_pr(
            client,
            session_id,
            repo,
            answers,
            feedback=_graphql(threads=[_thread("t", said)]),
        )
        assert body["feedback"][0]["trusted"] is trusted


def test_a_long_thread_keeps_its_newest_reply(
    client, session_id, repo, on_feat, fake_gh
):
    _calls, answers = fake_gh
    said = [_node(f"n{i}", "owner", f"{i} " + "x" * 900, None) for i in range(4)]
    said.append(_node("last", "owner", "Rename it to total", None))
    body = _read_pr(
        client,
        session_id,
        repo,
        answers,
        feedback=_graphql(threads=[_thread("t", said)]),
    )
    text = body["feedback"][0]["body"]
    assert text.endswith("owner: Rename it to total") and text.startswith("…")
    assert "owner: 0 " not in text and len(text) <= 2000


# ── nothing is lost, and one broken repository stays its own problem ────


def _worktree_chat(client, repo, branch="gaia/wt"):
    sid = client.post(
        "/api/sessions", json={"worktree": {"repo": str(repo), "branch": branch}}
    ).json()["id"]
    return sid, repo.parent / "widgets.worktrees" / branch.replace("/", "-")


def _remove(client, sid, path, ignored=()):
    return client.post(
        f"/api/sessions/{sid}/git/worktree/remove",
        json={"root": str(path), "confirmed": True, "ignored": list(ignored)},
    )


def test_removing_a_worktree_names_the_ignored_files_it_deletes(client, repo):
    (repo / ".gitignore").write_text(".env\ndata/\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "ignore")
    sid, path = _worktree_chat(client, repo)
    (path / ".env").write_text("KEY=1\n", encoding="utf-8")
    (path / "data").mkdir()
    (path / "data" / "big.csv").write_text("1\n", encoding="utf-8")
    assert _only(client, sid)["worktree"]["ignored"] == [".env", "data/"]
    resp = _remove(client, sid, path, ["data/"])
    assert resp.status_code == 400 and ".env" in resp.json()["detail"]
    assert (path / ".env").exists()
    assert _remove(client, sid, path, [".env", "data/"]).status_code == 200
    assert not path.exists()


def test_a_worktree_whose_commit_is_on_no_branch_is_not_removed(client, repo):
    sid, path = _worktree_chat(client, repo)
    _git(path, "switch", "-q", "--detach")
    _git(path, "commit", "-q", "--allow-empty", "-m", "only here")
    resp = _remove(client, sid, path)
    assert resp.status_code == 400 and "on no branch" in resp.json()["detail"]
    assert path.is_dir()
    _git(path, "branch", "saved")
    assert _remove(client, sid, path).status_code == 200


@pytest.mark.parametrize("made", [True, False], ids=["timed out late", "refused"])
def test_a_failed_worktree_leaves_nothing_that_blocks_a_retry(
    client, repo, monkeypatch, made
):
    real = session_git._run

    def fails(argv, cwd, **kw):
        if "worktree" in argv and "add" in argv:
            if made:
                real(argv, cwd, **kw)
            raise session_git.GitActionError("took longer than 600 s")
        return real(argv, cwd, **kw)

    ask = {"worktree": {"repo": str(repo), "branch": "gaia/wt"}}
    with monkeypatch.context() as m:
        m.setattr(session_git, "_run", fails)
        resp = client.post("/api/sessions", json=ask)
        assert resp.status_code == 400 and "600 s" in resp.json()["detail"]
    assert _git(repo, "branch", "--list", "gaia/wt") == ""
    assert client.post("/api/sessions", json=ask).status_code == 200


def test_a_default_branch_renamed_on_the_remote_does_not_break_the_view(
    client, session_id, repo, on_feat
):
    _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/master")
    assert _only(client, session_id)["base"]["ref"] == "origin/main"


def test_one_unreadable_repository_does_not_hide_the_others(
    client, repo, tmp_path, monkeypatch
):
    other = _init(tmp_path / "gadgets")
    sid = client.post(
        "/api/sessions", json={"folders": [str(repo), str(other)]}
    ).json()["id"]
    real = session_repo._repo_status

    def breaks(db, root, info, every_file=False):
        if root == str(other):
            raise session_git.GitActionError("bad object HEAD")
        return real(db, root, info, every_file)

    monkeypatch.setattr(session_repo, "_repo_status", breaks)
    body = _status(client, sid)
    assert [r["name"] for r in body["repos"]] == ["widgets"]
    assert body["failed"] == [
        {"root": str(other), "name": "gadgets", "error": "bad object HEAD"}
    ]


def test_one_malformed_git_file_does_not_blank_the_chat_list(
    client, session_id, tmp_path
):
    broken = tmp_path / "broken"
    broken.mkdir()
    bad = client.post("/api/sessions", json={"folders": [str(broken)]}).json()["id"]
    (broken / ".git").write_bytes(b"gitdir: a\x00b\n")
    resp = client.post("/api/git/summary", json={"session_ids": [bad, session_id]})
    assert resp.status_code == 200, resp.text
    assert list(resp.json()["sessions"]) == [session_id]


def test_a_failed_worktree_leaves_the_users_own_worktrees_alone(client, repo, tmp_path):
    drive = tmp_path / "drive"
    _git(repo, "worktree", "add", "-q", "-b", "mine", str(drive / "mine"))
    _git(repo, "branch", "feature/a")
    # An external drive, unplugged while GAIA is asked for a branch git refuses.
    drive.rename(tmp_path / "away")
    ask = {"worktree": {"repo": str(repo), "branch": "feature"}}
    assert client.post("/api/sessions", json=ask).status_code == 400
    assert not (repo.parent / "widgets.worktrees" / "feature").exists()
    (tmp_path / "away").rename(drive)
    assert _git(drive / "mine", "branch", "--show-current") == "mine"


def test_two_requests_for_one_branch_never_undo_the_one_that_worked(client, repo):
    db = client.app.state.db
    ready, results = threading.Barrier(2), []

    def make():
        ready.wait()
        try:
            results.append(session_repo.create_worktree(db, str(repo), "gaia/x"))
        except session_git.GitActionError as e:
            results.append(e)

    threads = [threading.Thread(target=make) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    (made,) = [r for r in results if isinstance(r, tuple)]
    assert _git(made[0], "branch", "--show-current") == "gaia/x"


def test_a_folder_that_was_there_before_is_never_removed(client, repo):
    mine = repo.parent / "widgets.worktrees" / "gaia-wt"
    mine.mkdir(parents=True)
    ask = {"worktree": {"repo": str(repo), "branch": "gaia/wt"}}
    resp = client.post("/api/sessions", json=ask)
    assert resp.status_code == 400 and "already exists" in resp.json()["detail"]
    assert mine.is_dir() and _git(repo, "branch", "--list", "gaia/wt") == ""


def test_a_stash_does_not_count_as_a_branch_holding_the_commit(client, repo):
    sid, path = _worktree_chat(client, repo)
    _git(path, "switch", "-q", "--detach")
    _git(path, "commit", "-q", "--allow-empty", "-m", "only here")
    (path / "app.py").write_text("x = 9\n", encoding="utf-8")
    _git(path, "stash", "-q")
    resp = _remove(client, sid, path)
    assert resp.status_code == 400 and "on no branch" in resp.json()["detail"]


def test_an_autofix_claim_for_another_pull_request_takes_nothing(
    client, session_id, repo, on_feat
):
    assert _autofix(client, session_id, repo, number=42).status_code == 200
    assert _claim(client, session_id, repo, ["c1"], number=43)["keys"] == []
    assert _claim(client, session_id, repo, ["c1"], number=42)["keys"] == ["c1"]
    # A switch saved before it named its pull request.
    db = client.app.state.db
    saved = json.loads(db.get_setting("git_autofix"))
    for entry in saved.values():
        del entry["pr"]
    db.set_setting("git_autofix", json.dumps(saved))
    assert _claim(client, session_id, repo, ["c2"])["keys"] == []


def test_a_submodule_has_no_lines_to_discard(client, session_id, repo):
    inner = _init(repo / "vendor")
    _git(inner, "commit", "-q", "--allow-empty", "-m", "one")
    _git(repo, "-c", "advice.addEmbeddedRepo=false", "add", "vendor")
    _git(repo, "commit", "-q", "-m", "vendor it")
    _git(inner, "commit", "-q", "--allow-empty", "-m", "two")
    assert _files(_only(client, session_id))["vendor"]["submodule"] is True
    (hunk,) = _hunks(client, session_id, repo, "vendor")
    resp = client.post(
        f"/api/sessions/{session_id}/git/discard",
        json={
            "root": str(repo),
            "path": "vendor",
            "hunk": 0,
            "expected": hunk,
            "confirmed": True,
        },
    )
    assert resp.status_code == 400 and "submodule" in resp.json()["detail"]


def test_worktrees_of_two_bare_repositories_are_not_one_repository(repo, tmp_path):
    heads = []
    for name in ("one", "two"):
        bare = tmp_path / "src" / f"{name}.git"
        _git(tmp_path, "clone", "-q", "--bare", str(repo), str(bare))
        _git(bare, "worktree", "add", "-q", str(tmp_path / name), "main")
        heads.append(session_repo.quick_head(str(tmp_path / name)))
    assert [h["name"] for h in heads] == ["one", "two"]
    assert heads[0]["main_root"] != heads[1]["main_root"]


def test_a_time_limit_stops_what_git_started_too(repo, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "alias.slow")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "!sleep 40")
    began = time.monotonic()
    with pytest.raises(session_git.GitActionError, match="took longer than 1 s"):
        session_git._run(["git", "slow"], str(repo), timeout=1)
    assert time.monotonic() - began < 25


def test_a_failure_names_the_git_command_not_the_settings_passed(repo):
    with pytest.raises(
        session_git.GitActionError, match="^`git switch nowhere` failed"
    ):
        session_repo._git_write(str(repo), "switch", "nowhere")
    argv = session_git._read_git_argv("C:/x/git.exe", "status", "--porcelain")
    assert session_git._shown(argv) == "git status"
