# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The one place argv chooses a transport.

``gaia-agent`` serves two: the HTTP sidecar the daemon and the Agent UI speak,
and the newline-delimited JSON wire a parent process spawns it for. Which one
runs is decided here, and **nothing heavy is imported until the decision is
made**.

That last part is the whole reason this module exists rather than the dispatch
living in :mod:`gaiapy.server`. ``server`` imports FastAPI, Starlette and
Pydantic at module scope and builds the ASGI app on import — and FastAPI is not
a dependency of the base install, it ships in the ``[ui]``/``[api]`` extras. A
console script pointing at ``server:main`` would therefore make the *stdio*
transport require FastAPI and construct a web app it never serves, on a machine
that may not have it installed at all.

Before this module the console script pointed straight at ``stdio:main``, past
the dispatcher entirely, so ``gaia-agent --serve`` exited with ``unrecognized
arguments: --serve``. The frozen binary and the daemon's dev mode both reach the
app by module path, which is why the documented HTTP transport was unreachable
only from the package that documents it.
"""

from __future__ import annotations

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
    """``gaiapy -p``: ``gaia -p`` on the Python agent, flags and all."""
    import importlib.util

    # The amd-gaia pin allows one from before `gaia -p --harness`.
    if importlib.util.find_spec("gaia.harness_cli") is None:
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


def _configure_logging() -> None:
    try:
        from gaia.logger import configure
    except ImportError:  # older amd-gaia sets up logging on import; the pin allows it
        return
    configure()


def _discard_keychain_credential() -> None:
    """Delete a keychain credential this amd-gaia cannot use.

    Left behind, the file and its path in the environment would reach every
    command the agent runs.
    """
    path = os.environ.pop("GAIA_HOST_KEYCHAIN_SECRET_FILE", None)
    if not path:
        return
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError as e:
        raise RuntimeError(
            f"Could not delete the keychain credential the GAIA daemon left at "
            f"{path}: {e}. Delete it, then restart the agent with "
            "`gaia daemon restart`."
        ) from e


def main(argv: Optional[List[str]] = None) -> int:
    """Dispatch this process onto one of the agent's two transports.

    A flag belonging to the other transport is an argparse error from the one
    that was selected — never a quiet switch to the other. A ``python``
    command line runs as Python, as the frozen binary does, so gaiacpp can
    name this program as its tool host's Python.
    """
    args = sys.argv[1:] if argv is None else list(argv)
    # An amd-gaia older than the runner has none: argv then goes to the agent's parser.
    try:
        from gaia_python_runner import dispatch as python_dispatch
    except ImportError:
        python_dispatch = None
    if python_dispatch is not None:
        python_exit = python_dispatch(args)
        if python_exit is not None:
            return python_exit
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
            "Fix: pip install --upgrade amd-gaia",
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
            "Fix: pip install --upgrade amd-gaia",
            file=sys.stderr,
            flush=True,
        )
    else:
        apply_login_path()
    args = list(sys.argv[1:] if argv is None else argv)

    if selects_print(args):
        return print_main(args)

    if selects_http(args):
        # Imported here, not at module scope: this is the branch that may use
        # FastAPI, and it is the only one that should have to have it.
        _configure_logging()
        # Before the server imports anything that may read a secret.
        try:
            from gaia.connectors.daemon_keyring import install_daemon_keyring_from_env
        except ImportError:  # amd-gaia older than this; the pin allows it
            _discard_keychain_credential()
            print(
                "WARNING: this amd-gaia cannot read the keychain through the GAIA "
                "daemon, so macOS may ask for keychain access after each update. "
                "Fix: pip install --upgrade amd-gaia",
                file=sys.stderr,
                flush=True,
            )
        else:
            install_daemon_keyring_from_env()
        from gaiapy.server import serve_http

        return serve_http(args)

    # The stdio parser cannot mention a mode it does not own.
    if any(arg in ("-h", "--help") for arg in args):
        print(TRANSPORT_HELP)

    # stdout is about to become the event wire, so nothing imported below may
    # log to it — a stray line reaches the reader as a malformed event.
    from gaia.logger import route_console_logging_to_stderr

    # This transport owns the process too, so install GAIA's handlers before
    # moving them: route_console_logging_to_stderr() only moves handlers that
    # configure() created.
    _configure_logging()
    route_console_logging_to_stderr()

    from gaiapy.stdio import main as stdio_main

    return stdio_main(args)


if __name__ == "__main__":  # pragma: no cover
    # `python -m gaiapy.entry` must behave exactly like the installed
    # console script — that is how the CLI smoke test exercises an entry point
    # without depending on PATH, and a module that runs nothing under -m looks
    # like a binary that produces no output.
    sys.exit(main())
