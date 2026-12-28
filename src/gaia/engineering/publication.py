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
from gaia.engineering.findings import AREAS, REPRODUCTIONS, SYMPTOMS, Finding
from gaia.engineering.privacy import check_public
from gaia.engineering.repository import OFFICIAL_REMOTE, repository_lock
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
        symptom = REPRODUCTIONS.get(finding.code, SYMPTOMS[finding.symptom])
        scope = f"## Synthetic reproduction\n\n{symptom}\n\n{exercise}"
    lines = []
    for check in record["checks"]:
        suite = check["suite"]
        passed = check["passed"]
        if (
            suite not in CHECKS
            or check["status"] != "passed"
            or type(passed) is not int
            or not 0 < passed < 1_000_000
            or check.get("failed") != 0
        ):
            raise ValueError("Invalid verification record")
        if suite in ("regression", "ui_regression", "native_regression"):
            lines.append(f"- Reproduced {passed} failing tests on the original source")
        elif suite == "mail_privacy":
            lines.append(
                "- Checked that a failed read keeps the message ID private and permits the next read"
            )
        else:
            lines.append(f"- {suite} passed {passed} checks")
    if not lines:
        raise ValueError("Verification is missing")
    changed = record.get("changed_expectations", 0)
    if type(changed) is not int or not 0 <= changed < 1_000_000:
        raise ValueError("Invalid verification record")
    if changed:
        lines.append(
            f"- Existing expected values changed in {changed} assertions. Review the intended behavior."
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
    owner = preflight.account()
    owner.require_fork()
    payload = dict(
        **candidate.review(),
        author=owner.login,
        email=owner.email,
        remote=f"https://github.com/{owner.login}/gaia.git",
        target="amd/gaia:main",
        branch=candidate.branch,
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
    except RuntimeError as exc:
        if "shallow update" in str(exc).lower():
            raise RuntimeError(
                "The fork lacks the repair base. Sync the fork with amd/gaia on GitHub "
                "and retry this review. GAIA does not update your main branch."
            ) from exc
        raise RuntimeError(
            "Could not confirm the push. Check GitHub authentication and fork access before retrying."
        ) from exc


def _pull_request(repairs, review, commit):
    head = f"{review['author']}:{review['branch']}"
    # Recover a successful create whose response was lost, never create a second PR.
    rows = json.loads(
        preflight.github("api", f"repos/amd/gaia/pulls?state=all&head={head}&base=main")
    )
    if rows:
        if (
            len(rows) != 1
            or rows[0]["head"]["sha"] != commit
            or rows[0]["state"] != "open"
        ):
            raise RuntimeError(
                "The contribution branch already belongs to a different or closed pull request"
            )
        url = rows[0]["html_url"]
    else:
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
            raise PermissionError("The approved commit changed")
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
