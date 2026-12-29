// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The <think> tag reader both the agent loop and the stdio event handler use:
// however a stream is cut into tokens, the same text lands inside and outside.

#include <gtest/gtest.h>

#include <string>
#include <vector>

#include "../src/think_tags.h"

using gaia::detail::splitThinkTags;

namespace {

struct Read {
    std::string inside;
    std::string outside;
    std::string held;
    bool inThink = false;
};

Read readAll(const std::vector<std::string>& tokens) {
    Read read;
    for (const auto& token : tokens) {
        const auto parts = splitThinkTags(token, read.inThink, read.held);
        read.inside += parts.inside;
        read.outside += parts.outside;
    }
    return read;
}

}  // namespace

TEST(ThinkTags, OneTokenIsSplitAtItsTags) {
    const Read read = readAll({"a<think>b</think>c<think>d</think>e"});
    EXPECT_EQ(read.inside, "bd");
    EXPECT_EQ(read.outside, "ace");
    EXPECT_FALSE(read.inThink);
    EXPECT_EQ(read.held, "");
}

TEST(ThinkTags, EveryCutOfTheStreamReadsTheSame) {
    const std::string stream = "Hi <think>plan <b> it</think>done < 3 <thinking> x</think>";
    const Read whole = readAll({stream});
    ASSERT_EQ(whole.inside, "plan <b> it");
    ASSERT_EQ(whole.outside, "Hi done < 3 <thinking> x</think>");
    for (size_t a = 0; a <= stream.size(); ++a) {
        for (size_t b = a; b <= stream.size(); ++b) {
            const Read cut = readAll({stream.substr(0, a), stream.substr(a, b - a), stream.substr(b)});
            EXPECT_EQ(cut.inside, whole.inside) << "cut at " << a << " and " << b;
            EXPECT_EQ(cut.outside + cut.held, whole.outside + whole.held) << "cut at " << a << " and " << b;
            EXPECT_EQ(cut.inThink, whole.inThink) << "cut at " << a << " and " << b;
        }
    }
}

TEST(ThinkTags, OneByteAtATimeReadsTheSame) {
    const std::string stream = "<think>secret</think>Hello <b> world";
    std::vector<std::string> bytes;
    for (char c : stream) bytes.emplace_back(1, c);
    const Read read = readAll(bytes);
    EXPECT_EQ(read.inside, "secret");
    EXPECT_EQ(read.outside, "Hello <b> world");
}

TEST(ThinkTags, APossibleTagStartIsHeldUntilTheNextToken) {
    bool inThink = false;
    std::string held;
    auto parts = splitThinkTags("lo <", inThink, held);
    EXPECT_EQ(parts.outside, "lo ");
    EXPECT_EQ(held, "<");
    parts = splitThinkTags("b>", inThink, held);
    EXPECT_EQ(parts.outside, "<b>");
    EXPECT_EQ(held, "");

    parts = splitThinkTags("x<thi", inThink, held);
    EXPECT_EQ(parts.outside, "x");
    EXPECT_EQ(held, "<thi");
    parts = splitThinkTags("nk>in</thi", inThink, held);
    EXPECT_TRUE(inThink);
    EXPECT_EQ(parts.inside, "in");
    EXPECT_EQ(parts.outside, "");
    EXPECT_EQ(held, "</thi");
    parts = splitThinkTags("nk>out", inThink, held);
    EXPECT_FALSE(inThink);
    EXPECT_EQ(parts.inside, "");
    EXPECT_EQ(parts.outside, "out");
}

TEST(ThinkTags, ALeadingUnclosedBlockIsAllInside) {
    const Read read = readAll({"<think>cut off", " mid-thought"});
    EXPECT_EQ(read.inside, "cut off mid-thought");
    EXPECT_EQ(read.outside, "");
    EXPECT_TRUE(read.inThink);
}

TEST(ThinkTags, LeadingWhitespaceThenATagStartsTheBlock) {
    const Read read = readAll({" \n", "<think>plan</think>", "Answer."});
    EXPECT_EQ(read.inside, "plan");
    EXPECT_EQ(read.outside, " \nAnswer.");
    EXPECT_FALSE(read.inThink);
}

TEST(ThinkTags, ATagSplitAcrossTheFirstChunksIsStillATag) {
    bool inThink = false;
    std::string held;
    auto parts = splitThinkTags("<", inThink, held);
    EXPECT_EQ(parts.outside, "");
    EXPECT_EQ(held, "<");
    parts = splitThinkTags("thi", inThink, held);
    EXPECT_EQ(parts.outside, "");
    EXPECT_EQ(held, "<thi");
    parts = splitThinkTags("nk>plan</think>Answer.", inThink, held);
    EXPECT_EQ(parts.inside, "plan");
    EXPECT_EQ(parts.outside, "Answer.");
    EXPECT_FALSE(inThink);
    EXPECT_EQ(held, "");
}

TEST(ThinkTags, PiecesKeepTheOrderTheyWereWrittenIn) {
    bool inThink = true;
    std::string held;
    const auto parts = splitThinkTags("end of plan</think>Answer<think>again", inThink, held);
    using Piece = std::pair<bool, std::string>;
    EXPECT_EQ(parts.pieces, (std::vector<Piece>{{true, "end of plan"}, {false, "Answer"}, {true, "again"}}));
    EXPECT_EQ(parts.inside, "end of planagain");
    EXPECT_EQ(parts.outside, "Answer");
}

// The live reader still takes a later <think> as reasoning, as the Python agent's stream and the TUI do;
// stripReasoning, which decides the stored answer, does not.
TEST(ThinkTags, AnUnclosedTagKeepsTheRestInside) {
    const Read read = readAll({"answer<think>never", " closed"});
    EXPECT_EQ(read.outside, "answer");
    EXPECT_EQ(read.inside, "never closed");
    EXPECT_TRUE(read.inThink);
}

TEST(ToolEnvelopePreviewTest, NeverStreamsCallArgumentsAtAnyBoundary) {
    for (const std::string call : {"<tool_call>\n<function=pc_app>private", "<function=pc_app>private"}) {
        const std::string input = " \n" + call;
        for (size_t i = 0; i <= input.size(); ++i) {
            gaia::detail::ToolEnvelopePreview preview;
            auto visible = preview.feed(input.substr(0, i));
            visible += preview.feed(input.substr(i));
            EXPECT_EQ(visible + preview.finish(), " \n") << i;
        }
    }
}

TEST(ToolEnvelopePreviewTest, PreservesOrdinaryMarkupAndTruncatedPrefixes) {
    for (const std::string text : {"<think>idea</think>Done", "<toolbox>", "  <to", "Use <tool_call>", "3 < 4"}) {
        gaia::detail::ToolEnvelopePreview preview;
        std::string visible;
        for (const auto c : text) visible += preview.feed(std::string(1, c));
        EXPECT_EQ(visible + preview.finish(), text);
    }
}
