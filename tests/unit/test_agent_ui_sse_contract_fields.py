# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Guard the published Agent UI SSE contract against known wire drift."""

from __future__ import annotations

import json
from pathlib import Path

from gaia.ui.sse_translation import CanonicalTranslator

ROOT = Path(__file__).resolve().parents[2]
OPENAPI = ROOT / "hub" / "agents" / "gaia" / "python" / "openapi.gaia.json"
CONTRACT = ROOT / "docs" / "spec" / "agent-ui-query-sse-contract.md"


def test_reasoning_is_a_canonical_event_when_requested():
    translator = CanonicalTranslator(run_id="run-1", agent_id="gaia", reasoning=True)

    assert translator.translate({"type": "thinking", "content": "plan"}) == [
        {"type": "reasoning", "delta": "plan"}
    ]


def test_a_retraction_crosses_to_the_host():
    """Reasoning a lone ``</think>`` closed streamed as tokens; the host drops them."""
    translator = CanonicalTranslator(run_id="run-1", agent_id="gaia", reasoning=True)
    event = {"type": "thinking", "content": "plan", "retracts_answer": True}

    assert translator.translate(event) == [
        {"type": "reasoning", "delta": "plan", "retracts_answer": True}
    ]


def test_a_restarted_answer_crosses_to_the_host_every_time():
    """A reply cut off by a model-server restart: the host drops its tokens."""
    translator = CanonicalTranslator(run_id="run-1", agent_id="gaia")
    event = {
        "type": "status",
        "status": "warning",
        "phase": "answer_restart",
        "message": "cut off",
        "retracts_answer": True,
    }
    expected = [
        {
            "type": "status",
            "message": "cut off",
            "retracts_answer": True,
            "level": "warning",
            "phase": "answer_restart",
        }
    ]

    assert translator.translate(event) == expected
    # A second restart takes back the second reply; it is never deduplicated.
    assert translator.translate(event) == expected


def test_openapi_and_human_contract_document_emitted_final_fields():
    description = json.loads(OPENAPI.read_text(encoding="utf-8"))["paths"][
        "/v1/gaia/query"
    ]["post"]["responses"]["200"]["description"]
    contract = CONTRACT.read_text(encoding="utf-8")

    for field in (
        "reasoning {delta, retracts_answer?}",
        "performance?",
        "context?",
        "context_error?",
        "model_messages?",
    ):
        assert field in description, field
    for field in (
        "reasoning",
        "retracts_answer",
        "performance?",
        "context?",
        "context_error?",
        "model_messages?",
    ):
        assert field in contract, field


def test_skill_and_command_cards_fit_the_published_confirmation_fields():
    contract = CONTRACT.read_text(encoding="utf-8")
    block = contract.split("// needs_confirmation\n", 1)[1].split("// needs_input", 1)[
        0
    ]
    schema = json.loads(
        "\n".join(line.partition("//")[0] for line in block.splitlines())
    )
    fields = schema["properties"]
    context = fields["prompt_context"]
    description = json.loads(OPENAPI.read_text(encoding="utf-8"))["paths"][
        "/v1/gaia/query"
    ]["post"]["responses"]["200"]["description"]
    translator = CanonicalTranslator(run_id="run-1", agent_id="gaia")
    (skill,) = translator.translate(
        {
            "type": "permission_request",
            "tool": "slide-decks/build_deck",
            "args": {"title": "Sales", "_new_files": ["/out/sales.pptx"]},
            "call_args": {"title": "Sales"},
            "always_scope": "new files in /out",
            "always_label": "adding files in /out",
        }
    )
    assert skill["args"] == {"title": "Sales"}
    assert skill["prompt_context"]["new_files"] == ["/out/sales.pptx"]
    command = {
        "type": "needs_confirmation",
        "run_id": "run-2",
        "action": "bash_execute",
        "summary": "Copy a report",
        "always_scope": "these places",
        "always_label": "these places",
        "prompt_context": {"places": ["/out/report.md", "/other"]},
    }
    assert schema["additionalProperties"] is context["additionalProperties"] is False
    for card in (command, skill):
        assert set(schema["required"]) <= card.keys() <= fields.keys()
        assert card["prompt_context"].keys() <= context["properties"].keys()
    for name in ("new_files", "places"):
        assert context["properties"][name] == {
            "type": "array",
            "items": {"type": "string"},
        }
        assert f"{name}?" in description
    for name in (
        "always_label",
        "changes_scope",
        "full_summary",
        "mcp_server",
        "mcp_server_label",
        "mcp_tool",
    ):
        assert fields[name]["type"] == "string"
        assert f"{name}?" in description
    for name, kind in (("site", "string"), ("shown_args", "object")):
        assert context["properties"][name]["type"] == kind
        assert f"{name}?" in description


def test_contract_declares_twelve_canonical_types():
    contract = CONTRACT.read_text(encoding="utf-8")
    assert "The twelve canonical event types" in contract
    assert '"const": "reasoning"' in contract
    assert '"const": "context_usage"' in contract
    assert '"const": "draft"' in contract
    assert '"const": "speed"' in contract
    assert '"const": "final"' in contract


def test_warning_key_and_params_are_documented_and_cross_the_translator():
    description = json.loads(OPENAPI.read_text(encoding="utf-8"))["paths"][
        "/v1/gaia/query"
    ]["post"]["responses"]["200"]["description"]
    contract = CONTRACT.read_text(encoding="utf-8")

    assert "key?, params?" in description
    assert '"key"' in contract and '"params"' in contract
    assert (
        'keep `message`, carry `status: "warning"` as `level: "warning"` and any warning `key`/`params`'
        in contract
    )

    translator = CanonicalTranslator(run_id="run-1", agent_id="gaia")
    event = {
        "type": "status",
        "status": "warning",
        "message": "Memory is unavailable",
        "key": "chat.memoryUnreachable",
        "params": {"detailSuffix": " (timed out)"},
    }
    assert translator.translate(event) == [
        {
            "type": "status",
            "message": "Memory is unavailable",
            "level": "warning",
            "key": "chat.memoryUnreachable",
            "params": {"detailSuffix": " (timed out)"},
        }
    ]
