// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Process cleanup and the machine lock on Linux and macOS.

#include <gtest/gtest.h>

#ifndef _WIN32

#include "../src/process_tree.h"
#include "support/ticking_program.h"
#include "support/wait_until.h"

#include <atomic>
#include <cerrno>
#include <chrono>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <optional>
#include <random>
#include <string>
#include <thread>
#include <vector>

#include <signal.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include <gaia/mcp_client.h>
#include <gaia/process.h>

namespace {

namespace fs = std::filesystem;

fs::path freshDir(const std::string& tag) {
    static std::mt19937 rng{std::random_device{}()};
    const fs::path dir = fs::temp_directory_path() / ("gaia_posixproc_" + tag + "_" + std::to_string(rng()));
    fs::remove_all(dir);
    fs::create_directories(dir);
    return dir;
}

std::optional<pid_t> readPid(const fs::path& file) {
    std::optional<pid_t> found;
    (void)testsupport::waitUntil(
        [&] {
            std::ifstream in(file);
            long pid = 0;
            if (in >> pid && pid > 1) found = static_cast<pid_t>(pid);
            return found.has_value();
        },
        "a pid in " + file.string());
    return found;
}

// Every pid in a file of one pid per line, once `count` are there.
std::vector<pid_t> readPids(const fs::path& file, size_t count) {
    std::vector<pid_t> pids;
    (void)testsupport::waitUntil(
        [&] {
            pids.clear();
            std::ifstream in(file);
            long pid = 0;
            while (in >> pid) pids.push_back(static_cast<pid_t>(pid));
            return pids.size() >= count;
        },
        std::to_string(count) + " pids in " + file.string());
    return pids;
}

// Alive and not a zombie waiting for its parent.
bool running(pid_t pid) {
    if (::kill(pid, 0) != 0) return false;
    std::ifstream stat("/proc/" + std::to_string(pid) + "/stat");
    std::string line;
    if (!std::getline(stat, line)) return true;  // no /proc (macOS): kill(0) is the answer
    const size_t close = line.rfind(')');
    return close == std::string::npos || close + 2 >= line.size() || line[close + 2] != 'Z';
}

// Waits for every pid to stop, then kills any survivor; true if one outlived the wait.
bool anyStillRunning(const std::vector<pid_t>& pids) {
    // Well under the 30 s the test programs sleep, so a survivor can't pass by exiting on its own.
    const bool allStopped = static_cast<bool>(testsupport::waitUntil(
        [&] {
            for (pid_t p : pids) {
                if (running(p)) return false;
            }
            return true;
        },
        "every program the command started to stop", std::chrono::seconds(10)));
    for (pid_t p : pids) ::kill(p, SIGKILL);
    return !allStopped;
}

bool hasSetsid() { return std::system("command -v setsid >/dev/null 2>&1") == 0; }

bool stillRunningAfterTimeLimit(const std::string& launcher, const fs::path& pidFile) {
    const std::string inner = "echo $$ > \"" + pidFile.string() + "\"; exec sleep 30";
    const auto r = gaia::ProcessRunner::run(launcher + " sh -c '" + inner + "' >/dev/null 2>&1 & sleep 30", 1000);
    EXPECT_TRUE(r.timedOut);
    const auto pid = readPid(pidFile);
    EXPECT_TRUE(pid.has_value()) << "the inner program never started";
    if (!pid) return false;
    return anyStillRunning({*pid});
}

#ifdef __linux__
constexpr bool kTracksEveryDescendant = true;
#else
constexpr bool kTracksEveryDescendant = false;  // macOS: the command's process group only
#endif

}  // namespace

#ifdef __linux__
TEST(PosixProcessCleanup, OnlyAConfirmedZombieWithNoLiveWorkersCanBeIgnored) {
    const auto stat = [](const std::string& state, const std::string& threads) {
        // A command name may contain a closing parenthesis. Threads and start time are fields 20 and 22.
        return "42 (task ) with spaces) " + state + " 7 25 25 0 -1 0 0 0 0 0 0 0 0 0 20 0 " +
               threads + " 0 12345 654";
    };
    gaia::detail::ProcStat member;
    ASSERT_TRUE(gaia::detail::parseProcStat(42, stat("Z", "1"), member));
    EXPECT_TRUE(member.zombie);
    EXPECT_EQ(member.ppid, 7);
    EXPECT_EQ(member.startTime, 12345u);
    for (const auto& line : {stat("R", "1"), stat("S", "1"), stat("Z", "2"), stat("Z", "?")}) {
        ASSERT_TRUE(gaia::detail::parseProcStat(42, line, member));
        EXPECT_FALSE(member.zombie) << line;
    }
    EXPECT_FALSE(gaia::detail::parseProcStat(42, "", member));
    EXPECT_FALSE(gaia::detail::parseProcStat(42, "42 (incomplete) Z 7", member));
}
#endif

