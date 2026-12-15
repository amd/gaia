// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include "../agents/gaiacpp/goal_run.h"

using namespace gaia;
using Kind = GoalCommand::Kind;
using Strings = std::vector<std::string>;

namespace {

GoalVerdict notMet(Strings missing, Strings evidence = {}) {
    GoalVerdict v;
    v.missing = std::move(missing);
    v.evidence = std::move(evidence);
    return v;
}

std::string reply(bool met, const Strings& evidence, const Strings& missing = {}) {
    return json{{"met", met}, {"missing", missing}, {"evidence", evidence}, {"blocked", false}, {"question", ""}}
        .dump();
}

// A verdict on a goal that names no file, with nothing typed in earlier rounds.
GoalVerdict judge(const std::string& text, const std::vector<GoalCall>& calls,
                  const std::vector<GoalCheckRun>& checks = {}, const Strings& proven = {}) {
    GoalLedger ledger;
    if (!proven.empty()) ledger.record(notMet({"x"}, proven), {}, 1);
    return parseGoalVerdict(text, "every file is converted", ledger, calls, checks);
}

GoalCall call(const std::string& name, const json& args, const std::string& output, bool executed = true) {
    return {name, args, output, executed};
}

}  // namespace

TEST(GoalCommandTest, ReadsTheBareWords) {
    EXPECT_EQ(parseGoalCommand("").kind, Kind::Show);
    EXPECT_EQ(parseGoalCommand("  \n").kind, Kind::Show);
    EXPECT_EQ(parseGoalCommand(" Clear ").kind, Kind::Clear);
    EXPECT_EQ(parseGoalCommand("resume").kind, Kind::Resume);
    const auto clearly = parseGoalCommand("clear the build folder");
    EXPECT_EQ(clearly.kind, Kind::Set) << "only the bare word drops a goal";
    EXPECT_EQ(clearly.spec.condition, "clear the build folder");
}

TEST(GoalCommandTest, TakesChecksAndARoundLimitOutOfTheCondition) {
    const auto cmd = parseGoalCommand(
        "tests pass --check \"pytest -k \\\"a b\\\"\" --max-rounds 5 --check ./build.sh --check='go vet' --check make");
    ASSERT_EQ(cmd.kind, Kind::Set) << cmd.problem;
    EXPECT_EQ(cmd.spec.condition, "tests pass");
    EXPECT_EQ(cmd.spec.checks, (Strings{"pytest -k \"a b\"", "./build.sh", "go vet", "make"}));
    EXPECT_EQ(cmd.spec.maxRounds, 5);
}

TEST(GoalCommandTest, LeavesLookAlikesInTheCondition) {
    const auto cmd = parseGoalCommand("the --checked flag and pre--check both work");
    ASSERT_EQ(cmd.kind, Kind::Set);
    EXPECT_EQ(cmd.spec.condition, "the --checked flag and pre--check both work");
    EXPECT_TRUE(cmd.spec.checks.empty());
}

TEST(GoalCommandTest, SaysWhatIsWrong) {
    for (const char* bad : {"--check \"x\"", "a --check", "a --check \"\"", "a --max-rounds 0", "a --max-rounds x",
                            "a --max-rounds 99999999999999", "a --max-rounds", "a --check ruff format --check .",
                            "a --check npm test", "a --check npm test\n--check make", "a --check ruff --check-only",
                            "a --check --max-rounds 5",
                            "a --check \"npm test"}) {
        const auto cmd = parseGoalCommand(bad);
        EXPECT_EQ(cmd.kind, Kind::Invalid) << bad;
        EXPECT_FALSE(cmd.problem.empty()) << bad;
    }
}

TEST(GoalVerdictTest, MetNeedsAQuoteFromThisRoundsOutput) {
    const std::vector<GoalCall> calls = {call("bash_execute", {{"command", "pytest"}},
                                              R"({"stdout":"===  12 passed\n in 0.3s ===","exit_code":0})")};
    EXPECT_TRUE(judge(reply(true, {"12 Passed in 0.3s"}), calls).met) << "case and blanks differ";
    const auto invented = judge(reply(true, {"15 passed in 0.3s"}), calls);
    EXPECT_FALSE(invented.met);
    EXPECT_TRUE(invented.evidence.empty());
    ASSERT_EQ(invented.missing.size(), 1u) << "it says why";
    const auto old = judge(reply(true, {"300 of 300 files"}), calls, {}, {"300 of 300 files"});
    EXPECT_FALSE(old.met) << "earlier proof alone doesn't show it holds now";
    EXPECT_EQ(old.evidence, Strings{"300 of 300 files"});
    EXPECT_FALSE(judge(reply(true, {"passed"}), calls).met) << "too short to mean anything";
}

