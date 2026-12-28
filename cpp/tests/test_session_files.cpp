// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// A stdio session on disk: the transcript the model replays and the listing a host reads.
// Both are the Python agent's formats, so the rows and files here are written as it writes them.

#include <gtest/gtest.h>

#include <chrono>
#include <filesystem>
#include <fstream>
#include <sstream>

#include <gaia/database.h>

#include "../agents/gaiacpp/session_files.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

class SessionFilesTest : public ::testing::Test {
protected:
    void SetUp() override {
        dir_ = fs::temp_directory_path() /
               ("gaia-session-files-" + std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()));
        fs::create_directories(dir_);
    }
    void TearDown() override {
        std::error_code ec;
        fs::remove_all(dir_, ec);
    }
    std::string history(const std::string& id = "0123456789abcdef") const {
        return (dir_ / (id + ".sqlite3")).u8string();
    }
    static std::string read(const fs::path& p) {
        std::ifstream in(p, std::ios::binary);
        std::stringstream s;
        s << in.rdbuf();
        return s.str();
    }
    static Message say(MessageRole role, const std::string& text) {
        Message m;
        m.role = role;
        m.content = text;
        return m;
    }
    fs::path dir_;
};

// ---- the transcript ----

TEST_F(SessionFilesTest, ARecordedTurnComesBackWhenTheSessionReopens) {
    {
        SessionTranscript t(history());
        EXPECT_TRUE(t.turns().empty());
        Message call = say(MessageRole::ASSISTANT, "");
        ToolCall tc;
        tc.id = "call_1";
        tc.name = "file_read";
        tc.arguments = R"({"path":"notes.txt"})";
        call.toolCalls.push_back(tc);
        Message result = say(MessageRole::TOOL, "the note");
        result.name = "file_read";
        result.toolCallId = "call_1";
        t.record({say(MessageRole::USER, "read my note \xE2\x9C\x93"), call, result, say(MessageRole::ASSISTANT, "It says: the note")});
        t.record({say(MessageRole::USER, "thanks"), say(MessageRole::ASSISTANT, "Any time.")});
    }
    SessionTranscript again(history());
    const auto turns = again.turns();
    ASSERT_EQ(turns.size(), 2u);
    ASSERT_EQ(turns[0].size(), 4u);
    EXPECT_EQ(turns[0][0].content, "read my note \xE2\x9C\x93");
    ASSERT_EQ(turns[0][1].toolCalls.size(), 1u);
    EXPECT_EQ(turns[0][1].toolCalls[0].name, "file_read");
    EXPECT_EQ(turns[0][1].toolCalls[0].id, "call_1");
    EXPECT_EQ(turns[0][2].role, MessageRole::TOOL);
    EXPECT_EQ(turns[0][2].toolCallId.value_or(""), "call_1");
    EXPECT_EQ(turns[0][2].name.value_or(""), "file_read");
    EXPECT_EQ(turns[1][1].content, "Any time.");
}

TEST_F(SessionFilesTest, ATranscriptThePythonAgentWroteIsRead) {
    {
        // The table as an older Python agent made it, before turns had an owner.
        Database::Options o;
        o.walMode = false;
        Database db(history(), o);
        db.execute("CREATE TABLE turns (id INTEGER PRIMARY KEY, messages TEXT NOT NULL)");
        db.prepare("INSERT INTO turns(messages) VALUES (?)")
            .bindAll(R"([{"role":"user","content":"What is in the file?"},)"
                     R"({"role":"assistant","content":null,"tool_calls":[{"id":"c9","type":"function","function":{"name":"read_file","arguments":"{\"path\": \"a.txt\"}"}}]},)"
                     R"({"role":"tool","tool_call_id":"c9","name":"read_file","content":"alpha"},)"
                     R"({"role":"assistant","content":"It holds alpha."}])")
            .execute();
        db.prepare("INSERT INTO turns(messages) VALUES (?)")
            .bindAll(R"([{"role":"user","content":[{"type":"text","text":"and this picture?"},{"type":"image_url","image_url":{"url":"data:image/png;base64,AAAA"}}]},)"
                     R"({"role":"assistant","content":"A cat."}])")
            .execute();
    }
    SessionTranscript t(history());
    const auto turns = t.turns();
    ASSERT_EQ(turns.size(), 2u);
    EXPECT_EQ(turns[0][1].toolCalls.at(0).name, "read_file");
    EXPECT_EQ(turns[0][2].content, "alpha");
    EXPECT_EQ(turns[1][0].content, "and this picture?") << "the text of a message with a picture is kept";
    // The owner column was added, as the Python agent adds it.
    t.begin({say(MessageRole::USER, "next")});
    t.record({say(MessageRole::USER, "next"), say(MessageRole::ASSISTANT, "ok")});
    EXPECT_EQ(SessionTranscript(history()).turns().size(), 3u);
}

