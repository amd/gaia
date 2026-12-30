// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Unit tests for gaia::HttpClient against the in-process mock server.

// Included first, and alone: cpp-httplib is a private dependency of gaia_core,
// so this header must be usable without dragging it into a consumer's TU.
#include <gaia/http_client.h>
#ifdef CPPHTTPLIB_HTTPLIB_H
#error "gaia/http_client.h must not include cpp-httplib (it is a PRIVATE dependency)"
#endif

#include <atomic>
#include <chrono>
#include <filesystem>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include <gtest/gtest.h>

#include <gaia/agent.h>
#include <gaia/lemonade_client.h>

#include "support/mock_llm_server.h"
#include "support/wait_until.h"

#ifdef CPPHTTPLIB_OPENSSL_SUPPORT
#include <openssl/bio.h>
#include <openssl/evp.h>
#include <openssl/pem.h>
#include <openssl/x509.h>
#include <openssl/x509v3.h>
#endif

#ifndef _WIN32
#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <unistd.h>
#endif

using namespace gaia;

namespace {

// A port nothing listens on in the test environment.
constexpr const char* kUnreachableUrl = "http://127.0.0.1:19753";

} // namespace

// ---------------------------------------------------------------------------
// GET
// ---------------------------------------------------------------------------

TEST(HttpClientTest, GetReturnsStatusAndBody) {
    bench::MockLlmServer server;
    HttpClient http(server.baseUrl());

    HttpResponse res = http.get("/api/v1/health");

    EXPECT_TRUE(res.ok());
    EXPECT_EQ(res.status, 200);
    EXPECT_NE(res.body.find("\"status\":\"ok\""), std::string::npos);
}

TEST(HttpClientTest, GetSendsRequestHeaders) {
    bench::MockLlmServer server;
    HttpClient http(server.baseUrl());

    HttpResponse res = http.get("/test/echo", {{"X-Gaia-Test", "hello-header"}});

    EXPECT_EQ(res.body, "hello-header");
}

TEST(HttpClientTest, DefaultHeadersAreSentAndOverridable) {
    bench::MockLlmServer server;
    HttpClientConfig cfg;
    cfg.baseUrl        = server.baseUrl();
    cfg.defaultHeaders = {{"X-Gaia-Test", "from-default"}};
    HttpClient http(cfg);

    EXPECT_EQ(http.get("/test/echo").body, "from-default");
    EXPECT_EQ(http.get("/test/echo", {{"X-Gaia-Test", "from-request"}}).body,
              "from-request");

    http.setDefaultHeader("X-Gaia-Test", "replaced");
    EXPECT_EQ(http.get("/test/echo").body, "replaced");
}

TEST(HttpClientTest, RequestHeaderWinsOverDifferentlyCasedDefault) {
    bench::MockLlmServer server;
    HttpClientConfig cfg;
    cfg.baseUrl        = server.baseUrl();
    cfg.defaultHeaders = {{"x-gaia-test", "from-default"}};
    HttpClient http(cfg);

    // Header names are case-insensitive: the request value must replace the
    // default rather than both going on the wire.
    EXPECT_EQ(http.get("/test/echo", {{"X-Gaia-Test", "from-request"}}).body,
              "from-request");
    EXPECT_EQ(http.post("/test/echo", "body",
                        {{"content-type", "text/plain"}})
                  .header("X-Gaia-Content-Type"),
              "text/plain");
}

TEST(HttpClientTest, ResponseHeadersAreExposedCaseInsensitively) {
    bench::MockLlmServer server;
    HttpClient http(server.baseUrl());

    HttpResponse res = http.get("/test/echo");

    EXPECT_EQ(res.header("X-Gaia-Echo"), "pong");
    EXPECT_EQ(res.header("x-gaia-echo"), "pong");
    EXPECT_EQ(res.header("X-Missing", "fallback"), "fallback");
}

TEST(HttpClientTest, AbsoluteUrlPathOverridesBaseUrl) {
    bench::MockLlmServer server;
    HttpClient http(kUnreachableUrl);

    HttpResponse res = http.get(server.baseUrl() + "/test/echo",
                                {{"X-Gaia-Test", "absolute"}});

    EXPECT_EQ(res.body, "absolute");
}

TEST(HttpClientTest, SetBaseUrlRetargetsSubsequentRequests) {
    bench::MockLlmServer server;
    HttpClient http(kUnreachableUrl);
    EXPECT_EQ(http.baseUrl(), kUnreachableUrl);

    http.setBaseUrl(server.baseUrl());

    EXPECT_EQ(http.baseUrl(), server.baseUrl());
    EXPECT_EQ(http.get("/test/echo", {{"X-Gaia-Test", "retargeted"}}).body, "retargeted");
}

// ---------------------------------------------------------------------------
// Connection reuse
// ---------------------------------------------------------------------------

TEST(HttpClientTest, RequestsToOneServerShareOneConnection) {
    bench::MockLlmServer server;
    HttpClient http(server.baseUrl());

    const std::string first = http.get("/test/peer").body;
    ASSERT_FALSE(first.empty());

    // Five requests in all: the mock server closes a connection after five.
    EXPECT_EQ(http.post("/test/peer", "{}").body, first);
    EXPECT_EQ(http.postMultipart("/test/peer", {{"field", "value", "", ""}}).body, first);
    std::string streamed;
    http.postStreaming("/test/peer", "{}", [&](const char* data, std::size_t len) {
        streamed.append(data, len);
        return true;
    });
    EXPECT_EQ(streamed, first);
    EXPECT_EQ(http.get(server.baseUrl() + "/test/peer").body, first);
}

TEST(HttpClientTest, ReconnectsAfterTheServerClosesTheConnection) {
    bench::MockLlmServer server;
    HttpClient http(server.baseUrl());

    const std::string closed = http.get("/test/peer-close").body;
    const std::string next   = http.get("/test/peer").body;

    EXPECT_FALSE(next.empty());
    EXPECT_NE(next, closed);
    EXPECT_EQ(http.get("/test/peer").body, next);
}

TEST(HttpClientTest, ReopensAConnectionLeftIdleTooLong) {
    bench::MockLlmServer server;
    HttpClientConfig cfg;
    cfg.baseUrl          = server.baseUrl();
    cfg.keepAliveIdleSec = 1;
    HttpClient http(cfg);

    const std::string first = http.get("/test/peer").body;
    EXPECT_EQ(http.get("/test/peer").body, first);
    std::this_thread::sleep_for(std::chrono::milliseconds(1200));

    const std::string later = http.get("/test/peer").body;
    EXPECT_FALSE(later.empty());
    EXPECT_NE(later, first);
}

TEST(HttpClientTest, ReconnectsAfterAStreamIsStoppedEarly) {
    bench::MockLlmServer server;
    HttpClient http(server.baseUrl());

    http.postStreaming("/test/peer", "{}", [](const char*, std::size_t) { return false; });

    EXPECT_FALSE(http.get("/test/peer").body.empty());
}

TEST(HttpClientTest, ReconnectsAfterARequestThatFailed) {
    bench::MockLlmServer server;
    server.pushResponse(R"({"error":"upstream exploded"})", 500);
    HttpClient http(server.baseUrl());

    const std::string first = http.get("/test/peer").body;
    ASSERT_FALSE(first.empty());
    EXPECT_THROW(http.post("/api/v1/chat/completions", "{}"), HttpError);

    const std::string next = http.get("/test/peer").body;
    EXPECT_FALSE(next.empty());
    EXPECT_NE(next, first);
}

TEST(HttpClientTest, SeparateServersGetSeparateConnections) {
    bench::MockLlmServer a;
    bench::MockLlmServer b;
    HttpClient http(a.baseUrl());

    const std::string onA = http.get("/test/peer").body;
    EXPECT_EQ(http.get(b.baseUrl() + "/test/echo", {{"X-Gaia-Test", "b"}}).body, "b");
    EXPECT_EQ(http.get("/test/peer").body, onA);
}

