// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// `gaiacpp acp`, driven the way an Agent Client Protocol client drives it:
// JSON-RPC lines in on a pipe that stays open, responses, session updates and
// permission requests out. Names are checked against
// tests/fixtures/acp/gaiacpp_acp_wire.json.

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
#include <set>
#include <streambuf>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include "../agents/gaiacpp/acp_server.h"
#include "../agents/gaiacpp/gaia_agent.h"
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

// Collects written lines as JSON and lets a test wait, bounded, for one.
class MessageSink : public std::streambuf {
public:
    std::vector<json> messages() {
        std::lock_guard<std::mutex> lock(m_);
        return messages_;
    }
    // The nth message `match` accepts (1-based), or null after kWait.
    json wait(const std::function<bool(const json&)>& match, size_t nth = 1) {
        json found;
        std::unique_lock<std::mutex> lock(m_);
        cv_.wait_for(lock, kWait, [&] {
            size_t seen = 0;
            for (const auto& message : messages_) {
                if (match(message) && ++seen == nth) {
                    found = message;
                    return true;
                }
            }
            return false;
        });
        return found;
    }

protected:
    int_type overflow(int_type c) override {
        if (c == traits_type::eof()) return c;
        std::lock_guard<std::mutex> lock(m_);
        if (c == '\n') {
            messages_.push_back(json::parse(line_, nullptr, false));
            line_.clear();
            cv_.notify_all();
        } else {
            line_.push_back(static_cast<char>(c));
        }
        return c;
    }

private:
    std::mutex m_;
    std::condition_variable cv_;
    std::string line_;
    std::vector<json> messages_;
};

json wireFixture() {
    std::ifstream in(std::string(GAIA_REPO_FIXTURES_DIR) + "/acp/gaiacpp_acp_wire.json");
    return json::parse(in);
}

std::set<std::string> names(const json& list) {
    std::set<std::string> out;
    for (const auto& name : list) out.insert(name.get<std::string>());
    return out;
}

json textPrompt(const std::string& text) {
    json blocks = json::array();
    blocks.push_back({{"type", "text"}, {"text", text}});
    return blocks;
}

// What the session's agent was sent, and the way to speak as that agent.
struct Wire {
    std::mutex m;
    std::condition_variable cv;
    std::vector<json> sent;
    AcpEventSink sink;
};

class FakeBackend : public AcpBackend {
public:
    FakeBackend(std::shared_ptr<Wire> wire, json models, bool modelsFail)
        : wire_(std::move(wire)), models_(std::move(models)), modelsFail_(modelsFail) {}

    void send(const json& message) override {
        std::lock_guard<std::mutex> lock(wire_->m);
        wire_->sent.push_back(message);
        wire_->cv.notify_all();
    }
    json models() override {
        if (modelsFail_) throw std::runtime_error("connection refused");
        return models_;
    }

private:
    std::shared_ptr<Wire> wire_;
    json models_;
    bool modelsFail_;
};

// The parts every ACP test shares: the client's side of the pipe.
class AcpClient : public ::testing::Test {
protected:
    PipeBuf inBuf_;
    MessageSink outBuf_;
    MessageSink logBuf_;
    std::istream in_{&inBuf_};
    std::ostream out_{&outBuf_};
    std::ostream log_{&logBuf_};
    std::unique_ptr<AcpServer> server_;
    std::thread thread_;
    int nextId_ = 0;
    std::string sessionId_;

    void serve(AcpBackendFactory factory) {
        AcpOptions options;
        options.agentVersion = "9.9.9";
        options.log = &log_;
        options.startTimeout = std::chrono::seconds(20);
        server_ = std::make_unique<AcpServer>(in_, out_, std::move(factory), options);
        thread_ = std::thread([this] { server_->run(); });
    }

    int request(const std::string& method, const json& params = json::object()) {
        const int id = ++nextId_;
        inBuf_.push(json{{"jsonrpc", "2.0"}, {"id", id}, {"method", method}, {"params", params}}.dump());
        return id;
    }
    void notify(const std::string& method, const json& params) {
        inBuf_.push(json{{"jsonrpc", "2.0"}, {"method", method}, {"params", params}}.dump());
    }
    void reply(const json& id, const json& result) {
        inBuf_.push(json{{"jsonrpc", "2.0"}, {"id", id}, {"result", result}}.dump());
    }

    // The reply to request `id`, or null after kWait.
    json response(int id) {
        return outBuf_.wait([&](const json& m) {
            return m.is_object() && !m.contains("method") && m.contains("id") && m["id"] == id;
        });
    }
    json result(int id) {
        const json reply = response(id);
        EXPECT_TRUE(reply.is_object() && reply.contains("result")) << reply.dump();
        return reply.is_object() && reply.contains("result") ? reply["result"] : json();
    }
    json error(int id) {
        const json reply = response(id);
        EXPECT_TRUE(reply.is_object() && reply.contains("error")) << reply.dump();
        return reply.is_object() && reply.contains("error") ? reply["error"] : json();
    }

    // The nth session update of that kind, or null after kWait.
    json update(const std::string& kind, size_t nth = 1) {
        const json message = outBuf_.wait([&](const json& m) {
            return m.is_object() && m.value("method", "") == "session/update" &&
                   m["params"]["update"].value("sessionUpdate", "") == kind;
        }, nth);
        return message.is_object() ? message["params"]["update"] : json();
    }
    std::vector<json> updates() {
        std::vector<json> out;
        for (const auto& m : outBuf_.messages()) {
            if (m.is_object() && m.value("method", "") == "session/update") out.push_back(m["params"]["update"]);
        }
        return out;
    }
    json permissionRequest(size_t nth = 1) {
        return outBuf_.wait([](const json& m) {
            return m.is_object() && m.value("method", "") == "session/request_permission";
        }, nth);
    }

    json newSession(const json& params) {
        result(request("initialize", {{"protocolVersion", 1}}));
        const json session = result(request("session/new", params));
        sessionId_ = session.is_object() ? session.value("sessionId", "") : "";
        return session;
    }
    int prompt(const std::string& text) {
        return request("session/prompt", {{"sessionId", sessionId_}, {"prompt", textPrompt(text)}});
    }

    void shutDown() {
        inBuf_.close();
        if (thread_.joinable()) thread_.join();
        server_.reset();
    }
};

// The translation alone: the session's agent is a recording stand-in.
class AcpBridge : public AcpClient {
protected:
    std::shared_ptr<Wire> wire_ = std::make_shared<Wire>();
    json models_ = json::array({"alpha", "beta"});
    std::string startModel_ = "alpha";
    bool modelsFail_ = false;
    AcpSessionRequest asked_;
    std::string absolute_ = fs::temp_directory_path().string();

