// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Internal: the time limits of an MCP call. Not part of the public API.

#pragma once

namespace gaia::detail {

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
