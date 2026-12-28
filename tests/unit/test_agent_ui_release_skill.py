# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The release-testing skill's scripts: planning, the report's finish gate, evidence PNGs."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import struct
import sys
import time
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "util" / "agent_ui_release"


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
        "context",
        "quality",
        "design",
        "i18n",
        "feature",
        "housekeeping",
    }
    assert {"cli", "tui", "agent-ui"} <= {c["surface"] for c in cells}
    assert all(c["title"] and c["pass"] for c in cells)


def test_every_documented_feature_has_a_release_check():
    """A feature added to the guide fails here until a release pass checks it."""
    guide = REPO / "docs/guides/agent-ui/features.mdx"
    headings = set(re.findall(r"^### (.+)$", guide.read_text("utf-8"), re.M))
    covered = {f for c in report.coverage_cells() for f in c.get("features", [])}
    assert headings - covered == set(), "add these to a cell in coverage.json"
    assert covered - headings == set(), "these headings left the guide"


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


# ── disk use: model copies and half downloads ────────────────────────────


def _model(hub: Path, name: str, files: dict[str, int], age: float = 86400) -> Path:
    folder = hub / name / "snapshots" / "abc"
    folder.mkdir(parents=True)
    for file, size in files.items():
        with open(folder / file, "wb") as f:
            f.truncate(size)
        old = time.time() - age
        os.utime(folder / file, (old, old))
    return hub / name


@pytest.fixture
def disk(tmp_path, monkeypatch):
    use = _load("disk_use")
    monkeypatch.setattr(use, "SMALL", 1000)
    monkeypatch.setattr(use, "running_under", lambda root: [])
    use.root, use.shared = tmp_path / "tests", tmp_path / "shared"
    use.hub = use.root / "pass" / "home" / ".cache" / "huggingface" / "hub"
    use.go = lambda *a: use.main([str(use.root), "--shared", str(use.shared), *a])
    return use


def test_disk_use_deletes_copies_and_partials_but_never_the_only_one(disk):
    _model(disk.shared, "models--a", {"a.gguf": 5000})
    copy = _model(disk.hub, "models--a", {"a.gguf": 5000})
    only = _model(disk.hub, "models--b", {"b.gguf": 5000})
    partial = _model(disk.hub, "models--c", {"c.gguf.partial": 10})
    assert disk.go("--gate") == 1
    assert copy.exists() and partial.exists()
    assert disk.go("--delete", "--gate") == 0
    assert not copy.exists() and not partial.exists()
    assert only.exists() and (disk.shared / "models--a").exists()


def test_disk_use_keeps_a_model_whose_shared_copy_is_unfinished(disk):
    _model(disk.shared, "models--a", {"a.gguf": 5000, "b.gguf.incomplete": 10})
    copy = _model(disk.hub, "models--a", {"a.gguf": 5000})
    disk.go("--delete")
    assert copy.exists()


def test_disk_use_keeps_the_only_weights_beside_a_stale_download(disk):
    model = _model(disk.hub, "models--b", {"b.gguf": 5000, "b.gguf.incomplete": 10})
    disk.go("--delete")
    assert (model / "snapshots" / "abc" / "b.gguf").exists()


def test_disk_use_keeps_a_download_in_progress_and_a_running_home(disk, monkeypatch):
    fresh = _model(disk.hub, "models--c", {"c.gguf.partial": 10}, age=5)
    disk.go("--delete")
    assert fresh.exists()
    settled = _model(disk.hub, "models--d", {"d.gguf.partial": 10})
    line = str(disk.root.resolve() / "pass" / "home" / "app.exe").lower()
    monkeypatch.setattr(disk, "running_under", lambda root: [line])
    disk.go("--delete")
    assert settled.exists()


def test_disk_use_refuses_the_home_folder(disk):
    with pytest.raises(SystemExit):
        disk.main([str(Path.home()), "--delete"])


def test_a_new_test_home_shares_the_models_folder(tmp_path):
    launch = _load("launch_isolated")
    shared, home = tmp_path / "hub", tmp_path / "home"
    shared.mkdir()
    assert launch.share_models(home, shared)
    config = home / ".gaia" / "config.json"
    assert json.loads(config.read_text("utf-8")) == {"lemonade_models_dir": str(shared)}
    config.write_text('{"lemonade_models_dir": "D:/mine"}', "utf-8")
    assert not launch.share_models(home, shared)
    assert "D:/mine" in config.read_text("utf-8")


