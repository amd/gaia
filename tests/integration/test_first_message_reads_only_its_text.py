# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The first message after the app opens makes the model read only that message (#9041).

The real Agent UI backend, daemon and gaiacpp, against a fake model server that
remembers prompts the way llama.cpp does. Opening the app starts the agent and
has the model read what every new chat opens with, so the first message must not
make it read the system prompt and tools again.
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any, Callable, Dict, List

import pytest
import requests

from tests.integration.harness_contract.surfaces import ask_ui, ui_session
from tests.integration.harness_contract.world import (
    ABSENT_MODEL,
    EMBEDDER,
    World,
    _kill,
    _kill_pid,
    gaiacpp_binary,
)
from tests.integration.test_harness_surface_contract import (
    HARNESSES,
    SRC,
    _world_base,
)

pytestmark = pytest.mark.integration

MODEL = "Qwen3.5-4B-GGUF"
OTHER_MODEL = "Qwen3-VL-4B-Instruct-GGUF"
CLOUD_MODEL = "fireworks.deepseek-v4p1"
#: Names tools gaiacpp holds back ("search", "image"), which used to change the
#: tool list, and so the prompt, by the words of the first message.
FIRST = "Search the web for an image of a walrus and reply with one word"
PRIME = "Hello"
#: The system prompt and tools alone are thousands of words; a message and what
#: goes with it are a few hundred at most.
NEW_WORDS = 600


def _wait_for(done: Callable[[], Any], what: str, world: World, seconds: float = 60):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        found = done()
        if found:
            return found
        time.sleep(0.1)
    pytest.fail(f"{what} did not happen within {seconds:g} s\n{world.describe()}")


def _warm_up(world: World) -> Dict[str, Any]:
    return world.api("GET", "/api/system/warm-up").json()


def _left_open(world: World, seconds: float = 15) -> Dict[str, Any]:
    """Leave the app open until it has read a new chat's prompt, or *seconds* pass."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        status = _warm_up(world)
        if status["prompt_tokens"] is not None or status["state"] == "failed":
            break
        time.sleep(0.1)
    return status


def _replies(world: World, since: int = 0) -> List[Dict[str, Any]]:
    """Chat requests that carry the agent's tools: the primes and the replies."""
    return [r for r in world.chats(since) if r.get("tools")]


def _agent_pid(world: World) -> int:
    ledger = world.gaia_home / "host" / "sidecars.json"
    entries = json.loads(ledger.read_text("utf-8")) if ledger.is_file() else []
    # A dead agent's row can stay beside its successor's, which comes last.
    return next((e["pid"] for e in entries[::-1] if e.get("agent_id") == "gaia"), 0)


def _load(world: World, model: str) -> None:
    reply = requests.post(
        f"http://127.0.0.1:{world.fake_port}/api/v1/load",
        headers={"Authorization": f"Bearer {world.api_key}"},
        json={"model_name": model, "ctx_size": 65536},
        timeout=10,
    )
    assert reply.ok, reply.text


@pytest.fixture
def open_app(request, tmp_path_factory):
    """Open the app on a fresh home; every world it made is stopped at the end."""
    if "gaiacpp" not in HARNESSES:
        pytest.skip("GAIA_TEST_HARNESSES leaves gaiacpp out, and it answers here")
    if gaiacpp_binary() is None:
        pytest.fail(
            "no gaiacpp to test: build it (cmake --build cpp/build --target gaiacpp) "
            "or set GAIA_TEST_GAIACPP to one."
        )
    made: List[World] = []

    def start(
        model=MODEL, slots=1, loaded=MODEL, rules=None, local_only=False, **settings
    ) -> World:
        world = World(
            _world_base(tmp_path_factory) / f"first-{uuid.uuid4().hex[:8]}",
            src=SRC,
            source_agent=False,
        )
        made.append(world)
        world.harness = "gaiacpp"
        world.configure(
            default_model=model, last_model=model, flagship_agent="gaiacpp", **settings
        )
        world.mark_agent_installed()
        if local_only:
            (world.gaia_home / "policy.json").write_text(
                '{"network_policy": "local_ai_only"}', encoding="utf-8"
            )
        setup_done = world.gaia_home / "chat" / "initialized"
        setup_done.parent.mkdir(parents=True)
        setup_done.write_text("ready", encoding="utf-8")
        world.play(rules or [{"when": "walrus", "then": "walrus"}])
        world.start_model_server(
            models=[MODEL, OTHER_MODEL, EMBEDDER],
            FAKE_LEMONADE_PROMPT_CACHE="1",
            FAKE_LEMONADE_SLOTS=str(slots),
        )
        if loaded:
            # Loaded already, so no runner's own memory decides what is tested.
            _load(world, loaded)
        world.start_backend()
        return world

    yield start
    for world in made:
        world.stop()


def _ask_first(world: World) -> Dict[str, Any]:
    """Send the first message; returns the model request that answered it."""
    since = len(world.requests())
    turn = ask_ui(world, FIRST, session=ui_session(world))
    assert turn.answer.strip() == "walrus", f"{turn}\n{world.describe()}"
    asked = _replies(world, since)
    assert asked, world.describe()
    return asked[-1]


@pytest.mark.parametrize("slots", [1, 2], ids=["one-slot", "two-slots"])
@pytest.mark.parametrize("full_access", [False, True], ids=["ask", "full-access"])
def test_the_first_message_reads_only_its_own_text(open_app, slots, full_access):
    world = open_app(slots=slots, full_access=full_access or None)
    _left_open(world)
    primes = _replies(world)

    reply = _ask_first(world)
    assert reply["words"] > 10 * NEW_WORDS, f"the prompt is too small to tell: {reply}"
    assert reply["words_read"] < NEW_WORDS, f"{reply}\n{world.describe()}"
    assert len(primes) == 1, primes


