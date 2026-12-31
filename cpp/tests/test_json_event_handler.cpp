// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>
#include <gaia/agent.h>
#include <gaia/json_event_handler.h>
#include <gaia/security.h>
#include <gaia/tool_registry.h>

#include <algorithm>
#include <atomic>
#include <condition_variable>
#include <filesystem>
#include <fstream>
#include <map>
#include <random>
#include <set>
#include <sstream>
#include <streambuf>
#include <thread>

#include "../agents/gaiacpp/gaia_agent.h"
#include "../agents/gaiacpp/stdio_server.h"
#include "support/mock_llm_server.h"

using namespace gaia;
using json = nlohmann::json;

// ---------------------------------------------------------------------------
// RAII helper to capture stdout into an ostringstream.
// ---------------------------------------------------------------------------
class CoutCapture {
public:
    CoutCapture() : captured_(), oldBuf_(std::cout.rdbuf(captured_.rdbuf())) {}
    ~CoutCapture() { std::cout.rdbuf(oldBuf_); }

    std::string str() const { return captured_.str(); }

    /// Parse the captured output as one or more JSONL lines.
    /// Returns a vector of parsed JSON objects.
    std::vector<json> lines() const {
        std::vector<json> result;
        std::istringstream iss(captured_.str());
        std::string line;
        while (std::getline(iss, line)) {
            if (!line.empty()) {
                result.push_back(json::parse(line));
            }
        }
        return result;
    }

    /// Parse the first (and usually only) JSONL line.
    json first() const {
        auto l = lines();
        EXPECT_FALSE(l.empty()) << "Expected at least one JSONL line, got none";
        return l.empty() ? json{} : l[0];
    }

private:
    std::ostringstream captured_;
    std::streambuf* oldBuf_;
};

// ===========================================================================
// Step Events
// ===========================================================================

TEST(JsonEventHandlerTest, StepHeader) {
    JsonEventOutputHandler handler;
    CoutCapture cap;
    handler.printStepHeader(3, 10);
    auto ev = cap.first();
    EXPECT_EQ(ev["type"], "step");
    EXPECT_EQ(ev["step"], 3);
    EXPECT_EQ(ev["total"], 10);
    EXPECT_EQ(ev["status"], "started");
}

// ===========================================================================
// Thinking Events
// ===========================================================================

TEST(JsonEventHandlerTest, Thought) {
    JsonEventOutputHandler handler;
    CoutCapture cap;
    handler.printThought("Analyzing the request...");
    auto ev = cap.first();
    EXPECT_EQ(ev["type"], "thinking");
    EXPECT_EQ(ev["content"], "Analyzing the request...");
}

TEST(JsonEventHandlerTest, EmptyThoughtSkipped) {
    JsonEventOutputHandler handler;
    CoutCapture cap;
    handler.printThought("");
    EXPECT_TRUE(cap.str().empty());
}

// ===========================================================================
// Goal / Status Events
// ===========================================================================

TEST(JsonEventHandlerTest, Goal) {
    JsonEventOutputHandler handler;
    CoutCapture cap;
    handler.printGoal("Check network status");
    auto ev = cap.first();
    EXPECT_EQ(ev["type"], "status");
    EXPECT_EQ(ev["status"], "working");
    EXPECT_EQ(ev["message"], "Check network status");
}

TEST(JsonEventHandlerTest, EmptyGoalSkipped) {
    JsonEventOutputHandler handler;
    CoutCapture cap;
    handler.printGoal("");
    EXPECT_TRUE(cap.str().empty());
}

TEST(JsonEventHandlerTest, StateInfo) {
    JsonEventOutputHandler handler;
    CoutCapture cap;
    handler.printStateInfo("ERROR RECOVERY");
    auto ev = cap.first();
    EXPECT_EQ(ev["type"], "status");
    EXPECT_EQ(ev["status"], "warning");
    EXPECT_EQ(ev["message"], "ERROR RECOVERY");
}

// ===========================================================================
// Plan Events
// ===========================================================================

TEST(JsonEventHandlerTest, Plan) {
    JsonEventOutputHandler handler;
    json plan = json::array({{{"tool", "bash_execute"}, {"args", "ls"}},
                              {{"tool", "read_file"}, {"args", "foo.txt"}}});
    CoutCapture cap;
    handler.printPlan(plan, 1);
    auto ev = cap.first();
    EXPECT_EQ(ev["type"], "plan");
    EXPECT_EQ(ev["steps"].size(), 2);
    EXPECT_EQ(ev["current_step"], 1);
}

// ===========================================================================
// Tool Events
// ===========================================================================

TEST(JsonEventHandlerTest, ToolLifecycle) {
    JsonEventOutputHandler handler;
    CoutCapture cap;

    handler.printToolUsage("bash_execute");
    handler.prettyPrintJson({{"command", "ls -la"}}, "Tool Args");
    handler.printToolComplete();
    handler.prettyPrintJson({{"status", "success"}, {"stdout", "file1\nfile2"}}, "Tool Result");

    auto events = cap.lines();
    ASSERT_EQ(events.size(), 4);

    // tool_start
    EXPECT_EQ(events[0]["type"], "tool_start");
    EXPECT_EQ(events[0]["tool"], "bash_execute");

    // tool_args
    EXPECT_EQ(events[1]["type"], "tool_args");
    EXPECT_EQ(events[1]["tool"], "bash_execute");
    EXPECT_EQ(events[1]["args"]["command"], "ls -la");

    // tool_end
    EXPECT_EQ(events[2]["type"], "tool_end");
    EXPECT_EQ(events[2]["success"], true);

    // tool_result
    EXPECT_EQ(events[3]["type"], "tool_result");
    EXPECT_EQ(events[3]["title"], "bash_execute");
    EXPECT_EQ(events[3]["success"], true);
    EXPECT_TRUE(events[3].contains("command_output"));
    EXPECT_EQ(events[3]["command_output"]["stdout"], "file1\nfile2");
}

TEST(JsonEventHandlerTest, ToolResultError) {
    JsonEventOutputHandler handler;
    CoutCapture cap;

    handler.printToolUsage("bash_execute");
    handler.prettyPrintJson({{"status", "error"}, {"error", "command not found"}}, "Tool Result");

    auto events = cap.lines();
    ASSERT_GE(events.size(), 2);
    auto result = events[1];
    EXPECT_EQ(result["type"], "tool_result");
    EXPECT_EQ(result["success"], false);
    EXPECT_EQ(result["summary"], "command not found");
}

TEST(JsonEventHandlerTest, AShellCommandThatFailedIsAFailedToolResult) {
    JsonEventOutputHandler handler;
    CoutCapture cap;

    handler.printToolUsage("bash_execute");
    handler.prettyPrintJson({{"exit_code", 7}, {"timed_out", false}, {"stdout", "partial"}, {"stderr", "boom"}},
                            "Tool Result");
    handler.prettyPrintJson({{"exit_code", -1}, {"timed_out", true}, {"stdout", ""}, {"stderr", ""}}, "Tool Result");
    handler.prettyPrintJson({{"exit_code", 1}, {"timed_out", false}, {"stdout", ""},
                             {"expected_exit", "grep exits 1 when nothing matches"}},
                            "Tool Result");

    auto events = cap.lines();
    ASSERT_EQ(events.size(), 4);
    EXPECT_EQ(events[1]["success"], false);
    EXPECT_EQ(events[1]["summary"], "the command exited with code 7");
    EXPECT_EQ(events[1]["command_output"]["stderr"], "boom") << "the output still goes with it";
    EXPECT_EQ(events[2]["success"], false);
    EXPECT_EQ(events[2]["summary"], "the command was stopped at its time limit");
    EXPECT_EQ(events[3]["success"], true) << "grep finding nothing is its answer";
}

TEST(JsonEventHandlerTest, OddToolResultsDoNotThrow) {
    JsonEventOutputHandler handler;
    CoutCapture cap;

    handler.printToolUsage("bash_execute");
    EXPECT_NO_THROW(handler.prettyPrintJson("plain text result", "Tool Result"));
    EXPECT_NO_THROW(handler.prettyPrintJson({{"status", 404}}, "Tool Result"));
    EXPECT_NO_THROW(handler.prettyPrintJson({{"note", "bad\xff" "bytes"}}, "Other"));

    auto events = cap.lines();
    ASSERT_EQ(events.size(), 4);
    EXPECT_EQ(events[1]["type"], "tool_result");
    EXPECT_EQ(events[1]["success"], true);
    EXPECT_EQ(events[1]["summary"], "completed");
    EXPECT_EQ(events[2]["summary"], "completed");
    EXPECT_EQ(events[3]["type"], "status");
}

// ===========================================================================
// Status Message Events
// ===========================================================================

TEST(JsonEventHandlerTest, Error) {
    JsonEventOutputHandler handler;
    CoutCapture cap;
    handler.printError("Something went wrong");
    auto ev = cap.first();
    EXPECT_EQ(ev["type"], "agent_error");
    EXPECT_EQ(ev["content"], "Something went wrong");
}

TEST(JsonEventHandlerTest, Warning) {
    JsonEventOutputHandler handler;
    CoutCapture cap;
    handler.printWarning("Running low on context");
    auto ev = cap.first();
    EXPECT_EQ(ev["type"], "status");
    EXPECT_EQ(ev["status"], "warning");
    EXPECT_EQ(ev["message"], "Running low on context");
}

TEST(JsonEventHandlerTest, Info) {
    JsonEventOutputHandler handler;
    CoutCapture cap;
    handler.printInfo("Model loaded successfully");
    auto ev = cap.first();
    EXPECT_EQ(ev["type"], "status");
    EXPECT_EQ(ev["status"], "info");
    EXPECT_EQ(ev["message"], "Model loaded successfully");
}

// ===========================================================================
// Progress Events
// ===========================================================================

TEST(JsonEventHandlerTest, StartProgress) {
    JsonEventOutputHandler handler;
    CoutCapture cap;
    handler.startProgress("Executing bash_execute");
    auto ev = cap.first();
    EXPECT_EQ(ev["type"], "status");
    EXPECT_EQ(ev["status"], "working");
    EXPECT_EQ(ev["message"], "Executing bash_execute");
}

TEST(JsonEventHandlerTest, StopProgressNoEvent) {
    JsonEventOutputHandler handler;
    CoutCapture cap;
    handler.stopProgress();
    EXPECT_TRUE(cap.str().empty());
}

// ===========================================================================
// Answer / Completion Events
// ===========================================================================

TEST(JsonEventHandlerTest, FinalAnswer) {
    JsonEventOutputHandler handler;

    // Simulate some steps and tools
    {
        CoutCapture cap;
        handler.printProcessingStart("test query", 10, "model");
        handler.printStepHeader(1, 10);
        handler.printToolUsage("bash_execute");
        handler.printToolComplete();
        handler.printStepHeader(2, 10);
    }

    CoutCapture cap;
    handler.printFinalAnswer("Your WiFi is working correctly.");
    auto ev = cap.first();
    EXPECT_EQ(ev["type"], "answer");
    EXPECT_EQ(ev["content"], "Your WiFi is working correctly.");
    EXPECT_EQ(ev["steps"], 2);
    EXPECT_EQ(ev["tools_used"], 1);
    // No usage object when UsageStats is default (zero)
    EXPECT_FALSE(ev.contains("usage"));
}

TEST(JsonEventHandlerTest, FinalAnswerWithUsage) {
    JsonEventOutputHandler handler;

    {
        CoutCapture cap;
        handler.printProcessingStart("test query", 10, "model");
        handler.printStepHeader(1, 10);
    }

    UsageStats usage;
    usage.promptTokens = 150;
    usage.completionTokens = 45;
    usage.totalTokens = 195;

    CoutCapture cap;
    handler.printFinalAnswer("The answer is 42.", usage);
    auto ev = cap.first();
    EXPECT_EQ(ev["type"], "answer");
    EXPECT_EQ(ev["content"], "The answer is 42.");
    EXPECT_EQ(ev["steps"], 1);
    ASSERT_TRUE(ev.contains("usage"));
    EXPECT_EQ(ev["usage"]["prompt_tokens"], 150);
    EXPECT_EQ(ev["usage"]["completion_tokens"], 45);
    EXPECT_EQ(ev["usage"]["total_tokens"], 195);
}

