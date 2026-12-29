// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "../agents/gaiacpp/bash_tools.h"
#include "../agents/gaiacpp/sidecar.h"
#include "../agents/gaiacpp/skill_packages.h"
#include "support/env.h"
#include "support/unique_temp.h"

#include <gaia/document_index.h>
#include <gaia/file_changes.h>
#include <gaia/file_tools.h>
#include <gaia/process.h>
#include <gaia/shell_guard.h>
#include <gaia/tool_registry.h>
#include <gtest/gtest.h>

#include <algorithm>
#include <chrono>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <future>
#include <iostream>
#include <iterator>
#include <memory>
#include <string>

namespace fs = std::filesystem;
using namespace gaia;

namespace {

constexpr const char* kTurn = "20260102030405-0123abcd";

std::string bytesOf(const fs::path& path) {
    std::ifstream in(path, std::ios::binary);
    return {std::istreambuf_iterator<char>(in), {}};
}

void put(const fs::path& path, const std::string& bytes) {
    fs::create_directories(path.parent_path());
    std::ofstream(path, std::ios::binary) << bytes;
}

class FileChangesTest : public ::testing::Test {
protected:
    fs::path base_, home_, work_;
    std::shared_ptr<TurnRecorder> turn_;

    void SetUp() override {
        const fs::path made = fs::temp_directory_path() / testsupport::perProcess("gaia_file_changes");
        std::error_code ec;
        fs::remove_all(made, ec);
        fs::create_directories(made);
        base_ = fs::canonical(made);
        home_ = base_ / "home";
        work_ = base_ / "work";
        fs::create_directories(work_);
        FileStateTracker::instance().clear();
        turn_ = std::make_shared<TurnRecorder>("chat", kTurn, (home_ / "snapshots").u8string());
    }

    void TearDown() override {
        FileStateTracker::instance().clear();
        std::error_code ec;
        fs::remove_all(base_, ec);
    }

    fs::path record() const { return fs::u8path(turn_->directory()); }

    json finished() {
        turn_->finish();
        if (!fs::exists(record() / "manifest.json")) return json{{"files", json::array()}, {"untracked", json::array()}};
        return json::parse(bytesOf(record() / "manifest.json"));
    }

    // The entry for `path`, or null.
    static json entry(const json& manifest, const fs::path& path) {
        for (const auto& e : manifest["files"]) {
            std::error_code ec;
            const fs::path named = fs::u8path(e["path"].get<std::string>());
            if (named.lexically_normal() == path.lexically_normal() || fs::equivalent(named, path, ec)) return e;
        }
        return nullptr;
    }

    std::string before(const json& e) { return bytesOf(record() / "blobs" / e["before_blob"].get<std::string>()); }

    json write(const fs::path& path, const std::string& content) {
        ToolRegistry registry;
        registry.registerTool(FileIOTools::fileWrite());
        registry.setConfirmCallback([](const auto&...) { return ToolConfirmResult::ALLOW_ONCE; });
        registry.setChangeRecorder(turn_);
        return registry.executeTool("file_write", {{"path", path.u8string()}, {"content", content}});
    }

    json read(const fs::path& path) {
        const FileChangeScope scope(turn_);
        return FileIOTools::fileRead().callback({{"path", path.u8string()}});
    }

    json edit(const fs::path& path, const std::string& from, const std::string& to) {
        const FileChangeScope scope(turn_);
        return FileIOTools::fileEdit().callback(
            {{"path", path.u8string()}, {"old_string", from}, {"new_string", to}});
    }

    json shell(const std::string& command) {
        const auto session = BashTools::newSession(work_.u8string());
        const FileChangeScope scope(turn_);
        return BashTools::bashExecute(session).callback({{"command", command}});
    }
};

#define NEEDS_SHELL() \
    if (BashTools::detectShell().empty()) GTEST_SKIP() << "needs a POSIX shell"

}  // namespace

TEST_F(FileChangesTest, IdsThatWouldLeaveTheStoreAreRefused) {
    for (const char* bad : {"", ".", "..", "a/b", "a\\b", "a:b"}) {
        EXPECT_THROW(TurnRecorder(bad, kTurn, "x"), FileChangeError) << bad;
    }
    EXPECT_THROW(TurnRecorder("chat", kTurn, "relative/snapshots"), FileChangeError);
    EXPECT_TRUE(TurnRecorder::validTurnId(kTurn));
    for (const char* bad : {"2026010203040-0123abcd", "20260102030405-0123ABCD", "20260102030405-0123abc", "../../../../../../../abc"}) {
        EXPECT_FALSE(TurnRecorder::validTurnId(bad)) << bad;
    }
}

TEST_F(FileChangesTest, AnOverwriteKeepsTheExactBytesFromBeforeTheFirstWrite) {
    const std::string original("a\r\nb\0c\xFF", 7);
    const fs::path file = work_ / "notes.txt";
    put(file, original);
    EXPECT_TRUE(write(file, "one").value("success", false));
    EXPECT_TRUE(write(file, "two").value("success", false));
    const json m = finished();
    ASSERT_EQ(m["files"].size(), 1u);
    const json e = m["files"][0];
    EXPECT_EQ(before(e), original);
    EXPECT_EQ(e["before_size"], original.size());
    EXPECT_EQ(bytesOf(record() / "blobs" / e["after_blob"].get<std::string>()), "two");
    EXPECT_TRUE(m["untracked"].empty());
    EXPECT_TRUE(m["message_id"].is_null());
}

// The other half is tests/unit/test_gaiacpp_undo_record.py: the Python recorder writes the same
// fixture, and the host restores from it.
TEST_F(FileChangesTest, TheRecordIsTheOnePythonWritesAndReads) {
    const fs::path fixture = fs::path(GAIA_CPP_SOURCE_DIR) / ".." / "tests" / "fixtures" / "undo_record";
    ASSERT_TRUE(fs::exists(fixture / "manifest.json"));
    put(work_ / "edited.txt", std::string("before\r\n\0\xFF", 10));
    put(work_ / "gone.txt", "\xD9\x85\xD8\xAD\xD8\xB0\xD9\x88\xD9\x81\n");
    for (const char* name : {"edited.txt", "sub/made.txt", "gone.txt"}) turn_->capture((work_ / name).u8string(), "file_write");
    turn_->noteUntracked("shell", "make all");
    put(work_ / "edited.txt", "after\n");
    put(work_ / "sub" / "made.txt", "made\n");
    fs::remove(work_ / "gone.txt");
    json m = finished();
    const auto portable = [&](const json& path) {
        return "WORK/" + fs::u8path(path.get<std::string>()).lexically_relative(work_).generic_u8string();
    };
    m["started_at"] = m["finished_at"] = "TIME";
    for (auto& e : m["files"]) {
        e["path"] = portable(e["path"]);
        for (auto& d : e["created_dirs"]) d = portable(d);
        if (!e["mode"].is_null()) e["mode"] = "MODE";
    }
    EXPECT_EQ(m, json::parse(bytesOf(fixture / "manifest.json"))) << m.dump(2);
    for (const auto& blob : fs::directory_iterator(fixture / "blobs")) {
        EXPECT_EQ(bytesOf(record() / "blobs" / blob.path().filename()), bytesOf(blob.path())) << blob.path();
    }
}

