// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include "support/env.h"
#include <gaia/memory_store.h>
#include <gaia/tool_registry.h>

#include <ctime>
#include <filesystem>
#include <random>
#include <stdexcept>

using namespace gaia;
namespace fs = std::filesystem;

TEST(MemoryStoreTest, RememberRecallUpdateForget) {
    MemoryStore m(":memory:");
    const std::string id = m.remember("The staging gateway runs on port 8080 with basic HTTP auth");
    m.remember("Prefers answers as short bullet lists", "preference");
    EXPECT_EQ(m.count(), 2u);

    auto hits = m.recall("which port is the gateway on");
    ASSERT_FALSE(hits.empty());
    EXPECT_EQ(hits[0].id, id);

    EXPECT_TRUE(m.update(id, "The staging gateway moved to port 9090"));
    hits = m.recall("gateway");
    ASSERT_FALSE(hits.empty());
    EXPECT_NE(hits[0].content.find("9090"), std::string::npos);
    EXPECT_TRUE(m.recall("8080").empty()) << "the search index follows updates";

    EXPECT_TRUE(m.forget(id));
    EXPECT_FALSE(m.forget(id));
    EXPECT_TRUE(m.recall("gateway").empty());
}

TEST(MemoryStoreTest, DuplicateIsOneMemory) {
    MemoryStore m(":memory:");
    const auto a = m.remember("Uses metric units");
    const auto b = m.remember("Uses metric units");
    EXPECT_EQ(a, b);
    EXPECT_EQ(m.count(), 1u);
}

TEST(MemoryStoreTest, RefusesCredentialsAndBadInput) {
    MemoryStore m(":memory:");
    EXPECT_THROW(m.remember("my api key: sk-abcdefghijklmnopqrstu"), std::invalid_argument);
    EXPECT_THROW(m.remember("password = hunter2hunter2"), std::invalid_argument);
    EXPECT_THROW(m.remember("my bank password is swordfish"), std::invalid_argument);
    EXPECT_THROW(m.remember("PIN for the garage: 4471"), std::invalid_argument);
    EXPECT_THROW(m.remember("Visa 4111 1111 1111 1111 expires in May"), std::invalid_argument);
    EXPECT_THROW(m.remember("SSN 078-05-1120"), std::invalid_argument);
    const std::string id = m.remember("Prefers tea");
    EXPECT_THROW(m.update(id, "the cvv is 123"), std::invalid_argument);
    EXPECT_NO_THROW(m.remember("Read up to page 4471 of the manual"));
    EXPECT_THROW(m.remember("  "), std::invalid_argument);
    EXPECT_THROW(m.remember("x", "gossip"), std::invalid_argument);
    EXPECT_NO_THROW(m.remember("The API key is in the team password manager"));
}

TEST(MemoryStoreTest, AHugeTokenShapedFactIsRefusedWithoutCrashing) {
    MemoryStore m(":memory:");
    EXPECT_THROW(m.remember("sk-" + std::string(200000, 'a')), std::invalid_argument);
    EXPECT_THROW(m.remember(std::string(10000, 'x') + " sk-abcdefghijklmnopqrstu"), std::invalid_argument)
        << "a key past the first window is still found";
}

TEST(MemoryStoreTest, ARefusedSecretIsStillInThisChat) {
    MemoryStore m(":memory:");
    ToolRegistry reg;
    m.registerTools(reg);
    reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    const json out = reg.executeTool("remember", json{{"fact", "The vault password is cobalt-heron-417"}});
    EXPECT_EQ(out["status"], "error");
    const std::string why = out.value("error", "");
    EXPECT_NE(why.find("a new chat won't know it"), std::string::npos) << why;
    EXPECT_NE(why.find("still in this chat"), std::string::npos) << why;
    EXPECT_EQ(m.count(), 0u);

    const std::string id = m.remember("The vault is in the study");
    try {
        m.update(id, "The vault password is cobalt-heron-417");
        FAIL() << "a credential was stored by update";
    } catch (const std::invalid_argument& e) {
        EXPECT_NE(std::string(e.what()).find("still in this chat"), std::string::npos) << e.what();
    }
}

TEST(MemoryStoreTest, SensitiveEntriesStayOutOfDefaultListings) {
    MemoryStore m(":memory:");
    m.remember("Has a dentist appointment on Friday", "reminder", "", "", true);
    EXPECT_TRUE(m.recall("dentist").empty());
    EXPECT_EQ(m.recall("dentist", "", 10, true).size(), 1u);
}

