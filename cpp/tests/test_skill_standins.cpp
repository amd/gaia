// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The stand-in skills' records and the shared rule table in
// tests/fixtures/skill_standins/, read by gaiacpp. tests/unit/test_skill_standins.py
// reads the same files.

#include <gtest/gtest.h>

#include <nlohmann/json.hpp>

#include <gaia/skill_record.h>

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <regex>
#include <set>
#include <sstream>
#include <string>

using namespace gaia;
namespace fs = std::filesystem;
using json = nlohmann::json;

namespace {

const fs::path kStandins = fs::u8path(GAIA_REPO_FIXTURES_DIR) / "skill_standins";

std::string readStandin(const std::string& name) {
    std::ifstream in(kStandins / name, std::ios::binary);
    std::stringstream buffer;
    buffer << in.rdbuf();
    return buffer.str();
}

SkillRecords standinRecords() {
    std::string text = readStandin("records.json");
    const std::string placeholder = "{acmecal}";
    for (auto at = text.find(placeholder); at != std::string::npos; at = text.find(placeholder)) {
        text.replace(at, placeholder.size(), "/opt/acmecal/bin/acmecal");
    }
    return parseSkillRecords(text);
}

std::vector<json> ruleCases() {
    const json table = json::parse(readStandin("rule_table.json"));
    std::vector<json> out;
    for (const auto& c : table.at("cases")) {
        json merged = table.at("defaults");
        merged.update(c);
        out.push_back(merged);
    }
    return out;
}

int rank(const std::string& level) {
    return level == "read-write" ? 2 : level == "read-only" ? 1 : 0;
}

// True when some added skill is Read-write for this chat: the lower of its
// everywhere level and the chat's.
bool anyReadWrite(const json& c) {
    for (const auto& [skill, level] : c.at("levels").items()) {
        int effective = rank(level.get<std::string>());
        if (c.at("chat_levels").contains(skill)) {
            effective = std::min(effective, rank(c.at("chat_levels").at(skill).get<std::string>()));
        }
        if (effective == 2) return true;
    }
    return false;
}

}  // namespace

TEST(SkillStandins, RecordsParse) {
    const SkillRecords records = standinRecords();
    ASSERT_EQ(records.size(), 2u);
    const SkillRecord& tracker = records.at("acme-tracker");
    ASSERT_NE(tracker.command("tickets.delete"), nullptr);
    EXPECT_EQ(tracker.command("tickets.delete")->kind, CommandKind::Irreversible);
    EXPECT_EQ(tracker.command("tickets.list")->flags,
              (std::vector<std::string>{"--query", "--limit"}));
    const SkillRecord& calendar = records.at("acme-calendar");
    ASSERT_NE(calendar.command("events.create"), nullptr);
    EXPECT_EQ(calendar.command("events.create")->subcommand,
              (std::vector<std::string>{"events", "create"}));
    EXPECT_TRUE(tracker.codeTrusted);
}

TEST(SkillStandins, RuleTableIsWellFormed) {
    const SkillRecords records = standinRecords();
    const std::set<std::string> levels = {"off", "read-only", "read-write"};
    const std::set<std::string> seen = {"read", "change", "irreversible", "unknown", "outside"};
    const std::set<std::string> outcomes = {"runs", "asks", "not_run"};
    const std::regex trackerPath(R"(\{tracker\}/([\w/.]+))");
    std::set<std::string> ids;
    const auto cases = ruleCases();
    ASSERT_GT(cases.size(), 50u);
    for (const auto& c : cases) {
        const std::string id = c.at("id").get<std::string>();
        EXPECT_TRUE(ids.insert(id).second) << id;
        EXPECT_TRUE(outcomes.count(c.at("expect").get<std::string>())) << id;
        EXPECT_TRUE(seen.count(c.at("seen").get<std::string>())) << id;
        const std::string mode = c.at("mode").get<std::string>();
        EXPECT_TRUE(mode == "ask" || mode == "full") << id;
        for (const char* key : {"levels", "chat_levels"}) {
            for (const auto& [skill, level] : c.at(key).items()) {
                EXPECT_TRUE(records.count(skill)) << id;
                EXPECT_TRUE(levels.count(level.get<std::string>())) << id;
            }
        }
        for (const auto& grant : c.at("always")) {
            const std::string skill = grant.at("skill").get<std::string>();
            ASSERT_TRUE(records.count(skill)) << id;
            if (!grant.value("all_changes", false)) {
                EXPECT_NE(records.at(skill).command(grant.at("action").get<std::string>()), nullptr)
                    << id;
            }
        }
        const std::string text = c.dump();
        for (std::sregex_iterator it(text.begin(), text.end(), trackerPath), end; it != end; ++it) {
            EXPECT_TRUE(fs::is_regular_file(kStandins / "acme-tracker" / (*it)[1].str()))
                << id << ": " << (*it)[1].str();
        }
    }
}

TEST(SkillStandins, RuleTableKeepsTheFixedRules) {
    for (const auto& c : ruleCases()) {
        const std::string id = c.at("id").get<std::string>();
        const std::string expect = c.at("expect").get<std::string>();
        const std::string kind = c.at("seen").get<std::string>();
        const bool skillCommand = kind != "outside";
        if (!c.at("person").get<bool>() && kind != "read") EXPECT_EQ(expect, "not_run") << id;
        if (skillCommand && (c.at("mode") == "full" || kind == "read")) EXPECT_NE(expect, "asks") << id;
        if (skillCommand && kind != "read" && !anyReadWrite(c)) EXPECT_EQ(expect, "not_run") << id;
    }
}
