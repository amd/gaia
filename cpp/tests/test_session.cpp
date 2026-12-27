// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "support/unique_temp.h"
#include <gtest/gtest.h>
#include <gaia/agent.h>
#include <gaia/history_summary.h>
#include <gaia/session.h>
#include <gaia/types.h>

#include <atomic>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <map>
#include <memory>
#include <set>
#include <string>
#include <thread>
#include <vector>

#include <nlohmann/json.hpp>

#include "support/mock_llm_server.h"

using json = nlohmann::json;

using namespace gaia;
namespace fs = std::filesystem;

// ---------------------------------------------------------------------------
// Test fixture — uses a temp directory, cleaned up after each test
// ---------------------------------------------------------------------------

class SessionStoreTest : public ::testing::Test {
protected:
    fs::path storeDir;
    std::unique_ptr<SessionStore> store;

    void SetUp() override {
        storeDir = fs::temp_directory_path() / testsupport::perProcess("gaia_session_test");
        fs::remove_all(storeDir);
        store = std::make_unique<SessionStore>(storeDir.string());
    }

    void TearDown() override {
        fs::remove_all(storeDir);
    }

    /// Helper: create a simple conversation history with mixed roles.
    static std::vector<Message> makeSampleHistory() {
        std::vector<Message> history;

        Message sys;
        sys.role = MessageRole::SYSTEM;
        sys.content = "You are a helpful assistant.";
        history.push_back(sys);

        Message user;
        user.role = MessageRole::USER;
        user.content = "What is the capital of France?";
        history.push_back(user);

        Message asst;
        asst.role = MessageRole::ASSISTANT;
        asst.content = "The capital of France is Paris.";
        history.push_back(asst);

        return history;
    }

    /// Helper: create a history with TOOL messages.
    static std::vector<Message> makeToolHistory() {
        std::vector<Message> history;

        Message user;
        user.role = MessageRole::USER;
        user.content = "Search for information about AMD.";
        history.push_back(user);

        Message asst;
        asst.role = MessageRole::ASSISTANT;
        asst.content = "I'll search for that.";
        history.push_back(asst);

        Message tool;
        tool.role = MessageRole::TOOL;
        tool.content = "{\"result\": \"AMD makes processors.\"}";
        tool.name = "web_search";
        tool.toolCallId = "call_12345";
        history.push_back(tool);

        Message asst2;
        asst2.role = MessageRole::ASSISTANT;
        asst2.content = "AMD is a semiconductor company that makes processors.";
        history.push_back(asst2);

        return history;
    }
};

// ---------------------------------------------------------------------------
// 1. Save and load round-trip
// ---------------------------------------------------------------------------

TEST_F(SessionStoreTest, SaveAndLoadRoundTrip) {
    auto history = makeSampleHistory();
    store->save("test-session", history);

    auto loaded = store->load("test-session");
    ASSERT_EQ(loaded.size(), history.size());

    for (size_t i = 0; i < history.size(); ++i) {
        EXPECT_EQ(roleToString(loaded[i].role), roleToString(history[i].role));
        EXPECT_EQ(loaded[i].content, history[i].content);
    }
}

TEST_F(SessionStoreTest, TheWorkingFolderIsRecordedOnlyWhenGiven) {
    const std::string folder = "C:/work/\xC3\xA9t\xC3\xA9";  // UTF-8, as callers pass it
    store->save("with-folder", makeSampleHistory(), folder);
    store->save("without-folder", makeSampleHistory());
    std::map<std::string, std::string> folders;
    for (const auto& info : store->list()) folders[info.id] = info.workingDirectory;
    EXPECT_EQ(folders.at("with-folder"), folder);
    EXPECT_EQ(folders.at("without-folder"), "");
    EXPECT_EQ(store->load("with-folder").size(), makeSampleHistory().size());
    // Saving again without a folder drops it, as the newest save describes the session.
    store->save("with-folder", makeSampleHistory());
    for (const auto& info : store->list()) {
        if (info.id == "with-folder") EXPECT_EQ(info.workingDirectory, "");
    }
}

// ---------------------------------------------------------------------------
// 2. Save with multiple message roles (USER, ASSISTANT, TOOL)
// ---------------------------------------------------------------------------

