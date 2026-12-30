// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// web_fetch and web_search: the time limit on one call, Stop, URL case, and the
// address screen for every way an address can be written. Nothing here leaves
// the machine: pages come from a loopback server, and public addresses are only
// classified, never fetched.

#include <gtest/gtest.h>

#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <memory>
#include <mutex>
#include <random>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

#ifdef __linux__
#include <signal.h>
#endif

#include <httplib.h>
#ifdef CPPHTTPLIB_ZLIB_SUPPORT
#include <zlib.h>
#endif

#include <gaia/process.h>
#include <gaia/tool_registry.h>
#include <gaia/web_tools.h>

#include "../src/retry_after.h"
#include "support/pdf_with_damaged_pages.h"
#include "support/wait_until.h"

using namespace gaia;

namespace {

bool has(const std::string& hay, const std::string& needle) { return hay.find(needle) != std::string::npos; }

double secondsSince(std::chrono::steady_clock::time_point t) {
    return std::chrono::duration<double>(std::chrono::steady_clock::now() - t).count();
}

void setEnv(const char* name, const char* v) {
#ifdef _WIN32
    _putenv_s(name, v);
#else
    if (*v) setenv(name, v, 1);
    else unsetenv(name);
#endif
}

struct AllowPrivateFetch {
    AllowPrivateFetch() { setEnv("GAIA_WEB_FETCH_ALLOW_PRIVATE", "1"); }
    ~AllowPrivateFetch() { setEnv("GAIA_WEB_FETCH_ALLOW_PRIVATE", ""); }
};

struct TimeLimit {
    explicit TimeLimit(std::chrono::milliseconds ms) { WebTools::setTimeLimitForTests(ms); }
    ~TimeLimit() { WebTools::setTimeLimitForTests(std::chrono::milliseconds(0)); }
};

struct LookupCounter {
    std::atomic<int> lookups{0};
    LookupCounter() {
        WebTools::setLookupObserverForTests([this](const std::string&) { ++lookups; });
    }
    ~LookupCounter() { WebTools::setLookupObserverForTests(nullptr); }
};

/// A local page server on a free loopback port.
struct LocalServer {
    httplib::Server srv;
    std::thread thread;
    int port = 0;
    std::atomic<int> hits{0};
    void start() {
        srv.set_pre_routing_handler([this](const httplib::Request&, httplib::Response&) {
            ++hits;
            return httplib::Server::HandlerResponse::Unhandled;
        });
        port = srv.bind_to_any_port("127.0.0.1");
        thread = std::thread([this] { srv.listen_after_bind(); });
        EXPECT_TRUE(testsupport::waitListening(srv));
    }
    ~LocalServer() {
        srv.stop();
        if (thread.joinable()) thread.join();
    }
    std::string at(const std::string& path) const { return "://127.0.0.1:" + std::to_string(port) + path; }
};

/// Sends one byte every 100 ms for `ms`, then ends; to GET and POST alike.
struct DripServer : LocalServer {
    std::atomic<bool> stop{false};
    explicit DripServer(int ms) {
        auto drip = [this, ms](const httplib::Request&, httplib::Response& res) {
            const auto until = std::chrono::steady_clock::now() + std::chrono::milliseconds(ms);
            res.set_chunked_content_provider("text/plain", [this, until](size_t, httplib::DataSink& sink) {
                if (stop.load() || std::chrono::steady_clock::now() >= until) {
                    sink.done();
                    return true;
                }
                std::this_thread::sleep_for(std::chrono::milliseconds(100));
                return sink.write(".", 1);
            });
        };
        srv.Get("/drip", drip);
        srv.Post("/drip", drip);
        start();
    }
    ~DripServer() {
        stop = true;
        srv.stop();
        if (thread.joinable()) thread.join();
    }
};

json fetch(const std::string& url) {
    ToolRegistry reg;
    WebTools::registerAll(reg);
    return reg.executeTool("web_fetch", {{"url", url}});
}

}  // namespace

// ---- URL case -------------------------------------------------------------

TEST(WebRequestsTest, NativeClientsCannotRaiseTheTransferCapsOrDisableTheInterval) {
    WebRequestLimits limits;
    EXPECT_EQ(limits.interval, std::chrono::seconds(1));
    EXPECT_EQ(limits.timeout, std::chrono::seconds(30));
    EXPECT_EQ(limits.maxDownloadBytes, 100u * 1024u * 1024u);
    limits.timeout += std::chrono::milliseconds(1);
    EXPECT_THROW(WebRequests{limits}, std::invalid_argument);
    limits = {};
    ++limits.maxDownloadBytes;
    EXPECT_THROW(WebRequests{limits}, std::invalid_argument);
    limits = {};
    limits.interval = std::chrono::milliseconds(0);
    EXPECT_THROW(WebRequests{limits}, std::invalid_argument);
}

TEST(WebRequestsTest, FetchDownloadAndRedirectsShareOneHostIntervalWithinAChat) {
    namespace fs = std::filesystem;
    AllowPrivateFetch allow;
    LocalServer page;
    page.srv.Get("/data", [](const auto&, auto& res) { res.set_content("data", "text/plain"); });
    page.srv.Get("/start", [](const auto&, auto& res) { res.set_redirect("/data"); });
    page.start();
    const auto url = "http" + page.at("/data");
    const auto path = fs::canonical(fs::temp_directory_path()) / ("gaia-capped-" + std::to_string(page.port) + ".txt");
    ASSERT_FALSE(fs::exists(path));
    WebRequestLimits limits;
    limits.timeout = std::chrono::milliseconds(1000);
    limits.interval = std::chrono::seconds(30);
    ToolRegistry chat;
    auto requests = std::make_shared<WebRequests>(limits);
    chat.registerTool(WebTools::webFetch(std::make_shared<WebPageCache>(), requests));
    chat.registerTool(WebTools::downloadFile([](const std::string&) { return std::string(); }, requests));
    chat.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    auto read = [&] { return chat.executeTool("web_fetch", {{"url", url}}); };
    ASSERT_EQ(read().value("status", ""), "success");
    EXPECT_TRUE(read().value("from_cache", false));
    const auto denied = chat.executeTool("download_file", {{"url", url}, {"path", path.u8string()}});
    EXPECT_TRUE(has(denied.value("error", ""), "time limit")) << denied.dump();
    EXPECT_FALSE(fs::exists(path));
    EXPECT_EQ(page.hits.load(), 1);

    // Another session can contact the server immediately, but the redirect
    // back to this same host would exceed that session's single deadline.
    ToolRegistry other;
    other.registerTool(WebTools::webFetch(nullptr, std::make_shared<WebRequests>(limits)));
    const auto result = other.executeTool("web_fetch", {{"url", "http" + page.at("/start")}});
    EXPECT_TRUE(has(result.value("error", ""), "redirects included")) << result.dump();
    EXPECT_EQ(result.at("contacted_urls"), json::array({"http" + page.at("/start")}));
    EXPECT_EQ(page.hits.load(), 2);
}

TEST(WebRequestsTest, ASessionCanLowerTheDeadlineOnAStreamingResponse) {
    DripServer page(5000);
    AllowPrivateFetch allow;
    WebRequestLimits limits;
    limits.timeout = std::chrono::milliseconds(600);
    ToolRegistry chat;
    chat.registerTool(WebTools::webFetch(nullptr, std::make_shared<WebRequests>(limits)));
    const auto result = chat.executeTool("web_fetch", {{"url", "http" + page.at("/drip")}});
    EXPECT_TRUE(has(result.value("error", ""), "600 ms")) << result.dump();
    EXPECT_EQ(page.hits.load(), 1);
}

TEST(WebRequestsTest, StopInterruptsAHostWaitBeforeAnotherConnection) {
    AllowPrivateFetch allow;
    LocalServer page;
    page.srv.Get("/data", [](const auto&, auto& res) { res.set_content("data", "text/plain"); });
    page.start();
    WebRequestLimits limits;
    limits.interval = std::chrono::seconds(30);
    ToolRegistry chat;
    chat.registerTool(WebTools::webFetch(nullptr, std::make_shared<WebRequests>(limits)));
    auto read = [&] { return chat.executeTool("web_fetch", {{"url", "http" + page.at("/data")}}); };
    ASSERT_EQ(read().value("status", ""), "success");
    const auto started = std::chrono::steady_clock::now();
    CommandCancelScope stop([&] { return secondsSince(started) >= 0.15; });
    const auto cancelled = read();
    EXPECT_TRUE(has(cancelled.value("error", ""), "Stopped")) << cancelled.dump();
    EXPECT_EQ(page.hits.load(), 1);
}

TEST(WebRequestsTest, InternetOffDuringAQueuedRedirectPreventsTheNextConnection) {
    AllowPrivateFetch allow;
    LocalServer page;
    page.srv.Get("/start", [](const auto&, auto& res) { res.set_redirect("/data"); });
    page.srv.Get("/data", [](const auto&, auto& res) { res.set_content("data", "text/plain"); });
    page.start();
    auto off = std::make_shared<std::atomic<bool>>(false);
    WebRequestLimits limits;
    limits.timeout = std::chrono::seconds(5);
    limits.interval = std::chrono::seconds(3);
    ToolRegistry chat;
    chat.registerTool(WebTools::webFetch(nullptr, std::make_shared<WebRequests>(limits, off)));
    std::thread toggle([&] {
        EXPECT_TRUE(testsupport::waitUntil([&] { return page.hits.load() == 1; }, "the first request"));
        std::this_thread::sleep_for(std::chrono::milliseconds(150));
        *off = true;
    });
    auto result = chat.executeTool("web_fetch", {{"url", "http" + page.at("/start")}});
    toggle.join();
    EXPECT_TRUE(has(result.value("error", ""), "Internet access is off")) << result.dump();
    EXPECT_EQ(result.at("contacted_urls"), json::array({"http" + page.at("/start")}));
    LookupCounter lookups;
    result = chat.executeTool("web_fetch", {{"url", "https://example.invalid/not-contacted"}});
    EXPECT_TRUE(has(result.value("error", ""), "Internet access is off")) << result.dump();
    EXPECT_EQ(lookups.lookups.load(), 0);
    EXPECT_EQ(page.hits.load(), 1);
}

TEST(WebRequestsTest, ConcurrentToolsShareASingleSlotForTheSameHost) {
    AllowPrivateFetch allow;
    LocalServer page;
    page.srv.Get("/data", [](const auto&, auto& res) { res.set_content("data", "text/plain"); });
    page.start();
    WebRequestLimits limits;
    limits.timeout = std::chrono::seconds(1);
    limits.interval = std::chrono::seconds(30);
    auto requests = std::make_shared<WebRequests>(limits);
    auto fetchOne = [&] {
        ToolRegistry chat;
        chat.registerTool(WebTools::webFetch(nullptr, requests));
        return chat.executeTool("web_fetch", {{"url", "http" + page.at("/data")}});
    };
    json first;
    std::thread worker([&] { first = fetchOne(); });
    const auto second = fetchOne();
    worker.join();
    EXPECT_EQ(page.hits.load(), 1);
    const bool oneWon = first.value("status", "") == "success";
    EXPECT_NE(oneWon, second.value("status", "") == "success") << first.dump() << second.dump();
    EXPECT_TRUE(has((oneWon ? second : first).value("error", ""), "time limit"));
}

TEST(WebDownload, PreservesBytesAndChecksEveryRedirectAndFinalDestination) {
    namespace fs = std::filesystem;
    AllowPrivateFetch allow;
    LocalServer page;
    const std::string data("A\0B\xff", 4);
    page.srv.Get("/data", [&](const httplib::Request&, httplib::Response& res) {
        res.set_header("Content-Disposition", "attachment; filename=other.exe");
        res.set_content(data, "application/octet-stream");
    });
    page.srv.Get("/start", [](const httplib::Request&, httplib::Response& res) { res.set_redirect("/data"); });
    page.srv.Get("/blocked", [](const httplib::Request&, httplib::Response& res) {
        res.set_redirect("http://127.0.0.1:22/data");
    });
    page.srv.Get("/partial", [](const httplib::Request&, httplib::Response& res) {
        res.status = 206;
        res.set_content("partial", "text/plain");
    });
    page.start();
    const auto dir = fs::canonical(fs::temp_directory_path()) / ("gaia-download-" + std::to_string(page.port));
    const auto target = dir / "file.bin";
    ASSERT_TRUE(fs::create_directory(dir));
    ToolRegistry reg;
    int checks = 0;
    reg.registerTool(WebTools::downloadFile([&](const std::string&) {
        ++checks;
        return std::string();
    }));
    reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    auto get = [&](const std::string& route) {
        return reg.executeTool("download_file", {{"url", "http" + page.at(route)}, {"path", target.u8string()}});
    };
    EXPECT_TRUE(get("/blocked").contains("error"));
    EXPECT_TRUE(get("/partial").contains("error"));
    EXPECT_FALSE(fs::exists(target));
    checks = 0;
    const auto result = get("/start");
    EXPECT_EQ(result.value("status", ""), "success") << result.dump();
    EXPECT_EQ(checks, 2);
    std::ifstream in(target, std::ios::binary);
    EXPECT_EQ(std::string(std::istreambuf_iterator<char>(in), {}), data);
    in.close();
    EXPECT_FALSE(fs::exists(dir / "other.exe"));
    EXPECT_EQ(std::distance(fs::directory_iterator(dir), fs::directory_iterator()), 1);
    fs::remove_all(dir);
}

