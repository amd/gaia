// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The unattended check's pieces: the ledger of choices read from reasoning, the checklist file,
// and the words of each stage.

#include <gtest/gtest.h>

#include <chrono>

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

// A long run of text with no sentence end (pasted code, a table) is read from its end only: the
// either/or pattern took 813 ms on 4 KB of it, per flush.
TEST(DecisionLedgerTest, ALongSentenceIsReadQuicklyFromItsEnd) {
    DecisionLedger ledger;
    std::string text;
    while (text.size() < 4000) text += "should the value a or the value b or c ";
    const auto start = std::chrono::steady_clock::now();
    for (int i = 0; i < 8; ++i) {
        ledger.setStep(i + 1);
        ledger.feed(text);
        ledger.flush();
    }
    const auto ms =
        std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() - start).count();
    EXPECT_LT(ms, 400) << "eight 4 KB sentences took " << ms << " ms";
    ledger.feed(text + "Alternatively, `parse` could return None instead of raising.");
    ledger.flush();
    bool found = false;
    for (const auto& p : ledger.points()) found |= p.text.find("could return None") != std::string::npos;
    EXPECT_TRUE(found) << "the end of a long sentence is still read";
}

TEST(DecisionReplay, TheNoteQuotesEachChoiceAndAsksForEvidence) {
    EXPECT_EQ(decisionReplayNote({}), "");
    const std::string note = decisionReplayNote({{35, "Alternatively, <add sel> could point at the parent.", 3},
                                                 {65, "I'll keep it simple.", 2}});
    EXPECT_NE(note.find("- step 35: \"Alternatively, <add sel> could point at the parent.\""), std::string::npos);
    EXPECT_NE(note.find("- step 65:"), std::string::npos);
    EXPECT_NE(note.find("evidence for it outside your own code"), std::string::npos) << note;
}

// The rules for an open choice: evidence in order; both forms only where accepting both is harmless,
// never a rule the task doesn't state (the old text said both "implement both" and "never invent").
TEST(DecisionReplay, TheOpenChoiceRulesDontContradictThemselves) {
    const std::string rules = openChoiceRules();
    EXPECT_NE(rules.find("a standard or format the task names"), std::string::npos);
    EXPECT_NE(rules.find("how sibling code in this repository does it"), std::string::npos);
    EXPECT_NE(rules.find("accepting both forms is harmless"), std::string::npos);
    EXPECT_NE(rules.find("never add a rule the task doesn't state"), std::string::npos);
    EXPECT_EQ(rules.find("implement both"), std::string::npos);
    EXPECT_LT(rules.size(), 520u) << rules.size();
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
    EXPECT_EQ(withFile.rfind("[Check before finishing] Check this turn's work", 0), 0u);
    EXPECT_NE(withFile.find("With one tool call, write the checklist to `/tmp/gaia-checklist-1.md`"),
              std::string::npos)
        << withFile;
    EXPECT_NE(withFile.find("R1 | \"the task's own words\" | test:"), std::string::npos);
    EXPECT_NE(withFile.find("A few per reply"), std::string::npos);
    const std::string noFile = requirementsCheckNote("");
    EXPECT_EQ(noFile.find("to the file"), std::string::npos) << noFile;
    EXPECT_NE(noFile.find("list the checklist"), std::string::npos) << noFile;
    // Short enough to act on: with a checklist file and no replayed choices, about 1,050 characters.
    EXPECT_LT(withFile.size(), 1150u) << withFile.size();
}

// One general check, not a list of past tasks: no single benchmark's details, the whole suite asked
// for once, and short enough to act on (it was 3,871 characters).
TEST(RequirementsCheck, TheNoteIsShortGeneralAndAsksForTheWholeSuiteOnce) {
    const std::string note = requirementsCheckNote("/tmp/gaia-checklist-1.md");
    EXPECT_LT(note.size(), 2000u) << note.size();
    for (const char* residue : {"cargo", "grader", "grade", "hundreds of KB", "buffer", "hidden tests may replace",
                                "part of a sequence", "remove them", "Hidden tests", "Nobody", "concurrency",
                                "formula", "two ends"}) {
        EXPECT_EQ(note.find(residue), std::string::npos) << residue;
    }
    size_t suites = 0;
    for (size_t at = note.find("whole"); at != std::string::npos; at = note.find("whole", at + 1)) {
        suites += note.compare(at, 11, "whole exist") == 0 || note.compare(at, 11, "whole suite") == 0;
    }
    EXPECT_EQ(suites, 1u) << note;
    // The rules for open choices come with it, and the replayed choices when there are any.
    EXPECT_NE(note.find("Where the task leaves a choice open"), std::string::npos);
    EXPECT_EQ(note.find("While working you weighed"), std::string::npos);
    const std::string withChoices =
        requirementsCheckNote("", {{12, "Should it raise? The task doesn't say; I'll return None.", 6}});
    EXPECT_NE(withChoices.find("- step 12: \"Should it raise?"), std::string::npos) << withChoices;
    EXPECT_LT(withChoices.find("While working"), withChoices.find("Where the task leaves"));
    EXPECT_EQ(withChoices.rfind("Then give your whole final answer again, with the result itself in it."),
              withChoices.size() - 70);
}

// The stages run once each, in their order: the first with something sends the answer back, and the
// next answer goes on from the stage after it.
TEST(FinishChecks, EachStageRunsOnceInOrder) {
    std::vector<std::string> calls;
    const auto stage = [&calls](const std::string& name, bool sends) {
        return std::make_pair(name, FinishChecks::Stage([&calls, name, sends](const std::string& answer)
                                                            -> std::optional<FinishChecks::SendBack> {
                                  calls.push_back(name + ":" + answer);
                                  if (!sends) return std::nullopt;
                                  return FinishChecks::SendBack{"message " + name, name};
                              }));
    };
    FinishChecks checks({stage("a", false), stage("b", true), stage("c", true), stage("d", false)});
    EXPECT_FALSE(checks.ran("a"));
    const auto first = checks.next("one");
    ASSERT_TRUE(first);
    EXPECT_EQ(first->message, "message b");
    EXPECT_TRUE(checks.ran("b"));
    EXPECT_FALSE(checks.ran("c"));
    EXPECT_EQ(checks.answerSentBack(), "one");
    const auto second = checks.next("two");
    ASSERT_TRUE(second);
    EXPECT_EQ(second->logged, "c");
    EXPECT_FALSE(checks.next("three"));
    EXPECT_FALSE(checks.next("four"));
    EXPECT_EQ(calls, (std::vector<std::string>{"a:one", "b:one", "c:two", "d:three"})) << "each once";
    EXPECT_EQ(checks.answerSentBack(), "two") << "the last answer sent back";
}
