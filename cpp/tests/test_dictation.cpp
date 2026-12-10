// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// What a dictation says: the cases of the Python agent's tests/unit/test_dictation.py,
// so both harnesses read a document the same way.

#include <gtest/gtest.h>

#include <gaia/dictation.h>

#include <algorithm>
#include <chrono>
#include <string>
#include <vector>

using namespace gaia::dictation;

namespace {

const std::string kProse =
    "[Page 1]\nThe Long Walk\nIt rained all morning, and the path by the river was\nslick with leaves. Nobody "
    "else was out.\n\n[Page 2]\nBy noon the sky had cleared.";

// A table as a PDF extracts it: one cell per line.
const std::string kReport =
    "[Page 1]\nQuarterly Review\n1. Sales\nTable 1 lists units sold.\nProduct\nQ2 units\nQ3 units\nSourdough\n2,140\n"
    "3,480\nTrays\n0\n420\nMargin improved to 14%.1 See https://example.com/q3 (ref. HSB-Q3-2026).\n1 Based on the "
    "ledger.";

std::vector<std::string> headings(const std::vector<Block>& blocks) {
    std::vector<std::string> out;
    for (const auto& b : blocks) {
        if (b.heading) out.push_back(b.text);
    }
    return out;
}

}  // namespace

TEST(DictationTest, PlainProseIsReadAsWritten) {
    const auto [form, reasons] = chooseForm(kProse, "auto");
    EXPECT_EQ(form, kAsWritten);
    EXPECT_TRUE(reasons.empty());
}

TEST(DictationTest, AReportIsRewrittenAndSaysWhy) {
    const auto [form, reasons] = chooseForm(kReport, "auto");
    EXPECT_EQ(form, kListening);
    EXPECT_EQ(reasons, (std::vector<std::string>{"tables", "footnotes", "web or email addresses", "reference codes"}));
}

TEST(DictationTest, EachSignalIsEnoughOnItsOwn) {
    const std::vector<std::pair<std::string, std::string>> cases = {
        {"Rows:\nNorth 12 40 7\nSouth 9 31 4\n", "tables"},
        {"| a | b |\n| 1 | 2 |\n", "tables"},
        {"Figure 3 shows the trend.\nFigure 3. Weekly sales.", "charts or figures"},
        {"It grew[1] again.", "footnotes"},
        {"Write to jane@example.com today.", "web or email addresses"},
        {"Order part QX-4471-B now.", "reference codes"},
    };
    for (const auto& [text, reason] : cases) {
        EXPECT_EQ(listeningReasons(text), std::vector<std::string>{reason}) << text;
    }
}

TEST(DictationTest, ANumberAfterAnAbbreviationIsNotAFootnote) {
    for (const char* text : {"See p.14 The table shows it.", "Use No.5 Engine oil.", "Read Fig.3 Below."}) {
        const auto reasons = listeningReasons(text);
        EXPECT_EQ(std::find(reasons.begin(), reasons.end(), "footnotes"), reasons.end()) << text;
    }
}

TEST(DictationTest, OrdinaryHyphensAndCodesThatAreWordsAreNotSignals) {
    for (const char* text : {"A well-known, 30-year-old shop sold 12 loaves and 3 pies in 2026.", "COVID-19 spread fast.",
                             "An A-1 rating.", "Chapter 12-B is short.", "X-ray it."}) {
        EXPECT_TRUE(listeningReasons(text).empty()) << text;
    }
    for (const char* code : {"QX-4471-B", "HSB-Q3-2026", "INV-00123", "ISO-9001"}) {
        EXPECT_EQ(listeningReasons(std::string("See ") + code + " for details."),
                  std::vector<std::string>{"reference codes"});
    }
}

