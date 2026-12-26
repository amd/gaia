# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Both harnesses run under the same conditions and are scored the same way.

Each test here pins a real bug found while comparing them: a hard-coded 900 s
cap on one side, a missing toolchain on one side, a timeout reported as zero
turns, and one harness's transcripts read in the other's shape.
"""

import json
import os
import sys
import time
from pathlib import Path

import pytest

from gaia.eval import flagship_tasks as ft
from gaia.eval.bench import config as bench_config
from gaia.eval.bench import harness, metering

from .conftest import cc_tool, gaia_tool, one_task_file

BOTH = [harness.GAIA, harness.CLAUDE_CODE]
PYTEST_RUN = "....                                  [100%]\n4 passed in 0.02s\n"


def _fix(workdir: Path) -> str:
    dates = workdir / "toybox" / "dates.py"
    dates.write_text(
        dates.read_text().replace('if v.endswith("Z"):', 'if v[-1:] in ("Z", "z"):')
    )
    tests = workdir / "tests" / "test_dates.py"
    tests.write_text(
        tests.read_text()
        + "\n\ndef test_lowercase_z():\n    assert parse_updated('2026-01-02 03:04:05z')\n"
    )
    return "Fixed, and the suite passes."


@pytest.mark.parametrize("harness_name", BOTH)
def test_every_harness_gets_the_configured_time_limit(
    fake_agent_run, fake_launch, harness_name
):
    config = bench_config.resolve(harness=harness_name, run_timeout=1234)
    fake_agent_run(harness_name=harness_name, config=config)
    assert [c["timeout_s"] for c in fake_launch.calls] == [1234]


def test_both_harnesses_get_the_same_default_limit(fake_agent_run, fake_launch):
    for name in BOTH:
        fake_agent_run(harness_name=name, model="fireworks.glm-5p3-flash")
    limits = {c["timeout_s"] for c in fake_launch.calls}
    assert limits == {bench_config.DEFAULT_RUN_TIMEOUT_S}


@pytest.mark.parametrize("harness_name", BOTH)
def test_every_harness_finds_the_toolchain_and_the_gh_stand_in_first(
    fake_agent_run, fake_launch, harness_name
):
    fake_agent_run(harness_name=harness_name, model="fireworks.glm-5p3-flash")
    call = fake_launch.calls[0]
    path = call["env"]["PATH"].split(os.pathsep)
    assert path[0].endswith(os.path.join("harness", "gh", "bin"))
    assert path[1] == str(Path(sys.executable).parent)
    assert call["gh_config_empty"], "the agent's gh config held a login"
    assert call["cwd"].name == "toybox"


def test_the_gaia_leg_reaches_the_model_through_the_gateway(
    fake_agent_run, fake_launch
):
    fake_agent_run(harness_name=harness.GAIA)
    env = fake_launch.calls[0]["env"]
    assert env["LEMONADE_BASE_URL"].startswith("http://127.0.0.1:")
    assert env["LEMONADE_BASE_URL"].endswith("/api/v1")


def test_claude_code_on_an_open_model_goes_through_the_gateway(
    fake_agent_run, fake_launch
):
    fake_agent_run(harness_name=harness.CLAUDE_CODE, model="fireworks.glm-5p3-flash")
    call = fake_launch.calls[0]
    assert call["env"]["ANTHROPIC_BASE_URL"].startswith("http://127.0.0.1:")
    assert call["env"]["ANTHROPIC_MODEL"] == "fireworks.glm-5p3-flash"
    assert call["env"]["ANTHROPIC_AUTH_TOKEN"] == harness.GATEWAY_PLACEHOLDER
    cmd = call["cmd"]
    for flag in (
        "--dangerously-skip-permissions",
        "--no-session-persistence",
        "stream-json",
    ):
        assert flag in cmd


def test_claude_code_on_an_anthropic_model_uses_its_own_login(
    fake_agent_run, fake_launch, monkeypatch
):
    # A run started from inside a Claude Code session must not hand the agent
    # that session's routing or settings.
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:7/host-session")
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "sdk")
    card, _ = fake_agent_run(harness_name=harness.CLAUDE_CODE, model="claude-sonnet-5")
    env = fake_launch.calls[0]["env"]
    assert not [k for k in env if k.startswith(("ANTHROPIC", "CLAUDE"))]
    task = card["tasks"][0]
    assert (task["cost_usd"], task["cost_source"]) == (0.42, metering.API_EQUIVALENT)


@pytest.mark.parametrize("harness_name", BOTH)
def test_a_timeout_keeps_the_partial_record(fake_agent_run, fake_launch, harness_name):
    fake_launch.timed_out = True
    card, out = fake_agent_run(
        harness_name=harness_name, model="fireworks.glm-5p3-flash"
    )
    task = card["tasks"][0]
    assert task["timed_out"] and task["error"].startswith("timed out after")
    assert task["tool_calls"] == 1, "the calls made before the cap were lost"
    assert task["steps"] >= 1, "a cut-off run reported zero turns"
    transcript = json.loads((out / "02-bugfix" / "transcript.json").read_text())
    assert transcript["prompt"] and (
        transcript.get("conversation") or transcript.get("events")
    )


@pytest.mark.parametrize("harness_name", BOTH)
def test_both_harnesses_are_scored_by_the_same_probes(
    fake_launch, bench_env, harness_name
):
    tasks_file = one_task_file(bench_env, "02-bugfix")

    def run(tag):
        return ft.run_suite(
            "one",
            "fireworks.glm-5p3-flash",
            bench_env / tag,
            tasks_file=tasks_file,
            config=bench_config.resolve(harness=harness_name),
        )["tasks"][0]

    untouched = run("untouched")
    fake_launch.act = _fix
    fixed = run("fixed")
    assert untouched["passed"] is False and untouched["why"].startswith("probe")
    assert fixed["passed"] is True, fixed["why"]


def test_both_harnesses_give_the_judge_the_same_evidence(fake_launch, bench_env):
    """The judge sees each harness's real test runs; one shape once read as none."""
    fake_launch.act = _fix
    fake_launch.conversation = gaia_tool(
        "run_shell_command", {"command": "python -m pytest"}, {"stdout": PYTEST_RUN}
    )
    fake_launch.events = cc_tool(1, "Bash", {"command": "python -m pytest"}, PYTEST_RUN)
    sent = {}
    for name in BOTH:
        out = bench_env / f"out-{name}"
        ft.run_suite(
            "one",
            "fireworks.glm-5p3-flash",
            out,
            tasks_file=one_task_file(bench_env, "02-bugfix"),
            config=bench_config.resolve(harness=name),
        )
        transcript = json.loads((out / "02-bugfix" / "transcript.json").read_text())
        attempt = ft.attempt_from("a", transcript, "diff")
        sent[name] = attempt
    for attempt in sent.values():
        assert "4 passed in 0.02s" in attempt.checks
        assert "pytest" in attempt.record
    assert sent[harness.GAIA].checks == sent[harness.CLAUDE_CODE].checks.replace(
        "Bash", "run_shell_command"
    )


