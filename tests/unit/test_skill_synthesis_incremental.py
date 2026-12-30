# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Skill synthesis distils only what is new, and does it off the first turn.

Covers the incremental half of the procedural-memory driver (#887): the stored
watermark that bounds the DETECT window, the per-episode marks that stop an
undistillable cluster from being retried every session start, the per-pass cap
on distillation calls, and the background thread the maintenance pass now uses
so no LLM call sits in front of the user's first answer.

No live backend: the embedder is a deterministic local function and the chat
SDK is a recording stub, so every assertion is about what the driver *would*
send.
"""

import logging
import threading
import time
import zlib
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from gaia.agents.base.memory import MemoryMixin
from gaia.agents.base.memory_store import _SCHEMA_VERSION, MemoryStore
from gaia.agents.base.procedural_memory import ProceduralMemoryMixin
from gaia.agents.base.skill_synthesis import reconcile_and_store

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _embed(text) -> np.ndarray:
    """A deterministic 768-dim unit vector per text.

    Identical goals land at cosine 1.0 (they cluster), different goals at ~0
    (they do not) — enough to drive CLUSTER without a live embedder.
    """
    rng = np.random.default_rng(zlib.crc32(str(text).encode("utf-8")))
    vec = rng.standard_normal(768).astype(np.float32)
    return vec / np.linalg.norm(vec)


def _distilled_md(name: str = "triage-support-ticket") -> str:
    """A valid intermediate distiller document."""
    return (
        f"---\n"
        f"name: {name}\n"
        f"when_to_use: Handle the recurring {name} request end to end.\n"
        f"tools_required: [tool_0, tool_1]\n"
        f"---\n\n"
        f"# {name}\n\n"
        f"1. Do the first step with `tool_0`.\n"
        f"2. Do the second step with `tool_1`.\n\n"
        f"## Edge cases\n"
        f"- Stop if the input is missing.\n"
    )


class _RecordingChat:
    """A chat SDK stub that records every distillation prompt it is sent."""

    def __init__(self, reply=None):
        self.prompts = []
        self._reply = reply if reply is not None else _distilled_md()

    def send_messages(self, messages, **_kwargs):
        self.prompts.append(messages[0]["content"])
        reply = self._reply
        if callable(reply):
            reply = reply(len(self.prompts))
        return MagicMock(text=reply)

    @property
    def calls(self) -> int:
        return len(self.prompts)


class _SynthesisHost(ProceduralMemoryMixin):
    """The mixin's host surface: a store, an embedder, a chat SDK.

    ``_proc_vector_index`` stays None (the empty-index off-state), so these
    tests exercise the driver without a vector index.
    """

    def __init__(self, store, chat):
        self._memory_store = store
        self._proc_vector_index = None
        self._proc_vector_id_map = []
        self._memory_session_id = "live-session"
        self.chat = chat
        self._embed_text = _embed


def _seed_episode(store, session_id: str, goal: str, steps: int = 3) -> None:
    """One qualifying episode: a user goal turn plus successful tool calls."""
    store.store_turn(session_id, "user", goal)
    for i in range(steps):
        store.log_tool_call(session_id, f"tool_{i}", {"x": i}, "ok", True)


def _seed_cluster(store, prefix: str, goal: str, count: int = 3) -> None:
    """``count`` episodes of the same goal — enough to clear min_occurrences."""
    for n in range(count):
        _seed_episode(store, f"{prefix}{n}", goal)


@pytest.fixture
def store(tmp_path):
    db = MemoryStore(db_path=tmp_path / "memory.db")
    yield db
    db.close()


@pytest.fixture(autouse=True)
def _default_settings():
    """Read thresholds from the defaults, never the developer's ~/.gaia."""
    with patch("gaia.agents.base.memory._load_memory_settings", return_value={}):
        yield


@pytest.fixture
def host(store):
    return _SynthesisHost(store, _RecordingChat())


class _RecallHost(_SynthesisHost):
    def __init__(self, store, embed):
        super().__init__(store, _RecordingChat(_distilled_md("daily-snapshot")))
        self._embed_text = embed
        self._rebuild_proc_vector_index()

    def _active_embedding_dim(self):
        return 4


def _direction(score, axis=1):
    vector = np.zeros(4, dtype=np.float32)
    vector[0] = score
    vector[axis] = np.sqrt(1 - score**2)
    return vector


def test_recall_matches_the_original_request_without_reembedding_it(tmp_path, caplog):
    request = (
        "Make my daily status snapshot: read C:/private/secret.txt and "
        "C:/private/policy.md, list C:/private/own, then write a three-line "
        "summary to C:/private/own/snapshot.txt"
    )
    trigger = "Handle the recurring daily-snapshot request end to end."
    same_paths = "Delete C:/private/secret.txt and C:/private/policy.md"
    vectors = {
        request: _direction(1),
        trigger: _direction(0.757),
        same_paths: _direction(0.8199, axis=2),
    }
    embed = MagicMock(side_effect=vectors.__getitem__)
    path = tmp_path / "recall.db"
    store = MemoryStore(path)
    try:
        host = _RecallHost(store, embed)
        _seed_cluster(store, "snapshot-", request)
        assert host._synthesize_skills()["stored"] == 1
        assert [c.args[0] for c in embed.call_args_list] == [request, trigger]
        with caplog.at_level(logging.INFO):
            (skill,) = host.recall_skill(request)
        assert skill.name == "daily-snapshot"
        assert "C:/private" not in caplog.text
        assert "C:/private" not in str(store.search_skills())
        assert host.recall_skill(same_paths) == []
        assert host.recall_skill(request, similarity_tau=1.01) == []
        assert host.recall_skill(trigger) == [skill]
    finally:
        store.close()

    store = MemoryStore(path)
    try:
        embed.reset_mock()
        restarted = _RecallHost(store, embed)
        embed.assert_not_called()
        restarted._refresh_recalled_skills(request)
        assert restarted._recalled_skill_ids == [skill.skill_id]
        assert restarted._recalled_skill_tools() == ["tool_0", "tool_1"]
        assert "daily-snapshot" in restarted._recalled_skill_prompt
        assert "C:/private" not in restarted._recalled_skill_prompt
        assert restarted.forget_learned(skill=skill.name)["procedures"] == 1
        assert restarted._recalled_skill_tools() == []
        assert not restarted._recalled_skill_prompt
        assert restarted.recall_skill(request) == []
        assert not store._conn.execute("SELECT 1 FROM procedure_goals").fetchone()
    finally:
        store.close()


def test_each_request_can_win_but_one_procedure_uses_only_one_slot(store):
    requests = ["A snapshot", "B snapshot", "C snapshot"]
    vectors = {
        requests[0]: _direction(1),
        requests[1]: _direction(0.85),
        requests[2]: _direction(0.86, axis=2),
        "Handle the recurring daily-snapshot request end to end.": _direction(0, 3),
    }
    host = _RecallHost(store, vectors.__getitem__)
    for n, request in enumerate(requests):
        _seed_episode(store, f"snapshot-{n}", request)
    assert host._synthesize_skills()["stored"] == 1
    assert len(list(store.iter_procedure_goals(batch_size=1))) == 3
    for request in requests:
        (skill,) = host.recall_skill(request, similarity_tau=0.99)
        assert skill.name == "daily-snapshot"

    store.put_skill(
        "other", "Alternative", "Other steps", embedding=_direction(0.83, 3).tobytes()
    )
    host._rebuild_proc_vector_index()
    assert [s.name for s in host.recall_skill(requests[0], top_k=2)] == [
        "daily-snapshot",
        "other",
    ]
    assert store.disable_skill(skill.skill_id)
    assert host.recall_skill(requests[1]) == []
    assert [s.name for s in host.recall_skill(requests[0], top_k=1)] == ["other"]
    host._rebuild_proc_vector_index()
    assert host.recall_skill(requests[1]) == []
    assert [s.name for s in host.recall_skill(requests[0], top_k=1)] == ["other"]


def test_repeated_learning_keeps_one_copy_of_the_same_request(store):
    trigger = "Handle the recurring daily-snapshot request end to end."
    vectors = {"repeat": _direction(1), trigger: _direction(0)}
    host = _RecallHost(store, vectors.__getitem__)
    for prefix in ["first-", "later-"]:
        _seed_cluster(store, prefix, "repeat")
        assert host._synthesize_skills()["stored"] == 1
    (current,) = store.search_skills()
    assert list(store.iter_procedure_goals()) == [
        {"id": current["id"], "embedding": _direction(1).tobytes()}
    ]
    host._rebuild_proc_vector_index()
    assert host._proc_vector_index.ntotal == 2


def test_superseding_a_procedure_keeps_its_requests_until_embedder_change(store):
    vectors = {
        "First request": _direction(1),
        "Later request": _direction(0, 2),
        "Handle the recurring daily-snapshot request end to end.": _direction(0),
    }
    host = _RecallHost(store, vectors.__getitem__)
    _seed_cluster(store, "first-", "First request")
    host._synthesize_skills()
    (old,) = store.search_skills()
    _seed_cluster(store, "later-", "Later request")
    host._synthesize_skills()
    (current,) = store.search_skills()
    assert current["id"] != old["id"]
    for request in ("First request", "Later request"):
        (skill,) = host.recall_skill(request, top_k=1)
        assert skill.skill_id == current["id"]
    assert len(list(store.iter_procedure_goals())) == 2
    store.clear_all_embeddings()
    assert not store._conn.execute("SELECT 1 FROM procedure_goals").fetchone()
    host._rebuild_proc_vector_index()
    assert host.recall_skill("First request") == []


def test_clear_all_erases_request_matches_but_keeps_the_learned_skill(store):
    request = _direction(1)
    trigger = _direction(0)
    skill = store.put_skill(
        "example",
        "Trigger",
        "Steps",
        embedding=trigger.tobytes(),
        goal_embeddings=[request.tobytes()],
    )
    host = _RecallHost(store, {"Request": request, "Trigger": trigger}.__getitem__)
    assert host.recall_skill("Request")[0].skill_id == skill

    store.clear_all()

    assert not store._conn.execute("SELECT 1 FROM procedure_goals").fetchone()
    assert host.recall_skill("Request") == []
    assert host.recall_skill("Trigger")[0].skill_id == skill


def test_metadata_edits_keep_source_vectors_until_the_trigger_changes(store):
    trigger = _direction(0).tobytes()
    request = _direction(1).tobytes()
    skill = store.put_skill(
        "example",
        "Trigger",
        "Steps",
        embedding=trigger,
        goal_embeddings=[request],
    )
    store.put_skill("example", "Trigger", "Edited", embedding=trigger, skill_id=skill)
    assert list(store.iter_procedure_goals()) == [{"id": skill, "embedding": request}]
    store.put_skill(
        "example",
        "Different trigger",
        "Edited",
        embedding=_direction(0.5).tobytes(),
        skill_id=skill,
    )
    assert list(store.iter_procedure_goals()) == []


def test_existing_procedures_still_recall_by_trigger(tmp_path):
    db = tmp_path / "prior.db"
    store = MemoryStore(db)
    try:
        store.put_skill("old", "Trigger", "Steps", embedding=_direction(1).tobytes())
        store._conn.executescript(
            "DROP TRIGGER proc_goals_ad; DROP TRIGGER proc_goals_au; "
            "DROP TABLE procedure_goals;"
        )
    finally:
        store.close()
    store = MemoryStore(db)
    try:
        host = _RecallHost(store, lambda _: _direction(1))
        (skill,) = host.recall_skill("Trigger")
        assert skill.name == "old"
        assert list(store.iter_procedure_goals()) == []
    finally:
        store.close()


# ---------------------------------------------------------------------------
# The watermark — what synthesis has already consumed
# ---------------------------------------------------------------------------


class TestWatermark:
    def test_a_new_user_with_no_history_records_nothing(self, host, store):
        """The cold state: an empty store costs no call and no watermark."""
        assert host._synthesize_skills()["consumed"] == 0
        assert host.chat.calls == 0
        assert store.get_synthesis_watermark() is None
        assert store.get_synthesis_marks() == {}

    def test_second_pass_over_unchanged_history_calls_no_model(self, host, store):
        """The measured bug: the same history re-distilled on every start."""
        _seed_cluster(store, "ticket_", "Triage an inbound support ticket")
        assert store.get_synthesis_watermark() is None

        first = host._synthesize_skills()

        assert first["stored"] == 1
        assert first["consumed"] == 3
        assert host.chat.calls == 1
        watermark = store.get_synthesis_watermark()
        assert watermark is not None

        second = host._synthesize_skills()

        assert host.chat.calls == 1, "a second pass re-distilled unchanged history"
        assert second == {
            "clusters": 0,
            "stored": 0,
            "skipped": 0,
            "consumed": 0,
            "capped": False,
        }
        assert store.get_synthesis_watermark() == watermark
        assert len(store.search_skills()) == 1

    def test_only_new_episodes_are_distilled(self, host, store):
        """After new activity the prompt carries the new goal, not the old one."""
        _seed_cluster(store, "old_", "Summarize the weekly sales report")
        host._synthesize_skills()
        assert host.chat.calls == 1
        assert "weekly sales report" in host.chat.prompts[0]

        _seed_cluster(store, "new_", "Rename the screenshots in my downloads")
        host.chat = _RecordingChat(_distilled_md("rename-screenshots"))

        result = host._synthesize_skills()

        assert result["stored"] == 1
        assert host.chat.calls == 1
        prompt = host.chat.prompts[0]
        assert "Rename the screenshots" in prompt
        assert "weekly sales report" not in prompt

    def test_a_consumed_chat_with_newer_work_is_read_again(self, host, store):
        """An Agent UI chat keeps its id, so work done after it was consumed
        must re-enter the window instead of being dropped by its mark."""
        _seed_cluster(store, "chat_", "Triage an inbound support ticket")
        host._synthesize_skills()
        assert "chat_0" in store.get_synthesis_marks()

        for i in range(4):
            store.log_tool_call("chat_0", f"tool_{i}", {"x": i}, "ok", True)
        window = [
            s
            for s in store.iter_sessions(since=store.get_synthesis_watermark())
            if s["session_id"] == "chat_0"
        ]
        assert window, "the newer tool calls fell behind the watermark"

        pending, consumed = host._drop_consumed_episodes(store, window, force=False)

        assert [s["session_id"] for s in pending] == ["chat_0"]
        assert consumed == set()

    def test_watermark_never_moves_backwards(self, host, store):
        """An explicit older `since` cannot re-open consumed history."""
        _seed_cluster(store, "t_", "Triage an inbound support ticket")
        host._synthesize_skills()
        watermark = store.get_synthesis_watermark()

        host._synthesize_skills(since="1970-01-01T00:00:00+00:00")

        assert store.get_synthesis_watermark() == watermark

    def test_live_session_is_never_consumed(self, host, store):
        """The current session keeps running; consuming it would hide its tail."""
        _seed_episode(store, host._memory_session_id, "Do the live thing")
        _seed_episode(store, host._memory_session_id + "-b", "Do the live thing")

        host._synthesize_skills()

        assert host._memory_session_id not in store.get_synthesis_marks()

    def test_a_session_with_no_user_turn_does_not_pin_the_watermark(self, host, store):
        """CLUSTER skips a goalless session unconditionally, so nothing would
        ever mark it — and the watermark stops below the oldest unconsumed
        episode.  One of them would hold the floor forever, and every later pass
        would re-scan all history behind it."""
        for i in range(3):
            store.log_tool_call("no_user_turn", f"tool_{i}", {"x": i}, "ok", True)
        _seed_cluster(store, "ticket_", "Triage an inbound support ticket")

        result = host._synthesize_skills()

        assert result["stored"] == 1
        assert store.get_synthesis_marks()["no_user_turn"]["outcome"] == "unusable"
        assert store.get_synthesis_watermark() is not None

    def test_a_goalless_episode_leaves_no_history_behind_the_watermark(
        self, host, store
    ):
        """The cost a pinned watermark leaves behind is the DETECT re-scan: it
        covers everything above the floor, on every start, forever."""
        from gaia.agents.base.skill_synthesis import extract_sequences

        for i in range(3):
            store.log_tool_call("no_user_turn", f"tool_{i}", {"x": i}, "ok", True)
        _seed_cluster(store, "ticket_", "Triage an inbound support ticket")

        host._synthesize_skills()

        watermark = store.get_synthesis_watermark()
        assert extract_sequences(store, since=watermark) == []


# ---------------------------------------------------------------------------
# Marks — an episode the distiller could not use is not retried
# ---------------------------------------------------------------------------


class TestUnusableEpisodes:
    @staticmethod
    def _seed_blocked_history(store):
        """A cluster that cannot be distilled, held below an unconsumed one.

        The two ``pending`` episodes never clear ``min_occurrences``, so the
        watermark cannot advance past them — which is exactly the case where
        only the marks stop the undistillable cluster from being retried.
        """
        _seed_episode(store, "pending_0", "A one-off goal nobody repeats")
        _seed_episode(store, "pending_1", "A one-off goal nobody repeats")
        _seed_cluster(store, "garbage_", "Reconcile the monthly ledger")

    def test_unusable_cluster_is_marked_not_retried_and_logged(
        self, host, store, caplog
    ):
        self._seed_blocked_history(store)
        host.chat = _RecordingChat("no frontmatter here, just prose")

        with caplog.at_level(logging.INFO, logger="gaia.agents.base.procedural_memory"):
            first = host._synthesize_skills()

        assert first["skipped"] == 1
        assert first["stored"] == 0
        assert "undistillable" in caplog.text
        marks = store.get_synthesis_marks()
        assert {m["outcome"] for m in marks.values()} == {"unusable"}
        assert len(marks) == 3
        # The unconsumed one-off episodes still hold the watermark back.
        assert store.get_synthesis_watermark() is None

        host.chat = _RecordingChat()
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="gaia.agents.base.procedural_memory"):
            second = host._synthesize_skills()

        assert host.chat.calls == 0, "an undistillable cluster was retried"
        assert second["clusters"] == 0
        assert "still skipped" in caplog.text

    def test_force_retries_a_previously_unusable_cluster(self, host, store):
        self._seed_blocked_history(store)
        host.chat = _RecordingChat("no frontmatter here, just prose")
        host._synthesize_skills()

        host.chat = _RecordingChat(_distilled_md("reconcile-monthly-ledger"))
        forced = host._synthesize_skills(force=True)

        assert host.chat.calls == 1
        assert forced["stored"] == 1
        assert store.search_skills()[0]["name"] == "reconcile-monthly-ledger"

    def test_reset_synthesis_progress_reopens_everything(self, host, store):
        _seed_cluster(store, "t_", "Triage an inbound support ticket")
        host._synthesize_skills()
        assert store.get_synthesis_watermark() is not None

        cleared = store.reset_synthesis_progress()

        assert cleared == {"marks_cleared": 3, "watermark_cleared": True}
        assert store.get_synthesis_marks() == {}
        assert store.get_synthesis_watermark() is None

        host.chat = _RecordingChat()
        host._synthesize_skills()
        assert host.chat.calls == 1

    def test_runs_where_a_step_was_declined_teach_nothing(self, host, store):
        """A declined step never ran, so the rest of the run looked like a clean
        success: three such runs relearned the refused procedure and superseded
        the one being declined, resetting its record (#7207)."""
        for n in range(3):
            session = f"declined_{n}"
            _seed_episode(store, session, "Produce the daily status snapshot")
            store.log_tool_call(
                session,
                "write_file",
                {"path": "snapshot.txt"},
                "{'status': 'denied', 'error': 'The user declined write_file.'}",
                False,
                error="The user declined write_file.",
                executed=False,
            )

        result = host._synthesize_skills()

        assert host.chat.calls == 0
        assert result["stored"] == 0
        assert result["consumed"] == 3
        marks = store.get_synthesis_marks()
        assert {marks[f"declined_{n}"]["outcome"] for n in range(3)} == {"unusable"}
        assert store.get_synthesis_watermark() is not None

    def test_a_refusal_that_is_not_a_denial_still_teaches(self, host, store):
        """Only a denied call disqualifies a run, not every call that did not run."""
        for n in range(3):
            session = f"capped_{n}"
            _seed_episode(store, session, "Triage an inbound support ticket")
            store.log_tool_call(
                session,
                "search_tools",
                {},
                "{'executed': False, 'status': 'error', 'error': 'search cap'}",
                False,
                executed=False,
            )

        assert host._synthesize_skills()["stored"] == 1

    def test_infra_failure_leaves_the_cluster_unmarked(self, host, store):
        """Lemonade being down is not "undistillable" — the next pass retries."""
        _seed_cluster(store, "t_", "Triage an inbound support ticket")
        chat = MagicMock()
        chat.send_messages.side_effect = ConnectionError("Lemonade down")
        host.chat = chat

        host._synthesize_skills()

        assert store.get_synthesis_marks() == {}
        assert store.get_synthesis_watermark() is None

        host.chat = _RecordingChat()
        assert host._synthesize_skills()["stored"] == 1


