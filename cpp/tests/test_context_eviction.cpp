// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Old tool results leave the request before the window fills, measured
// against the loaded window, and stay readable through read_tool_output.

#include <gtest/gtest.h>

#include <gaia/agent.h>
#include <gaia/context_eviction.h>
#include <gaia/tool_registry.h>

#include <algorithm>
#include <deque>
#include <filesystem>
#include <fstream>
#include <functional>
#include <memory>
#include <chrono>
#include <stdexcept>
#include <string>
#include <vector>

#include "support/env.h"
#include "support/mock_llm_server.h"
#include "support/unique_temp.h"

using namespace gaia;

namespace {

constexpr const char* kEnvVars[] = {"GAIA_CONTEXT_EVICTION", "GAIA_EVICT_THRESHOLD", "GAIA_EVICT_KEEP",
                                    "GAIA_EVICT_MIN_BATCH"};

struct CleanEvictionEnv {
    std::deque<testsupport::EnvGuard> guards;  // not copyable, so never reallocated
    CleanEvictionEnv() {
        for (const char* name : kEnvVars) {
            guards.emplace_back(name);
            testsupport::unsetEnv(name);
        }
    }
};

std::string secretOf(int n) { return "SECRET-" + std::to_string(n * 7919); }

std::string fileText(int n) {
    std::string head = "file" + std::to_string(n) + ".py holds " + secretOf(n) + "\n";
    return head + std::string(6000 - head.size(), 'y');
}

Message result(const std::string& id, const std::string& text) {
    Message m;
    m.role = MessageRole::TOOL;
    m.name = "read_file";
    m.toolCallId = id;
    m.content = text;
    return m;
}

// `count` results, each registered one step after the last, oldest first.
std::vector<Message> agedResults(ContextEvictor& evictor, int count, size_t chars) {
    std::vector<Message> messages;
    for (int step = 1; step <= count; ++step) {
        messages.push_back(result("c" + std::to_string(step), std::string(chars, 'z')));
        (void)evictor.select(messages, step + 1, 0, 1 << 30);
    }
    return messages;
}

}  // namespace

TEST(ContextEviction, LimitsAreSharesOfTheLoadedWindow) {
    const struct {
        int window;
        long threshold, minBatch, keep;
    } cases[] = {{32768, 16384, 4915, 8192}, {65536, 32768, 9830, 16384}, {131072, 65536, 19660, 32768}};
    for (const auto& c : cases) {
        const EvictionLimits l = evictionLimits(c.window);
        EXPECT_EQ(l.threshold, c.threshold) << c.window;
        EXPECT_EQ(l.minBatch, c.minBatch) << c.window;
        EXPECT_EQ(l.keepBudget, c.keep) << c.window;
    }
    const EvictionLimits explicitCounts = evictionLimits(32768, 500, 7);
    EXPECT_EQ(explicitCounts.threshold, 500);
    EXPECT_EQ(explicitCounts.minBatch, 7);
    EXPECT_EQ(explicitCounts.keepBudget, 250);  // half the threshold: it stands in for a window
}

TEST(ContextEviction, AnUnknownWindowFailsLoudly) {
    for (int window : {0, -1}) {
        try {
            evictionLimits(window);
            FAIL() << "no error for window " << window;
        } catch (const std::invalid_argument& e) {
            EXPECT_NE(std::string(e.what()).find("GAIA_EVICT_THRESHOLD"), std::string::npos);
        }
    }
}

TEST(ContextEviction, TheSamePromptEvictsOnASmallWindowOnly) {
    for (const auto& [window, fires] : {std::pair{32768, true}, {65536, false}, {131072, false}}) {
        ContextEvictor evictor(3, 0, 0);
        std::vector<Message> messages = agedResults(evictor, 8, 20000);
        EXPECT_EQ(!evictor.select(messages, 10, 20000, window).empty(), fires) << window;
    }
}

TEST(ContextEviction, TheLatestStepStaysWholePastTheKeepBudget) {
    ContextEvictor evictor(3, 0, 0);
    std::vector<Message> messages = agedResults(evictor, 3, 40000);
    // Budget 8192 tokens: the latest (~11K) stays anyway, both older ones go.
    EXPECT_EQ(evictor.select(messages, 4, 30000, 32768), (std::vector<size_t>{0, 1}));
}

TEST(ContextEviction, RecentStepsStayWholeWhileTheyFitTheKeepBudget) {
    ContextEvictor evictor(3, 0, 0);
    std::vector<Message> messages = agedResults(evictor, 8, 3600);
    // ~1000 tokens each fits the budget: the last three steps stay.
    EXPECT_EQ(evictor.select(messages, 9, 30000, 32768), (std::vector<size_t>{0, 1, 2, 3, 4}));
}

TEST(ContextEviction, WorkerAnswersAndStubsAreNeverChosenButAgedPagesAre) {
    ContextEvictor evictor(1, 10, 1);
    std::vector<Message> messages = {result("a", std::string(5000, 'p')), result("b", std::string(5000, 'q')),
                                     result("c", "[evicted: read_file; 5000 chars]"),
                                     result("d", std::string(5000, 'r'))};
    messages[0].name = "read_tool_output";
    messages[1].name = "delegate_task";
    (void)evictor.select(messages, 1, 0, 32768);
    EXPECT_EQ(evictor.select(messages, 5, 100, 32768), (std::vector<size_t>{0, 3}));
}

TEST(ContextEviction, AReusedCallIdDoesNotAgeTheNewerResult) {
    ContextEvictor evictor(1, 10, 1);
    std::vector<Message> messages = {result("call_0", std::string(5000, 'a'))};
    (void)evictor.select(messages, 2, 0, 32768);
    messages.push_back(result("call_0", std::string(5000, 'b')));
    EXPECT_EQ(evictor.select(messages, 7, 100, 32768), (std::vector<size_t>{0}));
}

TEST(ContextEviction, AutoIsOnLocallyAndByPriceWhenHosted) {
    EXPECT_TRUE(resolveContextEviction("auto", "Gemma-4-E4B-it-GGUF", false));
    EXPECT_TRUE(resolveContextEviction("auto", "fireworks.kimi-k3", true));
    EXPECT_TRUE(resolveContextEviction("auto", "fireworks.accounts/fireworks/routers/kimi-k3-fast", true));
    EXPECT_TRUE(resolveContextEviction("auto", "fireworks.minimax-m3", true));
    EXPECT_TRUE(resolveContextEviction("auto", "fireworks.nemotron-3-ultra-nvfp4", true));
    EXPECT_TRUE(resolveContextEviction("auto", "fireworks.qwen3p8-max", true));
    EXPECT_FALSE(resolveContextEviction("auto", "fireworks.hy4-flash", true));
    EXPECT_FALSE(resolveContextEviction("auto", "fireworks.deepseek-v4p1-flash", true));
    EXPECT_FALSE(resolveContextEviction("auto", "amd.DeepSeek-V4.1-Flash", true));
    EXPECT_TRUE(resolveContextEviction("on", "amd.DeepSeek-V4.1-Flash", true));
    EXPECT_FALSE(resolveContextEviction("off", "Gemma-4-E4B-it-GGUF", false));
    EXPECT_THROW(resolveContextEviction("sometimes", "x", false), std::invalid_argument);
}

