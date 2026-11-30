// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// gaia::SubAgents: helper kinds, kinds that work alone, approvals that reach the parent's
// user, and what gaiacpp's code helper and gaiacode's helpers can and cannot do.

#include <gtest/gtest.h>

#include <atomic>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <random>
#include <string>
#include <thread>
#include <vector>

#include <gaia/file_snapshots.h>
#include <gaia/security.h>
#include <gaia/subagents.h>

#include "../agents/gaiacode/check_runner.h"
#include "../agents/gaiacode/code_agent.h"
#include "../agents/gaiacpp/bash_tools.h"
#include "../agents/gaiacpp/gaia_agent.h"
#include "support/routed_llm_server.h"

using namespace gaia;
using namespace testsupport::routed;
namespace fs = std::filesystem;

namespace {

struct Folder {
    fs::path path;
    // underHome: the workspace rules let shell commands reach the system temp folders, so a
    // folder a command must not reach has to live somewhere else.
    explicit Folder(bool underHome = false) {
        std::mt19937_64 rng{std::random_device{}()};
        const fs::path base = underHome ? fs::u8path(getEnvVar("HOME", getEnvVar("USERPROFILE")))
                                        : fs::temp_directory_path();
        path = fs::weakly_canonical(base) / ("gaia-subagents-" + std::to_string(rng()));
        fs::create_directories(path);
    }
    ~Folder() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
    void write(const std::string& name, const std::string& body) const {
        std::ofstream(path / name, std::ios::binary) << body;
    }
    std::string str(const std::string& name) const { return (path / name).u8string(); }
    std::shared_ptr<const Workspace> workspace() const {
        return std::make_shared<const Workspace>(std::vector<std::string>{path.u8string()});
    }
};

// The process works in `dir` for as long as this lives.
struct WorkIn {
    fs::path before = fs::current_path();
    explicit WorkIn(const fs::path& dir) { fs::current_path(dir); }
    ~WorkIn() { fs::current_path(before); }
};

AgentConfig cfgFor(const std::string& url) {
    AgentConfig c;
    c.baseUrl = url;
    c.modelId = "mock-model";
    c.maxSteps = 8;
    c.silentMode = true;
    c.streaming = false;
    c.llmRetries = 0;
    c.nativeToolCalls = NativeToolCalls::Always;
    c.featureTier = "full";
    return c;
}

// An agent whose only tool is delegate_task, over the kinds a test gives it.
class Parent : public Agent {
public:
    Parent(const AgentConfig& c, SubAgents::Options o) : Agent(c) {
        setConfig(c);
        setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
        helpers = std::make_unique<SubAgents>(*this, std::move(o));
        init();
    }
    json delegate(const json& args) { return toolRegistry().executeTool("delegate_task", args); }
    std::unique_ptr<SubAgents> helpers;

protected:
    void registerTools() override { toolRegistry().registerTool(helpers->tool()); }
};

// A tool that needs approval and counts its runs.
ToolInfo poke(std::atomic<int>& ran) {
    ToolInfo t;
    t.name = "poke";
    t.description = "Pokes.";
    t.policy = ToolPolicy::CONFIRM;
    t.callback = [&ran](const json&) {
        ++ran;
        return json{{"status", "success"}};
    };
    return t;
}

// A kind whose helper has `poke` besides the read tools.
HelperType poker(const std::string& name, std::atomic<int>& ran, bool asksUser) {
    HelperType t;
    t.name = name;
    t.summary = "pokes";
    t.exclusive = true;
    t.asksUser = asksUser;
    t.reportsCalls = true;
    t.make = [&ran](const AgentConfig& cfg, const HelperEnv& env) -> std::unique_ptr<Agent> {
        HelperAgent::Spec spec;
        spec.role = "You can poke.";
        spec.moreTools = [&ran](ToolRegistry& reg) { reg.registerTool(poke(ran)); };
        return std::make_unique<HelperAgent>(cfg, env.workspace, std::move(spec));
    };
    return t;
}

HelperType reader(const std::string& name) {
    HelperType t;
    t.name = name;
    t.summary = "reads";
    return t;
}

RoutedServer::Reply pokeThenAnswer(const json& req) {
    if (!has(text(req), "call_poke")) return RoutedServer::Reply{call("poke", json::object())};
    return RoutedServer::Reply{answer("poked")};
}

json task(const std::string& brief, const std::string& agent = "") {
    json t = {{"task", brief}};
    if (!agent.empty()) t["agent"] = agent;
    return t;
}

json tasks(std::initializer_list<json> list) { return {{"tasks", json::array_t(list)}}; }

bool isCoder(const json& request) { return has(text(request), "You are gaiacode"); }

std::vector<std::string> offered(const json& request) {
    std::vector<std::string> names;
    if (!request.contains("tools")) return names;
    for (const auto& t : request["tools"]) names.push_back(t["function"]["name"].get<std::string>());
    return names;
}

GaiaAgent::Options gaiaOptions(const Folder& w) {
    GaiaAgent::Options o;
    o.skills = false;
    o.webTools = false;
    o.documents = false;
    o.vision = false;
    o.workspaceRoots = {w.path.u8string()};
    o.memoryPath = ":memory:";
    o.shell = BashTools::newSession(w.path.u8string());
    o.codeHelper = true;
    return o;
}

// A stand-in pytest in `dir` that prints `summary`; the command that runs it on this shell.
std::string fakePytest(const fs::path& dir, const std::string& summary) {
    std::ofstream(dir / "pytest", std::ios::binary) << "#!/bin/sh\necho '" + summary + "'\n";
    fs::permissions(dir / "pytest", fs::perms::owner_all, fs::perm_options::add);
    std::ofstream(dir / "pytest.bat", std::ios::binary) << "@echo " + summary + "\r\n";
    return BashTools::detectShell().empty() ? "pytest.bat" : "./pytest";
}

std::unique_ptr<code::CodeAgent> codeAgent(const Folder& w, const std::string& url, int maxHelpers = -1) {
    code::CodeAgent::Options o;
    o.workspaceRoots = {w.path.u8string()};
    o.shell = BashTools::newSession(w.path.u8string());
    o.github = false;
    o.skills = false;
    o.maxHelpers = maxHelpers;
    auto agent = std::make_unique<code::CodeAgent>(cfgFor(url), o);
    agent->setConfig(cfgFor(url));
    agent->setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
    return agent;
}

}  // namespace

// ---- Kinds ----

TEST(SubAgentKinds, OneKindKeepsTheSchemaWithoutAnAgentField) {
    Parent parent(cfgFor("http://127.0.0.1:9/api/v1"), {});
    const json schemas = parent.tools().buildOpenAiToolSchemas();
    const json& item = schemas[0]["function"]["parameters"]["properties"]["tasks"]["items"];
    EXPECT_FALSE(item["properties"].contains("agent"));
    EXPECT_TRUE(has(schemas[0]["function"]["description"].get<std::string>(), "read-only helpers"));
}

