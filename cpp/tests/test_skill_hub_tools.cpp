// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <gaia/skill_library.h>
#include <gaia/skill_signing.h>
#include <gaia/tool_registry.h>

#include <cstdint>
#include <filesystem>
#include <fstream>
#include <random>
#include <sstream>
#include <thread>

#include "support/env.h"
#include "support/mock_llm_server.h"
#include "support/wait_until.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

const fs::path kSigned = fs::path(GAIA_TEST_FIXTURES_DIR) / "signed_skill";

struct Home {
    fs::path path;
    testsupport::EnvGuard home{"GAIA_HOME"};
    Home() {
        std::mt19937_64 rng(std::random_device{}());
        path = fs::temp_directory_path() / ("gaia-hubtools-" + std::to_string(rng()));
        fs::create_directories(path / "skills");
        home.set(path.u8string());
    }
    ~Home() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

// An uncompressed zip of @p entries (name, bytes).
std::string zipOf(const std::vector<std::pair<std::string, std::string>>& entries) {
    const auto crc32 = [](const std::string& data) {
        std::uint32_t crc = 0xFFFFFFFFu;
        for (unsigned char b : data) {
            crc ^= b;
            for (int i = 0; i < 8; ++i) crc = (crc & 1u) ? (crc >> 1) ^ 0xEDB88320u : (crc >> 1);
        }
        return ~crc;
    };
    const auto put16 = [](std::string& o, std::uint16_t v) {
        o.push_back(static_cast<char>(v & 0xFFu));
        o.push_back(static_cast<char>((v >> 8) & 0xFFu));
    };
    const auto put32 = [](std::string& o, std::uint32_t v) {
        for (int i = 0; i < 4; ++i) o.push_back(static_cast<char>((v >> (i * 8)) & 0xFFu));
    };
    std::string body, central;
    for (const auto& [name, data] : entries) {
        const auto off = static_cast<std::uint32_t>(body.size());
        const std::uint32_t crc = crc32(data);
        const auto size = static_cast<std::uint32_t>(data.size());
        const auto nameLen = static_cast<std::uint16_t>(name.size());
        put32(body, 0x04034B50u);
        for (std::uint16_t v : {20, 0, 0, 0, 0x5C21}) put16(body, v);
        for (std::uint32_t v : {crc, size, size}) put32(body, v);
        put16(body, nameLen);
        put16(body, 0);
        body += name + data;
        put32(central, 0x02014B50u);
        for (std::uint16_t v : {20, 20, 0, 0, 0, 0x5C21}) put16(central, v);
        for (std::uint32_t v : {crc, size, size}) put32(central, v);
        put16(central, nameLen);
        for (int i = 0; i < 4; ++i) put16(central, 0);
        put32(central, 0);
        put32(central, off);
        central += name;
    }
    std::string end;
    put32(end, 0x06054B50u);
    put16(end, 0);
    put16(end, 0);
    put16(end, static_cast<std::uint16_t>(entries.size()));
    put16(end, static_cast<std::uint16_t>(entries.size()));
    put32(end, static_cast<std::uint32_t>(central.size()));
    put32(end, static_cast<std::uint32_t>(body.size()));
    put16(end, 0);
    return body + central + end;
}

// The files of a skill folder as a zip with the folder's name on top.
std::string zipOfFolder(const fs::path& folder) {
    std::vector<std::pair<std::string, std::string>> entries;
    for (const auto& item : fs::recursive_directory_iterator(folder)) {
        if (!item.is_regular_file()) continue;
        std::ifstream in(item.path(), std::ios::binary);
        std::ostringstream bytes;
        bytes << in.rdbuf();
        entries.emplace_back(folder.filename().generic_string() + "/" + fs::relative(item.path(), folder).generic_string(),
                             bytes.str());
    }
    return zipOf(entries);
}

// A hub serving an index, and bundles published by name.
struct Hub {
    httplib::Server srv;
    std::thread thread;
    testsupport::EnvGuard url{"GAIA_HUB_URL"};
    std::string index;
    std::map<std::string, std::pair<std::string, std::string>> bundles;  // name -> (manifest, zip)