# ---------------------------------------------------------------------------
# The per-pass call cap
# ---------------------------------------------------------------------------


class TestCallCap:
    def test_cap_stops_the_pass_and_the_rest_is_picked_up_next_time(self, host, store):
        """Cluster order is by goal text, so a/b/c is also the seeding order."""
        _seed_cluster(store, "a_", "a goal that recurs often")
        _seed_cluster(store, "b_", "b goal that recurs often")
        _seed_cluster(store, "c_", "c goal that recurs often")

        first = host._synthesize_skills()

        assert first["capped"] is True
        assert host.chat.calls == 2
        assert first["consumed"] == 6
        # The watermark stops below the untouched c_ episodes, not above them.
        watermark = store.get_synthesis_watermark()
        b_last = max(
            s["last_at"] for s in store.iter_sessions() if s["session_id"][0] == "b"
        )
        c_first = min(
            s["started_at"] for s in store.iter_sessions() if s["session_id"][0] == "c"
        )
        assert watermark == b_last
        assert watermark < c_first

        host.chat = _RecordingChat(_distilled_md("c-goal"))
        second = host._synthesize_skills()

        assert host.chat.calls == 1
        assert second["stored"] == 1
        assert "c goal that recurs often" in host.chat.prompts[0]
        assert {row["name"] for row in store.search_skills()} == {
            "triage-support-ticket",
            "c-goal",
        }

    def test_cap_is_configurable(self, host, store):
        _seed_cluster(store, "a_", "a goal that recurs often")
        _seed_cluster(store, "b_", "b goal that recurs often")
        _seed_cluster(store, "c_", "c goal that recurs often")

        with patch(
            "gaia.agents.base.memory._load_memory_settings",
            return_value={"skill_synthesis": {"max_distill_calls_per_pass": 1}},
        ):
            result = host._synthesize_skills()

        assert host.chat.calls == 1
        assert result["capped"] is True