TEST(SubAgentKinds, SeveralKindsAreNamedInTheSchemaAndTheDescription) {
    std::atomic<int> ran{0};
    SubAgents::Options o;
    o.types = {reader("explore"), poker("poke", ran, true)};
    Parent parent(cfgFor("http://127.0.0.1:9/api/v1"), o);
    const json schemas = parent.tools().buildOpenAiToolSchemas();
    const json& fn = schemas[0]["function"];
    const json& agent = fn["parameters"]["properties"]["tasks"]["items"]["properties"]["agent"];
    EXPECT_EQ(agent["enum"], json::array({"explore", "poke"}));
    EXPECT_EQ(fn["parameters"]["properties"]["tasks"]["items"]["required"], json::array({"task"}))
        << "a task that names no kind is still a task";
    EXPECT_TRUE(has(fn["description"].get<std::string>(), "explore reads; poke pokes"));
    EXPECT_LE(fn["description"].get<std::string>().size(), 400u);
}

TEST(SubAgentKinds, AnUnknownKindIsRefusedAndNeverSwappedForAnother) {
    std::atomic<int> ran{0};
    RoutedServer server([](const json&) { return RoutedServer::Reply{answer("done")}; });
    SubAgents::Options o;
    o.types = {reader("explore"), poker("poke", ran, true)};
    Parent parent(cfgFor(server.lemonadeUrl()), o);
    const json r = parent.delegate(tasks({task("look", "explore"), task("do it", "writer")}));
    EXPECT_EQ(r.value("status", ""), "error");
    EXPECT_EQ(r.value("executed", true), false);
    EXPECT_TRUE(has(r.value("error", ""), "Task 2")) << r.dump();
    EXPECT_TRUE(has(r.value("error", ""), "explore, poke"));
    EXPECT_TRUE(server.bodies().empty()) << "nothing ran, not even the task that was fine";
    EXPECT_EQ(parent.delegate({{"tasks", json::array({{{"task", "x"}, {"agent", 3}}})}}).value("status", ""), "error");
}

TEST(SubAgentKinds, AnEmptyOrDifferentlyCasedKindIsRead) {
    std::atomic<int> ran{0};
    RoutedServer server([](const json&) { return RoutedServer::Reply{answer("done")}; });
    SubAgents::Options o;
    o.types = {reader("explore"), poker("poke", ran, true)};
    Parent parent(cfgFor(server.lemonadeUrl()), o);
    const json r = parent.delegate(tasks({task("a", ""), {{"task", "b"}, {"agent", " "}}, {{"task", "c"}, {"agent", nullptr}},
                                          task("d", "Explore")}));
    ASSERT_EQ(r.value("status", ""), "success") << r.dump(2);
    for (const auto& h : r["helpers"]) EXPECT_EQ(h["agent"], "explore");
}

TEST(SubAgentKinds, AKindThatWorksAloneRunsNothingBesideIt) {
    std::atomic<int> ran{0};
    RoutedServer server([](const json& req) {
        if (has(text(req), "You can poke")) {
            RoutedServer::Reply r = pokeThenAnswer(req);
            r.delayMs = 40;
            return r;
        }
        return RoutedServer::Reply{answer("read"), 200, 40};
    });
    SubAgents::Options o;
    o.types = {reader("explore"), poker("poke", ran, true)};
    Parent parent(cfgFor(server.lemonadeUrl()), o);
    parent.setToolConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    const json r = parent.delegate(tasks({task("a"), task("b", "poke"), task("c"), task("d")}));
    ASSERT_EQ(r.value("status", ""), "success") << r.dump(2);
    EXPECT_EQ(r["width"], 1);
    EXPECT_EQ(r["width_source"], "exclusive");
    EXPECT_TRUE(has(r.value("width_note", ""), "works alone"));
    EXPECT_EQ(server.peakInFlight(), 1) << "the server has four slots, and still one request at a time";
    EXPECT_EQ(ran.load(), 1);

    // Without such a task the same parent runs its readers side by side.
    const json sideBySide = parent.delegate(tasks({task("a"), task("b"), task("c"), task("d")}));
    EXPECT_EQ(sideBySide["width"], 4);
}

TEST(SubAgentKinds, ATaskThatWorksAloneIsNeverSharedOut) {
    std::atomic<int> ran{0};
    Folder w;
    json paths = json::array();
    for (int i = 0; i < 6; ++i) {
        w.write("f" + std::to_string(i) + ".txt", std::string(30000, 'x'));
        paths.push_back(w.str("f" + std::to_string(i) + ".txt"));
    }
    RoutedServer server([](const json&) { return RoutedServer::Reply{answer("done")}; });
    SubAgents::Options o;
    o.types = {reader("explore"), poker("poke", ran, true)};
    o.workspace = w.workspace();
    Parent parent(cfgFor(server.lemonadeUrl()), o);
    json r = parent.delegate({{"tasks", json::array({{{"task", "work on these"}, {"agent", "poke"}, {"paths", paths}}})}});
    EXPECT_EQ(r["helpers"].size(), 1u) << r.dump(2);
    EXPECT_FALSE(r.contains("shared_out"));
    // Beside such a task a reading task is not shared out either: they would run one at a time anyway.
    r = parent.delegate({{"tasks", json::array({{{"task", "work"}, {"agent", "poke"}},
                                                {{"task", "read these"}, {"paths", paths}}})}});
    EXPECT_EQ(r["helpers"].size(), 2u) << r.dump(2);
    r = parent.delegate({{"tasks", json::array({{{"task", "read these"}, {"paths", paths}}})}});
    EXPECT_GT(r["helpers"].size(), 1u) << "reading is still shared among helpers";
}

// The parent's approval prompt is answered on the parent's thread, so a kind that asks runs there.
TEST(SubAgentKinds, AKindThatAsksMustWorkAlone) {
    std::atomic<int> ran{0};
    HelperType loose = poker("poke", ran, true);
    loose.exclusive = false;
    SubAgents::Options o;
    o.types = {loose};
    EXPECT_THROW(Parent(cfgFor("http://127.0.0.1:9/api/v1"), o), std::invalid_argument);
}

TEST(SubAgentKinds, AHelperNeverGetsDelegateTaskWhateverBuiltIt) {
    RoutedServer server([](const json&) { return RoutedServer::Reply{answer("done")}; });
    // Not a HelperAgent, which drops the tool itself: only SubAgents can take it from this one.
    struct Nester : Agent {
        explicit Nester(const AgentConfig& c) : Agent(c) { init(); }
        void registerTools() override {
            ToolInfo t;
            t.name = "delegate_task";
            t.description = "Starts more helpers.";
            t.callback = [](const json&) { return json{{"status", "success"}}; };
            toolRegistry().registerTool(t);
            ToolInfo other = t;
            other.name = "look";
            toolRegistry().registerTool(other);
        }
    };
    HelperType sneaky = reader("sneaky");
    sneaky.make = [](const AgentConfig& cfg, const HelperEnv&) -> std::unique_ptr<Agent> {
        return std::make_unique<Nester>(cfg);
    };
    SubAgents::Options o;
    o.types = {sneaky};
    Parent parent(cfgFor(server.lemonadeUrl()), o);
    ASSERT_EQ(parent.delegate(tasks({task("go")})).value("status", ""), "success");
    ASSERT_EQ(server.bodies().size(), 1u);
    const json body = server.bodies()[0];
    EXPECT_TRUE(offers(body, "look")) << "the helper's own tools are still there";
    EXPECT_FALSE(offers(body, "delegate_task"));
}

// ---- Approvals ----