TEST_F(SessionFilesTest, AQuestionSurvivesAProcessThatEndedMidTurn) {
    {
        SessionTranscript t(history());
        t.record({say(MessageRole::USER, "one"), say(MessageRole::ASSISTANT, "1")});
        t.begin({say(MessageRole::USER, "two, never answered")});
        EXPECT_EQ(t.turns().size(), 1u) << "the turn now running is not replayed to the model";
    }
    {
        // Left by a process that is gone: a pid nobody has.
        Database::Options o;
        o.walMode = false;
        Database db(history(), o);
        db.execute("UPDATE turns SET owner = '999999999:1.0:other' WHERE owner IS NOT NULL");
    }
    SessionTranscript t(history());
    const auto turns = t.turns();
    ASSERT_EQ(turns.size(), 2u);
    EXPECT_EQ(turns[1][0].content, "two, never answered");
}

TEST_F(SessionFilesTest, ATurnStillRunningInAnotherLiveProcessIsLeftOut) {
    SessionTranscript mine(history());
    mine.record({say(MessageRole::USER, "one"), say(MessageRole::ASSISTANT, "1")});
    SessionTranscript other(history());
    other.begin({say(MessageRole::USER, "theirs, still running")});
    // Same process here, so the pid is alive: only the handle that began it differs.
    {
        Database::Options o;
        o.walMode = false;
        Database db(history(), o);
#ifdef _WIN32
        const std::string alive = "4";  // the System process
#else
        const std::string alive = "1";
#endif
        db.execute("UPDATE turns SET owner = '" + alive + ":1.0:other' WHERE owner IS NOT NULL");
    }
    EXPECT_EQ(mine.turns().size(), 1u);
}

TEST_F(SessionFilesTest, DiscardDropsTheQuestionAndClearErasesEverything) {
    SessionTranscript t(history());
    t.record({say(MessageRole::USER, "one"), say(MessageRole::ASSISTANT, "1")});
    t.begin({say(MessageRole::USER, "two")});
    t.discardPending();
    EXPECT_EQ(SessionTranscript(history()).turns().size(), 1u);
    t.begin({say(MessageRole::USER, "three")});
    t.clear();
    // A record after a clear is a new row, not an update of one that is gone.
    t.record({say(MessageRole::USER, "three"), say(MessageRole::ASSISTANT, "3")});
    const auto turns = SessionTranscript(history()).turns();
    ASSERT_EQ(turns.size(), 1u);
    EXPECT_EQ(turns[0][0].content, "three");
}

TEST_F(SessionFilesTest, ARowThatIsNotATurnIsAnErrorThatNamesTheFile) {
    {
        SessionTranscript t(history());
        t.record({say(MessageRole::USER, "one")});
    }
    {
        Database::Options o;
        o.walMode = false;
        Database db(history(), o);
        db.execute("INSERT INTO turns(messages) VALUES ('{not json')");
    }
    SessionTranscript t(history());
    try {
        t.turns();
        FAIL() << "a damaged row was skipped";
    } catch (const std::runtime_error& e) {
        const std::string what = e.what();
        EXPECT_NE(what.find("cannot reopen this session"), std::string::npos) << what;
        EXPECT_NE(what.find("0123456789abcdef.sqlite3"), std::string::npos) << what;
    }
    {
        Database::Options o;
        o.walMode = false;
        Database db(history(), o);
        db.execute("UPDATE turns SET messages = '[{\"role\":\"narrator\",\"content\":\"x\"}]' WHERE id = 2");
    }
    EXPECT_THROW(SessionTranscript(history()).turns(), std::runtime_error);
}