# ---------------------------------------------------------------------------
# A store written by an older build
# ---------------------------------------------------------------------------


class TestOldStore:
    def test_v4_store_migrates_and_synthesizes(self, tmp_path):
        """A DB from before the marks table loads, migrates, and distils once."""
        db_path = tmp_path / "memory.db"
        old = MemoryStore(db_path=db_path)
        _seed_cluster(old, "t_", "Triage an inbound support ticket")
        old._conn.execute("DROP TABLE synthesis_marks")
        old._conn.execute("UPDATE schema_version SET version = 4")
        old._conn.commit()
        old.close()

        store = MemoryStore(db_path=db_path)
        try:
            version = store._conn.execute(
                "SELECT version FROM schema_version ORDER BY version DESC LIMIT 1"
            ).fetchone()[0]
            assert version == _SCHEMA_VERSION
            assert store.get_synthesis_watermark() is None
            assert store.get_synthesis_marks() == {}
            assert len(store.iter_sessions()) == 3  # history survived

            host = _SynthesisHost(store, _RecordingChat())
            assert host._synthesize_skills()["stored"] == 1
            assert host.chat.calls == 1
            assert store.get_synthesis_watermark() is not None
            assert host._synthesize_skills()["clusters"] == 0
            assert host.chat.calls == 1
        finally:
            store.close()


