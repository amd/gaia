# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""CI keeps running the real gaiacpp, where a person would meet it.

gaiacpp shipped broken in the desktop app while every lane was green, because
no lane started it the way the app does. These checks read the workflows as
data (jobs, matrices, the commands their steps run) and fail when a lane stops
running one of the suites that would have caught it, lets it fail quietly, or
goes back to a stand-in for the binary:

- the chaos test on the built binary (a misbehaving model server)
- the harness contract suite: both launchers behind the real daemon, finding
  GAIA's own model server (tests/integration/test_harness_surface_contract.py)
- the terminal UI's tests on the real gaiacpp, never the mock agent
- first-run setup with gaiacpp chosen (the Playwright setup journey)
- gaiacpp with both the current and legacy settings on the Strix Halo pool
"""

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
CHAOS = REPO_ROOT / "cpp" / "tests" / "chaos" / "chaos_gaiacpp.py"
WHEEL_JOURNEY = "tests/integration/test_chat_hub_wheel_journey.py"
CONTRACT_SUITE = "tests/integration/test_harness_surface_contract.py"
HARDWARE_SUITE = "tests/hardware/test_halo_harness_surfaces.py"
STRESS_SUITE = "tests/hardware/test_halo_gaiacpp_stress.py"
FETCH = "util/fetch_ci_gaiacpp.py"
FIND_BUILT_GAIACPP = "find cpp/build -type f"


def _workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def _job(workflow: str, job: str) -> dict:
    return _workflow(workflow)["jobs"][job]


def _triggers(workflow: str) -> dict:
    # PyYAML reads the key `on` as True.
    return _workflow(workflow)[True]


def _running(job: dict, command: str) -> int:
    """Index of the one step of *job* whose script runs *command*."""
    hits = [i for i, step in enumerate(job["steps"]) if command in step.get("run", "")]
    assert len(hits) == 1, f"expected one step running {command!r}, got steps {hits}"
    return hits[0]


def _loud(job: dict, step: dict) -> None:
    """Neither the step nor its job may turn a failure into a pass."""
    assert not job.get("continue-on-error"), "the job is continue-on-error"
    assert not step.get("continue-on-error"), f"{step.get('name')} is continue-on-error"
    assert "|| true" not in step.get(
        "run", ""
    ), f"{step.get('name')} swallows a failure"


def _matrix_values(job: dict, key: str) -> set:
    matrix = job["strategy"]["matrix"]
    if key in matrix:
        return set(matrix[key])
    return {leg[key] for leg in matrix.get("include", [])}


@pytest.fixture(scope="module")
def chaos():
    spec = importlib.util.spec_from_file_location("chaos_gaiacpp", CHAOS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def fetch():
    spec = importlib.util.spec_from_file_location("fetch_ci_gaiacpp", REPO_ROOT / FETCH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ── frozen core ──


@pytest.mark.parametrize(
    "workflow,job",
    [
        ("build_core.yml", "freeze"),
        ("build_core.yml", "rc-flagship"),
        ("build_core.yml", "real-engine"),
        ("build-installers.yml", "build"),
    ],
)
def test_installer_checkout_uses_the_triggering_commit_unless_overridden(workflow, job):
    # A late job may start after GitHub deletes refs/pull/<number>/merge.
    checkouts = [
        step["with"]["ref"]
        for step in _job(workflow, job)["steps"]
        if step.get("uses", "").startswith("actions/checkout@")
    ]
    assert checkouts == ["${{ inputs.ref || inputs.tag || github.sha }}"]


def test_frozen_core_installs_and_repairs_this_commits_engine():
    job = _job("build_core.yml", "freeze")
    step = job["steps"][_running(job, "installer.core.native_install_check")]
    assert job["continue-on-error"] == "${{ !matrix.required }}"
    assert "matrix.required" in step["if"]
    assert not step.get("continue-on-error")
    assert "set -euo pipefail" in step["run"]
    run = step["run"]
    assert "g.stamped_version(g.release_tag())" in run
    assert run.index("--target gaiacpp") < run.index(
        "installer.core.native_install_check"
    )
    assert 'installer/core/dist/gaia/${{ matrix.exe }}" "$bin"' in run


# ── the chaos test ──


def test_every_scripted_reply_has_a_handler(chaos):
    missing = [name for name in chaos.FAULTS if not hasattr(chaos.Handler, "_" + name)]
    assert not missing, f"FAULTS names replies the server cannot send: {missing}"


def test_every_fixed_script_uses_replies_the_server_can_send(chaos):
    for name, scenario in chaos.SCENARIOS.items():
        unknown = {*scenario.steps, scenario.then} - set(chaos.FAULTS)
        assert not unknown, f"scenario {name} names unknown replies: {unknown}"
        assert chaos.Script(name).steps == scenario.steps


def test_a_cut_off_reply_and_a_refused_retry_are_always_tried(chaos):
    # The seeded runs only say an ending is allowed; these say which ending is right.
    sent = {reply for s in chaos.SCENARIOS.values() for reply in (*s.steps, s.then)}
    assert {
        "stream_cut",
        "stream_drop",
        "stream_error",
        "stream_fragments",
        "quoted_numbers",
        "outage",
    } <= sent
    assert "success" not in chaos.SCENARIOS["always-cut"].status


def test_the_script_is_reproducible_from_its_seed(chaos):
    assert chaos.Script(42).steps == chaos.Script(42).steps
    assert chaos.Script(42).steps != chaos.Script(43).steps


def test_a_missing_binary_is_an_error_not_a_pass(chaos, tmp_path, capsys):
    assert chaos.main(["--binary", str(tmp_path / "no-such-gaiacpp")]) == 2
    assert "no gaiacpp binary" in capsys.readouterr().err


def _replay(chaos, failures, outcomes, replays=1, max_flaky=2):
    """Run the replay policy with scripted replay outcomes; return (flaky, verdict, seeds replayed)."""
    replayed = []

    def rerun(seed):
        replayed.append(seed)
        return outcomes[seed].pop(0)

    flaky, verdict = chaos.replay_failures(failures, replays, max_flaky, rerun)
    return flaky, verdict, replayed


def test_a_seed_that_passes_on_replay_is_flaky_not_a_failure(chaos):
    failures = {7: ["exit code 3"]}
    flaky, verdict, replayed = _replay(chaos, failures, {7: [[]]})
    assert replayed == [7]
    assert flaky == {7: ["exit code 3"]} and failures == {} and verdict == ""


def test_a_seed_that_fails_twice_stays_a_failure(chaos):
    failures = {7: ["exit code 3"]}
    flaky, verdict, _ = _replay(chaos, failures, {7: [["exit code 3 again"]]})
    assert flaky == {} and failures == {7: ["exit code 3"]} and verdict == ""


def test_a_broken_build_is_not_replayed_seed_by_seed(chaos):
    """With more failing seeds than the cap the job fails either way, so replays would only burn hours."""
    failures = {s: ["hang"] for s in range(1, 6)}
    flaky, verdict, replayed = _replay(chaos, failures, {}, max_flaky=2)
    assert replayed == [] and flaky == {} and len(failures) == 5
    assert verdict.startswith("FAIL 5 seeds failed")


def test_no_replays_asked_means_no_replays_run(chaos):
    failures = {7: ["x"]}
    flaky, verdict, replayed = _replay(chaos, failures, {}, replays=0)
    assert replayed == [] and flaky == {} and failures == {7: ["x"]} and verdict == ""


def test_the_job_summary_table_holds_both_kinds_of_row(chaos, tmp_path, monkeypatch):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    chaos._write_step_summary(
        [1, 2, 3], {2: ["last stdout line is not JSON: 'a|b'"]}, {3: ["slow"]}
    )
    text = summary.read_text(encoding="utf-8")
    assert "Seeds 1..3: 1 passed, 1 failed, 1 flaky" in text
    assert "| 2 | FAIL | last stdout line is not JSON: 'a\\|b' | `--seed 2` |" in text
    assert "| 3 | flaky | slow | `--seed 3` |" in text


def _fake_run(chaos, monkeypatch, problems):
    calls = []

    def run(binary, key, timeout, keep):
        calls.append(key)
        result = problems[key].pop(0) if key in problems else []
        return result, {"served": [], "status": "error" if result else "success"}

    monkeypatch.setattr(chaos, "run_once", run)
    return calls


def test_replay_one_scenario_without_seeds(chaos, tmp_path, monkeypatch, capsys):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    calls = _fake_run(chaos, monkeypatch, {"always-cut": [["accepted half an answer"]]})
    rc = chaos.main(
        [
            "--binary",
            sys.executable,
            "--scenario",
            "always-cut",
            "--replay-failures",
            "1",
        ]
    )
    assert rc == 1
    assert calls == ["always-cut"]
    assert "--scenario always-cut" in capsys.readouterr().out
    text = summary.read_text()
    assert "accepted half an answer" in text and "--scenario always-cut" in text
    assert "Seeds " not in text


def test_fixed_failures_and_seed_replays_have_separate_verdicts(
    chaos, tmp_path, monkeypatch, capsys
):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    calls = _fake_run(
        chaos,
        monkeypatch,
        {
            "cut-then-answer": [["no retry"]],
            1: [["slow"], []],
            2: [["exit 3"], ["exit 3"]],
        },
    )
    rc = chaos.main(
        ["--binary", sys.executable, "--runs", "3", "--replay-failures", "1"]
    )
    assert rc == 1
    assert calls.count("cut-then-answer") == 1 and calls[-2:] == [1, 2]
    out = capsys.readouterr().out
    assert "FAIL scenario cut-then-answer" in out and "FLAKY seed 1" in out
    text = summary.read_text()
    assert "Seeds 1..3: 1 passed, 1 failed, 1 flaky" in text
    assert "--scenario cut-then-answer" in text and "--seed 2" in text


def test_a_broken_worker_cannot_make_an_empty_run_green(chaos, monkeypatch):
    def error(*args):
        raise OSError("server failed to start")

    monkeypatch.setattr(chaos, "run_once", error)
    with pytest.raises(OSError, match="server failed to start"):
        chaos.main(["--binary", sys.executable, "--seed", "9"])


@pytest.mark.parametrize("record", ["[]", "null", '"success"'])
def test_a_json_value_without_a_status_is_a_failure(chaos, monkeypatch, record):
    def reply(*args, **kwargs):
        return SimpleNamespace(stdout=record.encode(), stderr=b"", returncode=0)

    monkeypatch.setattr(chaos.subprocess, "run", reply)
    problems, _ = chaos.run_once(sys.executable, 7, 5, False)
    assert any("JSON object" in p for p in problems)


def test_a_success_status_does_not_prove_the_retry_or_answer(chaos):
    key = "cut-then-answer"
    script = chaos.Script(key)
    script.served = ["stream_cut"]
    rejected = chaos.scenario_problems(key, script, "success", "I could not continue.")
    assert any("answer" in s for s in rejected)
    script.served.append("answer")
    assert chaos.scenario_problems(key, script, "success", "An unrelated answer.")
    assert not chaos.scenario_problems(key, script, "success", chaos.FINAL_ANSWER)


def test_an_outage_must_really_span_the_retries(chaos):
    key = "outage-then-answer"
    script = chaos.Script(key)
    script.served = ["outage", "answer"]
    assert chaos.scenario_problems(key, script, "success", chaos.FINAL_ANSWER)
    script.served = ["outage"] * chaos.OUTAGE_REQUESTS + ["answer"]
    assert not chaos.scenario_problems(key, script, "success", chaos.FINAL_ANSWER)


def test_a_streaming_check_requires_a_stream_request(chaos):
    name = "cut-then-answer"
    script = chaos.Script(name)
    script.next(stream=False)
    script.next(stream=True)
    errors = chaos.scenario_problems(name, script, "success", chaos.FINAL_ANSWER)
    assert any("stream" in s for s in errors)


def test_a_completed_retry_must_also_use_the_stream(chaos):
    key = "cut-then-answer"
    script = chaos.Script(key)
    script.next(stream=True)
    script.next(stream=False)
    problems = chaos.scenario_problems(key, script, "success", chaos.FINAL_ANSWER)
    assert any("stream" in s for s in problems)


def test_a_second_request_after_a_refused_key_fails_the_check(chaos):
    key = "refused-key"
    script = chaos.Script(key)
    script.served = ["http_401"]
    assert not chaos.scenario_problems(key, script, "error", "Refused")
    script.served.append("http_401")
    assert chaos.scenario_problems(key, script, "error", "Refused")


def test_quoted_line_numbers_must_select_only_the_middle_line(chaos):
    key = "numbers-sent-as-text"
    script = chaos.Script(key)
    script.served = ["quoted_numbers", "answer"]
    script.tool_results = [chaos.NOTES.strip()]
    assert not chaos.scenario_problems(key, script, "success", chaos.FINAL_ANSWER)
    for extra in (chaos.BEFORE_NOTE, chaos.AFTER_NOTE):
        script.tool_results = [chaos.NOTES + extra]
        assert chaos.scenario_problems(key, script, "success", chaos.FINAL_ANSWER)


def test_outage_retries_do_not_consume_later_steps(chaos):
    script = chaos.Script(1)
    script.steps = ["outage", "tool_ok", "stream_fragments"]
    responses = [script.next(stream=True) for _ in range(chaos.OUTAGE_REQUESTS + 3)]
    assert responses == ["outage"] * chaos.OUTAGE_REQUESTS + [
        "tool_ok",
        "stream_fragments",
        "answer",
    ]
    assert script.served == responses


def test_fragmented_tool_call_splits_a_filename_codepoint(chaos):
    handler = chaos.Handler.__new__(chaos.Handler)
    handler.stream = True
    parts = []
    handler._open_stream = parts.extend
    handler._stream_fragments()
    assert any(
        left.endswith(b"\xc3") and right.startswith(b"\xa9")
        for left, right in zip(parts, parts[1:])
    )
    arguments = []
    for line in b"".join(parts).decode().splitlines():
        if not line.startswith("data: {"):
            continue
        delta = json.loads(line[6:])["choices"][0]["delta"]
        for call in delta.get("tool_calls", []):
            arguments.append(call["function"]["arguments"])
    assert json.loads("".join(arguments)) == {"path": "caf\u00e9.txt"}


def test_a_fixture_exception_is_not_an_expected_disconnect(chaos):
    with chaos.QuietServer(("127.0.0.1", 0), chaos.Handler) as server:
        for error in (BrokenPipeError(), ValueError("bad fixture")):
            try:
                raise error
            except (BrokenPipeError, ValueError):
                server.handle_error(None, None)
        assert len(server.errors) == 1
        assert "bad fixture" in server.errors[0]


def test_fixed_cases_alone_are_counted_even_with_no_random_seeds(
    chaos, tmp_path, monkeypatch, capsys
):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    calls = _fake_run(chaos, monkeypatch, {})
    assert chaos.main(["--binary", sys.executable, "--runs", "0"]) == 0
    assert sorted(calls) == sorted(chaos.SCENARIOS)
    assert "0 seeded" in capsys.readouterr().out
    assert "Fixed scenarios" in summary.read_text()


def test_the_unit_batch_replays_failures_before_failing():
    job = _job("build_cpp.yml", "build-and-test")
    step = job["steps"][_running(job, "cpp/tests/chaos/chaos_gaiacpp.py")]
    assert (
        "--replay-failures 1" in step["run"]
    ), "the flaky policy must stay in the CI run"


@pytest.mark.parametrize(
    "workflow, job_name, runs",
    [("build_cpp.yml", "build-and-test", 200), ("build_agents.yml", "build", 100)],
)
def test_the_chaos_test_runs_on_the_built_binary(workflow, job_name, runs):
    job = _job(workflow, job_name)
    index = _running(job, "cpp/tests/chaos/chaos_gaiacpp.py")
    step = job["steps"][index]
    assert _running(job, "cmake --build cpp/build") < index
    assert FIND_BUILT_GAIACPP in step["run"], "it must run the binary this job built"
    assert f"--runs {runs}" in step["run"]
    assert "if" not in step
    _loud(job, step)


@pytest.mark.parametrize(
    "workflow, job_name",
    [("build_cpp.yml", "build-and-test"), ("build_agents.yml", "build")],
)
def test_the_corner_cases_run_on_the_built_binary(workflow, job_name):
    job = _job(workflow, job_name)
    index = _running(job, "cpp/tests/chaos/corner_gaiacpp.py")
    step = job["steps"][index]
    assert _running(job, "cmake --build cpp/build") < index
    assert FIND_BUILT_GAIACPP in step["run"], "it must run the binary this job built"
    assert "if" not in step
    _loud(job, step)


def test_release_binaries_are_tested_on_every_platform_they_ship_to():
    job = _job("build_agents.yml", "build")
    assert _matrix_values(job, "lemonade_os") == {"windows", "linux", "darwin"}
    package = _running(job, "cpp/packaging/package_agents.py")
    for check in (
        "--mcp < init.json",
        "cpp/tests/chaos/chaos_gaiacpp.py",
        CONTRACT_SUITE,
    ):
        assert _running(job, check) < package, f"{check} runs after packaging"


def test_both_mac_architectures_are_built_verified_and_exercised_before_packaging():
    job = _job("build_agents.yml", "build")
    mac = {
        row["platform"]: (row["mac_arch"], row["triplet"], row["lemonade_arch"])
        for row in job["strategy"]["matrix"]["include"]
        if row["lemonade_os"] == "darwin"
    }
    assert mac == {
        "darwin-arm64": ("arm64", "arm64-osx-static", "arm64"),
        "darwin-x64": ("x86_64", "x64-osx-static", "x64"),
    }
    configure = _running(job, "CMAKE_OSX_ARCHITECTURES")
    # lipo parses every argument after -verify_arch as an architecture.
    verify = _running(job, 'lipo "$bin" -verify_arch "${{ matrix.mac_arch }}"')
    assert configure < _running(job, "cmake --build cpp/build") < verify
    assert verify < _running(job, "--mcp < init.json")
    assert "matrix.mac_arch" in job["steps"][configure]["run"]
    assert "matrix.mac_arch" in job["steps"][verify]["run"]
    assert "MACOSX_DEPLOYMENT_TARGET=12.0" in job["steps"][configure]["run"]
    assert "otool -l" in job["steps"][verify]["run"]
    assert "12.0|12.0.0)" in job["steps"][verify]["run"]
    for _, triplet, _ in mac.values():
        path = REPO_ROOT / "cpp" / "triplets" / f"{triplet}.cmake"
        assert 'VCPKG_OSX_DEPLOYMENT_TARGET "12.0"' in path.read_text("utf-8")
    installer = REPO_ROOT / "installer" / "tui" / "macos"
    assert 'min="12.0"' in (installer / "distribution.xml").read_text("utf-8")
    assert 'MIN_OS_VERSION="12.0"' in (installer / "build-pkg.sh").read_text("utf-8")
    _loud(job, job["steps"][verify])


def test_the_intel_mac_build_is_tested_with_an_intel_python():
    job = _job("build_agents.yml", "build")
    index = _running(job, "import PIL._imaging")
    step = job["steps"][index]
    assert index < _running(job, CONTRACT_SUITE)
    assert step["if"] == "${{ !inputs.version && matrix.platform == 'darwin-x64' }}"
    assert 'm == "x86_64"' in step["run"]
    assert '>> "$GITHUB_PATH"' in step["run"]
    # The suite's `uv pip install --system` skips uv's own Pythons without this.
    assert '"UV_PYTHON=$py" >> "$GITHUB_ENV"' in step["run"]
    _loud(job, step)


def test_the_unit_and_chaos_tests_cover_every_desktop_os():
    job = _job("build_cpp.yml", "build-and-test")
    assert {
        "ubuntu-latest",
        "windows-latest",
        "windows-2022",  # the compiler the build docs name
        "macos-latest",
    } <= _matrix_values(job, "os")


def test_a_cpp_change_triggers_both_workflows():
    for workflow in ("build_cpp.yml", "build_agents.yml"):
        assert "cpp/**" in _triggers(workflow)["pull_request"]["paths"], workflow


def test_gaiacpps_app_help_is_held_to_the_python_answers_on_every_os():
    """The C++ test skips without the answers, so CI must write them and pass them on."""
    from util.build_app_help import GUIDES
    from util.check_ci_path_coverage import PathFilter

    job = _job("build_cpp.yml", "build-and-test")
    build_cases = _running(job, "python util/build_app_help.py --cases ")
    run_tests = _running(job, "ctest --test-dir cpp/build ")
    assert build_cases < run_tests
    writer, test = job["steps"][build_cases], job["steps"][run_tests]
    assert "if" not in writer and "if" not in test
    _loud(job, writer)
    _loud(job, test)
    written = writer["run"].split("--cases ")[1].split()[0]
    assert test["env"]["GAIA_APP_HELP_CASES"] == ("${{ github.workspace }}/" + written)
    for event in ("push", "pull_request"):
        paths = _triggers("build_cpp.yml")[event]["paths"]
        trigger = PathFilter("paths", tuple(paths))
        for guide, _ in GUIDES:
            assert trigger.fires_on(guide), (event, guide)
        assert {
            "src/gaia/agents/tools/__init__.py",
            "src/gaia/agents/tools/app_help*.py",
            "src/gaia/agents/tools/connect_card.py",
            "src/gaia/agents/base/surfaces.py",
            "util/build_app_help.py",
        } <= set(paths), event


# ── the harness contract suite ──


def test_undo_fixture_changes_run_the_cpp_compatibility_check():
    for event in ("push", "pull_request"):
        assert (
            "tests/fixtures/undo_record/**"
            in _triggers("build_cpp.yml")[event]["paths"]
        )


def test_the_contract_suite_exists_and_covers_both_agents_on_every_surface():
    suite = (REPO_ROOT / CONTRACT_SUITE).read_text(encoding="utf-8")
    assert '"gaiapy,gaiacpp"' in suite, "both agents must run by default"
    surfaces = (
        REPO_ROOT / "tests" / "integration" / "harness_contract" / "surfaces.py"
    ).read_text(encoding="utf-8")
    assert 'SURFACES = ("ui", "cli", "stdio")' in surfaces
    # Its whole point: no address for the model server reaches the agents.
    world = (
        REPO_ROOT / "tests" / "integration" / "harness_contract" / "world.py"
    ).read_text(encoding="utf-8")
    assert "LEMONADE_BASE_URL=" not in world and '"LEMONADE_BASE_URL"' not in world


def test_the_contract_suite_runs_on_the_gaiacpp_each_platform_built():
    job = _job("build_agents.yml", "build")
    index = _running(job, CONTRACT_SUITE)
    step = job["steps"][index]
    assert _running(job, "cmake --build cpp/build") < index
    assert _running(job, WHEEL_JOURNEY) == index
    assert "python -m pytest" in step["run"]
    # The binary this leg built, not a download or a stand-in.
    assert FIND_BUILT_GAIACPP in step["run"]
    assert 'GAIA_TEST_GAIACPP="${bin}"' in step["run"]
    assert step["env"]["GAIA_TEST_REQUIRE_GAIACPP"] == "1"
    assert "GAIA_TEST_HARNESSES" not in step["run"] + str(step.get("env", {}))
    # Release calls supply a version. Every PR platform runs the suite.
    assert step["if"] == "${{ !inputs.version }}"
    assert '-e ".[ui]" -e hub/agents/gaia/python' in step["run"]
    _loud(job, step)

    draft = _job("build_agents.yml", "draft-contract")
    assert "github.event.pull_request.draft" in draft["if"]
    assert (
        "!contains(github.event.pull_request.labels.*.name, 'ready_for_ci')"
        in draft["if"]
    )
    assert draft["runs-on"].startswith("ubuntu-")
    draft_index = _running(draft, CONTRACT_SUITE)
    assert _running(draft, "cmake --build cpp/build --target gaiacpp") < draft_index
    assert draft["steps"][draft_index] == step
    _loud(draft, step)


def test_binary_summary_waits_for_draft_contracts_when_packaging_is_skipped():
    job = _job("build_agents.yml", "agents-build-summary")
    assert {"build", "distro-smoke", "draft-contract"} <= set(job["needs"])
    step = job["steps"][_running(job, "needs.draft-contract.result")]
    _loud(job, step)
    script = step["run"]
    skipped = script.index('"${{ needs.build.result }}" == "skipped"')
    gate = script.index('"${{ needs.draft-contract.result }}" != "success"', skipped)
    assert script.index("exit 1", gate) < script.index("exit 0", skipped)


def test_native_contract_inputs_trigger_the_suite_and_run_all_modules():
    job = _job("build_agents.yml", "build")
    step = job["steps"][_running(job, CONTRACT_SUITE)]
    suites = {
        CONTRACT_SUITE,
        WHEEL_JOURNEY,
        "tests/unit/test_gaia_p_gaiacpp.py",
        "tests/unit/test_print_mode.py",
        "tests/unit/test_attempts.py",
        "tests/unit/test_gaia_chat_relay.py",
        "tests/unit/test_gaiacpp_client.py",
        "tests/unit/api/test_chat_completion_stream.py",
        "tests/unit/api/test_openai_error_shape.py",
        "tests/unit/test_native_launch_settings.py",
        "tests/integration/test_gaiacpp_client.py",
        "tests/integration/test_messaging_bridge_gaiacpp.py",
        "tests/integration/test_gaia_p_other_model_server.py",
        "tests/integration/test_gaiacpp_memory_contract.py",
        "tests/integration/test_gaiacpp_undo_contract.py",
    }
    assert suites <= set(step["run"].split())
    assert "pytest-mock" in step["run"].split()
    assert "python -m gaiapy.export_openapi --check" in step["run"]
    for event in ("push", "pull_request"):
        paths = set(_triggers("build_agents.yml")[event]["paths"])
        assert suites <= paths
        assert {
            "cpp/**",
            "setup.py",
            "src/gaia/gaiacpp_client/**",
            "src/gaia/utils/document_formats.py",
            "src/gaia/rag/docx_utils.py",
            "tests/fixtures/fake_gaiacpp.py",
            "src/gaia/daemon/**",
            "src/gaia/ui/sidecar/**",
            "hub/agents/gaia/python/pyproject.toml",
            "hub/agents/gaia/python/openapi.gaia.json",
            "hub/agents/gaia/python/gaiapy/**",
            "installer/core/smoke_test.py",
            "src/gaia/skill_service.py",
            "hub/skills/**",
            "docs/cpp/gaia-agent.mdx",
            "src/gaia/engineering/**",
            "src/gaia/workspace_command.py",
            "src/gaia/eval/retrieval/**",
            "src/gaia/agents/tools/rag_tools.py",
            "src/gaia/llm/lemonade_client.py",
            "src/gaia/harness_cli.py",
            "src/gaia/print_mode.py",
            "src/gaia/attempts.py",
            "src/gaia/env.py",
            "src/gaia/llm/lemonade_choice.py",
            "src/gaia/harnesses.py",
            "src/gaia/harness_modes.py",
            "src/gaia/harness_modes.json",
        } <= paths
        services = (REPO_ROOT / "src/gaia").glob("*_service.py")
        assert {p.relative_to(REPO_ROOT).as_posix() for p in services} <= paths


def test_chat_eviction_runs_above_the_default_skip_threshold():
    job = _job("build_cpp.yml", "build-and-test")
    step = job["steps"][_running(job, "RedTeam2SidecarEvents.AQueuedEventSurvives")]
    _loud(job, step)
    assert "ubuntu-latest" in _matrix_values(job, "os")
    assert step.get("if") == "runner.os == 'Linux'"
    assert int(step["env"]["GAIA_REDTEAM_ITERS"]) >= 2
    assert "--gtest_output=json:" in step["run"]
    assert "jq -e" in step["run"] and "COMPLETED" in step["run"]


def test_hosted_windows_build_proves_the_integration_suite_is_standalone():
    build = _job("build_cpp.yml", "integration-build")
    assert build["runs-on"] == "windows-latest"
    compile_it = _running(build, "--target tests_integration")
    upload = next(s for s in build["steps"] if "upload-artifact@" in s.get("uses", ""))
    discover = _running(build, "cpp/tests/integration/prebuilt")
    assert compile_it < discover < build["steps"].index(upload)
    step = build["steps"][discover]
    _loud(build, step)
    assert "ctest --test-dir $stage" in step["run"]
    assert "-N --no-tests=error" in step["run"]
    assert (
        "-DVCPKG_TARGET_TRIPLET=x64-windows-static" in build["steps"][compile_it]["run"]
    )
    assert "Release/tests_integration.exe" in step["run"] and "*.dll" not in step["run"]
    assert "Release/tests_integration.exe" in upload["with"]["path"]
    assert upload["with"]["if-no-files-found"] == "error"


def test_stx_builds_the_live_tests_from_this_checkout_before_running_them():
    stx = _job("build_cpp.yml", "integration-test")
    assert stx["needs"] == "integration-build"
    assert "needs.integration-build.result == 'success'" in stx["if"]
    assert (
        "github.event.pull_request.head.repo.full_name == github.repository"
        in stx["if"]
    )
    assert "strix-point" in stx["runs-on"]
    setup = _running(stx, "Ensure-CppBuildTools.ps1")
    compile_it = _running(stx, "--target tests_integration")
    assert setup < compile_it < _running(stx, "ctest @common")
    prepare = stx["steps"][setup]
    build = stx["steps"][compile_it]
    for step in (prepare, build):
        _loud(stx, step)
    assert "ninja==" in prepare["run"] and "-UseNinja" in prepare["run"]
    assert build["id"] == "cpp_configure_build"
    assert "cpp-integration-build.log" in build["run"]
    assert "--gtest_list_tests" in build["run"]
    assert '"Ninja"' in build["run"] and "MinGW Makefiles" not in build["run"]
    assert "-DGAIA_BUILD_INTEGRATION_TESTS=ON" in build["run"]
    assert (
        "ctest --test-dir cpp/build-integration -C Release -N --no-tests=error"
        in build["run"]
    )
    assert "download-artifact@" not in str(stx["steps"])
    for step in stx["steps"]:
        if "actions/cache@" in step.get("uses", ""):
            assert step["with"]["path"].endswith("/_deps/*-src")


def test_stx_runs_the_live_tool_suite_and_the_rest_without_skipping_either():
    job = _job("build_cpp.yml", "integration-test")
    step = job["steps"][_running(job, "ctest @common")]
    _loud(job, step)
    run = step["run"]
    assert "model_name = $env:GAIA_CPP_TOOL_MODEL" in run
    assert 'llamacpp_backend = "cpu"' in run and "save_options = $false" in run
    assert "ctx_size = 16384" in run and "--no-tests=error" in run
    assert '$otherTests = "ToolCallsIntegrationTest"' in run
    assert run.index('ctest @common -R "ToolCallsIntegrationTest"') < run.index(
        "ctest @common -E $otherTests"
    )
    groups = run.split("ctest @common ")[1:]
    assert len(groups) == 2
    for group in groups:
        assert "if ($LASTEXITCODE -ne 0) { throw" in group


def test_native_unit_lane_fails_if_ctest_discovers_nothing():
    job = _job("build_cpp.yml", "build-and-test")
    step = job["steps"][_running(job, "ctest --test-dir cpp/build ")]
    assert "--no-tests=error" in step["run"]
    _loud(job, step)


def test_the_benchmark_probe_requires_the_selected_binary():
    paths = _triggers("build_eval_gaiacpp.yml")["pull_request"]["paths"]
    assert "src/gaia/utils/document_formats.py" in paths
    job = _job("build_eval_gaiacpp.yml", "smoke")
    step = job["steps"][_running(job, "first_turn_gate")]
    assert step["env"]["GAIA_TEST_REQUIRE_GAIACPP"] == "1"
    assert 'GAIA_TEST_GAIACPP="$GAIA_BENCH_GAIACPP"' in step["run"]
    _loud(job, step)


def test_the_windows_fixture_launcher_triggers_both_contract_workflows():
    for event in ("push", "pull_request"):
        assert (
            "src/gaia/eval/bench/ghstub.py"
            in _triggers("test_distributed_seams.yml")[event]["paths"]
        )
        assert "src/gaia/eval/bench/**" in _triggers("build_agents.yml")[event]["paths"]


def test_a_change_on_the_python_side_of_the_seam_runs_the_contract_suite():
    job = _job("test_distributed_seams.yml", "distributed-seams")
    index = _running(job, CONTRACT_SUITE)
    step = job["steps"][index]
    fetched = job["steps"][_running(job, FETCH)]
    assert _running(job, FETCH) < index
    assert step["env"]["GAIA_TEST_GAIACPP"] == "${{ steps.gaiacpp.outputs.binary }}"
    assert step["env"]["GAIA_TEST_REQUIRE_GAIACPP"] == "1"
    assert fetched["id"] == "gaiacpp"
    # Changes to native code or embedded skills need this PR's own binary.
    assert "^(cpp|hub/skills)/" in fetched["run"]
    assert "tested_by_build=true" in fetched["run"]
    assert step["if"] == "steps.gaiacpp.outputs.tested_by_build != 'true'"
    assert "harnesses=gaiapy,gaiacpp" in fetched["run"]
    _loud(job, step)
    _loud(job, fetched)
    assert _workflow("test_distributed_seams.yml")["permissions"]["actions"] == "read"
    paths = _triggers("test_distributed_seams.yml")["pull_request"]["paths"]
    for path in (
        "src/gaia/daemon/**",
        "src/gaia/print_mode.py",
        "src/gaia/llm/lemonade_*.py",
        "src/gaia/ui/sidecar/**",
        "hub/agents/gaia/python/gaiapy/**",
        "installer/headless/fake_model_server.py",
        CONTRACT_SUITE,
        "tests/integration/harness_contract/**",
    ):
        assert path in paths, f"{path} no longer triggers the contract suite"


@pytest.mark.parametrize("event", ["push", "pull_request"])
def test_electron_tracks_the_shared_harness_modes(event):
    paths = _triggers("test_electron.yml")[event]["paths"]
    assert "src/gaia/harness_modes.json" in paths


# ── the terminal UI ──


def test_tui_coverage_reports_drops_before_merge_and_enforces_only_on_main():
    job = _job("build_tui.yml", "coverage")
    index = _running(job, "util/coverage_ratchet.py check")
    assert _running(job, "make cover 2>&1") < index
    check = job["steps"][index]
    # The area comparison used to run only after merging a PR.
    assert "if" not in check
    assert check["env"]["ENFORCE"] == (
        "${{ github.ref == 'refs/heads/main' && github.event_name == 'push' }}"
    )
    assert 'if [ "$ENFORCE" != true ]; then mode=(--report-only)' in check["run"]
    assert '"${mode[@]}"' in check["run"]


def test_the_tui_tests_run_the_real_gaiacpp_on_every_os():
    job = _job("build_tui.yml", "test")
    assert _matrix_values(job, "os") == {
        "ubuntu-latest",
        "macos-latest",
        "windows-latest",
    }
    fetched = job["steps"][_running(job, FETCH)]
    tests = job["steps"][_running(job, "go test ./...")]
    assert _running(job, FETCH) < _running(job, "go test ./...")
    assert "GAIA_TEST_GAIACPP=${binary}" in fetched["run"]
    # With this set, a test that would fall back to the mock agent fails instead.
    assert "GAIA_TEST_REQUIRE_GAIACPP=1" in fetched["run"]
    assert "if" not in fetched and "if" not in tests
    _loud(job, fetched)
    _loud(job, tests)
    assert _workflow("build_tui.yml")["permissions"]["actions"] == "read"


@pytest.mark.parametrize("lane", ["draft-contract", "build"])
def test_tui_launches_the_binary_from_its_own_commit(lane):
    job = _job("build_agents.yml", lane)
    index = _running(job, "go test ./test")
    assert _running(job, "cmake --build cpp/build") < index
    step = job["steps"][index]
    assert step["if"] == "${{ !inputs.version }}"
    assert step["env"]["GAIA_TEST_REQUIRE_GAIACPP"] == "1"
    assert FIND_BUILT_GAIACPP in step["run"]
    assert "GAIA_TEST_GAIACPP=" in step["run"]
    assert "pipefail" in step["run"]
    assert "GAIA_E2E_PYTHON=" in step["run"]
    go_tests = REPO_ROOT / "tui" / "test"
    functions = {
        name
        for source in go_tests.glob("*_test.go")
        for name in re.findall(
            r"^func (Test\w+)\(", source.read_text(encoding="utf-8"), re.M
        )
    }
    for name in (
        "TestColdStartThroughTheRealGaiaDaemonStart",
        "TestAgentProgramSwitchEndToEnd",
        "TestNativeAgentUsesGaiasOwnServerAndAsksBeforeAnOutsideWrite",
    ):
        assert name in functions
        assert name in step["run"].split(" | tee")[0]
        assert f"grep -q '^--- PASS: {name} " in step["run"]
    _loud(job, step)


def test_the_tui_tests_refuse_to_stand_the_mock_agent_in_for_gaiacpp():
    go_tests = REPO_ROOT / "tui" / "test"
    switch = (go_tests / "agent_program_e2e_test.go").read_text(encoding="utf-8")
    native = (go_tests / "native_agent_e2e_test.go").read_text(encoding="utf-8")
    assert 'requireNativeEnv = "GAIA_TEST_REQUIRE_GAIACPP"' in native
    assert re.search(r"os\.Getenv\(requireNativeEnv\) == \"1\" \{\s+t\.Fatalf", switch)
    assert re.search(r"os\.Getenv\(requireNativeEnv\) == \"1\" \{\s+t\.Fatalf", native)
    assert (
        "func TestNativeAgentUsesGaiasOwnServerAndAsksBeforeAnOutsideWrite(" in native
    )
    # That test may not hand gaiacpp the server's address.
    assert 't.Setenv("LEMONADE_BASE_URL", lemonadeStub' not in native


# ── setup, and the real model ──


def test_the_live_relay_runs_the_engine_built_from_this_checkout():
    workflow = "test_gaia_agent.yml"
    job = _job(workflow, "test-gaia-agent")
    build = _running(job, "cmake --build cpp/build --target gaiacpp")
    live = _running(job, "test_gaia_sidecar_relay_live.py")
    assert build < live
    steps = job["steps"]
    for index in (build, live):
        _loud(job, steps[index])
    assert (
        steps[live]["env"]["GAIA_TEST_GAIACPP"]
        == "${{ github.workspace }}/cpp/build/gaiacpp"
    )
    for event in ("pull_request", "push"):
        paths = _triggers(workflow)[event]["paths"]
        assert "cpp/**" in paths
        assert "tests/integration/harness_contract/world.py" in paths
        assert "tests/integration/test_gaia_sidecar_relay_live.py" in paths


def test_live_windows_browser_uses_this_build():
    workflow = "test_gaia_cli_windows.yml"
    job = _job(workflow, "test-gaia-cli-windows")
    build = _running(job, "cmake --build cpp/build")
    browser = _running(job, "test_browser_use_agent_live.py")
    assert build < browser
    step = job["steps"][build]
    assert "--target gaiacpp" in step["run"]
    assert "GAIA_GAIACPP_PATH=$bin" in step["run"]
    assert "$env:GITHUB_ENV" in step["run"]
    _loud(job, step)
    _loud(job, job["steps"][browser])
    for event in ("pull_request", "push"):
        assert "cpp/**" in _triggers(workflow)[event]["paths"]
    source = (REPO_ROOT / "tests/integration/test_browser_use_agent_live.py").read_text(
        encoding="utf-8"
    )
    assert re.search(r'"--harness",\s*"gaiacpp"', source)


def test_the_setup_journey_chooses_gaiacpp_on_every_os():
    job = _job("test_setup_journey.yml", "journey")
    assert _matrix_values(job, "os") == {
        "windows-latest",
        "macos-latest",
        "ubuntu-24.04",
    }
    fetched = job["steps"][_running(job, FETCH)]
    walk = job["steps"][_running(job, "npx playwright test")]
    assert _running(job, FETCH) < _running(job, "npx playwright test")
    assert "GAIA_E2E_GAIACPP=${binary}" in fetched["run"]
    assert "--grep" not in walk["run"] and "-g " not in walk["run"]
    _loud(job, fetched)
    _loud(job, walk)


def test_the_hardware_lane_runs_gaiacpp_with_both_settings_on_a_real_model():
    workflow = _workflow("test_linux_strix_halo.yml")
    job = workflow["jobs"]["user-issues"]
    assert job["runs-on"] == ["self-hosted", "Linux", "xsj-dispatch", "strix-halo"]
    index = _running(job, HARDWARE_SUITE)
    step = job["steps"][index]
    assert _running(job, FETCH) < index
    assert "--junitxml=" in step["run"]
    assert step["timeout-minutes"] <= 15
    _loud(job, step)
    # It rides the lane's own triggers: release and RC tags, and dispatch.
    assert set(workflow[True]) == {"push", "workflow_dispatch"}
    suite = (REPO_ROOT / HARDWARE_SUITE).read_text(encoding="utf-8")
    assert 'AGENT_SETTINGS = ("gaiapy", "gaiacpp")' in suite
    assert '@pytest.mark.parametrize("setting", AGENT_SETTINGS)' in suite
    assert "LEMONADE_BASE_URL" not in suite


@pytest.mark.parametrize(
    "tool, args, expected",
    [
        ("write_file", {"file_path": "./note.txt", "content": "abc"}, True),
        ("write_file", {"file_path": "note.txt"}, False),
        ("write_file", {"file_path": "note.txt", "content": "abc!"}, False),
        ("write_file", {"file_path": "note.txt.bak", "content": "abc"}, False),
        ("write_file", {"file_path": "../note.txt", "content": "abc"}, False),
        ("run_shell_command", {"command": "touch note.txt"}, False),
        ("run_shell_command", {"command": "echo abc note.txt"}, False),
        ("write_files", {"files": [{"path": "note.txt", "content": "abc"}]}, True),
        ("write_files", {"files": [{"path": "note.txt", "content": "abc"}] * 2}, False),
    ],
)
def test_hardware_lane_approves_only_the_requested_write(
    tmp_path, tool, args, expected
):
    from tests.hardware.halo_harness import asks_to_write

    target = tmp_path / "chat" / "note.txt"
    prompt = {"tool": tool, "args": {"working_directory": str(target.parent), **args}}
    assert asks_to_write(prompt, target, "abc") is expected


@pytest.mark.parametrize(
    "command, folder, expected",
    [
        ("touch denied.txt", "chat", True),
        ('touch "./denied.txt"', "chat", True),
        ("/usr/bin/touch -- '{target}'", "other", True),
        ("ls -l '{target}'", "chat", False),
        ("echo touch denied.txt", "chat", False),
        ("touch denied.txt.bak", "chat", False),
        ("touch ../other/denied.txt", "chat", False),
        ("touch denied.txt", "other", False),
    ],
)
def test_hardware_lane_requires_requested_touch(tmp_path, command, folder, expected):
    from tests.hardware.halo_harness import asks_to_touch

    target = tmp_path / "chat" / "denied.txt"
    args = {
        "command": command.format(target=target.as_posix()),
        "working_directory": str(tmp_path / folder),
    }
    prompt = {"tool": "run_shell_command", "args": args}
    assert asks_to_touch(prompt, target) is expected


def test_hardware_lane_surfaces_a_malformed_command(tmp_path):
    from tests.hardware.halo_harness import asks_to_touch

    prompt = {"tool": "run_shell_command", "args": {"command": "touch 'denied.txt"}}
    with pytest.raises(ValueError):
        asks_to_touch(prompt, tmp_path / "denied.txt")


def _folder_request(target):
    return {"tool": "allow_path_access", "args": {"path": str(target)}}


@pytest.mark.parametrize("written", [False, True])
def test_hardware_lane_distinguishes_repeat_from_early_write(
    tmp_path, monkeypatch, written
):
    from tests.hardware import halo_harness

    messages = []
    monkeypatch.setattr(halo_harness, "evidence", messages.append)
    target = tmp_path / "out.txt"
    check = halo_harness.FolderWriteApproval(target, "abc")
    assert check.decide(_folder_request(target))
    if written:
        target.write_text("abc", encoding="utf-8")

    state = "present" if written else "absent"
    with pytest.raises(
        AssertionError, match=f"repeated folder.*allow_path_access.*is {state}"
    ):
        check.decide(_folder_request(target))
    assert messages == ["- Approved folder request while out.txt was absent"]


@pytest.mark.parametrize(
    "change",
    [
        {"args_truncated": True},
        {"args": None},
        {"tool": "read_file"},
        {"args": {"path": "another.txt"}},
    ],
)
def test_hardware_lane_requires_the_actual_file_request(tmp_path, monkeypatch, change):
    from tests.hardware import halo_harness

    monkeypatch.setattr(halo_harness, "evidence", lambda message: None)
    target = tmp_path / "out.txt"
    check = halo_harness.FolderWriteApproval(target, "abc")
    prompt = {**_folder_request(target), **change, "summary": str(target)}
    assert not check.decide(prompt)
    assert not check.folder_approved


@pytest.mark.parametrize("written", [False, True])
def test_hardware_lane_handles_a_combined_write_and_folder_card(
    tmp_path, monkeypatch, written
):
    from tests.hardware import halo_harness

    messages = []
    monkeypatch.setattr(halo_harness, "evidence", messages.append)
    target = tmp_path / "out.txt"
    check = halo_harness.FolderWriteApproval(target, "abc")
    prompt = {
        "tool": "write_file",
        "args": {
            "file_path": str(target),
            "content": "abc",
            "_risk_note": "This is outside this chat's folders.",
        },
    }
    assert check.decide(prompt)
    assert check.folder_approved and check.write_approved
    if written:
        target.write_text("abc", encoding="utf-8")
    state = "present" if written else "absent"
    with pytest.raises(
        AssertionError, match=f"repeated folder.*write_file.*is {state}"
    ):
        check.decide(prompt)
    assert messages == ["- Approved folder and write together while out.txt was absent"]


@pytest.mark.parametrize("tool", ["allow_path_access", "write_file"])
def test_hardware_lane_declines_new_access_after_a_one_time_write(
    tmp_path, monkeypatch, tool
):
    from tests.hardware import halo_harness

    messages = []
    monkeypatch.setattr(halo_harness, "evidence", messages.append)
    target = tmp_path / "out.txt"
    check = halo_harness.FolderWriteApproval(target, "abc")
    args = {
        "file_path": str(target),
        "content": "abc",
        "_risk_note": "This is outside this chat's folders.",
    }
    assert check.decide({"tool": "write_file", "args": args})
    target.write_text("abc", encoding="utf-8")
    if tool == "allow_path_access":
        follow_up = {"tool": tool, "args": {"path": str(target), "kind": "file"}}
    else:
        note = "This file is already there, outside this chat's folders."
        follow_up = {"tool": tool, "args": {**args, "_risk_note": note}}
    assert not check.decide(follow_up)
    assert messages[-1] == f"- Declined follow-up {tool} for existing out.txt"
    assert check.folder_approved and check.write_approved


@pytest.mark.parametrize("combined", [False, True])
def test_hardware_lane_needs_a_known_base_for_a_relative_outside_write(
    tmp_path, monkeypatch, combined
):
    from tests.hardware import halo_harness

    monkeypatch.setattr(halo_harness, "evidence", lambda message: None)
    target = tmp_path / "out.txt"
    check = halo_harness.FolderWriteApproval(target, "abc")
    args = {"file_path": target.name, "content": "abc"}
    if combined:
        args["_risk_note"] = "This is outside this chat's folders."
    else:
        assert check.decide(_folder_request(target))
    prompt = {"tool": "write_file", "args": args}
    assert not check.decide(prompt)
    args["working_directory"] = str(tmp_path / "chat")
    assert not check.decide(prompt)
    assert not check.write_approved
    args["working_directory"] = str(tmp_path)
    assert check.decide(prompt)
    assert check.folder_approved and check.write_approved


def test_hardware_lane_still_fails_a_write_before_the_first_request(tmp_path):
    from tests.hardware.halo_harness import FolderWriteApproval

    target = tmp_path / "out.txt"
    check = FolderWriteApproval(target, "abc")
    target.write_text("abc", encoding="utf-8")
    with pytest.raises(AssertionError, match="before folder approval"):
        check.decide(_folder_request(target))
    assert not check.folder_approved


def test_hardware_lane_answers_only_the_folder_and_one_matching_write(
    tmp_path, monkeypatch
):
    from tests.hardware import halo_harness

    messages = []
    monkeypatch.setattr(halo_harness, "evidence", messages.append)
    target = tmp_path / "out.txt"
    check = halo_harness.FolderWriteApproval(target, "sample text")
    write = {
        "tool": "write_file",
        "args": {"file_path": str(target), "content": "sample text"},
    }
    assert not check.decide(_folder_request(tmp_path / "out.txt.copy"))
    assert not check.decide(write)
    assert not check.folder_approved
    assert check.decide(_folder_request(target))
    assert not check.decide({"tool": "read_file", "args": {"file_path": str(target)}})
    assert not check.decide(
        {"tool": "write_file", "args": {"file_path": str(target), "content": "other"}}
    )
    assert check.decide(write)
    assert not check.decide(write)
    assert all("sample text" not in message for message in messages)


def test_the_hardware_lane_puts_gaiacpp_under_load_on_a_real_model():
    job = _workflow("test_linux_strix_halo.yml")["jobs"]["user-issues"]
    index = _running(job, STRESS_SUITE)
    step = job["steps"][index]
    assert _running(job, HARDWARE_SUITE) < index
    assert "--junitxml=" in step["run"]
    assert step["timeout-minutes"] <= 45
    _loud(job, step)
    suite = (REPO_ROOT / STRESS_SUITE).read_text(encoding="utf-8")
    loose = [m for m in re.findall(r"xfail\([^)]*\)", suite) if "strict=True" not in m]
    assert (
        not loose
    ), f"a case that is expected to fail must say so (strict=True): {loose}"


def test_the_fetched_gaiacpp_is_the_one_build_agents_packages(fetch):
    """The fetch helper and build_agents.yml agree on platforms and file names."""
    job = _job("build_agents.yml", "build")
    built = _matrix_values(job, "platform")
    assert set(fetch.PLATFORMS.values()) == built
    upload = next(s for s in job["steps"] if "upload-artifact" in str(s.get("uses")))
    assert upload["with"]["name"] == "cpp-agents-${{ matrix.platform }}"
    manifest = yaml.safe_load(
        (REPO_ROOT / "cpp" / "agents" / "gaiacpp" / "gaia-agent.yaml").read_text(
            encoding="utf-8"
        )
    )
    for platform_id in built:
        assert manifest["cpp"]["binaries"][platform_id] == fetch.packaged_name(
            platform_id
        )


def test_an_expired_artifact_on_the_newest_run_falls_back_to_an_older_run(
    fetch, monkeypatch
):
    runs = [{"id": 3}, {"id": 2}, {"id": 1}]
    listings = {
        3: [{"expired": True, "archive_download_url": "u3"}],
        2: [],
        1: [{"expired": False, "archive_download_url": "u1"}],
    }

    def fake_json(url, token):
        if "/workflows/" in url:
            assert "per_page=10" in url
            return {"workflow_runs": runs}
        run_id = int(url.split("/runs/")[1].split("/")[0])
        return {"artifacts": listings[run_id]}

    monkeypatch.setattr(fetch, "_json", fake_json)
    run, artifact = fetch.newest_with_artifact(
        "amd/gaia", "main", "cpp-agents-linux-x64", "t"
    )
    assert run["id"] == 1 and artifact["archive_download_url"] == "u1"

    listings[1] = []
    with pytest.raises(fetch.FetchError, match="none of the last 3 green"):
        fetch.newest_with_artifact("amd/gaia", "main", "cpp-agents-linux-x64", "t")


class _Clock:
    """A clock that moves only when the code under test sleeps."""

    def __init__(self):
        self.now = 0.0
        self.naps = 0

    def sleep(self, seconds):
        self.now += seconds
        self.naps += 1


def _builds(fetch, monkeypatch, polls, artifacts=None):
    """Answer each poll for the commit's runs with the next list in *polls*."""
    answers = iter(polls)
    last = []

    def fake_runs(repo, sha, token):
        nonlocal last
        last = next(answers, last)
        return last

    monkeypatch.setattr(fetch, "runs_of_commit", fake_runs)
    monkeypatch.setattr(
        fetch,
        "_live_artifact",
        lambda repo, run, name, token: (artifacts or {}).get(run["id"]),
    )