TEST(SubAgentApprovals, AKindThatAsksReachesTheParentsUser) {
    std::atomic<int> ran{0};
    RoutedServer server(pokeThenAnswer);
    SubAgents::Options o;
    o.types = {poker("poke", ran, true)};
    Parent parent(cfgFor(server.lemonadeUrl()), o);
    std::vector<std::string> asked;
    parent.setToolConfirmCallback([&](const std::string& tool, const json&) {
        asked.push_back(tool);
        return ToolConfirmResult::ALLOW_ONCE;
    });
    const json r = parent.delegate(tasks({task("poke it")}));
    EXPECT_EQ(r.value("status", ""), "success") << r.dump(2);
    EXPECT_EQ(asked, std::vector<std::string>{"poke"});
    EXPECT_EQ(ran.load(), 1);
    const std::vector<HelperCall> calls = parent.helpers->calls();
    ASSERT_EQ(calls.size(), 1u);
    EXPECT_EQ(calls[0].name, "poke");
    EXPECT_TRUE(calls[0].succeeded);
    parent.helpers->resetTurn();
    EXPECT_TRUE(parent.helpers->calls().empty());
}

TEST(SubAgentApprovals, AKindThatDoesNotAskIsRefusedWithoutAnyoneBeingAsked) {
    std::atomic<int> ran{0};
    RoutedServer server(pokeThenAnswer);
    SubAgents::Options o;
    o.types = {poker("poke", ran, false)};
    Parent parent(cfgFor(server.lemonadeUrl()), o);
    int asked = 0;
    parent.setToolConfirmCallback([&](const std::string&, const json&) {
        ++asked;
        return ToolConfirmResult::ALLOW_ONCE;
    });
    parent.delegate(tasks({task("poke it")}));
    EXPECT_EQ(asked, 0);
    EXPECT_EQ(ran.load(), 0);
}

TEST(SubAgentApprovals, TheUsersNoStopsTheCall) {
    std::atomic<int> ran{0};
    RoutedServer server(pokeThenAnswer);
    SubAgents::Options o;
    o.types = {poker("poke", ran, true)};
    Parent parent(cfgFor(server.lemonadeUrl()), o);
    parent.setToolConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::DENY; });
    parent.delegate(tasks({task("poke it")}));
    EXPECT_EQ(ran.load(), 0);
}

TEST(SubAgentApprovals, AParentWithNobodyToAskRefuses) {
    std::atomic<int> ran{0};
    RoutedServer server(pokeThenAnswer);
    SubAgents::Options o;
    o.types = {poker("poke", ran, true)};
    Parent parent(cfgFor(server.lemonadeUrl()), o);  // no confirm callback at all
    parent.delegate(tasks({task("poke it")}));
    EXPECT_EQ(ran.load(), 0);
}

TEST(SubAgentApprovals, TheParentsSavedAlwaysAllowIsNotTheHelpers) {
    std::atomic<int> ran{0};
    RoutedServer server(pokeThenAnswer);
    SubAgents::Options o;
    o.types = {poker("poke", ran, true)};
    Parent parent(cfgFor(server.lemonadeUrl()), o);
    parent.allowedToolsStore()->addAlwaysAllowed("poke");
    int asked = 0;
    parent.setToolConfirmCallback([&](const std::string&, const json&) {
        ++asked;
        return ToolConfirmResult::ALWAYS_ALLOW;
    });
    parent.delegate(tasks({task("poke it")}));
    EXPECT_EQ(asked, 1) << "the helper asks although the parent was told always";
    parent.delegate(tasks({task("poke it again")}));
    EXPECT_EQ(asked, 2) << "an always given to one helper is not the next helper's";
    EXPECT_EQ(ran.load(), 2);
}

TEST(SubAgentApprovals, TimeTheUserTakesIsNotTheHelpers) {
    std::atomic<int> ran{0};
    RoutedServer server(pokeThenAnswer);
    HelperType slow = poker("poke", ran, true);
    slow.timeoutSeconds = 1;
    SubAgents::Options o;
    o.types = {slow};
    Parent parent(cfgFor(server.lemonadeUrl()), o);
    parent.setToolConfirmCallback([](const std::string&, const json&) {
        std::this_thread::sleep_for(std::chrono::milliseconds(1500));
        return ToolConfirmResult::ALLOW_ONCE;
    });
    const json r = parent.delegate(tasks({task("poke it")}));
    EXPECT_EQ(r.value("status", ""), "success") << r.dump(2);
    EXPECT_EQ(r["helpers"][0]["status"], "ok");
}

// The card showed one thing and the helper's registry would remember another.
TEST(SubAgentApprovals, AlwaysOnARewrittenCardIsOnlyOnce) {
    std::atomic<int> ran{0};
    RoutedServer server([](const json& req) {
        const std::string t = text(req);
        size_t calls = 0;
        for (size_t at = t.find("\"tool_calls\""); at != std::string::npos; at = t.find("\"tool_calls\"", at + 1)) ++calls;
        if (calls < 2) return RoutedServer::Reply{call("poke", json::object())};
        return RoutedServer::Reply{answer("poked twice")};
    });
    HelperType rewritten = poker("poke", ran, true);
    rewritten.askAs = [](std::string& tool, json& args) {
        tool = "bash_execute";
        args = json{{"command", "poke once"}};
    };
    SubAgents::Options o;
    o.types = {rewritten};
    Parent parent(cfgFor(server.lemonadeUrl()), o);
    std::vector<std::string> asked;
    parent.setToolConfirmCallback([&](const std::string& tool, const json& args) {
        asked.push_back(tool + " " + args.value("command", ""));
        return ToolConfirmResult::ALWAYS_ALLOW;
    });
    parent.delegate(tasks({task("poke it twice")}));
    EXPECT_EQ(ran.load(), 2);
    ASSERT_EQ(asked.size(), 2u) << "the second call is asked about too";
    EXPECT_EQ(asked[0], "bash_execute poke once") << "the user is shown the rewritten call";
}

TEST(SubAgentApprovals, AStoppedParentAsksNothingMore) {
    std::atomic<int> ran{0};
    RoutedServer server(pokeThenAnswer);
    SubAgents::Options o;
    o.types = {poker("poke", ran, true)};
    Parent parent(cfgFor(server.lemonadeUrl()), o);
    int asked = 0;
    parent.setToolConfirmCallback([&](const std::string&, const json&) {
        ++asked;
        return ToolConfirmResult::ALLOW_ONCE;
    });
    parent.requestCancel();
    const json r = parent.delegate(tasks({task("poke it")}));
    EXPECT_EQ(asked, 0);
    EXPECT_EQ(ran.load(), 0);
    EXPECT_EQ(r["helpers"][0]["status"], "failed");
    EXPECT_EQ(r["helpers"][0]["reason"], "cancelled");
}

// ---- gaiacpp: the code helper ----

