// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Every tool a loaded skill's text names can be called and found, and each spelling of
// the call reaches the checks, the card and the record as one run_skill_tool call.

#include <gtest/gtest.h>

#include <gaia/agent.h>
#include <gaia/skill_library.h>
#include <gaia/tool_registry.h>

#include <algorithm>
#include <cctype>
#include <filesystem>
#include <fstream>
#include <memory>
#include <optional>
#include <string>
#include <utility>
#include <vector>

#include "../agents/gaiacpp/tool_search.h"
#include "support/mock_llm_server.h"
#include "support/unique_temp.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

const std::string kSkillTool = "run_skill_tool";

ToolInfo plainTool(const std::string& name) {
    ToolInfo info;
    info.name = name;
    info.callback = [name](const json&) { return json{{"status", "success"}, {"ran", name}}; };
    return info;
}

/// run_skill_tool with a card and a saved permission per skill tool, as the real one has.
ToolInfo runSkillTool(std::vector<json>* ran = nullptr) {
    ToolInfo info = plainTool(kSkillTool);
    info.parameters = {{"skill", ToolParamType::STRING, true, ""},
                       {"tool", ToolParamType::STRING, true, ""},
                       {"arguments", ToolParamType::OBJECT, true, ""}};
    info.policy = ToolPolicy::CONFIRM;
    info.grantScope = [](const json& a) { return a.value("_grant", ""); };
    info.preview = [](const json& a) {
        ToolPreview preview;
        preview.shown = {{"_grant", a.at("skill").get<std::string>() + "/" + a.at("tool").get<std::string>()}};
        return preview;
    };
    info.callback = [ran](const json& a) {
        if (ran) ran->push_back(a);
        return json{{"status", "success"}};
    };
    return info;
}

class SkillToolCalls : public ::testing::Test {
protected:
    void SetUp() override {
        root_ = fs::temp_directory_path() / testsupport::perProcess("gaia-skill-tool-calls");
        fs::remove_all(root_);
        writeSkill("office", "check_book");
        writeSkill("closed", "never_open");
        lib_ = std::make_unique<SkillLibrary>(std::vector<SkillRoot>{{"agent-bundled", root_.u8string()}});
        lib_->registerTools(reg_);
        reg_.registerTool(runSkillTool(&ran_));
        reg_.registerTool(callToolTool(reg_));
        reg_.setListed(kSkillTool, false);
    }
    void TearDown() override {
        std::error_code ec;
        fs::remove_all(root_, ec);
    }

    void writeSkill(const std::string& name, const std::string& tool) {
        fs::create_directories(root_ / name);
        std::ofstream(root_ / name / "SKILL.md") << "---\nname: " << name << "\ndescription: Demo.\nmetadata:\n  gaia:\n"
                                                 << "    tools:\n      - name: " << tool
                                                 << "\n        description: Recalculate a workbook.\n"
                                                 << "        parameters:\n          path: {type: string, required: true}\n"
                                                 << "          limit: {type: integer}\n          sheets: {type: array}\n"
                                                 << "---\n\nBody.\n";
    }

    std::string open(const std::string& name) {
        const json out = reg_.executeTool("load_skill", {{"name", name}});
        EXPECT_EQ(out.value("status", ""), "success") << out.dump();
        return out.value("instructions", "");
    }

    /// What dispatch turns the model's call into.
    std::pair<std::string, json> dispatched(std::string name, json args) const {
        reg_.canonicalizeCall(name, args);
        return {name, args};
    }

    static std::vector<std::pair<std::string, json>> spellings(const std::string& skill, const std::string& tool,
                                                               const json& args) {
        std::string upper = tool;
        upper[0] = static_cast<char>(std::toupper(static_cast<unsigned char>(upper[0])));
        const std::string full = skill + "/" + tool;
        return {{tool, args},
                {upper, args},
                {full, args},
                {"call_tool", {{"name", tool}, {"arguments", args}}},
                {"call_tool", {{"name", full}, {"arguments", args}}},
                {"call_tool", {{"name", full}, {"arguments", args.dump()}}}};
    }

    fs::path root_;
    ToolRegistry reg_;
    std::vector<json> ran_;
    std::unique_ptr<SkillLibrary> lib_;
};

const json kArgs = {{"path", "a.xlsx"}};
const json kCanonical = {{"skill", "office"}, {"tool", "check_book"}, {"arguments", kArgs}};

}  // namespace

