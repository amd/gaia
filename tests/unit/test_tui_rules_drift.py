# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The TUI's Go copies of small Python rules must match the Python ones."""

import re
from pathlib import Path

from gaia.audio import lemonade_tts
from gaia.config import GaiaConfig
from gaia.llm import lemonade_client, model_server_info

TUI = Path(__file__).parents[2] / "tui" / "internal"
CAPACITY = TUI / "lemonade" / "capacity.go"
NPU_BACKEND = TUI / "lemonade" / "npubackend.go"
OFFERED = TUI / "speech" / "offered.go"


def _go(path: Path, pattern: str) -> str:
    match = re.search(pattern, path.read_text(encoding="utf-8"), re.S | re.M)
    assert match, f"{pattern!r} not found in {path}; update this test with the rename"
    return match[1]


def _go_set(path: Path, name: str) -> set:
    body = _go(path, rf"^var {name} = map\[string\]bool\{{(.*?)\}}")
    return set(re.findall(r'"([^"]+)":\s*true', body))


def _go_number(path: Path, name: str) -> float:
    return float(_go(path, rf"^\s*{name}\s*=\s*([\d.]+)"))


def test_usable_backend_states_match():
    assert (
        _go_set(CAPACITY, "usableBackendStates") == model_server_info._USABLE_STATES
    ), "tui/internal/lemonade/capacity.go and gaia.llm.model_server_info differ"


def test_fixable_backend_states_match():
    assert (
        _go_set(NPU_BACKEND, "backendFixable")
        == lemonade_client._BACKEND_FIXABLE_STATES
    ), "tui/internal/lemonade/npubackend.go and gaia.llm.lemonade_client differ"


def test_preinstalled_engines_match():
    assert (
        _go_set(NPU_BACKEND, "preinstalledEngines")
        == lemonade_client.PREINSTALLED_ENGINE_RECIPES
    ), "tui/internal/lemonade/npubackend.go and gaia.llm.lemonade_client differ"


def test_speech_platforms_match():
    body = _go(OFFERED, r"^var testedPlatforms = \[\]string\{(.*?)\}")
    # Go names Windows "windows"; Python's sys.platform says "win32".
    python = [
        {"win32": "windows"}.get(p, p)
        for p in GaiaConfig.TESTED_SPEECH_OUTPUT_PLATFORMS
    ]
    assert (
        re.findall(r'"([^"]+)"', body) == python
    ), "tui/internal/speech/offered.go and gaia.config differ"


def test_speech_length_limits_match():
    go = {
        name: _go_number(OFFERED, name)
        for name in ("maxWordsPerSecond", "truncatedFraction", "minWordsToCheck")
    }
    assert go == {
        "maxWordsPerSecond": lemonade_tts.MAX_WORDS_PER_SECOND,
        "truncatedFraction": lemonade_tts.TRUNCATED_FRACTION,
        "minWordsToCheck": lemonade_tts.MIN_WORDS_TO_CHECK,
    }, "tui/internal/speech/offered.go and gaia.audio.lemonade_tts differ"
