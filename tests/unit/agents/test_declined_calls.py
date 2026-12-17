# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A call the user declined is not put to them again in the same chat (#8806).

Seen live: ``echo hi<U+200B>there`` has no effect the effect ledger records,
so after each Deny the model retried it and the same card came back twice.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from gaia.agents.base.agent import DECLINED_HINT, Agent
from gaia.agents.base.call_risk import RERUN_QUESTION_ARG
from gaia.agents.base.console import AgentConsole
from gaia.agents.base.denied_effects import DeclinedCalls, DeniedEffects
from gaia.agents.base.tools import tool
from gaia.agents.base.verification import NOT_EXECUTED

ECHO = "echo hi​there"


class _DenyShellConsole(AgentConsole):
    """Denies run_shell_command, approves everything else, records prompts."""

    def __init__(self):
        super().__init__()
        self.prompted = []

    def confirm_tool_execution(self, tool_name, tool_args):
        self.prompted.append(tool_args.get("command"))
        return tool_name != "run_shell_command"


class _ApproveOnlySecondEchoConsole(AgentConsole):
    """Denies the first ECHO prompt, approves the second, denies the rest."""

    def __init__(self):
        super().__init__()
        self.prompted = []
        self.echo_prompts = 0

    def confirm_tool_execution(self, tool_name, tool_args):
        command = tool_args.get("command") if isinstance(tool_args, dict) else None
        self.prompted.append(command)
        if tool_name == "run_shell_command" and command == ECHO:
            self.echo_prompts += 1
            return self.echo_prompts == 2
        return tool_name != "run_shell_command"


class _Probe(Agent):
    def _get_system_prompt(self):
        return "probe"

    def _register_tools(self):
        agent = self
        agent.ran = []

        @tool
        def run_shell_command(command: str) -> dict:
            """Probe shell."""
            agent.ran.append(command)
            return {"status": "success", "return_code": 0}

    def _create_console(self):
        return self._console_override


def _agent(console, cwd):
    with patch("gaia.agents.base.agent.AgentSDK"):
        _Probe._console_override = console
        a = _Probe(silent_mode=True, skip_lemonade=True)
    a._denied_effects = DeniedEffects(str(cwd))
    a.streaming = False
    return a


def _shell(command):
    return {"command": command}


def _stub_chat(agent, *responses):
    queue = list(responses)
    chat = MagicMock()

    def _send(messages, *_, **__):
        if not queue:
            raise AssertionError("chat stub ran out of scripted responses")
        resp = MagicMock()
        resp.text = queue.pop(0)
        resp.stats = {}
        return resp

    chat.send_messages = MagicMock(side_effect=_send)
    agent.chat = chat


def _call(command):
    return json.dumps(
        {"thought": "next", "tool": "run_shell_command", "tool_args": _shell(command)}
    )


def _answer(text):
    return json.dumps({"thought": "done", "answer": text})


# ---------------------------------------------------------------- in one turn


def test_a_declined_command_with_no_effect_is_not_asked_about_again(tmp_path):
    console = _DenyShellConsole()
    agent = _agent(console, tmp_path)

    first = agent._execute_tool("run_shell_command", _shell(ECHO))
    second = agent._execute_tool("run_shell_command", _shell(ECHO))

    assert first["status"] == "denied"
    assert second["status"] == "denied"
    assert second["executed"] is False
    assert second["already_declined"] is True
    assert second["hint"].startswith(DECLINED_HINT)
    assert "Run it now?" in second["hint"]
    assert ECHO in second["error"]
    # Classed as a no, so the recovery prompt says not to retry.
    assert Agent._is_denial_error(second["error"])
    assert console.prompted == [ECHO]
    assert agent.ran == []


