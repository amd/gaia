// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "replace_file.h"

#include <cerrno>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <system_error>
#include <thread>

#ifdef _WIN32
#include "win_utf8.h"
#endif

namespace gaia::detail {

std::string replaceFile(const std::filesystem::path& tmp, const std::filesystem::path& target) {
    std::error_code ec;
#ifdef _WIN32
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(3);
    while (!MoveFileExW(tmp.c_str(), target.c_str(), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)) {
        const DWORD err = GetLastError();
        const bool held = err == ERROR_ACCESS_DENIED || err == ERROR_SHARING_VIOLATION;
        if (held && std::chrono::steady_clock::now() < deadline) {
            std::this_thread::sleep_for(std::chrono::milliseconds(20));
            continue;
        }
        std::filesystem::remove(tmp, ec);
        if (held) {
            return "another program kept it open for three seconds (Windows error " + std::to_string(err) +
                   "). Close the program that has it open and try again";
        }
        return "Windows error " + std::to_string(err);
    }
#else
    if (std::rename(tmp.c_str(), target.c_str()) != 0) {
        const int renameErr = errno;
        std::filesystem::remove(tmp, ec);
        return std::strerror(renameErr);
    }
#endif
    return "";
}

}  // namespace gaia::detail