TEST(ContextEviction, EnvCountsAreAbsoluteOverridesAndMalformedFails) {
    CleanEvictionEnv clean;
    testsupport::setEnv("GAIA_CONTEXT_EVICTION", "OFF");
    testsupport::setEnv("GAIA_EVICT_THRESHOLD", "900");
    testsupport::setEnv("GAIA_EVICT_KEEP", "2");
    testsupport::setEnv("GAIA_EVICT_MIN_BATCH", "11");
    AgentConfig cfg;
    applyContextEvictionEnv(cfg);
    EXPECT_EQ(cfg.contextEviction, "off");
    EXPECT_EQ(cfg.evictThresholdTokens, 900);
    EXPECT_EQ(cfg.evictKeepSteps, 2);
    EXPECT_EQ(cfg.evictMinBatchTokens, 11);

    for (const auto& [name, value] : {std::pair{"GAIA_EVICT_THRESHOLD", "lots"},
                                      {"GAIA_EVICT_KEEP", "0"},
                                      {"GAIA_EVICT_MIN_BATCH", "-1"},
                                      {"GAIA_CONTEXT_EVICTION", "maybe"}}) {
        CleanEvictionEnv fresh;
        testsupport::setEnv(name, value);
        AgentConfig bad;
        try {
            applyContextEvictionEnv(bad);
            FAIL() << name << "=" << value << " was accepted";
        } catch (const std::invalid_argument& e) {
            EXPECT_NE(std::string(e.what()).find(name), std::string::npos) << e.what();
        }
    }
}

// ---- A whole turn on a 16K window ----

namespace {

class FileAgent : public Agent {
public:
    using Agent::Agent;
    void initForTest() { init(); }

protected:
    void registerTools() override {
        toolRegistry().registerTool(
            "read_file", "Read a file",
            [](const json& args) -> json { return fileText(args.value("n", 0)); },
            {{"n", ToolParamType::INTEGER, true, "Which file"}});
    }
    std::string getSystemPrompt() const override { return "test"; }
};

// The small-model load of issue 10243: instructions plus tools under about 2,500 tokens,
// at the 3.6 chars a token estimateTokens() uses.
class SmallModelFileAgent : public FileAgent {
public:
    using FileAgent::FileAgent;
    static constexpr size_t kPromptChars = 9000;
    std::string getSystemPrompt() const override { return std::string(kPromptChars, 'i'); }
};

std::string callTool(const std::string& id, const std::string& name, const json& args) {
    return json{{"choices",
                 json::array({{{"message",
                                {{"role", "assistant"},
                                 {"content", nullptr},
                                 {"tool_calls", json::array({{{"id", id},
                                                              {"type", "function"},
                                                              {"function", {{"name", name}, {"arguments", args.dump()}}}}})}}}}})}}
        .dump();
}

std::string answerWith(const std::string& text) {
    return json{{"choices", json::array({{{"message", {{"role", "assistant"}, {"content", text}}}}})}}.dump();
}

std::vector<std::string> toolTexts(const json& messages) {
    std::vector<std::string> out;
    for (const auto& m : messages) {
        if (m.value("role", "") == "tool" && m["content"].is_string()) out.push_back(m["content"]);
    }
    return out;
}

}  // namespace

TEST(ContextEviction, ASixteenKWindowNeverOverflowsAndAnEvictedFactReadsBack) {
    CleanEvictionEnv clean;
    constexpr int kWindow = 16384;
    constexpr int kReads = 20;
    bench::MockLlmServer mock;
    for (int n = 1; n <= kReads; ++n) mock.pushResponse(callTool("r" + std::to_string(n), "read_file", {{"n", n}}));
    // The first eviction parks file 1 first, as output 1.
    mock.pushResponse(callTool("recall", "read_tool_output", {{"output_id", 1}}));
    mock.pushResponse(answerWith("file1.py holds " + secretOf(1)));

    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "Gemma-4-E4B-it-GGUF";
    cfg.contextSize = kWindow;
    cfg.maxSteps = kReads + 5;
    cfg.silentMode = true;
    cfg.streaming = false;
    cfg.llmRetries = 0;
    cfg.maxToolResultChars = 20000;  // whole results, so only eviction keeps the request small
    FileAgent agent(cfg);
    agent.initForTest();
    const json r = agent.processQuery("read every file, then tell me file1's secret");
    ASSERT_EQ(r.value("status", ""), "success") << r.dump().substr(0, 2000);
    EXPECT_NE(r.value("result", "").find(secretOf(1)), std::string::npos);

    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), static_cast<size_t>(kReads + 2));
    for (size_t i = 0; i < bodies.size(); ++i) {
        // Three bytes a token leans high, so this bounds the real count.
        EXPECT_LT(bodies[i].size() / 3, static_cast<size_t>(kWindow)) << "request " << i + 1;
    }
    // Each request carries the newest output whole.
    for (int n = 1; n < kReads; ++n) {
        const auto texts = toolTexts(json::parse(bodies[n])["messages"]);
        ASSERT_FALSE(texts.empty());
        EXPECT_NE(texts.back().find(fileText(n)), std::string::npos) << "request " << n + 1;
    }
    // By the recall, file 1's text is gone from the request, but its stub names it.
    const auto beforeRecall = toolTexts(json::parse(bodies[kReads])["messages"]);
    EXPECT_EQ(beforeRecall.front().rfind("[evicted: read_file", 0), 0u) << beforeRecall.front();
    EXPECT_NE(beforeRecall.front().find("read_tool_output(output_id=1)"), std::string::npos);
    EXPECT_EQ(bodies[kReads].find(fileText(1)), std::string::npos);
    // The stub must not retain answer-bearing lines: a model must re-read the archived output.
    EXPECT_EQ(beforeRecall.front().find(secretOf(1)), std::string::npos) << beforeRecall.front();
    // read_tool_output returns it verbatim.
    const auto afterRecall = toolTexts(json::parse(bodies[kReads + 1])["messages"]);
    EXPECT_NE(afterRecall.back().find(secretOf(1)), std::string::npos) << afterRecall.back().substr(0, 300);
    // Saved history keeps results whole: an output id means nothing to a resumed process.
    for (const Message& m : agent.history()) {
        EXPECT_EQ(m.content.find("[evicted: "), std::string::npos) << m.content.substr(0, 200);
    }
}

TEST(ContextEviction, AReusedCallIdKeepsTheOriginalArgumentsOnEachEvictionNotice) {
    CleanEvictionEnv clean;
    bench::MockLlmServer mock;
    for (int n = 1; n <= 12; ++n) mock.pushResponse(callTool("reused", "read_file", {{"n", n}}));
    mock.pushResponse(answerWith("done"));
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "Gemma-4-E4B-it-GGUF";
    cfg.nativeToolCalls = NativeToolCalls::Always;
    cfg.contextSize = 16384;
    cfg.silentMode = true;
    cfg.streaming = false;
    cfg.llmRetries = 0;
    cfg.maxToolResultChars = 20000;
    FileAgent agent(cfg);
    agent.initForTest();
    agent.processQuery("read twelve files");
    const auto texts = toolTexts(json::parse(mock.receivedBodies().back()).at("messages"));
    ASSERT_EQ(texts.size(), 12u);
    ASSERT_EQ(texts.front().find("[evicted: "), 0u);
    for (size_t i = 0; i < texts.size(); ++i) {
        if (texts[i].find("[evicted: ") != 0) continue;
        const std::string args = json{{"n", i + 1}}.dump();
        EXPECT_NE(texts[i].find("read_file " + args + ";"), std::string::npos) << texts[i];
    }
}

