// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The plan tracker: parsing a plan and ticking it from tool results alone.
// Mirrors tests/unit/agents/test_plan_tracker.py, so the two harnesses agree.

#include <gtest/gtest.h>

#include <gaia/plan_tracker.h>

#include <random>
#include <set>
#include <string>
#include <vector>

using namespace gaia;

namespace {

using Status = PlanTracker::Status;
using Steps = std::vector<std::string>;
using Targets = std::set<std::string>;

const std::set<std::string> kChangeTools = {"file_write", "file_edit"};
const std::set<std::string> kTools = {"file_write", "file_edit", "file_read", "list_files", "web_fetch", "file_search"};

PlanTracker tracker(const Steps& steps = {}) {
    PlanTracker t;
    t.configure(kTools, kChangeTools);
    if (!steps.empty()) t.setSteps(steps);
    return t;
}

std::vector<Status> marks(const PlanTracker& t) {
    std::vector<Status> out;
    for (const auto& step : t.snapshot()) out.push_back(step.second);
    return out;
}

Steps texts(const PlanTracker& t) {
    Steps out;
    for (const auto& step : t.snapshot()) out.push_back(step.first);
    return out;
}

const Status OPEN = Status::Open;
const Status DONE = Status::Done;
const Status FAILED = Status::Failed;

std::string stream(const std::string& text, size_t size, bool keepPlan = false) {
    PlanTextFilter f;
    std::string out;
    for (size_t i = 0; i < text.size(); i += size) out += f.feed(text.substr(i, size));
    return out + f.flush(keepPlan);
}

std::string trimmed(const std::string& s) {
    const size_t a = s.find_first_not_of(" \t\r\n");
    if (a == std::string::npos) return "";
    return s.substr(a, s.find_last_not_of(" \t\r\n") - a + 1);
}

} // namespace

// ---- parsing ----

TEST(PlanParseTest, ReadsTheListUnderThePlanLine) {
    const auto plan = parsePlan("Plan:\n1. Read notes.txt\n2. Merge the items\n3. Save actions.md\n\nStarting.");
    ASSERT_TRUE(plan.has_value());
    EXPECT_EQ(*plan, (Steps{"Read notes.txt", "Merge the items", "Save actions.md"}));
}

TEST(PlanParseTest, AcceptsBoldHeadingBulletsAndWindowsLineEnds) {
    EXPECT_EQ(parsePlan("**Plan:**\n- a\n- b\n- c").value(), (Steps{"a", "b", "c"}));
    EXPECT_EQ(parsePlan("## Plan\r\n1) a b\r\n2) c d\r\n3) e f\r\n").value(), (Steps{"a b", "c d", "e f"}));
    EXPECT_EQ(parsePlan("Plan:\n\xE2\x80\xA2 a\n\xE2\x80\xA2 b\n\xE2\x80\xA2 c").value(), (Steps{"a", "b", "c"}));
}

TEST(PlanParseTest, ReturnsNothingWithoutARealPlan) {
    for (const char* text : {"Plan:\n1. Read notes.txt\n2. Answer", "The first line is 'Standup notes'.",
                             "Here are 3 options:\n1. a\n2. b\n3. c", "",
                             "My plan is to read the files, then 1. a 2. b 3. c"}) {
        EXPECT_FALSE(parsePlan(text).has_value()) << text;
    }
}

TEST(PlanParseTest, SubPointsAreNotSteps) {
    const std::string text = "Plan:\n1. Read app.py\n   - check imports\n2. Read utils.py\n3. Write out.md\n";
    EXPECT_EQ(parsePlan(text).value(), (Steps{"Read app.py", "Read utils.py", "Write out.md"}));
    EXPECT_EQ(stripPlan(text + "\nDone."), "Done.");
}

TEST(PlanParseTest, AHugeLineIsNotScanned) {
    EXPECT_FALSE(parsePlan("Plan:\n" + std::string(200000, ' ') + "x\n1. a b\n2. c d\n3. e f\n").has_value());
}

TEST(PlanParseTest, APlanOnOneLineIsRead) {
    EXPECT_EQ(parsePlan("Plan: 1. Read notes.txt 2. Merge the items 3. Save actions.md").value(),
              (Steps{"Read notes.txt", "Merge the items", "Save actions.md"}));
    EXPECT_EQ(parsePlan("**Plan:** 1) a b 2) c d 3) e f\n\nNow reading.").value(), (Steps{"a b", "c d", "e f"}));
}

TEST(PlanParseTest, ANumberThatDoesNotCountUpStaysInItsStep) {
    EXPECT_EQ(parsePlan("Plan: 1. Keep 2. versions of 7. files 2. Read a.txt 3. Write b.md").value(),
              (Steps{"Keep", "versions of 7. files 2. Read a.txt", "Write b.md"}));
}

