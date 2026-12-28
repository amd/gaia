# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Run each v0.28.0 regression through both launchers in fresh installs.

Use GAIA_TEST_GAIACPP to name the packaged agent. Only Lemonade and the search
endpoint are simulated. The CLI, stdio loop, daemon, UI and tools all run.
"""

from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from gaia.llm.hybrid import CLASSIFIER_SYSTEM_PROMPT
from installer.headless.fake_model_server import LoopbackServer
from tests.integration.harness_contract.surfaces import (
    OWN_GAIA,
    StdioAgent,
    ask_print,
    ask_ui,
    source_agent_path,
    ui_session,
)
from tests.integration.harness_contract.world import (
    ABSENT_MODEL,
    EMBEDDER,
    SAVED_MODEL,
    World,
    fixture_command,
    packaged_world,
)

pytestmark = pytest.mark.integration
HARNESSES = ("gaiacpp", "gaiapy")
QWEN4 = "Qwen4-35B-A3B-GGUF"
SMALL = ABSENT_MODEL  # Qwen3.5-2B, installed for the thinking test.
ANSWER = "The lighthouse is blue."


def _wire(options: object) -> str:
    """Compare JSON types too. Python considers False == 0 and True == 1."""
    return json.dumps(options, sort_keys=True, indent=2, allow_nan=False)


def _answer_steps(
    replies: list[dict], harness: str, model: str, hybrid_surface: str | None
) -> list[dict]:
    # Only the Python print host pre-routes Hybrid. Both stdio entry points
    # execute the native loop, which resolves the saved cheap model directly.
    classify = harness == "gaiapy" and hybrid_surface == "print"
    positions = [
        i
        for i, row in enumerate(replies)
        if row.get("opening") == CLASSIFIER_SYSTEM_PROMPT[:80]
    ]
    assert positions == (
        [0] if classify else []
    ), f"{harness} {hybrid_surface}: unexpected classifier positions {positions}"
    if classify:
        expected_classifier = {
            "model": model,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        assert _wire(replies[0]["options"]) == _wire(expected_classifier)
        replies = replies[1:]

    steps = [row["options"] for row in replies]
    expected = {QWEN4: [True], SMALL: [True, False], SAVED_MODEL: [False]}[model]
    assert len(steps) == len(expected), steps
    for step, thinking in zip(steps, expected, strict=True):
        assert step["chat_template_kwargs"]["enable_thinking"] is thinking, step
    if model == QWEN4:
        assert steps[0]["reasoning_effort"] == "low"
    return steps


def _options(
    world: World, model: str, *, hybrid_surface: str | None = None, since: int = 0
) -> list[dict]:
    """One load followed by all the chat steps, including the tool-result step."""
    rows = [
        row
        for row in world.requests()[since:]
        if row["path"].endswith(("/load", "/chat/completions"))
    ]
    assert len(rows) >= 2, rows
    assert all(
        row["auth"] == "ok" and row["status"] == 200 and row["model"] == model
        for row in rows
    ), rows
    load, *replies = rows
    assert load["path"].endswith("/load")
    flags = load["options"]
    assert flags["llamacpp_args"]
    assert flags["llamacpp_backend"] == "vulkan"
    assert flags["ctx_size"] == 65536
    assert all(row["path"].endswith("/chat/completions") for row in replies)

    return [flags, *_answer_steps(replies, world.harness, model, hybrid_surface)]


def _run_turn(world: World, surface: str, selected: str) -> list[dict]:
    prompt = "Lighthouse color?"
    rule = {"when": prompt, "then": ANSWER}
    if selected == SMALL:
        rule["tool_calls"] = [{"name": "list_skills", "arguments": {}}]
    # A cheap, low-stakes request should resolve to the saved local model.
    decision = {
        "kind": "answer_question",
        "difficulty": 1,
        "stakes": "low",
        "reason": "lookup",
    }
    world.play([{"when": "REQUEST:\n<<<\n", "then": json.dumps(decision)}, rule])
    before = []
    since = 0
    if surface == "print":
        turn = ask_print(world, prompt, "--model", selected)
    else:
        flags = ("--model", selected) if surface == "stdio" else ()
        agent = StdioAgent(world, world.harness, *flags)
        if surface == "switch":
            first = agent.ask("Hello.")
            assert first.answer and not first.error, first.said
            before = _options(world, QWEN4)
            since = len(world.requests())
            switched = agent.ask("/model hybrid")
            assert not switched.error and SAVED_MODEL in switched.answer, switched.said
        turn = agent.ask(prompt)
    assert not turn.error and ANSWER in turn.answer, turn.said
    hybrid = selected == "hybrid"
    model = SAVED_MODEL if hybrid else selected
    return before + _options(
        world, model, hybrid_surface=surface if hybrid else None, since=since
    )


@pytest.mark.parametrize(
    "surface,selected",
    [
        ("print", QWEN4),
        ("stdio", QWEN4),
        ("print", SMALL),
        ("stdio", SMALL),
        ("print", "hybrid"),
        ("stdio", "hybrid"),
        ("switch", "hybrid"),
    ],
)
def test_model_requests_match_step_by_step(tmp_path, surface, selected):
    """#10058, #10074, #10088: compare values, missing fields and request order."""
    seen = {}
    models = [SAVED_MODEL, SMALL, QWEN4]
    # A harness that ignores --model and stays on the saved default must fail.
    initial = QWEN4 if selected == "hybrid" else SAVED_MODEL
    for harness in HARNESSES:
        with packaged_world(
            tmp_path,
            harness,
            model=initial,
            models=models,
            FAKE_LEMONADE_LOG_OPTIONS="1",
        ) as world:
            world.configure(
                context_sizes={m: 65536 for m in models},
                llamacpp_backend="vulkan",
                thinking_levels={QWEN4: "low"},
                hybrid_cheap_model=SAVED_MODEL,
                hybrid_strong_model=QWEN4,
            )
            seen[harness] = _run_turn(world, surface, selected)
    assert _wire(seen["gaiacpp"]) == _wire(seen["gaiapy"])


