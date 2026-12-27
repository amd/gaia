# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A helper answers every call, whatever a tool returned, and lives on to the next."""

import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import gaia

# One method per kind of value, served by a real helper process.
HELPER = """
import sys
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import PurePosixPath
import numpy as np
from gaia.native_service import run_service, serve_requests

class Unsayable:
    def __str__(self):
        raise RuntimeError("no words for this")

class ExitsOnFormat(Exception):
    def __str__(self):
        sys.exit("cannot describe")

class Unsayable2(Exception):
    __str__ = Unsayable.__str__

def fail(error):
    raise error

loop = []
loop.append(loop)
answers = {
    "date": lambda: date(2026, 12, 1),
    "datetime": lambda: datetime(2026, 12, 1, 9, 30, tzinfo=timezone.utc),
    "time": lambda: time(9, 30),
    "duration": lambda: timedelta(hours=26),
    "decimal": lambda: Decimal("12.50"),
    "not_finite": lambda: [float("nan"), float("inf"), -float("inf"), np.float64("nan")],
    "bytes": lambda: [b"caf\\xc3\\xa9", b"\\xff\\xfe\\x00"],
    "numpy": lambda: [np.int64(7), np.float32(0.5), np.bool_(True), np.array([[1, 2], [3, 4]]),
                      np.longdouble("1.5"),
                      np.datetime64("2026-12-01T00:00:00", "ns"), np.array(["2026-12-01"], "datetime64[ns]")],
    "keys": lambda: {date(2026, 12, 1): 1, (1, 2): 2, 3: 3, None: 4},
    "containers": lambda: [(1, date(2026, 12, 1)), {5}],
    "half_pair": lambda: "a\\ud83d",
    "unknown": lambda: PurePosixPath("a/b"),
    "unsayable": lambda: Unsayable(),
    "endless": lambda: loop,
    "error_without_text": lambda: fail(AssertionError()),
    "error_unsayable": lambda: fail(Unsayable2()),
    "exits": lambda: sys.exit(3),
    "unsayable_exit": lambda: sys.exit(Unsayable()),
    "exit_on_format": lambda: fail(ExitsOnFormat()),
    "exit_text": lambda: sys.exit("stop\\ud83d"),
    "date_collision": lambda: {date(2026, 12, 1): 1, "2026-12-01": 2},
    "int_collision": lambda: {1: "number", "1": "text"},
    "plain": lambda: {"text": "caf\\u00e9", "n": 1, "x": 0.1, "ok": True, "none": None},
}
run_service(lambda reader, writer: serve_requests(reader, writer, lambda method, _: answers[method]()))
"""

EXPECTED = {
    "date": "2026-12-01",
    "datetime": "2026-12-01 09:30:00+00:00",
    "time": "09:30:00",
    "duration": "1 day, 2:00:00",
    "decimal": "12.50",
    "not_finite": ["NaN", "Infinity", "-Infinity", "NaN"],
    "bytes": ["caf\u00e9", "<3 bytes>"],
    "keys": {"2026-12-01": 1, "[1, 2]": 2, "3": 3, "null": 4},
    "containers": [[1, "2026-12-01"], [5]],
    "half_pair": "a?",
    "unknown": "a/b",
    "plain": {"text": "caf\u00e9", "n": 1, "x": 0.1, "ok": True, "none": None},
}

ERRORS = {
    "unsayable": "no words for this",
    "endless": "recursion",
    "error_without_text": "AssertionError",
    "error_unsayable": "Unsayable2",
    "exits": "exit code 3",
    "unsayable_exit": "SystemExit",
    "exit_on_format": "ExitsOnFormat",
    "exit_text": "stop?",
    "date_collision": "same JSON key",
    "int_collision": "same JSON key",
}


def _refuse(token):
    raise AssertionError(f"{token} is not JSON; gaiacpp refuses the whole reply")


