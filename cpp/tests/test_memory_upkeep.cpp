// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Memory upkeep's queue and schedule. What is kept is the tool host's call
// (tests/unit/test_toolhost_memory.py); these cover when a job runs, what it
// sends, and that a chat turn always comes first.

#include <gtest/gtest.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <filesystem>
#include <mutex>
#include <stdexcept>
#include <thread>
#include <vector>

#include <nlohmann/json.hpp>

#include "memory_upkeep.h"
#include "support/env.h"
#include "support/unique_temp.h"

using gaia::MemoryUpkeep;
using gaia::UpkeepTurn;
using json = nlohmann::json;

namespace {

struct Sent {
    std::string method;
    json params;
};

UpkeepTurn turnSaying(const std::string& words) {
    UpkeepTurn t;
    t.sessionId = "chat-1";
    t.userInput = words;
    t.answer = "Noted.";
    t.modelId = "Qwen4-35B-A3B-GGUF";
    t.saidAt = "2026-12-15T10:00:00.000000+00:00";
    return t;
}

const std::string kLong = "I moved to Lisbon last month for work";

std::string cancelFile() {
    return (std::filesystem::temp_directory_path() / testsupport::perProcess("gaia_upkeep_cancel")).u8string();
}

// A host that proposes, then writes, and records what it was sent. Like the real one, an extract
// whose cancel file appears within `waitForCancel` answers cancelled.
struct FakeHost {
    std::mutex mu;
    std::vector<Sent> sent;                           // the jobs' requests; opening is counted apart
    std::atomic<int> opens{0};
    std::function<void(const std::string&)> during;  // runs inside each request
    std::chrono::milliseconds waitForCancel{300};
    json tidyReply = {{"consolidated", {{"consolidated", 1}}}};

    MemoryUpkeep::Request request() {
        return [this](const std::string& method, const json& params) -> json {
            if (method == "gaia/memory/open") {
                ++opens;
                if (during) during(method);
                return {{"open", true}};
            }
            {
                std::lock_guard<std::mutex> lock(mu);
                sent.push_back({method, params});
            }
            if (during) during(method);
            if (method == "gaia/memory/extract" || method == "gaia/memory/tidy") {
                const std::string cancel = params.value("cancel_file", "");
                const auto until = std::chrono::steady_clock::now() + waitForCancel;
                while (!cancel.empty() && std::chrono::steady_clock::now() < until) {
                    if (std::filesystem::exists(std::filesystem::u8path(cancel))) return {{"cancelled", true}};
                    std::this_thread::sleep_for(std::chrono::milliseconds(20));
                }
                if (method == "gaia/memory/tidy") return tidyReply;
                return {{"token", "t1"}, {"operations", 1}};
            }
            return {{"stored", 1}, {"updated", 0}, {"deleted", 0}};
        };
    }
    std::vector<std::string> methods() {
        std::lock_guard<std::mutex> lock(mu);
        std::vector<std::string> out;
        for (const auto& s : sent) out.push_back(s.method);
        return out;
    }
};

}  // namespace

TEST(MemoryUpkeep, AShortMessageIsNotQueued) {
    FakeHost host;
    MemoryUpkeep upkeep(host.request(), [] { return false; });
    EXPECT_FALSE(upkeep.enqueue(turnSaying("thanks a lot")));
    EXPECT_FALSE(upkeep.enqueue(turnSaying("one two three four")));
    EXPECT_TRUE(upkeep.enqueue(turnSaying("one two three four five")));
    EXPECT_EQ(upkeep.queued(), 1u);
}

TEST(MemoryUpkeep, PastFourTheOldestTurnIsDropped) {
    FakeHost host;
    MemoryUpkeep upkeep(host.request(), [] { return false; });
    for (int i = 0; i < 6; ++i) upkeep.enqueue(turnSaying(kLong + " " + std::to_string(i)));
    EXPECT_EQ(upkeep.queued(), MemoryUpkeep::kMaxQueued);
    upkeep.runNext({"http://x/api/v1"});
    EXPECT_EQ(host.sent.front().params["user_input"], kLong + " 2");
}

