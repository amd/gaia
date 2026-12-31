// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Unit tests for LemonadeClient — no running server required.

#include <gtest/gtest.h>
#include <gaia/agent.h>
#include <gaia/console.h>
#include <gaia/lemonade_client.h>

#include "gpu_linux.h"
#include "hardware_facts.h"

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <filesystem>
#include <fstream>
#include <functional>
#include <future>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <thread>
#include <vector>

#include "support/env.h"
#include "support/mock_llm_server.h"
#include "support/unique_temp.h"
#include "support/wait_until.h"

#ifdef __linux__
#include <unistd.h>
#endif

using namespace gaia;

// ---------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------

TEST(LemonadeClientTest, ConstantsValues) {
    EXPECT_STREQ(LEMONADE_DEFAULT_URL,   "http://localhost:13305/api/v1");
    EXPECT_EQ(LEMONADE_REQUEST_TIMEOUT,    900);
    EXPECT_EQ(LEMONADE_MODEL_LOAD_TIMEOUT, 12000);
}

TEST(LemonadeClientTest, ModelIdsMatchToleratesUserPrefixCaseAndSpaces) {
    EXPECT_TRUE(modelIdsMatch("Gemma-4-E4B-it-GGUF", "gemma-4-e4b-it-gguf"));
    EXPECT_TRUE(modelIdsMatch("user.Qwen4-35B-A3B-GGUF", "Qwen4-35B-A3B-GGUF"));
    EXPECT_TRUE(modelIdsMatch("Qwen4-35B-A3B-GGUF", "USER.qwen4-35b-a3b-gguf"));
    EXPECT_TRUE(modelIdsMatch(" Qwen4-35B-A3B-GGUF\n", "qwen4-35b-a3b-gguf"));
    EXPECT_FALSE(modelIdsMatch("", ""));
    EXPECT_FALSE(modelIdsMatch("user.", "user."));
    EXPECT_FALSE(modelIdsMatch("Qwen4-35B-A3B-GGUF", "Gemma-4-E4B-it-GGUF"));
}

// ---------------------------------------------------------------------------
// Construction
// ---------------------------------------------------------------------------

TEST(LemonadeClientTest, DefaultConstruction) {
    LemonadeClient client;
    // Default URL now includes /api/v1 (normalized)
    EXPECT_EQ(client.baseUrl(), "http://localhost:13305/api/v1");
    EXPECT_FALSE(client.debug());
    EXPECT_EQ(client.contextSize(), 0);
    EXPECT_TRUE(client.model().empty());
}

TEST(LemonadeClientTest, ConfigConstruction) {
    LemonadeClientConfig cfg;
    cfg.baseUrl     = "http://myhost:9000";
    cfg.model       = "Qwen3-4B-GGUF";
    cfg.contextSize = 8192;
    cfg.debug       = true;

    LemonadeClient client(cfg);
    EXPECT_EQ(client.baseUrl(),     "http://myhost:9000/api/v1");
    EXPECT_EQ(client.model(),       "Qwen3-4B-GGUF");
    EXPECT_EQ(client.contextSize(), 8192);
    EXPECT_TRUE(client.debug());
}

TEST(LemonadeClientTest, LegacyConstructorCustomUrl) {
    LemonadeClient client("http://192.168.1.100:9000", true);
    // URL is normalized — /api/v1 appended
    EXPECT_EQ(client.baseUrl(), "http://192.168.1.100:9000/api/v1");
    EXPECT_TRUE(client.debug());
}

TEST(LemonadeClientTest, LegacyConstructorUrlAlreadyHasApiV1) {
    LemonadeClient client("http://192.168.1.100:9000/api/v1");
    // No double-append
    EXPECT_EQ(client.baseUrl(), "http://192.168.1.100:9000/api/v1");
}

TEST(LemonadeClientTest, LegacyConstructorUrlPreservesOpenAiV1) {
    LemonadeClient client("http://192.168.1.100:11434/v1");
    EXPECT_EQ(client.baseUrl(), "http://192.168.1.100:11434/v1");
}

// ---------------------------------------------------------------------------
// URL normalization
// ---------------------------------------------------------------------------

TEST(LemonadeClientTest, UrlNormalizationAddsApiV1) {
    LemonadeClient client("http://localhost:8000");
    EXPECT_EQ(client.baseUrl(), "http://localhost:8000/api/v1");
}

TEST(LemonadeClientTest, UrlNormalizationNoopWhenPresent) {
    LemonadeClient client("http://localhost:8000/api/v1");
    EXPECT_EQ(client.baseUrl(), "http://localhost:8000/api/v1");
}

TEST(LemonadeClientTest, UrlNormalizationPreservesOpenAiV1) {
    LemonadeClient client("http://localhost:11434/v1");
    EXPECT_EQ(client.baseUrl(), "http://localhost:11434/v1");
}

TEST(LemonadeClientTest, UrlNormalizationStripsTrailingSlash) {
    LemonadeClient client("http://localhost:8000/");
    EXPECT_EQ(client.baseUrl(), "http://localhost:8000/api/v1");
}

TEST(LemonadeClientTest, UrlNormalizationStripsMultipleTrailingSlashes) {
    LemonadeClient client("http://localhost:8000///");
    EXPECT_EQ(client.baseUrl(), "http://localhost:8000/api/v1");
}

TEST(LemonadeClientTest, SetBaseUrlNormalizes) {
    LemonadeClient client("http://localhost:8000");
    client.setBaseUrl("http://remotehost:1234");
    EXPECT_EQ(client.baseUrl(), "http://remotehost:1234/api/v1");
}

TEST(LemonadeClientTest, SetBaseUrlNoopWhenApiV1Present) {
    LemonadeClient client("http://localhost:8000");
    client.setBaseUrl("http://remotehost:1234/api/v1");
    EXPECT_EQ(client.baseUrl(), "http://remotehost:1234/api/v1");
}

TEST(LemonadeClientTest, SetBaseUrlNoopWhenOpenAiV1Present) {
    LemonadeClient client("http://localhost:8000");
    client.setBaseUrl("http://remotehost:11434/v1");
    EXPECT_EQ(client.baseUrl(), "http://remotehost:11434/v1");
}

// ---------------------------------------------------------------------------
// Getters and setters
// ---------------------------------------------------------------------------

TEST(LemonadeClientTest, ModelGetterSetter) {
    LemonadeClient client;
    EXPECT_TRUE(client.model().empty());
    client.setModel("Qwen3-30B-GGUF");
    EXPECT_EQ(client.model(), "Qwen3-30B-GGUF");
    client.setModel("");
    EXPECT_TRUE(client.model().empty());
}

TEST(LemonadeClientTest, ContextSizeGetterSetter) {
    LemonadeClient client;
    EXPECT_EQ(client.contextSize(), 0);
    client.setContextSize(32768);
    EXPECT_EQ(client.contextSize(), 32768);
    client.setContextSize(0);
    EXPECT_EQ(client.contextSize(), 0);
}

TEST(LemonadeClientTest, DebugGetterSetter) {
    LemonadeClient client;
    EXPECT_FALSE(client.debug());
    client.setDebug(true);
    EXPECT_TRUE(client.debug());
}

// ---------------------------------------------------------------------------
// isServerRunning — offline server returns false (no exception)
// ---------------------------------------------------------------------------

TEST(LemonadeClientTest, IsServerRunningReturnsFalseWhenOffline) {
    // Use a port that should never be open in the test environment
    LemonadeClient client("http://127.0.0.1:19753");
    EXPECT_FALSE(client.isServerRunning());
}

// ---------------------------------------------------------------------------
// ready() — offline returns false, no exception
// ---------------------------------------------------------------------------

TEST(LemonadeClientTest, ReadyReturnsFalseWhenOffline) {
    LemonadeClient client("http://127.0.0.1:19753");
    EXPECT_FALSE(client.ready());
}

// ---------------------------------------------------------------------------
// healthCheck — offline server returns health.running == false
// ---------------------------------------------------------------------------

TEST(LemonadeClientTest, HealthCheckOfflineReturnsNotRunning) {
    LemonadeClient client("http://127.0.0.1:19753");
    LemonadeHealth h = client.healthCheck();
    EXPECT_FALSE(h.running);
    EXPECT_TRUE(h.modelId.empty());
    EXPECT_EQ(h.contextSize, 0);
}

// ---------------------------------------------------------------------------
// getStatus() — offline returns not-running with error message
// ---------------------------------------------------------------------------

TEST(LemonadeClientTest, GetStatusOfflineReturnsNotRunning) {
    LemonadeClient client("http://127.0.0.1:19753");
    LemonadeStatus s = client.getStatus();
    EXPECT_FALSE(s.running);
    EXPECT_EQ(s.url, "http://127.0.0.1:19753/api/v1");
    // When offline, error may be set or running is simply false — either is acceptable
    EXPECT_TRUE(s.loadedModels.empty());
}

// ---------------------------------------------------------------------------
// validateContextSize() — offline server should NOT block (returns {true, msg})
// ---------------------------------------------------------------------------

TEST(LemonadeClientTest, ValidateContextSizeOfflineDoesNotBlock) {
    LemonadeClient client("http://127.0.0.1:19753");
    auto [ok, msg] = client.validateContextSize(4096);
    // Non-fatal: either {true, "Server not running…"} or {true, "Validation skipped…"}
    EXPECT_TRUE(ok);
}

TEST(LemonadeClientTest, EnsureModelLoadedSkipsForOpenAiCompatibleV1Endpoints) {
    LemonadeClient client(LemonadeClientConfig{
        "http://127.0.0.1:19753/v1",
        "gemma4:e2b",
        8192,
        false,
    });

    EXPECT_NO_THROW(client.ensureModelLoaded());
}

TEST(LemonadeClientTest, EnsureModelLoadedStillFailsForOfflineLemonadeEndpoint) {
    LemonadeClient client(LemonadeClientConfig{
        "http://127.0.0.1:19753/api/v1",
        "Qwen3-4B-GGUF",
        8192,
        false,
    });

    EXPECT_THROW(client.ensureModelLoaded(), std::exception);
}

// ---------------------------------------------------------------------------
// LemonadeStatus struct defaults
// ---------------------------------------------------------------------------

TEST(LemonadeStatusTest, DefaultValues) {
    LemonadeStatus s;
    EXPECT_FALSE(s.running);
    EXPECT_TRUE(s.url.empty());
    EXPECT_EQ(s.contextSize, 0);
    EXPECT_TRUE(s.loadedModels.empty());
    EXPECT_TRUE(s.error.empty());
}

// ---------------------------------------------------------------------------
// LemonadeHealth struct population from sample JSON
// ---------------------------------------------------------------------------

TEST(LemonadeHealthTest, PopulateFromHealthJson) {
    // Sample health response as produced by a real Lemonade server
    json healthJson = {
        {"status", "ok"},
        {"all_models_loaded", json::array({
            json::object({
                {"model_name", "Qwen3-4B-Instruct-2507-GGUF"},
                {"recipe_options", {{"ctx_size", 32768}}}
            })
        })}
    };

    LemonadeHealth h;
    h.running = true;
    h.raw = healthJson;

    if (healthJson.contains("all_models_loaded") &&
        healthJson["all_models_loaded"].is_array() &&
        !healthJson["all_models_loaded"].empty()) {
        const auto& first = healthJson["all_models_loaded"][0];
        h.modelId = first.value("model_name", "");
        if (first.contains("recipe_options") && first["recipe_options"].is_object()) {
            h.contextSize = first["recipe_options"].value("ctx_size", 0);
        }
    }

    EXPECT_TRUE(h.running);
    EXPECT_EQ(h.modelId, "Qwen3-4B-Instruct-2507-GGUF");
    EXPECT_EQ(h.contextSize, 32768);
}

TEST(LemonadeHealthTest, EmptyAllModelsLoaded) {
    json healthJson = {
        {"status", "ok"},
        {"all_models_loaded", json::array()}
    };

    LemonadeHealth h;
    h.running = true;
    h.raw = healthJson;
    // No models: modelId and contextSize stay at defaults
    EXPECT_TRUE(h.modelId.empty());
    EXPECT_EQ(h.contextSize, 0);
}

TEST(LemonadeHealthTest, MissingRecipeOptions) {
    json healthJson = {
        {"all_models_loaded", json::array({
            json::object({{"model_name", "SomeModel"}})
        })}
    };

    LemonadeHealth h;
    h.running = true;
    h.raw = healthJson;

    const auto& first = healthJson["all_models_loaded"][0];
    h.modelId = first.value("model_name", "");
    if (first.contains("recipe_options") && first["recipe_options"].is_object()) {
        h.contextSize = first["recipe_options"].value("ctx_size", 0);
    }

    EXPECT_EQ(h.modelId, "SomeModel");
    EXPECT_EQ(h.contextSize, 0);  // no recipe_options → default 0
}

TEST(LemonadeClientPull, CheckpointOrRecipeNeedsUserPrefix) {
    LemonadeClient c(LemonadeClientConfig{"http://127.0.0.1:9/api/v1"});
    EXPECT_THROW(c.pullModel("Gemma-4-E4B-it-GGUF", "", "llamacpp"), std::invalid_argument);
    EXPECT_THROW(c.pullModel("Some-Model", "org/repo:Q4"), std::invalid_argument);
    EXPECT_THROW(c.pullModel(""), std::invalid_argument);
}

