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

namespace gaia::detail {

/// USERPROFILE as UTF-8, or empty when it is unset.
inline std::string userProfile() {
    const wchar_t* value = _wgetenv(L"USERPROFILE");
    return value ? std::filesystem::path(value).u8string() : std::string();
}

}  // namespace gaia::detail

#endif  // _WIN32
