# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The Agent UI backend must not load CA certificates on its event loop (#11279).

A slow PC spent seconds there on every status poll, so the desktop app's health
check went unanswered and it restarted a working backend.
"""

import ast
import asyncio
import ssl
import threading
from pathlib import Path

import httpx
import pytest

from gaia import tls

GAIA = Path(tls.__file__).parent
UI = GAIA / "ui"
#: Servers outside ui/ that open a client per request.
PER_REQUEST = [GAIA / "api", GAIA / "daemon"]


@pytest.fixture(autouse=True)
def _fresh_context():
    tls._client_ssl_context.cache_clear()
    yield
    tls._client_ssl_context.cache_clear()


def test_context_is_built_once_off_the_loop_and_still_verifies(monkeypatch):
    built_on = []
    real = httpx.create_ssl_context

    def spy(*args, **kwargs):
        built_on.append(threading.get_ident())
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, "create_ssl_context", spy)

    async def two():
        return await tls.client_ssl_context(), await tls.client_ssl_context()

    first, second = asyncio.run(two())

    assert first is second
    assert len(built_on) == 1
    assert built_on[0] != threading.get_ident()
    assert first.verify_mode == ssl.CERT_REQUIRED
    assert first.check_hostname


def test_every_async_client_on_a_server_loop_uses_it():
    clients, missing = 0, []
    for path in (p for root in (UI, *PER_REQUEST) for p in root.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "AsyncClient"
            ):
                continue
            clients += 1
            verify = next((k.value for k in node.keywords if k.arg == "verify"), None)
            if verify is None or "client_ssl_context" not in ast.unparse(verify):
                missing.append(f"{path.relative_to(GAIA)}:{node.lineno}")
    assert clients, "no httpx.AsyncClient found; has the scan gone stale?"
    assert not missing, (
        "These load the CA bundle on the event loop; pass "
        f"verify=await client_ssl_context(): {missing}"
    )
