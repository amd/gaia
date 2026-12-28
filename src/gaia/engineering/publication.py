# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Publish one verified tree to the active contributor's fork after an exact review.

Only the local UI and an interactive terminal offer this action. No chat tool
takes a destination, commit message, path, approval or publication request.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time

from gaia.engineering import preflight
from gaia.engineering.candidate import SHA, current
from gaia.engineering.checks import VERIFICATION_VERSION
from gaia.engineering.findings import (
    AREAS,
    MAIL_GUIDANCE,
    MAIL_HTTP,
    REPRODUCTIONS,
    SYMPTOMS,
    Finding,
)
from gaia.engineering.privacy import check_public
from gaia.engineering.repository import (
    OFFICIAL_REMOTE,
    ShallowUpdateError,
    repair_branch,
    repository_lock,
)
from gaia.engineering.store import is_json_integer
from gaia.llm.local_only import assert_provider_permitted

URL = re.compile(r"https://github\.com/amd/gaia/pull/[1-9][0-9]*")
CHECKS = {
    "pytest",
    "mail_privacy",
    "gtest",
    "vitest",
    "ui",
    "build",
    "skills",
    "regression",
    "ui_regression",
    "native_regression",
}
_GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

_CHANGE = {
    "empty-guidance": "preserve empty thread guidance",
    "read-limit": "keep read limits clear and private",
    "http-404": "handle HTTP 404 responses",
    "cleanup": "stop background work on exit",
    "disclosure": "omit private input from diagnostics",
    "failed": "handle a failed operation",
    "timeout": "handle timeouts",
    "slow": "reduce delays",
    "repeated": "prevent repeated attempts",
    "empty": "handle empty responses",
    "duplicate": "prevent duplicate results",
    "missing": "handle missing results",
    "layout": "keep content visible",
    "accessibility": "improve keyboard access",
    "unexpected-action": "preserve read-only behavior",
    "feedback": "correct unexpected behavior",
}


def _description(record: dict) -> tuple[str, str]:
    """Use only closed categories and numeric verification results. Never model prose."""
    title = "fix(gaia): correct a source regression"
    scope = "Includes a focused synthetic regression test."
    if record["finding"] != "source":
        finding = Finding.from_code(record["finding"])
        area, exercise = AREAS[finding.area]
        title = f"fix(gaia): {_CHANGE[finding.symptom]} in {area}"
        if finding.code in MAIL_GUIDANCE:
            reproduction = MAIL_GUIDANCE[finding.code]
        elif finding.code in MAIL_HTTP:
            reproduction = MAIL_HTTP[finding.code]
        else:
            symptom = REPRODUCTIONS.get(finding.code, SYMPTOMS[finding.symptom])
            reproduction = f"{symptom}\n\n{exercise}"
        scope = f"## Synthetic reproduction\n\n{reproduction}"
    lines = []
    for check in record["checks"]:
        suite = check["suite"]
        passed = check["passed"]
        if (
            suite not in CHECKS
            or check["status"] != "passed"
            or not is_json_integer(passed)
            or not 0 < passed < 1_000_000
            or not is_json_integer(check.get("failed"))
            or check.get("failed") != 0
        ):
            raise ValueError("Invalid verification record")
        if suite in ("regression", "ui_regression", "native_regression"):
            noun = "test" if passed == 1 else "tests"
            lines.append(f"- Reproduced {passed} failing {noun} on the original source")
        elif suite == "mail_privacy":
            lines.append(
                "- Checked that failed reads keep message and thread IDs out of errors and logs and permit the next read"
            )
        else:
            noun = "check" if passed == 1 else "checks"
            lines.append(f"- {suite} passed {passed} {noun}")
    if not lines:
        raise ValueError("Verification is missing")
    changed = record.get("changed_expectations", 0)
    if not is_json_integer(changed) or not 0 <= changed < 1_000_000:
        raise ValueError("Invalid verification record")
    if changed:
        noun = "assertion" if changed == 1 else "assertions"
        lines.append(
            f"- Existing expected values changed in {changed} {noun}. Review the intended behavior."
        )
    body = scope + "\n\n## Verification\n\n" + "\n".join(lines)
    check_public(title + "\n" + body)
    return title, body


def _require(repairs):
    repairs.require()
    assert_provider_permitted("GitHub")
    if repairs.service.repository.remote != OFFICIAL_REMOTE:
        raise ValueError(
            "Only a managed copy of the official GAIA repository can publish"
        )