TEST(JsonEventHandlerTest, FinalAnswerZeroUsageOmitted) {
    JsonEventOutputHandler handler;

    CoutCapture cap;
    handler.printFinalAnswer("Result", UsageStats{});
    auto ev = cap.first();
    EXPECT_EQ(ev["type"], "answer");
    EXPECT_FALSE(ev.contains("usage"));
}

TEST(JsonEventHandlerTest, Completion) {
    JsonEventOutputHandler handler;
    CoutCapture cap;
    handler.printCompletion(5, 10);
    auto ev = cap.first();
    EXPECT_EQ(ev["type"], "status");
    EXPECT_EQ(ev["status"], "complete");
    EXPECT_EQ(ev["steps"], 5);
    EXPECT_EQ(ev["total"], 10);
}

// ===========================================================================
// Streaming Events
// ===========================================================================

TEST(JsonEventHandlerTest, StreamToken) {
    JsonEventOutputHandler handler;
    CoutCapture cap;
    handler.printStreamToken("Hello");
    auto ev = cap.first();
    EXPECT_EQ(ev["type"], "chunk");
    EXPECT_EQ(ev["content"], "Hello");
}

TEST(JsonEventHandlerTest, StreamEndNoEvent) {
    JsonEventOutputHandler handler;
    CoutCapture cap;
    handler.printStreamEnd();
    EXPECT_TRUE(cap.str().empty());
}

TEST(JsonEventHandlerTest, AnswerRetractedEmitsAnswerCheckWithoutLeakingDetail) {
    JsonEventOutputHandler handler;
    CoutCapture cap;
    handler.printAnswerRetracted("Answer sent back: internal check note");
    auto ev = cap.first();
    EXPECT_EQ(ev["type"], "status");
    EXPECT_EQ(ev["status"], "working");
    EXPECT_EQ(ev["phase"], "answer_check");
    EXPECT_EQ(ev["message"], "Checking the answer");
    EXPECT_EQ(ev["retracts_answer"], true);
}

// ===========================================================================
// Processing Reset
// ===========================================================================

TEST(JsonEventHandlerTest, ProcessingStartResetsCounters) {
    JsonEventOutputHandler handler;

    // Run some steps/tools to accumulate counts
    {
        CoutCapture cap;
        handler.printStepHeader(1, 10);
        handler.printToolUsage("bash_execute");
        handler.printToolComplete();
        handler.printStepHeader(2, 10);
    }

    // Reset
    {
        CoutCapture cap;
        handler.printProcessingStart("new query", 20, "model");
        // No event emitted for processingStart
        EXPECT_TRUE(cap.str().empty());
    }

    // Final answer should have reset counters
    CoutCapture cap;
    handler.printFinalAnswer("Result");
    auto ev = cap.first();
    EXPECT_EQ(ev["steps"], 0);
    EXPECT_EQ(ev["tools_used"], 0);
}

// ===========================================================================
// Generic prettyPrintJson (not Tool Args or Tool Result)
// ===========================================================================

TEST(JsonEventHandlerTest, GenericPrettyPrintJson) {
    JsonEventOutputHandler handler;
    CoutCapture cap;
    handler.prettyPrintJson({{"key", "value"}}, "Custom");
    auto ev = cap.first();
    EXPECT_EQ(ev["type"], "status");
    EXPECT_EQ(ev["status"], "info");
}

// ===========================================================================
// Full Query Simulation
// ===========================================================================

TEST(JsonEventHandlerTest, FullQueryFlow) {
    JsonEventOutputHandler handler;
    CoutCapture cap;

    handler.printProcessingStart("list files", 10, "Qwen3-4B");
    handler.printStepHeader(1, 10);
    handler.printThought("I need to list the files in the current directory.");
    handler.printGoal("List files");
    handler.printToolUsage("bash_execute");
    handler.prettyPrintJson({{"command", "ls"}}, "Tool Args");
    handler.startProgress("Executing bash_execute");
    handler.stopProgress();
    handler.printToolComplete();
    handler.prettyPrintJson({{"status", "success"}, {"stdout", "file1.txt\nfile2.txt"}}, "Tool Result");
    handler.printStepHeader(2, 10);
    handler.printFinalAnswer("The directory contains file1.txt and file2.txt.");
    handler.printCompletion(2, 10);

    auto events = cap.lines();

    // Count event types
    int steps = 0, thinking = 0, tool_starts = 0, answers = 0;
    for (const auto& ev : events) {
        if (ev["type"] == "step") ++steps;
        if (ev["type"] == "thinking") ++thinking;
        if (ev["type"] == "tool_start") ++tool_starts;
        if (ev["type"] == "answer") ++answers;
    }

    EXPECT_EQ(steps, 2);
    EXPECT_EQ(thinking, 1);
    EXPECT_EQ(tool_starts, 1);
    EXPECT_EQ(answers, 1);

    // Verify last event is completion
    EXPECT_EQ(events.back()["type"], "status");
    EXPECT_EQ(events.back()["status"], "complete");
}

// ===========================================================================
// Stdio schema: the `gaiacpp --stdio` contract from the library
// ===========================================================================

