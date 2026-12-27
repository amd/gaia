// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>
#include <httplib.h>

#include <atomic>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <future>
#include <mutex>
#include <string>
#include <thread>

#include "gaia/lemonade_client.h"
#include "support/env.h"
#include "window_share.h"

using gaia::json;
using gaia::LemonadeClient;
using gaia::WindowBusy;
using gaia::detail::WindowRequest;
using gaia::detail::WindowShare;
namespace fs = std::filesystem;
using namespace std::chrono_literals;

namespace {

constexpr int kWindow = 32768;

fs::path freshFolder() {
    static std::atomic<int> count{0};
    const auto stamp = std::chrono::steady_clock::now().time_since_epoch().count();
    const fs::path folder = fs::temp_directory_path() / ("gaia-window-" + std::to_string(stamp) + "-" + std::to_string(++count));
    fs::create_directories(folder);
    return folder;
}

class WindowShareTest : public ::testing::Test {
protected:
    std::unique_ptr<WindowShare> chat(long long tokens, int limit = 10) {
        return WindowShare::enter(folder_, WindowRequest{true, tokens, kWindow}, limit);
    }
    std::unique_ptr<WindowShare> side(long long tokens, int limit = 10, const std::function<bool()>& cancelled = {}) {
        return WindowShare::enter(folder_, WindowRequest{false, tokens, kWindow}, limit, cancelled);
    }
    static bool waits(const std::future<std::unique_ptr<WindowShare>>& f) {
        return f.wait_for(300ms) == std::future_status::timeout;
    }
    void TearDown() override {
        std::error_code ignored;
        fs::remove_all(folder_, ignored);
    }
    fs::path folder_ = freshFolder();
};

/// A llama.cpp server whose two slots share one window: running requests that outgrow it all fail.
class SharedWindowServer {
public:
    SharedWindowServer() {
        server_.Get("/api/v1/health", [this](const httplib::Request&, httplib::Response& res) {
            const char* args = singleSlot_ ? "--parallel 1"
                                           : unified_ ? "--parallel 2 --kv-unified" : "--parallel 2";
            res.set_content(json{{"status", "ok"},
                                 {"all_models_loaded",
                                  json::array({{{"model_name", "Chat-GGUF"},
                                                {"recipe", "llamacpp"},
                                                {"recipe_options",
                                                 {{"ctx_size", kWindow}, {"llamacpp_args", args}}}}})}}
                                .dump(),
                            "application/json");
        });
        server_.Post("/api/v1/chat/completions", [this](const httplib::Request& req, httplib::Response& res) {
            const json body = json::parse(req.body);
            lastPin_ = body.value("id_slot", -1);
            const int slot = body.value("id_slot", 1);
            const long long counted = slot == 0 ? chatTokens_.load() : 0;
            const long long tokens =
                counted ? counted : body["messages"][0]["content"].get<std::string>().size() / 2 + 40;
            std::unique_lock<std::mutex> turn(slots_[slot]);
            const long long now = (used_ += tokens);
            if (now > kWindow) overflowed_ = true;
            {
                // Different slots run together. Only their observations are shared.
                std::lock_guard<std::mutex> lock(observations_);
                most_ = (std::max)(most_.load(), ++running_);
                order_ += slot == 0 ? 'c' : 's';
            }
            std::this_thread::sleep_for(slot == 0 ? 700ms : 100ms);
            const bool failed = overflowed_;
            used_ -= tokens;
            if (--running_ == 0) overflowed_ = false;
            if (failed) {
                res.status = 500;
                res.set_content(R"({"error":{"message":"Context size has been exceeded."}})", "application/json");
                return;
            }
            if (body.value("stream", false)) {
                const json done = {{"choices", json::array({{{"index", 0},
                                                             {"delta", {{"content", "ok"}}},
                                                             {"finish_reason", "stop"}}})},
                                   {"usage", {{"prompt_tokens", tokens}}}};
                res.set_content("data: " + done.dump() + "\n\ndata: [DONE]\n\n", "text/event-stream");
                return;
            }
            res.set_content(R"({"choices":[{"message":{"role":"assistant","content":"ok"},"finish_reason":"stop"}]})",
                            "application/json");
        });
        port_ = server_.bind_to_any_port("127.0.0.1");
        thread_ = std::thread([this] { server_.listen_after_bind(); });
        server_.wait_until_ready();
    }
    ~SharedWindowServer() {
        server_.stop();
        thread_.join();
    }
    std::string url() const { return "http://127.0.0.1:" + std::to_string(port_); }
    std::string order() {
        std::lock_guard<std::mutex> lock(observations_);
        return order_;
    }
    std::atomic<bool> singleSlot_{false};
    std::atomic<bool> unified_{true};
    std::atomic<int> lastPin_{-2};
    std::atomic<int> most_{0};
    std::atomic<long long> chatTokens_{0};  // what a chat's prompt takes; 0: a token for two bytes

private:
    std::mutex observations_;
    std::string order_;
    httplib::Server server_;
    std::mutex slots_[2];
    std::atomic<long long> used_{0};
    std::atomic<int> running_{0};
    std::atomic<bool> overflowed_{false};
    int port_ = 0;
    std::thread thread_;
};

json request(int slot, size_t promptTokens, int reply) {
    return {{"model", "Chat-GGUF"},
            {"id_slot", slot},
            {"max_tokens", reply},
            {"messages", json::array({{{"role", "user"}, {"content", std::string(promptTokens * 2, 'x')}}})}};
}

}  // namespace