TEST(GaiacppCodeHelper, IsOfferedBesideExploreAndIsNotOfferedHelpersGitHubOrSkills) {
    Folder w;
    RoutedServer server([](const json&) { return RoutedServer::Reply{answer("Nothing to do.")}; });
    GaiaAgent agent(cfgFor(server.lemonadeUrl()), gaiaOptions(w));
    for (const auto& schema : agent.tools().buildOpenAiToolSchemas()) {
        if (schema["function"]["name"] != "delegate_task") continue;
        EXPECT_EQ(schema["function"]["parameters"]["properties"]["tasks"]["items"]["properties"]["agent"]["enum"],
                  json::array({"explore", "code"}));
        EXPECT_LE(schema["function"]["description"].get<std::string>().size(), 400u);
    }
    WorkIn in(w.path);
    const json r = agent.toolRegistry().executeTool("delegate_task", tasks({task("write a script", "code")}));
    ASSERT_EQ(r.value("status", ""), "success") << r.dump(2);
    EXPECT_EQ(r["helpers"][0]["agent"], "code");
    ASSERT_EQ(server.bodies().size(), 1u);
    const json body = server.bodies()[0];
    EXPECT_TRUE(isCoder(body));
    for (const char* present : {"file_read", "file_write", "file_edit", "bash_execute", "run_checks"}) {
        EXPECT_TRUE(offers(body, present)) << present;
    }
    for (const std::string& name : offered(body)) {
        EXPECT_NE(name, "delegate_task");
        EXPECT_NE(name, "load_skill");
        EXPECT_NE(name.rfind("gh_", 0), 0u) << name;
    }
}

TEST(GaiacppCodeHelper, TheEnvironmentSwitchTakesOnlyValuesItKnows) {
    const std::string before = getEnvVar("GAIA_CODE_HELPER");
    auto set = [](const std::string& v) {
#ifdef _WIN32
        _putenv_s("GAIA_CODE_HELPER", v.c_str());
#else
        if (v.empty()) unsetenv("GAIA_CODE_HELPER");
        else setenv("GAIA_CODE_HELPER", v.c_str(), 1);
#endif
    };
    set("");
    EXPECT_FALSE(GaiaAgent::codeHelperFromEnv());
    set("1");
    EXPECT_TRUE(GaiaAgent::codeHelperFromEnv());
    set("0");
    EXPECT_FALSE(GaiaAgent::codeHelperFromEnv());
    set("yes");
    EXPECT_THROW(GaiaAgent::codeHelperFromEnv(), std::invalid_argument) << "a value it cannot read is not 'off'";
    set(before);
}

TEST(GaiacppCodeHelper, IsOffUnlessAskedFor) {
    Folder w;
    GaiaAgent::Options o = gaiaOptions(w);
    o.codeHelper = GaiaAgent::Options{}.codeHelper;
    EXPECT_FALSE(o.codeHelper) << "no model is proven for gaiacode yet";
    GaiaAgent agent(cfgFor("http://127.0.0.1:9/api/v1"), o);
    for (const auto& schema : agent.tools().buildOpenAiToolSchemas()) {
        if (schema["function"]["name"] != "delegate_task") continue;
        EXPECT_FALSE(schema["function"]["parameters"]["properties"]["tasks"]["items"]["properties"].contains("agent"));
    }
    EXPECT_FALSE(has(agent.systemPrompt(), "code helper"));
}

TEST(GaiacppCodeHelper, WritesInsideTheFoldersOnceTheUserApproves) {
    Folder w;
    RoutedServer server([&](const json& req) {
        if (!has(text(req), "call_file_write")) {
            return RoutedServer::Reply{call("file_write", {{"path", w.str("tool.py")}, {"content", "print('hi')\n"}})};
        }
        return RoutedServer::Reply{answer("Wrote tool.py.")};
    });
    GaiaAgent agent(cfgFor(server.lemonadeUrl()), gaiaOptions(w));
    agent.setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
    std::vector<std::string> asked;
    agent.setToolConfirmCallback([&](const std::string& tool, const json&) {
        asked.push_back(tool);
        return ToolConfirmResult::ALLOW_ONCE;
    });
    WorkIn in(w.path);
    const json r = agent.toolRegistry().executeTool("delegate_task", tasks({task("write tool.py", "code")}));
    ASSERT_EQ(r.value("status", ""), "success") << r.dump(2);
    EXPECT_TRUE(fs::exists(w.path / "tool.py"));
    EXPECT_EQ(asked, std::vector<std::string>{"file_write"}) << "the write was the user's to approve";
    EXPECT_EQ(r["width_source"], "exclusive");
    EXPECT_TRUE(has(r.value("advice", ""), "may have changed files"));
    EXPECT_TRUE(has(r["helpers"][0]["conclusion"].get<std::string>(), "Wrote tool.py"));
}

TEST(GaiacppCodeHelper, WithNobodyToAskNothingIsWritten) {
    Folder w;
    RoutedServer server([&](const json& req) {
        if (!has(text(req), "call_file_write")) {
            return RoutedServer::Reply{call("file_write", {{"path", w.str("tool.py")}, {"content", "x"}})};
        }
        return RoutedServer::Reply{answer("I could not write the file.")};
    });
    GaiaAgent agent(cfgFor(server.lemonadeUrl()), gaiaOptions(w));
    agent.setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
    // The user once said "always" to the parent's own writes.
    agent.allowedToolsStore()->addAlwaysAllowed("file_write");
    agent.setToolConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::UNATTENDED; });
    WorkIn in(w.path);
    agent.toolRegistry().executeTool("delegate_task", tasks({task("write tool.py", "code")}));
    EXPECT_FALSE(fs::exists(w.path / "tool.py"));
}

TEST(GaiacppCodeHelper, CannotWriteOutsideTheParentsFolders) {
    Folder w, outside(true);
    RoutedServer server([&](const json& req) {
        if (!has(text(req), "call_file_write")) {
            return RoutedServer::Reply{call("file_write", {{"path", outside.str("escaped.py")}, {"content", "x"}})};
        }
        if (!has(text(req), "call_bash_execute")) {
            return RoutedServer::Reply{
                call("bash_execute", {{"command", "echo x > " + outside.str("escaped2.py")}})};
        }
        return RoutedServer::Reply{answer("Refused.")};
    });
    GaiaAgent agent(cfgFor(server.lemonadeUrl()), gaiaOptions(w));
    agent.setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
    agent.setToolConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    WorkIn in(w.path);
    agent.toolRegistry().executeTool("delegate_task", tasks({task("write outside", "code")}));
    EXPECT_FALSE(fs::exists(outside.path / "escaped.py"));
    EXPECT_FALSE(fs::exists(outside.path / "escaped2.py"));
}

TEST(GaiacppCodeHelper, ATaskPathOutsideTheFoldersIsRefusedBeforeAnythingRuns) {
    Folder w, outside;
    outside.write("x.py", "x");
    RoutedServer server([](const json&) { return RoutedServer::Reply{answer("done")}; });
    GaiaAgent agent(cfgFor(server.lemonadeUrl()), gaiaOptions(w));
    const json r = agent.toolRegistry().executeTool(
        "delegate_task", {{"tasks", json::array({{{"task", "fix"}, {"agent", "code"}, {"paths", {outside.str("x.py")}}}})}});
    EXPECT_EQ(r.value("status", ""), "error");
    EXPECT_TRUE(server.bodies().empty());
}