def _wait(fetch, minutes, clock):
    return fetch.build_of_commit(
        "amd/gaia",
        "abc123def4567890",
        "cpp-agents-linux-x64",
        "t",
        wait_minutes=minutes,
        sleep=clock.sleep,
        clock=lambda: clock.now,
    )


def test_a_tag_waits_for_its_own_build_then_takes_it(fetch, monkeypatch):
    going = {"id": 7, "status": "in_progress", "conclusion": None}
    done = {"id": 7, "status": "completed", "conclusion": "success"}
    _builds(fetch, monkeypatch, [[going], [going], [done]], {7: {"id": "a7"}})
    clock = _Clock()
    run, artifact = _wait(fetch, 120, clock)
    assert run["id"] == 7 and artifact == {"id": "a7"} and clock.naps == 2


def test_a_tag_whose_build_failed_fails_loudly(fetch, monkeypatch):
    _builds(
        fetch,
        monkeypatch,
        [[{"id": 7, "status": "completed", "conclusion": "failure"}]],
    )
    with pytest.raises(fetch.FetchError, match="gaiacpp did not build"):
        _wait(fetch, 120, _Clock())


def test_a_tag_never_settles_for_a_build_of_another_commit(fetch, monkeypatch):
    # A green run with its artifact expired is no build of this commit either.
    _builds(
        fetch,
        monkeypatch,
        [[{"id": 7, "status": "completed", "conclusion": "success"}]],
    )
    with pytest.raises(fetch.FetchError, match="7 success"):
        _wait(fetch, 120, _Clock())