TEST_F(SkillToolCalls, EverySpellingIsTheSameCall) {
    open("office");
    for (const auto& [name, args] : spellings("office", "check_book", kArgs)) {
        EXPECT_EQ(dispatched(name, args), std::make_pair(kSkillTool, kCanonical)) << name << " " << args.dump();
    }
    EXPECT_EQ(dispatched(kSkillTool, kCanonical), std::make_pair(kSkillTool, kCanonical));
    const json wrapped = {{"name", kSkillTool}, {"arguments", kCanonical}};
    EXPECT_EQ(dispatched("call_tool", wrapped), std::make_pair(std::string("call_tool"), wrapped));
}

TEST_F(SkillToolCalls, OpenSkillToolsFollowTheChatsRunnerSetting) {
    bool online = true;
    lib_->setToolRunnerCheck([&online] { return online; });
    open("office");
    ASSERT_EQ(dispatched("check_book", kArgs), std::make_pair(kSkillTool, kCanonical));

    online = false;
    EXPECT_TRUE(lib_->openTools().empty());
    reg_.setSettingsCheck([&online](const ToolInfo& tool, const json&) -> std::optional<json> {
        if (online || tool.name != kSkillTool) return std::nullopt;
        return json{{"status", "error"}, {"error", "the internet is off"}};
    });
    for (const auto& [name, args] : spellings("office", "check_book", kArgs)) {
        const auto call = dispatched(name, args);
        ASSERT_EQ(call, std::make_pair(kSkillTool, kCanonical)) << name;
        EXPECT_EQ(reg_.executeTool(call.first, call.second).value("error", ""), "the internet is off") << name;
    }
    EXPECT_TRUE(ran_.empty());
    EXPECT_NE(open("office").find("Internet access is off for this chat"), std::string::npos);
    online = true;
    EXPECT_EQ(dispatched("office/check_book", kArgs), std::make_pair(kSkillTool, kCanonical));
}

TEST_F(SkillToolCalls, ClearingTheRegistryDropsThePreviousSkillLookup) {
    open("office");
    ASSERT_TRUE(reg_.isSkillTool("office/check_book"));
    ASSERT_EQ(dispatched("check_book", kArgs), std::make_pair(kSkillTool, kCanonical));

    reg_.clear();
    // A new runner alone must not bring back the previous chat's open skills.
    reg_.registerTool(runSkillTool(&ran_));
    reg_.registerTool(callToolTool(reg_));
    ASSERT_TRUE(reg_.isEnabled(kSkillTool));
    for (const auto& [name, args] : spellings("office", "check_book", kArgs)) {
        EXPECT_EQ(dispatched(name, args), std::make_pair(name, args)) << name;
    }
    EXPECT_FALSE(reg_.isSkillTool("office/check_book"));
}

TEST_F(SkillToolCalls, ArgumentsGetTheTypesTheSkillDeclares) {
    open("office");
    const json typed = {{"path", "5"}, {"limit", 5}, {"sheets", {"a"}}};
    const json canonical = {{"skill", "office"}, {"tool", "check_book"}, {"arguments", typed}};
    for (const json& sent : {typed, json{{"path", "5"}, {"limit", "5"}, {"sheets", "[\"a\"]"}}}) {
        for (const auto& [name, args] : spellings("office", "check_book", sent)) {
            EXPECT_EQ(dispatched(name, args), std::make_pair(kSkillTool, canonical)) << name << " " << args.dump();
        }
    }
}

TEST_F(SkillToolCalls, CallToolWithoutArgumentsIsRefused) {
    open("office");
    for (const json& args : {json{{"name", "office/check_book"}}, json{{"name", "office/check_book"}, {"limit", 5}}}) {
        const auto call = dispatched("call_tool", args);
        EXPECT_EQ(call, std::make_pair(std::string("call_tool"), args));
        EXPECT_NE(reg_.executeTool(call.first, call.second).value("error", "").find("'arguments'"), std::string::npos);
    }
    EXPECT_TRUE(ran_.empty());
}

