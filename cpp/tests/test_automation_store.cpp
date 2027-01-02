// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include "support/env.h"

#include <chrono>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <random>
#include <set>
#include <string>
#include <thread>

#include "../agents/gaiacpp/gaia_agent.h"
#include <gaia/automation_store.h>
#include "support/mock_llm_server.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

struct TempDir {
    fs::path path;
    TempDir() {
        std::mt19937_64 rng(std::random_device{}());
        path = fs::temp_directory_path() / ("gaia-auto-test-" + std::to_string(rng()));
        fs::create_directories(path);
    }
    ~TempDir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

double localEpoch(int year, int month, int day, int hour, int minute) {
    std::tm tm{};
    tm.tm_year = year - 1900;
    tm.tm_mon = month - 1;
    tm.tm_mday = day;
    tm.tm_hour = hour;
    tm.tm_min = minute;
    tm.tm_sec = 0;
    tm.tm_isdst = -1;
    return static_cast<double>(std::mktime(&tm));
}

}  // namespace

TEST(AutomationStorePathTest, DefaultPathTrimsAndExpandsVariables) {
    testsupport::EnvGuard home("GAIA_HOME");
    testsupport::EnvGuard config("GAIA_CONFIG_DIR");
    testsupport::EnvGuard root("GAIA_CPP_9763_AUTOMATIONS_HOME");
    const fs::path dir = fs::temp_directory_path() / "gaia-9763-automations-home";
    config.clear();
    root.set(dir.string());
    home.set("  ${GAIA_CPP_9763_AUTOMATIONS_HOME}  ");
    EXPECT_EQ(fs::path(AutomationStore::defaultPath()), dir / "automations" / "automations.json");
}

TEST(AutomationTimingTest, ParseIntervalsValidAndFloor) {
    EXPECT_EQ(AutomationStore::parseInterval("30m"), 1800);
    EXPECT_EQ(AutomationStore::parseInterval("every 6h"), 6 * 3600);
    EXPECT_EQ(AutomationStore::parseInterval("1d"), 86400);
    EXPECT_EQ(AutomationStore::parseInterval("1h30m"), 5400);
    EXPECT_EQ(AutomationStore::parseInterval("2 weeks"), 14 * 86400);
    EXPECT_EQ(AutomationStore::parseInterval("5 minutes"), 300);

    EXPECT_THROW(AutomationStore::parseInterval("1m"), std::invalid_argument);
    EXPECT_THROW(AutomationStore::parseInterval("4m"), std::invalid_argument);
    EXPECT_THROW(AutomationStore::parseInterval("0m"), std::invalid_argument);
    EXPECT_THROW(AutomationStore::parseInterval("nonsense"), std::invalid_argument);
    EXPECT_THROW(AutomationStore::parseInterval(""), std::invalid_argument);
}

TEST(AutomationTimingTest, ParseWhenRelativeClockAndIso) {
    const double now = localEpoch(2026, 11, 6, 14, 0);

    EXPECT_DOUBLE_EQ(AutomationStore::parseWhen("10m", now), now + 600);
    EXPECT_DOUBLE_EQ(AutomationStore::parseWhen("in 2 hours", now), now + 7200);
    EXPECT_DOUBLE_EQ(AutomationStore::parseWhen("+1h30m", now), now + 5400);
    EXPECT_DOUBLE_EQ(AutomationStore::parseWhen("3 days", now), now + 3 * 86400);

    EXPECT_DOUBLE_EQ(AutomationStore::parseWhen("17:30", now), localEpoch(2026, 11, 6, 17, 30));
    EXPECT_DOUBLE_EQ(AutomationStore::parseWhen("5pm", now), localEpoch(2026, 11, 6, 17, 0));
    EXPECT_DOUBLE_EQ(AutomationStore::parseWhen("9am", now), localEpoch(2026, 11, 7, 9, 0));
    EXPECT_DOUBLE_EQ(AutomationStore::parseWhen("tomorrow 9am", now), localEpoch(2026, 11, 7, 9, 0));
    EXPECT_DOUBLE_EQ(AutomationStore::parseWhen("at 12:15am", now), localEpoch(2026, 11, 7, 0, 15));
    EXPECT_DOUBLE_EQ(AutomationStore::parseWhen("2026-12-01T09:00", now), localEpoch(2026, 12, 1, 9, 0));

    EXPECT_DOUBLE_EQ(AutomationStore::parseWhen("6am tomorrow", now), localEpoch(2026, 11, 7, 6, 0));
    EXPECT_DOUBLE_EQ(AutomationStore::parseWhen("at 17:30 today", now), localEpoch(2026, 11, 6, 17, 30));
    EXPECT_DOUBLE_EQ(AutomationStore::parseWhen("2026-12-27T06:00:00-0800", now),
                     AutomationStore::parseWhen("2026-12-27T06:00:00-08:00", now));

    EXPECT_THROW(AutomationStore::parseWhen("tomorrow", now), std::invalid_argument);
    EXPECT_THROW(AutomationStore::parseWhen("today 9am", now), std::invalid_argument);
    EXPECT_THROW(AutomationStore::parseWhen("yesterday", now), std::invalid_argument);
    EXPECT_THROW(AutomationStore::parseWhen("25:00", now), std::invalid_argument);
    EXPECT_THROW(AutomationStore::parseWhen("13pm", now), std::invalid_argument);
    EXPECT_THROW(AutomationStore::parseWhen("0m", now), std::invalid_argument);
    EXPECT_THROW(AutomationStore::parseWhen("2020-01-01T00:00", now), std::invalid_argument);
}

TEST(AutomationTimingTest, ParseQuietAndDays) {
    EXPECT_EQ(AutomationStore::parseQuiet("22:00-07:00"), "22:00-07:00");
    EXPECT_THROW(AutomationStore::parseQuiet("25:00-07:00"), std::invalid_argument);
    EXPECT_THROW(AutomationStore::parseQuiet("overnight"), std::invalid_argument);

    EXPECT_EQ(AutomationStore::parseDays("weekdays"), "mon,tue,wed,thu,fri");
    EXPECT_EQ(AutomationStore::parseDays("weekends"), "sat,sun");
    EXPECT_EQ(AutomationStore::parseDays("mon,wed,fri"), "mon,wed,fri");
    EXPECT_EQ(AutomationStore::parseDays("fri-mon"), "mon,fri,sat,sun");
    EXPECT_THROW(AutomationStore::parseDays("someday"), std::invalid_argument);
    EXPECT_THROW(AutomationStore::parseDays(""), std::invalid_argument);
}

TEST(AutomationStoreTest, ValidateCheckCommands) {
    EXPECT_NO_THROW(AutomationStore::validateCheckCommand("gaia automation ci-status --repo amd/gaia --branch main"));
    EXPECT_NO_THROW(AutomationStore::validateCheckCommand("gh pr view 12 --repo amd/gaia --json reviewDecision"));
    EXPECT_NO_THROW(AutomationStore::validateCheckCommand("gh api repos/amd/gaia/pulls"));
    EXPECT_NO_THROW(AutomationStore::validateCheckCommand("gh search prs --repo amd/gaia is:open"));

    EXPECT_THROW(AutomationStore::validateCheckCommand(""), std::invalid_argument);
    EXPECT_THROW(AutomationStore::validateCheckCommand("rm -rf /"), std::invalid_argument);
    EXPECT_THROW(AutomationStore::validateCheckCommand("/usr/bin/gh pr view 12 --repo amd/gaia"), std::invalid_argument);
    EXPECT_THROW(AutomationStore::validateCheckCommand("gh pr view 12"), std::invalid_argument);
    EXPECT_THROW(AutomationStore::validateCheckCommand("gh pr list --repo amd/gaia --paginate"), std::invalid_argument);
    EXPECT_THROW(AutomationStore::validateCheckCommand("gh pr merge 12 --repo amd/gaia"), std::invalid_argument);
    EXPECT_THROW(AutomationStore::validateCheckCommand("gh repo diff --repo amd/gaia"), std::invalid_argument);
    EXPECT_THROW(AutomationStore::validateCheckCommand("gh workflow view 1 --repo amd/gaia"), std::invalid_argument);
    EXPECT_THROW(AutomationStore::validateCheckCommand("gh pr view 12 --repo amd/gaia --web"), std::invalid_argument);
    EXPECT_THROW(AutomationStore::validateCheckCommand("gh api graphql -R amd/gaia"), std::invalid_argument);
    EXPECT_THROW(AutomationStore::validateCheckCommand("gh auth status --show-token -R amd/gaia"),
                 std::invalid_argument);
    EXPECT_THROW(AutomationStore::validateCheckCommand("gh pr view 12 --repo amd/gaia; echo pwn"),
                 std::invalid_argument);
    EXPECT_THROW(AutomationStore::validateCheckCommand("gh pr view 12 --repo amd/gaia | cat"), std::invalid_argument);
}

