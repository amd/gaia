# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Give a person priority without recording keystrokes or pointer positions."""

import ctypes
import time
from typing import Callable, Tuple

from gaia.computer.errors import Cancelled, ComputerError, UserInterrupted


class _LastInput(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("tick", ctypes.c_uint32)]


def _idle_seconds(now: int, tick: int) -> float:
    # A future input timestamp must not look like 49 days of quiet. Treat
    # ambiguous half-range differences as activity until a fresh sample.
    elapsed = (now - tick) & 0xFFFFFFFF
    return elapsed / 1000 if elapsed < 0x80000000 else 0.0


def last_input() -> Tuple[int, float]:
    """Session-local input marker and idle seconds, including tick wrap."""
    info = _LastInput(ctypes.sizeof(_LastInput), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        raise ComputerError("Windows could not check for user input. No action taken.")
    now = ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF
    return info.tick, _idle_seconds(now, info.tick)


class InputGuard:
    """Wait before resolving, then refuse stale actions if input resumes."""

    def __init__(
        self,
        cancelled: Callable[[], bool],
        sample=last_input,
        clock=time.monotonic,
        sleep=time.sleep,
    ):
        self.cancelled = cancelled
        self.sample = sample
        self.clock = clock
        self.sleep = sleep
        self._own_click = None

    def note_click(self, marker):
        """Only a verified SendInput release may start a continuous gesture."""
        self._own_click = (marker, self.clock()) if marker is not None else None

    def _quiet(self, marker, idle):
        if self._own_click:
            own, started = self._own_click
            if marker == own and 0 <= self.clock() - started < 1.5:
                return True
            self._own_click = None
        return idle >= 1.5

    def begin(self) -> Callable[[], None]:
        deadline = self.clock() + 12
        while True:
            self.check_cancelled()
            marker, idle = self.sample()
            if self._quiet(marker, idle):
                break
            if self.clock() >= deadline:
                raise UserInterrupted(
                    "The user is active. Pause until they ask to resume."
                )
            self.sleep(min(0.05, 1.5 - idle))

        return self._check(marker)

    def check_cancelled(self):
        if self.cancelled():
            raise Cancelled()

    def check_since(self, marker):
        """Check cancellation and human input since one injected pointer event."""
        self._check(marker)()

    def watch(self):
        """Watch for new input immediately after GAIA's own click."""
        return self._check(self.sample()[0])

    def checkpoint(self):
        marker, idle = self.sample()
        if not self._quiet(marker, idle):
            raise UserInterrupted(
                "The user resumed control. Recheck the target when idle."
            )
        return marker, self._check(marker)

    def _check(self, marker):
        def check():
            self.check_cancelled()
            if self.sample()[0] != marker:
                raise UserInterrupted(
                    "User input interrupted the action. Check the current app and "
                    "result before continuing. Do not replay a previous action."
                )

        return check