TEST(WebFetchUrlCase, ALowerCaseSchemeIsFetched) {
    LocalServer page;
    page.srv.Get("/p", [](const httplib::Request&, httplib::Response& res) { res.set_content("hello page", "text/plain"); });
    page.start();
    AllowPrivateFetch allow;
    const json r = fetch("http" + page.at("/p"));
    EXPECT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(r.value("text", ""), "hello page");
}

TEST(WebFetchUrlCase, AnUpperCaseSchemeIsFetchedLikeALowerCaseOne) {
    LocalServer page;
    page.srv.Get("/p", [](const httplib::Request&, httplib::Response& res) { res.set_content("hello page", "text/plain"); });
    page.start();
    AllowPrivateFetch allow;
    for (const char* scheme : {"HTTP", "Http", "hTtP"}) {
        const json r = fetch(scheme + page.at("/p"));
        EXPECT_EQ(r.value("status", ""), "success") << scheme << ": " << r.dump();
        EXPECT_EQ(r.value("text", ""), "hello page") << scheme;
        EXPECT_FALSE(has(r.value("error", ""), "Invalid port")) << r.dump();
    }
}

TEST(WebFetchUrlCase, AnUpperCaseHostIsFetchedAndTheCaseOfThePathIsKept) {
    LocalServer page;
    page.srv.Get("/Mixed/Case", [](const httplib::Request&, httplib::Response& res) { res.set_content("kept", "text/plain"); });
    page.start();
    AllowPrivateFetch allow;
    const json r = fetch("HTTP://LOCALHOST:" + std::to_string(page.port) + "/Mixed/Case");
    EXPECT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(r.value("text", ""), "kept");
}

TEST(WebFetchUrlCase, SpacesInAUrlAreEncodedAsABrowserWouldSendThem) {
    LocalServer page;
    std::string seen;
    page.srv.Get("/issues", [&seen](const httplib::Request& req, httplib::Response& res) {
        seen = req.get_param_value("q");
        res.set_content("results", "text/plain");
    });
    page.start();
    AllowPrivateFetch allow;
    const json r = fetch(" http" + page.at("/issues?q=is%3Aissue+C++ curl_multi_setopt namespace") + " ");
    EXPECT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(seen, "is:issue C   curl_multi_setopt namespace");
}

TEST(WebFetchUrlCase, AnUpperCaseSchemeIsStillScreened) {
    LookupCounter counter;
    for (const char* url : {"HTTP://127.0.0.1/", "HTTPS://[::1]/", "Http://2130706433/"}) {
        const json r = fetch(url);
        EXPECT_TRUE(has(r.value("error", ""), "Refused")) << url << ": " << r.dump();
    }
    EXPECT_EQ(counter.lookups.load(), 0);
}

// ---- Time limit and Stop --------------------------------------------------

TEST(WebFetchTimeLimit, TheDefaultLimitIsThirtySeconds) { EXPECT_EQ(WebTools::kTimeLimitSec, 30); }

TEST(WebFetchTimeLimit, APageThatDripsItsBodyIsGivenUpOnWhenTheTimeLimitIsReached) {
    DripServer page(40000);
    AllowPrivateFetch allow;
    TimeLimit limit(std::chrono::milliseconds(1500));
    const auto started = std::chrono::steady_clock::now();
    const json r = fetch("http" + page.at("/drip"));
    const double took = secondsSince(started);
    EXPECT_LT(took, 3.0) << r.dump();
    EXPECT_EQ(r.value("status", ""), "error") << r.dump();
    EXPECT_TRUE(has(r.value("error", ""), "1500 ms")) << r.dump();
    EXPECT_TRUE(has(r.value("error", ""), "time limit")) << r.dump();
}

TEST(WebFetchTimeLimit, APageThatEndsInsideTheLimitIsReadWhole) {
    DripServer page(700);
    AllowPrivateFetch allow;
    TimeLimit limit(std::chrono::milliseconds(3000));
    const json r = fetch("http" + page.at("/drip"));
    EXPECT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_GE(r.value("text", "").size(), 3u);
}

TEST(WebFetchTimeLimit, APageThatRunsJustPastTheLimitIsGivenUpOn) {
    DripServer page(2200);
    AllowPrivateFetch allow;
    TimeLimit limit(std::chrono::milliseconds(1500));
    const auto started = std::chrono::steady_clock::now();
    const json r = fetch("http" + page.at("/drip"));
    EXPECT_LT(secondsSince(started), 2.2);
    EXPECT_EQ(r.value("status", ""), "error") << r.dump();
    EXPECT_TRUE(has(r.value("error", ""), "Gave up")) << r.dump();
}

TEST(WebFetchTimeLimit, ALargePageArrivingSteadilyInsideTheLimitIsRead) {
    LocalServer page;
    static constexpr size_t kChunk = 64 * 1024, kChunks = 64;  // 4 MB
    page.srv.Get("/big", [](const httplib::Request&, httplib::Response& res) {
        auto sent = std::make_shared<size_t>(0);
        res.set_chunked_content_provider("text/plain", [sent](size_t, httplib::DataSink& sink) {
            if (*sent == kChunks) {
                sink.done();
                return true;
            }
            ++*sent;
            std::this_thread::sleep_for(std::chrono::milliseconds(5));
            const std::string block(kChunk, 'a');
            return sink.write(block.data(), block.size());
        });
    });
    page.start();
    AllowPrivateFetch allow;
    TimeLimit limit(std::chrono::milliseconds(10000));
    const json r = fetch("http" + page.at("/big"));
    EXPECT_EQ(r.value("status", ""), "success") << r.dump().substr(0, 300);
    EXPECT_EQ(r.value("total_chars", 0u), kChunk * kChunks);
}

TEST(WebFetchTimeLimit, OneLimitCoversTheWholeRedirectChain) {
    LocalServer page;
    // Each hop answers in 400 ms: alone under the limit, five of them well past it.
    page.srv.Get(R"(/hop/(\d+))", [](const httplib::Request& req, httplib::Response& res) {
        std::this_thread::sleep_for(std::chrono::milliseconds(400));
        const int n = std::stoi(req.matches[1]);
        if (n >= 5) {
            res.set_content("end", "text/plain");
            return;
        }
        res.status = 302;
        res.set_header("Location", "/hop/" + std::to_string(n + 1));
    });
    page.start();
    AllowPrivateFetch allow;
    TimeLimit limit(std::chrono::milliseconds(1000));
    const auto started = std::chrono::steady_clock::now();
    WebRequestLimits limits;
    limits.interval = std::chrono::milliseconds(1);
    ToolRegistry chat;
    chat.registerTool(WebTools::webFetch(nullptr, std::make_shared<WebRequests>(limits)));
    const json r = chat.executeTool("web_fetch", {{"url", "http" + page.at("/hop/1")}});
    EXPECT_GE(page.hits.load(), 2);
    EXPECT_LT(secondsSince(started), 1.8) << r.dump();
    EXPECT_EQ(r.value("status", ""), "error") << r.dump();
    EXPECT_TRUE(has(r.value("error", ""), "redirects included")) << r.dump();
}

TEST(WebFetchTimeLimit, StopDuringADrippingFetchEndsItPromptly) {
    DripServer page(40000);
    AllowPrivateFetch allow;
    std::atomic<bool> stop{false};
    CommandCancelScope scope([&stop] { return stop.load(); });
    std::thread stopper([&stop, &page] {
        EXPECT_TRUE(testsupport::waitUntil([&] { return page.hits.load() >= 1; }, "the page to be requested"));
        stop = true;
    });
    const auto started = std::chrono::steady_clock::now();
    const json r = fetch("http" + page.at("/drip"));
    const double took = secondsSince(started);
    stopper.join();
    EXPECT_LT(took, 2.0) << r.dump();
    EXPECT_EQ(r.value("status", ""), "error") << r.dump();
    EXPECT_TRUE(has(r.value("error", ""), "Stopped")) << r.dump();
}

TEST(WebFetchTimeLimit, AFetchStartedAfterStopDoesNotConnect) {
    LocalServer page;
    page.srv.Get("/p", [](const httplib::Request&, httplib::Response& res) { res.set_content("x", "text/plain"); });
    page.start();
    AllowPrivateFetch allow;
    CommandCancelScope scope([] { return true; });
    const json r = fetch("http" + page.at("/p"));
    EXPECT_TRUE(has(r.value("error", ""), "Stopped")) << r.dump();
    EXPECT_EQ(page.hits.load(), 0);
}

TEST(WebFetchTimeLimit, ASearchEndpointThatDripsIsGivenUpOnAndBothEndpointsShareTheLimit) {
    DripServer page(40000);
    AllowPrivateFetch allow;
    const std::string endpoint = "http" + page.at("/drip");
    setEnv("GAIA_WEB_SEARCH_URL", (endpoint + "," + endpoint).c_str());
    TimeLimit limit(std::chrono::milliseconds(1500));
    ToolRegistry reg;
    WebTools::registerAll(reg);
    const auto started = std::chrono::steady_clock::now();
    const json r = reg.executeTool("web_search", {{"query", "anything"}});
    const double took = secondsSince(started);
    setEnv("GAIA_WEB_SEARCH_URL", "");
    EXPECT_LT(took, 3.0) << r.dump();
    EXPECT_EQ(r.value("status", ""), "error") << r.dump();
    EXPECT_TRUE(has(r.value("error", ""), "Gave up")) << r.dump();
}

TEST(WebFetchTimeLimit, StressManyFetchesStoppedAtOnceAllEnd) {
    DripServer page(40000);
    AllowPrivateFetch allow;
    std::atomic<bool> stop{false};
    std::vector<std::thread> threads;
    std::atomic<int> stopped{0};
    for (int i = 0; i < 8; ++i) {
        threads.emplace_back([&] {
            CommandCancelScope scope([&stop] { return stop.load(); });
            const json r = fetch("http" + page.at("/drip"));
            if (has(r.value("error", ""), "Stopped")) ++stopped;
        });
    }
    EXPECT_TRUE(testsupport::waitUntil([&] { return page.hits.load() >= 8; }, "all 8 fetches to reach the page"));
    const auto started = std::chrono::steady_clock::now();
    stop = true;
    for (auto& t : threads) t.join();
    EXPECT_LT(secondsSince(started), 3.0);
    EXPECT_EQ(stopped.load(), 8);
}

// ---- web_search rate limits ------------------------------------------------
// DuckDuckGo answers an automated search it won't serve with HTTP 202 and no results.

namespace {

const char* kOneResult =
    R"(<html><body><div class="result"><a class="result__a" href="https://example.org/a">A</a>)"
    R"(<a class="result__snippet">Snippet.</a></div></body></html>)";

/// Answers the first `limited` searches with 202 and `retryAfter` (when not empty), then one result.
struct RateLimitedSearch : LocalServer {
    RateLimitedSearch(int limited, std::string retryAfter, int status = 202) {
        srv.Post("/s", [this, limited, retryAfter, status](const httplib::Request&, httplib::Response& res) {
            if (served++ < limited) {
                res.status = status;
                if (!retryAfter.empty()) res.set_header("Retry-After", retryAfter);
                res.set_content("", "text/html");
                return;
            }
            res.set_content(kOneResult, "text/html");
        });
        start();
    }
    std::atomic<int> served{0};
};

json search(const std::string& endpoints, std::shared_ptr<SearchPatience> patience = nullptr) {
    WebTools::clearSearchCacheForTests();
    setEnv("GAIA_WEB_SEARCH_URL", endpoints.c_str());
    ToolRegistry reg;
    if (!patience) patience = std::make_shared<SearchPatience>(std::chrono::milliseconds(0));
    WebTools::registerAll(reg, nullptr, nullptr, patience);
    const json r = reg.executeTool("web_search", {{"query", "anything"}});
    setEnv("GAIA_WEB_SEARCH_URL", "");
    return r;
}

/// Tries again after `gap`, and forgets every block at both ends.
struct SearchRetryGap {
    explicit SearchRetryGap(std::chrono::milliseconds gap) {
        WebTools::setSearchRetryForTests(gap);
        WebTools::resetSearchCooldownsForTests();
    }
    ~SearchRetryGap() {
        WebTools::setSearchRetryForTests(std::chrono::milliseconds(-1));
        WebTools::resetSearchCooldownsForTests();
    }
};

}  // namespace

