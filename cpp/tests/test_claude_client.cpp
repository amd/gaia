// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The Claude provider: request and reply translation, the streamed Messages API,
// the network policy, and the agent loop running a tool call through Claude.
// Everything runs against an in-process server speaking the Messages API.

#include <gtest/gtest.h>

#include <gaia/agent.h>
#include <gaia/claude_client.h>

#include <httplib.h>
#include <nlohmann/json.hpp>

#include <cstdlib>
#include <deque>
#include <filesystem>
#include <fstream>
#include <mutex>
#include <optional>
#include <string>
#include <thread>
#include <vector>

using namespace gaia;

namespace {

/// Serves scripted replies on POST /v1/messages and keeps what each request sent.
class MockMessagesServer {
public:
    struct Reply {
        int status = 200;
        std::string body;
        std::string contentType = "application/json";
    };

    MockMessagesServer() {
        server_.Post("/v1/messages", [this](const httplib::Request& req, httplib::Response& res) {
            Reply reply;
            {
                std::lock_guard<std::mutex> lock(mu_);
                bodies_.push_back(req.body);
                headers_.push_back(req.headers);
                if (replies_.empty()) {
                    res.status = 500;
                    res.set_content(R"({"type":"error","error":{"type":"api_error","message":"no reply scripted"}})",
                                    "application/json");
                    return;
                }
                reply = replies_.front();
                replies_.pop_front();
            }
            res.status = reply.status;
            res.set_content(reply.body, reply.contentType);
        });
        port_ = server_.bind_to_any_port("127.0.0.1");
        thread_ = std::thread([this] { server_.listen_after_bind(); });
        server_.wait_until_ready();
    }
    ~MockMessagesServer() {
        server_.stop();
        thread_.join();
    }

