# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Shows in the app what GAIA's automations have to say.

Whoever holds the automations tick queues what came due in the outbox
(:mod:`gaia.automations.outbox`), app open or not. This empties the app's part
of it while the app runs: each message goes into the chat its automation came
from, or to the notification center when there is no such chat, and a queued
prompt is run the way a scheduled task is. With no daemon to hold the tick,
this holds it.

The chat database remembers each message by its id, so one saved just before a
crash is not shown again after the restart.
"""

from __future__ import annotations

import asyncio
import time
from typing import Awaitable, Callable, Optional

from gaia.automations import daemon_tick, files, outbox, tick
from gaia.logger import get_logger
from gaia.ui.database import ChatDatabase

log = get_logger(__name__)

POLL_SECONDS = 5.0


def _discord_runs_turns() -> bool:
    """A connected Discord bridge runs queued prompts: there the user can answer
    Allow or Deny. The app gets a copy of the answer."""
    from gaia.messaging.discord import state

    return (
        daemon_tick.discord_paired()
        and state.is_running()
        and state.read_status().state == state.STATE_CONNECTED
    )


class AutomationDelivery:
    """Delivers the outbox to one chat database, until stopped."""

    def __init__(
        self,
        db: ChatDatabase,
        run_prompt: Callable[[str], Awaitable[str]],
        *,
        turns_held: Callable[[], bool] = lambda: False,
        poll_seconds: float = POLL_SECONDS,
    ) -> None:
        self._db = db
        self._run_prompt = run_prompt
        self._turns_held = turns_held
        self._poll_seconds = poll_seconds
        self._loop_task: Optional[asyncio.Task] = None
        self._turn: Optional[asyncio.Task] = None
        self._said = ""

    def start(self) -> None:
        self._loop_task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        for task in (self._loop_task, self._turn):
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        await asyncio.to_thread(self._release_tick)

    async def _loop(self) -> None:
        while True:
            await self.deliver()
            await asyncio.sleep(self._poll_seconds)

    async def deliver(self) -> None:
        """One pass: run what is due if nobody else does, then show what waits."""
        try:
            await asyncio.to_thread(self._pass)
            await self._start_turn()
        except Exception as e:  # noqa: BLE001 - the next pass must still come
            # Said once, not every pass; what waits stays queued.
            if str(e) != self._said:
                log.error(
                    "Automations could not be shown in the app: %s", e, exc_info=True
                )
            self._said = str(e)
        else:
            self._said = ""

    def _pass(self) -> None:
        self._show_waiting()
        now = time.time()
        if tick.claim(tick.OWNER_APP, now):
            discord = daemon_tick.discord_paired()
            try:
                daemon_tick.run_due(now, discord=discord)
            except files.DamagedStateFile as e:
                daemon_tick.report_damage(e, now, discord=discord)
            self._show_waiting()

    def _show_waiting(self) -> None:
        for delivery in outbox.pending(outbox.TO_APP):
            if delivery.kind == outbox.KIND_POST:
                self._show(delivery)

    def _release_tick(self) -> None:
        try:
            tick.release(tick.OWNER_APP)
        except (files.StateFileError, OSError) as e:
            log.error("Could not release the automations tick: %s", e)

    def _show(self, delivery: outbox.Delivery) -> None:
        repeated = (
            delivery.failed
            and delivery.repeats
            and self._db.last_automation_failure(delivery.automation_id)
            == delivery.text
        )
        if repeated:
            log.warning(
                "Automation %r failed the same way again: %s",
                delivery.name,
                delivery.text,
            )
        else:
            self._db.deliver_automation(
                delivery.id,
                automation_id=delivery.automation_id,
                name=delivery.name,
                kind=delivery.automation_kind,
                text=delivery.text,
                due_at=delivery.due_at,
                late=outbox.is_late(delivery, time.time()),
                failed=delivery.failed,
                session_id=delivery.session_id,
            )
        outbox.remove(delivery.id)

    async def _start_turn(self) -> None:
        """Start the next queued prompt; one runs at a time, beside the messages."""
        if (self._turn is not None and not self._turn.done()) or self._turns_held():
            return
        turn = await asyncio.to_thread(self._claim_turn)
        if turn is not None:
            self._turn = asyncio.create_task(self._run_turn(turn))

    @staticmethod
    def _claim_turn() -> Optional[outbox.Delivery]:
        waiting = [
            d for d in outbox.pending(outbox.TO_APP) if d.kind == outbox.KIND_TURN
        ]
        if not waiting or _discord_runs_turns():
            return None
        taken = next((d for d in waiting if outbox.claim(d.id)), None)
        if taken is None:
            return None
        # Read back: claiming recorded when it started.
        return next((d for d in outbox.pending() if d.id == taken.id), None)

    async def _run_turn(self, turn: outbox.Delivery) -> None:
        failed = False
        try:
            text: Optional[str] = await self._run_prompt(turn.text)
        except asyncio.CancelledError:
            # GAIA is closing: it runs again on the next start.
            await asyncio.shield(asyncio.to_thread(outbox.unclaim, turn.id))
            raise
        except Exception as e:  # noqa: BLE001 - the user is told, in its place
            log.exception("Automation %r failed", turn.name)
            text, failed = str(e) or type(e).__name__, True
        try:
            await asyncio.to_thread(self._finish, turn, text, failed)
        except (files.StateFileError, OSError) as e:
            log.error("Could not save the answer of automation %r: %s", turn.name, e)
            return
        await self.deliver()

    @staticmethod
    def _finish(turn: outbox.Delivery, text: str, failed: bool) -> None:
        keep = None if failed else outbox.answer_filter(turn)
        kept = keep(text) if keep is not None else text
        answers = (
            []
            if kept is None
            else outbox.answers_for(
                turn, kept, discord=daemon_tick.discord_paired(), failed=failed
            )
        )
        if not outbox.finish_turn(turn, answers):
            log.info("Automation %r was stopped while it ran", turn.name)
