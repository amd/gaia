// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <atomic>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <random>
#include <thread>

#include "../agents/gaiacpp/bash_tools.h"
#include "../agents/gaiacpp/gaia_agent.h"
#include "../agents/gaiacpp/wait_condition.h"
#include "support/env.h"
#include "support/mock_llm_server.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

// A shell stand-in: runs `probes` in order (the last repeats) and counts the calls.
ToolInfo fakeShell(std::vector<json> probes, int* calls) {
    ToolInfo t;
    t.name = "bash_execute";
    t.policy = ToolPolicy::CONFIRM;
    t.callback = [probes, calls](const json&) {
        const size_t i = std::min<size_t>(static_cast<size_t>((*calls)++), probes.size() - 1);
        return probes[i];
    };
    return t;
}

json exited(int code) { return {{"stdout", "out"}, {"stderr", ""}, {"exit_code", code}, {"timed_out", false}, {"cwd", "/w"}}; }

struct Workdir {
    fs::path path;
    Workdir() {
        std::mt19937_64 rng(std::random_device{}());
        path = fs::current_path() / ("gaia-wait-test-" + std::to_string(rng()));
        fs::create_directories(path);
    }
    ~Workdir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

GaiaAgent::Options optionsFor(const Workdir& w) {
    GaiaAgent::Options o;
    o.skills = false;
    o.webTools = false;
    o.workspaceRoots = {w.path.u8string()};
    o.memoryPath = ":memory:";
    return o;
}

AgentConfig cfgFor(const bench::MockLlmServer& mock) {
    AgentConfig c;
    c.baseUrl = mock.baseUrl();
    c.modelId = "Gemma-4-E4B-it-GGUF";
    c.silentMode = true;
    c.streaming = false;
    return c;
}

}  // namespace

TEST(SleepToolTest, RejectsOutOfRangeDelaysAndMissingStopChannel) {
    const auto timer = sleepTool([] { return false; });
    EXPECT_EQ(timer.policy, ToolPolicy::ALLOW);
    for (double seconds : {-1.0, 0.0, 300.001}) {
        EXPECT_EQ(timer.callback({{"seconds", seconds}}).at("executed"), false);
    }
    EXPECT_EQ(sleepTool({}).callback({{"seconds", 1}}).at("status"), "error");
}

TEST(SleepToolTest, WaitsForFractionalSecondsAndReportsTheReason) {
    const auto start = std::chrono::steady_clock::now();
    const auto result = sleepTool([] { return false; }).callback({{"seconds", 0.02}, {"reason", "retry"}});
    EXPECT_GE(std::chrono::steady_clock::now() - start, std::chrono::milliseconds(20));
    EXPECT_EQ(result.at("status"), "success");
    EXPECT_EQ(result.at("reason"), "retry");
    EXPECT_FALSE(result.at("finished_at").get<std::string>().empty());
}

TEST(SleepToolTest, StopInterruptsTheLongestDelayWithoutShellAccess) {
    int polls = 0;
    const auto timer = sleepTool([&] { return ++polls >= 2; });
    const auto result = timer.callback({{"seconds", 300}});
    EXPECT_EQ(result.at("status"), "cancelled");
    EXPECT_EQ(result.at("requested_seconds"), 300);
    EXPECT_EQ(polls, 2);
}

TEST(WaitForConditionTest, ReturnsAtOnceWhenTheConditionAlreadyHolds) {
    int calls = 0;
    ToolInfo wait = waitForConditionTool(fakeShell({exited(0)}, &calls), [] { return false; });
    json r = wait.callback(json{{"command", "test -f ready"}});
    EXPECT_EQ(r["status"], "success");
    EXPECT_EQ(r["condition_met"], true);
    EXPECT_EQ(r["polls"], 1);
    EXPECT_EQ(r["stdout"], "out");
    EXPECT_EQ(calls, 1);
}

TEST(WaitForConditionTest, GivingUpAtTheDeadlineIsAnErrorNotAQuietFalse) {
    int calls = 0;
    ToolInfo wait = waitForConditionTool(fakeShell({exited(1)}, &calls), [] { return false; });
    const auto t0 = std::chrono::steady_clock::now();
    json r = wait.callback(json{{"command", "false"}, {"timeout", 1}});
    const double took = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    EXPECT_EQ(r["status"], "error");
    EXPECT_EQ(r["condition_met"], false);
    EXPECT_EQ(r["timed_out"], true);
    EXPECT_EQ(r["last_return_code"], 1);
    EXPECT_GE(took, 0.9);
    EXPECT_LT(took, 4.0);
}

