# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

import sys

import pytest

from ._scripts import load


@pytest.mark.parametrize(
    "script,heavy",
    [
        ("train/runpod_ctl.py", ["runpod"]),
        ("train/ft_train_unsloth.py", ["unsloth", "datasets", "trl"]),
    ],
)
def test_heavy_deps_stay_lazy(monkeypatch, script, heavy):
    for name in heavy:
        monkeypatch.setitem(sys.modules, name, None)
    load.__wrapped__(script)


def test_runpod_ctl_reads_direct_ssh():
    rc = load("train/runpod_ctl.py")
    pod = {
        "ssh": {"direct": {"host": "1.2.3.4", "port": 22022}},
        "runtime": {"uptime": 40},
    }
    assert rc.direct_ssh(pod) == ("1.2.3.4", 22022, 40)
    assert rc.direct_ssh({"ssh": None, "runtime": None}) == (None, None, 0)


def test_runpod_create_body():
    rc = load("train/runpod_ctl.py")
    body = rc.create_body("NVIDIA L40S", "COMMUNITY", 50, "img", "ssh-ed25519 AAA")
    assert body["cloud"] == "COMMUNITY"
    assert body["env"] == {"PUBLIC_KEY": "ssh-ed25519 AAA"}
    assert body["gpu"]["id"] == "NVIDIA L40S" and body["ports"] == ["22/tcp"]
    assert "cloud" not in rc.create_body("g", "ALL", 50, "img", "k")