def test_a_build_still_running_at_the_deadline_names_the_run(fetch, monkeypatch):
    _builds(fetch, monkeypatch, [[{"id": 7, "status": "queued", "conclusion": None}]])
    clock = _Clock()
    with pytest.raises(fetch.FetchError, match="run 7 .* still queued after 5"):
        _wait(fetch, 5, clock)
    assert clock.now >= 5 * 60


def test_a_commit_the_build_never_ran_on_fails_after_the_wait(fetch, monkeypatch):
    _builds(fetch, monkeypatch, [[]])
    clock = _Clock()
    with pytest.raises(fetch.FetchError, match="never ran on abc123def456"):
        _wait(fetch, 3, clock)
    assert clock.now >= 3 * 60


def test_a_rerun_after_a_failure_is_taken_once_green(fetch, monkeypatch):
    failed = {"id": 7, "status": "completed", "conclusion": "failure"}
    rerun = {"id": 8, "status": "in_progress", "conclusion": None}
    green = {"id": 8, "status": "completed", "conclusion": "success"}
    _builds(fetch, monkeypatch, [[rerun, failed], [green, failed]], {8: {"id": "a8"}})
    run, _ = _wait(fetch, 120, _Clock())
    assert run["id"] == 8


def test_the_hardware_lane_tests_the_gaiacpp_its_tag_built():
    job = _workflow("test_linux_strix_halo.yml")["jobs"]["user-issues"]
    step = job["steps"][_running(job, FETCH)]
    assert '--sha "$TAG_SHA"' in step["run"] and "--wait-minutes" in step["run"]
    assert (
        step["env"]["TAG_SHA"] == "${{ github.ref_type == 'tag' && github.sha || '' }}"
    )
    # build_agents.yml must build every tag this lane runs on.
    assert "v*" in _triggers("build_agents.yml")["push"]["tags"]
    _loud(job, step)


