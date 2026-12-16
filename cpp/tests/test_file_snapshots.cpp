// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <filesystem>
#include <fstream>
#include <sstream>
#include <thread>

#include <gtest/gtest.h>
#include <nlohmann/json.hpp>

#include "gaia/file_snapshots.h"
#include "gaia/process.h"
#include "gaia/skill_tool_host.h"
#include "support/unique_temp.h"

namespace fs = std::filesystem;
using json = nlohmann::json;
using gaia::RecordingScope;
using gaia::SnapshotError;
using gaia::TurnRecorder;

namespace {

struct Dir {
    fs::path path;
    explicit Dir(const std::string& name) : path(fs::temp_directory_path() / testsupport::perProcess(name)) {
        fs::remove_all(path);
        fs::create_directories(path);
    }
    ~Dir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

void write(const fs::path& p, const std::string& text) {
    fs::create_directories(p.parent_path());
    std::ofstream(p, std::ios::binary) << text;
}

std::string read(const fs::path& p) {
    std::ifstream in(p, std::ios::binary);
    std::stringstream s;
    s << in.rdbuf();
    return s.str();
}

json manifestOf(const fs::path& turnDir) { return json::parse(read(turnDir / "manifest.json")); }

}  // namespace

TEST(FileSnapshots, ATurnKeepsEachFileAsItWasAndAsItLeftIt) {
    Dir d("gaia_snapshots_turn");
    const fs::path work = d.path / "work";
    write(work / "a.txt", "before");
    TurnRecorder rec("chat-1", "20261214120000-abcdef01", (d.path / "snapshots").u8string());
    {
        RecordingScope scope(rec);
        EXPECT_TRUE(gaia::recordingTurn());
        gaia::beforeChange((work / "a.txt").u8string(), "file_edit");
        write(work / "a.txt", "after");
        gaia::beforeChange((work / "a.txt").u8string(), "file_edit");  // the first copy stands
        gaia::beforeChange((work / "new" / "b.txt").u8string(), "file_write");
        write(work / "new" / "b.txt", "made");
        gaia::noteUntracked("shell", "ls", {}, /*mayWrite=*/false);
    }
    EXPECT_FALSE(gaia::recordingTurn());
    gaia::beforeChange((work / "a.txt").u8string(), "file_edit");  // outside a turn: nothing
    rec.finish();

    const json m = manifestOf(rec.directory());
    EXPECT_EQ(m["version"], 1);
    EXPECT_EQ(m["session_id"], "chat-1");
    EXPECT_FALSE(m["finished_at"].is_null());
    ASSERT_EQ(m["files"].size(), 2u);
    const json& edited = m["files"][0];
    EXPECT_EQ(edited["tool"], "file_edit");
    EXPECT_EQ(edited["existed"], true);
    EXPECT_EQ(read(fs::u8path(rec.directory()) / "blobs" / edited["before_blob"].get<std::string>()), "before");
    EXPECT_EQ(edited["before_size"], 6);
    EXPECT_EQ(edited["after_exists"], true);
    EXPECT_EQ(read(fs::u8path(rec.directory()) / "blobs" / edited["after_blob"].get<std::string>()), "after");
    const json& created = m["files"][1];
    EXPECT_EQ(created["existed"], false);
    ASSERT_EQ(created["created_dirs"].size(), 1u);
    EXPECT_EQ(fs::u8path(created["created_dirs"][0].get<std::string>()).filename(), "new");
    EXPECT_EQ(m["untracked"][0]["may_write"], false);
}

TEST(FileSnapshots, ATurnThatChangedNothingLeavesNoFolderAndABadIdIsRefused) {
    Dir d("gaia_snapshots_empty");
    TurnRecorder rec("chat-1", "turn-1", d.path.u8string());
    rec.noteUntracked("shell", "ls", {}, false);
    rec.finish();
    EXPECT_FALSE(fs::exists(rec.directory()));
    EXPECT_THROW(TurnRecorder("../x", "turn", d.path.u8string()), SnapshotError);
    EXPECT_THROW(TurnRecorder("chat", "a/b", d.path.u8string()), SnapshotError);
}

TEST(FileSnapshots, AShellCommandThatMayWriteMarksTheTurnAndAWriteAfterTheEndIsNoted) {
    Dir d("gaia_snapshots_late");
    write(d.path / "a.txt", "x");
    TurnRecorder rec("chat-1", "turn-1", (d.path / "snapshots").u8string());
    rec.noteUntracked("shell", "rm -rf build");
    rec.finish();
    rec.capture((d.path / "a.txt").u8string(), "file_write");
    rec.finish();  // a second finish keeps what was saved
    const json m = manifestOf(rec.directory());
    ASSERT_EQ(m["untracked"].size(), 2u);
    EXPECT_EQ(m["untracked"][0]["detail"], "rm -rf build");
    EXPECT_EQ(m["untracked"][1]["kind"], "late_write");
    EXPECT_TRUE(m["files"].empty()) << "a late write has no copy to keep";
}

TEST(FileSnapshots, AnotherProcesssCopiesAreAdoptedOnlyFromTheTurnsStagingFolder) {
    Dir d("gaia_snapshots_adopt");
    write(d.path / "work" / "book.xlsx", "old workbook");
    TurnRecorder rec("chat-1", "turn-1", (d.path / "snapshots").u8string());
    RecordingScope scope(rec);
    const fs::path staging = fs::u8path(gaia::undoStagingDirectory());
    write(staging / "0000.staged", "old workbook");
    gaia::adoptUndoRecord({{"files",
                            {{{"path", (d.path / "work" / "book.xlsx").u8string()},
                              {"tool", "chart_into_workbook"},
                              {"existed", true},
                              {"staged", (staging / "0000.staged").u8string()}}}},
                           {"untracked", json::array()}});
    write(d.path / "stray.staged", "x");
    EXPECT_THROW(gaia::adoptUndoRecord({{"files",
                                         {{{"path", (d.path / "other.txt").u8string()},
                                           {"existed", true},
                                           {"staged", (d.path / "stray.staged").u8string()}}}}}),
                 SnapshotError);
    write(d.path / "work" / "book.xlsx", "new workbook");
    rec.finish();
    const json m = manifestOf(rec.directory());
    ASSERT_EQ(m["files"].size(), 1u);
    EXPECT_EQ(m["files"][0]["tool"], "chart_into_workbook");
    EXPECT_EQ(read(fs::u8path(rec.directory()) / "blobs" / m["files"][0]["before_blob"].get<std::string>()),
              "old workbook");
    EXPECT_FALSE(fs::exists(staging)) << "the staging folder is cleared at the end";
}

TEST(FileSnapshots, ALongNoteIsCutOnACharacterAndTheTurnKeepsSaving) {
    Dir d("gaia_snapshots_utf8");
    TurnRecorder rec("chat-1", "turn-1", (d.path / "snapshots").u8string());
    std::string command(499, 'a');
    command += "\xc3\xa9 and more";  // an accented letter across byte 500
    rec.noteUntracked("shell", command);
    write(d.path / "a.txt", "x");
    EXPECT_NO_THROW(rec.capture((d.path / "a.txt").u8string(), "file_edit"));
    rec.finish();
    const json m = manifestOf(rec.directory());
    EXPECT_EQ(m["untracked"][0]["detail"], std::string(499, 'a'));
    EXPECT_FALSE(m["finished_at"].is_null());
}

TEST(FileSnapshots, AMalformedRecordFromAnotherProcessAddsNothing) {
    Dir d("gaia_snapshots_malformed");
    write(d.path / "a.txt", "old");
    TurnRecorder rec("chat-1", "turn-1", (d.path / "snapshots").u8string());
    // A tool that names no tool is fine, as in the Python API.
    rec.adopt({{"files", {{{"path", (d.path / "new.txt").u8string()}, {"tool", nullptr}, {"existed", false}}}}});
    for (const json& bad :
         {json{{"files", {{{"path", (d.path / "b.txt").u8string()}, {"existed", "yes"}}}}},
          json{{"files", {{{"path", (d.path / "b.txt").u8string()}, {"existed", false}}}},
               {"untracked", {{{"kind", 7}}}}},
          json{{"files", "nope"}}}) {
        EXPECT_THROW(rec.adopt(bad), SnapshotError) << bad.dump();
    }
    rec.finish();
    const json m = manifestOf(rec.directory());
    ASSERT_EQ(m["files"].size(), 1u) << "the refused records left nothing behind: " << m.dump();
    EXPECT_EQ(fs::u8path(m["files"][0]["path"].get<std::string>()).filename(), "new.txt");
    EXPECT_TRUE(m["untracked"].empty());
}

// The Agent UI undoes a turn with the Python code: it must take what gaiacpp recorded.
TEST(FileSnapshots, ThePythonUndoPutsBackATurnGaiacppRecorded) {
    const std::string python = gaia::SkillToolHost::pythonFromEnv();
    if (python.empty()) GTEST_SKIP() << "GAIA_TOOLHOST_PYTHON names no Python with GAIA installed";
    Dir d("gaia_snapshots_python");
    const fs::path work = d.path / "work";
    write(work / "a.txt", "before");
    TurnRecorder rec("chat-1", "20261214120000-abcdef01", (d.path / "snapshots").u8string());
    {
        RecordingScope scope(rec);
        gaia::beforeChange((work / "a.txt").u8string(), "file_edit");
        write(work / "a.txt", "after");
        gaia::beforeChange((work / "dir" / "b.txt").u8string(), "file_write");
        write(work / "dir" / "b.txt", "made");
    }
    rec.finish();
    write(d.path / "undo.py",
          "import json, sys\n"
          "from pathlib import Path\n"
          "from gaia.agents.base.file_snapshots import list_turns, restore_turn\n"
          "root = Path(sys.argv[1])\n"
          "print(json.dumps(list_turns('chat-1', root=root)))\n"
          "restore_turn('chat-1', '20261214120000-abcdef01', root=root)\n");
    std::string command = "\"" + python + "\" -I \"" + (d.path / "undo.py").u8string() + "\" \"" +
                          (d.path / "snapshots").u8string() + "\"";
#ifdef _WIN32
    command = "\"" + command + "\"";  // cmd /c drops the outer pair of quotes
#endif
    const auto r = gaia::ProcessRunner::run(command, 120000);
    ASSERT_EQ(r.exitCode, 0) << r.stderr_output;
    const json turns = json::parse(r.stdout_output);
    ASSERT_EQ(turns.size(), 1u);
    EXPECT_EQ(turns[0]["files"].size(), 2u) << turns.dump();
    EXPECT_EQ(turns[0]["incomplete"], false);
    EXPECT_EQ(read(work / "a.txt"), "before");
    EXPECT_FALSE(fs::exists(work / "dir")) << "the folder the turn made goes too";
}
