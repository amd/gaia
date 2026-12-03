// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The unattended check's pieces: the ledger of choices read from reasoning, the checklist file,
// and the words of each stage.

#include <gtest/gtest.h>

#include <gaia/final_check.h>

using namespace gaia;

namespace {
std::vector<std::string> textsOf(const DecisionLedger& ledger) {
    std::vector<std::string> out;
    for (const auto& p : ledger.points()) out.push_back(p.text);
    return out;
}
}  // namespace

// Sentences from the DeepSWE v1.1 traces where the passing reading was weighed and dropped.
TEST(DecisionLedger, ChoicesWeighedInTheTracesAreKept) {
    for (const char* weighed : {
             // etree, calls 35-37
             "Alternatively, <add sel> could point at the parent element, as RFC 5261 does.",
             // katex, call 36
             "If the tests check for `.vertical-separator` spans, the grid layout would fail; let me not worry.",
             // helm, call 19
             "Should MergeStrategies live on action.Install or on values.Options?",
             // adaptix, call 156
             "I could collect the errors for consistency with DebugTrail.ALL, but I'll keep it simple.",
             // aiomonitor, call 51
             "Hidden tests might call /api/snapshot/save instead of POST /api/snapshot.",
             // fd: a tie-break from memory
             "For simplicity I'll go with natord's fewer-leading-zeros rule as the tie-break.",
             // csstree
             "Hmm, but border could also mean width/style/color rather than the four sides.",
         }) {
        EXPECT_GE(DecisionLedger::score(weighed), 2) << weighed;
    }
}

TEST(DecisionLedger, OrdinaryNarrationIsNotAChoice) {
    for (const char* plain : {"Let me run the tests again.", "Now I'll read src/config.py to see the parser.",
                              "The suite passes: 2854 passed in 41s.", "OK.", "Either.",
                              "I need to add the field to the struct and update the constructor."}) {
        EXPECT_EQ(DecisionLedger::score(plain), 0) << plain;
    }
}

TEST(DecisionLedger, StreamedPiecesAreReadAsSentencesWithTheirStep) {
    DecisionLedger ledger;
    ledger.setStep(3);
    ledger.feed("Let me look at the code. Alternatively, the sel");
    ledger.feed("ector could point at the parent");
    ledger.feed(" element, as the RFC says.\nNow edit.");
    ledger.setStep(9);  // ends the sentence in progress
    ledger.feed("Should it raise or return None? I'll assume it raises");
    ledger.flush();
    ASSERT_EQ(ledger.points().size(), 2u) << ::testing::PrintToString(textsOf(ledger));
    EXPECT_EQ(ledger.points()[0].step, 3);
    EXPECT_EQ(ledger.points()[0].text, "Alternatively, the selector could point at the parent element, as the RFC says.");
    EXPECT_EQ(ledger.points()[1].step, 9);
    EXPECT_NE(ledger.points()[1].text.find("Should it raise"), std::string::npos);
}

// csstree looped on the same "Hmm, but" for pages: one point, at its plainest.
TEST(DecisionLedger, AChoiceWeighedAgainIsOnePoint) {
    DecisionLedger ledger;
    for (int i = 0; i < 20; ++i) {
        ledger.setStep(i);
        ledger.feed("Hmm, but should border expand to width, style and color instead of four sides?\n");
    }
    ledger.flush();
    EXPECT_EQ(ledger.points().size(), 1u);
}

TEST(DecisionLedger, ItKeepsAtMostItsLimitAndReplaysThePlainestInStepOrder) {
    DecisionLedger ledger;
    for (int i = 0; i < 200; ++i) {
        ledger.setStep(i);
        const std::string n = std::to_string(i);
        ledger.feed("Alternatively alpha" + n + " beta" + n + " gamma" + n + " delta" + n + " could mean epsilon" + n + ".\n");
    }
    ledger.setStep(500);
    ledger.feed("Should `parse_config()` return a plain dict, or keep it simple with ConfigValues?\n");
    ledger.flush();
    EXPECT_LE(ledger.points().size(), DecisionLedger::kMaxPoints);
    const auto replay = ledger.forReplay(8);
    ASSERT_EQ(replay.size(), 8u);
    for (size_t i = 1; i < replay.size(); ++i) EXPECT_LE(replay[i - 1].step, replay[i].step);
    EXPECT_EQ(replay.back().step, 500) << "the plainest choice (weighed, settled by taste, naming code) is replayed";
}

