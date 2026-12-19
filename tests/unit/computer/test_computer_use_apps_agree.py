# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The two apps restate facts the backend owns, so they must not drift.

The desktop app's main process and the terminal app each save the level
themselves, decide whether the lock is set, and (the terminal app) decide which
chat models are too small. Each keeps its own copy; these tests pin the copies
to the Python source.
"""

import inspect
import re
from pathlib import Path

from gaia.computer import origin, store
from gaia.computer.gate import LOCK_ENV, Gate
from gaia.llm.lemonade_client import MODELS

REPO = Path(__file__).resolve().parents[3]
GO = REPO / "tui" / "internal" / "computeruse" / "computeruse.go"
GO_COMPACT = REPO / "tui" / "internal" / "catalog" / "compactmodels.go"
GO_ORIGIN = REPO / "tui" / "internal" / "computeruse" / "origin.go"
TERMINAL = (
    REPO / "src" / "gaia" / "apps" / "webui" / "services" / "terminal-manager.cjs"
)
ELECTRON = REPO / "src" / "gaia" / "apps" / "webui" / "services" / "computer-use.cjs"


def _strings(text: str, opening: str) -> list[str]:
    """The quoted strings in the bracketed list that follows ``opening``."""
    start = text.index(opening) + len(opening)
    end = min(i for i in (text.find("}", start), text.find("]", start)) if i != -1)
    return re.findall(r'"([^"]+)"', text[start:end])


def _gate_lock_values() -> set[str]:
    source = inspect.getsource(Gate.locked_off)
    return set(re.findall(r'"([^"]+)"', source.split("return value in", 1)[1]))


def test_the_lock_is_spelled_the_same_in_both_apps():
    wanted = _gate_lock_values()
    assert "off" in wanted and "locked" in wanted
    go = GO.read_text(encoding="utf-8")
    electron = ELECTRON.read_text(encoding="utf-8")

    assert set(_strings(go, "var lockValues = []string{")) == wanted
    assert set(_strings(electron, "const LOCKED_VALUES = new Set([")) == wanted
    assert f'LockEnv = "{LOCK_ENV}"' in re.sub(r"\s+", " ", go)
    assert f'const LOCK_ENV = "{LOCK_ENV}";' in electron


def test_both_apps_save_the_level_where_the_backend_reads_it():
    go = re.sub(r"\s+", " ", GO.read_text(encoding="utf-8"))
    electron = ELECTRON.read_text(encoding="utf-8")

    assert f'CredentialTarget = "{store.KEYRING_SERVICE}"' in go
    assert f'CredentialUser = "{store.KEYRING_LEVEL_KEY}"' in go
    assert f'const CREDENTIAL_TARGET = "{store.KEYRING_SERVICE}";' in electron
    assert f'const CREDENTIAL_USER = "{store.KEYRING_LEVEL_KEY}";' in electron


def test_the_terminal_app_calls_the_same_chat_models_too_small():
    compact = {
        spec.model_id for spec in MODELS.values() if spec.feature_tier == "compact"
    }
    assert compact, "no compact model found: the tier table moved"

    listed = _strings(
        GO_COMPACT.read_text(encoding="utf-8"), "var compactChatModels = []string{"
    )
    assert set(listed) == compact
    assert len(listed) == len(set(listed))


def test_nothing_that_ships_is_built_with_the_test_credential_tag():
    # Only a build with this tag can be pointed at a throwaway credential entry.
    tag = "computerusetest"
    shipped = [REPO / ".github", REPO / "scripts", REPO / "installer", REPO / "util"]
    named = [
        str(path.relative_to(REPO))
        for folder in shipped
        if folder.is_dir()
        for path in folder.rglob("*")
        if path.is_file()
        and path.suffix not in {".png", ".ico", ".icns", ".exe", ".zip"}
        and tag in path.read_text(encoding="utf-8", errors="ignore")
    ]
    assert named == []


def test_the_command_and_the_terminal_app_agree_on_what_counts_as_gaia():
    go = GO_ORIGIN.read_text(encoding="utf-8")
    assert f'const AgentShellEnv = "{origin.AGENT_SHELL_ENV}"' in go
    assert f'const interpreterPrefix = "{origin.INTERPRETER_PREFIX}"' in go
    for opening, python in (
        ("var agentProcessNames = []string{", origin.AGENT_PROCESS_NAMES),
        ("var interpreterNames = []string{", origin.INTERPRETER_NAMES),
        ("var agentCommandMarkers = []string{", origin.AGENT_COMMAND_MARKERS),
    ):
        listed = tuple(word.replace("\\\\", "\\") for word in _strings(go, opening))
        assert listed == python, opening
    # Names and markers are matched in lower case on both sides.
    for word in origin.AGENT_PROCESS_NAMES + origin.AGENT_COMMAND_MARKERS:
        assert word == word.lower()


def test_the_desktop_terminal_sets_the_marker_the_command_reads():
    terminal = TERMINAL.read_text(encoding="utf-8")
    assert f'const AGENT_SHELL_ENV = "{origin.AGENT_SHELL_ENV}";' in terminal
    assert 'commandEnv[AGENT_SHELL_ENV] = "1";' in terminal
