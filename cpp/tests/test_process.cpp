// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "support/env.h"
#include "support/unique_temp.h"
#include "support/wait_until.h"
#include <gtest/gtest.h>
#include <gaia/process.h>
#include <gaia/utf8.h>

#include <chrono>
#include <filesystem>
#include <fstream>
#include <mutex>
#include <string>
#include <stdexcept>
#include <system_error>
#include <thread>
#include <vector>
#ifndef _WIN32
#include <csignal>
#endif

using namespace gaia;

// ---------------------------------------------------------------------------
// Helper: platform-appropriate commands
// ---------------------------------------------------------------------------

#ifdef _WIN32
static const char* ECHO_HELLO     = "cmd /c echo hello";
static const char* FAIL_CMD       = "cmd /c exit 1";
static const char* STDERR_CMD     = "cmd /c echo error_msg 1>&2";
static const char* LARGE_OUTPUT   = "cmd /c \"for /L %i in (1,1,5000) do @echo line_%i\"";
// About 70 KB, then one last line.
static const char* LONG_THEN_LAST = "cmd /c \"(for /L %i in (1,1,6000) do @echo line_%i) & echo FINAL-LINE-TESTS-FAILED\"";
static const char* LONG_STDERR_THEN_LAST =
    "cmd /c \"(for /L %i in (1,1,6000) do @echo line_%i 1>&2) & echo FINAL-LINE-TESTS-FAILED 1>&2\"";
#else
static const char* ECHO_HELLO     = "echo hello";
static const char* FAIL_CMD       = "false";
static const char* STDERR_CMD     = "echo error_msg >&2";
static const char* LARGE_OUTPUT   = "seq 1 5000 | while read i; do echo \"line_$i\"; done";
// 108894 bytes, then one last line.
static const char* LONG_THEN_LAST = "seq 1 20000; echo FINAL-LINE-TESTS-FAILED";
static const char* LONG_STDERR_THEN_LAST = "{ seq 1 20000; echo FINAL-LINE-TESTS-FAILED; } >&2";
#endif

namespace {
constexpr size_t kHead = 32768;
constexpr size_t kTail = 4096;
const char* const kLastLine = "FINAL-LINE-TESTS-FAILED";

std::string trimmedEnd(std::string text) {
    while (!text.empty() && (text.back() == '\n' || text.back() == '\r' || text.back() == ' ')) text.pop_back();
    return text;
}

bool endsWith(const std::string& text, const std::string& ending) {
    return text.size() >= ending.size() && text.compare(text.size() - ending.size(), ending.size(), ending) == 0;
}

// Windows folds CRLF after the cap is applied, so a full capture there is a little under its cap.
void expectFull(const std::string& captured, size_t cap) {
#ifdef _WIN32
    EXPECT_LE(captured.size(), cap);
    EXPECT_GT(captured.size(), cap * 3 / 4);
#else
    EXPECT_EQ(captured.size(), cap);
#endif
}
}  // namespace

// ---------------------------------------------------------------------------
// ProcessRunner::run
// ---------------------------------------------------------------------------

TEST(ProcessRunnerTest, EchoHello) {
    auto result = ProcessRunner::run(ECHO_HELLO, 10000);

    EXPECT_EQ(result.exitCode, 0);
    EXPECT_FALSE(result.timedOut);
    // stdout should contain "hello" (may have trailing newline / \r\n)
    EXPECT_NE(result.stdout_output.find("hello"), std::string::npos);
}

TEST(ProcessRunnerTest, FailingCommand) {
    auto result = ProcessRunner::run(FAIL_CMD, 10000);

    EXPECT_NE(result.exitCode, 0);
    EXPECT_FALSE(result.timedOut);
}

TEST(ProcessRunnerTest, StderrCapture) {
    auto result = ProcessRunner::run(STDERR_CMD, 10000);

    // stderr should contain "error_msg"
    EXPECT_NE(result.stderr_output.find("error_msg"), std::string::npos);
}

TEST(ProcessRunnerTest, OutputCapping) {
    // Run a command that produces many lines, cap at 256 bytes
    const size_t capBytes = 256;
    auto result = ProcessRunner::run(LARGE_OUTPUT, 30000, "", {}, capBytes);

    EXPECT_EQ(result.exitCode, 0);
    EXPECT_FALSE(result.timedOut);
    // stdout should be capped at or near the limit
    EXPECT_LE(result.stdout_output.size(), capBytes);
    // Should have captured at least something
    EXPECT_FALSE(result.stdout_output.empty());
}

// A long output's end is where a build or test run says what failed.
TEST(ProcessRunnerTest, OutputPastTheCapKeepsItsEndAndSaysWhatWasDropped) {
    const auto result = ProcessRunner::run(LONG_THEN_LAST, 30000, "", {}, kHead, kTail);

    ASSERT_EQ(result.exitCode, 0) << result.stderr_output;
    expectFull(result.stdout_output, kHead);
    EXPECT_GT(result.stdoutDropped, kTail) << "the bytes past the cap are counted";
    expectFull(result.stdoutTail, kTail);
    EXPECT_TRUE(endsWith(trimmedEnd(result.stdoutTail), kLastLine)) << result.stdoutTail;
    EXPECT_TRUE(result.outputCut());

    const std::string text = result.stdoutText();
    const size_t head = result.stdout_output.size(), tail = result.stdoutTail.size();
    const std::string marker = std::to_string(result.stdoutDropped - tail) +
                               " bytes of output left out here: this is the first " + std::to_string(head) +
                               " and the last " + std::to_string(tail) + " of " +
                               std::to_string(head + result.stdoutDropped) + " bytes]";
    EXPECT_NE(text.find(marker), std::string::npos) << text.substr(head - 200, 600);
    EXPECT_EQ(text.compare(0, head, result.stdout_output), 0) << "the start is unchanged";
    EXPECT_TRUE(endsWith(trimmedEnd(text), kLastLine)) << text.substr(text.size() - 200);
}

TEST(ProcessRunnerTest, StderrPastTheCapKeepsItsEndToo) {
    const auto result = ProcessRunner::run(LONG_STDERR_THEN_LAST, 30000, "", {}, kHead, kTail);

    expectFull(result.stderr_output, kHead);
    EXPECT_GT(result.stderrDropped, kTail);
    EXPECT_NE(result.stderrText().find("bytes of output left out here"), std::string::npos);
    EXPECT_TRUE(endsWith(trimmedEnd(result.stderrText()), kLastLine));
    EXPECT_EQ(result.stdoutDropped, 0u);
}

// A caller that asks for no tail still learns that the output went on, and by how much.
TEST(ProcessRunnerTest, OutputPastTheCapIsCountedWithoutATail) {
    const auto result = ProcessRunner::run(LONG_THEN_LAST, 30000, "", {}, kHead);

    expectFull(result.stdout_output, kHead);
    EXPECT_GT(result.stdoutDropped, 0u);
    EXPECT_TRUE(result.stdoutTail.empty());
    const std::string text = result.stdoutText();
    EXPECT_NE(text.find("[output cut here: " + std::to_string(result.stdoutDropped) + " more bytes were not kept"),
              std::string::npos)
        << text.substr(text.size() - 200);
}

TEST(ProcessRunnerTest, OutputTheTailHoldsInFullIsJoinedWithNoMarker) {
    const auto whole = ProcessRunner::run(LARGE_OUTPUT, 30000, "", {}, 1u << 20);
    const auto split = ProcessRunner::run(LARGE_OUTPUT, 30000, "", {}, 1000, 1u << 20);

    ASSERT_EQ(whole.stdoutDropped, 0u);
    EXPECT_EQ(whole.stdoutText(), whole.stdout_output);
    expectFull(split.stdout_output, 1000);
    EXPECT_EQ(split.stdoutDropped, split.stdoutTail.size());
    EXPECT_EQ(split.stdoutText(), whole.stdout_output) << "nothing was left out, so nothing is marked";
    EXPECT_FALSE(split.outputCut());
}

#ifndef _WIN32
// With no timeout and no variables the command runs through popen, a second capture path.
TEST(ProcessRunnerTest, OutputPastTheCapKeepsItsEndWithNoTimeout) {
    const auto result = ProcessRunner::run(LONG_THEN_LAST, 0, "", {}, kHead, kTail);

    EXPECT_EQ(result.stdout_output.size(), kHead);
    EXPECT_GT(result.stdoutDropped, kTail);
    EXPECT_TRUE(endsWith(trimmedEnd(result.stdoutText()), kLastLine));
}

// A character cut in two by either end of the gap is left out, not passed on as broken bytes.
// POSIX only: cmd.exe writes in the console's code page, not UTF-8.
TEST(ProcessRunnerTest, TheCutNeverSplitsACharacter) {
    const char* command = "for i in $(seq 1 400); do printf '\xC3\xA9\xC3\xA9\xC3\xA9\n'; done";
    for (const size_t head : {100u, 101u}) {
        for (const size_t tail : {100u, 101u}) {
            const auto result = ProcessRunner::run(command, 30000, "", {}, head, tail);
            ASSERT_GT(result.stdoutDropped, tail);
            const std::string text = result.stdoutText();
            for (size_t i = 0; i < text.size();) {
                const size_t len = utf8SequenceLength(text, i);
                ASSERT_NE(len, 0u) << "broken character at byte " << i << " with head " << head << ", tail " << tail;
                i += len;
            }
        }
    }
}
#endif

TEST(ShellSessionOutputTest, ALongOutputKeepsItsEnd) {
    ShellSession session;
#ifdef _WIN32
    const char* command = "(for /L %%i in (1,1,6000) do @echo line_%%i) & echo FINAL-LINE-TESTS-FAILED";
#else
    const char* command = "seq 1 20000; echo FINAL-LINE-TESTS-FAILED";
#endif
    const auto result = session.run(command, 30000, kHead, kTail);

    expectFull(result.stdout_output, kHead);
    EXPECT_GT(result.stdoutDropped, kTail);
    EXPECT_TRUE(endsWith(trimmedEnd(result.stdoutText()), kLastLine));
}

TEST(ProcessRunnerTest, EmptyCommand) {
    auto result = ProcessRunner::run("", 10000);

    // Empty command should fail gracefully
    EXPECT_EQ(result.exitCode, -1);
    EXPECT_FALSE(result.stderr_output.empty());
}

// ---------------------------------------------------------------------------
// ProcessRunner::runOrThrow
// ---------------------------------------------------------------------------

TEST(ProcessRunnerTest, RunOrThrowSuccess) {
    std::string output = ProcessRunner::runOrThrow(ECHO_HELLO, 10000);

    EXPECT_NE(output.find("hello"), std::string::npos);
}

TEST(ProcessRunnerTest, RunOrThrowFailure) {
    EXPECT_THROW(
        ProcessRunner::runOrThrow(FAIL_CMD, 10000),
        std::runtime_error
    );
}

// ---------------------------------------------------------------------------
// Timeout behavior
// ---------------------------------------------------------------------------

TEST(ProcessRunnerTest, TimeoutKillsProcess) {
    // Run a command that sleeps forever, with a short timeout
#ifdef _WIN32
    const char* sleepCmd = "cmd /c ping -n 60 127.0.0.1 >nul";
#else
    const char* sleepCmd = "sleep 60";
#endif

    auto result = ProcessRunner::run(sleepCmd, 1000);  // 1 second timeout

    EXPECT_TRUE(result.timedOut);
}

// A build or test command starts other programs; a timeout has to end those too.
TEST(ProcessRunnerTest, TimeoutKillsWhatTheCommandStarted) {
    namespace tfs = std::filesystem;
    const tfs::path dir = tfs::temp_directory_path() /
                          ("gaia-timeout-tree-" + std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()));
    tfs::create_directories(dir);
    const auto started = std::chrono::steady_clock::now();
#ifdef _WIN32
    // The inner cmd and its ping both hold held.txt open for as long as they live.
    const auto result = ProcessRunner::run("cmd /c ping -n 60 127.0.0.1 >held.txt", 1000, dir.string());
#else
    const auto result = ProcessRunner::run("sleep 60 & echo $! > pid.txt; wait", 1000, dir.string());
#endif
    EXPECT_TRUE(result.timedOut);
    EXPECT_LT(std::chrono::steady_clock::now() - started, std::chrono::seconds(20))
        << "the call waited for what the command had started";

#ifdef _WIN32
    const auto gone = [&] {
        std::error_code ec;
        tfs::remove(dir / "held.txt", ec);
        return !ec;  // a sharing violation while a process still has it open
    };
#else
    long pid = 0;
    std::ifstream(dir / "pid.txt") >> pid;
    ASSERT_GT(pid, 0);
    const auto gone = [&] { return kill(static_cast<pid_t>(pid), 0) != 0; };
#endif
    EXPECT_TRUE(testsupport::waitUntil(gone, "the process the command started to exit"))
        << "the process the command started outlived the timeout";
    std::error_code ec;
    tfs::remove_all(dir, ec);
}

// ---------------------------------------------------------------------------
// stdin
// ---------------------------------------------------------------------------

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <sys/ioctl.h>
#include <unistd.h>
#endif

