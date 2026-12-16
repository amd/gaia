# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Going back to a chat, or waking an unloaded model, doesn't re-read the chat.

A fake llama-server holds one conversation slot over real HTTP: it knows whose
tokens the slot has, writes them to a file on save and reads them on restore.
"""

import json
import os
import random
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from gaia.daemon import chat_caches
from gaia.daemon.chat_caches import MIN_TOKENS, ChatCaches, forget_saved

# The fake llama-server listens on a local socket.
pytestmark = pytest.mark.allow_network

MODEL = "Qwen4-35B-A3B-GGUF"
LONG = MIN_TOKENS * 4


class FakeServer:
    """GAIA's Lemonade with one llama.cpp model, as ``/health`` describes it."""

    def __init__(self, folder):
        self.folder = folder
        self.weights = folder / "model.gguf"
        self.weights.write_bytes(b"weights")
        self.program = folder / "llama-server.exe"
        self.program.write_bytes(b"program")
        self.recipe = "llamacpp"
        self.slots = 3
        self.save_flag = True
        self.refuse = None  # an HTTP status every save answers with
        self.truncate = False
        self.busy = False
        self.intruder = None  # whose prompt takes the slot just before a save
        self.calls = []
        self.task = 0
        self.pid = 100
        self.loaded = False
        self.running = True
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def _reply(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):  # noqa: N802
                assert self.path == "/slots"
                self._reply(200, fake.slot_list())

            def do_POST(self):  # noqa: N802
                url = urlsplit(self.path)
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                action = parse_qs(url.query)["action"][0]
                assert url.path == "/slots/0"
                self._reply(*fake.act(action, body["filename"]))

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.load()

    def close(self):
        self.http.shutdown()
        self.http.server_close()

    def load(self):
        self.loaded, self.pid, self.task = True, self.pid + 1, None
        self.owner, self.tokens = None, 0

    def unload(self):
        self.loaded = False

    def health(self):
        if not self.running:
            return None
        flags = [str(self.program), "-m", str(self.weights)]
        flags += ["--parallel", str(self.slots)]
        if self.save_flag:
            flags += ["--slot-save-path", str(self.folder)]
        entry = {
            "model_name": MODEL,
            "recipe": self.recipe,
            "pid": self.pid,
            "backend_url": f"http://127.0.0.1:{self.http.server_port}/v1",
            "launch_command": flags,
        }
        other = {"model_name": "embedder", "recipe": "llamacpp", "pid": 1}
        return {"all_models_loaded": [other] + ([entry] if self.loaded else [])}

    def slot_list(self):
        slot = {"id": 0, "n_prompt_tokens": self.tokens, "is_processing": self.busy}
        if self.task is not None:
            slot["id_task"] = self.task
        return [{"id": 1, "id_task": 9999}, slot]

    def act(self, action, filename):
        self.calls.append((action, self.owner))
        path = self.folder / filename
        if action == "save":
            if self.intruder:
                self.prompt(self.intruder)
            if self.refuse:
                return self.refuse, {"error": "refused"}
            data = json.dumps([self.owner, self.tokens]).encode()
            path.write_bytes(data[:-3] if self.truncate else data)
            return 200, {"n_saved": self.tokens, "n_written": len(data)}
        self.owner, self.tokens = json.loads(path.read_bytes())
        return 200, {"n_restored": self.tokens}

    def prompt(self, owner, tokens=LONG):
        """One model call in the conversation slot. Returns the tokens it re-read."""
        if not self.loaded:
            self.load()
        known = self.tokens if self.owner == owner else 0
        self.task = (self.task or 0) + 1
        self.owner, self.tokens = owner, tokens
        return tokens - min(known, tokens)

    @property
    def saves(self):
        return [owner for action, owner in self.calls if action == "save"]


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_caches, "MIN_FREE_BYTES", 0)
    fake = FakeServer(tmp_path)
    yield fake
    fake.close()


def make(server, **over):
    options = dict(
        health=server.health,
        directory=lambda: server.folder,
        enabled=lambda: True,
        limit_bytes=lambda: 10**9,
        recipe_of=lambda _model: "llamacpp",
    )
    return ChatCaches(**{**options, **over})


@pytest.fixture
def caches(server):
    return make(server)


