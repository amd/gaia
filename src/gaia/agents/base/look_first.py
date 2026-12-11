# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""An answer about the user's files that never looked at them.

A local model asked to review ``toybox/dates.py`` replied that the file does
not exist, and asked to explain it guessed — both without calling a tool. The
request named files in the workspace, so the answer could only have come from
the model's imagination. This finds those files so the loop can send the
agent to look once before it answers.
"""

from __future__ import annotations

import os
import re
from typing import List, Set

from gaia.agents.base.text_task import instruction_part

#: A path-like token: has a separator, or ends in a short file extension.
_PATH_TOKEN = re.compile(
    r"(?<![\w@])(?:[A-Za-z]:[\\/]|/)?[\w.\-]+(?:[\\/][\w.\-]+)+|"
    r"(?<![\w@/\\])[\w\-]+\.[A-Za-z][A-Za-z0-9]{0,5}\b"
)

LOOK_FIRST_PROMPT = (
    "You answered without opening anything, but the request is about {paths} "
    "in the workspace. Look with your tools first (search for it if that exact "
    "path isn't there), then answer from what you find."
)


#: Stands in for the working folder while tokenizing; has no space to split on.
_ROOT_MARK = "GAIAWORKFOLDER0"


def _mark_root(text: str, roots: Set[str]) -> str:
    """*text* with the working folder swapped for :data:`_ROOT_MARK`.

    A space in the folder's path would otherwise split it, and paths under it,
    into pieces that point at its parent.
    """
    forms = sorted(
        {r.rstrip("\\/") for r in roots if r.rstrip("\\/")}, key=len, reverse=True
    )
    if not forms:
        return text
    flags = re.IGNORECASE if os.name == "nt" else 0
    root_re = r"(?<![\w.\-\\/])(?:" + "|".join(re.escape(f) for f in forms) + ")"
    return re.sub(rf"{root_re}(?![\w\-]|\.\w)", _ROOT_MARK, text, flags=flags)


def named_workspace_paths(request: str, root: str) -> List[str]:
    """Paths *request* names that are, or sit in a folder that is, on disk.

    The working folder itself doesn't count: "You are working in X" says where,
    not what to look at.
    """
    root_real = os.path.realpath(root)
    text = _mark_root(instruction_part(request), {root, root_real})
    found: List[str] = []
    for token in _PATH_TOKEN.findall(text):
        token = token.rstrip(".")
        if token.startswith(_ROOT_MARK):
            token = root + token[len(_ROOT_MARK) :]
        if not token or token in found:
            continue
        path = os.path.realpath(
            token if os.path.isabs(token) else os.path.join(root_real, token)
        )
        if os.path.normcase(path) == os.path.normcase(root_real):
            continue
        parent = os.path.dirname(path)
        if os.path.exists(path) or (
            os.path.normcase(parent) != os.path.normcase(root_real)
            and os.path.isdir(parent)
        ):
            found.append(token)
    return found