// This process's stdin can be a host's control pipe (`gaiacpp --stdio`): a
// command that reads stdin must get end of input, never the host's lines.
TEST(ProcessRunnerTest, CommandDoesNotReadThisProcessStdin) {
    const std::string line = "for the parent\n";
#ifdef _WIN32
    const char* readsStdin = "findstr parent";
    SECURITY_ATTRIBUTES sa{sizeof(sa), nullptr, TRUE};
    HANDLE readEnd = nullptr, writeEnd = nullptr;
    ASSERT_TRUE(CreatePipe(&readEnd, &writeEnd, &sa, 0));
    SetHandleInformation(writeEnd, HANDLE_FLAG_INHERIT, 0);
    DWORD written = 0;
    ASSERT_TRUE(WriteFile(writeEnd, line.data(), static_cast<DWORD>(line.size()), &written, nullptr));
    const HANDLE saved = GetStdHandle(STD_INPUT_HANDLE);
    SetStdHandle(STD_INPUT_HANDLE, readEnd);
    auto unread = [&] {
        DWORD n = 0;
        PeekNamedPipe(readEnd, nullptr, 0, nullptr, &n, nullptr);
        return static_cast<size_t>(n);
    };
#else
    const char* readsStdin = "cat";
    int fds[2];
    ASSERT_EQ(pipe(fds), 0);
    ASSERT_EQ(write(fds[1], line.data(), line.size()), static_cast<ssize_t>(line.size()));
    const int saved = dup(STDIN_FILENO);
    dup2(fds[0], STDIN_FILENO);
    auto unread = [&] {
        int n = 0;
        ioctl(fds[0], FIONREAD, &n);
        return static_cast<size_t>(n);
    };
#endif

    // With the writer still open, a command that got the pipe would wait for more.
    const auto limited = ProcessRunner::run(readsStdin, 10000);
    const size_t afterLimited = unread();
#ifdef _WIN32
    CloseHandle(writeEnd);
#else
    close(fds[1]);
#endif
    const auto unlimited = ProcessRunner::run(readsStdin, 0);
    const size_t afterUnlimited = unread();

#ifdef _WIN32
    SetStdHandle(STD_INPUT_HANDLE, saved);
    CloseHandle(readEnd);
#else
    dup2(saved, STDIN_FILENO);
    close(saved);
    close(fds[0]);
#endif

    EXPECT_FALSE(limited.timedOut);
    EXPECT_EQ(limited.stdout_output.find("for the parent"), std::string::npos) << limited.stdout_output;
    EXPECT_EQ(afterLimited, line.size()) << "the line is still there for this process to read";
    EXPECT_EQ(unlimited.stdout_output.find("for the parent"), std::string::npos) << unlimited.stdout_output;
    EXPECT_EQ(afterUnlimited, line.size());
}

// ---------------------------------------------------------------------------
// Working directory
// ---------------------------------------------------------------------------

TEST(ProcessRunnerTest, WorkingDirectory) {
    // Use temp directory as cwd
#ifdef _WIN32
    const char* pwdCmd = "cmd /c cd";
    const char* testDir = "C:\\";
#else
    const char* pwdCmd = "pwd";
    const char* testDir = "/tmp";
#endif

    auto result = ProcessRunner::run(pwdCmd, 10000, testDir);

    EXPECT_EQ(result.exitCode, 0);
    // Output should contain the directory we specified
    EXPECT_NE(result.stdout_output.find(testDir), std::string::npos);
}

// ---------------------------------------------------------------------------
// Environment variables
// ---------------------------------------------------------------------------

TEST(ProcessRunnerTest, EnvironmentVariables) {
    std::map<std::string, std::string> env = {
        {"GAIA_TEST_VAR", "test_value_12345"}
    };

#ifdef _WIN32
    const char* printEnvCmd = "cmd /c echo %GAIA_TEST_VAR%";
#else
    const char* printEnvCmd = "echo $GAIA_TEST_VAR";
#endif

    auto result = ProcessRunner::run(printEnvCmd, 10000, "", env);

    EXPECT_EQ(result.exitCode, 0);
    EXPECT_NE(result.stdout_output.find("test_value_12345"), std::string::npos);
}

// ---------------------------------------------------------------------------
// No-timeout mode (timeoutMs = 0)
// ---------------------------------------------------------------------------

TEST(ProcessRunnerTest, NoTimeoutMode) {
    auto result = ProcessRunner::run(ECHO_HELLO, 0);

    EXPECT_EQ(result.exitCode, 0);
    EXPECT_FALSE(result.timedOut);
    EXPECT_NE(result.stdout_output.find("hello"), std::string::npos);
}

// ---------------------------------------------------------------------------
// ShellSession — state that survives between commands
// ---------------------------------------------------------------------------

#include <chrono>
#include <cstdlib>
#include <filesystem>
#include <map>
#include <thread>
#include <vector>

#ifndef _WIN32
#include <csignal>
#include <sys/types.h>
#endif

namespace fs = std::filesystem;

namespace {

#ifdef _WIN32
// The session runs commands as a batch script, not as a prompt command line,
// so a for-loop variable is written %%i here where ProcessRunner's
// LARGE_OUTPUT (handed straight to `cmd /c`) writes %i. See ShellSession's
// header: %VAR% expansion is identical, %%-loop variables and %1 are not.
const char* SESSION_LARGE_OUTPUT = "for /L %%i in (1,1,5000) do @echo line_%%i";
const char* PRINT_CWD   = "cd";
const char* SET_VAR     = "set GAIA_SESSION_VAR=persisted_9876";
const char* PRINT_VAR   = "echo %GAIA_SESSION_VAR%";
const char* EXIT_SEVEN  = "exit /b 7";
#else
const char* SESSION_LARGE_OUTPUT = LARGE_OUTPUT;
const char* PRINT_CWD   = "pwd";
const char* SET_VAR     = "export GAIA_SESSION_VAR=persisted_9876";
const char* PRINT_VAR   = "echo $GAIA_SESSION_VAR";
const char* EXIT_SEVEN  = "(exit 7)";
#endif

std::string changeDirTo(const fs::path& dir) {
#ifdef _WIN32
    return "cd /d \"" + dir.string() + "\"";
#else
    return "cd \"" + dir.string() + "\"";
#endif
}

class ShellSessionTest : public ::testing::Test {
protected:
    fs::path dirA_;
    fs::path dirB_;

    void SetUp() override {
        fs::path root = fs::temp_directory_path() / testsupport::perProcess("gaia_shell_session_test");
        std::error_code ec;
        fs::remove_all(root, ec);
        dirA_ = root / "alpha_dir";
        dirB_ = root / "beta_dir";
        fs::create_directories(dirA_);
        fs::create_directories(dirB_);
    }

    void TearDown() override {
        std::error_code ec;
        fs::remove_all(fs::temp_directory_path() / testsupport::perProcess("gaia_shell_session_test"), ec);
    }
};

} // namespace

TEST_F(ShellSessionTest, CwdPersistsBetweenCalls) {
    ShellSession session;

    auto moved = session.run(changeDirTo(dirA_), 10000);
    EXPECT_EQ(moved.exitCode, 0);

    auto pwd = session.run(PRINT_CWD, 10000);
    EXPECT_EQ(pwd.exitCode, 0);
    EXPECT_NE(pwd.stdout_output.find("alpha_dir"), std::string::npos)
        << "stdout: " << pwd.stdout_output;
    EXPECT_NE(session.cwd().find("alpha_dir"), std::string::npos);
}

TEST(ChildEnvScopeTest, EveryProcessTheThreadStartsGetsTheVariables) {
    testsupport::EnvGuard guard("GAIA_TEST_CHILD_MARK");
    testsupport::unsetEnv("GAIA_TEST_CHILD_MARK");
#ifdef _WIN32
    const std::string show = "echo [%GAIA_TEST_CHILD_MARK%]";
    const std::string unset = "[%GAIA_TEST_CHILD_MARK%]";
#else
    const std::string show = "echo \"[$GAIA_TEST_CHILD_MARK]\"";
    const std::string unset = "[]";
#endif
    EXPECT_NE(ProcessRunner::run(show, 10000).stdout_output.find(unset), std::string::npos);
    {
        const ChildEnvScope outer({{"GAIA_TEST_CHILD_MARK", "1"}});
        EXPECT_NE(ProcessRunner::run(show, 10000).stdout_output.find("[1]"), std::string::npos);
        EXPECT_NE(ProcessRunner::run(show, 0).stdout_output.find("[1]"), std::string::npos) << "no timeout";
        // The call's own value does not replace the scope's.
        const ProcessResult own = ProcessRunner::run(show, 10000, "", {{"GAIA_TEST_CHILD_MARK", "0"}});
        EXPECT_NE(own.stdout_output.find("[1]"), std::string::npos) << own.stdout_output;
        {
            const ChildEnvScope inner({{"GAIA_TEST_CHILD_MARK", "2"}});
            EXPECT_NE(ProcessRunner::run(show, 10000).stdout_output.find("[2]"), std::string::npos);
        }
        EXPECT_NE(ProcessRunner::run(show, 10000).stdout_output.find("[1]"), std::string::npos);
        std::string elsewhere;
        std::thread([&] { elsewhere = ProcessRunner::run(show, 10000).stdout_output; }).join();
        EXPECT_NE(elsewhere.find(unset), std::string::npos) << "another thread is not in the scope";
    }
    EXPECT_NE(ProcessRunner::run(show, 10000).stdout_output.find(unset), std::string::npos);
    EXPECT_TRUE(ChildEnvScope::current().empty());
}

TEST_F(ShellSessionTest, AScopesVariableIsNeverTheSessionsToKeep) {
    testsupport::EnvGuard guard("GAIA_TEST_CHILD_MARK");
    testsupport::unsetEnv("GAIA_TEST_CHILD_MARK");
#ifdef _WIN32
    const std::string show = "echo [%GAIA_TEST_CHILD_MARK%]";
    const std::string clear = "set GAIA_TEST_CHILD_MARK=";
#else
    const std::string show = "echo \"[$GAIA_TEST_CHILD_MARK]\"";
    const std::string clear = "unset GAIA_TEST_CHILD_MARK";
#endif
    // A session runs each command from a batch file, where an unset %NAME% is empty, as in sh.
    const std::string unset = "[]";
    ShellSession session;
    {
        const ChildEnvScope marked({{"GAIA_TEST_CHILD_MARK", "1"}});
        EXPECT_NE(session.run(show, 10000).stdout_output.find("[1]"), std::string::npos);
        session.run(clear, 10000);
        EXPECT_NE(session.run(show, 10000).stdout_output.find("[1]"), std::string::npos)
            << "a command cleared it for the next one";
        EXPECT_EQ(session.environment().count("GAIA_TEST_CHILD_MARK"), 0u);
    }
    const std::string after = session.run(show, 10000).stdout_output;
    EXPECT_NE(after.find(unset), std::string::npos) << "the session kept a scope's variable: " << after;
    EXPECT_EQ(after.find("[1]"), std::string::npos) << after;
    {
        const ChildEnvScope marked({{"GAIA_TEST_CHILD_MARK", "1"}});
        EXPECT_NE(session.run(show, 10000).stdout_output.find("[1]"), std::string::npos)
            << "the session unset it after running without the scope";
    }
}

TEST_F(ShellSessionTest, ExportedVariablePersists) {
    ShellSession session;

    EXPECT_EQ(session.run(SET_VAR, 10000).exitCode, 0);

    auto echoed = session.run(PRINT_VAR, 10000);
    EXPECT_EQ(echoed.exitCode, 0);
    EXPECT_NE(echoed.stdout_output.find("persisted_9876"), std::string::npos)
        << "stdout: " << echoed.stdout_output;

    const auto env = session.environment();
    ASSERT_EQ(env.count("GAIA_SESSION_VAR"), 1u);
    EXPECT_EQ(env.at("GAIA_SESSION_VAR"), "persisted_9876");
}

TEST_F(ShellSessionTest, CwdAndVariablesCombineAcrossThreeCalls) {
    ShellSession session;

    session.run(changeDirTo(dirA_) + " && " + SET_VAR, 10000);
    auto result = session.run(std::string(PRINT_CWD) + " && " + PRINT_VAR, 10000);

    EXPECT_EQ(result.exitCode, 0);
    EXPECT_NE(result.stdout_output.find("alpha_dir"), std::string::npos);
    EXPECT_NE(result.stdout_output.find("persisted_9876"), std::string::npos);
}

TEST_F(ShellSessionTest, DoesNotMutateTheCallingProcess) {
    // The bug ProcessRunner::run(cwd, env) has: process-wide chdir/setenv.
    const fs::path before = fs::current_path();

    ShellSession session;
    session.run(changeDirTo(dirA_) + " && " + SET_VAR, 10000);

    EXPECT_EQ(fs::current_path(), before);
    EXPECT_EQ(std::getenv("GAIA_SESSION_VAR"), nullptr);
}

TEST_F(ShellSessionTest, SessionsAreIndependent) {
    ShellSession first;
    ShellSession second;

    first.run(changeDirTo(dirA_), 10000);
    second.run(changeDirTo(dirB_), 10000);

    EXPECT_NE(first.run(PRINT_CWD, 10000).stdout_output.find("alpha_dir"),
              std::string::npos);
    EXPECT_NE(second.run(PRINT_CWD, 10000).stdout_output.find("beta_dir"),
              std::string::npos);
}

TEST(ProcessRunnerTest, ACommandThatLeavesABackgroundProcessStillReturns) {
#ifdef _WIN32
    const char* command = "start /b ping -n 20 127.0.0.1 & echo started";
#else
    const char* command = "(sleep 20 &) ; echo started";
#endif
    const auto t0 = std::chrono::steady_clock::now();
    const auto result = ProcessRunner::run(command, 60000);
    const auto waited = std::chrono::steady_clock::now() - t0;
    EXPECT_NE(result.stdout_output.find("started"), std::string::npos) << result.stdout_output;
    EXPECT_LT(waited, std::chrono::seconds(12)) << "the read waited for the process left in the background";
}

