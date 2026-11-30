# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""gaiacode reaches every GitHub release as archives the apps can install.

Three halves: cpp/packaging/package_gaiacode.py builds an archive the in-app
download accepts, util/gaiacode_release_assets.py refuses a bundle that is not
this release's, and build_agents.yml / publish.yml stay wired so the build, its
smoke test and the attach step cannot be dropped unnoticed.
"""

import hashlib
import importlib.util
import re
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "util"))

import check_release_assets as cra  # noqa: E402
import gaiacode_release_assets as gra  # noqa: E402

from gaia.daemon.sidecars import fetch, gaiacpp_fetch  # noqa: E402

WORKFLOWS = REPO_ROOT / ".github" / "workflows"
VERSION = "0.27.0-rc.1"
LEGS = (("windows", "x64"), ("linux", "x64"), ("darwin", "arm64"))


@pytest.fixture(scope="module")
def pkg():
    script = REPO_ROOT / "cpp" / "packaging" / "package_gaiacode.py"
    spec = importlib.util.spec_from_file_location("package_gaiacode", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _program(os_name: str, version: str) -> bytes:
    return b"\x7fELF " + os_name.encode() + f" gaiacode {version}\n\0".encode()


def _bundle(pkg, tmp_path: Path, version: str = VERSION) -> Path:
    """A bundle built the way CI builds it: one leg per platform, one folder."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    bundle = tmp_path / "bundle"
    for os_name, arch in LEGS:
        build = tmp_path / f"build-{os_name}"
        build.mkdir()
        (build / pkg.exe_name(os_name)).write_bytes(_program(os_name, version))
        args = ["--build-dir", str(build), "--os", os_name, "--arch", arch]
        assert pkg.main(args + ["--out", str(bundle)]) == 0
    return bundle


# The archive


def test_the_archive_holds_the_program_and_every_skill_at_its_root(pkg, tmp_path):
    bundle = _bundle(pkg, tmp_path)
    shipped = sorted(
        "skills/" + p.relative_to(pkg.SKILLS_DIR).as_posix()
        for p in pkg.SKILLS_DIR.rglob("*")
        if p.is_file()
    )
    assert any(name.endswith("/SKILL.md") for name in shipped)
    with zipfile.ZipFile(bundle / "gaiacode-windows-x64.zip") as z:
        names = z.namelist()
        assert z.read("gaiacode.exe") == _program("windows", VERSION)
    assert names[0] == "gaiacode.exe" and set(shipped) <= set(names)
    with tarfile.open(bundle / "gaiacode-linux-x64.tar.gz") as t:
        assert t.getmember("gaiacode").mode == 0o755
        assert set(shipped) <= set(t.getnames())
        assert all(m.isfile() for m in t.getmembers()), "no links or devices"


def test_a_build_with_no_gaiacode_or_two_is_refused(pkg, tmp_path):
    with pytest.raises(SystemExit, match="found 0"):
        pkg.find_binary(tmp_path, "linux")
    for folder in ("a", "b"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "gaiacode").write_bytes(b"x")
    with pytest.raises(SystemExit, match="found 2"):
        pkg.find_binary(tmp_path, "linux")


def test_a_skills_folder_with_no_skill_is_refused(pkg, tmp_path):
    binary = tmp_path / "gaiacode"
    binary.write_bytes(b"x")
    empty = tmp_path / "skills"
    empty.mkdir()
    with pytest.raises(SystemExit, match="no SKILL.md"):
        pkg.build_archive(binary, "linux", tmp_path / "out.tar.gz", skills=empty)


@pytest.mark.parametrize(
    "platform_key, os_name, arch",
    [
        ("win32-x64", "windows", "x64"),
        ("linux-x64", "linux", "x64"),
        ("darwin-arm64", "darwin", "arm64"),
    ],
)
def test_the_packager_and_the_download_agree_on_names(pkg, platform_key, os_name, arch):
    spec = gaiacpp_fetch.PROGRAMS["gaiacode"]
    assert spec.assets[platform_key] == pkg.asset_name(os_name, arch)
    assert spec.assets[platform_key] in gra.PLATFORMS
    assert spec.sums_name == gra.SUMS_NAME


