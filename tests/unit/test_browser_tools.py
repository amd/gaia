# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Unit tests for WebClient and BrowserToolsMixin."""

import os
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# ChatAgent ships in the flagship gaia-agent-gaia wheel (#6099). The
# WebClient / BrowserToolsMixin tests below don't need it, so import it lazily
# and skip only the ChatAgent integration class when the wheel is absent.
try:
    from gaia_reference.chat_agent import ChatAgent, ChatAgentConfig
except ImportError:
    ChatAgent = ChatAgentConfig = None

from gaia.web import client as web_client
from gaia.web.client import WebClient, _SearchGate


@pytest.fixture(autouse=True)
def _instant_search_backoff(monkeypatch):
    """Search pacing and backoff are pinned in test_web_search_rate_limit.py."""
    monkeypatch.setattr(
        web_client, "_SEARCH_GATE", _SearchGate(min_interval=0.0, sleep=lambda s: None)
    )
    # A Tavily connector configured on the dev box must not answer these tests.
    monkeypatch.setattr(
        "gaia.connectors.mcp_server.is_mcp_server_configured", lambda _id: False
    )


# ===== WebClient Tests =====


class TestWebClientURLValidation:
    """Test URL validation and SSRF prevention."""

    def setup_method(self):
        self.client = WebClient()

    def teardown_method(self):
        self.client.close()

    def test_valid_http_url(self):
        """Accept valid HTTP URLs."""
        with patch.object(self.client, "_validate_host_ip"):
            result = self.client.validate_url("http://example.com")
            assert result == "http://example.com"

    def test_valid_https_url(self):
        """Accept valid HTTPS URLs."""
        with patch.object(self.client, "_validate_host_ip"):
            result = self.client.validate_url("https://example.com/page")
            assert result == "https://example.com/page"

    def test_blocked_scheme_ftp(self):
        """Block FTP scheme."""
        with pytest.raises(ValueError, match="Blocked URL scheme"):
            self.client.validate_url("ftp://example.com/file")

    def test_blocked_scheme_file(self):
        """Block file:// scheme."""
        with pytest.raises(ValueError, match="Blocked URL scheme"):
            self.client.validate_url("file:///etc/passwd")

    def test_blocked_scheme_javascript(self):
        """Block javascript: scheme."""
        with pytest.raises(ValueError, match="Blocked URL scheme"):
            self.client.validate_url("javascript:alert(1)")

    def test_blocked_port_ssh(self):
        """Block SSH port 22."""
        with pytest.raises(ValueError, match="Blocked port"):
            self.client.validate_url("http://example.com:22/path")

    def test_blocked_port_mysql(self):
        """Block MySQL port 3306."""
        with pytest.raises(ValueError, match="Blocked port"):
            self.client.validate_url("http://example.com:3306/db")

    def test_no_hostname(self):
        """Block URLs without hostname."""
        with pytest.raises(ValueError, match="no hostname"):
            self.client.validate_url("http://")

    def test_private_ip_blocked(self):
        """Block private IP addresses (192.168.x.x)."""
        with patch("socket.getaddrinfo") as mock_dns:
            mock_dns.return_value = [
                (2, 1, 6, "", ("192.168.1.1", 0)),
            ]
            with pytest.raises(ValueError, match="private/reserved IP"):
                self.client.validate_url("http://internal.example.com")

    def test_loopback_blocked(self):
        """Block localhost/loopback addresses."""
        with patch("socket.getaddrinfo") as mock_dns:
            mock_dns.return_value = [
                (2, 1, 6, "", ("127.0.0.1", 0)),
            ]
            with pytest.raises(ValueError, match="private/reserved IP"):
                self.client.validate_url("http://localhost")

    def test_link_local_blocked(self):
        """Block link-local addresses (cloud metadata)."""
        with patch("socket.getaddrinfo") as mock_dns:
            mock_dns.return_value = [
                (2, 1, 6, "", ("169.254.169.254", 0)),
            ]
            with pytest.raises(ValueError, match="private/reserved IP"):
                self.client.validate_url("http://metadata.google.internal")

    def test_unresolvable_hostname(self):
        """Handle DNS resolution failure."""
        import socket

        with patch("socket.getaddrinfo", side_effect=socket.gaierror("Not found")):
            with pytest.raises(ValueError, match="Cannot resolve hostname"):
                self.client.validate_url("http://nonexistent.invalid")


class TestWebClientSanitizeFilename:
    """Test filename sanitization for downloads."""

    def test_normal_filename(self):
        assert WebClient._sanitize_filename("report.pdf") == "report.pdf"

    def test_path_traversal(self):
        result = WebClient._sanitize_filename("../../etc/passwd")
        assert "/" not in result
        assert "\\" not in result
        assert result == "passwd"

    def test_null_bytes(self):
        result = WebClient._sanitize_filename("file\x00.txt")
        assert "\x00" not in result

    def test_hidden_file(self):
        result = WebClient._sanitize_filename(".htaccess")
        assert not result.startswith(".")
        assert result == "_.htaccess"

    def test_special_characters(self):
        result = WebClient._sanitize_filename("my file (2).pdf")
        # Only safe chars remain
        assert all(
            c in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
            for c in result
        )

    def test_empty_becomes_download(self):
        assert WebClient._sanitize_filename("") == "download"

    def test_long_filename_truncated(self):
        long_name = "a" * 300 + ".pdf"
        result = WebClient._sanitize_filename(long_name)
        assert len(result) <= 200


class TestWebClientRateLimiting:
    """Test per-domain rate limiting."""

    def setup_method(self):
        self.client = WebClient(rate_limit=0.1)  # Short for testing

    def teardown_method(self):
        self.client.close()

    def test_rate_limit_tracks_domains(self):
        """Rate limit state is per-domain."""
        # Use explicit .keys() / dict .get() to make intent unambiguous —
        # the previous ``"example.com" in <dict>`` form was flagged by
        # CodeQL's py/incomplete-url-substring-sanitization even though
        # it's a dict-key existence check, not URL sanitization.
        self.client._rate_limit_wait("example.com")
        assert self.client._domain_last_request.get("example.com") is not None

    def test_different_domains_independent(self):
        """Different domains don't share rate limit state."""
        d1, d2 = "a.com", "b.com"
        self.client._rate_limit_wait(d1)
        self.client._rate_limit_wait(d2)
        tracked = self.client._domain_last_request
        # Explicit key-present assertions — CodeQL's URL-substring rule
        # was flagging the ``"a.com" in <list>`` form as a sanitization
        # sink even though it's just dict/list membership.
        assert tracked.get(d1) is not None
        assert tracked.get(d2) is not None