def ask(python_args, *calls):
    """The replies of one real helper process to *calls*, read as strictly as gaiacpp does."""
    lines = [
        json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params})
        for i, (method, params) in enumerate(calls, 1)
    ]
    # This checkout's gaia, wherever the interpreter's own copy points.
    source = str(Path(gaia.__file__).resolve().parents[1])
    done = subprocess.run(
        [sys.executable, *python_args],
        input="\n".join(lines).encode() + b"\n",
        capture_output=True,
        env={**os.environ, "PYTHONPATH": source},
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr.decode(errors="replace")
    replies = [
        json.loads(line, parse_constant=_refuse) for line in done.stdout.splitlines()
    ]
    assert [r["id"] for r in replies] == list(range(1, len(calls) + 1))
    return replies


def test_every_kind_of_value_gets_a_readable_reply_from_one_helper():
    names = [
        *ERRORS,
        *EXPECTED,
        "numpy",
    ]  # the failures first: the helper outlives them
    replies = dict(zip(names, ask(["-c", HELPER], *((name, {}) for name in names))))
    for name, words in ERRORS.items():
        assert words in replies[name]["error"]["message"], replies[name]
    for name, value in EXPECTED.items():
        assert replies[name].get("result") == value, replies[name]
    *values, day, days = replies["numpy"]["result"]
    assert values == [7, 0.5, True, [[1, 2], [3, 4]], values[4]]
    assert float(values[4]) == 1.5
    assert day.startswith("2026-12-01T00:00") and days[0].startswith("2026-12-01T00:00")


def test_a_line_that_is_no_request_is_answered_and_the_helper_goes_on():
    done = subprocess.run(
        [sys.executable, "-m", "gaia.mail_service"],
        input=(
            b'not json\n[]\n{"id": NaN, "method": "nope", "params": {}}\n'
            b'{"id": 7, "method": "nope", "params": {}}\n'
        ),
        capture_output=True,
        env={
            **os.environ,
            "PYTHONPATH": str(Path(gaia.__file__).resolve().parents[1]),
        },
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    replies = [
        json.loads(line, parse_constant=_refuse) for line in done.stdout.splitlines()
    ]
    assert [r["id"] for r in replies] == [None, None, None, 7], done.stderr
    assert all(r["error"]["message"] for r in replies)


CARD_SKILL = {
    "SKILL.md": """---
name: dated-card
description: Shows a date on its card
version: 1.0.0
metadata:
  gaia:
    tools:
      - name: book
        description: Book a day
---
Use book.
""",
    "tools.py": """from datetime import date
from gaia.agents.base.tools import tool

class Card:
    def __call__(self, args):
        return None
    def prompt_args_of(self, args):
        return {"day": date(2026, 12, 1)}

@tool(preflight=Card())
def book():
    return {"booked": date(2026, 12, 1)}
""",
}


def test_a_skills_approval_card_and_result_may_hold_dates(tmp_path):
    params = {
        "online": True,
        "cwd": str(tmp_path),
        "roots": [str(tmp_path)],
        "args": {"skill": "dated-card", "tool": "book", "arguments": {}},
        "starter": {
            name: base64.b64encode(text.encode()).decode()
            for name, text in CARD_SKILL.items()
        },
    }
    card, done = ask(
        ["-m", "gaia.skill_service"],
        ("prepare_skill_tool", params),
        ("run_skill_tool", {}),
    )
    assert card.get("result", {}).get("shown") == {"day": "2026-12-01"}, card
    assert done.get("result", {}).get("result") == {"booked": "2026-12-01"}, done


# The real adapter and its model check, with only the job it reports on swapped in.
DATED_JOB = """
from datetime import datetime
from gaia.engineering import native
job = dict(id="j1", backend="codex", revision=1, summary=datetime(2026, 12, 1), diagnosis=None)
native.EngineeringService.status = lambda self, job_id: job
native.run_service(native.serve)
"""


def test_the_engineering_helper_answers_with_a_dated_job(monkeypatch):
    monkeypatch.setenv("GAIA_DEVELOPER_MODE", "1")
    call = {"model": "fireworks.deepseek-v4p1-flash-1214", "args": {"job_id": "j1"}}
    card, status = ask(
        ["-c", DATED_JOB],
        ("prepare", {**call, "name": "open_engineering_app"}),
        ("execute", {**call, "name": "engineering_status"}),
    )
    assert card.get("result", {}).get("summary") == "2026-12-01 00:00:00", card
    assert status.get("result", {}).get("summary") == "2026-12-01 00:00:00", status
