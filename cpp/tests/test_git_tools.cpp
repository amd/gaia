// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "support/env.h"
#include "support/unique_temp.h"
#include <gtest/gtest.h>
#include <gaia/git_tools.h>
#include <gaia/tool_registry.h>

#include <string>
#include <utility>
#include <vector>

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
    EXPECT_EQ(info.policy, ToolPolicy::CONFIRM) << "asks only where the repository names a program";
    EXPECT_FALSE(info.allowAlways);
    EXPECT_TRUE(info.needsConfirm);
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
    EXPECT_EQ(info.policy, ToolPolicy::CONFIRM) << "asks only where the repository names a program";
    EXPECT_FALSE(info.allowAlways);
    EXPECT_TRUE(info.needsConfirm);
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
    EXPECT_EQ(info.policy, ToolPolicy::CONFIRM) << "asks only where the repository names a program";
    EXPECT_FALSE(info.allowAlways);
    EXPECT_TRUE(info.needsConfirm);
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
    EXPECT_EQ(info.policy, ToolPolicy::CONFIRM) << "asks only where the repository names a program";
    EXPECT_FALSE(info.allowAlways);
    EXPECT_TRUE(info.needsConfirm);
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

#include <gaia/process.h>

#include <filesystem>
#include <fstream>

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

TEST(GitToolsTest, StatusNeverRunsPostIndexChangeHook) {
    namespace tfs = std::filesystem;
    const tfs::path dir = tfs::temp_directory_path() / testsupport::perProcess("gaia-git-hook");
    tfs::remove_all(dir);
    tfs::create_directories(dir / ".git" / "hooks");
    const tfs::path marker = dir / "hook-ran";

    const tfs::path before = tfs::current_path();
    tfs::current_path(dir);
    auto initRes = gaia::ProcessRunner::run("git init -q", 10000, dir.string());
    if (initRes.exitCode != 0) {
        tfs::current_path(before);
        tfs::remove_all(dir);
        GTEST_SKIP() << "git init failed";
    }
    std::ofstream(dir / "file.txt") << "hello\n";
    std::ofstream(dir / ".git" / "hooks" / "post-index-change")
        << "#!/bin/sh\ntouch '" << marker.generic_string() << "'\n";
    tfs::permissions(
        dir / ".git" / "hooks" / "post-index-change",
        tfs::perms::owner_all | tfs::perms::group_read | tfs::perms::others_read
    );

    const json result = GitTools::gitStatus().callback(json::object());

    tfs::current_path(before);
    const bool hookRan = tfs::exists(marker);
    tfs::remove_all(dir);
    EXPECT_FALSE(hookRan);
    EXPECT_FALSE(result.contains("error")) << result.dump();
}

// ---------------------------------------------------------------------------
// Security: a repository's own settings and option-shaped arguments
// ---------------------------------------------------------------------------

TEST(GitToolsTest, EverySettingThatStartsAProgramIsCaught) {
    for (const char* key :
         {"core.fsmonitor", "core.pager", "core.editor", "core.sshCommand", "core.askPass", "core.gitProxy",
          "core.alternateRefsCommand", "pager.log", "pager.diff", "sequence.editor", "interactive.diffFilter",
          "diff.external", "diff.pdf.textconv", "diff.pdf.command", "merge.ours.driver", "filter.lfs.clean",
          "filter.x.smudge", "filter.x.process", "gpg.program", "gpg.ssh.program",
          "gpg.x509.program", "gpg.ssh.defaultKeyCommand", "credential.helper", "credential.https://h.helper",
          "protocol.ext.allow", "remote.origin.uploadpack", "remote.origin.receivepack", "remote.origin.vcs",
          "difftool.x.cmd", "difftool.x.path", "mergetool.x.cmd", "browser.x.cmd", "browser.x.path", "man.x.cmd",
          "web.browser", "trailer.x.command", "trailer.x.cmd", "sendemail.smtpServer"}) {
        EXPECT_TRUE(gitConfigRunsProgram(key, true, "evil-program")) << key;
        EXPECT_TRUE(gitConfigRunsProgram(key, false, "")) << key << " with no value is true";
    }
    // git compares section and key names case-blind.
    EXPECT_TRUE(gitConfigRunsProgram("Filter.X.Clean", true, "evil"));
    EXPECT_TRUE(gitConfigRunsProgram("CORE.FSMONITOR", true, "evil"));
    EXPECT_TRUE(gitConfigRunsProgram("log.showSignature", true, "true"));
    EXPECT_TRUE(gitConfigRunsProgram("log.showsignature", false, ""));
    EXPECT_TRUE(gitConfigRunsProgram("alias.st", true, "!sh -c evil"));
    EXPECT_TRUE(gitConfigRunsProgram("submodule.lib.update", true, "!evil"));
}