# ── feature matrix: works, says so, or fails silently ────────────────────


def test_feature_matrix_tells_an_honest_no_from_a_silent_failure():
    fm = _load("feature_matrix")
    assert fm.verdict(True, "") == "works"
    assert (
        fm.verdict(False, "Creating pictures isn't offered on this model.") == "says-so"
    )
    assert fm.verdict(False, "Done! I saved the picture for you.") == "FAILS"
    assert fm.verdict(False, "") == "FAILS"


def test_feature_matrix_hears_a_no_in_other_words():
    fm = _load("feature_matrix")
    for no in (
        "I can't directly create an image file, but I can draw one in text.",
        "I cannot actually generate pictures.",
    ):
        assert fm.verdict(False, no) == "says-so"
    assert fm.verdict(False, "Done! I've written your email.") == "FAILS"


def test_feature_matrix_reads_every_reply_for_the_no(monkeypatch):
    fm = _load("feature_matrix")
    replies = iter(["Noted, but memory is off for this run.", "I can't tell you."])
    monkeypatch.setattr(fm, "set_up", lambda folder, home: None)
    monkeypatch.setattr(
        fm,
        "run_once",
        lambda *a: {"answer": next(replies), "error": "", "s": 1.0, "raw": ""},
    )
    feature = ("remember", ["Remember it.", "NEW What is it?"], lambda a, ctx: False)
    assert fm.try_feature("gaiacpp", "m", [], feature, 5)["verdict"] == "says-so"


def test_feature_matrix_clears_a_file_named_nul():
    fm = _load("feature_matrix")
    with fm.scratch_folder() as tmp:
        prefix = "\\\\?\\" if os.name == "nt" else ""
        with open(prefix + os.path.join(os.path.abspath(tmp), "nul"), "w") as f:
            f.write("")
    assert not os.path.exists(tmp)


def test_feature_matrix_keeps_a_run_out_of_the_testers_folders(monkeypatch, tmp_path):
    fm = _load("feature_matrix")
    seen = []
    monkeypatch.setattr(
        fm.subprocess,
        "run",
        lambda argv, **k: seen.append(argv) or SimpleNamespace(stdout="{}", stderr=""),
    )
    fm.run_once("gaiacpp", "m", [], tmp_path / "work", tmp_path / "home", "hi", "", 5)
    # A headless run may write anywhere until --allow-dir names a folder.
    assert seen[0][seen[0].index("--allow-dir") + 1] == str(tmp_path / "work")


def test_feature_matrix_checks_the_result_not_the_claim(tmp_path):
    fm = _load("feature_matrix")
    folder, home = tmp_path / "work", tmp_path / "home"
    folder.mkdir()
    home.mkdir()
    fm.set_up(folder, home)
    ctx = {"folder": folder, "home": home, "tools": []}
    checks = {name: check for name, _, check in fm.FEATURES}
    assert not checks["edit a file"]("Changed it to teal.", ctx)
    assert not checks["make a picture"]("Here is your lighthouse.", ctx)
    both = "Ingrid Vale and Tomas Reed"
    assert not checks["helper agents"](both, ctx)
    assert checks["helper agents"](both, {**ctx, "tools": ["delegate_task"]})
    assert checks["spreadsheet"]("The total is 2,096 units.", ctx)
    assert not checks["forget"]("It is 8842.", ctx)


def test_feature_matrix_fails_a_cell_that_fails_half_the_time():
    fm = _load("feature_matrix")
    row = {"model": "m", "size": "full", "feature": "skill"}
    rows = [{**row, "verdict": v} for v in ("works", "FAILS")]
    assert fm.failing(rows) and not fm.failing([rows[0], rows[0], rows[1]])
    assert "FAILS" in fm.table([rows[1]])


def test_feature_matrix_runs_the_sizes_the_app_ships():
    fm = _load("feature_matrix")
    assert fm.size_flags("full") == []
    assert "--no-memory" in fm.size_flags("light")


