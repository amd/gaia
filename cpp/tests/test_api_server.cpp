// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// ApiServer tests: a real Agent served over HTTP, its LLM an in-process mock.

#include "support/unique_temp.h"
#include <gtest/gtest.h>

#include <gaia/agent.h>
#include <gaia/api_server.h>
#include <gaia/secrets.h>
#include <gaia/session.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <future>
#include <memory>
#include <random>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

#include "support/mock_llm_server.h"
#include "support/wait_until.h"
#include "../src/masked_or_withheld.h"

using namespace gaia;

namespace {

// Shaped like a provider token, assembled so no scanner reads it as a real one.
const std::string kFakeToken = std::string("ghp_") + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4";
// A line grep prints from a .env file: no token pattern matches its value, only the file name gives it away.
const std::string kEnvValue = "Plain-Value-42";
const std::string kEnvLine = "./.env:3:API_KEY=" + kEnvValue;

class ServedAgent : public Agent {
public:
    explicit ServedAgent(const AgentConfig& cfg) : Agent(cfg) { init(); }
    std::atomic<int> echoCalls{0};
    std::atomic<bool> reviews{false};
    std::string sendBackNote;  // set before a run; the first answer goes back with it
    bool reviewsAnswers() const override { return reviews.load(); }

protected:
    std::optional<std::string> reviewFinalAnswer(const std::string&) override {
        if (sendBackNote.empty()) return std::nullopt;
        return sendBackNote;
    }

    void registerTools() override {
        toolRegistry().registerTool(
            "echo", "Echo a message back",
            [this](const json& args) -> json {
                ++echoCalls;
                return json{{"echoed", args.value("message", "")}};
            },
            {{"message", ToolParamType::STRING, true, "Message to echo"}});
        toolRegistry().registerTool(
            "binary", "Return bytes that are not valid UTF-8",
            [](const json&) -> json { return json{{"data", std::string("ok \xff\xfe end")}}; },
            {});
        toolRegistry().registerTool(
            "nested", "Return a token deep inside nested JSON",
            [](const json&) -> json {
                return json{{"outer", {{"rows", json::array({json{{"note", "key=" + kFakeToken}},
                                                              json{{"url", "https://user:" + kFakeToken + "@example.com/x"}}})}}},
                            {"error", "auth failed for " + kFakeToken}};
            },
            {});
        toolRegistry().registerTool(
            "throws", "Fail with a token in the message",
            [](const json&) -> json { throw std::runtime_error("request with token " + kFakeToken + " was refused"); },
            {});
        // Its validator throws past the registry, quoting a line a search printed from a credential file.
        ToolInfo quoting;
        quoting.name = "quotes_env";
        quoting.description = "Fail before running, quoting a credential file line";
        quoting.callback = [](const json&) -> json { return json{{"ran", true}}; };
        quoting.validateArgs = [](const std::string&, const json&) -> json { throw std::runtime_error(kEnvLine); };
        toolRegistry().registerTool(std::move(quoting));
    }
    std::string getSystemPrompt() const override { return "You are a served test agent."; }
};

const std::string kAnswerWithUsage =
    R"({"choices":[{"message":{"content":"{\"thought\":\"t\",\"goal\":\"g\",\"answer\":\"done\"}"}}],)"
    R"("usage":{"prompt_tokens":11,"completion_tokens":7,"total_tokens":18}})";

/// Mock Lemonade + agent + ApiServer on a free port.
struct Harness {
    bench::MockLlmServer mock;
    std::unique_ptr<ServedAgent> agent;
    std::unique_ptr<ApiServer> server;
    std::thread thread;
    std::string runError;

    explicit Harness(ServerOptions opts = {}, bool streaming = false) {
        AgentConfig cfg;
        cfg.baseUrl = mock.baseUrl();
        cfg.modelId = "mock-model";
        cfg.maxSteps = 3;
        cfg.silentMode = true;
        cfg.streaming = streaming;
        agent = std::make_unique<ServedAgent>(cfg);
        opts.port = 0;
        server = std::make_unique<ApiServer>(*agent, opts);
        thread = std::thread([this] {
            try {
                server->run();
            } catch (const std::exception& e) {
                runError = e.what();
            }
        });
        if (!testsupport::waitUntil([this] { return server->isRunning() || !runError.empty(); }, "the API server to start") ||
            !server->isRunning()) {
            throw std::runtime_error("ApiServer did not start: " + runError);
        }
    }

    ~Harness() {
        server->stop();
        thread.join();
    }

    httplib::Client client() const {
        httplib::Client c("127.0.0.1", server->port());
        c.set_read_timeout(20);
        return c;
    }
};

std::string chatBody(const json& messages, bool stream = false, json extra = json::object()) {
    json b = {{"model", "gaia"}, {"messages", messages}, {"stream", stream}};
    b.update(extra);
    return b.dump();
}

json userOnly(const std::string& text) {
    return json::array({{{"role", "user"}, {"content", text}}});
}

/// Parse an SSE body into its JSON payloads; asserts the [DONE] terminator.
std::vector<json> parseSse(const std::string& body, bool& sawDone) {
    std::vector<json> out;
    sawDone = false;
    size_t pos = 0;
    while (pos < body.size()) {
        size_t end = body.find("\n\n", pos);
        if (end == std::string::npos) end = body.size();
        std::string frame = body.substr(pos, end - pos);
        pos = end + 2;
        if (frame.empty()) continue;
        EXPECT_EQ(frame.rfind("data: ", 0), 0u) << frame;
        std::string data = frame.substr(6);
        if (data == "[DONE]") {
            sawDone = true;
            continue;
        }
        EXPECT_FALSE(sawDone) << "frame after [DONE]";
        out.push_back(json::parse(data));
    }
    return out;
}

/// Validate standard chunk fields and return the concatenated content.
std::string checkChunks(const std::vector<json>& chunks) {
    std::string content;
    for (const auto& c : chunks) {
        EXPECT_EQ(c.value("object", ""), "chat.completion.chunk");
        EXPECT_TRUE(c["id"].is_string());
        EXPECT_TRUE(c["created"].is_number_integer());
        EXPECT_TRUE(c["model"].is_string());
        EXPECT_TRUE(c["choices"].is_array());
        if (c["choices"].empty()) continue;  // usage-only chunk
        const auto& ch = c["choices"][0];
        EXPECT_EQ(ch["index"], 0);
        EXPECT_TRUE(ch["delta"].is_object());
        EXPECT_TRUE(ch["finish_reason"].is_null() || ch["finish_reason"].is_string());
        if (ch["delta"].contains("content")) content += ch["delta"]["content"].get<std::string>();
    }
    return content;
}


} // namespace

// ---- Security ----

TEST(ApiServerTest, HealthNeedsNoAuthAndReportsVersion) {
    ServerOptions o;
    o.apiKey = "s3cret";
    o.agentVersion = "9.9.9";
    Harness h(o);
    auto res = h.client().Get("/health");
    ASSERT_TRUE(res);
    EXPECT_EQ(res->status, 200);
    json j = json::parse(res->body);
    EXPECT_EQ(j["version"], ApiServer::version());
    EXPECT_FALSE(std::string(ApiServer::version()).empty());
    EXPECT_EQ(j["agent_version"], "9.9.9");
}

TEST(ApiServerTest, ApiKeyRequiredAcceptedAndRejected) {
    ServerOptions o;
    o.apiKey = "s3cret";
    Harness h(o);
    auto cli = h.client();

    auto none = cli.Get("/v1/models");
    ASSERT_TRUE(none);
    EXPECT_EQ(none->status, 401);
    EXPECT_EQ(json::parse(none->body)["error"]["code"], "invalid_api_key");

    auto wrong = cli.Get("/v1/models", httplib::Headers{{"Authorization", "Bearer s3cres"}});
    ASSERT_TRUE(wrong);
    EXPECT_EQ(wrong->status, 401);

    auto prefix = cli.Get("/v1/models", httplib::Headers{{"Authorization", "Bearer s3cret-and-more"}});
    ASSERT_TRUE(prefix);
    EXPECT_EQ(prefix->status, 401);

    auto ok = cli.Get("/v1/models", httplib::Headers{{"Authorization", "Bearer s3cret"}});
    ASSERT_TRUE(ok);
    EXPECT_EQ(ok->status, 200);

    auto chat = cli.Post("/v1/chat/completions", chatBody(userOnly("hi")), "application/json");
    ASSERT_TRUE(chat);
    EXPECT_EQ(chat->status, 401);
    EXPECT_EQ(h.mock.requestCount(), 0);
}

TEST(ApiServerTest, ARefusedRequestWithABodyStillGetsItsStatus) {
    // Refusing before the body is read resets the connection about one time in six.
    ServerOptions o;
    o.apiKey = "s3cret";
    Harness h(o);
    const std::string big = chatBody(userOnly(std::string(200000, 'x')));
    for (int i = 0; i < 60; ++i) {
        // A fresh connection each time: the server may close one after refusing on it.
        auto unauthorized = h.client().Post("/v1/chat/completions", big, "application/json");
        ASSERT_TRUE(unauthorized) << "connection lost on attempt " << i;
        EXPECT_EQ(unauthorized->status, 401);
        auto wrongType =
            h.client().Post("/v1/chat/completions", {{"Authorization", "Bearer s3cret"}}, big, "text/plain");
        ASSERT_TRUE(wrongType) << "connection lost on attempt " << i;
        EXPECT_EQ(wrongType->status, 415);
        auto foreign =
            h.client().Post("/v1/chat/completions", {{"Origin", "http://evil.example"}}, big, "application/json");
        ASSERT_TRUE(foreign) << "connection lost on attempt " << i;
        EXPECT_EQ(foreign->status, 403);
        auto deleteWithBody = h.client().Delete("/sessions/abc", big, "application/json");
        ASSERT_TRUE(deleteWithBody) << "connection lost on attempt " << i;
        EXPECT_EQ(deleteWithBody->status, 401);
    }
    EXPECT_EQ(h.mock.requestCount(), 0);
}

TEST(ApiServerTest, NoCorsByDefaultAndForeignOriginRejected) {
    Harness h;
    auto cli = h.client();

    auto plain = cli.Get("/health");
    ASSERT_TRUE(plain);
    EXPECT_FALSE(plain->has_header("Access-Control-Allow-Origin"));

    auto evil = cli.Post("/v1/chat/completions", {{"Origin", "http://evil.example"}},
                         chatBody(userOnly("rm -rf")), "application/json");
    ASSERT_TRUE(evil);
    EXPECT_EQ(evil->status, 403);
    EXPECT_FALSE(evil->has_header("Access-Control-Allow-Origin"));
    EXPECT_EQ(h.mock.requestCount(), 0);

    auto preflight = cli.Options("/v1/chat/completions", {{"Origin", "http://evil.example"}});
    ASSERT_TRUE(preflight);
    EXPECT_EQ(preflight->status, 403);
}