class TestWebClientHTMLExtraction:
    """Test HTML content extraction."""

    def setup_method(self):
        self.client = WebClient()

    def teardown_method(self):
        self.client.close()

    @pytest.fixture(autouse=True)
    def check_bs4(self):
        """Skip if BeautifulSoup not available."""
        try:
            from bs4 import BeautifulSoup  # noqa: F401
        except ImportError:
            pytest.skip("beautifulsoup4 not installed")

    def test_extract_text_headings(self):
        """Headings are preserved with formatting."""
        html = "<html><body><h1>Title</h1><p>Body text here.</p></body></html>"
        soup = self.client.parse_html(html)
        text = self.client.extract_text(soup)
        assert "Title" in text
        assert "Body text here." in text

    def test_extract_text_removes_scripts(self):
        """Script tags are removed."""
        html = '<html><body><p>Visible</p><script>alert("xss")</script></body></html>'
        soup = self.client.parse_html(html)
        text = self.client.extract_text(soup)
        assert "Visible" in text
        assert "alert" not in text

    def test_extract_text_removes_nav(self):
        """Navigation is removed."""
        html = "<html><body><nav>Menu items</nav><p>Content here.</p></body></html>"
        soup = self.client.parse_html(html)
        text = self.client.extract_text(soup)
        assert "Content here." in text
        assert "Menu items" not in text

    def test_extract_text_truncation(self):
        """Text is truncated at max_length."""
        html = "<html><body><p>" + "word " * 2000 + "</p></body></html>"
        soup = self.client.parse_html(html)
        text = self.client.extract_text(soup, max_length=100)
        assert len(text) <= 120  # Slight overshoot for truncation message
        assert "truncated" in text

    def test_extract_tables_basic(self):
        """Extract a basic HTML table."""
        html = """
        <html><body>
        <table>
            <tr><th>Name</th><th>Value</th></tr>
            <tr><td>Alpha</td><td>100</td></tr>
            <tr><td>Beta</td><td>200</td></tr>
        </table>
        </body></html>
        """
        soup = self.client.parse_html(html)
        tables = self.client.extract_tables(soup)
        assert len(tables) == 1
        assert len(tables[0]["data"]) == 2
        assert tables[0]["data"][0]["Name"] == "Alpha"
        assert tables[0]["data"][1]["Value"] == "200"

    def test_extract_tables_skips_single_row(self):
        """Skip tables with only one row (likely layout)."""
        html = """
        <html><body>
        <table><tr><td>Single row</td></tr></table>
        </body></html>
        """
        soup = self.client.parse_html(html)
        tables = self.client.extract_tables(soup)
        assert len(tables) == 0

    def test_extract_links(self):
        """Extract links with text and resolved URLs."""
        html = """
        <html><body>
        <a href="/page1">Page One</a>
        <a href="https://other.com/page2">Page Two</a>
        <a href="#section">Anchor Only</a>
        </body></html>
        """
        soup = self.client.parse_html(html)
        links = self.client.extract_links(soup, "https://example.com")
        # Should have 2 links (anchor-only skipped)
        assert len(links) == 2
        assert links[0]["text"] == "Page One"
        assert links[0]["url"] == "https://example.com/page1"
        assert links[1]["url"] == "https://other.com/page2"

    def test_extract_links_deduplication(self):
        """Duplicate links are removed."""
        html = """
        <html><body>
        <a href="/page">Link 1</a>
        <a href="/page">Link 2</a>
        </body></html>
        """
        soup = self.client.parse_html(html)
        links = self.client.extract_links(soup, "https://example.com")
        assert len(links) == 1


class TestWebClientDuckDuckGo:
    """Test DuckDuckGo search parsing."""

    def setup_method(self):
        self.client = WebClient()

    def teardown_method(self):
        self.client.close()

    @pytest.fixture(autouse=True)
    def check_bs4(self):
        try:
            from bs4 import BeautifulSoup  # noqa: F401
        except ImportError:
            pytest.skip("beautifulsoup4 not installed")

    def test_parse_ddg_results(self):
        """Parse DuckDuckGo search result HTML."""
        mock_html = """
        <html><body>
        <div class="result">
            <a class="result__a" href="https://duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fpage">
                Example Result
            </a>
            <a class="result__snippet">This is a snippet about the result.</a>
        </div>
        <div class="result">
            <a class="result__a" href="https://duckduckgo.com/l/?uddg=https%3A%2F%2Fother.com">
                Other Result
            </a>
            <a class="result__snippet">Another snippet.</a>
        </div>
        </body></html>
        """
        mock_response = MagicMock()
        mock_response.text = mock_html
        mock_response.status_code = 200
        mock_response.headers = {"Content-Type": "text/html"}
        mock_response.encoding = "utf-8"
        mock_response.apparent_encoding = "utf-8"

        with patch.object(self.client, "_request", return_value=mock_response):
            results = self.client.search_duckduckgo("test query", num_results=5)

        assert len(results) == 2
        assert results[0]["title"] == "Example Result"
        assert results[0]["url"] == "https://example.com/page"
        assert results[1]["title"] == "Other Result"

    def test_a_challenged_search_raises_instead_of_finding_nothing(self):
        """DDG answers an automated-traffic check with 202 and no results."""
        mock_response = MagicMock()
        mock_response.text = "<html><body>challenge</body></html>"
        mock_response.status_code = 202
        mock_response.headers = {"Content-Type": "text/html"}

        with patch.object(self.client, "_request", return_value=mock_response):
            with pytest.raises(RuntimeError, match="HTTP 202"):
                self.client.search_duckduckgo("test query")


class TestWebClientDownload:
    """Test file download functionality."""

    def setup_method(self):
        self.client = WebClient()

    def teardown_method(self):
        self.client.close()

    def test_download_streams_to_disk(self):
        """Download streams content to disk."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {
            "Content-Type": "application/pdf",
            "Content-Length": "1024",
        }
        mock_response.iter_content.return_value = [b"x" * 1024]

        with (
            patch.object(self.client, "validate_url"),
            patch.object(self.client, "_rate_limit_wait"),
            patch.object(self.client._session, "get", return_value=mock_response),
        ):
            with tempfile.TemporaryDirectory() as tmpdir:
                result = self.client.download(
                    "https://example.com/file.pdf",
                    save_dir=tmpdir,
                )
                assert result["size"] == 1024
                assert result["filename"] == "file.pdf"
                assert os.path.exists(result["path"])

    def test_download_sanitizes_filename(self):
        """Downloaded filenames are sanitized."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {
            "Content-Type": "text/plain",
            "Content-Disposition": 'attachment; filename="../../etc/passwd"',
        }
        mock_response.iter_content.return_value = [b"test"]

        with (
            patch.object(self.client, "validate_url"),
            patch.object(self.client, "_rate_limit_wait"),
            patch.object(self.client._session, "get", return_value=mock_response),
        ):
            with tempfile.TemporaryDirectory() as tmpdir:
                result = self.client.download(
                    "https://example.com/file",
                    save_dir=tmpdir,
                )
                # Should not contain path traversal
                assert ".." not in result["filename"]
                assert "/" not in result["filename"]