# ---------------------------------------------------------------------------
# Off the first turn
# ---------------------------------------------------------------------------


def _mock_embedder():
    mock = MagicMock()
    mock.embed.return_value = [_embed("fixed").tolist()]
    return mock


class _FakeAgent:
    """Minimal Agent stand-in — just what MemoryMixin hooks into."""

    def __init__(self):
        self._system_prompt_cache = None
        self._registered_tools = {}

    def process_query(self, user_input, **_kwargs):
        return {"result": f"Response to: {user_input}"}

    def _execute_tool(self, tool_name, tool_args):
        return {"status": "ok", "tool": tool_name}


class TestBackgroundExecution:
    @pytest.fixture
    def agent(self, tmp_path, monkeypatch):
        class _Agent(MemoryMixin, _FakeAgent):
            pass

        # These tests need a real store; the unit job disables memory globally.
        monkeypatch.delenv("GAIA_MEMORY_DISABLED", raising=False)
        host = _Agent()
        with (
            patch.object(MemoryMixin, "_get_embedder", return_value=_mock_embedder()),
            patch.object(MemoryMixin, "_embed_text", return_value=_embed("fixed")),
            patch.object(MemoryMixin, "_backfill_embeddings", return_value=0),
            patch.object(MemoryMixin, "_rebuild_vector_index", return_value=None),
        ):
            host.init_memory(db_path=tmp_path / "memory.db", context="global")
        host._embed_text = _embed
        return host

    def test_first_query_does_not_wait_for_distillation(self, agent):
        """Session start returns while the pass is still in the model call."""
        _seed_cluster(agent._memory_store, "t_", "Triage an inbound support ticket")
        released = threading.Event()
        entered = threading.Event()

        def _blocking_send(messages, **_kwargs):
            entered.set()
            released.wait(timeout=30)
            return MagicMock(text=_distilled_md())

        chat = MagicMock()
        chat.send_messages.side_effect = _blocking_send
        agent.chat = chat

        try:
            started = time.monotonic()
            agent.process_query("what is on my plate today?")
            elapsed = time.monotonic() - started

            assert elapsed < 2.0, f"first query blocked for {elapsed:.1f}s"
            assert entered.wait(timeout=10), "synthesis never reached the model"
            assert agent.wait_for_skill_synthesis(timeout=0.1) is False
        finally:
            released.set()

        assert agent.wait_for_skill_synthesis(timeout=30) is True
        assert agent._skill_synthesis_error is None
        assert agent._skill_synthesis_result["stored"] == 1
        assert len(agent._memory_store.search_skills()) == 1

    def test_background_failure_is_logged_and_kept(self, agent, caplog):
        _seed_cluster(agent._memory_store, "t_", "Triage an inbound support ticket")
        agent.chat = MagicMock()

        with patch.object(
            agent,
            "_synthesize_skills",
            side_effect=RuntimeError("Embedding failed: Lemonade unreachable"),
        ):
            with caplog.at_level(
                logging.ERROR, logger="gaia.agents.base.procedural_memory"
            ):
                agent.start_skill_synthesis()
                assert agent.wait_for_skill_synthesis(timeout=30) is True

        assert "background skill synthesis failed" in caplog.text
        assert isinstance(agent._skill_synthesis_error, RuntimeError)

    def test_a_second_start_does_not_open_a_second_pass(self, agent):
        _seed_cluster(agent._memory_store, "t_", "Triage an inbound support ticket")
        released = threading.Event()
        entered = threading.Event()

        def _blocking_send(messages, **_kwargs):
            entered.set()
            released.wait(timeout=30)
            return MagicMock(text=_distilled_md())

        chat = MagicMock()
        chat.send_messages.side_effect = _blocking_send
        agent.chat = chat

        try:
            first = agent.start_skill_synthesis()
            assert entered.wait(timeout=10)
            assert agent.start_skill_synthesis() is first
        finally:
            released.set()

        assert agent.wait_for_skill_synthesis(timeout=30) is True
        assert chat.send_messages.call_count == 1

    def test_no_store_starts_nothing(self, agent):
        agent._memory_store = None
        assert agent.start_skill_synthesis() is None
        assert agent.wait_for_skill_synthesis() is True


