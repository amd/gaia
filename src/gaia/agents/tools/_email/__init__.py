# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Mailbox backends for :mod:`gaia.agents.tools.email_tools`.

Gmail and Microsoft Graph, each emitting the same provider-neutral summary
shape so the tools above never learn which mailbox answered.

Reads run through the read backends. Drafting and sending run through their
write subclasses, under a scope resolved separately. Organize and delete verbs
land with the action ledger in a later phase — see
``docs/plans/email-triage-skill.mdx``.
"""

import logging
import re

import httpx

from gaia.agents.tools._email.errors import MailboxAuthError, MailboxError
from gaia.agents.tools._email.gmail import GMAIL_API_BASE, GmailReadBackend
from gaia.agents.tools._email.graph import (
    GRAPH_API_BASE,
    OutlookReadBackend,
    message_summary,
)

# httpx includes the full URL in its INFO record. Even an otherwise safe
# path can contain a private search term in its query. Match only the mail
# endpoints. Other Graph clients (calendar, files) share the same host.
_MAIL_REQUEST = re.compile(
    rf"(?:{re.escape(GMAIL_API_BASE)}|"
    rf"{re.escape(GRAPH_API_BASE)}/me/(?:mailFolders|messages|sendMail))(?:[/?#]|$)"
)


def _redact_mail_url(value):
    if isinstance(value, (httpx.URL, str)) and _MAIL_REQUEST.match(str(value)):
        return "[mail request]"
    return value


class _MailRequestLogFilter(logging.Filter):
    """Keep the HTTP method and status without recording a mailbox URL."""

    def filter(self, record):
        args = record.args
        if isinstance(args, tuple):
            record.args = tuple(_redact_mail_url(arg) for arg in args)
        elif isinstance(args, dict):
            record.args = {key: _redact_mail_url(val) for key, val in args.items()}
        return True


logging.getLogger("httpx").addFilter(_MailRequestLogFilter())

__all__ = [
    "GMAIL_API_BASE",
    "GRAPH_API_BASE",
    "GmailReadBackend",
    "MailboxAuthError",
    "MailboxError",
    "OutlookReadBackend",
    "message_summary",
]