TEST(DictationTest, TextWithNoSpacesDoesNotStallTheRules) {
    // A PDF can extract as one unbroken run; every rule must stay linear and within the stack
    // (std::regex recurses per repetition: "1." and "1,2" once overflowed it).
    for (const std::string run : {"1.", "1,2", "a.b@", "| 1 "}) {
        std::string junk;
        while (junk.size() + run.size() <= kMaxDictationChars) junk += run;
        const auto started = std::chrono::steady_clock::now();
        listeningReasons(junk);
        speechPieces(plainBlocks(junk));
        speechPieces(markdownBlocks(junk));
        EXPECT_LT(std::chrono::steady_clock::now() - started, std::chrono::seconds(60)) << run;
    }
}

TEST(DictationTest, AnExplicitFormIsKeptAndAnUnknownOneRefused) {
    EXPECT_EQ(chooseForm(kReport, "as_written").first, kAsWritten);
    EXPECT_FALSE(chooseForm(kReport, "as_written").second.empty());
    EXPECT_EQ(chooseForm(kProse, "listening").first, kListening);
    try {
        chooseForm(kProse, "summary");
        FAIL() << "an unknown form was accepted";
    } catch (const DictationError& e) {
        EXPECT_NE(std::string(e.what()).find("auto, as_written, listening"), std::string::npos);
    }
}

TEST(DictationTest, PageMarksGoAndASentenceRunsAcrossThePageBreak) {
    const auto blocks = plainBlocks("[Page 1]\nThe path was slick and\n\n[Page 2]\nthe river was high. Done.");
    ASSERT_EQ(blocks.size(), 1u);
    EXPECT_EQ(blocks[0].text, "The path was slick and the river was high. Done.");
}

TEST(DictationTest, HeadingsStandAloneWrappedLinesJoinAndHyphensRejoin) {
    const auto blocks = plainBlocks(kProse);
    ASSERT_EQ(blocks.size(), 3u);
    EXPECT_TRUE(blocks[0].heading);
    EXPECT_EQ(blocks[0].text, "The Long Walk");
    EXPECT_EQ(blocks[1].text,
              "It rained all morning, and the path by the river was slick with leaves. Nobody else was out.");
    EXPECT_EQ(blocks[2].text, "By noon the sky had cleared.");
    EXPECT_EQ(plainBlocks("It was an extra-\nordinary day.")[0].text, "It was an extraordinary day.");
}

TEST(DictationTest, TableCellsAreOneRunNotAHeadingEach) {
    const auto blocks = plainBlocks(kReport);
    EXPECT_EQ(headings(blocks), (std::vector<std::string>{"Quarterly Review", "1. Sales"}));
    bool found = false;
    for (const auto& b : blocks) found |= b.text == "Product, Q2 units, Q3 units, Sourdough, 2,140, 3,480, Trays, 0, 420.";
    EXPECT_TRUE(found);
}

TEST(DictationTest, BulletGlyphsAreNotReadOutButArrowsStay) {
    const auto blocks = plainBlocks("Options considered:\n\x7f Add a second till.\n\xEF\x82\xB7 Open earlier.\n- Close later.");
    ASSERT_EQ(blocks.size(), 1u);
    EXPECT_EQ(blocks[0].text, "Options considered: Add a second till. Open earlier. Close later.");
    EXPECT_EQ(plainBlocks("Go on.\n\xE2\x86\x92 Next step here.")[0].text, "Go on. \xE2\x86\x92 Next step here.");
}

TEST(DictationTest, MarkdownBecomesHeadingsAndPlainSentences) {
    const auto blocks = markdownBlocks("## Results\n\nSales **rose** in [the north](https://x.example).\n- One item\n---\n");
    ASSERT_EQ(blocks.size(), 3u);
    EXPECT_TRUE(blocks[0].heading);
    EXPECT_EQ(blocks[0].text, "Results");
    EXPECT_EQ(blocks[1].text, "Sales rose in the north.");
    EXPECT_EQ(blocks[2].text, "One item");
    EXPECT_EQ(markdownBlocks("[!](u)[x](v)")[0].text, "!x");
    EXPECT_EQ(markdownBlocks("![alt](p.png) [link](u)")[0].text, "alt link");
}

