# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""What every launcher of ``gaiacpp`` hands it: the flags GAIA's settings ask for, and its environment.

The daemon and messaging bridge use the individual helpers. Terminal, SDK and
compatibility launches merge those defaults with the caller's own options.
"""

import json
import logging
import os
import sys
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from gaia.daemon.sidecars import fetch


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


def settings_flags(binary: Path) -> Tuple[List[str], Tuple[str, ...]]:
    """The flags for the saved settings, and the features *binary* is too old to turn off.

    Raises:
        ValueError, GaiaConfigError, PlatformError: a setting can't be read, or
            the binary can't be asked which flags it takes.
    """
    from gaia import harness_modes
    from gaia.agents.base.model_features import tier_override

    argv: List[str] = []
    tier, locked = tier_override()
    # When GAIA_FEATURE_TIER is set (locked), gaiacpp reads it itself, so it keeps precedence.
    if tier and not locked:
        argv.extend(["--feature-tier", tier])
    setup = harness_modes.current()
    flags, left_on = harness_modes.gaiacpp_flags(setup), ()
    if flags:
        flags, left_on = harness_modes.gaiacpp_flags_it_takes(
            setup, fetch.native_flagship_flags(binary)
        )
    argv.extend(flags)
    return argv, tuple(left_on)


def external_key_env(target_url: Optional[str] = None) -> Dict[str, str]:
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

    own_export = os.environ.get("GAIA_LEMONADE_EMBEDDED", "").strip() == "1"
    if os.environ.get("LEMONADE_API_KEY", "").strip() and not own_export:
        return {}  # the user's own key wins, as in resolve_lemonade_api_key
    if os.environ.get("GAIA_API_KEY", "").strip():
        return {}
    if not target_url and not external_mode_active():
        return {}
    url = external_lemonade_url()
    if not url:
        return {}
    # external_api_key compares the complete normalized URL before touching
    # the credential store, including the port and any path prefix.
    key = external_api_key(target_url or os.environ.get("GAIA_BASE_URL") or url)
    if not key:
        return {}
    return {
        "LEMONADE_BASE_URL": url,
        "LEMONADE_API_KEY": key,
        "GAIA_LEMONADE_EMBEDDED": "",
    }


def _launch_options(argv: Sequence[str]) -> Dict[str, str]:
    """Find explicit native switches without interpreting a -p prompt as flags."""
    words = argv[1:]
    if len(words) >= 2 and words[-2] == "--":
        words = words[:-2]
    options = {}
    for i, word in enumerate(words):
        if word.startswith("--"):
            name, equal, value = word.partition("=")
            if not equal and i + 1 < len(words):
                value = words[i + 1]
            if name == "--api-key" or (
                name == "--base-url" and urlsplit(value).username is not None
            ):
                raise ValueError(
                    "Keep credentials out of the command line. Pass --api-key-env "
                    "with the name of a variable holding the key."
                )
            options[name] = value
    return options


def _native_settings(
    options: Mapping[str, str], env: Mapping[str, str]
) -> Optional[dict]:
    """Mirror gaiacpp's defaultConfigPath. An unreadable file is not a safe key target."""
    explicit = options.get("--config") or env.get("GAIACPP_CONFIG")
    if explicit:
        path = Path(explicit)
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
    if not explicit and not path.exists():
        return {}
    try:
        if not path.is_file():
            return None
        settings = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        # gaiacpp reports the file and parse error. Do not supply credentials.
        return None
    return settings if isinstance(settings, dict) else None


def _saved_flags(
    binary: Path, options: Mapping[str, str], env: Mapping[str, str], settings: dict
) -> List[str]:
    """Keep saved switches only where the caller did not choose the feature."""
    flags, unsupported = settings_flags(binary)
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
    if {"--index", "--watch", "--embedding-model"}.intersection(options):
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
    from gaia import config

    # A long-lived SDK caller can switch homes in os.environ after importing
    # gaia.config. Never read a secret using that module's stale profile.
    directory = config.env_path(env.get("GAIA_CONFIG_DIR")) or config.gaia_home()
    path = config.env_path(env.get("GAIA_CONFIG_FILE")) or directory / "config.json"
    if directory != config.GAIA_CONFIG_DIR or path != config.GAIA_CONFIG_FILE:
        return {}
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
        return external_key_env(target) if isinstance(target, str) else {}
    # An SDK overlay is invisible to external_mode_active(), which consults
    # the parent environment. Check the child's explicit address instead.
    address = env.get("LEMONADE_BASE_URL")
    if address != os.environ.get("LEMONADE_BASE_URL"):
        return external_key_env(address) if address else {}
    return external_key_env()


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
        # An isolated SDK child reads its own configuration. Never copy a
        # setting or key from the Python process's profile into that child.
        options = _launch_options(command)
        use_saved = True
        for name in (
            "GAIA_HOME",
            "GAIA_CONFIG_DIR",
            "GAIA_CONFIG_FILE",
            "HOME",
            "USERPROFILE",
        ):
            value = env.get(name)
            # gaiacpp changes directory before resolving relative profiles.
            if value != os.environ.get(name) or (
                options.get("--cwd") and value and not Path(value).is_absolute()
            ):
                use_saved = False
                break
        helpers = helper_env(use_saved=use_saved)
        env.update({k: v for k, v in helpers.items() if k not in overrides})
        if not use_saved:
            return command, env
        settings = _native_settings(options, env)
        if settings is not None:
            defaults = _saved_flags(Path(command[0]), options, env, settings)
            # Keep the mode first and the prompt after its trailing delimiter.
            index = len(command) - 2 if command[-2:-1] == ["--"] else len(command)
            command[index:index] = defaults
            if "LEMONADE_API_KEY" not in overrides and "GAIA_API_KEY" not in overrides:
                env.update(_saved_key(options, env, settings))
    except (GaiaConfigError, PlatformError) as exc:
        raise ValueError(f"Cannot apply GAIA settings: {exc}") from exc
    return command, env