TEST(ContextEviction, TheTurnResultCountsTheClearedResultsOfThatTurnOnly) {
    CleanEvictionEnv clean;
    constexpr int kReads = 12;
    bench::MockLlmServer mock;
    for (int n = 1; n <= kReads; ++n) mock.pushResponse(callTool("r" + std::to_string(n), "read_file", {{"n", n}}));
    mock.pushResponse(answerWith("done"));
    mock.pushResponse(answerWith("still done"));
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "Gemma-4-E4B-it-GGUF";
    cfg.contextSize = 16384;
    cfg.maxSteps = kReads + 5;
    cfg.silentMode = true;
    cfg.streaming = false;
    cfg.llmRetries = 0;
    cfg.maxToolResultChars = 20000;
    FileAgent agent(cfg);
    agent.initForTest();
    long loggedResults = 0, loggedTokens = 0;
    agent.setStepLogger([&](const json& step) {
        if (step.value("kind", "") != "context_evict") return;
        loggedResults += step.value("evicted_results", 0L);
        loggedTokens += step.value("evicted_tokens_est", 0L);
    });
    const json r = agent.processQuery("read twelve files");
    ASSERT_EQ(r.value("status", ""), "success") << r.dump().substr(0, 2000);
    EXPECT_GT(r.value("cleared_tool_results", 0L), 0) << "twelve reads on a 16K window must clear some";
    EXPECT_EQ(r.value("cleared_tool_results", 0L), loggedResults) << "the result and the step log agree";
    EXPECT_EQ(r.value("cleared_tool_tokens", 0L), loggedTokens);
    EXPECT_GT(r.value("cleared_tool_tokens", 0L), 0);

    // The next turn may clear turn one's results again, which history keeps whole; it reports only its own.
    loggedResults = 0;
    loggedTokens = 0;
    const json next = agent.processQuery("anything else?");
    EXPECT_EQ(next.value("cleared_tool_results", -1L), loggedResults) << "the counts are the turn's own, not the chat's";
    EXPECT_EQ(next.value("cleared_tool_tokens", -1L), loggedTokens);
}

TEST(ContextEviction, ASmallModelLoadAt16KClearsSeveralWindowsOfReadsWithoutOverflowing) {
    CleanEvictionEnv clean;
    constexpr int kWindow = 16384;
    constexpr int kReads = 30;
    ASSERT_EQ(estimateTokens(std::string(SmallModelFileAgent::kPromptChars, 'i')), 2500);
    // Thirty reads at about 1,667 estimated tokens each: over three windows of tool output.
    ASSERT_GT(kReads * estimateTokens(fileText(1)), 3L * kWindow);
    bench::MockLlmServer mock;
    for (int n = 1; n <= kReads; ++n) mock.pushResponse(callTool("r" + std::to_string(n), "read_file", {{"n", n}}));
    mock.pushResponse(answerWith("done"));
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "Gemma-4-E4B-it-GGUF";
    cfg.contextSize = kWindow;
    cfg.maxSteps = kReads + 5;
    cfg.silentMode = true;
    cfg.streaming = false;
    cfg.llmRetries = 0;
    cfg.maxToolResultChars = 20000;
    SmallModelFileAgent agent(cfg);
    agent.initForTest();
    long loggedResults = 0, loggedTokens = 0;
    agent.setStepLogger([&](const json& step) {
        if (step.value("kind", "") != "context_evict") return;
        loggedResults += step.value("evicted_results", 0L);
        loggedTokens += step.value("evicted_tokens_est", 0L);
    });
    const json r = agent.processQuery("read thirty files");
    ASSERT_EQ(r.value("status", ""), "success") << r.dump().substr(0, 2000);
    EXPECT_EQ(r.value("result", "").find("no longer fits"), std::string::npos);
    EXPECT_GT(r.value("cleared_tool_results", 0L), 0);
    EXPECT_GE(r.value("cleared_tool_tokens", 0L), evictionLimits(kWindow).minBatch);
    EXPECT_EQ(r.value("cleared_tool_results", 0L), loggedResults);
    EXPECT_EQ(r.value("cleared_tool_tokens", 0L), loggedTokens);
    // No request ever needed the overflow retry: prompt estimate plus the reply reserve fits.
    const long reserve = cfg.replyTokenLimit();
    const auto bodies = mock.receivedBodies();
    for (size_t i = 0; i < bodies.size(); ++i) {
        EXPECT_LE(estimateTokens(bodies[i]) + reserve, kWindow) << "request " << i + 1;
    }
}

namespace {

// GAIA's config.json with only the user's context cap in it.
struct SavedCap {
    testsupport::EnvGuard file{"GAIA_CONFIG_FILE"};
    std::filesystem::path path =
        std::filesystem::temp_directory_path() / (testsupport::perProcess("gaia_saved_cap") + ".json");
    explicit SavedCap(const json& cap) {
        std::ofstream(path) << json{{"max_context_tokens", cap}}.dump();
        file.set(path.u8string());
    }
    ~SavedCap() {
        std::error_code ec;
        std::filesystem::remove(path, ec);
    }
};

const char* const kLoomEntry = R"({"model_name":"big-model","recipe":"loom","max_context_window":1048576})";
const char* const kLlamaEntry =
    R"({"model_name":"big-model","recipe":"llamacpp","recipe_options":{"ctx_size":262144}})";

struct LoadedTurn {
    long cleared = 0;
    int window = 0;  // the window clearing was measured against; 0 when nothing was cleared
    size_t largestRequest = 0;
};

// Fifteen 6,000-character reads on a model already loaded at the window `entry` reports.
LoadedTurn readsOnALoadedModel(const std::string& entry, int contextSize, bool usersServer = false) {
    constexpr int kReads = 15;
    bench::MockLlmServer mock;
    mock.setHealth(R"({"status":"ok","all_models_loaded":[)" + entry + "]}");
    for (int n = 1; n <= kReads; ++n) mock.pushResponse(callTool("r" + std::to_string(n), "read_file", {{"n", n}}));
    mock.pushResponse(answerWith("done"));
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "big-model";
    cfg.nativeToolCalls = NativeToolCalls::Always;
    cfg.contextSize = contextSize;
    cfg.usersServer = usersServer;
    cfg.maxTokensFromWindow = true;
    cfg.maxSteps = kReads + 5;
    cfg.silentMode = true;
    cfg.streaming = false;
    cfg.llmRetries = 0;
    FileAgent agent(cfg);
    agent.initForTest();
    LoadedTurn out;
    agent.setStepLogger([&](const json& step) {
        if (step.value("kind", "") == "context_evict") out.window = step.value("window", 0);
    });
    const json r = agent.processQuery("read every file");
    EXPECT_EQ(r.value("status", ""), "success") << r.dump().substr(0, 500);
    out.cleared = r.value("cleared_tool_results", 0L);
    for (const std::string& body : mock.receivedBodies()) out.largestRequest = (std::max)(out.largestRequest, body.size());
    return out;
}

}  // namespace

