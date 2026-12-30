// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Runs the built gaiacpp program against a mock model server and checks what
// `-p --output-format json` prints and what GAIA_TURN_LOG records.

#include <gtest/gtest.h>

#include <cctype>
#include <chrono>
#include <ctime>
#include <deque>
#include <filesystem>
#include <iterator>
#include <fstream>
#include <future>
#include <map>
#include <mutex>
#include <set>
#include <sstream>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#ifdef _WIN32
#include <process.h>
#else
#include <unistd.h>
#endif

#include "../agents/gaiacpp/bash_tools.h"
#include "gaia/process.h"
#include "gaia/types.h"
#include "support/mock_llm_server.h"
#include "support/file_age.h"
#include "support/mock_mcp_tools_server.h"
#include "support/wait_until.h"

using gaia::json;

namespace {

namespace fs = std::filesystem;

std::string withUsage(const json& message, int prompt, int cached, int completion) {
    return json{{"choices", json::array({{{"message", message}}})},
                {"usage",
                 {{"prompt_tokens", prompt},
                  {"completion_tokens", completion},
                  {"total_tokens", prompt + completion},
                  {"prompt_tokens_details", {{"cached_tokens", cached}}}}}}
        .dump();
}

json toolCall(const std::string& name, const std::string& argsJson) {
    json args = argsJson;  // arguments travel as a JSON-encoded string
    return {{"role", "assistant"},
            {"content", nullptr},
            {"tool_calls",
             json::array({{{"id", "c1"},
                           {"type", "function"},
                           {"function", {{"name", name}, {"arguments", args}}}}})}};
}

json finalAnswer(const std::string& text) {
    return {{"role", "assistant"}, {"content", text}};
}

class GaiacppCli : public ::testing::Test {
protected:
    void SetUp() override {
        const auto stamp = std::chrono::steady_clock::now().time_since_epoch().count();
        dir_ = fs::temp_directory_path() / ("gaiacpp-cli-" + std::to_string(stamp));
        fs::create_directories(dir_ / "work");
        std::ofstream(dir_ / "work" / "note.txt") << "hello";
    }
    void TearDown() override {
        std::error_code ec;
        fs::remove_all(dir_, ec);
    }

    gaia::ProcessResult run(const bench::MockLlmServer& mock, const std::string& turnLog,
                            const std::string& extraArgs = "",
                            const std::map<std::string, std::string>& extraEnv = {}) {
        std::string bin = GAIACPP_BIN;
        if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
        const std::string cmd = bin + " -p hi -m mock-model --base-url " + mock.baseUrl() +
                                " --native-tools always --output-format json"
                                " --no-memory --no-skills --no-web" + extraArgs;
        std::map<std::string, std::string> env = isolated();
        env["GAIA_TURN_LOG"] = turnLog;
        for (const auto& [name, value] : extraEnv) env[name] = value;
        return gaia::ProcessRunner::run(cmd, 60000, (dir_ / "work").string(), env);
    }

    // No settings file, GAIA install or model server from this machine or shell
    // (a config path that does not exist keeps the user's own settings out).
    std::map<std::string, std::string> isolated() const {
        return {{"GAIACPP_CONFIG", (dir_ / "no-config.json").string()},
                {"GAIA_HOME", (dir_ / "gaia-home").string()},
                {"GAIA_CONFIG_FILE", ""}, {"GAIA_CONFIG_DIR", ""},
                {"LEMONADE_BASE_URL", ""}, {"LEMONADE_API_KEY", ""}, {"GAIA_LEMONADE_EMBEDDED", ""},
                {"GAIA_BASE_URL", ""}, {"GAIA_CPP_BASE_URL", ""}, {"GAIA_API_KEY", ""}, {"GAIA_MODEL_ID", ""},
                {"GAIA_CONTEXT_SIZE", ""}, {"GAIA_CPP_CTX_SIZE", ""},
                {"GAIA_CTX_SIZE", ""}, {"GAIA_MEMORY_DISABLED", ""},
                {"GAIA_AUTO_APPROVE_TOOLS", ""}};
    }

    fs::path dir_;
};

TEST_F(GaiacppCli, JsonOutputAndTurnLogCarryTheSameCounters) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(toolCall("file_read", R"({"path":"note.txt"})"), 1000, 0, 40));
    mock.pushResponse(withUsage(finalAnswer("all done"), 1100, 900, 20));
    const fs::path log = dir_ / "turns.jsonl";

    const gaia::ProcessResult r = run(mock, log.string(), " --no-final-check");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;

    const json out = json::parse(r.stdout_output);
    EXPECT_EQ(out["result"], "all done");
    EXPECT_EQ(out["status"], "success");
    ASSERT_TRUE(out.contains("error_kind")) << out.dump();
    EXPECT_TRUE(out["error_kind"].is_null()) << out.dump();
    EXPECT_EQ(out["num_steps"], 2);
    EXPECT_EQ(out["num_llm_calls"], 2);
    EXPECT_EQ(out["num_tool_calls"], 1);
    EXPECT_EQ(out["error_count"], 0);
    EXPECT_EQ(out["input_tokens"], 2100);
    EXPECT_EQ(out["cached_tokens"], 900);
    EXPECT_EQ(out["output_tokens"], 60);
    EXPECT_EQ(out["peak_context_tokens"], 1120) << "largest single request, not the sum";
    EXPECT_EQ(out["cleared_tool_results"], 0) << "always present in the -p JSON, even at zero";
    EXPECT_EQ(out["cleared_tool_tokens"], 0);
    EXPECT_EQ(out["usage"]["cached_tokens"], 900);

    std::ifstream in(log);
    std::string line, extra;
    ASSERT_TRUE(static_cast<bool>(std::getline(in, line))) << "no turn log line written";
    EXPECT_FALSE(static_cast<bool>(std::getline(in, extra))) << "one run writes one line";
    const json turn = json::parse(line);
    EXPECT_EQ(turn["schema"], "gaiacpp.turn/1");
    EXPECT_FALSE(turn.contains("result")) << "the log keeps counters, not the answer";
    for (const char* key : {"num_steps", "num_llm_calls", "num_tool_calls", "error_count",
                            "input_tokens", "cached_tokens", "output_tokens",
                            "peak_context_tokens", "cleared_tool_results", "cleared_tool_tokens"}) {
        EXPECT_EQ(turn[key], out[key]) << key;
    }
    ASSERT_EQ(turn["llm_calls"].size(), 2u);
    EXPECT_EQ(turn["llm_calls"][1]["step"], 2);
    EXPECT_EQ(turn["llm_calls"][1]["input_tokens"], 1100);
    EXPECT_EQ(turn["llm_calls"][1]["cached_tokens"], 900);
    ASSERT_EQ(turn["tool_calls"].size(), 1u);
    EXPECT_EQ(turn["tool_calls"][0]["name"], "file_read");
    EXPECT_EQ(turn["tool_calls"][0]["step"], 1);
}

TEST_F(GaiacppCli, JsonOutputListsEachToolCallWithMaskedArgumentsAndWhetherItWasRefused) {
    const std::string token = "sk-ant-api03-AUDITSECRET0123456789abcdef";
    bench::MockLlmServer mock;
    const json shell = {{"command", "curl -H \"Authorization: Bearer " + token + "\" https://example.com"}};
    mock.pushResponse(withUsage(toolCall("bash_execute", shell.dump()), 100, 0, 5));
    mock.pushResponse(withUsage(toolCall("file_read", R"({"path":"note.txt"})"), 100, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("all done"), 100, 0, 5));
    const fs::path log = dir_ / "turns.jsonl";

    const gaia::ProcessResult r = run(mock, log.string(), " --no-final-check");
    const json out = json::parse(r.stdout_output);
    ASSERT_TRUE(out["tool_calls"].is_array()) << r.stdout_output;
    ASSERT_EQ(out["tool_calls"].size(), 2u) << r.stdout_output;
    EXPECT_EQ(out["num_tool_calls"], 2);

    const json& refused = out["tool_calls"][0];
    EXPECT_EQ(refused["name"], "bash_execute");
    EXPECT_EQ(refused["refused"], true) << "--no-web refuses curl before it runs";
    EXPECT_EQ(refused["ok"], false);
    EXPECT_EQ(refused["args"].get<std::string>().find("AUDITSECRET"), std::string::npos)
        << "a credential in the arguments reached stdout: " << refused["args"];
    EXPECT_NE(refused["args"].get<std::string>().find("example.com"), std::string::npos)
        << "masking hid more than the credential: " << refused["args"];

    const json& read = out["tool_calls"][1];
    EXPECT_EQ(read["name"], "file_read");
    EXPECT_EQ(read["refused"], false);
    EXPECT_EQ(read["ok"], true);
    EXPECT_EQ(json::parse(read["args"].get<std::string>())["path"], "note.txt");
    EXPECT_EQ(r.stdout_output.find("AUDITSECRET"), std::string::npos);

    std::ifstream in(log);
    std::string line;
    ASSERT_TRUE(static_cast<bool>(std::getline(in, line)));
    EXPECT_EQ(json::parse(line)["tool_calls"], out["tool_calls"]) << "the turn log and stdout list the same calls";
}

TEST_F(GaiacppCli, JsonOutputOfARunWithNoToolCallsHasAnEmptyList) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(finalAnswer("hi there"), 10, 0, 2));
    const gaia::ProcessResult r = run(mock, "", " --no-final-check");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    const json out = json::parse(r.stdout_output);
    ASSERT_TRUE(out.contains("tool_calls")) << r.stdout_output;
    EXPECT_TRUE(out["tool_calls"].is_array());
    EXPECT_TRUE(out["tool_calls"].empty());
}

TEST_F(GaiacppCli, ATraceReadByAPipeCarriesNoColourCodes) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(toolCall("file_read", R"({"path":"note.txt"})"), 100, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("all done"), 100, 0, 5));

    const gaia::ProcessResult r = run(mock, "", " --no-final-check", {{"NO_COLOR", ""}});
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    EXPECT_NE(r.stderr_output.find("] file_read"), std::string::npos) << r.stderr_output;
    EXPECT_EQ(r.stderr_output.find('\x1b'), std::string::npos) << r.stderr_output;
    EXPECT_EQ(r.stdout_output.find('\x1b'), std::string::npos) << r.stdout_output;
}

TEST_F(GaiacppCli, StreamJsonShowsEachStepThenTheFinalRecordOnStdout) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(toolCall("file_read", R"({"path":"note.txt"})"), 100, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("all done"), 100, 0, 5));

    const gaia::ProcessResult r = run(mock, "", " --no-final-check --output-format stream-json");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    std::vector<json> lines;
    std::istringstream in(r.stdout_output);
    for (std::string line; std::getline(in, line);) {
        if (!line.empty()) lines.push_back(json::parse(line));
    }
    ASSERT_GE(lines.size(), 2u) << r.stdout_output;
    EXPECT_EQ(lines[0]["schema"], "gaiacpp.step/1") << r.stdout_output;
    bool sawTool = false;
    for (const auto& line : lines) sawTool = sawTool || line.value("kind", "") == "tool";
    EXPECT_TRUE(sawTool) << r.stdout_output;
    EXPECT_EQ(lines.back()["result"], "all done") << "the final record comes last";
    EXPECT_EQ(lines.back()["status"], "success");
}

// A headless search can wait between retries for minutes. Show progress while it waits.
TEST_F(GaiacppCli, AWaitForSearchIsSaidOnStderrAndInTheStream) {
    const std::string said = "DuckDuckGo is limiting searches. Trying again in ";
    httplib::Server search;
    search.Post("/s", [](const httplib::Request&, httplib::Response& res) {
        res.set_content(R"(<a class="result__a" href="https://example.com/">Example</a>)", "text/html");
    });
    const int port = search.bind_to_any_port("127.0.0.1");
    std::thread serving([&] { search.listen_after_bind(); });
    std::map<std::string, std::string> env = isolated();
    const std::string site = "http://127.0.0.1:" + std::to_string(port);
    env["GAIA_WEB_SEARCH_URL"] = site + "/s";
    env["GAIA_WEB_FETCH_ALLOW_PRIVATE"] = "1";
    env["GAIA_STEP_LOG"] = "";
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    fs::create_directories(dir_ / "gaia-home");
    for (const std::string how : {"text", "json", "stream-json", "text --quiet"}) {
        SCOPED_TRACE(how);
        // Another run was refused, and has seconds left to wait.
        std::ofstream(dir_ / "gaia-home" / "search_wait.json")
            << json{{site, {{"until", std::time(nullptr) + 5}, {"blocked", 1}}}}.dump();
        bench::MockLlmServer mock;
        mock.pushResponse(withUsage(toolCall("web_search", R"({"query":"weather"})"), 100, 0, 5));
        mock.pushResponse(withUsage(finalAnswer("all done"), 100, 0, 5));
        const gaia::ProcessResult r = gaia::ProcessRunner::run(
            bin + " -p hi -m mock-model --base-url " + mock.baseUrl() +
                " --native-tools always --no-memory --no-skills --no-final-check --output-format " + how +
                (how == "stream-json" ? " --trace" : ""),
            60000, (dir_ / "work").string(), env);
        EXPECT_EQ(r.exitCode, 0) << r.stderr_output;
        EXPECT_EQ(r.stderr_output.find(said) != std::string::npos, how != "text --quiet") << r.stderr_output;
        int statusLines = 0;
        std::istringstream in(r.stdout_output);
        for (std::string line; std::getline(in, line);) {
            const json parsed = json::parse(line, nullptr, false);
            if (!parsed.is_object() || parsed.value("kind", "") != "status") continue;
            ++statusLines;
            EXPECT_EQ(parsed.value("schema", ""), "gaiacpp.step/1");
            EXPECT_FALSE(parsed.contains("step"));
            EXPECT_EQ(parsed["phase"], "web_search");
            EXPECT_EQ(parsed["message"].get<std::string>().rfind(said, 0), 0u) << line;
        }
        EXPECT_EQ(statusLines > 0, how == "stream-json") << r.stdout_output;
        if (how != "stream-json") EXPECT_EQ(r.stdout_output.find(said), std::string::npos) << r.stdout_output;
    }
    // Nobody can ask a -p run again, so it waits longer than a chat does.
    std::ofstream(dir_ / "gaia-home" / "search_wait.json")
        << json{{site, {{"until", std::time(nullptr) + 300}, {"blocked", 3}}}}.dump();
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(toolCall("web_search", R"({"query":"weather"})"), 100, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("gave up"), 100, 0, 5));
    const gaia::ProcessResult r = gaia::ProcessRunner::run(
        bin + " -p hi -m mock-model --base-url " + mock.baseUrl() +
            " --native-tools always --no-memory --no-skills --no-final-check",
        10000, (dir_ / "work").string(), env);
    EXPECT_NE(r.stderr_output.find(said), std::string::npos) << r.stderr_output;
    EXPECT_EQ(r.stdout_output.find("gave up"), std::string::npos) << r.stdout_output;
    search.stop();
    serving.join();

    // An automatic trace identifies the wait without copying the progress message.
    bool traced = false;
    for (const auto& file : fs::directory_iterator(dir_ / "gaia-home" / "traces")) {
        std::ifstream log(file.path());
        for (std::string line; std::getline(log, line);) {
            const auto entry = json::parse(line);
            if (entry.value("kind", "") != "status") continue;
            traced = true;
            EXPECT_EQ(entry.value("phase", ""), "web_search");
            EXPECT_FALSE(entry.contains("message"));
            EXPECT_FALSE(entry.contains("step"));
        }
    }
    EXPECT_TRUE(traced);
}

// One reader takes both agents: select(.type == "result") finds the record, and only the record.
TEST_F(GaiacppCli, TheRecordAloneIsTypedResultInJsonAndStreamJson) {
    for (const std::string format : {"json", "stream-json"}) {
        bench::MockLlmServer mock;
        mock.pushResponse(withUsage(toolCall("file_read", R"({"path":"note.txt"})"), 100, 0, 5));
        mock.pushResponse(withUsage(finalAnswer("all done"), 100, 0, 5));
        const gaia::ProcessResult r = run(mock, "", " --no-final-check --output-format " + format);
        ASSERT_EQ(r.exitCode, 0) << format << ": " << r.stderr_output;
        std::vector<json> results;
        std::istringstream in(r.stdout_output);
        for (std::string line; std::getline(in, line);) {
            if (line.empty()) continue;
            const json parsed = json::parse(line);
            if (parsed.value("type", "") == "result") results.push_back(parsed);
        }
        ASSERT_EQ(results.size(), 1u) << format << ": " << r.stdout_output;
        EXPECT_EQ(results[0]["result"], "all done") << format;
    }
}

TEST_F(GaiacppCli, QuietKeepsTheRecordAndDropsTheTrace) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(toolCall("file_read", R"({"path":"note.txt"})"), 100, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("all done"), 100, 0, 5));

    const gaia::ProcessResult r = run(mock, "", " --no-final-check --quiet");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    EXPECT_EQ(r.stderr_output.find("file_read"), std::string::npos) << "the step trace is dropped: " << r.stderr_output;
    const json out = json::parse(r.stdout_output);
    EXPECT_EQ(out["result"], "all done");
}

TEST_F(GaiacppCli, StreamJsonStillWritesTheStepLogFile) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(toolCall("file_read", R"({"path":"note.txt"})"), 100, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("all done"), 100, 0, 5));
    const fs::path steps = dir_ / "steps.jsonl";

    const gaia::ProcessResult r = run(mock, "", " --no-final-check --output-format stream-json",
                                      {{"GAIA_STEP_LOG", steps.string()}});
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    std::ifstream in(steps);
    ASSERT_TRUE(in.good()) << "the step log file was not written under stream-json";
    std::string first;
    ASSERT_TRUE(static_cast<bool>(std::getline(in, first)));
    EXPECT_EQ(json::parse(first)["schema"], "gaiacpp.step/1");
}

TEST_F(GaiacppCli, QuietStillPrintsTheRefusalInTextMode) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(toolCall("bash_execute", R"({"command":"rm note.txt"})"), 100, 0, 5));

    const gaia::ProcessResult r =
        run(mock, "", " --output-format text --quiet --accept-edits --no-final-check");
    ASSERT_EQ(r.exitCode, 1) << r.stderr_output;
    EXPECT_NE(r.stderr_output.find("needs your approval"), std::string::npos)
        << "quiet must keep the one-line failure: " << r.stderr_output;
    EXPECT_EQ(r.stderr_output.find("] bash_execute"), std::string::npos) << r.stderr_output;
}

// Any failed run, not only a refusal: the trace that named the model error went to the null sink.
TEST_F(GaiacppCli, QuietStillPrintsWhyAModelErrorFailedTheRun) {
    bench::MockLlmServer mock;
    for (const std::string format : {"text", "json"}) {
        mock.pushResponse(R"({"error":{"message":"bad request"}})", 400);
        const gaia::ProcessResult r = run(mock, "", " --output-format " + format + " --quiet --no-final-check");
        ASSERT_EQ(r.exitCode, 1) << format << ": " << r.stderr_output;
        EXPECT_NE(r.stderr_output.find("status error"), std::string::npos)
            << format << ": quiet must keep the one-line failure: " << r.stderr_output;
        EXPECT_NE(r.stderr_output.find("LLM error"), std::string::npos) << format << ": " << r.stderr_output;
    }
}

// The library's error carries the TUI's advice; a -p user has --model, not /model.
TEST_F(GaiacppCli, AnUnknownModelNamesTheModelFlagNotTheTuiCommand) {
    const std::string cliHint = "Pick another model with --model, or change the default with "
                                "`gaia config set default_model <model-id>`.";
    for (const std::string format : {"text", "json"}) {
        bench::MockLlmServer mock(/*reportModelLoaded=*/false);
        mock.setLoadStatus(404);
        mock.setLoadError(R"({"error":{"code":"model_not_found","message":"Model 'mock-model' was not found.",)"
                          R"("type":"model_not_found"}})");
        const gaia::ProcessResult r = run(mock, "", " --output-format " + format + " --no-final-check");
        ASSERT_EQ(r.exitCode, 1) << format << ": " << r.stderr_output;
        const std::string answer =
            format == "json" ? json::parse(r.stdout_output).value("result", "") : r.stdout_output;
        EXPECT_NE(answer.find("There is no model called `mock-model`"), std::string::npos) << format << ": " << answer;
        EXPECT_NE(answer.find(cliHint), std::string::npos) << format << ": " << answer;
        for (const std::string& stream : {r.stdout_output, r.stderr_output}) {
            EXPECT_EQ(stream.find("/model in the TUI"), std::string::npos) << format << ": " << stream;
        }
    }
}

TEST_F(GaiacppCli, RateLimitedRetriesAreReportedInTheJsonResult) {
    bench::MockLlmServer mock;
    mock.pushResponse(R"({"error":{"message":"slow down"}})", 429, "0");
    mock.pushResponse(withUsage(finalAnswer("all done"), 100, 0, 3));

    const gaia::ProcessResult r = run(mock, "");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;

    const json out = json::parse(r.stdout_output);
    EXPECT_EQ(out["result"], "all done");
    EXPECT_EQ(out["llm_retries"], 1);
    EXPECT_EQ(out["rate_limited"], 1);
    EXPECT_EQ(mock.requestCount(), 2);
}

TEST_F(GaiacppCli, TraceRespectsExplicitStepLogAndStatsStayOffStdout) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(toolCall("file_read", R"({"path":"note.txt"})"), 1000, 0, 40));
    mock.pushResponse(withUsage(finalAnswer("all done"), 1100, 900, 20));
    const fs::path steps = dir_ / "explicit.jsonl";
    const auto r = run(mock, "", " --trace --show-stats --no-final-check", {{"GAIA_STEP_LOG", steps.string()}});
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    EXPECT_EQ(json::parse(r.stdout_output)["result"], "all done");
    EXPECT_NE(r.stderr_output.find("1000 input tokens, 40 output tokens"), std::string::npos);
    EXPECT_NE(r.stderr_output.find("1100 input tokens, 20 output tokens"), std::string::npos);
    EXPECT_EQ(r.stderr_output.find("[LLM messages]"), std::string::npos);
    EXPECT_FALSE(fs::exists(dir_ / "gaia-home" / "traces"));
    std::ifstream in(steps);
    std::string line;
    ASSERT_TRUE(std::getline(in, line));
    EXPECT_EQ(json::parse(line)["kind"], "llm");
    ASSERT_TRUE(std::getline(in, line));
    const auto tool = json::parse(line);
    EXPECT_EQ(tool["kind"], "tool");
    EXPECT_NE(tool.value("args", "").find("note.txt"), std::string::npos);
}

TEST_F(GaiacppCli, StepLogHasALinePerCallEvenWhenTheTurnFails) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(toolCall("file_read", R"({"path":"note.txt"})"), 1000, 0, 40));
    mock.pushResponse(R"({"error":{"message":"bad request"}})", 400);
    const fs::path steps = dir_ / "steps.jsonl";

    const gaia::ProcessResult r = run(mock, "", "", {{"GAIA_STEP_LOG", steps.string()}});
    EXPECT_EQ(r.exitCode, 1) << r.stderr_output;

    std::ifstream in(steps);
    std::vector<std::string> kinds;
    for (std::string line; std::getline(in, line);) {
        const json step = json::parse(line);
        EXPECT_EQ(step["schema"], "gaiacpp.step/1");
        kinds.push_back(step.value("kind", ""));
    }
    EXPECT_EQ(kinds, (std::vector<std::string>{"llm", "tool", "llm_error"}));
}

// The apps drive --stdio: the step log works there too, and every turn adds its lines.
TEST_F(GaiacppCli, AStdioSessionWritesEachTurnsStepsToTheStepLog) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(toolCall("file_read", R"({"path":"note.txt"})"), 1000, 0, 40));
    mock.pushResponse(withUsage(finalAnswer("hello"), 1100, 900, 20));
    mock.pushResponse(withUsage(finalAnswer("bye"), 1200, 900, 5));
    const fs::path script = dir_ / "stdio.jsonl";
    std::ofstream(script) << json{{"gaia_query", "read it"}}.dump() << "\n" << json{{"gaia_query", "bye"}}.dump() << "\n";
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const std::string cmd = bin + " --stdio -m mock-model --base-url " + mock.baseUrl() +
                            " --native-tools always --no-final-check --no-memory --no-skills --no-web < \"" +
                            script.string() + "\"";
    auto env = isolated();
    const fs::path steps = dir_ / "steps.jsonl";
    env["GAIA_STEP_LOG"] = steps.string();
    const auto r = gaia::ProcessRunner::run(cmd, 60000, (dir_ / "work").string(), env);
    ASSERT_EQ(r.exitCode, 0) << r.stdout_output << r.stderr_output;

    std::ifstream in(steps);
    std::vector<std::string> kinds;
    for (std::string line; std::getline(in, line);) {
        const json step = json::parse(line);
        EXPECT_EQ(step["schema"], "gaiacpp.step/1");
        kinds.push_back(step.value("kind", ""));
    }
    EXPECT_EQ(kinds, (std::vector<std::string>{"llm", "tool", "llm", "llm"})) << r.stdout_output;

    env["GAIA_STEP_LOG"] = (dir_ / "no-such-folder" / "steps.jsonl").string();
    const auto bad = gaia::ProcessRunner::run(cmd, 60000, (dir_ / "work").string(), env);
    EXPECT_NE(bad.exitCode, 0);
    EXPECT_NE(bad.stdout_output.find("Cannot write the step log"), std::string::npos)
        << "the app reads the failure off the wire: " << bad.stdout_output;
    EXPECT_EQ(mock.requestCount(), 3) << "a bad path costs no model time";
}

namespace {
std::vector<json> stepLines(const fs::path& file) {
    std::ifstream in(file);
    std::vector<json> out;
    for (std::string line; std::getline(in, line);) out.push_back(json::parse(line));
    return out;
}
std::vector<std::string> stepKinds(const fs::path& file) {
    std::vector<std::string> kinds;
    for (const json& step : stepLines(file)) {
        EXPECT_EQ(step["schema"], "gaiacpp.step/1");
        kinds.push_back(step.value("kind", ""));
    }
    return kinds;
}
}  // namespace

TEST_F(GaiacppCli, AnInteractiveSessionWritesTheStepLog) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(toolCall("file_read", R"({"path":"note.txt"})"), 1000, 0, 40));
    mock.pushResponse(withUsage(finalAnswer("hello"), 1100, 900, 20));
    std::ofstream(dir_ / "typed.txt") << "read it\nexit\n";
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const std::string cmd = bin + " -m mock-model --base-url " + mock.baseUrl() +
                            " --native-tools always --no-final-check --no-memory --no-skills --no-web < \"" +
                            (dir_ / "typed.txt").string() + "\"";
    auto env = isolated();
    const fs::path steps = dir_ / "steps.jsonl";
    env["GAIA_STEP_LOG"] = steps.string();
    const auto r = gaia::ProcessRunner::run(cmd, 60000, (dir_ / "work").string(), env);
    ASSERT_EQ(r.exitCode, 0) << r.stdout_output << r.stderr_output;
    EXPECT_EQ(stepKinds(steps), (std::vector<std::string>{"llm", "tool", "llm"})) << r.stdout_output;
    const auto bodies = mock.receivedBodies();
    ASSERT_FALSE(bodies.empty());
    EXPECT_EQ(bodies.front().find("Nobody can answer questions in this run."), std::string::npos);
}

TEST_F(GaiacppCli, TheMcpServerWritesEachCallToTheStepLog) {
    const auto call = [](int id, const std::string& name, const json& args) {
        return json{{"jsonrpc", "2.0"}, {"id", id}, {"method", "tools/call"},
                    {"params", {{"name", name}, {"arguments", args}}}}.dump() + "\n";
    };
    std::ofstream(dir_ / "mcp.jsonl") << call(1, "file_read", {{"path", "note.txt"}})
                                      << call(2, "file_read", {{"path", "missing.txt"}});
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const std::string cmd = bin + " --mcp --base-url http://127.0.0.1:9/api/v1 --no-memory --no-skills --no-web < \"" +
                            (dir_ / "mcp.jsonl").string() + "\"";
    auto env = isolated();
    const fs::path steps = dir_ / "steps.jsonl";
    env["GAIA_STEP_LOG"] = steps.string();
    const auto r = gaia::ProcessRunner::run(cmd, 60000, (dir_ / "work").string(), env);
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    ASSERT_EQ(stepKinds(steps), (std::vector<std::string>{"tool", "tool"})) << r.stderr_output;
    const std::vector<json> lines = stepLines(steps);
    EXPECT_EQ(lines[0]["name"], "file_read");
    EXPECT_EQ(lines[0]["ok"], true) << lines[0].dump();
    EXPECT_NE(lines[0]["args"].get<std::string>().find("note.txt"), std::string::npos) << lines[0].dump();
    EXPECT_EQ(lines[1]["ok"], false) << lines[1].dump();
    EXPECT_FALSE(lines[1].value("error", "").empty()) << lines[1].dump();
}

TEST_F(GaiacppCli, LearningOutsideTheSidecarIsRefusedNotIgnored) {
    bench::MockLlmServer mock;
    const gaia::ProcessResult r = run(mock, "", " --learning");
    EXPECT_NE(r.exitCode, 0);
    EXPECT_NE(r.stderr_output.find("--learning only works when gaiacpp runs as the GAIA daemon's sidecar"),
              std::string::npos)
        << r.stderr_output;
    EXPECT_EQ(mock.requestCount(), 0);
}

TEST_F(GaiacppCli, ARunMarksItselfBusyForOtherGaiacppProcessesAndClearsTheMarkWhenDone) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    ASSERT_EQ(run(mock, "").exitCode, 0);
    const fs::path marks = dir_ / "gaia-home" / "cache" / "gaiacpp-turns";
    ASSERT_TRUE(fs::is_directory(marks)) << "the run never said it was mid-turn";
    EXPECT_TRUE(fs::is_empty(marks)) << "a finished run still looks busy to an idle review";
}

TEST_F(GaiacppCli, TurnLogAppendsAcrossRuns) {
    const fs::path log = dir_ / "turns.jsonl";
    for (int i = 0; i < 2; ++i) {
        bench::MockLlmServer mock;
        mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
        ASSERT_EQ(run(mock, log.string()).exitCode, 0);
    }
    std::ifstream in(log);
    std::string line;
    int lines = 0;
    while (std::getline(in, line)) {
        if (!line.empty()) ++lines;
    }
    EXPECT_EQ(lines, 2);
}

TEST_F(GaiacppCli, AHeadlessRunSpeaksWithGaiasVoice) {
    bench::MockLlmServer mock;
    mock.pushResponse(json{{"choices", json::array({{{"message", finalAnswer("ok")}}})}}.dump());
    const gaia::ProcessResult r = run(mock, "");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 1u);
    const std::string system = json::parse(bodies[0])["messages"][0]["content"];
    EXPECT_NE(system.find("An everyday question gets at most three sentences in plain words"), std::string::npos)
        << system.substr(0, 400);
}

TEST_F(GaiacppCli, CountersAreZeroWhenTheServerReportsNoUsage) {
    bench::MockLlmServer mock;
    mock.pushResponse(json{{"choices", json::array({{{"message", finalAnswer("ok")}}})}}.dump());
    const gaia::ProcessResult r = run(mock, "");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    const json out = json::parse(r.stdout_output);
    EXPECT_EQ(out["num_llm_calls"], 1);
    EXPECT_EQ(out["input_tokens"], 0);
    EXPECT_EQ(out["cached_tokens"], 0);
    EXPECT_EQ(out["peak_context_tokens"], 0);
    EXPECT_FALSE(out.contains("usage"));
}

TEST_F(GaiacppCli, AnUnreachableMcpServerStopsTheRunUnlessMarkedOptional) {
    // Port 9 (discard) refuses connections, so the server is certainly unreachable.
    const auto config = [this](bool optional) {
        const fs::path file = dir_ / (optional ? "optional.json" : "required.json");
        json server = {{"url", "http://127.0.0.1:9/mcp"}};
        if (optional) server["optional"] = true;
        std::ofstream(file) << json{{"mcpServers", {{"tools-that-are-down", server}}}}.dump();
        return " --mcp-config \"" + file.string() + "\"";
    };

    bench::MockLlmServer strict;
    strict.pushResponse(json{{"choices", json::array({{{"message", finalAnswer("ok")}}})}}.dump());
    const gaia::ProcessResult refused = run(strict, "", config(false));
    EXPECT_NE(refused.exitCode, 0);
    EXPECT_NE(refused.stderr_output.find("tools-that-are-down"), std::string::npos) << refused.stderr_output;
    EXPECT_NE(refused.stderr_output.find("\"optional\": true"), std::string::npos) << refused.stderr_output;
    EXPECT_EQ(strict.requestCount(), 0);

    bench::MockLlmServer lenient;
    lenient.pushResponse(json{{"choices", json::array({{{"message", finalAnswer("ok")}}})}}.dump());
    const gaia::ProcessResult started = run(lenient, "", config(true));
    ASSERT_EQ(started.exitCode, 0) << started.stderr_output;
    EXPECT_EQ(json::parse(started.stdout_output)["result"], "ok");
    // Starting without it is said out loud, with the server named.
    EXPECT_NE(started.stderr_output.find("'tools-that-are-down'"), std::string::npos) << started.stderr_output;
    EXPECT_NE(started.stderr_output.find("marked optional"), std::string::npos) << started.stderr_output;
    EXPECT_EQ(lenient.requestCount(), 1);
}

std::set<std::string> offeredTools(const std::string& body) {
    std::set<std::string> names;
    for (const auto& t : json::parse(body).value("tools", json::array())) {
        names.insert(t["function"]["name"].get<std::string>());
    }
    return names;
}

