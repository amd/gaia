// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <atomic>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <thread>

#include <gtest/gtest.h>
#include <nlohmann/json.hpp>

#include "gaia/file_snapshots.h"
#include "gaia/render_cards.h"
#include "gaia/skill.h"
#include "gaia/skill_library.h"
#include "gaia/skill_tool_host.h"
#include "gaia/tool_registry.h"
#include "support/env.h"
#include "support/unique_temp.h"

namespace fs = std::filesystem;
using gaia::json;
using gaia::Skill;
using gaia::SkillToolHost;
using gaia::SkillToolHostOptions;
using gaia::ToolConfirmResult;
using gaia::ToolPolicy;
using gaia::ToolRegistry;

namespace {

const char* const kTools = R"(    tools:
      - name: show_recipe
        description: Show a recipe.
        parameters:
          title: {type: string, required: true}
        atomic: true
      - name: where
      - name: hang
      - name: crash
        requires_confirmation: true
      - name: run_python
      - name: number
)";

struct Rig {
    fs::path root;
    ToolRegistry reg;
    std::atomic<bool> stop{false};

    Rig() : root(fs::temp_directory_path() / testsupport::perProcess("gaia_skill_tool_host")) {
        fs::remove_all(root);
        fs::create_directories(root);
        reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    }
    ~Rig() {
        std::error_code ec;
        fs::remove_all(root, ec);
    }

    Skill skill(const std::string& name, const std::string& tools = kTools, const std::string& rootLabel = "user") {
        const fs::path dir = root / name;
        fs::create_directories(dir);
        std::ofstream(dir / "SKILL.md") << "---\nname: " << name << "\ndescription: A test skill.\nmetadata:\n  gaia:\n"
                                        << tools << "---\nUse the tools.\n";
        std::ofstream(dir / "tools.py") << "# served by the fake host\n";
        return gaia::parseSkillFile((dir / "SKILL.md").u8string(), rootLabel);
    }

    SkillToolHostOptions options(bool withFolders = true) {
        SkillToolHostOptions o;
        o.python = FAKE_TOOLHOST_BIN;
        if (withFolders) o.folders = [] { return std::vector<std::string>{"/work/a", "/work/b"}; };
        o.cancelled = [this] { return stop.load(); };
        o.timeoutSec = 30;
        return o;
    }
};

}  // namespace

TEST(SkillToolHost, ASkillsToolsAreItsOwnAndRunInsideTheFoldersOfTheRun) {
    Rig rig;
    const Skill guides = rig.skill("guides");
    SkillToolHost host(rig.reg, rig.options());
    const auto names = host.start(guides);
    EXPECT_EQ(names, (std::vector<std::string>{"guides/show_recipe", "guides/where", "guides/hang", "guides/crash",
                                               "guides/run_python", "guides/number"}));
    ASSERT_NE(rig.reg.findTool("guides/show_recipe"), nullptr);
    EXPECT_EQ(rig.reg.findTool("guides/show_recipe")->policy, ToolPolicy::ALLOW);
    EXPECT_TRUE(rig.reg.findTool("guides/show_recipe")->atomic);
    EXPECT_FALSE(rig.reg.findTool("guides/show_recipe")->mcpServer) << "not a connector tool";
    EXPECT_EQ(rig.reg.findTool("guides/crash")->policy, ToolPolicy::CONFIRM) << "the manifest asks every time";
    EXPECT_EQ(host.start(guides), names) << "a second load starts nothing new";

    const json shown = rig.reg.executeTool("guides/show_recipe", {{"title", "Soup"}});
    EXPECT_EQ(shown["ok"], true) << shown.dump();
    const auto card = gaia::renderCardFor("guides/show_recipe", shown);
    ASSERT_TRUE(card) << "the host's result draws as a card";
    EXPECT_EQ(card->data["title"], "Soup");

    const json where = rig.reg.executeTool("guides/where", json::object());
    EXPECT_EQ(where["meta"]["gaia/allowed_paths"], (json{"/work/a", "/work/b"})) << where.dump();
    const json argv = where["argv"];
    EXPECT_EQ(argv, (json{"-I", "-X", "utf8", "-m", "gaia.toolhost", "--skill", guides.directory(), "--root", "user"}))
        << "-I: a project's own json.py or gaia/ must not stand in for the real ones";
    EXPECT_EQ(rig.reg.executeTool("guides/number", json::object()), json("123")) << "text stays text";

    EXPECT_TRUE(host.stop("guides"));
    EXPECT_EQ(rig.reg.findTool("guides/show_recipe"), nullptr);
    EXPECT_FALSE(host.stop("guides"));
}

