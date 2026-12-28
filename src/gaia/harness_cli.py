# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``gaia -p`` and ``gaia --cli`` on gaiacpp, the native GAIA agent.

``gaia -p`` maps its flags onto ``gaiacpp -p``, hands over gaiacpp's other
``-p`` switches as typed, and runs the binary the apps run
(:func:`gaia.daemon.sidecars.fetch.verified_native_flagship`), by its path.
``--harness gaiapy`` preserves Python permission defaults. A flag gaiacpp can't honor,
a missing gaiacpp, or a harness this version can't run is an error naming the
fix; another harness never runs in its place.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

#: What ``gaia -p`` and ``gaia --cli`` run when ``--harness`` is not given.
CLI_DEFAULT_HARNESS = "gaiacpp"

#: The gaiacpp switches ``gaia -p`` hands over as typed, and whether each takes
#: a value. A switch gaia's own parser defines is gaia's and is not listed.
GAIACPP_PRINT_SWITCHES: Dict[str, bool] = {
    "--accept-edits": False,
    "--allow-dir": True,
    "--api-key-header": True,
    "--bare": False,
    "--claude-model": True,
    "--use-claude": False,
    "--ctx-size": True,
    "--debug": False,
    "--show-prompts": False,
    "--stats": False,
    "--show-stats": False,
    "--trace": False,
    "--deny-gated": False,
    "--effort": True,
    "--embedding-model": True,
    "--enable-3d-tools": False,
    "--enable-sd-edit-tools": False,
    "--feature-tier": True,
    "--image-model": True,
    "--index": True,
    "--library-document": True,
    "--chunk-size": True,
    "--chunk-overlap": True,
    "--mcp-tool-limit": True,
    "--max-chunks": True,
    "--max-indexed-files": True,
    "--max-total-chunks": True,
    "--watch": True,
    "--max-helpers": True,
    "--max-tokens": True,
    "--max-turn-seconds": True,
    "--no-audio-generation": False,
    "--no-browser": False,
    "--browser-timeout": True,
    "--browser-rate-limit-ms": True,
    "--no-documents": False,
    "--no-file-tools": False,
    "--no-final-check": False,
    "--no-full-model-server": False,
    "--no-image-generation": False,
    "--no-learned-skills": False,
    "--no-media": False,
    "--no-memory": False,
    "--no-resend-reasoning": False,
    "--no-scratchpad": False,
    "--no-step-list": False,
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
    "--stdio-questions": "requires an interactive --stdio client",
    "--api-request": "structured input for --stdio only",
    "--resend-reasoning-across-requests": "requires a live --stdio conversation",
    "--dev": "goes with --stdio",
    "--workspace": "goes with --stdio",
    "--browser-max-download-size": "saving downloads requires an interactive chat",
    "--filesystem-index-path": "bookmarks require an interactive chat or --stdio",
    "--scratchpad-db-path": "saved tables require an interactive chat or --stdio",
    "--history-file": "goes with --stdio",
    "--session-kind": "goes with --stdio",
    "--host": "goes with serve",
    "--port": "goes with serve",
    "--server-key-env": "goes with serve",
    "--allow-origin": "goes with serve",
    "--expose-tool-routes": "goes with serve",
    "--learning": "for the copy GAIA's background service runs",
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


def native_server_from_env(
    environ: Optional[Mapping[str, str]] = None,
) -> Optional[str]:
    """The explicit server in gaiacpp's environment, in native precedence order."""
    env = os.environ if environ is None else environ
    return env.get("GAIA_BASE_URL") or env.get("GAIA_CPP_BASE_URL") or None


def names_other_model_server(args) -> bool:
    """Whether this ``gaia -p`` run uses a model server other than GAIA's own.

    In gaiacpp's order: ``--base-url``, ``--provider``, ``GAIA_BASE_URL`` or
    ``GAIA_CPP_BASE_URL``, then the ``--config`` file. Call it before ``LEMONADE_BASE_URL`` is set
    from ``--base-url``, which would make every address look like another's.
    """
    if "--use-claude" in passed_switch_names(args):
        return True
    if args.base_url:
        from gaia.llm.lemonade_launcher import gaia_runs_lemonade

        return not gaia_runs_lemonade(args.base_url)
    providers = [v for name, v in _passed_switches(args) if name == "--provider"]
    if providers and providers[-1] != "lemonade":
        return True
    if native_server_from_env():
        return True
    if args.print_config:
        return _settings_file_names_server(args.print_config)
    return False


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
    switches = passed_switch_names(args)
    # Routed turns already enforce --deny-gated for either harness spelling.
    # Reject a contradictory grant instead of silently overriding the denial.
    if not (args.print_full_access or args.print_skip_permissions):
        switches = [flag for flag in switches if flag != "--deny-gated"]
    return [flag for flag, used in given if used] + switches


def saved_hybrid_setting(args) -> Optional[str]:
    """The config key that makes an unflagged ``gaia -p`` run ``hybrid``, if one does."""
    if args.print_model or os.environ.get("GAIA_MODEL_ID"):
        return None
    from gaia.config import GaiaConfig
    from gaia.llm.hybrid import is_hybrid_model

    config = GaiaConfig.load()
    setting = "last_model" if config.last_model else "default_model"
    return setting if is_hybrid_model(getattr(config, setting)) else None


def run_chose_reader(args) -> bool:
    """Whether the run names its own image reader, or its server or settings
    file isn't GAIA's, so GAIA picks none."""
    if args.print_config or getattr(args, "print_other_server", False):
        return True
    switches = {"--vision-model", "--no-vision", "--bare"}
    return bool(switches & set(passed_switch_names(args)))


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
    if run_chose_reader(args):
        return []
    return _vision_flags(args.print_model, base_url)


def _vision_flags(model, base_url):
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
    if args.print_verbose:
        argv.append("--verbose")
    if args.print_quiet:
        argv.append("--quiet")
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
        if args.print_harness == "gaiapy" and not os.getenv("GAIA_ALLOWED_PATHS"):
            # The legacy spelling only lifted approvals, not folder confinement.
            argv += ["--allow-dir", "."]
    elif args.print_harness == "gaiapy" and "--deny-gated" not in passed_switch_names(
        args
    ):
        # Check conflicts in gaiacpp after it also reads settings-file permissions.
        argv.append("--deny-gated")
    argv += passed_through(args)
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
            "for gaiacpp."
        ) from e
    if name != "gaiacpp":
        raise HarnessLaunchError(
            f"{name} can't be started from the command line in this version of "
            "GAIA. Run `gaia -p` for gaiacpp."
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
        raise HarnessLaunchError(str(e)) from e
    if binary is None:
        try:
            gaiacpp_fetch.asset_name()
        except PlatformError as e:
            raise HarnessLaunchError(
                "gaia runs gaiacpp, the native GAIA agent, and gaiacpp isn't "
                f"built for this kind of PC. {e}"
            ) from e
        looked = ", ".join(str(p) for p in fetch.native_flagship_candidates())
        raise HarnessLaunchError(
            "gaia runs gaiacpp, the native GAIA agent, and it isn't installed "
            f"(looked in {looked}). Get it with `gaia agent-program download` or "
            "in Settings › Models › Agent. To use your own build, point "
            f"{fetch.NATIVE_FLAGSHIP_PATH_ENV} at it."
        )
    if _is_this_program(binary):
        raise HarnessLaunchError(
            f"gaiacpp resolves to {binary}, which is this gaia program, not the "
            f"native agent. Point {fetch.NATIVE_FLAGSHIP_PATH_ENV} at the real "
            "gaiacpp binary, or unset it."
        )
    return binary


def native_command(argv: Sequence[str]) -> Tuple[List[str], Dict[str, str]]:
    """Prepare the same launch for terminal subprocesses and POSIX exec."""
    from gaia.daemon.sidecars.native_launch import prepare_launch

    try:
        return prepare_launch(argv)
    except ValueError as exc:
        raise HarnessLaunchError(str(exc)) from exc


def _explain_print_usage_error(argv: Sequence[str]) -> None:
    """Only probe a rejected command. Never retry the prompt with fewer restrictions."""
    from gaia.daemon.sidecars import fetch
    from gaia.daemon.sidecars.errors import PlatformError
    from gaia.daemon.sidecars.native_launch import launch_options
    from gaia.print_mode import _emit_failure

    options, _ = launch_options(argv)
    if "-p" not in options or "--deny-gated" not in options:
        return
    binary = Path(argv[0])
    try:
        if "--deny-gated" in fetch.native_flagship_flags(binary):
            return
    except (PlatformError, UnicodeDecodeError) as exc:
        print(
            f"gaia: could not check the installed gaiacpp options: {exc}",
            file=sys.stderr,
        )
        return

    # v0.28.2 exits at argument parsing, before it can print a JSON result.
    _emit_failure(
        options.get("--output-format", "text"),
        f"The gaiacpp at {binary} lacks --deny-gated, required for this run. "
        "Update it with `gaia agent-program download` or point GAIA_GAIACPP_PATH "
        "at a matching build.",
        code=2,
    )


def run_program(argv: Sequence[str]) -> int:
    """Run *argv* on this terminal and return its exit code."""
    command, env = native_command(argv)
    try:
        proc = subprocess.Popen(command, env=env)  # pylint: disable=consider-using-with
    except OSError as e:
        raise HarnessLaunchError(f"could not start {argv[0]}: {e}") from e
    try:
        code = proc.wait()
        if code == 2 and "--deny-gated" in argv:
            _explain_print_usage_error(argv)
        return code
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
        if args.print_attempts or args.print_hybrid:
            from gaia.print_mode import run

            return run(
                args.print_prompt,
                model="hybrid" if args.print_hybrid else args.print_model,
                output_format=output_format,
                verbose=args.print_verbose,
                max_steps=args.print_max_steps,
                skip_permissions=args.print_skip_permissions,
                full_access=args.print_full_access,
                base_url=args.base_url,
                attempts=args.print_attempts or 1,
                time_limit=args.print_time_limit,
                disallowed_tools=args.print_disallowed_tools or (),
                no_web=args.print_no_web,
                no_skills=args.print_no_skills,
                yes=args.print_yes,
                quiet=args.print_quiet,
                binary=binary,
                other_server=getattr(args, "print_other_server", False),
            )
        # gaiacpp only reaches the model server; gaia -p starts GAIA's own.
        vision: List[str] = []
        if not getattr(args, "print_other_server", False):
            from gaia.llm.lemonade_manager import LemonadeManager

            reached = _start_server(args.print_model, args.base_url, preload=False)
            busy = LemonadeManager.busy_notice()
            if busy:
                # Picking an image reader would wait out two more timeouts.
                if not run_chose_reader(args):
                    busy += (
                        " No image reader was chosen for this run, so any image "
                        "goes to the chat model. Pass --vision-model <id> to "
                        "choose one."
                    )
                print(f"⏳ gaia: {busy}", file=sys.stderr, flush=True)
            else:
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
        if args.base_url or not native_server_from_env():
            _start_server(None, args.base_url, preload=False)
        return run_program(interactive_argv(binary, args))
    except (HarnessLaunchError, PrintModeError) as e:
        print(f"❌ gaia: {e}", file=sys.stderr)
        return 1


def chat_argv(binary: Path, args, vision: Sequence[str] = ()) -> List[str]:
    """``gaiacpp`` for ``gaia chat``: an interactive session, or ``-p`` for ``--query``."""
    argv = [str(binary)]
    if args.use_claude:
        argv += ["--use-claude", "--claude-model", args.claude_model]
    elif args.model:
        argv += ["--model", args.model]
    argv += list(vision)
    if args.base_url:
        argv += ["--base-url", args.base_url]
    if args.chat_resume is not None:
        argv += ["--resume", args.chat_resume]
    for flag, paths in (
        ("--allow-dir", args.allowed_paths),
        ("--index", args.index),
        ("--library-document", args.library_document),
        ("--watch", args.watch),
    ):
        for path in paths or []:
            argv += [flag, path]
    if args.chunk_size != 500:
        argv += ["--chunk-size", str(args.chunk_size)]
    for flag, value in (
        ("--chunk-overlap", args.chunk_overlap),
        ("--max-chunks", args.max_chunks),
        ("--max-indexed-files", args.max_indexed_files),
        ("--max-total-chunks", args.max_total_chunks),
        ("--mcp-tool-limit", args.mcp_tool_limit),
        ("--max-steps", args.max_steps),
    ):
        if value is not None:
            argv += [flag, str(value)]
    if args.no_learned_skills:
        argv.append("--no-learned-skills")
    if args.show_prompts:
        argv.append("--show-prompts")
    if args.show_stats:
        argv.append("--stats")
    if args.trace:
        argv.append("--trace")
    if args.debug:
        argv.append("--debug")
    if args.query is not None and not args.list_tools:
        argv += ["-p", "--deny-gated", "--", args.query]
    return argv


def run_chat(args) -> int:
    """``gaia chat`` on a native harness. Unsupported flags are checked by the caller."""
    from gaia.gaiacpp_client import GaiacppError, Session
    from gaia.print_mode import PrintModeError, _start_server

    try:
        binary = resolve_gaiacpp()
        vision: List[str] = []
        # gaiacpp only reaches the model server; gaia chat starts GAIA's own.
        own_server = args.base_url or not native_server_from_env()
        if (
            not args.list_tools
            and not args.use_claude
            and own_server
            and not args.no_lemonade_check
        ):
            reached = _start_server(args.model, args.base_url, preload=False)
            vision = _vision_flags(args.model, reached or args.base_url)
        argv = chat_argv(binary, args, vision)
        if args.list_tools:
            with Session(binary=binary, args=argv[1:]) as session:
                session.list_tools()
            return 0
        return run_program(argv)
    except KeyboardInterrupt:
        return 130
    except (GaiacppError, HarnessLaunchError, PrintModeError, ValueError) as e:
        print(f"❌ gaia: {e}", file=sys.stderr)
        return 1