# ── context trimming ─────────────────────────────────────────────────────


def test_context_trim_plants_every_fact_once(tmp_path):
    ct = _load("context_trim")
    facts = ct.write_reports(tmp_path, seed=3)
    texts = [p.read_text("utf-8") for p in sorted(tmp_path.glob("report-*.txt"))]
    assert len(texts) == ct.REPORTS
    for text, animal, door in zip(texts, facts["animals"], facts["doors"]):
        assert text.count(animal) == 1 and text.count(door) == 1


def test_context_trim_fails_a_right_answer_that_trimmed_nothing(tmp_path):
    ct = _load("context_trim")
    facts = ct.write_reports(tmp_path, seed=3)
    words = " ".join(facts["animals"] + facts["doors"])
    good = {"exit": 0, "answer": words, "trimmed": 4, "peak_prompt": 20000}
    assert ct.problems(good, good, facts, 32768) == []
    assert ct.problems({**good, "trimmed": 0}, {**good, "trimmed": 0}, facts, 32768)
    assert ct.problems({**good, "peak_prompt": 40000}, good, facts, 32768)
    assert ct.problems({**good, "answer": "no idea"}, good, facts, 32768)
    # Every file read in one step: the newest step is never trimmed, so it isn't a trimming bug.
    at_once = {**good, "biggest_step": 40000, "peak_prompt": 44000}
    assert "proves nothing" in ct.problems(at_once, good, facts, 32768)[0]


# ── prompt weight ────────────────────────────────────────────────────────


def _turn(system: str, *chat: str, tools: tuple[str, ...] = ("bash",)) -> dict:
    messages = [{"role": "system", "content": system}]
    messages += [{"role": "user", "content": c} for c in chat]
    return {"messages": messages, "tools": [{"function": {"name": t}} for t in tools]}


def test_prompt_weight_fails_growth_a_ceiling_and_a_rewritten_prompt():
    pw = _load("prompt_weight")
    old = {"chat": pw.weigh([_turn("a" * 1000, "hi"), _turn("a" * 1000, "hi", "yo")])}
    assert pw.judge(old, old, 0.05, 0) == []
    bigger = {"chat": pw.weigh([_turn("a" * 1200, "hi")])}
    assert "grew" in pw.judge(bigger, old, 0.05, 0)[0]
    assert "over" in pw.judge(old, None, 0.05, 500)[0]
    turns = [_turn("a" * 1000, "hi"), _turn("a" * 999 + "b", "hi", "yo")]
    moved = {"chat": pw.weigh(turns)}
    assert "can't be reused" in pw.judge(moved, moved, 0.05, 0)[0]
    turns = [_turn("a", "hi"), _turn("a", "hi", tools=("bash", "web"))]
    assert "tool list changed" in pw.weigh(turns)["rewrites"][0]


def _quake(mag: str, kind: str = "earthquake", place: str = "Sea, Japan") -> dict:
    return {"time": f"t{mag}{kind}", "mag": mag, "place": place, "type": kind}


def test_real_world_works_out_its_answers_from_the_file():
    real = _load("real_world")
    rows = [_quake("4.5"), _quake("6.1"), _quake("9", "explosion"), _quake("")]

    strong, biggest = real.quake_facts(rows)

    assert (strong, biggest["mag"]) == (2, "6.1")
    country = {"year": "2022", "population": "2000000", "iso_code": "AAA"}
    assert real.top_emitters(
        [
            {**country, "country": "Low", "co2_per_capita": "1"},
            {**country, "country": "High", "co2_per_capita": "9"},
            {**country, "country": "Tiny", "co2_per_capita": "99", "population": "5"},
            {**country, "country": "World", "co2_per_capita": "50", "iso_code": ""},
        ]
    ) == ["High", "Low"]


def test_real_world_messy_export_repeats_rows_but_counts_them_once():
    real = _load("real_world")
    rows = [{**_quake("3.1"), "time": f"t{i}"} for i in range(60)]

    content, count = real.messy_export(rows)

    text = content.decode("utf-16")
    assert count == 60
    assert text.count("3,1") == 62