TEST_F(WindowShareTest, ASideRequestThatFitsRunsBesideTheChat) {
    const auto running = chat(20000);
    EXPECT_TRUE(side(2000, 0));
}

TEST_F(WindowShareTest, ASideRequestThatWouldNotFitWaitsForTheReplyToEnd) {
    auto running = chat(32200);
    auto check = std::async(std::launch::async, [&] { return side(1000); });
    EXPECT_TRUE(waits(check));
    running.reset();
    EXPECT_TRUE(check.get());
}

TEST_F(WindowShareTest, TheWaitHasALimitAndLeavesNothingBehind) {
    const auto running = chat(32200);
    EXPECT_THROW(side(1000, 0), WindowBusy);
    EXPECT_TRUE(side(200, 0));
}

TEST_F(WindowShareTest, AChatThatTimesOutLeavesNoPlaceBehind) {
    const auto running = side(kWindow);
    EXPECT_THROW(chat(1, 0), WindowBusy);
    EXPECT_TRUE(side(1, 0));
}

TEST_F(WindowShareTest, TimeAlreadySpentCheckingTheSlotsCountsAgainstTheWait) {
    const auto started = std::chrono::steady_clock::now() - 2s;
    EXPECT_THROW(WindowShare::enter(folder_, WindowRequest{true, 1, kWindow}, 1, {}, started), WindowBusy);
    EXPECT_TRUE(side(kWindow, 0));
}

TEST_F(WindowShareTest, ACancelledChatLeavesNoPlaceBehind) {
    const auto running = side(kWindow);
    int polls = 0;
    EXPECT_FALSE(WindowShare::enter(folder_, WindowRequest{true, 1, kWindow}, 2, [&] { return ++polls == 2; }));
    EXPECT_TRUE(side(1, 0));
}

TEST_F(WindowShareTest, ACancelledWaitEnds) {
    const auto running = chat(32200);
    std::atomic<bool> stop{false};
    auto check = std::async(std::launch::async, [&] { return side(1000, 60, [&] { return stop.load(); }); });
    EXPECT_TRUE(waits(check));
    stop = true;
    ASSERT_EQ(check.wait_for(5s), std::future_status::ready);
    EXPECT_FALSE(check.get());
}

// The step waits for its check, so the chat has no request running: nothing holds the check back.
TEST_F(WindowShareTest, WithNoChatRunningASideRequestNeverWaits) {
    const auto helper = side(kWindow, 0);
    EXPECT_TRUE(helper);
    EXPECT_TRUE(side(kWindow, 0));
}

TEST_F(WindowShareTest, AChatWaitsForARunningSideRequestAndGoesBeforeNewOnes) {
    auto running = side(3000);
    auto turn = std::async(std::launch::async, [&] { return chat(31000); });
    EXPECT_TRUE(waits(turn));
    auto late = std::async(std::launch::async, [&] { return side(3000); });
    EXPECT_TRUE(waits(late));
    running.reset();
    ASSERT_EQ(turn.wait_for(5s), std::future_status::ready);
    auto place = turn.get();
    EXPECT_TRUE(waits(late));
    place.reset();
    EXPECT_TRUE(late.get());
}