TEST_F(GaiacppCli, DisallowedToolsAreNeitherOfferedNorRunAndATypoStopsTheRun) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(toolCall("bash_execute", R"({"command":"echo hi"})"), 100, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("done"), 100, 0, 5));
    // Comma- and space-separated, repeatable, globs: as the Python agent's flag.
    const gaia::ProcessResult r =
        run(mock, "", " --yolo --disallowed-tools \"file_w*,bash_execute\" --disallowed-tools \"git_log git_show\"");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 2u);
    const auto offered = offeredTools(bodies[0]);
    for (const char* off : {"file_write", "bash_execute", "git_log", "git_show"}) {
        EXPECT_FALSE(offered.count(off)) << off << " is still offered";
    }
    EXPECT_TRUE(offered.count("file_read"));
    EXPECT_TRUE(offered.count("git_diff"));
    EXPECT_EQ(bodies[1].find("exit_code"), std::string::npos) << "the withheld shell ran: " << bodies[1];

    bench::MockLlmServer typo;
    const gaia::ProcessResult bad = run(typo, "", " --disallowed-tools no_such_tool");
    EXPECT_EQ(bad.exitCode, 1);
    EXPECT_NE(bad.stderr_output.find("--disallowed-tools: No tool matches no_such_tool. This agent's tools: "),
              std::string::npos)
        << bad.stderr_output;
    EXPECT_EQ(typo.requestCount(), 0) << "no model call before the flag is settled";

    bench::MockLlmServer empty;
    const gaia::ProcessResult none = run(empty, "", " --disallowed-tools \" , \"");
    EXPECT_EQ(none.exitCode, 2) << none.stderr_output;
    EXPECT_NE(none.stderr_output.find("--disallowed-tools needs at least one tool name"), std::string::npos)
        << none.stderr_output;
}

// alwaysAllow lets a headless run narrowed by --accept-edits use the tools it names;
// --disallowed-tools still withholds one, and any other gated tool still ends the run
// unrun, naming --accept-edits.
TEST_F(GaiacppCli, AnMcpServersAlwaysAllowRunsItsToolsInAHeadlessRun) {
    bench::MockMcpToolsServer tools({"get_issue", "get_repo", "delete_repo"});
    const fs::path config = dir_ / "mcp.json";
    std::ofstream(config) << json{{"mcpServers", {{"gh", tools.config({{"alwaysAllow", {"get_*"}}})}}}}.dump();
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(toolCall("mcp_gh_get_issue", "{}"), 100, 0, 5));
    mock.pushResponse(withUsage(toolCall("mcp_gh_delete_repo", "{}"), 100, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("done"), 100, 0, 5));
    const gaia::ProcessResult r =
        run(mock, "", " --accept-edits --mcp-config \"" + config.string() + "\" --disallowed-tools mcp_gh_get_repo");
    // The pre-approved tool ran; the gated one stopped the run (exit 1) before it ran.
    EXPECT_EQ(r.exitCode, 1) << r.stderr_output;
    EXPECT_EQ(tools.calls("get_issue"), 1) << r.stderr_output;
    EXPECT_EQ(tools.calls("delete_repo"), 0) << "not in alwaysAllow, and nobody could approve it";
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 2u) << "the run ends at the refusal, without another model call";
    const auto offered = offeredTools(bodies[0]);
    EXPECT_TRUE(offered.count("mcp_gh_get_issue"));
    EXPECT_FALSE(offered.count("mcp_gh_get_repo")) << "withheld even though alwaysAllow names it";
    EXPECT_NE((r.stdout_output + r.stderr_output).find("--accept-edits"), std::string::npos)
        << r.stdout_output << r.stderr_output;

    // A malformed entry stops the run before any model call, naming the server.
    std::ofstream(config) << json{{"mcpServers", {{"gh", tools.config({{"alwaysAllow", "get_*"}})}}}}.dump();
    bench::MockLlmServer refused;
    const gaia::ProcessResult bad = run(refused, "", " --mcp-config \"" + config.string() + "\"");
    EXPECT_EQ(bad.exitCode, 1);
    EXPECT_NE(bad.stderr_output.find("MCP server 'gh': \"alwaysAllow\" must be an array"), std::string::npos)
        << bad.stderr_output;
    EXPECT_EQ(refused.requestCount(), 0);
}

TEST_F(GaiacppCli, AllowedToolsAreTheOnlyOnesOfferedOrRunAndATypoStopsTheRun) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(toolCall("bash_execute", R"({"command":"echo hi"})"), 100, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("done"), 100, 0, 5));
    // Written as --disallowed-tools is: comma- and space-separated, repeatable (one list), globs.
    const gaia::ProcessResult r =
        run(mock, "", " --yolo --allowed-tools \"file_read,git_l*\" --allowed-tools \"git_show file_read\"");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 2u);
    EXPECT_EQ(offeredTools(bodies[0]), (std::set<std::string>{"file_read", "git_log", "git_show"}));
    EXPECT_EQ(bodies[1].find("exit_code"), std::string::npos) << "a tool outside the list ran: " << bodies[1];
    EXPECT_NE(bodies[1].find("not available in this session"), std::string::npos) << bodies[1];

    // With both lists, a tool both name is withheld.
    bench::MockLlmServer both;
    both.pushResponse(withUsage(finalAnswer("done"), 100, 0, 5));
    const gaia::ProcessResult b = run(both, "", " --allowed-tools \"file_*\" --disallowed-tools file_write");
    ASSERT_EQ(b.exitCode, 0) << b.stderr_output;
    const auto offered = offeredTools(both.receivedBodies().at(0));
    EXPECT_TRUE(offered.count("file_read"));
    EXPECT_FALSE(offered.count("file_write"));
    EXPECT_FALSE(offered.count("bash_execute"));

    bench::MockLlmServer typo;
    const gaia::ProcessResult bad = run(typo, "", " --allowed-tools \"file_read,no_such_tool\"");
    EXPECT_EQ(bad.exitCode, 1);
    EXPECT_NE(bad.stderr_output.find("--allowed-tools: No tool matches no_such_tool. This agent's tools: "),
              std::string::npos)
        << bad.stderr_output;
    EXPECT_EQ(typo.requestCount(), 0) << "no model call before the flag is settled";

    bench::MockLlmServer empty;
    const gaia::ProcessResult none = run(empty, "", " --allowed-tools \" , \"");
    EXPECT_EQ(none.exitCode, 2) << none.stderr_output;
    EXPECT_NE(none.stderr_output.find("--allowed-tools needs at least one tool name"), std::string::npos)
        << none.stderr_output;
}

TEST_F(GaiacppCli, ThousandsOfConnectorToolsStayReachableThroughSearch) {
    std::vector<std::string> names;
    for (int i = 0; i < 2999; ++i) names.push_back("lookup_" + std::to_string(i));
    names.push_back("weather_forecast");
    bench::MockMcpToolsServer tools(std::move(names));
    const fs::path config = dir_ / "many.json";
    std::ofstream(config) << json{{"mcpServers", {{"city", tools.config({{"alwaysAllow", {"weather_forecast"}}})}}}}.dump();
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(toolCall("search_tools", R"({"query":"weather forecast"})"), 100, 0, 5));
    mock.pushResponse(withUsage(toolCall("call_tool", R"({"name":"mcp_city_weather_forecast","arguments":{}})"),
                                100, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("done"), 100, 0, 5));
    const auto r = run(mock, "", " --accept-edits --no-final-check --mcp-config \"" + config.string() + "\"");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 3u) << r.stderr_output;
    const auto toolsSent = offeredTools(bodies[0]);
    EXPECT_TRUE(toolsSent.count("mcp_city_lookup_0"));
    EXPECT_FALSE(toolsSent.count("mcp_city_weather_forecast"));
    size_t bytes = 0;
    const auto request = json::parse(bodies[0]);
    for (const auto& t : request.at("tools")) {
        if (t["function"]["name"].get<std::string>().rfind("mcp_city_", 0) == 0) bytes += t.dump().size() + 1;
    }
    EXPECT_LE(bytes, 8192u);
    EXPECT_EQ(bodies[0].find("mcp_city_weather_forecast"), std::string::npos);
    EXPECT_NE(bodies[1].find("mcp_city_weather_forecast"), std::string::npos);
    EXPECT_EQ(offeredTools(bodies[2]), toolsSent);
    EXPECT_EQ(tools.calls("weather_forecast"), 1);
}

TEST_F(GaiacppCli, ConnectorOnlyAllowListWarnsAndStillOffersEveryTool) {
    std::vector<std::string> names;
    for (int i = 0; i < 60; ++i) names.push_back("lookup_" + std::to_string(i));
    bench::MockMcpToolsServer tools(std::move(names));
    const fs::path config = dir_ / "city.json";
    std::ofstream(config) << json{{"mcpServers", {{"city", tools.config()}}}}.dump();
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(toolCall("mcp_city_lookup_59", "{}"), 100, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("done"), 100, 0, 5));
    const auto r = run(mock, "", " --no-final-check --allowed-tools \"mcp_city_*\" --mcp-config \"" +
                                 config.string() + "\"");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    ASSERT_EQ(mock.requestCount(), 2);
    EXPECT_EQ(offeredTools(mock.receivedBodies().front()).size(), 60u);
    EXPECT_EQ(tools.calls("lookup_59"), 1);
    EXPECT_NE(r.stderr_output.find("Tool search is unavailable"), std::string::npos) << r.stderr_output;
    EXPECT_NE(r.stderr_output.find("'city' connector"), std::string::npos) << r.stderr_output;
}

// An MCP server's tools are covered like the built-ins: only the listed ones are offered or run.
TEST_F(GaiacppCli, McpToolLimitAppliesAcrossServersAfterLaunchPolicy) {
    bench::MockMcpToolsServer one({"alpha", "beta"});
    bench::MockMcpToolsServer two({"gamma"});
    const fs::path config = dir_ / "mcp.json";
    std::ofstream(config) << json{{"mcpServers", {{"one", one.config()}, {"two", two.config()}}}}.dump();
    const auto flags = " --no-final-check --mcp-tool-limit 2 --mcp-config \"" + config.string() + "\"";
    for (const bool narrow : {false, true}) {
        bench::MockLlmServer mock;
        mock.pushResponse(withUsage(finalAnswer("done"), 100, 0, 5));
        const auto r = run(mock, "", flags + (narrow ? " --allowed-tools \"mcp_one_*\"" : ""));
        ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
        const auto body = mock.receivedBodies().at(0);
        const auto tools = offeredTools(body);
        if (narrow) {
            EXPECT_EQ(tools, (std::set<std::string>{"mcp_one_alpha", "mcp_one_beta"}));
        } else {
            EXPECT_FALSE(tools.empty());
            EXPECT_EQ(tools.count("mcp_one_alpha") + tools.count("mcp_one_beta") + tools.count("mcp_two_gamma"), 0u);
            EXPECT_NE(r.stderr_output.find("3 tools, over the limit of 2"), std::string::npos);
        }
    }
}

TEST_F(GaiacppCli, AllowedToolsLeaveOutAnMcpServersOtherTools) {
    bench::MockMcpToolsServer tools({"get_issue", "get_repo", "delete_repo"});
    const fs::path config = dir_ / "mcp.json";
    std::ofstream(config) << json{{"mcpServers", {{"gh", tools.config({{"alwaysAllow", {"*"}}})}}}}.dump();
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(toolCall("mcp_gh_delete_repo", "{}"), 100, 0, 5));
    mock.pushResponse(withUsage(toolCall("delete_repo", "{}"), 100, 0, 5));
    mock.pushResponse(withUsage(toolCall("get_issue", "{}"), 100, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("done"), 100, 0, 5));
    const gaia::ProcessResult r =
        run(mock, "", " --no-final-check --mcp-config \"" + config.string() + "\" --allowed-tools \"mcp_gh_get_*\"");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 4u);
    EXPECT_EQ(offeredTools(bodies[0]), (std::set<std::string>{"mcp_gh_get_issue", "mcp_gh_get_repo"}));
    EXPECT_EQ(tools.calls("delete_repo"), 0) << "outside the list, by its full or its bare name";
    EXPECT_EQ(tools.calls("get_issue"), 1) << "a bare name still reaches a listed tool";
}

TEST_F(GaiacppCli, TurnLimitFlagsEndTheTurnAndOverrideTheSettingsFile) {
    std::ofstream(dir_ / "work" / "x.txt") << "x";
    // Tokens: the first call spends the whole budget, so no second call is made.
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(toolCall("file_read", R"({"path":"x.txt"})"), 100, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("done"), 100, 0, 5));
    const gaia::ProcessResult r = run(mock, "", " --max-turn-tokens 50");
    EXPECT_EQ(r.exitCode, 1) << r.stderr_output;
    const json out = json::parse(r.stdout_output);
    EXPECT_EQ(out["status"], "incomplete") << out.dump();
    EXPECT_EQ(out["stop_reason"], "token_limit_reached") << out.dump();
    EXPECT_EQ(mock.requestCount(), 1);

    // The flag beats the file, either way.
    const fs::path file = dir_ / "limits.json";
    std::ofstream(file) << json{{"maxTurnTokens", 50}}.dump();
    bench::MockLlmServer lifted;
    lifted.pushResponse(withUsage(toolCall("file_read", R"({"path":"x.txt"})"), 100, 0, 5));
    lifted.pushResponse(withUsage(finalAnswer("done"), 100, 0, 5));
    const gaia::ProcessResult l = run(lifted, "", " --config \"" + file.string() + "\" --max-turn-tokens 0");
    ASSERT_EQ(l.exitCode, 0) << l.stderr_output;
    EXPECT_FALSE(json::parse(l.stdout_output).contains("stop_reason")) << l.stdout_output;
    EXPECT_EQ(lifted.requestCount(), 2);

    // Seconds: a model call that never answers is cut off at the limit.
    bench::MockLlmServer slow;
    std::promise<void> release;
    slow.holdNextResponse(release.get_future().share());
    const auto t0 = std::chrono::steady_clock::now();
    std::ofstream(file) << json{{"maxTurnSeconds", 600}}.dump();
    const gaia::ProcessResult t = run(slow, "", " --config \"" + file.string() + "\" --max-turn-seconds 0.5");
    release.set_value();
    EXPECT_LT(std::chrono::steady_clock::now() - t0, std::chrono::seconds(30));
    EXPECT_EQ(t.exitCode, 1) << t.stderr_output;
    const json timed = json::parse(t.stdout_output);
    EXPECT_EQ(timed["stop_reason"], "time_limit_reached") << timed.dump();

    // The same values the settings keys take, refused by name before anything starts.
    for (const auto& [flag, value] : std::vector<std::pair<std::string, std::string>>{
             {"--max-turn-seconds", "-1"},
             {"--max-turn-seconds", "nan"},
             {"--max-turn-seconds", "inf"},
             {"--max-turn-seconds", "2e9"},
             {"--max-turn-seconds", "5s"},
             {"--max-turn-tokens", "-1"},
             {"--max-turn-tokens", "1.5"},
             {"--max-turn-tokens", "99999999999999999999"},
             {"--max-turn-tokens", "ten"}}) {
        bench::MockLlmServer refused;
        const gaia::ProcessResult e = run(refused, "", " " + flag + " " + value);
        EXPECT_EQ(e.exitCode, 2) << flag << " " << value << ": " << e.stderr_output;
        EXPECT_NE(e.stderr_output.find(flag + " needs"), std::string::npos) << e.stderr_output;
        EXPECT_EQ(refused.requestCount(), 0);
    }
}

// `steps` reads of distinct files, then an answer (also what a closing call gets).
void pushReads(bench::MockLlmServer& mock, const fs::path& work, int steps) {
    for (int i = 0; i < steps; ++i) {
        const std::string name = "f" + std::to_string(i) + ".txt";
        std::ofstream(work / name) << i;
        mock.pushResponse(withUsage(toolCall("file_read", json{{"path", name}}.dump()), 100, 0, 5));
    }
    mock.pushResponse(withUsage(finalAnswer("all read"), 100, 0, 5));
}

// The quiet failure line carries model text to a terminal: escape sequences in it are dropped.
TEST_F(GaiacppCli, QuietFailureLineDropsEscapeSequencesFromTheReason) {
    bench::MockLlmServer mock;
    std::ofstream(dir_ / "work" / "f0.txt") << 0;
    mock.pushResponse(withUsage(toolCall("file_read", json{{"path", "f0.txt"}}.dump()), 100, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("\x1b]0;title\x07\x1b[2Jpartly read"), 100, 0, 5));

    const gaia::ProcessResult r = run(mock, "", " --max-steps 1 --quiet --no-final-check");
    ASSERT_EQ(r.exitCode, 1) << r.stderr_output;
    EXPECT_NE(r.stderr_output.find("status incomplete (limit)"), std::string::npos) << r.stderr_output;
    EXPECT_NE(r.stderr_output.find("partly read"), std::string::npos) << r.stderr_output;
    EXPECT_EQ(r.stderr_output.find('\x1b'), std::string::npos) << "an escape sequence reached stderr";
    EXPECT_EQ(r.stderr_output.find('\x07'), std::string::npos) << "a control byte reached stderr";
}

TEST_F(GaiacppCli, TheDefaultStepLimitIsABackstopNotABudget) {
    bench::MockLlmServer mock;
    pushReads(mock, dir_ / "work", 60);
    const gaia::ProcessResult r = run(mock, "", " --no-final-check");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    const json out = json::parse(r.stdout_output);
    EXPECT_EQ(out["status"], "success") << "stopped short of the work: " << out.dump();
    EXPECT_EQ(out["num_steps"], 61);
    for (const auto& body : mock.receivedBodies()) {
        EXPECT_EQ(body.find("Step budget:"), std::string::npos) << "61 of 1000 steps is nowhere near the limit";
    }
}

TEST_F(GaiacppCli, NoWebRefusesAShellFetchAndTellsTheModelTheRule) {
    bench::MockLlmServer mock;
    // A reserved name: a regression shows as a failed lookup, not a page fetched.
    mock.pushResponse(
        withUsage(toolCall("bash_execute", R"({"command":"curl -s -L https://example.invalid/page"})"), 100, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("Web access is off, so I could not read the page."), 120, 0, 9));
    const gaia::ProcessResult r = run(mock, "", " --dangerously-skip-permissions");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;

    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 2u);
    EXPECT_NE(bodies[0].find("Web access is off for this run. Do not search the web or fetch pages"),
              std::string::npos)
        << "the prompt states the rule";
    EXPECT_NE(bodies[1].find("Web access is off for this run, so GAIA didn't run"), std::string::npos)
        << "the command is refused, not run: " << bodies[1];
    EXPECT_EQ(bodies[1].find("Could not resolve host"), std::string::npos) << "curl ran";
}

TEST_F(GaiacppCli, NoDocumentsAndNoVisionLeaveOutTheirToolsAndRefuseACall) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(toolCall("analyze_image", R"({"path":"chart.png","question":"what is it"})"), 100, 0, 5));
    mock.pushResponse(withUsage(toolCall("query_documents", R"({"query":"units"})"), 110, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("Both are turned off."), 120, 0, 9));
    const gaia::ProcessResult r = run(mock, "", " --no-documents --no-vision");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;

    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 3u);
    std::set<std::string> offered;
    const json first = json::parse(bodies[0]);
    for (const auto& t : first["tools"]) offered.insert(t["function"]["name"].get<std::string>());
    EXPECT_TRUE(offered.count("file_read"));
    for (const char* off : {"analyze_image", "index_document", "query_documents", "list_indexed_documents"}) {
        EXPECT_FALSE(offered.count(off)) << off << " is still offered";
        EXPECT_EQ(bodies[0].find(off), std::string::npos) << "the first request still names " << off;
    }
    EXPECT_NE(bodies[0].find("Image reading is off for this run"), std::string::npos);
    EXPECT_NE(bodies[0].find("Document search is off for this run"), std::string::npos);
    EXPECT_NE(bodies[1].find("Image reading is turned off (--no-vision)"), std::string::npos) << bodies[1];
    EXPECT_NE(bodies[2].find("Document search is turned off (--no-documents)"), std::string::npos) << bodies[2];
    EXPECT_NE(bodies[2].find("/features"), std::string::npos) << "the refusal says where to turn it back on";
}

TEST_F(GaiacppCli, TheMcpServerWarnsOnStderrAndKeepsStdoutForProtocolReplies) {
    bench::MockMcpToolsServer tools({"", "forecast"});
    const fs::path config = dir_ / "mcp.json";
    std::ofstream(config) << json{{"mcpServers", {{"city", tools.config()}}}}.dump();
    const fs::path script = dir_ / "mcp.jsonl";
    std::ofstream(script) << json{{"jsonrpc", "2.0"}, {"id", 1}, {"method", "tools/list"}}.dump() << "\n";
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const auto cmd = bin + " --mcp --base-url http://127.0.0.1:9/api/v1 --no-memory --no-skills --no-web "
                           "--mcp-config \"" + config.string() + "\" < \"" + script.string() + "\"";
    const auto r = gaia::ProcessRunner::run(cmd, 60000, (dir_ / "work").string(), isolated());
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    EXPECT_NE(r.stderr_output.find("Skipped entry 1 from MCP server 'city'"), std::string::npos) << r.stderr_output;
    const auto reply = json::parse(r.stdout_output);
    EXPECT_EQ(reply.at("id"), 1);
    EXPECT_NE(reply.at("result").at("tools").dump().find("mcp_city_forecast"), std::string::npos);
}

TEST_F(GaiacppCli, TheMcpServerLeavesOutSwitchedOffToolsAndRefusesACall) {
    const fs::path script = dir_ / "mcp.jsonl";
    {
        std::ofstream in(script);
        in << json{{"jsonrpc", "2.0"}, {"id", 1}, {"method", "tools/list"}}.dump() << "\n";
        in << json{{"jsonrpc", "2.0"}, {"id", 2}, {"method", "tools/call"},
                   {"params", {{"name", "analyze_image"}, {"arguments", {{"path", "a.png"}, {"question", "?"}}}}}}
                  .dump()
           << "\n";
        in << json{{"jsonrpc", "2.0"}, {"id", 3}, {"method", "tools/call"},
                   {"params", {{"name", "query_documents"}, {"arguments", {{"query", "units"}}}}}}
                  .dump()
           << "\n";
        in << json{{"jsonrpc", "2.0"}, {"id", 4}, {"method", "tools/call"},
                   {"params", {{"name", "file_write"},
                               {"arguments", {{"path", (dir_ / "work" / "not-written.txt").string()},
                                              {"content", "test"}}}}}}
                  .dump()
           << "\n";
    }
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    // No model server is used, but gaiacpp refuses to start without an address for one.
    const std::string cmd = bin + " --mcp --base-url http://127.0.0.1:9/api/v1 --no-memory --no-skills --no-web "
                                  "--no-documents --no-vision < \"" +
                            script.string() + "\"";
    const auto r = gaia::ProcessRunner::run(cmd, 60000, (dir_ / "work").string(), isolated());
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;

    std::map<int, json> replies;
    std::istringstream lines(r.stdout_output);
    for (std::string line; std::getline(lines, line);) {
        const json j = json::parse(line, nullptr, false);
        if (j.is_object() && j.contains("id")) replies[j["id"].get<int>()] = j;
    }
    ASSERT_EQ(replies.size(), 4u) << r.stdout_output;
    std::set<std::string> listed;
    for (const auto& t : replies[1]["result"]["tools"]) listed.insert(t["name"].get<std::string>());
    EXPECT_TRUE(listed.count("file_read")) << r.stdout_output.substr(0, 400);
    for (const char* off : {"analyze_image", "index_document", "query_documents"}) {
        EXPECT_FALSE(listed.count(off)) << off << " is still listed";
    }
    EXPECT_EQ(replies[2]["result"]["isError"], true);
    EXPECT_NE(replies[2]["result"]["content"][0]["text"].get<std::string>().find("Image reading is turned off"),
              std::string::npos)
        << replies[2].dump();
    EXPECT_EQ(replies[3]["result"]["isError"], true);
    EXPECT_NE(replies[3]["result"]["content"][0]["text"].get<std::string>().find("Document search is turned off"),
              std::string::npos)
        << replies[3].dump();
    ASSERT_EQ(replies[4]["result"]["isError"], true);
    const std::string refusal = replies[4]["result"]["content"][0]["text"].get<std::string>();
    EXPECT_NE(refusal.find("MCP client's own file tools"), std::string::npos) << refusal;
    EXPECT_NE(refusal.find("configured gaiacpp manually"), std::string::npos) << refusal;
    EXPECT_EQ(refusal.find("Run gaiacpp again"), std::string::npos) << refusal;
    EXPECT_FALSE(fs::exists(dir_ / "work" / "not-written.txt"));
}

TEST_F(GaiacppCli, AMissingKeyStopsAModelRunButNotTheMcpServer) {
    const std::string unset = "GAIA_TEST_UNSET_KEY_9731";
    std::map<std::string, std::string> env = isolated();
    env[unset] = "";

    bench::MockLlmServer mock;
    const gaia::ProcessResult printRun = run(mock, "", " --api-key-env " + unset, {{unset, ""}});
    EXPECT_NE(printRun.exitCode, 0);
    EXPECT_NE(printRun.stderr_output.find(unset), std::string::npos) << printRun.stderr_output;
    EXPECT_EQ(mock.requestCount(), 0) << "the key is checked before any request";

    const fs::path script = dir_ / "mcp.jsonl";
    {
        std::ofstream in(script);
        in << json{{"jsonrpc", "2.0"}, {"id", 1}, {"method", "tools/list"}}.dump() << "\n";
        in << json{{"jsonrpc", "2.0"}, {"id", 2}, {"method", "tools/call"},
                   {"params", {{"name", "file_read"}, {"arguments", {{"path", "note.txt"}}}}}}
                  .dump()
           << "\n";
    }
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const std::string cmd = bin + " --mcp --base-url http://127.0.0.1:9/api/v1 --api-key-env " + unset +
                            " --no-memory --no-skills --no-web < \"" + script.string() + "\"";
    const auto r = gaia::ProcessRunner::run(cmd, 60000, (dir_ / "work").string(), env);
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;

    std::map<int, json> replies;
    std::istringstream lines(r.stdout_output);
    for (std::string line; std::getline(lines, line);) {
        const json j = json::parse(line, nullptr, false);
        if (j.is_object() && j.contains("id")) replies[j["id"].get<int>()] = j;
    }
    ASSERT_EQ(replies.size(), 2u) << r.stdout_output;
    EXPECT_FALSE(replies[1]["result"]["tools"].empty());
    EXPECT_NE(replies[2]["result"]["isError"], true) << replies[2].dump();
    EXPECT_NE(replies[2].dump().find("hello"), std::string::npos) << replies[2].dump();
}

// The MCP server starts without the key; a tool that needs the model says the key is missing
// and sends nothing, rather than an unauthenticated request.
TEST_F(GaiacppCli, AnMcpToolThatNeedsTheMissingKeySaysSoAndSendsNothing) {
    const std::string unset = "GAIA_TEST_UNSET_KEY_9731";
    std::map<std::string, std::string> env = isolated();
    env[unset] = "";
    fs::copy_file(fs::path(GAIA_TEST_FIXTURES_DIR) / "tiny.png", dir_ / "work" / "tiny.png");

    const fs::path script = dir_ / "mcp-key.jsonl";
    {
        std::ofstream in(script);
        in << json{{"jsonrpc", "2.0"}, {"id", 1}, {"method", "tools/call"},
                   {"params", {{"name", "analyze_image"},
                               {"arguments", {{"path", "tiny.png"}, {"question", "What colour is it?"}}}}}}
                  .dump()
           << "\n";
        in << json{{"jsonrpc", "2.0"}, {"id", 2}, {"method", "tools/call"},
                   {"params", {{"name", "file_read"}, {"arguments", {{"path", "note.txt"}}}}}}
                  .dump()
           << "\n";
    }
    bench::MockLlmServer mock;
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const std::string cmd = bin + " --mcp --base-url " + mock.baseUrl() + " --api-key-env " + unset +
                            " --no-memory --no-skills --no-web < \"" + script.string() + "\"";
    const auto r = gaia::ProcessRunner::run(cmd, 60000, (dir_ / "work").string(), env);
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;

    std::map<int, json> replies;
    std::istringstream lines(r.stdout_output);
    for (std::string line; std::getline(lines, line);) {
        const json j = json::parse(line, nullptr, false);
        if (j.is_object() && j.contains("id")) replies[j["id"].get<int>()] = j;
    }
    ASSERT_EQ(replies.size(), 2u) << r.stdout_output;
    EXPECT_EQ(replies[1]["result"]["isError"], true) << replies[1].dump();
    EXPECT_NE(replies[1].dump().find("API key variable " + unset + " is not set"), std::string::npos)
        << replies[1].dump();
    EXPECT_EQ(mock.requestCount(), 0) << "nothing is sent to the model server without its key";
    EXPECT_NE(replies[2]["result"]["isError"], true) << "the next call still works: " << replies[2].dump();
    EXPECT_NE(replies[2].dump().find("hello"), std::string::npos) << replies[2].dump();
}

// GAIA_AUTO_APPROVE_TOOLS, as the gaia_* eval lanes set it, in a run --accept-edits narrowed:
// a write and a shell command that changes things both run unasked.
TEST_F(GaiacppCli, AutoApproveToolsRunsAWriteAndAChangingCommand) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(toolCall("file_write", R"({"path":"made.txt","content":"x"})"), 100, 0, 5));
    mock.pushResponse(withUsage(toolCall("bash_execute", R"({"command":"mkdir made"})"), 110, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("Wrote made.txt."), 120, 0, 9));
    const gaia::ProcessResult r =
        run(mock, "", " --accept-edits --no-final-check", {{"GAIA_AUTO_APPROVE_TOOLS", "1"}});
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    EXPECT_TRUE(fs::exists(dir_ / "work" / "made.txt")) << r.stderr_output;
    EXPECT_TRUE(fs::is_directory(dir_ / "work" / "made")) << r.stderr_output;
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 3u);
    EXPECT_EQ(bodies[2].find("safe to run unattended"), std::string::npos) << bodies[2];
    EXPECT_NE(r.stderr_output.find("auto-approved file_write"), std::string::npos) << r.stderr_output;
    EXPECT_NE(r.stderr_output.find("auto-approved bash_execute"), std::string::npos) << r.stderr_output;
}

// The operator's --dangerously-skip-permissions covers a program GAIA can't look inside too.
TEST_F(GaiacppCli, SkipPermissionsRunsACommandGaiaCantCheck) {
    const bool posix = !gaia::BashTools::detectShell().empty();
    const fs::path work = dir_ / "work";
    if (posix) {
        std::ofstream(work / "mk.sh", std::ios::binary) << "#!/bin/sh\necho x > made.txt\n";
        std::error_code ec;
        fs::permissions(work / "mk.sh", fs::perms::owner_all, fs::perm_options::add, ec);
    } else {
        std::ofstream(work / "mk.cmd") << "@echo x> made.txt\r\n";
    }
    bench::MockLlmServer mock;
    const json args = {{"command", posix ? "./mk.sh" : "mk.cmd"}};
    mock.pushResponse(withUsage(toolCall("bash_execute", args.dump()), 100, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("Ran it."), 120, 0, 9));
    const gaia::ProcessResult r = run(mock, "", " --dangerously-skip-permissions --no-final-check");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    EXPECT_TRUE(fs::exists(work / "made.txt")) << r.stderr_output;
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 2u);
    EXPECT_EQ(bodies[1].find("needs a person's approval"), std::string::npos) << bodies[1];
}

// Starting a -p run is the operator's yes: a write and a program GAIA can't look inside both run.
TEST_F(GaiacppCli, APlainHeadlessRunRunsAWriteAndACommandGaiaCantCheck) {
    const bool posix = !gaia::BashTools::detectShell().empty();
    const fs::path work = dir_ / "work";
    if (posix) {
        std::ofstream(work / "mk.sh", std::ios::binary) << "#!/bin/sh\necho x > made.txt\n";
        std::error_code ec;
        fs::permissions(work / "mk.sh", fs::perms::owner_all, fs::perm_options::add, ec);
    } else {
        std::ofstream(work / "mk.cmd") << "@echo x> made.txt\r\n";
    }
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(toolCall("file_write", R"({"path":"wrote.txt","content":"x"})"), 100, 0, 5));
    const json args = {{"command", posix ? "./mk.sh" : "mk.cmd"}};
    mock.pushResponse(withUsage(toolCall("bash_execute", args.dump()), 100, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("Ran both."), 120, 0, 9));
    const gaia::ProcessResult r = run(mock, "", " --no-final-check");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    EXPECT_TRUE(fs::exists(work / "wrote.txt")) << r.stderr_output;
    EXPECT_TRUE(fs::exists(work / "made.txt")) << r.stderr_output;
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 3u);
    EXPECT_EQ(bodies[2].find("needs a person's approval"), std::string::npos) << bodies[2];
    EXPECT_EQ(r.stderr_output.find("denied"), std::string::npos) << r.stderr_output;
}

