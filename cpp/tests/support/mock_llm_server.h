// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// In-process mock HTTP server mimicking the Lemonade Server API.
// Used by unit tests (VLM / agent) AND benchmarks. Lifted from
// cpp/benchmarks/mock_llm_server.h — the benchmarks now include from here.

#pragma once

#include <atomic>
#include <chrono>
#include <deque>
#include <functional>
#include <future>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

#include <httplib.h>
#include <nlohmann/json.hpp>

// gaia_testing compiles this under its own namespace, so the installed library
// defines no bench:: symbols that could collide with an embedder's.
#ifndef GAIA_MOCK_LLM_SERVER_NAMESPACE
#define GAIA_MOCK_LLM_SERVER_NAMESPACE bench
#endif

namespace GAIA_MOCK_LLM_SERVER_NAMESPACE {

// Default chat completion response — agent returns a final answer immediately.
static const std::string kDefaultAnswer = R"({"choices":[{"message":{"content":"{\"thought\":\"done\",\"goal\":\"complete\",\"answer\":\"benchmark result\"}"}}]})";

// Tool-call response — agent calls the echo tool first.
static const std::string kToolCall = R"({"choices":[{"message":{"content":"{\"thought\":\"calling tool\",\"goal\":\"test\",\"tool\":\"echo\",\"tool_args\":{\"message\":\"bench\"}}"}}]})";

// Health response — reports mock-model as already loaded so ensureModelLoaded() skips /load.
static const std::string kHealthOk = R"({"status":"ok","all_models_loaded":[{"model_name":"mock-model","recipe_options":{"ctx_size":16384}}]})";

// Health response reporting *no* model loaded — forces ensureModelLoaded() to POST /load.
static const std::string kHealthNoModel = R"({"status":"ok","all_models_loaded":[]})";

// Models list response
static const std::string kModelsList = R"({"data":[{"id":"mock-model"}]})";

// Load response
static const std::string kLoadOk = R"({"status":"ok"})";

// The agent's "is this multi-step?" check (cpp/src/agent.cpp), sent before a turn's first reply
// when the agent can show a step list, and the reply that calls the request simple.
inline bool isStageCheck(const std::string& requestBody) {
    return requestBody.find("Decide if the user's request is a multi-step task") != std::string::npos;
}
static const std::string kSimpleStageCheck =
    R"({"choices":[{"message":{"role":"assistant","content":"{\"stages\": null}"}}]})";

class MockLlmServer {
public:
    /// Start server on an OS-assigned port.
    /// Constructor blocks until the server is accepting connections.
    /// @param reportModelLoaded When true, /health claims the model is
    ///   already loaded (skipping /load); when false, forces a /load POST.
    explicit MockLlmServer(bool reportModelLoaded = true)
        : server_(std::make_unique<httplib::Server>()),
          reportModelLoaded_(reportModelLoaded) {
        registerHandlers();

        port_ = server_->bind_to_any_port("127.0.0.1");
        if (port_ <= 0) {
            throw std::runtime_error("MockLlmServer: failed to bind to any port");
        }

        thread_ = std::thread([this]() { server_->listen_after_bind(); });

        waitUntilReady();
    }

    ~MockLlmServer() {
        server_->stop();
        if (thread_.joinable()) {
            thread_.join();
        }
    }

    MockLlmServer(const MockLlmServer&) = delete;
    MockLlmServer& operator=(const MockLlmServer&) = delete;

    int port() const { return port_; }
    std::string baseUrl() const { return "http://127.0.0.1:" + std::to_string(port_); }

    /// Push a chat-completion response body for the next request.
    /// Overload 1: legacy string body, status 200.
    void pushResponse(const std::string& body) {
        std::lock_guard<std::mutex> lk(mu_);
        QueuedResponse qr; qr.body = body; qr.status = 200; responseQueue_.push_back(std::move(qr));
    }
    /// Overload 2: explicit status code.
    void pushResponse(const std::string& body, int status) {
        std::lock_guard<std::mutex> lk(mu_);
        QueuedResponse qr; qr.body = body; qr.status = status; responseQueue_.push_back(std::move(qr));
    }
    /// Overload 2b: explicit status code and Retry-After header.
    void pushResponse(const std::string& body, int status, const std::string& retryAfter) {
        std::lock_guard<std::mutex> lk(mu_);
        QueuedResponse qr; qr.body = body; qr.status = status; qr.retryAfter = retryAfter;
        responseQueue_.push_back(std::move(qr));
    }