TEST(LemonadeClientPull, BuiltInPullSendsNameOnlyAndAsksForAStream) {
    bench::MockLlmServer mock;
    LemonadeClient c(LemonadeClientConfig{mock.baseUrl()});
    c.pullModel("Gemma-4-E4B-it-GGUF");
    c.pullModel("user.My-Model", "org/repo:Q4_K_M", "llamacpp");
    const auto sent = mock.receivedPullBodies();
    ASSERT_EQ(sent.size(), 2u);
    EXPECT_EQ(json::parse(sent[0]), json({{"model_name", "Gemma-4-E4B-it-GGUF"}, {"stream", true}}))
        << "no recipe for a built-in (#1655)";
    EXPECT_EQ(json::parse(sent[1]), json({{"model_name", "user.My-Model"},
                                          {"stream", true},
                                          {"checkpoint", "org/repo:Q4_K_M"},
                                          {"recipe", "llamacpp"}}));
}

namespace {
std::string pullEvent(const std::string& kind, const json& data) {
    return "event: " + kind + "\ndata: " + data.dump() + "\n\n";
}

json pullProgress(const std::string& file, int index, uint64_t done, uint64_t total) {
    return {{"file", file},           {"file_index", index},     {"total_files", 2},
            {"bytes_downloaded", done}, {"bytes_total", total}, {"percent", done * 100 / total}};
}
}  // namespace

TEST(LemonadeClientPull, EachProgressEventReachesTheCallerAndCompleteIsReturned) {
    bench::MockLlmServer mock;
    mock.setPullStream(pullEvent("progress", pullProgress("a.gguf", 1, 500, 1000)) +
                       pullEvent("progress", pullProgress("a.gguf", 1, 1000, 1000)) +
                       "event: progress\r\ndata: " + pullProgress("b.gguf", 2, 250, 1000).dump() + "\r\n\r\n" +
                       pullEvent("complete", {{"file_index", 2}, {"total_files", 2}, {"percent", 100}}));
    LemonadeClient c(LemonadeClientConfig{mock.baseUrl()});
    std::vector<PullProgress> seen;
    const json done = c.pullModel("Big-GGUF", "", "", [&seen](const PullProgress& p) { seen.push_back(p); });
    ASSERT_EQ(seen.size(), 3u) << "a CRLF stream is read the same";
    EXPECT_EQ(seen[0].file, "a.gguf");
    EXPECT_EQ(seen[0].bytesDownloaded, 500u);
    EXPECT_EQ(seen[2].file, "b.gguf");
    EXPECT_EQ(seen[2].fileIndex, 2);
    EXPECT_EQ(seen[2].totalFiles, 2);
    EXPECT_EQ(seen[2].bytesTotal, 1000u);
    EXPECT_EQ(done.value("percent", 0), 100);
}

TEST(LemonadeClientPull, AnErrorEventFailsWithTheServersReason) {
    bench::MockLlmServer mock;
    mock.setPullStream(pullEvent("progress", pullProgress("a.gguf", 1, 10, 1000)) +
                       pullEvent("error", {{"error", "disk full"}}));
    LemonadeClient c(LemonadeClientConfig{mock.baseUrl()});
    try {
        c.pullModel("Big-GGUF");
        FAIL() << "an error event must not read as downloaded";
    } catch (const std::runtime_error& e) {
        const std::string msg = e.what();
        EXPECT_NE(msg.find("Downloading Big-GGUF"), std::string::npos) << msg;
        EXPECT_NE(msg.find("disk full"), std::string::npos) << msg;
    }
}

TEST(LemonadeClientPull, AStreamThatEndsWithoutCompleteFails) {
    bench::MockLlmServer mock;
    mock.setPullStream(pullEvent("progress", pullProgress("a.gguf", 1, 10, 1000)));
    LemonadeClient c(LemonadeClientConfig{mock.baseUrl()});
    try {
        c.pullModel("Big-GGUF");
        FAIL() << "a cut-off stream must not read as downloaded";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("without saying it was complete"), std::string::npos) << e.what();
    }
}

TEST(LemonadeClientPull, AnErrorBodyInsteadOfAStreamIsTheServersReason) {
    bench::MockLlmServer mock;
    mock.setPullStream(R"({"error":"model not found"})");
    LemonadeClient c(LemonadeClientConfig{mock.baseUrl()});
    try {
        c.pullModel("Nope-GGUF");
        FAIL() << "a refusal must not read as downloaded";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("model not found"), std::string::npos) << e.what();
    }
}

TEST(LemonadeClientPull, AnEventThatIsNotJsonFails) {
    bench::MockLlmServer mock;
    mock.setPullStream("event: progress\ndata: {not json\n\n" +
                       pullEvent("complete", {{"percent", 100}}));
    LemonadeClient c(LemonadeClientConfig{mock.baseUrl()});
    EXPECT_THROW(c.pullModel("Big-GGUF"), std::runtime_error);
}

TEST(LemonadeClientPull, TheAbortCheckStopsTheDownload) {
    bench::MockLlmServer mock;
    mock.setPullStream(pullEvent("progress", pullProgress("a.gguf", 1, 10, 1000)) +
                       pullEvent("complete", {{"percent", 100}}));
    LemonadeClient c(LemonadeClientConfig{mock.baseUrl()});
    c.setAbortCheck([] { return true; });
    try {
        c.pullModel("Big-GGUF");
        FAIL() << "a stopped download must not read as downloaded";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("was stopped"), std::string::npos) << e.what();
    }
}

TEST(LemonadeClientRequests, InvalidUtf8InAMessageIsSentNotThrown) {
    bench::MockLlmServer mock;
    LemonadeClient c(LemonadeClientConfig{mock.baseUrl()});
    const json request = {{"model", "mock-model"},
                          {"messages", json::array({{{"role", "user"}, {"content", "bad byte \xFF here"}}})}};
    EXPECT_NO_THROW(c.chatCompletions(request));
    ASSERT_EQ(mock.receivedBodies().size(), 1u);
    const json sent = json::parse(mock.receivedBodies()[0]);
    EXPECT_EQ(sent["messages"][0]["content"], "bad byte \xEF\xBF\xBD here");

    mock.enableSseStreaming(true);
    EXPECT_NO_THROW(c.chatCompletionsStreaming(request, [](const std::string&) {}));
    EXPECT_EQ(mock.receivedBodies().size(), 2u);
}

TEST(LemonadeClientRequests, TheKeyGoesInTheNamedHeaderOnly) {
    bench::MockLlmServer mock;
    LemonadeClient c(LemonadeClientConfig{mock.baseUrl()});
    const json request = {{"model", "mock-model"},
                          {"messages", json::array({{{"role", "user"}, {"content", "hi"}}})}};
    c.setApiKey("k-bearer");
    c.chatCompletions(request);
    c.setApiKey("k-named", "api-key");
    EXPECT_TRUE(c.hasApiKey());
    c.chatCompletions(request);
    c.setApiKey("k-other", "Ocp-Apim-Subscription-Key");
    c.chatCompletions(request);
    c.setApiKey("");
    EXPECT_FALSE(c.hasApiKey());
    c.chatCompletions(request);

    const auto auth = mock.receivedAuthorization();
    const auto named = mock.receivedHeader("api-key");
    const auto other = mock.receivedHeader("Ocp-Apim-Subscription-Key");
    ASSERT_EQ(auth.size(), 4u);
    EXPECT_EQ(auth[0], "Bearer k-bearer");
    EXPECT_EQ(named[0], "");
    // A named header replaces Authorization rather than adding to it.
    EXPECT_EQ(auth[1], "");
    EXPECT_EQ(named[1], "k-named");
    // Switching headers drops the previous one.
    EXPECT_EQ(named[2], "");
    EXPECT_EQ(other[2], "k-other");
    EXPECT_EQ(auth[2], "");
    // An empty key sends none.
    EXPECT_EQ(auth[3], "");
    EXPECT_EQ(named[3], "");
    EXPECT_EQ(other[3], "");
    // A key in a named header replaces the URL's sign-in part; without a key the sign-in part is sent.
    LemonadeClient signedIn(LemonadeClientConfig{"http://u:p@127.0.0.1:" + std::to_string(mock.port()) + "/api/v1"});
    signedIn.setApiKey("k-named", "api-key");
    signedIn.chatCompletions(request);
    signedIn.setApiKey("");
    signedIn.chatCompletions(request);
    ASSERT_EQ(mock.receivedAuthorization().size(), 6u);
    EXPECT_EQ(mock.receivedAuthorization()[4], "");
    EXPECT_EQ(mock.receivedHeader("api-key")[4], "k-named");
    EXPECT_EQ(mock.receivedAuthorization()[5], "Basic dTpw");

    // An SDK caller can't put the key in a header that isn't one.
    EXPECT_THROW(c.setApiKey("k", "x\r\nInjected"), std::invalid_argument);
    EXPECT_THROW(c.setApiKey("k", "Content-Type"), std::invalid_argument);
}

TEST(LemonadeClientLoad, ALargerLoadedWindowIsNotReloaded) {
    bench::MockLlmServer mock;  // reports mock-model loaded at ctx_size 16384
    LemonadeClient c(LemonadeClientConfig{mock.baseUrl(), "mock-model"});
    c.ensureModelLoaded("mock-model", 8192);
    EXPECT_EQ(mock.loadRequestCount(), 0) << "a smaller request must not evict a larger loaded window";
    c.ensureModelLoaded("mock-model", 16384);
    EXPECT_EQ(mock.loadRequestCount(), 0);
    c.ensureModelLoaded("mock-model", 32768);
    EXPECT_EQ(mock.loadRequestCount(), 1) << "a window too small for the request is still reloaded";
}

namespace {
// A Lemonade whose /health reports `health` and counts /load requests.
struct HealthServer {
    httplib::Server srv;
    std::thread thread;
    std::atomic<int> loads{0};
    std::atomic<int> unloads{0};
    std::mutex mu;
    std::string health;
    int port = 0;
    explicit HealthServer(std::string initial) : health(std::move(initial)) {
        srv.Get("/api/v1/health", [this](const httplib::Request&, httplib::Response& res) {
            std::lock_guard<std::mutex> lock(mu);
            res.set_content(health, "application/json");
        });
        srv.Post("/api/v1/load", [this](const httplib::Request&, httplib::Response& res) {
            ++loads;
            res.set_content("{}", "application/json");
        });
        // A reload at a larger window unloads the model first and waits for /health to drop it.
        srv.Post("/api/v1/unload", [this](const httplib::Request&, httplib::Response& res) {
            ++unloads;
            std::lock_guard<std::mutex> lock(mu);
            health = R"({"status":"ok","all_models_loaded":[]})";
            res.set_content(R"({"status":"success"})", "application/json");
        });
        port = srv.bind_to_any_port("127.0.0.1");
        thread = std::thread([this] { srv.listen_after_bind(); });
        EXPECT_TRUE(testsupport::waitListening(srv));
    }
    ~HealthServer() {
        srv.stop();
        thread.join();
    }
    std::string url() const { return "http://127.0.0.1:" + std::to_string(port) + "/api/v1"; }
};

std::string loadedAt(int ctx) {
    json entry = {{"model_name", "users-model"}, {"type", "llm"}, {"recipe", "llamacpp"},
                  {"recipe_options", json::object()}};
    if (ctx > 0) entry["recipe_options"]["ctx_size"] = ctx;
    return json{{"status", "ok"}, {"model_loaded", "users-model"}, {"all_models_loaded", json::array({entry})}}.dump();
}
}  // namespace

TEST(LemonadeClientLoad, TheUsersModelIsNeverReloadedWhateverItsWindow) {
    for (const int loaded : {8192, 262144, 0}) {
        HealthServer server(loadedAt(loaded));
        LemonadeClient c(LemonadeClientConfig{server.url(), "users-model", 65536});
        c.setUsersServer(true);
        c.ensureModelLoaded();
        EXPECT_EQ(server.loads.load(), 0) << "loaded at " << loaded << " on the user's own server";
    }
}

TEST(LemonadeClientLoad, AGuestReloadsOnlyAWindowItCannotWorkInAndSavesNothing) {
    for (const auto& [loaded, loads] : std::vector<std::pair<int, int>>{{8192, 0}, {16384, 0}, {0, 0}, {4096, 1}}) {
        HealthServer server(loadedAt(loaded));
        LemonadeClient c(LemonadeClientConfig{server.url(), "users-model", 32768});
        c.setUsersServer(true, 8192);
        c.ensureModelLoaded();
        EXPECT_EQ(server.loads.load(), loads) << "loaded at " << loaded;
        EXPECT_EQ(server.unloads.load(), loads) << "loaded at " << loaded;
    }
}

TEST(LemonadeClientLoad, GaiasOwnServerStillReloadsATooSmallWindow) {
    for (const int loaded : {8192, 0}) {
        HealthServer server(loadedAt(loaded));
        LemonadeClient c(LemonadeClientConfig{server.url(), "users-model", 65536});
        c.ensureModelLoaded();
        EXPECT_EQ(server.loads.load(), 1) << "loaded at " << loaded << " on GAIA's server";
        EXPECT_EQ(server.unloads.load(), 1) << "the small window is unloaded before the reload";
    }
    HealthServer large(loadedAt(262144));
    LemonadeClient c(LemonadeClientConfig{large.url(), "users-model", 65536});
    c.ensureModelLoaded();
    EXPECT_EQ(large.loads.load(), 0);
    EXPECT_EQ(large.unloads.load(), 0);
}

TEST(LemonadeClientLoad, AModelMissingFromTheUsersServerIsStillLoaded) {
    HealthServer server(loadedAt(8192));
    LemonadeClient c(LemonadeClientConfig{server.url(), "another-model", 65536});
    c.setUsersServer(true);
    c.ensureModelLoaded();
    EXPECT_EQ(server.loads.load(), 1);
}

