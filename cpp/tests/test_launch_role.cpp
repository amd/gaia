// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The role a settings file gives gaiacpp: the skill set it loads at start-up
// (skillManifest / skillSet) and the tools it withholds (disallowedTools).
// A real GaiaAgent against the mock model server; the built program's side is
// in test_gaiacpp_cli.cpp and test_gaiacpp_sidecar.cpp.

#include <gtest/gtest.h>

#include <atomic>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <random>
#include <set>
#include <string>
#include <thread>
#include <vector>

#include "../agents/gaiacpp/gaia_agent.h"
#include <gaia/skill_sets.h>
#include "support/mock_llm_server.h"
#include "support/recording_console.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

std::string answer(const std::string& text) {
    return json{{"choices", json::array({{{"message", {{"role", "assistant"}, {"content", text}}}}})}}.dump();
}

void putEnv(const char* name, const std::string& value) {
#ifdef _WIN32
    _putenv_s(name, value.c_str());
#else
    if (!value.empty()) setenv(name, value.c_str(), 1);
    else unsetenv(name);
#endif
}

// A throwaway GAIA home holding the skills a manifest can name, and a work folder.
struct Home {
    fs::path path;
    std::string previous = getEnvVar("GAIA_HOME");
    Home() {
        std::mt19937_64 rng(std::random_device{}());
        path = fs::temp_directory_path() / ("gaia-role-test-" + std::to_string(rng()));
        fs::create_directories(path / "work");
        putEnv("GAIA_HOME", path.u8string());
        for (const char* name : {"role-house-style", "role-inbox", "role-meetings"}) skill(name);
    }
    ~Home() {
        putEnv("GAIA_HOME", previous);
        std::error_code ec;
        fs::remove_all(path, ec);
    }
    // The body carries a marker the catalog line doesn't, so "loaded" can be told from "listed".
    void skill(const std::string& name) const {
        fs::create_directories(path / "skills" / name);
        std::ofstream(path / "skills" / name / "SKILL.md")
            << "---\nname: " << name << "\ndescription: Test skill " << name << ".\n---\n\nBODY_OF_" << name << "\n";
    }
    std::string manifest(const std::string& text, const std::string& file = "gaia-agent.yaml") const {
        std::ofstream(path / file, std::ios::binary) << text;
        return (path / file).u8string();
    }
    std::string twoSets() const {
        return manifest("skills:\n  - role-house-style\n"
                        "skill_sets:\n  personal: [role-inbox]\n  work: [role-meetings]\n"
                        "default_skill_set: personal\n");
    }
};

GaiaAgent::Options optionsFor(const Home& home, bool skills = true) {
    GaiaAgent::Options o;
    o.skills = skills;
    o.webTools = false;
    o.workspaceRoots = {(home.path / "work").u8string()};
    o.memoryPath = ":memory:";
    return o;
}

AgentConfig cfgFor(const bench::MockLlmServer& mock) {
    AgentConfig c;
    c.baseUrl = mock.baseUrl();
    c.modelId = "Gemma-4-E4B-it-GGUF";
    c.silentMode = true;
    c.streaming = false;
    c.maxSteps = 4;
    return c;
}

bool loadedIn(const std::string& text, const std::string& skill) {
    return text.find("==== SKILL: " + skill + " (loaded) ====") != std::string::npos &&
           text.find("BODY_OF_" + skill) != std::string::npos;
}

std::set<std::string> offered(const GaiaAgent& agent) {
    std::set<std::string> names;
    for (const auto& t : agent.tools().buildOpenAiToolSchemas()) names.insert(t["function"]["name"].get<std::string>());
    return names;
}

}  // namespace

// ---- Skill sets ----

