# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The frozen command uses the same native agent as a source install."""

import pytest

from gaia import cli, harness_cli


@pytest.fixture
def calls(tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(harness_cli, "resolve_gaiacpp", lambda: tmp_path / "gaiacpp")
    monkeypatch.setattr(
        harness_cli, "run_program", lambda argv: started.append(argv) or 0
    )
    return started


def test_one_query_runs_on_the_agent_binary_in_this_folder(
    calls, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    assert (
        cli._run_flagship_chat({"query": "hi", "model": "m", "no_lemonade_check": True})
        == 0
    )
    assert calls == [
        [str(tmp_path / "gaiacpp"), "--model", "m", "-p", "--deny-gated", "--", "hi"]
    ]


def test_the_repl_keeps_one_session_across_turns(calls, tmp_path):
    assert cli._run_flagship_chat({"no_lemonade_check": True}) == 0
    assert calls == [[str(tmp_path / "gaiacpp")]]


def test_claude_query_uses_the_native_provider(calls, tmp_path):
    assert (
        cli._run_flagship_chat(
            {"query": "hi", "use_claude": True, "claude_model": "test-model"}
        )
        == 0
    )
    assert calls == [
        [
            str(tmp_path / "gaiacpp"),
            "--use-claude",
            "--claude-model",
            "test-model",
            "-p",
            "--deny-gated",
            "--",
            "hi",
        ]
    ]


def test_unsupported_options_are_refused(calls, capsys):
    with pytest.raises(SystemExit) as exc:
        cli._run_flagship_chat({"query": "hi", "max_total_chunks": 50})
    assert exc.value.code == 2
    assert "--max-total-chunks" in capsys.readouterr().err
    assert calls == []
