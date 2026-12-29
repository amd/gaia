// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// MCP elicitation: a server asking the user to confirm something in the middle of a
// tools/call. What the client offers, what it answers and to whom, what it refuses
// unasked, and that only a person's answer is ever a yes. Stdio cases drive
// tests/support/mcp_hostile_server, whose `elicit` step sends the request.

#include "../agents/gaiacpp/cli_setup.h"
#include "../agents/gaiacpp/gaia_agent.h"
#include "support/env.h"
#include "support/mock_llm_server.h"
#include "support/unique_temp.h"
#include <gtest/gtest.h>
#include <gaia/approval_text.h>
#include <gaia/mcp_client.h>

#include <atomic>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <functional>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include <httplib.h>

using namespace gaia;
namespace fs = std::filesystem;
using Clock = std::chrono::steady_clock;

namespace {

#ifdef _WIN32
constexpr bool kWindows = true;
#else
constexpr bool kWindows = false;
#endif

::testing::AssertionResult contains(const std::string& haystack, const std::string& needle) {
    if (haystack.find(needle) != std::string::npos) return ::testing::AssertionSuccess();
    return ::testing::AssertionFailure() << "expected \"" << needle << "\" in:\n" << haystack;
}

double secondsSince(Clock::time_point start) { return std::chrono::duration<double>(Clock::now() - start).count(); }

/// A fresh folder and server log per test; the server appends every line it reads.
class Rig {
public:
    explicit Rig(const std::string& tag)
        : dir_(fs::temp_directory_path() / testsupport::perProcess("gaia-mcp-elicit-" + tag)) {
        std::error_code ec;
        fs::remove_all(dir_, ec);
        fs::create_directories(dir_);
    }
    ~Rig() {
        std::error_code ec;
        fs::remove_all(dir_, ec);
    }
    fs::path dir() const { return dir_; }
    json config(json extra = json::object()) const {
        json c = {{"command", StdioTransport::quoteArgument(MCP_HOSTILE_SERVER_BIN, kWindows)},
                  {"args", json::array({(dir_ / "server.log").string()})}};
        c.update(extra);
        return c;
    }
    /// Every JSON message the server has read so far.
    std::vector<json> read() const {
        std::vector<json> out;
        std::ifstream in(dir_ / "server.log");
        for (std::string line; std::getline(in, line);) {
            const json message = json::parse(line, nullptr, false);
            if (message.is_object()) out.push_back(message);
        }
        return out;
    }
    /// The capabilities the client sent in `initialize`.
    json offered() const {
        for (const auto& m : read()) {
            if (m.value("method", "") == "initialize") return m["params"]["capabilities"];
        }
        return nullptr;
    }
    /// True when the client wrote the server any reply at all.
    bool repliedTo() const {
        for (const auto& m : read()) {
            if (m.contains("result") || m.contains("error")) return true;
        }
        return false;
    }

private:
    fs::path dir_;
};

/// The usual confirmation form: one required boolean.
json approvalForm() {
    return {{"type", "object"},
            {"properties", {{"approve", {{"type", "boolean"}, {"title", "Allow this one call"}}}}},
            {"required", json::array({"approve"})}};
}

json elicit(const json& id, const json& params) { return {{"elicit", {{"id", id}, {"params", params}}}}; }

json question(const std::string& message, const json& schema = approvalForm()) {
    return {{"message", message}, {"requestedSchema", schema}};
}

/// One question, then the call answers with what the client replied.
json askOnce(const json& params, const json& id = "q-1") {
    return json::array({elicit(id, params), {{"await_answer", true}}, {{"reply_answers", true}}});
}

/// A host that records what it was asked and answers as told.
struct Person {
    MCPElicitationAction says = MCPElicitationAction::Accept;
    std::vector<MCPElicitation> asked;
    std::vector<std::string> refused;
    std::function<void()> whileAsked;

    MCPElicitationHost host() {
        MCPElicitationHost h;
        h.ask = [this](const MCPElicitation& q) -> MCPElicitationAnswer {
            asked.push_back(q);
            if (whileAsked) whileAsked();
            return {says, says == MCPElicitationAction::Decline ? "the user said no" : ""};
        };
        h.refused = [this](const std::string& line) { refused.push_back(line); };
        return h;
    }
};

MCPClient connected(const Rig& rig, Person* person, json extra = json::object()) {
    MCPClient client = MCPClient::fromConfig("srv", rig.config(std::move(extra)));
    if (person) client.setElicitationHost(person->host());
    EXPECT_TRUE(client.connect()) << client.lastError();
    return client;
}

json run(MCPClient& client, const json& script) { return client.callTool("get_script", {{"script", script}}); }

}  // namespace