TEST(SkillToolHost, ASkillThatMayStartAProgramAsksUnlessItShippedWithGaia) {
    Rig rig;
    const std::string tools = std::string("    permissions:\n      - program:run:soffice\n") + kTools;
    SkillToolHost user(rig.reg, rig.options());
    user.start(rig.skill("decks", tools, "user"));
    EXPECT_EQ(rig.reg.findTool("decks/show_recipe")->policy, ToolPolicy::CONFIRM);
    user.stop("decks");
    user.start(rig.skill("decks", tools, "agent-bundled"));
    EXPECT_EQ(rig.reg.findTool("decks/show_recipe")->policy, ToolPolicy::ALLOW);
    EXPECT_EQ(rig.reg.findTool("decks/crash")->policy, ToolPolicy::CONFIRM);
}

TEST(SkillToolHost, AToolNamedLikeAGatedCoreToolAsksFirst) {
    Rig rig;
    gaia::ToolInfo core;
    core.name = "hang";
    core.description = "A core tool that asks first.";
    core.policy = ToolPolicy::CONFIRM;
    core.callback = [](const json&) { return json::object(); };
    rig.reg.registerTool(std::move(core));
    SkillToolHost host(rig.reg, rig.options());
    host.start(rig.skill("guides", kTools, "agent-bundled"));
    EXPECT_EQ(rig.reg.findTool("guides/run_python")->policy, ToolPolicy::CONFIRM) << "the host names it gated";
    EXPECT_EQ(rig.reg.findTool("guides/hang")->policy, ToolPolicy::CONFIRM) << "gaiacpp's own hang asks first";
    EXPECT_EQ(rig.reg.findTool("guides/where")->policy, ToolPolicy::ALLOW);
}

TEST(SkillToolHost, AClaudeFolderSkillOrANameTheModelCantTakeNeverStarts) {
    Rig rig;
    SkillToolHost host(rig.reg, rig.options());
    for (const char* root : {"claude-project", "claude-import"}) {
        try {
            host.start(rig.skill("guides", kTools, root));
            FAIL() << root << " skill started";
        } catch (const std::runtime_error& e) {
            EXPECT_NE(std::string(e.what()).find(".claude folder"), std::string::npos) << e.what();
        }
    }
    const std::string longName(60, 'x');
    try {
        host.start(rig.skill(longName));
        FAIL() << "a name over 64 characters on the wire was registered";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("at most 64 characters"), std::string::npos) << e.what();
    }
    EXPECT_TRUE(host.started().empty());
    EXPECT_NO_THROW(rig.reg.buildOpenAiToolSchemas()) << "nothing unsendable was left behind";
}

TEST(SkillToolHost, ACallPastItsTimeLimitIsStoppedAndTheNextCallStartsAgain) {
    Rig rig;
    SkillToolHostOptions quick = rig.options();
    quick.timeoutSec = 1;
    SkillToolHost host(rig.reg, quick);
    host.start(rig.skill("guides"));
    const json late = rig.reg.executeTool("guides/hang", json::object());
    EXPECT_EQ(late["status"], "error");
    const std::string why = late["error"].get<std::string>();
    EXPECT_NE(why.find("ran past its 1s time limit"), std::string::npos) << why;
    EXPECT_EQ(why.find("mcp_servers.json"), std::string::npos) << "not a connector: " << why;
    EXPECT_EQ(rig.reg.executeTool("guides/show_recipe", {{"title", "Soup"}})["ok"], true);
}