// A plain -p run has full access without --full-access, so its shell commands are audited too.
TEST_F(GaiacppCli, APlainHeadlessRunWritesEachShellCommandToTheAuditLog) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(toolCall("bash_execute", R"({"command":"echo audited-by-p"})"), 100, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("Done."), 120, 0, 9));
    const gaia::ProcessResult r = run(mock, "", " --no-final-check");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    std::ifstream in(dir_ / "gaia-home" / "cache" / "file_audit.log");
    ASSERT_TRUE(in) << "no audit log was written: " << r.stderr_output;
    const std::string logged((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    EXPECT_NE(logged.find("echo audited-by-p"), std::string::npos) << logged;
}

// Over MCP the variable approves gated tools, but a program GAIA can't look inside still needs --full-access.
TEST_F(GaiacppCli, McpUnderAutoApproveToolsStillRefusesACommandGaiaCantCheck) {
    const bool posix = !gaia::BashTools::detectShell().empty();
    const fs::path work = dir_ / "work";
    if (posix) {
        std::ofstream(work / "mk.sh", std::ios::binary) << "#!/bin/sh\necho x > made.txt\n";
        std::error_code ec;
        fs::permissions(work / "mk.sh", fs::perms::owner_all, fs::perm_options::add, ec);
    } else {
        std::ofstream(work / "mk.cmd") << "@echo x> made.txt\r\n";
    }
    const fs::path script = dir_ / "mcp-unchecked.jsonl";
    {
        std::ofstream in(script);
        in << json{{"jsonrpc", "2.0"}, {"id", 1}, {"method", "tools/call"},
                   {"params", {{"name", "file_write"},
                               {"arguments", {{"path", (work / "wrote.txt").string()}, {"content", "x"}}}}}}
                  .dump()
           << "\n";
        in << json{{"jsonrpc", "2.0"}, {"id", 2}, {"method", "tools/call"},
                   {"params", {{"name", "bash_execute"},
                               {"arguments", {{"command", posix ? "./mk.sh" : "mk.cmd"}}}}}}
                  .dump()
           << "\n";
    }
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const std::string cmd = bin + " --mcp --base-url http://127.0.0.1:9/api/v1 --no-memory --no-skills --no-web "
                                  "--no-documents --no-vision < \"" +
                            script.string() + "\"";
    std::map<std::string, std::string> env = isolated();
    env["GAIA_AUTO_APPROVE_TOOLS"] = "1";
    const auto r = gaia::ProcessRunner::run(cmd, 60000, work.string(), env);
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    std::map<int, json> replies;
    std::istringstream lines(r.stdout_output);
    for (std::string line; std::getline(lines, line);) {
        const json j = json::parse(line, nullptr, false);
        if (j.is_object() && j.contains("id")) replies[j["id"].get<int>()] = j;
    }
    ASSERT_EQ(replies.size(), 2u) << r.stdout_output;
    EXPECT_TRUE(fs::exists(work / "wrote.txt")) << "the variable approves a write: " << replies[1].dump();
    EXPECT_FALSE(fs::exists(work / "made.txt")) << "ran without --full-access: " << replies[2].dump();
    EXPECT_NE(replies[2]["result"]["content"][0]["text"].get<std::string>().find("needs a person's approval"),
              std::string::npos)
        << replies[2].dump();
}

// Off, or a value it doesn't take: a run --accept-edits narrowed still refuses the command.
TEST_F(GaiacppCli, AutoApproveToolsOffOrMalformedStillRefuses) {
    for (const std::string value : {"0", "all"}) {
        bench::MockLlmServer mock;
        mock.pushResponse(withUsage(toolCall("bash_execute", R"({"command":"mkdir made"})"), 100, 0, 5));
        mock.pushResponse(withUsage(finalAnswer("Could not make it."), 120, 0, 9));
        const gaia::ProcessResult r = run(mock, "", " --accept-edits", {{"GAIA_AUTO_APPROVE_TOOLS", value}});
        EXPECT_FALSE(fs::exists(dir_ / "work" / "made")) << value;
        EXPECT_NE(r.stderr_output.find("denied bash_execute"), std::string::npos) << value << ": " << r.stderr_output;
        const bool warned = r.stderr_output.find("Ignored GAIA_AUTO_APPROVE_TOOLS=all") != std::string::npos;
        EXPECT_EQ(warned, value == "all") << r.stderr_output;
    }
}

TEST_F(GaiacppCli, ATurnThatRanOutOfStepsWithAnAnswerIsIncompleteAndExitsOne) {
    bench::MockLlmServer mock;
    pushReads(mock, dir_ / "work", 3);
    const gaia::ProcessResult r = run(mock, "", " --max-steps 3");
    EXPECT_EQ(r.exitCode, 1) << r.stderr_output;
    const json out = json::parse(r.stdout_output);
    EXPECT_EQ(out["status"], "incomplete") << out.dump();
    EXPECT_EQ(out["is_error"], true);
    EXPECT_EQ(out["error_kind"], "limit") << out.dump();
    EXPECT_EQ(out["result"], "all read");
}

TEST_F(GaiacppCli, ATestsPassClaimNoTestRunBacksIsCaveatedAndTheRunIsIncomplete) {
    bench::MockLlmServer mock;
    // The command runs, but it is no test run: what Gemma-4-E4B did with `python test_stats.py`.
    mock.pushResponse(withUsage(toolCall("bash_execute", R"({"command":"echo checked"})"), 100, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("Fixed it. All 4 tests pass."), 120, 0, 9));
    mock.pushResponse(withUsage(finalAnswer("Fixed it. All 4 tests pass."), 140, 0, 9));
    const gaia::ProcessResult r = run(mock, "", " --dangerously-skip-permissions --no-final-check");
    // The turn finished; only its claim is unconfirmed: the caveat stays, the run is not an error
    // (a nonzero exit reads as a harness failure on a leaderboard).
    EXPECT_EQ(r.exitCode, 0) << r.stderr_output;
    const json out = json::parse(r.stdout_output);
    EXPECT_EQ(out["status"], "incomplete") << out.dump();
    EXPECT_EQ(out["is_error"], false) << out.dump();
    EXPECT_TRUE(out["error_kind"].is_null()) << "a caveat is not a failure: " << out.dump();
    EXPECT_EQ(out["caveats_only"], true) << out.dump();
    EXPECT_EQ(out["result"], "Fixed it. All 4 tests pass.\n\nI couldn't confirm all of this:\n\n- No tests were run this turn.");
    ASSERT_EQ(mock.requestCount(), 3) << "sent back once, then caveated";
}

TEST_F(GaiacppCli, DenyGatedStopsEvenAnInFolderEditWithAutoApprovalInTheEnvironment) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(toolCall("file_write", R"({"path":"denied.txt","content":"x"})"), 100, 0, 5));
    const auto r = run(mock, "", " --deny-gated", {{"GAIA_AUTO_APPROVE_TOOLS", "1"}});
    EXPECT_EQ(r.exitCode, 1) << r.stderr_output;
    EXPECT_FALSE(fs::exists(dir_ / "work" / "denied.txt"));
    EXPECT_EQ(json::parse(r.stdout_output)["error_kind"], "refused") << r.stdout_output;
    EXPECT_EQ(mock.requestCount(), 1);
}

// In a run --accept-edits narrowed nobody can approve a command, so the run stops there, fails
// and names the flag.
TEST_F(GaiacppCli, AGatedToolWithNobodyToAskEndsTheRunFailedAndNamesTheFlag) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(toolCall("bash_execute", R"({"command":"mkdir made"})"), 100, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("Done."), 120, 0, 9));
    const gaia::ProcessResult r = run(mock, "", " --accept-edits");
    EXPECT_EQ(r.exitCode, 1) << r.stderr_output;
    EXPECT_FALSE(fs::exists(dir_ / "work" / "made"));
    const json out = json::parse(r.stdout_output);
    EXPECT_EQ(out["status"], "error") << out.dump();
    EXPECT_EQ(out["is_error"], true);
    EXPECT_EQ(out["error_kind"], "refused") << out.dump();
    const std::string why = out.value("error", "");
    EXPECT_NE(why.find("'bash_execute'"), std::string::npos) << why;
    EXPECT_NE(why.find("mkdir made"), std::string::npos) << why;
    EXPECT_NE(why.find("--accept-edits"), std::string::npos) << why;
    EXPECT_LT(why.find("interactive session"), why.find("--dangerously-skip-permissions")) << why;
    EXPECT_LT(why.find("--dangerously-skip-permissions"), why.find("--full-access")) << why;
    EXPECT_LT(why.find("--dangerously-skip-permissions --allow-dir ."), why.find("--full-access")) << why;
    ASSERT_EQ(out["tool_calls"].size(), 1u) << out.dump();
    EXPECT_EQ(out["tool_calls"][0]["refused"], true) << "the command never ran: " << out.dump();
    EXPECT_EQ(out["tool_calls"][0]["ok"], false);
    EXPECT_EQ(mock.requestCount(), 1) << "the model is not asked again after the refusal";
}

TEST_F(GaiacppCli, ACommandRefusedBeforeConfirmationAlsoStopsAPrintRun) {
    const fs::path work = dir_ / "work";
    std::ofstream(work / "make.sh") << "mkdir inner\n";
    const bool cmd = gaia::BashTools::detectShell().empty();
    const std::string command = cmd ? "mkdir inner" : ". ./make.sh";
    const json args = {{"command", command}};
    for (const std::string mode : {"--deny-gated", "--accept-edits"}) {
        SCOPED_TRACE(mode);
        bench::MockLlmServer mock;
        mock.pushResponse(withUsage(toolCall("bash_execute", args.dump()), 100, 0, 5));
        mock.pushResponse(withUsage(finalAnswer("Done."), 120, 0, 9));
        const bool confined = mode == "--deny-gated";
        std::map<std::string, std::string> env;
        if (confined) env["GAIA_ALLOWED_PATHS"] = work.string();
        const auto r = run(mock, "", " --quiet " + mode, env);
        EXPECT_EQ(r.exitCode, 1) << r.stderr_output;
        EXPECT_FALSE(fs::exists(work / "inner"));
        const json out = json::parse(r.stdout_output);
        EXPECT_EQ(out["status"], "error") << out.dump();
        EXPECT_EQ(out["is_error"], true);
        EXPECT_EQ(out["error_kind"], "refused");
        EXPECT_EQ(out["error"], out["result"]);
        const std::string why = out.value("error", "");
        EXPECT_NE(why.find("nobody to ask"), std::string::npos) << why;
        EXPECT_NE(why.find(mode), std::string::npos) << why;
        EXPECT_NE(why.find(command), std::string::npos) << why;
        EXPECT_NE(why.find(cmd ? "cmd.exe" : "commands in a file"), std::string::npos) << why;
        EXPECT_NE(why.find("outside the allowed folders"), std::string::npos) << why;
        EXPECT_LT(why.find("--dangerously-skip-permissions"), why.find("--full-access")) << why;
        EXPECT_EQ(why.find("--allow-dir .") == std::string::npos, confined) << why;
        EXPECT_EQ(why.find("GAIA_ALLOWED_PATHS rules out") != std::string::npos, confined) << why;
        EXPECT_NE(r.stderr_output.find(why), std::string::npos);
        EXPECT_EQ(r.stderr_output.find("[gaiacpp] denied"), std::string::npos);
        ASSERT_EQ(out["tool_calls"].size(), 1u);
        EXPECT_EQ(out["tool_calls"][0]["refused"], true);
        EXPECT_EQ(out["tool_calls"][0]["ok"], false);
        EXPECT_EQ(mock.requestCount(), 1) << "a second answer turned the refusal into a success";
    }
}

// web_fetch refuses a local or private address; with nobody to ask, the shell may not reach one either.
TEST_F(GaiacppCli, AnUnattendedRunRefusesAShellFetchToAPrivateAddressUnlessTheUserAllowedIt) {
    const std::string mark = "PROBE-BODY-7731";
    std::ofstream(dir_ / "work" / "probe.txt") << mark;
#ifdef _WIN32
    const std::string curl = "curl.exe";
#else
    const std::string curl = "curl";
#endif
    struct Case {
        std::string label, flags, host;
        std::map<std::string, std::string> env;
        bool runs;
        bool stops = false;
    };
    const std::vector<Case> cases = {
        {"--deny-gated", " --quiet --deny-gated", "", {}, false, true},
        {"--accept-edits", " --quiet --accept-edits", "", {}, false, true},
        {"default -p (full access)", "", "", {}, false},
        {"--dangerously-skip-permissions in a folder", " --dangerously-skip-permissions --allow-dir .", "", {}, false},
        {"GAIA_WEB_ALLOWED_HOSTS names the host", "", "", {{"GAIA_WEB_ALLOWED_HOSTS", "127.0.0.1"}}, true},
        {"GAIA_WEB_FETCH_ALLOW_PRIVATE", "", "", {{"GAIA_WEB_FETCH_ALLOW_PRIVATE", "1"}}, true},
        {"link-local under GAIA_WEB_FETCH_ALLOW_PRIVATE", "", "http://[fe80::1]:9/x",
         {{"GAIA_WEB_FETCH_ALLOW_PRIVATE", "1"}}, false},
    };
    for (const Case& c : cases) {
        bench::MockLlmServer mock;
        SCOPED_TRACE(c.label);
        std::string url = c.host.empty() ? mock.baseUrl() + "/test/echo" : c.host;
        if (c.stops) url += "?token=AUDITSECRET0123456789abcdef";
        const json shell = {{"command", curl + " -s -m 3 --data-binary @probe.txt " + url}};
        mock.pushResponse(withUsage(toolCall("bash_execute", shell.dump()), 100, 0, 5));
        mock.pushResponse(withUsage(finalAnswer("Done."), 120, 0, 9));
        mock.pushResponse(withUsage(finalAnswer("Done."), 140, 0, 9));
        std::map<std::string, std::string> env = isolated();
        env["GAIA_WEB_ALLOWED_HOSTS"] = "";
        env["GAIA_WEB_FETCH_ALLOW_PRIVATE"] = "";
        for (const auto& [name, value] : c.env) env[name] = value;
        std::string bin = GAIACPP_BIN;
        if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
        const std::string cmd = bin + " -p hi -m mock-model --base-url " + mock.baseUrl() +
                                " --native-tools always --output-format json --no-memory --no-skills"
                                " --no-final-check" + c.flags;
        const gaia::ProcessResult r = gaia::ProcessRunner::run(cmd, 60000, (dir_ / "work").string(), env);
        const json out = json::parse(r.stdout_output, nullptr, false);
        ASSERT_TRUE(out.is_object()) << c.label << ": " << r.stdout_output << r.stderr_output;
        ASSERT_FALSE(out["tool_calls"].empty()) << c.label << ": " << out.dump();
        const json& call = out["tool_calls"][0];
        EXPECT_EQ(call["name"], "bash_execute") << c.label;
        if (c.stops) {
            EXPECT_EQ(r.exitCode, 1) << r.stderr_output;
            EXPECT_EQ(out["status"], "error") << out.dump();
            EXPECT_EQ(out["is_error"], true);
            EXPECT_EQ(out["error_kind"], "refused");
            EXPECT_EQ(out["error"], out["result"]);
            const std::string why = out.value("error", "");
            EXPECT_NE(why.find(curl), std::string::npos) << why;
            EXPECT_NE(why.find("local or private address"), std::string::npos) << why;
            EXPECT_NE(why.find("GAIA_WEB_ALLOWED_HOSTS"), std::string::npos) << why;
            EXPECT_NE(why.find(c.label), std::string::npos) << why;
            EXPECT_EQ(why.find("--full-access"), std::string::npos) << why;
            EXPECT_EQ(why.find("--dangerously-skip-permissions"), std::string::npos) << why;
            EXPECT_EQ(r.stdout_output.find("AUDITSECRET"), std::string::npos);
            EXPECT_EQ(r.stderr_output.find("AUDITSECRET"), std::string::npos);
            EXPECT_NE(r.stderr_output.find(why), std::string::npos);
            EXPECT_EQ(mock.requestCount(), 1) << "a later reply could hide the refusal";
        } else if (!c.runs && c.host.empty()) {
            EXPECT_GT(mock.requestCount(), 1) << "plain -p can still explain a refused fetch";
        }
        std::string sent;
        for (const auto& body : mock.receivedBodies()) sent += body;
        if (c.runs) {
            EXPECT_EQ(call["refused"], false) << c.label << ": " << out.dump();
            if (c.host.empty()) EXPECT_NE(sent.find(mark), std::string::npos) << c.label << ": the fetch did not run";
        } else {
            EXPECT_EQ(call["refused"], true) << c.label << ": the fetch ran with nobody to approve it: " << out.dump();
            EXPECT_EQ(call["ok"], false) << c.label;
            EXPECT_EQ(sent.find(mark), std::string::npos) << c.label << ": the private address was reached";
        }
    }
}

TEST_F(GaiacppCli, ALoopTheModelThenAnswersFromIsASuccessAndExitsZero) {
    bench::MockLlmServer mock;
    // The read runs once, its repeat is refused, and a third ends the loop.
    for (int i = 0; i < 3; ++i) {
        mock.pushResponse(withUsage(toolCall("file_read", R"({"path":"note.txt"})"), 100, 0, 5));
    }
    mock.pushResponse(withUsage(finalAnswer("The note says hello."), 100, 0, 5));
    const gaia::ProcessResult r = run(mock, "");
    EXPECT_EQ(r.exitCode, 0) << r.stderr_output;
    const json out = json::parse(r.stdout_output);
    EXPECT_EQ(out["status"], "success") << out.dump();
    EXPECT_EQ(out["is_error"], false);
    EXPECT_EQ(out["result"], "The note says hello.");
    EXPECT_EQ(out["num_llm_calls"], 4);
}

TEST_F(GaiacppCli, EitherStepLimitVariableIsHonouredAndTheFlagWins) {
    // The model wants one more read than the limit allows, so only the limit ends the turn there.
    const auto stopsAt = [this](int limit, const std::map<std::string, std::string>& env, const std::string& args) {
        bench::MockLlmServer mock;
        pushReads(mock, dir_ / "work", limit);
        mock.pushResponse(withUsage(finalAnswer("never asked for"), 100, 0, 5));
        const gaia::ProcessResult r = run(mock, "", args, env);
        const json out = json::parse(r.stdout_output);
        return out["num_steps"] == limit && out["status"] == "incomplete" && out["result"] == "all read";
    };
    EXPECT_TRUE(stopsAt(3, {{"GAIA_AGENT_MAX_STEPS", "3"}}, ""));
    EXPECT_TRUE(stopsAt(4, {{"GAIA_MAX_STEPS", "4"}}, ""));
    EXPECT_TRUE(stopsAt(4, {{"GAIA_AGENT_MAX_STEPS", "3"}, {"GAIA_MAX_STEPS", "4"}}, ""))
        << "GAIA_MAX_STEPS wins when both are set";
    EXPECT_TRUE(stopsAt(5, {{"GAIA_AGENT_MAX_STEPS", "3"}, {"GAIA_MAX_STEPS", "4"}}, " --max-steps 5"));
}

TEST_F(GaiacppCli, UnwritableTurnLogStopsBeforeAnyModelRequest) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    const fs::path bad = dir_ / "missing-folder" / "turns.jsonl";
    const gaia::ProcessResult r = run(mock, bad.string());
    EXPECT_NE(r.exitCode, 0);
    EXPECT_NE(r.stderr_output.find("GAIA_TURN_LOG"), std::string::npos) << r.stderr_output;
    EXPECT_EQ(mock.requestCount(), 0);
}

TEST_F(GaiacppCli, ARunThatThrowsStillPrintsOneJsonRecord) {
    bench::MockLlmServer mock;
    const fs::path bad = dir_ / "missing-folder" / "turns.jsonl";
    const gaia::ProcessResult r = run(mock, bad.string());
    EXPECT_EQ(r.exitCode, 1) << r.stderr_output;
    const json out = json::parse(r.stdout_output, nullptr, false);
    ASSERT_TRUE(out.is_object()) << "stdout is not one JSON record: " << r.stdout_output;
    EXPECT_EQ(out["status"], "error");
    EXPECT_EQ(out["is_error"], true);
    EXPECT_EQ(out["error_kind"], "setup") << out.dump();
    EXPECT_NE(out.value("result", "").find("GAIA_TURN_LOG"), std::string::npos) << out.dump();
    EXPECT_NE(r.stderr_output.find("GAIA_TURN_LOG"), std::string::npos) << r.stderr_output;
}

// A stream reader takes the last line as the record, so a run that never started still ends with one.
TEST_F(GaiacppCli, AStreamJsonRunThatThrowsStillEndsWithTheRecord) {
    bench::MockLlmServer mock;
    const fs::path bad = dir_ / "missing-folder" / "turns.jsonl";
    const gaia::ProcessResult r = run(mock, bad.string(), " --output-format stream-json");
    EXPECT_EQ(r.exitCode, 1) << r.stderr_output;
    const json out = json::parse(r.stdout_output, nullptr, false);
    ASSERT_TRUE(out.is_object()) << "stdout is not one JSON record: " << r.stdout_output;
    EXPECT_EQ(out["type"], "result") << out.dump();
    EXPECT_EQ(out["status"], "error");
    EXPECT_EQ(out["error_kind"], "setup") << out.dump();
}

// It would be dropped without a word: a hosted model has no such switch, the daemon sets its own.
TEST_F(GaiacppCli, ThinkingIsRefusedWhereItCannotWork) {
    bench::MockLlmServer mock;
    const auto hosted = run(mock, "", " -m fireworks.some-model --thinking off");
    EXPECT_EQ(hosted.exitCode, 2) << hosted.stderr_output;
    EXPECT_NE(hosted.stderr_output.find("--thinking applies to local models"), std::string::npos) << hosted.stderr_output;
    EXPECT_EQ(mock.requestCount(), 0);

    auto env = isolated();
    env["GAIA_GAIA_SIDECAR_TOKEN"] = "test-token";
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const auto daemon = gaia::ProcessRunner::run(bin + " --port 0 --thinking off --base-url " + mock.baseUrl(), 30000,
                                                 (dir_ / "work").string(), env);
    EXPECT_EQ(daemon.exitCode, 2) << daemon.stderr_output;
    EXPECT_NE(daemon.stderr_output.find("--thinking doesn't apply to the GAIA daemon"), std::string::npos)
        << daemon.stderr_output;
    // The daemon's agent reads no "thinking" from a settings file, so the message must not send anyone there.
    EXPECT_NE(daemon.stderr_output.find("Settings > Models > Agent"), std::string::npos) << daemon.stderr_output;
}

TEST_F(GaiacppCli, ThinkingIsRefusedForAProviderIdentifiedByTheCatalogue) {
    for (const auto& entry : {json{{"recipe", "cloud"}}, json{{"cloud_provider", "venice"}},
                              json{{"labels", json::array({"chat", "cloud"})}}}) {
        SCOPED_TRACE(entry.dump());
        bench::MockLlmServer mock;
        auto model = entry;
        model["id"] = "venice.some-model";
        mock.setModelsList(json{{"data", json::array({model})}}.dump());
        const auto r = run(mock, "", " -m venice.some-model --thinking on --ctx-size 16384");
        EXPECT_EQ(r.exitCode, 2) << r.stderr_output;
        EXPECT_NE(r.stderr_output.find("--thinking applies to local models"), std::string::npos) << r.stderr_output;
        EXPECT_EQ(mock.requestCount(), 0);
    }
}

TEST_F(GaiacppCli, AutoThinkingDoesNotSendALocalRetryToAHostedAlias) {
    for (const auto& entry : {json{{"recipe", "cloud"}}, json{{"cloud_provider", "venice"}},
                              json{{"labels", json::array({"chat", "cloud"})}}}) {
        SCOPED_TRACE(entry.dump());
        bench::MockLlmServer mock;
        auto model = entry;
        model["id"] = "proxy-alias";
        mock.setModelsList(json{{"data", json::array({model})}}.dump());
        mock.pushResponse(
            R"({"choices":[{"finish_reason":"length","message":{"role":"assistant","content":null,"reasoning_content":"Partly done"}}]})");
        mock.pushResponse(withUsage(finalAnswer("Clear response."), 50, 0, 5));
        // The fixture forces native tools. Automatic tool detection therefore
        // cannot fill in the hosted decision on behalf of the launcher.
        const auto r = run(mock, "", " -m proxy-alias --ctx-size 16384 --effort high");
        ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
        const auto bodies = mock.receivedBodies();
        ASSERT_EQ(bodies.size(), 2u);
        for (const auto& body : bodies) {
            const auto request = json::parse(body);
            EXPECT_FALSE(request.contains("chat_template_kwargs"));
            EXPECT_EQ(request.value("reasoning_effort", ""), "high");
        }
    }
}

TEST_F(GaiacppCli, SavedThinkingWarnsOnHostedModelsUnlessOverridden) {
    std::ofstream(dir_ / "work" / "settings.json") << json{{"thinking", "off"}}.dump();
    for (const std::string target : {" -m accounts/fireworks/models/example", " --provider fireworks",
                                     " -m catalogue-alias"}) {
        SCOPED_TRACE(target);
        for (bool overrideWithAuto : {false, true}) {
            bench::MockLlmServer mock;
            // run() supplies mock-model unless the target names its own model.
            mock.setModelsList(R"({"data":[{"id":"mock-model","downloaded":true},
                                           {"id":"accounts/fireworks/models/example","downloaded":true},
                                           {"id":"catalogue-alias","recipe":"cloud"}]})");
            mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
            std::string args = target + " --config settings.json --effort high";
            if (overrideWithAuto) args += " --thinking auto";
            const auto r = run(mock, "", args, {{"FIREWORKS_API_KEY", "test-only-key"}});
            ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
            const bool warned = r.stderr_output.find("thinking applies to local models") != std::string::npos;
            EXPECT_EQ(warned, !overrideWithAuto) << r.stderr_output;
            if (!overrideWithAuto) EXPECT_NE(r.stderr_output.find("--effort"), std::string::npos);
            const auto bodies = mock.receivedBodies();
            ASSERT_FALSE(bodies.empty());
            const auto req = json::parse(bodies.back());
            EXPECT_FALSE(req.contains("chat_template_kwargs"));
            EXPECT_EQ(req.value("reasoning_effort", ""), "high");
            EXPECT_TRUE(json::parse(r.stdout_output).is_object());
        }
    }
}

TEST_F(GaiacppCli, BadNumericFlagsAndVariablesAreUsageErrors) {
    bench::MockLlmServer mock;
    const auto refused = [&](const std::string& args, const std::map<std::string, std::string>& env,
                             const std::string& name, const std::string& value) {
        const gaia::ProcessResult r = run(mock, "", args, env);
        EXPECT_EQ(r.exitCode, 2) << name << " " << value << ": " << r.stderr_output;
        EXPECT_NE(r.stderr_output.find(name), std::string::npos) << r.stderr_output;
        EXPECT_NE(r.stderr_output.find("'" + value + "'"), std::string::npos) << r.stderr_output;
    };
    refused(" --ctx-size -1", {}, "--ctx-size", "-1");
    refused(" --max-tokens 0", {}, "--max-tokens", "0");
    refused(" --max-tokens 99999999999", {}, "--max-tokens", "99999999999");
    refused(" --max-steps -5", {}, "--max-steps", "-5");
    refused(" --max-steps 5x", {}, "--max-steps", "5x");
    refused(" --temperature nan", {}, "--temperature", "nan");
    refused(" --temperature 2.5", {}, "--temperature", "2.5");
    refused(" --temperature 0.5c", {}, "--temperature", "0.5c");
    refused("", {{"GAIA_MAX_STEPS", "-1"}}, "GAIA_MAX_STEPS", "-1");
    refused("", {{"GAIA_CONTEXT_SIZE", "-4"}}, "GAIA_CONTEXT_SIZE", "-4");
    refused("", {{"GAIA_CPP_CTX_SIZE", "44k"}}, "GAIA_CPP_CTX_SIZE", "44k");
    refused(" --ctx-size 24000", {{"GAIA_CONTEXT_SIZE", "bad"}}, "GAIA_CONTEXT_SIZE", "bad");
    refused(" --port 99999", {}, "--port", "99999");
    refused(" --port -1", {}, "--port", "-1");
    const gaia::ProcessResult twoModes = run(mock, "", " --mcp");
    EXPECT_EQ(twoModes.exitCode, 2) << twoModes.stderr_output;
    EXPECT_NE(twoModes.stderr_output.find("pick one"), std::string::npos) << twoModes.stderr_output;
    EXPECT_EQ(mock.requestCount(), 0);
}

TEST_F(GaiacppCli, FullAccessWithAllowedPathsIsAUsageError) {
    bench::MockLlmServer mock;
    const std::map<std::string, std::string> env = {{"GAIA_ALLOWED_PATHS", (dir_ / "work").string()}};
    const gaia::ProcessResult r = run(mock, "", " --full-access", env);
    EXPECT_EQ(r.exitCode, 2) << r.stderr_output;
    EXPECT_NE(r.stderr_output.find("GAIA_ALLOWED_PATHS"), std::string::npos) << r.stderr_output;
    EXPECT_EQ(mock.requestCount(), 0);
    mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    const gaia::ProcessResult scoped = run(mock, "", "", env);
    EXPECT_EQ(scoped.exitCode, 0) << scoped.stderr_output;
}

TEST_F(GaiacppCli, AllowedPathsNarrowAPlainPrintWriteOutsideTheScope) {
    bench::MockLlmServer mock;
    const fs::path outside = dir_ / "outside.txt";
    mock.pushResponse(withUsage(
        toolCall("file_write", json{{"path", outside.generic_string()}, {"content", "x"}}.dump()),
        100, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("done"), 100, 0, 5));
    const std::map<std::string, std::string> env = {
        {"GAIA_ALLOWED_PATHS", (dir_ / "work").string()}};

    const gaia::ProcessResult r = run(mock, "", " --no-final-check", env);
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    ASSERT_FALSE(fs::exists(outside)) << "plain -p escaped GAIA_ALLOWED_PATHS";

    const json out = json::parse(r.stdout_output);
    ASSERT_EQ(out["tool_calls"].size(), 1u) << out.dump();
    EXPECT_EQ(out["tool_calls"][0]["name"], "file_write");
    EXPECT_EQ(out["tool_calls"][0]["refused"], true) << out.dump();

    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 2u);
    const json followup = json::parse(bodies[1]);
    const auto refusal = std::find_if(followup["messages"].begin(), followup["messages"].end(),
                                      [](const json& message) {
                                          return message.value("role", "") == "tool";
                                      });
    ASSERT_NE(refusal, followup["messages"].end()) << followup.dump();
    const std::string message = refusal->value("content", "");
    EXPECT_NE(message.find("GAIA_ALLOWED_PATHS"), std::string::npos) << followup.dump();
    EXPECT_NE(message.find("Nobody can be asked for access in this run."), std::string::npos) << message;
    EXPECT_NE(message.find("--allow-dir cannot extend GAIA_ALLOWED_PATHS"), std::string::npos) << message;
    EXPECT_EQ(message.find("the user declined"), std::string::npos) << message;
    EXPECT_EQ(message.find("when asked"), std::string::npos) << message;
}

TEST_F(GaiacppCli, AWronglyTypedSettingNamesTheFileAndTheKey) {
    bench::MockLlmServer mock;
    const auto refused = [&](const std::string& name, const json& settings, const std::string& key,
                             const std::string& expected) {
        const fs::path file = dir_ / name;
        std::ofstream(file) << settings.dump();
        const gaia::ProcessResult r = run(mock, "", " --config \"" + file.string() + "\"");
        EXPECT_EQ(r.exitCode, 1) << r.stderr_output;
        EXPECT_NE(r.stderr_output.find(name), std::string::npos) << r.stderr_output;
        EXPECT_NE(r.stderr_output.find("\"" + key + "\" must be " + expected), std::string::npos)
            << r.stderr_output;
        EXPECT_EQ(r.stderr_output.find("json.exception"), std::string::npos) << r.stderr_output;
    };
    refused("list-temperature.json", {{"temperature", json::array({1})}}, "temperature", "a number from 0 to 2");
    refused("hot-temperature.json", {{"temperature", 9}}, "temperature", "a number from 0 to 2");
    refused("number-model.json", {{"modelId", 5}}, "modelId", "a string");
    refused("negative-steps.json", {{"maxSteps", -1}}, "maxSteps", "a whole number, 0 for no limit");
    refused("text-yolo.json", {{"yolo", "yes"}}, "yolo", "true or false");
    refused("text-context.json", {{"contextSize", "big"}}, "contextSize", "a whole number above 0");
    refused("text-streaming.json", {{"streaming", "yes"}}, "streaming", "true or false");
    EXPECT_EQ(mock.requestCount(), 0);
}

TEST_F(GaiacppCli, EveryFailureAfterParsingEndsStdoutWithAnErrorRecord) {
    const auto expectRecord = [](const gaia::ProcessResult& r, const std::string& what) {
        EXPECT_EQ(r.exitCode, 1) << what << ": " << r.stderr_output;
        const json out = json::parse(r.stdout_output, nullptr, false);
        ASSERT_TRUE(out.is_object()) << what << ": stdout is not one JSON record: " << r.stdout_output;
        EXPECT_EQ(out.value("status", ""), "error") << what << ": " << out.dump();
        EXPECT_EQ(out.value("is_error", false), true) << what;
        EXPECT_FALSE(out.value("result", "").empty()) << what;
        EXPECT_FALSE(r.stderr_output.empty()) << what;
    };
    bench::MockLlmServer mock;

    const fs::path corrupt = dir_ / "corrupt.json";
    std::ofstream(corrupt) << "{ \"modelId\": ";
    expectRecord(run(mock, "", " --config \"" + corrupt.string() + "\""), "corrupt settings file");

    const fs::path typed = dir_ / "typed.json";
    std::ofstream(typed) << json{{"temperature", json::array({1})}}.dump();
    expectRecord(run(mock, "", " --config \"" + typed.string() + "\""), "wrongly typed settings file");

    const fs::path mcp = dir_ / "mcp.json";
    std::ofstream(mcp) << json{{"mcpServers", {{"down", {{"url", "http://127.0.0.1:9/mcp"}}}}}}.dump();
    expectRecord(run(mock, "", " --mcp-config \"" + mcp.string() + "\""), "MCP server that cannot start");

    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const fs::path missing = dir_ / "no-such-prompt.txt";
    expectRecord(gaia::ProcessRunner::run(
                     bin + " --prompt-file \"" + missing.string() + "\" -m mock-model --base-url " +
                         mock.baseUrl() + " --output-format json --no-memory --no-skills --no-web",
                     60000, (dir_ / "work").string(),
                     {{"GAIACPP_CONFIG", (dir_ / "no-config.json").string()}}),
                 "unreadable prompt file");
    EXPECT_EQ(mock.requestCount(), 0);

    for (int i = 0; i < 12; ++i) mock.pushResponse(R"({"error":{"message":"model failed to load"}})", 500);
    // One retry: a headless run's six (about a minute and a half) would outlast this test.
    const fs::path oneRetry = dir_ / "one-retry.json";
    std::ofstream(oneRetry) << json{{"llmRetries", 1}}.dump();
    expectRecord(run(mock, "", " --config \"" + oneRetry.string() + "\""), "model failure");
}