// DuckDuckGo blocks this PC for about five minutes at a time and names no wait.
TEST(WebSearchRateLimit, ASearchWaitsOutABlockAndSaysSo) {
    SearchRetryGap gap(std::chrono::milliseconds(60));
    RateLimitedSearch s(4, "");
    AllowPrivateFetch allow;
    std::vector<std::string> said;
    const auto patience = std::make_shared<SearchPatience>(std::chrono::seconds(20),
                                                           [&said](const std::string& m) { said.push_back(m); });
    const std::string endpoint = "http" + s.at("/s");
    const json r = search(endpoint + "," + endpoint, patience);
    EXPECT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(s.served.load(), 5) << "one request a try, not one an endpoint";
    EXPECT_GE(r.value("waited_seconds", 0), 1) << r.dump();
    ASSERT_FALSE(said.empty());
    EXPECT_TRUE(has(said[0], "DuckDuckGo is limiting searches. Trying again in ")) << said[0];
}

// The waits a person really gets, checked without spending them.
TEST(WebSearchRateLimit, ABlockThatStaysIsAskedAgainAfterOneThreeSixAndTenMinutes) {
    struct SkippedWaits {
        SkippedWaits() { reset(true); }
        ~SkippedWaits() { reset(false); }
        static void reset(bool skip) {
            WebTools::skipSearchWaitsForTests(skip);
            WebTools::resetSearchCooldownsForTests();
        }
    } skippedWaits;
    LocalServer s;
    std::mutex mu;
    std::vector<long long> askedAt;
    s.srv.Post("/s", [&](const httplib::Request&, httplib::Response& res) {
        std::lock_guard<std::mutex> lock(mu);
        askedAt.push_back(std::chrono::duration_cast<std::chrono::seconds>(WebTools::searchWaitSkippedForTests()).count());
        res.status = 202;
        res.set_content("", "text/html");
    });
    s.start();
    AllowPrivateFetch allow;
    std::vector<std::string> said;
    const auto patience = std::make_shared<SearchPatience>(SearchPatience::kDefault,
                                                           [&said](const std::string& m) { said.push_back(m); });
    const auto started = std::chrono::steady_clock::now();
    const json r = search("http" + s.at("/s"), patience);
    EXPECT_LT(secondsSince(started), 30.0) << "the waits were spent for real";
    EXPECT_EQ(r.value("status", ""), "error") << r.dump();

    std::lock_guard<std::mutex> lock(mu);
    const std::vector<long long> planned{0, 60, 180, 360, 600};
    ASSERT_EQ(askedAt.size(), planned.size()) << r.dump();
    for (size_t i = 0; i < planned.size(); ++i) {
        EXPECT_LE(askedAt[i], planned[i]) << "try " << i;
        EXPECT_GE(askedAt[i], planned[i] - 10) << "try " << i;  // real time spent on the requests counts too
    }
    // Every 15 seconds of the ten minutes, so the wait never goes quiet.
    EXPECT_GE(said.size(), 36u);
    for (const std::string& m : said) EXPECT_TRUE(has(m, "DuckDuckGo is limiting searches. Trying again in ")) << m;
}

// A person who is watching can ask again, so they get an answer after about a minute, not eleven.
TEST(WebSearchRateLimit, AWatchedSearchStopsAtTheSecondRefusalAndNamesTheKeyOnce) {
    struct SkippedWaits {
        SkippedWaits() { reset(true); }
        ~SkippedWaits() { reset(false); }
        static void reset(bool skip) {
            WebTools::skipSearchWaitsForTests(skip);
            WebTools::resetSearchCooldownsForTests();
        }
    } skippedWaits;
    RateLimitedSearch s(1000, "");
    AllowPrivateFetch allow;
    const auto patience = std::make_shared<SearchPatience>(SearchPatience::kWatched);
    const std::string endpoint = "http" + s.at("/s");
    const std::string first = search(endpoint, patience).value("error", "");
    EXPECT_EQ(s.served.load(), 2);
    EXPECT_LE(WebTools::searchWaitSkippedForTests().count(), 60 * 1000);
    EXPECT_TRUE(has(first, "the web search was refused, so nothing in it was looked up just now")) << first;
    EXPECT_TRUE(has(first, "asking again later can work")) << first;
    EXPECT_TRUE(has(first, "TAVILY_API_KEY")) << first;

    // Another search in the same turn ends at once, without asking DuckDuckGo again.
    const std::string second = search(endpoint, patience).value("error", "");
    EXPECT_EQ(s.served.load(), 2);
    EXPECT_TRUE(has(second, "the web search was refused, so nothing in it was looked up just now")) << second;
    EXPECT_FALSE(has(second, "TAVILY_API_KEY")) << second;

    // A fresh turn gets another 90 seconds, but the second refusal still asks for two minutes.
    const auto waited = WebTools::searchWaitSkippedForTests();
    patience->refill();
    const json next = search(endpoint, patience);
    EXPECT_TRUE(next.value("search_unavailable", false)) << next.dump();
    EXPECT_GT(next.value("retry_after_seconds", 0), 90);
    EXPECT_EQ(WebTools::searchWaitSkippedForTests(), waited);
    EXPECT_EQ(s.served.load(), 2);
}

// DuckDuckGo refused gaiacpp's second search when it came within 12 seconds, from a new process too.
TEST(WebSearchRateLimit, ManySearchesAreSpacedOutAcrossProcesses) {
    const auto stamp = std::chrono::steady_clock::now().time_since_epoch().count();
    const auto file = std::filesystem::temp_directory_path() / ("gaia-pace-" + std::to_string(stamp)) / "search.json";
    struct Paced {
        std::filesystem::path path;
        explicit Paced(std::filesystem::path p) : path(std::move(p)) {
            WebTools::setSearchStateFile(path.u8string());
            WebTools::setSearchIntervalForTests(std::chrono::milliseconds(400));
            WebTools::resetSearchCooldownsForTests();
        }
        ~Paced() {
            WebTools::setSearchStateFile("");
            WebTools::setSearchIntervalForTests(std::chrono::milliseconds(-1));
            WebTools::resetSearchCooldownsForTests();
            std::error_code ec;
            std::filesystem::remove_all(path.parent_path(), ec);
        }
    } paced(file);
    RateLimitedSearch s(0, "");
    AllowPrivateFetch allow;
    std::vector<std::string> said;
    const auto patience = std::make_shared<SearchPatience>(std::chrono::seconds(20),
                                                           [&said](const std::string& m) { said.push_back(m); });
    const auto started = std::chrono::steady_clock::now();
    for (int i = 0; i < 4; ++i) {
        WebTools::resetSearchCooldownsForTests();  // a new process knows only the file
        EXPECT_EQ(search("http" + s.at("/s"), patience).value("status", ""), "success");
        if (i == 0) EXPECT_TRUE(said.empty()) << "the first goes at once";
    }
    EXPECT_GE(secondsSince(started), 1.1);
    EXPECT_EQ(said.size(), 3u);
    if (!said.empty()) EXPECT_TRUE(has(said[0], "Searching in 1 s.")) << said[0];
}

TEST(WebSearchRateLimit, TheSearchesOfOneTurnShareTheWait) {
    SearchRetryGap gap(std::chrono::milliseconds(100));
    RateLimitedSearch s(1000, "");
    AllowPrivateFetch allow;
    const auto patience = std::make_shared<SearchPatience>(std::chrono::milliseconds(600));
    const std::string endpoint = "http" + s.at("/s");
    const auto started = std::chrono::steady_clock::now();
    for (int i = 0; i < 6; ++i) EXPECT_TRUE(search(endpoint, patience).value("search_unavailable", false));
    EXPECT_LT(secondsSince(started), 2.5) << "each search waited the whole time again";
    EXPECT_GE(s.served.load(), 3);
    patience->refill();
    EXPECT_EQ(patience->left, patience->total);
}

TEST(WebSearchRateLimit, A202IsRetriedAfterTheWaitRetryAfterAsks) {
    SearchRetryGap gap(std::chrono::milliseconds(0));
    RateLimitedSearch s(1, "1");
    AllowPrivateFetch allow;
    const auto started = std::chrono::steady_clock::now();
    const json r = search("http" + s.at("/s"), std::make_shared<SearchPatience>());
    const double took = secondsSince(started);
    EXPECT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(r.value("count", 0), 1) << r.dump();
    EXPECT_EQ(s.served.load(), 2);
    EXPECT_GE(took, 0.9) << "Retry-After: 1 was not waited for";
    EXPECT_LT(took, 3.0);
}

TEST(WebSearchRateLimit, ALimitThatStaysEndsWithOneClearError) {
    SearchRetryGap gap(std::chrono::milliseconds(100));
    RateLimitedSearch s(1000, "");
    AllowPrivateFetch allow;
    const json r = search("http" + s.at("/s"), std::make_shared<SearchPatience>(std::chrono::milliseconds(500)));
    EXPECT_GE(s.served.load(), 2);
    EXPECT_EQ(r.value("status", ""), "error") << r.dump();
    EXPECT_EQ(r.value("search_unavailable", false), true) << r.dump();
    EXPECT_EQ(r.value("http_status", 0), 202) << r.dump();
    const std::string error = r.value("error", "");
    EXPECT_TRUE(has(error, "Search is rate-limited")) << error;
    EXPECT_TRUE(has(error, "GAIA kept trying for ")) << error;
    EXPECT_TRUE(has(error, "Do not call web_search again now")) << error;
    EXPECT_TRUE(has(error, "web_fetch")) << error;
}

// A failure that only says "search failed" ends in "I can't answer" for facts the model knows.
TEST(WebSearchFailure, EveryFailureSaysToAnswerSettledFactsAndKeepCurrentFiguresOut) {
    WebTools::resetSearchCooldownsForTests();
    AllowPrivateFetch allow;
    auto advises = [](const json& r) {
        const std::string error = r.value("error", "");
        return r.value("status", "") == "error" && has(error, "If you know the answer and it is a settled fact") &&
               has(error, "Never give current figures");
    };
    RateLimitedSearch limited(100, "0");
    const json first = search("http" + limited.at("/s"));
    EXPECT_TRUE(advises(first)) << first.dump();
    const json coolingDown = search("http" + limited.at("/s"));
    EXPECT_TRUE(advises(coolingDown)) << coolingDown.dump();
    RateLimitedSearch broken(100, "", 500);
    const json serverError = search("http" + broken.at("/s"));
    EXPECT_TRUE(advises(serverError)) << serverError.dump();
    const json offline = search("http://no..such..host/s");
    EXPECT_TRUE(advises(offline)) << offline.dump();

    CommandCancelScope scope([] { return true; });
    const json stopped = search("http" + broken.at("/s"));
    EXPECT_EQ(stopped.value("status", ""), "error") << stopped.dump();
    EXPECT_FALSE(advises(stopped)) << "a call the user stopped needs no answer: " << stopped.dump();
    WebTools::resetSearchCooldownsForTests();
}

TEST(WebSearchRateLimit, AWaitLongerThanTheTimeLeftIsNotStarted) {
    WebTools::resetSearchCooldownsForTests();
    RateLimitedSearch s(100, "120");
    AllowPrivateFetch allow;
    const auto started = std::chrono::steady_clock::now();
    const json r = search("http" + s.at("/s"), std::make_shared<SearchPatience>(std::chrono::seconds(60)));
    EXPECT_LT(secondsSince(started), 1.5) << r.dump();
    EXPECT_EQ(s.served.load(), 1);
    EXPECT_EQ(r.value("status", ""), "error") << r.dump();
    EXPECT_EQ(r.value("retry_after_seconds", 0), 120) << r.dump();
    EXPECT_FALSE(has(r.value("error", ""), "kept trying")) << r.dump();
    WebTools::resetSearchCooldownsForTests();
}

TEST(WebSearchRateLimit, ARetryAfterDateIsHeededLikeSeconds) {
    AllowPrivateFetch allow;
    const auto dateIn = [](int seconds) {
        const std::time_t at = std::time(nullptr) + seconds;
        std::tm utc{};
        gaia::retry::gmtimeUtc(at, &utc);
        char text[64];
        std::strftime(text, sizeof text, "%a, %d %b %Y %H:%M:%S GMT", &utc);
        return std::string(text);
    };
    for (const int status : {202, 429}) {
        SCOPED_TRACE(status);
        WebTools::resetSearchCooldownsForTests();
        RateLimitedSearch s(100, dateIn(300), status);
        const json r = search("http" + s.at("/s"));
        EXPECT_EQ(s.served.load(), 1) << "a long wait is not retried: " << r.dump();
        EXPECT_GE(r.value("retry_after_seconds", 0), 280) << r.dump();
        EXPECT_LE(r.value("retry_after_seconds", 0), 300) << r.dump();
    }
    WebTools::resetSearchCooldownsForTests();
    RateLimitedSearch hours(100, dateIn(4 * 3600));
    const json r = search("http" + hours.at("/s"));
    EXPECT_EQ(r.value("retry_after_seconds", 0), 15 * 60) << "search is never left alone for longer: " << r.dump();
    WebTools::resetSearchCooldownsForTests();
}