TEST(MemoryUpkeep, AJobProposesThenWritesWithTheTurnsFacts) {
    FakeHost host;
    MemoryUpkeep upkeep(host.request(), [] { return false; });
    UpkeepTurn t = turnSaying(kLong);
    t.toolCalls = json::array({gaia::upkeepToolCall("web_search", {{"q", "lisbon"}}, "results", "")});
    t.eraseCount = 7;
    t.userForgot = true;
    t.savedIds = {"k1"};
    t.folder = "/work/project";
    ASSERT_TRUE(upkeep.enqueue(t));
    std::string detail;
    EXPECT_EQ(upkeep.runNext({"http://127.0.0.1:18631/api/v1"}, &detail), MemoryUpkeep::Outcome::Saved);
    ASSERT_EQ(host.methods(), (std::vector<std::string>{"gaia/memory/tool_lessons", "gaia/memory/extract",
                                                        "gaia/memory/apply"}));
    const json& p = host.sent[1].params;
    EXPECT_EQ(p["model"], "Qwen4-35B-A3B-GGUF");
    EXPECT_EQ(p["base_url"], "http://127.0.0.1:18631/api/v1");
    EXPECT_FALSE(p.contains("api_key"));  // the host resolves each server's key itself
    EXPECT_EQ(p["session_id"], "chat-1");
    EXPECT_EQ(p["user_input"], kLong);
    EXPECT_EQ(p["assistant_response"], "Noted.");
    EXPECT_EQ(p["erase_count"], 7);
    EXPECT_EQ(p["user_forgot"], true);
    EXPECT_EQ(p["saved_ids"], json::array({"k1"}));
    EXPECT_EQ(p["folder"], "/work/project");
    EXPECT_EQ(p["said_at"], "2026-12-15T10:00:00.000000+00:00");
    EXPECT_EQ(p["tool_calls"][0]["tool"], "web_search");
    EXPECT_EQ(p["tool_calls"][0]["result"], "results");
    EXPECT_EQ(host.sent[2].params, (json{{"token", "t1"}}));
    EXPECT_NE(detail.find("\"stored\":1"), std::string::npos);
    EXPECT_EQ(upkeep.queued(), 0u);
}

TEST(MemoryUpkeep, NoEraseCountIsLeftOutRatherThanSentEmpty) {
    FakeHost host;
    MemoryUpkeep upkeep(host.request(), [] { return false; });
    upkeep.enqueue(turnSaying(kLong));
    upkeep.runNext({"http://x/api/v1"});
    EXPECT_FALSE(host.sent[0].params.contains("erase_count"));
}

TEST(MemoryUpkeep, ATurnOnACloudProvidersOwnEndpointIsNeverSent) {
    FakeHost host;
    MemoryUpkeep upkeep(host.request(), [] { return false; });
    upkeep.enqueue(turnSaying(kLong));
    std::string detail;
    EXPECT_EQ(upkeep.runNext({"https://API.fireworks.ai/inference/v1"}, &detail), MemoryUpkeep::Outcome::Dropped);
    EXPECT_TRUE(host.sent.empty());
    EXPECT_NE(detail.find("cloud provider"), std::string::npos);
    EXPECT_TRUE(MemoryUpkeep::serverAllowed("http://127.0.0.1:13305/api/v1"));
}

TEST(MemoryUpkeep, AToolCallKeepsItsErrorBesideItsResult) {
    const json call = gaia::upkeepToolCall("file_read", json(), "{}", "No such file");
    EXPECT_EQ(call["error"], "No such file");
    EXPECT_EQ(call["result"], "{}");
    EXPECT_TRUE(call["arguments"].is_object());
}

TEST(MemoryUpkeep, OnlyTheLastFiftyToolCallsAreSent) {
    FakeHost host;
    MemoryUpkeep upkeep(host.request(), [] { return false; });
    UpkeepTurn t = turnSaying(kLong);
    for (int i = 0; i < 55; ++i) t.toolCalls.push_back(gaia::upkeepToolCall("t" + std::to_string(i), {}, "r", ""));
    upkeep.enqueue(t);
    upkeep.runNext({"http://x/api/v1"});
    ASSERT_EQ(host.methods().size(), 3u);
    for (int i : {0, 1}) {
        const json& calls = host.sent[i].params["tool_calls"];
        ASSERT_EQ(calls.size(), MemoryUpkeep::kMaxToolCalls);
        EXPECT_EQ(calls[0]["tool"], "t5");
    }
}

TEST(MemoryUpkeep, AChatThatWentPrivateIsNeverRead) {
    FakeHost host;
    MemoryUpkeep upkeep(host.request(), [] { return false; });
    UpkeepTurn t = turnSaying(kLong);
    t.stillAllowed = [] { return false; };
    upkeep.enqueue(t);
    EXPECT_EQ(upkeep.runNext({"http://x/api/v1"}), MemoryUpkeep::Outcome::Dropped);
    EXPECT_TRUE(host.sent.empty());
}