TEST(ContextEviction, TheSavedCapHoldsOnAModelAlreadyLoadedWithALargerWindow) {
    CleanEvictionEnv clean;
    SavedCap cap(16384);
    for (const char* entry : {kLoomEntry, kLlamaEntry}) {
        for (const bool usersServer : {false, true}) {
            const LoadedTurn t = readsOnALoadedModel(entry, 16384, usersServer);
            EXPECT_GT(t.cleared, 0) << entry << " usersServer=" << usersServer;
            EXPECT_EQ(t.window, 16384) << entry << " usersServer=" << usersServer;
            EXPECT_LT(t.largestRequest / 3, 16384u) << entry << " usersServer=" << usersServer;
        }
    }
}

TEST(ContextEviction, ALargerWindowChosenForTheRunWinsOverTheSavedCap) {
    CleanEvictionEnv clean;
    SavedCap cap(8192);
    EXPECT_EQ(readsOnALoadedModel(kLoomEntry, 32768).window, 32768);
    EXPECT_EQ(readsOnALoadedModel(kLoomEntry, 32768, /*usersServer=*/true).window, 32768);
}

TEST(ContextEviction, WithNoCapTheLoadedWindowIsUsedInFull) {
    CleanEvictionEnv clean;
    SavedCap none(0);
    EXPECT_EQ(readsOnALoadedModel(kLoomEntry, 16384).cleared, 0);
    EXPECT_EQ(readsOnALoadedModel(kLlamaEntry, 16384, /*usersServer=*/true).cleared, 0);
}

TEST(ContextEviction, ACapThatCannotBeReadDoesNotStopTheTurn) {
    CleanEvictionEnv clean;
    SavedCap bad("lots");
    EXPECT_EQ(readsOnALoadedModel(kLoomEntry, 16384).cleared, 0) << "a run that named its model and server still runs";
}

TEST(ContextEviction, OffSendsEveryResultWhole) {
    CleanEvictionEnv clean;
    testsupport::setEnv("GAIA_CONTEXT_EVICTION", "off");
    bench::MockLlmServer mock;
    for (int n = 1; n <= 6; ++n) mock.pushResponse(callTool("r" + std::to_string(n), "read_file", {{"n", n}}));
    mock.pushResponse(answerWith("done"));
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "Gemma-4-E4B-it-GGUF";
    cfg.contextSize = 16384;
    cfg.silentMode = true;
    cfg.streaming = false;
    cfg.llmRetries = 0;
    cfg.maxToolResultChars = 20000;
    FileAgent agent(cfg);
    agent.initForTest();
    const json r = agent.processQuery("read six files");
    EXPECT_EQ(r.value("cleared_tool_results", -1L), 0);
    EXPECT_EQ(r.value("cleared_tool_tokens", -1L), 0);
    const auto last = toolTexts(json::parse(mock.receivedBodies().back())["messages"]);
    ASSERT_EQ(last.size(), 6u);
    for (const auto& t : last) EXPECT_EQ(t.rfind("[evicted:", 0), std::string::npos);
}

// ---- A hosted model whose cached input is too cheap to clear early ----

TEST(ContextEviction, ResultsStayUntilTheRequestNoLongerFitsThenLeaveInOneBatch) {
    ContextEvictor evictor(3, 0, 0);
    // About 1,000 tokens each, the last from the newest step.
    std::vector<Message> messages = agedResults(evictor, 10, 3600);
    EXPECT_TRUE(evictor.selectToFit(messages, 11, 24000, 24000).empty());
    // Down to half the room, 800 tokens freed at a time, the oldest first.
    EXPECT_EQ(evictor.selectToFit(messages, 11, 14001, 14000), (std::vector<size_t>{0, 1, 2, 3, 4, 5, 6, 7, 8}));
    EXPECT_EQ(evictor.selectToFit(messages, 11, 10001, 10000).size(), 7u);
}

TEST(ContextEviction, ANewestStepTooLargeByItselfKeepsItsLastResults) {
    ContextEvictor evictor(3, 0, 0);
    std::vector<Message> messages;
    for (int i = 0; i < 5; ++i) messages.push_back(result("c" + std::to_string(i), std::string(7200, 'z')));
    // One step's five results: only as many leave as it takes to fit.
    EXPECT_EQ(evictor.selectToFit(messages, 2, 14000, 11000), (std::vector<size_t>{0, 1}));
    // The last one stays even when that is not enough, or the step would have shown nothing.
    EXPECT_EQ(evictor.selectToFit(messages, 2, 90000, 11000), (std::vector<size_t>{0, 1, 2, 3}));
}

TEST(ContextEviction, TheRoomKeepsTheReplyButNeverLessThanHalfTheWindow) {
    EXPECT_EQ(requestRoom(32768, 8192), 24576);
    EXPECT_EQ(requestRoom(32768, 131072), 16384);
    EXPECT_EQ(requestRoom(32768, 0), 32768);
}

namespace {

constexpr const char* kCheapCacheModel = "fireworks.deepseek-v4p1-flash";

struct WarningCapture : SilentConsole {
    std::vector<std::string> keys;
    std::vector<json> params;
    std::string text;
    void printKeyedWarning(const std::string& message, const std::string& key, const json& p) override {
        text = message;
        keys.push_back(key);
        params.push_back(p);
    }
};

struct HostedChat {
    bench::MockLlmServer mock;
    AgentConfig cfg;
    std::vector<int> batches;  // how many results left at each clearing
    std::vector<json> meter;   // what the context meter was told
    std::vector<json> overCap;  // steps whose request was still over the room after clearing
    WarningCapture* warnings = nullptr;
    std::shared_ptr<int> asked = std::make_shared<int>(0);
    std::unique_ptr<FileAgent> agent;

    // Each reply asks for `perStep` files until `reads` were asked for; usage is counted from the request.
    HostedChat(int reads, int perStep = 1) {
        mock.setResponder([asked = asked, reads, perStep](const std::string& body) {
            json calls = json::array();
            // After the first request, only the ask for a closing answer ends in a user message.
            const bool closing = *asked > 0 && json::parse(body)["messages"].back().value("role", "") == "user";
            for (int i = 0; i < perStep && *asked < reads && !closing; ++i) {
                const int n = ++*asked;
                calls.push_back({{"id", "r" + std::to_string(n)},
                                 {"type", "function"},
                                 {"function", {{"name", "read_file"}, {"arguments", json{{"n", n}}.dump()}}}});
            }
            json message = {{"role", "assistant"}, {"content", calls.empty() ? json("done") : json(nullptr)}};
            if (!calls.empty()) message["tool_calls"] = calls;
            return json{{"choices", json::array({{{"message", message}}})},
                        {"usage", {{"prompt_tokens", estimateTokens(body)}, {"completion_tokens", 20}}}}
                .dump();
        });
        cfg.baseUrl = mock.baseUrl();
        cfg.modelId = kCheapCacheModel;
        cfg.nativeToolCalls = NativeToolCalls::Always;
        cfg.contextSize = 16384;
        cfg.maxSteps = 60;
        cfg.silentMode = true;
        cfg.streaming = false;
        cfg.llmRetries = 0;
        cfg.maxToolResultChars = 20000;
    }
    json ask(const std::string& text) {
        if (!agent) {
            agent = std::make_unique<FileAgent>(cfg);
            agent->initForTest();
            agent->setContextCallback([this](const json& usage) { meter.push_back(usage); });
            auto capture = std::make_unique<WarningCapture>();
            warnings = capture.get();
            agent->setOutputHandler(std::move(capture));
            agent->setStepLogger([this](const json& step) {
                if (step.value("kind", "") == "context_evict") batches.push_back(step.value("evicted_results", 0));
                if (step.value("kind", "") == "context_over_cap") overCap.push_back(step);
            });
        }
        *asked = 0;
        const json r = agent->processQuery(text);
        EXPECT_NE(r.value("status", ""), "error") << r.dump().substr(0, 1000);
        return r;
    }
    void expectEveryRequestFits(int window) {
        const auto bodies = mock.receivedBodies();
        for (size_t i = 0; i < bodies.size(); ++i) {
            EXPECT_LE(estimateTokens(bodies[i]) + cfg.replyTokenLimit(), window) << "request " << i + 1;
        }
    }
};

}  // namespace