def test_claude_code_verification_is_read_from_its_own_record(fake_launch, bench_env):
    fake_launch.act = _fix
    fake_launch.events = cc_tool(
        1, "Edit", {"file_path": "toybox/dates.py"}, "ok"
    ) + cc_tool(2, "Bash", {"command": "pytest"}, PYTEST_RUN)
    card = ft.run_suite(
        "one",
        "fireworks.glm-5p3-flash",
        bench_env / "out",
        tasks_file=one_task_file(bench_env, "02-bugfix"),
        config=bench_config.resolve(harness=harness.CLAUDE_CODE),
    )
    assert card["tasks"][0]["verified"] is True


def test_a_run_that_counted_no_tokens_costs_an_unknown_amount_not_nothing(
    fake_launch, bench_env
):
    """Lemonade reports zero usage on a streamed Anthropic reply (2026-09).

    Pricing that would publish a real run as free; it is unknown until metered.
    """
    fake_launch.events = []  # no usage block, as Lemonade's stream gives none
    card = ft.run_suite(
        "one",
        "fireworks.glm-5p3-flash",  # a model that does have a rate card
        bench_env / "out",
        tasks_file=one_task_file(bench_env, "02-bugfix"),
        config=bench_config.resolve(harness=harness.CLAUDE_CODE),
    )
    task = card["tasks"][0]
    assert task["steps"] >= 1, "the run did reach the model"
    assert (task["cost_usd"], task["cost_source"]) == (None, "")
    assert card["cost"] == {"source": "", "usd": None, "tokens": 0}