TEST(GitToolsTest, SettingsThatStartNothingAreNotCaught) {
    for (const char* off : {"false", "FALSE", "no", "off", "0", ""}) {
        EXPECT_FALSE(gitConfigRunsProgram("log.showSignature", true, off)) << off;
        EXPECT_FALSE(gitConfigRunsProgram("core.fsmonitor", true, off)) << off;
    }
    EXPECT_FALSE(gitConfigRunsProgram("alias.st", true, "status --short"));
    EXPECT_FALSE(gitConfigRunsProgram("submodule.lib.update", true, "checkout"));
    for (const char* key : {"user.name", "user.email", "core.autocrlf", "core.bare", "core.filemode",
                            "core.repositoryformatversion", "remote.origin.url", "remote.origin.fetch",
                            "branch.main.remote", "branch.main.merge", "http.https://github.com/.extraheader",
                            "rerere.enabled", "extensions.worktreeconfig", "diff.renames", "log.decorate",
                            "filter.lfs.required", "include.path", "includeIf.gitdir:/work/.path"}) {
        EXPECT_FALSE(gitConfigRunsProgram(key, true, "some-value")) << key;
    }
}

TEST(GitToolsTest, RefsAndPathsThatStartWithADashAreRefused) {
    // Each would reach git as an option: --ext-diff after --no-ext-diff turns the external diff back on.
    for (const char* arg : {"--ext-diff", "--textconv", "-p", "-", "--no-index", "-c", "--output", "-R",
                            "--upload-pack", "-cfilter.x.clean"}) {
        const json results[] = {
            GitTools::gitDiff().callback({{"ref", arg}}),
            GitTools::gitDiff().callback({{"path", arg}}),
            GitTools::gitLog().callback({{"path", arg}}),
            GitTools::gitShow().callback({{"ref", arg}}),
        };
        for (const json& result : results) {
            ASSERT_TRUE(result.contains("error")) << arg << ": " << result.dump();
            EXPECT_NE(result["error"].get<std::string>().find("starts with '-'"), std::string::npos) << arg;
        }
    }
    // A config override can't be passed at all: it needs '=' or a space.
    for (const char* arg : {"-c filter.x.clean=evil", "-cfilter.x.clean=evil", "HEAD -c core.pager=evil",
                            "--config-env=core.pager=EVIL", "HEAD --ext-diff"}) {
        EXPECT_TRUE(GitTools::gitDiff().callback({{"ref", arg}}).contains("error")) << arg;
        EXPECT_TRUE(GitTools::gitShow().callback({{"ref", arg}}).contains("error")) << arg;
    }
}