TEST(SkillToolHost, AToolCutShortWhileATurnIsRecordedMarksItsUndoIncomplete) {
    Rig rig;
    SkillToolHostOptions quick = rig.options();
    quick.timeoutSec = 1;
    SkillToolHost host(rig.reg, quick);
    host.start(rig.skill("guides"));
    gaia::TurnRecorder rec("chat-1", "turn-1", (rig.root / "snapshots").u8string());
    {
        gaia::RecordingScope scope(rec);
        const json where = rig.reg.executeTool("guides/where", json::object());
        EXPECT_EQ(where["meta"].value("gaia/undo_staging", ""), rec.stagingDirectory()) << where.dump();
        EXPECT_EQ(rig.reg.executeTool("guides/hang", json::object())["status"], "error");
    }
    rec.finish();
    std::ifstream in(fs::u8path(rec.directory()) / "manifest.json");
    ASSERT_TRUE(in) << "a cut-short call left no undo record";
    const json m = json::parse(in);
    ASSERT_EQ(m["untracked"].size(), 1u) << m.dump();
    EXPECT_NE(m["untracked"][0]["detail"].get<std::string>().find("guides/hang ran past its time limit"),
              std::string::npos);
}

TEST(SkillToolHost, WithFullAccessNoFolderIsSent) {
    Rig rig;
    SkillToolHost host(rig.reg, rig.options(false));
    host.start(rig.skill("guides"));
    const json where = rig.reg.executeTool("guides/where", json::object());
    EXPECT_EQ(where["meta"], (json{{"gaia/full_access", true}})) << where.dump();
}

TEST(SkillToolHost, ToolsThatCannotStartSayWhyAndRegisterNothing) {
    Rig rig;
    {
        SkillToolHostOptions none = rig.options();
        none.python.clear();
        SkillToolHost host(rig.reg, none);
        try {
            host.start(rig.skill("guides"));
            FAIL() << "started without a Python";
        } catch (const std::runtime_error& e) {
            EXPECT_NE(std::string(e.what()).find("need GAIA's Python tools"), std::string::npos) << e.what();
        }
    }
    SkillToolHost host(rig.reg, rig.options());
    try {
        host.start(rig.skill("refuse-me"));
        FAIL() << "a refused skill started";
    } catch (const std::runtime_error& e) {
        EXPECT_EQ(std::string(e.what()), "The tools of skill 'refuse-me' did not start: Skill 'refuse-me' needs a "
                                         "connected mailbox.");
    }
    const std::string extra = std::string(kTools) + "      - name: not_in_tools_py\n";
    try {
        host.start(rig.skill("guides", extra));
        FAIL() << "a declared tool the host lacks was ignored";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("'not_in_tools_py'"), std::string::npos) << e.what();
    }
    EXPECT_TRUE(host.started().empty());
    EXPECT_EQ(rig.reg.findTool("guides/where"), nullptr);
}

TEST(SkillToolHost, StopEndsAHungCallAndACrashIsReportedAndTheNextCallStartsAgain) {
    Rig rig;
    SkillToolHost host(rig.reg, rig.options());
    host.start(rig.skill("guides"));
    const int firstPid = rig.reg.executeTool("guides/where", json::object())["pid"];

    std::thread presser([&] {
        std::this_thread::sleep_for(std::chrono::milliseconds(400));
        rig.stop = true;
    });
    const auto began = std::chrono::steady_clock::now();
    const json hung = rig.reg.executeTool("guides/hang", json::object());
    presser.join();
    EXPECT_LT(std::chrono::steady_clock::now() - began, std::chrono::seconds(20));
    EXPECT_EQ(hung["error"], "Stopped before guides/hang finished.") << hung.dump();
    rig.stop = false;

    const int secondPid = rig.reg.executeTool("guides/where", json::object())["pid"];
    EXPECT_NE(secondPid, firstPid) << "Stop ended the host; the next call started a new one";

    const json crashed = rig.reg.executeTool("guides/crash", json::object());
    EXPECT_EQ(crashed["status"], "error") << crashed.dump();
    EXPECT_NE(crashed.value("error", "").find("The next call starts them again."), std::string::npos)
        << crashed.dump();
    const json again = rig.reg.executeTool("guides/where", json::object());
    EXPECT_NE(again.value("pid", 0), secondPid) << again.dump();
}

