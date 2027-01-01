# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Every automation GAIA runs on its own, in one file every app can read.

Four kinds, by when GAIA speaks:

* ``reminder`` — once, at a time. A fixed message (``say``), or a prompt.
* ``summary`` — every interval; the answer is always posted.
* ``trigger`` — every interval a read-only ``check`` runs with no model; the
  prompt runs only when what it prints changes (see :mod:`.checks`).
* ``alert`` — every interval the agent judges the prompt's condition and stays
  silent unless something needs the user (see :mod:`.runner`). The heartbeat is
  an alert whose prompt is the user's checklist.

Stored in ``~/.gaia/automations/automations.json``. A repeating automation
that came due while nothing was running runs once when it next can, not once
per missed interval; one inside its quiet hours waits until they end.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from gaia.automations import files
from gaia.automations.timing import (
    TimingError,
    day_allowed,
    in_quiet_hours,
    next_slot,
    on_allowed_day,
    parse_clock,
    quiet_end,
)
from gaia.logger import get_logger

log = get_logger(__name__)

KIND_REMINDER = "reminder"
KIND_SUMMARY = "summary"
KIND_TRIGGER = "trigger"
KIND_ALERT = "alert"
KINDS = (KIND_REMINDER, KIND_SUMMARY, KIND_TRIGGER, KIND_ALERT)

#: Enough for a person's real routines; past it, something is looping.
MAX_AUTOMATIONS = 25
#: Failed check runs in a row before the user is told.
CHECK_FAILURES_BEFORE_ALERT = 3


class AutomationError(ValueError):
    """A request the user can fix; the message says how."""


@dataclass
class Automation:
    id: str
    name: str
    kind: str
    #: What the agent does when it runs. Empty for a ``say`` reminder.
    prompt: str = ""
    #: A reminder's exact text, sent without the model.
    say: str = ""
    #: Repeat interval; 0 for a one-shot reminder.
    every_seconds: int = 0
    next_at: float = 0.0
    #: A trigger's read-only command.
    check: str = ""
    #: ``"22:00-07:00"``: a run due inside waits until it ends.
    quiet: str = ""
    #: ``"mon,tue,wed,thu,fri"``: a run due on another day is skipped.
    days: str = ""
    #: Local time (``"02:30:00"``) a whole-day repeat keeps; ``""`` derives
    #: it from ``next_at``. Kept apart from ``next_at`` because a
    #: spring-forward gap pushes that day's slot an hour late, and the
    #: intended time would otherwise be lost for every later run.
    clock: str = ""
    paused: bool = False
    created_at: float = 0.0
    last_run_at: float = 0.0
    runs: int = 0
    #: A trigger's last output, and whether it has a baseline.
    last_output: str = ""
    checked: bool = False
    failures: int = 0
    #: An alert's last message headline, so the same news is not sent twice.
    last_alert: str = ""
    #: The app chat it was asked for in; "" when there is none.
    session_id: str = ""

    @property
    def repeats(self) -> bool:
        if not _is_number(self.every_seconds):
            return self.kind != KIND_REMINDER  # A hand edit, like "1d".
        return self.every_seconds > 0


def path() -> Path:
    from gaia.home import gaia_home

    return gaia_home() / "automations" / "automations.json"


def desktop_app_used() -> bool:
    """Whether GAIA's desktop app has run on this data folder; keep in step with
    ``AutomationStore::desktopAppUsed`` in ``cpp/src/automation_store.cpp``."""
    home = path().parent.parent
    return any(
        (home / name).exists()
        for name in ("chat/gaia_chat.db", "electron-install-state.json")
    )


def _locked():
    from gaia.utils.file_lock import file_lock

    return file_lock(path())


def load() -> List[Automation]:
    return files.read_records(
        path(),
        "automations",
        "automations",
        Automation,
        "Delete it to clear your automations.",
    )


def save(items: List[Automation]) -> None:
    files.write_json(path(), {"automations": [asdict(a) for a in items]})


def find(items: List[Automation], ref: str) -> Optional[Automation]:
    """By id, else by exact name (case-insensitive). Never a partial match: an
    approved "remove S" must not remove "Standup digest"."""
    ref = (ref or "").strip()
    if not ref:
        return None
    lowered = ref.lower()
    # An id wins over a name anywhere in the list: a name can look like an id.
    return next((a for a in items if a.id == ref), None) or next(
        (a for a in items if a.name.lower() == lowered), None
    )


def _missing(ref: str, items: List[Automation]) -> AutomationError:
    names = ", ".join(repr(a.name) for a in items) or "none yet"
    return AutomationError(
        f"No automation is called or numbered {ref!r}. Its exact name, or its id "
        f"from the list, is needed. Names: {names}."
    )


def add(item: Automation) -> Automation:
    with _locked():
        items = load()
        if len(items) >= MAX_AUTOMATIONS:
            raise AutomationError(
                f"You already have {MAX_AUTOMATIONS} automations. List them and "
                "remove one first."
            )
        if any(a.name.lower() == item.name.lower() for a in items):
            raise AutomationError(
                f"An automation is already called {item.name!r}. Pick another name, "
                "or edit that one."
            )
        item.clock = _clock(item)
        item.id = item.id or uuid.uuid4().hex[:8]
        item.created_at = item.created_at or time.time()
        items.append(item)
        save(items)
        return item