TEST(WebSearchRateLimit, AnErrorStatusWithRetryAfterIsHeededToo) {
    WebTools::resetSearchCooldownsForTests();
    RateLimitedSearch s(100, "120", 429);
    AllowPrivateFetch allow;
    const json r = search("http" + s.at("/s"));
    EXPECT_EQ(s.served.load(), 1) << "a long wait is not retried: " << r.dump();
    EXPECT_EQ(r.value("http_status", 0), 429) << r.dump();
    EXPECT_EQ(r.value("retry_after_seconds", 0), 120) << r.dump();
    WebTools::resetSearchCooldownsForTests();
}

TEST(WebSearchRateLimit, TheNextProcessLeavesTheProviderAloneToo) {
    const auto stamp = std::chrono::steady_clock::now().time_since_epoch().count();
    const auto file = std::filesystem::temp_directory_path() / ("gaia-search-" + std::to_string(stamp)) / "search.json";
    struct StateFile {
        std::filesystem::path path;
        explicit StateFile(std::filesystem::path p) : path(std::move(p)) {
            WebTools::setSearchStateFile(path.u8string());
            WebTools::resetSearchCooldownsForTests();
        }
        ~StateFile() {
            WebTools::setSearchStateFile("");
            WebTools::resetSearchCooldownsForTests();
            std::error_code ec;
            std::filesystem::remove_all(path.parent_path(), ec);
        }
    } state(file);
    AllowPrivateFetch allow;
    RateLimitedSearch s(1, "");
    const std::string endpoint = "http" + s.at("/s");
    ASSERT_TRUE(search(endpoint).value("search_unavailable", false));
    const int sent = s.served.load();

    WebTools::resetSearchCooldownsForTests();  // a new process starts with nothing in memory
    const json next = search(endpoint);
    EXPECT_EQ(s.served.load(), sent) << "the next process asked a site that is refusing searches";
    EXPECT_GT(next.value("retry_after_seconds", 0), 10) << next.dump();

    // A wait no refusal could have set (a clock moved back) and a damaged file are passed over.
    for (const std::string& bad : {json{{"http" + s.at(""), {{"until", 99999999999LL}}}}.dump(), std::string("{cut")}) {
        std::ofstream(file, std::ios::trunc) << bad;
        WebTools::resetSearchCooldownsForTests();
        EXPECT_EQ(search(endpoint).value("status", ""), "success") << bad;
    }
}

TEST(WebSearchRateLimit, AfterASearchIsTurnedAwayTheProviderIsLeftAlone) {
    WebTools::resetSearchCooldownsForTests();
    RateLimitedSearch s(100, "0");
    AllowPrivateFetch allow;
    const std::string endpoint = "http" + s.at("/s");
    const json first = search(endpoint);
    ASSERT_EQ(first.value("search_unavailable", false), true) << first.dump();
    EXPECT_EQ(first.value("retry_after_seconds", 0), 60) << first.dump();
    EXPECT_TRUE(has(first.value("error", ""), "will not search again for about 60 seconds")) << first.dump();
    const int sent = s.served.load();

    const auto started = std::chrono::steady_clock::now();
    const json again = search(endpoint);
    EXPECT_LT(secondsSince(started), 0.5);
    EXPECT_EQ(s.served.load(), sent) << "a search during the block must not reach the provider";
    EXPECT_EQ(again.value("search_unavailable", false), true) << again.dump();
    EXPECT_GT(again.value("retry_after_seconds", 0), 0) << again.dump();
    EXPECT_TRUE(has(again.value("error", ""), "Do not call web_search again now")) << again.dump();

    WebTools::resetSearchCooldownsForTests();
    search(endpoint);
    EXPECT_GT(s.served.load(), sent) << "once the wait is over the provider is asked again";
    WebTools::resetSearchCooldownsForTests();
}

TEST(WebSearchRateLimit, ABlockOnOneProviderLeavesAnotherAlone) {
    WebTools::resetSearchCooldownsForTests();
    RateLimitedSearch blocked(100, "0");
    RateLimitedSearch fine(0, "");
    AllowPrivateFetch allow;
    search("http" + blocked.at("/s"));
    const json r = search("http" + fine.at("/s"));
    EXPECT_EQ(r.value("status", ""), "success") << r.dump();
    WebTools::resetSearchCooldownsForTests();
}

TEST(WebSearchRateLimit, StopDuringTheWaitEndsTheSearchPromptly) {
    WebTools::resetSearchCooldownsForTests();
    RateLimitedSearch s(100, "5");
    AllowPrivateFetch allow;
    std::atomic<bool> stop{false};
    CommandCancelScope scope([&stop] { return stop.load(); });
    std::thread stopper([&stop, &s] {
        EXPECT_TRUE(testsupport::waitUntil([&] { return s.served.load() >= 1; }, "the first rate-limited answer"));
        stop = true;
    });
    const auto started = std::chrono::steady_clock::now();
    const json r = search("http" + s.at("/s"), std::make_shared<SearchPatience>());
    const double took = secondsSince(started);
    stopper.join();
    EXPECT_LT(took, 2.0) << r.dump();
    EXPECT_EQ(s.served.load(), 1) << "a stopped search is not retried";
    EXPECT_TRUE(has(r.value("error", ""), "Stopped")) << r.dump();
}

// ---- web_search fallback providers and the result cache -------------------
// Another search service is asked only once DuckDuckGo turns a search away, and only one the
// user set a key or URL for. With none set, no request leaves for Tavily, Brave or SearXNG.

namespace {

/// Points GAIA_HOME at an empty folder, so no Settings > Connectors entry on this PC is read.
struct EmptyGaiaHome {
    std::filesystem::path dir;
    std::string previous;
    EmptyGaiaHome() {
        if (const char* v = std::getenv("GAIA_HOME")) previous = v;
        dir = std::filesystem::temp_directory_path() /
              ("gaia-ws-home-" + std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()));
        std::filesystem::create_directories(dir);
        setEnv("GAIA_HOME", dir.string().c_str());
    }
    ~EmptyGaiaHome() {
        setEnv("GAIA_HOME", previous.c_str());
        std::error_code ec;
        std::filesystem::remove_all(dir, ec);
    }
};

/// Stand-ins for Tavily (POST /search) and Brave Search (GET /res/v1/web/search).
struct FallbackProviders {
    std::mutex mu;
    std::string tavilyAuth, braveToken, braveQuery;
    LocalServer tavily, brave;  // after what their handlers touch, so they stop first
    FallbackProviders() {
        tavily.srv.Post("/search", [this](const httplib::Request& req, httplib::Response& res) {
            {
                std::lock_guard<std::mutex> lock(mu);
                tavilyAuth = req.get_header_value("Authorization");
            }
            res.set_content(R"({"results":[{"title":"From Tavily","url":"https://example.org/t","content":"T."}]})",
                            "application/json");
        });
        brave.srv.Get("/res/v1/web/search", [this](const httplib::Request& req, httplib::Response& res) {
            {
                std::lock_guard<std::mutex> lock(mu);
                braveToken = req.get_header_value("X-Subscription-Token");
                braveQuery = req.get_param_value("q");
            }
            res.set_content(
                R"({"web":{"results":[{"title":"From Brave","url":"https://example.org/b","description":"B."}]}})",
                "application/json");
        });
        tavily.start();
        brave.start();
        setEnv("GAIA_TAVILY_SEARCH_URL", ("http" + tavily.at("/search")).c_str());
        setEnv("GAIA_BRAVE_SEARCH_URL", ("http" + brave.at("/res/v1/web/search")).c_str());
        setEnv("TAVILY_API_KEY", "");
        setEnv("BRAVE_API_KEY", "");
        setEnv("SEARXNG_URL", "");
    }
    ~FallbackProviders() {
        for (const char* name :
             {"GAIA_TAVILY_SEARCH_URL", "GAIA_BRAVE_SEARCH_URL", "TAVILY_API_KEY", "BRAVE_API_KEY", "SEARXNG_URL"}) {
            setEnv(name, "");
        }
    }
};

}  // namespace

TEST(WebSearchFallback, WithNoKeySetNoOtherProviderIsAskedAndTheRateLimitStands) {
    WebTools::resetSearchCooldownsForTests();
    EmptyGaiaHome home;
    FallbackProviders providers;
    RateLimitedSearch ddg(100, "0");
    AllowPrivateFetch allow;
    const std::string endpoint = "http" + ddg.at("/s");

    const json first = search(endpoint);
    EXPECT_EQ(first.value("search_unavailable", false), true) << first.dump();
    EXPECT_TRUE(has(first.value("error", ""), "Search is rate-limited")) << first.dump();
    const json during = search(endpoint);
    EXPECT_EQ(during.value("search_unavailable", false), true) << during.dump();

    EXPECT_EQ(providers.tavily.hits.load(), 0) << "Tavily was asked with no key set";
    EXPECT_EQ(providers.brave.hits.load(), 0) << "Brave Search was asked with no key set";
    EXPECT_FALSE(has(first.value("error", ""), "other search providers")) << first.dump();
    WebTools::resetSearchCooldownsForTests();
}

TEST(WebSearchFallback, ATavilyKeyIsUsedOnlyAfterDuckDuckGoTurnsTheSearchAway) {
    WebTools::resetSearchCooldownsForTests();
    EmptyGaiaHome home;
    FallbackProviders providers;
    setEnv("TAVILY_API_KEY", "tvly-test");
    RateLimitedSearch fine(0, "");
    AllowPrivateFetch allow;

    const json served = search("http" + fine.at("/s"));
    EXPECT_EQ(served.value("provider", ""), "duckduckgo") << served.dump();
    EXPECT_EQ(providers.tavily.hits.load(), 0) << "Tavily is not asked while DuckDuckGo answers";

    RateLimitedSearch blocked(100, "0");
    const json r = search("http" + blocked.at("/s"));
    EXPECT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(r.value("provider", ""), "tavily") << r.dump();
    EXPECT_EQ(r.value("fallback_from", ""), "duckduckgo") << r.dump();
    ASSERT_EQ(r.value("count", 0), 1) << r.dump();
    EXPECT_EQ(r["results"][0].value("url", ""), "https://example.org/t");
    EXPECT_EQ(providers.tavily.hits.load(), 1);
    EXPECT_EQ(providers.brave.hits.load(), 0) << "Brave Search has no key";
    std::lock_guard<std::mutex> lock(providers.mu);
    EXPECT_EQ(providers.tavilyAuth, "Bearer tvly-test");
    WebTools::resetSearchCooldownsForTests();
}

TEST(WebSearchFallback, AKeyAnswersAtOnceInsteadOfWaitingForDuckDuckGosTurn) {
    WebTools::resetSearchCooldownsForTests();
    EmptyGaiaHome home;
    FallbackProviders providers;
    setEnv("TAVILY_API_KEY", "tvly-test");
    RateLimitedSearch ddg(0, "");
    AllowPrivateFetch allow;
    WebTools::setSearchIntervalForTests(std::chrono::seconds(30));
    const auto patience = std::make_shared<SearchPatience>();
    const std::string endpoint = "http" + ddg.at("/s");
    const auto started = std::chrono::steady_clock::now();
    EXPECT_EQ(search(endpoint, patience).value("provider", ""), "duckduckgo");
    EXPECT_EQ(search(endpoint, patience).value("provider", ""), "tavily");
    EXPECT_LT(secondsSince(started), 10.0);
    EXPECT_EQ(ddg.served.load(), 1);
    WebTools::setSearchIntervalForTests(std::chrono::milliseconds(-1));
    WebTools::resetSearchCooldownsForTests();
}

TEST(WebSearchFallback, ABraveKeyAnswersDuringTheWaitWithoutAskingDuckDuckGoAgain) {
    WebTools::resetSearchCooldownsForTests();
    EmptyGaiaHome home;
    FallbackProviders providers;
    RateLimitedSearch ddg(100, "0");
    AllowPrivateFetch allow;
    const std::string endpoint = "http" + ddg.at("/s");
    search(endpoint);
    const int sent = ddg.served.load();

    setEnv("BRAVE_API_KEY", "brave-test");
    setEnv("GAIA_WEB_SEARCH_URL", endpoint.c_str());
    ToolRegistry reg;
    WebTools::registerAll(reg);
    const json r = reg.executeTool("web_search", {{"query", "amd gaia"}});
    setEnv("GAIA_WEB_SEARCH_URL", "");

    EXPECT_EQ(ddg.served.load(), sent) << "DuckDuckGo was asked during its wait";
    EXPECT_EQ(r.value("provider", ""), "brave") << r.dump();
    EXPECT_EQ(r["results"][0].value("title", ""), "From Brave") << r.dump();
    std::lock_guard<std::mutex> lock(providers.mu);
    EXPECT_EQ(providers.braveToken, "brave-test");
    EXPECT_EQ(providers.braveQuery, "amd gaia");
    WebTools::resetSearchCooldownsForTests();
}

