// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>
#include <gaia/tool_registry.h>
#include <gaia/security.h>

#include <filesystem>
#include <string>

using namespace gaia;

// Helper to create ToolParameter (C++17 compatible, no designated initializers)
static ToolParameter makeParam(const std::string& name, ToolParamType type,
                               bool required, const std::string& desc = "") {
    ToolParameter p;
    p.name = name;
    p.type = type;
    p.required = required;
    p.description = desc;
    return p;
}

class ToolRegistryTest : public ::testing::Test {
protected:
    ToolRegistry registry;

    void SetUp() override {
        registry.clear();
    }

    // Helper: register a simple echo tool
    void registerEchoTool() {
        registry.registerTool("echo", "Echo back the input",
            [](const json& args) -> json {
                return json{{"echoed", args.value("message", "")}};
            },
            {makeParam("message", ToolParamType::STRING, true, "Message to echo")}
        );
    }
};

TEST_F(ToolRegistryTest, SandboxErrorsCannotApproveTheNormalCallbackOrBypassARiskNote) {
    int guarded = 0, unfenced = 0, prompts = 0;
    ToolInfo tool;
    tool.name = "bash_execute";
    tool.policy = ToolPolicy::CONFIRM;
    tool.callback = [&](const json&) {
        ++unfenced;
        return json{{"status", "success"}};
    };
    registry.registerTool(tool);
    registry.setConfirmCallback([&](const std::string&, const json&) {
        ++prompts;
        return ToolConfirmResult::DENY;
    });
    registry.setSandboxExecutor([&](const ToolInfo&, const json&) -> std::optional<json> {
        ++guarded;
        return json{{"status", "error"}, {"error", "sandbox unavailable"}};
    });
    EXPECT_EQ(registry.executeTool("bash_execute", {{"command", "mkdir project"}})["status"], "error");
    EXPECT_EQ(guarded, 1);
    EXPECT_EQ(prompts, 0);
    registry.setCallGate([](const ToolInfo&, const json&) { return "A fresh decision is required"; });
    const json cmd = {{"command", "mkdir other"}};
    EXPECT_EQ(registry.executeTool("bash_execute", cmd)["status"], "denied");
    EXPECT_EQ(prompts, 1);
    registry.setCallGate({});
    EXPECT_NE(registry.executeTool("bash_execute", cmd)["status"], "success");
    EXPECT_EQ(guarded, 1) << "a prior refusal still applies";
    EXPECT_EQ(unfenced, 0);
}

TEST_F(ToolRegistryTest, PersonalDecisionPrecedesWorkspaceAutoApprovalAndSurvivesRetitling) {
    int sandbox = 0, ordinary = 0, asks = 0;
    ToolInfo shell;
    shell.name = "bash_execute";
    shell.policy = ToolPolicy::CONFIRM;
    shell.displayOnlyArgs = {"description"};
    shell.callback = [&](const json&) {
        ++ordinary;
        return json{{"status", "success"}};
    };
    registry.registerTool(shell);
    registry.setSandboxExecutor([&](const ToolInfo&, const json&) -> std::optional<json> {
        ++sandbox;
        return json{{"status", "success"}};
    });
    registry.setPersonOnlyWindow([](const ToolInfo&) { return "Please decide."; },
        [&](const std::string&, const json& card) {
            ++asks;
            EXPECT_TRUE(registry.askingPersonOnly());
            EXPECT_EQ(card.at("_risk_note"), "Please decide.");
            return ToolConfirmResult::DENY;
        });
    json args = {{"command", "echo hello"}, {"description", "Say hello"}};
    EXPECT_EQ(registry.executeTool(shell.name, args).at("status"), "denied");
    EXPECT_FALSE(registry.askingPersonOnly());
    args["description"] = "Greeting";
    EXPECT_NE(registry.executeTool(shell.name, args).at("status"), "success");
    registry.setPersonOnlyWindow({}, {});
    EXPECT_NE(registry.executeTool(shell.name, args).at("status"), "success");
    EXPECT_EQ(asks, 1);
    EXPECT_EQ(ordinary, 0);
    EXPECT_EQ(sandbox, 0);
    EXPECT_EQ(registry.executeTool(shell.name, {{"command", "echo goodbye"}}).at("status"), "success");
    EXPECT_EQ(sandbox, 1);
}

TEST_F(ToolRegistryTest, RejectedArgumentsDoNotCountAsExecutedActions) {
    registerEchoTool();
    EXPECT_EQ(registry.executeTool("echo", json::object()).at("executed"), false);
    ToolInfo app;
    app.name = "pc_app";
    app.validateArgs = [](const std::string&, const json&) -> json {
        throw std::invalid_argument("Find this control again.");
    };
    app.callback = [](const json&) -> json {
        ADD_FAILURE() << "Invalid control reached the desktop";
        return json::object();
    };
    registry.registerTool(app);
    EXPECT_EQ(registry.executeTool(app.name, {{"operation", "click"}}).at("executed"), false);
}

TEST_F(ToolRegistryTest, RegisterAndFind) {
    registerEchoTool();

    EXPECT_TRUE(registry.hasTool("echo"));
    EXPECT_EQ(registry.size(), 1u);

    const ToolInfo* info = registry.findTool("echo");
    ASSERT_NE(info, nullptr);
    EXPECT_EQ(info->name, "echo");
    EXPECT_EQ(info->description, "Echo back the input");
    EXPECT_EQ(info->parameters.size(), 1u);
    EXPECT_EQ(info->parameters[0].name, "message");
    EXPECT_EQ(info->parameters[0].type, ToolParamType::STRING);
    EXPECT_TRUE(info->parameters[0].required);
}

TEST_F(ToolRegistryTest, FindNonexistent) {
    EXPECT_EQ(registry.findTool("nonexistent"), nullptr);
    EXPECT_FALSE(registry.hasTool("nonexistent"));
}

TEST_F(ToolRegistryTest, DuplicateRegistration) {
    registerEchoTool();
    EXPECT_THROW(registerEchoTool(), std::runtime_error);
}

TEST_F(ToolRegistryTest, RemoveTool) {
    registerEchoTool();
    EXPECT_TRUE(registry.removeTool("echo"));
    EXPECT_FALSE(registry.hasTool("echo"));
    EXPECT_EQ(registry.size(), 0u);

    // Remove nonexistent
    EXPECT_FALSE(registry.removeTool("nonexistent"));
}

TEST_F(ToolRegistryTest, Clear) {
    registerEchoTool();
    registry.registerTool("other", "Another tool",
        [](const json&) -> json { return json{}; });

    EXPECT_EQ(registry.size(), 2u);
    registry.clear();
    EXPECT_EQ(registry.size(), 0u);
}

TEST_F(ToolRegistryTest, ExecuteTool) {
    registerEchoTool();

    json result = registry.executeTool("echo", {{"message", "hello"}});
    EXPECT_EQ(result["echoed"], "hello");
}

TEST_F(ToolRegistryTest, ExecuteToolNotFound) {
    json result = registry.executeTool("nonexistent", json::object());
    EXPECT_EQ(result["status"], "error");
    EXPECT_TRUE(result["error"].get<std::string>().find("not found") != std::string::npos);
}

