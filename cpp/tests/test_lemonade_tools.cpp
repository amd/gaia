// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <functional>

#include "../agents/gaiacpp/gaia_agent.h"
#include "../agents/gaiacpp/lemonade_tools.h"
#include "../agents/gaiacpp/tool_search.h"
#include "support/mock_llm_server.h"

using namespace gaia;

namespace {

const char* const kChat = "Gemma-4-E4B-it-GGUF";

json model(const std::string& id, const std::string& recipe, const std::string& label, double sizeGb, bool downloaded = true) {
    return {{"id", id}, {"recipe", recipe}, {"labels", json::array({label})}, {"size", sizeGb}, {"downloaded", downloaded}};
}

json loaded(const std::string& name, const std::string& type, const std::string& recipe = "llamacpp",
            const std::string& device = "gpu") {
    return {{"model_name", name}, {"type", type}, {"recipe", recipe}, {"device", device}, {"recipe_options", {{"ctx_size", 65536}}}};
}

json health(json models, json limits = {{"llm", 1}, {"transcription", 1}}) {
    return {{"status", "ok"}, {"version", "2026.51.5"}, {"max_models", limits}, {"all_models_loaded", std::move(models)}};
}

LemonadeLoadFacts whisperBesideChat() {
    return {model("Whisper-Tiny", "whispercpp", "transcription", 0.1), health(json::array({loaded(kChat, "llm")})),
            json{{"devices", {{"amd_igpu", {{"available", true}}}}}}, true, 32.0, kChat};
}

// A model server holding the chat model, and the three tools on it.
struct Rig {
    bench::MockLlmServer server;
    LemonadeClient client{LemonadeClientConfig{server.baseUrl(), kChat}};
    LemonadeHost host{[this]() -> LemonadeClient& { return client; }, [] { return std::string(kChat); },
                      [] { return std::optional<double>(64.0); }};
    ToolRegistry tools;
    int asked = 0;
    ToolConfirmResult answer = ToolConfirmResult::ALLOW_ONCE;

    Rig() {
        server.setHealth(health(json::array({loaded(kChat, "llm")})).dump());
        server.setSystemInfo(R"({"devices":{"amd_gpu":[{"available":true,"integrated":true}]}})");
        json cloud = model("fireworks.big", "cloud", "chat", 0);
        json set = model("LMX-Omni", "collection.omni", "chat", 9, false);
        set["components"] = json::array({"Whisper-Tiny"});
        server.setModelsList(json{{"data", {model(kChat, "llamacpp", "chat", 5.6), model("Other-GGUF", "llamacpp", "chat", 2),
                                            model("Whisper-Tiny", "whispercpp", "transcription", 0.1),
                                            model("Far-GGUF", "llamacpp", "chat", 9, false), cloud, set}}}.dump());
        for (auto& tool : lemonadeTools(host)) tools.registerTool(std::move(tool));
        tools.setPreCheck([this](const ToolInfo& tool, const json& args) { return lemonadePreCheck(host, tool.name, args); });
        tools.setConfirmCallback([this](const std::string&, const json&) { ++asked; return answer; });
    }
};

}  // namespace

TEST(LemonadeToolsTest, InfoListsWhatTheServerHoldsWithoutAsking) {
    Rig rig;
    const json r = rig.tools.executeTool("lemonade_models", json::object());
    EXPECT_EQ(rig.asked, 0);
    EXPECT_EQ(r["server_version"], "2026.51.5") << r.dump();
    EXPECT_EQ(r["loaded_models"], json::array({{{"name", kChat}, {"type", "llm"}, {"device", "gpu"}, {"context_tokens", 65536}}}));
    ASSERT_EQ(r["downloaded_models"].size(), 3u) << r.dump();
    EXPECT_EQ(r["downloaded_models"][2]["type"], "transcription");
    EXPECT_EQ(r["cloud_models_available"], 1);
    EXPECT_EQ(r["collections"][0]["models"], json::array({"Whisper-Tiny"})) << r.dump();
}

