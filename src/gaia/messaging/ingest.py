# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Helpers to ingest uploaded media into VLM and RAG pipelines.

Provides small, testable wrappers around `VLMClient` and a chat session's RAG so
messaging adapters can hand off downloaded files for processing.
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING, Any, Dict

from gaia.llm.lemonade_client import (
    VISION_NOT_INSTALLED,
    VISION_OFF_ON_NPU,
    InsufficientMemoryError,
    LemonadeServerDownError,
)
from gaia.llm.surface_hints import VISION_DOWNLOAD_HINT
from gaia.llm.vlm_client import (
    VisionAnswerCutOffError,
    VisionModelMissingError,
    VLMClient,
)

if TYPE_CHECKING:
    from gaia.chat.sdk import AgentSDK

log = logging.getLogger(__name__)


def ingest_image_to_vlm(image_path: str, vlm_model: str = None) -> Dict[str, Any]:
    """Run VLM extraction on an image file and return results.

    Returns dict with keys: status, text, model, error (if any), and reason
    when reading failed: the part of it that is safe to send to a chat.
    """
    if not os.path.exists(image_path):
        return {"status": "error", "error": "file_not_found", "path": image_path}

    try:
        client = VLMClient(vlm_model=vlm_model) if vlm_model else VLMClient()
        with open(image_path, "rb") as f:
            image_bytes = f.read()
        text = client.extract_from_image(image_bytes)
        return {"status": "success", "text": text, "model": client.vlm_model}
    except Exception as e:  # pragma: no cover - integration depends on Lemonade
        log.exception("VLM ingestion failed")
        return {
            "status": "error",
            "error": str(e),
            "reason": _chat_safe_reason(e),
            "path": image_path,
        }


def _chat_safe_reason(error: Exception) -> str:
    """Why the image wasn't read and what to do, for a remote chat.

    Only fixed sentences: an error's own text can name a server address, a
    file path or a key. Empty when the cause isn't one of these.
    """
    if isinstance(error, VisionAnswerCutOffError):
        return (
            "The model reached its limit before it wrote anything. "
            "Try a smaller or simpler photo."
        )
    if isinstance(error, VisionModelMissingError):
        reason = f"The vision model isn't downloaded yet. {VISION_DOWNLOAD_HINT}"
    else:
        reason = next(
            (r for r in (VISION_OFF_ON_NPU, VISION_NOT_INSTALLED) if r in str(error)),
            "",
        )
    if reason:
        # These were written for a file that is still there; the photo is deleted.
        reason = reason.replace(", then ask again.", ".")
        return f"{reason} Then send the photo again."
    # The client wraps what went wrong, so the typed error is further down.
    cause: BaseException | None = error
    while cause is not None:
        if isinstance(cause, LemonadeServerDownError):
            return (
                "The model server isn't answering. Check that it's running, "
                "then send the photo again."
            )
        if isinstance(cause, InsufficientMemoryError):
            return (
                "Your PC doesn't have enough free memory. Close some apps, "
                "then send the photo again."
            )
        cause = cause.__cause__
    return ""


def ingest_document_to_rag(file_path: str, session: AgentSDK) -> bool:
    """Index a document into ``session`` so that chat's replies can draw on it.

    Returns True when the document was indexed.
    """
    if session.rag_enabled:
        return session.add_document(file_path)
    from gaia.agents.registry import machine_embedding_model

    return session.enable_rag(
        documents=[file_path], embedding_model=machine_embedding_model()
    )
