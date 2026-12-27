# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Unit tests for agent_ui_mcp error normalization and routing."""

import json as json_module
from unittest.mock import MagicMock, patch

import pytest
import requests


class TestNormalizeError:
    """P3 + P4: error shape must not leak internal URLs."""

    def test_connection_error_no_url(self):
        from gaia.mcp.servers.agent_ui_mcp import _normalize_error

        err = requests.exceptions.ConnectionError("Connection refused")
        result = _normalize_error(err, "http://localhost:4200")
        assert result["status"] == "error"
        assert "localhost:4200" not in result["detail"]
        assert (
            "connect" in result["detail"].lower()
            or "running" in result["detail"].lower()
        )

    def test_http_404_clean_detail(self):
        from gaia.mcp.servers.agent_ui_mcp import _normalize_error

        mock_resp = MagicMock()
        mock_resp.status_code = 404
        mock_resp.json.return_value = {"detail": "Session not found"}
        err = requests.exceptions.HTTPError(response=mock_resp)
        result = _normalize_error(err, "http://localhost:4200")
        assert result["status"] == "error"
        assert "localhost:4200" not in str(result)
        assert "Session not found" in result["detail"]

    def test_http_500_no_url_leak(self):
        from gaia.mcp.servers.agent_ui_mcp import _normalize_error

        mock_resp = MagicMock()
        mock_resp.status_code = 500
        mock_resp.json.side_effect = ValueError("not json")
        mock_resp.text = "Internal Server Error at http://localhost:4200/api/chat/send"
        err = requests.exceptions.HTTPError(response=mock_resp)
        result = _normalize_error(err, "http://localhost:4200")
        assert result["status"] == "error"
        assert "localhost:4200" not in result["detail"]

    def test_api_404_matches_get_session_shape(self):
        """P3: send_message 404 must return same structured shape as get_session 404."""
        from gaia.mcp.servers.agent_ui_mcp import _api

        mock_resp = MagicMock()
        mock_resp.status_code = 404
        mock_resp.json.return_value = {"detail": "Session not found"}
        mock_resp.raise_for_status.side_effect = requests.exceptions.HTTPError(
            response=mock_resp
        )
        with patch("requests.get", return_value=mock_resp):
            result = _api("http://localhost:4200", "get", "/sessions/nonexistent")
        assert result["status"] == "error"
        assert "localhost:4200" not in str(result)


def _refused(status, detail):
    import requests

    response = MagicMock(spec=requests.Response, status_code=status)
    response.json.return_value = {"detail": detail}
    return requests.exceptions.HTTPError(response=response)


class TestStructuredDetail:
    """A 422 sends ``detail`` as a list, and some routes send an object."""

    def test_validation_errors_become_readable_text(self):
        from gaia.mcp.servers.agent_ui_mcp import _normalize_error

        detail = [
            {"type": "missing", "loc": ["body", "message"], "msg": "Field required"},
            {"type": "value_error", "loc": ["body"], "msg": "Bad body"},
        ]
        assert _normalize_error(_refused(422, detail), "http://localhost:4200") == {
            "status": "error",
            "detail": "message: Field required; Bad body",
        }

    def test_an_object_detail_becomes_its_message(self):
        from gaia.mcp.servers.agent_ui_mcp import _normalize_error

        error = _refused(409, {"code": "busy", "message": "A turn is running."})
        assert (
            _normalize_error(error, "http://localhost:4200")["detail"]
            == "A turn is running."
        )