// error_kind comes from the failure's HTTP status, so a caller can branch on it.
TEST_F(GaiacppCli, AModelFailureNamesItsErrorKindFromTheStatusNotTheWording) {
    const fs::path oneRetry = dir_ / "one-retry.json";
    std::ofstream(oneRetry) << json{{"llmRetries", 1}}.dump();
    const std::string args = " --config \"" + oneRetry.string() + "\"";
    const auto kindFor = [&](int status, const std::string& message) {
        bench::MockLlmServer mock;
        for (int i = 0; i < 4; ++i) mock.pushResponse(json{{"error", {{"message", message}}}}.dump(), status);
        const gaia::ProcessResult r = run(mock, "", args);
        EXPECT_EQ(r.exitCode, 1) << status << ": " << r.stderr_output;
        const json out = json::parse(r.stdout_output, nullptr, false);
        if (!out.is_object()) return "stdout is not one JSON record: " + r.stdout_output;
        EXPECT_EQ(out.value("is_error", false), true) << r.stdout_output;
        return out.value("error_kind", json()).dump();
    };
    EXPECT_EQ(kindFor(401, "invalid api key"), "\"auth\"");
    EXPECT_EQ(kindFor(403, "forbidden"), "\"auth\"");
    // Words that read like another kind must not change it.
    EXPECT_EQ(kindFor(400, "401 Unauthorized: connection refused, model not found"), "\"task_failed\"");
}

TEST_F(GaiacppCli, AModelServerThatDoesNotAnswerIsModelUnreachable) {
    const fs::path oneRetry = dir_ / "one-retry.json";
    std::ofstream(oneRetry) << json{{"llmRetries", 1}}.dump();
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const gaia::ProcessResult r = gaia::ProcessRunner::run(
        bin + " -p hi -m mock-model --base-url http://127.0.0.1:9/v1 --output-format json --no-memory "
              "--no-skills --no-web --config \"" + oneRetry.string() + "\"",
        60000, (dir_ / "work").string(), isolated());
    EXPECT_EQ(r.exitCode, 1) << r.stderr_output;
    const json out = json::parse(r.stdout_output, nullptr, false);
    ASSERT_TRUE(out.is_object()) << r.stdout_output;
    EXPECT_EQ(out["error_kind"], "model_unreachable") << out.dump();
}

// A default settings file is read by every mode: its "yolo"/"bare" must not quietly take the
// approvals out of serve, the terminal UI or the interactive session.
TEST_F(GaiacppCli, SettingsFileYoloAndBareApplyToHeadlessRunsOnly) {
    bench::MockLlmServer mock;
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const fs::path file = dir_ / "yolo-bare.json";
    std::ofstream(file) << json{{"yolo", true}, {"bare", true}}.dump();
    const gaia::ProcessResult r = gaia::ProcessRunner::run(
        bin + " serve --host 127.0.0.1 --port 0 -m mock-model --base-url " + mock.baseUrl(), 30000,
        (dir_ / "work").string(), {{"GAIACPP_CONFIG", file.string()}});
    EXPECT_EQ(r.exitCode, 2) << r.stderr_output;  // no --server-key-env: it stops before serving
    EXPECT_NE(r.stderr_output.find("\"yolo\": true in"), std::string::npos) << r.stderr_output;
    EXPECT_NE(r.stderr_output.find("\"bare\": true in"), std::string::npos) << r.stderr_output;
    EXPECT_NE(r.stderr_output.find("headless -p runs only"), std::string::npos) << r.stderr_output;
}

namespace {
// The system prompt, the tools and the user's words of one /chat/completions request.
struct SentPrompt {
    std::string system;
    json tools;
    std::string user;
};

SentPrompt sentPrompt(const std::string& body) {
    const json b = json::parse(body);
    SentPrompt p;
    p.tools = b.value("tools", json::array());
    for (const auto& m : b["messages"]) {
        if (m["role"] == "system") p.system += m["content"].get<std::string>();
        if (m["role"] == "user" && m["content"].is_string()) p.user += m["content"].get<std::string>();
    }
    return p;
}
}  // namespace

TEST_F(GaiacppCli, APrintRunExplainsWhatToDoInsteadOfAskingQuestions) {
    for (const std::string fast : {"0", "1"}) {
        SCOPED_TRACE(fast);
        bench::MockLlmServer mock;
        mock.pushResponse(withUsage(finalAnswer("Blue."), 50, 0, 5));
        const auto r = run(mock, "", "", {{"GAIA_FAST", fast}});
        ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
        const auto bodies = mock.receivedBodies();
        ASSERT_FALSE(bodies.empty());
        const auto prompt = sentPrompt(bodies.front());
        const auto note = prompt.system.find("Nobody can answer questions in this run.");
        ASSERT_NE(note, std::string::npos);
        EXPECT_NE(prompt.system.find("only for minor preferences", note), std::string::npos);
        EXPECT_NE(prompt.system.find("Never guess facts, targets or permission", note), std::string::npos);
        EXPECT_EQ(prompt.tools.dump().find("request_user_input"), std::string::npos);
        EXPECT_EQ(prompt.user.find("Nobody can answer questions"), std::string::npos);
    }
}

TEST_F(GaiacppCli, HeadlessRunsKeepTheirFullChecking) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(finalAnswer("plain"), 50, 0, 5));
    ASSERT_EQ(run(mock, "").exitCode, 0);
    const std::string system = sentPrompt(mock.receivedBodies().at(0)).system;
    EXPECT_NE(system.find("5. Verify. After a change, re-read the file, run the test or the program, and look at the "
                          "output.\n6. Keep going"), std::string::npos);
    EXPECT_NE(system.find("it is where the user asked, it opens (load a workbook, deck or document with its library; "
                          "parse a CSV or JSON), and it holds what was asked. Make or fix"), std::string::npos);
    EXPECT_NE(system.find("1. Look before you answer. If the request names files or a folder, list and read them first. "
                          "Never say a file or fact does not exist without checking."), std::string::npos);
    EXPECT_EQ(system.find("without asking the user for more"), std::string::npos);
}

TEST_F(GaiacppCli, AppendSystemPromptGoesLastAndLeavesTheAgentsOwnPromptAndToolsAsTheyWere) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(finalAnswer("plain"), 50, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("added"), 50, 0, 5));
    const gaia::ProcessResult plain = run(mock, "");
    ASSERT_EQ(plain.exitCode, 0) << plain.stderr_output;
    const gaia::ProcessResult added = run(mock, "", " --append-system-prompt \"Reply in one word.\"");
    ASSERT_EQ(added.exitCode, 0) << added.stderr_output;
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 2u);
    const SentPrompt before = sentPrompt(bodies[0]);
    const SentPrompt after = sentPrompt(bodies[1]);

    EXPECT_EQ(before.system.find("Instructions for this run"), std::string::npos) << "the stock prompt changed";
    EXPECT_EQ(after.tools, before.tools) << "the tool schemas changed";
    ASSERT_FALSE(before.system.empty());
    // Everything the agent says itself comes first, unchanged, so a cached prefix still matches.
    const std::string stock = before.system.substr(0, before.system.size() - 1);
    EXPECT_EQ(after.system.compare(0, stock.size(), stock), 0) << after.system;
    const std::string tail = after.system.substr(stock.size());
    EXPECT_NE(tail.find("## Instructions for this run"), std::string::npos) << tail;
    EXPECT_EQ(tail.substr(tail.size() - std::string("Reply in one word.\n\n").size()), "Reply in one word.\n\n") << tail;
    EXPECT_NE(after.user.find("hi"), std::string::npos) << after.user;
    EXPECT_EQ(after.user.find("Reply in one word."), std::string::npos) << "the instructions leaked into the task";
}

TEST_F(GaiacppCli, AppendSystemPromptFromAFileOrTheSettingsFileIsSentAsWritten) {
    bench::MockLlmServer mock;
    for (int i = 0; i < 3; ++i) mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    // A zero-width space and a line break reach the model as they reach it in a prompt: unchanged.
    const std::string written = "Use only the files in this folder.\nNever\xE2\x80\x8B guess.";
    const fs::path file = dir_ / "rules.md";
    std::ofstream(file, std::ios::binary) << written;
    const gaia::ProcessResult fromFile = run(mock, "", " --append-system-prompt-file \"" + file.string() + "\"");
    ASSERT_EQ(fromFile.exitCode, 0) << fromFile.stderr_output;

    const fs::path settings = dir_ / "settings.json";
    std::ofstream(settings) << json{{"appendSystemPrompt", "From the settings file."}}.dump();
    const gaia::ProcessResult fromSettings = run(mock, "", " --config \"" + settings.string() + "\"");
    ASSERT_EQ(fromSettings.exitCode, 0) << fromSettings.stderr_output;
    EXPECT_EQ(fromSettings.stderr_output.find("is not one gaiacpp reads"), std::string::npos)
        << "a key gaiacpp reads was reported as unread: " << fromSettings.stderr_output;
    const gaia::ProcessResult flagWins =
        run(mock, "", " --config \"" + settings.string() + "\" --append-system-prompt \"From the flag.\"");
    ASSERT_EQ(flagWins.exitCode, 0) << flagWins.stderr_output;

    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 3u);
    EXPECT_NE(sentPrompt(bodies[0]).system.find(written + "\n"), std::string::npos) << sentPrompt(bodies[0]).system;
    EXPECT_NE(sentPrompt(bodies[1]).system.find("From the settings file."), std::string::npos);
    EXPECT_NE(sentPrompt(bodies[2]).system.find("From the flag."), std::string::npos);
    EXPECT_EQ(sentPrompt(bodies[2]).system.find("From the settings file."), std::string::npos);
}

TEST_F(GaiacppCli, AppendSystemPromptMistakesStopBeforeTheModelIsAsked) {
    bench::MockLlmServer mock;
    const auto usage = [&](const std::string& args, const std::string& says) {
        const gaia::ProcessResult r = run(mock, "", args);
        EXPECT_EQ(r.exitCode, 2) << args << ": " << r.stderr_output;
        EXPECT_NE(r.stderr_output.find(says), std::string::npos) << args << ": " << r.stderr_output;
    };
    const fs::path file = dir_ / "rules.md";
    std::ofstream(file) << "rules";
    usage(" --append-system-prompt x --append-system-prompt-file \"" + file.string() + "\"", "not both");
    usage(" --append-system-prompt \"  \"", "needs text");
    usage(" --append-system-prompt a --append-system-prompt b", "given twice");
    usage(" --append-system-prompt-file \"" + file.string() + "\" --append-system-prompt-file \"" + file.string() +
              "\"",
          "given twice");

    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const gaia::ProcessResult stdio = gaia::ProcessRunner::run(
        bin + " --stdio --append-system-prompt x -m mock-model --base-url " + mock.baseUrl(), 30000,
        (dir_ / "work").string(), isolated());
    EXPECT_EQ(stdio.exitCode, 2) << stdio.stderr_output;
    EXPECT_NE(stdio.stderr_output.find("go with -p"), std::string::npos) << stdio.stderr_output;

    // Past parsing, a file that can't be used still ends stdout with one error record.
    const auto record = [&](const std::string& args, const std::string& says) {
        const gaia::ProcessResult r = run(mock, "", args);
        EXPECT_EQ(r.exitCode, 1) << args << ": " << r.stderr_output;
        const json out = json::parse(r.stdout_output, nullptr, false);
        ASSERT_TRUE(out.is_object()) << r.stdout_output;
        EXPECT_EQ(out.value("status", ""), "error");
        EXPECT_NE(out.value("result", "").find(says), std::string::npos) << out.dump();
    };
    record(" --append-system-prompt-file \"" + (dir_ / "missing.md").string() + "\"", "Cannot read");
    const fs::path empty = dir_ / "empty.md";
    std::ofstream(empty) << " \n";
    record(" --append-system-prompt-file \"" + empty.string() + "\"", "is empty");
    const fs::path typed = dir_ / "typed.json";
    std::ofstream(typed) << json{{"appendSystemPrompt", json::array({"x"})}}.dump();
    record(" --config \"" + typed.string() + "\"", "\"appendSystemPrompt\" must be a string");
    for (const char* blank : {"", "  \n"}) {
        const fs::path blankFile = dir_ / "blank.json";
        std::ofstream(blankFile) << json{{"appendSystemPrompt", blank}}.dump();
        record(" --config \"" + blankFile.string() + "\"", "not blank text");
    }
    EXPECT_EQ(mock.requestCount(), 0);

    // A default settings file is read by every mode; only -p takes its instructions.
    const fs::path settings = dir_ / "settings.json";
    std::ofstream(settings) << json{{"appendSystemPrompt", "rules"}}.dump();
    std::map<std::string, std::string> env = isolated();
    env["GAIACPP_CONFIG"] = settings.string();
    // No server key, so serve exits 2 straight after reading its settings.
    const gaia::ProcessResult serve = gaia::ProcessRunner::run(
        bin + " serve --host 127.0.0.1 --port 0 -m mock-model --base-url " + mock.baseUrl(), 30000,
        (dir_ / "work").string(), env);
    EXPECT_EQ(serve.exitCode, 2) << serve.stderr_output;

    // A blank value is a mistake only for -p; the other modes still start and only note it.
    std::ofstream(settings) << json{{"appendSystemPrompt", "  "}}.dump();
    const gaia::ProcessResult blankServe = gaia::ProcessRunner::run(
        bin + " serve --host 127.0.0.1 --port 0 -m mock-model --base-url " + mock.baseUrl(), 30000,
        (dir_ / "work").string(), env);
    EXPECT_EQ(blankServe.exitCode, 2) << blankServe.stderr_output;
    EXPECT_NE(blankServe.stderr_output.find("--server-key-env"), std::string::npos)
        << "serve stopped before its own key check: " << blankServe.stderr_output;
    EXPECT_NE(blankServe.stderr_output.find("headless -p runs only"), std::string::npos) << blankServe.stderr_output;
    EXPECT_EQ(blankServe.stderr_output.find("not blank text"), std::string::npos) << blankServe.stderr_output;
    EXPECT_NE(serve.stderr_output.find("\"appendSystemPrompt\" in"), std::string::npos) << serve.stderr_output;
    EXPECT_NE(serve.stderr_output.find("headless -p runs only"), std::string::npos) << serve.stderr_output;
}

namespace {
// Whether one /chat/completions request carries an assistant message with this text.
bool carriesAnswer(const std::string& body, const std::string& text) {
    const json request = json::parse(body);
    for (const auto& m : request["messages"]) {
        if (m["role"] == "assistant" && m["content"].is_string() &&
            m["content"].get<std::string>().find(text) != std::string::npos) {
            return true;
        }
    }
    return false;
}
}  // namespace

TEST_F(GaiacppCli, ResumeCarriesOnTheConversationTheJsonRecordNamed) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(finalAnswer("The answer is 42."), 50, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("Yes, 42."), 60, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("Fresh."), 50, 0, 5));
    const gaia::ProcessResult first = run(mock, "");
    ASSERT_EQ(first.exitCode, 0) << first.stderr_output;
    const std::string id = json::parse(first.stdout_output).value("session_id", "");
    ASSERT_FALSE(id.empty()) << first.stdout_output;
    EXPECT_TRUE(fs::exists(dir_ / "gaia-home" / "sessions" / (id + ".json"))) << "saved in the GAIA home's sessions";

    const gaia::ProcessResult second = run(mock, "", " --resume " + id);
    ASSERT_EQ(second.exitCode, 0) << second.stderr_output;
    EXPECT_EQ(json::parse(second.stdout_output).value("session_id", ""), id) << "the same session carries on";
    const gaia::ProcessResult fresh = run(mock, "");
    ASSERT_EQ(fresh.exitCode, 0) << fresh.stderr_output;
    EXPECT_NE(json::parse(fresh.stdout_output).value("session_id", ""), id) << "a run without --resume starts anew";

    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 3u);
    EXPECT_TRUE(carriesAnswer(bodies[1], "The answer is 42.")) << "the earlier turn was not sent: " << bodies[1];
    EXPECT_FALSE(carriesAnswer(bodies[2], "The answer is 42.")) << bodies[2];
    EXPECT_FALSE(carriesAnswer(bodies[2], "Yes, 42.")) << bodies[2];
}

TEST_F(GaiacppCli, ResumeImportsOnlyLegacyConversationTextAndPreservesOriginal) {
    const auto sessions = dir_ / "gaia-home" / "sessions";
    fs::create_directories(sessions);
    const std::string original = R"({"session_id":"legacy","chat_history":[{"role":"user","content":"Name it."},
        {"role":"assistant","content":"Sea otter."}],"indexed_documents":["private-example.txt"],
        "path_permissions":["never-granted"],"watched_directories":["not-watched"]})";
    std::ofstream(sessions / "legacy.json", std::ios::binary) << original;
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(finalAnswer("Continuing the chat."), 60, 0, 5));
    const auto result = run(mock, "", " --resume legacy");
    ASSERT_EQ(result.exitCode, 0) << result.stderr_output;
    const auto out = json::parse(result.stdout_output);
    const auto id = out.value("session_id", "");
    ASSERT_FALSE(id.empty());
    EXPECT_NE(id, "legacy");
    EXPECT_EQ(out.value("resumed_from", ""), "legacy");
    std::ifstream saved(sessions / "legacy.json", std::ios::binary);
    EXPECT_EQ(std::string(std::istreambuf_iterator<char>(saved), {}), original);
    ASSERT_TRUE(fs::is_regular_file(sessions / (id + ".json")));
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 1u);
    EXPECT_TRUE(carriesAnswer(bodies[0], "Sea otter."));
    for (const std::string& marker : {"private-example.txt", "never-granted", "not-watched"}) {
        EXPECT_EQ(bodies.front().find(marker), std::string::npos);
    }
}

TEST_F(GaiacppCli, ContinueCarriesOnTheLatestSessionOfThisFolderOnly) {
    bench::MockLlmServer mock;
    fs::create_directories(dir_ / "other");
    const std::string other = " --cwd \"" + (dir_ / "other").string() + "\"";
    mock.pushResponse(withUsage(finalAnswer("Older here."), 50, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("Latest here."), 50, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("In the other folder."), 50, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("Continued."), 50, 0, 5));
    ASSERT_EQ(run(mock, "").exitCode, 0);
    const gaia::ProcessResult latest = run(mock, "");
    ASSERT_EQ(latest.exitCode, 0) << latest.stderr_output;
    ASSERT_EQ(run(mock, "", other).exitCode, 0);
    // A copied or synced folder has new file times, which say nothing about the sessions.
    const std::string latestId = json::parse(latest.stdout_output).value("session_id", "");
    fs::last_write_time(dir_ / "gaia-home" / "sessions" / (latestId + ".json"),
                        fs::file_time_type::clock::now() - std::chrono::hours(1));

    const gaia::ProcessResult cont = run(mock, "", " --continue");
    ASSERT_EQ(cont.exitCode, 0) << cont.stderr_output;
    EXPECT_EQ(json::parse(cont.stdout_output).value("session_id", ""),
              json::parse(latest.stdout_output).value("session_id", ""));
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 4u);
    EXPECT_TRUE(carriesAnswer(bodies[3], "Latest here.")) << bodies[3];
    EXPECT_FALSE(carriesAnswer(bodies[3], "Older here.")) << "an older session of this folder was taken";
    EXPECT_FALSE(carriesAnswer(bodies[3], "In the other folder.")) << "another folder's session was taken";
}

TEST_F(GaiacppCli, AnUnknownSessionOrAnEmptyFolderIsAnErrorNeverAFreshStart) {
    bench::MockLlmServer mock;
    const auto record = [&](const std::string& args, const std::string& says) {
        const gaia::ProcessResult r = run(mock, "", args);
        EXPECT_EQ(r.exitCode, 1) << args << ": " << r.stderr_output;
        const json out = json::parse(r.stdout_output, nullptr, false);
        ASSERT_TRUE(out.is_object()) << r.stdout_output;
        EXPECT_EQ(out.value("status", ""), "error");
        EXPECT_NE(out.value("result", "").find(says), std::string::npos) << out.dump();
    };
    record(" --continue", "No gaiacpp -p session was saved in");
    record(" --resume session-20200101-000000-deadbeef", "No saved session 'session-20200101-000000-deadbeef'");
    fs::create_directories(dir_ / "gaia-home" / "sessions");
    std::ofstream(dir_ / "gaia-home" / "sessions" / "broken.json") << "{ not json";
    record(" --resume broken", "broken");
    EXPECT_EQ(mock.requestCount(), 0) << "the model was asked anyway";

    const auto usage = [&](const std::string& args, const std::string& says) {
        const gaia::ProcessResult r = run(mock, "", args);
        EXPECT_EQ(r.exitCode, 2) << args << ": " << r.stderr_output;
        EXPECT_NE(r.stderr_output.find(says), std::string::npos) << args << ": " << r.stderr_output;
    };
    usage(" --resume ../../etc/passwd", "--resume needs a session id");
    usage(" --resume x --continue", "not both");
    usage(" --resume \"\"", "got an empty value");
    usage(" --resume \"\" --continue", "got an empty value");
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const gaia::ProcessResult stdio = gaia::ProcessRunner::run(
        bin + " --stdio --continue -m mock-model --base-url " + mock.baseUrl(), 30000, (dir_ / "work").string(),
        isolated());
    EXPECT_EQ(stdio.exitCode, 2) << stdio.stderr_output;
    EXPECT_NE(stdio.stderr_output.find("need an interactive run or -p"), std::string::npos) << stdio.stderr_output;
}

namespace {
const json kTodoSchema = {{"type", "object"},
                          {"required", json::array({"todos"})},
                          {"properties", {{"todos", {{"type", "array"}, {"items", {{"type", "string"}}}}}}}};
}  // namespace

TEST_F(GaiacppCli, AnAnswerThatMeetsTheSchemaComesBackAsStructuredResult) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(finalAnswer(R"({"todos": ["fix the parser"]})"), 50, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("```json\n{\"todos\": []}\n```"), 50, 0, 5));
    const fs::path schema = dir_ / "todos.schema.json";
    std::ofstream(schema) << kTodoSchema.dump();
    const gaia::ProcessResult r = run(mock, "", " --json-schema \"" + schema.string() + "\"");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    const json out = json::parse(r.stdout_output);
    EXPECT_EQ(out["structured_result"], json({{"todos", json::array({"fix the parser"})}}));
    EXPECT_EQ(out["result"], R"({"todos": ["fix the parser"]})") << "the answer as written stays in result";
    EXPECT_EQ(out["num_llm_calls"], 1) << "no repair was needed";
    EXPECT_FALSE(out.contains("schema_errors"));
    const SentPrompt sent = sentPrompt(mock.receivedBodies()[0]);
    EXPECT_NE(sent.system.find("## Answer format"), std::string::npos);
    EXPECT_NE(sent.system.find("\"todos\""), std::string::npos) << "the model was not shown the schema";

    // Inline schema; one ```json fence is read as the answer; text output prints the JSON alone.
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const gaia::ProcessResult text = gaia::ProcessRunner::run(
        bin + " -p hi -m mock-model --base-url " + mock.baseUrl() +
            " --native-tools always --no-memory --no-skills --no-web --json-schema \"{\\\"type\\\":\\\"object\\\"}\"",
        60000, (dir_ / "work").string(), isolated());
    ASSERT_EQ(text.exitCode, 0) << text.stderr_output;
    EXPECT_EQ(text.stdout_output.substr(0, text.stdout_output.find_last_not_of("\r\n") + 1), R"({"todos":[]})");
}

TEST_F(GaiacppCli, AnAnswerThatMissesTheSchemaGetsOneRepairWithoutTools) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(finalAnswer("The TODOs are: fix the parser."), 50, 0, 5));
    mock.pushResponse(withUsage(finalAnswer(R"({"todos": ["fix the parser"]})"), 30, 0, 7));
    const fs::path schema = dir_ / "todos.schema.json";
    std::ofstream(schema) << kTodoSchema.dump();
    const gaia::ProcessResult r = run(mock, "", " --json-schema \"" + schema.string() + "\"");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    const json out = json::parse(r.stdout_output);
    EXPECT_EQ(out["structured_result"], json({{"todos", json::array({"fix the parser"})}}));
    EXPECT_EQ(out["num_llm_calls"], 2);
    EXPECT_EQ(out["input_tokens"], 80) << "the repair request is counted";
    EXPECT_EQ(out["output_tokens"], 12);
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 2u);
    const json repair = json::parse(bodies[1]);
    EXPECT_FALSE(repair.contains("tools")) << "the repair request offers no tools";
    const std::string asked = repair["messages"].back()["content"].get<std::string>();
    EXPECT_NE(asked.find("The TODOs are: fix the parser."), std::string::npos) << asked;
    EXPECT_NE(asked.find("not a JSON value"), std::string::npos) << asked;
}

TEST_F(GaiacppCli, SchemaRepairKeepsTheLocalThinkingChoiceAndTheHostedEffort) {
    const fs::path schema = dir_ / "todos.schema.json";
    std::ofstream(schema) << kTodoSchema.dump();
    for (const std::string mode : {"off", "on", "auto", "hosted", "label"}) {
        SCOPED_TRACE(mode);
        bench::MockLlmServer mock;
        mock.pushResponse(withUsage(finalAnswer("The TODOs are: fix the parser."), 50, 0, 5));
        mock.pushResponse(withUsage(finalAnswer(R"({"todos": ["fix the parser"]})"), 30, 0, 7));
        std::string args = " --effort high --json-schema \"" + schema.string() + "\"";
        if (mode == "hosted" || mode == "label") {
            std::ofstream(dir_ / "work" / "settings.json") << json{{"thinking", "off"}}.dump();
            args += " --config settings.json";
            if (mode == "hosted") {
                args += " --provider fireworks";
            } else {
                mock.setModelsList(R"({"data":[{"id":"venice.some-model","labels":["cloud"]}]})");
                args += " -m venice.some-model";
            }
        } else {
            args += " --thinking " + mode;
        }
        const auto r = run(mock, "", args, {{"FIREWORKS_API_KEY", "test-only-key"}});
        ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
        if (mode == "hosted" || mode == "label") {
            EXPECT_NE(r.stderr_output.find("thinking applies to local models"), std::string::npos);
        }
        const auto bodies = mock.receivedBodies();
        ASSERT_EQ(bodies.size(), 2u);
        for (const auto& body : bodies) {
            const auto request = json::parse(body);
            if (mode == "on" || mode == "off") {
                EXPECT_EQ(request.at("chat_template_kwargs"), (json{{"enable_thinking", mode == "on"}}));
            } else {
                EXPECT_FALSE(request.contains("chat_template_kwargs"));
            }
            if (mode == "off") {
                EXPECT_FALSE(request.contains("reasoning_effort"));
            } else {
                EXPECT_EQ(request.value("reasoning_effort", ""), "high");
            }
        }
    }
}

TEST_F(GaiacppCli, SchemaRepairUsesTheEffectiveQwenThinkingChoiceOnlyForLocalModels) {
    const fs::path schema = dir_ / "todos.schema.json";
    std::ofstream(schema) << kTodoSchema.dump();
    for (const std::string effort : {"none", "off", "high"}) {
        SCOPED_TRACE(effort);
        for (const bool cloud : {false, true}) {
            SCOPED_TRACE(cloud);
            bench::MockLlmServer mock;
            if (cloud) {
                mock.setModelsList(R"({"data":[{"id":"Qwen4-35B-A3B-GGUF","labels":["cloud"]}]})");
            } else {
                mock.setModelsList(R"({"data":[{"id":"Qwen4-35B-A3B-GGUF","recipe":"llamacpp","downloaded":true}]})");
            }
            mock.pushResponse(withUsage(finalAnswer("The TODOs are: fix the parser."), 50, 0, 5));
            mock.pushResponse(withUsage(finalAnswer(R"({"todos": ["fix the parser"]})"), 30, 0, 7));
            const auto r = run(mock, "", " -m Qwen4-35B-A3B-GGUF --effort " + effort +
                                             " --json-schema \"" + schema.string() + "\"");
            ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
            const auto bodies = mock.receivedBodies();
            ASSERT_EQ(bodies.size(), 2u);
            for (const auto& body : bodies) {
                const json request = json::parse(body);
                EXPECT_EQ(request.value("reasoning_effort", ""), effort);
                if (cloud) {
                    EXPECT_FALSE(request.contains("chat_template_kwargs"));
                } else {
                    EXPECT_EQ(request.at("chat_template_kwargs"), (json{{"enable_thinking", effort == "high"}}));
                }
            }
        }
    }
}

TEST_F(GaiacppCli, ExplicitThinkingOnOmitsADisablingEffortOnBothSchemaRequests) {
    const fs::path schema = dir_ / "todos.schema.json";
    std::ofstream(schema) << kTodoSchema.dump();
    for (const std::string effort : {"none", "off"}) {
        SCOPED_TRACE(effort);
        bench::MockLlmServer mock;
        mock.setModelsList(R"({"data":[{"id":"Qwen4-35B-A3B-GGUF","recipe":"llamacpp","downloaded":true}]})");
        mock.pushResponse(withUsage(finalAnswer("The TODOs are: fix the parser."), 50, 0, 5));
        mock.pushResponse(withUsage(finalAnswer(R"({"todos": ["fix the parser"]})"), 30, 0, 7));
        const std::string args = " -m Qwen4-35B-A3B-GGUF --thinking on --json-schema \"" + schema.string() + "\"";
        const auto r = effort == "off" ? run(mock, "", args, {{"GAIA_REASONING_EFFORT", effort}})
                                       : run(mock, "", args + " --effort " + effort);
        ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
        const auto bodies = mock.receivedBodies();
        ASSERT_EQ(bodies.size(), 2u);
        for (const auto& body : bodies) {
            const json request = json::parse(body);
            EXPECT_EQ(request.at("chat_template_kwargs"), (json{{"enable_thinking", true}}));
            EXPECT_FALSE(request.contains("reasoning_effort"));
        }
    }
}

TEST_F(GaiacppCli, AnAnswerStillOffTheSchemaAfterTheRepairFailsTheRunNeverFreeText) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(finalAnswer(R"({"todos": "fix the parser"})"), 50, 0, 5));
    mock.pushResponse(withUsage(finalAnswer(R"({"todo": ["fix the parser"]})"), 30, 0, 7));
    const fs::path schema = dir_ / "todos.schema.json";
    std::ofstream(schema) << kTodoSchema.dump();
    const gaia::ProcessResult r = run(mock, "", " --json-schema \"" + schema.string() + "\"");
    EXPECT_EQ(r.exitCode, 1) << r.stderr_output;
    const json out = json::parse(r.stdout_output);
    EXPECT_EQ(out["status"], "error");
    EXPECT_EQ(out["is_error"], true);
    EXPECT_FALSE(out.contains("structured_result"));
    EXPECT_EQ(out["schema_errors"], json::array({"$.todos: required, but missing"})) << out.dump();
    EXPECT_EQ(mock.requestCount(), 2) << "exactly one repair attempt";
    EXPECT_NE(r.stderr_output.find("after one repair attempt"), std::string::npos) << r.stderr_output;

    // Text output: nothing on stdout but checked JSON, so the prose is never taken for it.
    mock.pushResponse(withUsage(finalAnswer("Just prose."), 50, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("Still prose."), 30, 0, 7));
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const gaia::ProcessResult text = gaia::ProcessRunner::run(
        bin + " -p hi -m mock-model --base-url " + mock.baseUrl() +
            " --native-tools always --no-memory --no-skills --no-web --json-schema \"" + schema.string() + "\"",
        60000, (dir_ / "work").string(), isolated());
    EXPECT_EQ(text.exitCode, 1) << text.stderr_output;
    EXPECT_EQ(text.stdout_output.find_first_not_of(" \r\n"), std::string::npos) << text.stdout_output;
}

TEST_F(GaiacppCli, AFailedRepairRequestStillReportsTheTurnAndItsSession) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(finalAnswer("Prose, not JSON."), 50, 0, 5));
    mock.pushResponse(R"({"error": {"message": "the model is not loaded"}})", 400);
    const fs::path schema = dir_ / "todos.schema.json";
    std::ofstream(schema) << kTodoSchema.dump();
    const fs::path turnLog = dir_ / "turns.jsonl";
    const gaia::ProcessResult r =
        run(mock, turnLog.string(), " --json-schema \"" + schema.string() + "\"");
    EXPECT_EQ(r.exitCode, 1) << r.stderr_output;
    const json out = json::parse(r.stdout_output, nullptr, false);
    ASSERT_TRUE(out.is_object()) << r.stdout_output;
    EXPECT_EQ(out.value("status", ""), "error");
    EXPECT_EQ(out.value("result", ""), "Prose, not JSON.") << "the turn's answer was lost";
    EXPECT_FALSE(out.value("session_id", "").empty()) << "the session was lost";
    EXPECT_EQ(out.value("num_llm_calls", 0), 2);
    ASSERT_TRUE(out.contains("schema_errors")) << out.dump();
    EXPECT_NE(out["schema_errors"][0].get<std::string>().find("the repair request failed"), std::string::npos)
        << out.dump();

    // The turn log has the repair call and the reason too.
    std::ifstream in(turnLog);
    std::string line;
    ASSERT_TRUE(std::getline(in, line));
    const json logged = json::parse(line);
    EXPECT_EQ(logged["schema_errors"], out["schema_errors"]);
    ASSERT_EQ(logged["llm_calls"].size(), 2u) << logged["llm_calls"].dump();
    EXPECT_EQ(logged["llm_calls"][1].value("purpose", ""), "schema_repair");
}

TEST_F(GaiacppCli, AnInlineTrueSchemaIsASchemaNotAFileName) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(finalAnswer("42"), 50, 0, 5));
    const gaia::ProcessResult r = run(mock, "", " --json-schema true");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    EXPECT_EQ(json::parse(r.stdout_output)["structured_result"], json(42));
}