TEST(MemoryUpkeep, AChatThatWentPrivateWhileTheModelReadItGetsNothingWritten) {
    FakeHost host;
    std::atomic<bool> allowed{true};
    host.during = [&](const std::string& method) {
        if (method == "gaia/memory/extract") allowed = false;
    };
    MemoryUpkeep upkeep(host.request(), [] { return false; });
    UpkeepTurn t = turnSaying(kLong);
    t.stillAllowed = [&] { return allowed.load(); };
    upkeep.enqueue(t);
    EXPECT_EQ(upkeep.runNext({"http://x/api/v1"}), MemoryUpkeep::Outcome::Dropped);
    EXPECT_EQ(host.methods(), (std::vector<std::string>{"gaia/memory/extract"}));
}

TEST(MemoryUpkeep, ATurnThatStartsMidJobPutsTheJobBackAtTheFront) {
    FakeHost host;
    host.waitForCancel = std::chrono::seconds(5);
    std::atomic<bool> busy{false};
    host.during = [&](const std::string& method) {
        if (method == "gaia/memory/extract") busy = true;  // the user's next message arrives
    };
    const std::string cancel = cancelFile();
    MemoryUpkeep upkeep(host.request(), [&] { return busy.load(); }, cancel);
    upkeep.enqueue(turnSaying(kLong + " first"));
    upkeep.enqueue(turnSaying(kLong + " second"));
    EXPECT_EQ(upkeep.runNext({"http://x/api/v1"}), MemoryUpkeep::Outcome::Interrupted);
    EXPECT_EQ(upkeep.queued(), 2u);
    EXPECT_EQ(host.methods(), (std::vector<std::string>{"gaia/memory/extract"}));  // nothing written
    busy = false;
    host.during = nullptr;
    host.waitForCancel = std::chrono::milliseconds(0);
    upkeep.runNext({"http://x/api/v1"});
    EXPECT_EQ(host.sent.back().method, "gaia/memory/apply");
    EXPECT_EQ(host.sent[1].params["user_input"], kLong + " first");
    EXPECT_EQ(host.sent[1].params["cancel_file"], cancel);
    EXPECT_FALSE(std::filesystem::exists(std::filesystem::u8path(cancel))) << "a new job starts with no cancel file left over";
}

TEST(MemoryUpkeep, AnInterruptedJobOnAFullQueueIsTheOneDropped) {
    FakeHost host;
    std::atomic<bool> busy{false};
    MemoryUpkeep* self = nullptr;
    host.waitForCancel = std::chrono::seconds(5);
    host.during = [&](const std::string& method) {
        if (method != "gaia/memory/extract") return;
        for (int i = 0; i < 4; ++i) self->enqueue(turnSaying(kLong + " later " + std::to_string(i)));
        busy = true;
    };
    MemoryUpkeep upkeep(host.request(), [&] { return busy.load(); }, cancelFile());
    self = &upkeep;
    upkeep.enqueue(turnSaying(kLong + " first"));
    EXPECT_EQ(upkeep.runNext({"http://x/api/v1"}), MemoryUpkeep::Outcome::Interrupted);
    EXPECT_EQ(upkeep.queued(), MemoryUpkeep::kMaxQueued);
}

TEST(MemoryUpkeep, AHostThatFailsDropsTheTurnAndSaysWhy) {
    FakeHost host;
    host.during = [](const std::string&) { throw std::runtime_error("Memory upkeep can't run: no embedder"); };
    MemoryUpkeep upkeep(host.request(), [] { return false; });
    upkeep.enqueue(turnSaying(kLong));
    std::string detail;
    EXPECT_EQ(upkeep.runNext({"http://x/api/v1"}, &detail), MemoryUpkeep::Outcome::Failed);
    EXPECT_NE(detail.find("no embedder"), std::string::npos);
    EXPECT_EQ(upkeep.queued(), 0u);
}

TEST(MemoryUpkeep, AReplyWithNoTokenIsAFailureNotAWrite) {
    MemoryUpkeep upkeep([](const std::string&, const json&) { return json{{"operations", 0}}; },
                        [] { return false; });
    upkeep.enqueue(turnSaying(kLong));
    std::string detail;
    EXPECT_EQ(upkeep.runNext({"http://x/api/v1"}, &detail), MemoryUpkeep::Outcome::Failed);
    EXPECT_NE(detail.find("no token"), std::string::npos);
}