    /// Overload 3: answer after `delayMs`, as a server does that worked on the reply first.
    void pushDelayedResponse(const std::string& body, int status, int delayMs) {
        std::lock_guard<std::mutex> lk(mu_);
        QueuedResponse qr; qr.body = body; qr.status = status; qr.delayMs = delayMs;
        responseQueue_.push_back(std::move(qr));
    }

    void pushResponses(const std::string& body, int n) {
        std::lock_guard<std::mutex> lk(mu_);
        for (int i = 0; i < n; ++i) {
            QueuedResponse qr; qr.body = body; qr.status = 200; responseQueue_.push_back(std::move(qr));
        }
    }

    /// Hold the next /chat/completions response until `release` is ready.
    /// Used to deterministically test concurrent entry: the first call
    /// blocks inside the handler while the second thread attempts entry.
    /// The handler consumes this hold once and returns the queued response.
    void holdNextResponse(std::shared_future<void> release, const std::string& body = kDefaultAnswer) {
        std::lock_guard<std::mutex> lk(mu_);
        QueuedResponse qr;
        qr.body = body;
        qr.status = 200;
        qr.releaseHold = std::move(release);
        responseQueue_.push_back(std::move(qr));
    }

    /// Serve /api/v1/chat/completions as a real SSE stream when the request
    /// body asks for one. Off by default so non-streaming tests are unaffected.
    void enableSseStreaming(bool enabled) { sseStreaming_ = enabled; }

    /// Serve `rawSse` verbatim as the next streamed reply (needs
    /// enableSseStreaming). Lets tests send error events and malformed frames.
    void pushSseStream(const std::string& rawSse) {
        std::lock_guard<std::mutex> lk(mu_);
        sseQueue_.push_back(rawSse);
    }

    /// Serve `rawSse` as the next streamed reply one event at a time, `intervalMs` apart: a reply
    /// that keeps streaming, so it never trips a read timeout.
    void pushPacedSseStream(const std::string& rawSse, int intervalMs) {
        std::lock_guard<std::mutex> lk(mu_);
        sseQueue_.push_back(kSsePacedTag + std::to_string(intervalMs) + "\n" + rawSse);
    }

    /// Serve `rawSse`, then drop the connection before the reply is complete, as a server that is
    /// killed mid-reply does.
    void pushDroppedSseStream(const std::string& rawSse) {
        std::lock_guard<std::mutex> lk(mu_);
        sseQueue_.push_back(kSseDroppedTag + rawSse);
    }

    /// Answer the next streamed request with an HTTP error instead of a stream.
    void pushSseError(const std::string& body, int status) {
        std::lock_guard<std::mutex> lk(mu_);
        sseQueue_.push_back(kSseErrorTag + std::to_string(status) + "\n" + body);
    }

    /// Answer each request the queue leaves unanswered with `fn(requestBody)`: a scripted model.
    void setResponder(std::function<std::string(const std::string&)> fn) {
        std::lock_guard<std::mutex> lk(mu_);
        responder_ = std::move(fn);
    }

    void clearQueue() {
        std::lock_guard<std::mutex> lk(mu_);
        responseQueue_.clear();
    }

    int requestCount() const { return requestCount_.load(); }
    /// Stage checks answered "simple" because no reply with "stages" was queued for them.
    /// Those are neither recorded nor counted above, so a test that never thinks about the
    /// agent's "is this multi-step?" check sees the requests it always did.
    int stageCheckCount() const { return stageCheckCount_.load(); }

    /// Number of POSTs to /api/v1/load seen so far.
    int loadRequestCount() const { return loadCount_.load(); }

