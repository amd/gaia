// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <filesystem>
#include <fstream>
#include <random>
#include <string>
#include <vector>

#include "../agents/gaiacpp/bash_tools.h"
#include "../agents/gaiacpp/file_extras.h"
#include "../agents/gaiacpp/python_tool.h"
#include "gaia/file_tools.h"
#include "support/unique_temp.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

struct TempDir {
    fs::path path;
    TempDir() {
        std::mt19937_64 rng(std::random_device{}());
        path = fs::temp_directory_path() / testsupport::perProcess("gaia-python-tool-" + std::to_string(rng()));
        fs::create_directories(path);
    }
    ~TempDir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

// A shell that records what it was asked to run and answers from a script.
struct FakeShell {
    std::vector<std::string> commands;
    std::vector<int> timeouts;
    std::string snippetText;   // what the snippet file held when it ran
    fs::path snippetFile;
    json runResult = {{"stdout", "42\n"}, {"stderr", ""}, {"exit_code", 0}, {"timed_out", false}};
    std::string interpreter = "python3";  // the one whose --version succeeds; "" = none installed

    PythonToolHooks hooks(const fs::path& cwd) {
        PythonToolHooks h;
        h.cwd = [cwd] { return cwd.u8string(); };
        h.snippetDir = [cwd] { return (cwd / "private-snippets").u8string(); };
        h.runShell = [this](const json& args) -> json {
            const std::string command = args.value("command", "");
            if (command.size() > 10 && command.rfind(" --version") == command.size() - 10) {
                const bool found = !interpreter.empty() && command == interpreter + " --version";
                return json{{"stdout", ""}, {"stderr", ""}, {"exit_code", found ? 0 : 127}, {"timed_out", false}};
            }
            commands.push_back(command);
            timeouts.push_back(args.value("timeout_ms", 0));
            const auto open = command.find('\''), close = command.find('\'', open + 1);
            if (open != std::string::npos && close != std::string::npos) {
                snippetFile = fs::u8path(command.substr(open + 1, close - open - 1));
                std::ifstream in(snippetFile, std::ios::binary);
                snippetText.assign(std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>());
            }
            return runResult;
        };
        return h;
    }
};

}  // namespace

TEST(RunPython, AsksBeforeEveryRun) {
    FakeShell shell;
    TempDir dir;
    EXPECT_EQ(runPythonTool(shell.hooks(dir.path)).policy, ToolPolicy::CONFIRM);
}

#ifndef _WIN32  // the fake reads the script's path out of a single-quoted word
TEST(RunPython, ASnippetRunsFromAFileThatIsGoneAfterwards) {
    FakeShell shell;
    TempDir dir;
    const json r = runPythonTool(shell.hooks(dir.path)).callback(json{{"code", "print(6 * 7)"}});

    EXPECT_EQ(r["status"], "success");
    EXPECT_EQ(r["stdout"], "42\n");
    EXPECT_EQ(r["return_code"], 0);
    EXPECT_EQ(r["has_errors"], false);
    EXPECT_EQ(r["executed"], true);
    ASSERT_EQ(shell.commands.size(), 1u);
    EXPECT_EQ(shell.commands[0].rfind("python3 '", 0), 0u) << shell.commands[0];
    EXPECT_EQ(shell.snippetText, "print(6 * 7)");
    EXPECT_EQ(shell.timeouts[0], 120000) << "the default is 120 seconds";
    EXPECT_FALSE(fs::exists(shell.snippetFile)) << "the snippet's file must not be left behind";
    // Written where only this user can write, so what was approved is what runs.
    EXPECT_EQ(shell.snippetFile.parent_path(), dir.path / "private-snippets");
    EXPECT_EQ(fs::status(dir.path / "private-snippets").permissions() & fs::perms::mask, fs::perms::owner_all);
}

