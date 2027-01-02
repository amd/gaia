# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""What came due and has not reached the user yet, wherever it goes.

Whoever holds the tick (see :mod:`.tick`) does the model-free part (timing,
trigger checks) and queues the rest here: a message to post, or an agent turn
to run. These places deliver:

* the GAIA app, always: a message in the chat the automation came from, or a
  notification (:mod:`gaia.ui.automation_delivery`);
* the Discord bridge, when Discord is paired;
* the Slack bridge, once it has connected on this PC.

A message is queued once per place, so one that is closed never holds up or
repeats another. A turn is queued once for all: one place claims it, runs it,
and its answer is then a message for each. An entry leaves the queue only
once it is delivered. Removing or pausing an automation drops what waits for it.

A repeating automation keeps one entry per place: a newer run replaces the one
still waiting, so a day away brings one summary, not 24.
Stored in ``~/.gaia/automations/outbox.json``.
"""

from __future__ import annotations

import os
import time
import uuid
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Callable, Collection, Dict, List, Optional, Sequence

from gaia.automations import files, store
from gaia.automations.runner import AlertFilter, AnswerFilter, reminder_text
from gaia.logger import get_logger

log = get_logger(__name__)

KIND_POST = "post"
KIND_TURN = "turn"

TO_APP = "app"
TO_DISCORD = "discord"
TO_SLACK = "slack"
#: A turn: whichever place is up runs it, and every place gets the answer.
TO_EITHER = "either"

#: Messages kept for an app or a Slack bridge nobody opens; past it the oldest go.
MAX_WAITING = 200

_PLACE_NAMES = {TO_APP: "GAIA app", TO_SLACK: "Slack bridge"}

#: Delivered this long after it came due, a message says it is late.
LATE_SECONDS = 120


@dataclass
class Delivery:
    id: str
    automation_id: str
    name: str
    kind: str
    #: A post's text, or a turn's prompt.
    text: str
    heading: str = ""
    quiet: bool = False
    #: The turn's answer goes through the alert filter of ``automation_id``.
    alert: bool = False
    repeats: bool = False
    due_at: float = 0.0
    #: One of the ``TO_*`` places. Entries from before there was a choice are Discord's.
    to: str = TO_DISCORD
    #: The automation's own kind (``store.KIND_*``); "" for a notice from GAIA itself.
    automation_kind: str = ""
    #: The app chat it was asked for in.
    session_id: str = ""
    #: It could not run; *text* says why.
    failed: bool = False
    #: When its turn began, so an answer that took a while is not called late.
    started_at: float = 0.0
    #: The process running this turn (:func:`_process_mark`).
    claimed_by: str = ""
    #: Where the window of a summary's turn starts; 0 for anything else.
    since: float = 0.0


def path() -> Path:
    from gaia.home import gaia_home

    return gaia_home() / "automations" / "outbox.json"


def _locked():
    from gaia.utils.file_lock import file_lock

    return file_lock(path())


def _load() -> List[Delivery]:
    return files.read_records(
        path(),
        "undelivered automation messages",
        "deliveries",
        Delivery,
        "Delete it to drop what is waiting.",
    )


def _save(items: List[Delivery]) -> None:
    files.write_json(path(), {"deliveries": [asdict(d) for d in items]})


def _add(items: List[Delivery], new: Sequence[Delivery]) -> List[Delivery]:
    for delivery in new:
        if delivery.repeats:
            items = [
                d
                for d in items
                if d.claimed_by
                or (d.automation_id, d.kind, d.to)
                != (delivery.automation_id, delivery.kind, delivery.to)
            ]
        items.append(delivery)
    for place, name in _PLACE_NAMES.items():
        waiting = [d for d in items if d.to == place]
        for old in waiting[: max(0, len(waiting) - MAX_WAITING)]:
            log.warning(
                "Dropped the message from %r due %s: %d newer ones wait for the %s",
                old.name,
                time.ctime(old.due_at),
                MAX_WAITING,
                name,
            )
            items.remove(old)
    return items


def enqueue(*deliveries: Delivery) -> None:
    """Queue *deliveries* in one write, so a crash keeps all of them or none."""
    with _locked():
        _save(_add(_load(), deliveries))


def pending(place: Optional[str] = None) -> List[Delivery]:
    """What waits for *place* (a turn waits for any), or everything."""
    with _locked():
        items = _load()
    return [d for d in items if place is None or d.to in (place, TO_EITHER)]


def _process_mark(pid: int) -> str:
    """A process by id and start time, since ids are reused; "" when it is gone."""
    import psutil

    try:
        return f"{pid}:{psutil.Process(pid).create_time():.2f}"
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return ""


def claim(delivery_id: str) -> bool:
    """Take a queued turn for this process, so no other place runs it too.

    False when it is gone or a live process has it. One whose process died is
    free again: the turn runs again rather than being lost.
    """
    with _locked():
        items = _load()
        found = next((d for d in items if d.id == delivery_id), None)
        if found is None:
            return False
        holder = found.claimed_by
        if holder and _process_mark(int(holder.split(":")[0])) == holder:
            return False
        found.claimed_by = _process_mark(os.getpid())
        found.started_at = time.time()
        _save(items)
        return True


def unclaim(delivery_id: str) -> None:
    """Give a claimed turn back: it did not run."""
    with _locked():
        items = _load()
        for d in items:
            if d.id == delivery_id:
                d.claimed_by, d.started_at = "", 0.0
        _save(items)


def finish_turn(turn: Delivery, answers: Sequence[Delivery]) -> bool:
    """Swap a turn that ran for its *answers*, in one write.

    False, queueing nothing, when the turn is gone: its automation was removed
    or paused while it ran.
    """
    with _locked():
        items = _load()
        kept = [d for d in items if d.id != turn.id]
        if len(kept) == len(items):
            return False
        _save(_add(kept, answers))
        return True


def answers_for(
    turn: Delivery, text: str, *, bridges: Collection[str], failed: bool = False
) -> List[Delivery]:
    """The messages a turn that ran becomes: one for the app, one per bridge."""

    def message(place: str, body: str) -> Delivery:
        return replace(
            turn,
            id=uuid.uuid4().hex[:8],
            kind=KIND_POST,
            to=place,
            text=body,
            heading="",
            failed=failed,
            claimed_by="",
        )

    said = (
        f"⚠️ {turn.name} could not run: {text}" if failed else f"{turn.heading}\n{text}"
    )
    return [message(TO_APP, text)] + [message(place, said) for place in bridges]


def answer_turn(
    turn: Delivery, text: str, *, bridges: Collection[str], failed: bool = False
) -> None:
    """Queue what a claimed turn ended with, for every place, in its stead."""
    keep = None if failed else answer_filter(turn)
    kept = keep(text) if keep is not None else text
    answers = (
        [] if kept is None else answers_for(turn, kept, bridges=bridges, failed=failed)
    )
    if not finish_turn(turn, answers):
        log.info("Automation %r was stopped while it ran", turn.name)


#: The bridges that get a copy right now.
Bridges = Callable[[], Collection[str]]


def _copy_from_discord(
    turn: Delivery, text: str, bridges: Bridges, failed: bool
) -> None:
    others = [place for place in bridges() if place != TO_DISCORD]
    try:
        enqueue(*answers_for(turn, text, bridges=others, failed=failed))
    except (files.StateFileError, OSError) as e:
        log.error("Could not queue a copy of %s: %s", turn.name, e)


def without_discord_notes(text: str) -> str:
    """*text* less Discord's small-print lines (``-# …``), which mean nothing elsewhere."""
    kept = "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("-# ")
    ).strip()
    return kept or text


