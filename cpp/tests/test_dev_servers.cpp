// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// bash_execute never sits on a server until its time limit: a line that would wait for one is
// refused before any card, and the refusal names a way that works in this chat.

#include <gtest/gtest.h>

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
    const std::string cwd = dir.u8string();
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
    EXPECT_EQ(folder("npm --prefix web run dev"), base / "web");
    EXPECT_EQ(folder("cd \"$SITE\" && python -m http.server"), fs::path());
}

// To cmd.exe an & runs one command after the other, and \ is part of a path.
TEST(DevServerTest, ReadsALineAsCmdDoes) {
    EXPECT_TRUE(serverInCommand("npm run dev & echo done", "", /*posix=*/false));
    EXPECT_TRUE(serverInCommand("C:\\Python312\\python.exe -m http.server", "", /*posix=*/false));
    EXPECT_FALSE(serverInCommand("start /b npm run dev >nul 2>&1", "", /*posix=*/false));
    EXPECT_EQ(backgroundServerHint(/*posix=*/false).find("/dev/null"), std::string::npos);
}

TEST(DevServerTest, StepsSayWhatTheShellWaitsFor) {
    const auto steps = shellSteps("a 'x y' && b & (c; d) & e <<'EOF' | f\nbody\nEOF");
    ASSERT_EQ(steps.size(), 6u);
    EXPECT_EQ(steps[0].words, (std::vector<std::string>{"a", "x y"}));
    for (size_t i = 0; i < 4; ++i) EXPECT_TRUE(steps[i].background) << i;
    EXPECT_FALSE(steps[4].background);
    EXPECT_EQ(steps[4].input, "body\n");
    EXPECT_FALSE(steps[5].background);
    EXPECT_TRUE(shellSteps("echo 'open").empty());
}

TEST(DevServerTest, RefusesBeforeTheCardAndSaysWhatWorks) {
    Rig rig;
    for (const char* command : {"python -m http.server 8765", "npm run dev"}) {
        const json refused = rig.run(command);
        const std::string error = refused.value("error", "");
        EXPECT_EQ(refused.value("executed", true), false) << refused.dump();
        EXPECT_EQ(rig.asked, 0) << command;
        EXPECT_NE(error.find("never exits"), std::string::npos) << error;
        EXPECT_NE(error.find("ask the user to run"), std::string::npos) << error;
        EXPECT_EQ(error.find("dev_server"), std::string::npos) << "no pane in this chat: " << error;
        EXPECT_EQ(error.find("2>&1 &)") != std::string::npos, !noBash()) << error;
    }
    if (noBash()) return;
    rig.run("(python -m http.server 8765 >/dev/null 2>&1 &) && sleep 2");
    EXPECT_EQ(rig.asked, 1) << "a background server is asked about like any command";
}

TEST(DevServerTest, NamesThePaneToolWhereThisChatCanCallIt) {
    Rig rig(/*pane=*/true);
    ASSERT_TRUE(rig.agent->devServerReachable());
    const std::string error = rig.run("cd site && python -m http.server 8765").value("error", "");
    for (const char* part : {"browser-pane/dev_server", "load_skill(\"browser-pane\")", "run_skill_tool(skill=\"browser-pane\"",
                             "\"action\":\"start\""}) {
        EXPECT_NE(error.find(part), std::string::npos) << part << ": " << error;
    }
    EXPECT_NE(error.find(json((rig.work / "site").u8string()).dump()), std::string::npos) << error;
    EXPECT_EQ(rig.asked, 0);
    // The names printed are ones this chat has.
    EXPECT_TRUE(rig.agent->tools().isEnabled("load_skill"));
    EXPECT_TRUE(rig.agent->tools().isEnabled("run_skill_tool"));
    const json opened = rig.agent->toolRegistry().executeTool("load_skill", {{"name", "browser-pane"}});
    EXPECT_NE(opened.dump().find("dev_server"), std::string::npos) << opened.dump();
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
    EXPECT_NE(note.find("starts Vite, a server that never exits"), std::string::npos) << note;
    EXPECT_EQ(note.find("run it again with a larger"), std::string::npos) << note;
}

// `node server.js` can't be told from a script that ends, but its output can.
TEST(DevServerTest, ATimeoutReadsTheOutputOfAServerNobodyCouldName) {
    for (const char* output : {"Serving HTTP on 0.0.0.0 port 8000 (http://0.0.0.0:8000/) ...", "Server listening on port 3000",
                               "\n  VITE v5 ready in 300 ms\n\n  Local:   http://localhost:5173/\n", "Server running at http://127.0.0.1:80/"}) {
        EXPECT_TRUE(announcesServer(output)) << output;
    }
    for (const char* output : {"Downloading https://example.com/a.zip", "running tests against http://localhost:3000", "Build started",
                               "ready\nhttp://localhost:3000", ""}) {
        EXPECT_FALSE(announcesServer(output)) << output;
    }
    if (noBash()) return;
    Rig rig(/*pane=*/false, /*fullAccess=*/true);
    const std::string server = rig.run("echo 'Listening on port 3000'; sleep 60", 8000).value("note", "");
    EXPECT_NE(server.find("Its output says a server started"), std::string::npos) << server;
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