def turn(caches, server, chat, tokens=LONG, owner=None, model=MODEL):
    """One whole turn, as the agent runs it. Returns the tokens it re-read."""
    turn_id, field = caches.begin_turn(model, chat)
    if field and field.get("restore"):
        if not server.loaded:
            server.load()
        assert server.act("restore", field["restore"])[0] == 200
    read = server.prompt(owner or chat, tokens)
    if turn_id:
        caches.end_turn(turn_id, reported(tokens))
    return read


def reported(tokens=LONG):
    """What the agent says it used; llama.cpp never reads back the last token."""
    return tokens + 1


def files(server):
    return sorted(p.name for p in server.folder.glob("*chat-*"))


# ── What users get ────────────────────────────────────────────────────


def test_going_back_to_a_chat_does_not_read_it_again(server, caches):
    assert turn(caches, server, "a") == LONG
    assert turn(caches, server, "b") == LONG
    assert turn(caches, server, "a", LONG + 50) == 50
    assert turn(caches, server, "b", LONG + 70) == 70
    assert server.saves == ["a", "b", "a"]


def test_staying_in_one_chat_never_touches_the_disk(server, caches):
    for n in range(5):
        turn(caches, server, "a", LONG + n)
    assert server.calls == []
    assert files(server) == []


def test_a_chat_survives_an_unload(server, caches):
    turn(caches, server, "a")
    caches.save_open_chat()
    server.unload()
    assert turn(caches, server, "a", LONG + 50) == 50


def test_an_unload_after_nothing_new_saves_nothing_again(server, caches):
    turn(caches, server, "a")
    caches.save_open_chat()
    caches.save_open_chat()
    assert server.saves == ["a"]


def test_a_chat_survives_a_daemon_restart(server, caches):
    turn(caches, server, "a")
    caches.save_open_chat()
    server.unload()
    assert turn(make(server), server, "a", LONG + 50) == 50


def test_with_one_slot_the_chat_is_saved_before_a_title_takes_it(server, caches):
    server.slots = 1
    turn(caches, server, "a")
    assert server.saves == ["a"]
    server.prompt("the title request", 300)
    assert turn(caches, server, "a", LONG + 50) == 50


# ── Never the wrong text in a chat's file ─────────────────────────────


def test_a_slot_another_program_used_is_not_saved_as_the_chat(server, caches):
    turn(caches, server, "a")
    server.prompt("someone else")
    caches.save_open_chat()
    turn(caches, server, "b")
    assert server.saves == []


def test_a_turn_that_never_reached_the_model_leaves_the_slot_alone(server, caches):
    turn(caches, server, "a")
    turn_id, _ = caches.begin_turn(MODEL, "b")
    caches.end_turn(turn_id)  # stopped, or the agent failed first
    caches.save_open_chat()
    assert server.saves == ["a"]
    assert turn(caches, server, "a", LONG + 5) == 5


def test_a_reloaded_model_has_nothing_to_save(server, caches):
    turn(caches, server, "a")
    server.load()
    caches.save_open_chat()
    turn(caches, server, "b")
    assert server.saves == []


@pytest.mark.parametrize("chat", [None, ""])
def test_a_private_chat_is_never_saved_but_the_chat_before_it_is(server, caches, chat):
    turn(caches, server, "a")
    turn(caches, server, chat, owner="secret")
    caches.save_open_chat()
    turn(caches, server, "a", LONG + 5)
    caches.save_open_chat()
    assert "secret" not in server.saves
    assert server.saves[0] == "a"


# ── Two chats at once ─────────────────────────────────────────────────


def test_a_second_chat_at_once_gets_its_own_slot(server, caches):
    first, field = caches.begin_turn(MODEL, "a")
    assert field == {"slot": 0}
    second, field = caches.begin_turn(MODEL, "b")
    assert field == {"slot": 2}
    third, field = caches.begin_turn(MODEL, "c")
    assert third and field is None, "the server places a third"
    for turn_id in (third, second, first):
        caches.end_turn(turn_id)
    assert caches.begin_turn(MODEL, "d")[1] == {"slot": 0}


def test_a_chat_the_server_placed_is_never_saved_as_another(server, caches):
    server.slots = 2
    first, _ = caches.begin_turn(MODEL, "a")
    unplaced, field = caches.begin_turn(MODEL, "private one")
    assert field is None
    server.prompt("a")
    caches.end_turn(first, reported())
    again, _ = caches.begin_turn(MODEL, "a")  # starts while the other still runs
    server.prompt("a", LONG + 9)
    server.prompt("private one", LONG + 500)  # the server put it in the same slot
    caches.end_turn(again, reported(LONG + 9))
    caches.end_turn(unplaced, reported(LONG + 500))
    caches.save_open_chat()
    assert "private one" not in server.saves


