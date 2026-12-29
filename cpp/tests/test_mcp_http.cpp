// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// MCP Streamable HTTP transport, driven against an in-process httplib server
// that behaves like a real MCP endpoint: one POST URL, JSON or SSE replies,
// a session id handed out on initialize and enforced afterwards, 202 for
// notifications.

#include "support/unique_temp.h"
#include "support/mock_llm_server.h"
#include "support/mock_mcp_tools_server.h"
#include "support/wait_until.h"
#include <gtest/gtest.h>
#include <gaia/agent.h>
#include <gaia/mcp_client.h>
#include <gaia/mcp_registry.h>
#include <gaia/mcp_stdio_server.h>

#include "../agents/gaiacpp/gaia_agent.h"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <future>
#include <mutex>
#include <set>
#include <string>
#include <thread>
#include <vector>

#include <httplib.h>
#include <nlohmann/json.hpp>

using json = nlohmann::json;
using namespace gaia;
namespace fs = std::filesystem;

namespace {

void setEnvVar(const char* key, const char* value) {
#ifdef _WIN32
    _putenv_s(key, value ? value : "");
#else
    if (value) {
        setenv(key, value, 1);  // NOLINT(concurrency-mt-unsafe)
    } else {
        unsetenv(key);  // NOLINT(concurrency-mt-unsafe)
    }
#endif
}

::testing::AssertionResult contains(const std::string& haystack, const std::string& needle) {
    if (haystack.find(needle) != std::string::npos) return ::testing::AssertionSuccess();
    return ::testing::AssertionFailure() << "expected to find \"" << needle << "\" in:\n"
                                         << haystack;
}

/// One request the mock server saw.
struct SeenRequest {
    json body;
    std::string sessionId;
    std::string protocolVersion;
    std::string accept;
    std::string contentType;
    std::string authorization;
};

/// Minimal MCP Streamable HTTP server on a free loopback port.
class MockMcpHttpServer {
public:
    enum class Reply { Json, Sse, SseHeldOpen, InvalidJson, HtmlContentType, SseNoReply };

    static constexpr const char* kSessionId = "sess-7f3a";
    static constexpr const char* kServerVersion = "2025-06-18";

    explicit MockMcpHttpServer(std::string hold = "", std::string tool = "")
        : hold_(std::move(hold)), tool_(std::move(tool)), server_(std::make_unique<httplib::Server>()) {
        server_->Post("/mcp", [this](const httplib::Request& req, httplib::Response& res) {
            handle(req, res);
        });
        port_ = server_->bind_to_any_port("127.0.0.1");
        if (port_ <= 0) throw std::runtime_error("MockMcpHttpServer: bind failed");
        thread_ = std::thread([this] { server_->listen_after_bind(); });
        EXPECT_TRUE(testsupport::waitListening(*server_));
    }

    ~MockMcpHttpServer() {
        stopping_ = true;
        server_->stop();
        if (thread_.joinable()) thread_.join();
    }

    std::string url(const std::string& path = "/mcp") const {
        return "http://127.0.0.1:" + std::to_string(port_) + path;
    }

    bool waiting() const { return waiting_.load(); }
    void release() { released_ = true; }
    void setReply(Reply r) { reply_ = r; }
    /// Requests whose Authorization differs get 401.
    void requireAuthorization(std::string value) { requiredAuth_ = std::move(value); }
    /// tools/call answers HTTP 500.
    void failToolCalls(bool fail) { failToolCalls_ = fail; }
    /// Forget the session, so the next request carrying it gets 404.
    void expireSession() { sessionValid_ = false; }

    std::vector<SeenRequest> seen() const {
        std::lock_guard<std::mutex> lk(mu_);
        return seen_;
    }

private:
    void handle(const httplib::Request& req, httplib::Response& res) {
        SeenRequest s;
        s.sessionId = req.get_header_value("Mcp-Session-Id");
        s.protocolVersion = req.get_header_value("MCP-Protocol-Version");
        s.accept = req.get_header_value("Accept");
        s.contentType = req.get_header_value("Content-Type");
        s.authorization = req.get_header_value("Authorization");
        s.body = json::parse(req.body, nullptr, false);
        {
            std::lock_guard<std::mutex> lk(mu_);
            seen_.push_back(s);
        }

        if (!requiredAuth_.empty() && s.authorization != requiredAuth_) {
            res.status = 401;
            res.set_content(R"({"error":"unauthorized"})", "application/json");
            return;
        }
        if (s.body.is_discarded() || s.body.value("jsonrpc", "") != "2.0" ||
            s.accept.find("application/json") == std::string::npos ||
            s.accept.find("text/event-stream") == std::string::npos) {
            res.status = 400;
            res.set_content("bad request", "text/plain");
            return;
        }

        const std::string method = s.body.value("method", "");
        if (!hold_.empty() && method == hold_) {
            waiting_ = true;
            EXPECT_TRUE(testsupport::waitUntil([&] { return released_.load() || stopping_.load(); }, "server release"));
            waiting_ = false;
        }
        if (method != "initialize") {
            // Spec: 400 without a session id, 404 for a session the server dropped.
            if (s.sessionId.empty()) {
                res.status = 400;
                res.set_content("missing Mcp-Session-Id", "text/plain");
                return;
            }
            if (s.sessionId != kSessionId || !sessionValid_) {
                res.status = 404;
                res.set_content("session not found", "text/plain");
                return;
            }
        }

        if (!s.body.contains("id")) {  // notification
            res.status = 202;
            return;
        }

        json result;
        if (method == "initialize") {
            sessionValid_ = true;
            res.set_header("Mcp-Session-Id", kSessionId);
            result = {{"protocolVersion", kServerVersion},
                      {"capabilities", {{"tools", json::object()}}},
                      {"serverInfo", {{"name", "mock-mcp"}, {"version", "1.0"}}}};
        } else if (method == "tools/list") {
            result = {{"tools", json::array({
                {{"name", "get_weather"},
                 {"description", "Weather for a city"},
                 {"inputSchema", {{"type", "object"},
                                  {"properties", {{"city", {{"type", "string"}}}}},
                                  {"required", {"city"}}}},
                 {"annotations", {{"readOnlyHint", true}}}},
                {{"name", "delete_file"},
                 {"description", "Delete a file"},
                 {"inputSchema", {{"type", "object"}}}},
            })}};
            if (!tool_.empty()) result["tools"] = json::array({{{"name", tool_}}});
        } else if (method == "tools/call") {
            if (failToolCalls_) {
                res.status = 500;
                res.set_content("internal error", "text/plain");
                return;
            }
            const std::string city = s.body["params"]["arguments"].value("city", "?");
            result = {{"content", json::array({{{"type", "text"}, {"text", "Sunny in " + city}}})}};
        } else {
            reply(res, {{"jsonrpc", "2.0"}, {"id", s.body["id"]},
                        {"error", {{"code", -32601}, {"message", "Method not found"}}}});
            return;
        }
        reply(res, {{"jsonrpc", "2.0"}, {"id", s.body["id"]}, {"result", result}});
    }