TEST_F(FileChangesTest, OnlyTemporaryFilesTheAnswerDoesNotNameAreMarked) {
    const fs::path own = base_ / "gaia-scratch-1", beside = base_ / "gaia-scratch-10";
    const auto marked = [&](const std::string& answer, const std::vector<fs::path>& files) {
        fs::create_directories(own);
        TurnRecorder turn("chat", kTurn, (base_ / "marks").u8string());
        turn.setOwnFolder(own.u8string());
        for (const auto& file : files) {
            turn.capture(file.u8string(), "file_write");
            put(file, answer);
        }
        turn.finish(answer);
        const json m = json::parse(bytesOf(fs::u8path(turn.directory()) / "manifest.json"));
        EXPECT_EQ(m["files"].size(), files.size()) << "every file stays covered by undo";
        std::set<std::string> names;
        for (const auto& e : m["files"])
            if (e.contains("temporary")) names.insert(fs::u8path(e["path"].get<std::string>()).filename().u8string());
        std::error_code ec;
        for (const auto& folder : {base_ / "marks", own, beside}) fs::remove_all(folder, ec);
        for (const auto& file : files) fs::remove(file, ec);
        return names;
    };
    using Names = std::set<std::string>;
    EXPECT_EQ(marked("The report is ready.", {own / "chart.png", work_ / "report.txt", beside / "mine.txt"}), Names{"chart.png"});
    EXPECT_EQ(marked("Here is your chart: `Chart.png`.", {own / "chart.png", own / "make_chart.py"}), Names{"make_chart.py"});
    EXPECT_EQ(marked("![Rain](C:/x/rain%20per%20day.png)",
                     {own / "rain per day.png", work_ / "report.docx"}), Names{});
    EXPECT_EQ(marked("[Chart](umsatz%C3%BCbersicht.png)",
                     {own / fs::u8path(u8"umsatzübersicht.png"), work_ / "report.docx"}), Names{});
    EXPECT_EQ(marked("[Totals](A+B%20totals.png)", {own / "A+B totals.png", own / "A B totals.png"}),
              Names{"A B totals.png"});
    EXPECT_EQ(marked("[Graph](bad%XZ%20plot.png)",
                     {own / "bad%XZ plot.png", work_ / "report.docx"}), Names{});
    EXPECT_EQ(marked("[Chart](day%2520one.png)", {own / "day%20one.png", own / "day one.png"}),
              Names{"day one.png"}) << "never decode a filename twice";
    EXPECT_EQ(marked("Saved report.docx in your folder.", {own / "report.docx", work_ / "report.docx"}), Names{"report.docx"});
    EXPECT_EQ(marked("It is at " + (own / "report.docx").u8string(), {own / "report.docx", work_ / "report.docx"}), Names{});
    const auto fromFinal = [&](const json& terminal) {
        return marked(answerForFileChanges(terminal), {own / "chart.png", own / "scratch.py"});
    };
    EXPECT_EQ(fromFinal({{"type", "final"}, {"answer", "Done."}}), Names{"scratch.py"});
    EXPECT_EQ(marked("Here is your chart.", {own / "chart.png"}), Names{});
    EXPECT_EQ(marked("Here is your chart.", {own / "chart.PNG", own / "make_chart.py"}), Names{"make_chart.py"});
    EXPECT_EQ(marked("Here is your chart.", {own / "chart.png", work_ / "make_chart.py"}), Names{});
    EXPECT_EQ(marked("Your reports are ready.", {own / "notes.docx", own / "sales.pdf"}), Names{});
    EXPECT_EQ(marked("Done.", {own / "extract.py", own / "build.log"}), (Names{"extract.py", "build.log"}));
    EXPECT_EQ(marked("Done.", {own / "draft.png", work_ / "report.docx"}), Names{"draft.png"});
    put(work_ / "old.txt", "Here is your chart.");
    EXPECT_EQ(marked("Here is your chart.", {own / "chart.png", work_ / "old.txt"}), Names{})
        << "rewriting the same bytes does not deliver another result";
    EXPECT_EQ(marked("I used make_chart.py.", {own / "make_chart.py", own / "chart.png"}), Names{})
        << "naming the helper does not deliver the chart";
    EXPECT_EQ(fromFinal({{"type", "final"}, {"answer", ""}}), Names{}) << "a stopped turn hides nothing";
    EXPECT_EQ(fromFinal({{"type", "final"}, {"failed", true}, {"answer", "The server stopped."}}), Names{});
    EXPECT_EQ(fromFinal({{"type", "final"}, {"failed", true}, {"answer", "Approval needed."}}), Names{});
    EXPECT_EQ(fromFinal({{"type", "final"}, {"time_limit_reached", true}, {"answer", "Time is up."}}), Names{});
    EXPECT_EQ(fromFinal({{"type", "error"}, {"detail", "Could not finish."}}), Names{});
}

TEST_F(FileChangesTest, AUserEditBeforeTurnEndIsNotPartOfTheRecordedWrite) {
    const fs::path file = work_ / "notes.txt";
    put(file, "old");
    ASSERT_TRUE(write(file, "middle").value("success", false));
    const auto error = turn_->write(file.u8string(), "file_edit", "never", [] { return "write failed"; });
    EXPECT_EQ(error, "write failed");
    put(file, "new user edit");
    const auto m = finished();
    ASSERT_EQ(m["files"].size(), 1u);
    const auto e = entry(m, file);
    EXPECT_EQ(before(e), "old");
    EXPECT_EQ(e["after_size"], 6u);
    EXPECT_EQ(bytesOf(record() / "blobs" / e["after_blob"].get<std::string>()), "middle");
    EXPECT_EQ(bytesOf(file), "new user edit");
}

TEST_F(FileChangesTest, OpaqueFormatterAllowsAnotherEditAndPreservesTheOriginalForUndo) {
    NEEDS_SHELL();
    const auto file = work_ / "notes.txt";
    put(file, "original");
    put(work_ / "fix.sh", "printf formatted > notes.txt");
    ASSERT_TRUE(write(file, "draft").value("success", false));
    ASSERT_EQ(shell("sh fix.sh").value("exit_code", -1), 0);
    ASSERT_EQ(bytesOf(file), "formatted");
    const auto result = edit(file, "formatted", "finished");
    ASSERT_TRUE(result.value("success", false)) << result;
    const auto e = entry(finished(), file);
    EXPECT_EQ(before(e), "original");
    EXPECT_EQ(bytesOf(record() / "blobs" / e["after_blob"].get<std::string>()), "finished");
}

TEST_F(FileChangesTest, RereadingAnOpaqueRewriteDoesNotDiscardTheOriginal) {
    NEEDS_SHELL();
    const auto file = work_ / "notes.txt";
    put(file, "original");
    ASSERT_TRUE(write(file, "draft").value("success", false));
    // The destination is computed at run time and is not in the shell plan.
    put(work_ / "fix.sh", "printf formatted > \"$(printf notes).txt\"");
    ASSERT_EQ(shell("sh fix.sh").value("exit_code", -1), 0);
    ASSERT_EQ(bytesOf(file), "formatted");
    EXPECT_FALSE(write(file, "blind").value("success", false));
    ASSERT_TRUE(read(file).contains("content"));
    ASSERT_TRUE(edit(file, "formatted", "finished").value("success", false));
    const auto e = entry(finished(), file);
    // A computed target could equally have been a concurrent user edit.
    EXPECT_EQ(before(e), "formatted");
    EXPECT_EQ(before(e["turn_start"]), "original");
    EXPECT_EQ(e["turn_start"]["before_size"], 8);
    EXPECT_TRUE(e["turn_start"]["before_sha256"].is_string());
}

TEST_F(FileChangesTest, ShellDeleteAfterRereadRestoresTheReviewedVersion) {
    NEEDS_SHELL();
    const auto file = work_ / "notes.txt";
    put(file, "old");
    ASSERT_TRUE(write(file, "draft").value("success", false));
    put(file, "user version");
    ASSERT_TRUE(read(file).contains("content"));
    const auto result = shell("rm notes.txt");
    ASSERT_EQ(result.value("exit_code", -1), 0) << result;
    ASSERT_FALSE(fs::exists(file));
    const auto e = entry(finished(), file);
    EXPECT_EQ(before(e), "user version");
    EXPECT_EQ(e["after_exists"], false);
}

TEST_F(FileChangesTest, ShellReviewIsVersionSpecificAndConsumedOnlyByAChange) {
    NEEDS_SHELL();
    const auto file = work_ / "notes.txt";
    put(file, "original");
    ASSERT_TRUE(write(file, "draft").value("success", false));
    put(file, "first");
    ASSERT_TRUE(read(file).contains("content"));
    ASSERT_EQ(shell("false && rm notes.txt").value("exit_code", -1), 1);
    put(file, "second");
    EXPECT_TRUE(shell("rm notes.txt").value("not_executed", false));
    EXPECT_EQ(bytesOf(file), "second");
    const auto e = entry(finished(), file);
    EXPECT_EQ(before(e), "original");
    EXPECT_EQ(bytesOf(record() / "blobs" / e["after_blob"].get<std::string>()), "draft");
}

TEST_F(FileChangesTest, CommentsAndExamplesAreNotPythonWrites) {
    NEEDS_SHELL();
    const auto file = work_ / "notes.txt";
    ASSERT_TRUE(write(file, "draft").value("success", false));
    put(file, "user");
    put(work_ / "example.py", "# open('notes.txt', 'w')\nprint(\"Path('notes.txt').write_text('text')\")\n");
    // Python itself is optional in the C++ suite. Preflight runs before
    // command lookup, including when the interpreter is not installed.
    EXPECT_FALSE(shell("python example.py").value("not_executed", false));
    put(work_ / "unused.py", "def unused():\n    Path('notes.txt').write_text('text')\n");
    EXPECT_FALSE(shell("python unused.py").value("not_executed", false));
    put(work_ / "change.py", "with open('notes.txt', 'w') as f: f.write('text')\n");
    EXPECT_TRUE(shell("python change.py").value("not_executed", false));
    EXPECT_EQ(bytesOf(file), "user");
}