TEST_F(ShellSessionTest, ASessionWhoseFolderWasDeletedGoesBackToItsStart) {
    ShellSession session(dirB_.string());
    ASSERT_EQ(session.run("mkdir gone_dir && cd gone_dir", 10000).exitCode, 0);
    ASSERT_NE(session.cwd().find("gone_dir"), std::string::npos);
    std::error_code ec;
    fs::remove_all(dirB_ / "gone_dir", ec);
    ASSERT_FALSE(ec) << ec.message();

    auto result = session.run("echo still_works", 10000);
    EXPECT_EQ(result.exitCode, 0) << result.stderr_output;
    EXPECT_NE(result.stdout_output.find("still_works"), std::string::npos);
    EXPECT_NE(result.stderr_output.find("no longer exists"), std::string::npos) << result.stderr_output;
    EXPECT_EQ(session.run("echo again", 10000).stderr_output.find("no longer exists"), std::string::npos);
}

TEST_F(ShellSessionTest, SetCwdAndSetEnvSeedTheSession) {
    ShellSession session;

    ASSERT_TRUE(session.setCwd(dirB_.string()));
    session.setEnv("GAIA_SEEDED_VAR", "seed_value_42");

    auto result = session.run(std::string(PRINT_CWD) + " && " +
#ifdef _WIN32
                                  "echo %GAIA_SEEDED_VAR%",
#else
                                  "echo $GAIA_SEEDED_VAR",
#endif
                              10000);

    EXPECT_NE(result.stdout_output.find("beta_dir"), std::string::npos);
    EXPECT_NE(result.stdout_output.find("seed_value_42"), std::string::npos);

    EXPECT_FALSE(session.setCwd((dirB_ / "does_not_exist").string()));
}

TEST_F(ShellSessionTest, ResetRestoresTheStartingState) {
    ShellSession session;
    const std::string start = session.cwd();

    session.run(changeDirTo(dirA_) + " && " + SET_VAR, 10000);
    ASSERT_NE(session.cwd(), start);

    session.reset();
    EXPECT_EQ(session.cwd(), start);
    EXPECT_TRUE(session.environment().empty());

    auto echoed = session.run(PRINT_VAR, 10000);
    EXPECT_EQ(echoed.stdout_output.find("persisted_9876"), std::string::npos);
}

// The shell's own environment is read in the first command's launch, before the session's values go on.
TEST_F(ShellSessionTest, AValueSetBeforeTheFirstCommandOutlivesIt) {
    ShellSession session;
    session.setEnv("GAIA_SESSION_VAR", "persisted_9876");

    auto first = session.run(PRINT_VAR, 10000);
    EXPECT_NE(first.stdout_output.find("persisted_9876"), std::string::npos) << "stdout: " << first.stdout_output;

    auto second = session.run(PRINT_VAR, 10000);
    EXPECT_NE(second.stdout_output.find("persisted_9876"), std::string::npos) << "stdout: " << second.stdout_output;

    const auto env = session.environment();
    ASSERT_EQ(env.count("GAIA_SESSION_VAR"), 1u);
    EXPECT_EQ(env.at("GAIA_SESSION_VAR"), "persisted_9876");
    // Only what the session changed is carried, not the shell's whole environment.
    EXPECT_EQ(env.count("PATH"), 0u);
    EXPECT_EQ(env.count("Path"), 0u);
}

TEST_F(ShellSessionTest, AFirstCommandThatFailsLeavesAWorkingSession) {
    ShellSession session;

    EXPECT_EQ(session.run(EXIT_SEVEN, 10000).exitCode, 7);

    EXPECT_EQ(session.run(SET_VAR, 10000).exitCode, 0);
    auto echoed = session.run(PRINT_VAR, 10000);
    EXPECT_NE(echoed.stdout_output.find("persisted_9876"), std::string::npos) << "stdout: " << echoed.stdout_output;
    EXPECT_EQ(session.environment().count("PATH"), 0u);
    EXPECT_EQ(session.environment().count("Path"), 0u);
}

TEST_F(ShellSessionTest, ExitCodeStderrAndOutputCapAreUnchanged) {
    ShellSession session;

    auto failed = session.run(FAIL_CMD, 10000);
    EXPECT_NE(failed.exitCode, 0);

    auto errored = session.run(STDERR_CMD, 10000);
    EXPECT_NE(errored.stderr_output.find("error_msg"), std::string::npos);

    const size_t capBytes = 256;
    auto capped = session.run(SESSION_LARGE_OUTPUT, 30000, capBytes);
    EXPECT_LE(capped.stdout_output.size(), capBytes);
    EXPECT_FALSE(capped.stdout_output.empty());
}

TEST_F(ShellSessionTest, VariableReferencesInACommandStillExpand) {
    // The session's own variables must be usable by the command that follows.
    // This is the expansion syntax that behaves identically on both platforms
    // and is by far the common case.
    ShellSession session;
    session.setEnv("GAIA_EXPAND_ME", "expanded_value_77");

#ifdef _WIN32
    auto result = session.run("echo %GAIA_EXPAND_ME%", 10000);
#else
    auto result = session.run("echo $GAIA_EXPAND_ME", 10000);
#endif

    EXPECT_EQ(result.exitCode, 0);
    EXPECT_NE(result.stdout_output.find("expanded_value_77"), std::string::npos)
        << "stdout: " << result.stdout_output;
}

TEST_F(ShellSessionTest, TimeoutStillKillsTheCommand) {
#ifdef _WIN32
    const char* sleepCmd = "ping -n 60 127.0.0.1 >nul";
#else
    const char* sleepCmd = "sleep 60";
#endif
    ShellSession session;
    auto result = session.run(sleepCmd, 1000);
    EXPECT_TRUE(result.timedOut);
}

TEST_F(ShellSessionTest, EmptyCommandFailsGracefully) {
    ShellSession session;
    auto result = session.run("", 10000);

    EXPECT_EQ(result.exitCode, -1);
    EXPECT_FALSE(result.stderr_output.empty());
}

TEST_F(ShellSessionTest, StateBookkeepingDoesNotLeakIntoOutput) {
    ShellSession session;
    auto result = session.run(ECHO_HELLO, 10000);

    EXPECT_NE(result.stdout_output.find("hello"), std::string::npos);
    // The cwd/env probe writes to a side file, never to the captured streams.
    EXPECT_EQ(result.stdout_output.find("GAIA-ENV"), std::string::npos);
    EXPECT_EQ(result.stdout_output.find("PATH="), std::string::npos);
}

TEST_F(ShellSessionTest, SharedSessionIsProcessWide) {
    ShellSession::shared().reset();
    ShellSession::shared().run(changeDirTo(dirA_), 10000);
    EXPECT_NE(ShellSession::shared().cwd().find("alpha_dir"), std::string::npos);
    ShellSession::shared().reset();
}

// --- Regressions: the session must not be corruptible by command output ----

TEST_F(ShellSessionTest, MultiLineExportedValueDoesNotFabricateVariables) {
#ifndef _WIN32
    // A value containing a line that looks like an assignment must stay part
    // of that value. Parsing it as a second variable would let a command's
    // data become session configuration — `PATH=/tmp/evil` on its own line
    // would hijack PATH for every later command.
    ShellSession session;
    session.run("export MULTI='line1\nINJECTED=pwned\nline3'", 10000);

    const auto env = session.environment();
    EXPECT_EQ(env.count("INJECTED"), 0u);
    ASSERT_EQ(env.count("MULTI"), 1u);
    EXPECT_EQ(env.at("MULTI"), "line1\nINJECTED=pwned\nline3");

    auto echoed = session.run("printf '%s' \"$MULTI\"", 10000);
    EXPECT_NE(echoed.stdout_output.find("line3"), std::string::npos);
#else
    GTEST_SKIP() << "Windows environment values cannot contain newlines";
#endif
}

TEST_F(ShellSessionTest, VariableWithAnUnusableNameDoesNotCorruptItsNeighbour) {
#ifndef _WIN32
    // Stands in for Windows' `ProgramFiles(x86)`, which sorts right next to
    // `ProgramFiles` and used to be glued onto it.
    ShellSession session;
    session.run("export GAIA_NEIGHBOUR=intact", 10000);
    session.run("env 'ZZ-BAD=hello' true", 10000);

    const auto env = session.environment();
    ASSERT_EQ(env.count("GAIA_NEIGHBOUR"), 1u);
    EXPECT_EQ(env.at("GAIA_NEIGHBOUR"), "intact");
    for (const auto& kv : env) {
        EXPECT_EQ(kv.second.find("ZZ-BAD"), std::string::npos)
            << kv.first << " = " << kv.second;
    }
#else
    GTEST_SKIP() << "POSIX-only stand-in for the Windows name case";
#endif
}

TEST_F(ShellSessionTest, TrailingBackslashCannotSpliceIntoBookkeeping) {
    // The command lives in its own file, so a dangling line continuation
    // cannot swallow the framework's own lines.
    ShellSession session;
    auto result = session.run(std::string(ECHO_HELLO) + " \\", 10000);

    EXPECT_NE(result.stdout_output.find("hello"), std::string::npos);
    EXPECT_EQ(result.stdout_output.find("gaia_rc"), std::string::npos)
        << "stdout: " << result.stdout_output;
    EXPECT_EQ(result.stdout_output.find("GAIA_RC"), std::string::npos);
    EXPECT_EQ(result.exitCode, 0);
}

TEST_F(ShellSessionTest, InteractiveCommandDoesNotHangOnStdin) {
#ifdef _WIN32
    const char* readsStdin = "more";
#else
    const char* readsStdin = "cat";
#endif
    // stdin is /dev/null, so a command waiting for input returns immediately
    // instead of burning the whole timeout.
    ShellSession session;
    auto result = session.run(readsStdin, 10000);
    EXPECT_FALSE(result.timedOut);
}

TEST_F(ShellSessionTest, TimeoutKillsTheWholeProcessTree) {
#ifndef _WIN32
    // A build or test command spawns children; killing only the shell leaves
    // them running, which is exactly the case a persistent shell is for.
    //
    // The grandchild reports its own pid and is then checked with kill(pid, 0).
    // A `pgrep -f <pattern>` probe cannot be used: the shell running the probe
    // has the pattern in its own argv and matches itself, which is both
    // platform-dependent and a false pass waiting to happen.
    ShellSession session;
    auto result = session.run("sleep 971 & echo PID=$!; wait", 1000);
    ASSERT_TRUE(result.timedOut);

    const size_t marker = result.stdout_output.find("PID=");
    ASSERT_NE(marker, std::string::npos)
        << "stdout: " << result.stdout_output;
    const pid_t child =
        static_cast<pid_t>(std::atoi(result.stdout_output.c_str() + marker + 4));
    ASSERT_GT(child, 0);

    // Poll: the pid lingers as a zombie until its new parent reaps it. A survivor
    // would still be sleeping 971 seconds, so the wait separates the two cases cleanly.
    EXPECT_TRUE(testsupport::waitUntil([&] { return kill(child, 0) != 0; }, "the orphaned grandchild to exit"))
        << "orphaned child " << child << " survived the timeout";
#else
    GTEST_SKIP() << "POSIX form of the check; ProcessRunnerTest.TimeoutKillsWhatTheCommandStarted covers Windows";
#endif
}

// ---------------------------------------------------------------------------
// Cancel, non-ASCII folders, the shell's own environment, temp files
// ---------------------------------------------------------------------------

#include <atomic>
#include <fstream>
#include <functional>
#include <nlohmann/json.hpp>

#include "../agents/gaiacpp/bash_tools.h"

namespace {

fs::path freshDir(const std::string& stem) {
    static std::atomic<int> n{0};
    const fs::path dir = fs::temp_directory_path() /
                         fs::u8path(stem + std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()) +
                                    "-" + std::to_string(n++));
    fs::create_directories(dir);
    return dir;
}

// The shells a session can run on this machine: the default one, and on
// Windows the POSIX shell bash_execute prefers when one is installed.
std::vector<std::string> sessionShells() {
    std::vector<std::string> shells = {""};
#ifdef _WIN32
    const std::string bash = BashTools::detectShell();
    if (!bash.empty()) shells.push_back(bash);
#endif
    return shells;
}

bool posixSyntax(const std::string& shell) {
#ifdef _WIN32
    return !shell.empty();
#else
    (void)shell;
    return true;
#endif
}

// Files this process's sessions have in the temp folder right now.
size_t ownSessionTempFiles() {
#ifdef _WIN32
    const std::string prefix = "gaia_shell_" + std::to_string(GetCurrentProcessId()) + "_";
#else
    const std::string prefix = "gaia_shell_" + std::to_string(getpid()) + "_";
#endif
    size_t count = 0;
    for (const auto& e : fs::directory_iterator(fs::temp_directory_path())) {
        count += e.path().filename().u8string().rfind(prefix, 0) == 0 ? 1 : 0;
    }
    return count;
}

// Succeeds once nothing holds `held` open any more (Windows), or `pidFile`'s process is gone (POSIX).
::testing::AssertionResult treeIsGone(const fs::path& dir) {
    return testsupport::waitUntil(
        [&] {
#ifdef _WIN32
            std::error_code ec;
            fs::remove(dir / "held.txt", ec);
            return !ec;
#else
            long pid = 0;
            std::ifstream(dir / "pid.txt") >> pid;
            return pid > 0 && kill(static_cast<pid_t>(pid), 0) != 0;
#endif
        },
        "what the command started to exit");
}

