// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// gaiacpp runs a skill with the corrections the Python agent saved for it.

#include <gtest/gtest.h>

#include <atomic>
#include <filesystem>
#include <fstream>
#include <random>

#include "../agents/gaiacpp/gaia_agent.h"
#include <gaia/database.h>
#include <gaia/memory_store.h>
#include <gaia/skill_library.h>
#include "support/mock_llm_server.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

const char* kBrief =
    "Use this for a morning brief.\n\n## Brief shape\n\nOpen with the three most urgent items.\n\n"
    "## Commands\n\nRun `gh issue list --limit 20` to read the backlog.";

void putEnv(const char* name, const std::string& value) {
#ifdef _WIN32
    _putenv_s(name, value.c_str());
#else
    if (!value.empty()) setenv(name, value.c_str(), 1);
    else unsetenv(name);
#endif
}

struct ScopedEnv {
    std::string name, previous;
    ScopedEnv(const char* n, const std::string& value) : name(n), previous(getEnvVar(n)) { putEnv(n, value); }
    ~ScopedEnv() { putEnv(name.c_str(), previous); }
};

// A throwaway GAIA home holding one installed skill and a memory file.
struct Home {
    fs::path path;
    ScopedEnv env;
    ScopedEnv noSwitch{"GAIA_NO_LEARNED_SKILLS", ""};

    static fs::path fresh() {
        std::mt19937_64 rng(std::random_device{}());
        const fs::path p = fs::temp_directory_path() / ("gaia-learned-" + std::to_string(rng()));
        fs::create_directories(p / "work");
        return p;
    }

    Home() : path(fresh()), env("GAIA_HOME", path.u8string()) {
        skill("morning-brief", kBrief);
        MemoryStore create(memory());  // as GAIA makes it on first use
    }
    ~Home() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }

    std::string memory() const { return (path / "memory.db").u8string(); }

    void skill(const std::string& name, const std::string& body) const {
        fs::create_directories(path / "skills" / name);
        std::ofstream(path / "skills" / name / "SKILL.md", std::ios::binary)
            << "---\nname: " << name << "\ndescription: Write the morning brief.\n---\n\n" << body << "\n";
    }

    // One skill_deltas row, written the way the Python store's put_delta and approve_delta leave it.
    void delta(const std::string& id, const std::string& section, const json& payload,
               const std::string& kind = "replace_snippet", const std::string& scope = "installed:gaia",
               const std::string& status = "active", const std::string& digest = "",
               const std::string& created = "2026-11-30T09:00:00.000000-08:00",
               const std::string& payloadText = "", const std::string& skillName = "morning-brief",
               const std::string& skillBody = kBrief) const {
        std::string anchor = digest;
        if (anchor.empty()) {
            for (const auto& s : parseSkillSections(skillBody)) {
                if (s.slug == section) anchor = s.digest();
            }
        }
        Database db(memory());
        db.prepare("INSERT INTO skill_deltas (id, base_name, base_root, base_version, scope, kind, learn_tier, "
                   "anchor_section, anchor_digest, payload, provenance, status, success_count, attempt_count, "
                   "embedding, superseded_by, created_at, approved_at, last_used_at) "
                   "VALUES (?, ?, 'user', NULL, ?, ?, 3, ?, ?, ?, ?, ?, 0, 0, NULL, NULL, ?, ?, NULL)")
            .bindAll(id, skillName, scope, kind, section, anchor, payloadText.empty() ? payload.dump() : payloadText,
                     R"({"source": "user_instruction", "reason": "the user asked for 50"})", status, created, created)
            .execute();
    }

    void limitFifty() const { delta("delta_a1", "commands", {{"old", "--limit 20"}, {"new", "--limit 50"}}); }

    GaiaAgent::Options options() const {
        GaiaAgent::Options o;
        o.webTools = false;
        o.workspaceRoots = {(path / "work").u8string()};
        o.memoryPath = memory();
        o.automations = false;
        return o;
    }
};

AgentConfig cfgFor(const bench::MockLlmServer& mock) {
    AgentConfig c;
    c.baseUrl = mock.baseUrl();
    c.modelId = "Gemma-4-E4B-it-GGUF";
    c.silentMode = true;
    c.streaming = false;
    return c;
}

json loadBrief(GaiaAgent& agent) {
    return agent.toolRegistry().executeTool("load_skill", json{{"name", "morning-brief"}});
}

}  // namespace