    void start() {
        serve([this](const AcpSessionRequest& request, AcpEventSink sink) -> std::unique_ptr<AcpBackend> {
            asked_ = request;
            wire_->sink = sink;
            if (!startModel_.empty()) sink({{"type", "status"}, {"message", ""}, {"model_id", startModel_}});
            return std::make_unique<FakeBackend>(wire_, models_, modelsFail_);
        });
    }
    json open() {
        start();
        return newSession({{"cwd", absolute_}, {"mcpServers", json::array()}});
    }

    // Speak as the session's agent.
    void emit(const json& event) { wire_->sink(event); }

    // The first message the agent was sent that `match` accepts, or null after kWait.
    json sent(const std::function<bool(const json&)>& match) {
        json found;
        std::unique_lock<std::mutex> lock(wire_->m);
        wire_->cv.wait_for(lock, kWait, [&] {
            for (const auto& message : wire_->sent) {
                if (match(message)) {
                    found = message;
                    return true;
                }
            }
            return false;
        });
        return found;
    }
    json sentQuery() {
        return sent([](const json& m) { return m.contains("gaia_query"); });
    }
    json sentControl(const std::string& verb) {
        return sent([&](const json& m) { return m.value("gaia_control", "") == verb; });
    }

    void TearDown() override { shutDown(); }
};

}  // namespace

// ---- the contract ----

TEST(AcpContract, TheServerAnswersWhatTheFixtureLists) {
    const json wire = wireFixture();
    EXPECT_EQ(wire["protocol_version"], AcpServer::kProtocolVersion);
    const auto& methods = AcpServer::methods();
    EXPECT_EQ(std::set<std::string>(methods.begin(), methods.end()), names(wire["methods"]));
    const auto& kinds = AcpServer::updateKinds();
    EXPECT_EQ(std::set<std::string>(kinds.begin(), kinds.end()), names(wire["session_updates"]));
}

TEST(AcpContract, EveryToolKindIsOneTheProtocolHas) {
    const std::set<std::string> known = names(wireFixture()["tool_kinds"]);
    for (const char* tool : {"file_read", "file_write", "file_edit", "file_search", "web_fetch", "web_search",
                             "shell", "bash", "delete_file", "move_file", "remember", "mcp_files_list"}) {
        EXPECT_TRUE(known.count(acpToolKind(tool))) << tool << " -> " << acpToolKind(tool);
    }
    EXPECT_EQ(acpToolKind("file_read"), "read");
    EXPECT_EQ(acpToolKind("file_write"), "edit");
    EXPECT_EQ(acpToolKind("web_search"), "search");
    EXPECT_EQ(acpToolKind("anything", "execute"), "execute") << "an approval's risk decides when it is known";
    EXPECT_EQ(acpToolKind("anything", "write"), "edit");
    EXPECT_EQ(acpToolKind("remember"), "other");
}

TEST(AcpContract, APromptIsItsTextAndItsLinkedResources) {
    json blocks = textPrompt("Summarise this");
    blocks.push_back({{"type", "resource_link"}, {"uri", "file:///tmp/a.txt"}, {"name", "a.txt"}});
    blocks.push_back({{"type", "resource"}, {"resource", {{"uri", "file:///tmp/b.txt"}, {"text", "b's text"}}}});
    EXPECT_EQ(acpPromptText(blocks),
              "Summarise this\n\n[a.txt](file:///tmp/a.txt)\n\nfile:///tmp/b.txt:\nb's text");
}

// Open WebUI sends the chat's system prompt this way, ahead of the user's message.
TEST(AcpContract, TextForTheAssistantAloneIsLabelledAsTheAppsInstructions) {
    json blocks = json::array();
    blocks.push_back({{"type", "text"}, {"text", "Answer in French."},
                      {"annotations", {{"audience", json::array({"assistant"})}}}});
    blocks.push_back({{"type", "text"}, {"text", "What is the capital of Italy?"}});
    EXPECT_EQ(acpPromptText(blocks),
              "Instructions from the app for this chat:\nAnswer in French.\n\n"
              "The user's message:\nWhat is the capital of Italy?");

    // Text for the user too is part of the message, and blank instructions add nothing.
    json shared = textPrompt("hi");
    shared[0]["annotations"] = {{"audience", json::array({"user", "assistant"})}};
    EXPECT_EQ(acpPromptText(shared), "hi");
    json blank = textPrompt("hi");
    blank.push_back({{"type", "text"}, {"text", "  "}, {"annotations", {{"audience", json::array({"assistant"})}}}});
    EXPECT_EQ(acpPromptText(blank), "hi");

    json onlyInstructions = json::array();
    onlyInstructions.push_back({{"type", "text"}, {"text", "Be brief."},
                                {"annotations", {{"audience", json::array({"assistant"})}}}});
    EXPECT_THROW(acpPromptText(onlyInstructions), std::invalid_argument) << "nothing from the user to answer";
}

TEST(AcpContract, UsageIsReportedInAcpsNames) {
    EXPECT_EQ(acpUsage({{"steps", 2}, {"input_tokens", 200}, {"tokens", 20}, {"cached_tokens", 50}}),
              json({{"inputTokens", 200}, {"outputTokens", 20}, {"totalTokens", 220}, {"cachedReadTokens", 50}}));
    EXPECT_EQ(acpUsage({{"input_tokens", 10}}),
              json({{"inputTokens", 10}, {"outputTokens", 0}, {"totalTokens", 10}}))
        << "a zero count the final left out is zero, and no cached count is sent";
}

TEST(AcpContract, APromptGaiacppCannotReadIsRefusedAndSaysWhy) {
    json image = json::array();
    image.push_back({{"type", "image"}, {"data", "AAAA"}, {"mimeType", "image/png"}});
    EXPECT_THROW(acpPromptText(image), std::invalid_argument);
    json binary = json::array();
    binary.push_back({{"type", "resource"}, {"resource", {{"uri", "file:///x.bin"}, {"blob", "AAAA"}}}});
    EXPECT_THROW(acpPromptText(binary), std::invalid_argument);
    EXPECT_THROW(acpPromptText(textPrompt("  \n")), std::invalid_argument) << "nothing to answer";
    EXPECT_THROW(acpPromptText(json::object()), std::invalid_argument);
}

