# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Error types for the skills runtime.

Every error names three things (GAIA's fail-loudly rule): *what failed*, *what
the caller should do*, and *where to look next*. Callers that catch these are
expected to surface the message verbatim — never to substitute a default.
"""

from __future__ import annotations

DOCS_URL = "https://amd-gaia.ai/docs/spec/agent-skills"
FORMAT_DOCS_URL = "https://amd-gaia.ai/docs/plans/skill-format"


class SkillError(Exception):
    """Base class for every skills-runtime failure.

    Keep the full diagnosis in the exception for CLI users and logs. Supply
    an app message when the remedy needs a terminal or a separate approval.
    """

    def __init__(self, *args: object, app_message: str | None = None):
        super().__init__(*args)
        self.app_message = app_message


class SkillValidationError(SkillError):
    """A ``SKILL.md`` is malformed, incomplete, or contradicts its ``tools.py``.

    Raised before anything is registered so a rejected skill never leaves a
    partial load behind.
    """


class SkillNotFoundError(SkillError):
    """No skill of that name exists in any discovery root."""


class SkillSetError(SkillError):
    """A skill set was requested that the agent does not declare.

    Never downgraded to the default set — selecting the wrong capability bundle
    silently is worse than not launching.
    """


class SkillDriftError(SkillError):
    """An installed skill no longer matches what ``skill-lock.json`` recorded.

    Raised only for a signature-backed install (``community`` / ``verified``):
    those bytes were attested at install time, so serving different ones under
    the same tier badge would make the signature meaningless. Unattested skills
    warn instead — see :mod:`gaia.skills.drift`.
    """


class SkillUnavailableError(SkillError):
    """The skill needs tools this agent's model is not offered.

    A small model is not given features it fails (``gaia.agents.base.model_features``);
    a skill built on one of them would load and then call tools that are not there.
    """


class SkillPermissionError(SkillError):
    """The skill declares a permission this phase cannot honor.

    Phase 1 bridges only connector-backed domains (``network``, ``mcp``). A
    local-capability domain (``filesystem``, ``shell``, ``database``,
    ``desktop``, ``env``) needs the Phase 2 sandbox, so the skill is refused
    outright rather than loaded without enforcement.
    """
