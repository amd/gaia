# Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The user docs for the one-line installers say what the scripts do.

The Quickstart once told one-liner users to install uv first and to run
``gaia init --profile minimal`` next, long after the scripts stopped needing
Python and started pointing at ``gaia-cli``. These checks read the scripts and
the docs together so the two cannot drift apart again.
"""

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
INSTALL_SH = REPO_ROOT / "installer" / "scripts" / "install.sh"
INSTALL_PS1 = REPO_ROOT / "installer" / "scripts" / "install.ps1"
QUICKSTART = REPO_ROOT / "docs" / "quickstart.mdx"
TUI_GUIDE = REPO_ROOT / "docs" / "guides" / "tui.mdx"
LINUX_PACKAGES = REPO_ROOT / "installer" / "tui" / "linux" / "build-packages.sh"
MACOS_PACKAGE = REPO_ROOT / "installer" / "tui" / "macos" / "build-pkg.sh"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _cli_install_section() -> str:
    text = _read(QUICKSTART)
    start = text.index("### CLI Install")
    end = text.index("### Manual Install", start)
    return text[start:end]


def test_quickstart_one_liner_asks_for_no_python_tooling():
    """The scripts install no Python, so the docs must not ask for uv first."""
    for script in (INSTALL_SH, INSTALL_PS1):
        body = _read(script)
        assert "pip install" not in body and "uv " not in body, script.name
    section = _cli_install_section()
    assert "install uv" not in section
    assert "/setup" not in section


@pytest.mark.parametrize("script", [INSTALL_SH, INSTALL_PS1], ids=lambda p: p.name)
def test_quickstart_next_step_is_the_one_the_installer_prints(script):
    """Both closing banners say to open gaia-cli; the Quickstart says the same."""
    assert re.search(r"Open GAIA: .*gaia-cli", _read(script), re.S)
    section = _cli_install_section()
    tips = re.findall(r"<Tip>(.*?)</Tip>", section, re.S)
    assert len(tips) == 2
    for tip in tips:
        assert "gaia-cli" in tip
        assert "gaia init" not in tip


def test_quickstart_says_the_shell_installer_covers_macos():
    assert "Darwin" in _read(INSTALL_SH)
    assert '<Tab title="Linux and macOS">' in _cli_install_section()


def test_quickstart_documents_the_release_pin_both_scripts_read():
    for script in (INSTALL_SH, INSTALL_PS1):
        assert "GAIA_RELEASE_TAG" in _read(script), script.name
    section = _cli_install_section()
    examples = re.findall(r"GAIA_RELEASE_TAG\s*=\s*\"?(v[^\s\"]+)", section)
    assert len(examples) == 2, "one example per shell"
    # The shape both scripts accept before anything installs.
    for tag in examples:
        assert re.fullmatch(r"v\d+\.\d+\.\d+(-rc[1-9]\d*)?", tag), tag


def test_quickstart_lists_every_program_the_one_liner_installs():
    section = _cli_install_section()
    for program in ("gaia-cli", "gaia-agent", "gaiacpp"):
        assert program in _read(INSTALL_SH)
        assert program in _read(INSTALL_PS1)
        assert section.count(f"`{program}") >= 2, f"{program} missing from a tab"


def test_tui_guide_does_not_say_packages_leave_gaia_for_first_launch():
    """The .deb, .rpm and .pkg all carry the frozen gaia core."""
    assert "core/gaia" in _read(LINUX_PACKAGES)
    assert "core/gaia" in _read(MACOS_PACKAGE)
    guide = _read(TUI_GUIDE)
    assert "carries only those binaries" not in guide
    assert "package also carries the `gaia` command" in guide