TEST(AcpContract, SessionMcpServersBecomeMcpJsonEntries) {
    json servers = json::array();
    json env = json::array();
    env.push_back({{"name", "TOKEN"}, {"value", "t"}});
    servers.push_back({{"name", "files"}, {"command", "/bin/files"}, {"args", json::array({"--stdio"})}, {"env", env}});
    json headers = json::array();
    headers.push_back({{"name", "Authorization"}, {"value", "Bearer k"}});
    servers.push_back({{"type", "http"}, {"name", "open-webui"}, {"url", "http://127.0.0.1:9/mcp"}, {"headers", headers}});
    servers[0]["timeout"] = 60;
    servers[1]["timeout"] = 15;
    const json out = acpMcpServers(servers);
    EXPECT_EQ(out["files"]["timeout"], 60);
    EXPECT_EQ(out["open-webui"]["timeout"], 15);
    EXPECT_EQ(out["files"]["command"], "/bin/files");
    EXPECT_EQ(out["files"]["args"], json::array({"--stdio"}));
    EXPECT_EQ(out["files"]["env"]["TOKEN"], "t");
    EXPECT_EQ(out["open-webui"]["type"], "http");
    EXPECT_EQ(out["open-webui"]["url"], "http://127.0.0.1:9/mcp");
    EXPECT_EQ(out["open-webui"]["headers"]["Authorization"], "Bearer k");
    EXPECT_TRUE(acpMcpServers(json()).empty());
}

TEST(AcpContract, AnMcpServerGaiacppCannotConnectIsRefused) {
    json sse = json::array();
    sse.push_back({{"type", "sse"}, {"name", "old"}, {"url", "http://127.0.0.1:9/sse"}});
    EXPECT_THROW(acpMcpServers(sse), std::invalid_argument);
    json twice = json::array();
    twice.push_back({{"name", "a"}, {"command", "x"}});
    twice.push_back({{"name", "a"}, {"command", "y"}});
    EXPECT_THROW(acpMcpServers(twice), std::invalid_argument);
    EXPECT_THROW(acpMcpServers(json::object()), std::invalid_argument);
}

// ---- the handshake ----

TEST_F(AcpBridge, InitializeAnswersVersionOneAndWhatItSupports) {
    start();
    const json hello = result(request("initialize", {{"protocolVersion", 1}}));
    ASSERT_TRUE(hello.is_object());
    EXPECT_EQ(hello["protocolVersion"], 1);
    EXPECT_EQ(hello["agentInfo"]["name"], "gaiacpp");
    EXPECT_EQ(hello["agentInfo"]["version"], "9.9.9");
    EXPECT_EQ(hello["agentCapabilities"]["loadSession"], false);
    EXPECT_EQ(hello["agentCapabilities"]["promptCapabilities"]["image"], false);
    EXPECT_EQ(hello["agentCapabilities"]["mcpCapabilities"]["http"], true);
    EXPECT_EQ(hello["agentCapabilities"]["mcpCapabilities"]["sse"], false);
    EXPECT_TRUE(hello["authMethods"].empty());
}

TEST_F(AcpBridge, ARequestBeforeInitializeIsRefused) {
    start();
    const json refused = error(request("session/new", {{"cwd", absolute_}}));
    ASSERT_TRUE(refused.is_object());
    EXPECT_EQ(refused["code"], -32600);
    EXPECT_NE(refused["message"].get<std::string>().find("initialize"), std::string::npos);
}

TEST_F(AcpBridge, ALineThatIsNotJsonGetsAParseError) {
    start();
    inBuf_.push("{not json");
    const json reply = outBuf_.wait([](const json& m) { return m.is_object() && m.contains("error"); });
    ASSERT_TRUE(reply.is_object());
    EXPECT_EQ(reply["error"]["code"], -32700);
    EXPECT_TRUE(reply["id"].is_null());
}

TEST_F(AcpBridge, AnUnknownMethodIsNamedInItsError) {
    start();
    result(request("initialize"));
    const json refused = error(request("session/fly"));
    EXPECT_EQ(refused["code"], -32601);
    EXPECT_NE(refused["message"].get<std::string>().find("session/fly"), std::string::npos);
    EXPECT_EQ(error(request("session/load", {{"sessionId", "x"}}))["code"], -32601);
}

// ---- sessions and models ----

TEST_F(AcpBridge, ANewSessionListsItsModelsBothWaysClientsReadThem) {
    const json session = open();
    ASSERT_TRUE(session.is_object());
    EXPECT_FALSE(sessionId_.empty());
    EXPECT_EQ(asked_.cwd, absolute_);

    const json option = session["configOptions"][0];
    EXPECT_EQ(option["id"], "model");
    EXPECT_EQ(option["category"], "model");
    EXPECT_EQ(option["type"], "select");
    EXPECT_EQ(option["currentValue"], "alpha");
    ASSERT_EQ(option["options"].size(), 2u);
    EXPECT_EQ(option["options"][1]["value"], "beta");

    EXPECT_EQ(session["models"]["currentModelId"], "alpha");
    ASSERT_EQ(session["models"]["availableModels"].size(), 2u);
    EXPECT_EQ(session["models"]["availableModels"][0]["modelId"], "alpha");
}

TEST_F(AcpBridge, TheRunningModelIsAChoiceEvenWhenTheServerDoesNotListIt) {
    startModel_ = "user.gamma";
    const json session = open();
    const json choices = session["configOptions"][0]["options"];
    ASSERT_EQ(choices.size(), 3u);
    EXPECT_EQ(choices[0]["value"], "user.gamma");
    EXPECT_EQ(session["configOptions"][0]["currentValue"], "user.gamma");
}

TEST_F(AcpBridge, ASessionWhoseModelServerListsNothingFailsAndSaysWhatToDo) {
    modelsFail_ = true;
    start();
    result(request("initialize"));
    const json refused = error(request("session/new", {{"cwd", absolute_}}));
    ASSERT_TRUE(refused.is_object());
    const std::string message = refused["message"];
    EXPECT_NE(message.find("did not list its models"), std::string::npos) << message;
    EXPECT_NE(message.find("connection refused"), std::string::npos) << message;
    EXPECT_NE(message.find("--base-url"), std::string::npos) << message;
}

TEST_F(AcpBridge, ASessionNeedsAnAbsoluteFolder) {
    start();
    result(request("initialize"));
    EXPECT_EQ(error(request("session/new", {{"cwd", "relative/folder"}}))["code"], -32602);
    EXPECT_EQ(error(request("session/new", json::object()))["code"], -32602);
}

TEST_F(AcpBridge, TheSessionsMcpServersReachTheAgentInMcpJsonShape) {
    start();
    json servers = json::array();
    servers.push_back({{"name", "tools"}, {"command", "tool-server"}, {"args", json::array()}});
    newSession({{"cwd", absolute_}, {"mcpServers", servers}});
    EXPECT_EQ(asked_.mcpServers["tools"]["command"], "tool-server");
}