TEST(HttpClientTest, RequestDoesNotWaitForABusyConnection) {
    bench::MockLlmServer server;
    HttpClient http(server.baseUrl());
    const std::string kept = http.get("/test/peer").body;

    std::thread slow([&] { http.get("/test/slow"); });
    EXPECT_TRUE(testsupport::waitUntil([&] { return server.slowRequestCount() >= 1; }, "the slow request to arrive"));

    const auto start = std::chrono::steady_clock::now();
    const std::string other = http.get("/test/peer").body;
    const auto waited = std::chrono::steady_clock::now() - start;
    slow.join();

    EXPECT_NE(other, kept);
    EXPECT_LT(waited, std::chrono::milliseconds(1500));
    EXPECT_EQ(http.get("/test/peer").body, kept);
}

// ---------------------------------------------------------------------------
// POST
// ---------------------------------------------------------------------------

TEST(HttpClientTest, PostSendsBodyAndDefaultsToJsonContentType) {
    bench::MockLlmServer server;
    HttpClient http(server.baseUrl());

    HttpResponse res = http.post("/test/echo", R"({"k":"v"})");

    EXPECT_EQ(res.status, 200);
    EXPECT_EQ(res.body, R"({"k":"v"})");
    EXPECT_EQ(res.header("X-Gaia-Content-Type"), "application/json");
}

TEST(HttpClientTest, PostHonoursExplicitContentTypeAndHeaders) {
    bench::MockLlmServer server;
    HttpClient http(server.baseUrl());

    HttpResponse res = http.post("/test/echo", "plain body",
                                 {{"Content-Type", "text/plain"},
                                  {"X-Gaia-Test", "post-header"}});

    EXPECT_EQ(res.header("X-Gaia-Content-Type"), "text/plain");
    EXPECT_EQ(res.header("X-Gaia-Test-Seen"), "post-header");
}

// ---------------------------------------------------------------------------
// Streaming
// ---------------------------------------------------------------------------

TEST(HttpClientTest, PostStreamingDeliversChunksInOrder) {
    bench::MockLlmServer server;
    HttpClient http(server.baseUrl());

    std::string received;
    HttpResponse res = http.postStreaming(
        "/test/stream", "{}", [&received](const char* data, std::size_t len) {
            received.append(data, len);
            return true;
        });

    EXPECT_EQ(res.status, 200);
    EXPECT_TRUE(res.body.empty()); // payload went to the callback
    EXPECT_NE(received.find("data: alpha"), std::string::npos);
    EXPECT_NE(received.find("data: beta"), std::string::npos);
    EXPECT_NE(received.find("data: [DONE]"), std::string::npos);
    EXPECT_LT(received.find("data: alpha"), received.find("data: beta"));
}

TEST(HttpClientTest, PostStreamingCallbackStopIsNormalCompletion) {
    bench::MockLlmServer server;
    HttpClient http(server.baseUrl());

    std::vector<std::string> chunks;
    // Returning false mirrors SseParser hitting the [DONE] sentinel.
    EXPECT_NO_THROW({
        HttpResponse res = http.postStreaming(
            "/test/stream", "{}", [&chunks](const char* data, std::size_t len) {
                chunks.emplace_back(data, len);
                return false;
            });
        EXPECT_EQ(res.status, 200);
    });
    EXPECT_EQ(chunks.size(), 1u);
}

TEST(HttpClientTest, PostStreamingThrowsOnErrorStatusWithoutCallingCallback) {
    bench::MockLlmServer server;
    HttpClient http(server.baseUrl());

    bool callbackCalled = false;
    try {
        http.postStreaming("/test/stream-error", "{}",
                           [&callbackCalled](const char*, std::size_t) {
                               callbackCalled = true;
                               return true;
                           });
        FAIL() << "expected HttpError";
    } catch (const HttpError& e) {
        EXPECT_EQ(e.status(), 503);
        EXPECT_EQ(e.body(), "stream unavailable");
        EXPECT_NE(std::string(e.what()).find("stream unavailable"), std::string::npos);
        EXPECT_NE(std::string(e.what()).find("/test/stream-error"), std::string::npos);
    }
    EXPECT_FALSE(callbackCalled);
}

TEST(HttpClientTest, PostStreamingRejectsEmptyCallback) {
    HttpClient http(kUnreachableUrl);
    EXPECT_THROW(http.postStreaming("/test/stream", "{}", nullptr), HttpError);
}

// ---------------------------------------------------------------------------
// Failure modes — every one raises HttpError, none returns a default response
// ---------------------------------------------------------------------------

TEST(HttpClientTest, ConnectionFailureThrowsHttpErrorNamingTheUrl) {
    HttpClient http(kUnreachableUrl);

    try {
        http.get("/api/v1/health");
        FAIL() << "expected HttpError";
    } catch (const HttpError& e) {
        EXPECT_EQ(e.status(), 0); // failed before any response
        EXPECT_NE(e.url().find("127.0.0.1:19753"), std::string::npos);
        const std::string what = e.what();
        EXPECT_NE(what.find("http://127.0.0.1:19753/api/v1/health"), std::string::npos);
        EXPECT_NE(what.find("could not connect"), std::string::npos);
    }
}

TEST(HttpClientTest, ErrorStatusThrowsHttpErrorCarryingStatusAndBody) {
    bench::MockLlmServer server;
    HttpClient http(server.baseUrl());

    try {
        http.get("/test/boom");
        FAIL() << "expected HttpError";
    } catch (const HttpError& e) {
        EXPECT_EQ(e.status(), 500);
        EXPECT_EQ(e.body(), "boom: upstream exploded");
        const std::string what = e.what();
        EXPECT_NE(what.find("returned HTTP 500"), std::string::npos);
        EXPECT_NE(what.find("boom: upstream exploded"), std::string::npos);
    }
}

TEST(HttpClientTest, UnknownPathThrowsNotFound) {
    bench::MockLlmServer server;
    HttpClient http(server.baseUrl());

    try {
        http.get("/test/does-not-exist");
        FAIL() << "expected HttpError";
    } catch (const HttpError& e) {
        EXPECT_EQ(e.status(), 404);
    }
}

TEST(HttpClientTest, ReadTimeoutThrowsHttpError) {
    bench::MockLlmServer server;
    HttpClient http(server.baseUrl());

    try {
        http.get("/test/slow", {}, /*timeoutSec=*/1);
        FAIL() << "expected HttpError";
    } catch (const HttpError& e) {
        EXPECT_EQ(e.status(), 0);
        EXPECT_NE(std::string(e.what()).find("1s read timeout"), std::string::npos);
    }
}

TEST(HttpClientTest, EmptyBaseUrlThrowsActionableError) {
    HttpClient http{HttpClientConfig{}};

    try {
        http.get("/health");
        FAIL() << "expected HttpError";
    } catch (const HttpError& e) {
        EXPECT_NE(std::string(e.what()).find("baseUrl"), std::string::npos);
    }
}

TEST(HttpClientTest, HttpErrorIsAStdException) {
    // Callers that catch std::exception (e.g. LemonadeClient::getStatus) keep working.
    HttpClient http(kUnreachableUrl);
    EXPECT_THROW(http.get("/health"), std::runtime_error);
}

TEST(HttpClientTest, MalformedPortIsRejected) {
    HttpClient http("http://127.0.0.1:8080abc");

    try {
        http.get("/health");
        FAIL() << "expected HttpError";
    } catch (const HttpError& e) {
        EXPECT_NE(std::string(e.what()).find("Invalid port"), std::string::npos);
    }
    EXPECT_THROW(HttpClient("http://127.0.0.1:0").get("/health"), HttpError);
    EXPECT_THROW(HttpClient("http://127.0.0.1:99999").get("/health"), HttpError);
}

TEST(HttpClientTest, HeaderInjectionIsRejected) {
    HttpClient http(kUnreachableUrl);

    EXPECT_THROW(http.get("/health", {{"X-Evil", "v\r\nX-Injected: 1"}}), HttpError);
    EXPECT_THROW(http.get("/health", {{"X-Evil\r\nX-Injected", "v"}}), HttpError);
    EXPECT_THROW(http.get("/hea der"), HttpError);
    EXPECT_THROW(http.post("/health", "{}",
                           {{"Content-Type", "application/json\r\nX-Injected: 1"}}),
                 HttpError);
}