TEST(LemonadeToolsTest, ALoadAsksFirstAndSendsOnlyTheName) {
    Rig refusing;
    refusing.answer = ToolConfirmResult::DENY;
    refusing.tools.executeTool("lemonade_load", {{"model", "whisper-tiny"}});
    EXPECT_EQ(refusing.asked, 1);
    EXPECT_TRUE(refusing.server.receivedLoadBodies().empty());

    Rig rig;
    const json r = rig.tools.executeTool("lemonade_load", {{"model", "whisper-tiny"}});
    EXPECT_EQ(r["status"], "success") << r.dump();
    ASSERT_EQ(rig.server.receivedLoadBodies().size(), 1u);
    const json sent = json::parse(rig.server.receivedLoadBodies()[0]);
    EXPECT_EQ(sent["model_name"], "Whisper-Tiny");
    EXPECT_FALSE(sent.contains("save_options") || sent.contains("ctx_size")) << sent.dump();
    EXPECT_EQ(rig.client.model(), kChat) << "the agent must keep answering with its own model";
}

TEST(LemonadeToolsTest, AFailedLoadKeepsTheChatModelAndSaysWhatItMayHaveCost) {
    Rig rig;
    rig.server.setLoadStatus(500);
    rig.server.setLoadError(R"({"error":{"message":"llama-server failed to start"}})");
    const json r = rig.tools.executeTool("lemonade_load", {{"model", "Whisper-Tiny"}});
    EXPECT_EQ(r["status"], "error") << r.dump();
    EXPECT_NE(r.value("note", "").find("own chat model again"), std::string::npos) << r.dump();
    EXPECT_EQ(rig.client.model(), kChat);
}

TEST(LemonadeToolsTest, WhatCannotBeLoadedSafelyIsRefusedBeforeAnyoneIsAsked) {
    Rig rig;
    for (const auto& [name, why] : std::vector<std::pair<std::string, std::string>>{
             {"Other-GGUF", "it would unload " + std::string(kChat) + " (the model answering this chat)"},
             {"Far-GGUF", "not downloaded"},
             {"fireworks.big", "runs in the cloud"},
             {"LMX-Omni", "is a collection"},
             {"Nope", "no model called"},
             {kChat, "already in memory"}}) {
        const std::string r = rig.tools.executeTool("lemonade_load", {{"model", name}}).dump();
        EXPECT_NE(r.find(why), std::string::npos) << name << ": " << r;
    }
    EXPECT_EQ(rig.asked, 0);
    EXPECT_TRUE(rig.server.receivedLoadBodies().empty());
}

TEST(LemonadeToolsTest, ALoadThatCouldPushAModelOutIsRefused) {
    ASSERT_EQ(lemonadeLoadRefusal(whisperBesideChat()), "");
    const auto why = [](const std::function<void(LemonadeLoadFacts&)>& change) {
        LemonadeLoadFacts facts = whisperBesideChat();
        change(facts);
        return lemonadeLoadRefusal(facts);
    };
    EXPECT_NE(why([](auto& f) { f.freeGb = 3.0; }).find("3.0 GB is free"), std::string::npos);
    EXPECT_NE(why([](auto& f) { f.freeGb = std::nullopt; }), "");
    EXPECT_NE(why([](auto& f) { f.model.erase("size"); }), "");
    EXPECT_NE(why([](auto& f) { f.hardware = nullptr; }), "");
    EXPECT_NE(why([](auto& f) { f.thisPc = false; }), "");
    EXPECT_NE(why([](auto& f) { f.model["recipe"] = "loom"; }), "") << "a backend that takes the machine to itself";
    EXPECT_NE(why([](auto& f) { f.health["all_models_loaded"][0]["recipe"] = "halogen"; }), "");
    EXPECT_NE(why([](auto& f) { f.health["all_models_loaded"][0] = loaded("g-FLM", "llm", "flm", "npu"); }), "");
    EXPECT_NE(why([](auto& f) { f.hardware["devices"]["nvidia_gpu"] = json::array({json{{"available", true}, {"name", "RTX"}}}); }), "");
    // A second chat model fits once Lemonade keeps two, and none is pushed out where none is loaded.
    const json second = model("Other-GGUF", "llamacpp", "chat", 2);
    EXPECT_NE(why([&](auto& f) { f.model = second; }), "");
    EXPECT_EQ(why([&](auto& f) { f.model = second; f.health["max_models"]["llm"] = 2; }), "");
    EXPECT_EQ(why([&](auto& f) { f.model = second; f.health["max_models"]["llm"] = -1; }), "");
    EXPECT_EQ(why([&](auto& f) { f.model = second; f.health["all_models_loaded"] = json::array({loaded("c", "llm", "cloud", "none")}); }), "");
}