// As Lemonade 2026.50.10 reports a loaded Loom model: no ctx_size, its window in max_context_window.
static const char* kLoomHealth =
    R"({"status":"ok","model_loaded":"Qwen4-35B-A3B-Loom","all_models_loaded":[{"model_name":"Qwen4-35B-A3B-Loom",)"
    R"("type":"llm","recipe":"loom","device":"gpu","max_context_window":1048576,"recipe_options":{"loom_args":""}}]})";

TEST(LemonadeLoadedWindow, LoomReadsItsBundleWindowAndLlamacppNeverItsCeiling) {
    const json loom = json::parse(kLoomHealth)["all_models_loaded"][0];
    EXPECT_EQ(loadedContextSize(loom), 1048576);
    json noWindow = loom;
    noWindow.erase("max_context_window");
    EXPECT_EQ(loadedContextSize(noWindow), 0);

    const json llama = {{"model_name", "Qwen4-35B-A3B-GGUF"}, {"recipe", "llamacpp"},
                        {"max_context_window", 262144}, {"recipe_options", {{"llamacpp_backend", "vulkan"}}}};
    EXPECT_EQ(loadedContextSize(llama), 0) << "a llama.cpp ceiling is not its loaded window";
    json loaded = llama;
    loaded["recipe_options"]["ctx_size"] = 65536;
    EXPECT_EQ(loadedContextSize(loaded), 65536);
}

TEST(LemonadeClientLoad, ALoadedLoomModelIsNotReloaded) {
    httplib::Server srv;
    int loads = 0;
    srv.Get("/api/v1/health", [](const httplib::Request&, httplib::Response& res) {
        res.set_content(kLoomHealth, "application/json");
    });
    srv.Post("/api/v1/load", [&loads](const httplib::Request&, httplib::Response& res) {
        ++loads;
        res.set_content("{}", "application/json");
    });
    const int port = srv.bind_to_any_port("127.0.0.1");
    std::thread t([&srv] { srv.listen_after_bind(); });
    EXPECT_TRUE(testsupport::waitListening(srv));
    LemonadeClient c(LemonadeClientConfig{"http://127.0.0.1:" + std::to_string(port) + "/api/v1",
                                          "Qwen4-35B-A3B-Loom"});
    c.ensureModelLoaded("Qwen4-35B-A3B-Loom", 65536);
    EXPECT_EQ(loads, 0) << "a Loom model at its bundle window must not be sent /load again";
    EXPECT_EQ(c.healthCheck().contextSize, 1048576);
    srv.stop();
    t.join();
}

TEST(LemonadeClientLoad, AServerThatFailsItsHealthCheckIsNotAskedToLoad) {
    httplib::Server srv;
    int loads = 0;
    srv.Get("/api/v1/health", [](const httplib::Request&, httplib::Response& res) { res.status = 503; });
    srv.Post("/api/v1/load", [&loads](const httplib::Request&, httplib::Response& res) {
        ++loads;
        res.set_content("{}", "application/json");
    });
    const int port = srv.bind_to_any_port("127.0.0.1");
    std::thread t([&srv] { srv.listen_after_bind(); });
    EXPECT_TRUE(testsupport::waitListening(srv));
    LemonadeClient c(LemonadeClientConfig{"http://127.0.0.1:" + std::to_string(port) + "/api/v1", "m"});
    try {
        c.ensureModelLoaded("m", 8192);
        ADD_FAILURE() << "a failed health check must stop the load";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("did not answer its health check"), std::string::npos) << e.what();
    }
    EXPECT_EQ(loads, 0);
    srv.stop();
    t.join();
}

// Downloaded on the mock (/models) and, in the first half, also in memory (/health).
static const char* kDownloadedModels =
    R"({"object":"list","data":[{"id":"mock-model"},{"id":"Other-Model-GGUF"},{"id":"embed-GGUF"}]})";

TEST(LemonadeClientLoaded, AModelInHealthIsLoadedAndADownloadedOneIsNot) {
    bench::MockLlmServer mock;  // /health reports mock-model loaded
    mock.setModelsList(kDownloadedModels);
    LemonadeClient c(LemonadeClientConfig{mock.baseUrl(), "mock-model"});
    EXPECT_TRUE(c.checkModelLoaded("mock-model"));
    EXPECT_TRUE(c.checkModelLoaded(" Mock-Model ")) << "names compare without case or outer spaces";
    EXPECT_TRUE(c.checkModelLoaded("user.mock-model")) << "a user. prefix names the same model";
    EXPECT_FALSE(c.checkModelLoaded("Other-Model-GGUF")) << "downloaded is not loaded";
    EXPECT_FALSE(c.checkModelLoaded("mock"));

    mock.setHealth(R"({"status":"ok","all_models_loaded":[]})");
    EXPECT_FALSE(c.checkModelLoaded("mock-model")) << "still downloaded, no longer in memory";
    mock.setHealth(R"({"status":"ok"})");
    EXPECT_FALSE(c.checkModelLoaded("mock-model"));
    mock.setHealth(R"({"status":"ok","all_models_loaded":[{"model_name":"user.Mock-Model"},7,{"model_name":3}]})");
    EXPECT_TRUE(c.checkModelLoaded("mock-model"));
}

TEST(LemonadeClientLoaded, StatusListsWhatIsInMemoryNotWhatIsDownloaded) {
    bench::MockLlmServer mock;
    mock.setModelsList(kDownloadedModels);
    mock.setHealth(R"({"status":"ok","all_models_loaded":[)"
                   R"({"model_name":"mock-model","type":"llm","recipe_options":{"ctx_size":16384}},)"
                   R"({"checkpoint":"org/embed-GGUF","type":"embedding"}]})");
    LemonadeClient c(LemonadeClientConfig{mock.baseUrl(), "mock-model"});
    const LemonadeStatus s = c.getStatus();
    EXPECT_TRUE(s.running);
    EXPECT_TRUE(s.error.empty());
    ASSERT_EQ(s.loadedModels.size(), 2u) << "three are downloaded, two are in memory";
    EXPECT_EQ(s.loadedModels[0].value("id", ""), "mock-model");
    EXPECT_EQ(s.loadedModels[0].value("model_name", ""), "mock-model");
    EXPECT_EQ(s.loadedModels[0].value("type", ""), "llm");
    EXPECT_EQ(s.loadedModels[1].value("id", ""), "org/embed-GGUF");

    mock.setHealth(R"({"status":"ok","all_models_loaded":[]})");
    EXPECT_TRUE(c.getStatus().loadedModels.empty());
}

TEST(LemonadeClientLoaded, AServerThatIsDownFailsTheCheckAndIsNamedInTheStatus) {
    LemonadeClient c("http://127.0.0.1:19753");
    try {
        c.checkModelLoaded("mock-model");
        ADD_FAILURE() << "an unreachable server must not read as 'not loaded'";
    } catch (const HttpError& e) {
        const std::string what = e.what();
        EXPECT_NE(what.find("Could not check whether mock-model is loaded"), std::string::npos) << what;
        EXPECT_NE(what.find("http://127.0.0.1:19753/api/v1"), std::string::npos) << what;
        EXPECT_EQ(e.status(), 0);
    }
    const LemonadeStatus s = c.getStatus();
    EXPECT_FALSE(s.running);
    EXPECT_FALSE(s.error.empty()) << "the status says why the server is not running";
}

TEST(LemonadeClientLoaded, AnErrorReplyOrABodyThatIsNotJsonFailsTheCheck) {
    {
        HealthServer server("<html>not lemonade</html>");
        LemonadeClient c(LemonadeClientConfig{server.url(), "m"});
        try {
            c.checkModelLoaded("m");
            ADD_FAILURE() << "a body that is not JSON must not read as 'not loaded'";
        } catch (const HttpError&) {
            ADD_FAILURE() << "the server answered; this is not a transport failure";
        } catch (const std::runtime_error& e) {
            EXPECT_NE(std::string(e.what()).find("not JSON"), std::string::npos) << e.what();
        }
    }
    {
        HealthServer server("[]");
        LemonadeClient c(LemonadeClientConfig{server.url(), "m"});
        EXPECT_THROW(c.checkModelLoaded("m"), std::runtime_error);
    }
    httplib::Server srv;
    srv.Get("/api/v1/health", [](const httplib::Request&, httplib::Response& res) { res.status = 503; });
    const int port = srv.bind_to_any_port("127.0.0.1");
    std::thread t([&srv] { srv.listen_after_bind(); });
    EXPECT_TRUE(testsupport::waitListening(srv));
    LemonadeClient c(LemonadeClientConfig{"http://127.0.0.1:" + std::to_string(port) + "/api/v1", "m"});
    try {
        c.checkModelLoaded("m");
        ADD_FAILURE() << "a 503 must not read as 'not loaded'";
    } catch (const HttpError& e) {
        EXPECT_EQ(e.status(), 503);
    }
    srv.stop();
    t.join();
}

TEST(LemonadeClientEmbeddings, ItemsWithoutAnIndexKeepTheirOrderAndClashesFail) {
    httplib::Server srv;
    std::string reply;
    srv.Post("/api/v1/embeddings", [&reply](const httplib::Request&, httplib::Response& res) {
        res.set_content(reply, "application/json");
    });
    const int port = srv.bind_to_any_port("127.0.0.1");
    std::thread t([&srv] { srv.listen_after_bind(); });
    EXPECT_TRUE(testsupport::waitListening(srv));
    LemonadeClient c(LemonadeClientConfig{"http://127.0.0.1:" + std::to_string(port) + "/api/v1"});

    reply = R"({"data":[{"embedding":[1.0]},{"embedding":[2.0]}]})";
    std::vector<std::vector<float>> vectors;
    EXPECT_NO_THROW(vectors = c.embeddings("embed-model", {"first", "second"}));
    ASSERT_EQ(vectors.size(), 2u);
    ASSERT_EQ(vectors[0].size(), 1u);
    ASSERT_EQ(vectors[1].size(), 1u);
    EXPECT_FLOAT_EQ(vectors[0][0], 1.0f);
    EXPECT_FLOAT_EQ(vectors[1][0], 2.0f);

    reply = R"({"data":[{"index":0,"embedding":[1.0]},{"index":0,"embedding":[2.0]}]})";
    try {
        c.embeddings("embed-model", {"first", "second"});
        ADD_FAILURE() << "two vectors for one input were accepted";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("index 0 twice"), std::string::npos) << e.what();
    }

    reply = R"({"data":[{"index":0,"embedding":[1.0]},{"index":5,"embedding":[2.0]}]})";
    EXPECT_THROW(c.embeddings("embed-model", {"first", "second"}), std::runtime_error);
    srv.stop();
    t.join();
}

// ---------------------------------------------------------------------------
// A reply that never ends, or never stops growing
// ---------------------------------------------------------------------------

namespace {

using Clock = std::chrono::steady_clock;
using std::chrono::milliseconds;

struct Piece {
    int waitMs;
    std::string text;
};

/// A model server whose reply to /chat/completions is written piece by piece: `next(step)`
/// gives the next piece, or nothing to end the reply.
struct PiecewiseServer {
    using Next = std::function<std::optional<Piece>(int step)>;

    httplib::Server server;
    std::thread thread;
    std::atomic<bool> stop{false};
    int port = 0;

    PiecewiseServer(const char* contentType, Next next) {
        server.Post("/api/v1/chat/completions",
                    [this, contentType, next](const httplib::Request&, httplib::Response& res) {
                        auto step = std::make_shared<int>(0);
                        res.set_chunked_content_provider(
                            contentType, [this, next, step](size_t, httplib::DataSink& sink) {
                                const std::optional<Piece> piece = next((*step)++);
                                if (!piece) {
                                    sink.done();
                                    return true;
                                }
                                for (int waited = 0; waited < piece->waitMs && !stop.load(); waited += 10) {
                                    std::this_thread::sleep_for(milliseconds(10));
                                }
                                if (stop.load()) return false;
                                return sink.write(piece->text.data(), piece->text.size());
                            });
                    });
        port = server.bind_to_any_port("127.0.0.1");
        thread = std::thread([this] { server.listen_after_bind(); });
        server.wait_until_ready();
    }
    ~PiecewiseServer() {
        stop = true;
        server.stop();
        thread.join();
    }
    std::string baseUrl() const { return "http://127.0.0.1:" + std::to_string(port); }
};

struct Outcome {
    bool ended = false;   // returned or threw before the wait ran out
    std::string error;    // what it threw, empty when it returned
    long long tookMs = 0;
};

/// Runs `call` for at most `ms`; the server is stopped afterwards so the call always ends.
template <typename Call>
Outcome runFor(PiecewiseServer& server, int ms, Call call) {
    Outcome out;
    const auto start = Clock::now();
    auto done = std::async(std::launch::async, [&] {
        try {
            call();
        } catch (const std::exception& e) {
            out.error = e.what();
        }
        out.tookMs = std::chrono::duration_cast<milliseconds>(Clock::now() - start).count();
    });
    out.ended = done.wait_for(milliseconds(ms)) == std::future_status::ready;
    server.stop = true;
    done.wait();
    return out;
}

std::string tokenEvent(const std::string& text) {
    return "data: " + json{{"choices", json::array({{{"delta", {{"content", text}}}}})}}.dump() + "\n\n";
}

const json kRequest = {{"model", "mock-model"}, {"messages", json::array()}};
const std::string kKeepAlive = ": keepalive\n\n";

std::string repeated(const std::string& unit, size_t atLeast) {
    std::string out;
    while (out.size() < atLeast) out += unit;
    return out;
}

}  // namespace