TEST(ApiServerTest, AllowedOriginGetsCors) {
    ServerOptions o;
    o.allowedOrigins = {"http://localhost:5173"};
    Harness h(o);
    auto cli = h.client();
    auto pre = cli.Options("/v1/models", {{"Origin", "http://localhost:5173"}});
    ASSERT_TRUE(pre);
    EXPECT_EQ(pre->status, 204);
    EXPECT_EQ(pre->get_header_value("Access-Control-Allow-Origin"), "http://localhost:5173");
    auto get = cli.Get("/v1/models", httplib::Headers{{"Origin", "http://localhost:5173"}});
    ASSERT_TRUE(get);
    EXPECT_EQ(get->status, 200);
    EXPECT_EQ(get->get_header_value("Access-Control-Allow-Origin"), "http://localhost:5173");
}

TEST(ApiServerTest, ForeignHostHeaderRejected) {
    Harness h;
    auto res = h.client().Get("/v1/models", httplib::Headers{{"Host", "attacker.example:8200"}});
    ASSERT_TRUE(res);
    EXPECT_EQ(res->status, 403);
    EXPECT_EQ(json::parse(res->body)["error"]["code"], "host_not_allowed");
}

TEST(ApiServerTest, PostRequiresJsonContentType) {
    Harness h;
    auto res = h.client().Post("/v1/chat/completions", chatBody(userOnly("hi")), "text/plain");
    ASSERT_TRUE(res);
    EXPECT_EQ(res->status, 415);
    EXPECT_EQ(h.mock.requestCount(), 0);
}

TEST(ApiServerTest, ToolRouteDisabledByDefault) {
    Harness h;
    auto res = h.client().Post("/v1/tools/echo", R"({"message":"x"})", "application/json");
    ASSERT_TRUE(res);
    EXPECT_EQ(res->status, 404);
    EXPECT_EQ(h.agent->echoCalls.load(), 0);

    auto list = h.client().Get("/v1/tools");
    ASSERT_TRUE(list);
    EXPECT_EQ(list->status, 200);
    bool found = false;
    const json listed = json::parse(list->body);
    for (const auto& t : listed["tools"]) found |= t["name"] == "echo";
    EXPECT_TRUE(found) << list->body;
}

TEST(ApiServerTest, ToolRouteWhenOptedIn) {
    ServerOptions o;
    o.exposeToolRoutes = true;
    Harness h(o);
    auto res = h.client().Post("/v1/tools/echo", R"({"message":"x"})", "application/json");
    ASSERT_TRUE(res);
    EXPECT_EQ(res->status, 200);
    EXPECT_EQ(json::parse(res->body)["result"]["echoed"], "x");
    EXPECT_EQ(h.agent->echoCalls.load(), 1);
}

TEST(ApiServerTest, ToolRouteMasksSecretsInNestedOutputAndInErrors) {
    ServerOptions o;
    o.exposeToolRoutes = true;
    Harness h(o);
    auto res = h.client().Post("/v1/tools/nested", "{}", "application/json");
    ASSERT_TRUE(res);
    EXPECT_EQ(res->status, 200);
    EXPECT_EQ(res->body.find(kFakeToken.substr(4)), std::string::npos) << res->body;
    const json body = json::parse(res->body);
    EXPECT_NE(body["result"]["outer"]["rows"][0]["note"].get<std::string>().find("[redacted]"), std::string::npos)
        << res->body;
    EXPECT_NE(body["result"]["error"].get<std::string>().find("[redacted]"), std::string::npos) << res->body;

    // The registry turns the throw into an error result; its text is masked like any other.
    auto failed = h.client().Post("/v1/tools/throws", "{}", "application/json");
    ASSERT_TRUE(failed);
    EXPECT_EQ(failed->status, 200);
    EXPECT_EQ(failed->body.find(kFakeToken.substr(4)), std::string::npos) << failed->body;
    EXPECT_NE(failed->body.find("[redacted]"), std::string::npos) << failed->body;
}

TEST(ApiServerTest, ToolRouteMasksAnEscapedErrorAsCommandOutput) {
    ASSERT_NE(redactCredentials(kEnvLine).find(kEnvValue), std::string::npos)
        << "the looser mask keeps it, so this test tells the two apart";
    ServerOptions o;
    o.exposeToolRoutes = true;
    Harness h(o);
    auto res = h.client().Post("/v1/tools/quotes_env", "{}", "application/json");
    ASSERT_TRUE(res);
    EXPECT_EQ(res->status, 500);
    EXPECT_EQ(res->body.find(kEnvValue), std::string::npos) << res->body;
    EXPECT_NE(json::parse(res->body)["error"]["message"].get<std::string>().find("Tool execution error"),
              std::string::npos)
        << res->body;
}

TEST(ApiServerTest, OutputIsWithheldWhenMaskingThrows) {
    const auto throwing = [](json) -> json { throw std::runtime_error("mask failed"); };
    EXPECT_FALSE(detail::maskedOrWithheld(throwing, json{{"key", kFakeToken}}).has_value())
        << "nothing comes back, so nothing unmasked can be sent";
    const auto masked = detail::maskedOrWithheld([](json v) { return redactToolOutput(std::move(v)); },
                                                 json{{"note", "key=" + kFakeToken}});
    ASSERT_TRUE(masked.has_value());
    EXPECT_EQ(masked->dump().find(kFakeToken.substr(4)), std::string::npos) << masked->dump();
}

TEST(ApiServerTest, NonLoopbackWithoutKeyRefused) {
    bench::MockLlmServer mock;
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.silentMode = true;
    ServedAgent agent(cfg);
    ServerOptions o;
    o.host = "0.0.0.0";
    o.port = 0;
    ApiServer server(agent, o);
    EXPECT_THROW(server.run(), std::runtime_error);
}

// ---- Concurrency ----

TEST(ApiServerTest, ConcurrentCompletionGets409) {
    Harness h;
    std::promise<void> release;
    h.mock.holdNextResponse(release.get_future().share());

    auto first = std::async(std::launch::async, [&] {
        return h.client().Post("/v1/chat/completions", chatBody(userOnly("one")),
                               "application/json");
    });
    ASSERT_TRUE(testsupport::waitUntil([&] { return h.mock.requestCount() >= 1; }, "the model to be asked"));

    auto second = h.client().Post("/v1/chat/completions", chatBody(userOnly("two")),
                                  "application/json");
    ASSERT_TRUE(second);
    EXPECT_EQ(second->status, 409);
    EXPECT_EQ(json::parse(second->body)["error"]["code"], "agent_busy");

    auto streamed = h.client().Post("/v1/chat/completions", chatBody(userOnly("three"), true),
                                    "application/json");
    ASSERT_TRUE(streamed);
    EXPECT_EQ(streamed->status, 409);

    release.set_value();
    auto r1 = first.get();
    ASSERT_TRUE(r1);
    EXPECT_EQ(r1->status, 200);
}

TEST(ApiServerTest, AgentBusyOutsideServerMapsTo409) {
    // The agent is already running a query the server did not start: the
    // server must recognise processQuery's re-entrancy error, not 500.
    Harness h;
    std::promise<void> release;
    h.mock.holdNextResponse(release.get_future().share());
    auto direct = std::async(std::launch::async, [&] { return h.agent->processQuery("direct"); });
    ASSERT_TRUE(testsupport::waitUntil([&] { return h.mock.requestCount() >= 1; }, "the model to be asked"));

    auto res = h.client().Post("/v1/chat/completions", chatBody(userOnly("hi")),
                               "application/json");
    ASSERT_TRUE(res);
    EXPECT_EQ(res->status, 409);
    EXPECT_EQ(json::parse(res->body)["error"]["code"], "agent_busy");

    release.set_value();
    direct.get();
}

// ---- Completions ----

TEST(ApiServerTest, NonStreamingIsValidOpenAiWithUsage) {
    Harness h;
    h.mock.pushResponse(kAnswerWithUsage);
    auto res = h.client().Post("/v1/chat/completions", chatBody(userOnly("hi")),
                               "application/json");
    ASSERT_TRUE(res);
    ASSERT_EQ(res->status, 200) << res->body;
    json j = json::parse(res->body);
    EXPECT_EQ(j["object"], "chat.completion");
    EXPECT_TRUE(j["id"].is_string());
    EXPECT_TRUE(j["created"].is_number_integer());
    EXPECT_EQ(j["model"], "mock-model");
    ASSERT_EQ(j["choices"].size(), 1u);
    EXPECT_EQ(j["choices"][0]["message"]["role"], "assistant");
    EXPECT_EQ(j["choices"][0]["message"]["content"], "done");
    EXPECT_EQ(j["choices"][0]["finish_reason"], "stop");
    EXPECT_EQ(j["usage"]["prompt_tokens"], 11);
    EXPECT_EQ(j["usage"]["completion_tokens"], 7);
    EXPECT_EQ(j["usage"]["total_tokens"], 18);
}

TEST(ApiServerTest, MultiTurnHistoryReachesTheLlm) {
    Harness h;
    json messages = json::array({
        {{"role", "system"}, {"content", "CLIENT-SYSTEM-PROMPT"}},
        {{"role", "user"}, {"content", "my name is Ada"}},
        {{"role", "assistant"}, {"content", "Nice to meet you, Ada."}},
        {{"role", "user"}, {"content", json::array({{{"type", "text"}, {"text", "what is my name?"}}})}},
    });
    auto res = h.client().Post("/v1/chat/completions", chatBody(messages), "application/json");
    ASSERT_TRUE(res);
    ASSERT_EQ(res->status, 200) << res->body;

    auto bodies = h.mock.receivedBodies();
    ASSERT_FALSE(bodies.empty());
    json sent = json::parse(bodies.front())["messages"];
    std::vector<std::pair<std::string, std::string>> turns;
    for (const auto& m : sent) {
        std::string content = m["content"].is_string() ? m["content"].get<std::string>() : m["content"].dump();
        EXPECT_EQ(content.find("CLIENT-SYSTEM-PROMPT"), std::string::npos);
        if (m["role"] != "system") turns.emplace_back(m["role"].get<std::string>(), content);
    }
    ASSERT_EQ(turns.size(), 3u);
    EXPECT_EQ(turns[0], std::make_pair(std::string("user"), std::string("my name is Ada")));
    EXPECT_EQ(turns[1], std::make_pair(std::string("assistant"), std::string("Nice to meet you, Ada.")));
    EXPECT_EQ(turns[2].first, "user");
    EXPECT_NE(turns[2].second.find("what is my name?"), std::string::npos);

    // A second, independent request does not inherit the first one's turns.
    auto res2 = h.client().Post("/v1/chat/completions", chatBody(userOnly("fresh")),
                                "application/json");
    ASSERT_TRUE(res2);
    json sent2 = json::parse(h.mock.receivedBodies().back())["messages"];
    for (const auto& m : sent2) EXPECT_EQ(m.dump().find("Ada"), std::string::npos);
}