    void reply(httplib::Response& res, const json& message) {
        // Server-initiated traffic that precedes the reply on an SSE stream.
        const std::string preamble =
            ": keep-alive comment\n"
            "event: message\n"
            "data: {\"jsonrpc\":\"2.0\",\"method\":\"notifications/message\","
            "\"params\":{\"level\":\"info\",\"data\":\"working\"}}\n\n"
            "data: {\"jsonrpc\":\"2.0\",\"id\":999,\"result\":{}}\n\n";
        switch (reply_.load()) {
            case Reply::Json:
                res.set_content(message.dump(), "application/json");
                break;
            case Reply::Sse: {
                // Payload split over two data: lines, joined with '\n' per SSE.
                std::string dumped = message.dump();
                const size_t mid = dumped.find(',') + 1;
                res.set_content(preamble + "id: 1\r\ndata: " + dumped.substr(0, mid) +
                                    "\r\ndata: " + dumped.substr(mid) + "\r\n\r\n",
                                "text/event-stream");
                break;
            }
            case Reply::SseHeldOpen: {
                const std::string first = preamble + "data: " + message.dump() + "\n\n";
                res.set_chunked_content_provider(
                    "text/event-stream",
                    [this, first, sent = false](size_t, httplib::DataSink& sink) mutable {
                        if (!sent) {
                            sent = true;
                            return sink.write(first.data(), first.size());
                        }
                        // Keep the stream open, as servers may after the reply.
                        for (int i = 0; i < 100 && !stopping_ && sink.is_writable(); ++i) {
                            std::this_thread::sleep_for(std::chrono::milliseconds(50));
                        }
                        sink.done();
                        return true;
                    });
                break;
            }
            case Reply::InvalidJson:
                res.set_content("{\"jsonrpc\": \"2.0\", \"id\": ", "application/json");
                break;
            case Reply::HtmlContentType:
                res.set_content("<html>not mcp</html>", "text/html");
                break;
            case Reply::SseNoReply:
                res.set_content(preamble, "text/event-stream");
                break;
        }
    }

    std::string hold_, tool_;
    std::atomic<bool> waiting_{false};
    std::atomic<bool> released_{false};
    std::unique_ptr<httplib::Server> server_;
    std::thread thread_;
    int port_ = 0;
    std::atomic<Reply> reply_{Reply::Json};
    std::atomic<bool> sessionValid_{true};
    std::atomic<bool> failToolCalls_{false};
    std::atomic<bool> stopping_{false};
    std::string requiredAuth_;
    mutable std::mutex mu_;
    std::vector<SeenRequest> seen_;
};

json httpConfig(const std::string& url, json headers = json::object()) {
    return {{"type", "http"}, {"url", url}, {"headers", std::move(headers)}};
}

/// Connects, lists tools, and calls one — the golden path every mode must pass.
void expectGoldenPath(MockMcpHttpServer& server) {
    MCPClient client = MCPClient::fromConfig("weather", httpConfig(server.url()), 10);
    ASSERT_TRUE(client.connect()) << client.lastError();
    EXPECT_TRUE(client.isConnected());

    auto tools = client.listTools();
    ASSERT_EQ(tools.size(), 2u);
    EXPECT_EQ(tools[0].name, "get_weather");

    json result = client.callTool("get_weather", {{"city", "Austin"}});
    ASSERT_TRUE(result.contains("content")) << result.dump();
    EXPECT_EQ(result["content"], "Sunny in Austin") << "content[] text reaches the model as plain text";
}

} // namespace

// ---------------------------------------------------------------------------
// Handshake and session
// ---------------------------------------------------------------------------

TEST(MCPHttpTransportTest, JsonRepliesGoldenPath) {
    MockMcpHttpServer server;
    expectGoldenPath(server);
}

TEST(MCPHttpTransportTest, SseRepliesSkipServerMessagesAndJoinDataLines) {
    MockMcpHttpServer server;
    server.setReply(MockMcpHttpServer::Reply::Sse);
    expectGoldenPath(server);
}

TEST(MCPHttpTransportTest, SseStreamHeldOpenReturnsAtTheReply) {
    MockMcpHttpServer server;
    server.setReply(MockMcpHttpServer::Reply::SseHeldOpen);
    const auto start = std::chrono::steady_clock::now();
    expectGoldenPath(server);
    // Each reply is followed by a 5s idle stream; waiting for EOF would show here.
    EXPECT_LT(std::chrono::steady_clock::now() - start, std::chrono::seconds(4));
}

TEST(MCPHttpTransportTest, SessionIdAndProtocolVersionRoundTrip) {
    MockMcpHttpServer server;
    MCPClient client = MCPClient::fromConfig("weather", httpConfig(server.url()), 10);
    ASSERT_TRUE(client.connect()) << client.lastError();
    client.listTools();

    auto seen = server.seen();
    ASSERT_EQ(seen.size(), 3u);  // initialize, notifications/initialized, tools/list

    EXPECT_EQ(seen[0].body["method"], "initialize");
    EXPECT_TRUE(seen[0].sessionId.empty());
    EXPECT_TRUE(seen[0].protocolVersion.empty());
    EXPECT_TRUE(seen[0].body["params"]["protocolVersion"].is_string());
    EXPECT_TRUE(contains(seen[0].contentType, "application/json"));

    EXPECT_EQ(seen[1].body["method"], "notifications/initialized");
    EXPECT_FALSE(seen[1].body.contains("id"));
    EXPECT_EQ(seen[1].sessionId, MockMcpHttpServer::kSessionId);
    EXPECT_EQ(seen[1].protocolVersion, MockMcpHttpServer::kServerVersion);

    EXPECT_EQ(seen[2].body["method"], "tools/list");
    EXPECT_EQ(seen[2].sessionId, MockMcpHttpServer::kSessionId);
    EXPECT_EQ(seen[2].protocolVersion, MockMcpHttpServer::kServerVersion);
}

TEST(MCPHttpTransportTest, TransportExposesNegotiatedSession) {
    MockMcpHttpServer server;
    HttpTransport transport(server.url(), {}, 10);
    ASSERT_TRUE(transport.connect());
    json reply = transport.sendRequest("initialize", {{"protocolVersion", "2025-11-25"},
                                                      {"capabilities", json::object()},
                                                      {"clientInfo", {{"name", "t"}}}});
    EXPECT_EQ(reply["result"]["serverInfo"]["name"], "mock-mcp");
    EXPECT_EQ(transport.sessionId(), MockMcpHttpServer::kSessionId);
    EXPECT_EQ(transport.protocolVersion(), MockMcpHttpServer::kServerVersion);

    transport.disconnect();
    EXPECT_FALSE(transport.isConnected());
    EXPECT_TRUE(transport.sessionId().empty());
}

TEST(MCPHttpTransportTest, HttpToolsKeepTheConfirmationGate) {
    MockMcpHttpServer server;
    MCPClient client = MCPClient::fromConfig("weather", httpConfig(server.url()), 10);
    ASSERT_TRUE(client.connect()) << client.lastError();
    auto tools = client.listTools();
    ASSERT_EQ(tools.size(), 2u);
    EXPECT_EQ(tools[0].toToolInfo("weather").policy, ToolPolicy::ALLOW);
    EXPECT_EQ(tools[1].toToolInfo("weather").policy, ToolPolicy::CONFIRM);
    EXPECT_EQ(tools[1].toToolInfo("weather").name, "mcp_weather_delete_file");
}

