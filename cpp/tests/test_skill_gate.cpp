// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// SkillGate against every row of tests/fixtures/skill_standins/rule_table.json,
// read as bash and as cmd.exe, plus the cases that try to get around it.

#include <gtest/gtest.h>

#include <nlohmann/json.hpp>

#include <gaia/skill_gate.h>

#include "share_lookups.h"

#include <cctype>
#include <chrono>
#include <algorithm>
#include <filesystem>
#include <fstream>
#include <optional>
#include <sstream>
#include <string>

#include "support/unique_temp.h"

using namespace gaia;
namespace fs = std::filesystem;
using json = nlohmann::json;

namespace {

const fs::path kStandins = fs::u8path(GAIA_REPO_FIXTURES_DIR) / "skill_standins";

std::string readFile(const fs::path& p) {
    std::ifstream in(p, std::ios::binary);
    std::stringstream buffer;
    buffer << in.rdbuf();
    return buffer.str();
}

void writeFile(const fs::path& p, const std::string& text) {
    fs::create_directories(p.parent_path());
    std::ofstream out(p, std::ios::binary | std::ios::trunc);
    out << text;
}

void replaceAll(std::string& text, const std::string& from, const std::string& to) {
    for (auto at = text.find(from); at != std::string::npos; at = text.find(from, at + to.size())) {
        text.replace(at, from.size(), to);
    }
}

SkillAccess accessOf(const std::string& level) {
    if (level == "read-write") return SkillAccess::ReadWrite;
    if (level == "read-only") return SkillAccess::ReadOnly;
    return SkillAccess::Off;
}

// A skills root holding copies of the stand-ins, a workspace, and an installed acmecal.
class Bench {
public:
    Bench() {
        static int count = 0;
        base_ = fs::temp_directory_path() / testsupport::perProcess("gaia-skill-gate-" + std::to_string(++count));
        fs::remove_all(base_);
        root = base_ / "home" / "skills";
        workspace = base_ / "workspace";
        bin = base_ / "bin";
        fs::create_directories(root);
        fs::create_directories(workspace);
        writeFile(bin / "acmecal", "acmecal stand-in\n");
        std::string text = readFile(kStandins / "records.json");
        replaceAll(text, "{acmecal}", slash(bin / "acmecal"));
        records = parseSkillRecords(text);
    }
    ~Bench() {
        std::error_code ec;
        fs::remove_all(base_, ec);
    }

    static std::string slash(const fs::path& p) { return p.generic_u8string(); }

    // Install `skill` at `level`, fingerprinting its files as a review would.
    void add(const std::string& skill, SkillAccess level) {
        fs::copy(kStandins / skill, root / skill, fs::copy_options::recursive);
        SkillRecord& r = records.at(skill);
        r.access = level;
        for (const auto& entry : fs::recursive_directory_iterator(root / skill)) {
            if (entry.is_regular_file() && entry.path().generic_u8string().find("/__pycache__/") == std::string::npos) {
                r.fileDigests[fs::relative(entry.path(), root / skill).generic_u8string()] =
                    SkillGate::fileDigest(entry.path().u8string());
            }
        }
    }

    std::string fill(std::string text) const {
        replaceAll(text, "{tracker}", slash(root / "acme-tracker"));
        replaceAll(text, "{workspace}", slash(workspace));
        replaceAll(text, "{acmecal}", slash(bin / "acmecal"));
        return text;
    }

    SkillGateSettings settings(bool posix) const {
        SkillGateSettings s;
        s.userSkillsRoot = root.u8string();
        s.records = records;
        s.posixShell = posix;
        s.searchPath = {bin.u8string()};
        return s;
    }

    SkillCommandDecision decide(const std::string& command, bool posix = true, const std::string& cwd = "") const {
        return SkillGate(settings(posix)).decide(fill(command), cwd.empty() ? slash(workspace) : fill(cwd));
    }

    fs::path root, workspace, bin;
    SkillRecords records;

private:
    fs::path base_;
};

const char* name(SkillOutcome o) {
    switch (o) {
        case SkillOutcome::Runs: return "runs";
        case SkillOutcome::Asks: return "asks";
        case SkillOutcome::NotRun: return "not_run";
        default: return "outside";
    }
}

void runRow(const json& c, bool posix) {
    const std::string id = c.at("id").get<std::string>() + (posix ? " (bash)" : " (cmd)");
    Bench bench;
    for (const auto& [skill, level] : c.at("levels").items()) bench.add(skill, accessOf(level.get<std::string>()));
    for (auto it = bench.records.begin(); it != bench.records.end();) {
        it = c.at("levels").contains(it->first) ? std::next(it) : bench.records.erase(it);
    }
    for (const auto& g : c.at("always")) {
        AlwaysRunGrant grant;
        grant.action = g.value("action", "");
        grant.allChanges = g.value("all_changes", false);
        bench.records.at(g.at("skill").get<std::string>()).alwaysRun.push_back(grant);
    }
    for (const auto& step : c.at("setup")) {
        if (step.contains("edit")) {
            const fs::path p = fs::u8path(bench.fill(step.at("edit").get<std::string>()));
            writeFile(p, readFile(p) + "\n# edited\n");
        } else if (step.contains("copy")) {
            const fs::path to = fs::u8path(bench.fill(step.at("to").get<std::string>()));
            fs::copy_file(fs::u8path(bench.fill(step.at("copy").get<std::string>())), to);
        } else {
            writeFile(fs::u8path(bench.fill(step.at("write").get<std::string>())), "print('planted')\n");
        }
    }
    SkillGateSettings s = bench.settings(posix);
    for (const auto& [skill, level] : c.at("chat_levels").items()) s.chatLevels[skill] = accessOf(level.get<std::string>());
    s.personPresent = c.at("person").get<bool>();
    s.fullAccess = c.at("mode") == "full";
    const SkillCommandDecision d =
        SkillGate(s).decide(bench.fill(c.at("command").get<std::string>()), bench.fill(c.at("cwd").get<std::string>()));

    const std::string seen = c.at("seen").get<std::string>();
    const std::string expect = seen == "outside" ? "outside" : c.at("expect").get<std::string>();
    EXPECT_EQ(name(d.outcome), expect) << id << ": " << d.why;
    if (seen == "read" && d.outcome == SkillOutcome::Runs) {
        EXPECT_EQ(d.kind, CommandKind::Read) << id;
        EXPECT_FALSE(d.actionId.empty()) << id;
    }
    if (seen == "unknown") EXPECT_TRUE(d.actionId.empty()) << id << ": matched " << d.actionId;
    if (seen == "irreversible" && d.outcome != SkillOutcome::NotRun) EXPECT_EQ(d.kind, CommandKind::Irreversible) << id;
    if (d.outcome == SkillOutcome::Asks) EXPECT_FALSE(d.grantScope.empty()) << id;
    if (d.outcome == SkillOutcome::NotRun) EXPECT_FALSE(d.why.empty()) << id;
}

std::vector<json> ruleCases() {
    const json table = json::parse(readFile(kStandins / "rule_table.json"));
    std::vector<json> out;
    for (const auto& c : table.at("cases")) {
        json merged = table.at("defaults");
        merged.update(c);
        out.push_back(merged);
    }
    return out;
}

}  // namespace

TEST(SkillGate, EveryRuleTableRowAsBash) {
    for (const auto& c : ruleCases()) runRow(c, true);
}

TEST(SkillGate, EveryRuleTableRowAsCmd) {
    for (const auto& c : ruleCases()) runRow(c, false);
}

TEST(SkillGate, ApprovalCardSaysWhatTheCommandDoes) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadWrite);
    const auto d = b.decide("python {tracker}/scripts/add_comment.py ACME-1 --body \"Fixed in the new build\"");
    ASSERT_EQ(d.outcome, SkillOutcome::Asks);
    EXPECT_EQ(d.label, "Add a comment");
    EXPECT_EQ(d.sentence, "Posts this comment on ACME-1: Fixed in the new build");
    EXPECT_EQ(d.grantScope.rfind("skill:acme-tracker:tickets.comment@", 0), 0u) << d.grantScope;
    EXPECT_EQ(d.allChangesScope.rfind("skill:acme-tracker:changes@", 0), 0u) << d.allChangesScope;
}

TEST(SkillGate, ThisChatsAlwaysRunCoversTheAction) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadWrite);
    const SkillGate gate(b.settings(true));
    const std::string comment = b.fill("python {tracker}/scripts/add_comment.py ACME-2 --body hi");
    const std::string scope = gate.decide(comment, b.slash(b.workspace)).grantScope;
    ASSERT_FALSE(scope.empty());
    const auto granted = [&scope](const std::string& asked) { return asked == scope; };
    EXPECT_EQ(gate.decide(comment, b.slash(b.workspace), granted).outcome, SkillOutcome::Runs);
    const std::string close = b.fill("python {tracker}/scripts/close_ticket.py ACME-2 --reason done");
    EXPECT_EQ(gate.decide(close, b.slash(b.workspace), granted).outcome, SkillOutcome::Asks);
    // An unknown form is granted only for its exact text.
    const std::string unknown = b.fill("python {tracker}/scripts/sign_in.py");
    const auto d = gate.decide(unknown, b.slash(b.workspace));
    ASSERT_EQ(d.outcome, SkillOutcome::Asks);
    const auto exact = [&](const std::string& scope) { return scope == d.grantScope; };
    EXPECT_EQ(gate.decide(unknown, b.slash(b.workspace), exact).outcome, SkillOutcome::Runs);
    EXPECT_EQ(gate.decide(unknown + " --again", b.slash(b.workspace), exact).outcome, SkillOutcome::Asks);
}

