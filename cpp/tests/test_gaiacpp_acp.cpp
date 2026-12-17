// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// `gaiacpp --acp`, driven the way Open WebUI's ACP client drives it: JSON-RPC
// lines in, session updates and answers out, against the mock model server.
// The message shapes are ACP version 1's; the order of calls is Open WebUI's
// (backend/open_webui/utils/agents/acp.py) and Open Terminal's discovery pass.

#include <gtest/gtest.h>

#include <chrono>
#include <condition_variable>
#include <filesystem>
#include <fstream>
#include <functional>
#include <istream>
#include <memory>
#include <mutex>
#include <ostream>
#include <random>
#include <streambuf>
#include <string>
#include <thread>
#include <vector>

#include "../agents/gaiacpp/acp_server.h"
#include "../agents/gaiacpp/gaia_agent.h"
#include "gaia/session.h"
#include "support/env.h"
#include "support/mock_llm_server.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

constexpr auto kWait = std::chrono::seconds(30);

// An input stream that blocks for more data until close(), like a pipe.
class PipeBuf : public std::streambuf {
public:
    void push(const std::string& line) {
        std::lock_guard<std::mutex> lock(m_);
        data_ += line + "\n";
        cv_.notify_all();
    }
    void close() {
        std::lock_guard<std::mutex> lock(m_);
        closed_ = true;
        cv_.notify_all();
    }

protected:
    int_type underflow() override {
        std::unique_lock<std::mutex> lock(m_);
        cv_.wait(lock, [this] { return pos_ < data_.size() || closed_; });
        if (pos_ >= data_.size()) return traits_type::eof();
        cur_ = data_[pos_++];
        setg(&cur_, &cur_, &cur_ + 1);
        return traits_type::to_int_type(cur_);
    }

private:
    std::mutex m_;
    std::condition_variable cv_;
    std::string data_;
    size_t pos_ = 0;
    bool closed_ = false;
    char cur_ = 0;
};

// Diagnostics from several threads, kept whole.
class LockedLog : public std::streambuf {
public:
    std::string text() {
        std::lock_guard<std::mutex> lock(m_);
        return text_;
    }

protected:
    int_type overflow(int_type c) override {
        if (traits_type::eq_int_type(c, traits_type::eof())) return traits_type::not_eof(c);
        std::lock_guard<std::mutex> lock(m_);
        text_ += traits_type::to_char_type(c);
        return c;
    }
    std::streamsize xsputn(const char* s, std::streamsize n) override {
        std::lock_guard<std::mutex> lock(m_);
        text_.append(s, static_cast<size_t>(n));
        return n;
    }

private:
    std::mutex m_;
    std::string text_;
};

// The messages the server writes, one JSON object per line.
class MessageSink : public std::streambuf {
public:
    std::vector<json> all() {
        std::lock_guard<std::mutex> lock(m_);
        return messages_;
    }
    // The first message `match` accepts at or after `from`, or null after kWait.
    json waitFor(const std::function<bool(const json&)>& match, size_t from = 0) {
        std::unique_lock<std::mutex> lock(m_);
        json found;
        cv_.wait_for(lock, kWait, [&] {
            for (size_t i = from; i < messages_.size(); ++i) {
                if (match(messages_[i])) {
                    found = messages_[i];
                    return true;
                }
            }
            return false;
        });
        return found;
    }
    std::vector<std::string> badLines() {
        std::lock_guard<std::mutex> lock(m_);
        return bad_;
    }

protected:
    int_type overflow(int_type c) override {
        if (traits_type::eq_int_type(c, traits_type::eof())) return traits_type::not_eof(c);
        const char ch = traits_type::to_char_type(c);
        std::lock_guard<std::mutex> lock(m_);
        if (ch != '\n') {
            line_ += ch;
            return c;
        }
        try {
            messages_.push_back(json::parse(line_));
        } catch (const std::exception&) {
            bad_.push_back(line_);
        }
        line_.clear();
        cv_.notify_all();
        return c;
    }

private:
    std::mutex m_;
    std::condition_variable cv_;
    std::string line_;
    std::vector<json> messages_;
    std::vector<std::string> bad_;
};

