// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <filesystem>
#include <fstream>
#include <iterator>
#include <random>
#include <string>
#include <vector>

#include "../agents/gaiacpp/turn_changes.h"
#include "gaia/sha256.h"
#include "support/unique_temp.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

struct TempDir {
    fs::path path;
    TempDir() {
        std::mt19937_64 rng(std::random_device{}());
        path = fs::temp_directory_path() / testsupport::perProcess("gaia-turn-changes-" + std::to_string(rng()));
        fs::create_directories(path / "work");
        // The record names files by their real path; on macOS the temp folder is behind a link.
        path = fs::canonical(path);
    }
    ~TempDir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
    fs::path work(const std::string& name) const { return path / "work" / name; }
    std::string root() const { return (path / "snapshots").u8string(); }
};

std::string slurp(const fs::path& path) {
    std::ifstream in(path, std::ios::binary);
    return std::string(std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>());
}

void put(const fs::path& path, const std::string& text) {
    fs::create_directories(path.parent_path());
    std::ofstream(path, std::ios::binary | std::ios::trunc) << text;
}

json manifestOf(const TurnRecorder& turn) {
    return json::parse(slurp(fs::u8path(turn.directory()) / "manifest.json"));
}

}  // namespace

TEST(Sha256, MatchesThePublishedTestVectors) {
    EXPECT_EQ(sha256HexOf(""), "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
    EXPECT_EQ(sha256HexOf("abc"), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
    EXPECT_EQ(sha256HexOf("abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq"),
              "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1");
    EXPECT_EQ(sha256HexOf(std::string(1000000, 'a')), "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0");
}

TEST(Sha256, IsTheSameHoweverTheBytesArrive) {
    const std::string data(200003, 'x');
    Sha256 pieces;
    for (std::size_t at = 0; at < data.size(); at += 977) {
        pieces.update(data.data() + at, std::min<std::size_t>(977, data.size() - at));
    }
    EXPECT_EQ(pieces.hex(), sha256HexOf(data));

    TempDir tmp;
    put(tmp.work("f.bin"), data);
    EXPECT_EQ(sha256HexOfFile(tmp.work("f.bin").u8string()), sha256HexOf(data));
    EXPECT_THROW(sha256HexOfFile(tmp.work("missing.bin").u8string()), std::runtime_error);
}

TEST(TurnRecorder, AnEditedFileIsKeptAsItWasAndAsTheTurnLeftIt) {
    TempDir tmp;
    put(tmp.work("notes.txt"), "before\n");
    TurnRecorder turn("chat-1", "20261128215003-0a1b2c3d", tmp.root());

    turn.beforeChange(tmp.work("notes.txt").u8string(), "edit_file");
    put(tmp.work("notes.txt"), "after the edit\n");
    turn.beforeChange(tmp.work("notes.txt").u8string(), "edit_file");  // a second edit in the same turn
    put(tmp.work("notes.txt"), "after both edits\n");
    turn.finish();

    const json m = manifestOf(turn);
    EXPECT_EQ(m["version"], 1);
    EXPECT_EQ(m["session_id"], "chat-1");
    EXPECT_EQ(m["turn_id"], "20261128215003-0a1b2c3d");
    EXPECT_TRUE(m["message_id"].is_null());
    EXPECT_TRUE(m["restored_at"].is_null());
    EXPECT_EQ(m["started_at"].get<std::string>().size(), 25u) << m["started_at"];
    EXPECT_EQ(m["finished_at"].get<std::string>().substr(19), "+00:00");
    ASSERT_EQ(m["files"].size(), 1u) << "one entry per file, whatever the number of edits";
    const json& f = m["files"][0];
    EXPECT_EQ(f["path"], tmp.work("notes.txt").u8string());
    EXPECT_EQ(f["tool"], "edit_file");
    EXPECT_EQ(f["existed"], true);
    EXPECT_EQ(f["before_blob"], "0000.before");
    EXPECT_EQ(f["before_size"], 7);
    EXPECT_EQ(f["before_sha256"], sha256HexOf("before\n"));
    EXPECT_EQ(f["after_exists"], true);
    EXPECT_EQ(f["after_blob"], "0000.after");
    EXPECT_EQ(f["after_sha256"], sha256HexOf("after both edits\n"));
    EXPECT_TRUE(f["mode"].is_number_integer());
    const fs::path blobs = fs::u8path(turn.directory()) / "blobs";
    EXPECT_EQ(slurp(blobs / "0000.before"), "before\n") << "the copy is of the file before the first edit";
    EXPECT_EQ(slurp(blobs / "0000.after"), "after both edits\n");
    EXPECT_FALSE(fs::exists(fs::u8path(turn.directory()) / "manifest.json.tmp"));
}

TEST(TurnRecorder, BothCopiesOfAReadOnlyFileCanBeRemovedWhenTheRecordIsPruned) {
    TempDir tmp;
    put(tmp.work("locked.txt"), "before\n");
    TurnRecorder turn("chat-ro", "20261130120000-0a1b2c3d", tmp.root());
    turn.beforeChange(tmp.work("locked.txt").u8string(), "edit_file");
    put(tmp.work("locked.txt"), "after\n");
    // The turn leaves the file read-only; on Windows a read-only copy can't be deleted.
    fs::permissions(tmp.work("locked.txt"), fs::perms::owner_write | fs::perms::group_write | fs::perms::others_write,
                    fs::perm_options::remove);
    turn.finish();
    const json m = manifestOf(turn);
    const fs::path blobs = fs::u8path(turn.directory()) / "blobs";
    for (const char* name : {"0000.before", "0000.after"}) {
        ASSERT_TRUE(fs::exists(blobs / name)) << name << " in " << m.dump();
        EXPECT_NE(fs::status(blobs / name).permissions() & fs::perms::owner_write, fs::perms::none) << name;
    }
    fs::permissions(tmp.work("locked.txt"), fs::perms::owner_write, fs::perm_options::add);
}

TEST(TurnRecorder, ACreatedFileNamesTheFoldersItMadeAndADeletedOneIsMarkedGone) {
    TempDir tmp;
    put(tmp.work("old.txt"), "to be deleted");
    TurnRecorder turn("chat-1", "t1", tmp.root());

    const fs::path fresh = tmp.work("a/b/new.txt");
    turn.beforeChange(fresh.u8string(), "write_file");
    put(fresh, "new");
    turn.beforeChange(tmp.work("old.txt").u8string(), "write_file");
    fs::remove(tmp.work("old.txt"));
    turn.finish();

    const json m = manifestOf(turn);
    ASSERT_EQ(m["files"].size(), 2u);
    const json& created = m["files"][0];
    EXPECT_EQ(created["existed"], false);
    EXPECT_TRUE(created["before_blob"].is_null());
    EXPECT_EQ(created["created_dirs"], json::array({tmp.work("a").u8string(), (tmp.work("a") / "b").u8string()}))
        << "outermost first";
    EXPECT_EQ(created["after_exists"], true);
    const json& deleted = m["files"][1];
    EXPECT_EQ(deleted["existed"], true);
    EXPECT_EQ(deleted["before_blob"], "0001.before");
    EXPECT_EQ(deleted["after_exists"], false);
    EXPECT_TRUE(deleted["after_blob"].is_null());
    EXPECT_TRUE(deleted["after_sha256"].is_null());
}

TEST(TurnRecorder, WorkItCannotListMakesTheTurnIncompleteAndIsSavedAtOnce) {
    TempDir tmp;
    TurnRecorder turn("chat-1", "t2", tmp.root());
    turn.noteUntracked("shell", std::string(900, 'x'));

    json m = manifestOf(turn);  // already on disk: a turn that is killed still says what ran
    ASSERT_EQ(m["untracked"].size(), 1u);
    EXPECT_EQ(m["untracked"][0]["kind"], "shell");
    EXPECT_EQ(m["untracked"][0]["detail"].get<std::string>().size(), 500u);
    EXPECT_EQ(m["untracked"][0]["may_write"], true);
    EXPECT_EQ(m["untracked"][0]["paths"], json::array());
    EXPECT_TRUE(m["finished_at"].is_null());

    turn.finish();
    EXPECT_FALSE(manifestOf(turn)["finished_at"].is_null());
    EXPECT_TRUE(turn.hasChanges());
}

TEST(TurnRecorder, ATurnThatChangedNothingLeavesNoRecord) {
    TempDir tmp;
    TurnRecorder turn("chat-1", "t3", tmp.root());
    EXPECT_FALSE(turn.hasChanges());
    turn.finish();
    EXPECT_FALSE(fs::exists(fs::u8path(turn.directory())));
}

TEST(TurnRecorder, NothingIsRecordedAfterTheTurnHasEnded) {
    TempDir tmp;
    put(tmp.work("late.txt"), "x");
    TurnRecorder turn("chat-1", "t4", tmp.root());
    turn.noteUntracked("shell", "ls");
    turn.finish();
    turn.beforeChange(tmp.work("late.txt").u8string(), "edit_file");
    turn.noteUntracked("shell", "rm late.txt");
    const json m = manifestOf(turn);
    EXPECT_TRUE(m["files"].empty());
    EXPECT_EQ(m["untracked"].size(), 1u);
}

TEST(TurnRecorder, AFileThatCantBeCopiedIsAnErrorSoTheCallerLeavesItAlone) {
    TempDir tmp;
    TurnRecorder turn("chat-1", "t5", tmp.root());
    fs::create_directories(tmp.work("a-folder"));
    EXPECT_THROW(turn.beforeChange(tmp.work("a-folder").u8string(), "write_file"), std::runtime_error);

    // The snapshots root is a file: nothing can be saved under it.
    put(tmp.path / "blocked", "not a folder");
    put(tmp.work("f.txt"), "x");
    TurnRecorder blocked("chat-1", "t6", (tmp.path / "blocked").u8string());
    try {
        blocked.beforeChange(tmp.work("f.txt").u8string(), "edit_file");
        FAIL() << "expected an error";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("left unchanged"), std::string::npos) << e.what();
    }
    EXPECT_FALSE(blocked.hasChanges());
}

TEST(TurnRecorder, IdsThatCouldEscapeTheSnapshotsFolderAreRefused) {
    TempDir tmp;
    for (const char* bad : {"", "..", ".", "a/b", "a\\b", "x y", "\xc3\xa9"}) {
        EXPECT_THROW(TurnRecorder(bad, "t", tmp.root()), std::invalid_argument) << bad;
        EXPECT_THROW(TurnRecorder("s", bad, tmp.root()), std::invalid_argument) << bad;
    }
    EXPECT_THROW(TurnRecorder(std::string(129, 'a'), "t", tmp.root()), std::invalid_argument);
    EXPECT_NO_THROW(TurnRecorder("7968b061-8b14-4a21-a56a-8470a5ee2f8e", "20261128215003-0a1b2c3d", tmp.root()));
}

// A long command is cut for the record; half a character there made every later save fail.
TEST(TurnRecorder, ALongNoteIsCutBetweenCharactersAndTheTurnStillSaves) {
    TempDir tmp;
    TurnRecorder turn("chat-1", "t-utf8", tmp.root());
    // 499 bytes, then a three-byte character straddling byte 500.
    turn.noteUntracked("shell", std::string(499, 'x') + "\xE2\x82\xAC and more");
    put(tmp.work("a.txt"), "one\n");
    EXPECT_NO_THROW(turn.beforeChange(tmp.work("a.txt").u8string(), "write_file"));
    EXPECT_NO_THROW(turn.finish());
    const json m = manifestOf(turn);
    EXPECT_EQ(m["untracked"][0]["detail"], std::string(499, 'x'));
    EXPECT_EQ(m["files"].size(), 1u);
    EXPECT_FALSE(m["finished_at"].is_null());
}

#ifndef _WIN32
// The write lands on the file a dangling link points at, so undo must remove that file.
TEST(TurnRecorder, ALinkToAFileNotYetThereIsRecordedAsItsTarget) {
    TempDir tmp;
    fs::create_symlink(tmp.work("real.txt"), tmp.work("link.txt"));
    TurnRecorder turn("chat-1", "t-link", tmp.root());
    turn.beforeChange(tmp.work("link.txt").u8string(), "write_file");
    put(tmp.work("real.txt"), "made through the link\n");
    turn.finish();
    const json m = manifestOf(turn);
    EXPECT_EQ(m["files"][0]["path"], tmp.work("real.txt").u8string());
    EXPECT_EQ(m["files"][0]["existed"], false);
    EXPECT_EQ(m["files"][0]["after_exists"], true);
}
#endif

// The app's Python reader is tested against a record committed as a fixture. If the recorder's
// fields change, record the fixture again (tests/fixtures/gaiacpp_turn_record/README.md).
TEST(TurnRecorder, WritesTheFieldsOfTheCommittedFixture) {
    const fs::path fixture = fs::path(__FILE__).parent_path() / ".." / ".." / "tests" / "fixtures" /
                             "gaiacpp_turn_record" / "manifest.json";
    ASSERT_TRUE(fs::exists(fixture)) << fixture;
    const json committed = json::parse(slurp(fixture));

    TempDir tmp;
    put(tmp.work("edited.txt"), "first draft\n");
    TurnRecorder turn("chat-fixture", "20261128215003-0a1b2c3d", tmp.root());
    turn.beforeChange(tmp.work("edited.txt").u8string(), "edit_file");
    put(tmp.work("edited.txt"), "second draft\n");
    turn.noteUntracked("shell", "python build.py --out dist");
    turn.finish();
    const json written = manifestOf(turn);

    const auto keys = [](const json& object) {
        std::vector<std::string> names;
        for (const auto& item : object.items()) names.push_back(item.key());
        return names;
    };
    EXPECT_EQ(keys(written), keys(committed));
    EXPECT_EQ(keys(written["files"][0]), keys(committed["files"][0]));
    EXPECT_EQ(keys(written["untracked"][0]), keys(committed["untracked"][0]));
    EXPECT_EQ(written["version"], committed["version"]);
    EXPECT_EQ(written["files"][0]["before_sha256"], committed["files"][0]["before_sha256"]);
    EXPECT_EQ(written["files"][0]["after_sha256"], committed["files"][0]["after_sha256"]);
}

