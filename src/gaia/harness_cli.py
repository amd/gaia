# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``gaia -p`` and ``gaia --cli`` on gaiacpp, the native GAIA agent.

``gaia -p`` maps its flags onto ``gaiacpp -p`` and runs the binary the apps
run (:func:`gaia.daemon.sidecars.fetch.verified_native_flagship`), by its
path. ``--harness gaiapy`` keeps the Python agent. A flag gaiacpp can't honor,
a missing gaiacpp, or a harness this version can't run is an error naming the
fix; another harness never runs in its place.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Sequence

#: What ``gaia -p`` and ``gaia --cli`` run when ``--harness`` is not given.
CLI_DEFAULT_HARNESS = "gaiacpp"

#: How to run the Python agent instead, for an error to name.
PYTHON_PRINT_HINT = "`gaiapy -p` or `gaia -p --harness gaiapy`"


class HarnessLaunchError(RuntimeError):
    """The harness could not be started; the message says what to do."""


def unsupported_print_flags(args) -> List[str]:
    """The ``gaia -p`` flags gaiacpp has no equivalent for, as typed."""
    from gaia.llm.hybrid import is_hybrid_model

    given = (
        ("--attempts", args.print_attempts is not None),
        ("--verbose", args.print_verbose),
        ("--model hybrid", is_hybrid_model(args.print_model)),
    )
    return [flag for flag, used in given if used]


def native_only_print_flags(args) -> List[str]:
    """The ``gaia -p`` flags only gaiacpp takes, as typed."""
    given = (
        ("--prompt-file", args.print_prompt_file is not None),
        ("--cwd", args.print_cwd is not None),
        ("--config", args.print_config is not None),
        ("--mcp-config", args.print_mcp_config is not None),
        ("--api-key-env", args.print_api_key_env is not None),
        ("--native-tools", args.print_native_tools is not None),
        ("--append-system-prompt", args.print_append_system_prompt is not None),
        (
            "--append-system-prompt-file",
            args.print_append_system_prompt_file is not None,
        ),
        ("--resume", args.print_resume is not None),
        ("--continue", args.print_continue),
        ("--no-session-persistence", args.print_no_session_persistence),
        ("--json-schema", args.print_json_schema is not None),
        ("--allowed-tools", bool(args.print_allowed_tools)),
        ("--max-turn-tokens", args.print_max_turn_tokens is not None),
    )
    return [flag for flag, used in given if used]


def saved_hybrid_setting(args) -> Optional[str]:
    """The config key that makes an unflagged ``gaia -p`` run ``hybrid``, if one does."""
    if args.print_model or os.environ.get("GAIA_MODEL_ID"):
        return None
    from gaia.config import GaiaConfig
    from gaia.llm.hybrid import is_hybrid_model

    config = GaiaConfig.load()
    setting = "last_model" if config.last_model else "default_model"
    return setting if is_hybrid_model(getattr(config, setting)) else None


def print_argv(binary: Path, args) -> List[str]:
    """``gaiacpp -p`` with the ``gaia -p`` flags it honors, the prompt last."""
    from gaia.print_mode import READ_STDIN

    argv = [str(binary), "-p"]
    if args.print_model:
        argv += ["--model", args.print_model]
    if args.base_url:
        argv += ["--base-url", args.base_url]
    if args.print_api_key_env:
        argv += ["--api-key-env", args.print_api_key_env]
    if args.print_native_tools:
        argv += ["--native-tools", args.print_native_tools]
    if args.print_config:
        argv += ["--config", args.print_config]
    if args.print_mcp_config:
        argv += ["--mcp-config", args.print_mcp_config]
    if args.print_cwd:
        argv += ["--cwd", args.print_cwd]
    if args.print_prompt_file:
        argv += ["--prompt-file", args.print_prompt_file]
    if args.print_append_system_prompt is not None:
        argv += ["--append-system-prompt", args.print_append_system_prompt]
    if args.print_append_system_prompt_file is not None:
        argv += ["--append-system-prompt-file", args.print_append_system_prompt_file]
    if args.print_resume is not None:
        argv += ["--resume", args.print_resume]
    if args.print_continue:
        argv.append("--continue")
    if args.print_no_session_persistence:
        argv.append("--no-session-persistence")
    if args.print_json_schema is not None:
        argv += ["--json-schema", args.print_json_schema]
    if args.print_disallowed_tools:
        # gaiacpp reads the same comma- or space-separated names and globs.
        argv += ["--disallowed-tools", ",".join(args.print_disallowed_tools)]
    if args.print_allowed_tools:
        argv += ["--allowed-tools", ",".join(args.print_allowed_tools)]
    if args.print_time_limit is not None:
        # gaia -p's limit is for the one turn a -p run is, as gaiacpp's is.
        argv += ["--max-turn-seconds", str(args.print_time_limit)]
    if args.print_max_turn_tokens is not None:
        argv += ["--max-turn-tokens", str(args.print_max_turn_tokens)]
    if args.print_output_format:
        argv += ["--output-format", args.print_output_format]
    if args.print_max_steps is not None:
        argv += ["--max-steps", str(args.print_max_steps)]
    if args.print_yes:
        argv.append("--yes")
    if args.print_no_web:
        argv.append("--no-web")
    if args.print_no_skills:
        argv.append("--no-skills")
    # gaia's --full-access implies skipping permissions; gaiacpp's does not.
    if args.print_full_access:
        argv += ["--full-access", "--dangerously-skip-permissions"]
    elif args.print_skip_permissions:
        argv.append("--dangerously-skip-permissions")
    if args.print_prompt != READ_STDIN:
        # After `--`, so a prompt that starts with a dash stays the prompt.
        argv += ["--", args.print_prompt]
    return argv