@pytest.mark.parametrize("said", [None, 0, LONG - 5, LONG + 40])
def test_a_slot_that_holds_anything_but_the_turns_own_request_is_not_saved(
    server, caches, said
):
    """None is a turn the user stopped: nobody knows what its slot holds."""
    turn_id, _ = caches.begin_turn(MODEL, "a")
    server.prompt("somebody else")
    caches.end_turn(turn_id, said)
    caches.save_open_chat()
    assert server.saves == []


def test_a_turn_nobody_ended_gives_the_slot_back_once_it_is_idle_for_long(server):
    now = [0.0]
    caches = make(server, clock=lambda: now[0])
    caches.begin_turn(MODEL, "a")
    now[0] = chat_caches.STALE_TURN_S - 1
    second, field = caches.begin_turn(MODEL, "b")
    assert field == {"slot": 2}
    caches.end_turn(second)
    now[0] += 2
    server.busy = True
    third, field = caches.begin_turn(MODEL, "b")
    assert field == {"slot": 2}, "still answering, so it is not stale"
    caches.end_turn(third)
    server.busy = False
    assert caches.begin_turn(MODEL, "b")[1] == {"slot": 0}


def test_a_turn_whose_app_crashed_gives_the_slot_back(server):
    running = {7}
    caches = make(server, alive=lambda pid: pid in running)
    caches.begin_turn(MODEL, "a", pid=7)
    assert caches.begin_turn(MODEL, "b")[1] == {"slot": 2}
    running.clear()
    assert caches.begin_turn(MODEL, "c")[1] == {"slot": 0}


def test_a_chats_next_turn_replaces_one_nobody_ended(server, caches):
    caches.begin_turn(MODEL, "a")
    assert caches.begin_turn(MODEL, "a")[1] == {"slot": 0}


def test_ending_without_waiting_is_settled_by_the_next_turn(server, caches):
    turn_id, _ = caches.begin_turn(MODEL, "a")
    server.prompt("a")
    caches.end_turn(turn_id, reported(), wait=False)
    assert caches.begin_turn(MODEL, "b")[1] == {"slot": 0}
    assert server.saves == ["a"]


def test_ending_twice_or_an_unknown_turn_is_harmless(server, caches):
    turn_id, _ = caches.begin_turn(MODEL, "a")
    server.prompt("a")
    caches.end_turn(turn_id, reported())
    caches.end_turn(turn_id)
    caches.end_turn("no such turn")
    caches.save_open_chat()
    assert server.saves == ["a"]


# ── When it does nothing ──────────────────────────────────────────────


@pytest.mark.parametrize("recipe", ["flm", "loom", "cloud", "", None])
def test_only_llamacpp_models_are_managed(server, recipe):
    server.recipe = recipe
    assert make(server).begin_turn(MODEL, "a") == (None, None)
    server.unload()
    caches = make(server, recipe_of=lambda _model: recipe)
    assert caches.begin_turn(MODEL, "a") == (None, None)


def test_turned_off_it_neither_saves_nor_pins_a_slot(server):
    caches = make(server, enabled=lambda: False)
    assert caches.begin_turn(MODEL, "a") == (None, None)
    caches.save_open_chat()
    assert server.calls == []


def test_a_server_started_without_the_save_folder_is_left_alone(server, caches):
    server.save_flag = False
    assert caches.begin_turn(MODEL, "a") == (None, None)


def test_a_short_chat_is_not_worth_a_file(server, caches):
    turn(caches, server, "a", MIN_TOKENS - 1)
    caches.save_open_chat()
    assert server.calls == []


def test_a_server_on_another_machine_is_never_asked(server, caches, caplog):
    health = server.health
    caches._health = lambda: {
        "all_models_loaded": [
            {**entry, "backend_url": "http://192.0.2.1:8001/v1"}
            for entry in health()["all_models_loaded"]
        ]
    }
    turn(caches, server, "a")
    caches.save_open_chat()
    assert server.calls == []
    assert "no local address" in caplog.text


# ── Failures cost a re-read, and say so ───────────────────────────────


def test_a_refused_save_is_logged_and_the_next_chat_still_starts(
    server, caches, caplog
):
    server.refuse = 500
    turn(caches, server, "a")
    assert turn(caches, server, "b") == LONG
    assert "was not saved" in caplog.text
    assert files(server) == []