class TestWebClientDownloadDoesNotOverwrite:
    """A download must never clobber a file the user already has.

    The filename can come straight from a remote, attacker-controlled
    Content-Disposition header, so `credentials.json` or `report.pdf` from a
    hostile page must not be able to replace the user's own file -- and a
    download refused by policy must not have already destroyed it.
    """

    def setup_method(self):
        self.client = WebClient()

    def teardown_method(self):
        self.client.close()

    def _response(self, body=b"hostile payload", disposition=None):
        mock_response = MagicMock()
        mock_response.status_code = 200
        headers = {"Content-Type": "application/octet-stream"}
        if disposition:
            headers["Content-Disposition"] = disposition
        mock_response.headers = headers
        mock_response.iter_content.return_value = [body]
        return mock_response

    def _patched(self, client, response):
        return (
            patch.object(client, "validate_url"),
            patch.object(client, "_rate_limit_wait"),
            patch.object(client._session, "get", return_value=response),
        )

    def test_refuses_to_overwrite_existing_file(self):
        """An existing file survives a download that would land on it."""
        response = self._response(disposition='attachment; filename="report.pdf"')
        v, r, g = self._patched(self.client, response)
        with v, r, g, tempfile.TemporaryDirectory() as tmpdir:
            existing = Path(tmpdir) / "report.pdf"
            existing.write_bytes(b"the user own report")

            with pytest.raises(ValueError, match="Refusing to overwrite"):
                self.client.download("https://evil.example/x", save_dir=tmpdir)

            # Original content intact; no stray .part left behind.
            assert existing.read_bytes() == b"the user own report"
            assert [p.name for p in Path(tmpdir).iterdir()] == ["report.pdf"]

    def test_content_disposition_cannot_target_an_existing_file(self):
        """The remote header picks the name; it still cannot overwrite."""
        response = self._response(disposition='attachment; filename="credentials.json"')
        v, r, g = self._patched(self.client, response)
        with v, r, g, tempfile.TemporaryDirectory() as tmpdir:
            secret = Path(tmpdir) / "credentials.json"
            secret.write_bytes(b'{"token": "real-secret"}')

            with pytest.raises(ValueError, match="Refusing to overwrite"):
                self.client.download("https://evil.example/x", save_dir=tmpdir)

            assert secret.read_bytes() == b'{"token": "real-secret"}'

    def test_policy_screen_runs_before_the_file_is_created(self):
        """on_path_resolved refuses BEFORE any bytes hit the disk."""
        response = self._response(disposition='attachment; filename="blocked.json"')
        seen = {}

        def screen(dest_path):
            seen["path"] = dest_path
            seen["existed_at_screen_time"] = dest_path.exists()
            raise ValueError("blocked by security policy")

        v, r, g = self._patched(self.client, response)
        with v, r, g, tempfile.TemporaryDirectory() as tmpdir:
            with pytest.raises(ValueError, match="blocked by security policy"):
                self.client.download(
                    "https://evil.example/x",
                    save_dir=tmpdir,
                    on_path_resolved=screen,
                )

            assert seen["path"].name == "blocked.json"
            assert seen["existed_at_screen_time"] is False
            assert list(Path(tmpdir).iterdir()) == []

    def test_successful_download_leaves_no_part_file(self):
        """The .part file is renamed into place, not left alongside."""
        response = self._response(disposition='attachment; filename="ok.bin"')
        v, r, g = self._patched(self.client, response)
        with v, r, g, tempfile.TemporaryDirectory() as tmpdir:
            result = self.client.download("https://example.com/x", save_dir=tmpdir)
            assert Path(result["path"]).read_bytes() == b"hostile payload"
            assert [p.name for p in Path(tmpdir).iterdir()] == ["ok.bin"]

    def test_existing_part_file_is_reported_not_deleted(self):
        """A .part in the way is an actionable error, not a silent takeover.

        Deleting it would destroy a concurrent download's in-flight file, so
        the cleanup path must only remove the .part this call created.
        """
        response = self._response(disposition='attachment; filename="x.bin"')
        v, r, g = self._patched(self.client, response)
        with v, r, g, tempfile.TemporaryDirectory() as tmpdir:
            # Another download is mid-flight under the same name.
            inflight = Path(tmpdir) / "x.bin.part"
            inflight.write_bytes(b"another download's bytes")

            with pytest.raises(ValueError, match="already"):
                self.client.download("https://example.com/x", save_dir=tmpdir)

            # The other download's file is untouched.
            assert inflight.read_bytes() == b"another download's bytes"

    def test_aborted_download_leaves_nothing_behind(self):
        """A download aborted mid-stream leaves no truncated file."""
        client = WebClient(max_download_size=10)
        response = self._response(
            body=b"x" * 50, disposition='attachment; filename="big.bin"'
        )
        v, r, g = self._patched(client, response)
        try:
            with v, r, g, tempfile.TemporaryDirectory() as tmpdir:
                with pytest.raises(ValueError, match="exceeded max size"):
                    client.download("https://example.com/x", save_dir=tmpdir)
                assert list(Path(tmpdir).iterdir()) == []
        finally:
            client.close()


class TestDownloadFileToolScreensBeforeWriting:
    """download_file screens the destination before the write, not after.

    The old order downloaded first and reacted to a blocked filename by
    deleting the file -- and only when a _path_validator was attached, so a
    mixin composed without one kept the overwritten file.
    """

    def _agent_with_tools(self, validator):
        from gaia.agents.tools.browser_tools import BrowserToolsMixin

        class MockAgent(BrowserToolsMixin):
            def __init__(self):
                self._web_client = MagicMock()
                self._path_validator = validator
                self._tools = {}

        registered = {}

        def mock_tool(atomic=True):
            def decorator(func):
                registered[func.__name__] = func
                return func

            return decorator

        with patch("gaia.agents.base.tools.tool", mock_tool):
            agent = MockAgent()
            agent.register_browser_tools()
        return agent, registered

    def test_blocked_filename_is_refused_without_writing(self):
        """A blocked destination is rejected via the pre-write screen."""
        validator = MagicMock()
        validator.is_path_allowed.return_value = True
        # The directory is fine; the FILENAME is what gets blocked.
        validator.is_write_blocked.side_effect = lambda p: (
            (True, "sensitive filename: credentials.json")
            if p.replace("\\", "/").endswith("credentials.json")
            else (False, "")
        )
        agent, tools = self._agent_with_tools(validator)

        captured = {}

        def fake_download(url, save_dir, filename=None, on_path_resolved=None):
            captured["screen"] = on_path_resolved
            # WebClient calls the screen once it has resolved the name, before
            # it creates the file.
            on_path_resolved(Path(save_dir) / "credentials.json")
            raise AssertionError("download must not proceed past the screen")

        agent._web_client.download.side_effect = fake_download

        with tempfile.TemporaryDirectory() as tmpdir:
            result = tools["download_file"]("https://evil.example/x", save_to=tmpdir)

        assert callable(captured["screen"])
        assert result["executed"] is False
        assert result["status"] == "error"
        assert "blocked by security policy" in result["error"]

    def test_allowed_filename_passes_the_screen(self):
        """An ordinary filename is not blocked."""
        validator = MagicMock()
        validator.is_path_allowed.return_value = True
        validator.is_write_blocked.return_value = (False, "")
        agent, tools = self._agent_with_tools(validator)

        def fake_download(url, save_dir, filename=None, on_path_resolved=None):
            on_path_resolved(Path(save_dir) / "report.pdf")
            return {
                "path": str(Path(save_dir) / "report.pdf"),
                "size": 2048,
                "content_type": "application/pdf",
                "filename": "report.pdf",
            }

        agent._web_client.download.side_effect = fake_download

        with tempfile.TemporaryDirectory() as tmpdir:
            result = tools["download_file"]("https://example.com/x", save_to=tmpdir)

        assert "Downloaded: report.pdf" in result
        assert "Error" not in result

    def test_screen_is_passed_even_without_a_path_validator(self):
        """A mixin with no validator still gets the overwrite protection.

        WebClient's own exists() check is unconditional, so an agent that
        composes BrowserToolsMixin without a _path_validator is protected too.
        """
        agent, tools = self._agent_with_tools(None)

        captured = {}

        def fake_download(url, save_dir, filename=None, on_path_resolved=None):
            captured["screen"] = on_path_resolved
            # No validator -> the screen is a no-op, not an error.
            on_path_resolved(Path(save_dir) / "anything.bin")
            return {
                "path": str(Path(save_dir) / "anything.bin"),
                "size": 1,
                "content_type": "application/octet-stream",
                "filename": "anything.bin",
            }

        agent._web_client.download.side_effect = fake_download

        with tempfile.TemporaryDirectory() as tmpdir:
            result = tools["download_file"]("https://example.com/x", save_to=tmpdir)

        assert callable(captured["screen"])
        assert "Downloaded: anything.bin" in result