TEST(DictationTest, FormsTheVoiceMisreadsAreRespelled) {
    const std::vector<std::pair<std::string, std::string>> cases = {
        {"It grew 3.5% this year.", "It grew 3 point 5% this year."},
        {"It cost $237.50 in all.", "It cost 237 dollars and 50 cents in all."},
        {"A $1.2 million grant.", "A 1 point 2 million dollars grant."},
        {"See p. 14 and pp. 3-4.", "See page 14 and pages 3-4."},
        {"Margin improved to 14%.1 See the note.", "Margin improved to 14%. See the note."},
        {"It grew[2] again.", "It grew again."},
        {"Use v2.1.3 on 192.168.1.10 now.", "Use version 2 point 1 point 3 on 192 dot 168 dot 1 dot 10 now."},
        {"Open 10\xE2\x80\x93" "12 May, e.g. Jan 5.", "Open 10 to 12 May, for example, January 5."},
        {"Add 1/2 cup, ~5x more vs. before & after #3.",
         "Add one half cup, about 5 times more versus before and after number 3."},
    };
    for (const auto& [written, spoken] : cases) EXPECT_EQ(speakable(written), spoken) << written;
    for (const char* same : {"Born 4.5.2026 at noon.", "COVID-19 spread.", "Rated 5 stars."}) {
        EXPECT_EQ(speakable(same), same);
    }
}

TEST(DictationTest, AHeadingOpensItsOwnPieceAndLongProseSplitsAtSentences) {
    const auto pieces = speechPieces({{"Intro", true}, {"First part.", false}, {"Next", true}, {"Second.", false}});
    EXPECT_EQ(pieces, (std::vector<std::string>{"Intro. First part.", "Next. Second."}));
    std::string prose;
    for (int i = 0; i < 40; ++i) prose += "Sentence number " + std::to_string(i) + " is here. ";
    const auto split = speechPieces({{prose, false}}, 200);
    std::string joined;
    for (const auto& p : split) {
        EXPECT_LE(p.size(), 200u);
        joined += (joined.empty() ? "" : " ") + p;
    }
    EXPECT_EQ(joined + " ", prose);
    EXPECT_TRUE(speechPieces({{"\xC2\xB9", false}, {"  ", false}}).empty());
}

TEST(DictationTest, PageRangesKeepOnlyThosePagesAndSayWhatIsWrong) {
    const std::string three = "[Page 1]\nOne.\n\n[Page 2]\nTwo.\n\n[Page 3]\nThree.";
    EXPECT_EQ(selectPages(three, "2-3", "a.pdf"), "[Page 2]\nTwo.\n\n[Page 3]\nThree.");
    EXPECT_EQ(selectPages(three, "1", "a.pdf"), "[Page 1]\nOne.");
    EXPECT_THROW(selectPages(three, "two", "a.pdf"), DictationError);
    EXPECT_THROW(selectPages(three, "3-1", "a.pdf"), DictationError);
    EXPECT_THROW(selectPages(three, "9", "a.pdf"), DictationError);
    EXPECT_THROW(selectPages("No pages here.", "1", "a.txt"), DictationError);
}

TEST(DictationTest, ADocumentTooLongForOneRunNamesARangeThatFits) {
    std::string page;
    while (page.size() < 33000) page += "word ";
    std::string text;
    for (int n = 1; n <= 8; ++n) text += "[Page " + std::to_string(n) + "]\n" + page + "\n\n";
    const std::string error = tooLongError(text, "book.pdf").what();
    EXPECT_NE(error.find("pages='1-3'"), std::string::npos) << error;
    EXPECT_NE(error.find("longer than one dictation makes"), std::string::npos);
    const std::string unpaged = tooLongError(std::string(130000, 'a'), "x.txt").what();
    EXPECT_NE(unpaged.find("which part"), std::string::npos);
}

