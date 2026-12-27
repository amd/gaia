// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <algorithm>
#include <chrono>
#include <functional>
#include <gaia/secrets.h>
#include <gaia/types.h>
#include "wire_util.h"

namespace gaia {

inline bool validQuestionAnswer(const std::string& value) {
    return value.size() <= 8192 && value.find_first_not_of(" \t\r\n") != std::string::npos &&
           value.find('\0') == std::string::npos && !looksLikeCredential(value);
}

inline json unansweredQuestion(const json& args) {
    return {{"status", "unanswered"}, {"result", "__NO_RESPONSE__ Do not act on a guess."},
            {"unconfirmed_suggestion", args.value("default_if_no_response", "")}};
}

// How Auto's check reads an answer: the assistant wrote its choices, so a picked one is marked as such.
inline std::string saidAnswer(const json& args, const std::string& answer) {
    const json choices = args.value("choices", json::array());
    const bool picked = std::find(choices.begin(), choices.end(), json(answer)) != choices.end();
    return (picked ? "(picked from the assistant's choices) " : "") + answer;
}

// Both transports publish the same question. Only a reply to its ID can answer it.
inline ToolInfo questionTool(std::chrono::milliseconds limit,
                             std::function<json(const json&, const json&, std::chrono::milliseconds)> ask) {
    ToolInfo tool;
    tool.name = "request_user_input";
    tool.description = "Ask one non-sensitive clarification and wait for the reply. Never ask for secrets or "
                       "permissions. An unanswered question authorizes nothing.";
    tool.policy = ToolPolicy::ALLOW;
    tool.usesWorkingFolder = false;
    tool.parameters = {
        {"message", ToolParamType::STRING, true, "Question to show in chat"},
        {"choices", ToolParamType::ARRAY, false, "Optional short answers",
         {{"type", "array"}, {"items", {{"type", "string"}}}, {"maxItems", 4}}},
        {"timeout_seconds", ToolParamType::INTEGER, false, "Wait 10 to 600 seconds, default 300"},
        {"continue_if_no_response", ToolParamType::BOOLEAN, false, "Stop the turn on timeout if false"},
        {"default_if_no_response", ToolParamType::STRING, false, "Suggestion only, never a user's answer"}};
    tool.callback = [limit, ask](const json& args) -> json {
        const auto message = args.at("message").get<std::string>();
        const auto choices = args.value("choices", json::array());
        const auto suggestion = args.value("default_if_no_response", "");
        if (message.find_first_not_of(" \t\r\n") == std::string::npos || message.size() > 2048 ||
            looksLikeCredential(message) || !choices.is_array() || choices.size() > 4 || suggestion.size() > 256 ||
            looksLikeCredential(suggestion))
            return {{"status", "error"}, {"error", "Ask a short non-sensitive question with up to four choices"}};
        json options = json::array();
        for (const auto& choice : choices) {
            if (!choice.is_string() || choice.get_ref<const std::string&>().size() > 256 ||
                choice.get_ref<const std::string&>().find_first_not_of(" \t\r\n") == std::string::npos ||
                looksLikeCredential(choice.get_ref<const std::string&>()))
                return {{"status", "error"}, {"error", "Use short non-sensitive text choices"}};
            options.push_back({{"label", choice}, {"value", choice}, {"description", ""}});
        }
        const auto wait = std::min(limit, std::chrono::milliseconds(
            std::clamp(args.value("timeout_seconds", 300), 10, 600) * 1000));
        return ask(args, {{"type", "needs_input"}, {"request_id", wire::randomHex(16)}, {"question", message},
                          {"options", options}, {"allow_free_text", true}, {"sensitive", false},
                          {"timeout_seconds", (wait.count() + 999) / 1000}}, wait);
    };
    return tool;
}

}  // namespace gaia
