# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Release builds retry the package downloads that fail transiently.

Every v0.27.1 release candidate needed a manual re-run because a download
blipped: archive.ubuntu.com timed out, setup-uv's "fetch failed" killed a
macOS freeze, or registry.npmjs.org stalled an installer's `npm ci`. These
tests walk every workflow a release reaches and pin the retry each of those
downloads now carries.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.unit.test_release_builds_no_cache import (
    LOCAL_CALL,
    ROOT,
    _steps,
    load,
    reachable,
)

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


#: npm's own retry settings every release job that runs npm must set.
NPM_RETRY_ENV = (
    "npm_config_fetch_retries",
    "npm_config_fetch_retry_mintimeout",
    "npm_config_fetch_retry_maxtimeout",
    "npm_config_fetch_timeout",
)
NPM_CALL = re.compile(r"^\s*(?:[\w.-]+=\S*\s+)*(?:npm|npx)\s", re.M)
NPM_CI = re.compile(r"^[ \t]*(?:npx -y npm@\d+|npm) ci\b[^\n]*", re.M)


def _npm_release_workflows() -> list[str]:
    """reachable() plus the nightly release-train dry run and what it calls."""
    seen, todo = set(reachable()), ["release_train_dryrun.yml"]
    while todo:
        name = todo.pop()
        seen.add(name)
        for job in (load(name).get("jobs") or {}).values():
            m = LOCAL_CALL.match(job.get("uses", ""))
            if m and m["name"] not in seen:
                todo.append(m["name"])
    return sorted(seen)


def _npm_jobs():
    """(workflow, job id, run scripts) for every release job that runs npm."""
    for name in _npm_release_workflows():
        for job_id in load(name).get("jobs") or {}:
            runs = [
                str(step["run"])
                for where, step in _steps(name)
                if where.split(">")[0] == f"{name}:{job_id}" and "run" in step
            ]
            if any(NPM_CALL.search(run) for run in runs):
                yield name, job_id, runs


def test_the_scan_finds_the_npm_calls_a_release_makes():
    """The guard must not pass because it matched nothing."""
    jobs = {(name, job) for name, job, _ in _npm_jobs()}
    assert ("build-installers.yml", "build") in jobs
    assert ("publish.yml", "publish-npm") in jobs
    assert ("release_train_dryrun.yml", "core-dist") in jobs


def test_every_release_job_running_npm_sets_npm_retries():
    missing = []
    for name, job_id, _ in _npm_jobs():
        wf = load(name)
        env = {**(wf.get("env") or {}), **(wf["jobs"][job_id].get("env") or {})}
        absent = [key for key in NPM_RETRY_ENV if key not in env]
        if absent:
            missing.append(f"{name}:{job_id} lacks {absent}")
    assert not missing, (
        "set npm's fetch-retry env on the workflow so a registry blip does not "
        f"fail the release: {missing}"
    )


def test_every_release_npm_ci_restarts_after_a_stalled_download():
    """npm retries a failed connection, not a response body that stalls."""
    bare = [
        f"{name}:{job_id}: {m.group(0)}"
        for name, job_id, runs in _npm_jobs()
        for run in runs
        for m in NPM_CI.finditer(run)
        if not (m.group(0).endswith(" && break") and "for attempt in 1 2 3" in run)
    ]
    assert not bare, f"wrap npm ci in the bounded retry loop: {bare}"


def _retry_loop() -> str:
    for _, step in _steps("build-installers.yml"):
        if step.get("name") == "Install npm dependencies":
            return str(step["run"])
    raise AssertionError("build-installers.yml lost its Install npm dependencies step")


def _bash() -> str | None:
    """A real bash; on the Windows runners ``bash`` is the distro-less WSL launcher."""
    found = shutil.which("bash")
    if sys.platform != "win32":
        return found
    program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    git_bash = Path(program_files) / "Git" / "bin" / "bash.exe"
    if git_bash.is_file():
        return str(git_bash)
    if not found:
        return None
    system_root = Path(os.environ.get("SystemRoot", r"C:\Windows")).resolve()
    path = Path(found).resolve()
    if system_root in path.parents or "WindowsApps" in path.parts:
        return None
    return found


@pytest.mark.skipif(_bash() is None, reason="needs bash (Git for Windows on Windows)")
@pytest.mark.parametrize("fails, code, warnings", [(0, 0, 0), (2, 0, 2), (3, 1, 2)])
def test_the_npm_ci_retry_is_bounded_and_fails_loudly(fails, code, warnings):
    loop = _retry_loop()
    assert "npx -y npm@11.21.3 ci && break" in loop
    fake = f'{{ n=$((n + 1)); [ "$n" -gt {fails} ]; }}'
    loop = loop.replace("npx -y npm@11.21.3 ci", fake)
    script = "n=0\ntrap 'echo \"calls=$n\"' EXIT\n" + loop.replace(
        "sleep $((attempt * 30))", ":"
    )
    out = subprocess.run(
        [_bash(), "-e", "-s"],
        input=script.encode(),  # bytes: text mode writes CRLF on Windows
        capture_output=True,
        check=False,
    )
    stdout = out.stdout.decode()
    assert out.returncode == code, out.stderr.decode()
    assert stdout.count("::warning::npm install failed") == warnings
    assert f"calls={min(fails + 1, 3)}" in stdout
