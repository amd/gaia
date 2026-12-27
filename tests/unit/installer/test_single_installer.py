# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The one Windows setup must agree with the desktop app setup it embeds.

It finds, upgrades and refuses around the desktop app by electron-builder's
registry identity, which electron-builder DERIVES from ``appId`` -- so a renamed
appId would leave the setup checking a key nothing writes, and every upgrade
would install a second copy. Nothing at runtime would notice. These tests tie
the .nsi, its build script and its CI smoke test to electron-builder.yml, and
exercise the fetcher that picks which desktop app setup gets embedded.
"""

from __future__ import annotations

import base64
import hashlib
import io
import re
import subprocess
import sys
import urllib.error
import uuid
import zipfile
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
INSTALLER_TUI = REPO_ROOT / "installer" / "tui"
NSI = INSTALLER_TUI / "nsis" / "gaia-setup.nsi"
BUILD_SETUP = INSTALLER_TUI / "nsis" / "build-setup.sh"
SMOKE = INSTALLER_TUI / "nsis" / "smoke-test.ps1"
INSTALLER_NSH = REPO_ROOT / "installer" / "nsis" / "installer.nsh"
ELECTRON_BUILDER = (
    REPO_ROOT / "src" / "gaia" / "apps" / "webui" / "electron-builder.yml"
)
TUI_DEB_BUILD = INSTALLER_TUI / "linux" / "build-packages.sh"
sys.path.insert(0, str(INSTALLER_TUI))

import fetch_agent_ui_setup as fetch  # noqa: E402

# electron-builder's UUIDv5 namespace (app-builder-lib NsisTarget).
ELECTRON_BUILDER_NS = uuid.UUID("50e065bc-3134-11e6-9bab-38c9862bdaf3")


def _nsi() -> str:
    return NSI.read_text(encoding="utf-8")


def _define(name: str) -> str:
    m = re.search(rf'^!define {name}\s+"?([^"\s;]+)"?', _nsi(), re.MULTILINE)
    assert m, f"gaia-setup.nsi no longer defines {name}"
    return m.group(1)


def _electron(key: str) -> str:
    m = re.search(
        rf"^\s*{key}:\s*(\S+)",
        ELECTRON_BUILDER.read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    assert m, f"electron-builder.yml no longer sets {key}"
    return m.group(1)


# ── The desktop app's identity ─────────────────────────────────────────────


def test_ui_guid_is_what_electron_builder_derives_from_app_id():
    expected = str(uuid.uuid5(ELECTRON_BUILDER_NS, _electron("appId")))
    assert _define("UI_GUID") == expected
    # The smoke test checks the same keys on a real install.
    assert f"$uiGuid    = '{expected}'" in SMOKE.read_text(encoding="utf-8")


def test_ui_exe_is_electron_builders_executable_name():
    assert _define("UI_EXE") == f"{_electron('executableName')}.exe"


def test_setup_accepts_the_desktop_app_under_its_earlier_name():
    """A PR's setup embeds the published app, which can still be gaia-desktop.exe."""
    assert _define("LEGACY_UI_EXE") == "gaia-desktop.exe"
    install = _nsi()
    assert re.search(
        r'\$\{IfNot\} \$\{FileExists\} "\$UiDir\\\$\{UI_EXE\}"\s+'
        r'\$\{AndIf\} \$\{FileExists\} "\$UiDir\\\$\{LEGACY_UI_EXE\}"\s+'
        r'StrCpy \$UiExe "\$\{LEGACY_UI_EXE\}"',
        install,
    )
    assert '${AndIf} ${FileExists} "$UiDir\\$UiExe"' in install


def _deb() -> dict:
    deb = yaml.safe_load(ELECTRON_BUILDER.read_text(encoding="utf-8")).get("deb")
    assert deb, "electron-builder.yml no longer defines the Debian target"
    return deb