TEST(LearnedSkillsStore, RowsComeBackOldestFirstForTheScopesAsked) {
    Home home;
    home.delta("delta_late", "commands", {{"old", "a"}, {"new", "b"}}, "replace_snippet", "installed:gaia", "active",
               "", "2026-11-30T10:00:00.000000-08:00");
    home.delta("delta_early", "commands", {{"old", "a"}, {"new", "b"}}, "replace_snippet", "GaiaAgent", "active", "",
               "2026-11-29T10:00:00.000000-08:00");
    home.delta("delta_other", "commands", {{"old", "a"}, {"new", "b"}}, "replace_snippet", "installed:other");
    home.delta("delta_staged", "commands", {{"old", "a"}, {"new", "b"}}, "replace_snippet", "installed:gaia", "staged");

    MemoryStore store(home.memory());
    const auto rows = store.searchDeltas("morning-brief", {"installed:gaia", "GaiaAgent"}, "active");
    ASSERT_EQ(rows.size(), 2u);
    EXPECT_EQ(rows[0].id, "delta_early");
    EXPECT_EQ(rows[1].id, "delta_late");
    EXPECT_EQ(rows[1].payload["new"], "b");
    EXPECT_EQ(rows[1].provenance["source"], "user_instruction");
    EXPECT_TRUE(rows[1].resolvable());
    EXPECT_TRUE(store.searchDeltas("no-such-skill", {"installed:gaia"}, "active").empty());
}

TEST(LearnedSkillsStore, ARetiredRowIsLeftOutUnlessAskedFor) {
    Home home;
    home.limitFifty();
    {
        Database db(home.memory());
        db.execute("UPDATE skill_deltas SET superseded_by = 'delta_b2' WHERE id = 'delta_a1'");
    }
    MemoryStore store(home.memory());
    EXPECT_TRUE(store.searchDeltas("morning-brief", {"installed:gaia"}, "active").empty());
    const auto all = store.searchDeltas("morning-brief", {"installed:gaia"}, "active", true);
    ASSERT_EQ(all.size(), 1u);
    EXPECT_EQ(all[0].supersededBy, "delta_b2");
    EXPECT_FALSE(all[0].resolvable());
}

TEST(LearnedSkillsStore, AMemoryFileFromBeforeLearnedChangesGainsTheTable) {
    Home home;
    {
        Database db(home.memory());
        db.execute("DROP TABLE skill_deltas");
    }
    MemoryStore store(home.memory());
    EXPECT_TRUE(store.searchDeltas("morning-brief", {"installed:gaia"}, "active").empty());
    EXPECT_NO_THROW(home.limitFifty());
    EXPECT_EQ(store.searchDeltas("morning-brief", {"installed:gaia"}, "active").size(), 1u);
}

