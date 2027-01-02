// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// A command that waits for a server is refused before any card. Full access
// still runs it, with a server-specific note if it times out.

#include <gtest/gtest.h>

#include <atomic>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <memory>
#include <string>

#include "../agents/gaiacpp/bash_tools.h"
#include "../agents/gaiacpp/dev_servers.h"
#include "../agents/gaiacpp/gaia_agent.h"
#include <gaia/process.h>
#include <gaia/shell_guard.h>

#include "support/env.h"
#include "support/mock_llm_server.h"
#include "support/unique_temp.h"

using namespace gaia;
namespace fs = std::filesystem;

#ifdef _WIN32
#define gaia_getpid _getpid
#else
#define gaia_getpid getpid
#endif

namespace {

json fixture() {
    std::ifstream in(fs::u8path(GAIA_REPO_FIXTURES_DIR) / "dev_server_commands.json");
    if (!in) throw std::runtime_error("tests/fixtures/dev_server_commands.json is missing");
    return json::parse(in);
}

void put(const fs::path& p, const std::string& text) {
    fs::create_directories(p.parent_path());
    std::ofstream(p, std::ios::binary) << text;
}

bool noBash() { return BashTools::detectShell().empty(); }

// An agent whose folder and home are the test's own.
struct Rig {
    fs::path home = fs::canonical([] {
        const fs::path dir = fs::temp_directory_path() / testsupport::perProcess("gaia_dev_servers");
        fs::create_directories(dir / "work");
        return dir;
    }());
    fs::path work = home / "work";
    testsupport::EnvGuard homeVar{"HOME"}, profile{"USERPROFILE"}, gaiaHome{"GAIA_HOME"},
        discovery{"GAIA_BROWSER_PANE_DISCOVERY"}, skillPython{"GAIA_SKILL_PYTHON"};
    bench::MockLlmServer mock;
    std::unique_ptr<GaiaAgent> agent;
    int asked = 0;
    std::shared_ptr<std::atomic<bool>> internetOff = std::make_shared<std::atomic<bool>>(false);

    explicit Rig(bool pane = false, bool fullAccess = false) {
        homeVar.set(home.u8string());
        profile.set(home.u8string());
        gaiaHome.set((home / ".gaia").u8string());
        discovery.set((home / "pane.json").u8string());
        GaiaAgent::Options o;
        o.skills = pane;
        o.webTools = pane;
        o.workspaceRoots = {work.u8string()};
        o.memoryPath = ":memory:";
        o.fullAccess = fullAccess;
        o.internetOff = internetOff;
        o.shell = std::make_shared<ShellSession>(work.u8string(), BashTools::detectShell());
        if (pane) {
            put(home / "pane.json", json{{"port", 1}, {"token", "t"}, {"pid", static_cast<int64_t>(gaia_getpid())}, {"protocol", 1}}.dump());
            const fs::path skill = fs::u8path(GAIA_REPO_FIXTURES_DIR).parent_path().parent_path() / "hub" / "skills" / "browser-pane";
            fs::create_directories(home / ".gaia" / "skills");
            fs::copy(skill, home / ".gaia" / "skills" / "browser-pane", fs::copy_options::recursive);
            skillPython.set((home / "python").u8string());  // only has to be a full path: nothing here starts it
            o.sessionId = "chat-dev-server";
            o.desktop = true;
        }
        AgentConfig c;
        c.baseUrl = mock.baseUrl();
        c.modelId = "Gemma-4-E4B-it-GGUF";
        c.silentMode = true;
        c.streaming = false;
        c.nativeToolCalls = NativeToolCalls::Always;
        agent = std::make_unique<GaiaAgent>(c, o);
        agent->toolRegistry().setConfirmCallback([this, fullAccess](const std::string&, const json&) {
            ++asked;
            return fullAccess ? ToolConfirmResult::ALLOW_ONCE : ToolConfirmResult::DENY;
        });
    }
    ~Rig() {
        agent.reset();
        std::error_code ec;
        fs::remove_all(home, ec);
    }

    json run(const std::string& command, int timeoutMs = 20000) {
        return agent->toolRegistry().executeTool("bash_execute", {{"command", command}, {"timeout_ms", timeoutMs}});
    }
};

}  // namespace

// tests/unit/test_server_refusals.py holds the Python agent to the shared lists.
TEST(DevServerTest, FindsTheSharedServersAndNothingElse) {
    const json f = fixture();
    for (const json* set : {&f, &f["gaiacpp"]}) {
        for (const auto& c : (*set)["servers"]) {
            EXPECT_TRUE(serverInCommand(c.get<std::string>(), "")) << c.get<std::string>();
        }
        for (const auto& c : (*set)["not_servers"]) {
            EXPECT_EQ(serverInCommand(c.get<std::string>(), "").what, "") << c.get<std::string>();
        }
    }
    EXPECT_GT(f["servers"].size(), 25u);
    EXPECT_GT(f["gaiacpp"]["not_servers"].size(), 20u);
}

TEST(DevServerTest, ReadsPythonSourceForCallsThatServe) {
    const json f = fixture();
    for (const auto& c : f["python_servers"]) EXPECT_NE(serverInPython(c.get<std::string>()), "") << c.get<std::string>();
    for (const auto& c : f["not_python_servers"]) EXPECT_EQ(serverInPython(c.get<std::string>()), "") << c.get<std::string>();
}

