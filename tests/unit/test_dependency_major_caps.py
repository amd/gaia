# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Dependencies whose next major release removes APIs GAIA calls stay capped.

``pip install --pre "amd-gaia[ui]==<rc>"`` -- how release candidates are
installed -- also lets the resolver take pre-releases of every dependency.
With no upper bound it took ``httpx 1.0.dev`` (no top-level ``httpx.get`` /
``HTTPError`` / ``ConnectError``), which turned every Agent UI status call into
a 500 and a misleading "Lemonade Server is not installed", and ``APScheduler
4.0a`` (no ``apscheduler.schedulers`` / ``apscheduler.events``), which breaks
``gaia.schedule``. A future stable major would do the same to every install.

Static packaging assertions: they read setup.py, so they run in a venv that
never installed the package.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from packaging.markers import UndefinedComparison, UndefinedEnvironmentName
from packaging.requirements import Requirement
from packaging.version import Version

SETUP_PY = Path(__file__).resolve().parents[2] / "setup.py"


def _setup_kwargs() -> dict:
    tree = ast.parse(SETUP_PY.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "setup"
        ):
            wanted = {"install_requires", "extras_require"}
            return {
                kw.arg: ast.literal_eval(kw.value)
                for kw in node.keywords
                if kw.arg in wanted
            }
    raise AssertionError(f"No setup(...) call found in {SETUP_PY}")


def _requirements(name: str) -> list[tuple[str, Requirement]]:
    kwargs = _setup_kwargs()
    found = [("install_requires", r) for r in kwargs["install_requires"]]
    for extra, reqs in kwargs["extras_require"].items():
        found.extend((f"[{extra}]", r) for r in reqs)
    return [
        (where, Requirement(raw))
        for where, raw in found
        if Requirement(raw).name.lower() == name
    ]


@pytest.mark.parametrize(
    "package, broken_major",
    [("httpx", "1.0.dev6"), ("apscheduler", "4.0.0a6")],
)
def test_every_declaration_excludes_the_breaking_major(
    package: str, broken_major: str
) -> None:
    declared = _requirements(package)
    assert declared, f"setup.py no longer declares {package}; drop this guard"
    for where, req in declared:
        allows = req.specifier.contains(Version(broken_major), prereleases=True)
        assert not allows, (
            f"{where} declares '{req}', which admits {package} {broken_major}. "
            f"That release removes APIs GAIA imports; add an upper bound below it."
        )


def test_pypdfium2_is_floored_at_5_and_capped_below_6() -> None:
    """5.0 renamed ``PdfImage.get_pos`` to ``get_bounds``, which pdf_utils calls.

    No marker: every supported platform has a 5.x wheel.
    """
    declared = _requirements("pypdfium2")
    assert {where for where, _ in declared} >= {"[rag]", "[ui]"}
    for where, req in declared:
        assert req.marker is None, f"{where} declares '{req}' with a marker"
        assert req.specifier.contains(Version("5.14.0")), f"{where}: '{req}'"
        assert not req.specifier.contains(Version("4.30.0")), f"{where}: '{req}'"
        assert not req.specifier.contains(Version("6.0")), f"{where}: '{req}'"


_PLATFORMS = {
    "darwin-x64": {"sys_platform": "darwin", "platform_machine": "x86_64"},
    "darwin-arm64": {"sys_platform": "darwin", "platform_machine": "arm64"},
    "linux-x64": {"sys_platform": "linux", "platform_machine": "x86_64"},
    "win-x64": {"sys_platform": "win32", "platform_machine": "AMD64"},
}


@pytest.mark.parametrize("platform", sorted(_PLATFORMS))
def test_cryptography_is_capped_below_49_on_intel_mac_only(platform: str) -> None:
    """cryptography 49+ ships no macOS x86_64 wheel and its sdist needs Rust.

    48.0.1 is the last release with a universal2 wheel, so Intel Macs are
    capped there. Every other platform stays uncapped with a floor of 49, the
    first release that fixes the published advisories.
    """
    env = _PLATFORMS[platform]
    applies = [
        (where, req)
        for where, req in _requirements("cryptography")
        if req.marker is None or req.marker.evaluate(env)
    ]
    assert len(applies) == 1, f"{platform}: {applies}"
    where, req = applies[0]
    assert where == "install_requires", f"{platform}: '{req}' is in {where}"
    intel_mac = platform == "darwin-x64"
    assert (
        req.specifier.contains(Version("48.0.1")) == intel_mac
    ), f"{platform}: '{req}'"
    assert (
        req.specifier.contains(Version("50.0.2")) != intel_mac
    ), f"{platform}: '{req}'"


@pytest.mark.parametrize("platform", sorted(_PLATFORMS))
def test_every_extras_marker_evaluates_on_every_platform(platform: str) -> None:
    """``gaia init`` adds extras by reading these requirements back from the
    installed metadata and evaluating each marker for the PC it runs on."""
    for extra, reqs in _setup_kwargs()["extras_require"].items():
        for raw in reqs:
            marker = Requirement(raw).marker
            if marker is None:
                continue
            try:
                marker.evaluate({**_PLATFORMS[platform], "extra": extra})
            except (UndefinedComparison, UndefinedEnvironmentName) as e:
                raise AssertionError(
                    f"[{extra}] declares '{raw}', which cannot be evaluated on "
                    f"{platform}: {e} "
                    "(gaia.agents.install_hints.gaia_extra_requirements)"
                ) from e


def test_packaging_is_a_core_requirement() -> None:
    """install_hints imports it to evaluate those markers on every install."""
    declared = _requirements("packaging")
    assert [where for where, _ in declared] == ["install_requires"]
    assert declared[0][1].marker is None
