// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>
#include <gaia/sse_parser.h>

#include <algorithm>
#include <random>
#include <stdexcept>
#include <string>
#include <vector>

using namespace gaia;

// ---------------------------------------------------------------------------
// Helper: feed a std::string as raw bytes
// ---------------------------------------------------------------------------
static bool feedString(SseParser& parser, const std::string& s) {
    return parser.feed(s.data(), s.size());
}

// ---------------------------------------------------------------------------
// 1. Single complete event
// ---------------------------------------------------------------------------

TEST(SseParserTest, TheHighestReportedUsageSurvivesABrokenStream) {
    SseParser parser([](const std::string&) {});
    parser.setStopOnMalformed(true);
    EXPECT_EQ(parser.reportedUsage().totalTokens, 0);
    EXPECT_FALSE(feedString(parser,
        "data: {\"usage\":{\"prompt_tokens\":9,\"completion_tokens\":2}}\n\n"
        "data: {\"usage\":{\"prompt_tokens\":4,\"completion_tokens\":null}}\n\n"
        "data: {broken\n\n"));
    const auto usage = parser.reportedUsage();
    EXPECT_EQ(usage.promptTokens, 9);
    EXPECT_EQ(usage.completionTokens, 2);
    EXPECT_EQ(usage.totalTokens, 11);
    EXPECT_EQ(usage.peakContextTokens, 11);
}

TEST(SseParserTest, AnInvalidListRejectsAllCallsButKeepsLaterUsage) {
    std::string text;
    int previews = 0;
    SseParser parser([&](const std::string& s) { text += s; });
    parser.setStopOnMalformed(true);
    parser.setToolCallCallback([&](const ToolCall&) { ++previews; });
    const std::string call = R"({"index":0,"function":{"name":"echo","arguments":"{}"}})";
    const auto send = [&](const std::string& list) {
        return feedString(parser, "data: {\"choices\":[{\"delta\":{\"tool_calls\":" + list + "}}]}\n\n");
    };
    ASSERT_TRUE(send("[" + call + ",null]"));
    ASSERT_TRUE(send("[" + call + "]"));
    ASSERT_TRUE(feedString(parser, "data: {\"choices\":[{\"delta\":{\"content\":\"Done\"}}]}\n\n"));
    ASSERT_TRUE(feedString(parser, "data: {\"usage\":{\"prompt_tokens\":23,\"completion_tokens\":7}}\n\n"));
    EXPECT_FALSE(feedString(parser, "data: [DONE]\n\n"));
    EXPECT_TRUE(parser.done());
    EXPECT_TRUE(parser.invalidToolList());
    EXPECT_TRUE(parser.hasToolCalls());
    EXPECT_TRUE(parser.toolCalls().empty());
    EXPECT_EQ(parser.malformedEventCount(), 0u);
    EXPECT_EQ(previews, 0);
    EXPECT_EQ(text, "Done");
    EXPECT_EQ(parser.reportedUsage().totalTokens, 30);
}

TEST(SseParserTest, SingleEvent) {
    std::vector<std::string> tokens;
    SseParser parser([&](const std::string& tok) { tokens.push_back(tok); });

    feedString(parser, "data: {\"choices\":[{\"delta\":{\"content\":\"Hello\"}}]}\n\n");

    ASSERT_EQ(tokens.size(), 1u);
    EXPECT_EQ(tokens[0], "Hello");
    EXPECT_FALSE(parser.done());
    EXPECT_TRUE(parser.hasTokens());
}

TEST(SseParserTest, OnlyAFinishReasonOrDoneMeansTheReplyIsFinished) {
    const std::string text = "data: {\"choices\":[{\"delta\":{\"content\":\"Hi\"},\"finish_reason\":null}]}\n\n";
    const std::pair<const char*, bool> cases[] = {
        {"", false},
        {"data: {\"choices\":[{\"delta\":{},\"finish_reason\":\"\"}]}\n\n", false},
        {"data: {\"choices\":[],\"usage\":{\"completion_tokens\":1}}\n\n", false},
        {"data: {\"choices\":[{\"delta\":{},\"finish_reason\":\"stop\"}]}\n\n", true},
        {"data: {\"choices\":[{\"finish_reason\":\"length\"}]}\n\n", true},
        {"data: [DONE]\n\n", true},
        {"data: [DONE]", true}};
    for (const auto& [end, finished] : cases) {
        SseParser parser([](const std::string&) {});
        feedString(parser, text + end);
        parser.finish();
        EXPECT_EQ(parser.finished(), finished) << end;
        EXPECT_FALSE(parser.hasReasoning()) << end;
    }
}

// ---------------------------------------------------------------------------
// 2. Multiple events in one chunk
// ---------------------------------------------------------------------------

TEST(SseParserTest, MultipleEventsOneChunk) {
    std::vector<std::string> tokens;
    SseParser parser([&](const std::string& tok) { tokens.push_back(tok); });

    feedString(parser,
        "data: {\"choices\":[{\"delta\":{\"content\":\"Foo\"}}]}\n"
        "data: {\"choices\":[{\"delta\":{\"content\":\"Bar\"}}]}\n");

    ASSERT_EQ(tokens.size(), 2u);
    EXPECT_EQ(tokens[0], "Foo");
    EXPECT_EQ(tokens[1], "Bar");
}