    std::string baseUrl() const { return "http://127.0.0.1:" + std::to_string(port_) + "/v1"; }
    void push(Reply r) {
        std::lock_guard<std::mutex> lock(mu_);
        replies_.push_back(std::move(r));
    }
    void pushJson(const json& message) { push({200, message.dump()}); }
    void pushStream(const std::string& sse) { push({200, sse, "text/event-stream"}); }
    std::vector<json> bodies() const {
        std::lock_guard<std::mutex> lock(mu_);
        std::vector<json> out;
        for (const auto& b : bodies_) out.push_back(json::parse(b));
        return out;
    }
    httplib::Headers headers(std::size_t i) const {
        std::lock_guard<std::mutex> lock(mu_);
        return headers_.at(i);
    }

private:
    httplib::Server server_;
    std::thread thread_;
    int port_ = 0;
    mutable std::mutex mu_;
    std::deque<Reply> replies_;
    std::vector<std::string> bodies_;
    std::vector<httplib::Headers> headers_;
};

std::string sse(const std::vector<json>& events) {
    std::string out;
    for (const auto& e : events) out += "event: " + e.value("type", "") + "\ndata: " + e.dump() + "\n\n";
    return out;
}

json textMessage(const std::string& text, const std::string& stop = "end_turn") {
    return {{"id", "msg_1"},
            {"type", "message"},
            {"role", "assistant"},
            {"model", "claude-sonnet-5"},
            {"content", json::array({{{"type", "text"}, {"text", text}}})},
            {"stop_reason", stop},
            {"usage", {{"input_tokens", 10}, {"output_tokens", 5}}}};
}

json toolTurnRequest() {
    return {{"model", "claude-sonnet-5"},
            {"max_tokens", 1024},
            {"temperature", 0.7},
            {"chat_template_kwargs", {{"enable_thinking", true}}},
            {"messages",
             json::array({{{"role", "system"}, {"content", "Be brief."}},
                          {{"role", "user"}, {"content", "Read a.txt"}},
                          {{"role", "assistant"},
                           {"content", nullptr},
                           {"tool_calls",
                            json::array({{{"id", "c1"},
                                          {"type", "function"},
                                          {"function", {{"name", "files/read"}, {"arguments", R"({"path":"a.txt"})"}}}},
                                         {{"id", "c2"},
                                          {"type", "function"},
                                          {"function", {{"name", "ping"}, {"arguments", ""}}}}})}},
                          {{"role", "tool"}, {"tool_call_id", "c1"}, {"name", "files/read"}, {"content", "hello"}},
                          {{"role", "tool"}, {"tool_call_id", "c2"}, {"name", "ping"}, {"content", ""}}})},
            {"tools",
             json::array({{{"type", "function"},
                           {"function",
                            {{"name", "files/read"},
                             {"description", "Read a file"},
                             {"parameters", {{"type", "object"}, {"properties", {{"path", {{"type", "string"}}}}}}}}}},
                          {{"type", "function"}, {"function", {{"name", "ping"}, {"description", "Ping"}}}}})},
            {"tool_choice", "auto"}};
}

int cacheMarks(const json& body) {
    int n = 0;
    for (const char* key : {"tools", "system"}) {
        if (body.contains(key)) {
            for (const auto& b : body[key]) n += b.contains("cache_control");
        }
    }
    for (const auto& m : body["messages"]) {
        if (m["content"].is_array()) {
            for (const auto& b : m["content"]) n += b.contains("cache_control");
        }
    }
    return n;
}

class ScopedEnv {
public:
    ScopedEnv(const char* name, const std::string& value) : name_(name) {
        if (const char* old = std::getenv(name)) old_ = old;
        set(value);
    }
    ~ScopedEnv() { old_ ? set(*old_) : unset(); }

private:
    void set(const std::string& v) {
#ifdef _WIN32
        _putenv_s(name_, v.c_str());
#else
        setenv(name_, v.c_str(), 1);
#endif
    }
    void unset() {
#ifdef _WIN32
        _putenv_s(name_, "");
#else
        unsetenv(name_);
#endif
    }
    const char* name_;
    std::optional<std::string> old_;
};

std::filesystem::path freshDir(const std::string& name) {
    const auto dir = std::filesystem::temp_directory_path() / ("gaia_claude_" + name);
    std::filesystem::remove_all(dir);
    std::filesystem::create_directories(dir);
    return dir;
}

}  // namespace

// ---- Request translation ----

TEST(ClaudeRequestTest, ToolHistoryBecomesToolUseAndOneResultTurn) {
    const ClaudeRequest req = ClaudeClient::toMessagesRequest(toolTurnRequest());
    const json& b = req.body;

    EXPECT_EQ(b["model"], "claude-sonnet-5");
    EXPECT_EQ(b["max_tokens"], CLAUDE_MIN_MAX_TOKENS);  // floored
    EXPECT_FALSE(b.contains("temperature"));
    EXPECT_FALSE(b.contains("chat_template_kwargs"));
    EXPECT_EQ(b["system"][0]["text"], "Be brief.");

    const json& msgs = b["messages"];
    ASSERT_EQ(msgs.size(), 3u);
    EXPECT_EQ(msgs[0]["role"], "user");
    const json& calls = msgs[1]["content"];
    ASSERT_EQ(calls.size(), 2u);
    EXPECT_EQ(calls[0]["type"], "tool_use");
    EXPECT_EQ(calls[0]["name"], "files_read");  // "/" is refused by the API
    EXPECT_EQ(calls[0]["input"], (json{{"path", "a.txt"}}));
    EXPECT_EQ(calls[1]["input"], json::object());  // empty arguments
    const json& results = msgs[2]["content"];
    ASSERT_EQ(results.size(), 2u);
    EXPECT_EQ(results[0]["tool_use_id"], "c1");
    EXPECT_EQ(results[0]["content"], "hello");
    EXPECT_EQ(results[1]["content"], "[tool returned no output]");

    EXPECT_EQ(b["tools"][0]["name"], "files_read");
    EXPECT_EQ(b["tools"][1]["input_schema"]["type"], "object");
    EXPECT_EQ(b["tool_choice"], (json{{"type", "auto"}}));
    EXPECT_EQ(req.toolNames.at("files_read"), "files/read");
    EXPECT_EQ(cacheMarks(b), 3);  // last tool, system, newest message
    EXPECT_TRUE(b["tools"][1].contains("cache_control"));
}

