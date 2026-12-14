# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The Agent UI's copies of backend constants, pinned to Python.

The webui can't import Python, so it keeps its own copy of each limit below,
read here from source. The browser pane's blocked-port list is one of them: a
port missing there is a GAIA service a web page can reach. The tool-call JSON
filter is another, checked both as text and against a fixture both sides run.
"""

import json
import re
from pathlib import Path

import pytest

from gaia.agents.tools.audio_tools import SPEECH_MODEL_DOWNLOADED_PHASE
from gaia.agents.tools.session_tools import MAX_GROUP_NAME_CHARS
from gaia.audio.transcript_analysis import BOUNDARY_GAP_SECONDS
from gaia.llm.lemonade_client import DEFAULT_CONTEXT_SIZE, DEFAULT_PORT
from gaia.mcp import ports as mcp_ports
from gaia.ui.database import PLACEHOLDER_TITLES
from gaia.ui.models import MAX_SESSION_TITLE_CHARS
from gaia.ui.routers.speech import MAX_SPEECH_CHARS
from gaia.ui.routers.system import _MIN_CONTEXT_SIZE
from gaia.ui.sse_handler import _TOOL_CALL_JSON_SUB_RE, ANSWER_CHECK_PHASE

REPO = Path(__file__).resolve().parents[2]
WEBUI = "src/gaia/apps/webui"


def _only_match(rel: str, pattern: str) -> str:
    text = (REPO / rel).read_text(encoding="utf-8")
    found = re.findall(pattern, text)
    assert len(found) == 1, (
        f"{rel}: expected one match for {pattern!r}, found {len(found)}. "
        "If the line moved or was reworded, update the pattern here."
    )
    return found[0]


def _int_const(rel: str, name: str) -> int:
    return int(_only_match(rel, rf"const {name} = ([\d_]+);"))


def test_min_context_size_matches_python():
    ts = _int_const(f"{WEBUI}/src/utils/constants.ts", "MIN_CONTEXT_SIZE")
    assert ts == _MIN_CONTEXT_SIZE == DEFAULT_CONTEXT_SIZE, (
        f"webui MIN_CONTEXT_SIZE {ts} differs from "
        f"gaia.ui.routers.system._MIN_CONTEXT_SIZE {_MIN_CONTEXT_SIZE}; "
        "change both together."
    )


def test_max_session_title_chars_matches_python():
    ts = _int_const(f"{WEBUI}/src/utils/constants.ts", "MAX_SESSION_TITLE_CHARS")
    assert ts == MAX_SESSION_TITLE_CHARS, (
        f"webui MAX_SESSION_TITLE_CHARS {ts} differs from "
        f"gaia.ui.models.MAX_SESSION_TITLE_CHARS {MAX_SESSION_TITLE_CHARS}."
    )


def test_max_group_name_chars_matches_python():
    ts = _int_const(f"{WEBUI}/src/utils/constants.ts", "MAX_GROUP_NAME_CHARS")
    assert ts == MAX_GROUP_NAME_CHARS, (
        f"webui MAX_GROUP_NAME_CHARS {ts} differs from "
        f"gaia.agents.tools.session_tools.MAX_GROUP_NAME_CHARS {MAX_GROUP_NAME_CHARS}."
    )


def test_max_speech_chars_matches_python():
    ts = _int_const(f"{WEBUI}/src/utils/speechText.ts", "MAX_SPEECH_CHARS")
    assert ts == MAX_SPEECH_CHARS, (
        f"webui MAX_SPEECH_CHARS {ts} differs from "
        f"gaia.ui.routers.speech.MAX_SPEECH_CHARS {MAX_SPEECH_CHARS}."
    )


def test_placeholder_titles_match_python():
    rel = f"{WEBUI}/src/utils/sessionTitle.ts"
    body = _only_match(rel, r"const PLACEHOLDER_TITLES = new Set\(\[([^\]]*)\]\);")
    titles = re.findall(r"'([^']*)'", body)
    assert len(titles) == len(set(titles)), f"{rel} lists a title twice: {titles}"
    assert set(titles) == PLACEHOLDER_TITLES, (
        f"{rel} PLACEHOLDER_TITLES {sorted(titles)} differ from "
        f"gaia.ui.database.PLACEHOLDER_TITLES {sorted(PLACEHOLDER_TITLES)}."
    )


SERVICE_PORTS = f"{WEBUI}/services/browser-pane/service-ports.cjs"


def test_pane_blocks_lemonades_default_port():
    cjs = _int_const(SERVICE_PORTS, "LEMONADE_DEFAULT_PORT")
    assert cjs == DEFAULT_PORT, (
        f"{SERVICE_PORTS} LEMONADE_DEFAULT_PORT {cjs} differs from "
        f"gaia.llm.lemonade_client.DEFAULT_PORT {DEFAULT_PORT}: the browser pane "
        "would let pages reach Lemonade."
    )


def test_pane_blocks_every_mcp_port():
    body = _only_match(SERVICE_PORTS, r"const MCP_PORTS = \[([^\]]*)\];")
    cjs = sorted(int(p) for p in re.findall(r"\d+", body))
    python = sorted(
        value
        for name, value in vars(mcp_ports).items()
        if name.endswith("_PORT") and isinstance(value, int)
    )
    assert python, "gaia.mcp.ports defines no *_PORT constants; was it moved?"
    assert cjs == python, (
        f"{SERVICE_PORTS} MCP_PORTS {cjs} differ from the ports in "
        f"gaia/mcp/ports.py {python}: the browser pane would let pages reach "
        "a GAIA service."
    )


def _str_const(rel: str, name: str) -> str:
    return _only_match(rel, rf"""const {name} = ['"]([^'"]*)['"];""")


def test_same_item_seconds_matches_python():
    rel = f"{WEBUI}/src/components/RecordingProgress.tsx"
    ts = _int_const(rel, "SAME_ITEM_SECONDS")
    assert ts == BOUNDARY_GAP_SECONDS, (
        f"{rel} SAME_ITEM_SECONDS {ts} differs from "
        f"gaia.audio.transcript_analysis.BOUNDARY_GAP_SECONDS {BOUNDARY_GAP_SECONDS}."
    )


def test_answer_check_phase_matches_python():
    rel = f"{WEBUI}/src/components/ChatView.tsx"
    ts = _str_const(rel, "ANSWER_CHECK_PHASE")
    assert ts == ANSWER_CHECK_PHASE, (
        f"{rel} ANSWER_CHECK_PHASE {ts!r} differs from "
        f"gaia.ui.sse_handler.ANSWER_CHECK_PHASE {ANSWER_CHECK_PHASE!r}: a "
        "check's reply would be added to the draft answer instead of replacing it."
    )


def test_speech_model_downloaded_phase_matches_python():
    rel = f"{WEBUI}/src/utils/statusEvents.ts"
    ts = _str_const(rel, "SPEECH_MODEL_DOWNLOADED")
    assert ts == SPEECH_MODEL_DOWNLOADED_PHASE, (
        f"{rel} SPEECH_MODEL_DOWNLOADED {ts!r} differs from "
        "gaia.agents.tools.audio_tools.SPEECH_MODEL_DOWNLOADED_PHASE "
        f"{SPEECH_MODEL_DOWNLOADED_PHASE!r}."
    )


def test_update_error_mark_matches_the_updater():
    renderer = f"{WEBUI}/src/hooks/updateError.ts"
    updater = f"{WEBUI}/services/auto-updater.cjs"
    read = _str_const(renderer, "USER_ERROR_MARK")
    written = _str_const(updater, "USER_ERROR_MARK")
    assert read == written, (
        f"{renderer} looks for {read!r} but {updater} writes {written!r}: "
        "update errors would show as raw JSON."
    )


TOOL_CALL_JSON_TS = f"{WEBUI}/src/utils/toolCallJson.ts"
TOOL_CALL_JSON_CASES = json.loads(
    (REPO / "tests/fixtures/webui/tool_call_json_filter.json").read_text(
        encoding="utf-8"
    )
)["cases"]


def test_tool_call_json_filter_is_the_backends_pattern():
    ts = _only_match(
        TOOL_CALL_JSON_TS, r"(?m)^export const TOOL_CALL_JSON_SUB_RE = /(.+)/g;$"
    )
    python = _TOOL_CALL_JSON_SUB_RE.pattern
    # The TS literal has no flag for DOTALL, which only changes what "." matches.
    assert "." not in python, "the backend pattern now uses '.'; give TS the s flag"
    assert ts == python, (
        f"{TOOL_CALL_JSON_TS} TOOL_CALL_JSON_SUB_RE differs from "
        "gaia.ui.sse_handler._TOOL_CALL_JSON_SUB_RE; change both together and "
        "add a case to tests/fixtures/webui/tool_call_json_filter.json."
    )


def test_tool_call_json_cases_cover_both_outcomes():
    stripped = [c for c in TOOL_CALL_JSON_CASES if c["input"] != c["expected"]]
    kept = [c for c in TOOL_CALL_JSON_CASES if c["input"] == c["expected"]]
    assert stripped and kept, "the fixture needs cases that strip and cases that keep"


@pytest.mark.parametrize(
    "case", TOOL_CALL_JSON_CASES, ids=[c["name"] for c in TOOL_CALL_JSON_CASES]
)
def test_tool_call_json_filter_cases(case):
    assert _TOOL_CALL_JSON_SUB_RE.sub("", case["input"]) == case["expected"]
