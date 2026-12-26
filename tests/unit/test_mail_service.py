# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Read-only mail service isolation and per-turn accounting."""

import io
import json

import pytest

from gaia import mail_service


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
