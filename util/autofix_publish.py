# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Hand an auto-fix branch from the read-only agent job to the job that pushes it.

Usage:
  autofix_publish.py package --issue N --base SHA --meta-dir DIR --out DIR
  autofix_publish.py verify  --issue N --dir DIR --main-ref REF

The auto-fix agent runs with a read-only token, so it commits locally and writes
its PR title, body, draft flag and issue comment to META-DIR. ``package`` checks
that branch and bundles it with the metadata. ``verify`` runs in the job that holds
the write token: it trusts nothing from the agent's runner, so it re-checks the
bundle from scratch and leaves ``autofix/issue-N`` ready to push. Model text is
untrusted, so it goes only to files, never to stdout, where a line could act as a
workflow command.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

MAX_COMMITS = 20
GIT_TIMEOUT_S = 120
MAX_TITLE_CHARS = 120
MAX_BODY_CHARS = 60000
BUNDLE = "fix.bundle"
TITLE = "pr-title.txt"
BODY = "pr-body.md"
DRAFT = "draft"
COMMENT = "issue-comment.md"
# CI config changes are refused outright; every other file still needs a human to
# read the diff before CI runs on the branch, since CI runs it with repo secrets.
FORBIDDEN_PREFIXES = (".github/",)
FORBIDDEN_FILES = (".gitmodules",)
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


class PublishError(Exception):
    """The fix can't be published as it stands; the message says why."""


def branch_name(issue: int) -> str:
    return f"autofix/issue-{issue}"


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


def is_ancestor(repo: Path, older: str, newer: str) -> bool:
    return (
        subprocess.run(
            ["git", "merge-base", "--is-ancestor", older, newer],
            cwd=repo,
            capture_output=True,
            check=False,
            timeout=GIT_TIMEOUT_S,
        ).returncode
        == 0
    )


def check_commits(repo: Path, base: str, tip: str) -> None:
    """The branch is a short, linear run of commits on base that leaves CI config alone."""
    if not is_ancestor(repo, base, tip):
        raise PublishError(f"the fix branch does not build on the base commit {base}")
    commits = git(repo, "rev-list", f"{base}..{tip}").split()
    if not commits:
        raise PublishError("the fix branch has no commits on top of the base commit")
    if len(commits) > MAX_COMMITS:
        raise PublishError(
            f"the fix branch has {len(commits)} commits; an auto-fix allows {MAX_COMMITS}"
        )
    if git(repo, "rev-list", "--merges", f"{base}..{tip}").split():
        raise PublishError("the fix branch contains a merge commit")
    # Per commit, not the net diff: a file added then removed still lands in history.
    raw = git(repo, "log", "--format=", "--raw", "--no-renames", "-z", f"{base}..{tip}")
    fields = [f for f in raw.split("\0") if f]
    for meta, path in zip(fields[::2], fields[1::2]):
        modes = meta.lstrip(":").split()[:2]
        if path.startswith(FORBIDDEN_PREFIXES) or path in FORBIDDEN_FILES:
            raise PublishError(
                f"the fix touches {path}; auto-fix never changes CI config"
            )
        if "160000" in modes:
            raise PublishError(f"the fix changes the submodule {path}")


def read_meta(meta_dir: Path, issue: int) -> dict[str, str]:
    """The PR title, body, draft flag and issue comment, each checked."""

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
    draft = text(DRAFT).strip()
    if draft not in ("yes", "no"):
        raise PublishError(f"{DRAFT} must say yes or no")
    body = text(BODY).strip()
    comment = text(COMMENT).strip()
    for name, value in ((BODY, body), (COMMENT, comment)):
        if not value:
            raise PublishError(f"{name} is empty")
        if len(value) > MAX_BODY_CHARS:
            raise PublishError(f"{name} is longer than {MAX_BODY_CHARS} characters")
    if not re.search(rf"#{issue}\b", body):
        body += f"\n\nCloses #{issue}"
    return {TITLE: title, BODY: body, DRAFT: draft, COMMENT: comment}


def write_meta(meta: dict[str, str], out: Path) -> None:
    for name, value in meta.items():
        (out / name).write_text(value + "\n", encoding="utf-8")


def package(repo: Path, issue: int, base: str, meta_dir: Path, out: Path) -> None:
    branch = branch_name(issue)
    try:
        tip = git(repo, "rev-parse", "--verify", f"refs/heads/{branch}").strip()
    except PublishError as e:
        raise PublishError(f"outcome A, but there is no local {branch} branch") from e
    check_commits(repo, base, tip)
    meta = read_meta(meta_dir, issue)
    out.mkdir(parents=True, exist_ok=True)
    git(repo, "bundle", "create", str(out / BUNDLE), f"refs/heads/{branch}", f"^{base}")
    write_meta(meta, out)


def verify(repo: Path, issue: int, artifact: Path, main_ref: str) -> None:
    branch = branch_name(issue)
    bundle = artifact / BUNDLE
    if not bundle.is_file():
        raise PublishError(f"{BUNDLE} is missing from {artifact}")
    heads = git(repo, "bundle", "list-heads", str(bundle)).split("\n")
    refs = [line.split()[1] for line in heads if line.strip()]
    if refs != [f"refs/heads/{branch}"]:
        raise PublishError(f"the bundle must carry only refs/heads/{branch}")
    git(repo, "bundle", "verify", "--quiet", str(bundle))
    # Fetch into the branch without checking it out: nothing from the fix runs here.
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
        raise PublishError(f"the fix branch shares no history with {main_ref}") from e
    # Every commit the push would add is checked, whatever the bundle claimed.
    check_commits(repo, base, tip)
    write_meta(read_meta(artifact, issue), artifact)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="command", required=True)
    pack = sub.add_parser("package")
    pack.add_argument("--issue", type=int, required=True)
    pack.add_argument("--base", required=True)
    pack.add_argument("--meta-dir", type=Path, required=True)
    pack.add_argument("--out", type=Path, required=True)
    ver = sub.add_parser("verify")
    ver.add_argument("--issue", type=int, required=True)
    ver.add_argument("--dir", type=Path, required=True)
    ver.add_argument("--main-ref", required=True)
    args = parser.parse_args(argv)
    repo = Path.cwd()
    try:
        if args.command == "package":
            package(repo, args.issue, args.base, args.meta_dir, args.out)
        else:
            verify(repo, args.issue, args.dir, args.main_ref)
    except PublishError as e:
        print(f"auto-fix publish refused: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
