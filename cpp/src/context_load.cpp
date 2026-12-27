// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/context_load.h"

#include <cstdint>
#include <limits>

namespace gaia {

namespace {

int wholeCount(const json& from, const char* key) {
    const auto it = from.find(key);
    if (it == from.end() || !it->is_number_integer()) return -1;
    const auto n = it->get<std::int64_t>();
    return n >= 0 && n <= std::numeric_limits<int>::max() ? static_cast<int>(n) : -1;
}

long long aboutTokens(size_t bytes) {
    return static_cast<long long>((bytes + 3) / 4);
}

size_t messageBytes(const Message& m) {
    if (!m.parts) return m.content.size();
    size_t bytes = 0;
    for (const auto& part : *m.parts) {
        if (part.kind == ContentPart::Kind::TEXT) bytes += part.text.size();
    }
    return bytes;
}

}  // namespace

void readServerContext(const json& context, UsageStats& usage) {
    if (!context.is_object()) return;
    const int prompt = wholeCount(context, "last_prompt_tokens");
    // Zero can mean "served from cache, not counted", never an empty prompt.
    if (prompt <= 0) return;
    usage.serverPromptTokens = prompt;
    const int window = wholeCount(context, "capacity_tokens");
    usage.serverWindow = window > 0 ? window : 0;
}

json measuredContextUsage(const UsageStats& call, const std::vector<Message>& messages,
                          const std::string& systemPrompt, int fallbackWindow, int replyReserve,
                          const std::string& model, ContextCount count, size_t toolSchemaBytes) {
    const bool provider = count == ContextCount::Provider;
    const int prompt = provider ? call.promptTokens : call.serverPromptTokens;
    const int serverWindow = provider ? 0 : call.serverWindow;
    if (prompt <= 0) return nullptr;
    long long system = aboutTokens(systemPrompt.size());
    long long definitions = aboutTokens(toolSchemaBytes);
    long long tools = definitions;
    long long history = 0;
    int turns = 0;
    for (const auto& m : messages) {
        switch (m.role) {
        case MessageRole::SYSTEM:
            system += aboutTokens(messageBytes(m));
            break;
        case MessageRole::TOOL:
            tools += aboutTokens(messageBytes(m));
            break;
        case MessageRole::USER:
            ++turns;
            history += aboutTokens(messageBytes(m));
            break;
        case MessageRole::ASSISTANT:
            history += aboutTokens(messageBytes(m));
            for (const auto& tc : m.toolCalls) tools += aboutTokens(tc.name.size() + tc.arguments.size());
            break;
        }
    }
    // The reply is counted too, not estimated.
    history += call.completionTokens;
    const long long total = static_cast<long long>(prompt) + call.completionTokens;
    const long long estimated = system + tools + history;
    if (estimated > total) {
        system = system * total / estimated;
        tools = tools * total / estimated;
        definitions = definitions * total / estimated;
        history = history * total / estimated;
    }
    json measured = {{"source", provider ? "provider" : "lemonade"},
                     {"model", model},
                     {"prompt_tokens", prompt},
                     {"completion_tokens", call.completionTokens}};
    if (serverWindow > 0) measured["window"] = serverWindow;
    return {{"window", serverWindow > 0 ? serverWindow : fallbackWindow},
            {"reply_reserve", replyReserve},
            {"system", system},
            {"skills", 0},
            {"memory", 0},
            {"tools", tools},
            {"tool_definitions", definitions},
            {"documents", 0},
            {"history", history},
            {"query", 0},
            {"thinking", 0},
            {"history_budget", 0},
            {"history_used", 0},
            // Earlier turns: every user message but this turn's.
            {"turns_in_view", turns > 0 ? turns - 1 : 0},
            {"turns_hidden", 0},
            {"turns_summarized", 0},
            {"at_risk", json::array()},
            {"at_risk_tokens", 0},
            {"used", total},
            {"estimated_used", estimated},
            {"other", total - system - tools - history},
            {"measured", measured}};
}

json contextCategories(const json& usage) {
    const auto n = [&](const char* key) { return usage.value(key, 0LL); };
    json rows = json::array({
        {{"key", "system"}, {"label", "System prompt"}, {"tokens", n("system")}},
        {{"key", "tools"}, {"label", "Tool definitions"}, {"tokens", n("tool_definitions")}},
        {{"key", "skills"}, {"label", "Skills"}, {"tokens", n("skills")}},
        {{"key", "memory"}, {"label", "Memory"}, {"tokens", n("memory")}},
        {{"key", "documents"}, {"label", "Documents"}, {"tokens", n("documents")}},
        {{"key", "messages"},
         {"label", "Messages"},
         {"tokens", n("history") + n("tools") - n("tool_definitions")}},
    });
    if (n("thinking") > 0) rows.push_back({{"key", "thinking"}, {"label", "Thinking"}, {"tokens", n("thinking")}});
    if (n("other") > 0) {
        rows.push_back({{"key", "other"}, {"label", "Chat formatting and other"}, {"tokens", n("other")}});
    }
    return rows;
}

}  // namespace gaia