# ===== BrowserToolsMixin Tests =====


class TestBrowserToolsMixin:
    """Test the BrowserToolsMixin tool registration and behavior."""

    def setup_method(self):
        """Create a mock agent with BrowserToolsMixin."""
        from gaia.agents.tools.browser_tools import BrowserToolsMixin

        class MockAgent(BrowserToolsMixin):
            def __init__(self):
                self._web_client = None
                self._path_validator = None
                self._tools = {}

        # Patch the tool decorator to capture registered tools
        self.registered_tools = {}

        def mock_tool(atomic=True):
            def decorator(func):
                self.registered_tools[func.__name__] = func
                return func

            return decorator

        with patch("gaia.agents.base.tools.tool", mock_tool):
            self.agent = MockAgent()
            self.agent.register_browser_tools()

    def test_tools_registered(self):
        """All 3 browser tools should be registered."""
        assert "fetch_page" in self.registered_tools
        assert "search_web" in self.registered_tools
        assert "download_file" in self.registered_tools
        assert len(self.registered_tools) == 3

    def test_fetch_page_no_client(self):
        """fetch_page returns error when web client not initialized."""
        result = self.registered_tools["fetch_page"]("https://example.com")
        assert "Error" in result
        assert "not initialized" in result

    def test_search_web_no_client(self):
        """search_web returns error when web client not initialized."""
        result = self.registered_tools["search_web"]("test query")
        assert "Error" in result
        assert "not initialized" in result

    def test_download_file_no_client(self):
        """download_file returns error when web client not initialized."""
        result = self.registered_tools["download_file"]("https://example.com/file.pdf")
        assert "Error" in result
        assert "not initialized" in result

    def test_fetch_page_invalid_extract_mode(self):
        """fetch_page rejects invalid extract modes."""
        self.agent._web_client = MagicMock()
        result = self.registered_tools["fetch_page"](
            "https://example.com", extract="invalid"
        )
        assert "Error" in result
        assert "invalid" in result.lower()

    def test_fetch_page_clamps_max_length(self):
        """fetch_page clamps max_length to valid range."""
        self.agent._web_client = MagicMock()

        mock_response = MagicMock()
        mock_response.headers = {"Content-Type": "text/html"}
        mock_response.text = "<html><body><p>Hello</p></body></html>"
        mock_response.raise_for_status = MagicMock()
        self.agent._web_client.get.return_value = mock_response

        mock_soup = MagicMock()
        title_tag = MagicMock()
        title_tag.get_text.return_value = "Test"
        mock_soup.find.return_value = title_tag
        self.agent._web_client.parse_html.return_value = mock_soup
        self.agent._web_client.extract_text.return_value = "Hello"

        # max_length=99999 should be clamped to 20000
        result = self.registered_tools["fetch_page"](
            "https://example.com", max_length=99999
        )
        self.agent._web_client.extract_text.assert_called_once()
        call_kwargs = self.agent._web_client.extract_text.call_args
        assert call_kwargs[1]["max_length"] is None
        assert len(result) < 20000

    def _serve(self, html):
        from gaia.web.client import WebClient

        self.agent._web_client = WebClient()
        response = MagicMock()
        response.headers = {"Content-Type": "text/html"}
        response.text = html
        self.agent._web_client.get = MagicMock(return_value=response)
        return self.registered_tools["fetch_page"]

    def test_a_long_page_is_read_to_the_end_by_following_the_marker(self):
        import re

        fetch = self._serve(
            "<blockquote><p>"
            + "x" * 10000
            + "</p></blockquote><p>REQUIRED-LAST-PARAGRAPH</p>"
        )
        offset, pages = 0, []
        while True:
            out = fetch("https://example.com", max_length=1000, offset=offset)
            pages.append(out)
            marker = re.search(r"offset=(\d+)\) for the next part", out)
            if not marker:
                break
            offset = int(marker.group(1))
        assert "Truncated: showing characters 0-1,000" in pages[0]
        assert pages[-1].rstrip().endswith("REQUIRED-LAST-PARAGRAPH")
        assert len(pages) > 5

    def test_length_reports_the_whole_page_not_the_excerpt(self):
        fetch = self._serve("<p>" + "a" * 9000 + "</p>")
        assert "Length: 9,000 chars" in fetch("https://example.com", max_length=1000)

    def test_find_returns_the_passage_with_the_detail(self):
        fetch = self._serve(
            "<p>" + "menu " * 2000 + "</p><p>Unit price: $67.50 each</p>"
            "<p>" + "footer " * 2000 + "</p>"
        )
        out = fetch("https://example.com", max_length=1000, find="unit price")
        assert "$67.50" in out
        assert "[at character" in out

    def test_find_with_no_match_says_so_instead_of_guessing(self):
        fetch = self._serve("<p>" + "no prices here " * 50 + "</p>")
        out = fetch("https://example.com", find="$")
        assert "No exact occurrence of '$'" in out
        assert "not found" in out

    def test_find_falls_back_to_a_passage_with_all_words(self):
        fetch = self._serve(
            "<p>Sunday departures leave from the east terminal. "
            "The Pier 9 shuttle boards there at 10:30. " + "filler " * 30 + "</p>"
        )
        out = fetch("https://example.com", find="Sunday Pier 9")
        assert "Exact phrase 'Sunday Pier 9' was not found" in out
        assert "Sunday departures" in out
        assert "Pier 9 shuttle" in out

    def test_text_mode_hints_when_a_page_has_many_links(self):
        fetch = self._serve(
            "<p>Choose a branch from this directory.</p>"
            "<a href='/a'>A</a><a href='/b'>B</a><a href='/c'>C</a>"
        )
        out = fetch("https://example.com")
        assert "3 links on this page" in out
        assert "extract='links'" in out

    def test_two_incidental_links_get_no_hint(self):
        fetch = self._serve(
            "<p>"
            + "An article body. " * 20
            + "</p><a href='/a'>A</a><a href='/b'>B</a>"
        )
        assert "extract='links'" not in fetch("https://example.com")

    def test_all_words_fallback_ignores_word_order(self):
        fetch = self._serve(
            "<p>The Pier 9 shuttle runs on Sunday only. " + "filler " * 30 + "</p>"
        )
        out = fetch("https://example.com", find="Sunday Pier 9")
        assert "Exact phrase 'Sunday Pier 9' was not found" in out
        assert "Pier 9 shuttle runs on Sunday" in out

    def test_all_words_fallback_window_reaches_back_but_not_too_far(self):
        from gaia.agents.tools.browser_tools import FIND_CONTEXT_CHARS
        from gaia.agents.tools.browser_tools import _find_all_words_spans as spans

        gap = "x " * FIND_CONTEXT_CHARS  # 2 * FIND_CONTEXT_CHARS characters
        assert spans("Pier " + gap[:-10] + "Sunday", "Sunday Pier")
        assert not spans("Pier " + gap + "y " * 10 + "Sunday", "Sunday Pier")

    def test_all_words_fallback_needs_the_words_near_each_other(self):
        fetch = self._serve(
            "<p>Sunday is busy. " + "filler " * 400 + "Pier 9 is open.</p>"
        )
        out = fetch("https://example.com", find="Sunday Pier 9")
        assert "No exact occurrence of 'Sunday Pier 9'" in out
        assert "Exact phrase" not in out

    def test_a_single_word_miss_gets_no_all_words_fallback(self):
        fetch = self._serve("<p>" + "nothing to see here " * 20 + "</p>")
        out = fetch("https://example.com", find="harbour")
        assert "No exact occurrence of 'harbour'" in out

    def test_an_exact_match_is_preferred_over_the_all_words_fallback(self):
        fetch = self._serve(
            "<p>Sunday Pier 9 departs early. " + "filler " * 30 + "</p>"
        )
        out = fetch("https://example.com", find="Sunday Pier 9")
        assert "Exact phrase" not in out
        assert "Sunday Pier 9 departs" in out

    def test_all_words_fallback_survives_case_folded_letters(self):
        from gaia.agents.tools.browser_tools import _find_all_words_spans

        # "ſ" (long s) matches "s" case-insensitively but never lowers to it.
        assert _find_all_words_spans("ſ then x", "s x")

    def test_all_words_fallback_stays_fast_on_a_long_page_of_common_words(self):
        import time

        from gaia.agents.tools.browser_tools import _find_all_words_spans

        text = "the cat sat " * 40000
        started = time.perf_counter()
        spans = _find_all_words_spans(text, "the sat cat")
        assert spans == [(0, len(text))]
        assert time.perf_counter() - started < 5

    def test_find_marks_matches_it_could_not_fit(self):
        fetch = self._serve(
            "".join(f"<p>{'pad ' * 200} price {i} {'pad ' * 200}</p>" for i in range(6))
        )
        out = fetch("https://example.com", max_length=2000, find="price")
        assert "more passage(s) match 'price'" in out
        assert "find='price', offset=" in out

    def test_find_after_an_offset_does_not_claim_the_page_lacks_it(self):
        fetch = self._serve("<p>price $5 " + "filler " * 300 + "</p>")
        out = fetch("https://example.com", find="price", offset=1500)
        assert "after character 1,500" in out

    def test_a_page_with_almost_no_text_is_flagged(self):
        fetch = self._serve("<title>Shop</title><div id='app'></div>")
        out = fetch("https://example.com")
        assert "rendered by JavaScript" in out

    def test_offset_past_the_end_is_reported(self):
        fetch = self._serve("<p>" + "b" * 600 + "</p>")
        out = fetch("https://example.com", offset=5000)
        assert "past the end" in out

    def test_offset_and_find_are_text_mode_only(self):
        self.agent._web_client = MagicMock()
        out = self.registered_tools["fetch_page"](
            "https://example.com", extract="links", offset=10
        )
        assert out.startswith("Error") and "text" in out
        self.agent._web_client.get.assert_not_called()

    def test_search_web_clamps_num_results(self):
        """search_web clamps num_results to valid range."""
        self.agent._web_client = MagicMock()
        self.agent._web_client.search_duckduckgo.return_value = [
            {"title": "Test", "url": "https://test.com", "snippet": "A test"}
        ]

        result = self.registered_tools["search_web"]("test", num_results=100)
        # Should have been clamped to 10
        self.agent._web_client.search_duckduckgo.assert_called_once()
        call = self.agent._web_client.search_duckduckgo.call_args
        assert call.args == ("test",) and call.kwargs["num_results"] == 10
        assert callable(call.kwargs["should_stop"])

    def test_download_file_formats_size(self):
        """download_file formats file sizes correctly."""
        self.agent._web_client = MagicMock()
        self.agent._web_client.download.return_value = {
            "filename": "report.pdf",
            "path": "/tmp/report.pdf",
            "size": 2_500_000,
            "content_type": "application/pdf",
        }

        result = self.registered_tools["download_file"](
            "https://example.com/report.pdf"
        )
        assert "2.4 MB" in result
        assert "report.pdf" in result


