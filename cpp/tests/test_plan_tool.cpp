// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <filesystem>
#include <random>

#include "../agents/gaiacpp/gaia_agent.h"
#include "../agents/gaiacpp/plan_tool.h"
#include "support/mock_llm_server.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

json plan(std::vector<std::pair<std::string, std::string>> stages) {
    json items = json::array();
    for (const auto& [content, status] : stages) items.push_back({{"content", content}, {"status", status}});
    return {{"items", items}};
}

json run(const json& args) { return updatePlanTool().callback(args); }

void expectRefused(const json& args, const std::string& says) {
    const json r = run(args);
    EXPECT_EQ(r.value("status", ""), "error") << r.dump();
    EXPECT_EQ(r.value("executed", true), false) << r.dump();
    EXPECT_NE(r.value("error", "").find(says), std::string::npos) << r.dump();
}

struct Workdir {
    fs::path path;
    Workdir() {
        std::mt19937_64 rng(std::random_device{}());
        path = fs::current_path() / ("gaia-plan-test-" + std::to_string(rng()));
        fs::create_directories(path);
    }
    ~Workdir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

}  // namespace

TEST(UpdatePlanTest, AcceptsAWholeList) {
    const json r = run(plan({{"Find the sales files", "completed"},
                             {"  Add up each region  ", "in_progress"},
                             {"Write the summary", "pending"}}));
    EXPECT_EQ(r, (json{{"status", "success"}, {"message", "The user sees the plan."}}));
    EXPECT_EQ(run(plan({{"Check the build", "pending"}}))["status"], "success");
    EXPECT_EQ(run(plan({{"Done", "completed"}, {"Also done", "completed"}}))["status"], "success")
        << "a finished plan has no stage in progress";
    EXPECT_EQ(run(plan({{std::string(120, 'a'), "pending"}}))["status"], "success");
    std::string wide;
    for (int i = 0; i < 120; ++i) wide += "\xC3\xA9";  // é: two bytes, one character
    EXPECT_EQ(run(plan({{wide, "pending"}}))["status"], "success");
}

TEST(UpdatePlanTest, RefusesABadList) {
    expectRefused(plan({}), "items needs 1 to 8 stages, got 0");
    std::vector<std::pair<std::string, std::string>> nine(9, {"A stage", "pending"});
    expectRefused(plan(nine), "items needs 1 to 8 stages, got 9");
    expectRefused(plan({{"Find the files", "pending"}, {"   ", "pending"}}), "stage 2 has empty content");
    expectRefused(plan({{"Find the files", "done"}}), "stage 1 status must be pending, in_progress or completed, got \"done\"");
    expectRefused(plan({{"Find the files", "in_progress"}, {"Add them up", "in_progress"}}),
                  "at most one stage can be in_progress, got 2");
    expectRefused(plan({{std::string(121, 'a'), "pending"}}), "stage 1 is 121 characters, more than 120");
    expectRefused(json::object(), "items must be a list of stages, got none");
    expectRefused(json{{"items", "[{\"content\": \"x\"}]"}}, "items must be a list of stages, got \"[");
    expectRefused(json{{"items", json::array({"Find the files"})}}, "stage 1 must be {\"content\": \"<short line>\", \"status\": \"pending\"}, got \"Find the files\"");
    expectRefused(json{{"items", json::array({{{"status", "pending"}}})}}, "stage 1 must be {\"content\": \"<short line>\", \"status\": \"pending\"}, got {\"status\":\"pending\"}");
    expectRefused(json{{"items", json::array({{{"content", "Find the files"}}})}}, "stage 1 status must be");
}

TEST(UpdatePlanTest, IsAlwaysOfferedWithoutApproval) {
    Workdir w;
    bench::MockLlmServer mock;
    GaiaAgent::Options o;
    o.skills = false;
    o.webTools = false;
    o.workspaceRoots = {w.path.u8string()};
    o.memoryPath = ":memory:";
    AgentConfig c;
    c.baseUrl = mock.baseUrl();
    c.modelId = "Gemma-4-E4B-it-GGUF";
    c.silentMode = true;
    c.streaming = false;
    GaiaAgent agent(c, o);

    const ToolInfo* info = agent.tools().findTool("update_plan");
    ASSERT_NE(info, nullptr);
    EXPECT_EQ(info->policy, ToolPolicy::ALLOW);
    EXPECT_FALSE(info->needsConfirm);
    EXPECT_TRUE(agent.tools().isEnabled("update_plan"));

    json fn;
    for (const auto& entry : agent.tools().buildOpenAiToolSchemas()) {
        if (entry["function"].value("name", "") == "update_plan") fn = entry["function"];
    }
    ASSERT_TRUE(fn.is_object()) << "update_plan is missing from the tools sent to the model";
    EXPECT_EQ(fn["parameters"]["required"], json::array({"items"}));
    const json& items = fn["parameters"]["properties"]["items"];
    EXPECT_EQ(items["type"], "array");
    EXPECT_EQ(items["items"]["required"], json::array({"content", "status"}));
    EXPECT_EQ(items["items"]["properties"]["status"]["enum"], json::array({"pending", "in_progress", "completed"}));

    const json r = agent.toolRegistry().executeTool("update_plan", plan({{"Find the files", "in_progress"}}));
    EXPECT_EQ(r.value("status", ""), "success") << r.dump();

    // Native tool calls carry no reply format, so the rule ends the static prompt (only the
    // per-session Environment tail follows it), once, with an example list.
    const std::string prompt = agent.systemPrompt();
    const size_t rule = prompt.find("**STAGES (required):** When answering will take three or more tool calls");
    ASSERT_NE(rule, std::string::npos);
    EXPECT_EQ(prompt.find("==== RESPONSE FORMAT ===="), std::string::npos);
    EXPECT_NE(prompt.find(R"(items: [{"content": "Find the current price", "status": "in_progress"})", rule), std::string::npos);
    const size_t env = prompt.find("\n## Environment\n", rule);
    ASSERT_NE(env, std::string::npos) << "the per-session Environment tail should follow the rule";
    EXPECT_EQ(prompt.find("\n## ", rule), env) << "no other section should sit between the rule and Environment";
    EXPECT_EQ(prompt.find("\n## ", env + 1), std::string::npos) << "no section should follow Environment";
    EXPECT_EQ(prompt.find("**STAGES (required):**", rule + 1), std::string::npos) << "the rule is in the prompt twice";
}