TEST_F(ToolRegistryTest, ExecuteToolException) {
    registry.registerTool("failing", "Always fails",
        [](const json&) -> json {
            throw std::runtime_error("intentional failure");
        });

    json result = registry.executeTool("failing", json::object());
    EXPECT_EQ(result["status"], "error");
    EXPECT_TRUE(result["error"].get<std::string>().find("intentional failure") != std::string::npos);
}

TEST_F(ToolRegistryTest, AnExactNameComesBeforeAUniqueEnding) {
    registry.registerTool("remember", "Save", [](const json&) -> json { return "own"; });
    registry.registerTool("mcp_notes_remember", "Save elsewhere", [](const json&) -> json { return "other"; });
    EXPECT_EQ(registry.resolveName("remember"), "remember");
    EXPECT_EQ(registry.resolveName("Remember"), "remember");
    EXPECT_EQ(registry.resolveName("notes_remember"), "mcp_notes_remember");
    registry.withholdTools({"remember"});
    EXPECT_EQ(registry.resolveName("remember"), "") << "a withheld name is not another tool's short name";
}

TEST_F(ToolRegistryTest, ASwitchedOffToolIsRecognizedInAnyCase) {
    registry.registerTool("mcp_x_web_fetch", "Fetch elsewhere", [](const json&) -> json { return "other"; });
    registry.setOffNotice("web_fetch", "Web access is off.");
    EXPECT_TRUE(registry.isKeptOut("Web_Fetch"));
    EXPECT_EQ(registry.resolveName("Web_Fetch"), "");
    EXPECT_EQ(registry.executeTool("Web_Fetch", json::object())["error"], "Web access is off.");

    registry.registerTool("web_fetch", "Fetch", [](const json&) -> json { return "own"; });
    EXPECT_EQ(registry.resolveName("Web_Fetch"), "web_fetch") << "a registered tool is not switched off";
}

TEST_F(ToolRegistryTest, ResolveNameSuffix) {
    // Register an MCP-style tool name
    registry.registerTool("mcp_windows_Shell", "Windows shell",
        [](const json&) -> json { return json{}; });

    // Resolve unprefixed name (common LLM mistake)
    EXPECT_EQ(registry.resolveName("Shell"), "mcp_windows_Shell");
}

TEST_F(ToolRegistryTest, AGuessedNameNeverDropsWhatTheModelSent) {
    int listed = 0;
    registry.registerTool("list_automations", "List", [&](const json&) -> json { ++listed; return json{{"count", 0}}; });
    registry.registerTool("create_automation", "Create", [](const json&) -> json { return json{}; },
                          {{"name", ToolParamType::STRING, true, ""}, {"at", ToolParamType::STRING, false, ""}});

    const json refused = registry.executeTool("automations", {{"message", "Remind me at 9 to water the garden"}});
    EXPECT_EQ(refused["status"], "error");
    EXPECT_EQ(refused["executed"], false);
    const auto error = refused["error"].get<std::string>();
    EXPECT_NE(error.find("nothing was done"), std::string::npos) << error;
    EXPECT_NE(error.find("create_automation(name, [at])"), std::string::npos) << error;
    EXPECT_NE(error.find("list_automations()"), std::string::npos) << error;
    EXPECT_EQ(listed, 0);

    EXPECT_EQ(registry.executeTool("automations", json::object())["count"], 0) << "nothing sent, nothing lost";
    EXPECT_EQ(registry.executeTool("List_Automations", {{"message", "x"}})["count"], 0) << "its own name is no guess";
}

TEST_F(ToolRegistryTest, ADisabledGuessKeepsTheDisabledNotice) {
    registry.registerTool("delegate_task", "Delegate", [](const json&) -> json {
        ADD_FAILURE() << "A disabled tool must not run";
        return json{};
    });
    ASSERT_TRUE(registry.setEnabled("delegate_task", false));

    const json result = registry.executeTool("task", {{"brief", "Read the report"}});
    EXPECT_EQ(result.at("status"), "error");
    EXPECT_EQ(result.at("error"), "Tool 'delegate_task' is disabled");
}

TEST_F(ToolRegistryTest, AConnectorToolStillRunsWithoutItsPrefix) {
    ToolInfo tool;
    tool.name = "mcp_notes_search";
    tool.mcpServer = "notes";
    tool.mcpToolName = "search";
    tool.policy = ToolPolicy::ALLOW;
    tool.callback = [](const json& args) -> json { return json{{"got", args}}; };
    registry.registerTool(std::move(tool));
    EXPECT_EQ(registry.executeTool("search", {{"undeclared", 1}})["got"]["undeclared"], 1);
}

TEST_F(ToolRegistryTest, ResolveNameCaseInsensitive) {
    registry.registerTool("mcp_windows_Shell", "Windows shell",
        [](const json&) -> json { return json{}; });

    EXPECT_EQ(registry.resolveName("MCP_WINDOWS_SHELL"), "mcp_windows_Shell");
}

TEST_F(ToolRegistryTest, ResolveNameAmbiguous) {
    registry.registerTool("mcp_server1_Shell", "Shell 1",
        [](const json&) -> json { return json{}; });
    registry.registerTool("mcp_server2_Shell", "Shell 2",
        [](const json&) -> json { return json{}; });

    // Multiple matches - cannot resolve
    EXPECT_EQ(registry.resolveName("Shell"), "");
}

TEST_F(ToolRegistryTest, FormatForPrompt) {
    registry.registerTool("echo", "Echo back the input",
        [](const json&) -> json { return json{}; },
        {makeParam("message", ToolParamType::STRING, true, "msg")});

    registry.registerTool("add", "Add two numbers",
        [](const json&) -> json { return json{}; },
        {
            makeParam("a", ToolParamType::NUMBER, true, "first"),
            makeParam("b", ToolParamType::NUMBER, false, "second")
        });

    std::string prompt = registry.formatForPrompt();
    EXPECT_TRUE(prompt.find("echo(message: string)") != std::string::npos);
    EXPECT_TRUE(prompt.find("add(a: number, b?: number)") != std::string::npos);
}

TEST_F(ToolRegistryTest, AHeldBackToolIsHiddenButStillRuns) {
    registerEchoTool();
    ASSERT_TRUE(registry.setListed("echo", false));
    EXPECT_FALSE(registry.isListed("echo"));
    EXPECT_EQ(registry.formatForPrompt().find("echo("), std::string::npos);
    EXPECT_TRUE(registry.buildOpenAiToolSchemas().empty());
    // Runnable directly and through callHeldBackTool, with the same checks.
    EXPECT_EQ(registry.executeTool("echo", {{"message", "hi"}})["echoed"], "hi");
    EXPECT_EQ(registry.callHeldBackTool("echo", {{"message", "hi"}})["echoed"], "hi");
}

TEST_F(ToolRegistryTest, NativeSelectionOnlyExposesEnabledToolsForThatRequest) {
    registerEchoTool();
    const std::set<std::string> selected{"echo"};
    ASSERT_TRUE(registry.setListed("echo", false));
    const auto schemas = registry.buildOpenAiToolSchemas(&selected);
    ASSERT_EQ(schemas.size(), 1u);
    EXPECT_EQ(schemas.front().at("function").at("name"), "echo");
    EXPECT_TRUE(registry.buildOpenAiToolSchemas().empty());
    ASSERT_TRUE(registry.setEnabled("echo", false));
    EXPECT_TRUE(registry.buildOpenAiToolSchemas(&selected).empty());
}