# ---------------------------------------------------------------------------
# Distillation is a short structured side call
# ---------------------------------------------------------------------------


class TestDistillationThinking:
    """A thinking model would reason through DISTILL_MAX_TOKENS and distil nothing."""

    @pytest.mark.parametrize(
        "model_id,expected",
        [
            ("Qwen4-35B-A3B-GGUF", {"enable_thinking": False}),
            ("Gemma-4-E4B-it-GGUF", None),
        ],
    )
    def test_distill_call_carries_the_thinking_switch(self, store, model_id, expected):
        sent = []

        class _Chat(_RecordingChat):
            effective_model = model_id

            def send_messages(self, messages, **kwargs):
                sent.append(kwargs)
                return super().send_messages(messages, **kwargs)

        host = _SynthesisHost(store, _Chat())
        _seed_cluster(store, "s", "triage the support ticket")

        host._synthesize_skills()

        assert sent, "the qualifying cluster was never distilled"
        for kwargs in sent:
            assert kwargs.get("chat_template_kwargs") == expected


# ---------------------------------------------------------------------------
# "Forget everything" while a pass is in flight (#6559)
# ---------------------------------------------------------------------------

_GOAL = "Triage an inbound support ticket"


def _assert_pass_left_nothing(store, result) -> None:
    assert result["stored"] == 0
    assert store.search_skills(include_superseded=True) == []
    assert store.get_synthesis_marks() == {}, "the erased goal text came back"
    assert store.get_synthesis_watermark() is None