TEST_F(SkillToolCalls, EverySpellingShowsOneCardAndSavesOnePermission) {
    open("office");
    auto calls = spellings("office", "check_book", kArgs);
    calls.push_back({kSkillTool, kCanonical});
    calls.push_back({"call_tool", {{"name", kSkillTool}, {"arguments", kCanonical}}});
    const json card = [] {
        json shown = kCanonical;
        shown["_grant"] = "office/check_book";
        return shown;
    }();
    for (const auto& [name, args] : calls) {
        auto saved = std::make_shared<AllowedToolsStore>("");
        reg_.setAllowedToolsStore(saved);
        std::vector<std::pair<std::string, json>> cards;
        reg_.setConfirmCallback([&](const std::string& tool, const json& shown) {
            cards.emplace_back(tool, shown);
            return ToolConfirmResult::ALWAYS_ALLOW;
        });
        const auto call = dispatched(name, args);
        EXPECT_EQ(reg_.executeTool(call.first, call.second).value("status", ""), "success") << name;
        ASSERT_EQ(cards.size(), 1u) << name;
        EXPECT_EQ(cards[0], std::make_pair(kSkillTool, card)) << name;
        EXPECT_TRUE(saved->isAlwaysAllowed(kSkillTool + ":office/check_book")) << name;
        // The permission saved for one spelling covers the others.
        for (const auto& [other, otherArgs] : calls) {
            const auto again = dispatched(other, otherArgs);
            EXPECT_EQ(reg_.executeTool(again.first, again.second).value("status", ""), "success") << other;
        }
        EXPECT_EQ(cards.size(), 1u) << name;
    }
}

TEST_F(SkillToolCalls, ANoToOneSpellingIsANoToAll) {
    open("office");
    int cards = 0;
    reg_.setConfirmCallback([&](const std::string&, const json&) {
        ++cards;
        return ToolConfirmResult::DENY;
    });
    reg_.beginTurn("check it");
    for (const auto& [name, args] : spellings("office", "check_book", kArgs)) {
        const auto call = dispatched(name, args);
        EXPECT_NE(reg_.executeTool(call.first, call.second).value("status", ""), "success") << name;
    }
    EXPECT_EQ(cards, 1);
    EXPECT_TRUE(ran_.empty());
}

TEST_F(SkillToolCalls, OnlyASkillOpenInThisChatCounts) {
    for (const auto& [name, args] : spellings("office", "check_book", kArgs)) {
        EXPECT_EQ(dispatched(name, args), std::make_pair(name, args)) << "installed, not open: " << name;
    }
    open("office");
    EXPECT_EQ(dispatched("check_book", kArgs).first, kSkillTool);
    EXPECT_EQ(dispatched("never_open", kArgs).first, "never_open");
    // Only a model's call is rewritten: an API or MCP client names a registered tool.
    const auto outside = reg_.executeTool("office/check_book", kArgs);
    EXPECT_EQ(outside.value("status", ""), "error");
    EXPECT_NE(outside.value("error", "").find("Tool 'office/check_book' not found"), std::string::npos);
    EXPECT_NE(outside.value("error", "").find("call_tool: name=office/check_book"), std::string::npos);
    EXPECT_TRUE(ran_.empty());
    ASSERT_EQ(reg_.executeTool("unload_skill", {{"name", "office"}}).value("status", ""), "success");
    EXPECT_EQ(dispatched("check_book", kArgs).first, "check_book");
    EXPECT_EQ(reg_.executeTool("check_book", kArgs).value("error", ""), "Tool 'check_book' not found");
}

TEST_F(SkillToolCalls, ARealToolsNameWins) {
    open("office");
    reg_.registerTool(plainTool("check_book"));
    for (const std::string name : {"check_book", "Check_Book"}) {
        const auto call = dispatched(name, kArgs);
        EXPECT_EQ(call.first, name);
        EXPECT_EQ(reg_.executeTool(call.first, call.second).value("ran", ""), "check_book");
    }
    // Only the full name still means the skill's own.
    EXPECT_EQ(dispatched("office/check_book", kArgs), std::make_pair(kSkillTool, kCanonical));
    // A connector's tool is a real tool too, under its short name.
    reg_.removeTool("check_book");
    const auto connector = [](const std::string& server) {
        auto info = plainTool("mcp_" + server + "_check_book");
        info.mcpServer = server;
        info.mcpToolName = "check_book";
        return info;
    };
    reg_.registerTool(connector("books"));
    EXPECT_EQ(dispatched("check_book", kArgs).first, "check_book");
    EXPECT_EQ(reg_.executeTool("check_book", kArgs).value("ran", ""), "mcp_books_check_book");
    // Two connectors share the short name: still not the skill's.
    reg_.registerTool(connector("other"));
    EXPECT_EQ(dispatched("check_book", kArgs), std::make_pair(std::string("check_book"), kArgs));
    EXPECT_EQ(reg_.executeTool("check_book", kArgs).value("error", ""), "Tool 'check_book' not found");
    EXPECT_EQ(dispatched("office/check_book", kArgs), std::make_pair(kSkillTool, kCanonical));
}