TEST(MemoryStoreTest, ASearchFindsASensitiveFactButAListingLeavesItOut) {
    MemoryStore m(":memory:");
    ToolRegistry reg;
    m.registerTools(reg);
    reg.executeTool("remember", json{{"fact", "My bike lock code is 4471"}, {"sensitive", true}});
    const json found = reg.executeTool("recall", json{{"query", "bike lock code"}});
    ASSERT_EQ(found["count"], 1);
    EXPECT_NE(found["memories"][0]["content"].get<std::string>().find("4471"), std::string::npos);
    EXPECT_EQ(reg.executeTool("recall", json::object())["count"], 0);
    EXPECT_EQ(reg.executeTool("recall", json{{"query", " ?! "}})["count"], 0) << "no words is a listing";
    EXPECT_EQ(reg.executeTool("recall", json{{"include_sensitive", true}})["count"], 1);
}

TEST(MemoryStoreTest, FactsWithoutPreferencesStillPointAtRecall) {
    MemoryStore m(":memory:");
    m.remember("My bike lock code is 4471", "fact", "", "", true);
    EXPECT_NE(m.promptBlock().find("recall"), std::string::npos);
}

TEST(MemoryStoreTest, PunctuationIsNotFtsSyntax) {
    MemoryStore m(":memory:");
    m.remember("Deploys go out on Tuesdays");
    EXPECT_NO_THROW(m.recall("deploys AND (\"tuesday* OR NEAR"));
}

TEST(MemoryStoreTest, PreferencesReachThePrompt) {
    MemoryStore m(":memory:");
    EXPECT_EQ(m.promptBlock(), "");
    m.remember("Prefers metric units", "preference");
    EXPECT_NE(m.promptBlock().find("Prefers metric units"), std::string::npos);
}

TEST(MemoryStoreTest, PersistsAcrossOpens) {
    std::mt19937_64 rng(std::random_device{}());
    const fs::path db = fs::temp_directory_path() / ("gaia-mem-" + std::to_string(rng()) + ".db");
    {
        MemoryStore m(db.string());
        m.remember("Team standup is at 9:30");
    }
    {
        MemoryStore m(db.string());
        EXPECT_EQ(m.recall("standup").size(), 1u);
    }
    std::error_code ec;
    fs::remove(db, ec);
}

TEST(MemoryStoreTest, AFailedIndexWriteStoresNothing) {
    std::mt19937_64 rng(std::random_device{}());
    const fs::path db = fs::temp_directory_path() / ("gaia-mem-" + std::to_string(rng()) + ".db");
    {
        MemoryStore m(db.string());
        {
            Database raw(db.string());
            raw.execute("DROP TABLE knowledge_fts");
        }
        EXPECT_ANY_THROW(m.remember("Uses metric units"));
        EXPECT_EQ(m.count(), 0u) << "the fact row must roll back with the failed index row";
    }
    std::error_code ec;
    fs::remove(db, ec);
}

TEST(MemoryStoreTest, Tools) {
    MemoryStore m(":memory:");
    ToolRegistry reg;
    m.registerTools(reg);
    reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    json r = reg.executeTool("remember", json{{"fact", "Likes dark mode"}, {"category", "preference"}});
    ASSERT_EQ(r["status"], "success");
    json q = reg.executeTool("recall", json{{"query", "dark mode"}});
    EXPECT_EQ(q["count"], 1);
    json bad = reg.executeTool("remember", json{{"fact", "token: ghp_aaaaaaaaaaaaaaaaaaaaaaaa"}});
    EXPECT_EQ(bad["status"], "error");
    EXPECT_EQ(reg.executeTool("forget", json{{"id", r["id"]}})["status"], "success");
}

// Forgetting asks for no approval, as on the Python agent: with no confirm callback it still deletes.
TEST(MemoryStoreTest, ForgetNeedsNoApproval) {
    MemoryStore m(":memory:");
    ToolRegistry reg;
    m.registerTools(reg);
    const json saved = reg.executeTool("remember", json{{"fact", "Likes oat milk"}});
    ASSERT_EQ(saved["status"], "success");
    EXPECT_EQ(reg.executeTool("forget", json{{"id", saved["id"]}})["status"], "success");
    EXPECT_EQ(m.count(), 0u);
}