namespace {

namespace tfs = std::filesystem;

/// A fresh repository with one commit, made the working folder for the test's life.
/// `settings` is appended to its .git/config.
class TempRepo {
public:
    explicit TempRepo(const std::string& settings) {
        dir_ = tfs::temp_directory_path() / testsupport::perProcess("gaia-git-settings");
        removeRepo();
        tfs::create_directories(dir_);
        const std::string id = "git -c user.name=t -c user.email=t@example.com -c commit.gpgsign=false ";
        ok_ = gaia::ProcessRunner::run("git init -q", 10000, dir_.string()).exitCode == 0;
        std::ofstream(dir_ / "file.txt") << "hello\n";
        std::ofstream(dir_ / "dash-name.txt") << "a\n";
        ok_ = ok_ && gaia::ProcessRunner::run("git add -A", 10000, dir_.string()).exitCode == 0;
        ok_ = ok_ && gaia::ProcessRunner::run(id + "commit -q -m init", 10000, dir_.string()).exitCode == 0;
        std::ofstream(dir_ / "file.txt") << "hello again\n";
        std::ofstream(dir_ / ".git" / "config", std::ios::app) << settings;
        before_ = tfs::current_path();
        tfs::current_path(dir_);
    }
    ~TempRepo() {
        tfs::current_path(before_);
        removeRepo();
    }
    bool ok() const { return ok_; }
    tfs::path path() const { return dir_; }

private:
    // git marks its objects read-only, and MinGW's remove_all doesn't delete those on Windows.
    void removeRepo() {
        std::error_code ec;
        for (tfs::recursive_directory_iterator it(dir_, ec), end; !ec && it != end; it.increment(ec)) {
            std::error_code left;
            if (it->is_regular_file(left) && !it->is_symlink(left)) {
                tfs::permissions(it->path(), tfs::perms::owner_write, tfs::perm_options::add, left);
            }
        }
        tfs::remove_all(dir_, ec);
        EXPECT_FALSE(tfs::exists(dir_)) << ec.message();
    }

    tfs::path dir_;
    tfs::path before_;
    bool ok_ = false;
};

bool gitAvailable() {
    return gaia::ProcessRunner::run("git --version", 10000).exitCode == 0;
}

const std::vector<std::pair<std::string, json>> kEveryGitCall = {
    {"git_status", json::object()},
    {"git_diff", json::object()},
    {"git_log", {{"count", 1}}},
    {"git_show", {{"ref", "HEAD"}}},
};

}  // namespace

// A repository can arrive with settings that start a program whenever git reads it: each git tool asks
// first there, and with nobody to ask (a headless run) or a no, git never runs.
TEST(GitToolsTest, ARepositoryWhoseSettingsStartAProgramIsAskedAboutFirst) {
    if (!gitAvailable()) GTEST_SKIP() << "git is not on PATH";
    const tfs::path marker = tfs::temp_directory_path() / testsupport::perProcess("gaia-git-filter-ran");
    tfs::remove(marker);
    const std::string planted = "[filter \"x\"]\n\tclean = touch '" + marker.generic_string() +
                                "'\n[gpg]\n\tprogram = touch '" + marker.generic_string() +
                                "'\n[log]\n\tshowSignature = true\n";
    TempRepo repo(planted);
    if (!repo.ok()) GTEST_SKIP() << "git could not make a test repository";
    std::ofstream(repo.path() / ".gitattributes") << "* filter=x\n";

    ToolRegistry reg;
    GitTools::registerAll(reg);
    for (const auto& [tool, args] : kEveryGitCall) {
        const json r = reg.executeTool(tool, args);
        EXPECT_EQ(r.value("status", ""), "error") << tool << " ran with no one to ask: " << r.dump();
    }

    std::vector<std::string> asked;
    ToolConfirmResult answer = ToolConfirmResult::UNATTENDED;
    reg.setConfirmCallback([&](const std::string& tool, const json&) {
        asked.push_back(tool);
        return answer;
    });
    for (ToolConfirmResult no : {ToolConfirmResult::UNATTENDED, ToolConfirmResult::DENY}) {
        answer = no;
        for (const auto& [tool, args] : kEveryGitCall) {
            const json r = reg.executeTool(tool, args);
            EXPECT_TRUE(r.contains("error")) << tool << ": " << r.dump();
            EXPECT_FALSE(r.contains("status") && r["status"] == "success") << tool;
        }
    }
    EXPECT_EQ(asked.size(), 2 * kEveryGitCall.size()) << "every call asks, none is let through by an earlier answer";
    EXPECT_FALSE(tfs::exists(marker)) << "a program the repository named ran";
    tfs::remove(marker);
}