TEST(DevServerTest, ReadsTheScriptThePythonCommandRuns) {
    const fs::path dir = fs::temp_directory_path() / testsupport::perProcess("gaia_dev_server_script");
    put(dir / "site" / "app.py", "from flask import Flask\napp = Flask(__name__)\nif __name__ == '__main__':\n    app.run()\n");
    put(dir / "site" / "report.py", "print('app.run()')\n");
    put(dir / "site" / "todo.py", "class TodoApp:\n    def run(self): print('from flask import Flask')\n"
                                  "app = TodoApp()\napp.run()  # unlike a flask app\n");
    put(dir / "site" / "build.py", "import sys\nif '--serve' in sys.argv:\n    server.serve_forever()\n");
    const std::string cwd = dir.u8string();
    EXPECT_FALSE(serverInCommand("python site/todo.py", cwd));
    EXPECT_FALSE(serverInCommand("python site/build.py", cwd));
    EXPECT_EQ(serverInPython("from flask_utils import App\napp = App()\napp.run()"), "");
    EXPECT_EQ(serverInPython("app = TodoApp()\napp.run()"), "");
    EXPECT_NE(serverInPython("import flask\napp = flask.Flask(__name__)\napp.run()"), "");
    EXPECT_TRUE(serverInCommand("python site/app.py", cwd));
    EXPECT_TRUE(serverInCommand("cd site && python app.py 8000", cwd));
    EXPECT_FALSE(serverInCommand("cd site && python app.py --help", cwd));
    EXPECT_FALSE(serverInCommand("cd site && python app.py migrate", cwd));
    EXPECT_FALSE(serverInCommand("python site/report.py", cwd));
    EXPECT_FALSE(serverInCommand("python missing.py", cwd));
    fs::remove_all(dir);
}

TEST(DevServerTest, NamesTheFolderServed) {
    const fs::path base = fs::temp_directory_path().lexically_normal();
    const auto folder = [&](const std::string& command) { return fs::u8path(serverInCommand(command, base.u8string()).folder); };
    EXPECT_EQ(folder("cd 'a b' && cd site && python -m http.server"), base / "a b" / "site");
    EXPECT_EQ(folder("python -m http.server -d out"), base / "out");
    EXPECT_EQ(folder("(cd web && npm install) && python -m http.server"), base);
    EXPECT_EQ(folder("cd project && (cd web) && (python -m http.server)"), base / "project");
    EXPECT_EQ(folder("(cd web && npm run dev)"), base / "web");
    EXPECT_EQ(folder("cd project && ( (cd web) && npm run dev )"), base / "project");
    EXPECT_EQ(folder("cd project && ( (cd web && npm run dev) )"), base / "project" / "web");
    EXPECT_EQ(folder("npm --prefix web run dev"), base / "web");
    EXPECT_EQ(folder("cd \"$SITE\" && python -m http.server"), fs::path());
}

#ifdef _WIN32
TEST(DevServerTest, OnlyLooksAtAScriptOnADriveLetter) {
    const fs::path dir = fs::temp_directory_path() / testsupport::perProcess("gaia_dev_server_drive");
    put(dir / "app.py", "from flask import Flask\napp = Flask(__name__)\napp.run()\n");
    const std::string cwd = dir.u8string();
    const std::string script = (dir / "app.py").generic_u8string();
    EXPECT_TRUE(serverInCommand("python '" + script + "'", cwd));
    // This file exists and serves, so finding no server shows it was not read.
    EXPECT_FALSE(serverInCommand("python '//?/" + script + "'", cwd));
    for (const char* command : {"python //server/share/a:b.py", "python '//?/UNC/server/share/x.py:s'",
                                "cd //server/a:b && python x.py"}) {
        EXPECT_FALSE(serverInCommand(command, cwd)) << command;
    }
    // The folder reported is the path a script would be looked up in: none here.
    for (const char* command : {"python -m http.server -d //server/share/a:b.py",
                                "python -m http.server -d '//?/UNC/server/share/x.py:s'",
                                "cd //server/a:b && python -m http.server"}) {
        const ServerMatch found = serverInCommand(command, cwd);
        EXPECT_TRUE(found) << command;
        EXPECT_EQ(found.folder, "") << command;
    }
    fs::remove_all(dir);
}
#endif

// To cmd.exe an & runs one command after the other, and \ is part of a path.
TEST(DevServerTest, ReadsALineAsCmdDoes) {
    EXPECT_TRUE(serverInCommand("npm run dev & echo done", "", /*posix=*/false));
    EXPECT_TRUE(serverInCommand("C:\\Python312\\python.exe -m http.server", "", /*posix=*/false));
    EXPECT_FALSE(serverInCommand("start /b npm run dev >nul 2>&1", "", /*posix=*/false));
    EXPECT_EQ(backgroundServerHint({}, /*posix=*/false).find("/dev/null"), std::string::npos);
}

TEST(DevServerTest, StepsSayWhatTheShellWaitsFor) {
    const auto steps = parseShellLine("a 'x y' && b & (c; d) & e <<'EOF' | f\nbody\nEOF").steps;
    ASSERT_EQ(steps.size(), 6u);
    EXPECT_EQ(steps[0].words, (std::vector<std::string>{"a", "x y"}));
    for (size_t i = 0; i < 4; ++i) EXPECT_TRUE(steps[i].background) << i;
    EXPECT_FALSE(steps[4].background);
    EXPECT_EQ(steps[4].input, "body\n");
    EXPECT_FALSE(steps[5].background);
    EXPECT_TRUE(parseShellLine("echo 'open").steps.empty());
}

