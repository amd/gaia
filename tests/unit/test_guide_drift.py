# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The guide-drift check reads the right changes and pushes only guide edits.

The publish job holds a write token and pushes whatever the bundle carries, so
``verify`` is the only thing between a model's edits and a branch on amd/gaia. These
tests run it against real git repos.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "audit" / "guide_drift.py"
BRANCH = "guide-drift/123"


@pytest.fixture(scope="module")
def drift():
    spec = importlib.util.spec_from_file_location("guide_drift", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("paths", "apps"),
    [
        (["src/gaia/apps/webui/src/components/Chat.tsx"], ["desktop"]),
        (["src/gaia/apps/webui/main.cjs"], ["desktop"]),
        (["src/gaia/apps/webui/preload.cjs"], ["desktop"]),
        (["src/gaia/ui/routers/chat.py"], ["desktop"]),
        (["tui/internal/ui/chat/view.go"], ["terminal"]),
        (["tui/x.go", "src/gaia/ui/server.py"], ["desktop", "terminal"]),
        (["src/gaia/apps/webui/package.json", "docs/guides/tui.mdx"], []),
        (["src/gaia/llm/lemonade_client.py"], []),
    ],
)
def test_only_app_code_is_checked(drift, paths, apps):
    assert drift.apps_touched(paths) == apps


def test_the_worklist_lists_app_paths_and_the_guide_pages_already_changed(drift):
    commits = [
        {
            "sha": "a" * 40,
            "subject": "feat(tui): add /guide (#7)",
            "pr": 7,
            "apps": ["terminal"],
            "paths": ["tui/a.go", "util/x.py", "docs/guides/tui.mdx"],
        }
    ]
    prs = {7: {"title": "feat(tui): add /guide", "body": "Opens the guide."}}
    text = drift.render_scope(commits, prs, "the last 7 days")
    assert "## #7 feat(tui): add /guide" in text
    assert (
        "`tui/a.go`" in text
        and "util/x.py" not in text.split("Paths:")[1].split("\n")[0]
    )
    assert "Guide pages it changed: `docs/guides/tui.mdx`" in text


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        encoding="utf-8",
    ).stdout


def _commit(repo: Path, files: dict[str, str], message: str) -> None:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", message)


@pytest.fixture()
def repos(tmp_path: Path):
    """An agent clone with a guide branch, and a publish clone of the same main."""
    agent = tmp_path / "agent"
    agent.mkdir()
    _git(agent, "init", "-q", "-b", "main")
    _commit(
        agent,
        {
            "docs/guides/tui.mdx": "# TUI\n",
            "docs/guides/agent-ui/features.mdx": "# Features\n",
            "util/build_app_help.py": "print('hi')\n",
        },
        "base",
    )
    base = _git(agent, "rev-parse", "HEAD").strip()
    publish = tmp_path / "publish"
    _git(tmp_path, "clone", "-q", str(agent), str(publish))
    _git(agent, "checkout", "-q", "-b", BRANCH)
    meta = tmp_path / "meta"
    meta.mkdir()
    (meta / "pr-title.txt").write_text("docs(guides): fill gaps\n", encoding="utf-8")
    (meta / "pr-body.md").write_text(
        "Users can now read about /guide.\n", encoding="utf-8"
    )
    return agent, publish, base, meta, tmp_path / "out"


def _publish(drift, repos, files: dict[str, str]) -> None:
    agent, publish, base, meta, out = repos
    _commit(agent, files, "guide edits")
    drift.package(agent, BRANCH, base, meta, out)
    drift.verify(publish, BRANCH, out, "origin/main")


def test_an_edit_to_an_existing_guide_page_is_published(drift, repos):
    _publish(drift, repos, {"docs/guides/tui.mdx": "# TUI\n\n## /guide\n"})
    publish = repos[1]
    assert "## /guide" in _git(publish, "show", f"{BRANCH}:docs/guides/tui.mdx")
    assert (repos[4] / "pr-title.txt").read_text(encoding="utf-8").strip()


@pytest.mark.parametrize(
    "files",
    [
        {"util/build_app_help.py": "import os\n"},
        {".github/workflows/x.yml": "on: push\n"},
        {"docs/guides/tui/new-page.mdx": "# New\n"},
        {"docs/guides/chat.mdx": "# Not an app guide\n"},
    ],
    ids=["code", "ci", "new-page", "other-guide"],
)
def test_anything_but_an_existing_guide_page_is_refused(drift, repos, files):
    with pytest.raises(drift.PublishError):
        _publish(drift, repos, files)


def test_a_branch_outside_the_guide_drift_prefix_is_refused(drift, repos):
    agent, _publish_repo, base, meta, out = repos
    with pytest.raises(drift.PublishError):
        drift.package(agent, "main", base, meta, out)


def test_a_multi_line_title_is_refused(drift, repos):
    meta = repos[3]
    (meta / "pr-title.txt").write_text("one\ntwo\n", encoding="utf-8")
    with pytest.raises(drift.PublishError):
        _publish(drift, repos, {"docs/guides/tui.mdx": "# TUI\n\nmore\n"})