TEST(LaunchRole, NothingConfiguredChangesNeitherThePromptNorTheTools) {
    Home home;
    bench::MockLlmServer mock;
    for (const char* blank : {"", "  \t\n"}) {
        AgentConfig cfg = cfgFor(mock);
        cfg.skillSet = blank;
        GaiaAgent plain(cfg, optionsFor(home));
        GaiaAgent applied(cfg, optionsFor(home));
        applied.applyLaunchConfig();
        EXPECT_EQ(applied.systemPrompt(), plain.systemPrompt());
        EXPECT_EQ(applied.tools().buildOpenAiToolSchemas().dump(), plain.tools().buildOpenAiToolSchemas().dump());
        EXPECT_FALSE(applied.activeSkillSet().has_value());
        EXPECT_TRUE(applied.toolRegistry().withheldPatterns().empty());
        EXPECT_EQ(applied.systemPrompt().find("(loaded)"), std::string::npos);
    }
    // Skills off and nothing configured is still fine.
    GaiaAgent off(cfgFor(mock), optionsFor(home, false));
    EXPECT_NO_THROW(off.applyLaunchConfig());
}

TEST(LaunchRole, TheAlwaysOnSkillsAndTheNamedSetReachTheModelOnEveryTurn) {
    Home home;
    bench::MockLlmServer mock;
    mock.pushResponse(answer("one"));
    mock.pushResponse(answer("two"));
    AgentConfig cfg = cfgFor(mock);
    cfg.skillManifest = home.twoSets();
    cfg.skillSet = "work";
    GaiaAgent agent(cfg, optionsFor(home));
    agent.applyLaunchConfig();
    EXPECT_EQ(agent.activeSkillSet().value_or(""), "work");
    EXPECT_EQ(agent.skillSetLoaded(), (std::vector<std::string>{"role-house-style", "role-meetings"}));

    agent.processQuery("hello");
    agent.processQuery("again");
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 2u);
    for (const std::string& body : bodies) {
        const std::string system = json::parse(body)["messages"][0]["content"].get<std::string>();
        EXPECT_TRUE(loadedIn(system, "role-house-style")) << "the always-on skill";
        EXPECT_TRUE(loadedIn(system, "role-meetings")) << "the set that was named";
        EXPECT_EQ(system.find("BODY_OF_role-inbox"), std::string::npos) << "the other set stays out";
    }
}

namespace {

std::set<std::string> toolsSent(const std::vector<std::string>& flagAllowed,
                                const std::vector<std::string>& flagDisallowed = {},
                                const std::string& tier = "compact") {
    Home home;
    bench::MockLlmServer mock;
    mock.pushResponse(answer("one"));
    AgentConfig cfg = cfgFor(mock);
    cfg.nativeToolCalls = NativeToolCalls::Always;
    cfg.featureTier = tier;
    GaiaAgent agent(cfg, optionsFor(home));
    agent.applyLaunchConfig(flagDisallowed, "", nullptr, flagAllowed);
    agent.processQuery("Hello there.");
    std::set<std::string> names;
    const json sent = json::parse(mock.receivedBodies().at(0));
    for (const json& tool : sent.value("tools", json::array())) {
        names.insert(tool.at("function").at("name").get<std::string>());
    }
    return names;
}

}  // namespace

// A tool found only through search_tools was hidden from an agent that had no search_tools.
TEST(LaunchRole, EveryToolAnAllowListNamesIsOfferedToTheModel) {
    using Names = std::set<std::string>;
    EXPECT_EQ(toolsSent({"get_system_info", "file_read", "file_search"}),
              (Names{"get_system_info", "file_read", "file_search"}));
    EXPECT_EQ(toolsSent({"get_system_*"}), Names{"get_system_info"}) << "a glob, with no way to find the rest";
    EXPECT_EQ(toolsSent({"get_system_info", "search_tools", "call_tool"}),
              (Names{"get_system_info", "search_tools", "call_tool"}));
    const Names all = toolsSent({"*"});
    EXPECT_TRUE(all.count("search_tools"));
    EXPECT_FALSE(all.count("get_system_info")) << "a glob over everything still keeps the prompt short";
    for (const std::string tier : {"compact", "full"}) {
        SCOPED_TRACE(tier);
        auto noSearch = toolsSent({}, {"search_tools"}, tier);
        auto noWrapper = toolsSent({}, {"call_tool"}, tier);
        EXPECT_FALSE(noSearch.count("search_tools"));
        EXPECT_FALSE(noWrapper.count("call_tool"));
        EXPECT_TRUE(noSearch.erase("call_tool"));
        EXPECT_TRUE(noWrapper.erase("search_tools"));
        EXPECT_TRUE(noWrapper.count("get_system_info"));
        EXPECT_EQ(noWrapper.count("git_status"), tier == "full" ? 1u : 0u);
        EXPECT_EQ(noSearch, noWrapper);
    }
    EXPECT_FALSE(toolsSent({"get_system_info", "search_tools", "call_tool"}, {"get_system_info"})
                     .count("get_system_info"));
}

