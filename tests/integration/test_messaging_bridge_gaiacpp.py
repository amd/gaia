# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A Slack conversation answered by the real gaiacpp over a stand-in model server.

Only the model and Slack's API are stand-ins: the adapter finds and starts the
agent the settings choose, and the approval travels back through the real wire.
Needs a built gaiacpp: ``GAIA_TEST_GAIACPP``, or a build under ``cpp/build``.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from gaia import config as gaia_config
from gaia.daemon import client as daemon_client
from gaia.daemon import instance as daemon_instance
from gaia.messaging import bridge
from gaia.messaging.slack import adapter as slack
from tests.integration.harness_contract.world import FAKE_SERVER, gaiacpp_binary

MODEL = "Gemma-4-E4B-it-GGUF"
USER, TEAM = "U024BE7LH", "T01TEAM"


def _call(name, **arguments):
    return [{"name": name, "arguments": arguments}]


_SCRIPT = [
    {
        "when": "record my greeting",
        "tool_calls": _call(
            "text_to_speech", text="Good morning", output_path="{work}/hello.wav"
        ),
        "then": "Greeting turn finished.",
        "echo_results": True,
    },
    {
        "when": "draw a greeting",
        "tool_calls": _call(
            "generate_image", prompt="A blue tulip", output_path="{work}/flower.png"
        ),
        "then": "Drawing turn finished.",
        "echo_results": True,
    },
    {"when": "say hello", "then": "Hello from the scripted model."},
    {
        "when": "write the report",
        "tool_calls": _call("file_write", path="report.md", content="# Report\n"),
        "then": "The report is written.",
    },
    {
        "when": "change a missing line",
        "tool_calls": _call(
            "file_edit", path="kept.md", old_string="not there", new_string="x"
        ),
        "then": "That line is not in the file.",
    },
    {
        "when": "open the shared file",
        "tool_calls": _call("file_read", path="{inbox}/F1_notes.txt"),
        "then": "Read it.",
        "echo_results": True,
    },
    {
        "when": "what theme",
        "tool_calls": _call("app_help", topic="turn on dark mode"),
        "then": "Here is how.",
        "echo_results": True,
    },
    {"when": "take your time", "delay": 60, "then": "Too late."},
]


class Web:
    """Slack's API, recorded."""

    def __init__(self):
        self.posted, self.updated, self.uploads = [], [], []

    def auth_test(self):
        return {"ok": True, "team_id": TEAM, "user": "gaia", "user_id": "U0BOT"}

    def chat_postMessage(self, **kwargs):  # noqa: N802 - Slack's name
        ts = f"{len(self.posted) + 1}.000"
        self.posted.append({**kwargs, "ts": ts})
        return {"ok": True, "ts": ts}

    def chat_update(self, **kwargs):
        self.updated.append(kwargs)
        return {"ok": True}

    def files_upload_v2(self, **kwargs):
        self.uploads.append(kwargs)
        return {"ok": True}

    def said(self):
        return json.dumps(self.posted + self.updated)


class Conversation:
    """One person's direct messages with GAIA."""

    def __init__(self, adapter, web):
        self.adapter, self.web = adapter, web
        self._ts = 100

    def say(self, text):
        self._ts += 1
        self.adapter._handle_event(
            {
                "team_id": TEAM,
                "event": {
                    "type": "message",
                    "channel_type": "im",
                    "channel": "D1",
                    "user": USER,
                    "text": text,
                    "ts": f"{self._ts}.000",
                },
            }
        )

    def wait(self, ready, what):
        deadline = time.monotonic() + 90
        while not ready():
            assert (
                time.monotonic() < deadline
            ), f"no {what}; Slack saw: {self.web.said()[-1500:]}"
            time.sleep(0.05)

    def wait_for(self, text):
        self.wait(lambda: text in self.web.said(), repr(text))

    def press(self, action_id):
        def card():
            for message in self.web.posted:
                for block in message.get("blocks") or []:
                    for element in block.get("elements", []):
                        if element.get("action_id") == action_id:
                            return element["value"]
            return None

        self.wait(card, "approval card")
        self.adapter._handle_interactive(
            {
                "user": {"id": USER},
                "team": {"id": TEAM},
                "actions": [{"action_id": action_id, "value": card()}],
            }
        )