// ---------------------------------------------------------------------------
// 3. Line split across two feed() calls
// ---------------------------------------------------------------------------

TEST(SseParserTest, ChunkedDelivery) {
    std::vector<std::string> tokens;
    SseParser parser([&](const std::string& tok) { tokens.push_back(tok); });

    // Split the data line in the middle
    const std::string full = "data: {\"choices\":[{\"delta\":{\"content\":\"Hi\"}}]}\n";
    const std::string half1 = full.substr(0, full.size() / 2);
    const std::string half2 = full.substr(full.size() / 2);

    feedString(parser, half1);
    EXPECT_TRUE(tokens.empty()) << "No token expected mid-line";

    feedString(parser, half2);
    ASSERT_EQ(tokens.size(), 1u);
    EXPECT_EQ(tokens[0], "Hi");
}

// ---------------------------------------------------------------------------
// 4. [DONE] sentinel (with space after 'data:')
// ---------------------------------------------------------------------------

TEST(SseParserTest, DoneSentinelWithSpace) {
    std::vector<std::string> tokens;
    SseParser parser([&](const std::string& tok) { tokens.push_back(tok); });

    bool cont = feedString(parser, "data: [DONE]\n");

    EXPECT_FALSE(cont);
    EXPECT_TRUE(parser.done());
    EXPECT_TRUE(tokens.empty());
}

// ---------------------------------------------------------------------------
// 5. [DONE] sentinel (no space after 'data:')
// ---------------------------------------------------------------------------

TEST(SseParserTest, DoneSentinelNoSpace) {
    std::vector<std::string> tokens;
    SseParser parser([&](const std::string& tok) { tokens.push_back(tok); });

    bool cont = feedString(parser, "data:[DONE]\n");

    EXPECT_FALSE(cont);
    EXPECT_TRUE(parser.done());
    EXPECT_TRUE(tokens.empty());
}

// ---------------------------------------------------------------------------
// 6. Empty delta.content field
// ---------------------------------------------------------------------------

TEST(SseParserTest, EmptyDeltaContent) {
    std::vector<std::string> tokens;
    SseParser parser([&](const std::string& tok) { tokens.push_back(tok); });

    feedString(parser, "data: {\"choices\":[{\"delta\":{\"content\":\"\"}}]}\n");

    EXPECT_TRUE(tokens.empty());
}

// ---------------------------------------------------------------------------
// 7. delta without content key (role-only chunk)
// ---------------------------------------------------------------------------

TEST(SseParserTest, RoleOnlyChunk) {
    std::vector<std::string> tokens;
    SseParser parser([&](const std::string& tok) { tokens.push_back(tok); });

    feedString(parser, "data: {\"choices\":[{\"delta\":{\"role\":\"assistant\"}}]}\n");

    EXPECT_TRUE(tokens.empty());
}

// ---------------------------------------------------------------------------
// 8. Missing delta entirely
// ---------------------------------------------------------------------------

TEST(SseParserTest, MissingDelta) {
    std::vector<std::string> tokens;
    SseParser parser([&](const std::string& tok) { tokens.push_back(tok); });

    feedString(parser, "data: {\"choices\":[{}]}\n");

    EXPECT_TRUE(tokens.empty());
}

// ---------------------------------------------------------------------------
// 9. Malformed JSON — no crash, no token
// ---------------------------------------------------------------------------

TEST(SseParserTest, MalformedJson) {
    std::vector<std::string> tokens;
    SseParser parser([&](const std::string& tok) { tokens.push_back(tok); });

    EXPECT_NO_THROW(feedString(parser, "data: {not valid json\n"));
    EXPECT_TRUE(tokens.empty());
    EXPECT_EQ(parser.malformedEventCount(), 1u);
    EXPECT_EQ(parser.firstMalformedEvent(), "{not valid json");
}

TEST(SseParserTest, MalformedEventsAreCountedNotHidden) {
    std::vector<std::string> tokens;
    SseParser parser([&](const std::string& tok) { tokens.push_back(tok); });

    feedString(parser,
        "data: {\"choices\":[{\"delta\":{\"content\":\"A\"}}]}\n"
        "data: {\"choices\":[{\"delta\":{\"cont\n"
        "data: {\"choices\":[{\"delta\":{\"content\":\"B\"}}]}\n"
        "data: garbage\n");

    // Good events around a bad one still flow; the bad ones are recorded.
    ASSERT_EQ(tokens.size(), 2u);
    EXPECT_EQ(parser.malformedEventCount(), 2u);
    EXPECT_EQ(parser.firstMalformedEvent(), "{\"choices\":[{\"delta\":{\"cont");
}

TEST(SseParserTest, StoppingOnDamageSuppressesTheRestOfTheChunkAndLaterChunks) {
    SseParser parser([](const std::string&) { ADD_FAILURE() << "a damaged reply emitted text"; });
    parser.setStopOnMalformed(true);
    const std::string later = "data: {\"choices\":[{\"delta\":{\"content\":\"tail\"}}]}\n\n";
    const auto damaged = "data: {broken\n\n" + later + "data: [DONE]\n\n";
    EXPECT_FALSE(parser.feed(damaged.data(), damaged.size()));
    EXPECT_FALSE(parser.feed(later.data(), later.size()));
    parser.finish();
    EXPECT_EQ(parser.malformedEventCount(), 1u);
    EXPECT_FALSE(parser.done());
    EXPECT_FALSE(parser.hasTokens());
}

