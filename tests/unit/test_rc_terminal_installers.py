# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Every release tag, final or RC, ships the terminal's .pkg/.deb/.rpm from publish.yml.

Release candidates used to carry only the raw terminal binaries, and a final got
its installers from release_components.yml, behind the Agent Hub approval -- so
a final could sit for hours with no Windows setup. publish.yml now builds them
for every tag (an RC around its own flagship agent, a final around the one its
lock pins). Installers only attach after passing smoke tests. A final waits
for them before approval. An RC can publish its packages first.

These are configuration assertions plus one run of the attach script against a
stubbed ``gh``: the publish path cannot be dry-run, so what it would upload is
proven here instead.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
sys.path.insert(0, str(REPO_ROOT / "installer" / "tui"))

import artifacts  # noqa: E402

IS_RC = "needs.validate.outputs.is_rc == 'true'"
NOT_RC = "needs.validate.outputs.is_rc != 'true'"
ATTACH_JOB = "github-release-installers"
RC_VERSION = "0.25.1-rc.4"
FINAL_VERSION = "0.25.1"
# The packages a release waits for. The Intel Mac one attaches later
# (github-release-intel), so nothing here gates on it.
PACKAGE_PLATFORMS = ("darwin-arm64", "linux-x64")
INTEL_JOBS = (
    "rc-flagship-intel",
    "core-intel",
    "tui-installers-intel",
    "github-release-intel",
)
LOCK = Path("hub/agents/gaia/npm/binaries.lock.json")
SIDECAR = "${{ needs.validate.outputs.is_rc == 'true' && 'artifact' || 'pinned' }}"


def _jobs(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))["jobs"]


def _triggers(name: str) -> dict:
    data = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    # PyYAML reads the bare key `on` as the boolean True.
    return data.get("on", data.get(True))


def _step(job: dict, name: str) -> dict:
    (step,) = [s for s in job["steps"] if s.get("name") == name]
    return step


@pytest.fixture(scope="module")
def publish() -> dict:
    return _jobs("publish.yml")


def _package_names(version: str) -> list[str]:
    return [
        n for p in PACKAGE_PLATFORMS for n, _ in artifacts.artifacts_for(p, version)
    ]


# ── The build ────────────────────────────────────────────────────────────────


def test_every_tag_builds_the_packages_around_its_flagship(publish):
    tui = publish["tui-installers"]
    assert tui["uses"] == "./.github/workflows/tui_installers.yml"
    assert "!cancelled()" in tui["if"]
    # A final builds them too: no RC-only gate, and no approval environment.
    assert IS_RC not in tui["if"]
    assert "environment" not in tui
    # An RC wraps the agent THIS run froze; a final the one its lock pins.
    assert tui["with"]["sidecar"] == SIDECAR
    assert "rc-flagship" in tui["needs"]
    assert f"({NOT_RC} || needs.rc-flagship.result == 'success')" in tui["if"]
    assert tui["with"].get("installers", True) is True
    # -rc.N in every file name, like the Windows setup and the desktop app.
    assert tui["with"]["version"] == "${{ needs.validate.outputs.npm_version }}"
    # No prefix: windows_setup.yml reads the unprefixed tui-binaries.
    assert not tui["with"].get("artifact_prefix")


def test_no_installer_ships_unless_every_package_installed(publish):
    # approve-publish holds a final's whole release; github-release attaches
    # the installers, for a final and an RC alike.
    gate = "needs.tui-installers-complete.result == 'success'"
    for job in ("approve-publish", "github-release"):
        assert "tui-installers-complete" in publish[job]["needs"]
        assert gate in publish[job]["if"], f"{job} does not require the packages"
        assert f"{NOT_RC} || {gate}" not in publish[job]["if"]

    complete = publish["tui-installers-complete"]
    assert complete["needs"] == ["validate", "tui-installers"]
    assert IS_RC not in complete["if"]
    # Every leg passed its clean-runner install...
    assert "needs.tui-installers.outputs.installers_ok == 'true'" in complete["if"]
    # ...and each file exists, by name (an Intel .pkg is skipped without
    # failing a leg when there is no Intel agent to wrap).
    run = _step(complete, "Every terminal installer is present")["run"]
    assert "for platform in darwin-arm64 linux-x64" in run
    assert "artifacts.py names" in run and "exit 1" in run
    # A final is held to the platforms its flagship lock has an agent for,
    # less the Intel Mac one, which never holds a release.
    assert "artifacts.py publish-args" in run
    assert "--exclude-platform win-x64 --exclude-platform darwin-x64" in run


def test_no_tag_or_dispatch_can_exempt_a_terminal_package(publish):
    dispatch = _triggers("publish.yml")["workflow_dispatch"] or {}
    assert "allow_missing_installers" not in dispatch.get("inputs", {})
    assert "allow_missing_installers" not in publish["validate"]["outputs"]
    assert "missing" not in publish["tui-installers-complete"].get("outputs", {})


def test_installers_ok_means_every_leg_smoke_tested():
    callee = _jobs("tui_installers.yml")
    assert callee["installers-ok"]["needs"] == "tui-installers-smoke"
    # A matrix job's result is success only when every leg passed; anything
    # looser would let it report ok for a partial set.
    assert callee["installers-ok"]["if"] == (
        "${{ !cancelled() && needs.tui-installers-smoke.result == 'success' }}"
    )
    assert callee["tui-installers-smoke"]["if"] == (
        "${{ !cancelled() && needs.tui-installers.result == 'success' }}"
    )


def test_the_installers_reuse_binaries_only_when_told_to():
    callee = _jobs("tui_installers.yml")
    inputs = _triggers("tui_installers.yml")["workflow_call"]["inputs"]
    assert inputs["build_binaries"]["default"] is True
    assert callee["tui-build"]["if"] == "inputs.build_binaries"
    cond = callee["tui-installers"]["if"]
    assert "inputs.installers" in cond and "!cancelled()" in cond
    # A skipped build is fine only when the caller said it built them already.
    assert "needs.tui-build.result == 'success'" in cond
    assert "(!inputs.build_binaries && needs.tui-build.result == 'skipped')" in cond


