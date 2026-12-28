# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""What every launcher of ``gaiacpp`` hands it: the flags GAIA's settings ask for, and its environment.

The daemon and messaging bridge use the individual helpers. Terminal, SDK and
compatibility launches merge those defaults with the caller's own options.
"""

import json
import logging
import os
import re
import stat
import sys
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from gaia.daemon.sidecars import fetch
from gaia.harness_cli import GAIACPP_PRINT_SWITCHES, native_server_from_env

# parseArgs in cpp/agents/gaiacpp/main.cpp consumes the next argument of
# these switches even when it looks like a second switch. Include the
# switches the terminal already classifies, plus SDK and other native modes.
_TAKES_VALUE = {name for name, takes in GAIACPP_PRINT_SWITCHES.items() if takes} | {
    "-m",
    "--model",
    "--base-url",
    "--api-key-env",
    "--native-tools",
    "--prompt-file",
    "--append-system-prompt",
    "--append-system-prompt-file",
    "--browser-max-download-size",
    "--filesystem-index-path",
    "--scratchpad-db-path",
    "--history-file",
    "--session-kind",
    "--resume",
    "--json-schema",
    "--output-format",
    "--time-limit",
    "--max-minutes",
    "--max-steps",
    "--cwd",
    "--mcp-config",
    "--config",
    "--disallowed-tools",
    "--allowed-tools",
    "--max-turn-tokens",
    "--host",
    "--port",
    "--server-key-env",
    "--allow-origin",
}


def helper_env(*, use_saved: bool = True) -> Dict[str, str]:
    """Pass explicit interpreter paths for trusted, installed GAIA services."""
    from gaia import developer_mode, frozen

    env = developer_mode.launch_env() if use_saved else {}
    host = frozen.core_executable if frozen.is_frozen() else sys.executable
    if host:
        env["GAIA_DATA_PYTHON"] = host
        env["GAIA_MEDIA_PYTHON"] = host
        env["GAIA_MAIL_PYTHON"] = host
        env["GAIA_SKILL_PYTHON"] = host
    if host and not frozen.is_frozen():
        from gaia.browser.driver import installed

        if installed():
            env["GAIA_BROWSER_PYTHON"] = host
    if sys.platform == "linux" and not frozen.is_frozen():
        env["GAIA_WORKSPACE_PYTHON"] = sys.executable
    return env


def settings_flags(
    binary: Path,
    *,
    profile: Optional[Path] = None,
    environ: Optional[Mapping[str, str]] = None,
) -> Tuple[List[str], Tuple[str, ...]]:
    """The flags for the saved settings, and the features *binary* is too old to turn off.

    Raises:
        ValueError, GaiaConfigError, PlatformError: a setting can't be read, or
            the binary can't be asked which flags it takes.
    """
    from gaia import harness_modes
    from gaia.agents.base.model_features import tier_override
    from gaia.config import GaiaConfig

    argv: List[str] = []
    if profile is None:
        tier, locked = tier_override()
        # When locked, gaiacpp reads GAIA_FEATURE_TIER itself.
        if tier and not locked:
            argv.extend(["--feature-tier", tier])
        setup = harness_modes.current()
    else:
        # An isolated SDK profile supplies its own saved restrictions. With
        # no saved mode, leave the native defaults alone. Applying the Python
        # host's automatic low-RAM mode here can disable an SDK's memory.
        from gaia import developer_mode
        from gaia.agents.base.model_features import saved_tier

        cfg = GaiaConfig.load(profile)
        env = os.environ if environ is None else environ
        if cfg.feature_tier is not None and not env.get("GAIA_FEATURE_TIER"):
            override = developer_mode.env_override(env)
            requested = cfg.developer_mode if override is None else override
            if requested:
                argv.extend(["--feature-tier", saved_tier(cfg.feature_tier)])
        setup = harness_modes.resolve(cfg.harness_mode or "full", cfg.harness_parts)
    flags, left_on = harness_modes.gaiacpp_flags(setup), ()
    if flags:
        flags, left_on = harness_modes.gaiacpp_flags_it_takes(
            setup, fetch.native_flagship_flags(binary)
        )
    argv.extend(flags)
    return argv, tuple(left_on)


def external_key_env(
    target_url: Optional[str] = None, *, environ: Optional[Mapping[str, str]] = None
) -> Dict[str, str]:
    """The saved key of the user's own Lemonade, for gaiacpp to send it.

    gaiacpp can't read GAIA's credential store, and sends ``LEMONADE_API_KEY``
    only to a loopback server or the one ``LEMONADE_BASE_URL`` names, so the
    address goes with the key.

    Raises:
        LemonadeChoiceError: the saved server or its key can't be read.
    """
    from gaia.llm.lemonade_choice import (
        external_api_key,
        external_lemonade_url,
        external_mode_active,
    )

    env = os.environ if environ is None else environ
    own_export = env.get("GAIA_LEMONADE_EMBEDDED", "").strip() == "1"
    if env.get("LEMONADE_API_KEY", "").strip() and not own_export:
        return {}  # the user's own key wins, as in resolve_lemonade_api_key
    if env.get("GAIA_API_KEY", "").strip():
        return {}
    if not target_url and not external_mode_active():
        return {}
    url = external_lemonade_url()
    if not url:
        return {}
    # external_api_key compares the complete normalized URL before touching
    # the credential store, including the port and any path prefix.
    key = external_api_key(target_url or native_server_from_env(env) or url)
    if not key:
        return {}
    return {
        "LEMONADE_BASE_URL": url,
        "LEMONADE_API_KEY": key,
        "GAIA_LEMONADE_EMBEDDED": "",
    }


def _launch_options(argv: Sequence[str]) -> Tuple[Dict[str, str], int]:
    """Return the switches and where defaults can go before the prompt."""
    options = {}
    i = 1
    while i < len(argv) and argv[i] != "--":
        name, equal, value = argv[i].partition("=")
        i += 1
        if not name.startswith("-"):
            continue
        if not equal and name in _TAKES_VALUE:
            if i == len(argv):
                raise ValueError(f"{name} needs a value")
            value = argv[i]
            i += 1
        if name == "--api-key" or (
            name == "--base-url" and urlsplit(value).username is not None
        ):
            raise ValueError(
                "Keep credentials out of the command line. Pass --api-key-env "
                "with the name of a variable holding the key."
            )
        options[name] = value
    return options, i


# Native environment selectors trim ASCII whitespace only (cpp/src/text_util.h).
_NATIVE_SPACE = " \t\r\n\f\v"


def _child_path(name: str, env: Mapping[str, str]) -> Optional[Path]:
    # Mirror cpp/src/path_utils.h against the child's environment. The parent
    # can be running other sessions, so do not swap os.environ for expandvars.
    raw = env.get(name, "").strip(_NATIVE_SPACE)
    windows = sys.platform == "win32"
    home = env.get("USERPROFILE" if windows else "HOME", "").strip(_NATIVE_SPACE)
    if home and (raw == "~" or raw.startswith(("~/", "~" + os.sep))):
        raw = os.path.join(home, raw[1:].lstrip("/\\" if windows else "/"))

    def variable(match: re.Match) -> str:
        token = match[0]
        if token in ("%%", "$$"):
            return token[0]
        if token.startswith("'"):
            return token
        if token.startswith("${"):
            if not token.endswith("}"):
                return token
            key = token[2:-1]
        elif token.startswith("%"):
            if not token.endswith("%"):
                return token
            key = token[1:-1]
        else:
            key = token[1:]
        return env.get(key.upper() if windows else key, token)

    # On Windows preserve single-quoted strings and process escapes in the
    # same pass as variable references, including a hyphen in a bare name.
    pattern = r"\$\{[^}]*\}?|\$\w+"
    if windows:
        pattern = r"'[^']*'?|%%|\$\$|%[^%]*%?|\$\{[^}]*\}?|\$[\w-]+"
    expanded = re.sub(pattern, variable, raw, flags=re.ASCII)
    return Path(expanded) if expanded else None


def _native_settings(
    options: Mapping[str, str], env: Mapping[str, str]
) -> Optional[dict]:
    """Mirror gaiacpp's defaultConfigPath. An unreadable file is not a safe key target."""
    switch = env.get("GAIACPP_ISOLATED", "").strip(_NATIVE_SPACE).lower()
    isolated = switch in ("1", "true", "yes", "on")
    home = _child_path("GAIA_HOME", env) if isolated else None
    if (isolated and home is None) or (
        not isolated and switch not in ("", "0", "false", "no", "off")
    ):
        # gaiacpp reports the invalid isolation setting itself. Do not
        # consult the user's file or resolve a saved server credential.
        return None
    explicit = options.get("--config")
    selected = explicit or env.get("GAIACPP_CONFIG")
    if selected:
        path = Path(selected)
    elif home is not None:
        path = home / "gaiacpp.json"
    else:
        if sys.platform == "win32":
            base = env.get("APPDATA")
        else:
            base = env.get("XDG_CONFIG_HOME")
            if not base and env.get("HOME"):
                base = os.path.join(env["HOME"], ".config")
        if not base:
            return {}
        path = Path(base) / "gaiacpp" / "config.json"
    # gaiacpp changes directory before opening the settings file.
    if not path.is_absolute() and options.get("--cwd"):
        path = Path(options["--cwd"]) / path
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            return None
        settings = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        # GAIACPP_CONFIG selects an optional default. --config is required.
        return None if explicit else {}
    except (OSError, ValueError):
        # gaiacpp reports the file and parse error. Do not supply credentials.
        return None
    return settings if isinstance(settings, dict) else None