def _fpm_relations(deb: dict) -> list[tuple[str, str]]:
    """(field, value) for every Debian relationship passed through to fpm."""
    out = []
    for arg in deb.get("fpm", []):
        m = re.match(
            r"--(?:deb-)?(replaces|conflicts|breaks|provides|field)[= ](.*)", arg
        )
        if m:
            out.append((m.group(1), m.group(2).strip().strip("'\"")))
    return out


def test_linux_desktop_package_has_a_distinct_debian_identity():
    tui_name = re.search(
        r'^readonly PKG_NAME="([^"]+)"', TUI_DEB_BUILD.read_text(encoding="utf-8"), re.M
    )
    assert tui_name, "build-packages.sh no longer sets PKG_NAME"
    assert _deb().get("packageName") == "gaia-desktop"
    assert tui_name.group(1) == "gaia"
    assert _deb()["packageName"] != tui_name.group(1)


def test_desktop_deb_takes_over_files_from_the_old_desktop_package_named_gaia():
    assert ("replaces", "gaia") in _fpm_relations(_deb())


@pytest.mark.parametrize("field", ["breaks", "conflicts"])
def test_desktop_deb_never_forces_the_terminal_package_out(field):
    # Old desktop builds and the terminal package are both `gaia` on the same
    # version numbers, so any Breaks/Conflicts on `gaia` also removes the
    # terminal app (or makes dpkg -i refuse) -- the bug this package name fixes.
    for name, value in _fpm_relations(_deb()):
        if name == "field":
            assert not re.search(rf"(?i)^{field}\s*:.*\bgaia\b(?!-)", value), value
        else:
            assert not (name == field and re.match(r"gaia\b(?!-)", value)), value


def test_old_desktop_package_postrm_accepts_disappear():
    # Once every file of an old `gaia` desktop install is replaced, dpkg runs
    # its postrm with `disappear`; that must not remove the gaia-desktop link.
    postrm = (REPO_ROOT / "installer" / "debian" / "postrm").read_text(encoding="utf-8")
    case = re.search(r"^\s*([a-z|-]*\bdisappear\b[a-z|-]*)\)\s*;;", postrm, re.M)
    assert case, "postrm must treat `disappear` as a no-op"
    assert "remove" not in case.group(1).split("|")


def test_documented_uninstall_names_the_desktop_package():
    pkg = _deb()["packageName"]
    for doc in (
        "guides/install.mdx",
        "guides/agent-ui/getting-started.mdx",
        "deployment/ui.mdx",
    ):
        text = (REPO_ROOT / "docs" / doc).read_text(encoding="utf-8")
        assert f"sudo apt remove {pkg}" in text, doc


def test_build_script_accepts_exactly_electron_builders_windows_artifact_name():
    artifact = re.search(
        r"^win:.*?artifactName:\s*(\S+)",
        ELECTRON_BUILDER.read_text(encoding="utf-8"),
        re.MULTILINE | re.DOTALL,
    ).group(1)
    produced = artifact.replace("${version}", "1.2.3").replace("${arch}", "x64")
    produced = produced.replace("${ext}", "exe")
    assert produced == fetch.setup_name("1.2.3")
    pattern = re.search(r"=~ (\^gaia-agent-ui-\S+\$) \]\]", BUILD_SETUP.read_text())
    assert pattern, "build-setup.sh no longer validates the --agent-ui-setup name"
    assert re.match(pattern.group(1), produced)


def test_build_script_accepts_a_release_candidates_desktop_app_setup():
    pattern = re.search(r"=~ (\^gaia-agent-ui-\S+\$) \]\]", BUILD_SETUP.read_text())
    m = re.match(pattern.group(1), fetch.setup_name("0.25.0-rc.2"))
    assert m and m.group(1) == "0.25.0-rc.2"


def _setup_version_pattern() -> str:
    m = re.search(r'"\$\{VERSION\}" =~ (\^\S+\$) \]\]', BUILD_SETUP.read_text())
    assert m, "build-setup.sh no longer validates --version"
    return m.group(1)