def test_the_app_installs_what_the_release_carries(pkg, tmp_path, monkeypatch):
    """The real packager's archive, through the real attach step and download."""
    import gaia.config as config_mod

    out = tmp_path / "release-assets"
    gra.collect(_bundle(pkg, tmp_path), VERSION, out)
    monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GAIA_GAIACODE_ASSETS_URL", out.as_uri())
    monkeypatch.setattr(
        gaiacpp_fetch.plat, "current_platform_key", lambda *a, **k: "win32-x64"
    )
    monkeypatch.setattr(
        fetch, "native_flagship_stamp", lambda path, name="gaiacpp": VERSION
    )
    # The download looks for the program by this PC's name for it.
    exe = fetch.native_flagship_executable_name("gaiacode")
    if exe != "gaiacode.exe":
        pytest.skip("the Windows archive names gaiacode.exe; run on Windows")
    path = gaiacpp_fetch.download(core_version="0.27.0rc1", name="gaiacode")
    assert path == tmp_path / "home" / "bin" / "gaiacode" / exe
    assert path.read_bytes() == _program("windows", VERSION)
    skills = sorted(p.parent.name for p in path.parent.glob("skills/*/SKILL.md"))
    assert skills == sorted(p.name for p in pkg.SKILLS_DIR.iterdir() if p.is_dir())


# The attach step


def test_a_complete_bundle_attaches_every_promised_file(pkg, tmp_path):
    out = tmp_path / "release-assets"
    written = gra.collect(_bundle(pkg, tmp_path), VERSION, out)

    assert written == gra.release_files()
    assert sorted(p.name for p in out.iterdir()) == gra.release_files()
    sums = dict(
        reversed(line.split("  "))
        for line in (out / gra.SUMS_NAME).read_text().splitlines()
    )
    assert sorted(sums) == sorted(gra.PLATFORMS)
    for name, digest in sums.items():
        assert hashlib.sha256((out / name).read_bytes()).hexdigest() == digest


@pytest.mark.parametrize("archive", sorted(gra.PLATFORMS))
def test_each_missing_archive_fails_and_is_named(pkg, tmp_path, archive):
    bundle = _bundle(pkg, tmp_path)
    (bundle / archive).unlink()
    with pytest.raises(gra.ReleaseAssetError, match=re.escape(archive)):
        gra.collect(bundle, VERSION, tmp_path / "out")


def test_a_program_stamped_with_another_version_is_refused(pkg, tmp_path):
    # 0.27.0 is a prefix of 0.27.0-rc.1: the final's program must not pass as the RC's.
    bundle = _bundle(pkg, tmp_path, version="0.27.0")
    with pytest.raises(gra.ReleaseAssetError, match="not stamped"):
        gra.collect(bundle, VERSION, tmp_path / "out")
    rc_bundle = _bundle(pkg, tmp_path / "rc")
    with pytest.raises(gra.ReleaseAssetError, match="not stamped"):
        gra.collect(rc_bundle, "0.27.0", tmp_path / "out2")


def test_an_archive_without_its_skills_is_refused(pkg, tmp_path):
    bundle = _bundle(pkg, tmp_path)
    with zipfile.ZipFile(bundle / "gaiacode-windows-x64.zip", "w") as z:
        z.writestr("gaiacode.exe", _program("windows", VERSION))
    with pytest.raises(gra.ReleaseAssetError, match="holds no skills"):
        gra.collect(bundle, VERSION, tmp_path / "out")


def test_an_archive_without_the_program_is_refused(pkg, tmp_path):
    bundle = _bundle(pkg, tmp_path)
    with zipfile.ZipFile(bundle / "gaiacode-windows-x64.zip", "w") as z:
        z.writestr("skills/fix-ci/SKILL.md", b"x")
    with pytest.raises(gra.ReleaseAssetError, match="has no gaiacode.exe"):
        gra.collect(bundle, VERSION, tmp_path / "out")