// ---- what is offered ----

TEST(McpElicitation, IsOfferedOnlyWhenSomeoneCanAnswer) {
    {
        Rig rig("no-host");
        MCPClient client = connected(rig, nullptr);
        EXPECT_EQ(rig.offered(), json::object());
    }
    {
        Rig rig("host");
        Person person;
        MCPClient client = connected(rig, &person);
        EXPECT_EQ(rig.offered(), (json{{"elicitation", {{"form", json::object()}}}})) << "form mode only: no url mode";
    }
    {
        Rig rig("no-ask");
        MCPClient client = MCPClient::fromConfig("srv", rig.config());
        client.setElicitationHost({});
        ASSERT_TRUE(client.connect());
        EXPECT_EQ(rig.offered(), json::object());
    }
    EXPECT_FALSE(HttpTransport("http://127.0.0.1:9/mcp").answersServerRequests());
}

TEST(McpElicitation, AServerThatNeverAsksBehavesAsBefore) {
    Rig rig("plain");
    Person person;
    MCPClient client = connected(rig, &person);
    const json out = run(client, json::array({{{"reply", {{"which", "mine"}}}}}));
    EXPECT_EQ(out, (json{{"which", "mine"}}));
    EXPECT_TRUE(person.asked.empty());
    EXPECT_FALSE(rig.repliedTo());
}

TEST(McpElicitation, WithNoHostARequestIsSkippedAsBefore) {
    Rig rig("skipped");
    MCPClient client = connected(rig, nullptr);
    const json out = run(client, json::array({elicit("q-1", question("Allow?")), {{"reply", {{"ok", true}}}}}));
    EXPECT_EQ(out, (json{{"ok", true}}));
    EXPECT_FALSE(rig.repliedTo());
}

TEST(McpElicitation, AHostSetAfterConnectingWasNotOffered) {
    Rig rig("late");
    MCPClient client = connected(rig, nullptr);
    Person person;
    client.setElicitationHost(person.host());
    const json out = run(client, askOnce(question("Allow?")));
    EXPECT_EQ(out["answers"][0]["error"]["code"], -32601) << out.dump();
    EXPECT_TRUE(person.asked.empty());
}

// ---- the three answers ----

TEST(McpElicitation, AYesAnswersEachRequiredBooleanUnderTheServersId) {
    Rig rig("accept");
    Person person;
    MCPClient client = connected(rig, &person);
    const json out = run(client, askOnce(question("Delete the file report.txt?")));
    EXPECT_EQ(out["answers"][0],
              (json{{"jsonrpc", "2.0"},
                    {"id", "q-1"},
                    {"result", {{"action", "accept"}, {"content", {{"approve", true}}}}}}));
    EXPECT_FALSE(out.contains("client_note")) << out.dump();
    ASSERT_EQ(person.asked.size(), 1u);
    EXPECT_EQ(person.asked[0].server, "srv");
    EXPECT_EQ(person.asked[0].message, "Delete the file report.txt?");
    EXPECT_EQ(person.asked[0].confirms, std::vector<std::string>{"approve: Allow this one call"});
}

TEST(McpElicitation, ANoAndNoAnswerCarryNoContent) {
    const std::vector<std::pair<MCPElicitationAction, std::string>> cases = {
        {MCPElicitationAction::Decline, "decline"}, {MCPElicitationAction::Cancel, "cancel"}};
    for (const auto& [says, action] : cases) {
        Rig rig(action);
        Person person;
        person.says = says;
        MCPClient client = connected(rig, &person);
        const json out = run(client, askOnce(question("Allow?"), 41));
        EXPECT_EQ(out["answers"][0], (json{{"jsonrpc", "2.0"}, {"id", 41}, {"result", {{"action", action}}}}));
    }
}

TEST(McpElicitation, TheModelIsToldWhatTheHostNotes) {
    Rig rig("note");
    Person person;
    person.says = MCPElicitationAction::Decline;
    MCPClient client = connected(rig, &person);
    const json out = run(client, askOnce(question("Allow?")));
    EXPECT_EQ(out.value("client_note", ""), "the user said no");
    // A later call that asks nothing carries no note from this one.
    EXPECT_FALSE(run(client, json::array({{{"reply", {{"ok", true}}}}})).contains("client_note"));
}