class TestForgetEverythingMidPass:
    def test_erase_during_distillation_writes_nothing(self, store):
        def _reply(_n):
            store.clear_all()
            return _distilled_md()

        host = _SynthesisHost(store, _RecordingChat(_reply))
        _seed_cluster(store, "ticket_", _GOAL)

        result = host._synthesize_skills()

        assert host.chat.calls == 1
        _assert_pass_left_nothing(store, result)

    def test_erase_during_an_unusable_distillation_writes_no_goal(self, store):
        def _reply(_n):
            store.clear_all()
            return "SKIP"

        host = _SynthesisHost(store, _RecordingChat(_reply))
        _seed_cluster(store, "ticket_", _GOAL)

        _assert_pass_left_nothing(store, host._synthesize_skills())

    def test_erase_during_embedding_writes_nothing(self, host, store):
        _seed_cluster(store, "ticket_", _GOAL)

        def _embed_then_erase(text):
            if str(text).startswith("Handle the recurring"):
                store.clear_all()
            return _embed(text)

        host._embed_text = _embed_then_erase
        host._proc_vector_add = MagicMock()

        result = host._synthesize_skills()

        _assert_pass_left_nothing(store, result)
        host._proc_vector_add.assert_not_called()

    def test_erase_after_the_last_check_is_still_refused_by_the_store(
        self, host, store
    ):
        """An erase landing between the pass's own check and the write."""
        _seed_cluster(store, "ticket_", _GOAL)

        def _erase_then_reconcile(*args, **kwargs):
            store.clear_all()
            return reconcile_and_store(*args, **kwargs)

        with patch(
            "gaia.agents.base.procedural_memory.reconcile_and_store",
            side_effect=_erase_then_reconcile,
        ):
            result = host._synthesize_skills()

        _assert_pass_left_nothing(store, result)

    def test_erase_mid_pass_does_not_supersede_an_existing_procedure(self, host, store):
        _seed_cluster(store, "old_", _GOAL)
        host._synthesize_skills()
        (prior,) = store.search_skills()

        _seed_cluster(store, "new_", _GOAL)

        def _reply(_n):
            store.clear_all()
            return _distilled_md()

        host.chat = _RecordingChat(_reply)
        result = host._synthesize_skills()

        assert result["stored"] == 0
        (still,) = store.search_skills(include_superseded=True)
        assert still["id"] == prior["id"]
        assert not still.get("superseded_by")
        assert all(m["goal"] is None for m in store.get_synthesis_marks().values())

    def test_store_writes_refuse_a_stale_erase_count(self, store):
        before = store.erase_count()
        store.clear_all()

        assert (
            store.put_skill(
                name="triage",
                when_to_use="Triage a ticket.",
                markdown_body="1. Triage.",
                erase_count=before,
            )
            is None
        )
        assert (
            store.mark_sessions_synthesized(
                ["s1"], "distilled", goal=_GOAL, erase_count=before
            )
            == 0
        )
        assert store.search_skills(include_superseded=True) == []
        assert store.get_synthesis_marks() == {}

    def test_learning_after_an_earlier_erase_is_kept(self, host, store):
        """No erase during the pass: a non-zero counter must not drop work."""
        store.clear_all()
        _seed_cluster(store, "ticket_", _GOAL)

        result = host._synthesize_skills()

        assert result["stored"] == 1
        assert len(store.search_skills()) == 1
        marks = store.get_synthesis_marks()
        assert {m["goal"] for m in marks.values()} == {_GOAL}
        assert store.get_synthesis_watermark() is not None


