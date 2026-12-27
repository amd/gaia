# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The committed ``openapi.gaia.json`` matches the live ``/v1/gaia/*`` schema (#4605).

#3201 was a client rejected with 422 because the docs never named ``query``
and ``context`` as required or said ``run_id`` must be a UUID. These tests pin
the machine-readable contract that fixes that: the committed artifact is not
stale, the request body documents exactly its required fields, the UUID
constraint on ``run_id`` is visible in the schema (not just the field
description), and the strict (``extra="forbid"``) contract models reject
unknown fields in the schema the same way they do at runtime.
"""

from __future__ import annotations

import pytest

pytest.importorskip("gaiapy")

from gaiapy import export_openapi  # noqa: E402


@pytest.fixture(scope="module")
def spec() -> dict:
    """The freshly built OpenAPI spec (what the committed artifact should be)."""
    return export_openapi.build_spec()


def test_committed_openapi_artifact_is_up_to_date():
    assert export_openapi.check_artifact(), (
        "openapi.gaia.json is stale. Regenerate it with:\n"
        "  python -m gaiapy.export_openapi"
    )


def test_query_request_required_fields(spec):
    # #3201: a client written from the prose sent run_id/session_id/message and
    # was 422'd for missing query/context. The schema must say exactly this.
    component = spec["components"]["schemas"]["QueryRequest"]
    assert set(component["required"]) == {"query", "run_id", "context"}


def test_query_request_run_id_is_documented_as_a_uuid(spec):
    # The field description is the ONLY place the UUID constraint can live —
    # Pydantic's field_validator does not change the emitted JSON Schema type —
    # so the description is load-bearing, not decoration.
    run_id = spec["components"]["schemas"]["QueryRequest"]["properties"]["run_id"]
    assert "UUID" in run_id.get("description", "")


def test_query_request_optional_fields_are_documented(spec):
    props = spec["components"]["schemas"]["QueryRequest"]["properties"]
    for field in (
        "query",
        "model",
        "provider",
        "max_steps",
        "session_id",
        "can_answer_questions",
    ):
        assert props[field].get("description"), f"{field} has no description"


def test_internet_filter_is_documented_for_turns_and_session_changes(spec):
    schemas = spec["components"]["schemas"]
    for name in ("QueryRequest", "InternetRequest", "InternetResponse"):
        field = schemas[name]["properties"]["internet_off"]
        assert "filter" in field["description"]
        assert "network" in field["description"]
    assert "internet_off" not in schemas["QueryRequest"]["required"]
    assert schemas["InternetRequest"]["required"] == ["internet_off"]


def test_query_request_forbids_unknown_fields(spec):
    # _Strict (extra="forbid") must surface as additionalProperties: false, or a
    # client reading only the schema would believe extra fields are tolerated.
    component = spec["components"]["schemas"]["QueryRequest"]
    assert component.get("additionalProperties") is False


def test_bearer_auth_is_declared(spec):
    schemes = spec["components"]["securitySchemes"]
    assert schemes["bearerAuth"] == {"type": "http", "scheme": "bearer"}


def test_query_route_declares_bearer_security(spec):
    # The sidecar refuses to start without a token, so the bearer is required.
    op = spec["paths"]["/v1/gaia/query"]["post"]
    assert op["security"] == [{"bearerAuth": []}]


def test_probe_routes_declare_no_security_requirement(spec):
    # /health, /version, /v1/gaia/version are registered on the app, outside
    # the token-guarded router — they must read as deliberately public.
    for path in ("/health", "/version", "/v1/gaia/version"):
        op = spec["paths"][path]["get"]
        assert op["security"] == []


def test_tool_decision_and_bypass_routes_are_documented(spec):
    # Both shipped in contract >= 2.14; a committed artifact missing either is
    # exactly the kind of drift this test exists to catch.
    assert "/v1/gaia/query/{run_id}/tool_decision" in spec["paths"]
    assert "/v1/gaia/sessions/{session_id}/bypass" in spec["paths"]


def test_docs_url_is_disabled_but_openapi_json_is_reachable():
    # Swagger UI pulls its JS from a CDN — an unexpected network call for an
    # embedder running this sidecar offline. /docs must be gone; /openapi.json
    # (the machine-readable contract itself) must still be served.
    app = export_openapi.build_app()
    assert app.docs_url is None
    assert app.openapi_url == "/openapi.json"


def test_exported_operations_match_native_registrations(spec):
    source = export_openapi.NATIVE_SOURCE.read_text(encoding="utf-8")
    assert spec["info"]["version"] == export_openapi.native_version(source)
    assert set(export_openapi.native_operations(source)) == {
        (path, method) for path, ops in spec["paths"].items() for method in ops
    }


def test_native_route_drift_breaks_the_export(tmp_path, monkeypatch):
    source = export_openapi.NATIVE_SOURCE.read_text(encoding="utf-8")
    changed = tmp_path / "sidecar.cpp"
    changed.write_text(
        source + '\nserver_.Post("/v1/gaia/extra", handler);\n', encoding="utf-8"
    )
    monkeypatch.setattr(export_openapi, "NATIVE_SOURCE", changed)
    with pytest.raises(ValueError, match="/v1/gaia/extra"):
        export_openapi.build_spec()


def test_native_memory_and_events_are_protected_and_typed(spec):
    paths = spec["paths"]
    for path, verb, name in [
        ("/v1/gaia/memory", "post", "NewMemory"),
        ("/v1/gaia/memory/{id}", "put", "MemoryEdit"),
        ("/v1/gaia/memory/{id}", "delete", None),
        ("/v1/gaia/events", "post", "AgentEvent"),
    ]:
        op = paths[path][verb]
        assert op["security"] == [{"bearerAuth": []}]
        if name:
            body = op["requestBody"]["content"]["application/json"]["schema"]
            assert body["$ref"] == f"#/components/schemas/{name}"
    schemas = spec["components"]["schemas"]
    assert set(schemas["AgentEvent"]["required"]) == {"session_id", "source", "payload"}
    assert schemas["NewMemory"]["required"] == ["content"]
    assert schemas["MemoryEdit"]["required"] == ["content"]
    assert (
        "always_changes"
        in schemas["ToolDecisionRequest"]["properties"]["decision"]["enum"]
    )


def test_native_query_supports_short_ids_and_one_shot_allowlist():
    request = dict(query="hello", run_id="run-1", context=[], allowed_tools=["file_*"])
    assert export_openapi.QueryRequest(**request, ctx_size=1024).ctx_size == 1024
    with pytest.raises(ValueError):
        export_openapi.QueryRequest(**request, ctx_size=512)
    with pytest.raises(ValueError):
        export_openapi.QueryRequest(**request, session_id="chat")


def test_native_query_uses_local_provider_and_turn_controls(spec):
    request = dict(query="hello", run_id="r1", context=[])
    model = export_openapi.QueryRequest
    for provider in ("local", "lemonade", None):
        parsed = model(
            **request, provider=provider, vision_model="image", reasoning_effort="high"
        )
        assert parsed.vision_model == "image"
    for extra in (
        {"provider": "claude"},
        {"reasoning_effort": "two words"},
        {"reasoning_effort": ""},
        {"vision_model": ""},
        {"vision_unavailable": ""},
        {"vision_model": "vlm", "vision_unavailable": "offline"},
    ):
        with pytest.raises(ValueError):
            model(**request, **extra)
    props = spec["components"]["schemas"]["QueryRequest"]["properties"]
    assert {"vision_model", "vision_unavailable", "reasoning_effort"} <= props.keys()
    assert props["provider"]["anyOf"][0]["enum"] == ["lemonade", "local"]
    assert "claude" not in str(props["model"]).lower()


def test_auto_is_a_session_control_with_the_persons_messages(spec):
    schemas = spec["components"]["schemas"]
    route = spec["paths"]["/v1/gaia/sessions/{session_id}/auto"]["post"]
    assert route["security"]
    assert schemas["AutoRequest"]["required"] == ["enabled"]
    assert set(schemas["AutoResponse"]["required"]) == {"session_id", "enabled"}
    assert schemas["Capabilities"]["properties"]["auto_mode"]["default"] is False
    assert "auto" in schemas["QueryRequest"]["properties"]
    assert set(schemas["AutoContext"]["required"]) == {
        "enabled",
        "user_messages",
        "folders",
    }
    request = dict(query="hello", run_id="r1", context=[])
    auto = dict(enabled=True, user_messages=["hello"], folders=[])
    model = export_openapi.QueryRequest
    assert model(**request, auto=auto, session_id="chat").auto.user_messages == [
        "hello"
    ]
    with pytest.raises(ValueError, match="auto needs session_id"):
        model(**request, auto=auto)
    with pytest.raises(ValueError):
        export_openapi.AutoRequest(enabled="false")
    for bad in (
        {"enabled": True},
        {**auto, "user_messages": [1]},
        {**auto, "folders": "notes"},
        {**auto, "enabled": 1},
    ):
        with pytest.raises(ValueError):
            model(**request, session_id="chat", auto=bad)


def test_native_reply_and_followup_bodies(spec):
    schemas = spec["components"]["schemas"]
    assert set(schemas["QueryRespondRequest"]["required"]) == {"request_id", "value"}
    assert "response" not in schemas["QueryRespondRequest"]["properties"]
    with pytest.raises(ValueError):
        export_openapi.QueryRespondRequest(request_id="ask", response="answer")
    reply = {"run_id": "r", "delivered": True, "tracks_taken": True}
    assert export_openapi.QueryFollowUpResponse(**reply).model_dump() == reply
    assert "tracks_taken" in schemas["QueryFollowUpResponse"]["required"]
    filters = spec["paths"]["/v1/gaia/memory"]["get"]["parameters"]
    assert {field["name"] for field in filters} == {"q", "category", "limit"}


@pytest.mark.parametrize("reason", [None, "blocked", "not_installed", "unsupported_os"])
def test_native_version_objects_describe_the_advertised_controls(spec, reason):
    # Payloads from the native /version and /v1/gaia/version handlers.
    capabilities = dict(
        one_shot_fields=["no_web"],
        vision_model=True,
        reasoning_effort=True,
        ctx_size=True,
        auto_mode=True,
        workspace_folders=True,
        workspace_commands_ask=reason,
        turns_complete=True,
        end_session=True,
    )
    settings = dict(
        memory=True,
        web=True,
        skills=True,
        documents=True,
        vision=False,
        media=True,
        file_tools=True,
        browser=True,
        scratchpad=True,
        step_list=True,
        image_generation=True,
        image_editing=True,
        mesh_generation=False,
        audio_generation=True,
        max_helpers=None,
        ctx_size=8192,
    )
    for path, model, fields in (
        ("/version", export_openapi.ServerVersion, dict(agentVersion="1")),
        (
            "/v1/gaia/version",
            export_openapi.AgentVersion,
            dict(version="1", agent="gaia"),
        ),
    ):
        body = dict(
            apiVersion=spec["info"]["version"],
            capabilities=capabilities,
            harness_settings=settings,
            **fields,
        )
        assert model.model_validate(body).model_dump() == body
        older = {k: v for k, v in capabilities.items() if k != "auto_mode"}
        assert not model.model_validate(
            {**body, "capabilities": older}
        ).capabilities.auto_mode
        content = spec["paths"][path]["get"]["responses"]["200"]["content"]
        assert content["application/json"]["schema"]["$ref"].endswith(
            "/" + model.__name__
        )
        props = spec["components"]["schemas"][model.__name__]["properties"]
        assert props["capabilities"]["$ref"].endswith("/Capabilities")
        assert props["harness_settings"]["$ref"].endswith("/HarnessSettings")
    legacy = dict(settings)
    for field in (
        "file_tools",
        "browser",
        "scratchpad",
        "step_list",
        "image_generation",
        "image_editing",
        "mesh_generation",
        "audio_generation",
    ):
        del legacy[field]
    assert export_openapi.HarnessSettings.model_validate(legacy).browser is None
