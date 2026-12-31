# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A page whose image inventory cannot be read is not a page with no images.

`count_images_in_page` swallowed a resolution failure and returned `(False, 0)`
— identical to a text-only page. That boolean is the only gate on the vision
path, so a damaged page was never extracted, never reported, and contributed an
empty chunk indistinguishable from a genuinely blank one. The user got an answer
quietly missing whatever the page held (#3551).

No Lemonade server and no real PDF required — the pypdf page object is a
mapping, so a stand-in that raises on resource access reproduces the condition
exactly.
"""

from __future__ import annotations

import json
import zlib
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from pypdf import PdfReader, apply_configuration
from pypdf.errors import LimitReachedError, PdfStreamError
from pypdf.generic import ContentStream

from gaia.llm.vlm_client import VLMExtractionError
from gaia.rag.pdf_utils import (
    PdfPageInspectionError,
    _inflate,
    _whole_operators,
    count_images_in_page,
    damaged_pages_note,
    page_ranges,
    pdf_parse_limits,
    take_out_lost_pages,
)
from gaia.rag.sdk import (
    RAGSDK,
    CorruptedPDFError,
    IndexingStopped,
    PDFExtractionError,
    RAGConfig,
)


class _Page(dict):
    """A pypdf-like page. `resources` may be a value or an exception to raise."""

    def __init__(self, resources):
        super().__init__()
        self._resources = resources

    def get(self, key, default=None):
        if key == "/Resources":
            if isinstance(self._resources, Exception):
                raise self._resources
            return self._resources
        return super().get(key, default)

    def __getitem__(self, key):
        if key == "/Resources":
            if isinstance(self._resources, Exception):
                raise self._resources
            return self._resources
        return super().__getitem__(key)


class _Xobject(dict):
    def get_object(self):
        return self


def _page_with_images(count):
    xobj = _Xobject({f"/Im{i}": {"/Subtype": "/Image"} for i in range(count)})
    return _Page({"/XObject": xobj})


class TestInspectionIsThreeStateNotTwo:
    def test_a_page_with_images_is_counted(self):
        assert count_images_in_page(_page_with_images(3)) == (True, 3)

    def test_a_text_only_page_reports_no_images(self):
        assert count_images_in_page(_Page({})) == (False, 0)

    def test_a_non_image_xobject_is_not_counted(self):
        xobj = _Xobject({"/Fm0": {"/Subtype": "/Form"}})
        assert count_images_in_page(_Page({"/XObject": xobj})) == (False, 0)

    def test_an_unreadable_page_raises_rather_than_reporting_none(self):
        """The whole bug: this used to be indistinguishable from (False, 0)."""
        damaged = _Page(ValueError("broken xref"))

        with pytest.raises(PdfPageInspectionError):
            count_images_in_page(damaged, page_num=4)

    def test_the_error_names_the_page_and_the_cause(self):
        damaged = _Page(ValueError("broken xref"))

        with pytest.raises(PdfPageInspectionError) as excinfo:
            count_images_in_page(damaged, page_num=4)

        assert excinfo.value.page_num == 4
        assert "page 4" in str(excinfo.value)
        assert "broken xref" in str(excinfo.value)
        assert isinstance(excinfo.value.__cause__, ValueError)


class TestAnUnreadablePageStillGetsATry:
    """The inventory comes from pypdf; the extraction comes from PDFium.

    A page pypdf cannot inspect may still extract fine, so "unknown" has to
    mean "attempt it", not "skip it" — which is what `(False, 0)` meant.
    """

    def test_extraction_does_not_reuse_the_page_object_that_failed(self):
        """Guards the reasoning above: if these ever unify, revisit the fix.

        The extractor takes a *path* and reopens the document itself, so it
        never touches the pypdf page whose resources could not be resolved.
        Asserted on the signature rather than the body, so editing a comment in
        that function does not break this.
        """
        import inspect

        from gaia.rag import pdf_utils

        signature = inspect.signature(pdf_utils.extract_images_from_page_pdfium)
        assert list(signature.parameters) == ["pdf_path", "page_num"]


# ============================================================================
# The indexer: a degraded page is recorded, not quietly blank
# ============================================================================


class TestTheIndexerRecordsWhatItCouldNotRead:
    """`_extract_text_from_pdf` is driven with a stubbed reader and VLM.

    The point is the bookkeeping, not the PDF parsing: a page that could not be
    inspected has to reach the caller as *named* and possibly incomplete.
    """

    @staticmethod
    def _sdk():
        from gaia.rag.sdk import RAGSDK, RAGConfig

        sdk = RAGSDK.__new__(RAGSDK)
        sdk.config = RAGConfig(show_stats=False)
        sdk.log = __import__("logging").getLogger("test-rag")
        return sdk

    @pytest.fixture(autouse=True)
    def _stub_pdf_on_disk(self, tmp_path):
        """The reader is stubbed, but the path still has to exist."""
        self._pdf = tmp_path / "doc.pdf"
        self._pdf.write_bytes(b"%PDF-1.4\n")

    def _run(self, mocker, pages, inspect_results):
        """Extract over *pages*, with count_images_in_page scripted."""
        sdk = self._sdk()

        reader = mocker.MagicMock()
        reader.pages = pages
        reader.is_encrypted = False
        mocker.patch("gaia.rag.sdk.PdfReader", return_value=reader)

        vlm = mocker.MagicMock()
        vlm.check_availability.return_value = True
        vlm.extract_from_page_images.return_value = []
        mocker.patch("gaia.llm.VLMClient", return_value=vlm)
        mocker.patch(
            "gaia.rag.pdf_utils.count_images_in_page", side_effect=inspect_results
        )
        mocker.patch(
            "gaia.rag.pdf_utils.extract_images_from_page_pdfium", return_value=[]
        )
        return sdk._extract_text_from_pdf(str(self._pdf))

    @staticmethod
    def _text_page(mocker, text):
        page = mocker.MagicMock()
        page.extract_text.return_value = text
        return page

    def test_a_damaged_page_is_named_in_the_metadata(self, mocker):
        pages = [
            self._text_page(mocker, "page one text"),
            self._text_page(mocker, "page two text"),
        ]
        _, total, metadata = self._run(
            mocker,
            pages,
            [(False, 0), PdfPageInspectionError("broken xref", 2)],
        )

        assert total == 2
        assert metadata["degraded_pages"] == [2]
        assert metadata["pdf_status"] == "degraded"

    def test_a_clean_document_is_not_marked_degraded(self, mocker):
        pages = [self._text_page(mocker, "all fine")]
        _, _, metadata = self._run(mocker, pages, [(False, 0)])

        assert metadata["pdf_status"] == "readable"
        assert "degraded_pages" not in metadata

    def test_a_cancelled_wait_for_the_vision_model_stops_the_pdf(self, mocker):
        """Cancel during a page's vision wait is a stop, not a page warning."""
        from gaia.daemon.broker_client import LeaseWaitCancelled

        sdk = self._sdk()
        reader = mocker.MagicMock()
        reader.pages = [
            self._text_page(mocker, "page one"),
            self._text_page(mocker, "two"),
        ]
        reader.is_encrypted = False
        mocker.patch("gaia.rag.sdk.PdfReader", return_value=reader)
        vlm = mocker.MagicMock()
        vlm.check_availability.return_value = True
        vlm.extract_from_page_images.side_effect = LeaseWaitCancelled("stopped")
        mocker.patch("gaia.llm.VLMClient", return_value=vlm)
        mocker.patch("gaia.rag.pdf_utils.count_images_in_page", return_value=(True, 1))
        mocker.patch(
            "gaia.rag.pdf_utils.extract_images_from_page_pdfium",
            return_value=[{"image_bytes": b"x", "width": 1, "height": 1, "size_kb": 1}],
        )

        with pytest.raises(LeaseWaitCancelled):
            sdk._extract_text_from_pdf(str(self._pdf))
        assert vlm.extract_from_page_images.call_count == 1

    def test_text_that_cannot_be_read_costs_only_its_own_page(self, mocker):
        pages = [self._text_page(mocker, f"text of page {n}") for n in (1, 2, 3)]
        pages[1].extract_text.side_effect = PdfStreamError("bad Ascii85 data")

        full_text, total, metadata = self._run(mocker, pages, [(False, 0)] * 3)

        assert total == 3
        assert "text of page 1" in full_text
        assert "[Page 3]\ntext of page 3" in full_text
        assert metadata["degraded_pages"] == [2]
        assert "page 2 is damaged" in metadata["page_warnings"][2]
        assert "bad Ascii85 data" in metadata["page_warnings"][2]

    def test_only_damaged_and_blank_pages_is_not_called_a_scan(self, mocker):
        pages = [self._text_page(mocker, ""), self._text_page(mocker, "")]
        pages[0].extract_text.side_effect = PdfStreamError("bad Ascii85 data")

        with pytest.raises(CorruptedPDFError, match="page 1 is damaged"):
            self._run(mocker, pages, [(False, 0)] * 2)

    def test_a_parsing_limit_still_refuses_the_file(self, mocker):
        pages = [self._text_page(mocker, "one"), self._text_page(mocker, "two")]
        pages[1].extract_text.side_effect = LimitReachedError("too big")

        with pytest.raises(PDFExtractionError, match="too complex"):
            self._run(mocker, pages, [(False, 0)] * 2)

    def test_a_damaged_page_still_has_its_text_indexed(self, mocker):
        """The text pypdf *could* read is not thrown away with the inventory."""
        pages = [self._text_page(mocker, "text that did extract")]
        full_text, _, _ = self._run(
            mocker, pages, [PdfPageInspectionError("broken xref", 1)]
        )

        assert "text that did extract" in full_text


# ============================================================================
# The report has to reach a caller, not just the log
# ============================================================================


class TestTheDegradedReportReachesTheCaller:
    """The first version assembled this and dropped it two layers down.

    `_extract_text_from_file` copied only `vlm_pages`/`total_images`, and the
    index step then hardcoded `pdf_status = "readable"`. The extractor's return
    value looked right, so tests that inspected it passed while nothing a
    caller sees ever changed. These go through the layers that were broken.
    """

    @staticmethod
    def _sdk():
        from gaia.rag.sdk import RAGSDK, RAGConfig

        sdk = RAGSDK.__new__(RAGSDK)
        sdk.config = RAGConfig(show_stats=False)
        sdk.log = __import__("logging").getLogger("test-rag")
        return sdk

    def test_extract_text_from_file_carries_the_status_up(self, mocker, tmp_path):
        sdk = self._sdk()
        pdf = tmp_path / "doc.pdf"
        pdf.write_bytes(b"%PDF-1.4\n")
        mocker.patch.object(
            sdk,
            "_extract_text_from_pdf",
            return_value=(
                "some text",
                3,
                {
                    "vlm_pages": 0,
                    "total_images": 0,
                    "pdf_status": "degraded",
                    "degraded_pages": [2],
                    "page_warnings": {2: "could not read the image inventory"},
                },
            ),
        )

        _, metadata = sdk._extract_text_from_file(str(pdf))

        assert metadata["pdf_status"] == "degraded"
        assert metadata["degraded_pages"] == [2]
        assert metadata["page_warnings"] == {2: "could not read the image inventory"}

    def test_a_clean_pdf_still_reports_readable(self, mocker, tmp_path):
        sdk = self._sdk()
        pdf = tmp_path / "doc.pdf"
        pdf.write_bytes(b"%PDF-1.4\n")
        mocker.patch.object(
            sdk,
            "_extract_text_from_pdf",
            return_value=("text", 1, {"vlm_pages": 0, "total_images": 0}),
        )

        _, metadata = sdk._extract_text_from_file(str(pdf))

        assert metadata["pdf_status"] == "readable"
        assert "degraded_pages" not in metadata

    def test_the_index_step_does_not_overwrite_degraded_with_readable(self):
        """It hardcoded "readable" for every successful .pdf index."""
        import inspect

        from gaia.rag.sdk import RAGSDK

        source = inspect.getsource(RAGSDK._index_document)
        assert 'stats["pdf_status"] = "readable"' not in source
        assert 'file_metadata.get("pdf_status"' in source

    def test_the_page_warning_is_not_written_somewhere_nothing_reads(self):
        """`pages_data` is local — a key there would be a record nobody sees."""
        import inspect

        from gaia.rag.sdk import RAGSDK

        source = inspect.getsource(RAGSDK._read_pdf_text)
        assert '"extraction_warning"' not in source
        assert "page_warnings[i]" in source


# ============================================================================
# A page whose own entry is broken, in a real file
# ============================================================================

PAGE = (
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
    "/Resources << /Font << /F1 3 0 R >> >> /Contents {} 0 R >>"
)
UNPARSEABLE = "?? not a page ??"
MISSING = None


def _write_pdf(path, entries, count=None, first_contents=None, extra=None):
    """A PDF with one page per *entries* item: its text, UNPARSEABLE or MISSING.

    *first_contents* replaces page 1's ``/Contents``; *extra* adds objects by number.
    """
    kids = [4 + 2 * n for n in range(len(entries))]
    objects = {
        1: "<< /Type /Catalog /Pages 2 0 R >>",
        2: f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] "
        f"/Count {len(entries) if count is None else count} >>",
        3: "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    }
    for kid, entry in zip(kids, entries):
        if entry is MISSING:
            continue
        if entry == UNPARSEABLE:
            objects[kid] = entry
            continue
        content = f"BT /F1 12 Tf 72 700 Td ({entry}) Tj ET"
        objects[kid] = PAGE.format(kid + 1)
        objects[kid + 1] = f"<< /Length {len(content)} >>\nstream\n{content}\nendstream"
    if first_contents is not None:
        objects[4] = objects[4].replace("5 0 R", first_contents)
    objects.update(extra or {})
    return _write_objects(path, objects)


def _write_objects(path, objects):
    """A PDF file made of *objects*, ``{number: body}``; number 1 is the catalog."""
    data = b"%PDF-1.4\n"
    size = max(objects) + 1
    table = ["0000000000 65535 f "] * size
    for number, body in sorted(objects.items()):
        table[number] = f"{len(data):010d} 00000 n "
        data += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = "\n".join(table)
    data += (
        f"xref\n0 {size}\n{xref}\ntrailer\n<< /Size {size} /Root 1 0 R >>\n"
        f"startxref\n{len(data)}\n%%EOF\n"
    ).encode("ascii")
    path.write_bytes(data)
    return path


def _index(tmp_path, pdf, sdk=None, *, read_images=None, vision_up=True):
    """Index *pdf* in *sdk*, or in a new session that shares the cache folder."""
    if sdk is None:
        with patch("gaia.rag.sdk.AgentSDK"):
            sdk = RAGSDK(
                RAGConfig(
                    cache_dir=str(tmp_path / "cache"),
                    allowed_paths=[str(tmp_path)],
                    vlm_model="vision-model",
                )
            )
        sdk._load_embedder = lambda: None
        sdk._encode_texts = lambda texts, **kw: np.ones((len(texts), 8), "float32")
        sdk._get_hmac_key = lambda: b"test-index-key" * 3
    vlm = MagicMock()
    vlm.check_availability.return_value = vision_up
    vlm.extract_from_page_images.side_effect = read_images
    with (
        patch("gaia.llm.VLMClient", return_value=vlm),
        patch("gaia.rag.sdk.resident_vision_model", return_value="vision-model"),
    ):
        return sdk.index_document(str(pdf)), sdk


@pytest.mark.parametrize("broken", [UNPARSEABLE, MISSING])
def test_a_broken_page_entry_costs_only_its_own_page(tmp_path, broken):
    pdf = _write_pdf(tmp_path / "r.pdf", ["first text", broken, "third text"])

    result, sdk = _index(tmp_path, pdf)

    assert result["success"], result
    assert result["num_pages"] == 3
    assert result["damaged_pages"] == [2]
    assert result["damaged_pages_note"] == "Page 2 is damaged and couldn't be read."
    text = sdk.file_metadata[str(pdf.absolute())]["full_text"]
    assert "[Page 1]\nfirst text" in text
    assert "[Page 3]\nthird text" in text


def test_the_page_count_sizes_a_lost_group_and_drops_a_dangling_entry(tmp_path):
    pages = [MISSING, "last text"]

    group, _ = _index(tmp_path, _write_pdf(tmp_path / "group.pdf", pages, count=4))
    dangling, _ = _index(tmp_path, _write_pdf(tmp_path / "one.pdf", pages, count=1))

    assert group["num_pages"] == 4
    assert group["damaged_pages"] == [1, 2, 3]
    assert "Pages 1-3 are damaged" in group["damaged_pages_note"]
    assert dangling["num_pages"] == 1
    assert "damaged_pages" not in dangling


def test_lost_groups_share_one_limit_for_the_whole_document(tmp_path, monkeypatch):
    monkeypatch.setattr("gaia.rag.pdf_utils._MAX_LOST_PAGES", 10)
    content = "BT /F1 12 Tf 72 700 Td (last text) Tj ET"
    pdf = _write_objects(
        tmp_path / "r.pdf",
        {
            1: "<< /Type /Catalog /Pages 2 0 R >>",
            2: "<< /Type /Pages /Kids [4 0 R 4 0 R 4 0 R 6 0 R] /Count 25 >>",
            3: "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            4: "<< /Type /Pages /Parent 2 0 R /Kids [5 0 R] /Count 8 >>",
            6: PAGE.format(7),
            7: f"<< /Length {len(content)} >>\nstream\n{content}\nendstream",
        },
    )

    with pdf_parse_limits():
        reader = PdfReader(str(pdf))
        lost = take_out_lost_pages(reader)

        # One page for each listing of the group, and 10 more between them.
        assert lost == list(range(1, 14))
        assert len(reader.pages) == 1


def test_a_file_with_only_broken_page_entries_fails(tmp_path):
    pdf = _write_pdf(tmp_path / "r.pdf", [UNPARSEABLE, MISSING])

    result, _ = _index(tmp_path, pdf)

    assert not result["success"]
    assert result["pdf_status"] == "corrupted"


def test_the_cache_and_an_indexed_file_still_name_the_damaged_page(tmp_path):
    pdf = _write_pdf(tmp_path / "r.pdf", ["first text", UNPARSEABLE, "third text"])
    _, sdk = _index(tmp_path, pdf)

    again, _ = _index(tmp_path, pdf, sdk)
    cached, _ = _index(tmp_path, pdf)

    assert again["already_indexed"]
    assert again["damaged_pages"] == [2]
    assert cached["from_cache"]
    assert cached["damaged_pages"] == [2]


def test_an_undamaged_file_reports_no_damaged_pages(tmp_path):
    pdf = _write_pdf(tmp_path / "r.pdf", ["first text", "second text"])

    result, _ = _index(tmp_path, pdf)

    assert result["num_pages"] == 2
    assert "damaged_pages" not in result
    assert "damaged_pages_note" not in result


BAD_ASCII85 = "9jqo^{BlbD-BleB1DJ+*~>"


# The same table as PartsOfAPagesContent in cpp/tests/test_pdf_text.cpp: both
# readers must agree. 5 is page 1's text, 20 a damaged stream, 21 null, 22 a number.
@pytest.mark.parametrize(
    "contents, text_read, damaged",
    [
        ("[5 0 R null]", True, False),
        ("[null 5 0 R]", True, False),
        ("[5 0 R 99 0 R]", True, False),
        ("[5 0 R 21 0 R]", True, False),
        ("[]", False, False),
        ("[null]", False, False),
        ("null", False, False),
        ("[99 0 R]", False, True),
        ("99 0 R", False, True),
        ("[5 0 R 20 0 R]", True, True),
        ("[20 0 R null]", False, True),
        ("[5 0 R 22 0 R]", True, True),
    ],
)
def test_parts_of_a_pages_content(tmp_path, contents, text_read, damaged):
    pdf = _write_pdf(
        tmp_path / "r.pdf",
        ["first text", "second text"],
        first_contents=contents,
        extra={
            20: f"<< /Length {len(BAD_ASCII85)} /Filter /ASCII85Decode >>\n"
            f"stream\n{BAD_ASCII85}\nendstream",
            21: "null",
            22: "42",
        },
    )

    result, sdk = _index(tmp_path, pdf)

    assert result["success"], result
    text = sdk.file_metadata[str(pdf.absolute())]["full_text"]
    assert ("first text" in text) == text_read
    unread = damaged and not text_read
    assert result.get("damaged_pages", []) == ([1] if unread else [])
    partly_read = damaged and text_read
    assert result.get("partly_read_pages", []) == ([1] if partly_read else [])
    assert "[Page 2]\nsecond text" in text


# The same file as TextLostInsideAFilterIsReported in cpp/tests/test_pdf_text.cpp:
# both readers must agree.
CONTENT_CASES = json.loads(
    (
        Path(__file__).parents[2] / "fixtures" / "rag" / "damaged_page_content.json"
    ).read_text(encoding="utf-8")
)["cases"]


def _stream(data, filters=""):
    """A stream object holding *data*, with one character for each byte."""
    entry = f"/Filter {filters}" if filters else ""
    return f"<< /Length {len(data)} {entry} >>\nstream\n{data}\nendstream"


def _case_stream(case):
    return _stream(bytes.fromhex(case["hex"]).decode("latin-1"), case["filter"])


@pytest.mark.parametrize("as_form", [False, True], ids=["content", "form"])
@pytest.mark.parametrize("case", CONTENT_CASES, ids=[c["name"] for c in CONTENT_CASES])
def test_text_lost_inside_a_filter_is_reported(tmp_path, case, as_form):
    content = _case_stream(case)
    extra = {4: PAGE.format(20), 20: content}
    if as_form:
        # Page 2 lists the damaged form too, but does not draw it.
        page = PAGE.replace("/Font", "/XObject << /X1 20 0 R >> /Font", 1)
        form = "<< /Type /XObject /Subtype /Form /Resources << /Font << /F1 3 0 R >> >>"
        extra = {
            4: page.format(21),
            6: page.format(7),
            20: content.replace("<<", form, 1),
            21: _stream("/X1 Do"),
        }
    pdf = _write_pdf(tmp_path / "r.pdf", ["first text", "second text"], extra=extra)

    result, sdk = _index(tmp_path, pdf)

    assert result["success"], result
    text = sdk.file_metadata[str(pdf.absolute())]["full_text"]
    page = text.split("[Page 2]")[0]
    assert ("First" in page) == (case["text"] in ("all", "part")), page
    if case["text"] == "all":
        assert "Last" in page
    unread, partly = case["text"] == "none", case["text"] == "part"
    assert result.get("damaged_pages", []) == ([1] if unread else [])
    assert result.get("partly_read_pages", []) == ([1] if partly else [])
    assert ("damaged_pages_note" in result) == (unread or partly)
    assert "second text" in text


@pytest.mark.parametrize("page_uses_it", [True, False])
def test_a_damaged_character_map_is_reported_on_the_pages_that_use_it(
    tmp_path, page_uses_it
):
    cmap = "".join(f"<{n:04X}> <{n + 0x40:04X}>\n" for n in range(1, 27))
    cmap = f"26 beginbfchar\n{cmap}endbfchar"
    cut = zlib.compress(cmap.encode())
    cut = cut[: len(cut) // 2]
    page = PAGE.replace("/F1 3 0 R", "/F1 3 0 R /F2 21 0 R")
    pdf = _write_pdf(
        tmp_path / "r.pdf",
        ["first text", "second text"],
        extra={
            4: page.format(20 if page_uses_it else 5),
            6: page.format(7),
            20: _stream("BT /F2 12 Tf 72 700 Td <000100020003> Tj ET"),
            21: "<< /Type /Font /Subtype /Type0 /BaseFont /X /Encoding /Identity-H "
            "/DescendantFonts [22 0 R] /ToUnicode 23 0 R >>",
            22: "<< /Type /Font /Subtype /CIDFontType2 /BaseFont /X /DW 600 >>",
            23: _stream(cut.decode("latin-1"), "/FlateDecode"),
        },
    )

    result, _ = _index(tmp_path, pdf)

    named = result.get("damaged_pages", []) + result.get("partly_read_pages", [])
    assert named == ([1] if page_uses_it else [])


@pytest.mark.parametrize("level", [0, 1, 9])
@pytest.mark.parametrize("strategy", [zlib.Z_DEFAULT_STRATEGY, zlib.Z_FIXED])
def test_flate_data_cut_anywhere_keeps_the_text_before_the_cut(level, strategy):
    content = b"".join(
        b"(Row %d is due in week %d) Tj " % (n, n % 7) for n in range(80)
    )
    packer = zlib.compressobj(level, strategy=strategy)
    data = packer.compress(content) + packer.flush()

    for cut in range(len(data)):
        kept, ending = _inflate(data[:cut])
        assert content.startswith(kept), cut
        assert ending == "damaged" or not cut or kept == content, cut


@pytest.mark.parametrize("where", ["listed", "page", "nested"])
@pytest.mark.parametrize("resource", ["form", "font"])
def test_only_using_an_oversized_resource_reports_a_limit(tmp_path, resource, where):
    # Keep the document small by lowering the library's limit for this read.
    page = PAGE.replace("/F1 3 0 R", "/F1 3 0 R /F2 22 0 R")
    page = page.replace("/Font", "/XObject << /X1 21 0 R >> /Font", 1)
    text = "BT /F1 12 Tf 72 700 Td (Good text) Tj ET"
    draw = "/X1 Do" if resource == "form" else "BT /F2 12 Tf (More) Tj ET"
    if where == "page":
        text += " " + draw
    if where == "nested":
        page = page.replace("/X1 21 0 R", "/X1 21 0 R /Outer 24 0 R")
        text += " /Outer Do"
    drawing = b"q Q " * 50 if resource == "form" else b"q Q"
    cmap = b"% font map\n" * 20 if resource == "font" else b"% map"
    form = _stream(zlib.compress(drawing).decode("latin-1"), "/FlateDecode")
    pdf = _write_pdf(
        tmp_path / "r.pdf",
        ["first text", "second text"],
        extra={
            # The first page lists both resources without using them.
            4: page.format(5),
            6: page.format(20),
            20: _stream(text),
            21: form.replace("<<", "<< /Type /XObject /Subtype /Form", 1),
            22: "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /ToUnicode 23 0 R >>",
            23: _stream(zlib.compress(cmap).decode("latin-1"), "/FlateDecode"),
            24: _stream(draw).replace(
                "<<",
                "<< /Type /XObject /Subtype /Form /Resources << "
                "/Font << /F2 22 0 R >> /XObject << /X1 21 0 R >> >>",
                1,
            ),
        },
    )
    with apply_configuration(zlib_maximum_output_length=128):
        result, sdk = _index(tmp_path, pdf)

    assert "damaged_pages" not in result
    assert "partly_read_pages" not in result
    if where != "listed":
        assert not result["success"], result
        assert "too complex" in result["error"]
        assert "128 bytes" in result["error"]
    else:
        assert result["success"], result
        assert "Good text" in sdk.file_metadata[str(pdf.absolute())]["full_text"]


def test_a_damaged_tail_preserves_the_original_text_bytes():
    # A custom font may assign an unrelated glyph to each character code.
    raw = b"BT /F1 12 Tf <804120FE00> Tj (Next line is cut"
    content = ContentStream(None, None)
    content.set_data(_whole_operators(raw))
    commands = content.operations
    assert commands[-1][1] == b"Tj"
    assert commands[-1][0][0].original_bytes == bytes.fromhex("804120FE00")


@pytest.mark.parametrize("drawn", [False, True], ids=["listed", "drawn"])
@pytest.mark.parametrize(
    "data, filters",
    [
        (b"\x09" + b"q Q " * 5, "/FlateDecode /DecodeParms << /Predictor 15 >>"),
        (b"q Q", "/FlateDecode /DecodeParms << /Predictor /X >>"),
    ],
    ids=["bad predictor row", "bad parameters"],
)
def test_an_unreadable_form_costs_the_page_no_other_text(
    tmp_path, data, filters, drawn
):
    form = _stream(zlib.compress(data).decode("latin-1"), filters)
    pdf = _write_pdf(
        tmp_path / "r.pdf",
        ["first text", "second text"],
        extra={
            4: PAGE.replace("/Font", "/XObject << /X1 21 0 R >> /Font", 1).format(20),
            20: _stream("BT /F1 12 Tf 72 700 Td (Good text) Tj ET" + " /X1 Do" * drawn),
            21: form.replace("<<", "<< /Type /XObject /Subtype /Form", 1),
        },
    )

    result, sdk = _index(tmp_path, pdf)

    assert result["success"], result
    assert "Good text" in sdk.file_metadata[str(pdf.absolute())]["full_text"]
    assert "damaged_pages" not in result
    assert result.get("partly_read_pages", []) == ([1] if drawn else [])


@pytest.mark.parametrize("drawn", [False, True], ids=["listed", "drawn"])
def test_a_damaged_font_in_a_form_is_not_the_pages_font_of_that_name(tmp_path, drawn):
    pdf = _write_pdf(
        tmp_path / "r.pdf",
        ["first text", "second text"],
        extra={
            4: PAGE.replace("/Font", "/XObject << /X1 21 0 R >> /Font", 1).format(20),
            20: _stream("/X1 Do " * drawn + "BT /F1 12 Tf 72 700 Td (Good text) Tj ET"),
            21: _stream("BT /F1 12 Tf 72 600 Td (In form) Tj ET").replace(
                "<<",
                "<< /Type /XObject /Subtype /Form /Resources << /Font << /F1 22 0 R >> >>",
                1,
            ),
            22: "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /ToUnicode 23 0 R >>",
            23: _stream("damaged", "/FlateDecode"),
        },
    )

    result, _ = _index(tmp_path, pdf)

    assert result.get("partly_read_pages", []) == ([1] if drawn else [])


def test_a_saved_pdf_with_a_partly_read_page_is_read_again(tmp_path):
    half = next(c for c in CONTENT_CASES if c["name"] == "flate cut in half")
    pdf = _write_pdf(
        tmp_path / "r.pdf",
        ["first text", "second text"],
        first_contents="20 0 R",
        extra={20: _case_stream(half)},
    )
    older = ("[Page 1]\n\n\n[Page 2]\nsecond text", {"num_pages": 2})
    with patch.object(RAGSDK, "_extract_text_from_file", return_value=older):
        _index(tmp_path, pdf)

    result, _ = _index(tmp_path, pdf)
    cached, _ = _index(tmp_path, pdf)

    assert not result.get("from_cache")
    assert result["partly_read_pages"] == [1]
    assert result["damaged_pages_note"] == "Page 1 is damaged and only partly read."
    assert cached["from_cache"]
    assert cached["partly_read_pages"] == [1]


def test_a_file_saved_before_damaged_pages_were_named_is_read_again(tmp_path):
    pdf = _write_pdf(tmp_path / "r.pdf", ["first text", MISSING, "third text"])
    older = ("[Page 1]\nfirst text\n\n[Page 2]\nthird text", {"num_pages": 2})
    with patch.object(RAGSDK, "_extract_text_from_file", return_value=older):
        _index(tmp_path, pdf)

    result, sdk = _index(tmp_path, pdf)

    assert not result.get("from_cache")
    assert result["damaged_pages"] == [2]
    text = sdk.file_metadata[str(pdf.absolute())]["full_text"]
    assert "[Page 3]\nthird text" in text
    assert _index(tmp_path, pdf)[0]["from_cache"]


def test_saved_captions_follow_their_page_past_a_lost_one(tmp_path):
    pdf = _write_pdf(tmp_path / "r.pdf", ["first text", MISSING, "third text"])
    with patch("gaia.rag.sdk.AgentSDK"):
        sdk = RAGSDK(RAGConfig(cache_dir=str(tmp_path / "cache")))
    captions = [{"image_num": 1, "text": "Saved chart"}]
    page = sdk._merge_page_texts("third text", captions, 2)
    older = (
        f"[Page 1]\nfirst text\n\n[Page 2]\n{page}",
        {"num_pages": 2, "vlm_pages": 1, "total_images": 1},
    )
    with patch.object(RAGSDK, "_extract_text_from_file", return_value=older):
        _index(tmp_path, pdf)

    # The picture cannot be read again. Keep its saved caption on the right page.
    result, sdk = _index(tmp_path, pdf)

    assert not result.get("from_cache")
    assert result["damaged_pages"] == [2]
    text = sdk.file_metadata[str(pdf.absolute())]["full_text"]
    assert text.count("Saved chart") == 1
    assert "[Page 3] ### 🖼️ IMAGE 1" in text
    assert "[Page 2] ###" not in text
    assert _index(tmp_path, pdf)[0]["from_cache"]


@pytest.mark.parametrize("image_pages", [0, 1])
def test_a_healthy_saved_pdf_is_checked_once_without_a_second_read(
    tmp_path, image_pages
):
    pdf = _write_pdf(tmp_path / "r.pdf", ["unmodified text"])
    older = (
        "[Page 1]\nsaved text",
        {"num_pages": 1, "vlm_pages": image_pages, "total_images": image_pages},
    )
    with patch.object(RAGSDK, "_extract_text_from_file", return_value=older):
        _index(tmp_path, pdf)

    with (
        patch.object(RAGSDK, "_extract_text_from_file") as extract,
        patch.object(RAGSDK, "_vision_model_answers") as vision,
        patch("gaia.rag.sdk.PdfReader", wraps=PdfReader) as opened,
    ):
        for _ in range(2):
            result, sdk = _index(tmp_path, pdf)
            assert result["from_cache"]
            assert "saved text" in " ".join(sdk.chunks)
        assert opened.call_count == 1
        extract.assert_not_called()
        vision.assert_not_called()


@pytest.mark.parametrize("failure", ["text", "blank", "missing_captions"])
def test_a_failed_pdf_refresh_keeps_saved_text_without_repeating(tmp_path, failure):
    pdf = _write_pdf(tmp_path / "r.pdf", ["first", MISSING, "last"])
    old = "[Page 1]\nfirst\n\n[Page 2]\nSaved chart"
    images = int(failure == "missing_captions")
    older = (old, {"num_pages": 2, "vlm_pages": images, "total_images": images})
    with patch.object(RAGSDK, "_extract_text_from_file", return_value=older):
        _index(tmp_path, pdf)

    with patch.object(RAGSDK, "_extract_text_from_file") as extract:
        if failure == "text":
            extract.side_effect = PDFExtractionError("could not finish the second read")
        elif failure == "blank":
            extract.return_value = ("", {"num_pages": 3})
        else:
            extract.return_value = (
                "only part",
                {"failed_image_pages": 1, "num_pages": 3},
            )
        for _ in range(2):
            result, sdk = _index(tmp_path, pdf)
            assert result.get("from_cache"), result
            assert sdk.file_metadata[str(pdf.absolute())]["full_text"] == old
            assert "Saved chart" in " ".join(sdk.chunks)
        assert extract.call_count == 1


def test_a_newer_saved_pdf_wins_during_the_page_check(tmp_path):
    pdf = _write_pdf(tmp_path / "r.pdf", ["original"])
    older = ("[Page 1]\nold text", {"num_pages": 1})
    with patch.object(RAGSDK, "_extract_text_from_file", return_value=older):
        _, sdk = _index(tmp_path, pdf)

    def replace_during_check(_):
        # Another session saves a complete new read before this one can stamp the old copy.
        entry = sdk._get_cache_path(str(pdf))
        sdk._save_cache(
            entry,
            {
                "full_text": "newer text",
                "chunks": ["newer text"],
                "metadata": {"num_pages": 1, "reader_version": 1},
            },
        )
        return False

    with patch.object(
        RAGSDK, "_pdf_needs_page_repair", side_effect=replace_during_check
    ):
        assert _index(tmp_path, pdf)[0]["from_cache"]
    result, current = _index(tmp_path, pdf)
    assert result["from_cache"]
    assert current.file_metadata[str(pdf.absolute())]["full_text"] == "newer text"


def test_a_missing_content_stream_needs_a_new_read_even_when_page_count_matches(
    tmp_path,
):
    pdf = _write_pdf(tmp_path / "r.pdf", ["", "second"], first_contents="90 0 R")
    older = ("[Page 2]\nsecond", {"num_pages": 2})
    with patch.object(RAGSDK, "_extract_text_from_file", return_value=older):
        _index(tmp_path, pdf)
    result, _ = _index(tmp_path, pdf)
    assert result["damaged_pages"] == [1]
    assert _index(tmp_path, pdf)[0]["from_cache"]


@pytest.mark.parametrize("saved", ["healthy", "damaged", "captions"])
@pytest.mark.parametrize("failure", ["partial", "single", "offline", "model"])
def test_an_old_pdf_retries_vision_without_repeating_the_page_check(
    tmp_path, saved, failure
):
    damaged = saved != "healthy"
    entries = ["first", MISSING, "last"] if damaged else ["first", "last"]
    pdf = _write_pdf(tmp_path / "r.pdf", entries)
    old = "[Page 1]\nfirst\n\n[Page 2]\nlast"
    metadata = {
        "num_pages": 2,
        "vlm_available": False,
        "unread_image_pages": 1 if failure == "single" else 2,
    }
    if saved == "captions":
        old += "\n\n[Page 2]\n**Content Extracted from Images:**\n[Page 2] ### 🖼️ IMAGE 1\nSaved chart"
        metadata = {"num_pages": 2, "vlm_pages": 1, "total_images": 1}
    with patch.object(RAGSDK, "_extract_text_from_file", return_value=(old, metadata)):
        _index(tmp_path, pdf)

    def pictures(page, page_num):
        return (False, 0) if failure == "single" and page_num == 1 else (True, 1)

    def read(images, page_num):
        return [{"image_num": 1, "text": f"Chart {page_num}"}]

    def interrupted(images, page_num):
        if failure == "model" or page_num != 1:
            raise VLMExtractionError("temporarily unavailable", page_num, 1)
        return read(images, page_num)

    with (
        patch.object(RAGSDK, "_vision_model_answers", return_value=False) as available,
        patch.object(
            RAGSDK, "_pdf_needs_page_repair", wraps=RAGSDK._pdf_needs_page_repair
        ) as check,
        patch("gaia.rag.pdf_utils.count_images_in_page", side_effect=pictures),
        patch("gaia.rag.pdf_utils.extract_images_from_page_pdfium", return_value=[{}]),
    ):
        if failure != "model":
            assert _index(tmp_path, pdf)[0]["from_cache"]
            assert _index(tmp_path, pdf)[0]["from_cache"]
        available.return_value = True
        # The model may go offline between the availability check and extraction.
        result, sdk = _index(
            tmp_path, pdf, read_images=interrupted, vision_up=failure != "offline"
        )
        assert result["success"], result
        if not damaged and failure == "partial":
            assert "Chart 1" in " ".join(sdk.chunks)
        else:
            assert result.get("from_cache"), result
            assert sdk.file_metadata[str(pdf.absolute())]["full_text"] == old
        assert "fresh export" not in result.get("unread_images_note", "")
        assert sdk.unread_images_readable(str(pdf))
        if not damaged:
            assert sdk.file_metadata[str(pdf.absolute())]["reader_version"] == 1
        # A model restart may come in another process using only the saved cache.
        same_session = failure != "model"
        result, sdk = _index(
            tmp_path, pdf, sdk if same_session else None, read_images=read
        )
        assert result["success"] and not result.get("from_cache"), result
        if same_session:
            assert result.get("reindexed"), result
        assert not sdk.unread_images_readable(str(pdf))
        assert result.get("damaged_pages", []) == ([2] if damaged else [])
        assert f"Chart {len(entries)}" in " ".join(sdk.chunks)
        assert _index(tmp_path, pdf)[0]["from_cache"]
        check.assert_called_once()


@pytest.mark.parametrize("damaged", [False, True])
@pytest.mark.parametrize("captions", [False, True])
def test_saved_pdf_stops_after_three_partial_picture_reads(tmp_path, damaged, captions):
    entries = ["first", MISSING, "last"] if damaged else ["first", "last"]
    pdf = _write_pdf(tmp_path / "r.pdf", entries)
    old = "[Page 1]\nfirst\n\n[Page 2]\nlast"
    metadata = {"num_pages": 2, "vlm_available": False, "unread_image_pages": 2}
    if captions:
        old += "\n\n[Page 1]\n**Content Extracted from Images:**\n[Page 1] ### 🖼️ IMAGE 1\nSaved chart"
        metadata.update(vlm_pages=1, total_images=1, unread_image_pages=1)
    with patch.object(RAGSDK, "_extract_text_from_file", return_value=(old, metadata)):
        _index(tmp_path, pdf)

    calls = []

    def read(images, page_num):
        calls.append(page_num)
        if page_num != 1 or offline:
            raise VLMExtractionError("unavailable", page_num, 1)
        return [{"image_num": 1, "text": "Chart 1"}]

    with (
        patch.object(RAGSDK, "_vision_model_answers", return_value=True),
        patch("gaia.rag.pdf_utils.count_images_in_page", return_value=(True, 1)),
        patch("gaia.rag.pdf_utils.extract_images_from_page_pdfium", return_value=[{}]),
    ):
        # A complete outage between partial reads must not use up a retry.
        for offline in (False, True, True, True, False):
            result, sdk = _index(tmp_path, pdf, read_images=read)
            assert result["success"] and sdk.unread_images_readable(str(pdf))
        calls.clear()
        result, sdk = _index(tmp_path, pdf, sdk, read_images=read)
        assert calls == [1, len(entries)]
        assert result["success"]
        # Neither this session nor the next one should start another pass.
        for session in (sdk, None, None):
            result, sdk = _index(tmp_path, pdf, session, read_images=read)
            assert result["success"]
            assert "fresh export" in result["unread_images_note"]
            assert "first" in " ".join(sdk.chunks)
        assert calls == [1, len(entries)]
        assert not sdk.unread_images_readable(str(pdf))
        assert "fresh export" in result["unread_images_note"]
        if damaged:
            assert result["unread_image_pages"] == (1 if captions else 2)
            assert sdk.file_metadata[str(pdf.absolute())]["full_text"] == old
        else:
            assert ("Saved chart" if captions else "Chart 1") in " ".join(sdk.chunks)


@pytest.mark.parametrize("caption", ["", "   "])
def test_first_read_keeps_pdf_text_when_two_photos_have_no_words(tmp_path, caption):
    pdf = _write_pdf(tmp_path / "photos.pdf", ["first label", "last label"])
    calls = []

    def read(images, page_num):
        calls.append(page_num)
        return [{"image_num": 1, "text": caption}]

    with (
        patch("gaia.rag.pdf_utils.count_images_in_page", return_value=(True, 1)),
        patch("gaia.rag.pdf_utils.extract_images_from_page_pdfium", return_value=[{}]),
    ):
        result, sdk = _index(tmp_path, pdf, read_images=read)
    assert result["success"], result
    assert calls == [1, 2]
    text = " ".join(sdk.chunks)
    assert "first label" in text and "last label" in text
    assert not sdk.file_metadata[str(pdf.absolute())].get("vision_errors")
    assert not result.get("damaged_pages")


@pytest.mark.parametrize("damaged", [False, True])
def test_a_complete_pass_over_wordless_photos_settles_an_offline_pdf(tmp_path, damaged):
    entries = ["first", MISSING, "last"] if damaged else ["first", "last"]
    pdf = _write_pdf(tmp_path / "photos.pdf", entries)
    old = (
        "[Page 1]\nfirst\n\n[Page 2]\nlast",
        {"num_pages": 2, "vlm_available": False, "unread_image_pages": 2},
    )
    with patch.object(RAGSDK, "_extract_text_from_file", return_value=old):
        _index(tmp_path, pdf)
    calls = []

    def read(images, page_num):
        calls.append(page_num)
        return [{"image_num": 1, "text": "  "}]

    with (
        patch.object(RAGSDK, "_vision_model_answers", return_value=True),
        patch("gaia.rag.pdf_utils.count_images_in_page", return_value=(True, 1)),
        patch("gaia.rag.pdf_utils.extract_images_from_page_pdfium", return_value=[{}]),
    ):
        for _ in range(4):
            result, sdk = _index(tmp_path, pdf, read_images=read)
            assert result["success"], result
        assert calls == [1, len(entries)]
        assert not sdk.unread_images_readable(str(pdf))
        assert not result.get("unread_images_note")
        assert result.get("damaged_pages", []) == ([2] if damaged else [])
        text = sdk.file_metadata[str(pdf.absolute())]["full_text"]
        assert f"[Page {len(entries)}]\nlast" in text


def test_blank_reply_and_a_failure_leave_a_saved_pdf_retryable(tmp_path):
    pdf = _write_pdf(tmp_path / "r.pdf", ["first", "last"])
    old = ("first\nlast", {"vlm_available": False, "unread_image_pages": 2})
    with patch.object(RAGSDK, "_extract_text_from_file", return_value=old):
        _index(tmp_path, pdf)

    def read(images, page_num):
        if empty and page_num == 2:
            raise VLMExtractionError("temporarily unavailable", page_num, 1)
        return [{"image_num": 1, "text": "  " if empty else f"Chart {page_num}"}]

    with (
        patch.object(RAGSDK, "_vision_model_answers", return_value=True),
        patch("gaia.rag.pdf_utils.count_images_in_page", return_value=(True, 1)),
        patch("gaia.rag.pdf_utils.extract_images_from_page_pdfium", return_value=[{}]),
    ):
        empty = True
        for _ in range(4):
            result, sdk = _index(tmp_path, pdf, read_images=read)
            assert result["success"] and sdk.unread_images_readable(str(pdf))
        empty = False
        result, sdk = _index(tmp_path, pdf, read_images=read)
        assert result["success"] and "Chart 2" in " ".join(sdk.chunks)
        assert not sdk.unread_images_readable(str(pdf))


def test_last_partial_pdf_read_keeps_progress_and_a_new_export_can_try_again(tmp_path):
    pdf = _write_pdf(tmp_path / "r.pdf", ["first", "second", "third", "last"])
    old = ("first\nlast", {"vlm_available": False, "unread_image_pages": 4})
    with patch.object(RAGSDK, "_extract_text_from_file", return_value=old):
        _index(tmp_path, pdf)

    def read(images, page_num):
        if page_num not in (1, recovered):
            raise VLMExtractionError("temporarily unavailable", page_num, 1)
        return [{"image_num": 1, "text": f"Chart {page_num}"}]

    with (
        patch.object(RAGSDK, "_vision_model_answers", return_value=True),
        patch("gaia.rag.pdf_utils.count_images_in_page", return_value=(True, 1)),
        patch("gaia.rag.pdf_utils.extract_images_from_page_pdfium", return_value=[{}]),
    ):
        for recovered in (1, 2, 3):
            result, sdk = _index(tmp_path, pdf, read_images=read)
            assert result["success"]
            assert f"Chart {recovered}" in " ".join(sdk.chunks)
        # Chart 2 failed on this attempt but its earlier caption was restored.
        assert result["unread_image_pages"] == 1
        assert "fresh export" in result["unread_images_note"]
        assert not sdk.unread_images_readable(str(pdf))
        result, sdk = _index(tmp_path, pdf, read_images=read)
        assert result["unread_image_pages"] == 1
        assert result["from_cache"]
        for number in (1, 2, 3):
            assert f"Chart {number}" in " ".join(sdk.chunks)

        # The limit belongs to the saved contents, even at the same path.
        _write_pdf(pdf, ["new export", "fixed page"])
        recovered = 2
        result, sdk = _index(tmp_path, pdf, sdk, read_images=read)
        assert result["success"] and not result.get("from_cache")
        assert "new export" in " ".join(sdk.chunks)
        assert "Chart 2" in " ".join(sdk.chunks)


def test_partial_pdf_retries_keep_captions_recovered_on_different_reads(tmp_path):
    pdf = _write_pdf(tmp_path / "r.pdf", ["first", "second"])
    old = ("first\nsecond", {"vlm_available": False, "unread_image_pages": 2})
    with patch.object(RAGSDK, "_extract_text_from_file", return_value=old):
        _index(tmp_path, pdf)

    def read(images, page_num):
        if page_num == missed:
            raise VLMExtractionError("temporary outage", page_num, 1)
        return [{"image_num": 1, "text": f"Chart {page_num}"}]

    with (
        patch.object(RAGSDK, "_vision_model_answers", return_value=True),
        patch("gaia.rag.pdf_utils.count_images_in_page", return_value=(True, 1)),
        patch("gaia.rag.pdf_utils.extract_images_from_page_pdfium", return_value=[{}]),
    ):
        # Each attempt sees a different picture. Reopening must retain both.
        for missed in (2, 1):
            result, sdk = _index(tmp_path, pdf, read_images=read)
            assert result["success"]
            assert "Chart 1" in " ".join(sdk.chunks)
        assert "Chart 2" in " ".join(sdk.chunks)
        assert sdk.unread_images_readable(str(pdf))
        missed = None
        result, sdk = _index(tmp_path, pdf, read_images=read)
        assert result["success"] and not result.get("from_cache")
        assert not sdk.unread_images_readable(str(pdf))


@pytest.mark.parametrize("fails", [True, False])
def test_saved_pdf_when_the_vision_model_comes_back(tmp_path, fails):
    pdf = _write_pdf(tmp_path / "r.pdf", ["first", MISSING, "last"])
    older = (
        "[Page 1]\nfirst\n\n[Page 2]\nlast",
        {"num_pages": 2, "vlm_available": False, "unread_image_pages": 1},
    )
    with patch.object(RAGSDK, "_extract_text_from_file", return_value=older):
        _index(tmp_path, pdf)
    with patch.object(RAGSDK, "_extract_text_from_file") as extract:
        if fails:
            extract.side_effect = PDFExtractionError("could not read the scan")
        else:
            extract.return_value = (
                "[Page 1]\nfirst\n\n[Page 3]\nlast and picture",
                {"num_pages": 3, "reader_version": 1, "damaged_pages": [2]},
            )
        for _ in range(2):
            result, sdk = _index(tmp_path, pdf)
            assert result["success"], result
            expected = older[0] if fails else extract.return_value[0]
            assert sdk.file_metadata[str(pdf.absolute())]["full_text"] == expected
            if fails:
                assert result["from_cache"]
                assert result["unread_image_pages"] == 1
                assert "fresh export" in result["unread_images_note"]
                assert "index this file again" not in result["unread_images_note"]
            else:
                assert result["damaged_pages"] == [2]
        assert extract.call_count == 1


def test_cancelling_a_pdf_refresh_leaves_the_next_attempt_available(tmp_path):
    pdf = _write_pdf(tmp_path / "r.pdf", ["first", MISSING, "last"])
    older = ("[Page 1]\nfirst\n\n[Page 2]\nlast", {"num_pages": 2})
    with patch.object(RAGSDK, "_extract_text_from_file", return_value=older):
        _index(tmp_path, pdf)
    with (
        patch.object(RAGSDK, "_extract_text_from_file", side_effect=IndexingStopped()),
        pytest.raises(IndexingStopped),
    ):
        _index(tmp_path, pdf)
    assert _index(tmp_path, pdf)[0]["damaged_pages"] == [2]


def test_page_numbers_are_named_as_ranges():
    assert page_ranges([3, 5, 6, 7]) == "3, 5-7"
    assert damaged_pages_note([3, 5, 6]) == (
        "Pages 3, 5-6 are damaged and couldn't be read."
    )
    assert damaged_pages_note([3], [5, 6]) == (
        "Page 3 is damaged and couldn't be read. "
        "Pages 5-6 are damaged and only partly read."
    )