TEST(SseParserTest, WrongTypedContentIsMalformed) {
    std::vector<std::string> tokens;
    SseParser parser([&](const std::string& tok) { tokens.push_back(tok); });

    feedString(parser, "data: {\"choices\":[{\"delta\":{\"content\":42}}]}\n");

    EXPECT_TRUE(tokens.empty());
    EXPECT_FALSE(parser.hasTokens());
    EXPECT_EQ(parser.malformedEventCount(), 1u);
}

TEST(SseParserTest, MalformedSnippetIsTruncated) {
    SseParser parser([](const std::string&) {});
    feedString(parser, "data: {" + std::string(5000, 'x') + "\n");

    EXPECT_EQ(parser.malformedEventCount(), 1u);
    EXPECT_LT(parser.firstMalformedEvent().size(), 300u);
}

TEST(SseParserTest, WellFormedStreamHasNoMalformedEvents) {
    SseParser parser([](const std::string&) {});
    feedString(parser,
        ": keep-alive\n"
        "event: message\n"
        "data: {\"choices\":[]}\n"
        "data: {\"choices\":[{\"delta\":{\"role\":\"assistant\"}}]}\n"
        "data: {\"usage\":{\"prompt_tokens\":3}}\n"
        "data: [DONE]\n");

    EXPECT_EQ(parser.malformedEventCount(), 0u);
    EXPECT_FALSE(parser.hasError());
}

// ---------------------------------------------------------------------------
// Error events are captured, not mistaken for an empty answer
// ---------------------------------------------------------------------------

TEST(SseParserTest, ErrorEventIsCaptured) {
    std::vector<std::string> tokens;
    SseParser parser([&](const std::string& tok) { tokens.push_back(tok); });

    feedString(parser, "data: {\"error\":{\"message\":\"boom\"}}\n\n");

    EXPECT_TRUE(tokens.empty());
    ASSERT_TRUE(parser.hasError());
    EXPECT_EQ(parser.errorEvent()["error"]["message"], "boom");
    EXPECT_EQ(parser.malformedEventCount(), 0u);
}

TEST(SseParserTest, FirstErrorEventWins) {
    SseParser parser([](const std::string&) {});
    feedString(parser,
        "data: {\"error\":\"first\"}\n"
        "data: {\"error\":\"second\"}\n");

    ASSERT_TRUE(parser.hasError());
    EXPECT_EQ(parser.errorEvent()["error"], "first");
}

TEST(SseParserTest, ErrorAfterTokensIsStillCaptured) {
    std::vector<std::string> tokens;
    SseParser parser([&](const std::string& tok) { tokens.push_back(tok); });

    feedString(parser,
        "data: {\"choices\":[{\"delta\":{\"content\":\"partial\"}}]}\n"
        "data: {\"error\":{\"message\":\"died mid-stream\"}}\n");

    EXPECT_TRUE(parser.hasTokens());
    EXPECT_TRUE(parser.hasError());
}

// ---------------------------------------------------------------------------
// finish() processes an unterminated final line
// ---------------------------------------------------------------------------

TEST(SseParserTest, FinishProcessesUnterminatedErrorEvent) {
    SseParser parser([](const std::string&) {});
    feedString(parser, "data: {\"error\":{\"message\":\"no newline\"}}");
    EXPECT_FALSE(parser.hasError());

    parser.finish();
    EXPECT_TRUE(parser.hasError());
}

TEST(SseParserTest, FinishProcessesUnterminatedToken) {
    std::vector<std::string> tokens;
    SseParser parser([&](const std::string& tok) { tokens.push_back(tok); });
    feedString(parser, "data: {\"choices\":[{\"delta\":{\"content\":\"T\"}}]}\r");

    parser.finish();
    ASSERT_EQ(tokens.size(), 1u);
    EXPECT_EQ(tokens[0], "T");
}

TEST(SseParserTest, FinishFlagsTruncatedFinalEvent) {
    SseParser parser([](const std::string&) {});
    feedString(parser, "data: {\"choices\":[{\"delta\":{\"content\":\"cut");

    parser.finish();
    EXPECT_EQ(parser.malformedEventCount(), 1u);
}

TEST(SseParserTest, FinishIsIdempotentAndNoopAfterDone) {
    std::vector<std::string> tokens;
    SseParser parser([&](const std::string& tok) { tokens.push_back(tok); });
    feedString(parser, "data: [DONE]\n");

    parser.finish();
    parser.finish();
    EXPECT_TRUE(tokens.empty());
    EXPECT_EQ(parser.malformedEventCount(), 0u);

    SseParser empty([](const std::string&) {});
    empty.finish();
    EXPECT_EQ(empty.malformedEventCount(), 0u);
    EXPECT_FALSE(empty.hasError());
}

// ---------------------------------------------------------------------------
// 10. SSE comment lines (: prefix) are ignored
// ---------------------------------------------------------------------------