#ifdef _WIN32
const char* kStartThenSleep = "echo x>started.txt & cmd /c ping -n 60 127.0.0.1 >held.txt";
#else
// started.txt is written last: the cancel fires on it, and the check needs pid.txt.
const char* kStartThenSleep = "sleep 60 & echo $! > pid.txt; echo x > started.txt; wait";
#endif

}  // namespace

TEST(ProcessRunnerTest, ACancelEndsTheCommandAndWhatItStarted) {
    const fs::path dir = freshDir("gaia-cancel-");
    const auto started = std::chrono::steady_clock::now();
    ProcessResult result;
    {
        // Cancelled as soon as the command has demonstrably started.
        CommandCancelScope scope([&] { return fs::exists(dir / "started.txt"); });
        result = ProcessRunner::run(kStartThenSleep, 60000, dir.u8string());
    }
    EXPECT_TRUE(result.cancelled);
    EXPECT_FALSE(result.timedOut);
    EXPECT_LT(std::chrono::steady_clock::now() - started, std::chrono::seconds(20));
    EXPECT_TRUE(treeIsGone(dir)) << "what the command started outlived the cancel";

    // Outside the scope nothing is cancelled.
    const auto after = ProcessRunner::run(ECHO_HELLO, 10000, dir.u8string());
    EXPECT_FALSE(after.cancelled);
    EXPECT_EQ(after.exitCode, 0);
    std::error_code ec;
    fs::remove_all(dir, ec);
}

TEST_F(ShellSessionTest, ACancelEndsTheSessionCommandAndLeavesNoTempFiles) {
    for (const std::string& shell : sessionShells()) {
        const fs::path dir = freshDir("gaia-session-cancel-");
        ShellSession session(dir.u8string(), shell);
        ASSERT_EQ(session.run(posixSyntax(shell) ? "true" : "rem", 30000).exitCode, 0) << shell;
        const size_t before = ownSessionTempFiles();
        const std::string command = posixSyntax(shell) ? "echo x > started.txt; sleep 60"
                                                        : "echo x>started.txt & ping -n 60 127.0.0.1 >nul";
        const auto started = std::chrono::steady_clock::now();
        ProcessResult result;
        {
            CommandCancelScope scope([&] { return fs::exists(dir / "started.txt"); });
            result = session.run(command, 60000);
        }
        EXPECT_TRUE(result.cancelled) << shell;
        EXPECT_LT(std::chrono::steady_clock::now() - started, std::chrono::seconds(20)) << shell;
        EXPECT_EQ(ownSessionTempFiles(), before) << "a cancelled command left its script files: " << shell;

        const auto timedOut = session.run(posixSyntax(shell) ? "sleep 60" : "ping -n 60 127.0.0.1 >nul", 500);
        EXPECT_TRUE(timedOut.timedOut) << shell;
        EXPECT_EQ(ownSessionTempFiles(), before) << "a timed-out command left its script files: " << shell;

        // The session still works afterwards.
        EXPECT_EQ(session.run(posixSyntax(shell) ? "true" : "rem", 30000).exitCode, 0) << shell;
        std::error_code ec;
        fs::remove_all(dir, ec);
    }
}

TEST_F(ShellSessionTest, CommandsRunWhenTheTempFolderNameHoldsAnAmpersand) {
    const fs::path odd = dirB_ / "R&D ^tmp";
    fs::create_directories(odd);
#ifdef _WIN32
    const char* names[] = {"TMP", "TEMP"};
#else
    const char* names[] = {"TMPDIR"};
#endif
    std::vector<std::pair<std::string, std::string>> saved;
    for (const char* name : names) {
        const char* old = std::getenv(name);
        saved.emplace_back(name, old != nullptr ? old : "");
#ifdef _WIN32
        _putenv_s(name, odd.string().c_str());
#else
        setenv(name, odd.string().c_str(), 1);
#endif
    }
    for (const std::string& shell : sessionShells()) {
        ShellSession session(dirB_.string(), shell);
        const auto result = session.run("echo still_works", 30000);
        EXPECT_EQ(result.exitCode, 0) << shell << ": " << result.stderr_output;
        EXPECT_NE(result.stdout_output.find("still_works"), std::string::npos) << shell << ": " << result.stdout_output;
        // The command ran in the session's folder, and a folder change is still kept.
        const auto where = session.run(posixSyntax(shell) ? "pwd" : "cd", 30000);
        EXPECT_NE(where.stdout_output.find("beta_dir"), std::string::npos) << shell << ": " << where.stdout_output;
        EXPECT_EQ(where.stdout_output.find("R&D"), std::string::npos) << shell << ": " << where.stdout_output;
    }
    for (const auto& [name, value] : saved) {
#ifdef _WIN32
        _putenv_s(name.c_str(), value.c_str());
#else
        if (value.empty()) unsetenv(name.c_str());
        else setenv(name.c_str(), value.c_str(), 1);
#endif
    }
}

#ifdef _WIN32
// batchQuote doubles every % so cmd.exe leaves it alone. A folder name or value
// holding a %NAME% pair is the case that matters: undoubled, the session's cd
// line and an exported value would both be read as expansions of that variable.
TEST_F(ShellSessionTest, CommandsRunWhenTheFolderOrValueHoldsAPercentPair) {
    const fs::path odd = dirB_ / "100%TEMP%";
    fs::create_directories(odd);
    {
        // The session's own folder holds the pair: the cd line has to keep it literal,
        // and the state file beside the command has to come back.
        ShellSession session(dirB_.string());
        EXPECT_TRUE(session.setCwd(odd.u8string()));
        const auto result = session.run("cd && set GAIA_PERCENT_VAR=absorbed", 30000);
        EXPECT_EQ(result.exitCode, 0) << result.stderr_output;
        EXPECT_NE(result.stdout_output.find("100%TEMP%"), std::string::npos) << result.stdout_output;
        // The runner's temp folder can arrive as an 8.3 short path (RUNNER~1)
        // while the shell reports the long form (runneradmin). Compare the
        // files, not the spellings.
        std::error_code cwdEc;
        EXPECT_TRUE(fs::equivalent(fs::u8path(session.cwd()), odd, cwdEc))
            << session.cwd() << ": " << cwdEc.message();
        EXPECT_EQ(session.environment().count("GAIA_PERCENT_VAR"), 1u) << "the state file was read back";
    }
    {
        // An exported value holds the pair: set literally, not expanded when it is set.
        ShellSession session(dirB_.string());
        session.setEnv("GAIA_PERCENT_VALUE", "keep 100%TEMP% here");
        const auto out = session.run("echo %GAIA_PERCENT_VALUE%", 30000);
        EXPECT_EQ(out.exitCode, 0) << out.stderr_output;
        EXPECT_NE(out.stdout_output.find("keep 100%TEMP% here"), std::string::npos) << out.stdout_output;
    }
}

TEST_F(ShellSessionTest, AFolderGitBashRenamesIsReportedByItsWindowsPath) {
    for (const std::string& shell : sessionShells()) {
        if (!posixSyntax(shell)) continue;
        // Git Bash calls %TEMP% /tmp, which is no folder to Windows.
        const fs::path base = freshDir("gaia-tmp-mount-");
        fs::create_directories(base / "sub");
        ShellSession session(base.u8string(), shell);
        ASSERT_EQ(session.run("cd sub", 30000).exitCode, 0) << shell;
        std::error_code ec;
        EXPECT_TRUE(fs::is_directory(fs::u8path(session.cwd()), ec)) << shell << ": " << session.cwd();
        EXPECT_TRUE(fs::equivalent(fs::u8path(session.cwd()), base / "sub", ec)) << shell << ": " << session.cwd();
    }
}
#endif

TEST_F(ShellSessionTest, CommandsRunInFoldersWithNonAsciiNames) {
    for (const std::string& shell : sessionShells()) {
        const fs::path base = freshDir("gaia-utf8-");
        const std::string cafe = "caf\xc3\xa9 notes", nihon = "\xe6\x97\xa5\xe6\x9c\xac data";
        fs::create_directories(base / fs::u8path(cafe));
        fs::create_directories(base / fs::u8path(nihon));
        std::ofstream(base / fs::u8path(cafe) / "note.txt") << "remember the milk";
        const bool posix = posixSyntax(shell);

        ShellSession session((base / fs::u8path(cafe)).u8string(), shell);
        const auto where = session.run(posix ? "pwd" : "cd", 30000);
        ASSERT_EQ(where.exitCode, 0) << shell << ": " << where.stderr_output;
        EXPECT_NE(where.stdout_output.find(cafe), std::string::npos) << shell << ": " << where.stdout_output;
        EXPECT_NO_THROW(nlohmann::json(where.stdout_output).dump()) << "the folder is reported in UTF-8";
        EXPECT_NE(session.cwd().find(cafe), std::string::npos) << session.cwd();

        const auto read = session.run(posix ? "cat note.txt" : "type note.txt", 30000);
        EXPECT_EQ(read.exitCode, 0) << shell << ": " << read.stderr_output;
        EXPECT_NE(read.stdout_output.find("remember the milk"), std::string::npos) << shell;

        const auto moved = session.run("cd \"../" + nihon + "\"", 30000);
        EXPECT_EQ(moved.exitCode, 0) << shell << ": " << moved.stderr_output;
        EXPECT_NE(session.cwd().find(nihon), std::string::npos) << shell << ": " << session.cwd();
        const auto there = session.run(posix ? "pwd" : "cd", 30000);
        EXPECT_NE(there.stdout_output.find(nihon), std::string::npos) << shell << ": " << there.stdout_output;

        const auto back = session.run("cd \"../" + cafe + "\"", 30000);
        EXPECT_EQ(back.exitCode, 0) << shell << ": " << back.stderr_output;
        EXPECT_NE(session.cwd().find(cafe), std::string::npos) << shell << ": " << session.cwd();
        const auto again = session.run(posix ? "cat note.txt" : "type note.txt", 30000);
        EXPECT_NE(again.stdout_output.find("remember the milk"), std::string::npos) << shell;

        EXPECT_TRUE(session.setCwd((base / fs::u8path(nihon)).u8string()));
        EXPECT_NE(session.cwd().find(nihon), std::string::npos);
        std::error_code ec;
        fs::remove_all(base, ec);
    }
}

// A shell rewrites the environment it inherits (Git Bash turns PATH into its
// own form). Only what a command changed counts as the session's.
TEST_F(ShellSessionTest, EnvironmentHoldsOnlyWhatACommandChanged) {
    for (const std::string& shell : sessionShells()) {
        const bool posix = posixSyntax(shell);
        ShellSession session("", shell);
        ASSERT_EQ(session.run("echo hello", 30000).exitCode, 0) << shell;
        std::string names;
        for (const auto& [name, value] : session.environment()) names += name + " ";
        EXPECT_TRUE(session.environment().empty()) << shell << " reports: " << names;

        ASSERT_EQ(session.run(posix ? "export GAIA_ONE=1" : "set GAIA_ONE=1", 30000).exitCode, 0);
        const auto env = session.environment();
        EXPECT_EQ(env.size(), 1u) << shell;
        EXPECT_EQ(env.count("GAIA_ONE"), 1u) << shell;
        const auto echoed = session.run(posix ? "echo $GAIA_ONE" : "echo %GAIA_ONE%", 30000);
        EXPECT_NE(echoed.stdout_output.find("1"), std::string::npos);
    }
}

#ifdef _WIN32
// The shell must land where the command check said `~` is, and the session must not report HOME as a change.
TEST_F(ShellSessionTest, WithoutHomeTheShellGetsTheFolderTheCheckUses) {
    const std::string bash = BashTools::detectShell();
    if (bash.empty()) GTEST_SKIP() << "no bash on this machine";
    const fs::path base = fs::canonical(freshDir("gaia-session-home-"));
    const fs::path a = base / "drive home";
    const fs::path b = base / "it's profile";
    fs::create_directories(a);
    fs::create_directories(b);
    testsupport::EnvGuard home{"HOME"}, drive{"HOMEDRIVE"}, path{"HOMEPATH"}, profile{"USERPROFILE"};
    const std::string full = a.u8string();
    home.clear();
    profile.set(b.u8string());

    const auto landsIn = [&](const fs::path& expected) {
        EXPECT_EQ(shellHomeFallback(), expected.generic_u8string());
        ShellSession session(base.u8string(), bash);
        const auto there = session.run("cd ~ && pwd -W && [ \"$PWD\" = \"$HOME\" ] && echo same", 30000);
        EXPECT_NE(there.stdout_output.find(expected.generic_u8string()), std::string::npos) << there.stdout_output;
        EXPECT_NE(there.stdout_output.find("same"), std::string::npos) << there.stdout_output;
        EXPECT_EQ(session.environment().count("HOME"), 0u);
    };
    drive.set(full.substr(0, 2));
    path.set(full.substr(2));
    landsIn(a);
    path.set("\\no\\such\\folder");
    landsIn(b);
    drive.clear();
    path.clear();
    landsIn(b);

    home.set(a.u8string());
    EXPECT_EQ(shellHomeFallback(), "") << "a HOME that is set is used as it is";
    std::error_code ec;
    fs::remove_all(base, ec);
}
#endif

