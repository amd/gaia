// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The checks before a command must read `2>nul` as the shell will be given it (rewriteCmdNullRedirects).

#include <gtest/gtest.h>

#include <algorithm>
#include <filesystem>
#include <string>
#include <vector>

#include "../agents/gaiacpp/bash_tools.h"
#include "gaia/process.h"
#include "gaia/security.h"
#include "gaia/shell_guard.h"
#include "gaia/workspace.h"
#include "support/unique_temp.h"

namespace fs = std::filesystem;
using namespace gaia;

#ifdef _WIN32
namespace {
struct TempFolder {
    fs::path path;
    explicit TempFolder(const std::string& name) : path(fs::temp_directory_path() / testsupport::perProcess(name)) {
        std::error_code ec;
        fs::remove_all(path, ec);
        fs::create_directories(path / "dir");
    }
    ~TempFolder() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

// Commands that write a file, however close its name is to nul.
const std::vector<std::string> kRealWrites = {
    "echo x >nul.txt", "echo x >nullable", "echo x > dir/nul.txt", "echo x >nul-x", "echo x >nul2>nul",
    "echo x 2>nul >out.txt", "echo x >nul\\ x", "echo x >nul'x'.txt", "echo x >'nul.txt'", "echo x >nul; echo y >b.txt",
    "echo \"a\" >nul && echo y >b.txt", "echo x | tee nul.txt >nul", "cat >b.txt 2>nul <<EOF\nx\nEOF",
    "echo 'it' >nul # it's\necho y >b.txt", "echo $(echo y >b.txt) >nul"};
// Quoted or by a path: these leave a file named nul, or would without the cleanup after the run.
const std::vector<std::string> kNulFiles = {"echo x >\"nul\"", "echo x >'nul'", "echo x > dir/nul", "echo x >./nul",
                                            "echo x >n\\ul"};
}  // namespace

TEST(NullRedirectChecksTest, DiscardingToNulIsJudgedLikeDevNull) {
    const TempFolder dir("gaia-nul-checks");
    const Workspace ws({dir.path.u8string()});
    const std::string cwd = dir.path.u8string();
    for (const std::string written : {"ls missing 2>nul", "ls 2>NUL | wc -l", "ls > nul", "make &>nul", "sort <nul",
                                      R"(ls 2>\\.\NUL)", "ls 2>NUL:", "rm x 2>nul", "python a.py 2>nul"}) {
        const std::string runs = rewriteCmdNullRedirects(written);
        ASSERT_NE(runs, written);
        EXPECT_EQ(isReadOnlyShellCommand(written, true, cwd), isReadOnlyShellCommand(runs, true, cwd)) << written;
        EXPECT_EQ(ws.judgeCommand(written, true, cwd).refusal, ws.judgeCommand(runs, true, cwd).refusal) << written;
        const ShellJudgement a = judgeShellCommand(written, cwd, {}, &ws), b = judgeShellCommand(runs, cwd, {}, &ws);
        EXPECT_EQ(a.outsideWord, b.outsideWord) << written;
        EXPECT_EQ(a.opaque, b.opaque) << written;
        EXPECT_EQ(a.changed, b.changed) << written;
        EXPECT_EQ(a.written, b.written) << written;
    }
    // What "always" covers is the line the person saw.
    EXPECT_EQ(shellCommandScope("make 2>nul", true), "exact:make 2>nul");
}

TEST(NullRedirectChecksTest, AReadThatDiscardsToNulRunsWithoutAsking) {
    if (BashTools::detectShell().empty()) GTEST_SKIP() << "Git Bash is not installed";
    const ToolInfo shell = BashTools::bashExecute(nullptr);
    EXPECT_FALSE(shell.needsConfirm({{"command", "ls missing 2>/dev/null"}}));
    EXPECT_FALSE(shell.needsConfirm({{"command", "ls missing 2>nul"}}));
    for (const auto& list : {kRealWrites, kNulFiles}) {
        for (const auto& command : list) EXPECT_TRUE(shell.needsConfirm({{"command", command}})) << command;
    }
}

TEST(NullRedirectChecksTest, EveryRealWriteIsStillReported) {
    const TempFolder dir("gaia-nul-writes");
    const Workspace ws({dir.path.u8string()});
    const std::string cwd = dir.path.u8string();
    for (const auto& list : {kRealWrites, kNulFiles}) {
        for (const auto& command : list) {
            EXPECT_FALSE(isReadOnlyShellCommand(command, true, cwd)) << command;
            EXPECT_FALSE(judgeShellCommand(command, cwd, {}, &ws).changed.empty()) << command;
        }
    }
    const std::string bash = BashTools::detectShell();
    if (bash.empty()) return;
    // The list is only worth something if these really write under Git Bash.
    for (const auto& command : kRealWrites) {
        const TempFolder run("gaia-nul-run");
        {
            ShellSession session(run.path.u8string(), bash);
            session.run(command);
        }
        const auto files = std::count_if(fs::recursive_directory_iterator(run.path), fs::recursive_directory_iterator(),
                                         [](const fs::directory_entry& e) { return !e.is_directory(); });
        EXPECT_GT(files, 0) << command;
    }
}
#else
TEST(NullRedirectChecksTest, NulIsAnOrdinaryFileOffWindows) {
    EXPECT_FALSE(isReadOnlyShellCommand("ls 2>nul"));
    EXPECT_TRUE(isReadOnlyShellCommand("ls 2>/dev/null"));
}
#endif
