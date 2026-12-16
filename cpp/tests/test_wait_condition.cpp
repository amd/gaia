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
    shell.grantScope = [](const json&) { return std::string("cmd:curl"); };
    shell.needsConfirm = [](const json&) { return true; };
    ToolInfo wait = waitForConditionTool(shell, [] { return false; });
    EXPECT_EQ(wait.policy, ToolPolicy::CONFIRM);
    EXPECT_EQ(wait.grantScope(json::object()), "cmd:curl");
    EXPECT_TRUE(wait.needsConfirm(json::object()));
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

TEST(SleepToolTest, WaitsTheTimeAskedAndSaysHowLong) {
    ToolInfo sleep = sleepTool([] { return false; });
    const auto t0 = std::chrono::steady_clock::now();
    json r = sleep.callback(json{{"seconds", 0.6}, {"reason", "rate limit"}});
    const double took = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    EXPECT_EQ(r["status"], "success") << r.dump();
    EXPECT_EQ(r["reason"], "rate limit");
    EXPECT_GE(r["slept_seconds"].get<double>(), 0.55);
    EXPECT_GE(took, 0.55);
    EXPECT_LT(took, 3.0);
}

TEST(SleepToolTest, StopEndsTheWaitWithinAMoment) {
    std::atomic<bool> stop{false};
    ToolInfo sleep = sleepTool([&] { return stop.load(); });
    std::thread stopper([&] {
        std::this_thread::sleep_for(std::chrono::milliseconds(300));
        stop = true;
    });
    const auto t0 = std::chrono::steady_clock::now();
    json r = sleep.callback(json{{"seconds", 120}});
    stopper.join();
    EXPECT_LT(std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count(), 3.0);
    EXPECT_EQ(r["status"], "cancelled");
    EXPECT_EQ(r["cancelled"], true);
    EXPECT_EQ(r["requested_seconds"], 120);
    EXPECT_LT(r["slept_seconds"].get<double>(), 3.0);
}

TEST(SleepToolTest, AStopAlreadyAskedForWaitsNothing) {
    ToolInfo sleep = sleepTool([] { return true; });
    const auto t0 = std::chrono::steady_clock::now();
    json r = sleep.callback(json{{"seconds", 60}});
    EXPECT_EQ(r["status"], "cancelled");
    EXPECT_LT(std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count(), 1.0);
}

TEST(SleepToolTest, RefusesWaitsItCannotMakeWithoutWaiting) {
    ToolInfo sleep = sleepTool([] { return false; });
    const json bad[] = {
        json{{"seconds", 0}},
        json{{"seconds", -5}},
        json{{"seconds", 301}},
        json{{"seconds", 1e12}},
        json{{"seconds", "soon"}},
        json{{"seconds", nullptr}},
        json::object(),
    };
    for (const json& args : bad) {
        const auto t0 = std::chrono::steady_clock::now();
        json r = sleep.callback(args);
        EXPECT_EQ(r.value("status", ""), "error") << args.dump();
        EXPECT_EQ(r.value("executed", true), false) << args.dump();
        EXPECT_NE(r.value("error", "").find("nothing was waited"), std::string::npos) << args.dump();
        EXPECT_LT(std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count(), 1.0) << args.dump();
    }
    json tooLong = sleep.callback(json{{"seconds", 301}});
    EXPECT_NE(tooLong["error"].get<std::string>().find("do not chain sleep calls"), std::string::npos);
}

TEST(SleepToolTest, TheLongestAllowedWaitIsAccepted) {
    // Stopped at once: only that 300 passes the checks is under test.
    ToolInfo sleep = sleepTool([] { return true; });
    EXPECT_EQ(sleep.callback(json{{"seconds", kSleepMaxSeconds}})["status"], "cancelled");
}

TEST(SleepToolTest, TheGaiaAgentHasItOnDemandAndNeverAsksToRunIt) {
    Workdir w;
    bench::MockLlmServer mock;
    GaiaAgent agent(cfgFor(mock), optionsFor(w));
    ASSERT_TRUE(agent.tools().hasTool("sleep"));
    EXPECT_FALSE(agent.tools().isListed("sleep")) << "not in the prompt until it is looked for";
    int asked = 0;
    agent.toolRegistry().setConfirmCallback([&asked](const std::string&, const json&) {
        ++asked;
        return ToolConfirmResult::DENY;
    });
    json r = agent.toolRegistry().executeTool("sleep", json{{"seconds", "0.2"}});
    EXPECT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(asked, 0);
    EXPECT_TRUE(agent.tools().isListed("sleep")) << "called by name: listed from here on";
}

TEST(SleepToolTest, AWaitCutShortSaysItWasNotTheWholeWait) {
    ToolInfo sleep = sleepTool([] { return false; });
    json r = sleep.callback(json{{"seconds", 0.2}, {"requested_seconds", 120}});
    EXPECT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(r.value("requested_seconds", 0.0), 120.0);
    EXPECT_NE(r.value("message", "").find("less than asked"), std::string::npos) << r.dump();
    json whole = sleep.callback(json{{"seconds", 0.2}});
    EXPECT_FALSE(whole.contains("requested_seconds")) << whole.dump();
}

// Small models send numbers as text; the cut must read them, or a sleep outlives the turn.
TEST(SleepToolTest, TheTurnsTimeLimitCutsAWaitSentAsTextToo) {
    for (const json& seconds : {json(300), json("300")}) {
        Workdir w;
        bench::MockLlmServer mock;
        mock.pushResponse(json{{"choices",
                                json::array({{{"message",
                                               {{"role", "assistant"},
                                                {"content", nullptr},
                                                {"tool_calls",
                                                 json::array({{{"id", "c1"},
                                                               {"type", "function"},
                                                               {"function",
                                                                {{"name", "sleep"},
                                                                 {"arguments", json{{"seconds", seconds}}.dump()}}}}})}}}}})}}
                              .dump());
        mock.pushResponse(
            json{{"choices", json::array({{{"message", {{"role", "assistant"}, {"content", "Waited."}}}}})}}.dump());
        AgentConfig cfg = cfgFor(mock);
        cfg.timeLimitSec = 6;
        GaiaAgent agent(cfg, optionsFor(w));
        const auto t0 = std::chrono::steady_clock::now();
        agent.processQuery("wait for the rate limit");
        const double took = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
        EXPECT_LT(took, 30.0) << "slept past a 6 second limit with seconds=" << seconds.dump();
        const auto bodies = mock.receivedBodies();
        ASSERT_GE(bodies.size(), 2u) << seconds.dump();
        EXPECT_NE(bodies[1].find("requested_seconds"), std::string::npos)
            << "the model is not told the wait was cut: " << seconds.dump();
    }
}
