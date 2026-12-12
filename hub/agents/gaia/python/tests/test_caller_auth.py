# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Caller authentication on the flagship sidecar's local REST API.

This sidecar binds loopback and drives an agent with shell and file tools plus a
full-access mode, so "loopback only" is not access control. These tests
pin the three controls that make the port safe to open:

1. **Per-session bearer token** — a non-exempt request without a valid token is
   401; with the right token it reaches the route; with a wrong one it is 401.
2. **Host allowlist** — a non-loopback ``Host`` is 400. This is the control that
   defeats DNS rebinding, where the browser resolves ``evil.com`` → 127.0.0.1
   and the token is not in play at all.
3. **Origin rejection** — a non-loopback browser ``Origin`` is 403, which stops
   a drive-by page from ``fetch``-ing the port directly.

Requests go through the real ``build_app()`` over real HTTP via ``TestClient``,
not a mocked dependency: a stub would prove the check was *called*, not that an
unauthenticated request is actually refused by the app the binary serves.
"""

from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("gaiapy")

from fastapi.testclient import TestClient  # noqa: E402
from gaiapy import caller_auth  # noqa: E402

_TOKEN = "s3cret-session-token"
_BASE_URL = "http://127.0.0.1:8141"

# A syntactically valid /query body. These tests never let a request reach the
# agent loop — every one is rejected by the auth layer first, or (the positive
# case) is asserted only to have got *past* auth.
_QUERY_BODY = {
    "query": "hello",
    "run_id": "0f9c2b6e-2c4a-4b1e-9d6a-1e2f3a4b5c6d",
    "context": [],
}


@pytest.fixture(autouse=True)
def _isolate_auth():
    """Each test installs its own policy; never inherit one."""
    caller_auth.reset()
    yield
    caller_auth.reset()


def _client(
    monkeypatch, *, token: str | None, allow_no_token: bool = False
) -> TestClient:
    """Build the real sidecar app with (or without) a token in the environment."""
    monkeypatch.delenv(caller_auth.TOKEN_FILE_ENV_VAR, raising=False)
    if allow_no_token:
        monkeypatch.setenv(caller_auth.ALLOW_NO_TOKEN_ENV_VAR, "1")
    else:
        monkeypatch.delenv(caller_auth.ALLOW_NO_TOKEN_ENV_VAR, raising=False)
    if token is None:
        monkeypatch.delenv(caller_auth.TOKEN_ENV_VAR, raising=False)
    else:
        monkeypatch.setenv(caller_auth.TOKEN_ENV_VAR, token)
    from gaiapy.server import build_app

    return TestClient(build_app(), base_url=_BASE_URL)


# -- 1. bearer token ---------------------------------------------------------


def test_query_without_a_token_is_rejected(monkeypatch):
    """The hole this closes: an unauthenticated POST driving shell/file tools."""
    client = _client(monkeypatch, token=_TOKEN)
    r = client.post("/v1/gaia/query", json=_QUERY_BODY)
    assert r.status_code == 401, r.text
    assert "Authorization: Bearer" in r.json()["detail"]


def test_query_with_a_wrong_token_is_rejected(monkeypatch):
    client = _client(monkeypatch, token=_TOKEN)
    r = client.post(
        "/v1/gaia/query",
        json=_QUERY_BODY,
        headers={"Authorization": "Bearer not-the-token"},
    )
    assert r.status_code == 401, r.text


def test_a_malformed_authorization_header_is_rejected(monkeypatch):
    """Basic-auth or a bare token must not satisfy a Bearer requirement."""
    client = _client(monkeypatch, token=_TOKEN)
    for header in ("Basic " + _TOKEN, _TOKEN, "Bearer", "Bearer   "):
        r = client.post(
            "/v1/gaia/query", json=_QUERY_BODY, headers={"Authorization": header}
        )
        assert r.status_code == 401, f"{header!r} was accepted: {r.text}"


def test_the_correct_token_gets_past_auth(monkeypatch):
    """The positive case — proves the gate is not simply refusing everything.

    The run then fails on its own terms (no Lemonade in a unit env); all that is
    asserted here is that it was NOT turned away at the door.
    """
    client = _client(monkeypatch, token=_TOKEN)
    r = client.post(
        "/v1/gaia/query",
        json=_QUERY_BODY,
        headers={"Authorization": f"Bearer {_TOKEN}"},
    )
    assert r.status_code != 401, r.text


def test_every_route_on_the_router_is_gated(monkeypatch):
    """Enumerated from the router, not listed by hand.

    The hand-written version named /query, /cancel and /respond while claiming
    to cover "every route" — so the next route added was ungated and every test
    still passed. Anything mounted under /v1/gaia now has to answer 401 without
    a token, whether or not whoever added it thought to come here.
    """
    from gaiapy import server as server_mod

    client = _client(monkeypatch, token=_TOKEN)
    run = _QUERY_BODY["run_id"]

    checked = 0
    for route in server_mod.router.routes:
        path = route.path.replace("{run_id}", run)
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            url = f"/v1/gaia{path}"
            if url in caller_auth.EXEMPT_PATHS:
                continue
            # No body: the auth layer runs before validation, so a 422 here
            # would itself be the bug this asserts against.
            r = client.request(method, url)
            assert (
                r.status_code == 401
            ), f"{method} {url} answered {r.status_code}, not 401"
            checked += 1
    # A router that stopped exposing its routes would otherwise pass vacuously.
    # The floor is the CURRENT non-exempt route count, not a historical one: at
    # 4 against 8 real routes, half the surface could vanish and this still
    # passed. Raise it with the route set, never leave it trailing behind.
    assert (
        checked >= 8
    ), f"only {checked} routes were checked; the enumeration is not working"


# -- 2. Host allowlist (DNS rebinding) ---------------------------------------


def test_a_rebound_host_is_rejected(monkeypatch):
    """DNS rebinding: the browser resolves evil.com to 127.0.0.1 and posts here.

    The token cannot help — the attacker never needs to read it — so this must be
    refused on the Host header alone.
    """
    client = _client(monkeypatch, token=_TOKEN)
    r = client.post(
        "/v1/gaia/query",
        json=_QUERY_BODY,
        headers={"Host": "evil.com", "Authorization": f"Bearer {_TOKEN}"},
    )
    assert r.status_code == 400, r.text
    assert "rebinding" in r.json()["detail"].lower()


def test_host_check_also_covers_the_exempt_probes(monkeypatch):
    """/health skips the token, but must not skip rebinding protection."""
    client = _client(monkeypatch, token=_TOKEN)
    assert client.get("/health", headers={"Host": "evil.com"}).status_code == 400


@pytest.mark.parametrize("host", ["127.0.0.1:8141", "localhost:8141", "[::1]:8141"])
def test_loopback_hosts_are_accepted(monkeypatch, host):
    """Including the IPv6 literal form, which the port-stripping must handle."""
    client = _client(monkeypatch, token=_TOKEN)
    r = client.get("/health", headers={"Host": host})
    assert r.status_code == 200, f"{host} rejected: {r.text}"


# -- 3. Origin rejection (drive-by page) -------------------------------------


def test_a_cross_origin_browser_request_is_rejected(monkeypatch):
    client = _client(monkeypatch, token=_TOKEN)
    r = client.post(
        "/v1/gaia/query",
        json=_QUERY_BODY,
        headers={"Origin": "https://evil.com", "Authorization": f"Bearer {_TOKEN}"},
    )
    assert r.status_code == 403, r.text


def test_a_loopback_origin_is_allowed(monkeypatch):
    """The Agent UI legitimately calls from a loopback origin."""
    client = _client(monkeypatch, token=_TOKEN)
    r = client.get("/health", headers={"Origin": "http://localhost:5174"})
    assert r.status_code == 200, r.text


# -- dev mode: no token configured -------------------------------------------


def test_without_a_token_every_gated_request_is_refused(monkeypatch):
    """No token and no developer opt-in never means "anyone may call"."""
    client = _client(monkeypatch, token=None)
    assert client.get("/health").status_code == 200
    assert client.post("/v1/gaia/query", json=_QUERY_BODY).status_code == 401


def test_without_a_token_the_sidecar_refuses_to_start(monkeypatch):
    client = _client(monkeypatch, token=None)
    with pytest.raises(RuntimeError) as exc:
        with client:
            pass
    message = str(exc.value)
    assert "refuses to start without a caller-auth token" in message
    assert caller_auth.TOKEN_FILE_ENV_VAR in message
    assert "GAIA_SIDECAR_ALLOW_NO_TOKEN=1" in message


def test_serve_refuses_to_start_without_a_token(monkeypatch, capsys):
    from gaiapy import server

    monkeypatch.delenv(caller_auth.TOKEN_FILE_ENV_VAR, raising=False)
    monkeypatch.delenv(caller_auth.TOKEN_ENV_VAR, raising=False)
    monkeypatch.delenv(caller_auth.ALLOW_NO_TOKEN_ENV_VAR, raising=False)
    monkeypatch.delenv("GAIA_SKILL_SET", raising=False)
    monkeypatch.delenv("GAIA_ALLOWED_PATHS", raising=False)
    started = []
    monkeypatch.setattr("uvicorn.run", lambda *a, **kw: started.append(a))
    assert server.serve_http(["--serve", "--port", "8139"]) == 2
    assert not started
    assert "GAIA_SIDECAR_ALLOW_NO_TOKEN=1" in capsys.readouterr().err


def test_the_developer_opt_in_lets_requests_pass_but_browsers_still_cannot(
    monkeypatch,
):
    """A hand-run dev sidecar stays usable, and still refuses a web page.

    ``GAIA_SIDECAR_ALLOW_NO_TOKEN=1`` turns the token check off (warned about at
    startup); the transport controls stay on.
    """
    client = _client(monkeypatch, token=None, allow_no_token=True)
    assert client.get("/health").status_code == 200
    assert client.post("/v1/gaia/query", json=_QUERY_BODY).status_code != 401
    assert (
        client.get("/health", headers={"Origin": "https://evil.com"}).status_code == 403
    )
    assert client.get("/health", headers={"Host": "evil.com"}).status_code == 400


# -- exempt paths ------------------------------------------------------------


@pytest.mark.parametrize("path", ["/health", "/version", "/v1/gaia/version"])
def test_probe_paths_do_not_require_a_token(monkeypatch, path):
    """The attach handshake polls these before it can know the token."""
    client = _client(monkeypatch, token=_TOKEN)
    assert client.get(path).status_code == 200, path


def test_a_request_with_no_host_header_is_rejected(monkeypatch):
    """The control failed OPEN on an absent Host: the check was skipped entirely.

    A browser always sends Host, so the sharp drive-by vector stayed covered —
    but a raw-socket or HTTP/1.0 client could opt out of rebinding protection
    just by omitting the header, which is not a thing a security control may let
    a caller choose.
    """
    client = _client(monkeypatch, token=_TOKEN)
    r = client.post(
        "/v1/gaia/query",
        json=_QUERY_BODY,
        headers={"Host": "", "Authorization": f"Bearer {_TOKEN}"},
    )
    assert r.status_code == 400, r.text
    detail = r.json()["detail"]
    assert "no Host header" in detail
    # Actionable: it must say what to send instead.
    assert "127.0.0.1" in detail


def test_the_missing_host_check_also_covers_the_probes(monkeypatch):
    """Same rule for the token-free paths — they skip the token, not transport."""
    client = _client(monkeypatch, token=_TOKEN)
    assert client.get("/health", headers={"Host": ""}).status_code == 400


def _reject_body_for(headers: list) -> bytes:
    """Drive the middleware over a raw ASGI scope and return the refusal body.

    ``TestClient`` normalises the header, so a malformed value is unreachable
    through it.
    """
    caller_auth.configure(caller_auth.CallerAuthConfig(token=_TOKEN))
    sent: list = []

    async def app(scope, receive, send):  # pragma: no cover - must never run
        raise AssertionError("a request with a bad Host reached the app")

    async def _send(message):
        sent.append(message)

    async def _receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/health",
        "query_string": b"",
        "headers": headers,
    }
    asyncio.run(caller_auth.HostOriginMiddleware(app)(scope, _receive, _send))

    start = next(m for m in sent if m["type"] == "http.response.start")
    assert start["status"] == 400
    return b"".join(
        m.get("body", b"") for m in sent if m["type"] == "http.response.body"
    )


@pytest.mark.parametrize("raw", [b":8141", b"::1"])
def test_malformed_host_is_rejected_and_quoted_back(raw):
    """A Host that parses to nothing is still a Host the caller sent.

    ``_host_only`` returns ``""`` for these, so keying the message on the parsed
    value would tell someone debugging their client it sent no Host at all.
    """
    body = _reject_body_for([(b"host", raw)])
    assert b"no Host header" not in body
    assert raw in body


def test_whitespace_only_host_reads_as_absent():
    """Nothing useful to quote back, so it is reported the way it presents."""
    assert b"no Host header" in _reject_body_for([(b"host", b"   ")])


# -- EXEMPT_PATHS is a real declaration, not decoration -----------------------


def test_exempt_paths_names_exactly_the_token_free_routes(monkeypatch):
    """EXEMPT_PATHS listed three paths that the token guard could never see:
    all three are registered on the APP, outside the token-guarded router, so
    ``is_exempt_path`` never decided any of them.

    Leaving that unstated is a config implying protection semantics it does not
    have, so pin the real shape — every named path answers without a token, and
    no OTHER router path does.
    """
    client = _client(monkeypatch, token=_TOKEN)

    for path in caller_auth.EXEMPT_PATHS:
        assert client.get(path).status_code == 200, f"{path} unexpectedly gated"

    # And the guarded router really is guarded, so the exemption is not what is
    # keeping those three open.
    assert client.post("/v1/gaia/query", json=_QUERY_BODY).status_code == 401
    assert client.get("/v1/gaia/init").status_code == 401


def test_exempt_paths_never_matches_a_guarded_route(monkeypatch):
    """The honest statement of today's wiring: the guarded router is mounted
    under /v1/gaia and no exempt path except the version probe lives there — and
    that one is registered on the app, not the router."""
    _client(monkeypatch, token=_TOKEN)  # installs the active config
    guarded_prefix = "/v1/gaia/"
    guarded = {
        p
        for p in caller_auth.EXEMPT_PATHS
        if p.startswith(guarded_prefix) and p != "/v1/gaia/version"
    }
    assert guarded == set(), (
        f"{sorted(guarded)} sit under the token-guarded router prefix; either "
        "they are genuinely public (and the router must skip them) or the "
        "exemption is dead config."
    )


@pytest.mark.parametrize(
    "host", ["0.0.0.0", "::", "[::]", "192.168.1.20", "10.0.0.5", "my-pc.lan", ""]
)
def test_serve_refuses_a_non_loopback_host_even_with_the_dev_opt_out(
    monkeypatch, capsys, host
):
    from gaiapy import server

    monkeypatch.setenv(caller_auth.ALLOW_NO_TOKEN_ENV_VAR, "1")
    started = []
    monkeypatch.setattr("uvicorn.run", lambda *a, **kw: started.append(a))
    assert server.serve_http(["--host", host, "--port", "8139"]) == 2
    assert not started
    assert "loopback" in capsys.readouterr().err


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "[::1]", "localhost"])
def test_serve_accepts_loopback_hosts(host):
    from gaiapy import server

    assert server._is_loopback_host(host)