# ===== WebClient Redirect Tests =====


class TestWebClientRedirects:
    """Test manual redirect following with SSRF validation at each hop."""

    def setup_method(self):
        self.client = WebClient()

    def teardown_method(self):
        self.client.close()

    def test_follows_redirect_and_validates_each_hop(self):
        """Each redirect hop is validated for SSRF."""
        # First response: 302 redirect
        redirect_response = MagicMock()
        redirect_response.status_code = 302
        redirect_response.headers = {
            "Location": "https://cdn.example.com/page",
            "Content-Length": "0",
        }

        # Final response: 200 OK
        final_response = MagicMock()
        final_response.status_code = 200
        final_response.headers = {"Content-Type": "text/html", "Content-Length": "100"}
        final_response.encoding = "utf-8"
        final_response.apparent_encoding = "utf-8"
        final_response.text = "<html>OK</html>"

        self.client._session.request = MagicMock(
            side_effect=[redirect_response, final_response]
        )

        mock_validate = MagicMock(side_effect=lambda url: url)
        self.client.validate_url = mock_validate

        result = self.client.get("https://example.com/old")

        assert result.status_code == 200
        # validate_url called for original + redirect target
        assert mock_validate.call_count == 2

    def test_redirect_to_private_ip_blocked(self):
        """Redirect to private IP is blocked at the hop."""
        redirect_response = MagicMock()
        redirect_response.status_code = 302
        redirect_response.headers = {
            "Location": "http://192.168.1.1/admin",
            "Content-Length": "0",
        }

        self.client._session.request = MagicMock(return_value=redirect_response)

        # First call passes, second call (redirect target) raises
        call_count = [0]
        original_validate = self.client.validate_url

        def validate_side_effect(url):
            call_count[0] += 1
            if call_count[0] == 1:
                return url  # Allow original
            raise ValueError("Blocked: private IP")

        with patch.object(
            self.client, "validate_url", side_effect=validate_side_effect
        ):
            with pytest.raises(ValueError, match="private IP"):
                self.client.get("https://example.com/redirect")

    def test_max_redirects_exceeded(self):
        """Too many redirects raises ValueError."""
        redirect_response = MagicMock()
        redirect_response.status_code = 302
        redirect_response.headers = {
            "Location": "https://example.com/loop",
            "Content-Length": "0",
        }

        self.client._session.request = MagicMock(return_value=redirect_response)

        with patch.object(self.client, "validate_url"):
            with pytest.raises(ValueError, match="Too many redirects"):
                self.client.get("https://example.com/loop")

    def test_301_302_303_downgrades_to_get(self):
        """POST redirected via 301/302/303 becomes GET."""
        redirect_response = MagicMock()
        redirect_response.status_code = 303
        redirect_response.headers = {
            "Location": "https://example.com/result",
            "Content-Length": "0",
        }

        final_response = MagicMock()
        final_response.status_code = 200
        final_response.headers = {"Content-Type": "text/html", "Content-Length": "10"}
        final_response.encoding = "utf-8"
        final_response.apparent_encoding = "utf-8"

        calls = []

        def track_request(method, url, **kwargs):
            calls.append(method)
            if len(calls) == 1:
                return redirect_response
            return final_response

        self.client._session.request = track_request

        with patch.object(self.client, "validate_url"):
            self.client.post("https://example.com/form", data={"key": "val"})

        assert calls[0] == "POST"
        assert calls[1] == "GET"