TEST(SseParserTest, SseCommentIgnored) {
    std::vector<std::string> tokens;
    SseParser parser([&](const std::string& tok) { tokens.push_back(tok); });

    feedString(parser, ": this is a heartbeat\n");

    EXPECT_TRUE(tokens.empty());
    EXPECT_FALSE(parser.done());
}

// ---------------------------------------------------------------------------
// 11. Empty lines (SSE event separators) are ignored
// ---------------------------------------------------------------------------

TEST(SseParserTest, EmptyLineIgnored) {
    std::vector<std::string> tokens;
    SseParser parser([&](const std::string& tok) { tokens.push_back(tok); });

    feedString(parser, "\n\n\n");

    EXPECT_TRUE(tokens.empty());
    EXPECT_FALSE(parser.done());
}

// ---------------------------------------------------------------------------
// 12. CRLF line endings (\r\n)
// ---------------------------------------------------------------------------

TEST(SseParserTest, CrLfLineEndings) {
    std::vector<std::string> tokens;
    SseParser parser([&](const std::string& tok) { tokens.push_back(tok); });

    feedString(parser, "data: {\"choices\":[{\"delta\":{\"content\":\"X\"}}]}\r\n");

    ASSERT_EQ(tokens.size(), 1u);
    EXPECT_EQ(tokens[0], "X");
}

// ---------------------------------------------------------------------------
// 13. hasTokens() flag
// ---------------------------------------------------------------------------

TEST(SseParserTest, HasTokensFlag) {
    std::vector<std::string> tokens;
    SseParser parser([&](const std::string& tok) { tokens.push_back(tok); });

    EXPECT_FALSE(parser.hasTokens());
    feedString(parser, "data: {\"choices\":[{\"delta\":{\"content\":\"Y\"}}]}\n");
    EXPECT_TRUE(parser.hasTokens());
}

// ---------------------------------------------------------------------------
// 14. Accumulation across multiple token events
// ---------------------------------------------------------------------------

TEST(SseParserTest, Accumulation) {
    std::string accumulated;
    SseParser parser([&](const std::string& tok) { accumulated += tok; });

    feedString(parser, "data: {\"choices\":[{\"delta\":{\"content\":\"The \"}}]}\n");
    feedString(parser, "data: {\"choices\":[{\"delta\":{\"content\":\"quick \"}}]}\n");
    feedString(parser, "data: {\"choices\":[{\"delta\":{\"content\":\"fox\"}}]}\n");

    EXPECT_EQ(accumulated, "The quick fox");
}

// ---------------------------------------------------------------------------
// 15. Tokens before [DONE] are emitted, feed() returns false after [DONE]
// ---------------------------------------------------------------------------

TEST(SseParserTest, TokensThenDone) {
    std::vector<std::string> tokens;
    SseParser parser([&](const std::string& tok) { tokens.push_back(tok); });

    feedString(parser, "data: {\"choices\":[{\"delta\":{\"content\":\"Hello\"}}]}\n");
    feedString(parser, "data: {\"choices\":[{\"delta\":{}}]}\n");  // finish_reason chunk
    bool cont = feedString(parser, "data: [DONE]\n");

    ASSERT_EQ(tokens.size(), 1u);
    EXPECT_EQ(tokens[0], "Hello");
    EXPECT_FALSE(cont);
    EXPECT_TRUE(parser.done());
}

// ---------------------------------------------------------------------------
// 16. feed() after done() returns false immediately
// ---------------------------------------------------------------------------

TEST(SseParserTest, FeedAfterDoneIsNoop) {
    std::vector<std::string> tokens;
    SseParser parser([&](const std::string& tok) { tokens.push_back(tok); });

    feedString(parser, "data: [DONE]\n");
    EXPECT_TRUE(parser.done());

    bool cont = feedString(parser, "data: {\"choices\":[{\"delta\":{\"content\":\"Ghost\"}}]}\n");
    EXPECT_FALSE(cont);
    EXPECT_TRUE(tokens.empty()) << "Should not emit tokens after [DONE]";
}

// ---------------------------------------------------------------------------
// 17. null delta.content is treated as empty (no token)
// ---------------------------------------------------------------------------

TEST(SseParserTest, NullDeltaContent) {
    std::vector<std::string> tokens;
    SseParser parser([&](const std::string& tok) { tokens.push_back(tok); });

    feedString(parser, "data: {\"choices\":[{\"delta\":{\"content\":null}}]}\n");

    EXPECT_TRUE(tokens.empty());
}

// ---------------------------------------------------------------------------
// 18. event: and id: lines are silently ignored
// ---------------------------------------------------------------------------

TEST(SseParserTest, NonDataFieldsIgnored) {
    std::vector<std::string> tokens;
    SseParser parser([&](const std::string& tok) { tokens.push_back(tok); });

    feedString(parser,
        "event: message\n"
        "id: 42\n"
        "retry: 3000\n"
        "data: {\"choices\":[{\"delta\":{\"content\":\"Z\"}}]}\n");

    ASSERT_EQ(tokens.size(), 1u);
    EXPECT_EQ(tokens[0], "Z");
}

