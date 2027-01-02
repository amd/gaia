# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Compatibility launcher for native GAIA sidecar, stdio and print modes."""

from __future__ import annotations

import argparse
import os
import sys
from typing import List, Optional

#: argv spellings that select the HTTP sidecar. ``--serve`` is the explicit
#: selector; the bind flags imply it because the daemon spawns the installed
#: binary as ``<binary> --host H --port P`` with no ``--serve``
#: (``gaia.daemon.sidecars.manager.build_spawn_command``). Neither spelling
#: exists in the stdio parser and none of its flags exist in the HTTP one, so
#: the split is unambiguous.
HTTP_SELECTORS = ("--serve", "--host", "--port")

#: argv spellings that select one headless run, as ``gaia -p`` does.
PRINT_SELECTORS = ("-p", "--print")

TRANSPORT_HELP = """\
gaia-agent serves two transports from one binary, chosen by argv:

  gaia-agent --serve [--host HOST] [--port PORT]
      The HTTP sidecar: the /v1/gaia/* contract the daemon and the Agent UI
      speak. Bound to 127.0.0.1:8141 unless told otherwise.

  gaia-agent [OPTIONS]
      Newline-delimited JSON over stdin/stdout -- one query per line in, one
      turn's canonical events out. This is what a parent process spawns. Its
      options:
"""


def selects_http(argv: List[str]) -> bool:
    """Whether *argv* asks for the HTTP sidecar rather than the stdio wire."""
    return any(
        arg == flag or arg.startswith(f"{flag}=")
        for arg in argv
        for flag in HTTP_SELECTORS
    )


def selects_print(argv: List[str]) -> bool:
    """Whether *argv* asks for one headless run (``gaiapy -p``)."""
    return any(arg in PRINT_SELECTORS or arg.startswith("--print=") for arg in argv)


def print_main(argv: List[str]) -> int:
    """``gaiapy -p``: ``gaia -p`` with legacy permission defaults."""
    import importlib.util

    # Old cores understood --harness but still dispatched it to Python.
    if importlib.util.find_spec("gaia.gaiacpp_client") is None:
        fix = (
            "Update GAIA, which brings a gaia-agent that has it."
            if getattr(sys, "frozen", False)
            else "Update the amd-gaia package."
        )
        print(
            f"gaiapy -p needs a newer amd-gaia than the one this agent has. {fix}",
            file=sys.stderr,
            flush=True,
        )
        return 1
    from gaia.cli import main as gaia_main

    gaia_main([*argv, "--harness", "gaiapy"])
    return 0


def _discard_keychain_credential() -> None:
    """Delete an older daemon's keychain credential before native launch.

    Left behind, the file and its path in the environment would reach every
    command the agent runs.
    """
    path = os.environ.pop("GAIA_HOST_KEYCHAIN_SECRET_FILE", None)
    if not path:
        return
    try:
        os.unlink(path)
    except FileNotFoundError:
        return
    except OSError as e:
        raise RuntimeError(
            f"Could not delete the keychain credential the GAIA daemon left at "
            f"{path}: {e}. Delete it, then quit GAIA and open it again."
        ) from e
    print(
        "WARNING: the native launcher cannot read the keychain through the GAIA daemon. "
        "The unused keychain credential was deleted.",
        file=sys.stderr,
        flush=True,
    )


def _upgrade_hint(args: List[str]) -> str:
    """A bundled app and a daemon-launched sidecar have no pip to offer."""
    if getattr(sys, "frozen", False) or selects_http(args):
        return "Update GAIA and open it again."
    return "pip install --upgrade amd-gaia"