TEST(MemoryUpkeep, NothingQueuedIsIdle) {
    FakeHost host;
    MemoryUpkeep upkeep(host.request(), [] { return false; });
    EXPECT_EQ(upkeep.runNext({"http://x/api/v1"}), MemoryUpkeep::Outcome::Idle);
    EXPECT_TRUE(host.sent.empty());
}

TEST(MemoryUpkeep, TheBackgroundRunWaitsUntilNoChatIsBusy) {
    // Its own GAIA folder: a gaiacpp elsewhere on this PC that is mid-turn holds the run off too.
    const auto home = std::filesystem::temp_directory_path() / testsupport::perProcess("gaia_upkeep_home");
    std::filesystem::create_directories(home);
    testsupport::EnvGuard gaiaHome("GAIA_HOME");
    testsupport::setEnv("GAIA_HOME", home.u8string());
    FakeHost host;
    std::atomic<bool> busy{true};
    MemoryUpkeep upkeep(host.request(), [&] { return busy.load(); });
    upkeep.start([] { return MemoryUpkeep::Server{"http://x/api/v1"}; });
    upkeep.enqueue(turnSaying(kLong));
    std::this_thread::sleep_for(std::chrono::seconds(MemoryUpkeep::kIdleSeconds + 1));
    EXPECT_TRUE(host.methods().empty()) << "a job ran while a chat had a turn open";
    // Memory was opened as soon as the turn was queued, while the chat was still busy.
    EXPECT_EQ(host.opens.load(), 1);
    busy = false;
    const auto until = std::chrono::steady_clock::now() + std::chrono::seconds(MemoryUpkeep::kIdleSeconds + 5);
    while (host.methods().size() < 2 && std::chrono::steady_clock::now() < until) {
        std::this_thread::sleep_for(std::chrono::milliseconds(50));
    }
    std::vector<std::string> methods = host.methods();
    methods.resize((std::min)(methods.size(), std::size_t{2}));  // tidying may follow at once
    EXPECT_EQ(methods, (std::vector<std::string>{"gaia/memory/extract", "gaia/memory/apply"}));
    EXPECT_EQ(host.opens.load(), 1);
    std::error_code ec;
    std::filesystem::remove_all(home, ec);
}

TEST(MemoryUpkeep, ADrainAtExitRunsWhatIsLeftEvenWhileBusy) {
    FakeHost host;
    MemoryUpkeep upkeep(host.request(), [] { return true; });
    upkeep.start([] { return MemoryUpkeep::Server{"http://x/api/v1"}; });
    upkeep.enqueue(turnSaying(kLong + " a"));
    upkeep.enqueue(turnSaying(kLong + " b"));
    EXPECT_EQ(upkeep.drain(MemoryUpkeep::kExitWaitSeconds), 0u);
    EXPECT_EQ(host.methods().size(), 4u);
}

TEST(MemoryUpkeep, ADrainStopsAModelCallStillRunningAtItsDeadline) {
    FakeHost host;
    host.waitForCancel = std::chrono::seconds(10);  // a model that never answers in time
    MemoryUpkeep upkeep(host.request(), [] { return false; }, cancelFile());
    upkeep.enqueue(turnSaying(kLong));
    const auto t0 = std::chrono::steady_clock::now();
    EXPECT_EQ(upkeep.drain(1), 1u);  // put back, not lost to a failure: the deadline stopped it
    EXPECT_LT(std::chrono::steady_clock::now() - t0, std::chrono::seconds(3));
    EXPECT_EQ(host.methods(), (std::vector<std::string>{"gaia/memory/extract"}));  // and nothing was written
}

TEST(MemoryUpkeep, ADrainLetsTheJobInFlightFinishRatherThanStartingItAgain) {
    const auto home = std::filesystem::temp_directory_path() / testsupport::perProcess("gaia_upkeep_home2");
    std::filesystem::create_directories(home);
    testsupport::EnvGuard gaiaHome("GAIA_HOME");
    testsupport::setEnv("GAIA_HOME", home.u8string());
    FakeHost host;
    std::atomic<bool> inFlight{false};
    host.during = [&](const std::string& method) {
        if (method != "gaia/memory/extract") return;
        inFlight = true;
        std::this_thread::sleep_for(std::chrono::milliseconds(800));  // the model is still reading at exit
    };
    MemoryUpkeep upkeep(host.request(), [] { return false; }, cancelFile());
    upkeep.start([] { return MemoryUpkeep::Server{"http://x/api/v1"}; });
    upkeep.enqueue(turnSaying(kLong));
    const auto until = std::chrono::steady_clock::now() + std::chrono::seconds(MemoryUpkeep::kIdleSeconds + 5);
    while (!inFlight.load() && std::chrono::steady_clock::now() < until) {
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
    }
    ASSERT_TRUE(inFlight.load());
    EXPECT_EQ(upkeep.drain(MemoryUpkeep::kExitWaitSeconds), 0u);
    EXPECT_EQ(host.methods(), (std::vector<std::string>{"gaia/memory/extract", "gaia/memory/apply"}));
    EXPECT_EQ(host.opens.load(), 1) << "the job in flight was not started again";
    std::error_code ec;
    std::filesystem::remove_all(home, ec);
}