std::string reply(const json& message) {
    return json{{"choices", json::array({{{"message", message}}})},
                {"usage", {{"prompt_tokens", 100}, {"completion_tokens", 7}, {"total_tokens", 107}}}}
        .dump();
}

std::string toolCall(const std::string& name, const json& args) {
    return reply({{"role", "assistant"},
                  {"content", nullptr},
                  {"tool_calls", json::array({{{"id", "c1"},
                                               {"type", "function"},
                                               {"function", {{"name", name}, {"arguments", args.dump()}}}}})}});
}

std::string answer(const std::string& text) { return reply({{"role", "assistant"}, {"content", text}}); }

const char* const kModels = R"({"data":[
    {"id":"mock-model","downloaded":true,"labels":["chat"]},
    {"id":"other-model","downloaded":true},
    {"id":"not-downloaded","downloaded":false},
    {"id":"Whisper-Base","downloaded":true,"labels":["transcription"]}]})";

class GaiacppAcp : public ::testing::Test {
protected:
    fs::path work_, home_;
    std::error_code cwdError_;
    fs::path cwd_ = fs::current_path(cwdError_);
    testsupport::EnvGuard configGuard_{"GAIA_CONFIG_FILE"};
    bench::MockLlmServer mock_;
    std::unique_ptr<PipeBuf> inBuf_;
    std::unique_ptr<MessageSink> outBuf_;
    LockedLog logBuf_;
    std::ostream log_{&logBuf_};
    std::unique_ptr<std::istream> in_;
    std::unique_ptr<std::ostream> out_;
    std::unique_ptr<AcpServer> server_;
    std::thread thread_;
    int next_ = 0;
    int opened_ = 0;  // sessions the factory built

    void SetUp() override {
        std::mt19937_64 rng(std::random_device{}());
        work_ = fs::weakly_canonical(fs::temp_directory_path()) / ("gaiacpp-acp-" + std::to_string(rng()));
        home_ = work_ / "home";
        fs::create_directories(work_ / "project");
        fs::create_directories(home_);
        configGuard_.set((home_ / "no-gaia-config.json").string());
        mock_.setModelsList(kModels);
    }

    void start() {
        inBuf_ = std::make_unique<PipeBuf>();
        outBuf_ = std::make_unique<MessageSink>();
        in_ = std::make_unique<std::istream>(inBuf_.get());
        out_ = std::make_unique<std::ostream>(outBuf_.get());
        AcpOptions o;
        o.agentVersion = "9.9.9";
        o.sessionsDir = (home_ / "sessions").string();
        o.attachmentsDir = (home_ / "attachments").string();
        o.log = &log_;
        o.open = [this] {
            ++opened_;
            AgentConfig c;
            c.baseUrl = mock_.baseUrl();
            c.modelId = "mock-model";
            c.silentMode = true;
            c.streaming = false;
            c.maxSteps = 6;
            c.llmRetries = 0;
            c.nativeToolCalls = NativeToolCalls::Always;
            GaiaAgent::Options ao;
            ao.skills = false;
            ao.webTools = false;
            ao.documents = false;
            ao.vision = false;
            ao.memory = false;
            const std::string folder = fs::current_path().string();
            ao.workspaceRoots = {folder};
            ao.automationsPath = (home_ / "automations.json").string();
            AcpBackend b;
            b.agent = std::make_unique<GaiaAgent>(c, ao);
            b.agent->setConfig(c);  // the constructor lets GAIA_* variables override
            b.stdio.agentVersion = "9.9.9";
            b.stdio.editRoots = {folder};
            b.stdio.memory = false;
            b.stdio.nativeTools = NativeToolCalls::Always;
            b.stdio.log = &log_;
            return b;
        };
        server_ = std::make_unique<AcpServer>(*in_, *out_, std::move(o));
        thread_ = std::thread([this] { server_->run(); });
    }