TEST(ClaudeRequestTest, ResultNotRightAfterItsCallIsRefused) {
    json req = toolTurnRequest();
    req["messages"].erase(req["messages"].begin() + 4);  // drop c2's result
    EXPECT_THROW(ClaudeClient::toMessagesRequest(req), std::invalid_argument);
}

TEST(ClaudeRequestTest, NonClaudeModelAndForcedToolChoiceAreRefused) {
    json req = toolTurnRequest();
    req["model"] = "Gemma-4-E4B-it-GGUF";
    EXPECT_THROW(ClaudeClient::toMessagesRequest(req), std::invalid_argument);
    req = toolTurnRequest();
    req["tool_choice"] = "required";
    EXPECT_THROW(ClaudeClient::toMessagesRequest(req), std::invalid_argument);
}

TEST(ClaudeRequestTest, ClashingSanitizedToolNamesAreRefused) {
    json req = toolTurnRequest();
    req["tools"].push_back({{"type", "function"}, {"function", {{"name", "files_read"}}}});
    EXPECT_THROW(ClaudeClient::toMessagesRequest(req), std::invalid_argument);
}

TEST(ClaudeRequestTest, ImagesEffortAndToolChoiceNone) {
    json req = {{"model", "claude-sonnet-5"},
                {"max_tokens", 20000},
                {"reasoning_effort", "low"},
                {"tool_choice", "none"},
                {"tools", json::array({{{"type", "function"}, {"function", {{"name", "ping"}}}}})},
                {"messages",
                 json::array({{{"role", "user"},
                               {"content",
                                json::array({{{"type", "text"}, {"text", "What is this?"}},
                                             {{"type", "image_url"},
                                              {"image_url", {{"url", "data:image/png;base64,AAAA"}}}}})}}})}};
    const json b = ClaudeClient::toMessagesRequest(req).body;
    EXPECT_EQ(b["max_tokens"], 20000);
    EXPECT_EQ(b["output_config"], (json{{"effort", "low"}}));
    EXPECT_EQ(b["tool_choice"], (json{{"type", "none"}}));
    const json& parts = b["messages"][0]["content"];
    EXPECT_EQ(parts[1]["type"], "image");
    EXPECT_EQ(parts[1]["source"], (json{{"type", "base64"}, {"media_type", "image/png"}, {"data", "AAAA"}}));
    EXPECT_TRUE(parts[1].contains("cache_control"));
}

// ---- Reply translation ----

TEST(ClaudeReplyTest, ToolUseBecomesOpenAiToolCallsWithTheGaiaName) {
    const json msg = {{"type", "message"},
                      {"content",
                       json::array({{{"type", "thinking"}, {"thinking", ""}, {"signature", "s"}},
                                    {{"type", "text"}, {"text", "Reading."}},
                                    {{"type", "tool_use"}, {"id", "t1"}, {"name", "files_read"},
                                     {"input", {{"path", "a.txt"}}}}})},
                      {"stop_reason", "tool_use"},
                      {"usage", {{"input_tokens", 3}, {"cache_read_input_tokens", 100},
                                 {"cache_creation_input_tokens", 7}, {"output_tokens", 4}}}};
    const json out = ClaudeClient::toChatCompletion(msg, {{"files_read", "files/read"}});
    const json& choice = out["choices"][0];
    EXPECT_EQ(choice["finish_reason"], "tool_calls");
    EXPECT_EQ(choice["message"]["content"], "Reading.");
    EXPECT_EQ(choice["message"]["tool_calls"][0]["function"]["name"], "files/read");
    EXPECT_EQ(json::parse(choice["message"]["tool_calls"][0]["function"]["arguments"].get<std::string>()),
              (json{{"path", "a.txt"}}));
    EXPECT_EQ(out["usage"]["prompt_tokens"], 110);
    EXPECT_EQ(out["usage"]["prompt_tokens_details"]["cached_tokens"], 100);
    EXPECT_EQ(out["usage"]["completion_tokens"], 4);
}