TEST(PlanParseTest, ThinkingGivesItsLongestNumberedRunOfSteps) {
    EXPECT_EQ(planFromThinking("The user wants me to:\n1. Search the web\n2. Open the result\n3. Save a note\n\nGo.")
                  .value(),
              (Steps{"Search the web", "Open the result", "Save a note"}));
    EXPECT_FALSE(planFromThinking("Two things:\n1. a\n2. b").has_value());
    EXPECT_FALSE(planFromThinking("fields:\n1. name\n2. age\n3. email\n").has_value());
}

TEST(PlanParseTest, StripRemovesOnlyThePlanBlock) {
    EXPECT_EQ(stripPlan("Plan:\n1. a\n2. b\n3. c\n\nReading the first file now."), "Reading the first file now.");
    EXPECT_EQ(stripPlan("Plan:\n1. a\n2. b"), "Plan:\n1. a\n2. b");
    EXPECT_EQ(stripPlan("No plan here."), "No plan here.");
}

TEST(PlanParseTest, OnlyTheAdoptedPlanIsStripped) {
    const Steps adopted = {"Read a.txt", "Merge them", "Save b.md"};
    const std::string other = "Plan:\n1. Monday: review\n2. Tuesday: write\n3. Wednesday: ship\n";
    EXPECT_EQ(stripPlan(other, &adopted), other);
    EXPECT_EQ(stripPlan("Plan:\n1. Read  a.txt\n2. Merge them\n3. Save b.md\nDone.", &adopted), "Done.");
}

TEST(PlanParseTest, AsksForPlanReadsWholeWords) {
    EXPECT_TRUE(asksForPlan("Make me a plan for the week"));
    EXPECT_TRUE(asksForPlan("help with PLANNING the trip"));
    EXPECT_FALSE(asksForPlan("water the plants and explain the airplane"));
}

// ---- what a step works on ----

TEST(PlanTargetsTest, CoverFilesAndWebAddresses) {
    EXPECT_EQ(planTargetsIn("Fetch https://example.com/pricing and example.com/faq, save to Documents/refunds.md"),
              (Targets{"example.com/pricing", "example.com/faq", "refunds.md"}));
    EXPECT_EQ(planTargetsOf({{"url", "https://example.com/pricing"}}), (Targets{"example.com", "example.com/pricing"}));
    EXPECT_EQ(planTargetsOf({{"path", "Documents/notes.txt"}}), (Targets{"notes.txt"}));
    EXPECT_TRUE(planTargetsOf({{"content", "a report that mentions utils.py"}}).empty());
}

TEST(PlanTargetsTest, AreReadFromAwkwardArguments) {
    EXPECT_EQ(planTargetsOf({{"path", "C:\\Users\\me\\My Documents\\report.docx"}}).count("report.docx"), 1u);
    EXPECT_EQ(planTargetsOf({{"url", "https://www.example.com/page"}}).count("example.com/page"), 1u);
    EXPECT_EQ(planTargetsOf({{"url", "https://python.org/downloads?x=1#top"}}),
              (Targets{"python.org", "python.org/downloads"}));
    EXPECT_EQ(planTargetsOf({{"command", "cat notes.md | head"}}), (Targets{"notes.md"}));
}

TEST(PlanTargetsTest, WhatIsWrittenIsNotWhatWasWorkedOn) {
    EXPECT_EQ(planTargetsOf({{"path", "out.md"}, {"content", "see utils.py"}}), (Targets{"out.md"}));
    EXPECT_EQ(planTargetsOf({{"path", "out.md"}, {"old_string", "utils.py"}, {"new_string", "tools.py"}}),
              (Targets{"out.md"}));
    EXPECT_EQ(planTargetsOf({{"path", "out.md"}, {"note", "a\nb.py"}}), (Targets{"out.md"}));
}

TEST(PlanTargetsTest, AnEmailAddressIsNotAFileOrAPage) {
    EXPECT_TRUE(planTargetsIn("Email bob@gmail.com about the report").empty());
}

TEST(PlanTargetsTest, FileNamesKeepTheirDotsAndDashes) {
    EXPECT_EQ(planTargetsIn("Unpack my-data.v2.tar.gz, then read r\xC3\xA9sum\xC3\xA9.pdf."),
              (Targets{"my-data.v2.tar.gz", "r\xC3\xA9sum\xC3\xA9.pdf"}));
    EXPECT_TRUE(planTargetsIn("Bump to v1.2.3 and wait... then stop.").empty());
}

