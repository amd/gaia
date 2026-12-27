# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""gaiacpp and the Python agent screen the same programs for a credential-file read.

``shellCredentialReadRefusal`` in ``cpp/src/security.cpp`` carries its own copy
of the lists in ``shell_tools``; these tests keep them equal, so a program one
agent refuses on ``~/.ssh/id_rsa`` is never run unscreened by the other.
"""

import re
from pathlib import Path

import pytest

from gaia.agents.tools import shell_tools

_SOURCE = Path(__file__).resolve().parents[2] / "cpp" / "src" / "security.cpp"

#: What gaiacpp screens and the Python agent does not: a shell sourcing a file
#: runs it and prints nothing, which the Python agent judges as a script run.
_CPP_ONLY_READERS = {"source", "."}


def _cpp_set(name):
    text = _SOURCE.read_text(encoding="utf-8")
    body = re.search(r"std::string shellCredentialReadRefusal\(.*?\n\}\n", text, re.S)
    assert body, f"shellCredentialReadRefusal not found in {_SOURCE}"
    found = re.search(
        rf"static const std::set<std::string> {name} = \{{(.*?)\}};",
        body.group(0),
        re.S,
    )
    assert found, f"{name} not found in shellCredentialReadRefusal"
    words = re.findall(r'"([^"]+)"', found.group(1))
    assert words and len(words) == len(set(words)), f"{name} is empty or repeats a name"
    return set(words)


def test_gaiacpp_screens_every_reader_the_python_agent_screens():
    cpp = _cpp_set("readers")
    python = set(shell_tools._CREDENTIAL_READERS)

    assert sorted(python - cpp) == []
    assert cpp - python == _CPP_ONLY_READERS


@pytest.mark.parametrize(
    "name, python",
    [
        ("copiers", shell_tools._COPIERS),
        ("uploaders", shell_tools._UPLOADERS),
    ],
)
def test_the_copier_and_uploader_lists_match(name, python):
    assert _cpp_set(name) == set(python)
