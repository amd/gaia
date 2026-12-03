// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// A mock Lemonade / OpenAI-compatible server for testing an agent without a model.
// It is the same server gaia_core's own tests use, behind a header that needs no
// HTTP library: link gaia::gaia_testing (find_package(gaia_core COMPONENTS testing)).
//
//   gaia::testing::MockLlmServer mock;
//   mock.pushResponse(gaia::testing::chatToolCall("c1", "submit", R"({"ok":true})"));
//   mock.pushResponse(gaia::testing::chatAnswer("done"));
//   gaia::AgentConfig cfg;
//   cfg.baseUrl = mock.baseUrl();
//
// Experimental: may change at any minor release (docs/reference/stability.mdx).

#pragma once

#include <future>
#include <memory>
#include <string>
#include <vector>

namespace gaia {
namespace testing {

/// Serves /api/v1/health, /models, /load and /chat/completions on 127.0.0.1 at an
/// OS-assigned port, from a queue of canned replies. Thread-safe; the constructor
/// returns once the server accepts connections and throws std::runtime_error if
/// it cannot bind or never becomes ready.
class MockLlmServer {
public:
    /// @param reportModelLoaded true: /health says the model is loaded, so the agent
    ///   skips /load. false: it says none is, so the agent POSTs /load first.
    explicit MockLlmServer(bool reportModelLoaded = true);
    ~MockLlmServer();

    MockLlmServer(const MockLlmServer&) = delete;
    MockLlmServer& operator=(const MockLlmServer&) = delete;

    int port() const;
    /// Put this in AgentConfig::baseUrl.
    std::string baseUrl() const;

    /// Queue the body the next /chat/completions request gets. With the queue
    /// empty, a request gets defaultAnswer().
    void pushResponse(const std::string& body, int status = 200);
    /// Queue a reply sent `delayMs` after the request arrives.
    void pushDelayedResponse(const std::string& body, int status, int delayMs);
    /// Queue `n` copies of the same 200 reply.
    void pushResponses(const std::string& body, int n);
    /// Queue defaultAnswer(), held back until `release` is ready.
    void holdNextResponse(std::shared_future<void> release);
    void clearQueue();

    /// Answer a request that asks for `"stream":true` as server-sent events.
    void enableSseStreaming(bool enabled);
    /// Queue a raw SSE body for the next streamed request.
    void pushSseStream(const std::string& rawSse);

    /// Body GET /api/v1/health answers with from now on.
    void setHealth(const std::string& body);
    /// Body GET /api/v1/models answers with from now on.
    void setModelsList(const std::string& body);
    /// Status every later POST /api/v1/load answers with (200 by default).
    void setLoadStatus(int status);
    /// Body a refused POST /api/v1/load answers with.
    void setLoadError(const std::string& body);

    /// /chat/completions requests seen so far.
    int requestCount() const;
    /// POST /api/v1/load requests seen so far.
    int loadRequestCount() const;
    /// Every /chat/completions request body, in order.
    std::vector<std::string> receivedBodies() const;
    /// The Authorization header of each /chat/completions request ("" when absent).
    std::vector<std::string> receivedAuthorization() const;

    /// The reply an empty queue gives: a final answer in the prompt-JSON format.
    static std::string defaultAnswer();

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

/// A /chat/completions body whose assistant message is `text`.
std::string chatAnswer(const std::string& text);

/// A /chat/completions body with one native tool call. `argumentsJson` is the
/// arguments object as JSON text, sent verbatim as the string OpenAI's format
/// uses, so a test can send malformed arguments too.
std::string chatToolCall(const std::string& id, const std::string& name,
                         const std::string& argumentsJson);

}  // namespace testing
}  // namespace gaia