TEST(ContextEviction, ACappedCheapCacheModelClearsLateAndNeverPassesTheCap) {
    CleanEvictionEnv clean;
    SavedCap cap(16384);
    HostedChat chat(20);
    const json r = chat.ask("read every file");
    chat.expectEveryRequestFits(16384);
    EXPECT_GT(r.value("cleared_tool_results", 0L), 0);
    // Late: past the half window where early clearing starts. In batches: not a cache break a step.
    long largest = 0;
    for (const std::string& body : chat.mock.receivedBodies()) largest = (std::max)(largest, estimateTokens(body));
    EXPECT_GT(largest, 16384 / 2);
    ASSERT_FALSE(chat.batches.empty());
    EXPECT_LE(chat.batches.size(), 6u);
    for (const int n : chat.batches) EXPECT_GE(n, 2);
    ASSERT_FALSE(chat.meter.empty());
    for (const json& m : chat.meter) {
        EXPECT_EQ(m.value("window", 0), 16384);
        EXPECT_LT(m.value("used", 1 << 30), 16384);
    }
    for (const Message& m : chat.agent->history()) EXPECT_EQ(m.content.find("[evicted: "), std::string::npos);
}

TEST(ContextEviction, AnUncappedCheapCacheModelSendsEveryResultWholeWhateverTheEarlyLimits) {
    CleanEvictionEnv clean;
    SavedCap none(0);
    testsupport::setEnv("GAIA_EVICT_THRESHOLD", "100");
    testsupport::setEnv("GAIA_EVICT_MIN_BATCH", "1");
    HostedChat chat(20);
    EXPECT_EQ(chat.ask("read every file").value("cleared_tool_results", -1L), 0);
    // Each request only adds to the one before, so the whole prefix stays cached.
    const auto bodies = chat.mock.receivedBodies();
    for (size_t i = 1; i < bodies.size(); ++i) {
        const json before = json::parse(bodies[i - 1])["messages"], after = json::parse(bodies[i])["messages"];
        ASSERT_GT(after.size(), before.size());
        for (size_t m = 0; m < before.size(); ++m) ASSERT_EQ(before[m], after[m]) << "request " << i + 1;
    }
}

TEST(ContextEviction, ACappedStepOfManyLargeResultsStillFits) {
    CleanEvictionEnv clean;
    SavedCap cap(16384);
    HostedChat chat(10, 10);
    (void)chat.ask("read every file at once");
    chat.expectEveryRequestFits(16384);
    const auto texts = toolTexts(json::parse(chat.mock.receivedBodies().at(1))["messages"]);
    ASSERT_EQ(texts.size(), 10u);
    EXPECT_EQ(texts.front().rfind("[evicted: read_file", 0), 0u) << texts.front().substr(0, 200);
    EXPECT_NE(texts.back().find(fileText(10)), std::string::npos);
}

TEST(ContextEviction, ACappedChatWhoseHistoryPassesTheWindowFitsFromItsFirstRequest) {
    CleanEvictionEnv clean;
    SavedCap cap(16384);
    HostedChat chat(12);
    (void)chat.ask("read every file");
    (void)chat.ask("read them again");
    chat.expectEveryRequestFits(16384);
}

TEST(ContextEviction, TheClosingAnswerOfACappedTurnFitsToo) {
    for (int steps = 4; steps <= 7; ++steps) {
        CleanEvictionEnv clean;
        SavedCap cap(16384);
        HostedChat chat(20);
        chat.cfg.maxSteps = steps;
        EXPECT_EQ(chat.ask("read every file").value("stop_reason", ""), "step_limit");
        chat.expectEveryRequestFits(16384);
    }
}

TEST(ContextEviction, ARequestClearingCannotFitIsSentWithOneWarningNamingTheCap) {
    CleanEvictionEnv clean;
    SavedCap cap(16384);
    HostedChat chat(3);
    // About 11K tokens of question alone, past the 8K room beside the reply; nothing in it can be cleared.
    (void)chat.ask(std::string(40000, 'q'));
    EXPECT_EQ(chat.mock.receivedBodies().size(), 4u);
    ASSERT_EQ(chat.overCap.size(), 4u);
    for (const json& step : chat.overCap) {
        EXPECT_GT(step.value("request_tokens_est", 0L), step.value("room", 1L << 30));
        EXPECT_EQ(step.value("window", 0), 16384);
    }
    ASSERT_EQ(chat.warnings->keys, std::vector<std::string>{"chat.contextOverCap"});
    // This is already the first message. Starting a new chat cannot make it fit.
    EXPECT_NE(chat.warnings->text.find("shorter message"), std::string::npos) << chat.warnings->text;
    EXPECT_EQ(chat.warnings->text.find("new chat"), std::string::npos) << chat.warnings->text;
    EXPECT_EQ(chat.warnings->text.find("older tool results"), std::string::npos) << chat.warnings->text;
    const json& p = chat.warnings->params.front();
    EXPECT_EQ(p.value("window", ""), "16384");
    EXPECT_EQ(p.value("room", ""), std::to_string(chat.overCap.front().value("room", 0L)));
    EXPECT_EQ(p.value("size", ""), std::to_string(chat.overCap.front().value("request_tokens_est", 0L)));
}

TEST(ContextEviction, NoOverCapWarningWhenClearingFitsTheRequest) {
    CleanEvictionEnv clean;
    SavedCap cap(16384);
    HostedChat chat(20);
    EXPECT_GT(chat.ask("read every file").value("cleared_tool_results", 0L), 0);
    EXPECT_TRUE(chat.overCap.empty());
    EXPECT_TRUE(chat.warnings->keys.empty());
}