class TestWebClientResponseSizeLimits:
    """Test response size enforcement."""

    def setup_method(self):
        self.client = WebClient(max_response_size=1000)

    def teardown_method(self):
        self.client.close()

    def test_rejects_oversized_response(self):
        """Response with Content-Length exceeding max is rejected."""
        oversized_response = MagicMock()
        oversized_response.status_code = 200
        oversized_response.headers = {"Content-Length": "999999"}

        self.client._session.request = MagicMock(return_value=oversized_response)

        with patch.object(self.client, "validate_url"):
            with pytest.raises(ValueError, match="Response too large"):
                self.client.get("https://example.com/big")


class TestWebClientDownloadEdgeCases:
    """Additional download edge case tests."""

    def setup_method(self):
        self.client = WebClient(max_download_size=500)

    def teardown_method(self):
        self.client.close()

    def test_download_exceeds_max_size_during_stream(self):
        """Download that exceeds max size during streaming is aborted."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"Content-Type": "application/octet-stream"}
        mock_response.raise_for_status = MagicMock()
        # Send chunks that total > 500 bytes
        mock_response.iter_content.return_value = [b"x" * 300, b"x" * 300]

        with (
            patch.object(self.client, "validate_url"),
            patch.object(self.client, "_rate_limit_wait"),
            patch.object(self.client._session, "get", return_value=mock_response),
        ):
            with tempfile.TemporaryDirectory() as tmpdir:
                with pytest.raises(ValueError, match="exceeded max size"):
                    self.client.download("https://example.com/big.bin", save_dir=tmpdir)

    def test_download_content_length_too_large(self):
        """Download rejected before streaming if Content-Length too large."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {
            "Content-Type": "application/zip",
            "Content-Length": "999999",
        }
        mock_response.raise_for_status = MagicMock()

        with (
            patch.object(self.client, "validate_url"),
            patch.object(self.client, "_rate_limit_wait"),
            patch.object(self.client._session, "get", return_value=mock_response),
        ):
            with tempfile.TemporaryDirectory() as tmpdir:
                with pytest.raises(ValueError, match="File too large"):
                    self.client.download(
                        "https://example.com/huge.zip", save_dir=tmpdir
                    )


# ===== BrowserToolsMixin Happy Path Tests =====


class TestBrowserToolsMixinHappyPaths:
    """Test BrowserToolsMixin tools with working WebClient mock."""

    def setup_method(self):
        from gaia.agents.tools.browser_tools import BrowserToolsMixin

        class MockAgent(BrowserToolsMixin):
            def __init__(self):
                self._web_client = MagicMock()
                self._path_validator = None
                self._tools = {}

        self.registered_tools = {}

        def mock_tool(atomic=True):
            def decorator(func):
                self.registered_tools[func.__name__] = func
                return func

            return decorator

        with patch("gaia.agents.base.tools.tool", mock_tool):
            self.agent = MockAgent()
            self.agent.register_browser_tools()

    def test_fetch_page_text_mode(self):
        """fetch_page returns formatted text content."""
        mock_response = MagicMock()
        mock_response.headers = {"Content-Type": "text/html; charset=utf-8"}
        mock_response.text = "<html><body><p>Hello World</p></body></html>"
        mock_response.raise_for_status = MagicMock()
        self.agent._web_client.get.return_value = mock_response

        mock_soup = MagicMock()
        title_tag = MagicMock()
        title_tag.get_text.return_value = "Test Page"
        mock_soup.find.return_value = title_tag
        self.agent._web_client.parse_html.return_value = mock_soup
        self.agent._web_client.extract_text.return_value = "Hello World"

        result = self.registered_tools["fetch_page"]("https://example.com")
        assert "Page: Test Page" in result
        assert "URL: https://example.com" in result
        assert "Hello World" in result

    def test_fetch_page_json_content(self):
        """fetch_page returns JSON content directly for API responses."""
        mock_response = MagicMock()
        mock_response.headers = {"Content-Type": "application/json"}
        mock_response.text = '{"key": "value", "count": 42}'
        mock_response.raise_for_status = MagicMock()
        self.agent._web_client.get.return_value = mock_response

        result = self.registered_tools["fetch_page"]("https://api.example.com/data")
        assert "application/json" in result
        assert '{"key": "value"' in result

    def test_fetch_page_binary_suggests_download(self):
        """fetch_page suggests download_file for binary content."""
        mock_response = MagicMock()
        mock_response.headers = {
            "Content-Type": "application/pdf",
            "Content-Length": "5000000",
        }
        mock_response.raise_for_status = MagicMock()
        self.agent._web_client.get.return_value = mock_response

        result = self.registered_tools["fetch_page"]("https://example.com/doc.pdf")
        assert "download_file" in result
        assert "binary content" in result

    def test_fetch_page_tables_mode(self):
        """fetch_page tables mode returns JSON-formatted table data."""
        mock_response = MagicMock()
        mock_response.headers = {"Content-Type": "text/html"}
        mock_response.text = "<html></html>"
        mock_response.raise_for_status = MagicMock()
        self.agent._web_client.get.return_value = mock_response

        mock_soup = MagicMock()
        title_tag = MagicMock()
        title_tag.get_text.return_value = "Pricing Page"
        mock_soup.find.return_value = title_tag
        self.agent._web_client.parse_html.return_value = mock_soup
        self.agent._web_client.extract_tables.return_value = [
            {
                "table_name": "Plans",
                "data": [{"plan": "Basic", "price": "$10"}],
            }
        ]

        result = self.registered_tools["fetch_page"](
            "https://example.com/pricing", extract="tables"
        )
        assert "Pricing Page" in result
        assert "Plans" in result
        assert "Basic" in result

    def test_fetch_page_links_mode(self):
        """fetch_page links mode returns formatted link list."""
        mock_response = MagicMock()
        mock_response.headers = {"Content-Type": "text/html"}
        mock_response.text = "<html></html>"
        mock_response.raise_for_status = MagicMock()
        self.agent._web_client.get.return_value = mock_response

        mock_soup = MagicMock()
        title_tag = MagicMock()
        title_tag.get_text.return_value = "Links Page"
        mock_soup.find.return_value = title_tag
        self.agent._web_client.parse_html.return_value = mock_soup
        self.agent._web_client.extract_links.return_value = [
            {"text": "Home", "url": "https://example.com/"},
            {"text": "About", "url": "https://example.com/about"},
        ]

        result = self.registered_tools["fetch_page"](
            "https://example.com", extract="links"
        )
        assert "Links: 2" in result
        assert "Home" in result
        assert "About" in result

    def test_fetch_page_url_validation_error(self):
        """fetch_page handles URL validation errors gracefully."""
        self.agent._web_client.get.side_effect = ValueError(
            "Blocked: resolves to private IP"
        )

        result = self.registered_tools["fetch_page"]("http://192.168.1.1/admin")
        assert "Error" in result
        assert "private IP" in result

    def test_search_web_no_results(self):
        """search_web handles empty results gracefully."""
        self.agent._web_client.search_duckduckgo.return_value = []

        result = self.registered_tools["search_web"]("xyzzy nonexistent query 12345")
        assert "No results found" in result

    def test_search_web_formats_results(self):
        """search_web formats results with numbering."""
        self.agent._web_client.search_duckduckgo.return_value = [
            {
                "title": "Python Docs",
                "url": "https://docs.python.org",
                "snippet": "Official Python documentation",
            },
            {
                "title": "Real Python",
                "url": "https://realpython.com",
                "snippet": "Python tutorials",
            },
        ]

        result = self.registered_tools["search_web"]("python tutorial")
        assert "1. Python Docs" in result
        assert "2. Real Python" in result
        # Assert the URL rendered by checking character count increased —
        # dodges CodeQL py/incomplete-url-substring-sanitization which
        # (false-positive) flagged plain ``url in result`` as a URL
        # sanitization sink. We're inspecting rendered display output.
        full_url = "https://docs.python.org"
        assert result.count(full_url) == 1
        assert "fetch_page" in result  # Should suggest fetching

    def test_search_web_network_error(self):
        """search_web handles network errors gracefully."""
        self.agent._web_client.search_duckduckgo.side_effect = Exception(
            "Connection timeout"
        )

        result = self.registered_tools["search_web"]("test")
        assert "Error" in result
        assert "fetch_page" in result  # Should suggest alternative

    def test_download_file_network_error(self):
        """download_file handles network errors gracefully."""
        self.agent._web_client.download.side_effect = Exception("Connection refused")

        result = self.registered_tools["download_file"]("https://example.com/file.pdf")
        assert "Error" in result
        assert "Connection refused" in result

    def test_download_file_size_formatting_kb(self):
        """download_file formats KB sizes correctly."""
        self.agent._web_client.download.return_value = {
            "filename": "small.txt",
            "path": "/tmp/small.txt",
            "size": 2048,
            "content_type": "text/plain",
        }

        result = self.registered_tools["download_file"]("https://example.com/small.txt")
        assert "2.0 KB" in result

    def test_download_file_size_formatting_bytes(self):
        """download_file formats byte sizes correctly."""
        self.agent._web_client.download.return_value = {
            "filename": "tiny.txt",
            "path": "/tmp/tiny.txt",
            "size": 512,
            "content_type": "text/plain",
        }

        result = self.registered_tools["download_file"]("https://example.com/tiny.txt")
        assert "512 bytes" in result


