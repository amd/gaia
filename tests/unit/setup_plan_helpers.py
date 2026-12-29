# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A setup plan for tests of the routes that serve one."""

from __future__ import annotations


def full_setup_plan(**over):
    """A complete plan, as ``build_plan`` returns it; *over* sets what a test checks."""
    plan = {
        "profile": "gaia",
        "lemonade": {"mode": "gaia", "url": None, "reachable": False},
        "chat_model": {
            "id": "Gemma-4-E4B-it-GGUF",
            "user_set": False,
            "size_gb": None,
            "downloaded": None,
        },
        "recommended_model": None,
        "decided_after_server": True,
        "memory_gb": None,
        "memory_source": None,
        "capacity_gb": None,
        "disk": {"path": None, "free_gb": None, "reserve_gb": 10.0, "source": None},
        "download_gb": None,
        "disk_warning": None,
        "skipped_models": [],
        "options": [],
        "models": [],
        "catalog": [],
        "components": [],
        "backends": [],
        "npu": {"present": False, "ready": False, "problems": []},
        "system": {
            "gaia_build": {
                "version": "0.0.0",
                "kind": "source",
                "rc": None,
                "commit": None,
            },
            "gaia_version": "0.0.0",
            "gaia_home": "/home/gaia",
            "agent_version": None,
            "lemonade_version": None,
            "os": None,
            "processor": None,
            "physical_memory": None,
            "devices": [],
        },
        "vision_model": None,
    }
    plan.update(over)
    return plan
