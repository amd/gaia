// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#ifdef _WIN32

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <map>
#include <string>

namespace gaia::detail {

/// UTF-8 to the UTF-16 Windows takes for commands, folders and file names.
inline std::wstring widen(const std::string& utf8) {
    if (utf8.empty()) return {};
    const int n = MultiByteToWideChar(CP_UTF8, 0, utf8.data(), static_cast<int>(utf8.size()), nullptr, 0);
    std::wstring wide(static_cast<size_t>(n), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, utf8.data(), static_cast<int>(utf8.size()), &wide[0], n);
    return wide;
}

/// @p len UTF-16 units at @p wide, as UTF-8.
inline std::string narrow(const wchar_t* wide, size_t len) {
    if (len == 0) return {};
    const int n = WideCharToMultiByte(CP_UTF8, 0, wide, static_cast<int>(len), nullptr, 0, nullptr, nullptr);
    std::string utf8(static_cast<size_t>(n), '\0');
    WideCharToMultiByte(CP_UTF8, 0, wide, static_cast<int>(len), &utf8[0], n, nullptr, nullptr);
    return utf8;
}

inline std::string narrow(const std::wstring& wide) { return narrow(wide.data(), wide.size()); }

/// The environment block CreateProcessW takes: this process's variables with `env` over them.
/// Built for the one child, so commands started from several threads never see each other's.
/// An empty value removes the variable, as on this platform it always has.
inline std::wstring childEnvironment(const std::map<std::string, std::string>& env) {
    struct NoCase {
        bool operator()(const std::wstring& a, const std::wstring& b) const { return _wcsicmp(a.c_str(), b.c_str()) < 0; }
    };
    std::map<std::wstring, std::wstring, NoCase> vars;
    if (LPWCH block = GetEnvironmentStringsW()) {
        for (const wchar_t* p = block; *p; p += wcslen(p) + 1) {
            const std::wstring entry(p);
            // From 1: cmd.exe's per-drive folders are kept as "=C:=C:\\dir".
            const size_t eq = entry.find(L'=', 1);
            if (eq != std::wstring::npos) vars[entry.substr(0, eq)] = entry.substr(eq + 1);
        }
        FreeEnvironmentStringsW(block);
    }
    for (const auto& kv : env) {
        if (kv.second.empty()) vars.erase(widen(kv.first));
        else vars[widen(kv.first)] = widen(kv.second);
    }
    std::wstring out;
    for (const auto& kv : vars) {
        out += kv.first;
        out += L'=';
        out += kv.second;
        out.push_back(L'\0');
    }
    if (vars.empty()) out.push_back(L'\0');
    out.push_back(L'\0');
    return out;
}

}  // namespace gaia::detail

#endif  // _WIN32