TEST(DevServerTest, NestedGroupsIdentifyTheShellThatCanWaitForAJob) {
    const auto line = parseShellLine("( (cd web && npm install) && npm test & )");
    ASSERT_EQ(line.steps.size(), 3u);
    EXPECT_EQ(line.parents, (std::vector<std::size_t>{0, 0, 1}));
    EXPECT_EQ(line.steps[0].shell, 2u);
    EXPECT_EQ(line.steps[2].shell, 1u);
    for (const auto& step : line.steps) {
        EXPECT_TRUE(step.background);
        EXPECT_EQ(step.jobOwner, 1u);
    }
}

std::string stopCommand(bool launcher) {
#ifdef _WIN32
    if (launcher) return "taskkill //F //T //PID $(cat /proc/$pid/winpid) >/dev/null";
#endif
    return "kill $pid";
}

TEST(DevServerTest, RefusesBeforeTheCardAndSaysWhatWorks) {
    Rig rig;
    for (const char* command : {"python -m http.server 8765", "npm run dev"}) {
        const json refused = rig.run(command);
        const std::string error = refused.value("error", "");
        EXPECT_EQ(refused.value("executed", true), false) << refused.dump();
        EXPECT_EQ(rig.asked, 0) << command;
        const bool python = std::string(command).rfind("python", 0) == 0;
        EXPECT_NE(error.find(python ? "never exits" : "usually keeps running"), std::string::npos) << error;
        EXPECT_NE(error.find("ask the user to run"), std::string::npos) << error;
        EXPECT_EQ(error.find("dev_server"), std::string::npos) << "no pane in this chat: " << error;
        EXPECT_NE(error.find("127.0.0.1"), std::string::npos) << error;
        EXPECT_NE(error.find("stop it"), std::string::npos) << error;
        const std::string bound = python ? "http.server PORT --bind 127.0.0.1 >/dev/null 2>&1 & pid=$!"
                                         : "COMMAND -- --host 127.0.0.1 >/dev/null 2>&1 & pid=$!";
        EXPECT_EQ(error.find(bound) != std::string::npos, !noBash()) << error;
        EXPECT_EQ(error.find("pid=$!") != std::string::npos, !noBash()) << error;
        if (!noBash()) EXPECT_NE(error.find("status=$?; " + stopCommand(!python) + "; (exit $status)"), std::string::npos) << error;
    }
    if (noBash()) return;
    rig.run("(python -m http.server 8765 --bind 127.0.0.1 >/dev/null 2>&1 &) && sleep 2");
    EXPECT_EQ(rig.asked, 1) << "a background server is asked about like any command";
}

TEST(DevServerTest, ABackgroundServerOpenToTheNetworkIsNotLeftRunning) {
    if (noBash()) GTEST_SKIP() << "cmd.exe has no background jobs";
    Rig rig;
    const std::string left = "python -m http.server 8765 --directory site >/dev/null 2>&1 &\nsleep 1; curl -s http://localhost:8765/";
    const json refused = rig.run(left);
    const std::string error = refused.value("error", "");
    EXPECT_FALSE(refused.value("executed", true)) << refused.dump();
    EXPECT_EQ(rig.asked, 0);
    EXPECT_NE(error.find("other computers on the network can reach it"), std::string::npos) << error;
    EXPECT_NE(error.find("python -m http.server PORT --bind 127.0.0.1 >/dev/null 2>&1 & pid=$!; sleep 2; CHECK; "
                         "status=$?; kill $pid"), std::string::npos) << error;
    rig.run("python -m http.server 8765 --bind 127.0.0.1 --directory site >/dev/null 2>&1 &\nsleep 1");
    EXPECT_EQ(rig.asked, 1) << "a local one is asked about like any command";
    // Something that waits is what a timeout is blamed on.
    EXPECT_FALSE(serverInCommand("python -m http.server & npm run dev", "").background);
    EXPECT_TRUE(serverInCommand(left, "").background);
}

// The command the refusal prints runs as printed: not refused, and nothing is left behind.
TEST(DevServerTest, TheSuggestedCommandEndsWithTheServerStopped) {
    std::string line = backgroundServerHint(serverInCommand("python -m http.server", ""));
    const size_t from = line.find("python -m"), to = line.find("(exit $status)");
    ASSERT_NE(from, std::string::npos) << line;
    ASSERT_NE(to, std::string::npos) << line;
    line = line.substr(from, to + 14 - from);
    EXPECT_FALSE(serverInCommand(line, "")) << line;
    if (noBash()) GTEST_SKIP() << "no bash on this machine";
    Rig rig(/*pane=*/false, /*fullAccess=*/true);
    line.replace(0, line.find(" >/dev/null"), "sleep 45");
    line.replace(line.find("CHECK"), 5, "false");
    const json ran = rig.run(line + "; echo \"status $?\"; wait $pid 2>/dev/null; echo gone", 40000);
    EXPECT_EQ(ran.value("stdout", ""), "status 1\ngone\n") << line << ran.dump();
}