TEST(MemoryUpkeep, ADrainWhoseServerCannotBeFoundKeepsTheTurnsAndReturns) {
    FakeHost host;
    MemoryUpkeep upkeep(host.request(), [] { return false; });
    upkeep.start([]() -> MemoryUpkeep::Server { throw std::runtime_error("no model server is set"); });
    upkeep.enqueue(turnSaying(kLong));
    EXPECT_EQ(upkeep.drain(1), 1u);
    EXPECT_TRUE(host.sent.empty());
}

TEST(MemoryUpkeep, MemoryOpensOncePerModelBeforeItsFirstJob) {
    FakeHost host;
    MemoryUpkeep upkeep(host.request(), [] { return false; });
    upkeep.enqueue(turnSaying(kLong + " a"));
    upkeep.enqueue(turnSaying(kLong + " b"));
    UpkeepTurn other = turnSaying(kLong + " c");
    other.modelId = "Gemma-4-E4B-it-GGUF";
    upkeep.enqueue(other);
    for (int i = 0; i < 3; ++i) upkeep.runNext({"http://x/api/v1"});
    EXPECT_EQ(host.opens.load(), 2);
    EXPECT_EQ(host.methods().size(), 6u);
}

TEST(MemoryUpkeep, MemoryThatCannotOpenFailsTheTurnAndSaysWhy) {
    FakeHost host;
    host.during = [](const std::string& method) {
        if (method == "gaia/memory/open") throw std::runtime_error("Memory upkeep can't run: no embedder");
    };
    MemoryUpkeep upkeep(host.request(), [] { return false; });
    upkeep.enqueue(turnSaying(kLong));
    std::string detail;
    EXPECT_EQ(upkeep.runNext({"http://x/api/v1"}, &detail), MemoryUpkeep::Outcome::Failed);
    EXPECT_NE(detail.find("no embedder"), std::string::npos);
    EXPECT_TRUE(host.methods().empty());
}

TEST(MemoryUpkeep, TidyingIsDueOnceAMemoryTurnRanEvenAShortOne) {
    FakeHost host;
    MemoryUpkeep upkeep(host.request(), [] { return false; });
    EXPECT_EQ(upkeep.runTidy({"http://x/api/v1"}), MemoryUpkeep::Outcome::Idle) << "no chat has run";
    EXPECT_FALSE(upkeep.enqueue(turnSaying("hi there")));  // too short to read, but memory was on
    std::string detail;
    EXPECT_EQ(upkeep.runTidy({"http://x/api/v1"}, &detail), MemoryUpkeep::Outcome::Saved);
    ASSERT_EQ(host.methods(), (std::vector<std::string>{"gaia/memory/tidy"}));
    EXPECT_EQ(host.sent[0].params["model"], "Qwen4-35B-A3B-GGUF");
    EXPECT_NE(detail.find("consolidated"), std::string::npos);
    EXPECT_EQ(upkeep.runTidy({"http://x/api/v1"}), MemoryUpkeep::Outcome::Idle) << "once a run of gaiacpp";
    EXPECT_EQ(host.methods().size(), 1u);
}

TEST(MemoryUpkeep, TidyingWaitsForALocalModelAndRunsWhenOneIsUsed) {
    FakeHost host;
    host.tidyReply = {{"held", "cloud"}};
    MemoryUpkeep upkeep(host.request(), [] { return false; });
    UpkeepTurn cloud = turnSaying("hi there");
    cloud.modelId = "fireworks.qwen3-235b";
    upkeep.enqueue(cloud);
    EXPECT_EQ(upkeep.runTidy({"http://x/api/v1"}), MemoryUpkeep::Outcome::Dropped);
    EXPECT_EQ(upkeep.runTidy({"http://x/api/v1"}), MemoryUpkeep::Outcome::Idle) << "not asked again for that model";
    host.tidyReply = {{"consolidated", {{"consolidated", 0}}}};
    upkeep.enqueue(turnSaying("hi again"));
    EXPECT_EQ(upkeep.runTidy({"http://x/api/v1"}), MemoryUpkeep::Outcome::Saved);
    EXPECT_EQ(host.sent.back().params["model"], "Qwen4-35B-A3B-GGUF");
}