TEST_F(AcpBridge, ASessionsSystemPromptGoesWithEveryPromptAsTheAppsInstructions) {
    start();
    json content = json::array();
    content.push_back({{"type", "text"}, {"text", "Answer in French."}});
    newSession({{"cwd", absolute_},
                {"mcpServers", json::array()},
                {"systemPrompt", {{"mode", "append"}, {"content", content}}}});
    prompt("hi");
    EXPECT_EQ(sentQuery()["gaia_query"],
              "Instructions from the app for this chat:\nAnswer in French.\n\nThe user's message:\nhi");
}

TEST_F(AcpBridge, InitializeAdvertisesTheSystemPromptAndNothingItCannotTake) {
    start();
    const json caps = result(request("initialize", {{"protocolVersion", 1}}))["agentCapabilities"];
    ASSERT_TRUE(caps.contains("sessionCapabilities"));
    EXPECT_TRUE(caps["sessionCapabilities"]["systemPrompt"].is_object());
    EXPECT_FALSE(caps["sessionCapabilities"].contains("additionalDirectories"));
    EXPECT_FALSE(caps["sessionCapabilities"].contains("options"));
    EXPECT_FALSE(caps["sessionCapabilities"].contains("delete")) << "Open Terminal would call session/delete";
}

TEST_F(AcpBridge, NewSessionFieldsItCannotHonourAreRefusedNotIgnored) {
    start();
    result(request("initialize"));
    const json override_ = {{"mode", "override"}, {"content", json::array({{{"type", "text"}, {"text", "x"}}})}};
    const json refused = error(request("session/new", {{"cwd", absolute_}, {"systemPrompt", override_}}));
    ASSERT_TRUE(refused.is_object());
    EXPECT_EQ(refused["code"], -32602);
    EXPECT_NE(refused["message"].get<std::string>().find("append"), std::string::npos) << refused.dump();

    const json dirs = error(request("session/new", {{"cwd", absolute_}, {"additionalDirectories", json::array({absolute_})}}));
    EXPECT_EQ(dirs["code"], -32602);
    EXPECT_NE(dirs["message"].get<std::string>().find("additionalDirectories"), std::string::npos);

    json initial = json::array();
    initial.push_back({{"configId", "model"}, {"value", "beta"}});
    const json opts = error(request("session/new", {{"cwd", absolute_}, {"configOptions", initial}}));
    EXPECT_EQ(opts["code"], -32602);
    EXPECT_NE(opts["message"].get<std::string>().find("set_config_option"), std::string::npos);

    // Empty lists ask for nothing, so they are fine.
    const json fine = result(request("session/new", {{"cwd", absolute_},
                                                     {"additionalDirectories", json::array()},
                                                     {"configOptions", json::array()}}));
    EXPECT_TRUE(fine.is_object() && fine.contains("sessionId")) << fine.dump();
}

TEST(AcpContract, ASystemPromptIsTextInAppendModeOnly) {
    EXPECT_EQ(acpSystemPrompt(json()), "");
    json two = json::array();
    two.push_back({{"type", "text"}, {"text", "One."}});
    two.push_back({{"type", "text"}, {"text", "Two."}});
    EXPECT_EQ(acpSystemPrompt({{"mode", "append"}, {"content", two}}), "One.\n\nTwo.");
    EXPECT_THROW(acpSystemPrompt({{"mode", "append"}, {"content", json::array()}}), std::invalid_argument);
    EXPECT_THROW(acpSystemPrompt({{"content", two}}), std::invalid_argument) << "mode is required";
    json image = json::array();
    image.push_back({{"type", "image"}, {"data", "AAAA"}, {"mimeType", "image/png"}});
    EXPECT_THROW(acpSystemPrompt({{"mode", "append"}, {"content", image}}), std::invalid_argument);
    // The session's instructions and the prompt's own come first, in that order.
    json blocks = textPrompt("hi");
    blocks.push_back({{"type", "text"}, {"text", "Be brief."}, {"annotations", {{"audience", json::array({"assistant"})}}}});
    EXPECT_EQ(acpPromptText(blocks, "Answer in French."),
              "Instructions from the app for this chat:\nAnswer in French.\n\nBe brief.\n\nThe user's message:\nhi");
}

TEST_F(AcpBridge, SwitchingTheModelRunsTheModelCommandAndAnswersWithTheNewChoice) {
    open();
    const int id = request("session/set_config_option",
                           {{"sessionId", sessionId_}, {"configId", "model"}, {"value", "beta"}});
    EXPECT_EQ(sentQuery()["gaia_query"], "/model beta");
    emit({{"type", "status"}, {"message", ""}, {"model_id", "beta"}});
    emit({{"type", "final"}, {"answer", "Switched to **beta** (runs on this PC)."}});
    const json switched = result(id);
    EXPECT_EQ(switched["configOptions"][0]["currentValue"], "beta");
    EXPECT_TRUE(updates().empty()) << "the switch is the reply, not a chat message";
}

TEST_F(AcpBridge, TheOlderSetModelRequestSwitchesTooAndAnswersEmpty) {
    open();
    const int id = request("session/set_model", {{"sessionId", sessionId_}, {"modelId", "beta"}});
    EXPECT_EQ(sentQuery()["gaia_query"], "/model beta");
    emit({{"type", "status"}, {"message", ""}, {"model_id", "beta"}});
    emit({{"type", "final"}, {"answer", "Switched."}});
    EXPECT_TRUE(result(id).empty());
}

TEST_F(AcpBridge, AModelTheServerCannotRunIsAnErrorAndTheModelStays) {
    open();
    const int id = request("session/set_config_option",
                           {{"sessionId", sessionId_}, {"configId", "model"}, {"value", "nope"}});
    ASSERT_TRUE(sentQuery().is_object());
    emit({{"type", "error"}, {"detail", "Unknown model 'nope'. Models this server can run now: alpha, beta."}});
    const json refused = error(id);
    EXPECT_EQ(refused["code"], -32602);
    EXPECT_NE(refused["message"].get<std::string>().find("Unknown model 'nope'"), std::string::npos);

    // The session is free again, and still on its model.
    const int again = request("session/set_config_option",
                              {{"sessionId", sessionId_}, {"configId", "theme"}, {"value", "dark"}});
    EXPECT_NE(error(again)["message"].get<std::string>().find("'model'"), std::string::npos);
}