TEST_F(FileChangesTest, KnownScriptOverwritingAReviewedFileKeepsBothVersions) {
    NEEDS_SHELL();
    const auto python = BashTools::findPython().command;
    if (python.empty()) GTEST_SKIP() << "needs Python";
    const auto file = work_ / "notes.txt";
    put(file, "original");
    ASSERT_TRUE(write(file, "draft").value("success", false));
    put(file, "user edit");
    ASSERT_TRUE(read(file).contains("content"));
    put(work_ / "rewrite.py", "from pathlib import Path\nPath('notes.txt').write_bytes(b'changed')\n");
    const auto result = shell(python + " rewrite.py");
    ASSERT_EQ(result.value("exit_code", -1), 0) << result;
    const auto e = entry(finished(), file);
    EXPECT_EQ(before(e), "user edit");
    EXPECT_EQ(before(e["turn_start"]), "original");
    EXPECT_EQ(bytesOf(record() / "blobs" / e["after_blob"].get<std::string>()), "changed");
}

TEST_F(FileChangesTest, FormatterScopeFollowsItsInvocationAndIgnoresReadOnlyModes) {
    const auto targets = [&](const std::string& command) {
        std::vector<ShellScriptInvocation> found;
        judgeShellCommandWithScripts(command, work_.generic_u8string(), {}, nullptr, &found);
        return found;
    };
    fs::create_directory(work_ / "sub");
    const auto found = targets("cd sub && python -m black .");
    ASSERT_EQ(found.size(), 1u);
    EXPECT_EQ(found.front().language, "black");
    EXPECT_TRUE(fs::equivalent(fs::u8path(found.front().path), work_ / "sub"));
    EXPECT_TRUE(targets("black . --check").empty());
    EXPECT_TRUE(targets("python -m black --diff .").empty());
}

TEST_F(FileChangesTest, RereadingAnExternalEditPreservesItAsTheNewUndoBase) {
    const auto file = work_ / "notes.txt";
    ASSERT_TRUE(write(file, "draft").value("success", false));
    put(file, "user version");
    EXPECT_FALSE(write(file, "blind").value("success", false));
    ASSERT_TRUE(read(file).contains("content"));
    const auto result = edit(file, "version", "version plus change");
    ASSERT_TRUE(result.value("success", false)) << result;
    EXPECT_EQ(bytesOf(file), "user version plus change");
    const auto e = entry(finished(), file);
    ASSERT_EQ(e["existed"], true);
    EXPECT_EQ(before(e), "user version");
    EXPECT_EQ(e["turn_start"]["existed"], false);
    EXPECT_TRUE(e["turn_start"]["before_blob"].is_null());
    EXPECT_TRUE(e["created_dirs"].empty());
}

TEST_F(FileChangesTest, EveryVersionReadAgainIsKeptForUndo) {
    const auto file = work_ / "notes.txt";
    put(file, "original");
    ASSERT_TRUE(write(file, "draft").value("success", false));
    for (const char* mine : {"mine 1", "mine 2", "mine 3"}) {
        put(file, mine);
        ASSERT_TRUE(read(file).contains("content"));
        ASSERT_TRUE(write(file, std::string(mine) + " and GAIA").value("success", false));
    }
    // Read before the turn ends, as after a crash.
    const auto e = entry(json::parse(bytesOf(record() / "manifest.json")), file);
    EXPECT_EQ(before(e["turn_start"]), "original");
    EXPECT_EQ(before(e), "mine 3");
    ASSERT_EQ(e["earlier_blobs"].size(), 2u);
    EXPECT_EQ(bytesOf(record() / "blobs" / e["earlier_blobs"][0].get<std::string>()), "mine 1");
    EXPECT_EQ(bytesOf(record() / "blobs" / e["earlier_blobs"][1].get<std::string>()), "mine 2");
    finished();
}

TEST_F(FileChangesTest, RereadDoesNotAuthorizeLaterEditsOrReplaceUndoOnItsOwn) {
    const auto file = work_ / "notes.txt";
    put(file, "original");
    ASSERT_TRUE(write(file, "draft").value("success", false));
    put(file, "user 1");
    ASSERT_TRUE(read(file).contains("content"));
    EXPECT_EQ(turn_->write(file.u8string(), "file_write", "proposed", [] { return "failed"; }), "failed");
    put(file, "user 2");
    bool applied = false;
    EXPECT_THROW(turn_->write(file.u8string(), "file_edit", "stale", [&] {
        applied = true;
        return std::string();
    }), FileChangeError);
    EXPECT_FALSE(applied);
    EXPECT_EQ(bytesOf(file), "user 2");
    const auto e = entry(finished(), file);
    EXPECT_EQ(before(e), "original");
    EXPECT_EQ(bytesOf(record() / "blobs" / e["after_blob"].get<std::string>()), "draft");
}

TEST_F(FileChangesTest, OpaqueCommandDoesNotClaimAnUnrelatedUserEdit) {
    NEEDS_SHELL();
    const auto file = work_ / "notes.txt";
    put(file, "original");
    ASSERT_TRUE(write(file, "draft").value("success", false));
    put(file, "external");
    put(work_ / "fix.sh", "printf formatted > other.txt");
    ASSERT_EQ(shell("sh fix.sh").value("exit_code", -1), 0);
    EXPECT_TRUE(shell("echo unsafe > notes.txt").value("not_executed", false));
    EXPECT_EQ(bytesOf(file), "external");
    const auto e = entry(finished(), file);
    EXPECT_EQ(bytesOf(record() / "blobs" / e["after_blob"].get<std::string>()), "draft");
}

TEST_F(FileChangesTest, FormatterRefreshIsConfinedToItsOwnTurn) {
    NEEDS_SHELL();
    const auto file = work_ / "notes.txt";
    ASSERT_TRUE(write(file, "draft").value("success", false));
    auto other = std::make_shared<TurnRecorder>("another", kTurn, (home_ / "snapshots").u8string());
    {
        FileChangeScope elsewhere(other);
        ASSERT_TRUE(FileIOTools::fileRead().callback({{"path", file.u8string()}}).contains("content"));
    }
    ASSERT_EQ(shell("printf first > notes.txt").value("exit_code", -1), 0);
    ASSERT_EQ(shell("printf second > notes.txt").value("exit_code", -1), 0);
    {
        FileChangeScope elsewhere(other);
        EXPECT_TRUE(FileStateTracker::instance().checkFile(file.u8string()).diverged);
        EXPECT_TRUE(FileStateTracker::instance().check(file.u8string(), "second").diverged);
    }
    ASSERT_TRUE(write(file, "finished").value("success", false));
    EXPECT_EQ(bytesOf(file), "finished");
}

TEST_F(FileChangesTest, UnchangedFolderWatchCannotRefreshAStaleFileRead) {
    const auto file = work_ / "notes.txt";
    put(file, "old");
    ASSERT_TRUE(read(file).contains("content"));
    put(file, "user version");
    FileChangeScope active(turn_);
    FolderWatchLimits left;
    const auto watch = watchFolder(work_.u8string(), "bash_execute", left);
    ASSERT_TRUE(watch);
    noteFolderChanges(*watch);
    EXPECT_FALSE(write(file, "stale").value("success", false));
    EXPECT_EQ(bytesOf(file), "user version");
}

TEST_F(FileChangesTest, ScriptWritesAreRelativeToTheInvocationDirectory) {
    NEEDS_SHELL();
    const auto file = work_ / "sub" / "notes.txt";
    fs::create_directory(file.parent_path());
    ASSERT_TRUE(write(file, "draft").value("success", false));
    put(file, "user version");
    put(work_ / "fix.sh", "printf formatted > notes.txt");
    ASSERT_TRUE(shell("cd sub && printf direct > notes.txt").value("not_executed", false));
    put(work_ / "inner.sh", "cd sub && printf inner > notes.txt");
    ASSERT_TRUE(shell("sh inner.sh").value("not_executed", false));
    EXPECT_TRUE(shell("cd sub && sh ../fix.sh").value("not_executed", false));
    EXPECT_EQ(bytesOf(file), "user version");
}

TEST_F(FileChangesTest, ScriptChecksDirectoryDescendantsAndCopyDestinations) {
    NEEDS_SHELL();
    const auto folder = work_ / "tree";
    fs::create_directory(folder);
    const auto file = folder / "notes.txt";
    ASSERT_TRUE(write(file, "draft").value("success", false));
    put(file, "user version");
    put(work_ / "notes.txt", "replacement");
    put(work_ / "copy.sh", "cp notes.txt tree");
    EXPECT_TRUE(shell("sh copy.sh").value("not_executed", false));
    EXPECT_EQ(bytesOf(file), "user version");
    put(work_ / "other.txt", "safe");
    put(work_ / "copy.sh", "cp other.txt tree");
    EXPECT_EQ(shell("sh copy.sh").value("exit_code", -1), 0);
    EXPECT_EQ(bytesOf(folder / "other.txt"), "safe");
    put(work_ / "clean.sh", "rm -r tree");
    EXPECT_TRUE(shell("sh clean.sh").value("not_executed", false));
    EXPECT_EQ(bytesOf(file), "user version");
}