TEST(GoalVerdictTest, WhatTheAgentWroteIsNotProof) {
    const std::string claim = "all tests passed";
    EXPECT_FALSE(judge(reply(true, {claim}),
                                  {call("bash_execute", {{"command", "echo 'All tests passed'"}}, claim)}, {}, {})
                     .met)
        << "an echo of its own words";
    EXPECT_FALSE(judge(reply(true, {claim}), {call("delegate_task", json::object(), claim)}, {}, {}).met)
        << "a helper's report";
    EXPECT_FALSE(
        judge(reply(true, {claim}), {call("bash_execute", json::object(), claim, false)}, {}, {}).met)
        << "a call that never ran";
    EXPECT_TRUE(judge(reply(true, {claim}), {}, {{"pytest", 0, "All tests passed"}}, {}).met)
        << "the user's own check";
}

TEST(GoalVerdictTest, TheAgentsOwnWordsReadBackFromAFileAreNotProof) {
    const std::string claim = "all 300 files converted";
    const GoalCall write = call("file_write", {{"path", "report.txt"}, {"content", claim}}, "Saved");
    const GoalCall read = call("file_read", {{"path", "report.txt"}}, claim);
    EXPECT_FALSE(judge(reply(true, {claim}), {write, read}).met);

    GoalLedger earlier;
    earlier.noteTyped({write});
    EXPECT_FALSE(parseGoalVerdict(reply(true, {claim}), "every file is converted", earlier, {read}, {}).met)
        << "written in an earlier round";
    EXPECT_TRUE(parseGoalVerdict(reply(true, {claim}), "report.txt says how many files were converted", earlier,
                                 {read}, {})
                    .met)
        << "the goal is about that file";
    EXPECT_TRUE(judge(reply(true, {claim, "300 rows matched"}), {write, read, call("sql", {}, "300 rows matched")}).met)
        << "real output beside it still counts";
}

TEST(GoalVerdictTest, ACheckThatPrintsNothingCanBeQuotedByItsExitCode) {
    EXPECT_TRUE(judge(reply(true, {"exit code 0"}), {}, {{"go vet ./...", 0, ""}}).met);
}

TEST(GoalVerdictTest, ReadsFencedJsonAndRefusesAnythingElse) {
    EXPECT_NO_THROW(judge("```json\n" + reply(false, {}) + "\n```", {}));
    for (const char* bad : {"", "looks good", "{}", "{\"met\":\"yes\"}", "[true]", "}{"}) {
        EXPECT_THROW(judge(bad, {}), GoalCheckError) << bad;
    }
}

TEST(GoalVerdictTest, AQuoteOfAWindowsPathMatchesItsJsonForm) {
    const std::vector<GoalCall> calls = {call("list", json::object(), json{{"path", "C:\\new\\table.csv"}}.dump())};
    EXPECT_TRUE(judge(reply(true, {"C:\\new\\table.csv"}), calls).met);
}

TEST(GoalLedgerTest, RewordingIsNotProgressButNewProofIs) {
    GoalSpec spec;
    spec.condition = "x";
    GoalLedger ledger;
    ledger.record(notMet({"the report"}), {}, 1);
    ledger.record(notMet({"a report"}), {}, 1);
    ledger.record(notMet({"that report"}), {}, 1);
    EXPECT_FALSE(goalEnd(spec, ledger));
    ledger.record(notMet({"one report"}), {}, 1);
    EXPECT_EQ(goalEnd(spec, ledger), GoalEnd::Stalled);

    ledger.renewBudget();
    EXPECT_FALSE(goalEnd(spec, ledger));
    ledger.record(notMet({"my report"}, {"rows: 12 of 30"}), {}, 1);
    ledger.record(notMet({"my report"}, {"rows: 12 of 30"}), {"out.csv"}, 1);
    ledger.record(notMet({"a"}), {}, 1);
    ledger.record(notMet({"b"}), {}, 1);
    EXPECT_FALSE(goalEnd(spec, ledger)) << "proof, then a file, restarted the count";
    ledger.record(notMet({"c"}), {}, 1);
    EXPECT_EQ(goalEnd(spec, ledger), GoalEnd::Stalled);
}

