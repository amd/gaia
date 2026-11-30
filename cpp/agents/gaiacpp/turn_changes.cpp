// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "turn_changes.h"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cstdio>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <stdexcept>

#include "gaia/security.h"
#include "gaia/sha256.h"

namespace gaia {

namespace fs = std::filesystem;

namespace {

bool safeId(const std::string& id) {
    if (id.empty() || id.size() > 128 || id == "." || id == "..") return false;
    return std::all_of(id.begin(), id.end(), [](unsigned char c) {
        return std::isalnum(c) != 0 || c == '_' || c == '.' || c == '-';
    });
}

// UTC, to the second, as Python's isoformat writes it: 2026-11-28T21:50:03+00:00.
std::string nowIso() {
    const std::time_t t = std::chrono::system_clock::to_time_t(std::chrono::system_clock::now());
    std::tm utc{};
#ifdef _WIN32
    gmtime_s(&utc, &t);
#else
    gmtime_r(&t, &utc);
#endif
    char text[40];
    std::strftime(text, sizeof text, "%Y-%m-%dT%H:%M:%S+00:00", &utc);
    return text;
}

std::string blobName(std::size_t index, const char* suffix) {
    char text[32];
    std::snprintf(text, sizeof text, "%04zu.%s", index, suffix);
    return text;
}

// One file reached through a link or by another spelling is one entry.
fs::path resolved(const std::string& path) {
    std::error_code ec;
    fs::path given = fs::absolute(fs::u8path(path), ec);
    // A link to a file that isn't there yet: the write lands on the link's target, so that is the entry.
    for (int hops = 0; hops < 16 && fs::is_symlink(given, ec) && !fs::exists(given, ec); ++hops) {
        const fs::path to = fs::read_symlink(given, ec);
        if (ec) break;
        given = to.is_absolute() ? to : given.parent_path() / to;
    }
    const fs::path real = fs::weakly_canonical(given, ec);
    return ec ? given.lexically_normal() : real;
}

std::string keyOf(const fs::path& target) {
    std::string key = target.u8string();
#ifdef _WIN32
    std::transform(key.begin(), key.end(), key.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    std::replace(key.begin(), key.end(), '/', '\\');
#endif
    return key;
}

// Ancestors of `path` that do not exist yet, outermost first: undo removes the ones it made.
json missingParents(const fs::path& path) {
    std::vector<std::string> missing;
    std::error_code ec;
    for (fs::path parent = path.parent_path(); parent != parent.parent_path() && !fs::exists(parent, ec);
         parent = parent.parent_path()) {
        missing.push_back(parent.u8string());
    }
    std::reverse(missing.begin(), missing.end());
    return missing;
}

} // namespace

std::string TurnRecorder::defaultRoot() {
    const std::string home = gaiaHome();
    if (home.empty()) {
        throw std::runtime_error("Can't place the undo record: neither GAIA_HOME nor the home folder is set");
    }
    return (fs::u8path(home) / "snapshots").u8string();
}

TurnRecorder::TurnRecorder(std::string sessionId, std::string turnId, std::string root) {
    if (!safeId(sessionId)) throw std::invalid_argument("Invalid session id '" + sessionId + "'.");
    if (!safeId(turnId)) throw std::invalid_argument("Invalid turn id '" + turnId + "'.");
    dir_ = (fs::u8path(root) / sessionId / turnId).u8string();
    manifest_ = {{"version", 1},
                 {"session_id", sessionId},
                 {"turn_id", turnId},
                 {"message_id", nullptr},
                 {"started_at", nowIso()},
                 {"finished_at", nullptr},
                 {"restored_at", nullptr},
                 {"files", json::array()},
                 {"untracked", json::array()}};
}

void TurnRecorder::save() {
    const fs::path dir = fs::u8path(dir_);
    std::error_code ec;
    fs::create_directories(dir, ec);
    if (ec) throw std::runtime_error("can't create " + dir_ + ": " + ec.message());
    // Written beside, then renamed: a reader never sees half a manifest.
    const fs::path tmp = dir / "manifest.json.tmp";
    {
        std::ofstream out(tmp, std::ios::binary | std::ios::trunc);
        out << manifest_.dump(2);
        out.close();
        if (!out) throw std::runtime_error("can't write " + tmp.u8string());
    }
    fs::rename(tmp, dir / "manifest.json", ec);
    if (ec) throw std::runtime_error("can't write " + (dir / "manifest.json").u8string() + ": " + ec.message());
}

bool TurnRecorder::hasChanges() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return !manifest_["files"].empty() || !manifest_["untracked"].empty();
}

void TurnRecorder::beforeChange(const std::string& path, const std::string& tool) {
    std::lock_guard<std::mutex> lock(mutex_);
    const fs::path target = resolved(path);
    const std::string key = keyOf(target);
    if (closed_ || index_.count(key)) return;

    const std::string unchanged = "Could not save a copy of " + target.u8string() +
                                  " before changing it, so it was left unchanged: ";
    const std::string remedy = ". Check free space and permissions under " +
                               fs::u8path(dir_).parent_path().parent_path().u8string() + ".";
    std::error_code ec;
    if (fs::is_directory(target, ec)) {
        throw std::runtime_error(target.u8string() + " is a folder; only files can be saved for undo.");
    }
    json entry = {{"path", target.u8string()}, {"tool", tool},           {"existed", false},
                  {"before_blob", nullptr},    {"before_sha256", nullptr}, {"before_size", nullptr},
                  {"mode", nullptr},           {"created_dirs", json::array()},
                  {"after_exists", nullptr},   {"after_blob", nullptr},  {"after_sha256", nullptr}};
    const std::size_t position = manifest_["files"].size();
    if (fs::exists(target, ec)) {
        const fs::path blobs = fs::u8path(dir_) / "blobs";
        const std::string blob = blobName(position, "before");
        fs::create_directories(blobs, ec);
        if (ec) throw std::runtime_error(unchanged + ec.message() + remedy);
        fs::copy_file(target, blobs / blob, fs::copy_options::overwrite_existing, ec);
        if (ec) throw std::runtime_error(unchanged + ec.message() + remedy);
        // A copy of a read-only file must still be removable when the record is pruned.
        fs::permissions(blobs / blob, fs::perms::owner_write, fs::perm_options::add, ec);
        if (ec) throw std::runtime_error(unchanged + ec.message() + remedy);
        try {
            entry["before_sha256"] = sha256HexOfFile((blobs / blob).u8string());
        } catch (const std::exception& e) {
            throw std::runtime_error(unchanged + e.what() + remedy);
        }
        entry["existed"] = true;
        entry["before_blob"] = blob;
        entry["before_size"] = fs::file_size(target, ec);
        if (ec) throw std::runtime_error(unchanged + ec.message() + remedy);
        const fs::file_status status = fs::status(target, ec);
        if (ec) throw std::runtime_error(unchanged + ec.message() + remedy);
        entry["mode"] = static_cast<int>(status.permissions() & fs::perms::mask);
    } else {
        entry["created_dirs"] = missingParents(target);
    }
    manifest_["files"].push_back(std::move(entry));
    index_[key] = position;
    try {
        save();
    } catch (const std::exception& e) {
        manifest_["files"].erase(position);
        index_.erase(key);
        throw std::runtime_error("Could not save the undo record for " + target.u8string() +
                                 ", so it was left unchanged: " + e.what() + remedy);
    }
}

void TurnRecorder::noteUntracked(const std::string& kind, const std::string& detail) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (closed_) return;
    constexpr std::size_t kMaxDetail = 500;
    std::size_t cut = std::min(detail.size(), kMaxDetail);
    // Never mid-character: half a character can't be written to the record.
    while (cut > 0 && cut < detail.size() && (static_cast<unsigned char>(detail[cut]) & 0xC0) == 0x80) --cut;
    manifest_["untracked"].push_back(
        {{"kind", kind}, {"detail", detail.substr(0, cut)}, {"paths", json::array()}, {"may_write", true}});
    try {
        save();
    } catch (...) {
        manifest_["untracked"].erase(manifest_["untracked"].size() - 1);
        throw;
    }
}