// ---- the streamed-text filter ----

TEST(PlanFilterTest, HidesAPlanBlockHoweverItIsChunked) {
    const std::string text = "Plan:\n1. Read a.txt\n2. Merge\n3. Save b.md\n\nReading the first file.";
    for (const size_t size : {1u, 3u, 7u, 1000u}) EXPECT_EQ(trimmed(stream(text, size)), "Reading the first file.");
}

TEST(PlanFilterTest, PassesOrdinaryTextThroughUnchanged) {
    for (const char* text : {"The answer is 391.", "Plan:\n1. only\n2. two\nDone.",
                             "Planning ahead matters.\n1. a\n2. b\n3. c", "<think>short</think>The answer is 391.",
                             "<think>no end yet", "The answer mentions </think> in passing.\nAnd more."}) {
        for (const size_t size : {1u, 4u, 1000u}) EXPECT_EQ(stream(text, size), text);
    }
}

TEST(PlanFilterTest, HidesAPlanThatEndsTheReply) {
    EXPECT_EQ(stream("Plan:\n1. a\n2. b\n3. c", 2), "");
}

TEST(PlanFilterTest, ReleasesThePlanWhenTheReplyWasAnAnswer) {
    const std::string text = "Plan:\n1. a\n2. b\n3. c\n";
    PlanTextFilter f;
    std::string shown;
    for (size_t i = 0; i < text.size(); i += 4) shown += f.feed(text.substr(i, 4));
    EXPECT_EQ(shown, "");
    EXPECT_EQ(f.flush(true), text);
}

TEST(PlanFilterTest, LeavesAPlanInTheMiddleOfAReplyAlone) {
    const std::string text = "Here is what I found.\n\nPlan:\n1. a\n2. b\n3. c\n";
    for (const size_t size : {1u, 3u, 7u, 1000u}) EXPECT_EQ(stream(text, size), text);
}

TEST(PlanFilterTest, HoldsAOneLinePlan) {
    const std::string text = "Plan: 1. Read a.txt 2. Merge them 3. Save b.md\n\nReading now.";
    for (const size_t size : {1u, 5u, 1000u}) EXPECT_EQ(trimmed(stream(text, size)), "Reading now.");
}

TEST(PlanFilterTest, FindsThePlanAfterStreamedThinking) {
    const std::string text = "<think>The user wants two files read.\nThen merged.</think>\n"
                             "Plan:\n1. Read a.txt\n2. Merge them\n3. Save b.md\n\nReading now.";
    const std::string closingOnly = "The user wants a merge.\n</think>\nPlan:\n1. Read a.txt\n2. Merge them\n3. Save b.md\n";
    for (const size_t size : {1u, 3u, 7u, 1000u}) {
        const std::string shown = stream(text, size);
        EXPECT_NE(shown.find("<think>The user wants two files read."), std::string::npos);
        EXPECT_EQ(shown.find("1. Read a.txt"), std::string::npos);
        EXPECT_EQ(trimmed(shown).substr(trimmed(shown).size() - 12), "Reading now.");
        const std::string late = stream(closingOnly, size);
        EXPECT_NE(late.find("The user wants a merge."), std::string::npos);
        EXPECT_EQ(late.find("1. Read a.txt"), std::string::npos);
    }
}

// ---- ticking ----

TEST(PlanTickTest, HistoryCountsWhenThePlanArrivesLate) {
    PlanTracker t = tracker();
    t.onToolResult("file_read", {{"path", "Documents/notes.txt"}}, true);
    t.onToolResult("file_read", {{"path", "Documents/meeting.txt"}}, true);
    t.setSteps({"Read notes.txt and meeting.txt", "Merge the action items", "Save to Documents/actions.md"});
    EXPECT_EQ(marks(t), (std::vector<Status>{DONE, OPEN, OPEN}));
    t.onToolResult("file_write", {{"path", "Documents/actions.md"}, {"content", "x y"}}, true);
    EXPECT_EQ(marks(t), (std::vector<Status>{DONE, DONE, DONE}));
}

TEST(PlanTickTest, AFailedWriteMarksItsStepFailedUntilARetrySucceeds) {
    PlanTracker t = tracker({"Read notes.txt", "Merge the items", "Save to actions.md"});
    t.onToolResult("file_read", {{"path", "notes.txt"}}, true);
    t.onToolResult("file_write", {{"path", "actions.md"}, {"content", "x"}}, false);
    t.finish();
    EXPECT_EQ(marks(t), (std::vector<Status>{DONE, DONE, FAILED}));
    EXPECT_TRUE(t.hasFailed());
    EXPECT_EQ(t.failedCalls(), 1);
    t.onToolResult("file_write", {{"path", "actions.md"}, {"content", "x"}}, true);
    t.finish();
    EXPECT_EQ(marks(t), (std::vector<Status>{DONE, DONE, DONE}));
}

