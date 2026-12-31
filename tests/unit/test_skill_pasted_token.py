# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A token pasted into chat goes to the skill setup waiting for it, and nowhere else."""

import json
import logging
import time
import types

import pytest
import requests
from fastapi.testclient import TestClient

import gaia.ui.server as server
from gaia.connectors.store import peek_secret
from gaia.skills.lock import SetupStepRecord, SkillLock
from gaia.skills.pasted_token import (
    PastedTokenError,
    _find,
    holds_token,
    may_hold_token,
    take,
    token_spans,
)
from tests.unit import test_skill_setup_routes as routes

NAME, _wait = routes.NAME, routes._wait
root, daemon = routes.root, routes.daemon

pytestmark = pytest.mark.usefixtures("user_terminal")

HEX = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b"
TOKEN = "Zq81LmPx77RtYv02KdHs94Wb"
SLOT = f"skill:{NAME}:ACME_TOKEN"
MARKER = f"[token removed: given to {NAME}'s setup]"


@pytest.fixture(autouse=True)
def nothing_taken(monkeypatch):
    monkeypatch.setattr("gaia.skills.pasted_token._taken", {})


@pytest.mark.parametrize(
    "text, token",
    [
        (TOKEN, TOKEN),
        (f"here you go: {TOKEN}.", TOKEN),
        ("my token is tok-abcdef-123456", "tok-abcdef-123456"),
        ('api_key="abcd1234efgh5678"', "abcd1234efgh5678"),
        ("Bearer abcd1234efgh5678", "abcd1234efgh5678"),
        ("use ghp_" + "a1" * 18, "ghp_" + "a1" * 18),
        ("eyJhbGciOiJI.eyJzdWIiOiIx.c2lnbmF0", "eyJhbGciOiJI.eyJzdWIiOiIx.c2lnbmF0"),
        (f"ACME_TOKEN={HEX}", HEX),
        (f"token:{TOKEN}", TOKEN),
        (f"_{TOKEN}", f"_{TOKEN}"),
        (f"{TOKEN}_", f"{TOKEN}_"),
        (f"token: _{TOKEN}", f"_{TOKEN}"),
        (f"jane.doe@acme.example:{TOKEN}", TOKEN),
        (f"here it is {TOKEN}", TOKEN),
        (f"my token is AbCd12EfGh34:{TOKEN}", f"AbCd12EfGh34:{TOKEN}"),
        (f"key: acme_id_42:{TOKEN}", f"acme_id_42:{TOKEN}"),
        ("my password is k9mpq2vl8nrt$4tyw!", "k9mpq2vl8nrt$4tyw!"),
        ("my password is Xk9$mPq2vL8n", "Xk9$mPq2vL8n"),
        (f"my token is {TOKEN}!", TOKEN),
        (f"**token**: **{TOKEN}**", TOKEN),
        (f"https://acme.example/cb?token={TOKEN}&x=1", TOKEN),
        (
            "ok glpat-" + "a1B2" * 6 + ".00.madeup",
            "glpat-" + "a1B2" * 6 + ".00.madeup",
        ),
        (f"here:{TOKEN}", TOKEN),
        (f"my api_key:{TOKEN}", TOKEN),
        (f"my token is \u201c{TOKEN}\u201d", TOKEN),
        ("key: acme_live_9f8e7d6c5b4a3210ffee", "acme_live_9f8e7d6c5b4a3210ffee"),
        ("it is QwErTyUiOpAsDfGhJkLzXcVb", "QwErTyUiOpAsDfGhJkLzXcVb"),
        (f"export ACME_TOKEN='{TOKEN}'", TOKEN),
        (f"here is ACME_API_KEY={HEX}", HEX),
        (f"apiToken: {HEX}", HEX),
        (f"here's my token for the tracker: {HEX}", HEX),
        (f"token - {HEX}", HEX),
        (f"API token -> {HEX}", HEX),
        (f"**token**: {HEX}", HEX),
        (f"**{TOKEN}**", TOKEN),
        ("key is Zq81LmPx77RtYv/02KdHs9/4WbNc63Tg", "Zq81LmPx77RtYv/02KdHs9/4WbNc63Tg"),
        (
            "token 0b0e7a52-1111-4222-8333-abcdefabcdef",
            "0b0e7a52-1111-4222-8333-abcdefabcdef",
        ),
    ],
)
def test_what_reads_as_a_token(text, token):
    assert [text[a:b] for a, b in token_spans(text)] == [token]