def interactive_argv(binary: Path, args) -> List[str]:
    """``gaiacpp`` with no mode: its interactive session."""
    argv = [str(binary)]
    if args.base_url:
        argv += ["--base-url", args.base_url]
    return argv


def _is_this_program(binary: Path) -> bool:
    """True when *binary* is the program running now, which must never run itself."""
    own = [sys.executable]
    if sys.argv and sys.argv[0]:
        own.append(sys.argv[0])
        if sys.platform == "win32":
            own.append(sys.argv[0] + ".exe")
    for path in own:
        if Path(path).is_file() and os.path.samefile(path, binary):
            return True
    return False


def require_cli_harness(name: str) -> None:
    """Raise unless this version can start native harness *name* from the command line."""
    from gaia.harnesses import HarnessUnavailableError, require_runnable

    try:
        require_runnable(name)
    except HarnessUnavailableError as e:
        raise HarnessLaunchError(
            f"{name} isn't available in this version of GAIA yet. Run `gaia -p` "
            f"for gaiacpp, the native agent, or {PYTHON_PRINT_HINT} for the "
            "Python agent."
        ) from e
    if name != "gaiacpp":
        raise HarnessLaunchError(
            f"{name} can't be started from the command line in this version of "
            f"GAIA. Run `gaia -p` for gaiacpp, or {PYTHON_PRINT_HINT}."
        )


def resolve_gaiacpp() -> Path:
    """The installed gaiacpp, verified as the apps verify it.

    Raises:
        HarnessLaunchError: it is missing, not built for this PC, fails its
            download checksum, or is this program itself.
    """
    from gaia.daemon.sidecars import fetch, gaiacpp_fetch
    from gaia.daemon.sidecars.errors import IntegrityError, PlatformError

    try:
        binary = fetch.verified_native_flagship()
    except IntegrityError as e:
        raise HarnessLaunchError(
            f"{e}\nOr run the Python agent: {PYTHON_PRINT_HINT}."
        ) from e
    if binary is None:
        try:
            gaiacpp_fetch.asset_name()
        except PlatformError as e:
            raise HarnessLaunchError(
                "gaia runs gaiacpp, the native GAIA agent, and gaiacpp isn't "
                f"built for this kind of PC. Run the Python agent: {PYTHON_PRINT_HINT}."
            ) from e
        looked = ", ".join(str(p) for p in fetch.native_flagship_candidates())
        raise HarnessLaunchError(
            "gaia runs gaiacpp, the native GAIA agent, and it isn't installed "
            f"(looked in {looked}). Get it with `gaia agent-program download` or "
            "in the GAIA app's Settings, point "
            f"{fetch.NATIVE_FLAGSHIP_PATH_ENV} at a build of your own, or run the "
            f"Python agent: {PYTHON_PRINT_HINT}."
        )
    if _is_this_program(binary):
        raise HarnessLaunchError(
            f"gaiacpp resolves to {binary}, which is this gaia program, not the "
            f"native agent. Point {fetch.NATIVE_FLAGSHIP_PATH_ENV} at the real "
            "gaiacpp binary, or unset it."
        )
    return binary


def run_program(argv: Sequence[str]) -> int:
    """Run *argv* on this terminal and return its exit code."""
    try:
        proc = subprocess.Popen(list(argv))  # pylint: disable=consider-using-with
    except OSError as e:
        raise HarnessLaunchError(f"could not start {argv[0]}: {e}") from e
    try:
        return proc.wait()
    except KeyboardInterrupt:
        # Ctrl+C reached the child too; give it a moment to finish its own exit.
        try:
            return proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            return 130


def run_print(args, harness: str) -> int:
    """``gaia -p`` on a native harness. Unsupported flags are checked by the caller."""
    from gaia.print_mode import (
        READ_STDIN,
        PrintModeError,
        _emit_failure,
        _start_server,
        read_prompt,
    )

    output_format = args.print_output_format or "text"
    try:
        if args.print_prompt != READ_STDIN:
            read_prompt(args.print_prompt)
        require_cli_harness(harness)
        binary = resolve_gaiacpp()
        # gaiacpp only reaches the model server; gaia -p promises to start it.
        _start_server(args.print_model, args.base_url, preload=False)
        return run_program(print_argv(binary, args))
    except KeyboardInterrupt:
        return _emit_failure(output_format, "interrupted", code=130)
    except (HarnessLaunchError, PrintModeError, ValueError) as e:
        return _emit_failure(output_format, str(e))


def run_interactive(args, harness: str) -> int:
    """``gaia --cli`` on a native harness."""
    from gaia.print_mode import PrintModeError, _start_server

    try:
        require_cli_harness(harness)
        binary = resolve_gaiacpp()
        _start_server(None, args.base_url, preload=False)
        return run_program(interactive_argv(binary, args))
    except (HarnessLaunchError, PrintModeError) as e:
        print(f"❌ gaia: {e}", file=sys.stderr)
        return 1
