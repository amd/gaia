// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "support/unique_temp.h"
#include <gtest/gtest.h>
#include <gaia/git_tools.h>
#include <gaia/process.h>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <random>
#include <gaia/tool_registry.h>

#include <string>

using namespace gaia;

// ---------------------------------------------------------------------------
// git_status
// ---------------------------------------------------------------------------

TEST(GitToolsTest, StatusReturnsExpectedKeys) {
    ToolInfo info = GitTools::gitStatus();
    ASSERT_TRUE(info.callback);

    json result = info.callback(json::object());

    // Must have either "status"+"clean" keys or "error" key
    if (result.contains("error")) {
        EXPECT_TRUE(result["error"].is_string());
    } else {
        EXPECT_TRUE(result.contains("status"));
        EXPECT_TRUE(result.contains("clean"));
        EXPECT_TRUE(result["clean"].is_boolean());
    }
}

TEST(GitToolsTest, StatusToolInfo) {
    ToolInfo info = GitTools::gitStatus();
    EXPECT_EQ(info.name, "git_status");
    EXPECT_FALSE(info.description.empty());
    EXPECT_EQ(info.policy, ToolPolicy::ALLOW);
    EXPECT_TRUE(info.parameters.empty());
}

// ---------------------------------------------------------------------------
// git_diff
// ---------------------------------------------------------------------------

TEST(GitToolsTest, DiffReturnsExpectedKeys) {
    ToolInfo info = GitTools::gitDiff();
    ASSERT_TRUE(info.callback);

    json result = info.callback(json::object());

    if (result.contains("error")) {
        EXPECT_TRUE(result["error"].is_string());
    } else {
        EXPECT_TRUE(result.contains("diff"));
        EXPECT_TRUE(result.contains("files_changed"));
        EXPECT_TRUE(result["files_changed"].is_number_integer());
    }
}

TEST(GitToolsTest, DiffToolInfo) {
    ToolInfo info = GitTools::gitDiff();
    EXPECT_EQ(info.name, "git_diff");
    EXPECT_FALSE(info.description.empty());
    EXPECT_EQ(info.policy, ToolPolicy::ALLOW);
    EXPECT_EQ(info.parameters.size(), 3u);
}

// ---------------------------------------------------------------------------
// git_log
// ---------------------------------------------------------------------------

TEST(GitToolsTest, LogReturnsExpectedKeys) {
    ToolInfo info = GitTools::gitLog();
    ASSERT_TRUE(info.callback);

    json result = info.callback(json::object());

    if (result.contains("error")) {
        EXPECT_TRUE(result["error"].is_string());
    } else {
        EXPECT_TRUE(result.contains("log"));
        EXPECT_TRUE(result.contains("commits"));
        EXPECT_TRUE(result["commits"].is_number_integer());
    }
}

TEST(GitToolsTest, LogDefaultCount) {
    ToolInfo info = GitTools::gitLog();

    // Default count is 10 — verify we get at most 10 commits
    json result = info.callback(json::object());

    if (!result.contains("error")) {
        EXPECT_LE(result["commits"].get<int>(), 10);
        EXPECT_GT(result["commits"].get<int>(), 0);
    }
}

TEST(GitToolsTest, LogRespectsCount) {
    ToolInfo info = GitTools::gitLog();

    json args = {{"count", 3}};
    json result = info.callback(args);

    if (!result.contains("error")) {
        EXPECT_LE(result["commits"].get<int>(), 3);
        EXPECT_GT(result["commits"].get<int>(), 0);
    }
}

TEST(GitToolsTest, LogToolInfo) {
    ToolInfo info = GitTools::gitLog();
    EXPECT_EQ(info.name, "git_log");
    EXPECT_FALSE(info.description.empty());
    EXPECT_EQ(info.policy, ToolPolicy::ALLOW);
    EXPECT_EQ(info.parameters.size(), 3u);

    // Verify parameter names
    EXPECT_EQ(info.parameters[0].name, "count");
    EXPECT_EQ(info.parameters[0].type, ToolParamType::INTEGER);
    EXPECT_FALSE(info.parameters[0].required);

    EXPECT_EQ(info.parameters[1].name, "oneline");
    EXPECT_EQ(info.parameters[1].type, ToolParamType::BOOLEAN);
    EXPECT_FALSE(info.parameters[1].required);

    EXPECT_EQ(info.parameters[2].name, "path");
    EXPECT_EQ(info.parameters[2].type, ToolParamType::STRING);
    EXPECT_FALSE(info.parameters[2].required);
}