TEST_F(SessionStoreTest, MultipleRolesRoundTrip) {
    auto history = makeToolHistory();
    store->save("tool-session", history);

    auto loaded = store->load("tool-session");
    ASSERT_EQ(loaded.size(), 4u);

    // User message
    EXPECT_EQ(loaded[0].role, MessageRole::USER);
    EXPECT_EQ(loaded[0].content, "Search for information about AMD.");

    // Assistant message
    EXPECT_EQ(loaded[1].role, MessageRole::ASSISTANT);
    EXPECT_EQ(loaded[1].content, "I'll search for that.");

    // Tool message — verify name and toolCallId
    EXPECT_EQ(loaded[2].role, MessageRole::TOOL);
    EXPECT_EQ(loaded[2].content, "{\"result\": \"AMD makes processors.\"}");
    ASSERT_TRUE(loaded[2].name.has_value());
    EXPECT_EQ(loaded[2].name.value(), "web_search");
    ASSERT_TRUE(loaded[2].toolCallId.has_value());
    EXPECT_EQ(loaded[2].toolCallId.value(), "call_12345");

    // Final assistant message
    EXPECT_EQ(loaded[3].role, MessageRole::ASSISTANT);
}

// ---------------------------------------------------------------------------
// 3. Load non-existent session throws
// ---------------------------------------------------------------------------

TEST_F(SessionStoreTest, LoadNonExistentThrows) {
    EXPECT_THROW(store->load("nonexistent-session"), std::runtime_error);
}

// ---------------------------------------------------------------------------
// 4. exists() returns true after save, false before
// ---------------------------------------------------------------------------

TEST_F(SessionStoreTest, ExistsBeforeAndAfterSave) {
    EXPECT_FALSE(store->exists("check-session"));

    auto history = makeSampleHistory();
    store->save("check-session", history);

    EXPECT_TRUE(store->exists("check-session"));
}

// ---------------------------------------------------------------------------
// 5. remove() — verify file deleted, subsequent load throws
// ---------------------------------------------------------------------------

TEST_F(SessionStoreTest, RemoveDeletesSession) {
    auto history = makeSampleHistory();
    store->save("remove-me", history);
    ASSERT_TRUE(store->exists("remove-me"));

    bool removed = store->remove("remove-me");
    EXPECT_TRUE(removed);
    EXPECT_FALSE(store->exists("remove-me"));

    // Subsequent load should throw
    EXPECT_THROW(store->load("remove-me"), std::runtime_error);
}

TEST_F(SessionStoreTest, RemoveNonExistentReturnsFalse) {
    bool removed = store->remove("never-existed");
    EXPECT_FALSE(removed);
}

// ---------------------------------------------------------------------------
// 6. list() — save multiple sessions, verify all returned, sorted by timestamp
// ---------------------------------------------------------------------------

TEST_F(SessionStoreTest, ListMultipleSessions) {
    // Write session files directly with known timestamps to ensure deterministic
    // ordering (avoids relying on sub-second timing in CI).
    auto writeSession = [&](const std::string& id, const std::string& timestamp) {
        auto history = makeSampleHistory();
        // Save normally first to create the file
        store->save(id, history);
        // Then overwrite with a controlled timestamp
        fs::path filePath = fs::path(store->directory()) / (id + ".json");
        std::ifstream fin(filePath);
        json j = json::parse(fin);
        fin.close();
        j["timestamp"] = timestamp;
        std::ofstream fout(filePath);
        fout << j.dump(2) << "\n";
    };

    writeSession("session-a", "2026-01-01T10:00:00Z");
    writeSession("session-b", "2026-01-01T11:00:00Z");
    writeSession("session-c", "2026-01-01T12:00:00Z");

    auto sessions = store->list();
    ASSERT_EQ(sessions.size(), 3u);

    // Newest first — session-c should be first
    EXPECT_EQ(sessions[0].id, "session-c");
    EXPECT_EQ(sessions[1].id, "session-b");
    EXPECT_EQ(sessions[2].id, "session-a");

    // Verify metadata
    for (const auto& info : sessions) {
        EXPECT_FALSE(info.timestamp.empty());
        EXPECT_EQ(info.messageCount, 3u);
        EXPECT_EQ(info.preview, "What is the capital of France?");
    }
}

// Two short runs can save within one second; the later one is still the newest.
TEST_F(SessionStoreTest, SessionsSavedWithinASecondAreListedNewestFirst) {
    const std::vector<std::string> ids = {"d", "a", "f", "c", "b", "e"};
    for (const auto& id : ids) store->save(id, makeSampleHistory());

    std::vector<std::string> listed;
    for (const auto& info : store->list()) listed.push_back(info.id);
    EXPECT_EQ(listed, std::vector<std::string>(ids.rbegin(), ids.rend()));
}

