// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// A failed call carries what the turn has already learned about failing, as in the Python agent
// (tests/unit/agents/test_task_lessons.py).

#include <gtest/gtest.h>

#include <gaia/agent.h>
#include <gaia/task_lessons.h>
#include <gaia/tool_registry.h>

#include <string>
#include <vector>

#include "support/mock_llm_server.h"

using namespace gaia;

namespace {

const json kDenied = {{"status", "error"}, {"error", "Access denied: C:\\ is not in allowed paths"}};
const json kRefused = {{"status", "error"}, {"error", "'python -c' is not allowed"}};
const json kRan = {{"status", "success"}, {"stdout", "ok"}};

json shell(const std::string& command) { return {{"command", command}}; }

}  // namespace

TEST(TaskLessons, AFirstFailureAddsNothingItsOwnResultSaysIt) {
    TaskLessons lessons;
    EXPECT_FALSE(lessons.record("run_shell_command", shell("dir C:\\"), kDenied));
}

TEST(TaskLessons, ASecondFailureCarriesEveryLessonSoFar) {
    TaskLessons lessons;
    lessons.record("run_shell_command", shell("dir C:\\"), kDenied);
    auto lines = lessons.record("run_shell_command", shell("python -c \"print(1)\""), kRefused);
    ASSERT_TRUE(lines);
    ASSERT_EQ(lines->size(), 2u);
    EXPECT_EQ((*lines)[0].rfind("run_shell_command (dir): `dir C:\\` failed: Access", 0), 0u) << (*lines)[0];
    EXPECT_NE((*lines)[1].find("python -c"), std::string::npos);
}

TEST(TaskLessons, ARepeatOfTheSameProgramIsCounted) {
    TaskLessons lessons;
    lessons.record("run_shell_command", shell("dir C:\\"), kDenied);
    auto lines = lessons.record("run_shell_command", shell("dir C:\\Users"), kDenied);
    ASSERT_TRUE(lines);
    ASSERT_EQ(lines->size(), 1u);
    EXPECT_NE((*lines)[0].find("(2x)"), std::string::npos);
    EXPECT_NE((*lines)[0].find("dir C:\\Users"), std::string::npos);
}

TEST(TaskLessons, WhatLaterWorkedForThatProgramIsKept) {
    TaskLessons lessons;
    lessons.record("run_shell_command", shell("python -c \"print(1)\""), kRefused);
    lessons.record("run_shell_command", shell("python -m pytest -q"), kRan);
    auto lines = lessons.record("run_shell_command", shell("dir C:\\"), kDenied);
    ASSERT_TRUE(lines);
    EXPECT_NE((*lines)[0].find("later worked: `python -m pytest -q`"), std::string::npos) << (*lines)[0];
}

TEST(TaskLessons, AProgramExitingNonZeroIsNotALesson) {
    TaskLessons lessons;
    lessons.record("run_shell_command", shell("pytest"), {{"status", "error"}, {"return_code", 1}});
    EXPECT_TRUE(lessons.lines().empty());
}

TEST(TaskLessons, ARateLimitIsNotALessonButADeniedCallIs) {
    TaskLessons lessons;
    lessons.record("web_search", {{"query", "x"}}, {{"error", "slow down"}, {"rate_limited", true}});
    EXPECT_TRUE(lessons.lines().empty());
    lessons.record("file_write", {{"path", "a"}}, {{"status", "denied"}, {"message", "the person declined"}});
    ASSERT_EQ(lessons.lines().size(), 1u);
    EXPECT_NE(lessons.lines()[0].find("the person declined"), std::string::npos);
}

TEST(TaskLessons, ANewTurnStartsClean) {
    TaskLessons lessons;
    lessons.record("run_shell_command", shell("dir C:\\"), kDenied);
    lessons.beginTurn();
    EXPECT_TRUE(lessons.lines().empty());
}

TEST(TaskLessons, OnlyTheNewestEightAreKept) {
    TaskLessons lessons;
    for (int i = 0; i < 10; ++i) lessons.record("t" + std::to_string(i), json::object(), kDenied);
    const auto lines = lessons.lines();
    ASSERT_EQ(lines.size(), TaskLessons::kMaxLessons);
    EXPECT_EQ(lines.front().rfind("t2:", 0), 0u) << lines.front();
}