TEST_F(SkillToolCalls, AGuessedBuiltInCannotDiscardTheFileWhileASkillIsOpen) {
    open("office");
    reg_.registerTool(plainTool("list_check_book"));
    const auto call = dispatched("check_book", kArgs);
    EXPECT_EQ(call, std::make_pair(std::string("check_book"), kArgs));
    const json result = reg_.executeTool(call.first, call.second);
    EXPECT_EQ(result.at("status"), "error");
    EXPECT_EQ(result.at("executed"), false);
    EXPECT_FALSE(result.contains("ran"));
    EXPECT_TRUE(ran_.empty());
    EXPECT_EQ(dispatched("office/check_book", kArgs), std::make_pair(kSkillTool, kCanonical));
}

TEST_F(SkillToolCalls, AnInstalledSkillsToolsGoByTheirFullName) {
    SkillLibrary lib({SkillRoot{"user", root_.u8string()}});
    ToolRegistry reg;
    lib.registerTools(reg);
    reg.registerTool(runSkillTool());
    reg.registerTool(callToolTool(reg));
    reg.setListed(kSkillTool, false);
    const json loaded = reg.executeTool("load_skill", {{"name", "office"}});
    ASSERT_EQ(loaded.value("status", ""), "success") << loaded.dump();
    EXPECT_NE(loaded["instructions"].get<std::string>().find("call_tool: name=office/<tool>"), std::string::npos);
    const auto hint = reg.executeTool("check_book", kArgs).value("error", "");
    EXPECT_NE(hint.find("call_tool: name=office/check_book"), std::string::npos) << hint;
    EXPECT_EQ(hint.find("run_skill_tool"), std::string::npos) << hint;
    for (const auto& [called, args] : spellings("office", "check_book", kArgs)) {
        const bool full = called.find('/') != std::string::npos || args.value("name", "").find('/') != std::string::npos;
        std::string name = called;
        json with = args;
        EXPECT_EQ(reg.canonicalizeCall(name, with), full) << called << " " << args.dump();
        EXPECT_EQ(name, full ? kSkillTool : called);
    }
}

TEST_F(SkillToolCalls, ACompactModelsHiddenBuiltinDoesNotDisableAnInstalledSkill) {
    SkillLibrary lib({SkillRoot{"user", root_.u8string()}});
    ToolRegistry reg;
    lib.registerTools(reg);
    reg.registerTool(runSkillTool(&ran_));
    reg.registerTool(plainTool("check_book"));
    reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    ASSERT_EQ(reg.executeTool("load_skill", {{"name", "office"}}).value("status", ""), "success");

    reg.setTurnLimit("check_book", ToolRegistry::TurnLimit::Model);
    EXPECT_FALSE(reg.isEnabled("check_book"));
    EXPECT_EQ(reg.executeTool("check_book", kArgs).value("status", ""), "error");
    std::string full = "office/check_book";
    json args = kArgs;
    ASSERT_TRUE(reg.canonicalizeCall(full, args));
    EXPECT_EQ(reg.executeTool(full, args).value("status", ""), "success");
    EXPECT_EQ(reg.executeTool(kSkillTool, kCanonical).value("status", ""), "success");
    EXPECT_EQ(ran_.size(), 2u);

    // An explicit switch takes precedence in either order.
    reg.setEnabled("check_book", false);
    EXPECT_EQ(reg.executeTool(full, args).value("status", ""), "error");
    reg.setTurnLimit("check_book", ToolRegistry::TurnLimit::Model);
    EXPECT_EQ(reg.executeTool(kSkillTool, kCanonical).value("status", ""), "error");
    reg.setTurnLimit("check_book", ToolRegistry::TurnLimit::Unrestricted);
    EXPECT_FALSE(reg.isEnabled("check_book"));
    EXPECT_EQ(ran_.size(), 2u);
}