TEST(PlanTickTest, AStepNothingWasDoneAboutStaysOpen) {
    PlanTracker t = tracker({"Read notes.txt", "Compile a digest", "Write the digest to digest.md"});
    t.onToolResult("file_read", {{"path", "notes.txt"}}, true);
    t.finish();
    EXPECT_EQ(marks(t), (std::vector<Status>{DONE, OPEN, OPEN}));
    EXPECT_EQ(t.unfinishedChecked(), (Steps{"Write the digest to digest.md"}));
}

TEST(PlanTickTest, ReadingAFileDoesNotTickTheStepThatChangesIt) {
    PlanTracker t = tracker({"Read config.yaml", "Read README.md", "Compare the two and correct README.md"});
    t.onToolResult("file_read", {{"path", "p/config.yaml"}}, true);
    t.onToolResult("file_read", {{"path", "p/README.md"}}, true);
    t.finish();
    EXPECT_EQ(marks(t), (std::vector<Status>{DONE, DONE, OPEN}));
    t.onToolResult("file_edit", {{"path", "p/README.md"}, {"old_string", "8080"}, {"new_string", "4200"}}, true);
    EXPECT_EQ(marks(t), (std::vector<Status>{DONE, DONE, DONE}));
}

TEST(PlanTickTest, AStepNamingAChangeToolNeedsTheChange) {
    PlanTracker t = tracker({"Read a.txt", "Read b.txt", "If they differ use file_edit on b.txt"});
    t.onToolResult("file_read", {{"path", "a.txt"}}, true);
    t.onToolResult("file_read", {{"path", "b.txt"}}, true);
    EXPECT_EQ(marks(t), (std::vector<Status>{DONE, DONE, OPEN}));
}

TEST(PlanTickTest, AStepReadingOneFileAndWritingAnother) {
    PlanTracker t = tracker({"Read app.py and write a description to INDEX.md",
                             "Read utils.py and write a description to INDEX.md", "List the logs folder"});
    t.onToolResult("file_read", {{"path", "p/app.py"}}, true);
    EXPECT_EQ(marks(t)[0], OPEN);
    t.onToolResult("file_write", {{"path", "p/INDEX.md"}, {"content", "x"}}, true);
    EXPECT_EQ(marks(t)[0], DONE);
    EXPECT_EQ(marks(t)[1], OPEN);
}

TEST(PlanTickTest, AChangeStepWithoutAFileNameNeedsSomeChange) {
    PlanTracker t = tracker({"Gather the reports", "Compare revenue", "Save the summary"});
    t.onToolResult("file_read", {{"path", "Q3.txt"}}, true);
    t.onToolResult("file_write", {{"path", "out.md"}, {"content", "x"}}, false);
    t.finish();
    EXPECT_EQ(marks(t), (std::vector<Status>{DONE, DONE, FAILED}));
    t.onToolResult("file_write", {{"path", "out.md"}, {"content", "x"}}, true);
    t.finish();
    EXPECT_EQ(marks(t), (std::vector<Status>{DONE, DONE, DONE}));
}

TEST(PlanTickTest, ALatePlanDoesNotCreditOneChangeTwice) {
    PlanTracker t = tracker();
    t.onToolResult("file_write", {{"path", "a/report.md"}, {"content", "x"}}, true);
    t.setSteps({"Write report.md", "Save the appendix", "Tell the user"});
    t.finish();
    EXPECT_EQ(marks(t), (std::vector<Status>{DONE, OPEN, OPEN}));
}

TEST(PlanTickTest, WebStepsTickAndFailByAddress) {
    PlanTracker t = tracker({"Fetch https://example.com/pricing", "Fetch https://example.com/faq",
                             "Write the comparison to refunds.md"});
    t.onToolResult("web_fetch", {{"url", "https://example.com/pricing"}}, true);
    EXPECT_EQ(marks(t), (std::vector<Status>{DONE, OPEN, OPEN}));
    t.onToolResult("web_fetch", {{"url", "https://example.com/faq"}}, false);
    EXPECT_EQ(marks(t), (std::vector<Status>{DONE, FAILED, OPEN}));
}

