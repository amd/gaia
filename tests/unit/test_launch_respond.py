# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""launch(respond=...) answers what the child prints, over a stdin it keeps open."""

import sys

from gaia.utils.process_tree import CLOSE_STDIN, launch

# Asks once it has its opening line, and only finishes when it is answered.
_ASKS = """
import sys
print("got " + sys.stdin.readline().strip(), flush=True)
print("ask 7", flush=True)
print("answered " + sys.stdin.readline().strip(), flush=True)
print("done", flush=True)
print("eof " + repr(sys.stdin.read()), flush=True)
"""


def _run(tmp_path, respond, script=_ASKS, timeout_s=30):
    stdin = tmp_path / "stdin"
    stdin.write_text("hello\n")
    code, timed_out = launch(
        [sys.executable, "-c", script],
        env={},
        cwd=tmp_path,
        timeout_s=timeout_s,
        stdout_path=tmp_path / "out",
        stderr_path=tmp_path / "err",
        stdin_path=stdin,
        respond=respond,
    )
    return code, timed_out, (tmp_path / "out").read_text().splitlines()


def test_the_child_gets_its_opening_line_then_an_answer_to_what_it_asks(tmp_path):
    def respond(line):
        if line.startswith("ask "):
            return "yes to " + line.split()[1]
        return CLOSE_STDIN if line.strip() == "done" else None

    code, timed_out, printed = _run(tmp_path, respond)
    assert (code, timed_out) == (0, False), (tmp_path / "err").read_text()
    assert printed == ["got hello", "ask 7", "answered yes to 7", "done", "eof ''"]


def test_a_child_nobody_answers_is_cut_off_at_the_cap(tmp_path):
    code, timed_out, printed = _run(tmp_path, lambda line: None, timeout_s=10)
    assert (code, timed_out) == (None, True)
    assert printed == ["got hello", "ask 7"]


def test_a_child_that_exits_without_reading_its_answer_still_returns(tmp_path):
    script = "import sys; sys.stdin.close(); print('ask 1', flush=True)"
    code, timed_out, printed = _run(tmp_path, lambda line: "late", script=script)
    assert (code, timed_out) == (0, False)
    assert printed == ["ask 1"]
