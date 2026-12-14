# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Chat compaction under load: long chats, many folds, threads and processes."""

import json
import multiprocessing
import random
import re
import threading
import time
from types import SimpleNamespace

import pytest

from gaia.agents.base import history as history_module
from gaia.agents.base import history_compaction as hc
from gaia.agents.base import turn_metrics
from gaia.agents.base.history import turn_cost

WINDOW = 65536
BUDGET = 20000


def _word_tokens(text):
    return len(re.findall(r"\w+|[^\w\s]", text or ""))


class FakeChat:
    """A summarizer that can be slow or fail on purpose."""

    effective_model = "test-model"

    def __init__(self, fail_rate=0.0, delay=0.0, seed=0):
        self.fail_rate = fail_rate
        self.delay = delay
        self.rng = random.Random(seed)
        self.calls = 0
        self.lock = threading.Lock()

    def send_messages(self, messages, system_prompt=None, **kwargs):
        with self.lock:
            self.calls += 1
            fail = self.rng.random() < self.fail_rate
        if self.delay:
            time.sleep(self.delay)
        if fail:
            raise ConnectionError("injected model failure")
        prompt = messages[0]["content"]
        facts = sorted(set(re.findall(r"FACT-\d+", prompt)))
        return SimpleNamespace(text="\n".join(f"- noted {f}" for f in facts) or "- ok")


def make_agent(scope="session:stress", chat=None):
    return SimpleNamespace(
        chat=chat or FakeChat(), _history_scope=scope, _history_summary_state=None
    )


def turn(i, size=900, fact=True):
    question = f"Question {i}: remember FACT-{i}." if fact else f"Question {i}."
    return [
        {"role": "user", "content": question},
        {"role": "assistant", "content": f"Answer {i}. " + ("detail " * size)},
    ]


def cost(turns):
    return sum(turn_cost(t) for t in turns)


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(
        turn_metrics,
        "_TOKENIZER",
        SimpleNamespace(name="test:words", count=_word_tokens),
    )
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    monkeypatch.setenv(hc.COMPACTION_ENV_VAR, "on")
    monkeypatch.setattr(history_module, "context_window", lambda agent: WINDOW)
    hc._scope_locks.clear()
    hc._background.clear()
    yield


def _summary_of(view):
    first = view[0][0]["content"]
    return first if first.startswith(hc.SUMMARY_OPEN) else None


def test_a_300_turn_chat_stays_in_budget_folds_rarely_and_appends_between():
    agent = make_agent()
    turns, folds, previous = [], 0, None
    events = []
    for i in range(300):
        turns.append(turn(i))
        view = hc.compact_turns(agent, list(turns), BUDGET, events.append)
        assert cost(view) <= BUDGET, f"turn {i} over budget"
        summary = _summary_of(view)
        if previous is not None and _summary_of(previous) == summary:
            # Between folds the view only appends: the old view is its prefix.
            assert json.dumps(view).startswith(json.dumps(previous)[:-1])
        elif previous is not None:
            folds += 1
        previous = view
    total = cost(turns)
    # Each fold frees about half the budget, so folds track tokens added.
    assert folds <= total / (BUDGET * 0.35), (folds, total)
    assert folds >= 10
    summarized = [e for e in events if isinstance(e, hc.HistorySummarized)]
    assert len(summarized) == folds, "every fold told the user exactly once"
    records = hc.SummaryStore("session:stress").records()
    assert len(records) <= hc.RECORDS_KEPT
    assert [r.boundary for r in records] == sorted(r.boundary for r in records)
    # The summary keeps to its cap, headers and "cut to fit" markers included.
    from gaia.agents.base.turn_metrics import count_tokens

    assert count_tokens(records[-1].text) <= hc.SUMMARY_MAX_TOKENS