TEST_F(SkillToolCalls, OneRuleForEveryWayOfCallingASkillTool) {
    open("office");
    int cards = 0;
    reg_.setConfirmCallback([&](const std::string&, const json&) {
        ++cards;
        return ToolConfirmResult::ALLOW_ONCE;
    });
    auto calls = spellings("office", "check_book", kArgs);
    calls.push_back({kSkillTool, kCanonical});
    calls.push_back({"call_tool", {{"name", kSkillTool}, {"arguments", kCanonical}}});
    const auto answered = [&](const std::string& why) {
        for (const auto& [name, args] : calls) {
            const auto call = dispatched(name, args);
            const json out = reg_.executeTool(call.first, call.second);
            EXPECT_EQ(out.value("status", ""), "error") << name;
            EXPECT_NE(out.value("error", "").find(why), std::string::npos) << name << ": " << out.dump();
        }
        const json found = searchTools(reg_, {}, "recalculate workbook", searchableSkillTools(lib_->openTools()));
        EXPECT_TRUE(found["tools"].empty()) << why << ": " << found.dump();
    };
    reg_.registerTool(plainTool("Check_Book"));
    reg_.setListed("Check_Book", false);
    reg_.setEnabled("Check_Book", false);
    answered("is disabled");
    reg_.removeTool("Check_Book");
    reg_.setOffNotice("check_book", "Books are off for this chat.");
    answered("Books are off for this chat.");
    reg_.setOffNotice("check_book", "");
    reg_.withholdTools({"check_*"}, /*requireMatch=*/false);
    answered("is not available in this session");
    EXPECT_EQ(cards, 0);
    EXPECT_TRUE(ran_.empty());
}

TEST_F(SkillToolCalls, AnAllowListNamesTheRunnerNotEachSkillTool) {
    open("office");
    reg_.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    reg_.allowOnlyTools({"load_skill", "call_tool", kSkillTool}, /*requireMatch=*/false);
    const auto call = dispatched("office/check_book", kArgs);
    EXPECT_EQ(reg_.executeTool(call.first, call.second).value("status", ""), "success");
}

TEST_F(SkillToolCalls, TheChatsOwnSwitchStillRefusesTheCall) {
    open("office");
    std::vector<std::string> asked;
    reg_.setSettingsCheck([&](const ToolInfo& tool, const json&) -> std::optional<json> {
        asked.push_back(tool.name);
        return json{{"status", "error"}, {"error", "the internet is off"}};
    });
    for (const auto& [name, args] : spellings("office", "check_book", kArgs)) {
        const auto call = dispatched(name, args);
        EXPECT_EQ(reg_.executeTool(call.first, call.second).value("error", ""), "the internet is off") << name;
        EXPECT_EQ(asked.back(), kSkillTool);
    }
    EXPECT_TRUE(ran_.empty());
}

TEST_F(SkillToolCalls, GaiasReservedArgumentsAreRefusedUnderEverySpelling) {
    open("office");
    for (const auto& [name, args] : spellings("office", "check_book", {{"path", "a"}, {"_grant", "x"}})) {
        const auto call = dispatched(name, args);
        EXPECT_NE(reg_.executeTool(call.first, call.second).value("error", "").find("Unexpected argument(s)"),
                  std::string::npos)
            << name;
    }
    EXPECT_TRUE(ran_.empty());
}

TEST_F(SkillToolCalls, ANameTwoOpenSkillsShareNeedsTheFullOne) {
    writeSkill("sheets", "check_book");
    lib_->refresh();
    open("office");
    open("sheets");
    const auto call = dispatched("call_tool", {{"name", "check_book"}, {"arguments", kArgs}});
    EXPECT_EQ(reg_.executeTool(call.first, call.second).value("error", ""), "Tool 'check_book' not found");
    EXPECT_EQ(dispatched("office/check_book", kArgs), std::make_pair(kSkillTool, kCanonical));
    EXPECT_TRUE(ran_.empty());
}

TEST_F(SkillToolCalls, SearchNamesOnlyTheSkillRouteInTheSentList) {
    reg_.registerTool(searchToolsTool(reg_, nullptr, [] { return 0; },
                                      [this] { return searchableSkillTools(lib_->openTools()); }));
    open("office");
    const auto search = [&] {
        const json before = reg_.buildOpenAiToolSchemas();
        const json found = reg_.executeTool("search_tools", {{"query", "recalculate workbook"}});
        EXPECT_EQ(found.value("status", ""), "success") << found.dump();
        EXPECT_EQ(reg_.buildOpenAiToolSchemas(), before);
        EXPECT_TRUE(ran_.empty());
        return found;
    };
    const auto check = [&](const std::string& route, const std::string& absent) {
        const json found = search();
        EXPECT_EQ(found.at("tools"), json::array({"office/check_book"})) << found.dump();
        const auto advice = found.value("next_step", "");
        EXPECT_NE(advice.find(route), std::string::npos) << advice;
        EXPECT_EQ(advice.find(absent), std::string::npos) << advice;
    };

    check("call_tool", kSkillTool);
    ASSERT_TRUE(reg_.setListed(kSkillTool, true));
    ASSERT_TRUE(reg_.setListed("call_tool", false));
    check("run_skill_tool with skill, tool and arguments", "call_tool");
    ASSERT_TRUE(reg_.setListed("call_tool", true));
    ASSERT_TRUE(reg_.setEnabled("call_tool", false));
    check(kSkillTool, "call_tool");
    ASSERT_TRUE(reg_.removeTool("call_tool"));
    check(kSkillTool, "call_tool");
    ASSERT_TRUE(reg_.setListed(kSkillTool, false));
    EXPECT_TRUE(search().at("tools").empty());
}