TEST(MCPHttpTransportTest, UnknownMethodSurfacesTheJsonRpcError) {
    MockMcpHttpServer server;
    HttpTransport transport(server.url(), {}, 10);
    transport.connect();
    transport.sendRequest("initialize", json::object());
    json reply = transport.sendRequest("resources/list");
    ASSERT_TRUE(reply.contains("error"));
    EXPECT_EQ(reply["error"]["message"], "Method not found");
}

// ---------------------------------------------------------------------------
// Header env expansion
// ---------------------------------------------------------------------------

TEST(MCPHttpTransportTest, HeaderEnvVarIsExpandedAndSent) {
    setEnvVar("GAIA_TEST_MCP_HTTP_TOKEN", "s3cret");
    MockMcpHttpServer server;
    server.requireAuthorization("Bearer s3cret");

    MCPClient client = MCPClient::fromConfig(
        "auth", httpConfig(server.url(),
                           {{"Authorization", "Bearer ${GAIA_TEST_MCP_HTTP_TOKEN}"},
                            {"X-Literal", "cost $5 and ${GAIA_TEST_MCP_HTTP_TOKEN}!"}}),
        10);
    ASSERT_TRUE(client.connect()) << client.lastError();
    EXPECT_EQ(client.listTools().size(), 2u);
    for (const auto& s : server.seen()) EXPECT_EQ(s.authorization, "Bearer s3cret");
    setEnvVar("GAIA_TEST_MCP_HTTP_TOKEN", nullptr);
}

TEST(MCPHttpTransportTest, UnsetHeaderEnvVarIsALoudError) {
    setEnvVar("GAIA_TEST_MCP_HTTP_UNSET", nullptr);
    try {
        MCPClient::fromConfig(
            "auth", httpConfig("http://127.0.0.1:1/mcp",
                               {{"Authorization", "Bearer ${GAIA_TEST_MCP_HTTP_UNSET}"}}));
        FAIL() << "expected std::invalid_argument";
    } catch (const std::invalid_argument& e) {
        EXPECT_TRUE(contains(e.what(), "GAIA_TEST_MCP_HTTP_UNSET"));
        EXPECT_TRUE(contains(e.what(), "Authorization"));
        EXPECT_TRUE(contains(e.what(), "not set"));
    }
}

TEST(MCPHttpTransportTest, ExpandEnvVarsEdgeCases) {
    setEnvVar("GAIA_TEST_MCP_A", "x");
    EXPECT_EQ(expandMcpEnvVars("${GAIA_TEST_MCP_A}${GAIA_TEST_MCP_A}", "ctx"), "xx");
    EXPECT_EQ(expandMcpEnvVars("$GAIA_TEST_MCP_A and $", "ctx"), "$GAIA_TEST_MCP_A and $");
    EXPECT_THROW(expandMcpEnvVars("Bearer ${GAIA_TEST_MCP_A", "ctx"), std::invalid_argument);
    EXPECT_THROW(expandMcpEnvVars("${}", "ctx"), std::invalid_argument);
    setEnvVar("GAIA_TEST_MCP_A", nullptr);
}

// ---------------------------------------------------------------------------
// Failures are loud
// ---------------------------------------------------------------------------

TEST(MCPHttpTransportTest, WrongPath404FailsConnectNamingUrlAndStatus) {
    MockMcpHttpServer server;
    MCPClient client = MCPClient::fromConfig("weather", httpConfig(server.url("/nope")), 10);
    EXPECT_FALSE(client.connect());
    EXPECT_TRUE(contains(client.lastError(), server.url("/nope")));
    EXPECT_TRUE(contains(client.lastError(), "404"));
    EXPECT_TRUE(contains(client.lastError(), "\"url\""));
}

TEST(MCPHttpTransportTest, ServerError500OnToolCallThrows) {
    MockMcpHttpServer server;
    MCPClient client = MCPClient::fromConfig("weather", httpConfig(server.url()), 10);
    ASSERT_TRUE(client.connect()) << client.lastError();
    server.failToolCalls(true);
    try {
        client.callTool("get_weather", {{"city", "Austin"}});
        FAIL() << "expected std::runtime_error";
    } catch (const std::runtime_error& e) {
        EXPECT_TRUE(contains(e.what(), "500"));
        EXPECT_TRUE(contains(e.what(), server.url()));
        EXPECT_TRUE(contains(e.what(), "tools/call"));
    }
}

TEST(MCPHttpTransportTest, Unauthorized401NamesTheHeaders) {
    MockMcpHttpServer server;
    server.requireAuthorization("Bearer right");
    MCPClient client = MCPClient::fromConfig(
        "auth", httpConfig(server.url(), {{"Authorization", "Bearer wrong"}}), 10);
    EXPECT_FALSE(client.connect());
    EXPECT_TRUE(contains(client.lastError(), "401"));
    EXPECT_TRUE(contains(client.lastError(), "Authorization"));
}

TEST(MCPHttpTransportTest, ExpiredSession404AsksToReconnect) {
    MockMcpHttpServer server;
    MCPClient client = MCPClient::fromConfig("weather", httpConfig(server.url()), 10);
    ASSERT_TRUE(client.connect()) << client.lastError();
    server.expireSession();
    try {
        client.callTool("get_weather", {{"city", "Austin"}});
        FAIL() << "expected std::runtime_error";
    } catch (const std::runtime_error& e) {
        EXPECT_TRUE(contains(e.what(), "404"));
        EXPECT_TRUE(contains(e.what(), "reconnect"));
    }
    EXPECT_FALSE(client.isConnected());

    // A fresh handshake gets a new session and works again.
    ASSERT_TRUE(client.connect()) << client.lastError();
    EXPECT_EQ(client.callTool("get_weather", {{"city", "Oslo"}})["content"], "Sunny in Oslo");
}

TEST(MCPHttpTransportTest, MalformedJsonBodyFailsConnect) {
    MockMcpHttpServer server;
    server.setReply(MockMcpHttpServer::Reply::InvalidJson);
    MCPClient client = MCPClient::fromConfig("weather", httpConfig(server.url()), 10);
    EXPECT_FALSE(client.connect());
    EXPECT_TRUE(contains(client.lastError(), "invalid JSON"));
    EXPECT_TRUE(contains(client.lastError(), server.url()));
}

TEST(MCPHttpTransportTest, UnexpectedContentTypeFailsConnect) {
    MockMcpHttpServer server;
    server.setReply(MockMcpHttpServer::Reply::HtmlContentType);
    MCPClient client = MCPClient::fromConfig("weather", httpConfig(server.url()), 10);
    EXPECT_FALSE(client.connect());
    EXPECT_TRUE(contains(client.lastError(), "text/html"));
}

TEST(MCPHttpTransportTest, SseStreamWithoutReplyFailsConnect) {
    MockMcpHttpServer server;
    server.setReply(MockMcpHttpServer::Reply::SseNoReply);
    MCPClient client = MCPClient::fromConfig("weather", httpConfig(server.url()), 10);
    EXPECT_FALSE(client.connect());
    EXPECT_TRUE(contains(client.lastError(), "without answering"));
}

TEST(MCPHttpTransportTest, ConnectionRefusedFailsConnect) {
    const std::string url = "http://127.0.0.1:1/mcp";  // nothing listens on port 1
    MCPClient client = MCPClient::fromConfig("gone", httpConfig(url), 2);
    EXPECT_FALSE(client.connect());
    EXPECT_TRUE(contains(client.lastError(), url));
    EXPECT_TRUE(contains(client.lastError(), "running"));
}