TEST(AutomationStoreTest, PreviewingATriggerNeverRunsItsCheck) {
    TempDir dir;
    AutomationStore store((dir.path / "automations" / "automations.json").u8string());
    int checks = 0;
    store.setCheckRunner([&](const std::string&, const std::vector<std::string>&) -> AutomationStore::CheckResult {
        ++checks;
        return {true, "baseline"};
    });
    ToolRegistry reg;
    store.registerTools(reg);
    int cards = 0;
    reg.setConfirmCallback([&](const std::string&, const json&) {
        EXPECT_EQ(checks, 0);
        return ++cards == 1 ? ToolConfirmResult::DENY : ToolConfirmResult::ALLOW_ONCE;
    });
    const json args = {{"name", "Main CI"}, {"every", "15m"}, {"prompt", "Summarize failures"},
                       {"check", "gaia automation ci-status --repo amd/gaia --branch main"}};
    const json denied = reg.executeTool("create_automation", args);
    ASSERT_EQ(denied.value("status", ""), "denied") << denied;
    EXPECT_EQ(cards, 1);
    EXPECT_EQ(checks, 0);
    EXPECT_TRUE(store.list().empty());

    reg.forgetDeclinedCalls();  // A different chat asks for the same trigger.
    const json allowed = reg.executeTool("create_automation", args);
    ASSERT_EQ(allowed.value("status", ""), "success") << allowed;
    EXPECT_EQ(cards, 2);
    EXPECT_EQ(checks, 1);
}

TEST(AutomationStoreTest, TriggerTrialCheckRecordsBaselineAndFailsLoudly) {
    TempDir dir;
    const fs::path storePath = dir.path / "automations" / "automations.json";
    AutomationStore store(storePath.u8string());
    const double now = localEpoch(2026, 11, 6, 14, 0);

    // Failed trial check must fail loudly and must NOT write the trigger to disk.
    store.setCheckRunner([](const std::string&, const std::vector<std::string>&) -> AutomationStore::CheckResult {
        return {false, "gh: not logged in"};
    });
    AutomationStore::CreateRequest req;
    req.name = "Main CI";
    req.every = "15m";
    req.prompt = "Summarize failures";
    req.check = "gaia automation ci-status --repo amd/gaia --branch main";
    EXPECT_THROW(store.create(req, now), std::invalid_argument);
    EXPECT_TRUE(store.list().empty());

    // Passing trial check records checked=true and saves baseline output.
    std::vector<std::string> seenArgv;
    store.setCheckRunner([&](const std::string&, const std::vector<std::string>& argv) -> AutomationStore::CheckResult {
        seenArgv = argv;
        return {true, "amd/gaia@main: all workflows passing"};
    });
    const Automation created = store.create(req, now);
    EXPECT_EQ(created.kind, "trigger");
    EXPECT_TRUE(created.checked);
    EXPECT_EQ(created.lastOutput, "amd/gaia@main: all workflows passing");
    ASSERT_FALSE(seenArgv.empty());
    EXPECT_EQ(seenArgv[0], "gaia");

    // Editing check with a failing check leaves the existing trigger untouched.
    store.setCheckRunner([](const std::string&, const std::vector<std::string>&) -> AutomationStore::CheckResult {
        return {false, "bad repo"};
    });
    AutomationStore::EditRequest badEdit;
    badEdit.ref = created.id;
    badEdit.check = "gh pr view 1 --repo amd/gaia";
    EXPECT_THROW(store.edit(badEdit, now), std::invalid_argument);
    const auto unchanged = store.list();
    ASSERT_EQ(unchanged.size(), 1u);
    EXPECT_EQ(unchanged[0].check, req.check);
    EXPECT_TRUE(unchanged[0].checked);
    EXPECT_EQ(unchanged[0].lastOutput, "amd/gaia@main: all workflows passing");

    // Editing check with a passing check updates check + baseline + checked=true.
    store.setCheckRunner([](const std::string&, const std::vector<std::string>&) -> AutomationStore::CheckResult {
        return {true, "APPROVED"};
    });
    const Automation edited = store.edit(badEdit, now);
    EXPECT_EQ(edited.check, "gh pr view 1 --repo amd/gaia");
    EXPECT_TRUE(edited.checked);
    EXPECT_EQ(edited.lastOutput, "APPROVED");
    EXPECT_EQ(edited.failures, 0);
}

TEST(AutomationStoreTest, RemoveDropsAlreadyFiredOutboxEntries) {
    TempDir dir;
    const fs::path storePath = dir.path / "automations" / "automations.json";
    const fs::path outboxPath = dir.path / "automations" / "outbox.json";
    fs::create_directories(storePath.parent_path());
    {
        std::ofstream out(outboxPath);
        out << json{{"deliveries",
                     json::array({
                         {{"id", "d1"}, {"automation_id", "a1"}, {"name", "Call Sam"}},
                         {{"id", "d2"}, {"automation_id", "a2"}, {"name", "Water plants"}},
                     })}}
                   .dump(2);
    }

    AutomationStore store(storePath.u8string());
    const Automation byName = store.remove("call sam");
    EXPECT_EQ(byName.kind, "waiting");
    EXPECT_EQ(byName.name, "Call Sam");

    const Automation byWaitingId = store.remove("waiting:d2");
    EXPECT_EQ(byWaitingId.kind, "waiting");
    EXPECT_EQ(byWaitingId.name, "Water plants");

    {
        std::ifstream in(outboxPath);
        const json obJson = json::parse(in);
        EXPECT_TRUE(obJson["deliveries"].empty());
    }
    EXPECT_THROW(store.remove("waiting:d2"), std::invalid_argument);
}

