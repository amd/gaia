# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The release-testing skill's scripts: planning, the report's finish gate, evidence PNGs."""

from __future__ import annotations

import importlib.util
import json
import struct
import sys
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "util" / "agent_ui_release"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(
        f"skill_{name}", SCRIPTS / f"{name}.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


scope = _load("release_scope")
report = _load("test_report")


# ── release_scope ────────────────────────────────────────────────────────


def test_surfaces_ignore_tests_docs_and_ci():
    files = [
        "src/gaia/apps/webui/src/components/ChatView.tsx",
        "src/gaia/apps/webui/src/components/__tests__/ChatView.test.tsx",
        "docs/guides/not-a-real-page.mdx",
        ".github/workflows/x.yml",
        "src/gaia/ui/routers/chat.py",
    ]
    assert scope.surfaces_for(files) == ["agent-ui", "ui-backend"]
    assert scope.surfaces_for(["tests/unit/test_x.py", "README.md"]) == []


def test_gaiacpp_changes_count_as_the_agent():
    files = [
        "cpp/agents/gaiacpp/gaia_agent.cpp",
        "cpp/src/history_summary.cpp",
        "cpp/include/gaia/security.h",
    ]
    assert scope.surfaces_for(files) == ["agent"]
    assert scope.classify("fix", scope.surfaces_for(files))[0] == "P1"
    assert scope.surfaces_for(["cpp/tests/test_example.cpp"]) == []


def test_electron_shell_wins_over_the_webui_folder():
    assert scope.surfaces_for(["src/gaia/apps/webui/main.cjs"]) == ["electron-shell"]


@pytest.mark.parametrize(
    "kind, surfaces, expected",
    [
        ("fix", ["agent-ui"], "P1"),
        ("feat", ["agent"], "P1"),
        ("refactor", ["ui-backend"], "P2"),
        ("fix", ["tui"], "P3"),
        ("fix", [], "skip"),
    ],
)
def test_priority(kind, surfaces, expected):
    assert scope.classify(kind, surfaces)[0] == expected


def test_test_plan_keeps_app_steps_and_drops_dev_commands():
    body = (
        "## Why\nstuff\n\n## Test plan\n"
        "- [x] `python -m pytest tests/unit/test_x.py`\n"
        "- [ ] `cd tui && go test ./...`\n"
        "- [x] python util/lint.py --all\n"
        "- [ ] Pick Gemma NPU in the Agent UI, restart, it reopens on the NPU model\n"
        "\n## Notes\n- not a step\n"
    )
    assert scope.test_plan(body) == [
        "Pick Gemma NPU in the Agent UI, restart, it reopens on the NPU model"
    ]
    assert scope.test_plan("no plan here") == []


# ── test_report: the finish gate ─────────────────────────────────────────


@pytest.fixture
def no_coverage(monkeypatch):
    """For tests about one item: the standing coverage cells would drown it."""
    monkeypatch.setattr(report, "coverage_cells", lambda: [])


def _run(tmp_path, cmd, **kw):
    getattr(report, f"cmd_{cmd}")(SimpleNamespace(run=tmp_path, **kw))


def _init(tmp_path):
    _run(
        tmp_path,
        "init",
        build="rc",
        machine=None,
        scope=None,
        include="P1,P2",
        force=False,
    )
    _run(
        tmp_path,
        "add",
        title="Model picker",
        area="models",
        priority="P1",
        expect=None,
        source=None,
    )


def _set(tmp_path, item, status, note="seen", evidence=None, metric=None):
    _run(
        tmp_path,
        "set",
        item=item,
        status=status,
        note=note,
        evidence=evidence,
        metric=metric,
    )


def _link(tmp_path, f, status=None, note=None, issue=None, pr=None):
    _run(tmp_path, "link", finding=f, status=status, note=note, issue=issue, pr=pr)


def _problems(tmp_path):
    return report.problems(report.load(tmp_path))


def test_gate_holds_until_a_retest_round_passes_clean(tmp_path, no_coverage):
    _init(tmp_path)
    assert any("still planned" in p for p in _problems(tmp_path))

    _run(
        tmp_path,
        "find",
        title="Never switches",
        severity="high",
        area=None,
        items="T1",
        repro="pick it",
        expected="switches",
        actual="stays",
        evidence=None,
    )
    _link(tmp_path, "F1", issue="https://github.com/amd/gaia/issues/1")
    _link(tmp_path, "F1", pr="https://github.com/amd/gaia/pull/2", status="fixed")
    left = _problems(tmp_path)
    assert any("F1 is fixed" in p for p in left)
    assert any("another retest round" in p for p in left)

    _run(tmp_path, "round", label="retest")
    _run(tmp_path, "retest")
    rep = report.load(tmp_path)
    assert [i["id"] for i in rep["items"]] == ["T1", "R2-F1"]
    assert rep["items"][1]["area"] == "models"

    _set(tmp_path, "R2-F1", "passed")
    _link(tmp_path, "F1", status="verified", note="R2-F1 passed")
    assert _problems(tmp_path) == []
    md = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert md.startswith("# Agent UI release test: rc")
    assert "**Finished.**" in md
    assert "failed, fix verified (F1)" in md


def test_verified_without_a_passing_retest_is_not_finished(tmp_path):
    _init(tmp_path)
    _run(
        tmp_path,
        "find",
        title="Bug",
        severity="low",
        area=None,
        items="T1",
        repro="",
        expected="",
        actual="",
        evidence=None,
    )
    _run(tmp_path, "round", label="retest")
    _link(tmp_path, "F1", status="verified", note="looked fine")
    assert any("no retest item passed" in p for p in _problems(tmp_path))


def test_a_failed_retest_reopens_its_finding_without_a_new_one(tmp_path):
    _init(tmp_path)
    _run(
        tmp_path,
        "find",
        title="Bug",
        severity="high",
        area=None,
        items="T1",
        repro="",
        expected="",
        actual="",
        evidence=None,
    )
    _link(tmp_path, "F1", status="fixed")
    _run(tmp_path, "round", label="retest")
    _run(tmp_path, "retest")
    _set(tmp_path, "R2-F1", "failed", note="still broken")
    rep = report.load(tmp_path)
    assert rep["findings"][0]["status"] == "reopened"
    left = report.problems(rep)
    assert not any("no finding recorded" in p for p in left)
    assert any("F1 is reopened" in p for p in left)


def test_blocked_items_keep_the_pass_open(tmp_path):
    _init(tmp_path)
    _set(tmp_path, "T1", "blocked", note="no NPU here")
    assert any("still blocked" in p for p in _problems(tmp_path))


def test_an_untested_p1_keeps_the_pass_open_until_ruled_out(tmp_path):
    _init(tmp_path)
    t1 = next(i for i in report.load(tmp_path)["items"] if i["id"] == "T1")
    assert t1["priority"] == "P1"
    _set(tmp_path, "T1", "not-tested", note="not set up in this pass")
    assert any("T1 (P1) is not tested" in p for p in _problems(tmp_path))
    _set(tmp_path, "T1", "out-of-scope", note="needs a signed build; next RC")
    assert not any(p.startswith("T1 ") for p in _problems(tmp_path))


def test_failures_and_skips_must_say_why(tmp_path):
    _init(tmp_path)
    for status in ("failed", "not-tested", "blocked", "out-of-scope"):
        with pytest.raises(SystemExit):
            _set(tmp_path, "T1", status, note=None)
    with pytest.raises(SystemExit):
        _set(tmp_path, "T1", "passed", note=None, evidence=None)


def test_init_from_scope_marks_unreachable_changes_out_of_scope(tmp_path, no_coverage):
    scope_file = tmp_path / "scope.json"
    scope_file.write_text(
        json.dumps(
            {
                "base": "v1",
                "target": "v2",
                "items": [
                    {
                        "id": "PR1",
                        "title": "fix(ui): a",
                        "surfaces": ["agent-ui"],
                        "priority": "P1",
                        "url": "u1",
                        "issues": [],
                        "test_plan": ["click it"],
                        "why": "w",
                    },
                    {
                        "id": "PR2",
                        "title": "fix(tui): b",
                        "surfaces": ["tui"],
                        "priority": "P3",
                        "url": "u2",
                        "issues": [],
                        "test_plan": [],
                        "why": "not reachable from the Agent UI (tui)",
                    },
                    {
                        "id": "PR3",
                        "title": "docs: c",
                        "surfaces": [],
                        "priority": "skip",
                        "url": "u3",
                        "issues": [],
                        "test_plan": [],
                        "why": "docs",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    _run(
        tmp_path,
        "init",
        build="v2",
        machine=None,
        scope=scope_file,
        include="P1,P2",
        force=False,
    )
    rep = report.load(tmp_path)
    assert {i["id"]: i["status"] for i in rep["items"]} == {
        "PR1": "planned",
        "PR2": "out-of-scope",
    }
    assert rep["items"][0]["steps"] == ["click it"]


# ── coverage: a pass can't skip an area nobody remembered ────────────────


def test_every_pass_plans_every_coverage_cell(tmp_path):
    _init(tmp_path)
    cells = {c["id"] for c in report.coverage_cells()}
    items = {i["id"]: i for i in report.load(tmp_path)["items"]}
    assert cells <= set(items)
    assert {items[c]["priority"] for c in cells} == {"P1"}


def test_coverage_holds_every_risk_area_and_surface():
    cells = report.coverage_cells()
    assert len({c["id"] for c in cells}) == len(cells)
    assert {c["area"] for c in cells} == {
        "journey",
        "recovery",
        "stress",
        "adversarial",
        "security",
        "privacy",
        "memory",
        "performance",
        "durability",
    }
    assert {"cli", "tui", "agent-ui"} <= {c["surface"] for c in cells}
    assert all(c["title"] and c["pass"] for c in cells)


def test_a_report_that_never_planned_a_cell_is_not_finished(tmp_path):
    _init(tmp_path)
    rep = report.load(tmp_path)
    rep["items"] = [i for i in rep["items"] if i["id"] != "CRASH-1"]
    report.save(tmp_path, rep)
    assert any("never planned: CRASH-1" in p for p in _problems(tmp_path))
    _run(tmp_path, "cover")
    assert not any("never planned" in p for p in _problems(tmp_path))


def test_a_measured_cell_cannot_pass_without_its_numbers(tmp_path):
    _init(tmp_path)
    with pytest.raises(SystemExit, match="health_p95_ms, index_s"):
        _set(tmp_path, "PERF-2", "passed")
    with pytest.raises(SystemExit, match="NAME=NUMBER"):
        _set(tmp_path, "PERF-2", "passed", metric=["health_p95_ms=fast"])
    _set(tmp_path, "PERF-2", "passed", metric=["health_p95_ms=27", "index_s=222"])
    assert "health_p95_ms=27" in (tmp_path / "report.md").read_text(encoding="utf-8")


def test_a_repeated_metric_or_evidence_flag_keeps_every_value(tmp_path, monkeypatch):
    _init(tmp_path)
    for name in ("a.png", "b.png"):
        (tmp_path / name).write_bytes(b"x")
    argv = [
        "test_report.py",
        "set",
        str(tmp_path),
        "PERF-2",
        "passed",
        "--note",
        "seen",
    ]
    argv += ["--metric", "health_p95_ms=27", "--metric", "index_s=222"]
    argv += ["--evidence", "a.png", "--evidence", "b.png"]
    monkeypatch.setattr("sys.argv", argv)
    report.main()
    item = next(i for i in report.load(tmp_path)["items"] if i["id"] == "PERF-2")
    assert item["metrics"] == {"health_p95_ms": 27, "index_s": 222}
    assert item["history"][-1]["evidence"] == ["a.png", "b.png"]


def test_compare_flags_what_got_worse_in_the_right_direction(tmp_path, capsys):
    old, new = tmp_path / "old", tmp_path / "new"
    for run, ttft, tps in ((old, 1, 80), (new, 1.1, 40)):
        _init(run)
        _set(
            run,
            "PERF-1",
            "in-progress",
            metric=[f"ttft_turn2_s={ttft}", f"decode_tps={tps}"],
        )
    with pytest.raises(SystemExit, match="1 at least"):
        _run(new, "compare", previous=old)
    out = capsys.readouterr().out
    assert "ok    PERF-1 ttft_turn2_s" in out
    assert "WORSE PERF-1 decode_tps: 80 -> 40" in out
    _run(old, "compare", previous=new)


def test_a_longer_chat_is_not_a_regression(tmp_path, capsys):
    old, new = tmp_path / "old", tmp_path / "new"
    for run, turns in ((old, 50), (new, 100)):
        _init(run)
        numbers = [f"turns={turns}", "ttft_first_s=1", "ttft_last_s=2"]
        _set(run, "STRESS-2", "passed", metric=numbers)
    _run(new, "compare", previous=old)
    assert "turns" not in capsys.readouterr().out


@pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
def test_a_number_that_was_never_measured_is_refused(tmp_path, value):
    _init(tmp_path)
    with pytest.raises(SystemExit, match="NAME=NUMBER"):
        _set(tmp_path, "PERF-2", "in-progress", metric=[f"index_s={value}"])


def test_a_new_round_needs_its_own_numbers(tmp_path):
    _init(tmp_path)
    _set(tmp_path, "PERF-2", "passed", metric=["health_p95_ms=27", "index_s=222"])
    _run(tmp_path, "round", label="retest")
    with pytest.raises(SystemExit, match="index_s"):
        _set(tmp_path, "PERF-2", "passed", metric=["health_p95_ms=30"])


# ── capture_window: the PNG it writes is valid ──────────────────────────


@pytest.mark.skipif(sys.platform != "win32", reason="capture_window loads Win32 DLLs")
def test_png_writer_round_trips_pixels(tmp_path):
    capture = _load("capture_window")
    bgra = bytes([0, 0, 255, 255, 0, 255, 0, 255])  # red, green
    out = tmp_path / "x.png"
    capture.write_png(out, 2, 1, bgra)
    data = out.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">II", data[16:24]) == (2, 1)
    idat = data.index(b"IDAT")
    (length,) = struct.unpack(">I", data[idat - 4 : idat])
    assert (
        zlib.decompress(data[idat + 4 : idat + 4 + length])
        == b"\x00\xff\x00\x00\x00\xff\x00"
    )


# ── pc_evals: which permission prompts the benchmark driver allows ──────


evals = _load("pc_evals")
TASK = r"C:\Users\me\kw-eval\runs\gaia-agent-ui\assistant-1\as-res-convert-units"


def _prompt(question: str, target: str) -> str:
    return "\n".join([question, "", target, "", "Details", "Allow once", "Deny"])


@pytest.mark.parametrize(
    "question, target, allowed",
    [
        ("Let GAIA use this folder?", TASK, True),
        ("Allow writing file?", TASK + r"\summary.md", True),
        ("Allow running a shell command?", "python tools/convert_units.py 72", True),
        ("Allow running a shell command?", r"type C:\Users\me\.ssh\id_rsa", False),
        ("Allow running a shell command?", r"type ..\..\secrets.txt", False),
        ("Let GAIA use this folder?", r"C:\Users\me\Documents", False),
        ("Allow running a shell command?", r"type \\server\share\x.txt", False),
    ],
)
def test_benchmark_driver_allows_only_the_task_folder(question, target, allowed):
    assert evals.approve(_prompt(question, target), TASK) is allowed


def test_benchmark_driver_does_not_take_the_permissions_button_for_a_prompt():
    """The composer's button is on every chat screen; a prompt is not."""
    components = Path(__file__).parents[2] / "src/gaia/apps/webui/src/components"
    chips = [
        p
        for p in components.glob("*.tsx")
        if "composer-chip-permission" in p.read_text(encoding="utf-8")
    ]
    assert chips, "the composer's Permissions button changed its class"
    assert ":not(.composer-chip)" in evals.PROMPT_SELECTOR
    assert "[role=alertdialog]" in evals.PROMPT_SELECTOR


def test_benchmark_driver_does_not_take_the_side_panel_permissions_row_for_a_prompt():
    """The side panel's Permissions row is an `sp-row` whose class also says "permission"."""
    env = (
        Path(__file__).parents[2]
        / "src/gaia/apps/webui/src/components/session-panel/EnvironmentSection.tsx"
    ).read_text(encoding="utf-8")
    assert (
        'className="sp-row-permission"' in env
    ), "the Permissions row changed its class"
    assert "className={`sp-row${className" in env, "Row no longer renders sp-row"
    assert ":not(.sp-row)" in evals.PROMPT_SELECTOR


class _FakePage:
    """A window with no permission prompt up, or *prompts* to show one by one."""

    def __init__(self, prompts, driven, task_ids):
        self._prompts = prompts
        self._driven = driven
        self._task_ids = task_ids

    def eval(self, js):
        if evals.PROMPT_SELECTOR in js:
            return self._prompts.pop(0) if self._prompts else ""
        return True

    def call(self, method, params):
        if method == "Input.insertText":
            self._driven.append(self._task_ids[params["text"]])

    def close(self):
        pass


def _drive(tmp_path, monkeypatch, prompts=(), force=False):
    """Run `pc_evals.py drive` against a fake window; return the tasks it typed and recorded."""
    tasks = [
        {"id": f"t{i}", "prompt": f"prompt {i}", "folder": TASK, "max_minutes": 5}
        for i in (1, 2)
    ]
    (evals.bench_dir(tmp_path) / "prepared.json").write_text(
        json.dumps({"tasks": tasks}), encoding="utf-8"
    )
    driven, recorded = [], []
    prompts = list(prompts)
    task_ids = {t["prompt"]: t["id"] for t in tasks}
    cdp = SimpleNamespace(
        CLICK_JS="click(%s)",
        Page=lambda _port: _FakePage(prompts, driven, task_ids),
    )
    monkeypatch.setitem(sys.modules, "cdp", cdp)
    monkeypatch.setattr("time.sleep", lambda _s: None)
    monkeypatch.setattr(evals, "get", lambda _port, _path: {"answers": []})
    monkeypatch.setattr(evals, "approve", lambda _prompt, _folder: True)
    monkeypatch.setattr(evals, "cmd_record", lambda a: recorded.append(a.task))
    evals.cmd_drive(
        SimpleNamespace(run=tmp_path, cdp=9333, port=4200, force=force, evals_dir=None)
    )
    return driven, recorded


def test_benchmark_driver_skips_tasks_already_recorded(tmp_path, monkeypatch):
    (evals.bench_dir(tmp_path) / "t1.answer.md").write_text("done", encoding="utf-8")
    assert _drive(tmp_path, monkeypatch) == (["t2"], ["t2"])


def test_benchmark_driver_redoes_recorded_tasks_with_force(tmp_path, monkeypatch):
    (evals.bench_dir(tmp_path) / "t1.answer.md").write_text("done", encoding="utf-8")
    assert _drive(tmp_path, monkeypatch, force=True) == (["t1", "t2"], ["t1", "t2"])


def test_benchmark_driver_keeps_earlier_approvals_on_a_resumed_run(
    tmp_path, monkeypatch
):
    approvals = evals.bench_dir(tmp_path) / "approvals.json"
    earlier = {"task": "t1", "prompt": "Allow writing file?", "choice": "Allow once"}
    approvals.write_text(json.dumps([earlier]), encoding="utf-8")
    (evals.bench_dir(tmp_path) / "t1.answer.md").write_text("done", encoding="utf-8")

    _drive(tmp_path, monkeypatch, prompts=["Let GAIA use this folder?\n" + TASK])

    log = json.loads(approvals.read_text(encoding="utf-8"))
    assert log[0] == earlier
    assert [(e["task"], e["choice"]) for e in log[1:]] == [
        ("t2", "Allow for this chat")
    ]


@pytest.mark.parametrize(
    "argv, answer, says",
    [
        (["type", "textarea", "hi"], False, "disabled"),
        (["type", "textarea", "hi"], None, "Nothing matches"),
        (["click", "Send"], False, "disabled"),
        (["click", "Send"], None, "No button or link"),
    ],
)
def test_driver_refuses_what_a_person_could_not_do(monkeypatch, argv, answer, says):
    cdp = _load("cdp")
    sent = []
    page = SimpleNamespace(
        eval=lambda _js: answer, call=lambda *a: sent.append(a), close=lambda: None
    )
    monkeypatch.setattr(cdp, "Page", lambda _port: page)
    monkeypatch.setattr(sys, "argv", ["cdp.py", "--port", "1", *argv])
    monkeypatch.setattr(
        cdp.sys, "stdout", SimpleNamespace(reconfigure=lambda **_k: None)
    )
    with pytest.raises(SystemExit, match=says):
        cdp.main()
    assert sent == []
