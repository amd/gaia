// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// web_search resilience: retry with jittered exponential backoff, Retry-After
// handling, process-wide cooldown gate, short-TTL result cache, fallback search
// providers, and Agent rate-limit recovery guidance.

#include <gtest/gtest.h>

#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include <httplib.h>

#include <gaia/agent.h>
#include <gaia/keyring.h>
#include <gaia/process.h>
#include <gaia/tool_registry.h>
#include <gaia/web_tools.h>

#include "support/mock_llm_server.h"

using namespace gaia;

namespace {

bool has(const std::string& hay, const std::string& needle) { return hay.find(needle) != std::string::npos; }

double msSince(std::chrono::steady_clock::time_point t) {
    return std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t).count();
}

void setEnvVar(const char* name, const char* value) {
#ifdef _WIN32
    _putenv_s(name, value ? value : "");
#else
    if (value && *value) setenv(name, value, 1);
    else unsetenv(name);
#endif
}

struct ScopedEnv {
    std::string name;
    std::string prev;
    bool hadPrev = false;

    ScopedEnv(const char* n, const std::string& value) : name(n) {
        if (const char* p = std::getenv(n)) {
            prev = p;
            hadPrev = true;
        }
        setEnvVar(name.c_str(), value.c_str());
    }
    ~ScopedEnv() {
        if (hadPrev) setEnvVar(name.c_str(), prev.c_str());
        else setEnvVar(name.c_str(), "");
    }
};

struct TempConfigDir {
    std::filesystem::path dir;

    TempConfigDir() {
        static std::atomic<int> counter{0};
        const auto nonce = std::chrono::steady_clock::now().time_since_epoch().count();
        dir = std::filesystem::temp_directory_path() /
              ("gaia_web_search_cfg_" + std::to_string(nonce) + "_" + std::to_string(++counter));
        std::filesystem::create_directories(dir);
    }
    ~TempConfigDir() {
        std::error_code ec;
        std::filesystem::remove_all(dir, ec);
    }
    std::string path() const { return dir.string(); }
};

struct SearchResilienceScope {
    TempConfigDir isolatedConfigDir;
    ScopedEnv configDirEnv{"GAIA_CONFIG_DIR", isolatedConfigDir.path()};
    ScopedEnv allowPrivate{"GAIA_WEB_FETCH_ALLOW_PRIVATE", "1"};
    ScopedEnv clearTavily{"TAVILY_API_KEY", ""};
    ScopedEnv clearTavilyUrl{"GAIA_TAVILY_SEARCH_URL", ""};
    ScopedEnv clearBrave{"BRAVE_API_KEY", ""};
    ScopedEnv clearBraveUrl{"GAIA_BRAVE_SEARCH_URL", ""};
    ScopedEnv clearFallback{"GAIA_WEB_SEARCH_FALLBACK_URL", ""};
    ScopedEnv clearSearx{"SEARXNG_URL", ""};

    explicit SearchResilienceScope(WebTools::SearchPolicy policy) {
        WebTools::resetSearchStateForTests();
        WebTools::setSearchPolicyForTests(policy);
    }
    ~SearchResilienceScope() {
        WebTools::setSearchPolicyForTests(std::nullopt);
        WebTools::resetSearchStateForTests();
    }
};

WebTools::SearchPolicy fastPolicy() {
    WebTools::SearchPolicy p;
    p.maxAttempts = 3;
    p.minInterval = std::chrono::milliseconds(0);
    p.burstLimit = 0;
    p.burstWindow = std::chrono::milliseconds(0);
    p.backoffBase = std::chrono::milliseconds(40);
    p.backoffCap = std::chrono::milliseconds(500);
    p.jitter = false;
    p.cacheTtl = std::chrono::milliseconds(300000);
    p.cacheMaxEntries = 64;
    return p;
}

struct MockSearchServer {
    httplib::Server srv;
    std::thread thread;
    int port = 0;

    void start() {
        port = srv.bind_to_any_port("127.0.0.1");
        ASSERT_GT(port, 0);
        thread = std::thread([this] { srv.listen_after_bind(); });
        while (!srv.is_running()) std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }

    ~MockSearchServer() {
        srv.stop();
        if (thread.joinable()) thread.join();
    }

    std::string url(const std::string& path) const {
        return "http://127.0.0.1:" + std::to_string(port) + path;
    }
};

const char* kDdgSuccessHtml = R"(<html><body>
<div class="result">
  <a class="result__a" href="https://duckduckgo.com/l/?uddg=https%3A%2F%2Famd-gaia.ai%2Fdocs">GAIA Docs</a>
  <a class="result__snippet">Official GAIA framework documentation.</a>
</div>
</body></html>)";

json runSearch(const std::string& query, int numResults = 5) {
    ToolRegistry reg;
    WebTools::registerAll(reg);
    return reg.executeTool("web_search", {{"query", query}, {"num_results", numResults}});
}

class SearchTestAgent : public Agent {
public:
    using Agent::Agent;
    void initForTest() { init(); }
    void registerTools() override {
        WebTools::registerAll(toolRegistry());
        toolRegistry().registerTool(
            "always_fail", "Always fails without rate limiting",
            [](const json&) -> json { return {{"status", "error"}, {"error", "disk full"}}; }, {});
        toolRegistry().registerTool(
            "other_api", "Always fails with rate_limited: true",
            [](const json&) -> json {
                return {{"status", "error"}, {"rate_limited", true}, {"error", "API quota exceeded"}};
            },
            {});
    }
};

AgentConfig agentCfgFor(const bench::MockLlmServer& mock, bool nativeTools = true) {
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "mock-model";
    cfg.maxSteps = 5;
    cfg.streaming = false;
    cfg.silentMode = true;
    cfg.llmRetries = 0;
    cfg.nativeToolCalls = nativeTools ? NativeToolCalls::Always : NativeToolCalls::Never;
    return cfg;
}

