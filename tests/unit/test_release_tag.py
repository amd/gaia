# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Release candidates (#4845): tag classification, version stamping, and the
workflow wiring that keeps a ``vX.Y.Z-rcN`` tag off every stable channel.

The workflow assertions are configuration checks, not behaviour tests: the
failure they guard against is an RC publishing as ``latest`` (npm), as the
newest catalog entry (Agent Hub R2), or as a normal GitHub release, and none
of that is visible until a tag is pushed.
"""

from __future__ import annotations

import fnmatch
import json
import re
import shutil
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "util"))

import release_tag  # noqa: E402
import validate_release_notes  # noqa: E402

WORKFLOWS = REPO_ROOT / ".github" / "workflows"


# ── Classification ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "tag, is_rc, pep440, npm, notes_tag",
    [
        ("v0.25.0", False, "0.25.0", "0.25.0", "v0.25.0"),
        ("v0.15.4.1", False, "0.15.4.1", "0.15.4.1", "v0.15.4.1"),
        ("v0.25.0-rc1", True, "0.25.0rc1", "0.25.0-rc.1", "v0.25.0"),
        ("v0.25.0-rc12", True, "0.25.0rc12", "0.25.0-rc.12", "v0.25.0"),
        ("v1.0.0-rc2", True, "1.0.0rc2", "1.0.0-rc.2", "v1.0.0"),
    ],
)
def test_classify(tag, is_rc, pep440, npm, notes_tag):
    rel = release_tag.parse_tag(tag)
    assert rel.is_rc is is_rc
    assert rel.pep440_version == pep440
    assert rel.npm_version == npm
    assert rel.notes_tag == notes_tag
    assert rel.npm_dist_tag == ("next" if is_rc else "latest")


@pytest.mark.parametrize(
    "tag",
    ["v0.25.0-rc0", "v0.25.0-rc.1", "v0.25.0rc1", "v0.25.0-beta1", "0.25.0", "v"],
)
def test_malformed_tags_are_rejected(tag):
    with pytest.raises(ValueError, match="vX.Y.Z-rcN"):
        release_tag.parse_tag(tag)


@pytest.mark.parametrize("tag", ["v0.25.0", "v0.25.0-rc1", "v1.0.0-rc12"])
def test_an_npm_version_maps_back_to_its_tag(tag):
    rel = release_tag.parse_tag(tag)
    assert release_tag.parse_npm_version(rel.npm_version) == rel


@pytest.mark.parametrize(
    "version", ["0.25.0-rc1", "0.25.0rc1", "0.25.0-rc.0", "v0.25.0", "0.25.0-beta.1"]
)
def test_a_malformed_npm_version_is_rejected(version):
    with pytest.raises(ValueError, match="X.Y.Z-rc.N"):
        release_tag.parse_npm_version(version)


def test_rc_versions_are_valid_and_order_before_the_final():
    from packaging.version import Version

    rel = release_tag.parse_tag("v0.25.0-rc1")
    assert Version(rel.pep440_version).is_prerelease
    assert Version(rel.pep440_version) < Version("0.25.0")
    # npm's spelling normalizes to the same PEP 440 version pip installs.
    assert Version(rel.npm_version) == Version(rel.pep440_version)


def test_classify_cli_prints_github_outputs(capsys):
    assert release_tag.main(["classify", "v0.25.0-rc1"]) == 0
    lines = dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines())
    assert lines == {
        "IS_RC": "true",
        "BASE_VERSION": "0.25.0",
        "PEP440_VERSION": "0.25.0rc1",
        "NPM_VERSION": "0.25.0-rc.1",
        "NPM_DIST_TAG": "next",
        "NOTES_TAG": "v0.25.0",
    }


def test_classify_cli_fails_on_a_malformed_tag(capsys):
    assert release_tag.main(["classify", "v0.25.0-rc.1"]) == 1
    assert "not a release tag" in capsys.readouterr().err


# ── Stamping ─────────────────────────────────────────────────────────────────


@pytest.fixture
def tree(tmp_path) -> Path:
    """A copy of the real files stamp() rewrites, so the patterns are proven
    against what the repo actually contains, with version.py set to 0.25.0."""
    for rel in (
        release_tag.VERSION_PY,
        release_tag.WEBUI_PACKAGE,
        release_tag.WEBUI_LOCK,
    ):
        dst = tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO_ROOT / rel, dst)
    _set_versions(tmp_path, "0.25.0")
    return tmp_path


def _set_versions(root: Path, version: str) -> None:
    py = root / release_tag.VERSION_PY
    py.write_text(
        release_tag.VERSION_PY_RE.sub(
            lambda m: f"{m.group(1)}{version}{m.group(3)}",
            py.read_text(encoding="utf-8"),
            count=1,
        ),
        encoding="utf-8",
    )
    pkg_path = root / release_tag.WEBUI_PACKAGE
    pkg_text = pkg_path.read_text(encoding="utf-8")
    name = json.loads(pkg_text)["name"]
    pkg_path.write_text(
        re.sub(
            r'^(  "version":\s*")[^"]+(")',
            lambda m: f"{m.group(1)}{version}{m.group(2)}",
            pkg_text,
            count=1,
            flags=re.MULTILINE,
        ),
        encoding="utf-8",
    )
    lock_path = root / release_tag.WEBUI_LOCK
    lock_path.write_text(
        release_tag._lock_root_re(name).sub(
            lambda m: f"{m.group(1)}{version}{m.group(3)}",
            lock_path.read_text(encoding="utf-8"),
        ),
        encoding="utf-8",
    )


def _versions(root: Path) -> tuple[str, str, list[str]]:
    py = release_tag._read_version_py(root)
    pkg = json.loads((root / release_tag.WEBUI_PACKAGE).read_text(encoding="utf-8"))
    lock = json.loads((root / release_tag.WEBUI_LOCK).read_text(encoding="utf-8"))
    return py, pkg["version"], [lock["version"], lock["packages"][""]["version"]]


def test_stamp_writes_every_spelling(tree):
    release_tag.stamp("v0.25.0-rc1", tree)
    assert _versions(tree) == ("0.25.0rc1", "0.25.0-rc.1", ["0.25.0-rc.1"] * 2)


def test_stamp_is_idempotent(tree):
    release_tag.stamp("v0.25.0-rc1", tree)
    release_tag.stamp("v0.25.0-rc1", tree)
    assert _versions(tree) == ("0.25.0rc1", "0.25.0-rc.1", ["0.25.0-rc.1"] * 2)


def test_stamp_refuses_a_final(tree):
    with pytest.raises(ValueError, match="never stamped"):
        release_tag.stamp("v0.25.0", tree)
    assert _versions(tree) == ("0.25.0", "0.25.0", ["0.25.0"] * 2)


def test_stamp_refuses_a_tree_without_the_release_bump(tree):
    _set_versions(tree, "0.24.1")
    with pytest.raises(ValueError, match="release bump"):
        release_tag.stamp("v0.25.0-rc1", tree)
    assert _versions(tree)[0] == "0.24.1"


def test_stamp_keeps_crlf_line_endings(tree):
    py = tree / release_tag.VERSION_PY
    py.write_bytes(py.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    release_tag.stamp("v0.25.0-rc1", tree)
    data = py.read_bytes()
    assert b'__version__ = "0.25.0rc1"\r\n' in data
    assert b"\n" not in data.replace(b"\r\n", b"")


# ── Release-notes validator ──────────────────────────────────────────────────

NOTES = """---
title: "{title}"
description: "Release notes"
---