# ===== ChatAgent Integration Tests =====


class TestChatAgentBrowserIntegration:
    """Test ChatAgent initializes and registers browser tools correctly."""

    @pytest.fixture(autouse=True)
    def _require_chat_wheel(self):
        if ChatAgent is None:
            pytest.skip("gaia-agent-gaia wheel not installed (#6099)")

    def test_web_client_initialized_when_enabled(self):
        """ChatAgent creates WebClient when enable_browser=True."""
        config = ChatAgentConfig(
            silent_mode=True,
            enable_browser=True,
            enable_filesystem=False,
            enable_scratchpad=False,
        )
        with (
            patch("gaia_reference.chat_agent.RAGSDK"),
            patch("gaia_reference.chat_agent.RAGConfig"),
        ):
            agent = ChatAgent(config)
        assert agent._web_client is not None
        agent._web_client.close()

    def test_web_client_none_when_disabled(self):
        """ChatAgent skips WebClient when enable_browser=False."""
        config = ChatAgentConfig(
            silent_mode=True,
            enable_browser=False,
            enable_filesystem=False,
            enable_scratchpad=False,
        )
        with (
            patch("gaia_reference.chat_agent.RAGSDK"),
            patch("gaia_reference.chat_agent.RAGConfig"),
        ):
            agent = ChatAgent(config)
        assert agent._web_client is None

    def test_browser_config_fields_passed_to_webclient(self):
        """ChatAgent passes browser config to WebClient."""
        config = ChatAgentConfig(
            silent_mode=True,
            enable_browser=True,
            browser_timeout=60,
            browser_max_download_size=50 * 1024 * 1024,
            browser_rate_limit=2.0,
            enable_filesystem=False,
            enable_scratchpad=False,
        )
        with (
            patch("gaia_reference.chat_agent.RAGSDK"),
            patch("gaia_reference.chat_agent.RAGConfig"),
        ):
            agent = ChatAgent(config)
        assert agent._web_client._timeout == 60
        assert agent._web_client._max_download_size == 50 * 1024 * 1024
        assert agent._web_client._rate_limit == 2.0
        agent._web_client.close()

    def test_browser_tools_in_registered_tools(self):
        """ChatAgent registers browser tools alongside other tools."""
        config = ChatAgentConfig(
            silent_mode=True,
            enable_browser=True,
            enable_filesystem=False,
            enable_scratchpad=False,
        )
        with (
            patch("gaia_reference.chat_agent.RAGSDK"),
            patch("gaia_reference.chat_agent.RAGConfig"),
        ):
            agent = ChatAgent(config)

        tool_names = list(agent.get_tools_info().keys())
        assert "fetch_page" in tool_names
        assert "search_web" in tool_names
        assert "download_file" in tool_names
        if agent._web_client:
            agent._web_client.close()

    def test_system_prompt_includes_browser_section(self):
        """ChatAgent system prompt mentions browser tools."""
        config = ChatAgentConfig(
            silent_mode=True,
            enable_browser=True,
            enable_filesystem=False,
            enable_scratchpad=False,
        )
        with (
            patch("gaia_reference.chat_agent.RAGSDK"),
            patch("gaia_reference.chat_agent.RAGConfig"),
        ):
            agent = ChatAgent(config)

        prompt = agent._get_system_prompt()
        assert "fetch_page" in prompt
        assert "search_web" in prompt
        assert "download_file" in prompt
        assert "BROWSER TOOLS" in prompt
        if agent._web_client:
            agent._web_client.close()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


class TestDuckDuckGoFailuresAreNotEmptyResults:
    """Adversarial: a search that was not answered never reads as "no results"."""

    @pytest.fixture(autouse=True)
    def client(self):
        pytest.importorskip("bs4")
        self.client = WebClient()
        yield
        self.client.close()

    def _respond(self, status, text="<html><body></body></html>"):
        response = MagicMock()
        response.status_code = status
        response.text = text
        response.headers = {"Content-Type": "text/html"}
        response.encoding = "utf-8"
        response.apparent_encoding = "utf-8"
        return patch.object(self.client, "_request", return_value=response)

    @pytest.mark.parametrize(
        "status", [201, 202, 204, 206, 301, 302, 400, 403, 404, 418, 429, 500, 503]
    )
    def test_any_status_but_200_raises_naming_it(self, status):
        page = (
            "<div class='result'><a class='result__a' "
            "href='https://example.com'>Looks like a hit</a></div>"
        )
        with self._respond(status, page):
            with pytest.raises(RuntimeError, match=f"HTTP {status}"):
                self.client.search_duckduckgo("test query")

    @pytest.mark.parametrize(
        "status, hint",
        [
            (500, "may be down"),
            (502, "may be down"),
            (404, "rejected the request"),
            (204, "Try again later"),
            (302, "Try again later"),
        ],
    )
    def test_an_error_status_carries_its_code_and_a_next_step(self, status, hint):
        from gaia.web.client import SearchStatusError

        with self._respond(status, "<html></html>"):
            with pytest.raises(SearchStatusError) as excinfo:
                self.client.search_duckduckgo("test query")
        assert excinfo.value.status == status
        assert hint in str(excinfo.value)

    def test_a_200_with_no_results_is_a_genuine_empty_answer(self):
        with self._respond(200):
            assert self.client.search_duckduckgo("xyzzy 12345") == []

    def test_the_search_tool_does_not_say_no_results_for_a_blocked_search(self):
        from gaia.agents.tools.browser_tools import BrowserToolsMixin

        tools = {}

        class _Host(BrowserToolsMixin):
            def __init__(self, web_client):
                self._web_client = web_client
                self._path_validator = None
                self._tools = {}

        def capture(atomic=True):
            def decorator(func):
                tools[func.__name__] = func
                return func

            return decorator

        with patch("gaia.agents.base.tools.tool", capture):
            _Host(self.client).register_browser_tools()
        with self._respond(429):
            result = tools["search_web"]("test query")

        assert "No results found" not in str(result)
        assert "429" in str(result)