#ifdef _WIN32
// npm runs the server as a child, which `kill` would leave listening.
TEST(DevServerTest, TheSuggestedCommandStopsWhatALauncherStarted) {
    if (noBash()) GTEST_SKIP() << "no bash on this machine";
    Rig rig(/*pane=*/false, /*fullAccess=*/true);
    put(rig.work / "server.cmd", "@ping -n 7 127.0.0.1 >nul\r\n@echo alive> late.txt\r\n");
    std::string line = backgroundServerHint(serverInCommand("npm run dev", ""));
    const size_t from = line.find("COMMAND"), to = line.find("(exit $status)");
    ASSERT_NE(from, std::string::npos) << line;
    ASSERT_NE(to, std::string::npos) << line;
    line = line.substr(from, to + 14 - from);
    line.replace(0, line.find(" >/dev/null"), "sh -c './server.cmd; true'");
    line.replace(line.find("sleep 10"), 8, "sleep 2");
    line.replace(line.find("CHECK"), 5, "true");
    const json ran = rig.run(line + "; echo \"status $?\"; sleep 9; ls late.txt 2>/dev/null", 60000);
    EXPECT_EQ(ran.value("stdout", ""), "status 0\n") << line << ran.dump();
}
#endif

TEST(DevServerTest, TheHintStartsTheServerTheWayItsRunnerTakesOptions) {
    const std::string own = "COMMAND --host 127.0.0.1", separated = "COMMAND -- --host 127.0.0.1";
    const std::string module = " -m http.server PORT --bind 127.0.0.1";
    const std::vector<std::pair<std::string, std::string>> cases = {
        {"npm run dev", separated},
        {"npm start", separated},
        {"npm --prefix web run dev", separated},
        {"npm exec vite", separated},
        {"npm run dev -- --port 3000", own},
        {"npm exec -- vite", own},
        {"pnpm dev", own},
        {"pnpm run dev", own},
        {"yarn dev", own},
        {"yarn vite", own},
        {"bun run dev", own},
        {"npx vite", own},
        {"npx serve -s dist", "COMMAND --listen tcp://127.0.0.1:PORT"},
        {"npm exec serve", "COMMAND -- --listen tcp://127.0.0.1:PORT"},
        {"npx http-server .", "COMMAND -a 127.0.0.1"},
        {"next dev", "COMMAND --hostname 127.0.0.1"},
        {"php -S 0.0.0.0:8000", "php -S 127.0.0.1:PORT"},
        {"python -m http.server", "python" + module},
        {"python3 -m http.server 8000", "python3" + module},
        {"cd site && python3.12 -m http.server", "python3.12" + module},
        {".venv/bin/python -m http.server", ".venv/bin/python" + module},
        {"py -3 -m http.server", "py" + module},
        {"'C:\\Program Files\\Python\\python.exe' -m http.server", "python" + module},
        {"'C:\\Python312\\python.exe' -m http.server", "python" + module},
    };
    for (const auto& [command, start] : cases) {
        const bool launcher = start.rfind("COMMAND", 0) == 0;
        std::string expected = "For a quick check, start it, test it and stop it in one command: " + start +
            " >/dev/null 2>&1 & pid=$!; sleep " + (launcher ? "10" : "2") + "; CHECK; status=$?; " +
            stopCommand(launcher) + "; (exit $status) . ";
        if (start == own || start == separated) {
            expected += "If the server has no --host, use its own option for listening on 127.0.0.1 only, in the same place. ";
        }
        expected += "To keep it running, ask the user to run it in their own terminal.";
        EXPECT_EQ(backgroundServerHint(serverInCommand(command, "")), expected) << command;
    }
}

TEST(DevServerTest, APackageScriptThatEndsHasAWayToRun) {
    const std::string refusal = serverRefusal(serverInCommand("npm start", ""), ServerPane::Unavailable, true);
    EXPECT_EQ(refusal.rfind("Not run: this starts a package dev script, which usually keeps running. Waiting for a server "
                            "would time out even on another port. ", 0), 0u) << refusal;
#ifdef __APPLE__
    EXPECT_EQ(refusal.find("timeout 120"), std::string::npos) << refusal;
#else
    EXPECT_NE(refusal.find("put `timeout 120` in front"), std::string::npos) << refusal;
#endif
    EXPECT_FALSE(serverInCommand("timeout 120 npm start", ""));
    // cmd.exe's timeout only waits.
    const std::string native = serverRefusal(serverInCommand("npm start", ""), ServerPane::Unavailable, false);
    EXPECT_EQ(native.find("timeout 120"), std::string::npos) << native;
}

TEST(DevServerTest, AProbeNeverWaitsOnAServerOrAsksForApproval) {
    Rig rig;
    const auto result = rig.agent->toolRegistry().executeTool("wait_for_condition",
        {{"command", "npm run dev"}, {"working_directory", rig.work.u8string()}, {"timeout", 2}});
    EXPECT_EQ(rig.asked, 0);
    EXPECT_FALSE(result.value("executed", true)) << result.dump();
    EXPECT_NE(result.value("error", "").find("Not run: this starts"), std::string::npos) << result.dump();
}

TEST(DevServerTest, AHostCanSwitchFullAccessOnAndOffBetweenTurns) {
    Rig rig;
    rig.agent->setFullAccessCheck([] { return true; });
    const auto allowed = rig.run("npm run dev");
    EXPECT_EQ(allowed.value("error", "").find("Not run: this starts"), std::string::npos) << allowed.dump();
    EXPECT_EQ(rig.asked, 1);  // the test's confirmation callback refuses the command
    rig.agent->setFullAccessCheck([] { return false; });
    const auto refused = rig.run("npm run dev");
    EXPECT_NE(refused.value("error", "").find("Not run: this starts"), std::string::npos) << refused.dump();
    EXPECT_EQ(rig.asked, 1);
}