@pytest.mark.parametrize(
    "version,quad",
    [("0.25.0", "0.25.0.0"), ("0.25.0-rc.2", "0.25.0.0"), ("1.2.3-rc.12", "1.2.3.0")],
)
def test_setup_version_keeps_a_numeric_windows_form(version, quad):
    m = re.match(_setup_version_pattern(), version)
    assert m and f"{m.group(1)}.0" == quad
    assert '"-DVERSION_QUAD=${VERSION_QUAD}"' in BUILD_SETUP.read_text()
    assert 'VIProductVersion "${VERSION_QUAD}"' in _nsi()


@pytest.mark.parametrize("version", ["v0.25.0", "0.25.0-rc2", "0.25.0-beta.1", "0.25"])
def test_setup_version_refuses_anything_without_a_numeric_form(version):
    assert not re.match(_setup_version_pattern(), version)


def test_the_desktop_app_installs_per_user_like_electron_builder_yml_asks():
    assert _electron("perMachine") == "false"
    assert "/S /currentuser" in _nsi()


# ── The component choice ───────────────────────────────────────────────────


def test_neither_component_is_forced_on():
    # The pre-consolidation setup marked the terminal `SectionIn RO`.
    for sec in ("SecUI", "SecMain"):
        body = re.search(
            rf'^Section "[^"]+" {sec}\n(.*?)^SectionEnd', _nsi(), re.M | re.S
        )
        assert body, f"no visible section {sec}"
        assert "SectionIn RO" not in body.group(1)


def test_an_empty_choice_is_refused_on_the_page_and_on_the_command_line():
    nsi = _nsi()
    leave = re.search(r"^Function ComponentsLeave\n(.*?)^FunctionEnd", nsi, re.M | re.S)
    assert leave and "Abort" in leave.group(1)
    assert "EnableWindow $0 0" in nsi, "Next is not disabled with nothing chosen"
    assert "must name at least one component" in nsi


def test_terminal_profile_runs_only_with_the_terminal():
    sync = re.search(
        r"^Function SyncHiddenSections\n(.*?)^FunctionEnd", _nsi(), re.M | re.S
    )
    assert sync and "${SecTerminalProfile}" in sync.group(1)
    assert "${SecMain}" in sync.group(1)


def test_smoke_test_reports_locks_after_an_unexpected_both_components_rerun():
    smoke = SMOKE.read_text(encoding="utf-8")
    assert "function Write-LockDiagnostics([string[]]$Paths)" in smoke
    assert "Wait-Writable $path -Seconds 5" in smoke
    assert "no GAIA processes were running after the failed setup" in smoke
    step = re.search(r"# ── 5\..*?(?=# ── 6\.)", smoke, re.M | re.S)
    assert step, "smoke-test.ps1 no longer covers rerunning both components"
    assert "$bothExecutables = @(" in step.group(0)
    assert "Write-LockDiagnostics $bothExecutables" in step.group(0)


def test_exit_codes_are_distinct_and_the_smoke_test_checks_them():
    codes = {
        name: int(value)
        for name, value in re.findall(r"^!define (EXIT_\w+)\s+(\d+)", _nsi(), re.M)
    }
    assert set(codes) == {"EXIT_RUNNING", "EXIT_USAGE", "EXIT_CONFLICT", "EXIT_PARTIAL"}
    assert len(set(codes.values())) == len(codes)
    assert 0 not in codes.values() and 1 not in codes.values()
    smoke = SMOKE.read_text(encoding="utf-8")
    for name in ("EXIT_RUNNING", "EXIT_USAGE", "EXIT_CONFLICT"):
        assert f"-ne {codes[name]})" in smoke, f"smoke-test.ps1 never expects {name}"


def test_running_app_refusal_retries_for_a_bounded_time_before_failing():
    body = re.search(
        r"^Function AbortIfRunning\n(.*?)^FunctionEnd", _nsi(), re.M | re.S
    )
    assert body, "gaia-setup.nsi no longer checks a running app before install"
    code = body.group(1)
    assert "StrCpy $R6 20" in code
    assert "IntOp $R6 $R6 - 1" in code
    assert "Sleep 500" in code
    assert "Goto wait_for_file" in code
    assert 'DetailPrint "Waiting for $R8 to be released..."' in code
    assert "SetErrorLevel ${EXIT_RUNNING}" in code