## What's New

Things.

## Full Changelog

https://github.com/amd/gaia/compare/v0.24.1...v0.25.0
"""


@pytest.fixture
def notes(tmp_path) -> Path:
    path = tmp_path / "v0.25.0.mdx"
    path.write_text(NOTES.format(title="v0.25.0"), encoding="utf-8")
    return path


def test_an_rc_validates_against_its_finals_notes(notes):
    assert (
        validate_release_notes.validate_release_notes(str(notes), "v0.25.0-rc2") == []
    )


def test_finals_stay_strict(notes):
    assert validate_release_notes.validate_release_notes(str(notes), "v0.25.0") == []
    errors = validate_release_notes.validate_release_notes(str(notes), "v0.26.0")
    assert errors == ["Title should contain 'v0.26.0'"]


def test_an_rc_for_another_version_fails(notes):
    errors = validate_release_notes.validate_release_notes(str(notes), "v0.26.0-rc1")
    assert errors == ["Title should contain 'v0.26.0'"]


# ── Workflow wiring ──────────────────────────────────────────────────────────


def _workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def _tag_filters(workflow: dict) -> list[str]:
    on = workflow.get("on", workflow.get(True))
    return on["push"]["tags"]


def _triggers(patterns: list[str], tag: str) -> bool:
    """GitHub's tag filter: later patterns win, `!` excludes."""
    matched = False
    for pattern in patterns:
        negated = pattern.startswith("!")
        if fnmatch.fnmatchcase(tag, pattern.lstrip("!")):
            matched = not negated
    return matched