TEST(PlanTickTest, AStepTicksForTheAwkwardSpellingsOfItsTarget) {
    const std::vector<std::pair<std::string, json>> cases = {
        {"Search python.org for the release date", {{"url", "https://python.org/downloads"}}},
        {"Fetch example.com/page", {{"url", "https://www.example.com/page"}}},
        {"Read the report in My Documents/report.docx", {{"path", "C:\\Users\\me\\My Documents\\report.docx"}}},
        {"Read notes.md", {{"command", "cat notes.md"}}},
    };
    for (const auto& [step, call] : cases) {
        PlanTracker t = tracker({step, "Think about it", "Tell the user"});
        t.onToolResult("web_fetch", call, true);
        EXPECT_EQ(marks(t)[0], DONE) << step;
    }
}

TEST(PlanTickTest, AListingTicksTheStepThatAsksForOne) {
    PlanTracker t = tracker({"List the files in the project folder", "Read app.py", "Write report.md"});
    t.onToolResult("list_files", {{"path", "project"}}, true);
    EXPECT_EQ(marks(t), (std::vector<Status>{DONE, OPEN, OPEN}));
}

TEST(PlanTickTest, AToolTicksAStepOnlyOnItsWholeWord) {
    PlanTracker t = tracker({"Ready the release notes", "Go through the files", "Write out.md"});
    t.onToolResult("file_read", {{"path", "x.txt"}}, true);
    EXPECT_EQ(marks(t)[0], OPEN);
    // The tool's noun is not its verb: "file_read" did not "file" anything.
    EXPECT_EQ(marks(t)[1], OPEN);
    PlanTracker read = tracker({"Reading the notes", "Think", "Write out.md"});
    read.onToolResult("file_read", {{"path", "x.txt"}}, true);
    EXPECT_EQ(marks(read)[0], DONE);
}

TEST(PlanTickTest, AStepThatNamesAToolIsDoneWhenThatToolWorked) {
    PlanTracker t = tracker({"Use file_search to locate all Python files.", "Look through each of them",
                             "Write the list to report.md"});
    EXPECT_EQ(texts(t)[0], "Locate all Python files.");
    t.onToolResult("file_search", {{"pattern", "*.py"}}, true);
    EXPECT_EQ(marks(t)[0], DONE);
}

TEST(PlanTickTest, ResendingThePlanKeepsProgress) {
    PlanTracker t = tracker({"Read app.py", "Think", "Write report.md"});
    t.onToolResult("file_read", {{"path", "app.py"}}, true);
    t.setSteps({"Read app.py", "Read utils.py", "Write report.md"});
    EXPECT_EQ(marks(t), (std::vector<Status>{DONE, OPEN, OPEN}));
}

TEST(PlanTickTest, StepsAreCleanedForDisplay) {
    PlanTracker t = tracker({"Search for TODO using `file_search`. (Next)", "Read `app.py` (Done)",
                             "Write `report.md` via file_write"});
    EXPECT_EQ(texts(t), (Steps{"Search for TODO.", "Read app.py", "Write report.md"}));
    PlanTracker noted = tracker({"Read notes.txt and meeting.txt (done).", "Merge them", "Save b.md"});
    EXPECT_EQ(texts(noted)[0], "Read notes.txt and meeting.txt");
    PlanTracker more = tracker({"Read a.txt (done above).", "Merge (already done)", "Ship (next week)"});
    EXPECT_EQ(texts(more), (Steps{"Read a.txt", "Merge", "Ship (next week)"}));
}

TEST(PlanTickTest, AStepCutForDisplayKeepsTheFileItNames) {
    const std::string longStep = "Merge and de-duplicate every action item from both files into one list, keeping "
                                 "the wording of each, and save it to actions.md";
    PlanTracker t = tracker({"Read notes.txt", "Read meeting.txt", longStep});
    EXPECT_LT(texts(t)[2].size(), longStep.size());
    t.onToolResult("file_write", {{"path", "actions.md"}, {"content", "x"}}, true);
    EXPECT_EQ(marks(t)[2], DONE);
}

TEST(PlanTickTest, FewerThanThreeStepsIsNotAPlan) {
    PlanTracker t = tracker();
    EXPECT_FALSE(t.setSteps({"Read a.txt", "Answer"}));
    EXPECT_FALSE(t.hasSteps());
}

TEST(PlanTickTest, TheReminderIsDueOnceAfterTwoCallsWithoutAPlan) {
    PlanTracker t = tracker();
    EXPECT_FALSE(t.needsReminder());
    t.onToolResult("file_read", {{"path", "a.txt"}}, true);
    t.onToolResult("read_tool_output", {{"id", 1}}, true);  // bookkeeping does not count
    EXPECT_FALSE(t.needsReminder());
    t.onToolResult("file_read", {{"path", "b.txt"}}, true);
    EXPECT_TRUE(t.needsReminder());
    t.reminded = true;
    EXPECT_FALSE(t.needsReminder());
}