TEST(RunPython, QuotedArgumentsStayTogetherAndAnOpenQuoteIsRefused) {
    FakeShell shell;
    TempDir dir;
    std::ofstream(dir.path / "job.py") << "print('hi')\n";
    const ToolInfo tool = runPythonTool(shell.hooks(dir.path));

    EXPECT_EQ(tool.callback(json{{"path", "job.py"}, {"args", "--name \"Ada Lovelace\" 'two words' last"}})["status"], "success");
    ASSERT_EQ(shell.commands.size(), 1u);
    const std::string script = (dir.path / "job.py").lexically_normal().generic_u8string();
    EXPECT_EQ(shell.commands[0], "python3 '" + script + "' '--name' 'Ada Lovelace' 'two words' 'last'");

    const json open = tool.callback(json{{"path", "job.py"}, {"args", "--name \"Ada"}});
    EXPECT_EQ(open["executed"], false);
    EXPECT_NE(open["error"].get<std::string>().find("never closed"), std::string::npos);
    EXPECT_EQ(shell.commands.size(), 1u) << "nothing ran for the refused call";
}

TEST(RunPython, ASavedScriptRunsByPathWithEachArgumentQuoted) {
    FakeShell shell;
    TempDir dir;
    std::ofstream(dir.path / "job.py") << "print('hi')\n";
    const json r = runPythonTool(shell.hooks(dir.path))
                       .callback(json{{"path", "job.py"}, {"args", "in.csv out;rm $(id)"}, {"timeout", 600}});

    EXPECT_EQ(r["status"], "success");
    ASSERT_EQ(shell.commands.size(), 1u);
    const std::string script = (dir.path / "job.py").lexically_normal().generic_u8string();
    EXPECT_EQ(shell.commands[0], "python3 '" + script + "' 'in.csv' 'out;rm' '$(id)'");
    EXPECT_EQ(shell.timeouts[0], 600000);
    EXPECT_TRUE(fs::exists(dir.path / "job.py")) << "a saved script is the user's file";
}
#endif

TEST(RunPython, AFailedRunSaysSoAndNamesTheLastErrorLine) {
    FakeShell shell;
    shell.runResult = {{"stdout", "partial\n"},
                       {"stderr", "Traceback (most recent call last):\n  File x\nValueError: bad row 7\n\n"},
                       {"exit_code", 1},
                       {"timed_out", false}};
    TempDir dir;
    const json r = runPythonTool(shell.hooks(dir.path)).callback(json{{"code", "boom()"}});

    EXPECT_EQ(r["status"], "error");
    EXPECT_EQ(r["has_errors"], true);
    EXPECT_EQ(r["executed"], true);
    EXPECT_EQ(r["stdout"], "partial\n") << "what it printed before failing is still reported";
    EXPECT_EQ(r["error"], "Python exited with code 1: ValueError: bad row 7");
}

TEST(RunPython, ARunPastItsLimitIsReportedAsStopped) {
    FakeShell shell;
    shell.runResult = {{"stdout", ""}, {"stderr", ""}, {"exit_code", -1}, {"timed_out", true}};
    TempDir dir;
    const json r = runPythonTool(shell.hooks(dir.path)).callback(json{{"code", "while True: pass"}, {"timeout", 5}});

    EXPECT_EQ(r["status"], "error");
    EXPECT_NE(r["error"].get<std::string>().find("past its 5s limit"), std::string::npos) << r["error"];
}

TEST(RunPython, RefusesArgumentsThatDontSayOneThingToRun) {
    FakeShell shell;
    TempDir dir;
    const ToolInfo tool = runPythonTool(shell.hooks(dir.path));
    for (const json& bad : {json::object(), json{{"code", "  "}}, json{{"code", "x"}, {"path", "a.py"}},
                            json{{"code", "x"}, {"args", "y"}}, json{{"code", "x"}, {"timeout", 0}},
                            json{{"code", "x"}, {"timeout", 1801}}, json{{"code", "x"}, {"timeout", "soon"}},
                            json{{"code", "x"}, {"timeout", 1.5}}}) {
        const json r = tool.callback(bad);
        EXPECT_EQ(r["status"], "error") << bad.dump();
        EXPECT_EQ(r["executed"], false) << bad.dump();
    }
    EXPECT_TRUE(shell.commands.empty()) << "nothing may run on a refused call";
}