TEST(AutomationStoreTest, CrudLifecycleSchemaAndOutboxDrop) {
    TempDir dir;
    const fs::path storePath = dir.path / "automations" / "automations.json";
    const fs::path outboxPath = dir.path / "automations" / "outbox.json";
    AutomationStore store(storePath.u8string());
    const double now = localEpoch(2026, 11, 6, 14, 0);

    AutomationStore::CreateRequest req;
    req.name = "Call Sam";
    req.at = "5pm";
    req.say = "Call Sam about the venue";
    const Automation created = store.create(req, now);
    EXPECT_EQ(created.id.size(), 8u);
    EXPECT_EQ(created.name, "Call Sam");
    EXPECT_EQ(created.kind, "reminder");
    EXPECT_EQ(created.say, "Call Sam about the venue");
    EXPECT_EQ(created.everySeconds, 0);
    EXPECT_DOUBLE_EQ(created.nextAt, localEpoch(2026, 11, 6, 17, 0));
    EXPECT_FALSE(created.paused);

    // Verify exact Python AutomationStore JSON schema on disk (close handle before edit replaces file on Windows).
    {
        std::ifstream in(storePath);
        ASSERT_TRUE(in);
        const json raw = json::parse(in);
        ASSERT_TRUE(raw.is_object() && raw["automations"].is_array());
        ASSERT_EQ(raw["automations"].size(), 1u);
        const json& row = raw["automations"][0];
        for (const char* key : {"id", "name", "kind", "prompt", "say", "every_seconds", "next_at", "check", "quiet",
                                "days", "paused", "created_at", "last_run_at", "runs", "last_output", "checked",
                                "failures", "last_alert"}) {
            EXPECT_TRUE(row.contains(key)) << "missing key: " << key;
        }
    }

    // Duplicate name (case-insensitive) fails loudly.
    AutomationStore::CreateRequest dup;
    dup.name = "call sam";
    dup.at = "10m";
    dup.say = "again";
    EXPECT_THROW(store.create(dup, now), std::invalid_argument);

    // Edit by name.
    AutomationStore::EditRequest edit;
    edit.ref = "call sam";
    edit.say = "Call Sam at 6pm";
    edit.at = "6pm";
    const Automation edited = store.edit(edit, now);
    EXPECT_EQ(edited.say, "Call Sam at 6pm");
    EXPECT_DOUBLE_EQ(edited.nextAt, localEpoch(2026, 11, 6, 18, 0));

    // Seed an outbox entry and confirm pause drops it.
    {
        std::ofstream out(outboxPath);
        out << json{{"deliveries", json::array({{{"id", "d1"}, {"automation_id", created.id}, {"name", "Call Sam"}}})}}
                   .dump(2);
    }
    const Automation paused = store.setPaused(created.id, true);
    EXPECT_TRUE(paused.paused);
    {
        std::ifstream ob(outboxPath);
        const json obJson = json::parse(ob);
        EXPECT_TRUE(obJson["deliveries"].empty());
    }

    const Automation resumed = store.setPaused("Call Sam", false);
    EXPECT_FALSE(resumed.paused);

    // Remove by id.
    const Automation removed = store.remove(created.id);
    EXPECT_EQ(removed.id, created.id);
    EXPECT_TRUE(store.list().empty());
}

TEST(AutomationStoreTest, TheNextRunFallsOnOneOfItsDays) {
    TempDir dir;
    AutomationStore store((dir.path / "automations.json").u8string());
    const double friday = localEpoch(2026, 11, 6, 14, 0);
    AutomationStore::CreateRequest req;
    req.name = "Morning brief";
    req.prompt = "Sum up the news";
    req.every = "1d";
    req.at = "8am";
    req.days = "mon-fri";
    EXPECT_DOUBLE_EQ(store.create(req, friday).nextAt, localEpoch(2026, 11, 9, 8, 0)) << "Monday, not Saturday";

    AutomationStore::EditRequest edit;
    edit.ref = "Morning brief";
    edit.days = "wed";
    EXPECT_DOUBLE_EQ(store.edit(edit, friday).nextAt, localEpoch(2026, 11, 11, 8, 0));

    const std::string weekdays = AutomationStore::parseDays("mon-fri");
    const double lateFriday = localEpoch(2026, 11, 6, 23, 30);
    EXPECT_DOUBLE_EQ(AutomationStore::onAllowedDay(lateFriday + 3600, 3600, weekdays), localEpoch(2026, 11, 9, 0, 30));
    // Weekly from a Saturday never reaches a weekday by its own step.
    EXPECT_DOUBLE_EQ(AutomationStore::onAllowedDay(localEpoch(2026, 11, 7, 8, 0), 7 * 86400, weekdays),
                     localEpoch(2026, 11, 9, 8, 0));
    EXPECT_DOUBLE_EQ(AutomationStore::onAllowedDay(lateFriday, 3600, ""), lateFriday);
}

TEST(AutomationStoreTest, ApprovalLineNamesTheAutomationNotItsId) {
    TempDir dir;
    AutomationStore store((dir.path / "automations" / "automations.json").u8string());
    AutomationStore::CreateRequest req;
    req.name = "Morning documents listing";
    req.every = "1d";
    req.prompt = "List my documents";
    const Automation created = store.create(req, localEpoch(2026, 11, 6, 14, 0));

    for (const char* tool : {"pause_automation", "resume_automation", "remove_automation", "edit_automation"}) {
        const std::string line = store.confirmSummaryNamed(tool, json{{"ref", created.id}});
        EXPECT_NE(line.find("\"Morning documents listing\""), std::string::npos) << line;
        EXPECT_EQ(line.find(created.id), std::string::npos) << line;
    }
    // A name the model already used, or an id nothing has, is shown as given.
    EXPECT_EQ(store.confirmSummaryNamed("pause_automation", json{{"ref", "Morning documents listing"}}),
              "Pause automation \"Morning documents listing\"");
    EXPECT_EQ(store.confirmSummaryNamed("pause_automation", json{{"ref", "deadbeef"}}), "Pause automation \"deadbeef\"");
}

TEST(AutomationStoreTest, InvalidInputsAndCorruptFileFailLoudly) {
    TempDir dir;
    const fs::path storePath = dir.path / "automations" / "automations.json";
    AutomationStore store(storePath.u8string());
    const double now = localEpoch(2026, 11, 6, 14, 0);

    AutomationStore::CreateRequest bad;
    EXPECT_THROW(store.create(bad, now), std::invalid_argument);

    bad.name = "No schedule";
    bad.say = "hi";
    EXPECT_THROW(store.create(bad, now), std::invalid_argument);

    bad.every = "1d";
    EXPECT_THROW(store.create(bad, now), std::invalid_argument);  // say not allowed on repeating

    bad.say.clear();
    EXPECT_THROW(store.create(bad, now), std::invalid_argument);  // empty prompt on repeating

    // Direct callers do not go through the tool's pre-approval checks.
    bad.every.clear();
    bad.at = "10m";
    bad.say = "Stretch";
    bad.quiet = "22:00-07:00";
    EXPECT_THROW(store.create(bad, now), std::invalid_argument);
    bad.quiet.clear();
    bad.days = "mon-fri";
    EXPECT_THROW(store.create(bad, now), std::invalid_argument);
    bad.days.clear();
    AutomationStore::EditRequest edit;
    edit.ref = store.create(bad, now).id;
    edit.quiet = "22:00-07:00";
    EXPECT_THROW(store.edit(edit, now), std::invalid_argument);
    edit.quiet.reset();
    edit.days = "mon-fri";
    EXPECT_THROW(store.edit(edit, now), std::invalid_argument);

    // Corrupt file on disk must fail loudly and NOT be silently wiped.
    fs::create_directories(storePath.parent_path());
    {
        std::ofstream out(storePath);
        out << "{not valid json";
    }
    EXPECT_THROW(store.list(), std::runtime_error);
}