TEST(DevServerTest, TheAgentSeesTheRemedyOnItsNextStep) {
    Rig rig;
    rig.mock.pushResponse(R"({"choices":[{"message":{"role":"assistant","content":null,"tool_calls":[
        {"id":"s1","type":"function","function":{"name":"bash_execute","arguments":"{\"command\":\"npm run dev\"}"}}]}}]})");
    rig.mock.pushResponse(R"({"choices":[{"message":{"role":"assistant","content":"Please run the preview in your terminal."}}]})");
    const auto result = rig.agent->processQuery("Show the project page.");
    const auto requests = rig.mock.receivedBodies();
    ASSERT_EQ(requests.size(), 2u) << result.dump();
    const auto refused = json::parse(requests[1])["messages"].back()["content"].get<std::string>();
    EXPECT_NE(refused.find("usually keeps running"), std::string::npos) << refused;
    EXPECT_NE(refused.find("127.0.0.1"), std::string::npos) << refused;
    EXPECT_EQ(rig.asked, 0);
}

TEST(DevServerTest, PaneAdviceRequiresAnAvailableSkillAndSomeoneToApproveIt) {
    Rig rig(/*pane=*/true);
    auto& registry = rig.agent->toolRegistry();
    const auto noPaneAdvice = [&] {
        const auto error = rig.run("npm run dev").value("error", "");
        EXPECT_NE(error.find("own terminal"), std::string::npos) << error;
        EXPECT_EQ(error.find("dev_server"), std::string::npos) << error;
    };
    ASSERT_NE(rig.run("npm run dev").value("error", "").find("browser-pane/dev_server"), std::string::npos);
    rig.internetOff->store(true);
    noPaneAdvice();
    rig.internetOff->store(false);
    rig.agent->setUnattendedCheck([] { return true; });
    noPaneAdvice();
    rig.agent->setUnattendedCheck({});
    ASSERT_TRUE(registry.setEnabled("run_skill_tool", false));
    noPaneAdvice();
    ASSERT_TRUE(registry.setEnabled("run_skill_tool", true));
    registry.withholdTools({"load_skill"});
    noPaneAdvice();
    EXPECT_EQ(rig.asked, 0);
}

TEST(DevServerTest, NamesThePaneToolWhereThisChatCanCallIt) {
    Rig rig(/*pane=*/true);
    const std::string error = rig.run("cd site && python -m http.server 8765").value("error", "");
    for (const char* part : {"browser-pane/dev_server", "load_skill(\"browser-pane\")", "run_skill_tool(skill=\"browser-pane\"",
                             "\"action\":\"start\""}) {
        EXPECT_NE(error.find(part), std::string::npos) << part << ": " << error;
    }
    EXPECT_NE(error.find(json((rig.work / "site").u8string()).dump()), std::string::npos) << error;
    EXPECT_LT(error.find("check for .gaia/launch.json"), error.find("run_skill_tool(")) << error;
    EXPECT_NE(error.find("intended configuration's \"name\""), std::string::npos) << error;
    EXPECT_EQ(rig.asked, 0);
    // The names printed are ones this chat has.
    EXPECT_TRUE(rig.agent->tools().isEnabled("load_skill"));
    EXPECT_TRUE(rig.agent->tools().isEnabled("run_skill_tool"));
    const json opened = rig.agent->toolRegistry().executeTool("load_skill", {{"name", "browser-pane"}});
    EXPECT_NE(opened.dump().find("dev_server"), std::string::npos) << opened.dump();
    rig.agent->toolRegistry().withholdTools({"load_skill"});
    const auto alreadyOpen = rig.run("npm run dev").value("error", "");
    EXPECT_NE(alreadyOpen.find("browser-pane/dev_server"), std::string::npos) << alreadyOpen;
    EXPECT_NE(alreadyOpen.find(".gaia/launch.json"), std::string::npos) << alreadyOpen;
    EXPECT_EQ(alreadyOpen.find("load_skill"), std::string::npos) << alreadyOpen;
}

// Full access runs what it is asked, as on the Python agent; the timeout then says why.
TEST(DevServerTest, FullAccessRunsItAndTheTimeoutNamesTheServer) {
    if (noBash()) GTEST_SKIP() << "no bash on this machine";
    Rig rig(/*pane=*/false, /*fullAccess=*/true);
    put(rig.work / "vite", "#!/bin/sh\nsleep 30\n");
    fs::permissions(rig.work / "vite", fs::perms::owner_exec, fs::perm_options::add);
    const json ran = rig.run("./vite", 1500);
    EXPECT_TRUE(ran.value("timed_out", false)) << ran.dump();
    const std::string note = ran.value("note", "");
    EXPECT_TRUE(ran.value("possible_server", false)) << ran.dump();
    EXPECT_NE(note.find("command includes Vite"), std::string::npos) << note;
    EXPECT_NE(note.find("If it was waiting"), std::string::npos) << note;
    EXPECT_EQ(note.find("run it again with a larger"), std::string::npos) << note;
}

