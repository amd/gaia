# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Developer mode: whether it is asked for, and whether this chat can use it.

Developer mode lets GAIA work on its own source. It is asked for in one of two
places, and runs only on a model that has passed GAIA's coding evals:

- **Asked for** by ``GAIA_DEVELOPER_MODE`` (``1`` or ``0``; set by
  ``--developer-mode``), else by ``developer_mode`` in ``~/.gaia/config.json``,
  which the Developer screens of the Agent UI and the terminal UI write.
- **Runs** only when the chat model is one of ``DEVELOPER_MODELS`` (DeepSeek
  served by Fireworks) with the engineering service installed. Anything else leaves the engineering skill
  and tools out, and :func:`resolve` says why so both apps can show it.
- **Who fixes** is ``developer_coder`` in the same file: GAIA itself, or the
  Claude Code CLI. The same two screens write it.

``tui/internal/ui/developer/gate.go`` mirrors :func:`is_developer_model`;
``tests/unit/test_developer_mode.py`` pins the two to the same cases.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional, Tuple

ENV_VAR = "GAIA_DEVELOPER_MODE"
SAVED_LAUNCH = "GAIA_DEVELOPER_MODE_FROM_SETTINGS"
CONFIG_KEY = "developer_mode"

#: Lemonade's prefix for a model Fireworks serves.
_PROVIDER_PREFIX = "fireworks."
#: Fireworks' own path for a model it serves itself, not another account's.
_FIREWORKS_PATH = "accounts/fireworks/models/"
#: The models developer mode runs on, by Fireworks name. A model joins this
#: list when it passes the ``gaia-fixes`` eval; the terminal UI's gate.go
#: carries the same names.
DEVELOPER_MODELS = frozenset({"deepseek-v4p1-flash-1214"})
#: What the apps offer to switch to for developer mode, not the Cloud default.
RECOMMENDED_MODEL = "fireworks.deepseek-v4p1-flash-1214"
# Ultra-fast serves the same evaluated Flash model on a separate route.
# Keep the normal chat selection independent of the coding worker.
ULTRAFAST_MODEL = (
    "fireworks.accounts/fireworks/routers/deepseek-v4p1-flash-1214-ultrafast"
)
REQUIRED_MODEL_LABEL = "DeepSeek on Fireworks"

#: Why developer mode is not running, for the apps to word.
BLOCKED_BY_MODEL = "model"
BLOCKED_BY_HARNESS = "harness"

#: Who does a fix: GAIA itself on a developer model, or the Claude Code CLI.
CODER_CONFIG_KEY = "developer_coder"
CODER_GAIA = "gaia"
CODER_CLAUDE_CODE = "claude-code"
CODERS = (CODER_GAIA, CODER_CLAUDE_CODE)
DEFAULT_CODER = CODER_GAIA
#: The model GAIA fixes on, when GAIA is the coder.
CODER_MODEL_CONFIG_KEY = "developer_coder_model"
#: Models offered for it: only those with a ``gaia-fixes`` result that clears
#: the bar in ``docs/plans/developer-mode.mdx``. Full Lemonade ids.
CODER_MODELS = (ULTRAFAST_MODEL, RECOMMENDED_MODEL)


def developer_path(model_id: Optional[str]) -> Optional[str]:
    """Resolve a supported id to the exact native Fireworks model or router path.

    Lemonade lists ``fireworks.deepseek-v4p1-flash-1214`` and also accepts
    ``fireworks.accounts/fireworks/models/deepseek-v4p1-flash-1214``. Another
    account's deployment of the same name is a different model. The router
    must match in full and is never inferred from a suffix.
    """
    name = (model_id or "").strip().lower()
    if name == ULTRAFAST_MODEL:
        return name[len(_PROVIDER_PREFIX) :]
    if not name.startswith(_PROVIDER_PREFIX):
        return None
    name = name[len(_PROVIDER_PREFIX) :]
    if name.startswith(_FIREWORKS_PATH):
        name = name[len(_FIREWORKS_PATH) :]
    return _FIREWORKS_PATH + name if name in DEVELOPER_MODELS else None


def is_developer_model(model_id: Optional[str]) -> bool:
    """True only for a supported Fireworks model or its exact Ultra-fast route."""
    return developer_path(model_id) is not None


def env_override(environ: Optional[Mapping[str, str]] = None) -> Optional[bool]:
    """``GAIA_DEVELOPER_MODE`` as on, off, or not set."""
    value = (os.environ if environ is None else environ).get(ENV_VAR)
    if value is None or value.strip() == "":
        return None
    if value.strip() == "1":
        return True
    if value.strip() == "0":
        return False
    raise ValueError(
        f"{ENV_VAR} must be 1 (on) or 0 (off). Unset it to use the "
        "Developer mode switch in Settings."
    )


