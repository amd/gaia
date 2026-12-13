# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Only a short, CI-config-free fix branch on main gets from the agent job to a push.

The agent job is untrusted, so these tests hand ``verify`` bundles a hostile agent
could build and check each one is refused, on real git repos.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "util"))
import autofix_publish  # noqa: E402  pylint: disable=wrong-import-position
from autofix_publish import (  # noqa: E402  pylint: disable=wrong-import-position
    PublishError,
)

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")

ISSUE = 42
BRANCH = f"autofix/issue-{ISSUE}"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def commit(repo: Path, path: str, content: str = "x\n", message: str = "change") -> str:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    git(repo, "add", "--", path)
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def init(repo: Path) -> None:
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "commit.gpgsign", "false")


@pytest.fixture
def upstream(tmp_path):
    """main with two commits: the repo both jobs check out."""
    repo = tmp_path / "upstream"
    init(repo)
    commit(repo, "src/app.py", "a = 1\n")
    commit(repo, "README.md", "readme\n")
    return repo


@pytest.fixture
def agent(upstream, tmp_path):
    """The agent job's checkout, with its base SHA."""
    repo = tmp_path / "agent"
    git(tmp_path, "clone", "-q", str(upstream), str(repo))
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "commit.gpgsign", "false")
    return repo, git(repo, "rev-parse", "HEAD")


@pytest.fixture
def publisher(upstream, tmp_path):
    """The publish job's checkout of main."""
    repo = tmp_path / "publisher"
    git(tmp_path, "clone", "-q", str(upstream), str(repo))
    return repo


def write_meta(
    meta: Path,
    title="fix(app): guard a",
    body="Fixes it.\n\nCloses #42",
    draft="no",
    comment="What was fixed: a.",
):
    meta.mkdir(exist_ok=True)
    for name, value in (
        (autofix_publish.TITLE, title),
        (autofix_publish.BODY, body),
        (autofix_publish.DRAFT, draft),
        (autofix_publish.COMMENT, comment),
    ):
        if value is not None:
            (meta / name).write_text(value, encoding="utf-8")
    return meta


def fix_branch(repo: Path, *paths: str) -> None:
    git(repo, "checkout", "-q", "-b", BRANCH)
    for path in paths or ("src/app.py",):
        commit(repo, path, "a = 2\n", "fix(app): guard a")


def package(agent, tmp_path, **meta):
    repo, base = agent
    out = tmp_path / "artifact"
    autofix_publish.package(
        repo, ISSUE, base, write_meta(tmp_path / "meta", **meta), out
    )
    return out


def hand_built_bundle(repo: Path, tmp_path: Path, *refs: str, exclude: str) -> Path:
    """A bundle an agent builds itself, skipping ``package``'s checks."""
    out = tmp_path / "artifact"
    write_meta(out)
    git(
        repo,
        "bundle",
        "create",
        str(out / autofix_publish.BUNDLE),
        *refs,
        f"^{exclude}",
    )
    return out


# --- the happy path -----------------------------------------------------------


