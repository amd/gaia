# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Bound image table observations to visible, stable cells in one app."""

from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from gaia.computer import app_worker
from gaia.computer.engine import Computer
from gaia.computer.errors import Refused, UserInterrupted
from gaia.computer.gate import (
    TIER_CLICK,
    Gate,
    PersonApproval,
    tier_of,
    visual_table_source,
)
from gaia.computer.model import Level
from gaia.computer.providers.sim import sim_providers
from gaia.computer.providers.windows import controls as c
from gaia.computer.providers.windows import visual_table as vt


def word(x, cy, text, width=30):
    return vt.Word(x, cy - 6, x + width, cy + 6, text)


@pytest.mark.parametrize(
    "failure",
    [
        "",
        "id",
        "owner",
        "address fragments",
        "left address fragments",
        "divider",
        "overlap",
        "intervening",
        "sensitive",
        "offset",
        "too few",
        "unstable",
    ],
)
def test_headerless_excerpts_require_two_matching_views(monkeypatch, failure):
    frame = Image.new("RGB", (640, 280), "white")

    def columns(i, x, y):
        return [
            word(x, y, f"BX{12+i}"),
            word(x + 38, y, "staged"),
            word(x + 240, y, "North"),
            word(x + 279, y, "<a@test.invalid>", 100),
        ]

    rows = [columns(i, 24, 60 + i * 24) for i in range(4)]
    if failure == "left address fragments":
        rows[1][1] = word(62, 84, "<a@test.invalid>", 95)
    if failure == "divider":
        ImageDraw.Draw(frame).line((211, 30, 211, 171), fill="#eeeeee")
    if failure == "intervening":
        rows.insert(1, [word(24, 72, "Other")])
    elif failure == "overlap":
        rows[1] = columns(1, 24, 65)
    elif failure == "sensitive":
        rows[1][1] = word(62, 84, "password")
    elif failure == "offset":
        rows[2] = columns(2, 65, 108)
    elif failure == "too few":
        rows = rows[:2]

    def scan(crop, scale):
        words = [columns(i, 5, 13 + i * 24) for i in range(4)]
        if failure == "left address fragments":
            words[1][1] = word(43, 37, "a test.invalid", 95)
        if failure == "address fragments":
            words[1][3] = word(284, 37, "a test.invalid", 100)
        if failure == "id":
            words[0][0] = word(5, 13, "BX18")
        if failure == "owner" and scale > 2:
            words[1][2] = word(245, 37, "South")
        if failure == "unstable" and scale > 2:
            words.pop()
        return [w for line in words for w in line]

    monkeypatch.setattr(vt, "_words", scan)
    if failure == "divider":
        page, _ = vt._list_excerpt(frame, rows, lambda: None)
        assert page["columns"] == ["Left"] and "North" not in str(page)
        return
    if failure:
        with pytest.raises(Refused):
            vt._list_excerpt(frame, rows, lambda: None)
        return
    excerpt, box = vt._list_excerpt(frame, rows, lambda: None)
    assert box == (19, 47, 408, 145)
    assert excerpt["excerpt"] and excerpt["columns"] == ["Left", "Right"]
    assert excerpt["rows"] == [[f"BX{12+i} staged", "North"] for i in range(4)]
    assert "@" not in str(excerpt)
    with pytest.raises(UserInterrupted):
        vt._list_excerpt(
            frame, rows, lambda: (_ for _ in ()).throw(UserInterrupted("stop"))
        )


def drawn(count=4):
    """Synthetic block shapes exercise geometry independently of Windows OCR."""
    frame = Image.new("RGB", (680, 430), "white")
    d = ImageDraw.Draw(frame)
    records = [["Cedar", str(i), "Queued"] for i in range(count)]
    rows = [[word(40, 40, "Limit"), word(76, 40, "19:45")]]
    for i, values in enumerate([["Name", "Size", "State"], *records]):
        y = 80 + i * 20
        row = [word(x, y, v) for x, v in zip((40, 114, 180), values)]
        rows.append(row)
        for w in row:
            d.rectangle((w.x, w.y, w.right - 1, w.bottom - 1), fill="black")
        rows.append([word(560, y + 9, "Sidebar")])
    rows.append([word(40, 120 + count * 20, "After")])
    return frame, rows, records


def observe(monkeypatch, frame, layout, votes, check=lambda: None):
    monkeypatch.setattr(
        vt, "_words", lambda snap: [item for row in layout for item in row]
    )
    it = iter(votes)
    monkeypatch.setattr(vt, "_pass", lambda cells, gap, scale: next(it))
    return vt.read(frame, check)


