// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <string>

#include "gaia/conversation_store.h"

using namespace gaia;

namespace {
json searchTool(ConversationStore& store, const json& args) {
    ToolRegistry reg;
    store.registerTools(reg);
    return reg.executeTool("search_past_conversations", args);
}
}  // namespace

TEST(ConversationStore, FindsWhatWasSaidByKeyword) {
    ConversationStore store(":memory:");
    EXPECT_TRUE(store.storeTurn("chat-1", "user", "The staging database lives on host orchid-7."));
    EXPECT_TRUE(store.storeTurn("chat-1", "assistant", "Noted: staging is on orchid-7."));
    EXPECT_TRUE(store.storeTurn("chat-2", "user", "What is the weather like in Oslo?"));

    const auto hits = store.search("staging database host");
    ASSERT_FALSE(hits.empty());
    EXPECT_EQ(hits[0].sessionId, "chat-1");
    EXPECT_EQ(hits[0].role, "user");
    EXPECT_NE(hits[0].content.find("orchid-7"), std::string::npos);
    EXPECT_EQ(hits[0].timestamp.size(), 20u) << hits[0].timestamp;
    EXPECT_EQ(hits[0].timestamp.back(), 'Z');
    EXPECT_EQ(store.count(), 3u);
    EXPECT_EQ(store.count("chat-1"), 1u);
}

TEST(ConversationStore, EveryWordFirstThenAnyWord) {
    ConversationStore store(":memory:");
    store.storeTurn("c", "user", "The deploy runs on Tuesdays.");
    store.storeTurn("c", "user", "Lunch is at noon.");
    // No message holds both words, so the search falls back to either.
    const auto hits = store.search("deploy lunch");
    EXPECT_EQ(hits.size(), 2u);
    EXPECT_TRUE(store.search("zebra").empty());
    EXPECT_TRUE(store.search("  ?!  ").empty()) << "punctuation is not a query";
}

TEST(ConversationStore, PunctuationInAQueryIsNeverSearchSyntax) {
    ConversationStore store(":memory:");
    store.storeTurn("c", "user", "Use the flag --no-web for offline runs.");
    EXPECT_NO_THROW(store.search("\"no-web\" OR (NEAR * :"));
    EXPECT_FALSE(store.search("--no-web").empty());
}

TEST(ConversationStore, EmptyTextAndCredentialsAreNotKept) {
    ConversationStore store(":memory:");
    EXPECT_FALSE(store.storeTurn("c", "user", "   \n"));
    EXPECT_FALSE(store.storeTurn("", "user", "no session to file it under"));
    EXPECT_FALSE(store.storeTurn("c", "user", "my password: hunter2hunter2"));
    EXPECT_EQ(store.count(), 0u);
}

TEST(ConversationStore, ALongMessageIsCutBetweenCharacters) {
    ConversationStore store(":memory:");
    std::string longText;
    for (int i = 0; i < 5000; ++i) longText += "\xC3\xA9";  // 5,000 two-byte characters
    ASSERT_TRUE(store.storeTurn("c", "assistant", longText));
    const auto kept = store.recent(1);
    ASSERT_EQ(kept.size(), 1u);
    EXPECT_EQ(kept[0].content.size(), ConversationStore::kMaxTurnChars * 2);
}

TEST(ConversationStore, ADeletedChatIsGoneAndStaysGone) {
    ConversationStore store(":memory:");
    store.storeTurn("gone", "user", "The door code is on the fridge.");
    store.storeTurn("kept", "user", "The door is blue.");
    EXPECT_EQ(store.deleteSession("gone"), 1u);
    EXPECT_EQ(store.search("door").size(), 1u);
    EXPECT_EQ(store.search("door")[0].sessionId, "kept");
    // A turn of that chat still finishing must not bring it back.
    EXPECT_FALSE(store.storeTurn("gone", "assistant", "The door code is noted."));
    EXPECT_EQ(store.count(), 1u);
    EXPECT_EQ(store.deleteSession("never-existed"), 0u);
}

TEST(ConversationStore, AForgottenFactIsNotHandedBackByASearch) {
    ConversationStore store(":memory:");
    store.storeTurn("c", "user", "My sister Priya lives in Calgary now.");
    store.storeTurn("c", "assistant", "Got it, Priya lives in Calgary.");
    store.storeTurn("c", "user", "Calgary has cold winters.");
    store.storeTurn("c", "user", "Book a table for Friday.");
    EXPECT_EQ(store.forgetMentions("User's sister Priya lives in Calgary"), 2u);
    EXPECT_TRUE(store.search("Priya").empty());
    // One shared word of a longer fact is not a mention.
    EXPECT_EQ(store.search("Calgary").size(), 1u);
    EXPECT_EQ(store.count(), 2u);
    EXPECT_EQ(store.forgetMentions("the and for"), 0u) << "a fact with no words of its own matches nothing";
}