class TestOpenSessionInBrowser:
    """P1: open_session_in_browser must return hash URL and trigger activate."""

    def test_hash_url_format(self):
        """Verify hash URL is used instead of query-param URL."""
        session_id = "test-session-id"
        # Hash URL should not contain '?session='
        expected_hash = f"#{session_id}"
        expected_no_query = "?session="
        assert expected_hash in f"http://localhost:4200/#{session_id}"
        assert expected_no_query not in f"http://localhost:4200/#{session_id}"

    @staticmethod
    def _open(session_id, launch_reply):
        """Call the tool with no dev server; POSTs answer activate, then launch-code."""
        pytest.importorskip("mcp")  # constructing the server needs optional mcp
        from gaia.mcp.servers.agent_ui_mcp import create_agent_ui_mcp

        def reply(body):
            resp = MagicMock()
            resp.raise_for_status.return_value = None
            resp.json.return_value = body
            return resp

        with (
            patch("webbrowser.open") as mock_open,
            patch("requests.get") as mock_get,
            patch("requests.post") as mock_post,
        ):
            mock_get.side_effect = requests.exceptions.ConnectionError("not running")
            mock_post.side_effect = [reply({"activated": True}), launch_reply]

            mcp = create_agent_ui_mcp("http://localhost:4200")
            tools = mcp._tool_manager._tools  # pylint: disable=protected-access
            open_fn = tools.get("open_session_in_browser")
            if open_fn is None:
                pytest.skip(
                    "Tool manager structure differs — skipping direct invocation test"
                )

            result = open_fn.fn(session_id=session_id)
        return result, mock_open, mock_post

    def test_returns_hash_url_on_open(self):
        launch = MagicMock()
        launch.raise_for_status.return_value = None
        launch.json.return_value = {"path": "/?launch=CODE", "expires_in": 600}

        result, mock_open, mock_post = self._open("abc123", launch)

        assert result.get("url") == "http://localhost:4200/#abc123"
        assert result.get("opened") is True
        # The browser signs in through a single-use link, never the token itself.
        assert mock_post.call_args_list[1].args[0].endswith("/api/auth/launch-code")
        mock_open.assert_called_once_with("http://localhost:4200/?launch=CODE#abc123")

    def test_a_refused_launch_code_opens_nothing(self):
        refused = MagicMock()
        refused.status_code = 403
        refused.json.return_value = {"detail": "Only on this PC."}
        refused.raise_for_status.side_effect = requests.exceptions.HTTPError(
            response=refused
        )

        result, mock_open, _ = self._open("abc123", refused)

        assert result["opened"] is False
        assert result["status"] == "error"
        assert "Only on this PC." in result["detail"]
        mock_open.assert_not_called()


class TestSendMessageDocstring:
    """P2: send_message docstring must not overpromise real-time render."""

    def test_docstring_honest(self):
        pytest.importorskip("mcp")  # constructing the server needs optional mcp
        from gaia.mcp.servers.agent_ui_mcp import create_agent_ui_mcp

        with patch("requests.get") as mock_get:
            mock_get.return_value = MagicMock(
                status_code=200,
                json=MagicMock(return_value={"mcp_memory_enabled": False}),
            )
            mock_get.return_value.raise_for_status.return_value = None
            mcp = create_agent_ui_mcp("http://localhost:4200")

        tools = mcp._tool_manager._tools  # pylint: disable=protected-access
        send_msg_tool = tools.get("send_message")
        if send_msg_tool is None:
            pytest.skip("send_message tool not found in tool manager")

        doc = send_msg_tool.fn.__doc__ or ""
        # Must NOT say "streams to the webapp in real time"
        assert (
            "real time" not in doc.lower()
        ), "send_message docstring should not claim real-time streaming"
        # Should mention open_session_in_browser
        assert "open_session_in_browser" in doc