void TurnRecorder::finish() {
    std::lock_guard<std::mutex> lock(mutex_);
    if (closed_) return;
    closed_ = true;
    if (manifest_["files"].empty() && manifest_["untracked"].empty()) return;
    const fs::path blobs = fs::u8path(dir_) / "blobs";
    std::error_code ec;
    fs::create_directories(blobs, ec);
    if (ec) throw std::runtime_error("can't create " + blobs.u8string() + ": " + ec.message());
    std::size_t position = 0;
    for (auto& entry : manifest_["files"]) {
        const fs::path target = fs::u8path(entry["path"].get<std::string>());
        if (fs::is_regular_file(target, ec)) {
            const std::uintmax_t size = fs::file_size(target, ec);
            if (ec) throw std::runtime_error("can't read the size of " + target.u8string() + ": " + ec.message());
            json blob = nullptr;
            fs::path hashed = target;
            if (size <= kMaxAfterCopyBytes) {
                const std::string name = blobName(position, "after");
                fs::copy_file(target, blobs / name, fs::copy_options::overwrite_existing, ec);
                if (ec) throw std::runtime_error("can't copy " + target.u8string() + ": " + ec.message());
                // A copy of a read-only file must still be removable when the record is pruned.
                fs::permissions(blobs / name, fs::perms::owner_write, fs::perm_options::add, ec);
                if (ec) throw std::runtime_error("can't make the copy of " + target.u8string() + " removable: " + ec.message());
                blob = name;
                hashed = blobs / name;
            }
            entry["after_exists"] = true;
            entry["after_blob"] = blob;
            entry["after_size"] = size;
            entry["after_sha256"] = sha256HexOfFile(hashed.u8string());
        } else {
            entry["after_exists"] = false;
            entry["after_blob"] = nullptr;
            entry["after_size"] = nullptr;
            entry["after_sha256"] = nullptr;
        }
        ++position;
    }
    manifest_["finished_at"] = nowIso();
    save();
}

} // namespace gaia