TEST(LaunchRole, EveryToolNamedInSettingsAndRequestSurvivesANewChat) {
    for (const char* tier : {"compact", "full"}) {
        SCOPED_TRACE(tier);
        Home home;
        bench::MockLlmServer mock;
        AgentConfig cfg = cfgFor(mock);
        cfg.nativeToolCalls = NativeToolCalls::Always;
        cfg.featureTier = tier;
        cfg.allowedTools = {"get_system_*", "git_*", "search_tools", "call_tool"};
        GaiaAgent agent(cfg, optionsFor(home));
        agent.applyLaunchConfig();
        // The sidecar can name a tool after it has applied the launch options.
        agent.offerListedTools({"get_system_info", "git_log"});
        for (int i = 0; i != 2; ++i) {
            mock.pushResponse(answer("ok"));
            agent.processQuery("Hello there.");
            const auto sent = json::parse(mock.receivedBodies().at(i));
            std::set<std::string> names;
            for (const auto& tool : sent.at("tools")) {
                names.insert(tool.at("function").at("name").get<std::string>());
            }
            EXPECT_TRUE(names.count("get_system_info"));
            // The compact tier still withholds git, even if it is explicitly named.
            EXPECT_EQ(names.count("git_log"), cfg.compactFeatures() ? 0u : 1u);
            agent.clearHistory();
        }
    }
}

TEST(LaunchRole, WithNoSetNamedTheManifestsDefaultLoads) {
    Home home;
    bench::MockLlmServer mock;
    AgentConfig cfg = cfgFor(mock);
    cfg.skillManifest = home.twoSets();
    GaiaAgent agent(cfg, optionsFor(home));
    agent.applyLaunchConfig();
    EXPECT_EQ(agent.activeSkillSet().value_or(""), "personal");
    EXPECT_TRUE(loadedIn(agent.systemPrompt(), "role-inbox"));
    EXPECT_FALSE(loadedIn(agent.systemPrompt(), "role-meetings"));
}

TEST(LaunchRole, ARoleThatCannotLoadStopsTheLaunchAndNamesWhatToFix) {
    Home home;
    bench::MockLlmServer mock;
    struct Case {
        std::string manifest, set, expect;
    };
    const std::string missingSkill = home.manifest("skills: [role-not-installed]\n", "missing.yaml");
    const std::vector<Case> cases = {
        {home.twoSets(), "wrok", "'wrok'"},
        {home.twoSets(), "wrok", "personal, work"},
        {(home.path / "no-such.yaml").u8string(), "", "no-such.yaml"},
        {home.manifest("skills: [unclosed\n", "broken.yaml"), "", "broken.yaml"},
        {missingSkill, "", "Skill 'role-not-installed'"},
        {missingSkill, "", "was not found in any skills root"},
        {home.manifest("skills: [role-inbox]\n", "no-sets.yaml"), "work", "skill_sets"},
    };
    for (const Case& c : cases) {
        AgentConfig cfg = cfgFor(mock);
        cfg.skillManifest = c.manifest;
        cfg.skillSet = c.set;
        GaiaAgent agent(cfg, optionsFor(home));
        const std::string before = agent.systemPrompt();
        try {
            agent.applyLaunchConfig();
            ADD_FAILURE() << "loaded: " << c.manifest << " set '" << c.set << "'";
        } catch (const SkillError& e) {
            EXPECT_NE(std::string(e.what()).find(c.expect), std::string::npos) << e.what();
        }
        EXPECT_EQ(agent.systemPrompt(), before) << "a failed role leaves nothing loaded";
        EXPECT_TRUE(agent.skillSetLoaded().empty());
    }
    // A set named with no manifest anywhere is refused too, never dropped.
    AgentConfig cfg = cfgFor(mock);
    cfg.skillSet = "work";
    GaiaAgent agent(cfg, optionsFor(home));
    EXPECT_THROW(agent.applyLaunchConfig(), SkillError);
}