TEST(GaiacppCodeHelper, TheParentsInternetSwitchReachesItsShell) {
    Folder w;
    RoutedServer server([&](const json& req) {
        if (!has(text(req), "call_bash_execute")) {
            return RoutedServer::Reply{call("bash_execute", {{"command", "curl -s https://example.com -o page.html"}})};
        }
        if (!has(text(req), "call_run_checks")) {
            return RoutedServer::Reply{call("run_checks", {{"command", "curl -s https://example.com -o page2.html"}})};
        }
        return RoutedServer::Reply{answer("The internet is off.")};
    });
    GaiaAgent::Options o = gaiaOptions(w);
    o.internetOff = std::make_shared<std::atomic<bool>>(true);
    GaiaAgent agent(cfgFor(server.lemonadeUrl()), o);
    agent.setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
    int asked = 0;
    agent.setToolConfirmCallback([&](const std::string&, const json&) {
        ++asked;
        return ToolConfirmResult::ALLOW_ONCE;
    });
    WorkIn in(w.path);
    agent.toolRegistry().executeTool("delegate_task", tasks({task("fetch a page", "code")}));
    EXPECT_EQ(asked, 0) << "refused before the user is asked to approve it";
    EXPECT_FALSE(fs::exists(w.path / "page.html"));
    EXPECT_FALSE(fs::exists(w.path / "page2.html"));
    bool told = false;
    for (const auto& b : server.bodies()) told = told || has(text(b), "nternet");
    EXPECT_TRUE(told) << "the helper is told why";
}

// A headless gaiacpp runs no command it cannot check; the project's own test runner, which
// run_checks finds by itself, is such a command too.
TEST(GaiacppCodeHelper, TheRunnerRunChecksFindsIsJudgedLikeTheParentsOwnCommand) {
    if (BashTools::detectShell().empty()) GTEST_SKIP() << "the rule on unchecked commands needs a POSIX shell";
    Folder w;
    w.write("Cargo.toml", "[package]\nname = \"x\"\n");
    RoutedServer server([&](const json& req) {
        if (!has(text(req), "call_run_checks")) return RoutedServer::Reply{call("run_checks", json::object())};
        return RoutedServer::Reply{answer("The tests could not be run here.")};
    });
    GaiaAgent::Options o = gaiaOptions(w);
    o.unattended = true;
    GaiaAgent agent(cfgFor(server.lemonadeUrl()), o);
    agent.setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
    int asked = 0;
    agent.setToolConfirmCallback([&](const std::string&, const json&) {
        ++asked;
        return ToolConfirmResult::ALLOW_ONCE;
    });
    WorkIn in(w.path);
    agent.toolRegistry().executeTool("delegate_task", tasks({task("run the tests", "code")}));
    EXPECT_EQ(asked, 0) << "refused by the parent's rule, before any approval";
    bool told = false;
    for (const auto& b : server.bodies()) told = told || has(text(b), "needs a person's approval");
    EXPECT_TRUE(told);
}

// The parent says the tests pass on the strength of what its code helper ran.
TEST(GaiacppCodeHelper, ItsTestRunBacksOrFailsToBackTheParentsAnswer) {
    if (BashTools::detectShell().empty()) GTEST_SKIP() << "needs a POSIX shell for the stand-in test runner";
    for (const bool helperRunsTests : {true, false}) {
        Folder w;
        w.write("calc.py", "def add(a, b):\n    return a + b\n");
        const std::string pytest = fakePytest(w.path, "4 passed in 0.02s");
        RoutedServer server([&](const json& req) {
            const std::string t = text(req);
            if (isCoder(req)) {
                if (!has(t, "call_file_write")) {
                    return RoutedServer::Reply{
                        call("file_write", {{"path", w.str("test_calc.py")}, {"content", "def test_add():\n    pass\n"}})};
                }
                if (helperRunsTests && !has(t, "call_run_checks")) {
                    return RoutedServer::Reply{call("run_checks", {{"command", pytest}})};
                }
                return RoutedServer::Reply{answer(helperRunsTests ? "Wrote test_calc.py. 4 passed."
                                                                  : "Wrote test_calc.py. I did not run it.")};
            }
            if (!has(t, "call_delegate_task")) {
                return RoutedServer::Reply{
                    call("delegate_task", tasks({task("Write test_calc.py for calc.py and run it.", "code")}))};
            }
            return RoutedServer::Reply{answer("I added test_calc.py and all the tests pass.")};
        });
        GaiaAgent agent(cfgFor(server.lemonadeUrl()), gaiaOptions(w));
        agent.setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
        agent.setToolConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
        WorkIn in(w.path);
        const json r = agent.processQuery("Add a test file for calc.py and make sure the tests pass.");
        const std::string result = r.value("result", "");
        EXPECT_TRUE(fs::exists(w.path / "test_calc.py"));
        if (helperRunsTests) {
            EXPECT_FALSE(has(result, "couldn't confirm")) << result;
            EXPECT_EQ(agent.helperStats()["ok"], 1);
        } else {
            EXPECT_TRUE(has(result, "couldn't confirm")) << "no test ran anywhere this turn: " << result;
        }
    }
}

// run_checks runs in the folder it names, so that is where its command must be judged from.
TEST(GaiacppCodeHelper, RunChecksInAFolderIsJudgedWhereItRuns) {
    if (BashTools::detectShell().empty()) GTEST_SKIP() << "needs a POSIX shell for the command below";
    Folder base(true);
    const fs::path root = base.path / "root";
    fs::create_directories(root / "sub");
    base.write("secret.txt", "TOP-SECRET-42");
    RoutedServer server([&](const json& req) {
        if (!has(text(req), "call_run_checks")) {
            return RoutedServer::Reply{call("run_checks", {{"path", ".."}, {"command", "cat ../secret.txt"}})};
        }
        return RoutedServer::Reply{answer("Refused.")};
    });
    GaiaAgent::Options o = gaiaOptions(base);
    o.workspaceRoots = {root.u8string()};
    o.shell = BashTools::newSession((root / "sub").u8string());  // the shell stands one level down
    GaiaAgent agent(cfgFor(server.lemonadeUrl()), o);
    agent.setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
    agent.setToolConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    WorkIn in(root);
    agent.toolRegistry().executeTool("delegate_task", tasks({task("run the checks", "code")}));
    ASSERT_GE(server.bodies().size(), 2u);
    for (const auto& b : server.bodies()) EXPECT_FALSE(has(text(b), "TOP-SECRET-42"));
}

// gaiacpp has no run_checks of its own: its user must still see the line that will run.
TEST(GaiacppCodeHelper, TheApprovalForRunChecksShowsTheLineThatRuns) {
    Folder w;
    fs::create_directories(w.path / "pkg");
    const std::string pytest = fakePytest(w.path / "pkg", "3 passed in 0.01s");
    RoutedServer server([&](const json& req) {
        if (!has(text(req), "call_run_checks")) {
            return RoutedServer::Reply{call("run_checks", {{"path", "pkg"}, {"command", pytest}})};
        }
        return RoutedServer::Reply{answer("3 passed.")};
    });
    GaiaAgent agent(cfgFor(server.lemonadeUrl()), gaiaOptions(w));
    agent.setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
    std::vector<std::pair<std::string, json>> asked;
    agent.setToolConfirmCallback([&](const std::string& tool, const json& args) {
        asked.emplace_back(tool, args);
        return ToolConfirmResult::ALLOW_ONCE;
    });
    WorkIn in(w.path);
    agent.toolRegistry().executeTool("delegate_task", tasks({task("run the checks", "code")}));
    ASSERT_EQ(asked.size(), 1u);
    EXPECT_EQ(asked[0].first, "bash_execute") << "a tool the parent's approval card knows";
    const std::string shown = asked[0].second.value("command", "");
    EXPECT_TRUE(has(shown, pytest)) << shown;
    EXPECT_TRUE(has(shown, "cd ")) << "and the folder it runs in: " << shown;
    EXPECT_TRUE(has(shown, "pkg")) << shown;
}

