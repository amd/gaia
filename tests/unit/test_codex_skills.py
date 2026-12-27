# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Keep the Codex entry points synchronized with repository skills."""

import re
from pathlib import Path

import pytest
import yaml

from util.sync_codex_skills import MARKER, entries, sync

ROOT = Path(__file__).resolve().parents[2]


def test_codex_skill_parity():
    expected = dict(entries(ROOT))
    assert expected
    actual = {
        path
        for path in (ROOT / ".agents/skills").glob("*/SKILL.md")
        if MARKER in path.read_text(encoding="utf-8")
    }
    assert actual == set(expected), "Sync new skills and remove retired entries"
    for path, content in expected.items():
        assert (
            path.read_text(encoding="utf-8") == content
        ), f"{path} is stale. Run python util/sync_codex_skills.py"
        metadata = yaml.safe_load(content.split("---\n")[1])
        assert metadata["name"] == path.parent.name
        assert 0 < len(metadata["description"]) <= 1024
        for link in re.findall(r"\]\(([^)]+)\)", content):
            assert (path.parent / link).is_file(), (path, link)


def test_sync_preserves_handwritten_skill(tmp_path):
    source = tmp_path / ".claude/skills/example/SKILL.md"
    target = tmp_path / ".agents/skills/example/SKILL.md"
    source.parent.mkdir(parents=True)
    target.parent.mkdir(parents=True)
    source.write_text(
        "---\nname: example\ndescription: Example\n---\n", encoding="utf-8"
    )
    target.write_text("custom", encoding="utf-8")
    with pytest.raises(FileExistsError, match="hand-written"):
        sync(tmp_path)
    assert target.read_text(encoding="utf-8") == "custom"


@pytest.mark.parametrize(
    "header", ["name: other\ndescription: Example", "name: example", ""]
)
def test_invalid_source_prevents_partial_sync(tmp_path, header):
    first = tmp_path / ".claude/skills/alpha/SKILL.md"
    first.parent.mkdir(parents=True)
    first.write_text("---\nname: alpha\ndescription: Alpha\n---\n", encoding="utf-8")
    source = tmp_path / ".claude/skills/example/SKILL.md"
    source.parent.mkdir(parents=True)
    source.write_text(f"---\n{header}\n---\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid skill name"):
        sync(tmp_path)
    assert not (tmp_path / ".agents").exists()