// ---------------------------------------------------------------------------
// A URL's sign-in part never reaches a message
// ---------------------------------------------------------------------------

namespace {
const std::string kSignInSecret = "s3cr3t-Pa55";

std::string withSignIn(const std::string& url) {
    return "http://alice:" + kSignInSecret + "@" + url.substr(std::string("http://").size());
}
}  // namespace

// --debug writes each request and reply to stderr, which the TUI's --dev keeps in its log.
TEST(MCPHttpDebugTest, DebugOutputMasksCredentialsInTheUrlArgumentsAndReply) {
    const std::string token = "ghp_abcdefghijklmnopqrstuvwxyz0123456789";
    const std::string urlKey = "glpat-AbCdEfGhIjKlMnOpQrSt";
    const std::string keyBody = "b3BlbnNzaC1rZXktdjEAAAAA";
    MockMcpHttpServer server;
    MCPClient client =
        MCPClient::fromConfig("weather", httpConfig(server.url("/mcp?access_token=" + urlKey)), 10, true);

    ::testing::internal::CaptureStderr();
    const bool connected = client.connect();
    json result;
    if (connected) {
        result = client.callTool("get_weather",
                                 {{"city", token},
                                  {"remote", "https://alice:s3cr3t-Pa55@example.com/repo.git"},
                                  {"key", "-----BEGIN OPENSSH PRIVATE KEY-----\n" + keyBody +
                                              "\n-----END OPENSSH PRIVATE KEY-----"}});
    }
    const std::string printed = ::testing::internal::GetCapturedStderr();

    ASSERT_TRUE(connected) << client.lastError();
    // The server got, and returned, the real values: only what is printed is masked.
    EXPECT_EQ(result["content"], "Sunny in " + token);
    EXPECT_TRUE(contains(printed, "[MCP] Arguments:"));
    EXPECT_TRUE(contains(printed, "[MCP] Received:"));
    EXPECT_TRUE(contains(printed, "Sunny in "));
    EXPECT_TRUE(contains(printed, "[redacted]"));
    EXPECT_TRUE(contains(printed, "[redacted private key]"));
    EXPECT_FALSE(contains(printed, token));
    EXPECT_FALSE(contains(printed, urlKey));
    EXPECT_FALSE(contains(printed, "s3cr3t-Pa55"));
    EXPECT_FALSE(contains(printed, keyBody));
}

TEST(MCPHttpSignInTest, SignInIsSentAndNeverShown) {
    MockMcpHttpServer server;
    server.requireAuthorization("Basic YWxpY2U6czNjcjN0LVBhNTU=");  // alice:s3cr3t-Pa55
    MCPClient client = MCPClient::fromConfig("auth", httpConfig(withSignIn(server.url())), 10);
    ASSERT_TRUE(client.connect()) << client.lastError();
    server.failToolCalls(true);
    try {
        client.callTool("get_weather", {{"city", "Austin"}});
        FAIL() << "expected std::runtime_error";
    } catch (const std::runtime_error& e) {
        EXPECT_TRUE(contains(e.what(), "500"));
        EXPECT_FALSE(contains(e.what(), kSignInSecret)) << e.what();
    }
}

TEST(MCPHttpSignInTest, EveryFailureHidesTheSignIn) {
    using Reply = MockMcpHttpServer::Reply;
    for (Reply reply : {Reply::InvalidJson, Reply::HtmlContentType, Reply::SseNoReply}) {
        MockMcpHttpServer server;
        server.setReply(reply);
        MCPClient client = MCPClient::fromConfig("weather", httpConfig(withSignIn(server.url())), 10);
        EXPECT_FALSE(client.connect());
        EXPECT_FALSE(client.lastError().empty());
        EXPECT_FALSE(contains(client.lastError(), kSignInSecret)) << client.lastError();
    }
    MockMcpHttpServer server;
    MCPClient wrongPath =
        MCPClient::fromConfig("weather", httpConfig(withSignIn(server.url("/nope"))), 10);
    EXPECT_FALSE(wrongPath.connect());
    EXPECT_TRUE(contains(wrongPath.lastError(), "404"));
    EXPECT_FALSE(contains(wrongPath.lastError(), kSignInSecret)) << wrongPath.lastError();
}

TEST(MCPHttpSignInTest, UnreachableServerHidesSignInAndSecretQuery) {
    for (const std::string& url : {"http://alice:" + kSignInSecret + "@127.0.0.1:1/mcp",
                                   "http://" + kSignInSecret + "@127.0.0.1:1/mcp",
                                   "http://al@ice:" + kSignInSecret + "@127.0.0.1:1/mcp",
                                   "http://127.0.0.1:1/mcp?token=" + kSignInSecret,
                                   "http://127.0.0.1:1/mcp?a=1&API_KEY=" + kSignInSecret}) {
        MCPClient client = MCPClient::fromConfig("gone", httpConfig(url), 2);
        EXPECT_FALSE(client.connect());
        EXPECT_TRUE(contains(client.lastError(), "127.0.0.1:1")) << client.lastError();
        EXPECT_FALSE(contains(client.lastError(), kSignInSecret)) << client.lastError();
    }
}

TEST(MCPHttpSignInTest, BadSchemeErrorHidesTheSignIn) {
    try {
        HttpTransport transport("ftp://alice:" + kSignInSecret + "@example.com/mcp");
        FAIL() << "expected std::invalid_argument";
    } catch (const std::invalid_argument& e) {
        EXPECT_TRUE(contains(e.what(), "example.com"));
        EXPECT_FALSE(contains(e.what(), kSignInSecret)) << e.what();
    }
}

// ---------------------------------------------------------------------------
// fromConfig shapes
// ---------------------------------------------------------------------------

TEST(MCPHttpConfigTest, AcceptsStreamableHttpTypeAndUrlOnly) {
    MockMcpHttpServer server;
    for (const json& config : {json{{"type", "streamable-http"}, {"url", server.url()}},
                               json{{"url", server.url()}}}) {
        MCPClient client = MCPClient::fromConfig("s", config, 10);
        ASSERT_TRUE(client.connect()) << config.dump() << ": " << client.lastError();
        EXPECT_EQ(client.listTools().size(), 2u);
    }
}

TEST(MCPHttpConfigTest, RejectsBadShapes) {
    const std::vector<json> bad = {
        {{"type", "http"}},                                              // no url
        {{"type", "http"}, {"url", "ftp://x/mcp"}},                      // not http(s)
        {{"type", "sse"}, {"url", "http://x/sse"}},                      // legacy SSE
        {{"url", "http://x/mcp"}, {"command", "npx"}},                   // ambiguous
        {{"type", "http"}, {"url", "http://x/mcp"}, {"headers", "x"}},   // headers not object
        {{"type", "http"}, {"url", "http://x/mcp"}, {"headers", {{"A", 1}}}},
    };
    for (const auto& config : bad) {
        EXPECT_THROW(MCPClient::fromConfig("s", config), std::invalid_argument) << config.dump();
    }
}

// ---------------------------------------------------------------------------
// Registry: http entries resolve and connect
// ---------------------------------------------------------------------------

class MCPHttpRegistryTest : public ::testing::Test {
protected:
    fs::path dir;