// The Memory page lists up to 1000; the model's own recall tool stays at 100.
TEST(MemoryStoreTest, AListingReachesPastAHundredButTheModelsRecallDoesNot) {
    MemoryStore m(":memory:");
    for (int i = 0; i < 150; ++i) m.remember("Project milestone number " + std::to_string(i) + " is done");
    EXPECT_EQ(m.recall("", "", 1000, true).size(), 150u);
    EXPECT_EQ(m.recall("milestone", "", 1000, true).size(), 150u);

    ToolRegistry reg;
    m.registerTools(reg);
    const json q = reg.executeTool("recall", json{{"query", "milestone"}, {"limit", 500}});
    EXPECT_EQ(q["count"], 100) << q.dump().substr(0, 300);
}

namespace {

fs::path freshDir() {
    std::mt19937_64 rng(std::random_device{}());
    const fs::path dir = fs::temp_directory_path() / ("gaia-shared-mem-" + std::to_string(rng()));
    fs::create_directories(dir);
    return dir;
}

}  // namespace

TEST(MemoryStoreTest, DefaultPathTrimsWhitespaceAroundGaiaMemoryDb) {
    testsupport::EnvGuard db("GAIA_MEMORY_DB");
    const fs::path dir = freshDir();
    const fs::path file = dir / "memory.db";
    db.set("  " + file.string() + "  ");
    EXPECT_EQ(fs::path(MemoryStore::defaultPath()), file);
    std::error_code ec;
    fs::remove_all(dir, ec);
}

TEST(MemoryStoreTest, DefaultPathExpandsVariablesInGaiaMemoryDb) {
    testsupport::EnvGuard db("GAIA_MEMORY_DB");
    testsupport::EnvGuard root("GAIA_CPP_9763_MEMORY_DB");
    const fs::path dir = freshDir();
    const fs::path file = dir / "memory.db";
    root.set(file.string());
    db.set("  ${GAIA_CPP_9763_MEMORY_DB}  ");
    EXPECT_EQ(fs::path(MemoryStore::defaultPath()), file);
    std::error_code ec;
    fs::remove_all(dir, ec);
}

TEST(MemoryStoreTest, DefaultPathExpandsTildeInGaiaMemoryDb) {
    testsupport::EnvGuard db("GAIA_MEMORY_DB");
    const std::string userHome = testsupport::homeDir();
    if (userHome.empty()) GTEST_SKIP() << "HOME is not set";
    db.set("  ~/gaia-9763-memory-db/memory.db  ");
    EXPECT_EQ(fs::path(MemoryStore::defaultPath()),
              fs::path(userHome) / "gaia-9763-memory-db" / "memory.db");
}

TEST(MemoryStoreTest, DefaultPathExpandsVariablesInGaiaHome) {
    testsupport::EnvGuard home("GAIA_HOME");
    testsupport::EnvGuard db("GAIA_MEMORY_DB");
    testsupport::EnvGuard root("GAIA_CPP_9763_MEMORY_HOME");
    db.clear();
    const fs::path dir = freshDir();
    root.set(dir.string());
    home.set("  ${GAIA_CPP_9763_MEMORY_HOME}  ");
    EXPECT_EQ(fs::path(MemoryStore::defaultPath()), dir / "memory.db");
    std::error_code ec;
    fs::remove_all(dir, ec);
}

TEST(MemoryStoreTest, DefaultPathExpandsTildeInGaiaHome) {
    testsupport::EnvGuard home("GAIA_HOME");
    testsupport::EnvGuard db("GAIA_MEMORY_DB");
    db.clear();
    const std::string userHome = testsupport::homeDir();
    if (userHome.empty()) GTEST_SKIP() << "HOME is not set";
    home.set("  ~/gaia-9763-memory-home  ");
    EXPECT_EQ(fs::path(MemoryStore::defaultPath()),
              fs::path(userHome) / "gaia-9763-memory-home" / "memory.db");
}

TEST(MemoryStoreTest, DefaultPathIgnoresGaiaConfigDirLikePython) {
    testsupport::EnvGuard home("GAIA_HOME");
    testsupport::EnvGuard db("GAIA_MEMORY_DB");
    testsupport::EnvGuard config("GAIA_CONFIG_DIR");
    home.clear();
    db.clear();
    const std::string userHome = testsupport::homeDir();
    if (userHome.empty()) GTEST_SKIP() << "HOME is not set";
    const fs::path dir = freshDir();
    config.set(dir.string());

    // Python's resolve_memory_db_path() reads GAIA_MEMORY_DB and GAIA_HOME
    // only, so a config-directory override must not move the database.
    EXPECT_EQ(fs::path(MemoryStore::defaultPath()), fs::path(userHome) / ".gaia" / "memory.db");
    std::error_code ec;
    fs::remove_all(dir, ec);
}