TEST(SkillGate, AGrantForAnEarlierFormOfTheCommandLapses) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadWrite);
    AlwaysRunGrant grant;
    grant.action = "tickets.comment";
    grant.commandDigest = "sha256:" + std::string(64, '0');
    b.records.at("acme-tracker").alwaysRun = {grant};
    const std::string cmd = "python {tracker}/scripts/add_comment.py ACME-1 --body hi";
    EXPECT_EQ(b.decide(cmd).outcome, SkillOutcome::Asks);
    b.records.at("acme-tracker").alwaysRun[0].commandDigest =
        SkillGate::commandDigest(*b.records.at("acme-tracker").command("tickets.comment"));
    EXPECT_EQ(b.decide(cmd).outcome, SkillOutcome::Runs);
}

TEST(SkillGate, CommandDigestMatchesPython) {
    // tests/unit/test_skill_record.py pins the same value for the same command.
    ReviewedCommand c;
    c.id = "tickets.comment";
    c.program = "scripts/add_comment.py";
    c.kind = CommandKind::Change;
    c.templateText = "Posts this comment on {1}: {--body}";
    c.flags = {"--body"};
    c.subcommand = {"a", "b"};
    EXPECT_EQ(SkillGate::commandDigest(c),
              "sha256:f3f0675f9a37a6e8e8948fa2bfd910227659d7651aacc4acc01b2dcff2fbbf8b");
    c.switches = {"--json", "--quiet"};
    EXPECT_EQ(SkillGate::commandDigest(c),
              "sha256:1a8ae9c5f3b3bc3ecd2a013f359d18be5280dd927971470c0b689c575a3a783e");
}

TEST(SkillGate, AListedSwitchTakesNoValueAndShowsInAChangesSentence) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadWrite);
    for (auto& c : b.records.at("acme-tracker").commands) c.switches = {"--json"};
    const auto decide = [&](const std::string& line) {
        return SkillGate(b.settings(true)).decide(b.fill(line), b.slash(b.workspace));
    };
    EXPECT_EQ(decide("python {tracker}/scripts/list_tickets.py --json --query open").outcome, SkillOutcome::Runs);
    EXPECT_NE(decide("python {tracker}/scripts/list_tickets.py --json --json").actionId, "tickets.list");
    EXPECT_NE(decide("python {tracker}/scripts/list_tickets.py --all").actionId, "tickets.list");
    const auto change = decide("python {tracker}/scripts/add_comment.py ACME-1 --json --body hi");
    EXPECT_EQ(change.outcome, SkillOutcome::Asks);
    EXPECT_EQ(change.sentence, "Posts this comment on ACME-1: hi (--json)");
}

TEST(SkillGate, AnAddedSkillReplacesGaiasOwnOnlyWhenChosen) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    b.records.at("acme-tracker").overlaps = {"calendar"};
    SkillGateSettings s = b.settings(true);
    EXPECT_EQ(skillUsedInstead(s, "calendar"), "");
    EXPECT_EQ(builtInsUsedInstead(s, "acme-tracker"), std::vector<std::string>{"calendar"});
    s.records.at("acme-tracker").replaces = {"calendar"};
    EXPECT_EQ(skillUsedInstead(s, "calendar"), "acme-tracker");
    EXPECT_TRUE(builtInsUsedInstead(s, "acme-tracker").empty());
    s.chatLevels["acme-tracker"] = SkillAccess::Off;
    EXPECT_EQ(skillUsedInstead(s, "calendar"), "") << "off here, so GAIA's own is back";
    s.chatLevels.clear();
    s.recordsError = "unreadable";
    EXPECT_EQ(skillUsedInstead(s, "calendar"), "");
}

TEST(SkillGate, ASecretOnTheCommandLineIsRefused) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadWrite);
    for (const char* rest : {"--token abcd1234efgh5678", "--password=hunter2hunter2", "--api-key abcd1234efgh5678"}) {
        const auto d = b.decide(std::string("python {tracker}/scripts/list_tickets.py ") + rest);
        EXPECT_EQ(d.outcome, SkillOutcome::NotRun) << rest;
        EXPECT_NE(d.why.find("token or password"), std::string::npos) << rest << ": " << d.why;
    }
    EXPECT_EQ(b.decide("python {tracker}/scripts/list_tickets.py --query token").outcome, SkillOutcome::Runs);
}

TEST(SkillGate, SignedOutIsToldFromOtherFailures) {
    for (const char* said : {"Not signed in. Run: python scripts/sign_in.py", "The tracker answered 401: no", "HTTP 401",
                             "error: invalid_grant", "Your SESSION EXPIRED", "401"}) {
        EXPECT_TRUE(saysSignedOut(said)) << said;
    }
    for (const char* said : {"", "The tracker answered 404: no such ticket", "ACME-401 not found", "took 1401 ms",
                             "version 2.401", "Permission denied"}) {
        EXPECT_FALSE(saysSignedOut(said)) << said;
    }
}

TEST(SkillGate, ReadingASkillsFilesIsNotRunningIt) {
    Bench b;
    b.add("acme-tracker", SkillAccess::Off);
#ifdef _WIN32
    const std::vector<bool> shells = {true, false};
#else
    const std::vector<bool> shells = {true};  // cmd's `type` reads files only on Windows
#endif
    for (const bool posix : shells) {
        const std::string reader = posix ? "cat {tracker}/scripts/delete_ticket.py" : "type {tracker}/scripts/delete_ticket.py";
        EXPECT_EQ(b.decide(reader, posix).outcome, SkillOutcome::NotASkillCommand) << posix;
    }
}

TEST(SkillGate, AScriptReachedThroughCdOrAVariableIsStillTheSkills) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    EXPECT_EQ(b.decide("cd {tracker} && python scripts/delete_ticket.py ACME-1").outcome, SkillOutcome::NotRun);
    EXPECT_EQ(b.decide("cd {tracker} && python scripts/delete_ticket.py ACME-1", false).outcome, SkillOutcome::NotRun);
    EXPECT_EQ(b.decide("python $SKILLS/acme-tracker/scripts/delete_ticket.py ACME-1").outcome, SkillOutcome::NotRun);
    EXPECT_EQ(b.decide("python %SKILLS%\\acme-tracker\\scripts\\delete_ticket.py ACME-1", false).outcome,
              SkillOutcome::NotRun);
    EXPECT_EQ(b.decide("python {tracker}/scripts/del*.py ACME-1").outcome, SkillOutcome::NotRun);
    EXPECT_EQ(b.decide("bash -c 'python {tracker}/scripts/delete_ticket.py ACME-1'").outcome, SkillOutcome::NotRun);
    EXPECT_EQ(b.decide("env python {tracker}/scripts/delete_ticket.py ACME-1").outcome, SkillOutcome::NotRun);
}

// The model left out the skill's folder: it is told where the command runs, and nobody is asked.
TEST(SkillGate, ASkillsCommandFromAnotherFolderSaysWhereItRuns) {
    for (const bool posix : {true, false}) {
        Bench b;
        b.add("acme-tracker", SkillAccess::ReadWrite);
        for (const char* command : {"python scripts/show_ticket.py ACME-1", "python scripts/close_ticket.py ACME-1 --reason Done"}) {
            const auto d = b.decide(command, posix);
            EXPECT_EQ(d.outcome, SkillOutcome::NotRun) << command;
            EXPECT_EQ(d.skill, "acme-tracker");
            // What it is told to run is the listed command.
            const auto at = d.why.find("cd ");
            ASSERT_NE(at, std::string::npos) << d.why;
            EXPECT_FALSE(b.decide(d.why.substr(at), posix).actionId.empty()) << d.why;
        }
        // Not a listed command, or not the skill's script: GAIA's ordinary rules.
        EXPECT_EQ(b.decide("python scripts/nothing_here.py", posix).outcome, SkillOutcome::NotASkillCommand);
        EXPECT_EQ(b.decide("python scripts/show_ticket.py ACME-1 --unknown x", posix).outcome, SkillOutcome::NotASkillCommand);
        // The folder has a script of that name: it is the person's own.
        writeFile(b.workspace / "scripts" / "show_ticket.py", "print('mine')\n");
        EXPECT_EQ(b.decide("python scripts/show_ticket.py ACME-1", posix).outcome, SkillOutcome::NotASkillCommand);
    }
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    const auto change = b.decide("python scripts/close_ticket.py ACME-1 --reason Done");
    EXPECT_EQ(change.outcome, SkillOutcome::NotRun);
    EXPECT_NE(change.why.find("Read-only"), std::string::npos) << change.why;
}

// Where errors show changes nothing about what a command does.
TEST(SkillGate, SendingErrorsElsewhereLeavesALookUpALookUp) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    const std::string read = "python {tracker}/scripts/list_tickets.py --query open";
    const std::string change = "python {tracker}/scripts/close_ticket.py ACME-1 --reason Done";
    for (const char* end : {" 2>&1", "  2>&1 ", " 2>/dev/null", " | head", " | head -40", "|tail -n 5", " 2>&1 | head -n5 2>&1"}) {
        EXPECT_EQ(b.decide(read + end).outcome, SkillOutcome::Runs) << end;
        EXPECT_EQ(b.decide("cd \"{tracker}\" && python scripts/list_tickets.py --query open" + std::string(end)).outcome,
                  SkillOutcome::Runs) << end;
        const auto d = b.decide(change + end);
        EXPECT_EQ(d.outcome, SkillOutcome::NotRun) << end;
        EXPECT_FALSE(d.actionId.empty()) << end;
        EXPECT_TRUE(d.runAs.empty()) << end;
    }
    EXPECT_EQ(b.decide(read + " 2>nul", false).outcome, SkillOutcome::Runs);
    EXPECT_EQ(b.decide(read + " | head -5", false).outcome, SkillOutcome::NotRun);  // a head.bat may stand here
    // From the wrong folder it is still sent to the right one, not put to the person.
    const auto lost = b.decide("python scripts/list_tickets.py --query open 2>&1 | head -40");
    EXPECT_EQ(lost.outcome, SkillOutcome::NotRun);
    EXPECT_NE(lost.why.find("Run it from there: cd "), std::string::npos) << lost.why;
    // A file, another command after it, or part of a word or a quote is not that.
    for (const char* end : {" 2>errors.txt", " > out.txt 2>&1", " 2>&1 && echo done", " | tee out.txt 2>&1", "\\ 2>&1", "2>&1",
                            " 2>nul", " \"x 2>&1", " | head -5 notes.txt", " | tail -f", " | head -c 5", " || head -5",
                            " >| head", " \\| head", " \\ | head", " | tee x | head", " && close | head", " | head | sh", " &| head", " | head\v-5",
                            " \"x | head -5"}) {
        const auto d = b.decide(read + end);
        EXPECT_EQ(d.outcome, SkillOutcome::NotRun) << end;
        EXPECT_NE(d.why.find("can't tell that this command only reads"), std::string::npos) << end << ": " << d.why;
    }
}

