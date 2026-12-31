# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Unit tests for ``util/verify_published_skills.py`` (post-publish hub check).

The hub is :class:`FakeHub`, filled by the real publish path, and the install is
the real installer, so a pass means the bytes a publish produced download,
checksum and verify.
"""

from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

import pytest
import yaml

from gaia.skills.errors import SkillValidationError
from gaia.skills.publish import publish_skill
from gaia.skills.signing import BUILTIN_TRUSTED_KEYS
from tests.unit.skills_helpers import fake_hub, make_key, write_audit_report

REPO_ROOT = Path(__file__).resolve().parents[2]
UTIL_DIR = REPO_ROOT / "util"
if str(UTIL_DIR) not in sys.path:
    sys.path.insert(0, str(UTIL_DIR))

import verify_published_skills as vps  # noqa: E402  (path set above)


def test_all_starter_versions_pass_the_offline_release_check():
    vps.check_starter_versions(vps.DEFAULT_SKILLS_DIR, vps.DEFAULT_SKILLS_DIR)


@pytest.mark.parametrize(
    ("version", "error"), [("", "has no 'version:'"), ("version: 0.0.0\n", "reserved")]
)
def test_pr_requires_a_publishable_starter_version(tmp_path, version, error):
    directory = tmp_path / "skills" / "coding"
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text(
        f"---\nname: coding\ndescription: Write code.\n{version}"
        "metadata:\n  gaia:\n    min_gaia_version: 0.28.2\n---\nWrite code.\n",
        "utf-8",
    )
    with pytest.raises(SkillValidationError, match=error):
        vps.check_starter_versions(directory.parent, tmp_path / "base")


def test_pr_refuses_a_removed_held_skill(tmp_path, monkeypatch):
    current = tmp_path / "skills"
    for name in vps.HELD_VERSIONS.keys() - {"log-triage"}:
        directory = current / name
        directory.mkdir(parents=True)
        shutil.copyfile(
            vps.DEFAULT_SKILLS_DIR / name / "SKILL.md", directory / "SKILL.md"
        )
    monkeypatch.setattr(vps, "DEFAULT_SKILLS_DIR", current)
    with pytest.raises(SkillValidationError, match="log-triage"):
        vps.check_starter_versions(current, tmp_path / "base")


def test_pr_requires_a_compatible_minimum_for_new_versions(tmp_path):
    base = tmp_path / "base"
    current = tmp_path / "current"
    manifest = current / "coding" / "SKILL.md"
    manifest.parent.mkdir(parents=True)
    header = "---\nname: coding\ndescription: Write code.\nversion: 0.2.6\n"
    body = "---\nWrite code.\n"
    manifest.write_text(header + body, "utf-8")
    with pytest.raises(SkillValidationError, match="min_gaia_version"):
        vps.check_starter_versions(current, base)

    previous = base / "coding" / "SKILL.md"
    previous.parent.mkdir(parents=True)
    previous.write_text(header + body, "utf-8")
    vps.check_starter_versions(current, base)
    minimum = "metadata:\n  gaia:\n    min_gaia_version: 0.28.3\n"
    previous.write_text(header + minimum + body, "utf-8")
    with pytest.raises(SkillValidationError, match="min_gaia_version"):
        vps.check_starter_versions(current, base)
    previous.write_text(header.replace("0.2.6", "0.2.5") + body, "utf-8")
    with pytest.raises(SkillValidationError, match="min_gaia_version"):
        vps.check_starter_versions(current, base)

    manifest.write_text(header + minimum + body, "utf-8")
    with pytest.raises(SkillValidationError, match="Review compatibility"):
        vps.check_starter_versions(current, base)
    manifest.write_text(header + minimum.replace("0.28.3", "0.28.2") + body, "utf-8")
    vps.check_starter_versions(current, base)


@pytest.fixture
def hub(tmp_path):
    return fake_hub(tmp_path)


@pytest.fixture
def skills_dir(tmp_path):
    root = tmp_path / "hub-skills"
    root.mkdir()
    for name in ("summarize", "rss-digest"):
        shutil.copytree(REPO_ROOT / "hub" / "skills" / name, root / name)
    return root


def _publish(tmp_path, hub, source, key_name):
    keys_root = tmp_path / "keys-root"
    if not (keys_root / "keys" / f"{key_name}.key").exists():
        make_key(keys_root, name=key_name)
    publish_skill(
        source,
        token="test-token",
        hub_url=hub.BASE_URL,
        uploader=hub.accept_publish,
        keys_root=keys_root,
        key_name=key_name,
        audit_report=write_audit_report(tmp_path),
    )


@pytest.fixture
def amd_key(tmp_path, monkeypatch):
    """A key standing in for GAIA's built-in AMD skill key."""
    key = make_key(tmp_path / "keys-root", name="amd-skills")
    monkeypatch.setitem(
        BUILTIN_TRUSTED_KEYS, key.key_id, {"key_id": key.key_id, "role": "amd"}
    )
    return key