def test_every_section_is_ordered_ahead_of_the_code_that_names_it():
    # A section index only exists below its Section line; naming one earlier
    # expands to nothing, which -WX turns into a build failure -- but only on a
    # Windows runner. This catches it anywhere.
    nsi = _nsi()
    first_use = {
        sec: nsi.index(f"${{{sec}}}")
        for sec in ("SecUI", "SecMain", "SecTerminalProfile")
    }
    for sec, pos in first_use.items():
        assert nsi.index(f" {sec}\n") < pos, f"{sec} is used before it is defined"


def test_developer_build_is_refused_not_migrated():
    nsi = _nsi()
    assert _define("DEV_SETTINGS_KEY") == r"Software\AMD\GAIA"
    on_init = re.search(
        r"^Function \.onInit\n(.*?)^FunctionEnd", nsi, re.M | re.S
    ).group(1)
    assert "${DEV_SETTINGS_KEY}" in on_init and "EXIT_CONFLICT" in on_init
    # gaia.nsi's uninstaller re-execs from %TEMP% and edits PATH; running it
    # from here would race this setup's own PATH update. The only program this
    # setup runs is the embedded desktop app setup.
    launched = re.findall(r"^\s*ExecWait '([^']+)'", nsi, re.M)
    assert launched == ['"$PLUGINSDIR\\${UI_SETUP_NAME}" /S /currentuser']


# ── fetch_agent_ui_setup ───────────────────────────────────────────────────


def _setup_bytes(size: int = fetch.MIN_BYTES) -> bytes:
    return b"MZ" + b"\0" * (size - 2)


def test_verify_accepts_a_real_looking_setup(tmp_path):
    path = tmp_path / fetch.setup_name("0.25.0")
    path.write_bytes(_setup_bytes())
    assert fetch.verify(path, "0.25.0") == path


@pytest.mark.parametrize(
    "version,head,size,match",
    [
        ("0.24.1", b"MZ", fetch.MIN_BYTES, "expected"),
        ("0.25.0", b"<h", fetch.MIN_BYTES, "not a Windows"),
        ("0.25.0", b"MZ", 1000, "floor"),
    ],
    ids=["wrong-version", "not-pe", "truncated"],
)
def test_verify_refuses_the_wrong_version_a_non_pe_or_a_truncated_file(
    tmp_path, version, head, size, match
):
    path = tmp_path / fetch.setup_name(version)
    path.write_bytes(head + b"\0" * (size - len(head)))
    with pytest.raises(SystemExit, match=match):
        fetch.verify(path, "0.25.0")


@pytest.mark.parametrize("tag", ["latest", "v0.15.4.1", "v0.25.0-rc.2"])
def test_release_source_refuses_a_tag_that_is_not_a_version(tmp_path, tag):
    with pytest.raises(SystemExit, match="vX.Y.Z"):
        fetch.from_release("amd/gaia", tag, tmp_path)


def _sha512_b64(data: bytes) -> str:
    return base64.b64encode(hashlib.sha512(data).digest()).decode("ascii")


def _latest_yml(name: str, sha512: str) -> bytes:
    # The shape electron-builder writes, including the top-level duplicate.
    return (
        f"version: 0.25.0\nfiles:\n  - url: {name}.blockmap\n    sha512: other==\n"
        f"  - url: {name}\n    sha512: {sha512}\n    size: 1\n"
        f"path: {name}\nsha512: {sha512}\n"
    ).encode()


def _serve(monkeypatch, assets: dict[str, bytes]) -> list[str]:
    """Stand in for the release-asset host; never the gh CLI or the REST API."""
    fetched: list[str] = []

    def download(url):
        fetched.append(url)
        if url not in assets:
            raise AssertionError(f"unexpected download {url}")
        return assets[url]

    def no_gh(args):
        raise AssertionError(f"the release source must not call gh: {args}")

    monkeypatch.setattr(fetch, "_download", download)
    monkeypatch.setattr(fetch, "_gh", no_gh)
    return fetched