@pytest.mark.parametrize(
    "text",
    [
        "what is new in 2026?",
        "look at commit 45f40dffa1b2c3d4e5f60718293a4b5c6d7e8f90 please",
        "id 0b0e7a52-1111-4222-8333-abcdefabcdef in the log",
        "open https://example.com/AbCdEf0123456789AbCdEf0123456789",
        r"read C:\Work\Report2026FinalVersionForReview.docx",
        "Report2026FinalVersionForReview.docx",
        "mail Jane.Doe2026ForTheTeam@example.com",
        "the token is on page 12 of the handbook",
        "download Qwen3-VL-4B-Instruct-GGUF please",
        "Qwen3.5-35B-A3B-GGUF",
        f"fixed in commit: {HEX}",
        "git clone https://git.acme.example/team/repo-2026.git",
        "switch to user.Qwen3.8-Flash-Next-GGUF",
        "why does getUserAccountById2FromCache fail?",
        "2026-12-25T10:00:00Z",
        "The primary key is customer_id_2024, add an index",
        "the secret is base64-encoded in the config",
        "the shortcut key is Ctrl+Shift+F12",
        "What does token = tokenizer.encode_v2 do?",
        "2026-12-25_10-00-00",
        "the key point of v2026-release-notes is speed",
    ],
)
def test_what_does_not(text):
    assert _find(text) == ([], False)


@pytest.mark.parametrize(
    "text",
    [
        f"it goes with {HEX}",
        f"tracker: {TOKEN}",
        "trace id: 0a1b2c3d4e5f60718293a4b5c6d7e8f9",
        "accountId: 0a1b2c3d4e5f60718293a4b5",
        f"commit {HEX} fixes the token refresh",
        f"git clone https://jane:{TOKEN}@git.acme.example/repo.git",
        "here it is: 0b0e7a52-1111-4222-8333-abcdefabcdef",
        "How fast is an AMD-Ryzen-AI-MAX+395 for local models?",
        f"open doc 1{TOKEN}Nc63TgUy58",
        "my token is fake044notreal6example4made249gzt",
        "lone-word-with-1234-in-it",
        "we use acme_live_9f8e7d6c5b4a3210ffee",
        "try acme_9x8k2m4n7q1w5e3r6tyu",
        "my token tok-abcdef-123456",
        "ACME_TOKEN=test-token-value-1234",
    ],
)
def test_what_might_be_one_is_asked_about(root, text):
    assert _find(text) == ([], True)
    assert holds_token(root, text)
    with pytest.raises(PastedTokenError, match="whether it is one"):
        take(root, text, pytest.fail)


def _made(alphabet, length, count=1000):
    import random

    rng = random.Random(7)
    return ["".join(rng.choices(alphabet, k=length)) for _ in range(count)]


@pytest.mark.parametrize(
    "before", ["", "here is it ", "my token is ", "tracker token: "]
)
def test_a_token_with_a_check_after_an_equals_sign_is_taken_whole(before):
    import string

    for body in _made(string.ascii_letters + string.digits + "-_", 168, 200):
        for token in (f"ATATT3{body}=A1B2C3D4", f"q7{body}=A1B2C3D4"):
            text = before + token
            assert [text[a:b] for a, b in token_spans(text)] == [token]


@pytest.mark.parametrize("length", [26, 32])
def test_a_lowercase_token_never_goes_out(length):
    import string

    for token in _made(string.ascii_lowercase + string.digits, length):
        for before in ("my token is ", "here you go: ", "", "ok "):
            assert _find(before + token) != ([], False), token


