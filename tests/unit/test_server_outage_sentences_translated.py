# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The Agent UI translates the model-server outage sentences in chat (#9806).

The app matches the backend's sentences by text to show them in the user's
language; a reworded sentence would go back to English-only in Arabic.
"""

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from gaia.llm import lemonade_client as lc
from gaia.llm.providers.lemonade import (
    LemonadeServerDownError,
    LemonadeServerUnreachableError,
    wording_for_model,
)
from gaia.llm.surface_hints import (
    AGENT_UI_SERVER_RESTART_HINT,
    APP_OTHER_SERVER_DOWN_HINT,
    APP_SERVER_DOWN_HINT,
)
from gaia.ui.sidecar.relay import ENGINE_START_FAILED_MESSAGE, SERVER_DOWN_MESSAGE

WEBUI = Path(__file__).resolve().parents[2] / "src/gaia/apps/webui/src"
ROOT = Path(__file__).resolve().parents[2]

INCOHERENT_REPLY = (
    "The model lost coherence and its answer turned into unrelated words, so GAIA "
    "stopped it. Send your message again, or try another model. If you asked for a "
    "long list of words, ask for one per line."
)

SENTENCES = {
    "server.engineStartFailed": ENGINE_START_FAILED_MESSAGE,
    "server.serverDown": SERVER_DOWN_MESSAGE,
    "server.serverDownHint": APP_SERVER_DOWN_HINT,
    "server.otherServerDownHint": APP_OTHER_SERVER_DOWN_HINT,
    "server.incoherent": INCOHERENT_REPLY,
}

REPLY_KEYS = [
    "server.reply.subject.local",
    "server.reply.subject.model",
    "server.reply.subject.gaiaEngine",
    "server.reply.subject.your",
    "server.reply.full.atReached",
    "server.reply.full.at",
    "server.reply.full.reached",
    "server.reply.full.plain",
    "server.reply.cause.atReached",
    "server.reply.cause.at",
    "server.reply.cause.reached",
    "server.reply.cause.plain",
    "server.reply.startAgain",
    "server.reply.openingStopped",
    "server.reply.openingFailed",
    "server.reply.openingServerStopped",
    "server.reply.nothingRun",
    "server.reply.doneBefore.one",
    "server.reply.doneBefore.other",
    "server.reply.pressStartAgain",
    "server.reply.nativeStopped",
]

CLOUD = "fireworks.deepseek-v4p1-flash"


def _en_template(key):
    text = (WEBUI / "i18n/locales/en.ts").read_text(encoding="utf-8")
    match = re.search(rf"'{re.escape(key)}':\s*(\"[^\"]*\"|'[^']*')", text)
    assert match, key
    return match.group(1)[1:-1]


def _reply(key, **params):
    template = _en_template(key)
    for name, value in params.items():
        template = template.replace("{" + name + "}", value)
    assert "{" not in template, (key, template)
    return template


def _subject(which):
    return _en_template(f"server.reply.subject.{which}")


@pytest.mark.parametrize("key,sentence", SENTENCES.items())
def test_the_app_matches_the_sentence_the_backend_sends(key, sentence):
    matcher = (WEBUI / "utils/failedTurn.ts").read_text(encoding="utf-8")
    assert f"[\"{sentence}\", '{key}']" in matcher


@pytest.mark.parametrize("locale", ["en", "ar", "de", "es-419", "pt-BR"])
def test_every_language_words_them(locale):
    text = (WEBUI / f"i18n/locales/{locale}.ts").read_text(encoding="utf-8")
    for key in [*SENTENCES, *REPLY_KEYS]:
        assert f"'{key}':" in text, (locale, key)


def test_reply_templates_match_the_sentences_lemonade_sends():
    reached = str(LemonadeServerDownError("127.0.0.1:13305", "Fireworks AI"))
    assert reached == _reply(
        "server.reply.full.atReached",
        server=_subject("local"),
        url="127.0.0.1:13305",
        provider="Fireworks AI",
    )
    remote = str(LemonadeServerDownError("192.168.1.20:8080"))
    assert remote == _reply(
        "server.reply.full.at", server=_subject("model"), url="192.168.1.20:8080"
    )
    plain = LemonadeServerUnreachableError().user_message
    assert plain == _reply("server.reply.full.plain", server=_subject("local"))
    cause = reached.split(". Start the model server", 1)[0] + "."
    assert cause == _reply(
        "server.reply.cause.atReached",
        server=_subject("local"),
        url="127.0.0.1:13305",
        provider="Fireworks AI",
    )
    assert _en_template("server.reply.startAgain") == plain.split(". ", 1)[1]


def test_reply_templates_match_the_cloud_rewrites(monkeypatch):
    down = str(LemonadeServerDownError("127.0.0.1:13305", "Fireworks AI"))
    monkeypatch.setattr(lc, "configured_lemonade_url", lambda: None)
    gaia_engine = wording_for_model(down, CLOUD)
    assert gaia_engine == _reply(
        "server.reply.full.atReached",
        server=_subject("gaiaEngine"),
        url="127.0.0.1:13305",
        provider="Fireworks AI",
    )
    monkeypatch.setattr(lc, "configured_lemonade_url", lambda: "http://127.0.0.1:13399")
    yours = wording_for_model(down, CLOUD)
    assert yours == _reply(
        "server.reply.full.atReached",
        server=_subject("your"),
        url="127.0.0.1:13305",
        provider="Fireworks AI",
    )


def test_reply_opening_and_tail_match_the_model_failure_answer():
    from gaia.agents.base.agent import Agent

    host = SimpleNamespace(
        _model_service_label=lambda: None, _turn_model_retries={"failed": False}
    )
    cause = "The local model server isn't answering"
    answer = Agent._model_failure_answer(
        host,
        [],
        3,
        stopped_responding=True,
        cause=cause,
        advice=_en_template("server.reply.startAgain"),
        name_service=False,
    )
    opening, nothing, advice = answer.split("\n\n")
    assert opening == (_reply("server.reply.openingStopped", n="3") + " " + cause + ".")
    assert nothing == _en_template("server.reply.nothingRun")
    assert advice == _en_template("server.reply.startAgain")

    failed = Agent._model_failure_answer(
        host,
        [],
        1,
        stopped_responding=False,
        cause=cause,
        advice=None,
        name_service=False,
    )
    assert failed.startswith(_reply("server.reply.openingFailed", n="1") + " ")

    def done_line(conversation):
        answer = Agent._model_failure_answer(
            host,
            conversation,
            2,
            stopped_responding=True,
            cause=cause,
            advice=_en_template("server.reply.startAgain"),
            name_service=False,
        )
        return answer.split("\n\n")[1]

    def tool(name):
        return {"role": "tool", "name": name}

    assert done_line([tool("read_file")]) == _reply(
        "server.reply.doneBefore.one", count="1", tools="read_file 1x"
    )
    assert done_line(
        [tool("read_file"), tool("read_file"), tool("run_shell_command")]
    ) == _reply(
        "server.reply.doneBefore.other",
        count="3",
        tools="read_file 2x, run_shell_command 1x",
    )


def test_reply_server_stopped_opening_matches_the_agent_and_native_wording():
    agent_source = (ROOT / "src/gaia/agents/base/agent.py").read_text(encoding="utf-8")
    headline = (
        "The model server stopped while answering, and GAIA could not " "restart it"
    )
    assert (
        '"The model server stopped while answering, and GAIA could not "'
        in agent_source
    )
    assert '"restart it"' in agent_source
    assert _en_template("server.reply.openingServerStopped") == (
        headline + ", so this request is unfinished."
    )
    assert _en_template("server.reply.pressStartAgain") == AGENT_UI_SERVER_RESTART_HINT

    native_source = (ROOT / "cpp/agents/gaiacpp/gaia_setup.cpp").read_text(
        encoding="utf-8"
    )
    native_head = "GAIA's model server stopped, so this message wasn't answered. "
    native_header = (ROOT / "cpp/agents/gaiacpp/gaia_setup.h").read_text(
        encoding="utf-8"
    )
    assert f'kServerStoppedUnanswered = "{native_head}"' in native_header
    assert "kServerStoppedUnanswered + startGaia(surface)" in native_source
    assert (
        '"Press Start the model server below, then send your message again."'
        in native_source
    )
    assert _en_template("server.reply.nativeStopped") == (
        native_head + AGENT_UI_SERVER_RESTART_HINT
    )


def test_cut_off_reply_sentences_match_the_native_wording():
    native_source = (ROOT / "cpp/src/agent.cpp").read_text(encoding="utf-8")
    for name, key in (
        ("kReplyServerStopped", "server.cut.stopped"),
        ("kReplyConnectionLost", "server.cut.lost"),
        ("kReplyCutOff", "server.cut.other"),
        ("kReplyTextKept", "server.cut.kept"),
        ("kReplySendAgain", "server.cut.sendAgain"),
        ("kReplyTryAgain", "server.cut.tryAgain"),
    ):
        assert f'{name} = "{_en_template(key)}";' in native_source
    closed = _en_template("server.cut.provider").removeprefix("{provider}")
    assert f'kReplyProviderClosed = "{closed}";' in native_source
    failed = _en_template("server.cut.failed")
    failed = failed.removeprefix("{provider}").removesuffix("{text}")
    assert f'kReplyProviderFailed = "{failed}";' in native_source
    assert _en_template("server.cut.cloud") == "The cloud provider" + closed
    assert '"The cloud provider"' in native_source


def test_incoherent_reply_sentence_matches_the_native_wording():
    native_source = (ROOT / "cpp/src/agent.cpp").read_text(encoding="utf-8")
    joined = re.sub(r'"\s+"', "", native_source)
    assert f'std::runtime_error("{INCOHERENT_REPLY}")' in joined