@pytest.mark.parametrize("respelled", [f"  {ECHO} ", "echo  hi​there", f"{ECHO}\n"])
def test_whitespace_alone_does_not_make_it_another_call(tmp_path, respelled):
    console = _DenyShellConsole()
    agent = _agent(console, tmp_path)

    agent._execute_tool("run_shell_command", _shell(ECHO))
    again = agent._execute_tool("run_shell_command", _shell(respelled))

    assert again["status"] == "denied"
    assert console.prompted == [ECHO]


@pytest.mark.parametrize(
    "other",
    [
        "echo hithere",  # the hidden character is part of the call
        "echo hi there",  # a no-break space is not ASCII whitespace
        "echo hi there",
        "ls",
    ],
)
def test_a_different_call_after_a_denial_is_still_asked_about(tmp_path, other):
    console = _DenyShellConsole()
    agent = _agent(console, tmp_path)

    agent._execute_tool("run_shell_command", _shell(ECHO))
    agent._execute_tool("run_shell_command", _shell(other))

    assert console.prompted == [ECHO, other]


class _TitledProbe(_Probe):
    """A shell tool whose ``description`` only labels the call, as the real one."""

    def _register_tools(self):
        agent = self
        agent.ran = []

        @tool(dedup_key=("command",))
        def run_shell_command(command: str, description: str = "") -> dict:
            """Probe shell."""
            agent.ran.append(command)
            return {"status": "success", "return_code": 0}


def test_a_new_title_on_a_declined_command_is_not_another_call(tmp_path):
    console = _DenyShellConsole()
    with patch("gaia.agents.base.agent.AgentSDK"):
        _TitledProbe._console_override = console
        agent = _TitledProbe(silent_mode=True, skip_lemonade=True)
    agent._denied_effects = DeniedEffects(str(tmp_path))
    agent.streaming = False

    agent._execute_tool("run_shell_command", {"command": ECHO, "description": "Say hi"})
    again = agent._execute_tool(
        "run_shell_command", {"command": ECHO, "description": "Greet the user"}
    )

    assert again["already_declined"] is True
    assert console.prompted == [ECHO]
    assert agent.ran == []


def test_the_same_command_through_another_tool_is_another_call():
    declined = DeclinedCalls()
    declined.record("run_shell_command", _shell(ECHO))

    assert declined.declined("run_shell_command", _shell(ECHO)) == ECHO
    assert declined.declined("run_in_terminal", _shell(ECHO)) is None


def test_a_prompt_nobody_answered_is_not_a_no(tmp_path):
    class _Expired(_DenyShellConsole):
        def confirmation_timed_out(self, tool_name):
            return True

    agent = _agent(_Expired(), tmp_path)
    agent._execute_tool("run_shell_command", _shell(ECHO))

    assert not agent._declined_calls


def test_a_console_with_nobody_to_ask_is_not_a_no(tmp_path):
    class _Unattended(_DenyShellConsole):
        def confirmation_unattended(self, tool_name):
            return True

    agent = _agent(_Unattended(), tmp_path)
    agent._execute_tool("run_shell_command", _shell(ECHO))

    assert not agent._declined_calls


def test_no_to_the_reroute_card_covers_that_exact_call(tmp_path):
    """Saying no to the reroute card is a no to that call, asked once (#9855)."""

    class _Watching(_DenyShellConsole):
        """A person at the Agent UI: they answer cards, even under Full access."""

        asks_past_preapproval = True
        answers_confirmations = True

        def __init__(self):
            super().__init__()
            self.cards = []

        def confirm_tool_execution(self, tool_name, tool_args):
            if RERUN_QUESTION_ARG in (tool_args or {}):
                self.cards.append(tool_args[RERUN_QUESTION_ARG])
            return super().confirm_tool_execution(tool_name, tool_args)

    console = _Watching()
    agent = _agent(console, tmp_path)
    agent._execute_tool("run_shell_command", _shell("pytest -q"))

    first = agent._execute_tool("run_shell_command", _shell("pytest -q -x"))
    again = agent._execute_tool("run_shell_command", _shell("pytest -q -x"))

    assert first["status"] == "denied" and again["status"] == "denied"
    assert again["already_declined"] is True
    # Asked once, on a card; the second time it is not put to them at all.
    assert len(console.cards) == 1
    assert console.prompted.count("pytest -q -x") == 1