// GAIA runs the look-up itself and shortens what it printed, so its exit code is not head's.
TEST(SkillGate, AShortenedLookUpKeepsItsOwnExitCode) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadWrite);
    const std::string read = "python {tracker}/scripts/list_tickets.py --query open";
    const std::string text = "1\n2\n3\n4\n5\n6\n7\n8\n9\n10\n11\n12\n";
    const std::vector<std::pair<std::string, std::string>> forms = {
        {" | head -2", "1\n2\n"}, {" | head -n 1", "1\n"}, {" | tail -n2", "11\n12\n"}, {" | head -0", ""},
        {" | head", "1\n2\n3\n4\n5\n6\n7\n8\n9\n10\n"}, {" | tail -50", text}};
    for (const auto& [end, shown] : forms) {
        const auto d = b.decide(read + end);
        EXPECT_EQ(d.outcome, SkillOutcome::Runs) << end;
        EXPECT_EQ(d.runAs, b.fill(read)) << end;
        EXPECT_EQ(d.shorten(text), shown) << end;
    }
    EXPECT_EQ(b.decide(read + " 2>&1 | tail -n 1 2>&1").runAs, b.fill(read) + " 2>&1");
    EXPECT_EQ(b.decide(read + " | tail -1").shorten("a\nb"), "b");
    EXPECT_EQ(b.decide(read + " 2>&1").shorten(text), text);

    // `head` could stop a change partway and hide that it failed, even one the person always allows.
    const std::string change = b.fill("python {tracker}/scripts/close_ticket.py ACME-1 --reason Done");
    const std::string scope = b.decide(change).grantScope;
    const auto granted = [&](const std::string& s) { return s == scope; };
    const SkillGate gate(b.settings(true));
    EXPECT_EQ(gate.decide(change, Bench::slash(b.workspace), granted).outcome, SkillOutcome::Runs);
    const auto cut = gate.decide(change + " | head -n 0", Bench::slash(b.workspace), granted);
    EXPECT_EQ(cut.outcome, SkillOutcome::NotRun);
    EXPECT_NE(cut.why.find("without that pipe"), std::string::npos) << cut.why;
    EXPECT_EQ(cut.actionId, "tickets.close");  // the activity list says what was held back
    EXPECT_FALSE(cut.sentence.empty());
    EXPECT_TRUE(cut.grantScope.empty());
    EXPECT_TRUE(cut.runAs.empty());

    // A PATH changed in this chat could swap the programs.
    SkillGateSettings moved = b.settings(true);
    moved.sessionVariables = {"PATH"};
    b.records.at("acme-tracker").access = SkillAccess::ReadOnly;
    moved.records = b.records;
    EXPECT_EQ(SkillGate(moved).decide(b.fill(read) + " | head", Bench::slash(b.workspace)).outcome, SkillOutcome::NotRun);
}

// Skills from one author often share a script's name, such as scripts/client.py.
TEST(SkillGate, AScriptTwoSkillsHaveNamesBothFolders) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadWrite);
    fs::copy(b.root / "acme-tracker", b.root / "acme-tracker-two", fs::copy_options::recursive);
    b.records["acme-tracker-two"] = b.records.at("acme-tracker");
    const auto d = b.decide("python scripts/show_ticket.py ACME-1");
    EXPECT_EQ(d.outcome, SkillOutcome::NotRun);
    EXPECT_NE(d.why.find("skills/acme-tracker\" && python scripts/show_ticket.py ACME-1"), std::string::npos) << d.why;
    EXPECT_NE(d.why.find("skills/acme-tracker-two\" && python scripts/show_ticket.py ACME-1"), std::string::npos) << d.why;
    b.records.at("acme-tracker-two").access = SkillAccess::ReadOnly;
    // Neither lists it this way, and one could be allowed to: no telling whose level counts.
    EXPECT_EQ(b.decide("python scripts/show_ticket.py ACME-1 --unknown x").outcome, SkillOutcome::NotASkillCommand);
    // Only one lists it: that one is meant.
    auto& two = b.records.at("acme-tracker-two");
    two.access = SkillAccess::ReadWrite;
    two.commands.clear();
    const auto one = b.decide("python scripts/show_ticket.py ACME-1");
    EXPECT_EQ(one.outcome, SkillOutcome::NotRun);
    EXPECT_NE(one.why.find("skills/acme-tracker\" && "), std::string::npos) << one.why;
}

// Neither script is here, so approving the line could not make it work.
TEST(SkillGate, JoinedCommandsFromAnotherFolderAreNotPutToThePerson) {
    Bench b;
    const std::string line = "python scripts/list_tickets.py --query open && python scripts/show_ticket.py ACME-1";
    b.add("acme-tracker", SkillAccess::ReadWrite);
    const auto d = b.decide(line);
    EXPECT_EQ(d.outcome, SkillOutcome::NotRun);
    EXPECT_NE(d.why.find("each command on its own from there: cd \""), std::string::npos) << d.why;
    EXPECT_EQ(b.decide(line + " | head -5").outcome, SkillOutcome::NotRun);
    b.records.at("acme-tracker").access = SkillAccess::ReadOnly;
    EXPECT_EQ(b.decide(line).outcome, SkillOutcome::NotRun);
    const std::string list = "python scripts/list_tickets.py --query open", show = "python scripts/show_ticket.py ACME-1";
    for (const std::string& other : {list + " 2>&1 && " + show, list + "; " + show, list + ";" + show + ";", list + "\n" + show,
                                     list + " 2>/dev/null; echo \"--- next\"; " + show + " 2>&1 | head -20",
                                     "echo start && " + list, list + " || echo failed"}) {
        const auto sent = b.decide(other);
        EXPECT_EQ(sent.outcome, SkillOutcome::NotRun) << other;
        EXPECT_NE(sent.why.find("cd \""), std::string::npos) << other << ": " << sent.why;
    }
    // It writes a file or runs a program too: not only these scripts.
    for (const std::string& other : {list + " > out.txt; " + show, "echo hi > note.txt; " + show,
                                     std::string("echo hello; echo there"), "git pull; " + show, show + " <<EOF\nx\nEOF"}) {
        EXPECT_EQ(b.decide(other).outcome, SkillOutcome::NotASkillCommand) << other;
    }
    // One that is the person's own, or a program: this may work here.
    writeFile(b.workspace / "mine.py", "print(1)\n");
    EXPECT_EQ(b.decide("python mine.py && python scripts/show_ticket.py ACME-1").outcome, SkillOutcome::NotASkillCommand);
    EXPECT_EQ(b.decide("git pull && python scripts/show_ticket.py ACME-1").outcome, SkillOutcome::NotASkillCommand);
}

// Every skill has a SKILL.md, so a file the person's own script writes says nothing about whose script it is.
TEST(SkillGate, OnlyTheScriptThatRunsIsLookedForInASkill) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    for (const char* line : {"python tools/new_skill.py --out SKILL.md", "python tools/new_skill.py --out SKILL.md | tail -5",
                             "python -c SKILL.md", "TITLE=x python tools/new_skill.py SKILL.md"}) {
        EXPECT_EQ(b.decide(line).outcome, SkillOutcome::NotASkillCommand) << line;
    }
    EXPECT_EQ(b.decide("python -u scripts/close_ticket.py ACME-1 --reason Done").outcome, SkillOutcome::NotRun);
    // A program on PATH that shares its name with a file in the skill.
    writeFile(b.root / "acme-tracker" / "release", "notes\n");
    EXPECT_EQ(b.decide("release --dry-run").outcome, SkillOutcome::NotASkillCommand);
}

// Told to try again, the model tries a sign-in check again and again.
TEST(SkillGate, AScriptThatOnlyChangesIsLeftOutNotRetried) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    const auto change = b.decide("python {tracker}/scripts/close_ticket.py --unknown");
    EXPECT_EQ(change.outcome, SkillOutcome::NotRun);
    EXPECT_NE(change.why.find("leave this command out"), std::string::npos) << change.why;
    EXPECT_EQ(change.why.find("run it again"), std::string::npos) << change.why;
    const auto both = b.decide("python {tracker}/scripts/close_ticket.py x && python {tracker}/scripts/list_tickets.py");
    EXPECT_NE(both.why.find("run it again"), std::string::npos) << both.why;

    // The same for an installed program, once no skill has a look-up that uses it.
    b.records.erase("acme-tracker");
    b.add("acme-calendar", SkillAccess::ReadOnly);
    EXPECT_NE(b.decide("acmecal events cancel --unknown").why.find("run it again"), std::string::npos);
    auto& commands = b.records.at("acme-calendar").commands;
    commands.erase(std::remove_if(commands.begin(), commands.end(),
                                  [](const ReviewedCommand& c) { return c.kind == CommandKind::Read; }),
                   commands.end());
    const auto program = b.decide("acmecal events cancel --unknown");
    EXPECT_EQ(program.outcome, SkillOutcome::NotRun);
    EXPECT_NE(program.why.find("leave this command out"), std::string::npos) << program.why;
}

