# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``capture_skill`` for gaiacpp: the Python agent's own tool, served by the tool host.

Whether a captured skill is blocked is the Python skill audit's call, so
gaiacpp sends the capture here instead of keeping a second copy of the audit.
"""

from __future__ import annotations

import ipaddress
from types import SimpleNamespace
from typing import Any, Callable, Dict, List
from urllib.parse import urlsplit

from gaia.agents.tools.skill_library_tools import SkillLibraryToolsMixin

FAILED_VERIFICATION_KEY = "gaia/failed_verification"
WEB_OFF_KEY = "gaia/web_off"


def _off_this_pc(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    if host == "localhost":
        return False
    try:
        return not ipaddress.ip_address(host).is_loopback
    except ValueError:
        return True


class _CaptureAgent(SkillLibraryToolsMixin):
    """What ``capture_skill`` reads of the agent it runs for."""

    def __init__(self) -> None:
        self.config = SimpleNamespace()
        self.path_validator: Any = None
        self.current_session = None
        self._skills_failed_verification = (None, set())

    @property
    def skill_manager(self) -> Any:
        from gaia.skills.manager import SkillManager

        # Fresh each call, so a skill installed since the last one is seen.
        return SkillManager()

    def __getattr__(self, name: str) -> Any:
        raise AttributeError(
            f"'{name}' is not available to capture_skill in gaiacpp's tool host"
        )


class SkillCaptureHost:
    """Serve ``capture_skill``: it writes a skill, so every call asks first."""

    ASKS_FIRST = True

    def __init__(self, validator_for: Callable[[Dict[str, Any]], Any]) -> None:
        self._validator_for = validator_for
        self._agent = _CaptureAgent()
        self._tools: Dict[str, Dict[str, Any]] = {}
        self._web_off = False

    def load(self) -> None:
        from gaia.agents.base.tools import _TOOL_REGISTRY

        self._agent.register_skill_library_tools()
        entry = _TOOL_REGISTRY["capture_skill"]
        self._tools = {
            "capture_skill": {**entry, "function": self._guard(entry["function"])}
        }

    def _guard(self, capture: Callable[..., dict]) -> Callable[..., dict]:
        from gaia.skills.capture import _classify_source

        # The capture's own classifier decides what is a link, so no spelling of one slips past.
        def guarded(source: Any = "", name: str = "") -> dict:
            text = source if isinstance(source, str) else ""
            if (
                self._web_off
                and _classify_source(text) == "url"
                and _off_this_pc(text.strip())
            ):
                return {
                    "status": "error",
                    "error": "Web access is off, so GAIA didn't fetch that skill. A skill "
                    "pasted as text, or in a folder on this PC, can still be added.",
                }
            return capture(source=source, name=name)

        return guarded

    @property
    def tools(self) -> Dict[str, Dict[str, Any]]:
        return self._tools

    def prepare(self, meta: Dict[str, Any]) -> None:
        """Take this call's folders and failed hub installs from *meta*.

        Raises:
            ValueError: the failed-install list is not a list of names.
        """
        web_off = meta.get(WEB_OFF_KEY, False)
        if not isinstance(web_off, bool):
            raise ValueError(
                f"_meta['{WEB_OFF_KEY}'] must be true or false; got {web_off!r}."
            )
        failed: List[Any] = meta.get(FAILED_VERIFICATION_KEY, [])
        if not isinstance(failed, list) or not all(isinstance(n, str) for n in failed):
            raise ValueError(
                f"_meta['{FAILED_VERIFICATION_KEY}'] must be a list of skill names; "
                f"got {failed!r}."
            )
        validator = self._validator_for(meta)
        if validator is None:
            # Full access checks no folder, but GAIA_ALLOWED_PATHS still confines a local source.
            from pathlib import Path

            from gaia.security import PathValidator

            validator = PathValidator(
                allowed_paths=[str(Path.home())], interactive_check=lambda: False
            )
        self._agent.path_validator = validator
        self._agent._skills_failed_verification = (None, set(failed))
        self._web_off = web_off
