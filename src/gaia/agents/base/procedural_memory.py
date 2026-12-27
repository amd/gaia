# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
ProceduralMemoryMixin: procedural-memory orchestration for MemoryMixin (#887).

Extracted from ``memory.py`` to keep the procedural-memory layer (the
procedures vector index, skill recall, and skill synthesis) cohesive in one
module.  This is the orchestration half of the procedural loop; the pure
pipeline lives in ``skill_synthesis.py`` and the data access in
``memory_store.py``.

Not used standalone — ``MemoryMixin`` subclasses it, and every method here
resolves on a ``MemoryMixin`` host via the MRO.

Spec: docs/plans/skill-synthesis.mdx
"""

import functools
import re
import threading
import time
from datetime import datetime
from itertools import chain
from typing import Any, Dict, List, Optional, Set, Tuple

import numpy as np

from gaia.agents.base.memory_privacy import memory_writes_refused
from gaia.agents.base.skill_synthesis import (
    MIN_OUTCOMES_TO_RETIRE,
    DistilledProcedure,
    GoalCluster,
    GoalEmbedRejected,
    SynthesisConfig,
    cluster_by_goal,
    distill_cluster,
    extract_sequences,
    load_synthesis_config,
    reconcile_and_store,
)
from gaia.llm.lemonade_client import SIDE_SLOT, no_thinking_kwargs
from gaia.logger import get_logger
from gaia.utils.vector_index import METRIC_INNER_PRODUCT, FlatIndex

logger = get_logger(__name__)

#: llama-server's reply to an input longer than the embedder's batch.
_EMBED_TOO_LARGE = "too large to process"

_INCOMPLETE_MARKER = (
    "… INCOMPLETE — the remaining steps were cut to fit; this is not the "
    "full procedure."
)
# Line starts of a numbered step, a bullet, or a markdown heading.
_STEP_START_RE = re.compile(r"^[ \t]*(?:\d+[.)]|[-*+]|#{1,6})[ \t]", re.MULTILINE)
_PARAGRAPH_BREAK_RE = re.compile(r"\n[ \t]*\n")


def _cut_at_step_boundary(body: str, cap: int) -> str:
    """Return the longest prefix of ``body`` (at most ``cap`` chars) ending at a step.

    Cuts only where a step, bullet or heading begins, or at a blank line, so
    every step shown is whole.  Returns ``""`` when no boundary falls inside
    the cap (a single step longer than the whole budget).
    """
    window = body[: cap + 1]
    cuts = [m.start() for m in _STEP_START_RE.finditer(window)]
    cuts += [m.start() for m in _PARAGRAPH_BREAK_RE.finditer(window)]
    cuts = [c for c in cuts if 0 < c <= cap]
    return body[: max(cuts)].rstrip() if cuts else ""


#: Serializes every touch of a procedures vector index. Synthesis now writes to
#: it from a background thread while the live turn searches it, and the native
#: index is not safe for a concurrent add + search.
_PROC_INDEX_LOCK = threading.RLock()


class ProceduralMemoryMixin:
    """Procedural-memory methods for MemoryMixin (#887).

    Not used standalone — MemoryMixin subclasses it; every method resolves on a
    MemoryMixin host via MRO. Relies on host state/methods that
    MemoryMixin.init_memory and MemoryMixin define: self._memory_store,
    self._proc_vector_index, self._proc_vector_id_map, self._recalled_skill_prompt,
    self._recalled_skills, self._embed_text, self.chat,
    self._note_memory_write_failure.
    """

    # ==================================================================
    # Procedures Vector Index (v3 — procedural memory)
    # ==================================================================

    def _rebuild_proc_vector_index(self) -> None:
        """Build the procedures vector index from stored procedure embeddings.

        The trigger and the requests a procedure came from share a procedure
        id in this index, separate from the knowledge index. Inner product
        on L2-normalized vectors = cosine similarity, mirroring
        ``_rebuild_vector_index``.  Only ``enabled`` (and non-superseded)
        procedures are indexed, so a disabled procedure is absent from recall.
        """
        # Deferred to break the memory <-> procedural_memory import cycle; read at
        # call time, after memory.py has finished loading.
        from gaia.agents.base.memory import WRITE_FAILURE_INDEX, _blob_to_embedding

        store = self._memory_store
        if store is None:
            self._proc_vector_index = None
            self._proc_vector_id_map = []
            return

        # An erase from another chat also removes the source request vectors.
        # Sample before the scan so a concurrent erase invalidates this index.
        erase_count = store.erase_count()
        procedures = chain(
            store.iter_skills_with_embeddings(), store.iter_procedure_goals()
        )

        dim = self._active_embedding_dim()
        index = FlatIndex(dim, METRIC_INNER_PRODUCT)
        id_map: List[str] = []
        skipped = 0

        for proc in procedures:
            blob = proc.get("embedding")
            if not blob:
                continue
            try:
                vec = _blob_to_embedding(blob)
            except (ValueError, TypeError) as e:  # TypeError: a non-BLOB value
                logger.debug(
                    "[MemoryMixin] unreadable procedure embedding %s: %s",
                    proc["id"],
                    e,
                )
                skipped += 1
                continue
            if vec.shape[0] != dim:
                logger.debug(
                    "[MemoryMixin] procedure embedding %s has dim %d, expected %d",
                    proc["id"],
                    vec.shape[0],
                    dim,
                )
                skipped += 1
                continue
            norm = np.linalg.norm(vec)
            if norm > 0:
                vec = vec / norm
            index.add(vec.reshape(1, -1))
            id_map.append(proc["id"])

        if skipped:
            self._note_memory_write_failure(
                WRITE_FAILURE_INDEX,
                "[MemoryMixin] %d stored procedure search vector(s) are the wrong "
                "size or unreadable and were left out of the procedures search "
                "index, so recall by goal misses those procedures (keyword "
                "recall still finds them).",
                skipped,
            )

        with _PROC_INDEX_LOCK:
            self._proc_vector_index = index
            self._proc_vector_id_map = id_map
            self._proc_index_erase_count = erase_count
        logger.info(
            "[MemoryMixin] procedures vector index rebuilt: %d vectors", index.ntotal
        )

    def forget_learned(
        self,
        *,
        agent: Optional[str] = None,
        skill: Optional[str] = None,
    ) -> Dict[str, int]:
        """Hard-delete learned records and purge the procedures vector index."""
        counts = self._memory_store.forget_learned(agent=agent, skill=skill)
        with _PROC_INDEX_LOCK:
            self._proc_vector_index = None
            self._proc_vector_id_map = []
        self._recalled_skill_prompt = ""
        self._recalled_skills: List[DistilledProcedure] = []
        self._recalled_skill_ids: List[str] = []
        self._rebuild_proc_vector_index()
        return counts

    def _proc_vector_add(
        self,
        procedure_id: str,
        vec: np.ndarray,
        goal_embeddings: tuple[bytes, ...] = (),
    ) -> None:
        """Add a new procedure's trigger and source vectors as one batch.

        Incremental update after a procedure is stored.  Skips if
        ``procedure_id`` is already indexed (idempotent on re-store), mirroring
        ``_vector_add``.  Called from the background synthesis thread, so the
        index touch is serialized against a concurrent recall search.
        """
        if self._proc_vector_index is None:
            return
        try:
            blobs = dict.fromkeys(
                (vec.astype(np.float32, copy=False).tobytes(), *goal_embeddings)
            )
            vectors = np.stack(
                [np.frombuffer(blob, dtype=np.float32) for blob in blobs]
            )
            norms = np.linalg.norm(vectors, axis=1, keepdims=True)
            np.divide(vectors, norms, out=vectors, where=norms > 0)
            with _PROC_INDEX_LOCK:
                if procedure_id in self._proc_vector_id_map:
                    return
                self._proc_vector_index.add(vectors)
                self._proc_vector_id_map.extend([procedure_id] * len(vectors))
        except Exception as e:
            # The procedure is already persisted; surface the index miss loudly
            # (WARNING, not debug) so a recall gap is visible without --debug.
            logger.warning(
                "[MemoryMixin] procedure index add failed for %s — procedure "
                "stored but absent from the recall index: %s",
                procedure_id,
                e,
            )

    def _proc_vector_search(self, query_vec: np.ndarray, top_k: int) -> List[tuple]:
        """Search the procedures vector index for the top_k nearest procedures.

        Mirrors ``_vector_search`` but over ``_proc_vector_index`` /
        ``_proc_vector_id_map``.  Assumes ``query_vec`` is already L2-normalized
        (``_embed_text`` guarantees this), so the inner-product score is cosine
        similarity.  The caller applies the ``SIMILARITY_TAU`` match threshold;
        this method only ranks.

        Args:
            query_vec: L2-normalized goal vector.
            top_k: Maximum number of procedures to return.

        Returns:
            ``(procedure_id, score)`` tuples, score descending.

        Raises:
            RuntimeError: on a dimension mismatch with the index.
        """
        # Deferred to break the memory <-> procedural_memory import cycle.
        from gaia.agents.base.memory import _validated_vector_query

        best: Dict[str, float] = {}
        with _PROC_INDEX_LOCK:
            index = getattr(self, "_proc_vector_index", None)
            if index is None or index.ntotal == 0:
                return []

            query = _validated_vector_query(query_vec, index, "procedures")
            k = min(top_k, index.ntotal)
            if k < 1:
                raise ValueError(f"top_k must be >= 1 for a vector search, got {top_k}")
            # A single procedure can own all of the k nearest vectors.
            scores, indices = index.search(query, index.ntotal)
            id_map = self._proc_vector_id_map
            for score, idx in zip(scores[0], indices[0]):
                if 0 <= idx < len(id_map):
                    best.setdefault(id_map[idx], float(score))
                    if len(best) == k:
                        break
        return list(best.items())

    # ==================================================================
    # Skill Recall (procedural memory — RECALL)
    # ==================================================================

    def recall_skill(
        self, goal: str, top_k: int = 2, similarity_tau: Optional[float] = None
    ) -> List[DistilledProcedure]:
        """Recall stored procedures whose trigger matches ``goal`` (vector search).

        Rank each procedure by its best cosine match across its ``when_to_use``
        trigger and original requests. The planner and tool loader both consume
        the matched procedures. This internal method adds no ``@tool``.

        Off-states land on the conservative floor — *no procedural signal*, never
        a wrong answer (``docs/plans/skill-synthesis.mdx`` "Off-states as safe
        floors"):

        * no store (``GAIA_MEMORY_DISABLED=1`` / Lemonade unreachable at init)
          -> ``[]``;
        * empty goal or empty procedures index -> ``[]``;
        * a match below ``SIMILARITY_TAU`` -> dropped (an unrelated nearest
          neighbour is never injected);
        * a procedure disabled (``enabled=0``) or superseded since the index was
          built -> excluded at fetch time (``enabled_only=True``), so disabling a
          procedure prevents its recall even before the index is rebuilt;
        * the goal embedding failing -> logged + ``[]`` (recall is an
          enhancement; a transient embedder hiccup must not crash the user's turn
          or strip a capability the agent had pre-synthesis).

        Args:
            goal: The current user goal to match against procedure triggers.
            top_k: Maximum number of procedures to recall (default 2).
            similarity_tau: Cosine match threshold; ``None`` resolves it from
                ``memory_settings.json`` (the spec's "clustering AND recall"
                constant).  The injection path passes its already-resolved value
                so a recalling turn reads the settings file only once.

        Returns:
            Matched ``DistilledProcedure`` objects (full bodies; injection
            truncates, the row keeps the full body), best match first; ``[]``
            on any off-state.

        Raises:
            RuntimeError: a stale index (embedding dimension mismatch) or a
                second resident OpenMP runtime — both mean the search cannot
                run, which is a broken install rather than an off-state.
        """
        from gaia.agents.base.memory import (
            _load_memory_settings,  # deferred (cycle break)
        )

        store = self._memory_store
        if store is None:
            return []
        if not goal or not goal.strip():
            return []
        indexed_at = getattr(self, "_proc_index_erase_count", None)
        if indexed_at is not None and store.erased_since(indexed_at):
            self._rebuild_proc_vector_index()
        index = getattr(self, "_proc_vector_index", None)
        if index is None or index.ntotal == 0:
            # Distinct from a below-tau miss: there is nothing to even rank.
            # Expected for a new user, but also the first thing to check when
            # "recall never fires" is reported — it tells you immediately
            # whether synthesis ever ran at all.
            logger.info(
                "[MemoryMixin] procedure recall: no candidates (procedures index is empty)"
            )
            return []

        try:
            query_vec = self._embed_text(goal)
        except Exception as e:
            logger.warning(
                "[MemoryMixin] procedure recall skipped — embedding the goal "
                "failed (recall resumes once Lemonade Server is reachable): %s",
                e,
            )
            return []

        if top_k < 1:
            raise ValueError(f"top_k must be >= 1 for recall, got {top_k}")
        # The index can still hold a retired procedure. Rank distinct IDs first
        # and spend a recall slot only after the database confirms eligibility.
        matches = self._proc_vector_search(query_vec, index.ntotal)
        if not matches:
            # Distinct from a below-tau miss (below): the index had nothing to
            # even rank. Without this the "procedures exist but never recall"
            # class of bug (#6.3) is invisible short of reading the DB by hand.
            logger.info(
                "[MemoryMixin] procedure recall: no candidates from %d indexed vectors",
                index.ntotal,
            )
            return []

        tau = (
            similarity_tau
            if similarity_tau is not None
            else load_synthesis_config(_load_memory_settings()).similarity_tau
        )
        skills: List[DistilledProcedure] = []
        recalled_ids: List[str] = []
        for procedure_id, score in matches:
            if score < tau:
                break
            rows = store.search_skills(
                skill_id=procedure_id,
                enabled_only=True,
                include_superseded=False,
                limit=1,
            )
            if not rows:
                # Disabled / superseded since the index was built — the AC
                # "disabling a skill prevents recall" holds even on a stale index.
                continue
            row = rows[0]
            skills.append(
                DistilledProcedure(
                    name=row["name"],
                    when_to_use=row["when_to_use"],
                    body=row["markdown_body"],
                    tools_required=row.get("tools_required") or [],
                    skill_id=procedure_id,
                )
            )
            recalled_ids.append(procedure_id)
            if len(skills) == top_k:
                break

        # Log the outcome either way — the best score vs. tau is exactly what
        # is needed to tell "never even close" from "just short", the question
        # that was previously only answerable by reading the DB directly.
        best_score = matches[0][1]
        if skills:
            logger.info(
                "[MemoryMixin] procedure recall: matched %d "
                "procedure(s) (best score=%.3f >= tau=%.3f): %s",
                len(skills),
                best_score,
                tau,
                [s.name for s in skills],
            )
        else:
            logger.info(
                "[MemoryMixin] procedure recall: no match cleared "
                "tau among active procedures (best indexed score=%.6f, tau=%.6f among %d candidate(s))",
                best_score,
                tau,
                len(matches),
            )

        # Stamp last_used_at so `gaia memory status` can report reuse. Telemetry
        # only — a write hiccup must not crash the turn or drop the recall.
        if recalled_ids and not memory_writes_refused(self):
            try:
                store.touch_skills(recalled_ids)
            except Exception as e:
                logger.debug(
                    "[MemoryMixin] last_used_at touch failed "
                    "(recall still served): %s",
                    e,
                )
        return skills

    def _recall_skills_for_turn(
        self, goal: str
    ) -> Tuple[List[DistilledProcedure], Optional[SynthesisConfig]]:
        """Recall the procedures matching ``goal`` once, with the resolved config.

        The single per-turn recall pass shared by both consumers:
        ``_refresh_recalled_skills`` renders the prompt from the returned skills,
        and ``_recalled_skill_tools`` reads them for the tool-loader SKILL signal
        (#1451).  Recalling here once keeps that signal free — no second
        ``recall_skill`` (embed + vector search) call, so the loader adds zero TTFT cost.

        Off-states return ``([], None)`` so neither consumer fires:

        * zero-cost off-state — no procedures (new user) or memory disabled
          (``GAIA_MEMORY_DISABLED`` -> no store -> index never built) -> the
          empty-index guard short-circuits before the per-turn
          ``memory_settings.json`` read (mirrors ``recall_skill``);
        * a recall hiccup (embedder down mid-turn) -> logged + ``([], config)``,
          so the turn degrades to the pre-synthesis behavior, never crashes.
        """
        index = getattr(self, "_proc_vector_index", None)
        if index is None or index.ntotal == 0:
            return [], None

        from gaia.agents.base.memory import (
            _load_memory_settings,  # deferred (cycle break)
        )

        # Resolve thresholds once for this turn (single settings read), then pass
        # the tau down so recall_skill does not re-read the file.
        config = load_synthesis_config(_load_memory_settings())
        try:
            skills = self.recall_skill(goal, similarity_tau=config.similarity_tau)
        except Exception as e:
            logger.debug(
                "[MemoryMixin] per-turn skill recall failed "
                "(turn degrades to pre-synthesis): %s",
                e,
            )
            return [], config
        return skills, config

    def _build_recalled_skills_prompt(
        self, skills: List[DistilledProcedure], config: Optional[SynthesisConfig]
    ) -> str:
        """Render the recalled-procedure section of this turn's memory context.

        Pure renderer over the already-recalled ``skills`` (and the ``config``
        resolved alongside them by ``_recall_skills_for_turn``) — the recall and
        the single settings read happen once upstream and feed both this block
        and the loader's ``_recalled_skill_tools`` signal.  Returns ``""`` when
        ``skills`` is empty, so a turn with no recall carries nothing extra.

        A body within ``config.max_recall_body_chars`` (default 1500) is shown
        whole.  A longer one is never sliced mid-step: if a complete procedure
        ranks above it, it is dropped; otherwise it is cut at the last step,
        bullet, heading or paragraph boundary inside the cap, marked
        INCOMPLETE, and the header tells the model to plan the missing steps
        itself.  The full body always stays in the ``procedures`` row, and each
        drop or cut is logged so its frequency is observable.
        """
        if not skills:
            return ""

        cap = config.max_recall_body_chars
        blocks: List[str] = []
        shown_complete = False
        any_cut = False
        for skill in skills:
            body = skill.body
            if len(body) <= cap:
                shown_complete = True
            elif shown_complete:
                logger.info(
                    "[MemoryMixin] recall: dropped procedure %r (%d chars, cap "
                    "%d) — a complete higher-ranked procedure is already shown",
                    skill.name,
                    len(body),
                    cap,
                )
                continue
            else:
                kept = _cut_at_step_boundary(body, cap)
                body = f"{kept}\n{_INCOMPLETE_MARKER}" if kept else _INCOMPLETE_MARKER
                any_cut = True
                logger.info(
                    "[MemoryMixin] recall: truncated procedure %r (%d chars, cap "
                    "%d) at a step boundary and marked it INCOMPLETE",
                    skill.name,
                    len(skill.body),
                    cap,
                )
            blocks.append(
                f"## {skill.name}\nWhen to use: {skill.when_to_use}\n\n{body}"
            )

        header = (
            "=== RECALLED PROCEDURES (learned from past successful runs) ===\n"
            "Treat these past steps as suggestions. Use the current request to "
            "choose files and targets. Skip conflicting steps. Past approvals "
            "give no permission for this task."
        )
        if any_cut:
            header += (
                " A procedure marked INCOMPLETE is missing its later steps — it "
                "is not proven as shown. Use its steps only as a start and plan "
                "the rest, including any cleanup and verification, yourself."
            )
        return header + "\n\n" + "\n\n".join(blocks)

    def _recalled_skill_tools(self) -> List[str]:
        """Return the recalled skills' ``tools_required``, flattened and deduped.

        The tool loader's SKILL signal (#1451): the exact tools the procedure(s)
        recalled this turn used, in recall rank then declaration order, each kept
        once.  Reads the per-turn cache ``_refresh_recalled_skills`` populated
        from a single ``recall_skill`` pass — no extra embed/search work, so the
        signal adds no TTFT cost.  ``[]`` on every off-state (no recall this turn,
        memory disabled, or the cache never initialized), so the loader runs on
        CORE + semantic exactly as in Parts 1-2.
        """
        tools: List[str] = []
        seen: set[str] = set()
        for skill in getattr(self, "_recalled_skills", []):
            for tool in skill.tools_required:
                if tool not in seen:
                    seen.add(tool)
                    tools.append(tool)
        return tools

    def _refresh_recalled_skills(self, goal: str) -> None:
        """Recompute the per-turn recalled-skill state for ``goal``.

        Recalls the matching procedures **once** and caches both consumers'
        inputs: ``self._recalled_skills`` (the matched ``DistilledProcedure``
        objects, read by the tool loader through ``_recalled_skill_tools`` —
        #1451) and the rendered ``self._recalled_skill_prompt`` (#887), which
        ``_build_dynamic_memory_context`` adds to this turn's user message.  The
        single recall keeps the loader's SKILL signal free (no second
        ``recall_skill``).

        The system prompt is never touched: the recalled set changes from turn
        to turn, and rewriting the prompt for it made the server re-read the
        whole conversation.  Called per turn from the ``process_query`` override
        with the clean user goal.
        """
        skills, config = self._recall_skills_for_turn(goal)
        self._recalled_skills = skills
        self._recalled_skill_prompt = self._build_recalled_skills_prompt(skills, config)
        # A body the prompt dropped was never in context, so its outcome is not its own.
        self._recalled_skill_ids = [
            s.skill_id
            for s in skills
            if s.skill_id and f"## {s.name}\n" in self._recalled_skill_prompt
        ]

    def _note_person_decision(self, tool_name: str, approved: bool) -> None:
        """Record a person's answer to a confirmation prompt for *tool_name*.

        Called by the agent loop. Ignored outside a turn (no list to add to).
        """
        decisions = getattr(self, "_turn_person_decisions", None)
        if decisions is not None:
            decisions.append((tool_name, bool(approved)))

    def _record_procedure_outcome(self) -> None:
        """Count this turn on each procedure recalled into it (#2865).

        A procedure's outcome is a person's answers to this turn's prompts for
        the tools it lists in ``tools_required``: any decline makes it a failed
        attempt, approvals with no decline a successful one. A prompt for some
        other tool, and a turn nobody was asked about, count nothing. Once a
        procedure has ``MIN_OUTCOMES_TO_RETIRE`` outcomes since it was learned,
        a failure that leaves it below the success rate it was learned at
        disables it. That rate is judged per session: each session it was
        learned from is one success, each outcome one attempt. Outcomes counted
        before approvals were (``unscored_outcomes``) are left out of both.

        Consumes the turn's decisions, so a turn is counted once.
        """
        decisions = getattr(self, "_turn_person_decisions", None)
        self._turn_person_decisions = None
        store = getattr(self, "_memory_store", None)
        if not decisions or store is None or memory_writes_refused(self):
            return
        in_context = set(getattr(self, "_recalled_skill_ids", None) or [])
        by_outcome: Dict[bool, List[str]] = {True: [], False: []}
        for skill in getattr(self, "_recalled_skills", []):
            if skill.skill_id not in in_context:
                continue
            tools = set(skill.tools_required)
            answers = [ok for tool, ok in decisions if tool in tools]
            if answers:
                by_outcome[all(answers)].append(skill.skill_id)
        if not (by_outcome[True] or by_outcome[False]):
            return

        from gaia.agents.base.memory import (
            _load_memory_settings,  # deferred (cycle break)
        )

        erase_count = getattr(self, "_turn_erase_count", None)
        if by_outcome[True]:
            done = store.record_skill_outcome(
                by_outcome[True], True, erase_count=erase_count
            )
            logger.info("[MemoryMixin] procedure outcome: success for %s", sorted(done))
        if not by_outcome[False]:
            return
        failed = store.record_skill_outcome(
            by_outcome[False], False, erase_count=erase_count
        )
        logger.info("[MemoryMixin] procedure outcome: failure for %s", sorted(failed))
        bar = load_synthesis_config(_load_memory_settings()).min_success_rate
        for skill_id, record in failed.items():
            # An RC row's earlier outcomes have no approval count, so only the
            # ones scored since are judged.
            if record.scored_outcomes < MIN_OUTCOMES_TO_RETIRE:
                continue
            # Sessions and turns, not birth tool calls: 15 calls from three
            # sessions must not outweigh three declines.
            successes = record.learned_from + record.outcome_successes
            attempts = record.learned_from + record.scored_outcomes
            if successes / attempts >= bar:
                continue
            if store.disable_skill(skill_id):
                logger.warning(
                    "[MemoryMixin] procedure %s disabled: its record fell to "
                    "%d/%d runs, below the %.0f%% it was learned at, after people "
                    "declined its steps. It is no longer recalled; a new run "
                    "of the same goal can learn a replacement",
                    skill_id,
                    successes,
                    attempts,
                    bar * 100,
                )

    # ==================================================================
    # Skill Synthesis (procedural memory)
    # ==================================================================

    def _side_request_kwargs(self) -> Dict[str, Any]:
        """Kwargs for a short JSON side call: thinking off, on the side slot.

        Off the conversation's slot, so its prompt cache survives the call.
        """
        return {
            **no_thinking_kwargs(getattr(self.chat, "effective_model", None)),
            "id_slot": SIDE_SLOT,
        }

    def start_skill_synthesis(
        self, *, force: bool = False
    ) -> Optional[threading.Thread]:
        """Run one synthesis pass on a background thread.

        Distillation is several seconds of model time per cluster, and the
        maintenance pass that starts it sits on the user's first query — so the
        pass runs off that turn instead of in front of it.  A pass already in
        flight is left alone (its thread is returned); a host without a store
        starts nothing.

        The thread is a daemon: an unfinished pass never holds the process open,
        and whatever it did not consume is picked up next session.  Errors do
        not vanish — ``_run_skill_synthesis_pass`` logs them at ERROR with a
        traceback and keeps the exception on ``_skill_synthesis_error``.  Use
        ``wait_for_skill_synthesis`` to join it.

        Args:
            force: Re-read history synthesis already consumed (ignores the
                watermark and the per-episode marks).

        Returns:
            The running thread, or None when there is no store to read.
        """
        running = getattr(self, "_skill_synthesis_thread", None)
        if running is not None and running.is_alive():
            logger.debug(
                "[MemoryMixin] skill synthesis already running; "
                "not starting a second pass"
            )
            return running

        if getattr(self, "_memory_store", None) is None:
            return None  # memory disabled (GAIA_MEMORY_DISABLED) — no store.

        self._skill_synthesis_error = None
        thread = threading.Thread(
            target=self._run_skill_synthesis_pass,
            kwargs={"force": force},
            name="gaia-skill-synthesis",
            daemon=True,
        )
        self._skill_synthesis_thread = thread
        logger.info(
            "[MemoryMixin] skill synthesis started (background, force=%s)", force
        )
        thread.start()
        return thread

    def wait_for_skill_synthesis(self, timeout: Optional[float] = None) -> bool:
        """Block until the background synthesis pass finishes.

        The seam a caller or a test uses to observe a pass that would otherwise
        be invisible.  Returns True when no pass is running or it finished
        within ``timeout``; False when it is still going.  A pass that failed
        counts as finished — read ``_skill_synthesis_error`` for the cause.
        """
        thread = getattr(self, "_skill_synthesis_thread", None)
        if thread is None:
            return True
        thread.join(timeout)
        return not thread.is_alive()

    def _run_skill_synthesis_pass(self, force: bool = False) -> None:
        """Run one pass and log its outcome — the background thread's body.

        Thread-boundary translation only: an exception cannot propagate out of
        a thread, so it is logged at ERROR with the traceback and kept on
        ``_skill_synthesis_error`` instead of disappearing.  The pass itself
        stays fail-loud (``_synthesize_skills`` re-raises on an embedder
        failure).
        """
        started = time.monotonic()
        try:
            result = self._synthesize_skills(force=force)
        except Exception as e:
            self._skill_synthesis_error = e
            logger.error(
                "[MemoryMixin] background skill synthesis failed after %.1fs: %s",
                time.monotonic() - started,
                e,
                exc_info=True,
            )
            return

        self._skill_synthesis_result = result
        logger.info(
            "[MemoryMixin] background skill synthesis finished in %.1fs: "
            "%d episode(s) consumed, %d procedure(s) written, "
            "%d cluster(s) not usable%s",
            time.monotonic() - started,
            result["consumed"],
            result["stored"],
            result["skipped"],
            " (stopped at the call cap)" if result["capped"] else "",
        )

    def _synthesize_skills(
        self, since: Optional[str] = None, force: bool = False
    ) -> Dict:
        """Synthesize reusable procedures from clusters of successful runs.

        The Step-8 driver of the procedural-memory loop, started once per
        process by ``_run_memory_post_init`` through ``start_skill_synthesis``
        (background, off the request path).  It wires the pure
        ``skill_synthesis`` pipeline to the live seams: DETECT via
        ``MemoryStore.iter_sessions``, CLUSTER via the 768-dim embedder
        (``_embed_text``), DISTILL via ``self.chat.send_messages``, and
        RECONCILE/STORE into the ``procedures`` table, indexing each new row's
        ``when_to_use`` and the requests that taught it.

        Each pass distils only what the previous ones did not:

        * the stored **watermark** is the DETECT ``since``, so history already
          consumed is not re-read;
        * episodes an earlier pass handed to the distiller carry a **mark** and
          are dropped from the window — including ones it could not turn into a
          procedure, which would otherwise be retried on every session start;
        * at most ``max_distill_calls_per_pass`` distillation calls are spent,
          and the watermark is then left at the last fully consumed episode so
          the remainder is picked up next pass rather than skipped.

        Off-states (``docs/plans/skill-synthesis.mdx``): no store
        (``GAIA_MEMORY_DISABLED``) -> no-op; synthesis disabled in
        ``memory_settings.json`` -> skip + log INFO; no chat SDK -> skip + log.

        Fail-loud: an embedder failure re-raises (synthesis cannot proceed
        without embeddings); a distillation LLM call that raises (Lemonade
        unreachable) aborts the whole pass + logs, and those episodes stay
        unmarked so the next pass retries them.  No smaller-model fallback in
        any path.

        "Forget everything" mid-pass voids the pass: no procedure, mark, or
        watermark derived from the erased history is written.

        Args:
            since: ISO 8601 watermark override; only ``tool_history`` newer than
                this is considered.  None reads the stored watermark.
            force: Ignore the stored watermark and the per-episode marks and
                re-read the whole history — the deliberate retry after a model
                or threshold change made a cluster distillable again.

        Returns:
            ``{clusters, stored, skipped, consumed, capped}`` — ``consumed`` is
            the episodes this pass handed to the distiller, ``capped`` whether
            it stopped at the call cap.
        """
        from gaia.agents.base.memory import (  # deferred (cycle break)
            _embedding_to_blob,
            _load_memory_settings,
        )

        result = {
            "clusters": 0,
            "stored": 0,
            "skipped": 0,
            "consumed": 0,
            "capped": False,
        }

        store = self._memory_store
        if store is None:
            return result  # memory disabled (GAIA_MEMORY_DISABLED) — no store.

        config = load_synthesis_config(_load_memory_settings())
        if not config.enabled:
            logger.info(
                "[MemoryMixin] skill synthesis disabled in memory_settings.json; "
                "skipping pass"
            )
            return result

        if not hasattr(self, "chat"):
            logger.info("[MemoryMixin] no chat SDK available; skipping skill synthesis")
            return result

        # Read before the window: an erase from another chat mid-pass voids
        # every write derived from it, so each write re-checks under the lock.
        erase_count = store.erase_count()

        # DETECT — cheap SQL; no LLM, no embedder.  The watermark bounds it to
        # what no previous pass has consumed.
        watermark = since
        if watermark is None and not force:
            watermark = store.get_synthesis_watermark()
        window = extract_sequences(store, since=watermark, min_steps=config.min_steps)
        # The live session keeps producing tool calls; consuming it now would
        # mark it done and hide everything it does for the rest of the session.
        current_session = getattr(self, "_memory_session_id", None)
        window = [s for s in window if s["session_id"] != current_session]
        if not window:
            return result

        pending, already_consumed = self._drop_consumed_episodes(store, window, force)
        # A session with no user turn has no goal, so CLUSTER can never take it.
        # Left unmarked it pins the watermark and every later pass re-reads the
        # whole history behind it.
        pending, consumed_now = self._mark_unclusterable_episodes(
            store, pending, erase_count
        )
        pending, declined_ids = self._mark_declined_episodes(
            store, pending, erase_count
        )
        consumed_now.update(declined_ids)

        # CLUSTER — embedder failure RE-RAISES here (fail-loud), except a goal
        # the embedder refuses as too long, which only that session pays for.
        rejected: List[Tuple[Dict, GoalEmbedRejected]] = []
        clusters = (
            cluster_by_goal(
                pending,
                self._embed_goal,
                similarity_tau=config.similarity_tau,
                min_occurrences=config.min_occurrences,
                min_success_rate=config.min_success_rate,
                on_rejected=lambda session, err: rejected.append((session, err)),
            )
            if pending
            else []
        )
        consumed_now.update(self._mark_rejected_goals(store, rejected, erase_count))
        result["clusters"] = len(clusters)

        calls = 0
        for cluster in clusters[: config.max_clusters_per_pass]:
            if store.erased_since(erase_count):
                break
            if calls >= config.max_distill_calls_per_pass:
                result["capped"] = True
                logger.info(
                    "[MemoryMixin] skill synthesis stopped at its %d-call cap; "
                    "%d cluster(s) left for the next pass",
                    config.max_distill_calls_per_pass,
                    len(clusters) - calls,
                )
                break
            calls += 1

            # DISTILL — a raised error means Lemonade is down: skip the whole
            # pass loudly (no smaller-model fallback), per the off-state table.
            # The cluster stays unmarked, so the next pass retries it.
            try:
                candidate = distill_cluster(
                    cluster,
                    functools.partial(
                        self.chat.send_messages, **self._side_request_kwargs()
                    ),
                )
            except Exception as e:
                logger.warning(
                    "[MemoryMixin] skill synthesis pass aborted — distillation LLM "
                    "call failed (Lemonade unreachable?): %s",
                    e,
                )
                break

            if store.erased_since(erase_count):
                break

            if candidate is None:
                # SKIP sentinel, malformed, or truncated at the model's output
                # cap. Marked, so it is not re-attempted every session start.
                result["skipped"] += 1
                consumed_now.update(
                    self._mark_cluster_consumed(
                        store,
                        cluster,
                        "unusable",
                        erase_count,
                        detail=(
                            "distiller returned SKIP or a document that did not "
                            "parse (a response truncated at the output cap lands "
                            "here too)"
                        ),
                    )
                )
                logger.info(
                    "[MemoryMixin] skill synthesis: %d episode(s) for goal=%r "
                    "marked undistillable and will not be retried — "
                    "_synthesize_skills(force=True) or "
                    "MemoryStore.reset_synthesis_progress() re-opens them",
                    cluster.occurrences,
                    cluster.goal[:80],
                )
                continue

            # Embed when_to_use (its own corpus).  Embedder failure RE-RAISES.
            vec = self._embed_text(candidate.when_to_use)
            if store.erased_since(erase_count):
                break
            res = reconcile_and_store(
                candidate,
                cluster,
                store,
                embedding=_embedding_to_blob(vec),
                similarity_tau=config.similarity_tau,
                erase_count=erase_count,
            )
            if res.action == "erased":
                break
            consumed_now.update(
                self._mark_cluster_consumed(store, cluster, "distilled", erase_count)
            )
            if res.action in ("add", "update") and res.skill_id:
                if res.superseded_id and self._proc_vector_index is not None:
                    self._rebuild_proc_vector_index()
                else:
                    self._proc_vector_add(res.skill_id, vec, cluster.goal_embeddings)
                result["stored"] += 1

        result["consumed"] = len(consumed_now)
        if store.erased_since(erase_count):
            logger.info(
                "[MemoryMixin] skill synthesis: all memory was erased during the "
                "pass; nothing from it was kept"
            )
            return result
        self._advance_synthesis_watermark(
            store, window, already_consumed | consumed_now
        )
        return result

    @staticmethod
    def _drop_consumed_episodes(
        store, window: List[Dict], force: bool
    ) -> Tuple[List[Dict], Set[str]]:
        """Split ``window`` into episodes still to distil and ones already done.

        An episode is done once a pass handed it to the distiller, whatever the
        outcome — that is what stops a cluster the model could not distil from
        being re-attempted on every session start.  A marked episode with tool
        calls newer than its mark is pending again: an Agent UI chat keeps its
        id, so work done after it was consumed would otherwise never be read.
        ``force`` ignores the marks so the whole window is re-read.

        Returns:
            ``(pending, already_consumed_ids)``.
        """
        if force:
            return list(window), set()

        marks = store.get_synthesis_marks([s["session_id"] for s in window])
        # Parsed, not compared as text: the stored local offset changes with DST.
        marks = {
            s["session_id"]: marks[s["session_id"]]
            for s in window
            if s["session_id"] in marks
            and datetime.fromisoformat(s["last_at"])
            <= datetime.fromisoformat(marks[s["session_id"]]["marked_at"])
        }
        if not marks:
            return list(window), set()

        unusable = [
            mark for mark in marks.values() if mark.get("outcome") == "unusable"
        ]
        if unusable:
            logger.info(
                "[MemoryMixin] skill synthesis: %d episode(s) still skipped — an "
                "earlier pass could not distil them (e.g. goal=%r: %s). "
                "_synthesize_skills(force=True) or "
                "MemoryStore.reset_synthesis_progress() retries them",
                len(unusable),
                str(unusable[0].get("goal"))[:80],
                unusable[0].get("detail"),
            )
        return [s for s in window if s["session_id"] not in marks], set(marks)

    @staticmethod
    def _mark_declined_episodes(
        store, pending: List[Dict], erase_count: Optional[int] = None
    ) -> Tuple[List[Dict], Set[str]]:
        """Consume the episodes where a step was declined, so none is learned from.

        A declined call never ran, so it is in neither count and the rest of the
        session looks like a clean success. Clustered, such a session teaches
        the steps the person refused and supersedes the procedure they were
        refusing — resetting the record that would have retired it.

        Returns:
            ``(still_pending, consumed_ids)``.
        """
        declined = [s for s in pending if int(s.get("declined_count") or 0) > 0]
        if not declined:
            return pending, set()

        ids = [s["session_id"] for s in declined]
        store.mark_sessions_synthesized(
            ids,
            "unusable",
            detail="a step was declined, so the run is not a success to learn from",
            erase_count=erase_count,
        )
        logger.info(
            "[MemoryMixin] skill synthesis: %d episode(s) not learned from — a "
            "step in each was declined",
            len(ids),
        )
        return [s for s in pending if s["session_id"] not in set(ids)], set(ids)

    @staticmethod
    def _mark_unclusterable_episodes(
        store, pending: List[Dict], erase_count: Optional[int] = None
    ) -> Tuple[List[Dict], Set[str]]:
        """Consume the episodes CLUSTER is structurally unable to take.

        ``cluster_by_goal`` skips a session with no goal unconditionally, and a
        session has no goal when it recorded no ``role='user'`` turn.  Such an
        episode can never be handed to the distiller, so nothing would ever mark
        it — and because ``_advance_synthesis_watermark`` stops below the oldest
        unconsumed episode, one of them pins the watermark for good.  Every later
        pass then re-scans all history behind it, a cost that only grows.

        Marking the fact is not a policy choice: no future session can give a
        past session a user turn.  A one-off *goal* that has not yet reached
        ``min_occurrences`` is a different case — it may still recur — and is
        deliberately left pending.

        Returns:
            ``(still_pending, consumed_ids)``.
        """
        unclusterable = [s for s in pending if not str(s.get("goal") or "").strip()]
        if not unclusterable:
            return pending, set()

        ids = [s["session_id"] for s in unclusterable]
        store.mark_sessions_synthesized(
            ids,
            "unusable",
            detail="no user turn, so there is no goal to cluster on",
            erase_count=erase_count,
        )
        logger.debug(
            "[MemoryMixin] skill synthesis: %d episode(s) have no goal to "
            "cluster on; marked so they stop holding the watermark back",
            len(ids),
        )
        consumed = set(ids)
        return [s for s in pending if s["session_id"] not in consumed], consumed

    def _embed_goal(self, goal: str) -> np.ndarray:
        """Embed a session goal; raise ``GoalEmbedRejected`` if it is too long.

        Any other failure (Lemonade down, model missing) re-raises unchanged.
        """
        try:
            return self._embed_text(goal)
        except RuntimeError as e:
            if _EMBED_TOO_LARGE not in str(e):
                raise
            raise GoalEmbedRejected(str(e)) from e

    @staticmethod
    def _mark_rejected_goals(
        store,
        rejected: List[Tuple[Dict, GoalEmbedRejected]],
        erase_count: Optional[int] = None,
    ) -> Set[str]:
        """Consume the episodes whose goal the embedder refused.

        Left pending, each would be re-sent and refused on every session
        start and would pin the watermark below it.

        Returns:
            The consumed session ids.
        """
        by_goal: Dict[str, Tuple[List[str], GoalEmbedRejected]] = {}
        for session, err in rejected:
            by_goal.setdefault(str(session["goal"]), ([], err))[0].append(
                session["session_id"]
            )
        consumed: Set[str] = set()
        for goal, (ids, err) in by_goal.items():
            store.mark_sessions_synthesized(
                ids,
                "unusable",
                goal=goal,
                detail=f"the embedder refused the goal as too long: {str(err)[:300]}",
                erase_count=erase_count,
            )
            consumed.update(ids)
        if consumed:
            logger.warning(
                "[MemoryMixin] skill synthesis: the embedder refused %d goal(s) as "
                "too long (e.g. %r); %d episode(s) skipped. "
                "MemoryStore.reset_synthesis_progress() retries them",
                len(by_goal),
                next(iter(by_goal))[:80],
                len(consumed),
            )
        return consumed

    @staticmethod
    def _mark_cluster_consumed(
        store,
        cluster: GoalCluster,
        outcome: str,
        erase_count: Optional[int] = None,
        detail: Optional[str] = None,
    ) -> List[str]:
        """Record a cluster's episodes as consumed; return their session ids."""
        session_ids = cluster.from_sessions
        store.mark_sessions_synthesized(
            session_ids,
            outcome,
            goal=cluster.goal,
            detail=detail,
            erase_count=erase_count,
        )
        return session_ids

    @staticmethod
    def _advance_synthesis_watermark(
        store, window: List[Dict], consumed_ids: Set[str]
    ) -> Optional[str]:
        """Move the watermark to the last *fully consumed* episode in ``window``.

        The watermark is a single timestamp, so it may only pass a contiguous
        run of consumed episodes: it stops just below the oldest episode this
        pass left behind (one the call cap cut off, or one still short of
        ``min_occurrences``).  Anything above it stays in the next pass's window
        instead of being silently skipped.  It never moves backwards, so an
        explicit older ``since`` cannot re-open consumed history.

        Returns:
            The watermark now stored, or None when it did not move.
        """
        unconsumed = [s for s in window if s["session_id"] not in consumed_ids]
        if unconsumed:
            starts = [s["started_at"] for s in unconsumed if s.get("started_at")]
            if not starts:
                return None  # no floor to stop below — do not risk skipping work
            floor = min(starts)
            stamps = [
                s["last_at"]
                for s in window
                if s["session_id"] in consumed_ids
                and s.get("last_at")
                and s["last_at"] < floor
            ]
        else:
            stamps = [s["last_at"] for s in window if s.get("last_at")]
        if not stamps:
            return None

        candidate = max(stamps)
        stored = store.get_synthesis_watermark()
        if stored is not None and candidate <= stored:
            return None
        store.set_synthesis_watermark(candidate)
        logger.debug(
            "[MemoryMixin] skill synthesis watermark advanced to %s "
            "(%d episode(s) consumed, %d left for the next pass)",
            candidate,
            len(consumed_ids),
            len(unconsumed),
        )
        return candidate