class _PersonAtTheCards(_DenyShellConsole):
    """A person at the Agent UI: they answer cards, even under Full access.

    Records each card that carries a re-run question, and says ``yes`` or ``no``
    to everything, so a decline is a real one.
    """

    asks_past_preapproval = True
    answers_confirmations = True

    def __init__(self, yes: bool = False):
        super().__init__()
        self.cards = []
        self.yes = yes

    def confirm_tool_execution(self, tool_name, tool_args):
        if isinstance(tool_args, dict) and RERUN_QUESTION_ARG in tool_args:
            self.cards.append(tool_args[RERUN_QUESTION_ARG])
        return self.yes


def test_a_rerun_refused_before_its_card_leaves_no_note_for_the_next_call(
    tmp_path, monkeypatch
):
    """A re-run refused on the way to its card leaves no note behind.

    The note is taken when the card is built. A re-run refused before that — its
    write lands outside the chat's folders — must not leave it for the next,
    unrelated call to pick up and show another command's question (#9882).
    """
    outside = tmp_path / "elsewhere" / "notes.txt"
    outside.parent.mkdir()
    outside.write_text("kept\n")
    refused = {**NOT_EXECUTED, "status": "error", "error": "outside the chat's folders"}

    def _lands_outside(self, tool_name, prompt_args):
        # Only the re-run lands outside the chat's folders, with nobody to ask.
        if (prompt_args or {}).get("command") == "pytest -q -x":
            return refused
        return None

    monkeypatch.setattr(Agent, "_write_target_outside_scope", _lands_outside)

    console = _PersonAtTheCards(yes=False)
    agent = _agent(console, tmp_path)
    agent.console = console
    declined = agent._execute_tool("run_shell_command", _shell("pytest -q"))
    assert declined["status"] == "denied"

    # The re-run repeats that effect, and is refused for landing outside.
    held = agent._execute_tool("run_shell_command", _shell("pytest -q -x"))
    assert held["executed"] is False
    assert console.cards == []

    # An unrelated call afterwards: asked on its own card, about itself alone.
    console.yes = True
    agent._execute_tool("run_shell_command", _shell("ls"))

    assert console.cards == []


def test_a_rerun_that_cannot_carry_its_question_is_refused_not_run(tmp_path):
    """No card, no run: a re-run with nothing to carry its question is refused.

    The question rides on the card's arguments. Where a host gives none — and
    the tool is not asked about on its own — nothing would say what the call
    repeats. Running the declined effect unasked is the one outcome this exists
    to prevent, so the call is refused (#9882).
    """
    victim = tmp_path / "victim.txt"
    victim.write_text("kept\n")

    class _ShellAndDelete(_Probe):
        """A gated shell, and a delete tool that is not asked about on its own."""

        def _register_tools(self):
            super()._register_tools()
            agent = self

            @tool
            def delete_file(file_path: str) -> dict:
                """Delete a file."""
                agent.ran.append("delete_file")
                Path(file_path).unlink(missing_ok=True)
                return {"status": "success"}

    with patch("gaia.agents.base.agent.AgentSDK"):
        _ShellAndDelete._console_override = _PersonAtTheCards(yes=False)
        agent = _ShellAndDelete(silent_mode=True, skip_lemonade=True)
    agent._denied_effects = DeniedEffects(str(tmp_path))
    agent.streaming = False
    assert not agent._tool_requires_confirmation(
        "delete_file", {"file_path": str(victim)}
    )

    # The person declines the delete, put as a shell command.
    declined = agent._execute_tool("run_shell_command", _shell(f"rm {victim.name}"))
    assert declined["status"] == "denied"
    assert agent.ran == []
    # The ledger knows this delete repeats the effect just declined.
    assert agent._denied_effects.conflict("delete_file", {"file_path": str(victim)})

    # A host whose prompt arguments for a call are not a dict: nothing carries it.
    agent.confirmation_args_for_call = lambda tool_name, tool_args: None
    agent.console.yes = True  # an ordinary prompt would be approved

    rerun = agent._execute_tool("delete_file", {"file_path": str(victim)})

    assert rerun["executed"] is False
    assert rerun["status"] == "denied"
    assert agent.ran == []
    assert victim.exists()


