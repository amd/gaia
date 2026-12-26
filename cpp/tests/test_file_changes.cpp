// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "../agents/gaiacpp/bash_tools.h"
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

TEST(FilesPythonSaves, NamesWhatPlainCodeSavesAndGivesUpOnTheRest) {
    const auto saves = [](const std::string& c) { return filesPythonSaves(c); };
    const auto none = std::vector<std::string>{};
    // As a model checks for a package, reads a workbook and makes one.
    EXPECT_EQ(saves("python -c \"import importlib.util; print('OK' if importlib.util.find_spec('openpyxl') else 'MISSING')\""), none);
    EXPECT_EQ(saves("python -c \"\nimport openpyxl\nwb = openpyxl.load_workbook(r'C:\\Docs\\b.xlsx', data_only=True)\nfor ws in wb.worksheets:\n    print(ws.title)\n\""), none);
    EXPECT_EQ(saves("python -c \"import csv, json as j; print(len(list(csv.reader(open('a.csv', encoding='utf-8')))))\""), none);
    EXPECT_EQ(saves("python -c \"from pypdf import PdfReader; print(len(PdfReader('a.pdf').pages))\""), none);
    EXPECT_EQ(saves("python << 'EOF'\nfrom openpyxl import Workbook\nfrom openpyxl.styles import Font\nwb = Workbook()\npath = r'C:\\Docs\\b.xlsx'\nwb.save(path)\nwb.save('copy.xlsx')\nEOF"),
              (std::vector<std::string>{"C:\\Docs\\b.xlsx", "copy.xlsx"}));
    for (const char* c : {"python -c \"import os; os.remove('a')\"", "python -c \"import json, shutil\"",
                          "python -c \"open('a.txt', 'w')\"", "python -c \"open('a.txt', mode=m)\"",
                          "python -c \"f = open; f('a', 'w')\"", "python -c \"exec(input())\"",
                          "python -c \"__import__('os').remove('a')\"", "python -c \"import sys; sys.modules['os']\"",
                          "python -c \"import openpyxl as o; o.Workbook().save(name())\"",
                          "python -c \"import openpyxl as o; p='a'; p='b'; o.Workbook().save(p)\"",
                          "python -c \"import openpyxl as o; o.Workbook().save('$HOME/a.xlsx')\"",
                          "python -c \"import openpyxl as o; s = o.Workbook().save; s('a')\"",
                          "python -c \"import json; json.dump({}, f)\"", "python tidy.py", "node -e \"1\"",
                          "python -c \"import csv; csv.writer(f).writerow([1])\"", "python -c \"print($(rm a))\"",
                          "python - <<'EOF'\nfrom pypdf import PdfWriter\nwith PdfWriter('merged.pdf') as w:\n    w.append('a.pdf')\nEOF",
                          "python -c \"import pdfplumber; pdfplumber.repair('a.pdf', outfile='b.pdf')\"",
                          "python - <<'EOF'\nimport openpyxl as o\np = 'a'\np += '.xlsx'\no.Workbook().save(p)\nEOF",
                          "python - <<'EOF'\nimport openpyxl as o\np = 'a.xlsx'\nfor p in names:\n    o.Workbook().save(p)\nEOF",
                          "python - <<'EOF'\nimport openpyxl as o\np = 'a.xlsx'\np, n = names\no.Workbook().save(p)\nEOF",
                          "python -c \"print('`rm a`')\"", "python -c \"import json, \\\n os; os.system(c)\"",
                          "python -c \"import importlib.util as u; u.spec_from_file_location('a', 'a.py').loader.exec_module(m)\""}) {
        EXPECT_FALSE(saves(c)) << c;
    }
    EXPECT_FALSE(saves("python -c \"" + std::string(20000, 'x') + "\""));
}

TEST_F(FileChangesTest, ReadingWithPythonIsNotNotedAndWhatItSavesIsUndone) {
    NEEDS_SHELL();
    if (BashTools::findPython().command.empty()) GTEST_SKIP() << "needs Python";
    const std::string python = BashTools::findPython().command;
    put(work_ / "docx.py", "class Document:\n    def save(self, to):\n        open(to, 'w').write('new')\n");
    put(work_ / "old.docx", "old");
    ASSERT_EQ(shell(python + " -c \"import json; print(json.loads('1'))\"")["exit_code"], 0);
    const json ran = shell(python + " - <<'EOF'\nimport docx\nd = docx.Document()\nd.save('old.docx')\nd.save('made.docx')\nEOF");
    ASSERT_EQ(ran["exit_code"], 0) << ran.dump();
    const json m = finished();
    EXPECT_TRUE(m["untracked"].empty()) << m.dump(1);
    EXPECT_EQ(before(entry(m, work_ / "old.docx")), "old");
    EXPECT_EQ(entry(m, work_ / "made.docx")["existed"], false);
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