TEST(ApiServerTest, ImagePartBecomesImageContent) {
    Harness h;
    // A whole 1x1 PNG: the server decodes an image to shrink it, so a bare header is refused.
    const std::string png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==";
    json messages = json::array({{{"role", "user"},
                                  {"content", json::array({
                                      {{"type", "text"}, {"text", "describe"}},
                                      {{"type", "image_url"},
                                       {"image_url", {{"url", "data:image/png;base64," + png}}}},
                                  })}}});
    auto res = h.client().Post("/v1/chat/completions", chatBody(messages), "application/json");
    ASSERT_TRUE(res);
    ASSERT_EQ(res->status, 200) << res->body;
    EXPECT_NE(h.mock.receivedBodies().front().find("data:image/png;base64,"), std::string::npos);
}

TEST(ApiServerTest, AnImageIsRefusedWithTheNoticeWhenImagesAreOff) {
    ServerOptions o;
    o.imagesOffNotice = "Image reading is turned off. Turn it on under Features.";
    Harness h(o);
    const std::string png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAAA=";
    json messages = json::array({{{"role", "user"},
                                  {"content", json::array({
                                      {{"type", "text"}, {"text", "describe"}},
                                      {{"type", "image_url"},
                                       {"image_url", {{"url", "data:image/png;base64," + png}}}},
                                  })}}});
    auto res = h.client().Post("/v1/chat/completions", chatBody(messages), "application/json");
    ASSERT_TRUE(res);
    EXPECT_EQ(res->status, 400) << res->body;
    EXPECT_EQ(json::parse(res->body)["error"]["message"], "Image reading is turned off. Turn it on under Features.");
    EXPECT_EQ(h.mock.requestCount(), 0) << "the image never reaches the model";

    // Text alone still runs.
    auto text = h.client().Post("/v1/chat/completions", chatBody(userOnly("hi")), "application/json");
    ASSERT_TRUE(text);
    EXPECT_EQ(text->status, 200) << text->body;
}

TEST(ApiServerTest, ToolRouteAnswersASwitchedOffToolWithItsNotice) {
    ServerOptions o;
    o.exposeToolRoutes = true;
    Harness h(o);
    h.agent->toolRegistry().setOffNotice("look", "Looking is turned off. Turn it on under Features.");
    auto res = h.client().Post("/v1/tools/look", "{}", "application/json");
    ASSERT_TRUE(res);
    EXPECT_EQ(res->status, 403) << res->body;
    EXPECT_EQ(json::parse(res->body)["error"]["message"], "Looking is turned off. Turn it on under Features.");
}

TEST(ApiServerTest, BadRequestsFailLoudly) {
    Harness h;
    auto cli = h.client();
    auto post = [&](const json& messages, json extra = json::object()) {
        auto r = cli.Post("/v1/chat/completions", chatBody(messages, false, extra),
                          "application/json");
        return r ? r->status : -1;
    };
    EXPECT_EQ(post(json::array()), 400);
    EXPECT_EQ(post(json::array({{{"role", "assistant"}, {"content", "x"}}})), 400);
    EXPECT_EQ(post(json::array({{{"role", "tool"}, {"content", "x"}}})), 400);
    EXPECT_EQ(post(json::array({{{"role", "user"},
                                 {"content", json::array({{{"type", "image_url"},
                                                           {"image_url", {{"url", "http://x/a.png"}}}}})}}})),
              400);
    EXPECT_EQ(post(userOnly("hi"), {{"tools", json::array({{{"type", "function"}}})}}), 400);
    EXPECT_EQ(h.mock.requestCount(), 0);
}

TEST(ApiServerTest, WronglyTypedFieldsAre400WithAJsonError) {
    Harness h;
    auto cli = h.client();
    auto expect400 = [&](const json& messages, json extra = json::object()) {
        auto r = cli.Post("/v1/chat/completions", chatBody(messages, false, extra),
                          "application/json");
        ASSERT_TRUE(r);
        EXPECT_EQ(r->status, 400) << r->body;
        json body = json::parse(r->body, nullptr, false);
        ASSERT_TRUE(body.is_object()) << r->body;
        EXPECT_EQ(body["error"].value("type", ""), "invalid_request_error");
        EXPECT_FALSE(body["error"].value("message", "").empty());
    };
    expect400(userOnly("hi"), {{"stream", "yes"}});
    expect400(json::array({{{"role", "user"},
                            {"content", json::array({{{"type", "text"}, {"text", 5}}})}}}));
    expect400(json::array({{{"role", "user"}, {"content", json::array({{{"type", 7}}})}}}));
    EXPECT_EQ(h.mock.requestCount(), 0);
}

TEST(ApiServerTest, RejectSystemMessagesOption) {
    ServerOptions o;
    o.rejectSystemMessages = true;
    Harness h(o);
    json messages = json::array({{{"role", "system"}, {"content", "x"}},
                                 {{"role", "user"}, {"content", "hi"}}});
    auto res = h.client().Post("/v1/chat/completions", chatBody(messages), "application/json");
    ASSERT_TRUE(res);
    EXPECT_EQ(res->status, 400);
}

TEST(ApiServerTest, ModelsListsAdvertisedName) {
    ServerOptions o;
    o.modelName = "gaia";
    Harness h(o);
    auto res = h.client().Get("/v1/models");
    ASSERT_TRUE(res);
    json j = json::parse(res->body);
    EXPECT_EQ(j["object"], "list");
    ASSERT_EQ(j["data"].size(), 1u);
    EXPECT_EQ(j["data"][0]["id"], "gaia");
    EXPECT_EQ(j["data"][0]["object"], "model");
}

// ---- Streaming ----

TEST(ApiServerTest, StreamingForwardsLiveTokens) {
    Harness h({}, /*streaming=*/true);
    h.mock.enableSseStreaming(true);  // mock streams "Hello" + " world"
    auto res = h.client().Post("/v1/chat/completions", chatBody(userOnly("hi"), true),
                               "application/json");
    ASSERT_TRUE(res);
    ASSERT_EQ(res->status, 200) << res->body;
    EXPECT_NE(res->get_header_value("Content-Type").find("text/event-stream"), std::string::npos);

    bool done = false;
    auto chunks = parseSse(res->body, done);
    EXPECT_TRUE(done);
    ASSERT_GE(chunks.size(), 3u);
    EXPECT_EQ(chunks.front()["choices"][0]["delta"]["role"], "assistant");
    EXPECT_EQ(checkChunks(chunks), "Hello world");

    // Tokens arrive as separate deltas, not one blob after the fact.
    int contentChunks = 0;
    for (const auto& c : chunks) {
        if (!c["choices"].empty() && c["choices"][0]["delta"].contains("content") &&
            !c["choices"][0]["delta"]["content"].get<std::string>().empty())
            ++contentChunks;
    }
    EXPECT_GE(contentChunks, 2);
    EXPECT_EQ(chunks.back()["choices"][0]["finish_reason"], "stop");
}

std::string sseStream(const std::vector<std::string>& pieces) {
    std::string out;
    for (size_t i = 0; i < pieces.size(); ++i) {
        const json finish = i + 1 == pieces.size() ? json("stop") : json(nullptr);
        out += "data: " +
               json{{"choices", json::array({{{"index", 0}, {"delta", {{"content", pieces[i]}}}, {"finish_reason", finish}}})}}
                   .dump() +
               "\n\n";
    }
    return out + "data: [DONE]\n\n";
}

TEST(ApiServerTest, AStreamedAnswerHoldingALineOfJsonIsSentOnce) {
    Harness h({}, /*streaming=*/true);
    h.mock.enableSseStreaming(true);
    const std::string whole = "Put this in settings:\n{\"port\": 8080}\nthen restart.";
    h.mock.pushSseStream(sseStream({"Put this in ", "settings:\n", "{\"port\": 8080}\n", "then restart."}));
    auto res = h.client().Post("/v1/chat/completions", chatBody(userOnly("hi"), true), "application/json");
    ASSERT_TRUE(res);
    ASSERT_EQ(res->status, 200) << res->body;
    bool done = false;
    auto chunks = parseSse(res->body, done);
    EXPECT_TRUE(done);
    EXPECT_EQ(checkChunks(chunks), whole);
}

TEST(ApiServerTest, AnAnswerTheCheckSendsBackNeverReachesAStreamingClient) {
    Harness h({}, /*streaming=*/true);
    h.mock.enableSseStreaming(true);
    h.agent->reviews = true;
    h.agent->sendBackNote = "REVIEW-NOTE it says report.md was saved, but there is no such file";
    h.mock.pushSseStream(sseStream({"DRAFT ", "that was ", "sent back"}));
    h.mock.pushSseStream(sseStream({"The checked ", "answer"}));
    auto res = h.client().Post("/v1/chat/completions", chatBody(userOnly("hi"), true), "application/json");
    ASSERT_TRUE(res);
    ASSERT_EQ(res->status, 200) << res->body;
    bool done = false;
    auto chunks = parseSse(res->body, done);
    EXPECT_TRUE(done);
    EXPECT_EQ(checkChunks(chunks), "The checked answer");
    EXPECT_EQ(res->body.find("DRAFT"), std::string::npos) << res->body;
    EXPECT_EQ(res->body.find("REVIEW-NOTE"), std::string::npos) << "the review note is the model's: " << res->body;
    bool sawCheck = false;
    for (const auto& c : chunks) sawCheck |= c.contains("gaia") && c["gaia"]["type"] == "answer_check";
    EXPECT_TRUE(sawCheck) << res->body;
}

TEST(ApiServerTest, AHeldAnswerTheCheckAcceptsIsSentOnceWhole) {
    Harness h({}, /*streaming=*/true);
    h.mock.enableSseStreaming(true);
    h.agent->reviews = true;
    // Pieces that repeat each other, so a held copy sent beside the result would show.
    h.mock.pushSseStream(sseStream({"42", " and ", "42"}));
    auto res = h.client().Post("/v1/chat/completions", chatBody(userOnly("hi"), true), "application/json");
    ASSERT_TRUE(res);
    ASSERT_EQ(res->status, 200) << res->body;
    bool done = false;
    auto chunks = parseSse(res->body, done);
    EXPECT_TRUE(done);
    EXPECT_EQ(checkChunks(chunks), "42 and 42");
    for (const auto& c : chunks) EXPECT_FALSE(c.contains("gaia") && c["gaia"]["type"] == "answer_check");
}

