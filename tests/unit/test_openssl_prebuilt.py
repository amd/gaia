# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""gaiacpp links a prebuilt OpenSSL only when its checksum is pinned.

util/openssl_prebuilt.py refuses an archive that is not the pinned one, and
build_agents.yml / build_openssl_prebuilt.yml stay wired so a pin can never be
skipped, replaced, or quietly swapped for a source build.
"""

import io
import json
import shutil
import sys
import tarfile
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "util"))

import openssl_prebuilt as op  # noqa: E402

WORKFLOWS = REPO_ROOT / ".github" / "workflows"
TRIPLET = "x64-linux-static"
RELEASE = "deps-openssl-3.5.0-1"


def _installed(tmp_path: Path, triplet: str = TRIPLET) -> Path:
    root = tmp_path / "installed" / triplet
    (root / "lib").mkdir(parents=True)
    (root / "include" / "openssl").mkdir(parents=True)
    (root / "lib" / "libssl.a").write_bytes(b"ssl")
    (root / "lib" / "libcrypto.a").write_bytes(b"crypto")
    (root / "include" / "openssl" / "ssl.h").write_text("/* ssl */")
    return tmp_path / "installed"


def _published(tmp_path: Path):
    """An archive as the builder packs it, its pins, and a fetcher that serves it."""
    archive, digest = op.pack(TRIPLET, _installed(tmp_path), tmp_path / "out")
    pins = {"release": RELEASE, "triplets": {TRIPLET: digest}}
    asked = []

    def fetcher(url, dest):
        asked.append(url)
        shutil.copyfile(archive, dest)

    return archive, pins, fetcher, asked


def _write_pins(tmp_path: Path, pins) -> Path:
    path = tmp_path / "openssl.json"
    path.write_text(json.dumps(pins), encoding="utf-8")
    return path


def test_a_pinned_archive_round_trips(tmp_path):
    _, pins, fetcher, asked = _published(tmp_path)
    dest = tmp_path / "dest"
    assert op.fetch(TRIPLET, dest, pins, fetcher) == dest
    assert asked == [
        f"https://github.com/amd/gaia/releases/download/{RELEASE}/openssl-{TRIPLET}.tar.gz"
    ]
    assert (dest / TRIPLET / "lib" / "libssl.a").read_bytes() == b"ssl"
    assert (dest / TRIPLET / "include" / "openssl" / "ssl.h").is_file()
    assert not list(dest.glob("*.tar.gz"))


def test_a_triplet_with_no_pin_downloads_nothing(tmp_path):
    def fetcher(url, dest):
        raise AssertionError("an unpinned triplet must not download")

    pins = {"release": RELEASE, "triplets": {TRIPLET: "0" * 64}}
    assert op.fetch("arm64-osx-static", tmp_path, pins, fetcher) is None


def test_an_archive_that_is_not_the_pinned_one_is_refused(tmp_path):
    archive, pins, fetcher, _ = _published(tmp_path)
    archive.write_bytes(archive.read_bytes() + b"tampered")
    dest = tmp_path / "dest"
    with pytest.raises(op.PrebuiltError, match="not the one that was pinned"):
        op.fetch(TRIPLET, dest, pins, fetcher)
    assert not (dest / TRIPLET).exists(), "a refused archive was unpacked"
    assert not list(dest.glob("*.tar.gz")), "a refused archive was left on disk"


def test_a_failed_download_fails_and_names_the_release(tmp_path):
    def fetcher(url, dest):
        raise OSError("HTTP Error 404: Not Found")

    pins = {"release": RELEASE, "triplets": {TRIPLET: "0" * 64}}
    with pytest.raises(op.PrebuiltError, match=RELEASE) as err:
        op.fetch(TRIPLET, tmp_path, pins, fetcher)
    assert "404" in str(err.value)


@pytest.mark.parametrize(
    "name, kind",
    [
        ("../escape.h", "file"),
        ("other-triplet/lib/libssl.a", "file"),
        (f"{TRIPLET}/lib/../../escape.a", "file"),
        (f"{TRIPLET}/lib/link.a", "symlink"),
        (f"{TRIPLET}/lib/hard.a", "hardlink"),
    ],
)
def test_an_archive_reaching_outside_its_triplet_is_refused(tmp_path, name, kind):
    archive = tmp_path / f"openssl-{TRIPLET}.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        info = tarfile.TarInfo(name)
        if kind == "file":
            info.size = 1
            tar.addfile(info, io.BytesIO(b"x"))
        else:
            info.type = tarfile.SYMTYPE if kind == "symlink" else tarfile.LNKTYPE
            info.linkname = "/etc/passwd"
            tar.addfile(info)
    pins = {"release": RELEASE, "triplets": {TRIPLET: op.sha256_of(archive)}}
    dest = tmp_path / "dest"
    with pytest.raises(op.PrebuiltError, match="refusing to unpack"):
        op.fetch(TRIPLET, dest, pins, lambda url, to: shutil.copyfile(archive, to))
    assert not (tmp_path / "escape.h").exists()
    assert not (dest / TRIPLET).exists()


def test_pack_refuses_a_tree_with_no_openssl(tmp_path):
    (tmp_path / "installed" / TRIPLET).mkdir(parents=True)
    with pytest.raises(op.PrebuiltError, match="holds no static OpenSSL"):
        op.pack(TRIPLET, tmp_path / "installed", tmp_path / "out")


def test_pack_refuses_a_debug_build(tmp_path):
    installed = _installed(tmp_path)
    (installed / TRIPLET / "debug" / "lib").mkdir(parents=True)
    with pytest.raises(op.PrebuiltError, match="VCPKG_BUILD_TYPE release"):
        op.pack(TRIPLET, installed, tmp_path / "out")


@pytest.mark.parametrize(
    "pins, problem",
    [
        ({"triplets": {}}, 'exactly "release" and "triplets"'),
        ({"release": "", "triplets": {}, "url": "x"}, "exactly"),
        ({"release": "", "triplets": []}, "must map a triplet"),
        ({"release": "", "triplets": {TRIPLET: "0" * 64}}, "need a tag like"),
        ({"release": "v0.28.0", "triplets": {TRIPLET: "0" * 64}}, "need a tag like"),
        ({"release": RELEASE, "triplets": {TRIPLET: ""}}, "64-character SHA-256"),
        ({"release": RELEASE, "triplets": {TRIPLET: "A" * 64}}, "64-character"),
        ({"release": RELEASE, "triplets": {TRIPLET: None}}, "64-character"),
        ({"release": RELEASE, "triplets": {"../x": "0" * 64}}, "not a vcpkg triplet"),
    ],
)
def test_a_malformed_pin_file_is_refused(tmp_path, pins, problem):
    with pytest.raises(op.PrebuiltError, match=problem):
        op.load_pins(_write_pins(tmp_path, pins))


def test_a_missing_or_broken_pin_file_is_an_error_not_a_source_build(tmp_path):
    with pytest.raises(op.PrebuiltError, match="cannot read"):
        op.load_pins(tmp_path / "absent.json")
    broken = tmp_path / "broken.json"
    broken.write_text("{", encoding="utf-8")
    with pytest.raises(op.PrebuiltError, match="cannot read"):
        op.load_pins(broken)


def test_the_cli_reports_a_bad_pin_and_exits_nonzero(tmp_path, monkeypatch, capsys):
    bad = {"release": RELEASE, "triplets": {TRIPLET: "nope"}}
    monkeypatch.setattr(op, "PIN_FILE", _write_pins(tmp_path, bad))
    assert op.main(["fetch", "--triplet", TRIPLET, "--dest", str(tmp_path / "d")]) == 1
    assert "::error::" in capsys.readouterr().err


def test_the_cli_tells_the_workflow_which_way_it_went(tmp_path, monkeypatch, capsys):
    out = tmp_path / "gh_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    empty = _write_pins(tmp_path, {"release": "", "triplets": {}})
    monkeypatch.setattr(op, "PIN_FILE", empty)
    assert op.main(["fetch", "--triplet", TRIPLET, "--dest", str(tmp_path / "d")]) == 0
    assert out.read_text(encoding="utf-8") == "installed_dir=\n"
    assert "built from source" in capsys.readouterr().out


# --- the committed pins and the workflows ----------------------------------


def _load(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def _legs(workflow: dict) -> set:
    legs = workflow["jobs"]["build"]["strategy"]["matrix"]["include"]
    return {(leg["os"], leg["triplet"]) for leg in legs}


def test_the_committed_pins_are_valid_and_name_only_built_triplets():
    pins = op.load_pins()
    built = {t for _, t in _legs(_load("build_openssl_prebuilt.yml"))}
    assert set(pins["triplets"]) <= built


def test_the_builder_matches_the_gaiacpp_legs_image_for_image():
    assert _legs(_load("build_openssl_prebuilt.yml")) == _legs(
        _load("build_agents.yml")
    )


def test_gaiacpp_checks_for_a_pin_before_it_builds_openssl():
    steps = _load("build_agents.yml")["jobs"]["build"]["steps"]
    names = [s.get("name", "") for s in steps]
    fetch = next(i for i, n in enumerate(names) if n.startswith("Fetch the pinned"))
    source = next(i for i, n in enumerate(names) if n.startswith("Install static"))
    configure = next(i for i, n in enumerate(names) if n.startswith("Configure CMake"))
    assert fetch < source < configure
    assert steps[fetch]["id"] == "openssl"
    assert "if" not in steps[fetch], "the pin check must run on every build"
    assert "util/openssl_prebuilt.py fetch" in steps[fetch]["run"]
    # Source build only when no pin exists; a failed fetch stops the job first.
    assert steps[source]["if"] == "steps.openssl.outputs.installed_dir == ''"
    assert "continue-on-error" not in steps[fetch]
    assert steps[configure]["env"]["OPENSSL_INSTALLED"] == (
        "${{ steps.openssl.outputs.installed_dir }}"
    )
    assert (
        '${OPENSSL_INSTALLED:+"-DVCPKG_INSTALLED_DIR=${OPENSSL_INSTALLED}"}'
        in steps[configure]["run"]
    )
    # CMake treats OpenSSL as optional: the release must fail without it, and a
    # pinned build must link the pinned copy, not a system or Homebrew one.
    run = steps[configure]["run"]
    assert "set -euo pipefail" in run and "| tee cpp-configure.log" in run
    assert 'grep -q "GAIA SSL: enabled" cpp-configure.log' in run
    assert "OPENSSL_INCLUDE_DIR" in run and '"${pinned}"/*)' in run


def test_a_change_to_the_pins_or_the_fetcher_rebuilds_gaiacpp():
    triggers = _load("build_agents.yml")[True]
    for event in ("push", "pull_request"):
        paths = triggers[event]["paths"]
        assert "cpp/**" in paths and "util/openssl_prebuilt.py" in paths, event


def test_the_builder_restores_no_cache_and_builds_from_source():
    text = (WORKFLOWS / "build_openssl_prebuilt.yml").read_text(encoding="utf-8")
    assert "actions/cache" not in text
    assert "VCPKG_DEFAULT_BINARY_CACHE" not in text
    build = "\n".join(
        s.get("run", "")
        for s in _load("build_openssl_prebuilt.yml")["jobs"]["build"]["steps"]
    )
    assert '--overlay-triplets="${GITHUB_WORKSPACE}/cpp/triplets"' in build
    assert "--x-install-root=" in build


def test_only_a_dispatch_from_main_publishes_and_never_over_a_release():
    wf = _load("build_openssl_prebuilt.yml")
    assert wf["permissions"] == {"contents": "read"}
    assert wf["jobs"]["build"].get("permissions") is None
    publish = wf["jobs"]["publish"]
    assert publish["needs"] == "build"
    cond = publish["if"]
    assert cond.startswith("${{ !cancelled() && needs.build.result == 'success' && ")
    assert (
        "github.event_name == 'workflow_dispatch' && inputs.release_tag != ''" in cond
    )
    assert publish["permissions"] == {"contents": "write"}
    guard = publish["steps"][1]["run"]
    assert '"${GITHUB_REF}" != "refs/heads/main"' in guard
    assert "^deps-openssl-" in guard
    assert "gh release view" in guard and "already exists" in guard
    create = publish["steps"][-1]["run"]
    assert "--latest=false" in create
    # A release tag pattern the tag pipeline (v*) can never match.
    assert not op.RELEASE_PREFIX.startswith("v")
