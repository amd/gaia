# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Computer use: finding, reading and changing things on the user's PC.

Everything on the PC is a resource (:mod:`gaia.computer.model`). One engine
(:mod:`gaia.computer.engine`) offers the same eight verbs over all of them, and
providers (:mod:`gaia.computer.providers`) answer for each kind on each
operating system. The capability is off until a person turns it on
(:mod:`gaia.computer.gate`).
"""

from gaia.computer.engine import Computer, same_value
from gaia.computer.errors import (
    AppNotGranted,
    ApprovalNeeded,
    Cancelled,
    CapabilityOff,
    ComputerError,
    NotConfirmed,
    NotFound,
    NotSupported,
    Refused,
)
from gaia.computer.factory import action_log_path, build
from gaia.computer.gate import Gate, PersonApproval, tier_of
from gaia.computer.journal import Journal
from gaia.computer.model import (
    ActionSpec,
    Level,
    PropertySpec,
    Provider,
    Resource,
    Risk,
)

__all__ = [
    "action_log_path",
    "build",
    "ActionSpec",
    "AppNotGranted",
    "ApprovalNeeded",
    "Cancelled",
    "CapabilityOff",
    "Computer",
    "ComputerError",
    "Gate",
    "Journal",
    "Level",
    "NotConfirmed",
    "NotFound",
    "NotSupported",
    "PersonApproval",
    "PropertySpec",
    "Provider",
    "Refused",
    "Resource",
    "Risk",
    "same_value",
    "tier_of",
]