@pytest.fixture(scope="module")
def binary() -> Path:
    found = gaiacpp_binary()
    if found is None:
        wanted = os.environ.get("GAIA_TEST_HARNESSES", "")
        assert "gaiacpp" not in wanted.split(","), (
            "GAIA_TEST_HARNESSES names gaiacpp but no binary was found; set "
            "GAIA_TEST_GAIACPP"
        )
        pytest.skip(
            "no gaiacpp binary: build it (cmake --build cpp/build --target gaiacpp) "
            "or set GAIA_TEST_GAIACPP"
        )
    return found


def _stop_daemon():
    """Stop the service the bridge started for the model server."""
    running = daemon_instance.read_instance()
    if running is not None:
        daemon_client.request_shutdown(running)
        assert daemon_client.wait_until_gone(running), "the daemon did not stop"


@pytest.fixture
def chat(tmp_path, binary, monkeypatch, request):
    """GAIA set up with gaiacpp as its agent, and a Slack conversation with it."""
    home, work, logs = (tmp_path / name for name in ("home", "work", "logs"))
    gaia_home = home / ".gaia"
    for folder in (gaia_home, work, logs):
        folder.mkdir(parents=True)
    for name, value in {
        "HOME": home,
        "USERPROFILE": home,
        "GAIA_HOME": gaia_home,
        "GAIA_CONFIG_DIR": gaia_home,
        "GAIA_CONFIG_FILE": gaia_home / "config.json",
        "GAIA_DAEMON_HOME": gaia_home,
        "GAIA_GAIACPP_PATH": binary,
        "GAIA_MEMORY_DISABLED": "1",
        "GAIA_HARNESS_RAM_GB": "64",
    }.items():
        monkeypatch.setenv(name, str(value))
    for name in ("LEMONADE_API_KEY", "GAIA_AUTO_APPROVE_TOOLS", "GAIA_ALLOWED_PATHS"):
        monkeypatch.delenv(name, raising=False)
    # Gemma's compact tier withholds image generation. Exercise the full
    # tool list only for the explicitly requested drawing.
    if getattr(request, "param", "") == "image":
        monkeypatch.setenv("GAIA_FEATURE_TIER", "full")
    else:
        monkeypatch.delenv("GAIA_FEATURE_TIER", raising=False)
    settings = gaia_home / "config.json"
    settings.write_text(
        json.dumps({"flagship_agent": "gaiacpp", "default_model": MODEL}), "utf-8"
    )
    # Read once at import, before this test set its home.
    monkeypatch.setattr(gaia_config, "GAIA_CONFIG_DIR", gaia_home)
    monkeypatch.setattr(gaia_config, "GAIA_CONFIG_FILE", settings)
    assert bridge.resolve_agent_argv()[:2] == [str(binary), "--stdio"]
    inbox = slack.inbox_dir()
    assert home in inbox.parents, f"the Slack inbox {inbox} is outside this test's home"
    inbox.mkdir(parents=True)
    (inbox / "F1_notes.txt").write_text("the shared word is heron", "utf-8")
    script, port_file = logs / "script.json", logs / "port.txt"
    script.write_text(
        json.dumps(_SCRIPT)
        .replace("{inbox}", inbox.as_posix())
        .replace("{work}", work.as_posix()),
        encoding="utf-8",
    )
    monkeypatch.chdir(work)
    with open(logs / "stderr.txt", "wb") as stderr:
        server = subprocess.Popen(
            [
                sys.executable,
                str(FAKE_SERVER),
                *("--port-file", str(port_file)),
                *("--log", str(logs / "requests.jsonl")),
                *("--script", str(script)),
                "--catalog",
                "--model",
                "kokoro-v1",
                *("--model", "SDXL-Turbo"),
                *("--model", MODEL),
            ],
            stdout=subprocess.DEVNULL,
            stderr=stderr,
        )
    adapter = None
    try:
        deadline = time.monotonic() + 60
        while not (port_file.exists() and port_file.read_text().strip()):
            assert server.poll() is None and time.monotonic() < deadline, (
                "the stand-in model server did not start: "
                + (logs / "stderr.txt").read_text(errors="replace")[-800:]
            )
            time.sleep(0.05)
        monkeypatch.setenv(
            "LEMONADE_BASE_URL",
            f"http://127.0.0.1:{int(port_file.read_text().strip())}/api/v1",
        )
        web = Web()
        adapter = slack.SlackAdapter(
            bot_token="xoxb-t",
            app_token="xapp-t",
            allowed_users={USER},
            web_client=web,
            upload_roots=[str(work)],
        )
        adapter.start(connect=False)
        yield Conversation(adapter, web), work
    finally:
        if adapter is not None:
            adapter.close()
        _stop_daemon()
        server.kill()
        server.wait(timeout=30)