// A summarized chat's preview is the user's words, not the summary banner in front of them.
TEST_F(SessionStoreTest, ListPreviewSkipsSummaryBlock) {
    auto summarized = makeSampleHistory();
    summarized[1].content = history_summary::renderBlock("The user asked about France.") + "Plan my trip to Lyon";
    store->save("summarized", summarized);

    auto dropped = makeSampleHistory();
    dropped[1].content = std::string(history_summary::kHiddenTurnsNote) + "\n\nWhat about Nice?";
    store->save("dropped", dropped);

    std::map<std::string, std::string> previews;
    for (const auto& info : store->list()) previews[info.id] = info.preview;
    EXPECT_EQ(previews["summarized"], "Plan my trip to Lyon");
    EXPECT_EQ(previews["dropped"], "What about Nice?");
}

// ---------------------------------------------------------------------------
// 7. list() on empty directory — verify empty vector
// ---------------------------------------------------------------------------

TEST_F(SessionStoreTest, ListEmptyDirectory) {
    auto sessions = store->list();
    EXPECT_TRUE(sessions.empty());
}

TEST_F(SessionStoreTest, ListNonExistentDirectory) {
    SessionStore nonExistent((storeDir / "does_not_exist").string());
    auto sessions = nonExistent.list();
    EXPECT_TRUE(sessions.empty());
}

// ---------------------------------------------------------------------------
// 8. generateId() — verify format and uniqueness
// ---------------------------------------------------------------------------

TEST_F(SessionStoreTest, GenerateIdFormat) {
    std::string id = SessionStore::generateId();

    // Must start with "session-"
    EXPECT_EQ(id.substr(0, 8), "session-");

    // Must contain only valid characters (alphanumeric, hyphens)
    for (char c : id) {
        EXPECT_TRUE(std::isalnum(static_cast<unsigned char>(c)) || c == '-' || c == '_');
    }
}

TEST_F(SessionStoreTest, GenerateIdUniqueness) {
    std::string id1 = SessionStore::generateId();
    std::string id2 = SessionStore::generateId();

    // Two rapid calls should produce different IDs
    EXPECT_NE(id1, id2);
}

// ---------------------------------------------------------------------------
// 9. Invalid session ID (contains path separator) — verify rejected
// ---------------------------------------------------------------------------

TEST_F(SessionStoreTest, InvalidIdPathSeparator) {
    auto history = makeSampleHistory();

    EXPECT_THROW(store->save("../escape", history), std::invalid_argument);
    EXPECT_THROW(store->save("sub/dir", history), std::invalid_argument);
    EXPECT_THROW(store->save("back\\slash", history), std::invalid_argument);
    EXPECT_THROW(store->load("../escape"), std::invalid_argument);
    EXPECT_THROW(store->exists("sub/dir"), std::invalid_argument);
    EXPECT_THROW(store->remove("has.dot"), std::invalid_argument);
}

TEST_F(SessionStoreTest, InvalidIdDot) {
    auto history = makeSampleHistory();

    EXPECT_THROW(store->save("has.dot", history), std::invalid_argument);
    EXPECT_THROW(store->save(".hidden", history), std::invalid_argument);
    EXPECT_THROW(store->save("..", history), std::invalid_argument);
}

TEST_F(SessionStoreTest, InvalidIdEmpty) {
    auto history = makeSampleHistory();
    EXPECT_THROW(store->save("", history), std::invalid_argument);
    EXPECT_THROW(store->load(""), std::invalid_argument);
}

// ---------------------------------------------------------------------------
// Additional: save overwrites existing session
// ---------------------------------------------------------------------------

TEST_F(SessionStoreTest, SaveOverwritesExisting) {
    auto history1 = makeSampleHistory();
    store->save("overwrite-test", history1);

    auto history2 = makeToolHistory();
    store->save("overwrite-test", history2);

    auto loaded = store->load("overwrite-test");
    ASSERT_EQ(loaded.size(), history2.size());
    EXPECT_EQ(loaded[0].content, "Search for information about AMD.");
}

// ---------------------------------------------------------------------------
// Additional: directory is returned correctly
// ---------------------------------------------------------------------------

TEST_F(SessionStoreTest, DirectoryAccessor) {
    EXPECT_EQ(store->directory(), storeDir.string());
}

// ---------------------------------------------------------------------------
// Additional: empty history saves and loads correctly
// ---------------------------------------------------------------------------