    void SetUp() override {
        dir = fs::temp_directory_path() /
              ("gaia_mcp_http_" + std::to_string(std::chrono::steady_clock::now()
                                                     .time_since_epoch()
                                                     .count()));
        fs::create_directories(dir);
    }
    void TearDown() override {
        std::error_code ec;
        fs::remove_all(dir, ec);
    }

    std::string write(const json& servers) {
        fs::path p = dir / "mcp_servers.json";
        std::ofstream(p) << json{{"mcpServers", servers}}.dump(2);
        return p.string();
    }
};

TEST_F(MCPHttpRegistryTest, HttpEntryResolvesAndConnects) {
    setEnvVar("GAIA_TEST_MCP_REG_TOKEN", "tok");
    MockMcpHttpServer server;
    server.requireAuthorization("Bearer tok");
    MCPRegistry registry({write({{"lemonade",
                                  {{"type", "http"},
                                   {"url", server.url()},
                                   {"headers", {{"Authorization",
                                                 "Bearer ${GAIA_TEST_MCP_REG_TOKEN}"}}}}}})});

    json config = registry.require("lemonade");
    // Expansion happens at connect time, so a reconnect re-reads the env.
    EXPECT_EQ(config["headers"]["Authorization"], "Bearer ${GAIA_TEST_MCP_REG_TOKEN}");
    EXPECT_FALSE(config.contains("command"));

    MCPClient client = MCPClient::fromConfig("lemonade", config, 10);
    ASSERT_TRUE(client.connect()) << client.lastError();
    EXPECT_EQ(client.listTools().size(), 2u);
    setEnvVar("GAIA_TEST_MCP_REG_TOKEN", nullptr);
}

TEST_F(MCPHttpRegistryTest, UrlOnlyEntryIsHttpAndHeadersDefaultToEmpty) {
    MCPRegistry registry({write({{"remote", {{"url", "https://example.invalid/mcp"}}}})});
    json config = registry.require("remote");
    EXPECT_EQ(config["headers"], json::object());
}

TEST_F(MCPHttpRegistryTest, BadHttpEntriesRaise) {
    MCPRegistry registry({write({
        {"nourl", {{"type", "http"}}},
        {"both", {{"url", "http://x/mcp"}, {"command", "npx"}}},
        {"keyring", {{"type", "http"},
                     {"url", "http://x/mcp"},
                     {"headers", {{"Authorization", {{"$keyring", "gaia:lemonade"}}}}}}},
        {"sse", {{"type", "sse"}, {"url", "http://x/sse"}}},
    })});
    auto messageFor = [&](const std::string& id) -> std::string {
        try {
            registry.require(id);
        } catch (const MCPRegistryError& e) {
            return e.what();
        }
        return "";
    };
    EXPECT_TRUE(contains(messageFor("nourl"), "url"));
    EXPECT_TRUE(contains(messageFor("both"), "\"type\""));
    EXPECT_TRUE(contains(messageFor("keyring"), "keyring"));
    EXPECT_TRUE(contains(messageFor("sse"), "'sse'"));
}

// ---------------------------------------------------------------------------
// stdio now completes the handshake too
// ---------------------------------------------------------------------------

TEST(MCPStdioHandshakeTest, ConnectSendsInitializedNotification) {
#ifdef _WIN32
    GTEST_SKIP() << "POSIX-only: uses /bin/sh as the MCP server";
#else
    fs::path dir = fs::temp_directory_path() / testsupport::perProcess("gaia_mcp_stdio_handshake");
    fs::create_directories(dir);
    fs::path out = dir / "second_line.json";
    fs::remove(out);
    fs::path script = dir / "server.sh";
    {
        std::ofstream s(script);
        s << "read _init\n"
          << "printf '{\"jsonrpc\":\"2.0\",\"id\":0,\"result\":{\"serverInfo\":{\"name\":\"sh\"}}}\\n'\n"
          << "read second\n"
          << "printf '%s' \"$second\" > '" << out.string() << "'\n"
          << "read _rest\n";
    }
    MCPClient client = MCPClient::fromConfig("sh", {{"command", "/bin/sh"},
                                                     {"args", {script.string()}}}, 10);
    ASSERT_TRUE(client.connect()) << client.lastError();

    std::string second;
    ASSERT_TRUE(testsupport::waitUntil(
        [&] {
            std::ifstream in(out);
            std::getline(in, second);
            return !second.empty();
        },
        "the server to record the line after initialize"));
    client.disconnect();
    json notification = json::parse(second);
    EXPECT_EQ(notification["method"], "notifications/initialized");
    EXPECT_FALSE(notification.contains("id"));
    fs::remove_all(dir);
#endif
}

namespace {
struct McpWarnings : SilentConsole {
    std::vector<std::string> keys;
    void printKeyedWarning(const std::string&, const std::string& key, const json&) override {
        keys.push_back(key);
    }
};

class McpCallingAgent : public Agent {
public:
    using Agent::adoptMcpClient;
    using Agent::openMcpClient;
    using Agent::Agent;
    void initForTest() { init(); }

protected:
    void registerTools() override {}
};
}  // namespace

TEST(MCPHttpAgentTest, AServerNeededOnTheFirstTurnGetsItsOwnStartupTimeout) {
    for (bool headless : {false, true}) {
        SCOPED_TRACE(headless);
        MockMcpHttpServer required("initialize"), optional("tools/list");
        AgentConfig cfg;
        cfg.silentMode = true;
        cfg.headless = headless;
        McpCallingAgent agent(cfg);
        agent.initForTest();
        std::set<std::string> needed;
        if (!headless) needed.insert("required");
        auto launch = std::async(std::launch::async, [&] {
            return agent.startMcpServers({{"required", httpConfig(required.url())},
                                          {"required_extra", httpConfig(optional.url())}},
                                         std::chrono::milliseconds(0), needed);
        });
        EXPECT_TRUE(testsupport::waitUntil([&] { return required.waiting() && optional.waiting(); },
                                           "both connectors to start"));
        EXPECT_EQ(launch.wait_for(std::chrono::milliseconds(0)), std::future_status::timeout);
        required.release();
        if (!headless) {
            EXPECT_EQ(launch.wait_for(std::chrono::seconds(5)), std::future_status::ready);
        }
        optional.release();
        EXPECT_TRUE(launch.get().empty());
        EXPECT_TRUE(agent.tools().hasTool("mcp_required_get_weather"));
        EXPECT_EQ(agent.tools().hasTool("mcp_required_extra_get_weather"), headless);
        EXPECT_EQ(agent.pendingMcpServers().empty(), headless);
    }
}

TEST(MCPHttpAgentTest, ARequiredServerThatTimesOutFailsBeforeTheRun) {
    MockMcpHttpServer slow("tools/list");
    AgentConfig cfg;
    cfg.silentMode = true;
    McpCallingAgent agent(cfg);
    agent.initForTest();
    auto spec = httpConfig(slow.url());
    spec["timeout"] = 1;
    const auto failed = agent.startMcpServers({{"slow", spec}}, std::chrono::milliseconds(0), {"slow"});
    slow.release();
    ASSERT_EQ(failed.count("slow"), 1u);
    EXPECT_FALSE(failed.at("slow").empty());
    EXPECT_TRUE(agent.pendingMcpServers().empty());
    EXPECT_FALSE(agent.tools().hasTool("mcp_slow_get_weather"));
}