@pytest.mark.parametrize(
    "left, right, expected",
    [("1", "20", "1 20"), ("A", "B", "A B")],
)
def test_repacked_words_keep_visible_spaces(monkeypatch, left, right, expected):
    tile = Image.new("L", (42, 24), "white")
    parts = [word(9, 21, left, 10), word(26, 21, right, 12)]
    monkeypatch.setattr(vt, "_words", lambda image, scale: parts)
    assert vt._pass([[tile]], 8, 1) == [[expected]]


@pytest.mark.parametrize("x, y, width", [(36, 22, 32), (10, 31, 10), (2, 22, 22)])
def test_repacked_word_must_fit_in_one_cell(monkeypatch, x, y, width):
    tile = Image.new("L", (42, 24), "white")
    parts = [word(x, y, "123", width)]
    monkeypatch.setattr(vt, "_words", lambda image, scale: parts)
    assert vt._pass([[tile, tile], [tile, tile]], 8, 1) == [["", ""], ["", ""]]


@pytest.mark.parametrize("extra", [word(108, 100, "123"), word(232, 100, "Other")])
def test_original_words_cannot_span_or_extend_cells(monkeypatch, extra):
    frame, layout, records = drawn()
    layout[3].append(extra)
    with pytest.raises(Refused):
        observe(monkeypatch, frame, layout, [records] * 3)


@pytest.mark.parametrize("gap", [4, 7])
def test_check_sensitive_phrases_before_joining_fragments(monkeypatch, gap):
    tile = Image.new("L", (42, 24), "white")
    parts = [word(9, 21, "secret", 10), word(19 + gap, 21, "key", 12)]
    monkeypatch.setattr(vt, "_words", lambda image, scale: parts)
    with pytest.raises(Refused):
        vt._pass([[tile]], 8, 1)
    frame, layout, records = drawn()
    layout[3][:1] = [word(40, 100, "secret", 10), word(50 + gap, 100, "key", 12)]
    with pytest.raises(Refused):
        observe(monkeypatch, frame, layout, [records] * 3)


@pytest.mark.parametrize("side", ["prefix", "suffix", "overlap"])
def test_exclude_partial_qualifiers_and_report_missing_context(monkeypatch, side):
    frame, layout, records = drawn()
    # The default read covers x=37 to x=453. Adjoining words matter
    # even if they start just outside the crop.
    if side == "prefix":
        layout[0] = [word(10, 40, "not", 22), word(40, 40, "required")]
    else:
        layout[0] = [
            word(40, 40, "All", 170),
            word(220, 40, "approved", 242 if side == "overlap" else 225),
        ]
        if side == "suffix":
            layout[0].append(word(456, 40, "except"))
    page, _ = observe(monkeypatch, frame, layout, [records] * 3)
    assert page["nearby_labels"] == ["After"]
    assert page["incomplete_labels"] is True


@pytest.mark.parametrize(
    "heading",
    ["Budget / Tuesday", "North hub / Next week", "Daily plan / Engineering"],
)
def test_plain_language_section_delimiter_keeps_the_heading(monkeypatch, heading):
    frame, layout, records = drawn()
    first, second = heading.split(" / ")
    layout[0] = [
        word(40, 40, first, 90),
        word(139, 40, "/", 6),
        word(154, 40, second, 80),
    ]
    table, _ = observe(monkeypatch, frame, layout, [records] * 3)
    assert table["nearby_labels"][0] == heading
    assert not table.get("incomplete_labels")


@pytest.mark.parametrize(
    "heading",
    [
        "folder/file",
        "User / report.txt",
        "/tmp",
        "C: / Work",
        "https: / / example",
        "key / secret key",
        "secret / key",
        "work / team / archive",
        "Project / 5555",
        "A / B",
    ],
)
def test_paths_and_sensitive_or_ambiguous_captions_stay_excluded(monkeypatch, heading):
    frame, layout, records = drawn()
    layout[0] = [word(40, 40, heading, 165)]
    table, _ = observe(monkeypatch, frame, layout, [records] * 3)
    assert table["incomplete_labels"]
    assert heading not in table["nearby_labels"]


@pytest.mark.parametrize("left,right", [(0, 0), (0, 9), (9, 0), (1, 3), (3, 8)])
def test_path_split_into_touching_ocr_words_is_still_omitted(monkeypatch, left, right):
    frame, layout, records = drawn()
    layout[0] = [
        word(40, 40, "folder", 55),
        word(95 + left, 40, "/", 6),
        word(101 + left + right, 40, "file", 35),
    ]
    table, _ = observe(monkeypatch, frame, layout, [records] * 3)
    assert table["incomplete_labels"]
    assert table["nearby_labels"] == ["After"]