TEST(ApiServerTest, StreamingWithoutAgentStreamingSendsAnswerAndUsage) {
    Harness h;
    h.mock.pushResponse(kAnswerWithUsage);
    auto res = h.client().Post(
        "/v1/chat/completions",
        chatBody(userOnly("hi"), true, {{"stream_options", {{"include_usage", true}}}}),
        "application/json");
    ASSERT_TRUE(res);
    ASSERT_EQ(res->status, 200) << res->body;
    bool done = false;
    auto chunks = parseSse(res->body, done);
    EXPECT_TRUE(done);
    // A planning-JSON reply is never leaked as content; only the answer is.
    EXPECT_EQ(checkChunks(chunks), "done");
    const json& last = chunks.back();
    EXPECT_TRUE(last["choices"].empty());
    EXPECT_EQ(last["usage"]["total_tokens"], 18);

    bool sawStep = false;
    for (const auto& c : chunks) sawStep |= c.contains("gaia") && c["gaia"]["type"] == "step";
    EXPECT_TRUE(sawStep);
}

TEST(ApiServerTest, StreamingReportsToolActivity) {
    Harness h;
    h.mock.pushResponse(bench::kToolCall);  // calls echo
    h.mock.pushResponse(kAnswerWithUsage);
    auto res = h.client().Post("/v1/chat/completions", chatBody(userOnly("echo it"), true),
                               "application/json");
    ASSERT_TRUE(res);
    ASSERT_EQ(res->status, 200);
    bool done = false;
    auto chunks = parseSse(res->body, done);
    EXPECT_TRUE(done);
    EXPECT_EQ(checkChunks(chunks), "done");
    bool start = false, end = false;
    for (const auto& c : chunks) {
        if (!c.contains("gaia")) continue;
        start |= c["gaia"]["type"] == "tool_start" && c["gaia"]["tool"] == "echo";
        end |= c["gaia"]["type"] == "tool_end" && c["gaia"]["tool"] == "echo";
    }
    EXPECT_TRUE(start);
    EXPECT_TRUE(end);
    EXPECT_EQ(h.agent->echoCalls.load(), 1);
}

TEST(ApiServerTest, ClientDisconnectCancelsTheRun) {
    Harness h;
    std::promise<void> release;
    h.mock.holdNextResponse(release.get_future().share());

    auto cli = h.client();
    httplib::Request req;
    req.method = "POST";
    req.path = "/v1/chat/completions";
    req.body = chatBody(userOnly("long task"), true);
    req.set_header("Content-Type", "application/json");
    req.content_receiver = [](const char*, size_t, uint64_t, uint64_t) {
        return false;  // hang up after the first bytes
    };
    auto aborted = std::async(std::launch::async, [&] { return cli.send(req); });

    // The model is still held, so only a cancel can end the run and free the server's slot.
    EXPECT_TRUE(testsupport::waitUntil(
        [&] {
            auto r = h.client().Get("/health");
            return r && !json::parse(r->body)["busy"].get<bool>();
        },
        "the cancelled run to end while the model was still held"));
    EXPECT_FALSE(h.agent->isCancelled()) << "the stop was the run's and ended with it";
    release.set_value();
    aborted.get();
}

TEST(ApiServerTest, StopEndsRun) {
    auto h = std::make_unique<Harness>();
    EXPECT_TRUE(h->server->isRunning());
    std::thread([&] { h->server->stop(); }).join();
    EXPECT_TRUE(testsupport::waitUntil([&] { return !h->server->isRunning(); }, "the server to stop"));
    EXPECT_TRUE(h->runError.empty()) << h->runError;
}

TEST(ApiServerTest, SessionListNamesTheProblemOfAnUnreadableSessionFile) {
    namespace fs = std::filesystem;
    const fs::path dir = fs::temp_directory_path() / testsupport::perProcess("gaia_api_test_unreadable_sessions");
    fs::remove_all(dir);
    auto store = std::make_shared<SessionStore>(dir.string());
    Message hello;
    hello.role = MessageRole::USER;
    hello.content = "hello there";
    store->save("good-one", {hello});
    { std::ofstream(dir / "bad-one.json") << "{ not json"; }
    {
        Harness h;
        h.server->setSessionStore(store);
        auto res = h.client().Get("/sessions");
        ASSERT_TRUE(res);
        ASSERT_EQ(res->status, 200) << res->body;
        const json list = json::parse(res->body);
        ASSERT_EQ(list.size(), 2u) << res->body;
        for (const auto& item : list) {
            if (item["id"] == "bad-one") {
                EXPECT_FALSE(item.value("problem", "").empty()) << item.dump();
                EXPECT_EQ(item["message_count"], 0);
            } else {
                EXPECT_EQ(item["id"], "good-one");
                EXPECT_FALSE(item.contains("problem")) << item.dump();
            }
        }
    }
    fs::remove_all(dir);
}

TEST(ApiServerTest, HostThatOnlyStartsWith127IsRejected) {
    Harness h;
    auto res = h.client().Get("/v1/models", httplib::Headers{{"Host", "127.attacker.example:8200"}});
    ASSERT_TRUE(res);
    EXPECT_EQ(res->status, 403) << "DNS-rebinding names must not pass as loopback";
    auto ok = h.client().Get("/v1/models", httplib::Headers{{"Host", "127.0.0.1:8200"}});
    ASSERT_TRUE(ok);
    EXPECT_EQ(ok->status, 200);
}

TEST(ApiServerTest, FailedRunIsAnErrorNotACompletion) {
    Harness h;
    for (int i = 0; i < 4; ++i) h.mock.pushResponse(R"({"error":{"message":"bad model"}})", 400);
    auto res = h.client().Post("/v1/chat/completions", chatBody(userOnly("hi")),
                               "application/json");
    ASSERT_TRUE(res);
    EXPECT_EQ(res->status, 500) << res->body;
    json j = json::parse(res->body);
    EXPECT_EQ(j["error"]["code"], "error");
    EXPECT_EQ(j["gaia"]["status"], "error");

    for (int i = 0; i < 4; ++i) h.mock.pushResponse(R"({"error":{"message":"bad model"}})", 400);
    auto st = h.client().Post("/v1/chat/completions", chatBody(userOnly("hi"), true),
                              "application/json");
    ASSERT_TRUE(st);
    EXPECT_NE(st->body.find("\"agent_error\""), std::string::npos) << st->body;
    EXPECT_EQ(st->body.find("\"finish_reason\":\"stop\""), std::string::npos)
        << "a failed stream must not end like a completed one";
}

TEST(ApiServerTest, InvalidUtf8ToolOutputDoesNotAbortTheRun) {
    Harness h;
    h.mock.pushResponse(R"({"choices":[{"message":{"content":"{\"tool\":\"binary\",\"tool_args\":{}}"}}]})");
    h.mock.pushResponse(kAnswerWithUsage);
    auto res = h.client().Post("/v1/chat/completions", chatBody(userOnly("hi"), true),
                               "application/json");
    ASSERT_TRUE(res);
    ASSERT_EQ(res->status, 200) << res->body;
    bool done = false;
    auto chunks = parseSse(res->body, done);
    EXPECT_TRUE(done);
    EXPECT_EQ(checkChunks(chunks), "done");
}

// ---- Request limits ----

namespace {

// A body of `total` bytes sent with Transfer-Encoding: chunked, so it declares no length.
httplib::Result postChunked(httplib::Client& cli, const std::string& path, size_t total,
                            const httplib::Headers& headers = {}) {
    const std::string piece(64 * 1024, ' ');
    return cli.Post(
        path, headers,
        [&piece, total](size_t offset, httplib::DataSink& sink) {
            if (offset >= total) {
                sink.done();
                return true;
            }
            const size_t n = std::min(piece.size(), total - offset);
            return sink.write(piece.data(), n);
        },
        "application/json");
}

bool serverBusy(const Harness& h) {
    auto r = h.client().Get("/health");
    return !r || json::parse(r->body).value("busy", true);
}

const std::string kEchoThenAnswer =
    R"({"choices":[{"message":{"content":"{\"thought\":\"t\",\"goal\":\"g\",\"tool\":\"echo\",\"tool_args\":{\"message\":\"m\"}}"}}]})";

} // namespace

TEST(ApiServerTest, ABodySentInChunksPastTheSizeLimitIsNotReadWhole) {
    ServerOptions opts;
    opts.apiKey = "the-clients-key";
    opts.maxRequestBytes = 64 * 1024;
    Harness h(opts);
    auto cli = h.client();
    const auto r = postChunked(cli, "/v1/chat/completions", 16 * opts.maxRequestBytes);
    // Refused for its size, or the connection dropped; never the 401 a request read whole gets.
    if (r) EXPECT_EQ(r->status, 413) << r->body.substr(0, 300);
    EXPECT_FALSE(serverBusy(h));
}

TEST(ApiServerTest, ABodyThatDeclaresALengthPastTheSizeLimitIsRefused) {
    ServerOptions opts;
    opts.apiKey = "the-clients-key";
    opts.maxRequestBytes = 64 * 1024;
    Harness h(opts);
    const auto r =
        h.client().Post("/v1/chat/completions", std::string(16 * opts.maxRequestBytes, ' '), "application/json");
    if (r) EXPECT_EQ(r->status, 413) << r->body.substr(0, 300);
    EXPECT_FALSE(serverBusy(h));
}

TEST(ApiServerTest, ARequestWithMegabytesOfHeadersIsNotReadWhole) {
    ServerOptions opts;
    opts.apiKey = "the-clients-key";
    Harness h(opts);
    httplib::Headers headers;
    // 4 MB of header lines, each under the per-line limit.
    for (int i = 0; i < 1000; ++i) headers.emplace("X-Pad-" + std::to_string(i), std::string(4000, 'a'));
    const auto r = h.client().Get("/v1/models", headers);
    if (r) {
        EXPECT_TRUE(r->status == 431 || r->status == 400 || r->status == 413)
            << "the server kept 4 MB of headers and answered " << r->status;
    }
}

TEST(ApiServerTest, ARequestWithAFewHeadersIsServed) {
    Harness h;
    httplib::Headers headers;
    for (int i = 0; i < 20; ++i) headers.emplace("X-Pad-" + std::to_string(i), std::string(100, 'a'));
    const auto r = h.client().Get("/v1/models", headers);
    ASSERT_TRUE(r);
    EXPECT_EQ(r->status, 200);
}

TEST(ApiServerTest, StalledConnectionsWithoutTheKeyDoNotHoldUpOtherCallers) {
    using Clock = std::chrono::steady_clock;
    ServerOptions opts;
    opts.apiKey = "the-clients-key";
    Harness h(opts);
    // Several times the server's resting workers, and under the most it grows to.
    const unsigned stalled = 96;
    std::vector<std::thread> senders;
    std::atomic<bool> release{false};
    std::atomic<unsigned> sentHead{0};
    for (unsigned i = 0; i < stalled; ++i) {
        // A request whose body never arrives.
        senders.emplace_back([&h, &release, &sentHead] {
            httplib::Client c("127.0.0.1", h.server->port());
            c.set_write_timeout(30);
            c.Post(
                "/v1/chat/completions", 1024,
                [&release, &sentHead](size_t, size_t, httplib::DataSink&) {
                    ++sentHead;
                    while (!release.load()) std::this_thread::sleep_for(std::chrono::milliseconds(20));
                    return false;
                },
                "application/json");
        });
        std::this_thread::sleep_for(std::chrono::milliseconds(3));
    }
    // Every sender is connected and has sent its head before the keyed caller asks.
    EXPECT_TRUE(testsupport::waitUntil([&] { return sentHead.load() == stalled; }, "every stalled connection to open"))
        << sentHead.load() << " of " << stalled;
    const auto start = Clock::now();
    const auto r = h.client().Get("/v1/models", httplib::Headers{{"Authorization", "Bearer the-clients-key"}});
    const auto took = std::chrono::duration_cast<std::chrono::milliseconds>(Clock::now() - start).count();
    release = true;
    for (auto& t : senders) t.join();
    ASSERT_TRUE(r);
    EXPECT_EQ(r->status, 200);
    EXPECT_LT(took, 2500) << "the key's holder waited " << took << " ms behind " << stalled
                          << " connections that sent no key and no body";
}