@pytest.mark.parametrize("extra, code", [([], 2), (["--attempts", "2"], 1)])
def test_previous_engine_usage_error_reaches_print_clients(tmp_path, extra, code):
    """v0.28.2 rejected the wrapper's new flag before emitting any JSON."""
    with packaged_world(tmp_path, "gaiapy") as world:
        world.gaiacpp = fixture_command(
            tmp_path,
            "gaiacpp",
            """import sys
if sys.argv[1:] == ["--help"]:
    print("Usage: gaiacpp -p --output-format json")
    sys.exit(0)
if "--deny-gated" in sys.argv:
    sys.exit(2)
sys.exit("unexpected command")
""",
        )
        done = world.run(
            [
                *OWN_GAIA,
                "-p",
                "hello",
                "--harness",
                "gaiapy",
                "--output-format",
                "json",
                *extra,
            ],
            PYTHONPATH=source_agent_path(world),
        )
        assert done.returncode == code, done.stderr
        result = json.loads(done.stdout)
        assert result["is_error"] and result["error_kind"] == "setup"
        assert "--deny-gated" in result["error"]
        assert "gaia agent-program download" in result["error"]
        assert not any(
            r["path"].endswith("/chat/completions") for r in world.requests()
        )


@pytest.fixture
def hybrid_replies():
    classifier = {
        "opening": CLASSIFIER_SYSTEM_PROMPT[:80],
        "options": {
            "model": SAVED_MODEL,
            "chat_template_kwargs": {"enable_thinking": False},
        },
    }
    answer = {
        "options": {
            "model": SAVED_MODEL,
            "chat_template_kwargs": {"enable_thinking": False},
        }
    }
    return [classifier, answer]