    Hub() {
        srv.Get("/index.json", [this](const httplib::Request&, httplib::Response& res) {
            res.set_content(index, "application/json");
        });
        srv.Get(R"(/skills/([^/]+)/manifest.json)", [this](const httplib::Request& req, httplib::Response& res) {
            const auto it = bundles.find(req.matches[1]);
            if (it == bundles.end()) {
                res.status = 404;
                return;
            }
            res.set_content(it->second.first, "application/json");
        });
        srv.Get(R"(/skills/([^/]+)/([^/]+)/([^/]+))", [this](const httplib::Request& req, httplib::Response& res) {
            const auto it = bundles.find(req.matches[1]);
            if (it == bundles.end()) {
                res.status = 404;
                return;
            }
            res.set_content(it->second.second, "application/zip");
        });
        const int port = srv.bind_to_any_port("127.0.0.1");
        thread = std::thread([this] { srv.listen_after_bind(); });
        EXPECT_TRUE(testsupport::waitListening(srv));
        url.set("http://127.0.0.1:" + std::to_string(port));
    }
    ~Hub() { stop(); }
    void stop() {
        srv.stop();
        if (thread.joinable()) thread.join();
    }
    void publish(const std::string& name, const std::string& version, const std::string& zip, const std::string& sha = "") {
        const std::string manifest =
            json{{"name", name},
                 {"latest_version", version},
                 {"versions",
                  {{version,
                    {{"artifact", {{"filename", name + "-" + version + ".zip"}, {"sha256", sha.empty() ? skillSha256Hex(zip) : sha}}}}}}}}
                .dump();
        bundles[name] = {manifest, zip};
    }
};

const char* kIndex = R"({"generated_at":"2026-12-01T00:00:00Z","agents":[
  {"id":"gaia","name":"GAIA","description":"The flagship agent that summarizes everything"},
  {"id":"summarize","type":"skill","name":"Summarize","description":"Summarize a document or a long thread","latest_version":"1.2.0","security_tier":"verified"},
  {"id":"inbox-triage","type":"skill","name":"Inbox triage","description":"Sort mail into what needs a reply","latest_version":"0.4.0",
   "skill_metadata":{"security_tier":"community","tools":[{"name":"triage_inbox"}]}},
  {"id":"signed-demo","type":"skill","name":"Signed demo","description":"A demo of a signed skill for a document","version":"1.2.0"},
  {"type":"skill","name":"no id"}
]})";

std::vector<std::string> namesOf(const json& entries) {
    std::vector<std::string> names;
    for (const auto& e : entries) names.push_back(e.value("id", e.value("name", "")));
    return names;
}

// A bundle's checksum and signature need OpenSSL, which a local build may lack.
bool canVerifyBundles() {
    try {
        skillSha256Hex("x");
        return true;
    } catch (const SkillError&) {
        return false;
    }
}

void allowAll(ToolRegistry& reg) {
    reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
}

}  // namespace

TEST(SkillHubToolsTest, MatchingStaysOnThisPcAndRanksByWordsMatched) {
    const json agents = json::parse(kIndex)["agents"];
    EXPECT_EQ(namesOf(SkillLibrary::matchHubSkills(agents, "")),
              (std::vector<std::string>{"summarize", "inbox-triage", "signed-demo"}))
        << "every skill, in catalog order: agents and entries without an id are not skills";
    EXPECT_EQ(namesOf(SkillLibrary::matchHubSkills(agents, "signed document")),
              (std::vector<std::string>{"signed-demo", "summarize"}))
        << "two words matched come before one";
    EXPECT_EQ(namesOf(SkillLibrary::matchHubSkills(agents, "Summarization of a thread")),
              (std::vector<std::string>{"summarize"}))
        << "'of' and 'a' are ignored beside longer words, and a word ending still finds its stem";
    EXPECT_EQ(namesOf(SkillLibrary::matchHubSkills(agents, "triage_inbox")), (std::vector<std::string>{"inbox-triage"}))
        << "a tool name finds the skill that ships it";
    EXPECT_TRUE(SkillLibrary::matchHubSkills(agents, "spreadsheet").empty());
    EXPECT_TRUE(SkillLibrary::matchHubSkills(json::object(), "x").empty());
}