TEST_F(WindowShareTest, TwoChatsTakeTurnsOnTheServerNotHere) {
    const auto first = chat(32000, 0);
    const auto second = chat(20000, 0);
    EXPECT_TRUE(second);
    EXPECT_THROW(side(1000, 0), WindowBusy);  // the larger of the two counts
    EXPECT_TRUE(side(700, 0));
}

TEST_F(WindowShareTest, APlaceLeftByAnEndedProcessIsRemoved) {
    const fs::path left = folder_ / "chat-32768-1-1";
    std::ofstream(left).close();
    EXPECT_TRUE(side(1000, 0));
    EXPECT_FALSE(fs::exists(left));
}

TEST(TokensAtMost, CountsEveryDigitOnItsOwn) {
    EXPECT_EQ(gaia::detail::tokensAtMost("abcd"), 2);
    EXPECT_EQ(gaia::detail::tokensAtMost("1234"), 4);
}

TEST(WindowShareFolder, IsTheSameForEveryNameOfOneServerAndModel) {
    // tests/unit/test_window_share.py pins the same name for the Python side.
    EXPECT_EQ(gaia::detail::windowShareFolder("http://localhost:13305/api/v1", "user.Qwen3.5-4B-GGUF").filename(),
              fs::path("13305-qwen3.5-4b-gguf"));
    EXPECT_EQ(gaia::detail::windowShareFolder("http://localhost:13305/api/v1", "user.Chat-GGUF"),
              gaia::detail::windowShareFolder("http://127.0.0.1:13305/api/v1", "chat-gguf"));
    EXPECT_NE(gaia::detail::windowShareFolder("http://localhost:13305/api/v1", "Chat-GGUF"),
              gaia::detail::windowShareFolder("http://localhost:13306/api/v1", "Chat-GGUF"));
}

class SideRequestTest : public ::testing::Test {
protected:
    SideRequestTest() { env_.set(home_.u8string()); }
    fs::path home_ = freshFolder();
    testsupport::EnvGuard env_{"GAIA_HOME"};
    SharedWindowServer server_;
};

TEST_F(SideRequestTest, AReloadCanAddOrRemoveASlotWithoutChangingTheModel) {
    LemonadeClient client(server_.url());
    server_.singleSlot_ = true;
    EXPECT_EQ(client.conversationSlot("Chat-GGUF"), -1);
    server_.singleSlot_ = false;
    EXPECT_EQ(client.conversationSlot("Chat-GGUF"), 0);
    EXPECT_EQ(client.sideSlot("Chat-GGUF"), 1);
    server_.singleSlot_ = true;
    EXPECT_EQ(client.sideSlot("Chat-GGUF"), -1);
    EXPECT_EQ(client.conversationSlot("Chat-GGUF"), -1);
}

TEST_F(SideRequestTest, APreparedSidePinIsSentOnlyWhenItStillExists) {
    LemonadeClient client(server_.url());
    ASSERT_EQ(client.sideSlot("Chat-GGUF"), 1);
    const auto body = request(1, 100, 100);
    server_.unified_ = false;
    for (bool single : {true, false}) {
        server_.singleSlot_ = single;
        client.chatCompletions(body, 5);
        EXPECT_EQ(server_.lastPin_.load(), single ? -1 : 1);
        server_.lastPin_ = -2;
        client.chatCompletionsStreaming(body, [](const std::string&) {}, 5);
        EXPECT_EQ(server_.lastPin_.load(), single ? -1 : 1);
    }
    EXPECT_EQ(body.at("id_slot"), 1);
}

TEST_F(SideRequestTest, AReloadDuringTheWaitRemovesTheSidePin) {
    LemonadeClient client(server_.url());
    const auto folder = gaia::detail::windowShareFolder(server_.url(), "Chat-GGUF");
    auto running = WindowShare::enter(folder, WindowRequest{true, kWindow, kWindow}, 0);
    auto side = std::async(std::launch::async, [&] { return client.chatCompletions(request(1, 100, 100), 5); });
    EXPECT_EQ(side.wait_for(300ms), std::future_status::timeout);
    server_.singleSlot_ = true;
    running.reset();
    EXPECT_NO_THROW(side.get());
    EXPECT_EQ(server_.lastPin_.load(), -1);
}