TEST(LemonadeClientReplyLimits, AnInvalidListAndATruncatedStreamRemainDistinct) {
    for (const bool complete : {false, true}) {
        SCOPED_TRACE(complete);
        PiecewiseServer server("text/event-stream", [complete](int step) -> std::optional<Piece> {
            if (step == 0) return Piece{0, "data: {\"choices\":[{\"delta\":{\"tool_calls\":{}}}]}\n\n"};
            if (step == 1 && complete) return Piece{0, "data: [DONE]\n\n"};
            return std::nullopt;
        });
        LemonadeClient client(server.baseUrl());
        std::vector<ToolCall> calls(1);
        const auto out = runFor(server, 10000, [&] {
            client.chatCompletionsStreaming(kRequest, [](const std::string&) {}, calls, 2);
        });
        EXPECT_TRUE(out.ended);
        EXPECT_TRUE(calls.empty());
        EXPECT_NE(out.error.find(complete ? "invalid list of tool calls" : "before [DONE]"), std::string::npos)
            << out.error;
    }
}

TEST(LemonadeClientReplyLimits, AStreamOfKeepAlivesAloneEndsAtTheTimeLimit) {
    const std::string burst = repeated(kKeepAlive, 32 * 1024);
    PiecewiseServer server("text/event-stream", [&](int) { return Piece{20, burst}; });
    LemonadeClient client(server.baseUrl());
    const Outcome out = runFor(server, 30000, [&] {
        client.chatCompletionsStreaming(kRequest, [](const std::string&) {}, 2);
    });

    EXPECT_TRUE(out.ended) << "a streamed reply of keep-alive lines alone outlived its 2 s limit";
    EXPECT_GE(out.tookMs, 1900);
    EXPECT_NE(out.error.find("no new output for 2s"), std::string::npos) << out.error;
    EXPECT_NE(out.error.find("/chat/completions"), std::string::npos) << out.error;
}

TEST(LemonadeClientReplyLimits, AStreamOfEmptyEventsEndsAtTheTimeLimit) {
    const std::string burst = repeated("data: {\"choices\":[{\"delta\":{}}]}\n\ndata:\n\n", 8 * 1024);
    PiecewiseServer server("text/event-stream", [&](int) { return Piece{20, burst}; });
    LemonadeClient client(server.baseUrl());
    const Outcome out = runFor(server, 30000, [&] {
        client.chatCompletionsStreaming(kRequest, [](const std::string&) {}, 2);
    });

    EXPECT_TRUE(out.ended);
    EXPECT_NE(out.error.find("no new output for 2s"), std::string::npos) << out.error;
}

TEST(LemonadeClientReplyLimits, AStreamThatKeepsProducingRunsPastTheTimeLimit) {
    // At least three seconds of output against a two-second limit: a token, a keep-alive, and
    // again. The pieces come far closer together than the limit, so a slow machine can't make
    // one of them late.
    PiecewiseServer server("text/event-stream", [](int step) -> std::optional<Piece> {
        if (step == 100) return Piece{0, "data: [DONE]\n\n"};
        if (step > 100) return std::nullopt;
        return Piece{30, step % 2 == 0 ? tokenEvent("t") : kKeepAlive};
    });
    LemonadeClient client(server.baseUrl());
    std::string answer;
    const Outcome out = runFor(server, 120000, [&] {
        client.chatCompletionsStreaming(kRequest, [&](const std::string& t) { answer += t; }, 2);
    });

    EXPECT_TRUE(out.ended);
    EXPECT_EQ(out.error, "");
    EXPECT_EQ(answer, std::string(50, 't'));
    EXPECT_GE(out.tookMs, 2900) << "the reply must run past its 2 s limit for this to prove anything";
}

TEST(LemonadeClientReplyLimits, ReasoningAndToolCallPiecesKeepAStreamAlive) {
    PiecewiseServer server("text/event-stream", [](int step) -> std::optional<Piece> {
        if (step < 50) return Piece{30, "data: {\"choices\":[{\"delta\":{\"reasoning_content\":\"hm \"}}]}\n\n"};
        if (step == 50) {
            return Piece{30, "data: {\"choices\":[{\"delta\":{\"tool_calls\":[{\"index\":0,\"id\":\"c1\","
                              "\"function\":{\"name\":\"wipe\",\"arguments\":\"\"}}]}}]}\n\n"};
        }
        if (step < 100) {
            return Piece{30, "data: {\"choices\":[{\"delta\":{\"tool_calls\":[{\"index\":0,"
                              "\"function\":{\"arguments\":\" \"}}]}}]}\n\n"};
        }
        if (step == 100) return Piece{0, "data: [DONE]\n\n"};
        return std::nullopt;
    });
    LemonadeClient client(server.baseUrl());
    std::vector<ToolCall> calls;
    const Outcome out = runFor(server, 120000, [&] {
        client.chatCompletionsStreaming(kRequest, [](const std::string&) {}, calls, 2);
    });

    EXPECT_TRUE(out.ended);
    EXPECT_EQ(out.error, "");
    EXPECT_GE(out.tookMs, 2900) << "the reply must run past its 2 s limit for this to prove anything";
    ASSERT_EQ(calls.size(), 1u);
    EXPECT_EQ(calls[0].name, "wipe");
}

TEST(LemonadeClientReplyLimits, ASlowFirstTokenInsideTheLimitIsWaitedFor) {
    // Silence, then keep-alives, as a server does while it loads the model.
    PiecewiseServer server("text/event-stream", [](int step) -> std::optional<Piece> {
        if (step == 0) return Piece{1000, kKeepAlive};
        if (step < 5) return Piece{50, kKeepAlive};
        if (step == 5) return Piece{0, tokenEvent("ready") + "data: [DONE]\n\n"};
        return std::nullopt;
    });
    LemonadeClient client(server.baseUrl());
    std::string answer;
    const Outcome out = runFor(server, 120000, [&] {
        client.chatCompletionsStreaming(kRequest, [&](const std::string& t) { answer += t; }, 30);
    });

    EXPECT_EQ(out.error, "");
    EXPECT_EQ(answer, "ready");
}

TEST(LemonadeClientReplyLimits, TheSameTokenCountsOverAndOverEndAtTheTimeLimit) {
    // Counts that never change are no new output, however often they are sent.
    const std::string usage = "data: {\"choices\":[],\"usage\":{\"prompt_tokens\":5,\"completion_tokens\":0}}\n\n";
    PiecewiseServer server("text/event-stream", [&](int) { return Piece{50, usage}; });
    LemonadeClient client(server.baseUrl());
    const Outcome out = runFor(server, 15000, [&] {
        client.chatCompletionsStreaming(kRequest, [](const std::string&) {}, 2);
    });

    EXPECT_TRUE(out.ended) << "repeated token counts alone kept a 2 s stream open past 15 s";
    EXPECT_NE(out.error.find("no new output for 2s"), std::string::npos) << out.error;
}

TEST(LemonadeClientReplyLimits, ChangingTokenCountsKeepAStreamAlive) {
    PiecewiseServer server("text/event-stream", [](int step) -> std::optional<Piece> {
        if (step == 100) return Piece{0, "data: [DONE]\n\n"};
        if (step > 100) return std::nullopt;
        return Piece{30, "data: {\"choices\":[],\"usage\":{\"prompt_tokens\":5,\"completion_tokens\":" +
                             std::to_string(step) + "}}\n\n"};
    });
    LemonadeClient client(server.baseUrl());
    const Outcome out = runFor(server, 120000, [&] {
        client.chatCompletionsStreaming(kRequest, [](const std::string&) {}, 2);
    });

    EXPECT_TRUE(out.ended);
    EXPECT_EQ(out.error, "");
    EXPECT_GE(out.tookMs, 2900) << "the reply must run past its 2 s limit for this to prove anything";
}

TEST(LemonadeClientReplyLimits, KeepAlivesAfterTheLastTokenEndTheStreamAtTheLimit) {
    PiecewiseServer server("text/event-stream", [](int step) -> std::optional<Piece> {
        if (step < 3) return Piece{20, tokenEvent("t")};
        return Piece{20, kKeepAlive};
    });
    LemonadeClient client(server.baseUrl());
    std::string answer;
    const Outcome out = runFor(server, 30000, [&] {
        client.chatCompletionsStreaming(kRequest, [&](const std::string& t) { answer += t; }, 2);
    });

    EXPECT_TRUE(out.ended);
    EXPECT_EQ(answer, "ttt");
    EXPECT_NE(out.error.find("no new output for 2s"), std::string::npos) << out.error;
}

TEST(LemonadeClientReplyLimits, AStreamedReplyIsKeptUpToTheSizeLimitAndNoFurther) {
    const std::string tail = tokenEvent("hi") + "data: [DONE]\n\n";
    constexpr size_t kLimit = 4096;
    for (const size_t size : {kLimit - 1, kLimit, kLimit + 1}) {
        // Padded with a comment line so the whole reply is exactly `size` bytes.
        const std::string reply = ":" + std::string(size - tail.size() - 2, 'p') + "\n" + tail;
        ASSERT_EQ(reply.size(), size);
        PiecewiseServer server("text/event-stream", [&](int step) -> std::optional<Piece> {
            if (step == 0) return Piece{0, reply};
            return std::nullopt;
        });
        LemonadeClient client(server.baseUrl());
        client.setMaxReplyBytes(kLimit);
        std::string raw;
        const Outcome out = runFor(server, 120000, [&] {
            raw = client.chatCompletionsStreaming(kRequest, [](const std::string&) {}, 60);
        });
        if (size <= kLimit) {
            EXPECT_EQ(out.error, "") << size;
            EXPECT_EQ(raw.size(), size);
        } else {
            EXPECT_NE(out.error.find("4096-byte limit"), std::string::npos) << size << ": " << out.error;
            EXPECT_NE(out.error.find("setMaxReplyBytes"), std::string::npos) << out.error;
        }
    }
}

TEST(LemonadeClientReplyLimits, AStreamThatNeverStopsGrowingEndsAtTheSizeLimit) {
    // Every piece is new output, so only the size limit can end it.
    const std::string burst = repeated(tokenEvent("more"), 64 * 1024);
    PiecewiseServer server("text/event-stream", [&](int) { return Piece{1, burst}; });
    LemonadeClient client(server.baseUrl());
    client.setMaxReplyBytes(2u << 20);
    size_t tokens = 0;
    const Outcome out = runFor(server, 120000, [&] {
        client.chatCompletionsStreaming(kRequest, [&](const std::string&) { ++tokens; }, 60);
    });

    EXPECT_TRUE(out.ended);
    EXPECT_NE(out.error.find("2097152-byte limit"), std::string::npos) << out.error;
    EXPECT_LE(tokens * tokenEvent("more").size(), (2u << 20));
}

namespace {
/// One streamed delta that begins tool call number `index` with complete arguments.
std::string toolCallEvent(int index) {
    return "data: " +
           json{{"choices",
                 json::array({{{"delta",
                                {{"tool_calls",
                                  json::array({{{"index", index},
                                                {"id", "call_" + std::to_string(index)},
                                                {"type", "function"},
                                                {"function",
                                                 {{"name", "add"},
                                                  {"arguments", "{\"a\":" + std::to_string(index) + "}"}}}}})}}}}})}}
               .dump() +
           "\n\n";
}
}  // namespace

TEST(LemonadeClientReplyLimits, AStreamThatKeepsBeginningToolCallsIsCutOffAtTheCallCap) {
    // A looping model: one more tool call every 20 ms, for as long as anyone reads (#10968).
    PiecewiseServer server("text/event-stream", [](int step) { return Piece{20, toolCallEvent(step)}; });
    LemonadeClient client(server.baseUrl());
    client.setMaxToolCallsPerReply(48);
    std::vector<ToolCall> calls;
    bool flood = false;
    const Outcome out = runFor(server, 30000, [&] {
        try {
            client.chatCompletionsStreaming(kRequest, [](const std::string&) {}, calls, 60);
        } catch (const ToolCallFlood& e) {
            flood = true;
            EXPECT_EQ(e.limit, 48u);
            EXPECT_NE(std::string(e.what()).find("more than 48 tool calls"), std::string::npos) << e.what();
            EXPECT_NE(std::string(e.what()).find("none of them ran"), std::string::npos) << e.what();
        }
    });

    EXPECT_TRUE(out.ended);
    EXPECT_TRUE(flood) << out.error;
    EXPECT_TRUE(calls.empty()) << "a cut-off reply hands back no calls to run";
    // About 1 s at 20 ms a call; a stream read to the end runs the full 30 s. Slow CI hosts need the margin.
    EXPECT_LT(out.tookMs, 15000) << "the stream was read past the 49th call";
}

TEST(LemonadeClientReplyLimits, WithoutACallCapEveryStreamedToolCallIsKept) {
    PiecewiseServer server("text/event-stream", [](int step) -> std::optional<Piece> {
        if (step < 60) return Piece{0, toolCallEvent(step)};
        if (step == 60) return Piece{0, "data: [DONE]\n\n"};
        return std::nullopt;
    });
    LemonadeClient client(server.baseUrl());
    EXPECT_EQ(client.maxToolCallsPerReply(), 0u);
    std::vector<ToolCall> calls;
    const Outcome out = runFor(server, 30000, [&] {
        client.chatCompletionsStreaming(kRequest, [](const std::string&) {}, calls, 60);
    });

    EXPECT_EQ(out.error, "");
    EXPECT_EQ(calls.size(), 60u);
}