TEST(MemoryUpkeep, AChatTurnPausesTidyingWhichRunsAgainLater) {
    FakeHost host;
    host.waitForCancel = std::chrono::seconds(5);
    std::atomic<bool> busy{false};
    host.during = [&](const std::string& method) {
        if (method == "gaia/memory/tidy") busy = true;
    };
    MemoryUpkeep upkeep(host.request(), [&] { return busy.load(); }, cancelFile());
    upkeep.enqueue(turnSaying("hi there"));
    EXPECT_EQ(upkeep.runTidy({"http://x/api/v1"}), MemoryUpkeep::Outcome::Interrupted);
    busy = false;
    host.during = nullptr;
    host.waitForCancel = std::chrono::milliseconds(0);
    EXPECT_EQ(upkeep.runTidy({"http://x/api/v1"}), MemoryUpkeep::Outcome::Saved);
    EXPECT_EQ(host.methods(), (std::vector<std::string>{"gaia/memory/tidy", "gaia/memory/tidy"}));
}

TEST(MemoryUpkeep, TidyingNeverReachesACloudProvidersOwnEndpoint) {
    FakeHost host;
    MemoryUpkeep upkeep(host.request(), [] { return false; });
    upkeep.enqueue(turnSaying("hi there"));
    EXPECT_EQ(upkeep.runTidy({"https://api.fireworks.ai/inference/v1"}), MemoryUpkeep::Outcome::Dropped);
    EXPECT_TRUE(host.sent.empty());
    EXPECT_EQ(host.opens.load(), 0);
}

TEST(MemoryUpkeep, TheBackgroundRunSavesTheTurnsBeforeItTidies) {
    const auto home = std::filesystem::temp_directory_path() / testsupport::perProcess("gaia_upkeep_home3");
    std::filesystem::create_directories(home);
    testsupport::EnvGuard gaiaHome("GAIA_HOME");
    testsupport::setEnv("GAIA_HOME", home.u8string());
    FakeHost host;
    MemoryUpkeep upkeep(host.request(), [] { return false; }, cancelFile());
    upkeep.start([] { return MemoryUpkeep::Server{"http://x/api/v1"}; });
    upkeep.enqueue(turnSaying(kLong));
    const auto until = std::chrono::steady_clock::now() + std::chrono::seconds(2 * MemoryUpkeep::kIdleSeconds + 6);
    while (host.methods().size() < 3 && std::chrono::steady_clock::now() < until) {
        std::this_thread::sleep_for(std::chrono::milliseconds(50));
    }
    EXPECT_EQ(host.methods(),
              (std::vector<std::string>{"gaia/memory/extract", "gaia/memory/apply", "gaia/memory/tidy"}));
    upkeep.drain(1);
    std::error_code ec;
    std::filesystem::remove_all(home, ec);
}

namespace {
UpkeepTurn withCalls(UpkeepTurn t) {
    t.folder = "C:/work/project";
    t.toolCalls = json::array({gaia::upkeepToolCall("run_shell_command", {{"command", "pytest -q"}},
                                                    R"({"status":"error","error":"pytest not found"})",
                                                    "pytest not found"),
                               gaia::upkeepToolCall("run_shell_command", {{"command", "python -m pytest -q"}},
                                                    R"({"status":"success","stdout":"3 passed"})", "")});
    return t;
}
}  // namespace

TEST(MemoryUpkeep, AFailedCallIsSentWithItsResultSoTheHostCanJudgeIt) {
    const json call = gaia::upkeepToolCall("t", {{"a", 1}}, R"({"status":"error","error":"x"})", "x");
    EXPECT_EQ(call["result"], R"({"status":"error","error":"x"})");
    EXPECT_EQ(call["error"], "x");
    EXPECT_FALSE(gaia::upkeepToolCall("t", json(), "ok", "").contains("error"));
}