TEST(ClaudeReplyTest, RefusalUnknownToolAndEmptyReplyAreErrors) {
    EXPECT_THROW(ClaudeClient::toChatCompletion(textMessage("", "refusal"), {}), std::runtime_error);
    const json unknown = {{"content", json::array({{{"type", "tool_use"}, {"id", "t"}, {"name", "rm"}}})},
                          {"stop_reason", "tool_use"}};
    EXPECT_THROW(ClaudeClient::toChatCompletion(unknown, {}), std::runtime_error);
    const json thinkingOnly = {{"content", json::array({{{"type", "thinking"}, {"thinking", ""}}})},
                               {"stop_reason", "end_turn"}};
    EXPECT_THROW(ClaudeClient::toChatCompletion(thinkingOnly, {}), std::runtime_error);
    // A cut-off reply is the agent's to handle: finish_reason "length", no throw.
    const json cut = ClaudeClient::toChatCompletion(textMessage("", "max_tokens"), {});
    EXPECT_EQ(cut["choices"][0]["finish_reason"], "length");
}

// ---- HTTP ----

TEST(ClaudeClientTest, SendsTheKeyAndVersionHeadersAndReadsTheReply) {
    MockMessagesServer server;
    server.pushJson(textMessage("Hi there."));
    ClaudeClient client(server.baseUrl(), "sk-ant-api-test");
    const json out = json::parse(client.chatCompletions(
        {{"model", "claude-sonnet-5"}, {"messages", json::array({{{"role", "user"}, {"content", "hi"}}})}}, 30));
    EXPECT_EQ(out["choices"][0]["message"]["content"], "Hi there.");
    const auto h = server.headers(0);
    EXPECT_EQ(h.find("x-api-key")->second, "sk-ant-api-test");
    EXPECT_EQ(h.find("anthropic-version")->second, "2023-06-01");
    EXPECT_EQ(h.count("Authorization"), 0u);
}

TEST(ClaudeClientTest, AnOAuthTokenGoesAsABearerTokenWithItsBeta) {
    MockMessagesServer server;
    server.pushJson(textMessage("ok"));
    ClaudeClient client(server.baseUrl(), "sk-ant-oat01-test");
    client.chatCompletions(
        {{"model", "claude-sonnet-5"}, {"messages", json::array({{{"role", "user"}, {"content", "hi"}}})}}, 30);
    const auto h = server.headers(0);
    EXPECT_EQ(h.find("Authorization")->second, "Bearer sk-ant-oat01-test");
    EXPECT_EQ(h.find("anthropic-beta")->second, "oauth-2025-04-20");
    EXPECT_EQ(h.count("x-api-key"), 0u);
}

TEST(ClaudeClientTest, ARejectedKeySaysWhatToDoAndKeepsTheStatus) {
    MockMessagesServer server;
    server.push({401, R"({"type":"error","error":{"type":"authentication_error","message":"invalid x-api-key"}})"});
    ClaudeClient client(server.baseUrl(), "sk-ant-bad");
    try {
        client.chatCompletions(
            {{"model", "claude-sonnet-5"}, {"messages", json::array({{{"role", "user"}, {"content", "hi"}}})}}, 30);
        FAIL() << "a 401 must throw";
    } catch (const HttpError& e) {
        EXPECT_EQ(e.status(), 401);
        EXPECT_NE(std::string(e.what()).find("ANTHROPIC_API_KEY"), std::string::npos);
    }
}

