// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// notify_desktop and list_windows: a desktop notification, and the titles of the open
// windows. The native counterparts of the Python agent's tools of the same names.

#pragma once

#include <functional>
#include <string>
#include <vector>

#include "gaia/export.h"
#include "gaia/tool_registry.h"

namespace gaia {

struct GAIA_API DesktopWindow {
    std::string title;
    std::string process;  // the program's file name, "" when it can't be read
    long pid = 0;         // 0 when unknown
};

/// The desktop the tools act on. Both throw std::runtime_error with a sentence saying
/// what failed.
struct GAIA_API DesktopBackend {
    std::function<void(const std::string& title, const std::string& message, int seconds)> notify;
    std::function<std::vector<DesktopWindow>()> windows;
};

/// This PC's desktop: a tray balloon and the Win32 window list on Windows, osascript on
/// macOS, notify-send and wmctrl on Linux.
GAIA_API DesktopBackend systemDesktop();

inline constexpr int kNotifyDefaultSeconds = 5;
inline constexpr int kNotifyMaxSeconds = 30;
inline constexpr size_t kNotifyTitleMaxBytes = 200;
inline constexpr size_t kNotifyMessageMaxBytes = 2000;
/// Most windows list_windows returns; the result says when more were open.
inline constexpr size_t kListWindowsMax = 200;

/// Registers notify_desktop and list_windows. Both ask first: a notification puts text on
/// the user's screen, and window titles name documents, mail and sites. Both are on demand.
GAIA_API void registerDesktopTools(ToolRegistry& registry, DesktopBackend backend = systemDesktop());

}  // namespace gaia