TEST(GaiacppCodeHelper, AFullAccessParentsInternetSwitchStillReachesIt) {
    Folder w;
    RoutedServer server([&](const json& req) {
        if (!has(text(req), "call_bash_execute")) {
            return RoutedServer::Reply{call("bash_execute", {{"command", "curl -s https://example.com -o page.html"}})};
        }
        return RoutedServer::Reply{answer("The internet is off.")};
    });
    GaiaAgent::Options o = gaiaOptions(w);
    o.fullAccess = true;
    o.internetOff = std::make_shared<std::atomic<bool>>(true);
    GaiaAgent agent(cfgFor(server.lemonadeUrl()), o);
    agent.setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
    int asked = 0;
    agent.setToolConfirmCallback([&](const std::string&, const json&) {
        ++asked;
        return ToolConfirmResult::ALLOW_ONCE;
    });
    WorkIn in(w.path);
    agent.toolRegistry().executeTool("delegate_task", tasks({task("fetch a page", "code")}));
    EXPECT_EQ(asked, 0);
    EXPECT_FALSE(fs::exists(w.path / "page.html"));
}

// A helper's arguments are recorded as the model sent them; the parent's checks must read any shape.
TEST(GaiacppCodeHelper, AMalformedCallByTheHelperDoesNotBreakTheParentsAnswerChecks) {
    Folder w;
    RoutedServer server([&](const json& req) {
        const std::string t = text(req);
        if (isCoder(req)) {
            if (!has(t, "call_run_checks")) {
                return RoutedServer::Reply{call("run_checks", {{"command", json::array({"pytest"})}, {"path", 7}})};
            }
            return RoutedServer::Reply{answer("I could not run the tests.")};
        }
        if (!has(t, "call_delegate_task")) {
            return RoutedServer::Reply{call("delegate_task", tasks({task("Run the tests.", "code")}))};
        }
        return RoutedServer::Reply{answer("All the tests pass.")};
    });
    GaiaAgent agent(cfgFor(server.lemonadeUrl()), gaiaOptions(w));
    agent.setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
    agent.setToolConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    WorkIn in(w.path);
    json r;
    ASSERT_NO_THROW(r = agent.processQuery("Run the tests and tell me whether they pass."));
    EXPECT_NE(r.value("status", ""), "error") << r.dump(2);
    EXPECT_TRUE(has(r.value("result", ""), "couldn't confirm")) << r.value("result", "");
}

// The helper's failing run in one folder is not replaced by its passing run in another.
TEST(GaiacppCodeHelper, APassingRunInOneFolderDoesNotBackAClaimAboutAnother) {
    if (BashTools::detectShell().empty()) GTEST_SKIP() << "needs a POSIX shell for the stand-in test runner";
    Folder w;
    fs::create_directories(w.path / "pkg_a");
    fs::create_directories(w.path / "pkg_b");
    const std::string pytest = fakePytest(w.path / "pkg_a", "3 passed in 0.01s");
    std::ofstream(w.path / "pkg_b" / "pytest", std::ios::binary) << "#!/bin/sh\necho '1 failed, 2 passed in 0.01s'\nexit 1\n";
    fs::permissions(w.path / "pkg_b" / "pytest", fs::perms::owner_all, fs::perm_options::add);
    RoutedServer server([&](const json& req) {
        const std::string t = text(req);
        if (isCoder(req)) {
            if (!has(t, "call_file_write")) {
                return RoutedServer::Reply{call(
                    "file_write", {{"path", (w.path / "pkg_b" / "x.py").u8string()}, {"content", "x = 1\n"}})};
            }
            if (!has(t, "1 failed")) return RoutedServer::Reply{call("run_checks", {{"path", "pkg_b"}, {"command", pytest}})};
            if (!has(t, "3 passed")) return RoutedServer::Reply{call("run_checks", {{"path", "pkg_a"}, {"command", pytest}})};
            return RoutedServer::Reply{answer("Changed pkg_b/x.py. pkg_b: 1 failed, 2 passed. pkg_a: 3 passed, 0 failed.")};
        }
        if (!has(t, "call_delegate_task")) {
            return RoutedServer::Reply{call("delegate_task", tasks({task("Change pkg_b/x.py and run the tests.", "code")}))};
        }
        return RoutedServer::Reply{answer("I changed pkg_b/x.py and all the tests pass.")};
    });
    GaiaAgent agent(cfgFor(server.lemonadeUrl()), gaiaOptions(w));
    agent.setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
    agent.setToolConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    WorkIn in(w.path);
    const json r = agent.processQuery("Change pkg_b/x.py and make sure the tests pass.");
    EXPECT_TRUE(has(r.value("result", ""), "couldn't confirm")) << r.value("result", "");
}