std::string nativeCallReply(const std::string& id, const std::string& name, const std::string& argsJson) {
    return json{
        {"id", "chatcmpl-" + id},
        {"object", "chat.completion"},
        {"choices",
         json::array({{{"index", 0},
                       {"message",
                        {{"role", "assistant"},
                         {"content", ""},
                         {"tool_calls",
                          json::array({{{"id", id},
                                        {"type", "function"},
                                        {"function", {{"name", name}, {"arguments", argsJson}}}}})}}},
                       {"finish_reason", "tool_calls"}}})},
    }
        .dump();
}

std::string answerReply(const std::string& text) {
    return json{
        {"id", "chatcmpl-ans"},
        {"object", "chat.completion"},
        {"choices",
         json::array({{{"index", 0},
                       {"message", {{"role", "assistant"}, {"content", text}}},
                       {"finish_reason", "stop"}}})},
    }
        .dump();
}

}  // namespace

// ---- Retry-After parsing ---------------------------------------------------

TEST(WebSearchResilience, ParseRetryAfterSupportsDeltaMsAndHttpDate) {
    auto delta = WebTools::parseRetryAfterSeconds("12");
    ASSERT_TRUE(delta.has_value());
    EXPECT_DOUBLE_EQ(*delta, 12.0);

    auto frac = WebTools::parseRetryAfterSeconds("1.5");
    ASSERT_TRUE(frac.has_value());
    EXPECT_NEAR(*frac, 1.5, 1e-6);

    auto ms = WebTools::parseRetryAfterSeconds("10", "2500");
    ASSERT_TRUE(ms.has_value());
    EXPECT_NEAR(*ms, 2.5, 1e-6);

    // Build an RFC 7231 IMF-fixdate ~30 seconds in the future.
    const std::time_t future = std::time(nullptr) + 30;
    std::tm gmt{};
#ifdef _WIN32
    gmtime_s(&gmt, &future);
#else
    gmtime_r(&future, &gmt);
#endif
    static constexpr const char* kDays[7] = {"Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"};
    static constexpr const char* kMons[12] = {"Jan", "Feb", "Mar", "Apr", "May", "Jun",
                                              "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"};
    char dateBuf[64];
    std::snprintf(dateBuf, sizeof dateBuf, "%s, %02d %s %04d %02d:%02d:%02d GMT",
                  kDays[gmt.tm_wday], gmt.tm_mday, kMons[gmt.tm_mon], gmt.tm_year + 1900,
                  gmt.tm_hour, gmt.tm_min, gmt.tm_sec);
    auto fromDate = WebTools::parseRetryAfterSeconds(dateBuf);
    ASSERT_TRUE(fromDate.has_value());
    EXPECT_GE(*fromDate, 25.0);
    EXPECT_LE(*fromDate, 35.0);

    auto pastDate = WebTools::parseRetryAfterSeconds("Sun, 06 Nov 1994 08:49:37 GMT");
    ASSERT_TRUE(pastDate.has_value());
    EXPECT_DOUBLE_EQ(*pastDate, 0.0);

    auto huge = WebTools::parseRetryAfterSeconds("999999999999999");
    ASSERT_TRUE(huge.has_value());
    EXPECT_DOUBLE_EQ(*huge, 86400.0);

    EXPECT_FALSE(WebTools::parseRetryAfterSeconds("").has_value());
    EXPECT_FALSE(WebTools::parseRetryAfterSeconds("not-a-date").has_value());
}

// ---- Retry + backoff + Retry-After -----------------------------------------

TEST(WebSearchResilience, RetriesWithBackoffOnHttp202AndSucceedsOnSecondAttempt) {
    MockSearchServer server;
    std::atomic<int> hits{0};
    server.srv.Post("/ddg/", [&](const httplib::Request&, httplib::Response& res) {
        if (++hits == 1) {
            res.status = 202;
            res.set_content("rate limited", "text/html");
            return;
        }
        res.status = 200;
        res.set_content(kDdgSuccessHtml, "text/html; charset=utf-8");
    });
    server.start();

    auto policy = fastPolicy();
    policy.backoffBase = std::chrono::milliseconds(80);
    SearchResilienceScope scope(policy);
    ScopedEnv searchUrl("GAIA_WEB_SEARCH_URL", server.url("/ddg/"));

    const auto started = std::chrono::steady_clock::now();
    const json r = runSearch("amd gaia");
    const double elapsed = msSince(started);

    ASSERT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(hits.load(), 2);
    EXPECT_GE(elapsed, 65.0) << "expected exponential backoff before retry 2";
    ASSERT_EQ(r["results"].size(), 1u);
    EXPECT_EQ(r["results"][0]["url"], "https://amd-gaia.ai/docs");
}

