# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A follow-up message makes the model read only what is new (#11257).

Three messages in one Agent UI chat, through the real backend, daemon and
gaiacpp, against a fake model server that remembers prompts the way each engine
does. Everything GAIA sends around a message (the chat title, the check for a
multi-stage task) reaches that server too, so a request that pushes the chat out
of its memory, or a history the engine can't continue from, shows up as the next
message reading the whole chat again.
"""

from __future__ import annotations

import time
from typing import Any, Dict, List

import pytest

from tests.integration.harness_contract.surfaces import ask_ui, ui_session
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

#: Model, and the llama.cpp slots its server has (0: another engine).
ENGINES = {
    "loom": ("Qwen4-35B-A3B-Loom", 0),
    "npu": ("gemma4-it-e4b-FLM", 0),
    "one-slot": ("Qwen3.5-4B-GGUF", 1),
    "two-slots": ("Qwen3.5-4B-GGUF", 2),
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
    model, slots = ENGINES[request.param]
    made = World(
        _world_base(tmp_path_factory) / f"follow-up-{request.param}",
        src=SRC,
        source_agent=False,
    )
    made.harness = "gaiacpp"
    try:
        made.configure(default_model=model, last_model=model, flagship_agent="gaiacpp")
        made.mark_agent_installed()
        made.start_model_server(
            models=[model, EMBEDDER],
            FAKE_LEMONADE_PROMPT_CACHE="1",
            FAKE_LEMONADE_SLOTS=str(slots),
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
    elif title or engine != "two-slots":
        assert titles == [1, 0, 0], "one title request is enough"
    assert named == (title if title and engine != "one-slot" else MESSAGES[0])