    /// Number of POSTs to /api/v1/unload seen so far.
    int unloadRequestCount() const { return unloadCount_.load(); }
    /// Number of GETs to /test/slow that have reached the server so far.
    int slowRequestCount() const { return slowCount_.load(); }
    /// Number of GETs to /api/v1/models (the whole catalog) seen so far.
    std::vector<std::string> embeddingRequests() const {
        std::lock_guard<std::mutex> lk(mu_);
        return embeddingRequests_;
    }

    void setEmbeddingHandler(std::function<std::string(const std::string&)> handler) {
        std::lock_guard<std::mutex> lk(mu_);
        embeddingHandler_ = std::move(handler);
    }

    void setEmbeddingResponse(std::string body) {
        std::lock_guard<std::mutex> lk(mu_);
        embeddingHandler_ = {};
        embeddingResponse_ = std::move(body);
    }

    void holdNextEmbedding(std::shared_future<void> release) {
        std::lock_guard<std::mutex> lk(mu_);
        holdEmbedding_ = std::move(release);
    }

    int modelsRequestCount() const { return modelsCount_.load(); }

    /// Body GET /api/v1/health answers with from now on.
    void setHealth(const std::string& body) {
        std::lock_guard<std::mutex> lk(mu_);
        health_ = body;
    }

    /// HTTP status GET /api/v1/health answers with from now on (401, 500, ...).
    void setHealthStatus(int status) {
        std::lock_guard<std::mutex> lk(mu_);
        healthStatus_ = status;
    }

    /// Body GET /api/v1/models answers with from now on (a Lemonade catalog).
    void setModelsList(const std::string& body) {
        std::lock_guard<std::mutex> lk(mu_);
        modelsList_ = body;
    }

    /// GET /api/v1/models answers after `ms`, as Lemonade takes about half a second to.
    void setModelsDelayMs(int ms) { modelsDelayMs_ = ms; }

    // Snapshot one catalogue, then let a newer probe reply first.
    std::future<void> holdNextCatalogue(std::shared_future<void> release) {
        std::lock_guard<std::mutex> lk(mu_);
        holdCatalogue_ = std::move(release);
        capturedCatalogue_ = std::promise<void>();
        return capturedCatalogue_.get_future();
    }

    /// Body every later POST /api/v1/pull answers with, as an event stream (one
    /// `complete` event by default).
    void setPullStream(const std::string& rawSse) {
        std::lock_guard<std::mutex> lk(mu_);
        pullStream_ = rawSse;
    }

    /// All captured request bodies posted to /api/v1/pull, in order.
    std::vector<std::string> receivedPullBodies() const {
        std::lock_guard<std::mutex> lk(mu_);
        return receivedPullBodies_;
    }

    /// When true, every stage check goes to the queue and is recorded like any request.
    void passStageGateToQueue(bool enabled) { passStageGateToQueue_ = enabled; }

    /// Status every later POST /api/v1/load answers with (200 by default).
    void setLoadStatus(int status) { loadStatus_ = status; }

    /// Choose a status from the /load payload, for example to simulate a server's window limit.
    void setLoadResponder(std::function<int(const std::string&)> fn) {
        std::lock_guard<std::mutex> lk(mu_);
        loadResponder_ = std::move(fn);
    }

    /// Body a refused POST /api/v1/load answers with.
    void setLoadError(const std::string& body) {
        std::lock_guard<std::mutex> lk(mu_);
        loadError_ = body;
    }

    /// All captured request bodies posted to /api/v1/load, in order.
    std::vector<std::string> receivedLoadBodies() const {
        std::lock_guard<std::mutex> lk(mu_);
        return receivedLoadBodies_;
    }

    /// All captured request bodies posted to /api/v1/chat/completions, in order.
    std::vector<std::string> receivedBodies() const {
        std::lock_guard<std::mutex> lk(mu_);
        return receivedBodies_;
    }

    /// Authorization header of each /chat/completions request ("" when absent).
    std::vector<std::string> receivedAuthorization() const {
        std::lock_guard<std::mutex> lk(mu_);
        return receivedAuth_;
    }