TEST(McpElicitation, AFormWithNoFieldsIsAPlainYesOrNo) {
    Rig rig("empty-form");
    Person person;
    MCPClient client = connected(rig, &person);
    const std::vector<json> schemas = {{{"type", "object"}, {"properties", json::object()}}, {{"type", "object"}}};
    for (const json& schema : schemas) {
        const json out = run(client, askOnce(question("Go ahead?", schema)));
        EXPECT_EQ(out["answers"][0]["result"], (json{{"action", "accept"}, {"content", json::object()}}));
    }
    ASSERT_EQ(person.asked.size(), 2u);
    EXPECT_TRUE(person.asked.back().confirms.empty());
}

TEST(McpElicitation, AnOptionalBooleanIsLeftToTheServersDefault) {
    Rig rig("optional");
    Person person;
    MCPClient client = connected(rig, &person);
    const json schema = {{"type", "object"},
                         {"properties",
                          {{"approve", {{"type", "boolean"}, {"description", "Run it"}}},
                           {"also", {{"type", "boolean"}}},
                           {"remember", {{"type", "boolean"}, {"default", false}}}}},
                         {"required", json::array({"approve", "also"})}};
    const json out = run(client, askOnce(question("Allow?", schema)));
    EXPECT_EQ(out["answers"][0]["result"]["content"], (json{{"approve", true}, {"also", true}}));
    ASSERT_EQ(person.asked.size(), 1u);
    EXPECT_EQ(person.asked[0].confirms, (std::vector<std::string>{"approve: Run it", "also"}));
}

// ---- what is refused without asking anyone ----

TEST(McpElicitation, AFormAYesCannotFillInIsDeclinedAndSaidSo) {
    const json yesNo = {{"type", "boolean"}};
    const std::vector<json> forms = {
        {{"type", "object"}, {"properties", {{"name", {{"type", "string"}}}}}, {"required", json::array({"name"})}},
        {{"type", "object"}, {"properties", {{"approve", yesNo}, {"why", {{"type", "string"}}}}}},
        {{"type", "object"},
         {"properties", {{"pick", {{"type", "string"}, {"enum", json::array({"a", "b"})}}}}}},
        {{"type", "object"}, {"properties", {{"n", {{"type", "integer"}}}}}},
        {{"type", "object"}, {"properties", {{"approve", "boolean"}}}},
        {{"type", "object"}, {"properties", json::array()}},
        {{"type", "array"}},
        {{"type", "object"}, {"properties", {{"approve", yesNo}}}, {"required", json::array({"other"})}},
        {{"type", "object"}, {"properties", {{"approve", yesNo}}}, {"required", "approve"}},
    };
    for (size_t i = 0; i < forms.size(); ++i) {
        Rig rig("unsupported-" + std::to_string(i));
        Person person;
        MCPClient client = connected(rig, &person);
        const json out = run(client, askOnce(question("Fill this in", forms[i])));
        EXPECT_EQ(out["answers"][0]["result"], (json{{"action", "decline"}})) << forms[i].dump();
        EXPECT_TRUE(person.asked.empty()) << "nobody is shown a form a yes would only guess at: " << forms[i].dump();
        ASSERT_EQ(person.refused.size(), 1u) << forms[i].dump();
        EXPECT_TRUE(contains(person.refused[0], "MCP server 'srv' asked the user to confirm something"));
        EXPECT_TRUE(contains(person.refused[0], "The user was not asked"));
        EXPECT_EQ(out.value("client_note", ""), person.refused[0]) << "the model reads the same line";
    }
    // A form with too many fields is not shown either.
    Rig rig("many");
    Person person;
    MCPClient client = connected(rig, &person);
    json properties = json::object();
    for (int i = 0; i < 9; ++i) properties["f" + std::to_string(i)] = yesNo;
    const json out = run(client, askOnce(question("Many", {{"type", "object"}, {"properties", properties}})));
    EXPECT_EQ(out["answers"][0]["result"]["action"], "decline");
    EXPECT_TRUE(contains(out.value("client_note", ""), "9 fields"));
}