TEST_F(FileChangesTest, BlockedScriptDoesNotCaptureTheOuterRedirection) {
    NEEDS_SHELL();
    const auto file = work_ / "notes.txt";
    const auto report = work_ / "report.txt";
    put(report, "original");
    ASSERT_TRUE(write(file, "draft").value("success", false));
    put(file, "user version");
    put(work_ / "fix.sh", "printf formatted > notes.txt");
    const auto result = shell("sh fix.sh > report.txt");
    ASSERT_TRUE(result.value("not_executed", false)) << result;
    EXPECT_EQ(bytesOf(file), "user version");
    EXPECT_EQ(bytesOf(report), "original");
    put(report, "later user edit");
    EXPECT_TRUE(entry(finished(), report).is_null());
}

TEST_F(FileChangesTest, UnrelatedUserEditDuringAnOpaqueCommandStaysProtected) {
    NEEDS_SHELL();
    using namespace std::chrono_literals;
    const auto file = work_ / "notes.txt";
    ASSERT_TRUE(write(file, "draft").value("success", false));
    put(work_ / "other.sh", "printf ready > started; while [ ! -f resume ]; do sleep 0.05; done");
    auto command = std::async(std::launch::async, [this] { return shell("sh other.sh"); });
    const auto deadline = std::chrono::steady_clock::now() + 20s;
    while (!fs::exists(work_ / "started") && std::chrono::steady_clock::now() < deadline &&
           command.wait_for(20ms) != std::future_status::ready) {}
    put(file, "user version");
    put(work_ / "resume", "");
    ASSERT_EQ(command.get().value("exit_code", -1), 0);
    ASSERT_TRUE(fs::exists(work_ / "started"));
    EXPECT_FALSE(write(file, "stale").value("success", false));
    EXPECT_EQ(bytesOf(file), "user version");
    ASSERT_TRUE(read(file).contains("content"));
    ASSERT_TRUE(edit(file, "user", "updated").value("success", false));
    const auto e = entry(finished(), file);
    EXPECT_EQ(before(e), "user version");
    EXPECT_EQ(bytesOf(record() / "blobs" / e["after_blob"].get<std::string>()), "updated version");
}

TEST_F(FileChangesTest, LaterShellWriteUpdatesAnEarlierDirectWrite) {
    const fs::path file = work_ / "notes.txt";
    put(file, "old");
    ASSERT_TRUE(write(file, "middle").value("success", false));
    turn_->capture(file.u8string(), "bash_execute");
    put(file, "final");
    const auto e = entry(finished(), file);
    EXPECT_EQ(before(e), "old");
    EXPECT_EQ(bytesOf(record() / "blobs" / e["after_blob"].get<std::string>()), "final");
}

TEST_F(FileChangesTest, MovingAWatchedFolderAfterAWrittenFileKeepsOnlyTheOriginalCopyAtItsOldPath) {
    const auto file = work_ / "w" / "notes.txt";
    put(file, "old");
    ASSERT_TRUE(write(file, "middle").value("success", false));
    {
        const FileChangeScope active(turn_);
        FolderWatchLimits left;
        const auto watch = watchFolder(file.parent_path().u8string(), "bash_execute", left);
        ASSERT_TRUE(watch);
        fs::rename(file.parent_path(), work_ / "moved");
        noteFolderChanges(*watch);
    }
    const auto e = entry(finished(), file);
    EXPECT_EQ(before(e), "old");
    EXPECT_EQ(e["after_exists"], false);
    EXPECT_TRUE(e["after_blob"].is_null());
    EXPECT_TRUE(e["after_sha256"].is_null());
}

TEST_F(FileChangesTest, WatchingAnUntouchedDirectWriteKeepsTheRecordedResult) {
    const auto file = work_ / "w" / "notes.txt";
    ASSERT_TRUE(write(file, "recorded").value("success", false));
    {
        FileChangeScope active(turn_);
        FolderWatchLimits left;
        const auto watch = watchFolder(file.parent_path().u8string(), "bash_execute", left);
        ASSERT_TRUE(watch);
        noteFolderChanges(*watch);
    }
    put(file, "later user change");
    const auto e = entry(finished(), file);
    EXPECT_EQ(bytesOf(record() / "blobs" / e["after_blob"].get<std::string>()), "recorded");
}

TEST_F(FileChangesTest, AUserEditBeforeAFolderCommandRemainsAConflict) {
    const auto file = work_ / "w" / "notes.txt";
    put(file, "old");
    ASSERT_TRUE(write(file, "recorded").value("success", false));
    put(file, "new user");
    {
        FileChangeScope active(turn_);
        FolderWatchLimits left;
        const auto watch = watchFolder(file.parent_path().u8string(), "bash_execute", left);
        ASSERT_TRUE(watch);
        put(file.parent_path() / "sibling.txt", "new");
        noteFolderChanges(*watch);
        EXPECT_THROW(beforeFileChange(file.u8string(), "bash_execute"), FileChangeError);
    }
    const auto e = entry(finished(), file);
    EXPECT_EQ(before(e), "old");
    EXPECT_EQ(bytesOf(record() / "blobs" / e["after_blob"].get<std::string>()), "recorded");
    EXPECT_EQ(bytesOf(file), "new user");
}

TEST_F(FileChangesTest, RecordedWritesNeverTruncateAHardLinkedFileInPlace) {
    const auto file = work_ / "notes.txt";
    const auto link = work_ / "alias.txt";
    put(file, "original");
    fs::create_hard_link(file, link);
    const json r = write(file, "new");
    EXPECT_NE(r.value("error", "").find("atomically"), std::string::npos) << r.dump();
    EXPECT_EQ(bytesOf(file), "original");
    EXPECT_EQ(bytesOf(link), "original");
    EXPECT_TRUE(fs::equivalent(file, link));
    EXPECT_TRUE(finished()["files"].empty());
}

TEST_F(FileChangesTest, SandboxedCommandsAreMarkedUntrackedWithoutRunningTheNormalShell) {
    ToolRegistry registry;
    ToolInfo tool;
    tool.name = "bash_execute";
    tool.policy = ToolPolicy::CONFIRM;
    tool.callback = [](const json&) {
        ADD_FAILURE() << "The ordinary shell must not run";
        return json::object();
    };
    registry.registerTool(tool);
    registry.setChangeRecorder(turn_);
    registry.setSandboxExecutor([](const ToolInfo&, const json&) -> std::optional<json> {
        return json{{"status", "success"}, {"sandboxed", true}};
    });
    const json result = registry.executeTool("bash_execute", {{"command", "mkdir project"}});
    EXPECT_EQ(result["status"], "success");
    const auto m = finished();
    EXPECT_TRUE(m["files"].empty());
    ASSERT_EQ(m["untracked"].size(), 1u);
    EXPECT_EQ(m["untracked"][0]["kind"], "shell");
    EXPECT_EQ(m["untracked"][0]["detail"], "mkdir project");
}

TEST_F(FileChangesTest, AReusedIdCannotOverwriteOrRemoveAnotherRecord) {
    const fs::path file = work_ / "notes.txt";
    ASSERT_TRUE(write(file, "middle").value("success", false));
    const auto m = finished();
    TurnRecorder duplicate("chat", kTurn, (home_ / "snapshots").u8string());
    EXPECT_THROW(duplicate.capture(file.u8string(), "file_edit"), FileChangeError);
    duplicate.finish();
    ASSERT_TRUE(fs::exists(record() / "manifest.json"));
    EXPECT_EQ(json::parse(bytesOf(record() / "manifest.json")), m);
}

TEST_F(FileChangesTest, ACreationOnlyCommandReservesItsTurnBeforeSavingAnyBlobs) {
    NEEDS_SHELL();
    const auto file = work_ / "made.txt";
    ASSERT_EQ(shell("printf first > made.txt").value("exit_code", -1), 0);
    const auto m = finished();
    const auto e = entry(m, file);
    ASSERT_EQ(e["existed"], false);
    const auto blob = record() / "blobs" / e["after_blob"].get<std::string>();
    ASSERT_EQ(bytesOf(blob), "first");
    put(file, "second");
    TurnRecorder duplicate("chat", kTurn, (home_ / "snapshots").u8string());
    EXPECT_THROW(duplicate.noteCreated({{file.u8string(), {}}}, "bash_execute"), FileChangeError);
    duplicate.finish();
    EXPECT_EQ(bytesOf(blob), "first");
    EXPECT_EQ(json::parse(bytesOf(record() / "manifest.json")), m);
}