TEST_F(SideRequestTest, AChatThatCannotFitAfterAReloadIsNeverSent) {
    LemonadeClient client(server_.url());
    const auto folder = gaia::detail::windowShareFolder(server_.url(), "Chat-GGUF");
    const auto running = WindowShare::enter(folder, WindowRequest{false, kWindow, kWindow}, 0);
    server_.singleSlot_ = true;
    ASSERT_EQ(client.conversationSlot("Chat-GGUF"), -1);
    server_.singleSlot_ = false;
    const auto body = request(0, 100, 100);
    EXPECT_THROW(client.chatCompletions(body, 1), WindowBusy);
    EXPECT_THROW(client.chatCompletionsStreaming(body, [](const std::string&) {}, 1), WindowBusy);
    EXPECT_TRUE(server_.order().empty());
    EXPECT_TRUE(WindowShare::enter(folder, WindowRequest{false, 1, kWindow}, 0));
}

TEST_F(SideRequestTest, NeverMakesAFullChatFail) {
    LemonadeClient chat(server_.url()), check(server_.url());
    auto turn = std::async(std::launch::async, [&] { return chat.chatCompletions(request(0, 32100, 400)); });
    std::this_thread::sleep_for(200ms);
    EXPECT_NO_THROW(check.chatCompletions(request(1, 900, 100)));
    EXPECT_NO_THROW(turn.get());
    EXPECT_EQ(server_.order(), "cs");
    EXPECT_EQ(server_.most_, 1);
}

TEST_F(SideRequestTest, NeverMakesAFullChatFailWhenItRunsFirst) {
    LemonadeClient chat(server_.url()), check(server_.url());
    auto asked = std::async(std::launch::async, [&] { return check.chatCompletions(request(1, 900, 100)); });
    std::this_thread::sleep_for(50ms);
    EXPECT_NO_THROW(chat.chatCompletions(request(0, 32100, 400)));
    EXPECT_NO_THROW(asked.get());
    EXPECT_EQ(server_.most_, 1);
}

TEST_F(SideRequestTest, RunsBesideASmallChat) {
    LemonadeClient chat(server_.url()), check(server_.url());
    auto turn = std::async(std::launch::async, [&] { return chat.chatCompletions(request(0, 8000, 400)); });
    std::this_thread::sleep_for(200ms);
    EXPECT_NO_THROW(check.chatCompletions(request(1, 900, 100)));
    EXPECT_NO_THROW(turn.get());
    EXPECT_EQ(server_.most_, 2);
}

TEST_F(SideRequestTest, TakesTurnsOnTheChatsSlotWhenTheFolderCannotBeUsed) {
    std::ofstream(home_ / "run").close();  // a file where the folder should be
    LemonadeClient chat(server_.url()), check(server_.url());
    auto turn = std::async(std::launch::async, [&] { return chat.chatCompletions(request(0, 32100, 400)); });
    std::this_thread::sleep_for(200ms);
    EXPECT_NO_THROW(check.chatCompletions(request(1, 900, 100)));
    EXPECT_NO_THROW(turn.get());
    EXPECT_EQ(server_.most_, 1);
}

// Two bytes a token would put this chat past the window; the server counted far fewer.
TEST_F(SideRequestTest, RunsBesideAChatTheServerCountedAsSmall) {
    LemonadeClient chat(server_.url()), check(server_.url());
    server_.chatTokens_ = 9000;
    json body = request(0, 32000, 400);
    chat.chatCompletionsStreaming(body, [](const std::string&) {});
    body["messages"].push_back({{"role", "user"}, {"content", "And now?"}});
    auto turn = std::async(std::launch::async,
                           [&] { return chat.chatCompletionsStreaming(body, [](const std::string&) {}); });
    std::this_thread::sleep_for(200ms);
    EXPECT_NO_THROW(check.chatCompletions(request(1, 7000, 100)));
    EXPECT_NO_THROW(turn.get());
    EXPECT_EQ(server_.most_, 2);
}
