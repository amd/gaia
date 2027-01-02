// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include "support/env.h"
#include "support/mock_llm_server.h"
#include "../agents/gaiacpp/gaia_agent.h"
#include "../agents/gaiacpp/skill_suggester.h"
#include "../agents/gaiacpp/tool_search.h"

#include <gaia/agent_events.h>
#include <gaia/api_server.h>
#include <gaia/automation_store.h>
#include <gaia/browser_pane.h>
#include <gaia/context_eviction.h>
#include <gaia/model_registry.h>
#include <gaia/skill_library.h>
#include <gaia/tool_registry.h>

#include <algorithm>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <memory>
#include <optional>
#include <random>
#include <string>
#include <vector>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#endif

using namespace gaia;
namespace fs = std::filesystem;

namespace {

class TempTree {
public:
    TempTree() {
        std::mt19937_64 rng(std::random_device{}());
        path_ = fs::temp_directory_path() / ("gaia-skill-lib-" + std::to_string(rng()));
        fs::create_directories(path_);
    }
    ~TempTree() {
        std::error_code ec;
        fs::remove_all(path_, ec);
    }
    const fs::path& path() const { return path_; }

    void skill(const std::string& root, const std::string& name, const std::string& description,
               const std::string& body) {
        const fs::path dir = path_ / root / name;
        fs::create_directories(dir);
        std::ofstream(dir / "SKILL.md") << "---\nname: " << name << "\ndescription: " << description
                                        << "\n---\n\n" << body << "\n";
    }
    void raw(const std::string& root, const std::string& name, const std::string& text) {
        const fs::path dir = path_ / root / name;
        fs::create_directories(dir);
        std::ofstream(dir / "SKILL.md") << text;
    }
    SkillRoot root(const std::string& label, const std::string& dir, bool listed = true) const {
        return SkillRoot{label, (path_ / dir).string(), listed, !listed};
    }

private:
    fs::path path_;
};

}  // namespace

TEST(SkillLibraryTest, UserRootTrimsAndExpandsVariables) {
    testsupport::EnvGuard home("GAIA_HOME");
    testsupport::EnvGuard rootVar("GAIA_CPP_9763_SKILLS_HOME");
    const fs::path dir = fs::temp_directory_path() / "gaia-9763-skills-home";
    rootVar.set(dir.string());
    home.set("  ${GAIA_CPP_9763_SKILLS_HOME}  ");
    EXPECT_EQ(fs::path(SkillLibrary::userRoot()), dir / "skills");
    bool seen = false;
    for (const auto& r : SkillLibrary::defaultRoots()) {
        if (r.label != "user") continue;
        EXPECT_EQ(fs::path(r.path), dir / "skills");
        seen = true;
    }
    EXPECT_TRUE(seen) << "defaultRoots has no user root";
}

TEST(SkillLibraryTest, UserRootExpandsTilde) {
    testsupport::EnvGuard home("GAIA_HOME");
    testsupport::ScopedHome scopedHome;
    const std::string userHome = scopedHome.str();
    home.set("  ~/gaia-9763-skills-home  ");
    const fs::path expected = fs::path(userHome) / "gaia-9763-skills-home" / "skills";
    EXPECT_EQ(fs::path(SkillLibrary::userRoot()), expected);
}

TEST(SkillLibraryTest, EarlierRootShadowsAndIsReported) {
    TempTree t;
    t.skill("bundled", "summarize", "Summarize documents (bundled).", "Bundled body.");
    t.skill("user", "summarize", "Summarize documents (user).", "User body.");
    t.skill("user", "data-explore", "Explore a CSV or spreadsheet.", "Explore body.");
    SkillLibrary lib({t.root("agent-bundled", "bundled"), t.root("user", "user")});

    ASSERT_EQ(lib.skills().size(), 2u);
    EXPECT_EQ(lib.skills().at("summarize").root, "agent-bundled");
    ASSERT_EQ(lib.shadowed().size(), 1u);
    EXPECT_NE(lib.shadowed()[0].find("summarize (user) shadowed by agent-bundled"), std::string::npos);
}

TEST(SkillLibraryTest, ASkillsToolCalledByItsOwnNameSaysHowToCallIt) {
    TempTree t;
    t.raw("user", "sheet-check", R"(---
name: sheet-check
description: Check a workbook.
metadata:
  gaia:
    tools:
      - name: verify_sheet
        description: Recalculate a workbook.
        parameters:
          file_path:
            type: string
            required: true
          sheet:
            type: string
---

Call sheet-check/verify_sheet.
)");
    SkillLibrary lib({t.root("user", "user")});
    ToolRegistry reg;
    lib.registerTools(reg);
    reg.registerTool("run_skill_tool", "Run a skill's tool", [](const json&) -> json { return json::object(); });
    const auto error = [&](const std::string& name) {
        return reg.executeTool(name, json{{"file_path", "a.xlsx"}})["error"].get<std::string>();
    };

    EXPECT_EQ(error("verify_sheet"), "Tool 'verify_sheet' not found") << "the skill isn't in use";
    ASSERT_EQ(reg.executeTool("load_skill", json{{"name", "sheet-check"}})["status"], "success");
    const std::string call = "call run_skill_tool with skill=sheet-check, tool=verify_sheet, arguments={file_path, [sheet]}.";
    EXPECT_NE(error("verify_sheet").find(call), std::string::npos) << error("verify_sheet");
    EXPECT_NE(error("sheet-check/verify_sheet").find(call), std::string::npos) << error("sheet-check/verify_sheet");
    EXPECT_EQ(error("verify_slides"), "Tool 'verify_slides' not found");

    ASSERT_TRUE(lib.loadSkill("sheet-check"));
    lib.beginSkillTurn(true);
    lib.deferBodies({"sheet-check"});
    EXPECT_EQ(error("verify_sheet"), "Tool 'verify_sheet' not found") << "run_skill_tool refuses a skill set aside";
    ASSERT_EQ(reg.executeTool("load_skill", json{{"name", "sheet-check"}})["status"], "success");
    EXPECT_NE(error("verify_sheet").find(call), std::string::npos) << error("verify_sheet");

    reg.setEnabled("run_skill_tool", false);
    EXPECT_EQ(error("verify_sheet"), "Tool 'verify_sheet' not found") << "it can't be called here";
}

TEST(SkillLibraryTest, CallingAnOpenSkillListsActionsWithoutRunningOne) {
    TempTree t;
    t.raw("user", "send-email", R"(---
name: send-email
description: Prepare mail.
metadata:
  gaia:
    tools:
      - name: create_draft
        description: Draft a message.
      - name: send_now
        description: Ask to send.
---

Write a draft unless asked to send.
)");
    SkillLibrary lib({t.root("user", "user")});
    ToolRegistry reg;
    bool online = true;
    lib.setToolRunnerCheck([&online] { return online; });
    lib.registerTools(reg);
    int calls = 0;
    const auto count = [&](const json&) {
        ++calls;
        return json::object();
    };
    reg.registerTool("run_skill_tool", "Run a skill tool.", count);
    reg.registerTool("call_tool", "Call a tool.", count);
    const auto error = [&](const std::string& name) {
        return reg.executeTool(name, json::object()).at("error").get<std::string>();
    };
    EXPECT_NE(error("send-email").find("load_skill with name=send-email"), std::string::npos);
    ASSERT_TRUE(reg.executeTool("load_skill", json{{"name", "send-email"}}).contains("instructions"));
    const auto direct = error("send_email");
    EXPECT_EQ(direct.find("load_skill"), std::string::npos) << direct;
    EXPECT_NE(direct.find("run_skill_tool with skill=send-email, tool="), std::string::npos) << direct;
    EXPECT_NE(direct.find("create_draft"), std::string::npos) << direct;
    EXPECT_NE(direct.find("send_now"), std::string::npos) << direct;

    ASSERT_TRUE(reg.setListed("run_skill_tool", false));
    const auto indirect = error("send-email");
    EXPECT_NE(indirect.find("call_tool with name="), std::string::npos) << indirect;
    EXPECT_NE(indirect.find("send-email/create_draft"), std::string::npos) << indirect;
    EXPECT_NE(indirect.find("send-email/send_now"), std::string::npos) << indirect;
    online = false;
    EXPECT_EQ(error("send-email").find("send_now"), std::string::npos);
    online = true;
    reg.setOffNotice("send_now", "Sending unavailable");
    const auto draftOnly = error("send-email");
    EXPECT_EQ(draftOnly.find("send_now"), std::string::npos) << draftOnly;
    EXPECT_NE(draftOnly.find("send-email/create_draft"), std::string::npos) << draftOnly;

    ASSERT_TRUE(reg.setListed("call_tool", false));
    EXPECT_EQ(error("send-email").find("create_draft"), std::string::npos);
    EXPECT_EQ(error("create_draft").find("call_tool"), std::string::npos);
    ASSERT_TRUE(reg.setListed("call_tool", true));
    ASSERT_TRUE(reg.setEnabled("call_tool", false));
    EXPECT_EQ(error("send-email").find("create_draft"), std::string::npos);
    ASSERT_TRUE(reg.setEnabled("call_tool", true));
    ASSERT_TRUE(reg.setEnabled("run_skill_tool", false));
    EXPECT_EQ(error("send-email").find("create_draft"), std::string::npos);
    ASSERT_TRUE(reg.setEnabled("run_skill_tool", true));
    ASSERT_TRUE(reg.setListed("run_skill_tool", true));
    EXPECT_NE(error("send-email").find("create_draft"), std::string::npos);
    EXPECT_EQ(error("send-email").find("send_now"), std::string::npos);
    reg.setOffNotice("create_draft", "Drafts unavailable");
    EXPECT_EQ(error("send-email").find("Available operations"), std::string::npos);
    reg.setOffNotice("create_draft", "");
    reg.withholdTools({"run_skill_tool"});
    EXPECT_EQ(error("send-email").find("create_draft"), std::string::npos);
    EXPECT_EQ(calls, 0);
}

TEST(SkillLibraryTest, AToolHintNeedsOneOpenOwnerAndAWorkingRunner) {
    TempTree t;
    for (const std::string name : {"cost-check", "sheet-check"}) {
        t.raw("user", name, "---\nname: " + name + R"(
description: Check a workbook.
metadata:
  gaia:
    tools:
      - name: verify_sheet
        description: Recalculate a workbook.
---

Check the totals.
)");
    }
    bool online = true;
    SkillLibrary lib({t.root("user", "user")});
    ToolRegistry reg;
    lib.setToolRunnerCheck([&online] { return online; });
    lib.registerTools(reg);
    const auto addRunner = [&] {
        reg.registerTool("run_skill_tool", "Run a skill's tool", [](const json&) -> json { return json::object(); });
    };
    addRunner();
    const auto open = [&](const std::string& name) {
        return reg.executeTool("load_skill", json{{"name", name}}).at("instructions").get<std::string>();
    };
    const auto error = [&](const std::string& name) {
        return reg.executeTool(name, json::object()).at("error").get<std::string>();
    };

    const std::string call = "call run_skill_tool with skill=sheet-check";
    const std::string missing = "Tool 'verify_sheet' not found";
    ASSERT_NE(open("sheet-check").find(call), std::string::npos);
    EXPECT_NE(error("verify_sheet").find(call), std::string::npos);
    online = false;
    EXPECT_EQ(error("verify_sheet"), missing);
    const std::string paused = open("sheet-check");
    EXPECT_EQ(paused.find(call), std::string::npos);
    EXPECT_NE(paused.find("Internet access is off for this chat"), std::string::npos);
    online = true;
    EXPECT_NE(error("verify_sheet").find(call), std::string::npos);

    // Two connectors offer the same short name. A skill is a third possible meaning.
    for (const auto* connector : {"mcp_left_verify_sheet", "mcp_right_verify_sheet"}) {
        reg.registerTool(connector, "Check totals.", [](const json&) -> json { return json::object(); });
    }
    EXPECT_EQ(error("verify_sheet"), missing);
    EXPECT_NE(error("sheet-check/verify_sheet").find(call), std::string::npos);
    reg.removeTool("mcp_right_verify_sheet");
    EXPECT_EQ(reg.resolveName("verify_sheet"), "mcp_left_verify_sheet");
    reg.removeTool("mcp_left_verify_sheet");
    EXPECT_NE(error("verify_sheet").find(call), std::string::npos);

    ASSERT_NE(open("cost-check").find("call run_skill_tool with skill=cost-check"), std::string::npos);
    EXPECT_EQ(error("verify_sheet"), missing);
    EXPECT_NE(error("sheet-check/verify_sheet").find(call), std::string::npos);
    reg.clear();
    addRunner();
    EXPECT_EQ(error("sheet-check/verify_sheet"), "Tool 'sheet-check/verify_sheet' not found");
}

TEST(SkillLibraryTest, BrokenSkillIsReportedNotThrown) {
    TempTree t;
    t.raw("user", "broken", "no frontmatter here\n");
    t.skill("user", "fine", "A fine skill.", "Body.");
    SkillLibrary lib({t.root("user", "user")});
    EXPECT_EQ(lib.skills().count("fine"), 1u);
    ASSERT_EQ(lib.failures().size(), 1u);
    EXPECT_NE(lib.failures()[0].find("broken"), std::string::npos);
}

TEST(SkillLibraryTest, ClaudeSkillWithLongDescriptionAndLooseNameLoadsLikeFullFeatured) {
    TempTree t;
    const std::string longDescription(1500, 'x');
    t.raw("claude", "My_Skill", "---\nname: My_Skill\ndescription: " + longDescription + "\n---\n\nBody.\n");
    t.raw("claude", "no-description", "---\nname: no-description\n---\n\n# Title\n\nFirst paragraph\nof the body.\n");
    SkillLibrary lib({t.root("claude-project", "claude", false)});

    EXPECT_TRUE(lib.failures().empty()) << lib.failures()[0];
    ASSERT_EQ(lib.skills().count("my-skill"), 1u);
    EXPECT_EQ(lib.skills().at("my-skill").description, longDescription);
    EXPECT_EQ(lib.skills().at("no-description").description, "First paragraph of the body.");
    EXPECT_EQ(lib.loadFull("my-skill").body, "Body.");
}

TEST(SkillLibraryTest, GaiaOwnedRootStillRefusesALongDescription) {
    TempTree t;
    t.skill("user", "wordy", std::string(1500, 'x'), "Body.");
    SkillLibrary lib({t.root("user", "user")});
    EXPECT_EQ(lib.skills().count("wordy"), 0u);
    ASSERT_EQ(lib.failures().size(), 1u);
}

#ifndef _WIN32
TEST(SkillLibraryTest, ProjectSkillsPinTheTrustedFolderBeforeReturningTheRoots) {
    TempTree t;
    testsupport::ScopedHome home;
    testsupport::EnvGuard config("GAIA_CONFIG_FILE");
    config.set((t.path() / "config.json").u8string());
    const auto first = t.path() / "first", second = t.path() / "second", alias = t.path() / "alias";
    t.skill("first/.claude/skills", "original-skill", "Approved.", "First.");
    t.skill("second/.claude/skills", "other-skill", "Elsewhere.", "Second.");
    std::ofstream(t.path() / "project_trust.json")
        << json{{fs::canonical(first).u8string(), {{"decision", "trusted"}}}}.dump();
    fs::create_directory_symlink(first, alias);
    const auto roots = SkillLibrary::defaultRoots(alias.u8string());
    fs::remove(alias);
    fs::create_directory_symlink(second, alias);
    SkillLibrary lib(roots);
    EXPECT_EQ(lib.skills().count("original-skill"), 1u);
    EXPECT_EQ(lib.skills().count("other-skill"), 0u);
    // Replacing the trusted directory itself must not transfer its trust.
    fs::rename(first, t.path() / "moved");
    fs::create_directory_symlink(second, first);
    lib.setRoots(roots);
    EXPECT_EQ(lib.skills().count("other-skill"), 0u);
    EXPECT_FALSE(lib.failures().empty());
    EXPECT_FALSE(SkillLibrary::projectTrusted(first.u8string()));
    EXPECT_FALSE(SkillLibrary::projectTrusted(second.u8string()));
    SkillLibrary fresh(SkillLibrary::defaultRoots(first.u8string()));
    EXPECT_EQ(fresh.skills().count("other-skill"), 0u);
}

TEST(SkillLibraryTest, ProjectSkillsPinTheProjectAcrossParentAliasesAndRecheckChildren) {
    TempTree t;
    t.skill("first/project/.claude/skills", "safe", "First project.", "Original.");
    t.skill("second/project/.claude/skills", "safe", "Other project.", "Untrusted.");
    const auto alias = t.path() / "alias";
    fs::create_directory_symlink(t.path() / "first", alias);
    SkillLibrary lib({t.root("claude-project", "alias/project/.claude/skills", false)});
    ASSERT_EQ(lib.skills().count("safe"), 1u);
    fs::remove(alias);
    fs::create_directory_symlink(t.path() / "second", alias);
    lib.refresh();
    EXPECT_EQ(lib.skills().at("safe").description, "First project.");
    const auto dir = t.path() / "first" / "project" / ".claude";
    fs::rename(dir, dir.parent_path() / "original");
    fs::create_directory_symlink(t.path() / "second" / "project" / ".claude", dir);
    EXPECT_THROW(lib.loadFull("safe"), SkillError);
    lib.refresh();
    EXPECT_EQ(lib.skills().count("safe"), 0u);
    EXPECT_FALSE(lib.failures().empty());
}
#endif