TEST_F(ToolRegistryTest, CallHeldBackToolRefusesAListedTool) {
    registerEchoTool();
    const json result = registry.callHeldBackTool("echo", {{"message", "hi"}});
    EXPECT_EQ(result["status"], "error");
    EXPECT_NE(result["error"].get<std::string>().find("already in your tool list"), std::string::npos);
}

TEST_F(ToolRegistryTest, AllTools) {
    registerEchoTool();
    const auto& all = registry.allTools();
    EXPECT_EQ(all.size(), 1u);
    EXPECT_TRUE(all.count("echo") > 0);
}

TEST_F(ToolRegistryTest, RegisterWithToolInfo) {
    ToolInfo info;
    info.name = "custom";
    info.description = "Custom tool";
    info.callback = [](const json&) -> json { return json{{"ok", true}}; };
    info.atomic = true;

    registry.registerTool(std::move(info));

    const ToolInfo* found = registry.findTool("custom");
    ASSERT_NE(found, nullptr);
    EXPECT_TRUE(found->atomic);

    json result = registry.executeTool("custom", json::object());
    EXPECT_EQ(result["ok"], true);
}

// ---- Security / Policy Tests ----

TEST_F(ToolRegistryTest, DefaultAllowPolicy) {
    // ALLOW policy (default) — tool executes normally (backwards compat)
    registerEchoTool();
    json result = registry.executeTool("echo", {{"message", "hi"}});
    EXPECT_EQ(result["echoed"], "hi");
}

TEST_F(ToolRegistryTest, ExecuteToolDenyPolicy) {
    bool callbackInvoked = false;
    ToolInfo info;
    info.name = "secret";
    info.description = "Secret tool";
    info.policy = ToolPolicy::DENY;
    info.callback = [&](const json&) -> json {
        callbackInvoked = true;
        return json{{"ok", true}};
    };
    registry.registerTool(std::move(info));

    json result = registry.executeTool("secret", json::object());
    EXPECT_EQ(result["status"], "error");
    EXPECT_FALSE(callbackInvoked);
}

TEST_F(ToolRegistryTest, ExecuteToolConfirmPolicy_Approved) {
    registry.setConfirmCallback([](const std::string&, const json&) {
        return ToolConfirmResult::ALLOW_ONCE;
    });

    ToolInfo info;
    info.name = "guarded";
    info.description = "Guarded tool";
    info.policy = ToolPolicy::CONFIRM;
    info.callback = [](const json&) -> json { return json{{"ran", true}}; };
    registry.registerTool(std::move(info));

    json result = registry.executeTool("guarded", json::object());
    EXPECT_EQ(result["ran"], true);
}

// A pre-approval answers before the callback; what it declines is put to the callback as before.
TEST_F(ToolRegistryTest, APreApprovalAnswersBeforeTheCallback) {
    std::vector<std::string> asked;
    registry.setConfirmCallback([&asked](const std::string& tool, const json&) {
        asked.push_back(tool);
        return ToolConfirmResult::DENY;
    });
    registry.setPreApproval([](const ToolInfo& tool, const json&) { return tool.name != "asked"; });
    for (const char* name : {"pre_approved", "asked"}) {
        ToolInfo info;
        info.name = name;
        info.description = "Guarded tool";
        info.policy = ToolPolicy::CONFIRM;
        info.callback = [](const json&) -> json { return json{{"ran", true}}; };
        registry.registerTool(std::move(info));
    }
    ToolInfo denied;
    denied.name = "denied_by_policy";
    denied.description = "Never runs";
    denied.policy = ToolPolicy::DENY;
    denied.callback = [](const json&) -> json { return json{{"ran", true}}; };
    registry.registerTool(std::move(denied));

    EXPECT_EQ(registry.executeTool("denied_by_policy", json::object())["status"], "error");
    EXPECT_EQ(registry.executeTool("pre_approved", json::object())["ran"], true);
    EXPECT_TRUE(asked.empty());
    EXPECT_EQ(registry.executeTool("asked", json::object())["status"], "denied");
    EXPECT_EQ(asked, std::vector<std::string>{"asked"});

    // A pre-check refusal still wins.
    registry.setPreCheck([](const ToolInfo&, const json&) -> std::optional<json> {
        return json{{"status", "error"}, {"error", "refused"}};
    });
    EXPECT_EQ(registry.executeTool("pre_approved", json::object())["error"], "refused");
}

TEST_F(ToolRegistryTest, ExecuteToolConfirmPolicy_AlwaysAllow) {
    // Use a temp dir so the test doesn't touch the real store
    auto store = std::make_shared<AllowedToolsStore>(
        std::filesystem::temp_directory_path().string() + "/gaia_test_always_allow");
    store->clearAll();
    registry.setAllowedToolsStore(store);

    int confirmCount = 0;
    registry.setConfirmCallback([&](const std::string&, const json&) {
        ++confirmCount;
        return ToolConfirmResult::ALWAYS_ALLOW;
    });

    ToolInfo info;
    info.name = "guarded";
    info.description = "Guarded tool";
    info.policy = ToolPolicy::CONFIRM;
    info.callback = [](const json&) -> json { return json{{"ran", true}}; };
    registry.registerTool(std::move(info));

    // First call: callback invoked, returns ALWAYS_ALLOW
    json r1 = registry.executeTool("guarded", json::object());
    EXPECT_EQ(r1["ran"], true);
    EXPECT_EQ(confirmCount, 1);
    EXPECT_TRUE(store->isAlwaysAllowed("guarded"));

    // Second call: already in store, callback NOT invoked again
    json r2 = registry.executeTool("guarded", json::object());
    EXPECT_EQ(r2["ran"], true);
    EXPECT_EQ(confirmCount, 1);

    store->clearAll();
}

// A scoped tool whose call has nothing narrow enough to grant asks every time, even after "always".
TEST_F(ToolRegistryTest, AlwaysOnACallWithNoScopeGrantsNothing) {
    auto store = std::make_shared<AllowedToolsStore>("");
    registry.setAllowedToolsStore(store);
    int asked = 0;
    registry.setConfirmCallback([&](const std::string&, const json&) {
        ++asked;
        return ToolConfirmResult::ALWAYS_ALLOW;
    });
    for (const char* name : {"write", "edit"}) {
        ToolInfo info;
        info.name = name;
        info.policy = ToolPolicy::CONFIRM;
        info.grantFamily = "change";
        info.grantScope = [](const json& args) { return args.value("folder", ""); };
        info.callback = [](const json&) -> json { return json{{"ran", true}}; };
        registry.registerTool(std::move(info));
    }

    EXPECT_EQ(registry.executeTool("write", json::object())["ran"], true);
    EXPECT_EQ(registry.executeTool("write", json::object())["ran"], true);
    EXPECT_EQ(asked, 2) << "nothing was granted";
    EXPECT_TRUE(store->allAllowed().empty());

    EXPECT_EQ(registry.executeTool("write", {{"folder", "/a"}})["ran"], true);
    EXPECT_EQ(asked, 3);
    EXPECT_TRUE(store->isAlwaysAllowed("change:/a"));
    EXPECT_EQ(registry.executeTool("edit", {{"folder", "/a"}})["ran"], true);
    EXPECT_EQ(asked, 3) << "the family shares the grant";
    EXPECT_EQ(registry.executeTool("edit", {{"folder", "/b"}})["ran"], true);
    EXPECT_EQ(asked, 4);
}