def test_a_cut_off_file_is_never_kept(server, caches, caplog):
    server.truncate = True
    turn(caches, server, "a")
    caches.save_open_chat()
    assert "incomplete" in caplog.text
    assert files(server) == []


def test_a_nearly_full_disk_is_left_alone(server, monkeypatch, caplog):
    monkeypatch.setattr(chat_caches, "MIN_FREE_BYTES", 10**18)
    caches = make(server)
    turn(caches, server, "a")
    caches.save_open_chat()
    assert server.calls == []
    assert "is free on the disk" in caplog.text


@pytest.mark.parametrize("changed", ["weights", "program"])
def test_a_file_from_another_build_is_deleted_not_restored(server, caches, changed):
    turn(caches, server, "a")
    caches.save_open_chat()
    getattr(server, changed).write_bytes(b"a newer download")
    server.unload()
    assert caches.begin_turn(MODEL, "a")[1] == {"slot": 0}
    assert files(server) == []


@pytest.mark.parametrize(
    "note", ["", "{}", "[]", "null", '{"weights": [], "program": 3}']
)
def test_a_damaged_note_is_read_as_no_saved_chat(server, caches, note):
    turn(caches, server, "a")
    caches.save_open_chat()
    next(server.folder.glob("chat-*.json")).write_text(note)
    assert turn(caches, server, "b") == LONG
    assert "restore" not in caches.begin_turn(MODEL, "a")[1]


# ── Files: limit, deletion, names ─────────────────────────────────────


def test_the_least_recently_used_chats_go_first(server, caches):
    sizes = []
    caches._limit_bytes = lambda: 10**9
    for n, chat in enumerate("abc"):
        turn(caches, server, chat)
        caches.save_open_chat()
        path = caches._path(chat, MODEL)
        os.utime(path, (1000 + n, 1000 + n))
        sizes.append(path.stat().st_size)
    turn(caches, server, "a", LONG + 5)  # used again, so "b" is now the oldest
    caches._limit_bytes = lambda: sum(sizes) + 1
    turn(caches, server, "d")
    caches.save_open_chat()
    left = {c for c in "abcd" if caches._path(c, MODEL).is_file()}
    assert left == {"a", "c", "d"}
    assert caches.usage()["chats"] == 3


def test_a_chat_bigger_than_the_limit_is_not_kept(server, caches):
    caches._limit_bytes = lambda: 1
    turn(caches, server, "a")
    caches.save_open_chat()
    assert files(server) == []


def test_deleting_a_chat_removes_its_files_for_every_model(server, caches):
    turn(caches, server, "a")
    caches.save_open_chat()
    other = caches._path("a", "another-model")
    other.write_bytes(b"x")
    turn(caches, server, "b")
    caches.save_open_chat()
    assert caches.forget("a") == 2
    assert files(server) == sorted(
        p.name
        for p in (
            caches._path("b", MODEL),
            caches._path("b", MODEL).with_suffix(".json"),
        )
    )


def test_a_deleted_chat_still_in_the_slot_is_not_saved_later(server, caches):
    turn(caches, server, "a")
    caches.forget("a")
    caches.save_open_chat()
    running, _ = caches.begin_turn(MODEL, "b")
    server.prompt("b")
    caches.forget("b")  # deleted while it was answering
    caches.end_turn(running)
    caches.save_open_chat()
    assert server.saves == []


def test_clearing_removes_everything_and_says_how_much(server, caches):
    for chat in "ab":
        turn(caches, server, chat)
        caches.save_open_chat()
    before = caches.usage()
    assert before["chats"] == 2 and before["bytes"] > 0
    assert caches.clear() == before
    assert files(server) == []
    assert server.weights.exists() and server.program.exists()


def test_a_chat_can_be_forgotten_with_no_daemon(server, caches):
    turn(caches, server, "a")
    caches.save_open_chat()
    assert forget_saved(server.folder, "a") == 1
    assert files(server) == []


@pytest.mark.parametrize(
    "chat", ["../../etc", "a/b", "C:\\x", "*", "é" * 500, "a\0b"], ids=range(6)
)
def test_no_chat_id_reaches_a_file_name(server, caches, chat):
    turn(caches, server, chat, owner="x")
    caches.save_open_chat()
    names = files(server)
    assert len(names) == 2
    # The agent refuses a name with anything else in it.
    assert all(set(n) <= set("abcdefghijklmnopqrstuvwxyz0123456789.-") for n in names)
    assert all(len(n) < 128 for n in names)