#if defined(__linux__) || defined(__APPLE__)
TEST(PosixProcessCleanup, AFinishedCommandsWatcherIsReapedWhileAnotherCommandKeepsRunning) {
    const fs::path dir = freshDir("watchers");
    {
        gaia::ShellSession session(dir.string());
        session.endBackgroundPrograms();
        const auto start = [&](const std::string& name) {
            const auto launch = testsupport::startTicking(name, true) + " echo $! > " + name + ".pid";
            EXPECT_EQ(session.run(launch).exitCode, 0);
            const auto pid = readPid(dir / (name + ".pid"));
            return pid ? ::getpgid(*pid) : -1;
        };
        const pid_t first = start("short"), second = start("long");
        ASSERT_GT(first, 1);
        ASSERT_GT(second, 1);
        ASSERT_NE(first, second);
        // Only the watcher is our child in each group. Observe it without reaping it.
        const auto watching = [](pid_t group) {
            siginfo_t info{};
            return ::waitid(P_PGID, group, &info, WEXITED | WNOHANG | WNOWAIT) == 0 && info.si_pid == 0;
        };
        ASSERT_TRUE(testsupport::waitUntil([&] { return watching(first) && watching(second); },
                                           "the watchers to join both groups"));
        std::ofstream(dir / "short.stop") << "stop";
        EXPECT_TRUE(testsupport::waitUntil([&] {
            session.reviewBackgroundPrograms();
            siginfo_t info{};
            return ::waitid(P_PGID, first, &info, WEXITED | WNOHANG | WNOWAIT) < 0 && errno == ECHILD;
        }, "the completed program's watcher to be reaped"));
        EXPECT_TRUE(watching(second));
        EXPECT_TRUE(testsupport::stillTicking(dir / "long"));
    }
    fs::remove_all(dir);
}
#endif

TEST(PosixProcessCleanup, AProgramStartedInTheBackgroundStopsWithTheCommandAtItsTimeLimit) {
    const fs::path dir = freshDir("bg");
    EXPECT_FALSE(stillRunningAfterTimeLimit("", dir / "pid"));
    fs::remove_all(dir);
}

TEST(PosixProcessCleanup, AProgramInItsOwnSessionStopsWithTheCommandAtItsTimeLimit) {
    if (!hasSetsid()) GTEST_SKIP() << "no setsid here";
    if (!kTracksEveryDescendant) GTEST_SKIP() << "only the process group is ended on this OS";
    const fs::path dir = freshDir("setsid");
    EXPECT_FALSE(stillRunningAfterTimeLimit("setsid", dir / "pid")) << "the program outlived the time limit";
    fs::remove_all(dir);
}

TEST(PosixProcessCleanup, AProgramWhoseParentAlreadyExitedStillStopsAtTheTimeLimit) {
    if (!hasSetsid()) GTEST_SKIP() << "no setsid here";
    if (!kTracksEveryDescendant) GTEST_SKIP() << "only the process group is ended on this OS";
    const fs::path dir = freshDir("orphan");
    const fs::path pidFile = dir / "pid";
    // The subshell exits at once, so the program's parent is gone before the time limit.
    const std::string cmd = "( setsid sh -c 'echo $$ > \"" + pidFile.string() +
                            "\"; exec sleep 30' >/dev/null 2>&1 & ); sleep 30";
    const auto r = gaia::ProcessRunner::run(cmd, 1000);
    EXPECT_TRUE(r.timedOut);
    const auto pid = readPid(pidFile);
    ASSERT_TRUE(pid.has_value());
    EXPECT_FALSE(anyStillRunning({*pid}));
    fs::remove_all(dir);
}

