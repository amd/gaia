# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""gaiacpp reads and writes ``skill-lock.json`` exactly as the Python agent does.

Both agents share ``~/.gaia/skills``, so a skill either one installs must load
in the other. This file is the Python half: it installs the signed bundle in
``tests/fixtures/skill_lock/`` through the real hub install path and holds the
committed ``skill-lock.json`` to what that writes. ``cpp/tests/test_skill_library.cpp``
and ``cpp/tests/test_skill_signing.cpp`` hold gaiacpp to the same files.

Regenerate after a deliberate change to the lock format or the ceilings::

    GAIA_WRITE_FIXTURES=1 python -m pytest tests/unit/test_cpp_skill_lock_fixture.py
"""

import hashlib
import io
import json
import os
import shutil
import zipfile
from pathlib import Path

import pytest

from gaia.skills.audit.findings import AUDIT_ENGINE, content_digest
from gaia.skills.errors import SkillDriftError
from gaia.skills.install import install_skill
from gaia.skills.lock import LOCK_FILENAME
from gaia.skills.manager import SkillManager
from gaia.skills.permissions import DOMAIN_LEVELS
from gaia.skills.tiers import _CEILINGS, TIER_ORDER

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "skill_lock"
BUNDLE = FIXTURE / "bundle" / "lock-demo"
NAME = "lock-demo"
VERSION = "1.0.0"
HUB = "https://hub.test"

# Different on every install, so the committed copy holds fixed stand-ins.
FIXED = {
    "installed_at": "2026-01-01T00:00:00+00:00",
    "path": "/home/gaia/.gaia/skills/lock-demo",
}
# The archive is zipped per run; its hash is checked against that run's bytes.
PER_RUN = (*FIXED, "artifact_sha256")


def _install(tmp_path):
    """Install the fixture bundle from a stand-in hub; returns (root, manager, sha)."""
    root = tmp_path / "skills"
    root.mkdir()
    shutil.copy(FIXTURE / "trust" / "trusted-keys.json", root / "trusted-keys.json")

    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        for path in sorted(BUNDLE.rglob("*")):
            if path.is_file():
                archive.write(path, f"{NAME}/{path.relative_to(BUNDLE).as_posix()}")
    artifact = packed.getvalue()
    sha = hashlib.sha256(artifact).hexdigest()
    filename = f"{NAME}-{VERSION}.zip"
    manifest = {
        "name": NAME,
        "latest_version": VERSION,
        "versions": {VERSION: {"artifact": {"filename": filename, "sha256": sha}}},
    }
    served = {
        f"{HUB}/skills/{NAME}/manifest.json": json.dumps(manifest).encode(),
        f"{HUB}/skills/{NAME}/{VERSION}/SKILL.md": (BUNDLE / "SKILL.md").read_bytes(),
        f"{HUB}/skills/{NAME}/{VERSION}/{filename}": artifact,
    }
    manager = SkillManager(user_skills_root=root, include_claude_roots=False)
    install_skill(NAME, manager=manager, base_url=HUB, fetcher=served.__getitem__)
    return root, manager, sha


def _ceilings():
    return {
        "tiers": list(TIER_ORDER),
        "ceilings": {
            tier: None if allowed is None else sorted(allowed)
            for tier, allowed in _CEILINGS.items()
        },
        "grants": sorted(
            f"{domain}:{level}"
            for domain, levels in DOMAIN_LEVELS.items()
            for level in levels
            if level != "none"
        ),
    }


def _write(path, document):
    path.write_bytes((json.dumps(document, indent=2) + "\n").encode("utf-8"))


def test_python_writes_the_committed_lock_entry(tmp_path):
    root, _, sha = _install(tmp_path)
    document = json.loads((root / LOCK_FILENAME).read_text(encoding="utf-8"))
    entry = document["skills"][NAME]

    if os.environ.get("GAIA_WRITE_FIXTURES"):
        stored = {**document, "generated_at": FIXED["installed_at"]}
        stored["skills"] = {NAME: {**entry, **FIXED}}
        _write(FIXTURE / LOCK_FILENAME, stored)
        _write(FIXTURE / "ceilings.json", _ceilings())

    committed = json.loads((FIXTURE / LOCK_FILENAME).read_text(encoding="utf-8"))
    expected = committed["skills"][NAME]
    assert committed["schema_version"] == document["schema_version"]
    assert list(entry) == list(expected), "the entry's fields, in the order written"
    assert {k: v for k, v in entry.items() if k not in PER_RUN} == {
        k: v for k, v in expected.items() if k not in PER_RUN
    }
    assert entry["artifact_sha256"] == sha
    assert entry["path"] == str(root / NAME)
    # gaiacpp writes this engine name; a bump here means its digest rule moves too.
    assert expected["digest_engine"] == AUDIT_ENGINE == "gaia-skill-audit/0.2.0"


def test_the_committed_digest_is_the_bundles():
    committed = json.loads((FIXTURE / LOCK_FILENAME).read_text(encoding="utf-8"))
    assert content_digest(BUNDLE) == committed["skills"][NAME]["content_digest"]
    assert (
        b"\r\n" in (BUNDLE / "refs" / "notes.md").read_bytes()
    ), "the fixture must check out byte for byte (.gitattributes: -text)"


def test_python_loads_the_entry_and_refuses_one_changed_byte(tmp_path):
    root, manager, _ = _install(tmp_path)
    assert manager.load(NAME).security_tier == "community"

    notes = root / NAME / "refs" / "notes.md"
    changed = bytearray(notes.read_bytes())
    changed[0] ^= 0x01
    notes.write_bytes(bytes(changed))
    with pytest.raises(SkillDriftError, match="no longer matches skill-lock.json"):
        manager.load(NAME)


def test_the_committed_ceilings_are_pythons():
    committed = json.loads((FIXTURE / "ceilings.json").read_text(encoding="utf-8"))
    assert committed == _ceilings()
