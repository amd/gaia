# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The Agent UI Setup (Hardware) summary names the configuration a run used."""

import json
import sys
from pathlib import Path

import pytest
import requests
import responses
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "util"))

import agent_ui_setup_hw_summary as summary  # noqa: E402

# Trimmed from the rc10 run's lemond.log (run 50204640194).
_LOOM_FAULT_LOG = """\
2026-12-17 17:53:30.435 [Info] (main)   Version: 2026.51.5
2026-12-17 17:53:30.725 [Info] (ModelManager)   - System RAM: 128.0 GB (max model size: 102.4 GB)
2026-12-17 17:53:30.725 [Info] (ModelManager)   - Largest memory pool: 101.7
2026-12-17 17:53:40.911 [Info] (Server) Installing backend: loom:hrx
2026-12-17 17:53:41.349 [Info] (loom Server) Installing loom-serve (version: v0.3.0)
2026-12-17 18:00:50.925 [Info] (Server) Ensuring model loaded: Qwen4-35B-A3B-Loom
2026-12-17 18:01:05.153 [Info] (Server) Ensuring model loaded: user.embeddinggemma-300m-GGUF llamacpp_backend=vulkan
2026-12-17 18:01:07.072 [Info] (Server) Ensuring model loaded: Qwen4-35B-A3B-Loom
IREE HAL device event: type=driver_failure severity=error sequence=0
  driver_failure: status=DATA_LOSS(15) backend_result=0x0 message="runtime/src/iree/hal/driver/amd/fabric/memory.c:538: DATA_LOSS; [memory_create] libamdf API status 0x00000009"
  device: driver=amd device=n/a
IREE HAL device event: type=driver_failure severity=error sequence=0
  driver_failure: status=DATA_LOSS(15) backend_result=0x0 message="DATA_LOSS"
2026-12-18 05:19:51.726 [Warn] (Router) Pruning unavailable backend for model: Qwen4-35B-A3B-Loom (state=watchdog_reset)
"""

# Trimmed from the one passing main run (50160395936): Loom never installed.
_NO_LOOM_LOG = """\
2026-12-17 13:22:09.754 [Info] (main)   Version: 2026.51.5
2026-12-17 13:22:20.245 [Info] (Server) Installing backend: loom:hrx
2026-12-17 13:29:21.081 [Info] (Server) Ensuring model loaded: Qwen4-35B-A3B-GGUF ctx_size=1048576, llamacpp_backend=vulkan
"""


def test_a_loom_fault_is_counted_and_its_first_message_kept():
    run = summary.parse_lemond_log(_LOOM_FAULT_LOG)
    assert run.version == "2026.51.5"
    assert run.system_ram == "128.0 GB (max model size: 102.4 GB)"
    assert run.largest_pool == "101.7"
    assert run.loom_serve == "v0.3.0"
    assert run.chat_models == ["Qwen4-35B-A3B-Loom"]
    assert run.driver_failures == 2
    assert run.first_driver_failure.startswith("DATA_LOSS(15): runtime/src/iree")
    assert run.watchdog_resets == ["Qwen4-35B-A3B-Loom (watchdog_reset)"]

    text = summary.render(
        run, ["AMD Radeon 8060S, driver 1.2, 96.0 GB dedicated"], None
    )
    assert "| Loom/IREE driver failures | 2 |" in text
    assert "96.0 GB dedicated" in text
    assert "libamdf API status 0x00000009" in text
    assert "| Saved default_model | not saved |" in text
    assert "did not test Loom" not in text


def test_a_run_whose_loom_never_installed_says_it_did_not_test_loom():
    run = summary.parse_lemond_log(_NO_LOOM_LOG)
    assert run.loom_install_started and run.loom_serve is None
    text = summary.render(run, [], "Qwen4-35B-A3B-GGUF")
    assert "install started but loom-serve never installed" in text
    assert "**This run did not test Loom.**" in text
    assert "| GPU (Windows) | not reported |" in text