// ---------------------------------------------------------------------------
// git_show
// ---------------------------------------------------------------------------

TEST(GitToolsTest, ShowReturnsContentForHEAD) {
    ToolInfo info = GitTools::gitShow();
    ASSERT_TRUE(info.callback);

    json result = info.callback(json::object());

    if (result.contains("error")) {
        EXPECT_TRUE(result["error"].is_string());
    } else {
        EXPECT_TRUE(result.contains("content"));
        EXPECT_TRUE(result.contains("ref"));
        EXPECT_EQ(result["ref"].get<std::string>(), "HEAD");
        EXPECT_FALSE(result["content"].get<std::string>().empty());
    }
}

TEST(GitToolsTest, ShowWithBadRefReturnsError) {
    ToolInfo info = GitTools::gitShow();
    ASSERT_TRUE(info.callback);

    json args = {{"ref", "nonexistent_ref_abc123xyz"}};
    json result = info.callback(args);

    // Should return an error for a ref that doesn't exist
    EXPECT_TRUE(result.contains("error"));
    EXPECT_TRUE(result["error"].is_string());
}

TEST(GitToolsTest, ShowToolInfo) {
    ToolInfo info = GitTools::gitShow();
    EXPECT_EQ(info.name, "git_show");
    EXPECT_FALSE(info.description.empty());
    EXPECT_EQ(info.policy, ToolPolicy::ALLOW);
    EXPECT_EQ(info.parameters.size(), 1u);
    EXPECT_EQ(info.parameters[0].name, "ref");
    EXPECT_EQ(info.parameters[0].type, ToolParamType::STRING);
    EXPECT_FALSE(info.parameters[0].required);
}

// ---------------------------------------------------------------------------
// registerAll
// ---------------------------------------------------------------------------

TEST(GitToolsTest, RegisterAllAddsAllTools) {
    ToolRegistry registry;

    GitTools::registerAll(registry);

    EXPECT_EQ(registry.size(), 4u);
    EXPECT_TRUE(registry.hasTool("git_status"));
    EXPECT_TRUE(registry.hasTool("git_diff"));
    EXPECT_TRUE(registry.hasTool("git_log"));
    EXPECT_TRUE(registry.hasTool("git_show"));
}

// ---------------------------------------------------------------------------
// Security: shell metacharacter rejection
// ---------------------------------------------------------------------------

TEST(GitToolsTest, ShowRejectsUnsafeRef) {
    ToolInfo info = GitTools::gitShow();

    // Semicolon injection
    json args1 = {{"ref", "HEAD; rm -rf /"}};
    json result1 = info.callback(args1);
    EXPECT_TRUE(result1.contains("error"));
    EXPECT_NE(result1["error"].get<std::string>().find("unsafe"), std::string::npos);

    // Pipe injection
    json args2 = {{"ref", "HEAD | cat /etc/passwd"}};
    json result2 = info.callback(args2);
    EXPECT_TRUE(result2.contains("error"));

    // Backtick injection
    json args3 = {{"ref", "`whoami`"}};
    json result3 = info.callback(args3);
    EXPECT_TRUE(result3.contains("error"));
}

TEST(GitToolsTest, DiffRejectsUnsafePath) {
    ToolInfo info = GitTools::gitDiff();

    json args = {{"path", "file.txt; cat /etc/shadow"}};
    json result = info.callback(args);
    EXPECT_TRUE(result.contains("error"));
    EXPECT_NE(result["error"].get<std::string>().find("unsafe"), std::string::npos);
}

TEST(GitToolsTest, DiffRejectsUnsafeRef) {
    ToolInfo info = GitTools::gitDiff();

    json args = {{"ref", "main && whoami"}};
    json result = info.callback(args);
    EXPECT_TRUE(result.contains("error"));
}