TEST(LemonadeClientReplyLimits, AReplyBodyThatNeverEndsIsCutOffAtTheTimeLimit) {
    const std::string burst(32 * 1024, ' ');
    PiecewiseServer server("application/json", [&](int) { return Piece{20, burst}; });
    LemonadeClient client(server.baseUrl());
    const Outcome out = runFor(server, 30000, [&] { client.chatCompletions(kRequest, 2); });

    EXPECT_TRUE(out.ended) << "a reply body that never ended outlived its 2 s limit";
    EXPECT_GE(out.tookMs, 1900);
    EXPECT_NE(out.error.find("2s"), std::string::npos) << out.error;
    EXPECT_NE(out.error.find("/chat/completions"), std::string::npos) << out.error;
}

TEST(LemonadeClientReplyLimits, AReplyBodyThatArrivesSlowlyInsideTheLimitIsReturnedWhole) {
    const std::string body = R"({"choices":[{"message":{"role":"assistant","content":"Hello"}}]})";
    PiecewiseServer server("application/json", [&](int step) -> std::optional<Piece> {
        if (step == 0) return Piece{1000, body.substr(0, 10)};
        if (step == 1) return Piece{100, body.substr(10)};
        return std::nullopt;
    });
    LemonadeClient client(server.baseUrl());
    std::string got;
    const Outcome out = runFor(server, 120000, [&] { got = client.chatCompletions(kRequest, 30); });

    EXPECT_EQ(out.error, "");
    EXPECT_EQ(got, body);
}

TEST(LemonadeClientReplyLimits, AReplyBodyIsKeptUpToTheSizeLimitAndNoFurther) {
    constexpr size_t kLimit = 4096;
    const std::string head = R"({"choices":[{"message":{"role":"assistant","content":")";
    const std::string tail = R"("}}]})";
    for (const size_t size : {kLimit - 1, kLimit, kLimit + 1, kLimit * 100}) {
        const std::string body = head + std::string(size - head.size() - tail.size(), 'x') + tail;
        bench::MockLlmServer mock;
        mock.pushResponse(body);
        LemonadeClient client(mock.baseUrl());
        client.setMaxReplyBytes(kLimit);
        if (size <= kLimit) {
            EXPECT_EQ(client.chatCompletions(kRequest, 60), body) << size;
            continue;
        }
        try {
            client.chatCompletions(kRequest, 60);
            ADD_FAILURE() << "a " << size << "-byte reply was kept past a " << kLimit << "-byte limit";
        } catch (const std::exception& e) {
            EXPECT_NE(std::string(e.what()).find("4096-byte limit"), std::string::npos) << e.what();
        }
    }
}

TEST(LemonadeClientReplyLimits, AnErrorReplyStillReportsItsStatusAndWholeBody) {
    bench::MockLlmServer mock;
    const std::string body = R"({"error":{"message":")" + std::string(2000, 'e') + R"( exceeds the available context size"}})";
    mock.pushResponse(body, 500);
    LemonadeClient client(mock.baseUrl());
    try {
        client.chatCompletions(kRequest, 60);
        ADD_FAILURE() << "an HTTP 500 was returned as a reply";
    } catch (const HttpError& e) {
        EXPECT_EQ(e.status(), 500);
        EXPECT_EQ(e.body(), body);
    }
}

TEST(LemonadeClientReplyEnd, AReplyThatEndsWithoutTheServerSayingItIsFinishedIsAnError) {
    const std::string usage = "data: {\"choices\":[],\"usage\":{\"prompt_tokens\":5,\"completion_tokens\":1}}\n\n";
    for (const std::string& reply : {tokenEvent("The heron walked "), tokenEvent("The heron walked ") + usage,
                                     std::string("data: {\"choices\":[{\"delta\":{\"reasoning_content\":\"hm\"}}]}\n\n"),
                                     std::string("data: {\"choices\":[{\"delta\":{\"reasoning\":\"hm\"}}]}\n\n")}) {
        SCOPED_TRACE(reply);
        // Chunked, with its last chunk sent: the HTTP reply itself is whole.
        PiecewiseServer server("text/event-stream", [&](int step) -> std::optional<Piece> {
            if (step == 0) return Piece{0, reply};
            return std::nullopt;
        });
        LemonadeClient client(server.baseUrl());
        const Outcome out = runFor(server, 60000, [&] {
            try {
                client.chatCompletionsStreaming(kRequest, [](const std::string&) {}, 30);
                ADD_FAILURE() << "a cut-off reply was returned as a whole one";
            } catch (const HttpError& e) {
                EXPECT_EQ(e.transport(), TransportFailure::EndedEarly) << e.what();
                EXPECT_EQ(e.status(), 0);
            }
        });
        EXPECT_EQ(out.error, "");
    }
}

TEST(LemonadeClientReplyEnd, ValidRepliesLabeledHtmlStillWork) {
    for (const bool streaming : {false, true}) {
        SCOPED_TRACE(streaming);
        const std::string body = streaming ? tokenEvent("hi") + "data: [DONE]\n\n"
                                           : R"({"choices":[{"message":{"role":"assistant","content":"hi"}}]})";
        PiecewiseServer server("text/html; charset=utf-8", [&](int step) -> std::optional<Piece> {
            if (step == 0) return Piece{0, body};
            return std::nullopt;
        });
        LemonadeClient client(server.baseUrl());
        if (streaming) {
            std::string got;
            client.chatCompletionsStreaming(kRequest, [&](const std::string& s) { got += s; }, 5);
            EXPECT_EQ(got, "hi");
        } else {
            EXPECT_EQ(client.chatCompletions(kRequest, 5), body);
        }
    }
}

TEST(LemonadeClientReplyEnd, AWebPageIsRejectedWithoutQuotingIt) {
    PiecewiseServer server("Text/HTML; charset=UTF-8", [](int step) -> std::optional<Piece> {
        if (step == 0) return Piece{0, "<form>private sign-in details</form>"};
        return std::nullopt;
    });
    LemonadeClient client(server.baseUrl());
    for (bool streaming : {false, true}) {
        SCOPED_TRACE(streaming);
        try {
            if (streaming) client.chatCompletionsStreaming(kRequest, [](const std::string&) { ADD_FAILURE(); }, 5);
            else client.chatCompletions(kRequest, 5);
            FAIL() << "accepted a web page as a reply";
        } catch (const HttpError& e) {
            EXPECT_EQ(e.status(), 200);
            EXPECT_NE(std::string(e.what()).find("web page"), std::string::npos) << e.what();
            EXPECT_EQ(std::string(e.what()).find("private"), std::string::npos);
            EXPECT_TRUE(e.body().empty());
        }
    }
}

TEST(LemonadeClientReplyEnd, AFinishReasonOrDoneAloneIsAWholeReply) {
    const std::string finish = "data: {\"choices\":[{\"delta\":{},\"finish_reason\":\"stop\"}]}\n\n";
    const std::string last = "data: {\"choices\":[{\"delta\":{\"content\":\"hi\"},\"finish_reason\":\"stop\"}]}";
    for (const std::string& reply : {tokenEvent("hi") + finish, tokenEvent("hi") + "data: [DONE]\n\n",
                                     tokenEvent("hi") + "data: [DONE]", last}) {
        SCOPED_TRACE(reply);
        PiecewiseServer server("text/event-stream", [&](int step) -> std::optional<Piece> {
            if (step == 0) return Piece{0, reply};
            return std::nullopt;
        });
        LemonadeClient client(server.baseUrl());
        std::string answer;
        const Outcome out = runFor(server, 60000, [&] {
            client.chatCompletionsStreaming(kRequest, [&](const std::string& t) { answer += t; }, 30);
        });
        EXPECT_EQ(out.error, "");
        EXPECT_EQ(answer, "hi");
    }
}

TEST(LemonadeClientReplyEnd, APlainJsonReplyToAStreamedRequestIsReturnedAsItCame) {
    const std::string body = R"({"choices":[{"message":{"role":"assistant","content":"<html>hi</html>"}}]})";
    bench::MockLlmServer mock;
    mock.pushResponse(body);
    LemonadeClient client(mock.baseUrl());
    EXPECT_EQ(client.chatCompletionsStreaming(kRequest, [](const std::string&) {}, 30), body);
}

TEST(LemonadeClientReplyEnd, AReplyTheCallerStoppedIsCancelledNotCutOff) {
    PiecewiseServer server("text/event-stream", [](int) { return Piece{10, tokenEvent("t")}; });
    LemonadeClient client(server.baseUrl());
    std::atomic<bool> stop{false};
    client.setAbortCheck([&] { return stop.load(); });
    const Outcome out = runFor(server, 60000, [&] {
        client.chatCompletionsStreaming(kRequest, [&](const std::string&) { stop = true; }, 30);
    });
    // Whichever thread sees the stop first words it: "the request was cancelled" or "was cancelled before …".
    EXPECT_NE(out.error.find("was cancelled"), std::string::npos) << out.error;
}

TEST(LemonadeClientReplyEnd, CancelBeforeSendingDoesNotCreateAnUnpricedCall) {
    PiecewiseServer server("text/event-stream", [](int) { return Piece{10, tokenEvent("t")}; });
    LemonadeClient client(server.baseUrl());
    client.setAbortCheck([] { return true; });
    EXPECT_THROW(client.chatCompletionsStreaming(kRequest, [](const std::string&) {}, 30), HttpCancelledBeforeSend);
}

TEST(LemonadeClientReplyEnd, CancelKeepsTheCountSentBeforeTheLastVisibleToken) {
    for (int pause : {10, 500}) {
        SCOPED_TRACE(pause);
        const std::string usage = "data: {\"choices\":[],\"usage\":{\"prompt_tokens\":41,\"completion_tokens\":0}}\n\n";
        PiecewiseServer server("text/event-stream", [&](int step) {
            return step == 0 ? Piece{10, usage + tokenEvent("t")} : Piece{pause, tokenEvent("more")};
        });
        LemonadeClient client(server.baseUrl());
        std::atomic<bool> stop{false};
        client.setAbortCheck([&] { return stop.load(); });
        UsageStats received;
        const Outcome out = runFor(server, 60000, [&] {
            try {
                client.chatCompletionsStreaming(kRequest, [&](const std::string&) { stop = true; }, 30);
            } catch (const CancelledChatStream& e) {
                received = e.usage;
                throw;
            }
        });
        ASSERT_TRUE(out.ended);
        EXPECT_NE(out.error.find("was cancelled"), std::string::npos) << out.error;
        EXPECT_TRUE(received.incomplete);
        EXPECT_EQ(received.reported().input, 41);
        EXPECT_EQ(received.reported().output, 0);
    }
}

TEST(LemonadeClientReplyLimits, ASizeLimitOfZeroIsRefused) {
    LemonadeClient client("http://127.0.0.1:1");
    EXPECT_THROW(client.setMaxReplyBytes(0), std::invalid_argument);
    EXPECT_EQ(client.maxReplyBytes(), LEMONADE_MAX_REPLY_BYTES);
}

TEST(LemonadeClientReplyLimits, TwoTokenCountsSentByTurnsEndAtTheTimeLimit) {
    // Counts that go back and forth are no new output either.
    PiecewiseServer server("text/event-stream", [](int step) {
        return Piece{50, "data: {\"choices\":[],\"usage\":{\"prompt_tokens\":5,\"completion_tokens\":" +
                             std::to_string(step % 2) + "}}\n\n"};
    });
    LemonadeClient client(server.baseUrl());
    const Outcome out = runFor(server, 15000, [&] {
        client.chatCompletionsStreaming(kRequest, [](const std::string&) {}, 2);
    });
    EXPECT_TRUE(out.ended) << "alternating token counts kept a 2 s stream open past 15 s";
    EXPECT_NE(out.error.find("no new output for 2s"), std::string::npos) << out.error;
}

TEST(LemonadeClientReplyLimits, UnchangedTokenCountsWithAChangingExtraFieldEndAtTheTimeLimit) {
    PiecewiseServer server("text/event-stream", [](int step) {
        return Piece{50, "data: {\"choices\":[],\"usage\":{\"prompt_tokens\":5,\"completion_tokens\":0,"
                         "\"created\":" + std::to_string(step) + "}}\n\n"};
    });
    LemonadeClient client(server.baseUrl());
    const Outcome out = runFor(server, 15000, [&] {
        client.chatCompletionsStreaming(kRequest, [](const std::string&) {}, 2);
    });
    EXPECT_TRUE(out.ended) << "a changing non-count field kept a 2 s stream open past 15 s";
    EXPECT_NE(out.error.find("no new output for 2s"), std::string::npos) << out.error;
}

TEST(LemonadeClientReplyLimits, TheSameTokenCountsWithKeysReorderedEndAtTheTimeLimit) {
    PiecewiseServer server("text/event-stream", [](int step) {
        return Piece{50, step % 2 ? "data: {\"choices\":[],\"usage\":{\"prompt_tokens\":5,\"completion_tokens\":0}}\n\n"
                                  : "data: {\"choices\":[],\"usage\":{\"completion_tokens\":0,\"prompt_tokens\":5}}\n\n"};
    });
    LemonadeClient client(server.baseUrl());
    const Outcome out = runFor(server, 15000, [&] {
        client.chatCompletionsStreaming(kRequest, [](const std::string&) {}, 2);
    });
    EXPECT_TRUE(out.ended);
    EXPECT_NE(out.error.find("no new output for 2s"), std::string::npos) << out.error;
}

// ---------------------------------------------------------------------------
// Load parity: llamacpp_args, llamacpp_backend, save_options, /unload settle,
// normalized model matching, and HTTP 200 error bodies
// ---------------------------------------------------------------------------

namespace {

// Hardware facts a test keeps go to a file of its own, never the real ~/.gaia.
struct TempFactsFile {
    std::filesystem::path path;