def copying_filter(turn: Delivery, bridges: Bridges) -> AnswerFilter:
    """For the Discord bridge: *turn*'s own filter, and a copy for the other places."""
    own = answer_filter(turn)

    def keep(answer: str) -> Optional[str]:
        kept = own(answer) if own is not None else answer
        if kept is not None:
            _copy_from_discord(turn, without_discord_notes(kept), bridges, failed=False)
        return kept

    return keep


def copying_failure(turn: Delivery, bridges: Bridges) -> Callable[[str], None]:
    """For the Discord bridge: why *turn* failed, copied to the other places."""

    def copy(why: str) -> None:
        _copy_from_discord(turn, why.removeprefix("⚠️ ").strip(), bridges, failed=True)

    return copy


def _drop(gone: Callable[[Delivery], bool]) -> List[Delivery]:
    with _locked():
        items = _load()
        dropped = [d for d in items if gone(d)]
        if dropped:
            _save([d for d in items if not gone(d)])
        return dropped


def remove(delivery_id: str) -> Optional[Delivery]:
    """Drop one delivery: it was sent, or the user no longer wants it."""
    dropped = _drop(lambda d: d.id == delivery_id)
    return dropped[0] if dropped else None


def drop_copies(delivery_id: str) -> Optional[Delivery]:
    """Drop one message in every place it waits for."""
    with _locked():
        items = _load()
        found = next((d for d in items if d.id == delivery_id), None)
        if found is not None:
            _save([d for d in items if not same_message(d, found)])
        return found


