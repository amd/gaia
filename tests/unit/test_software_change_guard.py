# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The root conftest stops a test from installing or removing real software."""

import subprocess
import sys

import pytest

#: Not a product code, so even without the guard nothing could be removed.
NO_SUCH_PRODUCT = "{00000000-0000-0000-0000-000000000000}"


@pytest.mark.parametrize(
    "command",
    [
        ["msiexec", "/x", NO_SUCH_PRODUCT, "/qn"],
        ["C:\\Windows\\System32\\msiexec.exe", "/x", NO_SUCH_PRODUCT, "/qn"],
        f"msiexec /x {NO_SUCH_PRODUCT} /qn",
        ["sudo", "-n", "apt", "remove", "-y", "lemonade-no-such-package"],
        ["dpkg", "-r", "lemonade-no-such-package"],
        ["sudo", "-n", "dpkg", "-r", "lemonade-no-such-package"],
        ["/usr/bin/dpkg", "--purge", "lemonade-no-such-package"],
    ],
)
def test_changing_real_software_fails_the_test(command):
    with pytest.raises(pytest.fail.Exception, match="for real"):
        subprocess.run(command, check=False)


def test_a_blanket_except_does_not_hide_it():
    with pytest.raises(pytest.fail.Exception, match="for real"):
        try:
            subprocess.run(["msiexec", "/x", NO_SUCH_PRODUCT, "/qn"], check=False)
        except Exception:  # what the installer does around its own calls
            pass


def test_asking_about_a_package_is_allowed():
    try:
        subprocess.run(
            ["dpkg", "-s", "lemonade-no-such-package"], capture_output=True, check=False
        )
    except FileNotFoundError:
        pass  # no dpkg here: the guard let the call through, which is the point


def test_other_programs_still_run():
    done = subprocess.run(
        [sys.executable, "-c", "print('msiexec')"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert done.stdout.strip() == "msiexec"
