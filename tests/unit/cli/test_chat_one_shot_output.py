# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""`gaia chat -q` must print only the answer on stdout, so it can be scripted."""

import asyncio
import sys

import pytest

from gaia import cli, harness_cli


@pytest.mark.allow_network
@pytest.mark.parametrize("debug", [True, False])
def test_one_shot_stdout_is_only_the_answer(debug, capsys, monkeypatch, tmp_path):
    def run(argv):
        assert ("--debug" in argv) is debug
        assert argv[-4:] == ["-p", "--deny-gated", "--", "17 times 23"]
        if debug:
            print("diagnostic", file=sys.stderr)
        print("391")
        return 0

    monkeypatch.setattr(harness_cli, "resolve_gaiacpp", lambda: tmp_path / "gaiacpp")
    monkeypatch.setattr(harness_cli, "run_program", run)
    assert (
        asyncio.run(
            cli.async_main(
                "chat", query="17 times 23", no_lemonade_check=True, debug=debug
            )
        )
        == 0
    )
    captured = capsys.readouterr()
    assert captured.out == "391\n"
    assert ("diagnostic" in captured.err) is debug