TEST(MemoryStoreTest, DefaultPathRejectsBlankGaiaMemoryDb) {
    testsupport::EnvGuard db("GAIA_MEMORY_DB");
    testsupport::EnvGuard home("GAIA_HOME");
    home.clear();
    db.set("   ");
    try {
        (void)MemoryStore::defaultPath();
        FAIL() << "a blank GAIA_MEMORY_DB fell back to the real store";
    } catch (const std::invalid_argument& e) {
        EXPECT_NE(std::string(e.what()).find("GAIA_MEMORY_DB"), std::string::npos) << e.what();
    }
}

TEST(MemoryStoreTest, DefaultPathRejectsBlankGaiaHome) {
    testsupport::EnvGuard home("GAIA_HOME");
    testsupport::EnvGuard db("GAIA_MEMORY_DB");
    db.clear();
    home.set("\t \n");
    try {
        (void)MemoryStore::defaultPath();
        FAIL() << "a blank GAIA_HOME fell back to the real store";
    } catch (const std::invalid_argument& e) {
        EXPECT_NE(std::string(e.what()).find("GAIA_HOME"), std::string::npos) << e.what();
    }
}

// Both agents use one memory: a fact gaiacpp keeps is a row the Python store reads as its own.
TEST(MemoryStoreTest, AFactIsWrittenAsThePythonStoreWritesOne) {
    const fs::path dir = freshDir();
    const fs::path db = dir / "memory.db";
    {
        MemoryStore m(db.string());
        m.remember("Has a vet visit for Biscuit", "reminder", "", "", false, "2026-12-01T09:30");
    }
    Database raw(db.string());
    auto v = raw.prepare("SELECT MAX(version) FROM schema_version");
    ASSERT_TRUE(v.step());
    EXPECT_EQ(v.columnInt(0), 8) << "a new store is stamped with the Python schema version";
    auto s = raw.prepare(
        "SELECT k.id, k.source, k.confidence, k.context, k.due_at, k.created_at FROM knowledge k "
        "JOIN knowledge_fts f ON k.rowid = f.rowid WHERE knowledge_fts MATCH 'vet'");
    ASSERT_TRUE(s.step()) << "the search index is keyed by the row, as the Python store joins it";
    EXPECT_EQ(s.columnText(0).size(), 36u) << "a uuid, as the Python store makes";
    EXPECT_EQ(s.columnText(1), "tool") << "the Memory page says the user asked GAIA to remember it";
    EXPECT_DOUBLE_EQ(s.columnDouble(2), 0.7);
    EXPECT_EQ(s.columnText(3), "global");
    EXPECT_EQ(s.columnText(4).rfind("2026-12-01T09:30:00", 0), 0u) << s.columnText(4);
    EXPECT_TRUE(s.columnText(4).size() == 25u) << "with the local offset: " << s.columnText(4);
    EXPECT_NE(s.columnText(5).find('T'), std::string::npos);
    std::error_code ec;
    fs::remove_all(dir, ec);
}

TEST(MemoryStoreTest, AFactThePythonAgentSavedIsRecalled) {
    const fs::path dir = freshDir();
    const fs::path db = dir / "memory.db";
    { MemoryStore m(db.string()); }
    {
        Database raw(db.string());
        raw.execute(
            "INSERT INTO knowledge (id, category, content, source, context, created_at, updated_at, due_at) VALUES "
            "('py-1', 'fact', 'My cat is named Pickle', 'user', 'global', '2026-11-29T10:00:00-08:00', "
            "'2026-11-29T10:00:00-08:00', NULL)");
        raw.execute(
            "INSERT INTO knowledge_fts (rowid, content, domain, category) "
            "SELECT rowid, content, '', category FROM knowledge WHERE id = 'py-1'");
        raw.execute(
            "INSERT INTO knowledge (id, category, content, source, context, created_at, updated_at, superseded_by) "
            "VALUES ('py-0', 'fact', 'My cat is named Mittens', 'tool', 'global', '2026-11-01T10:00:00-08:00', "
            "'2026-11-01T10:00:00-08:00', 'py-1')");
        raw.execute(
            "INSERT INTO knowledge_fts (rowid, content, domain, category) "
            "SELECT rowid, content, '', category FROM knowledge WHERE id = 'py-0'");
    }
    MemoryStore m(db.string());
    const auto hits = m.recall("cat named");
    ASSERT_EQ(hits.size(), 1u) << "a replaced version is not recalled";
    EXPECT_EQ(hits[0].id, "py-1");
    EXPECT_EQ(hits[0].source, "user");
    EXPECT_TRUE(m.update("py-1", "My cat is named Pickle and she is grey"));
    EXPECT_EQ(m.recall("grey").size(), 1u);
    std::error_code ec;
    fs::remove_all(dir, ec);
}