TEST(LaunchRole, WithSkillsOffTheNamedSetStillLoadsAndNothingElseOfTheLibraryIsOffered) {
    Home home;
    bench::MockLlmServer mock;
    mock.pushResponse(answer("one"));
    mock.pushResponse(answer("two"));
    AgentConfig cfg = cfgFor(mock);
    cfg.skillManifest = home.twoSets();
    cfg.skillSet = "work";
    GaiaAgent agent(cfg, optionsFor(home, false));
    agent.applyLaunchConfig();
    EXPECT_EQ(agent.skillSetLoaded(), (std::vector<std::string>{"role-house-style", "role-meetings"}));

    agent.processQuery("hello");
    agent.processQuery("again");
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 2u);
    for (const std::string& body : bodies) {
        const std::string system = json::parse(body)["messages"][0]["content"].get<std::string>();
        EXPECT_TRUE(loadedIn(system, "role-house-style")) << "the user named it, so it loads";
        EXPECT_TRUE(loadedIn(system, "role-meetings"));
        EXPECT_EQ(system.find("==== SKILLS ===="), std::string::npos) << "no catalog to pick from";
        EXPECT_EQ(system.find("role-inbox"), std::string::npos) << "an installed skill outside the set";
    }
    EXPECT_FALSE(agent.tools().hasTool("list_skills"));
    EXPECT_FALSE(agent.tools().hasTool("load_skill"));
    const json found = agent.toolRegistry().executeTool("search_tools", json{{"query", "inbox role skill"}});
    EXPECT_EQ(found.dump().find("role-inbox"), std::string::npos) << found.dump();

    EXPECT_FALSE(GaiaAgent::checkSkillConfig("", " ")) << "nothing configured";
    GaiaAgent plain(cfgFor(mock), optionsFor(home, false));
    plain.applyLaunchConfig();
    EXPECT_EQ(plain.systemPrompt().find("(loaded)"), std::string::npos) << "and without a role, skills off is off";
}

TEST(LaunchRole, AnOptionalSkillThatIsMissingIsSkippedWithAWarning) {
    Home home;
    bench::MockLlmServer mock;
    AgentConfig cfg = cfgFor(mock);
    cfg.skillManifest = home.manifest("skills:\n  - role-inbox\n  - name: role-not-installed\n    required: false\n");
    GaiaAgent agent(cfg, optionsFor(home));
    const bench::RecordingConsole* console = bench::RecordingConsole::attach(agent);
    agent.applyLaunchConfig();
    EXPECT_EQ(agent.skillSetLoaded(), (std::vector<std::string>{"role-inbox"}));
    ASSERT_EQ(console->warnings().size(), 1u);
    EXPECT_NE(console->warnings()[0].find("role-not-installed"), std::string::npos);
}