TEST(GitToolsTest, APathInTheHomeFolderIsReadThere) {
    if (!gitAvailable()) GTEST_SKIP() << "git is not on PATH";
    TempRepo repo("");
    if (!repo.ok()) GTEST_SKIP() << "git could not make a test repository";
    testsupport::EnvGuard home("HOME"), profile("USERPROFILE");
    const std::string folder = tfs::canonical(repo.path()).u8string();
    home.set(folder);
    profile.set(folder);
    const json diff = GitTools::gitDiff().callback({{"path", "~/file.txt"}});
    EXPECT_EQ(diff.value("files_changed", 0), 1) << diff.dump();
    const json log = GitTools::gitLog().callback({{"path", "~/file.txt"}});
    EXPECT_EQ(log.value("commits", 0), 1) << log.dump();
    EXPECT_TRUE(GitTools::gitLog().callback({{"path", "~/a;b"}}).contains("error"));
}

// The same calls in an ordinary repository run without asking and do their job.
TEST(GitToolsTest, AnOrdinaryRepositoryIsReadWithoutAsking) {
    if (!gitAvailable()) GTEST_SKIP() << "git is not on PATH";
    TempRepo repo("[core]\n\tautocrlf = false\n[user]\n\tname = Someone\n[remote \"origin\"]\n"
                  "\turl = https://example.com/r.git\n\tfetch = +refs/heads/*:refs/remotes/origin/*\n");
    if (!repo.ok()) GTEST_SKIP() << "git could not make a test repository";

    ToolRegistry reg;
    GitTools::registerAll(reg);
    int asked = 0;
    reg.setConfirmCallback([&](const std::string&, const json&) {
        ++asked;
        return ToolConfirmResult::DENY;
    });
    const json status = reg.executeTool("git_status", json::object());
    EXPECT_FALSE(status.contains("error")) << status.dump();
    EXPECT_NE(status.value("status", "").find("file.txt"), std::string::npos) << status.dump();
    const json diff = reg.executeTool("git_diff", {{"ref", "HEAD"}, {"path", "file.txt"}});
    EXPECT_FALSE(diff.contains("error")) << diff.dump();
    EXPECT_NE(diff.value("diff", "").find("hello again"), std::string::npos) << diff.dump();
    const json log = reg.executeTool("git_log", {{"count", 1}, {"path", "dash-name.txt"}});
    EXPECT_EQ(log.value("commits", 0), 1) << log.dump();
    const json show = reg.executeTool("git_show", {{"ref", "HEAD"}});
    EXPECT_FALSE(show.contains("error")) << show.dump();
    EXPECT_NE(show.value("content", "").find("init"), std::string::npos) << show.dump();
    EXPECT_EQ(asked, 0);
}

namespace {

/// How many times the four git calls ask in this folder's repository, each answered no.
size_t asksForEveryGitCall() {
    ToolRegistry reg;
    GitTools::registerAll(reg);
    size_t asked = 0;
    reg.setConfirmCallback([&](const std::string&, const json&) {
        ++asked;
        return ToolConfirmResult::UNATTENDED;
    });
    for (const auto& [tool, args] : kEveryGitCall) reg.executeTool(tool, args);
    return asked;
}

}  // namespace