    // Close stdin and wait for the server to finish what it was given.
    void stop() {
        if (!thread_.joinable()) return;
        inBuf_->close();
        thread_.join();
        server_.reset();
        EXPECT_TRUE(outBuf_->badLines().empty()) << "every line on stdout is one JSON message: "
                                                 << outBuf_->badLines().front();
    }

    void TearDown() override {
        stop();
        std::error_code ec;
        fs::current_path(cwd_, ec);
        fs::remove_all(work_, ec);
    }

    std::string project() const { return (work_ / "project").string(); }

    int send(const std::string& method, const json& params) {
        const int id = ++next_;
        inBuf_->push(json{{"jsonrpc", "2.0"}, {"id", id}, {"method", method}, {"params", params}}.dump());
        return id;
    }
    void notify(const std::string& method, const json& params) {
        inBuf_->push(json{{"jsonrpc", "2.0"}, {"method", method}, {"params", params}}.dump());
    }
    json response(int id) {
        return outBuf_->waitFor([id](const json& m) { return m.value("id", json()) == id && !m.contains("method"); });
    }
    json call(const std::string& method, const json& params) { return response(send(method, params)); }

    // The request the server sent the client, `nth` of that method (1-based).
    json agentRequest(const std::string& method, size_t nth = 1) {
        size_t seen = 0;
        return outBuf_->waitFor([&](const json& m) {
            return m.value("method", "") == method && m.contains("id") && ++seen == nth;
        });
    }

    std::vector<json> updates(const std::string& kind) {
        std::vector<json> out;
        for (const auto& m : outBuf_->all()) {
            if (m.value("method", "") != "session/update") continue;
            const json& u = m["params"]["update"];
            if (u.value("sessionUpdate", "") == kind) out.push_back(u);
        }
        return out;
    }

    size_t indexOf(const std::function<bool(const json&)>& match) {
        const auto all = outBuf_->all();
        for (size_t i = 0; i < all.size(); ++i) {
            if (match(all[i])) return i;
        }
        return all.size();
    }

    json initialize() {
        return call("initialize", {{"protocolVersion", 1},
                                   {"clientInfo", {{"name", "open_webui"}, {"version", "1"}}},
                                   {"clientCapabilities",
                                    {{"fs", {{"readTextFile", false}, {"writeTextFile", false}}},
                                     {"terminal", false},
                                     {"elicitation", {{"form", json::object()}}}}}});
    }

    // initialize and session/new in `project()`, as Open WebUI opens a chat's first turn.
    std::string newSession() {
        initialize();
        const json created = call("session/new", {{"cwd", project()}, {"mcpServers", json::array()}});
        EXPECT_TRUE(created.contains("result")) << created.dump();
        return created["result"].value("sessionId", "");
    }

    json prompt(const std::string& session, const std::string& text) {
        return call("session/prompt", {{"sessionId", session}, {"prompt", json::array({{{"type", "text"}, {"text", text}}})}});
    }

    // The text of the last user message in the model request `request`.
    std::string lastUserText(size_t request) {
        const json body = json::parse(mock_.receivedBodies().at(request));
        std::string text;
        for (const auto& m : body["messages"]) {
            if (m.value("role", "") != "user") continue;
            text.clear();
            if (m["content"].is_string()) {
                text = m["content"].get<std::string>();
            } else if (m["content"].is_array()) {
                for (const auto& part : m["content"]) text += part.value("text", "");
            }
        }
        EXPECT_FALSE(text.empty()) << body.dump().substr(0, 2000);
        return text;
    }
};

bool mentions(const json& value, const std::string& text) { return value.dump().find(text) != std::string::npos; }

}  // namespace