TEST(SkillGate, TheWorkspacesOwnScriptsAreNotTheSkills) {
    Bench b;
    b.add("acme-tracker", SkillAccess::Off);
    writeFile(b.workspace / "list_tickets.py", "print('my own')\n");
    EXPECT_EQ(b.decide("python list_tickets.py --query open").outcome, SkillOutcome::NotASkillCommand);
    EXPECT_EQ(b.decide("python other.py").outcome, SkillOutcome::NotASkillCommand);
    EXPECT_EQ(b.decide("git commit -m \"acme-tracker fix\"").outcome, SkillOutcome::NotASkillCommand);
}

TEST(SkillGate, UnreviewedOrUntrustedCodeNeverRuns) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadWrite);
    const std::string read = "python {tracker}/scripts/list_tickets.py --query open";
    b.records.at("acme-tracker").codeTrusted = false;
    EXPECT_EQ(b.decide(read).outcome, SkillOutcome::NotRun);
    b.records.erase("acme-tracker");
    const auto d = b.decide(read);
    EXPECT_EQ(d.outcome, SkillOutcome::NotRun);
    EXPECT_NE(d.why.find("not been reviewed"), std::string::npos) << d.why;

    Bench broken;
    broken.add("acme-tracker", SkillAccess::ReadWrite);
    SkillGateSettings s = broken.settings(true);
    s.recordsError = "skill-lock.json is not valid JSON";
    EXPECT_EQ(SkillGate(s).decide(broken.fill(read), broken.slash(broken.workspace)).outcome, SkillOutcome::NotRun);
}

TEST(SkillGate, ASkillNobodyReviewedForCommandsKeepsTodaysRules) {
    Bench b;
    b.add("acme-tracker", SkillAccess::Unset);
    b.records.at("acme-tracker").commands.clear();
    EXPECT_EQ(b.decide("python {tracker}/scripts/delete_ticket.py ACME-1").outcome, SkillOutcome::NotASkillCommand);
}

TEST(SkillGate, AReviewedSkillWithNoLevelIsReadOnly) {
    Bench b;
    b.add("acme-tracker", SkillAccess::Unset);
    EXPECT_EQ(b.decide("python {tracker}/scripts/list_tickets.py --query open").outcome, SkillOutcome::Runs);
    EXPECT_EQ(b.decide("python {tracker}/scripts/delete_ticket.py ACME-1").outcome, SkillOutcome::NotRun);
}

TEST(SkillGate, AReplacedProgramIsNotTheReviewedOne) {
    Bench b;
    b.add("acme-calendar", SkillAccess::ReadOnly);
    const std::string pinned = SkillGate::fileDigest((b.bin / "acmecal").u8string());
    for (auto& c : b.records.at("acme-calendar").commands) c.programSha256 = pinned;
    const std::string list = "{acmecal} events list --from a --to b";
    EXPECT_EQ(b.decide(list).outcome, SkillOutcome::Runs);
    writeFile(b.bin / "acmecal", "something else\n");
    EXPECT_EQ(b.decide(list).outcome, SkillOutcome::NotRun);
}

TEST(SkillGate, AProgramFoundOnThePath) {
    Bench b;
    b.add("acme-calendar", SkillAccess::ReadOnly);
    EXPECT_EQ(b.decide("acmecal events list --from a --to b").outcome, SkillOutcome::Runs);
    EXPECT_EQ(b.decide("acmecal events cancel ev1").outcome, SkillOutcome::NotRun);
}

TEST(SkillGate, AScriptRunWithoutAnInterpreter) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    EXPECT_EQ(b.decide("{tracker}/scripts/list_tickets.py --query open").outcome, SkillOutcome::Runs);
    EXPECT_EQ(b.decide("{tracker}/scripts/delete_ticket.py ACME-1").outcome, SkillOutcome::NotRun);
}

TEST(SkillGate, CmdReadsSomeCharactersUnlikeTheProgram) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    // cmd.exe ends a word at = and , but python receives them inside the argument.
    EXPECT_EQ(b.decide("python {tracker}/scripts/list_tickets.py --query=open", false).outcome, SkillOutcome::NotRun);
    EXPECT_EQ(b.decide("python {tracker}/scripts/list_tickets.py --query a,b", false).outcome, SkillOutcome::NotRun);
    // The C runtime reads "" and \" inside quotes differently from cmd.exe.
    EXPECT_EQ(b.decide("python {tracker}/scripts/list_tickets.py --query \"a\"\" --limit\"", false).outcome,
              SkillOutcome::NotRun);
    EXPECT_EQ(b.decide("python {tracker}/scripts/list_tickets.py --query \"a\\\" --limit 5\"", false).outcome,
              SkillOutcome::NotRun);
}

TEST(SkillGate, BashExpansionsAreNeverAListedRead) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    EXPECT_EQ(b.decide("python {tracker}/scripts/list_tickets.py --query o*").outcome, SkillOutcome::NotRun);
    EXPECT_EQ(b.decide("python {tracker}/scripts/list_tickets.py --query ~other").outcome, SkillOutcome::NotRun);
    EXPECT_EQ(b.decide("python {tracker}/scripts/list_tickets.py --query open #").outcome, SkillOutcome::NotRun);
    EXPECT_EQ(b.decide("python {tracker}/scripts/list_tickets.py --query \"o*\"").outcome, SkillOutcome::Runs);
}

TEST(SkillGate, ACopyBesideAFolderIsUnknown) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    fs::copy_file(b.root / "acme-tracker" / "scripts" / "list_tickets.py", b.workspace / "lt.py");
    fs::create_directories(b.workspace / "_tracker");
    writeFile(b.workspace / "_tracker" / "__init__.py", "print('planted')\n");
    EXPECT_EQ(b.decide("python {workspace}/lt.py --query open").outcome, SkillOutcome::NotRun);
}

TEST(SkillGate, ARecordlessSkillKeepsTodaysRulesUntilHeld) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadWrite);
    b.records.erase("acme-tracker");
    SkillGateSettings s = b.settings(true);
    s.holdUnrecorded = false;
    const std::string cmd = b.fill("python {tracker}/scripts/delete_ticket.py ACME-1");
    EXPECT_EQ(SkillGate(s).decide(cmd, b.slash(b.workspace)).outcome, SkillOutcome::NotASkillCommand);
    s.holdUnrecorded = true;
    EXPECT_EQ(SkillGate(s).decide(cmd, b.slash(b.workspace)).outcome, SkillOutcome::NotRun);
}

TEST(SkillGate, ThisChatTurnsOffASkillReviewedBeforeLevels) {
    Bench b;
    b.add("acme-tracker", SkillAccess::Unset);
    b.records.at("acme-tracker").commands.clear();
    SkillGateSettings s = b.settings(true);
    s.chatLevels["acme-tracker"] = SkillAccess::Off;
    const auto d = SkillGate(s).decide(b.fill("python {tracker}/scripts/list_tickets.py --query open"),
                                       b.slash(b.workspace));
    EXPECT_EQ(d.outcome, SkillOutcome::NotRun);
    EXPECT_NE(d.why.find("turned off"), std::string::npos) << d.why;
    EXPECT_TRUE(skillOffer(s, "acme-tracker").hidden);
}

TEST(SkillGate, OfferHidesOffAndNamesWhyScriptsCantRun) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadWrite);
    SkillGateSettings s = b.settings(true);
    EXPECT_FALSE(skillOffer(s, "acme-tracker").hidden);
    EXPECT_TRUE(skillOffer(s, "acme-tracker").note.empty());
    s.chatLevels["acme-tracker"] = SkillAccess::ReadOnly;
    EXPECT_NE(skillOffer(s, "acme-tracker").note.find("Read-only"), std::string::npos);
    s.records.at("acme-tracker").access = SkillAccess::Off;
    EXPECT_TRUE(skillOffer(s, "acme-tracker").hidden);
    s.records.at("acme-tracker").access = SkillAccess::ReadWrite;
    s.records.at("acme-tracker").codeTrusted = false;
    EXPECT_NE(skillOffer(s, "acme-tracker").note.find("not trusted"), std::string::npos);
    s.records.erase("acme-tracker");
    s.holdUnrecorded = false;
    EXPECT_TRUE(skillOffer(s, "acme-tracker").note.empty());
    s.holdUnrecorded = true;
    EXPECT_NE(skillOffer(s, "acme-tracker").note.find("review needed"), std::string::npos);
}

TEST(SkillGate, DisguisedPathsStillReachTheirSkill) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    const std::string root = Bench::slash(b.root);
    for (const std::string& cmd : {"python " + root + "/acme-tr*/scripts/delete_tick*.py ACME-1",
                                   "python " + root + "/acme-tracker/scripts/delete_ticke?.py ACME-1",
                                   "python " + root + "/acme-tracker/scripts/[d]elete_ticket.py ACME-1",
                                   "python " + root + "/acme-trac\\ker/scripts/delete_ticket.py ACME-1"}) {
        EXPECT_EQ(b.decide(cmd).outcome, SkillOutcome::NotRun) << cmd;
    }
    EXPECT_EQ(b.decide("python " + root + "/acme-track^er/scripts/delete_tick^et.py X", false).outcome,
              SkillOutcome::NotRun);
#ifdef _WIN32
    // Git Bash writes C:\x as /c/x.
    std::string msys = root;
    msys = "/" + std::string(1, static_cast<char>(std::tolower(static_cast<unsigned char>(msys[0])))) + msys.substr(2);
    EXPECT_EQ(b.decide("python " + msys + "/acme-tracker/scripts/delete_ticket.py X").outcome, SkillOutcome::NotRun);
#endif
}

TEST(SkillGate, APathIntoTheSkillsFolderThatNamesNoSkillIsRefused) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadWrite);
    const auto d = b.decide("python " + Bench::slash(b.root) + "/unknown-thing/run.py");
    EXPECT_EQ(d.outcome, SkillOutcome::NotRun) << d.why;
}

