# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Freeze and recheck an exact, reviewable Git tree without touching the real index."""

from __future__ import annotations

import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from gaia.engineering.privacy import check_patch, check_public
from gaia.engineering.repository import Repository, repair_branch

SAFE_PATH = re.compile(
    r"(?:src/gaia|hub/skills|cpp/(?:src|include|tests|agents/gaiacpp)|tests/(?:unit|integration)|docs/guides)/"
    r"(?:[a-zA-Z0-9_-][a-zA-Z0-9_.-]*/)*[a-zA-Z0-9_-][a-zA-Z0-9_.-]*"
    r"\.(?:py|cpp|cc|h|hpp|ts|tsx|css|md|mdx)"
)
SHA = re.compile(r"[a-f0-9]{40}")
MAX_FILES = 16
MAX_PATCH = 128 * 1024
MAX_FILE = 2 * 1024 * 1024
DIFF = ("--no-ext-diff", "--no-textconv", "--no-color", "--no-renames")


@dataclass(frozen=True)
class Candidate:
    key: str
    base: str
    tree: str
    files: tuple[str, ...]
    diff: str

    @property
    def branch(self):
        return repair_branch(self.key)

    def review(self) -> dict:
        return dict(
            fix_id=self.key,
            base=self.base,
            revision=self.tree,
            files=list(self.files),
            diff=self.diff,
        )

    def export(self, repo: Repository, folder: Path):
        export_tree(repo, self.tree, folder)


def export_tree(repo: Repository, revision: str, folder: Path):
    """Materialize only the reviewed Git objects. No .git, ignored files, profile or live installation."""
    if not SHA.fullmatch(revision) or folder.exists():
        raise ValueError("A candidate needs an empty destination")
    folder.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(dir=repo.root) as tmp:
        env = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
        args = (
            "-C",
            str(folder),
            "--git-dir",
            str(repo.repo),
            "--work-tree",
            str(folder),
        )
        repo.git(*args, "read-tree", revision, extra_env=env)
        repo.git(*args, "checkout-index", "--all", extra_env=env)


def _check_source(repo: Repository, key: str, base: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{32}", key) or not SHA.fullmatch(base):
        raise ValueError("Invalid repair revision")
    repo._check_repo()
    folder = repo.root / "worktrees" / key
    if (
        not folder.is_dir()
        or folder.resolve() != folder
        or (folder / ".git").is_symlink()
    ):
        raise ValueError("Missing or redirected repair worktree")
    args = ("-C", str(folder))
    # Ask Git for all four values together. The symbolic flag only applies
    # to the final HEAD and a detached checkout cannot name this branch.
    source = repo.git(
        *args,
        "rev-parse",
        "--path-format=absolute",
        "--git-common-dir",
        "HEAD",
        f"refs/gaia/bases/{key}",
        "--symbolic-full-name",
        "HEAD",
    ).splitlines()
    if (
        len(source) != 4
        or Path(source[0]).resolve() != repo.repo
        or source[1:] != [base, base, f"refs/heads/{repair_branch(key)}"]
    ):
        raise ValueError(
            "The repair branch, history or source changed. Start a fresh repair."
        )
    if repo.git(*args, "diff", "--cached", "--name-only", *DIFF, base):
        raise ValueError("A repair with staged changes cannot be published")
    return folder


def _validate_path(folder: Path, name: str):
    if not SAFE_PATH.fullmatch(name) or any(p.endswith(".") for p in name.split("/")):
        raise ValueError("Only source, tests, skills and guides can be reviewed")
    check_public(name)
    path = folder / name
    if (
        not path.is_file()
        or path.is_symlink()
        or path.resolve() != path
        or path.stat().st_size > MAX_FILE
        or path.stat().st_nlink != 1
    ):
        raise ValueError(
            "Only regular source files up to 2 MiB are supported. No links or deletions."
        )
    data = path.read_bytes()
    if b"\0" in data:
        raise ValueError("Binary files cannot be published")
    data.decode("utf-8")


def capture(repo: Repository, key: str, base: str) -> Candidate:
    """Construct an isolated index from the pinned base and explicit candidate files only."""
    folder = _check_source(repo, key, base)
    args = ("-C", str(folder))
    with tempfile.TemporaryDirectory(dir=repo.root) as tmp:
        env = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}

        def git(*op):
            return repo.git(*args, *op, extra_env=env, raw=True)

        changed = repo.git(*args, "diff", "--name-only", "-z", *DIFF, base, raw=True)
        new = repo.git(
            *args, "ls-files", "--others", "--exclude-standard", "-z", raw=True
        )
        git("read-tree", base)
        files = tuple(sorted(set((changed + new).split("\0")) - {""}))
        if not 1 <= len(files) <= MAX_FILES:
            raise ValueError("A repair must change between 1 and 16 source files")
        for name in files:
            _validate_path(folder, name)
        git("add", "--", *files)
        tree = git("write-tree").strip()
        # Check the staged objects too. Attribute filters and races must never
        # turn a safe file selection into a different patch or an executable.
        rows = git("diff", "--cached", "--raw", "--no-abbrev", "-z", *DIFF, base).split(
            "\0"
        )
        if not SHA.fullmatch(tree) or tuple(rows[1::2]) != files:
            raise ValueError(
                "The candidate changed while the snapshot was being prepared"
            )
        for row in rows[:-1:2]:
            old, new_mode, _, _, change = row.split()
            if (
                new_mode not in ("100644", "100755")
                or (change == "A" and new_mode != "100644")
                or (change == "M" and old != ":" + new_mode)
                or change not in ("A", "M")
            ):
                raise ValueError("Executable and file mode changes are not permitted")
        patch = git("diff", "--cached", "--unified=3", *DIFF, base)
        if (
            not patch
            or len(patch.encode("utf-8")) > MAX_PATCH
            or "Binary files " in patch
        ):
            raise ValueError("A repair must have a text patch of at most 128 KiB")
        # Git terminates patch lines with LF only. splitlines() would split
        # again at embedded Unicode and control characters, losing the suffix.
        check_patch(
            "\n".join(line[1:] for line in patch.split("\n") if line.startswith("+"))
        )
        git("diff", "--cached", "--check", *DIFF, base)
        return Candidate(key, base, tree, files, patch)


def current(repairs, key: str, revision: str | None = None) -> Candidate:
    """A person's approval and the test verdict are both tied to the worker's original tree."""
    record = repairs.get(key)
    if (
        record["coder"] != "gaia"
        or record.get("committed") is not False
        or not record.get("revision")
        or record.get("status")
        not in ("edited", "checking", "verified", "failed_checks", "publishing")
    ):
        raise ValueError("This repair has no reviewable GAIA patch")
    candidate = capture(repairs.service.repository, key, record["base"])
    if candidate.tree != record["revision"] or (
        revision is not None and revision != candidate.tree
    ):
        raise ValueError(
            "The repair changed. Start a new repair before reviewing, testing or publishing."
        )
    return candidate