TEST(SkillHubToolsTest, SearchReadsTheHubAndFallsBackToItsLastCopy) {
    Home home;
    SkillLibrary lib({SkillRoot{"user", (home.path / "skills").u8string()}});
    ToolRegistry reg;
    lib.registerHubTools(reg);
    ASSERT_NE(reg.findTool("search_skill_hub"), nullptr);
    EXPECT_TRUE(reg.findTool("search_skill_hub")->onDemand);
    {
        // Nothing reachable and nothing kept: an error that says so, not an empty list.
        testsupport::EnvGuard url("GAIA_HUB_URL");
        url.set("http://127.0.0.1:9");
        const json r = reg.executeTool("search_skill_hub", {{"query", "summarize"}});
        EXPECT_EQ(r.value("status", ""), "error") << r.dump();
        EXPECT_NE(r.value("error", "").find("no offline copy"), std::string::npos) << r.dump();
    }
    {
        Hub hub;
        hub.index = kIndex;
        const json r = reg.executeTool("search_skill_hub", {{"query", "mail reply"}});
        ASSERT_EQ(r.value("status", ""), "success") << r.dump();
        ASSERT_EQ(r.value("count", 0), 1);
        EXPECT_EQ(r["results"][0]["name"], "inbox-triage");
        EXPECT_EQ(r["results"][0]["title"], "Inbox triage");
        EXPECT_EQ(r["results"][0]["version"], "0.4.0");
        EXPECT_EQ(r["results"][0]["security_tier"], "community") << "from skill_metadata when the entry has none";
        EXPECT_EQ(r["results"][0]["installed"], false);
        EXPECT_FALSE(r.contains("warning"));
        EXPECT_EQ(reg.executeTool("search_skill_hub", json::object()).value("count", 0), 3);

        const json kept = json::parse(std::ifstream(home.path / "catalog-cache.json"));
        EXPECT_EQ(kept["agents"].size(), 5u);
        EXPECT_FALSE(kept.value("_gaia_cached_at", "").empty()) << "stamped as the Python side stamps it";
    }
    // The hub is gone: the kept copy answers, and says how old it is.
    testsupport::EnvGuard url("GAIA_HUB_URL");
    url.set("http://127.0.0.1:9");
    const json offline = reg.executeTool("search_skill_hub", {{"query", "summarize"}});
    ASSERT_EQ(offline.value("status", ""), "success") << offline.dump();
    EXPECT_EQ(offline["results"][0]["name"], "summarize");
    EXPECT_NE(offline.value("warning", "").find("2026-12-01T00:00:00Z"), std::string::npos) << offline.dump();
}