def preview(repairs, key: str) -> dict:
    """The approval covers the diff, base, account, branch, message and test summary."""
    _require(repairs)
    record = repairs.get(key)
    if (
        record.get("status") not in ("verified", "publishing")
        or record.get("verification_version") != VERIFICATION_VERSION
        or not record.get("verified")
        or record["verified"] != record.get("revision")
    ):
        raise ValueError("A verified, unchanged repair is required for publication")
    candidate = current(repairs, key, record["verified"])
    title, body = _description(record)
    if record.get("commit") and record["finding"].startswith("mail-read/"):
        # Before v7 a message and a thread shared one category. A recovered
        # push needs the original commit title. Only accept the old constant,
        # never arbitrary text from a local commit or a job file.
        finding = Finding.from_code(record["finding"])
        legacy = f"fix(gaia): {_CHANGE[finding.symptom]} in Reading a thread"
        repo = repairs.service.repository
        subject = repo.git(
            "--git-dir",
            str(repo.repo),
            "show",
            "-s",
            "--format=%s",
            f"refs/gaia/submissions/{key}",
            extra_env=_GIT_ENV,
        )
        if subject == legacy:
            title = legacy
    owner = preflight.account()
    owner.require_fork()
    payload = dict(
        **candidate.review(),
        author=owner.login,
        email=owner.email,
        remote=f"https://github.com/{owner.login}/gaia.git",
        target="amd/gaia:main",
        branch=candidate.branch,
        verification_version=VERIFICATION_VERSION,
        title=title,
        body=body,
        draft=True,
    )
    payload["approval"] = hashlib.sha256(
        json.dumps(payload, sort_keys=True).encode()
    ).hexdigest()
    return payload


def _preflight(review):
    freezes = json.loads(
        preflight.github(
            "pr",
            "list",
            "--repo",
            "amd/gaia",
            "--state",
            "open",
            "--label",
            "stop-the-line",
            "--json",
            "number",
        )
    )
    if freezes != []:
        raise RuntimeError(
            "Check the active stop-the-line freeze before contributing to GAIA"
        )
    if preflight.github(
        "api", f"repos/amd/gaia/compare/{review['base']}...main", "--jq", ".status"
    ) not in ("ahead", "identical"):
        raise ValueError("The base is not in official GAIA main. Start a fresh repair.")


def _commit(repo, review, stamp: int) -> str:
    # No user index, editor, hooks, configured real name, private email, local time zone or signing identity.
    env = dict(_GIT_ENV)
    for role in ("AUTHOR", "COMMITTER"):
        env[f"GIT_{role}_NAME"] = review["author"]
        env[f"GIT_{role}_EMAIL"] = review["email"]
        env[f"GIT_{role}_DATE"] = f"{int(stamp)} +0000"
    commit = repo.git(
        "--git-dir",
        str(repo.repo),
        "-c",
        "commit.gpgSign=false",
        "commit-tree",
        review["revision"],
        "-p",
        review["base"],
        "-m",
        review["title"],
        extra_env=env,
    )
    if not SHA.fullmatch(commit):
        raise RuntimeError("Could not create a GAIA commit")
    return commit


def _push(repo, review, commit):
    remote = review["remote"]
    args = (
        "--git-dir",
        str(repo.repo),
        "-c",
        "credential.helper=",
        "-c",
        "credential.helper=!gh auth git-credential",
        "-c",
        "http.followRedirects=false",
    )
    if repo.git(*args, "ls-remote", "--get-url", remote, extra_env=_GIT_ENV) != remote:
        raise ValueError("The destination must match the reviewed GitHub fork")
    try:
        repo.git(
            *args,
            "push",
            "--no-follow-tags",
            "--recurse-submodules=no",
            remote,
            f"{commit}:refs/heads/{review['branch']}",
            extra_env=_GIT_ENV,
        )
    except ShallowUpdateError as exc:
        raise RuntimeError(
            "The fork lacks the repair base. Sync the fork with amd/gaia on GitHub "
            "and retry this review. GAIA does not update your main branch."
        ) from exc
    except RuntimeError as exc:
        raise RuntimeError(
            "Could not confirm the push. Check GitHub authentication and fork access before retrying."
        ) from exc