TEST(TaskLessons, AShellLineIsCountedUnderTheProgramItRunsPastACd) {
    EXPECT_EQ(TaskLessons::streakKey("run_shell_command", shell("cd \"my dir\" && C:\\Py\\Python.EXE x.py")),
              "run_shell_command (python)");
    EXPECT_EQ(TaskLessons::streakKey("run_shell_command", shell("cd /d D:\\work; ls -la")), "run_shell_command (ls)");
    EXPECT_EQ(TaskLessons::streakKey("file_read", {{"path", "a"}}), "file_read");
    EXPECT_EQ(TaskLessons::streakKey("run_shell_command", shell("   ")), "run_shell_command");
}

TEST(TaskLessons, AttachingAddsTheLessonsAndKeepsTheResult) {
    const json out = withTaskLessons(kDenied, {"x"});
    EXPECT_EQ(out["error"], kDenied["error"]);
    EXPECT_EQ(out["task_lessons"]["lessons"], json::array({"x"}));
    EXPECT_EQ(out["task_lessons"]["note"], TaskLessons::kNote);
    EXPECT_EQ(withTaskLessons(kDenied, {}), kDenied);
}

namespace {

class LessonAgent : public Agent {
public:
    using Agent::Agent;
    void initForTest() { init(); }

protected:
    void registerTools() override {
        toolRegistry().registerTool(
            "fetch", "Always refused here.",
            [](const json& args) -> json {
                return json{{"status", "error"}, {"error", args.value("name", "") + " is not allowed"}};
            },
            {{"name", ToolParamType::STRING, true, "What to fetch"}});
    }
    std::string getSystemPrompt() const override { return "Use the tools."; }
};

std::string call(const std::string& id, const std::string& name, const json& args) {
    return json{{"choices",
                 json::array({{{"message",
                                {{"role", "assistant"},
                                 {"content", nullptr},
                                 {"tool_calls", json::array({{{"id", id},
                                                              {"type", "function"},
                                                              {"function", {{"name", name}, {"arguments", args.dump()}}}}})}}}}})}}
        .dump();
}

std::string answer(const std::string& text) {
    return json{{"choices", json::array({{{"message", {{"role", "assistant"}, {"content", text}}}}})}}.dump();
}

}  // namespace

TEST(TaskLessons, TheAgentLoopPutsTheLessonsOnTheNextFailure) {
    bench::MockLlmServer mock;
    mock.pushResponse(call("c1", "fetch", {{"name", "a"}}));
    mock.pushResponse(call("c2", "fetch", {{"name", "b"}}));
    mock.pushResponse(answer("Both were refused."));
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "Gemma-4-E4B-it-GGUF";
    cfg.maxSteps = 10;
    cfg.silentMode = true;
    cfg.streaming = false;
    cfg.llmRetries = 0;
    LessonAgent agent(cfg);
    agent.initForTest();
    agent.processQuery("Fetch a and b");
    const auto bodies = mock.receivedBodies();
    ASSERT_GE(bodies.size(), 3u);
    const auto toolResults = [](const std::string& body) {
        const json request = json::parse(body);  // held: a range over a temporary's member dangles
        std::vector<std::string> out;
        for (const auto& m : request["messages"]) {
            if (m.value("role", "") == "tool") out.push_back(m["content"].dump());
        }
        return out;
    };
    const auto results = toolResults(bodies.back());
    ASSERT_EQ(results.size(), 2u) << bodies.back();
    EXPECT_EQ(results[0].find("task_lessons"), std::string::npos) << results[0];
    EXPECT_NE(results[1].find("task_lessons"), std::string::npos) << results[1];
    EXPECT_NE(results[1].find("(2x)"), std::string::npos) << results[1];

    // The next turn starts with none.
    mock.pushResponse(call("c3", "fetch", {{"name", "c"}}));
    mock.pushResponse(answer("Refused."));
    agent.processQuery("Fetch c");
    const auto later = toolResults(mock.receivedBodies().back());
    ASSERT_FALSE(later.empty());
    EXPECT_EQ(later.back().find("task_lessons"), std::string::npos) << later.back();
}