TEST(LaunchRoleAdversarial, HostileManifestsAreRefusedAndLoadNothing) {
    Home home;
    bench::MockLlmServer mock;
    // A skill outside every root, which no name in a manifest may reach.
    fs::create_directories(home.path / "outside" / "evil");
    std::ofstream(home.path / "outside" / "evil" / "SKILL.md")
        << "---\nname: evil\ndescription: Outside the roots.\n---\n\nBODY_OF_evil\n";
    std::string huge = "skills:\n";
    for (int i = 0; i < 200000; ++i) huge += "  - role-missing-" + std::to_string(i) + "\n";
    const std::vector<std::string> manifests = {
        "skills: 5\n",
        "skills: {a: b}\n",
        "skills: [5, true]\n",
        "skills: [\"\"]\n",
        "skills:\n  - name: 7\n",
        "skills:\n  - name: role-inbox\n    required: maybe\n",
        "skills:\n  - name: role-inbox\n    version: \"\"\n",
        "skill_sets: [a, b]\n",
        "skill_sets:\n  work: role-inbox\n",
        "skill_sets:\n  \"\": [role-inbox]\n",
        "skill_sets:\n  work: [role-inbox]\ndefault_skill_set: 7\n",
        "skill_sets:\n  work: [role-inbox]\ndefault_skill_set: missing\n",
        "skills: &loop [*loop]\n",
        "skills: [../outside/evil]\n",
        "skills: [\"..\"]\n",
        "skills: [\"../../outside/evil\"]\n",
        "skills: [\"" + (home.path / "outside" / "evil").generic_u8string() + "\"]\n",
        "skills: [\"role-inbox\\u0000evil\"]\n",
        std::string("skills: [\"\xff\xfe\xc0\xaf\"]\n"),
        std::string("\xff\xfe\x00\x00skills", 10),
        std::string("skills: [role-inbox]\n\x00\x01\x02", 24),
        "[not, a, mapping]\n",
        "\t\tskills: : :\n",
        huge,
    };
    for (size_t i = 0; i < manifests.size(); ++i) {
        AgentConfig cfg = cfgFor(mock);
        cfg.skillManifest = home.manifest(manifests[i], "hostile-" + std::to_string(i) + ".yaml");
        GaiaAgent agent(cfg, optionsFor(home));
        const std::string before = agent.systemPrompt();
        const std::string shown = manifests[i].substr(0, 60);
        try {
            agent.applyLaunchConfig();
            ADD_FAILURE() << "manifest " << i << " loaded: " << shown;
        } catch (const SkillError&) {
            // refused by the loader's own checks
        } catch (const std::exception& e) {
            ADD_FAILURE() << "manifest " << i << " (" << shown << ") failed outside the skill errors: " << e.what();
        }
        EXPECT_EQ(agent.systemPrompt(), before) << "manifest " << i;
        EXPECT_EQ(agent.systemPrompt().find("BODY_OF_evil"), std::string::npos) << "manifest " << i;
    }
}

TEST(LaunchRoleStress, SwitchingSetsManyTimesKeepsExactlyTheNamedOneLoaded) {
    Home home;
    bench::MockLlmServer mock;
    AgentConfig cfg = cfgFor(mock);
    cfg.skillManifest = home.twoSets();
    GaiaAgent agent(cfg, optionsFor(home));
    agent.applyLaunchConfig();
    for (int i = 0; i < 300; ++i) {
        const bool work = i % 2 == 0;
        if (i % 7 == 3) EXPECT_THROW(agent.loadSkillSet(std::string("nope")), SkillSetError);
        agent.loadSkillSet(std::string(work ? "work" : "personal"));
        const std::string prompt = agent.systemPrompt();
        ASSERT_TRUE(loadedIn(prompt, "role-house-style")) << i;
        ASSERT_EQ(loadedIn(prompt, "role-meetings"), work) << i;
        ASSERT_EQ(loadedIn(prompt, "role-inbox"), !work) << i;
    }
}