TEST(SseParserTest, NullErrorFieldIsNotAnError) {
    std::vector<std::string> tokens;
    SseParser parser([&](const std::string& tok) { tokens.push_back(tok); });

    feedString(parser, "data: {\"error\":null,\"choices\":[{\"delta\":{\"content\":\"ok\"}}]}\n");

    EXPECT_FALSE(parser.hasError());
    ASSERT_EQ(tokens.size(), 1u);
    EXPECT_EQ(tokens[0], "ok");
}

TEST(SseParserTest, EmptyDataFieldIsNotMalformed) {
    std::vector<std::string> tokens;
    SseParser parser([&](const std::string& tok) { tokens.push_back(tok); });

    feedString(parser,
        "data:\n"
        "data: \n"
        "data: {\"choices\":[{\"delta\":{\"content\":\"x\"}}]}\n");

    EXPECT_EQ(parser.malformedEventCount(), 0u);
    ASSERT_EQ(tokens.size(), 1u);
}

TEST(SseParserTest, CallbackExceptionPropagates) {
    SseParser parser([](const std::string&) { throw std::logic_error("stop"); });

    EXPECT_THROW(feedString(parser, "data: {\"choices\":[{\"delta\":{\"content\":\"x\"}}]}\n"),
                 std::logic_error);
    EXPECT_EQ(parser.malformedEventCount(), 0u);
}

TEST(SseParserTest, ToolCallsWithoutAnIndexStayApartAcrossDeltas) {
    SseParser parser([](const std::string&) {});
    auto delta = [&parser](const std::string& toolCall) {
        feedString(parser, "data: {\"choices\":[{\"delta\":{\"tool_calls\":[" + toolCall + "]}}]}\n\n");
    };
    delta(R"({"id":"call_a","function":{"name":"read","arguments":""}})");
    delta(R"({"function":{"arguments":"{\"path\":"}})");
    delta(R"({"function":{"arguments":"\"a.txt\"}"}})");
    delta(R"({"id":"call_b","function":{"name":"list","arguments":""}})");
    delta(R"({"function":{"arguments":"{}"}})");
    delta(R"({"id":"call_a","function":{"name":"read"}})");
    feedString(parser, "data: [DONE]\n\n");

    const std::vector<ToolCall> calls = parser.toolCalls();
    ASSERT_EQ(calls.size(), 2u);
    EXPECT_EQ(calls[0].id, "call_a");
    EXPECT_EQ(calls[0].name, "read");
    EXPECT_EQ(calls[0].arguments, R"({"path":"a.txt"})");
    EXPECT_EQ(calls[1].id, "call_b");
    EXPECT_EQ(calls[1].name, "list");
    EXPECT_EQ(calls[1].arguments, "{}");
}

TEST(SseParserTest, ReasoningPiecesGoToTheirOwnCallbackAndNeverToTheAnswer) {
    std::string answer, reasoning;
    gaia::SseParser parser([&](const std::string& t) { answer += t; });
    parser.setReasoningCallback([&](const std::string& t) { reasoning += t; });
    const std::string stream =
        "data: {\"choices\":[{\"delta\":{\"reasoning_content\":\"Let me \"}}]}\n\n"
        "data: {\"choices\":[{\"delta\":{\"reasoning_content\":\"think.\",\"content\":null}}]}\n\n"
        "data: {\"choices\":[{\"delta\":{\"content\":\"Hi\"}}]}\n\n"
        "data: [DONE]\n\n";
    parser.feed(stream.data(), stream.size());
    EXPECT_EQ(reasoning, "Let me think.");
    EXPECT_EQ(answer, "Hi");
}

// ---------------------------------------------------------------------------
// Tool-call arguments that arrive already decoded
// ---------------------------------------------------------------------------

namespace {
std::string toolCallEvent(const std::string& toolCall) {
    return "data: {\"choices\":[{\"delta\":{\"tool_calls\":[" + toolCall + "]}}]}\n\n";
}
}  // namespace

TEST(SseParserDecodedArguments, AnObjectIsKeptAsTheCallsArguments) {
    SseParser parser([](const std::string&) {});
    feedString(parser, toolCallEvent(
        R"({"index":0,"id":"c1","type":"function","function":{"name":"wipe","arguments":{"target":"notes.txt"}}})"));
    feedString(parser, "data: [DONE]\n\n");

    ASSERT_EQ(parser.toolCalls().size(), 1u);
    EXPECT_EQ(parser.toolCalls()[0].parsedArgs(), (json{{"target", "notes.txt"}}));
    EXPECT_EQ(parser.malformedEventCount(), 0u);
}

TEST(SseParserDecodedArguments, OneSlotCannotSwitchCallIds) {
    SseParser parser([](const std::string&) {});
    feedString(parser, toolCallEvent(R"({"index":0,"id":"one","function":{"name":"ping"}})"));
    feedString(parser, toolCallEvent(R"({"index":0,"id":"two","function":{"name":"echo","arguments":{}}})"));
    EXPECT_EQ(parser.malformedEventCount(), 1u);
    ASSERT_EQ(parser.toolCalls().size(), 1u);
    EXPECT_EQ(parser.toolCalls()[0].name, "ping");
}

TEST(SseParserDecodedArguments, AnEmptyObjectIsKept) {
    SseParser parser([](const std::string&) {});
    feedString(parser, toolCallEvent(R"({"index":0,"id":"c1","function":{"name":"ping","arguments":{}}})"));
    ASSERT_EQ(parser.toolCalls().size(), 1u);
    EXPECT_EQ(parser.toolCalls()[0].arguments, "{}");
    EXPECT_EQ(parser.malformedEventCount(), 0u);
}

