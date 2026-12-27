// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Its own unit, so a program that only reads the environment doesn't link all of types.cpp.

#include "gaia/types.h"

#include <cstdlib>
#include <string>

#ifdef _WIN32
#include "win_utf8.h"
#endif

namespace gaia {

bool readEnvVar(const char* name, std::string& value) {
#ifdef _WIN32
    const std::wstring wideName = detail::widen(name ? name : "");
    if (wideName.empty()) return false;
    // GetLastError() is the only way to tell unset from empty, so clear it before each call.
    SetLastError(ERROR_SUCCESS);
    DWORD need = GetEnvironmentVariableW(wideName.c_str(), nullptr, 0);
    std::wstring buf;
    // Another thread can grow the value between the calls, so retry until it fits.
    while (need != 0) {
        buf.assign(need, L'\0');
        SetLastError(ERROR_SUCCESS);
        const DWORD got = GetEnvironmentVariableW(wideName.c_str(), &buf[0], need);
        if (got < need) {
            if (got == 0 && GetLastError() == ERROR_ENVVAR_NOT_FOUND) return false;
            value = detail::narrow(buf.data(), got);
            return true;
        }
        need = got;
    }
    if (GetLastError() == ERROR_ENVVAR_NOT_FOUND) return false;
    value.clear();
    return true;
#else
    const char* raw = name ? std::getenv(name) : nullptr;
    if (!raw) return false;
    value = raw;
    return true;
#endif
}

}  // namespace gaia