TEST(ClaudeClientTest, AnEmptyKeyIsAStartupError) {
    EXPECT_THROW(ClaudeClient("https://api.anthropic.com/v1", ""), std::invalid_argument);
}

TEST(ClaudeStreamTest, TextAndAToolCallArriveAsTheyStream) {
    MockMessagesServer server;
    server.pushStream(sse({
        {{"type", "message_start"},
         {"message", {{"usage", {{"input_tokens", 12}, {"cache_read_input_tokens", 30}, {"output_tokens", 1}}}}}},
        {{"type", "ping"}},
        {{"type", "content_block_start"}, {"index", 0}, {"content_block", {{"type", "thinking"}, {"thinking", ""}}}},
        {{"type", "content_block_delta"}, {"index", 0}, {"delta", {{"type", "signature_delta"}, {"signature", "x"}}}},
        {{"type", "content_block_stop"}, {"index", 0}},
        {{"type", "content_block_start"}, {"index", 1}, {"content_block", {{"type", "text"}, {"text", ""}}}},
        {{"type", "content_block_delta"}, {"index", 1}, {"delta", {{"type", "text_delta"}, {"text", "Let me "}}}},
        {{"type", "content_block_delta"}, {"index", 1}, {"delta", {{"type", "text_delta"}, {"text", "look."}}}},
        {{"type", "content_block_stop"}, {"index", 1}},
        {{"type", "content_block_start"},
         {"index", 2},
         {"content_block", {{"type", "tool_use"}, {"id", "t1"}, {"name", "files_read"}, {"input", json::object()}}}},
        {{"type", "content_block_delta"}, {"index", 2},
         {"delta", {{"type", "input_json_delta"}, {"partial_json", "{\"path\":"}}}},
        {{"type", "content_block_delta"}, {"index", 2},
         {"delta", {{"type", "input_json_delta"}, {"partial_json", "\"a.txt\"}"}}}},
        {{"type", "content_block_stop"}, {"index", 2}},
        {{"type", "message_delta"}, {"delta", {{"stop_reason", "tool_use"}}}, {"usage", {{"output_tokens", 40}}}},
        {{"type", "message_stop"}},
    }));
    ClaudeClient client(server.baseUrl(), "sk-ant-api-test");
    std::vector<ToolCall> drafts;
    client.setToolCallCallback([&](const ToolCall& c) { drafts.push_back(c); });
    std::string text;
    std::vector<ToolCall> calls;
    json req = toolTurnRequest();
    const std::string raw =
        client.chatCompletionsStreaming(req, [&](const std::string& t) { text += t; }, calls, 30);

    EXPECT_EQ(server.bodies()[0]["stream"], true);
    EXPECT_EQ(text, "Let me look.");
    ASSERT_EQ(calls.size(), 1u);
    EXPECT_EQ(calls[0].id, "t1");
    EXPECT_EQ(calls[0].name, "files/read");
    EXPECT_EQ(calls[0].parsedArgs(), (json{{"path", "a.txt"}}));
    ASSERT_FALSE(drafts.empty());
    EXPECT_EQ(drafts.back().arguments, "{\"path\":\"a.txt\"}");

    ASSERT_EQ(raw.rfind("data: ", 0), 0u);
    const json summary = json::parse(raw.substr(6));
    EXPECT_EQ(summary["choices"][0]["finish_reason"], "tool_calls");
    EXPECT_EQ(summary["usage"]["prompt_tokens"], 42);
    EXPECT_EQ(summary["usage"]["completion_tokens"], 40);
    EXPECT_TRUE(summary["choices"][0]["delta"].contains("reasoning_content"));
}