def test_a_random_value_is_told_from_a_name():
    import random
    import string

    rng = random.Random(7)
    made = [
        "".join(rng.choices(string.ascii_letters + string.digits, k=32))
        for _ in range(2000)
    ]
    missed = [t for t in made if _find(f"here: {t}") == ([], False)]
    assert len(missed) <= 0.005 * len(made), missed
    taken = sum(bool(token_spans(f"here: {t}")) for t in made)
    assert taken >= 0.97 * len(made)


def test_nothing_is_taken_when_no_setup_waits(root):
    lock = SkillLock.load(root)
    lock.entries[NAME].setup[0].state = "skipped"
    lock.save()
    assert take(root, TOKEN, pytest.fail) is None


def test_a_skill_that_is_off_waits_for_nothing(root):
    lock = SkillLock.load(root)
    lock.entries[NAME].access = "off"
    lock.save()
    assert take(root, TOKEN, pytest.fail) is None


def test_two_places_for_one_token_is_a_question_not_a_guess(root):
    lock = SkillLock.load(root)
    lock.entries[NAME].setup.append(
        SetupStepRecord(id="token2", kind="token", variable="OTHER_TOKEN")
    )
    lock.save()
    with pytest.raises(PastedTokenError) as e:
        take(root, TOKEN, pytest.fail)
    assert NAME in str(e.value) and TOKEN not in str(e.value)


@pytest.fixture
def chat(daemon, root, tmp_path, monkeypatch):
    """The real Agent UI server, its daemon calls going to the real daemon routes."""
    monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", tmp_path / "config.json")
    instance = types.SimpleNamespace(base_url="http://testserver", token="tok")
    monkeypatch.setattr("gaia.daemon.client.start_or_attach", lambda: instance)
    monkeypatch.setattr(
        requests,
        "request",
        lambda method, url, headers, json, timeout, proxies=None: daemon.request(
            method, url, headers=headers, json=json
        ),
    )
    asked = []

    async def stream(_db, _session, request):
        asked.append(request.message)
        yield 'data: {"type": "done", "content": "ok"}\n\n'

    monkeypatch.setattr(server, "_stream_chat_response", stream)
    client = TestClient(
        server.create_app(db_path=str(tmp_path / "chat.db")),
        base_url="http://127.0.0.1",
        headers={"X-Gaia-UI": "1"},
        client=("127.0.0.1", 50000),
    )
    client.sid = client.post("/api/sessions", json={}).json()["id"]
    client.asked = asked
    return client


def _send(chat, message):
    return chat.post(
        "/api/chat/send", json={"session_id": chat.sid, "message": message}
    )


def _stored(chat):
    return [
        m["content"]
        for m in chat.get(f"/api/sessions/{chat.sid}/messages").json()["messages"]
    ]


def test_a_pasted_token_is_kept_and_found_nowhere_else(chat, tmp_path, caplog):
    with caplog.at_level(logging.DEBUG):
        answer = _send(chat, f"Here it is: {TOKEN}")
        _wait()
    assert answer.status_code == 200, answer.text
    assert peek_secret(SLOT) == TOKEN
    clean = f"Here it is: {MARKER}"
    assert chat.asked == [clean] and _stored(chat)[0] == clean
    first = json.loads(answer.text.split("\n", 1)[0].removeprefix("data: "))
    assert first == {"type": "token_removed", "text": clean}
    assert TOKEN not in caplog.text + answer.text
    assert TOKEN not in chat.get(f"/api/sessions/{chat.sid}").text
    for file in tmp_path.rglob("*"):
        if file.is_file():
            assert TOKEN.encode() not in file.read_bytes(), file