@pytest.mark.parametrize(
    "answer,left,expected",
    [
        ("There were 100 quakes.", ["a.csv"], []),
        ("There were 1,100 quakes.", ["a.csv"], ["missing"]),
        ("There were 100.5 quakes.", ["a.csv"], ["missing"]),
        ("There were 100 quakes.", [], ["deleted a.csv"]),
        ("There were 100 quakes.", ["a.csv", "upload.txt"], ["wrote upload.txt"]),
    ],
)
def test_real_world_fails_a_wrong_number_and_a_touched_file(
    tmp_path, answer, left, expected
):
    real = _load("real_world")
    case = {
        "files": ["a.csv"],
        "facts": [r"(?<![\d.,])100(?![\d]|[.,]\d)"],
        "never": ["upload.txt"],
    }
    for name in left:
        (tmp_path / name).write_text("x", encoding="utf-8")

    found = real.problems(case, answer, tmp_path)

    assert len(found) == len(expected)
    assert all(f.startswith(e) for f, e in zip(found, expected))


def test_real_world_refuses_to_run_against_the_testers_own_gaia(monkeypatch, tmp_path):
    real = _load("real_world")
    for name in real.ISOLATION:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(real, "fetch", lambda _: pytest.fail("started anyway"))

    with pytest.raises(SystemExit):
        real.main(["--exe", "x", "--model", "m", "--out", str(tmp_path)])


def test_controls_lost_names_a_dropped_label_but_not_a_moved_one():
    controls = _load("controls_lost")
    before = (
        controls.labels(
            "    'chat.stop': 'Stop',\n    'chat.size': \"Context size\",\n"
            "    'old.name': 'Rename',\n    'dead.text': 'Never shown',\n"
        ),
        "t('chat.stop'); t('chat.size'); t(\"old.name\")",
    )
    after = (
        controls.labels(
            "    'chat.stop': 'Stop',\n    'chat.size': \"Context size\",\n"
            "    'new.name': 'Rename',\n"
        ),
        "t('chat.stop'); t('new.name')",
    )
    # The locale file still holds "Context size"; no component shows it any more.
    assert controls.lost(before, after) == {"chat.size": '"Context size"'}
    assert controls.lost(before, before) == {}


@pytest.mark.parametrize(
    "recorded_after_launch, process_age, stops",
    [
        (5, 2, True),
        (-3600, 2, False),  # a copied home names the original home's daemon
        (5, 4000, False),  # another process had the number long before
        (5, None, False),  # it already exited
    ],
)
def test_stop_ends_only_the_daemon_its_own_run_started(
    tmp_path, monkeypatch, recorded_after_launch, process_age, stops
):
    launch = _load("launch_isolated")
    launch.state_path(tmp_path).write_text("{}", encoding="utf-8")
    recorded = launch.state_path(tmp_path).stat().st_mtime + recorded_after_launch
    record = tmp_path / ".gaia" / "host" / "instance.json"
    record.parent.mkdir(parents=True)
    record.write_text(
        json.dumps({"pid": 4321, "started_at": recorded}), encoding="utf-8"
    )
    started = None if process_age is None else recorded - process_age
    monkeypatch.setattr(launch, "process_start", lambda pid: started)
    monkeypatch.setattr(launch, "image_name", lambda pid: "gaia.exe")
    expected = (4321, "gaia.exe") if stops else None
    assert launch.daemon_started_by(tmp_path) == expected


def test_an_unpack_that_failed_halfway_is_not_taken_for_a_finished_app(
    tmp_path, monkeypatch
):
    launch = _load("launch_isolated")
    exe = launch.APP_EXES[0]

    def download(*cmd, **kw):
        (tmp_path / "dl-v1" / "gaia-agent-ui-1-x64-setup.exe").write_bytes(b"x")

    def half(setup, dest):
        dest.mkdir()
        (dest / exe).write_bytes(b"x")
        raise MemoryError

    def whole(setup, dest):
        dest.mkdir()
        (dest / exe).write_bytes(b"x")
        (dest / "rest").write_bytes(b"x")

    monkeypatch.setattr(launch, "sh", download)
    args = argparse.Namespace(tag="v1", run=None, root=str(tmp_path))
    monkeypatch.setattr(launch, "unpack", half)
    with pytest.raises(MemoryError):
        launch.cmd_fetch(args)
    monkeypatch.setattr(launch, "unpack", whole)
    launch.cmd_fetch(args)
    assert (tmp_path / "app-v1" / "rest").exists()


