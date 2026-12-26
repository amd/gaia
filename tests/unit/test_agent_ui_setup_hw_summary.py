# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The Agent UI Setup (Hardware) summary names the configuration a run used."""

import json
import sys
from pathlib import Path

import pytest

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
    assert "| GPU | not reported |" in text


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
    assert "| GPU | Radeon 8060S |" in written
    assert (
        "::warning::loom-serve logged 2 IREE driver failure(s)"
        in capsys.readouterr().out
    )


def test_a_missing_lemonade_log_is_reported_not_skipped(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert summary.main(["--gaia-home", str(tmp_path)]) == 0
    assert "lemond.log was not written" in capsys.readouterr().out


def test_an_unreadable_config_fails_loudly(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    (tmp_path / "config.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(SystemExit, match="is not valid JSON"):
        summary.main(["--gaia-home", str(tmp_path)])