TEST_F(AcpBridge, AModelIdWithASpaceNeverReachesTheAgent) {
    open();
    const int id = request("session/set_model", {{"sessionId", sessionId_}, {"modelId", "beta\n/model x"}});
    EXPECT_EQ(error(id)["code"], -32602);
    std::lock_guard<std::mutex> lock(wire_->m);
    EXPECT_TRUE(wire_->sent.empty());
}

// ---- turns ----

TEST_F(AcpBridge, AStreamedAnswerArrivesAsChunksAndEndsTheTurn) {
    open();
    const int id = prompt("hi");
    EXPECT_EQ(sentQuery()["gaia_query"], "hi");
    emit({{"type", "token"}, {"delta", "Hel"}});
    emit({{"type", "token"}, {"delta", "lo."}});
    emit({{"type", "final"}, {"answer", "Hello."}});
    EXPECT_EQ(result(id)["stopReason"], "end_turn");

    const auto all = updates();
    ASSERT_EQ(all.size(), 2u) << "the final's copy of a streamed answer is not sent again";
    EXPECT_EQ(all[0]["sessionUpdate"], "agent_message_chunk");
    EXPECT_EQ(all[0]["content"]["type"], "text");
    EXPECT_EQ(all[0]["content"]["text"], "Hel");
    EXPECT_EQ(all[1]["content"]["text"], "lo.");
}

TEST_F(AcpBridge, TheModelsReasoningArrivesAsThoughtsApartFromTheAnswer) {
    open();
    const int id = prompt("hi");
    ASSERT_TRUE(sentQuery().is_object());
    emit({{"type", "reasoning"}, {"delta", "The user greets me."}});
    emit({{"type", "reasoning"}, {"delta", ""}});
    emit({{"type", "final"}, {"answer", "Hello."}});
    EXPECT_EQ(result(id)["stopReason"], "end_turn");
    const auto all = updates();
    ASSERT_EQ(all.size(), 2u) << "an empty piece is not sent, and thoughts don't count as a streamed answer";
    EXPECT_EQ(all[0]["sessionUpdate"], "agent_thought_chunk");
    EXPECT_EQ(all[0]["content"]["text"], "The user greets me.");
    EXPECT_EQ(all[1]["sessionUpdate"], "agent_message_chunk");
    EXPECT_EQ(all[1]["content"]["text"], "Hello.");
}

TEST_F(AcpBridge, AnAnswerThatWasNotStreamedArrivesWhole) {
    open();
    const int id = prompt("hi");
    ASSERT_TRUE(sentQuery().is_object());
    emit({{"type", "final"}, {"answer", "Hello."}});
    EXPECT_EQ(result(id)["stopReason"], "end_turn");
    const auto all = updates();
    ASSERT_EQ(all.size(), 1u);
    EXPECT_EQ(all[0]["content"]["text"], "Hello.");
}

TEST_F(AcpBridge, EveryUpdateNamesItsSessionAndAKindTheFixtureLists) {
    open();
    const int id = prompt("read it");
    ASSERT_TRUE(sentQuery().is_object());
    emit({{"type", "tool_call"}, {"tool", "file_read"}, {"args", {{"path", "a.txt"}}}});
    emit({{"type", "tool_result"}, {"tool", "file_read"}, {"data", {{"status", "success"}}}, {"preview", "1 line"}});
    emit({{"type", "token"}, {"delta", "Done."}});
    emit({{"type", "final"}, {"answer", "Done."}});
    ASSERT_TRUE(result(id).is_object());
    const json wire = wireFixture();
    const std::set<std::string> kinds = names(wire["session_updates"]);
    const std::set<std::string> statuses = names(wire["tool_statuses"]);
    size_t seen = 0;
    for (const auto& m : outBuf_.messages()) {
        if (!m.is_object() || m.value("method", "") != "session/update") continue;
        ++seen;
        EXPECT_EQ(m["jsonrpc"], "2.0");
        EXPECT_FALSE(m.contains("id")) << "an update is a notification";
        EXPECT_EQ(m["params"]["sessionId"], sessionId_);
        const json& change = m["params"]["update"];
        EXPECT_TRUE(kinds.count(change.value("sessionUpdate", ""))) << change.dump();
        if (change.contains("status")) EXPECT_TRUE(statuses.count(change["status"].get<std::string>()));
    }
    EXPECT_EQ(seen, 3u);
}

TEST_F(AcpBridge, AToolCallAndItsResultShareOneId) {
    open();
    const int id = prompt("read it");
    ASSERT_TRUE(sentQuery().is_object());
    emit({{"type", "tool_call"}, {"tool", "file_read"}, {"args", {{"path", "a.txt"}}}, {"narration", "Reading a.txt"}});
    emit({{"type", "tool_result"}, {"tool", "file_read"}, {"data", {{"status", "success"}, {"content", "milk"}}},
          {"preview", "1 line"}});
    emit({{"type", "final"}, {"answer", "It says milk."}});
    ASSERT_TRUE(result(id).is_object());

    const json call = update("tool_call");
    const json done = update("tool_call_update");
    ASSERT_TRUE(call.is_object());
    ASSERT_TRUE(done.is_object());
    EXPECT_EQ(call["title"], "Reading a.txt");
    EXPECT_EQ(call["kind"], "read");
    EXPECT_EQ(call["status"], "in_progress");
    EXPECT_EQ(call["rawInput"]["path"], "a.txt");
    EXPECT_EQ(done["toolCallId"], call["toolCallId"]);
    EXPECT_EQ(done["status"], "completed");
    EXPECT_EQ(done["rawOutput"]["content"], "milk");
    EXPECT_EQ(done["content"][0]["type"], "content");
    EXPECT_EQ(done["content"][0]["content"]["text"], "1 line");
}

TEST_F(AcpBridge, AToolThatFailedIsMarkedFailed) {
    open();
    const int id = prompt("read it");
    ASSERT_TRUE(sentQuery().is_object());
    emit({{"type", "tool_call"}, {"tool", "file_read"}, {"args", json::object()}});
    emit({{"type", "tool_result"}, {"tool", "file_read"}, {"data", {{"status", "error"}, {"error", "no such file"}}}});
    emit({{"type", "final"}, {"answer", "It isn't there."}});
    ASSERT_TRUE(result(id).is_object());
    EXPECT_EQ(update("tool_call_update")["status"], "failed");
}

TEST_F(AcpBridge, ATurnTheModelServerCouldNotAnswerFailsThePromptWithItsReason) {
    open();
    const int id = prompt("hi");
    ASSERT_TRUE(sentQuery().is_object());
    emit({{"type", "error"}, {"detail", "The model server did not answer."}});
    const json failed = error(id);
    EXPECT_EQ(failed["code"], -32603);
    EXPECT_EQ(failed["message"], "The model server did not answer.");
    EXPECT_FALSE(server_->busy());
}