TEST(ClaudeStreamTest, AnOverloadedEventIsARetryableHttpError) {
    MockMessagesServer server;
    server.pushStream(sse({{{"type", "message_start"}, {"message", json::object()}},
                           {{"type", "error"}, {"error", {{"type", "overloaded_error"}, {"message", "Overloaded"}}}}}));
    ClaudeClient client(server.baseUrl(), "sk-ant-api-test");
    std::vector<ToolCall> calls;
    try {
        client.chatCompletionsStreaming(
            {{"model", "claude-sonnet-5"}, {"messages", json::array({{{"role", "user"}, {"content", "hi"}}})}},
            [](const std::string&) {}, calls, 30);
        FAIL() << "an error event must throw";
    } catch (const HttpError& e) {
        EXPECT_EQ(e.status(), 529);
    }
}

TEST(ClaudeStreamTest, AStreamCutOffBeforeMessageStopIsAnError) {
    MockMessagesServer server;
    server.pushStream(sse({
        {{"type", "message_start"}, {"message", json::object()}},
        {{"type", "content_block_start"},
         {"index", 0},
         {"content_block", {{"type", "tool_use"}, {"id", "t1"}, {"name", "ping"}, {"input", json::object()}}}},
        {{"type", "content_block_delta"}, {"index", 0},
         {"delta", {{"type", "input_json_delta"}, {"partial_json", "{}"}}}},
    }));
    ClaudeClient client(server.baseUrl(), "sk-ant-api-test");
    std::vector<ToolCall> calls;
    json req = {{"model", "claude-sonnet-5"},
                {"messages", json::array({{{"role", "user"}, {"content", "hi"}}})},
                {"tools", json::array({{{"type", "function"}, {"function", {{"name", "ping"}}}}})}};
    EXPECT_THROW(client.chatCompletionsStreaming(req, [](const std::string&) {}, calls, 30), HttpError);
    EXPECT_TRUE(calls.empty());
}

// ---- Network policy ----

TEST(ClaudePolicyTest, LocalOnlyAndAnUnreadablePolicyBlockClaude) {
    const auto home = freshDir("policy");
    ScopedEnv env("GAIA_HOME", home.string());
    ScopedEnv policy("GAIA_POLICY_FILE", (home / "policy.json").string());
    std::string why;
    EXPECT_TRUE(cloudModelsAllowed(&why));  // no file: cloud_allowed is the default

    std::ofstream(home / "policy.json") << R"({"network_policy": "cloud_allowed"})";
    EXPECT_TRUE(cloudModelsAllowed(&why));

    // The shared reader takes only the exact value, as Python's does.
    std::ofstream(home / "policy.json") << R"({"network_policy": " Cloud_Allowed "})";
    EXPECT_FALSE(cloudModelsAllowed(&why));

    std::ofstream(home / "policy.json") << R"({"network_policy": "local_ai_only"})";
    EXPECT_FALSE(cloudModelsAllowed(&why));
    EXPECT_NE(why.find("Local only"), std::string::npos);

    std::ofstream(home / "policy.json") << "{not json";
    EXPECT_FALSE(cloudModelsAllowed(&why));
    std::filesystem::remove_all(home);
}

// ---- The agent loop on Claude ----

namespace {
class EchoAgent : public Agent {
public:
    using Agent::Agent;
    std::vector<std::string> executed;
    void initForTest() { init(); }

protected:
    void registerTools() override {
        toolRegistry().registerTool(
            "echo", "Echo a message back",
            [this](const json& args) -> json {
                executed.push_back(args.value("message", ""));
                return json{{"echoed", args.value("message", "")}};
            },
            {{"message", ToolParamType::STRING, true, "Message to echo"}});
    }
    std::string getSystemPrompt() const override { return "You are a tool agent."; }
};

AgentConfig claudeCfg(const std::string& url, bool streaming) {
    AgentConfig cfg;
    cfg.baseUrl = url;
    cfg.modelId = "claude-sonnet-5";
    cfg.llmApi = "anthropic";
    cfg.apiKey = "sk-ant-api-test";
    cfg.contextSize = CLAUDE_CONTEXT_SIZE;
    cfg.maxSteps = 4;
    cfg.silentMode = true;
    cfg.streaming = streaming;
    return cfg;
}
}  // namespace