TEST(LemonadeToolsTest, ACollectionIsSavedOnceApprovedAndNeverReplacesAnEntry) {
    Rig rig;
    const json args = {{"name", "Meetings"}, {"models", json::array({"whisper-tiny", kChat, "Whisper-Tiny"})}};
    const json r = rig.tools.executeTool("lemonade_make_collection", args);
    EXPECT_EQ(rig.asked, 1);
    EXPECT_EQ(r["name"], "user.Meetings") << r.dump();
    ASSERT_EQ(rig.server.receivedRegisterBodies().size(), 1u);
    EXPECT_EQ(json::parse(rig.server.receivedRegisterBodies()[0]),
              (json{{"model_name", "user.Meetings"}, {"recipe", "collection.omni"}, {"components", json::array({"Whisper-Tiny", kChat})}}));
    for (const json& bad : {json{{"name", "Other-GGUF"}, {"models", json::array({kChat})}}, json{{"name", "a/b"}, {"models", json::array({kChat})}},
                            json{{"name", "x"}, {"models", json::array()}}, json{{"name", "x"}, {"models", json::array({"Far-GGUF"})}},
                            json{{"name", "x"}, {"models", json::array({"LMX-Omni"})}}}) {
        EXPECT_EQ(rig.tools.executeTool("lemonade_make_collection", bad)["status"], "error") << bad.dump();
    }
    EXPECT_EQ(rig.asked, 1);
    EXPECT_EQ(rig.server.receivedRegisterBodies().size(), 1u);
}

TEST(LemonadeToolsTest, AServerThatIsNotLemonadeIsSaidPlainly) {
    Rig rig;
    rig.client.setBaseUrl("http://127.0.0.1:9/v1");
    const json r = rig.tools.executeTool("lemonade_models", json::object());
    EXPECT_NE(r.dump().find("not connected to a Lemonade server"), std::string::npos) << r.dump();
}

// The three cost no prompt room: they are found with search_tools and run through call_tool.
TEST(LemonadeToolsTest, TheAgentHoldsThemBackFromThePrompt) {
    bench::MockLlmServer mock;
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = kChat;
    cfg.silentMode = true;
    GaiaAgent agent(cfg, GaiaAgent::Options{});
    for (const char* name : {"lemonade_models", "lemonade_load", "lemonade_make_collection"}) {
        const ToolInfo* tool = agent.tools().findTool(name);
        ASSERT_TRUE(tool) << name;
        EXPECT_FALSE(tool->listed) << name;
    }
    const json found = agent.toolRegistry().executeTool("search_tools", {{"query", "which AI models are loaded"}});
    EXPECT_NE(found["tools"].dump().find("lemonade_models"), std::string::npos) << found.dump();
    // Its name matches a question about models, so that turn lists it without a search.
    startingToolSet(agent.toolRegistry(), "Which AI models are downloaded on this PC?");
    EXPECT_TRUE(agent.tools().findTool("lemonade_models")->listed);
    EXPECT_FALSE(agent.tools().findTool("lemonade_load")->listed);
}