TEST(WebSearchResilience, HonorsRetryAfterHeaderOnHttp202AndHttp429) {
    MockSearchServer server;
    std::atomic<int> hits202{0};
    std::atomic<int> hits429{0};
    server.srv.Post("/ra202/", [&](const httplib::Request&, httplib::Response& res) {
        if (++hits202 == 1) {
            res.status = 202;
            res.set_header("Retry-After", "0.15");
            res.set_content("wait", "text/html");
            return;
        }
        res.status = 200;
        res.set_content(kDdgSuccessHtml, "text/html");
    });
    server.srv.Post("/ra429/", [&](const httplib::Request&, httplib::Response& res) {
        if (++hits429 == 1) {
            res.status = 429;
            res.set_header("Retry-After", "0.15");
            res.set_content("too many requests", "text/plain");
            return;
        }
        res.status = 200;
        res.set_content(kDdgSuccessHtml, "text/html");
    });
    server.srv.Post("/raLong/", [](const httplib::Request&, httplib::Response& res) {
        res.status = 429;
        res.set_header("Retry-After", "60");
        res.set_content("slow down", "text/plain");
    });
    server.start();

    auto policy = fastPolicy();
    policy.backoffBase = std::chrono::milliseconds(10);
    policy.backoffCap = std::chrono::milliseconds(500);
    SearchResilienceScope scope(policy);

    {
        ScopedEnv searchUrl("GAIA_WEB_SEARCH_URL", server.url("/ra202/"));
        const auto started = std::chrono::steady_clock::now();
        const json r = runSearch("retry after 202");
        EXPECT_EQ(r.value("status", ""), "success") << r.dump();
        EXPECT_EQ(hits202.load(), 2);
        EXPECT_GE(msSince(started), 130.0) << "Retry-After header on 202 must be honored";
    }

    WebTools::resetSearchStateForTests();
    {
        ScopedEnv searchUrl("GAIA_WEB_SEARCH_URL", server.url("/ra429/"));
        const auto started = std::chrono::steady_clock::now();
        const json r = runSearch("retry after 429");
        EXPECT_EQ(r.value("status", ""), "success") << r.dump();
        EXPECT_EQ(hits429.load(), 2);
        EXPECT_GE(msSince(started), 130.0) << "Retry-After header on 429 (HttpError) must be honored";
    }

    WebTools::resetSearchStateForTests();
    {
        ScopedEnv searchUrl("GAIA_WEB_SEARCH_URL", server.url("/raLong/"));
        const auto started = std::chrono::steady_clock::now();
        const json r = runSearch("retry after long");
        EXPECT_LT(msSince(started), 400.0) << "must not sleep past backoffCap";
        EXPECT_EQ(r.value("status", ""), "error") << r.dump();
        EXPECT_TRUE(r.value("rate_limited", false)) << r.dump();
        EXPECT_GE(r.value("retry_after_seconds", 0.0), 59.0) << r.dump();
    }
}

// ---- Shared cooldown gate & cancellation -----------------------------------

TEST(WebSearchResilience, SharedCooldownGatePreventsConcurrentPileOn) {
    MockSearchServer server;
    std::atomic<int> hits{0};
    server.srv.Post("/blocked/", [&](const httplib::Request&, httplib::Response& res) {
        ++hits;
        res.status = 202;
        res.set_header("Retry-After", "30");
        res.set_content("blocked", "text/html");
    });
    server.start();

    auto policy = fastPolicy();
    policy.backoffCap = std::chrono::milliseconds(500);
    SearchResilienceScope scope(policy);
    ScopedEnv searchUrl("GAIA_WEB_SEARCH_URL", server.url("/blocked/"));

    // First call discovers the 30s block and arms the process-wide cooldown gate.
    const json first = runSearch("seed block");
    ASSERT_EQ(first.value("status", ""), "error") << first.dump();
    EXPECT_TRUE(first.value("rate_limited", false));
    ASSERT_EQ(hits.load(), 1);

    // Parallel chats querying different topics must not hit the blocked server.
    std::vector<std::thread> threads;
    std::vector<json> results(4);
    for (int i = 0; i < 4; ++i) {
        threads.emplace_back([&, i] {
            results[static_cast<size_t>(i)] = runSearch("parallel query " + std::to_string(i));
        });
    }
    for (auto& t : threads) t.join();

    EXPECT_EQ(hits.load(), 1) << "shared cooldown gate must prevent concurrent chats from piling onto DDG";
    for (const auto& r : results) {
        EXPECT_EQ(r.value("status", ""), "error") << r.dump();
        EXPECT_TRUE(r.value("rate_limited", false)) << r.dump();
        EXPECT_GT(r.value("retry_after_seconds", 0.0), 0.0) << r.dump();
    }
}

TEST(WebSearchResilience, CancellationDuringCooldownWaitAbortsPromptly) {
    MockSearchServer server;
    std::atomic<int> hits{0};
    server.srv.Post("/slowblock/", [&](const httplib::Request&, httplib::Response& res) {
        ++hits;
        res.status = 202;
        res.set_header("Retry-After", "3");
        res.set_content("slow down", "text/html");
    });
    server.start();

    auto policy = fastPolicy();
    policy.maxAttempts = 1;
    policy.backoffCap = std::chrono::milliseconds(10000);  // allow waiting up to 10s so second call enters waitTurn
    SearchResilienceScope scope(policy);
    ScopedEnv searchUrl("GAIA_WEB_SEARCH_URL", server.url("/slowblock/"));

    const json first = runSearch("arm gate");
    ASSERT_EQ(first.value("status", ""), "error");
    ASSERT_EQ(hits.load(), 1);

    std::atomic<bool> stop{false};
    std::thread stopper([&stop] {
        std::this_thread::sleep_for(std::chrono::milliseconds(80));
        stop.store(true);
    });
    CommandCancelScope cancel([&stop] { return stop.load(); });
    const auto started = std::chrono::steady_clock::now();
    const json second = runSearch("cancelled query");
    const double elapsed = msSince(started);
    stopper.join();

    EXPECT_LT(elapsed, 600.0) << "cancel must interrupt cooldown wait promptly";
    EXPECT_EQ(hits.load(), 1) << "cancelled call must not send an HTTP request";
    EXPECT_EQ(second.value("status", ""), "error") << second.dump();
    EXPECT_TRUE(has(second.value("error", ""), "Stopped")) << second.dump();
}

// ---- Short-TTL search cache ------------------------------------------------

