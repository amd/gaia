// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The cases mirror gaiapy's tests/unit/audio/test_dictation.py where the rule is the same.

#include <gtest/gtest.h>

#include <gaia/dictation.h>

using namespace gaia::dictation;

namespace {

std::vector<std::string> texts(const std::vector<Block>& blocks) {
    std::vector<std::string> out;
    for (const Block& b : blocks) out.push_back((b.heading ? "# " : "") + b.text);
    return out;
}

}  // namespace

TEST(DictationTest, PlainProseIsReadAsWrittenAndTablesFootnotesAndLinksAreRewritten) {
    EXPECT_EQ(chooseForm("The meeting went well. Everyone agreed on the plan.").first, kAsWritten);
    const auto table = chooseForm("Region | Q1 | Q2 | Q3\nNorth | 120 | 130 | 145\nSouth | 98 | 101 | 110");
    EXPECT_EQ(table.first, kListening);
    EXPECT_EQ(table.second, std::vector<std::string>{"tables"});
    EXPECT_EQ(listeningReasons("Sales rose 4%.[1] The rest held."), std::vector<std::string>{"footnotes"});
    EXPECT_EQ(listeningReasons("Sales rose sharply.3 The rest held."), std::vector<std::string>{"footnotes"});
    EXPECT_TRUE(listeningReasons("See p.3 For details.").empty()) << "a page reference is not a note mark";
    EXPECT_EQ(listeningReasons("Details at https://example.com/report today."),
              std::vector<std::string>{"web or email addresses"});
    EXPECT_EQ(listeningReasons("Order part QX-4471-B before Friday."), std::vector<std::string>{"reference codes"});
    EXPECT_TRUE(listeningReasons("COVID-19 and A-1 are ordinary words.").empty());
    EXPECT_EQ(listeningReasons("Figure 3 shows the trend."), std::vector<std::string>{"charts or figures"});
    EXPECT_EQ(chooseForm("Region | Q1 | Q2 | Q3\nNorth | 120 | 130 | 145\nSouth | 98 | 101 | 110", "as_written").first,
              kAsWritten);
    EXPECT_THROW(chooseForm("x", "summary"), DictationError);
}

TEST(DictationTest, PagesAreSplitSelectedAndATooLongDocumentNamesARangeThatFits) {
    const std::string doc = "Cover\n[Page 1]\nOne.\n[Page 2]\nTwo.\n[Page 3]\nThree.";
    const auto pages = splitPages(doc);
    ASSERT_EQ(pages.size(), 4u);
    EXPECT_FALSE(pages[0].first.has_value());
    EXPECT_EQ(pages[0].second, "Cover");
    EXPECT_EQ(*pages[2].first, 2);
    EXPECT_EQ(pages[2].second, "Two.");
    EXPECT_EQ(selectPages(doc, "2-3", "doc.pdf"), "[Page 2]\nTwo.\n\n[Page 3]\nThree.");
    EXPECT_EQ(parsePageRange(" 4 "), std::make_pair(4, 4));
    EXPECT_EQ(parsePageRange("3\xE2\x80\x93" "10"), std::make_pair(3, 10));
    EXPECT_THROW(parsePageRange("10-3"), DictationError);
    EXPECT_THROW(parsePageRange("0"), DictationError);
    EXPECT_THROW(parsePageRange("all"), DictationError);
    EXPECT_THROW(selectPages(doc, "9", "doc.pdf"), DictationError);
    EXPECT_THROW(selectPages("no pages here", "1", "notes.txt"), DictationError);

    std::string longDoc;
    const std::string page(50000, 'a');
    for (int n = 1; n <= 5; ++n) longDoc += "[Page " + std::to_string(n) + "]\n" + page + "\n";
    const std::string why = tooLongError(longDoc, "big.pdf").what();
    EXPECT_NE(why.find("pages='1-2' fits in one"), std::string::npos) << why;
}

TEST(DictationTest, PlainBlocksJoinWrappedLinesDropPageNumbersAndKeepHeadings) {
    const std::string page =
        "[Page 1]\nQuarterly Review\nThe team shipped the new\nbuild on time and under bud-\nget.\n\n"
        "Next Steps\nWe will hire two engineers.\n1";
    EXPECT_EQ(texts(plainBlocks(page)),
              (std::vector<std::string>{"# Quarterly Review", "The team shipped the new build on time and under budget.",
                                        "# Next Steps", "We will hire two engineers."}));
    // A page break in mid-sentence does not end the paragraph.
    EXPECT_EQ(texts(plainBlocks("[Page 1]\nThe results were\n[Page 2]\nbetter than planned.")),
              std::vector<std::string>{"The results were better than planned."});
    // Table cells that arrive one per line are read as one run.
    EXPECT_EQ(texts(plainBlocks("Totals follow.\n120\n130\n145\n160\nThat is all.")),
              (std::vector<std::string>{"Totals follow.", "120, 130, 145, 160.", "That is all."}));
    EXPECT_EQ(texts(plainBlocks("\xE2\x80\xA2 First point here.\n- Second point here.")),
              std::vector<std::string>{"First point here. Second point here."});
}

