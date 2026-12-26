# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The names of the computer-use tools, in one place.

Imports nothing, so every list elsewhere (confirmation, risk labels, model
features, bundles, planted-instruction scanning, narration) can be derived from
these instead of being kept by hand.
"""

#: Every engine tool, in registration order.
TOOL_NAMES = (
    "pc_find",
    "pc_get",
    "pc_set",
    "pc_act",
    "pc_wait",
    "pc_save",
    "pc_restore",
    "pc_look",
    "pc_batch",
)

#: Tools that only read. Everything else can change the PC.
READ_ONLY_TOOLS = frozenset({"pc_find", "pc_get", "pc_wait", "pc_look", "pc_save"})

#: Tools that can change the PC.
CHANGING_TOOLS = frozenset(TOOL_NAMES) - READ_ONLY_TOOLS

#: How GAIA asks a person to turn computer use on, or to grant an app.
REQUEST_TOOLS = ("request_computer_use", "request_app_access")

#: Everything computer use adds to an agent.
ALL_TOOLS = TOOL_NAMES + REQUEST_TOOLS
