# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Downloading gaiacode from a release: an archive, unpacked into its own folder."""

import hashlib
import io
import json
import tarfile
import zipfile
from pathlib import Path

import pytest

import gaia.config as config_mod
from gaia.daemon.sidecars import fetch, gaiacpp_fetch
from gaia.daemon.sidecars.errors import IntegrityError, PlatformError
from gaia.ui.routers import agent_programs

NAME = "gaiacode"
PROGRAM = b"gaiacode-binary " * 4000
SKILL = b"---\nname: fix-ci\ndescription: x\n---\nbody\n"


@pytest.fixture(autouse=True)
def _own_state(tmp_path, monkeypatch):
    monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("GAIA_GAIACODE_PATH", raising=False)
    monkeypatch.setattr(
        gaiacpp_fetch.plat, "current_platform_key", lambda *a, **k: "win32-x64"
    )
    monkeypatch.setattr(
        fetch, "native_flagship_stamp", lambda path, name="gaiacpp": "0.26.1"
    )
    # The lookup reads no PATH and no packaged folder: only this test's home.
    monkeypatch.setattr("gaia.frozen.is_frozen", lambda: False)
    agent_programs._sizes.update(at=None, values={}, reasons={})
    agent_programs._coding.update(size=None, reason=None, code=None)
    for job in agent_programs._jobs.values():
        job.update(state="idle", bytes_done=0, bytes_total=None, error=None)


def _exe():
    return fetch.native_flagship_executable_name(NAME)


def _zip(members):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        for name, content in members.items():
            z.writestr(name, content)
    return data.getvalue()


def _publish(tmp_path, monkeypatch, archive, asset=None):
    """A folder laid out like a release's gaiacode assets."""
    folder = tmp_path / "release"
    folder.mkdir(exist_ok=True)
    asset = asset or gaiacpp_fetch.PROGRAMS[NAME].assets["win32-x64"]
    (folder / asset).write_bytes(archive)
    sha = hashlib.sha256(archive).hexdigest()
    (folder / gaiacpp_fetch.PROGRAMS[NAME].sums_name).write_text(
        f"{sha}  {asset}\n", encoding="utf-8"
    )
    monkeypatch.setenv("GAIA_GAIACODE_ASSETS_URL", folder.as_uri())
    return folder


@pytest.fixture
def release(tmp_path, monkeypatch):
    archive = _zip({_exe(): PROGRAM, "skills/fix-ci/SKILL.md": SKILL})
    return _publish(tmp_path, monkeypatch, archive)


def _folder(tmp_path):
    return tmp_path / "home" / "bin" / NAME


def test_it_installs_the_program_and_its_skills_in_a_folder_of_its_own(
    release, tmp_path
):
    seen = []
    path = gaiacpp_fetch.download(
        lambda done, total: seen.append((done, total)), core_version="0.26.1", name=NAME
    )
    assert path == _folder(tmp_path) / _exe()
    assert path.read_bytes() == PROGRAM
    assert (_folder(tmp_path) / "skills" / "fix-ci" / "SKILL.md").read_bytes() == SKILL
    assert seen[0][0] == 0 and seen[-1][0] == seen[-1][1]
    # gaiacpp reads skills beside itself in bin/: none may land there.
    assert not (tmp_path / "home" / "bin" / "skills").exists()
    # Nothing half-made is left beside it.
    assert [p.name for p in (tmp_path / "home" / "bin").iterdir()] == [NAME]


def test_the_record_pins_the_program_the_daemon_will_start(release, tmp_path):
    path = gaiacpp_fetch.download(core_version="0.26.1", name=NAME)
    record = json.loads(
        (path.parent / "gaiacode.install.json").read_text(encoding="utf-8")
    )
    assert record["version"] == "0.26.1" and record["tag"] == "v0.26.1"
    assert record["sha256"] == hashlib.sha256(PROGRAM).hexdigest()
    assert fetch.native_flagship(NAME) == path
    assert fetch.verified_native_flagship(NAME) == path
    path.write_bytes(PROGRAM + b"changed after the download")
    with pytest.raises(IntegrityError, match="does not match"):
        fetch.verified_native_flagship(NAME)