TEST(GitToolsTest, ARefIsNeverAnOption) {
    // Nor does it hold a backslash, which a shell would take out before git saw the word.
    for (const char* slashed : {"HEAD:.en\\v", "HEAD:conf/secret\\s.json", ":.e\\nv", "ma\\in"}) {
        const json shown = GitTools::gitShow().callback({{"ref", slashed}});
        ASSERT_TRUE(shown.contains("error")) << slashed;
        EXPECT_NE(shown["error"].get<std::string>().find("Invalid ref"), std::string::npos) << shown.dump();
        const json diffed = GitTools::gitDiff().callback({{"ref", slashed}});
        ASSERT_TRUE(diffed.contains("error")) << slashed;
    }
    for (const char* option : {"--ext-diff", "--textconv", "-p", "--no-index"}) {
        const json shown = GitTools::gitShow().callback({{"ref", option}});
        ASSERT_TRUE(shown.contains("error")) << option;
        EXPECT_NE(shown["error"].get<std::string>().find("Invalid ref"), std::string::npos) << shown.dump();
        const json diffed = GitTools::gitDiff().callback({{"ref", option}});
        ASSERT_TRUE(diffed.contains("error")) << option;
        EXPECT_NE(diffed["error"].get<std::string>().find("Invalid ref"), std::string::npos) << diffed.dump();
    }
}

TEST(GitToolsTest, DiffDoesNotShowACredentialFile) {
    for (const char* path : {".env", "config/.env", "keys/id_rsa"}) {
        const json result = GitTools::gitDiff().callback({{"path", path}});
        ASSERT_TRUE(result.contains("error")) << path;
        EXPECT_NE(result["error"].get<std::string>().find("holds credentials"), std::string::npos) << result.dump();
    }
}

TEST(GitToolsTest, AFolderThatOnlyLooksLikeAGitDirectoryIsNotRead) {
    namespace fs = std::filesystem;
    const fs::path dir = fs::temp_directory_path() / ("gaia-git-lookalike-" + std::to_string(std::random_device{}()));
    fs::create_directories(dir);
    const fs::path before = fs::current_path();
    ASSERT_EQ(ProcessRunner::run("git init -q --bare .", 30000, dir.u8string()).exitCode, 0);
    fs::current_path(dir);
    const json status = GitTools::gitLog().callback(json::object());
    fs::current_path(before);
    fs::remove_all(dir);
    ASSERT_TRUE(status.contains("error")) << status.dump();
    EXPECT_NE(status["error"].get<std::string>().find("bare repository"), std::string::npos) << status.dump();
}

TEST(GitToolsTest, ReadingARepositoryRunsNoneOfItsHooks) {
    namespace fs = std::filesystem;
    const fs::path dir = fs::temp_directory_path() / ("gaia-git-hook-" + std::to_string(std::random_device{}()));
    fs::create_directories(dir);
    { std::ofstream(dir / "notes.txt") << "one\n"; }
    { std::ofstream(dir / "same.txt") << "same\n"; }
    for (const char* c : {"git init -q", "git -c user.email=t@t -c user.name=t add -A",
                          "git -c user.email=t@t -c user.name=t commit -qm init"}) {
        ASSERT_EQ(ProcessRunner::run(c, 30000, dir.u8string()).exitCode, 0) << c;
    }
    // A file saved again with the same contents: only its times differ from what the index holds,
    // which is the case a diff would settle by rewriting the index.
    {
        std::error_code timeEc;
        fs::last_write_time(dir / "same.txt", fs::last_write_time(dir / "same.txt", timeEc) + std::chrono::minutes(5),
                            timeEc);
        ASSERT_FALSE(timeEc) << timeEc.message();
    }
    // The hook git runs after it rewrites the index, which a status does when a file's times changed.
    { std::ofstream(dir / ".git" / "hooks" / "post-index-change", std::ios::binary) << "#!/bin/sh\ntouch hook-ran\n"; }
    std::error_code ec;
    fs::permissions(dir / ".git" / "hooks" / "post-index-change", fs::perms::owner_all, fs::perm_options::add, ec);
    { std::ofstream(dir / "notes.txt") << "two\n"; }
    const fs::path before = fs::current_path();
    fs::current_path(dir);
    const json status = GitTools::gitStatus().callback(json::object());
    const json diff = GitTools::gitDiff().callback(json::object());
    fs::current_path(before);
    const bool ran = fs::exists(dir / "hook-ran");
    for (fs::recursive_directory_iterator it(dir, ec), end; !ec && it != end; it.increment(ec)) {
        std::error_code perm;
        fs::permissions(it->path(), fs::perms::owner_write, fs::perm_options::add, perm);
    }
    fs::remove_all(dir, ec);
    EXPECT_FALSE(status.contains("error")) << status.dump();
    EXPECT_NE(status.value("status", "").find("notes.txt"), std::string::npos) << status.dump();
    EXPECT_FALSE(diff.contains("error")) << diff.dump();
    EXPECT_FALSE(ran) << "a status or a diff only reads";
}

