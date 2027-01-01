#!/usr/bin/env python3
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""
Vision-Language Model (VLM) client for extracting text from images.

Handles model loading/unloading and image-to-text extraction via Lemonade server.
"""

import base64
import logging
from typing import Optional

from gaia.credential_shapes import redact_url_userinfo
from gaia.daemon.broker_client import LeaseWaitCancelled
from gaia.env import load_env
from gaia.utils.image_alpha import UnreadableImageError, flatten_image_bytes
from gaia.utils.image_fit import fit_image_bytes

# Load environment variables from .env file
load_env()

logger = logging.getLogger(__name__)

# Magic bytes for common image formats
IMAGE_SIGNATURES = {
    b"\x89PNG\r\n\x1a\n": "image/png",
    b"\xff\xd8\xff": "image/jpeg",
    b"GIF87a": "image/gif",
    b"GIF89a": "image/gif",
    b"RIFF": "image/webp",  # WebP starts with RIFF...WEBP
    b"BM": "image/bmp",
}


def detect_image_mime_type(image_bytes: bytes) -> str:
    """
    Detect MIME type from image bytes using magic number signatures.

    Args:
        image_bytes: Raw image bytes

    Returns:
        MIME type string (e.g., "image/jpeg", "image/png")
        Defaults to "image/png" if format not detected.
    """
    for signature, mime_type in IMAGE_SIGNATURES.items():
        if image_bytes.startswith(signature):
            # Special case: WebP needs additional check for WEBP marker
            if signature == b"RIFF" and len(image_bytes) >= 12:
                if image_bytes[8:12] != b"WEBP":
                    continue
            return mime_type

    # Default to PNG if format not detected
    logger.debug("Could not detect image format, defaulting to image/png")
    return "image/png"


class VLMExtractionError(RuntimeError):
    """Vision extraction did not produce text (#3555).

    Raised instead of returning ``"[VLM extraction failed: …]"`` as the page's
    content. No caller anywhere checked for that prefix, so the message was
    chunked, embedded into the document index, retrieved, and quoted back as an
    answer — with nothing indicating the page had never been read.
    """

    def __init__(self, message: str, page_num: int = 1, image_num: int = 1):
        self.page_num = page_num
        self.image_num = image_num
        super().__init__(
            f"Vision extraction failed for page {page_num}, image {image_num}: "
            f"{message}"
        )


class VisionModelMissingError(VLMExtractionError):
    """The vision model isn't on this PC, so no image is read until it is downloaded."""


class VisionAnswerCutOffError(VLMExtractionError):
    """The model works, but reached its token limit before it wrote any text."""


class VLMClient:
    """
    VLM client for extracting text from images using Lemonade server.

    Handles:
    - Model loading (default: the model GAIA reads images with on this PC)
    - Image-to-markdown conversion
    """

    def __init__(
        self,
        vlm_model: Optional[str] = None,
        base_url: Optional[str] = None,
        auto_load: bool = True,
        api_key: Optional[str] = None,
    ):
        """
        Initialize VLM client.

        Args:
            vlm_model: Vision model to use for image extraction. Default:
                :func:`~gaia.llm.lemonade_client.resolve_local_vision_model`,
                a cloud model only when it is the saved ``vision_model``.
            base_url: Lemonade server API URL (defaults to LEMONADE_BASE_URL env var)
            auto_load: Load the VLM on each request when needed. A model the
                catalog lists as missing is reported before the request instead
                of being silently downloaded; an unlisted or unreachable catalog
                does not block.
            api_key: API key for an authenticated Lemonade server. Forwarded
                AS-IS to the inner ``LemonadeClient``, which handles the
                ``LEMONADE_API_KEY`` env-var fallback. VLMClient does NOT
                pre-resolve the env var (single source of truth).

        Raises:
            VLMExtractionError: no ``vlm_model`` was passed and reading images
                is off, because chat runs on an NPU model that reads none.
        """
        from gaia.llm.lemonade_client import (
            LemonadeClient,
            resolve_lemonade_base_url,
            resolve_local_vision_model,
            vision_off_reason,
        )

        # The one resolver: argument, LEMONADE_BASE_URL, GAIA's own embedded
        # server (a port chosen at start time), then the default. An inline
        # env-var default could not see the embedded server at all.
        base_url = resolve_lemonade_base_url(base_url)

        vlm_model = vlm_model or resolve_local_vision_model()
        if vlm_model is None:
            raise VLMExtractionError(vision_off_reason(base_url, api_key))

        self.vlm_model = vlm_model
        self.base_url = base_url

        # Hand the configured URL through whole. Decomposing it to host+port
        # rebuilt every request as http://host:13305/api/v1, which downgraded
        # https to http, dropped a reverse-proxy path prefix, and invented a
        # port for a URL that named none — so a remote or tunnelled server was
        # never actually contacted (#3553).
        self.client = LemonadeClient(
            model=vlm_model, base_url=base_url, api_key=api_key
        )

        # Base server URL (without the /api/vN suffix) for user-facing messages.
        self.server_url = self.client.base_url.rsplit("/api/", 1)[0]
        self.auto_load = auto_load
        self._vlm_catalog_checked = False

        logger.debug(
            f"VLM Client initialized: {self.vlm_model} at {redact_url_userinfo(self.server_url)}"
        )

    def check_availability(self) -> bool:
        """
        Check if VLM model is available on Lemonade server.

        Returns:
            True if model is available, False otherwise
        """
        try:
            models_response = self.client.list_models()
            available_models = [
                m.get("id", "") for m in models_response.get("data", [])
            ]

            if self.vlm_model in available_models:
                logger.debug(f"VLM model available: {self.vlm_model}")
                return True
            if self._use_downloaded_tested_model():
                return True
            else:
                logger.warning(f"❌ VLM model not found: {self.vlm_model}")
                logger.warning("")
                logger.warning("📥 To download this model:")
                logger.warning(
                    f"   1. Open Lemonade Model Manager ({redact_url_userinfo(self.server_url)})"
                )
                logger.warning(f"   2. Search for: {self.vlm_model}")
                logger.warning("   3. Click 'Download' to install the model")
                logger.warning("")
                logger.warning(
                    f"   Available models: {', '.join(available_models[:3])}..."
                )
                return False

        except Exception as e:
            logger.error(f"Failed to check VLM availability: {e}")
            logger.error(
                f"   Make sure Lemonade server is running at {redact_url_userinfo(self.server_url)}"
            )
            return False

    def extract_from_image(
        self,
        image_bytes: bytes,
        image_num: int = 1,
        page_num: int = 1,
        prompt: Optional[str] = None,
    ) -> str:
        """
        Extract text from an image using VLM.

        Args:
            image_bytes: Image as PNG/JPEG bytes. Transparency is flattened
                onto white first; an opaque image is sent unchanged.
            image_num: Image number on page (for logging)
            page_num: Page number (for logging)
            prompt: Custom extraction prompt (optional)

        Returns:
            Extracted text in markdown format

        Raises:
            VLMExtractionError: the page was not read. Never returns an error
                string — a caller that indexes the return value would otherwise
                index the error as content (#3555).
        """
        try:
            image_bytes = fit_image_bytes(flatten_image_bytes(image_bytes))
        except (UnreadableImageError, ValueError) as e:
            logger.error(f"Unreadable image {image_num} on page {page_num}: {e}")
            raise VLMExtractionError(str(e), page_num, image_num) from e

        image_b64 = base64.b64encode(image_bytes).decode("utf-8")
        mime_type = detect_image_mime_type(image_bytes)

        # Default prompt for text extraction
        if not prompt:
            prompt = """You are an OCR system. Extract ALL visible text from this image exactly as it appears.

Instructions:
1. Extract EVERY word you see - don't skip or paraphrase
   - Keep the text in its original language and script. Do NOT translate or
     transliterate it: Arabic stays Arabic, Chinese stays Chinese. Keep digits
     as written (٢٠٢٤ stays ٢٠٢٤, 2024 stays 2024).
2. Preserve exact formatting (headings, bold, bullets, tables)
3. If it's a table, format as markdown table
4. If it's a chart, describe what you see: [CHART: ...]
5. Do NOT add placeholders like "[Insert ...]"  - only extract actual text
6. Do NOT generate or invent content - only extract what you see

Output format: Clean markdown with the ACTUAL text from the image."""

        # Format message with image (OpenAI vision format)
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{mime_type};base64,{image_b64}"},
                    },
                ],
            }
        ]

        try:
            self._refuse_missing_vlm(page_num, image_num)

            import time

            start_time = time.time()

            logger.debug(
                f"VLM extracting from image {image_num} on page {page_num} ({mime_type})..."
            )
            logger.debug(
                f"   Image: {mime_type}, {len(image_b64)} chars base64 ({len(image_bytes)} bytes raw)"
            )

            # auto_download loads the model at its required ctx under the model-slot lease.
            response = self.client.chat_completions(
                model=self.vlm_model,
                messages=messages,
                temperature=0.1,  # Low temp for accurate extraction
                max_completion_tokens=4096,  # Increased for complex extractions
                timeout=300,  # VLM needs more time for complex forms (5 min)
                auto_download=self.auto_load,
            )

            elapsed = time.time() - start_time

            # Extract text from response
            if (
                isinstance(response, dict)
                and "choices" in response
                and len(response["choices"]) > 0
            ):
                choice = response["choices"][0]
                extracted_text = choice["message"]["content"]
                # Thinking counts against the limit, so it can leave no answer.
                # A blank image is empty too, but the model stops by itself.
                if (
                    not (extracted_text or "").strip()
                    and choice.get("finish_reason") == "length"
                ):
                    raise VisionAnswerCutOffError(
                        f"{self.vlm_model} reached its token limit before it "
                        "wrote any text. Try a smaller or simpler image.",
                        page_num,
                        image_num,
                    )
                size_kb = len(image_bytes) / 1024
                logger.debug(
                    f"Extracted {len(extracted_text)} chars from image {image_num} "
                    f"in {elapsed:.2f}s ({size_kb:.0f}KB image)"
                )
                return extracted_text
            else:
                # Check for specific error types and provide helpful messages
                error_msg = self._parse_vlm_error(response)
                logger.error(error_msg)
                raise VLMExtractionError(error_msg, page_num, image_num)

        except (VLMExtractionError, LeaseWaitCancelled):
            # A cancelled wait for the model is a stop, not a failed page.
            raise
        except Exception as e:
            logger.error(
                f"VLM extraction failed for page {page_num}, image {image_num}: {e}"
            )
            import traceback

            logger.debug(traceback.format_exc())
            raise VLMExtractionError(str(e), page_num, image_num) from e

    def _use_downloaded_tested_model(self, entries: Optional[list] = None) -> bool:
        """Switch to a downloaded tested vision model when ``vlm_model`` isn't one.

        ``entries`` is the full catalog (``show_all``); read here when not given.
        """
        from gaia.llm.lemonade_client import downloaded_vision_model

        if entries is None:
            catalog = self.client.list_models(show_all=True)
            entries = catalog.get("data", []) if isinstance(catalog, dict) else []
        substitute = downloaded_vision_model(self.vlm_model, entries, self.client)
        if not substitute:
            return False
        logger.info(
            f"Reading images with {substitute}: {self.vlm_model} is not downloaded"
        )
        self.vlm_model = substitute
        self._vlm_catalog_checked = True
        return True

    def _refuse_missing_vlm(self, page_num: int, image_num: int) -> None:
        """Raise when the catalog explicitly says the VLM isn't downloaded.

        Only an entry that matches the model and reports ``downloaded: false``
        blocks; an absent entry, a missing field or an unreachable catalog
        leaves the request path to decide. A non-blocking check is cached.
        """
        if self._vlm_catalog_checked:
            return
        from gaia.llm.lemonade_client import (
            LemonadeClientError,
            _model_ids_match,
            cloud_model_provider,
            listed_download_gb,
        )
        from gaia.llm.surface_hints import VISION_DOWNLOAD_HINT

        try:
            catalog = self.client.list_models(show_all=True)
        except LemonadeClientError as e:
            logger.debug(f"VLM catalog check skipped: {e}")
            self._vlm_catalog_checked = True
            return

        entries = catalog.get("data", []) if isinstance(catalog, dict) else []
        entry = next(
            (
                m
                for m in entries
                if isinstance(m, dict) and _model_ids_match(m.get("id"), self.vlm_model)
            ),
            None,
        )
        if (
            entry is None
            or entry.get("downloaded") is not False
            or cloud_model_provider(self.vlm_model, entry)
        ):
            self._vlm_catalog_checked = True
            return

        if self._use_downloaded_tested_model(entries):
            return

        size = listed_download_gb(self.vlm_model, entry.get("size"))
        size_hint = f" (about {size:g} GB)" if isinstance(size, (int, float)) else ""
        raise VisionModelMissingError(
            f"Vision model '{self.vlm_model}' is not downloaded{size_hint}, so "
            "GAIA can't read images yet; it will not download it during image "
            f"analysis. {VISION_DOWNLOAD_HINT}",
            page_num,
            image_num,
        )

    def _parse_vlm_error(self, response: dict) -> str:
        """Parse VLM error response and return a helpful error message."""
        if not isinstance(response, dict):
            return f"Unexpected response type: {type(response)}"

        # Check for nested error structure from Lemonade
        error = response.get("error", {})
        if isinstance(error, dict):
            details = error.get("details", {})
            inner_response = (
                details.get("response", {}) if isinstance(details, dict) else {}
            )
            inner_error = (
                inner_response.get("error", {})
                if isinstance(inner_response, dict)
                else {}
            )

            # Context size error
            if inner_error.get("type") == "exceed_context_size_error":
                n_ctx = inner_error.get("n_ctx", "unknown")
                n_prompt = inner_error.get("n_prompt_tokens", "unknown")
                return (
                    f"Context size too small! Image requires {n_prompt} tokens "
                    f"but model context is only {n_ctx}. "
                    f"To fix: Right-click Lemonade tray icon → Settings → "
                    f"set Context Size to 32768, then restart the model."
                )

            # Other backend errors
            if error.get("type") == "backend_error":
                msg = inner_error.get(
                    "message", error.get("message", "Unknown backend error")
                )
                return f"Backend error: {msg}"

        return f"Unexpected response format: {response}"

    def extract_from_page_images(self, images: list, page_num: int) -> list:
        """
        Extract text from multiple images on a page.

        Args:
            images: List of image dicts with 'image_bytes', 'width', 'height', etc.
            page_num: Page number

        Returns:
            List of dicts:
            [
                {
                    "image_num": 1,
                    "text": "extracted markdown",
                    "dimensions": "800x600",
                    "size_kb": 45.2
                },
                ...
            ]
            A picture whose answer was cut off has empty text and an "error".

        Raises:
            VisionAnswerCutOffError: a picture was cut off and no other picture
                on the page gave any text.
        """
        results = []
        cut_off = None

        for img_idx, img_data in enumerate(images, 1):
            error = None
            try:
                extracted_text = self.extract_from_image(
                    image_bytes=img_data["image_bytes"],
                    image_num=img_idx,
                    page_num=page_num,
                )
            except VisionAnswerCutOffError as e:
                logger.warning(str(e))
                extracted_text, error = "", e
                cut_off = cut_off or e

            results.append(
                {
                    "image_num": img_idx,
                    "text": extracted_text,
                    "dimensions": f"{img_data['width']}x{img_data['height']}",
                    "size_kb": img_data["size_kb"],
                }
            )
            if error:
                results[-1]["error"] = error

        if cut_off and not any((r["text"] or "").strip() for r in results):
            raise cut_off
        return results

    def cleanup(self):
        """
        Mark the end of a batch.

        Holds no local state: the model stays loaded on the server, and each
        request re-checks that it is loaded at the right context size.
        """
        logger.debug("VLM processing complete")

    def __enter__(self):
        """Context manager entry - the model loads on the first request."""
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit - cleanup VLM state."""
        self.cleanup()