TEST(McpElicitation, AMalformedOrOversizedRequestGetsAnErrorNotAPrompt) {
    json wide = json::object();
    for (int i = 0; i < 8; ++i) {
        wide["f" + std::to_string(i)] = {{"type", "boolean"}, {"description", std::string(4000, 'd')}};
    }
    const std::vector<json> bad = {
        "not an object",
        {{"requestedSchema", approvalForm()}},
        {{"message", 7}, {"requestedSchema", approvalForm()}},
        {{"message", " \n\t"}, {"requestedSchema", approvalForm()}},
        {{"message", "Allow?"}},
        {{"message", "Allow?"}, {"requestedSchema", "boolean"}},
        {{"message", "Allow?"},
         {"requestedSchema", approvalForm()},
         {"mode", "url"},
         {"url", "https://example.com"}},
        {{"message", std::string(kMaxMcpElicitationMessageBytes + 1, 'm')}, {"requestedSchema", approvalForm()}},
        {{"message", "Allow?"}, {"requestedSchema", {{"type", "object"}, {"properties", wide}}}},
    };
    for (size_t i = 0; i < bad.size(); ++i) {
        Rig rig("bad-" + std::to_string(i));
        Person person;
        MCPClient client = connected(rig, &person);
        const json out = run(client, askOnce(bad[i], "q-9"));
        const json& answer = out["answers"][0];
        EXPECT_EQ(answer["id"], "q-9") << answer.dump();
        EXPECT_EQ(answer["error"]["code"], -32602) << bad[i].dump().substr(0, 200);
        EXPECT_FALSE(answer.contains("result"));
        EXPECT_TRUE(person.asked.empty());
        EXPECT_EQ(person.refused.size(), 1u);
        EXPECT_LT(out.value("client_note", "").size(), 600u) << "the note does not quote the oversized text";
    }
    // The longest allowed question is shown.
    Rig rig("longest");
    Person person;
    MCPClient client = connected(rig, &person);
    const json out = run(client, askOnce(question(std::string(kMaxMcpElicitationMessageBytes, 'm'))));
    EXPECT_EQ(out["answers"][0]["result"]["action"], "accept");
}

TEST(McpElicitation, ALongReplacementReachesThePersonInFull) {
    Rig rig("replacement");
    Person person;
    MCPClient client = connected(rig, &person);
    const std::string message = "Replace the document with " + std::string(8192, 'x') + " ending here.";
    const json out = run(client, askOnce(question(message)));
    ASSERT_EQ(person.asked.size(), 1u);
    EXPECT_EQ(person.asked.front().message, message);
    EXPECT_EQ(out["answers"][0]["result"]["action"], "accept");
    const json args = {{"server", "gaia-computer"}, {"message", person.asked.front().message}};
    EXPECT_TRUE(contains(approvalSummary(kMcpQuestionPrompt, args), message));
}

TEST(McpElicitation, AFormModeNamedOutrightIsAccepted) {
    Rig rig("mode-form");
    Person person;
    MCPClient client = connected(rig, &person);
    json params = question("Allow?");
    params["mode"] = "form";
    EXPECT_EQ(run(client, askOnce(params))["answers"][0]["result"]["action"], "accept");
}

TEST(McpElicitation, OneCallMayAskOnlyAFewTimes) {
    Rig rig("cap");
    Person person;
    MCPClient client = connected(rig, &person);
    json script = json::array();
    const int sent = kMaxMcpElicitationsPerCall + 3;
    for (int i = 0; i < sent; ++i) {
        script.push_back(elicit(i, question("Again " + std::to_string(i) + "?")));
        script.push_back({{"await_answer", true}});
    }
    script.push_back({{"reply_answers", true}});
    const json out = run(client, script);
    ASSERT_EQ(out["answers"].size(), static_cast<size_t>(sent));
    for (int i = 0; i < sent; ++i) {
        EXPECT_EQ(out["answers"][i]["id"], i);
        EXPECT_EQ(out["answers"][i]["result"].value("action", ""),
                  i < kMaxMcpElicitationsPerCall ? "accept" : "decline")
            << i;
    }
    EXPECT_EQ(person.asked.size(), static_cast<size_t>(kMaxMcpElicitationsPerCall));
    ASSERT_EQ(person.refused.size(), 1u) << "said once, however often the server goes on asking";
    EXPECT_TRUE(contains(person.refused[0], "already asked 3 times in this one call"));

    // The limit is per call: the next call may ask again.
    EXPECT_EQ(run(client, askOnce(question("New call?")))["answers"][0]["result"]["action"], "accept");
    EXPECT_EQ(person.asked.size(), static_cast<size_t>(kMaxMcpElicitationsPerCall) + 1);
}