@pytest.mark.parametrize("harness", HARNESSES)
@pytest.mark.parametrize("surface", ["print", "stdio", "switch"])
def test_hybrid_rejects_missing_or_extra_classifier_requests(
    harness, surface, hybrid_replies
):
    """Only the Python print host may classify, exactly once before the answer."""
    classifier, answer = hybrid_replies
    expected = (
        [classifier, answer] if (harness, surface) == ("gaiapy", "print") else [answer]
    )
    _answer_steps(expected, harness, SAVED_MODEL, surface)
    for replies in (
        [answer],
        [classifier, answer],
        [answer, classifier],
        [classifier, classifier, answer],
    ):
        if replies != expected:
            with pytest.raises(AssertionError, match="classifier positions"):
                _answer_steps(replies, harness, SAVED_MODEL, surface)


@pytest.mark.parametrize("step", [0, 1], ids=["classifier", "answer"])
def test_hybrid_rejects_numeric_zero_in_place_of_json_false(step, hybrid_replies):
    _answer_steps(hybrid_replies, "gaiapy", SAVED_MODEL, "print")
    hybrid_replies[step]["options"]["chat_template_kwargs"]["enable_thinking"] = 0
    with pytest.raises(AssertionError):
        _answer_steps(hybrid_replies, "gaiapy", SAVED_MODEL, "print")


def _sidecar(world: World, *questions: str) -> list:
    """Run the Agent UI's client in the isolated home, including service discovery."""
    script = Path(__file__).with_name("sidecar_client.py")
    done = world.run([sys.executable, str(script), *questions], cwd=world.src)
    assert done.returncode == 0, done.stderr
    assert world.agent_program() == "gaiacpp"
    return json.loads(done.stdout.splitlines()[-1])


@pytest.mark.parametrize("harness", HARNESSES)
@pytest.mark.parametrize("old", [True, False], ids=["old-server", "missing-model"])
def test_init_reports_why_the_agent_is_not_ready(tmp_path, harness, old):
    """#10062: the sidecar answers /v1/gaia/init before attempting any pull."""
    with packaged_world(
        tmp_path,
        harness,
        models=[SAVED_MODEL] if old else [],
        lemonade_version="11.9.0" if old else None,
    ) as world:
        code, body = _sidecar(world)
        assert code == 503 and body["ready"] is False and body["hint"], body
        assert body["lemonade"]["reachable"] is True
        assert body["lemonade"]["compatible"] is (not old)
        assert body["model"]["id"] == SAVED_MODEL
        assert body["model"]["present"] is old
        assert not world.pulls() and not world.chats()


@pytest.mark.parametrize("harness", HARNESSES)
def test_two_chats_can_reach_the_same_model_together(tmp_path, harness):
    """#10024: a barrier in the server proves overlap without timing assertions."""
    # The UI queues local turns. Exercise the sidecar's own session locks directly.
    with packaged_world(tmp_path, harness, FAKE_LEMONADE_PARALLEL="2") as world:
        world.play(
            [
                {"when": question, "then": answer, "pair": True}
                for question, answer in [
                    ("first light", "Blue."),
                    ("other light", "Red."),
                ]
            ]
        )
        answers = _sidecar(world, "first light", "other light")
        assert answers == [["Blue."], ["Red."]]
        assert all(row["status"] == 200 for row in world.chats())


