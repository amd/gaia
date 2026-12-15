// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The clean copy the unattended check reruns tests in, against a real git repository.

#include <gtest/gtest.h>

#include <chrono>
#include <algorithm>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <map>
#include <sstream>
#include <thread>

#include <gaia/process.h>

#include "../agents/gaiacpp/fresh_check.h"
#include "../agents/gaiacpp/gaia_agent.h"
#include "support/unique_temp.h"

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <unistd.h>
#endif

using namespace gaia;
using testsupport::perProcess;
namespace fs = std::filesystem;

namespace {

bool haveGit() { return ProcessRunner::run("git --version", 10000).exitCode == 0; }

void write(const fs::path& p, const std::string& text) {
    fs::create_directories(p.parent_path());
    std::ofstream(p, std::ios::binary) << text;
}

std::string read(const fs::path& p) {
    std::ifstream in(p, std::ios::binary);
    return std::string((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
}

// Every file under `root` but .git, by relative path, with its content: what a run must not change.
std::map<std::string, std::string> ignoredState(const fs::path& root) {
    std::map<std::string, std::string> state;
    std::error_code ec;
    for (auto it = fs::recursive_directory_iterator(root, ec); !ec && it != fs::recursive_directory_iterator();
         it.increment(ec)) {
        const std::string rel = fs::relative(it->path(), root, ec).generic_u8string();
        if (rel == ".git") {
            it.disable_recursion_pending();
            continue;
        }
        if (it->is_symlink(ec)) {
            state[rel] = "link:" + fs::read_symlink(it->path(), ec).u8string();
        } else if (it->is_regular_file(ec)) {
            state[rel] = read(it->path());
        }
    }
    return state;
}

int git(const fs::path& repo, const std::string& args) {
    return ProcessRunner::run("git -C " + fresh::shellQuoted(repo.u8string()) + " " + args, 30000).exitCode;
}

// A repository with tracked source, a git-ignored compiled copy and dependencies.
struct Repo {
    fs::path root;
    explicit Repo(const std::string& name) {
        root = fs::temp_directory_path() / perProcess(name);
        fs::remove_all(root);
        write(root / ".gitignore", "node_modules/\nshared/*.js\n*.log\n");
        write(root / "shared" / "CrudErrors.ts", "export const A = 1;\n");
        write(root / "shared" / "CrudErrors.js", "exports.A = 1;\n");
        write(root / "node_modules" / "dep" / "index.js", "module.exports = 1;\n");
        write(root / "src" / "app.ts", "import { A } from '../shared/CrudErrors';\n");
        git(root, "init -q");
        git(root, "config core.autocrlf false");  // the files are written with LF, as on Linux
        git(root, "-c user.email=t@t -c user.name=t add -A");
        git(root, "-c user.email=t@t -c user.name=t commit -q -m base");
    }
    ~Repo() {
        std::error_code ec;
        fs::remove_all(root, ec);
    }
};

}  // namespace

TEST(FreshCheck, ScratchPathsAreDependenciesCachesAndToolOutput) {
    for (const char* scratch : {"node_modules/x/index.js", "pkg/__pycache__/m.cpython-312.pyc", ".pytest_cache/v/x",
                                "target/debug/app", "src/pkg.egg-info/PKG-INFO", "build.log", "a/.coverage",
                                "tsconfig.tsbuildinfo"}) {
        EXPECT_TRUE(fresh::isScratchPath(scratch)) << scratch;
    }
    for (const char* real : {"shared/CrudErrors.js", "dist/index.js", "build/lib/x.so", "src/generated.py"}) {
        EXPECT_FALSE(fresh::isScratchPath(real)) << real;
    }
}

TEST(FreshCheck, CommandsArePointedAtTheCopy) {
    EXPECT_EQ(fresh::movedCommand("cd /app && pytest /app/tests -q", "/app", "/tmp/c"), "cd /tmp/c && pytest /tmp/c/tests -q");
    EXPECT_EQ(fresh::movedCommand("cd /application && make", "/app", "/tmp/c"), "cd /application && make")
        << "only the whole folder name";
    EXPECT_EQ(fresh::movedCommand("cat '/app/x'", "/app", "/tmp/c"), "cat '/tmp/c/x'");
    EXPECT_EQ(fresh::movedCommand("pytest", "/app", "/tmp/c"), "pytest");
}

// eicrud: the agent rebuilt the git-ignored shared/CrudErrors.js; the grader had the old one.
TEST(FreshCheck, IgnoredFilesChangedThisRunAreFoundAndLeftOutOfTheCopy) {
    if (!haveGit()) GTEST_SKIP() << "git is not installed";
    Repo repo("gaia_fresh_ignored");
    ASSERT_FALSE(fresh::gitRoot(repo.root.u8string()).empty());
    EXPECT_FALSE(fresh::headCommit(repo.root.u8string()).empty());
    const auto since = fs::file_time_type::clock::now();
    std::this_thread::sleep_for(std::chrono::milliseconds(20));
    // The run: a tracked edit, a new file, a rebuilt ignored file, dependency and log churn.
    write(repo.root / "shared" / "CrudErrors.ts", "export const A = 1;\nexport const CURSOR = 2;\n");
    write(repo.root / "shared" / "CrudErrors.js", "exports.A = 1;\nexports.CURSOR = 2;\n");
    write(repo.root / "src" / "cursor.ts", "export const c = 1;\n");
    write(repo.root / "node_modules" / "dep" / "index.js", "module.exports = 2;\n");
    write(repo.root / "run.log", "log\n");
    fs::last_write_time(repo.root / "shared" / "CrudErrors.js", fs::file_time_type::clock::now() + std::chrono::seconds(1));

    const auto changed = fresh::changedIgnoredFiles(repo.root.u8string(), since);
    ASSERT_EQ(changed.size(), 1u) << ::testing::PrintToString(changed);
    EXPECT_EQ(changed[0], "shared/CrudErrors.js");

    const fs::path dest = fs::temp_directory_path() / perProcess("gaia_fresh_copy");
    const fresh::CleanCopy copy = fresh::makeCleanCopy(repo.root.u8string(), dest.u8string(), changed);
    ASSERT_TRUE(copy.error.empty()) << copy.error;
    ASSERT_EQ(copy.dir, dest.u8string());
    // Tracked edits and new files are there; the rebuilt ignored file is not; dependencies are linked.
    EXPECT_EQ(read(dest / "shared" / "CrudErrors.ts"), "export const A = 1;\nexport const CURSOR = 2;\n");
    EXPECT_EQ(read(dest / "src" / "cursor.ts"), "export const c = 1;\n");
    EXPECT_FALSE(fs::exists(dest / "shared" / "CrudErrors.js"));
    EXPECT_TRUE(fs::exists(dest / "node_modules" / "dep" / "index.js"));
    EXPECT_EQ(copy.untracked, std::vector<std::string>{"src/cursor.ts"});

    const std::string diff = fresh::changeDiff(copy, "", 100000);
    EXPECT_NE(diff.find("+export const CURSOR = 2;"), std::string::npos) << diff;
    EXPECT_NE(diff.find("src/cursor.ts"), std::string::npos) << diff;
    EXPECT_EQ(diff.find("node_modules"), std::string::npos) << diff;

    // What a later step adds shows in the copy's status, and the project is untouched by the copy.
    const auto before = fresh::statusLines(copy.dir);
    write(dest / "tests" / "gaia_review_cursor.test.ts", "test('x', () => {});\n");
    const auto after = fresh::statusLines(copy.dir);
    EXPECT_EQ(after.size(), before.size() + 1) << ::testing::PrintToString(after);
    EXPECT_FALSE(fs::exists(repo.root / "tests" / "gaia_review_cursor.test.ts"));

    std::error_code ec;
    fs::remove_all(dest, ec);
    EXPECT_TRUE(fs::exists(repo.root / "node_modules" / "dep" / "index.js")) << "removing the copy keeps what it linked";
}

// The user's own uncommitted edits from before the run are not the agent's change.
TEST(FreshCheck, TheDiffIsAgainstTheProjectAsTheTurnBegan) {
    if (!haveGit()) GTEST_SKIP() << "git is not installed";
    Repo repo("gaia_fresh_dirty");
    write(repo.root / "src" / "app.ts", "import { A } from '../shared/CrudErrors';\n// the user's own edit\n");
    const fresh::TreeState start = fresh::treeState(repo.root.u8string());
    ASSERT_TRUE(start.trackedChanges);
    const std::string base = fresh::turnBase(repo.root.u8string(), start);
    EXPECT_NE(base, fresh::headCommit(repo.root.u8string())) << "a dirty tree is snapshotted";
    EXPECT_EQ(read(repo.root / "src" / "app.ts"), "import { A } from '../shared/CrudErrors';\n// the user's own edit\n")
        << "taking the snapshot changes nothing";
    write(repo.root / "shared" / "CrudErrors.ts", "export const A = 2;\n");  // the agent's change

    const fs::path dest = fs::temp_directory_path() / perProcess("gaia_fresh_dirty_copy");
    const fresh::CleanCopy copy = fresh::makeCleanCopy(repo.root.u8string(), dest.u8string(), {});
    ASSERT_TRUE(copy.error.empty()) << copy.error;
    EXPECT_EQ(read(dest / "src" / "app.ts"), read(repo.root / "src" / "app.ts")) << "the copy has the whole tree";
    const std::string diff = fresh::changeDiff(copy, base, 100000);
    EXPECT_NE(diff.find("+export const A = 2;"), std::string::npos) << diff;
    EXPECT_EQ(diff.find("the user's own edit"), std::string::npos) << diff;
    std::error_code ec;
    fs::remove_all(dest, ec);

    Repo clean("gaia_fresh_clean_base");
    const fresh::TreeState cleanStart = fresh::treeState(clean.root.u8string());
    EXPECT_FALSE(cleanStart.trackedChanges);
    EXPECT_EQ(fresh::turnBase(clean.root.u8string(), cleanStart), fresh::headCommit(clean.root.u8string()))
        << "a clean tree needs no stash";
}

// What a clean copy can't hold, or would take too long to make, is not checked rather than misjudged.
// Submodules and LFS files: a copy is made without them (a reviewer can still work in it) and says so,
// so no test is rerun there.
TEST(FreshCheck, NoCopyOfWhatACopyWouldGetWrong) {
    if (!haveGit()) GTEST_SKIP() << "git is not installed";
    const fs::path dest = fs::temp_directory_path() / perProcess("gaia_fresh_nope");
    {
        Repo repo("gaia_fresh_submodules");
        write(repo.root / ".gitmodules", "[submodule \"lib\"]\n\tpath = lib\n\turl = ../lib\n");
        const fresh::CleanCopy copy = fresh::makeCleanCopy(repo.root.u8string(), dest.u8string(), {});
        EXPECT_FALSE(copy.dir.empty()) << copy.error;
        EXPECT_NE(copy.partial.find("submodules"), std::string::npos) << copy.partial;
        fresh::removeTree(dest.u8string());
    }
    {
        Repo repo("gaia_fresh_lfs");
        write(repo.root / ".gitattributes", "*.bin filter=lfs diff=lfs merge=lfs -text\n");
        const fresh::CleanCopy copy = fresh::makeCleanCopy(repo.root.u8string(), dest.u8string(), {});
        EXPECT_FALSE(copy.dir.empty()) << copy.error;
        EXPECT_NE(copy.partial.find("LFS"), std::string::npos) << copy.partial;
        fresh::removeTree(dest.u8string());
    }
    {
        Repo repo("gaia_fresh_bignew");
        {
            std::ofstream big(repo.root / "data.bin", std::ios::binary);
            big.seekp(21 * 1024 * 1024);
            big.put('x');
        }
        const fresh::CleanCopy copy = fresh::makeCleanCopy(repo.root.u8string(), dest.u8string(), {});
        EXPECT_NE(copy.error.find("too large to copy (data.bin)"), std::string::npos) << copy.error;
    }
    std::error_code ec;
    fs::remove_all(dest, ec);
}

// One private folder per turn: never a predictable name another run shares.
TEST(FreshCheck, EachTurnGetsItsOwnPrivateFolder) {
    const std::string a = fresh::privateTempDir("gaia-check-");
    const std::string b = fresh::privateTempDir("gaia-check-");
    ASSERT_FALSE(a.empty());
    ASSERT_FALSE(b.empty());
    EXPECT_NE(a, b);
    EXPECT_TRUE(fs::is_directory(a));
#ifndef _WIN32
    const fs::perms p = fs::status(a).permissions();
    EXPECT_EQ(p & (fs::perms::group_all | fs::perms::others_all), fs::perms::none);
#endif
    std::error_code ec;
    fs::remove_all(a, ec);
    fs::remove_all(b, ec);
}

TEST(FreshCheck, NoRepositoryNoCopy) {
    if (!haveGit()) GTEST_SKIP() << "git is not installed";
    const fs::path plain = fs::temp_directory_path() / perProcess("gaia_fresh_plain");
    fs::create_directories(plain);
    const fresh::CleanCopy copy =
        fresh::makeCleanCopy(plain.u8string(), (plain.parent_path() / perProcess("gaia_fresh_nocopy")).u8string(), {});
    if (fresh::gitRoot(plain.u8string()).empty()) EXPECT_FALSE(copy.error.empty());
    std::error_code ec;
    fs::remove_all(plain, ec);
}

// Whether a turn changed anything is read from the tree, not from its commands: a write, an edit or a
// deletion counts; reading, and writing only what git ignores (dependencies, builds), doesn't.
TEST(FreshCheck, TheTreeTellsWhetherATurnChangedAnything) {
    if (!haveGit()) GTEST_SKIP() << "git is not installed";
    Repo repo("gaia_fresh_tree");
    const std::string root = repo.root.u8string();
    const fresh::TreeState start = fresh::treeState(root);
    ASSERT_TRUE(start.known);
    EXPECT_FALSE(fresh::treeChanged(start, fresh::treeState(root))) << "nothing done";
    (void)read(repo.root / "src" / "app.ts");
    write(repo.root / "node_modules" / "dep" / "extra.js", "1\n");
    write(repo.root / "shared" / "CrudErrors.js", "exports.A = 2;\n");  // ignored build output
    EXPECT_FALSE(fresh::treeChanged(start, fresh::treeState(root))) << "only what git ignores";
    write(repo.root / "src" / "new.ts", "export {};\n");
    const fresh::TreeState added = fresh::treeState(root);
    EXPECT_TRUE(fresh::treeChanged(start, added)) << "a new file";
    write(repo.root / "src" / "new.ts", "export const b = 1;\n");
    EXPECT_TRUE(fresh::treeChanged(added, fresh::treeState(root))) << "a file already new, edited again";
    fs::remove(repo.root / "src" / "new.ts");
    fs::remove(repo.root / "src" / "app.ts");
    EXPECT_TRUE(fresh::treeChanged(start, fresh::treeState(root))) << "a tracked file deleted";
    EXPECT_TRUE(fresh::treeChanged(fresh::TreeState{}, start)) << "not known: taken as changed";
}

// A turn that commits or stashes its change changed something, though `git status` is empty again.
TEST(FreshCheck, ACommitOrAStashIsAChange) {
    if (!haveGit()) GTEST_SKIP() << "git is not installed";
    Repo repo("gaia_fresh_commit");
    const std::string root = repo.root.u8string();
    const fresh::TreeState start = fresh::treeState(root);
    ASSERT_TRUE(start.known);
    write(repo.root / "src" / "app.ts", "export const changed = 1;\n");
    ASSERT_EQ(git(repo.root, "-c user.email=t@t -c user.name=t commit -q -am change"), 0);
    EXPECT_TRUE(fresh::treeChanged(start, fresh::treeState(root))) << "committed";
    const fresh::TreeState committed = fresh::treeState(root);
    write(repo.root / "src" / "app.ts", "export const changed = 2;\n");
    ASSERT_EQ(git(repo.root, "-c user.email=t@t -c user.name=t stash -q"), 0);
    EXPECT_TRUE(fresh::treeChanged(committed, fresh::treeState(root))) << "stashed";
    const fresh::TreeState stashed = fresh::treeState(root);
    ASSERT_EQ(git(repo.root, "stash drop -q"), 0);
    EXPECT_TRUE(fresh::treeChanged(stashed, fresh::treeState(root))) << "a stash dropped";
}

namespace {
std::string stashOf(const fs::path& repo) {
    const ProcessResult r =
        ProcessRunner::run("git -C " + fresh::shellQuoted(repo.u8string()) + " rev-parse -q --verify refs/stash", 30000);
    return r.stdout_output.substr(0, r.stdout_output.find_first_of("\r\n"));
}
}  // namespace

// The stash is told by its commit, not by how many stashes there are: one dropped and another pushed
// is a change. Read from the repository's files: a loose ref, a packed one, or a linked work tree's
// shared folder.
TEST(FreshCheck, AStashSwappedForAnotherIsAChange) {
    if (!haveGit()) GTEST_SKIP() << "git is not installed";
    Repo repo("gaia_fresh_stash_swap");
    const std::string root = repo.root.u8string();
    write(repo.root / "src" / "app.ts", "export const changed = 1;\n");
    ASSERT_EQ(git(repo.root, "-c user.email=t@t -c user.name=t stash -q"), 0);
    const fresh::TreeState first = fresh::treeState(root);
    ASSERT_TRUE(first.known);
    EXPECT_NE(first.refs.find(stashOf(repo.root)), std::string::npos) << first.refs;
    ASSERT_EQ(git(repo.root, "stash drop -q"), 0);
    write(repo.root / "src" / "app.ts", "export const changed = 2;\n");
    ASSERT_EQ(git(repo.root, "-c user.email=t@t -c user.name=t stash -q"), 0);
    const fresh::TreeState second = fresh::treeState(root);
    EXPECT_TRUE(fresh::treeChanged(first, second)) << "one stash for another, the count the same";
    ASSERT_EQ(git(repo.root, "pack-refs --all"), 0);
    EXPECT_FALSE(fresh::treeChanged(second, fresh::treeState(root))) << "the same stash, packed";
    const fs::path sibling = repo.root.parent_path() / (repo.root.filename().u8string() + "_wt");
    fs::remove_all(sibling);
    ASSERT_EQ(git(repo.root, "worktree add -q --detach " + fresh::shellQuoted(sibling.u8string())), 0);
    const fresh::TreeState there = fresh::treeState(sibling.u8string());
    EXPECT_NE(there.refs.find(stashOf(repo.root)), std::string::npos) << "a linked work tree shares the stash: "
                                                                      << there.refs;
    std::error_code ec;
    git(repo.root, "worktree remove --force " + fresh::shellQuoted(sibling.u8string()));
    fs::remove_all(sibling, ec);
}

// A snapshot is one git process, stash or none (it was two without a stash).
TEST(FreshCheck, ASnapshotIsOneGitProcess) {
#ifdef _WIN32
    GTEST_SKIP() << "counts calls through a POSIX shell wrapper";
#else
    if (!haveGit()) GTEST_SKIP() << "git is not installed";
    Repo repo("gaia_fresh_one_call");
    const ProcessResult where = ProcessRunner::run("command -v git", 10000);
    const std::string real = where.stdout_output.substr(0, where.stdout_output.find_first_of("\r\n"));
    ASSERT_FALSE(real.empty());
    const fs::path bin = repo.root.parent_path() / (repo.root.filename().u8string() + "_bin");
    fs::remove_all(bin);
    const fs::path calls = bin / "calls";
    write(bin / "git", "#!/bin/sh\necho x >> '" + calls.u8string() + "'\nexec '" + real + "' \"$@\"\n");
    fs::permissions(bin / "git", fs::perms::owner_all);
    const char* old = std::getenv("PATH");
    const std::string saved = old ? old : "";
    auto count = [&](const std::string& what) {
        fs::remove(calls);
        setenv("PATH", (bin.u8string() + ":" + saved).c_str(), 1);
        const fresh::TreeState state = fresh::treeState(repo.root.u8string());
        setenv("PATH", saved.c_str(), 1);
        EXPECT_TRUE(state.known) << what;
        std::ifstream in(calls);
        size_t lines = 0;
        for (std::string line; std::getline(in, line);) ++lines;
        return lines;
    };
    EXPECT_EQ(count("no stash"), 1u);
    write(repo.root / "src" / "app.ts", "export const changed = 1;\n");
    ASSERT_EQ(git(repo.root, "-c user.email=t@t -c user.name=t stash -q"), 0);
    EXPECT_EQ(count("a stash"), 1u);
    std::error_code ec;
    fs::remove_all(bin, ec);
#endif
}

// Only HEAD and the stash count: a new branch at the same commit, or a commit on another branch from
// a sibling work tree, is not this turn's change.
TEST(FreshCheck, OtherBranchesMovingIsNoChange) {
    if (!haveGit()) GTEST_SKIP() << "git is not installed";
    Repo repo("gaia_fresh_branches");
    const std::string root = repo.root.u8string();
    const fresh::TreeState start = fresh::treeState(root);
    ASSERT_TRUE(start.known);
    ASSERT_EQ(git(repo.root, "checkout -q -b other"), 0);
    EXPECT_FALSE(fresh::treeChanged(start, fresh::treeState(root))) << "a new branch, no edit";
    const fs::path sibling = repo.root.parent_path() / (repo.root.filename().u8string() + "_wt");
    fs::remove_all(sibling);
    ASSERT_EQ(git(repo.root, "worktree add -q -b side " + fresh::shellQuoted(sibling.u8string())), 0);
    write(sibling / "src" / "app.ts", "export const side = 1;\n");
    ASSERT_EQ(git(sibling, "-c user.email=t@t -c user.name=t commit -q -am side"), 0);
    EXPECT_FALSE(fresh::treeChanged(start, fresh::treeState(root))) << "a commit in a sibling work tree";
    std::error_code ec;
    git(repo.root, "worktree remove --force " + fresh::shellQuoted(sibling.u8string()));
    fs::remove_all(sibling, ec);
}

// Outside git a folder small enough is stamped file by file: an edit, a new file or a removed one is
// a change, a cache rewritten is not. Past the bound in files it is not known (the agent then goes by
// what the turn's commands could have written).
TEST(FreshCheck, OutsideGitASmallFolderIsStamped) {
    const fs::path dir = fs::temp_directory_path() / perProcess("gaia_fresh_nogit");
    fs::remove_all(dir);
    write(dir / "a.py", "x = 1\n");
    write(dir / "pkg" / "b.py", "y = 1\n");
    EXPECT_FALSE(fresh::treeState("").known);
    const fresh::TreeState start = fresh::folderState(dir.u8string());
    ASSERT_TRUE(start.known);
    EXPECT_EQ(start.files.size(), 2u);
    write(dir / "pkg" / "__pycache__" / "b.cpython-312.pyc", "bytes");
    EXPECT_FALSE(fresh::treeChanged(start, fresh::folderState(dir.u8string()))) << "a cache";
    write(dir / "pkg" / "b.py", "y = 22\n");
    const fresh::TreeState edited = fresh::folderState(dir.u8string());
    EXPECT_TRUE(fresh::treeChanged(start, edited)) << "an edit";
    write(dir / "c.py", "z = 1\n");
    const fresh::TreeState added = fresh::folderState(dir.u8string());
    EXPECT_TRUE(fresh::treeChanged(edited, added)) << "a new file";
    fs::remove(dir / "a.py");
    EXPECT_TRUE(fresh::treeChanged(added, fresh::folderState(dir.u8string()))) << "a file removed";
    EXPECT_FALSE(fresh::folderState(dir.u8string(), 1).known) << "past the bound";
    std::error_code ec;
    fs::remove_all(dir, ec);
}

// Removing a copy removes its links, never what they point to: a linked dependency folder of the
// project survives (on Windows a junction is not always seen as a link, and was followed).
TEST(FreshCheck, RemovingACopyLeavesWhatItsLinksPointTo) {
    const fs::path dir = fs::temp_directory_path() / perProcess("gaia_fresh_links");
    fs::remove_all(dir);
    write(dir / "project" / "node_modules" / "dep" / "keep.js", "1\n");
    write(dir / "copy" / "src" / "a.js", "2\n");
    std::error_code ec;
    fs::create_directory_symlink(dir / "project" / "node_modules", dir / "copy" / "node_modules", ec);
#ifdef _WIN32
    // Without the privilege for symbolic links, a junction, as the clean copy makes: fs::remove_all
    // goes into a junction and deletes what it points to.
    if (ec) {
        ec.clear();
        ASSERT_EQ(ProcessRunner::run("cmd /c mklink /J " + fresh::shellQuoted((dir / "copy" / "node_modules").u8string()) +
                                         " " + fresh::shellQuoted((dir / "project" / "node_modules").u8string()),
                                     30000)
                      .exitCode,
                  0);
    }
#endif
    if (ec) GTEST_SKIP() << "no symbolic links here: " << ec.message();
    ASSERT_TRUE(fs::exists(dir / "copy" / "node_modules" / "dep" / "keep.js"));
    fresh::removeTree((dir / "copy").u8string());
    EXPECT_FALSE(fs::exists(dir / "copy"));
    EXPECT_TRUE(fs::exists(dir / "project" / "node_modules" / "dep" / "keep.js"));
    fs::remove_all(dir, ec);
}

// Where only `*.pyc` is ignored, git (2.43 here) lists `__pycache__/` and the files in it: the folder is
// taken once and the copy is made. git 2.25 lists neither, and the copy is made without the cache.
TEST(FreshCheck, AFolderGitListsWithFilesInsideIsTakenOnce) {
    if (!haveGit()) GTEST_SKIP() << "git is not installed";
    const fs::path root = fs::temp_directory_path() / perProcess("gaia_fresh_pyc");
    fs::remove_all(root);
    write(root / ".gitignore", "*.pyc\n");
    write(root / "pkg" / "__init__.py", "x = 1\n");
    git(root, "init -q");
    git(root, "-c user.email=t@t -c user.name=t add -A");
    git(root, "-c user.email=t@t -c user.name=t commit -q -m base");
    write(root / "pkg" / "__pycache__" / "__init__.cpython-312.pyc", "bytes");
    const fs::path dest = root.parent_path() / (root.filename().u8string() + "_copy");
    const fresh::CleanCopy copy = fresh::makeCleanCopy(root.u8string(), dest.u8string(), {});
    EXPECT_FALSE(copy.dir.empty()) << copy.error;
    EXPECT_TRUE(fs::exists(dest / "pkg" / "__init__.py"));
    fresh::removeTree(dest.u8string());
    EXPECT_TRUE(fs::exists(root / "pkg" / "__pycache__" / "__init__.cpython-312.pyc"));
    std::error_code ec;
    fs::remove_all(root, ec);
}

// Caches a run only rebuilds are left out of the copy. A dependency folder is copied.
TEST(FreshCheck, RebuiltCachesAreLeftOut) {
    if (!haveGit()) GTEST_SKIP() << "git is not installed";
    const fs::path root = fs::temp_directory_path() / perProcess("gaia_fresh_caches");
    fs::remove_all(root);
    write(root / ".gitignore", "__pycache__/\n.pytest_cache/\nnode_modules/\n");
    for (int i = 0; i < 3; ++i) write(root / ("pkg" + std::to_string(i)) / "__init__.py", "x = 1\n");
    git(root, "init -q");
    git(root, "-c user.email=t@t -c user.name=t add -A");
    git(root, "-c user.email=t@t -c user.name=t commit -q -m base");
    for (int i = 0; i < 3; ++i) {
        write(root / ("pkg" + std::to_string(i)) / "__pycache__" / "__init__.cpython-312.pyc", "bytes");
    }
    write(root / ".pytest_cache" / "v" / "cache" / "lastfailed", "{}");
    write(root / "node_modules" / "dep" / "index.js", "module.exports = 1;\n");
    const fs::path dest = root.parent_path() / (root.filename().u8string() + "_copy");
    const fresh::CleanCopy copy = fresh::makeCleanCopy(root.u8string(), dest.u8string(), {});
    ASSERT_FALSE(copy.dir.empty()) << copy.error;
    EXPECT_EQ(copy.copied, std::vector<std::string>{"node_modules"});
    // Round 15: each file keeps its time, so a make in the copy rebuilds what it would in the project.
    std::error_code tec;
    EXPECT_EQ(fs::last_write_time(dest / "node_modules" / "dep" / "index.js", tec),
              fs::last_write_time(root / "node_modules" / "dep" / "index.js", tec));
    EXPECT_FALSE(fs::exists(dest / "pkg0" / "__pycache__"));
    EXPECT_TRUE(fs::exists(dest / "node_modules" / "dep" / "index.js"));
    fresh::removeTree(dest.u8string());
    std::error_code ec;
    fs::remove_all(root, ec);
}

// Round 8: an ignored build folder a generator wrote (CMake's cache, Ninja's build file) is named:
// its files hold the project's paths, so a build in the copy would build the project or fail.
TEST(FreshCheck, AGeneratedBuildFolderIsNamed) {
    if (!haveGit()) GTEST_SKIP() << "git is not installed";
    const fs::path root = fs::temp_directory_path() / perProcess("gaia_fresh_cmake");
    fs::remove_all(root);
    write(root / ".gitignore", "build/\nnode_modules/\n");
    write(root / "lib.c", "int f(void) { return 1; }\n");
    git(root, "init -q");
    git(root, "-c user.email=t@t -c user.name=t add -A");
    git(root, "-c user.email=t@t -c user.name=t commit -q -m base");
    write(root / "node_modules" / "dep" / "index.js", "module.exports = 1;\n");
    const fs::path dest = root.parent_path() / (root.filename().u8string() + "_copy");
    {
        const fresh::CleanCopy copy = fresh::makeCleanCopy(root.u8string(), dest.u8string(), {});
        ASSERT_FALSE(copy.dir.empty()) << copy.error;
        EXPECT_TRUE(copy.generatedBuilds.empty()) << "a dependency folder is no build";
        fresh::removeTree(dest.u8string());
    }
    write(root / "build" / "CMakeCache.txt", "CMAKE_HOME_DIRECTORY:INTERNAL=" + root.u8string() + "\n");
    {
        const fresh::CleanCopy copy = fresh::makeCleanCopy(root.u8string(), dest.u8string(), {});
        ASSERT_FALSE(copy.dir.empty()) << copy.error;
        EXPECT_EQ(copy.generatedBuilds, std::vector<std::string>{"build"});
        fresh::removeTree(dest.u8string());
    }
    // Round 9: nested (a CMake preset's out/build/<preset>) and a second folder are named too; a
    // native addon's build inside a dependency folder is not.
    write(root / ".gitignore", "build/\nbuild-rel/\nout/\nnode_modules/\n");
    git(root, "-c user.email=t@t -c user.name=t commit -q -am ignore");
    write(root / "out" / "build" / "x64" / "CMakeCache.txt", "x\n");
    write(root / "build-rel" / "build.ninja", "x\n");
    write(root / "node_modules" / "addon" / "build" / "build.ninja", "x\n");
    {
        const fresh::CleanCopy copy = fresh::makeCleanCopy(root.u8string(), dest.u8string(), {});
        ASSERT_FALSE(copy.dir.empty()) << copy.error;
        std::vector<std::string> builds = copy.generatedBuilds;
        std::sort(builds.begin(), builds.end());
        EXPECT_EQ(builds, (std::vector<std::string>{"build", "build-rel", "out/build/x64"}));
        fresh::removeTree(dest.u8string());
    }
    std::error_code ec;
    fs::remove_all(root, ec);
}

// Round 12: a build in the project itself is named, configure's too: `make check` in the copy first
// runs automake's rules, which rerun configure when configure.ac (checked out fresh) is newer than
// config.status, and configure wrote config.status through the link into the project (round 12's
// copy). A rerun never changes the project: none runs with such a build in the project.
TEST(FreshCheck, AConfigureBuildInTheProjectIsNotRebuiltFromTheCopy) {
#ifdef _WIN32
    GTEST_SKIP() << "make and symbolic links";
#else
    if (!haveGit()) GTEST_SKIP() << "git is not installed";
    if (ProcessRunner::run("make --version", 10000).exitCode != 0) GTEST_SKIP() << "make is not installed";
    const fs::path root = fs::temp_directory_path() / perProcess("gaia_fresh_intree");
    fs::remove_all(root);
    write(root / ".gitignore", "Makefile\nconfig.status\n");
    write(root / "configure.ac", "AC_INIT([t], [1])\n");
    write(root / "configure", "#!/bin/sh\npwd > config.status\n");
    git(root, "init -q");
    git(root, "-c user.email=t@t -c user.name=t add -A");
    git(root, "-c user.email=t@t -c user.name=t commit -q -m base");
    // What configure and automake leave: a Makefile that remakes config.status from configure.ac.
    write(root / "Makefile", "check: config.status\n\t@echo checked\nconfig.status: configure.ac\n\tsh ./configure\n");
    write(root / "config.status", root.u8string() + "\n");
    const auto anHourAgo = fs::file_time_type::clock::now() - std::chrono::hours(1);
    fs::last_write_time(root / "Makefile", anHourAgo);
    fs::last_write_time(root / "config.status", anHourAgo);
    const std::string before = read(root / "config.status");
    const fs::path dest = root.parent_path() / (root.filename().u8string() + "_copy");
    {
        const fresh::CleanCopy copy = fresh::makeCleanCopy(root.u8string(), dest.u8string(), {});
        ASSERT_FALSE(copy.dir.empty()) << copy.error;
        EXPECT_EQ(copy.generatedBuilds, std::vector<std::string>{"."});
        const std::optional<std::string> part = GaiaAgent::rerunPart("make check", root.u8string(), copy.generatedBuilds);
        if (part) ProcessRunner::run("cd " + fresh::shellQuoted(copy.dir) + " && " + *part, 30000);
        EXPECT_EQ(read(root / "config.status"), before) << "the rerun wrote into the project";
        EXPECT_FALSE(part.has_value());
        // Round 13: the reviewer runs the project's runner itself (`make check`): the copy has no build
        // of the project's to rerun configure into, so the project's files stay as they were.
        const auto state = ignoredState(root);
        ProcessRunner::run("cd " + fresh::shellQuoted(copy.dir) + " && make check; sh ./configure; make check", 30000);
        EXPECT_EQ(ignoredState(root), state) << "the reviewer's make check wrote into the project";
        fresh::removeTree(dest.u8string());
    }
    std::error_code ec;
    fs::remove_all(root, ec);
#endif
}

// Rounds 13-14: a run in the copy (a rerun, or the reviewer's commands) never writes into the project.
// Each command here writes where a real tool does: cargo's target/, a build folder CMake generated,
// CMake's in-tree Makefiles (which name the project's paths), a header a rule writes with `>`, vitest's
// cache in node_modules/.vite, a package's file in node_modules and in the virtualenv (round 14: the
// copy holds copies, not links). The project's files are byte for byte as before.
TEST(FreshCheck, ARunInTheCopyNeverWritesIntoTheProject) {
#ifdef _WIN32
    GTEST_SKIP() << "sh and symbolic links";
#else
    if (!haveGit()) GTEST_SKIP() << "git is not installed";
    const fs::path root = fs::temp_directory_path() / perProcess("gaia_fresh_writes");
    fs::remove_all(root);
    const std::string ignore = "target/\nrel/\ngen.h\nnode_modules/\n.venv/\napp.db\nlogs/\ntmp/\ndist/\ncoverage/\n"
                               "instance/\nbin/\ndata.bin\n";
    write(root / ".gitignore", ignore);
    write(root / "src" / "lib.rs", "pub fn a() {}\n");
    git(root, "init -q");
    git(root, "-c user.email=t@t -c user.name=t add -A");
    git(root, "-c user.email=t@t -c user.name=t commit -q -m base");
    write(root / "target" / "debug" / "app", "old\n");
    write(root / "rel" / "CMakeCache.txt", "CMAKE_HOME_DIRECTORY:INTERNAL=" + root.u8string() + "\n");
    write(root / "rel" / "Makefile", "all:\n\t@true\n");
    write(root / "gen.h", "#define V 1\n");
    write(root / "node_modules" / "pkg" / "index.js", "module.exports = 1;\n");  // no .vite yet
    write(root / ".venv" / "lib" / "gaia_mod.py", "x = 1\n");
    write(root / "app.db", std::string(2 * 1024 * 1024, 'x'));
    for (const char* folder : {"logs", "tmp", "dist", "coverage", "instance"}) write(root / folder / "keep", "old\n");
    write(root / "bin" / "tool", "#!/bin/sh\necho tool ran\n");
    fs::permissions(root / "bin" / "tool", fs::perms::owner_all);
    write(root / "data.bin", std::string(21 * 1024 * 1024, 'd'));
    write(root / "target" / "debug" / "deps" / "big.rlib", std::string(21 * 1024 * 1024, 'r'));
    const auto state = ignoredState(root);
    const fs::path dest = root.parent_path() / (root.filename().u8string() + "_copy");
    {
        const fresh::CleanCopy copy = fresh::makeCleanCopy(root.u8string(), dest.u8string(), {});
        ASSERT_FALSE(copy.dir.empty()) << copy.error;
        const fs::path c = fs::u8path(copy.dir);
        // What a run reads is there, copied, large files too; build output a run makes again is left
        // out, and the tests still rerun.
        EXPECT_EQ(read(c / "node_modules" / "pkg" / "index.js"), "module.exports = 1;\n");
        EXPECT_EQ(read(c / ".venv" / "lib" / "gaia_mod.py"), "x = 1\n");
        EXPECT_EQ(read(c / "gen.h"), "#define V 1\n");
        EXPECT_EQ(read(c / "app.db").size(), 2u * 1024 * 1024);
        EXPECT_EQ(fs::file_size(c / "data.bin"), 21u * 1024 * 1024);
        EXPECT_FALSE(fs::exists(c / "target"));
        EXPECT_NE(std::find(copy.leftOut.begin(), copy.leftOut.end(), "target"), copy.leftOut.end());
        EXPECT_TRUE(GaiaAgent::rerunsInCopy(copy));
        // A test that runs an ignored tool (bin/) runs it in the copy too: no false failure.
        const ProcessResult tool = ProcessRunner::run("cd " + fresh::shellQuoted(copy.dir) + " && ./bin/tool", 30000);
        EXPECT_EQ(tool.exitCode, 0) << tool.stderr_output;
        EXPECT_NE(tool.stdout_output.find("tool ran"), std::string::npos);
        // What real runs write, each where its tool does.
        const ProcessResult r = ProcessRunner::run(
            "cd " + fresh::shellQuoted(copy.dir) +
                " && mkdir -p target/debug && echo new > target/debug/app"
                " && mkdir -p rel && echo new > rel/CMakeCache.txt"
                " && echo '#define V 2' > gen.h"
                " && mkdir -p node_modules/.vite/vitest && echo new > node_modules/.vite/vitest/results.json"
                " && mkdir -p node_modules/.cache/babel && echo new > node_modules/.cache/babel/x.json"
                " && for f in logs tmp dist coverage instance; do echo new > $f/keep; echo new > $f/added; done"
                " && echo more >> app.db && echo more >> data.bin"
                " && echo 'module.exports = 2;' > node_modules/pkg/index.js && echo 'x = 2' > .venv/lib/gaia_mod.py"
                " && echo new > node_modules/pkg/added.js && rm -rf node_modules/pkg",
            30000);
        EXPECT_EQ(r.exitCode, 0) << r.stderr_output;
        if (ProcessRunner::run("python3 --version", 10000).exitCode == 0) {
            // A test importing a module from the virtualenv, in the copy's environment: no bytecode
            // written beside the module.
            std::string env;
            for (const auto& [name, value] : GaiaAgent::cleanCopyEnvironment()) env += name + "=" + value + " ";
            const ProcessResult py = ProcessRunner::run(
                "cd " + fresh::shellQuoted(copy.dir) + " && " + env +
                    "python3 -c \"import sys; sys.path.insert(0, '.venv/lib'); import gaia_mod\"",
                30000);
            EXPECT_EQ(py.exitCode, 0) << py.stderr_output;
        }
        EXPECT_EQ(ignoredState(root), state) << "a run in the copy wrote into the project";
        fresh::removeTree(dest.u8string());
    }
    // CMake run in the project itself: its Makefiles name the project's paths, so the copy has none.
    write(root / ".gitignore", ignore + "CMakeCache.txt\nMakefile\n");
    git(root, "-c user.email=t@t -c user.name=t commit -q -am ignore");
    write(root / "CMakeCache.txt", "CMAKE_HOME_DIRECTORY:INTERNAL=" + root.u8string() + "\n");
    write(root / "Makefile", "all:\n\tcd " + root.u8string() + " && echo rebuilt > gen.h\n");
    const auto inTree = ignoredState(root);
    {
        const fresh::CleanCopy copy = fresh::makeCleanCopy(root.u8string(), dest.u8string(), {});
        ASSERT_FALSE(copy.dir.empty()) << copy.error;
        EXPECT_EQ(read(fs::u8path(copy.dir) / "node_modules" / "pkg" / "index.js"), "module.exports = 1;\n");
        ProcessRunner::run("cd " + fresh::shellQuoted(copy.dir) + " && make", 30000);
        EXPECT_EQ(ignoredState(root), inTree) << "make in the copy built the project";
        fresh::removeTree(dest.u8string());
    }
    std::error_code ec;
    fs::remove_all(root, ec);
#endif
}

// Round 14: the copy's dependencies are copies, and what in them names the project names the copy: a
// virtualenv's scripts (`#!` and activate) and an editable install's .pth, and a symbolic link that
// points into the project. A link outside the project (the virtualenv's python) is kept. Writing
// through any of them in the copy leaves the project byte for byte as it was.
TEST(FreshCheck, WhatTheCopiedDependenciesNameIsTheCopy) {
#ifdef _WIN32
    GTEST_SKIP() << "sh and symbolic links";
#else
    if (!haveGit()) GTEST_SKIP() << "git is not installed";
    const fs::path root = fs::temp_directory_path() / perProcess("gaia_fresh_venv");
    fs::remove_all(root);
    write(root / ".gitignore", ".venv/\nnode_modules/\n");
    write(root / "src" / "pkg.py", "x = 1\n");
    git(root, "init -q");
    git(root, "-c user.email=t@t -c user.name=t add -A");
    git(root, "-c user.email=t@t -c user.name=t commit -q -m base");
    const std::string r = root.u8string();
    write(root / ".venv" / "pyvenv.cfg", "home = /usr/bin\n");
    write(root / ".venv" / "bin" / "tool", "#!" + r + "/.venv/bin/python\nimport sys\n");
    write(root / ".venv" / "bin" / "activate", "VIRTUAL_ENV=\"" + r + "/.venv\"\n");
    write(root / ".venv" / "lib" / "python3.12" / "site-packages" / "__editable__.pkg.pth", r + "/src\n");
    write(root / ".venv" / "lib" / "python3.12" / "site-packages" / "other.py", "# " + r + "\n");
    std::error_code ec;
    fs::create_symlink("/usr/bin/python3", root / ".venv" / "bin" / "python", ec);
    write(root / "node_modules" / "pkg" / "cli.js", "cli\n");
    fs::create_directories(root / "node_modules" / ".bin");
    fs::create_symlink(root / "node_modules" / "pkg" / "cli.js", root / "node_modules" / ".bin" / "abs", ec);
    fs::create_symlink("../pkg/cli.js", root / "node_modules" / ".bin" / "rel", ec);
    fs::create_directory_symlink(root / "src", root / "node_modules" / "src-link", ec);
    // Round 15: a new file (untracked, not ignored) that is a link into the project, too.
    fs::create_directory_symlink(root / "src", root / "new-link", ec);
    ASSERT_FALSE(ec) << ec.message();
    const auto state = ignoredState(root);
    const fs::path dest = root.parent_path() / (root.filename().u8string() + "_copy");
    const fresh::CleanCopy copy = fresh::makeCleanCopy(r, dest.u8string(), {});
    ASSERT_FALSE(copy.dir.empty()) << copy.error;
    const std::string d = copy.dir;
    const fs::path c = fs::u8path(d);
    EXPECT_EQ(read(c / ".venv" / "bin" / "tool"), "#!" + d + "/.venv/bin/python\nimport sys\n");
    EXPECT_EQ(read(c / ".venv" / "bin" / "activate"), "VIRTUAL_ENV=\"" + d + "/.venv\"\n");
    EXPECT_EQ(read(c / ".venv" / "lib" / "python3.12" / "site-packages" / "__editable__.pkg.pth"), d + "/src\n");
    EXPECT_EQ(read(c / ".venv" / "lib" / "python3.12" / "site-packages" / "other.py"), "# " + r + "\n")
        << "only scripts and .pth files are rewritten";
    EXPECT_EQ(fs::read_symlink(c / ".venv" / "bin" / "python", ec), fs::path("/usr/bin/python3"));
    EXPECT_EQ(fs::read_symlink(c / "node_modules" / ".bin" / "abs", ec), c / "node_modules" / "pkg" / "cli.js");
    EXPECT_EQ(fs::read_symlink(c / "node_modules" / ".bin" / "rel", ec), fs::path("../pkg/cli.js"));
    EXPECT_EQ(fs::read_symlink(c / "node_modules" / "src-link", ec), c / "src");
    EXPECT_EQ(fs::read_symlink(c / "new-link", ec), c / "src");
    const ProcessResult w = ProcessRunner::run(
        "cd " + fresh::shellQuoted(d) +
            " && echo new >> node_modules/.bin/abs && echo new >> node_modules/.bin/rel"
            " && echo new >> node_modules/src-link/pkg.py && echo new >> new-link/pkg.py && echo new >> .venv/bin/activate",
        30000);
    EXPECT_EQ(w.exitCode, 0) << w.stderr_output;
    EXPECT_EQ(ignoredState(root), state) << "a write in the copy reached the project";
    EXPECT_EQ(read(root / "src" / "pkg.py"), "x = 1\n");
    fresh::removeTree(d);
    fs::remove_all(root, ec);
#endif
}

// Round 14: ignored files over the limits are not copied, and no copy is made: a rerun without the
// project's dependencies would fail for that, not for the change. Said in the error (logged as not
// rechecked); never a link instead.
TEST(FreshCheck, IgnoredFilesTooLargeToCopyMakeNoCopy) {
    if (!haveGit()) GTEST_SKIP() << "git is not installed";
    const fs::path root = fs::temp_directory_path() / perProcess("gaia_fresh_large");
    fs::remove_all(root);
    write(root / ".gitignore", "node_modules/\n");
    write(root / "a.txt", "a\n");
    git(root, "init -q");
    git(root, "-c user.email=t@t -c user.name=t add -A");
    git(root, "-c user.email=t@t -c user.name=t commit -q -m base");
    for (int i = 0; i < 5; ++i) write(root / "node_modules" / ("p" + std::to_string(i)) / "index.js", std::string(1000, 'x'));
    const fs::path dest = root.parent_path() / (root.filename().u8string() + "_copy");
    {
        const fresh::CleanCopy copy = fresh::makeCleanCopy(root.u8string(), dest.u8string(), {}, 4000);
        EXPECT_TRUE(copy.dir.empty());
        EXPECT_NE(copy.error.find("too large to copy"), std::string::npos) << copy.error;
        EXPECT_FALSE(fs::exists(dest)) << "sized before the clone: nothing made";
    }
    {
        const fresh::CleanCopy copy = fresh::makeCleanCopy(root.u8string(), dest.u8string(), {}, 1u << 20, 6);
        EXPECT_TRUE(copy.dir.empty());
        EXPECT_NE(copy.error.find("6 files"), std::string::npos) << copy.error;
    }
    {
        const fresh::CleanCopy copy = fresh::makeCleanCopy(root.u8string(), dest.u8string(), {}, 1u << 20, 100);
        ASSERT_FALSE(copy.dir.empty()) << copy.error;
        EXPECT_EQ(copy.copiedBytes, 5000u);
        EXPECT_EQ(read(dest / "node_modules" / "p4" / "index.js").size(), 1000u);
        fresh::removeTree(dest.u8string());
    }
    std::error_code ec;
    fs::remove_all(dest, ec);
    fs::remove_all(root, ec);
}

// Rounds 15-17: a virtualenv's launchers (Scripts\*.exe on Windows) name the interpreter they start
// inside a binary, in whatever format made them: pip's in a `#!` line (quoted when the path has a space)
// before the zip of the script, uv's in a resource or before its length and "UVSC", ended by a NUL, a
// quote, a line end or the zip itself. The project's part of each is written as the copy's place from
// the launcher's own folder, the same length, so nothing in the binary moves and what follows is kept:
// `<launcher_dir>` in a `#!` line where the launcher knows the word, otherwise relative (uv reads it
// from its own folder). A `#!` line too short for that grows. A binary that names the project otherwise
// (another path, UTF-16) is removed and said (left out).
TEST(FreshCheck, AVirtualenvsLaunchersStartTheCopysPython) {
    if (!haveGit()) GTEST_SKIP() << "git is not installed";
    const fs::path root = fs::temp_directory_path() / perProcess("gaia_fresh_launch");
    fs::remove_all(root);
    write(root / ".gitignore", ".venv/\ndeep/\n");
    write(root / "a.py", "x = 1\n");
    git(root, "init -q");
    git(root, "-c user.email=t@t -c user.name=t add -A");
    git(root, "-c user.email=t@t -c user.name=t commit -q -m base");
    const fs::path dest = root.parent_path() / (root.filename().u8string() + "_copy");
    const std::string sep(1, static_cast<char>(fs::path::preferred_separator));
    const std::string r = root.u8string();
    const std::string stub("MZ\0\0stub", 8);
    std::string knows;  // "<launcher_dir>" in UTF-16, as pip's launcher holds it
    for (const char ch : std::string("<launcher_dir>")) knows += std::string{ch, '\0'};
    const std::string zip = std::string("PK\x03\x04" "local!", 10) + std::string("PK\x05\x06\0\0\0\0\0\0\0\0\0\0\0\0\0\0\0\0\0\0", 22);
    const std::string python = sep + ".venv" + sep + "Scripts" + sep + "python.exe";
    // The copy's place from the launcher's folder (`in`, .venv/Scripts by default), after `head`, padded to
    // the project's length, or longer where it can't be; what follows the project's part (`rest`) is kept.
    const auto placed = [&](const std::string& head, const fs::path& in, const std::string& rest) {
        const std::string up = dest.lexically_relative(dest / in).make_preferred().u8string();
        if (head.size() + up.size() > r.size()) return head + up + rest;
        const size_t pad = r.size() - head.size() - up.size();
        std::string fill;
        for (size_t i = 0; i + 1 < pad; i += 2) fill += "." + sep;
        return head + fill + up + (pad % 2 ? sep : "") + rest;
    };
    const auto padded = [&](const std::string& head) { return placed(head, fs::path(".venv") / "Scripts", python); };
    std::string wide;  // the interpreter's path as UTF-16
    for (const char ch : r + python) wide += std::string{ch, '\0'};
    fs::path deep = "deep";  // a launcher too deep for its `#!` line to keep its length
    for (int i = 0; i < 24; ++i) deep /= "d";
    const std::string deepPython = sep + (deep / ".venv" / "Scripts" / "python.exe").make_preferred().u8string();
    const std::string le32 = std::string("\x40\0\0\0", 4);
    write(root / ".venv" / "pyvenv.cfg", "home = /usr/bin\n");
    write(root / ".venv" / "Scripts" / "pip.exe", stub + knows + "#!" + r + python + "\r\n" + zip);
    write(root / ".venv" / "Scripts" / "old-uv.exe", stub + zip + r + python + le32 + "UVSC");
    write(root / ".venv" / "Scripts" / "uv.exe", stub + std::string(" \x05\0\0", 4) + r + python + std::string("\0\0", 2) + zip);
    write(root / ".venv" / "Scripts" / "uv13.exe", stub + r + python + zip);  // uv 0.13.8: the zip right after
    write(root / ".venv" / "Scripts" / "other.exe", stub + r + "2" + sep + "x" + std::string("\0tail", 5));
    write(root / ".venv" / "Scripts" / "plain.exe", stub + "no path here");
    write(root / ".venv" / "Scripts" / "pip-quoted.exe", stub + knows + "#!\"" + r + python + "\"\r\n" + zip);
    write(root / ".venv" / "Scripts" / "wide.exe", stub + wide + std::string("\0\0", 2));
    write(root / deep / ".venv" / "pyvenv.cfg", "home = /usr/bin\n");
    write(root / deep / ".venv" / "Scripts" / "pip.exe", stub + knows + "#!" + r + deepPython + "\r\n" + zip);
    const auto state = ignoredState(root);
    const fresh::CleanCopy copy = fresh::makeCleanCopy(r, dest.u8string(), {});
    ASSERT_FALSE(copy.dir.empty()) << copy.error;
    const fs::path s = fs::u8path(copy.dir) / ".venv" / "Scripts";
    EXPECT_EQ(read(s / "pip.exe"), stub + knows + "#!" + padded("<launcher_dir>" + sep) + "\r\n" + zip);
    EXPECT_EQ(read(s / "old-uv.exe"), stub + zip + padded("") + le32 + "UVSC");
    EXPECT_EQ(read(s / "uv.exe"), stub + std::string(" \x05\0\0", 4) + padded("") + std::string("\0\0", 2) + zip);
    EXPECT_EQ(read(s / "uv13.exe"), stub + padded("") + zip);
    EXPECT_FALSE(fs::exists(s / "other.exe"));
    EXPECT_EQ(read(s / "plain.exe"), stub + "no path here");
    EXPECT_EQ(read(s / "pip-quoted.exe"), stub + knows + "#!\"" + padded("<launcher_dir>" + sep) + "\"\r\n" + zip);
    EXPECT_FALSE(fs::exists(s / "wide.exe"));
    EXPECT_NE(std::find(copy.leftOut.begin(), copy.leftOut.end(), ".venv/Scripts/wide.exe"), copy.leftOut.end());
    EXPECT_EQ(read(fs::u8path(copy.dir) / deep / ".venv" / "Scripts" / "pip.exe"),
              stub + knows + "#!" + placed("<launcher_dir>" + sep, deep / ".venv" / "Scripts", deepPython) + "\r\n" + zip);
    EXPECT_NE(std::find(copy.leftOut.begin(), copy.leftOut.end(), ".venv/Scripts/other.exe"), copy.leftOut.end());
    EXPECT_EQ(ignoredState(root), state) << "the project's launchers changed";
    fresh::removeTree(copy.dir);
    std::error_code ec;
    fs::remove_all(root, ec);
}

// Rounds 16-17: a Python environment is known by what makes one (pyvenv.cfg, conda-meta), seen as the
// copy walks each entry: so every one, whatever its folder is called and however deep (.venv311,
// .direnv/python-3.12, a conda env, tools/py/envs/dev, node_modules/@scope/pkg/.venv, hatch's
// .hatch/env/virtual/<name>/dev), ignored or new, is pointed at the copy. A run through any of them in
// the copy leaves the project byte for byte as it was.
TEST(FreshCheck, EveryPythonEnvironmentIsPointedAtTheCopyWhateverItsName) {
#ifdef _WIN32
    GTEST_SKIP() << "sh";
#else
    if (!haveGit()) GTEST_SKIP() << "git is not installed";
    const fs::path root = fs::temp_directory_path() / perProcess("gaia_fresh_envs");
    fs::remove_all(root);
    write(root / ".gitignore", ".venv311/\n.direnv/\nenv.d/\nconda/\ntools/\nnode_modules/\n.hatch/\n");
    write(root / "src" / "pkg.py", "x = 1\n");
    git(root, "init -q");
    git(root, "-c user.email=t@t -c user.name=t add -A");
    git(root, "-c user.email=t@t -c user.name=t commit -q -m base");
    const std::string r = root.u8string();
    const auto envs = {".venv311", ".direnv/python-3.12", "env.d", "conda", "newenv", "tools/py/envs/dev",
                       "node_modules/@scope/pkg/.venv", ".hatch/env/virtual/vnpkg/dev"};
    for (const char* env : envs) {
        const fs::path e = root / fs::u8path(env);
        if (std::string(env) == "conda") {
            write(e / "conda-meta" / "history", "");
        } else {
            write(e / "pyvenv.cfg", "home = /usr/bin\n");
        }
        write(e / "bin" / "tool", "#!" + r + "/" + env + "/bin/python\n");
        write(e / "lib" / "python3.12" / "site-packages" / "__editable__.pkg.pth", r + "/src\n");
    }
    const auto state = ignoredState(root);
    const fs::path dest = root.parent_path() / (root.filename().u8string() + "_copy");
    const fresh::CleanCopy copy = fresh::makeCleanCopy(r, dest.u8string(), {});
    ASSERT_FALSE(copy.dir.empty()) << copy.error;
    const std::string d = copy.dir;
    for (const char* env : envs) {
        const fs::path e = fs::u8path(d) / fs::u8path(env);
        EXPECT_EQ(read(e / "bin" / "tool"), "#!" + d + "/" + env + "/bin/python\n") << env;
        EXPECT_EQ(read(e / "lib" / "python3.12" / "site-packages" / "__editable__.pkg.pth"), d + "/src\n") << env;
        const std::string pth = (e / "lib" / "python3.12" / "site-packages" / "__editable__.pkg.pth").u8string();
        const ProcessResult w = ProcessRunner::run("echo new >> \"$(head -1 " + fresh::shellQuoted(pth) + ")/pkg.py\"", 30000);
        EXPECT_EQ(w.exitCode, 0) << w.stderr_output;
    }
    EXPECT_EQ(ignoredState(root), state) << "a write through an environment in the copy reached the project";
    fresh::removeTree(d);
    std::error_code ec;
    fs::remove_all(root, ec);
#endif
}

// Round 17: build output the copy leaves out is copied in when asked (a rerun failed without it),
// within the copy's limits; what can't be copied in (a generated build, whose files name the project)
// stays left out.
TEST(FreshCheck, LeftOutBuildOutputIsAddedWithinTheLimits) {
    if (!haveGit()) GTEST_SKIP() << "git is not installed";
    const fs::path root = fs::temp_directory_path() / perProcess("gaia_fresh_add");
    fs::remove_all(root);
    write(root / ".gitignore", "target/\nbuild/\nnode_modules/\n");
    write(root / "a.txt", "a\n");
    git(root, "init -q");
    git(root, "-c user.email=t@t -c user.name=t add -A");
    git(root, "-c user.email=t@t -c user.name=t commit -q -m base");
    for (int i = 0; i < 5; ++i) write(root / "target" / "debug" / ("t" + std::to_string(i)), std::string(1000, 'x'));
    write(root / "build" / "CMakeCache.txt", "CMAKE_HOME_DIRECTORY:INTERNAL=" + root.u8string() + "\n");
    write(root / "node_modules" / "p" / "index.js", std::string(1000, 'x'));
    const fs::path dest = root.parent_path() / (root.filename().u8string() + "_copy");
    fresh::CleanCopy copy = fresh::makeCleanCopy(root.u8string(), dest.u8string(), {});
    ASSERT_FALSE(copy.dir.empty()) << copy.error;
    EXPECT_EQ(copy.leftOut, (std::vector<std::string>{"build", "target"}));
    EXPECT_EQ(copy.buildOutput, std::vector<std::string>{"target"});
    EXPECT_FALSE(fresh::addLeftOut(copy, root.u8string(), {}, copy.copiedBytes + 4000)) << "over the limit";
    EXPECT_EQ(copy.leftOut, (std::vector<std::string>{"build", "target"}));
    EXPECT_TRUE(fresh::addLeftOut(copy, root.u8string(), {}));
    EXPECT_EQ(read(dest / "target" / "debug" / "t4").size(), 1000u);
    EXPECT_EQ(copy.leftOut, std::vector<std::string>{"build"});
    EXPECT_FALSE(fs::exists(dest / "build")) << "a generated build is never copied in";
    EXPECT_EQ(copy.copiedBytes, 6000u);
    EXPECT_FALSE(fresh::addLeftOut(copy, root.u8string(), {})) << "nothing more to add";
    fresh::removeTree(copy.dir);
    std::error_code ec;
    fs::remove_all(root, ec);
}

// Round 18: build output copied in replaces what a rerun made there (its own .tox, whose links would
// clash), and each entry is copied whole or not at all: one that can't be (here a FIFO in it) is
// removed again and stays left out. And the ignored files the run changed that the copy would hold
// otherwise are `withheld`; those in what it leaves out anyway (a generated build) are not.
// Round 19: never under a link the rerun put above an entry (`sub`, into the project): that one stays
// left out, and the project's `sub/target` is untouched.
TEST(FreshCheck, LeftOutBuildOutputReplacesWhatIsThereWholeOrNotAtAll) {
#ifdef _WIN32
    GTEST_SKIP() << "symbolic links and a FIFO";
#else
    if (!haveGit()) GTEST_SKIP() << "git is not installed";
    const fs::path root = fs::temp_directory_path() / perProcess("gaia_fresh_whole");
    fs::remove_all(root);
    write(root / ".gitignore", "_build/\ntarget/\nbuild/\nconf/\nnotes.local\n");
    write(root / "a.txt", "a\n");
    write(root / "sub" / "keep.txt", "k\n");
    git(root, "init -q");
    git(root, "-c user.email=t@t -c user.name=t add -A");
    git(root, "-c user.email=t@t -c user.name=t commit -q -m base");
    write(root / "target" / "a.txt", "project");
    fs::create_directories(root / "target" / "py" / "bin");
    fs::create_symlink("/usr/bin/python3", root / "target" / "py" / "bin" / "python");
    write(root / "_build" / "ok.txt", "ok");
    write(root / "sub" / "target" / "x", "project's");
    ASSERT_EQ(ProcessRunner::run("mkfifo " + fresh::shellQuoted((root / "_build" / "pipe").u8string()), 10000).exitCode, 0);
    write(root / "build" / "CMakeCache.txt", "CMAKE_HOME_DIRECTORY:INTERNAL=" + root.u8string() + "\n");
    write(root / "build" / "gen.py", "v = 2\n");
    write(root / "conf" / "settings.local", "new\n");
    write(root / "notes.local", "new\n");
    const fs::path dest = root.parent_path() / (root.filename().u8string() + "_copy");
    fresh::CleanCopy copy =
        fresh::makeCleanCopy(root.u8string(), dest.u8string(), {"build/gen.py", "conf/settings.local", "notes.local"});
    ASSERT_FALSE(copy.dir.empty()) << copy.error;
    EXPECT_EQ(copy.withheld, (std::vector<std::string>{"notes.local", "conf/settings.local"}));
    EXPECT_EQ(copy.buildOutput, (std::vector<std::string>{"_build", "sub/target", "target"}));
    // What the first rerun made in the copy.
    write(dest / "target" / "a.txt", "rerun");
    write(dest / "target" / "stale", "x");
    fs::create_directories(dest / "target" / "py" / "bin");
    fs::create_symlink("/bin/sh", dest / "target" / "py" / "bin" / "python");
    fs::remove_all(dest / "sub");
    fs::create_directory_symlink(root / "sub", dest / "sub");
    EXPECT_TRUE(fresh::addLeftOut(copy, root.u8string(), {}));
    EXPECT_EQ(read(dest / "target" / "a.txt"), "project");
    EXPECT_FALSE(fs::exists(dest / "target" / "stale"));
    EXPECT_EQ(fs::read_symlink(dest / "target" / "py" / "bin" / "python"), fs::path("/usr/bin/python3"));
    EXPECT_FALSE(fs::exists(dest / "_build")) << "not copied whole: not there at all";
    EXPECT_EQ(read(root / "sub" / "target" / "x"), "project's");
    EXPECT_EQ(copy.leftOut, (std::vector<std::string>{"_build", "build", "sub/target"}));
    fresh::removeTree(copy.dir);
    std::error_code ec;
    fs::remove_all(root, ec);
#endif
}

// Round 15: a run that was killed leaves its check folder (with a copy of up to 2 GB): those older than
// the age given are removed at the next start; a newer one (another run's) is kept.
TEST(FreshCheck, StaleCheckFoldersAreRemoved) {
    const std::string prefix = perProcess("gaia-stale-test-") + "-";
    const fs::path temp = fs::temp_directory_path();
    const fs::path old = temp / (prefix + "old");
    const fs::path recent = temp / (prefix + "new");
    write(old / "clean" / "node_modules" / "x.js", "x");
    write(recent / "checklist.md", "x");
    std::error_code ec;
    fs::last_write_time(old, fs::file_time_type::clock::now() - std::chrono::hours(7), ec);
    if (ec) {
        fs::remove_all(old, ec);
        fs::remove_all(recent, ec);
        GTEST_SKIP() << "a folder's time can't be set here";
    }
    // Round 16: an old folder whose owner still runs (a turn over 6 hours) is kept; one whose owner is
    // gone is removed.
    const fs::path live = temp / (prefix + "live");
    const fs::path dead = temp / (prefix + "dead");
#ifdef _WIN32
    write(live / "owner.pid", std::to_string(GetCurrentProcessId()));
#else
    write(live / "owner.pid", std::to_string(getpid()));
#endif
    write(dead / "owner.pid", "999999999");
    for (const fs::path& f : {live, dead}) fs::last_write_time(f, fs::file_time_type::clock::now() - std::chrono::hours(7), ec);
    fresh::removeStaleTempDirs(prefix, std::chrono::hours(6));
    EXPECT_FALSE(fs::exists(old));
    EXPECT_TRUE(fs::exists(recent / "checklist.md"));
    EXPECT_TRUE(fs::exists(live / "owner.pid")) << "its owner still runs";
    EXPECT_FALSE(fs::exists(dead));
    fs::remove_all(live, ec);
    fs::remove_all(recent, ec);
    fs::remove_all(old, ec);
}

// Round 15: read-only files (git's objects in the copy) are removed too; on Windows they were left
// behind after every check.
TEST(FreshCheck, RemoveTreeRemovesReadOnlyFiles) {
    const fs::path dir = fs::temp_directory_path() / perProcess("gaia_fresh_readonly");
    fs::remove_all(dir);
    write(dir / ".git" / "objects" / "ab" / "cdef", "blob");
    fs::permissions(dir / ".git" / "objects" / "ab" / "cdef", fs::perms::owner_read | fs::perms::group_read);
    fresh::removeTree(dir.u8string());
    EXPECT_FALSE(fs::exists(dir));
    std::error_code ec;
    fs::remove_all(dir, ec);
}

// The copy is a clone whose `origin` was the project: removed, so a command run in the copy (a
// replayed `git push`, `git fetch`) can't reach the project through it. What changeDiff staged is
// listed by path.
TEST(FreshCheck, TheCopyCannotReachTheProjectThroughGit) {
    if (!haveGit()) GTEST_SKIP() << "git is not installed";
    Repo repo("gaia_fresh_noremote");
    write(repo.root / "src" / "app.ts", "export const changed = 1;\n");
    write(repo.root / "docs" / "guide.md", "new\n");
    const fs::path dest = fs::temp_directory_path() / perProcess("gaia_fresh_noremote_copy");
    const fresh::CleanCopy copy = fresh::makeCleanCopy(repo.root.u8string(), dest.u8string(), {});
    ASSERT_FALSE(copy.dir.empty()) << copy.error;
    const ProcessResult remotes = ProcessRunner::run("git -C " + fresh::shellQuoted(dest.u8string()) + " remote", 30000);
    EXPECT_EQ(remotes.stdout_output.find_first_not_of(" \r\n"), std::string::npos) << remotes.stdout_output;
    EXPECT_NE(git(dest, "push -q origin HEAD:refs/heads/from-copy"), 0);
    EXPECT_NE(git(repo.root, "rev-parse -q --verify refs/heads/from-copy"), 0) << "nothing pushed into the project";
    EXPECT_FALSE(fresh::changeDiff(copy, "", 100000).empty());
    std::vector<std::string> paths = fresh::changedPaths(copy, "");
    std::sort(paths.begin(), paths.end());
    EXPECT_EQ(paths, (std::vector<std::string>{"docs/guide.md", "src/app.ts"}));
    fresh::removeTree(dest.u8string());
}

// Untracked files the user had before the turn, untouched, are not the turn's change.
TEST(FreshCheck, UntrackedFilesFromBeforeTheTurnAreNotTheChange) {
    if (!haveGit()) GTEST_SKIP() << "git is not installed";
    Repo repo("gaia_fresh_untracked");
    const std::string root = repo.root.u8string();
    write(repo.root / "notes" / "mine.md", "the user's own notes\n");
    const fresh::TreeState start = fresh::treeState(root);
    write(repo.root / "src" / "added.ts", "export const added = 1;\n");  // the agent's change
    const std::vector<std::string> untouched = fresh::untouchedSince(start, fresh::treeState(root));
    EXPECT_EQ(untouched, std::vector<std::string>{"notes/mine.md"});
    const fs::path dest = fs::temp_directory_path() / perProcess("gaia_fresh_untracked_copy");
    const fresh::CleanCopy copy = fresh::makeCleanCopy(root, dest.u8string(), {});
    ASSERT_TRUE(copy.error.empty()) << copy.error;
    EXPECT_TRUE(fs::exists(dest / "notes" / "mine.md")) << "the copy still has it";
    const std::string diff = fresh::changeDiff(copy, fresh::turnBase(root, start), 100000, untouched);
    EXPECT_NE(diff.find("+export const added = 1;"), std::string::npos) << diff;
    EXPECT_EQ(diff.find("the user's own notes"), std::string::npos) << diff;
    EXPECT_FALSE(copy.copied.empty()) << "what git ignores is copied, and listed";
    std::error_code ec;
    fs::remove_all(dest, ec);
}
