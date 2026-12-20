# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Deterministic keyboard, mouse and handoff cases. No desktop input injected."""

import pytest

from gaia.computer.errors import Cancelled, UserInterrupted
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
    with pytest.raises(UserInterrupted, match="interrupted"):
        check()
    with pytest.raises(UserInterrupted, match="resumed"):
        guard.checkpoint()
    guard.begin()()
    assert activity.now == pytest.approx(3)
    marker, dispatch = guard.checkpoint()
    assert marker == 1.5
    activity.stop = True
    with pytest.raises(Cancelled):
        dispatch()


def test_own_click_continues_immediately_but_any_new_input_pauses():
    activity = Activity()
    guard = activity.guard()
    activity.advance(3)
    activity.last = activity.now
    guard.note_click(activity.last)
    guard.begin()()
    marker, check = guard.checkpoint()
    assert marker == activity.now == 3
    activity.advance(0.25)
    activity.last = activity.now
    with pytest.raises(UserInterrupted, match="interrupted"):
        check()
    with pytest.raises(UserInterrupted, match="resumed"):
        guard.checkpoint()
    guard.begin()()
    assert activity.now == pytest.approx(4.75)


def test_continuous_input_is_bounded_and_stop_is_prompt():
    activity = Activity()
    guard = activity.guard()
    guard.sample = lambda: (activity.now, 0)
    with pytest.raises(UserInterrupted, match="user is active"):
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


def test_outline_eases_in_and_out_and_hands_back_immediately():
    animation = _Transition(0, True, duration=2, ramp=0.28)
    assert 110 <= animation.frame(0.14, False) <= 145
    assert animation.frame(0.4, False) == 255
    assert 110 <= animation.frame(1.86, False) <= 145
    assert animation.frame(2, False) is None
    reduced = _Transition(0, False, duration=2, ramp=0.28)
    assert reduced.frame(0.01, False) == 255
    assert reduced.frame(0.02, True) is None


def test_pointer_glide_clamps_and_eases_without_overshoot():
    from gaia.computer.providers.windows.pointer import _glide

    start, end = (-1800, 100), (1200, -400)
    samples = [_glide(start, end, i / 1000) for i in range(0, 321, 20)]
    assert _glide(start, end, -1) == samples[0] == start
    assert _glide(start, end, 1) == samples[-1] == end
    assert samples[8] == (-300, -150)
    assert all(a[0] <= b[0] and a[1] >= b[1] for a, b in zip(samples, samples[1:]))
    assert samples[1][0] - start[0] < samples[8][0] - samples[7][0]
    assert _glide(end, end, 0.05) == end


def test_orb_is_transparent_at_edges_and_warm_at_hotspot():
    from gaia.computer.providers.windows import pointer

    image = pointer._sunrise(96)
    centre = image.width // 2
    r, g, b, a = image.getpixel((centre, centre))
    assert r > g > b and 0 < a <= 60
    alpha = [image.getpixel((x, centre))[3] for x in range(centre + 1)]
    assert alpha == sorted(alpha)
    assert alpha[0] <= 1
    assert max(b - a for a, b in zip(alpha, alpha[1:])) <= 4
    assert pointer._sunrise(96) is image


@pytest.mark.parametrize("dpi", [96, 120, 144, 192])
def test_click_presses_arrow_at_fixed_hotspot_and_recovers(dpi, monkeypatch):
    from PIL import ImageFont

    from gaia.computer.providers.windows import pointer

    # Use a portable font so rendering works on non-Windows test hosts too.
    font = ImageFont.load_default()
    monkeypatch.setattr(ImageFont, "truetype", lambda *args, **kwargs: font)
    rest, peak, end = [pointer._pointer_image(dpi, 0, t) for t in (None, 0.5, 1)]
    assert rest.tobytes() == end.tobytes()
    x, y = pointer._placement(0, 0, dpi)
    pad = round(pointer._ORB_PAD * dpi / 96)

    def alpha(image, dx, dy):
        return image.getpixel(
            (pad - x + round(dx * dpi / 96), pad - y + round(dy * dpi / 96))
        )[3]

    assert alpha(peak, -15, 0) > alpha(rest, -15, 0)
    assert alpha(peak, 2, 2) > 220
    assert alpha(peak, 14, 8) < alpha(rest, 14, 8)
    assert alpha(peak, 40, 30) == alpha(rest, 40, 30)