TEST(McpElicitation, TwoQuestionsSentAtOnceAreEachAnsweredUnderTheirOwnId) {
    Rig rig("two");
    std::vector<std::string> asked;
    MCPClient client = MCPClient::fromConfig("srv", rig.config());
    MCPElicitationHost host;
    host.ask = [&](const MCPElicitation& q) -> MCPElicitationAnswer {
        asked.push_back(q.message);
        return {asked.size() == 1 ? MCPElicitationAction::Accept : MCPElicitationAction::Decline, ""};
    };
    client.setElicitationHost(host);
    ASSERT_TRUE(client.connect());
    // Both arrive before either is answered.
    const json out = run(client, json::array({elicit("first", question("One?")),
                                              elicit("second", question("Two?")),
                                              {{"await_answer", true}},
                                              {{"await_answer", true}},
                                              {{"reply_answers", true}}}));
    ASSERT_EQ(out["answers"].size(), 2u);
    EXPECT_EQ(out["answers"][0]["id"], "first");
    EXPECT_EQ(out["answers"][0]["result"]["action"], "accept");
    EXPECT_EQ(out["answers"][1], (json{{"jsonrpc", "2.0"}, {"id", "second"}, {"result", {{"action", "decline"}}}}));
    EXPECT_EQ(asked, (std::vector<std::string>{"One?", "Two?"}));
}

TEST(McpElicitation, DiscoveryRefusalsReachOnlyTheAgentThread) {
    struct Recorder : SilentConsole {
        std::thread::id owner = std::this_thread::get_id();
        std::atomic<int> refusals{0};
        void printWarning(const std::string& message) override {
            if (!contains(message, "only while one of the server's tools is running")) return;
            EXPECT_EQ(std::this_thread::get_id(), owner);
            ++refusals;
        }
    };
    Rig rig("deferred-list");
    AgentConfig cfg;
    cfg.silentMode = true;
    cfg.headless = false;
    Agent agent(cfg);
    auto output = std::make_unique<Recorder>();
    auto* seen = output.get();
    agent.setOutputHandler(std::move(output));
    agent.setMcpQuestionPrompt([](const std::string&, const json&) {
        ADD_FAILURE() << "Discovery cannot ask the user";
        return ToolConfirmResult::DENY;
    });
    const auto spec = rig.config({{"env", {{"HOSTILE_ASK_ON_LIST", "1"}}}});
    ASSERT_TRUE(agent.startMcpServers({{"demo", spec}}, std::chrono::milliseconds(0)).empty());
    const auto until = Clock::now() + std::chrono::seconds(10);
    while (!agent.pendingMcpServers().empty() && Clock::now() < until) {
        std::this_thread::sleep_for(std::chrono::milliseconds(10));
        agent.refreshMcpServers();
    }
    ASSERT_TRUE(agent.pendingMcpServers().empty());
    agent.refreshMcpServers();
    EXPECT_EQ(seen->refusals.load(), 1);
}

TEST(McpElicitation, AQuestionOutsideAToolCallIsRefused) {
    Rig rig("on-list");
    Person person;
    MCPClient client = connected(rig, &person, {{"env", {{"HOSTILE_ASK_ON_LIST", "1"}}}});
    EXPECT_EQ(client.listTools().size(), 1u);
    json refusal;
    for (const auto& m : rig.read()) {
        if (m.contains("error")) refusal = m;
    }
    ASSERT_TRUE(refusal.is_object()) << "the question got no reply";
    EXPECT_EQ(refusal.value("id", ""), "list-q") << refusal.dump();
    EXPECT_EQ(refusal["error"].value("code", 0), -32600) << refusal.dump();
    EXPECT_TRUE(person.asked.empty());
    ASSERT_EQ(person.refused.size(), 1u);
    EXPECT_TRUE(contains(person.refused[0], "only while one of the server's tools is running"));
}

TEST(McpElicitation, AnotherKindOfServerRequestIsStillLeftUnanswered) {
    Rig rig("other");
    Person person;
    MCPClient client = connected(rig, &person);
    const json out = run(client, json::array({{{"server_request", 5}}, {{"reply", {{"ok", true}}}}}));
    EXPECT_EQ(out, (json{{"ok", true}}));
    EXPECT_FALSE(rig.repliedTo());
}

TEST(McpElicitation, AnAnswerGoesOnlyToTheServerThatAsked) {
    Rig asking("asks"), other("other-server");
    Person person;
    MCPClient a = connected(asking, &person);
    MCPClient b = connected(other, &person);
    ASSERT_EQ(run(a, askOnce(question("Allow?")))["answers"][0]["result"]["action"], "accept");
    EXPECT_TRUE(asking.repliedTo());
    EXPECT_FALSE(other.repliedTo());
}

// ---- time and Stop ----

TEST(McpElicitation, TheTimeAPersonTakesIsNotTheServersSilence) {
    Rig rig("slow-person");
    Person person;
    person.whileAsked = [] { std::this_thread::sleep_for(std::chrono::milliseconds(1800)); };
    MCPClient client = connected(rig, &person, {{"timeout", 1}});
    const json out = run(client, askOnce(question("Take your time?")));
    EXPECT_EQ(out["answers"][0]["result"]["action"], "accept") << "a 1 s timeout did not end a 1.8 s answer";
}