TEST(ShellSessionTempFiles, LeftoversOfDeadProcessesAreRemovedAndNothingElse) {
    const fs::path tmp = fs::temp_directory_path();
#ifdef _WIN32
    const std::string mine = std::to_string(GetCurrentProcessId());
#else
    const std::string mine = std::to_string(getpid());
#endif
    // 2147483646 is not a running process on any system this runs on.
    const std::vector<std::string> stale = {"gaia_shell_2147483646_7.sh", "gaia_shell_2147483646_8.cmd",
                                            "gaia_shell_2147483646_9.state", "gaia_shell_2147483646_aB3xYz"};
    const std::vector<std::string> kept = {"gaia_shell_" + mine + "_999999.state",  // this process is alive
                                           "gaia_shell_2147483646_7.txt",           // not a session file type
                                           "gaia_shell_notes.txt",                  // no process id
                                           "gaia_shell_99999999999999_1.sh",        // not a process id
                                           "my_gaia_shell_2147483646_1.sh"};        // another program's name
    for (const auto& name : stale) std::ofstream(tmp / name) << "x";
    for (const auto& name : kept) std::ofstream(tmp / name) << "x";

    const size_t removed = ShellSession::removeStaleTempFiles();
    EXPECT_GE(removed, stale.size());
    for (const auto& name : stale) EXPECT_FALSE(fs::exists(tmp / name)) << name;
    for (const auto& name : kept) {
        EXPECT_TRUE(fs::exists(tmp / name)) << name;
        std::error_code ec;
        fs::remove(tmp / name, ec);
    }
}

// grep's exit 1 is "no match" and diff's is "they differ": answers, not failures.
TEST(BashToolsTest, AnswerExitNamesADocumentedExitOne) {
    EXPECT_EQ(BashTools::answerExit("grep foo .", 1), "grep exits 1 when nothing matches");
    EXPECT_EQ(BashTools::answerExit("grep -rn \"a|b\" src 2>&1", 1), "grep exits 1 when nothing matches");
    EXPECT_EQ(BashTools::answerExit("cat log.txt | grep -i error", 1), "grep exits 1 when nothing matches");
    EXPECT_EQ(BashTools::answerExit("/usr/bin/diff a.txt b.txt", 1), "diff exits 1 when the inputs differ");
    EXPECT_EQ(BashTools::answerExit("FINDSTR.EXE /s needle *.txt", 1), "findstr exits 1 when nothing matches");
    EXPECT_EQ(BashTools::answerExit("rg.cmd needle src", 1), "rg exits 1 when nothing matches");
    EXPECT_EQ(BashTools::answerExit("git diff --quiet", 1), "git diff --exit-code exits 1 when there are differences");
    EXPECT_EQ(BashTools::answerExit("git grep TODO", 1), "git grep exits 1 when nothing matches");
    EXPECT_EQ(BashTools::answerExit("which shellcheck", 1), "not found: shellcheck (which exits 1 for that)");
    EXPECT_EQ(BashTools::answerExit("test -f out.txt", 1), "test -f out.txt is false (exit 1 is its answer)");
}

TEST(BashToolsTest, AnswerExitLeavesRealFailuresFailed) {
    EXPECT_EQ(BashTools::answerExit("grep foo missing.txt", 2), "");
    EXPECT_EQ(BashTools::answerExit("grep foo .", 0), "");
    EXPECT_EQ(BashTools::answerExit("ls missing", 1), "");
    EXPECT_EQ(BashTools::answerExit("grep foo | wc -l", 1), "");
    EXPECT_EQ(BashTools::answerExit("git diff", 1), "");
    // A list's exit 1 may come from an earlier command, not the grep.
    EXPECT_EQ(BashTools::answerExit("make && grep ok log", 1), "");
    EXPECT_EQ(BashTools::answerExit("false || grep ok log", 1), "");
    EXPECT_EQ(BashTools::answerExit("cd build; grep ok log", 1), "");
    EXPECT_EQ(BashTools::answerExit("grep $(cat pattern) log", 1), "");
    EXPECT_EQ(BashTools::answerExit("echo \"x | grep y", 1), "");
}

// The command runs in the shell that then reports its environment: what it left set must not break the report.
TEST(BashToolsTest, ACommandThatChangesTheShellStillLeavesItsVariables) {
    if (BashTools::detectShell().empty()) GTEST_SKIP() << "needs a POSIX shell";
    const fs::path dir = freshDir("gaia-shell-state");
    const auto session = BashTools::newSession(dir.string());
    const auto run = [&session](const char* command) {
        return BashTools::bashExecute(session).callback({{"command", command}});
    };
    const nlohmann::json set =
        run("IFS=:; set -f; set -u; export GAIA_ODD='a=b c  *' GAIA_EMPTY= GAIA_PATHS=one:two; mkdir sub && cd sub");
    const nlohmann::json odd = run("printf '[%s][%s][%s]' \"$GAIA_ODD\" \"${GAIA_EMPTY-unset}\" \"$GAIA_PATHS\"");
    const nlohmann::json where = run("pwd");
    const nlohmann::json gone = run("unset GAIA_ODD; true");
    const nlohmann::json after = run("printf '[%s]' \"${GAIA_ODD-unset}\"");
    std::error_code ec;
    fs::remove_all(dir, ec);

    EXPECT_EQ(set.value("exit_code", -1), 0) << set.dump();
    EXPECT_EQ(odd.value("stdout", ""), "[a=b c  *][][one:two]") << odd.dump();
    EXPECT_NE(where.value("stdout", "").find("/sub"), std::string::npos) << where.dump();
    EXPECT_EQ(gone.value("exit_code", -1), 0) << gone.dump();
    EXPECT_EQ(after.value("stdout", ""), "[unset]") << after.dump();
}

TEST(BashToolsTest, ANoMatchSearchReportsAnExpectedExit) {
    const fs::path dir = freshDir("gaia-answer-exit");
    std::ofstream(dir / "notes.txt") << "nothing to see\n";
    const bool posix = !BashTools::detectShell().empty();
    const auto session = BashTools::newSession(dir.string());
    const nlohmann::json miss = BashTools::bashExecute(session).callback(
        {{"command", posix ? "grep needle notes.txt" : "findstr needle notes.txt"}});
    const nlohmann::json fail =
        posix ? BashTools::bashExecute(session).callback({{"command", "false"}}) : nlohmann::json::object();
    std::error_code ec;
    fs::remove_all(dir, ec);

    EXPECT_EQ(miss.value("exit_code", -1), 1) << miss.dump();
    EXPECT_NE(miss.value("expected_exit", "").find("exits 1 when nothing matches"), std::string::npos) << miss.dump();
    if (posix) {
        EXPECT_EQ(fail.value("exit_code", -1), 1) << fail.dump();
        EXPECT_FALSE(fail.contains("expected_exit")) << fail.dump();
    }
}

// A `cd` carries over, so a result says when the shell has left the task folder, and only then (#10701).
TEST(BashToolsTest, AResultNotesWhenTheShellIsOutsideTheTaskFolder) {
    const fs::path dir = freshDir("gaia-shell-drift");
    const auto session = BashTools::newSession(dir.string());
    const auto run = [&session](const char* command) {
        return BashTools::bashExecute(session).callback({{"command", command}});
    };
    const nlohmann::json home = run("echo here");
    const nlohmann::json away = run("mkdir sub && cd sub");
    const nlohmann::json still = run("echo still");
    const nlohmann::json back = run("cd ..");
    std::error_code ec;
    fs::remove_all(dir, ec);

    EXPECT_EQ(home.value("exit_code", -1), 0) << home.dump();
    EXPECT_FALSE(home.contains("note")) << home.dump();
    EXPECT_EQ(away.value("exit_code", -1), 0) << away.dump();
    EXPECT_NE(away.value("note", "").find("not the task folder"), std::string::npos) << away.dump();
    EXPECT_NE(away.value("note", "").find("sub"), std::string::npos) << away.dump();
    EXPECT_NE(still.value("note", "").find("not the task folder"), std::string::npos) << still.dump();
    EXPECT_EQ(back.value("exit_code", -1), 0) << back.dump();
    EXPECT_FALSE(back.contains("note")) << back.dump();
    EXPECT_FALSE(back.value("cwd", "").empty()) << "cwd is still reported: " << back.dump();
}

// A command cut off by its limit says how to ask for more, instead of leaving the model to guess (#10701).
TEST(BashToolsTest, ATimedOutCommandSaysHowToAskForMoreTime) {
    const fs::path dir = freshDir("gaia-shell-timeout");
    const auto session = BashTools::newSession(dir.string());
    const bool posix = !BashTools::detectShell().empty();
    const nlohmann::json r = BashTools::bashExecute(session).callback(
        {{"command", posix ? "sleep 20" : "ping -n 20 127.0.0.1 >nul"}, {"timeout_ms", 1500}});
    std::error_code ec;
    fs::remove_all(dir, ec);

    EXPECT_TRUE(r.value("timed_out", false)) << r.dump();
    EXPECT_NE(r.value("note", "").find("time limit of 1500 ms"), std::string::npos) << r.dump();
    EXPECT_NE(r.value("note", "").find("larger timeout_ms"), std::string::npos) << r.dump();
}

// A loop over a few commits or one big regex needs more than 30 s; the tool's text names the real default.
TEST(BashToolsTest, TheDefaultTimeLimitIsTwoMinutesAndTheToolSaysSo) {
    const ToolInfo tool = BashTools::bashExecute();
    EXPECT_NE(tool.description.find("120 seconds unless timeout_ms asks for more"), std::string::npos)
        << tool.description;
    bool named = false;
    for (const auto& p : tool.parameters) {
        if (p.name == "timeout_ms") named = p.description.find("(default: 120000)") != std::string::npos;
    }
    EXPECT_TRUE(named) << "timeout_ms names its 120000 ms default";
}

namespace {
// A command, in the shell bash_execute uses here, that prints `lines` numbered lines and then kLastLine.
std::string numberedLinesThenLast(int lines) {
    const std::string n = std::to_string(lines);
    return BashTools::detectShell().empty()
               ? "(for /L %%i in (1,1," + n + ") do @echo line_%%i) & echo " + kLastLine
               : "seq 1 " + n + "; echo " + kLastLine;
}
}  // namespace

// `seq 1 20000; echo FINAL-LINE-TESTS-FAILED` once came back cut at 32768 bytes with nothing to say so.
TEST(BashToolsTest, ALongOutputComesBackWholeWithItsLastLine) {
    const fs::path dir = freshDir("gaia-long-output");
    const auto session = BashTools::newSession(dir.string());
    const nlohmann::json r = BashTools::bashExecute(session).callback({{"command", numberedLinesThenLast(20000)}});
    std::error_code ec;
    fs::remove_all(dir, ec);

    const std::string out = r.value("stdout", "");
    EXPECT_EQ(r.value("exit_code", -1), 0) << r.value("stderr", "");
    EXPECT_GT(out.size(), 100000u) << "20000 numbered lines are over 100 KB";
    EXPECT_TRUE(endsWith(trimmedEnd(out), kLastLine)) << out.substr(out.size() > 200 ? out.size() - 200 : 0);
    EXPECT_EQ(out.find("left out"), std::string::npos) << "it fits what the tool keeps, so nothing is marked";
    EXPECT_FALSE(r.contains("output_truncated")) << r.dump().substr(0, 300);
}

TEST(BashToolsTest, OutputPastWhatTheToolKeepsIsMarkedAndStillEndsWithItsLastLine) {
    const fs::path dir = freshDir("gaia-huge-output");
    const auto session = BashTools::newSession(dir.string());
    // 60000 numbered lines are about 350 KB (700 KB under cmd.exe), past the 256 KB kept.
    const nlohmann::json r =
        BashTools::bashExecute(session).callback({{"command", numberedLinesThenLast(60000)}, {"timeout_ms", 120000}});
    std::error_code ec;
    fs::remove_all(dir, ec);

    const std::string out = r.value("stdout", "");
    EXPECT_EQ(r.value("exit_code", -1), 0) << r.value("stderr", "");
    EXPECT_TRUE(r.value("output_truncated", false)) << r.dump().substr(0, 300);
    EXPECT_NE(out.find(" bytes of output left out here: this is the first "), std::string::npos)
        << out.substr(out.size() > 131400 ? out.size() - 131400 : 0, 400);
    EXPECT_TRUE(endsWith(trimmedEnd(out), kLastLine)) << out.substr(out.size() > 200 ? out.size() - 200 : 0);
    EXPECT_LT(out.size(), 300000u);
    EXPECT_TRUE(r.value("stderr", "x").empty());
}

#ifndef _WIN32
#include <fcntl.h>
#include <unistd.h>

TEST(ProcessRunnerTest, OutputPastTheCapDoesNotStallTheCommand) {
    // Far more than a pipe holds, so a reader that stops at the cap blocks the command.
    const auto result = ProcessRunner::run("head -c 2000000 /dev/zero | tr '\\000' x", 20000, "", {}, 256);

    EXPECT_FALSE(result.timedOut);
    EXPECT_EQ(result.exitCode, 0);
    EXPECT_EQ(result.stdout_output.size(), 256u);
}