namespace {

namespace fs = std::filesystem;
constexpr auto kWait = std::chrono::seconds(30);

// Collects written lines from any thread and lets a test wait, bounded, for them.
class LineSink : public std::streambuf {
public:
    std::vector<std::string> lines() {
        std::lock_guard<std::mutex> lock(m_);
        return lines_;
    }
    std::vector<json> events() {
        std::vector<json> out;
        for (const auto& l : lines()) out.push_back(json::parse(l));
        return out;
    }
    // The nth event of `type` (1-based), or null after kWait.
    json waitFor(const std::string& type, size_t nth = 1) {
        json found;
        std::unique_lock<std::mutex> lock(m_);
        cv_.wait_for(lock, kWait, [&] {
            size_t seen = 0;
            for (const auto& l : lines_) {
                const json e = json::parse(l, nullptr, false);
                if (e.is_object() && e.value("type", "") == type && ++seen == nth) {
                    found = e;
                    return true;
                }
            }
            return false;
        });
        return found;
    }
    size_t count(const std::string& type) {
        size_t n = 0;
        for (const auto& e : events()) n += e.value("type", "") == type;
        return n;
    }

protected:
    int_type overflow(int_type c) override {
        if (traits_type::eq_int_type(c, traits_type::eof())) return c;
        std::lock_guard<std::mutex> lock(m_);
        if (c == '\n') {
            lines_.push_back(line_);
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
    std::vector<std::string> lines_;
};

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

JsonEventOptions stdioOptions(std::ostream& out) {
    JsonEventOptions o;
    o.schema = JsonEventSchema::Stdio;
    o.out = &out;
    return o;
}

json wireSpec() {
    std::ifstream in(std::string(GAIA_REPO_FIXTURES_DIR) + "/stdio/gaia_stdio_wire.json");
    return json::parse(in)["events"];
}

// Every line is one JSON object of a type, and with keys, the stdio contract lists.
void expectStdioContract(const std::vector<std::string>& lines) {
    static const json spec = wireSpec();
    for (const auto& line : lines) {
        json e;
        ASSERT_NO_THROW(e = json::parse(line)) << "not one JSON value: " << line.substr(0, 200);
        ASSERT_TRUE(e.is_object()) << line.substr(0, 200);
        const std::string type = e.value("type", "");
        ASSERT_TRUE(spec.contains(type)) << "not a stdio event type: " << type;
        std::set<std::string> keys = {"type"};
        for (const auto& [list, names] : spec[type].items()) {
            if (list == "fields" || list.find("extension") != std::string::npos) {
                for (const auto& k : names) keys.insert(k.get<std::string>());
            }
        }
        if (spec[type].contains("not_sent_over_stdio")) {
            for (const auto& k : spec[type]["not_sent_over_stdio"]) keys.erase(k.get<std::string>());
        }
        for (const auto& [key, _] : e.items()) {
            EXPECT_TRUE(keys.count(key)) << type << " carries '" << key << "', which the contract doesn't list";
        }
    }
}

// The event for a warning the apps show in the reader's language, as every reader of the wire expects it.
json keyedWarningSample() {
    std::ifstream in(std::string(GAIA_REPO_FIXTURES_DIR) + "/stdio/gaia_stdio_wire.json");
    return json::parse(in)["samples"]["keyed_warning"];
}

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

std::string answerReply(const std::string& text) { return reply({{"role", "assistant"}, {"content", text}}); }

// An agent with one CONFIRM tool that counts its runs.
class GatedAgent : public Agent {
public:
    using Agent::Agent;
    std::atomic<int> ran{0};
    void initForTest() { init(); }

protected:
    void registerTools() override {
        toolRegistry().registerTool(
            "write", "Write a file",
            [this](const json&) -> json {
                ++ran;
                return json{{"status", "success"}, {"message", "saved"}};
            },
            {{"path", ToolParamType::STRING, true, "The file"}}, false, ToolPolicy::CONFIRM);
    }
    std::string getSystemPrompt() const override { return "test"; }
};

// An agent with one CONFIRM connector (MCP) tool that counts its runs.
class McpGatedAgent : public Agent {
public:
    using Agent::Agent;
    std::atomic<int> ran{0};
    void initForTest() { init(); }

protected:
    void registerTools() override {
        ToolInfo info;
        info.name = "mcp_tide_tide_height";
        info.description = "Connector tool";
        info.policy = ToolPolicy::CONFIRM;
        info.allowAlways = true;
        info.mcpServer = "tide";
        info.mcpToolName = "tide_height";
        info.callback = [this](const json&) -> json {
            ++ran;
            return json{{"status", "success"}, {"message", "tide read"}};
        };
        toolRegistry().registerTool(std::move(info));
    }
    std::string getSystemPrompt() const override { return "test"; }
};

AgentConfig mockConfig(const bench::MockLlmServer& mock) {
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "Gemma-4-E4B-it-GGUF";  // native tool calling
    cfg.maxSteps = 6;
    cfg.silentMode = true;
    cfg.streaming = false;
    cfg.llmRetries = 0;
    return cfg;
}

// A gated agent with the handler attached and installed; start() runs a turn on its own thread.
struct GatedRun {
    bench::MockLlmServer mock;
    LineSink sink;
    std::ostream out{&sink};
    GatedAgent agent{mockConfig(mock)};
    JsonEventOutputHandler* handler = nullptr;
    std::thread turn;
    json result;

    explicit GatedRun(JsonEventOptions options = {}) {
        agent.initForTest();
        agent.setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
        options.schema = JsonEventSchema::Stdio;
        options.out = &out;
        auto h = std::make_unique<JsonEventOutputHandler>(options);
        handler = h.get();
        handler->attach(agent);
        agent.setOutputHandler(std::move(h));
    }
    void start(const std::string& query = "save it") {
        turn = std::thread([this, query] {
            result = agent.processQuery(query);
            handler->emitRunResult(result);
        });
    }
    void join() {
        if (turn.joinable()) turn.join();
    }
    ~GatedRun() {
        handler->cancelConfirmations();  // a failed assertion must not leave the turn waiting
        join();
    }
};

// GatedRun with the connector agent: same loop, a tool carrying MCP metadata.
struct McpGatedRun {
    bench::MockLlmServer mock;
    LineSink sink;
    std::ostream out{&sink};
    McpGatedAgent agent{mockConfig(mock)};
    JsonEventOutputHandler* handler = nullptr;
    std::thread turn;
    json result;

    McpGatedRun() {
        agent.initForTest();
        agent.setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
        JsonEventOptions options;
        options.schema = JsonEventSchema::Stdio;
        options.out = &out;
        auto h = std::make_unique<JsonEventOutputHandler>(options);
        handler = h.get();
        handler->attach(agent);
        agent.setOutputHandler(std::move(h));
    }
    void start(const std::string& query = "read the tide") {
        turn = std::thread([this, query] {
            result = agent.processQuery(query);
            handler->emitRunResult(result);
        });
    }
    void join() {
        if (turn.joinable()) turn.join();
    }
    ~McpGatedRun() {
        handler->cancelConfirmations();
        join();
    }
};

bool isHex16(const std::string& s) {
    return s.size() == 16 && std::all_of(s.begin(), s.end(), [](char c) {
               return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f');
           });
}

}  // namespace

TEST(JsonEventStdio, ToolCallResultPreviewAndFinalFollowTheContract) {
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOutputHandler h(stdioOptions(out));
    h.printProcessingStart("q", 10, "m");
    h.printStepHeader(1, 10);  // the stdio server sends steps only with --dev
    h.printThought("hidden");
    h.printToolUsage("file_read");
    h.prettyPrintJson({{"path", "/work/inventory.py"}}, "Tool Args");
    h.prettyPrintJson({{"path", "/work/inventory.py"}, {"lines", 2}, {"content", "a\nb"}}, "Tool Result");
    h.printToolComplete();
    h.emitRunResult({{"status", "success"}, {"result", "Two lines."}, {"steps_taken", 2}, {"tool_calls", 1},
                     {"usage", {{"prompt_tokens", 2100}, {"cached_tokens", 900}, {"completion_tokens", 60}}}});
    const auto lines = sink.lines();
    expectStdioContract(lines);
    const auto ev = sink.events();
    ASSERT_EQ(ev.size(), 4u) << json(lines).dump();
    EXPECT_EQ(ev[0], json({{"type", "status"}, {"message", "Thinking"}}));
    EXPECT_EQ(ev[1], json({{"type", "tool_call"},
                           {"tool", "file_read"},
                           {"args", {{"path", "/work/inventory.py"}}},
                           {"narration", "Reading /work/inventory.py"}}));
    EXPECT_EQ(ev[2]["type"], "tool_result");
    EXPECT_EQ(ev[2]["tool"], "file_read");
    EXPECT_EQ(ev[2]["preview"], "Read 2 lines from inventory.py");
    EXPECT_EQ(ev[2]["data"]["lines"], 2);
    EXPECT_EQ(ev[3], json({{"type", "final"},
                           {"answer", "Two lines."},
                           {"usage",
                            {{"steps", 2}, {"input_tokens", 2100}, {"cached_tokens", 900}, {"tokens", 60},
                             {"tools_used", 1}}}}));
}

TEST(JsonEventStdio, APartialTurnOnlyReportsMeasuredUsageEvenWhenStopped) {
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOutputHandler h(stdioOptions(out));
    const json reported = {{"input_tokens", 150}, {"cached_tokens", 20}, {"output_tokens", 0}};
    const json partial = {{"prompt_tokens", 1200}, {"completion_tokens", 290}, {"estimated", true}};
    for (const std::string status : {"success", "cancelled"}) {
        json counts = partial;
        counts["reported"] = reported;
        h.emitRunResult({{"status", status}, {"result", "ok"}, {"usage", counts}});
    }
    h.emitRunResult({{"status", "success"}, {"result", "ok"}, {"usage", partial}});
    expectStdioContract(sink.lines());
    const auto events = sink.events();
    ASSERT_EQ(events.size(), 3u);
    for (size_t i = 0; i < 2; ++i) {
        EXPECT_EQ(events[i].at("usage"), (json{{"estimated", true}, {"input_tokens", 150},
                                               {"cached_tokens", 20}, {"tokens", 0}, {"reported", reported}}));
    }
    EXPECT_EQ(events.back().at("usage"), (json{{"estimated", true}}));
}

TEST(JsonEventStdio, AKeyedWarningCarriesItsLevelKeyAndParams) {
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOutputHandler h(stdioOptions(out));
    const json want = keyedWarningSample();
    h.printStreamToken("Before it.");
    static_cast<OutputHandler&>(h).printKeyedWarning(want["message"], want["key"], want["params"]);
    const auto ev = sink.events();
    ASSERT_EQ(ev.size(), 2u) << json(sink.lines()).dump();
    EXPECT_EQ(ev[0]["type"], "token") << "text already said comes first";
    EXPECT_EQ(ev[1], want);
    expectStdioContract(sink.lines());
}

TEST(JsonEventStdio, FinalReportsClearedToolResultsOnlyWhenSomeWereCleared) {
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOutputHandler h(stdioOptions(out));
    h.emitRunResult({{"status", "success"}, {"result", "a"}, {"steps_taken", 9}, {"tool_calls", 8},
                     {"cleared_tool_results", 3}, {"cleared_tool_tokens", 5120}});
    h.emitRunResult({{"status", "success"}, {"result", "b"}, {"steps_taken", 1},
                     {"cleared_tool_results", 0}, {"cleared_tool_tokens", 0}});
    h.emitRunResult({{"status", "cancelled"}, {"result", "c"}, {"cleared_tool_results", 2}});
    expectStdioContract(sink.lines());
    const auto ev = sink.events();
    ASSERT_EQ(ev.size(), 3u);
    EXPECT_EQ(ev[0]["usage"]["cleared_tool_results"], 3);
    EXPECT_EQ(ev[0]["usage"]["cleared_tool_tokens"], 5120);
    EXPECT_FALSE(ev[1]["usage"].contains("cleared_tool_results")) << "a count of zero is left out";
    EXPECT_FALSE(ev[1]["usage"].contains("cleared_tool_tokens"));
    EXPECT_EQ(ev[2], json({{"type", "final"}, {"answer", ""}})) << "a stopped turn reports nothing";
}

TEST(JsonEventStdio, PreviewAndNarrationAreTheStdioServersOwn) {
    EXPECT_EQ(toolResultPreview("bash_execute", {{"exit_code", 0}, {"stdout", ""}}), "Finished with no output");
    EXPECT_EQ(toolResultPreview("bash_execute", {{"exit_code", 2}, {"stderr", "boom"}}), "Failed (exit 2): boom");
    EXPECT_EQ(toolResultPreview("file_write", {{"path", "C:\\w\\a.txt"}, {"bytes_written", 1}}),
              "Saved a.txt (1 byte)");
    EXPECT_EQ(toolResultPreview("file_write", {{"path", "C:\\w\\a.txt"}, {"bytes_written", 7}, {"file_bytes", 13}}),
              "Added 7 bytes to a.txt");
    EXPECT_EQ(toolResultPreview("web_search", {{"results", json::array()}}), "No results found");
    EXPECT_EQ(toolResultPreview("x", {{"error", "nope"}, {"message", "m"}}), "nope");
    EXPECT_EQ(toolResultPreview("x", {{"a_b", 1}, {"nested", {{"k", 1}}}}), "Done");
    EXPECT_EQ(toolResultPreview("x", json::array({1, 2})), "Done");
    EXPECT_EQ(toolResultPreview("x", json::object()), "Done");
    EXPECT_EQ(toolResultPreview("x", std::string(300, 'y')), std::string(200, 'y') + "…");
    EXPECT_EQ(toolNarration("delegate_task", {{"tasks", json::array({1, 2})}}), "Handing 2 tasks to helpers");
    EXPECT_EQ(toolNarration("search_skill_hub", json::object()), "Searching skills");
    EXPECT_EQ(toolNarration("unknown_tool", json::object()), "");
    EXPECT_EQ(toolNarration("file_search", {{"pattern", "*"}}), "Searching files");
    EXPECT_EQ(toolNarration("file_search", {{"pattern", "*"}, {"largest", true}}), "Adding up folder sizes");
}

// The replies these tools really send: fields for the model, with no line for a person.
TEST(JsonEventStdio, AResultOfFieldsIsShownInWordsNeverAsItsFields) {
    const json skill = {{"status", "success"}, {"name", "data-explore"}, {"directory", "C:\\s\\data-explore"},
                        {"tier", "unverified"}, {"instructions", "# Data Explore\nAn LLM reading numbers"}};
    EXPECT_EQ(toolResultPreview("load_skill", skill), "Loaded the data-explore skill");
    EXPECT_EQ(toolResultPreview("some_new_tool", skill), "Done") << "an unknown tool shows none of its fields";
    EXPECT_EQ(toolResultPreview("unload_skill", {{"status", "success"}, {"name", "coding"}}), "Closed the coding skill");
    EXPECT_EQ(toolResultPreview("load_skill", {{"status", "error"}, {"error", "No skill"}}), "No skill");
    EXPECT_EQ(toolResultPreview("search_tools", {{"status", "success"}, {"tools", json::array({"a", "b"})},
                                                 {"skills", json::array({{{"name", "s"}}})}, {"docs", "a(x)"},
                                                 {"next_step", "Call a tool above directly"}}),
              "Found 2 tools and 1 skill");
    EXPECT_EQ(toolResultPreview("search_tools", {{"status", "success"}, {"tools", json::array()},
                                                 {"skills", json::array()}, {"message", "use search_skill_hub."}}),
              "Nothing matches");
    EXPECT_EQ(toolResultPreview("search_skill_hub", {{"status", "success"}, {"results", json::array({{{"name", "s"}}})}}),
              "Found 1 skill");
    EXPECT_EQ(toolResultPreview("remember", {{"status", "success"}, {"id", "9f"}}), "Saved to memory");
    EXPECT_EQ(toolResultPreview("update_memory", {{"status", "success"}}), "Updated the memory");
    EXPECT_EQ(toolResultPreview("update_memory", {{"status", "success"}, {"message", "Replaced one entry."}}),
              "Replaced one entry.");
    EXPECT_EQ(toolResultPreview("remember", {{"status", "skipped"}, {"message", "Not stored: tell them."}}),
              "Not saved to memory");
    EXPECT_EQ(toolResultPreview("recall", {{"status", "success"}, {"memories", json::array({{{"id", "9f"}}})}, {"count", 1}}),
              "1 memory");
    EXPECT_EQ(toolResultPreview("recall", {{"status", "success"}, {"memories", json::array()}, {"count", 0}}),
              "No memories");
    EXPECT_EQ(toolResultPreview("recall", {{"memories", json::array()}, {"sensitive_withheld", 1}}),
              "1 private memory not shown");
    EXPECT_EQ(toolResultPreview("recall", {{"memories", json::array({{{"id", "9f"}}})}, {"sensitive_withheld", 2}}),
              "1 memory, 2 private memories not shown");
    EXPECT_EQ(toolResultPreview("insert_data", {{"inserted", 3}, {"total_rows", 12}}), "Added 3 rows");
    EXPECT_EQ(toolResultPreview("some_new_tool", {{"status", "error"}, {"error", json::object()}}), "Failed");
    EXPECT_EQ(toolResultPreview("create_automation", {{"status", "success"}, {"id", "9f"}, {"message", "I'll remind you."}}),
              "I'll remind you.");
}

TEST(JsonEventStdio, AToolRunThroughCallToolIsSummedUpAsThatTool) {
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOutputHandler h(stdioOptions(out));
    h.printToolUsage("call_tool");
    h.prettyPrintJson({{"name", "unload_skill"}, {"arguments", {{"name", "coding"}}}}, "Tool Args");
    h.prettyPrintJson({{"status", "success"}, {"name", "coding"}}, "Tool Result");
    EXPECT_EQ(sink.events().back()["preview"], "Closed the coding skill");
}

TEST(JsonEventStdio, ThinkTagsStayOutOfTokensEvenWhenSplit) {
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOutputHandler h(stdioOptions(out));
    h.printProcessingStart("q", 10, "m");
    for (const char* t : {"<thi", "nk>secret</th", "ink>Hel", "lo <", "b>", " world"}) h.printStreamToken(t);
    h.printStreamEnd();
    std::string said;
    for (const auto& e : sink.events()) {
        if (e["type"] == "token") said += e["delta"].get<std::string>();
    }
    EXPECT_EQ(said, "Hello <b> world");
    expectStdioContract(sink.lines());
}

TEST(JsonEventStdio, ReasoningIsSentOnlyToAnEmbedderThatAsksAndInOrder) {
    {
        LineSink sink;
        std::ostream out(&sink);
        JsonEventOutputHandler h(stdioOptions(out));
        h.printReasoningDelta("plain");
        h.printStreamToken("<think>tagged</think>Hi");
        h.printStreamEnd();
        for (const auto& e : sink.events()) EXPECT_NE(e["type"], "reasoning") << "off by default";
        expectStdioContract(sink.lines());
    }
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOptions o = stdioOptions(out);
    o.reasoningDeltas = true;
    JsonEventOutputHandler h(o);
    h.printStreamToken("Before. ");
    h.printReasoningDelta("plain");
    h.printReasoningDelta("");
    for (const char* t : {"<thi", "nk>tag", "ged</th", "ink>After."}) h.printStreamToken(t);
    h.printStreamEnd();
    std::vector<std::string> said;
    for (const auto& e : sink.events()) {
        if (e["type"] == "reasoning") said.push_back("thought:" + e["delta"].get<std::string>());
        if (e["type"] == "token") said.push_back("answer:" + e["delta"].get<std::string>());
    }
    std::string joined;
    for (const auto& s : said) joined += s + "|";
    EXPECT_EQ(joined.find("answer:Before. |thought:plain|"), 0u) << joined;
    EXPECT_NE(joined.find("thought:tag"), std::string::npos) << joined;
    EXPECT_EQ(joined.find("<"), std::string::npos) << "no tag leaks into either: " << joined;
    std::string answer;
    for (const auto& e : sink.events()) {
        if (e["type"] == "token") answer += e["delta"].get<std::string>();
    }
    EXPECT_EQ(answer, "Before. After.");

    // One token that ends the thought and starts the answer keeps that order.
    LineSink one;
    std::ostream oneOut(&one);
    JsonEventOptions oo = stdioOptions(oneOut);
    oo.reasoningDeltas = true;
    JsonEventOutputHandler oneH(oo);
    oneH.printStreamToken("<think>");
    oneH.printStreamToken("plan</think>Answer");
    oneH.printStreamEnd();
    std::string order;
    for (const auto& e : one.events()) {
        if (e["type"] == "reasoning" || e["type"] == "token") order += e["type"].get<std::string>() + ":" + e["delta"].get<std::string>() + "|";
    }
    EXPECT_EQ(order, "reasoning:plan|token:Answer|");
}

// The step list a multi-step ask keeps rides a status line; its bookkeeping call is no tool row.
TEST(JsonEventStdio, AKeptStepListIsAStatusPlanAndItsToolCallIsNotSent) {
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOutputHandler h(stdioOptions(out));
    h.printPlan(json::array({{{"tool", "file_read"}, {"tool_args", {{"path", "a.txt"}}}}}), -1);  // only sketched
    h.printToolUsage("update_plan");
    h.prettyPrintJson(json{{"items", json::array({{{"content", "Gather prices"}, {"status", "completed"}}})}},
                      "Tool Args");
    h.printPlan(json::array({"Gather prices", "Compare trends"}), 1);
    h.prettyPrintJson(json{{"status", "ok"}}, "Tool Result");
    const auto ev = sink.events();
    expectStdioContract(sink.lines());
    ASSERT_EQ(ev.size(), 1u) << sink.lines().size();
    EXPECT_EQ(ev[0], json({{"type", "status"},
                           {"message", ""},
                           {"plan",
                            {{"steps", json::array({{{"description", "Gather prices"}}, {{"description", "Compare trends"}}})},
                             {"current_step", 1}}}}));
}

// A turn whose only call kept its step list used no tools.
TEST(JsonEventStdio, StepListCallsAreNotCountedAsToolsUsed) {
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOutputHandler h(stdioOptions(out));
    const json plan = {{"name", "update_plan"}};
    h.emitRunResult({{"status", "success"}, {"result", "Done."}, {"tool_calls", 2},
                     {"telemetry", {{"tool_calls", json::array({plan, {{"name", "file_read"}}})}}}});
    h.emitRunResult({{"status", "success"}, {"result", "Done."}, {"tool_calls", 1},
                     {"telemetry", {{"tool_calls", json::array({plan})}}}});
    const auto ev = sink.events();
    expectStdioContract(sink.lines());
    ASSERT_EQ(ev.size(), 2u);
    EXPECT_EQ(ev[0]["usage"]["tools_used"], 1) << ev[0].dump();
    EXPECT_FALSE(ev[1].contains("usage") && ev[1]["usage"].contains("tools_used")) << ev[1].dump();
}

TEST(JsonEventStdio, ProviderErrorAccompaniesTheReadableAnswerOnlyOnFailure) {
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOutputHandler h(stdioOptions(out));
    const json refusal = {{"status_code", 404}, {"model", "fireworks.gpt-oss-120b"}};
    const std::string answer = "Fireworks AI doesn't offer gpt-oss-120b any more.";
    h.emitRunResult({{"status", "error"}, {"result", answer}, {"provider_error", refusal}});
    const std::string accountError = "Fireworks AI rejected the API key.";
    h.emitRunResult({{"status", "error"}, {"result", accountError}, {"error_kind", "auth"}});
    h.emitRunResult({{"status", "cancelled"}, {"provider_error", refusal}});
    const auto ev = sink.events();
    expectStdioContract(sink.lines());
    ASSERT_EQ(ev.size(), 3u);
    EXPECT_EQ(ev[0], json({{"type", "final"}, {"answer", answer}, {"failed", true}, {"provider_error", refusal}}));
    EXPECT_EQ(ev[1], json({{"type", "final"}, {"answer", accountError}, {"failed", true}}));
    EXPECT_EQ(ev[2], json({{"type", "final"}, {"answer", ""}}));
}

TEST(JsonEventStdio, AStepErrorIsAStatusAndTheRunEndsInOneTerminalEvent) {
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOutputHandler h(stdioOptions(out));
    h.printError("a step failed");
    h.printWarning("");  // an empty line is not sent
    h.printToolProgress("helpers", "1 of 2 helpers done");
    h.printReasoningProgress(40);
    h.printAnswerRetracted("detail stays out");
    h.emitRunResult({{"status", "error"}, {"result", "Unable to complete task due to LLM error: refused"}});
    h.emitRunResult({{"status", "cancelled"}, {"result", "partial"}});
    h.emitRunError("it threw");
    const auto ev = sink.events();
    expectStdioContract(sink.lines());
    ASSERT_EQ(ev.size(), 7u);
    EXPECT_EQ(ev[0], json({{"type", "status"}, {"message", "a step failed"}}));
    EXPECT_EQ(ev[1], json({{"type", "status"}, {"message", "1 of 2 helpers done"}, {"phase", "helpers"}}));
    EXPECT_EQ(ev[2]["phase"], "reasoning");
    EXPECT_EQ(ev[2]["words"], 40);
    EXPECT_EQ(ev[3]["retracts_answer"], true);
    EXPECT_EQ(ev[3].dump().find("detail stays out"), std::string::npos);
    EXPECT_EQ(ev[4], json({{"type", "error"}, {"detail", "The model server did not answer: refused"}}));
    EXPECT_EQ(ev[5], json({{"type", "final"}, {"answer", ""}}));
    EXPECT_EQ(ev[6], json({{"type", "error"}, {"detail", "it threw"}}));
    EXPECT_THROW(h.emitRunResult("not an object"), std::invalid_argument);
}

// A `final` replaces the streamed text in the terminal UI; an `error` leaves it on screen.
TEST(JsonEventHandlerTest, AReplyCutOffPartWayKeepsItsTextAndEndsInAPlainError) {
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOutputHandler h(stdioOptions(out));
    const std::string note = "The model server stopped before it finished this answer. "
                             "What was already written is kept above. Send your message again.";
    h.printStreamToken("Once upon a time");
    h.emitRunResult({{"status", "error"}, {"result", note}, {"reply_cut", {{"text", "Once upon a time"}, {"detail", "POST failed"}}}});
    const auto ev = sink.events();
    expectStdioContract(sink.lines());
    ASSERT_EQ(ev.size(), 2u);
    EXPECT_EQ(ev[0], json({{"type", "token"}, {"delta", "Once upon a time"}}));
    EXPECT_EQ(ev[1], json({{"type", "error"}, {"detail", note}}));
}

TEST(JsonEventStdio, AFullContextIsAnErrorThatNeverSaysTheServerDidNotAnswer) {
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOutputHandler h(stdioOptions(out));
    h.emitRunResult({{"status", "error"}, {"result", "The window is too small."}, {"context_full", true}});
    const auto ev = sink.events();
    expectStdioContract(sink.lines());
    ASSERT_EQ(ev.size(), 1u);
    EXPECT_EQ(ev[0], json({{"type", "error"}, {"detail", "The window is too small."}}));
}

// The terminal UI keeps a line in the chat only when it carries history_cut.
TEST(JsonEventStdio, TheLineSayingOlderTurnsWereSummarizedIsMarkedToKeep) {
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOutputHandler h(stdioOptions(out));
    h.printHistoryCut("Summarized 3 earlier turns.", 3, 900, false);
    h.printHistoryCut("Couldn't summarize.", 1, 40, true);
    const auto ev = sink.events();
    expectStdioContract(sink.lines());
    ASSERT_EQ(ev.size(), 2u);
    EXPECT_EQ(ev[0], json({{"type", "status"},
                           {"message", "Summarized 3 earlier turns."},
                           {"history_cut", {{"turns", 3}, {"tokens", 900}}}}));
    EXPECT_EQ(ev[1]["history_cut"], json({{"turns", 1}, {"tokens", 40}}));
}

TEST(JsonEventStdio, LegacySchemaHistoryCutIsStillAnInfoOrWarningStatus) {
    JsonEventOutputHandler handler;
    CoutCapture cap;
    handler.printHistoryCut("Summarized 3 earlier turns.", 3, 900, false);
    handler.printHistoryCut("Couldn't summarize.", 1, 40, true);
    const auto ev = cap.lines();
    ASSERT_EQ(ev.size(), 2u);
    EXPECT_EQ(ev[0], json({{"type", "status"}, {"status", "info"}, {"message", "Summarized 3 earlier turns."}}));
    EXPECT_EQ(ev[1], json({{"type", "status"}, {"status", "warning"}, {"message", "Couldn't summarize."}}));
}

TEST(JsonEventStdio, AHugeResultIsCutButItsPreviewIsKept) {
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOutputHandler h(stdioOptions(out));
    h.printToolUsage("file_read");
    h.prettyPrintJson({{"content", std::string(50000, 'z')}}, "Tool Result");
    const json e = sink.waitFor("tool_result");
    EXPECT_EQ(e["data"]["truncated"], true);
    EXPECT_LE(e["data"]["text"].get<std::string>().size(), 20010u);
    EXPECT_EQ(e["preview"], std::string(200, 'z') + "…");
}

TEST(JsonEventStdio, LegacySchemaRefusesStdioOnlyCallsAndBadOptions) {
    JsonEventOutputHandler legacy;
    bench::MockLlmServer mock;
    GatedAgent agent(mockConfig(mock));
    EXPECT_THROW(legacy.attach(agent), std::logic_error);
    EXPECT_THROW(legacy.emitRunResult(json::object()), std::logic_error);
    EXPECT_THROW(legacy.emitRunError("x"), std::logic_error);
    EXPECT_THROW(legacy.requestConfirmation("write", json::object()), std::logic_error);
    JsonEventOptions bad;
    bad.confirmTimeout = std::chrono::milliseconds(0);
    EXPECT_THROW(JsonEventOutputHandler{bad}, std::invalid_argument);
    bad.confirmTimeout = std::chrono::milliseconds(-5);
    EXPECT_THROW(JsonEventOutputHandler{bad}, std::invalid_argument);
}

TEST(JsonEventStdio, LegacySchemaToolProgressIsStillAnInfoStatus) {
    JsonEventOutputHandler handler;
    CoutCapture cap;
    handler.printToolProgress("helpers", "1 of 2");
    handler.printReasoningProgress(10);
    const auto ev = cap.lines();
    ASSERT_EQ(ev.size(), 1u);
    EXPECT_EQ(ev[0], json({{"type", "status"}, {"status", "info"}, {"message", "1 of 2"}}));
}

// ---- the confirmation round trip, through a real agent loop ----

TEST(JsonEventConfirm, AllowRunsTheToolAndForgedLateOrRepeatedAnswersChangeNothing) {
    GatedRun run;
    run.mock.pushResponse(toolCall("write", {{"path", "notes.txt"}}));
    run.mock.pushResponse(answerReply("Saved."));
    std::string why;
    EXPECT_FALSE(run.handler->answerConfirmation("0123456789abcdef", "allow", &why)) << "answered before any card";
    EXPECT_NE(why.find("no open approval"), std::string::npos) << why;
    run.start();
    const json card = run.sink.waitFor("needs_confirmation");
    ASSERT_TRUE(card.is_object());
    EXPECT_EQ(card["run_id"], "run-1");
    EXPECT_EQ(card["action"], "write");
    EXPECT_EQ(card["risk"], "write");
    EXPECT_FALSE(card.contains("always_scope")) << "a tool with no grant scope is not offered 'always'";
    EXPECT_EQ(card["summary"], "Use write\npath: notes.txt");
    const std::string id = card["confirm_id"];
    EXPECT_TRUE(isHex16(id)) << id;
    EXPECT_EQ(run.agent.ran.load(), 0) << "nothing runs before the answer";

    const std::string forged = id.substr(0, 15) + (id.back() == '0' ? "1" : "0");
    EXPECT_FALSE(run.handler->answerConfirmation(forged, "allow", &why)) << "a forged id";
    EXPECT_FALSE(run.handler->answerConfirmation("", "allow", &why)) << "a yes needs the id";
    EXPECT_FALSE(run.handler->answerConfirmation("", "always", &why));
    EXPECT_TRUE(run.handler->answerConfirmation(id, "allow", &why)) << why;
    EXPECT_FALSE(run.handler->answerConfirmation(id, "deny", &why)) << "a second answer to the same card";
    run.join();
    EXPECT_FALSE(run.handler->answerConfirmation(id, "allow", &why)) << "a late answer";
    EXPECT_EQ(run.agent.ran.load(), 1);
    EXPECT_EQ(run.sink.waitFor("final")["answer"], "Saved.");
    EXPECT_EQ(run.sink.count("final") + run.sink.count("error"), 1u);
    expectStdioContract(run.sink.lines());
}

TEST(JsonEventConfirm, McpToolCardCarriesServerAndTool) {
    McpGatedRun run;
    run.mock.pushResponse(toolCall("mcp_tide_tide_height", {{"harbour", "Whitby"}}));
    run.mock.pushResponse(answerReply("Read."));
    run.start();
    const json card = run.sink.waitFor("needs_confirmation");
    ASSERT_TRUE(card.is_object());
    EXPECT_EQ(card.value("mcp_server", ""), "tide");
    EXPECT_EQ(card.value("mcp_tool", ""), "tide_height");
    std::string why;
    EXPECT_TRUE(run.handler->answerConfirmation(card["confirm_id"].get<std::string>(), "allow", &why)) << why;
    run.join();
    EXPECT_EQ(run.agent.ran.load(), 1);
}

TEST(JsonEventConfirm, PlainToolCardOmitsMcpFields) {
    GatedRun run;
    run.mock.pushResponse(toolCall("write", {{"path", "notes.txt"}}));
    run.mock.pushResponse(answerReply("Saved."));
    run.start();
    const json card = run.sink.waitFor("needs_confirmation");
    ASSERT_TRUE(card.is_object());
    EXPECT_FALSE(card.contains("mcp_server")) << "a tool with no connector metadata names no server";
    EXPECT_FALSE(card.contains("mcp_tool")) << "a tool with no connector metadata names no tool";
    std::string why;
    EXPECT_TRUE(run.handler->answerConfirmation(card["confirm_id"].get<std::string>(), "deny", &why)) << why;
    run.join();
    EXPECT_EQ(run.agent.ran.load(), 0);
}

TEST(JsonEventConfirm, UnknownToolCardOmitsMcpFieldsAndStillAnswers) {
    bench::MockLlmServer mock;
    LineSink sink;
    std::ostream out{&sink};
    JsonEventOutputHandler h(stdioOptions(out));
    GatedAgent agent(mockConfig(mock));
    agent.initForTest();
    h.attach(agent);
    std::thread asker([&] { EXPECT_EQ(h.requestConfirmation("ghost_tool", json{{"x", "y"}}), ToolConfirmResult::DENY); });
    const json card = sink.waitFor("needs_confirmation");
    ASSERT_TRUE(card.is_object());
    EXPECT_FALSE(card.contains("mcp_server")) << "missing tool metadata names no server";
    EXPECT_FALSE(card.contains("mcp_tool")) << "missing tool metadata names no tool";
    EXPECT_TRUE(h.answerConfirmation(card["confirm_id"].get<std::string>(), "deny"));
    asker.join();
}

TEST(JsonEventConfirm, EachAnswerMapsToTheResultTheStdioServerGives) {
    struct Case {
        std::string decision;
        bool emptyId;
        int ran;
    };
    // deny, timeout and an unknown spelling never run it; "always" with no grant scope allows the one call.
    for (const Case& c : {Case{"deny", false, 0}, Case{"timeout", false, 0}, Case{"ALLOW", false, 0},
                          Case{"", false, 0}, Case{"deny", true, 0}, Case{"timeout", true, 0},
                          Case{"always", false, 1}}) {
        GatedRun run;
        run.mock.pushResponse(toolCall("write", {{"path", "a.txt"}}));
        run.mock.pushResponse(answerReply("Done."));
        run.start();
        const json card = run.sink.waitFor("needs_confirmation");
        ASSERT_TRUE(card.is_object()) << c.decision;
        std::string why;
        EXPECT_TRUE(run.handler->answerConfirmation(c.emptyId ? "" : card["confirm_id"].get<std::string>(),
                                                    c.decision, &why))
            << c.decision << ": " << why;
        run.join();
        EXPECT_EQ(run.agent.ran.load(), c.ran) << c.decision;
        EXPECT_EQ(run.sink.count("final") + run.sink.count("error"), 1u) << c.decision;
    }
}

TEST(JsonEventConfirm, AControlMessageAnswersAsTheTuiSendsIt) {
    std::string why;
    {
        GatedRun run;
        run.mock.pushResponse(toolCall("write", {{"path", "a.txt"}}));
        run.mock.pushResponse(answerReply("Done."));
        run.start();
        ASSERT_TRUE(run.sink.waitFor("needs_confirmation").is_object());
        EXPECT_FALSE(run.handler->applyControl({{"gaia_control", "full_access"}, {"enabled", true}}, &why));
        EXPECT_NE(why.find("embedder"), std::string::npos) << why;
        EXPECT_FALSE(run.handler->applyControl(json::array({1}), &why));
        EXPECT_FALSE(run.handler->applyControl({{"gaia_control", 7}}, &why));
        // A wrong-typed field is not consent: the open approval is denied.
        EXPECT_FALSE(run.handler->applyControl(
            {{"gaia_control", "tool_decision"}, {"decision", "allow"}, {"confirm_id", 12345}}, &why));
        run.join();
        EXPECT_EQ(run.agent.ran.load(), 0);
    }
    GatedRun ok;
    ok.mock.pushResponse(toolCall("write", {{"path", "a.txt"}}));
    ok.mock.pushResponse(answerReply("Done."));
    ok.start();
    const json card = ok.sink.waitFor("needs_confirmation");
    ASSERT_TRUE(card.is_object());
    EXPECT_TRUE(ok.handler->applyControl(
        {{"gaia_control", "tool_decision"}, {"decision", "allow"}, {"confirm_id", card["confirm_id"]}}, &why))
        << why;
    ok.join();
    EXPECT_EQ(ok.agent.ran.load(), 1);
}

TEST(JsonEventConfirm, AnUnansweredCardTimesOutWithoutRunningTheTool) {
    JsonEventOptions o;
    o.confirmTimeout = std::chrono::milliseconds(50);
    GatedRun run(o);
    run.mock.pushResponse(toolCall("write", {{"path", "a.txt"}}));
    run.mock.pushResponse(answerReply("Not saved."));
    run.start();
    run.join();
    EXPECT_EQ(run.sink.count("needs_confirmation"), 1u);
    EXPECT_EQ(run.agent.ran.load(), 0);
    EXPECT_EQ(run.sink.count("final"), 1u);
}

TEST(JsonEventConfirm, CancelWhileACardIsOpenStopsTheRunAndAsksNoMore) {
    GatedRun run;
    run.mock.pushResponse(toolCall("write", {{"path", "a.txt"}}));
    run.mock.pushResponse(toolCall("write", {{"path", "b.txt"}}));
    run.mock.pushResponse(answerReply("Done."));
    run.start();
    const json card = run.sink.waitFor("needs_confirmation");
    ASSERT_TRUE(card.is_object());
    std::thread([&] { EXPECT_TRUE(run.handler->applyControl({{"gaia_control", "cancel"}})); }).join();
    run.join();
    EXPECT_EQ(run.agent.ran.load(), 0);
    EXPECT_EQ(run.result.value("status", ""), "cancelled") << run.result.dump();
    EXPECT_EQ(run.sink.count("needs_confirmation"), 1u) << "no card after the cancel";
    EXPECT_EQ(run.sink.waitFor("final")["answer"], "");
    std::string why;
    EXPECT_FALSE(run.handler->answerConfirmation(card["confirm_id"], "allow", &why)) << "closed by the cancel";

    // The next run asks again.
    run.mock.clearQueue();
    run.mock.pushResponse(toolCall("write", {{"path", "c.txt"}}));
    run.mock.pushResponse(answerReply("Done."));
    run.start("again");
    const json next = run.sink.waitFor("needs_confirmation", 2);
    ASSERT_TRUE(next.is_object());
    EXPECT_EQ(next["run_id"], "run-2");
    EXPECT_TRUE(run.handler->answerConfirmation(next["confirm_id"], "allow"));
    run.join();
    EXPECT_EQ(run.agent.ran.load(), 1);
}

TEST(JsonEventConfirm, DestroyingTheHandlerReleasesAnOpenCardAndLaterOnesFailClosed) {
    bench::MockLlmServer mock;
    GatedAgent agent(mockConfig(mock));
    agent.initForTest();
    agent.setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
    LineSink sink;
    std::ostream out(&sink);
    // Not the agent's output handler: only its confirm callback.
    auto handler = std::make_unique<JsonEventOutputHandler>(stdioOptions(out));
    handler->attach(agent);
    mock.pushResponse(toolCall("write", {{"path", "a.txt"}}));
    mock.pushResponse(toolCall("write", {{"path", "b.txt"}}));
    mock.pushResponse(answerReply("Done."));
    std::thread turn([&] { agent.processQuery("save"); });
    const bool carded = sink.waitFor("needs_confirmation").is_object();
    handler.reset();
    turn.join();
    ASSERT_TRUE(carded);
    EXPECT_EQ(agent.ran.load(), 0);
    EXPECT_EQ(sink.count("needs_confirmation"), 1u) << "a gone handler writes no card";
}

// ---- adversarial and stress, straight on requestConfirmation ----

TEST(JsonEventConfirm, ManyThreadsRaceToAnswerManyCardsAndEachIsSettledOnce) {
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOutputHandler h(stdioOptions(out));
    constexpr int kCards = 16;
    constexpr int kAnswerers = 8;
    std::vector<ToolConfirmResult> results(kCards, ToolConfirmResult::ALWAYS_ALLOW);
    std::vector<std::thread> askers;
    for (int i = 0; i < kCards; ++i) {
        askers.emplace_back([&, i] { results[i] = h.requestConfirmation("write", {{"path", std::to_string(i)}}); });
    }
    const bool all = sink.waitFor("needs_confirmation", kCards).is_object();
    std::vector<std::string> ids;
    for (const auto& e : sink.events()) ids.push_back(e["confirm_id"]);
    if (!all) {
        h.cancelConfirmations();
        for (auto& a : askers) a.join();
        FAIL() << "only " << ids.size() << " cards";
    }
    ASSERT_EQ(std::set<std::string>(ids.begin(), ids.end()).size(), static_cast<size_t>(kCards)) << "ids are unique";

    std::mutex winnersMutex;
    std::map<std::string, std::string> winners;
    std::vector<std::thread> answerers;
    for (int t = 0; t < kAnswerers; ++t) {
        answerers.emplace_back([&, t] {
            std::mt19937 rng(1234 + t);
            const char* decisions[] = {"allow", "deny", "timeout"};
            for (int k = 0; k < 200; ++k) {
                const std::string& id = ids[rng() % ids.size()];
                const std::string decision = decisions[rng() % 3];
                EXPECT_FALSE(h.answerConfirmation("ffffffffffffffff", "allow")) << "a forged id";
                if (h.answerConfirmation(id, decision)) {
                    std::lock_guard<std::mutex> lock(winnersMutex);
                    EXPECT_FALSE(winners.count(id)) << id << " was settled twice";
                    winners[id] = decision;
                }
            }
        });
    }
    for (auto& a : answerers) a.join();
    for (const auto& id : ids) {
        if (!winners.count(id) && h.answerConfirmation(id, "deny")) winners[id] = "deny";
    }
    for (auto& a : askers) a.join();
    ASSERT_EQ(winners.size(), static_cast<size_t>(kCards));
    // Each card returns the one answer that settled it; map the asker back by its path.
    std::map<std::string, std::string> pathOf;
    for (const auto& e : sink.events()) pathOf[e["confirm_id"]] = e["summary"].get<std::string>().substr(16);
    const std::map<std::string, ToolConfirmResult> expected = {{"allow", ToolConfirmResult::ALLOW_ONCE},
                                                               {"deny", ToolConfirmResult::DENY},
                                                               {"timeout", ToolConfirmResult::UNATTENDED}};
    for (const auto& [id, decision] : winners) {
        const int asker = std::stoi(pathOf[id]);
        EXPECT_EQ(results[asker], expected.at(decision)) << id << " " << decision;
    }
}

TEST(JsonEventConfirm, StressAskAndAnswerInALoop) {
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOutputHandler h(stdioOptions(out));
    std::atomic<bool> done{false};
    std::thread answerer([&] {
        size_t answered = 0;
        while (!done) {
            const auto ev = sink.lines();
            for (; answered < ev.size() && !done; ++answered) {
                const std::string id = json::parse(ev[answered])["confirm_id"];
                const bool yes = id.back() < '8';
                while (!h.answerConfirmation(id, yes ? "allow" : "deny") && !done) std::this_thread::yield();
            }
            std::this_thread::yield();
        }
    });
    for (int i = 0; i < 500; ++i) {
        const ToolConfirmResult r = h.requestConfirmation("write", {{"path", "f"}});
        const std::string id = json::parse(sink.lines()[i])["confirm_id"];
        EXPECT_EQ(r, id.back() < '8' ? ToolConfirmResult::ALLOW_ONCE : ToolConfirmResult::DENY) << i;
    }
    done = true;
    answerer.join();
    EXPECT_EQ(sink.count("needs_confirmation"), 500u);
}

TEST(JsonEventConfirm, AnEndlessTimeoutStillWaitsForTheAnswer) {
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOptions o = stdioOptions(out);
    o.confirmTimeout = (std::chrono::milliseconds::max)();
    JsonEventOutputHandler h(o);
    ToolConfirmResult r = ToolConfirmResult::UNATTENDED;
    std::thread asker([&] { r = h.requestConfirmation("write", json::object()); });
    const json card = sink.waitFor("needs_confirmation");
    std::this_thread::sleep_for(std::chrono::milliseconds(50));
    const bool answered = card.is_object() && h.answerConfirmation(card["confirm_id"], "allow");
    if (!answered) h.cancelConfirmations();
    asker.join();
    ASSERT_TRUE(answered);
    EXPECT_EQ(r, ToolConfirmResult::ALLOW_ONCE) << "an overflowed deadline would have refused it at once";
}

TEST(JsonEventConfirm, AnOutputThatFailsRefusesTheCardNobodyCanSee) {
    std::ostringstream dead;
    dead.setstate(std::ios::badbit);
    JsonEventOutputHandler h(stdioOptions(dead));
    const auto t0 = std::chrono::steady_clock::now();
    EXPECT_EQ(h.requestConfirmation("write", json::object()), ToolConfirmResult::UNATTENDED);
    EXPECT_LT(std::chrono::steady_clock::now() - t0, std::chrono::seconds(5)) << "did not wait for an answer";
    EXPECT_EQ(h.requestConfirmation("write", json::object()), ToolConfirmResult::UNATTENDED);
}

TEST(JsonEventConfirm, TheCardCodesHiddenCharactersAndKeepsTheCommandWhole) {
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOutputHandler h(stdioOptions(out));
    const std::string command =
        "echo ok\x1b[2K\r\nrm -rf x\xE2\x80\xAE" "txt.exe " + std::string(5000, 'a');
    std::thread asker([&] { h.requestConfirmation("bash_execute", {{"command", command}}); });
    const json card = sink.waitFor("needs_confirmation");
    h.answerConfirmation("", "deny");
    asker.join();
    ASSERT_TRUE(card.is_object());
    const std::string s = card["summary"];
    EXPECT_EQ(card["risk"], "execute");
    EXPECT_EQ(s.rfind("echo ok[U+001B][2K\nrm -rf x[U+202E]txt.exe ", 0), 0u) << s.substr(0, 80);
    EXPECT_EQ(s.find('\x1b'), std::string::npos);
    EXPECT_EQ(s.find("\xE2\x80\xAE"), std::string::npos);
    EXPECT_NE(s.find(std::string(5000, 'a')), std::string::npos) << "a command is never cut";

}

// ---- the card is gaiacpp --stdio's card ----

TEST(JsonEventCard, AShellCardCarriesTheWarningUnderTheCommand) {
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOptions o = stdioOptions(out);
    std::vector<std::string> asked;
    o.shellNote = [&asked](const std::string& command) {
        asked.push_back(command);
        return std::string("GAIA can't check where this command reads or writes:\x1b[2K it is opaque.");
    };
    JsonEventOutputHandler h(o);
    std::thread asker([&] { h.requestConfirmation("bash_execute", {{"command", "make all"}}); });
    const json card = sink.waitFor("needs_confirmation");
    h.answerConfirmation("", "deny");
    asker.join();
    ASSERT_TRUE(card.is_object());
    EXPECT_EQ(card["summary"], "make all\n\nGAIA can't check where this command reads or writes:[U+001B][2K it is opaque.");
    EXPECT_EQ(asked, std::vector<std::string>{"make all"});

    // Only a shell command is given a note.
    std::thread other([&] { h.requestConfirmation("write", {{"path", "a"}}); });
    const json second = sink.waitFor("needs_confirmation", 2);
    h.answerConfirmation("", "deny");
    other.join();
    ASSERT_TRUE(second.is_object());
    EXPECT_EQ(second["summary"], "Use write\npath: a");
    EXPECT_EQ(asked.size(), 1u);
}

TEST(JsonEventCard, TheSummaryIsTheStdioServersForEveryKindOfCall) {
    EXPECT_EQ(approvalSummary("take_screenshot", json::object()), "The whole screen");
    EXPECT_EQ(approvalSummary("install_skill", {{"name", "notes"}, {"version", "1.2.0"}}),
              "Install this skill for future chats: notes 1.2.0");
    EXPECT_EQ(approvalSummary("take_screenshot", {{"output_path", "s.png"}}), "The whole screen, saved to s.png");
    EXPECT_EQ(approvalSummary("generate_image", {{"prompt", "a cat\non a mat"}, {"output_path", "c.png"}}),
              "a cat[U+000A]on a mat\nSaved to c.png");
    // A generic tool's multi-line string is shown as an indented block, not one coded line.
    EXPECT_EQ(approvalSummary("send_note", {{"body", "line one\nline two"}, {"to", "ops"}}),
              "Use send note\nbody:\n    line one\n    line two\nto: ops");
    EXPECT_EQ(approvalSummary("allow_path_access", {{"path", "/data"}, {"kind", "folder"}}),
              "Allow GAIA to use the folder /data and everything in it for this session?");
    EXPECT_EQ(approvalSummary("bash_execute", {{"command", "ls"}}, "a note"), "ls\n\na note");
    // A tool name an MCP server chose can't reorder or hide part of the card.
    EXPECT_EQ(approvalSummary("rm_\xE2\x80\xAEtxt.exe\x1b", json::object()), "Use rm [U+202E]txt.exe[U+001B]");
    EXPECT_EQ(toolRisk("wait_for_condition"), "execute");
    EXPECT_EQ(toolRisk("take_screenshot"), "read");
    EXPECT_EQ(grantLabel("bash_execute:cmd:git status"), "Run git status commands");
    EXPECT_EQ(grantLabel("bash_execute:exact:make all"), "Run `make all`");
    EXPECT_EQ(grantLabel("bash_execute:chat:python"), "Run Python code, which can read and change any file you can, start other programs and use the internet");
    EXPECT_EQ(grantLabel("bash_execute:chat:mkdir, python"),
              "Run mkdir, python commands, which can read and change any file you can, start other programs and use the internet");
    EXPECT_EQ(grantLabel("mcp_tool:x"), "Use mcp_tool");
    EXPECT_EQ(grantLabel("run_skill_tool:send-email/create_draft"), "new drafts in your mailbox");
    EXPECT_EQ(grantLabel("run_skill_tool:slide-decks/update_deck_prefs"), "changes to your saved deck style");
    // A connector tool's chat-only grant names the tool and the server it came from.
    EXPECT_EQ(grantLabel("mcp:tide:tide_height"), "tide_height (tide)");
    EXPECT_EQ(grantLabel("mcp:tide"), "tide");
}

// ---- lifetimes: the handler keeps no pointer to the agent ----

TEST(JsonEventLifetime, TheAgentMayGoFirstAndTheHandlerStaysUsable) {
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOutputHandler h(stdioOptions(out));
    std::string url;
    {
        bench::MockLlmServer mock;
        url = mock.baseUrl();
        GatedAgent agent(mockConfig(mock));
        agent.initForTest();
        h.attach(agent);
    }
    // Each of these used to reach through a pointer to the destroyed agent.
    h.cancelConfirmations();
    h.emitRunResult({{"status", "error"}, {"result", "Unable to complete task due to LLM error: gone"}});
    EXPECT_EQ(sink.waitFor("error")["detail"], "The model server at " + url + " did not answer: gone");
    h.printProcessingStart("q", 1, "m");
    std::thread asker([&] { EXPECT_EQ(h.requestConfirmation("write", json::object()), ToolConfirmResult::DENY); });
    ASSERT_TRUE(sink.waitFor("needs_confirmation").is_object());
    EXPECT_TRUE(h.answerConfirmation("", "deny"));
    asker.join();
}

TEST(JsonEventLifetime, AFailedWriteAfterTheAgentIsGoneTouchesNoAgent) {
    std::ostringstream dead;
    dead.setstate(std::ios::badbit);
    JsonEventOutputHandler h(stdioOptions(dead));
    {
        bench::MockLlmServer mock;
        GatedAgent agent(mockConfig(mock));
        agent.initForTest();
        h.attach(agent);
    }
    h.printInfo("nobody reads this");  // a failed write stops the run it was attached to
    EXPECT_EQ(h.requestConfirmation("write", json::object()), ToolConfirmResult::UNATTENDED);
}

TEST(JsonEventLifetime, TheHandlerMayGoFirstAndTheAgentStillRuns) {
    bench::MockLlmServer mock;
    GatedAgent agent(mockConfig(mock));
    agent.initForTest();
    agent.setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
    LineSink sink;
    std::ostream out(&sink);
    {
        JsonEventOutputHandler h(stdioOptions(out));
        h.attach(agent);
    }
    mock.pushResponse(toolCall("write", {{"path", "a.txt"}}));
    mock.pushResponse(answerReply("Not saved."));
    const json result = agent.processQuery("save");
    EXPECT_EQ(result.value("status", ""), "success") << result.dump();
    EXPECT_EQ(agent.ran.load(), 0) << "a gone handler refuses the call";
    EXPECT_EQ(sink.count("needs_confirmation"), 0u);
}

TEST(JsonEventLifetime, AttachKeepsTheEmbeddersEarlierCancelCheck) {
    bench::MockLlmServer mock;
    GatedAgent agent(mockConfig(mock));
    agent.initForTest();
    std::atomic<bool> embedderStop{false};
    agent.setCancelCheck([&embedderStop] { return embedderStop.load(); });
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOutputHandler h(stdioOptions(out));
    h.attach(agent);
    EXPECT_FALSE(agent.isCancelled());
    embedderStop = true;
    EXPECT_TRUE(agent.isCancelled()) << "attach() must not drop a check set before it";
    embedderStop = false;
    h.cancelConfirmations();
    EXPECT_TRUE(agent.isCancelled()) << "the handler's own stop still works";
}

TEST(JsonEventLifetime, ACancelCheckSetAfterAttachLeavesTheHandlersStopWorking) {
    bench::MockLlmServer mock;
    GatedAgent agent(mockConfig(mock));
    agent.initForTest();
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOutputHandler h(stdioOptions(out));
    h.attach(agent);
    std::atomic<bool> embedderStop{false};
    agent.setCancelCheck([&embedderStop] { return embedderStop.load(); });
    agent.setCancelCheck([&embedderStop] { return embedderStop.load(); });  // replacing it again changes nothing
    EXPECT_FALSE(agent.isCancelled());
    embedderStop = true;
    EXPECT_TRUE(agent.isCancelled());
    embedderStop = false;
    agent.setCancelCheck({});
    EXPECT_FALSE(agent.isCancelled());
    h.cancelConfirmations();
    EXPECT_TRUE(agent.isCancelled()) << "setCancelCheck() after attach() dropped the handler's stop";
}

TEST(JsonEventLifetime, AReplacedHandlerNoLongerStopsTheAgent) {
    bench::MockLlmServer mock;
    GatedAgent agent(mockConfig(mock));
    agent.initForTest();
    LineSink sink;
    std::ostream out(&sink);
    {
        JsonEventOutputHandler old(stdioOptions(out));
        old.attach(agent);
        old.cancelConfirmations();
        EXPECT_TRUE(agent.isCancelled());
    }
    JsonEventOutputHandler h(stdioOptions(out));
    h.attach(agent);  // the old handler's callback, and with it its state, is gone
    EXPECT_FALSE(agent.isCancelled()) << "a destroyed handler's stop outlived it";
    h.cancelConfirmations();
    EXPECT_TRUE(agent.isCancelled());
}

TEST(JsonEventLifetime, ManyAddedCancelChecksAllCount) {
    bench::MockLlmServer mock;
    GatedAgent agent(mockConfig(mock));
    agent.initForTest();
    std::vector<std::unique_ptr<std::atomic<bool>>> stops;
    for (int i = 0; i < 500; ++i) {
        stops.push_back(std::make_unique<std::atomic<bool>>(false));
        std::atomic<bool>* stop = stops.back().get();
        agent.addCancelCheck([stop] { return stop->load(); });
        if (i % 7 == 0) agent.setCancelCheck([] { return false; });
    }
    EXPECT_FALSE(agent.isCancelled());
    for (auto& stop : stops) {
        *stop = true;
        ASSERT_TRUE(agent.isCancelled());
        *stop = false;
    }
    EXPECT_FALSE(agent.isCancelled());
}

TEST(JsonEventLifetime, AnOwnedCancelCheckIsReplacedAndDroppedWithItsOwner) {
    bench::MockLlmServer mock;
    GatedAgent agent(mockConfig(mock));
    agent.initForTest();
    auto owner = std::make_shared<int>(0);
    std::atomic<int> calls{0};
    for (int i = 0; i < 100; ++i) {
        agent.addCancelCheck([&calls] { ++calls; return false; }, owner);
    }
    EXPECT_FALSE(agent.isCancelled());
    EXPECT_EQ(calls.load(), 1) << "adding for the same owner must replace, not pile up";
    owner.reset();
    calls = 0;
    EXPECT_FALSE(agent.isCancelled());
    EXPECT_EQ(calls.load(), 0) << "a check ran after its owner was gone";
    // An owner already gone adds nothing, where it used to add a check nothing could remove.
    std::weak_ptr<const void> expired;
    {
        auto brief = std::make_shared<int>(0);
        expired = brief;
    }
    agent.addCancelCheck([&calls] { ++calls; return true; }, expired);
    EXPECT_FALSE(agent.isCancelled());
    EXPECT_EQ(calls.load(), 0);
}

TEST(JsonEventLifetime, AReplacedCheckMayAddACheckAsItIsDestroyed) {
    bench::MockLlmServer mock;
    GatedAgent agent(mockConfig(mock));
    agent.initForTest();
    auto owner = std::make_shared<int>(0);
    struct AddsOnDestroy {
        Agent* agent;
        ~AddsOnDestroy() { if (agent) agent->addCancelCheck([] { return false; }); }
    };
    auto holder = std::make_shared<AddsOnDestroy>(AddsOnDestroy{&agent});
    agent.addCancelCheck([holder] { return false; }, owner);
    holder.reset();
    agent.addCancelCheck([] { return false; }, owner);  // replaces it: the old capture is destroyed here
    EXPECT_FALSE(agent.isCancelled());
}

TEST(JsonEventLifetime, AttachingTheSameHandlerAgainKeepsOneWorkingCheck) {
    bench::MockLlmServer mock;
    GatedAgent agent(mockConfig(mock));
    agent.initForTest();
    LineSink sink;
    std::ostream out(&sink);
    {
        JsonEventOutputHandler h(stdioOptions(out));
        for (int i = 0; i < 1000; ++i) h.attach(agent);
        EXPECT_FALSE(agent.isCancelled());
        h.cancelConfirmations();
        EXPECT_TRUE(agent.isCancelled());
    }
    // At once, not only after the next attach: the agent's confirm callback still holds the state.
    EXPECT_FALSE(agent.isCancelled()) << "a destroyed handler's stop outlived it";
    JsonEventOutputHandler next(stdioOptions(out));
    next.attach(agent);
    next.attach(agent);
    EXPECT_FALSE(agent.isCancelled());
    next.cancelConfirmations();
    EXPECT_TRUE(agent.isCancelled());
}

TEST(JsonEventLifetime, AddingCancelChecksWhileOtherThreadsCheckIsSafe) {
    bench::MockLlmServer mock;
    GatedAgent agent(mockConfig(mock));
    agent.initForTest();
    std::atomic<bool> done{false};
    std::vector<std::thread> readers;
    for (int t = 0; t < 4; ++t) {
        readers.emplace_back([&] {
            while (!done.load()) EXPECT_FALSE(agent.isCancelled());
        });
    }
    std::vector<std::shared_ptr<int>> owners;
    for (int i = 0; i < 600; ++i) {
        owners.push_back(std::make_shared<int>(i));
        agent.addCancelCheck([] { return false; }, owners.back());
        agent.addCancelCheck([] { return false; });
        if (i % 3 == 0) owners[static_cast<size_t>(i / 2)].reset();
    }
    done = true;
    for (auto& r : readers) r.join();
    std::atomic<bool> stop{false};
    agent.addCancelCheck([&stop] { return stop.load(); });
    EXPECT_FALSE(agent.isCancelled());
    stop = true;
    EXPECT_TRUE(agent.isCancelled());
}

// ---- the embedder's policy around a card, and its own sink ----

TEST(JsonEventPolicy, ThePolicySettlesACallWithNoCardOrAsks) {
    std::atomic<int> seen{0};
    std::string mode = "allow";
    JsonEventOptions options;
    options.confirmPolicy = [&](const std::string& tool, const json& args,
                                const std::function<ToolConfirmResult()>& ask) {
        ++seen;
        EXPECT_EQ(tool, "write");
        EXPECT_EQ(args.value("path", ""), "a.txt");
        if (mode == "allow") return ToolConfirmResult::ALLOW_ONCE;
        if (mode == "refuse") return ToolConfirmResult::UNATTENDED;
        return ask();
    };
    GatedRun run(options);
    run.mock.pushResponse(toolCall("write", {{"path", "a.txt"}}));
    run.mock.pushResponse(answerReply("Saved."));
    run.start();
    run.join();
    EXPECT_EQ(run.agent.ran.load(), 1) << "the policy allowed it";
    EXPECT_EQ(run.sink.count("needs_confirmation"), 0u) << "a call the policy settles raises no card";
    std::string why;
    EXPECT_FALSE(run.handler->answerConfirmation("", "deny", &why)) << "the settled approval was left open";

    mode = "refuse";
    run.mock.pushResponse(toolCall("write", {{"path", "a.txt"}}));
    run.mock.pushResponse(answerReply("Not saved."));
    run.start();
    run.join();
    EXPECT_EQ(run.agent.ran.load(), 1);
    EXPECT_EQ(run.sink.count("needs_confirmation"), 0u);

    mode = "ask";
    run.mock.pushResponse(toolCall("write", {{"path", "a.txt"}}));
    run.mock.pushResponse(answerReply("Saved."));
    run.start();
    const json card = run.sink.waitFor("needs_confirmation");
    ASSERT_TRUE(card.is_object());
    EXPECT_TRUE(run.handler->answerConfirmation(card["confirm_id"], "allow"));
    run.join();
    EXPECT_EQ(run.agent.ran.load(), 2);
    EXPECT_EQ(seen.load(), 3);
}

TEST(JsonEventPolicy, AnEmbeddersOwnPromptGoesThroughThePolicyToo) {
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOptions options = stdioOptions(out);
    options.confirmPolicy = [](const std::string& tool, const json&, const std::function<ToolConfirmResult()>& ask) {
        return tool == "allow_path_access" ? ToolConfirmResult::DENY : ask();
    };
    JsonEventOutputHandler h(options);
    EXPECT_EQ(h.requestConfirmation("allow_path_access", {{"path", "C:/x"}}), ToolConfirmResult::DENY);
    EXPECT_EQ(sink.count("needs_confirmation"), 0u);
}

// A refusal sent once the policy has started must reach the card the policy then raises:
// that is what lets an embedder close a session without a card left waiting.
TEST(JsonEventPolicy, ARefusalSentWhileThePolicyDecidesIsNotLost) {
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOptions options = stdioOptions(out);
    options.confirmTimeout = std::chrono::minutes(10);
    JsonEventOutputHandler* handler = nullptr;
    options.confirmPolicy = [&handler](const std::string&, const json&,
                                       const std::function<ToolConfirmResult()>& ask) {
        EXPECT_TRUE(handler->answerConfirmation("", "timeout"));
        return ask();
    };
    JsonEventOutputHandler h(options);
    handler = &h;
    for (int i = 0; i < 300; ++i) {
        ASSERT_EQ(h.requestConfirmation("write", {{"path", "p"}}), ToolConfirmResult::UNATTENDED);
    }
}

TEST(JsonEventPolicy, AThrowingPolicyLeavesNoApprovalOpen) {
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOptions options = stdioOptions(out);
    options.confirmPolicy = [](const std::string&, const json&, const std::function<ToolConfirmResult()>&)
        -> ToolConfirmResult { throw std::runtime_error("policy failed"); };
    JsonEventOutputHandler h(options);
    for (int i = 0; i < 100; ++i) EXPECT_THROW(h.requestConfirmation("write", json::object()), std::runtime_error);
    std::string why;
    EXPECT_FALSE(h.answerConfirmation("", "deny", &why));
    EXPECT_NE(why.find("nothing is waiting"), std::string::npos) << why;
}

// Many threads ask while another flips the policy and refuses: every call ends, none hangs.
TEST(JsonEventPolicy, StressPolicyAndRefusalsFromManyThreads) {
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOptions options = stdioOptions(out);
    options.confirmTimeout = std::chrono::minutes(10);
    std::atomic<bool> closed{false};
    std::atomic<int> asked{0};
    options.confirmPolicy = [&](const std::string&, const json&, const std::function<ToolConfirmResult()>& ask) {
        if (closed) return ToolConfirmResult::UNATTENDED;
        ++asked;
        return ask();
    };
    JsonEventOutputHandler h(options);
    std::atomic<bool> done{false};
    std::thread closer([&] {
        while (!done) {
            closed = true;  // the flag first, then the refusal: the order an embedder must use
            h.answerConfirmation("", "timeout");
            std::this_thread::yield();
            closed = false;
            std::this_thread::yield();
        }
        closed = true;
        h.answerConfirmation("", "timeout");
    });
    std::vector<std::thread> askers;
    std::atomic<int> answered{0};
    for (int t = 0; t < 6; ++t) {
        askers.emplace_back([&] {
            for (int k = 0; k < 300; ++k) {
                EXPECT_EQ(h.requestConfirmation("write", {{"path", "p"}}), ToolConfirmResult::UNATTENDED);
                ++answered;
            }
        });
    }
    // A card raised just after the closer's last refusal would wait: keep refusing until all are in.
    std::thread sweeper([&] {
        while (answered < 6 * 300) {
            h.answerConfirmation("", "timeout");
            std::this_thread::yield();
        }
    });
    for (auto& a : askers) a.join();
    done = true;
    closer.join();
    sweeper.join();
    EXPECT_EQ(answered.load(), 6 * 300);
    EXPECT_EQ(sink.count("needs_confirmation"), static_cast<size_t>(asked.load()));
}

TEST(JsonEventPolicy, TheSinkTakesEveryEventInPlaceOfTheStream) {
    LineSink unused;
    std::ostream out(&unused);
    std::vector<json> got;
    JsonEventOptions options = stdioOptions(out);
    options.sink = [&got](const json& event) { got.push_back(event); };
    {
        JsonEventOutputHandler h(options);
        h.printProcessingStart("q", 5, "m");
        h.printStreamToken("Hi");
        h.printStreamEnd();
        h.emitRunResult({{"status", "success"}, {"result", "Hi"}});
    }
    ASSERT_EQ(got.size(), 3u) << json(got).dump();
    EXPECT_EQ(got[0]["type"], "status");
    EXPECT_EQ(got[1], json({{"type", "token"}, {"delta", "Hi"}}));
    EXPECT_EQ(got[2], json({{"type", "final"}, {"answer", "Hi"}}));
    EXPECT_TRUE(unused.lines().empty()) << "the stream was written beside the sink";
}

// gaiacpp --stdio ends a stopped turn with an empty final and nothing more of the answer.
TEST(JsonEventStdio, AStoppedRunDropsAnswerTextNotSentYet) {
    // Whether the second token is still held depends on the 30 ms batch clock, so try until it is.
    for (int attempt = 0; attempt < 200; ++attempt) {
        LineSink sink;
        std::ostream out(&sink);
        JsonEventOutputHandler h(stdioOptions(out));
        h.printProcessingStart("q", 5, "m");
        h.printStreamToken("first ");
        h.printStreamToken("held back");
        if (sink.count("token") != 1) continue;
        h.emitRunResult({{"status", "cancelled"}, {"result", ""}});
        const auto ev = sink.events();
        ASSERT_EQ(ev.size(), 3u) << json(sink.lines()).dump();
        EXPECT_EQ(ev[1], json({{"type", "token"}, {"delta", "first "}}));
        EXPECT_EQ(ev[2], json({{"type", "final"}, {"answer", ""}}));
        h.printProcessingStart("q", 5, "m");
        h.emitRunResult({{"status", "success"}, {"result", "ok"}});
        EXPECT_EQ(sink.count("token"), 1u) << "the dropped text came back in the next run";
        return;
    }
    FAIL() << "the second token was never held back";
}

TEST(JsonEventLifetime, CancelRacingTheAgentsDestructionIsSafe) {
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOutputHandler h(stdioOptions(out));
    bench::MockLlmServer mock;
    for (int i = 0; i < 200; ++i) {
        auto agent = std::make_unique<GatedAgent>(mockConfig(mock));
        h.attach(*agent);
        std::atomic<bool> go{true};
        std::thread canceller([&] {
            while (go) h.cancelConfirmations();
        });
        agent.reset();
        go = false;
        canceller.join();
    }
    SUCCEED();
}

// ---- requestConfirmation from another thread while tokens stream ----

TEST(JsonEventThreads, CardsFromOtherThreadsDoNotTearTheStreamedAnswer) {
    LineSink sink;
    std::ostream out(&sink);
    JsonEventOutputHandler h(stdioOptions(out));
    std::atomic<bool> done{false};
    std::thread denier([&] {
        while (!done) {
            h.answerConfirmation("", "deny");
            std::this_thread::yield();
        }
    });
    std::vector<std::thread> askers;
    for (int t = 0; t < 4; ++t) {
        askers.emplace_back([&] {
            for (int k = 0; k < 50; ++k) h.requestConfirmation("write", {{"path", "p"}});
        });
    }
    std::string sent;
    for (int i = 0; i < 20000; ++i) {
        const std::string token = "t" + std::to_string(i) + " ";
        sent += token;
        h.printStreamToken(token);
    }
    h.printStreamEnd();
    for (auto& a : askers) a.join();
    done = true;
    denier.join();
    std::string said;
    for (const auto& e : sink.events()) {
        if (e["type"] == "token") said += e["delta"].get<std::string>();
    }
    EXPECT_EQ(said, sent) << "every token once, in order";
    EXPECT_EQ(sink.count("needs_confirmation"), 200u);
}

// Random tool names, arguments, results and tokens: every line stays one valid JSON object.
TEST(JsonEventFuzz, EveryLineIsOneValidJsonObjectWhateverTheInput) {
    std::mt19937 rng(20261203);
    const std::vector<std::string> pieces = {
        "a", "\n", "\r", "\t", std::string("\x00", 1), "\x1b[2K", "\x7f", "\xC0", "\xFF", "\xE2\x80",
        "\xE2\x80\xAE", "\xF0\x9F\x98\x80", "\xED\xA0\x80", "{", "\"", "\\", "</think>", "<think>",
        "\xEF\xBB\xBF", "\xF3\xA0\x80\x81", "\xC3\xA9", "\xC2\x85"};
    auto randomText = [&](size_t maxLen) {
        std::string s;
        const size_t len = rng() % (maxLen + 1);
        while (s.size() < len) {
            if (rng() % 4 == 0) {
                s += static_cast<char>(rng() % 256);
            } else {
                s += pieces[rng() % pieces.size()];
            }
        }
        return s;
    };
    auto randomValue = [&](size_t maxLen) -> json {
        switch (rng() % 5) {
            case 0: return randomText(maxLen);
            case 1: return static_cast<long long>(rng()) - (1LL << 31);
            case 2: return json{{randomText(8), randomText(maxLen)}, {"exit_code", static_cast<int>(rng() % 3)}};
            case 3: return json::array({randomText(maxLen), nullptr, true});
            default: return nullptr;
        }
    };

    LineSink sink;
    std::ostream out(&sink);
    JsonEventOutputHandler h(stdioOptions(out));
    std::atomic<bool> done{false};
    std::thread denier([&] {
        while (!done) {
            h.answerConfirmation("", "deny");
            std::this_thread::yield();
        }
    });
    for (int i = 0; i < 3000; ++i) {
        const std::string tool = rng() % 3 == 0 ? std::string("bash_execute") : randomText(24);
        const size_t big = rng() % 50 == 0 ? 60000 : 64;
        json args = json::object();
        for (int k = rng() % 4; k > 0; --k) args[randomText(10)] = randomValue(big);
        if (rng() % 2) args["command"] = randomText(big);
        switch (rng() % 7) {
            case 0: h.printProcessingStart(randomText(16), 5, "m"); break;
            case 1:
                h.printToolUsage(tool);
                h.prettyPrintJson(args, "Tool Args");
                break;
            case 2: h.prettyPrintJson(randomValue(big), "Tool Result"); break;
            case 3: h.printStreamToken(randomText(32)); break;
            case 4: h.printInfo(randomText(64)); break;
            case 5: h.requestConfirmation(tool, rng() % 5 ? args : randomValue(32)); break;
            default: h.printStreamEnd(); break;
        }
    }
    h.emitRunResult({{"status", "success"}, {"result", randomText(200)}});
    done = true;
    denier.join();
    const auto lines = sink.lines();
    ASSERT_GT(lines.size(), 1000u);
    expectStdioContract(lines);
    size_t cards = 0;
    for (const auto& line : lines) {
        const json e = json::parse(line);  // throws on invalid UTF-8
        if (e["type"] != "needs_confirmation") continue;
        ++cards;
        const std::string s = e["summary"];
        EXPECT_EQ(s.find('\x1b'), std::string::npos);
        EXPECT_EQ(s.find("\xE2\x80\xAE"), std::string::npos);
        EXPECT_EQ(s.find("\xF3\xA0\x80\x81"), std::string::npos);
        EXPECT_EQ(s.find(std::string("\x00", 1)), std::string::npos);
    }
    EXPECT_GT(cards, 100u);
}

// ---- parity: the same turn through gaiacpp --stdio and through the library ----

namespace {

// Every string in `j` with `from` written as `to`.
json replaced(const json& j, const std::string& from, const std::string& to) {
    if (j.is_string()) {
        std::string s = j.get<std::string>();
        for (size_t at = s.find(from); at != std::string::npos; at = s.find(from, at + to.size())) {
            s.replace(at, from.size(), to);
        }
        return s;
    }
    if (!j.is_structured()) return j;
    json out = j;
    for (auto it = out.begin(); it != out.end(); ++it) *it = replaced(*it, from, to);
    return out;
}

}  // namespace

TEST(JsonEventParity, TheLibraryEmitsWhatGaiacppStdioEmitsForTheSameTurn) {
    std::mt19937_64 rng(std::random_device{}());
    const fs::path base = fs::weakly_canonical(fs::temp_directory_path());
    auto makeAgent = [&](const bench::MockLlmServer& mock, const fs::path& work) {
        AgentConfig c;
        c.baseUrl = mock.baseUrl();
        c.modelId = "mock-model";
        c.silentMode = true;
        c.streaming = false;
        c.maxSteps = 6;
        c.llmRetries = 0;
        c.nativeToolCalls = NativeToolCalls::Always;
        GaiaAgent::Options o;
        o.skills = false;
        o.webTools = false;
        o.documents = false;
        o.vision = false;
        o.memory = false;
        o.workspaceRoots = {work.string()};
        auto agent = std::make_unique<GaiaAgent>(c, o);
        agent->setConfig(c);
        return agent;
    };
    auto script = [&](bench::MockLlmServer& mock, const fs::path& work) {
        mock.pushResponse(toolCall("file_write", {{"path", (work / "out.txt").string()}, {"content", "hi"}}));
        mock.pushResponse(answerReply("Written."));
    };
    // Each event as compared: the run's folder and random id stand as placeholders.
    auto normal = [](std::vector<json> events, const fs::path& work) {
        for (auto& e : events) {
            if (e.contains("confirm_id")) e["confirm_id"] = "<id>";
            e = replaced(e, work.string(), "<work>");
        }
        return events;
    };

    const fs::path workA = base / ("gaia-jsonl-" + std::to_string(rng()));
    fs::create_directories(workA);
    std::vector<json> fromStdio;
    {
        bench::MockLlmServer mock;
        script(mock, workA);
        auto agent = makeAgent(mock, workA);
        PipeBuf inBuf;
        LineSink sink;
        std::istream in(&inBuf);
        std::ostream out(&sink);
        std::ostringstream log;
        StdioOptions so;
        so.agentVersion = "9.9.9";
        so.editRoots = {workA.string()};
        so.memory = false;
        so.nativeTools = NativeToolCalls::Always;
        so.log = &log;
        StdioServer server(*agent, in, out, so);
        std::thread t([&] { server.run(); });
        inBuf.push(json{{"gaia_query", "write it"}}.dump());
        const json card = sink.waitFor("needs_confirmation");
        if (card.is_object()) {
            inBuf.push(json{{"gaia_control", "tool_decision"}, {"decision", "allow"}, {"confirm_id", card["confirm_id"]}}
                           .dump());
        }
        sink.waitFor("final");
        inBuf.close();
        t.join();
        ASSERT_TRUE(card.is_object());
        fromStdio = sink.events();
        ASSERT_FALSE(fromStdio.empty());
        fromStdio.erase(fromStdio.begin());  // the startup line naming the model is the server's own
    }
    EXPECT_TRUE(fs::exists(workA / "out.txt"));

    const fs::path workB = base / ("gaia-jsonl-" + std::to_string(rng()));
    fs::create_directories(workB);
    std::vector<json> fromLibrary;
    {
        bench::MockLlmServer mock;
        script(mock, workB);
        auto agent = makeAgent(mock, workB);
        agent->setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
        LineSink sink;
        std::ostream out(&sink);
        auto wire = stdioOptions(out);
        wire.includeRunStatus = true;  // Match the server's terminal status contract.
        auto events = std::make_unique<JsonEventOutputHandler>(wire);
        JsonEventOutputHandler* h = events.get();
        h->attach(*agent);
        agent->setOutputHandler(std::move(events));
        std::thread t([&] { h->emitRunResult(agent->processQuery("write it")); });
        const json card = sink.waitFor("needs_confirmation");
        if (card.is_object()) {
            EXPECT_TRUE(h->answerConfirmation(card["confirm_id"], "allow"));
        } else {
            h->cancelConfirmations();
        }
        t.join();
        fromLibrary = sink.events();
    }
    EXPECT_TRUE(fs::exists(workB / "out.txt"));
    std::error_code ec;
    fs::remove_all(workA, ec);
    fs::remove_all(workB, ec);

    const auto a = normal(fromStdio, workA), b = normal(fromLibrary, workB);
    EXPECT_EQ(json(a).dump(2), json(b).dump(2));
    bool sawScope = false;
    for (const auto& e : b) sawScope = sawScope || (e["type"] == "needs_confirmation" && e.contains("always_scope"));
    EXPECT_TRUE(sawScope) << "the compared turn holds a card with always_scope";
}
