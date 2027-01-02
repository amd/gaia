# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The time phrases an automation takes: "10m", "17:30", "every 6h", "22:00-07:00"."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Optional, Tuple

#: Shorter than this, a repeating automation is a cost and noise problem.
MIN_INTERVAL_SECONDS = 5 * 60
#: A one-shot further away than this is a calendar entry, not a reminder.
MAX_DELAY_SECONDS = 366 * 86400

_UNIT_SECONDS = {"m": 60, "h": 3600, "d": 86400, "w": 7 * 86400}
_UNIT_WORDS = r"(m|mins?|minutes?|h|hrs?|hours?|d|days?|w|wks?|weeks?)"
_DURATION_RE = re.compile(
    rf"^(?:in\s+|\+)?((?:\s*\d+\s*{_UNIT_WORDS}\s*(?:and\s*)?)+)$", re.IGNORECASE
)
_PART_RE = re.compile(rf"(\d+)\s*{_UNIT_WORDS}", re.IGNORECASE)
_CLOCK_RE = re.compile(
    r"^(?:at\s+)?(?P<day>today|tomorrow)?\s*(?:at\s+)?"
    r"(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ampm>am|pm)?$",
    re.IGNORECASE,
)
_DAY_LAST_RE = re.compile(r"^(.*\S)\s+(today|tomorrow)$", re.IGNORECASE)
_BARE_OFFSET_RE = re.compile(r"(T\d{2}:\d{2}\S*[+-]\d{2})(\d{2})$")
_QUIET_RE = re.compile(r"^(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})$")


class TimingError(ValueError):
    """A time phrase GAIA cannot read; the message shows ones it can."""


def _seconds(text: str) -> Optional[int]:
    match = _DURATION_RE.match(text.strip())
    if not match:
        return None
    return sum(
        int(n) * _UNIT_SECONDS[unit[0].lower()]
        for n, unit in _PART_RE.findall(match.group(1))
    )


def parse_interval(text: str) -> int:
    """``"6h"``, ``"30 minutes"``, ``"1d"`` -> seconds, at least 5 minutes."""
    seconds = _seconds(re.sub(r"^every\s+", "", text.strip(), flags=re.IGNORECASE))
    if seconds is None:
        raise TimingError(
            f"{text!r} is not an interval. Use a number and a unit, like 30m, 6h "
            "or 1d."
        )
    if seconds < MIN_INTERVAL_SECONDS:
        raise TimingError("The shortest interval is 5 minutes.")
    return seconds


def _tidy(text: str) -> str:
    """``"6am tomorrow"`` as ``"tomorrow 6am"``, and a ``-0800`` offset as ``-08:00``."""
    text = _DAY_LAST_RE.sub(r"\2 \1", text.strip())
    return _BARE_OFFSET_RE.sub(r"\1:\2", text)


def parse_when(text: str, now: datetime) -> datetime:
    """When a one-shot fires: ``"10m"``, ``"in 2 hours"``, ``"17:30"``, ``"5pm"``,
    ``"tomorrow 9am"`` or an ISO time. *now* is timezone-aware local time; a clock
    time means its next occurrence.
    """
    examples = "like 10m, in 2 hours, 17:30, 5pm, tomorrow 9am or 2026-12-01T09:00"
    text = _tidy(text)
    seconds = _seconds(text)
    if seconds is not None:
        if seconds <= 0 or seconds > MAX_DELAY_SECONDS:
            raise TimingError(
                f"{text!r} is not within the next year; say it {examples}."
            )
        return now + timedelta(seconds=seconds)
    clock = _CLOCK_RE.match(text)
    if clock:
        hour, minute = _hour_minute(clock, text, examples)
        wall = now.replace(
            tzinfo=None, hour=hour, minute=minute, second=0, microsecond=0
        )
        day = (clock.group("day") or "").lower()
        if day == "tomorrow":
            wall += timedelta(days=1)
        elif wall <= now.replace(tzinfo=None):
            if day == "today":
                raise TimingError(f"{text!r} has already passed today.")
            wall += timedelta(days=1)
        return _local(wall)
    try:
        moment = datetime.fromisoformat(text)
    except ValueError as e:
        raise TimingError(
            f"{text!r} is not a time GAIA can read; say it {examples}."
        ) from e
    if moment.tzinfo is None:
        moment = _local(moment)
    if moment <= now:
        raise TimingError(f"{text!r} is in the past.")
    if (moment - now).total_seconds() > MAX_DELAY_SECONDS:
        raise TimingError(f"{text!r} is more than a year away.")
    return moment


