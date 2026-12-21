# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Physical text entry and verification in an Impress presentation."""

from unittest.mock import Mock

import pytest
from PIL import Image, ImageDraw

from gaia.computer.errors import NotConfirmed, Refused, UserInterrupted
from gaia.computer.providers.windows import impress
from gaia.computer.providers.windows.controls import Identity
from gaia.computer.providers.windows.visual import Label


@pytest.mark.parametrize(
    "case",
    [
        "success",
        "wrong window",
        "caret missing",
        "glyph",
        "lost editor",
        "different label",
        "capitalized",
        "changed acronym",
        "wrong position",
        "user input",
        "unknown release",
        "moved",
    ],
)
@pytest.mark.parametrize("label", ["Title", "Text"])
def test_slide_entry_never_retypes(case, label, monkeypatch):
    p = Mock()
    w = p.win
    w.pid.return_value = 10
    w.class_name.return_value = "SALFRAME"
    p._table.owner.return_value = (10, "SALFRAME")
    p._require_visible.return_value = "simpress"
    w.foreground.return_value = 2 if case == "wrong window" else 1
    w.window_frame.return_value = (0, 0, 400, 240)
    w.type_query.side_effect = lambda hwnd, check, title: check()
    w.dismiss.side_effect = lambda hwnd, check: check()
    if case == "user input":
        p.input_guard.watch.return_value.side_effect = UserInterrupted("User active")
    item = Identity(
        name=f"Click to add {label}",
        rect=(110, 80, 290, 100),
        visual_frame=(0, 0, 400, 240),
        visual=True,
        standalone=True,
        slide_placeholder=True,
    )
    assert "type" in item.actions
    assert "type" not in Identity(name=item.name, visual=True, standalone=True).actions
    frame = Image.new("RGB", (400, 240), "white")
    if case != "caret missing":
        ImageDraw.Draw(frame).line(
            (200, 78, 200, 103), fill="black", width=8 if case == "glyph" else 1
        )
    monkeypatch.setattr(impress.time, "sleep", lambda _: None)
    origin = (1, 0) if case == "moved" else (0, 0)
    monkeypatch.setattr(impress.visual, "capture", lambda hwnd: (frame, origin))
    monkeypatch.setattr(impress, "_editing", lambda image: case != "lost editor")
    text = "Demol" if case == "different label" else "Demo"
    rect = (190, 1, 210, 12) if case == "wrong position" else (172, 80, 228, 100)
    monkeypatch.setattr(
        impress.visual, "read", lambda *a, **kw: Label(text, rect, True)
    )

    if case == "changed acronym":
        text = "DEmo"

    def run():
        return impress.enter_text(
            p,
            1,
            item,
            None if case == "unknown release" else 7,
            "demo" if case in {"capitalized", "changed acronym"} else "Demo",
        )

    if case == "success":
        assert run()["confirmed"]
    elif case == "capitalized":
        assert run()["initial_capitalized"] is True
    elif case in {"different label", "wrong position", "changed acronym"}:
        with pytest.raises(NotConfirmed):
            run()
    elif case == "user input":
        with pytest.raises(UserInterrupted):
            run()
        w.type_query.assert_called_once()
        w.dismiss.assert_not_called()
        return
    else:
        with pytest.raises(Refused):
            run()
        w.type_query.assert_not_called()
        w.dismiss.assert_not_called()
        return
    w.type_query.assert_called_once()
    w.dismiss.assert_called_once()


@pytest.mark.parametrize("after", [None, (2, 4), (3, 4), (2, 5), (4, 6)])
def test_insert_requires_both_position_and_count(monkeypatch, after):
    monkeypatch.setattr(impress.time, "sleep", Mock())
    with pytest.raises(NotConfirmed):
        impress.confirm_insert((2, 4), lambda: after)


def test_insert_waits_for_thumbnails(monkeypatch):
    monkeypatch.setattr(impress.time, "sleep", Mock())
    read = Mock(side_effect=[None, (3, 4), (3, 5)])
    assert impress.confirm_insert((2, 4), read) == {
        "confirmed": True,
        "now": "Slide 3 of 5",
        "previous_total": 4,
        "slide_number": 3,
        "slide_total": 5,
    }
    assert read.call_count == 3


def test_insert_stops_on_interruption():
    read = Mock(side_effect=UserInterrupted("input"))
    with pytest.raises(UserInterrupted):
        impress.confirm_insert((2, 4), read)
    read.assert_called_once()


def test_position_uses_unique_visible_page_and_real_slide_list():
    def collection(*items):
        return Mock(Length=len(items), GetElement=Mock(side_effect=items.__getitem__))

    ui = Mock()
    page = Mock(CurrentName="PageShape: Slide 1", CurrentIsOffscreen=False)
    view = Mock(CurrentName="Slides View", CurrentIsOffscreen=False)
    last = Mock(CurrentName="Slide 2")
    view.FindAll.return_value = collection(Mock(CurrentName="Slide 1"), last)
    root = ui.auto.ElementFromHandle.return_value
    root.FindAll.return_value = collection(page, view)
    assert impress.position(ui, 123) == (1, 2)
    last.CurrentName = "other"
    assert impress.position(ui, 123) is None
    last.CurrentName = "Slide 2"
    root.FindAll.return_value = collection(page, view, page)
    assert impress.position(ui, 123) is None
    root.FindAll.return_value = collection(page, view)
    view.CurrentIsOffscreen = True
    assert impress.position(ui, 123) is None