TEST(ApiServerTest, ANonStreamingTurnStopsWhenItsClientLeaves) {
    Harness h;
    // The model takes 1.5 s, then asks for a tool; the client gives up after 300 ms.
    h.mock.pushDelayedResponse(kEchoThenAnswer, 200, 1500);
    h.mock.pushResponse(kAnswerWithUsage);
    {
        httplib::Client cli("127.0.0.1", h.server->port());
        cli.set_read_timeout(0, 300 * 1000);
        const auto r = cli.Post("/v1/chat/completions", chatBody(userOnly("hi")), "application/json");
        ASSERT_FALSE(r) << "the client was meant to give up before the answer";
    }
    ASSERT_TRUE(testsupport::waitUntil([&] { return !serverBusy(h); }, "the turn to end"));
    EXPECT_EQ(h.agent->echoCalls.load(), 0) << "a tool ran for a client that had left";
}

TEST(ApiServerTest, ANonStreamingTurnRunsItsToolForAClientThatStays) {
    Harness h;
    h.mock.pushResponse(kEchoThenAnswer);
    h.mock.pushResponse(kAnswerWithUsage);
    const auto r = h.client().Post("/v1/chat/completions", chatBody(userOnly("hi")), "application/json");
    ASSERT_TRUE(r);
    EXPECT_EQ(r->status, 200) << r->body.substr(0, 300);
    EXPECT_EQ(h.agent->echoCalls.load(), 1);
}

// ---- Request limits: boundaries, slow senders, malformed input ----

namespace {

using RawClock = std::chrono::steady_clock;

struct RawReply {
    std::string data;
    bool closed = false;  // the server closed the connection
    long long ms = 0;
};

/// A bare TCP connection to the server, for requests an HTTP client would not send.
class RawConn {
public:
    explicit RawConn(int port) {
        sock_ = ::socket(AF_INET, SOCK_STREAM, 0);
        sockaddr_in addr{};
        addr.sin_family = AF_INET;
        addr.sin_port = htons(static_cast<unsigned short>(port));
        addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        if (sock_ == INVALID_SOCKET || ::connect(sock_, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) != 0) {
            throw std::runtime_error("could not connect to the server under test");
        }
    }
    ~RawConn() {
#ifdef _WIN32
        ::closesocket(sock_);
#else
        ::close(sock_);
#endif
    }
    RawConn(const RawConn&) = delete;
    RawConn& operator=(const RawConn&) = delete;

    /// False once the server no longer takes bytes.
    bool send(const std::string& bytes) {
#ifdef MSG_NOSIGNAL
        const int flags = MSG_NOSIGNAL;
#else
        const int flags = 0;
#endif
        size_t sent = 0;
        while (sent < bytes.size()) {
            const auto n = ::send(sock_, bytes.data() + sent, static_cast<int>(bytes.size() - sent), flags);
            if (n <= 0) return false;
            sent += static_cast<size_t>(n);
        }
        return true;
    }

    /// Tell the server no more bytes are coming, while still reading its answer.
    void finishSending() {
#ifdef _WIN32
        ::shutdown(sock_, SD_SEND);
#else
        ::shutdown(sock_, SHUT_WR);
#endif
    }

    /// Read until the server closes the connection or `waitMs` passes.
    RawReply readUntilClosed(int waitMs) {
        RawReply reply;
        const auto start = RawClock::now();
        const auto elapsed = [&] {
            return std::chrono::duration_cast<std::chrono::milliseconds>(RawClock::now() - start).count();
        };
        char buf[4096];
        while (elapsed() < waitMs) {
            fd_set readable;
            FD_ZERO(&readable);
            FD_SET(sock_, &readable);
            timeval tv{0, 50 * 1000};
            if (::select(static_cast<int>(sock_) + 1, &readable, nullptr, nullptr, &tv) <= 0) continue;
            const auto n = ::recv(sock_, buf, sizeof(buf), 0);
            if (n <= 0) {
                reply.closed = true;
                break;
            }
            reply.data.append(buf, static_cast<size_t>(n));
        }
        reply.ms = elapsed();
        return reply;
    }

private:
    socket_t sock_ = INVALID_SOCKET;
};

/// One request sent whole, and everything the server answered before closing.
RawReply rawExchange(int port, const std::string& request, int waitMs = 10000) {
    RawConn conn(port);
    conn.send(request);
    conn.finishSending();
    return conn.readUntilClosed(waitMs);
}

/// The status of the final response; 0 when the server sent none.
int rawStatus(const RawReply& reply) {
    size_t at = 0;
    for (;;) {
        if (reply.data.compare(at, 9, "HTTP/1.1 ") != 0 || reply.data.size() < at + 12) return 0;
        const int status = std::atoi(reply.data.substr(at + 9, 3).c_str());
        if (status != 100) return status;
        // "100 Continue" answers an Expect header; the response proper follows it.
        at = reply.data.find("\r\n\r\n", at);
        if (at == std::string::npos) return 0;
        at += 4;
    }
}

/// `body` sent with Transfer-Encoding: chunked.
httplib::Result postInChunks(httplib::Client& cli, const std::string& path, const std::string& body,
                             const httplib::Headers& headers) {
    return cli.Post(
        path, headers,
        [&body](size_t offset, httplib::DataSink& sink) {
            if (offset >= body.size()) {
                sink.done();
                return true;
            }
            return sink.write(body.data() + offset, std::min<size_t>(1000, body.size() - offset));
        },
        "application/json");
}

/// A valid chat request padded with trailing spaces to exactly `size` bytes.
std::string chatBodyOfSize(size_t size) {
    std::string body = chatBody(userOnly("hi"));
    if (body.size() > size) throw std::logic_error("the size asked for is below the smallest chat request");
    body.append(size - body.size(), ' ');
    return body;
}

const httplib::Headers kWithKey = {{"Authorization", "Bearer the-clients-key"}};

ServerOptions keyedOptions(size_t maxRequestBytes = 32u * 1024u * 1024u) {
    ServerOptions opts;
    opts.apiKey = "the-clients-key";
    opts.maxRequestBytes = maxRequestBytes;
    return opts;
}

} // namespace

TEST(ApiServerTest, ABodyAtTheSizeLimitIsServedAndOnePastItIsRefusedHoweverItIsSent) {
    const size_t limit = 4096;
    for (const bool chunked : {false, true}) {
        SCOPED_TRACE(chunked ? "chunked" : "with a declared length");
        Harness h(keyedOptions(limit));
        const auto post = [&](size_t size) {
            auto cli = h.client();
            const std::string body = chatBodyOfSize(size);
            return chunked ? postInChunks(cli, "/v1/chat/completions", body, kWithKey)
                           : cli.Post("/v1/chat/completions", kWithKey, body, "application/json");
        };

        h.mock.pushResponse(kAnswerWithUsage);
        const auto atLimit = post(limit);
        ASSERT_TRUE(atLimit);
        EXPECT_EQ(atLimit->status, 200) << atLimit->body.substr(0, 300);
        EXPECT_EQ(h.mock.requestCount(), 1);

        for (const size_t size : {limit + 1, limit + 1000, 64 * limit}) {
            const auto over = post(size);
            if (!over) continue;  // the server may hang up on a body it stopped reading
            EXPECT_EQ(over->status, 413) << size << " bytes: " << over->body.substr(0, 300);
            const json err = json::parse(over->body, nullptr, false);
            ASSERT_TRUE(err.is_object()) << over->body.substr(0, 300);
            EXPECT_EQ(err["error"]["code"], "request_too_large");
        }
        EXPECT_EQ(h.mock.requestCount(), 1) << "a body past the limit reached the agent";
        EXPECT_FALSE(serverBusy(h));
    }
}

TEST(ApiServerTest, AToolRouteAppliesTheSizeLimitToAChunkedBody) {
    ServerOptions opts = keyedOptions(4096);
    opts.exposeToolRoutes = true;
    Harness h(opts);
    auto cli = h.client();
    const std::string fitting = R"({"message":"m"})";
    const auto ok = postInChunks(cli, "/v1/tools/echo", fitting, kWithKey);
    ASSERT_TRUE(ok);
    EXPECT_EQ(ok->status, 200) << ok->body;
    EXPECT_EQ(h.agent->echoCalls.load(), 1);

    auto second = h.client();
    const auto over = postInChunks(second, "/v1/tools/echo", fitting + std::string(8192, ' '), kWithKey);
    if (over) EXPECT_EQ(over->status, 413) << over->body.substr(0, 300);
    EXPECT_EQ(h.agent->echoCalls.load(), 1) << "a tool ran on a body past the limit";
}

TEST(ApiServerTest, ARequestMayCarryAHundredHeaderLinesAndNoMore) {
    Harness h;
    const auto requestWith = [](int headerLines) {
        std::string req = "GET /v1/models HTTP/1.1\r\nHost: 127.0.0.1\r\n";
        for (int i = 1; i < headerLines; ++i) req += "X-Pad-" + std::to_string(i) + ": a\r\n";
        return req + "\r\n";
    };
    EXPECT_EQ(rawStatus(rawExchange(h.server->port(), requestWith(100))), 200);
    EXPECT_EQ(rawStatus(rawExchange(h.server->port(), requestWith(101))), 400);
    EXPECT_EQ(rawStatus(rawExchange(h.server->port(), requestWith(5000))), 400);
}

TEST(ApiServerTest, AHeaderLineMayBeEightKibibytesAndNoLonger) {
    Harness h;
    // `lineBytes` counts the whole line, its CRLF included.
    const auto requestWith = [](size_t lineBytes) {
        const std::string name = "X-Pad: ";
        return "GET /v1/models HTTP/1.1\r\nHost: 127.0.0.1\r\n" + name +
               std::string(lineBytes - name.size() - 2, 'a') + "\r\n\r\n";
    };
    EXPECT_EQ(rawStatus(rawExchange(h.server->port(), requestWith(8192))), 200);
    EXPECT_EQ(rawStatus(rawExchange(h.server->port(), requestWith(8193))), 400);
    const auto huge = rawExchange(h.server->port(), requestWith(4u * 1024 * 1024));
    EXPECT_NE(rawStatus(huge), 200) << "a 4 MB header line was served";
    EXPECT_TRUE(huge.closed);
}

