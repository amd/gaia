# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

import argparse
import importlib.util
import json

import pytest

from ._scripts import load


@pytest.fixture
def rp():
    return load("record/record_proxy.py")


@pytest.fixture
def gen():
    return load("record/make_stuck_tasks.py")


@pytest.fixture
def s2s():
    return load("record/stuck_to_sft.py")


@pytest.fixture
def score():
    return load("evaluate/stuck_score.py")


def _asst():
    return {"role": "assistant", "content": "", "tool_calls": []}


def _tool(content):
    return {"role": "tool", "content": content}


OK = json.dumps({"status": "ok", "exit_code": 0})
ERR = json.dumps({"error": "no such file"})
GUARD = "Not run: you already called read_file with these arguments."


# --- record_proxy.py --stuck -------------------------------------------------------


@pytest.mark.parametrize(
    "content,failed",
    [
        (OK, False),
        (ERR, True),
        (json.dumps({"exit_code": 2, "stdout": ""}), True),
        (json.dumps({"exit_code": None, "rows": 3}), False),
        ("Traceback (most recent call last):\n  ...", True),
        ("plain text result", False),
        ("[1, 2, 3]", False),
        ([{"type": "text", "text": ERR}], True),
    ],
)
def test_tool_failed(rp, content, failed):
    assert rp.tool_failed(content) is failed


def test_stuck_plan_student_drives_until_a_trigger(rp):
    msgs = [{"role": "user", "content": "go"}, _asst(), _tool(OK), _asst(), _tool(ERR)]
    assert rp.stuck_plan(msgs, 25) == (2, None)


def test_stuck_plan_repeat_guard_in_a_tool_result_or_a_nudge(rp):
    in_tool = [{"role": "user", "content": "go"}, _asst(), _tool(GUARD)]
    assert rp.stuck_plan(in_tool, 25) == (1, "repeat guard")
    nudge = [{"role": "user", "content": "go"}, _asst(), _tool(OK)]
    nudge.append(
        {"role": "user", "content": "You ran nearly the same command 3 times."}
    )
    assert rp.stuck_plan(nudge, 25) == (1, "repeat guard")
    said_by_model = [
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": GUARD},
    ]
    assert rp.stuck_plan(said_by_model, 25) == (1, None)


def test_stuck_plan_two_failed_calls_in_a_row(rp):
    msgs = [{"role": "user", "content": "go"}, _asst(), _tool(ERR), _asst(), _tool(ERR)]
    assert rp.stuck_plan(msgs, 25) == (2, "two failed calls")
    recovered = msgs + [_asst(), _tool(OK)]
    assert rp.stuck_plan(recovered, 25) == (3, None)
    assert rp.stuck_plan(msgs[:3], 25) == (1, None)


def test_stuck_plan_reply_cap(rp):
    msgs = [{"role": "user", "content": "go"}] + [_asst(), _tool(OK)] * 3
    assert rp.stuck_plan(msgs, 3) == (3, "reply cap")
    assert rp.stuck_plan(msgs, 4) == (3, None)


def test_stuck_on_subsets_ignore_the_other_triggers(rp):
    guard = [{"role": "user", "content": "go"}, _asst(), _tool(GUARD)]
    failed = [
        {"role": "user", "content": "go"},
        _asst(),
        _tool(ERR),
        _asst(),
        _tool(ERR),
    ]
    assert rp.stuck_plan(guard, 25, ("failed", "cap")) == (1, None)
    assert rp.stuck_plan(failed, 25, ("guard", "cap")) == (2, None)
    assert rp.stuck_plan(failed, 2, ("guard",)) == (2, None)
    assert rp.stuck_plan(failed, 2, ("cap",)) == (2, "reply cap")
    both = [
        {"role": "user", "content": "go"},
        _asst(),
        _tool(GUARD),
        _asst(),
        _tool(ERR),
    ]
    both.append(_tool(ERR))
    assert rp.stuck_plan(both, 25, ("failed",)) == (2, "two failed calls")


def test_teacher_keeps_the_run_once_it_took_over(rp):
    took = {}
    stuck = [
        {"role": "user", "content": "go"},
        _asst(),
        _tool(ERR),
        _asst(),
        _tool(ERR),
    ]
    assert rp.who_answers_stuck(stuck[:3], 25, rp.STUCK_TRIGGERS, took) == (
        "student",
        1,
        None,
    )
    assert rp.who_answers_stuck(stuck, 25, rp.STUCK_TRIGGERS, took) == (
        "teacher",
        2,
        "two failed calls",
    )
    later = stuck + [_asst(), _tool(OK)]
    assert rp.stuck_plan(later, 25) == (3, None)
    assert rp.who_answers_stuck(later, 25, rp.STUCK_TRIGGERS, took) == (
        "teacher",
        3,
        "two failed calls",
    )


def test_parse_stuck_on(rp):
    assert rp.parse_stuck_on("guard, cap") == ("guard", "cap")
    for bad in ("guard,loop", "", ","):
        with pytest.raises(argparse.ArgumentTypeError):
            rp.parse_stuck_on(bad)