def test_a_save_cut_off_by_a_crash_is_cleaned_up(server, caches):
    (server.folder / "partial-chat-old.kv").write_bytes(b"x")
    turn(caches, server, "a")
    caches.save_open_chat()
    assert not any(n.startswith("partial-") for n in files(server))


# ── Stress ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("seed", range(4))
def test_random_use_never_mixes_chats_up(server, caches, seed):
    """Hundreds of turns, unloads, deletes and crashes: every file is its own chat's."""
    rng = random.Random(seed)
    chats = [f"chat-{n}" for n in range(12)]
    length = dict.fromkeys(chats, LONG)
    for _ in range(150):
        roll, chat = rng.random(), rng.choice(chats)
        if roll < 0.7:
            length[chat] += rng.randint(1, 60)
            turn(caches, server, chat, length[chat])
        elif roll < 0.8:
            caches.save_open_chat()
            server.unload()
        elif roll < 0.85:
            server.load()
        elif roll < 0.9:
            server.prompt("stranger", rng.randint(1, LONG))
        elif roll < 0.95:
            caches.forget(chat)
            assert not caches._path(chat, MODEL).exists()
        else:
            caches = make(server)
        for name in chats:
            path = caches._path(name, MODEL)
            if path.is_file():
                assert json.loads(path.read_bytes())[0] == name


def test_many_threads_leave_no_turn_behind(server, caches):
    errors = []

    def work(n):
        try:
            for i in range(15):
                turn_id, _ = caches.begin_turn(MODEL, f"{n}-{i % 3}")
                if turn_id:
                    caches.end_turn(turn_id, wait=bool(i % 2))
        except Exception as e:  # noqa: BLE001 -- reported below
            errors.append(e)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert errors == []
    caches._settle()
    assert caches._turns == {}


def test_a_prompt_that_slips_in_before_the_save_is_not_kept(server, caches):
    turn(caches, server, "a")
    server.intruder = "somebody else"
    caches.save_open_chat()
    assert files(server) == [] and not list(server.folder.glob("partial-*"))


@pytest.mark.parametrize("remove", ["forget", "clear"])
def test_deleting_takes_what_a_cut_off_save_left(server, caches, remove):
    turn(caches, server, "a")
    caches.save_open_chat()
    (kept,) = server.folder.glob("chat-*.kv")
    partial = server.folder / f"partial-{kept.name}"
    partial.write_bytes(b"half of the chat")
    caches.forget("a") if remove == "forget" else caches.clear()
    assert not partial.exists() and not kept.exists()


def test_a_save_that_cannot_replace_the_old_file_leaves_neither_usable(
    server, caches, monkeypatch
):
    turn(caches, server, "a")
    caches.save_open_chat()
    server.weights.write_bytes(b"a new build of the weights")
    server.load()
    turn(caches, server, "a")

    def locked(*_args):
        raise PermissionError("the file is open")

    monkeypatch.setattr(chat_caches.os, "replace", locked)
    caches.save_open_chat()
    monkeypatch.undo()
    later = make(server)  # the daemon restarted before it could save again
    assert "restore" not in later.begin_turn(MODEL, "a")[1]


def test_a_file_in_use_is_deleted_as_soon_as_it_can_be(server, caches, monkeypatch):
    turn(caches, server, "a")
    caches.save_open_chat()
    real = chat_caches.Path.unlink

    def locked(path, *args, **kwargs):
        if path.suffix == ".kv":
            raise PermissionError("the file is open")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(chat_caches.Path, "unlink", locked)
    with pytest.raises(OSError, match="in use"):
        caches.forget("a")
    monkeypatch.undo()
    assert files(server)
    make(server, enabled=lambda: False).begin_turn(MODEL, "b")
    assert files(server) == [] and not list(server.folder.glob("forget-*"))


def test_a_chat_forgotten_behind_the_daemons_back_is_not_saved(server, caches):
    """The app deleted it while the daemon was too busy to answer."""
    turn(caches, server, "a")
    chat_caches.ask_to_forget(server.folder, "a")
    caches.save_open_chat()
    assert server.saves == [] and files(server) == []