def test_an_archive_that_fails_its_checksum_installs_nothing(release, tmp_path):
    asset = gaiacpp_fetch.PROGRAMS[NAME].assets["win32-x64"]
    (release / asset).write_bytes(_zip({_exe(): PROGRAM + b"tampered"}))
    with pytest.raises(IntegrityError, match="SHA-256 mismatch"):
        gaiacpp_fetch.download(core_version="0.26.1", name=NAME)
    assert not _folder(tmp_path).exists()


@pytest.mark.parametrize(
    "member",
    [
        "../evil.txt",
        "a/../../evil.txt",
        "/gaiacode-test-abs/evil.txt",
        "\\gaiacode-test-abs\\evil.txt",
        "C:/gaiacode-test-abs/evil.txt",
        "C:evil.txt",
        # A drive after the first part takes the whole path over when joined.
        "skills/Q:/evil.txt",
        "skills/Q:evil.txt",
        # Another stream of a file, a device name, a name Windows trims.
        "skills/note:evil.txt",
        "skills/aux/evil.txt",
        "skills/NUL.txt",
        "skills/evil.txt.",
        "skills /evil.txt",
    ],
)
def test_an_archive_that_writes_outside_its_folder_is_refused(
    tmp_path, monkeypatch, member
):
    _publish(tmp_path, monkeypatch, _zip({_exe(): PROGRAM, member: b"x"}))
    with pytest.raises(IntegrityError, match="outside its own folder"):
        gaiacpp_fetch.download(core_version="0.26.1", name=NAME)
    assert not _folder(tmp_path).exists()
    assert not any(p.name == "evil.txt" for p in tmp_path.rglob("*"))
    assert not Path("/gaiacode-test-abs").exists()


def test_an_archive_without_the_program_is_refused(tmp_path, monkeypatch):
    _publish(tmp_path, monkeypatch, _zip({"skills/fix-ci/SKILL.md": SKILL}))
    with pytest.raises(IntegrityError, match="holds no"):
        gaiacpp_fetch.download(core_version="0.26.1", name=NAME)
    assert not _folder(tmp_path).exists()


def test_a_link_inside_a_tar_archive_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(
        gaiacpp_fetch.plat, "current_platform_key", lambda *a, **k: "linux-x64"
    )
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as t:
        info = tarfile.TarInfo(_exe())
        info.size = len(PROGRAM)
        info.mode = 0o755
        t.addfile(info, io.BytesIO(PROGRAM))
        link = tarfile.TarInfo("skills")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc"
        t.addfile(link)
    _publish(
        tmp_path,
        monkeypatch,
        data.getvalue(),
        gaiacpp_fetch.PROGRAMS[NAME].assets["linux-x64"],
    )
    with pytest.raises(IntegrityError, match="a link or a device"):
        gaiacpp_fetch.download(core_version="0.26.1", name=NAME)
    assert not _folder(tmp_path).exists()


def test_a_program_stamped_for_another_release_is_not_installed(
    release, tmp_path, monkeypatch
):
    monkeypatch.setattr(
        fetch, "native_flagship_stamp", lambda path, name="gaiacpp": "0.25.0"
    )
    with pytest.raises(PlatformError, match="reports version 0.25.0"):
        gaiacpp_fetch.download(core_version="0.26.1", name=NAME)
    assert not _folder(tmp_path).exists()


def test_an_update_replaces_the_whole_folder(release, tmp_path):
    gaiacpp_fetch.download(core_version="0.26.1", name=NAME)
    leftover = _folder(tmp_path) / "skills" / "removed-in-this-release" / "SKILL.md"
    leftover.parent.mkdir(parents=True)
    leftover.write_bytes(SKILL)
    gaiacpp_fetch.download(core_version="0.26.1", name=NAME)
    assert not leftover.exists(), "a skill a release dropped must not linger"
    assert (_folder(tmp_path) / _exe()).read_bytes() == PROGRAM