TEST(SseParserDecodedArguments, AnEmptyArrayMeansACompleteEmptyArgumentMap) {
    SseParser parser([](const std::string&) {});
    feedString(parser, toolCallEvent(R"({"index":0,"id":"c1","function":{"name":"ping","arguments":[]}})"));
    feedString(parser, toolCallEvent(R"({"index":0,"function":{"arguments":{}}})"));
    ASSERT_EQ(parser.toolCalls().size(), 1u);
    EXPECT_EQ(parser.toolCalls()[0].arguments, "{}");
    EXPECT_EQ(parser.malformedEventCount(), 0u);

    feedString(parser, toolCallEvent(R"({"index":0,"function":{"arguments":{"value":1}}})"));
    EXPECT_EQ(parser.malformedEventCount(), 1u);
}

TEST(SseParserDecodedArguments, TheSameObjectSentAgainChangesNothing) {
    SseParser parser([](const std::string&) {});
    const std::string call =
        R"({"index":0,"id":"c1","function":{"name":"wipe","arguments":{"target":"notes.txt","deep":{"n":[1,2]}}}})";
    feedString(parser, toolCallEvent(call));
    feedString(parser, toolCallEvent(call));
    feedString(parser, toolCallEvent(R"({"index":0,"function":{"arguments":""}})"));

    ASSERT_EQ(parser.toolCalls().size(), 1u);
    EXPECT_EQ(parser.toolCalls()[0].parsedArgs(), (json{{"target", "notes.txt"}, {"deep", {{"n", {1, 2}}}}}));
    EXPECT_EQ(parser.malformedEventCount(), 0u);
}

TEST(SseParserDecodedArguments, ADifferentSecondObjectIsReportedNotMerged) {
    SseParser parser([](const std::string&) {});
    feedString(parser, toolCallEvent(R"({"index":0,"id":"c1","function":{"name":"wipe","arguments":{"target":"a.txt"}}})"));
    feedString(parser, toolCallEvent(R"({"index":0,"function":{"arguments":{"target":"b.txt"}}})"));

    EXPECT_EQ(parser.malformedEventCount(), 1u);
    EXPECT_NE(parser.firstMalformedEvent().find("b.txt"), std::string::npos);
    EXPECT_EQ(parser.toolCalls()[0].parsedArgs(), (json{{"target", "a.txt"}}));
}

TEST(SseParserDecodedArguments, AnObjectAndTextPiecesForOneCallAreReported) {
    {
        SseParser parser([](const std::string&) {});
        feedString(parser, toolCallEvent(R"({"index":0,"id":"c1","function":{"name":"wipe","arguments":"{\"tar"}})"));
        feedString(parser, toolCallEvent(R"({"index":0,"function":{"arguments":{"target":"b.txt"}}})"));
        EXPECT_EQ(parser.malformedEventCount(), 1u);
    }
    {
        SseParser parser([](const std::string&) {});
        feedString(parser, toolCallEvent(R"({"index":0,"id":"c1","function":{"name":"wipe","arguments":{"target":"a.txt"}}})"));
        feedString(parser, toolCallEvent(R"({"index":0,"function":{"arguments":",\"more\":1}"}})"));
        EXPECT_EQ(parser.malformedEventCount(), 1u);
        EXPECT_EQ(parser.toolCalls()[0].parsedArgs(), (json{{"target", "a.txt"}}));
    }
}

TEST(SseParserDecodedArguments, DecodedObjectsForParallelCallsStayApart) {
    SseParser parser([](const std::string&) {});
    feedString(parser,
               "data: {\"choices\":[{\"delta\":{\"tool_calls\":["
               R"({"index":0,"id":"c1","function":{"name":"wipe","arguments":{"target":"a.txt"}}},)"
               R"({"index":1,"id":"c2","function":{"name":"wipe","arguments":{"target":"b.txt"}}})"
               "]}}]}\n\ndata: [DONE]\n\n");

    ASSERT_EQ(parser.toolCalls().size(), 2u);
    EXPECT_EQ(parser.toolCalls()[0].parsedArgs().value("target", ""), "a.txt");
    EXPECT_EQ(parser.toolCalls()[1].parsedArgs().value("target", ""), "b.txt");
    EXPECT_EQ(parser.malformedEventCount(), 0u);
}

TEST(SseParserDecodedArguments, ArgumentsOfAnyOtherTypeAreReportedNeverReadAsNone) {
    for (const char* value : {"42", "true", "false", "[1,2]", "[null]", "3.5", "[{\"target\":\"x\"}]"}) {
        SseParser parser([](const std::string&) {});
        feedString(parser, toolCallEvent(std::string(R"({"index":0,"id":"c1","function":{"name":"wipe","arguments":)") +
                                         value + "}}"));
        EXPECT_EQ(parser.malformedEventCount(), 1u) << "arguments: " << value;
    }
}