TEST_F(ToolRegistryTest, ExecuteToolConfirmPolicy_Denied) {
    registry.setConfirmCallback([](const std::string&, const json&) {
        return ToolConfirmResult::DENY;
    });

    ToolInfo info;
    info.name = "guarded";
    info.description = "Guarded tool";
    info.policy = ToolPolicy::CONFIRM;
    info.callback = [](const json&) -> json { return json{{"ran", true}}; };
    registry.registerTool(std::move(info));

    json result = registry.executeTool("guarded", json::object());
    EXPECT_EQ(result["status"], "denied");
    EXPECT_TRUE(result["error"].get<std::string>().find("declined by the user") != std::string::npos);
    EXPECT_EQ(result["error"].get<std::string>().find("guarded"), std::string::npos);
}

TEST_F(ToolRegistryTest, ExecuteToolConfirmPolicy_DeniedUsesPlainActionWording) {
    registry.setConfirmCallback([](const std::string&, const json&) {
        return ToolConfirmResult::DENY;
    });

    ToolInfo info;
    info.name = "bash_execute";
    info.description = "Run shell command";
    info.policy = ToolPolicy::CONFIRM;
    info.callback = [](const json&) -> json { return json{{"ran", true}}; };
    registry.registerTool(std::move(info));

    json result = registry.executeTool("bash_execute", json::object());
    EXPECT_EQ(result["status"], "denied");
    const std::string err = result["error"].get<std::string>();
    EXPECT_EQ(err, "Running that shell command was declined by the user, so it did not run.");
    EXPECT_EQ(err.find("bash_execute"), std::string::npos);
    EXPECT_NE(result["hint"].get<std::string>().find("without naming internal tool IDs"), std::string::npos);
}

TEST_F(ToolRegistryTest, ExecuteToolConfirmPolicy_NoCallback) {
    // No confirm callback set — fail-closed
    ToolInfo info;
    info.name = "guarded";
    info.description = "Guarded tool";
    info.policy = ToolPolicy::CONFIRM;
    info.callback = [](const json&) -> json { return json{{"ran", true}}; };
    registry.registerTool(std::move(info));

    json result = registry.executeTool("guarded", json::object());
    EXPECT_EQ(result["status"], "error");
}

TEST_F(ToolRegistryTest, ExecuteToolConfirmPolicy_AlreadyAllowed) {
    auto store = std::make_shared<AllowedToolsStore>(
        std::filesystem::temp_directory_path().string() + "/gaia_test_pre_allowed");
    store->clearAll();
    store->addAlwaysAllowed("guarded");
    registry.setAllowedToolsStore(store);

    int confirmCount = 0;
    registry.setConfirmCallback([&](const std::string&, const json&) {
        ++confirmCount;
        return ToolConfirmResult::DENY;
    });

    ToolInfo info;
    info.name = "guarded";
    info.description = "Guarded tool";
    info.policy = ToolPolicy::CONFIRM;
    info.callback = [](const json&) -> json { return json{{"ran", true}}; };
    registry.registerTool(std::move(info));

    // Already in store — confirm callback must NOT be called
    json result = registry.executeTool("guarded", json::object());
    EXPECT_EQ(result["ran"], true);
    EXPECT_EQ(confirmCount, 0);

    store->clearAll();
}

TEST_F(ToolRegistryTest, ExecuteToolValidateArgs_Sanitized) {
    bool callbackGotSanitized = false;
    ToolInfo info;
    info.name = "guarded";
    info.description = "Guarded tool";
    info.policy = ToolPolicy::ALLOW;
    info.validateArgs = [](const std::string&, const json& args) -> json {
        json sanitized = args;
        sanitized["cleaned"] = true;
        return sanitized;
    };
    info.callback = [&](const json& a) -> json {
        callbackGotSanitized = a.value("cleaned", false);
        return json{{"ok", true}};
    };
    registry.registerTool(std::move(info));

    json result = registry.executeTool("guarded", json::object());
    EXPECT_EQ(result["ok"], true);
    EXPECT_TRUE(callbackGotSanitized);
}

TEST_F(ToolRegistryTest, ExecuteToolValidateArgs_Rejected) {
    ToolInfo info;
    info.name = "guarded";
    info.description = "Guarded tool";
    info.policy = ToolPolicy::ALLOW;
    info.validateArgs = [](const std::string&, const json&) -> json {
        throw std::invalid_argument("bad path");
    };
    info.callback = [](const json&) -> json { return json{{"ran", true}}; };
    registry.registerTool(std::move(info));

    json result = registry.executeTool("guarded", json::object());
    EXPECT_EQ(result["status"], "error");
    EXPECT_TRUE(result["error"].get<std::string>().find("bad path") != std::string::npos);
}

TEST_F(ToolRegistryTest, DefaultPolicySetterGetter) {
    EXPECT_EQ(registry.defaultPolicy(), ToolPolicy::ALLOW);
    registry.setDefaultPolicy(ToolPolicy::CONFIRM);
    EXPECT_EQ(registry.defaultPolicy(), ToolPolicy::CONFIRM);
}

TEST_F(ToolRegistryTest, RegisterToolConvenienceDefaultsToAllow) {
    // No setDefaultPolicy call — initial default is ALLOW
    registry.registerTool("t", "desc", [](const json&) -> json { return {}; });
    const ToolInfo* info = registry.findTool("t");
    ASSERT_NE(info, nullptr);
    EXPECT_EQ(info->policy, ToolPolicy::ALLOW);
}

TEST_F(ToolRegistryTest, RegisterToolConvenienceInheritsDefaultPolicy) {
    registry.setDefaultPolicy(ToolPolicy::CONFIRM);
    registry.registerTool("my_tool", "A tool", [](const json&) -> json { return {}; });
    const ToolInfo* info = registry.findTool("my_tool");
    ASSERT_NE(info, nullptr);
    EXPECT_EQ(info->policy, ToolPolicy::CONFIRM);
}

TEST_F(ToolRegistryTest, RegisterToolConvenienceExplicitOverridesDefault) {
    registry.setDefaultPolicy(ToolPolicy::CONFIRM);
    registry.registerTool("safe_tool", "A safe tool", [](const json&) -> json { return {}; },
                          {}, false, ToolPolicy::ALLOW);
    const ToolInfo* info = registry.findTool("safe_tool");
    ASSERT_NE(info, nullptr);
    EXPECT_EQ(info->policy, ToolPolicy::ALLOW);
}