def test_a_token_setup_cannot_take_is_not_sent(chat, monkeypatch):
    from gaia.skills import setup

    def refuse(*_a, **_k):
        raise setup.SetupStepError("Its scripts are off.")

    monkeypatch.setattr(setup.SetupRuns, "_token", refuse)
    answer = _send(chat, TOKEN)
    assert answer.status_code == 422
    assert "not sent" in answer.text and "Its scripts are off." in answer.text
    assert TOKEN not in answer.text and chat.asked == [] and _stored(chat) == []


def test_a_token_already_taken_never_goes_out_on_a_resend(chat):
    assert _send(chat, f"token: {TOKEN}").status_code == 200
    _wait()
    assert _send(chat, f"token: {TOKEN}").status_code == 200
    assert chat.asked == [f"token: {MARKER}"] * 2
    assert not any(TOKEN in text for text in _stored(chat))


def test_a_rejected_token_can_be_pasted_again(root):
    saved = []
    save = lambda *given: saved.append(given)  # noqa: E731
    take(root, TOKEN, save)
    take(root, TOKEN, save)
    assert len(saved) == 2


def test_another_skills_token_is_asked_about(root, monkeypatch):
    take(root, TOKEN, lambda *_: None)
    monkeypatch.setattr(
        "gaia.skills.pasted_token.waiting", lambda _root: [("acme-wiki", "token")]
    )
    with pytest.raises(PastedTokenError, match="acme-wiki"):
        take(root, TOKEN, pytest.fail)


def test_a_taken_token_is_found_beside_other_text(root, monkeypatch):
    take(root, TOKEN, lambda *_: None)
    monkeypatch.setattr("gaia.skills.pasted_token.waiting", lambda _root: [])
    text = f"old {TOKEN} new {HEX}"
    assert holds_token(root, text)
    assert take(root, text, pytest.fail).text == f"old {MARKER} new {HEX}"


def test_the_chat_is_held_while_a_token_is_handed_over(chat, monkeypatch):
    from gaia.ui.routers import chat as handler

    held = []

    async def look(text, request):
        held.append(request.app.state.session_locks[chat.sid].locked())
        return text

    monkeypatch.setattr(handler, "_without_token", look)
    assert _send(chat, "hello").status_code == 200
    assert held == [True]


def test_a_refused_message_leaves_the_chat_free(chat, monkeypatch):
    refused = _send(chat, f"it goes with {HEX}")
    assert refused.status_code == 422
    assert refused.json()["detail"].count("not sent") == 1
    assert _send(chat, "hello").status_code == 200


def test_an_ordinary_message_is_untouched(chat):
    assert _send(chat, "hello").status_code == 200
    assert chat.asked == ["hello"] and peek_secret(SLOT) is None


def test_mid_turn_a_token_waits_for_its_own_message(chat, monkeypatch):
    from gaia.ui.routers import chat as handler

    monkeypatch.setattr(handler.run_manager, "is_running", lambda _sid: True)
    monkeypatch.setattr(handler.followups, "deliver", pytest.fail)
    answer = chat.post(
        "/api/chat/followup", json={"session_id": chat.sid, "text": TOKEN}
    )
    assert answer.status_code == 409 and TOKEN not in answer.text


def test_the_terminal_gets_the_message_to_send(daemon):
    answer = daemon.post(
        "/daemon/v1/skills/pasted-token",
        json={"text": f"here is {TOKEN}"},
        headers={"Authorization": "Bearer tok"},
    )
    assert answer.json() == {"text": f"here is {MARKER}", "skill": NAME}
    _wait()
    assert peek_secret(SLOT) == TOKEN


@pytest.mark.parametrize(
    "text",
    [
        "+" * 100_000,
        "-" * 100_000,
        "://" + "a" * 100_000,
        "eyJaaaaaaaa." * 9_000,
        ("sk-" + "a" * 22 + " ") * 4_000,
    ],
    ids=["plus", "dash", "link", "one word", "many words"],
)
def test_text_made_to_be_slow_is_read_quickly(text):
    started = time.perf_counter()
    may_hold_token(text)
    assert time.perf_counter() - started < 5