def _alternate_profile(
    options: Mapping[str, str], env: Mapping[str, str]
) -> Optional[Path]:
    """Return the child's config path when gaia.config's cached profile is unsafe."""
    from gaia import config

    home_var = "USERPROFILE" if sys.platform == "win32" else "HOME"
    home = env.get(home_var, "").strip(_NATIVE_SPACE)
    cwd = Path(options.get("--cwd") or ".")

    def path(name: str) -> Optional[Path]:
        value = _child_path(name, env)
        return cwd / value if value is not None else None

    directory = path("GAIA_CONFIG_DIR") or path("GAIA_HOME")
    if directory is None:
        directory = (
            config.default_gaia_home()
            if home == os.environ.get(home_var, "")
            else config.default_gaia_home(cwd / home)
        )
    profile = path("GAIA_CONFIG_FILE") or directory / "config.json"
    # A long-lived SDK caller may change os.environ after gaia.config was
    # imported. Check both the cached paths and explicit child overrides.
    if directory != config.GAIA_CONFIG_DIR or profile != config.GAIA_CONFIG_FILE:
        return profile
    for name in (
        "GAIA_HOME",
        "GAIA_CONFIG_DIR",
        "GAIA_CONFIG_FILE",
        "HOME",
        "USERPROFILE",
    ):
        if env.get(name) != os.environ.get(name):
            return profile
    return None


