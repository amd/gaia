# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""What a busy person does to gaiacpp behind the Agent UI, on a real model.

Each case drives the Agent UI backend's own endpoints and returns a line of
evidence, or raises ``AssertionError`` saying what the person would have seen.
None of them can pass on a scripted model: they depend on a model that reuses
what it has read, is loaded with a window, can be unloaded or killed, and
decides for itself what to answer.

*app* needs ``api(method, path, **kwargs)`` returning a ``requests.Response``
and ``session()`` returning a new chat's id, as ``Installed`` in
test_halo_harness_surfaces.py has. Nothing here is Linux-only.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

#: One turn on a real model, a cold load included.
TURN_TIMEOUT_S = 300
#: A reply that is "just the answer" is no longer than this.
SHORT_REPLY_CHARS = 60
#: From its third message on, a chat that edits files reuses at least this
#: share of what it sends. A prompt that changes when a file does reuses about
#: half; one that stays put reuses nearly all.
MIN_REUSED_SHARE = 0.85


@dataclass
class Reply:
    """What one message brought back."""

    answer: str = ""
    errors: List[str] = field(default_factory=list)
    #: Streamed text, kept even when the turn ended without an answer.
    streamed: str = ""
    first_word_s: Optional[float] = None
    total_s: float = 0.0
    input_tokens: int = 0
    cached_tokens: int = 0
    asked: int = 0
    status: int = 200

    @property
    def said(self) -> str:
        text = self.answer or self.streamed or "; ".join(self.errors) or "(nothing)"
        return text[:200].replace("\n", " ")


def send(
    app,
    session: str,
    text: str,
    on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
    timeout: float = TURN_TIMEOUT_S,
) -> Reply:
    """One streamed message through ``/api/chat/send``; every request is approved."""
    reply = Reply()
    started = time.monotonic()
    body = {"session_id": session, "message": text, "stream": True}
    with app.api(
        "POST", "/api/chat/send", json=body, stream=True, timeout=timeout
    ) as response:
        reply.status = response.status_code
        if response.status_code != 200:
            reply.errors.append(f"HTTP {response.status_code}: {response.text[:200]}")
            return reply
        for line in response.iter_lines(decode_unicode=True):
            if not line or not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            event = json.loads(payload)
            kind = event.get("type")
            if kind in ("chunk", "token"):
                if reply.first_word_s is None:
                    reply.first_word_s = time.monotonic() - started
                reply.streamed += event.get("content") or ""
            elif kind == "answer":
                reply.answer = event.get("content") or ""
                reply.input_tokens = int(event.get("input_tokens") or 0)
                reply.cached_tokens = int(event.get("cached_tokens") or 0)
            elif kind == "agent_error":
                reply.errors.append(str(event.get("content"))[:300])
            elif kind == "permission_request":
                reply.asked += 1
                done = app.api(
                    "POST",
                    "/api/chat/confirm-tool",
                    json={
                        "session_id": session,
                        "approved": True,
                        "confirm_id": event.get("confirm_id"),
                    },
                )
                assert done.status_code == 200, f"confirm-tool: {done.text}"
            if on_event is not None:
                on_event(event)
    reply.total_s = time.monotonic() - started
    return reply


def _just(reply: Reply, want: str, what: str) -> None:
    """The reply is *want* and little else: not an earlier request answered again."""
    assert not reply.errors, f"{what}: {reply.errors}"
    text = reply.answer.strip()
    assert want in text.replace(",", ""), f"{what}: wanted {want}, got: {reply.said}"
    assert len(text) <= SHORT_REPLY_CHARS, (
        f"{what}: asked for {want} alone and got {len(text)} characters, "
        f"starting: {reply.said}"
    )


def _after_words(
    count: int, act: Callable[[], None]
) -> Callable[[Dict[str, Any]], None]:
    """An event hook that runs *act* once, *count* streamed pieces into a reply."""
    seen = {"n": 0}

    def on_event(event: Dict[str, Any]) -> None:
        if event.get("type") in ("chunk", "token"):
            seen["n"] += 1
            if seen["n"] == count:
                act()

    return on_event