TEST(DevServerTest, ATimeoutBeforeTheServerStepDoesNotBlameTheServer) {
    if (noBash()) GTEST_SKIP() << "no bash on this machine";
    Rig rig(/*pane=*/false, /*fullAccess=*/true);
    // Only the stand-in for the install runs. No package manager or server is needed.
    put(rig.work / "npm", "#!/bin/sh\nif [ \"$1\" = install ]; then sleep 30; else touch launched; fi\n");
    fs::permissions(rig.work / "npm", fs::perms::owner_exec, fs::perm_options::add);
    const auto ran = rig.run("./npm install && ./npm run dev", 1500);
    ASSERT_TRUE(ran.value("timed_out", false)) << ran.dump();
    EXPECT_FALSE(fs::exists(rig.work / "launched"));
    const auto note = ran.value("note", "");
    EXPECT_NE(note.find("command includes a package dev script"), std::string::npos) << note;
    EXPECT_NE(note.find("If it was waiting"), std::string::npos) << note;
    EXPECT_NE(note.find("check which step"), std::string::npos) << note;
    EXPECT_EQ(note.find("never exits"), std::string::npos) << note;
    EXPECT_EQ(note.find("run it again"), std::string::npos) << note;
}

// `node server.js` can't be told from a script that ends, but its output can.
TEST(DevServerTest, ATimeoutReadsTheOutputOfAServerNobodyCouldName) {
    for (const char* output : {"Serving HTTP on 0.0.0.0 port 8000 (http://0.0.0.0:8000/) ...", "Server listening on port 3000",
                               "Started server on port 3000", "Ready at http://localhost:3000",
                               "\n  VITE v5 ready in 300 ms\n\n  Local:   http://localhost:5173/\n", "Server running at http://127.0.0.1:80/"}) {
        EXPECT_TRUE(announcesServer(output)) << output;
    }
    for (const char* output : {"Downloading https://example.com/a.zip", "running tests against http://localhost:3000", "Build started",
                               "Started import of customers.csv", "Started export 200", "Download started: https://example.com/data",
                               "Already downloaded http://localhost:3000", "Listening on port unknown",
                               "ready\nhttp://localhost:3000", ""}) {
        EXPECT_FALSE(announcesServer(output)) << output;
    }
    if (noBash()) return;
    Rig rig(/*pane=*/false, /*fullAccess=*/true);
    const std::string server = rig.run("echo 'Listening on port 3000'; sleep 60", 8000).value("note", "");
    EXPECT_NE(server.find("output mentions a local server"), std::string::npos) << server;
    EXPECT_NE(server.find("If it was waiting"), std::string::npos) << server;
    EXPECT_NE(server.find("progress"), std::string::npos) << server;
    EXPECT_EQ(server.find("run it again"), std::string::npos) << server;
    const auto slow = rig.run("echo 'Started import of customers.csv'; sleep 60", 1500).value("note", "");
    EXPECT_NE(slow.find("timeout_ms"), std::string::npos) << slow;
    EXPECT_EQ(slow.find("run it again"), std::string::npos) << slow;
    EXPECT_EQ(slow.find("server"), std::string::npos) << slow;
}

TEST(DevServerTest, AServerLeftInTheBackgroundDoesNotHoldTheCommand) {
    if (noBash()) GTEST_SKIP() << "no bash on this machine";
    Rig rig(/*pane=*/false, /*fullAccess=*/true);
    put(rig.work / "vite", "#!/bin/sh\nsleep 45\n");
    fs::permissions(rig.work / "vite", fs::perms::owner_exec, fs::perm_options::add);
    const auto began = std::chrono::steady_clock::now();
    const json ran = rig.run("(./vite >/dev/null 2>&1 &) && echo up", 60000);
    EXPECT_EQ(ran.value("exit_code", -1), 0) << ran.dump();
    EXPECT_LT(std::chrono::steady_clock::now() - began, std::chrono::seconds(35));
}

namespace {
#ifdef _WIN32
const char* const kEndlessPing = "ping -t example.com -w 500";
const char* const kBoundedPing = "ping -n 4 example.com";
#else
const char* const kEndlessPing = "ping example.com -i 5";
const char* const kBoundedPing = "ping -c 4 example.com";
#endif
}  // namespace