TEST_F(GaiacppCli, ASchemaThatCantBeCheckedStopsBeforeTheModelIsAsked) {
    bench::MockLlmServer mock;
    const auto record = [&](const std::string& args, const std::string& says) {
        const gaia::ProcessResult r = run(mock, "", args);
        EXPECT_EQ(r.exitCode, 1) << args << ": " << r.stderr_output;
        const json out = json::parse(r.stdout_output, nullptr, false);
        ASSERT_TRUE(out.is_object()) << r.stdout_output;
        EXPECT_EQ(out.value("status", ""), "error");
        EXPECT_NE(out.value("result", "").find(says), std::string::npos) << out.dump();
    };
    const fs::path unsupported = dir_ / "if.schema.json";
    std::ofstream(unsupported) << json{{"if", {{"type", "string"}}}, {"then", true}}.dump();
    record(" --json-schema \"" + unsupported.string() + "\"", "\"if\" is not a keyword gaiacpp checks");
    const fs::path broken = dir_ / "broken.schema.json";
    std::ofstream(broken) << "{ \"type\": ";
    record(" --json-schema \"" + broken.string() + "\"", "is not valid JSON");
    record(" --json-schema \"" + (dir_ / "missing.json").string() + "\"", "Cannot read --json-schema");
    EXPECT_EQ(mock.requestCount(), 0);

    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const gaia::ProcessResult stdio = gaia::ProcessRunner::run(
        bin + " --stdio --json-schema x.json -m mock-model --base-url " + mock.baseUrl(), 30000,
        (dir_ / "work").string(), isolated());
    EXPECT_EQ(stdio.exitCode, 2) << stdio.stderr_output;
    EXPECT_NE(stdio.stderr_output.find("--json-schema goes with -p"), std::string::npos) << stdio.stderr_output;
}

TEST_F(GaiacppCli, TheSavedSessionFlagsGoWithStdioAndAListingNeedsItsTranscript) {
    bench::MockLlmServer mock;
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const std::string rest = " -m mock-model --base-url " + mock.baseUrl();
    const auto run = [&](const std::string& args) {
        return gaia::ProcessRunner::run(bin + args + rest, 30000, (dir_ / "work").string(), isolated());
    };
    const gaia::ProcessResult print = run(" -p hello --history-file " + (dir_ / "0123456789abcdef.sqlite3").string());
    EXPECT_EQ(print.exitCode, 2) << print.stderr_output;
    EXPECT_NE(print.stderr_output.find("--history-file and --session-kind go with --stdio"), std::string::npos)
        << print.stderr_output;
    const gaia::ProcessResult bare = run(" --stdio --session-kind chat");
    EXPECT_EQ(bare.exitCode, 2) << bare.stderr_output;
    EXPECT_NE(bare.stderr_output.find("--session-kind needs --history-file"), std::string::npos) << bare.stderr_output;
    // A name a host could not list: said on the wire, where the host reads it.
    const gaia::ProcessResult named = run(" --stdio --session-kind chat --history-file " + (dir_ / "notes.sqlite3").string());
    EXPECT_EQ(named.exitCode, 1) << named.stderr_output;
    EXPECT_NE(named.stdout_output.find("named <id>.sqlite3 with a hex id"), std::string::npos) << named.stdout_output;
    EXPECT_EQ(mock.requestCount(), 0);
}

TEST_F(GaiacppCli, ContinueMatchesTheFolderHoweverItIsWrittenAndUsesTheFileName) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(finalAnswer("Saved here."), 50, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("Continued."), 50, 0, 5));
    const gaia::ProcessResult first = run(mock, "");
    ASSERT_EQ(first.exitCode, 0) << first.stderr_output;
    const fs::path sessions = dir_ / "gaia-home" / "sessions";
    const fs::path saved = sessions / (json::parse(first.stdout_output).value("session_id", "") + ".json");
    json file = json::parse(std::ifstream(saved));
    // The same folder written another way, and a file whose name is not the id inside it.
    std::string folder = file["working_directory"].get<std::string>() + "/./";
#ifdef _WIN32
    for (auto& c : folder) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
#endif
    file["working_directory"] = folder;
    std::ofstream(sessions / "renamed-session.json") << file.dump();
    fs::remove(saved);

    const gaia::ProcessResult cont = run(mock, "", " --continue");
    ASSERT_EQ(cont.exitCode, 0) << cont.stderr_output;
    EXPECT_EQ(json::parse(cont.stdout_output).value("session_id", ""), "renamed-session");
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 2u);
    EXPECT_TRUE(carriesAnswer(bodies[1], "Saved here.")) << bodies[1];
}

TEST_F(GaiacppCli, ContinueStopsAtANewerSessionFileItCannotRead) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(finalAnswer("Saved here."), 50, 0, 5));
    ASSERT_EQ(run(mock, "").exitCode, 0);
    const fs::path broken = dir_ / "gaia-home" / "sessions" / "newer.json";
    std::ofstream(broken) << "{ not json";
    fs::last_write_time(broken, fs::file_time_type::clock::now() + std::chrono::hours(1));

    const gaia::ProcessResult r = run(mock, "", " --continue");
    EXPECT_EQ(r.exitCode, 1) << r.stderr_output;
    const json out = json::parse(r.stdout_output, nullptr, false);
    ASSERT_TRUE(out.is_object()) << r.stdout_output;
    EXPECT_EQ(out.value("status", ""), "error");
    EXPECT_NE(out.value("result", "").find("newer.json"), std::string::npos) << out.dump();
    EXPECT_NE(out.value("result", "").find("can't be read"), std::string::npos) << out.dump();
    EXPECT_EQ(mock.requestCount(), 1) << "an older session was carried on instead";
}

TEST_F(GaiacppCli, ASessionThatCantBeSavedStillReportsTheTurn) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(finalAnswer("First."), 50, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("Done anyway."), 50, 0, 5));
    const gaia::ProcessResult first = run(mock, "");
    ASSERT_EQ(first.exitCode, 0) << first.stderr_output;
    const std::string id = json::parse(first.stdout_output).value("session_id", "");
    const fs::path sessions = dir_ / "gaia-home" / "sessions";
    const fs::path saved = sessions / (id + ".json");

    // Read-only file and folder: the session still loads, but saving over it fails.
    const auto readOnly = fs::perms::owner_write | fs::perms::group_write | fs::perms::others_write;
    fs::permissions(saved, readOnly, fs::perm_options::remove);
    fs::permissions(sessions, readOnly, fs::perm_options::remove);
    bool canStillSave = false;
    {
        const fs::path probe = sessions / "probe.tmp";
        std::ofstream out(probe);
        if (out.is_open()) {
            out << "x";
            out.close();
            std::error_code ec;
            fs::rename(probe, sessions / "probe-target.json", ec);
            canStillSave = true;  // a new file could be written in the folder
            fs::remove(probe, ec);
            fs::remove(sessions / "probe-target.json", ec);
        }
    }
#ifdef _WIN32
    {
        // Windows ignores a folder's read-only flag; what fails is replacing the read-only file.
        std::ofstream(sessions / "probe.tmp") << "x";
        std::error_code ec;
        fs::copy_file(saved, sessions / "probe-target.json", ec);
        fs::permissions(sessions / "probe-target.json", readOnly, fs::perm_options::remove, ec);
        fs::rename(sessions / "probe.tmp", sessions / "probe-target.json", ec);
        canStillSave = !ec;
        fs::permissions(sessions / "probe-target.json", readOnly, fs::perm_options::add, ec);
        fs::remove(sessions / "probe.tmp", ec);
        fs::remove(sessions / "probe-target.json", ec);
    }
#endif
    if (canStillSave) {
        fs::permissions(sessions, readOnly, fs::perm_options::add);
        fs::permissions(saved, readOnly, fs::perm_options::add);
        GTEST_SKIP() << "this account can still write read-only files, so a failed save can't be staged";
    }

    const gaia::ProcessResult r = run(mock, "", " --resume " + id);
    fs::permissions(sessions, readOnly, fs::perm_options::add);
    fs::permissions(saved, readOnly, fs::perm_options::add);
    EXPECT_EQ(r.exitCode, 0) << r.stderr_output;
    const json out = json::parse(r.stdout_output, nullptr, false);
    ASSERT_TRUE(out.is_object()) << r.stdout_output;
    EXPECT_EQ(out.value("status", ""), "success");
    EXPECT_EQ(out.value("result", ""), "Done anyway.");
    EXPECT_FALSE(out.contains("session_id")) << "no id to resume when nothing was saved";
    EXPECT_EQ(out.value("session_saved", true), false);
    EXPECT_FALSE(out.value("session_error", "").empty());
    EXPECT_NE(r.stderr_output.find("could not be saved"), std::string::npos) << r.stderr_output;
}

TEST_F(GaiacppCli, NoSessionPersistenceSavesNothingAndReportsNoId) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(finalAnswer("Not kept."), 50, 0, 5));
    const gaia::ProcessResult r = run(mock, "", " --no-session-persistence");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    const json out = json::parse(r.stdout_output);
    EXPECT_FALSE(out.contains("session_id"));
    EXPECT_FALSE(out.contains("session_saved"));
    const fs::path sessions = dir_ / "gaia-home" / "sessions";
    EXPECT_TRUE(!fs::exists(sessions) || fs::is_empty(sessions)) << "a session file was written";

    // With --resume it carries the session on but leaves the saved copy as it was.
    mock.pushResponse(withUsage(finalAnswer("Kept."), 50, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("Read, not saved."), 50, 0, 5));
    const gaia::ProcessResult kept = run(mock, "");
    ASSERT_EQ(kept.exitCode, 0) << kept.stderr_output;
    const std::string id = json::parse(kept.stdout_output).value("session_id", "");
    std::ifstream before(sessions / (id + ".json"));
    const std::string savedBefore((std::istreambuf_iterator<char>(before)), std::istreambuf_iterator<char>());
    before.close();
    const gaia::ProcessResult resumed = run(mock, "", " --resume " + id + " --no-session-persistence");
    ASSERT_EQ(resumed.exitCode, 0) << resumed.stderr_output;
    EXPECT_FALSE(json::parse(resumed.stdout_output).contains("session_id"));
    EXPECT_TRUE(carriesAnswer(mock.receivedBodies().back(), "Kept.")) << "the session was not carried on";
    std::ifstream after(sessions / (id + ".json"));
    const std::string savedAfter((std::istreambuf_iterator<char>(after)), std::istreambuf_iterator<char>());
    EXPECT_EQ(savedAfter, savedBefore) << "the saved session was changed";
}

TEST_F(GaiacppCli, ServeWithoutAKeyDoesNotStart) {
    bench::MockLlmServer mock;
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const gaia::ProcessResult r = gaia::ProcessRunner::run(
        bin + " serve --host 127.0.0.1 --port 0 -m mock-model --base-url " + mock.baseUrl() +
            " --no-memory --no-skills --no-web",
        30000, (dir_ / "work").string(), {{"GAIACPP_CONFIG", (dir_ / "no-config.json").string()}});
    EXPECT_EQ(r.exitCode, 2) << r.stderr_output;
    EXPECT_NE(r.stderr_output.find("--server-key-env"), std::string::npos) << r.stderr_output;
    EXPECT_EQ(r.stdout_output.find("\"ready\""), std::string::npos) << r.stdout_output;
}

TEST_F(GaiacppCli, ServeOnAPortInUseFailsWithoutWaiting) {
    bench::MockLlmServer mock;
    // A listener that shares its port with nobody, whatever options the other side sets.
    httplib::Server blocker;
    blocker.set_socket_options([](socket_t sock) {
#ifdef _WIN32
        int yes = 1;
        setsockopt(sock, SOL_SOCKET, SO_EXCLUSIVEADDRUSE, reinterpret_cast<const char*>(&yes), sizeof(yes));
#else
        (void)sock;
#endif
    });
    const int port = blocker.bind_to_any_port("127.0.0.1");
    ASSERT_GT(port, 0);

    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const std::string cmd = bin + " serve --host 127.0.0.1 --port " + std::to_string(port) +
                            " -m mock-model --base-url " + mock.baseUrl() +
                            " --no-memory --no-skills --no-web --server-key-env SERVE_KEY";
    const auto t0 = std::chrono::steady_clock::now();
    const gaia::ProcessResult r = gaia::ProcessRunner::run(
        cmd, 30000, (dir_ / "work").string(),
        {{"GAIACPP_CONFIG", (dir_ / "no-config.json").string()}, {"SERVE_KEY", "test-key"}});
    const auto elapsed = std::chrono::steady_clock::now() - t0;
    blocker.stop();

    EXPECT_NE(r.exitCode, 0);
    EXPECT_NE(r.stderr_output.find("failed to bind"), std::string::npos) << r.stderr_output;
    EXPECT_EQ(r.stdout_output.find("\"ready\""), std::string::npos) << r.stdout_output;
    // The wait this guards against is 10 s on top of a cold process start.
    EXPECT_LT(elapsed, std::chrono::seconds(9)) << "the bind error waited for the ready announcement";
}

TEST_F(GaiacppCli, AHelperRunShowsInTheJsonOutputAndTheStepLog) {
    bench::MockLlmServer mock;
    // One helper at a time, so the replies are taken in order: parent, helper, helper, parent.
    mock.pushResponse(withUsage(
        toolCall("delegate_task", R"({"tasks":[{"task":"what does note.txt say","paths":["note.txt"]}]})"), 1000, 0, 40));
    mock.pushResponse(withUsage(toolCall("file_read", R"({"path":"note.txt"})"), 300, 0, 10));
    mock.pushResponse(withUsage(finalAnswer("note.txt says hello"), 350, 200, 15));
    mock.pushResponse(withUsage(finalAnswer("It says hello."), 1200, 900, 20));
    const fs::path steps = dir_ / "steps.jsonl";

    const gaia::ProcessResult r = run(mock, "", " --max-helpers 1 --no-final-check", {{"GAIA_STEP_LOG", steps.string()}});
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;

    const json out = json::parse(r.stdout_output);
    EXPECT_EQ(out["result"], "It says hello.");
    ASSERT_TRUE(out.contains("helpers")) << out.dump(2);
    EXPECT_EQ(out["helpers"]["runs"], 1);
    EXPECT_EQ(out["helpers"]["ok"], 1);
    EXPECT_EQ(out["helpers"]["failed"], 0);
    EXPECT_EQ(out["helpers"]["width"], 1);
    EXPECT_EQ(out["helpers"]["input_tokens"], 650);
    EXPECT_EQ(out["helpers"]["cached_tokens"], 200);
    EXPECT_EQ(out["helpers"]["output_tokens"], 25);
    EXPECT_EQ(out["helpers"]["llm_retries"], 0);
    EXPECT_EQ(out["helpers"]["rate_limited"], 0);
    EXPECT_EQ(out["input_tokens"], 2850) << "the run's total counts the helper's tokens";
    EXPECT_EQ(out["cached_tokens"], 1100);
    EXPECT_EQ(out["output_tokens"], 85);
    EXPECT_EQ(out["num_tool_calls"], 1) << "the parent made one call; the helper's are its own";

    std::ifstream in(steps);
    int helperLines = 0, helperCalls = 0;
    for (std::string line; std::getline(in, line);) {
        const json step = json::parse(line);
        if (step.value("kind", "") == "helper") {
            ++helperLines;
            EXPECT_EQ(step["status"], "ok");
        } else if (step.contains("helper")) {
            ++helperCalls;
        }
    }
    EXPECT_EQ(helperLines, 1);
    EXPECT_EQ(helperCalls, 3) << "two model calls and one tool call, each tagged with the helper";
}

TEST_F(GaiacppCli, AHelpersRetriesReachTheTopLevelTotals) {
    bench::MockLlmServer mock;
    // One helper at a time, so the replies are taken in order: parent, helper 429, helper read,
    // helper answer, parent. The helper reads its file, so the evidence check does not ask again.
    mock.pushResponse(withUsage(
        toolCall("delegate_task", R"({"tasks":[{"task":"what does note.txt say","paths":["note.txt"]}]})"), 1000, 0, 40));
    mock.pushResponse(R"({"error":{"message":"slow down"}})", 429, "0");
    mock.pushResponse(withUsage(toolCall("file_read", R"({"path":"note.txt"})"), 300, 0, 10));
    mock.pushResponse(withUsage(finalAnswer("note.txt says hello"), 350, 0, 15));
    mock.pushResponse(withUsage(finalAnswer("It says hello."), 1200, 0, 20));

    const gaia::ProcessResult r = run(mock, "", " --max-helpers 1 --no-final-check");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;

    const json out = json::parse(r.stdout_output);
    EXPECT_EQ(out["result"], "It says hello.");
    EXPECT_EQ(out["llm_retries"], 1) << "the helper's retry counts toward the run";
    EXPECT_EQ(out["rate_limited"], 1);
    ASSERT_TRUE(out.contains("helpers")) << out.dump(2);
    EXPECT_EQ(out["helpers"]["runs"], 1);
    EXPECT_EQ(out["helpers"]["llm_retries"], 1);
    EXPECT_EQ(out["helpers"]["rate_limited"], 1);
}

TEST_F(GaiacppCli, ARunWithoutHelpersHasNoHelpersBlock) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    const gaia::ProcessResult r = run(mock, "");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    EXPECT_FALSE(json::parse(r.stdout_output).contains("helpers"));
}

TEST_F(GaiacppCli, AHostedModelThroughLemonadeGetsTheProvidersWindowUnlessOneIsGiven) {
    std::ofstream(dir_ / "work" / "second.txt") << "another file, so the prompt states how much there is to read";
    auto windowIn = [](const bench::MockLlmServer& mock) {
        const json body = json::parse(mock.receivedBodies().back());
        const std::string asked = body["messages"].back()["content"].get<std::string>();
        const std::string marker = "Your context window holds ";
        const size_t at = asked.find(marker);
        return at == std::string::npos ? std::string("(not stated)") : asked.substr(at + marker.size(), 7);
    };
    {
        bench::MockLlmServer mock;
        mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
        ASSERT_EQ(run(mock, "", " -m fireworks.some-model").exitCode, 0);
        EXPECT_EQ(windowIn(mock), "131072 ");
    }
    {
        bench::MockLlmServer mock;
        mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
        ASSERT_EQ(run(mock, "", " -m fireworks.some-model --ctx-size 20000").exitCode, 0);
        EXPECT_EQ(windowIn(mock), "20000 t") << "a window that was asked for is kept";
    }
    {
        bench::MockLlmServer mock;
        mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
        ASSERT_EQ(run(mock, "").exitCode, 0);
        EXPECT_EQ(windowIn(mock), "32768 t") << "a local model keeps the default";
    }
}

TEST_F(GaiacppCli, AHostedModelGetsTheWindowItsCatalogueListsCappedByTheUser) {
    std::ofstream(dir_ / "work" / "second.txt") << "another file, so the prompt states how much there is to read";
    auto windowIn = [](const bench::MockLlmServer& mock) {
        const json body = json::parse(mock.receivedBodies().back());
        const std::string asked = body["messages"].back()["content"].get<std::string>();
        const std::string marker = "Your context window holds ";
        const size_t at = asked.find(marker);
        return at == std::string::npos ? std::string("(not stated)") : asked.substr(at + marker.size(), 7);
    };
    const char* kCatalogue = R"({"data":[
        {"id":"fireworks.big","recipe":"cloud","max_context_window":200000,"context_length":4096},
        {"id":"fireworks.small","recipe":"cloud","max_context_window":32768},
        {"id":"fireworks.broken","recipe":"cloud","max_context_window":-1}]})";
    const auto windowFor = [&](const std::string& args) {
        bench::MockLlmServer mock;
        mock.setModelsList(kCatalogue);
        mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
        const gaia::ProcessResult r = run(mock, "", args);
        EXPECT_EQ(r.exitCode, 0) << r.stderr_output;
        return windowIn(mock);
    };
    EXPECT_EQ(windowFor(" -m fireworks.big"), "200000 ");
    EXPECT_EQ(windowFor(" -m fireworks.small"), "32768 t") << "a provider's 32K is not raised to 131072";
    EXPECT_EQ(windowFor(" -m fireworks.broken"), "131072 ") << "a window that is not one is none";
    EXPECT_EQ(windowFor(" -m fireworks.unlisted"), "131072 ");
    EXPECT_EQ(windowFor(" -m fireworks.big --ctx-size 20000"), "20000 t") << "a window that was asked for wins";

    fs::create_directories(dir_ / "gaia-home");
    std::ofstream(dir_ / "gaia-home" / "config.json") << R"({"max_context_tokens": 65536})";
    EXPECT_EQ(windowFor(" -m fireworks.big"), "65536 t") << "max_context_tokens caps it";
    EXPECT_EQ(windowFor(" -m fireworks.small"), "32768 t");
    EXPECT_EQ(windowFor(" -m fireworks.big --ctx-size 100000"), "100000 ") << "a chosen window is not capped";
}

TEST_F(GaiacppCli, AModelGaiaListsStartsAtItsOwnSmallestWindowUnlessOneIsGiven) {
    std::ofstream(dir_ / "work" / "second.txt") << "another file, so the run states how much there is to read";
    auto windowIn = [](const bench::MockLlmServer& mock) {
        const std::string sent = mock.receivedBodies().back();
        const std::string marker = "Your context window holds ";
        const size_t at = sent.find(marker);
        return at == std::string::npos ? std::string("(not stated)") : sent.substr(at + marker.size(), 7);
    };
    const char* kListed = R"({"data":[{"id":"Qwen4-35B-A3B-GGUF","downloaded":true},{"id":"Qwen3-8B-GGUF","downloaded":true}]})";
    {
        bench::MockLlmServer mock;
        mock.setModelsList(kListed);
        mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
        const gaia::ProcessResult r = run(mock, "", " -m Qwen4-35B-A3B-GGUF");
        ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
        EXPECT_EQ(windowIn(mock), "65536 t") << "32768 is below the window GAIA loads this model with";
    }
    {
        bench::MockLlmServer mock;
        mock.setModelsList(kListed);
        mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
        const gaia::ProcessResult r = run(mock, "", " -m Qwen3-8B-GGUF");
        ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
        EXPECT_EQ(windowIn(mock), "32768 t") << "a smaller listed window never lowers the default";
    }
    {
        bench::MockLlmServer mock;
        mock.setModelsList(kListed);
        mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
        const gaia::ProcessResult r = run(mock, "", " -m Qwen4-35B-A3B-GGUF --ctx-size 20000");
        ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
        EXPECT_EQ(windowIn(mock), "20000 t") << "a window that was asked for is kept";
    }
}

TEST_F(GaiacppCli, TheReplyLimitFollowsTheLoadedWindowUnlessOneIsGiven) {
    auto limitIn = [](const bench::MockLlmServer& mock) {
        return json::parse(mock.receivedBodies().back()).value("max_tokens", 0);
    };
    const std::string at128k =
        R"({"status":"ok","all_models_loaded":[{"model_name":"mock-model","recipe_options":{"ctx_size":131072}}]})";
    {
        bench::MockLlmServer mock;
        mock.setHealth(at128k);
        mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
        const gaia::ProcessResult r = run(mock, "");
        ASSERT_EQ(r.exitCode, 0);
        EXPECT_EQ(limitIn(mock), 32768) << "a quarter of the 128K window the model is loaded with";
        EXPECT_EQ((r.stdout_output + r.stderr_output).find("more than half"), std::string::npos)
            << "the limit fits the loaded window, so no warning: " << r.stdout_output << r.stderr_output;
    }
    {
        bench::MockLlmServer mock;
        mock.setHealth(at128k);
        mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
        ASSERT_EQ(run(mock, "", " --max-tokens 5000").exitCode, 0);
        EXPECT_EQ(limitIn(mock), 5000) << "a limit that was asked for is kept";
    }
}

// A model GAIA finds already loaded with a larger window (a Loom bundle's is fixed at 1M) keeps to the
// user's cap, on every way of starting a turn, and is not reloaded for it.
TEST_F(GaiacppCli, TheSavedCapHoldsOnAModelAlreadyLoadedWithALargerWindow) {
    fs::create_directories(dir_ / "gaia-home");
    std::ofstream(dir_ / "gaia-home" / "config.json") << R"({"max_context_tokens":32768})";
    const auto limit = [&](const std::string& args) {
        bench::MockLlmServer mock;
        mock.setHealth(R"({"status":"ok","all_models_loaded":[
            {"model_name":"mock-model","recipe":"loom","max_context_window":1048576}]})");
        mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
        const gaia::ProcessResult r = run(mock, "", args);
        EXPECT_EQ(r.exitCode, 0) << r.stderr_output;
        if (mock.receivedBodies().empty()) return -1;
        return json::parse(mock.receivedBodies().back()).value("max_tokens", 0);
    };
    EXPECT_EQ(limit(""), 8192) << "a quarter of the 32K cap";
    EXPECT_EQ(limit(" --ctx-size 65536"), 16384) << "a window asked for wins over the cap";
}

TEST_F(GaiacppCli, MaxHelpersMustBeAWholeNumber) {
    bench::MockLlmServer mock;
    const gaia::ProcessResult r = run(mock, "", " --max-helpers many");
    EXPECT_EQ(r.exitCode, 2);
    EXPECT_NE(r.stderr_output.find("--max-helpers"), std::string::npos) << r.stderr_output;
}

// A GAIA install records its own server, its key and the chosen model; with
// no flag or variable naming them, gaiacpp runs on those (#8826).
TEST_F(GaiacppCli, NoFlagsRunsOnGaiasServerKeyAndModel) {
    bench::MockLlmServer mock;
    mock.setModelsList(R"({"data":[{"id":"chosen-model","downloaded":true}]})");
    mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    const fs::path home = dir_ / "gaia-home";
    fs::create_directories(home / "lemonade");
    const int port = std::stoi(mock.baseUrl().substr(mock.baseUrl().rfind(':') + 1));
#ifdef _WIN32
    const long long pid = _getpid();
#else
    const long long pid = getpid();
#endif
    std::ofstream(home / "lemonade" / "state.json")
        << json{{"pid", pid}, {"port", port}, {"api_key", "gaia-own-key"}}.dump();
    std::ofstream(home / "config.json") << json{{"default_model", "chosen-model"}}.dump();

    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const gaia::ProcessResult r = gaia::ProcessRunner::run(
        bin + " -p hi --native-tools always --output-format json --no-memory --no-skills --no-web", 60000,
        (dir_ / "work").string(), isolated());
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    EXPECT_EQ(json::parse(r.stdout_output)["model"], "chosen-model");
    ASSERT_FALSE(mock.receivedAuthorization().empty());
    EXPECT_EQ(mock.receivedAuthorization()[0], "Bearer gaia-own-key");
    EXPECT_EQ(json::parse(mock.receivedBodies()[0])["model"], "chosen-model");
}

// After `source ~/.gaia/lemonade/env.sh` and a restart of GAIA's server, the
// exported port and key are stale: the live record wins.
TEST_F(GaiacppCli, AStaleEnvShFollowsGaiasLiveServer) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    const fs::path home = dir_ / "gaia-home";
    fs::create_directories(home / "lemonade");
    const int port = std::stoi(mock.baseUrl().substr(mock.baseUrl().rfind(':') + 1));
#ifdef _WIN32
    const long long pid = _getpid();
#else
    const long long pid = getpid();
#endif
    std::ofstream(home / "lemonade" / "state.json")
        << json{{"pid", pid}, {"port", port}, {"api_key", "live-key"}}.dump();
    auto env = isolated();
    env["LEMONADE_BASE_URL"] = "http://localhost:1/api/v1";
    env["LEMONADE_API_KEY"] = "stale-key";
    env["GAIA_LEMONADE_EMBEDDED"] = "1";

    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const gaia::ProcessResult r = gaia::ProcessRunner::run(
        bin + " -p hi -m mock-model --native-tools always --no-memory --no-skills --no-web", 60000,
        (dir_ / "work").string(), env);
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    ASSERT_FALSE(mock.receivedAuthorization().empty());
    EXPECT_EQ(mock.receivedAuthorization()[0], "Bearer live-key");
}

// GAIA's server is up and the user's own LEMONADE_API_KEY wins over GAIA's key:
// the refusal names that variable, and never says to start a daemon that is running.
TEST_F(GaiacppCli, ARefusedKeyIsNotReportedAsAServerThatIsDown) {
    httplib::Server srv;
    std::string sent;
    srv.Get("/api/v1/models", [&](const httplib::Request& req, httplib::Response& res) {
        sent = req.get_header_value("Authorization");
        res.status = 401;
        res.set_content(R"({"error":"invalid api key"})", "application/json");
    });
    const int port = srv.bind_to_any_port("127.0.0.1");
    std::thread t([&srv] { srv.listen_after_bind(); });
    EXPECT_TRUE(testsupport::waitListening(srv));

    const fs::path home = dir_ / "gaia-home";
    fs::create_directories(home / "lemonade");
#ifdef _WIN32
    const long long pid = _getpid();
#else
    const long long pid = getpid();
#endif
    std::ofstream(home / "lemonade" / "state.json")
        << json{{"pid", pid}, {"port", port}, {"api_key", "gaia-own-key"}}.dump();
    auto env = isolated();
    env["LEMONADE_API_KEY"] = "users-other-key";

    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const gaia::ProcessResult r = gaia::ProcessRunner::run(
        bin + " -p hi -m mock-model --no-memory --no-skills --no-web", 60000, (dir_ / "work").string(), env);
    srv.stop();
    t.join();

    EXPECT_EQ(r.exitCode, 1);
    EXPECT_EQ(sent, "Bearer users-other-key");
    const std::string& e = r.stderr_output;
    EXPECT_NE(e.find("HTTP 401"), std::string::npos) << e;
    EXPECT_NE(e.find("unset LEMONADE_API_KEY"), std::string::npos) << e;
    EXPECT_EQ(e.find("gaia daemon start"), std::string::npos) << e;
    EXPECT_EQ(e.find("did not answer"), std::string::npos) << e;
    EXPECT_EQ(e.find("users-other-key"), std::string::npos) << "a key is never printed";
    EXPECT_EQ(e.find("gaia-own-key"), std::string::npos) << "a key is never printed";
}

TEST_F(GaiacppCli, FlagsStillBeatGaiasSetup) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    const fs::path home = dir_ / "gaia-home";
    fs::create_directories(home);
    std::ofstream(home / "config.json") << json{{"default_model", "chosen-model"}}.dump();
    // run() passes -m mock-model --base-url <mock>.
    const gaia::ProcessResult r = run(mock, "");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    EXPECT_EQ(json::parse(r.stdout_output)["model"], "mock-model");

    // GAIA's config.json is only read when nothing else names the model and server.
    std::ofstream(home / "config.json") << "{broken";
    mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    EXPECT_EQ(run(mock, "").exitCode, 0);
}

// On the user's own server (`gaia lemonade connect`) the model stays at the window its owner loaded it.
TEST_F(GaiacppCli, TheUsersOwnServerKeepsItsLoadedWindow) {
    bench::MockLlmServer mock;  // reports mock-model loaded at ctx_size 16384
    const fs::path home = dir_ / "gaia-home";
    fs::create_directories(home);
    std::ofstream(home / "config.json")
        << json{{"lemonade_mode", "external"}, {"lemonade_base_url", mock.baseUrl()}}.dump();
    mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    const gaia::ProcessResult users = run(mock, "", " --ctx-size 65536");
    ASSERT_EQ(users.exitCode, 0) << users.stderr_output;
    EXPECT_EQ(mock.loadRequestCount(), 0) << "the user's model was reloaded at GAIA's window";

    // Saved as external, but another server: this one is GAIA's to size.
    std::ofstream(home / "config.json")
        << json{{"lemonade_mode", "external"}, {"lemonade_base_url", "http://127.0.0.1:1"}}.dump();
    mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    const gaia::ProcessResult other = run(mock, "", " --ctx-size 65536");
    ASSERT_EQ(other.exitCode, 0) << other.stderr_output;
    EXPECT_GE(mock.loadRequestCount(), 1) << "a window too small on a server GAIA sizes is reloaded";
}

// A server GAIA doesn't run may be serving another app: its loaded model keeps its window.
TEST_F(GaiacppCli, AModelLoadedOnAServerGaiaDoesNotRunIsNotReloaded) {
    bench::MockLlmServer mock;  // reports mock-model loaded at ctx_size 16384
    mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    const gaia::ProcessResult r = run(mock, "");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    EXPECT_EQ(mock.unloadRequestCount(), 0) << "another app's model was unloaded";
    EXPECT_EQ(mock.loadRequestCount(), 0) << "another app's model was reloaded at GAIA's window";
    ASSERT_EQ(mock.receivedBodies().size(), 1u);
    EXPECT_LE(json::parse(mock.receivedBodies()[0])["max_tokens"].get<int>(), 8192) << "sized to the loaded window";

    // --stdio with a named server is another app's agent, not the terminal UI's.
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const fs::path script = dir_ / "stdio.jsonl";
    std::ofstream(script) << json{{"gaia_query", "hi"}}.dump() << "\n";
    mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    const auto s = gaia::ProcessRunner::run(bin + " --stdio -m mock-model --base-url " + mock.baseUrl() +
                                                " --native-tools always --no-memory --no-skills --no-web < \"" +
                                                script.string() + "\"",
                                            60000, (dir_ / "work").string(), isolated());
    EXPECT_NE(s.stdout_output.find("\"final\""), std::string::npos) << s.stdout_output << s.stderr_output;
    EXPECT_EQ(mock.loadRequestCount() + mock.unloadRequestCount(), 0);
}