def test_the_cli_reports_the_problem_and_exits_nonzero(pkg, tmp_path, capsys):
    bundle = _bundle(pkg, tmp_path)
    (bundle / "gaiacode-darwin-arm64.tar.gz").unlink()
    args = ["--bundle", str(bundle), "--version", VERSION, "--out", str(tmp_path / "o")]
    assert gra.main(args) == 1
    assert "gaiacode-darwin-arm64.tar.gz" in capsys.readouterr().err


def test_the_release_check_promises_exactly_these_files():
    assert sorted(cra.GAIACODE_FILES) == gra.release_files()
    promised = cra.promised_assets(cra.parse_tag("v0.27.0-rc1"))
    assert set(gra.release_files()) <= set(promised)


# The workflows


@pytest.fixture(scope="module")
def publish() -> dict:
    return yaml.safe_load((WORKFLOWS / "publish.yml").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def build_agents() -> dict:
    text = (WORKFLOWS / "build_agents.yml").read_text(encoding="utf-8")
    return yaml.safe_load(text)


def _step(job: dict, name_part: str) -> int:
    hits = [i for i, s in enumerate(job["steps"]) if name_part in s.get("name", "")]
    assert len(hits) == 1, f"expected one step matching {name_part!r}, got {hits}"
    return hits[0]


def test_the_release_attaches_gaiacode_before_it_is_checked_and_created(publish):
    job = publish["jobs"]["github-release"]
    download = _step(job, "Download the gaiacpp bundle")
    attach = _step(job, "Attach and checksum gaiacode")
    check = _step(job, "Check the update manifests name only attached files")
    create = _step(job, "Create GitHub Release")
    assert download < attach < check < create
    step = job["steps"][attach]
    assert "util/gaiacode_release_assets.py" in step["run"]
    assert "--out release-assets" in step["run"]
    assert "if" not in step and not step.get("continue-on-error")


def test_the_release_build_stamps_and_smoke_tests_gaiacode_before_packaging(
    build_agents,
):
    job = build_agents["jobs"]["build"]
    configure = _step(job, "Configure CMake")
    smoke = _step(job, "Smoke-test gaiacode")
    package = _step(job, "Package gaiacode for the release")
    upload = _step(job, "Upload artifacts")
    assert configure < smoke < package < upload
    assert "-DGAIACODE_VERSION=" in job["steps"][configure]["run"]
    assert job["steps"][smoke]["env"]["GAIACODE_VERSION"] == "${{ inputs.version }}"
    assert "--version" in job["steps"][smoke]["run"]
    for index in (smoke, package):
        assert not job["steps"][index].get("continue-on-error")
        assert "if" not in job["steps"][index]
    assert "--out dist/gaiacode-release" in job["steps"][package]["run"]


def test_the_bundle_job_refuses_a_bundle_missing_a_gaiacode_archive(build_agents):
    job = build_agents["jobs"]["release-bundle"]
    run = job["steps"][_step(job, "Merge into release bundle")]["run"]
    for archive in gra.PLATFORMS:
        assert archive in run
    assert '[ "$agent_id" = "gaiacode-release" ] && continue' in run


def test_every_release_platform_has_a_build_leg(build_agents):
    legs = build_agents["jobs"]["build"]["strategy"]["matrix"]["include"]
    built = {f"gaiacode-{leg['lemonade_os']}-{leg['lemonade_arch']}" for leg in legs}
    assert {a.split(".")[0] for a in gra.PLATFORMS} <= built


def test_cmake_lets_a_release_set_the_version():
    cmake = (REPO_ROOT / "cpp" / "CMakeLists.txt").read_text(encoding="utf-8")
    assert 'set(GAIACODE_VERSION "${PROJECT_VERSION}" CACHE STRING' in cmake
    assert 'GAIACODE_VERSION="${GAIACODE_VERSION}"' in cmake


def test_the_binary_prints_the_string_the_release_check_looks_for():
    main = (REPO_ROOT / "cpp" / "agents" / "gaiacode" / "main.cpp").read_text("utf-8")
    assert '"gaiacode " GAIACODE_VERSION "\\n"' in main