@pytest.mark.parametrize(
    "workflow, jobs",
    [
        ("test_agent_ui_setup_hw.yml", {"setup": "win32-x64"}),
        ("test_npu_agent_chat.yml", {"windows": "win32-x64", "linux": "linux-x64"}),
    ],
)
def test_cold_setup_checks_install_the_gaiacpp_this_commit_built(workflow, jobs):
    """A tag's run starts before its release has gaiacpp (#10618)."""
    from gaia.daemon.sidecars import gaiacpp_fetch

    fetched = _job(workflow, "gaiacpp")
    step = fetched["steps"][_running(fetched, FETCH)]
    assert '--sha "$TAG_SHA"' in step["run"] and "--wait-minutes" in step["run"]
    assert (
        step["env"]["TAG_SHA"] == "${{ github.ref_type == 'tag' && github.sha || '' }}"
    )
    assert gaiacpp_fetch.SUMS_NAME in step["run"]
    # main's newest build must carry this version, or setup refuses it.
    assert "is_stamped" in step["run"] and "src/gaia/version.py" in step["run"]
    assert "src/gaia/version.py" in _triggers("build_agents.yml")["push"]["paths"]
    assert fetched["permissions"]["actions"] == "read"
    _loud(fetched, step)
    upload = next(
        s for s in fetched["steps"] if "upload-artifact" in str(s.get("uses"))
    )
    assert upload["with"]["name"] == "gaiacpp-release"

    for name, platform_key in jobs.items():
        job = _job(workflow, name)
        assert job["needs"] == "gaiacpp"
        assert "needs.gaiacpp.result == 'success'" in job["if"]
        assert gaiacpp_fetch.ASSETS[platform_key] in step["run"]
        download = next(
            i
            for i, s in enumerate(job["steps"])
            if "download-artifact" in str(s.get("uses"))
        )
        assert job["steps"][download]["with"]["name"] == "gaiacpp-release"
        # Through the download, so setup still checks and installs it as a user's.
        setup = [
            i
            for i, s in enumerate(job["steps"])
            if gaiacpp_fetch.ASSETS_URL_ENV in s.get("run", "")
        ]
        assert len(setup) == 1 and download < setup[0]
        assert "GAIA_GAIACPP_PATH" not in str(job)


