// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The clean copy the unattended check reruns tests in, against a real git repository.

#include <gtest/gtest.h>

#include <chrono>
#include <filesystem>
#include <fstream>
#include <thread>

#include <gaia/process.h>

#include "../agents/gaiacpp/fresh_check.h"
#include "support/unique_temp.h"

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
TEST(FreshCheck, NoCopyOfWhatACopyWouldGetWrong) {
    if (!haveGit()) GTEST_SKIP() << "git is not installed";
    const fs::path dest = fs::temp_directory_path() / perProcess("gaia_fresh_nope");
    {
        Repo repo("gaia_fresh_submodules");
        write(repo.root / ".gitmodules", "[submodule \"lib\"]\n\tpath = lib\n\turl = ../lib\n");
        const fresh::CleanCopy copy = fresh::makeCleanCopy(repo.root.u8string(), dest.u8string(), {});
        EXPECT_TRUE(copy.dir.empty());
        EXPECT_NE(copy.error.find("submodules"), std::string::npos) << copy.error;
    }
    {
        Repo repo("gaia_fresh_lfs");
        write(repo.root / ".gitattributes", "*.bin filter=lfs diff=lfs merge=lfs -text\n");
        const fresh::CleanCopy copy = fresh::makeCleanCopy(repo.root.u8string(), dest.u8string(), {});
        EXPECT_NE(copy.error.find("LFS"), std::string::npos) << copy.error;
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

// Outside git the tree is not known: no walk at the turn's start, whatever the folder's size (the
// agent goes by what the turn's calls could have written).
TEST(FreshCheck, OutsideGitTheTreeIsNotKnown) {
    const fs::path dir = fs::temp_directory_path() / perProcess("gaia_fresh_nogit");
    fs::remove_all(dir);
    write(dir / "a.py", "x = 1\n");
    EXPECT_FALSE(fresh::treeState("").known);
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
// linked once and the copy is made (linking a file through the linked folder failed, and no copy was
// made). git 2.25 lists neither, and the copy is made without the cache.
TEST(FreshCheck, AFolderGitListsWithFilesInsideIsLinkedOnce) {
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
    EXPECT_TRUE(copy.notLinked.empty());
    EXPECT_TRUE(fs::exists(dest / "pkg" / "__init__.py"));
    fresh::removeTree(dest.u8string());
    EXPECT_TRUE(fs::exists(root / "pkg" / "__pycache__" / "__init__.cpython-312.pyc"));
    std::error_code ec;
    fs::remove_all(root, ec);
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
    EXPECT_FALSE(copy.linked.empty()) << "what the copy links to in the project is listed";
    std::error_code ec;
    fs::remove_all(dest, ec);
}
