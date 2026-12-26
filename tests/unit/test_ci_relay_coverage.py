# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Every flagship relay test must run in CI, not skip for a missing package.

The unit Install dependencies step installs the flagship before collection
and warms tiktoken's encoding cache; the relay step then runs both targets.
A wildcard keeps a new tests/unit/test_relay_*.py from silently skipping,
and the live-flagship UI file is named explicitly.
"""

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "test_unit.yml"
STEP = "Run flagship relay tests"
INSTALL_STEP = "Install dependencies"
GLOB = "tests/unit/test_relay_*.py"
UI_LIVE = "tests/unit/chat/ui/test_relayed_internet_switch.py"
PLATFORMS = {"unit-tests", "unit-tests-macos", "unit-tests-windows"}
HUB_INSTALL = 'uv pip install --system -e "hub/agents/gaia/python"'
RELAY_CMD = f"pytest {GLOB} {UI_LIVE} -v --tb=short"
TIKTOKEN_WARM = "python -c \"import tiktoken; tiktoken.get_encoding('cl100k_base')\""


def _jobs() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]


def _steps(job_id: str) -> list[dict]:
    return _jobs()[job_id].get("steps", [])


def _relay_steps() -> list[tuple[str, dict]]:
    return [
        (job_id, step)
        for job_id in PLATFORMS
        for step in _steps(job_id)
        if step.get("name") == STEP
    ]


def _code_lines(step: dict) -> list[str]:
    return [
        line.strip()
        for line in (step.get("run") or "").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def _only_step(job_id: str, name: str) -> tuple[int, dict]:
    found = [
        (index, step)
        for index, step in enumerate(_steps(job_id))
        if step.get("name") == name
    ]
    assert len(found) == 1, f"{job_id}: expected one {name!r} step, got {len(found)}"
    return found[0]


def test_every_unit_platform_runs_the_relay_suite():
    assert {job_id for job_id, _ in _relay_steps()} == PLATFORMS


def test_the_flagship_installs_before_collection_and_the_relay_step_runs_both_targets():
    assert len(_relay_steps()) == 3
    for job_id in sorted(PLATFORMS):
        install_at, install = _only_step(job_id, INSTALL_STEP)
        relay_at, relay = _only_step(job_id, STEP)
        assert install_at < relay_at, f"{job_id}: flagship must install before relay"

        install_lines = _code_lines(install)
        assert install_lines.count(HUB_INSTALL) == 1, job_id
        assert HUB_INSTALL not in _code_lines(relay), job_id
        for index, step in enumerate(_steps(job_id)):
            if index != install_at:
                assert HUB_INSTALL not in _code_lines(step), job_id

        assert _code_lines(relay) == [RELAY_CMD], job_id
        assert relay.get("shell") == "bash", f"{job_id}: the glob needs bash on Windows"


def test_the_install_step_warms_the_tiktoken_cache_before_the_unit_run():
    for job_id in sorted(PLATFORMS):
        install_at, install = _only_step(job_id, INSTALL_STEP)
        relay_at, _relay = _only_step(job_id, STEP)
        assert install_at < relay_at, job_id

        lines = _code_lines(install)
        assert lines.count(TIKTOKEN_WARM) == 1, job_id
        assert lines.index(TIKTOKEN_WARM) > lines.index(HUB_INSTALL), job_id


def test_the_glob_reaches_every_top_level_relay_test():
    files = {p.name for p in (REPO_ROOT / "tests" / "unit").glob("test_relay_*.py")}
    assert {
        "test_relay_always_allow.py",
        "test_relay_flagship_documents.py",
        "test_relay_flagship_question.py",
        "test_relay_flagship_tool_history.py",
        "test_relay_followup.py",
        "test_relay_full_access.py",
        "test_relay_tool_confirmation.py",
    } <= files
    assert (REPO_ROOT / UI_LIVE).is_file()