TEST_F(SkillToolCalls, WhereSkillToolsCantRunNothingOffersThem) {
    reg_.removeTool(kSkillTool);
    EXPECT_NE(open("office").find("do not exist in this agent: check_book"), std::string::npos);
    EXPECT_TRUE(lib_->openTools().empty());
    EXPECT_EQ(dispatched("office/check_book", kArgs).first, "office/check_book");
    const json found = searchTools(reg_, {}, "recalculate a workbook", searchableSkillTools(lib_->openTools()));
    EXPECT_TRUE(found["tools"].empty()) << found.dump();
}

TEST_F(SkillToolCalls, EveryToolABundledSkillNamesCanBeCalledAndFound) {
    const fs::path hub = fs::path(GAIA_CPP_SOURCE_DIR) / ".." / "hub" / "skills";
    if (!fs::is_directory(hub)) GTEST_SKIP() << "hub/skills not present in this checkout";
    SkillLibrary lib({SkillRoot{"agent-bundled", hub.u8string(), false, false}});
    ToolRegistry reg;
    lib.registerTools(reg);
    reg.registerTool(runSkillTool());
    reg.registerTool(callToolTool(reg));
    reg.setListed(kSkillTool, false);
    const std::string sent = reg.buildOpenAiToolSchemas().dump();

    int skillsWithTools = 0;
    for (const auto& [name, meta] : lib.skills()) {
        if (meta.gaia.tools.empty()) continue;
        ++skillsWithTools;
        const json loaded = reg.executeTool("load_skill", {{"name", name}});
        ASSERT_EQ(loaded.value("status", ""), "success") << name << ": " << loaded.dump();
        const std::string text = loaded["instructions"];
        EXPECT_NE(text.find("call_tool: name=" + name + "/<tool>"), std::string::npos) << name;
        const auto tools = meta.toolNames();
        for (const auto& tool : tools) {
            const json canonical = {{"skill", name}, {"tool", tool}, {"arguments", kArgs}};
            for (const auto& [called, args] : spellings(name, tool, kArgs)) {
                std::string to = called;
                json with = args;
                EXPECT_TRUE(reg.canonicalizeCall(to, with)) << name << ": " << called;
                EXPECT_EQ(to, kSkillTool) << name << ": " << called;
                EXPECT_EQ(with, canonical) << name << ": " << called;
            }
            const json found = searchTools(reg, {}, name + " " + tool, searchableSkillTools(lib.openTools()));
            const auto hits = found["tools"].get<std::vector<std::string>>();
            EXPECT_NE(std::find(hits.begin(), hits.end(), name + "/" + tool), hits.end()) << found.dump();
        }
        // A "skill/tool(" in the prose is a promise too.
        for (size_t at = text.find(name + "/"); at != std::string::npos; at = text.find(name + "/", at + 1)) {
            const size_t from = at + name.size() + 1;
            const size_t end = text.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789_", from);
            if (end == std::string::npos || text[end] != '(') continue;
            const std::string named = text.substr(from, end - from);
            EXPECT_NE(std::find(tools.begin(), tools.end(), named), tools.end()) << name << " names " << named;
        }
        EXPECT_EQ(reg.buildOpenAiToolSchemas().dump(), sent) << name << " changed the sent tool list";
        ASSERT_EQ(reg.executeTool("unload_skill", {{"name", name}}).value("status", ""), "success") << name;
    }
    EXPECT_GE(skillsWithTools, 10);
}