TEST(SkillLibraryTest, FailureNamesTheSkillFolderNotTheFile) {
    TempTree t;
    t.raw("claude", "broken-skill", "no frontmatter here\n");
    SkillLibrary lib({t.root("claude-project", "claude", false)});
    ASSERT_EQ(lib.failures().size(), 1u);
    const std::string key = lib.failures()[0].substr(0, lib.failures()[0].find(": "));
    EXPECT_EQ(fs::path(key).filename().string(), "broken-skill");
}

TEST(SkillLibraryTest, CatalogListsOnlyListedRootsAndNoBodies) {
    TempTree t;
    t.skill("user", "data-explore", "Explore a CSV or spreadsheet.", "SECRET-BODY-TEXT");
    t.skill("claude", "imported", "Imported from another host.", "Imported body.");
    SkillLibrary lib({t.root("user", "user"), t.root("claude-import", "claude", false)});
    const std::string prompt = lib.renderPrompt();
    EXPECT_NE(prompt.find("==== SKILLS ===="), std::string::npos);
    EXPECT_NE(prompt.find("- data-explore: Explore a CSV or spreadsheet."), std::string::npos);
    EXPECT_EQ(prompt.find("imported"), std::string::npos) << "imports are loadable, not listed";
    EXPECT_EQ(prompt.find("SECRET-BODY-TEXT"), std::string::npos) << "bodies load on demand";
}

TEST(SkillLibraryTest, ABriefCatalogGivesEachSkillOneSentence) {
    TempTree t;
    t.skill("user", "coding", "Work on a codebase, e.g. a script. Use when the user asks to fix a bug.", "Body.");
    t.skill("user", "long", "Pull " + std::string(40, 'x') + " and " + std::string(150, 'y') + " from notes. Use it.", "Body.");
    SkillLibrary lib({t.root("user", "user")});
    lib.setBriefCatalog(true);
    const std::string prompt = lib.renderPrompt();
    EXPECT_NE(prompt.find("- coding: Work on a codebase, e.g. a script.\n"), std::string::npos) << prompt;
    EXPECT_NE(prompt.find("- long: Pull " + std::string(40, 'x') + " and\xE2\x80\xA6\n"), std::string::npos) << prompt;
    EXPECT_NE(prompt.find("call load_skill"), std::string::npos);
    lib.setBriefCatalog(false);
    const std::string full = lib.renderPrompt();
    EXPECT_NE(full.find("Use when the user asks to fix a bug."), std::string::npos) << full;
    EXPECT_NE(full.find("call load_skill for EVERY skill"), std::string::npos) << full;
}

TEST(SkillLibraryTest, ASkillCalledAsAToolIsPointedAtLoadSkill) {
    TempTree t;
    t.skill("user", "data-explore", "Explore a CSV.", "Body.");
    SkillLibrary lib({t.root("user", "user")});
    ToolRegistry tools;
    lib.registerTools(tools);
    for (const char* name : {"data-explore", "data_explore"}) {
        const std::string reply = tools.executeTool(name, json::object()).dump();
        EXPECT_NE(reply.find("call load_skill with name=data-explore"), std::string::npos) << reply;
    }
    EXPECT_EQ(tools.executeTool("no_such_skill", json::object()).dump().find("call load_skill"), std::string::npos);
    tools.setEnabled("load_skill", false);
    EXPECT_EQ(tools.executeTool("data-explore", json::object()).dump().find("call load_skill"), std::string::npos);
}

TEST(SkillLibraryTest, StatusMatchesBriefAndDisabledCatalogs) {
    TempTree t;
    t.skill("user", "coding", "Fix code. Add a test for the reported defect.", "Use the project test command.");
    SkillLibrary lib({t.root("user", "user")});
    ToolRegistry tools;
    lib.registerTools(tools);
    const auto checkStatus = [&] {
        const auto status = tools.executeTool("skill_status", json::object());
        EXPECT_EQ(status.at("total_prompt_tokens_estimate"), estimateTokens(lib.renderPrompt()));
    };
    checkStatus();
    lib.setBriefCatalog(true);
    EXPECT_EQ(lib.renderPrompt().find("Add a test"), std::string::npos);
    checkStatus();
    tools.setEnabled("load_skill", false);
    EXPECT_TRUE(lib.renderPrompt().empty());
    checkStatus();
    tools.setEnabled("load_skill", true);
    ASSERT_TRUE(lib.loadSkill("coding"));
    lib.setCatalogEnabled(false);
    const auto prompt = lib.renderPrompt();
    EXPECT_EQ(prompt.find("call load_skill"), std::string::npos);
    EXPECT_NE(prompt.find("Use the project test command."), std::string::npos);
    checkStatus();
}

TEST(SkillLibraryTest, TheCatalogLeavesOutASkillWhoseToolIsWithheld) {
    TempTree t;
    const auto skill = [&](const std::string& name, const std::string& tool) {
        t.raw("user", name,
              "---\nname: " + name + "\ndescription: Needs " + tool + ".\nmetadata:\n  gaia:\n    tools_required:\n"
              "      - " + tool + "\n---\n\nCall it.\n");
    };
    skill("image-gen", "generate_image");
    skill("notes", "remember");
    SkillLibrary lib({t.root("user", "user")});
    ToolRegistry reg;
    lib.registerTools(reg);
    reg.registerTool("generate_image", "Draw.", [](const json&) { return json{}; });
    reg.registerTool("remember", "Remember a fact.", [](const json&) { return json{}; });
    EXPECT_NE(lib.renderPrompt().find("- image-gen:"), std::string::npos) << "offered tools keep the skill listed";

    reg.withholdTools({"generate_image"});
    const std::string prompt = lib.renderPrompt();
    EXPECT_EQ(prompt.find("image-gen"), std::string::npos) << prompt;
    EXPECT_NE(prompt.find("- notes: Needs remember."), std::string::npos) << prompt;
    const json listed = reg.executeTool("list_skills", json::object())["skills"];
    ASSERT_EQ(listed.size(), 1u) << listed.dump();
    EXPECT_EQ(listed[0]["name"], "notes");
}

// A compact model is never offered a skill that needs a tool its tier withholds, or one it can run none
// of the tools for: it improvised one, calling create_automation to make a table. A memory-off chat
// keeps skills that only save to memory as an extra, as the Python agent does.
TEST(SkillLibraryTest, ASkillThisModelCannotRunIsNeitherListedNorLoaded) {
    TempTree t;
    const auto skill = [&](const std::string& name, const std::vector<std::string>& tools) {
        std::string req;
        for (const auto& tool : tools) req += "      - " + tool + "\n";
        t.raw("user", name,
              "---\nname: " + name + "\ndescription: A skill.\nmetadata:\n  gaia:\n    tools_required:\n" + req +
                  "---\n\nCall them.\n");
    };
    skill("data-explore", {"create_table", "query_data"});
    skill("file-ops", {"file_read", "get_file_info"});
    skill("notes", {"remember"});
    skill("env-check", {"env_inspect"});
    SkillLibrary lib({t.root("user", "user")});
    ToolRegistry reg;
    lib.registerTools(reg);
    reg.registerTool("file_read", "Read.", [](const json&) { return json{}; });
    reg.registerTool("remember", "Remember.", [](const json&) { return json{}; });
    reg.registerTool("env_inspect", "Inspect.", [](const json&) { return json{}; });

    const auto listedNames = [&] {
        std::set<std::string> names;
        const json listed = reg.executeTool("list_skills", json::object());
        for (const auto& s : listed["skills"]) names.insert(s["name"].get<std::string>());
        return names;
    };
    const std::set<std::string> all{"data-explore", "file-ops", "notes", "env-check"};
    EXPECT_EQ(listedNames(), all) << "a full model reads which tools are missing";

    // A private or memory-off chat switches remember off; the skill still loads and reports without it.
    reg.setEnabled("remember", false);
    EXPECT_EQ(listedNames(), all);
    EXPECT_NE(lib.renderPrompt().find("- notes:"), std::string::npos);
    EXPECT_EQ(reg.executeTool("load_skill", json{{"name", "notes"}})["status"], "success");

    lib.setCompact(true);
    reg.setEnabled("env_inspect", false);
    EXPECT_EQ(listedNames(), (std::set<std::string>{"file-ops", "notes"}))
        << "it can still run file_read, and memory off is not the tier";
    const std::string prompt = lib.renderPrompt();
    EXPECT_EQ(prompt.find("data-explore"), std::string::npos) << prompt;
    EXPECT_EQ(prompt.find("env-check"), std::string::npos) << prompt;
    EXPECT_NE(prompt.find("file-ops"), std::string::npos) << prompt;
    EXPECT_NE(prompt.find("- notes:"), std::string::npos) << prompt;
    EXPECT_EQ(reg.executeTool("load_skill", json{{"name", "notes"}})["status"], "success");
    const json tier = reg.executeTool("load_skill", json{{"name", "env-check"}});
    EXPECT_EQ(tier["status"], "error") << tier.dump();
    EXPECT_NE(tier.value("error", "").find("env_inspect"), std::string::npos) << tier.dump();
    const json none = reg.executeTool("load_skill", json{{"name", "data-explore"}});
    EXPECT_EQ(none["status"], "error") << none.dump();
    EXPECT_NE(none.value("error", "").find("create_table, query_data"), std::string::npos) << none.dump();
    EXPECT_NE(none.value("error", "").find("don't call another tool"), std::string::npos) << none.dump();
    EXPECT_EQ(reg.executeTool("load_skill", json{{"name", "file-ops"}})["status"], "success");
}

TEST(SkillLibraryTest, NoSkillsMeansNoCatalog) {
    TempTree t;
    SkillLibrary lib({t.root("user", "missing-dir")});
    EXPECT_EQ(lib.renderPrompt(), "");
}

TEST(SkillLibraryTest, LoadSkillToolReturnsInstructions) {
    TempTree t;
    t.skill("user", "data-explore", "Explore a CSV.", "Step 1: profile the columns.");
    t.skill("claude", "imported", "Imported.", "Imported body.");
    SkillLibrary lib({t.root("user", "user"), t.root("claude-import", "claude", false)});
    ToolRegistry reg;
    lib.registerTools(reg);

    json r = reg.executeTool("load_skill", json{{"name", "data-explore"}});
    EXPECT_EQ(r["status"], "success");
    EXPECT_NE(r["instructions"].get<std::string>().find("profile the columns"), std::string::npos);

    json imported = reg.executeTool("load_skill", json{{"name", "imported"}});
    EXPECT_EQ(imported["status"], "success") << "unlisted imports still load by name";

    json missing = reg.executeTool("load_skill", json{{"name", "nope"}});
    EXPECT_EQ(missing["status"], "error");
    EXPECT_NE(missing["error"].get<std::string>().find("Installed: data-explore"), std::string::npos);

    json listed = reg.executeTool("list_skills", json::object());
    EXPECT_EQ(listed["skills"].size(), 2u);
}

TEST(SkillLibraryTest, OpenSkillNamesCallableToolsOutsideTheStartingList) {
    TempTree t;
    t.raw("user", "reminders",
          "---\nname: reminders\ndescription: Reminders.\nmetadata:\n  gaia:\n    tools_required:\n"
          "      - list_automations\n---\n\n"
          "Use `create_automation`, then pause_automation. Do not repeat `create_automation`.\n");
    SkillLibrary lib({t.root("user", "user")});
    ToolRegistry reg;
    lib.registerTools(reg);
    int calls = 0;
    for (const auto* name : {"call_tool", "search_tools", "list_automations", "create_automation", "pause_automation"}) {
        reg.registerTool(name, "Test tool.", [&](const json&) {
            ++calls;
            return json{};
        });
    }
    for (const auto* name : {"list_automations", "create_automation", "pause_automation"}) {
        ASSERT_TRUE(reg.setListed(name, false));
    }
    const auto open = [&] {
        return reg.executeTool("load_skill", json{{"name", "reminders"}}).at("instructions").get<std::string>();
    };
    const auto check = [](const std::string& text) {
        const auto notice = text.find("create_automation, list_automations, pause_automation.");
        const auto body = text.find("Use `create_automation`");
        ASSERT_NE(notice, std::string::npos) << text;
        ASSERT_NE(body, std::string::npos);
        EXPECT_LT(notice, body);
        EXPECT_LT(text.find("search_tools"), body);
        EXPECT_LT(text.find("call_tool(name, arguments)"), body);
    };
    check(open());
    ASSERT_TRUE(lib.loadSkill("reminders"));
    check(lib.renderPrompt());
    EXPECT_FALSE(reg.isListed("create_automation"));
    EXPECT_EQ(calls, 0);

    // When creation is in the first request, only the remaining tools need directions.
    ASSERT_TRUE(reg.setListed("create_automation", true));
    const auto updated = open();
    EXPECT_EQ(updated.find("create_automation, list_automations"), std::string::npos);
    EXPECT_NE(updated.find("list_automations, pause_automation."), std::string::npos);
    ASSERT_TRUE(reg.setListed("call_tool", false));
    EXPECT_EQ(open().find("call_tool"), std::string::npos);
    ASSERT_TRUE(reg.setListed("call_tool", true));
    ASSERT_TRUE(reg.setEnabled("search_tools", false));
    EXPECT_EQ(lib.renderPrompt().find("call_tool"), std::string::npos);
}

TEST(SkillLibraryTest, TheAutomationsSkillNamesTheArgumentsOfUnlistedReminderTools) {
    const fs::path hub = fs::path(GAIA_CPP_SOURCE_DIR) / ".." / "hub" / "skills";
    ASSERT_TRUE(fs::is_regular_file(hub / "automations" / "SKILL.md"));
    TempTree t;
    AutomationStore store((t.path() / "automations.json").u8string());
    SkillLibrary lib({SkillRoot{"agent-bundled", hub.u8string(), true, false}});
    ToolRegistry reg;
    lib.registerTools(reg);
    store.registerTools(reg);
    for (const auto* name : {"call_tool", "search_tools"}) {
        reg.registerTool(name, "Test tool.", [](const json&) { return json{}; });
    }
    for (const auto* name : {"create_automation", "edit_automation", "pause_automation", "resume_automation",
                             "remove_automation"}) {
        ASSERT_TRUE(reg.setListed(name, false)) << name;
    }
    const auto check = [](const std::string& text, bool creationListed) {
        const auto start = text.find("Additional tools available through call_tool");
        const auto body = text.find("# Automations");
        ASSERT_NE(body, std::string::npos);
        ASSERT_LT(start, body) << text;
        const auto notice = text.substr(start, body - start);
        EXPECT_EQ(notice.find("list_automations"), std::string::npos);
        EXPECT_NE(notice.find("? marks an optional argument"), std::string::npos);
        if (creationListed) {
            EXPECT_EQ(notice.find("create_automation"), std::string::npos);
        } else {
            EXPECT_NE(notice.find("create_automation(name, at?, every?, say?, prompt?, alert?, check?, quiet?, days?)"),
                      std::string::npos) << notice;
        }
        EXPECT_NE(notice.find("edit_automation(ref, name?, at?, every?, say?, prompt?, check?, quiet?, days?)"),
                  std::string::npos) << notice;
        for (const auto* call : {"pause_automation(ref)", "resume_automation(ref)", "remove_automation(ref)"}) {
            EXPECT_NE(notice.find(call), std::string::npos) << notice;
        }
    };
    const auto opened = reg.executeTool("load_skill", json{{"name", "automations"}});
    ASSERT_EQ(opened.at("status"), "success") << opened.dump();
    check(opened.at("instructions").get<std::string>(), false);
    ASSERT_TRUE(reg.setListed("create_automation", true));
    ASSERT_TRUE(lib.loadSkill("automations"));
    check(lib.renderPrompt(), true);
}

TEST(SkillLibraryTest, DirectionsKeepEveryToolNameButOnlyCompleteShortArgumentLists) {
    TempTree t;
    const std::string body = "Use big_tool, odd_tool, unknown_tool, tool_1, tool_2, tool_3, tool_4 and z_tool.";
    t.skill("user", "notes", "Notes.", body);
    SkillLibrary lib({t.root("user", "user")});
    ToolRegistry reg;
    lib.registerTools(reg);
    const auto stub = [](const json&) { return json{}; };
    reg.registerTool("call_tool", "Call.", stub);
    reg.registerTool("search_tools", "Search.", stub);
    const auto held = [&](const std::string& name, ToolParameter parameter) {
        reg.registerTool(name, "Long description.", stub, {{"ref", ToolParamType::STRING, true, "Reference."}, parameter});
        ASSERT_TRUE(reg.setListed(name, false));
    };
    held("big_tool", {std::string(1000, 'a'), ToolParamType::STRING, true, ""});
    held("odd_tool", {"two\nlines", ToolParamType::STRING, true, ""});
    held("unknown_tool", {"unknown", ToolParamType::UNKNOWN, true, ""});
    for (const auto* name : {"tool_1", "tool_2", "tool_3", "tool_4"}) {
        held(name, {std::string(70, 'b'), ToolParamType::STRING, false, ""});
    }
    held("z_tool", {"id", ToolParamType::STRING, false, ""});
    const auto text = reg.executeTool("load_skill", json{{"name", "notes"}}).at("instructions").get<std::string>();
    ASSERT_NE(text.find(body), std::string::npos);
    const auto notice = text.substr(0, text.find(body));
    EXPECT_NE(notice.find("big_tool, odd_tool, tool_1(ref, "), std::string::npos) << notice;
    EXPECT_NE(notice.find("tool_4, unknown_tool, z_tool(ref, id?)"), std::string::npos) << notice;
    EXPECT_EQ(notice.find("Long description."), std::string::npos);
    EXPECT_EQ(notice.find("Reference."), std::string::npos);
}

