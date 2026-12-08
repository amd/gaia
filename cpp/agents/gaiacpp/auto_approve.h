// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// GAIA_AUTO_APPROVE_TOOLS: the opt-in an unattended harness (the gaia_* eval lanes, CI)
// sets so gated tools run without a prompt, read as the Python agent reads it
// (auto_approve_env_enabled in src/gaia/agents/base/console.py).

#pragma once

#include <algorithm>
#include <cctype>
#include <cstdlib>
#include <iostream>
#include <string>

namespace gaia {

inline constexpr const char* kAutoApproveToolsVar = "GAIA_AUTO_APPROVE_TOOLS";

/// On for 1, true, yes or on, in any case and with spaces around it. Anything else is off.
inline bool autoApproveToolsValue(const std::string& raw) {
    const size_t first = raw.find_first_not_of(" \t\r\n");
    if (first == std::string::npos) return false;
    std::string v = raw.substr(first, raw.find_last_not_of(" \t\r\n") - first + 1);
    std::transform(v.begin(), v.end(), v.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    return v == "1" || v == "true" || v == "yes" || v == "on";
}

/// Read once, at startup, before any tool can change the process environment. A value
/// that is neither on nor off leaves approvals on, and says so on stderr.
inline bool autoApproveToolsFromEnvironment() {
    const char* raw = std::getenv(kAutoApproveToolsVar);
    if (!raw) return false;
    const std::string value = raw;
    if (autoApproveToolsValue(value)) {
        std::cerr << "[gaiacpp] " << kAutoApproveToolsVar
                  << " is set: gated tools run without asking, except installs, learned-skill changes, "
                     "folders outside the allowed ones and shell commands that change anything.\n";
        return true;
    }
    std::string v = value;
    v.erase(std::remove_if(v.begin(), v.end(), [](unsigned char c) { return std::isspace(c); }), v.end());
    std::transform(v.begin(), v.end(), v.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    if (!v.empty() && v != "0" && v != "false" && v != "no" && v != "off") {
        std::cerr << "[gaiacpp] Ignored " << kAutoApproveToolsVar << "=" << value
                  << ": it takes 1, true, yes or on to pre-approve gated tools. Approvals are still asked for.\n";
    }
    return false;
}

}  // namespace gaia
