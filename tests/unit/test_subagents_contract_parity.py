# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The sub-agent contract is one set of values in three places.

``docs/spec/sub-agents.mdx`` states it, ``cpp/include/gaia/subagents.h`` implements it for
gaiacpp and gaiacode, and ``gaia.agents.tools.delegate_tools`` implements it for the Python
agent. These tests keep the three equal.
"""

import ast
import json
import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_DOC = _ROOT / "docs" / "spec" / "sub-agents.mdx"
_HEADER = _ROOT / "cpp" / "include" / "gaia" / "subagents.h"
_SOURCE = _ROOT / "cpp" / "src" / "subagents.cpp"
_GAIACPP_KINDS = _ROOT / "cpp" / "agents" / "gaiacpp" / "delegation.cpp"
_GAIACODE_KINDS = _ROOT / "cpp" / "agents" / "gaiacode" / "code_helpers.cpp"
_PYTHON = _ROOT / "src" / "gaia" / "agents" / "tools" / "delegate_tools.py"


def _contract():
    text = _DOC.read_text(encoding="utf-8")
    block = re.search(r"```json contract\n(.*?)\n```", text, re.S)
    assert block, f"no ```json contract block in {_DOC}"
    return json.loads(block.group(1))


def _cpp_constant(name):
    text = _HEADER.read_text(encoding="utf-8")
    found = re.search(
        rf"inline constexpr (?:int|const char\*) {name} = (\"[^\"]*\"|\d+);", text
    )
    assert found, f"{name} not found in {_HEADER}"
    return json.loads(found.group(1))


def _kind_names(path):
    """The helper kinds a C++ file defines, in order: the name given to each ``HelperType``."""
    text = path.read_text(encoding="utf-8")
    kinds = []
    for variable in re.findall(r"^\s+HelperType (\w+);", text, re.M):
        name = re.search(rf"^\s+{variable}\.name = \"(\w+)\";", text, re.M)
        assert name, f"HelperType {variable} in {path} is given no name"
        kinds.append(name.group(1))
    return kinds


def _python_constants():
    """Top-level constants of the Python module, read without importing it."""
    values = {}
    tree = ast.parse(_PYTHON.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name):
                try:
                    values[target.id] = ast.literal_eval(node.value)
                except ValueError:
                    continue
    return values


CPP_NAMES = {
    "tool": "kDelegateToolName",
    "default_kind": "kDefaultHelperKind",
    "progress_phase": "kHelperProgressPhase",
    "max_tasks": "kMaxHelperTasks",
    "max_shared_helpers": "kMaxSharedHelpers",
    "cloud_width": "kCloudHelperWidth",
    "local_width_cap": "kLocalHelperWidth",
    "helper_steps": "kHelperMaxSteps",
    "helper_timeout_s": "kHelperTimeoutSeconds",
    "conclusion_chars": "kConclusionChars",
    "task_echo_chars": "kTaskEchoChars",
    "error_chars": "kHelperErrorChars",
    "share_bytes": "kHelperShareBytes",
    "worth_spreading_bytes": "kWorthSpreadingBytes",
}

# local_width_cap has no Python value: that agent runs local helpers one at a time.
PYTHON_NAMES = {
    "tool": "DELEGATE_TOOL_NAME",
    "default_kind": "DEFAULT_HELPER_KIND",
    "progress_phase": "HELPER_PROGRESS_PHASE",
    "max_tasks": "MAX_HELPER_TASKS",
    "max_shared_helpers": "MAX_SHARED_HELPERS",
    "cloud_width": "CLOUD_HELPER_WIDTH",
    "helper_steps": "HELPER_MAX_STEPS",
    "helper_timeout_s": "HELPER_TIMEOUT_S",
    "conclusion_chars": "CONCLUSION_CHARS",
    "task_echo_chars": "TASK_ECHO_CHARS",
    "error_chars": "ERROR_CHARS",
    "share_bytes": "HELPER_SHARE_BYTES",
    "worth_spreading_bytes": "WORTH_SPREADING_BYTES",
    "max_helpers_env": "MAX_HELPERS_ENV",
}


@pytest.mark.parametrize("key, name", sorted(CPP_NAMES.items()))
def test_the_native_agents_use_the_contracts_value(key, name):
    assert _cpp_constant(name) == _contract()[key]


def test_the_native_agents_offer_the_contracts_kinds():
    contract = _contract()
    # gaiacpp defines its reader and takes "code" from gaiacode's coderHelper().
    assert "coderHelper(" in _GAIACPP_KINDS.read_text(encoding="utf-8")
    gaiacode = _kind_names(_GAIACODE_KINDS)
    assert gaiacode[0] == "code", "coderHelper() is expected first in code_helpers.cpp"
    assert _kind_names(_GAIACPP_KINDS) + gaiacode[:1] == contract["kinds"]["gaiacpp"]
    assert gaiacode[1:] == contract["kinds"]["gaiacode"]
    for kinds in contract["kinds"].values():
        assert kinds[0] == contract["default_kind"]


def test_the_native_agents_use_the_contracts_words():
    source = _SOURCE.read_text(encoding="utf-8")
    contract = _contract()
    for field in contract["task_fields"]:
        assert f'"{field}"' in source, field
    for word in contract["statuses"] + contract["reasons"]:
        # step_limit and loop come from the agent loop's stop_reason, not this file.
        if word in ("step_limit", "loop"):
            continue
        assert f'"{word}"' in source, word


def _python_or_skip():
    if not _PYTHON.exists():
        pytest.skip(
            f"{_PYTHON.relative_to(_ROOT)} is not in this checkout: the Python agent's "
            "delegate_task has not landed yet (amd/gaia#8447). This check runs once it has."
        )
    return _python_constants()


@pytest.mark.parametrize("key, name", sorted(PYTHON_NAMES.items()))
def test_the_python_agent_uses_the_contracts_value(key, name):
    python = _python_or_skip()
    assert name in python, f"{name} is not a constant of {_PYTHON}"
    assert python[name] == _contract()[key]


def test_the_python_agent_offers_the_contracts_kinds_and_words():
    python = _python_or_skip()
    contract = _contract()
    assert list(python["HELPER_KINDS"]) == contract["kinds"]["gaiapy"]
    text = _PYTHON.read_text(encoding="utf-8")
    for field in contract["task_fields"]:
        assert f'"{field}"' in text, field
    lacks = contract["reasons_gaiapy_lacks"]
    for word in contract["statuses"] + contract["reasons"]:
        if word in lacks:
            # Stated in the contract as a gap; the entry goes once the agent reports it.
            assert (
                f'"{word}"' not in text
            ), f"{word} is reported now: drop it from reasons_gaiapy_lacks"
        else:
            assert f'"{word}"' in text, word
