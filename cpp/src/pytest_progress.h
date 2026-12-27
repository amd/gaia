// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <optional>
#include <regex>
#include <string>

namespace gaia::task_checks {

// For a complete capture of a timed-out pytest run, the last node with no
// reported outcome. Its presence does not establish the cause of the stall.
inline std::optional<std::string> pendingPytestItem(const std::string& command, const std::string& output) {
    // Never quote arbitrary output or combine the streams of several commands.
    static const std::regex runner(
        R"(^[ \t]*(?:(?:uv|poetry)[ \t]+run[ \t]+)?(?:(?:python[0-9.]*|py)[ \t]+-m[ \t]+)?py\.?test(?:[ \t]|$))",
        std::regex::icase);
    if (command.size() > 1024 || command.find_first_of(";&|<>`$\n\r") != std::string::npos ||
        !std::regex_search(command, runner) || output.find("collected ") == std::string::npos) return {};
    const auto end = output.find_last_not_of(" \t\r\n");
    if (end == std::string::npos) return {};
    const auto previous = output.rfind('\n', end);
    if (previous == std::string::npos || end - previous > 320) return {};
    const auto last = output.substr(previous + 1, end - previous);
    static const std::regex node(R"([\w./\\-]{1,150}\.py::(?:\w+::)?test\w*(?:\[[\w.-]+\])?)");
    if (!std::regex_match(last, node)) return {};
    return last;
}

} // namespace gaia::task_checks