@pytest.mark.parametrize(
    "workflow, final_runs, rc_runs",
    [
        ("publish.yml", True, True),
        ("release_components.yml", True, False),
        ("update-release-branch.yml", True, False),
    ],
)
def test_which_workflows_an_rc_tag_starts(workflow, final_runs, rc_runs):
    patterns = _tag_filters(_workflow(workflow))
    assert _triggers(patterns, "v0.25.0") is final_runs
    assert _triggers(patterns, "v0.25.0-rc1") is rc_runs


def _steps(job: dict, needle: str) -> list[dict]:
    return [s for s in job["steps"] if needle in s.get("name", "")]


IS_RC = "needs.validate.outputs.is_rc == 'true'"
NOT_RC = "needs.validate.outputs.is_rc != 'true'"


@pytest.fixture(scope="module")
def publish() -> dict:
    return _workflow("publish.yml")["jobs"]


def test_publish_stamps_only_release_candidates(publish):
    stamped = {
        job_id: _steps(job, "Stamp the release-candidate version")
        for job_id, job in publish.items()
        if "steps" in job
    }
    jobs = {job_id for job_id, steps in stamped.items() if steps}
    # Every job that builds or publishes a versioned artifact.
    assert jobs == {"build-pypi", "build-npm", "publish-npm", "publish-npm-rc"}
    for job_id in jobs:
        assert stamped[job_id][0]["if"] == IS_RC, job_id

    installers = _workflow("build-installers.yml")["jobs"]["build"]
    (step,) = _steps(installers, "Stamp the release-candidate version")
    assert step["if"] == "contains(inputs.tag, '-rc')"


def test_npm_latest_never_moves_for_an_rc(publish):
    steps = publish["publish-npm"]["steps"]
    publishes = [s for s in steps if "npm_publish_once.py" in s.get("run", "")]
    assert len(publishes) == 2
    final = next(s for s in publishes if "--dist-tag latest" in s["run"])
    rc = next(s for s in publishes if "--dist-tag next" in s["run"])
    assert final["if"] == NOT_RC
    assert rc["if"] == IS_RC


def test_npm_is_only_published_through_the_idempotent_helper(publish):
    # A bare `npm publish` fails a re-run on an already-published version.
    for job_id, job in publish.items():
        for step in job.get("steps", []):
            assert "npm publish" not in step.get("run", ""), (job_id, step.get("name"))


# ── Phase 0 (#5172): RCs never cancel each other, need no approval ──────────


def test_a_new_tag_never_cancels_a_release_in_flight():
    concurrency = _workflow("publish.yml")["concurrency"]
    assert concurrency["cancel-in-progress"] is False
    # Per tag: a re-run of one tag queues behind itself, other tags run.
    assert "github.ref" in concurrency["group"]


def test_only_a_final_waits_for_a_reviewer(publish):
    assert publish["approve-publish"]["environment"] == "publish"
    assert NOT_RC in publish["approve-publish"]["if"]
    assert publish["approve-publish-rc"]["environment"] == "publish-rc"
    assert IS_RC in publish["approve-publish-rc"]["if"]
    # The OIDC trusted publishers are bound to these environment names, not to
    # a job, so the RC's own publish jobs use the same ones.
    for job in ("publish-pypi", "publish-pypi-rc"):
        assert publish[job]["environment"]["name"] == "pypi"
    for job in ("publish-npm", "publish-npm-rc"):
        assert publish[job]["environment"]["name"] == "npm"


def test_an_rc_publishes_with_the_finals_own_steps(publish):
    for job in ("publish-pypi", "publish-npm", "post-publish-smoke"):
        assert publish[f"{job}-rc"]["steps"] == publish[job]["steps"], job


@pytest.mark.parametrize("approve", ["approve-publish", "approve-publish-rc"])
def test_a_superseded_rc_stops_after_approval_before_any_publish(publish, approve):
    steps = publish[approve]["steps"]
    (check,) = _steps(publish[approve], "newer tag of this release")
    assert "release_tag.py superseded" in check["run"]
    assert "ls-remote" in check["run"]
    assert "continue-on-error" not in check
    assert steps.index(check) == len(steps) - 1
    # Every publish job sits behind its approval.
    suffix = "-rc" if approve.endswith("-rc") else ""
    needs = publish[f"publish-pypi{suffix}"]["needs"]
    assert approve in ([needs] if isinstance(needs, str) else needs)
    assert approve in publish[f"publish-npm{suffix}"]["needs"]