def test_a_release_without_gaiacode_says_so_by_name(tmp_path, monkeypatch):
    folder = tmp_path / "release"
    folder.mkdir()
    monkeypatch.setenv("GAIA_GAIACODE_ASSETS_URL", folder.as_uri())
    with pytest.raises(PlatformError) as e:
        gaiacpp_fetch.download_info(core_version="0.26.1", name=NAME)
    assert "no gaiacode to download" in str(e.value)
    assert e.value.kind == "no_release"


def test_a_development_build_names_gaiacodes_own_variable():
    with pytest.raises(PlatformError) as e:
        gaiacpp_fetch.download_info(core_version="0.26.1.dev3", name=NAME)
    assert "download gaiacode from" in str(e.value)
    assert "GAIA_GAIACODE_ASSETS_URL" in str(e.value)


def test_gaiacpp_still_installs_flat_in_bin(tmp_path):
    assert gaiacpp_fetch.install_target() == (
        tmp_path / "home" / "bin" / fetch.native_flagship_executable_name()
    )
    assert gaiacpp_fetch.install_target(NAME) == _folder(tmp_path) / _exe()


# ---------------------------------------------------------------- the Agent UI's row


def test_the_row_offers_the_download_and_then_shows_it_installed(
    release, tmp_path, monkeypatch
):
    agent_programs._coding.update(size=len(PROGRAM), reason=None, code=None)
    row = agent_programs._coding_program()
    assert row["installed"] is False and row["can_download"] is True
    assert row["unavailable_reason"] is None

    gaiacpp_fetch.download(core_version="0.26.1", name=NAME)
    monkeypatch.setattr(gaiacpp_fetch, "release_version", lambda: "0.26.1")
    row = agent_programs._coding_program()
    assert row["installed"] is True and row["version"] == "0.26.1"
    assert row["can_download"] is False, "nothing to get: it is this release's copy"


def test_the_row_says_why_when_this_release_has_none(tmp_path):
    agent_programs._coding.update(
        size=None,
        reason="this GAIA release has no gaiacode to download.",
        code="no_release",
    )
    row = agent_programs._coding_program()
    assert row["installed"] is False and row["can_download"] is False
    assert row["unavailable_code"] == "no_release"


def test_the_download_job_runs_for_gaiacode_and_leaves_gaiacpps_alone(
    release, tmp_path, monkeypatch
):
    from gaia.version import __version__  # noqa: F401  (documented: the release)

    monkeypatch.setattr(gaiacpp_fetch, "release_tag", lambda core=None: "v0.26.1")
    agent_programs._run_download(NAME)
    assert agent_programs._job_view(NAME)["state"] == "done"
    assert agent_programs._job_view()["state"] == "idle"
    assert (_folder(tmp_path) / _exe()).is_file()


def test_one_programs_download_leaves_the_others_unfinished_files_alone(
    release, tmp_path
):
    """Both can download at once: each clears only its own leftovers."""
    bin_dir = tmp_path / "home" / "bin"
    bin_dir.mkdir(parents=True)
    other = bin_dir / "gaiacpp-part-in-flight.exe"
    other.write_bytes(b"half of gaiacpp")
    mine = bin_dir / "gaiacode-part-left-by-a-crash"
    mine.mkdir()
    (mine / "junk").write_bytes(b"x")
    gaiacpp_fetch.download(core_version="0.26.1", name=NAME)
    assert other.read_bytes() == b"half of gaiacpp"
    assert not mine.exists()
    assert sorted(p.name for p in bin_dir.iterdir()) == [NAME, other.name]


def test_gaiacpps_download_leaves_gaiacodes_unfinished_files_alone(
    tmp_path, monkeypatch
):
    folder = tmp_path / "cpp-release"
    folder.mkdir()
    asset = gaiacpp_fetch.ASSETS["win32-x64"]
    (folder / asset).write_bytes(PROGRAM)
    sha = hashlib.sha256(PROGRAM).hexdigest()
    (folder / gaiacpp_fetch.SUMS_NAME).write_text(f"{sha}  {asset}\n", encoding="utf-8")
    monkeypatch.setenv(gaiacpp_fetch.ASSETS_URL_ENV, folder.as_uri())
    bin_dir = tmp_path / "home" / "bin"
    bin_dir.mkdir(parents=True)
    staged = bin_dir / "gaiacode-part-being-unpacked"
    staged.mkdir()
    (staged / "gaiacode.exe").write_bytes(b"half of gaiacode")
    gaiacpp_fetch.download(core_version="0.26.1")
    assert (staged / "gaiacode.exe").read_bytes() == b"half of gaiacode"