def _asset_url(tag: str, name: str) -> str:
    return f"https://github.com/amd/gaia/releases/download/{tag}/{name}"


def test_release_source_takes_a_release_candidates_setup_by_its_npm_version(
    tmp_path, monkeypatch
):
    name = fetch.setup_name("0.25.0-rc.2")
    data = _setup_bytes()
    _serve(monkeypatch, {_asset_url("v0.25.0-rc2", name): data})
    sha = hashlib.sha256(data).hexdigest()
    path = fetch.from_release("amd/gaia", "v0.25.0-rc2", tmp_path, sha)
    assert path == tmp_path / name
    assert path.read_bytes() == data


def test_release_source_refuses_a_setup_that_misses_its_pinned_sha256(
    tmp_path, monkeypatch
):
    name = fetch.setup_name("0.24.1")
    _serve(monkeypatch, {_asset_url("v0.24.1", name): _setup_bytes()})
    with pytest.raises(SystemExit, match="sha256"):
        fetch.from_release("amd/gaia", "v0.24.1", tmp_path, "0" * 64)
    assert not (tmp_path / name).exists()


def test_release_source_without_a_pin_checks_the_releases_latest_yml(
    tmp_path, monkeypatch
):
    name = fetch.setup_name("0.25.0")
    data = _setup_bytes()
    fetched = _serve(
        monkeypatch,
        {
            _asset_url("v0.25.0", "latest.yml"): _latest_yml(name, _sha512_b64(data)),
            _asset_url("v0.25.0", name): data,
        },
    )
    assert fetch.from_release("amd/gaia", "v0.25.0", tmp_path) == tmp_path / name
    assert fetched[0].endswith("/latest.yml")


def test_release_source_without_a_pin_refuses_a_setup_latest_yml_disagrees_with(
    tmp_path, monkeypatch
):
    name = fetch.setup_name("0.25.0")
    _serve(
        monkeypatch,
        {
            _asset_url("v0.25.0", "latest.yml"): _latest_yml(name, "bogus=="),
            _asset_url("v0.25.0", name): _setup_bytes(),
        },
    )
    with pytest.raises(SystemExit, match="sha512"):
        fetch.from_release("amd/gaia", "v0.25.0", tmp_path)


def test_release_source_refuses_a_latest_yml_that_does_not_list_the_setup(
    tmp_path, monkeypatch
):
    other = _latest_yml(fetch.setup_name("0.24.1"), "x==")
    _serve(monkeypatch, {_asset_url("v0.25.0", "latest.yml"): other})
    with pytest.raises(SystemExit, match="no sha512"):
        fetch.from_release("amd/gaia", "v0.25.0", tmp_path)


def test_release_source_reuses_a_cached_setup_only_when_it_still_matches(
    tmp_path, monkeypatch
):
    name = fetch.setup_name("0.24.1")
    data = _setup_bytes()
    sha = hashlib.sha256(data).hexdigest()
    (tmp_path / name).write_bytes(data)
    assert _serve(monkeypatch, {}) == []
    assert fetch.from_release("amd/gaia", "v0.24.1", tmp_path, sha) == tmp_path / name

    (tmp_path / name).write_bytes(b"MZ corrupted")
    fetched = _serve(monkeypatch, {_asset_url("v0.24.1", name): data})
    fetch.from_release("amd/gaia", "v0.24.1", tmp_path, sha)
    assert fetched == [_asset_url("v0.24.1", name)]
    assert (tmp_path / name).read_bytes() == data


@pytest.mark.parametrize(
    "code,match", [(404, "unpublished"), (403, "rate limiting"), (429, "rate limiting")]
)
def test_download_names_a_missing_asset_apart_from_a_refused_one(
    monkeypatch, code, match
):
    def urlopen(req, timeout):
        raise urllib.error.HTTPError(req.full_url, code, "x", {}, None)

    monkeypatch.setattr(fetch.urllib.request, "urlopen", urlopen)
    with pytest.raises(SystemExit, match=match):
        fetch._download("https://github.com/amd/gaia/releases/download/v1.0.0/x")