TEST(WebSearchResilience, ShortTtlCacheNormalizesKeysRespectsTtlAndBoundsSize) {
    MockSearchServer server;
    std::atomic<int> hits{0};
    server.srv.Post("/ok/", [&](const httplib::Request&, httplib::Response& res) {
        ++hits;
        res.status = 200;
        res.set_content(kDdgSuccessHtml, "text/html");
    });
    server.start();

    auto policy = fastPolicy();
    policy.cacheTtl = std::chrono::milliseconds(120);
    policy.cacheMaxEntries = 2;
    SearchResilienceScope scope(policy);
    ScopedEnv searchUrl("GAIA_WEB_SEARCH_URL", server.url("/ok/"));

    const json r1 = runSearch("  AMD   GAIA  ", 5);
    ASSERT_EQ(r1.value("status", ""), "success") << r1.dump();
    EXPECT_FALSE(r1.value("from_cache", false));
    EXPECT_EQ(hits.load(), 1);

    // Case-folded and whitespace-trimmed duplicate must be served from cache.
    const json r2 = runSearch("amd gaia", 5);
    ASSERT_EQ(r2.value("status", ""), "success") << r2.dump();
    EXPECT_TRUE(r2.value("from_cache", false));
    EXPECT_EQ(r2.value("query", ""), "amd gaia");
    EXPECT_EQ(hits.load(), 1);

    // Different num_results is a distinct cache key.
    const json r3 = runSearch("amd gaia", 3);
    ASSERT_EQ(r3.value("status", ""), "success") << r3.dump();
    EXPECT_FALSE(r3.value("from_cache", false));
    EXPECT_EQ(hits.load(), 2);

    // Bounded size (max 2): inserting a 3rd distinct key evicts the LRU entry ("amd gaia", 5).
    const json r4 = runSearch("ryzen ai", 5);
    ASSERT_EQ(r4.value("status", ""), "success");
    EXPECT_EQ(hits.load(), 3);
    const json r5 = runSearch("amd gaia", 5);
    EXPECT_FALSE(r5.value("from_cache", false));
    EXPECT_EQ(hits.load(), 4);

    // TTL expiry causes a fresh request.
    std::this_thread::sleep_for(std::chrono::milliseconds(150));
    const json r6 = runSearch("amd gaia", 5);
    EXPECT_FALSE(r6.value("from_cache", false));
    EXPECT_EQ(hits.load(), 5);
}

// ---- Fallback search providers ---------------------------------------------

TEST(WebSearchResilience, FallbackProvidersActivateWhenDuckDuckGoBlocks) {
    MockSearchServer server;
    std::string tavilyAuth;
    json tavilyReqBody;
    std::string braveToken;
    std::string braveQuery;
    std::string searxQuery;

    server.srv.Post("/ddg202/", [](const httplib::Request&, httplib::Response& res) {
        res.status = 202;
        res.set_content("blocked", "text/html");
    });
    server.srv.Post("/tavily", [&](const httplib::Request& req, httplib::Response& res) {
        tavilyAuth = req.get_header_value("Authorization");
        tavilyReqBody = json::parse(req.body, nullptr, false);
        res.set_content(
            json{{"results",
                  json::array({{{"title", "Tavily Hit"},
                                {"url", "https://tavily.example/doc"},
                                {"content", "Returned by Tavily fallback."}}})}}
                .dump(),
            "application/json");
    });
    server.srv.Post("/tavily-401", [](const httplib::Request&, httplib::Response& res) {
        res.status = 401;
        res.set_content(R"({"error":"bad key"})", "application/json");
    });
    server.srv.Get("/brave", [&](const httplib::Request& req, httplib::Response& res) {
        braveToken = req.get_header_value("X-Subscription-Token");
        braveQuery = req.get_param_value("q");
        res.set_content(
            json{{"web",
                  {{"results",
                    json::array({{{"title", "Brave Hit"},
                                  {"url", "https://brave.example/doc"},
                                  {"description", "Returned by Brave fallback."}}})}}}}
                .dump(),
            "application/json");
    });
    server.srv.Get("/brave-badjson", [](const httplib::Request&, httplib::Response& res) {
        res.status = 200;
        res.set_content("<html>broken proxy</html>", "text/html");
    });
    server.srv.Get("/searx/search", [&](const httplib::Request& req, httplib::Response& res) {
        searxQuery = req.get_param_value("q");
        res.set_content(
            json{{"results",
                  json::array({{{"title", "SearXNG Hit"},
                                {"url", "https://searx.example/doc"},
                                {"content", "Returned by SearXNG fallback."}}})}}
                .dump(),
            "application/json");
    });
    server.start();

    auto policy = fastPolicy();
    policy.maxAttempts = 1;
    policy.backoffBase = std::chrono::milliseconds(0);
    SearchResilienceScope scope(policy);
    ScopedEnv ddgUrl("GAIA_WEB_SEARCH_URL", server.url("/ddg202/"));

    // 1. Tavily fallback activates when TAVILY_API_KEY is set.
    {
        ScopedEnv key("TAVILY_API_KEY", "tvly-test-key");
        ScopedEnv url("GAIA_TAVILY_SEARCH_URL", server.url("/tavily"));
        const json r = runSearch("rocm", 4);
        ASSERT_EQ(r.value("status", ""), "success") << r.dump();
        EXPECT_EQ(r.value("provider", ""), "tavily");
        EXPECT_EQ(r.value("fallback_from", ""), "duckduckgo");
        EXPECT_EQ(tavilyAuth, "Bearer tvly-test-key");
        EXPECT_EQ(tavilyReqBody.value("query", ""), "rocm");
        EXPECT_EQ(tavilyReqBody.value("max_results", 0), 4);
        ASSERT_EQ(r["results"].size(), 1u);
        EXPECT_EQ(r["results"][0]["url"], "https://tavily.example/doc");
    }

    // 2. If Tavily fails (401), chain falls through to Brave Search.
    WebTools::resetSearchStateForTests();
    {
        ScopedEnv tKey("TAVILY_API_KEY", "bad-key");
        ScopedEnv tUrl("GAIA_TAVILY_SEARCH_URL", server.url("/tavily-401"));
        ScopedEnv bKey("BRAVE_API_KEY", "brave-test-key");
        ScopedEnv bUrl("GAIA_BRAVE_SEARCH_URL", server.url("/brave"));
        const json r = runSearch("ryzen ai", 3);
        ASSERT_EQ(r.value("status", ""), "success") << r.dump();
        EXPECT_EQ(r.value("provider", ""), "brave");
        EXPECT_EQ(r.value("fallback_from", ""), "duckduckgo");
        EXPECT_EQ(braveToken, "brave-test-key");
        EXPECT_EQ(braveQuery, "ryzen ai");
        ASSERT_EQ(r["results"].size(), 1u);
        EXPECT_EQ(r["results"][0]["url"], "https://brave.example/doc");
    }

    // 3. Explicit GAIA_WEB_SEARCH_FALLBACK_URL (SearXNG JSON).
    WebTools::resetSearchStateForTests();
    {
        ScopedEnv fbUrl("GAIA_WEB_SEARCH_FALLBACK_URL", server.url("/searx/search"));
        const json r = runSearch("npu inference");
        ASSERT_EQ(r.value("status", ""), "success") << r.dump();
        EXPECT_EQ(r.value("provider", ""), "fallback");
        EXPECT_EQ(r.value("fallback_from", ""), "duckduckgo");
        EXPECT_EQ(searxQuery, "npu inference");
        ASSERT_EQ(r["results"].size(), 1u);
        EXPECT_EQ(r["results"][0]["url"], "https://searx.example/doc");
    }

    // 3b. SEARXNG_URL automatically appends /search when given a bare origin.
    WebTools::resetSearchStateForTests();
    server.srv.Get("/search", [&](const httplib::Request& req, httplib::Response& res) {
        searxQuery = req.get_param_value("q");
        res.set_content(
            json{{"results",
                  json::array({{{"title", "SearXNG Origin Hit"},
                                {"url", "https://searx-origin.example/doc"},
                                {"content", "Returned via SEARXNG_URL."}}})}}
                .dump(),
            "application/json");
    });
    {
        ScopedEnv searxOrigin("SEARXNG_URL", server.url(""));
        const json r = runSearch("searx origin");
        ASSERT_EQ(r.value("status", ""), "success") << r.dump();
        EXPECT_EQ(r.value("provider", ""), "searxng");
        EXPECT_EQ(r.value("fallback_from", ""), "duckduckgo");
        EXPECT_EQ(searxQuery, "searx origin");
        ASSERT_EQ(r["results"].size(), 1u);
        EXPECT_EQ(r["results"][0]["url"], "https://searx-origin.example/doc");
    }

    // 4. Every configured provider fails -> fail loudly with all diagnostics (never silent empty).
    WebTools::resetSearchStateForTests();
    {
        ScopedEnv tKey("TAVILY_API_KEY", "bad-key");
        ScopedEnv tUrl("GAIA_TAVILY_SEARCH_URL", server.url("/tavily-401"));
        ScopedEnv bKey("BRAVE_API_KEY", "bad-brave");
        ScopedEnv bUrl("GAIA_BRAVE_SEARCH_URL", server.url("/brave-badjson"));
        const json r = runSearch("all fail");
        ASSERT_EQ(r.value("status", ""), "error") << r.dump();
        EXPECT_TRUE(r.value("rate_limited", false)) << r.dump();
        ASSERT_TRUE(r.contains("fallback_errors") && r["fallback_errors"].is_array()) << r.dump();
        EXPECT_EQ(r["fallback_errors"].size(), 2u) << r.dump();
        const std::string err = r.value("error", "");
        EXPECT_TRUE(has(err, "HTTP 202")) << err;
        EXPECT_TRUE(has(err, "Tavily")) << err;
        EXPECT_TRUE(has(err, "Brave Search")) << err;
    }
}