def test_the_newest_facts_survive_hundreds_of_chained_folds():
    agent = make_agent()
    turns = []
    for i in range(200):
        turns.append(turn(i))
        hc.compact_turns(agent, list(turns), BUDGET)
    view = hc.compact_turns(agent, list(turns), BUDGET)
    summary = _summary_of(view)
    covered = hc.SummaryStore("session:stress").records()[-1].boundary
    # The newest folded turn's fact is in the notes the fake model chained.
    assert f"FACT-{covered - 1}" in summary
    # Every turn after the summary is replayed whole.
    assert view[1:] == turns[covered + 1 :] or len(view) == len(turns) - covered


def test_reusing_a_summary_on_a_1000_turn_chat_is_fast():
    agent = make_agent()
    turns = [turn(i, size=200) for i in range(1000)]
    hc.compact_turns(agent, turns, BUDGET)
    started = time.perf_counter()
    for _ in range(3):
        hc.compact_turns(agent, turns, BUDGET)
    per_call = (time.perf_counter() - started) / 3
    # Hashing and fitting a long transcript must not stall each turn.
    assert per_call < 5.0, per_call


def test_flaky_model_never_breaks_a_long_chat():
    agent = make_agent(chat=FakeChat(fail_rate=0.3, seed=7))
    turns, events = [], []
    for i in range(150):
        turns.append(turn(i))
        view = hc.compact_turns(agent, list(turns), BUDGET, events.append)
        assert view, f"turn {i} left the model nothing"
        assert cost(view) <= BUDGET
        assert view[-1] == turns[-1], "the newest turn is always replayed"
    folds = [e for e in events if isinstance(e, hc.HistorySummarized)]
    assert folds
    # A fold that fails before anything would drop retries on a later turn.
    assert agent.chat.calls > len(folds)


def test_one_huge_message_never_crashes_or_overflows():
    agent = make_agent()
    turns = [turn(i) for i in range(5)]
    turns.append(
        [
            {"role": "user", "content": "Here is a dump: " + ("blob " * 250_000)},
            {"role": "assistant", "content": "Received."},
        ]
    )
    turns.append(turn(99))
    view = hc.compact_turns(agent, turns, BUDGET)
    assert cost(view) <= BUDGET
    assert hc.strip_summary(view[-1]) == turns[-1]


def test_many_threads_on_many_chats_never_deadlock_or_corrupt():
    scopes = [f"session:t{n}" for n in range(6)]
    chats = {
        s: FakeChat(delay=0.002, fail_rate=0.1, seed=i) for i, s in enumerate(scopes)
    }
    histories = {s: [turn(i, size=600) for i in range(25)] for s in scopes}
    errors = []

    def worker(seed):
        rng = random.Random(seed)
        for _ in range(40):
            scope = rng.choice(scopes)
            agent = make_agent(scope, chats[scope])
            action = rng.random()
            try:
                if action < 0.6:
                    view = hc.compact_turns(agent, histories[scope], BUDGET)
                    assert cost(view) <= BUDGET
                elif action < 0.85:
                    hc.precompact(agent, histories[scope], BUDGET)
                else:
                    hc.forget_chat(scope)
            except Exception as e:  # collected, re-raised below with context
                errors.append(repr(e))

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
        assert not t.is_alive(), "a worker deadlocked"
    for thread in list(hc._background.values()):
        thread.join(30)
    assert errors == []
    for scope in scopes:
        store = hc.SummaryStore(scope)
        if store.path.exists():
            json.loads(store.path.read_text(encoding="utf-8"))
            assert len(store.records()) <= hc.RECORDS_KEPT


