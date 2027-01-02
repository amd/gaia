# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A vision model that fails on every image stops indexing with its name (#4741).

It used to be retried on every page and each failure turned into a page warning,
so a crashing model indexed a scan as blank pages, took minutes doing it, and
ended in a hint to download the model that was already there.
"""

from __future__ import annotations

import hashlib
import io
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from PIL import Image

pytest.importorskip("reportlab")

from reportlab.lib.utils import ImageReader  # noqa: E402
from reportlab.pdfgen import canvas  # noqa: E402

from gaia.llm.vlm_client import VLMClient, VLMExtractionError  # noqa: E402
from gaia.rag.sdk import (  # noqa: E402
    RAGSDK,
    VISION_FAILURE_LIMIT,
    EmptyPDFError,
    ImageExtractionError,
    RAGConfig,
    VisionModelFailedError,
)

CRASH = "Backend error: backend_watchdog_reset"
DIM = 8


def _png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (400, 300), "gray").save(out, format="PNG")
    return out.getvalue()


def _scan(path: Path, pages: int, caption: str = "") -> Path:
    """A PDF of *pages* pages holding a picture, like a scan with no OCR layer.

    A short *caption* gives each page a little text, still short enough that
    its picture goes to the vision model.
    """
    c = canvas.Canvas(str(path), pagesize=(600, 800))
    picture = ImageReader(io.BytesIO(_png()))
    for _ in range(pages):
        if caption:
            c.drawString(40, 760, caption)
        c.drawImage(picture, 40, 80, width=400, height=300)
        c.showPage()
    c.save()
    return path


def _vlm(*outcomes) -> MagicMock:
    """A vision model answering each page with the next outcome: True reads, False fails."""
    script = list(outcomes)
    # Past the script, the last outcome repeats.
    after = outcomes[-1]

    def read(images, page_num):
        if not (script.pop(0) if script else after):
            raise VLMExtractionError(CRASH, page_num, 1)
        return [
            {
                "image_num": 1,
                "text": f"read page {page_num}",
                "dimensions": "1x1",
                "size_kb": 1,
            }
        ]

    vlm = MagicMock()
    vlm.check_availability.return_value = True
    vlm.vlm_model = "vision-model"
    vlm.extract_from_page_images.side_effect = read
    return vlm


def _sdk(tmp_path: Path) -> RAGSDK:
    with patch("gaia.rag.sdk.AgentSDK"):
        sdk = RAGSDK(
            RAGConfig(
                cache_dir=str(tmp_path / "cache"),
                allowed_paths=[str(tmp_path)],
                vlm_model="vision-model",
                show_stats=False,
            )
        )
    sdk._load_embedder = lambda: None
    sdk._encode_texts = lambda texts, **kw: (
        np.stack(
            [
                np.random.default_rng(
                    int.from_bytes(hashlib.sha256(t.encode()).digest()[:4], "little")
                )
                .random(DIM)
                .astype("float32")
                for t in texts
            ]
        )
        if texts
        else np.zeros((0, DIM))
    )
    sdk._get_hmac_key = lambda: b"test-index-key" * 3
    return sdk


def _patched(vlm: MagicMock):
    return (
        patch("gaia.llm.VLMClient", return_value=vlm),
        patch("gaia.rag.sdk.resident_vision_model", return_value="vision-model"),
    )


def _extract_pdf(tmp_path: Path, pdf: Path, vlm: MagicMock):
    a, b = _patched(vlm)
    with a, b:
        return _sdk(tmp_path)._extract_text_from_pdf(str(pdf))


class TestAPdf:
    def test_a_model_that_fails_every_image_stops_with_its_name(self, tmp_path):
        vlm = _vlm(False)
        pdf = _scan(tmp_path / "scan.pdf", 10)

        with pytest.raises(VisionModelFailedError) as raised:
            _extract_pdf(tmp_path, pdf, vlm)

        message = str(raised.value)
        assert "vision-model" in message
        assert CRASH in message
        assert "scan.pdf" in message
        assert isinstance(raised.value.__cause__, VLMExtractionError)
        # Not one wait per page: a 10-page scan stops after the limit.
        assert vlm.extract_from_page_images.call_count == VISION_FAILURE_LIMIT

    def test_the_error_is_not_the_download_hint(self, tmp_path):
        with pytest.raises(VisionModelFailedError) as raised:
            _extract_pdf(tmp_path, _scan(tmp_path / "scan.pdf", 3), _vlm(False))

        assert not isinstance(raised.value, EmptyPDFError)
        assert "download" not in str(raised.value).lower()

    def test_one_bad_image_before_good_ones_is_a_degraded_page(self, tmp_path):
        text, _pages, metadata = _extract_pdf(
            tmp_path, _scan(tmp_path / "scan.pdf", 3), _vlm(False, True)
        )

        assert metadata["pdf_status"] == "degraded"
        assert metadata["degraded_pages"] == [1]
        assert CRASH in metadata["page_warnings"][1]
        assert "read page 2" in text and "read page 3" in text

    def test_a_model_that_has_read_a_page_is_not_given_up_on(self, tmp_path):
        text, _pages, metadata = _extract_pdf(
            tmp_path, _scan(tmp_path / "scan.pdf", 4), _vlm(True, False)
        )

        assert "read page 1" in text
        assert metadata["degraded_pages"] == [2, 3, 4]

    def test_a_later_image_failing_still_counts_the_ones_read_before_it(self, tmp_path):
        vlm = _vlm(False)

        def second_image_fails(images, page_num):
            raise VLMExtractionError(CRASH, page_num, 2)

        vlm.extract_from_page_images.side_effect = second_image_fails

        _text, _pages, metadata = _extract_pdf(
            tmp_path, _scan(tmp_path / "scan.pdf", 4, caption="Figure"), vlm
        )

        assert metadata["degraded_pages"] == [1, 2, 3, 4]
        assert vlm.extract_from_page_images.call_count == 4

    def test_answers_cut_off_by_the_token_limit_do_not_stop_the_rest(self, tmp_path):
        """The model works; only those pages were too much for it."""

        def answer(content, finish_reason):
            message = {"message": {"content": content}, "finish_reason": finish_reason}
            return {"choices": [message]}

        cut_off = answer("", "length")
        with patch("gaia.llm.lemonade_client.LemonadeClient"):
            vlm = VLMClient(vlm_model="vision-model")
        vlm.check_availability = lambda: True
        vlm.client.chat_completions.side_effect = [cut_off] * VISION_FAILURE_LIMIT + [
            answer("read page 3", "stop"),
            answer("read page 4", "stop"),
        ]

        text, _pages, metadata = _extract_pdf(
            tmp_path, _scan(tmp_path / "scan.pdf", 4, caption="Figure"), vlm
        )

        assert metadata["degraded_pages"] == [1, 2]
        assert "token limit" in metadata["page_warnings"][1]
        assert text.count("Figure") == 4
        assert "read page 3" in text and "read page 4" in text


class TestIndexDocument:
    def test_the_failure_reaches_the_caller_with_its_own_type(self, tmp_path):
        pdf = _scan(tmp_path / "scan.pdf", 5)
        sdk = _sdk(tmp_path)
        a, b = _patched(_vlm(False))
        with a, b:
            stats = sdk.index_document(str(pdf))

        assert not stats.get("success")
        assert stats["error_type"] == "vision_model_failed"
        assert "vision-model" in stats["error"]
        assert str(pdf.resolve()) not in sdk.indexed_files


pptx = pytest.importorskip("pptx")
from pptx.util import Inches  # noqa: E402


def _deck(path: Path, slides: int) -> Path:
    prs = pptx.Presentation()
    for _ in range(slides):
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        slide.shapes.add_picture(io.BytesIO(_png()), Inches(1), Inches(1))
    prs.save(str(path))
    return path


class TestAPowerPoint:
    def test_a_model_that_fails_every_slide_stops_with_its_name(self, tmp_path):
        vlm = _vlm(False)
        deck = _deck(tmp_path / "deck.pptx", 6)
        a, b = _patched(vlm)
        with (
            a,
            b,
            patch(
                "gaia.rag.pptx_utils.convert_pptx_to_pdf",
                side_effect=RuntimeError("no PowerPoint here"),
            ),
            pytest.raises(VisionModelFailedError) as raised,
        ):
            _sdk(tmp_path)._extract_text_from_pptx(str(deck))

        assert "vision-model" in str(raised.value)
        assert vlm.extract_from_page_images.call_count == VISION_FAILURE_LIMIT

    def test_the_converted_pdf_path_does_not_fall_back_and_retry(self, tmp_path):
        vlm = _vlm(False)
        deck = _deck(tmp_path / "deck.pptx", 6)
        converted = _scan(tmp_path / "converted.pdf", 6)
        a, b = _patched(vlm)
        with (
            a,
            b,
            patch(
                "gaia.rag.pptx_utils.convert_pptx_to_pdf",
                return_value=str(converted),
            ),
            pytest.raises(VisionModelFailedError),
        ):
            _sdk(tmp_path)._extract_text_from_pptx(str(deck))

        # The python-pptx fallback would ask the same broken model again.
        assert vlm.extract_from_page_images.call_count == VISION_FAILURE_LIMIT

    @pytest.mark.parametrize("convert", [False, True], ids=["native", "converted"])
    def test_a_slide_that_failed_is_counted(self, tmp_path, convert):
        deck = _deck(tmp_path / "deck.pptx", 3)
        converted = str(_scan(tmp_path / "converted.pdf", 3)) if convert else None
        a, b = _patched(_vlm(True, False, True))
        with (
            a,
            b,
            patch("gaia.rag.pptx_utils.convert_pptx_to_pdf", return_value=converted),
        ):
            text, _pages, metadata = _sdk(tmp_path)._extract_text_from_pptx(str(deck))

        assert metadata["failed_image_pages"] == 1
        assert "read page 1" in text and "read page 3" in text


def _answers(*texts) -> VLMClient:
    """A real client whose model gives these answers; None is cut off by the limit."""
    with patch("gaia.llm.lemonade_client.LemonadeClient"):
        vlm = VLMClient(vlm_model="vision-model")
    vlm.check_availability = lambda: True
    vlm.client.chat_completions.side_effect = [
        {
            "choices": [
                {
                    "message": {"content": text or ""},
                    "finish_reason": "stop" if text else "length",
                }
            ]
        }
        for text in texts
    ]
    return vlm


class TestAnAnswerCutOff:
    """One picture that hits the token limit doesn't throw away the others."""

    def test_the_other_pictures_on_a_pdf_page_are_kept(self, tmp_path):
        pdf = tmp_path / "three.pdf"
        c = canvas.Canvas(str(pdf), pagesize=(600, 800))
        for n, color in enumerate(("red", "green", "blue")):
            out = io.BytesIO()
            Image.new("RGB", (200, 150), color).save(out, format="PNG")
            out.seek(0)
            c.drawImage(ImageReader(out), 40, 40 + 200 * n, width=200, height=150)
        c.save()

        text, _pages, metadata = _extract_pdf(
            tmp_path, pdf, _answers("first", None, "third")
        )

        assert "first" in text and "third" in text
        assert metadata["degraded_pages"] == [1]
        assert "token limit" in metadata["page_warnings"][1]
        assert metadata["vision_errors"] == 1

    def test_the_other_pictures_on_a_slide_are_kept(self, tmp_path):
        prs = pptx.Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        for n in range(3):
            slide.shapes.add_picture(io.BytesIO(_png()), Inches(3 * n), Inches(1))
        prs.save(str(tmp_path / "three.pptx"))
        a, b = _patched(_answers("first", None, "third"))
        with (
            a,
            b,
            patch("gaia.rag.pptx_utils.convert_pptx_to_pdf", return_value=None),
        ):
            text, _pages, metadata = _sdk(tmp_path)._extract_text_from_pptx(
                str(tmp_path / "three.pptx")
            )

        assert "first" in text and "third" in text
        assert metadata["failed_image_pages"] == 1
        assert metadata["vision_errors"] == 1
        assert metadata["total_images"] == 2

    def test_a_page_with_every_picture_cut_off_is_an_error(self):
        images = [{"image_bytes": _png(), "width": 1, "height": 1, "size_kb": 1}] * 3

        with pytest.raises(VLMExtractionError, match="image 1: .*token limit"):
            _answers(None, None, None).extract_from_page_images(images, page_num=1)

    def _tiff(self, tmp_path: Path) -> str:
        pages = [Image.new("RGB", (400, 300), c) for c in ("red", "green", "blue")]
        path = tmp_path / "fax.tiff"
        pages[0].save(path, save_all=True, append_images=pages[1:])
        return str(path)

    def test_the_other_pages_of_an_image_file_are_kept(self, tmp_path):
        path = self._tiff(tmp_path)
        a, b = _patched(_answers("first", None, "third"))
        with a, b:
            stats = _sdk(tmp_path).index_document(path)
        a, b = _patched(_answers("first", None, "third"))
        with a, b:
            text, metadata = _sdk(tmp_path)._extract_text_from_image(path)

        assert stats["success"] and stats["pdf_status"] == "degraded"
        assert stats["degraded_pages"] == [2]
        assert "first" in text and "third" in text
        assert "token limit" in metadata["page_warnings"][2]

    def test_an_image_file_with_every_page_cut_off_is_an_error(self, tmp_path):
        a, b = _patched(_answers(None, None, None))
        with a, b, pytest.raises(ImageExtractionError, match="token limit"):
            _sdk(tmp_path)._extract_text_from_image(self._tiff(tmp_path))
