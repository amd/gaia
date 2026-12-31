# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Which kinds of skill package GAIA offers to add from a file.

GAIA offers what it tests: instructions, Python scripts, and a command-line program
the instructions drive. A package with anything else is refused with the reason,
unless ``experimental_skill_shapes`` is on; then it is added and tagged "Untested".
"""

from __future__ import annotations

from pathlib import Path

from gaia.skills.format import SKILL_TOOLS_FILENAME, Skill
from gaia.skills.safety import Material

#: Each kind GAIA hasn't tested, as a person reads it after "This skill ...".
UNTESTED = {
    "tools": "adds its own tools to GAIA",
    "native": "ships a ready-built program",
    "other_scripts": "runs scripts that aren't Python",
}


def untested_shapes(skill: Skill, material: Material) -> list[str]:
    """The keys of :data:`UNTESTED` that describe *skill*."""
    found = []
    if skill.gaia.tools or any(f.path == SKILL_TOOLS_FILENAME for f in material.files):
        found.append("tools")
    if any(f.rule_id == "package.native_code" for f in material.findings):
        found.append("native")
    if any(
        f.is_script and Path(f.path).suffix.lower() not in (".py", ".pyw")
        for f in material.files
    ):
        found.append("other_scripts")
    return found


def refuse_untested(shapes: list[str]) -> str:
    """Why a package with *shapes* isn't added while the setting is off."""
    reasons = " and ".join(UNTESTED[s] for s in shapes)
    return (
        f"This skill {reasons}, which GAIA hasn't tested yet. To add it anyway, run "
        "`gaia config set experimental_skill_shapes true`."
    )


__all__ = ["UNTESTED", "refuse_untested", "untested_shapes"]