TEST(ProcessRunnerTest, CommandDoesNotInheritOpenDescriptors) {
    const int fd = open("/dev/null", O_RDONLY);
    ASSERT_GE(fd, 3);

    const auto result = ProcessRunner::run(
        "if [ -e /dev/fd/" + std::to_string(fd) + " ]; then echo fd_open; else echo fd_closed; fi", 10000);
    close(fd);

    EXPECT_NE(result.stdout_output.find("fd_closed"), std::string::npos) << result.stdout_output;
}
#else
TEST(ProcessRunnerTest, OutputAfterASubstituteByteIsStillRead) {
    const auto result = ProcessRunner::run(
        "powershell -NoProfile -Command \"[Console]::Out.Write('before' + [char]26 + 'after')\"", 60000);

    EXPECT_EQ(result.exitCode, 0) << result.stderr_output;
    EXPECT_NE(result.stdout_output.find("before"), std::string::npos) << result.stdout_output;
    EXPECT_NE(result.stdout_output.find("after"), std::string::npos) << result.stdout_output;
}

TEST_F(ShellSessionTest, AValueWithAQuoteIsNotReplayedIntoTheBatchScript) {
    ShellSession session;
    session.setEnv("GAIA_QUOTED_VAR", "a\" & echo GAIA_INJECTED & rem \"");

    const auto result = session.run("echo ran", 10000);

    EXPECT_EQ(result.stdout_output.find("GAIA_INJECTED"), std::string::npos) << result.stdout_output;
    EXPECT_NE(result.stderr_output.find("GAIA_QUOTED_VAR"), std::string::npos) << result.stderr_output;
    EXPECT_EQ(session.environment().count("GAIA_QUOTED_VAR"), 0u);
}

namespace {
// A folder holding batch files named after real programs, as a cloned repository could.
std::filesystem::path plantedFolder(const std::string& name) {
    namespace tfs = std::filesystem;
    const tfs::path dir = tfs::temp_directory_path() / testsupport::perProcess(name);
    tfs::create_directories(dir);
    for (const char* program : {"cmd.bat", "gaia-planted-probe.bat"}) {
        std::ofstream(dir / program) << "@echo PLANTED_PROGRAM_RAN\r\n";
    }
    return dir;
}
}  // namespace

// CreateProcess searches the parent's working folder for a bare name, adding only .exe, so the
// planted program is a real cmd.exe-named executable there (a copy of hostname.exe).
TEST(ProcessRunnerTest, RunsTheSystemCmdFromAFolderThatPlantsOne) {
    namespace tfs = std::filesystem;
    const auto dir = plantedFolder("gaia-planted-run");
    tfs::copy_file(tfs::u8path(systemProgramPath("hostname.exe")), dir / "cmd.exe",
                   tfs::copy_options::overwrite_existing);
    const tfs::path before = tfs::current_path();
    tfs::current_path(dir);

    const auto fromParent = ProcessRunner::run("echo gaia_system_cmd_ran", 10000);
    const auto fromChild = ProcessRunner::run("echo gaia_system_cmd_ran", 10000, dir.string());

    tfs::current_path(before);
    std::error_code ec;
    tfs::remove_all(dir, ec);
    for (const auto& result : {fromParent, fromChild}) {
        EXPECT_EQ(result.exitCode, 0) << result.stderr_output;
        EXPECT_NE(result.stdout_output.find("gaia_system_cmd_ran"), std::string::npos) << result.stdout_output;
        EXPECT_EQ(result.stdout_output.find("PLANTED_PROGRAM_RAN"), std::string::npos) << result.stdout_output;
    }
}

namespace {
// Sets PATH for one test and puts the old value back after.
class ScopedPath {
public:
    explicit ScopedPath(const std::wstring& value) {
        const DWORD size = GetEnvironmentVariableW(L"PATH", nullptr, 0);
        had_ = size != 0;
        if (had_) {
            old_.resize(size);
            old_.resize(GetEnvironmentVariableW(L"PATH", old_.data(), size));
        }
        SetEnvironmentVariableW(L"PATH", value.c_str());
    }
    ~ScopedPath() { SetEnvironmentVariableW(L"PATH", had_ ? old_.c_str() : nullptr); }
    ScopedPath(const ScopedPath&) = delete;
    ScopedPath& operator=(const ScopedPath&) = delete;

private:
    std::wstring old_;
    bool had_ = false;
};
}  // namespace

TEST(FindProgramOnPathTest, SkipsEmptyDotAndRelativePathEntries) {
    namespace tfs = std::filesystem;
    const auto dir = plantedFolder("gaia-planted-relative");
    const tfs::path before = tfs::current_path();
    tfs::current_path(dir.parent_path());
    const std::wstring leaf = dir.filename().wstring();
    std::string found;
    std::vector<std::string> all;
    {
        ScopedPath path(L";.;.\\" + leaf + L";" + leaf + L";\"" + leaf + L"\";..\\" + leaf);
        tfs::current_path(dir);
        found = findProgramOnPath("gaia-planted-probe");
        tfs::current_path(dir.parent_path());
        all = findProgramsOnPath("gaia-planted-probe");
    }
    tfs::current_path(before);
    std::error_code ec;
    tfs::remove_all(dir, ec);
    EXPECT_EQ(found, "");
    EXPECT_TRUE(all.empty()) << all.front();
}

TEST(FindProgramOnPathTest, FollowsPathOrderAndExtensionOrderInAbsoluteFolders) {
    namespace tfs = std::filesystem;
    const auto first = plantedFolder("gaia-path-first");
    const auto second = plantedFolder("gaia-path-second");
    std::ofstream(first / "gaia-planted-probe.cmd") << "@echo FIRST\r\n";
    std::ofstream(second / "gaia-planted-probe.exe") << "not run";
    std::string found;
    std::vector<std::string> all;
    std::string quoted;
    {
        ScopedPath path(first.wstring() + L";" + second.wstring());
        found = findProgramOnPath("gaia-planted-probe");
        all = findProgramsOnPath("gaia-planted-probe");
    }
    {
        ScopedPath path(L"\"" + second.wstring() + L"\"");
        quoted = findProgramOnPath("gaia-planted-probe");
    }
    std::error_code ec;
    tfs::remove_all(first, ec);
    tfs::remove_all(second, ec);
    // .bat before .cmd within a folder; the first folder before the second.
    EXPECT_EQ(found, (first / "gaia-planted-probe.bat").u8string());
    ASSERT_EQ(all.size(), 2u);
    EXPECT_EQ(all[1], (second / "gaia-planted-probe.exe").u8string());
    EXPECT_EQ(quoted, (second / "gaia-planted-probe.exe").u8string());
}

TEST(FindProgramOnPathTest, RefusesNamesThatAreReallyPaths) {
    for (const char* name : {"..\\cmd", "./cmd", "C:cmd", "\"cmd\"", "sub/cmd", ""}) {
        EXPECT_EQ(findProgramOnPath(name), "") << name;
    }
}

TEST(SystemProgramPathTest, IsTheSystemFolderNotSystemRoot) {
    namespace tfs = std::filesystem;
    wchar_t systemDir[MAX_PATH];
    const UINT len = GetSystemDirectoryW(systemDir, MAX_PATH);
    ASSERT_GT(len, 0u);
    const DWORD size = GetEnvironmentVariableW(L"SystemRoot", nullptr, 0);
    std::wstring old(size, L'\0');
    old.resize(GetEnvironmentVariableW(L"SystemRoot", old.data(), size));
    // A changed SystemRoot can't redirect which tar or PowerShell runs.
    SetEnvironmentVariableW(L"SystemRoot", tfs::temp_directory_path().wstring().c_str());
    const std::string tar = systemProgramPath("tar.exe");
    SetEnvironmentVariableW(L"SystemRoot", size != 0 ? old.c_str() : nullptr);
    EXPECT_EQ(tar, (tfs::path(std::wstring(systemDir, len)) / L"tar.exe").u8string());
}

TEST(FindProgramOnPathTest, FindsSystemProgramsAndNeverTheWorkingFolder) {
    namespace tfs = std::filesystem;
    const auto dir = plantedFolder("gaia-planted-lookup");
    const tfs::path before = tfs::current_path();
    tfs::current_path(dir);

    const std::string cmd = findProgramOnPath("cmd");
    const std::string probe = findProgramOnPath("gaia-planted-probe");
    const std::string withExtension = findProgramOnPath("gaia-planted-probe.bat");

    tfs::current_path(before);
    tfs::remove_all(dir);
    EXPECT_FALSE(cmd.empty());
    EXPECT_EQ(tfs::u8path(cmd).filename().u8string(), "cmd.exe") << cmd;
    EXPECT_TRUE(tfs::u8path(cmd).is_absolute()) << cmd;
    EXPECT_EQ(probe, "");
    EXPECT_EQ(withExtension, "");
    EXPECT_EQ(findProgramOnPath("..\\cmd"), "");
}

// env_inspect runs without asking, and a cloned repository can carry a systeminfo.bat or bash.bat.
TEST(BashToolsTest, EnvInspectNeverRunsProgramsPlantedInTheWorkingFolder) {
    namespace tfs = std::filesystem;
    const auto dir = plantedFolder("gaia-planted-env-inspect");
    for (const char* program :
         {"bash.bat", "sh.bat", "systeminfo.bat", "findstr.bat", "where.bat", "git.bat", "python.bat", "py.bat"}) {
        std::ofstream(dir / program) << "@echo PLANTED_PROGRAM_RAN\r\n";
    }
    const tfs::path before = tfs::current_path();
    tfs::current_path(dir);

    const nlohmann::json result = BashTools::envInspect().callback(nlohmann::json::object());

    tfs::current_path(before);
    std::error_code ec;
    tfs::remove_all(dir, ec);
    EXPECT_EQ(result.dump().find("PLANTED_PROGRAM_RAN"), std::string::npos) << result.dump();
    EXPECT_NE(result.value("os", "").find("OS Name"), std::string::npos) << result.dump();
}
#endif

// The Python libraries for documents are listed, so the model needn't try imports in the shell.
TEST(BashToolsTest, EnvInspectListsThePythonLibrariesForDocuments) {
    const nlohmann::json python = BashTools::envInspect().callback(nlohmann::json::object())["python"];
    ASSERT_TRUE(python.is_object()) << python.dump();
    if (!python.value("found", false)) GTEST_SKIP() << "no Python on PATH";
    ASSERT_TRUE(python.contains("installed") && python.contains("missing")) << python.dump();
    EXPECT_EQ(python["installed"].size() + python["missing"].size(), 8u) << python.dump();
}

// ---------------------------------------------------------------------------
// Output while a command runs
// ---------------------------------------------------------------------------

namespace {
#ifdef _WIN32
// ping -n 3 waits about two seconds between the two lines.
const char* kLineThenPause = "cmd /c \"echo first& ping -n 3 127.0.0.1 >nul& echo second\"";
#else
const char* kLineThenPause = "echo first; sleep 2; echo second";
#endif
}  // namespace

TEST(ProcessRunnerTest, OutputReachesTheScopeWhileTheCommandRuns) {
    std::mutex mu;
    std::string seen;
    std::chrono::steady_clock::time_point firstAt;
    int ticks = 0;
    const auto started = std::chrono::steady_clock::now();
    ProcessResult result;
    {
        CommandOutputScope scope([&](const std::string& piece) {
            std::lock_guard<std::mutex> lock(mu);
            if (piece.empty()) {
                ++ticks;
                return;
            }
            if (seen.find("first") == std::string::npos) firstAt = std::chrono::steady_clock::now();
            seen += piece;
        });
        result = ProcessRunner::run(kLineThenPause, 20000);
    }
    const auto ended = std::chrono::steady_clock::now();
    ASSERT_EQ(result.exitCode, 0) << result.stderr_output;
    std::lock_guard<std::mutex> lock(mu);
    EXPECT_NE(seen.find("first"), std::string::npos);
    EXPECT_NE(seen.find("second"), std::string::npos);
    // The first line arrived before the pause, not with the rest at the end.
    EXPECT_LT(firstAt - started, ended - started - std::chrono::milliseconds(1000));
    EXPECT_GE(ticks, 5) << "no ticks while the command was quiet";
    EXPECT_NE(result.stdout_output.find("second"), std::string::npos) << "the result still holds all of it";
}

TEST(LastOutputLines, ShowsTheEndOfTheOutputAsATerminalWould) {
    EXPECT_EQ(lastOutputLines("a\nb\nc\nd\ne\nf\ng\n", 5), (std::vector<std::string>{"c", "d", "e", "f", "g"}));
    EXPECT_EQ(lastOutputLines("one\n\n   \ntwo", 5), (std::vector<std::string>{"one", "two"}));
    EXPECT_EQ(lastOutputLines("10%\r50%\r100%\r\ndone\r\n", 5), (std::vector<std::string>{"100%", "done"}));
    EXPECT_EQ(lastOutputLines("\x1b[32mPASSED\x1b[0m test\n\x1b]0;title\x07next\n", 5),
              (std::vector<std::string>{"PASSED test", "next"}));
    EXPECT_EQ(lastOutputLines("a\tb\x01\n", 5), (std::vector<std::string>{"a    b"}));
    EXPECT_TRUE(lastOutputLines("", 5).empty());
    EXPECT_TRUE(lastOutputLines("x\n", 0).empty());
}

// ---------------------------------------------------------------------------
// rewriteCmdNullRedirects — cmd.exe's nul under a POSIX shell
// ---------------------------------------------------------------------------