TEST(PlanTickTest, AnEarlierPlanIsNotReTickedByALaterRequest) {
    PlanTracker t = tracker({"Read notes.txt", "Merge the items", "Save to actions.md"});
    t.onToolResult("file_read", {{"path", "notes.txt"}}, true);
    t.onToolResult("file_write", {{"path", "actions.md"}, {"content", "x"}}, false);
    t.finish();
    EXPECT_EQ(marks(t), (std::vector<Status>{DONE, DONE, FAILED}));
    t.resetRequest();
    EXPECT_FALSE(t.onToolResult("file_write", {{"path", "actions.md"}, {"content", "x"}}, true));
    EXPECT_EQ(marks(t), (std::vector<Status>{DONE, DONE, FAILED}));
}

TEST(PlanTickTest, TheSameStepInANewRequestStartsOpen) {
    PlanTracker t = tracker({"Read notes.md", "Think", "Update notes.md"});
    t.onToolResult("file_read", {{"path", "notes.md"}}, true);
    t.onToolResult("file_write", {{"path", "notes.md"}, {"content", "x"}}, true);
    EXPECT_EQ(marks(t), (std::vector<Status>{DONE, DONE, DONE}));
    t.resetRequest();
    t.setSteps({"Read notes.md", "Think", "Update notes.md"});
    EXPECT_EQ(marks(t), (std::vector<Status>{OPEN, OPEN, OPEN}));
}

TEST(PlanTickTest, AChangeStepNamingNoFileIsNotTickedByAnotherStepsWrite) {
    PlanTracker t = tracker({"Fix the bug in the parser", "Update notes.md with the fix", "Tell the user"});
    t.onToolResult("file_write", {{"path", "notes.md"}, {"content", "x"}}, true);
    t.finish();
    EXPECT_EQ(marks(t)[0], OPEN);
    EXPECT_EQ(marks(t)[1], DONE);
}

TEST(PlanTickTest, AChangeStepNamingTwoFilesNeedsBothChanged) {
    PlanTracker t = tracker({"Update a.py and b.py", "Run the tests", "Tell the user"});
    t.onToolResult("file_read", {{"path", "a.py"}}, true);
    t.onToolResult("file_read", {{"path", "b.py"}}, true);
    t.onToolResult("file_write", {{"path", "a.py"}, {"content", "x"}}, true);
    EXPECT_EQ(marks(t)[0], OPEN);
    t.onToolResult("file_write", {{"path", "b.py"}, {"content", "x"}}, true);
    EXPECT_EQ(marks(t)[0], DONE);
}

TEST(PlanTickTest, AFailedStepTicksNothingBeforeItWhenNothingElseWorked) {
    PlanTracker t = tracker({"Search the web for prices", "Compare the options", "Save to prices.md"});
    t.onToolResult("file_write", {{"path", "prices.md"}, {"content", "x"}}, false);
    t.finish();
    EXPECT_EQ(marks(t), (std::vector<Status>{OPEN, OPEN, FAILED}));
}

// No step is ever done without a successful call of this request behind it.
TEST(PlanTickTest, TicksAlwaysHaveEvidenceUnderRandomPlansAndCalls) {
    const std::vector<std::string> files = {"f0.md", "f1.md", "f2.md", "f3.md", "f4.md"};
    const std::vector<std::string> verbs = {"Read", "Write", "Check", "Save", "Compare"};
    const std::vector<std::string> tools = {"file_read", "file_write", "list_files"};
    for (unsigned seed = 0; seed < 5000; ++seed) {
        std::mt19937 rng(seed);
        const auto pick = [&rng](size_t n) { return static_cast<size_t>(rng() % n); };
        PlanTracker t = tracker();
        std::set<std::string> okRead, okWrite;
        bool anyChange = false;
        std::vector<std::pair<bool, std::string>> planned;  // per step: is a change, the file it names
        const size_t actions = pick(15);
        for (size_t a = 0; a < actions; ++a) {
            if (pick(5) == 0) {
                Steps steps;
                std::vector<std::pair<bool, std::string>> shape;
                const size_t count = pick(7);
                for (size_t i = 0; i < count; ++i) {
                    const std::string verb = verbs[pick(verbs.size())];
                    const std::string file = pick(10) < 7 ? files[pick(files.size())] : "";
                    steps.push_back(verb + " " + (file.empty() ? "things" : file));
                    shape.emplace_back(verb == "Write" || verb == "Save", file);
                }
                if (t.setSteps(steps) || steps.size() >= 3) planned = shape;
                if (texts(t).size() != planned.size()) planned.clear();
            } else {
                const std::string tool = tools[pick(tools.size())];
                const std::string name = files[pick(files.size())];
                const bool ok = pick(10) < 6;
                t.onToolResult(tool, {{"path", "d/" + name}}, ok);
                if (ok) {
                    (tool == "file_write" ? okWrite : okRead).insert(name);
                    anyChange = anyChange || tool == "file_write";
                }
            }
        }
        t.finish();
        const auto steps = t.snapshot();
        if (steps.size() != planned.size()) continue;
        for (size_t i = 0; i < steps.size(); ++i) {
            if (steps[i].second != DONE) continue;
            const auto& [change, file] = planned[i];
            if (!file.empty()) {
                EXPECT_TRUE(okRead.count(file) || okWrite.count(file)) << "seed " << seed << ": " << steps[i].first;
                if (change) EXPECT_TRUE(okWrite.count(file)) << "seed " << seed << ": " << steps[i].first;
            } else if (change) {
                EXPECT_TRUE(anyChange) << "seed " << seed << ": " << steps[i].first;
            }
        }
    }
}

