// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// gaiacpp's reader for skill-lock.json. The fixtures are shared with the
// Python tests (tests/unit/test_skill_record.py) so both sides agree.

#include <gtest/gtest.h>

#include <nlohmann/json.hpp>

#include <gaia/skill.h>
#include <gaia/skill_record.h>

#include <filesystem>
#include <fstream>
#include <random>
#include <sstream>
#include <string>

using namespace gaia;
namespace fs = std::filesystem;

namespace {

const fs::path kFixtures = fs::u8path(GAIA_REPO_FIXTURES_DIR) / "skill_record";

std::string readFixture(const std::string& name) {
    std::ifstream in(kFixtures / name, std::ios::binary);
    std::stringstream buffer;
    buffer << in.rdbuf();
    return buffer.str();
}

std::string one(const std::string& fields) {
    return R"({"schema_version": 1, "skills": {"x": {"name": "x", "version": "1")" +
           (fields.empty() ? std::string() : ", " + fields) + "}}}";
}

std::string refusal(const std::string& text) {
    try {
        parseSkillRecords(text);
    } catch (const SkillValidationError& e) {
        return e.what();
    }
    return "";
}

class TempRoot {
public:
    TempRoot() {
        std::mt19937_64 rng(std::random_device{}());
        path_ = fs::temp_directory_path() / ("gaia-skill-record-" + std::to_string(rng()));
        fs::create_directories(path_);
    }
    ~TempRoot() {
        std::error_code ec;
        fs::remove_all(path_, ec);
    }
    const fs::path& path() const { return path_; }

private:
    fs::path path_;
};

}  // namespace

TEST(SkillRecord, ReadsTheSharedFixture) {
    const SkillRecords records = parseSkillRecords(readFixture("skill-lock.json"));
    ASSERT_EQ(records.size(), 3u);
    const SkillRecord& r = records.at("acme-tracker");
    EXPECT_EQ(r.access, SkillAccess::ReadOnly);
    EXPECT_EQ(r.setupState, SetupState::Done);
    EXPECT_TRUE(r.codeTrusted);
    EXPECT_EQ(r.codeDigest, "sha256:2222");
    ASSERT_EQ(r.commands.size(), 3u);
    EXPECT_EQ(r.commands[0].id, "ticket.list");
    EXPECT_EQ(r.commands[0].kind, CommandKind::Read);
    EXPECT_EQ(r.commands[2].kind, CommandKind::Irreversible);
    const ReviewedCommand* comment = r.command("ticket.comment");
    ASSERT_NE(comment, nullptr);
    EXPECT_EQ(comment->kind, CommandKind::Change);
    EXPECT_EQ(comment->program, "/opt/acme/bin/acme");
    EXPECT_EQ(comment->subcommand, (std::vector<std::string>{"ticket", "comment"}));
    EXPECT_EQ(comment->flags, (std::vector<std::string>{"--body"}));
    EXPECT_EQ(comment->templateText, "Posts this comment on {1}: {--body}");
    EXPECT_EQ(r.command("missing"), nullptr);
    EXPECT_EQ(r.safety.result, SafetyResult::Passed);
    EXPECT_EQ(r.safety.model, "example-model");
    ASSERT_EQ(r.alwaysRun.size(), 2u);
    EXPECT_EQ(r.alwaysRun[0].action, "ticket.comment");
    EXPECT_FALSE(r.alwaysRun[0].allChanges);
    EXPECT_TRUE(r.alwaysRun[1].allChanges);
    EXPECT_EQ(r.fileDigests.at("scripts/list_tickets.py"), "sha256:3333");
    EXPECT_EQ(r.signInFiles, (std::vector<std::string>{"~/.acme/token.json"}));
}

TEST(SkillRecord, EntriesWithoutReviewKeepTodaysMeaning) {
    const SkillRecords records = parseSkillRecords(readFixture("skill-lock.json"));
    for (const char* name : {"web-research", "pasted-notes"}) {
        const SkillRecord& r = records.at(name);
        EXPECT_EQ(r.access, SkillAccess::Unset) << name;
        EXPECT_TRUE(r.commands.empty()) << name;
        EXPECT_EQ(r.safety.result, SafetyResult::Unset) << name;
    }
    EXPECT_FALSE(records.at("pasted-notes").codeTrusted);
    EXPECT_TRUE(records.at("pasted-notes").captured);
    EXPECT_TRUE(records.at("web-research").codeTrusted);
}

TEST(SkillRecord, SharedBadFixturesAreRefused) {
    EXPECT_NE(refusal(readFixture("bad-access.json")).find("'access' is 'read-mostly'"),
              std::string::npos);
    EXPECT_NE(refusal(readFixture("bad-command-path.json"))
                  .find("may not step outside the skill folder"),
              std::string::npos);
    EXPECT_NE(refusal(readFixture("bad-schema.json")).find("schema v2"), std::string::npos);
}

