# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A slow but working network must not fail a release.

v0.28.2-rc11 published nothing: a 482 MB artifact had 5 minutes to download on
a runner getting 0.46 MB/s. Every release download's time limit must fit its
artifact at ``SLOW_MB_PER_MINUTE``, and its job must fit all of them.
"""

import re
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
DOWNLOAD = "actions/download-artifact@"
PREFIX = "${{ inputs.artifact_prefix }}"

#: Below the 27 MB a minute rc11's runner got.
SLOW_MB_PER_MINUTE = 20
#: What a job needs for everything but its downloads, at the least.
WORK_MINUTES = 5

RELEASE_WORKFLOWS = (
    "build-installers.yml",
    "build_agents.yml",
    "build_core.yml",
    "build_gaiapy.yml",
    "publish.yml",
    "release_components.yml",
    "tui_installers.yml",
    "windows_setup.yml",
)

_CORE = "${{ !inputs.core_from_run && 'tui-' || '' }}gaia-core-${{ matrix.artifacts }}"

#: MB in each artifact a release downloads, from v0.28.2-rc10 and rc11, by the
#: step's name or pattern less the prefix. A matrix entry holds its largest leg.
ARTIFACT_MB = {
    "gaia-core-${{ matrix.core }}": 101,
    "gaia-core-${{ matrix.key }}": 101,
    "*gaia-core-*": 459,
    _CORE: 167,
    "${{ steps.core_name.outputs.name }}": 93,
    "tui-gaia-core-darwin-x64": 86,
    "rc-flagship-release": 1,
    # A single gaiacpp executable, largest platform 7.24 MB compressed in run 51461820753.
    "engine-check-${{ matrix.key }}": 8,
    "wrapper-test-engine-linux-x64": 8,
    # The Windows developer installer uses that engine (5.73 MB in run 51499174630).
    "winsetup-engine-check-win32-x64": 8,
    "gaia-agent-${{ matrix.key }}": 181,
    "gaia-agent-${{ matrix.artifacts }}": 308,
    "gaia-agent-linux-x64": 181,
    "gaia-agent-win32-x64": 152,
    "gaia-agent-*": 640,
    "gaia-agent-{win32-x64,darwin-arm64,linux-x64}": 483,
    "cpp-agents-*": 80,
    "cpp-agents-linux-x64": 27,
    "gaia-cpp-agents-${{ inputs.gaiacpp_tag }}": 80,
    "gaia-cpp-agents-${{ github.ref_name }}": 80,
    "gaiacpp-binaries": 53,
    "tui-binaries": 49,
    "tui-{linux,darwin,windows}-*": 49,
    "tui-installers-${{ matrix.label }}": {"linux": 599, "macos": 248, "intel": 252},
    "tui-installers-{macos,linux}": 847,
    "tui-installers-*": 1098,
    "{tui-gaia-core-darwin-x64,tui-installers-macos-intel}": 337,
    "agent-ui-win-setup": 223,
    "${{ inputs.agent_ui_artifact }}": 223,
    "windows-setup": 467,
    "windows-installer": 223,
    "macos-installer": 449,
    "linux-installer": 460,
    "${{ matrix.platform }}-installer": 460,
    "{windows-installer,macos-installer,linux-installer,gaia-wheel}": 1138,
    "gaia-wheel": 8,
    "npm-package-build": 3,
    "python-package-distributions": 15,
}


def _jobs(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))["jobs"]


def _installer_legs() -> dict[str, dict]:
    """The terminal installers' matrix legs, from the plan step that makes them."""
    run = _jobs("tui_installers.yml")["plan"]["steps"][0]["run"]
    fields = "build_timeout|installer_download|smoke_timeout"
    legs = {"macos": {}, "intel": {}, "linux": {}}
    for field, value, other in re.findall(
        rf'"({fields})": (\d+)(?: if intel_only else (\d+))?', run
    ):
        if field in legs["macos"]:
            legs["linux"][field] = int(value)
        else:
            legs["intel"][field] = int(value)
            legs["macos"][field] = int(other or value)
    assert all(len(leg) == 3 for leg in legs.values()), legs
    return legs


