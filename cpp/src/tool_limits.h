// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Internal: the caps on a tool name and a tool-name glob, shared by the tool
// registry and the MCP "alwaysAllow" reader, and on a command's kept output.
// Not part of the public API.

#pragma once

#include <cstddef>
#include <string>

namespace gaia::detail {

/// The longest tool-name glob withholdTools() and an MCP server's "alwaysAllow" accept.
inline constexpr size_t kMaxToolGlob = 256;

/// The longest tool name registerTool() accepts: room for an MCP tool name at the
/// spec's 128 characters plus its `mcp_<server>_` prefix. A native tool call
/// already refuses past 64, and the cap keeps a glob's cost on a name bounded.
inline constexpr size_t kMaxToolName = 256;

/// Shared by the shell and the agent when it limits extra verification.
inline constexpr int kShellTimeoutMs = 120000;

/// What a shell or git tool keeps of each output stream: this much of its start and, when it is
/// longer, this much of its end. The agent clips what the model sees and stores the rest for
/// read_tool_output, so the caps bound memory, not the conversation.
inline constexpr size_t kCommandOutputHeadBytes = 128u * 1024u;
inline constexpr size_t kCommandOutputTailBytes = 128u * 1024u;

/// Why @p pattern can't be a tool-name glob ("is empty", too long), "" when it can.
inline std::string toolGlobProblem(const std::string& pattern) {
    if (pattern.empty()) return "is empty";
    if (pattern.size() > kMaxToolGlob) {
        return "is " + std::to_string(pattern.size()) + " characters long; a tool-name glob is at most " +
               std::to_string(kMaxToolGlob);
    }
    return "";
}

}  // namespace gaia::detail
