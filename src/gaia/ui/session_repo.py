# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The git view of a chat: branch, uncommitted work, pull request and worktree.

Reads cover the repositories of the folders a chat works in and of the files
it changed, whoever changed them: GAIA, a shell command or the user's editor.
Commits, branches, pushes and pull requests are the agent's work in the chat;
the few calls here that change a repository need ``confirmed`` from a dialog
and are refused while the repository is in the middle of a merge or rebase.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from gaia.agents.tools import shell_tools
from gaia.automations.checks import program_on_path
from gaia.logger import get_logger

from . import session_environment, session_git
from .database import ChatDatabase
from .session_git import GitActionError

logger = get_logger(__name__)

# No file-watcher command or diff driver a repository configures may run on a
# read, and a read never takes the index lock from the agent's own git.
# Reads run unasked: the repo's fsmonitor and hooks never start for them.
_READ = [
    "-c",
    "core.fsmonitor=false",
    "-c",
    f"core.hooksPath={os.devnull}",
    "-c",
    "core.quotepath=false",
]
# The user's color and prefix settings would change the text parsed and re-applied.
_SAFE_DIFF = [
    "--no-ext-diff",
    "--no-textconv",
    "--no-color",
    "--src-prefix=a/",
    "--dst-prefix=b/",
    # A submodule is named, never entered: its own config was not checked.
    "--ignore-submodules=dirty",
    "--submodule=short",
]
_EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
_WORK_SOURCES = {"added", "working_folder", "approved", "allowed_paths"}
_MAX_FILES = 300
# A worktree of a large repository writes every one of its files.
_CHECKOUT_TIMEOUT_S = 600
_MAX_DIFF_CHARS = 400_000
_COUNT_UNTRACKED_BYTES = 512_000
_NUL = "\x00"
_WORKTREES_KEY = "git_worktrees"
_TRUSTED_KEY = "git_trusted_repos"
_AUTOFIX_KEY = "git_autofix"
AUTOFIX_LIMIT = 6
_AUTOFIX_HANDLED_MAX = 500
# Keys for a state of the pull request, not for something a person wrote.
_AUTOFIX_STATE_KEYS = ("checks:", "conflicts:")
_FEEDBACK_MAX = 30
# `gh pr list` sends at most this many of a pull request's checks.
_LISTED_CHECKS_MAX = 100
_RUNNING = {"EXPECTED", "IN_PROGRESS", "PENDING", "QUEUED", "REQUESTED", "WAITING"}
_FEEDBACK_BODY_MAX = 2000
_TRUSTED_ASSOCIATIONS = {"OWNER", "MEMBER", "COLLABORATOR"}
# One per process: the settings below are each one JSON value read, changed and written back.
_SETTINGS_LOCK = threading.RLock()
_INCLUDE_DEPTH = 5
_INCLUDE_MISSING = b"\x00missing\x00"
# A pull request read longer ago than this says nothing about now.
_PR_SEEN_MAX_AGE_S = 30 * 60
_GITHUB = re.compile(r"github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?/?$", re.I)
_RESERVED = {"con", "prn", "aux", "nul"} | {
    f"{d}{n}" for d in ("com", "lpt") for n in range(1, 10)
}
_OWN_REMOTES = ("upstream", "origin")
_OPERATIONS = (
    ("rebase-merge", "rebase"),
    ("rebase-apply", "rebase"),
    ("MERGE_HEAD", "merge"),
    ("CHERRY_PICK_HEAD", "cherry-pick"),
    ("REVERT_HEAD", "revert"),
    ("BISECT_LOG", "bisect"),
)
_PR_FIELDS = (
    "number,title,state,isDraft,url,reviewDecision,mergeable,mergeStateStatus,"
    "headRefName,baseRefName,headRepositoryOwner,isCrossRepository,"
    "statusCheckRollup,additions,deletions,changedFiles,updatedAt,headRefOid,author"
)
_AUTHOR = "author { login __typename } authorAssociation viewerDidAuthor body url"
_FEEDBACK_QUERY = (
    "query($owner: String!, $name: String!, $number: Int!) {"
    " repository(owner: $owner, name: $name) { pullRequest(number: $number) {"
    f" comments(last: 50) {{ nodes {{ id {_AUTHOR} createdAt isMinimized }} }}"
    f" reviews(last: 30) {{ nodes {{ id {_AUTHOR} state submittedAt }} }}"
    " reviewThreads(last: 50) { nodes { id isResolved isOutdated path line"
    f" comments(last: 20) {{ nodes {{ id {_AUTHOR} createdAt }} }} }} }}"
    " } } }"
)

# The last pull request read per (repository, branch); the chat list shows it
# without going to the network.
_PR_SEEN: Dict[Tuple[str, str], Dict[str, Any]] = {}