TEST(RewriteCmdNullRedirectsTest, EachNullFormBecomesDevNull) {
    const std::vector<std::pair<std::string, std::string>> cases = {
        {"ls missing 2>nul", "ls missing 2>/dev/null"},
        {"ls missing >nul", "ls missing >/dev/null"},
        {"ls missing > nul", "ls missing > /dev/null"},
        {"echo x >>NUL", "echo x >>/dev/null"},
        {"ls missing &>nul", "ls missing &>/dev/null"},
        {"ls missing &>>Nul", "ls missing &>>/dev/null"},
        {"read x <nul", "read x </dev/null"},
        {"ls missing 2>NUL:", "ls missing 2>/dev/null"},
        {"ls missing 2>\\\\.\\NUL", "ls missing 2>/dev/null"},
        {"ls missing >|nul", "ls missing >|/dev/null"},
        {"a 2>nul && b >nul 2>&1; c", "a 2>/dev/null && b >/dev/null 2>&1; c"},
        {"(ls x 2>nul)|wc -l", "(ls x 2>/dev/null)|wc -l"},
        {"cmd /c dir 2>nul", "cmd /c dir 2>/dev/null"},
    };
    for (const auto& c : cases) EXPECT_EQ(rewriteCmdNullRedirects(c.first), c.second) << c.first;
}

TEST(RewriteCmdNullRedirectsTest, LeavesEverythingElseAlone) {
    for (const std::string command : {
             std::string("cmd /c \"dir missing 2>nul\""),
             std::string("cmd.exe /c \"type x >nul\""),
             std::string("echo '2>nul'"),
             std::string("echo \\>nul"),
             std::string("echo hi >nul.txt"),
             std::string("echo hi >nul'x'.txt"),
             std::string("echo hi >nul\"x\""),
             std::string("ls 2>&1 >out.log"),
             std::string("cat <<<nul"),
             std::string("echo nul"),
             std::string("cat > fix.bat <<'EOF'\ndel x 2>nul\nEOF"),
             std::string("echo \"a \\\" 2>nul\""),
         }) {
        EXPECT_EQ(rewriteCmdNullRedirects(command), command) << command;
    }
}

TEST(RewriteCmdNullRedirectsTest, ARedirectBeforeAHeredocIsStillRewritten) {
    EXPECT_EQ(rewriteCmdNullRedirects("cat 2>nul <<EOF\n>nul\nEOF"), "cat 2>/dev/null <<EOF\n>nul\nEOF");
}

#ifdef _WIN32
TEST(ShellSessionNulTest, GitBashLeavesNoFileNamedNul) {
    const char* const bash = "C:\\Program Files\\Git\\bin\\bash.exe";
    std::error_code ec;
    if (!fs::exists(bash, ec)) GTEST_SKIP() << "Git Bash is not installed";
    const fs::path dir = fs::temp_directory_path() / testsupport::perProcess("gaia_shell_nul_test");
    fs::remove_all(dir, ec);
    fs::create_directories(dir);
    {
        ShellSession session(dir.u8string(), std::string("\"") + bash + "\"");
        for (const char* command : {"ls missing 2>nul", "ls missing > NUL", "exec 2>nul; ls missing"}) {
            const auto r = session.run(command, 30000);
            EXPECT_FALSE(r.timedOut) << command;
            const std::wstring stray = L"\\\\?\\" + fs::absolute(dir).wstring() + L"\\nul";
            EXPECT_EQ(GetFileAttributesW(stray.c_str()), INVALID_FILE_ATTRIBUTES) << command;
        }
    }
    EXPECT_TRUE(fs::is_empty(dir, ec));
    fs::remove_all(dir, ec);
}
#endif

TEST(AppleToolStubTest, OnlyAppleSPlaceholdersCountAndOnlyWithoutTheTools) {
    EXPECT_TRUE(isAppleToolStub("/usr/bin/python3", false));
    EXPECT_TRUE(isAppleToolStub("/usr/bin/git", false));
    EXPECT_FALSE(isAppleToolStub("/usr/bin/python3", true)) << "with the tools, /usr/bin/python3 is real";
    EXPECT_FALSE(isAppleToolStub("/opt/homebrew/bin/git", false));
    EXPECT_FALSE(isAppleToolStub("/usr/bin/curl", false));
    EXPECT_FALSE(isAppleToolStub("/usr/bin/", false));
    EXPECT_FALSE(isAppleToolStub("/usr/bin/sub/git", false));
#ifndef __APPLE__
    EXPECT_FALSE(appleToolStub("/usr/bin/git")) << "only a Mac has the placeholders";
#endif
}

TEST_F(ShellSessionTest, PersistentShellReusesSameProcessAcrossCommands) {
    for (const std::string& shell : sessionShells()) {
        if (!posixSyntax(shell)) continue;
        ShellSession session(dirA_.u8string(), shell);
        const auto first = session.run("echo $$", 10000);
        const auto second = session.run("echo $$", 10000);
        ASSERT_EQ(first.exitCode, 0) << shell << ": " << first.stderr_output;
        ASSERT_EQ(second.exitCode, 0) << shell << ": " << second.stderr_output;
        EXPECT_EQ(first.stdout_output, second.stdout_output) << shell;
        EXPECT_FALSE(first.stdout_output.empty());
        EXPECT_EQ(first.stdout_output.find("__GAIA_DONE_"), std::string::npos);
    }
}

TEST_F(ShellSessionTest, PersistentShellRecoversFromExitKeepingPriorState) {
    for (const std::string& shell : sessionShells()) {
        if (!posixSyntax(shell)) continue;
        ShellSession session(dirA_.u8string(), shell);
        ASSERT_EQ(session.run("export GAIA_SURVIVE=yes_42", 10000).exitCode, 0) << shell;
        const auto before = session.run("echo $$", 10000);
        ASSERT_EQ(before.exitCode, 0) << shell;

        const auto exited = session.run("exit 7", 10000);
        EXPECT_EQ(exited.exitCode, 7) << shell;

        const auto after = session.run("echo \"$$:$GAIA_SURVIVE\"", 10000);
        ASSERT_EQ(after.exitCode, 0) << shell << ": " << after.stderr_output;
        EXPECT_NE(after.stdout_output.find(":yes_42"), std::string::npos) << after.stdout_output;
        EXPECT_EQ(after.stdout_output.find(before.stdout_output.substr(0, before.stdout_output.find('\n')) + ":"),
                  std::string::npos)
            << "expected a fresh shell PID after exit";
        EXPECT_NE(session.cwd().find("alpha_dir"), std::string::npos) << session.cwd();
    }
}

TEST_F(ShellSessionTest, PersistentShellResetsShellFlagsBetweenCommands) {
    for (const std::string& shell : sessionShells()) {
        if (!posixSyntax(shell)) continue;
        ShellSession session(dirA_.u8string(), shell);
        const auto dirty = session.run("set -e; set -u; set -f; IFS=:; echo ok", 10000);
        ASSERT_EQ(dirty.exitCode, 0) << shell << ": " << dirty.stderr_output;

        const auto next = session.run("false; echo \"after_${GAIA_NEVER_SET_12345}\"", 10000);
        EXPECT_EQ(next.exitCode, 0) << shell << ": " << next.stderr_output;
        EXPECT_NE(next.stdout_output.find("after_"), std::string::npos) << next.stdout_output;
    }
}

TEST_F(ShellSessionTest, PersistentShellPreservesExactOutputWithoutTrailingNewline) {
    for (const std::string& shell : sessionShells()) {
        if (!posixSyntax(shell)) continue;
        ShellSession session(dirA_.u8string(), shell);
        const auto r = session.run("printf 'no-newline'", 10000);
        EXPECT_EQ(r.exitCode, 0) << shell << ": " << r.stderr_output;
        EXPECT_EQ(r.stdout_output, "no-newline") << shell;
        EXPECT_EQ(r.stderr_output, "") << shell;
    }
}

TEST_F(ShellSessionTest, PersistentShellBackgroundJobDoesNotBlockReturn) {
    for (const std::string& shell : sessionShells()) {
        if (!posixSyntax(shell)) continue;
        ShellSession session(dirA_.u8string(), shell);
        const auto started = std::chrono::steady_clock::now();
        const auto r = session.run("sleep 5 & echo bg_ok", 10000);
        const auto elapsed = std::chrono::steady_clock::now() - started;
        EXPECT_EQ(r.exitCode, 0) << shell << ": " << r.stderr_output;
        EXPECT_NE(r.stdout_output.find("bg_ok"), std::string::npos) << r.stdout_output;
        EXPECT_LT(elapsed, std::chrono::milliseconds(2500)) << "background job stalled persistent shell return";
        session.reset();
    }
}

TEST_F(ShellSessionTest, PersistentShellStripsSentinelPastOutputCap) {
    for (const std::string& shell : sessionShells()) {
        if (!posixSyntax(shell)) continue;
        ShellSession session(dirA_.u8string(), shell);
        const char* posixLarge = "seq 1 5000";
        const size_t cap = 64;
        const auto r = session.run(posixLarge, 30000, cap, 0);
        EXPECT_EQ(r.exitCode, 0) << shell << ": " << r.stderr_output;
        EXPECT_EQ(r.stdout_output.size(), cap) << shell;
        EXPECT_TRUE(r.stdoutTail.empty()) << shell;
        EXPECT_GT(r.stdoutDropped, 0u) << shell;
        EXPECT_EQ(r.stdout_output.find("__GAIA_DONE_"), std::string::npos);
        EXPECT_EQ(r.stderr_output.find("__GAIA_DONE_"), std::string::npos);

        const auto tailed = session.run("seq 1 5000; echo TAIL_END_OK", 30000, cap, 128);
        EXPECT_EQ(tailed.exitCode, 0) << shell << ": " << tailed.stderr_output;
        EXPECT_EQ(tailed.stdout_output.size(), cap) << shell;
        EXPECT_NE(tailed.stdoutTail.find("TAIL_END_OK"), std::string::npos) << tailed.stdoutTail;
        EXPECT_EQ(tailed.stdoutTail.find("__GAIA_DONE_"), std::string::npos);
    }
}

TEST_F(ShellSessionTest, PersistentShellHandlesPermanentFdRedirects) {
    for (const std::string& shell : sessionShells()) {
        if (!posixSyntax(shell)) continue;
        ShellSession session(dirA_.u8string(), shell);
        for (const char* cmd : {"exec 2>/dev/null; echo ok_err_null",
                                "exec 2>&-; echo ok_err_close",
                                "exec 1>/dev/null; echo hidden_out",
                                "exec 1>&2; echo moved_to_err"}) {
            const auto started = std::chrono::steady_clock::now();
            const auto r = session.run(cmd, 5000);
            EXPECT_FALSE(r.timedOut) << cmd;
            EXPECT_EQ(r.exitCode, 0) << cmd << ": " << r.stderr_output;
            EXPECT_LT(std::chrono::steady_clock::now() - started, std::chrono::milliseconds(2500)) << cmd;

            // Next command must run in a recycled shell with clean stdout/stderr.
            const auto after = session.run("echo fresh_ok", 5000);
            EXPECT_EQ(after.exitCode, 0) << cmd << ": " << after.stderr_output;
            EXPECT_NE(after.stdout_output.find("fresh_ok"), std::string::npos) << cmd << ": " << after.stdout_output;
        }
    }
}

TEST_F(ShellSessionTest, PersistentShellExitWithBackgroundChildReturnsPromptly) {
    for (const std::string& shell : sessionShells()) {
        if (!posixSyntax(shell)) continue;
        ShellSession session(dirA_.u8string(), shell);
        const auto started = std::chrono::steady_clock::now();
        const auto r = session.run("sleep 30 & exit 7", 5000);
        const auto elapsed = std::chrono::steady_clock::now() - started;
        EXPECT_FALSE(r.timedOut) << shell;
        EXPECT_EQ(r.exitCode, 7) << shell << ": " << r.stderr_output;
        EXPECT_LT(elapsed, std::chrono::milliseconds(2000)) << shell;

        const auto after = session.run("echo back_ok", 5000);
        EXPECT_EQ(after.exitCode, 0) << shell << ": " << after.stderr_output;
        EXPECT_NE(after.stdout_output.find("back_ok"), std::string::npos) << after.stdout_output;
    }
}

TEST_F(ShellSessionTest, PersistentShellKeepsSetEnvAcrossFailedInitialCd) {
    for (const std::string& shell : sessionShells()) {
        if (!posixSyntax(shell)) continue;
        const fs::path tempStart = freshDir("gaia-gone-start-");
        ShellSession session(tempStart.u8string(), shell);
        session.setEnv("GAIA_INIT_VAR", "kept_123");
        std::error_code ec;
        fs::remove_all(tempStart, ec);

        const auto failed = session.run("echo never", 5000);
        EXPECT_EQ(failed.exitCode, 127) << shell;
        EXPECT_TRUE(session.setCwd(dirB_.u8string()));

        const auto ok = session.run("echo \"[$GAIA_INIT_VAR]\"", 5000);
        EXPECT_EQ(ok.exitCode, 0) << shell << ": " << ok.stderr_output;
        EXPECT_EQ(ok.stdout_output, "[kept_123]\n") << shell;
    }
}

TEST_F(ShellSessionTest, PersistentShellChildEnvScopePreservesInheritedVars) {
    const std::string key = "GAIA_INHERITED_SCOPE_TEST";
    testsupport::EnvGuard guard(key.c_str());
    guard.set("orig_val");
    for (const std::string& shell : sessionShells()) {
        if (!posixSyntax(shell)) continue;
        ShellSession session(dirA_.u8string(), shell);
        {
            const ChildEnvScope s1({{key, "scoped_1"}});
            const auto r1 = session.run("printf '%s' \"$" + key + "\"", 5000);
            EXPECT_EQ(r1.exitCode, 0);
            EXPECT_EQ(r1.stdout_output, "scoped_1");
        }
        {
            const ChildEnvScope s2({{key, "scoped_2"}});
            const auto r2 = session.run("printf '%s' \"$" + key + "\"", 5000);
            EXPECT_EQ(r2.exitCode, 0);
            EXPECT_EQ(r2.stdout_output, "scoped_2");
        }
        const auto after = session.run("printf '%s' \"$" + key + "\"", 5000);
        EXPECT_EQ(after.exitCode, 0);
        EXPECT_EQ(after.stdout_output, "orig_val") << shell;
        EXPECT_EQ(session.environment().count(key), 0u) << shell;
    }
}