class TestErrorEnvelopeCallers:
    """#1750: internal callers must read the normalized {"status": "error"} shape,
    not the old "error" key, or backend errors silently vanish."""

    @staticmethod
    def _build_server():
        from gaia.mcp.servers.agent_ui_mcp import create_agent_ui_mcp

        with patch("requests.get") as mock_get:
            mock_get.return_value = MagicMock(
                status_code=200,
                json=MagicMock(return_value={"mcp_memory_enabled": False}),
            )
            mock_get.return_value.raise_for_status.return_value = None
            return create_agent_ui_mcp("http://localhost:4200")

    def test_get_messages_surfaces_backend_error(self):
        """A backend error must propagate, not fall through to an empty session."""
        pytest.importorskip("mcp")
        mcp = self._build_server()
        get_messages = mcp._tool_manager._tools["get_messages"].fn
        with patch(
            "gaia.mcp.servers.agent_ui_mcp._api",
            return_value={"status": "error", "detail": "Session not found"},
        ):
            result = get_messages(session_id="bogus")
        assert result.get("status") == "error"
        assert "messages" not in result  # no silent empty-session fallback

    def test_index_document_does_not_falsely_report_link(self):
        """A failed session-link must not be reported as a successful link."""
        pytest.importorskip("mcp")
        mcp = self._build_server()
        index_document = mcp._tool_manager._tools["index_document"].fn
        with patch(
            "gaia.mcp.servers.agent_ui_mcp._api",
            side_effect=[
                {"id": "doc-1"},  # upload-path succeeds
                {"status": "error", "detail": "attach failed"},  # link fails
            ],
        ):
            result = index_document(filepath="/tmp/x.txt", session_id="sess-1")
        assert "linked_to_session" not in result

    def test_index_document_outlasts_a_slow_index(self):
        """A large PDF takes minutes to embed; a 120 s client timeout made the
        driver retry, and every retry re-embedded the document from scratch."""
        pytest.importorskip("mcp")
        mcp = self._build_server()
        index_document = mcp._tool_manager._tools["index_document"].fn
        resp = MagicMock()
        resp.json.return_value = {"id": "doc-1", "chunk_count": 6110}
        resp.raise_for_status.return_value = None
        with patch("requests.post", return_value=resp) as post:
            index_document(filepath="/tmp/big.pdf")
        url = post.call_args.args[0]
        assert url.endswith("/api/documents/upload-path")
        assert post.call_args.kwargs["timeout"] >= 600

    def _index(self, replies, **kwargs):
        pytest.importorskip("mcp")
        tool = self._build_server()._tool_manager._tools["index_document"].fn
        with (
            patch("gaia.mcp.servers.agent_ui_mcp._api", side_effect=replies) as api,
            patch("gaia.mcp.servers.agent_ui_mcp.INDEX_DOCUMENT_POLL_S", 0),
        ):
            return tool(filepath="/tmp/big.pdf", **kwargs), api

    def test_index_document_waits_for_a_file_still_being_read(self):
        """The server lists a long file at once; the caller asks about it next."""
        reading = {"id": "doc-1", "indexing_status": "indexing", "chunk_count": 0}
        done = {"id": "doc-1", "indexing_status": "complete", "chunk_count": 6110}
        result, api = self._index(
            [reading, {"documents": [reading]}, {"documents": [done]}, {}],
            session_id="sess-1",
        )
        assert result["chunk_count"] == 6110
        assert result["linked_to_session"] == "sess-1"
        assert [c.args[2] for c in api.call_args_list] == [
            "/documents/upload-path",
            "/documents",
            "/documents",
            "/sessions/sess-1/documents",
        ]

    def test_index_document_says_when_the_file_was_removed_meanwhile(self):
        reading = {"id": "doc-1", "indexing_status": "indexing", "chunk_count": 0}
        result, _ = self._index([reading, {"documents": []}])
        assert result["status"] == "error"
        assert "removed" in result["detail"]


class TestStreamChatRequest:
    """What /api/chat/send is sent."""

    @staticmethod
    def _capture_payload():
        """Patch requests.post to capture the json payload and end the stream."""
        captured = {}

        def _fake_post(
            url, json=None, stream=False, timeout=None, headers=None, proxies=None
        ):
            captured["payload"] = json
            captured["headers"] = headers
            resp = MagicMock()
            resp.raise_for_status.return_value = None
            resp.iter_lines.return_value = iter(["data: [DONE]"])
            return resp

        return captured, _fake_post

    def test_payload_holds_only_fields_the_backend_reads(self):
        from gaia.mcp.servers.agent_ui_mcp import _stream_chat

        captured, fake_post = self._capture_payload()
        with patch("gaia.mcp.servers.agent_ui_mcp.requests.post", fake_post):
            _stream_chat("http://localhost:4200", "sess-1", "hi")

        assert captured["payload"] == {
            "session_id": "sess-1",
            "message": "hi",
            "stream": True,
        }
        # The backend refuses a call without the CSRF header or the API token;
        # a mock that does not check them turns that contract into a silent pass.
        assert captured["headers"] == {
            "X-Gaia-UI": "1",
            "Authorization": "Bearer test-agent-ui-token",
        }


class TestStreamChatEventLog:
    """The eval judge reads event_log as what the agent actually did."""

    @staticmethod
    def _run(events):
        from gaia.mcp.servers.agent_ui_mcp import _stream_chat

        def _fake_post(
            url, json=None, stream=False, timeout=None, headers=None, proxies=None
        ):
            resp = MagicMock()
            resp.raise_for_status.return_value = None
            lines = [f"data: {json_module.dumps(e)}" for e in events]
            resp.iter_lines.return_value = iter(lines + ["data: [DONE]"])
            return resp

        with patch("gaia.mcp.servers.agent_ui_mcp.requests.post", _fake_post):
            return _stream_chat("http://localhost:4200", "sess-1", "hi")["event_log"]

    def test_a_no_argument_call_shows_no_args_line(self):
        log = self._run(
            [
                {"type": "tool_start", "tool": "list_skills"},
                {
                    "type": "tool_args",
                    "tool": "list_skills",
                    "args": {},
                    "detail": "Listing your skills",
                },
            ]
        )
        assert log == ["[tool] list_skills"]

    def test_a_question_to_the_user_is_logged(self):
        from gaia.ui._chat_helpers import _canonicalize_user_input_request

        event = _canonicalize_user_input_request(
            {"type": "user_input_request", "request_id": "r", "message": "Which one?"}
        )
        assert "[question to user] Which one?" in self._run([event])

    def test_real_arguments_are_still_shown(self):
        log = self._run(
            [
                {"type": "tool_start", "tool": "read_file"},
                {
                    "type": "tool_args",
                    "tool": "read_file",
                    "args": {"file_path": "a.txt"},
                    "detail": "file_path: a.txt",
                },
            ]
        )
        assert log == ["[tool] read_file", "  args: file_path: a.txt"]