namespace {

class SkillToolAgent : public Agent {
public:
    explicit SkillToolAgent(AgentConfig cfg) : Agent(std::move(cfg)) {
        init();
    }
    using Agent::turnToolCalls;
    std::vector<json> ran, asked;
    ToolConfirmResult decision = ToolConfirmResult::ALLOW_ONCE;
    std::vector<std::pair<std::string, json>> recorded() const {
        std::vector<std::pair<std::string, json>> out;
        for (const auto& call : turnToolCalls()) out.emplace_back(call.name, call.args);
        return out;
    }

protected:
    void registerTools() override {
        toolRegistry().registerTool(runSkillTool(&ran));
        toolRegistry().setConfirmCallback([this](const std::string& tool, const json& args) {
            asked.push_back({tool, args});
            return decision;
        });
        toolRegistry().registerTool(callToolTool(toolRegistry()));
        toolRegistry().setListed(kSkillTool, false);
        toolRegistry().setSkillTools([](const std::string& name) {
            std::vector<SkillToolRef> found;
            if (name == "check_book" || name == "office/check_book") {
                found.push_back({"office", "check_book", {{"limit", ToolParamType::INTEGER, false, ""},
                                                          {"sheets", ToolParamType::ARRAY, false, ""}}});
            }
            return found;
        });
    }
};

AgentConfig textSkillConfig(const bench::MockLlmServer& mock) {
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "embed-gemma-300m-FLM";
    cfg.maxSteps = 3;
    cfg.silentMode = true;
    cfg.streaming = false;
    return cfg;
}

void replyWithText(bench::MockLlmServer& mock, const std::string& text) {
    const json message = {{"role", "assistant"}, {"content", text}};
    mock.pushResponse(json{{"choices", json::array({{{"message", message}}})}}.dump());
}

}  // namespace

TEST(SkillToolDispatch, TheTurnRecordsAndReplaysTheCanonicalCall) {
    for (const bool native : {true, false}) {
        for (const auto& [name, args] : std::vector<std::pair<std::string, json>>{
                 {"check_book", kArgs}, {"call_tool", {{"name", "office/check_book"}, {"arguments", kArgs}}}}) {
            bench::MockLlmServer mock;
            const json call = {{"id", "c1"}, {"type", "function"}, {"function", {{"name", name}, {"arguments", args.dump()}}}};
            json message = {{"role", "assistant"}, {"content", nullptr}};
            if (native) message["tool_calls"] = json::array({call});
            else message["content"] = json{{"tool", name}, {"tool_args", args}}.dump();
            mock.pushResponse(json{{"choices", json::array({{{"message", message}}})}}.dump());
            mock.pushResponse(R"({"choices":[{"message":{"role":"assistant","content":"All done."}}]})");
            AgentConfig cfg;
            cfg.baseUrl = mock.baseUrl();
            cfg.modelId = native ? "Gemma-4-E4B-it-GGUF" : "embed-gemma-300m-FLM";
            cfg.maxSteps = 3;
            cfg.silentMode = true;
            cfg.streaming = false;
            SkillToolAgent agent(cfg);
            EXPECT_EQ(agent.processQuery("check the book")["result"], "All done.");

            EXPECT_EQ(agent.ran, std::vector<json>{kCanonical}) << name << " native " << native;
            ASSERT_EQ(agent.recorded().size(), 1u);
            EXPECT_EQ(agent.recorded()[0], std::make_pair(kSkillTool, kCanonical)) << name;
            if (!native) continue;
            const json sent = json::parse(mock.receivedBodies().back())["messages"];
            const json& said = sent[sent.size() - 2]["tool_calls"][0]["function"];
            EXPECT_EQ(said["name"], kSkillTool);
            EXPECT_EQ(json::parse(said["arguments"].get<std::string>()), kCanonical);
        }
    }
}

TEST(SkillToolDispatch, ACallBuriedInProseIsRetriedAndRunsOnlyOnce) {
    const std::string full = json{{"tool", "office/check_book"}, {"tool_args", kArgs}}.dump();
    const std::string flat = json{{"tool", "check_book"}, {"path", "a.xlsx"}}.dump();
    for (const auto& [calls, note] : std::vector<std::pair<std::string, std::string>>{
             {full, "must be the last thing in a reply"},
             {flat, "must be the last thing in a reply"},
             {full + "\nNext.\n" + flat, "held several tool calls and none of them ran"}}) {
        SCOPED_TRACE(calls);
        bench::MockLlmServer mock;
        replyWithText(mock, "I'll check.\n" + calls + "\nOne moment.");
        replyWithText(mock, full);
        replyWithText(mock, "The workbook passed.");
        SkillToolAgent agent(textSkillConfig(mock));
        const json result = agent.processQuery("check the book");
        EXPECT_EQ(result["result"], "The workbook passed.");
        EXPECT_EQ(agent.ran, std::vector<json>{kCanonical});
        const auto bodies = mock.receivedBodies();
        ASSERT_EQ(bodies.size(), 3u);
        EXPECT_NE(bodies[1].find(note), std::string::npos);
    }
}

