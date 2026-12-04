// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <atomic>
#include <chrono>

#include "../agents/gaiacpp/wait_tool.h"

using namespace gaia;

TEST(SleepTool, WaitsTheTimeAskedAndSaysWhenItFinished) {
    const ToolInfo tool = sleepTool([] { return false; });
    const auto start = std::chrono::steady_clock::now();
    const json r = tool.callback({{"seconds", 0.3}, {"reason", "rate limit"}});
    const double took = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
    EXPECT_EQ(r["status"], "success") << r.dump();
    EXPECT_GE(took, 0.3);
    EXPECT_LT(took, 2.0);
    EXPECT_GE(r["slept_seconds"].get<double>(), 0.3);
    EXPECT_EQ(r["reason"], "rate limit");
    // Local time with a UTC offset: 2026-11-28T14:05:09-08:00.
    const std::string at = r["finished_at"];
    ASSERT_EQ(at.size(), 25u) << at;
    EXPECT_EQ(at[10], 'T');
    EXPECT_EQ(at[22], ':');
}

TEST(SleepTool, AStopEndsTheWaitWithinOnePoll) {
    std::atomic<int> asked{0};
    const ToolInfo tool = sleepTool([&] { return ++asked >= 2; });
    const auto start = std::chrono::steady_clock::now();
    const json r = tool.callback({{"seconds", 120}});
    const double took = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
    EXPECT_EQ(r["status"], "cancelled") << r.dump();
    EXPECT_LT(took, 3.0) << "the wait outlived the stop";
    EXPECT_EQ(r["requested_seconds"], 120);
    EXPECT_NE(r.value("message", "").find("because a stop was requested"), std::string::npos);
}

TEST(SleepTool, ATimeOutOfRangeWaitsNothingAndSaysWhatToDo) {
    const ToolInfo tool = sleepTool([] { return false; });
    for (const json& args : {json{{"seconds", 0}}, json{{"seconds", -5}}, json{{"seconds", "soon"}}, json::object()}) {
        const json r = tool.callback(args);
        EXPECT_EQ(r["status"], "error") << args.dump();
        EXPECT_NE(r.value("error", "").find("nothing was waited"), std::string::npos) << r.dump();
    }
    const json tooLong = tool.callback({{"seconds", 301}});
    EXPECT_EQ(tooLong["status"], "error");
    EXPECT_NE(tooLong.value("error", "").find("do not chain sleep calls"), std::string::npos) << tooLong.dump();
    EXPECT_EQ(tool.policy, ToolPolicy::ALLOW);
}