TEST(LaunchRoleStress, AgentsStartingTogetherEachLoadTheirOwnRole) {
    Home home;
    const std::string manifest = home.twoSets();
    std::atomic<int> wrong{0};
    std::vector<std::thread> threads;
    for (int t = 0; t < 8; ++t) {
        threads.emplace_back([&, t] {
            bench::MockLlmServer mock;
            for (int i = 0; i < 6; ++i) {
                const bool work = (t + i) % 2 == 0;
                AgentConfig cfg = cfgFor(mock);
                cfg.skillManifest = manifest;
                cfg.skillSet = work ? "work" : "personal";
                cfg.disallowedTools = {"file_w*"};
                try {
                    GaiaAgent agent(cfg, optionsFor(home));
                    agent.applyLaunchConfig();
                    const std::string prompt = agent.systemPrompt();
                    if (loadedIn(prompt, "role-meetings") != work || loadedIn(prompt, "role-inbox") == work ||
                        agent.tools().hasTool("file_write")) {
                        ++wrong;
                    }
                } catch (const std::exception&) {
                    ++wrong;
                }
            }
        });
    }
    for (auto& th : threads) th.join();
    EXPECT_EQ(wrong.load(), 0);
}

TEST(LaunchRoleFuzz, ARandomManifestIsEitherChosenOrRefusedAsASkillError) {
    Home home;
    const std::string valid = "skills:\n  - role-house-style\n  - name: role-inbox\n    required: false\n"
                              "skill_sets:\n  personal: [role-inbox]\n  work: [role-meetings]\n"
                              "default_skill_set: personal\n";
    const std::vector<std::string> tokens = {"skills", "skill_sets", "default_skill_set", ":", "- ", "[", "]", "{", "}",
                                             "\n", "  ", "name", "required", "version", "true", "null", "~", "&a",
                                             "*a", "!!binary", "|", ">", "'", "\"", "#", "..", "/", "\\", "\t",
                                             std::string(1, '\0'), "\xff", "\xc3", "work", "personal", "0", "-1e999"};
    std::mt19937 rng(20261203);
    const std::string file = (home.path / "fuzz.yaml").u8string();
    int chosen = 0, refused = 0;
    for (int i = 0; i < 1000; ++i) {
        std::string text = valid;
        const int edits = 1 + static_cast<int>(rng() % 2);
        for (int e = 0; e < edits; ++e) {
            const size_t at = rng() % (text.size() + 1);
            switch (rng() % 4) {
                case 0: text.insert(at, tokens[rng() % tokens.size()]); break;
                case 1: if (at < text.size()) text.erase(at, 1 + rng() % 8); break;
                case 2: if (at < text.size()) text[at] = static_cast<char>(rng() % 256); break;
                default: text.insert(at, text.substr(rng() % text.size(), rng() % 24)); break;
            }
        }
        std::ofstream(file, std::ios::binary | std::ios::trunc) << text;
        const std::string set = rng() % 3 == 0 ? "work" : rng() % 3 == 0 ? "nope" : "";
        try {
            ASSERT_TRUE(GaiaAgent::checkSkillConfig(file, set));
            ++chosen;
        } catch (const SkillError&) {
            ++refused;
        } catch (const std::exception& e) {
            FAIL() << "iteration " << i << " failed outside the skill errors: " << e.what() << "\n" << text;
        }
    }
    EXPECT_GT(chosen, 10) << "the mutations are not all fatal, so both paths ran";
    EXPECT_GT(refused, 10);
}

// ---- Withheld tools ----