def test_record_row_says_why_the_teacher_took_over(rp):
    row = rp.record_row(
        {"messages": []}, {}, 200, 0.0, 1.0, "t", by="teacher", step=4, why="reply cap"
    )
    assert (row["by"], row["step"], row["why"]) == ("teacher", 4, "reply cap")


# --- stuck_to_sft.states ------------------------------------------------------------


@pytest.mark.parametrize(
    "answer,spelling,ok",
    [
        ("Total orders: 6,104.", "6104", True),
        ("Total orders: 6104.", "6104", True),
        ("Total orders: 16104.", "6104", False),
        ("version 1.6104", "6104", False),
        ("The net change is -150 units.", "-150", True),
        ("The net change is 150 units.", "-150", False),
        ("Net: -1,250", "-1250", True),
        ("due 2026-09-26", "2026-09-26", True),
        ("due by September 26, 2026", "2026-09-26", True),
        ("due by Sept. 26th 2026", "2026-09-26", True),
        ("due by 26 Sep 2026", "2026-09-26", True),
        ("due by 26 September 2026", "2026-09-26", True),
        ("due by May 4, 2026", "2026-05-04", True),
        ("due by September 26, 2025", "2026-09-26", False),
        ("due by May 2, 2026", "2026-05-24", False),
        ("due by May 24, 2026", "2026-05-02", False),
        ("due by October 26, 2026", "2026-09-26", False),
        ("The batch is k-4821.", "K-4821", True),
        ("Ask Zoë Ångström.", "Zoë Ångström", True),
        ("Ask Zoe Angstrom.", "Zoë Ångström", False),
    ],
)
def test_states(s2s, answer, spelling, ok):
    assert s2s.states(answer, spelling) is ok


def test_missed_facts_needs_one_spelling_per_fact(s2s):
    expect = [["Ines"], ["week 7", "Week 7", "7"], ["48000"]]
    assert s2s.missed_facts("Ines leads; pilot in Week 7; 48,000 EUR", expect) == []
    assert s2s.missed_facts("Ines leads; 48000 EUR", expect) == ["week 7"]


# --- make_stuck_tasks.py ------------------------------------------------------------

NEEDS = {"pdf": "reportlab", "xlsx": "openpyxl", "docx": "docx", "two": "openpyxl"}


def _needs(family):
    lib = NEEDS.get(family)
    if lib and importlib.util.find_spec(lib) is None:
        pytest.skip(f"{family} tasks need {lib}, which is not installed")


def _task_files(root):
    return sorted(
        p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()
    )


@pytest.mark.parametrize("family", ["pdf", "xlsx", "sweep", "csv", "docx", "two"])
def test_every_family_writes_a_checkable_task(gen, family, tmp_path):
    _needs(family)
    gen.make_task(tmp_path, family, 3)
    d = tmp_path / f"{family}-03"
    task = json.loads((d / "task.json").read_text(encoding="utf-8"))
    assert task["family"] == family
    assert task["expect"] and all(
        isinstance(f, list) and f and all(isinstance(s, str) and s for s in f)
        for f in task["expect"]
    )
    assert "{workdir}" in (d / "prompt.md").read_text(encoding="utf-8")
    assert any((d / "work").iterdir())


@pytest.mark.parametrize("family", ["pdf", "xlsx", "sweep", "csv", "docx", "two"])
def test_same_index_gives_the_same_task(gen, family, tmp_path):
    _needs(family)
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    gen.make_task(a, family, 7)
    gen.make_task(b, family, 7)
    gen.make_task(c, family, 8)
    name = f"{family}-07"
    for f in ("task.json", "prompt.md"):
        assert (a / name / f).read_bytes() == (b / name / f).read_bytes()
    assert _task_files(a) == _task_files(b)
    other = (c / f"{family}-08" / "task.json").read_text(encoding="utf-8")
    assert (a / name / "task.json").read_text(encoding="utf-8") != other


def test_csv_task_facts_match_its_file(gen, tmp_path):
    gen.make_task(tmp_path, "csv", 0)
    d = tmp_path / "csv-00"
    lines = (d / "work" / "orders.csv").read_text(encoding="utf-8").splitlines()[2:]
    total, bad, by_region = 0, 0, {}
    for line in lines:
        cells = line.split(";")
        if len(cells) != 4 or not cells[2].isdigit():
            bad += 1
            continue
        rev = int(cells[2]) * int(cells[3])
        total += rev
        by_region[cells[1]] = by_region.get(cells[1], 0) + rev
    expect = json.loads((d / "task.json").read_text(encoding="utf-8"))["expect"]
    assert expect == [[str(total)], [str(bad)], [max(by_region, key=by_region.get)]]


# --- stuck_to_sft.run_rows ------------------------------------------------------------


def _call(by, content="x", status=200, finish="stop", why=None):
    return {
        "status": status,
        "by": by,
        "why": why,
        "request": {
            "messages": [{"role": "user", "content": "go"}],
            "tools": [],
            "chat_template_kwargs": {"enable_thinking": False},
        },
        "reply": {"content": content, "finish_reason": finish},
    }