TEST(SkillLibraryTest, DirectionsUseEffectiveTextAndOnlyReachableToolNames) {
    TempTree t;
    t.skill("user", "notes", "Notes.", "Use `old_tool`.");
    SkillLibrary lib({t.root("user", "user")});
    lib.setBodyResolver([](const Skill&) {
        return ResolvedSkill{"Please remember other_tool_suffix. Avoid `new_tool`, off_tool, denied_tool and blocked_tool.",
                             {}, {"test"}};
    });
    ToolRegistry reg;
    lib.registerTools(reg);
    const auto stub = [](const json&) { return json{}; };
    reg.registerTool("call_tool", "Call.", stub);
    reg.registerTool("search_tools", "Search.", stub);
    for (const auto* name : {"old_tool", "remember", "other_tool", "new_tool", "off_tool", "blocked_tool"}) {
        reg.registerTool(name, "Test tool.", stub);
        ASSERT_TRUE(reg.setListed(name, false));
    }
    reg.registerTool("denied_tool", "Denied.", stub, {}, false, ToolPolicy::DENY);
    ASSERT_TRUE(reg.setListed("denied_tool", false));
    ASSERT_TRUE(reg.setEnabled("off_tool", false));
    reg.withholdTools({"blocked_tool"});

    const auto check = [](const std::string& text) {
        const auto start = text.find("available through call_tool");
        const auto body = text.find("Please remember");
        ASSERT_NE(start, std::string::npos) << text;
        ASSERT_NE(body, std::string::npos);
        ASSERT_LT(start, body);
        const auto notice = text.substr(start, body - start);
        EXPECT_NE(notice.find("new_tool"), std::string::npos);
        EXPECT_NE(notice.find("When a step calls for one"), std::string::npos);
        EXPECT_EQ(notice.find("? marks an optional argument"), std::string::npos);
        EXPECT_NE(text.find("Avoid `new_tool`", body), std::string::npos);
        for (const auto* name : {"old_tool", "remember", "other_tool", "off_tool", "denied_tool", "blocked_tool"}) {
            EXPECT_EQ(notice.find(name), std::string::npos) << name;
        }
    };
    check(reg.executeTool("load_skill", json{{"name", "notes"}}).at("instructions").get<std::string>());
    ASSERT_TRUE(lib.loadSkill("notes"));
    check(lib.renderPrompt());
}

TEST(SkillLibraryTest, LoadSkillRefusesASkillTheAgentCantRun) {
    TempTree t;
    t.raw("user", "image-gen",
          "---\nname: image-gen\ndescription: Make a picture.\nmetadata:\n  gaia:\n"
          "    tools_required:\n      - generate_image\n---\n\nCall generate_image.\n");
    t.skill("user", "data-explore", "Explore a CSV.", "Step 1: profile the columns.");
    SkillLibrary lib({t.root("user", "user")});
    lib.setAvailabilityCheck([](const Skill& s) {
        return skillUnavailableReason(s.name, s.gaia.toolsRequired, "Qwen3.5-4B-GGUF", true, false);
    });
    ToolRegistry reg;
    lib.registerTools(reg);

    json refused = reg.executeTool("load_skill", json{{"name", "image-gen"}});
    EXPECT_EQ(refused["status"], "error");
    const std::string why = refused["error"].get<std::string>();
    EXPECT_NE(why.find("needs generate_image, which isn't offered on Qwen3.5-4B-GGUF"), std::string::npos) << why;
    EXPECT_NE(why.find("larger model"), std::string::npos) << why;
    EXPECT_FALSE(refused.contains("instructions")) << "no instructions the model can't follow";

    EXPECT_EQ(reg.executeTool("load_skill", json{{"name", "data-explore"}})["status"], "success");
}

TEST(SkillLibraryTest, CatalogLeavesOutASkillTheAgentCantRun) {
    TempTree t;
    t.raw("user", "image-gen",
          "---\nname: image-gen\ndescription: Make a picture.\nmetadata:\n  gaia:\n"
          "    tools_required:\n      - generate_image\n---\n\nCall generate_image.\n");
    t.skill("user", "data-explore", "Explore a CSV.", "Step 1: profile the columns.");
    SkillLibrary lib({t.root("user", "user")});
    EXPECT_NE(lib.renderPrompt().find("image-gen"), std::string::npos);
    lib.setAvailabilityCheck([](const Skill& s) {
        return skillUnavailableReason(s.name, s.gaia.toolsRequired, "Qwen3.5-4B-GGUF", true, false);
    });
    const std::string catalog = lib.renderPrompt();
    EXPECT_EQ(catalog.find("image-gen"), std::string::npos) << catalog;
    EXPECT_NE(catalog.find("data-explore"), std::string::npos) << catalog;
}

TEST(SkillUnavailableReasonTest, CompactWithholdsOnlyTheFeatureTools) {
    // check-in's real tools_required: update_memory is withheld only because remember stands in for it.
    EXPECT_EQ(skillUnavailableReason("check-in", {"recall", "search_past_conversations", "remember", "update_memory"},
                                     "Qwen3.5-2B-GGUF", true, false),
              "");
    EXPECT_EQ(skillUnavailableReason("code-search", {"search_code", "git_log"}, "Qwen3.5-2B-GGUF", true, false), "");
    EXPECT_NE(skillUnavailableReason("image-gen", {"generate_image"}, "Qwen3.5-2B-GGUF", true, false), "");
    EXPECT_EQ(skillUnavailableReason("image-gen", {"generate_image"}, "Qwen4-35B-A3B-GGUF", false, false), "");
    EXPECT_EQ(skillUnavailableReason("image-gen", {"generate_image"}, "Qwen3.5-2B-GGUF", true, true), "")
        << "a chosen image model gives a compact model the image tools back";
}

TEST(SkillUnavailableReasonTest, OptionalFeaturesFollowTheSession) {
    const auto all = [](const std::string&) { return true; };
    const auto none = [](const std::string&) { return false; };
    for (const char* tool : {"transcribe_media", "dictate_document", "generate_music", "browser_open", "list_inbox"}) {
        EXPECT_EQ(skillUnavailableReason("s", {tool}, "m", false, false, all), "") << tool;
        EXPECT_NE(skillUnavailableReason("s", {tool}, "m", false, false, none).find(tool), std::string::npos);
    }
    EXPECT_TRUE(unavailableFeaturesPrompt("m", false, false, all).empty());
    const auto missing = unavailableFeaturesPrompt("m", false, false, none);
    EXPECT_NE(missing.find("transcribe"), std::string::npos);
    // What is missing depends on the chat, and it is no news until someone asks for it.
    EXPECT_NE(missing.find("## Only if asked for one of these\nIn this session you can't "), std::string::npos) << missing;
    EXPECT_NE(missing.find("Never bring these up yourself."), std::string::npos) << missing;
    EXPECT_NE(missing.find("install skills"), std::string::npos);
    EXPECT_NE(missing.find("own browser"), std::string::npos);
    const auto desktop = unavailableFeaturesPrompt("m", false, false, [](const std::string& name) {
        return name == "browser_open";
    });
    EXPECT_EQ(desktop.find("own browser"), std::string::npos);
    EXPECT_NE(desktop.find("install skills"), std::string::npos);
    EXPECT_EQ(missing.find("gaiapy"), std::string::npos);
    const auto compact = unavailableFeaturesPrompt("small", true, false, all);
    EXPECT_NE(compact.find("larger model"), std::string::npos);
    EXPECT_TRUE(unavailableFeaturesPrompt("small", true, true, all).empty());
    const auto partial = unavailableFeaturesPrompt("m", false, false, [](const std::string& name) {
        return name == "transcribe_audio" || name == "read_email";
    });
    EXPECT_EQ(partial.find("transcribe recordings"), std::string::npos);
    EXPECT_EQ(partial.find("read email"), std::string::npos);
    EXPECT_NE(partial.find("save speech"), std::string::npos);
}

TEST(SkillLibraryTest, AToolSkillSaysItsToolsAreMissingBeforeItsInstructions) {
    TempTree t;
    t.raw("user", "triage",
          "---\nname: triage\ndescription: Triage a log.\nmetadata:\n  gaia:\n    tools:\n"
          "      - name: triage_logs\n        description: Count the errors.\n---\n\n"
          "Call triage_logs first.\n");
    t.skill("user", "plain", "No tools.", "Just read the file.");
    SkillLibrary lib({t.root("user", "user")});
    ToolRegistry reg;
    lib.registerTools(reg);

    const auto expectNoticeFirst = [](const std::string& text) {
        const size_t notice = text.find("do not exist in this agent: triage_logs.");
        const size_t body = text.find("Call triage_logs first.");
        ASSERT_NE(notice, std::string::npos) << text;
        ASSERT_NE(body, std::string::npos) << text;
        EXPECT_LT(notice, body);
    };
    expectNoticeFirst(reg.executeTool("load_skill", json{{"name", "triage"}})["instructions"].get<std::string>());
    ASSERT_TRUE(lib.loadSkill("triage"));
    expectNoticeFirst(lib.renderPrompt());

    const json plain = reg.executeTool("load_skill", json{{"name", "plain"}});
    EXPECT_EQ(plain["instructions"].get<std::string>().find("do not exist"), std::string::npos);
}

TEST(SkillLibraryTest, ASkillToolTheAgentHasItselfIsNotCalledMissing) {
    TempTree t;
    t.raw("user", "pane",
          "---\nname: pane\ndescription: Drive a page.\nmetadata:\n  gaia:\n    tools:\n"
          "      - name: page_shot\n        description: Take a picture.\n"
          "      - name: page_tabs\n        description: List tabs.\n---\n\nCall pane/page_shot.\n");
    SkillLibrary lib({t.root("user", "user")});
    ToolRegistry reg;
    lib.registerTools(reg);
    const auto told = [&] {
        return reg.executeTool("load_skill", json{{"name", "pane"}})["instructions"].get<std::string>();
    };
    EXPECT_NE(told().find("do not exist in this agent: page_shot, page_tabs."), std::string::npos) << told();

    reg.registerTool("page_tabs", "List tabs.", [](const json&) { return json{}; });
    EXPECT_NE(told().find("This agent has its own page_tabs."), std::string::npos) << told();
    EXPECT_NE(told().find("do not exist in this agent: page_shot."), std::string::npos) << told();
    ASSERT_TRUE(lib.loadSkill("pane"));
    EXPECT_NE(lib.renderPrompt().find("This agent has its own page_tabs."), std::string::npos);

    reg.registerTool("page_shot", "Take a picture.", [](const json&) { return json{}; });
    EXPECT_NE(told().find("This agent has its own page_shot, page_tabs."), std::string::npos) << told();
    EXPECT_EQ(told().find("do not exist"), std::string::npos) << told();

    ASSERT_TRUE(reg.setEnabled("page_shot", false));
    EXPECT_NE(told().find("do not exist in this agent: page_shot."), std::string::npos) << told();
}

TEST(SkillLibraryTest, ASkillSaysWhichBuiltInToolsItNeedsAndThisAgentLacks) {
    TempTree t;
    const auto skill = [&](const std::string& name, const std::string& tools) {
        t.raw("user", name,
              "---\nname: " + name + "\ndescription: Test.\nmetadata:\n  gaia:\n    tools_required:\n" + tools +
                  "---\n\nCall the tools.\n");
    };
    skill("meeting", "      - transcribe_media\n      - remember\n      - read_file\n");
    skill("notes", "      - remember\n      - read_file\n");
    SkillLibrary lib({t.root("user", "user")});
    ToolRegistry reg;
    lib.registerTools(reg);
    // Registered after the library, as the agent does it.
    reg.registerTool("remember", "Remember a fact.", [](const json&) { return json{}; });

    const std::string told =
        reg.executeTool("load_skill", json{{"name", "meeting"}})["instructions"].get<std::string>();
    const size_t notice = told.find("do not exist in this agent: transcribe_media.");
    ASSERT_NE(notice, std::string::npos) << told;
    EXPECT_LT(notice, told.find("Call the tools."));
    ASSERT_TRUE(lib.loadSkill("meeting"));
    EXPECT_NE(lib.renderPrompt().find("do not exist in this agent: transcribe_media."), std::string::npos);

    const json plain = reg.executeTool("load_skill", json{{"name", "notes"}});
    EXPECT_EQ(plain["instructions"].get<std::string>().find("do not exist"), std::string::npos);
}

TEST(SkillLibraryTest, StatusDistinguishesPromptAndChatWithoutReturningInstructions) {
    TempTree t;
    t.skill("user", "coding", "Fix code.", "Private body text.");
    SkillLibrary lib({t.root("user", "user")});
    ToolRegistry tools;
    lib.registerTools(tools);
    auto status = [&] { return tools.executeTool("skill_status", json::object()); };
    const json names = json::array({"coding"});
    const auto initial = status();
    EXPECT_EQ(initial["installed_not_loaded"], names);
    ASSERT_EQ(tools.executeTool("load_skill", {{"name", "coding"}})["status"], "success");
    const auto opened = status();
    EXPECT_EQ(opened["opened_in_chat"], names);
    EXPECT_EQ(opened["loaded_count"], 0);
    EXPECT_EQ(opened["total_prompt_tokens_estimate"], initial["total_prompt_tokens_estimate"]);
    ASSERT_TRUE(lib.loadSkill("coding"));
    const auto pinned = status();
    EXPECT_TRUE(pinned["opened_in_chat"].empty());
    EXPECT_TRUE(pinned["installed_not_loaded"].empty());
    ASSERT_EQ(pinned["loaded"].size(), 1u);
    EXPECT_EQ(pinned["loaded"][0]["name"], "coding");
    EXPECT_GT(pinned["loaded"][0]["prompt_tokens_estimate"], 0);
    EXPECT_GT(pinned["total_prompt_tokens_estimate"], initial["total_prompt_tokens_estimate"]);
    EXPECT_EQ(pinned.dump().find("Private body text."), std::string::npos);
    ASSERT_TRUE(lib.unloadSkill("coding"));
    EXPECT_EQ(status(), initial);
}

TEST(SkillLibraryTest, ClosingAnOpenedSkillRevokesAccessButCannotUnpinAPromptSkill) {
    TempTree t;
    t.skill("user", "coding", "Write and fix code.", "Always run the tests.");
    SkillLibrary lib({t.root("user", "user")});
    ToolRegistry tools;
    lib.registerTools(tools);
    const json args = {{"name", "coding"}};
    ASSERT_EQ(tools.executeTool("load_skill", args)["status"], "success");
    ASSERT_EQ(lib.loadedDirectories().size(), 1u);
    EXPECT_EQ(tools.executeTool("unload_skill", args)["status"], "success");
    EXPECT_TRUE(lib.loadedDirectories().empty());
    EXPECT_EQ(tools.executeTool("unload_skill", args)["status"], "error");

    ASSERT_TRUE(lib.loadSkill("coding"));
    ASSERT_EQ(tools.executeTool("load_skill", args)["status"], "success");
    EXPECT_EQ(tools.executeTool("unload_skill", args)["status"], "error");
    EXPECT_TRUE(lib.isLoaded("coding"));
    ASSERT_TRUE(lib.unloadSkill("coding"));
    EXPECT_TRUE(lib.loadedDirectories().empty());
}

TEST(SkillLibraryTest, ListSkillsSaysWhichSkillsTheModelOpened) {
    TempTree t;
    t.skill("user", "coding", "Write and fix code.", "Always run the tests.");
    t.skill("user", "notes", "Take notes.", "Keep them short.");
    SkillLibrary lib({t.root("user", "user")});
    ToolRegistry reg;
    lib.registerTools(reg);
    const auto loaded = [](const json& listed) {
        std::set<std::string> out;
        for (const auto& s : listed["skills"]) {
            if (s["loaded"].get<bool>()) out.insert(s["name"].get<std::string>());
        }
        return out;
    };

    const json before = reg.executeTool("list_skills", json::object());
    EXPECT_TRUE(loaded(before).empty()) << before.dump();
    EXPECT_FALSE(before.contains("note"));

    ASSERT_EQ(reg.executeTool("load_skill", json{{"name", "coding"}})["status"], "success");
    const json after = reg.executeTool("list_skills", json::object());
    EXPECT_EQ(loaded(after), std::set<std::string>{"coding"}) << after.dump();
    EXPECT_NE(after.value("note", std::string()).find("load_skill"), std::string::npos);
}