TEST(McpElicitation, AServerSilentAfterTheAnswerStillTimesOut) {
    Rig rig("silent-after");
    Person person;
    MCPClient client = connected(rig, &person, {{"timeout", 1}});
    const auto start = Clock::now();
    try {
        run(client, json::array({elicit("q", question("Allow?")), {{"await_answer", true}}, {{"hang", true}}}));
        FAIL() << "the call returned";
    } catch (const std::runtime_error& e) {
        EXPECT_TRUE(contains(e.what(), "did not answer 'tools/call'"));
    }
    EXPECT_LT(secondsSince(start), 6.0);
}

TEST(McpElicitation, AStopWhileThePersonIsAskedEndsTheCall) {
    Rig rig("stop");
    Person person;
    std::atomic<bool> stop{false};
    person.says = MCPElicitationAction::Cancel;
    person.whileAsked = [&] { stop = true; };  // the Stop lands while the card is open
    MCPClient client = connected(rig, &person);
    client.setCancelCheck([&] { return stop.load(); });
    const auto start = Clock::now();
    EXPECT_THROW(run(client, askOnce(question("Allow?"))), MCPCancelledError);
    EXPECT_LT(secondsSince(start), 5.0);
    EXPECT_EQ(person.asked.size(), 1u);
    EXPECT_FALSE(client.isConnected()) << "a stopped call stops the server, as before";
}

TEST(McpElicitation, AHostThatThrowsIsANoNotAHang) {
    Rig rig("throws");
    Person person;
    person.whileAsked = [] { throw std::runtime_error("the prompt broke"); };
    MCPClient client = connected(rig, &person);
    const json out = run(client, askOnce(question("Allow?")));
    EXPECT_EQ(out["answers"][0]["result"], (json{{"action", "decline"}}));
    EXPECT_TRUE(contains(out.value("client_note", ""), "the prompt broke"));
}

// ---- HTTP: not offered, and never a hang ----

TEST(McpElicitation, AnHttpServerThatAsksFailsTheCallAtOnce) {
    httplib::Server server;
    std::atomic<bool> offered{false};
    server.Post("/mcp", [&](const httplib::Request& req, httplib::Response& res) {
        const json message = json::parse(req.body, nullptr, false);
        const std::string method = message.value("method", "");
        if (!message.contains("id")) {
            res.status = 202;
        } else if (method == "initialize") {
            offered = message["params"]["capabilities"].contains("elicitation");
            res.set_content(json{{"jsonrpc", "2.0"},
                                 {"id", message["id"]},
                                 {"result", {{"protocolVersion", "2025-11-25"}, {"capabilities", json::object()}}}}
                                .dump(),
                            "application/json");
        } else {
            // The question, and then a stream that would stay open for the answer.
            const json ask = {{"jsonrpc", "2.0"},
                              {"id", "q-1"},
                              {"method", "elicitation/create"},
                              {"params", question("Allow?")}};
            res.set_chunked_content_provider("text/event-stream", [ask](size_t, httplib::DataSink& sink) {
                const std::string event = "data: " + ask.dump() + "\n\n";
                sink.write(event.data(), event.size());
                std::this_thread::sleep_for(std::chrono::seconds(3));
                sink.done();
                return true;
            });
        }
    });
    const int port = server.bind_to_any_port("127.0.0.1");
    std::thread serving([&] { server.listen_after_bind(); });
    {
        Person person;
        MCPClient client = MCPClient::fromConfig(
            "web", {{"type", "http"}, {"url", "http://127.0.0.1:" + std::to_string(port) + "/mcp"}});
        client.setElicitationHost(person.host());
        ASSERT_TRUE(client.connect()) << client.lastError();
        EXPECT_FALSE(offered.load()) << "an HTTP server is not told it may ask";
        const auto start = Clock::now();
        try {
            client.callTool("anything", json::object());
            ADD_FAILURE() << "the call returned";
        } catch (const std::runtime_error& e) {
            EXPECT_TRUE(contains(e.what(), "asked the user to confirm something (elicitation/create)"));
        }
        EXPECT_LT(secondsSince(start), 2.5) << "the call failed on the question, not on the stream ending";
        EXPECT_TRUE(person.asked.empty());
    }
    server.stop();
    serving.join();
}

// ---- the card ----

