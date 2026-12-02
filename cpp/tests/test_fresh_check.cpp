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

// A repository like DeepSWE eicrud's: tracked source, a git-ignored compiled copy, dependencies.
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