def _saved_flags(
    binary: Path,
    options: Mapping[str, str],
    env: Mapping[str, str],
    settings: dict,
    profile: Optional[Path],
) -> List[str]:
    """Keep saved switches only where the caller did not choose the feature."""
    flags, unsupported = settings_flags(binary, profile=profile, environ=env)
    if unsupported:
        logging.getLogger(__name__).warning(
            "This gaiacpp cannot turn off %s. Update it with gaia init.",
            ", ".join(unsupported),
        )
    skip = set(options)
    if "featureTier" in settings or env.get("GAIA_FEATURE_TIER"):
        skip.add("--feature-tier")
    if "maxHelpers" in settings or env.get("GAIA_MAX_HELPERS"):
        skip.add("--max-helpers")
    if "--vision-model" in options:
        skip.add("--no-vision")
    if {"--index", "--watch", "--library-document", "--embedding-model"}.intersection(
        options
    ):
        skip.add("--no-documents")
    if "--image-model" in options or "--transcribe-model" in options:
        skip.add("--no-media")
    defaults = []
    pending = iter(flags)
    for flag in pending:
        values = [next(pending)] if flag in ("--feature-tier", "--max-helpers") else []
        if flag not in skip:
            defaults.extend([flag, *values])
    return defaults


def _saved_key(
    options: Mapping[str, str], env: Mapping[str, str], settings: dict
) -> Dict[str, str]:
    """Only give the saved Lemonade credential to the matching endpoint."""
    if (
        "--use-claude" in options
        or "--api-key-env" in options
        or options.get("--provider", "lemonade") != "lemonade"
        or settings.get("provider", "lemonade") != "lemonade"
        or "apiKey" in settings
        or "apiKeyEnv" in settings
        or env.get("GAIA_API_KEY")
        or env.get("GAIA_CPP_BASE_URL")
        or (env.get("LEMONADE_API_KEY") and env.get("GAIA_LEMONADE_EMBEDDED") != "1")
    ):
        return {}
    target = (
        options.get("--base-url") or env.get("GAIA_BASE_URL") or settings.get("baseUrl")
    )
    if target:
        return external_key_env(target, environ=env) if isinstance(target, str) else {}
    # An SDK overlay is invisible to external_mode_active(), which consults
    # the parent environment. Check the child's explicit address instead.
    address = env.get("LEMONADE_BASE_URL")
    if address != os.environ.get("LEMONADE_BASE_URL"):
        return external_key_env(address, environ=env) if address else {}
    return external_key_env(environ=env)