TEST_F(GaiacppAcp, InitializeAnswersVersionOneWithWhatGaiacppSupports) {
    start();
    const json r = initialize();
    ASSERT_TRUE(r.contains("result")) << r.dump();
    const json& res = r["result"];
    EXPECT_EQ(r["jsonrpc"], "2.0");
    EXPECT_EQ(res["protocolVersion"], 1);
    EXPECT_EQ(res["agentInfo"]["name"], "gaiacpp");
    EXPECT_EQ(res["agentInfo"]["version"], "9.9.9");
    EXPECT_EQ(res["agentCapabilities"]["loadSession"], true);
    EXPECT_TRUE(res["agentCapabilities"]["sessionCapabilities"].contains("resume"));
    EXPECT_EQ(res["agentCapabilities"]["promptCapabilities"]["image"], true);
    EXPECT_EQ(res["agentCapabilities"]["mcpCapabilities"]["http"], false)
        << "Open WebUI sends its chat tools only to an agent that takes HTTP MCP servers";
    EXPECT_TRUE(res["authMethods"].is_array() && res["authMethods"].empty());
    EXPECT_EQ(opened_, 0) << "no agent is built before a session names its folder";
}

// Open Terminal's discovery: a throwaway session, then every model selected in turn. It must
// list the chat models and load none of them.
TEST_F(GaiacppAcp, DiscoveryListsTheChatModelsAndLoadsNone) {
    start();
    initialize();
    const json created = call("session/new", {{"cwd", project()}, {"mcpServers", json::array()}});
    ASSERT_TRUE(created.contains("result")) << created.dump();
    const std::string session = created["result"]["sessionId"];
    EXPECT_FALSE(session.empty());
    const json& options = created["result"]["configOptions"];
    ASSERT_EQ(options.size(), 1u) << options.dump();
    const json& model = options[0];
    EXPECT_EQ(model["category"], "model");
    EXPECT_EQ(model["type"], "select");
    EXPECT_EQ(model["currentValue"], "mock-model");
    std::vector<std::string> ids;
    for (const auto& v : model["options"]) ids.push_back(v["value"]);
    EXPECT_EQ(ids, (std::vector<std::string>{"mock-model", "other-model"}))
        << "downloaded chat models only, as /model offers them";

    const int listed = mock_.modelsRequestCount();
    const json switched = call("session/set_config_option",
                               {{"sessionId", session}, {"configId", "model"}, {"value", "other-model"}});
    ASSERT_TRUE(switched.contains("result")) << switched.dump();
    EXPECT_EQ(switched["result"]["configOptions"][0]["currentValue"], "other-model");

    const json refused = call("session/set_config_option",
                              {{"sessionId", session}, {"configId", "model"}, {"value", "not-downloaded"}});
    ASSERT_TRUE(refused.contains("error")) << refused.dump();
    EXPECT_TRUE(mentions(refused["error"]["message"], "Unknown model 'not-downloaded'")) << refused.dump();

    const json unknownOption = call("session/set_config_option",
                                    {{"sessionId", session}, {"configId", "mode"}, {"value", "x"}});
    ASSERT_TRUE(unknownOption.contains("error"));
    EXPECT_EQ(unknownOption["error"]["code"], -32602);

    EXPECT_EQ(mock_.modelsRequestCount(), listed) << "selecting a model must not ask the server again: "
                                                     "a client may select hundreds in turn under a time limit";
    EXPECT_EQ(mock_.loadRequestCount(), 0) << "discovery must not load a model";
    EXPECT_TRUE(mock_.receivedBodies().empty()) << "discovery must not reach the model";
    stop();
    EXPECT_FALSE(fs::exists(home_ / "sessions" / (session + ".json"))) << "a session with no turn is not saved";
}

TEST_F(GaiacppAcp, ASelectedModelAnswersTheNextTurn) {
    mock_.pushResponse(answer("From the other model."));
    start();
    const std::string session = newSession();
    const json selected = call("session/set_config_option",
                               {{"sessionId", session}, {"configId", "model"}, {"value", "other-model"}});
    ASSERT_TRUE(selected.contains("result")) << selected.dump();
    EXPECT_EQ(selected["result"]["configOptions"][0]["currentValue"], "other-model");
    const json r = prompt(session, "who answers?");
    ASSERT_TRUE(r.contains("result")) << r.dump();
    EXPECT_EQ(r["result"]["stopReason"], "end_turn");
    ASSERT_EQ(mock_.receivedBodies().size(), 1u);
    EXPECT_EQ(json::parse(mock_.receivedBodies()[0])["model"], "other-model");
    EXPECT_EQ(updates("agent_message_chunk").at(0)["content"]["text"], "From the other model.");
}

