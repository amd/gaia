# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""What a chat says when the model server stops answering.

A cloud chat on an installed GAIA answered "Couldn't reach the local LLM ...
Lemonade Server is not installed. Run `gaia init` ...": a terminal command, a
false "not installed", and a cloud model called local.
"""

import pytest

from gaia.llm import lemonade_launcher
from gaia.llm.providers.lemonade import (
    LemonadeNetworkError,
    LemonadeServerUnreachableError,
)
from gaia.llm.surface_hints import (
    APP_OTHER_SERVER_DOWN_HINT,
    APP_OTHER_SERVER_START_HINT,
    APP_SERVER_DOWN_HINT,
)
from gaia.ui.database import ChatDatabase

from .test_spending_failed_turns import FLASH, _stream_turn, _StreamAgent

_NOT_INSTALLED = (
    "Lemonade Server is not installed. Run `gaia init` to install it, or set "
    "LEMONADE_SERVER_PATH to an existing install."
)


@pytest.fixture
def db():
    database = ChatDatabase(":memory:")
    yield database
    database.close()


@pytest.fixture
def no_install_found(monkeypatch):
    """The host has no Lemonade install to describe, as on the tester's PC."""
    monkeypatch.setattr(
        lemonade_launcher,
        "describe_start_hint",
        lambda *a, **k: lemonade_launcher.StartHint(instruction=_NOT_INSTALLED),
    )


@pytest.mark.parametrize("ours", [True, False])
def test_an_app_is_never_given_a_terminal_command(monkeypatch, no_install_found, ours):
    monkeypatch.setattr(lemonade_launcher, "gaia_runs_lemonade", lambda *a: ours)

    advice = lemonade_launcher.server_down_advice()

    assert advice == (APP_SERVER_DOWN_HINT if ours else APP_OTHER_SERVER_DOWN_HINT)
    assert "`" not in advice and "gaia init" not in advice
    assert "not installed" not in advice


@pytest.mark.parametrize(
    "failure", [LemonadeNetworkError(), LemonadeServerUnreachableError()]
)
def test_the_sidecar_never_names_a_command_or_a_missing_install(
    monkeypatch, no_install_found, failure
):
    stdio = pytest.importorskip("gaia_reference.stdio")
    monkeypatch.setattr(lemonade_launcher, "gaia_runs_lemonade", lambda *a: False)

    message = stdio.model_server_message(failure, "agent_ui")

    assert "not installed" not in message
    assert "`" not in message and "gaia init" not in message
    assert "local LLM" not in message
    assert "send" in message.lower() and "message again" in message


def test_the_sidecar_says_a_server_that_refuses_is_not_answering(monkeypatch):
    stdio = pytest.importorskip("gaia_reference.stdio")
    monkeypatch.setattr(lemonade_launcher, "gaia_runs_lemonade", lambda *a: False)

    message = stdio.model_server_message(LemonadeServerUnreachableError(), "agent_ui")

    assert "model server isn't answering" in message


def test_a_failed_request_to_a_running_server_says_to_send_again_first(monkeypatch):
    """This error also covers a server that answered with a failure: it is up,
    so "isn't answering, start it" would be wrong."""
    stdio = pytest.importorskip("gaia_reference.stdio")
    monkeypatch.setattr(lemonade_launcher, "gaia_runs_lemonade", lambda *a: False)

    message = stdio.model_server_message(LemonadeNetworkError(), "agent_ui")

    assert "isn't answering" not in message
    assert "send your message again" in message
    assert "If it keeps failing" in message
    assert message.index("send your message again") < message.index("Start it")
    assert message.endswith(f"{APP_OTHER_SERVER_START_HINT}.")


@pytest.mark.parametrize("surface", ["tui", "cli", "service"])
@pytest.mark.parametrize(
    "failure", [LemonadeNetworkError(), LemonadeServerUnreachableError()]
)
def test_a_terminal_gets_the_hosts_start_instruction_for_a_server_gaia_cant_own(
    monkeypatch, failure, surface
):
    stdio = pytest.importorskip("gaia_reference.stdio")
    resolved = "Run: lemond ./ --port 13399"
    monkeypatch.setattr(
        lemonade_launcher,
        "describe_start_hint",
        lambda *a, **k: lemonade_launcher.StartHint(
            instruction=resolved, command="lemond"
        ),
    )
    monkeypatch.setattr(lemonade_launcher, "gaia_runs_lemonade", lambda *a: False)

    message = stdio.model_server_message(failure, surface)

    assert message.endswith(resolved)
    assert APP_OTHER_SERVER_START_HINT not in message


def test_gaias_own_server_gets_no_start_instruction_on_a_terminal(monkeypatch):
    stdio = pytest.importorskip("gaia_reference.stdio")
    monkeypatch.setattr(
        lemonade_launcher,
        "describe_start_hint",
        lambda *a, **k: lemonade_launcher.StartHint(instruction="Run: lemond"),
    )
    monkeypatch.setattr(lemonade_launcher, "gaia_runs_lemonade", lambda *a: True)

    message = stdio.model_server_message(LemonadeNetworkError(), "tui")

    assert message == LemonadeNetworkError.user_message


def test_a_server_down_reply_keeps_its_cause_and_text_on_reload(db):
    """The saved failure code reaches the UI after a reload, with the reply text."""
    from gaia.llm.providers.lemonade import MODEL_SERVER_DOWN
    from gaia.ui.utils import message_to_response

    content = (
        "The local model server at 127.0.0.1:13305 isn't answering. "
        "Start the model server, then send the message again."
    )
    sid = db.create_session(agent_type="gaia")["id"]
    mid = db.upsert_message(
        sid, None, "assistant", content, failed=True, failure=MODEL_SERVER_DOWN
    )

    [saved] = [m for m in db.get_messages(sid) if m["id"] == mid]
    assert saved["failure"] == MODEL_SERVER_DOWN
    assert saved["content"] == content

    response = message_to_response(saved)
    assert response.failed is True
    assert response.failure == MODEL_SERVER_DOWN
    assert response.content == content


class _RelayedFailure(_StreamAgent):
    """A turn the relay ended with the sidecar's terminal error."""

    def process_query(self, message):
        self.calls += 1
        self.console._emit(
            {
                "type": "agent_error",
                "content": LemonadeNetworkError.user_message,
                "fatal": True,
            }
        )
        return {"result": ""}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "model, local", [(FLASH, False), ("Gemma-4-E4B-it-GGUF", True)]
)
async def test_a_cloud_chat_is_not_told_its_model_is_local(
    db, model, local, monkeypatch
):
    monkeypatch.setattr(
        "gaia.llm.lemonade_client.configured_lemonade_url", lambda: None
    )
    events = await _stream_turn(db, model, _RelayedFailure(model, fail=False))

    [error] = [e for e in events if e.get("type") == "agent_error"]
    assert ("local LLM" in error["content"]) is local
    assert ("GAIA's AI engine" in error["content"]) is not local