// The words are compared by stem, as the Python agent does, so a re-wording does not slip through.
TEST(ConversationStore, AForgottenFactSaidInOtherWordsIsRemovedToo) {
    ConversationStore store(":memory:");
    store.storeTurn("c", "user", "I prefer a dark theme in every app.");
    store.storeTurn("c", "user", "My office number is 42 on the third floor.");
    store.storeTurn("c", "user", "I write a lot of C++ at work.");
    store.storeTurn("c", "user", "The C compiler is slow today.");
    EXPECT_EQ(store.forgetMentions("User prefers dark themes"), 1u);
    EXPECT_TRUE(store.search("dark theme").empty());
    // A number is a word of the fact however short it is.
    EXPECT_EQ(store.forgetMentions("User's office number is 42"), 1u);
    // C++ is not C.
    EXPECT_EQ(store.forgetMentions("User writes C++ at work"), 1u);
    ASSERT_EQ(store.count(), 1u);
    EXPECT_NE(store.recent(1)[0].content.find("compiler"), std::string::npos);
}

TEST(ConversationStore, EraseAllRemovesEverything) {
    ConversationStore store(":memory:");
    store.storeTurn("a", "user", "one");
    store.storeTurn("b", "user", "two");
    EXPECT_EQ(store.eraseAll(), 2u);
    EXPECT_EQ(store.count(), 0u);
    EXPECT_TRUE(store.search("one").empty());
    EXPECT_TRUE(store.storeTurn("a", "user", "a new start")) << "erasing is not deleting the chats";
}

TEST(ConversationStore, DatesTheModelWritesAreReadAsUtc) {
    EXPECT_EQ(ConversationStore::normalizeBound("2026-11-28", false), "2026-11-28T00:00:00Z");
    EXPECT_EQ(ConversationStore::normalizeBound("2026-11-28", true), "2026-11-28T23:59:59Z");
    EXPECT_EQ(ConversationStore::normalizeBound(" 2026-11-28T18:05", true), "2026-11-28T18:05:59Z");
    EXPECT_EQ(ConversationStore::normalizeBound("2026-11-28 18:05:07+02:00", false), "2026-11-28T16:05:07Z");
    EXPECT_EQ(ConversationStore::normalizeBound("2026-11-28T23:30:00-08:00", false), "2026-11-29T07:30:00Z");
    EXPECT_EQ(ConversationStore::normalizeBound("2026-11-28T18:05:07.250Z", false), "2026-11-28T18:05:07Z");
    EXPECT_EQ(ConversationStore::normalizeBound("last Tuesday", false), "");
    EXPECT_EQ(ConversationStore::normalizeBound("", false), "");
}

TEST(ConversationSearchTool, ReturnsThePythonAgentsFields) {
    ConversationStore store(":memory:");
    store.storeTurn("chat-1", "user", "The release train leaves on Thursday.");
    const json found = searchTool(store, {{"query", "release train"}});
    EXPECT_EQ(found["status"], "found") << found.dump();
    EXPECT_EQ(found["count"], 1);
    for (const char* field : {"id", "session_id", "role", "content", "timestamp"}) {
        EXPECT_TRUE(found["results"][0].contains(field)) << field;
    }

    const json none = searchTool(store, {{"query", "zebra"}});
    EXPECT_EQ(none["status"], "empty");
    EXPECT_EQ(none["past_conversation_turns"], 1);
    EXPECT_NE(none.value("message", "").find("1 messages"), std::string::npos) << none.dump();

    const json recent = searchTool(store, {{"days", 7}});
    EXPECT_EQ(recent["status"], "found") << "days alone lists what is recent";
    const json old = searchTool(store, {{"query", "release"}, {"time_to", "2020-01-01"}});
    EXPECT_EQ(old["status"], "empty") << old.dump();
}

TEST(ConversationSearchTool, SaysWhatItNeedsAndRefusesABadDate) {
    ConversationStore store(":memory:");
    const json nothing = searchTool(store, json::object());
    EXPECT_EQ(nothing["status"], "error");
    EXPECT_NE(nothing.value("error", "").find("Provide query"), std::string::npos);
    const json badDate = searchTool(store, {{"query", "x"}, {"time_from", "last week"}});
    EXPECT_EQ(badDate["status"], "error");
    EXPECT_NE(badDate.value("error", "").find("time_from"), std::string::npos) << badDate.dump();
    const json empty = searchTool(store, {{"query", "x"}});
    EXPECT_NE(empty.value("message", "").find("No past conversations are stored yet"), std::string::npos);
}

#include <chrono>
#include <filesystem>
#include <iterator>
#include <fstream>
#include <random>

#include "support/unique_temp.h"

