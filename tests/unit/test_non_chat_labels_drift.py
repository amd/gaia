# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Every model picker hides the same models: the ones that can't hold a conversation."""

import re
from pathlib import Path

import pytest

from gaia.installer.model_choice import NON_CHAT_LABELS
from gaia.ui.routers.providers import _is_chat_model

REPO_ROOT = Path(__file__).resolve().parents[2]


def _between(path: str, start: str, end: str) -> str:
    text = (REPO_ROOT / path).read_text(encoding="utf-8")
    assert start in text, f"{path} no longer holds {start!r}: update this test"
    return text.split(start, 1)[1].split(end, 1)[0]


def _cpp() -> str:
    return _between(
        "cpp/agents/gaiacpp/stdio_server.cpp", "switchableChatModels(", "\n}"
    )


def _go() -> str:
    return _between("tui/internal/lemonade/catalog.go", "func isChatModel(", "\n}")


def _cpp_labels() -> set:
    listed = re.search(r"notChat = \{(.*?)\};", _cpp(), re.S)
    assert listed, "the notChat set moved: update this test"
    return set(re.findall(r'"([^"]+)"', listed.group(1)))


def _go_labels() -> set:
    listed = re.search(r"switch label \{\s*case (.*?):\s*other = true", _go(), re.S)
    assert listed, "the label switch moved: update this test"
    return set(re.findall(r'"([^"]+)"', listed.group(1)))


@pytest.mark.parametrize("labels", [_cpp_labels, _go_labels], ids=["gaiacpp", "tui"])
def test_every_picker_hides_the_same_labels(labels):
    assert labels() == set(NON_CHAT_LABELS)


@pytest.mark.parametrize("body", [_cpp, _go], ids=["gaiacpp", "tui"])
def test_every_picker_hides_single_turn_models(body):
    assert '"single-turn"' in body()


def test_the_agent_ui_hides_single_turn_models_even_when_labelled_chat():
    assert not _is_chat_model({"labels": ["chat", "single-turn"]})
    assert _is_chat_model({"labels": ["chat", "audio"]})
