// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// A tool call being written reaches the console as a live draft.
// The partial-JSON cases mirror tests/unit/test_tool_call_draft.py.

#include <gtest/gtest.h>

#include <chrono>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <memory>
#include <optional>
#include <string>
#include <tuple>
#include <vector>

#include <gaia/agent.h>
#include <gaia/console.h>
#include <gaia/file_tools.h>
#include <gaia/tool_draft.h>
#include <gaia/tool_registry.h>
#include <gaia/workspace.h>

#include "support/mock_llm_server.h"
#include "support/unique_temp.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

struct PartialCase {
    std::string arguments;
    std::optional<std::string> expected;
};

class PartialJsonString : public ::testing::TestWithParam<PartialCase> {};

TEST_P(PartialJsonString, ReadsTheTextWrittenSoFar) {
    const auto text = partialJsonString(GetParam().arguments, "markdown");
    EXPECT_EQ(text, GetParam().expected) << GetParam().arguments;
    // The wire encodes every draft; half a character would not survive it.
    if (text) EXPECT_NO_THROW((void)json(*text).dump());
}

std::vector<PartialCase> partialCases() {
    return {
        PartialCase{R"({"output)", std::nullopt},
        PartialCase{R"({"markdown": ")", ""},
        PartialCase{R"({"markdown": "# Hi\n## Sli)", "# Hi\n## Sli"},
        PartialCase{R"({"markdown":"a→b\)", "a\xE2\x86\x92" "b"},
        PartialCase{R"({"markdown":"a\u21)", "a"},
        PartialCase{R"({"markdown":"done", "theme": "x"})", "done"},
        PartialCase{R"({"markdown":"ok 😀!)", "ok \xF0\x9F\x98\x80!"},
        PartialCase{R"({"markdown":"ok \ud83d)", "ok "},
        PartialCase{R"({"markdown":"ok \ud83d\ude)", "ok "},
        PartialCase{R"({"markdown":"ok \ud83d and)", "ok "},
        PartialCase{R"({"markdown":"ok \ude00 and)", "ok "},
        PartialCase{R"({"markdown":"tab\there \"quoted\" back\\slash a\/b)", "tab\there \"quoted\" back\\slash a/b"},
        PartialCase{R"({"markdown":"bad \uZZZZ rest)", "bad "},
        PartialCase{R"({"markdown" : 12, "other": "x)", std::nullopt},
        PartialCase{"{\"markdown\"\n :\n \"spaced", "spaced"},
        // A character the stream cut in half is held back until the rest arrives.
        PartialCase{"{\"markdown\":\"caf\xC3", "caf"},
        PartialCase{"{\"markdown\":\"ok \xF0\x9F\x98", "ok "},
        PartialCase{"{\"markdown\":\"caf\xC3\xA9", "caf\xC3\xA9"},
    };
}

INSTANTIATE_TEST_SUITE_P(Cases, PartialJsonString, ::testing::ValuesIn(partialCases()),
                         [](const auto& info) { return "Case" + std::to_string(info.index); });

TEST(PartialJsonStringTest, AnotherFieldOfTheSameCallIsNotMistakenForIt) {
    EXPECT_EQ(partialJsonString(R"({"path": "a.md", "content": "# Pl)", "path"), "a.md");
    EXPECT_EQ(partialJsonString(R"({"path": "a.md", "content": "# Pl)", "content"), "# Pl");
    EXPECT_EQ(partialJsonString(R"({"path": "a.md", "cont)", "content"), std::nullopt);
}

ToolInfo documentTool() {
    ToolInfo info;
    info.name = "write_doc";
    info.parameters = {{"path", ToolParamType::STRING, true, "Where"},
                       {"content", ToolParamType::STRING, true, "Text"},
                       {"mode", ToolParamType::INTEGER, false, "Mode"}};
    info.callback = [](const json&) { return json::object(); };
    info.draftArgument = "content";
    info.draftTarget = [](const json& written) { return "/home/me/" + written.at("path").get<std::string>(); };
    return info;
}

TEST(ToolCallDraftTest, ADocumentDraftNamesTheFileItIsFor) {
    const auto draft = toolCallDraft(documentTool(), R"({"path": "plan.md", "content": "# Plan\n\nFir)");
    ASSERT_TRUE(draft);
    EXPECT_EQ(draft->text, "# Plan\n\nFir");
    EXPECT_EQ(draft->target, "/home/me/plan.md");
}

TEST(ToolCallDraftTest, APathWrittenAfterTheTextDoesNotNameTheDraft) {
    const auto draft = toolCallDraft(documentTool(), R"({"content": "# Plan", "path": "pl)");
    ASSERT_TRUE(draft);
    EXPECT_EQ(draft->text, "# Plan");
    EXPECT_EQ(draft->target, "");
}

TEST(ToolCallDraftTest, ATargetThatCannotBeResolvedLeavesTheDraftUnnamed) {
    ToolInfo tool = documentTool();
    tool.draftTarget = [](const json&) -> std::string { throw std::runtime_error("no workspace"); };
    const auto draft = toolCallDraft(tool, R"({"path": "a.md", "content": "x)");
    ASSERT_TRUE(draft);
    EXPECT_EQ(draft->text, "x");
    EXPECT_EQ(draft->target, "");
}

TEST(ToolCallDraftTest, NothingIsDraftedBeforeTheTextStartsOrForAToolWithNoDraft) {
    EXPECT_FALSE(toolCallDraft(documentTool(), R"({"path": "plan.md", "cont)"));
    EXPECT_FALSE(toolCallDraft(documentTool(), R"({"path": "plan.md", "content": ")"));
    ToolInfo plain = documentTool();
    plain.draftArgument.clear();
    plain.draftTarget = nullptr;
    EXPECT_FALSE(toolCallDraft(plain, R"({"path": "plan.md", "content": "text)"));
}

TEST(ToolCallDraftTest, ADraftArgumentMustNameAStringParameter) {
    ToolRegistry registry;
    ToolInfo missing = documentTool();
    missing.draftArgument = "body";
    EXPECT_THROW(registry.registerTool(missing), std::runtime_error);
    ToolInfo notText = documentTool();
    notText.draftArgument = "mode";
    EXPECT_THROW(registry.registerTool(notText), std::runtime_error);
    ToolInfo targetOnly = documentTool();
    targetOnly.draftArgument.clear();
    EXPECT_THROW(registry.registerTool(targetOnly), std::runtime_error);
    EXPECT_NO_THROW(registry.registerTool(documentTool()));
}

// ---- throttling ----

struct Emitted {
    std::string tool, text, target;
    bool append = false;
};

TEST(ToolDraftReporterTest, DraftsGoOutAtMostOncePerInterval) {
    ToolRegistry registry;
    registry.registerTool(documentTool());
    registry.registerTool("plain", "No draft", [](const json&) { return json::object(); },
                          {{"content", ToolParamType::STRING, true, "Text"}});
    std::vector<Emitted> out;
    auto now = std::chrono::steady_clock::time_point{};
    ToolDraftReporter reporter(
        [&](const std::string& name) { return registry.findTool(name); },
        [&](const std::string& tool, const ToolCallDraft& d) { out.push_back({tool, d.text, d.target}); },
        ToolDraftReporter::kInterval, [&] { return now; });
    EXPECT_EQ(ToolDraftReporter::kInterval, std::chrono::milliseconds(250));

    ToolCall call;
    call.name = "write_doc";
    const auto grow = [&](const std::string& arguments, int afterMs) {
        now += std::chrono::milliseconds(afterMs);
        call.arguments = arguments;
        reporter.onToolCall(call);
    };
    grow(R"({"path": "plan.md")", 0);  // no text yet: nothing, and no wait started
    EXPECT_TRUE(out.empty());
    grow(R"({"path": "plan.md", "content": "One)", 10);
    ASSERT_EQ(out.size(), 1u) << "the first text shows at once";
    grow(R"({"path": "plan.md", "content": "One two)", 100);
    grow(R"({"path": "plan.md", "content": "One two three)", 149);
    EXPECT_EQ(out.size(), 1u) << "249 ms after the last draft is too soon";
    grow(R"({"path": "plan.md", "content": "One two three four)", 1);
    ASSERT_EQ(out.size(), 2u);
    EXPECT_EQ(out[1].tool, "write_doc");
    EXPECT_EQ(out[1].text, "One two three four");
    EXPECT_EQ(out[1].target, "/home/me/plan.md");

    ToolCall other;
    other.name = "plain";
    other.arguments = R"({"content": "never shown)";
    now += std::chrono::seconds(5);
    reporter.onToolCall(other);
    other.name = "unknown_tool";
    reporter.onToolCall(other);
    EXPECT_EQ(out.size(), 2u) << "only a tool with a draft argument drafts";
}

// ---- file_write's target ----

class FileWriteDraft : public ::testing::Test {
protected:
    fs::path base_, work_, outside_, before_;

    void SetUp() override {
        before_ = fs::current_path();
        base_ = fs::canonical(fs::temp_directory_path()) / testsupport::perProcess("gaia-draft");
        fs::remove_all(base_);
        work_ = base_ / "work";
        outside_ = base_ / "outside";
        fs::create_directories(work_ / "docs");
        fs::create_directories(outside_);
        fs::current_path(work_);
    }
    void TearDown() override {
        std::error_code ec;
        fs::current_path(before_, ec);
        fs::remove_all(base_, ec);
    }

    static std::string args(const std::string& path, const std::string& content) {
        // Path first, as the model writes it; cut while still inside the content string.
        std::string text = json(content).dump();
        text.pop_back();
        return "{\"path\":" + json(path).dump() + ",\"content\":" + text;
    }
};

TEST_F(FileWriteDraft, TheTargetIsThePathTheWriteReports) {
    const ToolInfo tool = Workspace::confine(FileIOTools::fileWrite(),
                                             std::make_shared<Workspace>(std::vector<std::string>{work_.u8string()}),
                                             {"path"});
    EXPECT_EQ(tool.draftArgument, "content");

    for (const std::string path : {std::string("docs/plan.md"), (work_ / "abs.md").u8string()}) {
        const auto draft = toolCallDraft(tool, args(path, "# Plan\n"));
        ASSERT_TRUE(draft) << path;
        EXPECT_EQ(draft->text, "# Plan\n");
        const json result = tool.callback(json{{"path", path}, {"content", "# Plan\n"}});
        ASSERT_TRUE(result.value("success", false)) << result.dump();
        EXPECT_EQ(draft->target, result["path"].get<std::string>()) << path;
        EXPECT_TRUE(fs::u8path(draft->target).is_absolute()) << draft->target;
    }
}

TEST_F(FileWriteDraft, AFileOutsideTheWorkspaceLeavesTheDraftUnnamed) {
    const ToolInfo tool = Workspace::confine(FileIOTools::fileWrite(),
                                             std::make_shared<Workspace>(std::vector<std::string>{work_.u8string()}),
                                             {"path"});
    const std::string path = (outside_ / "plan.md").u8string();
    const auto draft = toolCallDraft(tool, args(path, "# Plan"));
    ASSERT_TRUE(draft);
    EXPECT_EQ(draft->text, "# Plan");
    EXPECT_EQ(draft->target, "") << "the write itself is refused, so no file is named";
    EXPECT_TRUE(tool.callback(json{{"path", path}, {"content", "x"}}).contains("error"));

    const auto unconfined = toolCallDraft(FileIOTools::fileWrite(), args(path, "# Plan"));
    ASSERT_TRUE(unconfined);
    EXPECT_EQ(unconfined->target, path);
}

TEST_F(FileWriteDraft, AnAppendingWriteIsDraftedAsAnAppend) {
    const ToolInfo tool = Workspace::confine(FileIOTools::fileWrite(),
                                             std::make_shared<Workspace>(std::vector<std::string>{work_.u8string()}),
                                             {"path"});
    const auto draft = [&tool](const std::string& arguments) { return toolCallDraft(tool, arguments); };

    const auto before = draft(R"({"path":"p.md","append":true,"content":"more text)");
    ASSERT_TRUE(before);
    EXPECT_TRUE(before->append) << "an append written before the content marks the draft";

    const auto off = draft(R"({"path":"p.md","append":false,"content":"more text)");
    ASSERT_TRUE(off);
    EXPECT_FALSE(off->append);

    // The append argument can arrive after the content: the draft is not an
    // append until its whole `true` has been read.
    EXPECT_FALSE(draft(R"({"path":"p.md","content":"more text)")->append);
    EXPECT_FALSE(draft(R"({"path":"p.md","content":"more","append":tru)")->append);
    EXPECT_TRUE(draft(R"({"path":"p.md","content":"more","append":true)")->append);
}

TEST_F(FileWriteDraft, TheOtherFileToolsDraftNothing) {
    EXPECT_TRUE(FileIOTools::fileRead().draftArgument.empty());
    EXPECT_TRUE(FileIOTools::fileEdit().draftArgument.empty());
    EXPECT_FALSE(toolCallDraft(FileIOTools::fileEdit(), R"({"path":"a.md","old_string":"a","new_string":"b)"));
}

// ---- through the agent loop, from a streamed reply ----

class DraftConsole : public SilentConsole {
public:
    explicit DraftConsole(std::vector<Emitted>& out) : SilentConsole(true), out_(out) {}
    void printToolDraft(const std::string& tool, const std::string& text, const std::string& target,
                        bool append = false) override {
        out_.push_back({tool, text, target, append});
    }

private:
    std::vector<Emitted>& out_;
};

class WritingAgent : public Agent {
public:
    using Agent::Agent;
    void initForTest() { init(); }

protected:
    void registerTools() override {
        ToolInfo write = FileIOTools::fileWrite();
        write.policy = ToolPolicy::ALLOW;
        toolRegistry().registerTool(std::move(write));
        toolRegistry().registerTool("note", "Keep a note", [](const json&) { return json{{"ok", true}}; },
                                    {{"content", ToolParamType::STRING, true, "Text"}});
    }
    std::string getSystemPrompt() const override { return "test"; }
};

std::string sse(const std::vector<json>& deltas) {
    std::string out;
    for (const auto& d : deltas) {
        out += "data: " + json{{"choices", json::array({{{"index", 0}, {"delta", d}}})}}.dump() + "\n\n";
    }
    return out + "data: [DONE]\n\n";
}

json callStart(const std::string& name, const std::string& arguments) {
    return {{"tool_calls", json::array({{{"index", 0}, {"id", "c1"}, {"type", "function"},
                                         {"function", {{"name", name}, {"arguments", arguments}}}}})}};
}

json callMore(const std::string& arguments) {
    return {{"tool_calls", json::array({{{"index", 0}, {"function", {{"arguments", arguments}}}}})}};
}

AgentConfig streamingCfg(const bench::MockLlmServer& mock) {
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "Gemma-4-E4B-it-GGUF";
    cfg.nativeToolCalls = NativeToolCalls::Always;
    cfg.maxSteps = 5;
    cfg.silentMode = true;
    cfg.streaming = true;
    cfg.llmRetries = 0;
    return cfg;
}

TEST_F(FileWriteDraft, AStreamedFileWriteShowsItsTextBeforeTheFileIsSaved) {
    const std::string path = (work_ / "plan.md").u8string();
    std::string head = json{{"path", path}}.dump();
    head.pop_back();  // {"path":"..."
    bench::MockLlmServer mock;
    mock.enableSseStreaming(true);
    mock.pushSseStream(sse({callStart("file_write", head), callMore(R"(,"content":"# Plan\n\nFir)"),
                            callMore(R"(st stop.\n"})")}));
    mock.pushSseStream(sse({json{{"content", "Saved."}}}));

    std::vector<Emitted> drafts;
    WritingAgent agent(streamingCfg(mock));
    agent.setOutputHandler(std::make_unique<DraftConsole>(drafts));
    agent.initForTest();
    const json r = agent.processQuery("write the plan");

    ASSERT_FALSE(drafts.empty()) << r.dump();
    EXPECT_EQ(drafts[0].tool, "file_write");
    EXPECT_EQ(drafts[0].text, "# Plan\n\nFir") << "the first text goes out at once, before the call is whole";
    EXPECT_EQ(drafts[0].target, path);
    EXPECT_LE(drafts.size(), 2u) << "a reply that arrives at once is not drafted piece by piece";
    std::ifstream in(fs::u8path(path), std::ios::binary);
    const std::string saved((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    EXPECT_EQ(saved, "# Plan\n\nFirst stop.\n") << r.dump();
}

TEST_F(FileWriteDraft, ADamagedBatchDoesNotRepeatAShownDraftOrWriteTheFile) {
    const std::string path = (work_ / "plan.md").u8string();
    const auto args = json{{"path", path}, {"content", "Already visible"}}.dump();
    std::string broken = sse({callStart("file_write", args)});
    broken.resize(broken.find("data: [DONE]"));
    auto missing = callStart("", "{}");
    missing["tool_calls"][0]["index"] = 1;
    missing["tool_calls"][0]["id"] = "c2";
    auto duplicate = callStart("note", R"({"content":"same id"})");
    duplicate["tool_calls"][0]["index"] = 1;
    const auto repeatedId = sse({callStart("file_write", args), duplicate});
    for (const auto& reply : {broken, sse({callStart("file_write", args), missing}), repeatedId}) {
        SCOPED_TRACE(reply);
        bench::MockLlmServer mock;
        mock.enableSseStreaming(true);
        mock.pushSseStream(reply);
        mock.pushSseStream(sse({json{{"content", "Unexpected retry."}}}));
        auto cfg = streamingCfg(mock);
        cfg.llmRetries = 1;
        std::vector<Emitted> drafts;
        WritingAgent agent(cfg);
        agent.setOutputHandler(std::make_unique<DraftConsole>(drafts));
        agent.initForTest();
        const auto r = agent.processQuery("write the plan");
        ASSERT_EQ(drafts.size(), 1u);
        EXPECT_EQ(drafts.front().text, "Already visible");
        EXPECT_FALSE(fs::exists(work_ / "plan.md"));
        EXPECT_EQ(mock.requestCount(), 1);
        EXPECT_EQ(r["status"], "error") << r.dump();
        if (reply == repeatedId) {
            EXPECT_FALSE(r.contains("reply_cut"));
            EXPECT_NE(r.value("result", "").find("share an ID"), std::string::npos);
            EXPECT_NE(r.value("result", "").find("displayed draft"), std::string::npos);
            EXPECT_EQ(r.value("result", "").find("connection"), std::string::npos);
            EXPECT_EQ(r["llm_calls"], 1);
        }
    }
}

TEST_F(FileWriteDraft, AnInvalidLaterListRejectsTheDraftAndCountsTheWholeReply) {
    const auto path = work_ / "plan.md";
    const auto args = json{{"path", path.u8string()}, {"content", "Visible draft"}}.dump();
    bench::MockLlmServer mock;
    mock.enableSseStreaming(true);
    auto stream = sse({callStart("file_write", args), json{{"tool_calls", json::array({nullptr})}}});
    stream.insert(stream.find("data: [DONE]"),
                  "data: {\"usage\":{\"prompt_tokens\":23,\"completion_tokens\":7}}\n\n");
    mock.pushSseStream(stream);
    auto cfg = streamingCfg(mock);
    cfg.llmRetries = 0;
    std::vector<Emitted> drafts;
    std::vector<json> rejected;
    WritingAgent agent(cfg);
    agent.setOutputHandler(std::make_unique<DraftConsole>(drafts));
    agent.setStepLogger([&](const json& step) {
        if (step.value("batch_rejected", false)) rejected.push_back(step);
    });
    agent.initForTest();
    const auto r = agent.processQuery("write the plan");
    EXPECT_EQ(r["status"], "error") << r;
    EXPECT_EQ(mock.requestCount(), 1);
    EXPECT_EQ(r["tool_calls"], 0);
    EXPECT_EQ(r["llm_calls"], 1);
    EXPECT_EQ(drafts.size(), 1u);
    EXPECT_FALSE(fs::exists(path));
    EXPECT_NE(r.value("result", "").find("could not save the displayed draft"), std::string::npos);
    ASSERT_EQ(rejected.size(), 1u);
    EXPECT_EQ(rejected[0]["input_tokens"], 23);
    EXPECT_EQ(rejected[0]["output_tokens"], 7);
}

TEST_F(FileWriteDraft, ARejectedDraftAfterASuccessfulCallStopsBeforeAClosingSummary) {
    const auto path = work_ / "plan.md";
    const auto args = json{{"path", path.u8string()}, {"content", "Visible draft"}}.dump();
    auto duplicate = callStart("note", R"({"content":"duplicate"})");
    duplicate["tool_calls"][0]["index"] = 1;
    bench::MockLlmServer mock;
    mock.enableSseStreaming(true);
    mock.pushSseStream(sse({callStart("note", R"({"content":"first"})")}));
    mock.pushSseStream(sse({callStart("file_write", args), duplicate}));
    mock.pushSseStream(sse({json{{"content", "Everything was saved."}}}));
    std::vector<Emitted> drafts;
    std::vector<json> rejected;
    WritingAgent agent(streamingCfg(mock));
    agent.setOutputHandler(std::make_unique<DraftConsole>(drafts));
    agent.setStepLogger([&](const json& step) {
        if (step.value("batch_rejected", false)) rejected.push_back(step);
    });
    agent.initForTest();
    const auto r = agent.processQuery("take a note and write the plan");
    EXPECT_EQ(r["status"], "error") << r;
    EXPECT_EQ(r["tool_calls"], 1);
    EXPECT_EQ(r["llm_calls"], 2);
    EXPECT_EQ(mock.requestCount(), 2);
    EXPECT_EQ(drafts.size(), 1u);
    EXPECT_FALSE(fs::exists(path));
    EXPECT_NE(r.value("result", "").find("could not save the displayed draft"), std::string::npos);
    ASSERT_EQ(rejected.size(), 1u);
    EXPECT_FALSE(rejected[0].contains("native_tool_calls"));
    EXPECT_FALSE(rejected[0].contains("tool_argument_bytes"));
}

std::string rejectedLoomDraft(const fs::path& path) {
    const auto args = json{{"path", path.u8string()}, {"content", "Rejected draft"}}.dump();
    auto response = sse({json{{"content", "Writing."}}, callStart("file_write", args)});
    const json error = {{"type", "loom_output_error"}, {"code", "INVALID_ARGUMENT"},
                        {"message", "tool call 1 at byte 17: generated tool call expected '</function>'"}};
    response.insert(response.rfind("data: [DONE]"), "data: " + json{{"error", error}}.dump() + "\n\n");
    return response;
}

TEST_F(FileWriteDraft, AHeadlessLoomDraftCanBeCorrectedBeforeWriting) {
    const auto path = work_ / "plan.md";
    bench::MockLlmServer mock;
    mock.enableSseStreaming(true);
    mock.pushSseStream(rejectedLoomDraft(path));
    const auto args = json{{"path", path.u8string()}, {"content", "Corrected draft"}}.dump();
    mock.pushSseStream(sse({callStart("file_write", args)}));
    mock.pushSseStream(sse({json{{"content", "Saved."}}}));
    auto cfg = streamingCfg(mock);
    cfg.headless = true;
    cfg.finalCheck = false;
    WritingAgent agent(cfg);
    agent.initForTest();
    const auto result = agent.processQuery("write the plan");
    ASSERT_EQ(mock.requestCount(), 3) << result;
    EXPECT_EQ(result.at("tool_calls"), 1);
    EXPECT_NE(mock.receivedBodies()[1].find("[Your tool call was not run]"), std::string::npos);
    std::ifstream in(path, std::ios::binary);
    const std::string saved((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    EXPECT_EQ(saved, "Corrected draft");
}

TEST_F(FileWriteDraft, LoomRejectingADisplayedDraftDoesNotRetryOrClaimASave) {
    const auto path = work_ / "plan.md";
    bench::MockLlmServer mock;
    mock.enableSseStreaming(true);
    mock.pushSseStream(sse({callStart("note", R"({"content":"first"})")}));
    mock.pushSseStream(rejectedLoomDraft(path));
    mock.pushSseStream(sse({json{{"content", "Everything was saved."}}}));
    std::vector<Emitted> drafts;
    WritingAgent agent(streamingCfg(mock));
    agent.setOutputHandler(std::make_unique<DraftConsole>(drafts));
    agent.initForTest();
    const auto result = agent.processQuery("take a note and write the plan");
    EXPECT_EQ(mock.requestCount(), 2);
    EXPECT_EQ(result.at("status"), "error");
    EXPECT_EQ(drafts.size(), 1u);
    EXPECT_FALSE(fs::exists(path));
    EXPECT_NE(result.value("result", "").find("could not save the displayed draft"), std::string::npos);
}

TEST_F(FileWriteDraft, AStreamedCallToAToolWithNoDraftArgumentShowsNothing) {
    bench::MockLlmServer mock;
    mock.enableSseStreaming(true);
    mock.pushSseStream(sse({callStart("note", R"({"content":"remember)"), callMore(R"( this"})")}));
    mock.pushSseStream(sse({json{{"content", "Noted."}}}));

    std::vector<Emitted> drafts;
    WritingAgent agent(streamingCfg(mock));
    agent.setOutputHandler(std::make_unique<DraftConsole>(drafts));
    agent.initForTest();
    agent.processQuery("note this");

    EXPECT_TRUE(drafts.empty());
    EXPECT_EQ(mock.requestCount(), 2);
}

}  // namespace