TEST(HttpClientTest, NonPositiveConfiguredTimeoutIsRejected) {
    HttpClientConfig cfg;
    cfg.baseUrl    = kUnreachableUrl;
    cfg.timeoutSec = 0;
    EXPECT_THROW(HttpClient{cfg}, std::invalid_argument);
}

TEST(HttpClientTest, HttpsNeverSilentlyDowngradesToPlaintext) {
    // Point an https:// URL at a plaintext server. An HTTP-only build must raise
    // "no TLS support"; an OpenSSL build must fail the handshake. Either way it
    // throws — what must never happen is a quiet downgrade returning the
    // plaintext 200, which would send Authorization headers in the clear.
    bench::MockLlmServer server;
    HttpClient http("https://127.0.0.1:" + std::to_string(server.port()));

    try {
        HttpResponse res = http.get("/api/v1/health");
        FAIL() << "https:// downgraded to plaintext and returned HTTP " << res.status;
    } catch (const HttpError& e) {
        EXPECT_NE(e.url().find("https://"), std::string::npos);
    }
}

// ---------------------------------------------------------------------------
// Path joining and moves
// ---------------------------------------------------------------------------

TEST(HttpClientTest, BasePathAndRequestPathJoinWithOneSlash) {
    bench::MockLlmServer server;

    HttpClient trailing(server.baseUrl() + "/");
    EXPECT_EQ(trailing.get("/test/echo", {{"X-Gaia-Test", "a"}}).body, "a");

    HttpClient noLeadingSlash(server.baseUrl());
    EXPECT_EQ(noLeadingSlash.get("test/echo", {{"X-Gaia-Test", "b"}}).body, "b");

    HttpClient nested(server.baseUrl() + "/test");
    EXPECT_EQ(nested.get("/echo", {{"X-Gaia-Test", "c"}}).body, "c");
}

TEST(HttpClientTest, MovedFromClientStaysUsable) {
    bench::MockLlmServer server;
    HttpClient source(server.baseUrl());
    HttpClient moved(std::move(source));

    EXPECT_EQ(moved.get("/test/echo", {{"X-Gaia-Test", "moved"}}).body, "moved");

    // A moved-from client must not be a live null — LemonadeClient's defaulted
    // move relies on this.
    EXPECT_NO_THROW(source.setBaseUrl(server.baseUrl()));
    EXPECT_EQ(source.get("/test/echo", {{"X-Gaia-Test", "revived"}}).body, "revived");
}

// ---------------------------------------------------------------------------
// LemonadeClient over HttpClient — the refactored transport path
// ---------------------------------------------------------------------------

TEST(LemonadeOverHttpClientTest, HealthAndModelsRoundTrip) {
    bench::MockLlmServer server;
    LemonadeClient client(server.baseUrl());

    EXPECT_TRUE(client.isServerRunning());
    EXPECT_TRUE(client.ready());

    LemonadeHealth health = client.healthCheck();
    EXPECT_TRUE(health.running);
    EXPECT_EQ(health.modelId, "mock-model");
    EXPECT_EQ(health.contextSize, 16384);

    json models = client.listModels();
    EXPECT_EQ(models["data"][0]["id"], "mock-model");
}

TEST(LemonadeOverHttpClientTest, ChatCompletionsPostsBody) {
    bench::MockLlmServer server;
    LemonadeClient client(server.baseUrl());

    const std::string body =
        client.chatCompletions({{"model", "mock-model"}, {"messages", json::array()}});

    EXPECT_NE(body.find("benchmark result"), std::string::npos);
    ASSERT_EQ(server.receivedBodies().size(), 1u);
    EXPECT_NE(server.receivedBodies()[0].find("mock-model"), std::string::npos);
}

TEST(LemonadeOverHttpClientTest, StreamingChatCompletionsStopsOnDoneSentinel) {
    bench::MockLlmServer server;
    server.enableSseStreaming(true);
    LemonadeClient client(server.baseUrl());

    // The [DONE] sentinel makes SseParser stop the read; that must complete
    // normally rather than surfacing as a cancellation error.
    std::string streamed;
    std::string raw;
    EXPECT_NO_THROW({
        raw = client.chatCompletionsStreaming(
            {{"model", "mock-model"}, {"messages", json::array()}},
            [&streamed](const std::string& token) { streamed += token; });
    });

    EXPECT_EQ(streamed, "Hello world");
    EXPECT_NE(raw.find("data: "), std::string::npos);
}

TEST(LemonadeOverHttpClientTest, ServerErrorRaisesWithStatusAndBody) {
    bench::MockLlmServer server;
    server.pushResponse(R"({"detail":"model not loaded"})", 500);
    LemonadeClient client(server.baseUrl());

    try {
        client.chatCompletions({{"model", "mock-model"}});
        FAIL() << "expected HttpError";
    } catch (const HttpError& e) {
        EXPECT_EQ(e.status(), 500);
        EXPECT_NE(std::string(e.what()).find("model not loaded"), std::string::npos);
        EXPECT_NE(std::string(e.what()).find("/api/v1/chat/completions"),
                  std::string::npos);
    }
}

// ---------------------------------------------------------------------------
// Server error bodies reach the caller in both streaming and non-streaming mode
// ---------------------------------------------------------------------------

namespace {

const json kChatRequest = {{"model", "mock-model"}, {"messages", json::array()}};

// Lemonade wraps llama-server's context-overflow error in details.response.
const char* kCtxErrorJson =
    R"J({"error":{"message":"llama-server error","details":{"response":{"error":)J"
    R"J({"message":"request (40000 tokens) exceeds the available context size (16384 tokens)",)J"
    R"J("n_ctx":16384,"n_prompt_tokens":40000}}}}})J";

std::string streamError(LemonadeClient& client) {
    try {
        client.chatCompletionsStreaming(kChatRequest, [](const std::string&) {});
    } catch (const HttpError& e) {
        return std::string("HttpError: ") + e.what();
    } catch (const std::runtime_error& e) {
        return e.what();
    }
    return "<no exception>";
}

} // namespace

TEST(LemonadeErrorDecodeTest, StreamingSseErrorEventSurfacesContextRemedy) {
    bench::MockLlmServer server;
    server.enableSseStreaming(true);
    server.pushSseStream(std::string("data: ") + kCtxErrorJson + "\n\ndata: [DONE]\n\n");
    LemonadeClient client(server.baseUrl());

    const std::string msg = streamError(client);
    EXPECT_NE(msg.find("Server context window too small"), std::string::npos) << msg;
    EXPECT_NE(msg.find("prompt is 40000 tokens"), std::string::npos) << msg;
    EXPECT_NE(msg.find("n_ctx=16384"), std::string::npos) << msg;
    EXPECT_NE(msg.find("GAIA_CONTEXT_SIZE"), std::string::npos) << msg;
    EXPECT_NE(msg.find("at least 65536"), std::string::npos) << msg;
    EXPECT_NE(msg.find("restart the agent"), std::string::npos) << msg;
    EXPECT_EQ(msg.find("LEMONADE_CTX_SIZE"), std::string::npos) << msg;
    EXPECT_EQ(msg.find("lemonade-server serve"), std::string::npos) << msg;
    EXPECT_EQ(msg.find("start-lemonade.ps1"), std::string::npos) << msg;
    // OS-neutral: no cmd-only `set X=Y`, and no `--save-options`, which the
    // agent's own load at its configured window would override.
    EXPECT_EQ(msg.find("set GAIA_CONTEXT_SIZE="), std::string::npos) << msg;
    EXPECT_EQ(msg.find("--save-options"), std::string::npos) << msg;
}

namespace {

std::string ctxOverflowRemedy(const json& inner) {
    const json details = {{"response", {{"error", inner}}}};
    const json body = {{"error", {{"message", "llama-server error"}, {"details", details}}}};
    bench::MockLlmServer server;
    server.enableSseStreaming(true);
    server.pushSseStream("data: " + body.dump() + "\n\ndata: [DONE]\n\n");
    LemonadeClient client(server.baseUrl());
    return streamError(client);
}

const char* kOverflowMessage = "request exceeds the available context size";

} // namespace

TEST(LemonadeErrorDecodeTest, ContextRemedyWindowExceedsPromptLargerThan64K) {
    const std::string msg = ctxOverflowRemedy(
        {{"message", kOverflowMessage}, {"n_ctx", 65536}, {"n_prompt_tokens", 100000}});
    EXPECT_NE(msg.find("at least 131072"), std::string::npos) << msg;
}

