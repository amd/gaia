# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The github-triage skill teaches cheap code reads that GAIA actually lets run.

One real "file this issue" turn ran 110 shell commands: it fetched ~30 files as
base64 one by one, decoded each, re-read slices, hit code search's rate limit,
and read an empty ``--filename '*.py'`` result as "no matches". These tests pin
the guidance that replaces that, and check every command the skill recommends
against GAIA's ``gh`` policy table, so the skill never teaches a call the grant
refuses.
"""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest

from gaia.skills.binaries import (
    ALLOW,
    BINARY_POLICIES,
    CONFIRM,
    REFUSE,
    classify_invocation,
)

_SKILL = (
    Path(__file__).resolve().parents[2]
    / "hub"
    / "skills"
    / "github-triage"
    / "SKILL.md"
)

_PLACEHOLDERS = {
    "<owner>/<repo>": "amd/gaia",
    "<repo>": "gaia",
    "<number>": "42",
    "<path>": "README.md",
    "<scratch>": "scratch",
}


@pytest.fixture(scope="module")
def skill() -> str:
    if not _SKILL.is_file():
        pytest.skip("hub/skills is not present in this checkout")
    return " ".join(_SKILL.read_text(encoding="utf-8").split())


def _argv(command: str) -> list[str]:
    for placeholder, value in _PLACEHOLDERS.items():
        command = command.replace(placeholder, value)
    return shlex.split(command)


#: Each read the skill recommends, spelled exactly as the skill spells it.
RECOMMENDED_READS = [
    "gh pr diff <number> --repo <owner>/<repo>",
    'gh api -H "Accept: application/vnd.github.raw" '
    "repos/<owner>/<repo>/contents/<path>",
    'gh api "repos/<owner>/<repo>/git/trees/HEAD?recursive=1" --jq ".tree[].path"',
]


@pytest.mark.parametrize("command", RECOMMENDED_READS)
def test_every_recommended_read_is_in_the_skill_and_runs_unprompted(skill, command):
    assert command in skill
    decision = classify_invocation(BINARY_POLICIES["gh"], _argv(command))
    assert decision.outcome == ALLOW, decision.message


def test_a_scoped_code_search_runs_unprompted():
    """--repo plus in-query qualifiers is the shape the skill teaches."""
    argv = ["gh", "search", "code", "trace path:src/gaia extension:py"]
    argv += ["--repo", "amd/gaia"]
    assert classify_invocation(BINARY_POLICIES["gh"], argv).outcome == ALLOW


@pytest.mark.parametrize(
    "argv",
    [
        ["gh", "search", "code", "trace", "--filename", "*.py"],
        ["gh", "search", "code", "trace", "--extension", "py"],
        ["gh", "search", "code", "--trace", "--repo", "amd/gaia"],
        ["gh", "search", "code", "repo:amd/gaia path:src/gaia trace"],
    ],
    ids=["--filename", "--extension", "leading-dash", "repo-in-query"],
)
def test_the_search_shapes_the_skill_warns_against_are_refused(skill, argv):
    """If one of these starts passing, the warning in the skill is stale."""
    assert "are refused here" in skill
    assert classify_invocation(BINARY_POLICIES["gh"], argv).outcome == REFUSE


def test_the_clone_asks_once_instead_of_being_refused_for_good(skill):
    command = "gh repo clone <owner>/<repo> <scratch>/<repo> -- --depth 1"
    assert command in skill
    decision = classify_invocation(BINARY_POLICIES["gh"], _argv(command))
    # Outside the grant (so the shell tool offers it once), but never one of
    # the refusals no approval can change.
    assert decision.outcome == REFUSE
    assert not decision.never_offered
    assert "asks once" in skill


def test_reading_a_file_never_decodes_base64(skill):
    assert "Never `--jq .content` and decode it" in skill
    assert "Read each file once" in skill


def test_code_search_traps_are_named(skill):
    assert "There is no `--path` flag" in skill
    assert "Never start the query with `-`" in skill
    assert "An empty result means only that this exact query matched nothing" in (skill)
    assert "On HTTP 403, stop searching" in skill
    assert "Never retry in a loop" in skill


def test_findings_survive_to_the_next_turn(skill):
    assert "A later turn cannot see this turn's tool output" in skill
    assert "notes file in the scratch folder" in skill


def test_a_posted_body_is_fixed_on_github_not_in_the_draft(skill):
    assert "fixing your draft changes nothing there" in skill
    assert 'gh issue edit <number> --body "..."' in skill
    assert "say a correction is live only after that command has succeeded" in skill
    argv = _argv('gh issue edit <number> --repo <owner>/<repo> --body "fixed"')
    assert classify_invocation(BINARY_POLICIES["gh"], argv).outcome == CONFIRM


def test_doubt_about_gh_is_checked_not_refused(skill):
    assert "Never refuse a GitHub request up front" in skill
    assert '`check_cli_setup` tool with `{"binary":"gh"}`' in skill
    assert "act on its `state`" in skill
    assert "Never put their names in a shell command" in skill
    assert "`bash_execute`" in skill
    assert "check_cli_setup(" not in skill


def test_a_wide_question_clones_before_listing_or_searching(skill):
    """With the tree listing first, a run fetched it four times with new filters."""
    assert "clone first, before any listing or search" in skill
    assert "once per task" in skill
    assert "don't run the listing again with a different filter" in skill


def test_paths_come_from_evidence_not_guesses(skill):
    """A run guessed `gaia/skills/binaries.py` and got two 404s."""
    assert "Never guess a path" in skill
    assert "A 404 means the path is wrong, not that the file is missing" in skill


def test_gh_output_is_never_piped_into_another_program(skill):
    assert "Keep each command pure `gh`" in skill
    assert "Filter with `--jq` instead" in skill


def test_a_held_gh_read_is_fixed_not_routed_around(skill):
    """With a gh call held for approval, a run switched to raw.githubusercontent.com."""
    assert "fix the command" in skill
    assert "Don't switch to a web page fetch or file download from github.com" in (
        skill
    )


def test_a_code_question_is_routed_to_the_clone_up_front(skill):
    """Placed only under Reading code, the clone rule was skipped on a wide question."""
    assert "A question about a repository's **code**" in skill
    assert "clone the repository first, then search the clone" in skill
    assert "`gh api search/code`, the same rate-limited search" in skill


def test_after_the_clone_nothing_is_fetched_again(skill):
    """A run that cloned still listed the tree and downloaded seven files."""
    assert "read that repository only from the clone" in skill


def test_the_clone_lands_in_scratch_not_the_working_folder(skill):
    """A run cloned to a bare `gaia-main`, which lands in the user's folder."""
    assert "`<scratch>` is the full path of your scratch folder" in skill
    assert "unless the user names another folder" in skill


