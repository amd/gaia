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


def test_position_uses_unique_visible_page_and_real_slide_list(monkeypatch):
    def collection(*items):
        return Mock(Length=len(items), GetElement=Mock(side_effect=items.__getitem__))

    ui = Mock()
    page = Mock(CurrentName="PageShape: Slide 1", CurrentIsOffscreen=False)
    view = Mock(CurrentName="Slides View", CurrentIsOffscreen=False)
    last = Mock(CurrentName="Slide 2")
    view.FindAll.return_value = collection(Mock(CurrentName="Slide 1"), last)
    root = ui.auto.ElementFromHandle.return_value
    bar = Mock(CurrentIsOffscreen=False)

    def listed(scope, condition):
        if condition == ui.U.UIA_StatusBarControlTypeId:
            return collection(bar)
        return collection(page, view)

    ui.auto.CreatePropertyCondition.side_effect = lambda prop, value: value
    root.FindAll.side_effect = listed
    monkeypatch.setattr(
        impress, "read_counter", lambda hwnd, number, last, bounds: (number, last)
    )
    assert impress.position(ui, 123) == (1, 2)
    page.CurrentName = "PageShape: Slide 8"
    last.CurrentName = "Slide 8"
    view.FindAll.return_value.GetElement(0).CurrentName = "Slide 7"
    assert impress.position(ui, 123) == (8, 8)
    page.CurrentName = "PageShape: Slide 1"
    view.FindAll.return_value.GetElement(0).CurrentName = "Slide 1"
    last.CurrentName = "other"
    assert impress.position(ui, 123) is None
    last.CurrentName = "Slide 2"
    root.FindAll.side_effect = None
    root.FindAll.return_value = collection(page, view, page)
    assert impress.position(ui, 123) is None
    root.FindAll.return_value = collection(page, view)
    view.CurrentIsOffscreen = True
    assert impress.position(ui, 123) is None


@pytest.mark.parametrize(
    "value,expected",
    [
        ("Slide 8 of 12", (8, 12)),
        ("Slide 8 of I2", (8, 12)),
        ("Slide 8 of 7", None),
        ("Slide 7 of 12", None),
        ("Slide 8 of 1O", None),
        ("My Slide 8 of 12", None),
        ("", None),
    ],
)
def test_counter_uses_status_bar_for_virtualized_slides(monkeypatch, value, expected):
    frame = Image.new("RGB", (800, 600))
    monkeypatch.setattr(impress.visual, "capture", lambda hwnd: (frame, (15, 20)))

    def read(strip):
        assert strip.size == (400, 52)
        return [[(word, None) for word in value.split()]], None

    monkeypatch.setattr(impress.visual, "_lines", read)
    assert impress.read_counter(123, 8, 8, (15, 600, 815, 620)) == expected
    assert impress.read_counter(123, 8, 8, (14, 600, 815, 620)) is None


def test_bullet_prompt_needs_a_unique_outliner():
    ui = Mock()
    shape = Mock(CurrentName="PresentationOutliner ", CurrentIsOffscreen=False)
    shape.CurrentBoundingRectangle = Mock(left=20, top=100, right=360, bottom=260)
    shapes = ui.auto.ElementFromHandle.return_value.FindAll.return_value
    shapes.Length = 1
    shapes.GetElement.return_value = shape
    label = Label("Click to add Text", (39, 103, 166, 117), False)
    assert impress.bullet_field(ui, 123, label)
    shapes.Length = 2
    assert not impress.bullet_field(ui, 123, label)
    shapes.Length = 1
    shape.CurrentIsOffscreen = True
    assert not impress.bullet_field(ui, 123, label)
    shape.CurrentIsOffscreen = False
    shape.CurrentBoundingRectangle.top = 50
    assert not impress.bullet_field(ui, 123, label)
    shape.CurrentBoundingRectangle.top = 100
    shape.CurrentName = "PresentationTitle"
    assert not impress.bullet_field(ui, 123, label)


def test_left_caret_excludes_bullet_but_rejects_adjacent_text():
    frame = Image.new("RGB", (200, 120), "white")
    draw = ImageDraw.Draw(frame)
    draw.ellipse((26, 47, 30, 51), fill="black")
    point = (40, 50)
    assert not impress._empty_caret(frame, point, 14, bullet=True)
    draw.line((39, 40, 39, 59), fill="black")
    assert impress._empty_caret(frame, point, 14, bullet=True)
    assert not impress._empty_caret(frame, point, 14)
    draw.line((44, 42, 44, 54), fill="black")
    assert not impress._empty_caret(frame, point, 14, bullet=True)


def test_body_line_keeps_absolute_coordinates(monkeypatch):
    read = Mock()
    monkeypatch.setattr(impress.visual, "read", read)
    impress.bullet_line(
        Image.new("RGB", (400, 240)), (-500, 10), (-460, 70, -370, 86), "One"
    )
    image, origin, text = read.call_args.args
    assert origin == (-465, 62)
    assert image.size == (365, 32)
    assert text == "One" and read.call_args.kwargs == {"whole_line": True}


@pytest.mark.parametrize(
    "start,stop,expected",
    [
        (174, 473, True),
        (141, 473, True),
        (17, 325, False),
        (100, 450, False),
        (0, 490, False),
        (17, 490, False),
        (469, 473, False),
    ],
)
def test_impress_scroll_limit(start, stop, expected):
    strip = Image.new("L", (17, 490), 23)
    ImageDraw.Draw(strip).rectangle((8, start, 9, stop - 1), fill=149)
    assert impress.thumb_at_bottom(strip) is expected
    assert impress.thumb_at_bottom(strip.point(lambda p: 255 - p)) is expected
    assert not impress.thumb_at_bottom(Image.new("L", (17, 490), 23))


def test_scroll_limit_needs_selected_tile_and_attached_bar(monkeypatch):
    ui, root, view, tile = Mock(), Mock(), Mock(), Mock()
    view.CurrentBoundingRectangle = Mock(top=40, bottom=530, right=150)
    tile.CurrentBoundingRectangle = Mock(top=460, bottom=523)
    tile.GetCurrentPropertyValue.return_value = 2
    bar = Mock(CurrentIsOffscreen=False)
    bar.CurrentBoundingRectangle = Mock(top=40, bottom=530, left=150, right=167)
    root.FindAll.return_value.Length = 1
    root.FindAll.return_value.GetElement.return_value = bar
    frame = Image.new("L", (400, 600), 23)
    ImageDraw.Draw(frame).rectangle((148, 200, 149, 492), fill=149)
    monkeypatch.setattr(impress.visual, "capture", lambda hwnd: (frame, (10, 20)))
    assert impress.at_end(ui, root, 123, view, tile)
    bar.CurrentBoundingRectangle.left = 151
    assert not impress.at_end(ui, root, 123, view, tile)
    bar.CurrentBoundingRectangle.left = 150
    tile.GetCurrentPropertyValue.return_value = 0
    assert not impress.at_end(ui, root, 123, view, tile)