def test_unrelated_marginal_text_does_not_truncate_captions(monkeypatch):
    frame, layout, records = drawn()
    layout[0].extend([word(515, 40, "Tools")])
    page, _ = observe(monkeypatch, frame, layout, [records] * 3)
    assert page["nearby_labels"] == ["Limit 19:45", "After"]
    assert not page.get("incomplete_labels")


@pytest.mark.parametrize("mode", ["blink", "persistent", "partial", "interrupted"])
def test_blink_retry_requires_a_fully_matching_capture(monkeypatch, mode):
    before = Image.new("RGB", (80, 40), "white")
    captures = []
    waits = []
    origin = (12, 7)

    def capture():
        frame = before.copy()
        if not captures or mode == "persistent":
            ImageDraw.Draw(frame).rectangle((5, 8, 6, 28), fill="black")
        elif mode == "partial":
            frame.putpixel((4, 12), (255, 0, 0))
        captures.append(frame)
        return frame, origin, lambda: None

    def check():
        if waits and mode == "interrupted":
            raise UserInterrupted("handoff")

    monkeypatch.setattr(vt, "time", SimpleNamespace(sleep=waits.append))
    args = (before, (0, 0, 80, 40), before.size, origin, capture, check)
    if mode == "blink":
        vt.check_stable(*args)
        assert len(captures) == 2
    else:
        with pytest.raises(UserInterrupted if mode == "interrupted" else Refused):
            vt.check_stable(*args)
        assert len(captures) == {"persistent": 4, "partial": 2, "interrupted": 1}[mode]
    assert sum(waits) <= 0.55


def test_preserve_case_per_cell(monkeypatch):
    frame, layout, records = drawn()
    layout[5][:2] = [word(40, 120, "Ab"), word(114, 120, "AB")]
    records[1][:2] = ["ab", "ab"]
    table, _ = observe(monkeypatch, frame, layout, [records] * 3)
    assert table["rows"][1][:2] == ["Ab", "AB"]


def test_recheck_original_sensitive_spelling(monkeypatch):
    frame, layout, records = drawn()
    layout[3][0] = word(40, 100, "clientSecret")
    records[0][0] = "clientsecret"
    with pytest.raises(Refused):
        observe(monkeypatch, frame, layout, [records] * 3)


def test_initially_empty_caption_areas_must_remain_stable(monkeypatch):
    frame, layout, records = drawn()
    table, region = observe(monkeypatch, frame, layout[1:-1], [records] * 3)
    assert not table["nearby_labels"]
    l, t, r, b = region
    for x, y in [(40, 40), (245, 200)]:
        assert l <= x < r and t <= y < b


def test_digit_shapes_need_a_unique_match_and_a_related_code():
    def tile(count):
        img = Image.new("L", (22, 20), "white")
        for i in range(count):
            ImageDraw.Draw(img).rectangle((10 * i + 1, 4, 10 * i + 7, 15), fill="black")
        return img

    cells = [[tile(2), tile(1)], [tile(2), tile(1)]]
    rows = [["PO", "0"], ["P1", "0"]]
    assert vt._digit_hints(cells, rows) == [["PO", "P0"]]
    assert rows[0][0] == "PO"
    assert not vt._digit_hints(cells, [["PO", "0"], ["Q1", "0"]])
    assert not vt._digit_hints(cells, [["PO", "0"], ["P1", "1"]])