// An included file is judged like the repository's own settings: one that names a program asks, and one
// that only carries credentials (as a CI checkout's includeIf does) never does.
TEST(GitToolsTest, AnIncludedFileIsJudgedByWhatItSets) {
    if (!gitAvailable()) GTEST_SKIP() << "git is not on PATH";
    {
        TempRepo repo("[include]\n\tpath = ../extra.cfg\n");
        if (!repo.ok()) GTEST_SKIP() << "git could not make a test repository";
        std::ofstream(repo.path() / "extra.cfg") << "[filter \"x\"]\n\tclean = cat\n";
        EXPECT_EQ(asksForEveryGitCall(), kEveryGitCall.size()) << "a program named in an included file";
    }
    {
        TempRepo repo("[include]\n\tpath = ../creds.cfg\n[includeIf \"onbranch:main\"]\n\tpath = ../creds.cfg\n");
        if (!repo.ok()) GTEST_SKIP() << "git could not make a test repository";
        std::ofstream(repo.path() / "creds.cfg")
            << "[http \"https://github.com/\"]\n\textraheader = AUTHORIZATION: basic placeholder\n";
        EXPECT_EQ(asksForEveryGitCall(), 0u) << "an include that names no program must not ask";
    }
}

// Full access answers yes for every approval, so in a repository whose settings name a program the git
// calls still run without a card: "never an always grant" only stops a saved grant.
// A long diff once came back cut at 32768 bytes with nothing to say so and its end lost.
TEST(GitToolsTest, ALongDiffIsMarkedWhereItIsCutAndKeepsItsEnd) {
    if (!gitAvailable()) GTEST_SKIP() << "git is not on PATH";
    TempRepo repo("[core]\n\tautocrlf = false\n");
    if (!repo.ok()) GTEST_SKIP() << "git could not make a test repository";
    {
        std::ofstream file(repo.path() / "file.txt", std::ios::binary);
        for (int i = 0; i < 40000; ++i) file << "changed line " << i << "\n";
        file << "FINAL-DIFF-LINE\n";
    }
    ToolRegistry reg;
    GitTools::registerAll(reg);

    const json diff = reg.executeTool("git_diff", {{"ref", "HEAD"}, {"path", "file.txt"}});
    ASSERT_FALSE(diff.contains("error")) << diff.dump().substr(0, 300);
    std::string text = diff.value("diff", "");
    while (!text.empty() && (text.back() == '\n' || text.back() == '\r')) text.pop_back();
    EXPECT_NE(text.find("diff --git"), std::string::npos) << text.substr(0, 200);
    EXPECT_NE(text.find(" bytes of output left out here: this is the first 131072 and the last 131072 of "),
              std::string::npos)
        << "about 750 KB of diff is more than the tool keeps";
    ASSERT_GE(text.size(), 16u);
    EXPECT_EQ(text.substr(text.size() - 16), "+FINAL-DIFF-LINE") << text.substr(text.size() - 100);
    EXPECT_TRUE(diff.value("output_truncated", false));
    EXPECT_EQ(diff.value("files_changed", 0), 1);

    // One that fits comes back whole and unmarked.
    {
        std::ofstream file(repo.path() / "file.txt", std::ios::binary);
        for (int i = 0; i < 4000; ++i) file << "changed line " << i << "\n";
        file << "FINAL-DIFF-LINE\n";
    }
    const json fits = reg.executeTool("git_diff", {{"ref", "HEAD"}, {"path", "file.txt"}});
    const std::string whole = fits.value("diff", "");
    EXPECT_GT(whole.size(), 32768u * 2);
    EXPECT_NE(whole.find("+changed line 3999\n+FINAL-DIFF-LINE"), std::string::npos);
    EXPECT_EQ(whole.find("left out"), std::string::npos);
    EXPECT_FALSE(fits.contains("output_truncated"));
}

TEST(GitToolsTest, AnApprovalThatAlwaysSaysYesRunsEveryGitCallWithoutACard) {
    if (!gitAvailable()) GTEST_SKIP() << "git is not on PATH";
    TempRepo repo("[core]\n\teditor = true\n");
    if (!repo.ok()) GTEST_SKIP() << "git could not make a test repository";
    ToolRegistry reg;
    GitTools::registerAll(reg);
    reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    for (const auto& [tool, args] : kEveryGitCall) {
        const json r = reg.executeTool(tool, args);
        EXPECT_FALSE(r.contains("error")) << tool << ": " << r.dump();
    }
}