TEST(ClaudeAgentTest, RunsAToolCallThenAnswers) {
    for (const bool streaming : {false, true}) {
        SCOPED_TRACE(streaming ? "streaming" : "not streaming");
        const auto home = freshDir("agent");
        ScopedEnv env("GAIA_HOME", home.string());
        MockMessagesServer server;
        const json toolTurn = {{"type", "message"},
                               {"content", json::array({{{"type", "tool_use"}, {"id", "t1"}, {"name", "echo"},
                                                         {"input", {{"message", "hi"}}}}})},
                               {"stop_reason", "tool_use"},
                               {"usage", {{"input_tokens", 50}, {"output_tokens", 9}}}};
        if (streaming) {
            server.pushStream(sse({
                {{"type", "message_start"}, {"message", {{"usage", {{"input_tokens", 50}}}}}},
                {{"type", "content_block_start"}, {"index", 0},
                 {"content_block", {{"type", "tool_use"}, {"id", "t1"}, {"name", "echo"}, {"input", json::object()}}}},
                {{"type", "content_block_delta"}, {"index", 0},
                 {"delta", {{"type", "input_json_delta"}, {"partial_json", "{\"message\":\"hi\"}"}}}},
                {{"type", "content_block_stop"}, {"index", 0}},
                {{"type", "message_delta"}, {"delta", {{"stop_reason", "tool_use"}}}, {"usage", {{"output_tokens", 9}}}},
                {{"type", "message_stop"}},
            }));
            server.pushStream(sse({
                {{"type", "message_start"}, {"message", {{"usage", {{"input_tokens", 70}}}}}},
                {{"type", "content_block_start"}, {"index", 0}, {"content_block", {{"type", "text"}, {"text", ""}}}},
                {{"type", "content_block_delta"}, {"index", 0}, {"delta", {{"type", "text_delta"}, {"text", "All done."}}}},
                {{"type", "content_block_stop"}, {"index", 0}},
                {{"type", "message_delta"}, {"delta", {{"stop_reason", "end_turn"}}}, {"usage", {{"output_tokens", 3}}}},
                {{"type", "message_stop"}},
            }));
        } else {
            server.pushJson(toolTurn);
            server.pushJson(textMessage("All done."));
        }

        EchoAgent agent(claudeCfg(server.baseUrl(), streaming));
        agent.initForTest();
        const json result = agent.processQuery("say hi");

        EXPECT_EQ(result["result"], "All done.");
        EXPECT_EQ(agent.executed, (std::vector<std::string>{"hi"}));
        const auto bodies = server.bodies();
        ASSERT_EQ(bodies.size(), 2u);
        EXPECT_EQ(bodies[0]["tools"][0]["name"], "echo");
        EXPECT_EQ(bodies[0]["system"][0]["text"].get<std::string>().rfind("You are a tool agent.", 0), 0u);
        const json& last = bodies[1]["messages"].back();
        EXPECT_EQ(last["role"], "user");
        EXPECT_EQ(last["content"][0]["type"], "tool_result");
        EXPECT_EQ(last["content"][0]["tool_use_id"], "t1");
        std::filesystem::remove_all(home);
    }
}

TEST(ClaudeAgentTest, LocalOnlyStopsTheCallBeforeAnythingIsSent) {
    const auto home = freshDir("localonly");
    ScopedEnv env("GAIA_HOME", home.string());
    ScopedEnv policy("GAIA_POLICY_FILE", (home / "policy.json").string());
    std::ofstream(home / "policy.json") << R"({"network_policy": "local_ai_only"})";
    MockMessagesServer server;
    server.pushJson(textMessage("should not be asked"));
    EchoAgent agent(claudeCfg(server.baseUrl(), false));
    agent.initForTest();
    const json result = agent.processQuery("say hi");
    EXPECT_NE(result.dump().find("Local only"), std::string::npos) << result.dump();
    EXPECT_TRUE(server.bodies().empty());
    std::filesystem::remove_all(home);
}
