#!/usr/bin/env python3
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Scope and hand over the guide-drift check (claude-guide-drift.yml).

Usage:
  guide_drift.py scope   --repo R --base-sha SHA --fallback-days N --out FILE --summary FILE
  guide_drift.py package --branch B --base SHA --meta-dir DIR --out DIR
  guide_drift.py verify  --branch B --dir DIR --main-ref REF

``scope`` lists the PRs merged since the check's last successful run that touched
either app, so Claude reads a short worklist instead of the whole history. It
prints ``count=N``; zero means there is nothing to check.

``package`` and ``verify`` move Claude's guide edits from its read-only job to the
job that pushes them, the same way ``util/autofix_publish.py`` does for auto-fix.
``verify`` runs where the write token is, trusts nothing from the agent's runner,
and refuses any commit that touches a file other than an existing app-guide page.
Model text goes only to files, never to stdout, where a line could act as a
workflow command.

stdlib + git + gh only.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from recent_changes import (  # noqa: E402  pylint: disable=wrong-import-position
    excerpt,
    fetch_prs,
    read_commits,
    resolve_range,
)

#: Code whose user-visible changes the desktop app guide must describe.
DESKTOP_PREFIXES = ("src/gaia/apps/webui/src/", "src/gaia/ui/")
DESKTOP_FILES = ("src/gaia/apps/webui/main.cjs", "src/gaia/apps/webui/preload.cjs")
#: Code whose user-visible changes the terminal app guide must describe.
TUI_PREFIXES = ("tui/",)

#: The only files the agent may change: existing pages of the two app guides.
GUIDE_PAGE = re.compile(r"^docs/guides/(agent-ui|tui)(\.mdx|/[A-Za-z0-9._-]+\.mdx)$")
GUIDE_PREFIXES = ("docs/guides/agent-ui", "docs/guides/tui")

BRANCH = re.compile(r"^guide-drift/[0-9]+$")
MAX_COMMITS = 10
MAX_PATHS_SHOWN = 15
MAX_TITLE_CHARS = 120
MAX_BODY_CHARS = 60000
GIT_TIMEOUT_S = 120
BUNDLE = "guides.bundle"
TITLE = "pr-title.txt"
BODY = "pr-body.md"
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


class PublishError(Exception):
    """The edits can't be published as they stand; the message says why."""


# ----------------------------------------------------------------------
# scope
# ----------------------------------------------------------------------


def apps_touched(paths: list[str]) -> list[str]:
    """Which apps' code a commit changed: ``desktop``, ``terminal``, both or none."""
    apps = []
    if any(p.startswith(DESKTOP_PREFIXES) or p in DESKTOP_FILES for p in paths):
        apps.append("desktop")
    if any(p.startswith(TUI_PREFIXES) for p in paths):
        apps.append("terminal")
    return apps


def is_app_path(path: str) -> bool:
    return bool(apps_touched([path]))


def render_scope(commits: list[dict], prs: dict[int, dict], description: str) -> str:
    lines = [
        "# App changes to check against the guides",
        "",
        f"Covers {description}. Oldest first. Each entry touched the "
        "desktop app (`src/gaia/apps/webui/`, `src/gaia/ui/`) or the terminal app "
        "(`tui/`). Only the app paths are listed.",
        "",
    ]
    for commit in reversed(commits):
        pr = prs.get(commit["pr"]) if commit["pr"] else None
        ref = f"#{commit['pr']}" if commit["pr"] else commit["sha"][:9]
        app_paths = [p for p in commit["paths"] if is_app_path(p)]
        guide_paths = [p for p in commit["paths"] if p.startswith(GUIDE_PREFIXES)]
        shown = app_paths[:MAX_PATHS_SHOWN]
        more = len(app_paths) - len(shown)
        lines.append(f"## {ref} {pr['title'] if pr else commit['subject']}")
        lines.append(f"App: {', '.join(commit['apps'])}. Commit `{commit['sha'][:9]}`.")
        body = excerpt(pr["body"]) if pr else ""
        if body:
            lines.append(body)
        lines.append(
            "Paths: "
            + ", ".join(f"`{p}`" for p in shown)
            + (f" (+{more} more)" if more > 0 else "")
        )
        lines.append(
            "Guide pages it changed: "
            + (", ".join(f"`{p}`" for p in guide_paths) or "none")
        )
        lines.append("")
    return "\n".join(lines)


def scope(
    repo: str, base_sha: str, fallback_days: int, out: Path, summary: Path
) -> int:
    selector, description, exact = resolve_range(base_sha, fallback_days)
    commits = []
    for commit in read_commits(selector):
        commit["apps"] = apps_touched(commit["paths"])
        if commit["apps"]:
            commits.append(commit)
    prs, not_read = fetch_prs(repo, commits) if commits else ({}, 0)
    out.write_text(render_scope(commits, prs, description), encoding="utf-8")
    with summary.open("a", encoding="utf-8") as fh:
        fh.write(
            f"**App changes to check:** {len(commits)} merged change(s); covers "
            f"{description}.\n\n"
        )
    if not exact:
        print(
            f"::warning title=Guide drift window is approximate::Covering {description}."
        )
    if not_read:
        print(
            f"::warning title=Guide drift worklist truncated::{not_read} older PRs show "
            "only their commit subject."
        )
    print(f"count={len(commits)}")
    return 0


# ----------------------------------------------------------------------
# package / verify
# ----------------------------------------------------------------------


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=GIT_TIMEOUT_S,
    )
    if result.returncode != 0:
        raise PublishError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def check_branch(branch: str) -> None:
    if not BRANCH.match(branch):
        raise PublishError(f"{branch!r} is not a guide-drift/<run id> branch")


