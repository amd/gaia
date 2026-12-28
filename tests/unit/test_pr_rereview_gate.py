# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Contract, preflight, and git-logic tests for the pr-rereview gate (#8576)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "claude.yml"

_needs_posix_bash = pytest.mark.skipif(
    sys.platform == "win32"
    or not (shutil.which("bash") and shutil.which("jq") and shutil.which("git")),
    reason="runs the ubuntu-latest workflow steps via POSIX bash, git, and jq",
)


def _load_jobs() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]


def _step(id_: str) -> dict:
    gate = _load_jobs()["pr-rereview-gate"]
    return next(s for s in gate["steps"] if s.get("id") == id_)


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _parse_github_output(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            values[k] = v
    return values


def _make_fake_gh(
    bin_dir: Path,
    *,
    runs: list[dict],
    artifacts: dict[int, list[bool]],
    verdicts: dict[int, dict],
    fail_runs: bool = False,
) -> Path:
    """Create a fake `gh` binary driven by a JSON fixture file (never interpolated)."""
    fixture = bin_dir / "gh_fixture.json"
    fixture.write_text(
        json.dumps(
            {
                "runs": runs,
                "artifacts": {str(k): v for k, v in artifacts.items()},
                "verdicts": {str(k): v for k, v in verdicts.items()},
                "fail_runs": fail_runs,
            }
        ),
        encoding="utf-8",
    )
    script = bin_dir / "gh"
    script.write_text(
        f"""#!/usr/bin/env bash
set -euo pipefail
FIXTURE={json.dumps(str(fixture))} python3 - <<'PY' "$@"
import json, os, re, subprocess, sys
from pathlib import Path

data = json.loads(Path(os.environ["FIXTURE"]).read_text(encoding="utf-8"))
args = sys.argv[1:]

if args[:1] == ["api"]:
    if data["fail_runs"]:
        sys.stderr.write("HTTP 502: bad gateway\\n")
        raise SystemExit(1)
    endpoint = next(a for a in args[1:] if a.startswith("repos/"))
    jq_filter = args[args.index("--jq") + 1]
    if "/workflows/claude.yml/runs" in endpoint:
        payload = json.dumps({{"workflow_runs": data["runs"]}})
    elif "/artifacts" in endpoint:
        m = re.search(r"/runs/(\\d+)/artifacts", endpoint)
        run_id = m.group(1)
        items = [{{"expired": flag}} for flag in data["artifacts"].get(run_id, [])]
        payload = json.dumps({{"artifacts": items}})
    else:
        raise SystemExit(f"unexpected endpoint: {{endpoint}}")
    out = subprocess.check_output(["jq", "-c", "-r", jq_filter], input=payload, text=True)
    print(out, end="")
elif args[:2] == ["run", "download"]:
    run_id = args[2]
    dest = Path(args[args.index("-D") + 1])
    dest.mkdir(parents=True, exist_ok=True)
    if run_id in data["verdicts"]:
        (dest / "verdict.json").write_text(
            json.dumps(data["verdicts"][run_id]), encoding="utf-8"
        )
else:
    raise SystemExit(f"unexpected gh invocation: {{args}}")
PY
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _run_preflight(
    tmp_path: Path,
    *,
    before: str,
    after: str,
    runs: list[dict],
    artifacts: dict[int, list[bool]],
    verdicts: dict[int, dict],
    pr_number: str = "42",
    head_ref: str = "feat/example",
    head_repo: str = "alice/gaia",
    fail_runs: bool = False,
) -> tuple[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    _make_fake_gh(
        bin_dir,
        runs=runs,
        artifacts=artifacts,
        verdicts=verdicts,
        fail_runs=fail_runs,
    )
    output_file = tmp_path / "preflight_output.txt"
    output_file.write_text("", encoding="utf-8")
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "GITHUB_OUTPUT": str(output_file),
        "GH_TOKEN": "fake",
        "REPO": "amd/gaia",
        "PR_NUMBER": pr_number,
        "HEAD_REF": head_ref,
        "HEAD_REPO": head_repo,
        "BEFORE_SHA": before,
        "AFTER_SHA": after,
    }
    proc = subprocess.run(
        ["bash", "-c", _step("preflight")["run"]],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    return _parse_github_output(output_file)["needs_git"], proc.stdout


def _run_check(
    repo: Path,
    tmp_path: Path,
    *,
    before: str,
    after: str,
    base_ref: str = "main",
) -> str:
    output_file = tmp_path / "check_output.txt"
    output_file.write_text("", encoding="utf-8")
    env = {
        **os.environ,
        "GITHUB_OUTPUT": str(output_file),
        "BASE_REF": base_ref,
        "BEFORE_SHA": before,
        "AFTER_SHA": after,
        "PR_NUMBER": "42",
    }
    subprocess.run(
        ["bash", "-c", _step("check")["run"]],
        cwd=repo,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    return _parse_github_output(output_file)["skip"]


def _init_repo(tmp_path: Path) -> tuple[Path, Path]:
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True)
    work = tmp_path / "work"
    subprocess.run(["git", "clone", str(bare), str(work)], check=True)
    _git(work, "config", "user.email", "test@example.com")
    _git(work, "config", "user.name", "Test User")
    (work / "app.txt").write_text(
        "\n".join(f"line {i}" for i in range(1, 21)) + "\n", encoding="utf-8"
    )
    (work / "REVIEW.md").write_text("# Review rubric v1\n", encoding="utf-8")
    _git(work, "add", "app.txt", "REVIEW.md")
    _git(work, "commit", "-m", "initial")
    _git(work, "push", "-u", "origin", "main")
    return work, bare


def _advance_main(work: Path, rel: str = "other.txt", content: str = "main\n") -> None:
    _git(work, "checkout", "main")
    target = work / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _git(work, "add", rel)
    _git(work, "commit", "-m", f"update {rel}")
    _git(work, "push", "origin", "main")


def _normalized_conditions(expr: str) -> list[str]:
    return [
        line.strip().rstrip("&").strip() for line in expr.splitlines() if line.strip()
    ]


def test_workflow_contract_separates_gate_and_rereview():
    jobs = _load_jobs()
    assert "pr-rereview-gate" in jobs
    gate = jobs["pr-rereview-gate"]
    rereview = jobs["pr-rereview"]

    assert gate["permissions"] == {"contents": "read", "actions": "read"}
    assert gate["concurrency"]["cancel-in-progress"] is True
    assert rereview["concurrency"]["cancel-in-progress"] is True
    assert gate["concurrency"]["group"] != rereview["concurrency"]["group"]
    assert gate["outputs"]["skip"] == "${{ steps.check.outputs.skip || 'false' }}"

    needs = rereview["needs"]
    needs_list = [needs] if isinstance(needs, str) else list(needs)
    assert "pr-rereview-gate" in needs_list

    assert "!cancelled()" in rereview["if"]
    assert "needs.pr-rereview-gate.result == 'success'" in rereview["if"]
    assert "needs.pr-rereview-gate.result == 'failure'" in rereview["if"]
    assert "needs.pr-rereview-gate.outputs.skip != 'true'" in rereview["if"]

    # Every trigger/filter line in pr-rereview-gate.if must also appear in pr-rereview.if.
    gate_conds = _normalized_conditions(gate["if"])
    rereview_if_norm = " ".join(rereview["if"].split())
    for cond in gate_conds:
        assert cond in rereview_if_norm, f"missing condition in pr-rereview.if: {cond}"

    steps = gate["steps"]
    preflight_idx = next(i for i, s in enumerate(steps) if s.get("id") == "preflight")
    checkout_idx = next(
        i
        for i, s in enumerate(steps)
        if s.get("uses", "").startswith("actions/checkout@")
    )
    check_idx = next(i for i, s in enumerate(steps) if s.get("id") == "check")
    assert preflight_idx < checkout_idx < check_idx

    assert "${{ github.event." not in steps[preflight_idx]["run"]
    assert "${{ github.event." not in steps[check_idx]["run"]

    checkout = steps[checkout_idx]
    assert checkout["if"] == "steps.preflight.outputs.needs_git == 'true'"
    assert checkout["with"]["ref"] == "${{ github.event.pull_request.base.ref }}"
    assert checkout["with"]["persist-credentials"] is False

    check_step = steps[check_idx]
    assert check_step["if"] == "steps.preflight.outputs.needs_git == 'true'"
    assert "--no-ext-diff --no-textconv" in check_step["run"]
    assert "git patch-id --verbatim" in check_step["run"]
    assert "git patch-id --stable" not in check_step["run"]

    debounce = next(s for s in steps if "Debounce" in s.get("name", ""))
    assert debounce["if"] == "steps.check.outputs.skip != 'true'"
    assert int(debounce["env"]["DEBOUNCE_SECONDS"]) >= 180


def _run(run_id: int, created_at: str, head_repo: str | None = "alice/gaia") -> dict:
    return {
        "id": run_id,
        "created_at": created_at,
        "conclusion": "success",
        "head_repository": {"full_name": head_repo} if head_repo else None,
    }


@_needs_posix_bash
@pytest.mark.parametrize("verdict", ["Approve", "Approve with suggestions", "clear"])
def test_preflight_continues_to_git_for_skippable_verdicts(tmp_path, verdict):
    before = "a" * 40
    after = "b" * 40
    needs_git, stdout = _run_preflight(
        tmp_path,
        before=before,
        after=after,
        runs=[_run(100, "2026-12-26T00:00:00Z")],
        artifacts={100: [False]},
        verdicts={100: {"pr": 42, "sha": before, "verdict": verdict}},
    )
    assert needs_git == "true"
    assert f"skippable verdict '{verdict}'" in stdout


@_needs_posix_bash
@pytest.mark.parametrize(
    "history, needs_git",
    [
        (["Request changes", "clear"], "false"),
        (["Request changes", "clear", "clear"], "false"),
        (["Request changes", "Unreadable", "clear"], "false"),
        (["Request changes", "Approve", "clear"], "true"),
        (["Approve with suggestions", "clear"], "true"),
        (["Approve", "Request changes", "clear"], "false"),
        (["Request changes"] + ["clear"] * 20, "false"),
    ],
)
def test_preflight_keeps_the_last_spoken_verdict_on_a_silent_head(
    tmp_path, history, needs_git
):
    # A pure merge can skip review only if the merge check can pass as well.
    # The newest silent review covers the previous head, not the earlier SHA.
    before = "a" * 40
    records = {
        i: {
            "pr": 42,
            "sha": before if i == len(history) else "c" * 40,
            "verdict": verdict,
        }
        for i, verdict in enumerate(history, 1)
    }
    actual, stdout = _run_preflight(
        tmp_path,
        before=before,
        after="b" * 40,
        runs=[_run(i, f"2026-12-26T00:00:{i:02d}Z") for i in records],
        artifacts={i: [False] for i in records},
        verdicts=records,
    )
    assert actual == needs_git, stdout


@_needs_posix_bash
@pytest.mark.parametrize("verdict", ["Request changes", "", "Unknown"])
def test_preflight_runs_rereview_for_blocking_or_unknown_verdict(tmp_path, verdict):
    before = "a" * 40
    after = "b" * 40
    needs_git, stdout = _run_preflight(
        tmp_path,
        before=before,
        after=after,
        runs=[_run(101, "2026-12-26T00:00:00Z")],
        artifacts={101: [False]},
        verdicts={101: {"pr": 42, "sha": before, "verdict": verdict}},
    )
    assert needs_git == "false"
    assert "is not skippable" in stdout


@_needs_posix_bash
def test_preflight_handles_sha_mismatch_wrong_pr_bool_pr_expired_and_other_repo(
    tmp_path,
):
    before = "a" * 40
    after = "b" * 40
    other = "c" * 40

    # SHA mismatch (unreviewed commit between review and merge).
    needs_git, stdout = _run_preflight(
        tmp_path,
        before=before,
        after=after,
        runs=[_run(1, "2026-12-26T00:00:00Z")],
        artifacts={1: [False]},
        verdicts={1: {"pr": 42, "sha": other, "verdict": "Approve"}},
    )
    assert needs_git == "false"
    assert "!= latest reviewed SHA" in stdout

    # Expired newest artifact blocks falling back to an older Approve.
    needs_git, stdout = _run_preflight(
        tmp_path,
        before=before,
        after=after,
        runs=[
            _run(2, "2026-12-26T02:00:00Z"),
            _run(1, "2026-12-26T01:00:00Z"),
        ],
        artifacts={2: [True], 1: [False]},
        verdicts={1: {"pr": 42, "sha": before, "verdict": "Approve"}},
    )
    assert needs_git == "false"
    assert "expired" in stdout

    # Wrong PR number or bool True must not match PR #1 / #42.
    needs_git, stdout = _run_preflight(
        tmp_path,
        before=before,
        after=after,
        pr_number="1",
        runs=[_run(3, "2026-12-26T00:00:00Z")],
        artifacts={3: [False]},
        verdicts={3: {"pr": True, "sha": before, "verdict": "Approve"}},
    )
    assert needs_git == "false"
    assert "No prior review-verdict artifact found" in stdout

    # Newer Request changes overrides older Approve; another fork and deleted fork are ignored.
    needs_git, stdout = _run_preflight(
        tmp_path,
        before=before,
        after=after,
        runs=[
            _run(10, "2026-12-26T01:00:00Z"),
            _run(11, "2026-12-26T02:00:00Z"),
            _run(12, "2026-12-26T03:00:00Z", head_repo="mallory/gaia"),
            _run(13, "2026-12-26T04:00:00Z", head_repo=None),
        ],
        artifacts={10: [False], 11: [False], 12: [False], 13: [False]},
        verdicts={
            10: {"pr": 42, "sha": before, "verdict": "Approve"},
            11: {"pr": 42, "sha": before, "verdict": "Request changes"},
            12: {"pr": 42, "sha": before, "verdict": "Approve"},
            13: {"pr": 42, "sha": before, "verdict": "Approve"},
        },
    )
    assert needs_git == "false"
    assert "'Request changes' is not skippable" in stdout

    # Invalid, zero, and unchanged SHAs never proceed to git.
    for bad_before, bad_after in [
        ("0" * 40, after),
        ("not-a-sha", after),
        (before, before),
    ]:
        needs_git, stdout = _run_preflight(
            tmp_path,
            before=bad_before,
            after=bad_after,
            runs=[],
            artifacts={},
            verdicts={},
        )
        assert needs_git == "false"
        assert "before/after SHA" in stdout


@_needs_posix_bash
def test_preflight_warns_and_fails_safe_on_gh_error(tmp_path):
    needs_git, stdout = _run_preflight(
        tmp_path,
        before="a" * 40,
        after="b" * 40,
        runs=[],
        artifacts={},
        verdicts={},
        fail_runs=True,
    )
    assert needs_git == "false"
    assert "::warning title=pr-rereview-gate preflight failed::" in stdout


@_needs_posix_bash
def test_pure_merge_of_main_with_shifted_lines_skips(tmp_path):
    work, _ = _init_repo(tmp_path)
    _git(work, "checkout", "-b", "feature")
    lines = (work / "app.txt").read_text(encoding="utf-8").splitlines()
    lines[15] = "feature line 16"
    (work / "app.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    _git(work, "commit", "-am", "pr change")
    before = _git(work, "rev-parse", "HEAD")

    _git(work, "checkout", "main")
    lines = (work / "app.txt").read_text(encoding="utf-8").splitlines()
    lines = ["header 1", "header 2", "header 3"] + lines
    (work / "app.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    _git(work, "commit", "-am", "main header")
    _git(work, "push", "origin", "main")

    _git(work, "checkout", "feature")
    _git(work, "merge", "--no-edit", "main")
    after = _git(work, "rev-parse", "HEAD")

    assert _run_check(work, tmp_path, before=before, after=after) == "true"


@_needs_posix_bash
def test_pure_merge_with_reversed_parent_order_skips(tmp_path):
    work, _ = _init_repo(tmp_path)
    _git(work, "checkout", "-b", "feature")
    (work / "pr.txt").write_text("pr v1\n", encoding="utf-8")
    _git(work, "add", "pr.txt")
    _git(work, "commit", "-m", "pr change")
    before = _git(work, "rev-parse", "HEAD")

    _advance_main(work)
    # Merge feature INTO main commit so parent 1 is main and parent 2 is BEFORE_SHA.
    _git(work, "checkout", "--detach", "origin/main")
    _git(work, "merge", "--no-edit", "feature")
    after = _git(work, "rev-parse", "HEAD")

    parents = _git(work, "rev-list", "--parents", "-n", "1", after).split()
    assert parents[2] == before
    assert _run_check(work, tmp_path, before=before, after=after) == "true"


@_needs_posix_bash
def test_merge_with_extra_edit_does_not_skip(tmp_path):
    work, _ = _init_repo(tmp_path)
    _git(work, "checkout", "-b", "feature")
    (work / "pr.txt").write_text("pr v1\n", encoding="utf-8")
    _git(work, "add", "pr.txt")
    _git(work, "commit", "-m", "pr change")
    before = _git(work, "rev-parse", "HEAD")

    _advance_main(work)
    _git(work, "checkout", "feature")
    _git(work, "merge", "--no-commit", "--no-ff", "main")
    (work / "pr.txt").write_text("pr v2 edited in merge\n", encoding="utf-8")
    _git(work, "add", "pr.txt")
    _git(work, "commit", "-m", "merge with edit")
    after = _git(work, "rev-parse", "HEAD")

    assert _run_check(work, tmp_path, before=before, after=after) == "false"


@_needs_posix_bash
@pytest.mark.parametrize(
    ("initial", "edited"),
    [
        ("def f():\n    return 1\n", "def f():\n        return 1\n"),
        ('msg = "a b"\n', 'msg = "a  b"\n'),
        ("no_newline", "no_newline\n"),
    ],
    ids=["indentation", "string-spaces", "eof-newline"],
)
def test_merge_with_whitespace_or_eof_newline_edit_does_not_skip(
    tmp_path, initial, edited
):
    work, _ = _init_repo(tmp_path)
    _git(work, "checkout", "-b", "feature")
    (work / "sample.py").write_text(initial, encoding="utf-8")
    _git(work, "add", "sample.py")
    _git(work, "commit", "-m", "pr change")
    before = _git(work, "rev-parse", "HEAD")

    _advance_main(work)
    _git(work, "checkout", "feature")
    _git(work, "merge", "--no-commit", "--no-ff", "main")
    (work / "sample.py").write_text(edited, encoding="utf-8")
    _git(work, "add", "sample.py")
    _git(work, "commit", "-m", "merge with whitespace change")
    after = _git(work, "rev-parse", "HEAD")

    assert _run_check(work, tmp_path, before=before, after=after) == "false"


@_needs_posix_bash
@pytest.mark.parametrize(
    "policy_file",
    ["REVIEW.md", "scripts/audit/missed_bug_classes.md"],
)
def test_merge_where_base_review_policy_changed_does_not_skip(tmp_path, policy_file):
    work, _ = _init_repo(tmp_path)
    _git(work, "checkout", "-b", "feature")
    (work / "pr.txt").write_text("pr v1\n", encoding="utf-8")
    _git(work, "add", "pr.txt")
    _git(work, "commit", "-m", "pr change")
    before = _git(work, "rev-parse", "HEAD")

    _advance_main(work, rel=policy_file, content="# Updated policy\n")
    _git(work, "checkout", "feature")
    _git(work, "merge", "--no-edit", "main")
    after = _git(work, "rev-parse", "HEAD")

    assert _run_check(work, tmp_path, before=before, after=after) == "false"


@_needs_posix_bash
def test_merge_of_non_base_branch_does_not_skip(tmp_path):
    work, _ = _init_repo(tmp_path)
    _git(work, "checkout", "-b", "side")
    (work / "side.txt").write_text("side\n", encoding="utf-8")
    _git(work, "add", "side.txt")
    _git(work, "commit", "-m", "side commit")

    _git(work, "checkout", "main")
    _git(work, "checkout", "-b", "feature")
    (work / "pr.txt").write_text("pr\n", encoding="utf-8")
    _git(work, "add", "pr.txt")
    _git(work, "commit", "-m", "pr")
    before = _git(work, "rev-parse", "HEAD")

    _git(work, "merge", "--no-edit", "side")
    after = _git(work, "rev-parse", "HEAD")

    assert _run_check(work, tmp_path, before=before, after=after) == "false"


@_needs_posix_bash
def test_octopus_merge_does_not_skip(tmp_path):
    work, _ = _init_repo(tmp_path)
    _git(work, "checkout", "-b", "side")
    (work / "side.txt").write_text("side\n", encoding="utf-8")
    _git(work, "add", "side.txt")
    _git(work, "commit", "-m", "side")

    _advance_main(work)
    _git(work, "checkout", "-b", "feature", "main~1")
    (work / "pr.txt").write_text("pr\n", encoding="utf-8")
    _git(work, "add", "pr.txt")
    _git(work, "commit", "-m", "pr")
    before = _git(work, "rev-parse", "HEAD")

    _git(work, "merge", "--no-edit", "main", "side")
    after = _git(work, "rev-parse", "HEAD")

    assert _run_check(work, tmp_path, before=before, after=after) == "false"


@_needs_posix_bash
def test_merge_ours_does_not_skip(tmp_path):
    work, _ = _init_repo(tmp_path)
    _git(work, "checkout", "-b", "feature")
    (work / "pr.txt").write_text("pr\n", encoding="utf-8")
    _git(work, "add", "pr.txt")
    _git(work, "commit", "-m", "pr")
    before = _git(work, "rev-parse", "HEAD")

    _advance_main(work)
    _git(work, "checkout", "feature")
    _git(work, "merge", "-s", "ours", "--no-edit", "main")
    after = _git(work, "rev-parse", "HEAD")

    assert _run_check(work, tmp_path, before=before, after=after) == "false"


@_needs_posix_bash
def test_non_merge_commit_does_not_skip(tmp_path):
    work, _ = _init_repo(tmp_path)
    _git(work, "checkout", "-b", "feature")
    (work / "pr.txt").write_text("v1\n", encoding="utf-8")
    _git(work, "add", "pr.txt")
    _git(work, "commit", "-m", "v1")
    before = _git(work, "rev-parse", "HEAD")

    (work / "pr.txt").write_text("v2\n", encoding="utf-8")
    _git(work, "commit", "-am", "v2")
    after = _git(work, "rev-parse", "HEAD")

    assert _run_check(work, tmp_path, before=before, after=after) == "false"
