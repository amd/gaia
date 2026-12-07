// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Windows environment values that must survive a non-ANSI code page. The
// narrow CRT environment is in the active code page, so a user name in a
// non-Latin script arrives as '?' or as an empty string. Read the wide value
// and let std::filesystem convert it to UTF-8.

#pragma once

#ifdef _WIN32

#include <cstdlib>
#include <filesystem>
#include <string>

#include "win_utf8.h"

namespace gaia::detail {

/// @p name as UTF-8, or empty when it is unset.
inline std::string envUtf8(const wchar_t* name) {
    const wchar_t* value = _wgetenv(name);
    return value ? std::filesystem::path(value).u8string() : std::string();
}

/// Read a path variable by its narrow name, as UTF-8. The name itself is
/// ASCII, but the value may not survive the active code page.
inline bool readEnvUtf8(const std::string& name, std::string& value) {
    const wchar_t* raw = _wgetenv(widen(name).c_str());
    if (!raw) return false;
    value = std::filesystem::path(raw).u8string();
    return true;
}

/// USERPROFILE as UTF-8, or empty when it is unset.
inline std::string userProfile() { return envUtf8(L"USERPROFILE"); }

}  // namespace gaia::detail

#endif  // _WIN32