TEST_F(GaiacppAcp, APromptAnswersWithTheAcceptedAnswerThenEndsTheTurn) {
    mock_.pushResponse(answer("Hello from GAIA."));
    start();
    const std::string session = newSession();
    const int id = send("session/prompt",
                        {{"sessionId", session},
                         {"prompt", json::array({{{"type", "text"},
                                                  {"text", "Be brief."},
                                                  {"annotations", {{"audience", json::array({"assistant"})}}}},
                                                 {{"type", "text"}, {"text", "say hi"}}})}});
    const json r = response(id);
    ASSERT_TRUE(r.contains("result")) << r.dump();
    EXPECT_EQ(r["result"]["stopReason"], "end_turn");
    EXPECT_EQ(r["result"]["usage"]["inputTokens"], 100);
    EXPECT_EQ(r["result"]["usage"]["outputTokens"], 7);

    const auto chunks = updates("agent_message_chunk");
    ASSERT_EQ(chunks.size(), 1u);
    EXPECT_EQ(chunks[0]["content"]["text"], "Hello from GAIA.");
    const size_t chunkAt = indexOf([](const json& m) {
        return m.value("method", "") == "session/update" &&
               m["params"]["update"].value("sessionUpdate", "") == "agent_message_chunk";
    });
    const size_t replyAt = indexOf([id](const json& m) { return m.value("id", json()) == id; });
    EXPECT_LT(chunkAt, replyAt) << "the answer arrives before the turn's end";
    for (const auto& m : outBuf_->all()) {
        if (m.value("method", "") == "session/update") EXPECT_EQ(m["params"]["sessionId"], session);
    }
    const std::string sent = lastUserText(0);
    EXPECT_NE(sent.find("Be brief.\n\nsay hi"), std::string::npos) << sent;
}

TEST_F(GaiacppAcp, AToolStepIsACardThatStartsAndCompletes) {
    const fs::path notes = work_ / "project" / "notes.txt";
    std::ofstream(notes) << "remember the milk";
    mock_.pushResponse(toolCall("file_read", {{"path", notes.string()}}));
    mock_.pushResponse(answer("It says to remember the milk."));
    start();
    const std::string session = newSession();
    const json r = prompt(session, "what do my notes say?");
    ASSERT_TRUE(r.contains("result")) << r.dump();

    const auto calls = updates("tool_call");
    ASSERT_EQ(calls.size(), 1u);
    EXPECT_EQ(calls[0]["kind"], "read");
    EXPECT_EQ(calls[0]["status"], "in_progress");
    EXPECT_EQ(calls[0]["title"], "Reading " + notes.string());
    EXPECT_EQ(calls[0]["rawInput"]["path"], notes.string());
    EXPECT_EQ(calls[0]["locations"][0]["path"], notes.string());
    const auto done = updates("tool_call_update");
    ASSERT_EQ(done.size(), 1u);
    EXPECT_EQ(done[0]["toolCallId"], calls[0]["toolCallId"]);
    EXPECT_EQ(done[0]["status"], "completed");
    EXPECT_TRUE(mentions(done[0]["rawOutput"], "remember the milk"));
    EXPECT_FALSE(done[0]["content"][0]["content"]["text"].get<std::string>().empty());
    for (const auto& m : outBuf_->all()) {
        EXPECT_NE(m.value("method", ""), "session/request_permission") << "a read asks nobody";
    }
}

