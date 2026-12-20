// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Claude model selection and request adaptation for Anthropic's OpenAI compatibility API.
#pragma once

#include <string>
#include <gaia/types.h>

namespace gaia {
inline constexpr const char* kClaudeEndpoint = "https://api.anthropic.com/v1";
inline constexpr const char* kDefaultClaudeModel = "claude-sonnet-5";  // gaia.llm.claude_defaults

inline bool isClaudeModelId(const std::string& model) {
    return model.rfind("claude-", 0) == 0 && model.size() > 7 &&
           model.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789.-_") == std::string::npos;
}

// https://platform.claude.com/docs/en/api/openai-sdk
// Recent Claude models reject the local sampling defaults. Side calls and
// schema repairs also use this transport, so adapt both completion paths here.
inline json claudeRequest(json body) {
    for (const char* key : {"temperature", "top_p", "top_k", "min_p", "reasoning_effort",
                            "chat_template_kwargs", "reasoning_budget", "repeat_penalty"}) {
        body.erase(key);
    }
    return body;
}
}  // namespace gaia