TEST(MemoryUpkeep, AShortTurnWithToolCallsIsKeptForWhatTheyTaughtAndNotRead) {
    FakeHost host;
    MemoryUpkeep upkeep(host.request(), [] { return false; });
    EXPECT_TRUE(upkeep.enqueue(withCalls(turnSaying("run the tests"))));
    std::string detail;
    EXPECT_EQ(upkeep.runNext({"http://x/api/v1"}, &detail), MemoryUpkeep::Outcome::Saved);
    ASSERT_EQ(host.methods(), (std::vector<std::string>{"gaia/memory/tool_lessons"}));
    const json& p = host.sent[0].params;
    EXPECT_EQ(p["folder"], "C:/work/project");
    EXPECT_EQ(p["session_id"], "chat-1");
    EXPECT_EQ(p["tool_calls"].size(), 2u);
    EXPECT_NE(detail.find("tool calls"), std::string::npos) << detail;
}

TEST(MemoryUpkeep, ToolCallsAreReplayedOnceEvenWhenReadingTheTurnIsPaused) {
    FakeHost host;
    std::atomic<bool> busy{false};
    host.waitForCancel = std::chrono::seconds(5);
    host.during = [&](const std::string& method) {
        if (method == "gaia/memory/extract") busy = true;
    };
    MemoryUpkeep upkeep(host.request(), [&] { return busy.load(); }, cancelFile());
    UpkeepTurn t = withCalls(turnSaying(kLong));
    t.eraseCount = 7;
    upkeep.enqueue(t);
    EXPECT_EQ(upkeep.runNext({"http://x/api/v1"}), MemoryUpkeep::Outcome::Interrupted);
    busy = false;
    host.during = nullptr;
    host.waitForCancel = std::chrono::milliseconds(0);
    EXPECT_EQ(upkeep.runNext({"http://x/api/v1"}), MemoryUpkeep::Outcome::Saved);
    EXPECT_EQ(host.methods(), (std::vector<std::string>{"gaia/memory/tool_lessons", "gaia/memory/extract",
                                                        "gaia/memory/extract", "gaia/memory/apply"}));
    EXPECT_EQ(host.sent[0].params["erase_count"], 7);
}

TEST(MemoryUpkeep, AFailedReplayStillLetsTheTurnBeRead) {
    FakeHost host;
    host.during = [](const std::string& method) {
        if (method == "gaia/memory/tool_lessons") throw std::runtime_error("host broke");
    };
    MemoryUpkeep upkeep(host.request(), [] { return false; });
    upkeep.enqueue(withCalls(turnSaying(kLong)));
    EXPECT_EQ(upkeep.runNext({"http://x/api/v1"}), MemoryUpkeep::Outcome::Saved);
    EXPECT_EQ(host.methods(), (std::vector<std::string>{"gaia/memory/tool_lessons", "gaia/memory/extract",
                                                        "gaia/memory/apply"}));
}

// ---- learned procedures: recalled when a turn starts, counted after it ----

namespace {
const json kRecalled = {{"prompt", "=== RECALLED PROCEDURES ===\n## count-csv-lines"},
                        {"procedures", json::array({{{"id", "p1"}, {"tools", json::array({"bash_execute"})}}})}};

MemoryUpkeep::Request recallingHost(FakeHost& host) {
    auto inner = host.request();
    return [&host, inner](const std::string& method, const json& params) -> json {
        if (method == "gaia/memory/recall") {
            std::lock_guard<std::mutex> lock(host.mu);
            host.sent.push_back({method, params});
            return kRecalled;
        }
        return inner(method, params);
    };
}
}  // namespace

TEST(MemoryUpkeep, ARecallOpensMemoryInTheBackgroundAndTheNextOneFindsIt) {
    FakeHost host;
    MemoryUpkeep upkeep(recallingHost(host), [] { return false; });
    // Nothing has opened memory: the turn doesn't wait for Python to start.
    EXPECT_FALSE(upkeep.recall({"http://x/api/v1"}, "Qwen4-35B-A3B-GGUF", "count csv lines", false,
                               std::chrono::milliseconds(100)));
    EXPECT_EQ(host.opens.load(), 0);
    upkeep.start([] { return MemoryUpkeep::Server{"http://x/api/v1", ""}; });
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(5);
    while (host.opens.load() == 0 && std::chrono::steady_clock::now() < deadline) {
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
    }
    ASSERT_EQ(host.opens.load(), 1);
    const auto got = upkeep.recall({"http://x/api/v1"}, "Qwen4-35B-A3B-GGUF", "count csv lines", true);
    ASSERT_TRUE(got);
    EXPECT_EQ(*got, kRecalled);
    const auto methods = host.methods();
    ASSERT_EQ(methods.size(), 1u);
    EXPECT_EQ(methods[0], "gaia/memory/recall");
    EXPECT_EQ(host.sent[0].params["goal"], "count csv lines");
    EXPECT_EQ(host.sent[0].params["private"], true);
}