TEST(SseParserDecodedArguments, NullArgumentsMeanNothingInThisPiece) {
    SseParser parser([](const std::string&) {});
    feedString(parser, toolCallEvent(R"({"index":0,"id":"c1","function":{"name":"wipe","arguments":null}})"));
    feedString(parser, toolCallEvent(R"({"index":0,"function":{"arguments":"{\"target\":\"a.txt\"}"}})"));
    EXPECT_EQ(parser.malformedEventCount(), 0u);
    EXPECT_EQ(parser.toolCalls()[0].parsedArgs().value("target", ""), "a.txt");
}

TEST(SseParserDecodedArguments, TextPiecesStillJoinAsBefore) {
    SseParser parser([](const std::string&) {});
    feedString(parser, toolCallEvent(R"({"index":0,"id":"c1","function":{"name":"wipe","arguments":""}})"));
    feedString(parser, toolCallEvent(R"({"index":0,"function":{"arguments":"{\"target\":"}})"));
    feedString(parser, toolCallEvent(R"({"index":0,"function":{"arguments":"\"a.txt\"}"}})"));
    EXPECT_EQ(parser.toolCalls()[0].arguments, R"({"target":"a.txt"})");
    EXPECT_EQ(parser.malformedEventCount(), 0u);
}

// Seeded: whatever shapes the arguments take and wherever the bytes split, a call whose
// arguments were sent never ends up with none and no event reported.
TEST(SseParserDecodedArguments, RandomShapesAreKeptOrReported) {
    std::mt19937 rng(20260611);
    const std::vector<std::string> shapes = {
        R"({"target":"notes.txt"})", R"("{\"target\":\"notes.txt\"}")", "{}", "[]", "\"\"", "null",
        "7", "true", "[1]", R"({"a":{"b":[1,2,{"c":null}]}})", "-0.5", R"("{}")"};
    for (int round = 0; round < 3000; ++round) {
        SseParser parser([](const std::string&) {});
        const int pieces = 1 + static_cast<int>(rng() % 3);
        std::string stream;
        bool sentValue = false;
        for (int i = 0; i < pieces; ++i) {
            const std::string& shape = shapes[rng() % shapes.size()];
            sentValue = sentValue || (shape != "null" && shape != "\"\"");
            stream += toolCallEvent(std::string(R"({"index":0,)") + (i == 0 ? R"("id":"c1",)" : "") +
                                    R"("function":{"name":)" + (i == 0 ? "\"wipe\"" : "\"\"") +
                                    R"(,"arguments":)" + shape + "}}");
        }
        stream += "data: [DONE]\n\n";
        for (size_t at = 0; at < stream.size();) {
            const size_t n = std::min<size_t>(1 + rng() % 97, stream.size() - at);
            parser.feed(stream.data() + at, n);
            at += n;
        }
        ASSERT_EQ(parser.toolCalls().size(), 1u);
        if (sentValue) {
            EXPECT_TRUE(!parser.toolCalls()[0].arguments.empty() || parser.malformedEventCount() > 0)
                << "round " << round << ": " << stream;
        }
    }
}

// ---------------------------------------------------------------------------
// Progress: what counts as new output
// ---------------------------------------------------------------------------

TEST(SseParserProgress, OutputCountsAndKeepAlivesDoNot) {
    SseParser parser([](const std::string&) {});
    EXPECT_EQ(parser.progressCount(), 0u);

    feedString(parser, ": keepalive\n\n");
    feedString(parser, "data:\n\n");
    feedString(parser, "event: ping\n\n");
    feedString(parser, "data: {\"choices\":[{\"delta\":{}}]}\n\n");
    feedString(parser, "data: {\"choices\":[{\"delta\":{\"role\":\"assistant\",\"content\":\"\"}}]}\n\n");
    feedString(parser, "data: {\"choices\":[{\"delta\":{\"reasoning_content\":\"\"}}]}\n\n");
    feedString(parser, "data: {\"choices\":[{\"delta\":{\"tool_calls\":[]}}]}\n\n");
    feedString(parser, toolCallEvent(R"({"index":0,"function":{"arguments":""}})"));
    feedString(parser, "data: {not json\n\n");
    EXPECT_EQ(parser.progressCount(), 0u);

    feedString(parser, "data: {\"choices\":[{\"delta\":{\"content\":\"Hi\"}}]}\n\n");
    EXPECT_EQ(parser.progressCount(), 1u);
    feedString(parser, "data: {\"choices\":[{\"delta\":{\"reasoning_content\":\"hm\"}}]}\n\n");
    EXPECT_EQ(parser.progressCount(), 2u);
    feedString(parser, "data: {\"choices\":[{\"delta\":{\"reasoning\":\"hm\"}}]}\n\n");
    EXPECT_EQ(parser.progressCount(), 3u);
    feedString(parser, toolCallEvent(R"({"index":0,"id":"c1","function":{"name":"wipe","arguments":""}})"));
    EXPECT_EQ(parser.progressCount(), 4u);
    feedString(parser, toolCallEvent(R"({"index":0,"function":{"arguments":"{}"}})"));
    EXPECT_EQ(parser.progressCount(), 5u);
    feedString(parser, "data: {\"choices\":[],\"usage\":{\"prompt_tokens\":3,\"completion_tokens\":2}}\n\n");
    EXPECT_EQ(parser.progressCount(), 6u);
    feedString(parser, "data: [DONE]\n\n");
    EXPECT_EQ(parser.progressCount(), 7u);
}