TEST(ApiServerTest, ARequestHeadSentAByteAtATimeIsDroppedAfterTheReadTimeout) {
    Harness h(keyedOptions());
    RawConn conn(h.server->port());
    const std::string head = "GET /v1/models HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Slow: " + std::string(200, 'a');
    std::atomic<bool> stop{false};
    std::thread sender([&] {
        for (size_t i = 0; i < head.size() && !stop.load(); ++i) {
            if (!conn.send(head.substr(i, 1))) break;
            std::this_thread::sleep_for(std::chrono::milliseconds(200));
        }
    });
    // Every byte arrives well inside the timeout; the head as a whole does not.
    const auto reply = conn.readUntilClosed(15000);
    stop = true;
    sender.join();
    EXPECT_TRUE(reply.closed) << "the server was still reading the head after " << reply.ms << " ms";
    EXPECT_LT(reply.ms, 9000);
    EXPECT_NE(rawStatus(reply), 200);
}

TEST(ApiServerTest, ABodySentSlowlyWithoutTheKeyIsRefusedAndDropped) {
    Harness h(keyedOptions());
    const std::vector<std::string> heads = {
        "POST /v1/chat/completions HTTP/1.1\r\nContent-Length: 1000000\r\n",
        "POST /v1/chat/completions HTTP/1.1\r\nTransfer-Encoding: chunked\r\n",
        "DELETE /sessions/abc HTTP/1.1\r\nContent-Length: 1000000\r\n",
        "GET /v1/models HTTP/1.1\r\nContent-Length: 1000000\r\n",
    };
    std::vector<RawReply> replies(heads.size());
    std::vector<std::thread> callers;
    for (size_t i = 0; i < heads.size(); ++i) {
        callers.emplace_back([&, i] {
            RawConn conn(h.server->port());
            conn.send(heads[i] + "Host: 127.0.0.1\r\nContent-Type: application/json\r\n\r\n");
            const bool chunked = heads[i].find("chunked") != std::string::npos;
            std::atomic<bool> stop{false};
            // A byte of body every 200 ms: each read succeeds, the body never ends.
            std::thread sender([&] {
                while (!stop.load() && conn.send(chunked ? "1\r\n \r\n" : " ")) {
                    std::this_thread::sleep_for(std::chrono::milliseconds(200));
                }
            });
            replies[i] = conn.readUntilClosed(15000);
            stop = true;
            sender.join();
        });
    }
    for (auto& t : callers) t.join();
    for (size_t i = 0; i < heads.size(); ++i) {
        SCOPED_TRACE(heads[i]);
        EXPECT_TRUE(replies[i].closed) << "the server was still reading the body after " << replies[i].ms << " ms";
        EXPECT_LT(replies[i].ms, 9000);
        EXPECT_EQ(rawStatus(replies[i]), 401) << replies[i].data.substr(0, 200);
    }
    EXPECT_EQ(h.mock.requestCount(), 0);
}

TEST(ApiServerTest, ALargeRefusedBodyStillGetsItsStatus) {
    Harness h(keyedOptions());
    const std::string big = chatBody(userOnly(std::string(2u * 1024 * 1024, 'x')));
    for (int i = 0; i < 20; ++i) {
        auto cli = h.client();
        const auto declared = cli.Post("/v1/chat/completions", big, "application/json");
        ASSERT_TRUE(declared) << "connection lost on attempt " << i;
        EXPECT_EQ(declared->status, 401);
        auto chunkedCli = h.client();
        const auto chunked = postInChunks(chunkedCli, "/v1/chat/completions", big, {});
        ASSERT_TRUE(chunked) << "connection lost on chunked attempt " << i;
        EXPECT_EQ(chunked->status, 401);
    }
    EXPECT_EQ(h.mock.requestCount(), 0);
}

TEST(ApiServerTest, MalformedAndOversizedRequestsNeverGetPastTheGate) {
    const size_t limit = 2048;
    ServerOptions opts = keyedOptions(limit);
    opts.exposeToolRoutes = true;
    Harness h(opts);
    std::mt19937 rng(20261203);
    const auto pick = [&rng](size_t n) { return static_cast<size_t>(rng() % n); };
    const std::vector<std::string> methods = {"POST", "POST", "POST", "DELETE", "GET", "PUT", "PATCH", "OPTIONS", "BOGUS"};
    const std::vector<std::string> paths = {"/v1/chat/completions", "/v1/tools/echo", "/sessions/abc", "/v1/models",
                                            "/v1/tools", "/sessions", "/v1/nope"};
    const std::vector<std::string> chunkSizes = {"0", "1", "a", "400", "FFFF", "7FFFFFFF", "FFFFFFFFFFFFFFFF",
                                                 "FFFFFFFFFFFFFFFFFF", "-1", "+5", "zz", "", " 5", "5;ext=" + std::string(300, 'e'),
                                                 "0x10", "1e3"};
    const std::vector<std::string> lengths = {"0", "1", "17", "2048", "2049", "99999999999", "18446744073709551616",
                                              "-1", "+3", "abc", "", "1, 1", "0x10"};

    for (int i = 0; i < 1500; ++i) {
        std::string req = methods[pick(methods.size())] + " " + paths[pick(paths.size())] + " HTTP/1.1\r\n";
        if (pick(20) != 0) req += "Host: 127.0.0.1\r\n";
        if (pick(2) == 0) req += "Content-Type: application/json\r\n";
        if (pick(8) == 0) req += "Authorization: Bearer the-clients-kex\r\n";
        if (pick(8) == 0) req += "Authorization: Basic dGhlLWNsaWVudHMta2V5\r\n";
        if (pick(8) == 0) req += "Expect: 100-continue\r\n";
        if (pick(8) == 0) req += "Origin: http://elsewhere.example\r\n";
        for (size_t n = pick(4) == 0 ? pick(150) : 0; n > 0; --n) req += "X-" + std::to_string(n) + ": v\r\n";
        const size_t framing = pick(4);
        if (framing == 0 || framing == 3) req += "Content-Length: " + lengths[pick(lengths.size())] + "\r\n";
        if (framing == 1 || framing == 3) req += "Transfer-Encoding: chunked\r\n";
        if (framing == 2) req += "Transfer-Encoding: " + std::string(pick(2) == 0 ? "gzip, chunked" : "identity") + "\r\n";
        req += "\r\n";
        if (framing == 1 || framing == 3) {
            for (size_t n = pick(6); n > 0; --n) {
                req += chunkSizes[pick(chunkSizes.size())] + (pick(10) == 0 ? "\n" : "\r\n");
                req += std::string(pick(3 * limit), 'x') + (pick(10) == 0 ? "" : "\r\n");
            }
            if (pick(3) != 0) req += "0\r\n\r\n";
        } else {
            std::string body(pick(3 * limit), ' ');
            for (auto& c : body) {
                if (pick(50) == 0) c = static_cast<char>(rng() & 0xff);
            }
            req += body;
        }

        const auto reply = rawExchange(h.server->port(), req, 4000);
        const int status = rawStatus(reply);
        // No request here carries the key, so none is served: refused, or the connection closed.
        EXPECT_TRUE(status == 0 || (status >= 400 && status < 500) || status == 501)
            << "request " << i << " got " << status << ":\n" << req.substr(0, 400);
        EXPECT_TRUE(reply.closed) << "request " << i << " left its connection open:\n" << req.substr(0, 400);
        if (i % 50 == 49) std::this_thread::sleep_for(std::chrono::milliseconds(20));
    }

    EXPECT_EQ(h.mock.requestCount(), 0);
    EXPECT_EQ(h.agent->echoCalls.load(), 0);
    EXPECT_FALSE(serverBusy(h));
    h.mock.pushResponse(kAnswerWithUsage);
    const auto after = h.client().Post("/v1/chat/completions", kWithKey, chatBody(userOnly("hi")), "application/json");
    ASSERT_TRUE(after);
    EXPECT_EQ(after->status, 200) << after->body.substr(0, 300);
}

TEST(ApiServerTest, MoreStalledConnectionsThanWorkersAreDroppedAndTheServerRecovers) {
    Harness h(keyedOptions());
    std::vector<std::unique_ptr<RawConn>> stalled;
    for (int i = 0; i < 160; ++i) {
        stalled.push_back(std::make_unique<RawConn>(h.server->port()));
        stalled.back()->send("POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                             "Content-Type: application/json\r\nContent-Length: 4096\r\n\r\n");
        std::this_thread::sleep_for(std::chrono::milliseconds(2));
    }
    // Every worker is taken, so this caller waits, but only until the stalled ones time out.
    const auto start = RawClock::now();
    const auto r = h.client().Get("/v1/models", kWithKey);
    const auto took = std::chrono::duration_cast<std::chrono::milliseconds>(RawClock::now() - start).count();
    ASSERT_TRUE(r);
    EXPECT_EQ(r->status, 200);
    EXPECT_LT(took, 12000);
    for (auto& conn : stalled) {
        const auto reply = conn->readUntilClosed(15000);
        EXPECT_TRUE(reply.closed);
        EXPECT_EQ(rawStatus(reply), 401);
    }
    EXPECT_EQ(h.mock.requestCount(), 0);
}

TEST(ApiServerTest, TurnsWhoseClientsLeaveFreeTheServerEveryTime) {
    Harness h;
    for (int i = 0; i < 12; ++i) {
        std::promise<void> release;
        h.mock.holdNextResponse(release.get_future().share(), kEchoThenAnswer);
        {
            RawConn cli(h.server->port());
            const std::string body = chatBody(userOnly("hi"));
            const std::string request =
                "POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                "Content-Type: application/json\r\nContent-Length: " + std::to_string(body.size()) +
                "\r\n\r\n" + body;
            ASSERT_TRUE(cli.send(request));
            ASSERT_TRUE(testsupport::waitUntil([&] { return h.mock.requestCount() >= i + 1; },
                                               "turn " + std::to_string(i) + " to reach the model"));
        }
        // The model is still held, so only the stop the client's leaving asks for can end the turn.
        ASSERT_TRUE(testsupport::waitUntil([&] { return !serverBusy(h); },
                                           "turn " + std::to_string(i) + " to end while the model was still held"));
        EXPECT_FALSE(h.agent->isCancelled()) << "turn " << i << "'s stop outlived it";
        release.set_value();
    }
    EXPECT_EQ(h.agent->echoCalls.load(), 0) << "a tool ran for a client that had left";

    // A stop asked for on behalf of one client does not carry over to the next.
    ASSERT_EQ(h.mock.requestCount(), 12) << "a turn that was stopped asked the model again";
    h.mock.pushResponse(kEchoThenAnswer);
    h.mock.pushResponse(kAnswerWithUsage);
    const auto r = h.client().Post("/v1/chat/completions", chatBody(userOnly("hi")), "application/json");
    ASSERT_TRUE(r);
    EXPECT_EQ(r->status, 200) << r->body.substr(0, 300);
    EXPECT_EQ(h.agent->echoCalls.load(), 1);
}

TEST(ApiServerTest, ARequestSizeLimitOfZeroIsRefusedAtStart) {
    bench::MockLlmServer mock;
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "mock-model";
    cfg.silentMode = true;
    ServedAgent agent(cfg);
    ServerOptions opts;
    opts.port = 0;
    opts.maxRequestBytes = 0;
    ApiServer server(agent, opts);
    try {
        server.run();
        FAIL() << "run() served with no request size limit";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("maxRequestBytes"), std::string::npos) << e.what();
    }
}