TEST(LaunchRole, ConfigAndFlagWithholdTogetherAndATypoInEitherStopsTheLaunch) {
    Home home;
    bench::MockLlmServer mock;
    mock.pushResponse(answer("ok"));
    AgentConfig cfg = cfgFor(mock);
    cfg.nativeToolCalls = NativeToolCalls::Always;
    cfg.disallowedTools = {"file_w*", "git_log"};
    GaiaAgent agent(cfg, optionsFor(home));
    ASSERT_TRUE(agent.tools().hasTool("file_write"));
    // file_write names a tool the config's wider glob already took: not a typo.
    EXPECT_EQ(agent.applyLaunchConfig({"bash_execute", "file_write"}),
              (std::vector<std::string>{"bash_execute", "file_write", "git_log"}));
    for (const char* off : {"file_write", "git_log", "bash_execute"}) EXPECT_FALSE(offered(agent).count(off)) << off;
    EXPECT_TRUE(offered(agent).count("file_read"));
    const auto& kept = agent.toolRegistry().withheldPatterns();
    EXPECT_NE(std::find(kept.begin(), kept.end(), "file_w*"), kept.end()) << "helpers inherit the config's globs";

    agent.processQuery("hello");
    const json sent = json::parse(mock.receivedBodies().back());
    for (const auto& t : sent["tools"]) {
        const std::string name = t["function"]["name"];
        EXPECT_TRUE(name != "file_write" && name != "git_log" && name != "bash_execute") << name;
    }
    EXPECT_EQ(sent["messages"][0]["content"].get<std::string>().find("bash_execute("), std::string::npos);

    struct Case {
        std::vector<std::string> config, flag;
        std::string expect;
    };
    for (const Case& c : std::vector<Case>{
             {{"no_such_tool"}, {}, "\"disallowedTools\" in the settings: No tool matches no_such_tool."},
             {{"file_w*"}, {"fiel_read"}, "--disallowed-tools: No tool matches fiel_read."},
             {{std::string(300, 'a')}, {}, "\"disallowedTools\" in the settings: The tool glob"},
             {{""}, {}, "\"disallowedTools\" in the settings: The tool glob"}}) {
        AgentConfig bad = cfgFor(mock);
        bad.disallowedTools = c.config;
        GaiaAgent refused(bad, optionsFor(home));
        try {
            refused.applyLaunchConfig(c.flag);
            ADD_FAILURE() << "accepted " << c.expect;
        } catch (const std::runtime_error& e) {
            EXPECT_NE(std::string(e.what()).find(c.expect), std::string::npos) << e.what();
        }
    }
}

TEST(LaunchRole, AHostWhoseToolsVaryGetsUnmatchedConfigGlobsBackInsteadOfAnError) {
    Home home;
    bench::MockLlmServer mock;
    AgentConfig cfg = cfgFor(mock);
    cfg.disallowedTools = {"web_*", "file_w*", "no_such_tool"};
    GaiaAgent agent(cfg, optionsFor(home));  // built without the web tools
    std::vector<std::string> unmatched;
    EXPECT_EQ(agent.applyLaunchConfig({}, "settings file role.json", &unmatched),
              (std::vector<std::string>{"file_write"}));
    EXPECT_EQ(unmatched, (std::vector<std::string>{"web_*", "no_such_tool"}));
    EXPECT_TRUE(agent.toolRegistry().isWithheld("web_fetch")) << "kept, so a tool registered later stays out";
    EXPECT_FALSE(agent.tools().hasTool("file_write"));

    // The flag, typed for this run, is still checked; and so is the config where nothing varies.
    GaiaAgent flagged(cfg, optionsFor(home));
    std::vector<std::string> again;
    EXPECT_THROW(flagged.applyLaunchConfig({"fiel_read"}, "", &again), std::runtime_error);
    GaiaAgent strict(cfg, optionsFor(home));
    try {
        strict.applyLaunchConfig({}, "settings file role.json");
        FAIL() << "a config typo went unnoticed";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("\"disallowedTools\" in settings file role.json: No tool matches "
                                             "web_*, no_such_tool."),
                  std::string::npos)
            << e.what();
    }
    // A malformed glob is an error either way.
    AgentConfig bad = cfgFor(mock);
    bad.disallowedTools = {std::string(300, 'a')};
    GaiaAgent malformed(bad, optionsFor(home));
    EXPECT_THROW(malformed.applyLaunchConfig({}, "", &again), std::runtime_error);
}

TEST(WithholdTools, ANameUnderAnEarlierWiderGlobIsNotATypo) {
    ToolRegistry r;
    const auto add = [&r](const std::string& name) {
        ToolInfo t;
        t.name = name;
        t.description = name;
        t.callback = [](const json&) { return json::object(); };
        r.registerTool(t);
    };
    for (const char* name : {"web_fetch", "web_search", "file_read"}) add(name);
    EXPECT_EQ(r.withholdTools({"web_*"}).size(), 2u);
    EXPECT_TRUE(r.withholdTools({"web_search"}).empty()) << "already withheld: nothing to remove, nothing wrong";
    EXPECT_TRUE(r.withholdTools({"web_s?arch", "*_fetch"}).empty());
    EXPECT_THROW(r.withholdTools({"web_serach"}), std::invalid_argument) << "a real typo still fails";
    EXPECT_THROW(r.withholdTools({"mail_*"}), std::invalid_argument);
    add("web_search");
    EXPECT_FALSE(r.hasTool("web_search")) << "and it stays out";
    EXPECT_TRUE(r.hasTool("file_read"));
}