    TempFactsFile() {
        static std::atomic<int> n{0};
        path = std::filesystem::temp_directory_path() /
               testsupport::perProcess("gaia_hardware_facts_" + std::to_string(++n));
        std::filesystem::remove_all(path);
        hardware_facts::testing::setFactsFile(path / "lemonade-hardware.json");
    }

    ~TempFactsFile() {
        hardware_facts::testing::setFactsFile(sharedFile());
        std::error_code ec;
        std::filesystem::remove_all(path, ec);
    }

    static std::filesystem::path sharedFile() {
        return std::filesystem::temp_directory_path() / testsupport::perProcess("gaia_hardware_facts") /
               "lemonade-hardware.json";
    }
};

// A root with no GPU under it, so no test is judged by the machine running it.
std::filesystem::path emptyPc() {
    return std::filesystem::temp_directory_path() / testsupport::perProcess("gaia_no_gpu_here");
}

class FactsOutsideTheRealHome : public ::testing::Environment {
public:
    void SetUp() override {
        hardware_facts::testing::setFactsFile(TempFactsFile::sharedFile());
        gpu_linux::testing::setRoot(emptyPc());
    }
};
const auto* const kFactsOutsideTheRealHome = ::testing::AddGlobalTestEnvironment(new FactsOutsideTheRealHome);

struct TempGaiaConfig {
    testsupport::EnvGuard configFile{"GAIA_CONFIG_FILE"};
    testsupport::EnvGuard configDir{"GAIA_CONFIG_DIR"};
    testsupport::EnvGuard gaiaHome{"GAIA_HOME"};
    testsupport::EnvGuard envUrl{"LEMONADE_BASE_URL"};
    testsupport::EnvGuard embedded{"GAIA_LEMONADE_EMBEDDED"};
    std::filesystem::path dir;
    std::filesystem::path path;

    explicit TempGaiaConfig(const json& cfg = json::object()) {
        dir = std::filesystem::temp_directory_path() /
              testsupport::perProcess("gaia_lemonade_load_parity");
        std::filesystem::create_directories(dir);
        path = dir / "config.json";
        std::ofstream out(path, std::ios::binary);
        out << cfg.dump();
        out.close();
        configFile.set(path.u8string());
        configDir.clear();
        gaiaHome.clear();
        envUrl.clear();
        embedded.clear();
    }

    ~TempGaiaConfig() {
        std::error_code ec;
        std::filesystem::remove_all(dir, ec);
    }
};

struct LoadParityMockServer {
    httplib::Server srv;
    std::thread     thread;
    int             port = 0;

    mutable std::mutex        mu;
    json                      health = {{"status", "ok"}, {"all_models_loaded", json::array()}};
    json                      models = {{"data", json::array()}};
    int                       modelsStatus = 200;
    json                      systemInfo = {{"recipes", {{"llamacpp", {{"default_backend", "metal"}}}}},
                                            {"devices", {{"metal", {{"available", true}}}}}};
    int                       systemInfoStatus = 200;
    std::chrono::seconds      systemInfoDelay{0};
    int                       systemInfoCalls = 0;
    bool                      stopping = false;
    std::condition_variable   released;
    json                      loadReply = {{"status", "ok"}};
    int                       loadStatus = 200;
    int                       unloadStatus = 200;
    std::string               unloadReply = R"({"status":"ok"})";
    bool                      unloadClearsHealth = true;
    int                       healthPollsBeforeUnloadSettle = 0;
    int                       healthPollsSinceUnload = 0;
    std::vector<std::string>  callOrder;
    std::vector<json>         loadBodies;
    std::vector<json>         unloadBodies;

    LoadParityMockServer() {
        srv.Get("/api/v1/health", [this](const httplib::Request&, httplib::Response& res) {
            std::lock_guard<std::mutex> lk(mu);
            if (!unloadBodies.empty() && unloadClearsHealth) {
                if (healthPollsSinceUnload >= healthPollsBeforeUnloadSettle) {
                    health["all_models_loaded"] = json::array();
                }
                ++healthPollsSinceUnload;
            }
            res.set_content(health.dump(), "application/json");
        });
        srv.Get("/api/v1/models", [this](const httplib::Request&, httplib::Response& res) {
            std::lock_guard<std::mutex> lk(mu);
            res.status = modelsStatus;
            res.set_content(models.dump(), "application/json");
        });
        srv.Get("/api/v1/system-info", [this](const httplib::Request&, httplib::Response& res) {
            std::unique_lock<std::mutex> lk(mu);
            ++systemInfoCalls;
            released.wait_for(lk, systemInfoDelay, [this] { return stopping; });
            res.status = systemInfoStatus;
            res.set_content(systemInfo.dump(), "application/json");
        });
        srv.Post("/api/v1/unload", [this](const httplib::Request& req, httplib::Response& res) {
            std::lock_guard<std::mutex> lk(mu);
            callOrder.push_back("unload");
            unloadBodies.push_back(req.body.empty() ? json::object() : json::parse(req.body));
            res.status = unloadStatus;
            res.set_content(unloadReply, "application/json");
        });
        srv.Post("/api/v1/load", [this](const httplib::Request& req, httplib::Response& res) {
            std::lock_guard<std::mutex> lk(mu);
            callOrder.push_back("load");
            loadBodies.push_back(json::parse(req.body));
            res.status = loadStatus;
            res.set_content(loadReply.dump(), "application/json");
        });
        port = srv.bind_to_any_port("127.0.0.1");
        thread = std::thread([this] { srv.listen_after_bind(); });
        srv.wait_until_ready();
    }

    ~LoadParityMockServer() {
        {
            std::lock_guard<std::mutex> lk(mu);
            stopping = true;
        }
        released.notify_all();
        srv.stop();
        if (thread.joinable()) thread.join();
    }

    std::string baseUrl() const { return "http://127.0.0.1:" + std::to_string(port) + "/api/v1"; }
};

} // namespace

TEST(LemonadeClientLoadParity, SendsChatLlamacppArgsAndSaveOptionsWithoutVulkanOverrideOnMetal) {
    TempGaiaConfig cfg;
    LoadParityMockServer srv;
    srv.models = {
        {"data", json::array({{{"id", "Gemma-4-E4B-it-GGUF"}, {"recipe", "llamacpp"}}})},
    };
    LemonadeClient c(LemonadeClientConfig{srv.baseUrl()});
    c.loadModel("Gemma-4-E4B-it-GGUF", 65536);

    ASSERT_EQ(srv.loadBodies.size(), 1u);
    const json& sent = srv.loadBodies[0];
    EXPECT_EQ(sent.value("model_name", ""), "Gemma-4-E4B-it-GGUF");
    EXPECT_EQ(sent.value("ctx_size", 0), 65536);
    EXPECT_EQ(sent.value("llamacpp_args", ""), LEMONADE_CHAT_LLAMACPP_ARGS);
    EXPECT_TRUE(sent.value("save_options", false));
    EXPECT_FALSE(sent.contains("llamacpp_backend"));
}

TEST(LemonadeClientLoadParity, AddsGpuTokenEmbdOnlyOnVulkanWithGpuAndNeverForQwen4) {
    TempGaiaConfig cfg;
    LoadParityMockServer srv;
    srv.models = {
        {"data", json::array({
                     {{"id", "Gemma-4-E4B-it-GGUF"}, {"recipe", "llamacpp"}},
                     {{"id", "user.Qwen4-35B-A3B-GGUF"}, {"recipe", "llamacpp"}},
                 })},
    };
    srv.systemInfo = {
        {"recipes", {{"llamacpp", {{"default_backend", "vulkan"}}}}},
        {"devices", {{"amd_igpu", {{"name", "Radeon 8060S"}, {"available", true}}}}},
    };

    LemonadeClient c(LemonadeClientConfig{srv.baseUrl()});
    c.loadModel("Gemma-4-E4B-it-GGUF", 65536);
    c.loadModel("Qwen4-35B-A3B-GGUF", 65536);

    ASSERT_EQ(srv.loadBodies.size(), 2u);
    EXPECT_EQ(srv.loadBodies[0].value("llamacpp_args", ""),
              std::string(LEMONADE_CHAT_LLAMACPP_ARGS) + " " + LEMONADE_GPU_TOKEN_EMBD_ARGS);
    EXPECT_EQ(srv.loadBodies[1].value("llamacpp_args", ""), LEMONADE_CHAT_LLAMACPP_ARGS);

    // Without an available GPU, Vulkan must NOT pass --override-tensor token_embd=Vulkan0.
    {
        std::lock_guard<std::mutex> lk(srv.mu);
        srv.systemInfo["devices"] = {{"amd_igpu", {{"available", false}}}};
    }
    c.loadModel("Gemma-4-E4B-it-GGUF", 65536);
    ASSERT_EQ(srv.loadBodies.size(), 3u);
    EXPECT_EQ(srv.loadBodies[2].value("llamacpp_args", ""), LEMONADE_CHAT_LLAMACPP_ARGS);

    // Two GPUs: Vulkan0 may name the wrong one, so the tables stay where llama.cpp puts them.
    {
        std::lock_guard<std::mutex> lk(srv.mu);
        srv.systemInfo["devices"] = {{"amd_igpu", {{"available", true}}}, {"amd_dgpu", json::array({json::object()})}};
    }
    c.loadModel("Gemma-4-E4B-it-GGUF", 65536);
    ASSERT_EQ(srv.loadBodies.size(), 4u);
    EXPECT_EQ(srv.loadBodies[3].value("llamacpp_args", ""), LEMONADE_CHAT_LLAMACPP_ARGS);
}

#ifdef __linux__
// Lemonade lists a GPU from sysfs even when this account can't open it; Vulkan0 then doesn't exist.
TEST(LemonadeClientLoadParity, NoGpuTokenEmbdWhenTheAccountCannotOpenTheGpu) {
    namespace fs = std::filesystem;
    TempFactsFile facts;
    TempGaiaConfig cfg;
    LoadParityMockServer srv;
    srv.models = {{"data", json::array({{{"id", "Gemma-4-E4B-it-GGUF"}, {"recipe", "llamacpp"}}})}};
    srv.systemInfo = {
        {"recipes", {{"llamacpp", {{"default_backend", "vulkan"}}}}},
        {"devices", {{"amd_igpu", {{"available", true}}}}},
    };
    const fs::path root = cfg.dir / "pc";
    const fs::path node = root / "dev/dri/renderD128";
    fs::create_directories(root / "sys/class/drm/renderD128/device");
    fs::create_directories(node.parent_path());
    std::ofstream(root / "sys/class/drm/renderD128/device/vendor") << "0x1002\n";
    gpu_linux::testing::setRoot(root);

    LemonadeClient c(LemonadeClientConfig{srv.baseUrl()});
    // No device node: what a container without /dev/dri has.
    EXPECT_NE(gpu_linux::accessProblem().find("is missing"), std::string::npos);
    c.loadModel("Gemma-4-E4B-it-GGUF", 65536);

    std::ofstream(node) << "";
    EXPECT_EQ(gpu_linux::accessProblem(), "");
    c.loadModel("Gemma-4-E4B-it-GGUF", 65536);

    fs::permissions(node, fs::perms::none);
    if (::geteuid() != 0) {  // root opens anything
        EXPECT_NE(gpu_linux::accessProblem().find("Your account can't open the GPU"), std::string::npos);
    }
    gpu_linux::testing::setRoot(emptyPc());

    ASSERT_EQ(srv.loadBodies.size(), 2u);
    EXPECT_EQ(srv.loadBodies[0].value("llamacpp_args", ""), LEMONADE_CHAT_LLAMACPP_ARGS);
    EXPECT_EQ(srv.loadBodies[1].value("llamacpp_args", ""),
              std::string(LEMONADE_CHAT_LLAMACPP_ARGS) + " " + LEMONADE_GPU_TOKEN_EMBD_ARGS);
}
#endif

#ifdef __linux__
namespace {
// A PC whose one AMD GPU has no device node, which blocks it for every account, root included.
struct PcWithoutGpuDevice {
    explicit PcWithoutGpuDevice(const std::filesystem::path& root) {
        std::filesystem::create_directories(root / "sys/class/drm/renderD128/device");
        std::ofstream(root / "sys/class/drm/renderD128/device/vendor") << "0x1002\n";
        gpu_linux::testing::setRoot(root);
    }
    ~PcWithoutGpuDevice() { gpu_linux::testing::setRoot(emptyPc()); }
};

json loadedOn(const std::string& backend) {
    json entry = {{"model_name", "Qwen4-35B-A3B-GGUF"}, {"recipe", "llamacpp"}, {"recipe_options", json::object()}};
    if (!backend.empty()) entry["recipe_options"]["llamacpp_backend"] = backend;
    return entry;
}
}  // namespace