def prepare_launch(
    argv: Sequence[str], extra: Optional[Mapping[str, str]] = None
) -> Tuple[List[str], Dict[str, str]]:
    """Compose a native child command without mutating the parent's settings or environment."""
    from gaia.config import GaiaConfigError
    from gaia.daemon.sidecars.errors import PlatformError
    from gaia.env import child_env

    command = list(argv)
    overrides = dict(extra or {})
    if sys.platform == "win32":
        # Windows child environments are case-insensitive, including SDK overlays.
        overrides = {key.upper(): value for key, value in overrides.items()}
    if command[1:2] == ["--host"]:
        # The authenticated compatibility HTTP server needs its own token.
        for name in ("GAIA_GAIA_SIDECAR_TOKEN", "GAIA_GAIA_SIDECAR_TOKEN_FILE"):
            if name in os.environ:
                overrides.setdefault(name, os.environ[name])
    try:
        env = child_env(overrides)
        options, index = _launch_options(command)
        profile = _alternate_profile(options, env)
        if profile is not None:
            for name in (
                "GAIA_API_KEY",
                "LEMONADE_API_KEY",
                "GAIA_DEVELOPER_MODE",
                "GAIA_ENGINEERING_PYTHON",
                "GAIA_AUTO_APPROVE_TOOLS",
            ):
                if name not in overrides:
                    env.pop(name, None)
        helpers = helper_env(use_saved=profile is None)
        env.update({k: v for k, v in helpers.items() if k not in overrides})
        settings = _native_settings(options, env)
        if (
            settings is not None
            and "--host" in options
            and any(
                env.get(name)
                for name in ("GAIA_GAIA_SIDECAR_TOKEN", "GAIA_GAIA_SIDECAR_TOKEN_FILE")
            )
            and not {"--stdio", "-p", "--print"}.intersection(options)
        ):
            # The authenticated sidecar reads only the role and tool policy
            # from the native file. Its model and server come from GAIA.
            settings = {}
        # The native file may be unreadable. Never let that lift a saved
        # restriction, even when we cannot determine a safe key target.
        defaults = _saved_flags(Path(command[0]), options, env, settings or {}, profile)
        command[index:index] = defaults
        # An API listener masks its own GAIA_API_KEY with an empty value.
        # The model server's key remains eligible for its own endpoint.
        if (
            settings is not None
            and profile is None
            and "LEMONADE_API_KEY" not in overrides
        ):
            env.update(_saved_key(options, env, settings))
    except (GaiaConfigError, PlatformError) as exc:
        raise ValueError(f"Cannot apply GAIA settings: {exc}") from exc
    return command, env