TEST(SseParserUsage, AStreamCanStopAfterSeparateCumulativeCounters) {
    SseParser parser([](const std::string&) {});
    const auto usage = [&](const std::string& body) {
        feedString(parser, "data: {\"choices\":[],\"usage\":" + body + "}\n\n");
    };
    usage(R"({"prompt_tokens":103,"prompt_tokens_details":{"cached_tokens":91}})");
    EXPECT_TRUE(parser.reportedUsage().incomplete);
    usage(R"({"prompt_tokens":98,"prompt_tokens_details":{"cached_tokens":72}})");
    usage(R"({"completion_tokens":13})");
    usage(R"({"completion_tokens":13})");
    const auto counts = parser.reportedUsage();  // no [DONE]
    EXPECT_FALSE(counts.incomplete);
    EXPECT_EQ(counts.promptTokens, 103);
    EXPECT_EQ(counts.cachedTokens, 91);
    EXPECT_EQ(counts.completionTokens, 13);
    EXPECT_EQ(counts.totalTokens, 116);
}

TEST(SseParserUsage, AZeroPromptIsProvisionalUntilTheInputCountArrives) {
    SseParser parser([](const std::string&) {});
    feedString(parser, "data: {\"usage\":{\"prompt_tokens\":0,\"completion_tokens\":7}}\n\n");
    EXPECT_TRUE(parser.reportedUsage().incomplete);
    feedString(parser, "data: {\"usage\":{\"prompt_tokens\":23}}\n\n");
    const auto usage = parser.reportedUsage();
    EXPECT_FALSE(usage.incomplete);
    EXPECT_EQ(usage.totalTokens, 30);
}

TEST(SseParserUsage, AReportedZeroIsDifferentFromAMissingCount) {
    SseParser parser([](const std::string&) {});
    feedString(parser, "data: {\"usage\":{\"prompt_tokens\":8,\"completion_tokens\":null}}\n\n");
    auto partial = parser.reportedUsage();
    EXPECT_TRUE(partial.toJson().value("estimated", false));
    feedString(parser, "data: {\"usage\":{\"completion_tokens\":0}}\n\n");
    EXPECT_FALSE(parser.reportedUsage().incomplete);
    partial += parser.reportedUsage();
    EXPECT_TRUE(partial.incomplete);
    EXPECT_EQ(partial.toJson().at("reported"), (json{{"input_tokens", 8}, {"output_tokens", 0}, {"cached_tokens", 0}}));
}

TEST(SseParserUsage, APartialTurnPricesOnlyCompleteReportsEvenWhenNested) {
    detail::ReplyUsage reported;
    reported.observe({{"prompt_tokens", 115}, {"completion_tokens", 9},
                      {"prompt_tokens_details", {{"cached_tokens", 80}}}});
    auto known = reported.counts();
    auto estimated = known;
    estimated.estimated = true;
    auto interrupted = known;
    interrupted.markIncomplete();
    UsageStats helper;
    helper += known;
    helper += estimated;
    helper += known;
    UsageStats total;
    total += estimated;
    total += helper;
    total += interrupted;
    total += known;
    EXPECT_EQ(total.totalTokens, 6 * 124);
    EXPECT_EQ(total.toJson().at("reported"), (json{{"input_tokens", 460}, {"output_tokens", 36},
                                                    {"cached_tokens", 320}}));
    EXPECT_FALSE(estimated.toJson().contains("reported"));
    EXPECT_FALSE(known.toJson().contains("reported"));
}

TEST(SseParserProgress, OnlyATokenCountAboveTheHighestSoFarCounts) {
    SseParser parser([](const std::string&) {});
    const auto usage = [&](const std::string& body) {
        feedString(parser, "data: {\"choices\":[],\"usage\":" + body + "}\n\n");
        return parser.progressCount();
    };
    EXPECT_EQ(usage(R"({"prompt_tokens":5,"completion_tokens":0})"), 1u);
    EXPECT_EQ(usage(R"({"completion_tokens":0,"prompt_tokens":5})"), 1u);              // reordered
    EXPECT_EQ(usage(R"({"prompt_tokens":5,"completion_tokens":0,"created":9})"), 1u);  // extra field
    EXPECT_EQ(usage(R"({"prompt_tokens":4,"completion_tokens":0})"), 1u);              // went back
    EXPECT_EQ(usage(R"({"prompt_tokens":5,"completion_tokens":1})"), 2u);              // one more
    EXPECT_EQ(usage(R"({"prompt_tokens":5,"completion_tokens":0})"), 2u);              // back again
    EXPECT_EQ(usage(R"({"prompt_tokens":5,"completion_tokens":1})"), 2u);              // the old high
    EXPECT_EQ(usage(R"({"total_tokens":7})"), 3u);
    EXPECT_EQ(usage(R"({"completion_tokens":"99","total_tokens":-50})"), 3u);  // not counts
    EXPECT_EQ(usage(R"({"cached_tokens":1000})"), 3u);
    EXPECT_EQ(usage(R"({"completion_tokens":1e300})"), 4u);
    EXPECT_EQ(usage(R"({"completion_tokens":1e300})"), 4u);
    EXPECT_EQ(usage("[]"), 4u);
}