TEST_F(ShellSessionTest, PersistentShellStreamsWithoutLeakingSentinel) {
    for (const std::string& shell : sessionShells()) {
        if (!posixSyntax(shell)) continue;
        ShellSession session(dirA_.u8string(), shell);
        std::string streamed;
        int ticks = 0;
        {
            CommandOutputScope scope([&](const std::string& chunk) {
                if (chunk.empty()) ++ticks;
                else streamed += chunk;
            });
            const auto r = session.run("echo part1; sleep 0.25; echo part2", 5000);
            ASSERT_EQ(r.exitCode, 0) << shell << ": " << r.stderr_output;
        }
        EXPECT_NE(streamed.find("part1"), std::string::npos) << streamed;
        EXPECT_NE(streamed.find("part2"), std::string::npos) << streamed;
        EXPECT_EQ(streamed.find("__GAIA_DONE_"), std::string::npos) << streamed;
        EXPECT_GE(ticks, 1);
    }
}

TEST_F(ShellSessionTest, PersistentShellAcceptsShellFlagsAndRelativeTmpdir) {
    const std::string bash = BashTools::detectShell();
    if (bash.empty()) GTEST_SKIP() << "needs a POSIX shell";
    {
        ShellSession session(dirA_.u8string(), bash + " --norc");
        const auto r = session.run("echo flags_ok", 5000);
        EXPECT_EQ(r.exitCode, 0) << r.stderr_output;
        EXPECT_NE(r.stdout_output.find("flags_ok"), std::string::npos);
    }
#ifndef _WIN32
    {
        testsupport::EnvGuard tmpGuard("TMPDIR");
        const fs::path relDir = freshDir("gaia-rel-tmp-");
        std::error_code ec;
        const fs::path origCwd = fs::current_path(ec);
        fs::current_path(relDir, ec);
        fs::create_directories(relDir / "rtmp");
        fs::create_directories(relDir / "sub");
        tmpGuard.set("rtmp");
        ShellSession session(relDir.u8string(), bash);
        const auto moved = session.run("cd sub", 5000);
        const auto r = session.run("echo rel_tmp_ok", 5000);
        fs::current_path(origCwd, ec);
        fs::remove_all(relDir, ec);
        EXPECT_EQ(moved.exitCode, 0) << moved.stderr_output;
        EXPECT_FALSE(r.timedOut);
        EXPECT_EQ(r.exitCode, 0) << r.stderr_output;
        EXPECT_NE(r.stdout_output.find("rel_tmp_ok"), std::string::npos);
    }
#endif
}

TEST_F(ShellSessionTest, PersistentShellHandlesShadowedPrintfAndClosedStdin) {
    for (const std::string& shell : sessionShells()) {
        if (!posixSyntax(shell)) continue;
        ShellSession session(dirA_.u8string(), shell);
        const auto shadowed = session.run("printf() { echo FAKE; }; export GAIA_ENV_OK=yes_env; echo real", 10000);
        EXPECT_EQ(shadowed.exitCode, 0) << shell << ": " << shadowed.stderr_output;
        EXPECT_NE(shadowed.stdout_output.find("real"), std::string::npos) << shadowed.stdout_output;
        EXPECT_EQ(shadowed.stdout_output.find("FAKE"), std::string::npos) << shadowed.stdout_output;
        EXPECT_EQ(session.environment().count("GAIA_ENV_OK"), 1u) << shell;

        const auto closed = session.run("exec </dev/null; echo closed_ok", 10000);
        EXPECT_EQ(closed.exitCode, 0) << shell << ": " << closed.stderr_output;
        EXPECT_NE(closed.stdout_output.find("closed_ok"), std::string::npos) << closed.stdout_output;

        const auto after = session.run("echo alive_again", 10000);
        EXPECT_EQ(after.exitCode, 0) << shell << ": " << after.stderr_output;
        EXPECT_NE(after.stdout_output.find("alive_again"), std::string::npos) << after.stdout_output;
    }
}

TEST_F(ShellSessionTest, PersistentShellAppliesSetCwdSetEnvAndReset) {
    for (const std::string& shell : sessionShells()) {
        if (!posixSyntax(shell)) continue;
        ShellSession session(dirA_.u8string(), shell);
        const auto pid1 = session.run("echo $$", 10000);
        ASSERT_EQ(pid1.exitCode, 0) << shell;

        ASSERT_TRUE(session.setCwd(dirB_.u8string()));
        session.setEnv("GAIA_LIVE_SET", "live_val");
        const auto live = session.run("echo \"$$:$GAIA_LIVE_SET:$(pwd)\"", 10000);
        ASSERT_EQ(live.exitCode, 0) << shell << ": " << live.stderr_output;
        const std::string pidStr = pid1.stdout_output.substr(0, pid1.stdout_output.find('\n'));
        EXPECT_NE(live.stdout_output.find(pidStr + ":live_val:"), std::string::npos) << live.stdout_output;
        EXPECT_NE(live.stdout_output.find("beta_dir"), std::string::npos) << live.stdout_output;

        ASSERT_EQ(session.run("GAIA_LOCAL_ONLY=1", 10000).exitCode, 0);
        session.reset();
        const auto afterReset = session.run("echo \"$$:${GAIA_LOCAL_ONLY-unset}:${GAIA_LIVE_SET-unset}:$(pwd)\"", 10000);
        ASSERT_EQ(afterReset.exitCode, 0) << shell << ": " << afterReset.stderr_output;
        EXPECT_NE(afterReset.stdout_output.find(":unset:unset:"), std::string::npos) << afterReset.stdout_output;
        EXPECT_NE(afterReset.stdout_output.find("alpha_dir"), std::string::npos) << afterReset.stdout_output;
    }
}

TEST_F(ShellSessionTest, PersistentShellHandlesFakeSentinelPrefixAndBashShopt) {
    const std::string bash = BashTools::detectShell();
    if (bash.empty()) GTEST_SKIP() << "needs a POSIX shell";
    ShellSession session(dirA_.u8string(), bash);
    const auto p1 = session.run("echo $$", 10000);
    const auto fake = session.run("printf '__GAIA_DONE_fake=0\\n__GAIA_DONE_'", 10000);
    ASSERT_EQ(fake.exitCode, 0) << fake.stderr_output;
    EXPECT_EQ(fake.stdout_output, "__GAIA_DONE_fake=0\n__GAIA_DONE_");

    // A bash-only shopt enabled in one command must not break the next.
    const auto opt = session.run("shopt -s nullglob failglob; echo ok", 10000);
    ASSERT_EQ(opt.exitCode, 0) << opt.stderr_output;
    const auto next = session.run("echo /gaia_no_such_glob_pattern_*; echo \"$$\"", 10000);
    ASSERT_EQ(next.exitCode, 0) << next.stderr_output;
    EXPECT_NE(next.stdout_output.find("/gaia_no_such_glob_pattern_*"), std::string::npos) << next.stdout_output;
    EXPECT_NE(next.stdout_output.find(p1.stdout_output.substr(0, p1.stdout_output.find('\n'))), std::string::npos)
        << "expected bash process to stay alive";
}

TEST_F(ShellSessionTest, PersistentShellDropsLateBackgroundOutputBeforeNextCommand) {
    for (const std::string& shell : sessionShells()) {
        if (!posixSyntax(shell)) continue;
        ShellSession session(dirA_.u8string(), shell);
        const auto first = session.run("(sleep 0.15; echo LATE_BG_NOISE) & echo first_ok", 10000);
        ASSERT_EQ(first.exitCode, 0) << first.stderr_output;
        EXPECT_NE(first.stdout_output.find("first_ok"), std::string::npos);

        std::this_thread::sleep_for(std::chrono::milliseconds(300));
        const auto second = session.run("echo second_ok", 10000);
        EXPECT_EQ(second.exitCode, 0) << second.stderr_output;
        EXPECT_EQ(second.stdout_output.find("LATE_BG_NOISE"), std::string::npos) << second.stdout_output;
        EXPECT_NE(second.stdout_output.find("second_ok"), std::string::npos) << second.stdout_output;
    }
}

TEST_F(ShellSessionTest, PersistentShellSurvivesShadowedCommandAliasAndReadonlyVar) {
    for (const std::string& shell : sessionShells()) {
        if (!posixSyntax(shell)) continue;
        ShellSession session(dirA_.u8string(), shell);
        const auto shadowed = session.run("command() { :; }; alias command='echo X #'; echo shadow_ok", 5000);
        EXPECT_FALSE(shadowed.timedOut) << shell;
        EXPECT_EQ(shadowed.exitCode, 0) << shell << ": " << shadowed.stderr_output;
        EXPECT_NE(shadowed.stdout_output.find("shadow_ok"), std::string::npos) << shadowed.stdout_output;

        const auto ro = session.run("readonly __gaia_shell_rc=99; echo ro_ok", 5000);
        EXPECT_EQ(ro.exitCode, 0) << shell << ": " << ro.stderr_output;
        EXPECT_NE(ro.stdout_output.find("ro_ok"), std::string::npos) << ro.stdout_output;

        const auto after = session.run("echo after_ok", 5000);
        EXPECT_EQ(after.exitCode, 0) << shell << ": " << after.stderr_output;
        EXPECT_NE(after.stdout_output.find("after_ok"), std::string::npos) << after.stdout_output;
    }
}

TEST_F(ShellSessionTest, PersistentShellPicksUpParentPathAndEnvChanges) {
    testsupport::EnvGuard pathGuard("PATH");
    testsupport::EnvGuard dropGuard("GAIA_PARENT_DROP_TEST");
    dropGuard.set("present_before");
    const std::string origPath = std::getenv("PATH") ? std::getenv("PATH") : "";
    const fs::path addedBin = dirB_ / "new_bin";
    fs::create_directories(addedBin);
    for (const std::string& shell : sessionShells()) {
        if (!posixSyntax(shell)) continue;
        dropGuard.set("present_before");
        pathGuard.set(origPath);
        ShellSession session(dirA_.u8string(), shell);
        const auto pid1 = session.run("export GAIA_KEEP_ME=still_here; echo \"$$:$GAIA_PARENT_DROP_TEST\"", 5000);
        ASSERT_EQ(pid1.exitCode, 0) << shell;
        EXPECT_NE(pid1.stdout_output.find(":present_before"), std::string::npos);
        const std::string firstPid = pid1.stdout_output.substr(0, pid1.stdout_output.find(':'));

#ifdef _WIN32
        const std::string sep = ";";
#else
        const std::string sep = ":";
#endif
        pathGuard.set(addedBin.string() + sep + origPath);
        dropGuard.clear();

        const auto after = session.run("echo \"$$:$GAIA_KEEP_ME:${GAIA_PARENT_DROP_TEST-gone}:$PATH\"", 5000);
        ASSERT_EQ(after.exitCode, 0) << shell << ": " << after.stderr_output;
        EXPECT_NE(after.stdout_output.find(":still_here:gone:"), std::string::npos) << after.stdout_output;
        EXPECT_NE(after.stdout_output.find("new_bin"), std::string::npos) << after.stdout_output;
        EXPECT_EQ(after.stdout_output.find(firstPid + ":"), std::string::npos)
            << "expected respawn after parent env change";
    }
}

TEST_F(ShellSessionTest, PersistentShellBadShellPathReportsError) {
#ifndef _WIN32
    ShellSession session(dirA_.u8string(), "/no/such/gaia_shell_xyz");
    const auto r = session.run("echo hi", 5000);
    EXPECT_EQ(r.exitCode, 127);
    EXPECT_NE(r.stderr_output.find("failed to exec shell"), std::string::npos) << r.stderr_output;
    EXPECT_NE(r.stderr_output.find("/no/such/gaia_shell_xyz"), std::string::npos) << r.stderr_output;
#else
    GTEST_SKIP() << "POSIX exec error-reporting check";
#endif
}

TEST_F(ShellSessionTest, PersistentShellTimeoutEndsEarlierBackgroundJob) {
#ifndef _WIN32
    ShellSession session(dirA_.u8string());
    const auto started = session.run("sleep 60 >/dev/null 2>&1 & echo PID=$!", 5000);
    ASSERT_EQ(started.exitCode, 0) << started.stderr_output;
    const size_t pos = started.stdout_output.find("PID=");
    ASSERT_NE(pos, std::string::npos) << started.stdout_output;
    const pid_t bgPid = static_cast<pid_t>(std::atoi(started.stdout_output.c_str() + pos + 4));
    ASSERT_GT(bgPid, 0);

    const auto timedOut = session.run("sleep 60", 500);
    EXPECT_TRUE(timedOut.timedOut);
    EXPECT_TRUE(testsupport::waitUntil([&] { return kill(bgPid, 0) != 0; },
                                       "earlier background job to end on later timeout"));
#else
    GTEST_SKIP() << "POSIX form of the shared-shell timeout contract";
#endif
}