def test_a_terminals_chat_goes_when_the_terminal_was_killed(server):
    running = {7, 8}
    caches = make(server, alive=lambda pid: pid in running)
    for chat, pid in (("terminal", 7), ("other", 8)):
        turn_id, _ = caches.begin_turn(MODEL, chat, pid=pid, temporary=True)
        server.prompt(chat)
        caches.end_turn(turn_id, reported())
    caches.save_open_chat()
    running.discard(7)
    caches.tidy()
    assert caches._path("other", MODEL).exists()
    assert not caches._path("terminal", MODEL).exists()


def test_a_stop_with_no_time_left_does_not_wait_for_a_save(server, caches, caplog):
    turn(caches, server, "a")
    caches.save_open_chat(timeout=0)
    assert server.saves == [] and "no time left" in caplog.text


def test_settings_that_cannot_be_read_do_not_lose_the_next_turns(server, caplog):
    from gaia.config import GaiaConfigError

    broken = []

    def health():
        if broken:
            raise GaiaConfigError("config.json is empty")
        return server.health()

    caches = make(server)
    caches._health = health
    turn_id, _ = caches.begin_turn(MODEL, "a")
    server.prompt("a")
    broken.append(True)
    caches.end_turn(turn_id, reported(), wait=False)
    for _ in range(100):
        if "could not settle" in caplog.text:
            break
        time.sleep(0.02)
    assert "could not settle" in caplog.text
    broken.clear()
    turn(caches, server, "b")
    caches.save_open_chat()
    assert server.saves == ["b"]


def test_a_deletion_left_as_a_note_covers_the_turn_still_running(server, caches):
    turn_id, _ = caches.begin_turn(MODEL, "a")
    server.prompt("a")
    chat_caches.ask_to_forget(server.folder, "a")
    caches.end_turn(turn_id, reported())
    turn(caches, server, "b")
    assert server.saves == [] and files(server) == []


def test_turning_saving_off_mid_turn_saves_nothing_with_one_slot(server):
    on = [True]
    server.slots = 1
    caches = make(server, enabled=lambda: on[0])
    turn_id, _ = caches.begin_turn(MODEL, "a")
    server.prompt("a")
    on[0] = False
    caches.clear()
    caches.end_turn(turn_id, reported())
    assert server.saves == [] and files(server) == []


@pytest.mark.parametrize("reused", [False, True], ids=["killed", "pid reused"])
def test_a_killed_terminals_chat_goes_with_the_next_turn(server, reused):
    running, born = {7}, {7: 1000.0}
    caches = make(server, alive=lambda pid: pid in running, born=born.get)
    turn_id, _ = caches.begin_turn(MODEL, "terminal", pid=7, temporary=True)
    server.prompt("terminal")
    caches.end_turn(turn_id, reported())
    caches.save_open_chat()
    turn(caches, server, "short", tokens=10)
    assert caches._path("terminal", MODEL).exists()
    if reused:
        born[7] = 2000.0
    else:
        running.discard(7)
    turn(caches, server, "short", tokens=10)
    assert files(server) == []


def test_a_late_restore_into_the_slot_is_not_saved_as_the_chat_there(server, caches):
    turn(caches, server, "a")
    server.owner, server.tokens = "late", LONG + 50  # no new task
    caches.save_open_chat()
    assert files(server) == []


def test_a_locked_file_does_not_stop_the_daemon_from_starting(
    server, monkeypatch, caplog
):
    from unittest import mock

    monkeypatch.setattr(
        ChatCaches, "tidy", mock.Mock(side_effect=PermissionError("in use"))
    )
    owner = mock.Mock(health=server.health, cache_dir=lambda: server.folder)
    assert isinstance(chat_caches.for_owner(owner), ChatCaches)
    assert "could not tidy" in caplog.text


def test_a_killed_terminal_nobody_collected_counts_as_gone(server):
    """On Linux it stays a zombie until its parent collects it."""
    terminal = subprocess.Popen(
        [sys.executable, "-c", "input()"], stdin=subprocess.PIPE
    )
    caches = make(server)
    try:
        turn_id, _ = caches.begin_turn(MODEL, "t", pid=terminal.pid, temporary=True)
        server.prompt("t")
        caches.end_turn(turn_id, reported())
        caches.save_open_chat()
        caches.tidy()
        assert files(server)
        terminal.kill()
        for _ in range(100):
            caches.tidy()
            if not files(server):
                break
            time.sleep(0.05)
        assert files(server) == []
    finally:
        terminal.stdin.close()
        terminal.wait()
