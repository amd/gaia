# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""local_chat_model says when it passes over the chat's own model."""

from unittest.mock import patch

from gaia.llm import local_model

DEFAULT = "Gemma-4-E4B-it-GGUF"
CHAT = "Qwen4-35B-A3B-GGUF"


def _pick(downloaded):
    with (
        patch(
            "gaia.llm.lemonade_client.resolve_default_chat_model",
            return_value=DEFAULT,
        ),
        patch("gaia.llm.lemonade_client.resolve_chat_model", return_value=CHAT),
        patch("gaia.llm.hybrid.start_model", side_effect=lambda m: m),
        patch.object(local_model, "runs_on_this_pc", return_value=True),
        patch.object(
            local_model, "downloaded_on_this_pc", side_effect=lambda m: m in downloaded
        ),
        patch.object(local_model, "logger") as logger,
    ):
        return local_model.local_chat_model(), logger


def test_falling_back_to_the_default_logs_both_models():
    model, logger = _pick(downloaded={DEFAULT})

    assert model == DEFAULT
    logger.info.assert_called_once()
    args = logger.info.call_args.args
    assert DEFAULT in args and CHAT in args


def test_using_the_chat_model_logs_nothing():
    model, logger = _pick(downloaded={DEFAULT, CHAT})

    assert model == CHAT
    logger.info.assert_not_called()