TEST(RunPython, TimeoutIsRefusedNotClampedOutsideOneTo1800) {
    EXPECT_EQ(resolvePythonTimeout(json(nullptr)), 120);
    EXPECT_EQ(resolvePythonTimeout(json(1)), 1);
    EXPECT_EQ(resolvePythonTimeout(json(1800)), 1800);
    EXPECT_EQ(resolvePythonTimeout(json(30.0)), 30);
    EXPECT_THROW(resolvePythonTimeout(json(1801)), std::invalid_argument);
    EXPECT_THROW(resolvePythonTimeout(json(-3)), std::invalid_argument);
    EXPECT_THROW(resolvePythonTimeout(json(true)), std::invalid_argument);
}

TEST(RunPython, ASnippetNeedsAPrivateFolderAndAReadableSize) {
    FakeShell shell;
    TempDir dir;
    PythonToolHooks nowhere = shell.hooks(dir.path);
    nowhere.snippetDir = [] { return std::string(); };
    const json r = runPythonTool(nowhere).callback(json{{"code", "print(1)"}});
    EXPECT_EQ(r["executed"], false);
    EXPECT_NE(r["error"].get<std::string>().find("nowhere private"), std::string::npos) << r.dump();

    // Past what the web and internet switches read of a script, a snippet could hide what it does.
    const json big = runPythonTool(shell.hooks(dir.path)).callback(json{{"code", "#" + std::string(210 * 1024, 'x') + "\nimport urllib"}});
    EXPECT_EQ(big["executed"], false);
    EXPECT_NE(big["error"].get<std::string>().find("run it by `path`"), std::string::npos) << big.dump();
    EXPECT_TRUE(shell.commands.empty());
}

TEST(RunPython, SaysPythonIsMissingInsteadOfRunningNothingQuietly) {
    FakeShell shell;
    shell.interpreter = "";
    TempDir dir;
    const json r = runPythonTool(shell.hooks(dir.path)).callback(json{{"code", "print(1)"}});

    EXPECT_EQ(r["status"], "error");
    EXPECT_EQ(r["executed"], false);
    EXPECT_NE(r["error"].get<std::string>().find("Python isn't installed"), std::string::npos);
    EXPECT_TRUE(shell.commands.empty());
}

TEST(RunPython, ASavedScriptOutsideTheFoldersNeverRuns) {
    FakeShell shell;
    TempDir dir;
    std::ofstream(dir.path / "job.py") << "print('hi')\n";
    PythonToolHooks hooks = shell.hooks(dir.path);
    hooks.checkPath = [](const std::string& path) { return "Refused: " + path + " is outside the folders."; };
    const json r = runPythonTool(hooks).callback(json{{"path", "job.py"}});

    EXPECT_EQ(r["executed"], false);
    EXPECT_NE(r["error"].get<std::string>().find("outside the folders"), std::string::npos);
    EXPECT_TRUE(shell.commands.empty());
}

TEST(RunPython, ASwitchThatForbidsTheScriptStopsItAndDoesNotNameTheTempFile) {
    FakeShell shell;
    TempDir dir;
    PythonToolHooks hooks = shell.hooks(dir.path);
    hooks.refusal = [](const std::string& command) {
        const auto open = command.find('\'');
        const auto close = command.find('\'', open + 1);
        const std::string file = open == std::string::npos ? command : command.substr(open + 1, close - open - 1);
        return "Web access is off, so GAIA didn't run " + file + ", which goes online.";
    };
    const json r = runPythonTool(hooks).callback(json{{"code", "import urllib.request"}});

    EXPECT_EQ(r["executed"], false);
    EXPECT_TRUE(shell.commands.empty());
#ifndef _WIN32
    EXPECT_EQ(r["error"], "Web access is off, so GAIA didn't run the snippet, which goes online.");
#endif
}