TEST(AutomationStoreTest, GaiaAgentRegistersAndRunsAutomationTools) {
    TempDir dir;
    bench::MockLlmServer mock;
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "Gemma-4-E4B-it-GGUF";
    cfg.silentMode = true;
    cfg.streaming = false;

    GaiaAgent::Options opts;
    opts.skills = false;
    opts.webTools = false;
    opts.workspaceRoots = {dir.path.u8string()};
    opts.memoryPath = ":memory:";
    opts.automationsPath = (dir.path / "automations" / "automations.json").u8string();

    fs::create_directories(dir.path / "chat");
    std::ofstream(dir.path / "chat" / "gaia_chat.db") << "";

    GaiaAgent agent(cfg, opts);
    ASSERT_TRUE(agent.tools().hasTool("list_automations"));
    ASSERT_TRUE(agent.tools().hasTool("create_automation"));
    ASSERT_TRUE(agent.tools().hasTool("edit_automation"));
    ASSERT_TRUE(agent.tools().hasTool("pause_automation"));
    ASSERT_TRUE(agent.tools().hasTool("resume_automation"));
    ASSERT_TRUE(agent.tools().hasTool("remove_automation"));

    EXPECT_EQ(agent.tools().findTool("list_automations")->policy, ToolPolicy::ALLOW);
    for (const char* mut :
         {"create_automation", "edit_automation", "pause_automation", "resume_automation", "remove_automation"}) {
        const ToolInfo* info = agent.tools().findTool(mut);
        ASSERT_NE(info, nullptr);
        EXPECT_EQ(info->policy, ToolPolicy::CONFIRM) << mut;
        EXPECT_FALSE(info->grantScope) << mut << " must not offer always-allow";
        EXPECT_FALSE(info->allowAlways) << mut << " must disallow standing grants";
    }

    // Without approval callback, create_automation is denied fail-closed.
    json denied = agent.toolRegistry().executeTool(
        "create_automation", json{{"name", "Call Sam"}, {"at", "10m"}, {"say", "Call Sam"}});
    EXPECT_NE(denied.value("status", ""), "success");

    // Even if AllowedToolsStore contains create_automation or a callback returns ALWAYS_ALLOW,
    // the registry must never skip confirmation or persist a standing grant.
    auto store = std::make_shared<AllowedToolsStore>("");
    store->addAlwaysAllowed("create_automation");
    agent.toolRegistry().setAllowedToolsStore(store);
    int confirmCalls = 0;
    agent.toolRegistry().setConfirmCallback([&](const std::string&, const json&) {
        ++confirmCalls;
        return ToolConfirmResult::ALWAYS_ALLOW;
    });
    json created = agent.toolRegistry().executeTool(
        "create_automation", json{{"name", "Call Sam"}, {"at", "10m"}, {"say", "Call Sam"}});
    ASSERT_EQ(created.value("status", ""), "success") << created.dump();
    EXPECT_EQ(confirmCalls, 1);
    // The reply names where the user will find it in the app.
    EXPECT_NE(created.value("message", "").find("under Scheduled in the Agent UI"), std::string::npos)
        << created.dump();

    // Second call must ask again even after ALWAYS_ALLOW was returned above.
    json second = agent.toolRegistry().executeTool(
        "create_automation", json{{"name", "Call Pat"}, {"at", "20m"}, {"say", "Call Pat"}});
    ASSERT_EQ(second.value("status", ""), "success") << second.dump();
    EXPECT_EQ(confirmCalls, 2);

    json listed = agent.toolRegistry().executeTool("list_automations", json::object());
    ASSERT_EQ(listed.value("status", ""), "success");
    EXPECT_EQ(listed.value("count", 0), 2);

    // A ref that names no automation (kw-16 sent "none" to fix a CSV) fails before anyone is asked.
    for (const char* mut : {"edit_automation", "pause_automation", "resume_automation"}) {
        json unknown = agent.toolRegistry().executeTool(mut, json{{"ref", "none"}});
        EXPECT_EQ(unknown.value("status", ""), "error") << mut;
        EXPECT_NE(unknown.value("error", "").find("No automation is called or numbered 'none'"), std::string::npos)
            << unknown.dump();
        EXPECT_NE(unknown.value("error", "").find("'Call Sam'"), std::string::npos) << unknown.dump();
    }
    EXPECT_EQ(confirmCalls, 2) << "no card for an automation that does not exist";
    json paused = agent.toolRegistry().executeTool("pause_automation", json{{"ref", "Call Sam"}});
    EXPECT_EQ(paused.value("status", ""), "success") << paused.dump();
    EXPECT_EQ(confirmCalls, 3);

    // A reminder that already ran is out of the list, but its waiting message is still removed by name or id.
    std::ofstream(dir.path / "automations" / "outbox.json")
        << json{{"deliveries", json::array({{{"id", "d1"}, {"automation_id", "a9"}, {"name", "Fed the cat"}},
                                            {{"id", "d2"}, {"automation_id", "a8"}, {"name", "Old note"}}})}}
               .dump();
    json byName = agent.toolRegistry().executeTool("remove_automation", json{{"ref", "Fed the cat"}});
    EXPECT_EQ(byName.value("status", ""), "success") << byName.dump();
    json byId = agent.toolRegistry().executeTool("remove_automation", json{{"ref", "waiting:d2"}});
    EXPECT_EQ(byId.value("status", ""), "success") << byId.dump();
    json gone = agent.toolRegistry().executeTool("remove_automation", json{{"ref", "none"}});
    EXPECT_EQ(gone.value("status", ""), "error") << gone.dump();
    EXPECT_NE(gone.value("error", "").find("No automation is called or numbered 'none'"), std::string::npos)
        << gone.dump();
    EXPECT_EQ(confirmCalls, 6) << "each remove is asked about, since the list alone can't rule a ref out";
    json misspelled = agent.toolRegistry().executeTool("edit_automation", json{{"ref", "Call Sam"}, {"colour", "x"}});
    EXPECT_EQ(misspelled.value("status", ""), "error") << "the schema is still checked: " << misspelled.dump();

    // A terminal can't show it, so the card says where it will: the desktop app, unless a chat bridge is connected too.
    EXPECT_EQ(agent.automationDeliveryWarning("create_automation"), kDesktopAppOnlyNote);
    EXPECT_NE(created.value("message", "").find("It arrives in the GAIA desktop app."), std::string::npos)
        << created.dump();
    EXPECT_EQ(agent.automationDeliveryWarning("list_automations"), "");
    fs::create_directories(dir.path / "discord");
    std::ofstream(dir.path / "discord" / "bridge.json") << R"({"owner_id": "1234"})";
    EXPECT_EQ(agent.automationDeliveryWarning("create_automation"), "");
    fs::remove_all(dir.path / "discord");
    fs::create_directories(dir.path / "slack");
    std::ofstream(dir.path / "slack" / "bridge.json") << R"({"member_id": "U024BE7LH"})";
    EXPECT_EQ(agent.automationDeliveryWarning("create_automation"), "");
}