TEST(WaitForConditionTest, StopEndsTheWaitWithinAMomentAndSaysTheConditionWasNeverMet) {
    int calls = 0;
    std::atomic<bool> stop{false};
    ToolInfo wait = waitForConditionTool(fakeShell({exited(1)}, &calls), [&] { return stop.load(); });
    std::thread stopper([&] {
        std::this_thread::sleep_for(std::chrono::milliseconds(400));
        stop = true;
    });
    const auto t0 = std::chrono::steady_clock::now();
    json r = wait.callback(json{{"command", "false"}, {"timeout", 300}});
    stopper.join();
    EXPECT_LT(std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count(), 3.0);
    EXPECT_EQ(r["cancelled"], true);
    EXPECT_EQ(r["condition_met"], false);
    EXPECT_NE(r["error"].get<std::string>().find("was stopped after 1 check(s)"), std::string::npos);
    EXPECT_EQ(r.contains("executed"), false) << "a probe did run";
}

TEST(WaitForConditionTest, AStopBeforeTheFirstProbeRunsNothing) {
    int calls = 0;
    ToolInfo wait = waitForConditionTool(fakeShell({exited(0)}, &calls), [] { return true; });
    json r = wait.callback(json{{"command", "true"}});
    EXPECT_EQ(r["cancelled"], true);
    EXPECT_EQ(r["executed"], false);
    EXPECT_EQ(calls, 0);
}

TEST(WaitForConditionTest, AServerTimeoutKeepsTheNoteAndStopsAfterOneProbe) {
    int calls = 0;
    auto timedOut = exited(-1);
    timedOut["timed_out"] = true;
    timedOut["possible_server"] = true;
    timedOut["note"] = "Check which step was running.";
    ToolInfo wait = waitForConditionTool(fakeShell({timedOut, exited(0)}, &calls), [] { return false; });
    const auto r = wait.callback({{"command", "npm run dev"}, {"timeout", 2}});
    EXPECT_EQ(calls, 1);
    EXPECT_EQ(r.at("polls"), 1);
    EXPECT_EQ(r.at("status"), "error");
    EXPECT_EQ(r.at("condition_met"), false);
    EXPECT_EQ(r.at("timed_out"), true);
    EXPECT_EQ(r.at("note"), timedOut.at("note"));
    EXPECT_EQ(r.at("stdout"), timedOut.at("stdout"));
    EXPECT_NE(r.at("error").get<std::string>().find("Polling stopped"), std::string::npos);
}

TEST(WaitForConditionTest, ACommandThatCannotRunStopsTheWaitInsteadOfSpinning) {
    int calls = 0;
    ToolInfo wait = waitForConditionTool(
        fakeShell({json{{"status", "error"}, {"error", "Refused: outside the folders"}}}, &calls), [] { return false; });
    json r = wait.callback(json{{"command", "cat /etc/passwd"}, {"timeout", 300}});
    EXPECT_EQ(r["condition_met"], false);
    EXPECT_EQ(r["polls"], 1);
    EXPECT_EQ(r["error"], "Refused: outside the folders");
    EXPECT_TRUE(r.contains("hint"));
    EXPECT_EQ(calls, 1);
}

TEST(WaitForConditionTest, LimitsMatchTheFullFeaturedTool) {
    int calls = 0;
    ToolInfo wait = waitForConditionTool(fakeShell({exited(0)}, &calls), [] { return false; });
    json tooLong = wait.callback(json{{"command", "true"}, {"timeout", 601}});
    EXPECT_NE(tooLong["error"].get<std::string>().find("timeout must be between 1 and 600 seconds, got 601"),
              std::string::npos);
    json tooFast = wait.callback(json{{"command", "true"}, {"poll_interval", 4}});
    EXPECT_NE(tooFast["error"].get<std::string>().find("poll_interval must be between 5 and 60 seconds, got 4"),
              std::string::npos);
    json notNumber = wait.callback(json{{"command", "true"}, {"timeout", "soon"}});
    EXPECT_NE(notNumber["error"].get<std::string>().find("must be whole seconds"), std::string::npos);
    EXPECT_EQ(calls, 0) << "a refused call never ran the command";
    EXPECT_EQ(tooLong["executed"], false);
}

