// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// A throwaway GAIA home with one installed skill and a memory file, for the
// tests of learned skill changes.

#pragma once

#include <atomic>
#include <filesystem>
#include <fstream>
#include <random>
#include <string>

#include "../../agents/gaiacpp/gaia_agent.h"
#include <gaia/database.h>
#include <gaia/memory_store.h>
#include <gaia/skill_library.h>
#include "mock_llm_server.h"

namespace learnedtest {

using namespace gaia;
namespace fs = std::filesystem;

inline const char* const kBrief =
    "Use this for a morning brief.\n\n## Brief shape\n\nOpen with the three most urgent items.\n\n"
    "## Commands\n\nRun `gh issue list --limit 20` to read the backlog.";

inline void putEnv(const char* name, const std::string& value) {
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

inline AgentConfig cfgFor(const bench::MockLlmServer& mock) {
    AgentConfig c;
    c.baseUrl = mock.baseUrl();
    c.modelId = "Gemma-4-E4B-it-GGUF";
    c.silentMode = true;
    c.streaming = false;
    return c;
}

inline json loadBrief(GaiaAgent& agent) {
    return agent.toolRegistry().executeTool("load_skill", json{{"name", "morning-brief"}});
}

}  // namespace learnedtest