// Commands that never end, with what the refusal must offer instead.
TEST(EndlessCommandTest, IsRefusedAtOnceWithAVersionThatEnds) {
    Rig rig;
    const std::pair<std::string, std::string> cases[] = {
        {"tail -f app.log", "Run `tail -n 50 app.log` instead"},
        {"tail -F my-job.log", "`tail -n 50 my-job.log`"},
        {"tail -n 20 -f logs/app.log", "`tail -n 20 logs/app.log`"},
        {"tail -5f app.log", "`tail -n 5 app.log`"},
        {"tail -5 -F app.log", "`tail -n 5 app.log`"},
        {"tail -5f -n 7 app.log", "`tail -n 7 app.log`"},
        {"tail -fn20 app.log", "`tail -n 20 app.log`"},
        {"tail -n 0 --follow=name a.log b.log", "`tail -n 50 a.log b.log`"},
        {"tail -f 'my app.log'", "`tail -n 50 \"my app.log\"`"},
        {"tail -f \"$LOG\"", "`tail -n 50 FILE`"},
        {"cd logs && tail -f app.log", "`tail -n 50 app.log`"},
        {"npm test; sudo tail -f /var/log/syslog", "`tail -n 50 /var/log/syslog`"},
        {"tail -f app.log | grep --line-buffered ERROR", "`tail -n 50 app.log`"},
        {"tail -f app.log 2>&1 | tee out.txt", "`tail -n 50 app.log`"},
        {"bash -c 'tail -f app.log'", "`tail -n 50 app.log`"},
        {"tail -f app.log & npm test; wait", "`tail -n 50 app.log`"},
        {"journalctl -fu nginx", "`journalctl -n 50 --no-pager`"},
        {"journalctl -u nginx --follow", "`journalctl -n 50 --no-pager`"},
        {"watch -n 2 git status", "without `watch`"},
        {"npx tsc --watch", "without `--watch`"},
        {"yarn tsc -p web -w", "without `-w`"},
        {"npx webpack --watch", "without `--watch`"},
        {"powershell -Command \"Get-Content app.log -Wait\"", "`Get-Content FILE -Tail 50`"},
        {"powershell -NoProfile -Command \"gc app.log -Tail 5 -Wait | Select-String error\"", "`Get-Content FILE -Tail 50`"},
        {"cmd //c \"tail -f app.log\"", "`tail -n 50 app.log`"},
        {kEndlessPing, std::string("`") + kBoundedPing + "`"},
    };
    for (const auto& [command, instead] : cases) {
        const json r = rig.run(command);
        const std::string error = r.value("error", "");
        EXPECT_FALSE(r.value("executed", true)) << command << ": " << r.dump();
        EXPECT_EQ(error.rfind("Not run: ", 0), 0u) << command << ": " << error;
        EXPECT_NE(error.find(instead), std::string::npos) << command << ": " << error;
        EXPECT_EQ(error.find("server"), std::string::npos) << command << ": " << error;
    }
    EXPECT_EQ(rig.asked, 0);
}

// A false refusal is worse than a wait, so whatever might end runs.
TEST(EndlessCommandTest, WhatEndsOrMightEndStillRuns) {
    for (const char* command : {
             "timeout 5 tail -f app.log", "timeout 5 tail -f app.log | grep ERROR", "tail -f app.log | head -5",
             "(tail -f app.log) | head -5", "tail -f app.log | grep -m1 ready", "tail -f app.log | grep -q ready",
             "tail -f app.log | sed /ready/q", "tail -f app.log | while read l; do break; done",
             "tail -f app.log | cat | head -1", "tail -f app.log &", "tail -f app.log > out.txt & sleep 2; kill $!",
             "nohup tail -f app.log &", "(sleep 5; pkill tail) & tail -f app.log", "tail -f --pid=$PID app.log",
             "tail -n 50 app.log", "tail -50 app.log", "tail -n5 file-f", "tail -- -f", "cat app.log | tail -f",
             "tail --help", "grep -f patterns.txt app.log", "echo tail -f app.log", "echo 'tail -f app.log'",
             "git commit -m \"stop using tail -f app.log\"", "echo hi # tail -f app.log", "cat watch", "./watch",
             "./watch src", "watch --version", "watch -g ls", "watch -n 1 --chgexit ls", "npm run watch-report",
             "yarn watch src", "pnpm watch --filter web", "bun watch web", "yarn watch:css styles",
             "npm run watch", "git log --follow app.log", "ping -n 3 -c 3 example.com", "journalctl -u nginx -n 20",
             "journalctl -u f", "npx tsc", "npx tsc --watch false", "tsc --noEmit", "webpack --mode production",
             "docker logs app", "docker logs -f job", "kubectl logs -f job/build", "gh pr checks --watch",
             "powershell -Command \"Get-Content app.log -Tail 50\"",
             "powershell -Command \"Get-Content app.log -Wait | Select-Object -First 5\"",
             "powershell -Command \"Start-Job { cd logs; Get-Content app.log -Wait }; Start-Sleep 2\"",
             "powershell -Command \"Start-Process notepad -Wait\"", "follow() { tail -f \"$1\"; }; echo ready",
             "cat > follow.sh <<'EOF'\ntail -f app.log\nEOF"}) {
        const auto found = serverInCommand(command, "");
        EXPECT_FALSE(found) << command << ": " << found.what;
    }
#ifdef _WIN32
    for (const char* command : {"ping example.com", "ping -n 3 example.com"}) EXPECT_FALSE(serverInCommand(command, "")) << command;
#else
    for (const char* command : {"ping -c 3 example.com", "ping -c3 example.com", "ping -w 5 example.com"})
        EXPECT_FALSE(serverInCommand(command, "")) << command;
#endif
}

TEST(EndlessCommandTest, ATimeoutCanNameWhatOnlyMightNotEnd) {
    const auto maybe = [](const char* command) { return serverInCommand(command, "", true, /*orMayEnd=*/true); };
    for (const char* command : {"docker compose logs -f web", "kubectl logs --follow job/build", "tail -f app.log | head -5", "npm run watch",
                                "npm run build -- --watch", "npx nodemon app.js"}) {
        EXPECT_FALSE(maybe(command).ends.empty()) << command;
    }
    for (const char* command : {"docker compose -f dev.yml logs web", "git log --follow a.c", "npm run watch-report", "timeout 5 tail -f app.log",
                                "tail -f app.log &", "npm install"}) {
        EXPECT_FALSE(maybe(command)) << command;
    }
    for (const char* command : {"yarn watch", "yarn watch src", "pnpm watch --filter web", "bun watch web", "yarn watch:css styles"}) {
        const auto script = maybe(command);
        EXPECT_TRUE(script.mayEnd) << command;
        EXPECT_EQ(script.ends, "Run the script that does the work once.") << command;
    }
    EXPECT_EQ(maybe("yarn watch src").what, "`yarn watch`");
    EXPECT_EQ(maybe("npm run watch").what, "`npm run watch`");
    EXPECT_TRUE(serverInCommand("yarn exec watch echo hello", ""));
    // A server later on the line is still the one to name.
    EXPECT_TRUE(maybe("gh pr checks --watch && npm run dev").ends.empty());
}