// The calls a small model really sent for "Remind me to water the garden at 6".
TEST(AutomationStoreTest, AReminderIsSavedAsAskedOrRefusedWithTheOneThingToChange) {
    TempDir dir;
    AutomationStore store((dir.path / "automations" / "automations.json").u8string());
    ToolRegistry reg;
    store.registerTools(reg);
    int cards = 0;
    reg.setConfirmCallback([&](const std::string&, const json&) { ++cards; return ToolConfirmResult::ALLOW_ONCE; });
    const json base = {{"at", "06:00"}, {"name", "water the garden"}};
    const auto create = [&](json more) {
        more.update(base);
        return reg.executeTool("create_automation", more);
    };
    for (const json& more : {json{{"text", "Water the garden"}}, json{{"text", "Water the garden"}, {"say", true}},
                             json{{"text", "Water the garden"}, {"say", "speak"}}}) {
        const json r = create(more);
        EXPECT_EQ(r.value("status", ""), "error") << r;
        EXPECT_NE(r.value("error", "").find("there is no 'text'. The message the user will read goes in 'say'"),
                  std::string::npos) << r;
    }
    EXPECT_EQ(cards, 0) << "nobody is asked about a call that can't be right";
    const json silent = create(json::object());
    EXPECT_NE(silent.value("error", "").find("put what the user will read in 'say'"), std::string::npos) << silent;
    const json noTime = reg.executeTool("create_automation", json{{"name", "Stretch"}, {"say", "Stand up"}});
    EXPECT_NE(noTime.value("error", "").find("Say when"), std::string::npos) << noTime;
    const json tooOften = create({{"every", "2m"}, {"prompt", "Stand up"}});
    EXPECT_NE(tooOften.value("error", "").find("5 minutes"), std::string::npos) << tooOften;
    const json oneOff = create({{"prompt", "Stretch"}, {"days", "mon-fri"}});
    EXPECT_NE(oneOff.value("error", "").find("add every='1d'"), std::string::npos) << oneOff;
    const json quiet = create({{"say", "Stretch"}, {"quiet", "22:00-07:00"}});
    EXPECT_NE(quiet.value("error", "").find("'quiet'"), std::string::npos) << quiet;
    EXPECT_NE(quiet.value("error", "").find("'every'"), std::string::npos) << quiet;
    EXPECT_EQ(cards, 0) << "do not ask to create a reminder that cannot keep these settings";
    EXPECT_TRUE(store.list().empty());

    const json saved = create({{"say", "Water the garden"}});
    ASSERT_EQ(saved.value("status", ""), "success") << saved;
    EXPECT_EQ(cards, 1);
    EXPECT_NE(saved.value("message", "").find("It will say: \"Water the garden\"."), std::string::npos) << saved;
    EXPECT_NE(saved.value("message", "").find("06:00"), std::string::npos) << saved;

    const auto before = store.list().at(0);
    const int beforeCards = cards;
    const auto edit = [&](json changes) {
        changes["ref"] = before.id;
        changes["at"] = "90m";
        return reg.executeTool("edit_automation", changes);
    };
    const json wrong = edit({{"text", "Water the roses"}});
    EXPECT_NE(wrong.value("error", "").find("there is no 'text'. The message the user will read goes in 'say'"),
              std::string::npos) << wrong;
    const json extra = edit({{"say", "Water the roses"}, {"colour", "red"}});
    EXPECT_NE(extra.value("error", "").find("there is no 'colour'"), std::string::npos) << extra;
    for (const char* tool : {"pause_automation", "resume_automation"}) {
        const json bad = reg.executeTool(tool, json{{"ref", before.id}, {"until", "tomorrow"}});
        EXPECT_NE(bad.value("error", "").find("there is no 'until'. Pass only 'ref'."), std::string::npos) << bad;
    }
    EXPECT_EQ(cards, beforeCards) << "an unknown field must fail before approval";

    const json repeatOnly = {{"quiet", "22:00-07:00"}, {"days", "mon-fri"}};
    for (const auto& [field, value] : repeatOnly.items()) {
        const json bad = edit({{field, value}});
        EXPECT_NE(bad.value("error", "").find(field), std::string::npos) << bad;
        EXPECT_NE(bad.value("error", "").find("'every'"), std::string::npos) << bad;
        EXPECT_EQ(cards, beforeCards) << "do not ask to apply " << field << " to a one-time reminder";
    }
    const auto unchanged = store.list().at(0);
    EXPECT_EQ(unchanged.say, before.say);
    EXPECT_DOUBLE_EQ(unchanged.nextAt, before.nextAt);
    const json changed = edit({{"say", "Water the roses"}});
    ASSERT_EQ(changed.value("status", ""), "success") << changed;
    EXPECT_EQ(cards, beforeCards + 1);
    EXPECT_EQ(store.list().at(0).say, "Water the roses");
}

TEST(AutomationStoreTest, NamedDayCanMeanOneDateInsteadOfAWeeklyRepeat) {
    TempDir dir;
    AutomationStore store((dir.path / "automations" / "automations.json").u8string());
    ToolRegistry reg;
    store.registerTools(reg);
    int cards = 0;
    reg.setConfirmCallback([&](const std::string&, const json&) { ++cards; return ToolConfirmResult::ALLOW_ONCE; });

    const json friday = {{"name", "Timesheet"}, {"at", "5pm"}, {"days", "fri"}, {"say", "Send your timesheet."}};
    const auto invalid = reg.executeTool("create_automation", friday);
    ASSERT_EQ(invalid.value("status", ""), "error") << invalid;
    const auto advice = invalid.value("error", "");
    EXPECT_NE(advice.find("one-time reminder"), std::string::npos) << invalid;
    EXPECT_NE(advice.find("omit 'days' and 'every'"), std::string::npos) << invalid;
    EXPECT_NE(advice.find("'at' (YYYY-MM-DDTHH:MM)"), std::string::npos) << invalid;
    EXPECT_NE(advice.find("message in 'say'"), std::string::npos) << invalid;
    EXPECT_NE(advice.find("For a repeat"), std::string::npos) << invalid;
    EXPECT_NE(advice.find("the user must ask for repetition"), std::string::npos) << invalid;
    EXPECT_NE(advice.find("A day and time alone mean one date"), std::string::npos) << invalid;
    EXPECT_EQ(cards, 0);
    EXPECT_TRUE(store.list().empty());

    // At 2pm on Thursday, a clock time alone would fire a day early.
    AutomationStore::CreateRequest once;
    once.name = "Timesheet";
    once.at = "2026-11-13T17:00";
    once.say = "Send your timesheet.";
    const auto saved = store.create(once, localEpoch(2026, 11, 12, 14, 0));
    EXPECT_EQ(saved.kind, "reminder");
    EXPECT_EQ(saved.say, once.say);
    EXPECT_EQ(saved.everySeconds, 0);
    EXPECT_TRUE(saved.days.empty());
    EXPECT_DOUBLE_EQ(saved.nextAt, localEpoch(2026, 11, 13, 17, 0));
    EXPECT_EQ(store.list().size(), 1u);

    // An explicit weekly request for the same time must still repeat.
    auto weekly = once;
    weekly.name = "Friday timesheets";
    weekly.days = "fri";
    weekly.at = "5pm";
    weekly.every = "1d";
    weekly.say.clear();
    weekly.prompt = "Reply only: Send your timesheet.";
    const auto repeating = store.create(weekly, localEpoch(2026, 11, 12, 14, 0));
    EXPECT_TRUE(repeating.repeats());
    EXPECT_EQ(repeating.everySeconds, 86400);
    EXPECT_DOUBLE_EQ(repeating.nextAt, saved.nextAt);
    EXPECT_EQ(AutomationStore::onAllowedDay(saved.nextAt + 86400, 86400, repeating.days),
              localEpoch(2026, 11, 20, 17, 0));
}

TEST(AutomationStoreTest, AdviceUsesTheNextLocalOccurrenceWithoutSavingARequest) {
    TempDir dir;
    AutomationStore store((dir.path / "automations" / "automations.json").u8string());
    const auto advice = [&](const std::string& days, const std::string& at, double now) -> std::string {
        AutomationStore::CreateRequest req;
        req.name = "Timesheet";
        req.days = days;
        req.at = at;
        req.say = "Send your timesheet.";
        try {
            store.create(req, now);
            ADD_FAILURE() << "A day without an interval needs clarification.";
            return {};
        } catch (const std::invalid_argument& error) {
            return error.what();
        }
    };

    const double wed = localEpoch(2026, 12, 30, 23, 30);
    const double fri = localEpoch(2027, 1, 1, 17, 0);
    for (const auto& hint : {advice("fri", "5pm", wed), advice("Friday", "17:00", wed),
                             advice("FRI", "at 5 pm", fri - 60)}) {
        EXPECT_NE(hint.find("at='2027-01-01T17:00'"), std::string::npos) << hint;
        EXPECT_NE(hint.find("keep 'name'"), std::string::npos) << hint;
        EXPECT_NE(hint.find("For a repeat"), std::string::npos) << hint;
        EXPECT_LT(hint.find("For a repeat"), hint.find("one-time reminder")) << hint;
        EXPECT_NE(hint.find("Do not add a repeat"), std::string::npos) << hint;
    }
    for (const double now : {fri, fri + 1, fri + 3600}) {
        const auto hint = advice("fri", "5pm", now);
        EXPECT_NE(hint.find("at='2027-01-08T17:00'"), std::string::npos) << hint;
    }
    EXPECT_NE(advice("Sun", "12am", wed).find("at='2027-01-03T00:00'"), std::string::npos);
    EXPECT_NE(advice("thursday", "12:30pm", wed).find("at='2026-12-31T12:30'"), std::string::npos);
    EXPECT_NE(advice("thu", "09:15", localEpoch(2024, 2, 28, 22, 0)).find("at='2024-02-29T09:15'"),
              std::string::npos);

    for (const auto& hint : {advice("mon-fri", "5pm", wed), advice("mon,wed", "5pm", wed),
                             advice("friend", "5pm", wed), advice("fri", "tomorrow 5pm", wed),
                             advice("fri", "2027-01-08T17:00", wed), advice("fri", "10m", wed),
                             advice("fri", "", wed), advice("fri", "25:00", wed)}) {
        EXPECT_FALSE(hint.empty());
        EXPECT_EQ(hint.find("use at='"), std::string::npos) << hint;
    }
    EXPECT_TRUE(store.list().empty());
}