@pytest.mark.parametrize(
    "workflow, job",
    [("tui_installers.yml", "tui-installers"), ("windows_setup.yml", "build")],
)
def test_an_explicit_gate_still_requires_the_frozen_core(workflow, job):
    # `!cancelled()` turns off the implicit success() for every need, so a need
    # the condition doesn't name would no longer stop the job when it fails.
    spec = _jobs(workflow)[job]
    needs = spec["needs"]
    assert "core" in needs
    cond = spec["if"]
    assert "!cancelled()" in cond
    assert "needs.core.result == 'success'" in cond
    for need in needs:
        assert f"needs.{need}.result" in cond, f"{job} ignores a failed {need}"


def test_the_windows_setup_waits_on_the_binaries_not_the_packages(publish):
    binaries = publish["tui-binaries"]
    assert binaries["uses"] == "./.github/workflows/tui_installers.yml"
    assert set(binaries["needs"]) == {"validate", "build-tui", "build-gaiacpp"}
    assert "needs.build-tui.result == 'success'" in binaries["if"]
    assert binaries["with"]["installers"] is False
    assert binaries["with"]["release_binaries"] is True
    assert not binaries["with"].get("artifact_prefix")

    build = _jobs("tui_installers.yml")["tui-build"]
    download = _step(build, "Download release binaries")
    assert download["if"] == "inputs.release_binaries"
    for job in ("github-release", "github-release-rc"):
        assert download["with"] == _step(publish[job], "Download TUI binaries")["with"]
    windows = _jobs("windows_setup.yml")["build"]
    assert _step(build, "Upload binaries")["with"]["name"] in {
        step.get("with", {}).get("name") for step in windows["steps"]
    }
    inputs = _triggers("tui_installers.yml")["workflow_call"]["inputs"]
    assert inputs["release_binaries"]["default"] is False

    tui = publish["tui-installers"]
    assert tui["with"]["build_binaries"] is False
    assert "tui-binaries" in tui["needs"]
    assert "needs.tui-binaries.outputs.binaries_ok == 'true'" in tui["if"]

    setup = publish["windows-setup"]
    assert "tui-installers" not in setup["needs"]
    assert "tui-binaries" in setup["needs"]
    assert "needs.tui-binaries.outputs.binaries_ok == 'true'" in setup["if"]
    assert "needs.tui-binaries.outputs.gaiacpp_ok == 'true'" in setup["if"]
    assert "needs.tui-installers" not in setup["if"]


def _installer_bash() -> str:
    if sys.platform == "win32":
        return str(Path(os.environ["ProgramFiles"]) / "Git/bin/bash.exe")
    return "bash"