def _existing(head, commit, *, include_closed=False):
    """Only a definite empty list means no PR was found for this branch."""
    rows = json.loads(
        preflight.github("api", f"repos/amd/gaia/pulls?state=all&head={head}&base=main")
    )
    if rows == []:
        return None
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise RuntimeError("Cannot confirm the contribution branch")
    row = rows[0]
    states = ("open", "closed") if include_closed else ("open",)
    if (
        not isinstance(row.get("head"), dict)
        or row["head"].get("sha") != commit
        or row.get("state") not in states
        or not isinstance(row.get("html_url"), str)
        or not URL.fullmatch(row["html_url"])
    ):
        raise RuntimeError("The pull request does not match the pending contribution")
    return row["html_url"]


def _pull_request(repairs, review, commit):
    head = f"{review['author']}:{review['branch']}"
    if url := _existing(head, commit):
        return url
    _require(repairs)
    url = preflight.github(
        "pr",
        "create",
        "--draft",
        "--repo",
        "amd/gaia",
        "--base",
        "main",
        "--head",
        head,
        "--title",
        review["title"],
        "--body",
        review["body"],
        timeout=60,
    )
    if not URL.fullmatch(url):
        raise RuntimeError("Could not confirm the GitHub pull request")
    return url


def needs_reconciliation(record: dict) -> bool:
    return (
        record.get("status") == "publishing"
        and record.get("verification_version") != VERIFICATION_VERSION
    )


def reconcile(repairs, key: str) -> dict:
    """Read GitHub after an interrupted publication. Never push or create a PR."""
    _require(repairs)
    with repository_lock(repairs.path(key).with_suffix(".lock")):
        record = repairs.get(key)
        if not needs_reconciliation(record):
            raise ValueError(
                "No interrupted contribution needs a check after an upgrade"
            )
        # The worktree might have changed. Identify the original owner,
        # branch and tree from the pinned commit, without sending a patch.
        repo = repairs.service.repository
        repo._check_repo()
        owner = preflight.account()
        commit = record.get("commit")
        metadata = repo.git(
            "--git-dir",
            str(repo.repo),
            "show",
            "-s",
            "--format=%H%n%an%n%ae%n%cn%n%ce%n%T%n%P",
            f"refs/gaia/submissions/{key}",
            extra_env=_GIT_ENV,
        )
        if metadata.splitlines() != [
            commit,
            owner.login,
            owner.email,
            owner.login,
            owner.email,
            record["revision"],
            record["base"],
        ]:
            raise PermissionError(
                "Use the GitHub account that approved this contribution"
            )
        _require(repairs)
        existing = _existing(
            f"{owner.login}:{repair_branch(key)}", commit, include_closed=True
        )
        _require(repairs)
        if existing:
            return repairs.save(record, status="published", pr=existing)
        # Keep the exact commit, branch and timestamp in case GitHub already
        # accepted the push. Any later publication requires fresh consent.
        record.pop("approval", None)
        return repairs.save(
            record,
            status="edited",
            verified=None,
            verification_version=None,
            checks=[],
            scenes=[],
        )


def publish(repairs, key: str, approval: str) -> dict:
    _require(repairs)
    with repository_lock(repairs.path(key).with_suffix(".lock")):
        record = repairs.get(key)
        if record["status"] == "published":
            if approval != record["approval"]:
                raise PermissionError("The approved review does not match")
            return record
        review = preview(repairs, key)
        if (
            not approval
            or approval != review["approval"]
            or record.get("approval", approval) != approval
        ):
            raise PermissionError(
                "The approved review changed. Review the exact diff and destination again."
            )
        _preflight(review)
        repo = repairs.service.repository
        stamp = record.get("stamp", int(time.time()))
        commit = _commit(repo, review, stamp)
        if commit != record.get("commit", commit):
            raise PermissionError("The approved commit changed. Start a fresh repair.")
        repo.git(
            "--git-dir",
            str(repo.repo),
            "update-ref",
            f"refs/gaia/submissions/{key}",
            commit,
            extra_env=_GIT_ENV,
        )
        repairs.save(
            record, status="publishing", approval=approval, commit=commit, stamp=stamp
        )
        # Only this immutable commit, with one official parent, is reachable from the refspec.
        _require(repairs)
        _push(repo, review, commit)
        _require(repairs)
        url = _pull_request(repairs, review, commit)
        return repairs.save(record, status="published", pr=url)
