// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <chrono>
#include <filesystem>
#include <system_error>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#endif

namespace testsupport {

/// Makes the file or folder at `path` look last changed `hours` ago; throws when it can't.
inline void setAge(const std::filesystem::path& path, int hours) {
#ifdef _WIN32
    // MinGW's last_write_time() can't change a folder.
    const HANDLE h = CreateFileW(path.c_str(), FILE_WRITE_ATTRIBUTES, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                                 nullptr, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS, nullptr);
    FILETIME ft;
    GetSystemTimeAsFileTime(&ft);
    ULARGE_INTEGER t;
    t.LowPart = ft.dwLowDateTime;
    t.HighPart = ft.dwHighDateTime;
    t.QuadPart -= static_cast<ULONGLONG>(hours) * 36000000000ULL;  // 100 ns units
    ft.dwLowDateTime = t.LowPart;
    ft.dwHighDateTime = t.HighPart;
    const bool ok = h != INVALID_HANDLE_VALUE && SetFileTime(h, nullptr, nullptr, &ft);
    const std::error_code ec(static_cast<int>(GetLastError()), std::system_category());
    if (h != INVALID_HANDLE_VALUE) CloseHandle(h);
    if (!ok) throw std::filesystem::filesystem_error("setAge", path, ec);
#else
    std::filesystem::last_write_time(path, std::filesystem::file_time_type::clock::now() - std::chrono::hours(hours));
#endif
}

}  // namespace testsupport