def test_a_failed_swap_puts_the_working_copy_back(release, tmp_path, monkeypatch):
    path = gaiacpp_fetch.download(core_version="0.26.1", name=NAME)
    marker = path.parent / "skills" / "mine" / "SKILL.md"
    marker.parent.mkdir()
    marker.write_bytes(SKILL)
    real = gaiacpp_fetch.os.replace

    def second_fails(src, dst):
        if Path(dst) == path.parent and "-part-" in Path(src).name:
            raise PermissionError("the folder is in use")
        return real(src, dst)

    monkeypatch.setattr(gaiacpp_fetch.os, "replace", second_fails)
    with pytest.raises(RuntimeError, match="could not put gaiacode"):
        gaiacpp_fetch.download(core_version="0.26.1", name=NAME)
    assert path.read_bytes() == PROGRAM and marker.is_file()
    assert fetch.verified_native_flagship(NAME) == path
    assert [p.name for p in (tmp_path / "home" / "bin").iterdir()] == [NAME]


def test_a_copy_left_aside_by_a_killed_update_is_put_back(release, tmp_path):
    path = gaiacpp_fetch.download(core_version="0.26.1", name=NAME)
    aside = path.parent.with_name(NAME + ".old")
    path.parent.rename(aside)  # the app was closed between the two moves
    release_asset = release / gaiacpp_fetch.PROGRAMS[NAME].assets["win32-x64"]
    release_asset.write_bytes(b"not the archive the checksum names")
    with pytest.raises(IntegrityError, match="SHA-256 mismatch"):
        gaiacpp_fetch.download(core_version="0.26.1", name=NAME)
    # The failed download neither swept the old copy away nor left it aside.
    assert path.read_bytes() == PROGRAM and not aside.exists()


def test_a_chosen_gaiacode_that_fails_its_check_is_a_problem_setup_reports(
    release, tmp_path, monkeypatch
):
    path = gaiacpp_fetch.download(core_version="0.26.1", name=NAME)
    monkeypatch.setattr(fetch, "chosen_flagship", lambda: NAME)
    assert agent_programs.chosen_agent_problem() is None
    path.write_bytes(PROGRAM + b"changed after the download")
    problem = agent_programs.chosen_agent_problem()
    assert problem is not None and "Download it again" in problem["detail"]
    assert "Settings" in problem["detail"]


def test_a_second_download_of_the_same_program_is_refused_while_one_runs(
    release, tmp_path
):
    """The Agent UI and the terminal UI can both ask: the second must not sweep the first."""
    from gaia.daemon.lock import try_lock, unlock

    bin_dir = tmp_path / "home" / "bin"
    bin_dir.mkdir(parents=True)
    lock = bin_dir / "gaiacode-download.lock"
    fd = gaiacpp_fetch.os.open(
        str(lock), gaiacpp_fetch.os.O_RDWR | gaiacpp_fetch.os.O_CREAT
    )
    assert try_lock(fd)
    in_flight = bin_dir / "gaiacode-part-the-other-windows"
    in_flight.write_bytes(b"half of the archive")
    try:
        with pytest.raises(RuntimeError, match="already being downloaded"):
            gaiacpp_fetch.download(core_version="0.26.1", name=NAME)
        assert in_flight.read_bytes() == b"half of the archive"
        assert not _folder(tmp_path).exists()
    finally:
        unlock(fd)
        gaiacpp_fetch.os.close(fd)
    # Freed, the download goes through and leaves no lock behind.
    gaiacpp_fetch.download(core_version="0.26.1", name=NAME)
    assert [p.name for p in bin_dir.iterdir()] == [NAME]
