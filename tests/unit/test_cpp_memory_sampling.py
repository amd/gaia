# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The Linux benchmark keeps each observation and gates on mean memory growth."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from cpp.benchmarks import sample_memory

GROWTH = "memory_per_step_growth_kb"


def test_fresh_processes_only_average_growth(tmp_path):
    # One process per sample, with two clusters like the retained Ubuntu runs.
    fixture = tmp_path / "benchmark.py"
    fixture.write_text(
        """import json, sys
from pathlib import Path
assert sys.argv[1:4] == ["--exe-size", "45", "--output"]
path = Path(sys.argv[4])
sample = int(path.stem.split("-")[-1])
path.write_text(json.dumps({"platform": "linux", "results": [
    {"name": "binary_size_example_exe_bytes", "value": 45, "unit": "bytes"},
    {"name": "memory_peak_kb", "value": 12000 + sample, "unit": "KB"},
    {"name": "memory_per_step_growth_kb", "value": 10 if sample < 4 else 26, "unit": "KB"},
]}))
""",
        encoding="utf-8",
    )
    output = tmp_path / "out.json"
    sample_memory.measure([sys.executable, str(fixture), "--exe-size", "45"], output)
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["platform"] == "linux"
    assert result["memory_per_step_samples_kb"] == [10] * 4 + [26] * 5
    size, peak, growth = result["results"]
    assert size["value"] == 45
    assert peak["value"] == 12000
    assert growth["name"] == GROWTH
    assert growth["value"] == pytest.approx(170 / 9)


@pytest.mark.parametrize("value", [True, "11.2", None, float("nan"), float("inf")])
def test_invalid_sample_does_not_count(value):
    with pytest.raises(ValueError, match="finite"):
        sample_memory.growth(
            {"results": [{"name": GROWTH, "value": value, "unit": "KB"}]}
        )


def test_requires_one_measurement_in_kb():
    metric = {"name": GROWTH, "value": 10, "unit": "KB"}
    for entries in ([], [metric, metric], [dict(metric, unit="MB")]):
        with pytest.raises(ValueError, match=GROWTH):
            sample_memory.growth({"results": entries})


def test_missing_sample_stops_the_batch_at_once(tmp_path, monkeypatch):
    commands = []

    def missing(command, *, check, timeout):
        assert check and timeout == 60
        commands.append(command)
        Path(command[-1]).write_text('{"results": []}', encoding="utf-8")

    monkeypatch.setattr(sample_memory.subprocess, "run", missing)
    output = tmp_path / "out.json"
    with pytest.raises(ValueError, match="Invalid memory sample 1"):
        sample_memory.measure(["benchmark"], output)
    assert len(commands) == 1
    assert not output.exists()


def test_timeout_stops_sampling_without_publishing(tmp_path, monkeypatch):
    calls = []

    def stalled(command, *, check, timeout):
        calls.append(timeout)
        raise subprocess.TimeoutExpired(command, timeout)

    monkeypatch.setattr(sample_memory.subprocess, "run", stalled)
    output = tmp_path / "out.json"
    with pytest.raises(subprocess.TimeoutExpired):
        sample_memory.measure(["benchmark"], output)
    assert calls == [60]
    assert not output.exists()


def test_failed_process_does_not_publish_a_partial_result(tmp_path):
    output = tmp_path / "out.json"
    with pytest.raises(subprocess.CalledProcessError):
        sample_memory.measure([sys.executable, "-c", "raise SystemExit(2)"], output)
    assert not output.exists()


def test_sampling_is_limited_to_linux_and_skips_unrelated_size_only_prs():
    path = Path(__file__).parents[2] / ".github/workflows/benchmark_cpp.yml"
    steps = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]["benchmark"][
        "steps"
    ]
    (step,) = [s for s in steps if "sample_memory.py" in s.get("run", "")]
    assert step["if"] == "runner.os == 'Linux'"
    assert "inputs.sizes_only" in step["env"]["SIZES_ONLY"]
    assert (
        "HEAD^1 HEAD -- cpp/benchmarks/ .github/workflows/benchmark_cpp.yml"
        in step["run"]
    )
    assert 'if [ "$SIZES_ONLY" != "true" ] || [ -n "$changes" ]; then' in step["run"]