TEST_F(AcpBridge, ASecondPromptWhileOneRunsIsRefused) {
    open();
    const int first = prompt("one");
    ASSERT_TRUE(sentQuery().is_object());
    EXPECT_TRUE(server_->busy());
    const json refused = error(prompt("two"));
    EXPECT_NE(refused["message"].get<std::string>().find("still answering"), std::string::npos);
    emit({{"type", "final"}, {"answer", "One."}});
    EXPECT_EQ(result(first)["stopReason"], "end_turn");
}

TEST_F(AcpBridge, APromptForAnUnknownSessionIsRefused) {
    open();
    const int id = request("session/prompt", {{"sessionId", "nope"}, {"prompt", textPrompt("hi")}});
    EXPECT_NE(error(id)["message"].get<std::string>().find("No session 'nope'"), std::string::npos);
}

TEST_F(AcpBridge, CancelStopsTheTurnWhichEndsAsCancelled) {
    open();
    const int id = prompt("write a long story");
    ASSERT_TRUE(sentQuery().is_object());
    emit({{"type", "token"}, {"delta", "Once"}});
    notify("session/cancel", {{"sessionId", sessionId_}});
    ASSERT_TRUE(sentControl("cancel").is_object());
    emit({{"type", "final"}, {"answer", ""}});
    EXPECT_EQ(result(id)["stopReason"], "cancelled");
}

TEST_F(AcpBridge, AModelCommandTypedAsAPromptMovesTheClientsPicker) {
    open();
    const int id = prompt("/model beta");
    ASSERT_TRUE(sentQuery().is_object());
    emit({{"type", "status"}, {"message", ""}, {"model_id", "beta"}});
    emit({{"type", "final"}, {"answer", "Switched to **beta**."}});
    ASSERT_TRUE(result(id).is_object());
    const json moved = update("config_option_update");
    ASSERT_TRUE(moved.is_object());
    EXPECT_EQ(moved["configOptions"][0]["currentValue"], "beta");
}

// ---- approvals ----

TEST_F(AcpBridge, AnApprovalIsAPermissionRequestAndItsAnswerGoesBackToTheAgent) {
    open();
    const int id = prompt("write it");
    ASSERT_TRUE(sentQuery().is_object());
    emit({{"type", "needs_confirmation"}, {"run_id", "run-1"}, {"action", "file_write"},
          {"summary", "/tmp/out.txt\n\nWhat will be saved:\n    hi"}, {"confirm_id", "c-1"}, {"risk", "write"},
          {"always_scope", "file_write in /tmp"}});

    const json asked = permissionRequest();
    ASSERT_TRUE(asked.is_object());
    EXPECT_TRUE(asked.contains("id")) << "a request, so the client answers it";
    EXPECT_EQ(asked["params"]["sessionId"], sessionId_);
    const json card = update("tool_call");
    ASSERT_TRUE(card.is_object()) << "the call is shown before permission is asked for it";
    EXPECT_EQ(card["status"], "pending");
    EXPECT_EQ(card["kind"], "edit");
    EXPECT_EQ(card["title"], "/tmp/out.txt");
    EXPECT_EQ(asked["params"]["toolCall"]["toolCallId"], card["toolCallId"]);
    EXPECT_NE(asked["params"]["toolCall"]["content"][0]["content"]["text"].get<std::string>().find("hi"),
              std::string::npos);

    const json wire = wireFixture();
    const json& options = asked["params"]["options"];
    ASSERT_EQ(options.size(), 3u);
    for (const auto& option : options) {
        const std::string optionId = option["optionId"];
        ASSERT_TRUE(wire["permission_options"].contains(optionId)) << optionId;
        EXPECT_EQ(option["kind"], wire["permission_options"][optionId]);
    }
    EXPECT_EQ(options[1]["name"], "Always allow file_write in /tmp");

    reply(asked["id"], {{"outcome", {{"outcome", "selected"}, {"optionId", "always"}}}});
    const json decision = sentControl("tool_decision");
    ASSERT_TRUE(decision.is_object());
    EXPECT_EQ(decision["decision"], "always");
    EXPECT_EQ(decision["confirm_id"], "c-1");

    // The approved call runs under the id the card had.
    emit({{"type", "tool_call"}, {"tool", "file_write"}, {"args", {{"path", "/tmp/out.txt"}}}});
    emit({{"type", "tool_result"}, {"tool", "file_write"}, {"data", {{"status", "success"}}}});
    emit({{"type", "final"}, {"answer", "Written."}});
    ASSERT_TRUE(result(id).is_object());
    const json running = update("tool_call_update", 1);
    const json done = update("tool_call_update", 2);
    EXPECT_EQ(running["toolCallId"], card["toolCallId"]);
    EXPECT_EQ(running["status"], "in_progress");
    EXPECT_EQ(done["toolCallId"], card["toolCallId"]);
    EXPECT_EQ(done["status"], "completed");
}

TEST_F(AcpBridge, AlwaysIsOfferedOnlyWhereTheAgentOffersIt) {
    open();
    prompt("run it");
    ASSERT_TRUE(sentQuery().is_object());
    emit({{"type", "needs_confirmation"}, {"action", "shell"}, {"summary", "python tool.py"}, {"confirm_id", "c-2"},
          {"risk", "execute"}});
    const json asked = permissionRequest();
    ASSERT_TRUE(asked.is_object());
    ASSERT_EQ(asked["params"]["options"].size(), 2u);
    EXPECT_EQ(asked["params"]["options"][0]["kind"], "allow_once");
    EXPECT_EQ(asked["params"]["options"][1]["kind"], "reject_once");
    emit({{"type", "final"}, {"answer", ""}});
}

TEST_F(AcpBridge, AnAnswerThatIsNotAChoiceIsNeverConsent) {
    open();
    const int id = prompt("write it");
    ASSERT_TRUE(sentQuery().is_object());
    const std::vector<std::pair<json, std::string>> answers = {
        {json{{"outcome", {{"outcome", "cancelled"}}}}, "timeout"},
        {json{{"outcome", {{"outcome", "selected"}, {"optionId", "yes-to-all"}}}}, "deny"},
        {json::object(), "deny"},
        // These prompts offer no "Always allow", so choosing it is no answer gaiacpp gave.
        {json{{"outcome", {{"outcome", "selected"}, {"optionId", "always"}}}}, "deny"},
    };
    size_t nth = 0;
    for (const auto& [answer, expected] : answers) {
        ++nth;
        const std::string confirmId = "c-" + std::to_string(nth);
        emit({{"type", "needs_confirmation"}, {"action", "file_write"}, {"summary", "out.txt"},
              {"confirm_id", confirmId}, {"risk", "write"}});
        const json asked = permissionRequest(nth);
        ASSERT_TRUE(asked.is_object());
        reply(asked["id"], answer);
        const json decision = sent([&](const json& m) {
            return m.value("gaia_control", "") == "tool_decision" && m.value("confirm_id", "") == confirmId;
        });
        ASSERT_TRUE(decision.is_object()) << confirmId;
        EXPECT_EQ(decision["decision"], expected) << answer.dump();
    }
    emit({{"type", "final"}, {"answer", "Not written."}});
    ASSERT_TRUE(result(id).is_object());
}

