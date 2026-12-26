# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The auth canary fails when the pinned Claude CLI does not know the model."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "util"))

import check_cli_knows_model as check  # noqa: E402

MODEL = "claude-opus-5-6"


def _log(tmp_path, usage, name="log.json"):
    path = tmp_path / name
    path.write_text(
        json.dumps([{"type": "system"}, {"type": "result", "modelUsage": usage}]),
        encoding="utf-8",
    )
    return str(path)


# Recorded from CLI 2.1.337 and 2.1.358 answering the same prompt.
@pytest.mark.parametrize("cap,expected", [(32000, 1), (128000, 0)])
def test_the_recorded_caps(tmp_path, capsys, cap, expected):
    log = _log(tmp_path, {MODEL: {"contextWindow": 1000000, "maxOutputTokens": cap}})
    assert check.main(["--model", MODEL, log]) == expected
    assert ("::error::" in capsys.readouterr().out) == bool(expected)


def test_a_helper_model_in_the_usage_map_is_ignored(tmp_path):
    usage = {
        "claude-haiku-4-5": {"maxOutputTokens": 32000},
        f"{MODEL}[1m]": {"maxOutputTokens": 128000},
    }
    assert check.main(["--model", MODEL, _log(tmp_path, usage)]) == 0


def test_one_account_out_of_quota_does_not_hide_the_other(tmp_path):
    refused = _log(tmp_path, {}, "primary.json")
    answered = _log(tmp_path, {MODEL: {"maxOutputTokens": 128000}}, "secondary.json")
    assert check.main(["--model", MODEL, refused, answered]) == 0


def test_no_run_on_the_model_fails(tmp_path):
    other = {"claude-opus-5-5": {"maxOutputTokens": 128000}}
    assert check.main(["--model", MODEL, _log(tmp_path, other)]) == 1


def test_no_log_at_all_fails_with_a_reason(capsys):
    assert check.main(["--model", MODEL]) == 1
    assert "::error::No probe recorded" in capsys.readouterr().out