def _run(skills_dir, hub, tmp_path):
    return vps.run(
        skills_dir,
        hub.BASE_URL,
        fetcher=hub.fetcher,
        cache_path=tmp_path / "catalog-cache.json",
    )


def test_amd_signed_skills_at_the_repo_version_pass(tmp_path, hub, skills_dir, amd_key):
    for d in skills_dir.iterdir():
        _publish(tmp_path, hub, d, "amd-skills")

    checks = _run(skills_dir, hub, tmp_path)

    assert [(c.name, c.ok) for c in checks] == [
        ("rss-digest", True),
        ("summarize", True),
    ]


def test_a_skill_missing_from_the_hub_fails(tmp_path, hub, skills_dir, amd_key):
    _publish(tmp_path, hub, skills_dir / "summarize", "amd-skills")

    checks = {c.name: c for c in _run(skills_dir, hub, tmp_path)}

    assert not checks["rss-digest"].ok
    assert "not in the hub catalogue" in checks["rss-digest"].detail
    assert checks["summarize"].ok


def test_a_stale_hub_version_fails(tmp_path, hub, skills_dir, amd_key):
    for d in skills_dir.iterdir():
        _publish(tmp_path, hub, d, "amd-skills")
    skill_md = skills_dir / "summarize" / "SKILL.md"
    text = skill_md.read_text(encoding="utf-8")
    published = re.search(r"^version: (\S+)$", text, re.M).group(1)
    skill_md.write_text(
        text.replace(f"version: {published}", "version: 99.0.0"), "utf-8"
    )

    checks = {c.name: c for c in _run(skills_dir, hub, tmp_path)}

    assert not checks["summarize"].ok
    assert checks["summarize"].detail == f"hub lists {published}"


@pytest.mark.parametrize("native", [True, False])
def test_stale_catalogue_cannot_hide_a_newer_unpinned_install(
    tmp_path, hub, skills_dir, amd_key, native
):
    directory = skills_dir / "summarize"
    _publish(tmp_path, hub, directory, "amd-skills")
    url = f"{hub.BASE_URL}/skills/summarize/manifest.json"
    manifest = json.loads(hub.objects[url])
    if native:
        manifest["latest_version"] = "99.0.0"
    else:
        manifest["versions"]["99.0.0"] = {}
    hub.objects[url] = json.dumps(manifest).encode("utf-8")
    checks = {c.name: c for c in _run(skills_dir, hub, tmp_path)}
    assert not checks["summarize"].ok
    assert "99.0.0" in checks["summarize"].detail


def test_a_skill_signed_by_another_key_fails(tmp_path, hub, skills_dir):
    for d in skills_dir.iterdir():
        _publish(tmp_path, hub, d, "someone-else")

    checks = _run(skills_dir, hub, tmp_path)

    assert not any(c.ok for c in checks)
    assert all("untrusted key" in c.detail for c in checks)


def test_website_reads_the_hub_only_after_release_verification():
    workflow = REPO_ROOT / ".github" / "workflows" / "release_skills.yml"
    jobs = yaml.safe_load(workflow.read_text("utf-8"))["jobs"]
    assert jobs["verify"]["needs"] == "publish"
    assert "needs.publish.outputs.dry_run == 'false'" in jobs["verify"]["if"]
    website = jobs["redeploy-website"]
    assert website["needs"] == "verify"
    assert "needs.verify.result == 'success'" in website["if"]


def test_an_unreachable_hub_fails_loudly(tmp_path, skills_dir):
    from gaia.skills.hub import SkillHubError

    def unreachable(_url):
        raise ConnectionError("hub is down")

    with pytest.raises(SkillHubError) as exc:
        vps.run(
            skills_dir,
            "https://nope.test",
            fetcher=unreachable,
            cache_path=tmp_path / "absent-cache.json",
        )
    message = str(exc.value)
    assert "download server is unreachable" in message
    assert "no offline copy" in message
    assert "GAIA_HUB_URL" in message and "https://nope.test" in message
    assert "hub is down" in message
