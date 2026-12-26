# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The server accepts the requests the Agent UI sends for the actions people click.

``actionRequests.test.ts`` checks the UI sends exactly these. A field the server
does not know is refused here: pydantic would drop it, and the choice with it.
"""

import json
import re
from pathlib import Path

import pytest

from gaia.ui.server import create_app

REQUESTS = json.loads(
    (
        Path(__file__).resolve().parents[3]
        / "fixtures"
        / "webui"
        / "action_requests.json"
    ).read_text(encoding="utf-8")
)


@pytest.fixture(scope="module")
def openapi():
    return create_app(db_path=":memory:").openapi()


def _operation(openapi, method, path):
    matches = [
        (template, operations[method.lower()])
        for template, operations in openapi["paths"].items()
        if method.lower() in operations
        and re.fullmatch(re.sub(r"\{[^}]+\}", "[^/]+", template), path)
    ]
    assert matches, f"the server has no {method} {path}"
    return min(matches, key=lambda m: m[0].count("{"))[1]


@pytest.mark.parametrize("sent", REQUESTS, ids=[r["action"] for r in REQUESTS])
def test_the_server_takes_what_the_app_sends(openapi, sent):
    operation = _operation(openapi, sent["method"], sent["path"])
    request_body = operation.get("requestBody", {})
    if sent["body"] is None:
        assert not request_body.get("required"), "the server needs a body"
        return
    schema = request_body["content"]["application/json"]["schema"]
    for option in [schema, *schema.get("anyOf", [])]:  # an optional body is a union
        if "$ref" in option:
            name = option["$ref"].rsplit("/", 1)[-1]
            break
    else:
        raise AssertionError(f"no request model in {schema}")
    model = openapi["components"]["schemas"][name]
    fields = set(sent["body"])
    assert fields <= set(model["properties"]), f"{name} would drop a field"
    assert set(model.get("required", [])) <= fields, f"{name} needs more fields"