TEST(PosixProcessCleanup, AProgramThatIgnoresTerminationStillStops) {
    if (!hasSetsid()) GTEST_SKIP() << "no setsid here";
    if (!kTracksEveryDescendant) GTEST_SKIP() << "only the process group is ended on this OS";
    const fs::path dir = freshDir("noterm");
    const fs::path pidFile = dir / "pid";
    const std::string cmd = "setsid sh -c 'trap \"\" TERM HUP INT; echo $$ > \"" + pidFile.string() +
                            "\"; while :; do sleep 1; done' >/dev/null 2>&1 & sleep 30";
    const auto r = gaia::ProcessRunner::run(cmd, 1000);
    EXPECT_TRUE(r.timedOut);
    const auto pid = readPid(pidFile);
    ASSERT_TRUE(pid.has_value());
    EXPECT_FALSE(anyStillRunning({*pid}));
    fs::remove_all(dir);
}

TEST(PosixProcessCleanup, FiftyProgramsInSessionsOfTheirOwnWithChildrenAllStop) {
    if (!hasSetsid()) GTEST_SKIP() << "no setsid here";
    if (!kTracksEveryDescendant) GTEST_SKIP() << "only the process group is ended on this OS";
    const fs::path dir = freshDir("fifty");
    const fs::path pids = dir / "pids";
    const std::string q = pids.string();  // temp paths here have no spaces
    // Each one starts a grandchild in yet another session, then both record themselves.
    const std::string one = "setsid sh -c 'echo $$ >> " + q + "; setsid sh -c \"echo \\$\\$ >> " + q +
                            "; exec sleep 30\" & exec sleep 30' >/dev/null 2>&1 &";
    std::string cmd = "for i in $(seq 1 50); do " + one + " done; sleep 30";
    const auto r = gaia::ProcessRunner::run(cmd, 3000);
    EXPECT_TRUE(r.timedOut);
    const auto found = readPids(pids, 100);
    EXPECT_EQ(found.size(), 100u) << "not every program started before the limit";
    EXPECT_FALSE(anyStillRunning(found));
    fs::remove_all(dir);
}

TEST(PosixProcessCleanup, StopEndsAProgramInItsOwnSession) {
    if (!hasSetsid()) GTEST_SKIP() << "no setsid here";
    if (!kTracksEveryDescendant) GTEST_SKIP() << "only the process group is ended on this OS";
    const fs::path dir = freshDir("cancel");
    const fs::path pidFile = dir / "pid";
    std::atomic<bool> stop{false};
    std::thread trigger([&] {
        readPid(pidFile);
        stop = true;
    });
    gaia::ProcessResult r;
    {
        gaia::CommandCancelScope scope([&] { return stop.load(); });
        r = gaia::ProcessRunner::run(
            "setsid sh -c 'echo $$ > \"" + pidFile.string() + "\"; exec sleep 30' >/dev/null 2>&1 & sleep 30", 20000);
    }
    trigger.join();
    EXPECT_TRUE(r.cancelled);
    const auto pid = readPid(pidFile);
    ASSERT_TRUE(pid.has_value());
    EXPECT_FALSE(anyStillRunning({*pid}));
    fs::remove_all(dir);
}

TEST(PosixProcessCleanup, ShortCommandsKeepTheirOutputAndExitCodes) {
    auto r = gaia::ProcessRunner::run("echo out; echo err >&2; exit 7", 5000);
    EXPECT_EQ(r.exitCode, 7);
    EXPECT_EQ(r.stdout_output, "out\n");
    EXPECT_EQ(r.stderr_output, "err\n");
    EXPECT_FALSE(r.timedOut);

    r = gaia::ProcessRunner::run("kill -KILL $$", 5000);
    EXPECT_EQ(r.exitCode, -1) << "a shell ended by a signal reports -1";
    EXPECT_FALSE(r.timedOut);

    // A background job the command leaves behind still does not hold the command open.
    const auto start = std::chrono::steady_clock::now();
    r = gaia::ProcessRunner::run("sleep 2 >/dev/null 2>&1 & echo done", 5000);
    EXPECT_EQ(r.exitCode, 0);
    EXPECT_EQ(r.stdout_output, "done\n");
    EXPECT_LT(std::chrono::steady_clock::now() - start, std::chrono::milliseconds(1500));
}