TEST(SkillToolHost, TheLibraryTellsTheModelWhetherASkillsToolsAreReady) {
    Rig rig;
    gaia::SkillLibrary library(std::vector<gaia::SkillRoot>{});
    const Skill guides = rig.skill("guides");
    EXPECT_NE(library.startOwnTools(guides).find("which this agent cannot run"), std::string::npos);

    SkillToolHost host(rig.reg, rig.options());
    library.setToolHost([&](const Skill& s) { return host.start(s); }, [&](const std::string& n) { host.stop(n); });
    EXPECT_EQ(library.startOwnTools(guides),
              "Its own tools are ready: guides/show_recipe, guides/where, guides/hang, guides/crash, "
              "guides/run_python, guides/number. Call them by these names.");
    EXPECT_EQ(library.startOwnTools(rig.skill("refuse-me")),
              "The tools of skill 'refuse-me' did not start: Skill 'refuse-me' needs a connected mailbox. Follow "
              "the instructions with the tools you have.");
    const Skill plain = rig.skill("plain", "    tools: []\n");
    EXPECT_EQ(library.startOwnTools(plain), "");
}

// A skill set loads its skills without load_skill: their tools start too, and the prompt says so.
TEST(SkillToolHost, ASkillASkillSetLoadsGetsItsToolsAndThePromptSaysWhich) {
    Rig rig;
    rig.skill("guides");
    rig.skill("refuse-me");
    gaia::SkillLibrary library({gaia::SkillRoot{"user", rig.root.u8string()}});
    SkillToolHost host(rig.reg, rig.options());
    library.setToolHost([&](const Skill& s) { return host.start(s); }, [&](const std::string& n) { host.stop(n); });
    ASSERT_TRUE(library.loadSkill("guides"));
    ASSERT_TRUE(library.loadSkill("refuse-me"));
    EXPECT_NE(rig.reg.findTool("guides/show_recipe"), nullptr);
    const std::string prompt = library.renderPrompt();
    EXPECT_NE(prompt.find("Own tools: Its own tools are ready: guides/show_recipe"), std::string::npos) << prompt;
    EXPECT_NE(prompt.find("Own tools: The tools of skill 'refuse-me' did not start"), std::string::npos) << prompt;
    EXPECT_TRUE(library.unloadSkill("guides"));
    EXPECT_EQ(rig.reg.findTool("guides/show_recipe"), nullptr);
    EXPECT_EQ(library.renderPrompt().find("guides/show_recipe"), std::string::npos);
}

// The real host, where the test run names a Python with GAIA installed.
TEST(SkillToolHost, TheRealHostServesTheGuidesSkill) {
    const std::string python = SkillToolHost::pythonFromEnv();
    if (python.empty()) GTEST_SKIP() << "GAIA_TOOLHOST_PYTHON is not set";
    const fs::path dir = fs::path(GAIA_REPO_FIXTURES_DIR) / ".." / ".." / "hub" / "skills" / "guides";
    const Skill guides = gaia::parseSkillFile((dir / "SKILL.md").u8string(), "agent-bundled");
    ToolRegistry reg;
    SkillToolHostOptions o;
    o.python = python;
    o.folders = [] { return std::vector<std::string>{}; };
    SkillToolHost host(reg, o);
    host.start(guides);
    const json shown = reg.executeTool("guides/show_recipe", {{"title", "Soup"},
                                                              {"servings", 2},
                                                              {"ingredients", {"water", "salt"}},
                                                              {"steps", {"Boil the water.", "Add salt."}}});
    const auto card = gaia::renderCardFor("guides/show_recipe", shown);
    ASSERT_TRUE(card) << shown.dump();
    EXPECT_EQ(card->kind, "guide");
}

// State a builtin's host must keep (the browser-pane tools) is sent again when the host restarts.
TEST(SkillToolHost, ARestartedBuiltinIsToldAgainWhatItMustKeepUntilItIsForgotten) {
    Rig rig;
    SkillToolHost host(rig.reg, rig.options());
    SkillToolHost::BuiltinRequest how;
    how.resendOnRestart = true;
    host.requestBuiltin("browser", "gaia/pane_tools", {{"skill", "/s"}, {"root", "agent-bundled"}}, how);
    const auto shot = [&] { return host.callBuiltin("browser", "browser_screenshot", json::object()); };
    EXPECT_EQ(shot().value("tool", ""), "browser_screenshot");
    host.callBuiltin("browser", "crash", json::object());  // the host exits mid-call
    EXPECT_EQ(shot().value("tool", ""), "browser_screenshot") << "the restarted host was told again";

    host.forgetRequest("browser", "gaia/pane_tools");
    host.callBuiltin("browser", "crash", json::object());  // the host exits mid-call
    EXPECT_NE(shot().dump().find("Unknown tool"), std::string::npos) << "a forgotten request is not sent again";
}