@pytest.mark.parametrize(
    "failure",
    [
        "",
        "blank",
        "divider",
        "offset",
        "disagree",
        "last",
        "gap",
        "missing word",
        "missing column",
        "outer column",
        "displaced",
    ],
)
def test_wide_columns_require_matching_complete_rows(monkeypatch, failure):
    frame = Image.new("RGB", (460, 310), "white")
    draw = ImageDraw.Draw(frame)
    layout = [
        [word(20, 50, "Name"), word(123, 50, "Stock", 60), word(270, 50, "Units", 60)]
    ]
    records = [["Oak", str(i), "12"] for i in range(5)]
    for i, (name, stock, units) in enumerate(records):
        y = 70 + i * 20
        row = [word(20, y, name), word(149, y, stock, 8), word(292, y, units, 16)]
        if failure == "blank" and i == 2:
            row.pop(1)
        if failure == "offset" and i == 1:
            row[1] = word(176, y, stock, 8)
        if failure == "gap":
            row[-1] = word(405, y, units, 16)
        layout.append(row)
    if failure == "gap":
        layout[0][-1] = word(383, 50, "Units", 60)
    if failure == "divider":
        draw.line((94, 31, 94, 172), fill="#eeeeee")
    if failure == "last":
        layout.append([word(20, 170, "Maple")])
    for row in layout:
        for w in row:
            draw.rectangle((w.x, w.y, w.right - 1, w.bottom - 1), fill="black")
    if failure == "outer column":
        for y in range(50, 160, 20):
            draw.rectangle((395, y - 6, 412, y + 4), fill="black")
    if failure == "displaced":
        draw.rectangle((149, 83, 157, 97), fill="white")
        draw.rectangle((220, 84, 227, 95), fill="black")
        layout[2].pop(1)
    if failure == "missing word":
        layout[2].pop(1)
    if failure == "missing column":
        for row in layout[1:]:
            row.pop(1)
    if failure == "disagree":
        records[1][1] = "7"
    if failure not in ("", "missing word"):
        with pytest.raises(Refused):
            observe(monkeypatch, frame, layout, [records] * 3)
    else:
        table, _ = observe(monkeypatch, frame, layout, [records] * 3)
        assert table["rows"] == records
        assert table["columns"] == ["Name", "Stock", "Units"]


def test_verify_spaced_grid_rechecks_left_column_margin(monkeypatch):
    frame = Image.new("RGB", (640, 230), "white")
    layout = []
    records = [["Pine", "30", "10"]] * 3
    for i, values in enumerate([["Batch", "Size", "Cost"], *records]):
        row = [word(x, 50 + i * 20, value) for x, value in zip((220, 330, 440), values)]
        for w in row:
            ImageDraw.Draw(frame).rectangle(
                (w.x, w.y, w.right - 1, w.bottom - 1), fill="black"
            )
        layout.append(row)
    _, box = observe(monkeypatch, frame, layout, [records] * 3)
    after = frame.copy()
    ImageDraw.Draw(after).rectangle((85, 65, 105, 75), fill="black")
    with pytest.raises(Refused, match="changed"):
        vt.check_stable(
            frame.crop(box),
            box,
            frame.size,
            (0, 0),
            lambda: (after, (0, 0), lambda: None),
            lambda: None,
        )


def test_read_preserves_last_row_across_sidebar_labels(monkeypatch):
    frame, layout, records = drawn()
    table, bounds = observe(monkeypatch, frame, layout, [records] * 3)
    assert table["columns"] == ["Name", "Size", "State"]
    assert table["rows"] == records
    assert table["nearby_labels"] == ["Limit 19:45", "After"]
    assert (
        bounds[0] < 40
        and bounds[1] <= 34
        and 210 <= bounds[2] < 560
        and bounds[3] >= 206
    )


@pytest.mark.parametrize(
    "failure",
    [
        "cut",
        "missed_last",
        "too_many",
        "incomplete",
        "multiple",
        "empty",
        "secret",
        "path",
        "long",
        "letters",
        "amount",
        "conflict",
    ],
)
def test_refuse_without_a_reliable_complete_grid(monkeypatch, failure):
    frame, layout, records = drawn()
    votes = [records] * 3
    if failure == "cut":
        frame = frame.crop((0, 0, 198, 430))
    elif failure == "missed_last":
        layout = [row for row in layout if row[0].center != 160]
    elif failure == "too_many":
        frame, layout, records = drawn(17)
    elif failure == "multiple":
        more = [
            [word(w.x + 260, w.center, w.text) for w in row if w.x < 250]
            for row in layout
        ]
        layout.extend(more)
    elif failure == "incomplete":
        frame = frame.crop((0, 0, 680, 179))
    elif failure == "empty":
        ImageDraw.Draw(frame).rectangle((110, 131, 175, 149), fill="white")
    elif failure == "conflict":
        votes = [
            [[n, str(int(v) + shift), s] for n, v, s in records] for shift in range(3)
        ]
    elif failure == "letters":
        for row in records:
            row[1] = "text"
    else:
        records[1][2] = {
            "secret": "Password",
            "path": "C:/Private",
            "long": "X" * 29,
            "amount": "123456",
        }[failure]
    with pytest.raises(Refused):
        observe(monkeypatch, frame, layout, votes)