TEST(LemonadeErrorDecodeTest, ContextRemedyWindowIsStrictlyAbovePowerOfTwoPrompt) {
    const std::string msg = ctxOverflowRemedy(
        {{"message", kOverflowMessage}, {"n_ctx", 32768}, {"n_prompt_tokens", 65536}});
    EXPECT_NE(msg.find("at least 131072"), std::string::npos) << msg;
}

TEST(LemonadeErrorDecodeTest, ContextRemedyWindowIsAboveCurrentWindow) {
    // A server reporting a prompt below n_ctx must still be told to grow.
    const std::string msg = ctxOverflowRemedy(
        {{"message", kOverflowMessage}, {"n_ctx", 16384}, {"n_prompt_tokens", 100}});
    EXPECT_NE(msg.find("at least 32768"), std::string::npos) << msg;
}

TEST(LemonadeErrorDecodeTest, ContextRemedyWithoutTokenCountsSuggestsNoNumber) {
    const std::string msg = ctxOverflowRemedy({{"message", kOverflowMessage}});
    EXPECT_NE(msg.find("a larger window"), std::string::npos) << msg;
    EXPECT_EQ(msg.find("at least"), std::string::npos) << msg;
    EXPECT_NE(msg.find("GAIA_CONTEXT_SIZE"), std::string::npos) << msg;
}

TEST(LemonadeErrorDecodeTest, ContextRemedyNearIntMaxDoesNotOverflow) {
    const std::string msg = ctxOverflowRemedy(
        {{"message", kOverflowMessage}, {"n_ctx", 16384}, {"n_prompt_tokens", 2147483647}});
    EXPECT_NE(msg.find("at least 2147483648"), std::string::npos) << msg;
}

TEST(LemonadeErrorDecodeTest, OtherErrorsCarryNoContextRemedy) {
    const std::string msg = ctxOverflowRemedy({{"message", "model not found"}, {"n_ctx", 16384}});
    EXPECT_EQ(msg, "model not found");
}

TEST(LemonadeErrorDecodeTest, StreamingUnterminatedErrorEventIsNotLost) {
    bench::MockLlmServer server;
    server.enableSseStreaming(true);
    server.pushSseStream(R"(data: {"error":{"message":"model crashed"}})");
    LemonadeClient client(server.baseUrl());

    EXPECT_EQ(streamError(client), "model crashed");
}

TEST(LemonadeErrorDecodeTest, StreamingErrorAfterTokensIsNotATruncatedAnswer) {
    bench::MockLlmServer server;
    server.enableSseStreaming(true);
    server.pushSseStream(
        "data: {\"choices\":[{\"delta\":{\"content\":\"Half an\"}}]}\n\n"
        "data: {\"error\":\"backend went away\"}\n\n");
    LemonadeClient client(server.baseUrl());

    EXPECT_EQ(streamError(client), "backend went away");
}

TEST(LemonadeErrorDecodeTest, StreamingBareJsonErrorBodySurfaces) {
    // A server that ignores "stream": true and answers with a plain JSON body.
    bench::MockLlmServer server;
    server.pushResponse(kCtxErrorJson);
    LemonadeClient client(server.baseUrl());

    const std::string msg = streamError(client);
    EXPECT_NE(msg.find("Server context window too small"), std::string::npos) << msg;
}

TEST(LemonadeErrorDecodeTest, StreamingNon2xxStillRaisesHttpError) {
    bench::MockLlmServer server;
    server.pushResponse(R"({"detail":"model not loaded"})", 500);
    LemonadeClient client(server.baseUrl());

    const std::string msg = streamError(client);
    EXPECT_EQ(msg.rfind("HttpError: ", 0), 0u) << msg;
    EXPECT_NE(msg.find("model not loaded"), std::string::npos) << msg;
}

TEST(LemonadeErrorDecodeTest, StreamingMalformedEventFailsLoudly) {
    bench::MockLlmServer server;
    server.enableSseStreaming(true);
    server.pushSseStream(
        "data: {\"choices\":[{\"delta\":{\"content\":\"Hello\"}}]}\n\n"
        "data: {\"choices\":[{\"delta\":{\"content\":\" wor\n\n"
        "data: [DONE]\n\n");
    LemonadeClient client(server.baseUrl());

    const std::string msg = streamError(client);
    EXPECT_NE(msg.find("1 streamed event(s)"), std::string::npos) << msg;
    EXPECT_NE(msg.find("/chat/completions"), std::string::npos) << msg;
    EXPECT_NE(msg.find("content"), std::string::npos) << msg;
}

TEST(LemonadeErrorDecodeTest, StreamingCleanStreamStillSucceeds) {
    bench::MockLlmServer server;
    server.enableSseStreaming(true);
    server.pushSseStream(
        ": keep-alive\n\n"
        "data: {\"choices\":[{\"delta\":{\"role\":\"assistant\"}}]}\n\n"
        "data: {\"choices\":[{\"delta\":{\"content\":\"ok\"}}]}\n\n"
        "data: {\"choices\":[],\"usage\":{\"prompt_tokens\":1}}\n\n"
        "data: [DONE]\n\n");
    LemonadeClient client(server.baseUrl());

    std::string streamed;
    EXPECT_NO_THROW(client.chatCompletionsStreaming(
        kChatRequest, [&streamed](const std::string& t) { streamed += t; }));
    EXPECT_EQ(streamed, "ok");
}

TEST(LemonadeErrorDecodeTest, NonStreamingLemonadeContextError) {
    bench::MockLlmServer server;
    server.pushResponse(kCtxErrorJson);
    LemonadeClient client(server.baseUrl());

    try {
        client.chatCompletions(kChatRequest);
        FAIL() << "expected runtime_error";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("n_ctx=16384"), std::string::npos) << e.what();
    }
}

TEST(LemonadeErrorDecodeTest, NonStreamingOpenAiShapedErrorKeepsItsMessage) {
    bench::MockLlmServer server;
    server.pushResponse(R"({"error":{"message":"model 'x' not found","type":"invalid_request"}})");
    LemonadeClient client(server.baseUrl());

    try {
        client.chatCompletions(kChatRequest);
        FAIL() << "expected runtime_error";
    } catch (const std::runtime_error& e) {
        EXPECT_STREQ(e.what(), "model 'x' not found");
    }
}

TEST(LemonadeErrorDecodeTest, NonStreamingOddErrorShapesStillThrow) {
    for (const char* body : {R"({"error":42})", R"({"error":{}})",
                             R"({"error":{"details":"not-an-object"}})",
                             R"({"error":{"details":{"response":{"error":"str"}}}})"}) {
        bench::MockLlmServer server;
        server.pushResponse(body);
        LemonadeClient client(server.baseUrl());
        try {
            client.chatCompletions(kChatRequest);
            ADD_FAILURE() << "expected runtime_error for " << body;
        } catch (const std::runtime_error& e) {
            EXPECT_STREQ(e.what(), "LLM server error") << body;
        }
    }
}

TEST(LemonadeErrorDecodeTest, NullErrorFieldIsNotAnErrorInEitherMode) {
    const std::string body =
        R"({"error":null,"choices":[{"message":{"role":"assistant","content":"fine"}}]})";

    bench::MockLlmServer server;
    server.pushResponse(body);
    server.pushResponse(body);
    LemonadeClient client(server.baseUrl());

    EXPECT_EQ(client.chatCompletions(kChatRequest), body);
    EXPECT_EQ(streamError(client), "<no exception>");
}

TEST(LemonadeErrorDecodeTest, NonStreamingNonJsonBodyIsReturnedVerbatim) {
    bench::MockLlmServer server;
    server.pushResponse("not json at all");
    LemonadeClient client(server.baseUrl());

    EXPECT_EQ(client.chatCompletions(kChatRequest), "not json at all");
}