TEST(MemoryStoreTest, FactsKeptBeforeTheSharedStoreAreCopiedInOnce) {
    const fs::path dir = freshDir();
    {
        Database old((dir / "memory-cpp.db").string());
        old.execute(
            "CREATE TABLE knowledge (id TEXT PRIMARY KEY, category TEXT NOT NULL, content TEXT NOT NULL, "
            "domain TEXT, entity TEXT, sensitive INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, "
            "updated_at TEXT NOT NULL)");
        old.execute(
            "INSERT INTO knowledge VALUES ('m1', 'preference', 'My favorite color is teal', NULL, NULL, 0, "
            "'2026-11-28T10:00:00Z', '2026-11-28T10:00:00Z')");
    }
    {
        MemoryStore m((dir / "memory.db").string());
        const auto hits = m.recall("teal");
        ASSERT_EQ(hits.size(), 1u);
        // Kept with when it was said, in local time with an offset like every new row, so they sort together.
        const std::time_t said = 1795860000;  // 2026-11-28T10:00:00Z
        std::tm local{};
#ifdef _WIN32
        localtime_s(&local, &said);
#else
        localtime_r(&said, &local);
#endif
        char when[32];
        std::strftime(when, sizeof when, "%Y-%m-%dT%H:%M:%S", &local);
        EXPECT_EQ(hits[0].createdAt.rfind(when, 0), 0u) << hits[0].createdAt;
        EXPECT_EQ(hits[0].createdAt.size(), std::string("2026-11-28T02:00:00.000000-08:00").size())
            << hits[0].createdAt;
        EXPECT_EQ(hits[0].updatedAt, hits[0].createdAt);
        EXPECT_TRUE(m.forget(hits[0].id));
    }
    MemoryStore again((dir / "memory.db").string());
    EXPECT_TRUE(again.recall("teal").empty()) << "a fact forgotten after the copy is not copied back";
    std::error_code ec;
    fs::remove_all(dir, ec);
}

TEST(MemoryStoreTest, PastChatsAreSearchedByEveryWordThenAnyWord) {
    MemoryStore m(":memory:");
    m.storeTurn("chat-1", "user", "We planned the hiking trip to Zion for April");
    m.storeTurn("chat-1", "assistant", "Zion in April: book the shuttle early.");
    m.storeTurn("chat-2", "user", "   ");
    auto all = m.searchConversations("Zion April", 0, 10);
    EXPECT_EQ(all.size(), 2u);
    auto any = m.searchConversations("Zion Yosemite", 0, 10);
    EXPECT_EQ(any.size(), 2u) << "no turn has both words, so either word counts";
    EXPECT_EQ(m.searchConversations("", 7, 10).size(), 2u) << "the last week, newest first";
    EXPECT_TRUE(m.searchConversations("Zion", 0, 10, "2999-01-01T00:00:00+00:00").empty());

    ToolRegistry reg;
    m.registerTools(reg);
    const json found = reg.executeTool("search_past_conversations", json{{"query", "hiking trip"}});
    EXPECT_EQ(found["status"], "found") << found.dump();
    EXPECT_EQ(reg.executeTool("search_past_conversations", json::object())["status"], "error");
}

// A date-bounded search must not stop at the newest turns or the top keyword hits.
TEST(MemoryStoreTest, AnOldTurnInTheAskedRangeIsFoundUnderManyNewerOnes) {
    const fs::path dir = freshDir();
    const fs::path db = dir / "memory.db";
    MemoryStore m(db.string());
    {
        Database raw(db.string());
        raw.execute(
            "INSERT INTO conversations (session_id, role, content, context, timestamp) VALUES "
            "('march', 'user', 'We booked the lodge near Zion for the spring trip, with the shuttle pass, the "
            "permits and two dinners at the cafe by the visitor center', 'global', '2026-03-10T09:00:00-08:00')");
    }
    for (int i = 0; i < 1100; ++i) m.storeTurn("recent", "user", "Zion trip " + std::to_string(i));
    const std::string marchEnd = "2026-03-31T23:59:59-07:00";

    const auto byWord = m.searchConversations("Zion trip", 0, 5, "", marchEnd);
    ASSERT_EQ(byWord.size(), 1u) << "the March turn ranks below many newer keyword hits";
    EXPECT_EQ(byWord[0].sessionId, "march");

    const auto listed = m.searchConversations("", 0, 5, "2026-03-01T00:00:00-08:00", marchEnd);
    ASSERT_EQ(listed.size(), 1u) << "more than a thousand newer turns sit in front of it";
    EXPECT_EQ(listed[0].sessionId, "march");

    EXPECT_EQ(m.searchConversations("Zion trip", 7, 5).size(), 5u) << "a recent window still fills the limit";
    std::error_code ec;
    fs::remove_all(dir, ec);
}