namespace {

// A local model at 16K clears early; `reads` file reads, then an answer.
struct LocalChat {
    bench::MockLlmServer mock;
    std::vector<json> overCap;
    WarningCapture* warnings = nullptr;
    std::unique_ptr<FileAgent> agent;
    json ask(const std::string& text, int reads) {
        for (int n = 1; n <= reads; ++n) mock.pushResponse(callTool("r" + std::to_string(n), "read_file", {{"n", n}}));
        mock.pushResponse(answerWith("done"));
        open(reads + 5);
        return agent->processQuery(text);
    }
    void open(int maxSteps, const std::function<void(AgentConfig&)>& tweak = nullptr) {
        AgentConfig cfg;
        cfg.baseUrl = mock.baseUrl();
        cfg.modelId = "Gemma-4-E4B-it-GGUF";
        cfg.contextSize = 16384;
        cfg.maxSteps = maxSteps;
        cfg.silentMode = true;
        cfg.streaming = false;
        cfg.llmRetries = 0;
        cfg.maxToolResultChars = 20000;
        if (tweak) tweak(cfg);
        agent = std::make_unique<FileAgent>(cfg);
        agent->initForTest();
        auto capture = std::make_unique<WarningCapture>();
        warnings = capture.get();
        agent->setOutputHandler(std::move(capture));
        agent->setStepLogger([this](const json& step) {
            if (step.value("kind", "") == "context_over_cap") overCap.push_back(step);
        });
    }
};

}  // namespace

TEST(ContextEviction, AnEarlyClearingRequestStillOverTheRoomWarnsOnce) {
    CleanEvictionEnv clean;
    LocalChat chat;
    // About 11K tokens of question alone, past the 8K room beside the reply; nothing in it can be cleared.
    (void)chat.ask(std::string(40000, 'q'), 3);
    EXPECT_EQ(chat.mock.receivedBodies().size(), 4u);
    ASSERT_EQ(chat.overCap.size(), 4u);
    for (const json& step : chat.overCap) {
        EXPECT_GT(step.value("request_tokens_est", 0L), step.value("room", 1L << 30));
        EXPECT_EQ(step.value("window", 0), 16384);
    }
    ASSERT_EQ(chat.warnings->keys, std::vector<std::string>{"chat.contextOverCap"});
    EXPECT_EQ(chat.warnings->params.front().value("window", ""), "16384");
}

TEST(ContextEviction, AnEarlyClearingTurnThatFitsDoesNotWarn) {
    CleanEvictionEnv clean;
    LocalChat chat;
    EXPECT_GT(chat.ask("read every file", 20).value("cleared_tool_results", 0L), 0);
    EXPECT_TRUE(chat.overCap.empty());
    EXPECT_TRUE(chat.warnings->keys.empty());
}

// Trimming older turns keeps a long chat inside the window and says so itself when it drops any.
TEST(ContextEviction, ALongLocalChatWhoseOldTurnsAreTrimmedShowsNoOverCapWarning) {
    for (const bool summaries : {false, true}) {
        for (const bool counts : {false, true}) {
            SCOPED_TRACE(std::string(summaries ? "summaries" : "dropped") + (counts ? ", counted" : ", guessed"));
            CleanEvictionEnv clean;
            LocalChat chat;
            chat.mock.setResponder([counts](const std::string& body) {
                json reply = json::parse(answerWith("noted"));
                if (counts) reply["usage"] = {{"prompt_tokens", estimateTokens(body)}, {"completion_tokens", 5}};
                return reply.dump();
            });
            chat.open(5, [summaries](AgentConfig& cfg) {
                cfg.historyCompaction = summaries;
                cfg.maxHistoryMessages = 0;
            });
            (void)chat.agent->processQuery("My locker code is 4719.");
            for (int i = 1; i <= 30; ++i) {
                (void)chat.agent->processQuery("Part " + std::to_string(i) + ": " + std::string(6000, 'n'));
            }
            EXPECT_LT(chat.agent->history().size(), 40u) << "older turns had to go, or this proves nothing";
            EXPECT_TRUE(chat.overCap.empty()) << chat.overCap.front().dump();
            EXPECT_TRUE(chat.warnings->keys.empty());

            // A message the window can't hold is still called out, whatever came before it.
            (void)chat.agent->processQuery(std::string(60000, 'q'));
            EXPECT_EQ(chat.overCap.size(), 1u);
            EXPECT_EQ(chat.warnings->keys, std::vector<std::string>{"chat.contextOverCap"});
        }
    }
}

TEST(ContextEviction, OffStaysOffOnACappedCheapCacheModel) {
    CleanEvictionEnv clean;
    SavedCap cap(16384);
    testsupport::setEnv("GAIA_CONTEXT_EVICTION", "off");
    HostedChat chat(12);
    EXPECT_EQ(chat.ask("read every file").value("cleared_tool_results", -1L), 0);
}

TEST(ContextEviction, TheBatchShareIs15PercentAtEveryWindow) {
    // A bigger batch at 16K formed too late next to the small-model load and the reply reserve.
    EXPECT_EQ(evictionLimits(8192).minBatch, 1228);
    EXPECT_EQ(evictionLimits(16384).minBatch, 2457);
    EXPECT_EQ(evictionLimits(16385).minBatch, 2457);
    EXPECT_EQ(evictionLimits(16384, 0, 9).minBatch, 9);
}

namespace {

class PathAgent : public Agent {
public:
    using Agent::Agent;
    void initForTest() { init(); }

protected:
    void registerTools() override {
        toolRegistry().registerTool(
            "read_path", "Read a file by path",
            [](const json& args) -> json {
                std::ifstream in(std::filesystem::u8path(args.value("path", "")), std::ios::binary);
                return std::string(std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>());
            },
            {{"path", ToolParamType::STRING, true, "The file"}});
        toolRegistry().registerTool(
            "append_path", "Append a line to a file",
            [](const json& args) -> json {
                std::ofstream(std::filesystem::u8path(args.value("path", "")), std::ios::binary | std::ios::app)
                    << "one more line\n";
                return std::string("appended");
            },
            {{"path", ToolParamType::STRING, true, "The file"}});
    }
    std::string getSystemPrompt() const override { return "test"; }
};

enum class ReadProtocol { Native, ReusedId, Prompt };

// Reads eight real files on a 16K window, lets `between` change the first one, then reads output 1 back.
// With `appendFirst`, the agent itself edits the first file right after reading it, before any eviction.
json recallAfter(const std::function<void(const std::filesystem::path&)>& between, bool appendFirst = false,
                 int resultLimit = 20000, ReadProtocol protocol = ReadProtocol::Native, bool copyFirst = false) {
    CleanEvictionEnv clean;
    const auto dir = std::filesystem::temp_directory_path() /
                     ("gaia_evict_" + std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()));
    std::filesystem::create_directories(dir);
    std::vector<std::string> paths;
    for (int n = 1; n <= 8; ++n) {
        paths.push_back((dir / ("f" + std::to_string(n) + ".txt")).u8string());
        std::ofstream(std::filesystem::u8path(paths.back()), std::ios::binary)
            << fileText(copyFirst && n == 2 ? 1 : n);
    }
    bench::MockLlmServer mock;
    int step = 0;
    mock.setResponder([&](const std::string&) {
        ++step;
        auto call = [&](const std::string& id, const std::string& name, const json& args) {
            if (protocol == ReadProtocol::Prompt) {
                return answerWith(json{{"tool", name}, {"tool_args", args}}.dump());
            }
            return callTool(protocol == ReadProtocol::ReusedId ? "reused" : id, name, args);
        };
        if (appendFirst && step == 2) return call("w1", "append_path", {{"path", paths[0]}});
        const int read = appendFirst && step > 2 ? step - 1 : step;
        if (read <= 8) return call("r" + std::to_string(read), "read_path", {{"path", paths[read - 1]}});
        if (read == 9) {
            between(std::filesystem::u8path(paths[0]));
            return call("recall", "read_tool_output", {{"output_id", 1}});
        }
        return answerWith("done");
    });
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "Gemma-4-E4B-it-GGUF";
    cfg.contextSize = 16384;
    cfg.silentMode = true;
    cfg.streaming = false;
    cfg.llmRetries = 0;
    cfg.maxToolResultChars = resultLimit;
    if (protocol == ReadProtocol::Prompt) cfg.nativeToolCalls = NativeToolCalls::Never;
    PathAgent agent(cfg);
    agent.initForTest();
    agent.processQuery("read eight files, then the first again");
    const auto messages = json::parse(mock.receivedBodies().back())["messages"];
    std::error_code ec;
    std::filesystem::remove_all(dir, ec);
    const std::string prefix = "[Result from read_tool_output]: ";
    for (auto it = messages.rbegin(); it != messages.rend(); ++it) {
        if (!it->contains("content") || !it->at("content").is_string()) continue;
        const auto body = it->at("content").get<std::string>();
        if (it->value("role", "") == "tool") return json::parse(body);
        if (body.rfind(prefix, 0) == 0) return json::parse(body.substr(prefix.size()));
    }
    throw std::runtime_error("No read_tool_output result");
}

}  // namespace