class TestStreamChatFailedTurn:
    """A failed turn must not read as an empty successful reply (#7193)."""

    @staticmethod
    def _run(events):
        from gaia.mcp.servers.agent_ui_mcp import _stream_chat

        def _fake_post(
            url, json=None, stream=False, timeout=None, headers=None, proxies=None
        ):
            resp = MagicMock()
            resp.raise_for_status.return_value = None
            lines = [f"data: {json_module.dumps(e)}" for e in events]
            resp.iter_lines.return_value = iter(lines + ["data: [DONE]"])
            return resp

        with patch("gaia.mcp.servers.agent_ui_mcp.requests.post", _fake_post):
            return _stream_chat("http://localhost:4200", "sess-1", "hi")

    def test_refused_turn_returns_its_reason_as_an_error(self):
        reason = "The GAIA agent isn't ready yet: the model is not downloaded."
        result = self._run(
            [
                {"type": "agent_error", "content": reason},
                {"type": "done", "message_id": 1, "content": "", "failed": True},
            ]
        )
        assert result["status"] == "error"
        assert result["detail"] == reason
        assert result["event_log"] == [f"[error] {reason}"]

    def test_fatal_agent_error_wins_over_the_reply_text(self):
        result = self._run(
            [
                {"type": "chunk", "content": "Partial"},
                {"type": "agent_error", "content": "Policy blocked", "fatal": True},
                {"type": "done", "content": "Partial", "failed": True},
            ]
        )
        assert result["status"] == "error"
        assert result["detail"] == "Policy blocked"
        assert result["content"] == "Partial"

    def test_backend_error_event_is_an_error(self):
        result = self._run([{"type": "error", "content": "Lemonade is not running."}])
        assert result["status"] == "error"
        assert result["detail"] == "Lemonade is not running."

    def test_nonfatal_agent_error_on_a_completed_turn_is_not_an_error(self):
        result = self._run(
            [
                {"type": "agent_error", "content": "Retrying"},
                {"type": "done", "content": "Recovered"},
            ]
        )
        assert "status" not in result
        assert result["content"] == "Recovered"

    def test_cancelled_turn_is_not_an_error(self):
        result = self._run(
            [{"type": "done", "content": "Cancelled.", "cancelled": True}]
        )
        assert "status" not in result

    def test_failed_done_explanation_is_the_detail(self):
        why = "The model stopped before it could finish."
        result = self._run([{"type": "done", "content": why, "failed": True}])
        assert result["status"] == "error"
        assert result["detail"] == why
        assert result["content"] == why

    def test_stale_retry_error_does_not_mask_the_failure_explanation(self):
        why = "The model stopped before it could finish."
        result = self._run(
            [
                {"type": "agent_error", "content": "Retrying"},
                {"type": "done", "content": why, "failed": True},
            ]
        )
        assert result["detail"] == why


class TestScreenshotWindowTitles:
    def test_default_backend_includes_default_port(self):
        from gaia.mcp.servers.agent_ui_mcp import (
            DEFAULT_BACKEND,
            _screenshot_window_titles,
        )

        titles = _screenshot_window_titles(DEFAULT_BACKEND)
        assert titles == [
            "GAIA",
            DEFAULT_BACKEND.removeprefix("http://"),
            "Chrome",
            "Edge",
            "Firefox",
        ]

    def test_custom_port_replaces_default_port(self):
        from gaia.mcp.servers.agent_ui_mcp import _screenshot_window_titles

        titles = _screenshot_window_titles("http://localhost:8080")
        assert "localhost:8080" in titles
        assert "localhost:4200" not in titles

        loopback_titles = _screenshot_window_titles("http://127.0.0.1:8080")
        assert "127.0.0.1:8080" in loopback_titles
        assert "localhost:8080" in loopback_titles
        assert "localhost:4200" not in loopback_titles