// ---- the event ----

TEST(PlanTaskListTest, HasThePythonAgentsShape) {
    PlanTracker t = tracker({"Read notes.txt", "Merge the items", "Save to actions.md"});
    json state = t.taskList();
    EXPECT_EQ(state["source"], "plan");
    ASSERT_EQ(state["items"].size(), 3u);
    EXPECT_EQ(state["items"][0], (json{{"id", 1},
                                       {"content", "Read notes.txt"},
                                       {"status", "in_progress"},
                                       {"started_at", state["items"][0]["started_at"]},
                                       {"completed_at", nullptr}}));
    EXPECT_TRUE(state["items"][0]["started_at"].is_number());
    EXPECT_EQ(state["items"][1]["status"], "pending");
    EXPECT_TRUE(state["items"][1]["started_at"].is_null());
    for (const char* key : {"current_action", "action_started_at", "steps_since_update", "updated_at"}) {
        EXPECT_TRUE(state.contains(key)) << key;
    }

    t.onToolResult("file_read", {{"path", "notes.txt"}}, true);
    t.onToolResult("file_write", {{"path", "actions.md"}, {"content", "x"}}, false);
    state = t.taskList();
    EXPECT_EQ(state["items"][0]["status"], "completed");
    EXPECT_TRUE(state["items"][0]["completed_at"].is_number());
    EXPECT_EQ(state["items"][1]["status"], "completed");
    EXPECT_EQ(state["items"][2]["status"], "failed");
    EXPECT_TRUE(state["items"][2]["completed_at"].is_null());
}

TEST(PlanTaskListTest, SendBackNoteNamesTheOpenSteps) {
    const std::string note = planSendBackNote({"Save to actions.md", "Tell the user"});
    EXPECT_NE(note.find("- Save to actions.md\n- Tell the user\n"), std::string::npos);
    EXPECT_NE(note.find("not done yet"), std::string::npos);
}

// ---- revising the plan ----

TEST(PlanReviseTest, ARewordedStepKeepsItsProgressByTheFileItNames) {
    PlanTracker t = tracker({"Check the summary", "Read notes.txt", "Write out.md"});
    t.onToolResult("check_thing", json::object(), true);
    t.onToolResult("file_read", {{"path", "notes.txt"}}, true);
    ASSERT_EQ(marks(t), (std::vector<Status>{DONE, DONE, OPEN}));
    t.setSteps({"Check the summary.", "Open notes.txt again", "Write out.md"});
    EXPECT_EQ(marks(t), (std::vector<Status>{DONE, DONE, OPEN}));
    EXPECT_TRUE(t.revised);
}

TEST(PlanReviseTest, ARevisionDropsOpenStepsItLeavesOutButKeepsDoneOnes) {
    PlanTracker t = tracker({"Read a.txt", "Read b.txt", "Write c.md"});
    t.onToolResult("file_read", {{"path", "a.txt"}}, true);
    t.setSteps({"Read d.txt", "Merge them", "Write c.md"});
    EXPECT_EQ(texts(t), (Steps{"Read a.txt", "Read d.txt", "Merge them", "Write c.md"}));
    EXPECT_EQ(marks(t).front(), DONE);
}

TEST(PlanReviseTest, EveryPlanWrittenThisRequestIsKnownNewestFirst) {
    PlanTracker t = tracker({"Read a.txt", "Read b.txt", "Sum them"});
    t.setSteps({"Read a.txt", "Read b.txt", "Read c.txt", "Sum them"});
    const auto plans = t.plansWritten();
    ASSERT_EQ(plans.size(), 2u);
    EXPECT_EQ(plans[0][2], "Read c.txt");
    const std::string first = "Plan:\n1. Read a.txt\n2. Read b.txt\n3. Sum them\n\nThe sum is 3.";
    EXPECT_EQ(stripPlan(first, &plans[1]), "The sum is 3.");
    t.resetRequest();
    EXPECT_EQ(t.plansWritten().size(), 1u);
}