TEST(ContextEviction, AStoredOutputOfAnUnchangedFileReadsBack) {
    const json page = recallAfter([](const std::filesystem::path&) {});
    EXPECT_EQ(page.value("status", ""), "success") << page.dump().substr(0, 300);
    EXPECT_NE(page.value("text", "").find(secretOf(1)), std::string::npos);
    EXPECT_FALSE(page.contains("note"));
}

TEST(ContextEviction, ReusingAProviderIdCannotChangeTheSourceOfAnEarlierRead) {
    const auto page = recallAfter([](const std::filesystem::path& first) {
        std::ofstream(first, std::ios::binary | std::ios::app) << "changed\n";
    }, false, 20000, ReadProtocol::ReusedId);
    EXPECT_NE(page.value("error", "").find("out of date"), std::string::npos);
    EXPECT_NE(page.value("error", "").find("f1.txt"), std::string::npos);
    EXPECT_EQ(page.dump().find(secretOf(1)), std::string::npos);
}

TEST(ContextEviction, IdenticalFileContentsDoNotShareAStoredReadAfterOneFileChanges) {
    for (const auto protocol : {ReadProtocol::ReusedId, ReadProtocol::Prompt}) {
        for (int limit : {1500, 20000}) {
            SCOPED_TRACE(limit);
            SCOPED_TRACE(static_cast<int>(protocol));
            // One result is clipped on arrival or shortened later to make room. In both
            // cases reading the identical second file must not retarget the first page.
            const auto page = recallAfter([](const std::filesystem::path& first) {
                std::ofstream(first, std::ios::binary | std::ios::app) << "changed\n";
            }, false, limit, protocol, true);
            EXPECT_NE(page.value("error", "").find("out of date"), std::string::npos);
            EXPECT_NE(page.value("error", "").find("f1.txt"), std::string::npos);
            EXPECT_EQ(page.dump().find(secretOf(1)), std::string::npos);
        }
    }
}

TEST(ContextEviction, ClippedPromptToolReadsKeepTheirSourceWithoutACallId) {
    const auto page = recallAfter([](const std::filesystem::path&) {}, true, 1500, ReadProtocol::Prompt);
    EXPECT_NE(page.value("error", "").find("out of date"), std::string::npos);
    EXPECT_NE(page.value("error", "").find("f1.txt"), std::string::npos);
    EXPECT_EQ(page.dump().find(secretOf(1)), std::string::npos);
}

TEST(ContextEviction, ReplayedFileReadsMatchTheCallAndResultEvenWhenIdsRepeatOrAreAbsent) {
    for (bool native : {false, true}) {
        SCOPED_TRACE(native);
        PathAgent agent;
        std::vector<Message> prior;
        for (const char* file : {"alpha.txt", "beta.txt"}) {
            const json args = {{"path", file}};
            Message request;
            request.role = MessageRole::ASSISTANT;
            Message result;
            if (native) {
                request.toolCalls.push_back({"reused", "read_path", args.dump()});
                result.role = MessageRole::TOOL;
                result.name = "read_path";
                result.toolCallId = "reused";
                result.content = "same";
            } else {
                request.content = json{{"tool", "read_path"}, {"tool_args", args}}.dump();
                result.role = MessageRole::USER;
                result.content = "[Result from read_path]: same";
            }
            auto stamp = std::make_shared<gaia::detail::ToolFileStamp>();
            stamp->path = std::string("private/") + file;
            result.toolSource = stamp;
            EXPECT_EQ(result.toJson().dump().find("private/"), std::string::npos);
            prior.push_back(request);
            prior.push_back(result);
        }
        agent.setHistory(prior);
        // The UI can return only the tail of the conversation. The result alone is ambiguous.
        std::vector<Message> tail{prior[2], prior[3]};
        tail.back().toolSource.reset();
        agent.setHistory(tail);
        auto restored = agent.history();
        ASSERT_EQ(restored.size(), 2u);
        EXPECT_EQ(restored.back().toolSource, prior[3].toolSource);
        EXPECT_NE(restored.back().toolSource, prior[1].toolSource);
        agent.clearHistory();
        agent.setHistory(tail);
        EXPECT_FALSE(agent.history().back().toolSource);
    }
}

TEST(ContextEviction, ChangedOrAmbiguousReplayNeverInheritsAFileVersion) {
    Message call;
    call.role = MessageRole::ASSISTANT;
    call.toolCalls.push_back({"r", "file_read", R"({"path":"a.txt"})"});
    Message result;
    result.role = MessageRole::TOOL;
    result.name = "file_read";
    result.toolCallId = "r";
    result.content = "contents";
    Message original = result;
    original.toolSource = std::make_shared<gaia::detail::ToolFileStamp>();
    PathAgent agent;
    for (const std::string mode : {"changed text", "changed path", "changed id", "duplicate before", "duplicate after"}) {
        SCOPED_TRACE(mode);
        std::vector<Message> prior{call, original}, replay{call, result};
        if (mode == "changed text") replay.back().content += "!";
        if (mode == "changed path") replay.front().toolCalls[0].arguments = R"({"path":"b.txt"})";
        if (mode == "changed id") {
            replay.front().toolCalls[0].id = "different";
            replay.back().toolCallId = "different";
        }
        if (mode == "duplicate before") prior.insert(prior.end(), {call, original});
        if (mode == "duplicate after") replay.insert(replay.end(), {call, result});
        agent.clearHistory();
        agent.setHistory(prior);
        agent.setHistory(replay);
        const auto saved = agent.history();
        ASSERT_EQ(saved.size(), replay.size());
        for (const auto& m : saved) EXPECT_FALSE(m.toolSource);
    }
}