namespace {

/// Mock Lemonade + N independent agents + ApiServer on a free port.
struct PoolHarness {
    bench::MockLlmServer mock;
    std::vector<std::unique_ptr<ServedAgent>> agents;
    std::unique_ptr<ApiServer> server;
    std::thread thread;
    std::string runError;

    explicit PoolHarness(size_t workerCount, ServerOptions opts = {}, bool streaming = false) {
        std::vector<Agent*> ptrs;
        ptrs.reserve(workerCount);
        for (size_t i = 0; i < workerCount; ++i) {
            AgentConfig cfg;
            cfg.baseUrl = mock.baseUrl();
            cfg.modelId = "mock-model";
            cfg.maxSteps = 3;
            cfg.silentMode = true;
            cfg.streaming = streaming;
            auto a = std::make_unique<ServedAgent>(cfg);
            ptrs.push_back(a.get());
            agents.push_back(std::move(a));
        }
        opts.port = 0;
        server = std::make_unique<ApiServer>(ptrs, opts);
        thread = std::thread([this] {
            try {
                server->run();
            } catch (const std::exception& e) {
                runError = e.what();
            }
        });
        if (!testsupport::waitUntil([this] { return server->isRunning() || !runError.empty(); }, "the API server to start") ||
            !server->isRunning()) {
            server->stop();
            if (thread.joinable()) thread.join();
            throw std::runtime_error("ApiServer did not start: " + runError);
        }
    }

    ~PoolHarness() {
        server->stop();
        thread.join();
    }

    httplib::Client client() const {
        httplib::Client c("127.0.0.1", server->port());
        c.set_read_timeout(20);
        return c;
    }

    json health() const {
        auto res = client().Get("/health");
        if (!res || res->status != 200) throw std::runtime_error("/health failed");
        return json::parse(res->body);
    }
};

struct PromiseGate {
    std::promise<void> promise;
    bool released = false;
    std::shared_future<void> future() { return promise.get_future().share(); }
    void release() {
        if (!released) {
            released = true;
            promise.set_value();
        }
    }
    ~PromiseGate() { release(); }
};

} // namespace

TEST(ApiServerTest, WorkerPoolRunsCompletionsInParallel) {
    PoolHarness h(2);
    PromiseGate gate;
    const auto fut = gate.future();
    h.mock.holdNextResponse(fut, kAnswerWithUsage);
    h.mock.holdNextResponse(fut, kAnswerWithUsage);

    auto first = std::async(std::launch::async, [&] {
        return h.client().Post("/v1/chat/completions", chatBody(userOnly("one")), "application/json");
    });
    auto second = std::async(std::launch::async, [&] {
        return h.client().Post("/v1/chat/completions", chatBody(userOnly("two")), "application/json");
    });

    ASSERT_TRUE(testsupport::waitUntil([&] { return h.mock.requestCount() >= 2; }, "both workers to hit the model"));
    const json health = h.health();
    EXPECT_EQ(health["workers"], 2);
    EXPECT_EQ(health["busy_workers"], 2);
    EXPECT_EQ(health["queued"], 0);
    EXPECT_TRUE(health["busy"].get<bool>());
    ASSERT_TRUE(health.contains("worker_stats"));
    ASSERT_EQ(health["worker_stats"].size(), 2u);

    gate.release();
    auto r1 = first.get();
    auto r2 = second.get();
    ASSERT_TRUE(r1);
    ASSERT_TRUE(r2);
    ASSERT_EQ(r1->status, 200) << r1->body;
    ASSERT_EQ(r2->status, 200) << r2->body;
    const json j1 = json::parse(r1->body);
    const json j2 = json::parse(r2->body);
    EXPECT_NE(j1["gaia"]["worker"], j2["gaia"]["worker"]);
    EXPECT_GE(j1["gaia"]["duration_ms"].get<int64_t>(), 0);
    EXPECT_GE(j2["gaia"]["duration_ms"].get<int64_t>(), 0);

    const json after = h.health();
    EXPECT_EQ(after["busy_workers"], 0);
    EXPECT_EQ(after["queued"], 0);
    EXPECT_FALSE(after["busy"].get<bool>());
    for (const auto& ws : after["worker_stats"]) {
        EXPECT_FALSE(ws["busy"].get<bool>());
        EXPECT_EQ(ws["requests"], 1);
        EXPECT_EQ(ws["errors"], 0);
        EXPECT_EQ(ws["total_tokens"], 18);
        EXPECT_GE(ws["last_duration_ms"].get<int64_t>(), 0);
    }
}

TEST(ApiServerTest, WorkerPoolRejectsExtraRequestWith409WhenQueueIsZero) {
    PoolHarness h(2);
    PromiseGate gate;
    const auto fut = gate.future();
    h.mock.holdNextResponse(fut, kAnswerWithUsage);
    h.mock.holdNextResponse(fut, kAnswerWithUsage);

    auto first = std::async(std::launch::async, [&] {
        return h.client().Post("/v1/chat/completions", chatBody(userOnly("one")), "application/json");
    });
    auto second = std::async(std::launch::async, [&] {
        return h.client().Post("/v1/chat/completions", chatBody(userOnly("two")), "application/json");
    });
    ASSERT_TRUE(testsupport::waitUntil([&] { return h.mock.requestCount() >= 2; }, "both workers to be busy"));

    auto third = h.client().Post("/v1/chat/completions", chatBody(userOnly("three")), "application/json");
    ASSERT_TRUE(third);
    EXPECT_EQ(third->status, 409);
    EXPECT_EQ(json::parse(third->body)["error"]["code"], "agent_busy");

    gate.release();
    ASSERT_TRUE(first.get());
    ASSERT_TRUE(second.get());
}

TEST(ApiServerTest, WorkerPoolQueuesRequestsAndReturns429WhenFull) {
    ServerOptions opts;
    opts.maxQueuedRequests = 1;
    PoolHarness h(1, opts);

    PromiseGate gate;
    h.mock.holdNextResponse(gate.future(), kAnswerWithUsage);
    h.mock.pushResponse(kAnswerWithUsage);

    auto first = std::async(std::launch::async, [&] {
        return h.client().Post("/v1/chat/completions", chatBody(userOnly("one")), "application/json");
    });
    ASSERT_TRUE(testsupport::waitUntil([&] { return h.mock.requestCount() >= 1; }, "first request to start"));

    auto second = std::async(std::launch::async, [&] {
        return h.client().Post("/v1/chat/completions", chatBody(userOnly("two")), "application/json");
    });
    ASSERT_TRUE(testsupport::waitUntil([&] { return h.health()["queued"] == 1; }, "second request to queue"));

    auto third = h.client().Post("/v1/chat/completions", chatBody(userOnly("three")), "application/json");
    ASSERT_TRUE(third);
    EXPECT_EQ(third->status, 429);
    EXPECT_EQ(json::parse(third->body)["error"]["code"], "server_busy");

    gate.release();
    auto r1 = first.get();
    auto r2 = second.get();
    ASSERT_TRUE(r1);
    ASSERT_TRUE(r2);
    EXPECT_EQ(r1->status, 200) << r1->body;
    EXPECT_EQ(r2->status, 200) << r2->body;
    EXPECT_EQ(h.mock.requestCount(), 2);
    const json after = h.health();
    EXPECT_EQ(after["queued"], 0);
    EXPECT_EQ(after["busy_workers"], 0);
}

TEST(ApiServerTest, WorkerPoolStopWakesQueuedRequestWith503) {
    ServerOptions opts;
    opts.maxQueuedRequests = 1;
    PoolHarness h(1, opts);

    PromiseGate gate;
    h.mock.holdNextResponse(gate.future(), kAnswerWithUsage);

    auto first = std::async(std::launch::async, [&] {
        return h.client().Post("/v1/chat/completions", chatBody(userOnly("one")), "application/json");
    });
    ASSERT_TRUE(testsupport::waitUntil([&] { return h.mock.requestCount() >= 1; }, "first request to start"));

    auto second = std::async(std::launch::async, [&] {
        return h.client().Post("/v1/chat/completions", chatBody(userOnly("two")), "application/json");
    });
    ASSERT_TRUE(testsupport::waitUntil([&] { return h.health()["queued"] == 1; }, "second request to queue"));

    h.server->stop();
    auto r2 = second.get();
    ASSERT_TRUE(r2);
    EXPECT_EQ(r2->status, 503);
    EXPECT_EQ(json::parse(r2->body)["error"]["code"], "shutting_down");

    ASSERT_TRUE(testsupport::waitUntil(
        [&] { return first.wait_for(std::chrono::milliseconds(0)) == std::future_status::ready; },
        "running worker to exit after stop"));
    gate.release();
    auto r1 = first.get();
    ASSERT_TRUE(r1);
    EXPECT_EQ(r1->status, 500);
    EXPECT_EQ(json::parse(r1->body)["error"]["code"], "cancelled");
}

TEST(ApiServerTest, WorkerPoolDisconnectWhileQueuedSkipsExecution) {
    ServerOptions opts;
    opts.maxQueuedRequests = 1;
    PoolHarness h(1, opts);

    PromiseGate gate;
    h.mock.holdNextResponse(gate.future(), kAnswerWithUsage);

    auto first = std::async(std::launch::async, [&] {
        return h.client().Post("/v1/chat/completions", chatBody(userOnly("one")), "application/json");
    });
    ASSERT_TRUE(testsupport::waitUntil([&] { return h.mock.requestCount() >= 1; }, "first request to start"));

    {
        RawConn cli(h.server->port());
        const std::string body = chatBody(userOnly("queued-then-gone"));
        const std::string raw =
            "POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            "Content-Type: application/json\r\nContent-Length: " + std::to_string(body.size()) +
            "\r\n\r\n" + body;
        ASSERT_TRUE(cli.send(raw));
        ASSERT_TRUE(testsupport::waitUntil([&] { return h.health()["queued"] == 1; }, "raw request to queue"));
    }

    ASSERT_TRUE(testsupport::waitUntil([&] { return h.health()["queued"] == 0; }, "disconnected request to leave queue"));
    gate.release();
    auto r1 = first.get();
    ASSERT_TRUE(r1);
    EXPECT_EQ(r1->status, 200);
    EXPECT_EQ(h.mock.requestCount(), 1);
}