TEST(GoalLedgerTest, ACheckThatFailsTheSameWayWithANewTimingIsNotProgress) {
    GoalLedger ledger;
    auto fails = [](const std::string& line) {
        GoalVerdict v = notMet({line});
        v.decidedBy = GoalVerdict::By::Check;
        return v;
    };
    ledger.record(fails("2 failed in 1.52s"), {}, 1);
    ledger.record(fails("2 failed in 1.7s"), {}, 1);
    ledger.record(fails("2 failed in 903ms"), {}, 1);
    ledger.record(fails("2 failed in 2 s"), {}, 1);
    EXPECT_TRUE(ledger.stalled());
    ledger.record(fails("1 failed in 2 s"), {}, 1);
    EXPECT_FALSE(ledger.stalled());
}

TEST(GoalLedgerTest, EndsAtItsRoundAndTimeLimitsAndResumeRenewsBoth) {
    GoalSpec spec;
    spec.condition = "x";
    spec.maxRounds = 2;
    GoalLedger ledger;
    ledger.record(notMet({"a", "b"}), {}, 1);
    EXPECT_FALSE(goalEnd(spec, ledger));
    ledger.record(notMet({"a"}), {}, 1);
    EXPECT_EQ(goalEnd(spec, ledger), GoalEnd::Budget);
    ledger.renewBudget();
    EXPECT_FALSE(goalEnd(spec, ledger));
    ledger.record(notMet({}), {}, spec.maxSeconds);
    EXPECT_EQ(goalEnd(spec, ledger), GoalEnd::Budget);
    GoalVerdict met;
    met.met = true;
    ledger.record(met, {}, 1);
    EXPECT_EQ(goalEnd(spec, ledger), GoalEnd::Met) << "met wins over a spent budget";
}

TEST(GoalTextTest, OnlyMetReadsAsSuccess) {
    GoalLedger ledger;
    ledger.record(notMet({"the totals"}), {}, 1);
    for (const GoalEnd end : {GoalEnd::NeedsUser, GoalEnd::Stalled, GoalEnd::Budget}) {
        const std::string text = goalEndText(end, ledger);
        EXPECT_NE(text.find("Goal not done"), std::string::npos) << text;
        EXPECT_NE(text.find("the totals"), std::string::npos) << text;
    }
    EXPECT_NE(goalEndText(GoalEnd::Met, ledger).find("not proven by a check command"), std::string::npos);
}

TEST(GoalCheckTest, EachTierDecidesBeforeTheNextIsAsked) {
    GoalSpec spec;
    spec.condition = "save the sums to out.csv";
    spec.checks = {"one", "two"};
    int asked = 0, exitOfTwo = 1;
    bool there = false;
    GoalCheckHost host;
    host.runCheck = [&](const std::string& c) { return GoalCheckRun{c, c == "two" ? exitOfTwo : 0, "line\nlast line\n"}; };
    host.exists = [&](const std::string&) { return there; };
    host.namedOutputs = [](const std::string&) { return Strings{"out.csv"}; };
    std::string user;
    host.ask = [&](const std::string&, const std::string& u, const json&) {
        ++asked;
        user = u;
        return reply(true, {"last line"});
    };
    auto v = checkGoal(spec, {}, {}, "it works", host);
    EXPECT_FALSE(v.met);
    EXPECT_EQ(v.missing, Strings{"`two` fails (exit 1): last line"});
    exitOfTwo = 0;
    v = checkGoal(spec, {}, {}, "it works", host);
    EXPECT_EQ(v.missing, Strings{"out.csv does not exist yet"});
    EXPECT_EQ(asked, 0);
    there = true;
    v = checkGoal(spec, {}, {}, "it works", host);
    EXPECT_TRUE(v.met);
    EXPECT_EQ(v.checksPassed, 2u);
    EXPECT_NE(user.find("claims, not evidence):\nit works"), std::string::npos) << user;
}

TEST(GoalCheckTest, TheModelSeesABoundedDigestWithTheNewestCallsKept) {
    GoalSpec spec;
    spec.condition = "x";
    std::vector<GoalCall> calls;
    for (int i = 0; i < 200; ++i) {
        calls.push_back(call("t" + std::to_string(i), json::object(), std::string(5000, 'a') + "END" + std::to_string(i)));
    }
    GoalCheckHost host;
    host.namedOutputs = [](const std::string&) { return Strings{}; };
    std::string user;
    host.ask = [&](const std::string&, const std::string& u, const json&) {
        user = u;
        return reply(false, {}, {"y"});
    };
    checkGoal(spec, {}, calls, std::string(100000, 'b'), host);
    EXPECT_LT(user.size(), 25000u);
    EXPECT_NE(user.find("END199"), std::string::npos) << "the tail of the newest result";
    EXPECT_EQ(user.find("END0\n"), std::string::npos);
}