def test_gh_reports_a_rate_limit_as_a_rate_limit_not_a_missing_thing(monkeypatch):
    err = b"HTTP 403: API rate limit exceeded for installation. (https://api.github.com/...)"

    def run(*_a, **_k):
        return subprocess.CompletedProcess([], 1, b"", err)

    monkeypatch.setattr(fetch.subprocess, "run", run)
    with pytest.raises(SystemExit, match="rate limit.*Nothing is missing"):
        fetch._gh(["api", "repos/amd/gaia/actions/runs/1/artifacts"])


class _FakeGitHub:
    """publish.yml's runs, its gate job and its artifacts, as a sequence of polls."""

    def __init__(self, polls, archive=b""):
        self.polls = list(polls)
        self.archive = archive
        self.current = None

    def api(self, path):
        if "/workflows/" in path:
            self.current = self.polls.pop(0) if self.polls else self.current
            return {"workflow_runs": self.current.get("runs", [])}
        if path.split("?")[0].endswith("/jobs"):
            gate = self.current.get("gate")
            return {"jobs": [{"name": "Validate Release"}, *([gate] if gate else [])]}
        return {"artifacts": self.current.get("artifacts", [])}

    def gh(self, args):
        assert args[0] == "api" and args[1].endswith("/zip")
        return self.archive