TEST(EndlessCommandTest, ReadsTheLineAsCmdDoes) {
    EXPECT_TRUE(serverInCommand("tail -f logs\\app.log", "", /*posix=*/false));
    EXPECT_TRUE(serverInCommand("tail -f app.log & echo done", "", /*posix=*/false));
    EXPECT_TRUE(serverInCommand("powershell -Command \"Get-Content C:\\logs\\app.log -Wait\"", "", /*posix=*/false));
    EXPECT_FALSE(serverInCommand("start /b tail -f app.log", "", /*posix=*/false));
    EXPECT_FALSE(serverInCommand("type watch", "", /*posix=*/false));
#ifdef _WIN32
    EXPECT_TRUE(serverInCommand("ping /t localhost", "", /*posix=*/false));
    EXPECT_FALSE(serverInCommand("ping -n 3 localhost >nul", "", /*posix=*/false));
#endif
}

TEST(EndlessCommandTest, AFollowThatReachesItsLimitIsNotToldToWaitLonger) {
    if (noBash()) GTEST_SKIP() << "no bash on this machine";
    Rig rig(/*pane=*/false, /*fullAccess=*/true);
    // A log can hold rising counters and a server's greeting. Neither makes following it end.
    put(rig.work / "app.log", "Listening on port 3000\n[1/9] a\n[2/9] b\n[3/9] c\n");
    const json ran = rig.run("tail -f app.log", 1500);
    ASSERT_TRUE(ran.value("timed_out", false)) << ran.dump();
    const std::string note = ran.value("note", "");
    EXPECT_NE(note.find("`tail -n 50 app.log`"), std::string::npos) << note;
    EXPECT_EQ(note.find("run it again"), std::string::npos) << note;
    EXPECT_EQ(note.find("local server"), std::string::npos) << note;
    // One that isn't certain enough to refuse still gets the reason.
    put(rig.work / "docker", "#!/bin/sh\nsleep 30\n");
    fs::permissions(rig.work / "docker", fs::perms::owner_exec, fs::perm_options::add);
    const std::string docker = rig.run("./docker logs -f web", 1500).value("note", "");
    EXPECT_NE(docker.find("follow"), std::string::npos) << docker;
    EXPECT_EQ(docker.find("run it again"), std::string::npos) << docker;
}

TEST(EndlessCommandTest, ProgressIsACountThatOnlyRisesTowardsItsTotal) {
    for (const char* output : {"[1/40] Building a\n[2/40] Building b\n", "[ 10%] a\n[ 20%] b\n[ 35%] c\n", "Step 2/9 : RUN a\nStep 3/9 : RUN b\n",
                               " 1.0%\r 12.5%\r 40.2%\r", "(3 of 12) a\n(4 of 12) b\n", "[==>   ] 12/340: a\r[===>  ] 15/340: b\r"}) {
        EXPECT_TRUE(showsProgress(output)) << output;
    }
    for (const char* output : {"", "Compiling a.c\n", "[1/40] a\n", "[39/40] a\n[40/40] b\n", "cpu 41%\ncpu 38%\ncpu 45%\ncpu 40%\n",
                               "80%\n90%\n100%\n", "2026/12/28 a\n2026/12/29 b\n", "GET /1/20\nGET /2/20\n", "a%20b%21c%22\n"}) {
        EXPECT_FALSE(showsProgress(output)) << output;
    }
}

TEST(EndlessCommandTest, StepsSayWhatTheyArePipedInto) {
    const auto steps = parseShellLine("(a | b; c) | d | e; f || g").steps;
    ASSERT_EQ(steps.size(), 7u);
    const size_t into[] = {1, 3, 3, 4, 0, 0, 0};
    for (size_t i = 0; i < steps.size(); ++i) EXPECT_EQ(steps[i].pipesTo, into[i]) << i;
}

TEST(EndlessCommandTest, OnlyProgressTowardsAnEndEarnsALongerWait) {
    if (noBash()) GTEST_SKIP() << "no bash on this machine";
    Rig rig(/*pane=*/false, /*fullAccess=*/true);
    const std::string building = rig.run("echo '[1/40] a.c'; echo '[2/40] b.c'; sleep 30", 8000).value("note", "");
    EXPECT_NE(building.find("run it again with a larger timeout_ms"), std::string::npos) << building;
    for (const char* command : {"sleep 30", "while true; do date; sleep 0.2; done"}) {
        const std::string note = rig.run(command, 1500).value("note", "");
        EXPECT_EQ(note.find("run it again"), std::string::npos) << note;
        EXPECT_NE(note.find("ends by itself"), std::string::npos) << note;
        EXPECT_NE(note.find("timeout_ms"), std::string::npos) << note;  // a quiet build can still ask
    }
}