TEST_F(FileChangesTest, DownloadKeepsActualBytesAndDropsFailedAttempts) {
    FileChangeScope active(turn_);
    const auto saved = work_ / "saved" / "file.bin";
    const std::string content("a\0b", 3);
    saveDownload(saved.u8string(), content);
    const auto existing = work_ / "other.txt";
    put(existing, "created by someone else");
    EXPECT_THROW(saveDownload(existing.u8string(), content), std::runtime_error);
    const auto m = finished();
    ASSERT_EQ(m["files"].size(), 1u);
    const auto e = entry(m, saved);
    EXPECT_EQ(e["created_dirs"], json::array({saved.parent_path().u8string()}));
    EXPECT_EQ(bytesOf(record() / "blobs" / e["after_blob"].get<std::string>()), content);
    EXPECT_EQ(bytesOf(existing), "created by someone else");
}

TEST_F(FileChangesTest, ANewFileRecordsTheFoldersMadeForIt) {
    EXPECT_TRUE(write(work_ / "a" / "b" / "new.txt", "x").value("success", false));
    const json m = finished();
    ASSERT_EQ(m["files"].size(), 1u);
    EXPECT_EQ(m["files"][0]["existed"], false);
    EXPECT_EQ(m["files"][0]["created_dirs"], json::array({(work_ / "a").u8string(), (work_ / "a" / "b").u8string()}));
}

TEST_F(FileChangesTest, AWriteIsRefusedWhenItsCopyCantBeSaved) {
    const fs::path file = work_ / "notes.txt";
    put(file, "keep");
    put(home_ / "snapshots", "a file where the folder should be");
    const json r = write(file, "changed");
    EXPECT_NE(r.dump().find("Could not save a copy"), std::string::npos) << r.dump();
    EXPECT_EQ(bytesOf(file), "keep");
}

TEST_F(FileChangesTest, WithoutARecorderNothingIsKept) {
    turn_ = nullptr;
    EXPECT_TRUE(write(work_ / "x.txt", "x").value("success", false));
    EXPECT_FALSE(fs::exists(home_));
}

TEST_F(FileChangesTest, ATurnThatChangesNothingLeavesNoFolder) {
    turn_->finish();
    EXPECT_FALSE(fs::exists(record()));
}

TEST_F(FileChangesTest, AwkwardNamesAndReadOnlyFilesAreCopied) {
    const fs::path arabic = work_ / fs::u8path("\xD9\x85\xD9\x84\xD9\x81 \xD8\xAC\xD8\xAF\xD9\x8A\xD8\xAF.txt");
    const fs::path spaced = work_ / "a b" / "it's (1).txt";
    const fs::path lengthy = work_ / (std::string(120, 'n') + ".txt");
    for (const auto& p : {arabic, spaced, lengthy}) put(p, "old");
    const fs::path locked = work_ / "locked.txt";
    put(locked, "old");
    fs::permissions(locked, fs::perms::owner_write | fs::perms::group_write | fs::perms::others_write,
                    fs::perm_options::remove);
    for (const auto& p : {arabic, spaced, lengthy, locked}) turn_->capture(p.u8string(), "file_write");
    const json m = finished();
    ASSERT_EQ(m["files"].size(), 4u);
    for (const auto& e : m["files"]) EXPECT_EQ(before(e), "old");
    fs::permissions(locked, fs::perms::owner_write, fs::perm_options::add);
    std::error_code ec;
    fs::remove_all(record(), ec);  // a copied read-only flag would stop this on Windows
    EXPECT_FALSE(ec) << ec.message();
}

TEST_F(FileChangesTest, AFileReachedThroughALinkIsOneEntry) {
    put(work_ / "real" / "f.txt", "old");
    std::error_code ec;
    fs::create_directory_symlink(work_ / "real", work_ / "link", ec);
#ifdef _WIN32
    if (ec) {
        ProcessRunner::run("mklink /J \"" + (work_ / "link").string() + "\" \"" + (work_ / "real").string() + "\"", 10000);
        ec.clear();
    }
#endif
    ASSERT_TRUE(fs::exists(work_ / "link" / "f.txt"));
    EXPECT_TRUE(isFileLink((work_ / "link").u8string()));
    turn_->capture((work_ / "link" / "f.txt").u8string(), "file_write");
    turn_->capture((work_ / "real" / "f.txt").u8string(), "file_write");
    const json m = finished();
    ASSERT_EQ(m["files"].size(), 1u);
    EXPECT_EQ(fs::u8path(m["files"][0]["path"].get<std::string>()), work_ / "real" / "f.txt");
}

TEST_F(FileChangesTest, AFolderMoveCannotTakeAUsersNewerEditWithIt) {
    NEEDS_SHELL();
    const auto file = work_ / "tree" / "sub" / "a.txt";
    ASSERT_TRUE(write(file, "agent").value("success", false));
    put(file, "user");
    put(work_ / "tre" / "a.txt", "unrelated");
    const auto refused = shell("mv tree moved");
    EXPECT_TRUE(refused.value("not_executed", false)) << refused.dump();
    EXPECT_NE(refused.value("error", "").find("changed after GAIA wrote"), std::string::npos);
    EXPECT_EQ(bytesOf(file), "user");
    EXPECT_FALSE(fs::exists(work_ / "moved"));
    EXPECT_EQ(shell("mv tre other").value("exit_code", -1), 0);
    EXPECT_EQ(bytesOf(work_ / "other" / "a.txt"), "unrelated");
    EXPECT_EQ(shell("echo ok > tree/sub/b.txt").value("exit_code", -1), 0);
    EXPECT_EQ(bytesOf(file), "user");
}

TEST_F(FileChangesTest, AScriptMayRewriteAFileGaiaWrote) {
    NEEDS_SHELL();
    const auto made = work_ / "made.txt";
    const auto edited = work_ / "edited.txt";
    put(edited, "original");
    put(work_ / "fix.sh", "for f in *.txt; do printf formatted > $f; done\n");
    ASSERT_TRUE(write(edited, "agent").value("success", false));
    ASSERT_TRUE(write(made, "agent").value("success", false));
    ASSERT_EQ(shell("sh ./fix.sh").value("exit_code", -1), 0);
    ASSERT_EQ(bytesOf(edited), "formatted");
    ASSERT_TRUE(read(edited).contains("content"));
    const auto again = write(edited, "agent again");
    ASSERT_TRUE(again.value("success", false)) << again.dump();
    const json m = finished();
    EXPECT_EQ(before(entry(m, edited)), "original") << "undo still goes back past the script";
    EXPECT_FALSE(entry(m, made)["existed"].get<bool>());
    EXPECT_EQ(entry(m, made)["after_sha256"], FileStateTracker::hashContent("formatted"));
}

TEST_F(FileChangesTest, AUsersEditIsAcceptedOnceReadAndUndoReturnsToIt) {
    const auto file = work_ / "a.txt";
    put(file, "original");
    ASSERT_TRUE(write(file, "agent").value("success", false));
    put(file, "user");
    EXPECT_FALSE(write(file, "unread").value("success", false));
    EXPECT_EQ(bytesOf(file), "user");
    ASSERT_TRUE(read(file).contains("content"));
    put(file, "user, later");
    const auto stale = write(file, "agent again");
    EXPECT_FALSE(stale.value("success", false)) << "only the version read may be replaced";
    EXPECT_NE(stale.value("error", "").find("changed"), std::string::npos) << stale.dump();
    EXPECT_THROW(turn_->capture(file.u8string(), "file_write"), FileChangeError);
    EXPECT_EQ(bytesOf(file), "user, later");
    ASSERT_TRUE(read(file).contains("content"));
    const auto again = write(file, "agent again");
    ASSERT_TRUE(again.value("success", false)) << again.dump();
    const json m = finished();
    ASSERT_EQ(m["files"].size(), 1u);
    EXPECT_EQ(before(m["files"][0]), "user, later");
    EXPECT_EQ(m["files"][0]["after_sha256"], FileStateTracker::hashContent("agent again"));
}

TEST_F(FileChangesTest, AScriptDoesNotClaimAFileTheUserChanged) {
    NEEDS_SHELL();
    const auto file = work_ / "a.txt";
    put(work_ / "fix.sh", "for f in *.txt; do printf formatted > $f; done\n");
    ASSERT_TRUE(write(file, "agent").value("success", false));
    put(file, "user");
    // The script's glob identifies the target, so stop before it overwrites a user edit.
    EXPECT_TRUE(shell("sh ./fix.sh").value("not_executed", false));
    EXPECT_EQ(bytesOf(file), "user");
    const json m = finished();
    EXPECT_EQ(entry(m, file)["after_sha256"], FileStateTracker::hashContent("agent"));
    EXPECT_TRUE(m["untracked"].empty());
}