TEST(WebSearchFallback, AProviderThatFailsIsNamedInTheRateLimitError) {
    WebTools::resetSearchCooldownsForTests();
    EmptyGaiaHome home;
    FallbackProviders providers;
    setEnv("TAVILY_API_KEY", "tvly-test");
    setEnv("GAIA_TAVILY_SEARCH_URL", "http://127.0.0.1:1/search");
    RateLimitedSearch ddg(100, "0");
    AllowPrivateFetch allow;
    const json r = search("http" + ddg.at("/s"));
    EXPECT_EQ(r.value("search_unavailable", false), true) << r.dump();
    EXPECT_TRUE(has(r.value("error", ""), "Tavily")) << r.dump();
    EXPECT_TRUE(has(r.value("error", ""), "Do not call web_search again now")) << r.dump();
    WebTools::resetSearchCooldownsForTests();
}

TEST(WebSearchCache, ARepeatedQueryIsAnsweredWithoutSearchingAgain) {
    WebTools::resetSearchCooldownsForTests();
    RateLimitedSearch ddg(0, "");
    AllowPrivateFetch allow;
    setEnv("GAIA_WEB_SEARCH_URL", ("http" + ddg.at("/s")).c_str());
    ToolRegistry reg;
    WebTools::registerAll(reg);
    const json first = reg.executeTool("web_search", {{"query", "Ryzen AI"}});
    const json again = reg.executeTool("web_search", {{"query", "  ryzen ai "}});
    const json more = reg.executeTool("web_search", {{"query", "Ryzen AI"}, {"num_results", 3}});
    setEnv("GAIA_WEB_SEARCH_URL", "");

    EXPECT_EQ(first.value("status", ""), "success") << first.dump();
    EXPECT_FALSE(first.contains("from_cache")) << first.dump();
    EXPECT_EQ(again.value("from_cache", false), true) << again.dump();
    EXPECT_EQ(again.value("query", ""), "ryzen ai") << "the cached answer names the query asked";
    EXPECT_EQ(ddg.served.load(), 2) << "only a different num_results searches again";
    EXPECT_FALSE(more.contains("from_cache")) << more.dump();
    WebTools::resetSearchCooldownsForTests();
}

// ---- Address screen -------------------------------------------------------

namespace {

std::string dotted(uint32_t a) {
    return std::to_string(a >> 24) + "." + std::to_string((a >> 16) & 0xFF) + "." + std::to_string((a >> 8) & 0xFF) +
           "." + std::to_string(a & 0xFF);
}

std::string hex16(uint32_t v) {
    char buf[8];
    std::snprintf(buf, sizeof buf, "%x", v & 0xFFFF);
    return buf;
}

/// Every spelling of `a` the screen must read as `a`. The 64:ff9b:1::/48 form is left out:
/// every address in it is refused, public ones too.
std::vector<std::string> spellings(uint32_t a) {
    char buf[64];
    std::vector<std::string> out = {dotted(a), std::to_string(a)};
    std::snprintf(buf, sizeof buf, "0x%08x", a);
    out.push_back(buf);
    std::snprintf(buf, sizeof buf, "0X%X", a);
    out.push_back(buf);
    std::snprintf(buf, sizeof buf, "0%o.0%o.0%o.0%o", a >> 24, (a >> 16) & 0xFF, (a >> 8) & 0xFF, a & 0xFF);
    out.push_back(buf);
    std::snprintf(buf, sizeof buf, "%u.%u", a >> 24, a & 0xFFFFFF);
    out.push_back(buf);
    std::snprintf(buf, sizeof buf, "%u.%u.%u", a >> 24, (a >> 16) & 0xFF, a & 0xFFFF);
    out.push_back(buf);
    out.push_back(dotted(a) + ".");
    out.push_back("::" + dotted(a));                                      // IPv4-compatible
    out.push_back("::ffff:" + dotted(a));                                 // IPv4-mapped
    out.push_back("::ffff:0:" + dotted(a));                               // IPv4-translated
    out.push_back("64:ff9b::" + hex16(a >> 16) + ":" + hex16(a));         // NAT64
    out.push_back("2002:" + hex16(a >> 16) + ":" + hex16(a) + "::1");     // 6to4
    out.push_back("2001:0:4136:e378:8000:63bf:" + hex16(~a >> 16) + ":" + hex16(~a));  // Teredo
    return out;
}

const std::vector<std::pair<const char*, uint32_t>> kLocal = {
    {"loopback", 0x7F000001},     {"loopback, far end", 0x7FFFFFFE}, {"RFC1918 10/8", 0x0A010203},
    {"RFC1918 172.16/12", 0xAC100504}, {"RFC1918 192.168/16", 0xC0A80101}, {"link-local", 0xA9FE0101},
    {"metadata", 0xA9FEA9FE},     {"CGNAT 100.64/10", 0x64400001},   {"CGNAT, far end", 0x647FFFFE},
    {"this network", 0x00000000},
};

}  // namespace

TEST(WebAddressScreen, EverySpellingOfALocalAddressIsRefusedWithoutALookup) {
    LookupCounter counter;
    for (const auto& [what, a] : kLocal) {
        for (const std::string& host : spellings(a)) {
            const WebTools::HostCheck c = WebTools::checkHost(host);
            EXPECT_TRUE(c.resolved) << what << ": " << host;
            EXPECT_FALSE(c.blocked.empty()) << what << " written as " << host << " was let through";
        }
    }
    EXPECT_EQ(counter.lookups.load(), 0);
}

TEST(WebAddressScreen, EverySpellingOfAPublicAddressIsAllowedWithoutALookup) {
    LookupCounter counter;
    for (uint32_t a : {0x08080808u, 0x01010101u, 0xAC0F0001u /* 172.15.0.1 */, 0x64800001u /* 100.128.0.1 */,
                       0xA9FD0001u /* 169.253.0.1 */}) {
        for (const std::string& host : spellings(a)) {
            const WebTools::HostCheck c = WebTools::checkHost(host);
            EXPECT_TRUE(c.resolved) << host;
            EXPECT_TRUE(c.blocked.empty()) << host << " refused as " << c.blocked;
        }
    }
    const WebTools::HostCheck v6 = WebTools::checkHost("2606:4700:4700::1111");
    EXPECT_TRUE(v6.resolved && v6.blocked.empty());
    EXPECT_EQ(counter.lookups.load(), 0);
}

TEST(WebAddressScreen, ANumericHostIsConnectedToAsTheAddressItSpells) {
    EXPECT_EQ(WebTools::checkHost("134744072").address, "8.8.8.8");
    EXPECT_EQ(WebTools::checkHost("0x8.0x8.0x8.0x8").address, "8.8.8.8");
    EXPECT_EQ(WebTools::checkHost("010.010.010.010").address, "8.8.8.8");
    EXPECT_EQ(WebTools::checkHost("8.526344").address, "8.8.8.8");
}

TEST(WebAddressScreen, TheNat64LocalUsePrefixIsRefused) {
    LookupCounter counter;
    for (const char* host : {"64:ff9b:1::7f00:1", "64:ff9b:1::a00:1", "64:ff9b:1:7f00:1::", "64:ff9b:1::808:808"}) {
        EXPECT_FALSE(WebTools::checkHost(host).blocked.empty()) << host;
    }
    EXPECT_EQ(counter.lookups.load(), 0);
}

TEST(WebAddressScreen, LocalIPv6RangesAreRefused) {
    for (const char* host : {"::1", "::", "fe80::1", "fe80::1%1", "fec0::1", "fc00::1", "fd12:3456::1", "ff02::1"}) {
        EXPECT_FALSE(WebTools::checkHost(host).blocked.empty()) << host;
    }
}

TEST(WebAddressScreen, AMalformedNumberIsNotLookedUp) {
    LookupCounter counter;
    for (const char* host : {"256.1.1.1", "1.2.3.4.5", "0x1ffffffff", "4294967296", "08.1.1.1", "1.2.3.256",
                             "1.2.65536", "1..2.3", "::gg", "1:2:3:4:5:6:7:8:9"}) {
        const WebTools::HostCheck c = WebTools::checkHost(host);
        EXPECT_FALSE(c.resolved) << host;
    }
    EXPECT_EQ(counter.lookups.load(), 0);
}

TEST(WebAddressScreen, ANameThatOnlyStartsWithDigitsIsStillAName) {
    LookupCounter counter;
    (void)WebTools::checkHost("localhost");
    EXPECT_EQ(counter.lookups.load(), 1);
}

TEST(WebAddressScreen, WebFetchRefusesEverySpellingBeforeLookingUpOrConnecting) {
    LocalServer page;
    page.srv.Get("/p", [](const httplib::Request&, httplib::Response& res) { res.set_content("x", "text/plain"); });
    page.start();
    LookupCounter counter;
    const std::string port = ":" + std::to_string(page.port);
    for (const auto& [what, a] : kLocal) {
        for (const std::string& host : spellings(a)) {
            const std::string authority = host.find(':') != std::string::npos ? "[" + host + "]" : host;
            const json r = fetch("http://" + authority + port + "/p");
            EXPECT_TRUE(has(r.value("error", ""), "Refused")) << what << " " << host << ": " << r.dump();
        }
    }
    EXPECT_EQ(counter.lookups.load(), 0);
    EXPECT_EQ(page.hits.load(), 0);
}

TEST(WebAddressScreen, FuzzRandomAddressesInEverySpellingAreJudgedAsTheAddress) {
    std::mt19937 rng(20261203);
    LookupCounter counter;
    const auto isLocal = [](uint32_t a) {
        const uint32_t b0 = a >> 24, b1 = (a >> 16) & 0xFF;
        return b0 == 0 || b0 == 10 || b0 == 127 || (b0 == 169 && b1 == 254) || (b0 == 172 && (b1 & 0xF0) == 16) ||
               (b0 == 192 && b1 == 168) || (b0 == 100 && (b1 & 0xC0) == 64) || b0 >= 224;
    };
    int local = 0;
    for (int i = 0; i < 3000; ++i) {
        uint32_t a = rng();
        if (i % 2 == 0) {
            const uint32_t base = kLocal[rng() % kLocal.size()].second;
            const uint32_t mask = base >> 24 == 10 || base >> 24 == 127 || base == 0 ? 0xFFFFFF : 0xFFFF;
            a = (base & ~mask) | (a & mask);
        }
        const bool expectBlocked = isLocal(a);
        local += expectBlocked;
        const auto all = spellings(a);
        const std::string& host = all[rng() % all.size()];
        const WebTools::HostCheck c = WebTools::checkHost(host);
        ASSERT_TRUE(c.resolved) << host;
        ASSERT_EQ(!c.blocked.empty(), expectBlocked) << host << " (" << dotted(a) << ")";
    }
    EXPECT_GT(local, 1000);
    EXPECT_EQ(counter.lookups.load(), 0);
}

TEST(WebFetchTimeLimit, StopDuringASlowNameLookupEndsTheFetchPromptly) {
    // A lookup that takes 4 s, as one does against an unreachable DNS server.
    // Shared, since the abandoned lookup outlives the test.
    auto lookingUp = std::make_shared<std::atomic<bool>>(false);
    WebTools::setLookupObserverForTests([lookingUp](const std::string&) {
        *lookingUp = true;
        std::this_thread::sleep_for(std::chrono::milliseconds(4000));
    });
    std::atomic<bool> stop{false};
    CommandCancelScope scope([&stop] { return stop.load(); });
    std::thread stopper([&stop, lookingUp] {
        EXPECT_TRUE(testsupport::waitUntil([&] { return lookingUp->load(); }, "the name lookup to start"));
        stop = true;
    });
    const auto started = std::chrono::steady_clock::now();
    const json r = fetch("http://slow-lookup.invalid/");
    const double took = secondsSince(started);
    stopper.join();
    WebTools::setLookupObserverForTests(nullptr);
    EXPECT_LT(took, 2.0) << "Stop waited for the name lookup: " << r.dump();
}

TEST(WebFetchTimeLimit, ASlowNameLookupCountsAgainstTheTimeLimit) {
    WebTools::setLookupObserverForTests(
        [](const std::string&) { std::this_thread::sleep_for(std::chrono::milliseconds(4000)); });
    TimeLimit limit(std::chrono::milliseconds(1000));
    const auto started = std::chrono::steady_clock::now();
    const json r = fetch("http://slow-lookup.invalid/");
    const double took = secondsSince(started);
    WebTools::setLookupObserverForTests(nullptr);
    EXPECT_LT(took, 2.5) << "a 1 s limit ran " << took << " s: " << r.dump();
    EXPECT_NE(r.value("error", "").find("Gave up on"), std::string::npos) << r.dump();
}

TEST(WebFetchTimeLimit, ALookupLeftBehindFinishesSafelyAndTheNextOneStillWorks) {
    std::atomic<int> finished{0};
    WebTools::setLookupObserverForTests([&finished](const std::string&) {
        std::this_thread::sleep_for(std::chrono::milliseconds(100));
        ++finished;
    });
    constexpr int kCalls = 64;
    for (int i = 0; i < kCalls; ++i) {
        const WebTools::HostCheck c = WebTools::checkHost("localhost", [] { return true; });
        EXPECT_FALSE(c.resolved);
    }
    EXPECT_TRUE(testsupport::waitUntil([&] { return finished.load() == kCalls; }, "every abandoned lookup to finish"));
    WebTools::setLookupObserverForTests(nullptr);

    const WebTools::HostCheck c = WebTools::checkHost("localhost");
    EXPECT_TRUE(c.resolved);
    EXPECT_FALSE(c.blocked.empty());
}

