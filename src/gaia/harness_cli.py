# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``gaia -p``, ``gaia chat`` and ``gaia --cli`` on gaiacpp, the native GAIA agent.

``gaia -p`` maps its flags onto ``gaiacpp -p``, hands over gaiacpp's other
``-p`` switches as typed, and runs the binary the apps run
(:func:`gaia.daemon.sidecars.fetch.verified_native_flagship`), by its path.
``--harness gaiapy`` keeps the Python agent. A flag gaiacpp can't honor,
a missing gaiacpp, or a harness this version can't run is an error naming the
fix; another harness never runs in its place.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

#: What ``gaia -p``, ``gaia chat`` and ``gaia --cli`` run without ``--harness``.
CLI_DEFAULT_HARNESS = "gaiacpp"

#: How to run the Python agent instead, for an error to name.
PYTHON_PRINT_HINT = "`gaiapy -p` or `gaia -p --harness gaiapy`"
PYTHON_CHAT_HINT = "`gaia chat --harness gaiapy`"

#: The gaiacpp switches ``gaia -p`` hands over as typed, and whether each takes
#: a value. A switch gaia's own parser defines is gaia's and is not listed.
GAIACPP_PRINT_SWITCHES: Dict[str, bool] = {
    "--accept-edits": False,
    "--allow-dir": True,
    "--api-key-header": True,
    "--bare": False,
    "--ctx-size": True,
    "--debug": False,
    "--effort": True,
    "--embedding-model": True,
    "--feature-tier": True,
    "--image-model": True,
    "--max-helpers": True,
    "--max-tokens": True,
    "--max-turn-seconds": True,
    "--no-documents": False,
    "--no-final-check": False,
    "--no-learned-skills": False,
    "--no-memory": False,
    "--no-resend-reasoning": False,
    "--no-vision": False,
    "--provider": True,
    "--reasoning-budget": True,
    "--reasoning-effort": True,
    "--screenshots": False,
    "--skill-manifest": True,
    "--skill-set": True,
    "--temperature": True,
    "--transcribe-model": True,
    "--vision-model": True,
    "--yolo": False,
}

#: The gaiacpp switches ``gaia -p`` does not hand over, and why.
GAIACPP_SWITCHES_NOT_FOR_PRINT: Dict[str, str] = {
    "--mcp": "another way to run gaiacpp",
    "--stdio": "another way to run gaiacpp",
    "--dev": "goes with --stdio",
    "--history-file": "goes with --stdio",
    "--session-kind": "goes with --stdio",
    "--workspace": "goes with --stdio",
    "--host": "goes with serve",
    "--port": "goes with serve",
    "--server-key-env": "goes with serve",
    "--allow-origin": "goes with serve",
    "--expose-tool-routes": "goes with serve",
    "--learning": "for the copy GAIA's background service runs",
    "--use-claude": "gaiacpp names it only to refuse it",
    "--claude-model": "gaiacpp names it only to refuse it",
    "--max-minutes": "for benchmark harnesses; gaia -p takes --time-limit",
}


class HarnessLaunchError(RuntimeError):
    """The harness could not be started; the message says what to do."""


class PassthroughUsageError(ValueError):
    """A gaiacpp switch was typed in a way gaiacpp could not read."""


def _own_action(word: str, own: Dict[str, object]):
    """*parser*'s action for option *word* and whether the word holds its value."""
    if word.startswith("--"):
        name, attached, _ = word.partition("=")
        if name in own:
            return own[name], bool(attached)
        # argparse takes an unambiguous prefix of a long option.
        longer = {id(a): a for o, a in own.items() if o.startswith(name)}
        action = next(iter(longer.values())) if len(longer) == 1 else None
        return action, bool(attached)
    if word in own:
        return own[word], False
    return own.get(word[:2]), True