def window(app, model: str) -> Dict[str, Any]:
    """The context window the app chose for *model*, and the one it is loaded with."""
    reply = app.api("GET", "/api/providers/local/context", params={"model": model})
    assert reply.status_code == 200, f"GET context for {model}: {reply.text}"
    view = reply.json()
    return {
        "chosen": view.get("chosen") or view.get("automatic"),
        "loaded": view.get("loaded_ctx"),
    }


def _expect_window(app, model: str, when: str) -> int:
    view = window(app, model)
    assert view["loaded"] == view["chosen"], (
        f"{when}, {model} is loaded with a {view['loaded']}-token window; "
        f"the app chose {view['chosen']}"
    )
    return view["loaded"]


def _unload(app, model: str, wait_s: float = 30):
    """Free *model* through the app, waiting out a run that is still closing."""
    deadline = time.monotonic() + wait_s
    while True:
        freed = app.api("POST", "/api/system/unload-model", json={"model_name": model})
        # 409: the app still counts the last reply as running.
        if freed.status_code != 409 or time.monotonic() > deadline:
            return freed
        time.sleep(1)


# --- cases -------------------------------------------------------------------


def several_chats_at_once(app, count: int = 4) -> str:
    """Chats started in the same instant each get their own right answer."""
    replies: List[Optional[Reply]] = [None] * count
    wanted = [str(1000 + i * 37 + 211 + i) for i in range(count)]

    def one(i: int) -> None:
        session = app.session()
        question = f"What is {1000 + i * 37} + {211 + i}? Reply with just the number."
        replies[i] = send(app, session, question)

    threads = [threading.Thread(target=one, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    for i, reply in enumerate(replies):
        assert reply is not None, f"chat {i} never came back"
        _just(reply, wanted[i], f"chat {i} of {count} at once")
    return f"{count} chats at once each answered their own sum"


def a_long_chat_keeps_its_first_fact(app, turns: int = 12) -> str:
    """A fact from the first message is still known after many more."""
    session = app.session()
    send(app, session, "Remember this for later: the door code is 48213. Just say OK.")
    for i in range(turns - 2):
        reply = send(
            app,
            session,
            f"Give me one short fact about the number {i + 3}. One sentence.",
        )
        assert not reply.errors and reply.answer.strip(), f"turn {i + 2}: {reply.said}"
    last = send(
        app, session, "What was the door code I gave you at the start? Just the number."
    )
    assert not last.errors, f"turn {turns}: {last.errors}"
    assert "48213" in last.answer, f"turn {turns} lost the door code: {last.said}"
    return f"the first message's fact was recalled at turn {turns}"


def a_stopped_reply_then_a_question(app) -> str:
    """Stop stops the reply, and the next message is answered on its own."""
    session = app.session()
    stopped = threading.Event()

    def stop() -> None:
        stopped.set()
        threading.Thread(
            target=app.api,
            args=("POST", "/api/chat/cancel"),
            kwargs={"json": {"session_id": session}},
        ).start()

    essay = send(
        app,
        session,
        "Write a 1500-word essay about the history of bridges.",
        on_event=_after_words(40, stop),
    )
    assert stopped.is_set(), f"the essay never streamed 40 pieces: {essay.said}"
    assert (
        len(essay.streamed) < 6000
    ), f"Stop was pressed and {len(essay.streamed)} characters still arrived"
    _just(
        send(app, session, "What is 12 * 12? Just the number."),
        "144",
        "the message after a stopped reply",
    )
    return "a stopped essay stayed stopped and the next question got just its answer"


def a_long_paste_with_one_fact(app) -> str:
    """A fact in the middle of a very long pasted message is found."""
    filler = "\n".join(
        f"line {i}: nothing to see here, routine entry number {i}." for i in range(1600)
    )
    half = len(filler) // 2
    pasted = (
        filler[:half]
        + "\nIMPORTANT: the launch password is tangerine-77.\n"
        + filler[half:]
    )[:95000]
    reply = send(
        app,
        app.session(),
        pasted
        + "\n\nWhat is the launch password in the text above? Just the password.",
    )
    _just(reply, "tangerine-77", f"a {len(pasted)}-character paste")
    return f"one fact found in a {len(pasted)}-character paste"


def two_messages_to_one_chat_at_once(app) -> str:
    """One of two simultaneous messages is answered, and the chat still works."""
    session = app.session()
    replies: List[Optional[Reply]] = [None, None]

    def one(i: int) -> None:
        replies[i] = send(app, session, f"What is {50 + i} + 1? Just the number.")

    threads = [threading.Thread(target=one, args=(i,)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    answered = [r for r in replies if r is not None and r.answer.strip()]
    assert answered, f"neither message was answered: {[r and r.said for r in replies]}"
    _just(
        send(app, session, "What is 7 + 7? Just the number."),
        "14",
        "the message after two sent at once",
    )
    return f"{len(answered)} of 2 simultaneous messages answered; the chat carried on"


def the_model_program_dies_mid_reply(
    app, model: str, kill_model_program: Callable[[], List[int]]
) -> str:
    """After the model program dies mid-reply, the next message gets its own answer.

    Not the failed request answered again first, and not a smaller window.
    """
    session = app.session()
    killed: List[int] = []
    story = send(
        app,
        session,
        "Write a 600-word story about a lighthouse keeper.",
        on_event=_after_words(30, lambda: killed.extend(kill_model_program())),
    )
    assert killed, f"no model program was killed mid-reply: {story.said}"
    _just(
        send(app, session, "What is 9 * 9? Just the number."),
        "81",
        "the message after the model program died",
    )
    size = _expect_window(app, model, "after the model program was killed")
    return (
        f"model program {killed} killed mid-reply; the next question got just "
        f"its answer, at a {size}-token window"
    )


def the_window_survives_an_unload(app, model: str) -> str:
    """A model freed from memory comes back with the window the app chose."""
    session = app.session()
    _just(
        send(app, session, "What is 3 + 4? Just the number."), "7", "the first message"
    )
    before = _expect_window(app, model, "after the first message")
    freed = _unload(app, model)
    assert freed.status_code == 200, f"unload {model}: {freed.status_code} {freed.text}"
    assert not window(app, model)["loaded"], f"{model} is still loaded after the unload"
    _just(
        send(app, session, "What is 5 + 6? Just the number."),
        "11",
        "the message after the unload",
    )
    after = _expect_window(app, model, "after an unload and one message")
    return f"{model}: {before}-token window before the unload, {after} after"


def follow_ups_reuse_what_was_read(app, folder: Path, turns: int = 7) -> str:
    """In a chat that creates a file each turn, later turns reuse what was sent before.

    The model server can only reuse a request up to its first difference from
    the last one, so anything in the fixed instructions that changes with the
    folder makes every follow-up re-read the whole chat.
    """
    session = app.session()
    shares: List[float] = []
    waits: List[float] = []
    for i in range(1, turns + 1):
        target = folder / f"reuse-{i}.txt"
        # A file left by an earlier attempt must not pass for this one's.
        target.unlink(missing_ok=True)
        reply = send(
            app,
            session,
            f"Create the file {target} containing exactly this text: entry {i}",
        )
        assert not reply.errors, f"turn {i}: {reply.errors}"
        assert target.is_file(), f"turn {i} did not create {target.name}: {reply.said}"
        assert (
            reply.input_tokens > 0
        ), f"turn {i} reported no input tokens, so reuse cannot be measured"
        shares.append(reply.cached_tokens / reply.input_tokens)
        waits.append(reply.total_s)
    later = shares[2:]
    summary = ", ".join(f"{s:.0%}" for s in shares)
    assert min(later) >= MIN_REUSED_SHARE, (
        f"a follow-up reused only {min(later):.0%} of what it sent "
        f"(turn by turn: {summary}); it should reuse at least {MIN_REUSED_SHARE:.0%}"
    )
    return (
        f"reused turn by turn: {summary}; "
        f"turn times {', '.join(f'{w:.0f}s' for w in waits)}"
    )
