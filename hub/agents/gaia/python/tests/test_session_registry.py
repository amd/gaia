# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Session-scoped agent retention (#2829, schema 2.12).

The sidecar advertises apiVersion 2.12, whose whole point is that a
``session_id`` resolves a RETAINED agent instead of a throwaway per call.
Without that, anything a turn puts on the instance — most visibly
``Agent.loaded_skills`` — is gone by the next turn, while the model keeps
telling the user the skill is still loaded.
"""

import threading

import pytest
from gaia_reference import session_registry as sr


class _FakeAgent:
    """Stands in for GaiaAgent: just enough surface to track identity + teardown."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.loaded_skills = {}
        self.closed = False

    def close_db(self):
        self.closed = True


@pytest.fixture
def registry(monkeypatch):
    monkeypatch.setattr(sr, "build_session_agent", lambda **kw: _FakeAgent(**kw))
    reg = sr._SessionRegistry()
    yield reg
    reg.clear()


def test_same_session_id_returns_the_same_agent(registry):
    """The regression this module exists for: turn 2 must see turn 1's agent."""
    first = registry.get_or_create("session-a")
    first.agent.loaded_skills["github-triage"] = object()

    second = registry.get_or_create("session-a")

    assert second is first
    assert second.agent is first.agent
    assert "github-triage" in second.agent.loaded_skills


def test_different_session_ids_get_isolated_agents(registry):
    a = registry.get_or_create("session-a")
    b = registry.get_or_create("session-b")

    a.agent.loaded_skills["github-triage"] = object()

    assert a.agent is not b.agent
    assert b.agent.loaded_skills == {}


def test_delete_tears_down_the_agent(registry):
    session = registry.get_or_create("session-a")
    agent = session.agent

    assert registry.delete("session-a") is True
    assert agent.closed is True
    assert registry.get("session-a") is None
    # A fresh get_or_create rebuilds rather than resurrecting the dead one.
    assert registry.get_or_create("session-a").agent is not agent


def test_delete_unknown_session_is_false(registry):
    assert registry.delete("never-existed") is False


def test_lru_cap_evicts_the_oldest_idle_session(monkeypatch):
    monkeypatch.setattr(sr, "build_session_agent", lambda **kw: _FakeAgent(**kw))
    reg = sr._SessionRegistry(max_sessions=2)

    reg.get_or_create("a")
    b = reg.get_or_create("b")
    # Re-touch "a" with an explicit, later timestamp — "a" is now MRU, "b" is
    # now LRU. Setting _last_used directly (rather than a second
    # get_or_create + relying on the clock having ticked) keeps this
    # deterministic regardless of monotonic-clock resolution.
    reg._last_used["a"] = reg._last_used["b"] + 1
    reg.get_or_create("c")  # over the cap → evicts the LRU

    # Insertion order alone (FIFO) would evict "a", the first one created —
    # this re-touch is what proves the cap tracks LAST USE, not creation order.
    assert reg.get("a") is not None
    assert reg.get("b") is None
    assert b.agent.closed is True
    assert reg.get("c") is not None
    reg.clear()


def test_cap_refuses_rather_than_evicting_a_running_turn(monkeypatch):
    """Nothing idle to evict → refuse loudly, never silently exceed the cap."""
    monkeypatch.setattr(sr, "build_session_agent", lambda **kw: _FakeAgent(**kw))
    reg = sr._SessionRegistry(max_sessions=1)

    busy = reg.get_or_create("busy")
    busy.run_lock.acquire()  # simulate a turn in flight
    try:
        with pytest.raises(RuntimeError, match="already active"):
            reg.get_or_create("newcomer")
    finally:
        busy.run_lock.release()
        reg.clear()


def test_reap_skips_a_session_mid_turn(monkeypatch):
    monkeypatch.setattr(sr, "build_session_agent", lambda **kw: _FakeAgent(**kw))
    reg = sr._SessionRegistry(idle_ttl_seconds=-1)  # everything is "expired"

    running = reg.get_or_create("running")
    running.run_lock.acquire()
    idle = reg.get_or_create("idle")
    try:
        reaped = reg.reap()
        assert "idle" in reaped
        assert "running" not in reaped
        assert reg.get("running") is not None
        assert idle.agent.closed is True
    finally:
        running.run_lock.release()
        reg.clear()