TEST(UpdatePlanTest, RuleSitsInTheReplyFormatWhenToolsAreWrittenAsText) {
    // Measured on a cloud model that takes tools as text: placed here the rule was followed 5 of 5
    // times; in the middle of the prompt, 1 of 3.
    Workdir w;
    bench::MockLlmServer mock;
    GaiaAgent::Options o;
    o.skills = false;
    o.webTools = false;
    o.workspaceRoots = {w.path.u8string()};
    o.memoryPath = ":memory:";
    AgentConfig c;
    c.baseUrl = mock.baseUrl();
    c.modelId = "Gemma-4-E4B-it-GGUF";
    c.nativeToolCalls = NativeToolCalls::Never;
    c.silentMode = true;
    c.streaming = false;
    GaiaAgent agent(c, o);

    const std::string prompt = agent.systemPrompt();
    const size_t format = prompt.find("==== RESPONSE FORMAT ====");
    const size_t rule = prompt.find("**STAGES (required):**");
    ASSERT_NE(format, std::string::npos);
    ASSERT_NE(rule, std::string::npos);
    EXPECT_LT(format, rule);
    EXPECT_LT(rule, prompt.find("{\"thought\"", format)) << "the rule should come before how to call a tool";
    EXPECT_EQ(prompt.find("**STAGES (required):**", rule + 1), std::string::npos) << "the rule is in the prompt twice";
}

TEST(UpdatePlanTest, StaysOnForACompactModelAndWithFullAccess) {
    Workdir w;
    bench::MockLlmServer mock;
    mock.pushResponse(json{{"choices", json::array({{{"message", {{"role", "assistant"}, {"content", "Hi."}}}}})}}.dump());
    GaiaAgent::Options o;
    o.skills = false;
    o.webTools = false;
    o.fullAccess = true;
    o.memoryPath = ":memory:";
    AgentConfig c;
    c.baseUrl = mock.baseUrl();
    c.modelId = "Gemma-4-E4B-it-GGUF";
    c.silentMode = true;
    c.streaming = false;
    c.nativeToolCalls = NativeToolCalls::Always;
    ASSERT_TRUE(c.compactFeatures());
    GaiaAgent agent(c, o);
    agent.processQuery("hello");
    const json body = json::parse(mock.receivedBodies().back());
    bool sent = false;
    for (const auto& t : body["tools"]) sent = sent || t["function"].value("name", "") == "update_plan";
    EXPECT_TRUE(sent) << "update_plan must reach a compact model too";
}

TEST(UpdatePlanTest, GaiaAgentRunsStageGateAndSeedsPlanOnMultiStepPrompt) {
    Workdir w;
    bench::MockLlmServer mock;
    mock.passStageGateToQueue(true);
    mock.pushResponse(
        R"({"id":"gate-1","object":"chat.completion","choices":[{"index":0,"message":{"role":"assistant",)"
        R"("content":"{\"stages\":[\"Look up the files\",\"Summarize what changed\"]}"},"finish_reason":"stop"}]})");
    mock.pushResponse(
        json{{"choices", json::array({{{"message", {{"role", "assistant"}, {"content", "Summary ready."}}}}})}}.dump());

    GaiaAgent::Options o;
    o.skills = false;
    o.webTools = false;
    o.workspaceRoots = {w.path.u8string()};
    o.memoryPath = ":memory:";
    AgentConfig c;
    c.baseUrl = mock.baseUrl();
    c.modelId = "Gemma-4-E4B-it-GGUF";
    c.silentMode = true;
    c.streaming = false;
    GaiaAgent agent(c, o);

    const json res = agent.processQuery("Look up all the source files in this workspace and summarize what changed.");
    EXPECT_EQ(res.value("status", ""), "success") << res.dump();
    ASSERT_EQ(mock.receivedBodies().size(), 2u);
    const json gateBody = json::parse(mock.receivedBodies()[0]);
    EXPECT_EQ(gateBody["response_format"], (json{{"type", "json_object"}}));

    const json mainBody = json::parse(mock.receivedBodies()[1]);
    json seededPlan;
    for (const auto& m : mainBody["messages"]) {
        if (m.value("role", "") == "assistant" && m.contains("tool_calls")) {
            for (const auto& tc : m["tool_calls"]) {
                if (tc["function"].value("name", "") == "update_plan") {
                    seededPlan = json::parse(tc["function"]["arguments"].get<std::string>());
                }
            }
        }
    }
    ASSERT_TRUE(seededPlan.is_object()) << "GaiaAgent should have seeded update_plan from stage gate";
    ASSERT_EQ(seededPlan["items"].size(), 2u);
    EXPECT_EQ(seededPlan["items"][0]["content"], "Look up the files");
    EXPECT_EQ(seededPlan["items"][1]["content"], "Summarize what changed");
}