def _key(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def _real(path: str) -> str:
    """*path* as git names it: links, junctions and drive aliases resolved."""
    return os.path.realpath(path)


def _rel(path: str, root: str) -> str:
    return os.path.relpath(_real(path), _real(root)).replace(os.sep, "/")


def _config_print(root: str) -> Optional[str]:
    """A fingerprint of the repository's settings that are not plain.

    Plain ones, such as the upstream `git push --set-upstream` records, can
    change without asking again. None when git's view of the repository can't
    be read. Files the config includes count by their content.
    """
    not_plain = shell_tools._git_config_not_plain(root)
    files = shell_tools._git_config_files(root)
    if not_plain is None or files is None:
        return None
    digest = hashlib.sha256(_NUL.join(sorted(not_plain)).encode("utf-8"))
    for config in files:
        _hash_includes(digest, config, 1)
    return digest.hexdigest()


def _hash_includes(digest: Any, config: Path, depth: int) -> None:
    """Add the bytes of every file *config* includes, followed to a few levels."""
    if depth > _INCLUDE_DEPTH:
        return
    values = shell_tools._git_config_includes(config)
    if values is None:
        # Git can't parse it; its bytes are already in the print, so mark it and stop.
        digest.update(_INCLUDE_MISSING)
        return
    for value in values:
        target = Path(os.path.expanduser(value))
        if not target.is_absolute():
            target = config.parent / target
        digest.update(f"{_NUL}{target}{_NUL}".encode("utf-8", "surrogateescape"))
        try:
            digest.update(target.read_bytes())
        except OSError:
            # Missing or unreadable now; its appearing later changes the print.
            digest.update(_INCLUDE_MISSING)
            continue
        _hash_includes(digest, target, depth + 1)


def _trusted(db: ChatDatabase) -> Dict[str, str]:
    raw = db.get_setting(_TRUSTED_KEY)
    if not raw:
        return {}
    try:
        return dict(json.loads(raw))
    except ValueError as e:
        raise GitActionError(
            f"GAIA's list of repositories you trusted is unreadable ({e})."
        ) from e


def needs_trust(db: ChatDatabase, root: str) -> bool:
    """Whether git would start a program this repository's config names.

    A filter, an external diff, a signing program or an alias set in a
    repository's own config runs when git reads it. Such a repository is read
    only after the user said to, and asks again when one of those settings
    changes.
    """
    if shell_tools._git_repo_config_is_plain(root):
        return False
    fingerprint = _config_print(root)
    return fingerprint is None or _trusted(db).get(_key(root)) != fingerprint


def trust(
    db: ChatDatabase, session: Dict[str, Any], root: str, confirmed: bool
) -> Dict[str, Any]:
    """Let GAIA run git in *root* as its config stands now."""
    if not confirmed:
        raise GitActionError("The repository was not trusted: it was not confirmed.")
    known = next((r for r in chat_repos(db, session) if _key(r) == _key(root)), None)
    if known is None:
        raise GitActionError(f"{root} is not a repository this chat works in.")
    fingerprint = _config_print(known)
    if fingerprint is None:
        raise GitActionError(f"{known} has no git config GAIA can read.")
    with _SETTINGS_LOCK:
        trusted = _trusted(db)
        trusted[_key(known)] = fingerprint
        db.set_setting(_TRUSTED_KEY, json.dumps(trusted))
    logger.info("The user trusted the git config of %s", known)
    return {"root": known}


def _git(
    root: str, *args: str, ok: Tuple[int, ...] = (0,), literal: bool = True
) -> str:
    return session_git._run(
        [session_git._git_exe(), "--no-optional-locks", *_READ, *args],
        root,
        ok_codes=ok,
        literal=literal,
    )


def _git_write(root: str, *args: str, timeout: float = session_git._TIMEOUT_S) -> str:
    # No write here may run the repository's hooks unasked.
    return session_git._run(
        [session_git._git_exe(), "-c", f"core.hooksPath={os.devnull}", *args],
        root,
        timeout=timeout,
    )


# ── which repositories ──────────────────────────────────────────────────


def chat_repos(db: ChatDatabase, session: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Repository root -> the chat's folders in it and the files it changed there."""
    session_id = session["id"]
    repos: Dict[str, Dict[str, Any]] = {}
    by_key: Dict[str, str] = {}

    def repo_for(folder: str) -> Optional[Dict[str, Any]]:
        root = session_git._toplevel(folder)
        if root is None:
            return None
        root = by_key.setdefault(_key(root), root)
        return repos.setdefault(root, {"folders": [], "chat_files": []})

    folders = [
        e
        for e in session_environment.describe(db, session)["folders"]
        if e["kind"] == "folder" and e["source"] in _WORK_SOURCES
    ]
    # A chat given a folder works there, not where GAIA happened to start.
    if any(e["source"] == "added" for e in folders):
        folders = [e for e in folders if e["source"] in ("added", "approved")]
    for entry in sorted(folders, key=lambda e: e["source"] != "added"):
        repo = repo_for(entry["path"])
        if repo is not None:
            repo["folders"].append(entry["path"])
    for path in session_git._changed_by_chat(db, session_id):
        parent = session_git._existing_parent(path)
        repo = repo_for(parent) if parent else None
        if repo is not None:
            repo["chat_files"].append(path)
    return repos


def _require_repo(
    db: ChatDatabase, session: Dict[str, Any], root: str
) -> Tuple[str, Dict[str, Any]]:
    """*root* as the chat knows it; refuses a repository outside the chat."""
    for known, info in chat_repos(db, session).items():
        if _key(known) == _key(root):
            if needs_trust(db, known):
                raise GitActionError(
                    f"{known} sets git options that run a program. Trust the "
                    "repository in the Git section first."
                )
            return known, info
    raise GitActionError(f"{root} is not a repository this chat works in.")


def _pathspecs(root: str, folders: List[str]) -> List[str]:
    """Limit a read to the chat's folders when the repository starts above them."""
    if not folders or any(_key(_real(f)) == _key(_real(root)) for f in folders):
        return []
    return [_rel(f, root) for f in folders]


# ── status ──────────────────────────────────────────────────────────────


def _parse_status(out: str) -> Tuple[Dict[str, str], List[Dict[str, Any]]]:
    head: Dict[str, str] = {}
    files: List[Dict[str, Any]] = []
    tokens = out.split(_NUL)
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        i += 1
        if not tok:
            continue
        if tok.startswith("# "):
            name, _, value = tok[2:].partition(" ")
            head[name] = value
            continue
        kind = tok[0]
        old_path = None
        if kind == "?":
            files.append(_file(tok[2:], "untracked", False, True))
            continue
        if kind == "1":
            fields = tok.split(" ", 8)
            xy, path = fields[1], fields[8]
        elif kind == "2":
            fields = tok.split(" ", 9)
            xy, path = fields[1], fields[9]
            old_path = tokens[i] if i < len(tokens) else None
            i += 1
        elif kind == "u":
            fields = tok.split(" ", 10)
            files.append(_file(fields[10], "conflicted", False, True))
            continue
        else:
            continue
        if "D" in xy:
            change = "deleted"
        elif xy[0] == "A":
            change = "added"
        elif "R" in xy or "C" in xy:
            change = "renamed"
        else:
            change = "modified"
        entry = _file(path, change, xy[0] != ".", xy[1] != ".")
        entry["submodule"] = fields[2].startswith("S")
        entry["old_path"] = old_path
        files.append(entry)
    return head, files


def _file(path: str, change: str, staged: bool, unstaged: bool) -> Dict[str, Any]:
    return {
        "path": path,
        "old_path": None,
        "change": change,
        "staged": staged,
        "unstaged": unstaged,
        "additions": None,
        "deletions": None,
        "from_chat": False,
        "submodule": False,
    }


def _numstat(out: str) -> Dict[str, Tuple[Optional[int], Optional[int]]]:
    """Path -> (added, removed) lines; (None, None) for a binary file."""
    counts: Dict[str, Tuple[Optional[int], Optional[int]]] = {}
    tokens = out.split(_NUL)
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        i += 1
        parts = tok.split("\t", 2)
        if len(parts) < 3:
            continue
        added, removed, path = parts
        if path == "":
            # A rename: the old and new names follow as their own fields.
            path = tokens[i + 1] if i + 1 < len(tokens) else ""
            i += 2
        counts[path] = (
            None if added == "-" else int(added),
            None if removed == "-" else int(removed),
        )
    return counts


def _line_count(path: Path) -> Optional[int]:
    """Lines in a new text file; None when it is binary, large or unreadable."""
    try:
        if path.stat().st_size > _COUNT_UNTRACKED_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in data[:8192]:
        return None
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def _main_root(common_dir: Path) -> Path:
    """The main checkout of a repository, or its git folder when it has none (bare)."""
    return common_dir.parent if common_dir.name == ".git" else common_dir


def _git_dirs(root: str) -> Tuple[Path, Path]:
    out = _git(
        root, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir"
    ).splitlines()
    return Path(out[0]), Path(out[1])


def _remotes(root: str) -> List[Dict[str, Any]]:
    remotes = []
    for name in _git(root, "remote").split():
        if name.startswith("-"):
            # git would read it as an option wherever a ref is passed.
            logger.warning(
                "Ignoring remote %r of %s: its name is an option", name, root
            )
            continue
        url = _git(root, "remote", "get-url", name, ok=(0, 2)).strip()
        match = _GITHUB.search(url)
        remotes.append(
            {
                "name": name,
                "slug": f"{match.group(1)}/{match.group(2)}" if match else None,
            }
        )
    # `upstream` is the project a fork's pull requests go to; without one, origin.
    order = {"upstream": 0, "origin": 1}
    return sorted(remotes, key=lambda r: (order.get(r["name"], 2), r["name"]))


def _ref_exists(root: str, ref: str) -> bool:
    return bool(_git(root, "rev-parse", "--verify", "-q", ref, ok=(0, 1)))


def _base(root: str, remotes: List[Dict[str, Any]]) -> Optional[Dict[str, str]]:
    """The branch a pull request from here would target."""
    for remote in remotes:
        name = remote["name"]
        ref = _git(
            root,
            "symbolic-ref",
            "--short",
            "-q",
            f"refs/remotes/{name}/HEAD",
            ok=(0, 1),
        )
        # A default branch renamed on the remote leaves its HEAD on a ref that is gone.
        if ref and _ref_exists(root, f"refs/remotes/{ref}"):
            return {"ref": ref, "branch": ref.split("/", 1)[1]}
        for branch in ("main", "master"):
            if _ref_exists(root, f"refs/remotes/{name}/{branch}"):
                return {"ref": f"{name}/{branch}", "branch": branch}
    for branch in ("main", "master"):
        if _ref_exists(root, f"refs/heads/{branch}"):
            return {"ref": branch, "branch": branch}
    return None


def _revision(ref: str) -> str:
    """*ref* as an argument git can only read as a revision, never an option."""
    if ref.startswith("-"):
        raise GitActionError(
            f"The ref {ref!r} starts with '-', which git would read as an option. "
            "Rename that branch or remote."
        )
    return ref


def _ahead_behind(root: str, other: str) -> Tuple[int, int]:
    out = _git(
        root, "rev-list", "--left-right", "--count", f"{_revision(other)}...HEAD"
    )
    behind, ahead = out.split()
    return int(ahead), int(behind)


def _published(
    root: str, branch: str, upstream: Optional[str], remotes: List[Dict[str, Any]]
) -> Optional[str]:
    """The remote copy of *branch*, e.g. ``fork/my-branch``, once it was pushed."""
    if upstream and upstream.startswith("-"):
        # On a remote `_remotes` left out; git would read it as an option.
        upstream = None
    if upstream and upstream.split("/", 1)[-1] == branch:
        return upstream
    for remote in remotes:
        if _ref_exists(root, f"refs/remotes/{remote['name']}/{branch}"):
            return f"{remote['name']}/{branch}"
    # A single-branch clone keeps no tracking ref for other branches; the push still set these.
    tracked = _git(root, "config", "--get", f"branch.{branch}.remote", ok=(0, 1))
    merge = _git(root, "config", "--get", f"branch.{branch}.merge", ok=(0, 1))
    if merge == f"refs/heads/{branch}" and tracked in [r["name"] for r in remotes]:
        return f"{tracked}/{branch}"
    return None


def _push_remote(
    root: str,
    branch: str,
    published: Optional[str],
    upstream: Optional[str],
    remotes: List[Dict[str, Any]],
) -> Optional[str]:
    names = [r["name"] for r in remotes]
    if not names:
        return None
    for key in (f"branch.{branch}.pushRemote", "remote.pushDefault"):
        configured = _git(root, "config", "--get", key, ok=(0, 1))
        if configured in names:
            return configured
    for ref in (published, upstream):
        if ref and ref.split("/", 1)[0] in names:
            return ref.split("/", 1)[0]
    return "origin" if "origin" in names else names[0]


def _operation(git_dir: Path) -> Optional[str]:
    for marker, name in _OPERATIONS:
        if (git_dir / marker).exists():
            return name
    return None


def _managed_worktrees(db: ChatDatabase) -> List[Dict[str, str]]:
    raw = db.get_setting(_WORKTREES_KEY)
    if not raw:
        return []
    try:
        return list(json.loads(raw))
    except ValueError as e:
        raise GitActionError(
            f"GAIA's list of worktrees it created is unreadable ({e})."
        ) from e


def _repo_status(
    db: ChatDatabase,
    root: str,
    info: Dict[str, Any],
    every_file: bool = False,
) -> Dict[str, Any]:
    """One repository's state; *every_file* lists past the display limit, uncounted."""
    specs = _pathspecs(root, info["folders"])
    out = _git(
        root,
        "status",
        "--porcelain=v2",
        "--branch",
        "-z",
        "--untracked-files=all",
        # Never enter a submodule: its own config was not checked.
        "--ignore-submodules=dirty",
        "--",
        *specs,
    )
    head, files = _parse_status(out)
    initial = head.get("branch.oid") == "(initial)"
    detached = head.get("branch.head") == "(detached)"
    branch = head.get("branch.head") or "HEAD"
    upstream = head.get("branch.upstream")
    if upstream and not _ref_exists(root, f"refs/remotes/{upstream}"):
        upstream = None  # configured, but that branch is gone from the remote
    sha = None if initial else _git(root, "rev-parse", "--short", "HEAD")

    counts = (
        {}
        if initial
        else _numstat(
            _git(
                root, "diff", "HEAD", "--numstat", "-z", "-M", *_SAFE_DIFF, "--", *specs
            )
        )
    )
    if not initial:
        # Git lists a file whose line endings alone differ on disk; it has no change to show.
        files = [
            f
            for f in files
            if f["change"] != "modified" or f["staged"] or f["path"] in counts
        ]
    chat = {_key(_rel(f, root)) for f in info["chat_files"]}
    files.sort(key=lambda f: (f["change"] != "conflicted", f["path"].lower()))
    shown = files if every_file else files[:_MAX_FILES]
    for entry in shown:
        if entry["change"] == "untracked" or initial:
            # Reading each new file is the slow part, so only the listed ones are counted.
            if not every_file:
                entry["additions"] = _line_count(Path(root) / entry["path"])
                entry["deletions"] = 0 if entry["additions"] is not None else None
        elif entry["path"] in counts:
            entry["additions"], entry["deletions"] = counts[entry["path"]]
        entry["from_chat"] = _key(entry["path"]) in chat

    remotes = _remotes(root)
    base = _base(root, remotes)
    published = None if detached else _published(root, branch, upstream, remotes)
    ahead = behind = None
    # Without a tracking ref (single-branch clone) there is nothing local to count against.
    if published and not initial and _ref_exists(root, f"refs/remotes/{published}"):
        ahead, behind = _ahead_behind(root, published)
    base_state = None
    if base and not initial:
        base_ahead, base_behind = _ahead_behind(root, base["ref"])
        base_state = {**base, "ahead": base_ahead, "behind": base_behind}
    git_dir, common_dir = _git_dirs(root)
    linked = _key(str(git_dir)) != _key(str(common_dir))
    main_root = str(_main_root(common_dir)) if linked else root
    push_remote = (
        None if detached else _push_remote(root, branch, published, upstream, remotes)
    )
    github = next(
        (r["slug"] for r in remotes if r["name"] == push_remote and r["slug"]),
        next((r["slug"] for r in remotes if r["slug"]), None),
    )
    last = None
    if not initial:
        subject, when = _git(root, "log", "-1", "--format=%s%x00%ct").split(_NUL)
        last = {"sha": sha, "subject": subject, "at": int(when)}
    managed = any(_key(w["path"]) == _key(root) for w in _managed_worktrees(db))
    ignored = _ignored_files(root) if managed else []
    return {
        "root": root,
        "name": Path(main_root).name.removesuffix(".git"),
        "branch": sha if detached else branch,
        "detached": detached,
        "initial": initial,
        "head": sha,
        "upstream": upstream,
        "published": published,
        "ahead": ahead,
        "behind": behind,
        "base": base_state,
        "on_base": bool(base and not detached and branch == base["branch"]),
        "remotes": remotes,
        "push_remote": push_remote,
        "github": github,
        "gh": program_on_path("gh") is not None,
        "operation": _operation(git_dir),
        "worktree": {
            "linked": linked,
            "main_root": main_root,
            "managed": managed,
            # Removing the worktree deletes these too, so the user is shown them.
            "ignored": ignored,
        },
        "last_commit": last,
        "files": shown,
        "more": len(files) - len(shown),
        "totals": {
            "files": len(files),
            "additions": sum(f["additions"] or 0 for f in shown),
            "deletions": sum(f["deletions"] or 0 for f in shown),
            "from_chat": sum(1 for f in shown if f["from_chat"]),
            "conflicted": sum(1 for f in files if f["change"] == "conflicted"),
        },
        "pr_seen": _pr_seen(root, branch),
    }


def _ignored_files(root: str) -> List[str]:
    """Files and folders in *root* that git ignores, single files first."""
    out = _git(
        root,
        "status",
        "--porcelain",
        "-z",
        "--ignored",
        "--untracked-files=normal",
        "--ignore-submodules=dirty",
    )
    found = [tok[3:] for tok in out.split(_NUL) if tok.startswith("!! ")]
    return sorted(found, key=lambda p: (p.endswith("/"), p.lower()))


def _pr_seen(root: str, branch: str) -> Optional[Dict[str, Any]]:
    """The pull request last read for *branch*, while that reading is still recent."""
    seen = _PR_SEEN.get((_key(root), branch))
    if seen is None or time.time() - seen["at"] > _PR_SEEN_MAX_AGE_S:
        return None
    return {k: v for k, v in seen.items() if k != "at"}


def status(db: ChatDatabase, session: Dict[str, Any]) -> Dict[str, Any]:
    """Every repository the chat works in, with its branch and uncommitted work."""
    if program_on_path("git") is None:
        return {
            "available": False,
            "reason": "git_missing",
            "repos": [],
            "untrusted": [],
            "failed": [],
        }
    repos, untrusted, failed = [], [], []
    for root, info in chat_repos(db, session).items():
        if needs_trust(db, root):
            untrusted.append({"root": root, "name": Path(root).name})
            continue
        try:
            repos.append(_repo_status(db, root, info))
        except GitActionError as e:
            # Named beside the others, so one broken repository hides none of them.
            logger.warning("Could not read the git state of %s: %s", root, e)
            failed.append({"root": root, "name": Path(root).name, "error": str(e)})
    return {
        "available": True,
        "reason": None,
        "repos": repos,
        "untrusted": untrusted,
        "failed": failed,
    }


# ── diff ────────────────────────────────────────────────────────────────


def _check_path(
    db: ChatDatabase,
    session_id: str,
    root: str,
    path: str,
    folders: Optional[List[str]] = None,
) -> str:
    """*path* as git names it; refused outside the repository or the chat's *folders*."""
    if not path or os.path.isabs(path) or path.startswith(("-", ":")):
        raise GitActionError(f"{path!r} is not a file in this repository.")
    full = os.path.normpath(os.path.join(root, path))
    if not session_environment.within(full, root) or _key(full) == _key(root):
        raise GitActionError(f"{path!r} is not a file in this repository.")
    if _pathspecs(root, folders or []) and not any(
        session_environment.within(full, f) for f in folders or []
    ):
        raise GitActionError(f"{path} is outside the folders this chat works in.")
    for withheld in session_environment.load(db, session_id)["withheld"]:
        if session_environment.within(full, withheld):
            raise GitActionError(
                f"{path} is in {withheld}, which you removed from this chat."
            )
    return path.replace(os.sep, "/")


def _diff_base(root: str, scope: str) -> str:
    initial = not _ref_exists(root, "HEAD")
    if scope == "working":
        return _EMPTY_TREE if initial else "HEAD"
    if scope == "branch":
        base = _base(root, _remotes(root))
        if base is None or initial:
            raise GitActionError(
                "This repository has no main branch to compare against yet."
            )
        merge_base = _git(root, "merge-base", _revision(base["ref"]), "HEAD", ok=(0, 1))
        if not merge_base:
            raise GitActionError(f"This branch shares no history with {base['ref']}.")
        return merge_base
    raise GitActionError(f"Unknown diff scope {scope!r}.")


def diff_files(
    db: ChatDatabase, session: Dict[str, Any], root: str, scope: str
) -> Dict[str, Any]:
    """The files that differ in *scope*: uncommitted work, or the whole branch."""
    root, info = _require_repo(db, session, root)
    state = _repo_status(db, root, info)
    if scope == "working":
        return {
            "root": root,
            "scope": scope,
            "base": None,
            "files": state["files"],
            "more": state["more"],
        }
    rev = _diff_base(root, scope)
    specs = _pathspecs(root, info["folders"])
    counts = _numstat(
        _git(root, "diff", rev, "--numstat", "-z", "-M", *_SAFE_DIFF, "--", *specs)
    )
    tokens = _git(
        root, "diff", rev, "--name-status", "-z", "-M", *_SAFE_DIFF, "--", *specs
    ).split(_NUL)
    files: List[Dict[str, Any]] = []
    i = 0
    while i < len(tokens):
        code = tokens[i]
        i += 1
        if not code:
            continue
        old_path = None
        if code[0] in "RC":
            old_path, path = tokens[i], tokens[i + 1]
            i += 2
        else:
            path = tokens[i]
            i += 1
        change = {"A": "added", "D": "deleted", "R": "renamed", "C": "renamed"}.get(
            code[0], "modified"
        )
        entry = _file(path, change, False, False)
        entry["old_path"] = old_path
        entry["additions"], entry["deletions"] = counts.get(path, (None, None))
        files.append(entry)
    seen = {f["path"] for f in files}
    files += [
        f
        for f in state["files"]
        if f["change"] == "untracked" and f["path"] not in seen
    ]
    by_path = {f["path"]: f for f in state["files"]}
    for entry in files:
        entry["from_chat"] = by_path.get(entry["path"], {}).get("from_chat", False)
    files.sort(key=lambda f: f["path"].lower())
    return {
        "root": root,
        "scope": scope,
        "base": state["base"]["ref"] if state["base"] else None,
        "files": files[:_MAX_FILES],
        "more": max(0, len(files) - _MAX_FILES),
    }


def diff_file(
    db: ChatDatabase,
    session: Dict[str, Any],
    root: str,
    scope: str,
    path: str,
    old_path: Optional[str] = None,
) -> Dict[str, Any]:
    """One file's unified diff in *scope*; never runs a repository's diff driver."""
    root, info = _require_repo(db, session, root)
    path = _check_path(db, session["id"], root, path, info["folders"])
    rev = _diff_base(root, scope)
    paths = [path]
    if old_path:
        paths.append(_check_path(db, session["id"], root, old_path, info["folders"]))
    tracked = bool(_git(root, "ls-files", "--", path)) or (
        rev != _EMPTY_TREE
        and bool(_git(root, "ls-tree", "--name-only", rev, "--", *paths))
    )
    if tracked:
        text = _git(root, "diff", rev, "-M", *_SAFE_DIFF, "--", *paths)
    else:
        # A file git has never seen: everything in it is new.
        text = _git(
            root, "diff", "--no-index", *_SAFE_DIFF, "--", os.devnull, path, ok=(0, 1)
        )
    binary = "\n@@" not in text and (
        "Binary files" in text or "GIT binary patch" in text
    )
    truncated = len(text) > _MAX_DIFF_CHARS
    if truncated:
        text = text[: text.rfind("\n", 0, _MAX_DIFF_CHARS)]
    return {
        "path": path,
        "unified": "" if binary else text,
        "binary": binary,
        "truncated": truncated,
    }


# ── pull request ────────────────────────────────────────────────────────


def _state_of(result: str) -> str:
    """GAIA's word for a check's GitHub status or conclusion."""
    result = result.upper()
    if result == "SUCCESS":
        return "pass"
    if result == "SKIPPED":
        return "skipped"
    # Cancelled by a concurrency rule or awaiting approval: nothing to fix.
    if result in ("NEUTRAL", "STALE", "CANCELLED", "ACTION_REQUIRED"):
        return "neutral"
    if result in _RUNNING:
        return "pending"
    return "fail"


def _check_state(item: Dict[str, Any]) -> str:
    if item.get("__typename") == "StatusContext":
        return _state_of(item.get("state") or "")
    if (item.get("status") or "").upper() != "COMPLETED":
        return "pending"
    return _state_of(item.get("conclusion") or "")


def _is_whole(rollup: List[Dict[str, Any]]) -> bool:
    """Whether `gh pr list` sent every check, each once."""
    names = {(c.get("workflowName"), c.get("name") or c.get("context")) for c in rollup}
    return len(rollup) < _LISTED_CHECKS_MAX and len(names) == len(rollup)


def _all_checks(root: str, slug: str, number: int) -> List[Dict[str, Any]]:
    """Every check on a pull request, each as it last ran."""
    argv = [_gh(), "pr", "checks", str(number), "--repo", slug]
    proc = session_git._exec([*argv, "--json", "name,workflow,state,link"], root)
    where = f"{slug}#{number}"
    if proc.returncode != 0:
        detail = _gh_failed(proc)
        hint = " Update the GitHub CLI (gh)." if "unknown flag" in detail else ""
        raise GitActionError(
            f"GitHub did not send the checks of {where}: {detail}{hint}"
        )
    try:
        return [
            {
                "name": c["name"],
                "workflow": c.get("workflow") or None,
                "state": _state_of(c["state"]),
                "url": c.get("link") or None,
            }
            for c in json.loads(proc.stdout or "")
        ]
    except (ValueError, KeyError, TypeError) as e:
        raise GitActionError(
            f"GitHub's checks for {where} could not be read: {e}"
        ) from e


def _listed_checks(rollup: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [
        {
            "name": item.get("name") or item.get("context") or "check",
            "workflow": item.get("workflowName") or None,
            "state": _check_state(item),
            "url": item.get("detailsUrl") or item.get("targetUrl") or None,
        }
        for item in rollup
    ]


def _checks(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    order = {"fail": 0, "pending": 1, "pass": 2, "neutral": 3, "skipped": 4}
    items.sort(key=lambda c: (order[c["state"]], c["name"].lower()))
    counts = {state: sum(1 for c in items if c["state"] == state) for state in order}
    if counts["fail"]:
        overall = "fail"
    elif counts["pending"]:
        overall = "pending"
    elif counts["pass"]:
        overall = "pass"
    else:
        overall = "none"
    return {"state": overall, "counts": counts, "items": items}


def _pr_payload(root: str, raw: Dict[str, Any], slug: str) -> Dict[str, Any]:
    rollup = raw.get("statusCheckRollup") or []
    checks = (
        _listed_checks(rollup)
        if _is_whole(rollup)
        else _all_checks(root, slug, raw["number"])
    )
    return {
        "number": raw["number"],
        "title": raw.get("title") or "",
        "url": raw["url"],
        "repo": slug,
        "state": (
            "draft"
            if raw.get("isDraft") and raw["state"] == "OPEN"
            else raw["state"].lower()
        ),
        "review": (raw.get("reviewDecision") or "").lower() or None,
        "conflicts": (raw.get("mergeable") or "").upper() == "CONFLICTING",
        "merge_state": (raw.get("mergeStateStatus") or "").lower() or None,
        "head": raw.get("headRefName"),
        "base": raw.get("baseRefName"),
        "additions": raw.get("additions"),
        "deletions": raw.get("deletions"),
        "files": raw.get("changedFiles"),
        "updated_at": raw.get("updatedAt"),
        "head_sha": raw.get("headRefOid") or None,
        "author": (raw.get("author") or {}).get("login") or None,
        "checks": _checks(checks),
    }


def _unavailable(reason: str, autofix: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "available": False,
        "reason": reason,
        "pr": None,
        "feedback": [],
        "autofix": autofix,
    }


def _gh_failed(proc: Any) -> str:
    """What gh said when it failed; raises when it only needs signing in."""
    detail = (proc.stderr or proc.stdout or "").strip()
    if "gh auth login" in detail or "authentication" in detail.lower():
        raise _NotSignedIn(detail)
    return detail[:400]


def _gh() -> str:
    """The GitHub CLI from PATH, never a `gh` in the folder GAIA runs in."""
    gh = program_on_path("gh")
    if gh is None:
        raise GitActionError(
            "The GitHub CLI (gh) is not on PATH. Install it from "
            "https://cli.github.com and run `gh auth login`."
        )
    return gh


def _find_pr(
    root: str, branch: str, remotes: List[Dict[str, Any]], pushed_to: Optional[str]
) -> Optional[Dict[str, Any]]:
    """The pull request whose head is *branch* in one of this checkout's remotes.

    *pushed_to* is the GitHub repository this branch is pushed to. It is asked
    before remotes added for other people's work.
    """
    gh = _gh()
    pusher = (pushed_to or "").split("/")[0].lower()
    owners = {r["slug"].split("/")[0].lower() for r in remotes if r["slug"]}
    named = [r["slug"] for r in remotes if r["slug"] and r["name"] in _OWN_REMOTES]
    rest = [r["slug"] for r in remotes if r["slug"]]
    first = [pushed_to] if pushed_to in rest else []
    for slug in dict.fromkeys([*named, *first, *rest]):
        proc = session_git._exec(
            [
                gh,
                "pr",
                "list",
                "--repo",
                slug,
                "--head",
                branch,
                "--state",
                "all",
                "--limit",
                "20",
                "--json",
                _PR_FIELDS,
            ],
            root,
        )
        if proc.returncode != 0:
            raise GitActionError(
                f"GitHub did not answer for {slug}: {_gh_failed(proc)}"
            )
        try:
            found = json.loads(proc.stdout or "[]")
        except ValueError as e:
            raise GitActionError(
                f"GitHub's answer for {slug} could not be read: {e}"
            ) from e

        # Another fork may have a branch of the same name; only ours count.
        def owner(p: Dict[str, Any]) -> str:
            return ((p.get("headRepositoryOwner") or {}).get("login") or "").lower()

        # A same-named branch in the other remote is someone else's work unless
        # this checkout has its commits; an open one of ours may be ahead of us.
        mine = [
            p
            for p in found
            if owner(p) in owners
            and ((p["state"] == "OPEN" and owner(p) == pusher) or _has_commit(root, p))
        ]
        if mine:
            mine.sort(key=lambda p: (p["state"] != "OPEN", -p["number"]))
            return _pr_payload(root, mine[0], slug)
    return None


def _has_commit(root: str, pr: Dict[str, Any]) -> bool:
    """Whether the branch here still contains the pull request's last commit.

    A branch name used again for new work would otherwise show the old,
    finished pull request as its own.
    """
    oid = pr.get("headRefOid") or ""
    if not re.fullmatch(r"[0-9a-f]{40,64}", oid):
        return False
    proc = session_git._exec(
        [
            session_git._git_exe(),
            "--no-optional-locks",
            *_READ,
            "merge-base",
            "--is-ancestor",
            oid,
            "HEAD",
        ],
        root,
    )
    return proc.returncode == 0


class _NotSignedIn(Exception):
    pass


def _author(node: Dict[str, Any]) -> Tuple[str, bool]:
    """Who wrote *node*, and whether they may direct work on the repository."""
    who = node.get("author") or {}
    login = who.get("login") or "ghost"
    if who.get("__typename") == "Bot":
        # A workflow can quote text anyone wrote, so a bot never directs work unattended.
        return login, False
    # The signed-in user's own words, which from a fork carry no association.
    mine = node.get("viewerDidAuthor") is True
    return login, mine or node.get("authorAssociation") in _TRUSTED_ASSOCIATIONS


def _capped(text: str) -> str:
    if len(text) <= _FEEDBACK_BODY_MAX:
        return text
    return text[: _FEEDBACK_BODY_MAX - 1] + "…"


def _thread_body(said: List[str]) -> str:
    """A thread's comments as one text; past the limit the oldest go, never the newest."""
    kept: List[str] = []
    room = _FEEDBACK_BODY_MAX
    for text in reversed(said):
        if kept and len(text) + 1 > room:
            break
        kept.insert(0, text)
        room -= len(text) + 1
    if len(kept) < len(said) and room >= 2:
        kept.insert(0, "…")
    return "\n".join(kept)


def _feedback_item(
    kind: str,
    node: Dict[str, Any],
    body: str,
    at: Optional[str],
    path: Optional[str] = None,
    line: Optional[int] = None,
    item_id: Optional[str] = None,
    trusted: Optional[bool] = None,
) -> Dict[str, Any]:
    login, by_author = _author(node)
    if trusted is None:
        trusted = by_author
    return {
        "id": item_id or node["id"],
        "kind": kind,
        "author": login,
        "trusted": trusted,
        "body": _capped(body),
        "path": path,
        "line": line,
        "url": node.get("url") or "",
        "at": at,
        "handled": False,
    }


def _feedback(root: str, pr: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Comments, reviews and open review threads on *pr* its author has not answered."""
    owner, name = pr["repo"].split("/", 1)
    argv = [
        _gh(),
        "api",
        "graphql",
        "-f",
        f"query={_FEEDBACK_QUERY}",
        # -f keeps names as text; -F would read `@file` or turn digits into a number.
        "-f",
        f"owner={owner}",
        "-f",
        f"name={name}",
        "-F",
        f"number={int(pr['number'])}",
    ]
    proc = session_git._exec(argv, root)
    where = f"{pr['repo']}#{pr['number']}"
    if proc.returncode != 0:
        raise GitActionError(
            f"GitHub did not send the review comments of {where}: {_gh_failed(proc)}"
        )
    try:
        answer = json.loads(proc.stdout or "")
        data = answer["data"]["repository"]["pullRequest"]
    except (ValueError, KeyError, TypeError) as e:
        raise GitActionError(
            f"GitHub's review comments for {where} could not be read: {e}"
        ) from e
    if data is None:
        raise GitActionError(f"GitHub has no pull request {where}.")
    mine = (pr.get("author") or "").lower()

    def answered(node: Dict[str, Any]) -> bool:
        return bool(mine) and _author(node)[0].lower() == mine

    items: List[Dict[str, Any]] = []
    for node in (data.get("comments") or {}).get("nodes") or []:
        body = (node.get("body") or "").strip()
        if node.get("isMinimized") or not body or answered(node):
            continue
        items.append(_feedback_item("comment", node, body, node.get("createdAt")))
    for node in (data.get("reviews") or {}).get("nodes") or []:
        body = (node.get("body") or "").strip()
        if node.get("state") == "PENDING" or not body or answered(node):
            continue
        items.append(_feedback_item("review", node, body, node.get("submittedAt")))
    for thread in (data.get("reviewThreads") or {}).get("nodes") or []:
        nodes = (thread.get("comments") or {}).get("nodes") or []
        comments = [c for c in nodes if (c.get("body") or "").strip()]
        if thread.get("isResolved") or not comments or answered(comments[-1]):
            continue
        body = _thread_body(
            [f"{_author(c)[0]}: {(c.get('body') or '').strip()}" for c in comments]
        )
        first = comments[0]
        items.append(
            _feedback_item(
                "thread",
                first,
                body,
                first.get("createdAt"),
                path=thread.get("path"),
                line=thread.get("line"),
                # A new reply is new feedback, so it is not covered by an old claim.
                item_id=f"{thread['id']}:{comments[-1]['id']}",
                # Any reply is part of what GAIA is sent, so each must be trusted.
                trusted=all(_author(c)[1] for c in nodes),
            )
        )
    items.sort(key=lambda i: i["at"] or "")
    return items[-_FEEDBACK_MAX:]


# ── Auto-fix ────────────────────────────────────────────────────────────


def _autofix_key(session_id: str, root: str, branch: str) -> str:
    return json.dumps([session_id, _key(root), branch])


def _pr_id(repo: str, number: int) -> str:
    return f"{repo.lower()}#{number}"


def _autofix_entries(db: ChatDatabase) -> Dict[str, Dict[str, Any]]:
    raw = db.get_setting(_AUTOFIX_KEY)
    if not raw:
        return {}
    try:
        return dict(json.loads(raw))
    except ValueError as e:
        raise GitActionError(f"GAIA's Auto-fix settings are unreadable ({e}).") from e


def _save_autofix(db: ChatDatabase, entries: Dict[str, Dict[str, Any]]) -> None:
    kept = {k: e for k, e in entries.items() if e["enabled"] or e["handled"]}
    db.set_setting(_AUTOFIX_KEY, json.dumps(kept) if kept else None)


def _autofix_entry(
    db: ChatDatabase, session_id: str, root: str, branch: Optional[str]
) -> Dict[str, Any]:
    entry = (
        _autofix_entries(db).get(_autofix_key(session_id, root, branch))
        if branch
        else None
    )
    return {
        "enabled": bool(entry and entry.get("enabled")),
        "handled": list((entry or {}).get("handled") or []),
        "rounds": int((entry or {}).get("rounds") or 0),
        "pr": (entry or {}).get("pr"),
    }


def _autofix_view(
    entry: Dict[str, Any],
    pr: Optional[Dict[str, Any]],
    feedback: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Whether Auto-fix is on, and the one thing it should fix next, if any."""
    enabled, rounds = entry["enabled"], entry["rounds"]
    if pr is not None and entry["pr"] != _pr_id(pr["repo"], pr["number"]):
        # The user agreed to another pull request; this one never inherits the switch.
        enabled = False
    view: Dict[str, Any] = {
        "enabled": enabled,
        "next": None,
        "paused": "attempts" if enabled and rounds >= AUTOFIX_LIMIT else None,
        "rounds": rounds,
        "limit": AUTOFIX_LIMIT,
    }
    if not enabled or rounds >= AUTOFIX_LIMIT:
        return view
    if pr is None or pr["state"] not in ("open", "draft"):
        return view
    handled = set(entry["handled"])
    sha = pr.get("head_sha") or ""
    checks = pr["checks"]
    if pr["conflicts"] and f"conflicts:{sha}" not in handled:
        view["next"] = {"kind": "conflicts", "keys": [f"conflicts:{sha}"]}
    elif (
        checks["state"] == "fail"
        and not checks["counts"]["pending"]
        and f"checks:{sha}" not in handled
    ):
        view["next"] = {"kind": "checks", "keys": [f"checks:{sha}"]}
    else:
        keys = [f["id"] for f in feedback if f["trusted"] and not f["handled"]]
        if keys:
            view["next"] = {"kind": "comments", "keys": keys}
    return view


def _current_branch(root: str, what: str) -> str:
    branch = _git(root, "symbolic-ref", "--short", "-q", "HEAD", ok=(0, 1))
    if not branch:
        raise GitActionError(f"{what}: {root} is not on a branch.")
    return branch


def set_autofix(
    db: ChatDatabase,
    session: Dict[str, Any],
    root: str,
    enabled: bool,
    confirmed: bool,
    pr: Optional[Tuple[str, int]] = None,
) -> Dict[str, Any]:
    """Turn Auto-fix on or off for the branch checked out in *root*.

    *pr* is the repository and number of the pull request the user was shown;
    Auto-fix works on that one only. Turning it on is a standing rule, so it needs ``confirmed``. Its rounds
    start over and a check or conflict still failing is tried again; comments
    GAIA was already sent are not sent twice.
    """
    what = "Auto-fix was not turned on" if enabled else "Auto-fix was not turned off"
    if enabled and not confirmed:
        raise GitActionError(f"{what}: it was not confirmed.")
    if enabled and pr is None:
        raise GitActionError(f"{what}: the request names no pull request.")
    root, _info = _require_repo(db, session, root)
    key = _autofix_key(session["id"], root, _current_branch(root, what))
    with _SETTINGS_LOCK:
        entries = _autofix_entries(db)
        if enabled and pr is not None:
            sent = (entries.get(key) or {}).get("handled") or []
            kept = [k for k in sent if not k.startswith(_AUTOFIX_STATE_KEYS)]
            entries[key] = {
                "enabled": True,
                "handled": kept,
                "rounds": 0,
                "pr": _pr_id(*pr),
            }
        elif key in entries:
            entries[key]["enabled"] = False
        _save_autofix(db, entries)
    logger.info("Auto-fix %s for %s", "on" if enabled else "off", root)
    return {"enabled": enabled}


def claim_autofix(
    db: ChatDatabase,
    session: Dict[str, Any],
    root: str,
    keys: List[str],
    auto: bool = False,
    pr: Optional[Tuple[str, int]] = None,
) -> Dict[str, Any]:
    """Mark *keys* handled, so neither Auto-fix nor the user is sent them again.

    An Auto-fix claim (*auto*) uses one of its rounds; the user's own click does
    not. Off, at its limit or for another pull request (*pr*) than the one the user
    confirmed, an Auto-fix claim takes nothing.
    """
    what = "Nothing was marked handled"
    root, _info = _require_repo(db, session, root)
    key = _autofix_key(session["id"], root, _current_branch(root, what))
    with _SETTINGS_LOCK:
        entries = _autofix_entries(db)
        entry = entries.setdefault(key, {"enabled": False, "handled": [], "rounds": 0})
        handled = list(entry.get("handled") or [])
        new = [k for k in dict.fromkeys(keys) if k not in handled]
        rounds = int(entry.get("rounds") or 0)
        # The limit and the off switch hold here, whatever a window last read.
        if auto and (
            not entry.get("enabled")
            or rounds >= AUTOFIX_LIMIT
            or pr is None
            or entry.get("pr") != _pr_id(*pr)
        ):
            return {"claimed": 0, "keys": [], "rounds": rounds}
        entry["handled"] = (handled + new)[-_AUTOFIX_HANDLED_MAX:]
        entry["rounds"] = rounds + 1 if auto and new else rounds
        _save_autofix(db, entries)
    return {"claimed": len(new), "keys": new, "rounds": entry["rounds"]}


def release_autofix(
    db: ChatDatabase,
    session: Dict[str, Any],
    root: str,
    keys: List[str],
    auto: bool = False,
) -> Dict[str, Any]:
    """Undo a claim whose work was never sent; an Auto-fix claim gets its round back."""
    what = "Nothing was released"
    root, _info = _require_repo(db, session, root)
    key = _autofix_key(session["id"], root, _current_branch(root, what))
    with _SETTINGS_LOCK:
        entries = _autofix_entries(db)
        entry = entries.get(key)
        if entry is None:
            return {"released": 0, "rounds": 0}
        handled = list(entry.get("handled") or [])
        drop = set(keys)
        entry["handled"] = [k for k in handled if k not in drop]
        released = len(handled) - len(entry["handled"])
        entry["rounds"] = int(entry.get("rounds") or 0)
        if auto and entry.get("enabled") and released:
            entry["rounds"] = max(0, entry["rounds"] - 1)
        _save_autofix(db, entries)
    return {"released": released, "rounds": entry["rounds"]}


def forget_session(db: ChatDatabase, session_id: str) -> None:
    """Drop a deleted chat's Auto-fix records."""
    with _SETTINGS_LOCK:
        entries = _autofix_entries(db)
        left = {k: e for k, e in entries.items() if json.loads(k)[0] != session_id}
        if len(left) != len(entries):
            _save_autofix(db, left)


def _forget_autofix(db: ChatDatabase, root: str) -> None:
    with _SETTINGS_LOCK:
        entries = _autofix_entries(db)
        left = {k: e for k, e in entries.items() if json.loads(k)[1] != _key(root)}
        if len(left) != len(entries):
            _save_autofix(db, left)


def pull_request(
    db: ChatDatabase, session: Dict[str, Any], root: str
) -> Dict[str, Any]:
    """The current branch's pull request, its checks, review feedback and Auto-fix state."""
    root, info = _require_repo(db, session, root)
    state = _repo_status(db, root, info)
    on_branch = not (state["detached"] or state["initial"])
    entry = _autofix_entry(
        db, session["id"], root, state["branch"] if on_branch else None
    )
    idle = _autofix_view(entry, None, [])
    if not on_branch:
        return _unavailable("no_branch", idle)
    if not any(r["slug"] for r in state["remotes"]):
        return _unavailable("not_github", idle)
    if session_environment.load(db, session["id"])["internet_off"]:
        return _unavailable("internet_off", idle)
    if not state["gh"]:
        return _unavailable("gh_missing", idle)
    try:
        # A branch never pushed has no pull request of its own in any remote.
        pushed_to = state["github"] if state["published"] else None
        found = _find_pr(root, state["branch"], state["remotes"], pushed_to)
        feedback = (
            _feedback(root, found)
            if found and found["state"] in ("open", "draft")
            else []
        )
    except _NotSignedIn:
        return _unavailable("gh_signed_out", idle)
    handled = set(entry["handled"])
    for item in feedback:
        item["handled"] = item["id"] in handled
    cache_key = (_key(root), state["branch"])
    if found is None:
        _PR_SEEN.pop(cache_key, None)
    else:
        _PR_SEEN[cache_key] = {
            "at": time.time(),
            "number": found["number"],
            "state": found["state"],
            "checks": found["checks"]["state"],
            "conflicts": found["conflicts"] and found["state"] in ("open", "draft"),
            "url": found["url"],
        }
    return {
        "available": True,
        "reason": None,
        "pr": found,
        "feedback": feedback,
        "autofix": _autofix_view(entry, found, feedback),
    }


# ── actions ─────────────────────────────────────────────────────────────


def _ready(
    db: ChatDatabase,
    session: Dict[str, Any],
    root: str,
    confirmed: bool,
    what: str,
    every_file: bool = False,
) -> Tuple[str, Dict[str, Any]]:
    if not confirmed:
        raise GitActionError(f"{what}: it was not confirmed.")
    root, info = _require_repo(db, session, root)
    for withheld in session_environment.load(db, session["id"])["withheld"]:
        if session_environment.within(root, withheld):
            raise GitActionError(
                f"{root} is in {withheld}, which you removed from this chat."
            )
    state = _repo_status(db, root, info, every_file)
    state["folders"] = info["folders"]
    if state["operation"]:
        raise GitActionError(
            f"{what}: a {state['operation']} is in progress in {root}. Finish or "
            "abort it first."
        )
    return root, state


def _valid_branch(root: str, name: str, what: str) -> str:
    name = name.strip()
    if not name or name.startswith("-"):
        raise GitActionError(f"{what}: {name!r} is not a branch name git accepts.")
    proc = session_git._exec(
        [session_git._git_exe(), "check-ref-format", "--branch", name], root
    )
    if proc.returncode != 0:
        raise GitActionError(f"{what}: {name!r} is not a branch name git accepts.")
    if _ref_exists(root, f"refs/heads/{name}"):
        raise GitActionError(f"{what}: a branch named {name} already exists.")
    return name


def split_hunks(diff: str) -> Tuple[str, List[str]]:
    """A one-file diff as its header and its hunks, each starting at its ``@@`` line."""
    lines = diff.split("\n")
    first = next((i for i, line in enumerate(lines) if line.startswith("@@")), None)
    if first is None:
        return diff, []
    hunks: List[List[str]] = []
    for line in lines[first:]:
        if line.startswith("@@"):
            hunks.append([])
        hunks[-1].append(line)
    return "\n".join(lines[:first]), ["\n".join(h) for h in hunks]


def _even(hunk: str) -> str:
    """A hunk with its line endings evened out, to compare with the one shown."""
    return hunk.replace("\r\n", "\n").strip()


def discard_hunk(
    db: ChatDatabase,
    session: Dict[str, Any],
    root: str,
    path: str,
    index: int,
    expected: str,
    confirmed: bool,
) -> Dict[str, Any]:
    """Put one hunk of an uncommitted file back as it is in the last commit.

    *expected* is the hunk as the user saw it; a file that changed since is
    refused, so the lines discarded are always the lines that were shown.
    """
    what = "Nothing was discarded"
    root, state = _ready(db, session, root, confirmed, what, every_file=True)
    path = _check_path(db, session["id"], root, path, state["folders"])
    entry = next((f for f in state["files"] if f["path"] == path), None)
    if entry is None:
        raise GitActionError(f"{what}: {path} has no uncommitted change.")
    if entry["submodule"]:
        raise GitActionError(
            f"{what}: {path} is a submodule; which commit it is on is changed in it."
        )
    if entry["staged"] or entry["change"] not in ("modified", "deleted"):
        raise GitActionError(
            f"{what}: {path} is new, staged or in conflict, so there is no "
            "committed version of these lines to go back to."
        )
    # Bytes, untrimmed: a patch must keep the file's line endings and a final blank line.
    proc = session_git._exec(
        [
            session_git._git_exe(),
            "--no-optional-locks",
            *_READ,
            "diff",
            "HEAD",
            *_SAFE_DIFF,
            "--",
            path,
        ],
        root,
        raw=True,
    )
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace")[:400]
        raise GitActionError(f"{what}: git could not read {path}: {detail}")
    header, hunks = split_hunks(
        proc.stdout.decode("utf-8", "surrogateescape").removesuffix("\n")
    )
    if not 0 <= index < len(hunks) or _even(hunks[index]) != _even(expected):
        raise GitActionError(
            f"{what}: {path} changed since this diff was shown. Refresh it to see the lines as they are now."
        )
    applied = session_git._exec(
        [session_git._git_exe(), "apply", "-R", "--whitespace=nowarn", "-"],
        root,
        stdin=f"{header}\n{hunks[index]}\n".encode("utf-8", "surrogateescape"),
        raw=True,
    )
    if applied.returncode != 0:
        detail = applied.stderr.decode("utf-8", "replace").strip()[:400]
        raise GitActionError(f"{what}: git could not put the lines back: {detail}")
    logger.info("Discarded hunk %d of %s in %s", index, path, root)
    return {"root": root, "path": path, "hunks_left": len(hunks) - 1}


# ── worktrees ───────────────────────────────────────────────────────────


def _slug(branch: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", branch).strip("-.")[:60] or "worktree"
    return f"wt-{slug}" if slug.lower() in _RESERVED else slug


def create_worktree(db: ChatDatabase, repo: str, branch: str) -> Tuple[str, str]:
    """A new branch from the repository's current commit, checked out beside it.

    Returns the worktree and, inside it, the folder that matches *repo*: a
    chat started from ``mono/pkg`` works in the worktree's ``pkg``.

    Raises:
        GitActionError: The folder is not a repository, or git refused.
        EnvironmentChangeError: A chat may not be given the repository.
    """
    what = "No worktree was created"
    target = session_environment.check_folder(repo)
    root = session_git._toplevel(str(target))
    if root is None:
        raise GitActionError(f"{what}: {target} is not in a git repository.")
    if not _ref_exists(root, "HEAD"):
        raise GitActionError(f"{what}: {root} has no commits yet.")
    if needs_trust(db, root):
        raise GitActionError(
            f"{what}: {root} sets git options that run a program. Open a chat "
            "in it and trust the repository in the Git section first."
        )
    branch = _valid_branch(root, branch, what)
    _git_dir, common_dir = _git_dirs(root)
    if common_dir.name != ".git":
        # A submodule's git folder lives inside its parent's; "beside it" has no meaning.
        raise GitActionError(
            f"{what}: {root} keeps its git folder elsewhere (a submodule or a "
            "separate git dir). Create the worktree with git and add that folder."
        )
    main_root = common_dir.parent
    path = main_root.parent / f"{main_root.name}.worktrees" / _slug(branch)
    # Made here, each failing if it exists, so a failure undoes only what is ours.
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.mkdir()
    except FileExistsError as e:
        raise GitActionError(f"{what}: {path} already exists.") from e
    except OSError as e:
        raise GitActionError(f"{what}: {path} could not be made: {e}") from e
    made = None
    try:
        _git_write(root, "branch", "--no-track", branch, "HEAD")
        made = branch
        _git_write(
            root,
            *("worktree", "add", str(path), branch),
            timeout=_CHECKOUT_TIMEOUT_S,
        )
    except GitActionError as e:
        left = _undo_worktree(str(main_root), path, made)
        raise GitActionError(f"{what}: {e}{left}") from e
    with _SETTINGS_LOCK:
        known = [
            w for w in _managed_worktrees(db) if _key(w["path"]) != _key(str(path))
        ]
        known.append({"path": str(path), "repo": str(main_root), "branch": branch})
        db.set_setting(_WORKTREES_KEY, json.dumps(known))
    logger.info("Created worktree %s on %s", path, branch)
    inside = _rel(str(target), root)
    return str(path), str(path if inside == "." else path / inside)


def _undo_worktree(repo: str, path: Path, branch: Optional[str]) -> str:
    """Clear what a failed attempt made; returns what could not be cleared.

    *path* and *branch* (None when it was never made) must be that attempt's own.
    """
    left = []
    if branch is None:
        try:
            path.rmdir()
        except OSError as e:
            logger.warning("Could not remove the unused folder %s: %s", path, e)
    else:
        # Again once the folder is gone: the first try may fail on what is in it.
        for _attempt in range(2):
            try:
                _git_write(repo, "worktree", "remove", "--force", "--force", str(path))
                break
            except GitActionError as e:
                logger.warning("git could not remove the half-made %s: %s", path, e)
                shutil.rmtree(path, ignore_errors=True)
    if path.exists():
        left.append(f"the folder {path}")
    if branch is not None:
        try:
            _git_write(repo, "branch", "-D", branch)
        except GitActionError as e:
            logger.warning("Could not clear branch %s of %s: %s", branch, repo, e)
            left.append(f"the branch {branch}")
    return f" Remove {' and '.join(left)} before trying again." if left else ""


def discard_worktree(db: ChatDatabase, path: str) -> None:
    """Take back a worktree GAIA just created, when its chat could not be made."""
    record = next(
        (w for w in _managed_worktrees(db) if _key(w["path"]) == _key(path)), None
    )
    if record is None:
        return
    _git_write(record["repo"], "worktree", "remove", "--force", path)
    _git_write(record["repo"], "branch", "-D", record["branch"])
    _forget_worktree(db, path)


def _forget_worktree(db: ChatDatabase, path: str) -> None:
    with _SETTINGS_LOCK:
        left = [w for w in _managed_worktrees(db) if _key(w["path"]) != _key(path)]
        db.set_setting(_WORKTREES_KEY, json.dumps(left) if left else None)
    _forget_autofix(db, path)


def remove_worktree(
    db: ChatDatabase,
    session: Dict[str, Any],
    root: str,
    confirmed: bool,
    ignored: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Remove a worktree GAIA created; its branch and commits stay.

    *ignored* are the files git ignores that the user was told go with it; any
    other one there refuses the removal, since nothing else holds a copy.
    """
    what = "The worktree was not removed"
    root, state = _ready(db, session, root, confirmed, what)
    record = next(
        (w for w in _managed_worktrees(db) if _key(w["path"]) == _key(root)), None
    )
    if record is None:
        raise GitActionError(f"{what}: GAIA did not create {root}.")
    if state["totals"]["files"]:
        raise GitActionError(
            f"{what}: it has {state['totals']['files']} uncommitted file(s). Commit "
            "or discard them first."
        )
    untold = [p for p in state["worktree"]["ignored"] if p not in (ignored or [])]
    if untold:
        raise GitActionError(
            f"{what}: it holds files git ignores that would be deleted too: "
            f"{', '.join(untold[:5])}{' and more' if len(untold) > 5 else ''}. "
            "Open the dialog again to see them all."
        )
    if state["detached"] and not _git(
        root,
        "for-each-ref",
        "--count=1",
        "--contains",
        "HEAD",
        "--format=%(refname)",
        *("refs/heads", "refs/remotes", "refs/tags"),
    ):
        raise GitActionError(
            f"{what}: its last commit ({state['head']}) is on no branch or tag and would be "
            "lost. Make a branch from it first."
        )
    _git_write(record["repo"], "worktree", "remove", root)
    _forget_worktree(db, root)
    logger.info("Removed worktree %s; branch %s kept", root, record["branch"])
    return {"root": root, "branch": record["branch"], "repo": record["repo"]}


# ── without starting git ────────────────────────────────────────────────


def quick_head(folder: str) -> Optional[Dict[str, Any]]:
    """The repository and branch *folder* is in, read from ``.git`` directly.

    None when the folder is in no repository.

    Raises:
        GitActionError: A repository is there, but its git folder can't be read.
    """
    try:
        here = Path(folder).resolve()
    except (OSError, ValueError) as e:
        raise GitActionError(f"{folder!r} is not a path this PC can open: {e}") from e
    for root in (here, *here.parents):
        marker = root / ".git"
        try:
            if marker.is_dir():
                git_dir, linked, main_root = marker, False, root
            elif marker.is_file():
                text = marker.read_text(encoding="utf-8", errors="replace").strip()
                if not text.startswith("gitdir:"):
                    raise GitActionError(f"{marker} does not name a git folder.")
                git_dir = (root / text[len("gitdir:") :].strip()).resolve()
                linked = git_dir.parent.name == "worktrees" and len(git_dir.parents) > 2
                main_root = _main_root(git_dir.parents[1]) if linked else root
            else:
                continue
            lines = (
                (git_dir / "HEAD")
                .read_text(encoding="utf-8", errors="replace")
                .splitlines()
            )
        except (OSError, ValueError) as e:
            raise GitActionError(f"Could not read the git folder of {root}: {e}") from e
        head = lines[0].strip() if lines else ""
        if not head:
            raise GitActionError(f"{git_dir / 'HEAD'} is empty.")
        detached = not head.startswith("ref:")
        branch = head[:7] if detached else head.split("refs/heads/", 1)[-1]
        return {
            "root": str(root),
            "name": main_root.name.removesuffix(".git"),
            "main_root": str(main_root),
            "branch": branch,
            "detached": detached,
            "linked": linked,
        }
    return None


def summary(db: ChatDatabase, session_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """Chat id -> repository and branch of its first folder, for the chat list."""
    out: Dict[str, Dict[str, Any]] = {}
    for session_id in session_ids:
        folders = session_environment.load(db, session_id)["folders"]
        if not folders:
            continue
        try:
            head = quick_head(folders[0])
        except GitActionError as e:
            # One chat's broken folder must not blank every other row's branch;
            # that chat's own Git section reports the failure in full.
            logger.warning("No branch shown for chat %s: %s", session_id, e)
            continue
        if head is None:
            continue
        head["pr"] = _pr_seen(head["root"], head["branch"])
        out[session_id] = head
    return out
