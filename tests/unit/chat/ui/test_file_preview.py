# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Previews of the files an answer names: what may be shown, to whom, and how much."""

import io
import os
import time
import zipfile

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from gaia.ui import artifacts, file_preview, preview_parsers, session_environment
from gaia.ui.server import create_app


@pytest.fixture
def home(tmp_path, monkeypatch):
    gaia_home = tmp_path / "gaia-home"
    monkeypatch.setenv("GAIA_HOME", str(gaia_home))
    monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", gaia_home / "config.json")
    # The OS temp dir sits inside the real home on Windows runners.
    user_home = tmp_path / "user-home"
    user_home.mkdir()
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.setenv("USERPROFILE", str(user_home))
    docs = tmp_path / "docs"
    docs.mkdir()
    monkeypatch.setenv("GAIA_DOCUMENT_ROOTS", str(docs))
    monkeypatch.setattr(session_environment, "takes_folders", lambda *_a: True)
    return docs


@pytest.fixture
def client(home):
    return TestClient(create_app(db_path=":memory:"), client=("127.0.0.1", 50000))


@pytest.fixture
def chat(client):
    return client.post("/api/sessions", json={}).json()["id"]


def _answer(client, chat, *files, documents=()):
    client.app.state.db.add_message(
        chat,
        "assistant",
        "done",
        turn_summary={
            "files": [
                {"path": str(f), "name": f.name, "openable": True} for f in files
            ],
            "documents": [{"path": str(d), "name": d.name} for d in documents],
            "outputs": [],
        },
    )


def _wrote(client, chat, path, raw):
    path.write_bytes(raw)
    _answer(client, chat, path)
    return path


def _get(client, chat, path, tail="", headers=None, **params):
    return client.get(
        f"/api/sessions/{chat}/artifacts/preview{tail}",
        params={"path": str(path), **params},
        headers=headers or {},
    )


def _refusal(resp):
    return resp.status_code, resp.json()["detail"]["status"]


def _content(client, chat, path):
    resp = _get(client, chat, path, "/content")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _link_folder(link, target):
    try:
        link.symlink_to(target, target_is_directory=True)
        return
    except OSError as e:
        if os.name != "nt":
            pytest.skip(f"cannot create folder links here: {e}")
    import _winapi

    _winapi.CreateJunction(str(target), str(link))


def _pdf(pages=2):
    from reportlab.pdfgen import canvas

    out = io.BytesIO()
    pdf = canvas.Canvas(out, pagesize=(300, 400))
    for n in range(pages):
        pdf.drawString(40, 200, f"Page {n + 1}")
        pdf.showPage()
    pdf.save()
    return out.getvalue()


# ── Which file, and for whom ─────────────────────────────────────────────────


def test_a_file_the_chat_wrote_says_what_it_is_and_how_to_show_it(client, chat, home):
    path = _wrote(client, chat, home / "مخطط 🌤 sun.py", b"print(1)\n")

    body = _get(client, chat, path).json()

    assert body["name"] == path.name
    assert (body["size"], body["viewer"], body["openable"]) == (9, "text", False)


def test_a_document_an_answer_drew_on_opens_too(client, chat, home):
    used = home / "handbook.md"
    used.write_text("# Handbook\n", encoding="utf-8")
    _answer(client, chat, documents=[used])

    assert _get(client, chat, used).json()["viewer"] == "markdown"


@pytest.mark.parametrize(
    "path",
    [
        r"\\server\share\a.txt",
        "//server/share/a.txt",
        r"\/server/share/a.txt",
        r"\\?\UNC\server\share\a.txt",
        r"\\.\C:\a.txt",
        r"\??\UNC\server\share\a.txt",
    ],
)
def test_a_network_path_is_refused_before_anything_looks_it_up(
    client, chat, monkeypatch, path
):
    # Even one the chat is recorded as having written.
    client.app.state.db.add_message(
        chat,
        "assistant",
        "done",
        turn_summary={"files": [{"path": path, "name": "a.txt"}]},
    )
    touched = []
    monkeypatch.setattr(artifacts, "checked", lambda *a: touched.append(a))
    monkeypatch.setattr(file_preview.os.path, "lexists", touched.append)

    assert _refusal(_get(client, chat, path)) == (403, "network")
    assert touched == []