def same_message(a: Delivery, b: Delivery) -> bool:
    return (a.automation_id, a.name, a.due_at) == (b.automation_id, b.name, b.due_at)


def drop_for(automation_id: str) -> int:
    """Drop what waits for a removed or paused automation; returns how many."""
    if not automation_id:
        return 0
    return len(_drop(lambda d: d.automation_id == automation_id))


def drop_named(name: str) -> List[Delivery]:
    """Drop what waits under *name*: a reminder that already ran has no other handle."""
    lowered = name.strip().lower()
    return _drop(lambda d: bool(d.automation_id) and d.name.lower() == lowered)


def drop_place(place: str) -> int:
    """Drop the messages waiting for *place* alone; returns how many."""
    return len(_drop(lambda d: d.to == place))


def drop_all() -> int:
    """Drop everything waiting for an automation (not GAIA's own notices)."""
    return len(_drop(lambda d: bool(d.automation_id)))


def is_late(delivery: Delivery, now: float) -> bool:
    return (delivery.started_at or now) - delivery.due_at >= LATE_SECONDS


def late_note(
    delivery: Delivery, now: float, stopped: str = "this PC or the Discord bridge"
) -> str:
    """A bridge's line saying the message is late, or "" when it is on time.

    *stopped* names what may not have been running, or still ran another turn.
    """
    if not is_late(delivery, now):
        return ""
    when = time.strftime("%a %H:%M", time.localtime(delivery.due_at))
    return f"-# Due {when}; sent late because {stopped} wasn't running or was busy."


def answer_filter(delivery: Delivery) -> Optional[AnswerFilter]:
    return AlertFilter(delivery.automation_id) if delivery.alert else None


class OutboxSink:
    """Queues each automation's output for the app and the connected *bridges*."""

    def __init__(
        self,
        check_env: Callable[[], Optional[Dict[str, str]]],
        *,
        bridges: Collection[str] = (),
    ) -> None:
        self._check_env = check_env
        self._bridges = bridges

    def for_item(self, item: store.Automation) -> "_ItemSink":
        return _ItemSink(store.readable(item), self._check_env, self._bridges)


class _ItemSink:
    def __init__(
        self,
        item: store.Automation,
        check_env: Callable[[], Optional[Dict[str, str]]],
        bridges: Collection[str],
    ) -> None:
        self._item = item
        self._env = check_env
        self._bridges = bridges
        # Now: a failed reminder is given a new time before its failure is posted.
        self._due_at = item.next_at or item.last_run_at or time.time()
        self._since = 0.0

    def covering(self, since: float) -> float:
        """*since*, or the earlier start of the waiting summary this one replaces."""
        waiting = [
            d.since
            for d in pending()
            if d.automation_id == self._item.id
            and d.kind == KIND_TURN
            and not d.claimed_by
            and d.since
        ]
        self._since = min([since, *waiting])
        return self._since

    def _delivery(self, kind: str, to: str, text: str, **extra) -> Delivery:
        return Delivery(
            id=uuid.uuid4().hex[:8],
            automation_id=self._item.id,
            name=self._item.name,
            kind=kind,
            text=text,
            repeats=self._item.repeats,
            due_at=self._due_at,
            to=to,
            automation_kind=self._item.kind,
            session_id=self._item.session_id,
            **extra,
        )

    def post(self, text: str) -> bool:
        # The app shows the kind and name itself; anything but the reminder is trouble.
        said = bool(self._item.say) and text == reminder_text(self._item)
        plain = self._item.say if said else text.removeprefix("⚠️ ")
        messages = [self._delivery(KIND_POST, TO_APP, plain, failed=not said)]
        messages += [self._delivery(KIND_POST, to, text) for to in self._bridges]
        try:
            enqueue(*messages)
        except (files.StateFileError, OSError) as e:
            log.error("Could not queue %s: %s", self._item.name, e)
            return False
        return True

    def start_turn(
        self,
        prompt: str,
        heading: str,
        *,
        quiet: bool,
        answer_filter: Optional[AnswerFilter] = None,
    ) -> None:
        if answer_filter is not None and not isinstance(answer_filter, AlertFilter):
            raise TypeError(
                "An automation turn queued for later can only carry the alert "
                f"filter, not {type(answer_filter).__name__}."
            )
        enqueue(
            self._delivery(
                KIND_TURN,
                TO_EITHER,
                prompt,
                heading=heading,
                quiet=quiet,
                alert=answer_filter is not None,
                since=self._since,
            )
        )

    def check_env(self) -> Optional[Dict[str, str]]:
        return self._env()