TEST_F(SessionStoreTest, EmptyHistory) {
    std::vector<Message> empty;
    store->save("empty-session", empty);

    auto loaded = store->load("empty-session");
    EXPECT_TRUE(loaded.empty());
}

TEST_F(SessionStoreTest, MultimodalHistorySurvivesRepeatedSaveLoad) {
    const std::vector<std::vector<ContentPart>> examples = {
        {ContentPart::makeText("text only")},
        {ContentPart::makeImageUrl("data:image/png;base64,aGVsbG8=")},
        {ContentPart::makeText("first"),
         ContentPart::makeImageUrl("https://example.test/image.png"),
         ContentPart::makeText("second"),
         ContentPart::makeImageUrl("data:image/jpeg;base64,d29ybGQ=")},
        {}
    };
    for (const auto& parts : examples) {
        Message original;
        original.role = MessageRole::USER;
        original.parts = parts;
        store->save("vision", {original});
        for (int cycle = 0; cycle < 2; ++cycle) {
            auto loaded = store->load("vision");
            ASSERT_EQ(loaded.size(), 1u);
            ASSERT_TRUE(loaded[0].parts.has_value());
            EXPECT_EQ(loaded[0].toJson(), original.toJson());
            store->save("vision", loaded);
        }
    }
}

TEST_F(SessionStoreTest, LegacyTextAndNativeToolHistoryRemainCompatible) {
    const json messages = json::array({
        {{"role", "user"}, {"content", "hello"}},
        {{"role", "assistant"}, {"content", nullptr}, {"tool_calls", json::array({
            {{"id", "call_1"}, {"type", "function"},
             {"function", {{"name", "read_file"}, {"arguments", "{}"}}}}
        })}},
        {{"role", "tool"}, {"content", "contents"},
         {"name", "read_file"}, {"tool_call_id", "call_1"}}
    });
    fs::create_directories(storeDir);
    {
        // Old session envelopes need no version to remain readable.
        std::ofstream file(storeDir / "legacy.json");
        file << json{{"messages", messages}}.dump();
    }
    auto loaded = store->load("legacy");
    ASSERT_EQ(loaded.size(), messages.size());
    for (size_t i = 0; i < loaded.size(); ++i) {
        EXPECT_FALSE(loaded[i].parts.has_value());
        EXPECT_EQ(loaded[i].toJson(), messages[i]);
    }
}

TEST_F(SessionStoreTest, ResumedVisionHistoryReachesCompletionRequest) {
    Message original;
    original.role = MessageRole::USER;
    original.parts = std::vector<ContentPart>{
        ContentPart::makeText("first"),
        ContentPart::makeImageUrl("data:image/png;base64,aGVsbG8="),
        ContentPart::makeText("second")
    };
    store->save("resume-vision", {original});
    auto loaded = store->load("resume-vision");
    ASSERT_EQ(loaded.size(), 1u);
    EXPECT_EQ(loaded[0].content, "first\nsecond");

    bench::MockLlmServer server;
    server.pushResponse(R"({"choices":[{"message":{"content":"{\"thought\":\"t\",\"goal\":\"g\",\"answer\":\"done\"}"}}]})");
    AgentConfig config;
    config.baseUrl = server.baseUrl();
    config.modelId = "";
    config.silentMode = true;
    class Bare : public Agent { public: using Agent::Agent; };
    Bare agent(config);
    agent.setHistory(std::move(loaded));
    EXPECT_EQ(agent.processQuery("What was in that image?")["result"], "done");

    ASSERT_FALSE(server.receivedBodies().empty());
    const auto request = json::parse(server.receivedBodies().back());
    bool found = false;
    for (const auto& message : request["messages"]) {
        if (message == original.toJson()) found = true;
    }
    EXPECT_TRUE(found) << request.dump();
}

TEST_F(SessionStoreTest, RejectMalformedContentParts) {
    const std::vector<json> invalid = {
        nullptr, "text", json::object(), {{"type", 1}},
        {{"type", "text"}}, {{"type", "text"}, {"text", 7}},
        {{"type", "image_url"}}, {{"type", "image_url"}, {"image_url", "url"}},
        {{"type", "image_url"}, {"image_url", {{"url", 7}}}},
        {{"type", "audio"}, {"audio", "unsupported"}}
    };
    fs::create_directories(storeDir);
    for (const auto& part : invalid) {
        const json session = {{"messages", json::array({{
            {"role", "user"}, {"content", json::array({part})}
        }})}};
        {
            std::ofstream file(storeDir / "malformed.json");
            file << session.dump();
        }
        EXPECT_THROW(store->load("malformed"), std::runtime_error) << part.dump();
    }
}

