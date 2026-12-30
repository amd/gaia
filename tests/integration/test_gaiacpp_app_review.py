# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The real native agent and browser, with a scripted model for reproducibility."""

import json

import pytest
from PIL import Image

from gaia.daemon.sidecars.native_launch import helper_env
from tests.integration.harness_contract.surfaces import ask_print, ask_ui
from tests.integration.harness_contract.world import (
    World,
    gaiacpp_binary,
    packaged_world,
)

pytestmark = pytest.mark.integration


def test_app_review_repairs_then_rechecks_the_built_app(tmp_path):
    binary = gaiacpp_binary()
    if binary is None:
        pytest.fail("Build gaiacpp under cpp/build or set GAIA_TEST_GAIACPP.")
    world = World(tmp_path, source_agent=False)
    model = "Gemma-4-E4B-it-GGUF"
    trace = world.logs / "steps.jsonl"
    request = "Build a small interactive counter app."
    page = """<!doctype html><meta name=viewport content="width=device-width">
        <style>button { width: 720px; } body { margin:0 }</style>
        <button id=add onclick="this.textContent='1'">Add</button>"""

    def call(name, **arguments):
        return {"name": name, "arguments": arguments, "id": name}

    try:
        port = world.start_model_server(models=[model])
        world.play(
            [
                {
                    "when": request,
                    "tool_sequence": [
                        call("file_write", path="index.html", content=page),
                        call(
                            "verify_app", path="index.html", focus="Initial appearance"
                        ),
                        call(
                            "verify_app",
                            path="index.html",
                            clicks=["Add"],
                            expect="1",
                            focus="First check",
                        ),
                        call(
                            "file_edit",
                            path="index.html",
                            old_string="720px",
                            new_string="90%",
                        ),
                        call(
                            "verify_app",
                            path="index.html",
                            clicks=["#add"],
                            expect="1",
                            focus="Last check",
                        ),
                    ],
                    "then": "The counter is ready.",
                },
                {"when": "Initial appearance", "then": "FIX. Check the counter width."},
                {"when": "First check", "then": "PASS. The counter is visible."},
                {"when": "Last check", "then": "**CLEAR**. Both layouts fit."},
            ]
        )
        result = world.run(
            [
                str(binary),
                "-p",
                request,
                "--model",
                model,
                "--base-url",
                f"http://127.0.0.1:{port}/api/v1",
                "--cwd",
                str(world.work),
                "--no-web",
                "--no-memory",
                "--no-skills",
                "--dangerously-skip-permissions",
                "--output-format",
                "json",
            ],
            GAIA_STEP_LOG=str(trace),
            GAIA_API_KEY=world.api_key,
            **helper_env(use_saved=False),
        )
        assert result.returncode == 0, result.stderr + result.stdout
        data = json.loads(result.stdout)
        records = [json.loads(s) for s in trace.read_text("utf-8").splitlines()]
        checks = [r for r in records if r["kind"] == "app_review"]
        first = checks.pop(0)
        assert first["clicks"] == 0 and first["verdict"] == "fix"
        # A visual PASS can never override the measured overflow.
        assert [r["verdict"] for r in checks] == ["fix", "pass"], records
        assert checks[0]["issues"] > 0 and checks[1]["issues"] == 0
        assert all(r["clicks"] == 1 and r["render_ms"] > 0 for r in checks)
        assert all(r["assertion"] and r["confirmed"] for r in checks)
        session = next((world.gaia_home / "sessions").glob("session-*.json"))
        messages = json.loads(session.read_text("utf-8"))["messages"]
        reviews = [
            json.loads(m["content"]) for m in messages if m.get("name") == "verify_app"
        ]
        initial = reviews.pop(0)
        assert not initial["action_confirmed"]
        assert "clicks and expect" in initial["what_was_verified"]
        assert "No screenshots were saved" in initial["what_was_verified"]
        assert [r["status"] for r in reviews] == ["incomplete", "success"]
        assert [r["passed"] for r in reviews] == [False, True]
        assert "did not pass" in reviews[0]["what_was_verified"]
        assert "expected new text" in reviews[1]["what_was_verified"]
        assert "No screenshots were saved" in reviews[1]["what_was_verified"]
        assert reviews[0]["appearance_only"] == "The counter is visible."
        assert "base64," not in session.read_text("utf-8")
        assert "90%" in (world.work / "index.html").read_text("utf-8")
        assert data["input_tokens"] == data["output_tokens"] == 12 * len(world.chats())
        assert data["error_count"] == 0 and data["num_tool_calls"] == 5
        assert "base64," not in result.stdout + trace.read_text("utf-8")
    finally:
        world.stop()