def _priming(world: World) -> None:
    """Wait until the agent has a new chat's prompt being read."""
    logs = world.gaia_home / "agents" / "gaia" / "logs"
    _wait_for(
        lambda: any("warm-up " in p.read_text("utf-8") for p in logs.glob("*.log")),
        "the warm-up of a new chat's prompt",
        world,
    )


def _ended(world: World) -> None:
    """Wait until the backend says its warm-up ended, however it did."""
    log = world.logs / "backend.log"
    _wait_for(lambda: "Warm-up (app start)" in log.read_text("utf-8"), "its end", world)


SLOW_PRIME = [
    {"when": "walrus", "then": "walrus"},
    {"when": PRIME, "then": "hi", "delay": 30},
]


def test_a_message_sent_while_the_prompt_is_read_does_not_wait(open_app):
    world = open_app(rules=SLOW_PRIME)
    _priming(world)
    started = time.monotonic()
    _ask_first(world)
    assert time.monotonic() - started < 15, world.describe()


def test_the_app_closing_while_the_prompt_is_read_leaves_nothing_behind(open_app):
    world = open_app(rules=SLOW_PRIME)
    _priming(world)
    _kill(world.backend)
    world.start_backend()
    started = time.monotonic()
    _ask_first(world)
    assert time.monotonic() - started < 15, world.describe()


def test_a_headless_run_warms_nothing_up(open_app):
    world = open_app(model=CLOUD_MODEL, loaded=None)
    _load(world, MODEL)
    before = len(world.requests())
    ran = world.run(
        [
            str(gaiacpp_binary()),
            "-p",
            FIRST,
            "-m",
            MODEL,
            "--base-url",
            f"http://127.0.0.1:{world.fake_port}/api/v1",
        ]
    )
    assert (ran.returncode, ran.stdout.strip()) == (0, "walrus"), ran.stderr
    asked = _replies(world, before)
    assert len(asked) == 1, asked


def test_local_only_still_reads_the_prompt_into_a_local_model(open_app):
    world = open_app(local_only=True)
    _left_open(world)
    assert len(_replies(world)) == 1, world.describe()
    assert _ask_first(world)["words_read"] < NEW_WORDS, world.describe()


def test_the_agent_dying_while_the_prompt_is_read_costs_only_the_warm_up(open_app):
    world = open_app(rules=SLOW_PRIME)
    _priming(world)
    dead = _agent_pid(world)
    _kill_pid(dead)
    _ended(world)
    assert _warm_up(world)["state"] == "ready", "the model itself is loaded"
    _ask_first(world)
    assert _agent_pid(world) != dead


def test_a_picked_model_reads_the_prompt_before_the_first_message(open_app):
    world = open_app()
    _left_open(world)
    since = len(world.requests())
    picked = world.api("POST", "/api/providers/select", json={"model": OTHER_MODEL})
    assert picked.ok, picked.text
    _wait_for(lambda: _replies(world, since), "the picked model's warm-up", world)
    reply = _ask_first(world)
    assert reply["model"] == OTHER_MODEL
    assert reply["words_read"] < NEW_WORDS, f"{reply}\n{world.describe()}"


def test_a_new_size_reads_its_own_prompt_before_the_first_message(open_app):
    world = open_app()
    _left_open(world)
    since = len(world.requests())
    saved = world.api("PUT", "/api/harness", json={"mode": "light"})
    assert saved.ok, saved.text
    _wait_for(lambda: _replies(world, since), "the new size's warm-up", world)
    reply = _ask_first(world)
    assert reply["words_read"] < NEW_WORDS, f"{reply}\n{world.describe()}"


def test_opening_a_new_chat_does_not_read_an_unchanged_prompt_again(open_app):
    world = open_app()
    _left_open(world)
    since = len(world.requests())
    _ask_first(world)
    asked = len(_replies(world, since))
    # Past the debounce, which would hide what is tested.
    time.sleep(31)
    world.api("POST", "/api/system/warm-up")
    time.sleep(5)
    assert len(_replies(world, since)) == asked, world.describe()


@pytest.mark.parametrize(
    "model, loaded, local_only, why",
    [
        (CLOUD_MODEL, None, False, f"{CLOUD_MODEL} runs in the cloud"),
        (CLOUD_MODEL, None, True, f"{CLOUD_MODEL} runs in the cloud"),
        (ABSENT_MODEL, None, False, f"{ABSENT_MODEL} is not downloaded yet"),
        (MODEL, OTHER_MODEL, False, f"{OTHER_MODEL} is loaded"),
    ],
    ids=["cloud", "cloud-local-only", "not-downloaded", "another-model-loaded"],
)
def test_only_the_agent_starts_where_nothing_may_be_loaded(
    open_app, model, loaded, local_only, why
):
    world = open_app(model=model, loaded=loaded, local_only=local_only)
    before = len(world.requests())
    _ended(world)
    _wait_for(lambda: _agent_pid(world), "the agent's start", world)
    time.sleep(2)
    sent = {r["path"].rsplit("/", 1)[-1] for r in world.requests()[before:]}
    assert not sent & {"completions", "load", "unload", "pull"}, world.describe()
    said = (world.logs / "backend.log").read_text("utf-8")
    assert f"starts the agent only: {why}" in said, world.describe()
