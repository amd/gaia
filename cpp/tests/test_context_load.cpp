// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The context meter shows what a model call put on the server, as Lemonade
// counted it; the parts are estimates fitted to that total.

#include <gtest/gtest.h>

#include <gaia/context_load.h>

#include <string>
#include <vector>

using namespace gaia;

namespace {

Message msg(MessageRole role, std::string content) {
    Message m;
    m.role = role;
    m.content = std::move(content);
    return m;
}

std::vector<Message> chat() {
    Message call = msg(MessageRole::ASSISTANT, "");
    call.toolCalls.push_back({"c1", "read_file", R"({"path":"report.md"})"});
    Message result = msg(MessageRole::TOOL, std::string(4000, 'x'));
    result.name = "read_file";
    result.toolCallId = "c1";
    return {msg(MessageRole::USER, "first question"), msg(MessageRole::ASSISTANT, "first answer"),
            msg(MessageRole::USER, "read report.md"), call, result};
}

UsageStats counted(int prompt, int written, int window) {
    UsageStats u;
    u.promptTokens = prompt;
    u.completionTokens = written;
    readServerContext({{"last_prompt_tokens", prompt}, {"capacity_tokens", window}, {"slot_id", 1}}, u);
    return u;
}

long long parts(const json& usage) {
    long long sum = 0;
    for (const char* key : {"system", "tools", "documents", "history", "query", "thinking", "other"}) {
        sum += usage[key].get<long long>();
    }
    return sum;
}

}  // namespace

TEST(ContextLoad, LemonadesCountIsTheTotal) {
    const json usage = measuredContextUsage(counted(410000, 1000, 1048576), chat(), "You are GAIA.", 32768, 4096, "Qwen");

    EXPECT_EQ(usage["used"], 411000);
    EXPECT_EQ(usage["window"], 1048576);
    EXPECT_EQ(usage["measured"]["source"], "lemonade");
    EXPECT_EQ(usage["measured"]["prompt_tokens"], 410000);
    EXPECT_EQ(usage["measured"]["completion_tokens"], 1000);
    EXPECT_EQ(usage["turns_in_view"], 1);
    EXPECT_GE(usage["tools"].get<int>(), 1000);
    EXPECT_GT(usage["other"].get<long long>(), 0);
    EXPECT_EQ(parts(usage), 411000);
}

TEST(ContextLoad, AnEstimateAboveTheCountIsFittedToIt) {
    const json usage = measuredContextUsage(counted(300, 20, 0), chat(), "You are GAIA.", 32768, 4096, "Qwen");

    EXPECT_EQ(usage["used"], 320);
    EXPECT_EQ(usage["window"], 32768);  // the server sent none: the agent's own
    EXPECT_FALSE(usage["measured"].contains("window"));
    EXPECT_GE(usage["other"].get<long long>(), 0);
    EXPECT_EQ(parts(usage), 320);
}

TEST(ContextLoad, NoLemonadeCountMeansNoReport) {
    UsageStats plain;
    plain.promptTokens = 900;
    plain.completionTokens = 10;
    EXPECT_TRUE(measuredContextUsage(plain, chat(), "", 32768, 4096, "Qwen").is_null());

    UsageStats zero;
    readServerContext({{"last_prompt_tokens", 0}, {"capacity_tokens", 4096}}, zero);
    readServerContext("garbage", zero);
    readServerContext({{"last_prompt_tokens", -5}}, zero);
    EXPECT_EQ(zero.serverPromptTokens, 0);
    EXPECT_EQ(zero.serverWindow, 0);
}

TEST(ContextLoad, AnOnlineProvidersCountIsNamedAsItsOwn) {
    UsageStats online;
    online.promptTokens = 32;
    online.completionTokens = 26;
    const json usage = measuredContextUsage(online, chat(), "You are GAIA.", 200000, 4096, "venice.deep",
                                            ContextCount::Provider);
    EXPECT_EQ(usage["used"], 58);
    EXPECT_EQ(usage["window"], 200000);
    EXPECT_EQ(usage["measured"]["source"], "provider");
    EXPECT_EQ(usage["measured"]["prompt_tokens"], 32);
    EXPECT_FALSE(usage["measured"].contains("window"));
    EXPECT_EQ(parts(usage), 58);
    EXPECT_TRUE(measuredContextUsage(UsageStats{}, chat(), "", 200000, 4096, "venice.deep", ContextCount::Provider)
                    .is_null());
}

TEST(ContextLoad, ATurnKeepsTheLatestCallsCount) {
    UsageStats turn;
    turn += counted(1000, 10, 8192);
    turn += counted(5000, 10, 8192);
    UsageStats uncounted;
    uncounted.promptTokens = 6000;
    turn += uncounted;
    EXPECT_EQ(turn.serverPromptTokens, 5000);
    EXPECT_EQ(turn.promptTokens, 12000);
}

TEST(ContextLoad, ThePanelsRowsAddUpToTheTotal) {
    const json usage = measuredContextUsage(counted(410000, 1000, 1048576), chat(), "You are GAIA.", 32768, 4096, "Qwen");
    long long sum = 0;
    bool other = false;
    for (const auto& row : contextCategories(usage)) {
        sum += row["tokens"].get<long long>();
        other = other || row["key"] == "other";
    }
    EXPECT_EQ(sum, 411000);
    EXPECT_TRUE(other);
}

TEST(ContextLoad, ToolSchemasAreCountedAsDefinitionsNotLeftOver) {
    const auto usageWith = [](size_t schemaBytes) {
        return measuredContextUsage(counted(20000, 100, 65536), chat(), "You are GAIA.", 32768, 4096, "Qwen",
                                    ContextCount::Lemonade, schemaBytes);
    };
    const json none = usageWith(0);
    const json sent = usageWith(22000);
    EXPECT_EQ(none["tool_definitions"], 0);
    EXPECT_EQ(sent["tool_definitions"], 5500);
    // Moved out of `other`, with the tool results still beside them in `tools`.
    EXPECT_EQ(sent["tools"].get<int>(), none["tools"].get<int>() + 5500);
    EXPECT_EQ(sent["other"].get<int>(), none["other"].get<int>() - 5500);
    EXPECT_EQ(sent["system"], none["system"]);
    EXPECT_EQ(sent["history"], none["history"]);
    EXPECT_EQ(parts(sent), 20100);

    long long sum = 0;
    for (const auto& row : contextCategories(sent)) {
        sum += row["tokens"].get<long long>();
        if (row["key"] == "tools") EXPECT_EQ(row["tokens"], 5500);
        if (row["key"] == "messages") EXPECT_EQ(row["tokens"], none["tools"].get<int>() + none["history"].get<int>());
    }
    EXPECT_EQ(sum, 20100);
}

TEST(ContextLoad, ToolSchemasAreFittedWithTheOtherParts) {
    const json usage = measuredContextUsage(counted(3000, 20, 0), chat(), "You are GAIA.", 32768, 4096, "Qwen",
                                            ContextCount::Lemonade, 40000);
    EXPECT_GT(usage["tool_definitions"].get<int>(), 0);
    EXPECT_LT(usage["tool_definitions"].get<int>(), 3020);
    EXPECT_LE(usage["tool_definitions"].get<int>(), usage["tools"].get<int>());
    EXPECT_GE(usage["other"].get<int>(), 0);
    EXPECT_EQ(parts(usage), 3020);
    for (const auto& row : contextCategories(usage)) EXPECT_GE(row["tokens"].get<int>(), 0) << row;
}