@pytest.mark.parametrize("harness", HARNESSES)
def test_bundled_research_and_relayed_failure_on_clean_install(tmp_path, harness):
    """#10064 and #10076: a successful research turn, then a refused model call."""
    with packaged_world(tmp_path, harness) as world:
        world.start_backend()
        skills = world.api("GET", "/api/skills")
        assert skills.status_code == 200, skills.text
        assert any(
            s["name"] == "research-report" and s["source"] == "agent-bundled"
            for s in skills.json()["skills"]
        )
        world.play(
            [
                {
                    "when": "lighthouse history",
                    "requires": "Follow the research-report skill",
                    "then": ANSWER,
                },
                {
                    "when": "reject this turn",
                    "error": "The requested model cannot handle this input.",
                },
            ]
        )
        answer = ask_ui(world, "/research lighthouse history")
        assert ANSWER in answer.answer, answer.said
        assert world.agent_program() == "gaiacpp"
        cache = world.gaia_home / "cache" / "gaiacpp-skills"
        assert any(cache.glob("*/research-report/SKILL.md"))

        session = ui_session(world)
        failed = ask_ui(world, "reject this turn", session=session)
        assert any(
            e["type"] == "answer" and e.get("failed") for e in failed.events
        ), failed.said
        assert any(r["status"] == 400 for r in world.chats())
        [report] = (world.gaia_home / "failures").glob("GF-*.json")
        assert report.stem in failed.answer
        assert json.loads(report.read_text("utf-8"))["id"] == report.stem
        history = world.api("GET", f"/api/sessions/{session}/messages").json()[
            "messages"
        ]
        assert history[-1]["failed"] and report.stem in str(history[-1])
        assert "/model in the TUI" not in str(history[-1]) + failed.answer


@pytest.mark.parametrize("harness", HARNESSES)
def test_recall_and_tool_calls_reach_memory_dashboard(tmp_path, harness):
    """#10066: the UI reads the same retrieval and tool data the agent wrote."""
    with packaged_world(tmp_path, harness, models=[SAVED_MODEL, EMBEDDER]) as world:

        def use_tool(text, name, **arguments):
            world.play(
                [
                    {
                        "when": text,
                        "tool_calls": [{"name": name, "arguments": arguments}],
                        "then": "Done.",
                        "echo_results": name == "recall",
                    }
                ]
            )
            result = ask_print(
                world,
                text,
                "--dangerously-skip-permissions",
                GAIA_MEMORY_DISABLED="0",
                GAIA_FEATURE_TIER="full",
            )
            assert result.exit_code == 0, result.said
            return result.answer

        fact = "My cousin Jo lives in Burgos."
        use_tool("Please remember this. " + fact, "remember", fact=fact)
        assert "Burgos" in use_tool(
            "Where does my cousin Jo live?", "recall", query="cousin"
        )
        use_tool("List skills.", "list_skills")
        world.start_backend()
        stats = world.api("GET", "/api/memory/stats").json()
        assert stats["knowledge"]["total_retrievals"] > 0
        assert stats["tools"]["total_calls"] > 0
        tools = world.api("GET", "/api/memory/tools").json()
        assert any(
            t["tool_name"] == "list_skills" and t["success_count"] > 0 for t in tools
        ), tools


@pytest.mark.parametrize("harness", HARNESSES)
def test_web_search_reports_the_202_instead_of_inventing_empty_results(
    tmp_path, harness
):
    """#10030: the model sees a rate limit and the service gets one request."""
    calls = []

    class Limited(BaseHTTPRequestHandler):
        def do_POST(self):
            calls.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(202)
            self.send_header("Retry-After", "900")
            self.send_header("Content-Length", "0")
            self.end_headers()

    with (
        packaged_world(tmp_path, harness) as world,
        LoopbackServer(("127.0.0.1", 0), Limited) as server,
    ):
        prompt = "Search lighthouses."
        world.play(
            [
                {
                    "when": prompt,
                    "tool_calls": [
                        {"name": "web_search", "arguments": {"query": "lighthouses"}}
                    ],
                    "echo_results": True,
                    "then": "Search returned:",
                }
            ]
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = ask_print(
                world,
                prompt,
                "--dangerously-skip-permissions",
                GAIA_WEB_SEARCH_URL=f"http://127.0.0.1:{server.server_port}/",
                GAIA_WEB_ALLOWED_HOSTS="127.0.0.1",
                GAIA_FEATURE_TIER="full",
                TAVILY_API_KEY="",
                BRAVE_API_KEY="",
                PERPLEXITY_API_KEY="",
                SEARXNG_URL="",
            )
        finally:
            server.shutdown()
            thread.join()
        assert len(calls) == 1 and b"lighthouses" in calls[0], result.said
        assert "HTTP 202" in result.said and "rate-limit" in result.said, result.said