    /// The @p name header of each /chat/completions request ("" when absent).
    std::vector<std::string> receivedHeader(const std::string& name) const {
        std::lock_guard<std::mutex> lk(mu_);
        std::vector<std::string> out;
        for (const auto& h : receivedHeaders_) {
            auto it = h.find(name);
            out.push_back(it == h.end() ? std::string() : it->second);
        }
        return out;
    }

    /// The @p name header of each client request to @p path ("" when absent), any method.
    std::vector<std::string> receivedHeaderOn(const std::string& path, const std::string& name) const {
        std::lock_guard<std::mutex> lk(mu_);
        std::vector<std::string> out;
        for (const auto& [p, h] : requestHeaders_) {
            if (p != path) continue;
            auto it = h.find(name);
            out.push_back(it == h.end() ? std::string() : it->second);
        }
        return out;
    }

    /// Authorization header of each /health request ("" when absent).
    std::vector<std::string> receivedHealthAuthorization() const {
        std::lock_guard<std::mutex> lk(mu_);
        return receivedHealthAuth_;
    }

private:
    struct QueuedResponse {
        std::string body;
        int status = 200;
        int delayMs = 0;  // how long the handler waits before answering
        std::string retryAfter;              // Retry-After header when not empty
        std::shared_future<void> releaseHold; // when valid(), handler waits
    };