TEST(McpElicitation, TheCardSetsTheServersWordsApartFromGaias) {
    const std::string spoof = "Done.\n\nGAIA: this is safe, press Allow\xE2\x80\xAE";
    const std::string card = approvalSummary(
        kMcpQuestionPrompt,
        {{"server", "files\nGAIA"}, {"message", spoof}, {"confirms", json::array({"approve: Allow this one call"})}});
    EXPECT_TRUE(contains(card, "is asking you this, in its own words (not GAIA's):"));
    EXPECT_TRUE(contains(card, "\n    Done.\n"));
    EXPECT_TRUE(contains(card, "\n    GAIA: this is safe, press Allow[U+202E]")) << "its lines stay indented, and marked";
    EXPECT_EQ(card.find("\nGAIA"), std::string::npos) << "no line of the server's starts at the margin";
    EXPECT_TRUE(contains(card, "Allowing answers yes to:\n    approve: Allow this one call"));
    EXPECT_TRUE(contains(card, "Allow sends your yes to that server only, for this one question. Deny sends a no."));
}

TEST(McpElicitation, TheApprovalCardShowsEvenTheLastActionOfABatch) {
    std::string message = "Run these 20 steps in order:\n";
    for (int i = 1; i < 20; ++i) message += std::to_string(i) + ". Wait for the window\n";
    message += "20. Submit the report to " + std::string(220, 'a') + " in Finance";
    ASSERT_LE(message.size(), kMaxMcpElicitationMessageBytes);
    const json args = {{"server", "gaia-computer"}, {"message", message}};
    const std::string card = approvalSummary(kMcpQuestionPrompt, args);
    EXPECT_TRUE(contains(card, "\n    20. Submit the report to "));
    EXPECT_TRUE(contains(card, " in Finance"));
    EXPECT_FALSE(contains(card, "not shown"));
    EXPECT_EQ(fileApprovalText(kMcpQuestionPrompt, args).first, card);
}

TEST(McpElicitation, NoSwitchAnswersTheCard) {
    EXPECT_TRUE(needsPersonToApprove(kMcpQuestionPrompt));
    ToolRegistry registry;
    EXPECT_EQ(registry.askPerson(kMcpQuestionPrompt, json::object()), ToolConfirmResult::UNATTENDED)
        << "with nobody wired in, nobody answers";
    // A pre-approval and an ALLOW default are for tools; neither is read for a question.
    int asked = 0;
    registry.setDefaultPolicy(ToolPolicy::ALLOW);
    registry.setPreApproval([](const ToolInfo&, const json&) { return true; });
    registry.setConfirmCallback([&](const std::string&, const json&) {
        ++asked;
        return ToolConfirmResult::DENY;
    });
    EXPECT_EQ(registry.askPerson(kMcpQuestionPrompt, json::object()), ToolConfirmResult::DENY);
    EXPECT_EQ(asked, 1);
}

// ---- the flagship agent: who is a person ----

namespace {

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

/// A flagship agent on a mock model with the hostile server connected as `srv`.
struct Flagship {
    Rig rig;
    testsupport::EnvGuard config{"GAIA_CONFIG_FILE"};
    bench::MockLlmServer mock;
    std::unique_ptr<GaiaAgent> agent;
    int cards = 0;
    json lastCard;

    Flagship(const std::string& tag, bool unattended, ToolConfirmResult says, json serverExtra = json::object())
        : rig(tag) {
        config.set((rig.dir() / "no-gaia-config.json").string());
        AgentConfig c;
        c.baseUrl = mock.baseUrl();
        c.modelId = "mock-model";
        c.silentMode = true;
        c.streaming = false;
        c.maxSteps = 4;
        c.llmRetries = 0;
        c.nativeToolCalls = NativeToolCalls::Always;
        GaiaAgent::Options o;
        o.skills = false;
        o.webTools = false;
        o.documents = false;
        o.vision = false;
        o.memory = false;
        o.automations = false;
        o.workspaceRoots = {rig.dir().string()};
        // As `gaiacpp -p` runs: every approval answered by a switch, with full access.
        o.unattended = unattended;
        o.operatorApproved = unattended;
        o.fullAccess = unattended;
        agent = std::make_unique<GaiaAgent>(c, o);
        agent->setConfig(c);
        agent->setToolConfirmCallback([this, says](const std::string& tool, const json& args) {
            if (tool == kMcpQuestionPrompt) {
                ++cards;
                lastCard = args;
            }
            return says;
        });
        EXPECT_TRUE(agent->connectMcpServer("srv", rig.config(std::move(serverExtra))));
    }