TEST(SkillHubToolsTest, ASignedSkillInstallsAfterTheUserSaysYesAndIsRemovedTheSameWay) {
    if (!canVerifyBundles()) GTEST_SKIP() << "this build has no OpenSSL to check a bundle with";
    Home home;
    fs::copy_file(kSigned / "trust" / "trusted-keys.json", home.path / "skills" / "trusted-keys.json");
    Hub hub;
    hub.publish("signed-demo", "1.2.0", zipOfFolder(kSigned / "bundle" / "signed-demo"));
    SkillLibrary lib({SkillRoot{"user", (home.path / "skills").u8string()}});
    int changed = 0;
    ToolRegistry reg;
    lib.registerHubTools(reg, [&changed] { ++changed; });
    for (const char* gated : {"install_skill", "remove_skill"}) {
        ASSERT_NE(reg.findTool(gated), nullptr);
        EXPECT_EQ(reg.findTool(gated)->policy, ToolPolicy::CONFIRM) << gated;
        EXPECT_TRUE(reg.findTool(gated)->onDemand) << gated;
    }

    // Asked and refused: nothing is downloaded.
    reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::DENY; });
    reg.executeTool("install_skill", {{"name", "signed-demo"}});
    EXPECT_FALSE(fs::exists(home.path / "skills" / "signed-demo"));

    allowAll(reg);
    const json r = reg.executeTool("install_skill", {{"name", "signed-demo"}, {"version", "*"}});
    ASSERT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(r.value("security_tier", ""), "community");
    EXPECT_EQ(r.value("version", ""), "1.2.0");
    EXPECT_EQ(r.value("requested", ""), "*");
    EXPECT_NE(r.value("next_step", "").find("load_skill('signed-demo')"), std::string::npos) << r.dump();
    EXPECT_TRUE(fs::is_regular_file(home.path / "skills" / "signed-demo" / "SKILL.md"));
    EXPECT_EQ(lib.skills().count("signed-demo"), 1u) << "listed without waiting for the next turn";
    EXPECT_EQ(changed, 1);

    ASSERT_TRUE(lib.loadSkill("signed-demo"));
    const json gone = reg.executeTool("remove_skill", {{"name", "signed-demo"}});
    ASSERT_EQ(gone.value("status", ""), "success") << gone.dump();
    EXPECT_EQ(gone.value("version", ""), "1.2.0");
    EXPECT_EQ(gone.value("unloaded_from_session", false), true);
    EXPECT_FALSE(fs::exists(home.path / "skills" / "signed-demo"));
    EXPECT_EQ(lib.skills().count("signed-demo"), 0u);
    EXPECT_EQ(changed, 2);

    const json again = reg.executeTool("remove_skill", {{"name", "signed-demo"}});
    EXPECT_EQ(again.value("status", ""), "error");
    EXPECT_NE(again.value("error", "").find("No skill named 'signed-demo'"), std::string::npos) << again.dump();
}

TEST(SkillHubToolsTest, WhatTheModelMayNotInstallIsRefusedWithTheReason) {
    if (!canVerifyBundles()) GTEST_SKIP() << "this build has no OpenSSL to check a bundle with";
    Home home;
    Hub hub;
    const std::string plain = "---\nname: plain\ndescription: An unsigned skill\n---\n\nDo the thing.\n";
    hub.publish("plain", "1.0.0", zipOf({{"plain/SKILL.md", plain}}));
    hub.publish("swapped", "1.0.0", zipOf({{"swapped/SKILL.md", plain}}), std::string(64, 'a'));
    // Signed by a trusted publisher, with a file changed after signing.
    fs::copy_file(kSigned / "trust" / "trusted-keys.json", home.path / "skills" / "trusted-keys.json");
    {
        const fs::path work = home.path / "work" / "signed-demo";
        fs::create_directories(work.parent_path());
        fs::copy(kSigned / "bundle" / "signed-demo", work, fs::copy_options::recursive);
        std::ofstream(work / "refs" / "notes.md", std::ios::app) << "injected\n";
        hub.publish("signed-demo", "1.2.0", zipOfFolder(work));
    }
    SkillLibrary lib({SkillRoot{"user", (home.path / "skills").u8string()}});
    ToolRegistry reg;
    lib.registerHubTools(reg);
    allowAll(reg);

    const json unsignedSkill = reg.executeTool("install_skill", {{"name", "plain"}});
    EXPECT_EQ(unsignedSkill.value("status", ""), "error") << unsignedSkill.dump();
    EXPECT_NE(unsignedSkill.value("error", "").find("experimental"), std::string::npos) << unsignedSkill.dump();
    EXPECT_NE(unsignedSkill.value("error", "").find("only the user can allow"), std::string::npos);
    EXPECT_EQ(unsignedSkill.value("error", "").find("--allow-experimental"), std::string::npos)
        << "the model is not handed a command line flag: " << unsignedSkill.dump();
    EXPECT_FALSE(fs::exists(home.path / "skills" / "plain"));

    for (const char* name : {"swapped", "signed-demo"}) {
        const json bad = reg.executeTool("install_skill", {{"name", name}});
        EXPECT_EQ(bad.value("status", ""), "error") << bad.dump();
        EXPECT_EQ(bad.value("error_type", ""), "SkillVerificationError") << bad.dump();
        EXPECT_NE(bad.value("error", "").find("failed verification"), std::string::npos) << bad.dump();
        EXPECT_NE(bad.value("error", "").find("must not be obtained any other way"), std::string::npos);
        EXPECT_FALSE(fs::exists(home.path / "skills" / name));
        EXPECT_TRUE(lib.failedVerification(name));
    }
    // Refused for the rest of the session, without going back to the hub.
    hub.stop();
    const json later = reg.executeTool("install_skill", {{"name", "swapped"}});
    EXPECT_EQ(later.value("error_type", ""), "SkillVerificationError") << later.dump();

    for (const char* name : {"../x", "Plain", "a b", "-x", "", "x--y"}) {
        for (const char* tool : {"install_skill", "remove_skill"}) {
            const json bad = reg.executeTool(tool, {{"name", name}});
            EXPECT_EQ(bad.value("status", ""), "error") << tool << " " << name;
            EXPECT_NE(bad.value("error", "").find("is not a skill name"), std::string::npos) << bad.dump();
        }
    }
}