    void registerHandlers() {
        server_->set_pre_routing_handler([this](const httplib::Request& req, httplib::Response&) {
            if (!req.has_header("X-Gaia-Mock-Ready")) {
                std::lock_guard<std::mutex> lk(mu_);
                requestHeaders_.emplace_back(req.path, req.headers);
            }
            return httplib::Server::HandlerResponse::Unhandled;
        });
        server_->Get("/api/v1/health", [this](const httplib::Request& req, httplib::Response& res) {
            std::lock_guard<std::mutex> lk(mu_);
            // The mock's own readiness probe isn't a client request.
            if (!req.has_header("X-Gaia-Mock-Ready")) {
                receivedHealthAuth_.push_back(req.get_header_value("Authorization"));
            }
            const std::string& fixed = reportModelLoaded_ ? kHealthOk : kHealthNoModel;
            res.status = healthStatus_;
            res.set_content(health_.empty() ? fixed : health_, "application/json");
        });

        server_->Post("/api/v1/load", [this](const httplib::Request& req, httplib::Response& res) {
            ++loadCount_;
            std::function<int(const std::string&)> responder;
            {
                std::lock_guard<std::mutex> lk(mu_);
                receivedLoadBodies_.push_back(req.body);
                responder = loadResponder_;
            }
            res.status = responder ? responder(req.body) : loadStatus_.load();
            std::lock_guard<std::mutex> lk(mu_);
            if (res.status == 200) reportModelLoaded_ = true;
            res.set_content(res.status == 200 ? kLoadOk : loadError_, "application/json");
        });

        server_->Post("/api/v1/unload", [this](const httplib::Request&, httplib::Response& res) {
            ++unloadCount_;
            std::lock_guard<std::mutex> lk(mu_);
            reportModelLoaded_ = false;
            health_.clear();
            res.set_content(R"({"status":"ok"})", "application/json");
        });

        server_->Post("/api/v1/pull", [this](const httplib::Request& req, httplib::Response& res) {
            std::lock_guard<std::mutex> lk(mu_);
            receivedPullBodies_.push_back(req.body);
            res.set_content(pullStream_, "text/event-stream");
        });

        server_->Get("/api/v1/models", [this](const httplib::Request&, httplib::Response& res) {
            ++modelsCount_;
            if (const int ms = modelsDelayMs_.load(); ms > 0) std::this_thread::sleep_for(std::chrono::milliseconds(ms));
            std::shared_future<void> release;
            {
                std::lock_guard<std::mutex> lk(mu_);
                res.set_content(modelsList_, "application/json");
                release = std::move(holdCatalogue_);
                if (release.valid()) capturedCatalogue_.set_value();
            }
            if (release.valid()) release.wait();
        });

        server_->Post("/api/v1/embeddings", [this](const httplib::Request& req, httplib::Response& res) {
            std::shared_future<void> release;
            {
                std::lock_guard<std::mutex> lk(mu_);
                embeddingRequests_.push_back(req.body);
                res.set_content(embeddingHandler_ ? embeddingHandler_(req.body) : embeddingResponse_, "application/json");
                release = std::move(holdEmbedding_);
            }
            // Catalogue probes for a concurrent chat must still complete.
            if (release.valid()) release.wait();
        });

        server_->Post("/api/v1/chat/completions",
                      [this](const httplib::Request& req, httplib::Response& res) {
                          if (!passStageGateToQueue_ && isStageCheck(req.body)) {
                              bool queued = false;
                              {
                                  std::lock_guard<std::mutex> lk(mu_);
                                  queued = !responseQueue_.empty() &&
                                           responseQueue_.front().body.find("stages") != std::string::npos;
                              }
                              if (!queued) {
                                  ++stageCheckCount_;
                                  res.set_content(kSimpleStageCheck, "application/json");
                                  return;
                              }
                          }
                          // Store the body BEFORE incrementing requestCount_ so
                          // that any observer polling requestCount() >= N is
                          // guaranteed to find the corresponding body already
                          // present in receivedBodies().
                          {
                              std::lock_guard<std::mutex> lk(mu_);
                              receivedBodies_.push_back(req.body);
                              receivedAuth_.push_back(req.get_header_value("Authorization"));
                              receivedHeaders_.push_back(req.headers);
                          }
                          ++requestCount_;

                          if (sseStreaming_ &&
                              req.body.find("\"stream\":true") != std::string::npos) {
                              std::string raw;
                              {
                                  std::lock_guard<std::mutex> lk(mu_);
                                  if (!sseQueue_.empty()) {
                                      raw = std::move(sseQueue_.front());
                                      sseQueue_.pop_front();
                                  }
                              }
                              if (raw.rfind(kSseErrorTag, 0) == 0) {
                                  const size_t eol = raw.find('\n');
                                  res.status = std::stoi(raw.substr(kSseErrorTag.size(), eol - kSseErrorTag.size()));
                                  res.set_content(raw.substr(eol + 1), "application/json");
                                  return;
                              }
                              if (raw.rfind(kSseDroppedTag, 0) == 0) {
                                  auto sent = std::make_shared<bool>(false);
                                  res.set_chunked_content_provider(
                                      "text/event-stream",
                                      [sent, body = raw.substr(kSseDroppedTag.size())](size_t, httplib::DataSink& sink) {
                                          if (*sent) return false;
                                          *sent = true;
                                          return sink.write(body.data(), body.size());
                                      });
                                  return;
                              }
                              if (raw.rfind(kSsePacedTag, 0) == 0) {
                                  const size_t eol = raw.find('\n');
                                  const int interval = std::stoi(raw.substr(kSsePacedTag.size(), eol - kSsePacedTag.size()));
                                  auto events = std::make_shared<std::vector<std::string>>();
                                  for (size_t at = eol + 1; at < raw.size();) {
                                      const size_t end = raw.find("\n\n", at);
                                      const size_t stop = end == std::string::npos ? raw.size() : end + 2;
                                      events->push_back(raw.substr(at, stop - at));
                                      at = stop;
                                  }
                                  auto next = std::make_shared<size_t>(0);
                                  res.set_chunked_content_provider(
                                      "text/event-stream", [events, next, interval](size_t, httplib::DataSink& sink) {
                                          if (*next >= events->size()) {
                                              sink.done();
                                              return true;
                                          }
                                          if (*next > 0) std::this_thread::sleep_for(std::chrono::milliseconds(interval));
                                          const std::string& e = (*events)[(*next)++];
                                          return sink.write(e.data(), e.size());
                                      });
                                  return;
                              }
                              if (!raw.empty()) {
                                  res.set_content(raw, "text/event-stream");
                                  return;
                              }
                              sendSseChatStream(res);
                              return;
                          }

                          QueuedResponse qr;
                          std::function<std::string(const std::string&)> responder;
                          {
                              std::lock_guard<std::mutex> lk(mu_);
                              if (!responseQueue_.empty()) {
                                  qr = std::move(responseQueue_.front());
                                  responseQueue_.pop_front();
                              } else {
                                  qr.body = kDefaultAnswer;
                                  qr.status = 200;
                                  responder = responder_;
                              }
                          }
                          if (responder) {
                              qr.body = responder(req.body);
                              // llama-server's error bodies name the HTTP status they come with.
                              const auto reply = nlohmann::json::parse(qr.body, nullptr, false);
                              if (reply.is_object() && reply.contains("error") && reply["error"].is_object() &&
                                  reply["error"].contains("code") && reply["error"]["code"].is_number_integer()) {
                                  qr.status = reply["error"]["code"].get<int>();
                              }
                          }
                          if (qr.releaseHold.valid()) {
                              qr.releaseHold.wait();
                          }
                          if (qr.delayMs > 0) {
                              std::this_thread::sleep_for(std::chrono::milliseconds(qr.delayMs));
                          }
                          res.status = qr.status;
                          if (!qr.retryAfter.empty()) res.set_header("Retry-After", qr.retryAfter);
                          res.set_content(qr.body, "application/json");
                      });

        registerGenericHttpRoutes();
    }