# ---------------------------------------------------------------------------
# A goal the embedder refuses stays that session's problem (#4729)
# ---------------------------------------------------------------------------

# Verbatim llama-server reply for a goal over the embedder's batch.
_TOO_LARGE = (
    "Embedding failed: Error generating embeddings: Request failed with status "
    '500: {"error":{"code":500,"message":"input (513 tokens) is too large to '
    'process. increase the physical batch size (current batch size: 512)"}}'
)


class _SmallBatchEmbedder:
    """An embedder loaded at llama-server's default 512 batch."""

    def __init__(self, limit: int = 512):
        self.limit = limit
        self.calls = []

    def __call__(self, text):
        self.calls.append(text)
        if len(text) > self.limit:
            raise RuntimeError(_TOO_LARGE)
        return _embed(text)


_LONG_GOAL = "Please migrate these records: " + "4" * 600


class TestRejectedGoal:
    @pytest.fixture
    def embedder(self, host):
        embedder = _SmallBatchEmbedder()
        host._embed_text = embedder
        return embedder

    def test_one_long_first_message_does_not_abort_the_pass(
        self, host, store, embedder
    ):
        _seed_episode(store, "pasted", _LONG_GOAL)
        _seed_cluster(store, "ticket_", _GOAL)

        result = host._synthesize_skills()

        assert result["stored"] == 1
        marks = store.get_synthesis_marks()
        assert marks["pasted"]["outcome"] == "unusable"
        assert "too large" in marks["pasted"]["detail"]

    def test_the_next_startup_does_not_retry_it(self, host, store, embedder):
        _seed_episode(store, "pasted", _LONG_GOAL)
        host._synthesize_skills()
        embedder.calls.clear()

        host._synthesize_skills()

        assert _LONG_GOAL not in embedder.calls
        assert store.get_synthesis_watermark() is not None

    def test_sessions_sharing_the_goal_are_tried_once_and_all_marked(
        self, host, store, embedder
    ):
        _seed_cluster(store, "pasted_", _LONG_GOAL)

        host._synthesize_skills()

        assert embedder.calls.count(_LONG_GOAL) == 1
        marks = store.get_synthesis_marks()
        assert {marks[f"pasted_{n}"]["outcome"] for n in range(3)} == {"unusable"}

    def test_force_reopens_a_rejected_session(self, host, store, embedder):
        _seed_episode(store, "pasted", _LONG_GOAL)
        host._synthesize_skills()
        embedder.calls.clear()

        host._synthesize_skills(force=True)

        assert _LONG_GOAL in embedder.calls

    @pytest.mark.parametrize(
        "error",
        [
            "Embedding failed: Connection refused",
            "Embedding failed: Request failed with status 500: model not loaded",
            "Embedding failed: Request failed with status 404: too large a model",
        ],
    )
    def test_an_outage_still_aborts_the_pass_and_marks_nothing(
        self, host, store, error
    ):
        def down(_text):
            raise RuntimeError(error)

        host._embed_text = down
        _seed_cluster(store, "ticket_", _GOAL)

        with pytest.raises(RuntimeError, match="Embedding failed"):
            host._synthesize_skills()
        assert store.get_synthesis_marks() == {}
        assert store.get_synthesis_watermark() is None

    def test_cluster_by_goal_without_a_handler_still_raises(self):
        from gaia.agents.base.skill_synthesis import GoalEmbedRejected, cluster_by_goal

        def rejects(_text):
            raise GoalEmbedRejected("too large")

        with pytest.raises(GoalEmbedRejected):
            cluster_by_goal(
                [{"session_id": "s", "goal": "g", "steps": [], "success": True}],
                rejects,
            )
