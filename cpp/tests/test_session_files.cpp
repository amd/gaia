// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <filesystem>
#include <fstream>
#include <random>
#include <string>

#include "../agents/gaiacpp/session_files.h"
#include "support/unique_temp.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

struct Home {
    fs::path path;
    Home() {
        std::mt19937_64 rng(std::random_device{}());
        path = fs::temp_directory_path() / testsupport::perProcess("gaia-sessions-" + std::to_string(rng()));
        fs::create_directories(path);
    }
    ~Home() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
    std::string history(const std::string& id = "0a1b2c3d4e5f") const { return (path / (id + ".sqlite3")).u8string(); }
    json meta(const std::string& id = "0a1b2c3d4e5f") const {
        std::ifstream in(path / (id + ".json"));
        return json::parse(in);
    }
    std::vector<json> transcript(const std::string& id = "0a1b2c3d4e5f") const {
        std::vector<json> lines;
        std::ifstream in(path / (id + ".jsonl"));
        std::string line;
        while (std::getline(in, line)) {
            if (!line.empty()) lines.push_back(json::parse(line));
        }
        return lines;
    }
};

// The fields and words the terminal UI reads, from the fixture both programs are held to.
json wire() {
    std::ifstream in(std::string(GAIA_REPO_FIXTURES_DIR) + "/stdio/gaia_stdio_wire.json");
    return json::parse(in)["session_index"];
}

}  // namespace

TEST(SessionTitle, IsTheFirstLineWithTextCutToEightyCharacters) {
    EXPECT_EQ(sessionTitle("\n\n   Fix   the  login\tbug  \nand more"), "Fix the login bug");
    EXPECT_EQ(sessionTitle(""), "");
    EXPECT_EQ(sessionTitle(" \n\t\n"), "");
    const std::string longLine(200, 'x');
    const std::string cut = sessionTitle(longLine);
    EXPECT_EQ(cut, std::string(79, 'x') + "\xE2\x80\xA6");
    std::string accents;
    for (int i = 0; i < 100; ++i) accents += "\xC3\xA9";
    const std::string title = sessionTitle(accents);
    EXPECT_EQ(title.size(), 79u * 2 + 3) << "cut between characters, never inside one";
    EXPECT_EQ(sessionTitle(std::string(80, 'y')), std::string(80, 'y'));
}

TEST(SessionIndex, WritesTheFieldsAndStatusesTheHostReads) {
    Home home;
    SessionIndex index(home.history(), "chat");
    EXPECT_FALSE(fs::exists(home.path / "0a1b2c3d4e5f.json")) << "nothing is listed before the first turn";

    index.turnStarted("What changed in the release?\nDetails follow.");
    json meta = home.meta();
    const json contract = wire();
    for (const auto& field : contract["meta_fields"]) {
        EXPECT_TRUE(meta.contains(field.get<std::string>())) << field;
    }
    EXPECT_EQ(meta.size(), contract["meta_fields"].size()) << "a field the host doesn't know: " << meta.dump();
    EXPECT_EQ(meta["version"], contract["version"]);
    EXPECT_EQ(meta["id"], "0a1b2c3d4e5f");
    EXPECT_EQ(meta["title"], "What changed in the release?");
    EXPECT_EQ(meta["kind"], "chat");
    EXPECT_EQ(meta["status"], "running");
    EXPECT_GT(meta["pid"].get<long>(), 0);

    index.observe({{"type", "needs_confirmation"}});
    EXPECT_EQ(home.meta()["status"], "waiting");
    index.observe({{"type", "tool_call"}});
    EXPECT_EQ(home.meta()["status"], "running") << "answered: the turn is moving again";
    index.observe({{"type", "final"}, {"answer", "Three fixes."}});
    meta = home.meta();
    EXPECT_EQ(meta["status"], "done");
    EXPECT_EQ(meta["turns"], 1);
    for (const auto& status : {"running", "waiting", "done", "failed"}) {
        bool known = false;
        for (const auto& s : contract["statuses"]) known = known || s == status;
        EXPECT_TRUE(known) << status;
    }

    index.turnStarted("And the second question?");
    index.observe({{"type", "error"}, {"detail", "The model server did not answer"}});
    EXPECT_EQ(home.meta()["status"], "failed");
    EXPECT_EQ(home.meta()["title"], "What changed in the release?") << "the title is the first question's";

    const auto lines = home.transcript();
    ASSERT_EQ(lines.size(), 2u);
    EXPECT_EQ(lines[0], (json{{"user", "What changed in the release?\nDetails follow."}, {"answer", "Three fixes."}}));
    EXPECT_EQ(lines[1], (json{{"user", "And the second question?"}, {"error", "The model server did not answer"}}));
    // An event outside a turn (a status at startup, a command's answer) is not a turn.
    index.observe({{"type", "final"}, {"answer", "conversation_cleared"}});
    EXPECT_EQ(home.transcript().size(), 2u);
}

TEST(SessionIndex, ASessionIsOpenInOneWindowAtATime) {
    Home home;
    auto first = std::make_unique<SessionIndex>(home.history(), "chat");
    first->turnStarted("hello");
    first->observe({{"type", "final"}, {"answer", "hi"}});
    EXPECT_THROW(SessionIndex(home.history(), "chat"), SessionOpenElsewhere);

    first.reset();  // the window closed
    EXPECT_EQ(home.meta()["pid"], 0);
    SessionIndex again(home.history(), "chat");
    const json meta = again.meta();
    EXPECT_EQ(meta["title"], "hello") << "reopened, not started over";
    EXPECT_EQ(meta["turns"], 1);
    EXPECT_EQ(meta["status"], "done");
}