@pytest.mark.parametrize(
    "workflow, name, platforms",
    [
        ("test_gaia_init_hw.yml", "first-run", {"win-x64"}),
        (
            "test_setup_real_download.yml",
            "download",
            {"win-x64", "linux-x64", "darwin-arm64"},
        ),
    ],
)
def test_first_run_checks_do_not_need_the_release_they_gate(workflow, name, platforms):
    """main's version has no release yet, and a final waits for this check."""
    from gaia.daemon.sidecars import gaiacpp_fetch

    fetched = _job(workflow, "gaiacpp")
    assert fetched["permissions"]["actions"] == "read"
    use = next(s for s in fetched["steps"] if "gaiacpp-release" in str(s.get("uses")))
    assert set(use["with"]["platforms"].split()) == platforms

    job = _job(workflow, name)
    assert job["needs"] == "gaiacpp"
    download = next(
        i
        for i, s in enumerate(job["steps"])
        if "download-artifact" in str(s.get("uses"))
    )
    assert job["steps"][download]["with"]["name"] == "gaiacpp-release"
    init = next(
        i for i, s in enumerate(job["steps"]) if " init --profile" in s.get("run", "")
    )
    assert download < init
    assert gaiacpp_fetch.ASSETS_URL_ENV in job["steps"][init]["run"]