TEST(ContextEviction, AStoredOutputOfAChangedFileIsRefusedAsOutOfDate) {
    const json page = recallAfter([](const std::filesystem::path& first) {
        std::ofstream(first, std::ios::binary | std::ios::app) << "one more line\n";
    });
    EXPECT_EQ(page.value("status", ""), "error") << page.dump().substr(0, 300);
    EXPECT_NE(page.value("error", "").find("out of date"), std::string::npos) << page.dump();
    EXPECT_NE(page.value("error", "").find("f1.txt"), std::string::npos);
    EXPECT_EQ(page.dump().find(secretOf(1)), std::string::npos);
}

TEST(ContextEviction, AReadThenEditedByTheAgentIsRefusedAsOutOfDate) {
    // The edit lands before the read is evicted: the read's own stamp, not the edit's, is the reference.
    const json page = recallAfter([](const std::filesystem::path&) {}, true);
    EXPECT_EQ(page.value("status", ""), "error") << page.dump().substr(0, 300);
    EXPECT_NE(page.value("error", "").find("out of date"), std::string::npos) << page.dump();
    EXPECT_EQ(page.dump().find(secretOf(1)), std::string::npos);
}

TEST(ContextEviction, AClippedOutputIsStaleAfterTheAgentEditedTheFile) {
    const json page = recallAfter([](const std::filesystem::path&) {}, true, 1500);
    EXPECT_EQ(page.value("status", ""), "error") << page.dump().substr(0, 300);
    EXPECT_NE(page.value("error", "").find("out of date"), std::string::npos) << page.dump();
    EXPECT_EQ(page.dump().find(secretOf(1)), std::string::npos);
}

TEST(ContextEviction, AStoredOutputOfADeletedFileIsTheLastCopyAndSaysSo) {
    const json page = recallAfter([](const std::filesystem::path& first) { std::filesystem::remove(first); });
    EXPECT_EQ(page.value("status", ""), "success") << page.dump().substr(0, 300);
    EXPECT_NE(page.value("text", "").find(secretOf(1)), std::string::npos);
    EXPECT_NE(page.value("note", "").find("no longer exists"), std::string::npos);
}

TEST(ContextEviction, EarlierTurnsBecomeRetrievalStubsInsteadOfKeepingKeyLines) {
    CleanEvictionEnv clean;
    bench::MockLlmServer mock;
    for (int n = 1; n <= 12; ++n) mock.pushResponse(callTool("r" + std::to_string(n), "read_file", {{"n", n}}));
    mock.pushResponse(answerWith("read"));
    mock.pushResponse(answerWith("second"));
    mock.pushResponse(answerWith("third"));
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "Gemma-4-E4B-it-GGUF";
    cfg.contextSize = 16384;
    cfg.silentMode = true;
    cfg.streaming = false;
    cfg.llmRetries = 0;
    cfg.maxToolResultChars = 20000;
    FileAgent agent(cfg);
    agent.initForTest();
    agent.processQuery("read twelve files");
    agent.processQuery("and now?");
    agent.processQuery("which file held " + secretOf(3) + "?");
    const std::string third = mock.receivedBodies().back();
    const auto messages = json::parse(third)["messages"];
    bool sawStub = false;
    for (const auto& message : messages) {
        if (!message.contains("content") || !message["content"].is_string()) continue;
        const std::string body = message["content"];
        if (body.rfind("[evicted: ", 0) != 0) continue;
        sawStub = true;
        EXPECT_EQ(body.find("SECRET-"), std::string::npos) << body.substr(0, 300);
        EXPECT_NE(body.find("read_tool_output(output_id="), std::string::npos) << body;
    }
    EXPECT_TRUE(sawStub);
    EXPECT_NE(third.find("read twelve files"), std::string::npos);
    EXPECT_LT(third.size() / 3, 16384u);
}

TEST(ContextEviction, IdenticalEarlierToolResultsAreBothRestoredBeforeSavingHistory) {
    CleanEvictionEnv clean;
    bench::MockLlmServer mock;
    mock.pushResponse(answerWith("Both reads are complete."));
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "Gemma-4-E4B-it-GGUF";
    cfg.contextSize = 65536;
    cfg.contextEviction = "on";
    cfg.evictThresholdTokens = 512;
    cfg.evictMinBatchTokens = 1;
    cfg.silentMode = true;
    cfg.streaming = false;
    cfg.llmRetries = 0;
    FileAgent agent(cfg);
    agent.initForTest();

    // Prompt-JSON results in saved history do not carry call ids. Repeated
    // reads can have the very same stub, yet each needs its own original.
    const std::string original = "[Result from read_file]: " + fileText(1);
    std::vector<Message> prior;
    for (const char* request : {"Read file one.", "Read it again."}) {
        Message user;
        user.role = MessageRole::USER;
        user.content = request;
        prior.push_back(user);
        user.content = original;
        prior.push_back(user);
        Message reply;
        reply.role = MessageRole::ASSISTANT;
        reply.content = "Done.";
        prior.push_back(reply);
    }
    agent.setHistory(std::move(prior));
    const auto turn = agent.processQuery("Did you complete both reads?");
    ASSERT_EQ(turn.value("status", ""), "success") << turn.dump().substr(0, 1000);
    const auto bodies = mock.receivedBodies();
    ASSERT_FALSE(bodies.empty());
    const auto& request = bodies.back();
    const auto first = request.find("[evicted: read_file");
    ASSERT_NE(first, std::string::npos);
    EXPECT_NE(request.find("[evicted: read_file", first + 1), std::string::npos);
    const auto saved = agent.history();
    EXPECT_EQ(std::count_if(saved.begin(), saved.end(), [&](const Message& m) { return m.content == original; }), 2);
    for (const auto& m : saved) EXPECT_EQ(m.content.find("[evicted:"), std::string::npos);
}

// Reading one file a turn, the engine may clear old results now and then, but not every turn: each clean-up
// makes a local model read the rest of the chat again before its first word.
TEST(ContextEviction, ALongChatClearsOldResultsInBatchesNotOnePerTurn) {
    CleanEvictionEnv clean;
    bench::MockLlmServer mock;
    constexpr int kTurns = 48;
    for (int n = 1; n <= kTurns; ++n) {
        mock.pushResponse(callTool("t" + std::to_string(n), "read_file", {{"n", n}}));
        mock.pushResponse(answerWith("ok"));
    }
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "Gemma-4-E4B-it-GGUF";
    cfg.contextSize = 65536;
    cfg.maxHistoryMessages = 0;
    cfg.silentMode = true;
    cfg.streaming = false;
    cfg.llmRetries = 0;
    cfg.maxToolResultChars = 20000;
    FileAgent agent(cfg);
    agent.initForTest();
    for (int n = 1; n <= kTurns; ++n) agent.processQuery("read file " + std::to_string(n));
    const auto bodies = mock.receivedBodies();
    std::vector<int> brokeAt;
    json last;
    for (size_t i = 0; i < bodies.size(); ++i) {
        const json messages = json::parse(bodies[i])["messages"];
        // The newest message of each request carries that turn's notes, so it may read differently later.
        for (size_t k = 1; !last.is_null() && k + 1 < last.size() && k < messages.size(); ++k) {
            if (messages[k] == last[k]) continue;
            brokeAt.push_back(static_cast<int>(i));
            break;
        }
        last = messages;
    }
    EXPECT_FALSE(brokeAt.empty()) << "the chat never grew enough to clear anything";
    EXPECT_LE(brokeAt.size(), 5u) << ::testing::PrintToString(brokeAt);
}