TEST(DictationTest, MarkdownBlocksDropFormattingAndLinks) {
    const std::string md = "# Plan *for* Q3\n\nRead the **full** [report](https://x.example/r).\n\n- One item\n2. Two item\n---\nDone `now`.";
    EXPECT_EQ(texts(markdownBlocks(md)),
              (std::vector<std::string>{"# Plan for Q3", "Read the full report.", "One item", "Two item", "Done now."}));
    EXPECT_EQ(texts(markdownBlocks("## C#")), std::vector<std::string>{"# C"});
}

TEST(DictationTest, SpeakableRewritesWhatTheVoiceMisreads) {
    EXPECT_EQ(speakable("Growth was 3.5 percent."), "Growth was 3 point 5 percent.");
    EXPECT_EQ(speakable("It cost $237.50 in total."), "It cost 237 dollars and 50 cents in total.");
    EXPECT_EQ(speakable("It cost $12.00 flat."), "It cost 12 dollars flat.");
    EXPECT_EQ(speakable("Revenue hit $4.2 billion."), "Revenue hit 4 point 2 billion dollars.");
    EXPECT_EQ(speakable("A $5 million deal."), "A 5 million dollars deal.");
    EXPECT_EQ(speakable("See p. 14 and pp. 20 to 22."), "See page 14 and pages 20 to 22.");
    EXPECT_EQ(speakable("Sales rose 4%.[1] The rest held."), "Sales rose 4%. The rest held.");
    EXPECT_EQ(speakable("Sales rose sharply.3 The rest held."), "Sales rose sharply. The rest held.");
    EXPECT_EQ(speakable("Upgrade to v2.4.1 now."), "Upgrade to version 2 point 4 point 1 now.");
    EXPECT_EQ(speakable("Ping 10.0.0.1 first."), "Ping 10 dot 0 dot 0 dot 1 first.");
    EXPECT_EQ(speakable("Due 12.05.2026 please."), "Due 12.05.2026 please.") << "a date is not a dotted number";
    EXPECT_EQ(speakable("Meet Aug 4 at noon."), "Meet August 4 at noon.");
    EXPECT_EQ(speakable("Add 1/2 a cup."), "Add one half a cup.");
    EXPECT_EQ(speakable("Pages 10\xE2\x80\x93" "12 cover it."), "Pages 10 to 12 cover it.");
    EXPECT_EQ(speakable("It is 3x faster, e.g. on Linux."), "It is 3 times faster, for example, on Linux.");
    EXPECT_EQ(speakable("Ticket #42 & more"), "Ticket number 42 and more");
    EXPECT_EQ(speakable("Visit https://example.com today."), "Visit example.com today.");
    EXPECT_EQ(speakable("A  wide\t\tgap."), "A wide gap.");
}

TEST(DictationTest, SpeechPiecesStartAtHeadingsAndStayUnderTheLimit) {
    const std::vector<Block> blocks = {{"Intro", true}, {"First sentence here. Second one too.", false},
                                       {"Results", true}, {"It went 3.5 times better.", false}};
    EXPECT_EQ(speechPieces(blocks),
              (std::vector<std::string>{"Intro. First sentence here. Second one too.",
                                        "Results. It went 3 point 5 times better."}));
    std::string prose;
    for (int i = 0; i < 100; ++i) prose += "This sentence is here to fill space. ";
    for (const std::string& p : speechPieces({{prose, false}}, 200)) EXPECT_LE(p.size(), 200u);
    EXPECT_NEAR(spokenMinutes({std::string("one two three")}), 3.0 / 150, 1e-9);
}

TEST(DictationTest, FiguresReadDigitsAndEnglishWordsAlike) {
    EXPECT_EQ(figures("13,100 and thirteen thousand one hundred"), (std::vector<std::string>{"13100", "13100"}));
    EXPECT_EQ(figures("twenty-two, then two twenty"), (std::vector<std::string>{"22", "2", "20"}));
    EXPECT_EQ(figures("in twenty twenty-six"), std::vector<std::string>{"2026"});
    EXPECT_EQ(figures("[Page 7]\nthe third item, 007"), (std::vector<std::string>{"3", "7"}))
        << "page marks are not figures";
    EXPECT_EQ(figures("three hundred and five"), std::vector<std::string>{"305"});
    EXPECT_EQ(withCommas("1234567"), "1,234,567");
    EXPECT_EQ(withCommas("12"), "12");
}

TEST(DictationTest, FigureDifferencesFindInventedAndMissingNumbers) {
    const auto [invented, missing] = figureDifferences("[Page 4]\nRevenue was 13,100 and costs 2,500 in 2026.",
                                                       "Revenue was thirteen thousand one hundred and costs 2,600.");
    EXPECT_EQ(invented, std::vector<std::string>{"2600"});
    EXPECT_EQ(missing, (std::vector<std::string>{"2026", "2500"}));
    // "10k" read as 10000 and "FY26" read as 2026 are the source's own numbers; a code said digit by digit still counts.
    const auto ok = figureDifferences("A 10k budget for FY26, part 4471.", "A 10000 budget for 2026, part 4 4 7 1.");
    EXPECT_TRUE(ok.first.empty());
    EXPECT_TRUE(ok.second.empty());
}