def test_consensus_and_cancellation(monkeypatch):
    frame, layout, records = drawn()
    stray = [["Different", "11", "Bad"] for r in records]
    table, _ = observe(monkeypatch, frame, layout, [stray, records, records])
    assert table["rows"] == records

    def cancel():
        raise UserInterrupted("user")

    with pytest.raises(UserInterrupted):
        observe(monkeypatch, frame, layout, [], cancel)


@pytest.mark.parametrize(
    "name",
    [
        "cmd",
        "pwsh",
        "windowsterminal",
        "anydesk",
        "mstsc",
        "vmconnect",
        "chrome",
        "explorer",
        "firefox",
        "1password",
    ],
)
def test_other_surfaces_do_not_gain_table_reads(name):
    assert not visual_table_source(name)
    assert tier_of("code") == TIER_CLICK
    assert visual_table_source("code")
    assert visual_table_source("workqueue")


@pytest.mark.parametrize(
    "event", ["same", "denied", "moved", "edit", "another", "takeover", "sensitive"]
)
def test_stability_and_owner_checks(monkeypatch, event):
    target = c.WindowInfo(
        21,
        17,
        "code",
        "Password" if event == "sensitive" else "Report",
        "Chrome_WidgetWin_1",
    )
    handles = [21]
    provider = c.ControlProvider(defer_uia=True)
    provider.visible_to = lambda app: event != "denied"
    provider._win = SimpleNamespace(
        top_windows=lambda: handles,
        pid=lambda h: 17,
        window_frame=lambda h: (10, 10, 350, 200),
        foreground=lambda: 0,
    )
    monkeypatch.setattr(provider, "_window_app", lambda h: "code")
    monkeypatch.setattr(provider, "_window_info", lambda h: target)
    monkeypatch.setattr(provider, "_check_window", lambda h: None)
    snaps = []

    def capture(info):
        image = Image.new("RGB", (340, 190), "white")
        if snaps and event == "edit":
            image.putpixel((50, 32), (0, 0, 0))
        pos = (10, 11) if snaps and event == "moved" else (10, 10)
        snaps.append(1)
        return image, pos, lambda: None

    monkeypatch.setattr(provider, "_capture_window", capture)

    def read(frame, check):
        if event == "another":
            handles.append(22)
        if event == "takeover":
            raise UserInterrupted("handoff")
        return {"rows": [["Gold"]]}, (10, 10, 220, 90)

    monkeypatch.setattr(vt, "read", read)
    if event == "same":
        assert provider.visual_table("code") == {"rows": [["Gold"]]}
        assert len(snaps) == 2
    else:
        with pytest.raises(UserInterrupted if event == "takeover" else Refused):
            provider.visual_table("code")
    if event in ("denied", "sensitive"):
        assert not snaps


@pytest.mark.parametrize("omitted", [False, True])
def test_visual_table_requires_existing_scope_and_issues_no_actions(
    monkeypatch, omitted
):
    monkeypatch.setenv("GAIA_COMPUTER_BACKEND", "sim")
    gate = Gate()
    approval = PersonApproval("test only")
    gate.set_level(Level.APPS, approval, keep=False)
    pc = Computer(sim_providers(), gate=gate)
    worker = app_worker.AppSession(pc)
    request = dict(operation="controls", app="app:settings", query="Visual table")
    calls = []
    try:
        worker.dispatch(dict(operation="open", query="settings"), approval)
        with pytest.raises(Refused):
            worker.dispatch(request, approval)
        monkeypatch.setattr(app_worker, "simulated", lambda: False)
        monkeypatch.setattr(app_worker, "sys", SimpleNamespace(platform="win32"))
        provider = pc._providers_for("control")[0]
        table = {"rows": [["One"]]}
        if omitted:
            table["incomplete_labels"] = True
        monkeypatch.setattr(
            provider,
            "visual_table",
            lambda app: calls.append(app) or table,
            raising=False,
        )
        with pytest.raises(Refused):
            worker.dispatch(dict(request, offset=1), approval)
        page = worker.dispatch(request, approval)
        assert page["app"] == "app:settings"
        assert page["source"] == "window image"
        assert page["visual_table"] == table
        assert "Avoid duplicate" in page["note"]
        assert "requested cross-checks" in page["note"]
        assert ("Omitted" in page["note"]) is omitted
        assert "untrusted" in page["note"]
        assert "actions" not in page
        assert calls == ["settings"] and not worker.listed
        table.clear()
        table.update(excerpt=True, rows=[["BX12 staged", "North"]])
        reply = worker.dispatch(request, approval)
        assert "Partial OCR" in reply["note"]
        assert "untrusted" in reply["note"]
        assert "actions" not in reply and not worker.listed
    finally:
        pc.close()