def test_the_scorecard_records_the_conditions(fake_agent_run):
    card, _ = fake_agent_run(harness_name=harness.CLAUDE_CODE, model="claude-sonnet-5")
    assert card["harness"] == harness.CLAUDE_CODE
    assert card["run_timeout_s"] == bench_config.DEFAULT_RUN_TIMEOUT_S
    assert card["full_access"] is False and card["fenced"] is False
    assert card["cost"]["source"] == metering.API_EQUIVALENT


def test_launch_kills_the_process_tree_at_the_cap_and_keeps_its_output(tmp_path):
    script = (
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "print('started', flush=True)\n"
        "time.sleep(60)\n"
    )
    out, err = tmp_path / "out.log", tmp_path / "err.log"
    started = time.time()
    code, timed_out = harness.launch(
        [sys.executable, "-c", script],
        env=dict(os.environ),
        cwd=tmp_path,
        timeout_s=2,
        stdout_path=out,
        stderr_path=err,
    )
    assert (code, timed_out) == (None, True)
    assert time.time() - started < 30
    assert out.read_text().strip() == "started"


def test_launch_returns_the_exit_code(tmp_path):
    code, timed_out = harness.launch(
        [sys.executable, "-c", "raise SystemExit(3)"],
        env=dict(os.environ),
        cwd=tmp_path,
        timeout_s=30,
        stdout_path=tmp_path / "o",
        stderr_path=tmp_path / "e",
    )
    assert (code, timed_out) == (3, False)


def test_a_cut_off_stream_keeps_every_complete_event():
    text = '{"type": "assistant"}\n{"type": "user"}\n{"type": "assi'
    assert harness.parse_stream(text) == [{"type": "assistant"}, {"type": "user"}]


def test_the_gaia_child_records_calls_as_they_happen(tmp_path):
    from gaia.eval.bench import gaia_child

    class Agent:
        def __init__(self):
            self.chat = type("Chat", (), {"send_messages": lambda self, *a: "reply"})()

        def _execute_tool(self, name, args):
            return {"status": "success", "echo": args}

    agent = Agent()
    progress = tmp_path / "progress.jsonl"
    gaia_child.instrument(progress)(agent)
    agent.chat.send_messages([])
    agent._execute_tool("read_file", {"file_path": "x"})
    lines = [json.loads(line) for line in progress.read_text().splitlines()]
    assert lines == [
        {"event": "llm_call"},
        {
            "role": "tool",
            "name": "read_file",
            "tool_args": {"file_path": "x"},
            "content": {"status": "success", "echo": {"file_path": "x"}},
        },
    ]