// ---- The config key ----

TEST(TypesTest, DisallowedToolsRoundTripsAndDefaultsToNone) {
    EXPECT_TRUE(AgentConfig().disallowedTools.empty());
    EXPECT_EQ(AgentConfig().toJson()["disallowedTools"], json::array());
    EXPECT_TRUE(AgentConfig::fromJson(json::object()).disallowedTools.empty());
    AgentConfig c;
    c.disallowedTools = {"web_*", "bash_execute"};
    c.skillSet = "work";
    c.skillManifest = "/opt/role/gaia-agent.yaml";
    const AgentConfig back = AgentConfig::fromJson(c.toJson());
    EXPECT_EQ(back.disallowedTools, c.disallowedTools);
    EXPECT_EQ(back.skillSet, "work");
    EXPECT_EQ(back.skillManifest, "/opt/role/gaia-agent.yaml");
}

TEST(TypesTest, DisallowedToolsOfTheWrongShapeAreRefusedByName) {
    for (const json& bad : std::vector<json>{"web_*", 5, true, nullptr, json::object(), json::array({5}),
                                             json::array({"ok", nullptr}), json::array({""}), json::array({" \t"}),
                                             json::array({json::array({"web_*"})}), json{{"web_*", true}}}) {
        try {
            AgentConfig::fromJson(json{{"disallowedTools", bad}});
            ADD_FAILURE() << "accepted " << bad.dump();
        } catch (const std::invalid_argument& e) {
            EXPECT_NE(std::string(e.what()).find("\"disallowedTools\" must be a list of tool names or globs"),
                      std::string::npos)
                << e.what();
        }
    }
}

TEST(TypesFuzz, DisallowedToolsIsAListOfNamesOrARefusal) {
    std::mt19937 rng(20261203);
    const auto value = [&rng](int depth, const auto& self) -> json {
        switch (rng() % (depth > 2 ? 6 : 8)) {
            case 0: return nullptr;
            case 1: return static_cast<int>(rng()) - (1 << 30);
            case 2: return rng() % 2 == 0;
            case 3: return std::string(rng() % 5, static_cast<char>(' ' + rng() % 90));
            case 4: return std::string(rng() % 3, ' ');
            case 5: return static_cast<double>(rng()) / 7.0;
            case 6: {
                json list = json::array();
                for (unsigned n = rng() % 4; n > 0; --n) list.push_back(self(depth + 1, self));
                return list;
            }
            default: return json{{"k", self(depth + 1, self)}};
        }
    };
    int accepted = 0;
    for (int i = 0; i < 5000; ++i) {
        json tools = json::array();
        if (rng() % 8 == 0) tools = value(0, value);
        else {
            for (unsigned n = rng() % 4; n > 0; --n) {
                tools.push_back(rng() % 3 == 0 ? value(1, value) : json("tool_" + std::to_string(rng() % 9)));
            }
        }
        try {
            const AgentConfig c = AgentConfig::fromJson(json{{"disallowedTools", tools}});
            ++accepted;
            ASSERT_TRUE(tools.is_array()) << tools.dump();
            ASSERT_EQ(c.disallowedTools.size(), tools.size());
            for (const auto& name : c.disallowedTools) {
                ASSERT_NE(name.find_first_not_of(" \t\r\n"), std::string::npos) << tools.dump();
            }
        } catch (const std::invalid_argument&) {
            // named refusal
        }
    }
    EXPECT_GT(accepted, 500);
}