TEST(HttpClientTest, ACancelCheckEndsARequestStillWaitingForItsReply) {
    bench::MockLlmServer server;
    std::atomic<bool> stop{false};
    HttpClientConfig cfg;
    cfg.baseUrl     = server.baseUrl();
    cfg.cancelCheck = [&stop] { return stop.load(); };
    HttpClient http(cfg);

    std::thread later([&] {
        EXPECT_TRUE(
            testsupport::waitUntil([&] { return server.slowRequestCount() >= 1; }, "the slow request to arrive"));
        stop = true;
    });
    const auto t0 = std::chrono::steady_clock::now();
    try {
        http.get("/test/slow");  // answers after 2 s
        ADD_FAILURE() << "expected the request to be cancelled";
    } catch (const HttpError& e) {
        EXPECT_NE(dynamic_cast<const HttpCancelledError*>(&e), nullptr);
        EXPECT_EQ(dynamic_cast<const HttpCancelledBeforeSend*>(&e), nullptr);
        EXPECT_NE(std::string(e.what()).find("cancelled"), std::string::npos) << e.what();
    }
    const auto waited = std::chrono::steady_clock::now() - t0;
    later.join();
    EXPECT_LT(waited, std::chrono::milliseconds(1500));

    EXPECT_THROW(http.get("/api/v1/health"), HttpCancelledBeforeSend);
    stop = false;
    EXPECT_TRUE(http.get("/api/v1/health").ok()) << "the client must work again after a cancel";
}

TEST(HttpClientTest, AResponseSizeLimitStopsTheDownload) {
    bench::MockLlmServer server;
    HttpClientConfig cfg;
    cfg.baseUrl          = server.baseUrl();
    cfg.maxResponseBytes = 1000;
    HttpClient http(cfg);

    HttpResponse capped = http.get("/test/big");
    EXPECT_EQ(capped.status, 200);
    EXPECT_EQ(capped.body.size(), 1000u);
    EXPECT_EQ(capped.body, std::string(1000, 'x'));
    EXPECT_TRUE(capped.truncated) << "a body cut at the cap must say so";

    HttpResponse next = http.get("/api/v1/health");
    EXPECT_TRUE(next.ok()) << "the connection must be usable after a download was cut short";
    EXPECT_FALSE(next.body.empty());
    EXPECT_NE(next.body[0], 'x') << "left-over bytes of the big body were read as this reply";
}

TEST(HttpClientTest, ABodyExactlyAtTheSizeLimitIsNotMarkedCut) {
    bench::MockLlmServer server;
    HttpClientConfig cfg;
    cfg.baseUrl          = server.baseUrl();
    cfg.maxResponseBytes = 4u * 1024u * 1024u;  // the size of /test/big
    HttpClient http(cfg);
    const HttpResponse whole = http.get("/test/big");
    EXPECT_EQ(whole.body.size(), cfg.maxResponseBytes);
    EXPECT_FALSE(whole.truncated);

    cfg.maxResponseBytes -= 1;
    HttpClient oneShort(cfg);
    const HttpResponse cut = oneShort.get("/test/big");
    EXPECT_EQ(cut.body.size(), cfg.maxResponseBytes);
    EXPECT_TRUE(cut.truncated);

    HttpClient uncapped(server.baseUrl());
    EXPECT_FALSE(uncapped.get("/test/big").truncated);
}

TEST(HttpClientTest, AnErrorPageOverTheSizeLimitIsStillAnError) {
    bench::MockLlmServer server;
    HttpClientConfig cfg;
    cfg.baseUrl          = server.baseUrl();
    cfg.maxResponseBytes = 1000;
    HttpClient http(cfg);
    try {
        http.get("/test/big-error");
        ADD_FAILURE() << "a cut-short 500 page came back as content";
    } catch (const HttpError& e) {
        EXPECT_EQ(e.status(), 500);
    }
    EXPECT_TRUE(http.get("/api/v1/health").ok()) << "the connection must be usable afterwards";
}

TEST(HttpClientTest, PostWithLimitsKeepsAReplyUpToTheSizeLimitAndNoFurther) {
    bench::MockLlmServer server;
    HttpClient http(server.baseUrl());
    HttpReplyLimits limits;
    limits.maxBytes = 1000;

    for (const std::size_t size : {std::size_t{0}, std::size_t{999}, std::size_t{1000}}) {
        const HttpResponse res = http.postWithLimits("/test/echo", std::string(size, 'b'), limits,
                                                     {{"X-Gaia-Test", "seen"}});
        EXPECT_EQ(res.status, 200);
        EXPECT_EQ(res.body, std::string(size, 'b'));
        EXPECT_EQ(res.header("X-Gaia-Test-Seen"), "seen");
        EXPECT_EQ(res.header("X-Gaia-Content-Type"), "application/json");
    }
    for (const std::size_t size : {std::size_t{1001}, std::size_t{4u << 20}}) {
        try {
            http.postWithLimits("/test/echo", std::string(size, 'b'), limits);
            ADD_FAILURE() << "a " << size << "-byte reply was kept past a 1000-byte limit";
        } catch (const HttpError& e) {
            EXPECT_EQ(e.status(), 0);
            EXPECT_NE(std::string(e.what()).find("1000-byte limit"), std::string::npos) << e.what();
        }
        EXPECT_TRUE(http.get("/api/v1/health").ok()) << "the connection must be usable afterwards";
    }
}

TEST(HttpClientTest, MultipartUploadsRespectReplyLimits) {
    bench::MockLlmServer server;
    HttpClient http(server.baseUrl());
    const std::vector<HttpMultipartPart> parts = {{"file", "test", "image.png", "image/png"}};
    EXPECT_THROW(http.postMultipartWithLimits("/test/peer", parts, {10, 1}), HttpError);
    const auto response = http.postMultipartWithLimits("/test/peer", parts, {10, 1024});
    EXPECT_GT(response.body.size(), 1u);

    http.setCancelCheck([] { return true; });
    EXPECT_THROW(http.postMultipartWithLimits("/api/v1/chat/completions", parts, {10, 1024}), HttpError);
    EXPECT_EQ(server.requestCount(), 0);
}

TEST(HttpClientTest, PostWithLimitsReportsAnErrorStatusWithItsBody) {
    bench::MockLlmServer server;
    HttpClient http(server.baseUrl());
    HttpReplyLimits limits;
    limits.totalTimeoutSec = 60;
    limits.maxBytes        = 1u << 20;
    try {
        http.postWithLimits("/test/stream-error", "{}", limits);
        ADD_FAILURE() << "an error status came back as a reply";
    } catch (const HttpError& e) {
        EXPECT_GE(e.status(), 400);
        EXPECT_FALSE(e.body().empty());
    }
}

TEST(HttpClientTest, PostWithLimitsEndsAReplyThatNeverFinishes) {
    httplib::Server endless;
    std::atomic<bool> stop{false};
    const std::string burst(16 * 1024, ' ');
    endless.Post("/endless", [&](const httplib::Request&, httplib::Response& res) {
        // Not a type the server would compress: blanks shrink so far that nothing is sent for seconds.
        res.set_chunked_content_provider("application/octet-stream", [&](size_t, httplib::DataSink& sink) {
            if (stop.load()) return false;
            std::this_thread::sleep_for(std::chrono::milliseconds(20));
            return sink.write(burst.data(), burst.size());
        });
    });
    endless.Post("/short", [](const httplib::Request&, httplib::Response& res) {
        res.set_content("done", "text/plain");
    });
    const int port = endless.bind_to_any_port("127.0.0.1");
    std::thread serving([&endless] { endless.listen_after_bind(); });
    endless.wait_until_ready();

    HttpClient http("http://127.0.0.1:" + std::to_string(port));
    HttpReplyLimits limits;
    limits.totalTimeoutSec = 1;
    const auto t0 = std::chrono::steady_clock::now();
    std::string failure;
    try {
        // A 30 s read timeout never fires here: a byte arrives every 20 ms.
        http.postWithLimits("/endless", "{}", limits, {}, 30);
    } catch (const HttpError& e) {
        failure = e.what();
        EXPECT_EQ(e.status(), 0);
    }
    const auto waited = std::chrono::steady_clock::now() - t0;
    EXPECT_NE(failure.find("had started but was not finished 1s after"), std::string::npos) << failure;
    EXPECT_GE(waited, std::chrono::milliseconds(950));
    EXPECT_LT(waited, std::chrono::seconds(10));
    HttpReplyLimits roomy;
    roomy.totalTimeoutSec = 60;
    EXPECT_EQ(http.postWithLimits("/short", "{}", roomy).body, "done")
        << "the connection must be usable afterwards";

    stop = true;
    endless.stop();
    serving.join();
}