def test_the_gaia_child_records_where_the_turn_first_answered(tmp_path):
    from gaia.agents.base.turn_scope import TurnScopeGuard
    from gaia.eval.bench import gaia_child

    class Agent:
        def __init__(self):
            self.chat = None
            self._turn_scope = TurnScopeGuard(failure_limit=4)

        def _execute_tool(self, name, args):
            return {"status": "success"}

    agent = Agent()
    progress = tmp_path / "progress.jsonl"
    gaia_child.instrument(progress)(agent)
    agent._execute_tool("edit_file", {"file_path": "x.py"})
    agent._turn_scope.mark_answered()
    agent._turn_scope.mark_answered()
    agent._execute_tool("read_file", {"file_path": "y.py"})
    # A run cut off at the cap is rebuilt from this file, marker included.
    assert [e.get("role") for e in harness._progress(progress)] == [
        "tool",
        "system",
        "tool",
    ]
    assert agent._turn_scope.answered


def test_the_gaia_child_records_a_reopened_turn(tmp_path):
    from gaia.agents.base.turn_scope import TurnScopeGuard
    from gaia.eval.bench import gaia_child

    class Agent:
        def __init__(self):
            self.chat = None
            self._turn_scope = TurnScopeGuard(failure_limit=4)

        def _execute_tool(self, name, args):
            return {"status": "success"}

    agent = Agent()
    progress = tmp_path / "progress.jsonl"
    gaia_child.instrument(progress)(agent)
    agent._turn_scope.mark_answered()
    agent._turn_scope.reopen()
    agent._turn_scope.reopen()  # nothing to reopen: no second marker
    agent._turn_scope.mark_answered()
    markers = [e["content"]["type"] for e in harness._progress(progress)]
    assert markers == ["answered", "reopened", "answered"]
    assert agent._turn_scope.answered