TEST_F(FileChangesTest, AFileReappearingDuringRecreationIsProtected) {
    const auto file = work_ / "a.txt";
    ASSERT_TRUE(write(file, "draft").value("success", false));
    fs::remove(file);
    turn_->noteRead(file.u8string(), "");
    put(file, "restored");
    bool applied = false;
    EXPECT_THROW(turn_->write(file.u8string(), "file_write", "replacement", [&] {
        applied = true;
        return std::string();
    }), FileChangeError);
    EXPECT_FALSE(applied);
    EXPECT_EQ(bytesOf(file), "restored");
    EXPECT_EQ(entry(finished(), file)["after_sha256"], FileStateTracker::hashContent("draft"));
}

TEST_F(FileChangesTest, FileWriteAfterADeletedShellWritePreservesTheDeletionForUndo) {
    NEEDS_SHELL();
    const auto file = work_ / "notes.txt";
    put(file, "original");
    ASSERT_EQ(shell("printf draft > notes.txt").value("exit_code", -1), 0);
    ASSERT_FALSE(FileStateTracker::instance().hasRecord(file.u8string()));
    fs::remove(file);
    ASSERT_TRUE(write(file, "new").value("success", false));
    EXPECT_EQ(bytesOf(file), "new");
    EXPECT_FALSE(entry(finished(), file)["existed"].get<bool>());
}

TEST_F(FileChangesTest, AFileTheUserDeletedCanBeWrittenAgain) {
    const auto file = work_ / "a.txt";
    put(file, "original");
    ASSERT_TRUE(write(file, "agent").value("success", false));
    fs::remove(file);
    const auto again = write(file, "agent again");
    ASSERT_TRUE(again.value("success", false)) << again.dump();
    const json m = finished();
    ASSERT_EQ(m["files"].size(), 1u);
    EXPECT_FALSE(m["files"][0]["existed"].get<bool>()) << "undo returns to the user's deletion";
}

TEST_F(FileChangesTest, RefusingALaterTargetKeepsTheFirstDirectWriteProtected) {
    NEEDS_SHELL();
    const auto first = work_ / "a.txt";
    const auto second = work_ / "b.txt";
    ASSERT_TRUE(write(first, "first").value("success", false));
    ASSERT_TRUE(write(second, "second").value("success", false));
    put(second, "edited second");
    const auto untracked = work_ / "untracked.txt";
    put(untracked, "original");
    const auto refused = shell("echo x > untracked.txt && echo x > a.txt && echo y > b.txt");
    EXPECT_TRUE(refused.value("not_executed", false)) << refused.dump();
    EXPECT_EQ(bytesOf(first), "first");
    put(untracked, "later user edit");
    put(first, "edited first");
    EXPECT_TRUE(shell("echo z > a.txt").value("not_executed", false));
    EXPECT_EQ(bytesOf(first), "edited first");
    const auto m = finished();
    EXPECT_TRUE(entry(m, untracked).is_null());
    const auto e = entry(m, first);
    EXPECT_EQ(bytesOf(record() / "blobs" / e["after_blob"].get<std::string>()), "first");
}

TEST_F(FileChangesTest, AShellResultDoesNotIncludeLaterUserEditsOrRecreatedFiles) {
    NEEDS_SHELL();
    const auto existing = work_ / "existing";
    const auto made = work_ / "made";
    const auto gone = work_ / "gone";
    put(existing, "before");
    put(gone, "old");
    ASSERT_EQ(shell("printf one > existing && printf two > made && rm gone").value("exit_code", -1), 0);
    put(existing, "later");
    put(made, "later");
    put(gone, "recreated");
    EXPECT_TRUE(shell("echo unsafe > gone").value("not_executed", false));
    const auto m = finished();
    EXPECT_EQ(bytesOf(record() / "blobs" / entry(m, existing)["after_blob"].get<std::string>()), "one");
    EXPECT_EQ(bytesOf(record() / "blobs" / entry(m, made)["after_blob"].get<std::string>()), "two");
    EXPECT_EQ(entry(m, gone)["after_exists"], false);
    EXPECT_EQ(bytesOf(gone), "recreated");
}

TEST_F(FileChangesTest, AWatchedFileChangedOnlyAfterTheCommandIsNotAnAgentEdit) {
    const auto file = work_ / "folder" / "notes.txt";
    put(file, "same");
    {
        FileChangeScope active(turn_);
        FolderWatchLimits left;
        const auto watch = watchFolder(file.parent_path().u8string(), "bash_execute", left);
        ASSERT_TRUE(watch);
        noteFolderChanges(*watch);
    }
    put(file, "user edit");
    EXPECT_TRUE(finished()["files"].empty());
}

TEST_F(FileChangesTest, AShellDeleteAndRenameAreFullyRecorded) {
    NEEDS_SHELL();
    put(work_ / "gone.txt", "g");
    put(work_ / "old name.txt", "o");
    put(work_ / "sub" / "keep.txt", "k");
    shell("rm gone.txt && mv 'old name.txt' new.txt && mv new.txt sub/");
    ASSERT_EQ(bytesOf(work_ / "sub" / "new.txt"), "o");
    const json m = finished();
    EXPECT_TRUE(m["untracked"].empty()) << m.dump(1);
    EXPECT_EQ(before(entry(m, work_ / "gone.txt")), "g");
    EXPECT_EQ(entry(m, work_ / "gone.txt")["after_exists"], false);
    EXPECT_EQ(before(entry(m, work_ / "old name.txt")), "o");
    EXPECT_EQ(entry(m, work_ / "sub" / "new.txt")["existed"], false);
    EXPECT_TRUE(entry(m, work_ / "sub" / "keep.txt").is_null());
}

TEST_F(FileChangesTest, AMoveOntoAFileKeepsWhatItReplaced) {
    NEEDS_SHELL();
    put(work_ / "a.txt", "a");
    put(work_ / "dir" / "a.txt", "replaced");
    shell("mv -f *.txt dir");
    const json m = finished();
    EXPECT_TRUE(m["untracked"].empty()) << m.dump(1);
    EXPECT_EQ(before(entry(m, work_ / "dir" / "a.txt")), "replaced");
    EXPECT_EQ(before(entry(m, work_ / "a.txt")), "a");
}

TEST_F(FileChangesTest, AMovedOrDeletedFolderIsRecordedFileByFile) {
    NEEDS_SHELL();
    put(work_ / "src" / "x" / "1.txt", "1");
    put(work_ / "old" / "2.txt", "2");
    shell("mv src dst; rm -rf old");
    const json m = finished();
    EXPECT_TRUE(m["untracked"].empty()) << m.dump(1);
    EXPECT_EQ(before(entry(m, work_ / "src" / "x" / "1.txt")), "1");
    EXPECT_EQ(before(entry(m, work_ / "old" / "2.txt")), "2");
    const json made = entry(m, work_ / "dst" / "x" / "1.txt");
    ASSERT_FALSE(made.is_null());
    EXPECT_EQ(made["created_dirs"].size(), 2u);
}

TEST_F(FileChangesTest, ReadsAreNotNoted) {
    NEEDS_SHELL();
    put(work_ / "a.txt", "a");
    shell("cat a.txt");
    shell("ls -la | head -3");
    finished();
    EXPECT_FALSE(fs::exists(record()));
}

TEST_F(FileChangesTest, TwoSkillCallsAreTwoEntriesButAPolledCommandIsOne) {
    for (int i = 0; i < 2; ++i) turn_->noteUntracked("send-email/create_draft", "");
    for (int i = 0; i < 2; ++i) turn_->noteUntracked("shell", "make all");
    EXPECT_EQ(finished()["untracked"].size(), 3u);
}

TEST_F(FileChangesTest, OnlyTheDraftRemainsAfterAnUnsentReplyAndAnAlreadyGoneEvent) {
    {
        const FileChangeScope active(turn_);
        recordSkillOutcome("calendar/cancel_calendar_event", {{"status", "success"}, {"acted", false}});
        recordSkillOutcome("send-email/reply_to_message",
                           {{"status", "error"}, {"draft_created", true}, {"result", {{"sent", false}}}});
        recordSkillOutcome("custom/write", {{"status", "error"}, {"result", {{"draft_created", true}}}});
    }
    const json m = finished();
    ASSERT_EQ(m["untracked"].size(), 1u);
    EXPECT_EQ(m["untracked"][0]["kind"], "send-email/create_draft");
    EXPECT_FALSE(m["untracked"][0].contains("uncertain"));
}

TEST_F(FileChangesTest, AReplyTimeoutNamesOnlyTheStepThatMayHaveHappened) {
    {
        const FileChangeScope active(turn_);
        recordSkillOutcome("send-email/reply_to_message", {{"status", "error"}, {"draft_created", "unknown"}});
        recordSkillOutcome("send-email/reply_to_message", {{"status", "error"}, {"uncertain", true}});
    }
    const json m = finished();
    ASSERT_EQ(m["untracked"].size(), 2u);
    EXPECT_EQ(m["untracked"][0]["kind"], "send-email/create_draft");
    EXPECT_EQ(m["untracked"][1]["kind"], "send-email/reply_to_message");
    for (const auto& work : m["untracked"]) EXPECT_EQ(work["uncertain"], true);
}