TEST(AutomationStoreTest, AdviceAsksBeforeGuessingInAMissingOrRepeatedHour) {
    // Refresh after the guard restores the previous process timezone.
    struct RefreshZone {
        static void reset() {
#ifdef _WIN32
            _tzset();
#else
            tzset();
#endif
        }
        ~RefreshZone() { reset(); }
    } refreshOnExit;
    testsupport::EnvGuard zone("TZ");
#ifdef _WIN32
    zone.set("EST5EDT");
#else
    zone.set("EST5EDT,M3.2.0/2,M11.1.0/2");
#endif
    RefreshZone::reset();

    TempDir dir;
    AutomationStore store((dir.path / "automations" / "automations.json").u8string());
    const auto check = [&](double now, const std::string& at) {
        AutomationStore::CreateRequest req;
        req.name = "Clock change";
        req.days = "sun";
        req.at = at;
        req.say = "Check your clock.";
        try {
            store.create(req, now);
            ADD_FAILURE() << "No schedule should have been created";
        } catch (const std::invalid_argument& error) {
            const std::string hint = error.what();
            EXPECT_NE(hint.find("Check the local time with the user"), std::string::npos) << hint;
            EXPECT_EQ(hint.find("use at='"), std::string::npos) << hint;
        }
    };
    // At the first 1:50, the second 1:20 is still thirty minutes away.
    const double midnight = localEpoch(2026, 11, 1, 0, 0);
    ASSERT_DOUBLE_EQ(localEpoch(2026, 11, 1, 2, 0) - midnight, 3 * 3600);
    check(midnight + 110 * 60, "1:20am");
    check(localEpoch(2026, 3, 7, 12, 0), "2:15am");
    EXPECT_TRUE(store.list().empty());
}

TEST(AutomationStoreTest, WeekdayReminderGuidanceMatchesAnApprovedRepeat) {
    TempDir dir;
    AutomationStore store((dir.path / "automations" / "automations.json").u8string());
    store.setChatSession("weekdays");
    ToolRegistry reg;
    store.registerTools(reg);
    for (bool brief : {false, true}) {
        bool found = false;
        for (const auto& schema : reg.buildOpenAiToolSchemas(brief)) {
            const auto& tool = schema.at("function");
            if (tool.at("name") != "create_automation") continue;
            found = true;
            const auto& fields = tool.at("parameters").at("properties");
            const auto days = fields.at("days").at("description").get<std::string>();
            const auto every = fields.at("every").at("description").get<std::string>();
            EXPECT_NE(every.find("2h"), std::string::npos) << every;
            EXPECT_NE(every.find("once a day"), std::string::npos) << every;
            EXPECT_NE(days.find("Once each weekday"), std::string::npos) << days;
            EXPECT_NE(days.find(R"("every":"1d")"), std::string::npos) << days;
            EXPECT_NE(days.find(R"("days":"mon-fri")"), std::string::npos) << days;
            EXPECT_NE(days.find("prompt"), std::string::npos) << days;
            const auto say = fields.at("say").at("description").get<std::string>();
            EXPECT_NE(say.find("prompt"), std::string::npos) << say;
        }
        EXPECT_TRUE(found);
    }

    int cards = 0;
    reg.setConfirmCallback([&](const std::string&, const json&) { ++cards; return ToolConfirmResult::ALLOW_ONCE; });
    json request = {{"name", "Timesheet"}, {"at", "5pm"}, {"days", "mon-fri"}, {"say", "Send your timesheet."}};
    const auto missingInterval = reg.executeTool("create_automation", request);
    EXPECT_EQ(missingInterval.value("status", ""), "error");
    const auto advice = missingInterval.value("error", "");
    EXPECT_NE(advice.find("add every='1d'"), std::string::npos) << missingInterval;
    EXPECT_NE(advice.find("Leave out 'say'"), std::string::npos) << missingInterval;
    EXPECT_NE(advice.find("'prompt'"), std::string::npos) << missingInterval;

    request["every"] = "1d";
    const auto repeatWithSay = reg.executeTool("create_automation", request);
    EXPECT_EQ(repeatWithSay.value("status", ""), "error");
    const auto fix = repeatWithSay.value("error", "");
    EXPECT_NE(fix.find("keep 'every'"), std::string::npos) << repeatWithSay;
    EXPECT_NE(fix.find("Reply only: "), std::string::npos) << repeatWithSay;
    EXPECT_EQ(fix.find("without 'every'"), std::string::npos) << repeatWithSay;

    // Missing time or text must not trigger approval for a different schedule.
    const json noMessage = {{"name", "Walk"}, {"days", "mon-fri"}};
    const auto incomplete = reg.executeTool("create_automation", noMessage);
    EXPECT_NE(incomplete.value("error", "").find("add every='1d'"), std::string::npos) << incomplete;
    const json noPrompt = {{"name", "Walk"}, {"every", "2h"}, {"days", "mon-fri"}};
    const auto missingPrompt = reg.executeTool("create_automation", noPrompt);
    EXPECT_NE(missingPrompt.value("error", "").find("'prompt'"), std::string::npos) << missingPrompt;
    EXPECT_EQ(missingPrompt.value("error", "").find("1d"), std::string::npos) << missingPrompt;
    EXPECT_EQ(cards, 0);
    EXPECT_TRUE(store.list().empty());

    request.erase("say");
    request["prompt"] = "Remind me to send my timesheet.";
    const auto result = reg.executeTool("create_automation", request);
    ASSERT_EQ(result.value("status", ""), "success") << result;
    EXPECT_EQ(cards, 1);
    const auto saved = store.list();
    ASSERT_EQ(saved.size(), 1u);
    EXPECT_EQ(saved.front().everySeconds, 86400);
    EXPECT_EQ(saved.front().days, AutomationStore::parseDays("mon-fri"));
    EXPECT_EQ(saved.front().prompt, "Remind me to send my timesheet.");
    EXPECT_TRUE(saved.front().say.empty());

    // Selecting weekdays must not turn a shorter interval into a daily repeat.
    const json shorter = {{"name", "Inbox"}, {"every", "2h"}, {"days", "mon-fri"},
                          {"prompt", "Summarize new messages."}};
    const auto second = reg.executeTool("create_automation", shorter);
    ASSERT_EQ(second.value("status", ""), "success") << second;
    EXPECT_EQ(cards, 2);
    const auto repeats = store.list();
    ASSERT_EQ(repeats.size(), 2u);
    int inboxCount = 0;
    for (const auto& repeat : repeats) {
        if (repeat.name == "Inbox") ++inboxCount;
        EXPECT_EQ(repeat.days, AutomationStore::parseDays("mon-fri"));
        EXPECT_EQ(repeat.everySeconds, repeat.name == "Inbox" ? 7200 : 86400);
    }
    EXPECT_EQ(inboxCount, 1);
}