TEST_F(SessionStoreTest, InvalidUtf8InAMessageIsSavedAndLoadsBack) {
    Message user;
    user.role = MessageRole::USER;
    user.content = "bad byte \xFF here";
    ASSERT_NO_THROW(store->save("bad-bytes", {user}));
    const auto loaded = store->load("bad-bytes");
    ASSERT_EQ(loaded.size(), 1u);
    EXPECT_EQ(loaded[0].content, "bad byte \xEF\xBF\xBD here");
}

TEST_F(SessionStoreTest, ListShowsAnUnreadableSessionInsteadOfHidingIt) {
    store->save("good", makeSampleHistory());
    {
        std::ofstream file(storeDir / "broken.json");
        file << "{\"messages\": [";
    }
    const auto sessions = store->list();
    ASSERT_EQ(sessions.size(), 2u);
    EXPECT_EQ(sessions[0].id, "good");
    EXPECT_TRUE(sessions[0].problem.empty());
    EXPECT_EQ(sessions[1].id, "broken");
    EXPECT_FALSE(sessions[1].problem.empty());
    EXPECT_NE(sessions[1].preview.find("broken.json"), std::string::npos) << sessions[1].preview;
}

namespace {
std::string loadError(const SessionStore& store, const std::string& id) {
    try {
        store.load(id);
    } catch (const std::runtime_error& e) {
        return e.what();
    }
    return "";
}
}  // namespace

TEST_F(SessionStoreTest, LegacyChatLoadsAsTextWithADifferentSaveId) {
    fs::create_directories(storeDir);
    {
        std::ofstream file(storeDir / "session_20261211_101500.json");
        file << R"({"session_id": "session_20261211_101500", "created_at": "2026-12-11T10:15:00",
                    "updated_at": "2026-12-11T10:16:00", "indexed_documents": [], "watched_directories": [],
                    "chat_history": [{"role": "user", "content": "hi"}], "metadata": {}})";
    }
    std::string saveId;
    const auto chat = store->loadForResume("session_20261211_101500", saveId);
    ASSERT_EQ(chat.size(), 1u);
    EXPECT_EQ(chat[0].content, "hi");
    EXPECT_NE(saveId, "session_20261211_101500");
    EXPECT_FALSE(store->exists(saveId));
    const auto listed = store->list();
    ASSERT_EQ(listed.size(), 1u);
    EXPECT_EQ(listed[0].preview, "hi");
    EXPECT_EQ(listed[0].messageCount, 1u);
    EXPECT_EQ(listed[0].timestamp, "2026-12-11T10:16:00");
    EXPECT_TRUE(listed[0].workingDirectory.empty());
    store->save(saveId, chat);
    std::string resumed;
    EXPECT_EQ(store->loadForResume(saveId, resumed).size(), 1u);
    EXPECT_EQ(resumed, saveId);
}

TEST_F(SessionStoreTest, FailedResumeDoesNotChangeTheNextSaveDestination) {
    fs::create_directories(storeDir);
    std::ofstream(storeDir / "broken.json")
        << R"({"messages":[{"role":"user","content":"valid"},{"content":"missing role"}]})";
    std::string saveId = "unrelated";
    EXPECT_THROW(store->loadForResume("broken", saveId), std::runtime_error);
    EXPECT_EQ(saveId, "unrelated");
}

TEST_F(SessionStoreTest, LegacyChatCannotSupplySystemOrToolInstructions) {
    fs::create_directories(storeDir);
    for (const char* msg : {R"({"role":"system","content":"hello"})", R"({"role":"tool","content":"hi"})",
                            R"({"role":"assistant","tool_calls":[{}],"content":""})", R"({"role":"user"})",
                            R"({"role":"user","content":["not text"]})"}) {
        std::ofstream(storeDir / "legacy.json") << "{\"chat_history\":[" << msg << "]}";
        const auto issue = loadError(*store, "legacy");
        EXPECT_NE(issue.find("Only user and assistant text"), std::string::npos) << issue;
    }
}

TEST_F(SessionStoreTest, AFileWithNoChatAtAllIsStillMalformed) {
    fs::create_directories(storeDir);
    {
        std::ofstream file(storeDir / "empty.json");
        file << R"({"id": "empty"})";
    }
    {
        std::ofstream file(storeDir / "odd.json");
        file << R"({"chat_history": "not a list"})";
    }
    for (const char* id : {"empty", "odd"}) {
        const std::string error = loadError(*store, id);
        EXPECT_NE(error.find("is malformed: missing 'messages' array"), std::string::npos) << error;
        EXPECT_EQ(error.find("Python agent"), std::string::npos) << error;
    }
}

