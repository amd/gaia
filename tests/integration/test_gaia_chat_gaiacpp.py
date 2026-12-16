# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""`gaia chat` as a user types it, on the real gaiacpp over a stand-in model server.

Needs a built gaiacpp: ``GAIA_TEST_GAIACPP``, or a build under ``cpp/build``.
"""

import os
import subprocess
import sys
import time

import pytest

from tests.integration.harness_contract.world import World, gaiacpp_binary

CHAT = [sys.executable, "-m", "gaia.cli", "chat"]
MANUAL = "The torque limit is 42 newton metres.\n"


@pytest.fixture
def world(tmp_path):
    if gaiacpp_binary() is None:
        wanted = os.environ.get("GAIA_TEST_HARNESSES", "")
        assert "gaiacpp" not in wanted.split(","), "no gaiacpp: set GAIA_TEST_GAIACPP"
        pytest.skip("no gaiacpp binary: build it, or set GAIA_TEST_GAIACPP")
    place = World(tmp_path, source_agent=False)
    place.configure(default_model="Gemma-4-E4B-it-GGUF")
    (place.outside / "manual.md").write_text(MANUAL, encoding="utf-8")
    place.play(
        [
            {
                "when": "torque",
                "tool_calls": [
                    {"name": "query_documents", "arguments": {"query": "torque limit"}}
                ],
                "then": "The manual says:",
                "echo_results": True,
            },
            {
                "when": "write the note",
                "tool_calls": [
                    {
                        "name": "file_write",
                        "arguments": {"path": "note.txt", "content": "noted"},
                    }
                ],
                "then": "That is all.",
            },
            {"when": "say hello", "then": "Hello from the scripted model."},
        ]
    )
    place.start_model_server(models=["Gemma-4-E4B-it-GGUF"])
    try:
        yield place
    finally:
        place.stop()


def test_one_question_about_a_document_answers_on_stdout_alone(world):
    manual = world.outside / "manual.md"
    done = world.run([*CHAT, "--index", str(manual), "-q", "what is the torque limit?"])
    assert done.returncode == 0, done.stderr
    assert "The manual says:" in done.stdout and "42 newton metres" in done.stdout
    assert "Indexed" in done.stderr and "Indexed" not in done.stdout
    assert manual.read_text("utf-8") == MANUAL


def test_the_session_indexes_resumes_and_keeps_each_conversation(world):
    def session(*lines):
        done = subprocess.run(
            CHAT,
            input="\n".join([*lines, "/exit", ""]),
            env=world.env(),
            cwd=world.work,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
            check=False,
        )
        assert done.returncode == 0, done.stderr
        return done.stdout

    said = session(
        f"/index {world.outside / 'manual.md'}",
        "/documents",
        "what is the torque limit?",
        "/clear",
        "say hello",
    )
    assert "Indexed" in said and "manual.md  (1 passage)" in said
    assert "42 newton metres" in said and "Hello from the scripted model." in said

    saved = list((world.gaia_home / "sessions").glob("*.json"))
    assert len(saved) == 2, "the chat left with /clear was replaced by the next one"
    first = next(p for p in saved if "torque" in p.read_text("utf-8"))
    said = session(f"/resume {first.stem}", "say hello")
    assert f"Resumed session: {first.stem}" in said
    kept = first.read_text("utf-8")
    assert "torque" in kept and "say hello" in kept, "it did not carry on that chat"


def test_a_change_nobody_can_approve_is_refused_and_the_way_to_allow_it_works(world):
    ask = [*CHAT, "-q", "write the note"]
    refused = world.run(ask)
    assert refused.returncode == 1 and not (world.work / "note.txt").exists()
    assert "--dangerously-skip-permissions" in refused.stderr
    allowed = world.run([*ask, "--dangerously-skip-permissions"])
    assert allowed.returncode == 0, allowed.stderr
    assert (world.work / "note.txt").read_text("utf-8") == "noted"


@pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX terminal (pty)")
@pytest.mark.parametrize("answer, written", [("1", True), ("2", False)])
def test_at_a_terminal_one_question_asks_before_a_change(world, answer, written):
    import pty

    ours, theirs = pty.openpty()
    chat = subprocess.Popen(
        [*CHAT, "-q", "write the note"],
        env=world.env(),
        cwd=world.work,
        stdin=theirs,
        stdout=theirs,
        stderr=theirs,
        close_fds=True,
    )
    os.close(theirs)
    said, answered, deadline = "", False, time.monotonic() + 120
    try:
        while time.monotonic() < deadline:
            try:
                said += os.read(ours, 4096).decode("utf-8", "replace")
            except OSError:
                break  # the program closed the terminal
            if not answered and "Choice:" in said:
                assert "note.txt" in said, "the question does not say what it changes"
                assert not (world.work / "note.txt").exists()
                os.write(ours, f"{answer}\n".encode())
                answered = True
        assert answered, said
        assert chat.wait(timeout=30) == 0, said
    finally:
        chat.kill()
        os.close(ours)
    assert "That is all." in said
    assert (world.work / "note.txt").exists() is written
