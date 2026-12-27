# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A follow-up message makes the model read only what is new (#11257).

Three messages in one Agent UI chat, through the real backend, daemon and
gaiacpp, against a fake model server that remembers prompts the way each engine
does. Everything GAIA sends around a message (the chat title, the check for a
multi-stage task) reaches that server too, so a request that pushes the chat out
of its memory, or a history the engine can't continue from, shows up as the next
message reading the whole chat again. The same goes for Auto mode's check of an
action, which comes between two model calls of one turn.
"""

from __future__ import annotations

import time
from typing import Any, Dict, List

import pytest
import requests

from gaia.ui.auto_mode import _FIRST_PASS, _RULES
from tests.integration.harness_contract.surfaces import (
    ask_ui,
    shell_call,
    ui_session,
)
from tests.integration.harness_contract.world import (
    _TITLE_PROMPT,
    EMBEDDER,
    World,
    gaiacpp_binary,
)
from tests.integration.test_harness_surface_contract import (
    HARNESSES,
    SRC,
    _world_base,
)

pytestmark = pytest.mark.integration

#: Model, the llama.cpp slots its server has (0: as GAIA loads it), and GAIA's mode.
ENGINES = {
    "loom": ("Qwen4-35B-A3B-Loom", 0, "full"),
    # The fake serves every -FLM model on its NPU. A catalogued Gemma ID
    # applies the real model's RAM requirement to the machine hosting the fake.
    "npu": ("PromptCacheFixture-FLM", 0, "full"),
    "one-slot": ("Qwen3.5-4B-GGUF", 1, "full"),  # the user's own --parallel 1
    "compact": ("Qwen3.5-4B-GGUF", 0, "balanced"),
    "full": ("Qwen3.5-4B-GGUF", 0, "full"),
}
MESSAGES = [f"Reply with only the word {w}" for w in ("walrus", "otter", "lynx")]
TITLE = "One Word Replies"
#: The system prompt and tools alone are thousands of words; a message and what
#: goes with it are a few dozen.
NEW_WORDS = 200


def _quiet(world: World, seconds: float = 2.0) -> None:
    """Wait until nothing has reached the model server for *seconds*."""

    def chats() -> int:
        return sum(r["path"].endswith("/chat/completions") for r in world.requests())

    seen, since = chats(), time.monotonic()
    deadline = since + 60
    while time.monotonic() - since < seconds:
        assert time.monotonic() < deadline, "the model server was never left alone"
        time.sleep(0.1)
        if chats() != seen:
            seen, since = chats(), time.monotonic()


@pytest.fixture(scope="module")
def world(request, tmp_path_factory):
    if "gaiacpp" not in HARNESSES:
        pytest.skip("GAIA_TEST_HARNESSES leaves gaiacpp out, and it answers here")
    if gaiacpp_binary() is None:
        pytest.fail(
            "no gaiacpp to test: build it (cmake --build cpp/build --target gaiacpp) "
            "or set GAIA_TEST_GAIACPP to one."
        )
    model, slots, mode = ENGINES[request.param]
    made = World(
        _world_base(tmp_path_factory) / f"follow-up-{request.param}",
        src=SRC,
        source_agent=False,
    )
    made.harness = "gaiacpp"
    if request.param == "loom":
        # A chat with memory off never keeps a reply's reasoning, so Loom re-reads it.
        made.settings["GAIA_MEMORY_DISABLED"] = "0"
    try:
        made.configure(
            default_model=model,
            last_model=model,
            flagship_agent="gaiacpp",
            harness_mode=mode,
            # Fill the shared window with a single message even on large hosts.
            # The UI accepts at most 100,000 characters per message.
            max_context_tokens=65_536 if request.param in ("compact", "full") else None,
        )
        made.mark_agent_installed()
        made.start_model_server(
            models=[model, EMBEDDER],
            FAKE_LEMONADE_PROMPT_CACHE="1",
            FAKE_LEMONADE_SLOTS=str(slots),
            FAKE_LEMONADE_SHARED_WINDOW="1",
            FAKE_LEMONADE_NPU="1",
        )
        made.start_backend()
        yield made
    finally:
        made.stop()


@pytest.mark.parametrize("title", [TITLE, ""], ids=["titled", "empty-title"])
@pytest.mark.parametrize("world", list(ENGINES), indirect=True)
def test_a_follow_up_reads_only_the_new_text(world, title, request):
    engine = request.node.callspec.params["world"]
    world.play(
        [
            {"when": _TITLE_PROMPT, "then": title, "reasoning": "A name for it."},
            {
                "when": "Reply with only the word",
                "then": "walrus",
                "reasoning": "The user wants one word and nothing else.",
            },
        ]
    )
    session = ui_session(world)
    _quiet(world)
    reads: List[int] = []
    sizes: List[int] = []
    sent: List[List[Dict[str, Any]]] = []
    for text in MESSAGES:
        since = len(world.requests())
        turn = ask_ui(world, text, session=session)
        assert turn.answer.strip() == "walrus", f"{turn}\n{world.describe()}"
        _quiet(world)
        asked = [r for r in world.requests()[since:] if "words_read" in r]
        sent.append(asked)
        replies = [r for r in asked if r["tools"]]
        assert len(replies) == 1, asked
        reads.append(replies[0]["words_read"])
        sizes.append(replies[0]["words"])

    story = [
        [(r["opening"][:30], r["words"], r["words_read"]) for r in t] for t in sent
    ]
    assert min(sizes) > 10 * NEW_WORDS, f"the prompt is too small to tell: {story}"
    assert max(reads[1:]) < NEW_WORDS, f"a follow-up read the chat again: {story}"

    titles = [sum(r["opening"].startswith(_TITLE_PROMPT) for r in t) for t in sent]
    named = world.api("GET", f"/api/sessions/{session}").json()["title"]
    if engine == "one-slot":
        assert titles == [0, 0, 0], "a title request would evict the chat"
    elif title or engine not in ("compact", "full"):
        assert titles == [1, 0, 0], "one title request is enough"
    assert named == (title if title and engine != "one-slot" else MESSAGES[0])


@pytest.mark.parametrize("world", ["loom", "compact", "full"], indirect=True)
def test_a_permission_check_leaves_the_chat_in_memory(world):
    """Auto mode asks the chat's own model about an action, mid-turn."""
    asks = "Set up the three shelf files"
    world.play(
        [
            {"when": _FIRST_PASS, "then": "ALLOW"},
            {"when": _TITLE_PROMPT, "then": TITLE},
            {
                "when": asks,
                "reasoning": "Three commands, then the answer.",
                "tool_calls": [
                    shell_call("gaiacpp", f"touch shelf{n}.txt") for n in range(3)
                ],
                "then": "walrus",
            },
        ]
    )
    session = world.api(
        "POST", "/api/sessions", json={"folders": [str(world.work)]}
    ).json()["id"]
    mode = world.api("PUT", f"/api/chat/permissions/{session}", json={"mode": "auto"})
    assert mode.status_code == 200, mode.text
    _quiet(world)
    since = len(world.requests())
    for _ in range(2):
        turn = ask_ui(world, asks, session=session)
        assert turn.prompts == [], turn.prompts
        _quiet(world)

    asked = [r for r in world.requests()[since:] if "words_read" in r]
    story = [(r["opening"][:30], r["words"], r["words_read"]) for r in asked]
    checks = [r for r in asked if r["opening"].startswith(_RULES[:30])]
    assert len(checks) >= 3, f"no action was checked, so this shows nothing: {story}"
    chat = [r for r in asked if r["tools"]]
    assert len(chat) == 3, story  # the calls, the answer, the next message
    assert min(r["words"] for r in chat) > 10 * NEW_WORDS, story
    assert max(r["words_read"] for r in chat[1:]) < NEW_WORDS, story