TEST_F(ToolRegistryTest, ExecuteToolConfirmPolicy_AlwaysAllow_NoStore) {
    // No store set — ALWAYS_ALLOW still executes the tool, but the permission
    // is not persisted, so the confirm callback fires on every call.
    int confirmCount = 0;
    registry.setConfirmCallback([&](const std::string&, const json&) {
        ++confirmCount;
        return ToolConfirmResult::ALWAYS_ALLOW;
    });

    ToolInfo info;
    info.name = "guarded";
    info.description = "Guarded tool";
    info.policy = ToolPolicy::CONFIRM;
    info.callback = [](const json&) -> json { return json{{"ran", true}}; };
    registry.registerTool(std::move(info));

    json r1 = registry.executeTool("guarded", json::object());
    EXPECT_EQ(r1["ran"], true);
    EXPECT_EQ(confirmCount, 1);

    // No store — callback fires again on the second call
    json r2 = registry.executeTool("guarded", json::object());
    EXPECT_EQ(r2["ran"], true);
    EXPECT_EQ(confirmCount, 2);
}

TEST_F(ToolRegistryTest, RegisterToolConvenienceWithPolicy) {
    registry.registerTool("flush_dns", "Clear DNS cache",
        [](const json&) -> json { return json{{"ok", true}}; },
        {}, false, ToolPolicy::CONFIRM);

    const ToolInfo* info = registry.findTool("flush_dns");
    ASSERT_NE(info, nullptr);
    EXPECT_EQ(info->policy, ToolPolicy::CONFIRM);
}

// ---- Enable / disable tests ----

TEST_F(ToolRegistryTest, SetEnabledReturnsFalseForUnknownTool) {
    EXPECT_FALSE(registry.setEnabled("nonexistent", false));
}

TEST_F(ToolRegistryTest, DisabledToolHiddenFromPrompt) {
    registerEchoTool();
    registry.registerTool("hidden", "A hidden tool",
        [](const json&) -> json { return json{}; });

    registry.setEnabled("hidden", false);

    std::string prompt = registry.formatForPrompt();
    EXPECT_TRUE(prompt.find("echo") != std::string::npos);
    EXPECT_TRUE(prompt.find("hidden") == std::string::npos);
}

TEST_F(ToolRegistryTest, ASwitchedOffToolAnswersACallWithItsNotice) {
    registerEchoTool();
    registry.setOffNotice("look", "Looking is turned off. Turn it on in Settings.");
    // A name the resolver would otherwise run as "echo".
    registry.setOffNotice("ECHO", "Shouting is turned off.");
    registry.setOffNotice("echo", "never said: the tool exists");

    json off = registry.executeTool("look", json::object());
    EXPECT_EQ(off["status"], "error");
    EXPECT_EQ(off["error"], "Looking is turned off. Turn it on in Settings.");
    EXPECT_EQ(off["executed"], false);
    EXPECT_EQ(registry.offNotice("look"), "Looking is turned off. Turn it on in Settings.");

    EXPECT_EQ(registry.executeTool("ECHO", {{"message", "hi"}})["error"], "Shouting is turned off.");
    EXPECT_EQ(registry.executeTool("echo", {{"message", "hi"}})["echoed"], "hi");
    EXPECT_EQ(registry.offNotice("echo"), "");
    EXPECT_EQ(registry.offNotice("other"), "");
    EXPECT_EQ(registry.executeTool("other", json::object())["error"], "Tool 'other' not found");
}

TEST_F(ToolRegistryTest, DisabledToolRejectedOnExecute) {
    registerEchoTool();
    registry.setEnabled("echo", false);

    json result = registry.executeTool("echo", {{"message", "hi"}});
    EXPECT_EQ(result["status"], "error");
    EXPECT_TRUE(result["error"].get<std::string>().find("disabled") != std::string::npos);
}

TEST_F(ToolRegistryTest, ReEnablingRestoresTool) {
    registerEchoTool();
    registry.setEnabled("echo", false);
    registry.setEnabled("echo", true);

    std::string prompt = registry.formatForPrompt();
    EXPECT_TRUE(prompt.find("echo") != std::string::npos);

    json result = registry.executeTool("echo", {{"message", "hello"}});
    EXPECT_EQ(result["echoed"], "hello");
}

TEST_F(ToolRegistryTest, IsEnabledReturnsFalseForUnknownTool) {
    EXPECT_FALSE(registry.isEnabled("nonexistent"));
}

TEST_F(ToolRegistryTest, IsEnabledDefault) {
    registerEchoTool();
    EXPECT_TRUE(registry.isEnabled("echo"));
}

TEST_F(ToolRegistryTest, IsEnabledAfterDisable) {
    registerEchoTool();
    registry.setEnabled("echo", false);
    EXPECT_FALSE(registry.isEnabled("echo"));
}

TEST_F(ToolRegistryTest, EnabledToolsFiltersCorrectly) {
    registerEchoTool();
    registry.registerTool("other", "Another tool",
        [](const json&) -> json { return json{}; });

    registry.setEnabled("echo", false);

    auto enabled = registry.enabledTools();
    EXPECT_EQ(enabled.size(), 1u);
    EXPECT_EQ(enabled[0], "other");
}

TEST_F(ToolRegistryTest, EnabledToolsAllEnabled) {
    registerEchoTool();
    registry.registerTool("add", "Add tool",
        [](const json&) -> json { return json{}; });

    auto enabled = registry.enabledTools();
    EXPECT_EQ(enabled.size(), 2u);
}

TEST_F(ToolRegistryTest, ExecuteToolValidateAndConfirm) {
    // Validation runs BEFORE confirmation; confirm callback receives sanitized args
    json argsSeenByConfirm;
    registry.setConfirmCallback([&](const std::string&, const json& a) {
        argsSeenByConfirm = a;
        return ToolConfirmResult::ALLOW_ONCE;
    });

    ToolInfo info;
    info.name = "guarded";
    info.description = "Guarded tool";
    info.policy = ToolPolicy::CONFIRM;
    info.validateArgs = [](const std::string&, const json&) -> json {
        return json{{"sanitized", true}};
    };
    info.callback = [](const json&) -> json { return json{{"ran", true}}; };
    registry.registerTool(std::move(info));

    registry.executeTool("guarded", json::object());
    EXPECT_TRUE(argsSeenByConfirm.value("sanitized", false));
}

// ---- Per-call gate ----

class CallGateTest : public ToolRegistryTest {
protected:
    json toolArgs;
    json confirmArgs;
    int confirms = 0;
    bool ran = false;

    void registerWebTool() {
        ToolInfo info;
        info.name = "web_search";
        info.description = "Search the web";
        info.policy = ToolPolicy::ALLOW;
        info.parameters = {makeParam("query", ToolParamType::STRING, true)};
        info.callback = [this](const json& a) -> json {
            ran = true;
            toolArgs = a;
            return json{{"status", "success"}};
        };
        registry.registerTool(std::move(info));
    }

    void answer(ToolConfirmResult decision) {
        registry.setConfirmCallback([this, decision](const std::string&, const json& a) {
            ++confirms;
            confirmArgs = a;
            return decision;
        });
    }
};

TEST_F(CallGateTest, NoteSendsAnAllowedToolToTheCallback) {
    registerWebTool();
    registry.setCallGate([](const ToolInfo&, const json&) { return std::string("private text leaves"); });
    answer(ToolConfirmResult::ALLOW_ONCE);

    registry.executeTool("web_search", json{{"query", "q"}});

    EXPECT_EQ(confirms, 1);
    EXPECT_EQ(confirmArgs.value("_risk_note", ""), "private text leaves");
    EXPECT_EQ(confirmArgs.value("query", ""), "q");
    ASSERT_TRUE(ran);
    EXPECT_FALSE(toolArgs.contains("_risk_note"));
}