def test_concurrent_creates_for_one_id_yield_one_agent(monkeypatch):
    """Construction happens outside the lock, so the loser's agent is discarded."""
    created = []

    def fake_build(**kw):
        agent = _FakeAgent(**kw)
        created.append(agent)  # every attempt, including the ones that lose
        return agent

    monkeypatch.setattr(sr, "build_session_agent", fake_build)
    reg = sr._SessionRegistry()
    results = []
    barrier = threading.Barrier(4)

    def create():
        barrier.wait()
        results.append(reg.get_or_create("shared"))

    threads = [threading.Thread(target=create) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len({id(s) for s in results}) == 1
    winner = results[0]
    # The winning agent is one of `results`' — never returned to any caller
    # only to also get closed, since that would hand out a dead agent.
    assert winner.agent.closed is False
    # Every OTHER built agent lost the race and must have been torn down —
    # not merely dropped, or this is a handle leak (DB connections, RAG
    # index files) on every race, not just a missed assertion. The barrier
    # makes a real race likely but does not guarantee all 4 threads build
    # before the winner is registered, so assert on whatever losers actually
    # occurred rather than a fixed count.
    losers = [agent for agent in created if agent is not winner.agent]
    assert all(agent.closed for agent in losers)
    reg.clear()


# ---------------------------------------------------------------------------
# Reclaimed-after-eviction: the caller must be told when a session_id comes
# back with a fresh, skill-less agent instead of the one it had — silently
# doing that is the exact failure mode this module exists to prevent.
# ---------------------------------------------------------------------------


def test_fresh_session_id_is_never_flagged_reclaimed(registry):
    session = registry.get_or_create("never-seen-before")
    assert session.reclaimed_after_eviction is False


def test_get_or_create_after_lru_eviction_flags_reclaimed(monkeypatch):
    monkeypatch.setattr(sr, "build_session_agent", lambda **kw: _FakeAgent(**kw))
    reg = sr._SessionRegistry(max_sessions=1)

    reg.get_or_create("a")
    reg.get_or_create("b")  # over the cap → evicts "a"

    reclaimed = reg.get_or_create("a")
    assert reclaimed.reclaimed_after_eviction is True
    # The tombstone is consumed on first reuse — a THIRD, genuinely distinct
    # session_id must not inherit it.
    fresh = reg.get_or_create("never-used-before")
    assert fresh.reclaimed_after_eviction is False
    reg.clear()


def test_get_or_create_after_idle_reap_flags_reclaimed(monkeypatch):
    monkeypatch.setattr(sr, "build_session_agent", lambda **kw: _FakeAgent(**kw))
    reg = sr._SessionRegistry(idle_ttl_seconds=-1)  # everything is "expired"

    reg.get_or_create("a")
    reg.reap()

    reclaimed = reg.get_or_create("a")
    assert reclaimed.reclaimed_after_eviction is True
    reg.clear()


def test_reclaimed_flag_is_not_repeated_on_the_next_lookup(monkeypatch):
    """The registry flags it once, at creation; the caller owns consuming it."""
    monkeypatch.setattr(sr, "build_session_agent", lambda **kw: _FakeAgent(**kw))
    reg = sr._SessionRegistry(max_sessions=1)

    reg.get_or_create("a")
    reg.get_or_create("b")  # evicts "a"
    reclaimed = reg.get_or_create("a")
    assert reclaimed.reclaimed_after_eviction is True

    reclaimed.reclaimed_after_eviction = False  # server.py's consume step
    same = reg.get_or_create("a")
    assert same is reclaimed
    assert same.reclaimed_after_eviction is False
    reg.clear()


# ---------------------------------------------------------------------------
# freshly_built: unlike reclaimed_after_eviction (eviction only), this is set
# on every path that builds a session's agent for the first time in this
# process — including a true first use and, critically, a session_id the
# registry has no record of because the process itself restarted (#8083).
# ---------------------------------------------------------------------------


def test_first_use_is_flagged_freshly_built(registry):
    session = registry.get_or_create("never-seen-before")
    assert session.freshly_built is True


def test_reclaimed_after_eviction_is_also_freshly_built(monkeypatch):
    monkeypatch.setattr(sr, "build_session_agent", lambda **kw: _FakeAgent(**kw))
    reg = sr._SessionRegistry(max_sessions=1)

    reg.get_or_create("a")
    reg.get_or_create("b")  # evicts "a"

    reclaimed = reg.get_or_create("a")
    assert reclaimed.freshly_built is True
    reg.clear()


def test_freshly_built_flag_is_not_repeated_on_the_next_lookup(monkeypatch):
    """Same consume-once contract as reclaimed_after_eviction, owned by the caller."""
    monkeypatch.setattr(sr, "build_session_agent", lambda **kw: _FakeAgent(**kw))
    reg = sr._SessionRegistry(max_sessions=1)

    session = reg.get_or_create("a")
    assert session.freshly_built is True

    session.freshly_built = False  # server.py's consume step
    same = reg.get_or_create("a")
    assert same is session
    assert same.freshly_built is False
    reg.clear()


# ---------------------------------------------------------------------------
# Teardown: the helper must actually reach a real agent's handles. It probed
# only ``close_db`` — which GaiaAgent does not define — so every eviction was a
# silent no-op that leaked the whole agent while looking like it had cleaned up.
# ---------------------------------------------------------------------------


class _ClosableAgent:
    """The flagship's shape: teardown behind ``close()``, not ``close_db()``."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closed = False

    def close(self):
        self.closed = True


class _UncloseableAgent:
    """An agent with no teardown at all."""


def test_close_agent_uses_close_when_that_is_what_the_agent_has():
    agent = _ClosableAgent()
    sr.close_agent(agent)
    assert agent.closed is True


def test_close_agent_still_accepts_the_email_agents_close_db():
    agent = _FakeAgent()
    sr.close_agent(agent)
    assert agent.closed is True


def test_close_agent_is_loud_when_an_agent_exposes_no_teardown(caplog):
    """A silent no-op here is the whole bug: the caller believes it cleaned up."""
    with caplog.at_level("ERROR"):
        sr.close_agent(_UncloseableAgent())
    assert any(
        "neither close() nor close_db()" in r.getMessage() for r in caplog.records
    ), caplog.text


def test_the_real_gaia_agent_exposes_the_teardown_the_registry_calls():
    """The regression itself, asserted against the shipped class rather than a
    fake — a fake that defines ``close_db`` proved nothing about GaiaAgent."""
    from gaia_reference.agent import GaiaAgent

    assert callable(getattr(GaiaAgent, "close", None)) or callable(
        getattr(GaiaAgent, "close_db", None)
    ), "GaiaAgent has no teardown, so every evicted session leaks its handles"


def test_evicting_a_session_actually_closes_a_close_only_agent(monkeypatch):
    """End-to-end of the same bug, through the registry's own eviction path."""
    monkeypatch.setattr(sr, "build_session_agent", lambda **kw: _ClosableAgent(**kw))
    reg = sr._SessionRegistry(max_sessions=1)
    first = reg.get_or_create("a")
    reg.get_or_create("b")  # evicts "a"
    assert first.agent.closed is True
    reg.clear()


# ---------------------------------------------------------------------------
# The session cap must be a real bound. The check and the install sat in two
# different lock sections with a slow agent build between them, so two creators
# for two NEW ids could both pass at len == max-1 and both install.
# ---------------------------------------------------------------------------


def test_racing_creators_for_new_ids_cannot_exceed_the_cap(monkeypatch):
    """Both racers reach the capacity check before either installs."""
    max_sessions = 4
    entered = threading.Semaphore(0)
    released = threading.Event()

    def slow_build(**kw):
        # Park INSIDE construction — exactly the window the old code left open
        # between passing the check and installing the session.
        entered.release()
        released.wait(timeout=10)
        return _FakeAgent(**kw)

    monkeypatch.setattr(sr, "build_session_agent", lambda **kw: _FakeAgent(**kw))
    reg = sr._SessionRegistry(max_sessions=max_sessions)
    # Fill to max-1, all idle so they are evictable rather than capacity errors.
    for i in range(max_sessions - 1):
        reg.get_or_create(f"filler-{i}")

    monkeypatch.setattr(sr, "build_session_agent", slow_build)
    outcomes = []

    def create(session_id):
        try:
            outcomes.append(reg.get_or_create(session_id))
        except sr.SessionCapacityError as exc:
            outcomes.append(exc)

    threads = [
        threading.Thread(target=create, args=(sid,)) for sid in ("racer-x", "racer-y")
    ]
    for t in threads:
        t.start()
    try:
        # Hold both racers inside slow_build, i.e. both past the capacity check,
        # before letting either install.
        assert entered.acquire(timeout=10)
        assert entered.acquire(timeout=10)
    finally:
        released.set()
        for t in threads:
            t.join(timeout=10)

    assert len(outcomes) == 2
    assert (
        len(reg._sessions) <= max_sessions
    ), f"cap of {max_sessions} exceeded: {sorted(reg._sessions)}"
    reg.clear()


def test_a_pending_build_counts_against_the_cap(monkeypatch):
    """The reservation, stated directly: a slot being built is a slot taken."""
    monkeypatch.setattr(sr, "build_session_agent", lambda **kw: _FakeAgent(**kw))
    reg = sr._SessionRegistry(max_sessions=2)
    reg.get_or_create("a")
    assert len(reg._sessions) + len(reg._pending) == 1
    reg.get_or_create("b")
    assert len(reg._sessions) + len(reg._pending) == 2
    reg.clear()


def test_a_failed_build_releases_its_reservation(monkeypatch):
    """A construction error must not permanently consume a session slot."""

    def boom(**kw):
        raise RuntimeError("no model server")

    monkeypatch.setattr(sr, "build_session_agent", boom)
    reg = sr._SessionRegistry(max_sessions=1)
    with pytest.raises(RuntimeError):
        reg.get_or_create("a")
    assert reg._pending == set()

    monkeypatch.setattr(sr, "build_session_agent", lambda **kw: _FakeAgent(**kw))
    assert reg.get_or_create("a") is not None
    reg.clear()


# ---------------------------------------------------------------------------
# The model a session was built with, which the server compares a later turn
# against instead of silently running the old one.
# ---------------------------------------------------------------------------


def test_a_session_records_the_model_it_was_built_with(registry):
    session = registry.get_or_create("s", model_id="model-a")
    assert session.model_id == "model-a"


def test_a_session_built_without_a_model_records_none(registry):
    assert registry.get_or_create("s").model_id is None


def test_delete_refuses_busy_session_without_losing_retention(registry):
    session = registry.get_or_create("busy")
    last_used = registry._last_used["busy"]
    with session.run_lock:
        assert registry.delete("busy") is False
        assert registry.get("busy") is session
        assert registry._last_used["busy"] == last_used
        assert session.agent.closed is False
    assert registry.delete("busy") is True
    assert session.agent.closed is True
    assert registry.get("busy") is None


def test_delete_claims_turn_lock_and_closes_outside_registry_lock(
    registry, monkeypatch
):
    session = registry.get_or_create("idle")
    observed = []

    def close(agent):
        assert session.run_lock.locked()

        def check_registry():
            observed.append(registry.get("idle"))

        thread = threading.Thread(target=check_registry)
        thread.start()
        thread.join(timeout=2)
        assert not thread.is_alive()
        agent.close_db()

    monkeypatch.setattr(sr, "close_agent", close)
    assert registry.delete("idle") is True
    assert observed == [None]
    assert session.run_lock.locked()


def test_checkout_takes_the_turn_atomically_with_eviction(monkeypatch):
    """A checked-out session is locked before any newcomer can evict it."""
    monkeypatch.setattr(sr, "build_session_agent", lambda **kw: _FakeAgent(**kw))
    reg = sr._SessionRegistry(max_sessions=1)
    try:
        session, took = reg.checkout("mine")
        assert took and session.run_lock.locked()
        with pytest.raises(RuntimeError, match="already active"):
            reg.get_or_create("newcomer")

        again, took_again = reg.checkout("mine")
        assert again is session and not took_again
    finally:
        session.run_lock.release()
        reg.clear()


def test_a_rebuilt_agent_keeps_the_sources_its_chat_has_seen():
    from types import SimpleNamespace

    seen = [("read_file", {"path": "q3.csv"}, "Revenue 12,431,220")]
    old = SimpleNamespace(conversation_history=[], _seen_sources=seen)
    new = SimpleNamespace(conversation_history=[], _seen_sources=[], config=None)
    sr._carry_session_state(old, new, "s1")
    assert new._seen_sources == seen and new._seen_sources is not seen


class _SkilledAgent(_FakeAgent):
    """A fake whose Settings can change under it and that loads skills, one broken."""

    settings_changed = False

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.conversation_history = []

    def built_settings_changed(self):
        return _SkilledAgent.settings_changed

    def load_skill(self, name):
        if name == "broken":
            raise RuntimeError("skill files are gone")
        self.loaded_skills[name] = object()


def test_changed_settings_rebuild_the_agent_with_its_skills(monkeypatch):
    monkeypatch.setattr(sr, "build_session_agent", lambda **kw: _SkilledAgent(**kw))
    monkeypatch.setattr(_SkilledAgent, "settings_changed", False)
    reg = sr._SessionRegistry()
    session, _ = reg.checkout("a", use_claude=True, claude_model="claude-x")
    old = session.agent
    old.loaded_skills.update({"coding": object(), "broken": object()})
    assert session.follow_settings() is False

    monkeypatch.setattr(_SkilledAgent, "settings_changed", True)
    assert session.follow_settings(model_id="ignored") is True
    new = session.agent
    assert old.closed is True
    assert new.kwargs == {"use_claude": True, "claude_model": "claude-x"}
    # A skill that can't load again is left out, not fatal to the turn.
    assert set(new.loaded_skills) == {"coding"}
    session.run_lock.release()
    reg.clear()


class _FakeManager:
    def __init__(self, on_pause=None):
        self.running = True
        self.on_pause = on_pause

    def pause_all(self):
        if self.on_pause:
            self.on_pause()
        was, self.running = self.running, False
        return ["notes"] if was else []


def _age(registry, session_id, seconds):
    registry._last_used[session_id] -= seconds


def test_an_unused_chat_stops_its_mcp_servers_and_keeps_its_agent(registry):
    old = registry.get_or_create("old")
    recent = registry.get_or_create("recent")
    old.agent._mcp_manager, recent.agent._mcp_manager = _FakeManager(), _FakeManager()
    _age(registry, "old", 1000)

    assert registry.pause_idle_mcp(900) == ["old"]

    assert not old.agent._mcp_manager.running
    assert recent.agent._mcp_manager.running
    assert registry.get("old") is old and not old.agent.closed
    assert old.run_lock.acquire(blocking=False), "the chat stayed locked"
    old.run_lock.release()
    assert registry.pause_idle_mcp(900) == []


def test_a_long_turn_counts_as_use_until_it_ends(registry):
    session = registry.get_or_create("long")
    session.agent._mcp_manager = _FakeManager()
    session.run_lock.acquire()
    _age(registry, "long", 5000)
    assert registry.pause_idle_mcp(900) == []
    session.run_lock.release()

    assert registry.pause_idle_mcp(900) == []
    assert session.agent._mcp_manager.running


def test_a_message_during_the_stop_waits_instead_of_being_refused(
    registry, monkeypatch
):
    from gaia_reference import server

    monkeypatch.setattr(server, "session_registry", registry)
    session = registry.get_or_create("s")
    got = []
    started = threading.Event()

    def send():
        started.set()
        got.append(server._checkout_turn("s"))

    turn = threading.Thread(target=send)

    def message_arrives():
        turn.start()
        started.wait(5)
        turn.join(0.3)

    session.agent._mcp_manager = _FakeManager(message_arrives)
    _age(registry, "s", 1000)
    assert registry.pause_idle_mcp(900) == ["s"]
    turn.join(10)
    assert got == [(session, True)]


def test_the_sweep_clears_idle_chats_without_a_new_message(monkeypatch):
    monkeypatch.setattr(sr, "build_session_agent", lambda **kw: _FakeAgent(**kw))
    monkeypatch.setattr(sr, "_SWEEP_SECONDS", 0.01)
    registry = sr._SessionRegistry(idle_ttl_seconds=0.05)
    session = registry.get_or_create("night")
    stop = threading.Event()
    sweep = threading.Thread(target=registry.sweep_until, args=(stop, 900))
    sweep.start()
    try:
        for _ in range(500):
            if session.agent.closed:
                break
            stop.wait(0.01)
        assert session.agent.closed
        assert registry.get("night") is None
    finally:
        stop.set()
        sweep.join(5)


@pytest.mark.parametrize("bad", ["0", "-5", "soon", "1.5"])
def test_a_wrong_mcp_idle_setting_is_refused_by_name(monkeypatch, bad):
    monkeypatch.setenv(sr.MCP_IDLE_ENV, bad)
    with pytest.raises(ValueError, match=sr.MCP_IDLE_ENV):
        sr.mcp_idle_seconds()


def test_the_mcp_idle_setting_defaults_to_15_minutes(monkeypatch):
    monkeypatch.delenv(sr.MCP_IDLE_ENV, raising=False)
    assert sr.mcp_idle_seconds() == 900
    monkeypatch.setenv(sr.MCP_IDLE_ENV, "60")
    assert sr.mcp_idle_seconds() == 60