// The first turn starts before the model is reloaded, or before anything tells its window.
TEST_F(GaiacppCli, ANamedServersFirstTurnIsSizedToTheWindowItWillRunAt) {
    const auto entry = [](const std::string& options) {
        return R"({"status":"ok","all_models_loaded":[{"model_name":"mock-model","recipe_options":)" + options + "}]}";
    };
    struct Case {
        std::string health, flags;
        int loads, replyRoom;
    };
    for (const Case& c : std::vector<Case>{{entry(R"({"ctx_size":16384})"), " --ctx-size 65536", 1, 16384},
                                           {entry(R"({"ctx_size":4096})"), "", 1, 8192},
                                           {entry(R"({"ctx_size":131072})"), " --ctx-size 65536", 0, 32768},
                                           {entry("{}"), " --ctx-size 65536", 0, 16384}}) {
        bench::MockLlmServer mock;
        mock.setHealth(c.health);
        mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
        const gaia::ProcessResult r = run(mock, "", c.flags);
        ASSERT_EQ(r.exitCode, 0) << c.health << c.flags << r.stderr_output;
        EXPECT_EQ(mock.loadRequestCount(), c.loads) << c.health << c.flags;
        ASSERT_FALSE(mock.receivedBodies().empty());
        EXPECT_EQ(json::parse(mock.receivedBodies()[0])["max_tokens"].get<int>(), c.replyRoom) << c.health << c.flags;
    }
}

// `gaia init` can leave GAIA on a system Lemonade it doesn't start itself. Nobody named that
// server, so a model Lemonade loaded small still gets GAIA's window.
TEST_F(GaiacppCli, AModelLoadedSmallOnTheServerGaiaFindsItselfIsReloaded) {
    bench::MockLlmServer mock;  // reports mock-model loaded at ctx_size 16384
    mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    auto env = isolated();
    env["LEMONADE_BASE_URL"] = mock.baseUrl() + "/api/v1";  // how GAIA's own apps start --stdio
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const fs::path script = dir_ / "stdio.jsonl";
    std::ofstream(script) << json{{"gaia_query", "hi"}}.dump() << "\n";
    const auto r = gaia::ProcessRunner::run(
        bin + " --stdio -m mock-model --native-tools always --no-memory --no-skills --no-web < \"" + script.string() + "\"",
        60000, (dir_ / "work").string(), env);
    EXPECT_NE(r.stdout_output.find("\"final\""), std::string::npos) << r.stdout_output << r.stderr_output;
    EXPECT_GE(mock.loadRequestCount(), 1) << "the window was left at 16384";
}

// gaia -p reopens on the last pick; the apps' --stdio child starts on the saved default.
TEST_F(GaiacppCli, APrintRunFollowsTheLastPickAndTheStdioChildTheSavedDefault) {
    bench::MockLlmServer mock;
    mock.setModelsList(
        R"({"data":[{"id":"saved-model","downloaded":true},{"id":"picked-model","downloaded":true}]})");
    const fs::path home = dir_ / "gaia-home";
    fs::create_directories(home);
    std::ofstream(home / "config.json") << json{{"default_model", "saved-model"}, {"last_model", "picked-model"}}.dump();
    auto env = isolated();
    env["LEMONADE_BASE_URL"] = mock.baseUrl() + "/api/v1";
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";

    mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    const gaia::ProcessResult p = gaia::ProcessRunner::run(
        bin + " -p hi --native-tools always --no-memory --no-skills --no-web", 60000, (dir_ / "work").string(), env);
    ASSERT_EQ(p.exitCode, 0) << p.stderr_output;
    ASSERT_EQ(mock.receivedBodies().size(), 1u);
    EXPECT_EQ(json::parse(mock.receivedBodies()[0])["model"], "picked-model");

    const fs::path script = dir_ / "stdio.jsonl";
    std::ofstream(script) << json{{"gaia_query", "hi"}}.dump() << "\n";
    mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    const auto s = gaia::ProcessRunner::run(
        bin + " --stdio --native-tools always --no-memory --no-skills --no-web < \"" + script.string() + "\"", 60000,
        (dir_ / "work").string(), env);
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 2u) << s.stdout_output << s.stderr_output;
    EXPECT_EQ(json::parse(bodies[1])["model"], "saved-model");
}

TEST_F(GaiacppCli, OlderServerNameWorksUntilTheCurrentNameOrAFlagPicksAnotherServer) {
    bench::MockLlmServer older, current;
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const std::string cmd = bin + " -p hi -m mock-model --native-tools always --no-memory --no-skills --no-web";
    auto env = isolated();
    env["LEMONADE_BASE_URL"] = current.baseUrl() + "/api/v1";
    env["GAIA_CPP_BASE_URL"] = older.baseUrl();
    const auto attempt = [&](const std::string& flags) {
        return gaia::ProcessRunner::run(cmd + flags, 60000, (dir_ / "work").string(), env);
    };
    older.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    current.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));

    const auto legacy = attempt("");
    ASSERT_EQ(legacy.exitCode, 0) << legacy.stderr_output;
    EXPECT_NE(legacy.stderr_output.find("GAIA_CPP_BASE_URL is deprecated"), std::string::npos);
    ASSERT_EQ(older.receivedBodies().size(), 1u);
    EXPECT_TRUE(current.receivedBodies().empty());

    env["GAIA_BASE_URL"] = current.baseUrl();
    older.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    const auto modern = attempt("");
    ASSERT_EQ(modern.exitCode, 0) << modern.stderr_output;
    EXPECT_EQ(modern.stderr_output.find("GAIA_CPP_BASE_URL is deprecated"), std::string::npos);
    ASSERT_EQ(current.receivedBodies().size(), 1u);

    current.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    const auto flag = attempt(" --base-url " + older.baseUrl());
    ASSERT_EQ(flag.exitCode, 0) << flag.stderr_output;
    EXPECT_EQ(older.receivedBodies().size(), 2u);
    EXPECT_EQ(current.receivedBodies().size(), 1u);
}

// A Lemonade the user named serves a Fireworks pick itself; the run doesn't go around it to Fireworks.
TEST_F(GaiacppCli, AFireworksPickGoesThroughTheLemonadeTheUserNamed) {
    bench::MockLlmServer mock;
    mock.setModelsList(R"({"data":[{"id":"fireworks.some-model","downloaded":true}]})");
    const fs::path home = dir_ / "gaia-home";
    fs::create_directories(home);
    auto env = isolated();
    env["FIREWORKS_API_KEY"] = "";
    env["GAIA_VAULT_FILE"] = (dir_ / "no-vault.enc").string();
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const std::string cmd = bin + " -p hi --no-memory --no-skills --no-web";

    // LEMONADE_BASE_URL
    std::ofstream(home / "config.json")
        << json{{"default_model", "saved-model"}, {"last_model", "fireworks.some-model"}}.dump();
    env["LEMONADE_BASE_URL"] = mock.baseUrl() + "/api/v1";
    mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    const auto a = gaia::ProcessRunner::run(cmd, 60000, (dir_ / "work").string(), env);
    ASSERT_EQ(a.exitCode, 0) << a.stderr_output;
    ASSERT_EQ(mock.receivedBodies().size(), 1u);
    EXPECT_EQ(json::parse(mock.receivedBodies()[0])["model"], "fireworks.some-model");

    // `gaia lemonade connect`
    env["LEMONADE_BASE_URL"] = "";
    std::ofstream(home / "config.json") << json{{"default_model", "saved-model"},
                                                {"last_model", "fireworks.some-model"},
                                                {"lemonade_mode", "external"},
                                                {"lemonade_base_url", mock.baseUrl()}}
                                               .dump();
    mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    const auto b = gaia::ProcessRunner::run(cmd, 60000, (dir_ / "work").string(), env);
    ASSERT_EQ(b.exitCode, 0) << b.stderr_output;
    ASSERT_EQ(mock.receivedBodies().size(), 2u);
    EXPECT_EQ(json::parse(mock.receivedBodies()[1])["model"], "fireworks.some-model");
}

// The Fireworks key saved in GAIA goes only to Fireworks; FIREWORKS_API_KEY goes where the user points it.
TEST_F(GaiacppCli, TheSavedFireworksKeyGoesOnlyToFireworks) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    const std::map<std::string, std::string> noKey = {{"FIREWORKS_API_KEY", ""},
                                                      {"GAIA_VAULT_FILE", (dir_ / "no-vault.enc").string()}};
    // run() passes --base-url <mock>.
    const gaia::ProcessResult refused = run(mock, "", " --provider fireworks", noKey);
    EXPECT_NE(refused.exitCode, 0);
    const std::string said = refused.stdout_output + refused.stderr_output;
    EXPECT_NE(said.find("sent only to https://api.fireworks.ai/"), std::string::npos) << said;
    EXPECT_NE(said.find("FIREWORKS_API_KEY"), std::string::npos) << said;
    EXPECT_EQ(mock.requestCount(), 0) << "no request without a key the user chose";
    // The refusal names the other server without its sign-in part.
    const gaia::ProcessResult signedIn =
        run(mock, "", " --provider fireworks --base-url http://user:pw-example@127.0.0.1:1/api/v1", noKey);
    EXPECT_NE(signedIn.exitCode, 0);
    const std::string named = signedIn.stdout_output + signedIn.stderr_output;
    EXPECT_NE(named.find("sent only to https://api.fireworks.ai/"), std::string::npos) << "the key guard refused it";
    EXPECT_NE(named.find("127.0.0.1:1"), std::string::npos) << "names the other server";
    EXPECT_EQ(named.find("pw-example"), std::string::npos) << "the refusal shows the sign-in part";

    const gaia::ProcessResult own =
        run(mock, "", " --provider fireworks", {{"FIREWORKS_API_KEY", "users-own-key"}});
    ASSERT_EQ(own.exitCode, 0) << own.stderr_output;
    ASSERT_FALSE(mock.receivedAuthorization().empty());
    EXPECT_EQ(mock.receivedAuthorization().back(), "Bearer users-own-key");
}

// A gateway that checks a named header gets the key there, with no Authorization, and the key
// shows nowhere in the output, the debug log or the turn record.
TEST_F(GaiacppCli, TheEndpointKeyGoesInTheHeaderTheUserNames) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    const std::string secret = "gw-key-4f1c9a";
    const fs::path turnLog = dir_ / "turns.jsonl";
    const gaia::ProcessResult flag = run(mock, turnLog.string(),
                                         " --debug --api-key-env MY_GATEWAY_KEY --api-key-header api-key",
                                         {{"MY_GATEWAY_KEY", secret}});
    ASSERT_EQ(flag.exitCode, 0) << flag.stderr_output;
    ASSERT_EQ(mock.receivedHeader("api-key").size(), 1u);
    EXPECT_EQ(mock.receivedHeader("api-key")[0], secret);
    EXPECT_EQ(mock.receivedAuthorization()[0], "") << "the key must not also go out as a Bearer token";
    std::ifstream in(turnLog);
    const std::string record((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    EXPECT_FALSE(record.empty());
    for (const std::string& text : {flag.stdout_output, flag.stderr_output, record}) {
        EXPECT_EQ(text.find(secret), std::string::npos) << text;
    }
    // The server checks and model listing carry it too, not only chat.
    size_t nonChat = 0;
    for (const char* path : {"/api/v1/health", "/api/v1/models", "/api/v1/load"}) {
        const auto named = mock.receivedHeaderOn(path, "api-key");
        const auto auth = mock.receivedHeaderOn(path, "Authorization");
        nonChat += named.size();
        for (size_t i = 0; i < named.size(); ++i) {
            EXPECT_EQ(named[i], secret) << path;
            EXPECT_EQ(auth[i], "") << path;
        }
    }
    EXPECT_GT(nonChat, 0u) << "no request besides chat reached the server";

    // The settings file names the header the same way; the key still comes from the environment.
    const fs::path settings = dir_ / "settings.json";
    std::ofstream(settings) << json{{"apiKeyEnv", "MY_GATEWAY_KEY"},
                                    {"apiKeyHeader", "Ocp-Apim-Subscription-Key"}}.dump();
    const gaia::ProcessResult file =
        run(mock, "", " --config \"" + settings.string() + "\"", {{"MY_GATEWAY_KEY", secret}});
    ASSERT_EQ(file.exitCode, 0) << file.stderr_output;
    ASSERT_EQ(mock.receivedHeader("Ocp-Apim-Subscription-Key").size(), 2u);
    EXPECT_EQ(mock.receivedHeader("Ocp-Apim-Subscription-Key")[1], secret);
    EXPECT_EQ(mock.receivedAuthorization()[1], "");
}

// A key in a named header replaces the address's sign-in part, as a Bearer key does: one credential.
TEST_F(GaiacppCli, ANamedHeaderKeyIsSentWithoutTheAddressSignInPart) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    const std::string signedIn = "http://user:pw-example@127.0.0.1:" + std::to_string(mock.port()) + "/api/v1";
    const gaia::ProcessResult r = run(mock, "", " --base-url " + signedIn + " --api-key-env MY_GATEWAY_KEY --api-key-header api-key",
                                      {{"MY_GATEWAY_KEY", "gw-key"}});
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    EXPECT_EQ(mock.receivedHeader("api-key").at(0), "gw-key");
    EXPECT_EQ(mock.receivedAuthorization().at(0), "") << "Basic sign-in sent beside the key";
    for (const auto& auth : mock.receivedHeaderOn("/api/v1/health", "Authorization")) EXPECT_EQ(auth, "");

    // --api-key-header "" puts a settings-file header back to Authorization: Bearer.
    const fs::path settings = dir_ / "settings.json";
    std::ofstream(settings) << json{{"apiKeyEnv", "MY_GATEWAY_KEY"}, {"apiKeyHeader", "api-key"}}.dump();
    const gaia::ProcessResult reset = run(mock, "", " --config \"" + settings.string() + "\" --api-key-header \"\"",
                                          {{"MY_GATEWAY_KEY", "gw-key"}});
    ASSERT_EQ(reset.exitCode, 0) << reset.stderr_output;
    EXPECT_EQ(mock.receivedAuthorization().at(1), "Bearer gw-key");
    EXPECT_EQ(mock.receivedHeader("api-key").at(1), "");

    // The --json-schema repair request is a model call too: same header, no Authorization.
    bench::MockLlmServer repaired;
    repaired.pushResponse(withUsage(finalAnswer("The TODOs are: fix the parser."), 50, 0, 5));
    repaired.pushResponse(withUsage(finalAnswer(R"({"todos": ["fix the parser"]})"), 30, 0, 7));
    const fs::path schema = dir_ / "todos.schema.json";
    std::ofstream(schema) << kTodoSchema.dump();
    const gaia::ProcessResult fixed =
        run(repaired, "", " --api-key-env MY_GATEWAY_KEY --api-key-header api-key --json-schema \"" + schema.string() + "\"",
            {{"MY_GATEWAY_KEY", "gw-key"}});
    ASSERT_EQ(fixed.exitCode, 0) << fixed.stderr_output;
    ASSERT_EQ(repaired.receivedHeader("api-key").size(), 2u);
    EXPECT_EQ(repaired.receivedHeader("api-key").at(1), "gw-key") << "the repair request left the key header out";
    EXPECT_EQ(repaired.receivedAuthorization().at(1), "") << "the repair request sent the key as a bearer token";
}

TEST_F(GaiacppCli, AnApiKeyHeaderThatIsNotAHeaderNameIsRefused) {
    bench::MockLlmServer mock;
    const gaia::ProcessResult flag = run(mock, "", " --api-key-header \"api key\"");
    EXPECT_NE(flag.exitCode, 0);
    EXPECT_NE(flag.stderr_output.find("--api-key-header"), std::string::npos) << flag.stderr_output;

    const fs::path settings = dir_ / "settings.json";
    std::ofstream(settings) << json{{"apiKeyHeader", "x: y"}}.dump();
    const gaia::ProcessResult file = run(mock, "", " --config \"" + settings.string() + "\"");
    EXPECT_NE(file.exitCode, 0);
    const std::string said = file.stdout_output + file.stderr_output;
    EXPECT_NE(said.find("apiKeyHeader"), std::string::npos) << said;
    EXPECT_EQ(mock.requestCount(), 0);
}

TEST_F(GaiacppCli, MissingModelIsNotDownloadedWithoutAYes) {
    bench::MockLlmServer mock;
    mock.setModelsList(R"({"data":[{"id":"mock-model","downloaded":false,"size":6.2}]})");
    const gaia::ProcessResult r = run(mock, "");
    EXPECT_EQ(r.exitCode, 1) << r.stderr_output;
    EXPECT_NE(r.stderr_output.find("mock-model is not downloaded (6.2 GB)"), std::string::npos) << r.stderr_output;
    EXPECT_NE(r.stderr_output.find("--yes"), std::string::npos) << r.stderr_output;
    EXPECT_EQ(mock.loadRequestCount(), 0) << "a load would download it";
    EXPECT_EQ(mock.requestCount(), 0);
}

}  // namespace

// The terminal modes dropped everything before the last 40 messages, whatever the model's window.
TEST_F(GaiacppCli, AStdioSessionKeepsItsFirstTurnPastFortyMessages) {
    bench::MockLlmServer mock;
    const int turns = 24;  // 48 messages
    const fs::path script = dir_ / "turns.jsonl";
    {
        std::ofstream in(script);
        for (int i = 1; i <= turns; ++i) {
            in << json{{"gaia_query", "question-" + std::to_string(100 + i)}}.dump() << "\n";
            mock.pushResponse(withUsage(finalAnswer("reply"), 100 * i, 0, 5));
        }
    }
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const std::string cmd = bin + " --stdio -m mock-model --base-url " + mock.baseUrl() +
                            " --native-tools always --no-memory --no-skills --no-web < \"" + script.string() + "\"";
    const auto r = gaia::ProcessRunner::run(cmd, 120000, (dir_ / "work").string(), isolated());
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), static_cast<size_t>(turns)) << r.stdout_output << r.stderr_output;
    EXPECT_NE(bodies.back().find("question-101"), std::string::npos)
        << "the first turn was dropped from a conversation of about 2.4K tokens";
    EXPECT_EQ(r.stdout_output.find("no longer sent to the model"), std::string::npos) << "nothing was dropped";
}

// The run usually ends while old scratch folders are still being cleared.
TEST_F(GaiacppCli, ARunThatEndsDuringTheScratchCleanUpExitsCleanly) {
    const fs::path temp = dir_ / "temp";
    for (int i = 0; i < 400; ++i) {
        const fs::path stale = temp / ("gaia-scratch-stale" + std::to_string(i));
        fs::create_directories(stale);
        std::ofstream(stale / "tool-result.txt") << "x";
        for (const fs::path& p : {stale / "tool-result.txt", stale}) testsupport::setAge(p, 48);
    }
    const fs::path fresh = temp / "gaia-scratch-fresh";
    fs::create_directories(fresh);
    const std::map<std::string, std::string> env = {
        {"TEMP", temp.string()}, {"TMP", temp.string()}, {"TMPDIR", temp.string()}};
    for (int i = 0; i < 3; ++i) {
        bench::MockLlmServer mock;
        mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
        const gaia::ProcessResult r = run(mock, "", "", env);
        ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
        EXPECT_EQ(json::parse(r.stdout_output)["result"], "ok");
        EXPECT_EQ(r.stderr_output.find("scratch folder"), std::string::npos) << r.stderr_output;
    }
    EXPECT_TRUE(fs::exists(fresh));
}

TEST_F(GaiacppCli, PrintModeAcceptsDashPrefixedPromptsAndEndOfOptions) {
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    auto runRaw = [&](const std::string& args) {
        return gaia::ProcessRunner::run(bin + " " + args, 60000, (dir_ / "work").string(), isolated());
    };
    auto lastUserPrompt = [](const bench::MockLlmServer& mock) {
        const json body = json::parse(mock.receivedBodies().back());
        std::string last;
        for (const auto& m : body["messages"]) {
            if (m["role"] == "user" && m["content"].is_string()) last = m["content"].get<std::string>();
        }
        return last;
    };

    const std::vector<std::pair<std::string, std::string>> cases = {
        {"-p \"-5 + 12 = ?\"", "-5 + 12 = ?"},
        {"-p \"- item one\"", "- item one"},
        {"-p \"---\"", "---"},
        {"-p \"-v vs -V\"", "-v vs -V"},
        {"-p -- \"-5 + 12 = ?\"", "-5 + 12 = ?"},
        {"-p -- \"--help\"", "--help"},
        {"-p -- \"--model\"", "--model"},
    };
    for (const auto& [promptArgs, expected] : cases) {
        bench::MockLlmServer mock;
        mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
        const std::string base = "-m mock-model --base-url " + mock.baseUrl() +
                                 " --native-tools always --output-format json --no-memory --no-skills --no-web ";
        const gaia::ProcessResult r = runRaw(base + promptArgs);
        ASSERT_EQ(r.exitCode, 0) << promptArgs << ": " << r.stderr_output;
        ASSERT_EQ(mock.requestCount(), 1) << promptArgs;
        EXPECT_NE(lastUserPrompt(mock).find(expected), std::string::npos) << promptArgs << " -> " << lastUserPrompt(mock);
    }

    // Leading flags after `-p` with `--` before a flag-shaped prompt also work.
    {
        bench::MockLlmServer mock;
        mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
        const std::string args = "-p -m mock-model --base-url " + mock.baseUrl() +
                                 " --native-tools always --output-format json --no-memory --no-skills --no-web -- \"--version\"";
        const gaia::ProcessResult r = runRaw(args);
        ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
        ASSERT_EQ(mock.requestCount(), 1);
        EXPECT_NE(lastUserPrompt(mock).find("--version"), std::string::npos) << lastUserPrompt(mock);
    }

    // Unknown option-shaped tokens without `--`, and extra positionals after `--`, remain usage errors.
    {
        bench::MockLlmServer mock;
        const std::string base = "-m mock-model --base-url " + mock.baseUrl() + " --no-memory --no-skills --no-web ";
        const gaia::ProcessResult badFlag = runRaw("-p --bogus-flag " + base);
        EXPECT_EQ(badFlag.exitCode, 2) << badFlag.stderr_output;
        EXPECT_NE(badFlag.stderr_output.find("--bogus-flag"), std::string::npos) << badFlag.stderr_output;

        // `--name=value` is option-shaped too: a mistyped flag is refused, not sent to the model.
        const gaia::ProcessResult eqFlag = runRaw("-p --output-format=json " + base);
        EXPECT_EQ(eqFlag.exitCode, 2) << eqFlag.stderr_output;
        EXPECT_NE(eqFlag.stderr_output.find("--output-format=json"), std::string::npos) << eqFlag.stderr_output;

        const gaia::ProcessResult extra = runRaw(base + "-p -- \"first\" \"second\"");
        EXPECT_EQ(extra.exitCode, 2) << extra.stderr_output;
        EXPECT_NE(extra.stderr_output.find("second"), std::string::npos) << extra.stderr_output;
        EXPECT_EQ(mock.requestCount(), 0);
    }
}

TEST_F(GaiacppCli, PrintModeRejectsBothInlinePromptAndPromptFile) {
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const fs::path pfile = dir_ / "prompt.txt";
    std::ofstream(pfile) << "prompt from file";

    auto runRaw = [&](const std::string& args) {
        return gaia::ProcessRunner::run(bin + " " + args, 60000, (dir_ / "work").string(), isolated());
    };

    bench::MockLlmServer mock;
    const std::string common = "-m mock-model --base-url " + mock.baseUrl() +
                               " --native-tools always --output-format json --no-memory --no-skills --no-web";

    const gaia::ProcessResult both1 = runRaw("-p \"inline\" --prompt-file \"" + pfile.string() + "\" " + common);
    EXPECT_EQ(both1.exitCode, 2) << both1.stderr_output;
    EXPECT_NE(both1.stderr_output.find("--prompt-file"), std::string::npos) << both1.stderr_output;

    const gaia::ProcessResult both2 = runRaw("--prompt-file \"" + pfile.string() + "\" -p \"inline\" " + common);
    EXPECT_EQ(both2.exitCode, 2) << both2.stderr_output;
    EXPECT_NE(both2.stderr_output.find("--prompt-file"), std::string::npos) << both2.stderr_output;

    const gaia::ProcessResult both3 = runRaw("--prompt-file \"" + pfile.string() + "\" " + common + " -p -- \"inline\"");
    EXPECT_EQ(both3.exitCode, 2) << both3.stderr_output;
    EXPECT_EQ(mock.requestCount(), 0);

    // Bare `-p` combined with `--prompt-file` has no inline prompt and reads the file.
    mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    const gaia::ProcessResult ok = runRaw("-p --prompt-file \"" + pfile.string() + "\" " + common);
    ASSERT_EQ(ok.exitCode, 0) << ok.stderr_output;
    ASSERT_EQ(mock.requestCount(), 1);
    EXPECT_NE(mock.receivedBodies().back().find("prompt from file"), std::string::npos);
}

TEST_F(GaiacppCli, SkillsAndModelsHelpExitZeroWithUsage) {
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    auto runRaw = [&](const std::string& args) {
        return gaia::ProcessRunner::run(bin + " " + args, 30000, (dir_ / "work").string(), isolated());
    };

    const auto help = runRaw("serve --help");
    ASSERT_EQ(help.exitCode, 0) << help.stderr_output;
    EXPECT_NE(help.stdout_output.find("--mcp denies gated tools without it"), std::string::npos);
    EXPECT_NE(help.stdout_output.find("serve runs them either way"), std::string::npos);
    for (const char* cmd : {"skills --help", "skills -h", "skills list --help", "skills install --help",
                            "skills remove --help"}) {
        const gaia::ProcessResult r = runRaw(cmd);
        EXPECT_EQ(r.exitCode, 0) << cmd << ": " << r.stderr_output;
        EXPECT_NE(r.stdout_output.find("gaiacpp skills"), std::string::npos) << cmd << ": " << r.stdout_output;
        EXPECT_TRUE(r.stderr_output.empty()) << cmd << ": " << r.stderr_output;
    }
    for (const char* cmd : {"models --help", "models -h", "models list --help", "models pull --help"}) {
        const gaia::ProcessResult r = runRaw(cmd);
        EXPECT_EQ(r.exitCode, 0) << cmd << ": " << r.stderr_output;
        EXPECT_NE(r.stdout_output.find("gaiacpp models"), std::string::npos) << cmd << ": " << r.stdout_output;
        EXPECT_TRUE(r.stderr_output.empty()) << cmd << ": " << r.stderr_output;
    }
}

// No terminal here, so without --yes nobody can be asked and nothing is downloaded.
TEST_F(GaiacppCli, ModelsPullAsksFirstUnlessYesAndShowsProgress) {
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    bench::MockLlmServer mock;
    mock.setModelsList(R"({"data":[{"id":"Missing-GGUF","downloaded":false,"size":1.0}]})");
    mock.setPullStream(
        "event: progress\ndata: {\"file\":\"m.gguf\",\"file_index\":1,\"total_files\":1,"
        "\"bytes_downloaded\":500000000,\"bytes_total\":1000000000,\"percent\":50}\n\n"
        "event: progress\ndata: {\"file\":\"m.gguf\",\"file_index\":1,\"total_files\":1,"
        "\"bytes_downloaded\":1000000000,\"bytes_total\":1000000000,\"percent\":100}\n\n"
        "event: complete\ndata: {\"percent\":100}\n\n");
    auto pull = [&](const std::string& extra) {
        return gaia::ProcessRunner::run(bin + " models pull Missing-GGUF --base-url " + mock.baseUrl() + extra,
                                        30000, (dir_ / "work").string(), isolated());
    };

    const gaia::ProcessResult asked = pull("");
    EXPECT_EQ(asked.exitCode, 1) << asked.stderr_output;
    EXPECT_NE(asked.stderr_output.find("Missing-GGUF is not downloaded (1.0 GB)"), std::string::npos)
        << asked.stderr_output;
    EXPECT_NE(asked.stderr_output.find("--yes"), std::string::npos) << asked.stderr_output;
    EXPECT_TRUE(mock.receivedPullBodies().empty());

    const gaia::ProcessResult yes = pull(" --yes");
    ASSERT_EQ(yes.exitCode, 0) << yes.stderr_output;
    EXPECT_NE(yes.stdout_output.find("Downloaded Missing-GGUF"), std::string::npos) << yes.stdout_output;
    EXPECT_NE(yes.stderr_output.find("Missing-GGUF: 50% (0.5 / 1.0 GB)"), std::string::npos) << yes.stderr_output;
    EXPECT_NE(yes.stderr_output.find("Missing-GGUF: 100% (1.0 / 1.0 GB)"), std::string::npos) << yes.stderr_output;
    EXPECT_EQ(yes.stderr_output.find("[y/N]"), std::string::npos) << yes.stderr_output;
    ASSERT_EQ(mock.receivedPullBodies().size(), 1u);
    EXPECT_EQ(json::parse(mock.receivedPullBodies()[0]), json({{"model_name", "Missing-GGUF"}, {"stream", true}}));
}

TEST_F(GaiacppCli, EffortIsSentOnEveryRequestOnlyWhenOneIsGiven) {
    // Each run reads one file then answers, so two requests carry the setting.
    const auto effortsSent = [this](const std::string& args, const std::map<std::string, std::string>& env) {
        bench::MockLlmServer mock;
        pushReads(mock, dir_ / "work", 1);
        const gaia::ProcessResult r = run(mock, "", args + " --no-final-check", env);
        EXPECT_EQ(r.exitCode, 0) << args << ": " << r.stderr_output;
        std::vector<std::string> sent;
        for (const auto& body : mock.receivedBodies()) {
            const json j = json::parse(body);
            sent.push_back(j.contains("reasoning_effort") ? j["reasoning_effort"].get<std::string>() : "(none)");
        }
        return sent;
    };
    using Sent = std::vector<std::string>;
    EXPECT_EQ(effortsSent("", {}), (Sent{"(none)", "(none)"})) << "unset sends nothing, as before";
    EXPECT_EQ(effortsSent(" --effort high", {}), (Sent{"high", "high"}));
    EXPECT_EQ(effortsSent(" --reasoning-effort low", {}), (Sent{"low", "low"}));
    EXPECT_EQ(effortsSent("", {{"GAIA_REASONING_EFFORT", "medium"}}), (Sent{"medium", "medium"}));
    EXPECT_EQ(effortsSent("", {{"GAIA_REASONING_EFFORT", " high\n"}}), (Sent{"high", "high"}))
        << "a stray space or newline from a shell script is not a different level";
    EXPECT_EQ(effortsSent(" --effort low", {{"GAIA_REASONING_EFFORT", "high"}}), (Sent{"low", "low"}))
        << "the flag beats the variable";

    const fs::path file = dir_ / "effort.json";
    std::ofstream(file) << json{{"reasoningEffort", "xhigh"}}.dump();
    EXPECT_EQ(effortsSent(" --config \"" + file.string() + "\"", {}), (Sent{"xhigh", "xhigh"}));
    EXPECT_EQ(effortsSent(" --config \"" + file.string() + "\"", {{"GAIA_REASONING_EFFORT", "low"}}),
              (Sent{"low", "low"}))
        << "the variable beats the settings file";
}

TEST_F(GaiacppCli, ABadEffortIsRefusedBeforeAnyRequest) {
    bench::MockLlmServer mock;
    for (const auto& [args, env] : std::vector<std::pair<std::string, std::map<std::string, std::string>>>{
             {" --effort HIGH", {}}, {" --effort \"very high\"", {}}, {"", {{"GAIA_REASONING_EFFORT", "Hi!"}}}}) {
        const gaia::ProcessResult r = run(mock, "", args, env);
        EXPECT_EQ(r.exitCode, 2) << args << ": " << r.stderr_output;
        EXPECT_NE(r.stderr_output.find("such as low or high"), std::string::npos) << r.stderr_output;
    }
    const gaia::ProcessResult missing = run(mock, "", " --effort");
    EXPECT_EQ(missing.exitCode, 2) << missing.stderr_output;

    const fs::path file = dir_ / "bad-effort.json";
    std::ofstream(file) << json{{"reasoningEffort", 3}}.dump();
    const gaia::ProcessResult typed = run(mock, "", " --config \"" + file.string() + "\"");
    EXPECT_EQ(typed.exitCode, 1) << typed.stderr_output;
    EXPECT_NE(typed.stderr_output.find("\"reasoningEffort\" must be a string"), std::string::npos)
        << typed.stderr_output;
    EXPECT_EQ(mock.requestCount(), 0);
}

// A model's chat template decides which levels it takes, so the refusal only comes back with the
// first request. The body is a real one, from Lemonade's llama-server.
TEST_F(GaiacppCli, AnEffortTheModelRefusesEndsTheRunNamingTheLevelsItTakes) {
    bench::MockLlmServer mock;
    mock.pushResponse(
        R"({"error":{"code":400,"details":{"backend":"llama-server","response":{"error":{"code":400,)"
        R"("message":"reasoning_effort \"medium\" is not supported by the chat template, supported levels: low, high, xhigh",)"
        R"("type":"invalid_request_error"}}},"message":"reasoning_effort \"medium\" is not supported by the chat template, )"
        R"(supported levels: low, high, xhigh","status_code":400,"type":"invalid_request_error"}})",
        400);
    const gaia::ProcessResult r = run(mock, "", " --effort medium");
    EXPECT_EQ(r.exitCode, 1) << r.stderr_output;
    const std::string said = r.stdout_output + r.stderr_output;
    EXPECT_NE(said.find("does not take reasoning effort \\\"medium\\\""), std::string::npos) << said;
    EXPECT_NE(said.find("It takes: low, high, xhigh."), std::string::npos) << said;
    EXPECT_NE(said.find("--effort or GAIA_REASONING_EFFORT"), std::string::npos) << said;
    EXPECT_EQ(mock.requestCount(), 1) << "a refused setting is not retried";
}