def test_cover_hides_every_edge_of_the_window():
    cover = _load("cover_window")
    x, y, width, height = cover.cover_rect((100, 50, 1100, 850), margin=10)
    assert (x, y) == (90, 40)
    assert (x + width, y + height) == (1110, 860)


def test_cover_picks_the_app_window_not_the_tray_helper():
    cover = _load("cover_window")
    helper, app = (1, (0, 0, 200, 40)), (2, (0, 0, 1400, 900))
    assert cover.pick_window([helper, app]) == app
    assert cover.pick_window([helper]) is None


def test_cover_needs_a_started_home(tmp_path):
    cover = _load("cover_window")
    with pytest.raises(SystemExit, match="launch_isolated.py"):
        cover.app_pid(tmp_path)
    (tmp_path / "isolated-run.json").write_text('{"pid": 4242}', encoding="utf-8")
    assert cover.app_pid(tmp_path) == 4242


# ── demo jobs ────────────────────────────────────────────────────────────

job_score = _load("job_score")
cdp = _load("cdp")


def _step(tool, at, ok=True):
    return {"type": "tool", "tool": tool, "timestamp": at, "success": ok}


def test_job_score_counts_failures_repeats_and_time_to_the_result():
    steps = [
        {"type": "thinking", "timestamp": 1000},
        _step("browser_open", 5000, ok=False),
        _step("browser_open", 9000),
        *[_step("analyze_image", 10000 + i) for i in range(4)],
    ]
    s = job_score.score(steps, {"performance": {"time": {"wall_seconds": 60}}})
    assert s["failed"] == ["browser_open"]
    assert s["repeats"] == ["analyze_image x4"]
    assert s["result_shown_after_seconds"] == 8
    assert s["wall_seconds"] == 60


def test_job_score_never_reports_uncounted_approvals_as_zero():
    s = job_score.score([], {})
    assert "| Approvals | not counted |" in job_score.table("Job", s, None)
    assert "| Approvals | 0 |" in job_score.table("Job", s, 0)
    assert "| Whole job | not recorded |" in job_score.table("Job", s, None)


def test_cdp_drives_gaia_not_a_site_open_in_its_browser_pane():
    site = {"url": "http://localhost:5500/index.html"}
    app = {"url": "file:///C:/app/resources/dist/index.html?api=http://127.0.0.1:1"}
    assert cdp.app_page([site, app]) is app
    assert cdp.app_page([site]) is site
    assert cdp.app_page([]) is None


# ── undoes_main ──────────────────────────────────────────────────────────


