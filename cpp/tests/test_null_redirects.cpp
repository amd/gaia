// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// `2>nul` is cmd.exe's way to discard output. bash takes nul for a file name, and on Windows
// that file can't be deleted by Explorer, del or most programs.

#include <gtest/gtest.h>

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <string>
#include <utility>
#include <vector>

#include "../agents/gaiacpp/bash_tools.h"
#include "gaia/process.h"
#include "gaia/security.h"
#include "gaia/shell_guard.h"
#include "gaia/workspace.h"
#include "support/unique_temp.h"

namespace fs = std::filesystem;
using namespace gaia;

TEST(NullRedirectTest, ARedirectToNulGoesToDevNull) {
    const std::vector<std::pair<std::string, std::string>> cases = {
        {"ls >nul", "ls >/dev/null"},
        {"ls > nul", "ls > /dev/null"},
        {"ls 2>nul", "ls 2>/dev/null"},
        {"ls 2> NUL", "ls 2> /dev/null"},
        {"ls >>nul", "ls >>/dev/null"},
        {"ls &>nul", "ls &>/dev/null"},
        {"ls &>>nul", "ls &>>/dev/null"},
        {"ls >&nul", "ls >&/dev/null"},
        {"ls >|nul", "ls >|/dev/null"},
        {"sort <nul", "sort </dev/null"},
        {"ls >Nul 2>&1", "ls >/dev/null 2>&1"},
        {"ls 2>NUL:", "ls 2>/dev/null"},
        {R"(ls 2>\\.\NUL)", "ls 2>/dev/null"},
        {"ls 2>//./nul", "ls 2>/dev/null"},
        {"2>nul ls", "2>/dev/null ls"},
        {"a 2>nul|b >nul&&c 2>nul;d >nul&", "a 2>/dev/null|b >/dev/null&&c 2>/dev/null;d >/dev/null&"},
        {"(cd x && ls 2>nul)", "(cd x && ls 2>/dev/null)"},
        {"((ls 2>nul); pwd)", "((ls 2>/dev/null); pwd)"},
        {"a 2>nul\nb 2>nul", "a 2>/dev/null\nb 2>/dev/null"},
        // A substitution is a command wherever it stands, inside double quotes too.
        {"v=$(git describe 2>nul)", "v=$(git describe 2>/dev/null)"},
        {"echo \"v $(git describe 2>nul) $(a $(b 2>nul))\"", "echo \"v $(git describe 2>/dev/null) $(a $(b 2>/dev/null))\""},
        {"v=`git describe 2>nul`", "v=`git describe 2>/dev/null`"},
        {"[[ -n $(git describe 2>nul) && a > nul ]] 2>nul", "[[ -n $(git describe 2>/dev/null) && a > nul ]] 2>/dev/null"},
        {"diff <(ls a 2>nul) b", "diff <(ls a 2>/dev/null) b"},
        // The words around a heredoc change; its lines do not.
        {"cat <<EOF >nul\nls 2>nul\nEOF\nls 2>nul", "cat <<EOF >/dev/null\nls 2>nul\nEOF\nls 2>/dev/null"},
    };
    for (const auto& [written, runs] : cases) EXPECT_EQ(nulRedirectsToDevNull(written), runs) << written;
}

TEST(NullRedirectTest, EverythingElseIsLeftAsWritten) {
    for (const std::string same : {
             "ls", "ls nul", "echo nul > out.txt", "ls 2>/dev/null",
             // Names that only hold the word.
             "ls >nullable", "ls >nul.txt", "ls >dir/nul", "ls >./nul", "ls >nul/x", "ls >my-nul", "ls >nul$x",
             "ls >$nul", "ls >nul*", "ls >nul\\ x", "ls >nul\"x\"",
             // Quoted text is another program's, or plain text.
             "cmd /c \"dir missing 2>nul\"", "cmd //c 'dir missing 2>nul'", "bash -c 'ls 2>nul'",
             "echo \"a >nul b\"", "echo 'a >nul b'", "echo a \\>nul", "git commit -m \"send 2>nul away\"",
             "python -c \"print('2>nul')\"",
             // Heredocs, here-strings, comments.
             "cat <<EOF\nls 2>nul\nEOF", "cat <<'EOF'\n$(ls 2>nul)\nEOF", "cat <<-EOF\n\tls >nul\n\tEOF",
             "cat <<nul\nx\nnul", "cat <<<nul", "ls # 2>nul",
             // A comparison, not a redirect.
             "[[ $a > nul ]]", "[[ a < nul && b > nul ]] && ls", "((a>nul))", "echo $((a>nul))",
             // Quoting that can't be read.
             "ls 2>nul 'x"}) {
        EXPECT_EQ(nulRedirectsToDevNull(same), same);
    }
}