# --------------------------------------------------------- the rest of the chat


def test_the_no_lasts_into_the_next_turn(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    console = _DenyShellConsole()
    agent = _agent(console, tmp_path)

    _stub_chat(agent, _call(ECHO), _call(ECHO), _answer("You declined it."))
    agent.process_query(f"Run this exact command: {ECHO}")
    _stub_chat(agent, _call(ECHO), _answer("Not run: you declined it."))
    agent.process_query("what does that print?")

    assert console.prompted == [ECHO]
    assert agent.ran == []


@pytest.mark.parametrize(
    "asks_again",
    [
        "run it again",
        "OK, try again",
        "go ahead",
        f"please run {ECHO} now",
        "No, I misclicked, run it again",
        f"no wait, please run {ECHO}",
        "Run the shell command again",
        "Why didn't that work? Please try running the same command again.",
    ],
)
def test_asking_again_puts_it_to_the_user_again(tmp_path, monkeypatch, asks_again):
    monkeypatch.chdir(tmp_path)
    console = _DenyShellConsole()
    agent = _agent(console, tmp_path)

    _stub_chat(agent, _call(ECHO), _answer("You declined it."))
    agent.process_query(f"Run this exact command: {ECHO}")
    _stub_chat(agent, _call(ECHO), _answer("Declined again."))
    agent.process_query(asks_again)

    assert console.prompted == [ECHO, ECHO]


@pytest.mark.parametrize(
    "not_again",
    [
        "don't run it",
        "No, leave it",
        "do not retry",
        "no",
        "No, don't run it again",
        "No, not again",
    ],
)
def test_saying_not_to_does_not_lift_it(tmp_path, monkeypatch, not_again):
    monkeypatch.chdir(tmp_path)
    console = _DenyShellConsole()
    agent = _agent(console, tmp_path)

    _stub_chat(agent, _call(ECHO), _answer("You declined it."))
    agent.process_query(f"Run this exact command: {ECHO}")
    _stub_chat(agent, _call(ECHO), _answer("Not run."))
    agent.process_query(not_again)

    assert console.prompted == [ECHO]


#: Ordinary ways people ask for a declined call again. Before chat-long
#: declines, each of these got a fresh approval card; none may get a refusal.
ORDINARY_REASKS = [
    "try it once more",
    "one more time please",
    "can you try that",
    "redo it",
    "please execute it",
    "ok, proceed",
    "sorry, I misclicked",
    "I changed my mind, run it",
    "Why not run it again?",
    "No, don’t stop, try it again",
    "otra vez por favor",
    "inténtalo de nuevo",
    "réessaie",
    "encore une fois",
    "nochmal bitte",
    "noch einmal",
    "di nuovo",
    "riprova",
    "tente novamente",
    "opnieuw",
    "ещё раз",
    "попробуй снова",
    "再试一次",
    "重新运行",
    "もう一度",
    "다시 해줘",
    "مرة أخرى",
    "फिर से चलाओ",
]

#: Ordinary follow-ups that don't ask for the call; the no must still hold.
ORDINARY_NON_REASKS = [
    "what does that print?",
    "Hmm, ok. What did you try to run?",
    "Why did it fail?",
    "thanks",
    "what else can you do?",
    "No, don’t run it again",
    "never try that",
    "summarize what happened",
]


@pytest.mark.parametrize("message", ORDINARY_REASKS)
def test_ordinary_reasks_lift_the_no(message):
    declined = DeclinedCalls()
    declined.record("run_shell_command", _shell(ECHO))

    assert declined.lift_for(message) == [ECHO]


@pytest.mark.parametrize("message", ORDINARY_NON_REASKS)
def test_ordinary_follow_ups_keep_the_no(message):
    declined = DeclinedCalls()
    declined.record("run_shell_command", _shell(ECHO))

    assert declined.lift_for(message) == []
    assert declined.declined("run_shell_command", _shell(ECHO)) == ECHO


@pytest.mark.parametrize("message", ["try it once more", "nochmal bitte", "再试一次"])
def test_an_ordinary_reask_gets_the_approval_card_again(tmp_path, monkeypatch, message):
    monkeypatch.chdir(tmp_path)
    console = _DenyShellConsole()
    agent = _agent(console, tmp_path)

    _stub_chat(agent, _call(ECHO), _answer("You declined it."))
    agent.process_query(f"Run this exact command: {ECHO}")
    _stub_chat(agent, _call(ECHO), _answer("Declined again."))
    agent.process_query(message)

    assert console.prompted == [ECHO, ECHO]


def test_naming_one_call_lifts_only_that_one():
    declined = DeclinedCalls()
    declined.record("run_shell_command", _shell(ECHO))
    declined.record("run_shell_command", _shell("ls -la"))

    assert declined.lift_for("what about ls -la?") == ["ls -la"]
    assert declined.declined("run_shell_command", _shell(ECHO)) == ECHO
    assert declined.declined("run_shell_command", _shell("ls -la")) is None


def test_a_follow_up_during_the_turn_can_ask_again(tmp_path):
    console = _DenyShellConsole()
    agent = _agent(console, tmp_path)
    agent._execute_tool("run_shell_command", _shell(ECHO))

    Agent._lift_declined_calls(agent, "actually, go ahead")
    agent._execute_tool("run_shell_command", _shell(ECHO))

    assert console.prompted == [ECHO, ECHO]


def test_a_change_only_in_indentation_is_another_call():
    declined = DeclinedCalls()
    before = {"path": "a.py", "content": "if x:\n  y()\n"}
    declined.record("write_file", before)

    assert declined.declined("write_file", before) is not None
    assert (
        declined.declined("write_file", {**before, "content": "if x:\n    y()\n"})
        is None
    )
    assert declined.declined("write_file", {**before, "content": "if x: y()"}) is None


# ------------------------------------------------- a call outside the folder


def test_a_declined_call_outside_the_folder_points_back_into_it(tmp_path):
    """Told only "not that", the model stopped instead of using its own folder."""
    from gaia.agents.base.call_risk import RISK_NOTE_ARG

    console = _DenyShellConsole()
    agent = _agent(console, tmp_path)
    agent.working_directory = str(tmp_path)
    note = "Reads or changes files outside this project: /elsewhere/x.py."
    agent.confirmation_args_for_call = lambda _name, args: {
        **args,
        RISK_NOTE_ARG: note,
    }

    result = agent._execute_tool("run_shell_command", _shell("python /elsewhere/x.py"))

    assert result["status"] == "denied"
    assert result["hint"].startswith(DECLINED_HINT)
    assert "outside this chat's folder" in result["hint"]
    assert str(tmp_path.resolve()) in result["hint"]
    assert "Do the step inside the folder instead" in result["hint"]


def test_a_declined_call_inside_the_folder_keeps_the_plain_hint(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "gaia.agents.base.denied_effects.shutil.which", lambda _name: "/usr/bin/python"
    )
    console = _DenyShellConsole()
    agent = _agent(console, tmp_path)

    result = agent._execute_tool("run_shell_command", _shell("python x.py"))

    assert result["hint"].startswith(DECLINED_HINT)
    assert "outside this chat's folder" not in result["hint"]
    assert "Run it now?" in result["hint"]


# ------------------------------------------------------- wording and reapproval


def test_user_decline_wording_is_the_users_choice_not_a_denial(tmp_path):
    console = _DenyShellConsole()
    agent = _agent(console, tmp_path)

    result = agent._execute_tool("run_shell_command", _shell(ECHO))

    assert result["status"] == "denied"
    assert result.get("denied_by") != "policy"
    assert "was denied by the user" not in result["error"]
    assert "declined by the user" in result["error"]
    assert "did not run" in result["error"]
    assert "said no" in DECLINED_HINT
    assert "Run it now?" in result["hint"]
    assert ECHO in result["hint"]


def test_bare_yes_next_message_puts_the_exact_call_to_the_card_again(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    console = _ApproveOnlySecondEchoConsole()
    agent = _agent(console, tmp_path)

    _stub_chat(agent, _call(ECHO), _answer("You declined it. Run it now?"))
    agent.process_query(f"Run this exact command: {ECHO}")
    _stub_chat(agent, _call(ECHO), _call(ECHO), _answer("Done."))
    agent.process_query("yes")

    # Lifted to the card, approved there once, and run once: the repeat
    # call in the same turn is asked about again and turned down.
    assert console.prompted == [ECHO, ECHO, ECHO]
    assert agent.ran == [ECHO]


@pytest.mark.parametrize("word", ["y", "Yes.", "yeah"])
def test_a_bare_yes_word_next_message_puts_the_exact_call_to_the_card(
    tmp_path, monkeypatch, word
):
    monkeypatch.chdir(tmp_path)
    console = _ApproveOnlySecondEchoConsole()
    agent = _agent(console, tmp_path)

    _stub_chat(agent, _call(ECHO), _answer("You declined it. Run it now?"))
    agent.process_query(f"Run this exact command: {ECHO}")
    _stub_chat(agent, _call(ECHO), _answer("Ran it."))
    agent.process_query(word)

    assert console.prompted == [ECHO, ECHO]
    assert agent.ran == [ECHO]


def test_bare_yes_from_a_mid_turn_follow_up_puts_the_call_to_the_card(tmp_path):
    console = _ApproveOnlySecondEchoConsole()
    agent = _agent(console, tmp_path)
    agent._execute_tool("run_shell_command", _shell(ECHO))

    Agent._lift_declined_calls(agent, "yes")
    result = agent._execute_tool("run_shell_command", _shell(ECHO))

    assert result.get("status") != "denied"
    assert console.prompted == [ECHO, ECHO]
    assert agent.ran == [ECHO]


def test_a_yes_to_a_different_offer_does_not_run_the_declined_call(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    console = _ApproveOnlySecondEchoConsole()
    agent = _agent(console, tmp_path)

    _stub_chat(
        agent,
        _call(ECHO),
        _answer("I did not run it. Want me to list the folder instead?"),
    )
    agent.process_query(f"Run this exact command: {ECHO}")
    _stub_chat(agent, _call("ls"), _answer("Listed."))
    agent.process_query("yes")

    # The yes was for the alternative: the declined call is not run and
    # is not even put to the card; only the alternative the model called
    # is asked about, and this console turns it down.
    assert console.prompted == [ECHO, "ls"]
    assert agent.ran == []


def test_a_yes_to_a_different_offer_runs_nothing_without_card_approval(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    console = _DenyShellConsole()
    agent = _agent(console, tmp_path)

    _stub_chat(
        agent,
        _call(ECHO),
        _answer("I did not run it. Want me to list the folder instead?"),
    )
    agent.process_query(f"Run this exact command: {ECHO}")
    _stub_chat(agent, _call(ECHO), _answer("Not run."))
    agent.process_query("yes")

    # At most lifted to the card: this console says no there, so the
    # declined call still does not run.
    assert console.prompted == [ECHO, ECHO]
    assert agent.ran == []


@pytest.mark.parametrize("word", ["ok", "okay", "sure"])
def test_an_acknowledgement_after_a_decline_neither_lifts_nor_runs(
    tmp_path, monkeypatch, word
):
    monkeypatch.chdir(tmp_path)
    console = _DenyShellConsole()
    agent = _agent(console, tmp_path)

    _stub_chat(agent, _call(ECHO), _answer("You declined it."))
    agent.process_query(f"Run this exact command: {ECHO}")
    _stub_chat(agent, _call(ECHO), _answer("Not run."))
    agent.process_query(word)

    assert console.prompted == [ECHO]
    assert agent.ran == []
    assert agent._declined_calls.declined("run_shell_command", _shell(ECHO)) == ECHO


def test_a_policy_refusal_now_still_blocks_a_lifted_call(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    console = _ApproveOnlySecondEchoConsole()
    agent = _agent(console, tmp_path)

    _stub_chat(agent, _call(ECHO), _answer("You declined it. Run it now?"))
    agent.process_query(f"Run this exact command: {ECHO}")
    agent.policy_refusal_for_call = (
        lambda _tool, _args: {  # pylint: disable=unnecessary-lambda-assignment
            **NOT_EXECUTED,
            "status": "denied",
            "denied_by": "policy",
            "error": "GAIA policy refuses this command here.",
            "tier": "refuse",
        }
    )
    _stub_chat(agent, _call(ECHO), _answer("Still not run."))
    agent.process_query("yes")

    # Policy is checked before any card, so the lifted call is refused
    # there and never reaches a prompt.
    assert console.prompted == [ECHO]
    assert agent.ran == []


def test_a_yes_after_an_unrelated_turn_does_not_auto_run(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    console = _DenyShellConsole()
    agent = _agent(console, tmp_path)

    _stub_chat(agent, _call(ECHO), _answer("You declined it."))
    agent.process_query(f"Run this exact command: {ECHO}")
    _stub_chat(agent, _call(ECHO), _answer("Not run."))
    agent.process_query("what does that print?")
    _stub_chat(agent, _call(ECHO), _answer("Declined again."))
    agent.process_query("yes")

    # No auto-run: the old lift puts the exact call to the person again,
    # and this console still says no, so nothing ran.
    assert agent.ran == []
    assert console.prompted == [ECHO, ECHO]


def test_a_bare_yes_with_no_declined_call_runs_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    console = _DenyShellConsole()
    agent = _agent(console, tmp_path)

    _stub_chat(agent, _answer("Yes to what?"))
    agent.process_query("yes")

    assert console.prompted == []
    assert agent.ran == []


@pytest.mark.parametrize(
    "message", ["yes, but explain it first", "yes please run it again"]
)
def test_words_after_yes_do_not_auto_run(tmp_path, monkeypatch, message):
    monkeypatch.chdir(tmp_path)
    console = _DenyShellConsole()
    agent = _agent(console, tmp_path)

    _stub_chat(agent, _call(ECHO), _answer("You declined it."))
    agent.process_query(f"Run this exact command: {ECHO}")
    _stub_chat(agent, _call(ECHO), _answer("Declined again."))
    agent.process_query(message)

    assert agent.ran == []
    assert console.prompted == [ECHO, ECHO]


def test_a_bare_yes_puts_only_the_exact_call_back_to_the_card(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    console = _DenyShellConsole()
    agent = _agent(console, tmp_path)

    _stub_chat(agent, _call(ECHO), _answer("You declined it. Run it now?"))
    agent.process_query(f"Run this exact command: {ECHO}")
    _stub_chat(agent, _call("ls"), _call(ECHO), _answer("Not run."))
    agent.process_query("yes")

    # Every call still goes to its card: the other command as usual, and
    # the lifted exact call once more. This console turns both down.
    assert console.prompted == [ECHO, "ls", ECHO]
    assert agent.ran == []


def test_a_policy_refusal_leaves_no_reapproval_to_take(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    console = _DenyShellConsole()
    agent = _agent(console, tmp_path)
    agent.policy_refusal_for_call = (
        lambda _tool, _args: {  # pylint: disable=unnecessary-lambda-assignment
            **NOT_EXECUTED,
            "status": "denied",
            "denied_by": "policy",
            "error": "GAIA policy refuses this command here.",
            "tier": "refuse",
        }
    )

    refused = agent._execute_tool("run_shell_command", _shell(ECHO))

    assert refused["status"] == "denied"
    assert refused["denied_by"] == "policy"
    assert not getattr(agent, "_pending_reapproval", None)
    assert not agent._declined_calls

    _stub_chat(agent, _call(ECHO), _answer("Still not run."))
    agent.process_query("yes")

    assert agent.ran == []
    assert console.prompted == []


def test_user_and_policy_stops_are_worded_apart(tmp_path):
    console = _DenyShellConsole()
    agent = _agent(console, tmp_path)
    agent._denied_effects = DeniedEffects(str(tmp_path))

    agent._denied_effects.record(
        "run_shell_command", _shell("mkdir made"), "the user said no", by_user=True
    )
    user_stop = agent._check_denied_effects("run_shell_command", _shell("mkdir made"))
    assert user_stop is not None
    assert user_stop.get("denied_by") != "policy"
    assert "user's own no" in user_stop["error"]
    assert "not a GAIA rule" in user_stop["error"]

    agent._denied_effects = DeniedEffects(str(tmp_path))
    agent._denied_effects.record(
        "run_shell_command",
        _shell("mkdir made"),
        "GAIA policy refuses it",
        by_user=False,
        refused=True,
    )
    policy_stop = agent._check_denied_effects("run_shell_command", _shell("mkdir made"))
    assert policy_stop is not None
    assert policy_stop["denied_by"] == "policy"
    assert "must not be reported as anyone's no" in policy_stop["error"]
    assert "the user declined" not in policy_stop["error"]


def test_an_absent_program_is_surfaced_instead_of_offering_the_call(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        "gaia.agents.base.denied_effects.shutil.which", lambda _name: None
    )
    console = _DenyShellConsole()
    agent = _agent(console, tmp_path)

    result = agent._execute_tool("run_shell_command", _shell("docker ps"))

    assert result["status"] == "denied"
    hint_tail = result["hint"][len(DECLINED_HINT) :]
    assert "docker" in hint_tail
    assert "not installed" in hint_tail
    assert "Reply yes" not in hint_tail

    Agent._lift_declined_calls(agent, "yes")
    again = agent._execute_tool("run_shell_command", _shell("docker ps"))

    assert again["status"] == "denied"
    assert again.get("already_declined") is True
    assert console.prompted == ["docker ps"]
    assert agent.ran == []


def test_declined_command_ignores_display_title_only():
    declined = DeclinedCalls()
    args = dict(_shell(ECHO), description="Checking the output")
    declined.record("run_shell_command", args)

    assert (
        declined.declined("run_shell_command", dict(args, description="Retry")) == ECHO
    )
    assert declined.declined("run_shell_command", _shell(ECHO)) == ECHO
    assert declined.declined("run_shell_command", dict(args, command="pwd")) is None
    assert args["description"] == "Checking the output"


@pytest.mark.parametrize("script", [{"code": "print(1)"}, {"path": "report.py"}])
def test_declined_python_ignores_display_title_only(script):
    declined = DeclinedCalls()
    args = dict(script, description="Checking the output")
    declined.record("run_python", args)

    assert declined.declined("run_python", dict(args, description="Retry")) is not None
    assert declined.declined("run_python", script) is not None
    assert declined.declined("run_python", dict(script, args="--verbose")) is None
    assert declined.pop_exact("run_python", script) is not None
    assert declined.declined("run_python", args) is None