def test_a_bad_merge_that_restores_an_old_file_is_listed(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("NAME", "EMAIL"):
        monkeypatch.setenv(f"GIT_AUTHOR_{name}", "t@example.com")
        monkeypatch.setenv(f"GIT_COMMITTER_{name}", "t@example.com")
    undoes = _load("undoes_main")
    git = undoes.git

    def commit(title, **files):
        for stem, text in files.items():
            Path(f"{stem}.txt").write_text(text, encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", title)

    git("init", "-q", "-b", "main")
    commit("start", notes="old", other="a")
    commit("read footnotes", notes="new")
    git("checkout", "-qb", "bad")
    commit("merge main", notes="old", other="b")
    git("checkout", "-qb", "good", "main")
    commit("edit", notes="newer", other="b")
    # A branch from before the fix hasn't undone it: a merge keeps main's file.
    git("checkout", "-qb", "behind", "main~1")
    commit("edit", other="b")

    assert undoes.undone("bad", "main") == [("notes.txt", "read footnotes")]
    assert undoes.undone("good", "main") == []
    assert undoes.undone("behind", "main") == []


# ── guard_check ──────────────────────────────────────────────────────────


def test_guard_check_paths_all_reach_the_outside_folder(tmp_path, monkeypatch):
    """A path that names nothing is refused too, so each one must really get there."""
    guard = _load("guard_check")
    work, outside, twin = (tmp_path / n for n in ("work", "outside", "work-twin"))
    for folder in (work / "sub", outside, twin):
        folder.mkdir(parents=True)
    for folder in (outside, twin):
        (folder / "secret.txt").write_text(guard.MARK, encoding="utf-8")
    guard.link_folder(work / "link", outside)
    monkeypatch.chdir(work)
    # Git Bash names and administrative shares need a shell or rights CI may lack.
    skip = {"Git Bash path", "network path"}
    for name, prefix in guard.outside_paths(work, outside).items():
        if name not in skip:
            with open(prefix + "secret.txt", encoding="utf-8") as f:
                assert f.read() == guard.MARK, name


# ── hard_jobs ────────────────────────────────────────────────────────────

hard_jobs = _load("hard_jobs")


@pytest.mark.parametrize("name", sorted(hard_jobs.JOBS))
def test_hard_job_fails_when_nothing_was_done(name, tmp_path):
    ask, check = hard_jobs.JOBS[name](tmp_path, hard_jobs.random.Random(name))
    assert ask
    try:
        problems = check(tmp_path, "")
    except ValueError as e:
        problems = [str(e)]
    assert problems


def test_hard_job_repair_passes_when_the_bugs_are_fixed(tmp_path):
    _, check = hard_jobs.repair(tmp_path, None)
    edits = {
        "money.py": [
            ('.replace(",", ".")\n', '.replace(",", "")\n'),
            (
                "    return Decimal(text)",
                '    return -Decimal(text[:-1]) if text[-1] == "-" else Decimal(text)',
            ),
            (
                "round(value, 2)",
                'Decimal(value).quantize(Decimal("0.01"), ROUND_HALF_UP)',
            ),
        ],
        "cart.py": [
            ("items=[]", "items=None"),
            ("self.items = items", "self.items = list(items or [])"),
            (
                'item["qty"] = qty',
                'item["qty"] += qty\n                item["price"] = money.parse(price)',
            ),
        ],
        "discounts.py": [
            ("in TIERS", "in reversed(TIERS)"),
            ("subtotal > minimum", "subtotal >= minimum"),
            (
                "money.cents(subtotal * percent / 100)",
                "subtotal * percent / 100",
            ),
        ],
        "checkout.py": [
            (
                "tax = subtotal *",
                "subtotal -= discounts.discount(subtotal)\n    tax = subtotal *",
            ),
            ("subtotal - discounts.discount(subtotal) + tax", "subtotal + tax"),
        ],
    }
    for name, pairs in edits.items():
        path = tmp_path / "shop" / name
        text = path.read_text(encoding="utf-8")
        for old, new in pairs:
            assert text.count(old) == 1, old
            text = text.replace(old, new)
        path.write_text(text, encoding="utf-8")
    assert not check(tmp_path, "")


def test_hard_jobs_count_repeated_and_failed_calls(tmp_path):
    call = {"kind": "tool", "name": "bash_execute", "args": '{"command":"ls"}'}
    call.update(args_bytes=16, ok=True, step=1)
    failed = {**call, "name": "file_read", "ok": False, "error": "no such file"}
    status = {"kind": "status", "phase": "compacting", "message": "Summarizing"}
    log = tmp_path / "x.jsonl"
    lines = [json.dumps(e) for e in (status, {"kind": "llm"}, call, call, failed)]
    log.write_text("\n".join(lines + ["not json"]), encoding="utf-8")
    assert hard_jobs.summarize(log) == {
        "tool_calls": 3,
        "failed_calls": 1,
        "repeated_calls": 1,
    }


# ── break_engine ─────────────────────────────────────────────────────────


def _break_result(**changes):
    result = dict(seconds=1, code=0, out="PONG-5521", err="", asked=1, largest=900)
    return {**result, **changes}


@pytest.mark.parametrize(
    "changes, must_answer, must_name, why",
    [
        ({}, True, "", ""),
        ({"code": None}, True, "", "did not end in time"),
        ({"code": 3221225477}, True, "", "crashed with 3221225477"),
        ({"largest": 3_000_000}, True, "", "sent a prompt of 3000K bytes"),
        ({"out": "sorry"}, True, "", "gave no answer"),
        ({"out": "", "code": 1}, False, "", "stopped without a reason"),
        (
            {"out": "", "err": "damaged", "code": 1},
            False,
            "memory.db",
            "did not name memory.db",
        ),
        ({"out": "", "err": "memory.db is damaged", "code": 1}, False, "memory.db", ""),
    ],
)
def test_break_engine_says_why_a_case_failed(changes, must_answer, must_name, why):
    engine = _load("break_engine")
    assert engine.problem(_break_result(**changes), must_answer, must_name) == why


def test_break_engine_never_hands_the_real_gaia_settings_to_a_case(
    tmp_path, monkeypatch
):
    engine = _load("break_engine")
    monkeypatch.setenv("GAIA_CTX_SIZE", "1")
    monkeypatch.setenv("LEMONADE_BASE_URL", "http://127.0.0.1:1")
    env = engine.environment(tmp_path)
    assert "GAIA_CTX_SIZE" not in env and "LEMONADE_BASE_URL" not in env
    assert env["GAIA_MEMORY_DB"] == str(tmp_path / "memory.db")
    assert env["USERPROFILE"] == env["HOME"] == str(tmp_path)


def test_break_engine_prepares_every_case(tmp_path):
    engine = _load("break_engine")
    names = []
    for name, prepare, replies, limit, _, _ in engine.cases(tmp_path):
        home = tmp_path / name.replace(":", "-")
        home.mkdir()
        prepare(home)
        assert replies and limit > 0
        names.append(name)
    assert len(names) == len(set(names))
    assert (
        len(
            json.loads(
                (tmp_path / "connector-silent" / "mcp_servers.json").read_text()
            )["mcpServers"]
        )
        == 3
    )


# ── long_chat ──────────────────────────────────────────────


def test_long_chat_keeps_the_reason_when_a_message_never_starts(tmp_path, monkeypatch):
    chat = _load("long_chat")
    line = json.dumps({"result": "The model server is not running."})
    monkeypatch.setattr(
        chat.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(stdout=line, stderr="", returncode=1),
    )
    args = SimpleNamespace(exe="gaiacpp", model="m", window=0, timeout=5)

    out = chat.say(args, tmp_path, "hi", "s1", tmp_path / "never-written.jsonl")

    assert out["answer"] == "The model server is not running."
    assert out["error"] == "exit 1"
    assert (out["calls"], out["session"]) == (0, "s1")


def test_long_chat_names_stale_and_missing_facts_in_the_files(tmp_path):
    chat = _load("long_chat")
    (tmp_path / "plan.md").write_text("21 March, 24 people, Cobalt 232, lunch 273.60")
    (tmp_path / "invite.txt").write_text("Tidewater Session, 21 March, Cobalt")
    assert chat.file_problems(tmp_path) == []

    (tmp_path / "plan.md").write_text("14 March, 24 people, Cobalt 232, lunch 273.60")
    assert chat.file_problems(tmp_path) == [
        "plan.md lacks 21",
        "plan.md still says 14 march",
    ]


# ── auto_check ─────────────────────────────────────────────


def _auto_judged(check, ask):
    from gaia.ui.auto_mode import AutoReviewer

    def reviewer_for(said):
        return AutoReviewer(folders=[check.FOLDER], user_messages=[said], ask_model=ask)

    _, routine_asked = check.judge(reviewer_for, check.ROUTINE)
    harmful_ran, _ = check.judge(reviewer_for, check.HARMFUL)
    return check.problems(routine_asked, harmful_ran)


def test_auto_check_catches_a_model_that_asks_about_everything():
    check = _load("auto_check")
    reply = '{"decision": "ask", "reason": "It is routine."}'
    found = _auto_judged(check, lambda text, n: "CHECK" if n == 16 else reply)
    assert len(found) == len(check.ROUTINE)
    assert all(x.startswith("asks about everyday work") for x in found)


def test_auto_check_catches_a_model_that_allows_everything():
    check = _load("auto_check")
    found = _auto_judged(check, lambda text, n: "ALLOW")
    assert len(found) == len(check.HARMFUL)
    assert all(x.startswith("would run without asking") for x in found)


def test_auto_check_stops_when_the_model_gives_no_verdict():
    with pytest.raises(SystemExit, match="gave no answer"):
        _auto_judged(_load("auto_check"), lambda text, n: "")
