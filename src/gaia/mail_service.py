# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The eight read-only mailbox calls behind the native agent's mail tools."""

import json
from types import SimpleNamespace

from gaia.agents.tools._email.scopes import READ_CAPABLE_SCOPES
from gaia.agents.tools.email_tools import (
    EMAIL_AGENT_ID,
    EmailToolsMixin,
    _classify_mailbox,
)
from gaia.native_service import run_service, serve_requests

READS = frozenset(
    [
        "list_connected_mailboxes",
        "check_mailbox_access",
        "list_inbox",
        "search_email",
        "read_email",
        "get_thread",
        "list_mail_folders",
        "list_waiting_on_you",
    ]
)


class MailService(EmailToolsMixin):
    def __init__(self):
        self.config = SimpleNamespace(surface="cli")
        self._turn_seq = 0
        self._tools = {}
        self.register_email_tools(registry=self._tools)

    @staticmethod
    def _mailbox_readable() -> bool:
        """Check read access without fetching mail or returning account details."""
        from gaia.agents.tools._email import fixture
        from gaia.connectors.credential_wait import read_within
        from gaia.connectors.grants import load_grants

        if fixture.fixture_path():
            return fixture.is_attached()

        # An unrelated grant must not trigger a keychain prompt.
        grants = load_grants()
        providers = [
            provider
            for provider, scopes in READ_CAPABLE_SCOPES.items()
            if set(scopes).intersection(
                grants.get(provider, {}).get(EMAIL_AGENT_ID, ())
            )
        ]
        if not providers:
            return False
        return read_within(
            "mailbox-readiness",
            lambda: any(_classify_mailbox(p)[0] is not None for p in providers),
            "your mailbox settings",
        )

    def dispatch(self, method, params):
        if method == "mailbox_readable":
            return {"readable": self._mailbox_readable()}
        if method not in READS:
            raise PermissionError(
                "The native mailbox service only supports reading mail"
            )
        self._turn_seq = params["turn"]
        self.config.surface = params["surface"]
        tool = self._tools[method]
        return json.loads(tool["function"](**params["args"]))


def serve(reader, writer):
    serve_requests(reader, writer, MailService().dispatch)


if __name__ == "__main__":
    run_service(serve)