def _zip(name: str, data: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(name, data)
        zf.writestr("latest.yml", b"version: x")
    return buf.getvalue()


RUN = {
    "id": 7,
    "run_number": 3,
    "head_branch": "v0.25.0",
    "status": "in_progress",
    "conclusion": None,
    "html_url": "u",
}
GATE = "Build Desktop Installers / Build complete"
PENDING = {"name": GATE, "status": "in_progress", "conclusion": None}
PASSED = {"name": GATE, "status": "completed", "conclusion": "success"}
ARTIFACT = [{"id": 9, "expired": False}]


def _install(monkeypatch, fake):
    monkeypatch.setattr(fetch, "_api", fake.api)
    monkeypatch.setattr(fetch, "_gh", fake.gh)
    monkeypatch.setattr(fetch.time, "sleep", lambda _s: None)


def _fetch(tmp_path, wait_minutes=5):
    return fetch.from_publish_run("amd/gaia", "abc", "0.25.0", tmp_path, wait_minutes)


def test_publish_run_source_waits_for_the_run_then_its_checks(tmp_path, monkeypatch):
    name = fetch.setup_name("0.25.0")
    fake = _FakeGitHub(
        [
            {"runs": []},
            # Uploaded mid-build, before validation: present but not yet trusted.
            {"runs": [RUN], "gate": PENDING, "artifacts": ARTIFACT},
            {"runs": [RUN], "gate": PASSED, "artifacts": ARTIFACT},
        ],
        archive=_zip(name, _setup_bytes()),
    )
    _install(monkeypatch, fake)
    path = _fetch(tmp_path)
    assert path == tmp_path / name and path.read_bytes()[:2] == b"MZ"
    assert fake.polls == []


def test_publish_run_source_refuses_a_setup_that_failed_its_checks(
    tmp_path, monkeypatch
):
    failed = dict(PASSED, conclusion="failure")
    _install(
        monkeypatch,
        _FakeGitHub([{"runs": [RUN], "gate": failed, "artifacts": ARTIFACT}]),
    )
    with pytest.raises(SystemExit, match="failed its own checks"):
        _fetch(tmp_path)
    assert not list(tmp_path.iterdir())


def test_publish_run_source_ignores_another_tags_run_on_the_same_commit(
    tmp_path, monkeypatch
):
    rc = dict(RUN, id=6, run_number=9, head_branch="v0.25.0-rc.1")
    _install(
        monkeypatch,
        _FakeGitHub([{"runs": [rc], "gate": PASSED, "artifacts": ARTIFACT}]),
    )
    with pytest.raises(SystemExit, match="no publish.yml push run for v0.25.0"):
        _fetch(tmp_path, wait_minutes=0)


def test_publish_run_source_finds_a_release_candidates_own_run(tmp_path, monkeypatch):
    # The RC's publish.yml run passes its own SHA: its tag is v0.25.0-rc2, its
    # desktop app setup is named for 0.25.0-rc.2, and the final's run on the same
    # commit must not be taken instead.
    name = fetch.setup_name("0.25.0-rc.2")
    final = dict(RUN, id=8, run_number=12)
    rc = dict(RUN, id=6, run_number=9, head_branch="v0.25.0-rc2")
    fake = _FakeGitHub(
        [{"runs": [final, rc], "gate": PASSED, "artifacts": ARTIFACT}],
        archive=_zip(name, _setup_bytes()),
    )
    _install(monkeypatch, fake)
    path = fetch.from_publish_run("amd/gaia", "abc", "0.25.0-rc.2", tmp_path, 5)
    assert path == tmp_path / name


@pytest.mark.parametrize("version", ["0.25.0-rc2", "v0.25.0", "0.15.4.1"])
def test_publish_run_source_refuses_a_version_that_names_no_release(tmp_path, version):
    with pytest.raises(SystemExit, match="vX.Y.Z or vX.Y.Z-rcN"):
        fetch.from_publish_run("amd/gaia", "abc", version, tmp_path, 0)


def test_publish_run_source_fails_loudly_when_the_run_ended_before_its_checks(
    tmp_path, monkeypatch
):
    done = dict(RUN, status="completed", conclusion="cancelled")
    _install(monkeypatch, _FakeGitHub([{"runs": [done], "gate": PENDING}]))
    with pytest.raises(SystemExit, match="without its 'Build complete' job completing"):
        _fetch(tmp_path)


def test_publish_run_source_points_at_the_release_once_the_artifact_expired(
    tmp_path, monkeypatch
):
    done = dict(RUN, status="completed", conclusion="success")
    _install(
        monkeypatch, _FakeGitHub([{"runs": [done], "gate": PASSED, "artifacts": []}])
    )
    with pytest.raises(SystemExit, match="--release v0.25.0"):
        _fetch(tmp_path)


def test_publish_run_source_times_out_rather_than_waiting_forever(
    tmp_path, monkeypatch
):
    _install(monkeypatch, _FakeGitHub([{"runs": [RUN], "gate": PENDING}]))
    with pytest.raises(SystemExit, match="timed out after 0 min"):
        _fetch(tmp_path, wait_minutes=0)


def test_publish_run_source_refuses_an_artifact_for_another_version(
    tmp_path, monkeypatch
):
    fake = _FakeGitHub(
        [{"runs": [RUN], "gate": PASSED, "artifacts": ARTIFACT}],
        archive=_zip(fetch.setup_name("0.24.9"), _setup_bytes()),
    )
    _install(monkeypatch, fake)
    with pytest.raises(SystemExit, match="has no gaia-agent-ui-0.25.0-x64-setup.exe"):
        _fetch(tmp_path)
    assert not list(tmp_path.iterdir())


def test_main_requires_exactly_one_source(tmp_path):
    with pytest.raises(SystemExit):
        fetch.main(["--out", str(tmp_path)])
    with pytest.raises(SystemExit):
        fetch.main(
            ["--release", "v1.0.0", "--publish-run-sha", "abc", "--out", str(tmp_path)]
        )
    with pytest.raises(SystemExit):
        fetch.main(["--publish-run-sha", "abc", "--out", str(tmp_path)])


def test_workflow_attaches_the_windows_setup_to_the_release_not_r2():
    # Users get the setup from the GitHub release; an R2 copy has no reader.
    wf = (REPO_ROOT / ".github" / "workflows" / "release_components.yml").read_text(
        encoding="utf-8"
    )
    assert "publish-windows-setup:" not in wf
    job = re.search(
        r"^  github-release-installers:\n(.*?)(?=^  \S|\Z)", wf, re.M | re.S
    )
    assert job, "release_components.yml has no github-release-installers job"
    assert "name: windows-setup" in job.group(1)
    assert "--platform win-x64" in job.group(1)
    hub = re.search(r"^  terminal-hub:\n(.*?)(?=^  \S)", wf, re.M | re.S)
    assert hub, "release_components.yml has no terminal-hub job"
    assert "windows-setup" not in hub.group(1)
    assert "artifacts.py" not in hub.group(1)


def _function(name: str) -> str:
    m = re.search(rf"^Function {name}\r?\n(.*?)^FunctionEnd", _nsi(), re.M | re.S)
    assert m, f"gaia-setup.nsi has no Function {name}"
    return m.group(1)


def test_finish_page_offers_each_app_its_own_checkbox():
    nsi = _nsi()
    assert "!define MUI_FINISHPAGE_RUN_FUNCTION LaunchDesktopApp" in nsi
    assert '!define MUI_FINISHPAGE_RUN_TEXT "Open GAIA Agent UI"' in nsi
    assert "!define MUI_FINISHPAGE_SHOWREADME_FUNCTION LaunchTerminal" in nsi
    assert '!define MUI_FINISHPAGE_SHOWREADME_TEXT "Open GAIA Terminal UI"' in nsi
    # Both checked by default: the user chose to install both.
    assert "SHOWREADME_NOTCHECKED" not in nsi
    assert "RUN_NOTCHECKED" not in nsi
    assert "Start ${SETUP_NAME}" not in nsi


def test_each_checkbox_opens_only_its_own_app():
    desktop = _function("LaunchDesktopApp")
    terminal = _function("LaunchTerminal")
    assert "$UiExe" in desktop and "$LaunchExe" not in desktop
    assert "$LaunchExe" in terminal and "$UiExe" not in terminal


def test_finish_page_hides_and_unchecks_apps_that_were_not_installed():
    # MUI runs a checked box's function even when it is hidden, so hiding
    # alone would still launch an app that isn't there.
    show = _function("FinishShow")
    for var, box in (
        ("$UiDir", "$mui.FinishPage.Run"),
        ("$LaunchExe", "$mui.FinishPage.ShowReadme"),
    ):
        block = re.search(
            rf'\$\{{If\}} {re.escape(var)} == ""\r?\n(.*?)\$\{{EndIf\}}', show, re.S
        )
        assert block, f"FinishShow does not handle a missing {var}"
        assert f"SendMessage {box} ${{BM_SETCHECK}} ${{BST_UNCHECKED}}" in block.group(
            1
        )
        assert f"ShowWindow {box} ${{SW_HIDE}}" in block.group(1)
    # The hook must sit right before the finish page, or it attaches to another page.
    nsi = _nsi()
    hook = nsi.index("!define MUI_PAGE_CUSTOMFUNCTION_SHOW FinishShow")
    between = nsi[hook : nsi.index("!insertmacro MUI_PAGE_FINISH")]
    assert "!insertmacro" not in between


def test_documentation_links_open_the_docs_not_the_home_page():
    # The site root is the marketing page; the docs live under /docs/.
    nsi = _nsi()
    assert _define("DOCS_URL") == "https://amd-gaia.ai/docs"
    assert '!define MUI_FINISHPAGE_LINK_LOCATION "${DOCS_URL}"' in nsi
    assert "Details: ${PRODUCT_URL}" not in nsi


def test_setup_leaves_lemonade_to_gaia():
    # GAIA runs its own Lemonade under ~/.gaia. A bundled system MSI would add a
    # second server, and its install kills every lemond.exe, GAIA's own included.
    for script in (_nsi(), INSTALLER_NSH.read_text(encoding="utf-8")):
        assert "msiexec" not in script.lower()
        assert ".msi" not in script.lower()
    for workflow in ("build-installers.yml", "windows_setup.yml"):
        text = (REPO_ROOT / ".github" / "workflows" / workflow).read_text(
            encoding="utf-8"
        )
        assert "lemonade-sdk/lemonade/releases" not in text, workflow
        assert not re.search(r"\.msi\b", text), workflow
    assert "--lemonade-msi" not in BUILD_SETUP.read_text(encoding="utf-8")