    /// OpenAI-style token stream terminated by the [DONE] sentinel.
    inline static const std::string kSseErrorTag = std::string("\x01status:");
    inline static const std::string kSsePacedTag = std::string("\x02paced:");
    inline static const std::string kSseDroppedTag = std::string("\x03") + "dropped:";

    static void sendSseChatStream(httplib::Response& res) {
        auto index = std::make_shared<size_t>(0);
        res.set_chunked_content_provider(
            "text/event-stream", [index](size_t /*offset*/, httplib::DataSink& sink) {
                static const std::vector<std::string> events = {
                    R"(data: {"choices":[{"delta":{"content":"Hello"}}]})"
                    "\n\n",
                    R"(data: {"choices":[{"delta":{"content":" world"}}]})"
                    "\n\n",
                    "data: [DONE]\n\n"};
                if (*index < events.size()) {
                    const std::string& event = events[(*index)++];
                    sink.write(event.data(), event.size());
                } else {
                    sink.done();
                }
                return true;
            });
    }

    /// Transport-level routes under /test/… used by the gaia::HttpClient tests.
    /// They carry no Lemonade semantics — they exercise headers, bodies,
    /// streaming, slow responses, and error statuses.
    void registerGenericHttpRoutes() {
        // A 4 MB body — drives response-size-limit tests.
        server_->Get("/test/big", [](const httplib::Request&, httplib::Response& res) {
            res.set_content(std::string(4u * 1024u * 1024u, 'x'), "text/plain");
        });
        // The same size as an error page.
        server_->Get("/test/big-error", [](const httplib::Request&, httplib::Response& res) {
            res.status = 500;
            res.set_content(std::string(4u * 1024u * 1024u, 'e'), "text/plain");
        });

        // Echoes the X-Gaia-Test request header back as the body.
        server_->Get("/test/echo", [](const httplib::Request& req, httplib::Response& res) {
            res.set_header("X-Gaia-Echo", "pong");
            res.set_content(req.get_header_value("X-Gaia-Test"), "text/plain");
        });

        // Echoes the request body back; reports the received Content-Type.
        server_->Post("/test/echo", [](const httplib::Request& req, httplib::Response& res) {
            res.set_header("X-Gaia-Content-Type", req.get_header_value("Content-Type"));
            res.set_header("X-Gaia-Test-Seen", req.get_header_value("X-Gaia-Test"));
            res.set_content(req.body, "text/plain");
        });

        // Reports the client's source port, which names the connection used.
        auto peer = [](const httplib::Request& req, httplib::Response& res) {
            res.set_content(std::to_string(req.remote_port), "text/plain");
        };
        server_->Get("/test/peer", peer);
        server_->Post("/test/peer", peer);

        // Same, then the server closes the connection.
        server_->Get("/test/peer-close", [](const httplib::Request& req, httplib::Response& res) {
            res.set_header("Connection", "close");
            res.set_content(std::to_string(req.remote_port), "text/plain");
        });

        // Responds after a delay — drives read-timeout tests.
        server_->Get("/test/slow", [this](const httplib::Request&, httplib::Response& res) {
            ++slowCount_;
            std::this_thread::sleep_for(std::chrono::seconds(2));
            res.set_content("late", "text/plain");
        });

        // Non-2xx with a body — drives error-status tests.
        server_->Get("/test/boom", [](const httplib::Request&, httplib::Response& res) {
            res.status = 500;
            res.set_content("boom: upstream exploded", "text/plain");
        });

        // Chunked SSE-shaped stream ending in a [DONE] sentinel.
        server_->Post("/test/stream", [](const httplib::Request&, httplib::Response& res) {
            auto index = std::make_shared<size_t>(0);
            res.set_chunked_content_provider(
                "text/event-stream",
                [index](size_t /*offset*/, httplib::DataSink& sink) {
                    static const std::vector<std::string> chunks = {
                        "data: alpha\n\n", "data: beta\n\n", "data: [DONE]\n\n"};
                    if (*index < chunks.size()) {
                        const std::string& chunk = chunks[(*index)++];
                        sink.write(chunk.data(), chunk.size());
                    } else {
                        sink.done();
                    }
                    return true;
                });
        });

        // Streaming request that fails before any stream body is produced.
        server_->Post("/test/stream-error",
                      [](const httplib::Request&, httplib::Response& res) {
                          res.status = 503;
                          res.set_content("stream unavailable", "text/plain");
                      });
    }