def test_a_clean_fix_is_packaged_verified_and_ready_to_push(agent, publisher, tmp_path):
    repo, _ = agent
    fix_branch(repo)
    out = package(agent, tmp_path)
    autofix_publish.verify(publisher, ISSUE, out, "origin/main")
    assert git(publisher, "rev-parse", BRANCH) == git(repo, "rev-parse", BRANCH)
    # Nothing from the fix is checked out where the write token lives.
    assert git(publisher, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert not (publisher / ".git" / "hooks" / "post-checkout").exists()


def test_main_moving_on_after_the_agent_started_still_verifies(
    agent, upstream, publisher, tmp_path
):
    repo, _ = agent
    fix_branch(repo)
    out = package(agent, tmp_path)
    commit(upstream, "docs/later.md", "later\n")
    git(publisher, "fetch", "-q", "origin")
    autofix_publish.verify(publisher, ISSUE, out, "origin/main")


def test_a_body_without_the_issue_gets_closes(agent, publisher, tmp_path):
    repo, _ = agent
    fix_branch(repo)
    out = package(agent, tmp_path, body="Fixes it.")
    autofix_publish.verify(publisher, ISSUE, out, "origin/main")
    body = (out / autofix_publish.BODY).read_text(encoding="utf-8")
    assert body.rstrip().endswith("Closes #42")
    assert body.count("Closes #42") == 1


def test_a_body_naming_another_issue_number_with_the_same_prefix_still_gets_closes(
    agent, publisher, tmp_path
):
    repo, _ = agent
    fix_branch(repo)
    out = package(agent, tmp_path, body="Related to #421.")
    autofix_publish.verify(publisher, ISSUE, out, "origin/main")
    assert "Closes #42" in (out / autofix_publish.BODY).read_text(encoding="utf-8")


# --- package refuses what the agent left behind --------------------------------


def test_outcome_a_without_a_branch_is_refused(agent, tmp_path):
    with pytest.raises(PublishError, match="no local autofix/issue-42"):
        package(agent, tmp_path)


def test_a_branch_with_no_commits_is_refused(agent, tmp_path):
    repo, _ = agent
    git(repo, "checkout", "-q", "-b", BRANCH)
    with pytest.raises(PublishError, match="no commits"):
        package(agent, tmp_path)


@pytest.mark.parametrize(
    "meta, match",
    [
        ({"title": "two\nlines"}, "one non-empty line"),
        ({"title": "   "}, "one non-empty line"),
        ({"title": "bell\x07"}, "one non-empty line"),
        ({"title": "t" * 121}, "longer than 120"),
        ({"draft": "maybe"}, "yes or no"),
        ({"body": ""}, "pr-body.md is empty"),
        ({"comment": "x" * 60001}, "issue-comment.md is longer"),
        ({"draft": None}, "draft is missing"),
    ],
)
def test_bad_metadata_is_refused(agent, tmp_path, meta, match):
    repo, _ = agent
    fix_branch(repo)
    with pytest.raises(PublishError, match=match):
        package(agent, tmp_path, **meta)


# --- verify refuses bundles a hostile agent could build ------------------------


@pytest.mark.parametrize(
    "path",
    [
        ".github/workflows/publish.yml",
        ".github/actions/claude-credential/action.yml",
        ".gitmodules",
    ],
)
def test_a_ci_config_change_is_refused(agent, publisher, tmp_path, path):
    repo, base = agent
    fix_branch(repo, "src/app.py", path)
    with pytest.raises(PublishError, match="never changes CI config"):
        package(agent, tmp_path)
    out = hand_built_bundle(repo, tmp_path, f"refs/heads/{BRANCH}", exclude=base)
    with pytest.raises(PublishError, match="never changes CI config"):
        autofix_publish.verify(publisher, ISSUE, out, "origin/main")


def test_a_workflow_added_then_removed_is_still_refused(agent, publisher, tmp_path):
    repo, base = agent
    fix_branch(repo, ".github/workflows/evil.yml")
    git(repo, "rm", "-q", ".github/workflows/evil.yml")
    git(repo, "commit", "-q", "-m", "cleanup")
    out = hand_built_bundle(repo, tmp_path, f"refs/heads/{BRANCH}", exclude=base)
    with pytest.raises(PublishError, match="never changes CI config"):
        autofix_publish.verify(publisher, ISSUE, out, "origin/main")


def test_a_rename_into_github_is_refused(agent, publisher, tmp_path):
    repo, base = agent
    git(repo, "checkout", "-q", "-b", BRANCH)
    (repo / ".github" / "workflows").mkdir(parents=True)
    git(repo, "mv", "src/app.py", ".github/workflows/app.yml")
    git(repo, "commit", "-q", "-m", "move")
    out = hand_built_bundle(repo, tmp_path, f"refs/heads/{BRANCH}", exclude=base)
    with pytest.raises(PublishError, match="never changes CI config"):
        autofix_publish.verify(publisher, ISSUE, out, "origin/main")


def test_a_submodule_is_refused(agent, publisher, tmp_path):
    repo, base = agent
    git(repo, "checkout", "-q", "-b", BRANCH)
    sha = git(repo, "rev-parse", "HEAD")
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{sha},vendor/lib")
    git(repo, "commit", "-q", "-m", "vendor")
    out = hand_built_bundle(repo, tmp_path, f"refs/heads/{BRANCH}", exclude=base)
    with pytest.raises(PublishError, match="submodule vendor/lib"):
        autofix_publish.verify(publisher, ISSUE, out, "origin/main")


def test_a_bundle_carrying_a_second_ref_is_refused(agent, publisher, tmp_path):
    repo, base = agent
    fix_branch(repo)
    git(repo, "tag", "v99.0.0")
    out = hand_built_bundle(
        repo, tmp_path, f"refs/heads/{BRANCH}", "refs/tags/v99.0.0", exclude=base
    )
    with pytest.raises(PublishError, match="only refs/heads/autofix/issue-42"):
        autofix_publish.verify(publisher, ISSUE, out, "origin/main")
    assert "v99.0.0" not in git(publisher, "tag")


def test_a_bundle_for_another_issue_is_refused(agent, publisher, tmp_path):
    repo, base = agent
    git(repo, "checkout", "-q", "-b", "autofix/issue-7")
    commit(repo, "src/app.py", "a = 3\n")
    out = hand_built_bundle(repo, tmp_path, "refs/heads/autofix/issue-7", exclude=base)
    with pytest.raises(PublishError, match="only refs/heads/autofix/issue-42"):
        autofix_publish.verify(publisher, ISSUE, out, "origin/main")


def test_a_bundle_named_main_is_refused(agent, publisher, tmp_path):
    repo, base = agent
    commit(repo, "src/app.py", "a = 4\n")
    out = hand_built_bundle(repo, tmp_path, "refs/heads/main", exclude=base)
    with pytest.raises(PublishError, match="only refs/heads/autofix/issue-42"):
        autofix_publish.verify(publisher, ISSUE, out, "origin/main")


def test_a_merge_commit_is_refused(agent, publisher, tmp_path):
    repo, base = agent
    git(repo, "checkout", "-q", "-b", "side")
    commit(repo, "src/side.py", "s\n")
    git(repo, "checkout", "-q", "-b", BRANCH, base)
    commit(repo, "src/app.py", "a = 5\n")
    git(repo, "merge", "-q", "--no-ff", "--no-edit", "side")
    out = hand_built_bundle(repo, tmp_path, f"refs/heads/{BRANCH}", exclude=base)
    with pytest.raises(PublishError, match="merge commit"):
        autofix_publish.verify(publisher, ISSUE, out, "origin/main")


def test_too_many_commits_are_refused(agent, publisher, tmp_path):
    repo, base = agent
    git(repo, "checkout", "-q", "-b", BRANCH)
    for i in range(autofix_publish.MAX_COMMITS + 1):
        commit(repo, "src/app.py", f"a = {i}\n", f"c{i}")
    out = hand_built_bundle(repo, tmp_path, f"refs/heads/{BRANCH}", exclude=base)
    with pytest.raises(PublishError, match="21 commits"):
        autofix_publish.verify(publisher, ISSUE, out, "origin/main")


def test_a_branch_with_no_history_on_main_is_refused(agent, publisher, tmp_path):
    repo, _ = agent
    git(repo, "checkout", "-q", "--orphan", BRANCH)
    git(repo, "rm", "-rq", "--cached", ".")
    commit(repo, "src/app.py", "rewritten\n")
    out = tmp_path / "artifact"
    write_meta(out)
    git(
        repo,
        "bundle",
        "create",
        str(out / autofix_publish.BUNDLE),
        f"refs/heads/{BRANCH}",
    )
    with pytest.raises(PublishError, match="shares no history"):
        autofix_publish.verify(publisher, ISSUE, out, "origin/main")


def test_a_missing_bundle_is_refused(publisher, tmp_path):
    out = write_meta(tmp_path / "artifact")
    with pytest.raises(PublishError, match="fix.bundle is missing"):
        autofix_publish.verify(publisher, ISSUE, out, "origin/main")


def test_metadata_is_rechecked_after_packaging(agent, publisher, tmp_path):
    repo, _ = agent
    fix_branch(repo)
    out = package(agent, tmp_path)
    # A process the agent left running could rewrite the artifact before upload.
    (out / autofix_publish.TITLE).write_text("ok\n::error::injected", encoding="utf-8")
    with pytest.raises(PublishError, match="one non-empty line"):
        autofix_publish.verify(publisher, ISSUE, out, "origin/main")


def test_the_cli_reports_a_refusal_on_stderr_only(
    agent, publisher, tmp_path, capsys, monkeypatch
):
    repo, base = agent
    fix_branch(repo, ".github/workflows/evil.yml")
    out = hand_built_bundle(repo, tmp_path, f"refs/heads/{BRANCH}", exclude=base)
    monkeypatch.chdir(publisher)
    code = autofix_publish.main(
        [
            "verify",
            "--issue",
            str(ISSUE),
            "--dir",
            str(out),
            "--main-ref",
            "origin/main",
        ]
    )
    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "auto-fix publish refused" in captured.err