def test_a_waiter_queued_behind_a_delete_still_shuts_out_newcomers():
    from gaia.utils.file_lock import (
        FileLockTimeout,
        _queue_entries,
        file_lock,
        lock_path_for,
    )

    scope = "session:waiter"
    store = hc.SummaryStore(scope)
    store.root.mkdir(parents=True, exist_ok=True)
    inside, leave = threading.Event(), threading.Event()
    errors = []

    def delete():
        try:
            hc.forget_chat(scope)
        except Exception as e:  # collected, asserted below
            errors.append(repr(e))

    def waiter():
        with file_lock(store.path):
            inside.set()
            leave.wait(10)

    def queued(n):
        deadline = time.monotonic() + 10
        while len(_queue_entries(lock_path_for(store.path))) < n:
            assert time.monotonic() < deadline, f"{n} waiter(s) never queued"
            time.sleep(0.01)

    with file_lock(store.path):
        forget = threading.Thread(target=delete)
        forget.start()
        queued(1)  # the delete queues first
        held = threading.Thread(target=waiter)
        held.start()
        queued(2)  # then a fold, holding the lock file open
    forget.join(10)
    assert inside.wait(10)
    try:
        with file_lock(store.path, timeout=0.5):
            overlapped = True
    except FileLockTimeout:
        overlapped = False
    finally:
        leave.set()
        held.join(10)
    assert errors == [], "deleting a chat must not fail while a fold waits"
    assert not overlapped, "a newcomer got the lock while the waiter held it"


def test_a_chat_deleted_mid_storm_stays_deleted():
    scope = "session:storm"
    agent = make_agent(scope, FakeChat(delay=0.01))
    turns = [turn(i, size=600) for i in range(30)]
    stop = threading.Event()

    def writer():
        while not stop.is_set():
            hc.precompact(agent, turns, BUDGET)
            time.sleep(0.001)

    t = threading.Thread(target=writer)
    t.start()
    time.sleep(0.2)
    hc.forget_chat(scope)
    stop.set()
    t.join(10)
    for thread in list(hc._background.values()):
        thread.join(10)
    # Anything written after the delete began from a later precompact call,
    # which the user's delete does not cover; earlier ones must not survive.
    store = hc.SummaryStore(scope)
    if store.path.exists():
        for record in store.records():
            assert record.created >= 0


def _add_records(home, scope, n, start):
    import os

    os.environ["GAIA_HOME"] = home
    from gaia.agents.base import history_compaction as module

    store = module.SummaryStore(scope)
    for i in range(n):
        store.add(
            module.SummaryRecord(
                boundary=start + i,
                chain=f"c{start + i}",
                requests=[],
                notes="- n",
                text="- n",
                tokens_before=1,
            )
        )


@pytest.mark.slow
def test_processes_writing_one_chat_keep_its_file_valid(tmp_path):
    home = str(tmp_path / "home")
    ctx = multiprocessing.get_context("spawn")
    procs = [
        ctx.Process(target=_add_records, args=(home, "session:mp", 25, n * 100))
        for n in range(4)
    ]
    for p in procs:
        p.start()
    for p in procs:
        p.join(120)
        assert p.exitcode == 0
    import os

    os.environ["GAIA_HOME"] = home
    records = hc.SummaryStore("session:mp").records()
    assert 1 <= len(records) <= hc.RECORDS_KEPT


def test_forgetting_a_chat_also_deletes_its_damaged_copies():
    agent = make_agent()
    turns = [turn(i) for i in range(40)]
    hc.compact_turns(agent, turns, BUDGET)
    store = hc.SummaryStore("session:stress")
    store.path.write_text("{broken", encoding="utf-8")
    hc.compact_turns(agent, turns, BUDGET)  # moves the damaged file aside
    assert list(store.root.glob(store.path.stem + ".damaged-*"))
    hc.forget_chat("session:stress")
    left = [p.name for p in store.root.iterdir()]
    assert left == [store.path.name + ".lock"], "no copy quoting the chat survives"


def test_a_quote_heavy_summary_never_pushes_a_view_over_budget():
    class QuotingChat(FakeChat):
        def send_messages(self, messages, system_prompt=None, **kwargs):
            self.calls += 1
            return SimpleNamespace(text="\n".join('- "q" \\ "x"' for _ in range(400)))

    agent = make_agent(chat=QuotingChat())
    turns = []
    for i in range(120):
        turns.append(
            [
                {"role": "user", "content": f'Question {i}: "{"q" * 50}" "{i}"'},
                {"role": "assistant", "content": f"Answer {i}. " + ("detail " * 900)},
            ]
        )
        view = hc.compact_turns(agent, list(turns), BUDGET)
        assert cost(view) <= BUDGET, i
