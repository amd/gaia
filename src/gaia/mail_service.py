# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The eight read-only mailbox calls available to an interactive native chat."""

import json
from types import SimpleNamespace

from gaia.agents.tools.email_tools import EmailToolsMixin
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

    def dispatch(self, method, params):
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