TEST(SkillHubToolsTest, ASkillFromAnotherRootIsNotDeleted) {
    Home home;
    const fs::path bundled = home.path / "bundled" / "house-style";
    fs::create_directories(bundled);
    std::ofstream(bundled / "SKILL.md") << "---\nname: house-style\ndescription: Writing rules\n---\n\nWrite plainly.\n";
    SkillLibrary lib({SkillRoot{"agent-bundled", (home.path / "bundled").u8string()},
                      SkillRoot{"user", (home.path / "skills").u8string()}});
    ToolRegistry reg;
    lib.registerHubTools(reg);
    allowAll(reg);
    const json r = reg.executeTool("remove_skill", {{"name", "house-style"}});
    EXPECT_EQ(r.value("status", ""), "error") << r.dump();
    EXPECT_NE(r.value("error", "").find("agent-bundled"), std::string::npos) << r.dump();
    EXPECT_TRUE(fs::is_regular_file(bundled / "SKILL.md"));
}

TEST(SkillHubToolsTest, ASkillInTheUsersFolderIsRemovedAndLeavesThePrompt) {
    Home home;
    const fs::path mine = home.path / "skills" / "meeting-notes";
    fs::create_directories(mine / "refs");
    std::ofstream(mine / "SKILL.md") << "---\nname: meeting-notes\ndescription: Turn a transcript into notes\nversion: 0.3.0\n---\n\nList decisions first.\n";
    std::ofstream(mine / "refs" / "template.md") << "# Notes\n";
    SkillLibrary lib({SkillRoot{"user", (home.path / "skills").u8string()}});
    ASSERT_TRUE(lib.loadSkill("meeting-notes"));
    int changed = 0;
    ToolRegistry reg;
    lib.registerHubTools(reg, [&changed] { ++changed; });

    // Asked first, and a no leaves it where it is.
    reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::DENY; });
    reg.executeTool("remove_skill", {{"name", "meeting-notes"}});
    EXPECT_TRUE(fs::is_regular_file(mine / "SKILL.md"));
    EXPECT_TRUE(lib.isLoaded("meeting-notes"));
    EXPECT_EQ(changed, 0);

    allowAll(reg);
    const json r = reg.executeTool("remove_skill", {{"name", " meeting-notes "}});
    ASSERT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(r.value("version", ""), "0.3.0");
    EXPECT_EQ(r.value("unloaded_from_session", false), true);
    EXPECT_FALSE(fs::exists(mine));
    EXPECT_FALSE(lib.isLoaded("meeting-notes"));
    EXPECT_EQ(lib.skills().count("meeting-notes"), 0u);
    EXPECT_EQ(changed, 1);
}