def test_nothing_else_on_the_pc_is_served(client, chat, home, tmp_path):
    _wrote(client, chat, home / "mine.txt", b"mine")
    beside = home / "beside.txt"
    beside.write_text("private", encoding="utf-8")
    secret = tmp_path / "secret.txt"
    secret.write_text("private", encoding="utf-8")
    other = client.post("/api/sessions", json={}).json()["id"]

    climbing = home / "mine.txt" / ".." / "beside.txt"
    for tail in ("", "/content", "/page", "/media", "/events"):
        extra = {"page": 1} if tail == "/page" else {}
        for path in (beside, secret):
            assert _refusal(_get(client, chat, path, tail, **extra)) == (
                404,
                "not_in_chat",
            )
        assert _refusal(_get(client, chat, climbing, tail, **extra)) == (
            400,
            "bad_path",
        )
        assert _refusal(_get(client, other, home / "mine.txt", tail, **extra)) == (
            404,
            "not_in_chat",
        )
    assert _refusal(_get(client, chat, "beside.txt")) == (400, "bad_path")
    assert _refusal(_get(client, chat, "a\x00b")) == (400, "bad_path")


def test_a_file_in_the_chats_folder_opens_on_the_pc_and_never_on_a_phone(
    client, chat, home, tmp_path
):
    work = tmp_path / "work"
    work.mkdir()
    session_environment.add_folder(client.app.state.db, chat, str(work))
    read = work / "read.txt"
    read.write_text("hello", encoding="utf-8")
    wrote = _wrote(client, chat, home / "wrote.txt", b"hi")

    assert _get(client, chat, read).status_code == 200
    phone = file_preview.locate
    db = client.app.state.db
    assert phone(db, chat, str(wrote)) == wrote.resolve()
    with pytest.raises(artifacts.ArtifactError) as refused:
        phone(db, chat, str(read))
    assert refused.value.code == "not_in_chat"