def test_the_chosen_agent_writes_a_file_once_allowed_and_sends_it_back(chat):
    talk, work = chat
    talk.say("write the report")
    talk.press(slack.ACTION_ALLOW)
    talk.wait_for("The report is written.")
    assert (work / "report.md").read_text("utf-8") == "# Report\n"
    assert [Path(u["file"]).name for u in talk.web.uploads] == ["report.md"]


def test_a_denied_write_changes_nothing_and_sends_nothing(chat):
    talk, work = chat
    talk.say("write the report")
    talk.press(slack.ACTION_DENY)
    talk.wait_for("The report is written.")
    assert not (work / "report.md").exists()
    assert talk.web.uploads == []


def test_an_edit_that_failed_does_not_send_the_untouched_file(chat):
    talk, work = chat
    (work / "kept.md").write_text("private line\n", "utf-8")
    talk.say("change a missing line")
    talk.press(slack.ACTION_ALLOW)
    talk.wait_for("That line is not in the file.")
    assert talk.web.uploads == []


def test_a_file_shared_in_the_chat_is_opened_without_asking_again(chat):
    talk, _work = chat
    talk.say("open the shared file")
    talk.wait_for("the shared word is heron")
    assert not any(message.get("blocks") for message in talk.web.posted)


def test_app_questions_are_answered_for_both_apps(chat):
    """A phone has neither app, so the answer names where to go in each."""
    talk, _work = chat
    talk.say("what theme")
    talk.wait_for("GAIA desktop app")


def test_stop_ends_the_turn_and_a_cleared_chat_goes_on(chat):
    """The stand-in model follows the chat's first request, so only a chat that
    really was cleared gets the second one answered."""
    talk, _work = chat
    talk.say("take your time")
    talk.wait(lambda: talk.adapter._agent().busy, "running turn")
    time.sleep(1)
    talk.adapter._agent().cancel()
    stopped = time.monotonic()
    talk.wait(lambda: not talk.adapter._agent().busy, "end of the stopped turn")
    assert time.monotonic() - stopped < 30, "Stop waited for the model's whole reply"
    assert "Too late." not in talk.web.said()
    talk.adapter._agent().submit(
        bridge.Turn(text="", control=bridge.CONTROL_CLEAR_HISTORY)
    )
    talk.say("please say hello")
    talk.wait_for("Hello from the scripted model.")


_UPLOADS = [
    (
        "image",
        "draw a greeting",
        "Drawing turn finished.",
        "flower.png",
        b"\x89PNG\r\n\x1a\n",
    )
]
if sys.platform in ("win32", "linux"):
    _UPLOADS.append(
        (
            "speech",
            "record my greeting",
            "Greeting turn finished.",
            "hello.wav",
            b"RIFF",
        )
    )
else:

    def test_unsupported_speech_cannot_offer_an_upload(chat):
        talk, work = chat
        talk.say("record my greeting")
        talk.wait_for("Greeting turn finished.")
        talk.wait_for("Tool 'text_to_speech' not found")
        assert "Allow sending the generated file" not in talk.web.said()
        assert not (work / "hello.wav").exists()
        assert talk.web.uploads == []


@pytest.mark.parametrize("decision", [slack.ACTION_ALLOW, slack.ACTION_DENY])
@pytest.mark.parametrize(
    "chat,request_text,finished,filename,signature",
    _UPLOADS,
    indirect=["chat"],
    ids=[case[0] for case in _UPLOADS],
)
def test_media_upload_needs_explicit_permission(
    chat, decision, request_text, finished, filename, signature
):
    talk, work = chat
    output = work / filename
    talk.say(request_text)
    talk.wait_for("Allow sending the generated file")
    assert talk.web.uploads == []
    talk.press(decision)
    talk.wait_for(finished)
    if decision == slack.ACTION_ALLOW:
        assert [Path(u["file"]) for u in talk.web.uploads] == [output], talk.web.said()[
            -1400:
        ]
        assert output.read_bytes().startswith(signature)
    else:
        assert not output.exists()
        assert talk.web.uploads == []