// The total limit holds for a server that goes quiet too, not only for one that keeps sending.
TEST(HttpClientTest, PostWithLimitsEndsAReplyThatGoesQuiet) {
    httplib::Server quiet;
    std::atomic<bool> stop{false};
    const auto waitForStop = [&stop] {
        while (!stop.load()) std::this_thread::sleep_for(std::chrono::milliseconds(20));
    };
    quiet.Post("/silent", [&](const httplib::Request&, httplib::Response&) { waitForStop(); });
    quiet.Post("/stalls", [&](const httplib::Request&, httplib::Response& res) {
        res.set_chunked_content_provider("application/json", [&](size_t offset, httplib::DataSink& sink) {
            if (offset == 0) return sink.write("{", 1);
            waitForStop();
            return false;
        });
    });
    // Compressed, blanks shrink so far that the server holds them back: after the first bytes it
    // needs 4 MB, some 20 s of these, before it sends more.
    const std::string blanks(4 * 1024, ' ');
    quiet.Post("/compressed", [&](const httplib::Request&, httplib::Response& res) {
        res.set_chunked_content_provider("application/json", [&](size_t, httplib::DataSink& sink) {
            if (stop.load()) return false;
            std::this_thread::sleep_for(std::chrono::milliseconds(20));
            return sink.write(blanks.data(), blanks.size());
        });
    });
    quiet.Post("/slow", [](const httplib::Request&, httplib::Response& res) {
        std::this_thread::sleep_for(std::chrono::milliseconds(1500));
        res.set_content("done", "text/plain");
    });
    const int port = quiet.bind_to_any_port("127.0.0.1");
    std::thread serving([&quiet] { quiet.listen_after_bind(); });
    quiet.wait_until_ready();

    HttpClient http("http://127.0.0.1:" + std::to_string(port));
    HttpReplyLimits limits;
    limits.totalTimeoutSec = 1;
    for (const char* path : {"/silent", "/stalls", "/compressed"}) {
        SCOPED_TRACE(path);
        const auto t0 = std::chrono::steady_clock::now();
        std::string failure;
        try {
            http.postWithLimits(path, "{}", limits, {}, 30);
        } catch (const HttpError& e) {
            failure = e.what();
            EXPECT_EQ(e.transport(), TransportFailure::Timeout);
        }
        const auto waited = std::chrono::steady_clock::now() - t0;
        const bool began = std::string(path) != "/silent";
        EXPECT_NE(failure.find(began ? "had started but was not finished 1s after" : "no complete response within the 1s"),
                  std::string::npos) << failure;
        EXPECT_EQ(failure.find("Check that the service is running") == std::string::npos, began) << failure;
        EXPECT_GE(waited, std::chrono::milliseconds(950));
        EXPECT_LT(waited, std::chrono::seconds(10)) << "the read timeout ended it, not the total limit";
    }
    EXPECT_EQ(http.post("/slow", "{}").body, "done") << "one request's limit must not stay on the connection";

    stop = true;
    quiet.stop();
    serving.join();
}

TEST(HttpClientTest, ACancelCheckEndsARequestThatCannotBeInterrupted) {
    // An address that answers nothing: the connect attempt just waits, with no open socket to close.
    std::atomic<bool> stop{false};
    HttpClientConfig cfg;
    cfg.baseUrl           = "http://10.255.255.1:81";
    cfg.connectTimeoutSec = 8;
    cfg.cancelCheck       = [&stop] { return stop.load(); };
    HttpClient http(cfg);

    std::thread later([&stop] {
        std::this_thread::sleep_for(std::chrono::milliseconds(300));
        stop = true;
    });
    const auto t0 = std::chrono::steady_clock::now();
    std::string failure;
    try {
        http.get("/x");
    } catch (const HttpError& e) {
        failure = e.what();
    }
    const auto waited = std::chrono::steady_clock::now() - t0;
    later.join();
    if (failure.find("cancelled") == std::string::npos) {
        GTEST_SKIP() << "this network refuses the address at once, so nothing waited: " << failure;
    }
    EXPECT_LT(waited, std::chrono::milliseconds(2000)) << "the caller waited for a request it had cancelled";
}

TEST(HttpClientTest, AHostNameCanBePinnedToAnAddress) {
    bench::MockLlmServer server;
    const std::string port = server.baseUrl().substr(server.baseUrl().rfind(':'));
    HttpClientConfig cfg;
    cfg.baseUrl       = "http://pinned.invalid" + port;  // a name no resolver answers
    cfg.hostAddresses = {{"pinned.invalid", "127.0.0.1"}};
    HttpClient http(cfg);
    EXPECT_TRUE(http.get("/api/v1/health").ok());
}

#ifndef _WIN32
// A connection a proxy drops long before the read timeout is reported as dropped, with how long it
// waited, not as "no complete response within the 900s read timeout". From Terminal-Bench (DeepSWE):
// Harbor's egress proxy dropped a 60 s reply and the error blamed a 900 s timeout.
TEST(HttpClientTest, AConnectionDroppedBeforeTheTimeoutSaysSoAndHowLongItWaited) {
    const int listener = ::socket(AF_INET, SOCK_STREAM, 0);
    ASSERT_GE(listener, 0);
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    addr.sin_port = 0;
    ASSERT_EQ(::bind(listener, reinterpret_cast<sockaddr*>(&addr), sizeof addr), 0);
    ASSERT_EQ(::listen(listener, 1), 0);
    socklen_t len = sizeof addr;
    ASSERT_EQ(::getsockname(listener, reinterpret_cast<sockaddr*>(&addr), &len), 0);
    const int port = ntohs(addr.sin_port);
    std::thread proxy([listener] {
        const int conn = ::accept(listener, nullptr, nullptr);
        if (conn < 0) return;
        char buf[4096];
        (void)::recv(conn, buf, sizeof buf, 0);  // the request
        std::this_thread::sleep_for(std::chrono::milliseconds(1200));
        ::close(conn);  // dropped, no response
    });
    HttpClient http("http://127.0.0.1:" + std::to_string(port));
    try {
        http.post("/v1/chat/completions", "{}", {}, /*timeoutSec=*/30);
        FAIL() << "expected HttpError";
    } catch (const HttpError& e) {
        const std::string what = e.what();
        EXPECT_NE(what.find("the connection was closed after 1s"), std::string::npos) << what;
        EXPECT_NE(what.find("a proxy or the server dropped it"), std::string::npos) << what;
        EXPECT_EQ(what.find("no complete response within"), std::string::npos) << what;
    }
    proxy.join();
    ::close(listener);
}
#endif

// The silence is counted from the last byte: a long reply that is then dropped did not time out.
TEST(HttpClientTest, AStreamDroppedAfterRunningPastTheReadTimeoutIsADropNotATimeout) {
    for (const bool dropped : {true, false}) {
        SCOPED_TRACE(dropped);
        httplib::Server srv;
        srv.Post("/stream", [dropped](const httplib::Request&, httplib::Response& res) {
            auto step = std::make_shared<int>(0);
            res.set_chunked_content_provider("text/event-stream", [step, dropped](size_t, httplib::DataSink& sink) {
                if (*step == 8) {
                    if (dropped) return false;  // the connection closes with the reply unfinished
                    std::this_thread::sleep_for(std::chrono::milliseconds(4500));
                    sink.done();
                    return true;
                }
                std::this_thread::sleep_for(std::chrono::milliseconds(400));
                ++*step;
                return sink.write(": x\n\n", 5);
            });
        });
        const int port = srv.bind_to_any_port("127.0.0.1");
        std::thread t([&srv] { srv.listen_after_bind(); });
        srv.wait_until_ready();
        HttpClient http("http://127.0.0.1:" + std::to_string(port));
        try {
            http.postStreaming("/stream", "{}", [](const char*, std::size_t) { return true; }, {}, /*timeoutSec=*/3);
            ADD_FAILURE() << "expected HttpError";
        } catch (const HttpError& e) {
            EXPECT_EQ(e.transport(), dropped ? TransportFailure::Dropped : TransportFailure::Timeout) << e.what();
            EXPECT_EQ(std::string(e.what()).find("the connection was closed") != std::string::npos, dropped) << e.what();
        }
        srv.stop();
        t.join();
    }
}