TEST_F(SessionFilesTest, TheTranscriptIsOneFileWithNoJournalLeftBeside) {
    {
        SessionTranscript t(history());
        t.record({say(MessageRole::USER, "one"), say(MessageRole::ASSISTANT, "1")});
    }
    EXPECT_TRUE(fs::exists(history()));
    EXPECT_FALSE(fs::exists(history() + "-wal"));
    EXPECT_FALSE(fs::exists(history() + "-shm"));
}

// ---- the listing ----

TEST_F(SessionFilesTest, TheListingFollowsATurnFromStartToItsAnswer) {
    SessionIndex index(history(), "chat");
    const fs::path meta = dir_ / "0123456789abcdef.json";
    const fs::path lines = dir_ / "0123456789abcdef.jsonl";
    EXPECT_FALSE(fs::exists(meta)) << "nothing is written for a session with no turns";

    index.observe({{"type", "status"}, {"message", "the model ping, before any question"}});
    EXPECT_FALSE(fs::exists(meta));

    index.turnStarted("\n   Sort   my\tdownloads \nby type");
    json saved = json::parse(read(meta));
    EXPECT_EQ(saved["version"], 1);
    EXPECT_EQ(saved["id"], "0123456789abcdef");
    EXPECT_EQ(saved["title"], "Sort my downloads");
    EXPECT_EQ(saved["kind"], "chat");
    EXPECT_EQ(saved["status"], "running");
    EXPECT_EQ(saved["turns"], 0);
    EXPECT_GT(saved["pid"].get<long long>(), 0);
    EXPECT_GT(saved["created_at"].get<double>(), 1.0e9);

    index.observe({{"type", "needs_confirmation"}, {"action", "file_write"}});
    EXPECT_EQ(json::parse(read(meta))["status"], "waiting");
    index.observe({{"type", "tool_result"}, {"tool", "file_write"}});
    EXPECT_EQ(json::parse(read(meta))["status"], "running") << "answered: the turn moves again";

    index.observe({{"type", "final"}, {"answer", "Sorted \xE2\x9C\x93"}});
    saved = json::parse(read(meta));
    EXPECT_EQ(saved["status"], "done");
    EXPECT_EQ(saved["turns"], 1);
    EXPECT_EQ(json::parse(read(lines)), (json{{"user", "\n   Sort   my\tdownloads \nby type"}, {"answer", "Sorted \xE2\x9C\x93"}}));

    index.observe({{"type", "final"}, {"answer", "a warm-up's, with no question"}});
    EXPECT_EQ(json::parse(read(meta))["turns"], 1) << "only a real question's end is a turn";

    index.turnStarted("and again");
    index.observe({{"type", "error"}, {"detail", "the model server went away"}});
    saved = json::parse(read(meta));
    EXPECT_EQ(saved["status"], "failed");
    EXPECT_EQ(saved["turns"], 2);
    EXPECT_EQ(saved["title"], "Sort my downloads") << "the first question names the session";
    std::istringstream both(read(lines));
    std::string first, second;
    std::getline(both, first);
    std::getline(both, second);
    EXPECT_EQ(json::parse(second), (json{{"user", "and again"}, {"error", "the model server went away"}}));
}

TEST_F(SessionFilesTest, ALongTitleIsCutToEightyCharactersOnACharacterBoundary) {
    EXPECT_EQ(SessionIndex::titleFrom(""), "");
    EXPECT_EQ(SessionIndex::titleFrom(" \n\t\n"), "");
    EXPECT_EQ(SessionIndex::titleFrom(std::string(80, 'a')), std::string(80, 'a'));
    EXPECT_EQ(SessionIndex::titleFrom(std::string(81, 'a')), std::string(79, 'a') + "\xE2\x80\xA6");
    std::string accents;
    for (int i = 0; i < 100; ++i) accents += "\xC3\xA9";
    std::string cut;
    for (int i = 0; i < 79; ++i) cut += "\xC3\xA9";
    EXPECT_EQ(SessionIndex::titleFrom(accents), cut + "\xE2\x80\xA6");
}