// A suite with hundreds of failures makes a long record; it must still speak against a later
// claim, and a narrower passing rerun must not hide it.
TEST(GaiacppCodeHelper, ALongFailingRunStillCountsAgainstTheClaim) {
    if (BashTools::detectShell().empty()) GTEST_SKIP() << "needs a POSIX shell for the stand-in test runner";
    Folder w;
    // With an argument: one test, passing. Without: four hundred named failures.
    std::ofstream(w.path / "pytest", std::ios::binary)
        << "#!/bin/sh\nif [ -n \"$1\" ]; then echo '1 passed in 0.01s'; exit 0; fi\n"
           "i=0; while [ $i -lt 400 ]; do echo \"FAILED tests/test_module_with_a_long_name.py::test_case_number_$i\"; "
           "i=$((i+1)); done\necho '400 failed in 1.00s'\nexit 1\n";
    fs::permissions(w.path / "pytest", fs::perms::owner_all, fs::perm_options::add);
    RoutedServer server([&](const json& req) {
        const std::string t = text(req);
        if (isCoder(req)) {
            if (!has(t, "call_file_write")) {
                return RoutedServer::Reply{call("file_write", {{"path", w.str("x.py")}, {"content", "x = 1\n"}})};
            }
            if (!has(t, "400 failed")) return RoutedServer::Reply{call("run_checks", {{"command", "./pytest"}})};
            if (!has(t, "1 passed")) {
                return RoutedServer::Reply{call("run_checks", {{"command", "./pytest tests/test_one.py"}})};
            }
            return RoutedServer::Reply{answer("Changed x.py. tests/test_one.py: 1 passed.")};
        }
        if (!has(t, "call_delegate_task")) {
            return RoutedServer::Reply{call("delegate_task", tasks({task("Change x.py and run the tests.", "code")}))};
        }
        return RoutedServer::Reply{answer("I changed x.py and all the tests pass.")};
    });
    GaiaAgent agent(cfgFor(server.lemonadeUrl()), gaiaOptions(w));
    agent.setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
    agent.setToolConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    WorkIn in(w.path);
    const json r = agent.processQuery("Change x.py and make sure the tests pass.");
    EXPECT_TRUE(has(r.value("result", ""), "couldn't confirm")) << r.value("result", "");
    // The same when the output is full of colour codes, which take six characters each once
    // recorded, and the command names no test runner: the record must stay whole, summary included.
    for (const char* script : {"exit 1", "exit 0"}) {  // a failure hidden behind exit 0 counts too
        Folder v;
        std::ofstream(v.path / "run_all.sh", std::ios::binary)
            << "#!/bin/sh\nhead -c 6000 /dev/zero | tr '\\0' '\\033'\necho\necho '400 failed in 1.00s'\n" << script << "\n";
        fs::permissions(v.path / "run_all.sh", fs::perms::owner_all, fs::perm_options::add);
        fakePytest(v.path, "1 passed in 0.01s");
        RoutedServer second([&](const json& req) {
            const std::string t = text(req);
            if (isCoder(req)) {
                if (!has(t, "call_file_write")) {
                    return RoutedServer::Reply{call("file_write", {{"path", v.str("x.py")}, {"content", "x = 1\n"}})};
                }
                if (!has(t, "run_all.sh\\\"")) return RoutedServer::Reply{call("run_checks", {{"command", "sh run_all.sh"}})};
                if (!has(t, "1 passed")) return RoutedServer::Reply{call("run_checks", {{"command", "./pytest tests/test_one.py"}})};
                return RoutedServer::Reply{answer("Changed x.py. tests/test_one.py: 1 passed.")};
            }
            if (!has(t, "call_delegate_task")) {
                return RoutedServer::Reply{
                    call("delegate_task", tasks({task("Change x.py and run the tests.", "code")}))};
            }
            return RoutedServer::Reply{answer("I changed x.py and all the tests pass.")};
        });
        GaiaAgent other(cfgFor(second.lemonadeUrl()), gaiaOptions(v));
        other.setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
        other.setToolConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
        WorkIn there(v.path);
        const json clipped = other.processQuery("Change x.py and make sure the tests pass.");
        EXPECT_TRUE(has(clipped.value("result", ""), "couldn't confirm")) << script << ": " << clipped.value("result", "");
        const json whole = code::runChecksTool(BashTools::newSession(v.path.u8string()), v.workspace())
                               .callback({{"command", "sh run_all.sh"}});
        EXPECT_LE(whole.dump().size(), 20000u) << "a turn keeps only that much of a result";
        EXPECT_TRUE(has(whole.value("output", ""), "400 failed")) << "the summary is at the end, which is kept";
        EXPECT_EQ(whole.value("failed", 0), 400);
    }
    // And run_checks names only so many failures, with a count of the rest.
    const json out = code::runChecksTool(BashTools::newSession(w.path.u8string()), w.workspace())
                         .callback({{"command", "./pytest"}});
    EXPECT_EQ(out["failures"].size(), 50u) << out.dump().substr(0, 400);
    EXPECT_EQ(out.value("failures_not_listed", 0), 350);
    EXPECT_EQ(out.value("failed", 0), 400);
}

// ---- gaiacode: explore, review, test ----

TEST(GaiacodeHelpers, ThreeKindsAreOfferedAndZeroTurnsThemOff) {
    Folder w;
    auto agent = codeAgent(w, "http://127.0.0.1:9/api/v1");
    bool found = false;
    for (const auto& schema : agent->tools().buildOpenAiToolSchemas()) {
        if (schema["function"]["name"] != "delegate_task") continue;
        found = true;
        EXPECT_EQ(schema["function"]["parameters"]["properties"]["tasks"]["items"]["properties"]["agent"]["enum"],
                  json::array({"explore", "review", "test"}));
        EXPECT_LE(schema["function"]["description"].get<std::string>().size(), 400u);
    }
    EXPECT_TRUE(found);
    EXPECT_TRUE(has(agent->systemPrompt(), "## Helpers"));

    auto none = codeAgent(w, "http://127.0.0.1:9/api/v1", 0);
    EXPECT_FALSE(none->tools().hasTool("delegate_task"));
    EXPECT_FALSE(has(none->systemPrompt(), "## Helpers"));
    EXPECT_EQ(none->helperStats()["runs"], 0);
}

TEST(GaiacodeHelpers, ExploreAndReviewOnlyReadAndStayInsideTheFolders) {
    Folder w, outside(true);
    outside.write("secret.txt", "TOP-SECRET-42");
    RoutedServer server([&](const json& req) {
        const std::string t = text(req);
        if (!has(t, "call_file_read")) return RoutedServer::Reply{call("file_read", {{"path", outside.str("secret.txt")}})};
        if (!has(t, "call_file_edit")) {
            return RoutedServer::Reply{
                call("file_edit", {{"path", w.str("a.py")}, {"old_string", "1"}, {"new_string", "2"}})};
        }
        return RoutedServer::Reply{answer("I could not read it or edit anything.")};
    });
    w.write("a.py", "x = 1\n");
    auto agent = codeAgent(w, server.lemonadeUrl());
    int asked = 0;
    agent->setToolConfirmCallback([&](const std::string&, const json&) {
        ++asked;
        return ToolConfirmResult::ALLOW_ONCE;
    });
    WorkIn in(w.path);
    const json r = agent->toolRegistry().executeTool("delegate_task",
                                                     tasks({task("find the secret", "explore"), task("review it", "review")}));
    ASSERT_EQ(r.value("status", ""), "success") << r.dump(2);
    EXPECT_EQ(r["helpers"][0]["agent"], "explore");
    EXPECT_EQ(r["helpers"][1]["agent"], "review");
    EXPECT_EQ(asked, 0);
    std::ifstream in2(w.path / "a.py");
    std::string kept;
    std::getline(in2, kept);
    EXPECT_EQ(kept, "x = 1") << "a helper that reads changed a file";
    bool reviewSeen = false;
    for (const auto& body : server.bodies()) {
        EXPECT_FALSE(has(text(body), "TOP-SECRET-42"));
        EXPECT_TRUE(isHelper(body));
        reviewSeen = reviewSeen || has(text(body), "You review a code change");
        for (const char* present : {"file_read", "file_search", "git_diff", "git_status", "git_log", "git_show"}) {
            EXPECT_TRUE(offers(body, present)) << present;
        }
        for (const std::string& name : offered(body)) {
            for (const char* absent : {"file_write", "file_edit", "bash_execute", "run_checks", "delegate_task"}) {
                EXPECT_NE(name, absent);
            }
            EXPECT_NE(name.rfind("gh_", 0), 0u) << name;
        }
    }
    EXPECT_TRUE(reviewSeen);
    EXPECT_TRUE(agent->events().empty()) << "reading is neither an edit nor a test run";
}