TEST_F(GaiacppAcp, AnApprovalIsAskedOverRequestPermissionAndAllowRunsTheTool) {
    const fs::path out = work_ / "project" / "out.txt";
    mock_.pushResponse(toolCall("file_write", {{"path", out.string()}, {"content", "hi"}}));
    mock_.pushResponse(answer("Written."));
    start();
    const std::string session = newSession();
    const int id = send("session/prompt", {{"sessionId", session},
                                           {"prompt", json::array({{{"type", "text"}, {"text", "write it"}}})}});
    const json ask = agentRequest("session/request_permission");
    ASSERT_TRUE(ask.is_object());
    const json& p = ask["params"];
    EXPECT_EQ(p["sessionId"], session);
    EXPECT_EQ(p["toolCall"]["kind"], "edit");
    EXPECT_EQ(p["toolCall"]["title"], updates("tool_call").at(0)["title"])
        << "the card's header is the step, and what will be saved goes in its body";
    EXPECT_EQ(p["toolCall"]["title"].get<std::string>().find('\n'), std::string::npos);
    EXPECT_EQ(p["toolCall"]["rawInput"]["path"], out.string());
    EXPECT_TRUE(mentions(p["toolCall"]["content"], "What will be saved")) << p.dump();
    EXPECT_EQ(p["toolCall"]["toolCallId"], updates("tool_call").at(0)["toolCallId"]) << "the card is the step's own";
    std::vector<std::string> kinds;
    for (const auto& o : p["options"]) kinds.push_back(o["kind"]);
    EXPECT_EQ(kinds, (std::vector<std::string>{"allow_once", "allow_always", "reject_once"}));
    EXPECT_FALSE(fs::exists(out)) << "nothing is written before the answer";

    // Open WebUI picks the allow_once option by its id.
    std::string allow;
    for (const auto& o : p["options"]) {
        if (o["kind"] == "allow_once") allow = o["optionId"];
    }
    inBuf_->push(json{{"jsonrpc", "2.0"}, {"id", ask["id"]},
                      {"result", {{"outcome", {{"outcome", "selected"}, {"optionId", allow}}}}}}
                     .dump());
    const json r = response(id);
    ASSERT_TRUE(r.contains("result")) << r.dump();
    EXPECT_EQ(r["result"]["stopReason"], "end_turn");
    EXPECT_TRUE(fs::exists(out));
    EXPECT_EQ(updates("tool_call_update").at(0)["status"], "completed");
}

TEST_F(GaiacppAcp, RejectLeavesTheToolUnrunAndTheStepFailed) {
    const fs::path out = work_ / "project" / "out.txt";
    mock_.pushResponse(toolCall("file_write", {{"path", out.string()}, {"content", "hi"}}));
    mock_.pushResponse(answer("Not written."));
    start();
    const std::string session = newSession();
    const int id = send("session/prompt", {{"sessionId", session},
                                           {"prompt", json::array({{{"type", "text"}, {"text", "write it"}}})}});
    const json ask = agentRequest("session/request_permission");
    ASSERT_TRUE(ask.is_object());
    inBuf_->push(json{{"jsonrpc", "2.0"}, {"id", ask["id"]},
                      {"result", {{"outcome", {{"outcome", "selected"}, {"optionId", "deny"}}}}}}
                     .dump());
    const json r = response(id);
    ASSERT_TRUE(r.contains("result")) << r.dump();
    EXPECT_FALSE(fs::exists(out));
    EXPECT_EQ(updates("tool_call_update").at(0)["status"], "failed");
}

TEST_F(GaiacppAcp, CancelEndsTheTurnAsCancelledAndTheNextTurnRuns) {
    const fs::path out = work_ / "project" / "out.txt";
    mock_.pushResponse(toolCall("file_write", {{"path", out.string()}, {"content", "hi"}}));
    mock_.pushResponse(answer("After the stop."));
    start();
    const std::string session = newSession();
    const int id = send("session/prompt", {{"sessionId", session},
                                           {"prompt", json::array({{{"type", "text"}, {"text", "write it"}}})}});
    ASSERT_TRUE(agentRequest("session/request_permission").is_object());
    notify("session/cancel", {{"sessionId", session}});
    const json r = response(id);
    ASSERT_TRUE(r.contains("result")) << r.dump();
    EXPECT_EQ(r["result"]["stopReason"], "cancelled");
    EXPECT_FALSE(fs::exists(out));
    EXPECT_TRUE(updates("agent_message_chunk").empty());

    const json next = prompt(session, "and now?");
    ASSERT_TRUE(next.contains("result")) << next.dump();
    EXPECT_EQ(next["result"]["stopReason"], "end_turn");
}