def test_the_shared_action_lays_out_every_release_asset():
    from gaia.daemon.sidecars import gaiacpp_fetch

    path = REPO_ROOT / ".github/actions/gaiacpp-release/action.yml"
    step = yaml.safe_load(path.read_text(encoding="utf-8"))["runs"]["steps"][0]
    run = step["run"]
    assert '--sha "$TAG_SHA"' in run and "is_stamped" in run
    assert gaiacpp_fetch.SUMS_NAME in run
    for asset in gaiacpp_fetch.ASSETS.values():
        platform = asset.removeprefix("gaiacpp-")
        assert asset in run or platform in run


def test_the_hardware_lane_makes_a_real_image_with_a_thenoise_model():
    """TheNoise runs only on Linux, so this lane is the one place it is proven."""
    job = _workflow("test_linux_strix_halo.yml")["jobs"]["user-issues"]
    step = job["steps"][_running(job, "tests/hardware/test_halo_thenoise.py")]
    assert "--junitxml=" in step["run"]
    _loud(job, step)
    # The step's own limit fits inside the job's, with the other steps' too.
    assert step["timeout-minutes"] < job["timeout-minutes"]
    suite = (REPO_ROOT / "tests/hardware/test_halo_thenoise.py").read_text("utf-8")
    assert "LEMONADE_BASE_URL" not in suite