// ---- Structured rate-limit guidance & Agent non-thrashing ------------------

TEST(WebSearchResilience, AgentDoesNotNudgeSearchRetryOnRateLimitedError) {
    MockSearchServer server;
    server.srv.Post("/ddg202/", [](const httplib::Request&, httplib::Response& res) {
        res.status = 202;
        res.set_header("Retry-After", "15");
        res.set_content("blocked", "text/html");
    });
    server.start();

    auto policy = fastPolicy();
    policy.maxAttempts = 1;
    policy.backoffCap = std::chrono::milliseconds(500);
    SearchResilienceScope scope(policy);
    ScopedEnv ddgUrl("GAIA_WEB_SEARCH_URL", server.url("/ddg202/"));

    // Verify the tool payload itself carries structured rate-limit fields and guidance.
    const json direct = runSearch("gemma 4");
    ASSERT_EQ(direct.value("status", ""), "error") << direct.dump();
    EXPECT_TRUE(direct.value("rate_limited", false));
    EXPECT_GE(direct.value("retry_after_seconds", 0.0), 14.0);
    EXPECT_EQ(direct.value("http_status", 0), 202);
    EXPECT_TRUE(has(direct.value("error", ""), "Do not call web_search again")) << direct.dump();
    EXPECT_TRUE(has(direct.value("error", ""), "web_fetch")) << direct.dump();
    // Small models take the first way out offered, so giving up must come after fetching.
    for (const std::string text : {direct.value("error", ""), direct.value("hint", "")}) {
        EXPECT_LT(text.find("web_fetch"), text.find("rate-limited.")) << text;
        EXPECT_TRUE(has(text, "two or three")) << text;
    }

    // Native tool-calling agent: model calls web_search twice (rephrased), then answers.
    WebTools::resetSearchStateForTests();
    {
        bench::MockLlmServer mock;
        mock.pushResponse(nativeCallReply("c1", "web_search", R"({"query":"amd rocm docs"})"));
        mock.pushResponse(nativeCallReply("c2", "web_search", R"({"query":"amd rocm documentation"})"));
        mock.pushResponse(answerReply("Web search is currently rate-limited."));

        SearchTestAgent agent(agentCfgFor(mock, true));
        agent.initForTest();
        const json res = agent.processQuery("Find AMD ROCm docs");
        EXPECT_EQ(res.value("result", ""), "Web search is currently rate-limited.");

        const auto bodies = mock.receivedBodies();
        ASSERT_EQ(bodies.size(), 3u);

        auto findRecoveryText = [](const std::string& body) {
            std::string found;
            const json sent = json::parse(body);
            for (const auto& m : sent["messages"]) {
                if (m.value("role", "") != "user" || !m["content"].is_string()) continue;
                const std::string text = m["content"].get<std::string>();
                if (has(text, "SEARCH RATE LIMITED") || has(text, "TOOL EXECUTION FAILED")) {
                    found = text;
                }
            }
            return found;
        };

        const std::string nudge1 = findRecoveryText(bodies[1]);
        ASSERT_FALSE(nudge1.empty()) << bodies[1];
        EXPECT_TRUE(has(nudge1, "DO NOT RETRY web_search")) << nudge1;
        EXPECT_TRUE(has(nudge1, "web_fetch")) << nudge1;
        EXPECT_TRUE(has(nudge1, "only if they all fail")) << nudge1;
        EXPECT_FALSE(has(nudge1, "TOOL EXECUTION FAILED")) << nudge1;

        const std::string nudge2 = findRecoveryText(bodies[2]);
        ASSERT_FALSE(nudge2.empty()) << bodies[2];
        EXPECT_TRUE(has(nudge2, "2 times this turn")) << nudge2;
        EXPECT_FALSE(has(nudge2, "TOOL EXECUTION FAILED")) << nudge2;
    }

    // Prompt-JSON mode also receives the rate-limit nudge (not TOOL EXECUTION FAILED).
    WebTools::resetSearchStateForTests();
    {
        bench::MockLlmServer mock;
        mock.pushResponse(answerReply(
            R"({"thought":"search","goal":"find docs","tool":"web_search","tool_args":{"query":"amd rocm"}})"));
        mock.pushResponse(answerReply(R"({"thought":"stop","answer":"Search is temporarily rate-limited."})"));

        SearchTestAgent agent(agentCfgFor(mock, false));
        agent.initForTest();
        const json res = agent.processQuery("Find AMD ROCm docs");
        EXPECT_EQ(res.value("result", ""), "Search is temporarily rate-limited.");

        const auto bodies = mock.receivedBodies();
        ASSERT_EQ(bodies.size(), 2u);
        EXPECT_TRUE(has(bodies[1], "DO NOT RETRY web_search")) << bodies[1];
        EXPECT_FALSE(has(bodies[1], "TOOL EXECUTION FAILED")) << bodies[1];
    }

    // Non-rate-limited tool failures still get the standard TOOL EXECUTION FAILED nudge.
    {
        bench::MockLlmServer mock;
        mock.pushResponse(nativeCallReply("c1", "always_fail", "{}"));
        mock.pushResponse(answerReply("Failed due to disk full."));

        SearchTestAgent agent(agentCfgFor(mock, true));
        agent.initForTest();
        agent.processQuery("try failing tool");

        const auto bodies = mock.receivedBodies();
        ASSERT_EQ(bodies.size(), 2u);
        EXPECT_TRUE(has(bodies[1], "TOOL EXECUTION FAILED")) << bodies[1];
        EXPECT_FALSE(has(bodies[1], "SEARCH RATE LIMITED")) << bodies[1];
    }

    // Another rate-limited tool later in the same turn keeps its own name (not web_search).
    WebTools::resetSearchStateForTests();
    {
        bench::MockLlmServer mock;
        mock.pushResponse(nativeCallReply("c1", "web_search", R"({"query":"amd rocm"})"));
        mock.pushResponse(nativeCallReply("c2", "other_api", "{}"));
        mock.pushResponse(answerReply("Both services are rate-limited."));

        SearchTestAgent agent(agentCfgFor(mock, true));
        agent.initForTest();
        agent.processQuery("check both");

        const auto bodies = mock.receivedBodies();
        ASSERT_EQ(bodies.size(), 3u);
        const json sent = json::parse(bodies[2]);
        std::string lastNudge;
        for (const auto& m : sent["messages"]) {
            if (m.value("role", "") == "user" && m["content"].is_string()) {
                const std::string text = m["content"].get<std::string>();
                if (has(text, "RATE LIMITED")) lastNudge = text;
            }
        }
        ASSERT_FALSE(lastNudge.empty()) << bodies[2];
        EXPECT_TRUE(has(lastNudge, "TOOL RATE LIMITED")) << lastNudge;
        EXPECT_TRUE(has(lastNudge, "other_api")) << lastNudge;
        EXPECT_FALSE(has(lastNudge, "DO NOT RETRY web_search")) << lastNudge;
    }
}

