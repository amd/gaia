# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Saved chat caches: pick a local chat back up without re-reading it.

llama.cpp keeps the tokens it has read for a chat (its KV cache) in a slot of
the loaded model. Another chat's turn overwrites that slot and an unload drops
it, so the next message in the first chat re-reads its whole history. The
daemon sees every turn from both apps and does GAIA's idle unloads, so it moves
those caches to disk and back:

- A turn begins: the chat held in the slot is saved if this is another chat,
  and the turn is told which slot to use and which file to restore.
- Before an unload or a stop, the chat in the slot is saved.

A chat is saved only when the slot holds exactly what its turn left there: the
agent reports the tokens of its last request, and a slot that holds anything
else (another program's prompt, a title) is left alone.

A cache is only ever a speed-up. llama.cpp compares tokens itself, so a stale
file costs a re-read and never a wrong answer, and any failure here is logged
and leaves the turn to read its history as before.

Only GAIA's own Lemonade, and only llama.cpp models: FastFlowLM has no slots. A
file holds the text of the chat (as tokens), so a turn without a session id and
a private chat are never saved.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import shutil
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional
from urllib.parse import urlsplit

from gaia.config import GaiaConfigError
from gaia.llm.lemonade_client import (
    CONVERSATION_SLOT,
    FULL_TOOLS_SLOT,
    _slots_in_flags,
)
from gaia.logger import get_logger

logger = get_logger(__name__)

#: A shorter chat is read again about as fast as it is restored.
MIN_TOKENS = 2048
#: Never save when the disk would be left with less than this.
MIN_FREE_BYTES = 10 * 1024**3
#: A turn this old whose slot is idle was left by an app that never ended it.
STALE_TURN_S = 600.0
#: A save or restore is one file copy; a busy slot finishes its reply first.
SLOT_TIMEOUT_S = 20.0

SAVE_PATH_FLAG = "--slot-save-path"

_PREFIX = "chat-"
_PARTIAL = "partial-"
_SUFFIX = ".kv"
#: ``forget-<chat>``: this chat's text must go. Written before its files are
#: deleted and removed after, so a delete nobody could finish is finished later.
_FORGET = "forget-"


# Never through a proxy: these requests stay on this PC.
_LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class ChatCacheError(RuntimeError):
    """A save did not happen. The message says why."""


@dataclass
class _Resident:
    """The chat whose tokens the conversation slot holds."""

    session_id: str
    model: str
    # The llama-server process and the slot's last request, once the turn ended:
    # a different pid is a reloaded model, a different task somebody else's prompt.
    pid: Optional[int] = None
    task: Optional[int] = None
    saved: bool = False
    # How many tokens the slot held then: a late restore changes no task.
    size: Optional[int] = None
    # The app the chat ends with, when it is kept nowhere else.
    until_exit: Optional[int] = None


@dataclass
class _Turn:
    id: str
    session_id: Optional[str]
    model: str
    pid: Optional[int]
    # None: the server chose the slot.
    slot: Optional[int]
    # The slot's (server pid, last request) when the turn began.
    before: Optional[tuple] = None
    ended: bool = False
    # What the turn's last request left in the slot: its prompt and its reply.
    tokens: Optional[int] = None
    started: float = 0.0
    temporary: bool = False


def _pid_alive(pid: int) -> bool:
    import psutil

    return psutil.pid_exists(pid)


def _pid_born(pid: int) -> Optional[float]:
    """When process *pid* started, or None when that can't be read."""
    import psutil

    try:
        return psutil.Process(pid).create_time()
    except psutil.Error:
        return None


def _same_model(a: str, b: str) -> bool:
    def norm(name: str) -> str:
        return (name or "").strip().lower().removeprefix("user.")

    return bool(norm(a)) and norm(a) == norm(b)


def _digest(text: str, length: int) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:length]


def _stamp(path: str) -> Optional[list]:
    """What identifies a file without reading it: path, size, modified time."""
    try:
        info = os.stat(path)
    except OSError:
        return None
    return [os.path.normcase(os.path.abspath(path)), info.st_size, info.st_mtime_ns]


def _weights(entry: dict) -> Optional[dict]:
    """The weights and the server program *entry* runs: a cache fits only those."""
    command = _flags(entry)
    if "-m" not in command[:-1]:
        return None
    weights = _stamp(command[command.index("-m") + 1])
    program = _stamp(command[0])
    return {"weights": weights, "program": program} if weights and program else None