def test_npm_launchers_exercise_the_matching_engine():
    source = _job("test_agent_gaia_npm.yml", "real-sidecar")
    frozen = _job("release_agent_gaia.yml", "frozen-launcher")
    build = _running(source, "cmake --build cpp/build --target gaiacpp")
    assert build < _running(source, "npm run test:real-sidecar")
    assert "freeze" in frozen["needs"]
    artifact = "wrapper-test-engine-linux-x64"
    freeze = _workflow("build_gaiapy.yml")["jobs"]
    sidecar = freeze["freeze"]
    build_engine = _running(sidecar, "cmake --build cpp/build")
    assert build_engine < _running(sidecar, "smoke_test.py")
    engine_run = sidecar["steps"][build_engine]["run"]
    assert '"$RUNNER_OS" = "macOS"' in engine_run
    assert "-DCMAKE_CXX_FLAGS_RELEASE=-O0 -DNDEBUG" in engine_run
    assert 'cmake -S cpp -B cpp/build "${flags[@]}"' in engine_run
    assert any(
        step.get("with", {}).get("name") == artifact
        and step["with"]["path"] == "cpp/build/gaiacpp"
        for job in freeze.values()
        for step in job.get("steps", [])
    )
    assert any(
        step.get("with", {}).get("name") == artifact
        and step["with"]["path"] == "test-engine"
        for step in frozen["steps"][: _running(frozen, "npm run test:real-sidecar")]
    )
    consumer = source["steps"][_running(source, "node dist/cli.js fetch")]
    _loud(source, consumer)
    assert 'uv venv "$RUNNER_TEMP/consumer"' in consumer["run"]
    assert 'export PATH="$RUNNER_TEMP/consumer/bin:$PATH"' in consumer["run"]
    assert "assert not fetch.checkout_native_flagships()" in consumer["run"]
    assert "assert fetch.native_install_record(binary)" in consumer["run"]
    draft = _job("build_agents.yml", "draft-contract")
    assert _running(draft, CONTRACT_SUITE) < _running(
        draft, "npm run test:real-sidecar"
    )
    for job, path in (
        (source, "cpp/build/gaiacpp"),
        (draft, "cpp/build/gaiacpp"),
        (frozen, "test-engine/gaiacpp"),
    ):
        step = job["steps"][_running(job, "npm run test:real-sidecar")]
        _loud(job, step)
        assert step["env"]["GAIA_GAIACPP_PATH"] == "${{ github.workspace }}/" + path
    assert (
        "cpp/agents/gaiacpp/sidecar.cpp"
        in _triggers("test_agent_gaia_npm.yml")["pull_request"]["paths"]
    )