// ---- GAIA_WEB_ALLOWED_HOSTS ------------------------------------------------
// The Python agent's rule: a host named there may reach loopback, and nothing else changes.

namespace {

struct AllowedHosts {
    explicit AllowedHosts(const char* v) { setEnv("GAIA_WEB_ALLOWED_HOSTS", v); }
    ~AllowedHosts() { setEnv("GAIA_WEB_ALLOWED_HOSTS", ""); }
};

bool refused(const json& r) { return r.value("status", "") == "error" && has(r.value("error", ""), "Refused"); }

}  // namespace

TEST(WebAllowedHosts, AListedHostIsFetchedOnLoopback) {
    LocalServer page;
    page.srv.Get("/p", [](const httplib::Request&, httplib::Response& res) { res.set_content("fixture page", "text/plain"); });
    page.start();
    AllowedHosts allowed("127.0.0.1");
    const json r = fetch("http" + page.at("/p"));
    EXPECT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(r.value("text", ""), "fixture page");
    EXPECT_EQ(page.hits.load(), 1);
}

TEST(WebAllowedHosts, EntriesAreTrimmedAndMatchedOneByOne) {
    LocalServer page;
    page.srv.Get("/p", [](const httplib::Request&, httplib::Response& res) { res.set_content("ok", "text/plain"); });
    page.start();
    AllowedHosts allowed(" example.test ,\t127.0.0.1 , ");
    const json r = fetch("http" + page.at("/p"));
    EXPECT_EQ(r.value("status", ""), "success") << r.dump();
}

TEST(WebAllowedHosts, AnUnlistedHostOnLoopbackIsStillRefused) {
    LocalServer page;
    page.srv.Get("/p", [](const httplib::Request&, httplib::Response& res) { res.set_content("x", "text/plain"); });
    page.start();
    const std::string port = std::to_string(page.port);
    // Matched as written: the address another spelling or name reaches does not count.
    for (const char* list : {"localhost", "127.0.0.2", "127.0.0.10", "127.0.0.1.nip.io", "2130706433"}) {
        AllowedHosts allowed(list);
        const json r = fetch("http://127.0.0.1:" + port + "/p");
        EXPECT_TRUE(refused(r)) << list << ": " << r.dump();
    }
    {
        AllowedHosts allowed("127.0.0.1");
        for (const std::string& url : {"http://127.1:" + port + "/p", "http://2130706433:" + port + "/p",
                                       "http://[::1]:" + port + "/p", "http://localhost:" + port + "/p"}) {
            EXPECT_TRUE(refused(fetch(url))) << url;
        }
    }
    EXPECT_EQ(page.hits.load(), 0);
}

TEST(WebAllowedHosts, EmptyOrBlankValuesAllowNothing) {
    LocalServer page;
    page.srv.Get("/p", [](const httplib::Request&, httplib::Response& res) { res.set_content("x", "text/plain"); });
    page.start();
    for (const char* list : {"", " ", ",", " , ,\t", "*", "0.0.0.0"}) {
        AllowedHosts allowed(list);
        const json r = fetch("http" + page.at("/p"));
        EXPECT_TRUE(refused(r)) << "'" << list << "': " << r.dump();
    }
    EXPECT_EQ(page.hits.load(), 0);
}

TEST(WebAllowedHosts, AListedHostOnAPrivateLinkLocalOrMetadataAddressIsStillRefused) {
    LookupCounter counter;
    const char* hosts[] = {"10.0.0.1", "192.168.1.1", "172.16.0.1", "100.64.0.1", "169.254.169.254", "0.0.0.0",
                           "fe80::1", "fd00::1", "::ffff:10.0.0.1", "::ffff:169.254.169.254", "64:ff9b::a9fe:a9fe"};
    std::string list;
    for (const char* h : hosts) list += std::string(list.empty() ? "" : ",") + h;
    AllowedHosts allowed(list.c_str());
    for (const char* h : hosts) {
        const std::string host(h);
        const std::string authority = host.find(':') != std::string::npos ? "[" + host + "]" : host;
        const json r = fetch("http://" + authority + "/latest/meta-data/");
        EXPECT_TRUE(refused(r)) << host << ": " << r.dump();
        EXPECT_FALSE(WebTools::checkHost(host, {}, true).blocked.empty()) << host;
    }
    EXPECT_EQ(counter.lookups.load(), 0);
}

TEST(WebAllowedHosts, OnlyLoopbackIsLetThroughByTheScreen) {
    for (const char* host : {"127.0.0.1", "127.255.255.254", "::1", "localhost"}) {
        const WebTools::HostCheck open = WebTools::checkHost(host, {}, true);
        EXPECT_TRUE(open.resolved) << host;
        EXPECT_TRUE(open.blocked.empty()) << host << " refused as " << open.blocked;
        EXPECT_FALSE(WebTools::checkHost(host).blocked.empty()) << host << " passed without being listed";
    }
}

TEST(WebAllowedHosts, ARedirectFromAnAllowedHostToABlockedAddressIsRefused) {
    LocalServer page;
    page.srv.Get("/p", [](const httplib::Request&, httplib::Response& res) { res.set_content("landed", "text/plain"); });
    page.srv.Get("/to-self", [](const httplib::Request&, httplib::Response& res) { res.set_redirect("/p"); });
    page.srv.Get("/to-metadata", [](const httplib::Request&, httplib::Response& res) {
        res.set_redirect("http://169.254.169.254/latest/meta-data/");
    });
    page.srv.Get("/to-private", [](const httplib::Request&, httplib::Response& res) {
        res.set_redirect("http://10.0.0.1/admin");
    });
    page.srv.Get("/to-unlisted-name", [&page](const httplib::Request&, httplib::Response& res) {
        res.set_redirect("http://localhost:" + std::to_string(page.port) + "/p");
    });
    page.start();
    AllowedHosts allowed("127.0.0.1");

    const json self = fetch("http" + page.at("/to-self"));
    EXPECT_EQ(self.value("text", ""), "landed") << self.dump();
    for (const char* path : {"/to-metadata", "/to-private", "/to-unlisted-name"}) {
        const std::string source = "http" + page.at(path);
        const int before = page.hits.load();
        const json r = fetch(source);
        EXPECT_TRUE(refused(r)) << path << ": " << r.dump();
        ASSERT_TRUE(r.contains("contacted_urls")) << r.dump();
        EXPECT_EQ(r["contacted_urls"], json::array({source})) << r.dump();
        EXPECT_EQ(page.hits.load(), before + 1) << path << ": only the redirect itself was served";
    }
}

TEST(WebFetchRedirects, ReportsEveryContactedUrlInOrder) {
    LocalServer page;
    page.srv.Get("/start", [](const httplib::Request&, httplib::Response& res) { res.set_redirect("/middle?step=1"); });
    page.srv.Get("/middle", [](const httplib::Request&, httplib::Response& res) { res.set_redirect("/finish"); });
    page.srv.Get("/finish", [](const httplib::Request&, httplib::Response& res) { res.set_content("landed", "text/plain"); });
    page.start();
    AllowPrivateFetch allow;

    const std::string start = "http" + page.at("/start");
    const std::string middle = "http" + page.at("/middle?step=1");
    const std::string finish = "http" + page.at("/finish");
    const json r = fetch(start);

    EXPECT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(r.value("text", ""), "landed") << r.dump();
    EXPECT_EQ(r.value("url", ""), finish) << r.dump();
    ASSERT_TRUE(r.contains("contacted_urls")) << r.dump();
    EXPECT_EQ(r["contacted_urls"], json::array({start, middle, finish})) << r.dump();
}

TEST(WebAllowedHosts, ARelativeRedirectIsResolvedAgainstThePage) {
    LocalServer page;
    const auto send = [&page](const char* from, const char* to) {
        page.srv.Get(from, [to](const httplib::Request& req, httplib::Response& res) {
            if (req.params.empty()) res.set_redirect(to);
            else res.set_content(req.target, "text/plain");
        });
    };
    send("/docs/list", "?page=2");
    send("/", "?page=2");
    page.srv.Get("/docs/other", [](const httplib::Request& req, httplib::Response& res) {
        res.set_content(req.target, "text/plain");
    });
    page.srv.Get("/docs/old", [](const httplib::Request&, httplib::Response& res) { res.set_redirect("other?x=1"); });
    page.srv.Get("/docs/swap", [](const httplib::Request& req, httplib::Response& res) {
        if (req.has_param("a")) res.set_redirect("?b=2");
        else res.set_content(req.target, "text/plain");
    });
    page.start();
    AllowedHosts allowed("127.0.0.1");
    for (const auto& [from, landed] : std::vector<std::pair<std::string, std::string>>{
             {"/docs/list", "/docs/list?page=2"}, {"/", "/?page=2"}, {"/docs/old", "/docs/other?x=1"},
             {"/docs/swap?a=1", "/docs/swap?b=2"}}) {
        const json r = fetch("http" + page.at(from));
        EXPECT_EQ(r.value("text", ""), landed) << from << ": " << r.dump();
    }
}

TEST(WebAllowedHosts, WebSearchReachesAListedLoopbackEndpointAndRefusesAnUnlistedOne) {
    LocalServer page;
    page.srv.Post("/html/", [](const httplib::Request&, httplib::Response& res) {
        res.set_content("<html><body>no results</body></html>", "text/html");
    });
    page.start();
    setEnv("GAIA_WEB_SEARCH_URL", ("http" + page.at("/html/")).c_str());
    ToolRegistry reg;
    WebTools::registerAll(reg);
    {
        AllowedHosts allowed("");
        const json r = reg.executeTool("web_search", {{"query", "anything"}});
        EXPECT_TRUE(refused(r)) << r.dump();
        EXPECT_EQ(page.hits.load(), 0);
    }
    {
        AllowedHosts allowed("127.0.0.1");
        const json r = reg.executeTool("web_search", {{"query", "anything"}});
        EXPECT_FALSE(refused(r)) << r.dump();
        EXPECT_GE(page.hits.load(), 1);
    }
    setEnv("GAIA_WEB_SEARCH_URL", "");
}

TEST(WebAllowedHosts, OpenUrlOpensAListedLoopbackHostAndRefusesTheRest) {
    std::vector<std::string> opened;
    ToolRegistry reg;
    reg.registerTool(WebTools::openUrl([&](const std::string& url) {
        opened.push_back(url);
        return true;
    }));
    reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    AllowedHosts allowed("127.0.0.1,169.254.169.254");
    EXPECT_EQ(reg.executeTool("open_url", {{"url", "http://127.0.0.1:4200/"}}).value("status", ""), "success");
    for (const char* url : {"http://169.254.169.254/", "http://[::1]:4200/", "http://10.0.0.1/"}) {
        EXPECT_TRUE(refused(reg.executeTool("open_url", {{"url", url}}))) << url;
    }
    ASSERT_EQ(opened.size(), 1u);
    EXPECT_EQ(opened[0], "http://127.0.0.1:4200/");
}

// ---- Ranges, ports and the private opt-in, as the Python agent has them ----

namespace {

// open_url with a browser that only records: the URL is screened and nothing is contacted.
struct RecordingBrowser {
    std::vector<std::string> opened;
    ToolRegistry reg;
    RecordingBrowser() {
        reg.registerTool(WebTools::openUrl([this](const std::string& url) {
            opened.push_back(url);
            return true;
        }));
        reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    }
    // The refusal for `url`, or "" when it would have been opened.
    std::string refusal(const std::string& url) {
        const json r = reg.executeTool("open_url", {{"url", url}});
        return r.value("status", "") == "error" ? r.value("error", "refused without a reason") : "";
    }
};

std::string urlFor(const std::string& address, int port = 0) {
    const std::string host = address.find(':') != std::string::npos ? "[" + address + "]" : address;
    return "http://" + host + (port ? ":" + std::to_string(port) : "") + "/";
}

json sharedWebCases() {
    std::ifstream in(std::filesystem::u8path(GAIA_REPO_FIXTURES_DIR) / "web_address_cases.json");
    if (!in) throw std::runtime_error("tests/fixtures/web_address_cases.json is missing");
    return json::parse(in);
}

}  // namespace

TEST(WebAddressScreen, BenchmarkingProtocolAndDocumentationRangesAreRefused) {
    LookupCounter counter;
    for (const char* host : {"198.18.0.1", "198.19.255.254", "192.0.0.1", "192.0.0.255", "192.0.2.1", "198.51.100.7",
                             "203.0.113.9", "2001:db8::1", "3fff::1", "100::1", "::ffff:198.18.0.1", "0xc6.0x12.0.1"}) {
        EXPECT_FALSE(WebTools::checkHost(host).blocked.empty()) << host << " was let through";
    }
    for (const char* host : {"198.17.255.255", "198.20.0.1", "192.0.1.1", "192.0.3.1", "198.51.101.1", "203.0.114.1",
                             "2001:db9::1", "3fff:1000::1", "100:0:0:1::1"}) {
        EXPECT_TRUE(WebTools::checkHost(host).blocked.empty()) << host << " was refused";
    }
    EXPECT_EQ(counter.lookups.load(), 0);
}

