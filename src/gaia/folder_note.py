# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The note that tells a chat's agent which folders it works in.

The Agent UI leads every message with it. Anything that needs the user's own
words takes it off again. gaiacpp does the same in ``history_summary.cpp``; the
cases in ``tests/fixtures/folder_note_cases.json`` hold the two together.
"""

from typing import List

_NOTE_OPENINGS = (
    "[This chat is working in the folder ",
    "[This chat is working in these folders: ",
)


def with_folder_note(message: str, folders: List[str]) -> str:
    """*message* as sent to the chat's agent, led by a note naming *folders*."""
    # A granted folder only widens the scope; the model must also be told it.
    if not folders:
        return message
    if len(folders) == 1:
        note = (
            f"{_NOTE_OPENINGS[0]}{folders[0]}. When the user "
            'says "this folder" or "here", they mean it.]'
        )
    else:
        note = (
            f"{_NOTE_OPENINGS[1]}{', '.join(folders)}. "
            'When the user says "this folder" or "here", they mean these.]'
        )
    return f"{note}\n\n{message}"


def without_folder_note(message: str) -> str:
    """*message* without the note :func:`with_folder_note` leads it with."""
    if message.startswith(_NOTE_OPENINGS):
        _note, sep, rest = message.partition("]\n\n")
        if sep:
            return rest
    return message