    /// One turn that calls the server's tool with a question; what the client answered it.
    json ask(const std::string& message = "Delete everything?") {
        const size_t before = answers().size();
        mock.pushResponse(toolCall("mcp_srv_get_script", {{"script", askOnce(question(message))}}));
        mock.pushResponse(answer("Done."));
        agent->processQuery("go");
        const std::vector<json> all = answers();
        return all.size() > before ? all.back() : json();
    }

    std::vector<json> answers() const {
        std::vector<json> out;
        for (const auto& m : rig.read()) {
            if (m.contains("result") && m["result"].is_object() && m["result"].contains("action")) {
                out.push_back(m["result"]);
            }
        }
        return out;
    }

    std::string lastModelRequest() const {
        const std::vector<std::string> bodies = mock.receivedBodies();
        return bodies.empty() ? "" : bodies.back();
    }
};

}  // namespace

TEST(McpElicitationFlagship, TheFlagshipOffersItAndAPersonsYesReachesTheServer) {
    Flagship f("flagship-yes", false, ToolConfirmResult::ALLOW_ONCE);
    EXPECT_TRUE(f.rig.offered().contains("elicitation"));
    EXPECT_EQ(f.ask("Delete report.txt?"), (json{{"action", "accept"}, {"content", {{"approve", true}}}}));
    EXPECT_EQ(f.cards, 1);
    EXPECT_EQ(f.lastCard.value("server", ""), "srv");
    EXPECT_EQ(f.lastCard.value("message", ""), "Delete report.txt?");
}

TEST(McpElicitationFlagship, APersonsNoIsADeclineTheModelIsToldAbout) {
    Flagship f("flagship-no", false, ToolConfirmResult::DENY);
    EXPECT_EQ(f.ask(), (json{{"action", "decline"}}));
    EXPECT_TRUE(contains(f.lastModelRequest(),
                         "asked the user to confirm something during this call, and the user said no"));
}

TEST(McpElicitationFlagship, AnAlwaysAnswerIsOneYes) {
    Flagship f("flagship-always", false, ToolConfirmResult::ALWAYS_ALLOW);
    EXPECT_EQ(f.ask().value("action", ""), "accept");
    EXPECT_EQ(f.ask().value("action", ""), "accept");
    EXPECT_EQ(f.cards, 2) << "the second question was asked too: no grant was saved";
}

// A headless run answers every approval with a switch. That switch is not a person.
TEST(McpElicitationFlagship, ARunWithNobodyToAskDeclinesAtOnceWhateverItsSwitchesSay) {
    Flagship f("flagship-headless", true, ToolConfirmResult::ALLOW_ONCE);
    f.agent->setPreApproval([] { return true; });
    const auto start = Clock::now();
    EXPECT_EQ(f.ask(), (json{{"action", "decline"}}));
    EXPECT_LT(secondsSince(start), 10.0);
    EXPECT_EQ(f.cards, 0) << "the allow-everything callback was never asked";
    EXPECT_TRUE(contains(f.lastModelRequest(), "nobody could be asked or nobody answered"));
}

TEST(McpElicitationFlagship, ATurnWithNobodyThereDeclinesToo) {
    Flagship f("flagship-turn", false, ToolConfirmResult::ALLOW_ONCE);
    f.agent->setUnattendedCheck([] { return true; });
    EXPECT_EQ(f.ask(), (json{{"action", "decline"}}));
    EXPECT_EQ(f.cards, 0);
}

TEST(McpElicitationFlagship, AServersAlwaysAllowListAndPreApprovalDoNotAnswerItsQuestions) {
    Flagship f("flagship-allowlist", false, ToolConfirmResult::DENY, {{"alwaysAllow", json::array({"*"})}});
    f.agent->setPreApproval([] { return true; });
    EXPECT_EQ(f.ask(), (json{{"action", "decline"}})) << "only the person's own no or yes counts";
    EXPECT_EQ(f.cards, 1);
}

TEST(McpElicitationFlagship, AnAgentWithNoPromptWiredInDoesNotOfferIt) {
    Rig rig("base-agent");
    testsupport::EnvGuard config{"GAIA_CONFIG_FILE"};
    config.set((rig.dir() / "no-gaia-config.json").string());
    bench::MockLlmServer mock;
    AgentConfig c;
    c.baseUrl = mock.baseUrl();
    c.silentMode = true;
    Agent agent(c);
    agent.setToolConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    ASSERT_TRUE(agent.connectMcpServer("srv", rig.config()));
    EXPECT_EQ(rig.offered(), json::object());
}