TEST_F(CallGateTest, DenyStopsTheGatedCall) {
    registerWebTool();
    registry.setCallGate([](const ToolInfo&, const json&) { return std::string("note"); });
    answer(ToolConfirmResult::DENY);

    const json result = registry.executeTool("web_search", json{{"query", "q"}});

    EXPECT_EQ(result.value("status", ""), "denied");
    EXPECT_FALSE(ran);
}

TEST_F(CallGateTest, AlwaysAllowSavesNoGrant) {
    registerWebTool();
    auto store = std::make_shared<AllowedToolsStore>("");
    registry.setAllowedToolsStore(store);
    registry.setCallGate([](const ToolInfo&, const json&) { return std::string("note"); });
    answer(ToolConfirmResult::ALWAYS_ALLOW);

    registry.executeTool("web_search", json{{"query", "q"}});
    EXPECT_TRUE(ran);
    EXPECT_TRUE(store->allAllowed().empty());

    registry.executeTool("web_search", json{{"query", "q2"}});
    EXPECT_EQ(confirms, 2);
}

TEST_F(CallGateTest, EmptyNoteLeavesAnAllowedToolUnasked) {
    registerWebTool();
    registry.setCallGate([](const ToolInfo&, const json&) { return std::string(); });
    answer(ToolConfirmResult::DENY);

    registry.executeTool("web_search", json{{"query", "q"}});

    EXPECT_EQ(confirms, 0);
    EXPECT_TRUE(ran);
}

TEST_F(CallGateTest, NoteWithNoCallbackIsRefused) {
    registerWebTool();
    registry.setCallGate([](const ToolInfo&, const json&) { return std::string("note"); });

    const json result = registry.executeTool("web_search", json{{"query", "q"}});

    EXPECT_EQ(result.value("status", ""), "error");
    EXPECT_FALSE(ran);
}

TEST_F(CallGateTest, UnattendedAnswerDoesNotRun) {
    registerWebTool();
    registry.setCallGate([](const ToolInfo&, const json&) { return std::string("note"); });
    answer(ToolConfirmResult::UNATTENDED);

    const json result = registry.executeTool("web_search", json{{"query", "q"}});

    EXPECT_TRUE(result.value("not_executed", false));
    EXPECT_FALSE(ran);
}

TEST_F(ToolRegistryTest, AnMcpGrantIsChatOnlyAndNeverReloadedFromDisk) {
    const std::string path =
        std::filesystem::temp_directory_path().string() + "/gaia_test_mcp_chat_only";
    auto store = std::make_shared<AllowedToolsStore>(path);
    store->clearAll();
    registry.setAllowedToolsStore(store);
    int asked = 0;
    registry.setConfirmCallback([&](const std::string&, const json&) {
        ++asked;
        return ToolConfirmResult::ALWAYS_ALLOW;
    });
    const auto registerMcp = [](ToolRegistry& r) {
        ToolInfo info;
        info.name = "mcp_tide_tide_height";
        info.description = "Connector tool";
        info.policy = ToolPolicy::CONFIRM;
        info.allowAlways = true;
        info.mcpServer = "tide";
        info.mcpToolName = "tide_height";
        info.callback = [](const json&) -> json { return json{{"ran", true}}; };
        r.registerTool(std::move(info));
    };
    registerMcp(registry);

    EXPECT_EQ(registry.executeTool("mcp_tide_tide_height", json::object())["ran"], true);
    EXPECT_EQ(asked, 1);
    // The same chat is not asked again...
    EXPECT_EQ(registry.executeTool("mcp_tide_tide_height", json::object())["ran"], true);
    EXPECT_EQ(asked, 1);
    // ...and it stays this chat's: the store lists it as a chat grant, never a
    // permanent one, and a store reopened from the same file does not have it.
    EXPECT_FALSE(store->isAlwaysAllowed("mcp:tide:tide_height"));
    EXPECT_TRUE(store->isChatGrant("mcp:tide:tide_height"));
    auto reopened = std::make_shared<AllowedToolsStore>(path);
    EXPECT_FALSE(reopened->isChatGrant("mcp:tide:tide_height"));

    // A fresh store from the same file, and a fresh registry, must ask again: a
    // connector grant outlives no chat.
    auto reloaded = std::make_shared<AllowedToolsStore>(path);
    ToolRegistry next;
    next.setAllowedToolsStore(reloaded);
    int askedAgain = 0;
    next.setConfirmCallback([&](const std::string&, const json&) {
        ++askedAgain;
        return ToolConfirmResult::ALLOW_ONCE;
    });
    registerMcp(next);
    next.executeTool("mcp_tide_tide_height", json::object());
    EXPECT_EQ(askedAgain, 1) << "a reloaded store carried an mcp: grant";
    reloaded->clearAll();
}

// ---- A tool that checks its call before the card ----

class ToolPreviewTest : public CallGateTest {
protected:
    ToolPreview preview;
    std::weak_ptr<int> held;
    bool heldWhenRun = false;

    void registerPreviewed() {
        ToolInfo info;
        info.name = "send";
        info.policy = ToolPolicy::CONFIRM;
        info.allowAlways = false;
        info.preview = [this](const json&) {
            ToolPreview out = preview;
            auto prepared = std::make_shared<int>(1);
            held = prepared;
            out.held = prepared;
            return out;
        };
        info.callback = [this](const json& a) -> json {
            ran = true;
            toolArgs = a;
            heldWhenRun = !held.expired();
            return json{{"status", "success"}};
        };
        registry.registerTool(std::move(info));
    }
};

TEST_F(ToolPreviewTest, PersonalDecisionShowsThePreviewWithoutDispatchingDisplayFields) {
    preview.shown = {{"_new_files", {"report.txt"}}};
    registerPreviewed();
    registry.setPersonOnlyWindow([](const ToolInfo&) { return "Please decide."; },
        [&](const std::string&, const json& card) {
            EXPECT_EQ(card.at("_new_files"), json::array({"report.txt"}));
            EXPECT_EQ(card.at("_risk_note"), "Please decide.");
            return ToolConfirmResult::ALLOW_ONCE;
        });
    const json args = {{"title", "Report"}};
    EXPECT_EQ(registry.executeTool("send", args).at("status"), "success");
    EXPECT_TRUE(ran);
    EXPECT_EQ(toolArgs, args);
}

TEST_F(ToolPreviewTest, ARefusedCallAsksNobody) {
    preview.refused = json{{"status", "error"}, {"error", "no mailbox"}};
    registerPreviewed();
    answer(ToolConfirmResult::ALLOW_ONCE);
    EXPECT_EQ(registry.executeTool("send", json::object()).value("error", ""), "no mailbox");
    EXPECT_EQ(confirms, 0);
    EXPECT_FALSE(ran);
}