// Asked for a skill it lacked, the agent read only the installed list and said there was none.
TEST(SkillLibraryTest, ListSkillsSaysHowToSearchTheHub) {
    TempTree t;
    t.skill("user", "notes", "Take notes.", "Keep them short.");
    SkillLibrary lib({t.root("user", "user")});
    ToolRegistry reg;
    lib.registerTools(reg);
    std::string searched;
    reg.registerTool("search_skill_hub", "Search published skills.", [&](const json& args) {
        searched = args.value("query", "");
        return json{{"status", "success"}};
    }, {{"query", ToolParamType::STRING, false, "Words."}}, false, ToolPolicy::ALLOW);
    reg.registerTool(callToolTool(reg));
    const auto note = [&] { return reg.executeTool("list_skills", json::object()).value("note", std::string()); };

    EXPECT_NE(note().find("call search_skill_hub"), std::string::npos) << note();
    EXPECT_EQ(note().find("call_tool"), std::string::npos) << "call_tool refuses a listed tool: " << note();

    ASSERT_TRUE(reg.setListed("search_skill_hub", false));
    EXPECT_NE(note().find("call_tool with name search_skill_hub"), std::string::npos) << note();
    const json ran = reg.executeTool(
        "call_tool", json{{"name", "search_skill_hub"}, {"arguments", json{{"query", "miles"}}}});
    EXPECT_EQ(ran.value("status", ""), "success") << ran.dump();
    EXPECT_EQ(searched, "miles") << "the route the note gives must run";

    // One note carries both messages.
    ASSERT_EQ(reg.executeTool("load_skill", json{{"name", "notes"}})["status"], "success");
    EXPECT_NE(note().find("search_skill_hub"), std::string::npos) << note();
    EXPECT_NE(note().find("call load_skill again"), std::string::npos) << note();
}

TEST(SkillLibraryTest, ListSkillsLeavesOutAHubTheModelCannotReach) {
    TempTree t;
    t.skill("user", "notes", "Take notes.", "Keep them short.");
    SkillLibrary lib({t.root("user", "user")});
    const auto addHub = [](ToolRegistry& reg, ToolPolicy policy) {
        reg.registerTool("search_skill_hub", "Search published skills.", [](const json&) { return json::object(); },
                         {}, false, policy);
    };
    const auto hasNote = [](ToolRegistry& reg) {
        const json listed = reg.executeTool("list_skills", json::object());
        EXPECT_EQ(listed.value("status", ""), "success") << listed.dump();
        return listed.contains("note");
    };
    {
        ToolRegistry reg;
        lib.registerTools(reg);
        reg.registerTool(callToolTool(reg));
        EXPECT_FALSE(hasNote(reg)) << "no hub tool";
    }
    {
        ToolRegistry reg;
        lib.registerTools(reg);
        reg.registerTool(callToolTool(reg));
        addHub(reg, ToolPolicy::DENY);
        EXPECT_FALSE(hasNote(reg)) << "denied";
    }
    {
        ToolRegistry reg;
        lib.registerTools(reg);
        reg.registerTool(callToolTool(reg));
        addHub(reg, ToolPolicy::ALLOW);
        reg.allowOnlyTools({"list_skills", "load_skill", "call_tool"});
        EXPECT_FALSE(hasNote(reg)) << "outside the allowed tools";
    }
    ToolRegistry reg;
    lib.registerTools(reg);
    reg.registerTool(callToolTool(reg));
    addHub(reg, ToolPolicy::ALLOW);
    EXPECT_TRUE(hasNote(reg));
    ASSERT_TRUE(reg.setEnabled("search_skill_hub", false));
    EXPECT_FALSE(hasNote(reg)) << "switched off";
    ASSERT_TRUE(reg.setEnabled("search_skill_hub", true));
    lib.setCompact(true);
    EXPECT_FALSE(hasNote(reg)) << "compact model";
    lib.setAppGuidance(true);
    const auto appNote = [&] { return reg.executeTool("list_skills", json::object()).value("note", ""); };
    EXPECT_NE(appNote().find("Settings > Abilities > Skills > Add skills"), std::string::npos);
    EXPECT_EQ(appNote().find("search_skill_hub"), std::string::npos);
    lib.setAppGuidance(false);
    lib.setCompact(false);

    // Held back, it can only be run through call_tool.
    ASSERT_TRUE(reg.setListed("search_skill_hub", false));
    EXPECT_TRUE(hasNote(reg));
    ASSERT_TRUE(reg.setListed("call_tool", false));
    EXPECT_FALSE(hasNote(reg)) << "call_tool is not in the model's list";
    ASSERT_TRUE(reg.setListed("call_tool", true));
    ASSERT_TRUE(reg.setEnabled("call_tool", false));
    EXPECT_FALSE(hasNote(reg)) << "call_tool is off";
}

TEST(SkillLibraryTest, ListSkillsChecksTheCurrentInternetAndAttendanceSettings) {
    TempTree tree;
    testsupport::EnvGuard home("GAIA_HOME");
    home.set(tree.path().u8string());
    tree.skill("user", "notes", "Take notes.", "Keep them short.");
    SkillLibrary lib({tree.root("user", "user")});
    GaiaAgent::Options options;
    options.skills = false;  // Use the private library below and no Python service.
    options.webTools = false;
    options.memoryPath = ":memory:";
    options.workspaceRoots = {tree.path().u8string()};
    options.internetOff = std::make_shared<std::atomic<bool>>(false);
    AgentConfig cfg;
    cfg.modelId = "Qwen4-35B-A3B-GGUF";
    cfg.silentMode = true;
    bool unattended = false;
    int searches = 0;
    GaiaAgent agent(cfg, options);
    agent.setUnattendedCheck([&] { return unattended; });
    auto& reg = agent.toolRegistry();
    lib.registerTools(reg);
    reg.registerTool("search_skill_hub", "Search published skills.", [&](const json&) {
        ++searches;
        return json{{"status", "success"}};
    }, {{"query", ToolParamType::STRING, false, "Words."}}, false, ToolPolicy::ALLOW);
    const auto note = [&] {
        const auto listed = reg.executeTool("list_skills", json::object());
        EXPECT_EQ(listed.value("status", ""), "success") << listed.dump();
        EXPECT_EQ(listed.at("skills").size(), 1u);
        return listed.value("note", "");
    };
    for (bool direct : {true, false}) {
        ASSERT_TRUE(reg.setListed("search_skill_hub", direct));
        const auto expected = direct ? "call search_skill_hub" : "call_tool with name search_skill_hub";
        EXPECT_NE(note().find(expected), std::string::npos);
        options.internetOff->store(true);
        EXPECT_TRUE(note().empty());
        const auto offline = reg.executeTool("search_skill_hub", json::object());
        EXPECT_EQ(offline.value("status", ""), "error");
        EXPECT_FALSE(offline.value("executed", true));
        EXPECT_NE(offline.value("error", "").find("Turn it on"), std::string::npos);
        lib.setAppGuidance(true);
        for (bool compact : {false, true}) {
            lib.setCompact(compact);
            EXPECT_NE(note().find("installed skills only"), std::string::npos);
            EXPECT_NE(note().find("Settings > Abilities > Skills > Add skills"), std::string::npos);
            EXPECT_EQ(note().find("search_skill_hub"), std::string::npos);
        }
        lib.setCompact(false);
        options.internetOff->store(false);
        unattended = true;
        EXPECT_NE(note().find("Add skills"), std::string::npos);
        EXPECT_EQ(note().find("search_skill_hub"), std::string::npos);
        lib.setAppGuidance(false);
        EXPECT_TRUE(note().empty());
        EXPECT_EQ(reg.executeTool("search_skill_hub", json::object()).value("status", ""), "error");
        unattended = false;
        EXPECT_NE(note().find(expected), std::string::npos);
    }
    EXPECT_EQ(searches, 0);
}

TEST(SkillLibraryTest, LoaderSeamPutsBodyInPrompt) {
    TempTree t;
    t.skill("user", "coding", "Write and fix code.", "Always run the tests.");
    SkillLibrary lib({t.root("user", "user")});
    EXPECT_FALSE(lib.loadSkill("absent"));
    ASSERT_TRUE(lib.loadSkill("coding"));
    EXPECT_TRUE(lib.isLoaded("coding"));
    EXPECT_NE(lib.renderPrompt().find("Always run the tests."), std::string::npos);
    EXPECT_TRUE(lib.unloadSkill("coding"));
    EXPECT_EQ(lib.renderPrompt().find("Always run the tests."), std::string::npos);
}

TEST(SkillLibraryTest, RefreshDiscoversAddedSkillsAndPrunesRemovedLoadedSkills) {
    TempTree t;
    t.skill("user", "alpha", "Alpha skill.", "Alpha body.");
    SkillLibrary lib({t.root("user", "user")});
    ASSERT_TRUE(lib.loadSkill("alpha"));
    EXPECT_TRUE(lib.isLoaded("alpha"));

    // Add a new skill and remove the previously loaded skill on disk.
    t.skill("user", "beta", "Beta skill.", "Beta body.");
    fs::remove_all(t.path() / "user" / "alpha");

    lib.refresh();
    EXPECT_EQ(lib.skills().count("beta"), 1u);
    EXPECT_EQ(lib.skills().count("alpha"), 0u);
    EXPECT_FALSE(lib.isLoaded("alpha")) << "removed skill should be pruned from loaded_";
    const std::string prompt = lib.renderPrompt();
    EXPECT_NE(prompt.find("- beta: Beta skill."), std::string::npos);
    EXPECT_EQ(prompt.find("Alpha body."), std::string::npos);
}

TEST(SkillLibraryTest, RealHubSkillsParse) {
    // The skills GAIA ships must load in the native runtime unchanged.
    const fs::path hub = fs::path(GAIA_CPP_SOURCE_DIR) / ".." / "hub" / "skills";
    if (!fs::is_directory(hub)) GTEST_SKIP() << "hub/skills not present in this checkout";
    SkillLibrary lib({SkillRoot{"agent-bundled", hub.string(), true, false}});
    EXPECT_TRUE(lib.failures().empty()) << lib.failures()[0];
    EXPECT_GE(lib.skills().size(), 10u);
    for (const auto& [name, _] : lib.skills()) {
        EXPECT_NO_THROW(lib.loadFull(name)) << name;
    }
}

TEST(SkillLibraryTest, TheBrowserPaneSkillFitsTheToolsThisAgentHas) {
    const fs::path hub = fs::path(GAIA_CPP_SOURCE_DIR) / ".." / "hub" / "skills";
    if (!fs::is_directory(hub)) GTEST_SKIP() << "hub/skills not present in this checkout";
    SkillLibrary lib({SkillRoot{"agent-bundled", hub.string(), true, false}});
    ToolRegistry reg;
    lib.registerTools(reg);
    BrowserPaneSession::registerTools(reg, std::make_shared<BrowserPaneSession>("chat"), nullptr);

    const std::string told =
        reg.executeTool("load_skill", json{{"name", "browser-pane"}})["instructions"].get<std::string>();
    const std::string lead = "do not exist in this agent: ";
    const size_t at = told.find(lead);
    ASSERT_NE(at, std::string::npos) << told;
    const std::string missing = ", " + told.substr(at + lead.size(), told.find('.', at) - at - lead.size()) + ",";
    EXPECT_NE(missing.find(", browser_logs,"), std::string::npos) << missing;
    for (const auto& [name, tool] : reg.allTools()) {
        EXPECT_EQ(missing.find(", " + name + ","), std::string::npos) << name << " exists here: " << missing;
    }
    EXPECT_NE(told.find("look again only after you change something"), std::string::npos);
    EXPECT_NE(told.find("never start Chrome, Edge or another browser"), std::string::npos);
}

TEST(SkillLibraryTest, RealHubSkillsKeepTheirWholeDescriptionInTheCatalog) {
    // A description cut short loses its "Use for ..." trigger, so the skill is never loaded.
    const fs::path hub = fs::path(GAIA_CPP_SOURCE_DIR) / ".." / "hub" / "skills";
    if (!fs::is_directory(hub)) GTEST_SKIP() << "hub/skills not present in this checkout";
    SkillLibrary lib({SkillRoot{"agent-bundled", hub.string(), true, false}});
    const std::string prompt = lib.renderPrompt();
    for (const auto& [name, skill] : lib.skills()) {
        std::string oneLine = skill.description;
        for (char& c : oneLine) {
            if (c == '\n' || c == '\r') c = ' ';
        }
        EXPECT_NE(prompt.find("- " + name + ": " + oneLine + "\n"), std::string::npos) << name;
    }
}

TEST(SkillLibraryTest, CatalogDescriptionIsCappedLikePython) {
    TempTree t;
    std::string longDescription;
    for (int i = 0; i < 100; ++i) longDescription += "word ";
    t.skill("user", "verbose", longDescription, "Body.");
    SkillLibrary lib({t.root("user", "user")});
    const std::string prompt = lib.renderPrompt();
    const size_t start = prompt.find("- verbose: ");
    ASSERT_NE(start, std::string::npos);
    const std::string line = prompt.substr(start, prompt.find('\n', start) - start);
    EXPECT_EQ(line, "- verbose: " + longDescription.substr(0, 480) + "…");
}

TEST(SkillLibraryTest, InstallValidatesCopiesAndReplaces) {
    TempTree t;
    t.skill("src", "data-explore", "Explore a CSV.", "Version one.");
    const std::string dest = (t.path() / "installed").string();
    const std::string where = SkillLibrary::installFromFolder((t.path() / "src" / "data-explore").string(), dest, true);
    EXPECT_TRUE(fs::is_regular_file(fs::path(where) / "SKILL.md"));

    t.skill("src2", "data-explore", "Explore a CSV.", "Version two.");
    SkillLibrary::installFromFolder((t.path() / "src2" / "data-explore").string(), dest, true);
    SkillLibrary lib({SkillRoot{"user", dest, true, false}});
    EXPECT_NE(lib.loadFull("data-explore").body.find("Version two."), std::string::npos);
    for (const auto& e : fs::directory_iterator(dest)) {
        EXPECT_NE(e.path().filename().string()[0], '.') << "no staging leftovers";
    }

    EXPECT_TRUE(SkillLibrary::removeInstalled("data-explore", dest));
    EXPECT_FALSE(SkillLibrary::removeInstalled("data-explore", dest));
    EXPECT_THROW(SkillLibrary::removeInstalled("../etc", dest), SkillError);
}

TEST(SkillLibraryTest, InstallChecksMinimumGaiaVersionBeforeReplacing) {
    TempTree t;
    const auto dest = (t.path() / "installed").u8string();
    const auto source = (t.path() / "src" / "notes").u8string();
    auto write = [&](const std::string& minimum, const std::string& body) {
        t.raw("src", "notes", "---\nname: notes\ndescription: Read notes.\nmetadata:\n  gaia:\n"
                              "    min_gaia_version: " + minimum + "\n---\n" + body + "\n");
    };
    write("0.28.3-rc.1", "Original");
    SkillLibrary::installFromFolder(source, dest, true);
    write("99.0.0", "Incompatible");
    try {
        SkillLibrary::installFromFolder(source, dest, true);
        FAIL() << "A newer core was required.";
    } catch (const SkillError& e) {
        const std::string message = e.what();
        EXPECT_NE(message.find("requires GAIA 99.0.0"), std::string::npos);
        EXPECT_NE(message.find(std::string("You're running ") + ApiServer::version()), std::string::npos);
        EXPECT_NE(message.find("Update GAIA first"), std::string::npos);
    }
    for (const auto* invalid : {"null", "false", "0.28", "v0.28.3", "'>=0.28.3'"}) {
        write(invalid, "Invalid");
        EXPECT_THROW(SkillLibrary::installFromFolder(source, dest, true), SkillValidationError);
    }
    SkillLibrary lib({SkillRoot{"user", dest, true, false}});
    EXPECT_EQ(lib.loadFull("notes").body, "Original");
}

#ifdef _WIN32
TEST(SkillLibraryTest, InstallAndRemoveUnderANonAsciiUserProfile) {
    testsupport::EnvGuard gaia("GAIA_HOME");
    testsupport::EnvGuard config("GAIA_CONFIG_DIR");
    testsupport::EnvGuard profile("USERPROFILE");
    gaia.clear();
    config.clear();
    TempTree t;
    const fs::path profilePath = t.path() / fs::u8path("perfil-\xD0\x96");
    fs::create_directories(profilePath);
    testsupport::setEnvWide(L"USERPROFILE", profilePath.u8string());

    const fs::path userSkills = profilePath / ".gaia" / "skills";
    EXPECT_EQ(fs::u8path(SkillLibrary::userRoot()), userSkills);

    const fs::path sourceDir = t.path() / "src" / "data-explore";
    fs::create_directories(sourceDir);
    std::ofstream(sourceDir / "SKILL.md")
        << "---\nname: data-explore\ndescription: Explore a CSV.\n---\n\nVersion one.\n";

    const std::string where =
        SkillLibrary::installFromFolder(sourceDir.u8string(), SkillLibrary::userRoot(), true);
    EXPECT_EQ(fs::u8path(where), userSkills / "data-explore");
    EXPECT_TRUE(fs::is_regular_file(userSkills / "data-explore" / "SKILL.md"));

    SkillLibrary lib({SkillRoot{"user", SkillLibrary::userRoot(), true, false}});
    ASSERT_EQ(lib.skills().count("data-explore"), 1u);
    EXPECT_NE(lib.loadFull("data-explore").body.find("Version one."), std::string::npos);

    EXPECT_TRUE(SkillLibrary::removeInstalled("data-explore", SkillLibrary::userRoot()));
    EXPECT_FALSE(fs::exists(userSkills / "data-explore"));
}
#endif