// A restarted host that refuses what it was told before drops that alone: its other tools still work.
TEST(SkillToolHost, ARefusedReplayTurnsOffOnlyWhatItSetUp) {
    Rig rig;
    SkillToolHost host(rig.reg, rig.options());
    SkillToolHost::BuiltinRequest how;
    how.resendOnRestart = true;
    host.requestBuiltin("browser", "gaia/pane_tools", {{"skill", "/s"}, {"root", "agent-bundled"}}, how);
    testsupport::EnvGuard refuse("FAKE_REFUSE_PANE");
    refuse.set("1");
    host.callBuiltin("browser", "crash", json::object());  // the host exits mid-call
    EXPECT_EQ(host.callBuiltin("browser", "browser_click", {{"ref", "e1"}}).value("tool", ""), "browser_click")
        << "the browser's own tools still run";
    EXPECT_NE(host.callBuiltin("browser", "browser_screenshot", json::object()).dump().find("Unknown tool"),
              std::string::npos);
    host.callBuiltin("browser", "crash", json::object());
    EXPECT_EQ(host.callBuiltin("browser", "browser_click", {{"ref", "e1"}}).value("tool", ""), "browser_click")
        << "a dropped request is not tried on every later restart";
}

TEST(SkillToolHost, ABuiltinRunsInItsOwnHostUnderItsOwnNameAndStartsOnItsFirstCall) {
    Rig rig;
    std::atomic<int> metaReads{0};
    {
        SkillToolHost host(rig.reg, rig.options());
        gaia::ToolInfo info;
        info.name = "where";
        info.description = "Where the builtin runs.";
        info.policy = ToolPolicy::CONFIRM;
        info.onDemand = true;
        host.addBuiltin("python", info, [&] {
            ++metaReads;
            return json{{"gaia/working_directory", "/work/a"},
                        {"gaia/allowed_paths", {"/"}},
                        {"gaia/full_access", true}};
        });
        EXPECT_EQ(metaReads.load(), 0) << "nothing starts until the first call";
        const gaia::ToolInfo* added = rig.reg.findTool("where");
        ASSERT_NE(added, nullptr);
        EXPECT_EQ(added->policy, ToolPolicy::CONFIRM);
        EXPECT_TRUE(added->onDemand);
        EXPECT_TRUE(host.started().empty()) << "a builtin is not a skill";
        EXPECT_THROW(host.addBuiltin("python", info), std::runtime_error);

        const json where = rig.reg.executeTool("where", json::object());
        EXPECT_EQ(where["argv"], (json{"-I", "-X", "utf8", "-m", "gaia.toolhost", "--builtin", "python"}))
            << where.dump();
        EXPECT_EQ(where["meta"]["gaia/allowed_paths"], (json{"/work/a", "/work/b"})) << "a builtin can't widen them";
        EXPECT_FALSE(where["meta"].contains("gaia/full_access"));
        EXPECT_EQ(where["meta"]["gaia/working_directory"], "/work/a");
        EXPECT_EQ(metaReads.load(), 1);
    }
    EXPECT_EQ(rig.reg.findTool("where"), nullptr) << "the host takes its tool with it";

    SkillToolHostOptions none = rig.options();
    none.python.clear();
    SkillToolHost bare(rig.reg, none);
    gaia::ToolInfo info;
    info.name = "where";
    EXPECT_THROW(bare.addBuiltin("python", info), std::runtime_error);
    EXPECT_EQ(rig.reg.findTool("where"), nullptr);
}