def _hour_minute(clock: re.Match, text: str, examples: str) -> Tuple[int, int]:
    hour, minute = int(clock.group("h")), int(clock.group("m") or 0)
    ampm = (clock.group("ampm") or "").lower()
    if ampm:
        if not 1 <= hour <= 12:
            raise TimingError(f"{text!r} is not a time; say it {examples}.")
        hour = hour % 12 + (12 if ampm == "pm" else 0)
    if hour > 23 or minute > 59:
        raise TimingError(f"{text!r} is not a time; say it {examples}.")
    return hour, minute


def typed_clock(text: str) -> str:
    """The time of day *text* names, as ``"02:30:00"``; ``""`` when it names
    none (``"10m"``, or an ISO time with its own offset).

    Read from what was typed, not from :func:`parse_when`'s result: on a
    spring-forward day 02:30 does not exist and that result says 03:30."""
    text = _tidy(text)
    clock = _CLOCK_RE.match(text)
    if clock:
        hour, minute = _hour_minute(clock, text, "like 17:30 or 5pm")
        return f"{hour:02d}:{minute:02d}:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return ""
    return "" if moment.tzinfo else moment.strftime("%H:%M:%S")


_STORED_CLOCK_RE = re.compile(r"^(\d{2}):(\d{2}):(\d{2})$")


def parse_clock(clock: str) -> Tuple[int, int, int]:
    """A stored ``"02:30:00"`` -> hour, minute, second."""
    # A hand edit can leave a number or null here.
    match = _STORED_CLOCK_RE.match(clock) if isinstance(clock, str) else None
    if match:
        hour, minute, second = (int(part) for part in match.groups())
        if hour <= 23 and minute <= 59 and second <= 59:
            return hour, minute, second
    raise TimingError(f"{clock!r} is not a time of day written like 02:30:00.")


def _local(wall: datetime) -> datetime:
    """A naive local wall-clock time, with the UTC offset its own date has."""
    return datetime.fromtimestamp(wall.timestamp()).astimezone()


def parse_quiet(text: str) -> Tuple[int, int]:
    """``"22:00-07:00"`` -> minutes after midnight for its start and end."""
    match = _QUIET_RE.match(text.strip())
    if not match:
        raise TimingError(f"{text!r} is not quiet hours; write it like 22:00-07:00.")
    h1, m1, h2, m2 = (int(g) for g in match.groups())
    if h1 > 23 or h2 > 23 or m1 > 59 or m2 > 59:
        raise TimingError(f"{text!r} is not quiet hours; write it like 22:00-07:00.")
    return h1 * 60 + m1, h2 * 60 + m2


_DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_DAY_WORDS = {"weekdays": "mon-fri", "weekends": "sat,sun", "daily": "mon-sun"}


def parse_days(text: str) -> str:
    """``"mon-fri"``, ``"weekdays"``, ``"sat,sun"``, ``"mon,wed,fri"`` -> the
    canonical ``"mon,tue,…"`` the store keeps."""
    words = _DAY_WORDS.get(text.strip().lower(), text.strip().lower())
    days = set()
    for part in filter(None, (p.strip() for p in words.split(","))):
        ends = [e.strip()[:3] for e in part.split("-")]
        if any(e not in _DAY_NAMES for e in ends) or len(ends) > 2:
            raise TimingError(
                f"{text!r} is not a set of days; write it like mon-fri, weekends "
                "or mon,wed,fri."
            )
        first, last = _DAY_NAMES.index(ends[0]), _DAY_NAMES.index(ends[-1])
        span = (
            range(first, last + 1)
            if first <= last
            else [*range(first, 7), *range(0, last + 1)]
        )
        days.update(span)
    if not days:
        raise TimingError(f"{text!r} names no days.")
    return ",".join(_DAY_NAMES[d] for d in sorted(days))


