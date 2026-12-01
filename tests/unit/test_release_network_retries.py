# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Release builds retry the package downloads that fail transiently.

Every v0.27.1 release candidate needed a manual re-run because a download
blipped: archive.ubuntu.com timed out, or setup-uv's "fetch failed" killed a
macOS freeze. These tests walk every workflow a release reaches and pin the
built-in retry each of those downloads now carries.
"""

from __future__ import annotations

import re

import pytest

from tests.unit.test_release_builds_no_cache import ROOT, _steps, load, reachable

#: An apt invocation that downloads, with whatever options precede the verb.
APT_FETCH = re.compile(
    r"\bapt(?:-get)?((?:\s+-o\s+\S+|\s+-{1,2}[\w-]+)*)\s+"
    r"(update|install|upgrade|dist-upgrade|full-upgrade)\b"
)
DOCKERFILE = re.compile(r"-f\s+(\S*Dockerfile\S*)")


def apt_without_retries(text: str) -> list[str]:
    return [
        m.group(0)
        for m in APT_FETCH.finditer(text)
        if "Acquire::Retries=" not in m.group(1)
    ]


def _release_run_scripts():
    for name in reachable():
        for where, step in _steps(name):
            if "run" in step:
                yield f"{where}:{step.get('name', '<run>')}", str(step["run"])


def _release_dockerfiles() -> set[str]:
    return {
        m.group(1)
        for _, script in _release_run_scripts()
        for m in DOCKERFILE.finditer(script)
    }


def test_the_scan_finds_the_apt_calls_a_release_makes():
    """The guard must not pass because it matched nothing."""
    found = [site for site, run in _release_run_scripts() if APT_FETCH.search(run)]
    assert any(site.startswith("build-installers.yml:") for site in found)
    assert any(site.startswith("tui_installers.yml:") for site in found)
    assert "tests/electron/fixtures/Dockerfile.ubuntu-24-minimal" in (
        _release_dockerfiles()
    )


def test_every_release_apt_call_retries_a_failed_fetch():
    missing = [
        f"{site}: {call}"
        for site, run in _release_run_scripts()
        for call in apt_without_retries(run)
    ]
    assert not missing, (
        "add `-o Acquire::Retries=3` so a mirror timeout does not fail the "
        f"release: {missing}"
    )


@pytest.mark.parametrize("path", sorted(_release_dockerfiles()))
def test_every_release_dockerfile_apt_call_retries(path):
    text = (ROOT / path).read_text(encoding="utf-8")
    assert not apt_without_retries(text), path


@pytest.mark.parametrize(
    "line",
    [
        "sudo apt-get update",
        "apt-get install --yes libfuse2",
        "DEBIAN_FRONTEND=noninteractive apt-get -y install python3",
        "apt install -y rpm",
    ],
)
def test_the_check_flags_an_apt_call_without_retries(line):
    assert apt_without_retries(line) == [APT_FETCH.search(line).group(0)]


@pytest.mark.parametrize(
    "line",
    [
        "sudo apt-get -o Acquire::Retries=3 update",
        "apt-get -o Acquire::Retries=5 install -y \\\n  python3",
        "apt-get purge --yes curl wget",
    ],
)
def test_the_check_passes_an_apt_call_with_retries(line):
    assert apt_without_retries(line) == []


@pytest.mark.parametrize("name", ["build_core.yml", "build_gaiapy.yml"])
def test_freeze_jobs_install_uv_with_pip_outside_the_container(name):
    """setup-uv has no retry; only the Linux container leg, which has no
    setup-python, still uses it."""
    job = load(name)["jobs"]["freeze"]
    steps = [s for s in job["steps"] if str(s.get("name", "")).startswith("Install uv")]
    pip = [s for s in steps if "pip install" in str(s.get("run", ""))]
    action = [
        s for s in steps if str(s.get("uses", "")).startswith("astral-sh/setup-uv@")
    ]
    assert len(pip) == 1 and len(action) == 1, name
    assert "!matrix.container" in str(pip[0]["if"]), name
    assert "matrix.container" in str(action[0]["if"]), name
    assert "!matrix.container" not in str(action[0]["if"]), name