TEST(PosixProcessCleanup, ManyShortCommandsInARowStayFast) {
    const auto start = std::chrono::steady_clock::now();
    for (int i = 0; i < 200; ++i) {
        const auto r = gaia::ProcessRunner::run("echo " + std::to_string(i), 5000);
        ASSERT_EQ(r.exitCode, 0);
        ASSERT_EQ(r.stdout_output, std::to_string(i) + "\n");
    }
    EXPECT_LT(std::chrono::steady_clock::now() - start, std::chrono::seconds(20));
}

TEST(PosixProcessCleanup, ClosingAnMcpServerEndsWhatItStartedInItsOwnSession) {
    if (!hasSetsid()) GTEST_SKIP() << "no setsid here";
    if (!kTracksEveryDescendant) GTEST_SKIP() << "only the process group is ended on this OS";
    const fs::path dir = freshDir("mcp");
    const fs::path pidFile = dir / "pid";
    {
        gaia::StdioTransport server("setsid sh -c 'echo $$ > \"" + pidFile.string() +
                                        "\"; exec sleep 30' >/dev/null 2>&1 & exec cat",
                                    5, false);
        ASSERT_TRUE(server.connect());
        ASSERT_TRUE(readPid(pidFile).has_value());
        server.disconnect();
    }
    const auto pid = readPid(pidFile);
    ASSERT_TRUE(pid.has_value());
    EXPECT_FALSE(anyStillRunning({*pid}));
    fs::remove_all(dir);
}

namespace {

// Points TMPDIR at `dir` for one test.
class TempDirScope {
public:
    explicit TempDirScope(const fs::path& dir) {
        if (const char* old = std::getenv("TMPDIR")) old_ = old;
        ::setenv("TMPDIR", dir.c_str(), 1);
    }
    ~TempDirScope() {
        if (old_) ::setenv("TMPDIR", old_->c_str(), 1);
        else ::unsetenv("TMPDIR");
    }

private:
    std::optional<std::string> old_;
};

fs::perms modeOf(const fs::path& p) { return fs::status(p).permissions() & fs::perms::mask; }

constexpr fs::perms kOwnerRw = fs::perms::owner_read | fs::perms::owner_write;

}  // namespace

TEST(PosixMachineLock, ALockFileTheAgentCreatesIsSharedWithEveryUser) {
    const fs::path dir = freshDir("lock_plain");
    {
        TempDirScope tmp(dir);
        gaia::MachineLock lock("posixlock-plain");
        EXPECT_TRUE(lock.acquire(1000));
    }
    const fs::path file = dir / "gaia-posixlock-plain.lock";
    EXPECT_TRUE(fs::is_regular_file(file));
    const auto rw = fs::perms::owner_read | fs::perms::owner_write | fs::perms::group_read |
                    fs::perms::group_write | fs::perms::others_read | fs::perms::others_write;
    EXPECT_EQ(modeOf(file), rw);
    fs::remove_all(dir);
}

TEST(PosixMachineLock, AnExistingLockFileIsUsedWithoutChangingItsMode) {
    const fs::path dir = freshDir("lock_existing");
    const fs::path file = dir / "gaia-posixlock-existing.lock";
    std::ofstream(file).close();
    fs::permissions(file, kOwnerRw);
    {
        TempDirScope tmp(dir);
        gaia::MachineLock lock("posixlock-existing");
        EXPECT_TRUE(lock.acquire(1000));
    }
    EXPECT_EQ(modeOf(file), kOwnerRw);
    fs::remove_all(dir);
}

TEST(PosixMachineLock, ALinkToAFileIsRefusedAndTheFileKeepsItsMode) {
    const fs::path dir = freshDir("lock_link");
    const fs::path shared = dir / "shared_tmp";
    const fs::path home = dir / "home";
    fs::create_directories(shared);
    fs::create_directories(home);
    const fs::path privateFile = home / "private.txt";
    std::ofstream(privateFile) << "only mine\n";
    fs::permissions(privateFile, kOwnerRw);
    fs::create_symlink(privateFile, shared / "gaia-posixlock-link.lock");
    {
        TempDirScope tmp(shared);
        EXPECT_THROW(gaia::MachineLock("posixlock-link"), std::runtime_error);
    }
    EXPECT_EQ(modeOf(privateFile), kOwnerRw);
    fs::remove_all(dir);
}