TEST(WebBlockedPorts, FetchAndOpenRefuseThePythonAgentsPortList) {
    LookupCounter counter;
    RecordingBrowser browser;
    AllowedHosts allowed("127.0.0.1");
    for (int port : {22, 23, 25, 445, 3306, 5432, 6379, 27017}) {
        const std::string expected = "Blocked port: " + std::to_string(port);
        for (const std::string& url : {urlFor("93.184.216.34", port), urlFor("2606:4700:4700::1111", port),
                                       "https://93.184.216.34:" + std::to_string(port) + "/a?b=1"}) {
            EXPECT_TRUE(has(browser.refusal(url), expected)) << url << ": " << browser.refusal(url);
        }
        const json fetched = fetch(urlFor("127.0.0.1", port));
        EXPECT_TRUE(has(fetched.value("error", ""), expected)) << fetched.dump();
    }
    EXPECT_TRUE(browser.opened.empty());
    EXPECT_EQ(browser.refusal(urlFor("93.184.216.34", 8080)), "");
    EXPECT_EQ(browser.refusal(urlFor("93.184.216.34", 2222)), "");
    EXPECT_EQ(counter.lookups.load(), 0);
}

TEST(WebBlockedPorts, TheOptInAndAnAllowedHostDoNotOpenABlockedPort) {
    AllowPrivateFetch optIn;
    AllowedHosts allowed("127.0.0.1");
    RecordingBrowser browser;
    EXPECT_TRUE(has(browser.refusal("http://127.0.0.1:6379/"), "Blocked port: 6379"));
    EXPECT_TRUE(has(fetch("http://127.0.0.1:22/").value("error", ""), "Blocked port: 22"));
    EXPECT_TRUE(browser.opened.empty());
}

TEST(WebBlockedPorts, ARedirectToABlockedPortIsRefused) {
    LocalServer page;
    page.srv.Get("/hop", [](const httplib::Request&, httplib::Response& res) {
        res.set_redirect("http://127.0.0.1:5432/");
    });
    page.start();
    AllowedHosts allowed("127.0.0.1");
    const json r = fetch("http" + page.at("/hop"));
    EXPECT_TRUE(has(r.value("error", ""), "Blocked port: 5432")) << r.dump();
}

TEST(WebPrivateOptIn, OpensLoopbackAndPrivateRangesButNeverLinkLocal) {
    AllowPrivateFetch optIn;
    RecordingBrowser browser;
    for (const char* address : {"127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.1", "100.64.0.1", "198.18.0.1",
                                "::1", "fd12:3456::1", "::ffff:10.0.0.1"}) {
        EXPECT_EQ(browser.refusal(urlFor(address)), "") << address;
    }
    const size_t opened = browser.opened.size();
    for (const char* address : {"169.254.169.254", "169.254.1.1", "0.0.0.0", "224.0.0.1", "240.0.0.1", "fe80::1",
                                "fec0::1", "ff02::1", "::", "::ffff:169.254.169.254", "64:ff9b::a9fe:a9fe",
                                "2852039166" /* 169.254.169.254 */}) {
        EXPECT_TRUE(has(browser.refusal(urlFor(address)), "Refused")) << address << " was opened";
    }
    EXPECT_EQ(browser.opened.size(), opened);
}

TEST(WebPrivateOptIn, ARedirectToALinkLocalAddressIsRefused) {
    LocalServer page;
    page.srv.Get("/hop", [](const httplib::Request&, httplib::Response& res) {
        res.set_redirect("http://169.254.169.254/latest/meta-data/");
    });
    page.start();
    AllowPrivateFetch optIn;
    TimeLimit limit(std::chrono::milliseconds(3000));
    const json r = fetch("http" + page.at("/hop"));
    EXPECT_TRUE(refused(r)) << r.dump();
    EXPECT_EQ(page.hits.load(), 1);
}

TEST(WebPrivateOptIn, CloudMetadataAddressesStayRefusedInEverySpelling) {
    LookupCounter counter;
    for (uint32_t a : {0xA9FEA9FEu /* 169.254.169.254 */, 0xA9FE0001u /* 169.254.0.1 */,
                       0x646464C8u /* 100.100.100.200 */, 0xA83F8110u /* 168.63.129.16 */,
                       0xC00000C0u /* 192.0.0.192 */}) {
        for (const std::string& host : spellings(a)) {
            const WebTools::HostCheck c = WebTools::checkHost(host, {}, true, true);
            EXPECT_TRUE(c.resolved) << host;
            EXPECT_FALSE(c.blocked.empty()) << dotted(a) << " written as " << host << " was let through";
        }
    }
    for (const char* host : {"fe80::1", "fe80::a9fe:a9fe", "fe80::1%1", "febf:ffff::1", "fd00:ec2::254",
                             "fd00:0ec2:0:0:0:0:0:254"}) {
        EXPECT_FALSE(WebTools::checkHost(host, {}, true, true).blocked.empty()) << host << " was let through";
    }
    // Neighbours of the metadata addresses are ordinary private or public addresses.
    for (const char* host : {"100.100.100.201", "168.63.129.17", "192.0.0.193", "fd00:ec2::253", "fd00:ec2::1:254"}) {
        EXPECT_TRUE(WebTools::checkHost(host, {}, true, true).blocked.empty()) << host << " was refused";
    }
    EXPECT_EQ(counter.lookups.load(), 0);
}

TEST(WebPrivateOptIn, FetchRefusesAMetadataAddressBeforeConnecting) {
    AllowPrivateFetch optIn;
    AllowedHosts allowed("169.254.169.254,100.100.100.200,fd00:ec2::254");
    LookupCounter counter;
    for (const char* url : {"http://169.254.169.254/latest/meta-data/", "http://100.100.100.200/latest/meta-data/",
                            "http://168.63.129.16/machine", "http://[fd00:ec2::254]/latest/meta-data/",
                            "http://[fe80::a9fe:a9fe]/"}) {
        const json r = fetch(url);
        EXPECT_TRUE(refused(r)) << url << ": " << r.dump();
    }
    EXPECT_EQ(counter.lookups.load(), 0);
}

TEST(WebPrivateOptIn, ANameForThisPCIsConnectedToAtAnAddressTheCheckSaw) {
    for (const auto& [loopback, privateRanges] : {std::pair{false, true}, std::pair{true, false}}) {
        const WebTools::HostCheck c = WebTools::checkHost("localhost", {}, loopback, privateRanges);
        ASSERT_TRUE(c.resolved);
        EXPECT_TRUE(c.blocked.empty()) << c.blocked;
        // Pinned to a literal the screen judged, so the request never looks the name up again.
        EXPECT_TRUE(c.address.rfind("127.", 0) == 0 || c.address == "::1") << c.address;
        const WebTools::HostCheck again = WebTools::checkHost(c.address, {}, loopback, privateRanges);
        EXPECT_TRUE(again.resolved && again.blocked.empty()) << c.address;
    }
}

TEST(WebPrivateOptIn, ANameForThisPCIsStillFetchedUnderTheOptIn) {
    LocalServer page;
    page.srv.Get("/p", [](const httplib::Request&, httplib::Response& res) { res.set_content("local page", "text/plain"); });
    page.start();
    AllowPrivateFetch optIn;
    LookupCounter counter;
    const json r = fetch("http://localhost:" + std::to_string(page.port) + "/p");
    EXPECT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(r.value("text", ""), "local page");
    EXPECT_EQ(counter.lookups.load(), 1);
}

TEST(WebPrivateOptIn, AnyOtherNameForLoopbackIsPinnedToo) {
    // Pinning must not hinge on the name being "localhost": rebinding works through any name.
    std::string name;
    for (const char* candidate : {"localhost.", "localhost.localdomain", "gaia-test.localhost"}) {
        const WebTools::HostCheck c = WebTools::checkHost(candidate, {}, true, false);
        if (c.resolved && c.blocked.empty() && c.address.rfind("127.", 0) == 0) {
            name = candidate;
            break;
        }
    }
    if (name.empty()) GTEST_SKIP() << "no name other than localhost resolves to 127.x on this machine";
    {
        const WebTools::HostCheck c = WebTools::checkHost(name, {}, false, true);
        ASSERT_TRUE(c.resolved) << name;
        EXPECT_TRUE(c.blocked.empty()) << c.blocked;
        EXPECT_TRUE(c.address.rfind("127.", 0) == 0) << name << " was not pinned: " << c.address;
    }
    LocalServer page;
    page.srv.Get("/p", [](const httplib::Request&, httplib::Response& res) { res.set_content("local page", "text/plain"); });
    page.start();
    AllowPrivateFetch optIn;
    LookupCounter counter;
    const json r = fetch("http://" + name + ":" + std::to_string(page.port) + "/p");
    EXPECT_EQ(r.value("status", ""), "success") << name << ": " << r.dump();
    EXPECT_EQ(counter.lookups.load(), 1) << name;
}

// tests/unit/test_guard_parity_fixtures.py holds the Python agent to the same cases.
TEST(WebAddressScreen, AgreesWithThePythonAgentOnTheSharedCases) {
    const json fixture = sharedWebCases();
    LookupCounter counter;
    int checked = 0;
    for (const auto& c : fixture["addresses"]) {
        const std::string url = urlFor(c["address"].get<std::string>());
        {
            RecordingBrowser browser;
            EXPECT_EQ(!browser.refusal(url).empty(), c["blocked"].get<bool>()) << url;
        }
        {
            AllowPrivateFetch optIn;
            RecordingBrowser browser;
            EXPECT_EQ(!browser.refusal(url).empty(), c["blocked_with_private_opt_in"].get<bool>())
                << url << " under GAIA_WEB_FETCH_ALLOW_PRIVATE=1";
        }
        ++checked;
    }
    const std::string probe = fixture["port_probe_address"].get<std::string>();
    for (const auto& c : fixture["ports"]) {
        const std::string url = urlFor(probe, c["port"].get<int>());
        for (const bool optedIn : {false, true}) {
            setEnv("GAIA_WEB_FETCH_ALLOW_PRIVATE", optedIn ? "1" : "");
            RecordingBrowser browser;
            EXPECT_EQ(!browser.refusal(url).empty(), c["blocked"].get<bool>()) << url;
        }
        setEnv("GAIA_WEB_FETCH_ALLOW_PRIVATE", "");
        ++checked;
    }
    EXPECT_GT(checked, 60);
    EXPECT_EQ(counter.lookups.load(), 0);
}

#ifdef CPPHTTPLIB_ZLIB_SUPPORT
namespace {
std::string gzipCompress(const std::string& input) {
    z_stream zs{};
    if (deflateInit2(&zs, Z_DEFAULT_COMPRESSION, Z_DEFLATED, 15 + 16, 8, Z_DEFAULT_STRATEGY) != Z_OK) {
        return {};
    }
    zs.next_in = reinterpret_cast<Bytef*>(const_cast<char*>(input.data()));
    zs.avail_in = static_cast<uInt>(input.size());
    std::string out;
    char buf[4096];
    int ret = Z_OK;
    do {
        zs.next_out = reinterpret_cast<Bytef*>(buf);
        zs.avail_out = sizeof(buf);
        ret = deflate(&zs, Z_FINISH);
        out.append(buf, sizeof(buf) - zs.avail_out);
    } while (ret == Z_OK);
    deflateEnd(&zs);
    return ret == Z_STREAM_END ? out : std::string{};
}
}  // namespace

TEST(WebFetchEncoding, AGzipEncodedPageIsDecodedAndAcceptEncodingIsAdvertised) {
    LocalServer page;
    std::string seenAcceptEncoding;
    const std::string html = "<html><body><h1>Gemini 4 Neon</h1><p>Priced at $3 per million tokens.</p></body></html>";
    const std::string gz = gzipCompress(html);
    ASSERT_FALSE(gz.empty());
    page.srv.Get("/gz", [&](const httplib::Request& req, httplib::Response& res) {
        seenAcceptEncoding = req.get_header_value("Accept-Encoding");
        res.set_header("Content-Encoding", "gzip");
        res.set_content(gz, "text/html; charset=utf-8");
    });
    page.start();
    AllowPrivateFetch allow;
    const json r = fetch("http" + page.at("/gz"));
    EXPECT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_TRUE(has(r.value("text", ""), "Gemini 4 Neon")) << r.dump();
    EXPECT_TRUE(has(r.value("text", ""), "$3 per million tokens")) << r.dump();
    EXPECT_TRUE(has(seenAcceptEncoding, "gzip")) << "got Accept-Encoding=" << seenAcceptEncoding;
}
#endif