TEST(MCPHttpAgentTest, PendingComputerUseConnectorKeepsItsNameDuringAdoption) {
    MockMcpHttpServer configured("tools/list"), builtIn;
    AgentConfig cfg;
    cfg.silentMode = true;
    cfg.headless = false;
    McpCallingAgent agent(cfg);
    agent.initForTest();
    const std::string name = "gaia-computer";
    ASSERT_TRUE(agent.startMcpServers({{name, httpConfig(configured.url())}}, std::chrono::milliseconds(0)).empty());
    ASSERT_TRUE(testsupport::waitUntil([&] { return configured.waiting(); }, "configured connector pending"));
    std::string why;
    const auto spec = httpConfig(builtIn.url());
    auto client = agent.openMcpClient(name, spec, why);
    ASSERT_NE(client, nullptr) << why;
    EXPECT_THROW(agent.adoptMcpClient(name, spec, std::move(client), why), std::invalid_argument);
    configured.release();
    ASSERT_TRUE(testsupport::waitUntil([&] {
        agent.refreshMcpServers();
        return agent.pendingMcpServers().empty();
    }, "configured connector registered"));
    EXPECT_TRUE(agent.tools().hasTool("mcp_gaia-computer_get_weather"));
}

TEST(MCPHttpAgentTest, AToolSkippedOnALateConnectionGivesATranslatedWarning) {
    MockMcpHttpServer server("tools/list", "  ");
    AgentConfig cfg;
    cfg.silentMode = true;
    McpCallingAgent agent(cfg);
    auto warnings = std::make_unique<McpWarnings>();
    auto* seen = warnings.get();
    agent.setOutputHandler(std::move(warnings));
    agent.initForTest();
    ASSERT_TRUE(agent.startMcpServers({{"city", httpConfig(server.url())}}, std::chrono::milliseconds(0)).empty());
    EXPECT_TRUE(testsupport::waitUntil([&] { return server.waiting(); }, "tools/list to arrive"));
    server.release();
    ASSERT_TRUE(testsupport::waitUntil([&] {
        agent.refreshMcpServers();
        return agent.pendingMcpServers().empty();
    }, "the late connector to join"));
    agent.refreshMcpServers();
    EXPECT_EQ(std::count(seen->keys.begin(), seen->keys.end(), "chat.mcpMissingToolName"), 1);
}

TEST(MCPHttpAgentTest, AnSdkAgentWithoutSearchWarnsOnceAndSendsAllItsTools) {
    std::vector<std::string> names;
    for (int i = 0; i < 60; ++i) names.push_back("lookup_" + std::to_string(i));
    std::multiset<std::string> expected;
    for (const auto& name : names) expected.insert("mcp_windows_" + name);
    bench::MockMcpToolsServer tools(std::move(names));
    bench::MockLlmServer mock;
    mock.pushResponses(R"({"choices":[{"message":{"role":"assistant","content":"ok"}}]})", 2);
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "big-model";
    cfg.nativeToolCalls = NativeToolCalls::Always;
    cfg.streaming = false;
    McpCallingAgent agent(cfg);
    auto warnings = std::make_unique<McpWarnings>();
    auto* seen = warnings.get();
    agent.setOutputHandler(std::move(warnings));
    agent.initForTest();
    ASSERT_TRUE(agent.connectMcpServer("windows", tools.config()));
    EXPECT_EQ(agent.processQuery("hi")["result"], "ok");
    EXPECT_EQ(agent.processQuery("again")["result"], "ok");
    EXPECT_EQ(std::count(seen->keys.begin(), seen->keys.end(), "chat.mcpOverShare"), 1);
    ASSERT_EQ(mock.requestCount(), 2);
    for (const auto& body : mock.receivedBodies()) {
        // The SDK also offers built-ins such as read_tool_output.
        const auto request = json::parse(body);
        std::multiset<std::string> offered;
        for (const auto& tool : request.at("tools")) {
            const auto name = tool.at("function").at("name").get<std::string>();
            EXPECT_NE(name, "search_tools");
            if (name.rfind("mcp_windows_", 0) == 0) offered.insert(name);
        }
        EXPECT_EQ(offered, expected);
    }
}

TEST(MCPHttpAgentTest, ALateSettingsFailureIsTranslatedOnceAndKeptForTheModel) {
    MockMcpHttpServer server("tools/list");
    bench::MockLlmServer mock;
    mock.pushResponses(R"({"choices":[{"message":{"role":"assistant","content":"ok"}}]})", 3);
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "Gemma-4-E4B-it-GGUF";
    cfg.silentMode = true;
    cfg.streaming = false;
    GaiaAgent::Options options;
    options.skills = false;
    options.webTools = false;
    options.memoryPath = ":memory:";
    options.workspaceRoots = {fs::temp_directory_path().u8string()};
    GaiaAgent agent(cfg, options);
    auto warnings = std::make_unique<McpWarnings>();
    auto* seen = warnings.get();
    agent.setOutputHandler(std::move(warnings));
    const auto settings = fs::temp_directory_path() / testsupport::perProcess("late-mcp-settings.json");
    const auto ledger = fs::temp_directory_path() / testsupport::perProcess("late-mcp-ledger.json");
    std::ofstream(settings) << json{{"mcpServers", {{"mcp-git", httpConfig(server.url())},
                                                  {"added", {{"command", "unused"}, {"timeout", -1}}}}}}.dump();
    std::ofstream(ledger) << R"({"version":1,"activations":{"mcp-git":{"installed:gaia":true}}})";
    const auto initial = agent.connectUserMcpServers(settings.u8string(), ledger.u8string());
    fs::remove(settings);
    fs::remove(ledger);
    EXPECT_NE(initial.find("added ("), std::string::npos) << initial;
    EXPECT_TRUE(server.waiting());
    agent.processQuery("first");
    server.setReply(MockMcpHttpServer::Reply::InvalidJson);
    server.release();
    ASSERT_TRUE(testsupport::waitUntil([&] {
        agent.refreshMcpServers();
        return agent.pendingMcpServers().empty();
    }, "the failed tools/list to reach the agent"));
    agent.processQuery("next");
    agent.processQuery("again");
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 3u);
    EXPECT_NE(bodies[0].find("MCP servers still starting: mcp-git"), std::string::npos);
    for (size_t i : {1, 2}) {
        EXPECT_NE(bodies[i].find("Check mcp-git in Settings > Connectors"), std::string::npos);
        EXPECT_NE(bodies[i].find("added ("), std::string::npos);
    }
    for (const auto* key : {"chat.mcpStarting", "chat.mcpFailedHandAddedOne", "chat.mcpFailedBothOne"}) {
        EXPECT_EQ(std::count(seen->keys.begin(), seen->keys.end(), key), 1) << key;
    }
}