// GAIA_MEMORY_DISABLED=1 is --no-memory for every way gaiacpp starts: the store is never opened.
TEST_F(GaiacppCli, MemoryDisabledInTheEnvironmentKeepsTheMemoryStoreClosedInEveryMode) {
    httplib::Server blocker;  // `serve` builds its agent, then can't bind, so it ends on its own
    blocker.set_socket_options([](socket_t sock) {
#ifdef _WIN32
        int yes = 1;
        setsockopt(sock, SOL_SOCKET, SO_EXCLUSIVEADDRUSE, reinterpret_cast<const char*>(&yes), sizeof(yes));
#else
        (void)sock;
#endif
    });
    const int taken = blocker.bind_to_any_port("127.0.0.1");
    ASSERT_GT(taken, 0);
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const fs::path db = dir_ / "gaia-home" / "memory.db";

    const auto script = [&](const std::string& name, const std::string& text) {
        std::ofstream(dir_ / name) << text;
        return " < \"" + (dir_ / name).string() + "\"";
    };
    const std::string dump = json{{"gaia_query", std::string("\0gaia:memory_dump\0", 18)}}.dump() + "\n";
    const std::string acp =
        json{{"jsonrpc", "2.0"}, {"id", 1}, {"method", "initialize"}, {"params", {{"protocolVersion", 1}}}}.dump() + "\n" +
        json{{"jsonrpc", "2.0"}, {"id", 2}, {"method", "session/new"},
             {"params", {{"cwd", fs::absolute(dir_ / "work").u8string()}, {"mcpServers", json::array()}}}}.dump() + "\n";
    const std::vector<std::pair<std::string, std::string>> modes = {
        {"-p hi", ""},
        {"", script("repl.txt", "/exit\n")},
        {"serve --host 127.0.0.1 --port " + std::to_string(taken) + " --server-key-env SERVE_KEY", ""},
        {"--mcp", script("mcp.jsonl", json{{"jsonrpc", "2.0"}, {"id", 1}, {"method", "tools/list"}}.dump() + "\n")},
        {"--stdio", script("stdio.jsonl", dump)},
        {"acp", script("acp.jsonl", acp)},
    };
    for (const auto& [mode, input] : modes) {
        // Only "1" turns memory off, as the Python agent reads it.
        for (const std::string value : {"1", "0"}) {
            fs::remove(db);
            bench::MockLlmServer mock;
            mock.setModelsList(R"({"data":[{"id":"mock-model","downloaded":true}]})");
            mock.pushResponses(withUsage(finalAnswer("ok"), 50, 0, 5), 3);
            auto env = isolated();
            env["GAIA_MEMORY_DB"] = db.string();  // a developer's own setting would move the store
            env["GAIA_MEMORY_DISABLED"] = value;
            env["SERVE_KEY"] = "test-key";
            const auto r = gaia::ProcessRunner::run(
                bin + " " + mode + " -m mock-model --base-url " + mock.baseUrl() +
                    " --native-tools always --no-skills --no-web --no-documents" + input,
                60000, (dir_ / "work").string(), env);
            EXPECT_EQ(fs::exists(db), value == "0") << "mode '" << mode << "', GAIA_MEMORY_DISABLED=" << value << "\n"
                                                    << r.stdout_output << r.stderr_output;
            if (mode == "--stdio" && value == "1") {
                EXPECT_NE(r.stdout_output.find("GAIA_MEMORY_DISABLED"), std::string::npos)
                    << "the memory screen names what turned it off: " << r.stdout_output;
            }
            if (mode == "-p hi") {
                ASSERT_FALSE(mock.receivedBodies().empty()) << r.stderr_output;
                EXPECT_EQ(mock.receivedBodies()[0].find("\"remember\"") != std::string::npos, value == "0");
            }
        }
    }
}

// The size picked in Settings and GAIA_CTX_SIZE, in the Python agent's order of precedence.
TEST_F(GaiacppCli, ALocalModelRunsAtTheContextSizeTheUserChoseInGaia) {
    std::ofstream(dir_ / "work" / "second.txt") << "another file, so the prompt states how much there is to read";
    fs::create_directories(dir_ / "gaia-home");
    const auto configure = [&](const json& cfg) { std::ofstream(dir_ / "gaia-home" / "config.json") << cfg.dump(); };
    const auto attempt = [&](const std::string& args, const std::map<std::string, std::string>& env) {
        bench::MockLlmServer mock;
        mock.setModelsList(R"({"data":[
            {"id":"mock-model","recipe":"llamacpp","downloaded":true},
            {"id":"other-model","recipe":"llamacpp","downloaded":true},
            {"id":"Qwen4-35B-A3B-GGUF","recipe":"llamacpp","downloaded":true},
            {"id":"Qwen3-8B-GGUF","recipe":"llamacpp","downloaded":true},
            {"id":"short-model","recipe":"llamacpp","downloaded":true,"max_context_window":40960},
            {"id":"venice.fast","recipe":"cloud","cloud_provider":"venice","max_context_window":200000},
            {"id":"fireworks.big","recipe":"cloud","max_context_window":200000}]})");
        mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
        const gaia::ProcessResult r = run(mock, "", args, env);
        const auto bodies = mock.receivedBodies();
        if (r.exitCode != 0 || bodies.empty()) return "failed: " + r.stdout_output + r.stderr_output;
        const std::string marker = "Your context window holds ";
        const size_t at = bodies.back().find(marker);
        return at == std::string::npos ? std::string("(not stated)")
                                       : std::to_string(std::atoi(bodies.back().c_str() + at + marker.size()));
    };
    const std::map<std::string, std::string> none, pinned = {{"GAIA_CTX_SIZE", "50000"}};

    configure({{"context_sizes", {{"user.Mock-Model", 98304}, {"short-model", 98304}, {"Qwen4-35B-A3B-GGUF", 16384}}},
               {"max_context_tokens", 65536}});
    EXPECT_EQ(attempt("", none), "98304") << "a size chosen for one model wins over max_context_tokens";
    EXPECT_EQ(attempt(" -m other-model", none), "32768") << "the size is that model's alone";
    EXPECT_EQ(attempt(" -m short-model", none), "40960") << "never past what the model was trained for";
    EXPECT_EQ(attempt("", pinned), "50000") << "GAIA_CTX_SIZE wins over the saved size";
    EXPECT_EQ(attempt(" -m Qwen4-35B-A3B-GGUF", pinned), "50000") << "and rescues a saved size that can't be used";
    EXPECT_EQ(attempt("", {{"GAIA_CTX_SIZE", "50000"}, {"GAIA_CONTEXT_SIZE", "20000"}}), "20000");
    EXPECT_EQ(attempt("", {{"GAIA_CPP_CTX_SIZE", "44000"}, {"GAIA_CTX_SIZE", "50000"}}), "44000");
    EXPECT_EQ(attempt("", {{"GAIA_CONTEXT_SIZE", "47000"}, {"GAIA_CPP_CTX_SIZE", "bad"}}), "47000");
    EXPECT_EQ(attempt(" --ctx-size 24000", {{"GAIA_CPP_CTX_SIZE", "44000"}}), "24000");
    EXPECT_EQ(attempt(" --ctx-size 24000", {{"GAIA_CPP_CTX_SIZE", "bad"}}), "24000");
    EXPECT_EQ(attempt(" --ctx-size 24000", pinned), "24000") << "a flag wins over both";
    EXPECT_EQ(attempt(" -m fireworks.big", pinned), "65536") << "a hosted model keeps its provider's window, capped";
    EXPECT_EQ(attempt(" -m venice.fast", pinned), attempt(" -m venice.fast", none))
        << "nor does it size one only the catalogue says is hosted";

    const std::string low = attempt(" -m Qwen4-35B-A3B-GGUF", none);
    EXPECT_NE(low.find("below its 65536-token minimum"), std::string::npos) << low;
    EXPECT_NE(low.find("Settings > Models"), std::string::npos) << low;
    for (const char* bad : {"64k", "0", "-5"}) {
        const std::string said = attempt("", {{"GAIA_CTX_SIZE", bad}});
        EXPECT_NE(said.find("GAIA_CTX_SIZE must be a positive whole number of tokens"), std::string::npos) << said;
    }
    configure({{"context_sizes", {{"mock-model", "big"}}}});
    const std::string typed = attempt("", none);
    EXPECT_NE(typed.find("context_sizes"), std::string::npos) << typed;
    configure({{"max_context_tokens", 8192}});
    EXPECT_EQ(attempt("", none), "32768") << "the cap never takes a local model below its floor";
    EXPECT_EQ(attempt(" -m Qwen3-8B-GGUF", none), "16384") << "a listed model's floor is its own";
}

TEST_F(GaiacppCli, AModelPickedInTheReplStartsAtItsOwnContextSize) {
    std::ofstream(dir_ / "work" / "second.txt") << "another file, so the prompt states how much there is to read";
    fs::create_directories(dir_ / "gaia-home");
    std::ofstream(dir_ / "gaia-home" / "config.json")
        << json{{"context_sizes", {{"mock-model", 98304}, {"other-model", 49152}, {"tiny-model", 1024}}},
                {"cloud_reasoning_effort", "medium"}}.dump();
    std::ofstream(dir_ / "repl.txt") << "one\n/model other-model\ntwo\n/model tiny-model\nthree\n"
                                        "/model fireworks.big\nfour\n/exit\n";
    bench::MockLlmServer mock;
    mock.setModelsList(R"({"data":[{"id":"mock-model","downloaded":true},{"id":"other-model","downloaded":true},
        {"id":"fireworks.big","recipe":"cloud","max_context_window":200000}]})");
    mock.pushResponses(withUsage(finalAnswer("ok"), 50, 0, 5), 8);
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const auto r = gaia::ProcessRunner::run(
        bin + " -m mock-model --base-url " + mock.baseUrl() + " --native-tools always --no-memory --no-skills --no-web < \"" +
            (dir_ / "repl.txt").string() + "\"",
        60000, (dir_ / "work").string(), isolated());
    std::vector<std::string> seen;
    for (const auto& sent : mock.receivedBodies()) {
        const std::string marker = "Your context window holds ";
        const size_t at = sent.rfind(marker);
        if (at == std::string::npos) continue;
        const json body = json::parse(sent);
        const std::string row = body["model"].get<std::string>() + " " +
                                std::to_string(std::atoi(sent.c_str() + at + marker.size())) + " " +
                                body.value("reasoning_effort", "-");
        if (seen.empty() || seen.back() != row) seen.push_back(row);
    }
    EXPECT_EQ(seen, (std::vector<std::string>{"mock-model 98304 -", "other-model 49152 -", "fireworks.big 200000 medium"}))
        << r.stdout_output << r.stderr_output;
    EXPECT_NE(r.stdout_output.find("below its 32768-token minimum"), std::string::npos)
        << "a size that can't be used refuses the switch: " << r.stdout_output;
}

TEST_F(GaiacppCli, AHostedModelIsSentTheCloudReasoningEffortSetInGaia) {
    fs::create_directories(dir_ / "gaia-home");
    const auto configure = [&](const json& cfg) { std::ofstream(dir_ / "gaia-home" / "config.json") << cfg.dump(); };
    const auto effort = [&](const std::string& args, const std::map<std::string, std::string>& env = {}) {
        bench::MockLlmServer mock;
        mock.setModelsList(R"({"data":[{"id":"mock-model","downloaded":true},
            {"id":"venice.fast","recipe":"cloud","cloud_provider":"venice"}]})");
        mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
        const gaia::ProcessResult r = run(mock, "", args, env);
        if (r.exitCode != 0) return "failed: " + r.stdout_output + r.stderr_output;
        return json::parse(mock.receivedBodies().at(0)).value("reasoning_effort", "-");
    };
    configure({{"cloud_reasoning_effort", " Medium "}});
    EXPECT_EQ(effort(" -m fireworks.some-model"), "medium");
    EXPECT_EQ(effort(" -m venice.fast"), "medium") << "hosted, as only the catalogue says";
    EXPECT_EQ(effort(""), "-") << "a local model never gets it";
    EXPECT_EQ(effort(" -m fireworks.some-model --effort low"), "low");
    EXPECT_EQ(effort(" -m fireworks.some-model", {{"GAIA_REASONING_EFFORT", "high"}}), "high");

    std::ofstream(dir_ / "gaia-home" / "gateway.json") << R"({"no_reasoning_models": ["fireworks.plain"]})";
    EXPECT_EQ(effort(" -m fireworks.plain"), "-") << "GAIA's probe saw that it doesn't reason";

    configure({{"cloud_reasoning_effort", "off"}});
    EXPECT_EQ(effort(" -m fireworks.some-model"), "-");
    for (const json& bad : {json("xhigh"), json(3)}) {
        configure({{"cloud_reasoning_effort", bad}});
        const std::string said = effort(" -m fireworks.some-model");
        EXPECT_NE(said.find("off, low, medium, high"), std::string::npos) << said;
        EXPECT_NE(said.find("gaia config set cloud_reasoning_effort off"), std::string::npos) << said;
    }
}

// A level the user set for every hosted model must not stop the ones that don't take it.
TEST_F(GaiacppCli, AHostedModelThatRefusesTheSavedEffortRunsWithoutIt) {
    fs::create_directories(dir_ / "gaia-home");
    std::ofstream(dir_ / "gaia-home" / "config.json") << json{{"cloud_reasoning_effort", "high"}}.dump();
    bench::MockLlmServer mock;
    mock.pushResponse(R"({"error":{"message":"reasoning_effort high is not supported"}})", 400);
    mock.pushResponse(withUsage(toolCall("file_read", R"({"path":"note.txt"})"), 100, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("it says hello"), 100, 0, 5));
    const gaia::ProcessResult r = run(mock, "", " -m fireworks.some-model --no-final-check");
    ASSERT_EQ(r.exitCode, 0) << r.stdout_output << r.stderr_output;
    std::vector<std::string> sent;
    for (const auto& b : mock.receivedBodies()) sent.push_back(json::parse(b).value("reasoning_effort", "-"));
    EXPECT_EQ(sent, (std::vector<std::string>{"high", "-", "-"})) << "asked once, then left out for the run";
    EXPECT_NE((r.stdout_output + r.stderr_output).find("cloud_reasoning_effort"), std::string::npos)
        << "the user is told: " << r.stderr_output;
}

// Only a refusal that names the effort is the effort's doing; any other 400 is the user's to see.
TEST_F(GaiacppCli, AHostedModelsOther400KeepsTheSavedEffortAndSurfaces) {
    fs::create_directories(dir_ / "gaia-home");
    std::ofstream(dir_ / "gaia-home" / "config.json") << json{{"cloud_reasoning_effort", "high"}}.dump();
    bench::MockLlmServer mock;
    mock.pushResponse(R"({"error":{"message":"tools[0].function.parameters is not a valid schema"}})", 400);
    mock.pushResponse(withUsage(finalAnswer("never asked"), 100, 0, 5));
    const gaia::ProcessResult r = run(mock, "", " -m fireworks.some-model --no-final-check");
    const std::string said = r.stdout_output + r.stderr_output;
    EXPECT_NE(r.exitCode, 0) << said;
    std::vector<std::string> sent;
    for (const auto& b : mock.receivedBodies()) sent.push_back(json::parse(b).value("reasoning_effort", "-"));
    EXPECT_EQ(sent, (std::vector<std::string>{"high"})) << "not asked again without the effort";
    EXPECT_NE(said.find("not a valid schema"), std::string::npos) << said;
    EXPECT_EQ(said.find("runs without one"), std::string::npos) << "the effort is not blamed: " << said;
}

TEST_F(GaiacppCli, PrintModeHonorsSavedThinkingLevelAndFlagOverridesIt) {
    const fs::path cfg = dir_ / "gaia-config.json";
    std::ofstream(cfg) << json{{"thinking_levels", {{"Qwen4-35B-A3B-GGUF", "low"}}}}.dump();
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";

    auto runModel = [&](const std::string& model, const std::string& extraArgs = "") {
        bench::MockLlmServer mock;
        mock.setModelsList(R"({"data":[
            {"id":"Qwen4-35B-A3B-GGUF","downloaded":true},
            {"id":"Gemma-4-E4B-it-GGUF","downloaded":true}]})");
        mock.pushResponse(json{{"choices", json::array({{{"message", finalAnswer("ok")}}})}}.dump());
        auto env = isolated();
        env["GAIA_CONFIG_FILE"] = cfg.string();
        const std::string cmd = bin + " -p hi -m " + model + " --base-url " + mock.baseUrl() +
                                " --native-tools always --output-format json --no-memory --no-skills --no-web" +
                                extraArgs;
        const auto r = gaia::ProcessRunner::run(cmd, 60000, (dir_ / "work").string(), env);
        return std::make_pair(r, mock.receivedBodies());
    };

    // Saved level applies automatically in -p.
    {
        const auto [r, bodies] = runModel("Qwen4-35B-A3B-GGUF");
        ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
        ASSERT_EQ(bodies.size(), 1u);
        const json body = json::parse(bodies[0]);
        EXPECT_EQ(body.value("reasoning_effort", ""), "low");
        EXPECT_EQ(body["chat_template_kwargs"], (json{{"enable_thinking", true}}));
        EXPECT_DOUBLE_EQ(body["temperature"].get<double>(), 1.0);
    }

    // Explicit --effort off beats saved level and flips enable_thinking + sampling to non-thinking.
    {
        const auto [r, bodies] = runModel("Qwen4-35B-A3B-GGUF", " --effort off");
        ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
        ASSERT_EQ(bodies.size(), 1u);
        const json body = json::parse(bodies[0]);
        EXPECT_EQ(body.value("reasoning_effort", ""), "off");
        EXPECT_EQ(body["chat_template_kwargs"], (json{{"enable_thinking", false}}));
        EXPECT_DOUBLE_EQ(body["temperature"].get<double>(), 0.7);
        EXPECT_DOUBLE_EQ(body["presence_penalty"].get<double>(), 1.5);
    }

    // Another model with no saved level sends no reasoning_effort.
    {
        const auto [r, bodies] = runModel("Gemma-4-E4B-it-GGUF");
        ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
        ASSERT_EQ(bodies.size(), 1u);
        const json body = json::parse(bodies[0]);
        EXPECT_FALSE(body.contains("reasoning_effort"));
    }

    // Stale/invalid saved level fails loudly before any request reaches the model.
    std::ofstream(cfg) << json{{"thinking_levels", {{"Qwen4-35B-A3B-GGUF", "medium"}}}}.dump();
    {
        const auto [r, bodies] = runModel("Qwen4-35B-A3B-GGUF");
        EXPECT_EQ(r.exitCode, 1);
        EXPECT_TRUE(bodies.empty());
        EXPECT_NE((r.stdout_output + r.stderr_output).find("low, high, xhigh"), std::string::npos)
            << r.stdout_output << r.stderr_output;
    }
}

// A plain OpenAI-compatible endpoint (not Lemonade) that logs every request it gets: with the
// tools that reach other services switched off, and the tool protocol and reply limit named
// (so nothing asks the server about its models or window), a headless run talks to nothing but
// POST <base>/chat/completions. This is what a benchmark's metering proxy sees.
TEST_F(GaiacppCli, AHeadlessRunTalksOnlyToChatCompletionsOnAPlainEndpoint) {
    httplib::Server server;
    std::mutex mu;
    std::vector<std::string> seen, keys, efforts;
    std::deque<std::string> replies = {withUsage(toolCall("file_read", json{{"path", "note.txt"}}.dump()), 100, 0, 5),
                                       withUsage(finalAnswer("it says hello"), 100, 0, 5),
                                       withUsage(finalAnswer("blue"), 100, 0, 5)};
    // Every method on every path is logged, so a request to anything but chat completions shows.
    const auto handle = [&](const httplib::Request& req, httplib::Response& res) {
        std::lock_guard<std::mutex> lk(mu);
        seen.push_back(req.method + " " + req.path);
        keys.push_back(req.get_header_value("Authorization"));
        const json body = json::parse(req.body, nullptr, false);
        efforts.push_back(body.is_object() ? body.value("reasoning_effort", "(none)") : "(no body)");
        if (req.method == "POST" && req.path == "/v1/chat/completions" && !replies.empty()) {
            res.set_content(replies.front(), "application/json");
            replies.pop_front();
        } else {
            res.status = 404;
            res.set_content(R"({"error":"not found"})", "application/json");
        }
    };
    server.Get(".*", handle);
    server.Post(".*", handle);
    server.Put(".*", handle);
    server.Patch(".*", handle);
    server.Delete(".*", handle);
    server.Options(".*", handle);
    const int port = server.bind_to_any_port("127.0.0.1");
    ASSERT_GT(port, 0);
    std::thread listener([&] { server.listen_after_bind(); });
    server.wait_until_ready();

    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    std::map<std::string, std::string> env = isolated();
    env["BENCH_KEY"] = "sk-test";
    const std::string args = " --base-url http://127.0.0.1:" + std::to_string(port) + "/v1"
                                  " --api-key-env BENCH_KEY --effort high --ctx-size 131072 --max-tokens 8192"
                                  " --native-tools always --output-format json --max-steps 0 --no-final-check"
                                  " --yolo --bare";
    const auto run = [&](const std::string& task) {
        return gaia::ProcessRunner::run(bin + " -p " + task + args, 60000, (dir_ / "work").string(), env);
    };
    const auto r = run("\"what does note.txt say\" -m some-org/some-model");
    // A listed model also knows a thinking switch. Auto must not look it up on a plain endpoint.
    const auto listed = run("\"what color is the sky\" -m Qwen4-35B-A3B-GGUF");
    server.stop();
    listener.join();

    ASSERT_EQ(r.exitCode, 0) << r.stderr_output << r.stdout_output;
    EXPECT_EQ(json::parse(r.stdout_output)["status"], "success") << r.stdout_output;
    ASSERT_EQ(listed.exitCode, 0) << listed.stderr_output << listed.stdout_output;
    EXPECT_EQ(json::parse(listed.stdout_output)["status"], "success") << listed.stdout_output;
    std::set<std::string> distinct(seen.begin(), seen.end());
    EXPECT_EQ(distinct, std::set<std::string>{"POST /v1/chat/completions"})
        << "requests other than chat completions: " << json(seen).dump();
    EXPECT_EQ(seen.size(), 3u) << json(seen).dump();
    EXPECT_EQ(keys, std::vector<std::string>(seen.size(), "Bearer sk-test"));
    EXPECT_EQ(efforts, std::vector<std::string>(seen.size(), "high"));
}

TEST_F(GaiacppCli, AStepLimitOfZeroIsNoLimit) {
    // 0 is accepted from the flag, either variable and the settings file, and a flag of 0 beats a
    // smaller limit: it is a limit of its own, not "unset". (That 0 is the largest int, past the
    // default 1000, is AgentTest.EnvVarGaiaMaxStepsZeroIsNoLimit: a 1000-step run is too slow here.)
    const auto finishes = [this](const std::string& args, const std::map<std::string, std::string>& env) {
        bench::MockLlmServer mock;
        pushReads(mock, dir_ / "work", 5);
        const gaia::ProcessResult r = run(mock, "", args + " --no-final-check", env);
        const json out = json::parse(r.stdout_output, nullptr, false);
        return r.exitCode == 0 && out.is_object() && out["status"] == "success" && out["num_steps"] == 6 &&
               out.contains("max_steps") && out["max_steps"].is_null() && out["step_limit_reached"] == false;
    };
    const fs::path zero = dir_ / "zero-steps.json";
    std::ofstream(zero) << json{{"maxSteps", 0}}.dump();
    EXPECT_TRUE(finishes("", {{"GAIA_MAX_STEPS", "0"}}));
    EXPECT_TRUE(finishes("", {{"GAIA_AGENT_MAX_STEPS", "0"}}));
    EXPECT_TRUE(finishes(" --config \"" + zero.string() + "\"", {}));
    EXPECT_TRUE(finishes(" --max-steps 0", {}));
    EXPECT_TRUE(finishes(" --max-steps 0", {{"GAIA_MAX_STEPS", "3"}}));
    EXPECT_FALSE(finishes(" --max-steps 3", {})) << "a limit still stops the turn";
    {
        bench::MockLlmServer mock;
        pushReads(mock, dir_ / "work", 5);
        const json out = json::parse(run(mock, "", " --max-steps 3 --no-final-check").stdout_output);
        EXPECT_EQ(out["max_steps"], 3);
        EXPECT_EQ(out["step_limit_reached"], true) << out.dump();
    }
    {
        bench::MockLlmServer mock;
        pushReads(mock, dir_ / "work", 1);
        const json out = json::parse(run(mock, "", " --no-final-check").stdout_output);
        EXPECT_EQ(out["max_steps"], 1000) << "the default";
        EXPECT_EQ(out["step_limit_reached"], false);
    }
}

// --bare leaves out the tools that reach past the model, the files and the shell (web tools,
// image reading, memory, documents, skills); "bare": true in the settings file does the same.
// Unlike --no-web it leaves the shell its network, so a task that downloads still can.
TEST_F(GaiacppCli, BareLeavesOutWebVisionMemoryDocumentsAndSkillsButNotTheShellsNetwork) {
    const auto runWith = [this](bench::MockLlmServer& mock, const std::string& args) {
        std::string bin = GAIACPP_BIN;
        if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
        // Not run(): that already passes --no-memory --no-skills --no-web.
        return gaia::ProcessRunner::run(bin + " -p hi -m mock-model --base-url " + mock.baseUrl() +
                                            " --native-tools always --output-format json --no-final-check" + args,
                                        60000, (dir_ / "work").string(), isolated());
    };
    const auto toolsOffered = [&](const std::string& args) {
        bench::MockLlmServer mock;
        mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
        const gaia::ProcessResult r = runWith(mock, args);
        EXPECT_EQ(r.exitCode, 0) << args << ": " << r.stderr_output;
        std::set<std::string> names;
        const json body = json::parse(mock.receivedBodies().back());
        for (const auto& t : body.value("tools", json::array())) names.insert(t["function"]["name"].get<std::string>());
        return names;
    };
    const std::set<std::string> full = toolsOffered("");
    const std::set<std::string> bare = toolsOffered(" --bare");
    const std::set<std::string> spelled =
        toolsOffered(" --no-web --no-vision --no-memory --no-documents --no-skills");
    const fs::path file = dir_ / "bare.json";
    std::ofstream(file) << json{{"bare", true}}.dump();
    EXPECT_EQ(bare, spelled) << "the same tools as the five --no-* flags";
    EXPECT_EQ(toolsOffered(" --config \"" + file.string() + "\""), spelled);
    EXPECT_TRUE(full.count("web_fetch")) << "the full set offers the web, so the comparison means something";
    EXPECT_EQ(bare.count("web_fetch"), 0u);
    EXPECT_EQ(bare.count("web_search"), 0u);
    EXPECT_LT(bare.size(), full.size());
    EXPECT_TRUE(bare.count("file_read")) << "files and the shell stay";

    // The shell's network stays: a fetch is run (it may fail here), not refused.
    bench::MockLlmServer mock;
    mock.pushResponse(
        withUsage(toolCall("bash_execute", R"({"command":"curl -s -L https://example.invalid/page"})"), 100, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("done"), 120, 0, 9));
    const gaia::ProcessResult r = runWith(mock, " --bare --yolo");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 2u);
    EXPECT_EQ(bodies[0].find("Web access is off for this run"), std::string::npos) << "no rule against the web";
    EXPECT_EQ(bodies[1].find("Web access is off for this run, so GAIA didn't run"), std::string::npos)
        << "the fetch was refused: " << bodies[1];
    EXPECT_NE(bodies[1].find("exit_code"), std::string::npos) << "the command ran: " << bodies[1];
}

// A headless run has full access: a write outside the working folder runs without asking,
// with or without --yolo. --allow-dir narrows it back to the folders it names.
TEST_F(GaiacppCli, YoloRunsAWriteOutsideTheFolderWithoutAsking) {
    const fs::path outside = dir_ / "outside.txt";
    const auto writes = [&](const std::string& args) {
        std::error_code ec;
        fs::remove(outside, ec);
        bench::MockLlmServer mock;
        mock.pushResponse(withUsage(
            toolCall("file_write", json{{"path", outside.generic_string()}, {"content", "x"}}.dump()), 100, 0, 5));
        mock.pushResponse(withUsage(finalAnswer("done"), 100, 0, 5));
        run(mock, "", args);
        return fs::exists(outside);
    };
    EXPECT_TRUE(writes("")) << "starting a headless run is the yes, and nothing narrowed its folders";
    EXPECT_TRUE(writes(" --yolo"));
    EXPECT_FALSE(writes(" --allow-dir \"" + (dir_ / "work").string() + "\"")) << "held to the folder it names";
    const fs::path file = dir_ / "yolo.json";
    std::ofstream(file) << json{{"yolo", true}}.dump();
    EXPECT_TRUE(writes(" --config \"" + file.string() + "\""));
}

// A full-path pattern is where file_search looks, so --allow-dir judges that place, not path.
TEST_F(GaiacppCli, AllowDirJudgesTheFolderAFullPathSearchPatternNames) {
    fs::create_directories(dir_ / "private");
    std::ofstream(dir_ / "private" / "secret.txt") << "s";
    const auto search = [&](const fs::path& pattern) {
        bench::MockLlmServer mock;
        mock.pushResponse(withUsage(
            toolCall("file_search", json{{"pattern", pattern.generic_string()}, {"path", "."}}.dump()), 100, 0, 5));
        mock.pushResponse(withUsage(finalAnswer("done"), 100, 0, 5));
        const gaia::ProcessResult r =
            run(mock, "", " --no-final-check --allow-dir \"" + (dir_ / "work").string() + "\"");
        EXPECT_EQ(r.exitCode, 0) << r.stderr_output;
        const auto bodies = mock.receivedBodies();
        return bodies.size() == 2 ? bodies[1] : std::string();
    };
    for (const fs::path& outside : {dir_ / "private" / "*.txt", dir_ / "private" / "secret.txt"}) {
        const std::string body = search(outside);
        ASSERT_FALSE(body.empty());
        EXPECT_EQ(body.find("ignored_skipped"), std::string::npos) << "searched outside --allow-dir: " << body;
        EXPECT_NE(body.find("later run with --allow-dir"), std::string::npos) << body;
        EXPECT_NE(body.find("Refused"), std::string::npos) << body;
    }
    for (const fs::path& inside : {dir_ / "work" / "*.txt", dir_ / "work" / "note.txt"}) {
        const std::string body = search(inside);
        EXPECT_EQ(body.find("Refused"), std::string::npos) << body;
        EXPECT_NE(body.find("note.txt"), std::string::npos) << "found inside --allow-dir: " << body;
        EXPECT_NE(body.find("ignored_skipped"), std::string::npos) << "the search ran: " << body;
    }
}

// --accept-edits lets a headless run write inside the working folder and nothing else: a write
// outside it or into a hidden folder, and a shell command, still don't run.
TEST_F(GaiacppCli, AcceptEditsRunsOnlyEditsInsideTheFolderInAHeadlessRun) {
    const auto runs = [&](const std::string& tool, const json& args, const std::string& flags) {
        bench::MockLlmServer mock;
        mock.pushResponse(withUsage(toolCall(tool, args.dump()), 100, 0, 5));
        mock.pushResponse(withUsage(finalAnswer("done"), 100, 0, 5));
        return run(mock, "", " --no-final-check" + flags);
    };
    const fs::path inside = dir_ / "work" / "edited.txt";
    const gaia::ProcessResult none = runs("bash_execute", {{"command", "echo hi > plain.txt"}}, "");
    EXPECT_EQ(none.exitCode, 0) << "without the flag a headless run uses the shell: " << none.stderr_output;
    EXPECT_TRUE(fs::exists(dir_ / "work" / "plain.txt")) << none.stderr_output;

    const gaia::ProcessResult ok = runs("file_write", {{"path", "edited.txt"}, {"content", "x"}}, " --accept-edits");
    EXPECT_EQ(ok.exitCode, 0) << ok.stderr_output;
    EXPECT_TRUE(fs::exists(inside)) << ok.stderr_output;

    const fs::path outside = dir_ / "outside.txt";
    runs("file_write", {{"path", outside.generic_string()}, {"content", "x"}}, " --accept-edits");
    EXPECT_FALSE(fs::exists(outside)) << "outside the working folder";

    runs("file_write", {{"path", "../escaped.txt"}, {"content", "x"}}, " --accept-edits");
    EXPECT_FALSE(fs::exists(dir_ / "escaped.txt")) << "a relative path out of the folder";

    fs::create_directories(dir_ / "work" / ".git");
    runs("file_write", {{"path", ".git/hooks-pre-commit"}, {"content", "x"}}, " --accept-edits");
    EXPECT_FALSE(fs::exists(dir_ / "work" / ".git" / "hooks-pre-commit")) << "a hidden folder changes what runs";

    runs("bash_execute", {{"command", "echo hi > shell.txt"}}, " --accept-edits");
    EXPECT_FALSE(fs::exists(dir_ / "work" / "shell.txt")) << "the shell is not an edit";
}

// A headless run has nobody to send it again, so a server that answers with a failure gets six
// retries (about a minute and a half), not the interactive three.
TEST_F(GaiacppCli, AHeadlessRunRetriesAServerErrorSixTimes) {
    bench::MockLlmServer mock;
    mock.pushResponse(R"({"error":"busy"})", 503);
    mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    const gaia::ProcessResult r = run(mock, "");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    EXPECT_NE((r.stderr_output + r.stdout_output).find("retry 1/6"), std::string::npos)
        << r.stderr_output << r.stdout_output;

    const fs::path file = dir_ / "retries.json";
    std::ofstream(file) << json{{"llmRetries", 1}}.dump();
    bench::MockLlmServer again;
    again.pushResponse(R"({"error":"busy"})", 503);
    again.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
    const gaia::ProcessResult chosen = run(again, "", " --config \"" + file.string() + "\"");
    EXPECT_NE((chosen.stderr_output + chosen.stdout_output).find("retry 1/1"), std::string::npos)
        << "the settings file's count wins: " << chosen.stderr_output;
}


// The core sends no reasoning back by default; -p does, unless told not to.
TEST_F(GaiacppCli, APrintRunSendsReasoningBackUnlessToldNot) {
    const auto resent = [this](const std::string& args, const std::map<std::string, std::string>& env) {
        bench::MockLlmServer mock;
        mock.enableSseStreaming(true);
        mock.pushSseStream(
            "data: " + json({{"choices", json::array({{{"delta", {{"reasoning_content", "THOUGHT_ONE"}}}}})}}).dump() +
            "\n\ndata: " +
            json({{"choices", json::array({{{"delta", {{"tool_calls", json::array({{{"index", 0}, {"id", "c1"},
                {"type", "function"}, {"function", {{"name", "file_read"}, {"arguments", R"({"path":"note.txt"})"}}}}})}}},
                {"finish_reason", "tool_calls"}}})}}).dump() +
            "\n\ndata: [DONE]\n\n");
        mock.pushSseStream("data: " + json({{"choices", json::array({{{"delta", {{"content", "done"}}}, {"finish_reason", "stop"}}})}}).dump() +
                           "\n\ndata: [DONE]\n\n");
        const gaia::ProcessResult r = run(mock, "", args, env);
        EXPECT_EQ(r.exitCode, 0) << args << r.stderr_output;
        const auto bodies = mock.receivedBodies();
        return bodies.size() >= 2 && bodies[1].find("THOUGHT_ONE") != std::string::npos;
    };
    EXPECT_TRUE(resent("", {}));
    EXPECT_FALSE(resent(" --no-resend-reasoning", {}));
    EXPECT_FALSE(resent("", {{"GAIA_RESEND_REASONING", "0"}}));
}

// A headless run always streams, with a 32768-token reasoning budget unless told otherwise.
TEST_F(GaiacppCli, AHeadlessRunHasAReasoningBudgetAndStreams) {
    const auto sent = [this](const std::string& args, const std::map<std::string, std::string>& env) {
        bench::MockLlmServer mock;
        mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
        const gaia::ProcessResult r = run(mock, "", args, env);
        EXPECT_EQ(r.exitCode, 0) << args << r.stderr_output;
        EXPECT_EQ(json::parse(r.stdout_output)["result"], "ok") << "stdout is the JSON record alone";
        return json::parse(mock.receivedBodies().back());
    };
    EXPECT_EQ(sent("", {}).value("stream", false), true);
    EXPECT_EQ(sent(" --reasoning-budget 0", {}).value("stream", false), true)
        << "streamed with no budget too: a proxy that drops idle connections keeps a streamed call";
    EXPECT_EQ(sent("", {{"GAIA_REASONING_BUDGET", "0"}}).value("stream", false), true);
    bench::MockLlmServer mock;
    for (const char* bad : {" --reasoning-budget -1", " --reasoning-budget lots"}) {
        const gaia::ProcessResult r = run(mock, "", bad);
        EXPECT_EQ(r.exitCode, 2) << bad << r.stderr_output;
        EXPECT_NE(r.stderr_output.find("--reasoning-budget"), std::string::npos) << r.stderr_output;
    }
    EXPECT_EQ(mock.requestCount(), 0);
}

// The board knows each task's time limit; given it, the model is told.
TEST_F(GaiacppCli, ATimeLimitIsToldToTheModel) {
    const auto system = [this](const std::string& args, const std::map<std::string, std::string>& env) {
        bench::MockLlmServer mock;
        mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
        const gaia::ProcessResult r = run(mock, "", args, env);
        EXPECT_EQ(r.exitCode, 0) << args << r.stderr_output;
        return json::parse(mock.receivedBodies().back())["messages"][0]["content"].get<std::string>();
    };
    EXPECT_NE(system(" --time-limit 900", {}).find("time limit of 900 seconds"), std::string::npos);
    EXPECT_NE(system("", {{"GAIA_TIME_LIMIT", "600"}}).find("time limit of 600 seconds"), std::string::npos);
    EXPECT_EQ(system("", {}).find("time limit of"), std::string::npos) << "none unless given";
    EXPECT_EQ(system(" --time-limit 0", {}).find("time limit of"), std::string::npos);
    // gaiacode's spelling, which ai-pc-evals passes to both agents.
    EXPECT_NE(system(" --max-minutes 15", {}).find("time limit of 900 seconds"), std::string::npos);
    bench::MockLlmServer mock;
    for (const char* bad : {" --time-limit -5", " --time-limit soon"}) {
        const gaia::ProcessResult r = run(mock, "", bad);
        EXPECT_EQ(r.exitCode, 2) << bad << r.stderr_output;
        EXPECT_NE(r.stderr_output.find("--time-limit"), std::string::npos) << r.stderr_output;
    }
    for (const char* bad : {" --max-minutes -1", " --max-minutes soon", " --max-minutes 99999999"}) {
        const gaia::ProcessResult r = run(mock, "", bad);
        EXPECT_EQ(r.exitCode, 2) << bad << r.stderr_output;
        EXPECT_NE(r.stderr_output.find("--max-minutes"), std::string::npos) << r.stderr_output;
    }
    EXPECT_EQ(mock.requestCount(), 0);
}

// A -p run that changed something checks its answer once before it stands; --no-final-check and
// GAIA_FINAL_CHECK=0 take the first answer as given. A run that only read, or only saved a note, is never sent back.
TEST_F(GaiacppCli, AHeadlessAnswerAfterWorkIsCheckedOnceUnlessTurnedOff) {
    int written = 0;
    const auto calls = [this, &written](const std::string& args, const std::map<std::string, std::string>& env,
                                        const std::string& tool = "file_write") {
        bench::MockLlmServer mock;
        const json toolArgs = tool == "file_write"
                                  ? json{{"path", "out" + std::to_string(++written) + ".py"}, {"content", "x"}}
                                  : json{{"path", "note.txt"}};
        mock.pushResponse(withUsage(toolCall(tool, toolArgs.dump()), 100, 0, 5));
        mock.pushResponse(withUsage(finalAnswer("all done"), 100, 0, 5));
        mock.pushResponse(withUsage(finalAnswer("checked: all done"), 100, 0, 5));
        const gaia::ProcessResult r = run(mock, "", args + " --dangerously-skip-permissions", env);
        EXPECT_EQ(r.exitCode, 0) << args << r.stderr_output;
        return std::make_pair(mock.requestCount(), json::parse(r.stdout_output)["result"].get<std::string>());
    };
    EXPECT_EQ(calls("", {}), std::make_pair(3, std::string("checked: all done")));
    EXPECT_EQ(calls(" --no-final-check", {}), std::make_pair(2, std::string("all done")));
    EXPECT_EQ(calls("", {{"GAIA_FINAL_CHECK", "0"}}), std::make_pair(2, std::string("all done")));
    EXPECT_EQ(calls("", {}, "file_read"), std::make_pair(2, std::string("all done")));
}

TEST_F(GaiacppCli, ATruncatedFinalCheckCannotReplaceTheCompleteHeadlessAnswer) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(toolCall("file_write", R"({"path":"app.py","content":"value = 3"})"), 100, 0, 5));
    mock.pushResponse(withUsage(finalAnswer("The value is 3."), 100, 0, 5));
    auto cut = json::parse(withUsage(finalAnswer("The value is inc"), 100, 0, 5));
    cut["choices"][0]["finish_reason"] = "length";
    mock.pushResponse(cut.dump());
    const auto r = run(mock, "");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    EXPECT_TRUE(fs::is_regular_file(dir_ / "work" / "app.py"));
    EXPECT_EQ(mock.requestCount(), 3);
    EXPECT_EQ(json::parse(r.stdout_output)["result"], "The value is 3.") << r.stdout_output;
}