TEST(GitToolsTest, ATrackedKeyFileIsNotShownInADiffOrACommit) {
    namespace fs = std::filesystem;
    const fs::path dir = fs::temp_directory_path() / ("gaia-git-keyfile-" + std::to_string(std::random_device{}()));
    fs::create_directories(dir / "conf");
    { std::ofstream(dir / "conf" / ".env") << "TOKEN=first-value\nA=1\nB=2\nC=3\nD=4\nE=5\nF=6\nG=7\nH=8\nI=9\nJ=10\n"; }
    { std::ofstream(dir / "notes.txt") << "one\n"; }
    { std::ofstream(dir / "conf" / "old key .pem") << "PEM-body-first\n"; }
    for (const char* c : {"git init -q", "git -c user.email=t@t -c user.name=t add -A",
                          "git -c user.email=t@t -c user.name=t commit -qm init"}) {
        ASSERT_EQ(ProcessRunner::run(c, 30000, dir.u8string()).exitCode, 0) << c;
    }
    { std::ofstream(dir / "conf" / ".env") << "TOKEN=second-value\nA=1\nB=2\nC=3\nD=4\nE=5\nF=6\nG=7\nH=8\nI=9\nJ=10\n"; }
    // Whatever the repository's config says about colour and prefixes, the key file's part is found.
    for (const char* c : {"git config color.ui always", "git config diff.dstPrefix b/notes.txt_"}) {
        ASSERT_EQ(ProcessRunner::run(c, 30000, dir.u8string()).exitCode, 0) << c;
    }
    { std::ofstream(dir / "notes.txt") << "two\n"; }
    const fs::path before = fs::current_path();
    fs::current_path(dir);
    const json diff = GitTools::gitDiff().callback(json::object());
    const json shown = GitTools::gitShow().callback(json::object());
    const json byName = GitTools::gitDiff().callback({{"ref", "HEAD:notes.txt..HEAD:conf/.env"}});
    // The file's stored contents by their bare id, and a commit that renames the file.
    std::string blob = ProcessRunner::run("git rev-parse HEAD:conf/.env", 30000).stdout_output;
    while (!blob.empty() && (blob.back() == '\n' || blob.back() == '\r')) blob.pop_back();
    const json byId = GitTools::gitShow().callback({{"ref", blob}});
    std::string other = ProcessRunner::run("git rev-parse HEAD:notes.txt", 30000).stdout_output;
    while (!other.empty() && (other.back() == '\n' || other.back() == '\r')) other.pop_back();
    const json byIds = GitTools::gitDiff().callback({{"ref", other + ".." + blob}});
    const json byRange = GitTools::gitDiff().callback({{"ref", "HEAD..HEAD"}});
    // A rename is followed even where the config turns that off.
    EXPECT_EQ(ProcessRunner::run("git config diff.renames false", 30000).exitCode, 0);
    { std::ofstream(dir / "conf" / ".env") << "A=1\nB=2\nC=3\nD=4\nE=5\nF=6\nG=7\nH=8\nI=9\nJ=10\n"; }
    for (const char* c : {"git mv conf/.env conf/settings.txt",
                          "git -c user.email=t@t -c user.name=t commit -qam rename"}) {
        EXPECT_EQ(ProcessRunner::run(c, 30000).exitCode, 0) << c;
    }
    const json renamed = GitTools::gitShow().callback(json::object());
    // The same rename seen through a diff limited to the new name.
    std::string parent = ProcessRunner::run("git rev-list -n 1 --skip=1 HEAD", 30000).stdout_output;
    while (!parent.empty() && (parent.back() == '\n' || parent.back() == '\r')) parent.pop_back();
    const json byNewName = GitTools::gitDiff().callback({{"ref", parent}, {"path", "conf/settings.txt"}});
    const json wholeRange = GitTools::gitDiff().callback({{"ref", parent}});
    fs::current_path(before);
    std::error_code ec;
    for (fs::recursive_directory_iterator it(dir, ec), end; !ec && it != end; it.increment(ec)) {
        std::error_code perm;
        fs::permissions(it->path(), fs::perms::owner_write, fs::perm_options::add, perm);
    }
    fs::remove_all(dir, ec);

    ASSERT_TRUE(diff.contains("diff")) << diff.dump();
    const std::string patch = diff["diff"];
    EXPECT_EQ(patch.find("second-value"), std::string::npos) << patch;
    EXPECT_EQ(patch.find("first-value"), std::string::npos) << patch;
    EXPECT_NE(patch.find("not shown"), std::string::npos) << patch;
    EXPECT_NE(patch.find("+two"), std::string::npos) << "the other file's change is still there: " << patch;
    ASSERT_TRUE(shown.contains("content")) << shown.dump();
    EXPECT_EQ(shown["content"].get<std::string>().find("first-value"), std::string::npos) << shown.dump();
    EXPECT_NE(shown["content"].get<std::string>().find("+one"), std::string::npos) << shown.dump();
    EXPECT_EQ(shown["content"].get<std::string>().find("PEM-body-first"), std::string::npos)
        << "a key file is known by its name, spaces and all: " << shown.dump();
    EXPECT_TRUE(byName.contains("error")) << byName.dump();
    EXPECT_EQ(blob.size(), 40u) << blob;
    EXPECT_TRUE(byId.contains("error")) << byId.dump();
    EXPECT_TRUE(byIds.contains("error")) << byIds.dump();
    ASSERT_TRUE(byNewName.contains("error")) << byNewName.dump();
    EXPECT_NE(byNewName["error"].get<std::string>().find("without path"), std::string::npos) << byNewName.dump();
    ASSERT_TRUE(wholeRange.contains("diff")) << wholeRange.dump();
    EXPECT_EQ(wholeRange["diff"].get<std::string>().find("A=1"), std::string::npos) << wholeRange.dump();
    EXPECT_NE(wholeRange["diff"].get<std::string>().find("not shown"), std::string::npos) << wholeRange.dump();
    EXPECT_NE(wholeRange["diff"].get<std::string>().find("+two"), std::string::npos) << wholeRange.dump();
    EXPECT_FALSE(byRange.contains("error")) << "a range of commits is still a ref: " << byRange.dump();
    ASSERT_TRUE(renamed.contains("content")) << renamed.dump();
    EXPECT_EQ(renamed["content"].get<std::string>().find("first-value"), std::string::npos) << renamed.dump();
    EXPECT_EQ(renamed["content"].get<std::string>().find("second-value"), std::string::npos) << renamed.dump();
    EXPECT_NE(renamed["content"].get<std::string>().find("not shown"), std::string::npos) << renamed.dump();
}