def test_main_writes_the_job_summary_and_warns_on_driver_failures(
    tmp_path, monkeypatch, capsys
):
    home = tmp_path / "gaia_home"
    (home / "lemonade").mkdir(parents=True)
    (home / "lemonade" / "lemond.log").write_text(_LOOM_FAULT_LOG, encoding="utf-8")
    (home / "config.json").write_text(
        json.dumps({"default_model": "Qwen4-35B-A3B-Loom"}), encoding="utf-8"
    )
    step_summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(step_summary))

    assert summary.main(["--gaia-home", str(home), "--gpu", "Radeon 8060S"]) == 0

    written = step_summary.read_text(encoding="utf-8")
    assert "| Saved default_model | Qwen4-35B-A3B-Loom |" in written
    assert "| GPU (Windows) | Radeon 8060S |" in written
    assert (
        "::warning::loom-serve logged 2 IREE driver failure(s)"
        in capsys.readouterr().out
    )


def test_a_missing_lemonade_log_is_reported_not_skipped(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.delenv("SETUP_IGPU_MEMORY", raising=False)
    assert summary.main(["--gaia-home", str(tmp_path)]) == 0
    text = capsys.readouterr().out
    assert "lemond.log was not written" in text
    assert "probe unavailable" in text


@pytest.fixture
def embedded(tmp_path, monkeypatch):
    from gaia import config
    from gaia.llm import lemonade_client, lemonade_service

    monkeypatch.setenv("GAIA_HOME", str(tmp_path))
    monkeypatch.setattr(config, "GAIA_CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.delenv("LEMONADE_API_KEY", raising=False)
    monkeypatch.setattr(lemonade_service, "lease_gaia_lemonade", lambda *_: None)
    state = tmp_path / "lemonade" / "state.json"
    state.parent.mkdir()
    state.write_text(
        json.dumps({"port": 19243, "api_key": "test-key"}), encoding="utf-8"
    )
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    return f"http://{lemonade_client.DEFAULT_HOST}:19243/api/v1/system-info"


@responses.activate
def test_cold_run_keeps_lemond_and_windows_figures_separate(
    tmp_path, monkeypatch, embedded, capsys
):
    from gaia.llm.lemonade_client import SYSTEM_INFO_TIMEOUT

    responses.get(
        embedded,
        json={
            "devices": {
                "amd_gpu": [
                    {"integrated": False, "vram_gb": 24},
                    {"integrated": True, "vram_gb": 96, "virtual_mem_gb": 5.7},
                ],
            },
            "model_storage": {"path": "private-path"},
        },
    )
    args = ["--gaia-home", str(tmp_path)]
    assert summary.main([*args, "--probe-memory"]) == 0
    assert len(responses.calls) == 1
    assert responses.calls[0].request.headers["Authorization"] == "Bearer test-key"
    assert responses.calls[0].request.req_kwargs["timeout"] == SYSTEM_INFO_TIMEOUT
    output = (tmp_path / "output").read_text(encoding="utf-8")
    assert output == "igpu_memory=VRAM 96 GB, virtual memory 5.7 GB\n"

    # The always-run summary must work after the job stops Lemonade.
    (tmp_path / "lemonade" / "state.json").unlink()
    monkeypatch.setenv("SETUP_IGPU_MEMORY", output.strip().split("=", 1)[1])
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert summary.main([*args, "--gpu", "8060S, 0.5 GB dedicated"]) == 0
    text = capsys.readouterr().out
    assert "| GPU (Windows) | 8060S, 0.5 GB dedicated |" in text
    assert (
        "| AMD iGPU (Lemonade /system-info) | VRAM 96 GB, virtual memory 5.7 GB |"
        in text
    )
    assert "private-path" not in text and "test-key" not in text


@pytest.mark.parametrize(
    "devices, expected",
    [
        ({"amd_igpu": {"vram_gb": 0.5}}, "VRAM 0.5 GB, virtual memory not reported"),
        (
            {"amd_igpu": {"vram_gb": True, "virtual_mem_gb": -1}},
            "VRAM not reported, virtual memory not reported",
        ),
        ({"amd_gpu": {"vram_gb": 24}}, "no integrated AMD GPU reported"),
        ({"amd_igpu": {"available": False}}, "no integrated AMD GPU reported"),
        (None, "no integrated AMD GPU reported"),
    ],
)
def test_only_reported_igpu_fields_are_shown(devices, expected):
    assert summary.igpu_memory({"devices": devices}) == expected


@responses.activate
def test_unavailable_probe_never_replaces_a_setup_failure(tmp_path, embedded, capsys):
    responses.get(embedded, status=503, body="private diagnostic")
    args = ["--gaia-home", str(tmp_path), "--probe-memory"]
    assert summary.main(args) == 0
    assert (tmp_path / "output").read_text(
        encoding="utf-8"
    ) == "igpu_memory=Lemonade returned HTTP 503\n"
    assert "private diagnostic" not in capsys.readouterr().out
    (tmp_path / "lemonade" / "state.json").unlink()
    assert summary.main(args) == 0
    assert "igpu_memory=server not running" in (tmp_path / "output").read_text(
        encoding="utf-8"
    )
    assert len(responses.calls) == 1


@pytest.mark.parametrize(
    "reply, reason",
    [
        (
            {"status": 401, "body": "private value"},
            "Lemonade rejected the request credentials",
        ),
        (
            {"body": requests.ReadTimeout("private value")},
            "Lemonade did not answer before the timeout",
        ),
        (
            {"body": requests.ConnectionError("private value")},
            "could not read Lemonade system information",
        ),
    ],
)
@responses.activate
def test_probe_reports_a_safe_reason_for_an_unavailable_reading(
    tmp_path, embedded, capsys, reply, reason
):
    responses.get(embedded, **reply)
    assert summary.main(["--gaia-home", str(tmp_path), "--probe-memory"]) == 0
    assert len(responses.calls) == 1
    assert (tmp_path / "output").read_text(
        encoding="utf-8"
    ) == f"igpu_memory={reason}\n"
    assert "private value" not in capsys.readouterr().out


@responses.activate
def test_probe_does_not_follow_another_home(tmp_path, embedded):
    assert summary._probe_memory(tmp_path / "other") == "setup home does not match"
    assert not responses.calls


@responses.activate
def test_probe_reports_a_damaged_config_without_leaking_it(tmp_path, embedded, capsys):
    (tmp_path / "config.json").write_text("{private value", encoding="utf-8")
    assert summary._probe_memory(tmp_path) == "could not read setup configuration"
    assert not responses.calls
    assert "private value" not in capsys.readouterr().out


def test_workflow_probes_before_teardown_and_preserves_the_setup_exit_code():
    path = REPO_ROOT / ".github/workflows/test_agent_ui_setup_hw.yml"
    steps = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]["setup"]["steps"]
    setup = next(step for step in steps if step.get("id") == "cold_setup")
    run = setup["run"]
    assert (
        run.index("$code = $LASTEXITCODE")
        < run.index("--probe-memory")
        < run.index("gaia daemon stop")
        < run.index("gaia lemonade embedded stop")
        < run.index("if ($code -ne 0)")
    )
    report = next(step for step in steps if "SETUP_IGPU_MEMORY" in step.get("env", {}))
    assert report["if"] == "always()"
    assert (
        report["env"]["SETUP_IGPU_MEMORY"]
        == "${{ steps.cold_setup.outputs.igpu_memory }}"
    )


def test_an_unreadable_config_keeps_hardware_evidence_and_fails(tmp_path, monkeypatch):
    report = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(report))
    monkeypatch.setenv("SETUP_IGPU_MEMORY", "VRAM 96 GB, virtual memory 5.7 GB")
    (tmp_path / "config.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(SystemExit, match="is not valid JSON"):
        summary.main(["--gaia-home", str(tmp_path)])
    written = report.read_text(encoding="utf-8")
    assert "VRAM 96 GB, virtual memory 5.7 GB" in written
    assert "config.json could not be read" in written
    assert "{not json" not in written
