# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Only a release candidate that asks may publish short of a terminal installer.

v0.28.0-rc4's publish run stopped because a hosted macOS runner died mid-build
and left no Intel .pkg. util/release_installer_override.py reads the request
(``[allow missing installers]`` in an annotated RC tag, or the dispatch input);
these tests pin that a final, a lightweight tag and an unmarked RC never get it,
and that publish.yml carries the decision to every job that checks the files.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "publish.yml"
sys.path.insert(0, str(REPO_ROOT / "util"))

import release_installer_override as rio  # noqa: E402

RC = "v0.28.0-rc5"
FINAL = "v0.28.0"
MARKED = "Release candidate v0.28.0-rc5 [allow missing installers]"


# --- the decision --------------------------------------------------------------


@pytest.mark.parametrize(
    "message",
    [
        MARKED,
        "rc5 [Allow Missing Installers]",
        "Release candidate\n\nRunner died. [allow missing installers]\n",
    ],
)
def test_an_annotated_rc_that_asks_is_allowed(message):
    decision = rio.decide(RC, "tag", message)
    assert decision.allow
    assert "tag message" in decision.notice


def test_a_dispatch_input_allows_an_rc():
    decision = rio.decide(RC, "tag", "Release candidate v0.28.0-rc5", True)
    assert decision.allow
    assert "dispatch" in decision.notice


@pytest.mark.parametrize(
    "message",
    ["Release candidate v0.28.0-rc5", "[allow missing installer]", "[skip eval]", ""],
)
def test_an_rc_that_does_not_ask_keeps_the_full_gate(message):
    assert rio.decide(RC, "tag", message) == rio.Decision(False)


def test_a_lightweight_tag_cannot_carry_the_marker():
    # Its %(contents) is the commit message, which anyone merging can write.
    assert not rio.decide(RC, "commit", MARKED).allow


@pytest.mark.parametrize("dispatch", [False, True])
def test_a_final_never_takes_the_override(dispatch):
    message = "v0.28.0 [allow missing installers]" if not dispatch else "v0.28.0"
    decision = rio.decide(FINAL, "tag", message, dispatch)
    assert not decision.allow
    assert "only a release candidate" in decision.notice


@pytest.mark.parametrize("tag", ["v0.28.0.1", "v0.28.0-rc.5", "v0.28.0-beta1"])
def test_anything_but_an_rc_tag_is_refused(tag):
    assert not rio.decide(tag, "tag", MARKED, True).allow


# --- main ----------------------------------------------------------------------


def _main(monkeypatch, tmp_path, event, ref_name, message, dispatch_input=""):
    out, summary = tmp_path / "out", tmp_path / "summary"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    monkeypatch.setenv("GITHUB_REF_TYPE", "tag")
    monkeypatch.setenv("GITHUB_REF_NAME", ref_name)
    monkeypatch.setenv("ALLOW_MISSING_INSTALLERS_INPUT", dispatch_input)
    seen = {}

    def read_tag(tag, shallow=True):
        seen.update(tag=tag, shallow=shallow)
        return "tag", message

    monkeypatch.setattr(rio, "read_tag", read_tag)
    assert rio.main() == 0
    # validate's checkout has full history; a --depth fetch would cut it.
    assert seen == {"tag": ref_name, "shallow": False}
    return out.read_text(encoding="utf-8"), (
        summary.read_text(encoding="utf-8") if summary.exists() else ""
    )


def test_main_allows_a_marked_rc_tag_push(monkeypatch, tmp_path):
    out, summary = _main(monkeypatch, tmp_path, "push", RC, MARKED)
    assert out == "allow_missing_installers=true\n"
    assert RC in summary


def test_main_keeps_the_gate_for_an_unmarked_rc(monkeypatch, tmp_path):
    out, summary = _main(monkeypatch, tmp_path, "push", RC, "Release candidate")
    assert out == "allow_missing_installers=false\n"
    assert summary == ""


def test_main_reads_the_input_only_on_a_dispatch(monkeypatch, tmp_path):
    out, _ = _main(monkeypatch, tmp_path, "workflow_dispatch", RC, "rc5", "true")
    assert out == "allow_missing_installers=true\n"
    (tmp_path / "out").unlink()
    out, _ = _main(monkeypatch, tmp_path, "push", RC, "rc5", "true")
    assert out == "allow_missing_installers=false\n"


def test_main_a_dispatch_on_a_marked_rc_still_reads_the_tag(monkeypatch, tmp_path):
    out, _ = _main(monkeypatch, tmp_path, "workflow_dispatch", RC, MARKED, "false")
    assert out == "allow_missing_installers=true\n"