def split_print_passthrough(argv: Sequence[str], parser) -> Tuple[List[str], List[str]]:
    """Take gaiacpp's own ``-p`` switches out of *argv*.

    Returns what is left for *parser* and the switches for gaiacpp, in the
    order typed, each value as its own word. Only the words before a
    subcommand are read, and a switch *parser* defines stays gaia's.

    Raises:
        PassthroughUsageError: a switch that takes a value has none, one that
            takes none was given one, or the switch is not one for ``-p``.
    """
    own: Dict[str, object] = {
        option: action
        for action in parser._actions  # pylint: disable=protected-access
        for option in action.option_strings
    }
    words = list(argv)
    rest: List[str] = []
    passed: List[str] = []
    i = 0
    while i < len(words):
        word = words[i]
        if word in ("--", "-") or not word.startswith("-"):
            # The prompt's `--`, or a subcommand: the rest is not gaia -p's.
            break
        i += 1
        name, has_value, value = word.partition("=")
        if name not in own and name in GAIACPP_SWITCHES_NOT_FOR_PRINT:
            raise PassthroughUsageError(
                f"{name} is a gaiacpp switch that `gaia -p` doesn't take "
                f"({GAIACPP_SWITCHES_NOT_FOR_PRINT[name]}). Run gaiacpp itself "
                "for it; see `gaiacpp --help`."
            )
        if name not in own and name in GAIACPP_PRINT_SWITCHES:
            if not GAIACPP_PRINT_SWITCHES[name]:
                if has_value:
                    raise PassthroughUsageError(f"{name} takes no value.")
                passed.append(name)
            elif has_value:
                passed += [name, value]
            elif i < len(words):
                passed += [name, words[i]]
                i += 1
            else:
                raise PassthroughUsageError(f"{name} needs a value.")
            continue
        rest.append(word)
        action, attached = _own_action(word, own)
        if action is None or attached or action.nargs == 0 or i >= len(words):
            continue
        if action.nargs == "?" and words[i].startswith("-") and words[i] != "-":
            continue
        rest.append(words[i])
        i += 1
    return rest + words[i:], passed


def passed_through(args) -> List[str]:
    """The gaiacpp switches :func:`split_print_passthrough` took, with values."""
    return list(getattr(args, "print_passthrough", None) or [])


def _passed_switches(args) -> List[Tuple[str, Optional[str]]]:
    """Each passed-through switch as typed, with its value when it takes one."""
    words = passed_through(args)
    switches: List[Tuple[str, Optional[str]]] = []
    i = 0
    while i < len(words):
        takes_value = GAIACPP_PRINT_SWITCHES[words[i]]
        switches.append((words[i], words[i + 1] if takes_value else None))
        i += 2 if takes_value else 1
    return switches


def passed_switch_names(args) -> List[str]:
    """Each passed-through switch once, in the order typed."""
    return list(dict.fromkeys(name for name, _ in _passed_switches(args)))


def _settings_file_names_server(path: str) -> bool:
    """Whether settings file *path* picks the run's model server."""
    try:
        # utf-8-sig: a file saved with a byte-order mark reads the same, as it
        # does for gaiacpp.
        settings = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        # gaiacpp reports a file it can't read; nothing is started for that run.
        return True
    if not isinstance(settings, dict):
        return True
    return "baseUrl" in settings or settings.get("provider", "lemonade") != "lemonade"


def names_other_model_server(args) -> bool:
    """Whether this ``gaia -p`` run uses a model server other than GAIA's own.

    In gaiacpp's order: ``--base-url``, ``--provider``, ``GAIA_BASE_URL``, then
    the ``--config`` settings file. Call it before ``LEMONADE_BASE_URL`` is set
    from ``--base-url``, which would make every address look like another's.
    """
    if args.base_url:
        from gaia.llm.lemonade_launcher import gaia_runs_lemonade

        return not gaia_runs_lemonade(args.base_url)
    providers = [v for name, v in _passed_switches(args) if name == "--provider"]
    if providers and providers[-1] != "lemonade":
        return True
    if os.environ.get("GAIA_BASE_URL", "").strip():
        return True
    if args.print_config:
        return _settings_file_names_server(args.print_config)
    return False