def test_teacher_takeover_keeps_only_teacher_rows(s2s):
    calls = [_call("student"), _call("student"), _call("teacher", why="reply cap")]
    rows, why = s2s.run_rows("pdf-01", calls, 10, 12)
    assert [r["kind"] for r in rows] == ["correct"]
    assert rows[0]["scenario"] == "pdf-01"
    assert why == {"student reply before handoff": 2}


def test_student_alone_kept_whole_unless_too_long(s2s):
    rows, why = s2s.run_rows("t", [_call("student")] * 3, 10, 12)
    assert [r["kind"] for r in rows] == ["self"] * 3 and not why
    rows, why = s2s.run_rows("t", [_call("student")] * 11, 10, 12)
    assert rows == [] and why == {"student-only run too long": 11}


def test_a_teacher_that_needed_too_many_replies_drops_the_run(s2s):
    calls = [_call("student")] + [_call("teacher")] * 13
    rows, why = s2s.run_rows("t", calls, 10, 12)
    assert rows == []
    assert why == {"teacher gave more than 12 replies": 14}
    rows, _ = s2s.run_rows("t", calls[:13], 10, 12)
    assert len(rows) == 12
    rows, _ = s2s.run_rows("t", calls, 10, 13)
    assert len(rows) == 13


def test_http_errors_cut_offs_and_empty_replies_drop(s2s):
    calls = [
        _call("teacher", status=500),
        _call("teacher", finish="length"),
        _call("teacher", content=""),
        _call("teacher"),
    ]
    rows, why = s2s.run_rows("t", calls, 10, 12)
    assert len(rows) == 1
    assert why == {"http error or cut off": 2, "empty or bad arguments": 1}


def _round(tmp_path, runs):
    """A tasks dir and a round dir with one run per (name, family, expect, answer, calls)."""
    tasks, rd = tmp_path / "tasks", tmp_path / "round"
    rd.mkdir()
    for name, family, expect, answer, calls in runs:
        (tasks / name).mkdir(parents=True)
        (tasks / name / "task.json").write_text(
            json.dumps({"family": family, "expect": expect}), encoding="utf-8"
        )
        out = rd / f"{name}.out.json"
        if answer is None:
            out.write_text("", encoding="utf-8")
        else:
            res = {"result": answer, "steps": len(calls), "stop_reason": "end_turn"}
            out.write_text(json.dumps(res), encoding="utf-8")
        (rd / f"{name}.calls.jsonl").write_text(
            "".join(json.dumps(c) + "\n" for c in calls), encoding="utf-8"
        )
    return tasks, rd


def test_convert_a_round_end_to_end(s2s, tmp_path, monkeypatch, capsys):
    takeover = [_call("student"), _call("teacher", why="repeat guard")]
    tasks, rd = _round(
        tmp_path,
        [
            ("csv-01", "csv", [["6104"]], "Revenue was 6,104.", takeover),
            ("csv-02", "csv", [["6104"]], "Revenue was 6,105.", takeover),
            ("pdf-01", "pdf", [["2026-09-26"]], "Due September 26, 2026.", takeover),
            ("pdf-02", "pdf", [["7"]], None, []),
        ],
    )
    out = tmp_path / "rows.jsonl"
    monkeypatch.setattr("sys.argv", ["stuck_to_sft.py", str(rd), str(tasks), str(out)])
    s2s.main()
    rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert [(r["scenario"], r["kind"]) for r in rows] == [
        ("csv-01", "correct"),
        ("pdf-01", "correct"),
    ]
    printed = capsys.readouterr().out
    assert "passed 2 of 3" in printed
    assert "'no result': 1" in printed and "'run failed': 2" in printed


# --- evaluate/stuck_score.py --------------------------------------------------------


def test_score_a_teacher_free_round(score, tmp_path, capsys):
    tasks, rd = _round(
        tmp_path,
        [
            ("csv-01", "csv", [["6104"], ["North"]], "6,104 in North", [{}] * 4),
            ("csv-02", "csv", [["6104"], ["North"]], "6104 in South", [{}] * 25),
            ("two-01", "two", [["INV-1234"]], "INV-1234 was never paid", [{}] * 30),
            ("two-02", "two", [["INV-1234"]], None, []),
        ],
    )
    s = score.score_round(tasks, rd)
    assert (s["passed"], s["runs"]) == (2, 4)
    assert s["families"] == {"csv": (1, 2), "two": (1, 2)}
    assert s["long_runs"] == (1, 2)
    assert s["ends"] == {"end_turn": 3, "None": 1}
    score.main([str(tasks), str(rd)])
    assert "round: passed 2 of 4 | csv 1/2, two 1/2" in capsys.readouterr().out


def test_score_refuses_an_empty_round(score, tmp_path):
    (tmp_path / "empty").mkdir()
    with pytest.raises(SystemExit, match="no \\*.out.json"):
        score.main([str(tmp_path), str(tmp_path / "empty")])