TEST(MemoryUpkeep, PrepareOpensMemoryBeforeTheFirstTurn) {
    FakeHost host;
    MemoryUpkeep upkeep(recallingHost(host), [] { return true; });  // a chat is busy all along
    upkeep.prepare({"http://x/api/v1"}, "Qwen4-35B-A3B-GGUF");
    upkeep.start([] { return MemoryUpkeep::Server{"http://x/api/v1", ""}; });
    // It waits up to its limit for the open the loop is doing, and finds it.
    EXPECT_TRUE(upkeep.recall({"http://x/api/v1"}, "Qwen4-35B-A3B-GGUF", "count csv lines", false));
    EXPECT_EQ(host.opens.load(), 1);
}

TEST(MemoryUpkeep, NoRecallOnACloudProvidersOwnEndpoint) {
    FakeHost host;
    MemoryUpkeep upkeep(recallingHost(host), [] { return false; });
    upkeep.prepare({"https://api.fireworks.ai/inference/v1"}, "m");
    EXPECT_FALSE(upkeep.recall({"https://api.fireworks.ai/inference/v1"}, "m", "goal", false,
                               std::chrono::milliseconds(50)));
    EXPECT_EQ(host.opens.load(), 0);
    EXPECT_TRUE(host.methods().empty());
}

TEST(MemoryUpkeep, AMalformedRecallIsNotPutInTheTurn) {
    FakeHost host;
    auto inner = host.request();
    MemoryUpkeep upkeep(
        [inner](const std::string& method, const json& params) -> json {
            if (method == "gaia/memory/recall") return {{"prompt", 3}};
            return inner(method, params);
        },
        [] { return false; });
    upkeep.prepare({"http://x/api/v1"}, "m");
    upkeep.start([] { return MemoryUpkeep::Server{"http://x/api/v1", ""}; });
    EXPECT_FALSE(upkeep.recall({"http://x/api/v1"}, "m", "goal", false));
}

TEST(MemoryUpkeep, APersonsAnswersAreCountedOnTheRecalledProceduresOnce) {
    FakeHost host;
    std::atomic<bool> busy{false};
    host.waitForCancel = std::chrono::seconds(5);
    host.during = [&](const std::string& method) {
        if (method == "gaia/memory/extract") busy = true;
    };
    MemoryUpkeep upkeep(host.request(), [&] { return busy.load(); }, cancelFile());
    UpkeepTurn t = turnSaying(kLong);
    t.procedures = kRecalled["procedures"];
    t.decisions = json::array({json::array({"bash_execute", false})});
    t.eraseCount = 2;
    upkeep.enqueue(t);
    EXPECT_EQ(upkeep.runNext({"http://x/api/v1"}), MemoryUpkeep::Outcome::Interrupted);
    busy = false;
    host.during = nullptr;
    host.waitForCancel = std::chrono::milliseconds(0);
    EXPECT_EQ(upkeep.runNext({"http://x/api/v1"}), MemoryUpkeep::Outcome::Saved);
    const auto methods = host.methods();
    EXPECT_EQ(std::count(methods.begin(), methods.end(), "gaia/memory/procedure_outcome"), 1);
    const json& p = host.sent[0].params;
    EXPECT_EQ(host.sent[0].method, "gaia/memory/procedure_outcome");
    EXPECT_EQ(p["procedures"], kRecalled["procedures"]);
    EXPECT_EQ(p["decisions"], t.decisions);
    EXPECT_EQ(p["erase_count"], 2);
}

TEST(MemoryUpkeep, AShortTurnWithAnAnswerOnARecalledProcedureIsStillCounted) {
    FakeHost host;
    MemoryUpkeep upkeep(host.request(), [] { return false; });
    UpkeepTurn t = turnSaying("ok go");
    t.procedures = kRecalled["procedures"];
    t.decisions = json::array({json::array({"bash_execute", true})});
    EXPECT_TRUE(upkeep.enqueue(t));
    EXPECT_EQ(upkeep.runNext({"http://x/api/v1"}), MemoryUpkeep::Outcome::Saved);
    EXPECT_EQ(host.methods(), (std::vector<std::string>{"gaia/memory/procedure_outcome"}));
    // Recalled but nobody was asked: nothing to count, and too short to read.
    UpkeepTurn quiet = turnSaying("ok go");
    quiet.procedures = kRecalled["procedures"];
    EXPECT_FALSE(upkeep.enqueue(quiet));
}
