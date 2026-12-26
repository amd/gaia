// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include "support/env.h"

#include <gaia/browser_pane.h>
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

TEST(SkillLibraryTest, LoadSkillRefusesASkillTheAgentCantRun) {
    TempTree t;
    t.raw("user", "image-gen",
          "---\nname: image-gen\ndescription: Make a picture.\nmetadata:\n  gaia:\n"
          "    tools_required:\n      - generate_image\n---\n\nCall generate_image.\n");
    t.skill("user", "data-explore", "Explore a CSV.", "Step 1: profile the columns.");
    SkillLibrary lib({t.root("user", "user")});
    lib.setAvailabilityCheck([](const Skill& s) {
        return skillUnavailableReason(s.name, s.gaia.toolsRequired, "Qwen3.5-4B-GGUF", false);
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
        return skillUnavailableReason(s.name, s.gaia.toolsRequired, "Qwen3.5-4B-GGUF", false);
    });
    const std::string catalog = lib.renderPrompt();
    EXPECT_EQ(catalog.find("image-gen"), std::string::npos) << catalog;
    EXPECT_NE(catalog.find("data-explore"), std::string::npos) << catalog;
}

TEST(SkillUnavailableReasonTest, CompactWithholdsOnlyTheFeatureTools) {
    // check-in's real tools_required: update_memory is withheld only because remember stands in for it.
    EXPECT_EQ(skillUnavailableReason("check-in", {"recall", "search_past_conversations", "remember", "update_memory"},
                                     "Qwen3.5-2B-GGUF", false),
              "");
    EXPECT_EQ(skillUnavailableReason("code-search", {"search_code", "git_log"}, "Qwen3.5-2B-GGUF", false), "");
    EXPECT_NE(skillUnavailableReason("image-gen", {"generate_image"}, "Qwen3.5-2B-GGUF", false), "");
    EXPECT_EQ(skillUnavailableReason("image-gen", {"generate_image"}, "Qwen4-35B-A3B-GGUF", false), "");
    EXPECT_EQ(skillUnavailableReason("image-gen", {"generate_image"}, "Qwen3.5-2B-GGUF", true), "")
        << "a chosen image model gives a compact model the image tools back";
}

TEST(SkillUnavailableReasonTest, PythonOnlyToolsPointToFullFeaturedOnAnyModel) {
    for (const char* model : {"Qwen3.5-2B-GGUF", "m"}) {
        const std::string why =
            skillUnavailableReason("transcribe-meeting", {"transcribe_media", "remember"}, model, false);
        EXPECT_NE(why.find("needs transcribe_media, which only GAIA's Full-featured agent (gaiapy) has"),
                  std::string::npos)
            << why;
        EXPECT_NE(why.find("agent menu under the message box"), std::string::npos) << why;
    }
    for (const char* tool : {"dictate_document", "generate_music", "browser_open", "list_inbox"}) {
        EXPECT_NE(skillUnavailableReason("s", {tool}, "m", false), "") << tool;
    }
}

// Python writes this fixture from src/gaia/harness_modes.json (util/sync_harness_modes.py).
TEST(ModelLimitsTest, WhatIsLeftOutPerModelMatchesPython) {
    std::ifstream in(fs::path(GAIA_REPO_FIXTURES_DIR) / "harness_auto_cases.json");
    ASSERT_TRUE(in);
    const nlohmann::json cases = nlohmann::json::parse(in);
    ASSERT_FALSE(cases.empty());
    for (const auto& c : cases) {
        if (!c["ram_gb"].is_null()) continue;  // this PC's RAM reaches gaiacpp as flags
        const std::string model = c["model"];
        std::vector<std::string> want;
        for (const std::string part : c["model_off"]) {
            if (partTools().count(part)) want.push_back(part);
        }
        EXPECT_EQ(partsNotOffered(model), want) << model;
        EXPECT_EQ(isCompactModel(model), c["small"].get<bool>()) << model;
    }
}

TEST(SkillUnavailableReasonTest, PromptNamesWhatThisSetupCantDo) {
    const std::string full = unavailableFeaturesPrompt("Qwen4-35B-A3B-GGUF", {});
    EXPECT_NE(full.find("read or send email"), std::string::npos) << full;
    EXPECT_NE(full.find("Full-featured agent (gaiapy)"), std::string::npos) << full;
    EXPECT_EQ(full.find("creating pictures"), std::string::npos) << full;
    EXPECT_NE(full.find("install new skills from the skill library"), std::string::npos) << full;
    EXPECT_NE(full.find("Settings > Abilities > Skills > Add skills"), std::string::npos) << full;
    const std::string compact = unavailableFeaturesPrompt("Qwen3.5-2B-GGUF", {"pictures", "helpers", "email"});
    EXPECT_NE(compact.find("Qwen3.5-2B-GGUF, isn't offered creating pictures:"), std::string::npos) << compact;
    EXPECT_NE(compact.find("no helper agents on this model; a larger model has them. Asked to use them, do the"),
              std::string::npos)
        << compact;
    EXPECT_NE(compact.find("larger model"), std::string::npos) << compact;
    EXPECT_EQ(unavailableFeaturesPrompt("Qwen3.5-2B-GGUF", {"helpers"}).find("creating pictures"), std::string::npos);
    const std::string off = unavailableFeaturesPrompt("Qwen4-35B-A3B-GGUF", {}, false, false, true, true);
    EXPECT_NE(off.find("Creating pictures is turned off"), std::string::npos) << off;
    EXPECT_NE(off.find("Helper agents are turned off"), std::string::npos) << off;
    const std::string both = unavailableFeaturesPrompt("m", {"pictures"}, false, false, true, true);
    EXPECT_EQ(both.find("Creating pictures is turned off"), std::string::npos) << "one reason, not two: " << both;
    const std::string equipped = unavailableFeaturesPrompt("Qwen4-35B-A3B-GGUF", {}, true, true);
    EXPECT_EQ(equipped.find("transcribe"), std::string::npos) << "a transcription model is set: " << equipped;
    EXPECT_EQ(equipped.find("email"), std::string::npos) << "a mail server is connected: " << equipped;
    EXPECT_NE(equipped.find("You can't save speech to a file, "), std::string::npos) << equipped;
    EXPECT_NE(full.find("or open pages in the browser pane"), std::string::npos) << full;
    const std::string desktop = unavailableFeaturesPrompt("Qwen4-35B-A3B-GGUF", {}, false, false, false, false, true);
    EXPECT_EQ(desktop.find("browser pane"), std::string::npos) << "a desktop chat has the pane's tools: " << desktop;
    EXPECT_NE(full.find("You can't read or send email, transcribe audio or video, save speech to a file"),
              std::string::npos)
        << full;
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

    SkillLibrary first(SkillLibrary::claudePluginSkillRoots(project.u8string()));
    EXPECT_EQ(first.skills().count("garden-kit:plant-care"), 0u);
    EXPECT_EQ(first.skills().count("old-tools:legacy"), 1u);

    writeTextFile(project / ".claude" / "settings.local.json",
                  R"({"enabledPlugins": {"garden-kit@market": true}})");
    SkillLibrary second(SkillLibrary::claudePluginSkillRoots(project.u8string()));
    EXPECT_EQ(second.skills().count("garden-kit:plant-care"), 1u);
    EXPECT_EQ(second.skills().count("old-tools:legacy"), 1u);

    writeTextFile(project / ".claude" / "settings.local.json", "[");
    EXPECT_TRUE(SkillLibrary::claudePluginSkillRoots(project.u8string()).empty());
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