def test_main_refuses_a_final_and_says_so(monkeypatch, tmp_path):
    out, summary = _main(monkeypatch, tmp_path, "workflow_dispatch", FINAL, "", "true")
    assert out == "allow_missing_installers=false\n"
    assert "only a release candidate" in summary


def test_main_fails_loudly_off_a_tag(monkeypatch, tmp_path):
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out"))
    monkeypatch.setenv("GITHUB_REF_TYPE", "branch")
    monkeypatch.setenv("GITHUB_REF_NAME", "main")
    with pytest.raises(SystemExit, match="not a tag"):
        rio.main()
    assert not (tmp_path / "out").exists()


# --- reading a real tag through git ----------------------------------------------


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


@pytest.fixture
def clone(tmp_path, monkeypatch):
    for key, value in {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }.items():
        monkeypatch.setenv(key, value)
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q")
    _git(origin, "commit", "-q", "--allow-empty", "-m", "one")
    _git(origin, "commit", "-q", "--allow-empty", "-m", f"two {MARKED}")
    _git(origin, "tag", "-a", RC, "-m", MARKED)
    _git(origin, "tag", "v0.28.0-rc6")  # lightweight, on a commit that says it
    _git(tmp_path, "clone", "-q", "--no-tags", origin.as_uri(), "work")
    work = tmp_path / "work"
    monkeypatch.chdir(work)
    return work


def test_a_real_annotated_tag_is_read_without_making_the_clone_shallow(clone):
    otype, message = rio.read_tag(RC, shallow=False)
    assert rio.decide(RC, otype, message).allow
    assert not (clone / ".git" / "shallow").exists()


def test_a_real_lightweight_tag_is_not_allowed(clone):
    otype, message = rio.read_tag("v0.28.0-rc6", shallow=False)
    assert otype == "commit" and "[allow missing installers]" in message
    assert not rio.decide("v0.28.0-rc6", otype, message).allow


# --- publish.yml ---------------------------------------------------------------


@pytest.fixture(scope="module")
def workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def test_the_dispatch_input_is_an_off_by_default_boolean(workflow):
    # PyYAML reads the bare key `on` as the boolean True.
    triggers = workflow.get("on", workflow.get(True))
    spec = triggers["workflow_dispatch"]["inputs"]["allow_missing_installers"]
    assert spec["type"] == "boolean" and spec["default"] is False
    assert triggers["push"]["tags"] == ["v*"]


def test_validate_exposes_the_decision(workflow):
    validate = workflow["jobs"]["validate"]
    assert validate["outputs"]["allow_missing_installers"] == (
        "${{ steps.override.outputs.allow_missing_installers }}"
    )
    (step,) = [s for s in validate["steps"] if s.get("id") == "override"]
    assert step["run"] == "python3 util/release_installer_override.py"
    # The input exists only on a dispatch; a push reads the tag alone.
    assert step["env"]["ALLOW_MISSING_INSTALLERS_INPUT"] == (
        "${{ github.event_name == 'workflow_dispatch' && "
        "inputs.allow_missing_installers || false }}"
    )
    # Full history, so the unshallow tag fetch is right for this job.
    (checkout,) = [
        s for s in validate["steps"] if s.get("uses", "").startswith("actions/checkout")
    ]
    assert checkout["with"]["fetch-depth"] == 0


def test_every_file_check_gets_the_missing_list_from_one_place(workflow):
    jobs = workflow["jobs"]
    complete = jobs["tui-installers-complete"]
    assert complete["outputs"]["missing"] == "${{ steps.present.outputs.missing }}"
    (gate,) = [s for s in complete["steps"] if s.get("id") == "present"]
    assert gate["env"]["ALLOW_MISSING"] == (
        "${{ needs.validate.outputs.allow_missing_installers }}"
    )
    source = "${{ needs.tui-installers-complete.outputs.missing }}"
    for job, step in [
        ("github-release", "Extract release notes (release candidate)"),
        ("github-release-installers", "List the installers and write their checksums"),
        ("release-assets-complete", "Check the published release's assets"),
    ]:
        assert "tui-installers-complete" in jobs[job]["needs"], job
        (s,) = [x for x in jobs[job]["steps"] if x.get("name") == step]
        assert s["env"]["MISSING_INSTALLERS"] == source, job
    # The final's notes never consult it.
    (final_notes,) = [
        s
        for s in jobs["github-release"]["steps"]
        if s.get("name") == "Extract release notes"
    ]
    assert "MISSING_INSTALLERS" not in final_notes.get("env", {})