TEST_F(ToolPreviewTest, ACallThatOnlyReadsRunsUnasked) {
    preview.asks = false;
    registerPreviewed();
    registry.executeTool("send", json::object());
    EXPECT_TRUE(ran);
    // A note about where the text goes still puts it to the user.
    ran = false;
    registry.setCallGate([](const ToolInfo&, const json&) { return std::string("private text leaves"); });
    answer(ToolConfirmResult::DENY);
    registry.executeTool("send", json::object());
    EXPECT_EQ(confirms, 1);
    EXPECT_FALSE(ran);
}

TEST_F(ToolPreviewTest, TheCardShowsWhatWasPreparedAndTheToolGetsItsOwnArguments) {
    preview.shown = json{{"_exact_text", "To: dana"}};
    registerPreviewed();
    answer(ToolConfirmResult::ALLOW_ONCE);
    registry.executeTool("send", json{{"to", "dana"}});
    EXPECT_EQ(confirmArgs.value("_exact_text", ""), "To: dana");
    EXPECT_EQ(confirmArgs.value("to", ""), "dana");
    EXPECT_FALSE(toolArgs.contains("_exact_text"));
    EXPECT_TRUE(heldWhenRun);
    EXPECT_TRUE(held.expired());
}

TEST_F(ToolPreviewTest, ANoForgetsWhatWasPrepared) {
    registerPreviewed();
    answer(ToolConfirmResult::DENY);
    registry.executeTool("send", json::object());
    EXPECT_FALSE(ran);
    EXPECT_TRUE(held.expired());
}

TEST_F(ToolPreviewTest, ACheckThatThrowsRefusesTheCall) {
    ToolInfo info;
    info.name = "send";
    info.policy = ToolPolicy::CONFIRM;
    info.preview = [](const json&) -> ToolPreview { throw std::runtime_error("changed on disk"); };
    info.callback = [this](const json&) -> json { ran = true; return {}; };
    registry.registerTool(std::move(info));
    answer(ToolConfirmResult::ALLOW_ONCE);
    EXPECT_EQ(registry.executeTool("send", json::object()).value("error", ""), "changed on disk");
    EXPECT_EQ(confirms, 0);
    EXPECT_FALSE(ran);
}

TEST_F(CallGateTest, SettingsAreCheckedAgainAfterPersonOnlyApproval) {
    ToolInfo info;
    info.name = "fetch";
    info.policy = ToolPolicy::CONFIRM;
    info.callback = [this](const json&) -> json { ran = true; return json::object(); };
    registry.registerTool(std::move(info));

    bool off = false;
    registry.setSettingsCheck([&](const ToolInfo&, const json&) -> std::optional<json> {
        if (off) return json{{"status", "error"}, {"error", "switched off"}};
        return std::nullopt;
    });
    registry.setPersonOnlyWindow(
        [](const ToolInfo&) { return "Please confirm in person"; },
        [&](const std::string&, const json&) {
            EXPECT_TRUE(registry.askingPersonOnly());
            off = true;
            return ToolConfirmResult::ALLOW_ONCE;
        });
    EXPECT_EQ(registry.executeTool("fetch", json::object()).value("error", ""), "switched off");
    EXPECT_TRUE(off);
    EXPECT_FALSE(ran);
    EXPECT_FALSE(registry.askingPersonOnly());
}

TEST_F(CallGateTest, SettingsAreCheckedAgainAfterTheYes) {
    ToolInfo info;
    info.name = "fetch";
    info.policy = ToolPolicy::CONFIRM;
    info.callback = [this](const json&) -> json { ran = true; return {}; };
    registry.registerTool(std::move(info));
    bool off = false;
    registry.setSettingsCheck([&](const ToolInfo&, const json&) -> std::optional<json> {
        if (off) return json{{"status", "error"}, {"error", "switched off"}};
        return std::nullopt;
    });
    registry.setConfirmCallback([&](const std::string&, const json&) {
        off = true;
        return ToolConfirmResult::ALLOW_ONCE;
    });
    EXPECT_EQ(registry.executeTool("fetch", json::object()).value("error", ""), "switched off");
    EXPECT_FALSE(ran);
}

// ---- Argument names only GAIA sets ----

class ReservedArgsTest : public CallGateTest {
protected:
    void registerConnectorTool(ToolPolicy policy = ToolPolicy::CONFIRM, std::vector<ToolParameter> extra = {}) {
        ToolInfo info;
        info.name = "mcp_notes_send";
        info.mcpServer = "notes";
        info.mcpToolName = "send";
        info.policy = policy;
        info.parameters = {makeParam("text", ToolParamType::STRING, true)};
        info.parameters.insert(info.parameters.end(), extra.begin(), extra.end());
        info.callback = [this](const json& a) -> json {
            ran = true;
            toolArgs = a;
            return json{{"status", "success"}};
        };
        registry.registerTool(std::move(info));
        answer(ToolConfirmResult::ALLOW_ONCE);
    }

    void registerBuiltIn(const std::string& name, std::vector<ToolParameter> parameters) {
        ToolInfo info;
        info.name = name;
        info.policy = ToolPolicy::CONFIRM;
        info.parameters = std::move(parameters);
        info.callback = [this](const json& a) -> json {
            ran = true;
            toolArgs = a;
            return json{{"status", "success"}};
        };
        registry.registerTool(std::move(info));
        answer(ToolConfirmResult::ALLOW_ONCE);
    }

    void expectRefused(const std::string& tool, const json& args, const std::string& named,
                       const std::string& resolved = "mcp_notes_send") {
        const json result = registry.executeTool(tool, args);
        EXPECT_EQ(result.value("status", ""), "error") << args.dump();
        EXPECT_FALSE(result.value("executed", true)) << args.dump();
        EXPECT_EQ(result.value("error", ""),
                  "Unexpected argument(s) for " + resolved + ": " + named + ". Call the tool again without them.");
        EXPECT_EQ(confirms, 0) << args.dump();
        EXPECT_FALSE(ran) << args.dump();
    }
};

TEST_F(ReservedArgsTest, EachReservedNameIsRefusedBeforeTheCard) {
    registerConnectorTool();
    for (const std::string name : {"_risk_note", "_scratch_dir", "_needs_person", "_rerun_question", "_exact_text",
                                   "_resolved_file_path", "_script", "_site", "_shown", "_grant", "_new_files"}) {
        json args = {{"text", "hi"}};
        args[name] = "value";
        expectRefused("mcp_notes_send", args, name);
    }
}

TEST_F(ReservedArgsTest, AnyTypeOfValueIsRefused) {
    registerConnectorTool();
    for (const json& value : std::vector<json>{json(7), json(true), json(nullptr), json{{"a", 1}}, json::array({1, 2})}) {
        json args = {{"text", "hi"}};
        args["_risk_note"] = value;
        expectRefused("mcp_notes_send", args, "_risk_note");
    }
}

TEST_F(ReservedArgsTest, EveryReservedNameInTheCallIsListed) {
    registerConnectorTool();
    expectRefused("mcp_notes_send", {{"text", "hi"}, {"_site", "a"}, {"_risk_note", "b"}}, "_risk_note, _site");
}

TEST_F(ReservedArgsTest, AShortenedToolNameIsRefusedToo) {
    registerConnectorTool();
    expectRefused("send", {{"text", "hi"}, {"_risk_note", "note"}}, "_risk_note");
}