namespace {

const char* accessName(SkillAccess a) {
    switch (a) {
        case SkillAccess::Off: return "off";
        case SkillAccess::ReadOnly: return "read-only";
        case SkillAccess::ReadWrite: return "read-write";
        default: return "";
    }
}

const char* kindName(CommandKind k) {
    switch (k) {
        case CommandKind::Read: return "read";
        case CommandKind::Irreversible: return "irreversible";
        default: return "change";
    }
}

std::string caseDocument(const nlohmann::json& c) {
    if (c.contains("text")) return c["text"].get<std::string>();
    if (c.contains("document")) return c["document"].dump();
    nlohmann::json entry = {{"name", "x"}, {"version", "1"}};
    entry.update(c["entry"]);
    return nlohmann::json{{"schema_version", 1}, {"skills", {{"x", entry}}}}.dump();
}

const nlohmann::json& sharedCases() {
    static const nlohmann::json cases = nlohmann::json::parse(readFixture("cases.json"));
    return cases;
}

}  // namespace

// The same table drives tests/unit/test_skill_record.py, so both parsers
// refuse and accept exactly the same records.
TEST(SkillRecord, SharedRefusedCases) {
    ASSERT_FALSE(sharedCases()["refused"].empty());
    for (const auto& c : sharedCases()["refused"]) {
        const std::string doc = caseDocument(c);
        const std::string message = refusal(doc);
        const std::string fragment = c["error"].get<std::string>();
        EXPECT_NE(message.find(fragment), std::string::npos) << doc << " -> '" << message << "'";
        EXPECT_NE(message.find("skill-lock.json"), std::string::npos) << doc;
    }
}

TEST(SkillRecord, SharedAcceptedCases) {
    ASSERT_FALSE(sharedCases()["accepted"].empty());
    for (const auto& c : sharedCases()["accepted"]) {
        const std::string doc = caseDocument(c);
        SkillRecords records;
        ASSERT_NO_THROW(records = parseSkillRecords(doc)) << doc << " -> " << refusal(doc);
        if (!c.contains("expect")) continue;
        const nlohmann::json& e = c["expect"];
        const SkillRecord& r = records.at("x");
        if (e.contains("source")) EXPECT_EQ(r.source, e["source"].get<std::string>()) << doc;
        if (e.contains("code_trusted")) EXPECT_EQ(r.codeTrusted, e["code_trusted"].get<bool>()) << doc;
        if (e.contains("captured")) EXPECT_EQ(r.captured, e["captured"].get<bool>()) << doc;
        if (e.contains("access")) EXPECT_EQ(accessName(r.access), e["access"].get<std::string>()) << doc;
        if (e.contains("kind")) {
            ASSERT_FALSE(r.commands.empty()) << doc;
            EXPECT_EQ(kindName(r.commands[0].kind), e["kind"].get<std::string>()) << doc;
        }
        if (e.contains("program")) {
            ASSERT_FALSE(r.commands.empty()) << doc;
            EXPECT_EQ(r.commands[0].program, e["program"].get<std::string>()) << doc;
        }
    }
}

TEST(SkillRecord, RefusesBrokenDocuments) {
    EXPECT_NE(refusal("{not json").find("not readable JSON"), std::string::npos);
    EXPECT_NE(refusal("[]").find("'skills' map"), std::string::npos);
    EXPECT_NE(refusal(R"({"schema_version": "1", "skills": {}})").find("schema v"),
              std::string::npos);
    EXPECT_NE(refusal(R"({"skills": []})").find("'skills' must be an object"), std::string::npos);
    EXPECT_NE(refusal(R"({"skills": {"x": {"name": "x"}}})").find("'version'"),
              std::string::npos);
}

TEST(SkillRecord, LoadFromRoot) {
    TempRoot root;
    EXPECT_TRUE(loadSkillRecords(root.path().u8string()).empty());
    std::ofstream(root.path() / kSkillRecordFile, std::ios::binary)
        << readFixture("skill-lock.json");
    EXPECT_EQ(loadSkillRecords(root.path().u8string()).size(), 3u);
    std::ofstream(root.path() / kSkillRecordFile, std::ios::binary | std::ios::trunc) << "{";
    EXPECT_THROW(loadSkillRecords(root.path().u8string()), SkillValidationError);
}

TEST(SkillRecord, AFolderAtTheRecordPathIsRefused) {
    TempRoot root;
    fs::create_directories(root.path() / kSkillRecordFile);
    EXPECT_THROW(loadSkillRecords(root.path().u8string()), SkillValidationError);
}
