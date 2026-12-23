// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Live drafts of a tool call still being written by the model.
// Ported from Python: partial_json_string() in src/gaia/agents/base/tools.py and
// Agent._report_tool_call_draft() in src/gaia/agents/base/agent.py.

#pragma once

#include <chrono>
#include <functional>
#include <optional>
#include <string>

#include "gaia/export.h"
#include "gaia/types.h"

namespace gaia {

/// The text of string field `key` in JSON `arguments` still being written:
/// what has arrived so far, stopping at the closing quote or at an escape or
/// UTF-8 character cut off mid-way. nullopt before the field starts.
GAIA_API std::optional<std::string> partialJsonString(const std::string& arguments, const std::string& key);

struct ToolCallDraft {
    std::string text;
    std::string target;  // "" while the file is not known
    //: True when the call adds to the end of the file (its `append` argument
    //: has fully arrived as true), so `text` is only the new part.
    bool append = false;
};

/// The draft `tool` shows for a call whose `arguments` are still arriving.
/// nullopt for a tool with no draftArgument, or before any of its text is written.
GAIA_API std::optional<ToolCallDraft> toolCallDraft(const ToolInfo& tool, const std::string& arguments);

/// Turns a growing tool call into drafts, no more often than `interval`.
class GAIA_API ToolDraftReporter {
public:
    using Clock = std::function<std::chrono::steady_clock::time_point()>;
    using FindTool = std::function<const ToolInfo*(const std::string& name)>;
    using Sink = std::function<void(const std::string& tool, const ToolCallDraft& draft)>;

    static constexpr std::chrono::milliseconds kInterval{250};

    ToolDraftReporter(FindTool findTool, Sink sink, std::chrono::milliseconds interval = kInterval,
                      Clock clock = [] { return std::chrono::steady_clock::now(); });

    /// Feed the call as written so far; the first one with text is reported at once.
    void onToolCall(const ToolCall& call);

private:
    FindTool findTool_;
    Sink sink_;
    std::chrono::milliseconds interval_;
    Clock clock_;
    std::optional<std::chrono::steady_clock::time_point> next_;
};

}  // namespace gaia
