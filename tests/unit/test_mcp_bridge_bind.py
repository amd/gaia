#!/usr/bin/env python
#
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Bind-host resolution for the MCP bridge.

A request for "localhost" must never silently widen to a wildcard bind.
A bind beyond loopback is refused unless the caller opts in with
--allow-remote AND an auth token is configured.
"""

import sys

import pytest

from gaia.mcp.mcp_bridge import BridgeBindError, resolve_bind_host


class TestResolveBindHost:
    def test_localhost_resolves_to_ipv4_loopback_on_non_windows(self, monkeypatch):
        """localhost must bind the IPv4 loopback, never the wildcard address."""
        monkeypatch.setattr(sys, "platform", "linux")
        assert resolve_bind_host("localhost") == "127.0.0.1"

    def test_localhost_resolves_to_ipv4_loopback_on_macos(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "darwin")
        assert resolve_bind_host("localhost") == "127.0.0.1"

    def test_localhost_kept_on_windows(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "win32")
        assert resolve_bind_host("localhost") == "localhost"

    def test_localhost_never_resolves_to_wildcard(self, monkeypatch):
        """Regression guard: the old code rebound localhost to 0.0.0.0."""
        for platform in ("linux", "darwin", "win32"):
            monkeypatch.setattr(sys, "platform", platform)
            assert resolve_bind_host("localhost") != "0.0.0.0"

    def test_explicit_loopback_passes_through(self):
        assert resolve_bind_host("127.0.0.1") == "127.0.0.1"

    @pytest.mark.parametrize("host", ["::1", "127.0.0.2"])
    def test_other_loopback_addresses_pass_through(self, host):
        assert resolve_bind_host(host) == host

    @pytest.mark.parametrize(
        "host", ["0.0.0.0", "::", "192.168.1.50", "10.0.0.5", "my-pc.lan", ""]
    )
    @pytest.mark.parametrize(
        "authenticated,allow_remote", [(False, False), (True, False), (False, True)]
    )
    def test_network_bind_is_refused_without_opt_in_and_token(
        self, host, authenticated, allow_remote
    ):
        """A wide or LAN bind needs both --allow-remote and a token."""
        with pytest.raises(BridgeBindError):
            resolve_bind_host(
                host, authenticated=authenticated, allow_remote=allow_remote
            )

    @pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.50"])
    def test_network_bind_with_opt_in_and_token_is_honored(self, host, caplog):
        with caplog.at_level("WARNING", logger="gaia.mcp.mcp_bridge"):
            assert (
                resolve_bind_host(host, authenticated=True, allow_remote=True) == host
            )
        assert any("network" in r.getMessage() for r in caplog.records)


class TestStartServerRefusesBeforeBinding:
    def test_start_server_never_binds_a_refused_host(self, monkeypatch):
        from gaia.mcp import mcp_bridge

        monkeypatch.delenv(mcp_bridge.AUTH_TOKEN_ENV_VAR, raising=False)
        built = []
        monkeypatch.setattr(
            mcp_bridge, "GAIAMCPBridge", lambda *a, **k: built.append(a)
        )
        monkeypatch.setattr(mcp_bridge, "create_server", lambda *a: built.append(a))
        with pytest.raises(BridgeBindError):
            mcp_bridge.start_server(host="0.0.0.0", port=1, auth_token=None)
        with pytest.raises(BridgeBindError):
            mcp_bridge.start_server(host="0.0.0.0", port=1, auth_token="t" * 40)
        assert built == []

    def test_console_script_exits_with_a_clear_error(self, monkeypatch, capsys):
        from gaia.mcp import mcp_bridge

        monkeypatch.delenv(mcp_bridge.AUTH_TOKEN_ENV_VAR, raising=False)
        monkeypatch.setattr(sys, "argv", ["gaia-mcp", "--host", "0.0.0.0"])
        monkeypatch.setattr(
            mcp_bridge, "create_server", lambda *a: pytest.fail("must not bind")
        )
        with pytest.raises(SystemExit) as exc:
            mcp_bridge.main()
        assert exc.value.code == 2
        assert "--allow-remote" in capsys.readouterr().err


class TestCliStartRefusesBeforeLemonade:
    @pytest.mark.parametrize("background", [False, True])
    def test_refused_before_lemonade_or_a_child_starts(
        self, monkeypatch, capsys, background
    ):
        from types import SimpleNamespace
        from unittest.mock import patch

        from gaia import cli

        monkeypatch.delenv("GAIA_MCP_AUTH_TOKEN", raising=False)
        args = SimpleNamespace(
            host="0.0.0.0",
            port=1,
            auth_token="t" * 40,
            allow_remote=False,
            background=background,
            base_url=None,
            no_streaming=False,
            verbose=False,
            log_file="unused.log",
            no_lemonade_check=False,
        )
        with (
            patch.object(cli, "initialize_lemonade_for_agent") as init,
            patch("subprocess.Popen") as popen,
            pytest.raises(SystemExit) as exc,
        ):
            cli.handle_mcp_start(args)
        assert exc.value.code == 2
        init.assert_not_called()
        popen.assert_not_called()
        err = capsys.readouterr().err
        assert "--allow-remote" in err and "t" * 40 not in err