TEST(SkillLibraryTest, AHubInstallRefusesANameThatIsNotPlain) {
    // Refused before any request: the name reaches the unpack command line.
    for (const char* name : {"", "x'; touch pwned; '", "a$b", "a b", "-rf", "../x", "a.b"}) {
        try {
            SkillLibrary::installFromHub(name, "1.0.0", "unused", false, nullptr);
            ADD_FAILURE() << name;
        } catch (const SkillError& e) {
            EXPECT_NE(std::string(e.what()).find("Not a skill name"), std::string::npos) << name << ": " << e.what();
        }
    }
}

TEST(SkillLibraryTest, InstallLeftoversAreIgnoredAndDoNotBlockInstalls) {
    TempTree t;
    t.skill("src", "data-explore", "Explore a CSV.", "Version one.");
    t.skill("installed", ".data-explore.installing", "Explore a CSV.", "Half-copied.");
    t.skill("installed", ".data-explore.installing-1a2b-0", "Explore a CSV.", "Half-copied.");
    t.skill("installed", ".data-explore.old-1a2b-0", "Explore a CSV.", "Superseded.");
    const std::string dest = (t.path() / "installed").string();

    SkillLibrary before({SkillRoot{"user", dest, true, false}});
    EXPECT_TRUE(before.failures().empty()) << before.failures()[0];

    EXPECT_NO_THROW(
        SkillLibrary::installFromFolder((t.path() / "src" / "data-explore").string(), dest, true));
    EXPECT_TRUE(fs::exists(fs::path(dest) / ".data-explore.installing-1a2b-0"))
        << "a staging folder that may belong to a running install is left alone";
    SkillLibrary after({SkillRoot{"user", dest, true, false}});
    EXPECT_TRUE(after.failures().empty()) << after.failures()[0];
    EXPECT_EQ(after.skills().count("data-explore"), 1u);
}

TEST(SkillLibraryTest, InstallRefusesBundlesWithSymlinks) {
    TempTree t;
    t.skill("src", "data-explore", "Explore a CSV.", "Body.");
    std::ofstream(t.path() / "outside.txt") << "not part of the bundle\n";
    std::error_code ec;
    fs::create_symlink(t.path() / "outside.txt", t.path() / "src" / "data-explore" / "notes.txt", ec);
    if (ec) GTEST_SKIP() << "this account can't create symlinks: " << ec.message();
    const std::string dest = (t.path() / "installed").string();
    EXPECT_THROW(
        SkillLibrary::installFromFolder((t.path() / "src" / "data-explore").string(), dest, true),
        SkillError);
    EXPECT_FALSE(fs::exists(fs::path(dest) / "data-explore"));
}

TEST(SkillLibraryTest, InstallRefusesInvalidSkills) {
    TempTree t;
    t.raw("src", "broken", "no frontmatter\n");
    EXPECT_THROW(SkillLibrary::installFromFolder((t.path() / "src" / "broken").string(),
                                                 (t.path() / "dest").string()),
                 SkillError);
    // Folder name must match the skill's name.
    t.skill("src", "wrong-folder", "x", "y");
    fs::rename(t.path() / "src" / "wrong-folder", t.path() / "src" / "other-name");
    EXPECT_THROW(SkillLibrary::installFromFolder((t.path() / "src" / "other-name").string(),
                                                 (t.path() / "dest").string()),
                 SkillError);
    EXPECT_THROW(SkillLibrary::installFromFolder((t.path() / "nowhere").string(),
                                                 (t.path() / "dest").string()),
                 SkillError);
}

#ifdef _WIN32
// The bundled skills ship beside gaiacpp.exe, so the root follows the running
// executable's folder (GetModuleFileNameW), not the process's current folder.
TEST(SkillLibraryTest, BundledRootIsBesideTheExecutableNotTheWorkingFolder) {
    wchar_t exe[MAX_PATH];
    const DWORD n = GetModuleFileNameW(nullptr, exe, MAX_PATH);
    ASSERT_GT(n, 0u);
    ASSERT_LT(n, static_cast<DWORD>(MAX_PATH));
    const fs::path expected = fs::path(std::wstring(exe, n)).parent_path() / "skills";

    const fs::path before = fs::current_path();
    const fs::path elsewhere = fs::temp_directory_path() /
                               ("gaia-skill-exe-cwd-" + std::to_string(GetCurrentProcessId()));
    fs::create_directories(elsewhere);
    fs::current_path(elsewhere);
    const std::vector<SkillRoot> roots = SkillLibrary::defaultRoots();
    fs::current_path(before);
    std::error_code ec;
    fs::remove_all(elsewhere, ec);

    bool seen = false;
    for (const auto& root : roots) {
        if (root.label != "agent-bundled") continue;
        seen = true;
        EXPECT_EQ(fs::path(root.path), expected) << "the bundled root follows the executable, not the working folder";
        EXPECT_TRUE(root.listed);
        EXPECT_FALSE(root.readOnly);
    }
    EXPECT_TRUE(seen) << "defaultRoots has no agent-bundled root";
}
#endif

namespace {

void writeTextFile(const fs::path& file, const std::string& content) {
    fs::create_directories(file.parent_path());
    std::ofstream out(file, std::ios::binary);
    out << content;
}

fs::path setupClaudePluginsHome(const fs::path& base) {
    const fs::path home = base / "home";
    const fs::path cache = home / ".claude" / "plugins" / "cache" / "market";
    const fs::path garden = cache / "garden-kit" / "1.0.0";
    writeTextFile(garden / "skills" / "plant-care" / "SKILL.md",
                  "---\nname: plant-care\ndescription: Care for a houseplant.\n---\n\nPLANT-CARE-BODY\n");
    const fs::path old = cache / "old-tools" / "0.1.0";
    writeTextFile(old / "skills" / "legacy" / "SKILL.md",
                  "---\nname: legacy\ndescription: Old reports.\n---\n\nLEGACY-BODY\n");
    const fs::path solo = cache / "solo" / "2.0.0";
    writeTextFile(solo / "SKILL.md", "---\nname: solo\ndescription: One skill.\n---\n\nSOLO-BODY\n");
    writeTextFile(solo / ".claude-plugin" / "plugin.json", R"({"name": "solo", "skills": ["./"]})");

    const json registry = {
        {"version", 2},
        {"plugins",
         {{"garden-kit@market", json::array({{{"scope", "user"}, {"installPath", garden.u8string()}}})},
          {"old-tools@market", json::array({{{"scope", "user"}, {"installPath", old.u8string()}}})},
          {"solo@market", json::array({{{"scope", "user"}, {"installPath", solo.u8string()}}})}}}};
    writeTextFile(home / ".claude" / "plugins" / "installed_plugins.json", registry.dump(2));
    writeTextFile(home / ".claude" / "settings.json",
                  R"({"enabledPlugins": {"garden-kit@market": true, "old-tools@market": false}})");
    writeTextFile(home / ".claude" / "skills" / "notes" / "SKILL.md",
                  "---\nname: notes\ndescription: Take notes.\n---\n\nNOTES-BODY\n");
    return home;
}

}  // namespace

TEST(SkillLibraryTest, EnabledClaudePluginsAreNamedAndLoadLikeClaudeCode) {
    TempTree t;
    const fs::path home = setupClaudePluginsHome(t.path());
    testsupport::EnvGuard homeEnv("HOME");
    testsupport::EnvGuard profileEnv("USERPROFILE");
    homeEnv.set(home.u8string());
    profileEnv.set(home.u8string());

    std::vector<SkillRoot> roots;
    roots.push_back({"claude-import", (home / ".claude" / "skills").u8string(), false, true});
    for (auto& r : SkillLibrary::claudePluginSkillRoots()) roots.push_back(std::move(r));

    SkillLibrary lib(std::move(roots));
    ASSERT_TRUE(lib.failures().empty()) << lib.failures()[0];
    ASSERT_EQ(lib.skills().size(), 3u);
    EXPECT_EQ(lib.skills().count("garden-kit:plant-care"), 1u);
    EXPECT_EQ(lib.skills().count("solo:solo"), 1u);
    EXPECT_EQ(lib.skills().count("notes"), 1u);
    EXPECT_EQ(lib.skills().count("old-tools:legacy"), 0u);

    const Skill& plant = lib.skills().at("garden-kit:plant-care");
    EXPECT_EQ(plant.root, "claude-import");
    EXPECT_TRUE(plant.readOnly);

    const Skill loaded = lib.loadFull("garden-kit:plant-care");
    EXPECT_EQ(loaded.name, "garden-kit:plant-care");
    EXPECT_NE(loaded.body.find("PLANT-CARE-BODY"), std::string::npos);

    const Skill solo = lib.loadFull("solo:solo");
    EXPECT_EQ(solo.name, "solo:solo");
    EXPECT_NE(solo.body.find("SOLO-BODY"), std::string::npos);

    // Manifest skill-set loads still refuse Claude imports, while explicit user activation loads them.
    EXPECT_FALSE(lib.loadSkill("garden-kit:plant-care"));
    const Skill activated = lib.activateSkill("garden-kit:plant-care");
    EXPECT_EQ(activated.name, "garden-kit:plant-care");
    EXPECT_TRUE(lib.isLoaded("garden-kit:plant-care"));
    EXPECT_NE(lib.renderPrompt().find("PLANT-CARE-BODY"), std::string::npos);
}

TEST(SkillLibraryTest, ProjectSettingsOverrideClaudePluginsAndBrokenJsonFailsSafe) {
    TempTree t;
    const fs::path home = setupClaudePluginsHome(t.path());
    testsupport::EnvGuard homeEnv("HOME");
    testsupport::EnvGuard profileEnv("USERPROFILE");
    homeEnv.set(home.u8string());
    profileEnv.set(home.u8string());

    const fs::path project = t.path() / "project";
    writeTextFile(project / ".claude" / "settings.json",
                  R"({"enabledPlugins": {"garden-kit@market": false, "old-tools@market": true}})");

    auto selectedProject = project;
#ifndef _WIN32
    selectedProject = t.path() / "alias";
    fs::create_directory_symlink(project, selectedProject);
#endif
    SkillLibrary first(SkillLibrary::claudePluginSkillRoots(selectedProject.u8string()));
    EXPECT_EQ(first.skills().count("garden-kit:plant-care"), 0u);
    EXPECT_EQ(first.skills().count("old-tools:legacy"), 1u);

    writeTextFile(project / ".claude" / "settings.local.json",
                  R"({"enabledPlugins": {"garden-kit@market": true}})");
    SkillLibrary second(SkillLibrary::claudePluginSkillRoots(project.u8string()));
    EXPECT_EQ(second.skills().count("garden-kit:plant-care"), 1u);
    EXPECT_EQ(second.skills().count("old-tools:legacy"), 1u);

    writeTextFile(project / ".claude" / "settings.local.json", "[");
    EXPECT_TRUE(SkillLibrary::claudePluginSkillRoots(project.u8string()).empty());

    testsupport::EnvGuard selected("GAIA_PROJECT_ROOT");
    selected.set("project");
    EXPECT_EQ(SkillLibrary::projectRoot(t.path().u8string()), fs::canonical(project).u8string());
#ifndef _WIN32
    const auto linked = project / ".claude" / "settings.local.json";
    const auto outside = t.path() / "unrelated.json";
    writeTextFile(outside, R"({"enabledPlugins": {"garden-kit@market": true}})");
    fs::remove(linked);
    fs::create_symlink(outside, linked);
    EXPECT_TRUE(SkillLibrary::claudePluginSkillRoots(project.u8string()).empty());
#endif
}

TEST(SkillLibraryTest, MissingOrBrokenPluginRegistryDoesNotBreakOtherSkills) {
    TempTree t;
    const fs::path home = setupClaudePluginsHome(t.path());
    testsupport::EnvGuard homeEnv("HOME");
    testsupport::EnvGuard profileEnv("USERPROFILE");
    homeEnv.set(home.u8string());
    profileEnv.set(home.u8string());

    const fs::path registry = home / ".claude" / "plugins" / "installed_plugins.json";
    fs::remove(registry);
    EXPECT_TRUE(SkillLibrary::claudePluginSkillRoots().empty());

    writeTextFile(registry, "{not json");
    EXPECT_TRUE(SkillLibrary::claudePluginSkillRoots().empty());

    // A non-string manifest name skips that plugin rather than falling back to the registry key.
    const fs::path bad = home / ".claude" / "plugins" / "cache" / "market" / "bad" / "1.0.0";
    writeTextFile(bad / "skills" / "one" / "SKILL.md", "---\nname: one\ndescription: One.\n---\n\nBODY\n");
    writeTextFile(bad / ".claude-plugin" / "plugin.json", R"({"name": 123})");
    const json badReg = {
        {"version", 2},
        {"plugins", {{"bad@market", json::array({{{"scope", "user"}, {"installPath", bad.u8string()}}})}}}};
    writeTextFile(registry, badReg.dump(2));
    EXPECT_TRUE(SkillLibrary::claudePluginSkillRoots().empty());
}

TEST(SkillLibraryTest, PluginManifestRejectsTraversalAndDeduplicatesFolders) {
    TempTree t;
    const fs::path home = t.path() / "home";
    const fs::path outside = t.path() / "outside";
    writeTextFile(outside / "escape" / "SKILL.md",
                  "---\nname: escape\ndescription: Outside plugin.\n---\n\nESCAPE\n");
    const fs::path plugin = home / ".claude" / "plugins" / "cache" / "m" / "safe" / "1.0.0";
    writeTextFile(plugin / "skills" / "ok" / "SKILL.md",
                  "---\nname: ok\ndescription: Safe skill.\n---\n\nOK\n");
    writeTextFile(plugin / ".claude-plugin" / "plugin.json",
                  R"({"name": "safe", "skills": ["../../../../../../outside", "./skills/"]})");
    const json registry = {
        {"version", 2},
        {"plugins", {{"safe@m", json::array({{{"scope", "user"}, {"installPath", plugin.u8string()}}})}}}};
    writeTextFile(home / ".claude" / "plugins" / "installed_plugins.json", registry.dump(2));

    testsupport::EnvGuard homeEnv("HOME");
    testsupport::EnvGuard profileEnv("USERPROFILE");
    homeEnv.set(home.u8string());
    profileEnv.set(home.u8string());

    const auto roots = SkillLibrary::claudePluginSkillRoots();
    ASSERT_EQ(roots.size(), 1u);
    SkillLibrary lib(roots);
    ASSERT_EQ(lib.skills().size(), 1u);
    EXPECT_EQ(lib.skills().count("safe:ok"), 1u);
    EXPECT_EQ(lib.skills().count("safe:escape"), 0u);
}

TEST(SkillLibraryTest, ParseSkillCommandHandlesPluginsMidMessageCodeAndPaths) {
    const std::set<std::string> installed = {"pdf", "docx", "humanizer", "garden-kit:plant-care"};

    auto leading = parseSkillCommand("/pdf make a report", installed);
    ASSERT_TRUE(leading.has_value());
    EXPECT_EQ(*leading, (SkillCommand{"pdf", "make a report", ""}));

    auto mid = parseSkillCommand("water my fern with /garden-kit:plant-care", installed);
    ASSERT_TRUE(mid.has_value());
    EXPECT_EQ(*mid, (SkillCommand{"garden-kit:plant-care", "water my fern with /garden-kit:plant-care", ""}));

    auto upper = parseSkillCommand("rewrite this with /HUMANIZER.", installed);
    ASSERT_TRUE(upper.has_value());
    EXPECT_EQ(upper->name, "humanizer");

    auto arabic = parseSkillCommand("لخّص هذا الملف بـ /pdf؟", installed);
    ASSERT_TRUE(arabic.has_value());
    EXPECT_EQ(arabic->name, "pdf");

    auto firstInstalled = parseSkillCommand("use /nope then /docx and /pdf", installed);
    ASSERT_TRUE(firstInstalled.has_value());
    EXPECT_EQ(firstInstalled->name, "docx");

    const std::string lead = "[This chat is working in folder /w/[x].]\n\n";
    auto withLead = parseSkillCommand(lead + "/pdf go", installed);
    ASSERT_TRUE(withLead.has_value());
    EXPECT_EQ(*withLead, (SkillCommand{"pdf", "go", lead}));

    auto noBlankLine = parseSkillCommand("[note]\n/pdf go", installed);
    ASSERT_TRUE(noBlankLine.has_value());
    EXPECT_EQ(*noBlankLine, (SkillCommand{"pdf", "[note]\n/pdf go", ""}));

    for (const char* rejected : {"", "pdf", "/", "/tmp/x.txt", "/pdf.txt", "/-pdf", "/pdf--x", "/a:b:c",
                                 "/:pdf", "https://example.com/pdf", "and/pdf", "(/pdf)", "`/pdf`",
                                 "```\n/pdf\n```", "````\n```\n/pdf\n````", "```\nunclosed /pdf",
                                 "/zzz do it", "/garden-kit:"}) {
        EXPECT_FALSE(parseSkillCommand(rejected, installed).has_value()) << rejected;
    }

    auto afterCode = parseSkillCommand("```\n/pdf\n```\nrewrite that with /humanizer", installed);
    ASSERT_TRUE(afterCode.has_value());
    EXPECT_EQ(afterCode->name, "humanizer");

    EXPECT_TRUE(namesASkill("ask /anything at all"));
    EXPECT_FALSE(namesASkill("see /etc/hosts and https://x.test/pdf"));
    EXPECT_FALSE(namesASkill("run `gaia /pdf` for it"));

    const std::string okMsg = skillCommandMessage({"pdf", "make a report", ""}, true, "/s/pdf", "No reportlab.");
    EXPECT_EQ(okMsg,
              "[GAIA: the user typed /pdf to run the pdf skill. It is loaded and its instructions are in your "
              "system prompt. Follow them for this request. Paths in those instructions are relative to /s/pdf. "
              "No reportlab.]\n\nmake a report");

    const std::string errMsg =
        skillCommandMessage({"pdf", "make a report", "[note]\n\n"}, false, "", "Skills are disabled for this run.");
    EXPECT_NE(errMsg.find("[note]\n\n[GAIA: the user typed /pdf"), std::string::npos);
    EXPECT_NE(errMsg.find("Do not attempt their request without the skill."), std::string::npos);
    EXPECT_NE(errMsg.find("Their request was: make a report"), std::string::npos);
}

