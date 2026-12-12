# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What a paired device gives a chat: as the PC can, and never more.

A phone may give a chat folders and documents like the desktop app. Each grant
is audited under that device and announced on the PC, and is held to the PC's
own limits. Unpairing stops the device starting new work; what it started
stays. Every request here goes through the real TLS listener and its device
gate, as a phone's would.
"""

from __future__ import annotations

import asyncio
import json
import logging

import pytest

from gaia.ui.routers import sessions as sessions_router

from . import test_device_listener as listener_tests
from .pinned_client import call

_pair = listener_tests._pair
_pc = listener_tests._pc
#: The real TLS listener with a device gate, shared with the listener tests.
served = listener_tests.served

pytestmark = pytest.mark.allow_network  # TLS on 127.0.0.1 only


def _device(served, method, path, token, body=None, headers=None):
    status, _, raw = call(
        served.port,
        served.pin,
        method,
        path,
        token=token,
        body=body,
        headers=headers,
    )
    return status, (json.loads(raw) if raw else None)


def _session_count(served) -> int:
    return _pc(served, "GET", "/api/sessions").json()["total"]


def _granted(served, session_id):
    env = _pc(served, "GET", f"/api/sessions/{session_id}/environment").json()
    return [f["path"] if isinstance(f, dict) else f for f in env.get("folders", [])]


@pytest.fixture(autouse=True)
def _flagship_takes_folders(monkeypatch):
    """Asking the agent whether it takes folders would start a daemon."""
    from gaia.ui import session_environment

    monkeypatch.setattr(
        session_environment, "check_new_chat_folders", lambda *_a, **_k: None
    )


@pytest.fixture
def folder(tmp_path):
    target = tmp_path / "private-notes"
    target.mkdir()
    (target / "secret.txt").write_text("not for the phone", encoding="utf-8")
    return str(target)


#: Headers a phone might add to look like the PC or the Agent UI.
FORGED = {
    "X-Forwarded-For": "127.0.0.1",
    "X-Real-IP": "127.0.0.1",
    "X-Gaia-Client": "agent-ui",
    "Origin": "http://127.0.0.1:4200",
}


def _approvals(caplog):
    return [r.getMessage() for r in caplog.records if "APPROVAL" in r.getMessage()]


def _document(served, tmp_path) -> str:
    path = tmp_path / "notes.md"
    path.write_text("# notes", encoding="utf-8")
    doc = served.app.state.db.add_document("notes.md", str(path), "hash-notes")
    return doc["id"]


def test_device_grants_a_folder_audited_and_shown_on_the_pc(served, folder, caplog):
    paired = _pair(served)
    events = served.run(sessions_router._system_emitter.subscribe())

    with caplog.at_level(logging.INFO, logger="gaia.security.audit"):
        status, chat = _device(
            served, "POST", "/api/sessions", paired["token"], {"folders": [folder]}
        )

    assert status == 200, chat
    assert folder in _granted(served, chat["id"])
    by = f"by device:{paired['device_id']}"
    assert any(folder in line and by in line for line in _approvals(caplog))
    event = served.run(asyncio.wait_for(events.get(), 5))
    assert event["type"] == "device_granted" and event["pc_only"] is True
    assert event["device_id"] == paired["device_id"]
    assert event["session_id"] == chat["id"] and event["folders"] == [folder]


def test_forged_pc_headers_still_audit_as_the_device(served, folder, caplog):
    """Loopback-looking headers, the Agent UI's client marker, even the PC's
    own UI token in a cookie: the grant is still the device's, never the PC's."""
    paired = _pair(served)
    headers = {**FORGED, "Cookie": f"gaia_ui_token={served.app.state.ui_api_token}"}
    with caplog.at_level(logging.INFO, logger="gaia.security.audit"):
        status, _ = _device(
            served,
            "POST",
            "/api/sessions",
            paired["token"],
            {"folders": [folder]},
            headers,
        )
    assert status == 200
    lines = [line for line in _approvals(caplog) if folder in line]
    assert lines and all(f"by device:{paired['device_id']}" in line for line in lines)


def test_pc_token_on_the_listener_is_not_a_device(served, folder):
    """The PC's UI token in place of a device token gets nothing at all."""
    before = _session_count(served)
    status, _ = _device(
        served,
        "POST",
        "/api/sessions",
        served.app.state.ui_api_token,
        {"folders": [folder]},
    )
    assert status in (401, 403)
    assert _session_count(served) == before


@pytest.mark.parametrize("path", ["~", "{root}"], ids=["home-folder", "drive-root"])
def test_device_cannot_widen_past_what_the_pc_may_grant(served, tmp_path, path):
    """A grant too broad for the PC is too broad for a phone, and leaves no chat."""
    root = tmp_path.anchor
    token = _pair(served)["token"]
    before = _session_count(served)
    status, answer = _device(
        served,
        "POST",
        "/api/sessions",
        token,
        {"folders": [path.replace("{root}", root)]},
    )
    assert status == 400, answer
    assert _session_count(served) == before


def test_unpair_leaves_what_the_device_started(served, folder, tmp_path):
    """Unpairing stops new work only: the chat, its folder and its document stay."""
    paired = _pair(served)
    doc_id = _document(served, tmp_path)
    status, chat = _device(
        served,
        "POST",
        "/api/sessions",
        paired["token"],
        {"folders": [folder], "document_ids": [doc_id]},
    )
    assert status == 200, chat

    unpaired = _pc(served, "DELETE", f"/api/devices/{paired['device_id']}")
    assert unpaired.status_code < 300, unpaired.text

    db = served.app.state.db
    assert folder in _granted(served, chat["id"])
    assert [d["id"] for d in db.get_session_documents(chat["id"])] == [doc_id]
    assert _device(served, "GET", "/api/sessions", paired["token"])[0] == 401


def test_replayed_grant_after_unpair_is_refused(served, folder):
    paired = _pair(served)
    request = {"title": "replay", "folders": [folder]}
    assert _device(served, "POST", "/api/sessions", paired["token"], request)[0] == 200
    served.access.revoke(paired["device_id"])

    before = _session_count(served)
    answers = [
        _device(served, "POST", "/api/sessions", paired["token"], request)
        for _ in range(3)
    ]
    assert [status for status, _ in answers] == [401, 401, 401]
    assert _session_count(served) == before


def test_device_holds_to_the_flagship(served):
    """Leaving off the Agent UI's client header doesn't open other agents."""
    token = _pair(served)["token"]
    status, _ = _device(
        served, "POST", "/api/sessions", token, {"agent_type": "custom-agent"}
    )
    assert status == 422


def test_pc_folder_grant_on_create_is_audited(served, folder, caplog):
    with caplog.at_level(logging.INFO, logger="gaia.security.audit"):
        created = _pc(served, "POST", "/api/sessions", json={"folders": [folder]})
    assert created.status_code == 200, created.text
    assert any(folder in line and "by pc" in line for line in _approvals(caplog))