def unsupported_print_flags(args) -> List[str]:
    """The ``gaia -p`` flags gaiacpp has no equivalent for, as typed."""
    given = (
        ("--attempts", args.print_attempts is not None),
        ("--verbose", args.print_verbose),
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
    return [flag for flag, used in given if used] + passed_switch_names(args)


def vision_reader_switch(args, base_url: Optional[str]) -> List[str]:
    """``--vision-model`` naming the model GAIA reads pictures with, when that
    isn't the chat model gaiacpp would send them to, or ``--no-vision`` when no
    model can read them.

    gaiacpp has no model rules of its own, so the pick is Python's
    (:func:`~gaia.llm.lemonade_client.vision_reader`), as the Agent UI and the
    daemon send it per turn. With no reader the reason goes to stderr. Nothing
    is added when the run names its own reader, or its server or settings file
    isn't GAIA's.
    """
    if args.print_config or getattr(args, "print_other_server", False):
        return []
    if {"--vision-model", "--no-vision", "--bare"} & set(passed_switch_names(args)):
        return []
    return _vision_flags(args.print_model, base_url)


def _vision_flags(model: Optional[str], base_url: Optional[str]) -> List[str]:
    from gaia.config import GaiaConfig
    from gaia.llm.lemonade_client import (
        LemonadeClient,
        resolve_default_chat_model,
        vision_reader,
    )

    chat = model or os.environ.get("GAIA_MODEL_ID", "").strip() or None
    reader, why = vision_reader(chat, LemonadeClient(base_url=base_url, verbose=False))
    if reader is None:
        print(f"gaia: image reading is off for this run. {why}", file=sys.stderr)
        return ["--no-vision"]
    current = chat or GaiaConfig.load().last_model or resolve_default_chat_model()
    return ["--vision-model", reader] if reader and reader != current else []


def print_argv(binary: Path, args, vision: Sequence[str] = ()) -> List[str]:
    """``gaiacpp -p`` with the ``gaia -p`` flags it honors, the prompt last."""
    from gaia.print_mode import READ_STDIN

    argv = [str(binary), "-p"]
    if args.print_model:
        argv += ["--model", args.print_model]
    argv += list(vision)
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
        # The soft limit the model is told of; --max-turn-seconds is the hard stop.
        argv += ["--time-limit", str(args.print_time_limit)]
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
    argv += passed_through(args)
    if _asks_in_print(binary, argv):
        argv.append("--ask")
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


#: The ``gaia chat`` flags gaiacpp has no equivalent for, by their parsed name.
_PYTHON_CHAT_FLAGS: Dict[str, str] = {
    "use_claude": "--use-claude",
    "claude_model": "--claude-model",
    "show_stats": "--stats",
    "show_prompts": "--show-prompts",
    "trace": "--trace",
    "list_tools": "--list-tools",
    "chunk_size": "--chunk-size",
    "max_chunks": "--max-chunks",
    "max_indexed_files": "--max-indexed-files",
    "max_total_chunks": "--max-total-chunks",
    "mcp_tool_limit": "--mcp-tool-limit",
}

#: The ``gaia chat`` flags the Python agent has no equivalent for.
_NATIVE_CHAT_FLAGS: Dict[str, str] = {
    "skip_permissions": "--dangerously-skip-permissions",
    "full_access": "--full-access",
}


def _changed_flags(args, defaults: Dict[str, object], flags: Dict[str, str]):
    return [
        flag
        for dest, flag in flags.items()
        if getattr(args, dest, None) != defaults.get(dest)
    ]


def unsupported_chat_flags(args, defaults: Dict[str, object], harness: str):
    """The ``gaia chat`` flags *harness* can't honor, as typed."""
    if harness == "gaiapy":
        return _changed_flags(args, defaults, _NATIVE_CHAT_FLAGS)
    unsupported = _changed_flags(args, defaults, _PYTHON_CHAT_FLAGS)
    if getattr(args, "device", None) == "cpu":
        # Lemonade picks the CPU or the GPU for a model; gaiacpp has no say in it.
        unsupported.append("--device cpu")
    return unsupported


def chat_argv(binary: Path, args, vision: Sequence[str] = ()) -> List[str]:
    """``gaiacpp`` for ``gaia chat``: an interactive session, or ``-p`` for ``--query``."""
    argv = [str(binary)]
    if args.model:
        argv += ["--model", args.model]
    argv += list(vision)
    if args.base_url:
        argv += ["--base-url", args.base_url]
    for flag, values in (
        ("--index", args.index),
        ("--watch", args.watch),
        ("--allow-dir", args.allowed_paths),
    ):
        for value in values or []:
            argv += [flag, value]
    if args.max_steps is not None:
        argv += ["--max-steps", str(args.max_steps)]
    if args.no_learned_skills:
        argv.append("--no-learned-skills")
    if args.debug:
        argv.append("--debug")
    if args.full_access:
        argv.append("--full-access")
    skip = args.skip_permissions or args.full_access
    if skip:
        argv.append("--dangerously-skip-permissions")
    if args.query:
        if not skip and _at_terminal():
            argv.append("--ask")
        argv += ["-p", "--", args.query]
    return argv


def _asks_in_print(binary: Path, argv: Sequence[str]) -> bool:
    """Whether a ``gaia -p`` run asks the person there before a gated tool.

    A gaiacpp too old for ``--ask`` refuses the tool and says so instead.
    """
    from gaia.daemon.sidecars import fetch
    from gaia.daemon.sidecars.errors import PlatformError

    if {"--dangerously-skip-permissions", "--yolo"} & set(argv) or not _at_terminal():
        return False
    try:
        return "--ask" in fetch.native_flagship_flags(binary)
    except PlatformError as e:
        raise HarnessLaunchError(str(e)) from e


def _at_terminal() -> bool:
    """Whether gaiacpp can ask the person there, as its ``--ask`` needs."""
    return all(s is not None and s.isatty() for s in (sys.stdin, sys.stderr))


def _require_chat_flags(binary: Path, argv: Sequence[str]) -> None:
    """Raise when *binary* is too old for a switch ``gaia chat`` hands it."""
    from gaia.daemon.sidecars import fetch
    from gaia.daemon.sidecars.errors import PlatformError

    needed = [f for f in ("--index", "--watch", "--ask") if f in argv[1:]]
    if not needed:
        return
    try:
        missing = [f for f in needed if f not in fetch.native_flagship_flags(binary)]
    except PlatformError as e:
        raise HarnessLaunchError(str(e)) from e
    if missing:
        raise HarnessLaunchError(
            f"the installed gaiacpp ({binary}) is too old for {', '.join(missing)}. "
            "Update it with `gaia agent-program download` or in the GAIA app's "
            f"Settings, or run the Python agent: {PYTHON_CHAT_HINT}."
        )


def run_chat(args, harness: str) -> int:
    """``gaia chat`` on a native harness. Unsupported flags are checked by the caller."""
    from gaia.print_mode import PrintModeError, _start_server

    try:
        require_cli_harness(harness, PYTHON_CHAT_HINT)
        binary = resolve_gaiacpp(PYTHON_CHAT_HINT)
        vision: List[str] = []
        # gaiacpp only reaches the model server; gaia chat starts GAIA's own.
        own_server = args.base_url or not os.environ.get("GAIA_BASE_URL", "").strip()
        if own_server and not args.no_lemonade_check:
            reached = _start_server(args.model, args.base_url, preload=False)
            vision = _vision_flags(args.model, reached or args.base_url)
        argv = chat_argv(binary, args, vision)
        _require_chat_flags(binary, argv)
        return run_program(argv)
    except KeyboardInterrupt:
        return 130
    except (HarnessLaunchError, PrintModeError, ValueError) as e:
        print(f"❌ gaia: {e}", file=sys.stderr)
        return 1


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


def require_cli_harness(name: str, python_hint: str = PYTHON_PRINT_HINT) -> None:
    """Raise unless this version can start native harness *name* from the command line."""
    from gaia.harnesses import HarnessUnavailableError, require_runnable

    try:
        require_runnable(name)
    except HarnessUnavailableError as e:
        raise HarnessLaunchError(
            f"{name} isn't available in this version of GAIA yet. Run `gaia -p` "
            f"for gaiacpp, the native agent, or {python_hint} for the "
            "Python agent."
        ) from e
    if name != "gaiacpp":
        raise HarnessLaunchError(
            f"{name} can't be started from the command line in this version of "
            f"GAIA. Run `gaia -p` for gaiacpp, or {python_hint}."
        )


def resolve_gaiacpp(python_hint: str = PYTHON_PRINT_HINT) -> Path:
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
        raise HarnessLaunchError(f"{e}\nOr run the Python agent: {python_hint}.") from e
    if binary is None:
        try:
            gaiacpp_fetch.asset_name()
        except PlatformError as e:
            raise HarnessLaunchError(
                "gaia runs gaiacpp, the native GAIA agent, and gaiacpp isn't "
                f"built for this kind of PC. Run the Python agent: {python_hint}."
            ) from e
        looked = ", ".join(str(p) for p in fetch.native_flagship_candidates())
        raise HarnessLaunchError(
            "gaia runs gaiacpp, the native GAIA agent, and it isn't installed "
            f"(looked in {looked}). Get it with `gaia agent-program download` or "
            "in the GAIA app's Settings, point "
            f"{fetch.NATIVE_FLAGSHIP_PATH_ENV} at a build of your own, or run the "
            f"Python agent: {python_hint}."
        )
    if _is_this_program(binary):
        raise HarnessLaunchError(
            f"gaiacpp resolves to {binary}, which is this gaia program, not the "
            f"native agent. Point {fetch.NATIVE_FLAGSHIP_PATH_ENV} at the real "
            "gaiacpp binary, or unset it."
        )
    return binary


def _program_env() -> Dict[str, str]:
    """This environment, with tool approval never granted by a ``.env`` file."""
    import gaia
    from gaia.agents.base.console import AUTO_APPROVE_ENV_VAR

    env = dict(os.environ)
    if gaia.pre_dotenv_env(AUTO_APPROVE_ENV_VAR) is None:
        env.pop(AUTO_APPROVE_ENV_VAR, None)
    return env


def run_program(argv: Sequence[str]) -> int:
    """Run *argv* on this terminal and return its exit code."""
    try:
        # pylint: disable-next=consider-using-with
        proc = subprocess.Popen(list(argv), env=_program_env())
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
        failure_kind,
        read_prompt,
    )

    output_format = args.print_output_format or "text"
    try:
        if args.print_prompt != READ_STDIN:
            read_prompt(args.print_prompt)
        require_cli_harness(harness)
        binary = resolve_gaiacpp()
        # gaiacpp only reaches the model server; gaia -p starts GAIA's own.
        vision: List[str] = []
        if not getattr(args, "print_other_server", False):
            reached = _start_server(args.print_model, args.base_url, preload=False)
            vision = vision_reader_switch(args, reached or args.base_url)
        return run_program(print_argv(binary, args, vision))
    except KeyboardInterrupt:
        return _emit_failure(output_format, "interrupted", code=130, kind="cancelled")
    except (HarnessLaunchError, PrintModeError, ValueError) as e:
        return _emit_failure(output_format, str(e), kind=failure_kind(e))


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