def _minutes(value, leg: dict):
    match = re.fullmatch(r"\$\{\{ matrix\.(\w+) \}\}", str(value))
    return leg[match[1]] if match else value


def _downloads():
    """Yield ``(site, leg name, job, its download steps)``."""
    for name in RELEASE_WORKFLOWS:
        for job_id, job in _jobs(name).items():
            steps = [
                s
                for s in job.get("steps", [])
                if str(s.get("uses", "")).startswith(DOWNLOAD)
            ]
            if not steps:
                continue
            per_leg = "fromJSON(needs.plan" in str(job.get("strategy", ""))
            legs = _installer_legs() if per_leg else {"": {}}
            for leg_name, leg in legs.items():
                yield f"{name}:{job_id} {leg_name}".strip(), leg_name, leg, job, steps


SITES = list(_downloads())


def _megabytes(site: str, leg_name: str, step: dict) -> int:
    with_ = step["with"]
    artifact = str(with_.get("name") or with_.get("pattern") or "")
    key = artifact.removeprefix(PREFIX)
    assert key in ARTIFACT_MB, (
        f"{site} downloads {artifact!r}, which has no size here. Add its size in "
        "MB to ARTIFACT_MB, from a release run's artifact list."
    )
    size = ARTIFACT_MB[key]
    return size[leg_name] if isinstance(size, dict) else size


def _is_retry(step: dict) -> bool:
    return ".outcome == 'failure'" in str(step.get("if", ""))


def test_the_scan_reads_every_release_workflow():
    assert {site.split(":")[0] for site, *_ in SITES} == set(RELEASE_WORKFLOWS)


@pytest.mark.parametrize("site, leg_name, leg, job, steps", SITES)
def test_a_download_limit_fits_its_artifact_on_a_slow_network(
    site, leg_name, leg, job, steps
):
    for step in steps:
        size = _megabytes(site, leg_name, step)
        limit = _minutes(step.get("timeout-minutes"), leg)
        if limit is not None:
            assert limit * SLOW_MB_PER_MINUTE >= size, (
                f"{site}: {size} MB cannot download in {limit} minutes at "
                f"{SLOW_MB_PER_MINUTE} MB a minute. Download less, or raise the limit."
            )


@pytest.mark.parametrize("site, leg_name, leg, job, steps", SITES)
def test_a_job_outlasts_its_downloads_and_one_stalled_try(
    site, leg_name, leg, job, steps
):
    budget = _minutes(job.get("timeout-minutes"), leg)
    if budget is None:
        return  # GitHub's 6 hours
    # Steps with opposite conditions (== '' and != '') never both run.
    needed: dict = {}
    retry = 0
    for i, step in enumerate(steps):
        minutes = _minutes(step.get("timeout-minutes"), leg) or (
            _megabytes(site, leg_name, step) / SLOW_MB_PER_MINUTE
        )
        if _is_retry(step):
            retry = max(retry, minutes)
            continue
        condition = str(step.get("if", ""))
        opposite = condition.replace("!= ''", "== ''")
        key = opposite if opposite.endswith("== ''") else i
        needed[key] = max(needed.get(key, 0), minutes)
    total = sum(needed.values()) + retry + WORK_MINUTES
    assert budget >= total, (
        f"{site}: its downloads, one retry and {WORK_MINUTES} minutes of work need "
        f"{total:.0f} minutes, and the job has {budget}."
    )


def test_the_real_engine_check_downloads_only_its_own_platforms_flagship():
    core = _jobs("build_core.yml")
    upload = next(
        s
        for s in core["rc-flagship"]["steps"]
        if str(s.get("uses", "")).startswith("actions/upload-artifact@")
    )
    assert upload["with"]["path"].split() == [
        "release-assets/gaia-agent-release.json",
        "release-assets/gaia-agent.yaml",
    ]
    # Both land in the folder the core installs from.
    names = [
        s["with"]["name"]
        for s in core["real-engine"]["steps"]
        if s.get("with", {}).get("path") == "${{ runner.temp }}/rc-flagship"
    ]
    manifest, agent = (
        PREFIX + "rc-flagship-release",
        "gaia-agent-${{ matrix.key }}",
    )
    assert names == [manifest, manifest, agent, agent]