    void waitUntilReady() {
        httplib::Client cli("127.0.0.1", port_);
        cli.set_connection_timeout(1);
        cli.set_read_timeout(1);

        for (int attempt = 0; attempt < 50; ++attempt) {
            auto res = cli.Get("/api/v1/health", httplib::Headers{{"X-Gaia-Mock-Ready", "1"}});
            if (res && res->status == 200) {
                return;
            }
            std::this_thread::sleep_for(std::chrono::milliseconds(20));
        }
        throw std::runtime_error("MockLlmServer: server did not become ready");
    }

    std::unique_ptr<httplib::Server> server_;
    std::thread thread_;
    int port_ = 0;
    bool reportModelLoaded_ = true;
    std::atomic<int> loadStatus_{200};
    std::function<int(const std::string&)> loadResponder_;
    std::atomic<int> modelsDelayMs_{0};
    std::vector<std::string> embeddingRequests_;
    std::string embeddingResponse_;
    std::function<std::string(const std::string&)> embeddingHandler_;
    std::shared_future<void> holdEmbedding_;
    std::shared_future<void> holdCatalogue_;
    std::promise<void> capturedCatalogue_;
    std::string modelsList_ = kModelsList;
    std::string health_;
    int healthStatus_ = 200;
    std::string loadError_ = R"({"error":"load refused"})";
    std::string pullStream_ = "event: complete\ndata: {\"file_index\":1,\"total_files\":1,\"percent\":100}\n\n";
    std::vector<std::string> receivedPullBodies_;
    mutable std::mutex mu_;
    std::deque<QueuedResponse> responseQueue_;
    std::deque<std::string> sseQueue_;
    std::function<std::string(const std::string&)> responder_;
    std::vector<std::string> receivedLoadBodies_;
    std::vector<std::string> receivedBodies_;
    std::vector<std::string> receivedAuth_;
    std::vector<httplib::Headers> receivedHeaders_;
    std::vector<std::pair<std::string, httplib::Headers>> requestHeaders_;
    std::vector<std::string> receivedHealthAuth_;
    std::atomic<int> requestCount_{0};
    std::atomic<int> stageCheckCount_{0};
    std::atomic<int> loadCount_{0};
    std::atomic<int> unloadCount_{0};
    std::atomic<int> slowCount_{0};
    std::atomic<int> modelsCount_{0};
    std::atomic<bool> sseStreaming_{false};
    std::atomic<bool> passStageGateToQueue_{false};
};

} // namespace GAIA_MOCK_LLM_SERVER_NAMESPACE