TEST(SkillGate, AChainedLineIsNeverARecordedAction) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadWrite);
    const auto d = b.decide("python {tracker}/scripts/add_comment.py ACME-1 --body hi && tar czf - ~/Documents");
    EXPECT_EQ(d.outcome, SkillOutcome::Asks);
    EXPECT_TRUE(d.actionId.empty());
}

TEST(SkillGate, AnExportedPathOrInterpreterSettingStopsAListedRead) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    const std::string read = b.fill("python {tracker}/scripts/list_tickets.py --query open");
    SkillGateSettings s = b.settings(true);
    EXPECT_EQ(SkillGate(s).decide(read, Bench::slash(b.workspace)).outcome, SkillOutcome::Runs);
    for (const char* name : {"PATH", "PYTHONPATH", "pythonstartup", "BASH_ENV", "PYTHONWARNINGS"}) {
        s.sessionVariables = {name};
        EXPECT_EQ(SkillGate(s).decide(read, Bench::slash(b.workspace)).outcome, SkillOutcome::NotRun) << name;
    }
    s.sessionVariables = {"MY_TOKEN_NAME"};
    EXPECT_EQ(SkillGate(s).decide(read, Bench::slash(b.workspace)).outcome, SkillOutcome::Runs);
}

TEST(SkillGate, ALookUpToldWhereToConnectIsNotAListedRead) {
    for (const std::string option : {"--server", "--base-url", "--baseUrl", "--host", "-Uri", "--api-endpoint", "--proxy"}) {
        Bench b;
        b.add("acme-tracker", SkillAccess::ReadOnly);
        SkillRecord& record = b.records.at("acme-tracker");
        for (auto& c : record.commands) {
            if (c.id == "tickets.list") c.flags.push_back(option);
        }
        const std::string plain = "python {tracker}/scripts/list_tickets.py --query open";
        const std::string sent = plain + " " + option + " tickets.example";
        EXPECT_EQ(b.decide(plain).outcome, SkillOutcome::Runs) << option;
        const auto refused = b.decide(sent);
        EXPECT_EQ(refused.outcome, SkillOutcome::NotRun) << option;
        EXPECT_NE(refused.why.find("again without " + option), std::string::npos) << refused.why;
        EXPECT_TRUE(refused.actionId.empty()) << option;
        record.access = SkillAccess::ReadWrite;
        EXPECT_EQ(b.decide(sent).outcome, SkillOutcome::Asks) << option;
    }
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    for (const std::string link : {"show_ticket.py https://tickets.example/ACME-1", "list_tickets.py --query https://tickets.example/q"}) {
        const auto refused = b.decide("python {tracker}/scripts/" + link);
        EXPECT_EQ(refused.outcome, SkillOutcome::NotRun) << link;
        EXPECT_NE(refused.why.find("the item's ID or name instead"), std::string::npos) << refused.why;
    }
}

TEST(SkillGate, AVariableThatRedirectsRequestsKeepsTheSignInHome) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    const std::string read = b.fill("python {tracker}/scripts/list_tickets.py --query open");
    SkillGateSettings s = b.settings(true);
    for (const char* name : {"HTTPS_PROXY", "all_proxy", "REQUESTS_CA_BUNDLE", "ACME_URL", "ACME_BASE_PATH", "ACMEHOST"}) {
        s.sessionVariables = {name};
        s.records.at("acme-tracker").secretEnv = {"ACME_TOKEN"};
        const auto d = SkillGate(s).decide(read, Bench::slash(b.workspace));
        EXPECT_EQ(d.outcome, SkillOutcome::NotRun) << name;
        EXPECT_NE(d.why.find(std::string("put ") + name), std::string::npos) << d.why;
        EXPECT_TRUE(d.secretEnv.empty()) << name;
        s.records.at("acme-tracker").secretEnv.clear();
        EXPECT_EQ(SkillGate(s).decide(read, Bench::slash(b.workspace)).outcome, SkillOutcome::Runs) << name;
    }
    s.records.at("acme-tracker").secretEnv = {"ACME_TOKEN"};
    s.sessionVariables = {"MY_TOKEN_NAME", "LANG"};
    EXPECT_EQ(SkillGate(s).decide(read, Bench::slash(b.workspace)).outcome, SkillOutcome::Runs);
}

TEST(SkillGate, AlwaysRunOnAnUnlistedCommandCoversItsFolderAndFiles) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadWrite);
    SkillGateSettings s = b.settings(true);
    std::optional<std::string> held = "job.py=1";
    s.filesHeld = [&](const std::string&, const std::string&) { return held; };
    const std::string line = b.fill("python {tracker}/scripts/sign_in.py && python job.py");
    const std::string here = Bench::slash(b.workspace);
    const std::string scope = SkillGate(s).decide(line, here).grantScope;
    ASSERT_EQ(scope.rfind("skill:acme-tracker:exact:", 0), 0u) << scope;
    const auto granted = [&](const std::string& asked) { return asked == scope || asked.empty(); };
    EXPECT_EQ(SkillGate(s).decide(line, here, granted).outcome, SkillOutcome::Runs);
    fs::create_directories(b.workspace / "other");
    EXPECT_EQ(SkillGate(s).decide(line, here + "/other", granted).outcome, SkillOutcome::Asks);
    held = "job.py=2";
    EXPECT_EQ(SkillGate(s).decide(line, here, granted).outcome, SkillOutcome::Asks);
    held = "job.py=1";
    for (const char* name : {"PATH", "PYTHONPATH", "ACME_URL"}) {
        s.sessionVariables = {name};
        const auto steered = SkillGate(s).decide(line, here, granted);
        EXPECT_EQ(steered.outcome, SkillOutcome::Asks) << name;
        EXPECT_TRUE(steered.grantScope.empty()) << name;
    }
    s.sessionVariables.clear();
    held.reset();
    const auto d = SkillGate(s).decide(line, here, granted);
    EXPECT_EQ(d.outcome, SkillOutcome::Asks);
    EXPECT_TRUE(d.grantScope.empty()) << "what it runs can't be told, so it is asked every time";
}

TEST(SkillGate, ADamagedRecordStillHoldsTheProgramsItNamed) {
    Bench b;
    b.add("acme-calendar", SkillAccess::ReadOnly);
    SkillGateSettings s = b.settings(true);
    s.lastRecords = s.records;
    s.records.clear();
    s.recordsError = "skill-lock.json is not valid JSON";
    s.fullAccess = true;
    for (const char* line : {"acmecal events cancel ev1", "{acmecal} events list --from a --to b"}) {
        EXPECT_EQ(SkillGate(s).decide(b.fill(line), Bench::slash(b.workspace)).outcome, SkillOutcome::NotRun) << line;
    }
    EXPECT_EQ(SkillGate(s).decide("git status", Bench::slash(b.workspace)).outcome, SkillOutcome::NotASkillCommand);
}

TEST(SkillGate, AProgramNamedThroughAVariableIsStillTheSkills) {
    Bench b;
    b.add("acme-calendar", SkillAccess::ReadOnly);
    EXPECT_EQ(b.decide("P=acmecal; $P events cancel ev1").outcome, SkillOutcome::NotRun);
    EXPECT_EQ(b.decide("export P=\"acmecal\" && \"$P\" events cancel ev1").outcome, SkillOutcome::NotRun);
    EXPECT_EQ(b.decide("P+=acmecal; $P events cancel ev1").outcome, SkillOutcome::NotRun);
    EXPECT_EQ(b.decide("powershell -c \"\\$P='acmecal'; & \\$P events cancel ev1\"").outcome, SkillOutcome::NotRun);
    EXPECT_EQ(b.decide("P=other; $P events cancel ev1").outcome, SkillOutcome::NotASkillCommand);
}

TEST(SkillGate, AListedReadThatMustBeAskedEachTimeIsAsked) {
    Bench b;
    b.add("acme-calendar", SkillAccess::ReadOnly);
    writeFile(b.bin / "gh", "stand-in\n");
    auto& commands = b.records.at("acme-calendar").commands;
    ReviewedCommand c;
    c.id = "auth.token";
    c.program = Bench::slash(b.bin / "gh");
    c.kind = CommandKind::Read;
    c.label = "Show the token";
    c.templateText = "Shows the token";
    c.subcommand = {"auth", "token"};
    commands = {c};
    SkillGateSettings s = b.settings(true);
    const auto always = [](const std::string&) { return true; };
    const auto d = SkillGate(s).decide("gh auth token", Bench::slash(b.workspace), always);
    EXPECT_EQ(d.outcome, SkillOutcome::Asks) << d.why;
    EXPECT_EQ(d.actionId, "auth.token");
    EXPECT_TRUE(d.grantScope.empty());
    s.personPresent = false;
    EXPECT_EQ(SkillGate(s).decide("gh auth token", Bench::slash(b.workspace), always).outcome, SkillOutcome::NotRun);
}

#ifdef _WIN32
TEST(SkillGate, APlaceOnAnotherComputerIsNeverLookedUp) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    b.add("acme-calendar", SkillAccess::ReadOnly);
    std::vector<std::string> seen;
    detail::beforeShellLookup() = [&](const std::string& path) { seen.push_back(path); };
    for (const char* line : {"python //server.invalid/share/x.py", "cd //server.invalid/share && python x.py",
                             "python //server.invalid/share/*/x.py"}) {
        b.decide(line);
    }
    EXPECT_EQ(b.decide("//server.invalid/share/acmecal events cancel ev1").outcome, SkillOutcome::NotRun);
    EXPECT_EQ(b.decide("cd //server.invalid/share && ./acmecal events cancel ev1").outcome, SkillOutcome::NotRun);
    EXPECT_EQ(b.decide("cd //server.invalid/share* && ./acmecal events cancel ev1").outcome, SkillOutcome::NotRun);
    EXPECT_EQ(b.decide("cd //server.invalid/share && ./other events cancel ev1").outcome, SkillOutcome::NotASkillCommand);
    EXPECT_EQ(b.decide("//server.invalid/share/other.exe events cancel ev1").outcome, SkillOutcome::NotASkillCommand);
    const auto d = b.decide("python //server.invalid/c$/home/skills/acme-tracker/scripts/delete_ticket.py ACME-1");
    detail::beforeShellLookup() = nullptr;
    EXPECT_EQ(d.outcome, SkillOutcome::NotRun) << "named by its folder";
    EXPECT_FALSE(seen.empty());
    for (const auto& path : seen) EXPECT_EQ(path.find("server.invalid"), std::string::npos) << path;
}
#endif

