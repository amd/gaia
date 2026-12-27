# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Read-only mail service isolation and per-turn accounting."""

import io
import json

import pytest

from gaia import mail_service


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