namespace {
struct TempHome {
    std::filesystem::path path;
    TempHome() {
        std::mt19937_64 rng(std::random_device{}());
        path = std::filesystem::temp_directory_path() /
               testsupport::perProcess("gaia-conversations-" + std::to_string(rng()));
        std::filesystem::create_directories(path);
    }
    ~TempHome() {
        std::error_code ec;
        std::filesystem::remove_all(path, ec);
    }
    std::string db() const { return (path / "conversations-cpp.db").u8string(); }
};
}  // namespace

// The app deletes a chat while no agent runs: it lists the id, and the store applies the list.
TEST(ConversationStore, ChatsTheAppDeletedAreRemovedBeforeAnySearch) {
    TempHome home;
    const std::string queue = ConversationStore::pendingDeletesPath(home.db());
    EXPECT_EQ(std::filesystem::path(queue).filename(), "conversations-cpp.deleted");
    {
        ConversationStore store(home.db());
        store.storeTurn("gone", "user", "The alarm code is on the shelf.");
        store.storeTurn("kept", "user", "The alarm rings at seven.");
    }
    std::ofstream(queue, std::ios::app) << "gone\r\n\nnever-there\n";

    ConversationStore store(home.db());
    const auto hits = store.search("alarm");
    ASSERT_EQ(hits.size(), 1u);
    EXPECT_EQ(hits[0].sessionId, "kept");
    EXPECT_FALSE(std::filesystem::exists(queue)) << "the list was applied and removed";
    EXPECT_FALSE(store.storeTurn("gone", "assistant", "late answer")) << "a deleted chat stays deleted";

    // "*" is everything, and a list written after one was applied is read too.
    std::ofstream(queue, std::ios::app) << "*\n";
    EXPECT_TRUE(store.recent(5).empty());
    EXPECT_EQ(store.count(), 0u);
}

#ifndef _WIN32
TEST(ConversationStore, TheFileIsReadableByItsOwnerOnly) {
    TempHome home;
    ConversationStore store(home.db());
    store.storeTurn("c", "user", "something personal");
    const auto perms = std::filesystem::status(home.db()).permissions();
    EXPECT_EQ(perms & (std::filesystem::perms::group_all | std::filesystem::perms::others_all),
              std::filesystem::perms::none);
}
#endif

// An agent that stopped between taking the list aside and applying it must not lose the ids.
TEST(ConversationStore, AListLeftHalfAppliedIsFinishedLater) {
    TempHome home;
    {
        ConversationStore store(home.db());
        store.storeTurn("gone", "user", "The spare key is under the mat.");
    }
    const std::filesystem::path left = home.path / "conversations-cpp.deleted.1700000000-1.applying";
    std::ofstream(left) << "gone\n";
    std::filesystem::last_write_time(left, std::filesystem::file_time_type::clock::now() - std::chrono::minutes(5));

    ConversationStore store(home.db());
    EXPECT_TRUE(store.search("spare key").empty());
    EXPECT_FALSE(std::filesystem::exists(left));
}

// The app and a terminal session can each take a list aside in the same second.
TEST(ConversationStore, TwoStoresTakingListsAtOnceLoseNeither) {
    TempHome home;
    const std::string queue = ConversationStore::pendingDeletesPath(home.db());
    ConversationStore a(home.db()), b(home.db());
    a.storeTurn("one", "user", "first chat");
    a.storeTurn("two", "user", "second chat");
    std::ofstream(queue) << "one\n";
    EXPECT_EQ(a.applyPendingDeletes(), 1u);
    std::ofstream(queue) << "two\n";
    EXPECT_EQ(b.applyPendingDeletes(), 1u);
    EXPECT_EQ(a.count(), 0u);
    for (const auto& entry : std::filesystem::directory_iterator(home.path)) {
        EXPECT_NE(entry.path().extension(), ".applying") << entry.path();
    }
}

// Text the user had removed must not be readable in the file afterwards.
TEST(ConversationStore, DeletedTextIsNotLeftInTheFile) {
    TempHome home;
    const std::string secret = "quartz-heron-lantern-7731";
    {
        ConversationStore store(home.db());
        store.storeTurn("gone", "user", "The phrase is " + secret + ".");
        store.storeTurn("kept", "user", "Nothing to see here.");
        EXPECT_EQ(store.deleteSession("gone"), 1u);
    }
    for (const auto& entry : std::filesystem::directory_iterator(home.path)) {
        std::ifstream in(entry.path(), std::ios::binary);
        const std::string bytes((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
        EXPECT_EQ(bytes.find(secret), std::string::npos) << "still in " << entry.path().filename();
    }
}

TEST(ConversationStore, AThrowawayStoreHasNoListToApply) {
    ConversationStore store(":memory:");
    EXPECT_EQ(store.applyPendingDeletes(), 0u);
}