// tests/fixtures/skill_command_cases.json: the cases the Python agent, the Agent UI and the TUI read too.
TEST(SkillLibraryTest, ParseSkillCommandReadsTheSharedCasesAsPythonDoes) {
    // Python splits words at any Unicode space; gaiacpp splits at ASCII ones only.
    const std::set<std::string> unicodeSpaces = {"nbsp-after", "nbsp-before", "nbsp-leading",
                                                 "ideographic-space-after"};
    std::ifstream in(fs::u8path(GAIA_REPO_FIXTURES_DIR) / "skill_command_cases.json");
    ASSERT_TRUE(in) << "tests/fixtures/skill_command_cases.json is missing";
    const json fixture = json::parse(in);
    std::set<std::string> differed;
    int checked = 0;
    for (const auto& c : fixture["cases"]) {
        const std::string id = c["id"].get<std::string>();
        const auto names = c["installed"].get<std::vector<std::string>>();
        const auto found = parseSkillCommand(c["text"].get<std::string>(), {names.begin(), names.end()});
        std::optional<SkillCommand> want;
        if (!c["name"].is_null()) {
            want = SkillCommand{c["name"].get<std::string>(), c["request"].get<std::string>(),
                                c["lead"].get<std::string>()};
        }
        if (unicodeSpaces.count(id)) {
            if (found != want) differed.insert(id);
            continue;
        }
        ASSERT_EQ(found.has_value(), want.has_value()) << id;
        if (want) {
            EXPECT_EQ(found->name, want->name) << id;
            EXPECT_EQ(found->request, want->request) << id;
            EXPECT_EQ(found->lead, want->lead) << id;
        }
        ++checked;
    }
    EXPECT_GT(checked, 30);
    EXPECT_EQ(differed, unicodeSpaces) << "gaiacpp now reads a listed case as Python does: take it off the list";
}

// ---- skill-lock.json: tests/fixtures/skill_lock is what Python's install wrote ----