TEST(WaitForConditionTest, AsksAndGrantsLikeTheShellItPollsThrough) {
    int calls = 0;
    ToolInfo shell = fakeShell({exited(0)}, &calls);
    std::string judged;
    shell.grantScope = [&judged](const json& args) {
        judged = args.value("command", "");
        return std::string("cmd:curl");
    };
    shell.needsConfirm = [](const json&) { return true; };
    ToolInfo wait = waitForConditionTool(shell, [] { return false; });
    EXPECT_EQ(wait.policy, ToolPolicy::CONFIRM);
    EXPECT_EQ(wait.grantScope(json::object()), "cmd:curl");
    EXPECT_TRUE(wait.needsConfirm(json::object()));
    wait.grantScope(json{{"command", "curl x"}, {"working_directory", "sub"}});
    EXPECT_EQ(judged, "cd 'sub' && curl x") << "the grant names another line than the one that runs";
}

// "Always" for a wait's words in one folder says nothing about the same words in another.
TEST(WaitForConditionTest, AnAlwaysForTheWordsStaysInItsFolder) {
    ToolRegistry tools;
    tools.setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
    int calls = 0, asked = 0;
    ToolInfo shell = fakeShell({exited(0), exited(0), exited(0)}, &calls);
    shell.policy = ToolPolicy::CONFIRM;
    shell.grantScope = [](const json& args) { return "exact:" + args.value("command", ""); };
    tools.registerTool(waitForConditionTool(shell, [] { return false; }));
    tools.setConfirmCallback([&asked](const std::string&, const json&) {
        ++asked;
        return ToolConfirmResult::ALWAYS_ALLOW;
    });
    tools.executeTool("wait_for_condition", json{{"command", "bash x.sh"}});
    tools.executeTool("wait_for_condition", json{{"command", "bash x.sh"}});
    EXPECT_EQ(asked, 1);
    tools.executeTool("wait_for_condition", json{{"command", "bash x.sh"}, {"working_directory", "other"}});
    EXPECT_EQ(asked, 2) << "another folder's x.sh ran on that answer";
}

TEST(WaitForConditionTest, TheGaiaAgentWaitsForARealCommandAfterApproval) {
    Workdir w;
    bench::MockLlmServer mock;
    GaiaAgent agent(cfgFor(mock), optionsFor(w));
    ASSERT_TRUE(agent.tools().hasTool("wait_for_condition"));
    int asked = 0;
    agent.toolRegistry().setConfirmCallback([&asked](const std::string& tool, const json&) {
        ++asked;
        EXPECT_EQ(tool, "wait_for_condition");
        return ToolConfirmResult::ALLOW_ONCE;
    });
    json r = agent.toolRegistry().executeTool("wait_for_condition", json{{"command", "echo ready && true"}});
    EXPECT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(r.value("condition_met", false), true);
    EXPECT_EQ(asked, 1);
    EXPECT_NE(r.value("stdout", "").find("ready"), std::string::npos);
}

TEST(WaitForConditionTest, ACommandApprovedOneRunAtATimeIsNotPolled) {
    Workdir w;
    bench::MockLlmServer mock;
    GaiaAgent agent(cfgFor(mock), optionsFor(w));
    int asked = 0;
    agent.toolRegistry().setConfirmCallback([&asked](const std::string&, const json&) {
        ++asked;
        return ToolConfirmResult::DENY;
    });
    for (const char* command : {"git push origin main", "gh auth token", "cd . && git -c a.b=c status"}) {
        const json r = agent.toolRegistry().executeTool("wait_for_condition", json{{"command", command}});
        const std::string error = r.value("error", "");
        EXPECT_NE(error.find("approval each time"), std::string::npos) << r.dump();
        EXPECT_NE(error.find("Run it once with bash_execute"), std::string::npos) << r.dump();
        EXPECT_EQ(r.value("executed", true), false) << r.dump();
    }
    EXPECT_EQ(asked, 0);
}

