// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "reasoning_tool.h"

#include <algorithm>
#include <cctype>

#include "gaia/model_registry.h"

namespace gaia {

ToolInfo reasoningEffortTool(std::function<std::optional<std::string>()> current,
                             std::function<void(const std::string&)> set, std::function<std::string()> model) {
    ToolInfo info;
    info.name = "set_reasoning_effort";
    info.description =
        "Set how much you reason for the rest of this request: low, medium or high. Set it once, when you know "
        "what the request needs: high for a multi-step plan, debugging, a calculation or a subtle comparison; low "
        "when the rest is routine (reading or listing files, lookups, a short reply). Each change makes the model "
        "re-read the whole conversation, so do not switch it step by step. Lasts until the user sends a new message.";
    info.parameters = {
        {"level", ToolParamType::STRING, true, "\"low\", \"medium\" or \"high\"."},
        {"reason", ToolParamType::STRING, false, "Why this step needs that level, in a few words."},
    };
    info.policy = ToolPolicy::ALLOW;
    info.callback = [current = std::move(current), set = std::move(set), model = std::move(model)](const json& args) -> json {
        const std::optional<std::string> previous = current();
        if (!previous) {
            // The chat switched to a model with no effort setting.
            return json{{"status", "error"},
                        {"error", model() + " has no reasoning-effort setting, so nothing changed. Continue without it."}};
        }
        std::string level = args.contains("level") && args["level"].is_string() ? args["level"].get<std::string>() : "";
        const std::string given = level;
        level.erase(std::remove_if(level.begin(), level.end(), [](unsigned char c) { return std::isspace(c); }), level.end());
        std::transform(level.begin(), level.end(), level.begin(), [](unsigned char c) { return std::tolower(c); });
        if (!isReasoningEffort(level)) {
            return json{{"status", "error"},
                        {"error", "level must be one of low, medium, high; got '" + given +
                                      "', so the effort is unchanged (" + *previous + ")."}};
        }
        set(level);
        return json{{"status", "success"}, {"previous", *previous}, {"level", level}};
    };
    return info;
}

} // namespace gaia