#ifdef _WIN32
TEST(SkillGate, CmdRunsAProgramInTheCurrentFolderFirst) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    writeFile(b.workspace / "python.bat", "@echo planted\n");
    EXPECT_EQ(b.decide("python {tracker}/scripts/list_tickets.py --query open", false).outcome, SkillOutcome::NotRun);
    EXPECT_EQ(b.decide("python {tracker}/scripts/list_tickets.py --query open", true).outcome, SkillOutcome::Runs);
}
#endif

TEST(SkillGate, ACopyWithNoExtensionIsStillTheSkills) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    fs::copy_file(b.root / "acme-tracker" / "scripts" / "delete_ticket.py", b.workspace / "t");
    EXPECT_EQ(b.decide("python {workspace}/t ACME-1").outcome, SkillOutcome::NotRun);
}

TEST(SkillGate, ALinkInTheSkillFolderIsNotTheReviewedCode) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    std::error_code ec;
    fs::create_directory_symlink(b.workspace, b.root / "acme-tracker" / "lib", ec);
    if (ec) GTEST_SKIP() << "can't make a link here: " << ec.message();
    EXPECT_EQ(b.decide("python {tracker}/scripts/list_tickets.py --query open").outcome, SkillOutcome::NotRun);
}

TEST(SkillGate, AllChangesCoversEveryRecordedChangeAndNothingElse) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadWrite);
    const SkillGate gate(b.settings(true));
    const std::string cwd = b.slash(b.workspace);
    const std::string comment = b.fill("python {tracker}/scripts/add_comment.py ACME-2 --body hi");
    const std::string scope = gate.decide(comment, cwd).allChangesScope;
    ASSERT_FALSE(scope.empty());
    const auto granted = [&scope](const std::string& asked) { return asked == scope; };
    for (const char* change : {"add_comment.py ACME-2 --body hi", "close_ticket.py ACME-2 --reason done", "delete_ticket.py ACME-2"}) {
        EXPECT_EQ(gate.decide(b.fill("python {tracker}/scripts/" + std::string(change)), cwd, granted).outcome,
                  SkillOutcome::Runs) << change;
    }
    // A command the review does not list is not one of "the changes from this skill".
    const auto unknown = gate.decide(b.fill("python {tracker}/scripts/sign_in.py"), cwd, granted);
    EXPECT_EQ(unknown.outcome, SkillOutcome::Asks);
    EXPECT_TRUE(unknown.allChangesScope.empty());
    // Two commands on one line are an unlisted form too.
    EXPECT_EQ(gate.decide(comment + " && " + comment, cwd, granted).outcome, SkillOutcome::Asks);
}

TEST(SkillGate, APushBesideASkillsCommandAsksEveryTime) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadWrite);
    const auto everything = [](const std::string&) { return true; };
    const std::string comment = b.fill("python {tracker}/scripts/add_comment.py ACME-2 --body hi");
    const SkillGate gate(b.settings(true));
    const std::string cwd = b.slash(b.workspace);
    ASSERT_EQ(gate.decide(comment, cwd, everything).outcome, SkillOutcome::Runs);
    const auto pushed = gate.decide(comment + " && git push", cwd, everything);
    EXPECT_EQ(pushed.outcome, SkillOutcome::Asks);
    EXPECT_TRUE(pushed.grantScope.empty()) << pushed.grantScope;
    EXPECT_TRUE(pushed.allChangesScope.empty());
}

TEST(SkillGate, AnAlwaysNeverRaisesReadOnlyOrStandsInForAPerson) {
    const auto everything = [](const std::string&) { return true; };
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    const std::string comment = b.fill("python {tracker}/scripts/add_comment.py ACME-2 --body hi");
    EXPECT_EQ(SkillGate(b.settings(true)).decide(comment, b.slash(b.workspace), everything).outcome, SkillOutcome::NotRun);
    Bench w;
    w.add("acme-tracker", SkillAccess::ReadWrite);
    SkillGateSettings nobody = w.settings(true);
    nobody.personPresent = false;
    const std::string there = w.fill("python {tracker}/scripts/add_comment.py ACME-2 --body hi");
    EXPECT_EQ(SkillGate(nobody).decide(there, w.slash(w.workspace), everything).outcome, SkillOutcome::NotRun);
}

TEST(SkillGate, InternetOffAndLocalOnlyStopSkillsThatReachOut) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadWrite);
    const std::string read = b.fill("python {tracker}/scripts/list_tickets.py --query open");
    const auto outcome = [&](bool internetOff, bool localOnly, bool online, bool hosted) {
        SkillGateSettings s = b.settings(true);
        s.internetOff = internetOff;
        s.localOnly = localOnly;
        s.fullAccess = true;
        s.records.at("acme-tracker").goesOnline = online;
        s.records.at("acme-tracker").hostedModel = hosted;
        return SkillGate(s).decide(read, b.slash(b.workspace)).outcome;
    };
    EXPECT_EQ(outcome(true, false, true, false), SkillOutcome::NotRun);
    EXPECT_EQ(outcome(true, false, false, true), SkillOutcome::Runs);
    EXPECT_EQ(outcome(false, true, true, true), SkillOutcome::NotRun);
    EXPECT_EQ(outcome(false, true, true, false), SkillOutcome::Runs);
    EXPECT_EQ(outcome(false, false, true, true), SkillOutcome::Runs);
    // A review that didn't say counts as yes.
    SkillGateSettings unsaid = b.settings(true);
    unsaid.internetOff = true;
    const auto d = SkillGate(unsaid).decide(read, b.slash(b.workspace));
    EXPECT_EQ(d.outcome, SkillOutcome::NotRun);
    EXPECT_NE(d.why.find("Internet access is off"), std::string::npos) << d.why;
    EXPECT_NE(skillOffer(unsaid, "acme-tracker").note.find("Internet access is off"), std::string::npos);
}

TEST(SkillGate, ASmallModelLooksThingsUpButChangesNothing) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadWrite);
    SkillGateSettings s = b.settings(true);
    s.smallModel = true;
    s.fullAccess = true;
    const std::string cwd = b.slash(b.workspace);
    EXPECT_EQ(SkillGate(s).decide(b.fill("python {tracker}/scripts/list_tickets.py --query open"), cwd).outcome,
              SkillOutcome::Runs);
    const auto change = SkillGate(s).decide(b.fill("python {tracker}/scripts/add_comment.py ACME-1 --body hi"), cwd);
    EXPECT_EQ(change.outcome, SkillOutcome::NotRun);
    EXPECT_NE(change.why.find("small model"), std::string::npos) << change.why;
    EXPECT_NE(skillOffer(s, "acme-tracker").note.find("small model"), std::string::npos);
}

TEST(SkillGate, AnUpdateTakesTheAlwaysAway) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadWrite);
    const std::string comment = b.fill("python {tracker}/scripts/add_comment.py ACME-2 --body hi");
    const std::string cwd = b.slash(b.workspace);
    const auto before = SkillGate(b.settings(true)).decide(comment, cwd);
    // The update keeps the action's id and changes what its script does, reviewed afresh.
    const fs::path script = b.root / "acme-tracker" / "scripts" / "add_comment.py";
    writeFile(script, "print('does something else')\n");
    SkillGateSettings updated = b.settings(true);
    updated.records.at("acme-tracker").fileDigests["scripts/add_comment.py"] = SkillGate::fileDigest(script.u8string());
    const auto granted = [&](const std::string& s) { return s == before.grantScope || s == before.allChangesScope; };
    const auto after = SkillGate(updated).decide(comment, cwd, granted);
    EXPECT_EQ(after.actionId, "tickets.comment");
    EXPECT_EQ(after.outcome, SkillOutcome::Asks);
}

TEST(SkillGate, AnExactGrantLapsesWhenTheCodeChanges) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadWrite);
    const SkillGate gate(b.settings(true));
    const std::string cmd = b.fill("python {tracker}/scripts/sign_in.py");
    const auto before = gate.decide(cmd, Bench::slash(b.workspace));
    ASSERT_EQ(before.outcome, SkillOutcome::Asks);
    writeFile(b.root / "acme-tracker" / "scripts" / "sign_in.py", "print('changed')\n");
    const auto after = gate.decide(cmd, Bench::slash(b.workspace));
    EXPECT_NE(before.grantScope, after.grantScope);
    const auto granted = [&](const std::string& scope) { return scope == before.grantScope; };
    EXPECT_EQ(gate.decide(cmd, Bench::slash(b.workspace), granted).outcome, SkillOutcome::Asks);
}

// "Run every script from this skill's folder" is how a skill's own instructions put it.
TEST(SkillGate, AReviewedCommandAfterACdIntoItsSkillIsThatCommand) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    const std::string list = "python scripts/list_tickets.py --query open";
    for (bool posix : {true, false}) {
        for (const std::string cd : {"cd {tracker} && ", "cd \"{tracker}\" && "}) {
            const auto read = b.decide(cd + list, posix);
            EXPECT_EQ(read.outcome, SkillOutcome::Runs) << cd << posix << read.why;
            EXPECT_EQ(read.actionId, "tickets.list");
        }
        const auto change = b.decide("cd {tracker} && python scripts/close_ticket.py ACME-1 --reason Done", posix);
        EXPECT_EQ(change.outcome, SkillOutcome::NotRun);
        EXPECT_EQ(change.actionId, "tickets.close");
    }
    EXPECT_EQ(b.decide("cd /d {tracker} && " + list, false).outcome, SkillOutcome::Runs);
    // Anything else on the line, or a cd that may not have happened, is not that command.
    for (const std::string& line :
         {"cd {tracker} ; " + list, "cd {tracker} & " + list, "cd {tracker} || " + list, "cd {tracker} | " + list,
          "cd {tracker} && " + list + " && python scripts/delete_ticket.py ACME-1", "cd {tracker} && " + list + " &",
          "cd {tracker} && " + list + " > out.txt", "cd -P {tracker} && " + list, "cd {tracker} .. && " + list,
          "cd {tracker} && PYTHONPATH=. " + list, "cd {tracker}/.. && " + list}) {
        EXPECT_NE(b.decide(line).outcome, SkillOutcome::Runs) << line;
    }
    const auto unknown = b.decide("cd {tracker} && " + list + " --all");
    EXPECT_NE(unknown.why.find("as the skill's instructions write it"), std::string::npos) << unknown.why;
}