// fixed13 rerun: the replay was 8 early "Hmm, but" lines, and the choices that failed were missing.
TEST(DecisionLedger, MusingIsNotAChoiceButAQuestionSettledLaterIs) {
    EXPECT_EQ(DecisionLedger::score("Hmm, but the constructor currently sets `filteredOptions = [...options]`."), 0);
    EXPECT_EQ(DecisionLedger::score("Hmm, but `_render` is the render function."), 0);
    DecisionLedger ledger;
    ledger.setStep(45);
    // clack: the error display the hidden test checks, left out because the task didn't mention it.
    ledger.feed("Hmm, but there's a loadError. Should we show the error? The requirement doesn't mention showing "
                "loadError in the wrapper. Let me not. Now the next part.\n");
    ledger.setStep(53);
    // expr: the retry reading the hidden test takes, dismissed as unlikely.
    ledger.feed("Hmm, but wait, what if the test is `try { retry } catch { \"caught\" }` and expects \"caught\"? "
                "Unlikely. Let me go with uncatchable.\n");
    ledger.setStep(70);
    // bandit: an empty region taken as right.
    ledger.feed("Hmm, but should auto-end consider the directive line's own indent? E.g., begin at line 5 indent 4. "
                "Line 6 indent 0 (dedent). Then region ends before line 6, covering nothing. That seems right.\n");
    ledger.flush();
    const auto replay = ledger.forReplay(8);
    ASSERT_EQ(replay.size(), 3u) << ::testing::PrintToString(textsOf(ledger));
    EXPECT_EQ(replay[0].text,
              "Should we show the error? The requirement doesn't mention showing loadError in the wrapper.");
    EXPECT_NE(replay[1].text.find("expects \"caught\"? Unlikely. Let me go with uncatchable."), std::string::npos)
        << replay[1].text;
    EXPECT_NE(replay[2].text.find("should auto-end"), std::string::npos) << replay[2].text;
    EXPECT_NE(replay[2].text.find("That seems right."), std::string::npos) << replay[2].text;
    for (const auto& p : replay) EXPECT_GE(p.score, 5);
}

// A question answered from memory: weaker than one settled by taste, but kept when it names code.
TEST(DecisionLedger, AQuestionAboutTheCodeTakenAsFineIsKept) {
    DecisionLedger ledger;
    ledger.setStep(39);
    ledger.feed("`Predicate.hasProperty(response, Stream.StreamTypeId)` — does `HttpServerResponse` have "
                "`StreamTypeId`? No. Good.\n");
    ledger.flush();
    ASSERT_EQ(ledger.points().size(), 1u);
    EXPECT_EQ(ledger.points()[0].score, 3);
    EXPECT_NE(ledger.points()[0].text.find("No. Good."), std::string::npos);
}

// Early musing must not shut out later decisions: equals go to the later one, and one step gives
// at most two of the replayed points.
TEST(DecisionLedger, LaterDecisionsWinTiesAndOneStepCannotFillTheReplay) {
    DecisionLedger ledger;
    ledger.setStep(8);
    for (int i = 0; i < 70; ++i) {
        const std::string n = std::to_string(i);
        ledger.feed("Alternatively alpha" + n + " beta" + n + " gamma" + n + " could mean delta" + n + ".\n");
    }
    ledger.setStep(90);
    ledger.feed("Alternatively the omega handler could mean the sigma path for zeta.\n");
    ledger.flush();
    ASSERT_EQ(ledger.points().size(), DecisionLedger::kMaxPoints);
    EXPECT_EQ(ledger.points().back().step, 90) << "a full ledger still takes a later point of equal weight";
    const auto replay = ledger.forReplay(8);
    ASSERT_EQ(replay.size(), 3u);
    EXPECT_EQ(replay[0].step, 8);
    EXPECT_EQ(replay[1].step, 8);
    EXPECT_EQ(replay[2].step, 90);
}

TEST(DecisionLedger, ClearForgetsEverything) {
    DecisionLedger ledger;
    ledger.feed("Alternatively the field could live on the Install action.\n");
    ledger.flush();
    ASSERT_FALSE(ledger.points().empty());
    ledger.clear();
    EXPECT_TRUE(ledger.points().empty());
    ledger.flush();
    EXPECT_TRUE(ledger.points().empty());
}