TEST(LearnedSkills, ACorrectionSavedInMemoryIsWhatLoadSkillReturns) {
    Home home;
    home.limitFifty();
    bench::MockLlmServer mock;
    GaiaAgent agent(cfgFor(mock), home.options());

    const json loaded = loadBrief(agent);
    ASSERT_EQ(loaded.value("status", ""), "success") << loaded.dump();
    const std::string text = loaded.value("instructions", "");
    EXPECT_NE(text.find("--limit 50"), std::string::npos) << text;
    EXPECT_EQ(text.find("--limit 20"), std::string::npos) << text;
    EXPECT_EQ(loaded.value("learned_changes", 0), 1);

    // The file on disk is never written.
    std::ifstream in(home.path / "skills" / "morning-brief" / "SKILL.md", std::ios::binary);
    const std::string onDisk((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    EXPECT_NE(onDisk.find("--limit 20"), std::string::npos);
}

TEST(LearnedSkills, WithNothingLearnedTheSkillLoadsExactlyAsWritten) {
    Home home;
    bench::MockLlmServer mock;
    GaiaAgent agent(cfgFor(mock), home.options());
    const json loaded = loadBrief(agent);
    EXPECT_EQ(loaded.value("instructions", ""), kBrief);
    EXPECT_FALSE(loaded.contains("learned_changes")) << loaded.dump();
}

TEST(LearnedSkills, ACorrectionSavedUnderTheOldScopeNameStillApplies) {
    Home home;
    home.delta("delta_a1", "commands", {{"old", "--limit 20"}, {"new", "--limit 50"}}, "replace_snippet", "GaiaAgent");
    bench::MockLlmServer mock;
    GaiaAgent agent(cfgFor(mock), home.options());
    EXPECT_NE(loadBrief(agent).value("instructions", "").find("--limit 50"), std::string::npos);
}

TEST(LearnedSkills, AnotherAgentsCorrectionIsNotApplied) {
    Home home;
    home.delta("delta_a1", "commands", {{"old", "--limit 20"}, {"new", "--limit 50"}}, "replace_snippet",
               "installed:other");
    bench::MockLlmServer mock;
    GaiaAgent agent(cfgFor(mock), home.options());
    EXPECT_EQ(loadBrief(agent).value("instructions", ""), kBrief);
}

TEST(LearnedSkills, TheOptionAndTheEnvironmentSwitchBothRunSkillsAsWritten) {
    Home home;
    home.limitFifty();
    bench::MockLlmServer mock;
    {
        GaiaAgent::Options o = home.options();
        o.learnedSkills = false;
        GaiaAgent agent(cfgFor(mock), o);
        const json loaded = loadBrief(agent);
        EXPECT_EQ(loaded.value("instructions", ""), kBrief);
        EXPECT_FALSE(loaded.contains("learned_changes"));
    }
    GaiaAgent agent(cfgFor(mock), home.options());
    for (const char* on : {"1", "true", "YES", " on "}) {
        ScopedEnv off("GAIA_NO_LEARNED_SKILLS", on);
        EXPECT_EQ(loadBrief(agent).value("instructions", ""), kBrief) << on;
    }
    // Read on every load: clearing it brings the correction back without a restart.
    for (const char* notOn : {"", "0", "false"}) {
        ScopedEnv off("GAIA_NO_LEARNED_SKILLS", notOn);
        EXPECT_NE(loadBrief(agent).value("instructions", "").find("--limit 50"), std::string::npos) << notOn;
    }
}

TEST(LearnedSkills, AChatWithMemoryOffOrPrivateRunsSkillsAsWritten) {
    Home home;
    home.limitFifty();
    bench::MockLlmServer mock;
    GaiaAgent::Options o = home.options();
    o.memoryOff = std::make_shared<std::atomic<bool>>(false);
    o.memoryPrivate = std::make_shared<std::atomic<bool>>(false);
    GaiaAgent agent(cfgFor(mock), o);
    EXPECT_NE(loadBrief(agent).value("instructions", "").find("--limit 50"), std::string::npos);
    o.memoryOff->store(true);
    EXPECT_EQ(loadBrief(agent).value("instructions", ""), kBrief);
    o.memoryOff->store(false);
    o.memoryPrivate->store(true);
    EXPECT_EQ(loadBrief(agent).value("instructions", ""), kBrief);
    o.memoryPrivate->store(false);
    EXPECT_NE(loadBrief(agent).value("instructions", "").find("--limit 50"), std::string::npos);
}

TEST(LearnedSkills, WithNoMemoryAtAllSkillsRunAsWritten) {
    Home home;
    home.limitFifty();
    bench::MockLlmServer mock;
    GaiaAgent::Options o = home.options();
    o.memory = false;
    GaiaAgent agent(cfgFor(mock), o);
    EXPECT_EQ(loadBrief(agent).value("instructions", ""), kBrief);
}

TEST(LearnedSkills, ACorrectionToTextThatHasSinceChangedLeavesTheSkillAsWritten) {
    Home home;
    home.delta("delta_stale", "commands", {{"body", "## Commands\n\nRun nothing.\n"}}, "replace_section",
               "installed:gaia", "active", "sha256:0000");
    home.delta("delta_gone", "commands", {{"old", "text no longer there"}, {"new", "x"}});
    bench::MockLlmServer mock;
    GaiaAgent agent(cfgFor(mock), home.options());
    const json loaded = loadBrief(agent);
    EXPECT_EQ(loaded.value("instructions", ""), kBrief);
    EXPECT_FALSE(loaded.contains("learned_changes"));
}

TEST(LearnedSkills, ARowThatIsNotJsonLeavesTheWholeSkillAsWritten) {
    Home home;
    home.delta("delta_good", "brief-shape", {{"old", "three"}, {"new", "five"}});
    home.delta("delta_bad", "commands", json::object(), "replace_snippet", "installed:gaia", "active", "",
               "2026-11-30T10:00:00.000000-08:00", "{not json");
    bench::MockLlmServer mock;
    GaiaAgent agent(cfgFor(mock), home.options());
    json loaded;
    ASSERT_NO_THROW(loaded = loadBrief(agent));
    ASSERT_EQ(loaded.value("status", ""), "success") << loaded.dump();
    EXPECT_EQ(loaded.value("instructions", ""), kBrief);
    EXPECT_FALSE(loaded.contains("learned_changes"));
    MemoryStore store(home.memory());
    EXPECT_THROW(store.searchDeltas("morning-brief", {"installed:gaia"}, "active"), std::runtime_error);
}

TEST(LearnedSkills, ADamagedRowNeverStopsASkillLoading) {
    Home home;
    home.delta("delta_bad2", "commands", json::array({1, 2}), "replace_section");
    home.delta("delta_bad3", "commands", {{"body", 7}}, "no_such_kind");
    home.delta("delta_good", "brief-shape", {{"old", "three"}, {"new", "five"}});
    bench::MockLlmServer mock;
    GaiaAgent agent(cfgFor(mock), home.options());
    json loaded;
    ASSERT_NO_THROW(loaded = loadBrief(agent));
    ASSERT_EQ(loaded.value("status", ""), "success") << loaded.dump();
    const std::string text = loaded.value("instructions", "");
    EXPECT_NE(text.find("the five most urgent"), std::string::npos) << text;
    EXPECT_NE(text.find("--limit 20"), std::string::npos) << "the damaged rows changed nothing";
    EXPECT_EQ(loaded.value("learned_changes", 0), 1);
}

TEST(LearnedSkills, ASkillHeldInThePromptCarriesItsCorrections) {
    Home home;
    SkillLibrary lib({SkillRoot{"user", (home.path / "skills").u8string(), true, false}});
    lib.setBodyResolver([](const Skill& authored) {
        SkillDelta d;
        d.id = "d1";
        d.kind = SkillDelta::kReplaceSnippet;
        d.anchorSection = "commands";
        d.payload = {{"old", "--limit 20"}, {"new", "--limit 50"}};
        d.status = SkillDelta::kActive;
        return resolveSkillBody(authored.body, {d});
    });
    ASSERT_TRUE(lib.loadSkill("morning-brief"));
    const std::string prompt = lib.renderPrompt();
    EXPECT_NE(prompt.find("--limit 50"), std::string::npos) << prompt;
    EXPECT_EQ(prompt.find("--limit 20"), std::string::npos) << prompt;
    // loadFull stays the file as written.
    EXPECT_NE(lib.loadFull("morning-brief").body.find("--limit 20"), std::string::npos);
}

TEST(LearnedSkills, AResolverThatFailsLeavesTheSkillAsWritten) {
    Home home;
    SkillLibrary lib({SkillRoot{"user", (home.path / "skills").u8string(), true, false}});
    lib.setBodyResolver([](const Skill&) -> ResolvedSkill { throw std::runtime_error("database is locked"); });
    size_t applied = 7;
    Skill s;
    ASSERT_NO_THROW(s = lib.loadEffective("morning-brief", &applied));
    EXPECT_EQ(s.body, kBrief);
    EXPECT_EQ(applied, 0u);
}

TEST(LearnedSkills, ASkillHeldInThePromptFollowsTheSwitchesOnEveryPrompt) {
    Home home;
    SkillLibrary lib({SkillRoot{"user", (home.path / "skills").u8string(), true, false}});
    bool learned = true;
    lib.setBodyResolver([&](const Skill& authored) {
        ResolvedSkill r;
        r.body = learned ? authored.body + "\nLEARNED" : authored.body;
        return r;
    });
    ASSERT_TRUE(lib.loadSkill("morning-brief"));
    EXPECT_NE(lib.renderPrompt().find("LEARNED"), std::string::npos);
    learned = false;
    EXPECT_EQ(lib.renderPrompt().find("LEARNED"), std::string::npos) << "resolved when loaded, not when rendered";
    learned = true;
    EXPECT_NE(lib.renderPrompt().find("LEARNED"), std::string::npos);
}

TEST(LearnedSkills, AResearchTurnsSkillLosesItsCorrectionsWhenTheChatGoesPrivate) {
    Home home;
    const std::string research = "## Steps\n\nSearch the web, then cite three sources.";
    home.skill("research-report", research);
    home.delta("delta_r1", "steps", {{"old", "three sources"}, {"new", "five sources"}}, "replace_snippet",
               "installed:gaia", "active", "", "2026-11-30T09:00:00.000000-08:00", "", "research-report", research);
    bench::MockLlmServer mock;
    mock.pushResponse(json{{"choices", json::array({{{"message", {{"role", "assistant"}, {"content", "Report one."}}}}})}}.dump());
    mock.pushResponse(json{{"choices", json::array({{{"message", {{"role", "assistant"}, {"content", "Report two."}}}}})}}.dump());
    GaiaAgent::Options o = home.options();
    o.webTools = true;
    o.memoryPrivate = std::make_shared<std::atomic<bool>>(false);
    GaiaAgent agent(cfgFor(mock), o);

    agent.processQuery("/research RISC-V vector extensions");
    o.memoryPrivate->store(true);
    agent.processQuery("/research RISC-V vector extensions");

    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 2u);
    EXPECT_NE(bodies[0].find("cite five sources"), std::string::npos) << bodies[0].substr(0, 600);
    EXPECT_EQ(bodies[0].find("cite three sources"), std::string::npos);
    EXPECT_NE(bodies[1].find("cite three sources"), std::string::npos) << "the skill stayed in the prompt as loaded";
    EXPECT_EQ(bodies[1].find("cite five sources"), std::string::npos);
}