TEST_F(GaiacppAcp, ATurnIsSavedAndAResumedSessionRemembersIt) {
    mock_.pushResponse(answer("Noted: your cat is Miso."));
    mock_.pushResponse(answer("Miso."));
    start();
    const std::string session = newSession();
    ASSERT_TRUE(prompt(session, "my cat is called Miso").contains("result"));
    stop();
    ASSERT_TRUE(fs::exists(home_ / "sessions" / (session + ".json"))) << "saved before the turn's answer";

    // Open WebUI starts a new process for the next message and resumes the session in it.
    start();
    initialize();
    const json resumed = call("session/resume", {{"sessionId", session}, {"cwd", project()}, {"mcpServers", json::array()}});
    ASSERT_TRUE(resumed.contains("result")) << resumed.dump();
    EXPECT_FALSE(resumed["result"].contains("sessionId"));
    EXPECT_EQ(resumed["result"]["configOptions"][0]["category"], "model");
    EXPECT_TRUE(updates("user_message_chunk").empty()) << "resume replays nothing";
    ASSERT_TRUE(call("session/set_config_option", {{"sessionId", session}, {"configId", "model"}, {"value", "mock-model"}})
                    .contains("result"));
    ASSERT_TRUE(prompt(session, "what is my cat called?").contains("result"));
    ASSERT_EQ(mock_.receivedBodies().size(), 2u);
    EXPECT_TRUE(mentions(json::parse(mock_.receivedBodies()[1])["messages"], "my cat is called Miso"))
        << "the resumed turn carries the first turn's conversation";
}

// Open WebUI's Stop can end the process mid-turn; the chat's next message still resumes it.
TEST_F(GaiacppAcp, AChatIsSavedWhenItsFirstTurnStarts) {
    const fs::path out = work_ / "project" / "out.txt";
    mock_.pushResponse(toolCall("file_write", {{"path", out.string()}, {"content", "hi"}}));
    start();
    const std::string session = newSession();
    send("session/prompt", {{"sessionId", session}, {"prompt", json::array({{{"type", "text"}, {"text", "write it"}}})}});
    ASSERT_TRUE(agentRequest("session/request_permission").is_object());
    EXPECT_TRUE(fs::exists(home_ / "sessions" / (session + ".json"))) << "saved while the first turn still runs";
}

TEST_F(GaiacppAcp, LoadReplaysTheConversationBeforeAnswering) {
    mock_.pushResponse(answer("Noted."));
    start();
    const std::string session = newSession();
    ASSERT_TRUE(prompt(session, "remember the number 42").contains("result"));
    stop();

    start();
    initialize();
    const int id = send("session/load", {{"sessionId", session}, {"cwd", project()}, {"mcpServers", json::array()}});
    const json loaded = response(id);
    ASSERT_TRUE(loaded.contains("result")) << loaded.dump();
    const auto users = updates("user_message_chunk");
    ASSERT_EQ(users.size(), 1u);
    EXPECT_TRUE(mentions(users[0], "remember the number 42"));
    const auto answers = updates("agent_message_chunk");
    ASSERT_EQ(answers.size(), 1u);
    EXPECT_EQ(answers[0]["content"]["text"], "Noted.");
    const size_t replyAt = indexOf([id](const json& m) { return m.value("id", json()) == id; });
    const size_t lastReplay = indexOf([](const json& m) {
        return m.value("method", "") == "session/update" &&
               m["params"]["update"].value("sessionUpdate", "") == "agent_message_chunk";
    });
    EXPECT_LT(lastReplay, replyAt) << "the history comes before the load's answer";
}