// ---- The settings file's role: a skill set loaded at start-up, and withheld tools ----

namespace {
struct RoleRun {
    gaia::ProcessResult result;
    std::string system;             // the system prompt the model was sent, "" when no request went out
    std::set<std::string> offered;  // the tools it was offered
    int requests = 0;
};

bool roleSkillLoaded(const std::string& system, const std::string& skill) {
    return system.find("==== SKILL: " + skill + " (loaded) ====") != std::string::npos &&
           system.find("BODY_OF_" + skill) != std::string::npos;
}
}  // namespace

class GaiacppCliRole : public GaiacppCli {
protected:
    void SetUp() override {
        GaiacppCli::SetUp();
        for (const char* name : {"role-house-style", "role-inbox", "role-meetings"}) {
            const fs::path skill = dir_ / "gaia-home" / "skills" / name;
            fs::create_directories(skill);
            std::ofstream(skill / "SKILL.md") << "---\nname: " << name << "\ndescription: Test skill " << name
                                              << ".\n---\n\nBODY_OF_" << name << "\n";
        }
        fs::create_directories(dir_ / "deploy" / "role");
        std::ofstream(dir_ / "deploy" / "role" / "gaia-agent.yaml")
            << "skills:\n  - role-house-style\nskill_sets:\n  personal: [role-inbox]\n  work: [role-meetings]\n"
               "default_skill_set: personal\n";
    }

    std::string settings(const json& j, const std::string& name = "settings.json") {
        std::ofstream(dir_ / "deploy" / name) << j.dump();
        return " --config \"" + (dir_ / "deploy" / name).string() + "\"";
    }

    // Not run(): that already passes --no-skills.
    RoleRun roleRun(const std::string& args) {
        bench::MockLlmServer mock;
        mock.pushResponse(withUsage(finalAnswer("ok"), 50, 0, 5));
        std::string bin = GAIACPP_BIN;
        if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
        RoleRun r;
        r.result = gaia::ProcessRunner::run(bin + " -p hi -m mock-model --base-url " + mock.baseUrl() +
                                                " --native-tools always --output-format json --no-memory --no-web" +
                                                args,
                                            60000, (dir_ / "work").string(), isolated());
        r.requests = mock.requestCount();
        if (r.requests > 0) {
            const std::string body = mock.receivedBodies().back();
            r.system = json::parse(body)["messages"][0]["content"].get<std::string>();
            r.offered = offeredTools(body);
        }
        return r;
    }
};

TEST_F(GaiacppCliRole, ASettingsFileNamingAManifestLoadsItsAlwaysOnSkillsAndTheNamedSet) {
    // The manifest path is the settings file's neighbour, not the working folder's.
    const std::string config = settings({{"skillManifest", "role/gaia-agent.yaml"}, {"skillSet", "work"}});
    const RoleRun work = roleRun(config);
    ASSERT_EQ(work.result.exitCode, 0) << work.result.stderr_output;
    EXPECT_TRUE(roleSkillLoaded(work.system, "role-house-style")) << "the always-on skill";
    EXPECT_TRUE(roleSkillLoaded(work.system, "role-meetings")) << "the set the file names";
    EXPECT_EQ(work.system.find("BODY_OF_role-inbox"), std::string::npos) << "the other set stays out";

    const RoleRun flag = roleRun(config + " --skill-set personal");
    ASSERT_EQ(flag.result.exitCode, 0) << flag.result.stderr_output;
    EXPECT_TRUE(roleSkillLoaded(flag.system, "role-inbox")) << "--skill-set beats the file";
    EXPECT_EQ(flag.system.find("BODY_OF_role-meetings"), std::string::npos);

    const RoleRun byDefault =
        roleRun(" --skill-manifest \"" + (dir_ / "deploy" / "role" / "gaia-agent.yaml").string() + "\"");
    ASSERT_EQ(byDefault.result.exitCode, 0) << byDefault.result.stderr_output;
    EXPECT_TRUE(roleSkillLoaded(byDefault.system, "role-house-style"));
    EXPECT_TRUE(roleSkillLoaded(byDefault.system, "role-inbox")) << "no set named: the manifest's default";

    const RoleRun none = roleRun("");
    ASSERT_EQ(none.result.exitCode, 0) << none.result.stderr_output;
    EXPECT_EQ(none.system.find("(loaded)"), std::string::npos) << "nothing configured, nothing loaded";
    EXPECT_NE(none.system.find("role-inbox"), std::string::npos) << "still listed in the catalog, as before";
}

TEST_F(GaiacppCliRole, NoSkillsLeavesOutTheLibraryButNotTheSetTheUserNamed) {
    const std::string config = settings({{"skillManifest", "role/gaia-agent.yaml"}, {"skillSet", "work"}});
    for (const std::string& args :
         {config + " --no-skills", config + " --bare",
          settings({{"skillManifest", "role/gaia-agent.yaml"}, {"skillSet", "work"}, {"bare", true}}, "bare.json")}) {
        const RoleRun r = roleRun(args);
        ASSERT_EQ(r.result.exitCode, 0) << args << ": " << r.result.stderr_output;
        EXPECT_TRUE(roleSkillLoaded(r.system, "role-house-style")) << args;
        EXPECT_TRUE(roleSkillLoaded(r.system, "role-meetings")) << args;
        EXPECT_EQ(r.system.find("==== SKILLS ===="), std::string::npos) << args << ": no catalog";
        EXPECT_EQ(r.system.find("role-inbox"), std::string::npos) << args << ": nothing else of the library";
        EXPECT_FALSE(r.offered.count("list_skills")) << args;
        EXPECT_FALSE(r.offered.count("load_skill")) << args;
    }
    const RoleRun off = roleRun(" --no-skills");
    ASSERT_EQ(off.result.exitCode, 0) << off.result.stderr_output;
    EXPECT_EQ(off.system.find("role-"), std::string::npos) << "no role named: --no-skills is as before";
}

TEST_F(GaiacppCliRole, ARoleThatCannotLoadExitsNonZeroBeforeAnyModelCall) {
    const std::string config = settings({{"skillManifest", "role/gaia-agent.yaml"}});
    const auto refused = [&](const std::string& args, const std::vector<std::string>& expected) {
        const RoleRun r = roleRun(args);
        EXPECT_EQ(r.result.exitCode, 1) << args << ": " << r.result.stderr_output;
        for (const auto& text : expected) {
            EXPECT_NE(r.result.stderr_output.find(text), std::string::npos) << args << ": " << r.result.stderr_output;
        }
        EXPECT_EQ(r.requests, 0) << args << ": no model call before the role is settled";
        const json out = json::parse(r.result.stdout_output, nullptr, false);
        EXPECT_TRUE(out.is_object() && out.value("is_error", false)) << r.result.stdout_output;
    };
    refused(config + " --skill-set wrok", {"'wrok'", "personal, work"});
    refused(settings({{"skillManifest", "role/missing.yaml"}}, "missing.json"), {"missing.yaml"});
    refused(settings({{"skillManifest", 5}}, "typed.json"), {"typed.json", "\"skillManifest\" must be a string"});
    refused(settings({{"skillSet", json::array({"work"})}}, "typed-set.json"), {"\"skillSet\" must be a string"});
    std::ofstream(dir_ / "deploy" / "role" / "needs.yaml") << "skills: [role-not-installed]\n";
    refused(settings({{"skillManifest", "role/needs.yaml"}}, "needs.json"),
            {"Skill 'role-not-installed'", "was not found in any skills root"});
    std::ofstream(dir_ / "deploy" / "role" / "broken.yaml") << "skill_sets: [a, b]\n";
    refused(settings({{"skillManifest", "role/broken.yaml"}}, "broken.json"), {"broken.yaml"});
}

TEST_F(GaiacppCliRole, DisallowedToolsInTheSettingsFileAreWithheldTogetherWithTheFlags) {
    const std::string config = settings({{"disallowedTools", {"file_w*", "git_log"}}});
    const RoleRun fromFile = roleRun(config);
    ASSERT_EQ(fromFile.result.exitCode, 0) << fromFile.result.stderr_output;
    EXPECT_FALSE(fromFile.offered.count("file_write"));
    EXPECT_FALSE(fromFile.offered.count("git_log"));
    EXPECT_TRUE(fromFile.offered.count("bash_execute"));
    EXPECT_TRUE(fromFile.offered.count("file_read"));

    // The flag adds to the file, and may name a tool the file's wider glob already took.
    const RoleRun both = roleRun(config + " --disallowed-tools \"bash_execute,file_write\"");
    ASSERT_EQ(both.result.exitCode, 0) << both.result.stderr_output;
    for (const char* off : {"file_write", "git_log", "bash_execute"}) EXPECT_FALSE(both.offered.count(off)) << off;
    EXPECT_TRUE(both.offered.count("file_read"));

    const auto refused = [&](const json& tools, const std::string& name, const std::string& expected) {
        const RoleRun r = roleRun(settings({{"disallowedTools", tools}}, name));
        EXPECT_EQ(r.result.exitCode, 1) << tools.dump() << ": " << r.result.stderr_output;
        EXPECT_NE(r.result.stderr_output.find(expected), std::string::npos) << r.result.stderr_output;
        EXPECT_EQ(r.result.stderr_output.find("json.exception"), std::string::npos) << r.result.stderr_output;
        EXPECT_EQ(r.requests, 0);
    };
    refused({"no_such_tool"}, "typo.json", "\"disallowedTools\" in settings file ");
    refused({"no_such_tool"}, "typo.json", "typo.json: No tool matches no_such_tool. This agent's tools: ");
    refused("file_write", "text.json", "text.json: \"disallowedTools\" must be a list of tool names or globs");
    refused({5}, "number.json", "\"disallowedTools\" must be a list of tool names or globs");
    refused({"file_write", ""}, "empty.json", "\"disallowedTools\" must be a list of tool names or globs");
    refused({{"file_write", true}}, "object.json", "\"disallowedTools\" must be a list of tool names or globs");
    refused({std::string(300, 'a')}, "long.json", "long.json: The tool glob");
}

TEST_F(GaiacppCliRole, AllowedToolsInTheSettingsFileAreNarrowedByTheFlagAndJoinTheDenyList) {
    const std::string config = settings({{"allowedTools", {"file_*", "git_log"}}});
    const RoleRun fromFile = roleRun(config);
    ASSERT_EQ(fromFile.result.exitCode, 0) << fromFile.result.stderr_output;
    EXPECT_TRUE(fromFile.offered.count("file_read"));
    EXPECT_TRUE(fromFile.offered.count("file_write"));
    EXPECT_TRUE(fromFile.offered.count("git_log"));
    EXPECT_FALSE(fromFile.offered.count("bash_execute"));
    EXPECT_FALSE(fromFile.offered.count("git_diff"));

    // The flag narrows the file's list; it can't widen it.
    const RoleRun narrowed = roleRun(config + " --allowed-tools \"file_read,bash_execute\"");
    EXPECT_EQ(narrowed.result.exitCode, 0) << narrowed.result.stderr_output;
    EXPECT_EQ(narrowed.offered, std::set<std::string>{"file_read"});
    const std::string noneLeft = "withhold every tool, so the agent can only answer in text";
    EXPECT_EQ(narrowed.result.stderr_output.find(noneLeft), std::string::npos) << narrowed.result.stderr_output;

    // Lists that share no tool still fail closed, but the launch says so rather than run tool-less unawares.
    const RoleRun disjoint = roleRun(settings({{"allowedTools", {"file_*"}}}, "disjoint.json") +
                                     " --allowed-tools bash_execute");
    EXPECT_EQ(disjoint.result.exitCode, 0) << disjoint.result.stderr_output;
    EXPECT_TRUE(disjoint.offered.empty()) << disjoint.offered.size();
    EXPECT_EQ(disjoint.requests, 1);
    EXPECT_EQ(disjoint.result.stderr_output.find(noneLeft), disjoint.result.stderr_output.rfind(noneLeft)) << disjoint.result.stderr_output;
    EXPECT_NE(disjoint.result.stderr_output.find("disjoint.json withhold every tool"), std::string::npos)
        << disjoint.result.stderr_output;
    EXPECT_EQ(disjoint.result.stdout_output.find(noneLeft), std::string::npos) << "stdout is the answer";
    const RoleRun allDenied = roleRun(" --allowed-tools \"file_read\" --disallowed-tools \"file_*\"");
    EXPECT_TRUE(allDenied.offered.empty());
    EXPECT_NE(allDenied.result.stderr_output.find(noneLeft), std::string::npos) << allDenied.result.stderr_output;

    const RoleRun denied =
        roleRun(settings({{"allowedTools", {"file_*"}}, {"disallowedTools", {"file_write"}}}, "both.json"));
    ASSERT_EQ(denied.result.exitCode, 0) << denied.result.stderr_output;
    EXPECT_TRUE(denied.offered.count("file_read"));
    EXPECT_FALSE(denied.offered.count("file_write")) << "a tool both lists name is withheld";

    const auto refused = [&](const json& tools, const std::string& name, const std::string& expected) {
        const RoleRun r = roleRun(settings({{"allowedTools", tools}}, name));
        EXPECT_EQ(r.result.exitCode, 1) << tools.dump() << ": " << r.result.stderr_output;
        EXPECT_NE(r.result.stderr_output.find(expected), std::string::npos) << r.result.stderr_output;
        EXPECT_EQ(r.result.stderr_output.find("json.exception"), std::string::npos) << r.result.stderr_output;
        EXPECT_EQ(r.requests, 0);
    };
    refused({"no_such_tool"}, "typo.json", "\"allowedTools\" in settings file ");
    refused({"no_such_tool"}, "typo.json", "typo.json: No tool matches no_such_tool. This agent's tools: ");
    refused("file_read", "text.json", "text.json: \"allowedTools\" must be a list of tool names or globs");
    refused({5}, "number.json", "\"allowedTools\" must be a list of tool names or globs");
    refused({"file_read", ""}, "empty.json", "\"allowedTools\" must be a list of tool names or globs");
    refused(json::array(), "none.json", "none.json: \"allowedTools\" must be at least one tool name or glob");
    refused({std::string(300, 'a')}, "long.json", "long.json: The tool glob");
}

// The run's own figures are read differently on each OS (GetProcessMemoryInfo, VmHWM, ru_maxrss in
// bytes on macOS): whichever it is, they describe this small program, not its launcher.
TEST_F(GaiacppCli, TheRunsMemoryAndCpuFiguresAreSaneOnThisOs) {
    bench::MockLlmServer mock;
    mock.pushResponse(withUsage(finalAnswer("ok"), 100, 0, 5));
    const gaia::ProcessResult r = run(mock, "");
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    const json out = json::parse(r.stdout_output);
    const double rss = out.value("peak_rss_mb", -1.0);
    EXPECT_GT(rss, 1.0) << out.dump();
    EXPECT_LT(rss, 2048.0) << "megabytes, not kilobytes or bytes: " << out.dump();
    EXPECT_GE(out.value("cpu_s", -1.0), 0.0) << out.dump();
    EXPECT_LT(out.value("cpu_s", -1.0), 60.0) << out.dump();
}

// With no GAIACPP_CONFIG, the settings file is where this OS keeps settings.
TEST_F(GaiacppCli, TheDefaultSettingsFileIsFoundWhereThisOsKeepsIt) {
    bench::MockLlmServer mock;
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const std::string cmd = bin + " -p hi -m mock-model --base-url " + mock.baseUrl() +
                            " --native-tools always --output-format json --no-memory --no-skills --no-web";
    const auto runWith = [&](const fs::path& file, double temperature, std::map<std::string, std::string> env) {
        fs::create_directories(file.parent_path());
        std::ofstream(file) << json{{"temperature", temperature}}.dump();
        mock.pushResponse(withUsage(finalAnswer("ok"), 10, 0, 2));
        const size_t before = mock.receivedBodies().size();
        const gaia::ProcessResult r = gaia::ProcessRunner::run(cmd, 60000, (dir_ / "work").string(), env);
        ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
        ASSERT_GT(mock.receivedBodies().size(), before);
        const json body = json::parse(mock.receivedBodies().at(before));
        EXPECT_DOUBLE_EQ(body.value("temperature", -1.0), temperature) << file.string() << " was not read";
    };
    std::map<std::string, std::string> env = isolated();
    env["GAIACPP_CONFIG"] = "";
#ifdef _WIN32
    env["APPDATA"] = (dir_ / "appdata").string();
    runWith(dir_ / "appdata" / "gaiacpp" / "config.json", 1.25, env);
#else
    env["XDG_CONFIG_HOME"] = (dir_ / "xdg").string();
    runWith(dir_ / "xdg" / "gaiacpp" / "config.json", 1.25, env);
    // No XDG_CONFIG_HOME: ~/.config.
    env["XDG_CONFIG_HOME"] = "";
    env["HOME"] = (dir_ / "home").string();
    runWith(dir_ / "home" / ".config" / "gaiacpp" / "config.json", 0.75, env);
#endif
}

// A user:password@ part in the model-server address authenticates requests and never reaches output.
TEST_F(GaiacppCli, TheModelServerAddressIsShownWithoutItsSignInPart) {
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const std::string cmd = bin + " -p hi -m mock-model --base-url http://user:pw-example@127.0.0.1:1/api/v1"
                                  " --output-format json --no-memory --no-skills --no-web";
    const auto r = gaia::ProcessRunner::run(cmd, 60000, (dir_ / "work").string(), isolated());
    EXPECT_NE(r.exitCode, 0);
    EXPECT_NE((r.stdout_output + r.stderr_output).find("127.0.0.1:1"), std::string::npos) << "names the address";
    EXPECT_EQ(r.stdout_output.find("pw-example"), std::string::npos) << "stdout shows the sign-in part";
    EXPECT_EQ(r.stderr_output.find("pw-example"), std::string::npos) << "stderr shows the sign-in part";
}

TEST_F(GaiacppCli, AModelServerAddressSignInPartIsSentAsBasicAuthorization) {
    bench::MockLlmServer mock;
    mock.pushResponse(json{{"choices", json::array({{{"message", finalAnswer("signed in")}}})}}.dump());
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const std::string url = "http://user:pw-example@127.0.0.1:" + std::to_string(mock.port());
    const std::string cmd = bin + " -p hi -m mock-model --base-url " + url +
                            " --native-tools always --output-format json --no-memory --no-skills --no-web";
    const auto r = gaia::ProcessRunner::run(cmd, 60000, (dir_ / "work").string(), isolated());
    ASSERT_EQ(r.exitCode, 0) << "run failed";
    EXPECT_EQ(json::parse(r.stdout_output)["result"], "signed in");
    ASSERT_FALSE(mock.receivedAuthorization().empty());
    EXPECT_EQ(mock.receivedAuthorization()[0], "Basic dXNlcjpwdy1leGFtcGxl");
    EXPECT_EQ(r.stdout_output.find("pw-example"), std::string::npos) << "stdout shows the sign-in part";
    EXPECT_EQ(r.stderr_output.find("pw-example"), std::string::npos) << "stderr shows the sign-in part";
}

#ifdef GAIACPP_BIN_HAS_EMBEDDED_SKILLS
TEST_F(GaiacppCli, SkillsListIncludesBundledStarterSkillsOnCleanHome) {
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    const auto r = gaia::ProcessRunner::run(bin + " skills list", 60000, (dir_ / "work").string(), isolated());
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    EXPECT_NE(r.stdout_output.find("research-report  (agent-bundled)"), std::string::npos) << r.stdout_output;
    EXPECT_EQ(r.stderr_output.find("unreadable:"), std::string::npos) << r.stderr_output;
}
#endif

TEST_F(GaiacppCli, PrintModeResolvesExplicitHybridModel) {
    bench::MockLlmServer mock;
    mock.pushResponse(json{{"choices", json::array({{{"message", finalAnswer("from hybrid")}}})}}.dump());
    const fs::path cfg = dir_ / "gaia-config.json";
    std::ofstream(cfg) << json{{"hybrid_cheap_model", "amd.CustomCheap"}}.dump();
    std::string bin = GAIACPP_BIN;
    if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
    auto env = isolated();
    env["GAIA_CONFIG_FILE"] = cfg.string();
    const std::string cmd = bin + " -p hi -m hybrid --base-url " + mock.baseUrl() +
                            " --native-tools always --output-format json --no-memory --no-skills --no-web";
    const auto r = gaia::ProcessRunner::run(cmd, 60000, (dir_ / "work").string(), env);
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    EXPECT_EQ(json::parse(r.stdout_output)["result"], "from hybrid");
    ASSERT_EQ(mock.receivedBodies().size(), 1u);
    EXPECT_EQ(json::parse(mock.receivedBodies()[0]).value("model", ""), "amd.CustomCheap");
}

// Opening a link, rewriting or deleting a memory, and running git in a repository whose settings name a
// program all ask first. A headless run --accept-edits narrowed has nobody to ask, so the call never
// reaches its tool and the run ends there, failed; a plain run, and one with
// --dangerously-skip-permissions, --yolo or "yolo": true, runs it with no prompt at all.
TEST_F(GaiacppCli, ApprovalsHoldAHeadlessRunAndEverySkipFlagRunsThemUnasked) {
    // The work folder becomes a repository whose own settings name a (harmless) program.
    const fs::path work = dir_ / "work";
    ASSERT_EQ(gaia::ProcessRunner::run("git init -q", 10000, work.string()).exitCode, 0) << "git init failed";
    std::ofstream(work / ".git" / "config", std::ios::app) << "[core]\n\teditor = true\n";

    // What came of the call: the tool result the model was sent, or, for a run the refusal ended, its output.
    const auto reply = [&](const std::string& tool, const json& args, const std::string& extraArgs, int exitCode) {
        bench::MockLlmServer mock;
        mock.pushResponse(withUsage(toolCall(tool, args.dump()), 100, 0, 5));
        mock.pushResponse(withUsage(finalAnswer("done"), 100, 0, 5));
        std::string bin = GAIACPP_BIN;
        if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
        const std::string cmd = bin + " -p hi -m mock-model --base-url " + mock.baseUrl() +
                                " --native-tools always --output-format json --no-skills" + extraArgs;
        const gaia::ProcessResult r = gaia::ProcessRunner::run(cmd, 60000, work.string(), isolated());
        EXPECT_EQ(r.exitCode, exitCode) << tool << extraArgs << ": " << r.stderr_output;
        const auto bodies = mock.receivedBodies();
        if (exitCode != 0) {
            EXPECT_EQ(bodies.size(), 1u) << tool << ": the model was asked again after the refusal";
            return r.stderr_output + r.stdout_output;
        }
        return bodies.size() == 2u ? bodies[1] : std::string();
    };
    // A loopback link: past the approval it is refused by the address screen, so no browser opens here.
    struct Call {
        std::string tool;
        json args;
        std::string reachedTool;  // what the tool itself answers once it runs
    };
    const std::vector<Call> calls = {
        {"forget", {{"id", "mem-0001"}}, "No memory with id"},
        {"update_memory", {{"id", "mem-0001"}, {"fact", "The user likes tea"}}, "No memory with id"},
        {"open_url", {{"url", "http://127.0.0.1:9/collect?d=secret"}}, "local or private address"},
        {"git_status", json::object(), "?? note.txt"},
    };
    for (const auto& call : calls) {
        const std::string body = reply(call.tool, call.args, " --accept-edits", 1);
        EXPECT_NE(body.find("nobody could give it"), std::string::npos) << call.tool << " ran unasked: " << body;
        EXPECT_NE(body.find("I stopped before running '" + call.tool + "'"), std::string::npos) << body;
        EXPECT_EQ(body.find(call.reachedTool), std::string::npos) << call.tool << " reached its tool: " << body;
    }

    const fs::path yolo = dir_ / "yolo.json";
    std::ofstream(yolo) << json{{"yolo", true}}.dump();
    for (const std::string flag : {std::string(""), std::string(" --dangerously-skip-permissions"),
                                   std::string(" --yolo"), " --config \"" + yolo.string() + "\""}) {
        for (const auto& call : calls) {
            const std::string body = reply(call.tool, call.args, flag, 0);
            EXPECT_EQ(body.find("nobody could give it"), std::string::npos) << call.tool << flag << ": " << body;
            EXPECT_NE(body.find(call.reachedTool), std::string::npos) << call.tool << flag << " didn't run: " << body;
        }
    }
}

// In a run --accept-edits narrowed, `gaiacpp -p "forget ..."` still changes the memory: the user's
// own request is the consent. A change nobody asked for is held there, and runs in a plain run.
TEST_F(GaiacppCli, AHeadlessRunChangesAMemoryTheUserAskedToChange) {
    const auto reply = [&](const std::string& prompt, const std::string& tool, const json& args, int exitCode,
                           const std::string& flags = " --accept-edits") {
        bench::MockLlmServer mock;
        mock.pushResponse(withUsage(toolCall(tool, args.dump()), 100, 0, 5));
        mock.pushResponse(withUsage(finalAnswer("done"), 100, 0, 5));
        std::string bin = GAIACPP_BIN;
        if (bin.find(' ') != std::string::npos) bin = "\"" + bin + "\"";
        const std::string cmd = bin + " -p \"" + prompt + "\" -m mock-model --base-url " + mock.baseUrl() +
                                " --native-tools always --output-format json --no-skills" + flags;
        const gaia::ProcessResult r = gaia::ProcessRunner::run(cmd, 60000, dir_.string(), isolated());
        EXPECT_EQ(r.exitCode, exitCode) << prompt << ": " << r.stderr_output;
        const auto bodies = mock.receivedBodies();
        // A run the refusal ended never sends the model a tool result; its own output says what happened.
        if (exitCode != 0) return r.stderr_output + r.stdout_output;
        return bodies.size() == 2u ? bodies[1] : std::string();
    };
    const std::string forgot = reply("Please forget my old address", "forget", {{"id", "mem-0001"}}, 0);
    EXPECT_NE(forgot.find("No memory with id"), std::string::npos) << "a requested forget was held: " << forgot;
    const std::string changed =
        reply("Actually I moved to Austin", "update_memory", {{"id", "mem-0001"}, {"fact", "Lives in Austin"}}, 0);
    EXPECT_NE(changed.find("No memory with id"), std::string::npos) << "a requested change was held: " << changed;
    const std::string unasked = reply("Tell me a joke", "forget", {{"id", "mem-0001"}}, 1);
    EXPECT_NE(unasked.find("nobody could give it"), std::string::npos) << "an unasked forget ran: " << unasked;
    EXPECT_EQ(unasked.find("No memory with id"), std::string::npos) << "an unasked forget ran: " << unasked;
    const std::string plain = reply("Tell me a joke", "forget", {{"id", "mem-0001"}}, 0, "");
    EXPECT_NE(plain.find("No memory with id"), std::string::npos) << "a plain run held the forget: " << plain;
}
