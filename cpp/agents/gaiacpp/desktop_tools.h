// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The clipboard, a desktop notification and the list of open apps: the Python
// agent's read_clipboard, write_clipboard, notify_desktop and list_windows,
// with the same arguments and result fields. Each uses the program the
// desktop already has (pbcopy and osascript on macOS; wl-clipboard, xclip or
// xsel, notify-send and wmctrl on Linux) and says which one is missing.

#pragma once

#include <vector>

#include "gaia/tool_registry.h"

namespace gaia {

/// The four tools, on a desktop they are built for. Empty on Windows, where
/// they are not built yet, so the model is not offered tools that can't work.
std::vector<ToolInfo> desktopTools();

} // namespace gaia