def requested(environ: Optional[Mapping[str, str]] = None) -> Tuple[bool, bool]:
    """``(asked for, locked)``; locked means the environment decided it."""
    override = env_override(environ)
    # Native children need ENV_VAR to register tools. A launch from Settings
    # must still notice a later opt-out before serving another request.
    inherited = environ is None and os.environ.get(SAVED_LAUNCH) == "1"
    if override is not None and not (inherited and override):
        return override, True
    from gaia.config import GaiaConfig

    saved = GaiaConfig.load().developer_mode
    if not isinstance(saved, bool):
        raise ValueError(
            "developer_mode must be true or false. Run `gaia config set developer_mode false`."
        )
    return saved, False


def require(*, explicit: bool = False) -> None:
    """A launch locked off stays off, including for nested engineering commands."""
    if env_override() is False or not (explicit or is_requested()):
        raise PermissionError(
            "This action needs developer mode. Turn it on in Settings › Developer "
            "or pass --developer-mode. Unset GAIA_DEVELOPER_MODE=0 if locked off."
        )


def is_requested() -> bool:
    return requested()[0]


def interpreter() -> Optional[str]:
    """The trusted Python installation running the core, or the operator's explicit path."""
    explicit = os.environ.get("GAIA_ENGINEERING_PYTHON")
    if explicit:
        return (
            explicit
            if Path(explicit).is_absolute() and Path(explicit).is_file()
            else None
        )
    return None if getattr(sys, "frozen", False) else sys.executable


def launch_env() -> dict[str, str]:
    """Carry the saved switch through to this native session."""
    enabled, locked = requested()
    if not enabled:
        return {}
    python = interpreter()
    if python is None:
        return {}
    env = {ENV_VAR: "1", "GAIA_ENGINEERING_PYTHON": python}
    if not locked:
        env[SAVED_LAUNCH] = "1"
    return env


def check_coder(name: object) -> str:
    """*name* when it is a coder GAIA can run, else a ValueError naming them."""
    if name not in CODERS:
        raise ValueError(
            f"{CODER_CONFIG_KEY} must be one of {', '.join(CODERS)}. "
            "Choose one in Settings › Advanced, or with "
            f"`gaia config set {CODER_CONFIG_KEY} {DEFAULT_CODER}`."
        )
    return str(name)


def saved_coder() -> str:
    """The coder the Developer screens saved; ``DEFAULT_CODER`` when none was."""
    from gaia.config import GaiaConfig

    return check_coder(GaiaConfig.load().developer_coder)


def check_coder_model(model_id: object) -> str:
    """*model_id* when GAIA may fix on it, else a ValueError naming the choices."""
    if model_id not in CODER_MODELS:
        raise ValueError(
            f"{CODER_MODEL_CONFIG_KEY} must be one of {', '.join(CODER_MODELS)}. "
            "Choose one in Settings › Advanced, or with "
            f"`gaia config set {CODER_MODEL_CONFIG_KEY} {ULTRAFAST_MODEL}`."
        )
    return str(model_id)


def saved_coder_model() -> str:
    """Use the user's saved coding route, with Ultra-fast for new setups."""
    from gaia.config import GaiaConfig

    chosen = GaiaConfig.load().developer_coder_model
    return ULTRAFAST_MODEL if chosen is None else check_coder_model(chosen)


@dataclass(frozen=True)
class DeveloperMode:
    """Developer mode for one chat: asked for, and what stops it if anything."""

    requested: bool
    locked: bool
    #: ``""`` when nothing stops it, else ``BLOCKED_BY_MODEL`` / ``BLOCKED_BY_HARNESS``.
    blocked_by: str
    model: Optional[str]

    @property
    def active(self) -> bool:
        return self.requested and not self.blocked_by


def resolve(
    model_id: Optional[str],
    harness: str = "gaiacpp",
    environ: Optional[Mapping[str, str]] = None,
    asked: Optional[bool] = None,
) -> DeveloperMode:
    """Developer mode for a chat on *model_id* answered by *harness*.

    *asked* skips the environment and config lookup for a caller that already
    holds the answer (the agent, whose launch flag decided it).
    """
    if asked is None:
        asked, locked = requested(environ)
    else:
        locked = False
    blocked = ""
    if harness not in ("gaiacpp", "gaiapy") or not interpreter():
        blocked = BLOCKED_BY_HARNESS
    elif not is_developer_model(model_id):
        blocked = BLOCKED_BY_MODEL
    return DeveloperMode(bool(asked), locked, blocked, model_id)