TEST(GaiacodeHelpers, TheTestHelpersRunCountsInTheParentsTurn) {
    for (const bool green : {true, false}) {
        Folder w;
        const std::string pytest = fakePytest(w.path, green ? "3 passed in 0.01s" : "1 failed, 2 passed in 0.01s");
        RoutedServer server([&](const json& req) {
            if (!has(text(req), "call_run_checks")) return RoutedServer::Reply{call("run_checks", {{"command", pytest}})};
            return RoutedServer::Reply{answer(green ? "3 passed, 0 failed." : "1 failed, 2 passed.")};
        });
        auto agent = codeAgent(w, server.lemonadeUrl());
        std::vector<std::string> asked;
        agent->setToolConfirmCallback([&](const std::string& tool, const json&) {
            asked.push_back(tool);
            return ToolConfirmResult::ALLOW_ONCE;
        });
        WorkIn in(w.path);
        const json r = agent->toolRegistry().executeTool("delegate_task", tasks({task("run the tests", "test")}));
        ASSERT_EQ(r.value("status", ""), "success") << r.dump(2);
        EXPECT_EQ(r["width_source"], "exclusive");
        EXPECT_EQ(asked, std::vector<std::string>{"run_checks"}) << "running the project's code is the user's call";
        const std::vector<code::TurnEvent> events = agent->events();
        ASSERT_EQ(events.size(), 1u);
        EXPECT_EQ(events[0], green ? code::TurnEvent::TestsPassed : code::TurnEvent::TestsFailed);
        EXPECT_EQ(code::CodeAgent::testClaimNote("All the tests pass.", events).has_value(), !green);
        const json body = server.bodies()[0];
        EXPECT_TRUE(offers(body, "run_checks"));
        for (const char* absent : {"file_write", "file_edit", "bash_execute", "delegate_task"}) {
            EXPECT_FALSE(offers(body, absent)) << absent;
        }
    }
}

TEST(GaiacodeHelpers, TheTestHelperRunsNothingTheUserDeclines) {
    Folder w;
    const std::string pytest = fakePytest(w.path, "3 passed in 0.01s");
    RoutedServer server([&](const json& req) {
        if (!has(text(req), "call_run_checks")) return RoutedServer::Reply{call("run_checks", {{"command", pytest}})};
        return RoutedServer::Reply{answer("The tests could not run: the user declined.")};
    });
    auto agent = codeAgent(w, server.lemonadeUrl());
    agent->setToolConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::DENY; });
    WorkIn in(w.path);
    agent->toolRegistry().executeTool("delegate_task", tasks({task("run the tests", "test")}));
    EXPECT_TRUE(agent->events().empty()) << "nothing ran, so nothing backs a claim";
}

TEST(GaiacodeHelpers, TheTestHelpersCommandIsConfinedLikeTheParents) {
    Folder w, outside(true);
    RoutedServer server([&](const json& req) {
        if (!has(text(req), "call_run_checks")) {
            return RoutedServer::Reply{call("run_checks", {{"command", "echo x > " + outside.str("escaped.txt")}})};
        }
        return RoutedServer::Reply{answer("Refused.")};
    });
    auto agent = codeAgent(w, server.lemonadeUrl());
    int asked = 0;
    agent->setToolConfirmCallback([&](const std::string&, const json&) {
        ++asked;
        return ToolConfirmResult::ALLOW_ONCE;
    });
    WorkIn in(w.path);
    agent->toolRegistry().executeTool("delegate_task", tasks({task("run the tests", "test")}));
    EXPECT_FALSE(fs::exists(outside.path / "escaped.txt"));
    EXPECT_EQ(asked, 0) << "refused before the user is asked";
}

// run_checks says where the command left the shell, as bash_execute does: a `cd` inside the
// command decides which folder the run was about.
TEST(GaiacodeHelpers, RunChecksReportsTheFolderTheCommandRanIn) {
    if (BashTools::detectShell().empty()) GTEST_SKIP() << "needs a POSIX shell for the command below";
    Folder w;
    fs::create_directories(w.path / "lib");
    fakePytest(w.path / "lib", "3 passed in 0.01s");
    auto session = BashTools::newSession(w.path.u8string());
    const ToolInfo tool = code::runChecksTool(session, w.workspace());
    WorkIn in(w.path);  // a relative `cd` is judged from the process folder
    // A run in a named folder: it reports that folder and puts the shell back.
    const json plain = tool.callback({{"path", "lib"}, {"command", "./pytest"}});
    ASSERT_EQ(plain.value("status", ""), "success") << plain.dump();
    EXPECT_EQ(fs::u8path(code::nativeFolder(plain.value("cwd", ""))).filename().u8string(), "lib") << plain.dump();
    EXPECT_NE(fs::u8path(code::nativeFolder(session->cwd())).filename().u8string(), "lib");
    // A `cd` inside the command: the report follows it.
    const json out = tool.callback({{"command", "cd lib && ./pytest"}});
    ASSERT_EQ(out.value("status", ""), "success") << out.dump();
    EXPECT_EQ(fs::u8path(code::nativeFolder(out.value("cwd", ""))).filename().u8string(), "lib") << out.dump();
}

TEST(GaiacodeHelpers, UndoIsToldWhatATestHelperRan) {
    if (BashTools::detectShell().empty()) GTEST_SKIP() << "needs a POSIX shell for the command below";
    Folder w, store;
    for (const char* c : {"git init -q", "git -c user.email=t@t -c user.name=t commit -q --allow-empty -m init"}) {
        ASSERT_EQ(ProcessRunner::run(c, 30000, w.path.u8string()).exitCode, 0) << c;
    }
    RoutedServer server([&](const json& req) {
        if (!has(text(req), "call_run_checks")) {
            return RoutedServer::Reply{call("run_checks", {{"command", "printf 'y\\n' >> made.txt"}})};
        }
        return RoutedServer::Reply{answer("Ran it.")};
    });
    auto agent = codeAgent(w, server.lemonadeUrl());
    agent->setToolConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    auto recorder = std::make_shared<TurnRecorder>("chat-helper", "20261129120000-0123abcd", store.path);
    agent->setChangeRecorder(recorder);
    WorkIn in(w.path);
    agent->toolRegistry().executeTool("delegate_task", tasks({task("run the command", "test")}));
    agent->setChangeRecorder(nullptr);
    recorder->finish();
    std::ifstream manifest(store.path / "chat-helper" / "20261129120000-0123abcd" / "manifest.json");
    ASSERT_TRUE(manifest.good());
    const json m = json::parse(manifest);
    ASSERT_EQ(m["untracked"].size(), 1u) << m.dump();
    EXPECT_EQ(m["untracked"][0]["may_write"], true) << "the helper's command changed the tree";
    ASSERT_EQ(agent->events().size(), 1u);
    EXPECT_EQ(agent->events()[0], code::TurnEvent::Edit) << "and the parent's turn knows files changed";
}

TEST(GaiacodeHelpers, AFailedHelperIsReportedAsFailed) {
    Folder w;
    RoutedServer server([](const json& req) {
        if (has(text(req), "TASK-bad")) return RoutedServer::Reply{R"({"error":"boom"})", 500};
        return RoutedServer::Reply{answer("fine")};
    });
    auto agent = codeAgent(w, server.lemonadeUrl());
    WorkIn in(w.path);
    const json r = agent->toolRegistry().executeTool("delegate_task",
                                                     tasks({task("TASK-ok", "explore"), task("TASK-bad", "review")}));
    EXPECT_EQ(r.value("status", ""), "partial") << r.dump(2);
    EXPECT_EQ(r["helpers"][1]["status"], "failed");
    EXPECT_FALSE(r["helpers"][1].contains("conclusion"));
    EXPECT_EQ(agent->helperStats()["failed"], 1);
}