TEST(WebFetchFind, AMultiWordFindMissFallsBackToMatchingKeywords) {
    LocalServer page;
    const std::string filler(2500, 'x');
    const std::string body =
        "Overview section " + filler +
        " Introducing Gemini 4 Neon: flagship model priced at $3 per million input tokens with a 95% cache discount. " +
        filler + " Footer notes.";
    page.srv.Get("/blog", [&](const httplib::Request&, httplib::Response& res) {
        res.set_content(body, "text/plain");
    });
    page.start();
    AllowPrivateFetch allow;
    ToolRegistry reg;
    WebTools::registerAll(reg);
    const json r = reg.executeTool("web_fetch", {{"url", "http" + page.at("/blog")},
                                                 {"find", "model price million input tokens discount features"}});
    EXPECT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(r.value("find_fallback", ""), "keywords") << r.dump();
    EXPECT_GE(r.value("matches", 0), 1) << r.dump();
    EXPECT_TRUE(has(r.value("text", ""), "Gemini 4 Neon")) << r.dump();
    EXPECT_TRUE(has(r.value("text", ""), "$3 per million input tokens")) << r.dump();

    // A single missing word still reports 0 matches with empty text.
    const json miss = reg.executeTool("web_fetch", {{"url", "http" + page.at("/blog")}, {"find", "teapot"}});
    EXPECT_EQ(miss.value("status", ""), "success") << miss.dump();
    EXPECT_EQ(miss.value("matches", -1), 0) << miss.dump();
    EXPECT_EQ(miss.value("text", "nonempty"), "") << miss.dump();
}

// ---- the 8 MB download cap -------------------------------------------------
// A page or search reply cut at the cap must say so, or the model reads the first 8 MB as the whole.

namespace {

constexpr size_t kCapBytes = 8u * 1024u * 1024u;

json fetchWith(ToolRegistry& reg, const std::string& url, json extra = json::object()) {
    extra["url"] = url;
    return reg.executeTool("web_fetch", extra);
}

}  // namespace

TEST(WebFetchSizeCap, APageOverTheCapIsReportedAsCutOnEveryRead) {
    LocalServer page;
    const std::string body(kCapBytes + 4096, 'a');
    page.srv.Get("/huge", [&](const httplib::Request&, httplib::Response& res) { res.set_content(body, "text/plain"); });
    page.start();
    AllowPrivateFetch allow;
    ToolRegistry reg;
    WebTools::registerAll(reg);
    const std::string url = "http" + page.at("/huge");

    const json first = fetchWith(reg, url);
    ASSERT_EQ(first.value("status", ""), "success") << first.dump().substr(0, 300);
    EXPECT_EQ(first.value("total_chars", 0u), kCapBytes);
    EXPECT_TRUE(first.value("truncated", false));
    EXPECT_TRUE(has(first.value("note", ""), "cut at 8 MB")) << first.value("note", "");

    // The last window of the kept text has nothing after it, yet the page is still incomplete.
    const json last = fetchWith(reg, url, {{"offset", kCapBytes - 100}});
    EXPECT_TRUE(last.value("truncated", false)) << last.value("note", "");
    EXPECT_FALSE(last.contains("next_offset"));
    EXPECT_TRUE(has(last.value("note", ""), "cut at 8 MB")) << last.value("note", "");

    const json miss = fetchWith(reg, url, {{"find", "teapot"}});
    EXPECT_EQ(miss.value("matches", -1), 0);
    EXPECT_TRUE(has(miss.value("note", ""), "cut at 8 MB")) << miss.value("note", "");

    const json past = fetchWith(reg, url, {{"offset", kCapBytes + 10}});
    EXPECT_EQ(past.value("status", ""), "error");
    EXPECT_TRUE(has(past.value("error", ""), "cut at 8 MB")) << past.value("error", "");
}

TEST(WebFetchSizeCap, APageExactlyAtTheCapIsNotReportedAsCut) {
    LocalServer page;
    const std::string body(kCapBytes, 'a');
    page.srv.Get("/full", [&](const httplib::Request&, httplib::Response& res) { res.set_content(body, "text/plain"); });
    page.start();
    AllowPrivateFetch allow;
    ToolRegistry reg;
    WebTools::registerAll(reg);
    const json last = fetchWith(reg, "http" + page.at("/full"), {{"offset", kCapBytes - 100}});
    ASSERT_EQ(last.value("status", ""), "success") << last.dump().substr(0, 300);
    EXPECT_EQ(last.value("total_chars", 0u), kCapBytes);
    EXPECT_FALSE(last.value("truncated", true)) << last.value("note", "");
    EXPECT_FALSE(has(last.value("note", ""), "8 MB"));
}

TEST(WebSearchSizeCap, ADuckDuckGoReplyOverTheCapKeepsItsResultsAndSaysItWasCut) {
    WebTools::resetSearchCooldownsForTests();
    LocalServer ddg;
    const std::string reply = std::string(kOneResult) + std::string(kCapBytes, ' ');
    ddg.srv.Post("/s", [&](const httplib::Request&, httplib::Response& res) { res.set_content(reply, "text/html"); });
    ddg.start();
    AllowPrivateFetch allow;
    const json r = search("http" + ddg.at("/s"));
    ASSERT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(r.value("count", 0), 1);
    EXPECT_TRUE(r.value("truncated", false));
    EXPECT_TRUE(has(r.value("note", ""), "cut at 8 MB")) << r.value("note", "");
    WebTools::resetSearchCooldownsForTests();
}

TEST(WebSearchSizeCap, ADuckDuckGoReplyUnderTheCapIsNotMarkedCut) {
    WebTools::resetSearchCooldownsForTests();
    RateLimitedSearch fine(0, "");
    AllowPrivateFetch allow;
    const json r = search("http" + fine.at("/s"));
    ASSERT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_FALSE(r.contains("truncated")) << r.dump();
    WebTools::resetSearchCooldownsForTests();
}

TEST(WebSearchSizeCap, AnOversizedFallbackReplyIsNamedAsTooLargeNotAsNonResults) {
    WebTools::resetSearchCooldownsForTests();
    EmptyGaiaHome home;
    FallbackProviders providers;
    LocalServer huge;
    const std::string reply = R"({"results":[)" + std::string(kCapBytes, ' ') + "]}";
    huge.srv.Post("/search", [&](const httplib::Request&, httplib::Response& res) {
        res.set_content(reply, "application/json");
    });
    huge.start();
    setEnv("TAVILY_API_KEY", "tvly-test");
    setEnv("GAIA_TAVILY_SEARCH_URL", ("http" + huge.at("/search")).c_str());
    RateLimitedSearch ddg(100, "0");
    AllowPrivateFetch allow;
    const json r = search("http" + ddg.at("/s"));
    EXPECT_EQ(r.value("search_unavailable", false), true) << r.dump();
    EXPECT_TRUE(has(r.value("error", ""), "over 8 MB")) << r.value("error", "");
    EXPECT_FALSE(has(r.value("error", ""), "isn't search results")) << r.value("error", "");
    WebTools::resetSearchCooldownsForTests();
}

// ---- replies that are not plain UTF-8 pages ---------------------------------

namespace {

json fetchReply(const std::string& body, const char* type) {
    LocalServer page;
    page.srv.Get("/f", [&](const httplib::Request&, httplib::Response& res) { res.set_content(body, type); });
    page.start();
    AllowPrivateFetch allow;
    return fetch("http" + page.at("/f"));
}

std::string fixtureFile(const char* rel) {
    std::ifstream in(std::filesystem::path(GAIA_REPO_FIXTURES_DIR) / rel, std::ios::binary);
    EXPECT_TRUE(in) << rel;
    return std::string(std::istreambuf_iterator<char>(in), {});
}

}  // namespace

TEST(WebFetchContent, AnImageIsAnErrorThatSaysWhatItIs) {
    const std::string png("\x89PNG\r\n\x1a\n\0\0\0\rIHDR\0\0\1\0", 20);
    for (const char* type : {"image/png", "application/octet-stream", "text/plain"}) {
        const json r = fetchReply(png, type);
        EXPECT_EQ(r.value("status", ""), "error") << type << ": " << r.dump();
        EXPECT_TRUE(has(r.value("error", ""), "is not text")) << r.dump();
        EXPECT_TRUE(has(r.value("error", ""), type)) << r.dump();
    }
}

TEST(WebFetchContent, APdfIsReadAsItsText) {
    const std::string pdf = fixtureFile("gaia/tiers_documents/northwind_annual_report.pdf");
    for (const char* type : {"application/pdf", "application/octet-stream"}) {
        const json r = fetchReply(pdf, type);
        EXPECT_EQ(r.value("status", ""), "success") << r.dump();
        EXPECT_TRUE(has(r.value("text", ""), "NORTHWIND")) << r.dump();
        EXPECT_FALSE(has(r.value("text", ""), "endobj")) << type;
    }
}

TEST(WebFetchContent, APdfWithNoTextSaysSo) {
    const json scan = fetchReply(fixtureFile("gaia/tiers_documents/scanned_invoice.pdf"), "application/pdf");
    EXPECT_EQ(scan.value("status", ""), "error") << scan.dump();
    EXPECT_TRUE(has(scan.value("error", ""), "no text in it")) << scan.dump();
    const json broken = fetchReply("%PDF-1.4\nnothing else", "application/pdf");
    EXPECT_EQ(broken.value("status", ""), "error") << broken.dump();
    EXPECT_TRUE(has(broken.value("error", ""), "could not be read")) << broken.dump();
}

TEST(WebFetchContent, APdfWithADamagedPageNamesIt) {
    const json r = fetchReply(gaia::test::pdfWithDamagedPages(4, {3}, {}, {}, {2}), "application/pdf");
    EXPECT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_TRUE(has(r.value("text", ""), "Marker4.")) << r.dump();
    EXPECT_TRUE(has(r.value("text", ""), "Marker2.")) << r.dump();
    EXPECT_TRUE(has(r.value("note", ""), "page 3 is damaged")) << r.dump();
    EXPECT_TRUE(has(r.value("note", ""), "page 2 is damaged and only partly read")) << r.dump();
    const json rest = fetchReply(gaia::test::pdfWithDamagedPages(2, {1}, {}, {2}), "application/pdf");
    EXPECT_EQ(rest.value("status", ""), "error") << rest.dump();
    EXPECT_FALSE(has(rest.value("error", ""), "scan")) << rest.dump();
}

TEST(WebFetchContent, AWesternPageIsDecodedAndAUtf8OneIsLeftAlone) {
    const json legacy = fetchReply("<p>Le caf\xE9 fran\xE7" "ais est ouvert toute l'ann\xE9" "e</p>", "text/html; charset=ISO-8859-1");
    EXPECT_TRUE(has(legacy.value("text", ""), "caf\xC3\xA9 fran\xC3\xA7" "ais")) << legacy.dump(-1, ' ', false, json::error_handler_t::replace);
    const json utf8 = fetchReply("<p>caf\xC3\xA9</p>", "text/html; charset=ISO-8859-1");
    EXPECT_EQ(utf8.value("text", ""), "caf\xC3\xA9\n") << "the header is wrong about this page";
    EXPECT_EQ(fetchReply("<svg><text>hi</text></svg>", "image/svg+xml").value("status", ""), "success");
}

#ifdef __linux__
TEST(OpenUrlLinux, TheBrowserIsLeftRunning) {
    const std::filesystem::path dir =
        std::filesystem::temp_directory_path() / ("gaia-xdg-" + std::to_string(std::random_device{}()));
    std::filesystem::create_directories(dir);
    const std::filesystem::path opener = dir / "xdg-open";
    std::ofstream(opener) << "#!/bin/sh\necho \"$$ $1\" > '" << (dir / "seen").string() << "'\nexec sleep 60\n";
    std::filesystem::permissions(opener, std::filesystem::perms::owner_all);
    const std::string path = std::getenv("PATH") ? std::getenv("PATH") : "";
    setEnv("PATH", (dir.string() + ":" + path).c_str());
    AllowPrivateFetch allow;
    const std::string url = "http://127.0.0.1:8080/a?b=1&c='2'";
    const auto started = std::chrono::steady_clock::now();
    const json r = WebTools::openUrl().callback({{"url", url}});
    const double took = secondsSince(started);
    setEnv("PATH", path.c_str());
    EXPECT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_LT(took, 8.0);
    int pid = 0;
    std::string seen;
    std::ifstream(dir / "seen") >> pid >> seen;
    EXPECT_EQ(seen, url);
    ASSERT_GT(pid, 0);
    EXPECT_EQ(::kill(pid, 0), 0) << "the browser was closed";
    ::kill(pid, SIGKILL);

    std::ofstream(opener, std::ios::trunc) << "#!/bin/sh\nexit 3\n";
    setEnv("PATH", (dir.string() + ":" + path).c_str());
    const json none = WebTools::openUrl().callback({{"url", url}});
    setEnv("PATH", path.c_str());
    EXPECT_EQ(none.value("status", ""), "error") << none.dump();
    std::error_code ec;
    std::filesystem::remove_all(dir, ec);
}
#endif
