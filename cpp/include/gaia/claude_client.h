// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Client for the Anthropic Messages API (Claude).
// Mirrors Python: src/gaia/llm/providers/claude.py
//
// The agent builds OpenAI-shaped chat requests for every backend. This client
// takes that request, sends it to POST /v1/messages, and answers in the shapes
// LemonadeClient answers in, so the agent loop reads both the same way.

#pragma once

#include <cstddef>
#include <functional>
#include <map>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include "gaia/export.h"
#include "gaia/http_client.h"
#include "gaia/types.h"

namespace gaia {

using json = nlohmann::json;

/// The Anthropic API root GAIA sends Claude requests to.
inline constexpr const char* CLAUDE_DEFAULT_URL = "https://api.anthropic.com/v1";
/// Python's DEFAULT_CLAUDE_MODEL (src/gaia/llm/claude_defaults.py).
inline constexpr const char* CLAUDE_DEFAULT_MODEL = "claude-sonnet-5";
/// Python's CLAUDE_CTX_SIZE: the floor of what current Claude models provide.
inline constexpr int CLAUDE_CONTEXT_SIZE = 200000;
/// max_tokens caps thinking and answer together, so a Lemonade-sized cap cuts answers off.
inline constexpr int CLAUDE_MIN_MAX_TOKENS = 8192;

/// A chat request rewritten for the Messages API.
struct GAIA_API ClaudeRequest {
    json body;
    /// Name sent to Anthropic -> GAIA tool name. Tool names are sanitized on the
    /// way out (a skill tool's "/" is refused) and restored on the way back.
    std::map<std::string, std::string> toolNames;
};

/// True when GAIA's network policy (<gaiaHome()>/policy.json) allows cloud models.
/// A file that can't be read or parsed blocks them, as Python's local_only does.
/// @param why  Set to the reason when blocked.
GAIA_API bool cloudModelsAllowed(std::string* why = nullptr);

class GAIA_API ClaudeClient {
public:
    /// @param baseUrl  API root ending in /v1, e.g. CLAUDE_DEFAULT_URL
    /// @param apiKey   An API key (x-api-key) or an OAuth token from
    ///                 `claude setup-token` (sk-ant-oat..., sent as a bearer token)
    /// @throws std::invalid_argument for an empty key
    ClaudeClient(const std::string& baseUrl, const std::string& apiKey, bool debug = false);

    ClaudeClient(const ClaudeClient&) = delete;
    ClaudeClient& operator=(const ClaudeClient&) = delete;

    /// OpenAI chat request -> Messages API request. System messages are hoisted,
    /// assistant tool_calls become tool_use blocks, and each group of role=tool
    /// replies becomes one user turn of tool_result blocks. Prompt-cache marks go
    /// on the last tool, the system prompt and the newest message.
    /// @throws std::invalid_argument for a request Claude can't be sent: a model
    ///         id that isn't claude-*, tool_choice "required", a tool call whose
    ///         results are missing or not right after it, two tools whose names
    ///         clash once sanitized, or no user/assistant message at all
    static ClaudeRequest toMessagesRequest(const json& chatRequest);

    /// Messages API reply -> OpenAI chat completion (choices[0].message, finish_reason, usage).
    /// @throws std::runtime_error for a refusal, a tool this request did not
    ///         offer, or a reply with neither text nor a tool call that did not
    ///         stop at max_tokens
    static json toChatCompletion(const json& message, const std::map<std::string, std::string>& toolNames);

    /// POST /messages, answered as an OpenAI chat completion body (JSON text).
    std::string chatCompletions(const json& chatRequest, int timeoutSec);

    /// POST /messages with "stream": true. Text goes to onToken as it arrives,
    /// tool calls to outToolCalls once complete. Returns one OpenAI-style SSE
    /// "data:" line carrying finish_reason and usage, the parts the agent reads
    /// from a raw Lemonade stream.
    /// @param timeoutSec  Longest wait for new output, as LemonadeClient uses it
    std::string chatCompletionsStreaming(const json& chatRequest, StreamCallback onToken,
                                         std::vector<ToolCall>& outToolCalls, int timeoutSec);

    void setReasoningCallback(StreamCallback cb) { reasoningCallback_ = std::move(cb); }
    void setToolCallCallback(std::function<void(const ToolCall&)> cb) { toolCallCallback_ = std::move(cb); }
    void setAbortCheck(std::function<bool()> check) {
        abortCheck_ = check;
        http_.setCancelCheck(std::move(check));
    }
    void setMaxReplyBytes(std::size_t bytes) { maxReplyBytes_ = bytes; }

    const std::string& baseUrl() const { return baseUrl_; }

private:
    /// A failed request as an HttpError that says what to do, status kept so the
    /// agent still retries 429/5xx.
    [[noreturn]] void rethrowActionable(const HttpError& e) const;

    std::string baseUrl_;
    bool debug_ = false;
    std::size_t maxReplyBytes_ = 64u << 20;
    std::function<bool()> abortCheck_;
    StreamCallback reasoningCallback_;
    std::function<void(const ToolCall&)> toolCallCallback_;
    HttpClient http_;
};

}  // namespace gaia