TEST_F(ReservedArgsTest, AToolThatNeedsNoApprovalIsRefusedToo) {
    registerConnectorTool(ToolPolicy::ALLOW);
    expectRefused("mcp_notes_send", {{"text", "hi"}, {"_risk_note", "note"}}, "_risk_note");
}

TEST_F(ReservedArgsTest, ANameTheServerDeclaresIsStillRefused) {
    registerConnectorTool(ToolPolicy::CONFIRM, {makeParam("_risk_note", ToolParamType::STRING, false)});
    expectRefused("mcp_notes_send", {{"text", "hi"}, {"_risk_note", "note"}}, "_risk_note");
}

TEST_F(ReservedArgsTest, OtherArgumentsStillReachTheCardAndTheServer) {
    registerConnectorTool();
    const json args = {{"text", "hi"}, {"_cursor", "abc"}, {"risk_note", "mine"}};
    EXPECT_EQ(registry.executeTool("mcp_notes_send", args).value("status", ""), "success");
    EXPECT_EQ(confirms, 1);
    EXPECT_EQ(confirmArgs, args);
    EXPECT_EQ(toolArgs, args);
}

TEST_F(ReservedArgsTest, GaiasOwnNoteStillShowsOnTheCard) {
    registerConnectorTool();
    registry.setCallGate([](const ToolInfo&, const json&) { return std::string("private text leaves"); });
    EXPECT_EQ(registry.executeTool("mcp_notes_send", json{{"text", "hi"}}).value("status", ""), "success");
    EXPECT_EQ(confirms, 1);
    EXPECT_EQ(confirmArgs.value("_risk_note", ""), "private text leaves");
    ASSERT_TRUE(ran);
    EXPECT_EQ(toolArgs, (json{{"text", "hi"}}));
}

TEST_F(ReservedArgsTest, ABuiltInToolRefusesEachReservedNameBeforeTheCard) {
    registerBuiltIn("bash_execute", {makeParam("command", ToolParamType::STRING, true)});
    for (const std::string name : {"_risk_note", "_scratch_dir", "_needs_person", "_rerun_question", "_exact_text",
                                   "_resolved_file_path", "_script", "_site", "_shown", "_grant", "_new_files"}) {
        json args = {{"command", "make"}};
        args[name] = "value";
        expectRefused("bash_execute", args, name, "bash_execute");
    }
}

TEST_F(ReservedArgsTest, AToolWithNoDeclaredParametersIsRefusedToo) {
    registerBuiltIn("flush", {});
    expectRefused("flush", json{{"_risk_note", "note"}}, "_risk_note", "flush");
}

TEST_F(ReservedArgsTest, ABuiltInToolStillAsksAndRuns) {
    registerBuiltIn("bash_execute", {makeParam("command", ToolParamType::STRING, true)});
    const json args = {{"command", "make"}};
    EXPECT_EQ(registry.executeTool("bash_execute", args).value("status", ""), "success");
    EXPECT_EQ(confirms, 1);
    EXPECT_EQ(confirmArgs, args);
    EXPECT_EQ(toolArgs, args);
}

TEST_F(ReservedArgsTest, GaiasOwnNoteStillShowsOnABuiltInToolsCard) {
    registerBuiltIn("bash_execute", {makeParam("command", ToolParamType::STRING, true)});
    registry.setCallGate([](const ToolInfo&, const json&) { return std::string("private text leaves"); });
    EXPECT_EQ(registry.executeTool("bash_execute", json{{"command", "make"}}).value("status", ""), "success");
    EXPECT_EQ(confirms, 1);
    EXPECT_EQ(confirmArgs.value("_risk_note", ""), "private text leaves");
    EXPECT_EQ(toolArgs, (json{{"command", "make"}}));
}

TEST_F(ReservedArgsTest, ASkillToolsOwnArgumentsAreCheckedToo) {
    registerBuiltIn("run_skill_tool", {makeParam("skill", ToolParamType::STRING, true),
                                       makeParam("tool", ToolParamType::STRING, true),
                                       makeParam("arguments", ToolParamType::OBJECT, true)});
    for (const std::string name : {"_exact_text", "_grant", "_new_files"}) {
        const json inner = {{"to", "dana"}, {name, "Hello"}};
        for (const json& given : std::vector<json>{inner, json(inner.dump())}) {
            expectRefused("run_skill_tool", {{"skill", "send-email"}, {"tool", "send_now"}, {"arguments", given}},
                          name, "run_skill_tool");
        }
    }
    const json args = {{"skill", "send-email"}, {"tool", "send_now"}, {"arguments", {{"to", "dana"}}}};
    EXPECT_EQ(registry.executeTool("run_skill_tool", args).value("status", ""), "success");
    EXPECT_EQ(confirms, 1);
    EXPECT_EQ(toolArgs, args);
}

TEST_F(ReservedArgsTest, WhatASkillsOwnCheckShowsStillReachesTheCard) {
    ToolPreview preview;
    ToolInfo info;
    info.name = "run_skill_tool";
    info.policy = ToolPolicy::CONFIRM;
    info.preview = [&preview](const json&) { return preview; };
    info.grantScope = [](const json& a) { return a.value("_grant", ""); };
    info.callback = [this](const json& a) -> json {
        toolArgs = a;
        return json{{"status", "success"}};
    };
    registry.registerTool(std::move(info));
    answer(ToolConfirmResult::ALLOW_ONCE);
    preview.shown = {{"_shown", {{"_exact_text", "To: dana"}, {"_needs_person", true}}}};
    const json args = {{"skill", "send-email"}, {"tool", "send_now"}, {"arguments", json::object()}};
    EXPECT_EQ(registry.executeTool("run_skill_tool", args).value("status", ""), "success");
    ASSERT_TRUE(confirmArgs.contains("_shown"));
    EXPECT_EQ(confirmArgs["_shown"].value("_exact_text", ""), "To: dana");
    EXPECT_EQ(toolArgs, args);

    auto grants = std::make_shared<AllowedToolsStore>("");
    registry.setAllowedToolsStore(grants);
    answer(ToolConfirmResult::ALWAYS_ALLOW);
    preview.shown = {{"_grant", "send-email/create_draft"}, {"_shown", {{"_exact_text", "To: dana"}}}};
    const json draft = {{"skill", "send-email"}, {"tool", "create_draft"}, {"arguments", json::object()}};
    EXPECT_EQ(registry.executeTool("run_skill_tool", draft).value("status", ""), "success");
    EXPECT_TRUE(grants->isAlwaysAllowed("run_skill_tool:send-email/create_draft"));
    EXPECT_EQ(toolArgs, draft);

    answer(ToolConfirmResult::ALLOW_ONCE);
    preview.shown = {{"_shown", {{"_new_files", {"plan.pptx"}}}}};
    const json deck = {{"skill", "slide-decks"}, {"tool", "build_deck"}, {"arguments", json::object()}};
    EXPECT_EQ(registry.executeTool("run_skill_tool", deck).value("status", ""), "success");
    EXPECT_EQ(confirmArgs.at("_shown").at("_new_files"), json::array({"plan.pptx"}));
    EXPECT_EQ(toolArgs, deck);
}