TEST(DictationTest, RewriteParts) {
    const auto parts = rewriteParts("[Page 1]\n" + std::string(30, 'a') + "\n[Page 2]\n" + std::string(30, 'b'), 40);
    ASSERT_EQ(parts.size(), 2u);
    EXPECT_EQ(parts[0], std::string(30, 'a'));
    std::string line;
    for (int i = 0; i < 20; ++i) line += "word ";
    for (const std::string& p : rewriteParts(line, 30)) EXPECT_LE(p.size(), 30u);
}

TEST(DictationTest, TheRewriteRetriesWrongFiguresOnceAndRefusesInventedOnes) {
    const std::string text = "[Page 1]\nRevenue | 120 | 130 | 145\nCosts | 90 | 95 | 99";
    int calls = 0;
    const std::string script = rewriteForListening(text, "report", [&](const std::string& system, const std::string& prompt) {
        EXPECT_EQ(system, listeningSystemPrompt());
        ++calls;
        if (calls == 1) {
            EXPECT_NE(prompt.find("This is the whole document, \"report\"."), std::string::npos);
            return std::string("Revenue was 120, 130 and 145. Costs were 90 and 95.");
        }
        EXPECT_NE(prompt.find("it leaves out 99 from the document"), std::string::npos) << prompt;
        return std::string("Revenue was 120, 130 and 145. Costs were 90, 95 and 99.");
    });
    EXPECT_EQ(calls, 2);
    EXPECT_EQ(script, "Revenue was 120, 130 and 145. Costs were 90, 95 and 99.\n");

    std::vector<std::string> leftOut;
    rewriteForListening(text, "report", [](const std::string&, const std::string&) {
        return std::string("Revenue was 120, 130 and 145. Costs were 90 and 95.");
    }, {}, &leftOut);
    EXPECT_EQ(leftOut, std::vector<std::string>{"99"}) << "a figure dropped twice is reported, not fatal";

    EXPECT_THROW(rewriteForListening(text, "report", [](const std::string&, const std::string&) {
        return std::string("Revenue was 999.");
    }), DictationError);
    EXPECT_THROW(rewriteForListening(text, "report", [](const std::string&, const std::string&) { return std::string("  "); }),
                 DictationError);
}

TEST(DictationTest, HostileInputDoesNotHangOrCrash) {
    const std::string longRun(400000, 'x');
    EXPECT_NO_THROW(listeningReasons(longRun));
    EXPECT_NO_THROW(speakable(std::string(200000, '1') + ".5"));
    EXPECT_NO_THROW(plainBlocks(std::string(100000, '*')));
    EXPECT_NO_THROW(markdownBlocks(std::string(50000, '[') + "](" + std::string(50000, ')')));
    EXPECT_EQ(speakable("x" + [] {
                  std::string marks;
                  for (int i = 0; i < 50000; ++i) marks += "\xC2\xB9";
                  return marks;
              }()),
              "x");
    EXPECT_NO_THROW(figures("nine hundred hundred hundred hundred hundred hundred hundred hundred hundred hundred billion"));
}

// tests/fixtures/dictation_parity.json holds gaiapy's answers for the same inputs;
// tests/unit/test_gaiacpp_dictation_parity.py keeps it current.
#include <filesystem>
#include <fstream>

#include <nlohmann/json.hpp>

TEST(DictationParity, EveryCaseMatchesGaiapy) {
    std::ifstream in(std::filesystem::path(GAIA_REPO_FIXTURES_DIR) / "dictation_parity.json");
    ASSERT_TRUE(in) << "tests/fixtures/dictation_parity.json is missing";
    const nlohmann::json cases = nlohmann::json::parse(in);
    const auto asJson = [](const std::vector<Block>& blocks) {
        nlohmann::json out = nlohmann::json::array();
        for (const Block& b : blocks) out.push_back({b.text, b.heading});
        return out;
    };
    for (const auto& c : cases.at("speakable")) EXPECT_EQ(speakable(c[0]), c[1].get<std::string>()) << c[0];
    for (const auto& c : cases.at("plain_blocks")) EXPECT_EQ(asJson(plainBlocks(c[0])), c[1]) << c[0];
    for (const auto& c : cases.at("markdown_blocks")) EXPECT_EQ(asJson(markdownBlocks(c[0])), c[1]) << c[0];
    for (const auto& c : cases.at("listening_reasons")) {
        EXPECT_EQ(nlohmann::json(listeningReasons(c[0])), c[1]) << c[0];
    }
    for (const auto& c : cases.at("figures")) EXPECT_EQ(nlohmann::json(figures(c[0])), c[1]) << c[0];
    for (const auto& c : cases.at("figure_differences")) {
        const auto [invented, missing] = figureDifferences(c[0], c[1]);
        EXPECT_EQ(nlohmann::json({invented, missing}), c[2]) << c[1];
    }
    for (const auto& c : cases.at("select_pages")) {
        EXPECT_EQ(selectPages(c[0], c[1], "doc.pdf"), c[2].get<std::string>()) << c[1];
    }
}