TEST_F(AcpBridge, AFolderPromptEndsWithItsAnswer) {
    open();
    const int id = prompt("look in my documents");
    ASSERT_TRUE(sentQuery().is_object());
    emit({{"type", "needs_confirmation"}, {"action", "Folder access"}, {"summary", "Let GAIA use /home/me/docs?"},
          {"confirm_id", "c-9"}});
    const json asked = permissionRequest();
    ASSERT_TRUE(asked.is_object());
    reply(asked["id"], {{"outcome", {{"outcome", "selected"}, {"optionId", "allow"}}}});
    ASSERT_TRUE(sentControl("tool_decision").is_object());
    const json closed = update("tool_call_update");
    ASSERT_TRUE(closed.is_object());
    EXPECT_EQ(closed["toolCallId"], asked["params"]["toolCall"]["toolCallId"]);
    EXPECT_EQ(closed["status"], "completed");
    emit({{"type", "final"}, {"answer", "Done."}});
    ASSERT_TRUE(result(id).is_object());
}

TEST_F(AcpBridge, ARunningCallThatNeedsApprovalWaitsOnItsCardUntilAllowed) {
    open();
    const int id = prompt("run it");
    ASSERT_TRUE(sentQuery().is_object());
    emit({{"type", "tool_call"}, {"tool", "run_shell_command"}, {"args", {{"command", "rm x"}}}});
    emit({{"type", "needs_confirmation"}, {"run_id", "run-1"}, {"action", "run_shell_command"},
          {"summary", "rm x"}, {"confirm_id", "c-1"}, {"risk", "shell"}});
    const json asked = permissionRequest();
    ASSERT_TRUE(asked.is_object());
    const json card = update("tool_call");
    const json waiting = update("tool_call_update", 1);
    ASSERT_TRUE(waiting.is_object()) << "the card is set back to waiting before permission is asked";
    EXPECT_EQ(card["status"], "in_progress");
    EXPECT_EQ(waiting["toolCallId"], card["toolCallId"]);
    EXPECT_EQ(waiting["status"], "pending");

    reply(asked["id"], {{"outcome", {{"outcome", "selected"}, {"optionId", "allow"}}}});
    ASSERT_TRUE(sentControl("tool_decision").is_object());
    const json resumed = update("tool_call_update", 2);
    ASSERT_TRUE(resumed.is_object());
    EXPECT_EQ(resumed["status"], "in_progress");
    emit({{"type", "tool_result"}, {"tool", "run_shell_command"}, {"data", {{"status", "success"}}}});
    emit({{"type", "final"}, {"answer", "Done."}});
    ASSERT_TRUE(result(id).is_object());
    EXPECT_EQ(update("tool_call_update", 3)["status"], "completed");
}

// The approval timed out and the call failed; an Allow that comes after can't reopen its card.
TEST_F(AcpBridge, AnAllowAfterTheCallFailedLeavesItsCardFailed) {
    open();
    const int id = prompt("run it");
    ASSERT_TRUE(sentQuery().is_object());
    emit({{"type", "tool_call"}, {"tool", "run_shell_command"}, {"args", {{"command", "rm x"}}}});
    emit({{"type", "needs_confirmation"}, {"run_id", "run-1"}, {"action", "run_shell_command"},
          {"summary", "rm x"}, {"confirm_id", "c-1"}, {"risk", "shell"}});
    const json asked = permissionRequest();
    ASSERT_TRUE(asked.is_object());
    const std::string callId = update("tool_call")["toolCallId"];
    emit({{"type", "tool_result"}, {"tool", "run_shell_command"}, {"data", {{"status", "denied"}}}});
    ASSERT_EQ(update("tool_call_update", 2)["status"], "failed");

    reply(asked["id"], {{"outcome", {{"outcome", "selected"}, {"optionId", "allow"}}}});
    ASSERT_TRUE(sentControl("tool_decision").is_object());
    emit({{"type", "final"}, {"answer", "It was not run."}});
    ASSERT_TRUE(result(id).is_object());
    std::string last;
    for (const json& u : updates()) {
        if (u.value("sessionUpdate", "") == "tool_call_update" && u.value("toolCallId", "") == callId) {
            last = u.value("status", "");
        }
    }
    EXPECT_EQ(last, "failed") << "a late Allow must not set the finished call running again";
}

TEST_F(AcpBridge, ACancelDropsOpenApprovalsSoALateAnswerApprovesNothing) {
    open();
    const int id = prompt("write it");
    ASSERT_TRUE(sentQuery().is_object());
    emit({{"type", "needs_confirmation"}, {"action", "file_write"}, {"summary", "out.txt"}, {"confirm_id", "c-1"},
          {"risk", "write"}});
    const json asked = permissionRequest();
    ASSERT_TRUE(asked.is_object());
    notify("session/cancel", {{"sessionId", sessionId_}});
    ASSERT_TRUE(sentControl("cancel").is_object());
    reply(asked["id"], {{"outcome", {{"outcome", "selected"}, {"optionId", "allow"}}}});
    emit({{"type", "final"}, {"answer", ""}});
    EXPECT_EQ(result(id)["stopReason"], "cancelled");
    EXPECT_EQ(update("tool_call_update")["status"], "failed") << "the call that never ran is closed as failed";
    std::lock_guard<std::mutex> lock(wire_->m);
    for (const auto& message : wire_->sent) {
        EXPECT_NE(message.value("gaia_control", ""), "tool_decision") << message.dump();
    }
}

TEST_F(AcpBridge, WhenTheClientLeavesARunningTurnIsStopped) {
    open();
    prompt("write a long story");
    ASSERT_TRUE(sentQuery().is_object());
    inBuf_.close();
    EXPECT_TRUE(sentControl("cancel").is_object());
}

// ---- a real agent behind the bridge ----