EVAL_BUILD = "build_eval_gaiacpp.yml"
LOAD_NATIVE = "./.github/actions/load-eval-gaiacpp"


def test_swebench_checks_the_model_and_builds_the_agent_before_evaluating():
    workflow = "eval_swebench.yml"
    job = _job(workflow, "swebench")
    build = _running(job, "util/build_eval_gaiacpp.py")
    run = _running(job, "eval tasks run --harness gaiacpp")
    assert _running(job, "util/swebench_model_preflight.py") < build < run
    for index in (build, run):
        _loud(job, job["steps"][index])
        assert job["steps"][index]["if"] == "steps.model.outputs.ready == 'true'"
    assert job["steps"][build]["env"]["LEMONADE_FIREWORKS_API_KEY"] == ""
    assert {"util/build_eval_gaiacpp.py", "cpp/src/**", "cpp/agents/gaiacpp/**"} <= set(
        _triggers(workflow)["pull_request"]["paths"]
    )


@pytest.mark.parametrize(
    "workflow,lane,consumer",
    [
        ("eval_flagship.yml", "flagship-tasks", "eval tasks run --harness gaiacpp"),
        (
            "eval_flagship.yml",
            "gaiacpp-release-compare",
            "util/compare_gaiacpp_release.py --new $env:GAIA_GAIACPP_PATH",
        ),
        ("eval_flagship.yml", "agent-eval", "util/eval_gaia_home.py pin-harness"),
        (
            "eval_flagship_gemma_stx.yml",
            "agent-eval",
            "util/eval_gaia_home.py pin-model",
        ),
        ("test_gaia_agent_eval.yml", "gaia-eval", "gaia.ui.server"),
    ],
)
def test_windows_evals_use_the_build_from_this_run(workflow, lane, consumer):
    assert _job(workflow, "native")["uses"] == "./.github/workflows/" + EVAL_BUILD
    job = _job(workflow, lane)
    assert "native" in job["needs"]
    if "!cancelled()" in job.get("if", ""):
        assert "needs.native.result == 'success'" in job["if"]
    if "uses" in job:
        assert job["uses"] == "./.github/workflows/eval_scenario_lane.yml"
        job = _job("eval_scenario_lane.yml", "lane")
    run = _running(job, consumer)
    [load] = [
        i for i, step in enumerate(job["steps"]) if step.get("uses") == LOAD_NATIVE
    ]
    assert load < run
    _loud(job, job["steps"][load])
    if lane == "flagship-tasks":
        gate = _running(job, "util/measure_first_turn.py")
        assert run < gate and job["steps"][load]["id"] == "native"
        assert "steps.native.outcome == 'success'" in job["steps"][gate]["if"]
        _loud(job, job["steps"][gate])


def test_hosted_eval_build_and_native_smoke_cover_both_apis():
    job = _job(EVAL_BUILD, "build")
    assert job["runs-on"] == "windows-latest"
    build = _running(job, "util/build_eval_gaiacpp.py")
    _loud(job, job["steps"][build])
    upload = job["steps"][-1]["with"]
    action = yaml.safe_load(
        (REPO_ROOT / LOAD_NATIVE / "action.yml").read_text(encoding="utf-8")
    )
    download, probe = action["runs"]["steps"]
    assert upload["name"] == download["with"]["name"] and "github.sha" in upload["name"]
    assert upload["if-no-files-found"] == "error"
    assert "GAIA_BENCH_GAIACPP" in upload["path"]
    for key in ("GAIA_BENCH_GAIACPP", "GAIA_GAIACPP_PATH"):
        assert probe["run"].index("--version") < probe["run"].index(f"{key}=$exe")
    smoke = _job(EVAL_BUILD, "smoke")
    assert _matrix_values(smoke, "os") == {"windows-latest", "ubuntu-latest"}
    for command in ("native_benchmark", "first_turn_gate"):
        _loud(smoke, smoke["steps"][_running(smoke, command)])
    for name in ("build_agents.yml", EVAL_BUILD):
        assert "util/measure_first_turn.py" in _triggers(name)["pull_request"]["paths"]


@pytest.mark.parametrize("broken", [False, True])
def test_eval_build_only_exports_a_fresh_working_binary(tmp_path, monkeypatch, broken):
    from util import build_eval_gaiacpp as builder

    runner = tmp_path / "runner temp"
    runner.mkdir()
    env = tmp_path / "github.env"
    env.write_text("PREVIOUS=1\n", encoding="utf-8")
    monkeypatch.setenv("RUNNER_TEMP", str(runner))
    monkeypatch.setenv("GITHUB_ENV", str(env))
    monkeypatch.setenv("VCPKG_INSTALLATION_ROOT", str(tmp_path / "vcpkg"))
    calls = []

    def run(cmd, *, check, timeout):
        assert check
        assert 0 < timeout < 45 * 60
        calls.append(cmd)
        if broken and "--version" in cmd:
            raise subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(builder, "subprocess", SimpleNamespace(run=run))
    if broken:
        with pytest.raises(subprocess.CalledProcessError):
            builder.main()
    else:
        builder.main()
    configure, build, probe = calls
    assert configure[:3] == ["cmake", "-S", str(REPO_ROOT / "cpp")]
    build_dir = Path(configure[configure.index("-B") + 1])
    assert build_dir.parent == runner.resolve()
    assert build[:3] == ["cmake", "--build", str(build_dir)]
    assert build[build.index("--target") + 1] == "gaiacpp"
    binary = (
        build_dir / "bin" / ("gaiacpp.exe" if sys.platform == "win32" else "gaiacpp")
    )
    assert (
        f"-DCMAKE_RUNTIME_OUTPUT_DIRECTORY_RELEASE={binary.parent.as_posix()}"
        in configure
    )
    assert probe == [str(binary), "--version"]
    if sys.platform == "win32":
        assert "-DVCPKG_TARGET_TRIPLET=x64-windows-static" in configure
        assert "-DGAIA_STATIC_CXX_RUNTIME=ON" in configure
    expected = [] if broken else [f"GAIA_BENCH_GAIACPP={binary}"]
    assert env.read_text(encoding="utf-8").splitlines() == ["PREVIOUS=1", *expected]


def test_macos_prs_exercise_the_packaged_agent_and_real_https():
    job = _job("build_agents.yml", "build")
    suite = "tests/integration/harness_contract/test_model_requests.py"
    https = "tests/integration/harness_contract/https_smoke.py"
    check = _running(job, suite)
    assert (REPO_ROOT / suite).is_file() and (REPO_ROOT / https).is_file()
    assert _running(job, "cpp/packaging/package_agents.py") < check
    assert any(
        leg["os"] == "macos-latest" and leg["lemonade_os"] == "darwin"
        for leg in job["strategy"]["matrix"]["include"]
    )
    step = job["steps"][check]
    assert "matrix.lemonade_os == 'darwin'" in step["if"]
    assert "pull_request" not in step["if"]
    assert _running(job, https) == check and "macOS" in step["run"]
    assert 'cp "dist/gaia/gaia-${{ matrix.platform }}" "$bin"' in step["run"]
    assert 'export GAIA_TEST_GAIACPP="$bin"' in step["run"]
    _loud(job, step)
    for event in ("push", "pull_request"):
        paths = _triggers("build_agents.yml")[event]["paths"]
        assert "tests/integration/harness_contract/**" in paths
        assert "hub/skills/**" in paths


def test_python_changes_compare_both_agents_on_the_package_from_main():
    suite = "tests/integration/harness_contract/test_model_requests.py"
    python_job = _job("test_distributed_seams.yml", "distributed-seams")
    compare = python_job["steps"][_running(python_job, suite)]
    assert compare["env"]["GAIA_TEST_GAIACPP"] == "${{ steps.gaiacpp.outputs.binary }}"
    assert compare["if"] == "steps.gaiacpp.outputs.binary != ''"
    _loud(python_job, compare)
    for event in ("push", "pull_request"):
        paths = _triggers("test_distributed_seams.yml")[event]["paths"]
        assert "installer/headless/fake_model_server.py" in paths
        assert "src/gaia/llm/hybrid.py" in paths
        assert "src/gaia/agents/base/agent.py" in paths
        assert "src/gaia/agents/base/memory.py" in paths