TEST(AutomationStoreTest, ARepeatCanSetAndClearQuietHoursAndDaysWithApproval) {
    TempDir dir;
    AutomationStore store((dir.path / "automations" / "automations.json").u8string());
    ToolRegistry reg;
    store.registerTools(reg);
    int cards = 0;
    reg.setConfirmCallback([&](const std::string&, const json&) { ++cards; return ToolConfirmResult::ALLOW_ONCE; });
    const json repeat = reg.executeTool("create_automation", json{{"name", "Forecast"}, {"every", "1d"},
                                                                  {"prompt", "Weather?"}, {"quiet", "22:00-07:00"},
                                                                  {"days", "mon-fri"}});
    ASSERT_EQ(repeat.value("status", ""), "success") << repeat;
    EXPECT_EQ(cards, 1);
    EXPECT_EQ(store.list().at(0).quiet, "22:00-07:00");
    EXPECT_EQ(store.list().at(0).days, AutomationStore::parseDays("mon-fri"));
    const json clear = reg.executeTool("edit_automation", json{{"ref", "Forecast"}, {"quiet", ""}, {"days", ""}});
    ASSERT_EQ(clear.value("status", ""), "success") << clear;
    EXPECT_EQ(cards, 2);
    EXPECT_EQ(store.list().at(0).quiet, "");
    EXPECT_EQ(store.list().at(0).days, "");
}

// An app that drives gaiacpp in its own data folder has no GAIA app to show a reminder.
TEST(AutomationStoreTest, AReminderSaysWhenNothingHereCanDeliverIt) {
    TempDir dir;
    AutomationStore store((dir.path / "automations" / "automations.json").u8string());
    ToolRegistry reg;
    store.registerTools(reg);
    reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    const auto create = [&](const std::string& name) {
        return reg.executeTool("create_automation", json{{"name", name}, {"at", "10m"}, {"say", name}});
    };
    const auto says = [](const json& r, const char* text) {
        return r.value("message", "").find(text) != std::string::npos;
    };

    const json nowhere = create("Call Sam");
    EXPECT_EQ(nowhere.value("status", ""), "success") << nowhere.dump();
    EXPECT_TRUE(says(nowhere, "nothing here can deliver it yet")) << nowhere.dump();
    EXPECT_FALSE(says(nowhere, "It arrives")) << nowhere.dump();
    EXPECT_FALSE(says(nowhere, "Scheduled in the Agent UI")) << nowhere.dump();
    EXPECT_EQ(nowhere.value("desktop_app", true), false);

    fs::create_directories(dir.path / "discord");
    std::ofstream(dir.path / "discord" / "bridge.json") << R"({"owner_id": "1234"})";
    const json discord = create("Call Pat");
    EXPECT_TRUE(says(discord, "It arrives in your Discord DM.")) << discord.dump();
    EXPECT_FALSE(says(discord, "desktop app")) << discord.dump();

    std::ofstream(dir.path / "electron-install-state.json") << "{}";
    const json app = create("Call Lee");
    EXPECT_TRUE(says(app, "It arrives in the GAIA desktop app and in your Discord DM.")) << app.dump();
    EXPECT_EQ(app.value("desktop_app", false), true);
    EXPECT_EQ(app.value("slack", true), false);
}

TEST(AutomationStoreTest, AReminderNamesSlackOnceItsBridgeHasConnected) {
    TempDir dir;
    AutomationStore store((dir.path / "automations" / "automations.json").u8string());
    ToolRegistry reg;
    store.registerTools(reg);
    reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    const auto message = [&](const std::string& name) {
        const json r = reg.executeTool("create_automation", json{{"name", name}, {"at", "10m"}, {"say", name}});
        EXPECT_EQ(r.value("slack", false), store.reachesSlack()) << r.dump();
        return r.value("message", "");
    };
    const auto connect = [&](const char* app, const char* config) {
        fs::create_directories(dir.path / app);
        std::ofstream(dir.path / app / "bridge.json") << config;
    };

    connect("slack", R"({"member_id": ""})");
    EXPECT_NE(message("a").find("neither Discord nor Slack is connected"), std::string::npos);

    connect("slack", R"({"member_id": "U024BE7LH", "team_id": "T1", "dm_channel_id": ""})");
    const std::string alone = message("b");
    EXPECT_NE(alone.find("It arrives in your Slack DM."), std::string::npos) << alone;
    EXPECT_NE(alone.find("`gaia daemon start`"), std::string::npos) << "the bridge alone runs nothing: " << alone;

    connect("discord", R"({"owner_id": "1234"})");
    const std::string both = message("c");
    EXPECT_NE(both.find("It arrives in your Discord DM and in your Slack DM."), std::string::npos) << both;
    EXPECT_EQ(both.find("gaia daemon start"), std::string::npos) << both;

    std::ofstream(dir.path / "electron-install-state.json") << "{}";
    const std::string all = message("d");
    EXPECT_NE(all.find("It arrives in the GAIA desktop app, in your Discord DM and in your Slack DM. If the app is closed"),
              std::string::npos) << all;
}

// ---- The trigger check's own runner, on each OS ----

namespace {

// PATH for one test, put back after it.
struct ScopedPath {
#ifdef _WIN32
    std::wstring prev;
    explicit ScopedPath(const fs::path& only) {
        if (const wchar_t* v = _wgetenv(L"PATH")) prev = v;
        _wputenv_s(L"PATH", only.wstring().c_str());
    }
    ~ScopedPath() { _wputenv_s(L"PATH", prev.c_str()); }
#else
    std::string prev;
    explicit ScopedPath(const fs::path& only) {
        if (const char* v = std::getenv("PATH")) prev = v;
        setenv("PATH", only.string().c_str(), 1);  // the fake scripts use shell builtins only
    }
    ~ScopedPath() { setenv("PATH", prev.c_str(), 1); }
#endif
};

#ifndef _WIN32
// An executable `gh` shell script in `dir`.
void writeFakeGh(const fs::path& dir, const std::string& body) {
    const fs::path gh = dir / "gh";
    std::ofstream(gh, std::ios::binary) << "#!/bin/sh\n" << body;
    fs::permissions(gh, fs::perms::owner_all | fs::perms::group_read | fs::perms::group_exec,
                    fs::perm_options::replace);
}
#endif

}  // namespace

TEST(AutomationCheckRunTest, ACheckWhoseProgramIsNotOnPathFailsAndNamesIt) {
    TempDir empty;
    ScopedPath path(empty.path);
    const auto r = AutomationStore::runCheck("gh pr view 12 --repo amd/gaia");
    EXPECT_FALSE(r.ok);
    EXPECT_NE(r.output.find("`gh` is not installed on this PC as a program."), std::string::npos) << r.output;
}

#ifdef GAIACPP_BIN
// A real program in gh's place: its exit code and its error come back, on every OS. gaiacpp
// refuses the word `pr` and exits 2.
TEST(AutomationCheckRunTest, ARealProgramsExitCodeAndErrorComeBack) {
    TempDir dir;
    const fs::path bin = fs::u8path(GAIACPP_BIN);
#ifdef _WIN32
    fs::copy_file(bin, dir.path / "gh.exe");
    // The DLLs the build placed beside it.
    for (const auto& entry : fs::directory_iterator(bin.parent_path())) {
        if (entry.path().extension() == ".dll") fs::copy_file(entry.path(), dir.path / entry.path().filename());
    }
#else
    fs::copy_file(bin, dir.path / "gh");
    fs::permissions(dir.path / "gh", fs::perms::owner_all, fs::perm_options::replace);
#endif
    ScopedPath path(dir.path);
    const auto r = AutomationStore::runCheck("gh pr view 12 --repo amd/gaia");
    EXPECT_FALSE(r.ok) << r.output;
    EXPECT_NE(r.output.find("`gh pr view 12 --repo amd/gaia` exited with 2"), std::string::npos) << r.output;
    EXPECT_NE(r.output.find("unknown argument 'pr'"), std::string::npos) << "its stderr is the reason: " << r.output;
}
#endif