TEST(WebSearchResilience, ConcurrentWaitersStaySpacedAfterCooldownLift) {
    MockSearchServer server;
    std::atomic<int> hits{0};
    std::mutex tsMu;
    std::vector<std::chrono::steady_clock::time_point> okArrivals;
    server.srv.Post("/spaced/", [&](const httplib::Request&, httplib::Response& res) {
        const int n = ++hits;
        if (n == 1) {
            // Brief server delay lets concurrent threads reserve slots before cooldown is set.
            std::this_thread::sleep_for(std::chrono::milliseconds(40));
            res.status = 202;
            res.set_header("Retry-After", "0.14");
            res.set_content("blocked", "text/html");
            return;
        }
        {
            std::lock_guard<std::mutex> lock(tsMu);
            okArrivals.push_back(std::chrono::steady_clock::now());
        }
        res.status = 200;
        res.set_content(kDdgSuccessHtml, "text/html");
    });
    server.start();

    auto policy = fastPolicy();
    policy.maxAttempts = 1;
    policy.minInterval = std::chrono::milliseconds(80);
    policy.backoffBase = std::chrono::milliseconds(0);
    policy.backoffCap = std::chrono::milliseconds(2000);
    SearchResilienceScope scope(policy);
    ScopedEnv ddgUrl("GAIA_WEB_SEARCH_URL", server.url("/spaced/"));

    json r1, r2, r3;
    std::thread t1([&] { r1 = runSearch("seed cooldown"); });
    std::this_thread::sleep_for(std::chrono::milliseconds(10));
    std::thread t2([&] { r2 = runSearch("waiter one"); });
    std::thread t3([&] { r3 = runSearch("waiter two"); });
    t1.join();
    t2.join();
    t3.join();

    EXPECT_EQ(r1.value("status", ""), "error");
    EXPECT_EQ(r2.value("status", ""), "success") << r2.dump();
    EXPECT_EQ(r3.value("status", ""), "success") << r3.dump();
    ASSERT_EQ(okArrivals.size(), 2u);
    const double gapMs = std::chrono::duration<double, std::milli>(okArrivals[1] - okArrivals[0]).count();
    EXPECT_GE(gapMs, 60.0) << "waiters must stay paced by minInterval after cooldown lifts";
}