def check_commits(repo: Path, base: str, tip: str, main_ref: str) -> None:
    """A short, linear run of commits on base that edits existing guide pages only."""
    if (
        subprocess.run(
            ["git", "merge-base", "--is-ancestor", base, tip],
            cwd=repo,
            capture_output=True,
            check=False,
            timeout=GIT_TIMEOUT_S,
        ).returncode
        != 0
    ):
        raise PublishError(f"the guide branch does not build on {base}")
    commits = git(repo, "rev-list", f"{base}..{tip}").split()
    if not commits:
        raise PublishError("the guide branch has no commits on top of its base")
    if len(commits) > MAX_COMMITS:
        raise PublishError(
            f"the guide branch has {len(commits)} commits; at most {MAX_COMMITS}"
        )
    if git(repo, "rev-list", "--merges", f"{base}..{tip}").split():
        raise PublishError("the guide branch contains a merge commit")
    # Per commit, not the net diff: a file added then removed still lands in history.
    raw = git(repo, "log", "--format=", "--raw", "--no-renames", "-z", f"{base}..{tip}")
    fields = [f for f in raw.split("\0") if f]
    for meta, path in zip(fields[::2], fields[1::2]):
        parts = meta.lstrip(":").split()
        modes, status = parts[:2], parts[-1]
        if not GUIDE_PAGE.match(path):
            raise PublishError(
                f"the guide branch touches {path}; only guide pages may change"
            )
        if status != "M" or "100644" not in modes[1:]:
            raise PublishError(
                f"the guide branch adds, deletes or re-modes {path}; it may only edit "
                "existing pages"
            )
        if (
            subprocess.run(
                ["git", "cat-file", "-e", f"{main_ref}:{path}"],
                cwd=repo,
                capture_output=True,
                check=False,
                timeout=GIT_TIMEOUT_S,
            ).returncode
            != 0
        ):
            raise PublishError(f"{path} is not a page on {main_ref}")


def read_meta(meta_dir: Path) -> dict[str, str]:
    def text(name: str) -> str:
        path = meta_dir / name
        if not path.is_file():
            raise PublishError(f"{name} is missing from {meta_dir}")
        return path.read_text(encoding="utf-8")

    title = text(TITLE).strip()
    if not title or "\n" in title or CONTROL_CHARS.search(title):
        raise PublishError(f"{TITLE} must be one non-empty line of plain text")
    if len(title) > MAX_TITLE_CHARS:
        raise PublishError(f"{TITLE} is longer than {MAX_TITLE_CHARS} characters")
    body = text(BODY).strip()
    if not body:
        raise PublishError(f"{BODY} is empty")
    if len(body) > MAX_BODY_CHARS:
        raise PublishError(f"{BODY} is longer than {MAX_BODY_CHARS} characters")
    return {TITLE: title, BODY: body}


def write_meta(meta: dict[str, str], out: Path) -> None:
    for name, value in meta.items():
        (out / name).write_text(value + "\n", encoding="utf-8")


def package(repo: Path, branch: str, base: str, meta_dir: Path, out: Path) -> None:
    check_branch(branch)
    tip = git(repo, "rev-parse", "--verify", f"refs/heads/{branch}").strip()
    check_commits(repo, base, tip, base)
    meta = read_meta(meta_dir)
    out.mkdir(parents=True, exist_ok=True)
    git(repo, "bundle", "create", str(out / BUNDLE), f"refs/heads/{branch}", f"^{base}")
    write_meta(meta, out)


def verify(repo: Path, branch: str, artifact: Path, main_ref: str) -> None:
    check_branch(branch)
    bundle = artifact / BUNDLE
    if not bundle.is_file():
        raise PublishError(f"{BUNDLE} is missing from {artifact}")
    heads = git(repo, "bundle", "list-heads", str(bundle)).split("\n")
    refs = [line.split()[1] for line in heads if line.strip()]
    if refs != [f"refs/heads/{branch}"]:
        raise PublishError(f"the bundle must carry only refs/heads/{branch}")
    git(repo, "bundle", "verify", "--quiet", str(bundle))
    git(
        repo,
        "-c",
        "transfer.fsckObjects=true",
        "fetch",
        "--no-tags",
        str(bundle),
        f"refs/heads/{branch}:refs/heads/{branch}",
    )
    tip = git(repo, "rev-parse", f"refs/heads/{branch}").strip()
    try:
        base = git(repo, "merge-base", tip, main_ref).strip()
    except PublishError as e:
        raise PublishError(f"the guide branch shares no history with {main_ref}") from e
    check_commits(repo, base, tip, main_ref)
    write_meta(read_meta(artifact), artifact)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sc = sub.add_parser("scope")
    sc.add_argument("--repo", required=True)
    sc.add_argument("--base-sha", default="")
    sc.add_argument("--fallback-days", type=int, default=7)
    sc.add_argument("--out", type=Path, required=True)
    sc.add_argument("--summary", type=Path, required=True)
    pack = sub.add_parser("package")
    pack.add_argument("--branch", required=True)
    pack.add_argument("--base", required=True)
    pack.add_argument("--meta-dir", type=Path, required=True)
    pack.add_argument("--out", type=Path, required=True)
    ver = sub.add_parser("verify")
    ver.add_argument("--branch", required=True)
    ver.add_argument("--dir", type=Path, required=True)
    ver.add_argument("--main-ref", required=True)
    args = parser.parse_args(argv)
    if args.command == "scope":
        return scope(
            args.repo, args.base_sha, args.fallback_days, args.out, args.summary
        )
    repo = Path.cwd()
    try:
        if args.command == "package":
            package(repo, args.branch, args.base, args.meta_dir, args.out)
        else:
            verify(repo, args.branch, args.dir, args.main_ref)
    except PublishError as e:
        print(f"guide-drift publish refused: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