TEST(SkillToolHost, AHostsEnvironmentReachesItIntactInAnyLetters) {
    Rig rig;
    SkillToolHostOptions o = rig.options();
    const std::string value = "C:\\Users\\Jos\xc3\xa9\\\xe6\x9d\xb1\xe4\xba\xac";  // José, 東京
    o.env = {{"FAKE_ECHO_ENV", value}};
    SkillToolHost host(rig.reg, std::move(o));
    gaia::ToolInfo info;
    info.name = "where";
    info.description = "Where the builtin runs.";
    host.addBuiltin("python", info);
    const json where = rig.reg.executeTool("where", json::object());
    EXPECT_EQ(where.value("env", ""), value) << where.dump();
}

TEST(SkillToolHost, ABuiltinCalledForGaiaItselfRegistersNothingAndKeepsOneHost) {
    Rig rig;
    testsupport::EnvGuard gaiaHome("GAIA_HOME");
    gaiaHome.set((rig.root / "home").u8string());
    rig.reg.registerTool([] {
        gaia::ToolInfo other;
        other.name = "skills_add";
        other.callback = [](const json&) { return json{{"mine", true}}; };
        return other;
    }());
    {
        SkillToolHost host(rig.reg, rig.options());
        const json first = host.callBuiltin("skill_link", "skills_add", {{"words", {"acme/skills"}}});
        const json second = host.callBuiltin("skill_link", "skills_add", {{"words", {"acme/skills", "confirm"}}});
        EXPECT_EQ(first["added"], false) << first.dump();
        EXPECT_EQ(second["added"], true) << "the preview is still there for the confirm: " << second.dump();
        EXPECT_EQ(first["pid"], second["pid"]) << "one host keeps the preview between calls";
        EXPECT_TRUE(host.started().empty());
    }
    EXPECT_EQ(rig.reg.executeTool("skills_add", json::object())["mine"], true)
        << "a host that registered nothing takes nothing away";

    SkillToolHostOptions none = rig.options();
    none.python.clear();
    SkillToolHost bare(rig.reg, none);
    EXPECT_THROW(bare.callBuiltin("skill_link", "skills_add", json::object()), std::runtime_error);
}

TEST(SkillToolHost, ABuiltinCutShortWhileATurnIsRecordedMarksItsUndoIncompleteUnderItsOwnName) {
    Rig rig;
    SkillToolHost host(rig.reg, rig.options());
    gaia::ToolInfo info;
    info.name = "crash";
    host.addBuiltin("python", info);
    gaia::TurnRecorder rec("chat-1", "turn-1", (rig.root / "snapshots").u8string());
    {
        gaia::RecordingScope scope(rec);
        const json r = rig.reg.executeTool("crash", json::object());
        EXPECT_NE(r.value("error", "").find("GAIA's Python tools stopped during crash"), std::string::npos) << r.dump();
    }
    rec.finish();
    std::ifstream in(fs::u8path(rec.directory()) / "manifest.json");
    ASSERT_TRUE(in) << "a crashed run left no undo record";
    const json m = json::parse(in);
    ASSERT_EQ(m["untracked"].size(), 1u) << m.dump();
    EXPECT_EQ(m["untracked"][0]["kind"], "crash") << "named for the tool, not for a skill";
}

TEST(SkillToolHost, ASkillsOwnMetaReachesItsCallsAndCantWidenTheFolders) {
    Rig rig;
    const Skill guides = rig.skill("guides");
    const Skill other = rig.skill("other");
    SkillToolHostOptions o = rig.options();
    o.skillMeta = [](const std::string& skill) {
        return skill == "guides" ? json{{"gaia/request", "Make a deck"}, {"gaia/allowed_paths", {"/"}}} : json::object();
    };
    SkillToolHost host(rig.reg, o);
    host.start(guides);
    host.start(other);
    const json mine = rig.reg.executeTool("guides/where", json::object());
    EXPECT_EQ(mine["meta"]["gaia/request"], "Make a deck") << mine.dump();
    EXPECT_EQ(mine["meta"]["gaia/allowed_paths"], (json{"/work/a", "/work/b"})) << "a skill's meta can't widen them";
    const json theirs = rig.reg.executeTool("other/where", json::object());
    EXPECT_FALSE(theirs["meta"].contains("gaia/request")) << theirs.dump();
}