TEST(MCPHttpAgentTest, AFailedConnectorAndAToolCountLimitKeepBothTranslations) {
    MockMcpHttpServer server;
    bench::MockLlmServer mock;
    mock.pushResponses(R"({"choices":[{"message":{"role":"assistant","content":"ok"}}]})", 2);
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "Gemma-4-E4B-it-GGUF";
    cfg.silentMode = true;
    cfg.streaming = false;
    GaiaAgent::Options options;
    options.skills = false;
    options.webTools = false;
    options.memoryPath = ":memory:";
    options.workspaceRoots = {fs::temp_directory_path().u8string()};
    options.mcpToolLimit = 1;
    GaiaAgent agent(cfg, options);
    auto warnings = std::make_unique<McpWarnings>();
    auto* seen = warnings.get();
    agent.setOutputHandler(std::move(warnings));
    const auto settings = fs::temp_directory_path() / testsupport::perProcess("mixed-mcp-settings.json");
    std::ofstream(settings) << json{{"mcpServers", {{"weather", httpConfig(server.url())},
                                                  {"added", {{"command", "unused"}, {"timeout", -1}}}}}}.dump();
    agent.connectUserMcpServers(settings.u8string(), settings.u8string() + ".ledger");
    fs::remove(settings);
    agent.applyLaunchConfig({});
    agent.processQuery("hi");
    agent.processQuery("again");
    for (const auto* key : {"chat.mcpFailedHandAddedOne", "chat.mcpOverLimit"}) {
        EXPECT_EQ(std::count(seen->keys.begin(), seen->keys.end(), key), 1) << key;
    }
    ASSERT_EQ(mock.requestCount(), 2);
    const auto last = mock.receivedBodies().back();
    EXPECT_NE(last.find("added ("), std::string::npos);
    EXPECT_NE(last.find("2 tools, over the limit of 1"), std::string::npos);
}

TEST(MCPHttpAgentTest, SlowInitializeAndListDoNotDelayHealthyToolsOrMutateALiveTurn) {
    MockMcpHttpServer first("initialize"), second("tools/list"), healthy;
    bench::MockLlmServer mock;
    mock.pushResponses(R"({"choices":[{"message":{"role":"assistant","content":"ok"},"finish_reason":"stop"}]})", 10);
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "big-model";
    cfg.nativeToolCalls = NativeToolCalls::Always;
    cfg.silentMode = true;
    cfg.streaming = false;
    McpCallingAgent agent(cfg);
    agent.initForTest();
    const auto start = std::chrono::steady_clock::now();
    const auto failed = agent.startMcpServers(
        {{"a", httpConfig(first.url())}, {"b", httpConfig(second.url())}, {"c", httpConfig(healthy.url())}},
        std::chrono::seconds(2));
    ASSERT_TRUE(failed.empty());
    EXPECT_LT(std::chrono::steady_clock::now() - start, std::chrono::seconds(6));
    EXPECT_EQ(agent.pendingMcpServers(), (std::vector<std::string>{"a", "b"}));
    ASSERT_TRUE(first.waiting());
    ASSERT_TRUE(second.waiting());
    EXPECT_TRUE(agent.tools().hasTool("mcp_c_get_weather"));
    EXPECT_FALSE(agent.tools().hasTool("mcp_a_get_weather"));
    EXPECT_FALSE(agent.tools().hasTool("mcp_b_get_weather"));

    agent.toolRegistry().withholdTools({"mcp_b_delete_file"}, false);
    agent.processQuery("first");
    ASSERT_FALSE(mock.receivedBodies().empty());
    const auto before = mock.receivedBodies().front();
    EXPECT_EQ(before.find("mcp_b_get_weather"), std::string::npos);
    EXPECT_NE(before.find("mcp_c_get_weather"), std::string::npos);
    first.release();
    second.release();
    ASSERT_TRUE(testsupport::waitUntil([&] { return first.seen().size() >= 3 && !second.waiting(); },
                                       "both servers to send their tool lists"));
    EXPECT_FALSE(agent.tools().hasTool("mcp_b_get_weather"));
    ASSERT_TRUE(testsupport::waitUntil([&] {
        agent.processQuery("next");
        return agent.pendingMcpServers().empty();
    }, "a new turn to publish both tool lists", std::chrono::seconds(5), std::chrono::milliseconds(50)));
    const auto after = mock.receivedBodies().back();
    EXPECT_NE(after.find("mcp_a_get_weather"), std::string::npos);
    EXPECT_NE(after.find("mcp_b_get_weather"), std::string::npos);
    EXPECT_FALSE(agent.tools().hasTool("mcp_b_delete_file"));
    const auto answer = agent.toolRegistry().executeTool("mcp_b_get_weather", {{"city", "Austin"}});
    EXPECT_NE(answer.dump().find("Sunny in Austin"), std::string::npos) << answer;
}

TEST(MCPHttpAgentTest, ShutdownCancelsPendingDiscoveryInsteadOfWaitingForTheToolTimeout) {
    MockMcpHttpServer first("initialize"), second("tools/list");
    AgentConfig cfg;
    cfg.silentMode = true;
    McpCallingAgent agent(cfg);
    agent.initForTest();
    ASSERT_TRUE(agent.startMcpServers({{"a", httpConfig(first.url())}, {"b", httpConfig(second.url())}},
                                      std::chrono::milliseconds(0)).empty());
    ASSERT_TRUE(testsupport::waitUntil([&] { return first.waiting() && second.waiting(); },
                                       "concurrent initialize and tools/list"));
    EXPECT_THROW(agent.connectMcpServer("a", httpConfig(first.url())), std::invalid_argument);
    agent.disconnectMcpServer("a");
    EXPECT_EQ(agent.pendingMcpServers(), (std::vector<std::string>{"b"}));
    const auto start = std::chrono::steady_clock::now();
    agent.disconnectAllMcp();
    EXPECT_LT(std::chrono::steady_clock::now() - start, std::chrono::seconds(6));
    EXPECT_TRUE(agent.pendingMcpServers().empty());
    EXPECT_FALSE(agent.tools().hasTool("mcp_b_get_weather"));
}

TEST(MCPHttpAgentTest, ContextRefusalIdentifiesTheConnectorTakingUpRoom) {
    MockMcpHttpServer server;
    bench::MockLlmServer mock;
    mock.pushResponse(R"({"error":{"message":"request exceeds the available context size"}})", 400);
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "big-model";
    cfg.silentMode = true;
    cfg.streaming = false;
    McpCallingAgent agent(cfg);
    agent.initForTest();
    ASSERT_TRUE(agent.connectMcpServer("forecast", httpConfig(server.url())));
    const auto reply = agent.processQuery("hello");
    EXPECT_EQ(reply["status"], "error");
    EXPECT_NE(reply.value("result", "").find("'forecast' connector"), std::string::npos) << reply;
}

TEST(MCPHttpAgentTest, LateToolsJoinToolsOnlyRequestsUnderTheLaunchFilters) {
    MockMcpHttpServer server("tools/list");
    GaiaAgent::Options options;
    options.skills = false;
    options.webTools = false;
    options.memoryPath = ":memory:";
    options.workspaceRoots = {fs::temp_directory_path().u8string()};
    AgentConfig cfg;
    cfg.silentMode = true;
    GaiaAgent agent(cfg, options);
    ASSERT_TRUE(agent.startMcpServers({{"city", httpConfig(server.url())}}, std::chrono::milliseconds(0)).empty());
    ASSERT_TRUE(testsupport::waitUntil([&] { return server.waiting(); }, "the delayed tool list"));
    EXPECT_THROW(agent.applyLaunchConfig({"mcp_unrelated_typo"}), std::runtime_error);
    ASSERT_NO_THROW(agent.applyLaunchConfig({"mcp_city_delete_file", "*_delete_file"}, "", nullptr,
                                            {"mcp_city_get_weather", "mcp_city_delete_file", "mcp_*_get_weather"}));

    McpStdioServer bridge(agent, "bridge", "1");
    const json list = {{"jsonrpc", "2.0"}, {"id", 1}, {"method", "tools/list"}};
    EXPECT_TRUE(bridge.handleMessage(list).at("result").at("tools").empty());
    server.release();
    ASSERT_TRUE(testsupport::waitUntil([&] {
        const auto response = bridge.handleMessage(list);
        return response.at("result").at("tools").size() == 1;
    }, "a tools-only request to collect the late connector"));
    ASSERT_TRUE(agent.tools().hasTool("mcp_city_get_weather"));
    EXPECT_FALSE(agent.tools().hasTool("mcp_city_delete_file"));
    const auto reply = bridge.handleMessage({{"jsonrpc", "2.0"}, {"id", 2}, {"method", "tools/call"},
                                             {"params", {{"name", "mcp_city_get_weather"},
                                                         {"arguments", {{"city", "Austin"}}}}}});
    EXPECT_NE(reply.dump().find("Sunny in Austin"), std::string::npos) << reply;
}

