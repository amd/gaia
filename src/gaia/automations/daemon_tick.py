# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The daemon clock's automations pass: run what is due, queue the output.

Called on every pass of :class:`gaia.daemon.scheduler.clock.DaemonClock`. It
takes the tick (:mod:`.tick`), then runs what is due through the
:class:`~gaia.automations.outbox.OutboxSink`. The GAIA app delivers the outbox
while it is open, and the Discord and Slack bridges while they are connected;
what cannot be delivered yet waits there and says it is late when it arrives.
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import replace
from typing import Collection, Dict, List, Optional

from gaia.automations import files, outbox, runner, store, tick
from gaia.logger import get_logger

log = get_logger(__name__)


def discord_paired() -> bool:
    """Whether Discord gets a copy; an unreadable state costs that copy, not the run."""
    from gaia.messaging.discord import state

    try:
        return state.load_config().paired
    except files.StateFileError as e:
        log.error("Discord gets no copy of what is due now: %s", e)
        return False


def slack_linked() -> bool:
    """Whether Slack gets a copy; an unreadable state costs that copy, not the run."""
    from gaia.messaging.slack import state

    try:
        return state.load_config().linked
    except files.StateFileError as e:
        log.error("Slack gets no copy of what is due now: %s", e)
        return False


def connected_bridges() -> List[str]:
    """The chat bridges that get a copy of every message, besides the app."""
    return [
        place
        for place, connected in (
            (outbox.TO_DISCORD, discord_paired()),
            (outbox.TO_SLACK, slack_linked()),
        )
        if connected
    ]


def _check_env() -> Optional[Dict[str, str]]:
    from gaia.messaging.discord.adapter import agent_env

    return agent_env()


def run_due(now: float, *, bridges: Collection[str]) -> List[store.Automation]:
    """Run what is due into the outbox; for whoever holds the tick."""
    return runner.run_due(outbox.OutboxSink(_check_env, bridges=bridges), now)


def report_damage(
    error: files.DamagedStateFile, now: float, *, bridges: Collection[str]
) -> None:
    """Tell the user, in every place that delivers, that the file was damaged."""
    log.error("Automations file was damaged: %s", error)
    text = f"{error} Ask me to set up your automations again."
    notice = outbox.Delivery(
        id=uuid.uuid4().hex[:8],
        automation_id="",
        name="automations",
        kind=outbox.KIND_POST,
        text=text,
        due_at=now,
        to=outbox.TO_APP,
        failed=True,
    )
    copies = [
        replace(notice, id=uuid.uuid4().hex[:8], text=f"⚠️ {text}", to=place)
        for place in bridges
    ]
    outbox.enqueue(notice, *copies)


class AutomationsTick:
    """One daemon's automations pass; says each new problem once, not every pass."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._said = ""

    def __call__(self, now: Optional[float] = None) -> None:
        if not self._lock.acquire(blocking=False):
            log.info("Previous automations pass still running; skipping this one")
            return
        try:
            self._pass(time.time() if now is None else now)
        finally:
            self._lock.release()

    def _say(self, problem: str) -> None:
        if problem and problem != self._said:
            log.error(problem)
        self._said = problem

    def _pass(self, now: float) -> None:
        try:
            if not tick.claim(tick.OWNER_DAEMON, now):
                raise RuntimeError(
                    "another daemon process holds the automations tick, so this "
                    "one runs none while it does"
                )
            if not any(store.may_be_due(a, now) for a in store.snapshot()):
                self._say("")
                return
            ran = run_due(now, bridges=connected_bridges())
        except files.DamagedStateFile as e:
            # The file was moved aside; the user hears it, once.
            report_damage(e, now, bridges=connected_bridges())
            return
        except (files.StateFileError, OSError, RuntimeError) as e:
            self._say(f"Automations could not run: {e}")
            return
        self._say("")
        if ran:
            log.info(
                "Ran %d automation(s); %d message(s) wait to be delivered",
                len(ran),
                len(outbox.pending()),
            )

    def stop(self) -> None:
        """Give the tick back, so the app or a Discord bridge takes over at once."""
        try:
            tick.release(tick.OWNER_DAEMON)
        except (files.StateFileError, OSError) as e:
            log.error("Could not release the automations tick: %s", e)