TEST_F(GaiacppAcp, ResumingAnUnknownSessionIsResourceNotFound) {
    start();
    initialize();
    const json r = call("session/resume", {{"sessionId", "no-such-session"}, {"cwd", project()}, {"mcpServers", json::array()}});
    ASSERT_TRUE(r.contains("error")) << r.dump();
    EXPECT_EQ(r["error"]["code"], -32002);
    EXPECT_TRUE(mentions(r["error"]["message"], "no-such-session"));
    EXPECT_EQ(opened_, 0) << "no agent is built for a session that isn't there";

    const json bad = call("session/load", {{"sessionId", "../escape"}, {"cwd", project()}, {"mcpServers", json::array()}});
    ASSERT_TRUE(bad.contains("error")) << bad.dump();
    EXPECT_EQ(bad["error"]["code"], -32602);
}

TEST_F(GaiacppAcp, OneSessionPerProcessAndRequestsNeedIt) {
    start();
    const std::string session = newSession();
    const json second = call("session/new", {{"cwd", project()}, {"mcpServers", json::array()}});
    ASSERT_TRUE(second.contains("error"));
    EXPECT_TRUE(mentions(second["error"]["message"], "already runs session " + session));

    const json other = prompt("someone-else", "hi");
    ASSERT_TRUE(other.contains("error"));
    EXPECT_EQ(other["error"]["code"], -32002);

    const json noFolder = call("session/new", {{"cwd", "relative/path"}, {"mcpServers", json::array()}});
    ASSERT_TRUE(noFolder.contains("error"));

    const json unknown = call("session/set_mode", {{"sessionId", session}, {"modeId", "x"}});
    ASSERT_TRUE(unknown.contains("error"));
    EXPECT_EQ(unknown["error"]["code"], -32601);

    inBuf_->push("{not json");
    const json parse = outBuf_->waitFor([](const json& m) { return m.contains("error") && m["error"]["code"] == -32700; });
    EXPECT_TRUE(parse.is_object());
}

TEST_F(GaiacppAcp, ARelativeOrMissingFolderIsRefusedBeforeAnyAgentIsBuilt) {
    start();
    initialize();
    const json missing = call("session/new", {{"cwd", (work_ / "nope").string()}, {"mcpServers", json::array()}});
    ASSERT_TRUE(missing.contains("error")) << missing.dump();
    EXPECT_EQ(missing["error"]["code"], -32602);
    EXPECT_EQ(opened_, 0);
}

TEST_F(GaiacppAcp, AnAttachedImageIsSavedAndItsPathGoesToTheAgent) {
    mock_.pushResponse(answer("A red dot."));
    start();
    const std::string session = newSession();
    // A 1x1 PNG.
    const std::string png =
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg==";
    const json r = call("session/prompt",
                        {{"sessionId", session},
                         {"prompt", json::array({{{"type", "text"}, {"text", "what is this?"}},
                                                 {{"type", "image"}, {"mimeType", "image/png"}, {"data", png}}})}});
    ASSERT_TRUE(r.contains("result")) << r.dump();
    const std::string sent = lastUserText(0);
    const size_t at = sent.find("saved at: ");
    ASSERT_NE(at, std::string::npos) << sent;
    const fs::path saved = fs::u8path(sent.substr(at + 10));
    EXPECT_TRUE(fs::exists(saved)) << saved;
    EXPECT_EQ(saved.extension(), ".png");

    const json audio = call("session/prompt",
                            {{"sessionId", session},
                             {"prompt", json::array({{{"type", "audio"}, {"mimeType", "audio/wav"}, {"data", "AA=="}}})}});
    ASSERT_TRUE(audio.contains("error"));
    EXPECT_EQ(audio["error"]["code"], -32602);
}

TEST_F(GaiacppAcp, AModelServerThatListsNothingFailsTheSessionLoudly) {
    mock_.setModelsList("not json");
    start();
    initialize();
    const json r = call("session/new", {{"cwd", project()}, {"mcpServers", json::array()}});
    ASSERT_TRUE(r.contains("error")) << r.dump();
    EXPECT_TRUE(mentions(r["error"]["message"], "did not list its models")) << r.dump();
    EXPECT_TRUE(mentions(r["error"]["message"], mock_.baseUrl())) << "names the server it asked";
}