// ---------------------------------------------------------------------------
// A user:password@ part in the address: sent as Basic authorization, never shown
// ---------------------------------------------------------------------------

namespace {
// "user:pw-example" in Base64.
constexpr const char* kExampleBasic = "Basic dXNlcjpwdy1leGFtcGxl";

std::string withSignIn(const std::string& url, const std::string& userinfo = "user:pw-example") {
    return "http://" + userinfo + "@" + url.substr(std::string("http://").size());
}
} // namespace

TEST(RedactUrlCredentialsTest, HidesTheSignInPartAndKeepsTheRest) {
    EXPECT_EQ(redactUrlCredentials("http://user:pw-example@host:8000/api/v1"), "http://***@host:8000/api/v1");
    EXPECT_EQ(redactUrlCredentials("https://user@host/v1?q=1"), "https://***@host/v1?q=1");
    EXPECT_EQ(redactUrlCredentials("http://a:b@c@host"), "http://***@host");
    EXPECT_EQ(redactUrlCredentials("user:pw-example@host:1"), "***@host:1");
    EXPECT_EQ(redactUrlCredentials("http://[::1]:8000/api/v1"), "http://[::1]:8000/api/v1");
}

TEST(RedactUrlCredentialsTest, LeavesAnAtSignOutsideTheHostAlone) {
    EXPECT_EQ(redactUrlCredentials("http://localhost:13305/api/v1"), "http://localhost:13305/api/v1");
    EXPECT_EQ(redactUrlCredentials("http://host/models/name@1.0"), "http://host/models/name@1.0");
    EXPECT_EQ(redactUrlCredentials("http://host?who=a@b"), "http://host?who=a@b");
    EXPECT_EQ(redactUrlCredentials(""), "");
}

TEST(HttpClientTest, AnAddressSignInPartIsSentAsBasicAuthorization) {
    bench::MockLlmServer server;
    server.pushResponse(R"({"choices":[{"message":{"content":"ok"}}]})");
    HttpClient http(withSignIn(server.baseUrl()));

    EXPECT_TRUE(http.post("/api/v1/chat/completions", "{}").ok());
    ASSERT_EQ(server.receivedAuthorization().size(), 1u);
    EXPECT_EQ(server.receivedAuthorization()[0], kExampleBasic);
}

TEST(HttpClientTest, APercentEncodedSignInPartIsDecodedBeforeSending) {
    bench::MockLlmServer server;
    server.pushResponse(R"({"choices":[{"message":{"content":"ok"}}]})");
    HttpClient http(withSignIn(server.baseUrl(), "user:pw%2Dexample"));

    http.post("/api/v1/chat/completions", "{}");
    ASSERT_EQ(server.receivedAuthorization().size(), 1u);
    EXPECT_EQ(server.receivedAuthorization()[0], kExampleBasic);
}

TEST(HttpClientTest, AnExplicitAuthorizationHeaderWinsOverTheAddressSignInPart) {
    bench::MockLlmServer server;
    server.pushResponse(R"({"choices":[{"message":{"content":"ok"}}]})");
    HttpClient http(withSignIn(server.baseUrl()));
    http.setDefaultHeader("Authorization", "Bearer example-key");

    http.post("/api/v1/chat/completions", "{}");
    ASSERT_EQ(server.receivedAuthorization().size(), 1u);
    EXPECT_EQ(server.receivedAuthorization()[0], "Bearer example-key");
}

TEST(HttpClientTest, AnAddressWithoutASignInPartSendsNoAuthorization) {
    bench::MockLlmServer server;
    server.pushResponse(R"({"choices":[{"message":{"content":"ok"}}]})");
    HttpClient http(server.baseUrl());

    http.post("/api/v1/chat/completions", "{}");
    ASSERT_EQ(server.receivedAuthorization().size(), 1u);
    EXPECT_EQ(server.receivedAuthorization()[0], "");
}

TEST(HttpClientTest, FailuresNeverRepeatTheAddressSignInPart) {
    const std::vector<std::string> urls = {withSignIn(kUnreachableUrl), "http://user:pw-example@127.0.0.1:0",
                                           "http://user:pw-example@/api/v1"};
    for (const auto& url : urls) {
        try {
            HttpClient(url).get("/api/v1/health");
            FAIL() << "expected HttpError for " << redactUrlCredentials(url);
        } catch (const HttpError& e) {
            EXPECT_EQ(std::string(e.what()).find("pw-example"), std::string::npos) << "message shows the sign-in part";
            EXPECT_EQ(e.url().find("pw-example"), std::string::npos) << "url() shows the sign-in part";
        }
    }
}

TEST(HttpClientTest, AnErrorStatusNeverRepeatsTheAddressSignInPart) {
    bench::MockLlmServer server;
    HttpClient http(withSignIn(server.baseUrl()));
    try {
        http.get("/no/such/path");
        FAIL() << "expected HttpError";
    } catch (const HttpError& e) {
        EXPECT_EQ(e.status(), 404);
        EXPECT_EQ(std::string(e.what()).find("pw-example"), std::string::npos) << "message shows the sign-in part";
        EXPECT_EQ(e.url().find("pw-example"), std::string::npos) << "url() shows the sign-in part";
    }
}

TEST(LemonadeOverHttpClientTest, DisplayUrlHidesTheSignInPartAndRequestsStillCarryIt) {
    bench::MockLlmServer server;
    server.pushResponse(R"({"choices":[{"message":{"content":"ok"}}]})");
    LemonadeClient client(LemonadeClientConfig{withSignIn(server.baseUrl())});

    EXPECT_EQ(client.displayUrl(), "http://***@127.0.0.1:" + std::to_string(server.port()) + "/api/v1");
    EXPECT_EQ(client.getStatus().url.find("pw-example"), std::string::npos);
    client.chatCompletions(json{{"model", "m"}, {"messages", json::array()}});
    ASSERT_EQ(server.receivedAuthorization().size(), 1u);
    EXPECT_EQ(server.receivedAuthorization()[0], kExampleBasic);
}

// ---------------------------------------------------------------------------
// TLS verification and platform trust store
// ---------------------------------------------------------------------------

#ifdef CPPHTTPLIB_OPENSSL_SUPPORT
namespace {

struct SelfSignedTlsServer {
    std::filesystem::path dir;
    std::string           certPath;
    std::string           keyPath;
    std::unique_ptr<httplib::SSLServer> srv;
    std::thread           thread;
    int                   port = 0;

    SelfSignedTlsServer() {
        const auto stamp = std::chrono::steady_clock::now().time_since_epoch().count();
        dir = std::filesystem::temp_directory_path() /
              ("gaia_tls_test_" + std::to_string(stamp));
        std::filesystem::create_directories(dir);
        certPath = (dir / "server.crt").string();
        keyPath  = (dir / "server.key").string();

        EVP_PKEY* pkey = EVP_RSA_gen(2048);
        if (!pkey) throw std::runtime_error("EVP_RSA_gen failed");
        X509* cert = X509_new();
        if (!cert) {
            EVP_PKEY_free(pkey);
            throw std::runtime_error("X509_new failed");
        }
        X509_set_version(cert, 2); // X.509 v3
        ASN1_INTEGER_set(X509_get_serialNumber(cert), 1);
        X509_gmtime_adj(X509_get_notBefore(cert), -3600);
        X509_gmtime_adj(X509_get_notAfter(cert), 3600);
        X509_set_pubkey(cert, pkey);

        X509_NAME* name = X509_NAME_new();
        X509_NAME_add_entry_by_txt(name, "CN", MBSTRING_ASC,
                                   reinterpret_cast<const unsigned char*>("localhost"), -1, -1, 0);
        X509_set_subject_name(cert, name);
        X509_set_issuer_name(cert, name);
        X509_NAME_free(name);

        X509V3_CTX ctx;
        X509V3_set_ctx_nodb(&ctx);
        X509V3_set_ctx(&ctx, cert, cert, nullptr, nullptr, 0);
        X509_EXTENSION* san = X509V3_EXT_conf_nid(nullptr, &ctx, NID_subject_alt_name,
                                                  "DNS:localhost,IP:127.0.0.1");
        if (san) {
            X509_add_ext(cert, san, -1);
            X509_EXTENSION_free(san);
        }
        X509_sign(cert, pkey, EVP_sha256());

        BIO* kb = BIO_new_file(keyPath.c_str(), "wb");
        BIO* cb = BIO_new_file(certPath.c_str(), "wb");
        if (!kb || !cb) {
            if (kb) BIO_free(kb);
            if (cb) BIO_free(cb);
            X509_free(cert);
            EVP_PKEY_free(pkey);
            throw std::runtime_error("failed to write test TLS cert/key");
        }
        PEM_write_bio_PrivateKey(kb, pkey, nullptr, nullptr, 0, nullptr, nullptr);
        PEM_write_bio_X509(cb, cert);
        BIO_free(kb);
        BIO_free(cb);
        X509_free(cert);
        EVP_PKEY_free(pkey);

        srv = std::make_unique<httplib::SSLServer>(certPath.c_str(), keyPath.c_str());
        srv->Get("/ok", [](const httplib::Request&, httplib::Response& res) {
            res.set_content("tls-ok", "text/plain");
        });
        port = srv->bind_to_any_port("127.0.0.1");
        thread = std::thread([this] { srv->listen_after_bind(); });
        srv->wait_until_ready();
    }

