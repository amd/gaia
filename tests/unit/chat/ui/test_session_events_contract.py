# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The session event stream carries a chat's deletion in the shape the Agent UI parses.

#10931: a chat deleted from another window stayed open. The fix (#10941) tests
each end alone, the backend with a direct subscription to the emitter and the
app with a fake ``EventSource``. This test reads the real stream
(``GET /api/sessions/events``) over a real socket while a delete happens, so
the wire between them is not a mocked boundary, and pins the frame to the names
``App.tsx`` reads (``type``, ``session_id``). The in-process test client cannot
be used: it buffers a streaming body to its end, and this stream has none.
"""

import json
import re
import threading
import time
from pathlib import Path

import pytest
import requests
import uvicorn

from gaia.daemon.sidecars.manager import find_free_port
from gaia.ui.server import create_app

REPO = Path(__file__).resolve().parents[4]
APP_TSX = REPO / "src" / "gaia" / "apps" / "webui" / "src" / "App.tsx"
STORE_TS = REPO / "src" / "gaia" / "apps" / "webui" / "src" / "stores" / "chatStore.ts"
HEADERS = {
    "X-Gaia-UI": "1",
    # The suite's own token file (tests/conftest.py); the real server checks it.
    "Authorization": "Bearer test-agent-ui-token",
}


@pytest.fixture
def backend(monkeypatch, tmp_path):
    """The Agent UI backend on a loopback port, as the app reaches it."""
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia-home"))
    port = find_free_port()
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(db_path=":memory:"),
            host="127.0.0.1",
            port=port,
            log_level="warning",
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            if requests.get(f"{base}/api/health", timeout=0.5).status_code == 200:
                break
        except requests.exceptions.RequestException:
            time.sleep(0.05)
    else:
        server.should_exit = True
        raise RuntimeError("the Agent UI backend never became reachable")
    try:
        yield base
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def _frames(base: str, stop_after: tuple, timeout: float = 10.0):
    """Every JSON frame on the stream until one has a ``type`` in ``stop_after``."""
    seen = []
    with requests.get(
        f"{base}/api/sessions/events", headers=HEADERS, stream=True, timeout=timeout
    ) as response:
        assert response.status_code == 200, response.status_code
        assert response.headers["content-type"].startswith("text/event-stream")
        for raw in response.iter_lines():
            line = raw.decode("utf-8") if isinstance(raw, bytes) else raw
            if not line.startswith("data:"):
                continue
            frame = json.loads(line[len("data:") :].strip())
            seen.append(frame)
            if frame.get("type") in stop_after:
                break
    return seen


@pytest.mark.allow_network
def test_a_delete_reaches_a_client_on_the_real_stream_as_the_app_expects(backend):
    base = backend

    def post(path, **kw):
        return requests.post(f"{base}{path}", headers=HEADERS, timeout=10, **kw)

    created = post("/api/sessions", json={"title": "to go"})
    assert created.status_code == 200, created.text
    sid = created.json()["id"]
    other = post("/api/sessions", json={"title": "stays"}).json()["id"]

    result = {}

    def listen():
        result["frames"] = _frames(
            base, stop_after=("session_deleted", "set_active_session")
        )

    listener = threading.Thread(target=listen, daemon=True)
    listener.start()
    time.sleep(0.5)  # the stream is subscribed before the delete

    assert (
        requests.delete(
            f"{base}/api/sessions/{sid}", headers=HEADERS, timeout=10
        ).status_code
        == 200
    )
    time.sleep(1.0)
    # A frame the stream already carries, so a missing delete frame ends the
    # listener instead of leaving it on the stream until the keepalive.
    assert post(f"/api/sessions/{other}/activate").status_code == 200
    listener.join(timeout=12)
    assert not listener.is_alive(), "the stream carried neither frame"

    deleted = [f for f in result["frames"] if f.get("type") == "session_deleted"]
    assert deleted == [{"type": "session_deleted", "session_id": sid}], result["frames"]
    # The other chat is untouched, and the frame is for every client, not PC-only.
    assert "pc_only" not in deleted[0]
    assert (
        requests.get(
            f"{base}/api/sessions/{other}", headers=HEADERS, timeout=10
        ).status_code
        == 200
    )


def test_the_app_reads_the_fields_the_backend_sends():
    """The TypeScript side parses ``type`` and ``session_id`` off this stream and acts on ``session_deleted``."""
    app_src = APP_TSX.read_text(encoding="utf-8")
    assert "/sessions/events" in app_src
    handler = app_src[app_src.index("/sessions/events") :]
    assert re.search(
        r"type\?: string;\s*session_id\?: string", handler
    ), "App.tsx parses {type, session_id}"
    acts = "session_deleted" in handler or "session_deleted" in STORE_TS.read_text(
        encoding="utf-8"
    )
    assert acts, "nothing in the app acts on a session_deleted frame"