TEST_F(FileChangesTest, OnlyACallWithAnUnknownEndIsMarkedSo) {
    turn_->noteUntracked("send-email/send_now", "", true);
    turn_->noteUntracked("send-email/create_draft", "");
    const json m = finished();
    ASSERT_EQ(m["untracked"].size(), 2u);
    EXPECT_EQ(m["untracked"][0]["uncertain"], true);
    EXPECT_FALSE(m["untracked"][1].contains("uncertain"));
}

TEST_F(FileChangesTest, WhatACommandHidesIsNotedAndTheFilesItNamesAreStillCopied) {
    NEEDS_SHELL();
    put(work_ / "data" / "in.txt", "in");
    const std::string folder = (work_ / "data").generic_u8string();
    shell("sh -c 'exec 3>\"$0/in.txt\"; echo out >&3' '" + folder + "'");
    const json m = finished();
    ASSERT_EQ(m["untracked"].size(), 1u);
    EXPECT_EQ(m["untracked"][0]["kind"], "shell");
    EXPECT_EQ(m["untracked"][0]["may_write"], true);
    ASSERT_FALSE(entry(m, work_ / "data" / "in.txt").is_null()) << m.dump(1);
    EXPECT_EQ(before(entry(m, work_ / "data" / "in.txt")), "in");
}

TEST_F(FileChangesTest, AScriptThatSortsAFolderItNamesIsUndoneFileByFile) {
    NEEDS_SHELL();
    const std::string python = BashTools::findPython().command;
    if (python.empty()) GTEST_SKIP() << "needs Python";
    put(work_ / "inbox" / "a.txt", "a");
    put(work_ / "inbox" / "same.txt", "s");
    const std::string inbox = (work_ / "inbox").generic_u8string();
    put(work_ / "tidy.py", "import os\nd = r'" + inbox + "'\nos.mkdir(d + '/texts')\nos.rename(d + '/a.txt', d + '/texts/b.txt')\n");
    const json ran = shell(python + " tidy.py");
    ASSERT_EQ(ran["exit_code"], 0) << ran.dump();
    const json m = finished();
    EXPECT_EQ(m["untracked"].size(), 1u);
    EXPECT_EQ(m["files"].size(), 2u) << m.dump(1);
    EXPECT_EQ(before(entry(m, work_ / "inbox" / "a.txt")), "a");
    EXPECT_EQ(entry(m, work_ / "inbox" / "texts" / "b.txt")["created_dirs"].size(), 1u);
}

TEST_F(FileChangesTest, RecentInputsAreNotResultsButOverwritesStillCount) {
    const auto start = fs::file_time_type::clock::now() - std::chrono::hours(1);
    const std::vector<std::string> folders{work_.u8string()};
    put(work_ / "sales.csv", "input");
    put(work_ / "old.png", "one");
    put(work_ / "more.csv", "before");
    const auto before = TurnRecorder::recentOutputs(folders, start);
    ASSERT_EQ(before.size(), 3u);
    const auto oldTime = fs::last_write_time(work_ / "more.csv");
    turn_->noteUntracked("shell", "plot");
    put(work_ / "chart.png", "new");
    put(work_ / "debug.log", "working");
    put(work_ / "old.png", "two");
    fs::last_write_time(work_ / "old.png", start + std::chrono::minutes(1));
    put(work_ / "more.csv", "after");
    fs::last_write_time(work_ / "more.csv", oldTime);
    const auto after = TurnRecorder::recentOutputs(folders, start);
    turn_->noteUntrackedOutputs("shell", "plot", before, after);
    turn_->noteUntrackedOutputs("shell", "plot", before, after);
    const json m = finished();
    ASSERT_EQ(m["untracked"].size(), 1u);
    const auto& paths = m["untracked"][0]["paths"];
    ASSERT_EQ(paths.size(), 3u) << m.dump(1);
    std::set<std::string> names;
    for (const auto& path : paths) names.insert(fs::u8path(path.get<std::string>()).filename().u8string());
    EXPECT_EQ(names, (std::set<std::string>{"chart.png", "old.png", "more.csv"}));
    EXPECT_TRUE(m["files"].empty()) << "untracked results never become Undo targets";
}

TEST_F(FileChangesTest, OnlyAnIdenticalDeliveredCopyHidesAnUnnamedScratchResult) {
    const auto own = base_ / "scratch";
    fs::create_directories(own);
    turn_->setOwnFolder(own.u8string());
    turn_->noteUntracked("shell", "plot");
    for (const char* name : {"chart.svg", "different.svg", "missing.svg", "only.png"}) {
        turn_->capture((own / name).u8string(), "file_write");
        put(own / name, "one");
    }
    put(work_ / "chart.svg", "one");
    put(work_ / "different.svg", "two");
    put(work_ / "missing.svg", "one");
    const auto outputs = TurnRecorder::recentOutputs({work_.u8string()}, fs::file_time_type::min());
    ASSERT_EQ(outputs.size(), 3u);
    turn_->noteUntrackedOutputs("shell", "plot", {}, outputs);
    fs::remove(work_ / "missing.svg");
    turn_->finish("Here are your charts.");
    const json m = json::parse(bytesOf(record() / "manifest.json"));
    ASSERT_EQ(m["files"].size(), 4u) << "every scratch copy stays covered by Undo";
    EXPECT_TRUE(entry(m, own / "chart.svg").value("temporary", false)) << m.dump(1);
    for (const char* name : {"different.svg", "missing.svg", "only.png"})
        EXPECT_FALSE(entry(m, own / name).value("temporary", false)) << name;
}

TEST_F(FileChangesTest, NamingAScratchPathKeepsEvenAnIdenticalCopyVisible) {
    const auto own = base_ / "scratch";
    fs::create_directories(own);
    turn_->setOwnFolder(own.u8string());
    turn_->capture((own / "chart.svg").u8string(), "file_write");
    put(own / "chart.svg", "one");
    turn_->noteUntracked("shell", "plot");
    put(work_ / "chart.svg", "one");
    turn_->noteUntrackedOutputs("shell", "plot", {},
                                TurnRecorder::recentOutputs({work_.u8string()}, fs::file_time_type::min()));
    turn_->finish("Open " + (own / "chart.svg").u8string());
    const json m = json::parse(bytesOf(record() / "manifest.json"));
    EXPECT_FALSE(entry(m, own / "chart.svg").value("temporary", false)) << m.dump(1);
}

TEST_F(FileChangesTest, LeadingCdDoesNotMakeARecentInputAnOutput) {
    const std::string python = BashTools::findPython().command;
    if (python.empty()) GTEST_SKIP() << "needs Python";
    const auto nested = work_ / "sales & data";
    put(nested / "sales.csv", "input");
    // Keep the unchanged input inside the candidate window on slow workers too.
    fs::last_write_time(nested / "sales.csv", fs::file_time_type::clock::now() + std::chrono::minutes(1));
    const auto ran = shell("cd \"sales & data\" && " + python +
                           " -c \"open('sales.csv').read(); open('chart.png','w').write('x')\"");
    ASSERT_EQ(ran["exit_code"], 0) << ran.dump();
    const json m = finished();
    ASSERT_EQ(m["untracked"].size(), 1u) << m.dump(1);
    const auto& paths = m["untracked"][0]["paths"];
    ASSERT_EQ(paths.size(), 1u) << m.dump(1);
    EXPECT_EQ(fs::u8path(paths[0].get<std::string>()).filename(), "chart.png");
    EXPECT_TRUE(m["files"].empty());
}

TEST_F(FileChangesTest, AFileSavedByItsNameAloneIsListedButNotUndone) {
    NEEDS_SHELL();
    const std::string python = BashTools::findPython().command;
    if (python.empty()) GTEST_SKIP() << "needs Python";
    const auto old = fs::file_time_type::clock::now() - std::chrono::hours(48);
    fs::create_directories(work_ / "bakery");
    for (const char* name : {"sales.csv", "bakery/photo.png"}) {
        put(work_ / fs::u8path(name), "mine");
        fs::last_write_time(work_ / fs::u8path(name), old);
    }
    const auto listed = [&](const json& m) {
        std::set<std::string> names;
        for (const auto& u : m["untracked"])
            for (const auto& p : u["paths"]) names.insert(fs::u8path(p.get<std::string>()).filename().u8string());
        return names;
    };
    const json ran = shell(python + " -c \"open('chart.png', 'w').write('x'); open('run.log', 'w').write('x'); "
                                    "import os; os.rename('bakery/photo.png', 'photo.png')\"");
    ASSERT_EQ(ran["exit_code"], 0) << ran.dump();
    ASSERT_EQ(shell("cd bakery && " + python + " -c \"open('menu.html', 'w').write('x')\"")["exit_code"], 0);
    const json m = finished();
    EXPECT_EQ(listed(m), (std::set<std::string>{"chart.png", "menu.html"})) << m.dump(1);
    EXPECT_TRUE(m["files"].empty()) << "undo would delete a file the command only moved: " << m["files"].dump(1);
}