def test_only_the_pc_itself_counts_as_the_pc(client, chat, home, tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(
        file_preview, "locate", lambda *a, on_pc: seen.append(on_pc) or home
    )
    from gaia.ui.routers import artifacts as router

    monkeypatch.setattr(router, "from_local_pc", lambda request: False)
    _get(client, chat, home / "a.txt")
    assert seen == [False]


def test_a_link_never_leads_out_of_the_chats_folder(client, chat, home, tmp_path):
    work, private = tmp_path / "work", home / "private"
    work.mkdir()
    private.mkdir()
    (private / "diary.txt").write_text("secret", encoding="utf-8")
    session_environment.add_folder(client.app.state.db, chat, str(work))
    _link_folder(work / "door", private)

    # The target is under a document root, so only the chat's folder rules it out.
    assert _refusal(_get(client, chat, work / "door" / "diary.txt")) == (
        404,
        "not_in_chat",
    )


@pytest.mark.skipif(os.name != "nt", reason="drives are a Windows thing")
def test_a_file_on_another_drive_is_refused_without_reaching_for_it(
    client, chat, home, monkeypatch
):
    work = home / "work"
    work.mkdir()
    session_environment.add_folder(client.app.state.db, chat, str(work))
    reached = []
    real = session_environment.within
    monkeypatch.setattr(
        session_environment, "within", lambda c, p: reached.append(c) or real(c, p)
    )

    assert _refusal(_get(client, chat, "Q:\\a.png")) == (404, "not_in_chat")
    assert "Q:\\a.png" not in reached


def test_credentials_in_the_chats_folder_stay_closed(client, chat, home, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    session_environment.add_folder(client.app.state.db, chat, str(work))
    for name in (".env", "id_rsa"):
        (work / name).write_text("KEY=1", encoding="utf-8")
        assert _refusal(_get(client, chat, work / name)) == (403, "protected")


def test_a_deleted_file_is_gone_and_a_folder_is_a_folder(client, chat, home):
    path = _wrote(client, chat, home / "a.txt", b"x")
    path.unlink()
    assert _refusal(_get(client, chat, path)) == (404, "gone")
    path.mkdir()
    assert _refusal(_get(client, chat, path)) == (400, "folder")


# ── What it shows ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "name, raw, viewer",
    [
        ("a.svg", b"<svg/>", "image"),
        ("a.avif", b"x", "image"),
        ("a.pdf", b"%PDF", "pdf"),
        ("a.md", b"# A", "markdown"),
        ("a.py", b"x = 1", "text"),
        ("a.log", b"\x1b[31mred\x1b[0m", "text"),
        ("LICENSE", b"MIT", "text"),
        ("a.json", b"{}", "json"),
        ("a.csv", b"a,b", "table"),
        ("a.xlsx", b"PK", "table"),
        ("a.html", b"<p>", "html"),
        ("a.mp3", b"x", "audio"),
        ("a.mp4", b"x", "video"),
        ("a.docx", b"PK", "document"),
        ("a.zip", b"PK\x03\x04\x00\x00", "none"),
        ("a.txt", b"", "empty"),
        ("binary.txt", bytes(range(256)) * 8, "none"),
        ("binary.md", b"\x00\x01\x02", "none"),
    ],
)
def test_the_viewer_follows_the_bytes_as_well_as_the_name(
    client, chat, home, name, raw, viewer
):
    path = _wrote(client, chat, home / name, raw)
    assert _get(client, chat, path).json()["viewer"] == viewer


def test_only_the_start_of_a_long_file_is_read(client, chat, home, monkeypatch):
    monkeypatch.setattr(file_preview, "TEXT_BYTES", 101)
    # Two-byte letters after one ASCII byte: the cut falls between them exactly
    # for 101 and inside one for 102.
    path = _wrote(client, chat, home / "long.log", ("a" + "é" * 5_000).encode())
    body = _content(client, chat, path)
    assert (body["text"], body["truncated"]) == ("a" + "é" * 50, True)
    monkeypatch.setattr(file_preview, "TEXT_BYTES", 102)
    assert _content(client, chat, path)["text"] == "a" + "é" * 50


def test_one_damaged_byte_does_not_hide_a_log(client, chat, home):
    path = _wrote(client, chat, home / "a.log", b"ok\n" + "é".encode() * 40 + b"\xff\n")
    assert _content(client, chat, path)["text"].startswith("ok\n")


def test_a_csv_is_a_table_that_says_what_it_left_out(client, chat, home, monkeypatch):
    monkeypatch.setattr(preview_parsers, "MAX_ROWS", 3)
    monkeypatch.setattr(preview_parsers, "MAX_COLUMNS", 2)
    rows = "name,note,extra\n" + '"Ann, B","two\nlines",x\n' * 5
    path = _wrote(client, chat, home / "a.csv", rows.encode())

    (table,) = _content(client, chat, path)["tables"]

    assert table["rows"] == [["name", "note"], ["Ann, B", "two\nlines"]] + [
        ["Ann, B", "two\nlines"]
    ]
    assert table["more_rows"] and table["more_columns"]


def test_a_semicolon_csv_splits_into_its_columns(client, chat, home):
    path = _wrote(client, chat, home / "de.csv", b"Name;Preis\nBrot;2,50\n")
    (table,) = _content(client, chat, path)["tables"]
    assert table["rows"] == [["Name", "Preis"], ["Brot", "2,50"]]


def test_a_workbook_shows_each_sheet(client, chat, home):
    openpyxl = pytest.importorskip("openpyxl")
    book = openpyxl.Workbook()
    book.active.title = "Costs"
    book.active.append(["Item", 3])
    book.create_sheet("Empty")
    out = io.BytesIO()
    book.save(out)
    path = _wrote(client, chat, home / "a.xlsx", out.getvalue())

    tables = _content(client, chat, path)["tables"]

    assert [(t["name"], t["rows"]) for t in tables] == [
        ("Costs", [["Item", "3"]]),
        ("Empty", []),
    ]


def test_word_and_powerpoint_show_their_text(client, chat, home):
    docx, pptx = pytest.importorskip("docx"), pytest.importorskip("pptx")
    letter, deck = docx.Document(), pptx.Presentation()
    letter.add_paragraph("Dear Sam")
    for title in ("One", "Two"):
        deck.slides.add_slide(deck.slide_layouts[5]).shapes.title.text = title
    letter.save(home / "a.docx")
    deck.save(home / "a.pptx")
    _answer(client, chat, home / "a.docx", home / "a.pptx")

    assert "Dear Sam" in _content(client, chat, home / "a.docx")["text"]
    slides = _content(client, chat, home / "a.pptx")
    assert (slides["format"], slides["text"]) == ("slides", "One\fTwo")


@pytest.mark.parametrize("name", ["a.docx", "a.xlsx", "a.pptx", "a.pdf"])
def test_a_damaged_file_says_so(client, chat, home, name):
    path = _wrote(client, chat, home / name, b"not really")
    assert _refusal(_get(client, chat, path, "/content")) == (415, "damaged")


def test_an_office_file_that_unpacks_huge_is_refused_unread(home, monkeypatch):
    monkeypatch.setattr(preview_parsers, "MAX_OFFICE_UNPACKED", 1_000)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", b"0" * 5_000)
    path = home / "bomb.docx"
    path.write_bytes(out.getvalue())
    with pytest.raises(preview_parsers.Refused) as refused:
        preview_parsers.read_office(str(path))
    assert (refused.value.status, refused.value.code) == (413, "too_large")


def test_a_workbook_sends_a_bounded_amount_of_text(home):
    openpyxl = pytest.importorskip("openpyxl")
    book = openpyxl.Workbook(write_only=True)
    for _ in range(10):
        sheet = book.create_sheet()
        for _ in range(400):
            sheet.append(["x" * 500] * 40)
    book.save(home / "wide.xlsx")

    sheets = preview_parsers.read_office(str(home / "wide.xlsx"))["tables"]
    sent = sum(len(c) for s in sheets for row in s["rows"] for c in row)
    assert sent < preview_parsers.MAX_TABLE_CHARS + 50 * 500
    assert len(sheets) == 10 and all(s["more_rows"] for s in sheets)


def test_slides_send_a_bounded_amount_of_text(home):
    pptx = pytest.importorskip("pptx")
    deck = pptx.Presentation()
    for _ in range(3):
        slide = deck.slides.add_slide(deck.slide_layouts[1])
        slide.placeholders[1].text = "x" * 400_000
    deck.save(home / "long.pptx")

    shown = preview_parsers.read_office(str(home / "long.pptx"))
    assert shown["truncated"] is True
    assert len(shown["text"]) <= preview_parsers.TEXT_CHARS + 3


def _slow_pdf():
    """A page that draws a form ten times, which draws a form ten times, and so on."""
    depth = 12
    objects = [
        "<</Type/Catalog/Pages 2 0 R>>",
        "<</Type/Pages/Kids[3 0 R]/Count 1>>",
        "<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 400]/Contents 4 0 R"
        "/Resources<</XObject<</F 5 0 R>>>>>>",
        "<</Length 5>>stream\n/F Do\nendstream",
    ]
    for n in range(depth):
        body = "0 0 9 9 re f" if n == depth - 1 else "/F Do " * 10
        inner = "" if n == depth - 1 else f"/XObject<</F {6 + n} 0 R>>"
        objects.append(
            "<</Type/XObject/Subtype/Form/BBox[0 0 300 400]"
            f"/Resources<<{inner}>>/Length {len(body)}>>stream\n{body}\nendstream"
        )
    out, offsets = "%PDF-1.4\n", []
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{n} 0 obj{body}endobj\n"
    table = "".join(f"{at:010} 00000 n \n" for at in offsets)
    return (
        f"{out}xref\n0 {len(objects) + 1}\n0000000000 65535 f \n{table}"
        f"trailer<</Size {len(objects) + 1}/Root 1 0 R>>\nstartxref\n{len(out)}\n%%EOF"
    ).encode()


def test_a_pdf_made_to_take_forever_is_ended_and_blocks_nothing_else(
    client, chat, home, monkeypatch
):
    pytest.importorskip("reportlab")
    slow = _wrote(client, chat, home / "slow.pdf", _slow_pdf())
    good = _wrote(client, chat, home / "good.pdf", _pdf(1))
    assert _content(client, chat, slow)["page_count"] == 1  # the reader is running

    monkeypatch.setattr(preview_parsers, "TIME_LIMIT_S", 2.0)
    started = time.monotonic()
    assert _refusal(_get(client, chat, slow, "/page", page=1)) == (413, "too_large")
    assert time.monotonic() - started < 8
    # Tried once: a page that scrolls past again is answered straight away.
    started = time.monotonic()
    assert _refusal(_get(client, chat, slow, "/page", page=1)) == (413, "too_large")
    assert time.monotonic() - started < 1

    monkeypatch.setattr(preview_parsers, "TIME_LIMIT_S", 60.0)
    assert _get(client, chat, good, "/page", page=1).status_code == 200


def test_a_file_that_takes_too_much_memory_is_ended(client, chat, home, monkeypatch):
    path = _wrote(client, chat, home / "slow.pdf", _slow_pdf())
    monkeypatch.setattr(preview_parsers, "MEMORY_LIMIT", 1)
    assert _refusal(_get(client, chat, path, "/page", page=1)) == (413, "too_large")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_a_named_pipe_never_holds_a_thread(client, chat, home):
    pipe = home / "report.txt"
    os.mkfifo(pipe)
    _answer(client, chat, pipe)
    assert _refusal(_get(client, chat, pipe)) == (400, "bad_path")
    with os.fdopen(artifacts.open_fd(pipe), "rb"):
        pass


def test_a_path_that_climbs_is_refused(client, chat, home):
    path = _wrote(client, chat, home / "notes.txt", b"x")
    climbing = f"{home}{os.sep}link{os.sep}..{os.sep}{path.name}"
    assert _refusal(_get(client, chat, climbing)) == (400, "bad_path")


# ── PDF pages ────────────────────────────────────────────────────────────────


def test_a_pdf_is_drawn_one_page_at_a_time(client, chat, home):
    pytest.importorskip("reportlab")
    path = _wrote(client, chat, home / "a.pdf", _pdf())

    body = _content(client, chat, path)
    assert (body["format"], body["page_count"]) == ("pages", 2)
    assert body["pages"] == [[300, 400], [300, 400]]

    resp = _get(client, chat, path, "/page", page=2, width=600)
    assert resp.headers["content-type"] == "image/png"
    assert Image.open(io.BytesIO(resp.content)).size == (600, 800)
    assert _refusal(_get(client, chat, path, "/page", page=3)) == (404, "no_page")
    assert _refusal(_get(client, chat, path, "/page", page=0)) == (404, "no_page")


def test_a_page_is_never_drawn_past_the_pixel_limit(home, monkeypatch):
    pytest.importorskip("reportlab")
    monkeypatch.setattr(preview_parsers, "MAX_PAGE_PIXELS", 30_000)
    (home / "a.pdf").write_bytes(_pdf(1))
    page = preview_parsers.draw_page(str(home / "a.pdf"), 1, 999_999)
    width, height = Image.open(io.BytesIO(page)).size
    assert width * height < 31_000


def test_only_a_pdf_has_pages(client, chat, home):
    path = _wrote(client, chat, home / "a.txt", b"x")
    assert _refusal(_get(client, chat, path, "/page", page=1)) == (415, "not_pdf")


# ── Sound and video ──────────────────────────────────────────────────────────


def test_media_is_served_in_the_parts_a_player_asks_for(client, chat, home):
    path = _wrote(client, chat, home / "a.mp3", bytes(range(100)))

    whole = _get(client, chat, path, "/media")
    assert (whole.status_code, len(whole.content)) == (200, 100)
    assert whole.headers["accept-ranges"] == "bytes"
    assert whole.headers["content-security-policy"].startswith("sandbox;")
    assert whole.headers["x-content-type-options"] == "nosniff"

    def part(spec):
        return _get(client, chat, path, "/media", headers={"Range": spec})

    middle = part("bytes=10-19")
    assert (middle.status_code, middle.content) == (206, bytes(range(10, 20)))
    assert middle.headers["content-range"] == "bytes 10-19/100"
    assert part("bytes=95-").content == bytes(range(95, 100))
    assert part("bytes=-5").content == bytes(range(95, 100))
    assert part("bytes=90-500").headers["content-range"] == "bytes 90-99/100"
    past = part("bytes=100-")
    assert (past.status_code, past.headers["content-range"]) == (416, "bytes */100")
    for odd in ("bytes=5-1", "lines=1-2", "bytes=a-b", "bytes=0-1,3-4"):
        assert part(odd).status_code == 200


def test_media_serves_nothing_a_browser_could_run(client, chat, home):
    for name in ("a.html", "a.svg", "a.pdf", "a.js", "a.txt"):
        path = _wrote(client, chat, home / name, b"<script>alert(1)</script>")
        assert _refusal(_get(client, chat, path, "/media")) == (415, "not_media")


# ── Following the file ───────────────────────────────────────────────────────


def test_a_change_and_a_deletion_are_noticed_without_reading_the_file(home):
    path = home / "big.log"
    path.write_bytes(b"one")
    first = file_preview.state_of(path)
    assert first["version"] == file_preview.describe(path)["version"]
    path.write_bytes(b"three")
    second = file_preview.state_of(path)
    assert second["type"] == "changed" and second["version"] != first["version"]
    path.unlink()
    assert file_preview.state_of(path) == {"type": "deleted"}


def test_more_pictures_are_served_as_pictures(client, chat, home):
    for name, fmt, media_type in (
        ("a.bmp", "BMP", "image/bmp"),
        ("a.ico", "ICO", "image/x-icon"),
        ("a.jpg", "MPO", "image/jpeg"),
    ):
        out = io.BytesIO()
        Image.new("RGB", (16, 16), "red").save(out, fmt)
        path = _wrote(client, chat, home / name, out.getvalue())
        resp = client.get(
            f"/api/sessions/{chat}/artifacts/image", params={"path": str(path)}
        )
        assert resp.status_code == 200, (name, resp.text)
        assert resp.headers["content-type"] == media_type


def test_a_program_named_txt_is_refused_as_not_text_then_has_no_preview(
    client, chat, home
):
    raw = bytes(range(256)) * 20
    path = _wrote(client, chat, home / "mystery.txt", raw)
    opened = client.get(
        f"/api/sessions/{chat}/artifacts/content", params={"path": str(path)}
    )
    assert _refusal(opened) == (415, "not_text")
    assert _get(client, chat, path).json()["viewer"] == "none"