TEST(LemonadeClientCpuOnly, SaysWhyALoadedModelRunsOnTheCpu) {
    TempFactsFile facts;
    TempGaiaConfig cfg;
    LoadParityMockServer srv;
    srv.systemInfo = {{"recipes", {{"llamacpp", {{"default_backend", "vulkan"}}}}}};
    LemonadeClient c(LemonadeClientConfig{srv.baseUrl()});
    const auto noticeFor = [&](const json& entry) {
        {
            std::lock_guard<std::mutex> lk(srv.mu);
            srv.health["all_models_loaded"] = json::array({entry});
        }
        return c.cpuOnlyNotice("Qwen4-35B-A3B-GGUF");
    };
    EXPECT_FALSE(noticeFor(loadedOn("vulkan"))) << "a GPU that isn't blocked";

    const PcWithoutGpuDevice pc(cfg.dir / "pc");
    for (const char* backend : {"vulkan", ""}) {
        const auto notice = noticeFor(loadedOn(backend));
        ASSERT_TRUE(notice) << "backend '" << backend << "'";
        EXPECT_EQ(notice->message.rfind("Qwen4-35B-A3B-GGUF is running on the CPU, so replies are slow. ", 0), 0u);
        EXPECT_NE(notice->message.find("is missing"), std::string::npos);
        EXPECT_EQ(notice->key, "chat.gpuBlocked.missing");
        EXPECT_EQ(notice->params["model"], "Qwen4-35B-A3B-GGUF");
    }
    EXPECT_FALSE(noticeFor(loadedOn("cpu"))) << "the CPU was chosen";
    json entry = loadedOn("vulkan");
    entry["recipe"] = "flm";
    EXPECT_FALSE(noticeFor(entry)) << "the NPU needs no GPU";
    entry = loadedOn("vulkan");
    entry["pid"] = static_cast<long long>(::getpid());
    EXPECT_TRUE(noticeFor(entry));
    c.setUsersServer(true);
    EXPECT_FALSE(noticeFor(loadedOn("vulkan"))) << "the user's own server";
}

TEST(LemonadeClientCpuOnly, NamesTheGroupAndTheRestart) {
    const std::string said = gpu_linux::describe({"/dev/dri/renderD128", "render", false});
    EXPECT_NE(said.find("Add your account to the render group"), std::string::npos);
    EXPECT_NE(said.find("restart GAIA"), std::string::npos);
    EXPECT_FALSE(gpu_linux::ownedByAnotherAccount(::getpid()));
}

TEST(LemonadeClientCpuOnly, AChatIsToldOnce) {
    TempFactsFile facts;
    TempGaiaConfig cfg;
    const PcWithoutGpuDevice pc(cfg.dir / "pc");
    bench::MockLlmServer mock;
    json entry = loadedOn("vulkan");
    entry["recipe_options"]["ctx_size"] = 65536;
    mock.setHealth(json{{"status", "ok"}, {"all_models_loaded", json::array({entry})}}.dump());

    struct Keys : SilentConsole {
        std::vector<std::string>* keys;
        explicit Keys(std::vector<std::string>* k) : keys(k) {}
        void printKeyedWarning(const std::string&, const std::string& key, const json&) override {
            keys->push_back(key);
        }
    };
    struct PlainAgent : Agent {
        explicit PlainAgent(const AgentConfig& c) : Agent(c) { init(); }
    };
    AgentConfig config;
    config.baseUrl = mock.baseUrl();
    config.modelId = "Qwen4-35B-A3B-GGUF";
    config.contextSize = 65536;
    PlainAgent agent(config);
    std::vector<std::string> keys;
    agent.setOutputHandler(std::make_unique<Keys>(&keys));
    agent.processQuery("hi");
    agent.processQuery("hi again");
    EXPECT_EQ(keys, std::vector<std::string>{"chat.gpuBlocked.missing"});
}
#endif

// With no internet Lemonade takes a minute to answer /system-info; the load must not wait for it.
TEST(LemonadeClientLoadParity, LoadGoesAheadWhileSystemInfoHangs) {
    TempFactsFile facts;
    LoadParityMockServer srv;
    srv.models = {{"data", json::array({{{"id", "Gemma-4-E4B-it-GGUF"}, {"recipe", "llamacpp"}}})}};
    srv.systemInfoDelay = std::chrono::seconds(6);
    TempGaiaConfig cfg(json::object());

    LemonadeClient c(LemonadeClientConfig{srv.baseUrl()});
    const auto started = std::chrono::steady_clock::now();
    c.loadModel("Gemma-4-E4B-it-GGUF", 65536);
    EXPECT_LT(std::chrono::steady_clock::now() - started, std::chrono::seconds(6));

    ASSERT_EQ(srv.loadBodies.size(), 1u);
    EXPECT_EQ(srv.loadBodies[0].value("llamacpp_args", ""), LEMONADE_CHAT_LLAMACPP_ARGS);
}

// Offline, a load still places the token tables with the hardware Lemonade reported last time.
TEST(LemonadeClientLoadParity, LoadUsesKeptHardwareWhileSystemInfoHangs) {
    TempFactsFile facts;
    TempGaiaConfig cfg;
    LoadParityMockServer srv;
    srv.models = {{"data", json::array({{{"id", "Gemma-4-E4B-it-GGUF"}, {"recipe", "llamacpp"}}})}};
    srv.systemInfo = {
        {"recipes", {{"llamacpp", {{"default_backend", "vulkan"}}}}},
        {"devices", {{"amd_igpu", {{"name", "Radeon 8060S"}, {"available", true}}}}},
    };
    const std::string withTables = std::string(LEMONADE_CHAT_LLAMACPP_ARGS) + " " + LEMONADE_GPU_TOKEN_EMBD_ARGS;

    LemonadeClient(LemonadeClientConfig{srv.baseUrl()}).loadModel("Gemma-4-E4B-it-GGUF", 65536);
    ASSERT_TRUE(testsupport::waitUntil([&] { return hardware_facts::keptFacts(srv.baseUrl()).has_value(); },
                                       "the hardware facts to be kept"));

    {
        std::lock_guard<std::mutex> lk(srv.mu);
        srv.systemInfoDelay = std::chrono::seconds(60);
    }
    const auto started = std::chrono::steady_clock::now();
    LemonadeClient(LemonadeClientConfig{srv.baseUrl()}).loadModel("Gemma-4-E4B-it-GGUF", 65536);
    EXPECT_LT(std::chrono::steady_clock::now() - started, std::chrono::seconds(6));

    ASSERT_EQ(srv.loadBodies.size(), 2u);
    EXPECT_EQ(srv.loadBodies[0].value("llamacpp_args", ""), withTables);
    EXPECT_EQ(srv.loadBodies[1].value("llamacpp_args", ""), withTables);
}

// A server that takes /system-info and never answers is asked once, and no caller waits on it twice.
TEST(LemonadeClientLoadParity, HangingSystemInfoIsAskedOnceAndStallsNoCall) {
    TempFactsFile facts;
    TempGaiaConfig cfg;
    LoadParityMockServer srv;
    hardware_facts::keep(srv.baseUrl(), {{"devices", {{"amd_igpu", {{"available", true}}}}}});
    srv.systemInfoDelay = std::chrono::seconds(60);

    LemonadeClient c(LemonadeClientConfig{srv.baseUrl()});
    const auto started = std::chrono::steady_clock::now();
    for (int call = 0; call < 3; ++call) {
        EXPECT_TRUE(c.getHardwareInfo().contains("devices"));
    }
    // The first call waits its few seconds; the others join that request's clock.
    EXPECT_LT(std::chrono::steady_clock::now() - started, std::chrono::seconds(6));
    std::lock_guard<std::mutex> lk(srv.mu);
    EXPECT_EQ(srv.systemInfoCalls, 1);
}

TEST(LemonadeClientLoadParity, HardwareInfoErrorsStayLoud) {
    TempFactsFile facts;
    TempGaiaConfig cfg;
    LoadParityMockServer srv;
    hardware_facts::keep(srv.baseUrl(), {{"devices", {{"amd_igpu", {{"available", true}}}}}});
    srv.systemInfoStatus = 401;

    LemonadeClient c(LemonadeClientConfig{srv.baseUrl()});
    try {
        c.getHardwareInfo();
        FAIL() << "a refused /system-info must not be answered with kept facts";
    } catch (const HttpError& e) {
        EXPECT_EQ(e.status(), 401);
    }
}

TEST(LemonadeClientLoadParity, NoGpuTokenEmbdOnTheUsersOwnServer) {
    LoadParityMockServer srv;
    srv.models = {{"data", json::array({{{"id", "Gemma-4-E4B-it-GGUF"}, {"recipe", "llamacpp"}}})}};
    srv.systemInfo = {
        {"recipes", {{"llamacpp", {{"default_backend", "vulkan"}}}}},
        {"devices", {{"amd_igpu", {{"available", true}}}}},
    };
    TempGaiaConfig cfg({{"lemonade_mode", "external"}, {"lemonade_base_url", srv.baseUrl()}});

    LemonadeClient c(LemonadeClientConfig{srv.baseUrl()});
    c.loadModel("Gemma-4-E4B-it-GGUF", 65536);
    LemonadeClient flagged(LemonadeClientConfig{srv.baseUrl()});
    flagged.setUsersServer(true);
    flagged.loadModel("Gemma-4-E4B-it-GGUF", 65536);

    ASSERT_EQ(srv.loadBodies.size(), 2u);
    for (const auto& body : srv.loadBodies) {
        EXPECT_EQ(body.value("llamacpp_args", "").find("--override-tensor"), std::string::npos) << body.dump();
    }
}

TEST(LemonadeClientLoadParity, NoGpuTokenEmbdWhenModelSavesNonVulkanBackend) {
    TempGaiaConfig cfg;
    LoadParityMockServer srv;
    srv.models = {
        {"data", json::array({
                     {{"id", "Gemma-CPU"},
                      {"recipe", "llamacpp"},
                      {"recipe_options", {{"llamacpp_backend", "cpu"}}}},
                     {{"id", "Gemma-ROCm"},
                      {"recipe", "llamacpp"},
                      {"recipe_options", {{"llamacpp_backend", "rocm"}}}},
                 })},
    };
    srv.systemInfo = {
        {"recipes", {{"llamacpp", {{"default_backend", "vulkan"}}}}},
        {"devices", {{"amd_igpu", {{"available", true}}}}},
    };

    LemonadeClient c(LemonadeClientConfig{srv.baseUrl()});
    c.loadModel("Gemma-CPU", 65536);
    c.loadModel("Gemma-ROCm", 65536);

    ASSERT_EQ(srv.loadBodies.size(), 2u);
    for (const auto& body : srv.loadBodies) {
        EXPECT_EQ(body.value("llamacpp_args", ""), LEMONADE_CHAT_LLAMACPP_ARGS) << body.dump();
    }
}

TEST(LemonadeClientLoadParity, PreservesUserSavedLlamacppArgsAndUpgradesGaiaSavedArgs) {
    TempGaiaConfig cfg;
    LoadParityMockServer srv;
    srv.models = {
        {"data", json::array({
                     {{"id", "Custom-Model"},
                      {"recipe", "llamacpp"},
                      {"recipe_options", {{"llamacpp_args", "--threads 8 --flash-attn"}}}},
                     {{"id", "Gaia-Old-Args"},
                      {"recipe", "llamacpp"},
                      {"recipe_options",
                       {{"llamacpp_args", "  --parallel 3  --kv-unified --cache-ram 0 --slot-prompt-similarity 0.5  "}}}},
                 })},
    };

    LemonadeClient c(LemonadeClientConfig{srv.baseUrl()});
    c.loadModel("Custom-Model", 32768);
    c.loadModel("Gaia-Old-Args", 32768);

    ASSERT_EQ(srv.loadBodies.size(), 2u);
    EXPECT_FALSE(srv.loadBodies[0].contains("llamacpp_args"))
        << "user-saved args must not be overwritten by GAIA chat flags";
    EXPECT_FALSE(srv.loadBodies[0].contains("save_options"))
        << "save_options must stay off when user saved custom args";
    EXPECT_EQ(srv.loadBodies[1].value("llamacpp_args", ""), LEMONADE_CHAT_LLAMACPP_ARGS);
    EXPECT_TRUE(srv.loadBodies[1].value("save_options", false));
}

TEST(LemonadeClientLoadParity, AppliesLlamacppBackendFromConfigAndSkipsSaveOnExternalServer) {
    LoadParityMockServer srv;
    srv.models = {
        {"data", json::array({
                     {{"id", "Gemma-4-E4B-it-GGUF"}, {"recipe", "llamacpp"}},
                     {{"id", "gemma4-it-e4b-FLM"}, {"recipe", "flm"}},
                 })},
    };
    TempGaiaConfig cfg({
        {"llamacpp_backend", "rocm"},
        {"lemonade_mode", "external"},
        {"lemonade_base_url", srv.baseUrl()},
    });

    LemonadeClient c(LemonadeClientConfig{srv.baseUrl()});
    c.loadModel("Gemma-4-E4B-it-GGUF", 65536);
    c.loadModel("gemma4-it-e4b-FLM", 65536);

    ASSERT_EQ(srv.loadBodies.size(), 2u);
    EXPECT_EQ(srv.loadBodies[0].value("llamacpp_backend", ""), "rocm");
    EXPECT_EQ(srv.loadBodies[0].value("llamacpp_args", ""), LEMONADE_CHAT_LLAMACPP_ARGS);
    EXPECT_FALSE(srv.loadBodies[0].contains("save_options"))
        << "external (user) Lemonade server must never receive save_options";
    EXPECT_FALSE(srv.loadBodies[1].contains("llamacpp_backend"))
        << "FLM recipe must not receive llamacpp_backend";
    EXPECT_FALSE(srv.loadBodies[1].contains("llamacpp_args"))
        << "FLM recipe must not receive llamacpp_args";
}

namespace {
std::string llamacppArgsLoadedWith(const json& gaiaConfig) {
    TempGaiaConfig cfg(gaiaConfig);
    LoadParityMockServer srv;
    srv.models = {
        {"data", json::array({{{"id", "Qwen3.5-2B-GGUF"}, {"recipe", "llamacpp"}}})},
    };
    LemonadeClient c(LemonadeClientConfig{srv.baseUrl()});
    c.loadModel("Qwen3.5-2B-GGUF", 32768);
    EXPECT_EQ(srv.loadBodies.size(), 1u);
    return srv.loadBodies.empty() ? "" : srv.loadBodies[0].value("llamacpp_args", "");
}
} // namespace