TEST_F(FileChangesTest, AChartAScriptSavedInGaiasOwnFolderIsKept) {
    // Both cmd.exe and POSIX shells support these commands.
    const std::string python = BashTools::findPython().command;
    if (python.empty()) GTEST_SKIP() << "needs Python";
    const fs::path own = work_ / "scratch";
    put(own / "plot.py", "open('chart.png', 'w').write('x')\nopen('notes.log', 'w').write('x')\n");
    turn_->setOwnFolder(own.u8string());
    ASSERT_EQ(shell("cd scratch && " + python + " plot.py")["exit_code"], 0);
    // Inline code, in a folder only the unquoted cd names.
    ASSERT_EQ(shell("cd scratch && " + python + " -c \"open('plan.pdf', 'w').write('x')\"")["exit_code"], 0);
    turn_->finish("Here is your chart.");
    const json m = json::parse(bytesOf(record() / "manifest.json"));
    ASSERT_FALSE(entry(m, own / "chart.png").is_null()) << m.dump(1);
    ASSERT_FALSE(entry(m, own / "plan.pdf").is_null()) << m.dump(1);
    EXPECT_FALSE(entry(m, own / "chart.png").value("temporary", false)) << m.dump(1);
    EXPECT_FALSE(entry(m, own / "plan.pdf").value("temporary", false)) << m.dump(1);
    EXPECT_TRUE(entry(m, own / "notes.log").value("temporary", false)) << m.dump(1);
}

TEST_F(FileChangesTest, WorkingInAFolderDoesNotCopyIt) {
    NEEDS_SHELL();
    put(work_ / "project" / "main.c", "x");
    shell("cd \"" + (work_ / "project").generic_u8string() + "\" && make --version");
    EXPECT_TRUE(finished()["files"].empty());
}

TEST_F(FileChangesTest, MakingAFolderThatIsAlreadyThereCopiesNothing) {
    NEEDS_SHELL();
    for (int i = 0; i < 1100; ++i) put(work_ / "build" / (std::to_string(i) + ".o"), "x");
    ASSERT_EQ(shell("mkdir -p build && touch build && touch build/new.txt")["exit_code"], 0);
    const json m = finished();
    EXPECT_TRUE(m["untracked"].empty()) << m["untracked"].dump();
    ASSERT_EQ(m["files"].size(), 1u);
    EXPECT_EQ(entry(m, work_ / "build" / "new.txt")["existed"], false);
}

TEST_F(FileChangesTest, LinesWhoseWritesCantAllBeNamedAreIncomplete) {
    const auto complete = [&](const std::string& c) {
        return judgeShellCommand(c, work_.generic_u8string(), {}, nullptr).writes.complete;
    };
    for (const char* c : {"rm a", "mv a b", "cp -r a b", "touch a && rm b", "echo hi > a", "cat a | tee b", "sed -i s/a/b/ f",
                          "cd sub && rm a", "mkdir -p x"}) {
        EXPECT_TRUE(complete(c)) << c;
    }
    for (const char* c : {"python x.py", "rm \"$X\"", "rm $(cat list)", "xargs rm < list", "find . -delete", "mv -t d a",
                          "cp -b a b", "sed -i.bak s/a/b/ f", "for f in a b; do rm $f; done", "tar xf a.tar", "git checkout .",
                          "make", "ln -s a b", "chmod +x a", "./run.sh"}) {
        EXPECT_FALSE(complete(c)) << c;
    }
}

TEST_F(FileChangesTest, AWatchedFolderDropsWhatStayedTheSame) {
    put(work_ / "w" / "same.txt", "s");
    put(work_ / "w" / "moved.txt", "m");
    {
        const FileChangeScope scope(turn_);
        FolderWatchLimits left;
        const auto watch = watchFolder((work_ / "w").u8string(), "bash_execute", left);
        ASSERT_TRUE(watch);
        fs::rename(work_ / "w" / "moved.txt", work_ / "w" / "to.txt");
        noteFolderChanges(*watch);
    }
    const json m = finished();
    EXPECT_EQ(m["files"].size(), 2u) << m.dump(1);
    EXPECT_TRUE(entry(m, work_ / "w" / "same.txt").is_null());
    EXPECT_EQ(std::distance(fs::directory_iterator(record() / "blobs"), {}), 2);
}

TEST_F(FileChangesTest, AFolderPastTheLimitIsNotHalfCopied) {
    for (int i = 0; i < 4; ++i) put(work_ / "w" / (std::to_string(i) + ".txt"), "x");
    const FileChangeScope scope(turn_);
    FolderWatchLimits left{3, 1000};
    EXPECT_FALSE(watchFolder((work_ / "w").u8string(), "bash_execute", left));
    EXPECT_FALSE(fs::exists(record()));
}

TEST_F(FileChangesTest, ScriptsNameFoldersByFullPath) {
    put(work_ / "in" / "f.txt", "x");
    const std::string in = (work_ / "in").generic_u8string();
    EXPECT_EQ(foldersNamedIn("p = '" + in + "/f.txt'\nq = \"" + in + "\"\nr = 'relative/x'\ns = '/'").size(), 1u);
}

TEST_F(FileChangesTest, TheUndoStoreIsNeverSearchedOrIndexed) {
    testsupport::EnvGuard home("GAIA_HOME");
    home.set(home_.u8string());
    put(home_ / "snapshots" / "chat" / kTurn / "blobs" / "plan-secret.txt", "kept words");
    put(home_ / "plan-visible.txt", "kept words");
    EXPECT_TRUE(isUndoStore((home_ / "snapshots" / "chat").u8string()));
    EXPECT_FALSE(isUndoStore((home_ / "snapshots-of-mine").u8string()));
    ToolRegistry registry;
    registry.registerTool(FileIOTools::fileSearch());
    const std::string found =
        registry.executeTool("file_search", {{"path", home_.u8string()}, {"pattern", "plan-*.txt"}}).dump();
    EXPECT_NE(found.find("plan-visible"), std::string::npos) << found;
    EXPECT_EQ(found.find("plan-secret"), std::string::npos) << found;
    const std::string inside =
        registry.executeTool("file_search", {{"path", (home_ / "snapshots").u8string()}, {"pattern", "*.txt"}}).dump();
    EXPECT_NE(inside.find("never searched"), std::string::npos) << inside;

    DocumentIndex index;
    index.registerTools(registry);
    registry.setConfirmCallback([](const auto&...) { return ToolConfirmResult::ALLOW_ONCE; });
    const json indexed = registry.executeTool("index_document", {{"path", home_.u8string()}});
    EXPECT_NE(indexed.dump().find("plan-visible"), std::string::npos) << indexed.dump();
    EXPECT_EQ(indexed.dump().find("plan-secret"), std::string::npos) << indexed.dump();

    const auto copies = home_ / "snapshots" / "chat" / kTurn / "blobs";
    const auto file = (copies / "plan-secret.txt").u8string();
    const json direct = registry.executeTool("file_search", {{"pattern", file}, {"content_pattern", "kept"}});
    EXPECT_NE(direct.value("error", "").find("never searched"), std::string::npos) << direct;
    EXPECT_THROW(index.indexFile(file), std::runtime_error);
    EXPECT_THROW(index.indexDirectory(copies.u8string()), std::runtime_error);
    EXPECT_THROW(index.watchDirectory(copies.u8string()), std::runtime_error);
}

// Not a pass/fail speed gate: prints what a copy costs, and fails only when something is badly wrong.
TEST_F(FileChangesTest, CopyTime) {
    std::vector<std::size_t> sizes = {1024};
    if (std::getenv("GAIA_TEST_COPY_TIME")) sizes.push_back(std::size_t{100} * 1024 * 1024);
    for (const std::size_t size : sizes) {
        const fs::path file = work_ / std::to_string(size);
        put(file, std::string(size, 'x'));
        TurnRecorder turn("chat", size == 1024 ? "20260102030405-00000001" : "20260102030405-00000002",
                          (home_ / "snapshots").u8string());
        const auto start = std::chrono::steady_clock::now();
        turn.capture(file.u8string(), "file_write");
        const auto copied = std::chrono::steady_clock::now();
        turn.finish();
        const auto done = std::chrono::steady_clock::now();
        const auto ms = [](auto d) { return std::chrono::duration<double, std::milli>(d).count(); };
        std::cout << size << " bytes: copy " << ms(copied - start) << " ms, end of turn " << ms(done - copied) << " ms\n";
        EXPECT_LT(ms(done - start), 30000);
    }
}