def test_visual_recheck_separates_remaining_polish_from_a_broken_action(tmp_path):
    """A repeated cosmetic concern must not create a loop or hide a later failure."""
    binary = gaiacpp_binary()
    if binary is None:
        pytest.fail("Build gaiacpp under cpp/build or set GAIA_TEST_GAIACPP.")
    world = World(tmp_path, source_agent=False)
    model = "Gemma-4-E4B-it-GGUF"
    request = "Create an interactive Save button app."
    page = """<!doctype html><meta name=viewport content="width=device-width">
        <style>button{padding:12px}</style>
        <button onclick="this.textContent='Saved'">Save</button>"""

    def call(name, **args):
        return {"id": name, "name": name, "arguments": {"path": "index.html", **args}}

    def check(focus):
        return call("verify_app", clicks=["Save"], expect="Saved", focus=focus)

    def replace(old, new):
        return call("file_edit", old_string=old, new_string=new)

    try:
        port = world.start_model_server(models=[model])
        world.play(
            [
                {
                    "when": request,
                    "tool_sequence": [
                        call("file_write", content=page),
                        check("Inspect initial spacing"),
                        replace("12px", "16px"),
                        check("Recheck spacing"),
                        replace("16px", "20px"),
                        check("Visibility test"),
                        replace("20px", "18px"),
                        replace("Saved", "Saving"),
                        check("Behavior test"),
                        replace("Saving", "Saved"),
                        check("Empty reader response"),
                        check("Truncated visual verdict"),
                        check("Repair confirmation"),
                    ],
                    "then": "Saved appeared after the click.",
                },
                {"when": "Inspect initial spacing", "then": "FIX. Add padding."},
                {"when": "Recheck spacing", "then": "FIX. Increase padding."},
                {"when": "Visibility test", "then": "BLOCKED. Missing content."},
                {"when": "Behavior test", "then": "CLEAR. The layout fits."},
                {"when": "Empty reader response", "then": "   "},
                {
                    "when": "Truncated visual verdict",
                    "then": "CLEAR. The right",
                    "finish_reason": "length",
                },
                {"when": "Repair confirmation", "then": "CLEAR. Both layouts fit."},
            ]
        )
        result = world.run(
            [
                str(binary),
                "-p",
                request,
                "--model",
                model,
                "--base-url",
                f"http://127.0.0.1:{port}/api/v1",
                "--cwd",
                str(world.work),
                "--no-web",
                "--no-memory",
                "--no-skills",
                "--dangerously-skip-permissions",
                "--output-format",
                "json",
            ],
            GAIA_API_KEY=world.api_key,
            **helper_env(use_saved=False),
        )
        assert result.returncode == 0, result.stderr + result.stdout
        session = next((world.gaia_home / "sessions").glob("session-*.json"))
        messages = json.loads(session.read_text("utf-8"))["messages"]
        reviews = [
            json.loads(m["content"]) for m in messages if m.get("name") == "verify_app"
        ]
        assert [r["verdict"] for r in reviews] == [
            "fix",
            "inspect",
            "fix",
            "fix",
            "unverified",
            "unverified",
            "pass",
        ], reviews
        assert reviews[1]["action_confirmed"] and reviews[1]["appearance_pending"]
        assert not reviews[1]["passed"] and reviews[1]["status"] == "incomplete"
        assert "End this styling cycle" in reviews[1]["what_was_verified"]
        assert not reviews[2]["appearance_pending"]
        assert not reviews[3]["action_confirmed"]
        assert (
            reviews[4]["model"] == model and reviews[4]["usage"]["total_tokens"] == 24
        )
        assert not reviews[4]["passed"]
        assert not reviews[5]["passed"] and "reply limit" in reviews[5]["error"]
        assert reviews[5]["usage"]["total_tokens"] == 24
        assert reviews[6]["passed"]
    finally:
        world.stop()


