# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Context7 must resolve the requested library before looking up docs."""

import json
import subprocess

import pytest

from gaia.mcp.external_services import Context7Service


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path))
    client = Context7Service()
    monkeypatch.setattr(client, "check_availability", lambda: True)
    client._cache.set_documentation("global", "hooks", "unrelated")
    return client


@pytest.mark.parametrize("library", [None, "", "  ", "react"])
def test_no_global_result_when_library_missing_or_blocked(
    service, library, monkeypatch
):
    service._rate_limiter.record_failure(is_rate_limit=True)
    monkeypatch.setattr(service, "call_tool", lambda *_: pytest.fail("unexpected call"))
    result = service.search_documentation("hooks", library)
    assert not result["success"]
    assert result["documentation"] == ""
    assert "library" in result["error"].lower()
    if library == "react":
        assert "Retry in" in result["error"]


def test_failed_resolution_stops_before_docs(service, monkeypatch):
    calls = []

    def call(name, arguments):
        calls.append((name, arguments))
        return {"content": []}

    monkeypatch.setattr(service, "call_tool", call)
    result = service.search_documentation("other", "unknown")
    assert not result["success"]
    assert calls == [("resolve-library-id", {"libraryName": "unknown"})]


def test_resolved_docs_use_scoped_wire_arguments_and_cache(service, monkeypatch):
    calls = []

    def run(command, **kwargs):
        request = json.loads(kwargs["input"])
        assert request["method"] == "tools/call"
        calls.append(request["params"])
        response = {"result": {"content": [{"type": "text", "text": "React docs"}]}}
        return subprocess.CompletedProcess(command, 0, json.dumps(response))

    monkeypatch.setattr(subprocess, "run", run)
    service._cache.set_library_id("react", "/facebook/react")
    assert (
        service.search_documentation("hooks", "react")["documentation"] == "React docs"
    )
    assert service.search_documentation("hooks", "/facebook/react")["cached"]
    assert calls == [
        {
            "name": "get-library-docs",
            "arguments": {
                "context7CompatibleLibraryID": "/facebook/react",
                "topic": "hooks",
            },
        }
    ]
