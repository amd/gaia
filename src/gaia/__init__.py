# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
GAIA - Generative AI Is Awesome

AMD's framework for running generative AI applications locally on AMD hardware.
"""

# Load environment variables from .env file BEFORE any other imports
# This ensures all SDK components respect .env configuration
import logging as _logging
import os as _os
import typing as _typing

# The REAL process environment, captured before ``.env`` is merged in.
_PRE_DOTENV_ENVIRON = dict(_os.environ)

# Before anything can load numpy: its OpenBLAS sizes its pool at load.
# pylint: disable-next=wrong-import-position
from gaia.blas_threads import cap_blas_threads as _cap_blas_threads  # noqa: E402

_cap_blas_threads()


def pre_dotenv_env(name: str) -> "_typing.Optional[str]":
    """Read a variable from the process environment as it was at startup.

    Security-sensitive opt-ins must use this instead of ``os.environ``: a
    ``.env`` file travels with a directory and is not a decision the operator
    made, so it must not be able to grant a permission (#2210 —
    ``GAIA_AUTO_APPROVE_TOOLS``). Everything else should keep reading
    ``os.environ``; configuring the rest through ``.env`` is intended.
    """
    return _PRE_DOTENV_ENVIRON.get(name)


def pre_dotenv_environ() -> "_typing.Dict[str, str]":
    """A copy of the whole startup environment, before ``.env`` was merged in.

    For spawning a process whose startup files must be the operator's own, not
    a project directory's.
    """
    return dict(_PRE_DOTENV_ENVIRON)


# pylint: disable=wrong-import-position
from gaia.env import load_env  # noqa: E402

load_env()

# Warn loudly when a ``.env`` tried to grant unattended tool approval. The
# guarantee comes from ``pre_dotenv_env`` above, not from scrubbing — several
# modules call ``load_env()`` again on import, which would re-inject it.
# Keep the name in sync with ``gaia.agents.base.console.AUTO_APPROVE_ENV_VAR``
# (a unit test pins this).
_AUTO_APPROVE_TOOLS_VAR = "GAIA_AUTO_APPROVE_TOOLS"
if (
    _AUTO_APPROVE_TOOLS_VAR in _os.environ
    and _AUTO_APPROVE_TOOLS_VAR not in _PRE_DOTENV_ENVIRON
):
    _logging.getLogger(__name__).warning(
        "Ignoring %s from a .env file — unattended approval of confirmation-gated "
        "tools must come from the process environment, not a project file.",
        _AUTO_APPROVE_TOOLS_VAR,
    )

# pylint: disable=wrong-import-position
from gaia.env import report_guard_weakening_switches  # noqa: E402

report_guard_weakening_switches()

if _typing.TYPE_CHECKING:
    from gaia.agents.base import Agent, MCPAgent, tool  # noqa: F401
    from gaia.database import DatabaseAgent, DatabaseMixin  # noqa: F401
    from gaia.utils import (  # noqa: F401
        FileChangeHandler,
        FileWatcher,
        FileWatcherMixin,
    )

# Loaded on first use, so a process that only needs one subpackage (the daemon)
# doesn't carry the agent framework.
_LAZY = {
    "Agent": "gaia.agents.base",
    "MCPAgent": "gaia.agents.base",
    "tool": "gaia.agents.base",
    "DatabaseAgent": "gaia.database",
    "DatabaseMixin": "gaia.database",
    "FileChangeHandler": "gaia.utils",
    "FileWatcher": "gaia.utils",
    "FileWatcherMixin": "gaia.utils",
}


def __getattr__(name):
    if name in _LAZY:
        import importlib  # pylint: disable=import-outside-toplevel

        return getattr(importlib.import_module(_LAZY[name]), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "Agent",
    "DatabaseAgent",
    "DatabaseMixin",
    "FileChangeHandler",
    "FileWatcher",
    "FileWatcherMixin",
    "MCPAgent",
    "tool",
]
