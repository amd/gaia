# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Every "Lemonade is not reachable" message tells the user how to start it.

The start instruction must come from ``describe_start_hint()``, which resolves
the host's actual install. The legacy ``lemonade-server serve`` CLI was removed
in Lemonade 10.7/10.8, so a hard-coded copy of it sends users to a command
their machine does not have.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

pytest.importorskip("gaiapy")

from fastapi.testclient import TestClient  # noqa: E402
from gaia_reference import server as server_mod  # noqa: E402
from gaia_reference import stdio as stdio_mod  # noqa: E402
from gaiapy import caller_auth  # noqa: E402

from gaia.agents.base import model_switch  # noqa: E402
from gaia.llm.lemonade_launcher import StartHint  # noqa: E402

_REMOVED_CLI = "lemonade-server serve"
_REMOVED_PULL_CLI = "lemonade-server pull"
_INSTRUCTION = "Run: lemond --port 13305"
_PULL_INSTRUCTION = "Run: lemonade pull Gemma-4-E4B-it-GGUF"


@pytest.fixture
def start_hint(monkeypatch):
    monkeypatch.setattr(
        "gaia.llm.lemonade_launcher.describe_start_hint",
        lambda *a, **k: StartHint(instruction=_INSTRUCTION, command="lemond"),
    )


def _init_body(monkeypatch):
    caller_auth.reset()
    monkeypatch.delenv(caller_auth.TOKEN_FILE_ENV_VAR, raising=False)
    monkeypatch.delenv(caller_auth.TOKEN_ENV_VAR, raising=False)
    monkeypatch.setenv(caller_auth.ALLOW_NO_TOKEN_ENV_VAR, "1")
    monkeypatch.setattr(
        server_mod,
        "_probe_lemonade",
        lambda: {
            "base_url": "http://127.0.0.1:13305/api/v1",
            "reachable": False,
            "version": None,
            "present": False,
            "ctx_size": None,
            "model_id": "Gemma-4-E4B-it-GGUF",
        },
    )
    try:
        client = TestClient(server_mod.build_app(), base_url="http://127.0.0.1:8141")
        response = client.get("/v1/gaia/init")
    finally:
        caller_auth.reset()
    assert response.status_code == 503
    return response.json()


def _missing_model_hint(monkeypatch, pull):
    monkeypatch.setattr(
        "gaia.llm.lemonade_launcher.describe_client_hint", lambda *a, **k: pull
    )
    monkeypatch.setattr(
        server_mod,
        "_probe_lemonade",
        lambda: {
            "base_url": "http://127.0.0.1:13305/api/v1",
            "reachable": True,
            "version": server_mod.LEMONADE_MIN_VERSION,
            "present": False,
            "ctx_size": None,
            "model_id": "Gemma-4-E4B-it-GGUF",
        },
    )
    client = TestClient(server_mod.build_app(), base_url="http://127.0.0.1:8141")
    caller_auth.reset()
    monkeypatch.delenv(caller_auth.TOKEN_FILE_ENV_VAR, raising=False)
    monkeypatch.delenv(caller_auth.TOKEN_ENV_VAR, raising=False)
    monkeypatch.setenv(caller_auth.ALLOW_NO_TOKEN_ENV_VAR, "1")
    try:
        return client.get("/v1/gaia/init").json()["hint"]
    finally:
        caller_auth.reset()


def test_a_missing_model_is_said_once_when_no_client_was_found(monkeypatch):
    no_client = (
        "Gemma-4-E4B-it-GGUF is not downloaded, and no Lemonade client CLI was "
        "found to do it — see https://lemonade-server.ai."
    )
    hint = _missing_model_hint(monkeypatch, StartHint(instruction=no_client))

    assert hint == no_client
    assert hint.count("is not downloaded") == 1


def test_a_missing_model_names_the_pull_command_when_there_is_one(monkeypatch):
    pull = StartHint(instruction=_PULL_INSTRUCTION, command="lemonade pull")
    hint = _missing_model_hint(monkeypatch, pull)

    assert hint == (
        f"The model Gemma-4-E4B-it-GGUF is not downloaded. {_PULL_INSTRUCTION}, "
        "then re-check."
    )