TEST(SkillToolDispatch, AFencedSkillCallStaysAnExample) {
    const std::string call = json{{"tool", "office/check_book"}, {"tool_args", kArgs}}.dump();
    const std::string shown = "For example:\n```json\n" + call + "\n```\nThat is the format.";
    bench::MockLlmServer mock;
    replyWithText(mock, shown);
    SkillToolAgent agent(textSkillConfig(mock));
    EXPECT_EQ(agent.processQuery("show an example of a skill call")["result"], shown);
    EXPECT_TRUE(agent.ran.empty());
    EXPECT_EQ(mock.requestCount(), 1);
}

TEST(SkillToolDispatch, TagCallsGetTheTypesTheSkillDeclares) {
    const json want = {{"skill", "office"}, {"tool", "check_book"}, {"arguments", {{"limit", 5}, {"sheets", {"a"}}}}};
    for (const std::string call :
         {R"(<function=check_book><parameter=limit>5</parameter><parameter=sheets>["a"]</parameter></function>)",
          R"(<function=office/check_book><parameter=limit>5</parameter><parameter=sheets>["a"]</parameter></function>)",
          R"(<function=call_tool><parameter=name>office/check_book</parameter><parameter=arguments>{"limit":5,"sheets":["a"]}</parameter></function>)"}) {
        bench::MockLlmServer mock;
        const json message = {{"role", "assistant"}, {"content", "<tool_call>" + call + "</tool_call>"}};
        mock.pushResponse(json{{"choices", json::array({{{"message", message}}})}}.dump());
        mock.pushResponse(R"({"choices":[{"message":{"role":"assistant","content":"All done."}}]})");
        AgentConfig cfg;
        cfg.baseUrl = mock.baseUrl();
        cfg.modelId = "embed-gemma-300m-FLM";
        cfg.maxSteps = 3;
        cfg.silentMode = true;
        cfg.streaming = false;
        SkillToolAgent agent(cfg);
        EXPECT_EQ(agent.processQuery("check the book")["result"], "All done.");
        EXPECT_EQ(agent.ran, std::vector<json>{want}) << call;
    }
}

TEST(SkillToolDispatch, EveryAnswerToTheCardLeavesTheSameRecord) {
    for (const auto decision : {ToolConfirmResult::ALLOW_ONCE, ToolConfirmResult::DENY, ToolConfirmResult::UNATTENDED}) {
        json expected;
        for (const auto& [name, args] : std::vector<std::pair<std::string, json>>{
                 {kSkillTool, kCanonical},
                 {"office/check_book", kArgs},
                 {"check_book", kArgs},
                 {"call_tool", {{"name", "office/check_book"}, {"arguments", kArgs}}}}) {
            bench::MockLlmServer mock;
            const json call = {{"id", "c1"}, {"type", "function"}, {"function", {{"name", name}, {"arguments", args.dump()}}}};
            const json message = {{"role", "assistant"}, {"content", nullptr}, {"tool_calls", json::array({call})}};
            mock.pushResponse(json{{"choices", json::array({{{"message", message}}})}}.dump());
            mock.pushResponse(R"({"choices":[{"message":{"role":"assistant","content":"All done."}}]})");
            AgentConfig cfg;
            cfg.baseUrl = mock.baseUrl();
            cfg.modelId = "Gemma-4-E4B-it-GGUF";
            cfg.maxSteps = 3;
            cfg.silentMode = true;
            cfg.streaming = false;
            SkillToolAgent agent(cfg);
            agent.decision = decision;
            agent.processQuery("check the book");
            ASSERT_EQ(agent.turnToolCalls().size(), 1u) << name;
            const auto& record = agent.turnToolCalls().back();
            const json seen = {{"name", record.name}, {"args", record.args}, {"ok", record.ok()},
                               {"executed", record.executed}, {"output", record.output},
                               {"asked", agent.asked}, {"ran", agent.ran}};
            if (expected.is_null()) expected = seen;
            EXPECT_EQ(seen, expected) << name;
            EXPECT_EQ(agent.asked.size(), 1u) << name;
            EXPECT_EQ(agent.ran.size(), decision == ToolConfirmResult::ALLOW_ONCE ? 1u : 0u) << name;
        }
    }
}
