// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/file_snapshots.h"

#include <algorithm>
#include <array>
#include <chrono>
#include <cstdio>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <regex>

#include "path_utils.h"
#include "sha256.h"
#include "text_util.h"
#include "gaia/utf8.h"

namespace fs = std::filesystem;
using json = nlohmann::json;

namespace gaia {

namespace {

constexpr int kManifestVersion = 1;
constexpr const char* kManifest = "manifest.json";
// A turn's end state is copied only up to this size; larger files keep a checksum.
constexpr std::uintmax_t kMaxAfterCopyBytes = 8ull * 1024 * 1024;

thread_local TurnRecorder* tActive = nullptr;

std::string checkId(const char* kind, const std::string& value) {
    static const std::regex safe("^[A-Za-z0-9_.-]{1,128}$");
    if (!std::regex_match(value, safe) || value == "." || value == "..") {
        throw SnapshotError(std::string("Invalid ") + kind + " '" + value + "'.");
    }
    return value;
}

std::string nowIso() {
    const std::time_t t = std::time(nullptr);
    std::tm tm{};
#ifdef _WIN32
    gmtime_s(&tm, &t);
#else
    gmtime_r(&t, &tm);
#endif
    char buf[32];
    std::strftime(buf, sizeof buf, "%Y-%m-%dT%H:%M:%S+00:00", &tm);
    return buf;
}

std::string sha256File(const fs::path& path) {
    std::ifstream in(path, std::ios::binary);
    if (!in) throw SnapshotError("Can't read " + path.u8string() + " to check it.");
    Sha256 sha;
    std::array<char, 64 * 1024> buf{};
    while (in) {
        in.read(buf.data(), static_cast<std::streamsize>(buf.size()));
        if (in.gcount() > 0) sha.update(buf.data(), static_cast<size_t>(in.gcount()));
    }
    if (in.bad()) throw SnapshotError("Reading " + path.u8string() + " failed part way.");
    return sha.hex();
}

void writeJsonAtomic(const fs::path& path, const json& data) {
    const fs::path tmp = path.u8string() + ".tmp";
    {
        std::ofstream out(tmp, std::ios::binary | std::ios::trunc);
        out << data.dump(2);
        if (!out) throw std::runtime_error("can't write " + tmp.u8string());
    }
    std::error_code ec;
    fs::rename(tmp, path, ec);
    if (ec) throw std::runtime_error("can't replace " + path.u8string() + ": " + ec.message());
}

// The file a path reaches, links and short names resolved, as Python's realpath does.
fs::path realTarget(const std::string& path) {
    std::error_code ec;
    fs::path p = fs::u8path(path);
    fs::path abs = fs::absolute(p, ec);
    if (ec) abs = p;
    fs::path real = fs::weakly_canonical(abs, ec);
    return (ec ? abs : real).make_preferred();
}

std::string keyOf(const fs::path& target) {
#ifdef _WIN32
    return detail::lowerAscii(target.u8string());
#else
    return target.u8string();
#endif
}

json newEntry(const fs::path& target, const std::string& tool) {
    return json{{"path", target.u8string()},
                {"tool", tool.empty() ? json(nullptr) : json(tool)},
                {"existed", false},
                {"before_blob", nullptr},
                {"before_sha256", nullptr},
                {"before_size", nullptr},
                {"mode", nullptr},
                {"created_dirs", json::array()},
                {"after_exists", nullptr},
                {"after_blob", nullptr},
                {"after_sha256", nullptr}};
}

json missingParents(const fs::path& target) {
    std::vector<std::string> missing;
    std::error_code ec;
    fs::path parent = target.parent_path();
    while (!parent.empty() && parent != parent.parent_path() && !fs::exists(parent, ec)) {
        missing.push_back(parent.u8string());
        parent = parent.parent_path();
    }
    return json(std::vector<std::string>(missing.rbegin(), missing.rend()));
}

std::string blobName(size_t index, const char* suffix) {
    char buf[32];
    std::snprintf(buf, sizeof buf, "%04zu.%s", index, suffix);
    return buf;
}

}  // namespace

TurnRecorder::TurnRecorder(const std::string& sessionId, const std::string& turnId, const std::string& root) {
    checkId("session id", sessionId);
    checkId("turn id", turnId);
    dir_ = (fs::u8path(root) / fs::u8path(sessionId) / fs::u8path(turnId)).u8string();
    manifest_ = {{"version", kManifestVersion},
                 {"session_id", sessionId},
                 {"turn_id", turnId},
                 {"message_id", nullptr},
                 {"started_at", nowIso()},
                 {"finished_at", nullptr},
                 {"restored_at", nullptr},
                 {"files", json::array()},
                 {"untracked", json::array()}};
}

std::string TurnRecorder::defaultRoot() {
    const std::string home = paths::gaiaHome();
    if (home.empty()) {
        throw SnapshotError("Can't find GAIA's home folder to keep undo copies in: set GAIA_HOME or HOME.");
    }
    return (fs::u8path(home) / "snapshots").u8string();
}

bool TurnRecorder::hasChangesLocked() const {
    if (!manifest_["files"].empty()) return true;
    for (const auto& u : manifest_["untracked"]) {
        if (u.value("may_write", true)) return true;
    }
    return false;
}

bool TurnRecorder::hasChanges() const {
    std::lock_guard<std::mutex> lock(mu_);
    return hasChangesLocked();
}

void TurnRecorder::saveLocked() {
    const fs::path dir = fs::u8path(dir_);
    try {
        fs::create_directories(dir);
        writeJsonAtomic(dir / kManifest, manifest_);
    } catch (const std::exception& e) {
        throw SnapshotError("Could not save the undo record in " + dir.u8string() + ": " + e.what() +
                            ". Check free space and permissions there.");
    }
}

void TurnRecorder::capture(const std::string& path, const std::string& tool) {
    std::lock_guard<std::mutex> lock(mu_);
    const fs::path target = realTarget(path);
    const std::string key = keyOf(target);
    if (closed_) {
        noteLateLocked("late_write", target.u8string());
        return;
    }
    for (const auto& k : keys_) {
        if (k == key) return;
    }
    json entry = newEntry(target, tool);
    const fs::path blobs = fs::u8path(dir_) / "blobs";
    std::error_code ec;
    try {
        if (fs::is_directory(target, ec)) {
            throw SnapshotError(target.u8string() + " is a folder; only files can be saved for undo.");
        }
        if (fs::exists(target, ec)) {
            const std::string blob = blobName(manifest_["files"].size(), "before");
            fs::create_directories(blobs);
            fs::copy_file(target, blobs / blob, fs::copy_options::overwrite_existing);
            entry["existed"] = true;
            entry["before_blob"] = blob;
            entry["before_sha256"] = sha256File(blobs / blob);
            entry["before_size"] = fs::file_size(target);
            entry["mode"] = static_cast<int>(fs::status(target).permissions() & fs::perms::mask);
        } else {
            entry["created_dirs"] = missingParents(target);
        }
    } catch (const SnapshotError&) {
        throw;
    } catch (const std::exception& e) {
        throw SnapshotError("Could not save a copy of " + target.u8string() + " before changing it, so it was left "
                            "unchanged: " + e.what() + ". Check free space and permissions under " +
                            fs::u8path(dir_).parent_path().parent_path().u8string() + ".");
    }
    manifest_["files"].push_back(std::move(entry));
    keys_.push_back(key);
    try {
        saveLocked();
    } catch (...) {
        manifest_["files"].erase(manifest_["files"].end() - 1);
        keys_.pop_back();
        throw;
    }
}

void TurnRecorder::noteUntracked(const std::string& kind, const std::string& detail,
                                 const std::vector<std::string>& paths, bool mayWrite) {
    std::lock_guard<std::mutex> lock(mu_);
    if (closed_) {
        if (mayWrite) noteLateLocked(kind, detail);
        return;
    }
    manifest_["untracked"].push_back({{"kind", kind},
                                      {"detail", utf8Clip(detail, 500)},
                                      {"paths", paths},
                                      {"may_write", mayWrite}});
    if (!mayWrite) return;
    try {
        saveLocked();
    } catch (...) {
        manifest_["untracked"].erase(manifest_["untracked"].end() - 1);
        throw;
    }
}

// A tool abandoned at its time limit wrote after the turn ended. Edits the saved manifest,
// never the copy in memory, so an undo that already happened is not forgotten.
void TurnRecorder::noteLateLocked(const std::string& kind, const std::string& detail) {
    const fs::path path = fs::u8path(dir_) / kManifest;
    std::error_code ec;
    if (!fs::is_regular_file(path, ec)) return;
    std::ifstream in(path, std::ios::binary);
    json saved = json::parse(in, nullptr, false);
    in.close();
    if (!saved.is_object() || !saved.contains("untracked") || !saved["untracked"].is_array()) {
        throw SnapshotError("Can't read " + path.u8string() + " to note a change made after the turn ended.");
    }
    saved["untracked"].push_back({{"kind", kind},
                                  {"detail", "after the turn ended: " + utf8Clip(detail, 480)},
                                  {"paths", json::array()},
                                  {"may_write", true}});
    try {
        writeJsonAtomic(path, saved);
    } catch (const std::exception& e) {
        throw SnapshotError(std::string("Can't note a change made after the turn ended: ") + e.what());
    }
}

void TurnRecorder::finish() {
    std::lock_guard<std::mutex> lock(mu_);
    if (finished_) return;
    closed_ = true;
    std::error_code gone;
    fs::remove_all(fs::u8path(dir_) / "staging", gone);  // every staged copy was adopted or dropped
    if (!hasChangesLocked()) {
        fs::remove(fs::u8path(dir_), gone);  // only when empty: a staging folder may have made it
        finished_ = true;
        return;
    }
    const fs::path blobs = fs::u8path(dir_) / "blobs";
    try {
        fs::create_directories(blobs);
        auto& files = manifest_["files"];
        for (size_t i = 0; i < files.size(); ++i) {
            json& entry = files[i];
            const fs::path target = fs::u8path(entry["path"].get<std::string>());
            std::error_code ec;
            if (fs::is_regular_file(target, ec)) {
                const auto size = fs::file_size(target);
                json blob = nullptr;
                if (size <= kMaxAfterCopyBytes) {
                    blob = blobName(i, "after");
                    fs::copy_file(target, blobs / blob.get<std::string>(), fs::copy_options::overwrite_existing);
                }
                entry["after_exists"] = true;
                entry["after_blob"] = blob;
                entry["after_size"] = size;
                entry["after_sha256"] = sha256File(blob.is_null() ? target : blobs / blob.get<std::string>());
            } else {
                entry["after_exists"] = false;
                entry["after_blob"] = nullptr;
                entry["after_size"] = nullptr;
                entry["after_sha256"] = nullptr;
            }
        }
    } catch (const SnapshotError&) {
        throw;
    } catch (const std::exception& e) {
        throw SnapshotError("Could not save the end state of turn " + manifest_["turn_id"].get<std::string>() + ": " +
                            e.what() + ". Undo for this turn may refuse; check free space under " +
                            fs::u8path(dir_).parent_path().parent_path().u8string() + ".");
    }
    manifest_["finished_at"] = nowIso();
    saveLocked();
    finished_ = true;
}

std::string TurnRecorder::stagingDirectory() const { return (fs::u8path(dir_) / "staging").u8string(); }

namespace {

std::string textField(const json& o, const char* name, const std::string& fallback = std::string()) {
    const auto it = o.find(name);
    if (it == o.end() || it->is_null()) return fallback;
    if (!it->is_string()) throw SnapshotError(std::string("An undo record from a skill's tools has a bad \"") + name + "\".");
    return it->get<std::string>();
}

bool flagField(const json& o, const char* name, bool fallback) {
    const auto it = o.find(name);
    if (it == o.end() || it->is_null()) return fallback;
    if (!it->is_boolean()) throw SnapshotError(std::string("An undo record from a skill's tools has a bad \"") + name + "\".");
    return it->get<bool>();
}

json stringList(const json& o, const char* name) {
    const auto it = o.find(name);
    if (it == o.end() || it->is_null()) return json::array();
    if (!it->is_array()) throw SnapshotError(std::string("An undo record from a skill's tools has a bad \"") + name + "\".");
    for (const auto& v : *it) {
        if (!v.is_string()) throw SnapshotError(std::string("An undo record from a skill's tools has a bad \"") + name + "\".");
    }
    return *it;
}

}  // namespace

void TurnRecorder::adopt(const json& record) {
    std::lock_guard<std::mutex> lock(mu_);
    if (!record.is_object()) throw SnapshotError("An undo record from a skill's tools is not an object.");
    const json files = record.value("files", json::array());
    const json untracked = record.value("untracked", json::array());
    if (!files.is_array() || !untracked.is_array()) throw SnapshotError("An undo record from a skill's tools is malformed.");
    const fs::path staging = fs::u8path(dir_) / "staging";
    const fs::path blobs = fs::u8path(dir_) / "blobs";
    const size_t filesBefore = manifest_["files"].size();
    const size_t keysBefore = keys_.size();
    const size_t untrackedBefore = manifest_["untracked"].size();
    bool changed = false;
    try {
        for (const auto& file : files) {
            if (!file.is_object()) throw SnapshotError("An undo record from a skill's tools names no file.");
            const std::string path = textField(file, "path");
            if (path.empty()) throw SnapshotError("An undo record from a skill's tools names no file.");
            const fs::path target = realTarget(path);
            const std::string key = keyOf(target);
            fs::path staged;
            if (const std::string s = textField(file, "staged"); !s.empty()) {
                staged = fs::u8path(s);
                std::error_code ec;
                // Only a plain file directly inside this turn's staging folder is taken.
                if (staged.parent_path() != staging || fs::is_symlink(fs::symlink_status(staged, ec)) ||
                    !fs::is_regular_file(fs::symlink_status(staged, ec))) {
                    throw SnapshotError("A skill's undo copy " + staged.u8string() + " is not a file in " +
                                        staging.u8string() + ".");
                }
            }
            std::error_code ec;
            if (closed_ || std::find(keys_.begin(), keys_.end(), key) != keys_.end()) {
                if (!staged.empty()) fs::remove(staged, ec);
                if (closed_) noteLateLocked("late_write", target.u8string());
                continue;
            }
            json entry = newEntry(target, textField(file, "tool"));
            if (flagField(file, "existed", false)) {
                if (staged.empty()) throw SnapshotError("A skill's undo record for " + target.u8string() + " has no copy.");
                const std::string blob = blobName(manifest_["files"].size(), "before");
                fs::create_directories(blobs, ec);
                fs::rename(staged, blobs / blob, ec);
                if (ec) throw SnapshotError("Could not keep the undo copy of " + target.u8string() + ": " + ec.message());
                entry["existed"] = true;
                entry["before_blob"] = blob;
                entry["before_sha256"] = sha256File(blobs / blob);
                entry["before_size"] = fs::file_size(blobs / blob);
                const auto mode = file.find("mode");
                entry["mode"] = mode != file.end() && mode->is_number_unsigned() ? *mode : json(nullptr);
            } else {
                entry["created_dirs"] = stringList(file, "created_dirs");
            }
            manifest_["files"].push_back(std::move(entry));
            keys_.push_back(key);
            changed = true;
        }
        for (const auto& u : untracked) {
            if (!u.is_object()) throw SnapshotError("An undo record from a skill's tools is malformed.");
            const bool mayWrite = flagField(u, "may_write", true);
            const std::string kind = textField(u, "kind", "skill_tool");
            const std::string detail = textField(u, "detail");
            if (closed_) {
                if (mayWrite) noteLateLocked(kind, detail);
                continue;
            }
            manifest_["untracked"].push_back({{"kind", kind},
                                              {"detail", utf8Clip(detail, 500)},
                                              {"paths", stringList(u, "paths")},
                                              {"may_write", mayWrite}});
            changed = changed || mayWrite;
        }
        if (changed) saveLocked();
    } catch (...) {
        // Nothing half-adopted stays: the caller marks the turn incomplete instead.
        auto& f = manifest_["files"];
        f.erase(f.begin() + static_cast<std::ptrdiff_t>(filesBefore), f.end());
        keys_.resize(keysBefore);
        auto& u = manifest_["untracked"];
        u.erase(u.begin() + static_cast<std::ptrdiff_t>(untrackedBefore), u.end());
        throw;
    }
}

RecordingScope::RecordingScope(TurnRecorder& recorder) : previous_(tActive) { tActive = &recorder; }

RecordingScope::~RecordingScope() { tActive = previous_; }

void beforeChange(const std::string& path, const std::string& tool) {
    if (tActive) tActive->capture(path, tool);
}

void noteUntracked(const std::string& kind, const std::string& detail, const std::vector<std::string>& paths,
                   bool mayWrite) {
    if (tActive) tActive->noteUntracked(kind, detail, paths, mayWrite);
}

bool recordingTurn() { return tActive != nullptr; }

TurnRecorder* activeRecorder() { return tActive; }

std::string undoStagingDirectory() { return tActive ? tActive->stagingDirectory() : std::string(); }

void adoptUndoRecord(const json& record) {
    if (tActive) tActive->adopt(record);
}

}  // namespace gaia
