# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""gaiacpp's memory upkeep, run by the Python agent's own memory code.

gaiacpp decides when a job runs (after a finished turn, while nobody is in a
turn) and whether it may (memory on, the chat not private). This host decides
what is kept, with :class:`~gaia.agents.base.memory.MemoryMixin`'s guards, on
the ``memory.db`` both agents share. It serves no tools.

``gaia/memory/open`` opens memory once, with its startup work (the embedder,
the vector index); gaiacpp sends it when the first turn is queued. A job is
then two requests: ``gaia/memory/extract`` asks the model and stores no memory,
and stops early, answering ``{"cancelled": true}``, once the file it names as
``cancel_file`` appears (gaiacpp creates it when a user turn starts);
``gaia/memory/apply`` writes what it proposed. ``gaia/memory/tidy`` runs the
upkeep gaiapy runs once a session (settling contradictions, folding old chats
into notes), stopped the same way between and during its model calls.

No key is taken from gaiacpp: the chat client and the embedder resolve their
servers' keys as the Python agent does, each scoped to its own server.
"""

from __future__ import annotations

import os
import secrets
import threading
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Dict, Iterator, List, Optional, Tuple

from gaia.agents.base.memory import (
    EXTRACTION_TOOL_RECORD_MAX_CALLS,
    MemoryMixin,
    _ExtractionJob,
    _is_lesson,
    tool_record_entry,
)
from gaia.agents.base.skill_synthesis import DistilledProcedure
from gaia.agents.base.tool_outcome import (
    FAILED_STATUSES,
    tool_result_dict,
    tool_result_error_fields,
    tool_result_failed,
)
from gaia.agents.base.verification import check_was_executed
from gaia.agents.tools.workspace_paths import _workspace_default
from gaia.chat.sdk import LLMCallCancelled

#: How often extract looks for its cancel file.
_CANCEL_POLL_S = 0.1

#: Proposals kept for ``apply``; one in flight is the normal case.
_MAX_PENDING = 8


def _string(params: Dict[str, Any], key: str, required: bool = True) -> str:
    value = params.get(key, "")
    if not isinstance(value, str) or (required and not value.strip()):
        raise ValueError(f"{key} must be a non-empty string")
    return value


def _optional_int(params: Dict[str, Any], key: str) -> Optional[int]:
    value = params.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{key} must be an integer")
    return value


def _tool_record(calls: Any) -> List[Dict[str, str]]:
    """gaiacpp's calls as gaiapy's ``_record_tool_call`` keeps them."""
    if calls is None:
        return []
    if not isinstance(calls, list):
        raise ValueError("tool_calls must be a list")
    record = []
    for call in calls:
        if not isinstance(call, dict) or not isinstance(call.get("tool"), str):
            raise ValueError("each tool call needs a 'tool' name")
        error = call.get("error")
        raw = error if isinstance(error, str) and error else call.get("result", "")
        record.append(
            tool_record_entry(
                call["tool"],
                call.get("arguments", {}),
                raw if isinstance(raw, str) else str(raw),
            )
        )
    return record[-EXTRACTION_TOOL_RECORD_MAX_CALLS:]


@contextmanager
def _watching(cancel_file: str, cancel: threading.Event) -> Iterator[None]:
    """Sets *cancel* once *cancel_file* exists, while the block runs."""
    if not cancel_file:
        yield
        return
    if os.path.exists(cancel_file):
        raise LLMCallCancelled("a user turn started")
    done = threading.Event()

    def watch() -> None:
        while not done.wait(_CANCEL_POLL_S):
            if os.path.exists(cancel_file):
                cancel.set()
                return

    watcher = threading.Thread(target=watch, name="gaia-memory-cancel", daemon=True)
    watcher.start()
    try:
        yield
    finally:
        done.set()
        watcher.join()


class _StoppableChat:
    """The chat client, with every model call stopped once *cancel* is set."""

    def __init__(self, chat: Any, cancel: threading.Event) -> None:
        self._chat = chat
        self._cancel = cancel
        self.stopped = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._chat, name)

    def send_messages(self, *args: Any, **kwargs: Any) -> Any:
        if self._cancel.is_set():
            self.stopped = True
            raise LLMCallCancelled("a user turn started")
        kwargs.setdefault("cancel", self._cancel)
        try:
            return self._chat.send_messages(*args, **kwargs)
        except LLMCallCancelled:
            self.stopped = True
            raise


class _UpkeepAgent(MemoryMixin):
    """A memory agent with no agent loop: a store, the chat's model, and one turn at a time.

    Everything it keeps goes through :class:`MemoryMixin`'s own extraction and guards.
    """

    def __init__(self, model: str, base_url: str, embedder: str) -> None:
        from gaia.chat.sdk import AgentConfig, AgentSDK

        self.working_directory: Optional[str] = None
        self._lesson_context_cache: Optional[str] = None
        self._memory_context = "global"  # each job sets its chat's
        self._memory_session_id = ""
        self._confirmed_lessons: set = set()
        self._session_lessons: List[Dict] = []
        self._turn_lessons: List[Dict] = []
        self._turn_failures: Dict[str, Dict] = {}
        self._turn_erase_count: Optional[int] = None
        self._incognito = (
            False  # set by init_memory; a private chat sets it for one recall
        )
        self._recalled_skills: List[DistilledProcedure] = []
        self._recalled_skill_ids: List[str] = []
        self._turn_person_decisions: Optional[List[Tuple[str, bool]]] = None
        self.init_memory(embedding_model=embedder)
        if self.memory_store is None:
            why = self.memory_unavailable_message() or "memory could not start"
            raise RuntimeError(f"Memory upkeep can't run: {why}")
        self.base_url = base_url
        self.model_id = (
            model  # gaiapy files a stored tool error under the model that hit it
        )
        self.chat = AgentSDK(AgentConfig(model=model, base_url=base_url))

    def use_model(self, model: str) -> None:
        """Read the next turns with *model*; memory itself stays open."""
        from gaia.chat.sdk import AgentConfig, AgentSDK

        if self.chat.config.model != model:
            self.chat = AgentSDK(AgentConfig(model=model, base_url=self.base_url))
        self.model_id = model

    def _lesson_workspace_root(self) -> str:
        """The project above the chat's folder, else the folder itself.

        gaiapy falls back to its own start folder; the host's says nothing about the chat.
        """
        from gaia.agents.base.project_map import resolve_project_root

        folder = _workspace_default(self)
        if not folder:
            raise ValueError("a workspace lesson needs the chat's folder")
        return resolve_project_root(None, start=folder) or folder

    def learn_from_calls(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Replay a finished turn's tool calls through gaiapy's per-call memory hooks.

        A failed call is kept as an error to avoid (unless it was refused, transient or a
        check's findings), a call that works again retires those errors, and a failure the
        turn then worked around becomes a lesson for the workspace. gaiapy runs these as each
        call returns; their effect is on later sessions, so after the turn is the same.
        """
        calls = params.get("tool_calls") or []
        if not isinstance(calls, list):
            raise ValueError("tool_calls must be a list")
        session = _string(params, "session_id")
        if session != self._memory_session_id:
            # A lesson's confidence rises once per session its fix works in.
            self._confirmed_lessons = set()
            self._session_lessons = []
        self._memory_session_id = session
        self._memory_context = _string(params, "context", required=False) or "global"
        self.working_directory = _string(params, "folder", required=False) or None
        self._lesson_context_cache = None
        self._turn_erase_count = _optional_int(params, "erase_count")
        self._turn_failures = {}
        self._turn_lessons = []
        if self._automatic_writes_off():
            return {"replayed": 0, "skipped": "memory was erased after the turn"}
        for call in calls:
            if not isinstance(call, dict) or not isinstance(call.get("tool"), str):
                raise ValueError("each tool call needs a 'tool' name")
        replayed = 0
        for call in calls:
            name = call["tool"]
            args = call.get("arguments")
            args = args if isinstance(args, dict) else {}
            raw = call.get("result", call.get("error", ""))
            parsed = tool_result_dict(raw)
            result = raw if parsed is None else parsed
            if tool_result_failed(result, FAILED_STATUSES):
                failed = tool_result_error_fields(result)
                error = str(
                    failed.get("error_brief") or failed.get("error") or "Unknown error"
                )
                self._auto_store_error(name, error, args, result)
                self._note_failure(name, args, error, result)
            elif check_was_executed(result):
                self._forget_errors_for_operation(name, args)
                self._learn_from_success(name, args)
            replayed += 1
        return {"replayed": replayed, "learned": len(self._turn_lessons)}

    def job(self, params: Dict[str, Any]) -> _ExtractionJob:
        """The turn gaiacpp sent, as gaiapy's after-turn hook would have queued it."""
        context = _string(params, "context", required=False) or "global"
        saved = params.get("saved_ids") or []
        if not isinstance(saved, list) or not all(isinstance(s, str) for s in saved):
            raise ValueError("saved_ids must be a list of ids")
        user_forgot = params.get("user_forgot", False)
        if not isinstance(user_forgot, bool):
            raise ValueError("user_forgot must be true or false")
        user_input = _string(params, "user_input")
        answer = _string(params, "assistant_response", required=False)
        tool_record = _tool_record(params.get("tool_calls"))
        erase_count = _optional_int(params, "erase_count")
        said_at = _string(params, "said_at", required=False)

        self._memory_context = context
        self._memory_session_id = _string(params, "session_id")
        # The chat's folder decides which workspace a project fact is filed under.
        self.working_directory = _string(params, "folder", required=False) or None
        self._lesson_context_cache = None
        return _ExtractionJob(
            user_input=user_input,
            assistant_response=answer,
            context=context,
            queued_at=0.0,
            tool_record=tool_record,
            read_scope=self._read_scope(),
            said_at=said_at or datetime.now().astimezone().isoformat(),
            erase_count=erase_count,
            user_forgot=user_forgot,
            # Of the rows this turn's remember / update_memory saved, the sensitive ones,
            # as _note_if_sensitive keeps them: a plain restatement of one is not stored.
            sensitive_ids=tuple(
                i
                for i in saved
                if (self.memory_store.get_item(i) or {}).get("sensitive")
            ),
            workspace=self._extraction_workspace() if context == "global" else None,
        )

    def propose(
        self, job: _ExtractionJob, cancel_file: str = ""
    ) -> Tuple[List[Dict], List[Dict]]:
        """The model's operations for *job*, and the memories it was shown; writes nothing.

        Raises LLMCallCancelled once *cancel_file* exists.
        """
        cancel = self._extraction_cancel_event()
        cancel.clear()
        with _watching(cancel_file, cancel):
            return self._propose(job)

    def tidy(self, cancel_file: str = "") -> Dict[str, Any]:
        """gaiapy's start-of-session upkeep: settle contradictions, fold old chats,
        learn procedures from repeated work, prune.

        Each model call stops once *cancel_file* exists; what a finished call
        decided is written, and the rest waits for the next run. Pruning runs
        only after a whole pass, so no old chat is deleted before it was folded.
        """
        if self._memory_upkeep_held_for_cloud():
            return {"held": "cloud"}
        cancel = threading.Event()
        chat = self.chat
        stoppable = _StoppableChat(chat, cancel)
        self.chat = stoppable
        out: Dict[str, Any] = {}
        try:
            # A user turn already started: the cancel file is there before any call.
            with _watching(cancel_file, cancel):
                try:
                    out["reconciled"] = self.reconcile_memory(max_pairs=20)
                except LLMCallCancelled:
                    return {"cancelled": True}
                except Exception as e:  # pylint: disable=broad-except
                    # As gaiapy's own run: reconciling failed, folding old chats still runs.
                    out["reconcile_error"] = f"{type(e).__name__}: {e}"
                out["consolidated"] = self.consolidate_old_sessions(max_sessions=5)
                if not stoppable.stopped:
                    try:
                        out["synthesized"] = self._synthesize_skills()
                    except LLMCallCancelled:
                        raise
                    except Exception as e:  # pylint: disable=broad-except
                        # gaiapy's pass logs and keeps its episodes for the next run too.
                        out["synthesis_error"] = f"{type(e).__name__}: {e}"
        except LLMCallCancelled:
            return {"cancelled": True}
        finally:
            self.chat = chat
        if stoppable.stopped:
            return {"cancelled": True, **out}
        try:
            out["pruned"] = self._memory_store.prune()
        except Exception as e:  # pylint: disable=broad-except
            out["prune_error"] = f"{type(e).__name__}: {e}"
        return out

    def recall(self, goal: str, private: bool) -> Dict[str, Any]:
        """gaiapy's per-turn recall of learned procedures for *goal*.

        Returns the section for the turn's message and the procedures in it, each
        with the tools a person's answers are counted against. A private chat
        recalls without marking them used, as gaiapy's does.
        """
        was = self._incognito
        self._incognito = was or private
        try:
            self._refresh_recalled_skills(goal)
        finally:
            self._incognito = was
        shown = set(self._recalled_skill_ids)
        return {
            "prompt": self._recalled_skill_prompt,
            "procedures": [
                {"id": s.skill_id, "tools": list(s.tools_required)}
                for s in self._recalled_skills
                if s.skill_id in shown
            ],
        }

    def count_outcome(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Count a finished turn on the procedures recalled into it, as gaiapy does.

        *procedures* is what ``recall`` returned for the turn; *decisions* the
        person's answers to its approval prompts, ``[tool, approved]``. A
        procedure whose record falls below the rate it was learned at is disabled.
        """
        procedures = params.get("procedures")
        decisions = params.get("decisions")
        if not isinstance(procedures, list) or not isinstance(decisions, list):
            raise ValueError("procedures and decisions must be lists")
        skills = []
        for p in procedures:
            if (
                not isinstance(p, dict)
                or not p.get("id")
                or not isinstance(p.get("tools"), list)
            ):
                raise ValueError(
                    f"a recalled procedure needs an id and its tools, got {p!r}"
                )
            skills.append(
                DistilledProcedure(
                    name="",
                    when_to_use="",
                    body="",
                    tools_required=p["tools"],
                    skill_id=p["id"],
                )
            )
        answers = []
        for d in decisions:
            if not (
                isinstance(d, list)
                and len(d) == 2
                and isinstance(d[0], str)
                and isinstance(d[1], bool)
            ):
                raise ValueError(f"a decision is [tool, approved], got {d!r}")
            answers.append((d[0], d[1]))
        self._recalled_skills = skills
        self._recalled_skill_ids = [s.skill_id for s in skills]
        self._turn_person_decisions = answers
        self._turn_erase_count = _optional_int(params, "erase_count")
        try:
            self._record_procedure_outcome()
        finally:
            self._recalled_skills, self._recalled_skill_ids = [], []
            self._turn_erase_count = None
        return {"counted": len(skills)}

    def _inference_location(self):
        """Where this host's model calls are answered, as the agent's own check reads it."""
        from gaia.llm.inference_location import resolve_inference_location

        lookup = getattr(
            getattr(self.chat, "llm_client", None), "cloud_model_provider", None
        )
        return resolve_inference_location(
            self.chat.effective_model,
            use_claude=False,
            cloud_provider_lookup=lookup if callable(lookup) else None,
        )

    def _propose(self, job: _ExtractionJob) -> Tuple[List[Dict], List[Dict]]:
        existing = [
            item
            for item in self._hybrid_search(
                job.user_input, context=job.read_scope, top_k=10, count_as_use=False
            )
            if not _is_lesson(item)
        ]
        operations = self._extract_via_llm(
            job.user_input,
            job.assistant_response,
            existing,
            job.tool_record,
            user_forgot=job.user_forgot,
        )
        return operations, existing

    def write(
        self, job: _ExtractionJob, operations: List[Dict], existing: List[Dict]
    ) -> Dict[str, int]:
        """Apply *operations* through gaiapy's guards; the counts of what changed."""
        if not operations:
            return {"stored": 0, "updated": 0, "deleted": 0}
        counts = self._execute_extraction_operations(
            operations,
            existing,
            context=job.context,
            said_at=job.said_at,
            erase_count=job.erase_count,
            sensitive_ids=job.sensitive_ids,
            workspace=job.workspace,
        )
        return {
            "stored": counts.stored,
            "updated": counts.updated,
            "deleted": counts.deleted,
        }


class MemoryHost:
    """Answers gaiacpp's ``gaia/memory/*`` requests."""

    ASKS_FIRST = False

    def __init__(self) -> None:
        self.tools: Dict[str, Dict[str, Any]] = {}
        self._agent: Optional[_UpkeepAgent] = None
        self._agent_key: Optional[Tuple[str, str]] = None
        self._pending: Dict[str, Tuple[_ExtractionJob, List[Dict], List[Dict]]] = {}

    def load(self) -> None:
        """Nothing to load: the store opens on the first job."""

    @property
    def methods(self):
        return {
            "gaia/memory/open": self.open,
            "gaia/memory/extract": self.extract,
            "gaia/memory/apply": self.apply,
            "gaia/memory/tidy": self.tidy,
            "gaia/memory/tool_lessons": self.tool_lessons,
            "gaia/memory/recall": self.recall,
            "gaia/memory/procedure_outcome": self.procedure_outcome,
        }

    def _agent_for(self, params: Dict[str, Any]) -> _UpkeepAgent:
        """One memory agent per server and embedder, kept open; a new model only changes its chat."""
        from gaia.agents.registry import machine_embedding_model

        model = _string(params, "model")
        base_url = _string(params, "base_url")
        # The PC's one embedder, as gaiapy picks it: memory's vectors all come from it.
        embedder = _string(params, "embedding_model", required=False) or (
            machine_embedding_model()
        )
        key = (base_url, embedder)
        if self._agent is not None and self._agent_key == key:
            self._agent.use_model(model)
            return self._agent
        if self._agent is not None:
            self._agent.memory_store.close()
            self._agent, self._agent_key = None, None
            self._pending.clear()  # proposals carry rows of the store just closed
        self._agent, self._agent_key = _UpkeepAgent(model, base_url, embedder), key
        return self._agent

    def open(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Open memory for the chat's model, startup work and all, before any job needs it."""
        self._agent_for(params)
        return {"open": True}

    def extract(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Ask the model what one finished turn adds to memory; store nothing yet.

        Returns ``{"token", "operations"}``, which ``apply`` writes, or
        ``{"cancelled": true}`` when the cancel file appeared first.
        """
        cancel_file = _string(params, "cancel_file", required=False)
        agent = self._agent_for(params)
        job = agent.job(params)
        try:
            operations, existing = agent.propose(job, cancel_file)
        except LLMCallCancelled:
            return {"cancelled": True}
        token = secrets.token_hex(8)
        self._pending[token] = (job, operations, existing)
        while len(self._pending) > _MAX_PENDING:
            self._pending.pop(next(iter(self._pending)))
        return {"token": token, "operations": len(operations)}

    def tidy(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Run gaiapy's start-of-session upkeep for the chat's model.

        Returns what reconciling and folding old chats did, ``{"held": "cloud"}``
        when the model runs in the cloud, or ``{"cancelled": true}`` when the
        cancel file appeared and the rest waits for the next run.
        """
        cancel_file = _string(params, "cancel_file", required=False)
        return self._agent_for(params).tidy(cancel_file)

    def tool_lessons(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Keep what a finished turn's tool calls taught: errors to avoid, fixes that worked."""
        return self._agent_for(params).learn_from_calls(params)

    def recall(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """The learned procedures that match a turn's request, before its first model call."""
        private = params.get("private", False)
        if not isinstance(private, bool):
            raise ValueError("private must be true or false")
        return self._agent_for(params).recall(_string(params, "goal"), private)

    def procedure_outcome(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Count a finished turn on the procedures recalled into it."""
        return self._agent_for(params).count_outcome(params)

    def apply(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Write what ``extract`` proposed, through gaiapy's guards."""
        token = _string(params, "token")
        pending = self._pending.pop(token, None)
        if pending is None or self._agent is None:
            raise ValueError(f"no extraction is waiting under token {token}")
        return self._agent.write(*pending)