def test_a_final_publishes_only_if_the_tagged_commit_passed_ci(publish):
    gate = publish["ci-green"]
    assert gate["needs"] == "validate"
    assert gate["permissions"]["actions"] == "write"
    assert "check_release_ci.py" in gate["steps"][-1]["run"]
    approve = publish["approve-publish"]
    assert "ci-green" in approve["needs"]
    assert "needs.ci-green.result == 'success'" in approve["if"]
    # An RC, which tests never hold, publishes through approve-publish-rc.
    assert "ci-green" not in publish["approve-publish-rc"]["needs"]


def test_an_rc_skips_only_the_installer_job_that_tests_the_source(publish):
    installers = publish["build-desktop-installers"]["with"]
    assert installers["skip_source_tests"] == (
        "${{ needs.validate.outputs.is_rc == 'true' }}"
    )
    callee = _workflow("build-installers.yml")["jobs"]
    skipped = [
        name
        for name, job in callee.items()
        if "inputs.skip_source_tests" in str(job.get("if", ""))
    ]
    assert skipped == ["custom-agent-mcp-harness"]
    assert "!inputs.skip_source_tests" in callee["custom-agent-mcp-harness"]["if"]


def test_an_rc_github_release_is_a_prerelease(publish):
    step = next(
        s
        for s in publish["github-release"]["steps"]
        if s.get("name") == "Create GitHub Release with bounded rate-limit retry"
    )
    assert step["env"]["IS_RC"] == "${{ needs.validate.outputs.is_rc }}"
    assert "--prerelease" in step["run"]
    assert "python3 util/github_release_retry.py" in step["run"]
    assert "softprops/action-gh-release" not in step["run"]


def test_every_release_requests_the_website_redeploy_from_publish(publish):
    # A final must not wait on release_components.yml's hub-publish approval to
    # show up on the site.
    job = publish["redeploy-website"]
    assert IS_RC not in job["if"]
    assert "!cancelled()" in job["if"]
    assert "needs.github-release.result == 'success'" in job["if"]
    # After the installers attach, so the rebuild sees the final asset set --
    # waited for, not required, so a failed attach never hides the release.
    assert "github-release-installers" in job["needs"]
    assert "github-release-installers" not in job["if"]


def test_every_tag_builds_the_windows_setup_for_its_own_release(publish):
    tui = publish["tui-installers"]
    assert IS_RC not in tui["if"]
    assert tui["uses"] == "./.github/workflows/tui_installers.yml"
    # The macOS/Linux packages too (tests/unit/test_rc_terminal_installers.py).
    assert tui["with"].get("installers", True) is True

    setup = publish["windows-setup"]
    assert IS_RC not in setup["if"] and "!cancelled()" in setup["if"]
    assert "environment" not in setup
    assert setup["uses"] == "./.github/workflows/windows_setup.yml"
    # An RC bundles the flagship its run froze; a final the lock's, which
    # validate checked was released from this commit.
    assert setup["with"]["sidecar"] == (
        "${{ needs.validate.outputs.is_rc == 'true' && 'artifact' || 'pinned' }}"
    )
    assert f"({NOT_RC} || needs.rc-flagship.result == 'success')" in setup["if"]
    # This run's own desktop app build, never a published release.
    assert setup["with"]["agent_ui_artifact"] == "windows-installer"
    assert "agent_ui_release" not in setup["with"]
    assert "agent_ui_publish_run_sha" not in setup["with"]
    # Its Windows build alone, not the whole desktop workflow.
    assert setup["with"]["agent_ui_after_job"] == "Build windows installer"
    # And the core this run froze once and real-engine checked.
    assert setup["with"]["core_artifact"] == "gaia-core-win32-x64"
    assert "needs.core-check.result == 'success'" in setup["if"]
    core, check = publish["core"], publish["core-check"]
    for job in (core, check):
        assert job["uses"] == "./.github/workflows/build_core.yml"
        assert "artifact_prefix" not in job["with"]
        assert job["with"]["tag"] == "${{ needs.validate.outputs.tag_name }}"
        assert IS_RC not in job.get("if", "") and "environment" not in job
    frozen = core["with"]["platforms"].split()
    assert check["with"]["platforms"] == core["with"]["platforms"]
    # The desktop three, the terminal two, and Linux Arm for install.sh.
    assert sorted(frozen) == ["darwin-arm64", "linux-arm64", "linux-x64", "win32-x64"]
    assert set(tui["with"]["platforms"].split()) <= set(frozen)
    for packer in (publish["build-desktop-installers"], tui):
        assert packer["with"]["core_from_run"] is True
        assert not packer["with"].get("artifact_prefix")
        assert "core-check" in packer["needs"]
        assert "needs.core-check.result == 'success'" in packer["if"]
    # The Intel Mac package keeps its own freeze, in the call nothing waits for.
    assert "core_from_run" not in publish["tui-installers-intel"]["with"]
    for job in (tui, setup):
        assert job["with"]["version"] == "${{ needs.validate.outputs.npm_version }}"

    # A failed setup turns the run red instead of quietly shipping without it.
    missing = publish["windows-setup-missing"]
    assert IS_RC not in missing["if"]
    assert "needs.windows-setup.outputs.ok != 'true'" in missing["if"]
    assert "exit 1" in missing["steps"][0]["run"]