#ifdef _WIN32
TEST(NullRedirectTest, TheChecksReadNulAsDevNull) {
    const fs::path dir = fs::temp_directory_path() / testsupport::perProcess("gaia-nul-guard");
    fs::create_directories(dir);
    const Workspace ws({dir.u8string()});
    const std::string cwd = dir.u8string();
    for (const std::string written : {"ls missing 2>nul", "ls 2>NUL | wc -l", "ls > nul", "make &>nul", "sort <nul",
                                      R"(ls 2>\\.\NUL)", "ls 2>NUL:", "rm x 2>nul", "python a.py 2>nul"}) {
        const std::string runs = nulRedirectsToDevNull(written);
        ASSERT_NE(runs, written);
        EXPECT_EQ(isReadOnlyShellCommand(written, true, cwd), isReadOnlyShellCommand(runs, true, cwd)) << written;
        EXPECT_EQ(ws.judgeCommand(written, true, cwd).refusal, ws.judgeCommand(runs, true, cwd).refusal) << written;
        const ShellJudgement a = judgeShellCommand(written, cwd, {}, &ws), b = judgeShellCommand(runs, cwd, {}, &ws);
        EXPECT_EQ(a.outsideWord, b.outsideWord) << written;
        EXPECT_EQ(a.opaque, b.opaque) << written;
        EXPECT_EQ(a.changed, b.changed) << written;
        EXPECT_EQ(a.written, b.written) << written;
    }
    EXPECT_TRUE(isReadOnlyShellCommand("ls missing 2>nul", true, cwd));
    // Files by a longer name are still writes.
    for (const char* asks : {"ls >nul.txt", "ls >dir/nul", "ls 2>nullable"}) {
        EXPECT_FALSE(isReadOnlyShellCommand(asks, true, cwd)) << asks;
        EXPECT_FALSE(judgeShellCommand(asks, cwd, {}, &ws).changed.empty()) << asks;
    }
    // What "always" covers is the line the person saw.
    EXPECT_EQ(shellCommandScope("make 2>nul", true), "exact:make 2>nul");
    fs::remove_all(dir);
}

TEST(NullRedirectTest, GitBashLeavesNoFileNamedNul) {
    const std::string shell = BashTools::detectShell();
    if (shell.empty()) GTEST_SKIP() << "Git Bash is not installed";
    const fs::path dir = fs::temp_directory_path() / testsupport::perProcess("gaia-nul-run");
    fs::create_directories(dir);
    const auto entries = [&dir] {
        std::vector<std::string> names;
        for (const auto& e : fs::directory_iterator(dir)) names.push_back(e.path().filename().u8string());
        return names;
    };
    {
        ShellSession session(dir.u8string(), shell);
        for (const char* command :
             {"ls missing 2>nul", "echo hi >nul", "echo hi > NUL", "echo hi >>nul", "ls missing &>nul", "cat <nul",
              "ls missing 2>NUL:", R"(ls missing 2>\\.\NUL)", "v=$(ls missing 2>nul)", "(ls missing 2>nul)"}) {
            const ProcessResult r = session.run(command);
            EXPECT_EQ(entries(), std::vector<std::string>{}) << command;
            EXPECT_EQ(r.stdoutText(), "") << command;
            EXPECT_EQ(r.stderrText(), "") << command;
            // Only the \\?\ form reaches a file named nul.
            for (const auto& name : entries()) {
                std::error_code ec;
                fs::remove(fs::path(L"\\\\?\\" + fs::absolute(dir).make_preferred().wstring() + L"\\" +
                                    fs::u8path(name).wstring()), ec);
            }
        }
        // cmd.exe reads its own quoted line, where nul is right.
        EXPECT_NE(session.run("cmd //c \"echo shown& echo hidden>nul\"").stdoutText().find("shown"), std::string::npos);
        EXPECT_EQ(entries(), std::vector<std::string>{});
        session.run("echo kept >nul.txt");
        EXPECT_EQ(entries(), std::vector<std::string>{"nul.txt"});
    }
    fs::remove_all(dir);
}
#else
// Off Windows nul is a file like any other, so writing it asks.
TEST(NullRedirectTest, NulIsAnOrdinaryFileOffWindows) {
    EXPECT_EQ(bashCommandAsRun("ls 2>nul"), "ls 2>nul");
    EXPECT_FALSE(isReadOnlyShellCommand("ls 2>nul"));
    EXPECT_TRUE(isReadOnlyShellCommand("ls 2>/dev/null"));
}
#endif
