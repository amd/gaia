# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Which failures offer Send feedback, in the app and on the command line."""

from __future__ import annotations

import errno
import sys

import pytest

from gaia import cli, feedback_cli
from gaia.config import GaiaConfig
from gaia.llm.lemonade_client import InsufficientMemoryError, LemonadeServerDownError
from gaia.llm.local_only import CloudDisabledError, NetworkPolicy
from gaia.llm.providers.lemonade import (
    LemonadeCloudAccountError,
    LemonadeOutputCorruptedError,
)
from gaia.ui._chat_helpers import _done_event
from gaia.ui.sidecar.relay import _unexplained
from gaia.unexpected import is_unexpected


@pytest.mark.parametrize(
    "exc",
    [KeyError("x"), TypeError("x"), AssertionError(), LemonadeOutputCorruptedError()],
)
def test_bugs_and_broken_output_are_unexpected(exc):
    assert is_unexpected(exc)


@pytest.mark.parametrize(
    "exc",
    [
        CloudDisabledError("Local only is on"),
        InsufficientMemoryError("needs 20 GB"),
        LemonadeCloudAccountError(),
        LemonadeServerDownError("down"),
        OSError(errno.ENOSPC, "No space left on device"),
        RuntimeError("Run `gaia init` first"),
        ValueError("bad --ctx"),
    ],
)
def test_failures_that_name_a_remedy_are_expected(exc):
    assert not is_unexpected(exc)


@pytest.mark.parametrize(
    "failure, text, unexpected",
    [
        ("model_server_down", "x", False),
        ("reply_cut", "x", False),
        (None, "The planner returned an odd state", True),
        ("The planner returned an odd state", "", True),
    ],
)
def test_a_relayed_failure_counts_only_when_nothing_names_its_cause(
    failure, text, unexpected
):
    assert _unexplained(failure, text) is unexpected


def test_done_marks_only_failed_turns():
    assert (
        _done_event(1, "x", False, failed=True, unexpected=True)["unexpected"] is True
    )
    assert "unexpected" not in _done_event(1, "x", True, failed=True, unexpected=True)
    assert "unexpected" not in _done_event(1, "x", False, failed=True)


class TestCommandLine:
    @pytest.fixture(autouse=True)
    def _config(self, tmp_path, monkeypatch):
        self.path = tmp_path / "config.json"
        monkeypatch.setattr(
            GaiaConfig, "config_path", staticmethod(lambda p=None: self.path)
        )
        self.monkeypatch = monkeypatch
        self._policy(NetworkPolicy.CLOUD_ALLOWED)

    def _policy(self, policy):
        self.monkeypatch.setattr("gaia.llm.local_only.effective_policy", lambda: policy)

    def _in_a_terminal(self):
        # In the test itself: pytest swaps sys.stderr between setup and the call.
        self.monkeypatch.setattr(sys.stderr, "isatty", lambda: True, raising=False)

    def _line(self, capsys, argv, exc=None):
        self._in_a_terminal()
        feedback_cli.suggest_feedback(exc or KeyError("x"), argv)
        return capsys.readouterr().err

    def test_names_the_command_after_a_bug_only(self, capsys):
        assert "gaia feedback" in self._line(capsys, ["llm", "hi"])
        assert self._line(capsys, ["llm", "hi"], ValueError("bad value")) == ""

    @pytest.mark.parametrize(
        "argv",
        [
            ["-p", "hi"],
            ["skill", "list", "--json"],
            ["agent", "status", "--output-format=json"],
            ["api", "start"],
        ],
    )
    def test_silent_when_another_program_reads_it(self, capsys, argv):
        assert self._line(capsys, argv) == ""

    def test_follows_the_setting(self, capsys):
        self.path.write_text('{"feedback_after_errors": false}', encoding="utf-8")
        assert self._line(capsys, ["llm", "hi"]) == ""

    @pytest.mark.parametrize(
        "policy", [NetworkPolicy.LOCAL_AI_ONLY, NetworkPolicy.OFFLINE]
    )
    def test_silent_when_the_command_it_names_would_be_refused(self, capsys, policy):
        self._policy(policy)
        assert self._line(capsys, ["llm", "hi"]) == ""

    def test_an_uncaught_error_prints_it_below_the_traceback(self, monkeypatch, capsys):
        self._in_a_terminal()
        boom = KeyError("boom")

        def broken():
            raise boom

        shown = []
        monkeypatch.setattr("gaia.logger.configure", broken)
        monkeypatch.setattr(sys, "excepthook", lambda *a: shown.append(a[1]))
        with pytest.raises(KeyError):
            cli.main(["llm", "hi"])
        sys.excepthook(KeyError, boom, None)
        assert shown == [boom]
        assert "gaia feedback" in capsys.readouterr().err