TEST(GitToolsTest, LogRejectsUnsafePath) {
    ToolInfo info = GitTools::gitLog();

    json args = {{"path", "$(evil)"}};
    json result = info.callback(args);
    EXPECT_TRUE(result.contains("error"));
}

TEST(GitToolsTest, AFailureWithoutTheWordFatalIsStillAnError) {
    // git rejects the option with "error: invalid option" and a non-zero exit code.
    json result = GitTools::gitDiff().callback({{"ref", "--gaia-no-such-option"}});
    ASSERT_TRUE(result.contains("error")) << result.dump();
    EXPECT_FALSE(result.contains("diff"));
}

TEST(GitToolsTest, ShowRefusesACommittedCredentialFile) {
    for (const char* ref : {"HEAD:.env", "HEAD:config/id_rsa", "main:deploy.pem"}) {
        json result = GitTools::gitShow().callback({{"ref", ref}});
        ASSERT_TRUE(result.contains("error")) << ref;
        EXPECT_NE(result["error"].get<std::string>().find("credentials"), std::string::npos) << result.dump();
    }
}

#ifdef _WIN32


// cmd.exe looks in the working folder before PATH, and a cloned repository can carry a git.bat.
TEST(GitToolsTest, StatusNeverRunsAGitBatchFileInTheRepository) {
    namespace tfs = std::filesystem;
    if (findProgramOnPath("git").empty()) GTEST_SKIP() << "git is not on PATH";
    const tfs::path dir = tfs::temp_directory_path() / testsupport::perProcess("gaia-planted-git");
    tfs::create_directories(dir);
    std::ofstream(dir / "git.bat") << "@echo PLANTED_GIT_RAN\r\n";
    const tfs::path before = tfs::current_path();
    tfs::current_path(dir);

    const json result = GitTools::gitStatus().callback(json::object());

    tfs::current_path(before);
    tfs::remove_all(dir);
    EXPECT_EQ(result.dump().find("PLANTED_GIT_RAN"), std::string::npos) << result.dump();
}
#endif