TEST(MemoryStoreTest, ASecretInATurnIsMaskedBeforeItIsStored) {
    MemoryStore m(":memory:");
    m.storeTurn("chat-1", "user", "My key is sk-test-1234567890abcdef, keep the trip notes");
    m.storeTurn("chat-1", "assistant", "Saved. The key sk-test-1234567890abcdef stays private.");
    const auto turns = m.searchConversations("", 0, 10);
    ASSERT_EQ(turns.size(), 2u);
    for (const auto& t : turns) {
        EXPECT_EQ(t.content.find("sk-test-1234567890abcdef"), std::string::npos) << t.content;
    }
}

TEST(MemoryStoreTest, ADeletedChatKeepsNoTurns) {
    const fs::path dir = freshDir();
    const fs::path db = dir / "memory.db";
    MemoryStore shared(db.string());
    {
        // The Agent UI records a deleted chat here; a turn finishing after it files nothing.
        Database raw(db.string());
        raw.execute("INSERT INTO deleted_sessions VALUES ('gone', '2026-11-29T10:00:00-08:00')");
    }
    shared.storeTurn("gone", "user", "Plan the Zion trip");
    EXPECT_TRUE(shared.searchConversations("Zion", 0, 10).empty());
    std::error_code ec;
    fs::remove_all(dir, ec);
}

TEST(MemoryStoreTest, ProfileMemoriesReachThePromptButAChatCantChangeThem) {
    const fs::path dir = freshDir();
    const fs::path db = dir / "memory.db";
    { MemoryStore m(db.string()); }
    {
        Database raw(db.string());
        raw.execute(
            "INSERT INTO knowledge (id, category, content, source, created_at, updated_at) VALUES "
            "('p1', 'profile', 'Works as a nurse in Leeds', 'discovery', '2026-11-29T10:00:00-08:00', "
            "'2026-11-29T10:00:00-08:00')");
    }
    MemoryStore m(db.string());
    EXPECT_NE(m.promptBlock().find("Works as a nurse in Leeds"), std::string::npos);
    EXPECT_THROW(m.forget("p1"), std::invalid_argument);
    EXPECT_THROW(m.update("p1", "Works as a pilot"), std::invalid_argument);
    EXPECT_EQ(m.count(), 1u);
    std::error_code ec;
    fs::remove_all(dir, ec);
}

TEST(MemoryStoreTest, DueDatesAreWrittenWithATimeAndAnOffset) {
    EXPECT_EQ(MemoryStore::normalizeDueAt("2026-12-01T09:00:00Z"), "2026-12-01T09:00:00+00:00");
    EXPECT_EQ(MemoryStore::normalizeDueAt("2026-12-01T09:00+0530"), "2026-12-01T09:00:00+05:30");
    EXPECT_EQ(MemoryStore::normalizeDueAt("2026-12-01").rfind("2026-12-01T00:00:00", 0), 0u);
    EXPECT_THROW(MemoryStore::normalizeDueAt("next Tuesday"), std::invalid_argument);
    EXPECT_THROW(MemoryStore::normalizeDueAt("2026-13-01"), std::invalid_argument);
}

TEST(MemoryStoreTest, AStoreTooOldToShareSaysHowToUpdateIt) {
    const fs::path dir = freshDir();
    const fs::path db = dir / "memory.db";
    {
        Database raw(db.string());
        raw.execute("CREATE TABLE schema_version (version INTEGER NOT NULL, migrated_at TEXT NOT NULL)");
        raw.execute("INSERT INTO schema_version VALUES (1, '2025-01-01T00:00:00')");
    }
    try {
        MemoryStore m(db.string());
        FAIL() << "a v1 store was opened";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("gaia memory status"), std::string::npos) << e.what();
    }
    std::error_code ec;
    fs::remove_all(dir, ec);
}