def update(ref: str, **changes: Any) -> Automation:
    """Change fields of the automation named or numbered *ref*; returns it."""
    with _locked():
        items = load()
        item = find(items, ref)
        if item is None:
            raise _missing(ref, items)
        new_name = changes.get("name")
        if new_name and any(
            a is not item and a.name.lower() == new_name.lower() for a in items
        ):
            raise AutomationError(f"An automation is already called {new_name!r}.")
        for key, value in changes.items():
            setattr(item, key, value)
        save(items)
    if changes.get("paused"):
        _drop_waiting(item.id)
    return item


def _drop_waiting(item_id: str = "") -> None:
    """A stopped automation must not speak later from the daemon's queue."""
    from gaia.automations import outbox

    if item_id:
        outbox.drop_for(item_id)
    else:
        outbox.drop_all()


def remove(ref: str) -> Automation:
    with _locked():
        items = load()
        item = find(items, ref)
        if item is None:
            raise _missing(ref, items)
        save([a for a in items if a is not item])
    _drop_waiting(item.id)
    return item


def clear() -> int:
    with _locked():
        count = len(load())
        save([])
    _drop_waiting()
    return count


def take_due(now: float) -> List[Automation]:
    """Return what is due now and move each to its next slot.

    What is returned keeps the time it was due in ``next_at``, and the run
    before this one in ``last_run_at`` (0 on the first).

    One-shots are removed as they are taken. A repeating one inside its quiet
    hours is left due, so it runs as soon as they end.
    """
    with _locked():
        items = load()
        local = datetime.fromtimestamp(now).astimezone()
        due: List[Automation] = []
        kept: List[Automation] = []
        changed = False
        for item in items:
            if not item.paused and (broken := _schedule_error(item)):
                # Paused so it says so once, and returned so the runner says why.
                log.error("%s", broken)
                item.paused, changed = True, True
                kept.append(item)
                due.append(replace(item))
                continue
            ready = not item.paused and item.next_at <= now
            if ready and item.repeats and _quiet(item, local):
                ready = False
            if ready and item.repeats and not day_allowed(item.days, local):
                # Not one of its days: on to the next slot, without running.
                item.next_at = _next_run(item, now)
                changed = True
                ready = False
            if not ready:
                kept.append(item)
                continue
            changed = True
            item.runs += 1
            due.append(replace(item, next_at=_due_at(item, now)))
            item.last_run_at = now
            if not item.repeats:
                continue
            # Skip missed slots: one run on return, not one per interval missed.
            item.next_at = _next_run(item, now)
            kept.append(item)
        if changed:
            save(kept)
        return due


def _due_at(item: Automation, now: float) -> float:
    """The latest time *item* should have run by *now*, after any quiet hours."""
    slot = item.next_at
    if not item.repeats:
        return slot
    clock = _clock(item)
    while (following := next_slot(slot, item.every_seconds, clock)) <= now:
        slot = following
    local = datetime.fromtimestamp(slot).astimezone()
    if _quiet(item, local):
        slot = min(now, quiet_end(item.quiet, local).timestamp())
    return slot


def _quiet(item: Automation, local: datetime) -> bool:
    try:
        return in_quiet_hours(item.quiet, local)
    except TimingError as e:
        # Only a hand edit gets here; the CLI checks quiet hours on the way in.
        log.error("Automation %r has unreadable quiet hours, ignored: %s", item.name, e)
        return False


def _clock(item: Automation) -> str:
    """The local time *item*'s whole-day repeat keeps, derived from
    ``next_at`` for a record written before the field existed."""
    if item.clock != "":
        try:
            parse_clock(item.clock)
        except TimingError as e:
            raise AutomationError(
                f"Automation {item.name!r} in {path()} has a clock of "
                f"{item.clock!r}, which is not a time like 02:30:00, so it does "
                "not run until its time is set again: `gaia automation edit "
                f'"{item.name}" --at <time>`, then `gaia automation resume '
                f'"{item.name}"`'
            ) from e
        return item.clock
    if not item.repeats or item.every_seconds % 86400:
        return ""
    return datetime.fromtimestamp(item.next_at).strftime("%H:%M:%S")


#: What a hand edit must leave in each field the scheduler computes with.
_FIELDS = {
    "every_seconds": "a number of seconds like 86400",
    "next_at": "a time in seconds since 1970",
    "quiet": 'text like "22:00-07:00"',
    "days": 'text like "mon,tue"',
    "runs": "a number",
}