TEST(PlanReviseTest, TheRevisionNoteIsSentOnceAndOnlyAfterAStepFailed) {
    PlanTracker t = tracker();
    EXPECT_FALSE(t.revisionNote());
    t.setSteps({"Read a.txt", "Read b.txt", "Write c.md"});
    t.onToolResult("file_read", {{"path", "a.txt"}}, true);
    EXPECT_FALSE(t.revisionNote());
    t.onToolResult("file_write", {{"path", "c.md"}}, false);
    const auto note = t.revisionNote();
    ASSERT_TRUE(note);
    EXPECT_NE(note->find("This step of your plan failed: Write c.md"), std::string::npos);
    t.onToolResult("file_write", {{"path", "c.md"}}, false);
    EXPECT_FALSE(t.revisionNote());
}

TEST(PlanReviseTest, TheInstructionAllowsRevisingThePlan) {
    const std::string text = kPlanInstruction;
    EXPECT_EQ(text.find("Never repeat or update a plan"), std::string::npos);
    EXPECT_NE(text.find("whole list again, done steps included"), std::string::npos);
}

// ---- a step that names a folder ----

TEST(PlanFolderTest, AStepNamingAFolderIsNotTickedByAFileOfThatNameElsewhere) {
    PlanTracker t = tracker({"Read Q3.txt", "Write the summary to project/locked/summary.md",
                             "If that fails, write it to project/summary.md"});
    t.onToolResult("file_read", {{"path", "Documents/Q3.txt"}}, true);
    t.onToolResult("file_write", {{"path", "project/locked/summary.md"}}, false);
    t.onToolResult("file_write", {{"path", R"(C:\work\project\summary.md)"}}, true);
    EXPECT_EQ(marks(t), (std::vector<Status>{DONE, FAILED, DONE}));
}

TEST(PlanFolderTest, ACallThatNamesOnlyTheFileStillTicksAStepWithAFolder) {
    PlanTracker t = tracker({"Read Documents/notes.txt", "Merge the items", "Write Documents/actions.md"});
    t.onToolResult("file_read", {{"path", "notes.txt"}}, true);
    t.onToolResult("file_write", {{"path", "/home/me/Documents/actions.md"}}, true);
    EXPECT_EQ(marks(t), (std::vector<Status>{DONE, DONE, DONE}));
}

TEST(PlanFolderTest, MyDocumentsIsTheDocumentsFolderAStepNames) {
    PlanTracker t = tracker({"Read the report in My Documents/report.docx", "Sum it up", "Write sums.md"});
    t.onToolResult("file_read", {{"path", R"(C:\Users\me\My Documents\report.docx)"}}, true);
    EXPECT_EQ(marks(t).front(), DONE);
}

TEST(PlanFolderTest, FoldersComeFromPathsNotFromWebAddressesOrCommands) {
    using Folders = std::map<std::string, std::string>;
    EXPECT_EQ(planFoldersIn("Write project/locked/summary.md"), (Folders{{"summary.md", "locked"}}));
    EXPECT_EQ(planFoldersIn("Fetch https://example.com/docs/page.html"), Folders{});
    EXPECT_EQ(planFoldersOf({{"path", R"(a\b\c.txt)"}}), (Folders{{"c.txt", "b"}}));
    EXPECT_EQ(planFoldersOf({{"path", "c.txt"}}), (Folders{{"c.txt", ""}}));
    EXPECT_EQ(planFoldersOf({{"command", "cat notes.txt"}, {"url", "https://x.org/a/b.html"}}), Folders{});
}

TEST(PlanReviseTest, AOneStepListIsARevisionButNeverAFirstPlan) {
    EXPECT_FALSE(parsePlan("Plan:\n1. Read notes.txt\n"));
    ASSERT_TRUE(parsePlan("Plan:\n1. Read notes.txt\n", 1));
    PlanTracker first = tracker();
    EXPECT_FALSE(first.setSteps({"Read notes.txt"}));
    PlanTracker t = tracker({"Read a.txt", "Read b.txt", "Write c.md"});
    t.onToolResult("file_read", {{"path", "a.txt"}}, true);
    t.setSteps({"Write c.md from a.txt alone"});
    EXPECT_EQ(texts(t), (Steps{"Read a.txt", "Write c.md from a.txt alone"}));
}
