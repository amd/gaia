// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <chrono>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <string>

#include "wait_until.h"

/// A program left in the background, as a dev server is, whose life shows as growth of a file.
namespace testsupport {

/// The shell command that leaves it running in the current folder. It adds to `name` until
/// `name`.stop exists, five minutes at most. `posix` says which shell reads the command.
inline std::string startTicking(const std::string& name, bool posix) {
    if (posix) {
        return "(i=0; while [ $i -lt 1500 ] && [ ! -e " + name + ".stop ]; do echo x >> " + name +
               "; sleep 0.2; i=$((i+1)); done) >/dev/null 2>&1 &";
    }
    return "start \"\" /b cmd /c \"for /l %%i in (1,1,300) do @(if exist " + name + ".stop exit)&(echo x>>" + name +
           ")&(ping -n 2 127.0.0.1 >nul)\"";
}

inline ::testing::AssertionResult stillTicking(const std::filesystem::path& beat) {
    const auto size = [&] {
        std::error_code ec;
        const auto bytes = std::filesystem::file_size(beat, ec);
        return ec ? std::uintmax_t{0} : bytes;
    };
    const auto before = size();
    return waitUntil([&] { return size() > before; }, "another tick in " + beat.string(), std::chrono::seconds(6));
}

inline void stopTicking(const std::filesystem::path& beat) {
    std::ofstream(beat.string() + ".stop") << "x";
    stillTicking(beat);
}

}  // namespace testsupport