def _is_number(value: Any) -> bool:
    """Python counts ``True`` as 1, which here would mean "every second"."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _unreadable(item: Automation) -> List[str]:
    """The :data:`_FIELDS` of *item* that a hand edit left unusable."""
    numbers = ("next_at", "every_seconds", "runs")
    bad = [name for name in numbers if not _is_number(getattr(item, name))]
    for name, start in (("next_at", 0), ("every_seconds", time.time())):
        if name in bad:
            continue
        try:  # A number too large to be a date is no use either.
            datetime.fromtimestamp(start + getattr(item, name))
        except (ValueError, OverflowError, OSError):
            bad.append(name)
    for name in ("quiet", "days"):
        value = getattr(item, name)
        if value and not isinstance(value, str):  # null means none, like "".
            bad.append(name)
    return bad


def readable(item: Automation) -> Automation:
    """A copy to show: each field that can't be read is at its default."""
    bad = _unreadable(item)
    return replace(
        item,
        **{
            name: getattr(Automation, name)
            for name in _FIELDS
            if name in bad or not getattr(item, name)
        },
    )


def _blocking(item: Automation) -> List[str]:
    """The unreadable fields that keep *item* from running."""
    bad = _unreadable(item)
    if item.repeats:
        return bad
    # A one-time reminder has neither, so it still fires.
    return [name for name in bad if name not in ("quiet", "days")]


def may_be_due(item: Automation, now: float) -> bool:
    """Whether :func:`take_due` has something to do for *item*."""
    return not item.paused and (bool(_blocking(item)) or item.next_at <= now)


def check_fields(item: Automation) -> None:
    """Raise :class:`AutomationError` when a field *item* needs can't be read."""
    for name in _blocking(item):
        raise AutomationError(
            f"Automation {item.name!r} in {path()} has {name!r} set to "
            f"{getattr(item, name)!r}, which is not {_FIELDS[name]}, so it does "
            "not run until that is corrected in the file and it is resumed: "
            f'`gaia automation resume "{item.name}"`'
        )


def check_schedule(item: Automation) -> None:
    """Raise :class:`AutomationError` when *item* cannot be scheduled."""
    if broken := _schedule_error(item):
        raise broken


def _schedule_error(item: Automation) -> Optional[AutomationError]:
    try:
        check_fields(item)
        _clock(item)
    except AutomationError as e:
        return e
    return None


def _next_run(item: Automation, now: float) -> float:
    # Pin a legacy record's clock before a gap day can move its slot.
    item.clock = _clock(item)
    slot = _after(item.next_at, item.every_seconds, now, item.clock)
    return on_allowed_day(slot, item.every_seconds, item.days, item.clock)


def _after(slot: float, every: int, now: float, clock: str = "") -> float:
    """The first slot after *now*. Whole days step in local time, so
    "every day at 8" stays at 8 across a daylight-saving change."""
    while slot <= now:
        slot = next_slot(slot, every, clock)
    return slot


def record_check(
    item_id: str,
    *,
    output: str = "",
    failed: bool = False,
    check: str = "",
    ran: bool = False,
) -> int:
    """Store one check run; returns the failures in a row (0 after a success),
    or with *ran*, 1 if it was stored and 0 if not.

    Ignored when the automation's check is no longer *check*: it was edited
    while this run took place, and the edit's baseline stands.
    """
    with _locked():
        items = load()
        item = next((a for a in items if a.id == item_id), None)
        if item is None or (check and item.check != check):
            return 0
        if failed:
            item.failures += 1
        else:
            item.failures, item.last_output, item.checked = 0, output, True
        save(items)
        return 1 if ran else item.failures


def record_news(item_id: str, news: str) -> Optional[bool]:
    """Keep *news* as an alert's last headline, in one locked step.

    Returns None when the automation is gone, False when *news* is what it
    last said, and True when it was stored. Empty *news* clears it.
    """
    with _locked():
        items = load()
        item = next((a for a in items if a.id == item_id), None)
        if item is None:
            return None
        if news and news == item.last_alert:
            return False
        if item.last_alert != news:
            item.last_alert = news
            save(items)
        return True


def snapshot() -> List[Automation]:
    """Every automation, read under the lock another process writes with."""
    with _locked():
        return load()


def describe(item: Automation, now: Optional[float] = None) -> Dict[str, Any]:
    """What a list shows: plain words, no internals."""
    from gaia.automations.timing import format_interval

    now = now or time.time()
    bad = _unreadable(item)
    item = readable(item)
    when = "unknown"
    if "next_at" not in bad:
        moment = datetime.fromtimestamp(item.next_at).astimezone()
        when = moment.strftime("%a %d %b %H:%M")
    status = "paused" if item.paused else "active"
    out: Dict[str, Any] = {
        "id": item.id,
        "name": item.name,
        "kind": item.kind,
        "status": f"{status}; can't read its {', '.join(bad)}" if bad else status,
        "next": when,
    }
    if item.repeats:
        out["every"] = format_interval(item.every_seconds)
    if item.quiet:
        out["quiet_hours"] = item.quiet
    if item.days:
        out["days"] = item.days
    if item.say:
        out["says"] = item.say
    if item.prompt:
        out["prompt"] = item.prompt
    if item.check:
        out["check"] = item.check
    if item.failures:
        out["failing_checks"] = item.failures
    return out