namespace {

std::string modelReply(const json& message) {
    return json{{"choices", json::array({{{"message", message}}})},
                {"usage", {{"prompt_tokens", 100}, {"completion_tokens", 7}, {"total_tokens", 107}}}}
        .dump();
}

std::string modelAnswer(const std::string& text) { return modelReply({{"role", "assistant"}, {"content", text}}); }

std::string modelToolCall(const std::string& name, const json& args) {
    return modelReply({{"role", "assistant"},
                       {"content", nullptr},
                       {"tool_calls", json::array({{{"id", "c1"},
                                                    {"type", "function"},
                                                    {"function", {{"name", name}, {"arguments", args.dump()}}}}})}});
}

class AcpAgent : public AcpClient {
protected:
    fs::path work_;
    testsupport::EnvGuard configGuard_{"GAIA_CONFIG_FILE"};
    bench::MockLlmServer mock_;

    void SetUp() override {
        std::mt19937_64 rng(std::random_device{}());
        work_ = fs::weakly_canonical(fs::temp_directory_path()) / ("gaiacpp-acp-" + std::to_string(rng()));
        fs::create_directories(work_);
        configGuard_.set((work_ / "no-gaia-config.json").string());
        serve([this](const AcpSessionRequest&, AcpEventSink sink) -> std::unique_ptr<AcpBackend> {
            AgentConfig c;
            c.baseUrl = mock_.baseUrl();
            c.modelId = "mock-model";
            c.silentMode = true;
            c.maxSteps = 6;
            c.llmRetries = 0;
            c.nativeToolCalls = NativeToolCalls::Always;
            GaiaAgent::Options o;
            o.skills = false;
            o.webTools = false;
            o.documents = false;
            o.vision = false;
            o.memory = false;
            o.workspaceRoots = {work_.string()};
            o.memoryPath = (work_ / "memory.db").string();
            o.automationsPath = (work_ / "automations" / "automations.json").string();
            auto agent = std::make_unique<GaiaAgent>(c, o);
            agent->setConfig(c);  // the constructor lets GAIA_* variables override
            StdioOptions so;
            so.agentVersion = "9.9.9";
            so.editRoots = {work_.string()};
            so.memory = false;
            so.nativeTools = NativeToolCalls::Always;
            so.confirmTimeout = kWait;  // a test that leaves a card open still ends
            so.log = &log_;
            return std::make_unique<StdioAcpBackend>(std::move(agent), so, std::move(sink));
        });
        newSession({{"cwd", work_.string()}});
    }

    void TearDown() override {
        shutDown();  // before the mock goes: the agent keeps a connection to it
        std::error_code ec;
        fs::remove_all(work_, ec);
    }
};

}  // namespace

TEST_F(AcpAgent, ASessionStartsOnTheAgentsModelAndListsTheServers) {
    ASSERT_FALSE(sessionId_.empty());
    const json session = result(2);  // session/new, after initialize
    EXPECT_EQ(session["configOptions"][0]["currentValue"], "mock-model");
    EXPECT_EQ(session["models"]["availableModels"][0]["modelId"], "mock-model");
}

TEST_F(AcpAgent, APromptIsAnsweredByTheAgent) {
    ASSERT_FALSE(sessionId_.empty());
    mock_.pushResponse(modelAnswer("Hello."));
    const int id = prompt("hi");
    const json done = result(id);
    EXPECT_EQ(done["stopReason"], "end_turn");
    EXPECT_EQ(done["usage"]["inputTokens"], 100) << done.dump();
    EXPECT_EQ(done["usage"]["outputTokens"], 7);
    EXPECT_EQ(update("agent_message_chunk")["content"]["text"], "Hello.");
}

TEST_F(AcpAgent, AWriteWaitsForTheClientsPermissionAndThenRuns) {
    ASSERT_FALSE(sessionId_.empty());
    const fs::path out = work_ / "out.txt";
    mock_.pushResponse(modelToolCall("file_write", {{"path", out.string()}, {"content", "hi"}}));
    mock_.pushResponse(modelAnswer("Written."));
    const int id = prompt("write it");

    const json asked = permissionRequest();
    ASSERT_TRUE(asked.is_object());
    EXPECT_FALSE(fs::exists(out)) << "nothing is written before the answer";
    EXPECT_EQ(asked["params"]["toolCall"]["kind"], "edit");
    reply(asked["id"], {{"outcome", {{"outcome", "selected"}, {"optionId", "allow"}}}});

    EXPECT_EQ(result(id)["stopReason"], "end_turn");
    EXPECT_TRUE(fs::exists(out));
    const std::string callId = asked["params"]["toolCall"]["toolCallId"];
    bool completed = false;
    for (const auto& change : updates()) {
        if (change.value("toolCallId", "") != callId) continue;
        completed = completed || change.value("status", "") == "completed";
    }
    EXPECT_TRUE(completed) << "the approved call ends under the id its card had";
}

// Denied, so no gh runs here.
TEST_F(AcpAgent, ACredentialCommandOffersNoAlwaysAndAnOrdinaryOneDoes) {
    ASSERT_FALSE(sessionId_.empty());
    size_t nth = 0;
    for (const auto& [command, options] : std::vector<std::pair<std::string, size_t>>{{"gh auth token", 2u},
                                                                                     {"git commit -m wip", 3u}}) {
        mock_.pushResponse(modelToolCall("bash_execute", {{"command", command}}));
        mock_.pushResponse(modelAnswer("Not run."));
        const int id = prompt("run it");
        const json asked = permissionRequest(++nth);
        ASSERT_TRUE(asked.is_object()) << command;
        EXPECT_EQ(asked["params"]["options"].size(), options) << asked.dump();
        reply(asked["id"], {{"outcome", {{"outcome", "selected"}, {"optionId", "deny"}}}});
        EXPECT_EQ(result(id)["stopReason"], "end_turn");
    }
}

TEST_F(AcpAgent, ADeniedWriteIsNotRunAndTheTurnStillEnds) {
    ASSERT_FALSE(sessionId_.empty());
    const fs::path out = work_ / "denied.txt";
    mock_.pushResponse(modelToolCall("file_write", {{"path", out.string()}, {"content", "hi"}}));
    mock_.pushResponse(modelAnswer("Not written."));
    const int id = prompt("write it");
    const json asked = permissionRequest();
    ASSERT_TRUE(asked.is_object());
    reply(asked["id"], {{"outcome", {{"outcome", "selected"}, {"optionId", "deny"}}}});
    EXPECT_EQ(result(id)["stopReason"], "end_turn");
    EXPECT_FALSE(fs::exists(out));
    EXPECT_EQ(update("agent_message_chunk")["content"]["text"], "Not written.");
}
