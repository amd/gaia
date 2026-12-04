// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <optional>
#include <string>

#include "../agents/gaiacpp/reasoning_tool.h"

using namespace gaia;

namespace {
struct Effort {
    std::optional<std::string> level = std::string("medium");
    ToolInfo tool() {
        return reasoningEffortTool([this] { return level; }, [this](const std::string& l) { level = l; },
                                   [] { return std::string("Some-Model"); });
    }
};
} // namespace

TEST(ReasoningEffortTool, ALevelIsSetAndThePreviousOneReported) {
    Effort e;
    const ToolInfo tool = e.tool();
    EXPECT_EQ(tool.name, "set_reasoning_effort");
    EXPECT_EQ(tool.policy, ToolPolicy::ALLOW);
    const json out = tool.callback(json{{"level", " High "}, {"reason", "a hard plan"}});
    EXPECT_EQ(out, (json{{"status", "success"}, {"previous", "medium"}, {"level", "high"}}));
    EXPECT_EQ(e.level, "high");
}

TEST(ReasoningEffortTool, AnUnknownLevelChangesNothingAndSaysWhatIsInForce) {
    Effort e;
    for (const json& args : {json{{"level", "extreme"}}, json::object(), json{{"level", 3}}}) {
        const json out = e.tool().callback(args);
        EXPECT_EQ(out.value("status", ""), "error");
        EXPECT_NE(out.value("error", "").find("unchanged (medium)"), std::string::npos) << out.dump();
    }
    EXPECT_EQ(e.level, "medium");
}

TEST(ReasoningEffortTool, AModelWithNoSuchSettingIsRefusedByName) {
    Effort e;
    e.level = std::nullopt;
    const json out = e.tool().callback(json{{"level", "low"}});
    EXPECT_EQ(out.value("status", ""), "error");
    EXPECT_NE(out.value("error", "").find("Some-Model has no reasoning-effort setting"), std::string::npos);
    EXPECT_FALSE(e.level.has_value());
}
