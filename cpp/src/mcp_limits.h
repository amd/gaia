// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Internal limits for MCP names and calls. Not part of the public API.

#pragma once

#include <cctype>
#include <chrono>
#include <stdexcept>
#include <string>

namespace gaia::detail {

inline constexpr size_t kMaxMcpFunctionName = 64;
inline constexpr size_t kMcpNameHead = kMaxMcpFunctionName - 9;  // room for the hash suffix

inline std::string normalizeMcpName(std::string name) {
    for (char& c : name) {
        const auto byte = static_cast<unsigned char>(c);
        if (byte >= 0x80 || (!std::isalnum(byte) && c != '_' && c != '-')) c = '_';
    }
    return name;
}

/// The part of a tool name guaranteed to survive normalization and shortening.
inline std::string mcpPrefix(const std::string& server) {
    return normalizeMcpName(("mcp_" + server + "_").substr(0, kMcpNameHead));
}

/// Keep the server diagnostic for MCP clients. GAIA's own helpers need the
/// actual deadline without guessing from elapsed time or parsing that text.
class StdioTimeout : public std::runtime_error {
public:
    StdioTimeout(std::chrono::milliseconds duration, const std::string& message)
        : std::runtime_error(message), limit(duration) {}
    const std::chrono::milliseconds limit;
};

/// The longest "timeout" (seconds) an MCP server's config may ask for; same cap as the
/// Python client's MAX_SERVER_TIMEOUT_S.
inline constexpr int kMcpMaxServerTimeoutSec = 600;

/// The most one MCP call may take, in seconds, however often the server reports progress
/// (the spec asks clients for such a limit): 10x the server's timeout, so the 30 s default
/// allows 5 minutes of reported work, and at most an hour, which the 600 s cap reaches.
constexpr int mcpTotalCallLimit(int timeoutSec) {
    return timeoutSec >= 360 ? 3600 : timeoutSec * 10;
}

}  // namespace gaia::detail