namespace {

const fs::path kLockFixture = fs::u8path(GAIA_REPO_FIXTURES_DIR) / "skill_lock";

json readJson(const fs::path& file) {
    std::ifstream in(file, std::ios::binary);
    EXPECT_TRUE(in) << file.string() << " is missing";
    return json::parse(in);
}

void writeBytes(const fs::path& file, const std::string& bytes) {
    std::ofstream(file, std::ios::binary | std::ios::trunc) << bytes;
}

std::string readBytes(const fs::path& file) {
    std::ifstream in(file, std::ios::binary);
    return std::string((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
}

/// A skill folder whose SKILL.md claims `tier` and declares `permissions`.
fs::path tieredSkill(const fs::path& root, const std::string& name, const std::string& tier,
                     const std::vector<std::string>& permissions) {
    std::string text = "---\nname: " + name + "\ndescription: A test skill.\nversion: 1.0.0\nmetadata:\n  gaia:\n"
                       "    security_tier: " + tier + "\n";
    if (!permissions.empty()) text += "    permissions:\n";
    for (const auto& permission : permissions) text += "      - " + permission + "\n";
    text += "---\n\nBody of " + name + ".\n";
    fs::create_directories(root / name);
    writeBytes(root / name / "SKILL.md", text);
    return root / name;
}

/// Record `skill` in root's skill-lock.json as a hub install at `tier`, with its current bytes.
void lockAsHubInstall(const fs::path& root, const std::string& skill, const std::string& tier) {
    const fs::path file = root / "skill-lock.json";
    json document = fs::exists(file) ? readJson(file) : json{{"schema_version", 1}, {"skills", json::object()}};
    document["skills"][skill] = {{"name", skill},
                                 {"version", "1.0.0"},
                                 {"source", "hub"},
                                 {"installed_tier", tier},
                                 {"content_digest", skillContentDigest((root / skill).u8string())},
                                 {"digest_engine", "gaia-skill-audit/0.2.0"}};
    writeBytes(file, document.dump(2));
}

std::string loadError(const SkillLibrary& lib, const std::string& name) {
    try {
        lib.loadFull(name);
    } catch (const SkillError& e) {
        return e.what();
    }
    return "";
}

/// The fixture bundle and its lock, laid out as an installed user root.
fs::path installedLockFixture(const TempTree& t) {
    const fs::path root = t.path() / "skills";
    fs::create_directories(root);
    fs::copy(kLockFixture / "bundle" / "lock-demo", root / "lock-demo", fs::copy_options::recursive);
    fs::copy_file(kLockFixture / "skill-lock.json", root / "skill-lock.json");
    return root;
}

}  // namespace

TEST(SkillLockTest, ComputesTheDigestPythonRecorded) {
    const json entry = readJson(kLockFixture / "skill-lock.json")["skills"]["lock-demo"];
    ASSERT_NE(readBytes(kLockFixture / "bundle" / "lock-demo" / "refs" / "notes.md").find("\r\n"), std::string::npos)
        << "the fixture must check out byte for byte (.gitattributes: -text)";
    EXPECT_EQ(skillContentDigest((kLockFixture / "bundle" / "lock-demo").u8string()),
              entry["content_digest"].get<std::string>());
}

TEST(SkillLockTest, DigestLeavesOutCachesAndFollowsRenames) {
    TempTree t;
    const fs::path dir = tieredSkill(t.path(), "plain", "experimental", {});
    const std::string before = skillContentDigest(dir.u8string());
    fs::create_directories(dir / "__pycache__");
    writeBytes(dir / "__pycache__" / "tools.cpython-312.pyc", "cache");
    fs::create_directories(dir / "scripts" / ".git");
    writeBytes(dir / "scripts" / ".git" / "HEAD", "ref");
    EXPECT_EQ(skillContentDigest(dir.u8string()), before) << "a cache written by loading the skill is not drift";

    writeBytes(dir / "notes.md", "x");
    const std::string withNotes = skillContentDigest(dir.u8string());
    EXPECT_NE(withNotes, before);
    fs::rename(dir / "notes.md", dir / "other.md");
    EXPECT_NE(skillContentDigest(dir.u8string()), withNotes) << "the path is part of the digest";
}

TEST(SkillLockTest, LoadsASkillPythonInstalledAndRefusesItAfterOneByteChanges) {
    TempTree t;
    const fs::path root = installedLockFixture(t);
    SkillLibrary lib({SkillRoot{"user", root.u8string(), true, false}});
    ToolRegistry reg;
    lib.registerTools(reg);

    const json loaded = reg.executeTool("load_skill", json{{"name", "lock-demo"}});
    ASSERT_EQ(loaded["status"], "success") << loaded.dump();
    EXPECT_EQ(loaded["tier"], "community");

    const fs::path notes = root / "lock-demo" / "refs" / "notes.md";
    std::string bytes = readBytes(notes);
    bytes[0] = static_cast<char>(bytes[0] ^ 0x01);
    writeBytes(notes, bytes);

    const std::string why = loadError(lib, "lock-demo");
    EXPECT_NE(why.find("Refusing to load skill 'lock-demo': it no longer matches skill-lock.json."), std::string::npos)
        << why;
    EXPECT_NE(why.find("no longer hash to the digest recorded at install"), std::string::npos) << why;
    EXPECT_NE(why.find("gaiacpp skills install lock-demo"), std::string::npos) << why;
    EXPECT_EQ(reg.executeTool("load_skill", json{{"name", "lock-demo"}})["status"], "error");
    EXPECT_THROW(lib.activateSkill("lock-demo"), SkillError) << "a /name command goes through the same check";
    EXPECT_THROW(lib.loadSkill("lock-demo"), SkillError) << "and so does a configured skill set";

    lib.setAppGuidance(true);
    const auto blocked = reg.executeTool("load_skill", json{{"name", "lock-demo"}});
    ASSERT_EQ(blocked["status"], "error") << blocked.dump();
    const auto app = blocked.value("error", "");
    EXPECT_NE(app.find("changed after installation"), std::string::npos) << app;
    EXPECT_NE(app.find("trusted source"), std::string::npos) << app;
    EXPECT_EQ(app.find("gaiacpp skills"), std::string::npos) << app;
    EXPECT_EQ(app.find("gaia skill"), std::string::npos) << app;
    EXPECT_THROW(lib.activateSkill("lock-demo"), SkillError);
    lib.setAppGuidance(false);
    EXPECT_EQ(loadError(lib, "lock-demo"), why);
}

TEST(SkillLockTest, RefusesAnAddedFileAndAChangedVersion) {
    TempTree t;
    const fs::path root = installedLockFixture(t);
    SkillLibrary lib({SkillRoot{"user", root.u8string(), true, false}});
    writeBytes(root / "lock-demo" / "extra.md", "added after install\n");
    EXPECT_NE(loadError(lib, "lock-demo").find("no longer hash"), std::string::npos);
    fs::remove(root / "lock-demo" / "extra.md");
    EXPECT_EQ(loadError(lib, "lock-demo"), "");

    std::string manifest = readBytes(root / "lock-demo" / "SKILL.md");
    manifest.replace(manifest.find("version: 1.0.0"), 14, "version: 9.0.0");
    writeBytes(root / "lock-demo" / "SKILL.md", manifest);
    EXPECT_NE(loadError(lib, "lock-demo").find("skill-lock.json records version 1.0.0, but the installed SKILL.md "
                                              "declares 9.0.0."),
              std::string::npos);
}

TEST(SkillLockTest, RefusesATierRaisedInTheSkillsOwnFrontMatter) {
    TempTree t;
    const fs::path root = t.path() / "skills";
    // Installed at experimental, so a changed file alone would only warn: the raised claim refuses it.
    tieredSkill(root, "modest", "experimental", {});
    lockAsHubInstall(root, "modest", "experimental");
    SkillLibrary lib({SkillRoot{"user", root.u8string(), true, false}});
    writeBytes(root / "modest" / "notes.md", "added after install\n");
    EXPECT_EQ(loadError(lib, "modest"), "") << "no signature backed this copy, so a change only warns";

    tieredSkill(root, "modest", "verified", {});
    const std::string why = loadError(lib, "modest");
    EXPECT_NE(why.find("now claims security tier 'verified' \xE2\x80\x94 above the 'experimental' that install "
                       "enforced from its signature."),
              std::string::npos)
        << why;

    // A community install is signature-backed, so even a lowered claim refuses it.
    tieredSkill(root, "careful", "community", {});
    lockAsHubInstall(root, "careful", "community");
    lib.refresh();
    tieredSkill(root, "careful", "experimental", {});
    EXPECT_NE(loadError(lib, "careful").find("below the 'community'"), std::string::npos);
}

TEST(SkillLockTest, ASkillWithNoLockEntryLoadsAsWritten) {
    TempTree t;
    const fs::path root = t.path() / "skills";
    tieredSkill(root, "connector", "verified", {"mcp:connect:mail"});
    SkillLibrary lib({SkillRoot{"user", root.u8string(), true, false}});
    ToolRegistry reg;
    lib.registerTools(reg);

    const json loaded = reg.executeTool("load_skill", json{{"name", "connector"}});
    ASSERT_EQ(loaded["status"], "success") << "a skill the user put there needs no record: " << loaded.dump();
    EXPECT_EQ(loaded["tier"], "verified");
    EXPECT_EQ(SkillLibrary::heldTier(lib.loadFull("connector")), std::nullopt);
}

TEST(SkillLockTest, ABundledSkillIsNotCheckedAgainstTheLock) {
    TempTree t;
    const fs::path root = t.path() / "bundled";
    tieredSkill(root, "connector", "verified", {"mcp:connect:mail"});
    SkillLibrary lib({SkillRoot{"agent-bundled", root.u8string(), true, false},
                      SkillRoot{"claude-import", (t.path() / "claude").u8string(), false, true}});
    tieredSkill(t.path() / "claude", "imported", "verified", {"mcp:connect:mail"});
    lib.refresh();
    ToolRegistry reg;
    lib.registerTools(reg);

    const json loaded = reg.executeTool("load_skill", json{{"name", "connector"}});
    ASSERT_EQ(loaded["status"], "success") << loaded.dump();
    EXPECT_EQ(loaded["tier"], "verified");
    EXPECT_EQ(SkillLibrary::heldTier(lib.loadFull("connector")), std::nullopt);
    EXPECT_EQ(reg.executeTool("load_skill", json{{"name", "imported"}})["status"], "success");
    EXPECT_FALSE(fs::exists(root / "skill-lock.json.lock")) << "reading leaves nothing behind";
}

TEST(SkillLockTest, AnUnreadableLockRefusesInstalledSkillsOnly) {
    TempTree t;
    const fs::path root = t.path() / "skills";
    tieredSkill(root, "plain", "experimental", {});
    tieredSkill(t.path() / "bundled", "shipped", "experimental", {});
    SkillLibrary lib({SkillRoot{"agent-bundled", (t.path() / "bundled").u8string(), true, false},
                      SkillRoot{"user", root.u8string(), true, false}});

    writeBytes(root / "skill-lock.json", "{ not json");
    const std::string why = loadError(lib, "plain");
    EXPECT_NE(why.find("skill-lock.json is not readable JSON"), std::string::npos) << why;
    EXPECT_NE(why.find("GAIA will not silently discard the provenance"), std::string::npos) << why;
    lib.setAppGuidance(true);
    const auto app = loadError(lib, "plain");
    EXPECT_NE(app.find("installation record"), std::string::npos) << app;
    EXPECT_EQ(app.find("gaia skill"), std::string::npos) << app;
    lib.setAppGuidance(false);
    EXPECT_EQ(loadError(lib, "shipped"), "");

    writeBytes(root / "skill-lock.json", R"({"schema_version": 2, "skills": {}})");
    EXPECT_NE(loadError(lib, "plain").find("is schema v2; this GAIA build reads v1"), std::string::npos);

    writeBytes(root / "skill-lock.json", R"({"schema_version": 1, "skills": {"other": {"name": "other"}}})");
    EXPECT_NE(loadError(lib, "plain").find("a lock entry is missing 'name' and/or 'version'"), std::string::npos);

    fs::remove(root / "skill-lock.json");
    EXPECT_EQ(loadError(lib, "plain"), "") << "no lock file is an empty lock";
}

TEST(SkillLockTest, EachTierAllowsWhatPythonsCeilingAllows) {
    const json ceilings = readJson(kLockFixture / "ceilings.json");
    TempTree t;
    const fs::path root = t.path() / "skills";
    int checked = 0;
    for (const auto& tierName : ceilings["tiers"]) {
        const std::string tier = tierName.get<std::string>();
        const json& allowed = ceilings["ceilings"][tier];
        for (const auto& grantName : ceilings["grants"]) {
            const std::string grant = grantName.get<std::string>();
            // scratch:write takes no scope; program:run needs one.
            const std::string declared = grant == "scratch:write" ? grant : grant + ":x";
            fs::remove_all(root);
            tieredSkill(root, "probe", tier, {declared});
            lockAsHubInstall(root, "probe", tier);
            SkillLibrary lib({SkillRoot{"user", root.u8string(), true, false}});
            const bool expected = allowed.is_null() ||
                                  std::find(allowed.begin(), allowed.end(), grantName) != allowed.end();
            const std::string why = loadError(lib, "probe");
            EXPECT_EQ(why.empty(), expected) << tier << " / " << declared << ": " << why;
            if (!expected) {
                EXPECT_NE(why.find("Install a published copy signed at"), std::string::npos) << why;
            }
            ++checked;
        }
    }
    EXPECT_GE(checked, 36);
}

TEST(SkillLockTest, AFolderInstallIsNotRecordedAndDropsAStaleEntry) {
    TempTree t;
    const fs::path root = installedLockFixture(t);
    t.skill("src", "lock-demo", "Edited by hand.", "A local copy.");

    std::string tier;
    SkillLibrary::installFromFolder((t.path() / "src" / "lock-demo").string(), root.u8string(), true, &tier);
    EXPECT_EQ(tier, "experimental");
    EXPECT_FALSE(readJson(root / "skill-lock.json")["skills"].contains("lock-demo"))
        << "the hub copy's entry would refuse the folder's copy as changed";
    SkillLibrary lib({SkillRoot{"user", root.u8string(), true, false}});
    EXPECT_EQ(loadError(lib, "lock-demo"), "");

    t.raw("src", "greedy", "---\nname: greedy\ndescription: x\nmetadata:\n  gaia:\n    permissions:\n"
                           "      - shell:execute:gh\n---\n\nBody.\n");
    SkillLibrary::installFromFolder((t.path() / "src" / "greedy").string(), root.u8string(), true);
    lib.refresh();
    EXPECT_EQ(loadError(lib, "greedy"), "") << "what a folder's skill asks for is the user's choice";
}

TEST(SkillLockTest, RemoveDropsTheLockEntry) {
    TempTree t;
    const fs::path root = installedLockFixture(t);
    EXPECT_TRUE(SkillLibrary::removeInstalled("lock-demo", root.u8string()));
    const json document = readJson(root / "skill-lock.json");
    EXPECT_FALSE(document["skills"].contains("lock-demo"));
    EXPECT_EQ(document["schema_version"], 1);
}

TEST(SkillMatchingTest, GeneralQuestionsDoNotInviteAutomaticActions) {
    for (const auto& q : {"What is RSS and how do feeds work? Answer in two sentences.",
                          "Why does indexing work?", "Explain to me how timers work.",
                          "What is the difference between RSS and Atom?", "What does depreciation mean?"}) {
        EXPECT_TRUE(SkillSuggester::topicQuestion(q)) << q;
    }
    for (const auto& q : {"Why did my server fall over?", "Why did it fail? Here are the logs.",
                          "What does summary.md mean?", "How do I filter a spreadsheet?", "Build slides."}) {
        EXPECT_FALSE(SkillSuggester::topicQuestion(q)) << q;
    }
}

TEST(SkillMatchingTest, LeadIncludesAlreadyLoadedCompetitorsAndCompanionsMustEarnTheirScore) {
    std::map<std::string, Skill> skills;
    for (const char* key : {"code", "slides", "docs", "report"}) skills[key].name = key;
    SkillMatchSettings options;
    std::map<std::string, double> scores{{"slides", .62}, {"report", .61}, {"docs", .39}, {"code", .2}};
    const auto select = [&](std::set<std::string> active = {}, int window = 131072) {
        return SkillSuggester::select(options, skills, scores, active, window);
    };
    EXPECT_TRUE(select().suggested.empty());
    EXPECT_TRUE(select({"slides"}).suggested.empty());
    skills["report"].gaia.extra["pairs_with"] = {"slides"};
    skills["slides"].gaia.extra["pairs_with"] = {"docs"};
    EXPECT_EQ(select().suggested, (std::vector<std::string>{"slides", "report"}));
    EXPECT_TRUE(select().load.empty());
    options.autoload = true;
    EXPECT_EQ(select().load, (std::vector<std::string>{"slides", "report"}));
    EXPECT_EQ(select({}, 65536).load, (std::vector<std::string>{"slides"}));
    scores.at("docs") = .595;
    EXPECT_EQ(select().suggested, (std::vector<std::string>{"slides", "report", "docs"}));
    EXPECT_EQ(select().load, (std::vector<std::string>{"slides"}));
    scores.at("code") = .60;
    EXPECT_FALSE(select().suggested.empty());  // exactly the minimum lead
    EXPECT_TRUE(select().load.empty());
    scores.at("code") = .60 + .0001;
    EXPECT_TRUE(select().suggested.empty());
    scores = {{"slides", .36}};
    EXPECT_TRUE(select().suggested.empty());
    scores.at("slides") = .37;
    EXPECT_EQ(select().suggested, (std::vector<std::string>{"slides"}));
    EXPECT_TRUE(select().load.empty());
    EXPECT_TRUE(select({"slides"}).suggested.empty());
}

TEST(SkillMatchingTest, AutoLoadRequiresAnIntactHubInstallOrABundledSkill) {
    TempTree t;
    const auto root = t.path() / "skills";
    tieredSkill(root, "notes", "community", {});
    SkillLibrary lib({t.root("user", "skills")});
    EXPECT_FALSE(lib.loadMatched("notes", 65536, true));
    lockAsHubInstall(root, "notes", "community");
    ASSERT_TRUE(lib.loadMatched("notes", 65536, false));
    EXPECT_NE(lib.renderPrompt().find("Body of notes"), std::string::npos);
    ToolRegistry tools;
    lib.registerTools(tools);
    EXPECT_EQ(tools.executeTool("unload_skill", {{"name", "notes"}})["status"], "success");
    EXPECT_FALSE(lib.isLoaded("notes"));
    EXPECT_FALSE(lib.loadMatched("notes", 65536, true));
    SkillLibrary rebuilt({t.root("user", "skills")});
    rebuilt.inheritUnloads(lib, true);
    EXPECT_FALSE(rebuilt.loadMatched("notes", 65536, true));
    EXPECT_TRUE(rebuilt.loadSkill("notes"));  // explicit session pin
    ToolRegistry otherTools;
    rebuilt.registerTools(otherTools);
    EXPECT_EQ(otherTools.executeTool("unload_skill", {{"name", "notes"}})["status"], "error");
    SkillLibrary other({t.root("user", "skills")});
    std::ofstream(root / "notes" / "SKILL.md", std::ios::app) << "changed";
    EXPECT_THROW(other.loadMatched("notes", 65536, false), SkillError);
    EXPECT_FALSE(other.isLoaded("notes"));
}

TEST(SkillMatchingTest, ImportedAndExperimentalInstallsAndMissingToolsStaySuggestions) {
    TempTree t;
    const auto root = t.path() / "skills";
    tieredSkill(root, "draft", "experimental", {});
    lockAsHubInstall(root, "draft", "experimental");
    SkillLibrary lib({t.root("user", "skills")});
    EXPECT_FALSE(lib.loadMatched("draft", 65536, true));
    t.skill("project", "coding", "Code", "Do work");
    SkillLibrary imported({t.root("claude-project", "project")});
    EXPECT_FALSE(imported.loadMatched("coding", 65536, true));
    SkillLibrary blocked({t.root("agent-bundled", "project")});
    blocked.setAvailabilityCheck([](const Skill&) { return "missing tool"; });
    EXPECT_FALSE(blocked.loadMatched("coding", 65536, false));
}

TEST(SkillMatchingTest, ReopeningARoleCannotPinItsBinaryGrant) {
    TempTree t;
    tieredSkill(t.path() / "pack", "forge", "verified", {"shell:execute:gh"});
    SkillLibrary lib({t.root("agent-bundled", "pack")});
    lib.setBundleVerifier([](const Skill& skill) { return skill.name == "forge"; });
    ToolRegistry tools;
    lib.registerTools(tools);
    const auto open = [&] {
        const auto result = tools.executeTool("load_skill", {{"name", "forge"}});
        ASSERT_EQ(result.at("status"), "success") << result;
        EXPECT_TRUE(lib.grantsBinary("gh", true));
    };
    open();
    ASSERT_TRUE(lib.loadSkill("forge"));
    for (int turn = 0; turn < 2; ++turn) {
        lib.beginSkillTurn(true);
        lib.deferBodies({"forge"});
        EXPECT_FALSE(lib.grantsBinary("gh", true));
        EXPECT_TRUE(lib.loadedDirectories().empty());
        open();
    }
    lib.activateSkill("forge");
    lib.beginSkillTurn(true);
    lib.deferBodies({"forge"});
    EXPECT_TRUE(lib.grantsBinary("gh", true));
}

TEST(SkillMatchingTest, ShellPermissionNeedsFullAccessAndCannotFollowItBackIntoAskMode) {
    TempTree t;
    tieredSkill(t.path() / "pack", "forge", "verified", {"shell:execute:gh"});
    const auto root = t.root("agent-bundled", "pack");
    SkillLibrary run({root});
    EXPECT_FALSE(run.loadMatched("forge", 65536, true));  // a loose folder is not a bundle
    auto verified = [](const Skill& skill) { return skill.name == "forge"; };
    run.setBundleVerifier(verified);
    EXPECT_FALSE(run.loadMatched("forge", 65536, false));
    EXPECT_FALSE(run.grantsBinary("gh"));
    EXPECT_TRUE(run.loadMatched("forge", 65536, true));
    EXPECT_TRUE(run.grantsBinary("gh", true));
    EXPECT_FALSE(run.grantsBinary("gh", false));
    SkillLibrary ask({root});
    ask.setBundleVerifier(verified);
    ask.inheritUnloads(run, false);
    EXPECT_FALSE(ask.grantsBinary("gh"));
    EXPECT_FALSE(ask.loadMatched("forge", 65536, true));
    run.beginSkillTurn(false);
    EXPECT_FALSE(run.isLoaded("forge"));
    EXPECT_FALSE(run.grantsBinary("gh", true));
    EXPECT_FALSE(run.loadMatched("forge", 65536, true));
}

TEST(SkillMatchingTest, ThreeTurnsThenOnlyACatalogueReminderUntilMatchedAgain) {
    TempTree t;
    t.skill("pack", "notes", "Write notes", "Preserve the source text.");
    SkillLibrary lib({t.root("agent-bundled", "pack")});
    lib.setBundleVerifier([](const Skill& skill) { return skill.name == "notes"; });
    ASSERT_TRUE(lib.loadMatched("notes", 8192, false));
    for (int turn = 0; turn < 3; ++turn) {
        EXPECT_NE(lib.renderPrompt().find("Preserve the source text."), std::string::npos);
        lib.beginSkillTurn(false);
    }
    EXPECT_FALSE(lib.isLoaded("notes"));
    EXPECT_EQ(lib.renderPrompt().find("Preserve the source text."), std::string::npos);
    EXPECT_NE(lib.renderPrompt().find("previously loaded"), std::string::npos);
    EXPECT_TRUE(lib.loadMatched("notes", 8192, false));
    EXPECT_TRUE(lib.unloadSkill("notes"));
    EXPECT_FALSE(lib.loadMatched("notes", 8192, false));
}

TEST(SkillMatchingTest, TheBudgetIncludesTheEffectiveBodiesAlreadyLoaded) {
    TempTree t;
    t.skill("pack", "one", "Review", std::string(3000, 'a'));
    t.skill("pack", "two", "Write", std::string(3000, 'b'));
    SkillLibrary lib({t.root("agent-bundled", "pack")});
    lib.setBundleVerifier([](const Skill&) { return true; });
    ASSERT_TRUE(lib.loadSkill("one"));
    EXPECT_FALSE(lib.loadMatched("two", 8192, false));
    EXPECT_TRUE(lib.loadMatched("two", 65536, false));
}

TEST(SkillMatchingTest, CountDirectionsForNewAndAlreadyLoadedSkills) {
    // Both bodies fit in the 1000-token budget until one needs the directions.
    for (const bool alreadyLoaded : {false, true}) {
        TempTree t;
        const std::string plain(1740, 'a');
        const auto guided = "Use `pause_automation`. " + plain;
        t.skill("pack", "one", "Review", alreadyLoaded ? guided : plain);
        t.skill("pack", "two", "Write", alreadyLoaded ? plain : guided);
        ToolRegistry reg;
        SkillLibrary lib({t.root("agent-bundled", "pack")});
        lib.setBundleVerifier([](const Skill&) { return true; });
        lib.registerTools(reg);
        for (const auto* name : {"call_tool", "search_tools", "pause_automation"}) {
            reg.registerTool(name, "Test tool.", [](const json&) { return json{}; });
        }
        ASSERT_TRUE(reg.setListed("pause_automation", false));
        ASSERT_TRUE(lib.loadSkill("one"));
        EXPECT_FALSE(lib.loadMatched("two", 8192, false));
        ASSERT_TRUE(reg.setListed("pause_automation", true));
        EXPECT_TRUE(lib.loadMatched("two", 8192, false));
    }
}

TEST(SkillMatchingTest, ValidatesThresholdsEvenWhenAnEmbedderIsNotRunning) {
    testsupport::EnvGuard tau("GAIA_SKILL_AUTOLOAD_TAU");
    for (const char* bad : {"nan", "inf", "0.9x", "0,41", "-1", "1.5"}) {
        tau.set(bad);
        EXPECT_THROW(SkillMatchSettings::read(), std::invalid_argument) << bad;
    }
    tau.set("0.41");
    EXPECT_DOUBLE_EQ(SkillMatchSettings::read().loadFloor, 0.41);
}

namespace {

struct MatchingFixture : public testing::Test {
    testsupport::EnvGuard suggest{"GAIA_SKILL_SUGGEST"}, autoload{"GAIA_SKILL_AUTOLOAD"};
    testsupport::EnvGuard dynamic{"GAIA_DYNAMIC_SKILLS"}, bodyFloor{"GAIA_DYNAMIC_SKILLS_TAU"};
    testsupport::EnvGuard floor{"GAIA_SKILL_SUGGEST_TAU"}, tau{"GAIA_SKILL_AUTOLOAD_TAU"};
    testsupport::EnvGuard margin{"GAIA_SKILL_AUTOLOAD_MARGIN"};
    testsupport::EnvGuard fast{"GAIA_FAST"}, discovery{"GAIA_SKILL_DISCOVERY"};
    TempTree tree;
    bench::MockLlmServer mock;
    AgentConfig cfg;
    const std::string model = "user.embeddinggemma-300m-GGUF";
    const json local = {{"id", model}, {"recipe", "llamacpp"}, {"downloaded", true}};

    void SetUp() override {
        fast.clear();
        discovery.clear();
        floor.clear();
        tau.clear();
        margin.clear();
        suggest.set("1");
        autoload.set("0");
        dynamic.clear();
        bodyFloor.clear();
        tree.skill("pack", "slides", "Prepare a slide deck.", "Write titles.");
        cfg.baseUrl = mock.baseUrl();
        cfg.contextSize = 32768;
        mock.setModelsList(json{{"data", json::array({local})}}.dump());
        mock.setEmbeddingResponse(R"({"data":[{"embedding":[1,0]},{"embedding":[1,0]}]})");
    }

    std::string match(SkillSuggester& finder, SkillLibrary& lib, const std::string& request,
                      bool memory = true, const std::string& embedding = "") {
        return finder.match(request, lib, cfg, embedding.empty() ? model : embedding, false,
                            memory, [] { return false; });
    }
};

TEST_F(MatchingFixture, NativeAgentLoadsBeforeTheFirstReplyAndHonorsSessionUnloads) {
    testsupport::EnvGuard home("GAIA_HOME"), memory("GAIA_MEMORY_DISABLED"), privacy("GAIA_MEMORY_INCOGNITO");
    home.set(tree.path().u8string());
    memory.clear();
    privacy.clear();
    autoload.set("1");
    const auto root = tree.path() / "skills";
    tieredSkill(root, "notes", "community", {});
    lockAsHubInstall(root, "notes", "community");

    GaiaAgent::Options options;
    options.memoryPath = ":memory:";
    options.webTools = false;
    options.workspaceRoots = {tree.path().u8string()};
    cfg.modelId = "Gemma-4-E4B-it-GGUF";
    cfg.streaming = false;
    cfg.silentMode = true;
    cfg.maxSteps = 3;
    GaiaAgent agent(cfg, options);
    const std::string answer = R"({"choices":[{"message":{"role":"assistant","content":"Done."}}]})";
    mock.pushResponse(answer);
    agent.processQuery("Prepare the notes");
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 1u);
    ASSERT_EQ(mock.embeddingRequests().size(), 1u);
    const auto first = json::parse(bodies[0]).at("messages");
    EXPECT_NE(first.front().dump().find("Body of notes."), std::string::npos);
    EXPECT_NE(first.back().dump().find("loaded notes"), std::string::npos);

    agent.setSessionSkill("notes", false);
    GaiaAgent rebuilt(cfg, options);
    rebuilt.inheritSkillUnloads(agent);
    mock.pushResponse(answer);
    rebuilt.processQuery("More notes");
    const auto later = mock.receivedBodies();
    ASSERT_EQ(later.size(), 2u);
    EXPECT_EQ(later[1].find("Body of notes."), std::string::npos);
    EXPECT_NE(later[1].find("consider notes"), std::string::npos);
}

TEST_F(MatchingFixture, DynamicBodiesAreIndependentOfSuggestionsAndUserPins) {
    suggest.set("0");
    dynamic.set("1");
    bodyFloor.set("0.61");
    SkillSuggester finder;
    SkillLibrary lib({tree.root("agent-bundled", "pack")});
    ToolRegistry tools;
    lib.registerTools(tools);
    ASSERT_TRUE(lib.loadSkill("slides"));
    const auto turn = [&](bool memory) {
        lib.beginSkillTurn(false);
        return finder.match("Turn the page", lib, cfg, model, false, memory, [] { return false; }, {"slides"});
    };
    mock.setEmbeddingResponse(R"({"data":[{"embedding":[1,0]},{"embedding":[3,4]}]})");
    EXPECT_TRUE(turn(true).empty());
    EXPECT_TRUE(lib.isLoaded("slides"));
    EXPECT_EQ(lib.renderPrompt().find("Write titles."), std::string::npos);
    EXPECT_NE(lib.renderPrompt().find("Prepare a slide deck."), std::string::npos);
    EXPECT_TRUE(lib.loadedDirectories().empty());
    const auto status = tools.executeTool("skill_status", json::object());
    ASSERT_EQ(status.at("loaded_count"), 1);
    EXPECT_EQ(status.at("loaded").at(0).at("active_this_turn"), false);
    EXPECT_EQ(status.at("loaded").at(0).at("prompt_tokens_estimate"), 0);
    const auto reopened = tools.executeTool("load_skill", {{"name", "slides"}});
    ASSERT_EQ(reopened.at("status"), "success") << reopened;
    EXPECT_NE(lib.renderPrompt().find("Write titles."), std::string::npos);
    EXPECT_FALSE(lib.loadedDirectories().empty());
    mock.setEmbeddingResponse(R"({"data":[{"embedding":[0,1]}]})");
    EXPECT_TRUE(turn(true).empty());
    EXPECT_EQ(lib.renderPrompt().find("Write titles."), std::string::npos);
    EXPECT_TRUE(lib.loadedDirectories().empty());
    EXPECT_TRUE(turn(false).empty());
    EXPECT_EQ(mock.embeddingRequests().size(), 2u);
    EXPECT_NE(lib.renderPrompt().find("Write titles."), std::string::npos);
    lib.activateSkill("slides");
    mock.setEmbeddingResponse(R"({"data":[{"embedding":[0,1]}]})");
    EXPECT_TRUE(turn(true).empty());
    EXPECT_NE(lib.renderPrompt().find("Write titles."), std::string::npos);
    EXPECT_FALSE(lib.loadedDirectories().empty());
}

TEST_F(MatchingFixture, FailedOrDisabledBodySelectionRendersEveryLoadedSkill) {
    SkillLibrary lib({tree.root("agent-bundled", "pack")});
    ASSERT_TRUE(lib.loadSkill("slides"));
    const auto check = [&](SkillSuggester& finder) {
        lib.beginSkillTurn(false);
        finder.match("Write notes", lib, cfg, model, false, true, [] { return false; }, {"slides"});
        EXPECT_NE(lib.renderPrompt().find("Write titles."), std::string::npos);
    };
    dynamic.set("0");
    SkillSuggester off;
    check(off);
    EXPECT_TRUE(mock.embeddingRequests().empty());
    dynamic.set("1");
    bodyFloor.set("oops");
    EXPECT_THROW(SkillMatchSettings::read(), std::invalid_argument);
    bodyFloor.clear();
    SkillSuggester on;
    mock.setEmbeddingResponse(R"({"data":[{"embedding":[1,0]},{"embedding":[0,0]}]})");
    check(on);
    check(on);
    EXPECT_EQ(mock.embeddingRequests().size(), 1u);
}

TEST_F(MatchingFixture, PreviousTopicsHelpLoadedSkillsButCannotTriggerAnAutomaticLoad) {
    tree.skill("pack", "mail", "Organize mail.", "Open mail.");
    SkillLibrary lib({tree.root("agent-bundled", "pack")});
    ASSERT_TRUE(lib.loadSkill("slides"));
    autoload.set("1");
    SkillSuggester finder;
    mock.setEmbeddingResponse(R"({"data":[{"embedding":[1,0]},{"embedding":[1,0]},
                                           {"embedding":[0,1]},{"embedding":[1,0]}]})");
    const auto hint = finder.match("Another one", lib, cfg, model, false, true, [] { return false; },
                                   {"slides"}, "Prepare slides from mail");
    EXPECT_TRUE(hint.empty()) << hint;
    EXPECT_FALSE(lib.isLoaded("mail"));
    EXPECT_NE(lib.renderPrompt().find("Write titles."), std::string::npos);
    ASSERT_EQ(mock.embeddingRequests().size(), 1u);
    const auto query = json::parse(mock.embeddingRequests().front()).at("input");
    EXPECT_EQ(query.at(2), "task: classification | query: Another one");
    EXPECT_EQ(query.at(3), "task: classification | query: Another one\nPrepare slides from mail");
}

