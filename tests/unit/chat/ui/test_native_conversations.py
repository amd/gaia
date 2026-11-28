# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A deleted chat is queued for gaiacpp to forget, and a failure blocks the delete."""

import pytest

from gaia.ui import native_conversations


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(native_conversations, "_home", lambda: tmp_path)
    return tmp_path


def test_nothing_is_written_when_gaiacpp_keeps_no_conversations(home):
    assert native_conversations.forget_session("chat-1") is False
    assert not (home / native_conversations.PENDING_NAME).exists()


def test_each_deleted_chat_is_one_line_gaiacpp_reads(home):
    (home / native_conversations.STORE_NAME).write_bytes(b"")
    assert native_conversations.forget_session("chat-1") is True
    assert native_conversations.forget_session("chat-2") is True
    pending = home / native_conversations.PENDING_NAME
    assert pending.read_text(encoding="utf-8") == "chat-1\nchat-2\n"


def test_an_id_that_would_add_a_line_is_refused(home):
    (home / native_conversations.STORE_NAME).write_bytes(b"")
    with pytest.raises(ValueError):
        native_conversations.forget_session("chat-1\n*")
    assert not (home / native_conversations.PENDING_NAME).exists()


def test_the_file_names_match_what_gaiacpp_reads():
    """The C++ store builds the same two names; a rename on one side breaks deletion."""
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[4] / "cpp" / "src" / "conversation_store.cpp"
    )
    text = source.read_text(encoding="utf-8")
    assert f'"{native_conversations.STORE_NAME}"' in text
    assert f'"{native_conversations.PENDING_NAME}"' in text


def test_a_list_that_cannot_be_written_stops_the_chat_delete(home, monkeypatch):
    """The endpoint turns this OSError into a 500 and leaves the chat in place."""
    (home / native_conversations.STORE_NAME).write_bytes(b"")
    (home / native_conversations.PENDING_NAME).mkdir()
    with pytest.raises(OSError):
        native_conversations.forget_session("chat-1")


def test_erasing_everything_is_one_line_that_stands_for_every_chat(home):
    (home / native_conversations.STORE_NAME).write_bytes(b"")
    assert native_conversations.forget_everything() is True
    pending = home / native_conversations.PENDING_NAME
    assert pending.read_text(encoding="utf-8") == "*\n"
    with pytest.raises(ValueError):
        native_conversations.forget_session("*")


def test_gaiacpp_strips_the_same_folder_note_the_app_adds():
    """gaiacpp keeps the user's words, not the note the app leads them with."""
    from pathlib import Path

    from gaia.ui.session_environment import _NOTE_OPENINGS

    source = (
        Path(__file__).resolve().parents[4]
        / "cpp"
        / "agents"
        / "gaiacpp"
        / "gaia_agent.cpp"
    )
    text = source.read_text(encoding="utf-8")
    for opening in _NOTE_OPENINGS:
        assert f'"{opening}"' in text, opening