@pytest.mark.parametrize("separate_reader", [False, True])
def test_standalone_image_usage_is_counted_once_for_its_own_model(
    tmp_path, separate_reader
):
    binary = gaiacpp_binary()
    if binary is None:
        pytest.fail("Build gaiacpp under cpp/build or set GAIA_TEST_GAIACPP.")
    world = World(tmp_path, source_agent=False)
    model = "Gemma-4-E4B-it-GGUF"
    reader = "Qwen3-VL-4B-Instruct-GGUF" if separate_reader else model
    trace = world.logs / "steps.jsonl"
    task = "Check the color of the tile."
    Image.new("RGB", (8, 8), color="red").save(world.work / "tile.png")
    try:
        port = world.start_model_server(models=sorted({model, reader}))
        world.play(
            [
                {
                    "when": task,
                    "tool_calls": [
                        {
                            "name": "analyze_image",
                            "arguments": {
                                "path": "tile.png",
                                "question": "Identify this color.",
                            },
                        },
                    ],
                    "then": "The tile is red.",
                },
                {"when": "Identify this color.", "then": "Red."},
            ]
        )
        run = world.run(
            [
                str(binary),
                "-p",
                task,
                "--model",
                model,
                "--vision-model",
                reader,
                "--base-url",
                f"http://127.0.0.1:{port}/api/v1",
                "--cwd",
                str(world.work),
                "--no-web",
                "--no-memory",
                "--no-skills",
                "--dangerously-skip-permissions",
                "--output-format",
                "json",
            ],
            GAIA_STEP_LOG=str(trace),
            GAIA_API_KEY=world.api_key,
            **helper_env(use_saved=False),
        )
        assert run.returncode == 0, run.stderr + run.stdout
        rows = [json.loads(line) for line in trace.read_text("utf-8").splitlines()]
        images = [r for r in rows if r["kind"] == "image_review"]
        assert len(images) == 1 and images[0]["model"] == reader, rows
        assert images[0]["usage"]["total_tokens"] == 24
        assert not any(r["kind"] == "app_review" for r in rows)
        assert "base64," not in trace.read_text("utf-8")
        cli = json.loads(run.stdout)
        assert (
            cli["input_tokens"]
            == cli["output_tokens"]
            == 12 * (len(world.chats()) - int(separate_reader))
        )
    finally:
        world.stop()


def test_phone_retries_respect_the_click_cap_and_desktop_evidence(tmp_path):
    model = "Gemma-4-E4B-it-GGUF"
    with packaged_world(tmp_path, "gaiacpp", model=model, models=[model]) as world:
        entry = world.work / "index.html"
        entry.write_text("""<!doctype html><style>
            #menu {display:none}
            @media(max-width:500px) { #menu {display:block} body:not(.open) main {display:none} }
            </style>
            <button id=menu onclick="document.body.className='open'">Menu</button>
            <main><button>Open</button><button>Edit</button>
            <button onclick="this.textContent='Saved'">Save</button></main>""")
        request = "Check the Save button at both sizes."

        def verify(clicks, **extra):
            return {
                "name": "verify_app",
                "arguments": {
                    "path": str(entry),
                    "clicks": clicks,
                    "expect": "Saved",
                    "focus": "Check the save confirmation",
                    **extra,
                },
            }

        world.play(
            [
                {
                    "when": request,
                    "tool_sequence": [
                        verify(["Open", "Edit", "Save"]),
                        verify(["Edit"]),
                        verify(["Save"], mobile_open="Menu"),
                    ],
                    "then": "The final save showed Saved.",
                },
                {
                    "when": "Check the save confirmation",
                    "then": "CLEAR. The buttons fit.",
                },
            ]
        )
        trace = world.logs / "steps.jsonl"
        turn = ask_print(
            world,
            request,
            "--no-web",
            "--no-memory",
            "--no-skills",
            "--dangerously-skip-permissions",
            timeout=150,
            GAIA_STEP_LOG=str(trace),
            **helper_env(use_saved=False),
        )
        assert turn.exit_code == 0
        session = next((world.gaia_home / "sessions").glob("session-*.json"))
        messages = json.loads(session.read_text("utf-8"))["messages"]
        checks = [
            json.loads(m["content"]) for m in messages if m.get("name") == "verify_app"
        ]
        long, wrong, good = checks
        assert "Shorten the action" in long["what_was_verified"]
        assert "expected new text was not confirmed" in wrong["what_was_verified"]
        assert not long["action_confirmed"] and not wrong["action_confirmed"]
        assert good["action_confirmed"] and good["passed"]
        rows = (json.loads(line) for line in trace.read_text("utf-8").splitlines())
        counts = [
            (r["desktop_completed"], r["phone_completed"])
            for r in rows
            if r["kind"] == "app_review"
        ]
        assert counts == [(3, 0), (1, 0), (1, 2)]