// ---- Persistent HTTP session & cookies -------------------------------------

TEST(WebSearchResilience, PersistentSessionReusesConnectionAndCookies) {
    MockSearchServer server;
    std::mutex mu;
    std::vector<int> remotePorts;
    std::vector<std::string> seenCookies;
    std::atomic<int> hits{0};

    server.srv.Post("/ddg/", [&](const httplib::Request& req, httplib::Response& res) {
        const int n = ++hits;
        {
            std::lock_guard<std::mutex> lock(mu);
            remotePorts.push_back(req.remote_port);
            seenCookies.push_back(req.get_header_value("Cookie"));
        }
        if (n == 1) {
            res.set_header("Set-Cookie", "ddg_sid=abc123; Expires=Thu, 01 Jan 2037 00:00:00 GMT; Path=/");
            res.set_header("Set-Cookie", "ddg_pref=lite; Path=/");
        } else if (n == 2) {
            res.set_header("Set-Cookie", "ddg_pref=gone; Max-Age=0; Path=/");
        }
        res.status = 200;
        res.set_content(kDdgSuccessHtml, "text/html; charset=utf-8");
    });
    server.start();

    auto policy = fastPolicy();
    policy.cacheTtl = std::chrono::milliseconds(0);
    SearchResilienceScope scope(policy);
    ScopedEnv searchUrl("GAIA_WEB_SEARCH_URL", server.url("/ddg/"));

    ASSERT_EQ(runSearch("session query one").value("status", ""), "success");
    ASSERT_EQ(runSearch("session query two").value("status", ""), "success");
    ASSERT_EQ(runSearch("session query three").value("status", ""), "success");

    ASSERT_EQ(remotePorts.size(), 3u);
    EXPECT_EQ(remotePorts[0], remotePorts[1]) << "persistent HttpClient must reuse the keep-alive TCP socket";
    EXPECT_EQ(remotePorts[1], remotePorts[2]);

    ASSERT_EQ(seenCookies.size(), 3u);
    EXPECT_TRUE(seenCookies[0].empty());
    EXPECT_TRUE(has(seenCookies[1], "ddg_sid=abc123")) << seenCookies[1];
    EXPECT_TRUE(has(seenCookies[1], "ddg_pref=lite")) << seenCookies[1];
    EXPECT_TRUE(has(seenCookies[2], "ddg_sid=abc123")) << seenCookies[2];
    EXPECT_FALSE(has(seenCookies[2], "ddg_pref=")) << "Max-Age=0 must remove expired cookie: " << seenCookies[2];
}

// ---- Reduced retry storm & preferred endpoint ------------------------------

TEST(WebSearchResilience, DoesNotHammerBothEndpointsOnRetryAndPrefersWorkingFallback) {
    MockSearchServer server;
    std::atomic<int> primaryHits{0};
    std::atomic<int> secondaryHits{0};
    std::atomic<bool> secondaryAllow{false};

    server.srv.Post("/primary/", [&](const httplib::Request&, httplib::Response& res) {
        ++primaryHits;
        res.status = 202;
        res.set_content("blocked primary", "text/html");
    });
    server.srv.Post("/secondary/", [&](const httplib::Request&, httplib::Response& res) {
        ++secondaryHits;
        if (!secondaryAllow.load()) {
            res.status = 202;
            res.set_content("blocked secondary", "text/html");
            return;
        }
        res.status = 200;
        res.set_content(kDdgSuccessHtml, "text/html; charset=utf-8");
    });
    server.start();

    // Default maxAttempts is 2: when both endpoints block on attempt 0, retry probes
    // only the secondary endpoint (3 requests total, not 6).
    WebTools::SearchPolicy defaultPolicy;
    EXPECT_EQ(defaultPolicy.maxAttempts, 2);

    auto policy = fastPolicy();
    policy.maxAttempts = defaultPolicy.maxAttempts;
    policy.backoffBase = std::chrono::milliseconds(20);
    policy.cacheTtl = std::chrono::milliseconds(0);
    SearchResilienceScope scope(policy);
    ScopedEnv searchUrl("GAIA_WEB_SEARCH_URL", server.url("/primary/") + "," + server.url("/secondary/"));

    const json blocked = runSearch("all blocked query");
    ASSERT_EQ(blocked.value("status", ""), "error") << blocked.dump();
    EXPECT_TRUE(blocked.value("rate_limited", false));
    EXPECT_EQ(primaryHits.load(), 1) << "retry must not re-hammer primary after both endpoints refused";
    EXPECT_EQ(secondaryHits.load(), 2) << "attempt 0 + single retry probe on secondary";

    // Now allow secondary to succeed: first query fails over primary -> secondary,
    // and the next query goes straight to secondary without wasting a hit on primary.
    WebTools::resetSearchStateForTests();
    primaryHits = 0;
    secondaryHits = 0;
    secondaryAllow = true;

    const json firstOk = runSearch("failover query");
    ASSERT_EQ(firstOk.value("status", ""), "success") << firstOk.dump();
    EXPECT_EQ(primaryHits.load(), 1);
    EXPECT_EQ(secondaryHits.load(), 1);

    const json secondOk = runSearch("preferred endpoint query");
    ASSERT_EQ(secondOk.value("status", ""), "success") << secondOk.dump();
    EXPECT_EQ(primaryHits.load(), 1) << "working fallback endpoint should be tried first while fresh";
    EXPECT_EQ(secondaryHits.load(), 2);
}

