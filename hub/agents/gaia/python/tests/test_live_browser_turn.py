# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A turn that opens a page in the live browser must be able to act on it.

The real flagship on Gemma's feature tier, with a scripted model, a fake browser
and fixed retrieval scores.
"""

import numpy as np
import pytest

from gaia.agents.base.model_features import TIER_ENV

URL = "http://127.0.0.1:56326/index.html"
REQUEST = (
    f"Open {URL} in the browser, click the button that reveals the code word, "
    "and tell me the code word in capital letters."
)


class _FakeBrowser:
    where = "Headless browser"
    started = True

    def __init__(self, **_kwargs):
        self.generation = 0
        self.text = "The code word is hidden."

    def start(self):
        pass

    def close(self):
        pass

    def snapshot(self):
        self.generation += 1
        ref = f"g{self.generation}e1"
        return {
            "url": URL,
            "title": "Vault",
            "elements": [{"ref": ref, "role": "button", "name": "Reveal"}],
            "text": self.text,
        }

    def goto(self, _url):
        return self.snapshot()

    def click(self, _ref):
        self.text = "The code word is copper481."
        return self.snapshot()


@pytest.fixture
def browser_chat(make_flagship, monkeypatch):
    """Build a chat whose retrieval scores only the tools it is given."""
    from gaia.browser import driver

    monkeypatch.setenv(TIER_ENV, "compact")
    monkeypatch.setenv("GAIA_BROWSER_ALLOW_PRIVATE", "1")
    monkeypatch.setattr(driver, "installed", lambda: True)
    monkeypatch.setattr(driver, "PlaywrightDriver", _FakeBrowser)

    def build(*retrieved):
        agent, model, _doc = make_flagship()

        def embed(text):
            hit = text == REQUEST or text.split(":")[0] in retrieved
            return np.array([1.0, 0.0] if hit else [0.0, 1.0], dtype=np.float32)

        agent.tool_loader._embed_fn = embed
        agent.tool_loader._embed_batch_fn = lambda texts: np.stack(
            [embed(t) for t in texts]
        )
        return agent, model

    return build


def _run(agent, model, *script):
    model.script[:] = [
        (
            {"id": f"c{i}", "name": step[0], "args": step[1]}
            if isinstance(step, tuple)
            else step
        )
        for i, step in enumerate(script)
    ]
    agent.conversation_history.prepare(agent, REQUEST)
    return agent.process_query(REQUEST)["result"]


def _offered(request):
    return {tool["function"]["name"] for tool in request[1]}


@pytest.mark.parametrize(
    "retrieved", ["browser_open", "browser_snapshot", "browser_login", "browser_find"]
)
def test_every_step_of_a_browser_turn_can_click(browser_chat, retrieved):
    agent, model = browser_chat(retrieved)
    _run(
        agent,
        model,
        ("browser_open", {"url": URL}),
        ("browser_snapshot", {}),
        ("browser_click", {"ref": "g2e1"}),
        "The code word is COPPER481.",
    )
    assert len(model.requests) == 4
    for request in model.requests:
        assert {
            "browser_open",
            "browser_snapshot",
            "browser_click",
            "browser_type",
        } <= _offered(request)


def test_a_turn_without_a_browser_tool_gets_none_of_them(browser_chat):
    agent, model = browser_chat("read_clipboard")
    _run(agent, model, ("fetch_page", {"url": URL}), "I could not read it.")
    offered = _offered(model.requests[0])
    assert "read_clipboard" in offered
    assert not [name for name in offered if name.startswith("browser_")]


def test_a_page_read_in_the_browser_is_not_fetched_again(browser_chat):
    """The forced ``fetch_page`` was refused, and its error replaced the answer."""
    agent, model = browser_chat("browser_open")
    answer = _run(
        agent,
        model,
        ("browser_open", {"url": URL}),
        ("browser_click", {"ref": "g1e1"}),
        "The code word is COPPER481.",
    )
    assert "COPPER481" in answer
    assert [c["tool"] for c in agent._turn_tool_executions] == [
        "browser_open",
        "browser_click",
    ]


def test_a_refused_fetch_of_the_open_page_points_back_to_the_browser(browser_chat):
    agent, model = browser_chat("browser_open")
    _run(
        agent,
        model,
        ("browser_open", {"url": URL}),
        ("fetch_page", {"url": URL}),
        "Done.",
    )
    refusal = [m for m in model.requests[-1][0] if m["role"] == "tool"][-1]["content"]
    assert "private/reserved IP" in refusal
    assert "browser_snapshot" in refusal and "browser_click" in refusal


@pytest.mark.parametrize("elsewhere", ["http://10.0.0.5/", "http://127.0.0.1:8080/"])
def test_a_refused_fetch_elsewhere_says_nothing_about_the_browser(
    browser_chat, elsewhere
):
    agent, model = browser_chat("browser_open")
    _run(
        agent,
        model,
        ("browser_open", {"url": URL}),
        ("fetch_page", {"url": elsewhere}),
        "Done.",
    )
    refusal = [m for m in model.requests[-1][0] if m["role"] == "tool"][-1]["content"]
    assert "private/reserved IP" in refusal and "browser_" not in refusal