def main(argv: Optional[List[str]] = None) -> int:
    """Dispatch this process onto one of the agent's two transports.

    A flag belonging to the other transport is an argparse error from the one
    that was selected — never a quiet switch to the other.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        from gaia.platform_guard import avoid_wmi
    except ImportError:  # amd-gaia older than the WMI guard; the pin allows it
        print(
            "WARNING: this amd-gaia cannot keep the agent off WMI, so on a busy "
            "Windows PC the agent may crash. Fix: update the amd-gaia package.",
            file=sys.stderr,
            flush=True,
        )
    else:
        avoid_wmi()
    try:
        from gaia.tls import use_os_trust_store
    except ImportError:  # amd-gaia older than the trust-store switch; the pin allows it
        print(
            "WARNING: this amd-gaia cannot use the system certificate store, so "
            "web requests fail behind a TLS-inspecting proxy. "
            f"Fix: {_upgrade_hint(args)}",
            file=sys.stderr,
            flush=True,
        )
    else:
        use_os_trust_store()
    try:
        from gaia.login_path import apply_login_path
    except ImportError:  # amd-gaia older than the login-PATH repair; the pin allows it
        print(
            "WARNING: this amd-gaia cannot read your login PATH, so tools "
            "installed outside the system directories (Homebrew's on macOS) "
            "may not be reachable from the agent's shell. "
            f"Fix: {_upgrade_hint(args)}",
            file=sys.stderr,
            flush=True,
        )
    else:
        apply_login_path()

    if selects_print(args):
        return print_main(args)

    # The compatibility launcher owns its process. Keep diagnostics off the
    # native stdio wire and configure the file logger only at launch time.
    from gaia import logger

    configure = getattr(logger, "configure", None)  # older cores configure on import
    if configure is not None:
        configure()
    logger.route_console_logging_to_stderr()

    if selects_http(args):
        parser = argparse.ArgumentParser(prog="gaia-agent --serve", allow_abbrev=False)
        parser.add_argument("--serve", action="store_true")
        parser.add_argument("--host", default="127.0.0.1")
        parser.add_argument("--port", type=int, default=8141)
        bind = parser.parse_args(args)
        if bind.host not in ("localhost", "127.0.0.1", "::1"):
            parser.error(
                "the sidecar only binds loopback (127.0.0.1, ::1 or localhost)"
            )
        # Without a token these arguments start the native interactive shell.
        if not any(
            os.environ.get(key, "").strip()
            for key in ("GAIA_GAIA_SIDECAR_TOKEN", "GAIA_GAIA_SIDECAR_TOKEN_FILE")
        ):
            parser.error(
                "gaia-agent refuses to start without a caller-auth token. "
                "Set GAIA_GAIA_SIDECAR_TOKEN_FILE or GAIA_GAIA_SIDECAR_TOKEN"
            )
        # A daemon may launch us against a core too old to dispatch gaiacpp.
        # Consume its one-shot credential even when the import below fails.
        try:
            _discard_keychain_credential()
        except RuntimeError as exc:
            print(f"gaia-agent: {exc}", file=sys.stderr)
            return 1
        native = ["--host", bind.host, "--port", str(bind.port)]
    else:
        if any(arg in ("-h", "--help") for arg in args):
            print(TRANSPORT_HELP)
        parser = argparse.ArgumentParser(prog="gaia-agent", allow_abbrev=False)
        parser.add_argument(
            "--json-events", action="store_true", help="JSON lines (default)"
        )
        parser.add_argument("--model")
        parser.add_argument("--history-file")
        parser.add_argument("--session-kind")
        parser.add_argument("--dev", action="store_true")
        access = parser.add_mutually_exclusive_group()
        access.add_argument("--full-access", action="store_true")
        access.add_argument("--workspace", action="store_true")
        parser.add_argument("--use-claude", action="store_true")
        parser.add_argument("--claude-model")
        parser.add_argument("--accept-edits", action="store_true")
        options = parser.parse_args(args)
        if options.claude_model is not None and not options.use_claude:
            parser.error("--claude-model requires --use-claude")
        native = ["--stdio"]
        if options.model is not None:
            native.extend(["--model", options.model])
        for name in ("dev", "full_access", "accept_edits", "workspace", "use_claude"):
            if getattr(options, name):
                native.append("--" + name.replace("_", "-"))
        if options.claude_model is not None:
            native.extend(["--claude-model", options.claude_model])
        if options.history_file:
            native.extend(["--history-file", options.history_file])
        if options.session_kind:
            native.extend(["--session-kind", options.session_kind])

    try:
        from gaia.harness_cli import HarnessLaunchError, resolve_gaiacpp, run_program
    except ImportError as exc:
        print(f"gaia-agent needs a newer amd-gaia. Update GAIA. {exc}", file=sys.stderr)
        return 1

    try:
        binary = str(resolve_gaiacpp())
        if os.name == "posix" and argv is None:
            from gaia.harness_cli import native_command

            # Preserve signal delivery and the PID watched by a stdio host.
            command, env = native_command([binary, *native])
            os.execve(binary, command, env)
        return run_program([binary, *native])
    except (HarnessLaunchError, OSError) as exc:
        print(f"gaia-agent: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    # `python -m gaiapy.entry` must behave exactly like the installed
    # console script — that is how the CLI smoke test exercises an entry point
    # without depending on PATH, and a module that runs nothing under -m looks
    # like a binary that produces no output.
    sys.exit(main())
