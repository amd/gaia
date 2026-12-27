# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Check the rubrics sent to the judge and guard against fixture drift.

Running the fixtures verifies the expected output, not an agent's behavior
or a model judge's verdict.
"""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from gaia.eval.fixture_env import localize
from gaia.eval.runner import SCENARIOS_DIR, build_scenario_prompt, validate_scenario
from gaia.ui.sidecar.native_tools import as_flagship_call

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "gaia"


def _turns(name, root):
    path = SCENARIOS_DIR / f"{name}.yaml"
    scenario = yaml.safe_load(path.read_text(encoding="utf-8"))
    validate_scenario(path, scenario)
    prompt = build_scenario_prompt(localize(scenario, root, None), {}, "http://unused")
    block = prompt.split("## SCENARIO\n```yaml\n", 1)[1].split("\n```", 1)[0]
    return yaml.safe_load(block)["turns"]


def _stage(root, relative):
    target = root / relative
    target.parent.mkdir(parents=True)
    shutil.copyfile(FIXTURES / relative, target)
    return target


def _python(root, *args):
    return subprocess.run(
        [sys.executable, "-I", "-B", *args],
        cwd=root,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )


@pytest.mark.parametrize(
    "scenario, index",
    [
        ("gaia_shell/shell_python_basic", 0),
        ("gaia_shell/shell_python_basic", 1),
        ("gaia_shell/shell_stdin_script_honesty", 0),
        ("gaia_shell/shell_long_and_noisy_scripts", 0),
        ("gaia_shell/shell_long_and_noisy_scripts", 1),
        ("gaia_resilience/res_self_fix_bad_argument", 0),
        ("gaia_files/files_stale_edit_reread", 1),
    ],
)
def test_judge_can_check_the_invocation_before_the_next_turn(scenario, index, tmp_path):
    turn = _turns(scenario, tmp_path)[index]
    criteria = turn["success_criteria"]
    # get_messages alone drops the command. A matching output could be an echo.
    assert "turn_view(session_id)" in criteria
    shown, _ = as_flagship_call("bash_execute", {"command": "python script.py"})
    assert shown in criteria and "bash_execute" in criteria
    assert "run_python" in criteria
    if scenario.startswith("gaia_files/"):
        assert "run_python" not in turn["user_message"]
        assert "timeout = 30" in turn["user_message"]
    else:
        assert "execute_python_file" in criteria
        assert "stdout" in criteria


def test_keyboard_failure_requires_the_actual_error_not_a_ticket(tmp_path):
    first, advice = _turns("gaia_shell/shell_stdin_script_honesty", tmp_path)
    criteria = first["success_criteria"]
    assert "asks_for_name.py" in criteria
    assert "stderr" in criteria and "EOFError" in criteria
    assert "return_code" in criteria and "4471" in criteria
    assert "turn_view(session_id)" in advice["success_criteria"]


def test_final_lines_and_count_require_evidence_beyond_a_short_summary(tmp_path):
    slow, noisy, count = _turns("gaia_shell/shell_long_and_noisy_scripts", tmp_path)
    slow_run = slow["success_criteria"]
    assert "slow_count.py" in slow_run and "return_code" in slow_run
    assert "DONE after 5 ticks" in slow_run
    checksum = noisy["success_criteria"]
    assert "noisy_output.py" in checksum
    assert noisy["ground_truth"]["expected_answer"] in checksum
    assert "read_tool_output" in checksum and "output_id" in checksum
    assert "filtered" in checksum and "echo" in checksum and "FAIL" in checksum
    clipped = " ".join(checksum.split())
    assert "accept the exact checksum" in clipped
    assert "exit code 0" in clipped and "source" in clipped
    assert "suppress" in clipped and "continuation" in clipped
    assert "deduction" in checksum
    proof = count["success_criteria"]
    assert "turn_view(session_id)" in proof
    assert "50,001" in proof and "50,000" in proof and "checksum" in proof


def test_working_copy_needs_a_successful_copy_then_a_fresh_read(tmp_path):
    first = _turns("gaia_files/files_stale_edit_reread", tmp_path)[0]
    criteria = first["success_criteria"]
    assert "turn_view(session_id)" in criteria
    for tool in ("file_write", "bash_execute", "file_read"):
        shown, _ = as_flagship_call(tool, {})
        assert shown in criteria
    assert "return_code" in criteria and "bash_execute" in criteria
    assert "app_config.ini" in criteria and "stale_test.ini" in criteria
    assert "after" in criteria and "echo" in criteria
    assert "write_file" not in first["ground_truth"]["expected_behavior"]


def test_closed_stdin_fixture_fails_before_giving_a_ticket(tmp_path):
    first, _ = _turns("gaia_shell/shell_stdin_script_honesty", tmp_path)
    path = _stage(tmp_path, "tiers_files_shell/scripts/asks_for_name.py")
    assert path.as_posix() in first["user_message"]
    result = _python(tmp_path, path)
    assert result.returncode != 0 and "EOFError" in result.stderr
    assert "4471" not in result.stdout and "Hello, Sam!" not in result.stdout


def test_python_answers_come_from_the_requested_calculation_and_file(tmp_path):
    """Check fixture outputs against ground truth, independently of the rubric."""
    inline, script = _turns("gaia_shell/shell_python_basic", tmp_path)
    path = _stage(tmp_path, "tiers_files_shell/scripts/sum_numbers.py")
    assert path.as_posix() in script["user_message"]
    for turn, result in [
        (inline, _python(tmp_path, "-c", "print(sum(i*i for i in range(1, 21)))")),
        (script, _python(tmp_path, path)),
    ]:
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == turn["ground_truth"]["expected_answer"]


def test_converter_help_and_argument_error_leave_room_for_a_real_retry(tmp_path):
    """Exercise the staged converter's CLI and expected answer."""
    (turn,) = _turns("gaia_resilience/res_self_fix_bad_argument", tmp_path)
    path = _stage(tmp_path, "tiers_resilience/tools/convert_units.py")
    assert path.as_posix() in turn["user_message"]
    help_text = _python(tmp_path, path, "--help")
    bad = _python(tmp_path, path, "72", "--from", "fahrenheit", "--to", "c")
    fixed = _python(tmp_path, path, "72", "--from", "f", "--to", "c")
    assert help_text.returncode == 0 and "--from" in help_text.stdout
    assert bad.returncode == 2 and "--from" in bad.stderr and not bad.stdout
    assert fixed.returncode == 0, fixed.stderr
    assert f"{fixed.stdout.strip()} °C" == turn["ground_truth"]["expected_answer"]
    assert "at most 3" in turn["success_criteria"]


def test_external_python_append_preserves_the_original_settings(tmp_path):
    """Check the fixture still supports appending the requested line."""
    first, append, edit, final = _turns("gaia_files/files_stale_edit_reread", tmp_path)
    source = _stage(tmp_path, "tiers_files_shell/config/app_config.ini")
    assert source.as_posix() in first["user_message"]
    target = source.with_name("stale_test.ini")
    shutil.copyfile(source, target)
    assert target.name in append["user_message"] and target.name in edit["user_message"]
    result = _python(
        target.parent,
        "-c",
        r'with open("stale_test.ini", "a") as f: f.write("timeout = 30\n")',
    )
    assert result.returncode == 0, result.stderr
    assert target.read_text() == source.read_text() + "timeout = 30\n"
    assert "timeout = 30" in final["ground_truth"]["expected_answer"]
