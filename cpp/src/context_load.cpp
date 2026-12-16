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
                          const std::string& model) {
    if (call.serverPromptTokens <= 0) return nullptr;
    long long system = aboutTokens(systemPrompt.size());
    long long tools = 0;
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
    // The reply is the server's own count.
    history += call.completionTokens;
    const long long total = static_cast<long long>(call.serverPromptTokens) + call.completionTokens;
    const long long estimated = system + tools + history;
    if (estimated > total) {
        system = system * total / estimated;
        tools = tools * total / estimated;
        history = history * total / estimated;
    }
    json measured = {{"source", "lemonade"},
                     {"model", model},
                     {"prompt_tokens", call.serverPromptTokens},
                     {"completion_tokens", call.completionTokens}};
    if (call.serverWindow > 0) measured["window"] = call.serverWindow;
    return {{"window", call.serverWindow > 0 ? call.serverWindow : fallbackWindow},
            {"reply_reserve", replyReserve},
            {"system", system},
            {"skills", 0},
            {"memory", 0},
            {"tools", tools},
            {"tool_definitions", 0},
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

json withServerLoad(json usage, const json& measured) {
    static const char* const kParts[] = {"system", "tools", "documents", "history", "query", "thinking"};
    static const char* const kSubParts[] = {"skills", "memory", "tool_definitions"};
    const auto n = [&usage](const char* key) { return usage.value(key, 0LL); };
    if (!usage.contains("thinking")) usage["thinking"] = 0;
    long long estimated = 0;
    for (const char* key : kParts) estimated += n(key);
    usage["estimated_used"] = estimated;
    usage["other"] = 0;
    usage["measured"] = measured.is_object() ? measured : json(nullptr);
    if (!measured.is_object()) {
        usage["used"] = estimated;
        return usage;
    }
    const long long total = measured.value("prompt_tokens", 0LL) + measured.value("completion_tokens", 0LL);
    if (estimated > total) {
        for (const char* key : kParts) usage[key] = n(key) * total / estimated;
        for (const char* key : kSubParts) usage[key] = n(key) * total / estimated;
    }
    long long parts = 0;
    for (const char* key : kParts) parts += n(key);
    usage["other"] = total - parts;
    usage["used"] = total;
    if (measured.value("window", 0LL) > 0) usage["window"] = measured["window"];
    return usage;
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