def test_the_windows_setup_attaches_only_after_its_smoke_test(publish):
    release = publish["github-release"]
    assert "windows-setup" in release["needs"]
    # A final requires it; an RC only waits, and its notes say when it failed.
    assert f"({IS_RC} || needs.windows-setup.outputs.ok == 'true')" in release["if"]
    assert "needs.windows-setup.result" not in release["if"]
    gated = [s for s in release["steps"] if "windows-setup" in s.get("if", "")]
    assert gated, "the setup is attached without checking its smoke test"
    for step in gated:
        # For a final as well as an RC.
        assert step["if"] == "needs.windows-setup.outputs.ok == 'true'"


def test_terminal_binaries_on_the_release_exclude_the_setups_input(publish):
    # tui-installers uploads `tui-binaries`; on the release it would duplicate
    # the six raw binaries under other names and enter their checksum file.
    (step,) = _steps(publish["github-release"], "Download TUI binaries")
    assert step["with"]["pattern"] == "tui-{linux,darwin,windows}-*"
    built = {m["goos"] for m in publish["build-tui"]["strategy"]["matrix"]["include"]}
    assert built == {"linux", "darwin", "windows"}


def test_the_windows_setup_never_reaches_the_hub_from_publish():
    text = (WORKFLOWS / "publish.yml").read_text(encoding="utf-8")
    assert "publish_to_r2" not in text and "GAIA_HUB" not in text


# ── Superseded release candidates ────────────────────────────────────────────


@pytest.mark.parametrize(
    "tag, others, newer",
    [
        ("v0.25.0-rc3", ["v0.25.0-rc1", "v0.25.0-rc2", "v0.25.0-rc3"], None),
        ("v0.25.0-rc3", ["v0.25.0-rc3", "v0.25.0-rc4"], "v0.25.0-rc4"),
        # Numeric, not lexical: rc10 is newer than rc9.
        ("v0.25.0-rc9", ["v0.25.0-rc10"], "v0.25.0-rc10"),
        ("v0.25.0-rc10", ["v0.25.0-rc9"], None),
        # The final outranks every RC.
        ("v0.25.0-rc3", ["v0.25.0-rc5", "v0.25.0"], "v0.25.0"),
        # Another release's tags do not count, and a prefix match is not a match.
        ("v0.25.0-rc3", ["v0.25.1-rc1", "v0.26.0", "v0.25.0.1"], None),
        # Tags that are not release tags are ignored, not errors.
        ("v0.25.0-rc3", ["agent-pkg-gaia-v0.3.0", "v0.25.0-rc4-broken", ""], None),
        # A final is never superseded.
        ("v0.25.0", ["v0.25.0-rc9", "v0.25.0"], None),
    ],
)
def test_superseded_by(tag, others, newer):
    assert release_tag.superseded_by(tag, others) == newer


def test_superseded_cli_fails_and_names_the_newer_tag(monkeypatch, capsys):
    import io

    monkeypatch.setattr(sys, "stdin", io.StringIO("v0.25.0-rc1 v0.25.0-rc2"))
    assert release_tag.main(["superseded", "v0.25.0-rc1"]) == 1
    err = capsys.readouterr().err
    assert "v0.25.0-rc2" in err and "nothing was published" in err


def test_superseded_cli_passes_for_the_newest(monkeypatch):
    import io

    monkeypatch.setattr(sys, "stdin", io.StringIO("v0.25.0-rc1 v0.25.0-rc2"))
    assert release_tag.main(["superseded", "v0.25.0-rc2"]) == 0


def test_superseded_cli_rejects_a_malformed_tag(monkeypatch):
    import io

    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert release_tag.main(["superseded", "release-1"]) == 1