TEST(ApiServerTest, PoolConstructorRejectsInvalidWorkerLists) {
    bench::MockLlmServer mock;
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "mock-model";
    cfg.silentMode = true;
    ServedAgent agent(cfg);
    ServerOptions opts;
    opts.port = 0;

    EXPECT_THROW(ApiServer({}, opts), std::invalid_argument);
    EXPECT_THROW(ApiServer({nullptr}, opts), std::invalid_argument);
    EXPECT_THROW(ApiServer({&agent, &agent}, opts), std::invalid_argument);
}

TEST(ApiServerTest, WorkerPoolRefusesExcessiveQueueAtStart) {
    bench::MockLlmServer mock;
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "mock-model";
    cfg.silentMode = true;
    ServedAgent agent(cfg);
    ServerOptions opts;
    opts.port = 0;
    opts.maxQueuedRequests = 257;
    ApiServer server(agent, opts);
    EXPECT_THROW(server.run(), std::runtime_error);
}

TEST(ApiServerTest, WorkerPoolServesQueuedRequestsInFifoOrder) {
    ServerOptions opts;
    opts.maxQueuedRequests = 2;
    PoolHarness h(1, opts);

    PromiseGate gate1;
    PromiseGate gate2;
    const std::string ans1 = R"({"choices":[{"message":{"content":"{\"thought\":\"t\",\"goal\":\"g\",\"answer\":\"first\"}"}}]})";
    const std::string ans2 = R"({"choices":[{"message":{"content":"{\"thought\":\"t\",\"goal\":\"g\",\"answer\":\"second\"}"}}]})";
    const std::string ans3 = R"({"choices":[{"message":{"content":"{\"thought\":\"t\",\"goal\":\"g\",\"answer\":\"third\"}"}}]})";
    h.mock.holdNextResponse(gate1.future(), ans1);
    h.mock.holdNextResponse(gate2.future(), ans2);
    h.mock.pushResponse(ans3);

    auto first = std::async(std::launch::async, [&] {
        return h.client().Post("/v1/chat/completions", chatBody(userOnly("1")), "application/json");
    });
    ASSERT_TRUE(testsupport::waitUntil([&] { return h.mock.requestCount() >= 1; }, "first request to start"));

    auto second = std::async(std::launch::async, [&] {
        return h.client().Post("/v1/chat/completions", chatBody(userOnly("2")), "application/json");
    });
    ASSERT_TRUE(testsupport::waitUntil([&] { return h.health()["queued"] == 1; }, "second request to queue"));

    auto third = std::async(std::launch::async, [&] {
        return h.client().Post("/v1/chat/completions", chatBody(userOnly("3")), "application/json");
    });
    ASSERT_TRUE(testsupport::waitUntil([&] { return h.health()["queued"] == 2; }, "third request to queue"));

    gate1.release();
    auto r1 = first.get();
    ASSERT_TRUE(r1);
    ASSERT_EQ(r1->status, 200);
    EXPECT_EQ(json::parse(r1->body)["choices"][0]["message"]["content"], "first");

    ASSERT_TRUE(testsupport::waitUntil([&] { return h.mock.requestCount() >= 2; }, "second request to start"));
    EXPECT_EQ(h.health()["queued"], 1);

    gate2.release();
    auto r2 = second.get();
    auto r3 = third.get();
    ASSERT_TRUE(r2);
    ASSERT_TRUE(r3);
    ASSERT_EQ(r2->status, 200);
    ASSERT_EQ(r3->status, 200);
    EXPECT_EQ(json::parse(r2->body)["choices"][0]["message"]["content"], "second");
    EXPECT_EQ(json::parse(r3->body)["choices"][0]["message"]["content"], "third");
}

TEST(ApiServerTest, WorkerPoolStreamsInParallelAndFreesSlotOnDisconnect) {
    PoolHarness h(2, {}, true);
    PromiseGate gate;
    const auto fut = gate.future();
    h.mock.holdNextResponse(fut, kAnswerWithUsage);
    h.mock.holdNextResponse(fut, kAnswerWithUsage);

    auto s1 = std::async(std::launch::async, [&] {
        return h.client().Post("/v1/chat/completions", chatBody(userOnly("s1"), true), "application/json");
    });
    auto s2 = std::async(std::launch::async, [&] {
        return h.client().Post("/v1/chat/completions", chatBody(userOnly("s2"), true), "application/json");
    });

    ASSERT_TRUE(testsupport::waitUntil([&] { return h.mock.requestCount() >= 2; }, "both streams to hit the model"));
    EXPECT_EQ(h.health()["busy_workers"], 2);
    EXPECT_TRUE(h.health()["busy"].get<bool>());

    gate.release();
    auto r1 = s1.get();
    auto r2 = s2.get();
    ASSERT_TRUE(r1);
    ASSERT_TRUE(r2);
    EXPECT_EQ(r1->status, 200);
    EXPECT_EQ(r2->status, 200);
    bool done1 = false;
    bool done2 = false;
    const auto c1 = parseSse(r1->body, done1);
    const auto c2 = parseSse(r2->body, done2);
    EXPECT_EQ(checkChunks(c1), "done");
    EXPECT_EQ(checkChunks(c2), "done");
    EXPECT_TRUE(done1);
    EXPECT_TRUE(done2);

    auto findStopGaia = [](const std::vector<json>& chunks) -> json {
        for (const auto& c : chunks) {
            if (!c["choices"].empty() && c["choices"][0]["finish_reason"] == "stop") {
                return c.value("gaia", json());
            }
        }
        return json();
    };
    const json g1 = findStopGaia(c1);
    const json g2 = findStopGaia(c2);
    ASSERT_TRUE(g1.is_object());
    ASSERT_TRUE(g2.is_object());
    EXPECT_NE(g1["worker"], g2["worker"]);
    EXPECT_GE(g1["duration_ms"].get<int64_t>(), 0);
    EXPECT_GE(g2["duration_ms"].get<int64_t>(), 0);

    // Mid-stream disconnect must cancel and release the worker slot.
    PromiseGate heldGate;
    h.mock.holdNextResponse(heldGate.future(), kAnswerWithUsage);
    {
        RawConn cli(h.server->port());
        const std::string body = chatBody(userOnly("drop-stream"), true);
        const std::string raw =
            "POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            "Content-Type: application/json\r\nContent-Length: " + std::to_string(body.size()) +
            "\r\n\r\n" + body;
        ASSERT_TRUE(cli.send(raw));
        ASSERT_TRUE(testsupport::waitUntil([&] { return h.mock.requestCount() >= 3; }, "dropped stream to reach model"));
    }
    ASSERT_TRUE(testsupport::waitUntil([&] { return h.health()["busy_workers"] == 0; }, "dropped stream to release slot"));
    heldGate.release();
}

TEST(ApiServerTest, WorkerPoolToolRouteUsesIdleWorkerAndYieldsToQueue) {
    ServerOptions opts;
    opts.exposeToolRoutes = true;
    opts.maxQueuedRequests = 1;
    PoolHarness h(2, opts);

    PromiseGate gate;
    const auto fut = gate.future();
    h.mock.holdNextResponse(fut, kAnswerWithUsage);
    h.mock.holdNextResponse(fut, kAnswerWithUsage);

    auto first = std::async(std::launch::async, [&] {
        return h.client().Post("/v1/chat/completions", chatBody(userOnly("one")), "application/json");
    });
    ASSERT_TRUE(testsupport::waitUntil([&] { return h.mock.requestCount() >= 1; }, "first worker busy"));

    // Worker 1 is still idle, so POST /v1/tools/echo succeeds immediately.
    auto toolOk = h.client().Post("/v1/tools/echo", R"({"message":"hi"})", "application/json");
    ASSERT_TRUE(toolOk);
    ASSERT_EQ(toolOk->status, 200) << toolOk->body;
    EXPECT_EQ(json::parse(toolOk->body)["result"]["echoed"], "hi");

    // Occupy worker 1 and queue a completion; direct tool route must not barge past it.
    auto second = std::async(std::launch::async, [&] {
        return h.client().Post("/v1/chat/completions", chatBody(userOnly("two")), "application/json");
    });
    ASSERT_TRUE(testsupport::waitUntil([&] { return h.mock.requestCount() >= 2; }, "second worker busy"));
    auto third = std::async(std::launch::async, [&] {
        return h.client().Post("/v1/chat/completions", chatBody(userOnly("three")), "application/json");
    });
    ASSERT_TRUE(testsupport::waitUntil([&] { return h.health()["queued"] == 1; }, "third request queued"));

    auto toolBusy = h.client().Post("/v1/tools/echo", R"({"message":"blocked"})", "application/json");
    ASSERT_TRUE(toolBusy);
    EXPECT_EQ(toolBusy->status, 409);
    EXPECT_EQ(json::parse(toolBusy->body)["error"]["code"], "agent_busy");

    gate.release();
    ASSERT_TRUE(first.get());
    ASSERT_TRUE(second.get());
    ASSERT_TRUE(third.get());
}

TEST(ApiServerTest, WorkerPoolRecordsErrorMetricsAndDrainsQueue) {
    ServerOptions opts;
    opts.maxQueuedRequests = 1;
    PoolHarness h(1, opts);

    PromiseGate gate;
    h.mock.holdNextResponse(gate.future(), R"({"error":"boom"})");
    h.mock.pushResponse(kAnswerWithUsage);

    auto first = std::async(std::launch::async, [&] {
        return h.client().Post("/v1/chat/completions", chatBody(userOnly("fail-me")), "application/json");
    });
    ASSERT_TRUE(testsupport::waitUntil([&] { return h.mock.requestCount() >= 1; }, "first request to start"));

    auto second = std::async(std::launch::async, [&] {
        return h.client().Post("/v1/chat/completions", chatBody(userOnly("ok-after-fail")), "application/json");
    });
    ASSERT_TRUE(testsupport::waitUntil([&] { return h.health()["queued"] == 1; }, "second request to queue"));

    gate.release();
    auto r1 = first.get();
    auto r2 = second.get();
    ASSERT_TRUE(r1);
    ASSERT_TRUE(r2);
    EXPECT_EQ(r1->status, 500);
    const json j1 = json::parse(r1->body);
    ASSERT_TRUE(j1.contains("gaia"));
    EXPECT_EQ(j1["gaia"]["worker"], 0);
    EXPECT_GE(j1["gaia"]["duration_ms"].get<int64_t>(), 0);
    EXPECT_EQ(r2->status, 200) << r2->body;

    const json health = h.health();
    EXPECT_EQ(health["queued"], 0);
    EXPECT_EQ(health["busy_workers"], 0);
    EXPECT_EQ(health["worker_stats"][0]["requests"], 2);
    EXPECT_EQ(health["worker_stats"][0]["errors"], 1);
    EXPECT_EQ(health["worker_stats"][0]["total_tokens"], 18);
}