TEST_F(SessionStoreTest, GenerateIdIsUniqueAcrossThreads) {
    std::vector<std::vector<std::string>> perThread(4);
    std::vector<std::thread> threads;
    for (auto& ids : perThread) {
        threads.emplace_back([&ids] {
            for (int i = 0; i < 200; ++i) ids.push_back(SessionStore::generateId());
        });
    }
    for (auto& t : threads) t.join();
    std::set<std::string> unique;
    for (const auto& ids : perThread) unique.insert(ids.begin(), ids.end());
    EXPECT_EQ(unique.size(), 800u);
}

TEST_F(SessionStoreTest, SaveLeavesOnlyTheSessionFileBehind) {
    store->save("atomic", makeSampleHistory());
    store->save("atomic", makeSampleHistory());
    std::vector<std::string> names;
    for (const auto& entry : fs::directory_iterator(storeDir)) names.push_back(entry.path().filename().string());
    ASSERT_EQ(names.size(), 1u);
    EXPECT_EQ(names[0], "atomic.json");
    EXPECT_EQ(store->load("atomic").size(), makeSampleHistory().size());
}

// Another gaiacpp listing or loading sessions holds the file open for a moment.
TEST_F(SessionStoreTest, ASaveLandsWhileAnotherReaderBrieflyHoldsTheSessionOpen) {
    auto history = makeSampleHistory();
    store->save("held", history);
    const fs::path file = storeDir / "held.json";
    for (const int holdMs : {0, 50, 400, 1500}) {
        auto reader = std::make_unique<std::ifstream>(file, std::ios::binary);
        ASSERT_TRUE(reader->is_open());
        std::thread release([&reader, holdMs] {
            std::this_thread::sleep_for(std::chrono::milliseconds(holdMs));
            reader.reset();
        });
        Message m;
        m.role = MessageRole::USER;
        m.content = "turn " + std::to_string(holdMs);
        history.push_back(m);
        EXPECT_NO_THROW(store->save("held", history)) << "held " << holdMs << " ms";
        release.join();
        EXPECT_EQ(store->load("held").size(), history.size());
    }
    size_t files = 0;
    for (const auto& entry : fs::directory_iterator(storeDir)) files += entry.is_regular_file() ? 1 : 0;
    EXPECT_EQ(files, 1u);
}

TEST_F(SessionStoreTest, ManySavesWhileReadersComeAndGoAllLand) {
    auto history = makeSampleHistory();
    store->save("busy", history);
    std::atomic<bool> stop{false};
    std::thread reader([&] {
        while (!stop) {
            {
                std::ifstream f(storeDir / "busy.json", std::ios::binary);
                std::this_thread::sleep_for(std::chrono::milliseconds(3));
            }
            std::this_thread::sleep_for(std::chrono::milliseconds(20));
        }
    });
    for (int i = 0; i < 60; ++i) {
        Message m;
        m.role = MessageRole::USER;
        m.content = "turn " + std::to_string(i);
        history.push_back(m);
        EXPECT_NO_THROW(store->save("busy", history)) << "save " << i;
    }
    stop = true;
    reader.join();
    EXPECT_EQ(store->load("busy").size(), history.size());
}

#ifdef _WIN32
TEST_F(SessionStoreTest, ASaveBlockedPastTheRetryWindowNamesTheFileAndKeepsTheLastSave) {
    const auto history = makeSampleHistory();
    store->save("stuck", history);
    const fs::path file = storeDir / "stuck.json";
    std::ifstream reader(file, std::ios::binary);
    ASSERT_TRUE(reader.is_open());
    auto longer = history;
    longer.push_back(history.back());
    try {
        store->save("stuck", longer);
        FAIL() << "the save reported success while the file was held open";
    } catch (const std::runtime_error& e) {
        const std::string what = e.what();
        EXPECT_NE(what.find("stuck.json"), std::string::npos) << what;
        EXPECT_NE(what.find("open"), std::string::npos) << what;
    }
    reader.close();
    EXPECT_EQ(store->load("stuck").size(), history.size());
    size_t files = 0;
    for (const auto& entry : fs::directory_iterator(storeDir)) files += entry.is_regular_file() ? 1 : 0;
    EXPECT_EQ(files, 1u);
}
#endif