TEST(SessionIndex, ASessionThatEndedMidTurnIsMarkedFailedWhenReopened) {
    Home home;
    {
        SessionIndex index(home.history(), "chat");
        index.turnStarted("a long job");
    }
    SessionIndex again(home.history(), "chat");
    EXPECT_EQ(again.meta()["status"], "failed");
}

TEST(SessionIndex, ClearingEmptiesTheListingAndABadNameIsRefused) {
    Home home;
    SessionIndex index(home.history(), "chat");
    index.turnStarted("first");
    index.observe({{"type", "final"}, {"answer", "one"}});
    index.cleared();
    EXPECT_TRUE(home.transcript().empty());
    EXPECT_EQ(home.meta()["turns"], 0);
    EXPECT_EQ(home.meta()["title"], "");

    EXPECT_THROW(SessionIndex((home.path / "my-notes.sqlite3").u8string(), "chat"), std::invalid_argument);
    EXPECT_THROW(SessionIndex(home.history("aaaaaaaa11"), "Chat!"), std::invalid_argument);
}

TEST(SessionHistoryFile, ATurnWithToolCallsComesBackAsItWasSaved) {
    Home home;
    Message user;
    user.role = MessageRole::USER;
    user.content = "read notes.txt";
    Message call;
    call.role = MessageRole::ASSISTANT;
    call.reasoning = "thinking that is not part of the conversation";
    call.toolCalls.push_back(ToolCall{"c1", "file_read", R"({"path":"notes.txt"})"});
    Message result;
    result.role = MessageRole::TOOL;
    result.name = "file_read";
    result.toolCallId = "c1";
    result.content = R"({"content":"hello"})";
    Message answer;
    answer.role = MessageRole::ASSISTANT;
    answer.content = "It says hello.";
    {
        SessionHistoryFile file(home.history());
        file.record({user, call, result, answer});
        file.record({});  // nothing to save
    }
    SessionHistoryFile file(home.history());
    const std::vector<Message> back = file.load();
    ASSERT_EQ(back.size(), 4u);
    EXPECT_EQ(back[0].content, "read notes.txt");
    ASSERT_EQ(back[1].toolCalls.size(), 1u);
    EXPECT_EQ(back[1].toolCalls[0].id, "c1");
    EXPECT_EQ(back[1].toolCalls[0].name, "file_read");
    EXPECT_FALSE(back[1].reasoning.has_value()) << "reasoning is a turn's working memory";
    EXPECT_EQ(back[2].role, MessageRole::TOOL);
    EXPECT_EQ(back[2].toolCallId.value_or(""), "c1");
    EXPECT_EQ(back[3].content, "It says hello.");

    file.clear();
    EXPECT_TRUE(file.load().empty());
}

// The Python agent writes the same table; a session it saved reopens here.
TEST(SessionHistoryFile, ReadsATurnThePythonAgentSaved) {
    Home home;
    {
        Database db(home.history());
        db.execute("CREATE TABLE turns (id INTEGER PRIMARY KEY, messages TEXT NOT NULL, owner TEXT)");
        db.prepare("INSERT INTO turns(messages) VALUES (?)")
            .bindAll(std::string(R"([{"role":"system","content":"prompt"},{"role":"user","content":"hi"},)"
                                 R"({"role":"assistant","content":"hello","tool_calls":[]}])"))
            .execute();
        // A turn another process is still running is not this session's yet.
        db.prepare("INSERT INTO turns(messages, owner) VALUES (?, ?)")
            .bindAll(std::string(R"([{"role":"user","content":"still running"}])"), std::string("pid:1"))
            .execute();
    }
    SessionHistoryFile file(home.history());
    const std::vector<Message> back = file.load();
    ASSERT_EQ(back.size(), 2u) << "the system prompt is rebuilt, never replayed";
    EXPECT_EQ(back[0].content, "hi");
    EXPECT_EQ(back[1].content, "hello");
}

// A long session reopened on a small window keeps its newest turns; the agent fits history only
// after a turn has run, so without this the first request would not fit.
TEST(SessionResume, OnlyTheNewestTurnsThatFitAreReplayed) {
    std::vector<Message> saved;
    for (int i = 0; i < 20; ++i) {
        Message q, a;
        q.role = MessageRole::USER;
        q.content = "question " + std::to_string(i);
        a.role = MessageRole::ASSISTANT;
        a.content = std::string(3000, 'x');
        saved.push_back(q);
        saved.push_back(a);
    }
    const std::size_t dropped = dropOldestTurnsToFit(saved, 4000);  // about 12,000 bytes
    EXPECT_GT(dropped, 10u);
    ASSERT_FALSE(saved.empty());
    EXPECT_EQ(saved.front().role, MessageRole::USER) << "a turn is never cut in half";
    EXPECT_EQ(saved[saved.size() - 2].content, "question 19") << "the newest turn stays";
    EXPECT_EQ(saved.size(), (20 - dropped) * 2);

    std::vector<Message> small = {saved[saved.size() - 2], saved.back()};
    EXPECT_EQ(dropOldestTurnsToFit(small, 10), 0u) << "the only turn stays however long it is";
    std::vector<Message> none;
    EXPECT_EQ(dropOldestTurnsToFit(none, 10), 0u);
}