TEST(LemonadeClientLoadParity, UsesCompactArgsInLightAndBalancedModes) {
    EXPECT_EQ(llamacppArgsLoadedWith({{"harness_mode", "light"}}), LEMONADE_COMPACT_LLAMACPP_ARGS);
    EXPECT_EQ(llamacppArgsLoadedWith({{"harness_mode", "balanced"}}), LEMONADE_COMPACT_LLAMACPP_ARGS);
    EXPECT_EQ(llamacppArgsLoadedWith({{"harness_mode", "full"}}), LEMONADE_CHAT_LLAMACPP_ARGS);
    EXPECT_EQ(llamacppArgsLoadedWith({{"harness_mode", "full"}, {"harness_parts", {{"full_model_server", false}}}}),
              LEMONADE_COMPACT_LLAMACPP_ARGS);
    EXPECT_EQ(llamacppArgsLoadedWith({{"harness_mode", "balanced"}, {"harness_parts", {{"full_model_server", true}}}}),
              LEMONADE_CHAT_LLAMACPP_ARGS);
}

// The launcher resolves an automatic mode and passes --no-full-model-server.
TEST(LemonadeClientLoadParity, UsesCompactArgsWhenTheLauncherTurnsTheFullServerOff) {
    setFullModelServerOff(true);
    const std::string args = llamacppArgsLoadedWith(json::object());
    setFullModelServerOff(false);
    EXPECT_EQ(args, LEMONADE_COMPACT_LLAMACPP_ARGS);
    EXPECT_EQ(llamacppArgsLoadedWith(json::object()), LEMONADE_CHAT_LLAMACPP_ARGS);
}

TEST(LemonadeClientLoadParity, FailsLoudlyWhenCatalogUnreadableWithExplicitBackend) {
    TempGaiaConfig cfg(json{{"llamacpp_backend", "vulkan"}});
    LoadParityMockServer srv;
    srv.modelsStatus = 500;
    srv.models = {{"error", "catalog down"}};

    LemonadeClient c(LemonadeClientConfig{srv.baseUrl()});
    try {
        c.loadModel("Gemma-4-E4B-it-GGUF", 65536);
        FAIL() << "expected failure when catalog cannot be read with llamacpp_backend set";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("backend choice (vulkan)"), std::string::npos) << e.what();
    }
    EXPECT_TRUE(srv.loadBodies.empty());
}

TEST(LemonadeClientLoadParity, FailsLoudlyOnHttp200ErrorBodyAndLeavesModelUnchanged) {
    TempGaiaConfig cfg;
    LoadParityMockServer srv;
    srv.models = {
        {"data", json::array({{{"id", "Qwen4-35B-A3B-GGUF"}, {"recipe", "llamacpp"}}})},
    };
    srv.loadStatus = 200;
    srv.loadReply = {{"error", {{"message", "llama-server failed to start"}}}};

    LemonadeClient c(LemonadeClientConfig{srv.baseUrl(), "previous-model"});
    try {
        c.loadModel("Qwen4-35B-A3B-GGUF", 65536);
        FAIL() << "expected HTTP 200 error body from /load to throw";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("llama-server failed to start"), std::string::npos) << e.what();
    }
    EXPECT_EQ(c.model(), "previous-model") << "failed load must not overwrite client.model()";
}

TEST(LemonadeClientLoadParity, NormalizedModelMatchingAvoidsRedundantReloads) {
    TempGaiaConfig cfg;
    LoadParityMockServer srv;
    srv.health = {
        {"status", "ok"},
        {"all_models_loaded",
         json::array({{{"model_name", "user.Qwen4-35B-A3B-GGUF"},
                       {"recipe", "llamacpp"},
                       {"recipe_options", {{"ctx_size", 65536}}}}})},
    };

    LemonadeClient c(LemonadeClientConfig{srv.baseUrl()});
    c.ensureModelLoaded("Qwen4-35B-A3B-GGUF", 65536);
    c.ensureModelLoaded("qwen4-35b-a3b-gguf", 32768);
    c.ensureModelLoaded("USER.QWEN4-35B-A3B-GGUF", 65536);

    EXPECT_TRUE(srv.unloadBodies.empty());
    EXPECT_TRUE(srv.loadBodies.empty());
    EXPECT_EQ(c.recipeOf("user.qwen4-35b-a3b-gguf"), "llamacpp");
    EXPECT_EQ(c.recipeOf("Qwen4-35B-A3B-GGUF"), "llamacpp");
}

TEST(LemonadeClientLoadParity, UnloadsAndSettlesBeforeGrowingContextSize) {
    TempGaiaConfig cfg;
    LoadParityMockServer srv;
    srv.health = {
        {"status", "ok"},
        {"all_models_loaded",
         json::array({{{"model_name", "user.Qwen4-35B-A3B-GGUF"},
                       {"recipe", "llamacpp"},
                       {"recipe_options", {{"ctx_size", 16384}}}}})},
    };
    srv.models = {
        {"data", json::array({{{"id", "user.Qwen4-35B-A3B-GGUF"}, {"recipe", "llamacpp"}}})},
    };
    // Simulate async unload: still visible on first poll, gone on second.
    srv.healthPollsBeforeUnloadSettle = 1;

    LemonadeClient c(LemonadeClientConfig{srv.baseUrl()});
    c.setUnloadSettleTimeoutMs(5000, 10);
    c.ensureModelLoaded("Qwen4-35B-A3B-GGUF", 65536);

    ASSERT_EQ(srv.callOrder.size(), 2u);
    EXPECT_EQ(srv.callOrder[0], "unload");
    EXPECT_EQ(srv.callOrder[1], "load");
    ASSERT_EQ(srv.unloadBodies.size(), 1u);
    EXPECT_EQ(srv.unloadBodies[0].value("model_name", ""), "user.Qwen4-35B-A3B-GGUF");
    ASSERT_EQ(srv.loadBodies.size(), 1u);
    EXPECT_EQ(srv.loadBodies[0].value("ctx_size", 0), 65536);
    EXPECT_EQ(srv.loadBodies[0].value("llamacpp_args", ""), LEMONADE_CHAT_LLAMACPP_ARGS);
}

TEST(LemonadeClientLoadParity, UnloadSettleTimeoutFailsLoudly) {
    TempGaiaConfig cfg;
    LoadParityMockServer srv;
    srv.health = {
        {"status", "ok"},
        {"all_models_loaded",
         json::array({{{"model_name", "Qwen4-35B-A3B-GGUF"},
                       {"recipe", "llamacpp"},
                       {"recipe_options", {{"ctx_size", 16384}}}}})},
    };
    srv.unloadClearsHealth = false; // stuck mid-unload

    LemonadeClient c(LemonadeClientConfig{srv.baseUrl()});
    c.setUnloadSettleTimeoutMs(80, 15);
    try {
        c.ensureModelLoaded("Qwen4-35B-A3B-GGUF", 65536);
        FAIL() << "expected timeout error when model never unloads";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("Timed out waiting for model"), std::string::npos) << e.what();
    }
    EXPECT_EQ(srv.unloadBodies.size(), 1u);
    EXPECT_TRUE(srv.loadBodies.empty()) << "must not call /load if /unload never settled";
}

// ---------------------------------------------------------------------------
// A hosted model's window: the provider's, read off the catalogue
// ---------------------------------------------------------------------------

TEST(HostedContextWindow, ACloudEntryListsItsProvidersWindowNotItsLoadedOne) {
    EXPECT_EQ(catalogContextWindow(json{{"id", "x"}, {"recipe", "cloud"}, {"max_context_window", 200000},
                                        {"context_length", 4096}}),
              200000);
    EXPECT_EQ(catalogContextWindow(json{{"cloud_provider", "venice"}, {"max_context_window", 32768}}), 32768);
    EXPECT_EQ(catalogContextWindow(json{{"recipe", "llamacpp"}, {"context_length", 65536},
                                        {"max_context_window", 262144}}),
              65536)
        << "a local entry's window is its context_length";
}

TEST(HostedContextWindow, AWindowThatIsNotAPositiveWholeNumberIsNone) {
    for (const json& bad : {json("200000"), json(0), json(-32768), json(2.5), json(true), json(nullptr),
                            json(5000000000LL), json::array({200000}), json::object()}) {
        EXPECT_EQ(catalogContextWindow(json{{"recipe", "cloud"}, {"max_context_window", bad}}), 0) << bad.dump();
    }
    EXPECT_EQ(catalogContextWindow(json{{"recipe", "cloud"}}), 0);
    EXPECT_EQ(catalogContextWindow(json{{"recipe", "cloud"}, {"context_length", 4096}}), 0)
        << "a cloud entry's context_length is the window Lemonade last loaded it at, never the provider's";
    EXPECT_EQ(catalogContextWindow(json("not an entry")), 0);
    EXPECT_EQ(catalogContextWindow(json{{"recipe", 7}, {"cloud_provider", 3}, {"context_length", 8192}}), 8192)
        << "fields of the wrong type don't make an entry cloud";
}

TEST(HostedContextWindow, TheListedWindowWinsTheDefaultFillsInAndTheCapLimitsBoth) {
    EXPECT_EQ(hostedWindowFor(200000, 0), 200000);
    EXPECT_EQ(hostedWindowFor(32768, 0), 32768) << "a provider's 32K is never raised to the default";
    EXPECT_EQ(hostedWindowFor(0, 0), kHostedDefaultWindow);
    EXPECT_EQ(hostedWindowFor(-5, 0), kHostedDefaultWindow);
    EXPECT_EQ(hostedWindowFor(200000, 65536), 65536);
    EXPECT_EQ(hostedWindowFor(0, 65536), 65536);
    EXPECT_EQ(hostedWindowFor(32768, 65536), 32768) << "the cap never raises a window";
    EXPECT_EQ(kHostedDefaultWindow, 131072);
}

TEST(HostedContextWindow, TheCapIsMaxContextTokensFromGaiasConfig) {
    {
        TempGaiaConfig cfg;
        EXPECT_EQ(savedContextCap(), 0) << "no key, no cap";
    }
    {
        TempGaiaConfig cfg(json{{"max_context_tokens", 0}});
        EXPECT_EQ(savedContextCap(), 0);
    }
    {
        TempGaiaConfig cfg(json{{"max_context_tokens", 65536}});
        EXPECT_EQ(savedContextCap(), 65536);
    }
    for (const json& bad : {json(100), json(-1), json(16777217), json("65536"), json(65536.5)}) {
        TempGaiaConfig cfg(json{{"max_context_tokens", bad}});
        try {
            (void)savedContextCap();
            ADD_FAILURE() << "accepted " << bad.dump();
        } catch (const std::runtime_error& e) {
            EXPECT_NE(std::string(e.what()).find("gaia config set max_context_tokens 0"), std::string::npos)
                << e.what();
        }
    }
}

TEST(HostedContextWindow, AModelGetsTheWindowItsCatalogueListsCappedByTheUser) {
    TempGaiaConfig noCap;
    bench::MockLlmServer mock;
    mock.setModelsList(R"({"data":[
        {"id":"big.model","recipe":"cloud","max_context_window":200000,"context_length":4096},
        {"id":"small.model","recipe":"cloud","max_context_window":32768},
        {"id":"quiet.model","recipe":"cloud"},
        {"id":"zero.model","recipe":"cloud","max_context_window":0},
        {"id":"negative.model","recipe":"cloud","max_context_window":-200000},
        {"id":"text.model","recipe":"cloud","max_context_window":"200000"}]})");
    LemonadeClient client(LemonadeClientConfig{mock.baseUrl(), "big.model", 4096, false});
    EXPECT_EQ(hostedContextWindow(client, "big.model"), 200000);
    EXPECT_EQ(hostedContextWindow(client, "small.model"), 32768);
    EXPECT_EQ(hostedContextWindow(client, "quiet.model"), 131072) << "none listed";
    EXPECT_EQ(hostedContextWindow(client, "zero.model"), 131072);
    EXPECT_EQ(hostedContextWindow(client, "negative.model"), 131072);
    EXPECT_EQ(hostedContextWindow(client, "text.model"), 131072);
    EXPECT_EQ(hostedContextWindow(client, "missing.model"), 131072) << "not in the catalogue";

    TempGaiaConfig capped(json{{"max_context_tokens", 65536}});
    EXPECT_EQ(hostedContextWindow(client, "big.model"), 65536);
    EXPECT_EQ(hostedContextWindow(client, "small.model"), 32768);
    EXPECT_EQ(hostedContextWindow(client, "missing.model"), 65536);
}

TEST(HostedContextWindow, ACatalogueThatCannotBeReadGivesTheDefault) {
    TempGaiaConfig noCap;
    bench::MockLlmServer mock;
    mock.setModelsList("not a catalog");
    LemonadeClient client(LemonadeClientConfig{mock.baseUrl(), "big.model", 4096, false});
    EXPECT_FALSE(catalogEntry(client, "big.model").has_value());
    EXPECT_EQ(hostedContextWindow(client, "big.model"), 131072);

    mock.setModelsList(R"({"data":"not a list"})");
    EXPECT_FALSE(catalogEntry(client, "big.model").has_value());

    LemonadeClient nobody(LemonadeClientConfig{"http://127.0.0.1:1", "big.model", 4096, false});
    EXPECT_FALSE(catalogEntry(nobody, "big.model").has_value());
    EXPECT_EQ(hostedContextWindow(nobody, "big.model"), 131072);
}