def test_a_reused_connection_only_reports_tokens_for_chat(tmp_path):
    """A health check or load after a reply must not count as another chat."""
    server = World(tmp_path, src=SRC, source_agent=False)
    model = ENGINES["compact"][0]
    try:
        port = server.start_model_server(
            models=[model],
            FAKE_LEMONADE_PROMPT_CACHE="1",
            FAKE_LEMONADE_SLOTS="2",
            FAKE_LEMONADE_SHARED_WINDOW="1",
        )
        url = f"http://127.0.0.1:{port}/api/v1"
        chat = {"model": model, "messages": [{"role": "user", "content": "Hello"}]}
        since = len(server.requests())
        with requests.Session() as client:
            client.headers["Authorization"] = f"Bearer {server.api_key}"
            for method, path, body in [
                ("POST", "/chat/completions", chat),
                ("GET", "/health", None),
                ("POST", "/chat/completions", chat),
                ("POST", "/load", {"model": model}),
            ]:
                client.request(
                    method, url + path, json=body, timeout=5
                ).raise_for_status()
        first, health, second, load = server.requests()[since:]
        assert all(r["tokens"] and r["window"] for r in (first, second))
        for other in (health, load):
            assert "tokens" not in other and "window" not in other, other
    finally:
        server.stop_model_server()


@pytest.mark.parametrize("world", ["compact", "full"], indirect=True)
def test_a_side_request_never_makes_a_full_chat_fail(world):
    """The title is still being written when a message that nearly fills the
    window arrives: together they would outgrow it, and both would fail."""
    world.play(
        [
            {"when": _TITLE_PROMPT, "then": TITLE, "delay": 4},
            {"when": "Reply with only the word", "then": "walrus"},
        ]
    )
    session = ui_session(world)
    _quiet(world)
    since = len(world.requests())
    assert ask_ui(world, MESSAGES[0], session=session).answer.strip() == "walrus"
    first = [r for r in world.requests()[since:] if r.get("tokens") and r["tools"]][-1]
    # The fake counts a digit as one token.
    filler = "7" * (first["window"] - first["tokens"] - 300)
    began = time.time()
    turn = ask_ui(world, f"{MESSAGES[1]}. Ignore this: {filler}", session=session)
    _quiet(world)

    asked = [r for r in world.requests()[since:] if r.get("tokens")]
    story = [(r["opening"][:30], r["tokens"], r["window"], r["status"]) for r in asked]
    # An overflow is recorded before the prompt cache supplies the tools flag.
    assert {r["status"] for r in asked} == {200}, story
    titles = [r for r in asked if r["opening"].startswith(_TITLE_PROMPT)]
    assert titles and titles[0]["t"] > began, f"no title was in the way: {story}"
    full = max(r["tokens"] for r in asked if r["tools"])
    assert full <= first["window"] < full + titles[0]["tokens"], story
    assert turn.answer.strip() == "walrus", f"{turn}\n{story}\n{world.describe()}"