#ifdef _WIN32
// Only a program runs: a gh.cmd or gh.bat would go through cmd.exe's own parsing.
TEST(AutomationCheckRunTest, ABatchFileNamedGhIsNeverRun) {
    TempDir dir;
    const fs::path marker = dir.path / "ran.txt";
    for (const char* name : {"gh.cmd", "gh.bat"}) {
        std::ofstream(dir.path / name, std::ios::binary)
            << "@echo off\r\necho ran> \"" << marker.string() << "\"\r\necho [{\"number\":1}]\r\n";
    }
    ScopedPath path(dir.path);
    const auto r = AutomationStore::runCheck("gh pr list --repo amd/gaia");
    EXPECT_FALSE(r.ok) << r.output;
    EXPECT_NE(r.output.find("is not installed on this PC as a program"), std::string::npos) << r.output;
    EXPECT_FALSE(fs::exists(marker)) << "the batch file ran";
}
#else
// The check's words reach gh as written, one argument each, with no shell in between.
TEST(AutomationCheckRunTest, TheCheckGetsItsArgumentsAsWritten) {
    TempDir dir;
    writeFakeGh(dir.path, "for a in \"$@\"; do printf '[%s]\n' \"$a\"; done\n");
    ScopedPath path(dir.path);
    const auto r =
        AutomationStore::runCheck(R"(gh issue list --repo amd/gaia --search "is:open label:bug" --json number)");
    ASSERT_TRUE(r.ok) << r.output;
    EXPECT_EQ(r.output, "[issue]\n[list]\n[--repo]\n[amd/gaia]\n[--search]\n[is:open label:bug]\n[--json]\n[number]");
}

TEST(AutomationCheckRunTest, AFailingCheckWithNoOutputSaysHowItFailed) {
    TempDir dir;
    writeFakeGh(dir.path, "echo 'HTTP 404: Not Found' >&2\nexit 4\n");
    ScopedPath path(dir.path);
    const auto r = AutomationStore::runCheck("gh pr view 12 --repo amd/nope");
    EXPECT_FALSE(r.ok) << r.output;
    EXPECT_NE(r.output.find("exited with 4"), std::string::npos) << r.output;
    EXPECT_NE(r.output.find("HTTP 404: Not Found"), std::string::npos) << r.output;
}

TEST(AutomationCheckRunTest, ALongCheckOutputIsClipped) {
    TempDir dir;
    // 100 x 50 = 5,000 characters, from shell builtins only.
    writeFakeGh(dir.path,
                "i=0\nwhile [ \"$i\" -lt 100 ]; do printf 'xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx'; "
                "i=$((i+1)); done\n");
    ScopedPath path(dir.path);
    const auto r = AutomationStore::runCheck("gh run list --repo amd/gaia");
    ASSERT_TRUE(r.ok) << r.output.substr(0, 200);
    EXPECT_EQ(r.output.substr(0, AutomationStore::kMaxCheckOutputChars),
              std::string(AutomationStore::kMaxCheckOutputChars, 'x'));
    EXPECT_NE(r.output.find("(1000 more chars)"), std::string::npos)
        << r.output.substr(r.output.size() > 3990 ? 3990 : 0);
    EXPECT_LT(r.output.size(), AutomationStore::kMaxCheckOutputChars + 40);
}

TEST(AutomationCheckRunTest, OutputPastTheCaptureLimitIsCountedAsAtLeast) {
    TempDir dir;
    // 1,400 x 50 = 70,000 characters; a check keeps the first 65,536.
    writeFakeGh(dir.path,
                "i=0\nwhile [ \"$i\" -lt 1400 ]; do printf 'xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx'; "
                "i=$((i+1)); done\n");
    ScopedPath path(dir.path);
    const auto r = AutomationStore::runCheck("gh run list --repo amd/gaia");
    ASSERT_TRUE(r.ok) << r.output.substr(0, 200);
    EXPECT_NE(r.output.find("(at least 61536 more chars)"), std::string::npos)
        << r.output.substr(r.output.size() > 3990 ? 3990 : 0);
}
#endif

namespace {

std::string readText(const fs::path& p) {
    std::ifstream in(p, std::ios::binary);
    return std::string(std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>());
}

}  // namespace

TEST(AutomationCheckRunTest, ACheckTimeoutOfZeroIsRefused) {
    EXPECT_THROW(AutomationStore::runCheck("gh pr view 12 --repo amd/gaia", std::chrono::milliseconds(0)),
                 std::invalid_argument);
}

#ifdef CHECK_SLEEPER_BIN
// A check that never finishes is killed at its deadline and reported as a failure, on every OS.
TEST(AutomationCheckRunTest, ACheckThatOutlivesItsDeadlineIsKilledAndFails) {
    TempDir dir;
#ifdef _WIN32
    fs::copy_file(fs::u8path(CHECK_SLEEPER_BIN), dir.path / "gh.exe");
#else
    fs::copy_file(fs::u8path(CHECK_SLEEPER_BIN), dir.path / "gh");
    fs::permissions(dir.path / "gh", fs::perms::owner_all, fs::perm_options::replace);
#endif
    ScopedPath path(dir.path);
    const auto started = std::chrono::steady_clock::now();
    const auto r = AutomationStore::runCheck("gh pr view 12 --repo amd/gaia", std::chrono::milliseconds(1500));
    const auto took = std::chrono::steady_clock::now() - started;
    EXPECT_FALSE(r.ok) << "a check cut off at its deadline is not a pass: " << r.output;
    EXPECT_EQ(r.output, "`gh pr view 12 --repo amd/gaia` did not finish within 1500ms.");
    EXPECT_GE(took, std::chrono::milliseconds(1500)) << "the deadline came early";
    EXPECT_LT(took, std::chrono::seconds(20)) << "the deadline was not kept";

    const fs::path beat = dir.path / "heartbeat.txt";
    ASSERT_TRUE(fs::exists(beat)) << "the check never started, so its deadline went untested";
    const std::string before = readText(beat);
    std::this_thread::sleep_for(std::chrono::milliseconds(500));
    EXPECT_EQ(readText(beat), before) << "the check kept running after its deadline";
}
#endif

#ifndef _WIN32
// The whole process group goes at the deadline, not just the program the check named.
TEST(AutomationCheckRunTest, ACheckPastItsDeadlineTakesItsChildrenWithIt) {
    TempDir dir;
    const fs::path count = dir.path / "child-count.txt";
    writeFakeGh(dir.path, "( i=0; while :; do i=$((i+1)); echo $i > '" + count.string() +
                              "'; done ) &\nwhile :; do :; done\n");
    ScopedPath path(dir.path);
    const auto r = AutomationStore::runCheck("gh pr view 12 --repo amd/gaia", std::chrono::milliseconds(1500));
    EXPECT_FALSE(r.ok) << r.output;
    EXPECT_EQ(r.output, "`gh pr view 12 --repo amd/gaia` did not finish within 1500ms.");
    ASSERT_TRUE(fs::exists(count)) << "the child never started";
    // The child may have been cut off mid-write; give the kill a moment to land first.
    std::this_thread::sleep_for(std::chrono::milliseconds(200));
    const std::string before = readText(count);
    std::this_thread::sleep_for(std::chrono::milliseconds(500));
    EXPECT_EQ(readText(count), before) << "the check's child outlived the deadline";
}
#endif