// ---- Settings > Connectors fallback (mcp_servers.json + keyring) -----------

TEST(WebSearchResilience, SettingsConnectorsFallbackForTavilyAndBrave) {
    MockSearchServer server;
    std::string tavilyAuth;
    std::string braveToken;

    server.srv.Post("/ddg202/", [](const httplib::Request&, httplib::Response& res) {
        res.status = 202;
        res.set_content("blocked", "text/html");
    });
    server.srv.Post("/tavily", [&](const httplib::Request& req, httplib::Response& res) {
        tavilyAuth = req.get_header_value("Authorization");
        res.set_content(
            json{{"results",
                  json::array({{{"title", "Connector Tavily Hit"},
                                {"url", "https://tavily-conn.example/doc"},
                                {"content", "From Settings Connectors Tavily."}}})}}
                .dump(),
            "application/json");
    });
    server.srv.Get("/brave", [&](const httplib::Request& req, httplib::Response& res) {
        braveToken = req.get_header_value("X-Subscription-Token");
        res.set_content(
            json{{"web",
                  {{"results",
                    json::array({{{"title", "Connector Brave Hit"},
                                  {"url", "https://brave-conn.example/doc"},
                                  {"description", "From Settings Connectors Brave."}}})}}}}
                .dump(),
            "application/json");
    });
    server.start();

    struct KeyringReset {
        ~KeyringReset() { setKeyringBackendForTesting({}); }
    } keyringReset;

    auto policy = fastPolicy();
    policy.maxAttempts = 1;
    policy.backoffBase = std::chrono::milliseconds(0);
    SearchResilienceScope scope(policy);
    ScopedEnv ddgUrl("GAIA_WEB_SEARCH_URL", server.url("/ddg202/"));
    ScopedEnv tavilyUrl("GAIA_TAVILY_SEARCH_URL", server.url("/tavily"));
    ScopedEnv braveUrl("GAIA_BRAVE_SEARCH_URL", server.url("/brave"));

    const auto mcpServersPath = scope.isolatedConfigDir.dir / "mcp_servers.json";
    auto writeServers = [&](const json& doc) {
        std::ofstream out(mcpServersPath);
        out << doc.dump(2);
    };

    // 1. Enabled mcp-tavily connector with $keyring secret activates automatically.
    setKeyringBackendForTesting([](const std::string& svc, const std::string& user) -> std::optional<std::string> {
        if (svc == "gaia.connections" && user == "mcp-tavily:TAVILY_API_KEY") return "tvly-from-connector";
        if (svc == "gaia.connections" && user == "mcp-brave-search:BRAVE_API_KEY") return "bsa-from-connector";
        return std::nullopt;
    });
    writeServers({
        {"mcpServers",
         {{"mcp-tavily",
           {{"command", "npx"},
            {"args", json::array({"-y", "tavily-mcp@0.2.22"})},
            {"env", {{"TAVILY_API_KEY", {{"$keyring", "gaia.connections:mcp-tavily:TAVILY_API_KEY"}}}}},
            {"disabled", false}}}}},
    });
    {
        const json r = runSearch("connector tavily query");
        ASSERT_EQ(r.value("status", ""), "success") << r.dump();
        EXPECT_EQ(r.value("provider", ""), "tavily");
        EXPECT_EQ(r.value("fallback_from", ""), "duckduckgo");
        EXPECT_EQ(tavilyAuth, "Bearer tvly-from-connector");
    }

    // 2. Disabled mcp-tavily is skipped and enabled mcp-brave-search activates.
    WebTools::resetSearchStateForTests();
    writeServers({
        {"mcpServers",
         {{"mcp-tavily",
           {{"command", "npx"},
            {"args", json::array({"-y", "tavily-mcp@0.2.22"})},
            {"env", {{"TAVILY_API_KEY", "should-not-be-used"}}},
            {"disabled", true}}},
          {"mcp-brave-search",
           {{"command", "npx"},
            {"args", json::array({"-y", "@modelcontextprotocol/server-brave-search@0.6.2"})},
            {"env", {{"BRAVE_API_KEY", {{"$keyring", "gaia.connections:mcp-brave-search:BRAVE_API_KEY"}}}}},
            {"disabled", false}}}}},
    });
    {
        const json r = runSearch("connector brave query");
        ASSERT_EQ(r.value("status", ""), "success") << r.dump();
        EXPECT_EQ(r.value("provider", ""), "brave");
        EXPECT_EQ(r.value("fallback_from", ""), "duckduckgo");
        EXPECT_EQ(braveToken, "bsa-from-connector");
    }

    // 3. Enabled connector whose $keyring entry is missing reports a loud diagnostic.
    WebTools::resetSearchStateForTests();
    setKeyringBackendForTesting(
        [](const std::string&, const std::string&) -> std::optional<std::string> { return std::nullopt; });
    writeServers({
        {"mcpServers",
         {{"mcp-tavily",
           {{"command", "npx"},
            {"args", json::array({"-y", "tavily-mcp@0.2.22"})},
            {"env", {{"TAVILY_API_KEY", {{"$keyring", "gaia.connections:mcp-tavily:TAVILY_API_KEY"}}}}},
            {"disabled", false}}}}},
    });
    {
        const json r = runSearch("broken connector query");
        ASSERT_EQ(r.value("status", ""), "error") << r.dump();
        EXPECT_TRUE(r.value("rate_limited", false));
        ASSERT_TRUE(r.contains("fallback_errors") && r["fallback_errors"].is_array()) << r.dump();
        ASSERT_EQ(r["fallback_errors"].size(), 1u) << r.dump();
        EXPECT_TRUE(has(r["fallback_errors"][0].get<std::string>(), "Tavily connector could not be loaded"))
            << r.dump();
    }
}