TEST(PosixMachineLock, ALinkToAFolderIsRefused) {
    const fs::path dir = freshDir("lock_dirlink");
    fs::create_directories(dir / "target");
    fs::create_directory_symlink(dir / "target", dir / "gaia-posixlock-dir.lock");
    {
        TempDirScope tmp(dir);
        EXPECT_THROW(gaia::MachineLock("posixlock-dir"), std::runtime_error);
    }
    EXPECT_TRUE(fs::is_empty(dir / "target"));
    fs::remove_all(dir);
}

TEST(PosixMachineLock, ADanglingLinkIsRefusedAndNothingIsCreatedAtItsTarget) {
    const fs::path dir = freshDir("lock_dangling");
    const fs::path target = dir / "not-there";
    fs::create_symlink(target, dir / "gaia-posixlock-dangling.lock");
    {
        TempDirScope tmp(dir);
        EXPECT_THROW(gaia::MachineLock("posixlock-dangling"), std::runtime_error);
    }
    EXPECT_FALSE(fs::exists(fs::symlink_status(target)));
    fs::remove_all(dir);
}

TEST(PosixMachineLock, AFolderOrAFileWithASecondNameIsRefused) {
    const fs::path dir = freshDir("lock_odd");
    fs::create_directories(dir / "gaia-posixlock-folder.lock");
    const fs::path other = dir / "elsewhere.txt";
    std::ofstream(other).close();
    fs::permissions(other, kOwnerRw);
    fs::create_hard_link(other, dir / "gaia-posixlock-hard.lock");
    {
        TempDirScope tmp(dir);
        EXPECT_THROW(gaia::MachineLock("posixlock-folder"), std::runtime_error);
        EXPECT_THROW(gaia::MachineLock("posixlock-hard"), std::runtime_error);
    }
    EXPECT_EQ(modeOf(other), kOwnerRw);
    fs::remove_all(dir);
}

TEST(PosixMachineLock, ALockFileThisUserCannotWriteFailsWithTheFix) {
    if (::geteuid() == 0) GTEST_SKIP() << "root can write any file";
    // Stands in for a file another user made and did not share.
    const fs::path dir = freshDir("lock_readonly");
    const fs::path file = dir / "gaia-posixlock-ro.lock";
    std::ofstream(file).close();
    fs::permissions(file, fs::perms::owner_read);
    {
        TempDirScope tmp(dir);
        try {
            gaia::MachineLock lock("posixlock-ro");
            ADD_FAILURE() << "an unwritable lock file was used";
        } catch (const std::runtime_error& e) {
            EXPECT_NE(std::string(e.what()).find("Remove "), std::string::npos) << e.what();
        }
    }
    EXPECT_EQ(modeOf(file), fs::perms::owner_read);
    fs::remove_all(dir);
}

TEST(PosixMachineLock, ManyThreadsCreatingOneLockAtOnceShareOneFile) {
    const fs::path dir = freshDir("lock_race");
    TempDirScope tmp(dir);
    for (int round = 0; round < 20; ++round) {
        fs::remove(dir / "gaia-posixlock-race.lock");
        std::atomic<int> holders{0};
        std::atomic<int> maxHolders{0};
        std::atomic<int> failures{0};
        std::vector<std::thread> threads;
        for (int t = 0; t < 8; ++t) {
            threads.emplace_back([&] {
                try {
                    gaia::MachineLock lock("posixlock-race");
                    if (!lock.acquire(5000)) {
                        ++failures;
                        return;
                    }
                    const int now = ++holders;
                    int seen = maxHolders.load();
                    while (now > seen && !maxHolders.compare_exchange_weak(seen, now)) {}
                    std::this_thread::sleep_for(std::chrono::milliseconds(1));
                    --holders;
                } catch (const std::exception&) {
                    ++failures;
                }
            });
        }
        for (auto& t : threads) t.join();
        EXPECT_EQ(failures.load(), 0) << "round " << round;
        EXPECT_EQ(maxHolders.load(), 1) << "round " << round;
    }
    fs::remove_all(dir);
}

#endif  // !_WIN32