def test_init_hint_names_the_host_start_instruction(monkeypatch, start_hint):
    hint = _init_body(monkeypatch)["hint"]

    assert _REMOVED_CLI not in hint
    assert "http://127.0.0.1:13305/api/v1" in hint
    assert f"{_INSTRUCTION}." in hint
    assert "LEMONADE_BASE_URL" in hint
    assert server_mod._DOCS_URL in hint


def test_init_hint_never_names_the_removed_cli_unpatched(monkeypatch):
    """Whatever this host has installed, the hint is not the hard-coded CLI."""
    hint = _init_body(monkeypatch)["hint"]

    assert hint.startswith("Local Lemonade Server is not reachable")
    assert "Start it with `lemonade-server serve`" not in hint


@pytest.mark.parametrize("surface", ["agent_ui", "tui", "cli", "service"])
@pytest.mark.parametrize("gaias_own", [True, False])
def test_server_run_error_is_classified(start_hint, monkeypatch, gaias_own, surface):
    monkeypatch.setattr(
        "gaia.llm.lemonade_launcher.gaia_runs_lemonade", lambda *a: gaias_own
    )
    detail = server_mod._terminal_error_detail(
        ConnectionError("Max retries exceeded ... Connection refused"), surface
    )

    assert ("local LLM" in detail) is gaias_own
    assert "Max retries" not in detail
    # A terminal gets this machine's start instruction; the Agent UI never a command.
    terminal = surface != "agent_ui"
    assert (_INSTRUCTION in detail) is (terminal and not gaias_own)
    assert ("Start it the way you usually do" in detail) is not (terminal or gaias_own)


def _fake_agent():
    """Enough agent for `_apply_local_switch` to reach its unknown-model raise."""
    config = SimpleNamespace(base_url="http://127.0.0.1:13305/api/v1")
    return SimpleNamespace(chat=SimpleNamespace(config=config))


def test_unknown_model_error_names_the_host_pull_instruction(monkeypatch):
    """`/model <unknown>` with nothing downloaded resolves the client, too.

    The "no models" branch used to hard-code ``lemonade-server pull``, the
    other half of the CLI Lemonade 10.7/10.8 removed.
    """
    monkeypatch.setattr(model_switch, "_lemonade_models", lambda base_url: [])
    monkeypatch.setattr(
        model_switch,
        "describe_client_hint",
        lambda action, model: StartHint(
            instruction=f"Run: lemonade {action} {model}.",
            command=f"lemonade {action} {model}",
        ),
    )

    with pytest.raises(RuntimeError) as exc:
        stdio_mod._apply_local_switch(_fake_agent(), "Gemma-4-E4B-it-GGUF")

    detail = str(exc.value)
    assert _REMOVED_PULL_CLI not in detail
    assert f"(none — {_PULL_INSTRUCTION})." in detail


def test_unknown_model_error_is_resolved_not_hard_coded(monkeypatch):
    """Unpatched, the branch still goes through the resolver.

    A legacy host legitimately resolves to ``lemonade-server pull``, so the
    tell is not that command's absence — it is that the model name is
    substituted. The hard-coded copy emitted a literal ``<model>``.
    """
    monkeypatch.setattr(model_switch, "_lemonade_models", lambda base_url: [])

    with pytest.raises(RuntimeError) as exc:
        stdio_mod._apply_local_switch(_fake_agent(), "Gemma-4-E4B-it-GGUF")

    detail = str(exc.value)
    assert "<model>" not in detail
    assert detail.count("Gemma-4-E4B-it-GGUF") == 2  # the ask, and the fix


def test_instruction_is_punctuated_once(monkeypatch):
    from gaia.agents.base.readiness import start_advice

    monkeypatch.setattr(
        "gaia.llm.lemonade_launcher.describe_start_hint",
        lambda *a, **k: StartHint(instruction="Start the app, then retry."),
    )

    assert start_advice().endswith("Start the app, then retry.")
    assert not start_advice().endswith("retry..")


def test_instruction_gets_a_period_when_the_hint_has_none(monkeypatch):
    """A bare-command hint (the common non-macOS case) still ends one sentence."""
    from gaia.agents.base.readiness import start_advice

    monkeypatch.setattr(
        "gaia.llm.lemonade_launcher.describe_start_hint",
        lambda *a, **k: StartHint(instruction=_INSTRUCTION, command="lemond"),
    )

    assert start_advice().endswith(f"{_INSTRUCTION}.")