TEST(DecisionReplay, TheNoteQuotesEachChoiceAndAsksForEvidence) {
    EXPECT_EQ(decisionReplayNote({}), "");
    const std::string note = decisionReplayNote({{35, "Alternatively, <add sel> could point at the parent.", 3},
                                                 {65, "I'll keep it simple.", 2}});
    EXPECT_EQ(note.rfind("[Check before finishing: open choices]", 0), 0u) << note;
    EXPECT_NE(note.find("- step 35: \"Alternatively, <add sel> could point at the parent.\""), std::string::npos);
    EXPECT_NE(note.find("- step 65:"), std::string::npos);
    // The order of evidence, implementing both, and the standing rules.
    EXPECT_NE(note.find("a standard, namespace or format the task names"), std::string::npos);
    EXPECT_NE(note.find("how sibling code in this repository does the same thing"), std::string::npos);
    EXPECT_NE(note.find("implement both"), std::string::npos);
    EXPECT_NE(note.find("Never invent behaviour the task doesn't state"), std::string::npos);
    EXPECT_NE(note.find("Extending existing code keeps its conventions"), std::string::npos);
    EXPECT_NE(note.find("whole final answer again"), std::string::npos);
}

TEST(Checklist, LinesAreReadWithTheirTestAndStatus) {
    const auto items = parseChecklist(
        "# Checklist\n"
        "R1 | \"returns a plain object\" | test: test_parse_returns_record | status: pass\r\n"
        "- R2 | \"close the response\" | test: test_close_on_error | status: FAIL\n"
        "* [x] **R3** | \"border expands to width/style/color\" | tests: none | status: untested\n"
        "notes: R4 is not a line that starts with an id\n"
        "R10 | \"docs mention it\" | status: n/a (wording only)\n");
    ASSERT_EQ(items.size(), 4u);
    EXPECT_EQ(items[0].id, "R1");
    EXPECT_EQ(items[0].test, "test_parse_returns_record");
    EXPECT_EQ(items[0].status, "pass");
    EXPECT_EQ(items[1].id, "R2");
    EXPECT_EQ(items[1].status, "fail");
    EXPECT_EQ(items[2].id, "R3");
    EXPECT_EQ(items[2].test, "none");
    EXPECT_EQ(items[3].id, "R10");
    EXPECT_EQ(items[3].status, "n/a");
}

TEST(Checklist, GapsNameEachItemWithNoPassingTest) {
    const std::string path = "/tmp/gaia-checklist-1.md";
    EXPECT_EQ(checklistGaps(parseChecklist("R1 | \"a\" | test: t1 | status: pass\nR2 | \"b\" | status: n/a\n"), path), "");
    const std::string gaps = checklistGaps(parseChecklist("R1 | \"a\" | test: t1 | status: pass\n"
                                                          "R2 | \"b\" | test: t2 | status: fail\n"
                                                          "R3 | \"c\" | test: none | status: pass\n"
                                                          "R4 | \"d\" | test: t4\n"),
                                           path);
    EXPECT_NE(gaps.find("R2 (status: fail)"), std::string::npos) << gaps;
    EXPECT_NE(gaps.find("R3 (no test named)"), std::string::npos) << gaps;
    EXPECT_NE(gaps.find("R4 (status: none)"), std::string::npos) << gaps;
    EXPECT_EQ(gaps.find("R1 "), std::string::npos) << gaps;
    EXPECT_NE(gaps.find(path), std::string::npos);
    // cliffy: the reasoning ran to the cap and no checklist was ever written.
    const std::string missing = checklistGaps({}, path);
    EXPECT_NE(missing.find("There is no checklist in " + path), std::string::npos) << missing;
}

TEST(RequirementsCheck, TheChecklistComesFirstInOneToolCall) {
    const std::string withFile = requirementsCheckNote("/tmp/gaia-checklist-1.md");
    EXPECT_EQ(withFile.rfind("[Check before finishing] Nobody can check", 0), 0u);
    EXPECT_NE(withFile.find("with one tool call and little reasoning, write the checklist to the file "
                            "/tmp/gaia-checklist-1.md"),
              std::string::npos)
        << withFile;
    EXPECT_NE(withFile.find("R1 | \"the task's own words\" | test:"), std::string::npos);
    EXPECT_NE(withFile.find("a few per reply"), std::string::npos);
    // httpx-streaming: close was only checked on the success path. anko: the repo's test idiom.
    EXPECT_NE(withFile.find("error and early-exit paths of every promise"), std::string::npos);
    EXPECT_NE(withFile.find("the repository's own test helpers"), std::string::npos);
    const std::string noFile = requirementsCheckNote("");
    EXPECT_EQ(noFile.find("to the file"), std::string::npos) << noFile;
    EXPECT_NE(noFile.find("list the checklist"), std::string::npos) << noFile;
}