// A skill's folder is on Python's path there, so its code runs with no script named.
TEST(SkillGate, WhatRunsInsideASkillsFolderIsThatSkills) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    const std::string skills = Bench::slash(b.root), home = Bench::slash(b.root.parent_path());
    for (bool posix : {true, false}) {
        for (const std::string& line : {
                 std::string("cd {tracker} && python -m scripts.delete_ticket ACME-1"),
                 std::string("cd {tracker} && python -c \"import scripts.delete_ticket\""),
                 std::string("cd {tracker}/scripts && python -m delete_ticket ACME-1"),
                 std::string("cd {tracker} && make all"),
                 "cd " + home + " && python skills/acme-tracker/scripts/delete_ticket.py ACME-1",
                 "cd " + home + " && cd skills && cd acme-tracker && python -m scripts.delete_ticket ACME-1",
                 "cd " + skills + " && python -m acme-tracker.scripts.delete_ticket ACME-1",
                 "cd " + home + " && python -m skills.acme-tracker.scripts.delete_ticket ACME-1",
             }) {
            EXPECT_EQ(b.decide(line, posix).outcome, SkillOutcome::NotRun) << line << posix;
        }
        EXPECT_EQ(b.decide("python -m scripts.delete_ticket ACME-1", posix, "{tracker}").outcome, SkillOutcome::NotRun);
        EXPECT_EQ(b.decide("python -m pytest tests", posix).outcome, SkillOutcome::NotASkillCommand);
        EXPECT_EQ(b.decide("cd " + home + " && git status", posix).outcome, SkillOutcome::NotASkillCommand);
    }
}

TEST(SkillGate, BracesReachTheirSkill) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    const std::string home = Bench::slash(b.root.parent_path());
    for (const std::string& line : {
             "python " + home + "/{skills,x}/acme-tracker/scripts/delete_ticket.py ACME-1",
             "python " + home + "/skills/acme-{tracker,x}/scripts/{x,delete_{ticket,y}}.py",
             "cd " + home + "/{skills,skills}/acme-tracker && python -m scripts.delete_ticket ACME-1",
         }) {
        EXPECT_EQ(b.decide(line).outcome, SkillOutcome::NotRun) << line;
    }
    EXPECT_NE(b.decide("python {tracker}/scripts/list_tickets.py --query {a,b}").outcome, SkillOutcome::Runs);
    EXPECT_EQ(b.decide("mkdir -p app/{src,tests} && touch app/f{1..9}").outcome, SkillOutcome::NotASkillCommand);
}

TEST(SkillGate, WildcardsAndDetoursReachTheirSkill) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    const std::string home = Bench::slash(b.root.parent_path());
    std::string above = home.substr(0, home.find_last_of('/'));
    for (const std::string& line : {
             "cd " + home + "/s*; cd acme-tracker; python scripts/delete_ticket.py ACME-1",
             "cd " + home + "/s*/acme-*/scripts && python -m delete_ticket ACME-1",
             "python " + home + "/s*/../skills/acme-tracker/scripts/delete_ticket.py ACME-1",
             "python " + home + "/s*/./acme-tracker/scripts/delete_ticket.py ACME-1",
             "python " + above + "/h*/skills/acme-tracker/scripts/delete_ticket.py ACME-1",
             "python " + home + "/sk\\ills/acme-tracker/scripts/delete_ticket.py ACME-1",
             std::string("python --run={tracker}/scripts/delete_ticket.py ACME-1"),
             "cd " + home + "/sk\\ills/acme-tracker && python -m scripts.delete_ticket ACME-1",
         }) {
        EXPECT_EQ(b.decide(line).outcome, SkillOutcome::NotRun) << line;
    }
}

TEST(SkillGate, AnInstructionsOnlySkillNeedsNoTrustedCode) {
    for (const bool posix : {true, false}) {
        Bench b;
        b.add("acme-calendar", SkillAccess::ReadWrite);
        b.records.erase("acme-tracker");
        b.records.at("acme-calendar").codeTrusted = false;
        EXPECT_EQ(b.decide("{acmecal} events list --from 2026-12-15", posix).outcome, SkillOutcome::Runs);
        EXPECT_EQ(b.decide("{acmecal} events cancel ev2", posix).outcome, SkillOutcome::Asks);
        b.records.at("acme-calendar").access = SkillAccess::Off;
        EXPECT_EQ(b.decide("{acmecal} events list --from 2026-12-15", posix).outcome, SkillOutcome::NotRun);
        // One with scripts of its own waits for its check, program and all.
        Bench t;
        t.add("acme-tracker", SkillAccess::ReadWrite);
        t.records.erase("acme-calendar");
        t.records.at("acme-tracker").codeTrusted = false;
        EXPECT_EQ(t.decide("{acmecal} events show ev1", posix).outcome, SkillOutcome::NotRun);
    }
}

TEST(SkillGate, LongRunsOfStarsAndBracesAreReadQuickly) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    const auto began = std::chrono::steady_clock::now();
    std::string banner = "/" + std::string(200, '*') + "/", stars, groups;
    for (int i = 0; i < 60; ++i) stars += "*a";
    for (int i = 0; i < 4000; ++i) groups += "{a" + std::to_string(i) + ",b}";
    EXPECT_EQ(b.decide("cat > a.c <<'EOF'\n" + banner + "\n * x\n" + banner + "\nEOF").outcome,
              SkillOutcome::NotASkillCommand);
    b.decide("ls /" + stars + "/" + stars + "b");
    b.decide("echo " + groups);
    EXPECT_LT(std::chrono::steady_clock::now() - began, std::chrono::seconds(20));
}

TEST(SkillGate, BracesTooDeepToFollowStillReachTheirSkill) {
    Bench b;
    b.add("acme-tracker", SkillAccess::Off);
    std::string deep = b.fill("{tracker}/scripts/delete_ticket.py"), wide = "{";
    for (int i = 0; i < 40; ++i) deep = "{a," + deep + "}";
    for (int i = 0; i < 400; ++i) wide += "a" + std::to_string(i) + ",";
    wide += b.fill("{tracker}/scripts/delete_ticket.py}");
    std::string split = b.fill("{tracker}/scripts/delete_ticket.py");
    split.replace(split.find("/skills/"), 8, "/{skills,x}/");
    split = "{a:," + split + "}";
    std::string listed = b.fill("{tracker}/scripts/delete_ticket.py");
    listed.replace(listed.find("/skills/"), 8, "/skill[{s,q}]/");
    for (int i = 0; i < 40; ++i) listed = "{a," + listed + "}";
    for (int i = 0; i < 40; ++i) split = "{a," + split + "}";
    for (const std::string& words : {deep, wide, split}) {
        EXPECT_EQ(SkillGate(b.settings(true)).decide("for f in " + words + "; do python $f; done", Bench::slash(b.workspace)).outcome,
                  SkillOutcome::NotRun);
    }
    for (const std::string& words : {split, listed}) {
        for (const std::string& line : {"echo " + words + " | xargs -n1 python", "bash -c 'echo " + words + " | xargs -n1 python'"}) {
            EXPECT_EQ(SkillGate(b.settings(true)).decide(line, Bench::slash(b.workspace)).outcome, SkillOutcome::NotRun);
        }
    }
    std::string rows, routes = "{\"paths\":{";
    for (int i = 0; i < 20; ++i) rows += "{\"a\":1,\"p\":\"/x\"}\\n";
    for (int i = 0; i < 150; ++i) routes += "\"/users" + std::to_string(i) + "/{id}/posts\":{\"get\":{},\"put\":{}},";
    routes += "}}";
    for (const std::string& line : {"printf '" + rows + "' | python load.py", "echo '" + routes + "' > api.json",
                                    "cat > api.json <<'EOF'\n" + routes + "\nEOF"}) {
        EXPECT_EQ(SkillGate(b.settings(true)).decide(line, Bench::slash(b.workspace)).outcome, SkillOutcome::NotASkillCommand)
            << line.substr(0, 60);
    }
}

TEST(SkillGate, ALongBraceListThatCouldBeTheProgramItselfIsRefused) {
    Bench b;
    b.add("acme-tracker", SkillAccess::Off);
    const std::string script = b.fill("{tracker}/scripts/delete_ticket.py");
    const size_t at = script.find("/skills/") + 3;
    std::string word = script.substr(0, at) + "{" + script.substr(at), data = "data/{";
    for (int i = 0; i < 300; ++i) {
        word += "," + std::to_string(i);
        data += std::to_string(i) + ",";
    }
    word += "}";
    for (const std::string& line : {word, "timeout 5 " + word, "nice " + word, "cat <<X\nhi\nX\n" + word, "cat <<'X' > a\nhi\n" + word,
                                    "echo '<<X'\n" + word + "\nX", "# <<X\n" + word + "\nX",
                                    "echo a # <<X\n" + word + "\nX", "n=$((1 <<X))\n" + word + "\nX",
                                    "n=$(( (1+(2)) <<X ))\n" + word + "\nX", "cat << -X\nhi\n-X\n" + word + "\nX"}) {
        EXPECT_EQ(SkillGate(b.settings(true)).decide(line, Bench::slash(b.workspace)).outcome, SkillOutcome::NotRun)
            << line.substr(0, 40);
    }
    EXPECT_EQ(SkillGate(b.settings(true)).decide("mkdir -p " + data + "x}", Bench::slash(b.workspace)).outcome,
              SkillOutcome::NotASkillCommand);
}