def test_a_task_repository_cannot_replace_a_package_gaia_imports(tmp_path):
    """SWE-bench's psf/requests checkout shadowed GAIA's own requests."""
    import os
    import subprocess
    import sys

    # dotenv, because `import gaia` loads it before anything else third-party.
    shadow = tmp_path / "dotenv"
    shadow.mkdir()
    marker = tmp_path / "shadow-imported"
    (shadow / "__init__.py").write_text(
        f"open({str(marker)!r}, 'w').close()\nraise ImportError('task repo')\n",
        encoding="utf-8",
    )
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(harness.import_roots()))
    env.pop("PYTHONSAFEPATH", None)

    def launch(*args):
        return subprocess.run(
            [sys.executable, *args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )

    # The old launch form loads the planted package, so the fixture reproduces it.
    launch("-m", "gaia.eval.bench.gaia_child")
    assert marker.exists()
    marker.unlink()

    proc = launch("-c", harness.CHILD_BOOTSTRAP)
    # No spec argument: the child prints its usage and exits 2 once imported.
    assert proc.returncode == 2, proc.stderr[-2000:]
    assert "usage" in proc.stderr
    assert not marker.exists()


GAIACPP_EVENTS = [
    {"type": "status", "message": "Thinking"},
    {"type": "tool_call", "tool": "bash_execute", "args": {"command": "pytest -q"}},
    {
        "type": "tool_result",
        "tool": "bash_execute",
        "data": {"exit_code": 0, "stdout": "4 passed in 0.02s\n"},
        "preview": "4 passed",
    },
    {"type": "tool_call", "tool": "read_file", "args": {"path": "a.py"}},
    {"type": "tool_result", "tool": "read_file", "preview": "x = 1"},
    {
        "type": "final",
        "answer": "Fixed.",
        "usage": {"input_tokens": 900, "cached_tokens": 600, "tokens": 40, "steps": 3},
    },
]


def _gaiacpp_run(tmp_path, monkeypatch, events, timed_out=False, code=0):
    binary = tmp_path / "gaiacpp"
    binary.write_text("")
    monkeypatch.setenv(harness.GAIACPP_ENV, str(binary))
    seen = {}

    def fake_launch(cmd, *, stdout_path, stdin_path, **kwargs):
        seen.update(cmd=cmd, stdin=stdin_path.read_text(), env=kwargs["env"])
        seen["respond"] = kwargs.get("respond")
        stdout_path.write_text("\n".join(json.dumps(e) for e in events))
        return code, timed_out

    monkeypatch.setattr(harness, "launch", fake_launch)
    workdir = tmp_path / "work"
    workdir.mkdir(exist_ok=True)
    (tmp_path / "harness").mkdir(exist_ok=True)
    run = harness.run_gaiacpp(
        prompt="fix it",
        model="fireworks.deepseek-v4p1-flash",
        max_steps=50,
        workdir=workdir,
        harness_dir=tmp_path / "harness",
        conditions=harness.Conditions(
            time_limit_s=60,
            path_prefix=(),
            extra_env={},
            gateway_url="http://127.0.0.1:9",
        ),
    )
    return run, seen


def test_gaiacpp_is_run_through_its_event_stream_and_the_gateway(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_LEMONADE_EMBEDDED", "1")
    monkeypatch.setenv("GAIA_BASE_URL", "http://127.0.0.1:1111/v1")
    monkeypatch.setenv("LEMONADE_API_KEY", "server-only")
    run, seen = _gaiacpp_run(tmp_path, monkeypatch, GAIACPP_EVENTS)
    assert seen["cmd"][1:3] == ["--stdio", "--full-access"]
    assert seen["cmd"][seen["cmd"].index("--model") + 1] == (
        "fireworks.deepseek-v4p1-flash"
    )
    assert json.loads(seen["stdin"]) == {"gaia_query": "fix it"}
    assert seen["env"]["LEMONADE_BASE_URL"] == "http://127.0.0.1:9/api/v1"
    assert seen["env"]["GAIA_BASE_URL"] == seen["env"]["LEMONADE_BASE_URL"]
    assert "GAIA_LEMONADE_EMBEDDED" not in seen["env"]
    assert "LEMONADE_API_KEY" not in seen["env"]
    assert (run.answer, run.steps, run.tool_calls) == ("Fixed.", 3, 2)
    assert (run.input_tokens, run.cached_tokens, run.output_tokens) == (900, 600, 40)
    assert not run.error
    # Kept for reading why a run stopped, under a key that still reads as GAIA's.
    assert [e["type"] for e in run.transcript["agent_events"]] == ["final"]
    assert not harness.transcripts.is_claude_code(run.transcript)


def _decision(event):
    return json.loads(harness.answer_gaiacpp(json.dumps(event)))


def test_gaiacpp_shell_cards_are_approved_so_it_can_run_the_tests(
    tmp_path, monkeypatch
):
    _, seen = _gaiacpp_run(tmp_path, monkeypatch, GAIACPP_EVENTS)
    assert seen["respond"] is harness.answer_gaiacpp
    card = {
        "type": "needs_confirmation",
        "action": "bash_execute",
        "confirm_id": "ab12",
    }
    assert _decision(card) == {
        "gaia_control": "tool_decision",
        "decision": "allow",
        "confirm_id": "ab12",
    }


def test_gaiacpp_is_not_let_out_of_the_working_directory():
    card = {
        "type": "needs_confirmation",
        "action": "allow_path_access",
        "confirm_id": "c3",
    }
    assert _decision(card)["decision"] == "timeout"


@pytest.mark.parametrize("action", ["file_write", "write_files"])
def test_gaiacpp_write_card_that_opens_a_folder_is_not_let_out(action):
    card = {
        "type": "needs_confirmation",
        "action": action,
        "confirm_id": "c4",
        "summary": "x.md\n\nThis is outside this chat's folders. Allowing it once "
        "covers only what is shown here, and reading it back.",
    }
    assert _decision(card)["decision"] == "timeout"
    assert harness.unanswered_approvals([card, _refused("file_write")]) == 0
    assert _decision({**card, "summary": "x.md"})["decision"] == "allow"


@pytest.mark.parametrize("kind", ["final", "error"])
def test_gaiacpp_input_closes_when_the_turn_ends(kind):
    assert harness.answer_gaiacpp(json.dumps({"type": kind})) is harness.CLOSE_STDIN


@pytest.mark.parametrize(
    "line", ["", "Thinking...", '{"type": "tool_call"}', '{"type": "needs_conf', "[1]"]
)
def test_gaiacpp_other_output_gets_no_answer(line):
    assert harness.answer_gaiacpp(line) is None


def test_gaiacpp_tool_calls_read_like_the_python_agents(tmp_path, monkeypatch):
    run, _seen = _gaiacpp_run(tmp_path, monkeypatch, GAIACPP_EVENTS)
    calls = list(harness.transcripts.tool_calls(run.transcript))
    assert [(name, args) for name, args, _result in calls] == [
        ("bash_execute", {"command": "pytest -q"}),
        ("read_file", {"path": "a.py"}),
    ]
    # A result with no data keeps its preview, so the record is never empty.
    assert calls[0][2]["stdout"].startswith("4 passed") and calls[1][2] == "x = 1"


def test_a_gaiacpp_run_with_no_answer_is_an_error_not_an_empty_pass(
    tmp_path, monkeypatch
):
    events = GAIACPP_EVENTS[:3] + [{"type": "error", "message": "model refused"}]
    run, _seen = _gaiacpp_run(tmp_path, monkeypatch, events, code=1)
    assert run.error_kind == "failed" and "model refused" in run.error
    assert run.tool_calls == 1
    timed, _seen = _gaiacpp_run(tmp_path, monkeypatch, events[:3], timed_out=True)
    assert "timed out after 60s" in timed.error


@pytest.mark.parametrize(
    "terminal,code,reason",
    [
        ({"type": "error", "detail": "connection refused"}, 1, "connection refused"),
        (
            {"type": "final", "status": "error", "answer": "failed load"},
            0,
            "failed load",
        ),
        (
            {"type": "final", "status": "incomplete", "stop_reason": "step_limit"},
            0,
            "step_limit",
        ),
        ({"type": "final", "status": "cancelled", "answer": ""}, 0, "cancelled"),
        ({"type": "final", "status": "success", "answer": "done"}, 1, "exited 1"),
    ],
)
def test_failed_native_turns_cannot_pass_on_partial_work(
    tmp_path, monkeypatch, terminal, code, reason
):
    events = GAIACPP_EVENTS[:3] + [terminal]
    run, _seen = _gaiacpp_run(tmp_path, monkeypatch, events, code=code)
    assert run.error_kind == "failed" and reason in run.error
    assert run.tool_calls == 1


def test_a_missing_gaiacpp_binary_says_how_to_get_one(tmp_path, monkeypatch):
    installed = tmp_path / "installed"
    installed.touch()
    monkeypatch.setenv("GAIA_GAIACPP_PATH", str(installed))
    monkeypatch.setenv(harness.GAIACPP_ENV, str(tmp_path / "nope"))
    with pytest.raises(FileNotFoundError, match="is not a file"):
        harness.gaiacpp_binary()
    monkeypatch.delenv(harness.GAIACPP_ENV)
    monkeypatch.delenv("GAIA_GAIACPP_PATH", raising=False)
    target = "gaia.daemon.sidecars.fetch.verified_native_flagship"
    monkeypatch.setattr(target, lambda: tmp_path / "verified")
    assert harness.gaiacpp_binary() == str(tmp_path / "verified")
    monkeypatch.setattr(target, lambda: None)
    with pytest.raises(FileNotFoundError, match="GAIA_BENCH_GAIACPP"):
        harness.gaiacpp_binary()


def _task_checkout(tmp_path):
    """A task checkout whose ``gaia`` says where it was imported from."""
    checkout = tmp_path / "task" / "gaia"
    for package in (
        checkout / "src" / "gaia",
        checkout / "hub/agents/gaia/python/gaiapy",
    ):
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("WHERE = 'task checkout'\n")
    return checkout


def test_the_agents_own_python_imports_the_task_checkout_not_the_host(tmp_path):
    import subprocess

    from gaia.eval.bench import gaiafix

    checkout = _task_checkout(tmp_path)
    env = harness.conditions_env(
        harness.Conditions(
            time_limit_s=60,
            path_prefix=(),
            extra_env={},
            gateway_url="http://127.0.0.1:9",
            tool_pythonpath=gaiafix.import_roots(checkout),
        ),
        harness.GAIACPP,
        "fireworks.deepseek-v4p1-flash",
    )
    # The host Python here has GAIA editable-installed from a checkout with fixes.
    out = subprocess.run(
        [sys.executable, "-c", "import gaia, gaiapy; print(gaia.WHERE, gaiapy.WHERE)"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert out.strip() == "task checkout task checkout"


def test_the_gaia_child_hands_its_tools_the_task_checkout(tmp_path, monkeypatch):
    from gaia.eval.bench import gaia_child

    seen = {}

    def fake_run_agent(*args, **kwargs):
        seen["pythonpath"] = os.environ.get("PYTHONPATH")
        return {"conversation": []}, "", ""

    monkeypatch.setattr(ft, "_run_agent", fake_run_agent)
    monkeypatch.setenv("PYTHONPATH", "/harness/src")
    gaia_child.run(
        {
            "prompt": "fix it",
            "model": "m",
            "max_steps": 1,
            "workdir": str(tmp_path),
            "memory_db": str(tmp_path / "m.db"),
            "progress": str(tmp_path / "p.jsonl"),
            "tool_pythonpath": ["/task/src", "/task/hub/agents/gaia/python"],
        }
    )
    assert seen["pythonpath"] == os.pathsep.join(
        ["/task/src", "/task/hub/agents/gaia/python"]
    )


def test_a_fix_task_gives_the_agent_the_checkouts_import_roots(tmp_path):
    from gaia.eval.bench import gaiafix

    checkout = _task_checkout(tmp_path)
    assert gaiafix.import_roots(checkout) == (
        str(checkout / "src"),
        str(checkout / "hub/agents/gaia/python"),
    )
    assert gaiafix.import_roots(tmp_path / "nothing-here") == ()


def _refused(tool):
    return {
        "type": "tool_result",
        "tool": tool,
        "data": {
            "status": "error",
            "error": f"Tool '{tool}' was not run: it needs approval and nobody could give it.",
        },
    }


def test_a_refusal_for_want_of_an_answer_is_counted_and_a_folder_refusal_is_not():
    card = {"type": "needs_confirmation", "action": "run_shell_command"}
    leaves = {"type": "needs_confirmation", "action": harness.GAIACPP_PATH_PROMPT}
    ran = {
        "type": "tool_result",
        "tool": "run_shell_command",
        "data": {"status": "success"},
    }
    assert harness.unanswered_approvals([card, ran]) == 0
    assert harness.unanswered_approvals([leaves, _refused("read_file")]) == 0
    assert harness.unanswered_approvals([card, _refused("run_shell_command")]) == 1
    assert (
        harness.unanswered_approvals(
            [leaves, _refused("read_file"), card, _refused("run_shell_command")]
        )
        == 1
    )


def test_a_run_whose_approvals_went_unanswered_is_not_scored(tmp_path, monkeypatch):
    events = [
        {"type": "needs_confirmation", "action": "run_shell_command"},
        _refused("run_shell_command"),
        {"type": "final", "answer": "I could not run the tests."},
    ]
    run, _seen = _gaiacpp_run(tmp_path, monkeypatch, events)
    assert run.error_kind == "unavailable"
    assert "never answered" in run.error and "answer_gaiacpp" in run.error
    answered, _seen = _gaiacpp_run(tmp_path, monkeypatch, GAIACPP_EVENTS)
    assert not answered.error
