# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""CI keeps building, testing and starting the real gaiacode on every desktop OS.

gaiacode's tests are linked into the C++ test program, and ctest is green when
a test file is left out of the build or every test in it skips itself. These
checks read the workflows as data and fail when a lane stops:

- reading what ctest ran and failing on a test file that did not run
  (cpp/tests/check_tests_ran.py);
- starting the built gaiacode in every mode it has
  (cpp/tests/smoke/smoke_gaiacode.py), in the test build and in the static
  build a release would ship;
- running the C++ tests under the address and undefined-behaviour sanitizers.

They also test the two scripts' own rules, so a script that stops failing is
caught here and not by a green lane.
"""

import importlib.util
import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
SMOKE = "cpp/tests/smoke/smoke_gaiacode.py"
RAN = "cpp/tests/check_tests_ran.py"
DESKTOP = {"ubuntu-latest", "windows-latest", "macos-latest"}


def _load(path: str):
    spec = importlib.util.spec_from_file_location(Path(path).stem, REPO_ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def smoke():
    return _load(SMOKE)


@pytest.fixture(scope="module")
def ran():
    return _load(RAN)


def _job(workflow: str, job: str) -> dict:
    data = yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))
    return data["jobs"][job]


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


def _hosted(job: dict) -> bool:
    runs_on = job["runs-on"]
    return isinstance(runs_on, str) and "self-hosted" not in runs_on


def _modes(step: dict) -> list:
    match = re.search(r"--modes (\S+)", step["run"])
    assert match, f"{step.get('name')} does not pass --modes"
    return sorted(match.group(1).split(","))


# ── which tests ran ──


def _report(tmp_path: Path, cases: dict) -> Path:
    rows = []
    for name, outcome in cases.items():
        if outcome == "skipped":
            rows.append(
                f'<testcase name="{name}" status="notrun"><skipped/></testcase>'
            )
        else:
            rows.append(f'<testcase name="{name}" status="{outcome}"/>')
    report = tmp_path / "junit.xml"
    report.write_text("<testsuite>" + "".join(rows) + "</testsuite>", encoding="utf-8")
    return report


def _tests_dir(tmp_path: Path, files: dict) -> Path:
    folder = tmp_path / "tests"
    folder.mkdir()
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8")
    return folder


def test_a_test_file_left_out_of_the_build_fails(ran, tmp_path):
    folder = _tests_dir(
        tmp_path,
        {
            "test_a.cpp": "TEST(A, One) {}\n",
            "test_new.cpp": "TEST_F(New, One) {}\n",
        },
    )
    outcomes = ran.read_report(_report(tmp_path, {"A.One": "run"}))
    problems = ran.check(folder, outcomes)
    assert len(problems) == 1
    assert "test_new.cpp" in problems[0] and "tests_mock" in problems[0]


def test_a_test_file_whose_tests_all_skipped_fails(ran, tmp_path):
    folder = _tests_dir(tmp_path, {"test_a.cpp": "TEST(A, One) {}\nTEST(A, Two) {}\n"})
    outcomes = ran.read_report(
        _report(tmp_path, {"A.One": "skipped", "A.Two": "skipped"})
    )
    assert "every one of its tests was skipped" in ran.check(folder, outcomes)[0]
    # One test that ran is enough for a file outside the strict set.
    outcomes = ran.read_report(_report(tmp_path, {"A.One": "run", "A.Two": "skipped"}))
    assert ran.check(folder, outcomes) == []


def test_a_failed_test_counts_as_run_because_ctest_reports_the_failure(ran, tmp_path):
    folder = _tests_dir(tmp_path, {"test_a.cpp": "TEST(A, One) {}\n"})
    assert (
        ran.check(folder, ran.read_report(_report(tmp_path, {"A.One": "fail"}))) == []
    )


def test_every_gaiacode_test_must_run_with_no_skips(ran, tmp_path):
    source = (
        "TEST(GaiacodeX, One) {}\nTEST(GaiacodeX, Two) {}\nTEST(GaiacodeX, Three) {}\n"
    )
    folder = _tests_dir(tmp_path, {"test_gaiacode_new_area.cpp": source})
    outcomes = ran.read_report(
        _report(tmp_path, {"GaiacodeX.One": "run", "GaiacodeX.Two": "skipped"})
    )
    problems = ran.check(folder, outcomes)
    assert any("GaiacodeX.Two was skipped" in p for p in problems)
    assert any("GaiacodeX.Three is not in the report" in p for p in problems)
    assert len(problems) == 2


def test_the_strict_set_is_a_name_pattern_that_holds_todays_files(ran):
    assert "test_gaiacode*.cpp" in ran.STRICT
    strict = [
        p.name
        for p in (REPO_ROOT / "cpp" / "tests").glob("test_*.cpp")
        if ran.is_strict(p.name)
    ]
    assert {
        "test_gaiacode.cpp",
        "test_gaiacode_cli.cpp",
        "test_file_snapshots.cpp",
    } <= set(strict)
    for name in strict:
        declared = ran.declared_tests(REPO_ROOT / "cpp" / "tests" / name)
        assert declared, f"{name} declares no test this script can see"


def test_a_test_another_platform_compiles_is_not_expected_here(
    ran, tmp_path, monkeypatch
):
    source = (
        "#ifndef _WIN32\nTEST(Posix, Only) {}\n#else\nTEST(Windows, Only) {}\n#endif\n"
        "#if GAIA_HAS_TUI\nTEST(Tui, Maybe) {}\n#endif\n"
        "TEST(Any, Where) {}\n"
    )
    path = tmp_path / "test_guarded.cpp"
    path.write_text(source, encoding="utf-8")
    monkeypatch.setitem(ran.PLATFORM_MACROS, "_WIN32", True)
    assert ran.declared_tests(path) == ["Windows.Only", "Any.Where"]
    monkeypatch.setitem(ran.PLATFORM_MACROS, "_WIN32", False)
    assert ran.declared_tests(path) == ["Posix.Only", "Any.Where"]


def test_a_parameterised_test_is_matched_by_its_suite_and_name(ran, tmp_path):
    folder = _tests_dir(tmp_path, {"test_p.cpp": "TEST_P(Shapes, Draws) {}\n"})
    outcomes = ran.read_report(_report(tmp_path, {"All/Shapes.Draws/0": "run"}))
    assert ran.check(folder, outcomes) == []


def test_a_missing_or_empty_report_is_an_error_not_a_pass(ran, tmp_path, capsys):
    assert ran.main(["--junit", str(tmp_path / "none.xml")]) == 2
    assert "--output-junit" in capsys.readouterr().err
    assert ran.main(["--junit", str(_report(tmp_path, {}))]) == 2


def test_the_cpp_lane_checks_what_ran_on_every_desktop_os():
    job = _job("build_cpp.yml", "build-and-test")
    assert DESKTOP <= set(job["strategy"]["matrix"]["os"])
    assert _hosted(job)
    tests = _running(job, "ctest --test-dir cpp/build")
    assert "--output-junit ctest-junit.xml" in job["steps"][tests]["run"]
    index = _running(job, RAN)
    step = job["steps"][index]
    assert tests < index, "it reads the report of the run before it"
    assert "--junit cpp/build/ctest-junit.xml" in step["run"]
    assert "if" not in step
    _loud(job, step)
    _loud(job, job["steps"][tests])


# ── the smoke test ──


def test_a_missing_binary_is_an_error_not_a_pass(smoke, tmp_path, capsys):
    code = smoke.main(
        ["--binary", str(tmp_path / "no-gaiacode"), "--modes", "headless"]
    )
    assert code == 2
    assert "no gaiacode binary" in capsys.readouterr().err


def test_the_smoke_test_always_runs_a_headless_turn(smoke, tmp_path, capsys):
    binary = tmp_path / "gaiacode"
    binary.write_text("", encoding="utf-8")
    assert smoke.main(["--binary", str(binary), "--modes", "stdio"]) == 2
    assert smoke.main(["--binary", str(binary), "--modes", "headless,gui"]) == 2
    assert "must include headless" in capsys.readouterr().err


def test_both_lanes_smoke_the_same_modes(smoke):
    """The script fails a binary that offers a mode --modes leaves out, so the
    two lanes can only pass by naming every mode gaiacode has."""
    assert smoke.advertised_modes("-p, --print [TASK] | gaiacode --stdio") == [
        "headless",
        "stdio",
    ]
    assert smoke.advertised_modes("gaiacode --host H --port P") == ["sidecar"]
    lanes = (("build_cpp.yml", "build-and-test"), ("build_agents.yml", "build"))
    modes = []
    for workflow, job_name in lanes:
        job = _job(workflow, job_name)
        modes.append(_modes(job["steps"][_running(job, SMOKE)]))
    assert modes[0] == modes[1], f"the lanes smoke different modes: {modes}"
    assert "headless" in modes[0] and set(modes[0]) <= set(smoke.MODE_FLAGS)


@pytest.mark.parametrize(
    "workflow, job_name",
    [("build_cpp.yml", "build-and-test"), ("build_agents.yml", "build")],
)
def test_the_smoke_test_runs_on_the_gaiacode_each_lane_built(workflow, job_name):
    job = _job(workflow, job_name)
    assert _hosted(job)
    index = _running(job, SMOKE)
    step = job["steps"][index]
    assert _running(job, "cmake --build cpp/build") < index
    assert (
        "find cpp/build -type f" in step["run"]
    ), "it must run the binary this job built"
    assert "-name gaiacode -o -name gaiacode.exe" in step["run"]
    assert "the build produced no gaiacode binary" in step["run"]
    _loud(job, step)


def test_the_test_build_smokes_gaiacode_on_every_run():
    job = _job("build_cpp.yml", "build-and-test")
    assert "if" not in job["steps"][_running(job, SMOKE)]


def test_the_static_build_smokes_gaiacode_on_every_platform_before_packaging():
    job = _job("build_agents.yml", "build")
    platforms = {leg["platform"] for leg in job["strategy"]["matrix"]["include"]}
    assert platforms == {"win-x64", "linux-x64", "darwin-arm64"}
    index = _running(job, SMOKE)
    assert index < _running(job, "cpp/packaging/package_agents.py")
    # Skipped only for a release build, which does not ship gaiacode.
    assert job["steps"][index]["if"] == (
        "${{ !inputs.version && !startsWith(github.ref, 'refs/tags/v') }}"
    )


# ── the sanitizers ──


def test_the_cpp_tests_run_under_the_sanitizers_on_a_hosted_runner():
    job = _job("build_cpp.yml", "sanitize")
    assert job["runs-on"] == "ubuntu-latest"
    configure = job["steps"][_running(job, "cmake -B cpp/build-sanitize")]
    assert "-fsanitize=address,undefined" in configure["run"]
    assert (
        "-fno-sanitize-recover=undefined" in configure["run"]
    ), "a finding must fail the test"
    tests = job["steps"][_running(job, "ctest --test-dir cpp/build-sanitize")]
    assert "--no-tests=error" in tests["run"]
    _loud(job, configure)
    _loud(job, tests)


def test_a_sanitizer_finding_fails_the_cpp_summary():
    summary = _job("build_cpp.yml", "cpp-build-summary")
    assert "sanitize" in summary["needs"]
    script = summary["steps"][0]["run"]
    assert re.search(
        r'needs\.sanitize\.result }}"\s+!= "success" \]\] && FAILED=1', script
    )


def test_a_skip_is_read_as_ctest_really_writes_it(ran, tmp_path):
    """Copied from a real report: ctest marks a GTEST_SKIP with status alone."""
    report = tmp_path / "junit.xml"
    report.write_text(
        '<testsuite><testcase name="GaiacodeX.One" classname="GaiacodeX.One" '
        'time="0.04" status="notrun"><system-out>[  SKIPPED ]</system-out></testcase>'
        '<testcase name="GaiacodeX.Two" classname="GaiacodeX.Two" time="0.01" '
        'status="run"/></testsuite>',
        encoding="utf-8",
    )
    assert ran.read_report(report) == {
        "GaiacodeX.One": {"skipped"},
        "GaiacodeX.Two": {"ran"},
    }


def test_a_declaration_split_over_two_lines_is_still_required(ran, tmp_path):
    path = tmp_path / "test_split.cpp"
    path.write_text("TEST(Split,\n     OverTwoLines) {}\n", encoding="utf-8")
    assert ran.declared_tests(path) == ["Split.OverTwoLines"]