TEST(DictationTest, FiguresAreReadFromDigitsAndWords) {
    EXPECT_EQ(figures("Units rose to 13,100."), (std::vector<long long>{13100}));
    EXPECT_EQ(figures("thirteen thousand one hundred"), (std::vector<long long>{13100}));
    EXPECT_EQ(figures("twenty twenty-six"), (std::vector<long long>{2026}));
    EXPECT_EQ(figures("three hundred thirty, six"), (std::vector<long long>{330, 6}));
}

TEST(DictationTest, FigureDifferencesFindInventedAndMissingNumbers) {
    const std::string source = "Sourdough sold 2,140 in Q2 and 3,480 in Q3.";
    EXPECT_EQ(figureDifferences(source, "Sourdough sold 2,140 in the second quarter and 3,480 in the third.").first,
              std::vector<long long>{});
    const auto [invented, missing] = figureDifferences(source, "Sourdough sold 2,410 and then 3,480.");
    EXPECT_EQ(invented, std::vector<long long>{2410});
    EXPECT_EQ(missing, std::vector<long long>{2140});
}

TEST(DictationTest, EachPartIsRewrittenInOrderAndAWrongFigureIsAskedForAgain) {
    std::vector<std::string> prompts;
    std::vector<std::pair<size_t, size_t>> seen;
    const std::string script = rewriteForListening(
        "Units rose to 13,100.", "report",
        [&](const std::string& system, const std::string& prompt) {
            EXPECT_EQ(system, listeningSystemPrompt());
            prompts.push_back(prompt);
            return prompts.size() == 1 ? std::string("Units rose to 13,110.") : std::string("Units rose to 13,100.");
        },
        [&](size_t i, size_t n) { seen.emplace_back(i, n); });
    EXPECT_EQ(script, "Units rose to 13,100.\n");
    ASSERT_EQ(prompts.size(), 2u);
    EXPECT_NE(prompts[0].find("This is the whole document, \"report\"."), std::string::npos);
    EXPECT_NE(prompts[1].find("states 13,110, which the document does not"), std::string::npos);
    EXPECT_NE(prompts[1].find("leaves out 13,100"), std::string::npos);
    EXPECT_EQ(seen, (std::vector<std::pair<size_t, size_t>>{{1, 1}}));

    std::vector<std::string> parts;
    for (int n = 1; n <= 3; ++n) parts.push_back("[Page " + std::to_string(n) + "]\n" + std::string(400, 'a'));
    std::vector<std::string> asked;
    rewriteForListening(parts[0] + "\n" + parts[1] + "\n" + parts[2], "report",
                        [&](const std::string&, const std::string& p) {
                            asked.push_back(p);
                            return "Script for part " + std::to_string(asked.size()) + ".";
                        },
                        {}, nullptr, 500);
    ASSERT_EQ(asked.size(), 3u);
    EXPECT_NE(asked[0].find("part 1 of 3 of the document \"report\""), std::string::npos);
    EXPECT_NE(asked[1].find("Script for part 1."), std::string::npos);
    EXPECT_NE(asked[1].find("no greeting"), std::string::npos);
}

TEST(DictationTest, AnEmptyReplyOrAFigureStillInventedFailsTheRewrite) {
    EXPECT_THROW(rewriteForListening("Some text.", "doc", [](const std::string&, const std::string&) { return ""; }),
                 DictationError);
    EXPECT_THROW(rewriteForListening("Units rose to 13,100.", "doc",
                                     [](const std::string&, const std::string&) { return "Units rose to 99,999."; }),
                 DictationError);
    std::vector<long long> leftOut;
    const std::string script = rewriteForListening(
        "It rained in the spring of 2026.", "doc",
        [](const std::string&, const std::string&) { return "It rained in the spring."; }, {}, &leftOut);
    EXPECT_EQ(script, "It rained in the spring.\n");
    EXPECT_EQ(leftOut, std::vector<long long>{2026});
}