TEST(WaitForConditionTest, WithFullAccessAnyCommandIsPolled) {
    if (BashTools::detectShell().empty()) GTEST_SKIP() << "the command needs a POSIX shell";
    for (const bool atLaunch : {true, false}) {
        Workdir w;
        bench::MockLlmServer mock;
        GaiaAgent::Options o = optionsFor(w);
        o.fullAccess = atLaunch;
        GaiaAgent agent(cfgFor(mock), o);
        if (!atLaunch) agent.setFullAccessCheck([] { return true; });
        agent.toolRegistry().setConfirmCallback(
            [](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
        const json r = agent.toolRegistry().executeTool("wait_for_condition", json{{"command", "echo $(echo ready)"}});
        EXPECT_EQ(r.value("condition_met", false), true) << r.dump();
    }
}

TEST(WaitForConditionTest, ADeclinedWaitDoesNotRun) {
    Workdir w;
    bench::MockLlmServer mock;
    GaiaAgent agent(cfgFor(mock), optionsFor(w));
    agent.toolRegistry().setConfirmCallback(
        [](const std::string&, const json&) { return ToolConfirmResult::DENY; });
    json r = agent.toolRegistry().executeTool("wait_for_condition", json{{"command", "touch declined-marker"}});
    EXPECT_NE(r.value("condition_met", false), true) << r.dump();
    const bool ran = fs::exists(fs::current_path() / "declined-marker");
    std::error_code ec;
    fs::remove(fs::current_path() / "declined-marker", ec);
    EXPECT_FALSE(ran);
}

TEST(WaitForConditionTest, AWorkingDirectoryInTheHomeFolderIsWhereTheProbeRuns) {
    if (BashTools::detectShell().empty()) GTEST_SKIP() << "working_directory needs a POSIX shell";
    testsupport::ScopedHome home;
    std::string ran;
    ToolInfo shell;
    shell.name = "bash_execute";
    shell.callback = [&ran](const json& args) {
        ran = args.value("command", "");
        return exited(0);
    };
    const json args = {{"command", "true"}, {"working_directory", "~/build"}};
    const json r = waitForConditionTool(shell, [] { return false; }).callback(args);
    EXPECT_EQ(r.value("condition_met", false), true) << r.dump();
    const std::string folder = "cd '" + (home.path() / "").u8string() + "build' && true";
    EXPECT_EQ(ran, "(" + folder + ")");
    EXPECT_EQ(waitCommandAsRun(args), folder) << "judged from the same folder";
}

TEST(WaitForConditionTest, AWorkingDirectoryOutsideTheFoldersIsRefusedWithoutAskingTheUser) {
    Workdir w;
    Workdir elsewhere;
    bench::MockLlmServer mock;
    GaiaAgent agent(cfgFor(mock), optionsFor(w));
    int asked = 0;
    agent.toolRegistry().setConfirmCallback([&asked](const std::string&, const json&) {
        ++asked;
        return ToolConfirmResult::ALLOW_ONCE;
    });
    json r = agent.toolRegistry().executeTool(
        "wait_for_condition", json{{"command", "true"}, {"working_directory", elsewhere.path.u8string()}});
    EXPECT_EQ(r.value("status", ""), "error") << r.dump();
    EXPECT_EQ(asked, 0);
}

#ifndef _WIN32
TEST(WaitForConditionTest, ARelativePathIsJudgedFromTheWorkingDirectoryItRunsIn) {
    Workdir w;
    Workdir elsewhere;
    std::ofstream(elsewhere.path / "secret.txt") << "TOPSECRET";
    const fs::path outsideName = elsewhere.path.filename();
    // Each relative path names a harmless file inside the root from the shell's folder, and the
    // outside secret from the working_directory the probe runs in.
    fs::create_directories(w.path / "sub");
    fs::create_directories(w.path / "link");
    std::ofstream(w.path / "link" / "secret.txt") << "decoy";
    fs::create_directory_symlink(elsewhere.path, w.path / "sub" / "link");
    fs::create_directories(w.path / outsideName);
    std::ofstream(w.path / outsideName / "secret.txt") << "decoy";
    struct Case {
        fs::path shellFolder, workingDirectory;
        std::string command;
    };
    for (const Case& c : {Case{w.path, w.path / "sub", "cat link/secret.txt"},
                          Case{w.path / "sub", w.path, "cat ../" + outsideName.u8string() + "/secret.txt"}}) {
        bench::MockLlmServer mock;
        GaiaAgent::Options o = optionsFor(w);
        o.shell = std::make_shared<ShellSession>(c.shellFolder.u8string());
        GaiaAgent agent(cfgFor(mock), o);
        int asked = 0;
        agent.setPathAccessPrompt([&asked](const std::string&) {
            ++asked;
            return false;
        });
        agent.toolRegistry().setConfirmCallback([&asked](const std::string&, const json&) {
            ++asked;
            return ToolConfirmResult::DENY;
        });
        json r = agent.toolRegistry().executeTool(
            "wait_for_condition",
            json{{"command", c.command}, {"working_directory", c.workingDirectory.u8string()}, {"timeout", 5}});
        EXPECT_GT(asked, 0) << c.command << " read outside the folders with no question: " << r.dump();
        EXPECT_EQ(r.dump().find("TOPSECRET"), std::string::npos) << c.command << ": " << r.dump();
    }
}

TEST(WaitForConditionTest, AReadInsideAWorkingDirectoryInTheFoldersRunsWithoutACard) {
    Workdir w;
    fs::create_directories(w.path / "sub");
    std::ofstream(w.path / "sub" / "ready.txt") << "ready";
    bench::MockLlmServer mock;
    GaiaAgent agent(cfgFor(mock), optionsFor(w));
    int asked = 0;
    agent.setPathAccessPrompt([&asked](const std::string&) {
        ++asked;
        return false;
    });
    agent.toolRegistry().setConfirmCallback([&asked](const std::string&, const json&) {
        ++asked;
        return ToolConfirmResult::DENY;
    });
    json r = agent.toolRegistry().executeTool(
        "wait_for_condition", json{{"command", "cat ready.txt"}, {"working_directory", (w.path / "sub").u8string()}});
    EXPECT_EQ(r.value("condition_met", false), true) << r.dump();
    EXPECT_EQ(r.value("stdout", ""), "ready") << r.dump();
    EXPECT_EQ(asked, 0);
}
#endif

TEST(WaitForConditionTest, ACommandThatGoesOnlineIsRefusedOnceTheInternetIsOff) {
    Workdir w;
    bench::MockLlmServer mock;
    GaiaAgent::Options o = optionsFor(w);
    o.internetOff = std::make_shared<std::atomic<bool>>(true);
    GaiaAgent agent(cfgFor(mock), o);
    int asked = 0;
    agent.toolRegistry().setConfirmCallback([&asked](const std::string&, const json&) {
        ++asked;
        return ToolConfirmResult::ALLOW_ONCE;
    });
    json r = agent.toolRegistry().executeTool("wait_for_condition",
                                              json{{"command", "curl -sf https://example.com/health"}});
    EXPECT_EQ(r.value("status", ""), "error") << r.dump();
    EXPECT_NE(r.value("error", "").find("internet is off"), std::string::npos) << r.dump();
    EXPECT_EQ(asked, 0);
}

#ifndef _WIN32
// A program named by a variable an earlier command exported is still judged before a wait runs it:
// with the internet off, or with web access off, `$T` holding curl does not get a wait online.
TEST(WaitForConditionTest, AnExportedProgramNameDoesNotLetAWaitGoOnline) {
    for (const bool webOff : {false, true}) {
        Workdir w;
        bench::MockLlmServer mock;
        GaiaAgent::Options o = optionsFor(w);
        if (webOff) o.webOff = true;
        else o.internetOff = std::make_shared<std::atomic<bool>>(true);
        o.shell = BashTools::newSession(w.path.u8string());
        GaiaAgent agent(cfgFor(mock), o);
        agent.toolRegistry().setConfirmCallback(
            [](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
        (void)agent.toolRegistry().executeTool("bash_execute", json{{"command", "export T=curl"}});
        const json r = agent.toolRegistry().executeTool(
            "wait_for_condition", json{{"command", "$T -sf https://example.com/health"}, {"timeout", 5}});
        const std::string label = webOff ? "web off" : "internet off";
        EXPECT_EQ(r.value("status", ""), "error") << label << ": " << r.dump();
        EXPECT_EQ(r.value("executed", true), false) << label << ": the probe ran: " << r.dump();
        EXPECT_FALSE(r.contains("polls")) << label << ": " << r.dump();
    }
}
#endif