// The real shell and the real interpreter, where this machine has one.
TEST(RunPython, RunsRealPythonInTheShellsFolder) {
    TempDir dir;
    auto session = BashTools::newSession(dir.path.u8string());
    PythonToolHooks hooks;
    hooks.runShell = BashTools::bashExecute(session).callback;
    hooks.cwd = [session] { return session->cwd(); };
    hooks.snippetDir = [&dir] { return (dir.path / "private-snippets").u8string(); };
    std::ofstream(dir.path / "numbers.txt") << "3\n4\n";
    const json r = runPythonTool(hooks).callback(
        json{{"code", "print(sum(int(line) for line in open('numbers.txt')))"}});
    if (r.value("executed", true) == false &&
        r.value("error", "").find("Python isn't installed") != std::string::npos) {
        GTEST_SKIP() << "no Python on this machine";
    }
    EXPECT_EQ(r["status"], "success") << r.dump();
    EXPECT_EQ(r["stdout"], "7\n");
}

TEST(FileExtras, ListFilesSeparatesFilesFromFoldersAndSortsThem) {
    TempDir dir;
    fs::create_directories(dir.path / "zeta");
    fs::create_directories(dir.path / "alpha");
    std::ofstream(dir.path / "b.txt") << "b";
    std::ofstream(dir.path / "a.txt") << "a";
    const json r = listFilesTool().callback(json{{"path", dir.path.u8string()}});

    EXPECT_EQ(r["status"], "success");
    EXPECT_EQ(r["files"], json::array({"a.txt", "b.txt"}));
    EXPECT_EQ(r["directories"], json::array({"alpha", "zeta"}));
    EXPECT_EQ(r["total"], 4);

    EXPECT_EQ(listFilesTool().callback(json{{"path", (dir.path / "nope").u8string()}})["status"], "error");
    EXPECT_EQ(listFilesTool().callback(json{{"path", (dir.path / "a.txt").u8string()}})["status"], "error");
}

TEST(FileExtras, GetFileInfoSizesUpATextFileAndPreviewsItsFirstLines) {
    TempDir dir;
    {
        std::ofstream out(dir.path / "rows.csv", std::ios::binary);
        for (int i = 1; i <= 25; ++i) out << "row" << i << "\n";
    }
    const ToolInfo tool = getFileInfoTool(FileIOTools::fileRead().callback);
    const json r = tool.callback(json{{"file_path", (dir.path / "rows.csv").u8string()}});

    EXPECT_EQ(r["status"], "success") << r.dump();
    EXPECT_EQ(r["file_name"], "rows.csv");
    EXPECT_EQ(r["extension"], ".csv");
    EXPECT_EQ(r["is_text"], true);
    EXPECT_EQ(r["line_count"], 25);
    const std::string preview = r["preview"].get<std::string>();
    EXPECT_NE(preview.find("row20"), std::string::npos);
    EXPECT_EQ(preview.find("row21"), std::string::npos) << "the preview stops at 20 lines";

    std::ofstream(dir.path / "blob.bin", std::ios::binary) << std::string(10, '\0');
    const json bin = tool.callback(json{{"file_path", (dir.path / "blob.bin").u8string()}});
    EXPECT_EQ(bin["is_text"], false);
    EXPECT_EQ(bin.count("preview"), 0u);
    EXPECT_EQ(bin["file_size_bytes"], 10);

    EXPECT_EQ(tool.callback(json{{"file_path", (dir.path / "nope.txt").u8string()}})["status"], "error");
    EXPECT_EQ(tool.callback(json{{"file_path", dir.path.u8string()}})["status"], "error");
}