def test_the_grant_note_matches_both_agents(skill):
    """gaiacpp applies the gh grant too (#10804), refusing API writes outright, and
    a piped or chained command still asks, so reads are not promised to never ask."""
    assert "Reads never wait on approval" not in skill
    assert "does not read this grant" not in skill
    assert "Both GAIA agents apply them" in skill
    assert "is refused outright rather than" in skill
    assert "asks like any other shell command" in skill


def test_a_code_question_matches_the_catalogue_description(skill):
    """gaiacpp never loaded the skill for "trace this code path in amd/gaia"."""
    description = skill.split("description: ", 1)[1].split(" license:", 1)[0]
    assert "how or where its code does something" in description


def test_the_reading_rules_hold_on_every_agent(skill):
    """Under Full access gaiacpp listed the tree and piped it into /tmp/tree.txt."""
    assert "*Reading code* below is not part of the grant" in skill
    assert "pure `gh` on every agent, with or without Full access" in skill
    assert "into another program or a file, even with Full access" in skill


def test_an_agent_without_a_scratch_folder_still_clones_outside_the_users_folder(
    skill,
):
    """gaiacpp names no scratch folder, so `<scratch>` had nothing to point at."""
    assert "When you were given no scratch folder" in skill
    assert "system temp directory and use its full path" in skill
