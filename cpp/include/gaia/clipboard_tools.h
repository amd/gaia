// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// read_clipboard and write_clipboard: the text on the system clipboard. The native
// counterparts of the Python agent's tools of the same names.

#pragma once

#include <functional>
#include <string>

#include "gaia/export.h"
#include "gaia/tool_registry.h"

namespace gaia {

/// Where clipboard text comes from and goes to. Both throw std::runtime_error with a
/// sentence saying what failed.
struct GAIA_API ClipboardBackend {
    std::function<std::string()> read;
    std::function<void(const std::string&)> write;
};

/// The PC's own clipboard: the Win32 API on Windows, pbpaste/pbcopy on macOS, and
/// wl-clipboard, xclip or xsel on Linux.
GAIA_API ClipboardBackend systemClipboard();

/// Most text read_clipboard returns; the rest is cut and the result says so.
inline constexpr size_t kClipboardReadMaxBytes = 100000;
/// Most text write_clipboard accepts.
inline constexpr size_t kClipboardWriteMaxBytes = 1000000;

/// Registers read_clipboard and write_clipboard. Both ask first: the clipboard may hold a
/// password, and a write replaces what the user pastes next. Both are on demand.
GAIA_API void registerClipboardTools(ToolRegistry& registry, ClipboardBackend backend = systemClipboard());

}  // namespace gaia
