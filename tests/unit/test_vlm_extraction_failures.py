# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A page that was never read must not be indexed as that page's text.

Vision extraction used to return `"[VLM extraction failed: …]"` when it failed.
No caller anywhere checked for that prefix, so the message was chunked, embedded
into the document index, retrieved, and quoted back as an answer — with nothing
telling the user the page had never been read (#3555).

These tests pin the new contract at the boundary that broke, and at each caller
that has to translate it: a tool reports an error envelope, an ingest helper
reports an error, and the page-level wrapper refuses to hand back partial text
as if it were complete.

No Lemonade server required.
"""

from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

import pytest

from gaia.llm.lemonade_client import (
    MODELS,
    VISION_NOT_INSTALLED,
    VISION_OFF_ON_NPU,
    InsufficientMemoryError,
    LemonadeClientError,
    LemonadeServerDownError,
    LemonadeStatus,
    resolve_ctx_size,
)
from gaia.llm.surface_hints import VISION_DOWNLOAD_HINT
from gaia.llm.vlm_client import (
    VisionAnswerCutOffError,
    VisionModelMissingError,
    VLMClient,
    VLMExtractionError,
)
from tests.unit.image_bytes import PNG


@pytest.fixture
def vlm():
    """A VLMClient whose transport is a mock; nothing reaches the network."""
    with patch("gaia.llm.lemonade_client.LemonadeClient"):
        client = VLMClient(base_url="http://localhost:13305/api/v1")
    client.client = MagicMock()
    return client


def _wrapped(cause):
    """``cause`` as it reaches ingest: behind the load error and the VLM error."""
    load = LemonadeClientError("Failed to load model")
    load.__cause__ = cause
    error = VLMExtractionError("x", 1, 1)
    error.__cause__ = load
    return error


# ============================================================================
# 1. Every failure site raises
# ============================================================================


class TestTheThreeFailureSites:
    def test_an_unavailable_model_raises(self, vlm):
        vlm.client.chat_completions.side_effect = LemonadeClientError("model not found")

        with pytest.raises(VLMExtractionError) as excinfo:
            vlm.extract_from_image(PNG, page_num=4, image_num=2)

        assert excinfo.value.page_num == 4
        assert excinfo.value.image_num == 2

    def test_an_error_response_raises(self, vlm):
        vlm.client.chat_completions.return_value = {"error": "model exploded"}

        with pytest.raises(VLMExtractionError):
            vlm.extract_from_image(PNG)

    def test_a_cancelled_wait_for_the_model_is_a_stop_not_a_failed_page(self, vlm):
        from gaia.daemon.broker_client import LeaseWaitCancelled

        vlm.client.chat_completions.side_effect = LeaseWaitCancelled("stopped")

        with pytest.raises(LeaseWaitCancelled):
            vlm.extract_from_image(PNG, page_num=2)

    def test_an_unexpected_exception_raises_with_the_cause_attached(self, vlm):
        vlm.client.chat_completions.side_effect = ConnectionError("refused")

        with pytest.raises(VLMExtractionError) as excinfo:
            vlm.extract_from_image(PNG)

        assert isinstance(excinfo.value.__cause__, ConnectionError)

    def test_the_message_names_the_page_and_image(self, vlm):
        vlm.client.chat_completions.side_effect = ConnectionError("refused")

        with pytest.raises(VLMExtractionError, match="page 9, image 3"):
            vlm.extract_from_image(PNG, page_num=9, image_num=3)

    def test_a_successful_extraction_still_returns_its_text(self, vlm):
        vlm.client.chat_completions.return_value = {
            "choices": [{"message": {"content": "# Real page text"}}]
        }

        assert vlm.extract_from_image(PNG) == "# Real page text"

    @pytest.mark.parametrize("content", ["", "\n\n", None])
    def test_an_empty_answer_cut_off_by_the_token_limit_raises(self, vlm, content):
        """A model that thinks can use up the limit before it answers."""
        vlm.client.chat_completions.return_value = {
            "choices": [{"message": {"content": content}, "finish_reason": "length"}]
        }

        with pytest.raises(VLMExtractionError, match="token limit") as excinfo:
            vlm.extract_from_image(PNG, page_num=4, image_num=2)

        assert (excinfo.value.page_num, excinfo.value.image_num) == (4, 2)

    @pytest.mark.parametrize(
        "content,finish_reason", [("", "stop"), ("# Half a page", "length")]
    )
    def test_a_blank_image_and_a_long_page_are_still_read(
        self, vlm, content, finish_reason
    ):
        vlm.client.chat_completions.return_value = {
            "choices": [
                {"message": {"content": content}, "finish_reason": finish_reason}
            ]
        }

        assert vlm.extract_from_image(PNG) == content


class TestModelLoading:
    """The request itself loads the vision model, at GAIA's context size."""

    _OK = {"choices": [{"message": {"content": "text"}}]}

    def test_extraction_leaves_the_load_to_the_request(self, vlm):
        vlm.client.chat_completions.return_value = self._OK

        vlm.extract_from_image(PNG)

        vlm.client.load_model.assert_not_called()

    def test_two_pages_load_the_model_once_at_gaias_context_size(self):
        """The real client, with only the server's answers faked."""
        client = VLMClient(vlm_model=_GEMMA, base_url="http://localhost:13305/api/v1")
        lemonade = client.client
        loaded = []

        def load_model(model, **kwargs):
            loaded.append(
                {"id": model, "recipe_options": {"ctx_size": kwargs.get("ctx_size")}}
            )

        reply = MagicMock(status_code=200)
        reply.json.return_value = self._OK
        with (
            patch.object(
                lemonade,
                "get_status",
                side_effect=lambda **_: LemonadeStatus(
                    running=True, loaded_models=list(loaded)
                ),
            ),
            patch.object(lemonade, "list_models", return_value=_catalog()),
            patch.object(lemonade, "load_model", side_effect=load_model) as load,
            patch("requests.post", return_value=reply),
        ):
            client.extract_from_image(PNG)
            client.extract_from_image(PNG)
            expected = resolve_ctx_size(model=_GEMMA, base_url=lemonade.base_url)

        assert expected >= MODELS["gemma-4-e4b"].min_ctx_size
        load.assert_called_once_with(
            _GEMMA, auto_download=True, prompt=False, ctx_size=expected
        )

    def test_the_request_does_the_ctx_aware_load(self, vlm):
        vlm.client.chat_completions.return_value = self._OK

        vlm.extract_from_image(PNG)

        assert vlm.client.chat_completions.call_args.kwargs["auto_download"] is True

    def test_auto_load_false_tells_the_request_not_to_load(self, vlm):
        vlm.auto_load = False
        vlm.client.chat_completions.return_value = self._OK

        vlm.extract_from_image(PNG)

        assert vlm.client.chat_completions.call_args.kwargs["auto_download"] is False
        vlm.client.load_model.assert_not_called()

    def test_every_request_rechecks_the_load(self, vlm):
        """A model evicted mid-batch is reloaded on the next page, not skipped."""
        vlm.client.chat_completions.return_value = self._OK

        vlm.extract_from_image(PNG)
        vlm.extract_from_image(PNG)

        calls = vlm.client.chat_completions.call_args_list
        assert [c.kwargs["auto_download"] for c in calls] == [True, True]

    def test_the_real_load_failure_reaches_the_error(self, vlm):
        """A timeout or OOM must not be reported as a generic 'not available'."""
        vlm.client.load_model.side_effect = LemonadeClientError(
            "llama-server failed to start: out of memory"
        )

        def chat_completions(**kwargs):
            # The real client loads the model at its required ctx inside the request.
            vlm.client.load_model(kwargs["model"], ctx_size=65536)

        vlm.client.chat_completions.side_effect = chat_completions

        with pytest.raises(VLMExtractionError, match="out of memory") as excinfo:
            vlm.extract_from_image(PNG)

        assert isinstance(excinfo.value.__cause__, LemonadeClientError)


class TestNothingReturnsAnErrorString:
    """The specific shape that used to be indexed as content."""

    def test_a_failure_never_comes_back_as_a_return_value(self, vlm):
        vlm.client.chat_completions.side_effect = LemonadeClientError("model not found")
        try:
            result = vlm.extract_from_image(PNG)
        except VLMExtractionError:
            return
        pytest.fail(f"extraction returned {result!r} instead of raising")

    def test_the_page_wrapper_does_not_swallow_it_into_partial_text(self, vlm):
        """One bad image must not be reported as a page that extracted fine."""
        vlm.client.chat_completions.side_effect = [
            {"choices": [{"message": {"content": "first image"}}]},
            ConnectionError("refused"),
        ]
        images = [
            {"image_bytes": b"a", "width": 10, "height": 10, "size_kb": 1.0},
            {"image_bytes": b"b", "width": 10, "height": 10, "size_kb": 1.0},
        ]

        with pytest.raises(VLMExtractionError):
            vlm.extract_from_page_images(images, page_num=1)


# ============================================================================
# 2. Callers translate it at their own boundary
# ============================================================================


class TestToolCallersReportAnError:
    """A tool must say the analysis failed, not return the error as the answer."""

    @staticmethod
    def _mixin(side_effect):
        from gaia.vlm.mixin import VLMToolsMixin

        class Host(VLMToolsMixin):
            def __init__(self):
                self.vlm_model = "test-vlm"
                self.vlm_client = MagicMock()
                self.vlm_client.extract_from_image.side_effect = side_effect

        return Host()

    def test_analyze_image_reports_an_error_envelope(self, tmp_path):
        image = tmp_path / "chart.png"
        image.write_bytes(b"not-really-a-png")
        host = self._mixin(VLMExtractionError("model unavailable", 1, 1))

        result = host._analyze_image(str(image), focus="all")

        assert result["status"] == "error"
        assert "description" not in result

    @pytest.mark.parametrize(
        "focus",
        ["composition", "colors", "mood", "details", "all"],
    )
    def test_analyze_image_accepts_each_documented_focus(self, tmp_path, focus):
        image = tmp_path / "chart.png"
        image.write_bytes(b"not-really-a-png")
        host = self._mixin("description")

        result = host._analyze_image(str(image), focus=focus)

        assert result["status"] == "success"
        assert result["focus"] == focus
        host.vlm_client.extract_from_image.assert_called_once()

    def test_analyze_image_rejects_unknown_focus_before_reading_the_file(
        self, tmp_path
    ):
        missing = tmp_path / "missing.png"
        host = self._mixin("description")

        result = host._analyze_image(str(missing), focus="faces")

        assert result == {
            "status": "error",
            "error": (
                "Unknown focus 'faces'. Use one of: all, colors, composition, "
                "details, mood; for a specific question about text, faces, or "
                "an object, call answer_question_about_image."
            ),
        }
        host.vlm_client.extract_from_image.assert_not_called()

    @pytest.mark.parametrize("focus", [" Colors ", "MOOD", "details	"])
    def test_analyze_image_normalizes_case_and_whitespace(self, tmp_path, focus):
        image = tmp_path / "chart.png"
        image.write_bytes(b"not-really-a-png")
        host = self._mixin("description")

        result = host._analyze_image(str(image), focus=focus)

        assert result["status"] == "success"
        assert result["focus"] == focus.strip().lower()

    @pytest.mark.parametrize(
        "focus", ["", "   ", "text", "all colors", "colour", None, 3, ["all"]]
    )
    def test_analyze_image_rejects_near_misses_and_non_strings(self, tmp_path, focus):
        image = tmp_path / "chart.png"
        image.write_bytes(b"not-really-a-png")
        host = self._mixin("description")

        result = host._analyze_image(str(image), focus=focus)

        assert result["status"] == "error"
        assert "Unknown focus" in result["error"]
        host.vlm_client.extract_from_image.assert_not_called()

    def test_documented_focus_lists_match_the_accepted_set(self):
        from gaia.vlm.mixin import IMAGE_ANALYSIS_FOCUSES, VLMToolsMixin

        guidelines = VLMToolsMixin.get_base_vlm_guidelines()
        for focus in IMAGE_ANALYSIS_FOCUSES:
            assert focus in guidelines

    def test_answer_question_reports_an_error_envelope(self, tmp_path):
        image = tmp_path / "chart.png"
        image.write_bytes(b"not-really-a-png")
        host = self._mixin(VLMExtractionError("model unavailable", 1, 1))

        result = host._answer_question_about_image(str(image), "what is this?")

        assert result["status"] == "error"
        assert "answer" not in result

    @pytest.mark.parametrize(
        "call",
        [
            lambda host, p: host._analyze_image(p),
            lambda host, p: host._answer_question_about_image(p, "what is 2+2?"),
        ],
        ids=["analyze_image", "answer_question_about_image"],
    )
    def test_a_directory_is_refused_without_a_traceback(self, tmp_path, caplog, call):
        """#5575: a small model passed "." and the read raised IsADirectoryError."""
        host = self._mixin(None)

        result = call(host, str(tmp_path))

        assert result == {
            "status": "error",
            "error": f"Not an image file: {tmp_path} is a directory",
        }
        host.vlm_client.extract_from_image.assert_not_called()
        assert not [r for r in caplog.records if r.exc_info]

    def test_a_missing_path_is_still_image_not_found(self, tmp_path):
        missing = tmp_path / "nope.png"

        result = self._mixin(None)._answer_question_about_image(str(missing), "q")

        assert result == {"status": "error", "error": f"Image not found: {missing}"}

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a FIFO")
    def test_a_path_that_exists_but_is_no_file_is_not_called_missing(self, tmp_path):
        fifo = tmp_path / "pipe"
        os.mkfifo(fifo)

        result = self._mixin(None)._answer_question_about_image(str(fifo), "q")

        assert result == {"status": "error", "error": f"Not an image file: {fifo}"}


class TestIngestReportsAnError:
    def test_image_ingest_reports_the_failure_rather_than_the_text(self, tmp_path):
        from gaia.messaging import ingest

        image = tmp_path / "photo.png"
        image.write_bytes(b"not-really-a-png")

        with patch.object(ingest, "VLMClient") as factory:
            factory.return_value.extract_from_image.side_effect = VLMExtractionError(
                "model unavailable", 1, 1
            )
            factory.return_value.vlm_model = "test-vlm"
            result = ingest.ingest_image_to_vlm(str(image))

        assert result["status"] == "error"
        assert "text" not in result

    @pytest.mark.parametrize(
        "error, says",
        [
            (VisionModelMissingError("Vision model 'x'", 1, 1), "isn't downloaded"),
            (
                _wrapped(LemonadeServerDownError("10.0.0.5:13305")),
                "isn't answering",
            ),
            (_wrapped(InsufficientMemoryError("x")), "enough free memory"),
            (VisionAnswerCutOffError("x", 1, 1), "smaller or simpler photo"),
            (VLMExtractionError(VISION_OFF_ON_NPU), VISION_OFF_ON_NPU),
            (
                VLMExtractionError(VISION_NOT_INSTALLED),
                "(GAIA offers to download it). Then send",
            ),
            (ConnectionError("http://10.0.0.5:13305 /home/me/key sk-123"), ""),
        ],
    )
    def test_the_reason_for_a_chat_never_repeats_the_error(self, tmp_path, error, says):
        from gaia.messaging import ingest

        image = tmp_path / "photo.png"
        image.write_bytes(b"not-really-a-png")

        with patch.object(ingest, "VLMClient", side_effect=error):
            reason = ingest.ingest_image_to_vlm(str(image))["reason"]

        assert says in reason if says else reason == ""
        assert "ask again" not in reason
        assert not says or "photo" in reason
        assert "page 1" not in reason and "10.0.0.5" not in reason


# ============================================================================
# A vision model the catalog says isn't downloaded is reported, not fetched
# ============================================================================

_OK = {"choices": [{"message": {"content": "text"}}]}
_GEMMA = "Gemma-4-E4B-it-GGUF"


def _catalog(*entries):
    return {"data": list(entries)}


class TestMissingVisionModelPreflight:
    def test_an_explicitly_missing_model_is_reported_before_the_request(self, vlm):
        vlm.client.list_models.return_value = _catalog(
            {"id": _GEMMA, "downloaded": False, "size": 5.56}
        )

        with pytest.raises(VLMExtractionError) as excinfo:
            vlm.extract_from_image(PNG, page_num=3, image_num=2)

        message = str(excinfo.value)
        assert "5.56 GB" in message
        assert VISION_DOWNLOAD_HINT in message
        assert "`" not in message and "gaia " not in message
        assert (excinfo.value.page_num, excinfo.value.image_num) == (3, 2)
        vlm.client.list_models.assert_called_once_with(show_all=True)
        vlm.client.chat_completions.assert_not_called()

    def test_a_model_with_no_size_names_none(self, vlm):
        vlm.vlm_model = "Qwen3-VL-4B-Instruct-GGUF"
        vlm.client.list_models.return_value = _catalog(
            {"id": "Qwen3-VL-4B-Instruct-GGUF", "downloaded": False}
        )

        with pytest.raises(VLMExtractionError) as excinfo:
            vlm.extract_from_image(PNG)

        assert VISION_DOWNLOAD_HINT in str(excinfo.value)
        assert "GB)" not in str(excinfo.value)
        vlm.client.chat_completions.assert_not_called()

    def test_ids_match_case_insensitively_like_the_rest_of_the_client(self, vlm):
        vlm.client.list_models.return_value = _catalog(
            {"id": _GEMMA.lower(), "downloaded": False}
        )

        with pytest.raises(VLMExtractionError):
            vlm.extract_from_image(PNG)

    @pytest.mark.parametrize(
        "catalog",
        [
            pytest.param(_catalog(), id="model-not-listed"),
            pytest.param(
                _catalog({"id": "Other-GGUF", "downloaded": False}),
                id="only-another-model-missing",
            ),
            pytest.param(_catalog({"id": _GEMMA}), id="no-downloaded-field"),
            pytest.param(
                _catalog({"id": _GEMMA, "downloaded": None}), id="downloaded-null"
            ),
            pytest.param(_catalog({"id": _GEMMA, "downloaded": True}), id="downloaded"),
            pytest.param({"object": "list"}, id="no-data-key"),
            pytest.param(["not", "a", "dict"], id="not-a-dict"),
        ],
    )
    def test_only_an_explicit_downloaded_false_blocks(self, vlm, catalog):
        vlm.client.list_models.return_value = catalog
        vlm.client.chat_completions.return_value = _OK

        assert vlm.extract_from_image(PNG) == "text"
        vlm.client.chat_completions.assert_called_once()

    def test_a_cloud_model_is_never_blocked(self, vlm):
        vlm.vlm_model = "openai.gpt-vision"
        vlm.client.list_models.return_value = _catalog(
            {
                "id": "openai.gpt-vision",
                "downloaded": False,
                "recipe": "cloud",
                "cloud_provider": "openai",
            }
        )
        vlm.client.chat_completions.return_value = _OK

        assert vlm.extract_from_image(PNG) == "text"

    def test_an_unreachable_catalog_leaves_the_request_authoritative(self, vlm):
        vlm.client.list_models.side_effect = LemonadeClientError("catalog unavailable")
        vlm.client.chat_completions.return_value = _OK

        assert vlm.extract_from_image(PNG) == "text"
        vlm.client.chat_completions.assert_called_once()

    def test_a_bug_in_the_check_is_not_swallowed(self, vlm):
        vlm.client.list_models.side_effect = AttributeError("broken")

        with pytest.raises(VLMExtractionError, match="broken"):
            vlm.extract_from_image(PNG)
        vlm.client.chat_completions.assert_not_called()

    def test_a_multi_image_document_reads_the_catalog_once(self, vlm):
        vlm.client.list_models.return_value = _catalog(
            {"id": _GEMMA, "downloaded": True}
        )
        vlm.client.chat_completions.return_value = _OK

        for page in range(1, 6):
            vlm.extract_from_image(PNG, page_num=page)

        vlm.client.list_models.assert_called_once()
        assert vlm.client.chat_completions.call_count == 5

    def test_a_missing_model_is_rechecked_so_a_download_unblocks_it(self, vlm):
        vlm.client.list_models.side_effect = [
            _catalog({"id": _GEMMA, "downloaded": False}),
            _catalog({"id": _GEMMA, "downloaded": True}),
        ]
        vlm.client.chat_completions.return_value = _OK

        with pytest.raises(VLMExtractionError):
            vlm.extract_from_image(PNG)
        assert vlm.extract_from_image(PNG) == "text"
        assert vlm.client.list_models.call_count == 2