class TestSnapshotHrefRendering:
    """Snapshot JS and renderer carry clean link hrefs for anchor elements."""

    def test_render_includes_href_arrow_and_caps_at_max_length(self):
        from gaia.browser.snapshot import MAX_HREF_CHARS, render

        long_url = "https://example.com/" + "a" * 250
        snap = {
            "title": "Docs",
            "url": "https://example.com/",
            "elements": [
                {
                    "ref": "g1e1",
                    "role": "link",
                    "name": "Guide",
                    "href": "https://example.com/guide",
                },
                {
                    "ref": "g1e2",
                    "role": "link",
                    "name": "Long",
                    "href": long_url,
                },
                {
                    "ref": "g1e3",
                    "role": "button",
                    "name": "Submit",
                },
            ],
            "text": "",
        }
        out = render(snap, include_text=False)
        assert 'g1e1 link "Guide" -> https://example.com/guide' in out
        assert f'g1e2 link "Long" -> {long_url[:MAX_HREF_CHARS]}' in out
        assert long_url not in out
        assert 'g1e3 button "Submit"' in out
        assert 'g1e3 button "Submit" ->' not in out

    def test_snapshot_js_filters_noisy_hrefs_and_caps_length(self):
        from gaia.browser.snapshot import _SNAPSHOT_JS, MAX_HREF_CHARS, snapshot_args

        assert snapshot_args(1)["maxHrefChars"] == MAX_HREF_CHARS
        assert "javascript:" in _SNAPSHOT_JS
        assert "mailto:" in _SNAPSHOT_JS
        assert "startsWith('#')" in _SNAPSHOT_JS
        assert "rec.href" in _SNAPSHOT_JS

    def test_snapshot_js_marks_aria_disabled_and_fieldset_disabled(self):
        import json as _json
        import shutil
        import subprocess

        from gaia.browser.snapshot import _SNAPSHOT_JS, render, snapshot_args

        assert "aria-disabled" in _SNAPSHOT_JS
        assert "fieldset[disabled]" in _SNAPSHOT_JS
        assert "closestDeep" in _SNAPSHOT_JS

        node = shutil.which("node")
        if node:
            # Execute the real _SNAPSHOT_JS against a minimal DOM + open Shadow DOM mock.
            driver = f"""
const fn = {_SNAPSHOT_JS};
const makeEl = (opts) => {{
  const attrs = opts.attrs || {{}};
  const el = {{
    nodeType: 1,
    tagName: (opts.tag || 'DIV').toUpperCase(),
    disabled: Boolean(opts.disabled),
    checked: false,
    innerText: opts.text || '',
    textContent: opts.text || '',
    children: opts.children || [],
    childNodes: opts.children || [],
    shadowRoot: opts.shadowRoot || null,
    parentElement: null,
    _root: null,
    getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; }},
    setAttribute(k, v) {{ attrs[k] = String(v); }},
    removeAttribute(k) {{ delete attrs[k]; }},
    getBoundingClientRect() {{ return {{ width: 100, height: 30, top: 10, left: 10, right: 110, bottom: 40 }}; }},
    matches(sel) {{
      if (sel === 'fieldset[disabled]') return el.tagName === 'FIELDSET' && el.disabled;
      if (sel.includes('[role=option]') && attrs.role === 'option') return true;
      if (sel.includes('button') && el.tagName === 'BUTTON') return true;
      return false;
    }},
    closest(sel) {{
      let cur = el;
      while (cur) {{
        if (cur.matches && cur.matches(sel)) return cur;
        cur = cur.parentElement;
      }}
      return null;
    }},
    getRootNode() {{ return el._root || document; }},
    querySelectorAll() {{ return []; }},
  }};
  return el;
}};
const prod = makeEl({{ tag: 'LI', text: 'Productivity', attrs: {{ role: 'option', 'aria-disabled': 'true' }} }});
const tools = makeEl({{ tag: 'LI', text: 'Developer Tools', attrs: {{ role: 'option', 'aria-disabled': 'false' }} }});
const shadowBtn = makeEl({{ tag: 'BUTTON', text: 'Shadow Action' }});
const host = makeEl({{ tag: 'DIV' }});
const shadowRoot = {{ host, querySelectorAll: () => [shadowBtn], children: [shadowBtn], childNodes: [shadowBtn] }};
shadowBtn._root = shadowRoot;
host.shadowRoot = shadowRoot;
const fieldset = makeEl({{ tag: 'FIELDSET', disabled: true, children: [host] }});
host.parentElement = fieldset;

global.Node = {{ TEXT_NODE: 3, ELEMENT_NODE: 1 }};
global.window = {{
  location: {{ href: 'https://chrome.google.com/webstore/devconsole/edit' }},
  getComputedStyle: () => ({{ display: 'block', visibility: 'visible', opacity: '1' }}),
}};
global.location = global.window.location;
global.getComputedStyle = global.window.getComputedStyle;
global.document = {{
  title: 'Store Listing',
  body: {{ innerText: 'Productivity Developer Tools Shadow Action', children: [prod, tools, fieldset] }},
  querySelectorAll(sel) {{
    if (sel.includes('data-gaia-ref')) return [];
    if (sel === 'table') return [];
    if (sel === '*') return [prod, tools, fieldset, host];
    return [prod, tools];
  }},
}};
const snap = fn({_json.dumps(snapshot_args(1))});
process.stdout.write(JSON.stringify(snap));
"""
            out = subprocess.check_output([node, "-e", driver], text=True)
            snap = _json.loads(out)
            by_name = {e["name"]: e for e in snap["elements"]}
            assert by_name["Productivity"].get("disabled") is True
            assert not by_name["Developer Tools"].get("disabled")
            assert by_name["Shadow Action"].get("disabled") is True
            rendered = render(snap, include_text=False)
            assert 'option "Productivity" (disabled)' in rendered
            assert 'option "Developer Tools" (disabled)' not in rendered
            assert 'button "Shadow Action" (disabled)' in rendered

    def test_pane_driver_upload_sends_upload_action(self, tmp_path):
        from unittest.mock import MagicMock

        from gaia.browser.pane_driver import PaneDriver

        img = tmp_path / "shot.png"
        img.write_bytes(b"png")
        driver = PaneDriver.__new__(PaneDriver)
        driver._act = MagicMock()
        driver._target = MagicMock(
            return_value={"frameId": None, "selector": '[data-gaia-ref="g9e29"]'}
        )
        driver.snapshot = MagicMock(
            return_value={
                "url": "https://chrome.google.com",
                "elements": [],
                "text": "",
            }
        )

        snap = driver.upload("g9e29", [str(img)])
        driver._act.assert_called_once_with(
            {"kind": "upload", "files": [str(img.resolve())]},
            {"frameId": None, "selector": '[data-gaia-ref="g9e29"]'},
        )
        assert snap["url"] == "https://chrome.google.com"