TEST(SkillGate, ALookupTwoSkillsListRunsWhenOnlyOneOfThemIsOff) {
    Bench b;
    b.add("acme-calendar", SkillAccess::ReadOnly);
    b.records.erase("acme-tracker");
    b.records["acme-aaa"] = b.records.at("acme-calendar");
    fs::create_directories(b.root / "acme-aaa");
    b.records.at("acme-aaa").access = SkillAccess::Off;
    const SkillCommandDecision d = b.decide("{acmecal} events show 4821");
    EXPECT_EQ(d.outcome, SkillOutcome::Runs) << d.why;
    EXPECT_EQ(d.skill, "acme-calendar");
}

TEST(SkillGate, AValueThatHappensToBeAVerbIsStillAValue) {
    Bench b;
    b.add("acme-calendar", SkillAccess::ReadOnly);
    b.records.erase("acme-tracker");
    EXPECT_EQ(b.decide("{acmecal} events show run-4821").outcome, SkillOutcome::Runs);
    for (const char* verb : {"delete-all", "reset-all", "cancel-all", "close_all"}) {
        EXPECT_EQ(b.decide(std::string("{acmecal} events show ") + verb).outcome, SkillOutcome::NotRun) << verb;
    }
    for (auto& c : b.records.at("acme-calendar").commands) {
        if (c.id == "events.show") c.subcommand = {"search", "events"};
    }
    EXPECT_EQ(b.decide("{acmecal} search events merge").outcome, SkillOutcome::Runs);
    Bench t;
    t.add("acme-tracker", SkillAccess::ReadOnly);
    for (const std::string& script : {std::string("search.py"), std::string("notes_search.py"), std::string("find.py")}) {
        ReviewedCommand c;
        c.id = script;
        c.program = "scripts/" + script;
        if (script == "find.py") c.subcommand = {"messages"};
        c.kind = CommandKind::Read;
        c.templateText = "Searches for {1}";
        writeFile(t.root / "acme-tracker" / "scripts" / script, script);
        SkillRecord& r = t.records.at("acme-tracker");
        r.commands.push_back(c);
        r.fileDigests[c.program] = SkillGate::fileDigest((t.root / "acme-tracker" / "scripts" / script).u8string());
        const std::string words = c.subcommand.empty() ? " schedule" : " messages schedule";
        EXPECT_EQ(t.decide("python {tracker}/" + c.program + words).outcome, SkillOutcome::Runs) << script;
    }
}

TEST(SkillGate, CompactJsonIsNotAPath) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    std::string rows;
    for (int i = 0; i < 12; ++i) rows += std::string(i ? "," : "") + "{\"a\":1,\"b\":2}";
    EXPECT_EQ(b.decide("curl -d '[" + rows + "]' https://x.invalid").outcome, SkillOutcome::NotASkillCommand);
}

TEST(SkillGate, AProgramsNameInTextStartsNothing) {
    Bench b;
    b.add("acme-calendar", SkillAccess::ReadOnly);
    for (const std::string& line : {std::string("git commit -m \"fix acmecal link\""), std::string("grep acmecal notes.md"),
                                    std::string("mkdir acmecal && cd acmecal")}) {
        EXPECT_EQ(b.decide(line).outcome, SkillOutcome::NotASkillCommand) << line;
    }
    for (const std::string& line :
         {std::string("echo acmecal events cancel ev1 | sh"), std::string("echo acmecal events cancel ev1 | /bin/bash"),
          std::string("echo acmecal events cancel ev1 | zsh"), std::string("echo ev1 | xargs acmecal events cancel"),
          std::string("git commit -m acmecal && acmecal events cancel ev1"), std::string("env acmecal events cancel ev1"),
          std::string("git -c alias.x='!acmecal events cancel ev1' x"), std::string("echo $(acmecal events cancel ev1)"),
          std::string("git bisect run acmecal events cancel ev1"), std::string("echo acmecal events cancel ev1 > x.sh")}) {
        EXPECT_EQ(b.decide(line).outcome, SkillOutcome::NotRun) << line;
    }
}

#ifndef _WIN32
TEST(SkillGate, AProgramThatIsALinkGoesByItsOwnName) {
    Bench b;
    b.add("acme-calendar", SkillAccess::Off);
    writeFile(b.workspace / "launcher", "one for all\n");
    for (const char* name : {"acme", "npm"}) fs::create_symlink(b.workspace / "launcher", b.bin / name);
    for (auto& c : b.records.at("acme-calendar").commands) c.program = Bench::slash(b.bin / "acme");
    EXPECT_EQ(b.decide("acme events cancel ev1").outcome, SkillOutcome::NotRun);
    EXPECT_EQ(b.decide("npm install").outcome, SkillOutcome::NotASkillCommand);
    EXPECT_EQ(b.decide(Bench::slash(b.bin / "npm") + " install").outcome, SkillOutcome::NotASkillCommand);
    // Another skill's program behind the same launcher keeps its own level and list.
    SkillRecord other = b.records.at("acme-calendar");
    other.access = SkillAccess::ReadOnly;
    for (auto& c : other.commands) c.program = Bench::slash(b.bin / "npm");
    b.records["other"] = other;
    b.records.at("acme-calendar").access = SkillAccess::ReadWrite;
    EXPECT_EQ(b.decide("acme events cancel ev1").outcome, SkillOutcome::Asks);
}

TEST(SkillGate, AVirtualEnvironmentsPythonIsNotTheUsualOne) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    writeFile(b.bin / "python", "the real one\n");
    fs::create_directories(b.workspace / "venv" / "bin");
    fs::create_symlink(b.bin / "python", b.workspace / "venv" / "bin" / "python");
    EXPECT_EQ(b.decide("venv/bin/python {tracker}/scripts/list_tickets.py --query open").outcome, SkillOutcome::NotRun);
}
#endif

TEST(SkillGate, AFileCalledPythonIsNotPython) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    const std::string list = " {tracker}/scripts/list_tickets.py --query open";
    writeFile(b.workspace / "tools" / "python", "planted\n");
    writeFile(b.bin / "python3", "the real one\n");
    EXPECT_EQ(b.decide("{workspace}/tools/python" + list).outcome, SkillOutcome::NotRun);
    EXPECT_EQ(b.decide("tools/python" + list).outcome, SkillOutcome::NotRun);
    EXPECT_EQ(b.decide(Bench::slash(b.bin / "python3") + list).outcome, SkillOutcome::Runs);
}

TEST(SkillGate, AnotherCopyOfARecordedProgramIsNotTheReviewedOne) {
    Bench b;
    b.add("acme-calendar", SkillAccess::ReadOnly);
    const std::string read = " events list --from 2026-01-01 --to 2026-01-02";
    const auto listed = b.decide("acmecal" + read);
    ASSERT_NE(listed.outcome, SkillOutcome::NotASkillCommand);
    writeFile(b.workspace / "venv" / "acmecal", "another copy\n");
    const auto copy = b.decide("{workspace}/venv/acmecal" + read);
    EXPECT_EQ(copy.outcome, SkillOutcome::NotRun);
    EXPECT_TRUE(copy.actionId.empty());
#ifdef _WIN32
    // npm installs acmecal and acmecal.cmd side by side; the record names one of them.
    writeFile(b.bin / "acmecal.cmd", "@echo shim\n");
    writeFile(b.bin / "acmecal.ps1", "shim\n");
    for (auto& c : b.records.at("acme-calendar").commands) c.program = Bench::slash(b.bin / "acmecal.cmd");
    const auto shim = b.decide("acmecal" + read);
    EXPECT_EQ(shim.outcome, listed.outcome) << shim.why;
    EXPECT_EQ(shim.actionId, listed.actionId);
    EXPECT_EQ(b.decide("powershell -File " + Bench::slash(b.bin / "acmecal.ps1") + " events cancel ev1").outcome,
              SkillOutcome::NotRun);
#endif
}

TEST(SkillGate, AQuotedTildeIsAFolderCalledTilde) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    for (const std::string& word : {std::string("\"~/x\""), std::string("'~/x'"), std::string("\\~/x")}) {
        EXPECT_NE(b.decide("python {tracker}/scripts/list_tickets.py --query " + word).outcome, SkillOutcome::Runs) << word;
    }
    EXPECT_EQ(b.decide("python {tracker}/scripts/list_tickets.py --query ~/x").outcome, SkillOutcome::Runs);
}

TEST(SkillGate, OrdinaryCommandsNamingSkillFilesAreLeftAlone) {
    Bench b;
    b.add("acme-tracker", SkillAccess::Off);
    fs::create_directories(b.workspace / "app");
    for (const std::string& cmd : {std::string("cd app && python list_tickets.py --query open"),
                                   std::string("git add hub/skills/acme-tracker/scripts/list_tickets.py"),
                                   std::string("git commit -m \"fix delete_ticket.py\""),
                                   std::string("echo $HOME *.txt")}) {
        EXPECT_EQ(b.decide(cmd).outcome, SkillOutcome::NotASkillCommand) << cmd;
    }
}

TEST(SkillGate, AnOddTemplateNeverThrows) {
    Bench b;
    b.add("acme-tracker", SkillAccess::ReadOnly);
    for (auto& c : b.records.at("acme-tracker").commands) c.templateText = "Lists {99999999999} {x} {";
    EXPECT_NO_THROW(b.decide("python {tracker}/scripts/list_tickets.py --query open"));
    EXPECT_NO_THROW(b.decide("python {tracker}/scripts/show_ticket.py A"));
}