@pytest.mark.parametrize("version", [RC_VERSION, FINAL_VERSION])
def test_each_terminal_target_builds_from_a_clean_checkout(tmp_path, version):
    """Go records untracked outputs from earlier targets as a modified checkout."""
    stage = _step(_jobs("tui_installers.yml")["tui-build"], "Prepare all targets")
    repo = tmp_path / "checkout"
    (repo / "tui").mkdir(parents=True)
    runner = tmp_path / "runner temp"
    runner.mkdir()
    script = """
set -euo pipefail
git init -q
git -c user.name=t -c user.email=t@example.com commit -qm base --allow-empty
GITHUB_SHA="$(git rev-parse HEAD)"
go() {
  local changed
  changed="$(git status --porcelain --untracked-files=all)"
  if [ -n "$changed" ]; then
    echo "$GOOS/$GOARCH saw changes: $changed" >&2
    return 1
  fi
  while [ "$1" != -o ]; do shift; done
  printf '%s/%s' "$GOOS" "$GOARCH" > "$2"
}
"""
    done = subprocess.run(
        [_installer_bash(), "-c", script + stage["run"]],
        cwd=repo,
        env={
            **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": str(tmp_path / "no-global-gitconfig"),
            "XDG_CONFIG_HOME": str(tmp_path / "config"),
            "RELEASE_BINARIES": "false",
            "RUNNER_TEMP": runner.as_posix(),
            "VERSION": version,
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert {p.name: p.read_bytes() for p in (repo / "bin").iterdir()} == {
        "gaia-linux-x64": b"linux/amd64",
        "gaia-linux-arm64": b"linux/arm64",
        "gaia-darwin-x64": b"darwin/amd64",
        "gaia-darwin-arm64": b"darwin/arm64",
        "gaia-win-x64.exe": b"windows/amd64",
        "gaia-win-arm64.exe": b"windows/arm64",
    }


@pytest.mark.parametrize("stamp", ["false", "true", "absent", "unreadable", "missing"])
def test_rehearsal_checks_each_terminal_binary_before_upload(tmp_path, stamp):
    rehearsal = _jobs("release_train_dryrun.yml")
    for flavor in ("rc", "final"):
        caller = rehearsal[f"tui-{flavor}-binaries"]
        assert caller["uses"] == "./.github/workflows/tui_installers.yml"
        assert not caller["with"].get("release_binaries")
    job = _jobs("tui_installers.yml")["tui-build"]
    check = _step(job, "Check the source stamp on each terminal binary")
    assert check["if"] == "${{ !inputs.release_binaries }}"
    steps = job["steps"]
    assert steps.index(_step(job, "Prepare all targets")) < steps.index(check)
    assert steps.index(check) < steps.index(_step(job, "Upload binaries"))
    built = tmp_path / "bin"
    built.mkdir(parents=True)
    names = {
        "gaia-linux-x64",
        "gaia-linux-arm64",
        "gaia-darwin-x64",
        "gaia-darwin-arm64",
        "gaia-win-x64.exe",
        "gaia-win-arm64.exe",
    }
    target = "gaia-win-arm64.exe"
    for name in names:
        if name != target or stamp != "missing":
            (built / name).write_text(stamp if name == target else "false")

    # Simulate the metadata command so these checks need no Go compiler.
    report = r"""
go() {
  [[ "$1" == version && "$2" == -m && -f "$3" ]] || return 1
  printf '%s\n' "${3##*/}" >> checked
  local mark
  mark="$(< "$3")"
  printf '\tbuild\tvcs=git\n'
  case "$mark" in
    unreadable) return 17 ;;
    absent) return 0 ;;
    *) printf '\tbuild\tvcs.modified=%s\n' "$mark" ;;
  esac
}
"""
    result = subprocess.run(
        [_installer_bash(), "-c", report + check["run"]],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    if stamp == "false":
        assert result.returncode == 0, result.stdout + result.stderr
        assert sorted((tmp_path / "checked").read_text().splitlines()) == sorted(names)
    else:
        assert result.returncode != 0
        if stamp != "unreadable":
            assert target in result.stdout


@pytest.mark.parametrize("fault", [None, "missing", "empty", "wrong-version", "exit"])
def test_installers_stage_the_exact_release_binaries(tmp_path, publish, fault):
    """Run the release and setup scripts with distinct payloads for all six targets."""
    build = _jobs("tui_installers.yml")["tui-build"]
    stage = _step(build, "Prepare all targets")
    assert stage["env"]["RELEASE_BINARIES"] == "${{ inputs.release_binaries }}"
    verify = _step(build, "Verify the built binary reports the release version")
    raw = tmp_path / _step(build, "Download release binaries")["with"]["path"]
    raw.mkdir()
    (tmp_path / "tui").mkdir()
    expected = {}
    for leg in publish["build-tui"]["strategy"]["matrix"]["include"]:
        goos, arch = leg["goos"], leg["goarch"]
        ext = ".exe" if goos == "windows" else ""
        name = f"gaia-cli-{goos}-{arch}{ext}"
        platform = "win" if goos == "windows" else goos
        target = f"gaia-{platform}-{'x64' if arch == 'amd64' else arch}{ext}"
        data = name.encode()
        if target == "gaia-win-x64.exe":
            if fault == "missing":
                continue
            if fault == "empty":
                data = b""
        if target == "gaia-linux-x64":
            version = RC_VERSION + ("0" if fault == "wrong-version" else "")
            status = 17 if fault == "exit" else 0
            data = (
                f"#!/bin/sh\necho 'gaia {version} (commit: abc, built: now)'\n"
                f"exit {status}\n"
            ).encode()
        (raw / name).write_bytes(data)
        expected[target] = data

    bash = _installer_bash()
    setup = _step(_jobs("windows_setup.yml")["build"], "Stage the terminal payload")
    sums = _step(publish["github-release"], "Checksum TUI binaries")
    script = "\n".join(
        [
            "set -e",
            "(\n" + stage["run"] + "\n)",
            verify["run"],
            "mkdir core-download && touch LICENSE.md",
            "tar -czf core-download/gaia-core-win32-x64.tar.gz LICENSE.md",
            setup["run"],
            sums["run"],
        ]
    )
    if sys.platform == "darwin":
        # macOS ships shasum, while the release job runs on Ubuntu.
        script = 'sha256sum() { shasum -a 256 "$@"; }\n' + script
    done = subprocess.run(
        [bash, "-c", script],
        cwd=tmp_path,
        env={
            **os.environ,
            "RELEASE_BINARIES": "true",
            "VERSION": RC_VERSION,
            "GAIACPP": "stub",
            "SIDECAR": "stub",
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if fault:
        assert done.returncode != 0, done.stdout
        if fault in ("missing", "empty"):
            assert (
                "Missing or empty ../release-assets/gaia-cli-windows-amd64.exe"
                in done.stdout
            )
        elif fault == "exit":
            assert done.returncode == 17
        else:
            assert f"does not report {RC_VERSION}" in done.stdout
        return
    assert done.returncode == 0, done.stdout + done.stderr
    assert {p.name: p.read_bytes() for p in (tmp_path / "bin").iterdir()} == expected
    installed = tmp_path / "stage/win-x64/gaia-cli.exe"
    assert installed.read_bytes() == (raw / "gaia-cli-windows-amd64.exe").read_bytes()
    assert installed.read_bytes() == (raw / "gaia-windows-amd64.exe").read_bytes()


# ── The attach ───────────────────────────────────────────────────────────────


def test_the_attach_job_runs_for_every_tag_after_its_release_exists(publish):
    job = publish[ATTACH_JOB]
    assert IS_RC not in job["if"] and NOT_RC not in job["if"]
    assert "needs.github-release.result == 'success'" in job["if"]
    assert "needs.tui-installers-complete.result == 'success'" in job["if"]
    assert job["permissions"] == {"contents": "write"}
    assert "environment" not in job
    (download,) = [
        s
        for s in job["steps"]
        if s.get("uses", "").startswith("actions/download-artifact")
        and s["with"].get("pattern") == "tui-installers-{macos,linux}"
    ]
    assert download["with"]["merge-multiple"] is True


def test_the_attach_is_idempotent_and_github_only(publish):
    run = _step(publish[ATTACH_JOB], "Attach the installers and their checksums")["run"]
    assert "gh release upload" in run and "--clobber" in run
    assert "gaia-installers-SHA256SUMS.txt" in run
    text = (WORKFLOWS / "publish.yml").read_text(encoding="utf-8")
    assert "publish_to_r2" not in text and "GAIA_HUB" not in text


def test_the_final_release_job_steps(publish):
    """The steps a final's GitHub Release runs, pinned. RC work is gated IS_RC."""
    final_steps = [
        s.get("name") or s.get("uses")
        for s in publish["github-release"]["steps"]
        if IS_RC not in s.get("if", "")
    ]
    assert final_steps == [
        "actions/checkout@v7",
        "Download Python distributions",
        "Sign with Sigstore",
        "Extract release notes",
        "Download TUI binaries",
        "Checksum TUI binaries",
        "Download the gaia core builds",
        "Attach and checksum the gaia core",
        "Download the gaiacpp bundle",
        "Attach and checksum gaiacpp",
        "Pack gaiacpp as an MCP bundle",
        "Download the combined Windows setup",
        "Check the combined Windows setup is this release's",
        "Download Desktop Installer (Windows NSIS)",
        "Download Desktop Installer (macOS DMG)",
        "Download Desktop Installer (Linux DEB + AppImage)",
        "Check every desktop installer is attached",
        "actions/setup-python@v7",
        "Check the update manifests name only attached files",
        "Create GitHub Release with bounded rate-limit retry",
    ]


def test_a_final_attaches_every_installer_from_publish_without_approval(publish):
    """A final's Windows setup and packages never wait on a second approval."""
    for job_id in (
        "tui-installers",
        "tui-installers-complete",
        "windows-setup",
        "github-release",
        ATTACH_JOB,
        "redeploy-website",
    ):
        job = publish[job_id]
        assert "environment" not in job, f"{job_id} waits on an environment"
        # github-release excuses an RC its setup, and takes an RC's packages
        # from the RC's own publish jobs; neither is running only on one.
        condition = (
            job.get("if", "")
            .replace(f"({IS_RC} || needs.windows-setup.outputs.ok == 'true')", "")
            .replace(f"({IS_RC} || needs.post-publish-smoke.result == 'success')", "")
            .replace(f"({IS_RC} || needs.publish-npm.result == 'success')", "")
        )
        assert IS_RC not in condition, f"{job_id} runs for an RC only"
    # approve-publish is the final's one approval; pypi and npm are the OIDC
    # trusted-publisher environments, which carry no reviewers.
    gated = sorted(j for j, job in publish.items() if "environment" in job)
    assert gated == [
        "approve-publish",
        "approve-publish-rc",
        "publish-npm",
        "publish-npm-rc",
        "publish-pypi",
        "publish-pypi-rc",
    ]

    setup = publish["windows-setup"]
    assert setup["uses"] == "./.github/workflows/windows_setup.yml"
    assert setup["with"]["sidecar"] == SIDECAR
    # github-release attaches the setup for a final too.
    (download,) = [
        s
        for s in publish["github-release"]["steps"]
        if s.get("name") == "Download the combined Windows setup"
    ]
    assert download["if"] == "needs.windows-setup.outputs.ok == 'true'"
    assert download["with"]["path"] == "release-assets"


def test_release_components_no_longer_attaches_installers_on_a_tag():
    filters = _triggers("release_components.yml")["push"]["tags"]
    assert "v*" in filters and "!v*-rc*" in filters
    jobs = _jobs("release_components.yml")
    dispatch_only = "github.event_name == 'workflow_dispatch'"
    for job_id in ("windows-setup", "windows-setup-missing", ATTACH_JOB):
        assert dispatch_only in jobs[job_id]["if"], f"{job_id} still runs on a tag"
    # The six raw binaries still build on a tag for the hub; the packages don't.
    tui = jobs["tui"]
    assert tui["uses"] == "./.github/workflows/tui_installers.yml"
    assert tui["with"]["sidecar"] == "pinned"
    assert tui["with"]["installers"] == (
        "${{ " + dispatch_only + " && needs.version.outputs.release_exists == 'true' }}"
    )
    # A dispatch embeds the published release's desktop app, never a run's.
    assert "agent_ui_publish_run_sha" not in jobs["windows-setup"]["with"]
    attach = _step(jobs[ATTACH_JOB], "Attach the installers and their checksums")["run"]
    assert "gh release upload" in attach and "--clobber" in attach
    # The hub publish and its approval are untouched.
    hub = jobs["terminal-hub"]
    assert "agent-publish" in hub["environment"]
    assert dispatch_only not in hub["if"]


def test_rc_notes_name_the_packages_they_attach(publish):
    run = _step(publish["github-release"], "Extract release notes (release candidate)")[
        "run"
    ]
    for name in _package_names("@NPM_VERSION@") + [
        artifacts.artifacts_for("darwin-x64", "@NPM_VERSION@")[0][0]
    ]:
        assert f"`{name}`" in run, f"the RC notes do not list {name}"
    assert "gaia-installers-SHA256SUMS.txt" in run
    assert "ship with the final release" not in run


# ── The attach script, run against a stubbed gh ──────────────────────────────


def _bash() -> str:
    if sys.platform == "win32":
        pytest.skip("bash on Windows may resolve to WSL; the attach runs on Linux")
    bash = shutil.which("bash")
    if not bash or not shutil.which("sha256sum"):
        pytest.skip("needs bash 4+ and sha256sum, as on the ubuntu runner")
    major = subprocess.run(
        [bash, "-c", "echo ${BASH_VERSINFO[0]}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if int(major) < 4:
        pytest.skip("the attach uses mapfile (bash 4+), as on the ubuntu runner")
    return bash


def _summed(path: Path) -> list[str]:
    """File names in a sha256sum listing (`<hash>  <name>`)."""
    lines = path.read_text(encoding="utf-8").splitlines()
    assert all(re.match(r"^[0-9a-f]{64} [ *]\S", ln) for ln in lines), lines
    return sorted(ln[66:] for ln in lines)


def _exe(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8", newline="\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _workspace(
    tmp_path: Path,
    present: list[str],
    version: str = RC_VERSION,
    drop_lock_platform: str | None = None,
) -> tuple[Path, dict]:
    ws = tmp_path / "ws"
    tui = ws / "installer" / "tui"
    tui.mkdir(parents=True)
    for f in ("artifacts.py", "fetch_gaiapy.py"):
        shutil.copy(REPO_ROOT / "installer" / "tui" / f, tui / f)
    # The attach runs gh through the API-budget wrapper.
    (ws / "util").mkdir()
    for f in ("gh_retry.py", "github_release_retry.py"):
        shutil.copy(REPO_ROOT / "util" / f, ws / "util" / f)
    # A final reads which platforms have an agent from the committed lock.
    lock = json.loads((REPO_ROOT / LOCK).read_text(encoding="utf-8"))
    if drop_lock_platform:
        del lock["components"]["sidecar"]["platforms"][drop_lock_platform]
    (ws / LOCK).parent.mkdir(parents=True)
    (ws / LOCK).write_text(json.dumps(lock), encoding="utf-8")
    (ws / "dist").mkdir()
    for n in present:
        (ws / "dist" / n).write_bytes(f"bytes of {n}".encode())
    scripts = ws / "installer" / "scripts"
    scripts.mkdir(parents=True)
    for f in ("install.sh", "install.ps1"):
        shutil.copy(REPO_ROOT / "installer" / "scripts" / f, scripts / f)

    stub = tmp_path / "bin"
    stub.mkdir()
    _exe(stub / "python3", f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    _exe(
        stub / "gh",
        f'#!/bin/sh\nprintf "%s\\n" "$@" > "{tmp_path}/gh.args"\n',
    )
    env = dict(os.environ)
    env.update(
        PATH=f"{stub}{os.pathsep}{env['PATH']}",
        VERSION=version,
        IS_RC="true" if version == RC_VERSION else "false",
        TAG="v0.25.1-rc4" if version == RC_VERSION else "v0.25.1",
        GITHUB_REPOSITORY="amd/gaia",
        GH_TOKEN="stub",
    )
    return ws, env


def _run_attach(bash: str, ws: Path, env: dict, publish: dict, windows_ok: str):
    job = publish[ATTACH_JOB]
    env = dict(env, WINDOWS_SETUP_OK=windows_ok)
    listed = subprocess.run(
        [
            bash,
            "-c",
            _step(job, "List the installers and write their checksums")["run"],
        ],
        cwd=ws,
        env=env,
        capture_output=True,
        text=True,
    )
    if listed.returncode != 0:
        return listed
    return subprocess.run(
        [bash, "-c", _step(job, "Attach the installers and their checksums")["run"]],
        cwd=ws,
        env=env,
        capture_output=True,
        text=True,
    )


def test_the_attach_uploads_exactly_the_three_packages_and_their_sums(
    tmp_path, publish
):
    bash = _bash()
    packages = _package_names(RC_VERSION)
    assert len(packages) == 3
    setup = artifacts.artifacts_for("win-x64", RC_VERSION)[0][0]
    # An Intel .pkg that happens to be on disk is github-release-intel's to attach.
    intel = artifacts.artifacts_for("darwin-x64", RC_VERSION)[0][0]
    ws, env = _workspace(tmp_path, packages + [setup, intel, "gaia-agent-linux-x64"])

    done = _run_attach(bash, ws, env, publish, windows_ok="true")
    assert done.returncode == 0, done.stdout + done.stderr

    args = (tmp_path / "gh.args").read_text(encoding="utf-8").splitlines()
    assert args[:3] == ["release", "upload", "v0.25.1-rc4"]
    uploaded = [a for a in args if a.startswith("dist/")]
    assert sorted(uploaded) == sorted(
        [
            "dist/install.sh",
            "dist/install.ps1",
            *[f"dist/{n}" for n in packages],
            "dist/gaia-installers-SHA256SUMS.txt",
        ]
    )
    assert "--clobber" in args and args[args.index("--repo") + 1] == "amd/gaia"

    # The final's file covers the Windows setup too, so this one does.
    sums = _summed(ws / "dist" / "gaia-installers-SHA256SUMS.txt")
    assert sums == sorted([*packages, setup, "install.sh", "install.ps1"])


def test_the_sums_skip_a_windows_setup_that_did_not_build(tmp_path, publish):
    bash = _bash()
    packages = _package_names(RC_VERSION)
    ws, env = _workspace(tmp_path, packages)
    done = _run_attach(bash, ws, env, publish, windows_ok="")
    assert done.returncode == 0, done.stdout + done.stderr
    sums = _summed(ws / "dist" / "gaia-installers-SHA256SUMS.txt")
    assert sums == sorted(["install.sh", "install.ps1", *packages])


@pytest.mark.parametrize("drop", range(3))
def test_a_missing_package_attaches_nothing_and_says_which(tmp_path, publish, drop):
    bash = _bash()
    packages = _package_names(RC_VERSION)
    gone = packages.pop(drop)
    ws, env = _workspace(tmp_path, packages)
    env["MISSING_INSTALLERS"] = gone

    done = _run_attach(bash, ws, env, publish, windows_ok="")
    assert done.returncode != 0
    assert gone in done.stdout and "::error::" in done.stdout
    assert not (tmp_path / "gh.args").exists(), "gh ran despite a missing package"


@pytest.mark.parametrize("drop", [None, 0, 1, 2])
def test_rc_installer_gate_requires_every_package(tmp_path, publish, drop):
    bash = _bash()
    packages = _package_names(RC_VERSION)
    gone = packages.pop(drop) if drop is not None else None
    ws, env = _workspace(tmp_path, packages)
    env["ALLOW_MISSING"] = "true"
    run = _step(
        publish["tui-installers-complete"], "Every terminal installer is present"
    )["run"]
    done = subprocess.run(
        [bash, "-c", run], cwd=ws, env=env, capture_output=True, text=True
    )
    if gone is None:
        assert done.returncode == 0, done.stdout + done.stderr
    else:
        assert done.returncode != 0
        assert gone in done.stdout and "::error::" in done.stdout
        assert "Re-run failed jobs" in done.stdout
        assert "nothing publishes" not in done.stdout


def test_an_artifact_lookup_failure_blocks_the_gate_and_attach(tmp_path, publish):
    bash = _bash()
    packages = _package_names(RC_VERSION)
    ws, env = _workspace(tmp_path, packages)
    helper = ws / "installer" / "tui" / "artifacts.py"
    helper.write_text(
        "import sys\n"
        "if 'linux-x64' in sys.argv: raise SystemExit('lookup failed')\n"
        f"print({packages[0]!r})\n",
        encoding="utf-8",
    )
    gate = _step(
        publish["tui-installers-complete"], "Every terminal installer is present"
    )
    done = subprocess.run(
        [bash, "-c", gate["run"]], cwd=ws, env=env, capture_output=True, text=True
    )
    assert done.returncode != 0 and "lookup failed" in done.stderr
    done = _run_attach(bash, ws, env, publish, windows_ok="")
    assert done.returncode != 0 and "lookup failed" in done.stderr
    assert not (tmp_path / "gh.args").exists()


# ── A final: the platforms its flagship lock has an agent for ───────────────


def _final_packages(skip: str | None = None) -> list[str]:
    return [
        n
        for p in PACKAGE_PLATFORMS
        if p != skip
        for n, _ in artifacts.artifacts_for(p, FINAL_VERSION)
    ]


def test_a_final_attaches_its_packages_and_the_setup_sums(tmp_path, publish):
    bash = _bash()
    packages = _final_packages()
    setup = artifacts.artifacts_for("win-x64", FINAL_VERSION)[0][0]
    ws, env = _workspace(tmp_path, packages + [setup], version=FINAL_VERSION)

    done = _run_attach(bash, ws, env, publish, windows_ok="true")
    assert done.returncode == 0, done.stdout + done.stderr

    args = (tmp_path / "gh.args").read_text(encoding="utf-8").splitlines()
    assert args[:3] == ["release", "upload", "v0.25.1"]
    uploaded = sorted(a for a in args if a.startswith("dist/") and "SHA256" not in a)
    assert uploaded == sorted(
        f"dist/{n}" for n in [*packages, "install.sh", "install.ps1"]
    )
    assert "dist/gaia-installers-SHA256SUMS.txt" in args
    sums = _summed(ws / "dist" / "gaia-installers-SHA256SUMS.txt")
    assert sums == sorted([*packages, setup, "install.sh", "install.ps1"])


def test_a_final_with_no_intel_agent_ships_without_the_intel_pkg(tmp_path, publish):
    bash = _bash()
    packages = _final_packages(skip="darwin-x64")
    ws, env = _workspace(
        tmp_path, packages, version=FINAL_VERSION, drop_lock_platform="darwin-x64"
    )

    gate = _step(
        publish["tui-installers-complete"], "Every terminal installer is present"
    )
    done = subprocess.run(
        [bash, "-c", gate["run"]], cwd=ws, env=env, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stdout + done.stderr

    done = _run_attach(bash, ws, env, publish, windows_ok="")
    assert done.returncode == 0, done.stdout + done.stderr
    args = (tmp_path / "gh.args").read_text(encoding="utf-8").splitlines()
    uploaded = sorted(a for a in args if a.startswith("dist/") and "SHA256" not in a)
    assert uploaded == sorted(
        f"dist/{n}" for n in [*packages, "install.sh", "install.ps1"]
    )


@pytest.mark.parametrize("drop", range(3))
def test_a_final_missing_a_locked_package_publishes_nothing(tmp_path, publish, drop):
    bash = _bash()
    packages = _final_packages()
    gone = packages.pop(drop)
    ws, env = _workspace(tmp_path, packages, version=FINAL_VERSION)

    gate = _step(
        publish["tui-installers-complete"], "Every terminal installer is present"
    )
    done = subprocess.run(
        [bash, "-c", gate["run"]], cwd=ws, env=env, capture_output=True, text=True
    )
    assert done.returncode != 0
    assert gone in done.stdout + done.stderr and "::error::" in done.stdout

    done = _run_attach(bash, ws, env, publish, windows_ok="")
    assert done.returncode != 0
    assert not (tmp_path / "gh.args").exists(), "gh ran despite a missing package"


# ── The version inside the packages ──────────────────────────────────────────


@pytest.mark.parametrize(
    "version, expected",
    [
        ("0.25.1", "0.25.1"),
        ("0.25.1-rc.4", "0.25.1~rc.4"),
        ("0.25.1-rc.10", "0.25.1~rc.10"),
    ],
)
def test_linux_package_version(version, expected):
    bash = _bash()
    out = subprocess.run(
        [
            bash,
            str(REPO_ROOT / "installer/tui/linux/build-packages.sh"),
            "--version",
            version,
            "--print-package-version",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert out.stdout.strip() == expected


@pytest.mark.parametrize("version", ["0.25.1-rc4", "0.25.1-rc.0", "0.25.1-beta.1"])
def test_other_prerelease_spellings_are_refused(version):
    bash = _bash()
    out = subprocess.run(
        [
            bash,
            str(REPO_ROOT / "installer/tui/linux/build-packages.sh"),
            "--version",
            version,
            "--print-package-version",
        ],
        capture_output=True,
        text=True,
    )
    assert out.returncode != 0
    assert "not a valid version" in out.stderr


# ── Intel Mac (darwin-x64) never holds a release ─────────────────────────────


def _ancestors(jobs: dict, job: str) -> set[str]:
    seen: set[str] = set()
    todo = [job]
    while todo:
        needs = jobs[todo.pop()].get("needs", [])
        for need in [needs] if isinstance(needs, str) else needs:
            if need not in seen:
                seen.add(need)
                todo.append(need)
    return seen


@pytest.mark.parametrize(
    "job",
    [
        "approve-publish",
        "publish-pypi",
        "publish-npm",
        "post-publish-smoke",
        "approve-publish-rc",
        "publish-pypi-rc",
        "publish-npm-rc",
        "post-publish-smoke-rc",
        "github-release-rc",
        "github-release",
        ATTACH_JOB,
        "tui-installers-complete",
        "windows-setup",
        "build-desktop-installers",
        "redeploy-website",
    ],
)
def test_nothing_that_publishes_waits_for_an_intel_mac_job(publish, job):
    assert not _ancestors(publish, job) & set(INTEL_JOBS)
    assert "intel" not in publish[job].get("if", "")


# ── An RC publishes before its installers ─────────────────────────────────────

INSTALLER_JOBS = {
    "build-desktop-installers",
    "tui-binaries",
    "tui-installers",
    "tui-installers-complete",
    "windows-setup",
    "approve-publish",
}
RC_FIRST_STEP = (
    "approve-publish-rc",
    "publish-pypi-rc",
    "publish-npm-rc",
    "post-publish-smoke-rc",
    "github-release-rc",
)


@pytest.mark.parametrize("job", RC_FIRST_STEP)
def test_an_rcs_first_step_waits_for_no_installer(publish, job):
    if job in ("approve-publish-rc", "github-release-rc"):
        assert IS_RC in publish[job]["if"]
    # GitHub starts a job once every job it needs has finished, even one it then
    # skips, so a single installer ancestor would hold the RC's packages again.
    assert not _ancestors(publish, job) & INSTALLER_JOBS


def test_an_rcs_first_step_still_requires_the_core_check_and_what_it_publishes(
    publish,
):
    ancestors = _ancestors(publish, "github-release-rc")
    assert {
        "core-check",
        "rc-flagship",
        "build-gaiacpp",
        "build-tui",
        "build-pypi",
        "build-npm",
    } <= ancestors


def test_the_full_release_adds_the_installers_to_the_rcs_pre_release(publish):
    job = publish["github-release"]
    assert "github-release-rc" in job["needs"]
    assert f"({NOT_RC} || needs.github-release-rc.result == 'success')" in job["if"]
    # A final still publishes its packages first, through approve-publish.
    for need in ("post-publish-smoke", "publish-npm"):
        assert f"({IS_RC} || needs.{need}.result == 'success')" in job["if"]
    # Installers stay required for an RC, as for a final.
    for need in ("build-desktop-installers", "tui-installers-complete"):
        assert f"needs.{need}.result == 'success'" in job["if"]


def test_the_rcs_pre_release_ships_everything_but_the_installers(publish):
    early = [s.get("name") for s in publish["github-release-rc"]["steps"]]
    full = [s.get("name") for s in publish["github-release"]["steps"]]
    assert not [n for n in early if n and "Desktop Installer" in n]
    assert "Download the combined Windows setup" not in early
    # The shared steps are the full release's own, not copies.
    shared = [n for n in early if n and n in full]
    for name in shared:
        assert _step(publish["github-release-rc"], name) == _step(
            publish["github-release"], name
        ), name
    for name in (
        "Sign with Sigstore",
        "Attach and checksum the gaia core",
        "Attach and checksum gaiacpp",
        "Attach the flagship agent (release candidate)",
        "Create GitHub Release with bounded rate-limit retry",
    ):
        assert name in shared, name
    notes = _step(
        publish["github-release-rc"], "Write the first notes (release candidate)"
    )
    assert "still being built and tested" in notes["run"]
    assert "@RUN_URL@" in notes["run"]


def test_the_gated_builds_leave_darwin_x64_out(publish):
    assert "darwin-x64" not in publish["rc-flagship"]["with"]["platforms"]
    assert "darwin-x64" not in publish["tui-installers"]["with"]["platforms"]


def test_the_intel_mac_builds_run_beside_the_release(publish):
    flagship = publish["rc-flagship-intel"]
    assert flagship["uses"] == "./.github/workflows/build_gaiapy.yml"
    assert flagship["with"]["platforms"] == "darwin-x64"
    assert flagship["needs"] == "validate"
    assert IS_RC in flagship["if"]

    tui = publish["tui-installers-intel"]
    assert tui["uses"] == "./.github/workflows/tui_installers.yml"
    assert tui["with"]["platforms"] == "darwin-x64"
    assert tui["with"]["sidecar"] == SIDECAR
    assert tui["with"]["build_binaries"] is False
    # A final builds one only when its flagship lock pins an Intel agent.
    assert "needs.validate.outputs.intel_mac_package == 'true'" in tui["if"]
    assert "needs.rc-flagship-intel.result == 'success'" in tui["if"]
    assert "rc-flagship" not in tui["needs"]
    # A final with no Intel package still freezes the Intel core for install.sh.
    core = publish["core-intel"]
    assert core["uses"] == "./.github/workflows/build_core.yml"
    assert core["with"]["platforms"] == "darwin-x64"
    assert core["with"]["artifact_prefix"] == "tui-"
    assert "needs.validate.outputs.intel_mac_package != 'true'" in core["if"]
    for job in (flagship, tui, core):
        assert "environment" not in job


def test_the_late_attach_runs_for_every_tag_once_the_release_exists(publish):
    job = publish["github-release-intel"]
    assert set(job["needs"]) >= {
        "github-release",
        ATTACH_JOB,
        "rc-flagship-intel",
        "core-intel",
        "tui-installers-intel",
    }
    assert "!cancelled()" in job["if"]
    assert "needs.github-release.result == 'success'" in job["if"]
    assert IS_RC not in job["if"] and "intel" not in job["if"]
    assert "environment" not in job
    assert job["permissions"] == {"contents": "write", "actions": "write"}
    run = "\n".join(s.get("run", "") for s in job["steps"])
    assert "util/intel_mac_release_assets.py" in run
    assert "gh release upload" not in run  # through gh_retry, as gh_
    assert 'gh_ release upload "${TAG}"' in run and "--clobber" in run
    assert "gh_ release edit" in run and "deploy_website.yml" in run
    # The completeness check reads the release after the Intel files land.
    assert "github-release-intel" in publish["release-assets-complete"]["needs"]


def test_the_release_attaches_no_intel_mac_file_itself(publish):
    steps = {s.get("name"): s for s in publish["github-release"]["steps"]}
    pattern = steps["Download the flagship agent builds (release candidate)"]["with"][
        "pattern"
    ]
    # Artifacts are named gaia-agent-<key>; only the file inside carries .exe.
    freeze = next(j for j in _jobs("build_gaiapy.yml").values() if "strategy" in j)
    upload = next(
        st
        for st in freeze["steps"]
        if "upload-artifact" in st.get("uses", "")
        and "matrix.key" in st["with"]["name"]
    )
    assert upload["with"]["name"] == "gaia-agent-${{ matrix.key }}"
    keys = "win32-x64,darwin-arm64,linux-x64"
    assert pattern == f"gaia-agent-{{{keys}}}"
    built = {leg["key"] for leg in freeze["strategy"]["matrix"]["include"]}
    assert set(keys.split(",")) <= built
    core = steps["Attach and checksum the gaia core"]["run"]
    assert "darwin-x64" not in core


def test_validate_says_whether_a_final_ships_an_intel_package(publish):
    validate = publish["validate"]
    assert validate["outputs"]["intel_mac_package"] == (
        "${{ steps.intel.outputs.package }}"
    )
    run = _step(validate, "Does this release ship an Intel Mac package")["run"]
    assert "platform_has_sidecar('darwin-x64')" in run


@pytest.mark.parametrize(
    "workflow, ceiling", [("build_core.yml", 30), ("build_gaiapy.yml", 45)]
)
def test_a_dead_intel_mac_runner_fails_in_minutes(workflow, ceiling):
    freeze = _jobs(workflow)["freeze"]
    assert freeze["timeout-minutes"] == "${{ matrix.timeout }}"
    (leg,) = [
        m for m in freeze["strategy"]["matrix"]["include"] if m["key"] == "darwin-x64"
    ]
    assert leg["os"].startswith("macos-") and "intel" in leg["os"]
    assert leg["required"] is False
    assert 0 < leg["timeout"] <= ceiling
    if workflow == "build_gaiapy.yml":
        # This leg now builds and runs gaiacpp too. A stuck Intel PyInstaller
        # must still fail before it consumes the additional build time.
        assert 0 < _step(freeze, "Freeze one-file binary")["timeout-minutes"] <= 25
    for m in freeze["strategy"]["matrix"]["include"]:
        assert isinstance(m["timeout"], int), m["key"]


def test_no_job_runs_on_the_intel_mac_image_that_dies_mid_job():
    """actions/runner-images#15596: the machine stops, so no step limit can end it."""
    workflows = WORKFLOWS.glob("*.yml")
    using = [
        f"{path.name}:{number}"
        for path in workflows
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if "macos-26-intel" in line.split("#")[0]
    ]
    assert not using, f"use macos-15-intel: {using}"


@pytest.mark.parametrize("workflow", ["build_core.yml", "build_gaiapy.yml"])
def test_a_leg_nobody_asked_for_needs_no_intel_mac_runner(workflow):
    freeze = _jobs(workflow)["freeze"]
    # It runs on ubuntu-latest, and its concurrency group is apart from the
    # wanted leg's, so a skipped darwin-x64 leg never queues behind a real one.
    assert "&& matrix.os || 'ubuntu-latest'" in freeze["runs-on"]
    assert "'want' || 'skip'" in freeze["concurrency"]["group"]


def test_every_flagship_freeze_step_checks_its_leg_was_asked_for():
    steps = _jobs("build_gaiapy.yml")["freeze"]["steps"]
    assert steps[0]["id"] == "want"
    for step in steps[1:]:
        assert "steps.want.outputs.build == 'true'" in step.get("if", ""), step


def test_the_core_packs_the_rc_flagship_only_for_a_real_engine_leg():
    cond = _jobs("build_core.yml")["rc-flagship"]["if"]
    for platform in ("win32-x64", "darwin-arm64", "linux-x64"):
        assert f"' {platform} '" in cond
    assert "darwin-x64" not in cond


def _plan(tmp_path: Path, platforms: str) -> tuple[int, list[dict], str]:
    (step,) = _jobs("tui_installers.yml")["plan"]["steps"]
    # The step is `python3 - <<'PY' ... PY`; run its Python here.
    run = step["run"]
    script = run[run.index("<<'PY'\n") + len("<<'PY'\n") : run.rindex("\nPY")]
    gh_out = tmp_path / "out"
    done = subprocess.run(
        [sys.executable, "-c", script],
        env=dict(os.environ, PLATFORMS=platforms, GITHUB_OUTPUT=str(gh_out)),
        capture_output=True,
        text=True,
    )
    text = gh_out.read_text(encoding="utf-8") if gh_out.exists() else ""
    legs = json.loads(text.split("=", 1)[1]) if text else []
    return done.returncode, legs, done.stdout


@pytest.mark.parametrize(
    "platforms, expected",
    [
        (
            "darwin-arm64 darwin-x64 linux-x64",
            [("macos", "darwin-arm64 darwin-x64"), ("linux", "linux-x64")],
        ),
        ("darwin-arm64 linux-x64", [("macos", "darwin-arm64"), ("linux", "linux-x64")]),
        # Its own artifact name, so it never collides with the main call's.
        ("darwin-x64", [("macos-intel", "darwin-x64")]),
        ("linux-x64", [("linux", "linux-x64")]),
    ],
)
def test_the_installer_legs_follow_the_platforms_asked_for(
    tmp_path, platforms, expected
):
    code, legs, _ = _plan(tmp_path, platforms)
    assert code == 0
    assert [(leg["label"], leg["platforms"]) for leg in legs] == expected
    for leg in legs:
        # Whole minutes per leg; test_release_download_limits.py checks they fit.
        want = {"macos": (75, 50), "macos-intel": (65, 35), "linux": (75, 80)}
        assert (leg["build_timeout"], leg["smoke_timeout"]) == want[leg["label"]]
        # Each leg downloads every platform it packages.
        for platform in leg["platforms"].split():
            assert fnmatch.fnmatch(platform, leg["artifacts"])


def test_the_installer_jobs_take_their_legs_timeouts():
    jobs = _jobs("tui_installers.yml")
    assert jobs["tui-installers"]["timeout-minutes"] == "${{ matrix.build_timeout }}"
    assert jobs["tui-installers-smoke"]["timeout-minutes"] == (
        "${{ matrix.smoke_timeout }}"
    )


@pytest.mark.parametrize("platforms", ["", "win-x64", "darwin-x64 linux-arm64"])
def test_the_installer_plan_refuses_an_unknown_platform(tmp_path, platforms):
    code, legs, out = _plan(tmp_path, platforms)
    assert code != 0 and legs == []
    assert "::error::" in out


def test_the_installers_default_to_every_package():
    inputs = _triggers("tui_installers.yml")["workflow_call"]["inputs"]
    assert inputs["platforms"]["default"] == "darwin-arm64 darwin-x64 linux-x64"
    core = _jobs("tui_installers.yml")["core"]["with"]["platforms"]
    # linux-arm64's core (install.sh only) rides with linux-x64.
    assert "' linux-arm64'" in core and "' linux-x64 '" in core


def test_the_mac_smoke_test_checks_only_its_legs_platforms():
    run = _step(
        _jobs("tui_installers.yml")["tui-installers-smoke"],
        "macOS — install, verify, uninstall",
    )["run"]
    assert "if want darwin-x64; then" in run
    assert "if ! want darwin-arm64; then" in run
    # The Intel payload check comes first, so an Intel-only leg stops after it.
    assert run.index("if want darwin-x64; then") < run.index("sudo installer -pkg")


def test_the_release_timing_is_reported_and_never_holds_a_release(publish):
    job = publish["release-timing"]
    assert job["continue-on-error"] is True
    assert set(job["needs"]) == {"validate", "github-release-rc", "github-release"}
    assert job["permissions"] == {"contents": "read", "actions": "read"}
    run = job["steps"][-1]["run"]
    assert "gh_retry.py" in run and "GITHUB_STEP_SUMMARY" in run
    for name, other in publish.items():
        needs = other.get("needs", [])
        assert "release-timing" not in ([needs] if isinstance(needs, str) else needs)