def test_desktop_preview_asks_before_sending_the_two_views(tmp_path):
    """Exercise the actual UI chat endpoint, approval route, native agent and browser helper."""
    model = "Gemma-4-E4B-it-GGUF"
    with packaged_world(tmp_path, "gaiacpp", model=model, models=[model]) as world:
        world.configure(harness_mode="full")
        world.start_backend()
        entry = world.work / "app.html"
        entry.write_text("""<!doctype html><style>
            #menu {display:none}
            @media(max-width:500px) { #menu {display:block} body:not(.open) #save {display:none} }
            </style>
            <button id=menu onclick="document.body.className='open'">Show tools</button>
            <button id=save onclick="this.textContent='Saved'">Save</button>""")
        for approve, concern in ((False, False), (True, False), (True, True)):
            session = world.api(
                "POST", "/api/sessions", json={"folders": [str(world.work)]}
            )
            assert session.ok, session.text
            question = (
                "No code changes. Run verify_app on app.html and check Save."
                if not concern
                else "Check the Save button in app.html."
            )
            original = entry.read_bytes()
            world.play(
                [
                    {
                        "when": question,
                        "tool_calls": [
                            {
                                "name": "verify_app",
                                "arguments": {
                                    "path": str(entry),
                                    "clicks": ["Save"],
                                    "mobile_open": "Show tools",
                                    "expect": "Saved",
                                    "focus": "Save button check",
                                },
                            }
                        ],
                        "then": (
                            "Complete. All tests pass."
                            if concern
                            else "Check complete." if approve else "Check declined."
                        ),
                    },
                    {
                        "when": "Save button check",
                        "then": (
                            "FIX. There is a visible layout problem on the phone."
                            if concern
                            else "CLEAR. Both views show Saved."
                        ),
                    },
                ]
            )
            before = len(world.requests())
            turn = ask_ui(
                world,
                question,
                session=session.json()["id"],
                decide=lambda _: approve,
                timeout=120,
            )
            assert not turn.error and turn.answer, turn.said
            assert len(turn.prompts) == 1, turn.prompts
            prompt = json.dumps(turn.prompts[0])
            assert "vision model" in prompt and "app.html" in prompt
            assert "base64," not in json.dumps(turn.events)
            reviews = [
                row
                for row in world.chats(since=before)
                if "Independently critique" in row.get("opening", "")
            ]
            assert len(reviews) == int(approve), turn.events
            assert entry.read_bytes() == original
            if concern:
                # A successful click and an optimistic answer must not bury
                # the actual review outcome below the model's headline.
                assert turn.answer.startswith(
                    "App verification is incomplete."
                ), turn.answer
                assert "Unverified model summary" in turn.answer
                assert "Complete. All tests pass." in turn.answer
            elif approve:
                assert "No issues found in the two views" in json.dumps(turn.events)
        assert world.agent_program() == "gaiacpp"
