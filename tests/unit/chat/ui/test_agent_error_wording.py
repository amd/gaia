# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""No raw exception text reaches a chat bubble.

In v0.28.1-rc8 a busy model server made a chat bubble read ``Could not work out
the context window for Gemma-4-E4B-it-GGUF, so this turn was stopped:
('Connection aborted.', RemoteDisconnected('Remote end closed connection without
response'))``. Every ``agent_error`` that quotes an exception now goes through
``gaia.ui.error_wording.plain_error``; this file holds the emit sites to it and
pins what the formatter says.
"""

import http.client
import re
from pathlib import Path

import pytest
import requests

from gaia.ui.error_wording import looks_like_raw_exception, plain_error

UI = Path(__file__).resolve().parents[4] / "src" / "gaia" / "ui"

# The ways an emit quotes an exception without going through the formatter.
_RAW_QUOTE = re.compile(
    r"\{(exc|e|err|error|detail)(![rs])?\}|\b(str|repr)\((exc|e|err|error)\)|\b(exc|e|err|error)\.args\b"
)


def _agent_error_emits(text: str):
    """(line number, the emit's source) for every ``agent_error`` event built in *text*."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if '"type": "agent_error"' not in line:
            continue
        # The dict literal closes within a few lines; stop at its closing brace.
        block, depth = [], 0
        for j in range(i - 1, min(i + 14, len(lines))):
            block.append(lines[j])
            depth += lines[j].count("{") - lines[j].count("}")
            if j > i and depth <= 0:
                break
        yield i + 1, "\n".join(block)


@pytest.mark.parametrize(
    "path", sorted(p for p in UI.rglob("*.py") if "__tests__" not in p.parts)
)
def test_every_agent_error_that_quotes_an_exception_uses_plain_error(path):
    text = path.read_text(encoding="utf-8")
    offending = [
        f"{path.relative_to(UI.parents[2])}:{line}"
        for line, block in _agent_error_emits(text)
        if _RAW_QUOTE.search(block)
        and "plain_error(" not in block
        and "start_detail"
        not in block  # parsed by start_failed_text, never shown whole
    ]
    assert not offending, (
        f"{offending} put an exception's text straight into a chat bubble. Wrap it: "
        "plain_error(exc)."
    )


def test_the_rc8_bubble_text_is_now_a_sentence():
    exc = requests.exceptions.ConnectionError(
        (
            "Connection aborted.",
            http.client.RemoteDisconnected(
                "Remote end closed connection without response"
            ),
        )
    )
    said = plain_error(exc)
    assert said == "the connection was closed before an answer came"
    assert not looks_like_raw_exception(said)


def test_a_timeout_and_a_generic_request_failure_are_plain_too():
    assert (
        plain_error(
            requests.exceptions.ReadTimeout(
                "HTTPConnectionPool(host=x): Read timed out."
            )
        )
        == "the request timed out"
    )
    assert (
        plain_error(requests.exceptions.InvalidURL("No host supplied"))
        == "the request failed"
    )


def test_an_exception_written_for_the_user_is_passed_through():
    assert (
        plain_error(RuntimeError("Run gaia init to install the model server."))
        == "Run gaia init to install the model server."
    )


def test_user_message_wins_over_str():
    class Classified(Exception):
        user_message = "The model server is still loading the model."

    assert (
        plain_error(Classified("backend 503 {json...}"))
        == "The model server is still loading the model."
    )


@pytest.mark.parametrize(
    "text",
    [
        "('Connection aborted.', RemoteDisconnected('x'))",
        "ValueError: invalid literal for int()",
        "KeyError('model')",
        "Traceback (most recent call last):\n  File ...",
        "<class 'socket.timeout'>",
    ],
)
def test_developer_text_is_recognised(text):
    assert looks_like_raw_exception(text)


@pytest.mark.parametrize(
    "text",
    [
        "The model server is not running.",
        "Indexing big.csv made no progress for 120 s and was stopped.",
        "Error: the folder is outside the chat's allowed paths",  # plain prose, no Python type
    ],
)
def test_plain_prose_is_left_alone(text):
    assert not looks_like_raw_exception(text)


def test_a_repr_only_exception_is_described_by_kind_and_logged(caplog):
    class Odd(Exception):
        pass

    with caplog.at_level("WARNING", logger="gaia.ui.error_wording"):
        said = plain_error(Odd("('a', KeyError('b'))"))
    assert said == "an unexpected error; the details are in GAIA's log"
    assert "Odd" not in said  # no Python type name in the bubble
    assert "KeyError" in caplog.text


def _refused():
    return requests.exceptions.ConnectionError(
        "HTTPConnectionPool(host='127.0.0.1', port=13305): Max retries exceeded "
        "(Caused by NewConnectionError('Connection refused'))"
    )


def test_a_refused_connection_is_told_apart_from_a_dropped_one():
    said = plain_error(_refused())
    assert said == "the connection was refused"
    assert not looks_like_raw_exception(said)


def test_a_sidecar_bubble_names_the_agent_not_the_model_server_and_advises_once():
    """The formatter stays neutral about which process failed: the emit says that."""
    from gaia.ui.sidecar.profiles import GAIA_PROFILE
    from gaia.ui.sidecar.relay import _full_access_error

    bubble = _full_access_error(GAIA_PROFILE, True, _refused())["content"]
    assert "model server" not in bubble.lower()
    assert "agent" in bubble and "the connection was refused" in bubble
    assert bubble.lower().count("send the message again") == 1
    assert not looks_like_raw_exception(bubble)
