# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Deterministic keyboard, mouse and handoff cases. No desktop input injected."""

import pytest

from gaia.computer.errors import Cancelled, Refused
from gaia.computer.providers.windows.input_guard import InputGuard, _idle_seconds
from gaia.computer.providers.windows.pointer import _Transition, opacity


def test_tick_wrap_and_future_input_do_not_grant_an_early_resume():
    assert _idle_seconds(10, 0xFFFFFFF6) == 0.020
    assert _idle_seconds(1500, 0xFFFFFFF6) == 1.510
    assert _idle_seconds(50, 51) == 0
    assert _idle_seconds(0xFFFFFFFE, 1) == 0


class Activity:
    def __init__(self):
        self.now = 0
        self.last = 0
        self.stop = False

    def advance(self, seconds):
        self.now += seconds

    def read(self):
        return self.last, self.now - self.last

    def guard(self):
        return InputGuard(lambda: self.stop, self.read, lambda: self.now, self.advance)


def test_user_keeps_priority_and_check_rejects_stale_input():
    activity = Activity()
    guard = activity.guard()
    check = guard.begin()
    assert activity.now == pytest.approx(1.5)
    check()
    activity.last = activity.now
    with pytest.raises(Refused, match="interrupted"):
        check()
    with pytest.raises(Refused, match="resumed"):
        guard.checkpoint()
    guard.begin()()
    assert activity.now == pytest.approx(3)
    marker, dispatch = guard.checkpoint()
    assert marker == 1.5
    activity.stop = True
    with pytest.raises(Cancelled):
        dispatch()


def test_continuous_input_is_bounded_and_stop_is_prompt():
    activity = Activity()
    guard = activity.guard()
    guard.sample = lambda: (activity.now, 0)
    with pytest.raises(Refused, match="user is active"):
        guard.begin()
    assert 12 <= activity.now < 12.1
    guard.cancelled = lambda: activity.now >= 12.5
    with pytest.raises(Cancelled):
        guard.begin()
    assert activity.now < 12.6


def test_pause_resets_on_each_new_input():
    activity = Activity()
    guard = activity.guard()
    guard.sample = lambda: (
        int(min(activity.now, 3)),
        activity.now - int(min(activity.now, 3)),
    )
    guard.begin()()
    assert activity.now == pytest.approx(4.5)


def test_handoff_is_smooth_symmetric_and_respects_reduced_motion():
    assert opacity(0.01, 0.01, False) == 255
    assert opacity(0.1, 0, False) == 0
    frames = [opacity(i / 1000, 1, True) for i in range(121)]
    assert frames == sorted(frames)
    assert frames[0] == 0 and frames[-1] == 255
    assert frames == [opacity(1, i / 1000, True) for i in range(121)]


def test_no_flash_if_user_takes_over_before_the_first_frame():
    for animate in (True, False):
        assert _Transition(0, animate).frame(0.01, True) is None
    state = _Transition(0, False)
    assert state.frame(0.02, False) == 255
    assert state.frame(0.03, True) is None


def test_preview_can_hold_a_target_but_still_yields_on_input():
    normal = _Transition(0, True)
    preview = _Transition(0, True, duration=300)
    assert normal.frame(1, False) is None
    assert preview.frame(1, False) == 255
    assert preview.frame(2, True) == 255
    assert 0 < preview.frame(2.06, True) < 255
    assert preview.frame(2.13, False) is None


def test_takeover_never_brightens_or_resurrects_the_indicator():
    for tick in range(1, 650):
        state = _Transition(0, True)
        before = state.frame(tick / 1000, False)
        frames = [state.frame((tick + i) / 1000, i == 1) or 0 for i in range(1, 124)]
        assert before >= frames[0]
        assert frames == sorted(frames, reverse=True)
        assert frames[-1] == 0