TEST_F(SessionFilesTest, ReopeningKeepsTheTitleAndASessionOpenElsewhereIsRefused) {
    {
        SessionIndex index(history(), "chat");
        index.turnStarted("first question");
        index.observe({{"type", "final"}, {"answer", "first answer"}});
        try {
            SessionIndex second(history(), "chat");
            FAIL() << "the same session opened twice";
        } catch (const SessionOpenElsewhere& e) {
            EXPECT_NE(std::string(e.what()).find("open in another GAIA window"), std::string::npos) << e.what();
        }
        index.turnStarted("second question, never finished");
        // No closed(): the process ended mid-turn.
    }
    const double firstMade = json::parse(read(dir_ / "0123456789abcdef.json"))["created_at"].get<double>();
    SessionIndex again(history(), "eval");
    const json saved = again.meta();
    EXPECT_EQ(saved["title"], "first question");
    EXPECT_EQ(saved["kind"], "chat") << "a session keeps the kind it was made with";
    EXPECT_EQ(saved["turns"], 1);
    EXPECT_EQ(saved["created_at"].get<double>(), firstMade);
    EXPECT_EQ(saved["status"], "failed") << "a turn still marked running ended with its process";
}

TEST_F(SessionFilesTest, ClosingClearsThePidAndLetsTheSessionOpenAgain) {
    {
        SessionIndex index(history(), "chat");
        index.turnStarted("q");
        index.observe({{"type", "final"}, {"answer", "a"}});
        index.closed();
        EXPECT_EQ(json::parse(read(dir_ / "0123456789abcdef.json"))["pid"], 0);
        // Let go before the object is gone.
        SessionIndex second(history(), "chat");
        EXPECT_EQ(second.meta()["status"], "done");
    }
    // A session nobody asked anything leaves no listing behind.
    {
        SessionIndex empty(history("aaaaaaaaaaaaaaaa"), "chat");
        empty.closed();
    }
    EXPECT_FALSE(fs::exists(dir_ / "aaaaaaaaaaaaaaaa.json"));
}

TEST_F(SessionFilesTest, ClearEmptiesTheListing) {
    SessionIndex index(history(), "chat");
    index.turnStarted("q");
    index.observe({{"type", "final"}, {"answer", "a"}});
    index.cleared();
    const json saved = json::parse(read(dir_ / "0123456789abcdef.json"));
    EXPECT_EQ(saved["title"], "");
    EXPECT_EQ(saved["turns"], 0);
    EXPECT_EQ(saved["status"], "done");
    EXPECT_EQ(read(dir_ / "0123456789abcdef.jsonl"), "");
    index.turnStarted("a new start");
    EXPECT_EQ(index.meta()["title"], "a new start");
}

TEST_F(SessionFilesTest, ABadNameKindOrListingIsRefusedWithTheReason) {
    EXPECT_THROW(SessionIndex((dir_ / "my-session.sqlite3").u8string(), "chat"), std::invalid_argument);
    EXPECT_THROW(SessionIndex((dir_ / "0123456789abcdef.db").u8string(), "chat"), std::invalid_argument);
    EXPECT_THROW(SessionIndex(history(), "Chat"), std::invalid_argument);
    EXPECT_THROW(SessionIndex(history(), ""), std::invalid_argument);
    EXPECT_THROW(SessionIndex(history(), "../x"), std::invalid_argument);
    EXPECT_NO_THROW(SessionIndex::checkKind("scheduled"));

    std::ofstream(dir_ / "0123456789abcdef.json") << "{half a file";
    try {
        SessionIndex index(history(), "chat");
        FAIL() << "an unreadable listing was replaced without a word";
    } catch (const SessionOpenElsewhere&) {
        FAIL() << "not a held session";
    } catch (const std::runtime_error& e) {
        const std::string what = e.what();
        EXPECT_NE(what.find("is unreadable"), std::string::npos) << what;
        EXPECT_NE(what.find("the transcript itself is untouched"), std::string::npos) << what;
    }
    // The failed open let the lock go.
    fs::remove(dir_ / "0123456789abcdef.json");
    EXPECT_NO_THROW(SessionIndex(history(), "chat"));
}

}  // namespace