    ~SelfSignedTlsServer() {
        if (srv) srv->stop();
        if (thread.joinable()) thread.join();
        std::error_code ec;
        std::filesystem::remove_all(dir, ec);
    }

    std::string baseUrl() const { return "https://127.0.0.1:" + std::to_string(port); }
};

void expectNoCppConfigSymbols(const std::string& msg) {
    EXPECT_EQ(msg.find("HttpClientConfig"), std::string::npos) << msg;
    EXPECT_EQ(msg.find("caCertPath"), std::string::npos) << msg;
    EXPECT_EQ(msg.find("verifyTls"), std::string::npos) << msg;
}

} // namespace

TEST(HttpClientTlsTest, PlatformTrustStoreIsEnabledByDefault) {
#if defined(__APPLE__) && defined(__clang__) && defined(TARGET_OS_OSX) && TARGET_OS_OSX
    // macOS builds must use Keychain root certificates rather than falling back to /etc/ssl/cert.pem.
#ifndef CPPHTTPLIB_USE_CERTS_FROM_MACOSX_KEYCHAIN
    FAIL() << "CPPHTTPLIB_USE_CERTS_FROM_MACOSX_KEYCHAIN is not enabled on macOS";
#endif
#elif defined(_WIN32)
#ifndef CPPHTTPLIB_WINDOWS_AUTOMATIC_ROOT_CERTIFICATES_UPDATE
    FAIL() << "CPPHTTPLIB_WINDOWS_AUTOMATIC_ROOT_CERTIFICATES_UPDATE is not enabled on Windows";
#endif
#endif
    SUCCEED();
}

TEST(HttpClientTlsTest, UntrustedSelfSignedCertificateFailsWithoutLeakingCppSymbols) {
    SelfSignedTlsServer server;
    HttpClient http(server.baseUrl());

    try {
        http.get("/ok");
        FAIL() << "expected HttpError for untrusted self-signed certificate";
    } catch (const HttpError& e) {
        EXPECT_EQ(e.status(), 0);
        const std::string msg = e.what();
        EXPECT_NE(msg.find("TLS server certificate verification failed"), std::string::npos) << msg;
        EXPECT_TRUE(e.certificateRejected()) << msg;
        expectNoCppConfigSymbols(msg);
    }
}

// The first request already says so: nothing about a rejected certificate is left for a retry to find.
TEST(HttpClientTlsTest, AStreamedRequestMarksAnUntrustedCertificateToo) {
    SelfSignedTlsServer server;
    HttpClient http(server.baseUrl());
    try {
        http.postStreaming("/ok", "{}", [](const char*, std::size_t) { return true; });
        FAIL() << "expected HttpError for untrusted self-signed certificate";
    } catch (const HttpError& e) {
        EXPECT_EQ(e.status(), 0);
        EXPECT_TRUE(e.certificateRejected()) << e.what();
        EXPECT_NE(std::string(e.what()).find("TLS server certificate verification failed"), std::string::npos)
            << e.what();
    }
}

namespace {
class TlsTestAgent : public Agent {
public:
    using Agent::Agent;
    void initForTest() { init(); }
};
} // namespace

// Retrying can't make a certificate trusted, so the turn ends on the first attempt (#10198).
TEST(HttpClientTlsTest, AnAgentReportsAnUntrustedCertificateAtOnceInsteadOfRetrying) {
    SelfSignedTlsServer server;
    for (const bool streaming : {false, true}) {
        AgentConfig cfg;
        cfg.baseUrl = server.baseUrl() + "/v1";
        cfg.modelId = "x";
        cfg.silentMode = true;
        cfg.streaming = streaming;
        cfg.llmRetries = 3;  // a transient failure would wait 2, 4 and 8 s
        TlsTestAgent agent(cfg);
        agent.initForTest();
        const auto started = std::chrono::steady_clock::now();
        const json r = agent.processQuery("hi");
        const double seconds =
            std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count();
        EXPECT_EQ(r.value("status", ""), "error") << r.dump();
        EXPECT_NE(r.value("result", "").find("TLS server certificate verification failed"), std::string::npos)
            << r.dump();
        EXPECT_LT(seconds, 1.5) << "streaming=" << streaming << ": the call was retried";
    }
}

TEST(HttpClientTlsTest, TrustedCaBundleSucceedsAndHostnameMismatchFailsCleanly) {
    SelfSignedTlsServer server;

    HttpClientConfig okCfg;
    okCfg.baseUrl    = server.baseUrl();
    okCfg.caCertPath = server.certPath;
    HttpClient okClient(okCfg);
    const HttpResponse res = okClient.get("/ok");
    EXPECT_EQ(res.status, 200);
    EXPECT_EQ(res.body, "tls-ok");

    HttpClientConfig badHostCfg;
    badHostCfg.baseUrl       = "https://wrong-host.invalid:" + std::to_string(server.port);
    badHostCfg.caCertPath    = server.certPath;
    badHostCfg.hostAddresses = {{"wrong-host.invalid", "127.0.0.1"}};
    HttpClient badHostClient(badHostCfg);
    try {
        badHostClient.get("/ok");
        FAIL() << "expected HttpError for mismatched TLS hostname";
    } catch (const HttpError& e) {
        EXPECT_EQ(e.status(), 0);
        const std::string msg = e.what();
        EXPECT_NE(msg.find("does not match the hostname"), std::string::npos) << msg;
        EXPECT_TRUE(e.certificateRejected()) << msg;
        expectNoCppConfigSymbols(msg);
    }
}

TEST(HttpClientTlsTest, MissingCaBundleFailsWithoutLeakingCppSymbols) {
    SelfSignedTlsServer server;
    HttpClientConfig cfg;
    cfg.baseUrl    = server.baseUrl();
    cfg.caCertPath = (server.dir / "does-not-exist.pem").string();
    HttpClient http(cfg);

    try {
        http.get("/ok");
        FAIL() << "expected HttpError for missing CA bundle";
    } catch (const HttpError& e) {
        EXPECT_EQ(e.status(), 0);
        const std::string msg = e.what();
        EXPECT_NE(msg.find("TLS root certificates could not be loaded"), std::string::npos) << msg;
        EXPECT_FALSE(e.certificateRejected()) << "no certificate was looked at: " << msg;
        expectNoCppConfigSymbols(msg);
    }
}

TEST(HttpClientTlsTest, DisabledVerificationAllowsSelfSignedServer) {
    SelfSignedTlsServer server;
    HttpClientConfig cfg;
    cfg.baseUrl   = server.baseUrl();
    cfg.verifyTls = false;
    HttpClient http(cfg);

    const HttpResponse res = http.get("/ok");
    EXPECT_EQ(res.status, 200);
    EXPECT_EQ(res.body, "tls-ok");
}
#endif // CPPHTTPLIB_OPENSSL_SUPPORT
