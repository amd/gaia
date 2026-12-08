# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The Linux binary ships no ALSA: sherpa-onnx is relinked to the host's copy.

sherpa-onnx's Linux wheel vendors alsa-lib (LGPL) under an auditwheel-renamed
soname its extension depends on. ``freeze.system_alsa_only`` rewrites that
dependency to the system ``libasound.so.2`` for the build, keeps PyInstaller
from collecting any ALSA, and restores the installed wheel afterwards.
"""

from __future__ import annotations

import contextlib
import importlib.util
import os
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

import pytest

PACKAGING = Path(__file__).resolve().parents[1] / "packaging"
WORKFLOW = (
    Path(__file__).resolve().parents[5] / ".github" / "workflows" / "build_gaiapy.yml"
)
VENDORED = "libasound-fb5348bf.so.2.0.0"


def _load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, PACKAGING / file)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


freeze = _load("gaia_freeze_alsa", "freeze.py")
check = _load("gaia_check_bundle_licenses_alsa", "check_bundle_licenses.py")
smoke = _load("gaia_smoke_alsa", "smoke_test.py")


@pytest.mark.parametrize(
    "name, vendored",
    [
        (VENDORED, True),
        ("libasound-0123abcd.so.2", True),
        ("libasound.so.2", False),
        ("libasound_module_pcm_pulse.so", False),
        ("libonnxruntime.so", False),
    ],
)
def test_only_the_renamed_vendored_copy_is_rewritten(name, vendored):
    assert bool(freeze.VENDORED_ALSA.match(name)) is vendored


# ---------------------------------------------------------------------------
# The relink, against a stand-in patchelf that edits files the way patchelf does
# ---------------------------------------------------------------------------


class _FakePatchelf:
    """``--print-needed`` / ``--replace-needed`` over a text 'ELF'.

    Writes through the existing inode, as patchelf does, so a hardlinked
    package cache would be edited too unless the caller unshares the file.
    """

    def __init__(self):
        self.calls: list[list[str]] = []

    def run(self, argv, **kwargs):
        self.calls.append(list(argv))
        path = Path(argv[-1])
        needed = path.read_text(encoding="utf-8").split()
        if argv[1] == "--print-needed":
            return subprocess.CompletedProcess(argv, 0, "\n".join(needed) + "\n", "")
        assert argv[1] == "--replace-needed"
        old, new = argv[2], argv[3]
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(" ".join(new if n == old else n for n in needed))
        return subprocess.CompletedProcess(argv, 0, "", "")


@pytest.fixture
def fake_patchelf(monkeypatch):
    fake = _FakePatchelf()
    monkeypatch.setattr(freeze.subprocess, "run", fake.run)
    monkeypatch.setattr(freeze, "_find_patchelf", lambda: "patchelf")
    monkeypatch.setattr(freeze, "alsa_never_collected", contextlib.nullcontext)
    return fake


def _library(path: Path, *needed: str) -> Path:
    path.write_text(" ".join(needed), encoding="utf-8")
    return path


def test_the_patchelf_call_names_the_vendored_and_system_sonames(
    tmp_path, fake_patchelf
):
    ext = _library(tmp_path / "_sherpa_onnx.so", VENDORED, "libonnxruntime.so")
    other = _library(tmp_path / "libonnxruntime.so", "libc.so.6")

    changed = freeze.point_at_system_alsa("patchelf", [ext, other])

    assert changed == [ext]
    rewrites = [c for c in fake_patchelf.calls if c[1] == "--replace-needed"]
    assert rewrites == [
        ["patchelf", "--replace-needed", VENDORED, "libasound.so.2", str(ext)]
    ]
    assert ext.read_text(encoding="utf-8").split() == [
        "libasound.so.2",
        "libonnxruntime.so",
    ]


def test_a_rewrite_that_does_not_take_fails_the_build(tmp_path, monkeypatch):
    ext = _library(tmp_path / "_sherpa_onnx.so", VENDORED)

    def stubborn(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 0, VENDORED + "\n", "")

    monkeypatch.setattr(freeze.subprocess, "run", stubborn)
    with pytest.raises(SystemExit, match="left libasound-fb5348bf"):
        freeze.point_at_system_alsa("patchelf", [ext])


def test_the_build_sees_the_relink_and_the_wheel_is_restored_after(
    tmp_path, monkeypatch, fake_patchelf
):
    ext = _library(tmp_path / "_sherpa_onnx.so", VENDORED, "libm.so.6")
    original = ext.read_bytes()
    monkeypatch.setattr(freeze, "_alsa_linked_libraries", lambda: [ext])

    with freeze.system_alsa_only():
        assert ext.read_text(encoding="utf-8").split()[0] == "libasound.so.2"
    assert ext.read_bytes() == original


def test_a_failed_build_still_restores_the_wheel(tmp_path, monkeypatch, fake_patchelf):
    ext = _library(tmp_path / "_sherpa_onnx.so", VENDORED)
    original = ext.read_bytes()
    monkeypatch.setattr(freeze, "_alsa_linked_libraries", lambda: [ext])

    with pytest.raises(RuntimeError, match="pyinstaller died"):
        with freeze.system_alsa_only():
            raise RuntimeError("pyinstaller died")
    assert ext.read_bytes() == original


def test_a_hardlinked_package_cache_is_never_edited(
    tmp_path, monkeypatch, fake_patchelf
):
    """uv hardlinks installed files to its cache; patching one would patch all."""
    cached = _library(tmp_path / "uv-cache-copy.so", VENDORED)
    ext = tmp_path / "_sherpa_onnx.so"
    try:
        os.link(cached, ext)
    except OSError as e:
        pytest.skip(f"no hardlinks on this filesystem: {e}")
    monkeypatch.setattr(freeze, "_alsa_linked_libraries", lambda: [ext])

    with freeze.system_alsa_only():
        assert "libasound.so.2" in ext.read_text(encoding="utf-8")
        assert cached.read_text(encoding="utf-8") == VENDORED
    assert cached.read_text(encoding="utf-8") == VENDORED
    assert ext.read_text(encoding="utf-8") == VENDORED


def test_a_wheel_without_vendored_alsa_is_left_alone(
    tmp_path, monkeypatch, fake_patchelf
):
    ext = _library(tmp_path / "_sherpa_onnx.so", "libasound.so.2")
    monkeypatch.setattr(freeze, "_alsa_linked_libraries", lambda: [ext])

    with freeze.system_alsa_only():
        pass
    assert not [c for c in fake_patchelf.calls if c[1] == "--replace-needed"]


def test_missing_patchelf_is_an_actionable_build_error(monkeypatch, tmp_path):
    monkeypatch.setattr(freeze.shutil, "which", lambda _name: None)
    monkeypatch.setattr(freeze.sys, "executable", str(tmp_path / "python"))
    with pytest.raises(SystemExit, match="pip install patchelf"):
        freeze._find_patchelf()


def test_the_scan_covers_sherpa_onnx_shared_objects_only(tmp_path, monkeypatch):
    package = tmp_path / "sherpa_onnx"
    (package / "lib").mkdir(parents=True)
    for name in ("_sherpa_onnx.cpython-312-x86_64-linux-gnu.so", "libx.so.1.2"):
        (package / "lib" / name).write_bytes(b"")
    (package / "lib" / "notes.sorted.txt").write_bytes(b"")
    (package / "__init__.py").write_bytes(b"")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "sherpa_onnx", raising=False)

    names = sorted(p.name for p in freeze._alsa_linked_libraries())
    assert names == ["_sherpa_onnx.cpython-312-x86_64-linux-gnu.so", "libx.so.1.2"]


# ---------------------------------------------------------------------------
# Against the real tools
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not shutil.which("patchelf"),
    reason="needs Linux and patchelf",
)
def test_a_real_elf_is_relinked_to_the_system_soname(tmp_path):
    lib_dynload = Path(sysconfig.get_config_var("DESTSHARED"))
    source = next(lib_dynload.glob("_json*.so"), None) or next(lib_dynload.glob("*.so"))
    ext = tmp_path / source.name
    shutil.copy2(source, ext)
    patchelf = shutil.which("patchelf")
    subprocess.run(
        [patchelf, "--add-needed", VENDORED, str(ext)], check=True, timeout=60
    )

    assert freeze.point_at_system_alsa(patchelf, [ext]) == [ext]
    needed = freeze._needed(patchelf, ext)
    assert "libasound.so.2" in needed
    assert VENDORED not in needed


def test_pyinstaller_collects_no_alsa_inside_the_guard():
    pytest.importorskip("PyInstaller")
    from PyInstaller.depend import dylib

    system = "/usr/lib/x86_64-linux-gnu/libasound.so.2"
    vendored = f"/venv/site-packages/sherpa_onnx.libs/{VENDORED}"
    unrelated = "/usr/lib/x86_64-linux-gnu/libssl.so.3"
    before = dylib.exclude_list
    unrelated_before = dylib.include_library(unrelated)

    with freeze.alsa_never_collected():
        assert dylib.include_library(system) is False
        assert dylib.include_library(vendored) is False
        assert dylib.include_library(unrelated) == unrelated_before
    assert dylib.exclude_list is before


@pytest.mark.parametrize("platform, relinked", [("linux", True), ("win32", False)])
def test_build_runs_pyinstaller_inside_the_relink_on_linux_only(
    tmp_path, monkeypatch, platform, relinked
):
    import types

    state = {"inside": False, "seen": None}

    @contextlib.contextmanager
    def guard():
        state["inside"] = True
        yield
        state["inside"] = False

    def run(_args):
        state["seen"] = state["inside"]

    pyinstaller = types.ModuleType("PyInstaller")
    pyinstaller_main = types.ModuleType("PyInstaller.__main__")
    pyinstaller_main.run = run
    pyinstaller.__main__ = pyinstaller_main
    monkeypatch.setitem(sys.modules, "PyInstaller", pyinstaller)
    monkeypatch.setitem(sys.modules, "PyInstaller.__main__", pyinstaller_main)
    monkeypatch.setattr(freeze, "HERE", tmp_path)
    monkeypatch.setattr(freeze, "_verify_collect_targets", lambda: None)
    monkeypatch.setattr(freeze, "script_hidden_imports", lambda: [])
    monkeypatch.setattr(freeze, "skill_code_hidden_imports", lambda: [])
    monkeypatch.setattr(freeze, "system_alsa_only", guard)
    monkeypatch.setattr(
        freeze.tiktoken_bundle, "stage_cache", lambda d: d.mkdir(parents=True) or d
    )
    monkeypatch.setattr(freeze.sys, "platform", platform)

    freeze.build(onefile=True)

    assert state["seen"] is relinked


# ---------------------------------------------------------------------------
# The backstop and the CI proof
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        VENDORED,
        f"sherpa_onnx.libs/{VENDORED}",
        "libasound.so.2",
        "_internal\\libasound.so.2.0.0",
    ],
)
def test_any_bundled_alsa_fails_the_build(name):
    found = check.forbidden_entries([name])
    assert [n for n, _ in found] == [name]
    assert "LGPL" in found[0][1]
    assert check.reviewed_lgpl_entries([name]) == []


def test_alsa_is_no_longer_a_reviewed_exception():
    assert not any("libasound" in label for label, _ in check.REVIEWED_LGPL)


def test_the_smoke_test_hint_matches_the_runtime_error(tmp_path, monkeypatch):
    """smoke_test.py is stdlib-only, so it copies what it looks for."""
    from gaia.audio import diarize

    package = tmp_path / "sherpa_onnx"
    package.mkdir()
    (package / "__init__.py").write_text(
        "raise ImportError('libasound.so.2: cannot open shared object file')\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "sherpa_onnx", raising=False)
    with pytest.raises(diarize.DiarizationError) as e:
        diarize.load_engine()
    for part in smoke.ALSA_HINT_PARTS:
        assert part in str(e.value), part


def _result(code: int, out: str):
    return subprocess.CompletedProcess([], code, out, "")


@pytest.mark.parametrize(
    "platform, alsa, code, out, passes",
    [
        ("linux", "system", 0, "ENGINE_OK", True),
        ("linux", "system", 7, "ENGINE_ERROR libasound.so.2 ...", False),
        ("linux", "missing", 0, "ENGINE_OK", False),
        (
            "linux",
            "missing",
            7,
            "ENGINE_ERROR libasound.so.2 sudo apt install libasound2 "
            "sudo dnf install alsa-lib",
            True,
        ),
        ("linux", "missing", 7, "ENGINE_ERROR libasound.so.2 missing", False),
        ("darwin", "missing", 0, "ENGINE_OK", True),
    ],
)
def test_the_speaker_engine_smoke_check(monkeypatch, platform, alsa, code, out, passes):
    monkeypatch.setattr(smoke.sys, "platform", platform)
    monkeypatch.setattr(smoke, "_run_script", lambda *a, **k: _result(code, out))
    assert smoke.check_speaker_engine(Path("gaia-agent"), alsa) is passes


def test_every_distro_proves_both_states():
    """No ALSA: the agent starts and names the fix. With it: diarization runs."""
    text = WORKFLOW.read_text(encoding="utf-8")
    distro = text[text.index("distro-smoke:") :]
    missing = distro.index('smoke_test.py" agent/gaia-agent-linux-x64 --alsa missing')
    install = distro.index("- name: Install the system ALSA library")
    diarize = distro.index("--speakers-only --diarize")
    assert missing < install < diarize
    for package in ("alsa-lib", "libasound2", "libasound2t64"):
        assert f"alsa: {package}" in distro


def test_the_linux_freeze_installs_patchelf():
    lock = PACKAGING / "requirements-freeze.txt"
    assert '-r "${PACKAGING}/requirements-freeze.txt"' in WORKFLOW.read_text(
        encoding="utf-8"
    )
    assert "patchelf; sys_platform == 'linux'" in (
        PACKAGING / "requirements-freeze.in"
    ).read_text(encoding="utf-8")
    assert "\npatchelf==" in lock.read_text(encoding="utf-8")