TEST(MCPHttpAgentTest, NameCollisionOwnershipIsIndependentOfWhichServerIsSlow) {
    for (const bool slowFirst : {false, true}) {
        MockMcpHttpServer a(slowFirst ? "initialize" : "", "b_c");
        MockMcpHttpServer b(slowFirst ? "" : "tools/list", "c");
        AgentConfig cfg;
        cfg.silentMode = true;
        McpCallingAgent agent(cfg);
        agent.initForTest();
        auto first = httpConfig(a.url());
        first["alwaysAllow"] = {"b_c"};
        ASSERT_TRUE(agent.startMcpServers({{"a", first}, {"a_b", httpConfig(b.url())}},
                                          std::chrono::milliseconds(500)).empty());
        ASSERT_TRUE(testsupport::waitUntil([&] { return a.waiting() || b.waiting(); }, "one slow server"));
        if (slowFirst) EXPECT_FALSE(agent.tools().hasTool("mcp_a_b_c"));
        a.release();
        b.release();
        ASSERT_TRUE(testsupport::waitUntil([&] {
            agent.refreshMcpServers();
            return agent.pendingMcpServers().empty();
        }, "both connectors to join"));
        const auto* chosen = agent.tools().findTool("mcp_a_b_c");
        ASSERT_TRUE(chosen);
        EXPECT_EQ(chosen->mcpServer, "a");
        EXPECT_EQ(chosen->mcpToolName, "b_c");
        const auto reply = agent.toolRegistry().executeTool("mcp_a_b_c", {{"city", "Austin"}});
        EXPECT_NE(reply.dump().find("Sunny in Austin"), std::string::npos) << reply;
        for (const auto& req : b.seen()) EXPECT_NE(req.body.value("method", ""), "tools/call");
    }
}

TEST(MCPHttpAgentTest, AToolCallThatFailedAfterItWasSentIsNotSentAgain) {
    MockMcpHttpServer server;
    AgentConfig cfg;
    cfg.baseUrl = "http://127.0.0.1:9";
    cfg.silentMode = true;
    McpCallingAgent agent(cfg);
    agent.initForTest();
    ASSERT_TRUE(agent.connectMcpServer("weather", httpConfig(server.url())));
    server.failToolCalls(true);

    const json result = agent.toolRegistry().executeTool("mcp_weather_get_weather", {{"city", "Austin"}});

    size_t calls = 0;
    for (const auto& seen : server.seen()) calls += seen.body.value("method", "") == "tools/call" ? 1 : 0;
    EXPECT_EQ(calls, 1u) << "the server may have run the first call, so a second one could repeat its effect";
    EXPECT_NE(result.dump().find("not sent again"), std::string::npos) << result.dump();
}

// One server that won't start leaves the others connected, and is named with its reason.
TEST(MCPHttpAgentTest, AServerThatFailsDoesNotStopTheOthers) {
    MockMcpHttpServer server;
    const fs::path file = fs::temp_directory_path() / testsupport::perProcess("gaia_mcp_connect_many.json");
    {
        std::ofstream out(file);
        out << json{{"mcpServers",
                     {{"weather", httpConfig(server.url())},
                      {"ghost", {{"command", "gaia-no-such-mcp-server-binary"}}}}}}
                   .dump();
    }
    AgentConfig cfg;
    cfg.baseUrl = "http://127.0.0.1:9";
    cfg.silentMode = true;
    McpCallingAgent agent(cfg);
    agent.initForTest();
    const MCPRegistry registry(std::vector<std::string>{file.string()});

    const auto failed = agent.connectMcpServers(registry, [](const std::string&) { return true; });
    std::error_code ec;
    fs::remove(file, ec);

    ASSERT_EQ(failed.size(), 1u);
    EXPECT_EQ(failed.begin()->first, "ghost");
    EXPECT_TRUE(agent.toolRegistry().hasTool("mcp_weather_get_weather"));
}

// ---------------------------------------------------------------------------
// The server's own "timeout" from mcp_servers.json, over HTTP
// ---------------------------------------------------------------------------

// The per-server timeout bounds an HTTP server's calls too, not only a stdio one's, and half a
// second is rounded up to one, never down to "no wait".
TEST(MCPHttpConfigTest, TheServersOwnTimeoutBoundsAnHttpCall) {
    httplib::Server slow;
    std::atomic<bool> release{false};
    slow.Post("/mcp", [&](const httplib::Request&, httplib::Response& res) {
        for (int i = 0; i < 100 && !release.load(); ++i) std::this_thread::sleep_for(std::chrono::milliseconds(100));
        res.status = 503;
        res.set_content("too late", "text/plain");
    });
    const int port = slow.bind_to_any_port("127.0.0.1");
    ASSERT_GT(port, 0);
    std::thread runner([&] { slow.listen_after_bind(); });
    struct Stop {
        httplib::Server& s;
        std::thread& t;
        std::atomic<bool>& r;
        ~Stop() {
            r = true;
            s.stop();
            if (t.joinable()) t.join();
        }
    } stop{slow, runner, release};
    ASSERT_TRUE(testsupport::waitListening(slow));

    const std::string url = "http://127.0.0.1:" + std::to_string(port) + "/mcp";
    for (const json& timeout : {json(1), json(0.5)}) {
        json config = httpConfig(url);
        config["timeout"] = timeout;
        MCPClient client = MCPClient::fromConfig("slow-http", config, 30);  // the agent passes 30
        const auto start = std::chrono::steady_clock::now();
        EXPECT_FALSE(client.connect()) << timeout.dump();
        const auto took = std::chrono::steady_clock::now() - start;
        EXPECT_LT(took, std::chrono::seconds(6)) << "timeout " << timeout.dump() << " was not used";
        EXPECT_GE(took, std::chrono::milliseconds(500)) << "timeout " << timeout.dump() << " waited for nothing";
    }
}

TEST(MCPHttpConfigTest, ABadTimeoutNamesTheServerAndTheFile) {
    try {
        (void)MCPClient::fromConfig("weather-http", {{"type", "http"}, {"url", "http://127.0.0.1:1/mcp"}, {"timeout", 0}});
        FAIL() << "a zero timeout was accepted";
    } catch (const std::invalid_argument& e) {
        const std::string why = e.what();
        EXPECT_NE(why.find("weather-http"), std::string::npos) << why;
        EXPECT_NE(why.find("mcp_servers.json"), std::string::npos) << why;
        EXPECT_NE(why.find("600"), std::string::npos) << why;
    }
}
