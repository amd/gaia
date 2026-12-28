# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Read-only mail service isolation and per-turn accounting."""

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from gaia import mail_service

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_sample_mail_works_without_any_checkout(tmp_path, monkeypatch):
    from gaia.engineering.preview import sample_mailbox
    from gaia.eval import fixture_paths

    # Simulate a wheel and an empty temporary working directory. A live trial
    # must read the six sample messages without discovering a repo or account.
    installed = tmp_path / "site-packages" / "gaia" / "eval" / "fixture_paths.py"
    monkeypatch.setattr(fixture_paths, "__file__", str(installed))
    monkeypatch.delenv("GAIA_REPO_ROOT", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "isolated"))
    monkeypatch.setenv("GAIA_EVAL_MAILBOX", str(sample_mailbox(tmp_path)))
    result = mail_service.MailService().dispatch(
        "list_inbox", {"turn": 1, "surface": "cli", "args": {"limit": 10}}
    )
    assert result["success"] and len(result["messages"]) == 6
    assert len({message["thread_id"] for message in result["messages"]}) == 5


@pytest.mark.parametrize("provider", ["google", "microsoft"])
def test_mailbox_readiness_follows_read_grants_without_reading_mail(
    monkeypatch, provider
):
    from gaia.agents.tools._email.scopes import READ_ONLY_SCOPES
    from gaia.connectors import api, grants

    monkeypatch.delenv("GAIA_EVAL_MAILBOX", raising=False)
    scope = READ_ONLY_SCOPES[provider][0]
    connections, ledger = {}, {}
    looked_up = []

    def lookup(name):
        looked_up.append(name)
        return connections.get(name)

    monkeypatch.setattr(api, "get_connection", lookup)
    monkeypatch.setattr(grants, "load_grants", lambda: ledger)
    monkeypatch.setattr(
        api, "get_access_token_sync", lambda *a, **kw: pytest.fail("minted a token")
    )
    service = mail_service.MailService()

    def ready():
        return service.dispatch("mailbox_readable", {})

    assert ready() == {"readable": False}
    connections[provider] = {"account_email": "test@example.org", "scopes": [scope]}
    assert ready() == {"readable": False}
    ledger[provider] = {"installed:gaia": [scope]}
    assert ready() == {"readable": True}
    assert looked_up == [provider]
    ledger.clear()
    assert ready() == {"readable": False}
    ledger[provider] = {"installed:gaia": [scope]}
    connections[provider]["scopes"] = []
    assert ready() == {"readable": False}
    connections.clear()
    assert ready() == {"readable": False}


@pytest.mark.parametrize("attached", [True, False])
def test_readiness_respects_fixture_without_reading_credentials(monkeypatch, attached):
    from gaia.agents.tools._email import fixture
    from gaia.connectors import grants

    monkeypatch.setenv("GAIA_EVAL_MAILBOX", "test.mbox")
    monkeypatch.setattr(fixture, "is_attached", lambda: attached)
    monkeypatch.setattr(grants, "load_grants", lambda: pytest.fail("read local grants"))
    service = mail_service.MailService()
    assert service.dispatch("mailbox_readable", {}) == {"readable": attached}


def test_mailbox_readiness_skips_unrelated_grants(monkeypatch):
    from gaia.connectors import api, grants

    monkeypatch.delenv("GAIA_EVAL_MAILBOX", raising=False)
    monkeypatch.setattr(
        grants, "load_grants", lambda: {"google": {"installed:gaia": ["calendar"]}}
    )
    service = mail_service.MailService()
    monkeypatch.setattr(
        api, "get_connection", lambda name: pytest.fail("queried credential store")
    )
    assert service.dispatch("mailbox_readable", {}) == {"readable": False}


def test_mailbox_readiness_surfaces_a_locked_store(monkeypatch):
    from gaia.agents.tools._email.scopes import READ_ONLY_SCOPES
    from gaia.connectors import api, grants
    from gaia.connectors.credential_wait import CredentialStoreWaiting

    def locked(provider):
        raise CredentialStoreWaiting("Unlock the credential store")

    service = mail_service.MailService()
    monkeypatch.delenv("GAIA_EVAL_MAILBOX", raising=False)
    ledger = {"google": {"installed:gaia": [READ_ONLY_SCOPES["google"][0]]}}
    monkeypatch.setattr(grants, "load_grants", lambda: ledger)
    monkeypatch.setattr(api, "get_connection", locked)
    with pytest.raises(CredentialStoreWaiting, match="Unlock"):
        service.dispatch("mailbox_readable", {})


def test_only_read_tools_are_bound_and_the_turn_budget_resets():
    service = mail_service.MailService()
    assert set(service._tools) == mail_service.READS
    service._turn_seq = 4
    service._email_turn_reset_if_stale()
    service._email_turn_reads = 2
    service._email_turn_reset_if_stale()
    assert service._email_turn_reads == 2
    service._turn_seq = 5
    service._email_turn_reset_if_stale()
    assert service._email_turn_reads == 0


@pytest.mark.parametrize(
    "method", ["send_now", "send_draft", "forward_message", "_mint_token"]
)
def test_service_does_not_dispatch_writes_or_arbitrary_methods(method):
    output = io.StringIO()
    mail_service.serve([json.dumps(dict(id=7, method=method, params={}))], output)
    reply = json.loads(output.getvalue())
    assert reply["id"] == 7 and "only supports reading" in reply["error"]["message"]


def test_detached_fixture_is_visible_to_running_mail_service(monkeypatch, tmp_path):
    """A detach written by the backend must stop a running mail helper."""
    from gaia.agents.tools._email import fixture

    mbox = REPO_ROOT / "tests" / "fixtures" / "gaia" / "email" / "eval_inbox.mbox"
    home = tmp_path / "gaia-home"
    env = os.environ.copy()
    env["GAIA_EVAL_MAILBOX"] = str(mbox)
    env["GAIA_HOME"] = str(home)
    env["PYTHONPATH"] = str(REPO_ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")

    monkeypatch.setenv("GAIA_EVAL_MAILBOX", str(mbox))
    monkeypatch.setenv("GAIA_HOME", str(home))
    fixture.set_attached(True)

    proc = subprocess.Popen(
        [sys.executable, "-m", "gaia.mail_service"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        cwd=str(REPO_ROOT),
    )
    try:

        def call(method, params=None):
            request = {"id": 1, "method": method, "params": params or {}}
            proc.stdin.write(json.dumps(request) + "\n")
            proc.stdin.flush()
            line = proc.stdout.readline()
            assert line, proc.stderr.read()
            return json.loads(line)

        assert call("mailbox_readable")["result"] == {"readable": True}
        listed = call("list_inbox", {"turn": 1, "surface": "cli", "args": {"limit": 1}})
        assert listed["result"]["success"] is True

        fixture.set_attached(False)
        assert call("mailbox_readable")["result"] == {"readable": False}
        listed = call("list_inbox", {"turn": 2, "surface": "cli", "args": {"limit": 1}})
        assert listed["result"]["success"] is False
        assert "No readable mailbox is available" in listed["result"]["error"]

        fixture.set_attached(True)
        assert call("mailbox_readable")["result"] == {"readable": True}
        listed = call("list_inbox", {"turn": 3, "surface": "cli", "args": {"limit": 1}})
        assert listed["result"]["success"] is True
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        fixture.set_attached(True)