def day_allowed(days: str, local: datetime) -> bool:
    """True when *local* falls on one of *days* (empty means every day)."""
    return not days or _DAY_NAMES[local.weekday()] in days.split(",")


def in_quiet_hours(quiet: str, local: datetime) -> bool:
    """True when *local* falls inside *quiet* (which may cross midnight)."""
    if not quiet:
        return False
    start, end = parse_quiet(quiet)
    if end == 23 * 60 + 59:
        end = 24 * 60  # "-23:59" means to the end of the day, not a loud last minute.
    minute = local.hour * 60 + local.minute
    if start <= end:
        return start <= minute < end
    return minute >= start or minute < end


def quiet_end(quiet: str, local: datetime) -> datetime:
    """When the *quiet* hours that hold *local* end; *local* itself outside them."""
    if not in_quiet_hours(quiet, local):
        return local
    _, end = parse_quiet(quiet)
    if end == 23 * 60 + 59:
        end = 24 * 60
    midnight = local.replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)
    ends = midnight + timedelta(minutes=end)
    if ends <= local.replace(tzinfo=None):
        ends += timedelta(days=1)
    return _local(ends)


def _at_clock(wall: datetime, clock: str) -> datetime:
    """*wall* moved to *clock* ("02:30:00"), or *wall* itself when unset."""
    if not clock:
        return wall
    hour, minute, second = parse_clock(clock)
    return wall.replace(hour=hour, minute=minute, second=second, microsecond=0)


def next_slot(slot: float, every: int, clock: str = "") -> float:
    """*slot* plus *every* seconds; whole days are counted on the local clock.

    *clock* is the local time a whole-day repeat keeps. A slot the
    spring-forward gap pushed an hour late (02:30 does not exist, so it ran
    at 03:30) steps back to 02:30 the next day instead of staying late."""
    if every % 86400:
        return slot + every
    wall = _at_clock(datetime.fromtimestamp(slot), clock)
    return (wall + timedelta(days=every // 86400)).timestamp()


def on_allowed_day(slot: float, every: int, days: str, clock: str = "") -> float:
    """The first slot from *slot* on that falls on one of *days*.

    A repeat that never lands on one (weekly from a Saturday, mon-fri) moves
    day by day instead, so it still runs. Whole-day steps move on the local
    clock without converting each skipped day to a timestamp: a skipped
    spring-forward Sunday has no 02:30, and converting it would normalize
    the time to 03:30 and carry that into Monday."""

    def allowed(at: float) -> bool:
        return day_allowed(days, datetime.fromtimestamp(at).astimezone())

    week = 7 * 86400
    for step, tries in ((every, max(7, int(week // every) + 1)), (86400, 7)):
        if step % 86400 == 0:
            wall = _at_clock(datetime.fromtimestamp(slot), clock)
            for _ in range(tries):
                if day_allowed(days, wall):
                    return wall.timestamp()
                wall += timedelta(days=step // 86400)
        else:
            at = slot
            for _ in range(tries):
                if allowed(at):
                    return at
                at = next_slot(at, step)
    return slot  # Only hand-edited days match nothing; take_due skips those.


def format_interval(seconds: int) -> str:
    for word, size in (("week", 7 * 86400), ("day", 86400), ("hour", 3600)):
        if seconds % size == 0:
            n = seconds // size
            return f"{n} {word}{'s' if n != 1 else ''}"
    n = seconds // 60
    return f"{n} minute{'s' if n != 1 else ''}"