def _flags(entry: dict) -> List[str]:
    return [str(flag) for flag in entry.get("launch_command") or []]


def _slots(entry: dict) -> int:
    """How many slots *entry* was started with (``--parallel``), 1 when unsaid."""
    return _slots_in_flags(_flags(entry)) or 1


def _left_by(slot: dict, tokens: Optional[int]) -> bool:
    """Whether *slot* holds just the request that counted *tokens* in and out.

    The last token written is never read back, hence one fewer; one either way
    allows for a server that counts it."""
    held = slot.get("n_prompt_tokens")
    if not tokens or not isinstance(held, int) or slot.get("is_processing"):
        return False
    return abs(held - (tokens - 1)) <= 1


def _request(url: str, body: Optional[dict] = None, timeout: float = 10.0):
    """JSON from one llama-server request.

    Raises:
        ChatCacheError: it did not answer, or refused.
    """
    request = urllib.request.Request(
        url,
        data=None if body is None else json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with _LOCAL.open(request, timeout=timeout) as reply:
            return json.loads(reply.read())
    except urllib.error.HTTPError as e:
        detail = e.read(300).decode("utf-8", "replace")
        raise ChatCacheError(f"the model server answered {e.code}: {detail}") from e
    except (OSError, ValueError, http.client.HTTPException) as e:
        raise ChatCacheError(f"the model server did not answer: {e}") from e


def _note(path: Path) -> Path:
    """Beside each file: the model and program it was made by."""
    return path.with_suffix(".json")


def _saved(directory: Path) -> List[Path]:
    return list(directory.glob(f"{_PREFIX}*{_SUFFIX}"))


def _partials(directory: Path, stem: str = _PREFIX) -> List[Path]:
    """What a cut-off save left: chat text too, so it goes when the chat does."""
    return list(directory.glob(f"{_PARTIAL}{stem}*{_SUFFIX}"))


def _delete(files: List[Path]) -> int:
    removed = 0
    for path in files:
        try:
            path.unlink(missing_ok=True)
            _note(path).unlink(missing_ok=True)
            removed += 1
        except OSError as e:
            logger.error("chat cache: could not delete %s: %s", path, e)
    return removed


def _forget_stem(directory: Path, chat: str) -> tuple:
    """Delete the files of *chat* (a digest): ``(removed, left)``."""
    stem = f"{_PREFIX}{chat}-"

    def mine() -> List[Path]:
        saved = [f for f in _saved(directory) if f.name.startswith(stem)]
        return saved + _partials(directory, stem)

    removed = _delete(mine())
    return removed, len(mine())


def ask_to_forget(directory: Path, session_id: str) -> Path:
    """Leave a note for the daemon to delete this chat's files. Returns the note."""
    note = directory / f"{_FORGET}{_digest(session_id, 32)}"
    note.touch()
    return note


def forget_saved(directory: Path, session_id: str) -> int:
    """Delete one chat's files. Returns how many.

    Leaves a note the daemon acts on when a file is in use, so the chat's text
    goes as soon as it can.

    Raises:
        OSError: A file is still there.
    """
    if not directory.is_dir():
        return 0
    note = ask_to_forget(directory, session_id)
    removed, left = _forget_stem(directory, _digest(session_id, 32))
    if left:
        raise OSError(
            f"a saved copy of this chat in {directory} is in use; "
            "GAIA deletes it before its next local turn"
        )
    note.unlink(missing_ok=True)
    return removed


def saved_usage(directory: Path) -> dict:
    """``{"chats", "bytes"}`` the files in *directory* hold."""
    files = _saved(directory)
    return {"chats": len(files), "bytes": sum(f.stat().st_size for f in files)}


def clear_saved(directory: Path) -> dict:
    """Delete every chat's files. Returns what :func:`saved_usage` said before.

    Raises:
        OSError: A file could not be deleted, so the text in it is still there.
    """
    before = saved_usage(directory)
    _delete(_saved(directory) + _partials(directory))
    left = len(_saved(directory) + _partials(directory))
    if left:
        raise OSError(f"{left} saved chats in {directory} could not be deleted")
    return before


class ChatCaches:
    """Moves chats between llama.cpp's conversation slot and disk.

    Args:
        health: GAIA's own Lemonade's ``/health`` payload, or None when it is
            not running or the user runs their own server.
        directory: The folder llama-server was started with (``--slot-save-path``).
        enabled: Whether saving is on (``save_chat_caches``).
        limit_bytes: Disk space the files may take together.
        recipe_of: The engine the catalog runs a model on, asked only while the
            model is not loaded.
        alive: Whether a process still runs; tests stage a crashed app.
        born: When a process started, for telling a reused pid.
        clock: Seconds, for telling a turn nobody ended.
    """

    def __init__(
        self,
        health: Callable[[], Optional[dict]],
        directory: Callable[[], Path],
        enabled: Callable[[], bool],
        limit_bytes: Callable[[], int],
        recipe_of: Callable[[str], Optional[str]],
        alive: Callable[[int], bool] = _pid_alive,
        born: Callable[[int], Optional[float]] = _pid_born,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._health = health
        self._directory = directory
        self._enabled = enabled
        self._limit_bytes = limit_bytes
        self._recipe_of = recipe_of
        self._alive = alive
        self._born = born
        self._clock = clock
        self._lock = threading.RLock()
        self._resident: Optional[_Resident] = None
        self._turns: Dict[str, _Turn] = {}

    # ── Turns ─────────────────────────────────────────────────────────
    def begin_turn(
        self,
        model: str,
        session_id: Optional[str],
        pid: Optional[int] = None,
        temporary: bool = False,
    ) -> tuple:
        """Make the conversation slot ready for a turn.

        Args:
            model: The local model the turn runs on.
            session_id: The chat, or None for a turn that must not be saved.
            pid: The app's process, so a turn it never ends is dropped with it.
            temporary: The chat itself ends with that process, so its file does too.

        Returns:
            ``(turn id, chat_cache)``: what to pass to :meth:`end_turn`, and the
            ``chat_cache`` field for the agent. Both None when this turn's
            cache is not GAIA's to manage.
        """
        if not model:
            return None, None
        if not self._enabled():
            self.tidy()
            return None, None
        # Outside the lock: the catalog can be slow to answer.
        entry = self._entry(model)
        if entry:
            recipe = entry.get("recipe")
        elif session_id and self._path(session_id, model).is_file():
            recipe = "llamacpp"  # only such a model leaves a file
        else:
            recipe = self._recipe_of(model)
        if recipe != "llamacpp":
            return None, None
        with self._lock:
            self._settle()
            entry = self._entry(model)
            if entry and SAVE_PATH_FLAG not in _flags(entry):
                return None, None  # started by an earlier GAIA; its next start adds it
            self._drop_abandoned(session_id, entry)
            turn = _Turn(uuid.uuid4().hex, session_id, model, pid, None)
            turn.started = self._clock()
            turn.temporary = temporary
            if any(t.slot == CONVERSATION_SLOT for t in self._turns.values()):
                # Two turns at once: the first keeps the slot, this one gets its own.
                spare = entry is not None and _slots(entry) > FULL_TOOLS_SLOT
                if spare and all(
                    t.slot != FULL_TOOLS_SLOT for t in self._turns.values()
                ):
                    turn.slot = FULL_TOOLS_SLOT
                self._turns[turn.id] = turn
                if turn.slot is None:
                    return turn.id, None
                return turn.id, self._cache_field(turn, entry)
            turn.slot = CONVERSATION_SLOT
            self._turns[turn.id] = turn
            turn.before = self._slot_state(entry)
            if session_id and self._holds(session_id, model, turn.before):
                return turn.id, {"slot": CONVERSATION_SLOT}
            self._save_resident()
            self._resident = None
            return turn.id, self._cache_field(turn, entry)

    def _cache_field(self, turn: _Turn, entry: Optional[dict]) -> dict:
        field = {"slot": turn.slot}
        if turn.session_id:
            restore = self._restorable(turn.session_id, turn.model, entry)
            if restore:
                field["restore"] = restore
        return field

    def end_turn(
        self, turn_id: str, tokens: Optional[int] = None, wait: bool = True
    ) -> None:
        """Note that a turn ended; its chat now sits in the slot it used.

        Args:
            tokens: The prompt and reply tokens of the turn's last request, as
                the agent reported them. None (a stopped turn) saves nothing.
            wait: False settles it on another thread, for a caller that can't
                block. The next :meth:`begin_turn` settles it if that is sooner.
        """
        turn = self._turns.get(turn_id)
        if turn is None:
            return
        turn.tokens = tokens
        turn.ended = True
        if wait:
            self._settle()
        else:
            threading.Thread(
                target=self._settle_in_background,
                name="chat-cache-settle",
                daemon=True,
            ).start()

    def _settle_in_background(self) -> None:
        try:
            self._settle()
        except (GaiaConfigError, OSError) as e:
            # No caller to raise to; the chat in the slot is just not saved.
            logger.warning("chat cache: could not settle a finished turn: %s", e)

    def _settle(self) -> None:
        with self._lock:
            self._finish_forgetting()
            ended = [t for t in self._turns.values() if t.ended]
            for turn in ended:
                del self._turns[turn.id]
                self._settle_turn(turn)
            if ended:
                self._delete_leftovers()

    def _settle_turn(self, turn: _Turn) -> None:
        if turn.slot != CONVERSATION_SLOT:
            return
        entry = self._entry(turn.model)
        if entry is None or entry.get("recipe") != "llamacpp":
            self._resident = None
            return
        try:
            slot = self._slot(entry)
        except ChatCacheError as e:
            logger.warning("chat cache: could not read the chat's slot: %s", e)
            self._resident = None
            return
        now = (entry.get("pid"), slot.get("id_task"))
        if now[1] is None or now == turn.before:
            # The turn never reached the model, so the slot still holds what it did.
            return
        self._resident = None
        if not turn.session_id or not _left_by(slot, turn.tokens):
            return
        self._resident = _Resident(
            turn.session_id,
            turn.model,
            *now,
            size=slot.get("n_prompt_tokens"),
            until_exit=turn.pid if turn.temporary else None,
        )
        if _slots(entry) == 1:
            # The only slot: a title or memory request is about to take it.
            self._save_resident()

    def save_open_chat(self, timeout: float = SLOT_TIMEOUT_S) -> None:
        """Save the chat in the slot; the model is about to be unloaded."""
        deadline = time.monotonic() + timeout
        if not self._lock.acquire(timeout=timeout):
            logger.warning("chat cache: still busy, so the open chat was not saved")
            return
        try:
            if self._enabled():
                self._settle()
                self._save_resident(deadline - time.monotonic())
        finally:
            self._lock.release()

    # ── Files ─────────────────────────────────────────────────────────
    def usage(self) -> dict:
        """``{"chats", "bytes"}`` the saved files hold."""
        return saved_usage(self._directory())

    def forget(self, session_id: str) -> int:
        """Delete everything saved for one chat. Returns the files removed."""
        with self._lock:
            if self._resident and self._resident.session_id == session_id:
                self._resident = None
            for turn in self._turns.values():
                if turn.session_id == session_id:
                    turn.session_id = None
            return forget_saved(self._directory(), session_id)

    def tidy(self) -> None:
        """Finish deletions that could not be, and remove what a cut-off save left."""
        with self._lock:
            self._finish_forgetting()
            self._delete_leftovers()

    def clear(self) -> dict:
        """Delete every saved chat. Returns what :meth:`usage` said before."""
        with self._lock:
            self._resident = None
            return clear_saved(self._directory())

    # ── Internals (called with the lock held) ─────────────────────────
    def _entry(self, model: str) -> Optional[dict]:
        health = self._health()
        for entry in (health or {}).get("all_models_loaded") or []:
            if isinstance(entry, dict) and _same_model(
                entry.get("model_name", ""), model
            ):
                return entry
        return None

    @staticmethod
    def _address(entry: dict) -> str:
        """The model's own llama-server: Lemonade's slots route names no model."""
        url = str(entry.get("backend_url") or "")
        if urlsplit(url).hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ChatCacheError(f"the model server gave no local address ({url!r})")
        return url.rstrip("/").removesuffix("/v1")

    def _slot(
        self, entry: dict, number: int = CONVERSATION_SLOT, timeout: float = 10.0
    ) -> dict:
        slots = _request(f"{self._address(entry)}/slots", timeout=timeout)
        for slot in slots if isinstance(slots, list) else []:
            if isinstance(slot, dict) and slot.get("id") == number:
                return slot
        raise ChatCacheError(f"the model server listed no slot {number}")

    def _finish_forgetting(self) -> None:
        """Delete the chats somebody asked to forget while a file was in use."""
        for note in self._directory().glob(f"{_FORGET}*"):
            chat = note.name.removeprefix(_FORGET)
            held = self._resident
            if held and _digest(held.session_id, 32) == chat:
                self._resident = None
            for turn in self._turns.values():
                if turn.session_id and _digest(turn.session_id, 32) == chat:
                    turn.session_id = None
            if not _forget_stem(self._directory(), chat)[1]:
                note.unlink(missing_ok=True)

    def _delete_leftovers(self) -> None:
        """What a cut-off save left, and chats of a terminal that was killed."""
        gone = []
        for path in self._files():
            try:
                owner = json.loads(_note(path).read_text(encoding="utf-8"))
                pid = owner.get("until_exit")
            except (OSError, ValueError, AttributeError):
                continue  # no usable note: _restorable deletes it
            if isinstance(pid, int) and not self._still_runs(pid, owner.get("born")):
                gone.append(path)
        _delete(_partials(self._directory()) + gone)

    def _still_runs(self, pid: int, born: Optional[float]) -> bool:
        if not self._alive(pid):
            return False
        now = self._born(pid)
        return now is None or born is None or abs(now - born) < 1

    def _idle_for_long(self, turn: _Turn, entry: Optional[dict]) -> bool:
        if turn.slot is None or self._clock() - turn.started < STALE_TURN_S:
            return False
        try:
            return entry is None or not self._slot(entry, turn.slot).get(
                "is_processing"
            )
        except ChatCacheError:
            return False  # unknown: the turn keeps its slot

    def _drop_abandoned(self, session_id: Optional[str], entry: Optional[dict]) -> None:
        """Drop turns nobody will end: their app quit or lost touch, or their
        chat is on its next."""
        for turn in list(self._turns.values()):
            gone = turn.pid is not None and not self._alive(turn.pid)
            again = session_id and turn.session_id == session_id
            if gone or again or self._idle_for_long(turn, entry):
                logger.info(
                    "chat cache: dropping a turn its app (pid %s) left", turn.pid
                )
                del self._turns[turn.id]
                self._resident = None

    def _slot_state(self, entry: Optional[dict]) -> Optional[tuple]:
        """The conversation slot's (server pid, last request), None when unreadable."""
        if entry is None:
            return None
        try:
            return entry.get("pid"), self._slot(entry).get("id_task")
        except ChatCacheError as e:
            logger.warning("chat cache: could not read the chat's slot: %s", e)
            return None

    def _holds(self, session_id: str, model: str, state: Optional[tuple]) -> bool:
        """Whether the slot still holds this chat exactly as its last turn left it."""
        held = self._resident
        return (
            held is not None
            and state is not None
            and held.session_id == session_id
            and _same_model(held.model, model)
            and (held.pid, held.task) == state
        )

    def _save_resident(self, timeout: float = SLOT_TIMEOUT_S) -> None:
        """Write the chat in the slot to disk, if it changed since the last save."""
        held = self._resident
        if held is None or held.saved or not self._enabled():
            return
        try:
            if timeout <= 0:
                raise ChatCacheError("there was no time left to save it")
            self._save(held, timeout)
        except (ChatCacheError, OSError) as e:
            logger.warning(
                "chat cache: a chat was not saved, so its next message reads it "
                "again: %s",
                e,
            )

    def _save(self, held: _Resident, timeout: float) -> None:
        entry = self._entry(held.model)
        if entry is None or entry.get("pid") != held.pid:
            return  # reloaded since: the slot is empty
        slot = self._slot(entry, timeout=timeout)
        if not self._untouched(slot, held):
            return  # another prompt took the slot
        if (slot.get("n_prompt_tokens") or 0) < MIN_TOKENS:
            return
        made_by = _weights(entry)
        if made_by is None:
            raise ChatCacheError("the model server did not say which file it runs")
        folder = self._directory()
        free = shutil.disk_usage(folder).free
        if free < MIN_FREE_BYTES:
            raise ChatCacheError(
                f"only {free / 1024**3:.1f} GB is free on the disk that holds {folder}"
            )
        path = self._path(held.session_id, held.model)
        partial = path.with_name(f"{_PARTIAL}{path.name}")
        started = time.perf_counter()
        try:
            reply = _request(
                f"{self._address(entry)}/slots/{CONVERSATION_SLOT}?action=save",
                {"filename": partial.name},
                timeout,
            )
            size = partial.stat().st_size
            if not reply.get("n_saved") or reply.get("n_written") != size:
                raise ChatCacheError(
                    f"the file is incomplete: {size} bytes on disk, reply {reply}"
                )
            if not self._untouched(self._slot(entry), held):
                raise ChatCacheError("another prompt took the slot during the save")
            partial.chmod(0o600)
            # No note while the file changes: one without a note is never restored.
            _note(path).unlink(missing_ok=True)
            os.replace(partial, path)
            _note(path).write_text(
                json.dumps(
                    {
                        "model": held.model,
                        "until_exit": held.until_exit,
                        "born": held.until_exit and self._born(held.until_exit),
                        **made_by,
                    }
                ),
                encoding="utf-8",
            )
        finally:
            partial.unlink(missing_ok=True)
        held.saved = True
        logger.info(
            "chat cache: saved %d tokens (%.0f MB) in %.2fs",
            reply["n_saved"],
            size / 1024**2,
            time.perf_counter() - started,
        )
        self._enforce_limit(keep=path)

    @staticmethod
    def _untouched(slot: dict, held: _Resident) -> bool:
        return (slot.get("id_task"), slot.get("n_prompt_tokens")) == (
            held.task,
            held.size,
        )

    def _restorable(
        self, session_id: str, model: str, entry: Optional[dict]
    ) -> Optional[str]:
        """The chat's file when it fits the model as it is now; a stale one is deleted."""
        path = self._path(session_id, model)
        if not path.is_file():
            return None
        try:
            made_by = json.loads(_note(path).read_text(encoding="utf-8"))
            current = all(
                _stamp(made_by[key][0]) == made_by[key]
                for key in ("weights", "program")
            )
        except (OSError, ValueError, KeyError, TypeError, IndexError) as e:
            logger.warning("chat cache: %s has no usable note (%s)", path.name, e)
            current = False
        else:
            live = _weights(entry) if entry else None
            if live and any(live[key] != made_by[key] for key in live):
                current = False
        if not current:
            logger.info("chat cache: %s was made by another model build", path.name)
            _delete([path])
            return None
        os.utime(path)  # recently used: the limit removes it last
        return path.name

    def _path(self, session_id: str, model: str) -> Path:
        name = model.strip().lower().removeprefix("user.")
        return self._directory() / (
            f"{_PREFIX}{_digest(session_id, 32)}-{_digest(name, 8)}{_SUFFIX}"
        )

    def _files(self) -> List[Path]:
        return _saved(self._directory())

    def _enforce_limit(self, keep: Path) -> None:
        """Delete the least recently used files over the limit, *keep* last."""
        self._delete_leftovers()
        files = sorted(self._files(), key=lambda f: (f != keep, -f.stat().st_mtime_ns))
        total, over = 0, []
        for path in files:
            total += path.stat().st_size
            if total > self._limit_bytes():
                over.append(path)
        if over:
            logger.info(
                "chat cache: removing %d old saved chats to fit the limit", len(over)
            )
            _delete(over)


def reported_chat_tokens(event: dict) -> Optional[int]:
    """What an agent's closing event says its last request left in the slot."""
    cache = event.get("chat_cache")
    tokens = cache.get("tokens") if isinstance(cache, dict) else None
    return tokens if isinstance(tokens, int) and tokens > 0 else None


def for_owner(owner) -> ChatCaches:
    """The daemon's own :class:`ChatCaches`, over GAIA's Lemonade (*owner*)."""
    from gaia.config import GaiaConfig

    def _recipe_of(model: str) -> Optional[str]:
        from gaia.llm.lemonade_client import LemonadeClient, LemonadeClientError

        try:
            return LemonadeClient(verbose=False).model_recipe(model)
        except LemonadeClientError as e:
            logger.info("chat cache: could not look up %s: %s", model, e)
            return None

    caches = ChatCaches(
        health=owner.health,
        directory=owner.cache_dir,
        enabled=lambda: (
            owner.configured_url() is None and GaiaConfig.load().save_chat_caches
        ),
        limit_bytes=lambda: GaiaConfig.load().chat_caches_max_gb * 1024**3,
        recipe_of=_recipe_of,
    )
    owner.before_unload = caches.save_open_chat
    try:
        caches.tidy()
    except OSError as e:
        # The daemon starts without it; every turn tries again.
        logger.error("chat cache: could not tidy the saved chats: %s", e)
    return caches