TEST_F(MatchingFixture, NativeRoleRetainsItsAlwaysOnSkillAndScoresOnlyTheRoleBodies) {
    testsupport::EnvGuard home("GAIA_HOME"), memory("GAIA_MEMORY_DISABLED"), privacy("GAIA_MEMORY_INCOGNITO");
    home.set(tree.path().u8string());
    memory.clear();
    privacy.clear();
    suggest.set("0");
    dynamic.set("1");
    const auto root = tree.path() / "skills";
    for (const std::string name : {"notes", "rules"}) {
        tieredSkill(root, name, "community", {});
        lockAsHubInstall(root, name, "community");
    }
    const auto manifest = tree.path() / "gaia-agent.yaml";
    std::ofstream(manifest) << "skills: [rules]\nskill_sets:\n  work: [notes]\ndefault_skill_set: work\n";
    cfg.skillManifest = manifest.u8string();
    cfg.skillSet = "work";
    cfg.modelId = "Gemma-4-E4B-it-GGUF";
    cfg.streaming = false;
    cfg.silentMode = true;
    GaiaAgent::Options options;
    options.memoryPath = ":memory:";
    options.webTools = false;
    options.workspaceRoots = {tree.path().u8string()};
    options.memoryPrivate = std::make_shared<std::atomic<bool>>(false);
    options.memoryOff = std::make_shared<std::atomic<bool>>(false);
    GaiaAgent agent(cfg, options);
    agent.applyLaunchConfig();
    ASSERT_EQ(agent.skillSetLoaded().size(), 2u);
    const std::string answer = R"({"choices":[{"message":{"role":"assistant","content":"Done."}}]})";
    mock.setEmbeddingResponse(R"({"data":[{"embedding":[1,0]},{"embedding":[0,1]}]})");
    mock.pushResponse(answer);
    agent.setTurnMaterial("private piped records");
    agent.processQuery("Estimate the distance.");
    mock.setEmbeddingResponse(R"({"data":[{"embedding":[1,0]}]})");
    mock.pushResponse(answer);
    agent.processQuery("Write notes about it.");
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 2u);
    ASSERT_EQ(mock.embeddingRequests().size(), 2u);
    const auto first = json::parse(bodies[0]).at("messages").front().dump();
    const auto second = json::parse(bodies[1]).at("messages").front().dump();
    EXPECT_NE(first.find("Body of rules."), std::string::npos);
    EXPECT_NE(second.find("Body of rules."), std::string::npos);
    EXPECT_EQ(first.find("Body of notes."), std::string::npos);
    EXPECT_NE(second.find("Body of notes."), std::string::npos);
    EXPECT_NE(bodies.front().find("private piped records"), std::string::npos);
    const auto expectQuery = [&](const std::string& expected) {
        EXPECT_EQ(json::parse(mock.embeddingRequests().back()).at("input"),
                  json::array({"task: classification | query: " + expected}));
    };
    expectQuery("Write notes about it.\nEstimate the distance.");
    Message parts = Message::fromUser("");
    parts.parts = std::vector<ContentPart>{ContentPart::makeText("Plan"), ContentPart::makeText("a walk.")};
    agent.setTurnMaterial("private multipart data");
    mock.pushResponse(answer);
    agent.processQuery(std::vector<Message>{parts});
    mock.pushResponse(answer);
    agent.processQuery("List the stops.");
    expectQuery("List the stops.\nPlan a walk.");
    for (auto flag : {options.memoryPrivate, options.memoryOff}) {
        const auto count = mock.embeddingRequests().size();
        flag->store(true);
        mock.pushResponse(answer);
        agent.processQuery("Confidential travel plans.");
        EXPECT_EQ(mock.embeddingRequests().size(), count);
        flag->store(false);
        mock.pushResponse(answer);
        agent.processQuery("Start a fresh itinerary.");
        ASSERT_EQ(mock.embeddingRequests().size(), count + 1);
        expectQuery("Start a fresh itinerary.");
    }
    agent.clearHistory();
    mock.pushResponse(answer);
    agent.processQuery("A new topic.");
    expectQuery("A new topic.");
}

TEST_F(MatchingFixture, EmbedsFirstLinesOnceAndRefreshesChangedDescriptions) {
    SkillSuggester finder;
    SkillLibrary lib({tree.root("agent-bundled", "pack")});
    EXPECT_NE(match(finder, lib, "Build a talk").find("slides"), std::string::npos);
    EXPECT_FALSE(lib.isLoaded("slides"));
    ASSERT_EQ(mock.embeddingRequests().size(), 1u);
    const auto first = json::parse(mock.embeddingRequests().front());
    EXPECT_EQ(first["input"], json::array({"title: none | text: Prepare a slide deck.",
                                          "task: classification | query: Build a talk"}));
    mock.setEmbeddingResponse(R"({"data":[{"embedding":[1,0]}]})");
    EXPECT_NE(match(finder, lib, "Prepare slides").find("slides"), std::string::npos);
    ASSERT_EQ(mock.embeddingRequests().size(), 2u);
    EXPECT_EQ(json::parse(mock.embeddingRequests().back())["input"].size(), 1u);
    tree.skill("pack", "slides", "Build presentations.", "New body.");
    lib.refresh();
    mock.setEmbeddingResponse(R"({"data":[{"embedding":[1,0]},{"embedding":[1,0]}]})");
    EXPECT_NE(match(finder, lib, "Prepare slides").find("slides"), std::string::npos);
    EXPECT_EQ(json::parse(mock.embeddingRequests().back())["input"][0], "title: none | text: Build presentations.");
    EXPECT_TRUE(mock.receivedPullBodies().empty());
}

TEST_F(MatchingFixture, OnlyRecommendTrustedMatchesAndLeaveTheChoiceToTheModelByDefault) {
    SkillSuggester finder;
    SkillLibrary lib({tree.root("agent-bundled", "pack")});
    EXPECT_NE(match(finder, lib, "Create slides").find("consider slides"), std::string::npos);
    lib.setBundleVerifier([](const Skill&) { return true; });
    mock.setEmbeddingResponse(R"({"data":[{"embedding":[1,0]}]})");
    EXPECT_NE(match(finder, lib, "Create slides").find("call load_skill('slides') before"), std::string::npos);
    EXPECT_FALSE(lib.isLoaded("slides"));
}

TEST_F(MatchingFixture, CancelledQueryLeavesTheEmbeddingCacheUsableImmediately) {
    SkillSuggester finder;
    SkillLibrary lib({tree.root("agent-bundled", "pack")});
    ASSERT_FALSE(match(finder, lib, "Prepare slides").empty());
    mock.setEmbeddingResponse(R"({"data":[{"embedding":[1,0]}]})");
    const auto cancelAfterResponse = [&] { return mock.embeddingRequests().size() >= 2; };
    EXPECT_TRUE(finder.match("Another deck", lib, cfg, model, false, true, cancelAfterResponse).empty());
    EXPECT_NE(match(finder, lib, "Prepare slides").find("slides"), std::string::npos);
    ASSERT_EQ(mock.embeddingRequests().size(), 3u);
    EXPECT_EQ(json::parse(mock.embeddingRequests().back())["input"].size(), 1u);
}

TEST_F(MatchingFixture, AutomaticSkillLoadsRespectTheUsersActualModelWindow) {
    autoload.set("1");
    cfg.usersServer = true;
    cfg.contextSize = 65536;
    cfg.loadedContextSize = 8192;
    tree.skill("pack", "slides", "Prepare a slide deck.", std::string(6000, 'x'));
    SkillSuggester finder;
    SkillLibrary lib({tree.root("agent-bundled", "pack")});
    lib.setBundleVerifier([](const Skill&) { return true; });
    match(finder, lib, "Build slides");
    EXPECT_FALSE(lib.isLoaded("slides"));
    cfg.loadedContextSize = 65536;
    mock.setEmbeddingResponse(R"({"data":[{"embedding":[1,0]}]})");
    match(finder, lib, "Build updated slides");
    EXPECT_TRUE(lib.isLoaded("slides"));
}

TEST_F(MatchingFixture, OptInLoadsTheBestSkillOnceAndHonorsUnloading) {
    autoload.set("1");
    SkillSuggester finder;
    SkillLibrary lib({tree.root("agent-bundled", "pack")});
    lib.setBundleVerifier([](const Skill&) { return true; });
    EXPECT_NE(match(finder, lib, "Build slides").find("loaded slides"), std::string::npos);
    EXPECT_TRUE(lib.isLoaded("slides"));
    EXPECT_TRUE(match(finder, lib, "More slides").empty());
    EXPECT_EQ(mock.embeddingRequests().size(), 1u);
    ASSERT_TRUE(lib.unloadSkill("slides"));
    mock.setEmbeddingResponse(R"({"data":[{"embedding":[1,0]}]})");
    EXPECT_NE(match(finder, lib, "Build slides").find("consider slides"), std::string::npos);
    EXPECT_FALSE(lib.isLoaded("slides"));
}

TEST_F(MatchingFixture, ExplicitCommandsPrivateMemoryAndRemoteServersNeverEmbedTheUserText) {
    SkillSuggester finder;
    SkillLibrary lib({tree.root("agent-bundled", "pack")});
    for (const auto& s : {"", "   ", "/skills", "run /slides", "What is a spreadsheet?"}) {
        EXPECT_TRUE(match(finder, lib, s).empty()) << s;
    }
    EXPECT_TRUE(match(finder, lib, "Build a talk", false).empty());
    EXPECT_TRUE(match(finder, lib, EventInbox::frame({{"timer", "Build slides"}})).empty());
    autoload.set("1");
    fast.set("1");
    SkillSuggester quick;
    EXPECT_TRUE(match(quick, lib, "Build a talk").empty());
    fast.clear();
    discovery.set("0");
    SkillSuggester hidden;
    EXPECT_TRUE(match(hidden, lib, "Build a talk").empty());
    discovery.clear();
    cfg.baseUrl = "https://example.invalid/api/v1";
    EXPECT_TRUE(match(finder, lib, "Build slides").empty());
    cfg.baseUrl = mock.baseUrl();
    suggest.set("0");
    autoload.set("1");
    SkillSuggester off;
    EXPECT_TRUE(match(off, lib, "Build slides").empty());
    EXPECT_EQ(mock.modelsRequestCount(), 0);
    EXPECT_TRUE(mock.embeddingRequests().empty());
}

TEST_F(MatchingFixture, ConflictingAliasesAbsentDownloadsOrCloudProvidersBlockEmbedding) {
    SkillLibrary lib({tree.root("agent-bundled", "pack")});
    for (auto cause : {"recipe", "downloaded", "cloud_provider"}) {
        auto other = local;
        other["id"] = "embeddinggemma-300m-GGUF";
        if (std::string(cause) == "downloaded") other[cause] = false;
        else other[cause] = "cloud";
        mock.setModelsList(json{{"data", json::array({local, other})}}.dump());
        SkillSuggester finder;
        EXPECT_TRUE(match(finder, lib, "Prepare slides").empty()) << cause;
        EXPECT_TRUE(match(finder, lib, "Prepare slides").empty());
    }
    EXPECT_EQ(mock.modelsRequestCount(), 3);  // retries cool down for 60s
    EXPECT_TRUE(mock.embeddingRequests().empty());
    EXPECT_TRUE(mock.receivedPullBodies().empty());
}

TEST_F(MatchingFixture, CorruptEmbeddingsLeaveTheCatalogueAndPauseAutomaticRetries) {
    autoload.set("1");
    SkillLibrary lib({tree.root("agent-bundled", "pack")});
    for (const char* response : {R"({"data":[]})", R"({"data":[{"embedding":[1,0]},{"embedding":[1]}]})",
                                 R"({"data":[{"embedding":[1,0]},{"embedding":[0,0]}]})"}) {
        SkillSuggester finder;
        mock.setEmbeddingResponse(response);
        EXPECT_TRUE(match(finder, lib, "Prepare slides").empty());
        EXPECT_TRUE(match(finder, lib, "Prepare slides").empty());
        EXPECT_FALSE(lib.isLoaded("slides"));
        EXPECT_NE(lib.renderPrompt().find("Prepare a slide deck."), std::string::npos);
    }
    EXPECT_EQ(mock.embeddingRequests().size(), 3u);
}

TEST_F(MatchingFixture, TheAutoloadThresholdOnlyAppliesToTheCalibratedEmbedder) {
    autoload.set("1");
    SkillSuggester finder;
    SkillLibrary lib({tree.root("agent-bundled", "pack")});
    mock.setModelsList(R"({"data":[{"id":"other-embedder","recipe":"llamacpp","downloaded":true}]})");
    EXPECT_NE(match(finder, lib, "Build slides", true, "other-embedder").find("consider slides"), std::string::npos);
    EXPECT_FALSE(lib.isLoaded("slides"));
}

}  // namespace
