// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/file_changes.h"

#include <algorithm>
#include <cctype>
#include <cerrno>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iterator>

#include <httplib.h>

#include "gaia/security.h"
#include "gaia/types.h"
#include "gaia/utf8.h"
#include "path_utils.h"
#include "replace_file.h"
#include "sha256.h"

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
// After windows.h, which it needs.
#include <bcrypt.h>
#elif defined(__APPLE__)
#include <CommonCrypto/CommonDigest.h>
#endif

namespace gaia {

namespace fs = std::filesystem;

namespace {

constexpr int kManifestVersion = 1;
constexpr std::size_t kMaxDetailBytes = 500;

std::string cleanUtf8(const std::string& text) {
    std::string out;
    for (std::size_t i = 0; i < text.size();) {
        const std::size_t length = utf8SequenceLength(text, i);
        out += length ? text.substr(i, length) : "\xEF\xBF\xBD";
        i += length ? length : 1;
    }
    return out;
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

#ifdef _WIN32
// Where an existing file or folder really is, links, junctions and short names resolved. "" on failure.
std::wstring finalPath(const fs::path& path) {
    const HANDLE handle = CreateFileW(path.c_str(), 0, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr,
                                      OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS, nullptr);
    if (handle == INVALID_HANDLE_VALUE) return L"";
    std::wstring found(1024, L'\0');
    DWORD length = GetFinalPathNameByHandleW(handle, found.data(), static_cast<DWORD>(found.size()), FILE_NAME_NORMALIZED);
    if (length > found.size()) {
        found.resize(length);
        length = GetFinalPathNameByHandleW(handle, found.data(), length, FILE_NAME_NORMALIZED);
    }
    CloseHandle(handle);
    if (length == 0 || length >= found.size()) return L"";
    found.resize(length);
    return found;
}

// Without the \\?\ prefix, unless the path can't be opened that way (one too long for this PC's settings).
fs::path plainPath(const std::wstring& found) {
    const std::wstring unc = L"\\\\?\\UNC\\", local = L"\\\\?\\";
    std::wstring plain = found;
    if (found.compare(0, unc.size(), unc) == 0) plain = L"\\\\" + found.substr(unc.size());
    else if (found.compare(0, local.size(), local) == 0) plain = found.substr(local.size());
    return GetFileAttributesW(plain.c_str()) == INVALID_FILE_ATTRIBUTES ? fs::path(found) : fs::path(plain);
}
#endif

// One file reached through a link or by another spelling is one entry.
fs::path realPath(const fs::path& path) {
    std::error_code ec;
    fs::path given = fs::absolute(path, ec).lexically_normal();
    // A link to a file that isn't there yet: the write lands on the link's target.
    for (int hops = 0; hops < 16 && fs::is_symlink(given, ec) && !fs::exists(given, ec); ++hops) {
        const fs::path to = fs::read_symlink(given, ec);
        if (ec) break;
        given = (to.is_absolute() ? to : given.parent_path() / to).lexically_normal();
    }
#ifdef _WIN32
    fs::path tail;
    for (fs::path at = given;; at = at.parent_path()) {
        const std::wstring found = finalPath(at);
        if (!found.empty()) return tail.empty() ? plainPath(found) : plainPath(found) / tail;
        if (at == at.parent_path()) return given;
        tail = tail.empty() ? at.filename() : at.filename() / tail;
    }
#else
    const fs::path real = fs::weakly_canonical(given, ec);
    return ec ? given : real;
#endif
}

std::string keyOf(const fs::path& path) {
#ifdef _WIN32
    std::wstring text = path.wstring();
    std::replace(text.begin(), text.end(), L'/', L'\\');
    std::wstring lower(text.size(), L'\0');
    if (!text.empty() && LCMapStringEx(LOCALE_NAME_INVARIANT, LCMAP_LOWERCASE, text.c_str(), static_cast<int>(text.size()),
                                       lower.data(), static_cast<int>(lower.size()), nullptr, nullptr, 0) > 0) {
        text = lower;
    }
    return fs::path(text).u8string();
#else
    return path.u8string();
#endif
}

// The system's SHA-256, which uses the processor's own instructions: several times faster on a big file.
class Digest {
public:
#ifdef _WIN32
    Digest() {
        if (BCryptOpenAlgorithmProvider(&provider_, BCRYPT_SHA256_ALGORITHM, nullptr, 0) < 0 ||
            BCryptCreateHash(provider_, &hash_, nullptr, 0, nullptr, 0, 0) < 0) {
            close();
            throw FileChangeError("Windows can't start a SHA-256 checksum");
        }
    }
    ~Digest() { close(); }
    void update(const char* data, std::size_t size) {
        if (BCryptHashData(hash_, reinterpret_cast<PUCHAR>(const_cast<char*>(data)), static_cast<ULONG>(size), 0) < 0) {
            throw FileChangeError("Windows can't compute a SHA-256 checksum");
        }
    }
    std::string hex() {
        unsigned char bytes[32];
        if (BCryptFinishHash(hash_, bytes, sizeof bytes, 0) < 0) {
            throw FileChangeError("Windows can't compute a SHA-256 checksum");
        }
        return text(bytes);
    }

private:
    void close() {
        if (hash_) BCryptDestroyHash(hash_);
        if (provider_) BCryptCloseAlgorithmProvider(provider_, 0);
    }
    BCRYPT_ALG_HANDLE provider_ = nullptr;
    BCRYPT_HASH_HANDLE hash_ = nullptr;
#elif defined(__APPLE__)
    Digest() { CC_SHA256_Init(&hash_); }
    void update(const char* data, std::size_t size) { CC_SHA256_Update(&hash_, data, static_cast<CC_LONG>(size)); }
    std::string hex() {
        unsigned char bytes[32];
        CC_SHA256_Final(bytes, &hash_);
        return text(bytes);
    }

private:
    CC_SHA256_CTX hash_{};
#else
    void update(const char* data, std::size_t size) { hash_.update(data, size); }
    std::string hex() { return hash_.hex(); }

private:
    Sha256 hash_;
#endif

public:
    Digest(const Digest&) = delete;
    Digest& operator=(const Digest&) = delete;
#if !defined(_WIN32) && !defined(__APPLE__)
    Digest() = default;
#else

private:
    static std::string text(const unsigned char (&bytes)[32]) {
        std::string out;
        for (const unsigned char b : bytes) {
            out += "0123456789abcdef"[b >> 4];
            out += "0123456789abcdef"[b & 15];
        }
        return out;
    }
#endif
};

std::string systemError() { return errno ? std::strerror(errno) : "the read or write failed"; }

// Copy `from` to `to`, returning the bytes' SHA-256. Its own loop, so a copy never inherits a
// read-only flag that would stop the record from being deleted later.
std::string copyHashed(const fs::path& from, const fs::path* to, std::uintmax_t* size,
                       const TurnRecorder::PublishedBytes* expected = nullptr) {
    errno = 0;
    std::ifstream in(from, std::ios::binary);
    if (!in) throw FileChangeError(from.u8string() + ": " + systemError());
    std::ofstream out;
    if (to) {
        out.open(*to, std::ios::binary | std::ios::trunc);
        if (!out) throw FileChangeError(to->u8string() + ": " + systemError());
    }
    Digest sha;
    std::optional<Digest> payload;
    if (expected && !expected->header.empty()) payload.emplace();
    bool changed = false;
    std::uintmax_t total = 0;
    std::vector<char> block(1024 * 1024);
    while (in) {
        in.read(block.data(), static_cast<std::streamsize>(block.size()));
        const std::streamsize got = in.gcount();
        if (got <= 0) break;
        const auto count = static_cast<std::size_t>(got);
        if (expected && total + count > expected->size) {
            changed = true;
            break;
        }
        // The manifest always uses the full file's hash. When a writer
        // finalized a header last, verify both parts during this same read.
        if (payload) {
            const auto& header = expected->header;
            const auto offset = static_cast<std::size_t>(std::min<std::uintmax_t>(total, header.size()));
            const auto prefix = std::min(count, header.size() - offset);
            if (header.compare(offset, prefix, block.data(), prefix) != 0) {
                changed = true;
                break;
            }
            payload->update(block.data() + prefix, count - prefix);
        }
        sha.update(block.data(), count);
        if (to) out.write(block.data(), got);
        if (to && !out) break;
        total += static_cast<std::uintmax_t>(got);
    }
    const bool readFailed = in.bad();
    if (to) out.close();
    if (readFailed || (to && !out)) {
        const std::string why = systemError();
        std::error_code ec;
        if (to) fs::remove(*to, ec);
        throw FileChangeError((readFailed ? from : *to).u8string() + ": " + why);
    }
    const auto hash = sha.hex();
    if (expected && (changed || total != expected->size ||
                     (payload ? payload->hex() : hash) != expected->payloadSha256)) {
        std::error_code ec;
        if (to) fs::remove(*to, ec);
        throw FileChangeError(from.u8string() + " changed before its undo copy could be saved.");
    }
    if (size) *size = total;
    return hash;
}

// Empty denotes a deletion. Links, directories and unreadable files cannot be
// identified as a version of the regular file the user reviewed.
std::optional<std::string> diskVersion(const json& entry) {
    const auto path = fs::u8path(entry.at("path").get<std::string>());
    std::error_code ec;
    const auto status = fs::symlink_status(path, ec);
    if (status.type() == fs::file_type::not_found) return std::string();
    if (ec || !fs::is_regular_file(status)) return std::nullopt;
    return copyHashed(path, nullptr, nullptr);
}

bool matchesWrittenBytes(const json& entry) {
    const auto path = fs::u8path(entry.at("path").get<std::string>());
    std::error_code ec;
    if (entry["after_exists"] == false)
        return fs::symlink_status(path, ec).type() == fs::file_type::not_found;
    return fs::is_regular_file(path, ec) && fs::file_size(path, ec) == entry.at("after_size").get<std::uintmax_t>() &&
           !ec && copyHashed(path, nullptr, nullptr) == entry.at("after_sha256").get<std::string>();
}

void checkWrittenBytes(const json& entry) {
    if (entry["after_exists"].is_boolean() && !matchesWrittenBytes(entry)) {
        throw FileChangeError(entry["path"].get<std::string>() +
                              " changed after GAIA wrote it. Review the newer version before continuing.");
    }
}

// Only this user may look inside; on Windows the profile folder's own access rules say so.
void makePrivateFolder(const fs::path& dir, bool exclusive = false) {
    std::error_code ec;
    if (isFileLink(dir.u8string())) throw FileChangeError("Unsafe undo folder: " + dir.u8string());
    const bool made = exclusive ? fs::create_directory(dir, ec) : fs::create_directories(dir, ec);
    if (exclusive && !made && !ec) throw FileChangeError("Undo folder is already in use: " + dir.u8string());
    if (ec) throw FileChangeError(dir.u8string() + ": " + ec.message());
#ifndef _WIN32
    if (made) fs::permissions(dir, fs::perms::owner_all, fs::perm_options::replace, ec);
    if (ec) throw FileChangeError(dir.u8string() + ": " + ec.message());
#else
    (void)made;
#endif
}

struct Listing {
    std::vector<std::string> files, dirs;
    std::uintmax_t bytes = 0;
    bool link = false;
};

// Everything under `folder`, links not followed. nullopt past `limits`, or when it can't be read.
std::optional<Listing> walkFolder(const fs::path& folder, const FolderWatchLimits* limits) {
    Listing found;
    found.dirs.push_back(folder.u8string());
    std::error_code ec;
    fs::recursive_directory_iterator it(folder, ec), end;
    if (ec) return std::nullopt;
    while (it != end) {
        const fs::path path = it->path();
        if (isFileLink(path.u8string())) {
            found.link = true;
            it.disable_recursion_pending();
        } else if (it->is_directory(ec) && !ec) {
            found.dirs.push_back(path.u8string());
        } else if (it->is_regular_file(ec) && !ec) {
            found.files.push_back(path.u8string());
            const std::uintmax_t size = it->file_size(ec);
            if (ec) return std::nullopt;
            found.bytes += size;
        }
        // Folders count too: a tree of empty ones would otherwise be walked without end.
        if (limits && (found.files.size() > limits->files || found.dirs.size() > limits->files + 1 ||
                       found.bytes > limits->bytes)) {
            return std::nullopt;
        }
        it.increment(ec);
        if (ec) return std::nullopt;
    }
    return found;
}

// A picture, recording or document: what a person asks for, not a script or a log.
bool isResultFile(const fs::path& path) {
    static const std::set<std::string> kinds = {
        ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".pdf", ".docx", ".xlsx", ".pptx",
        ".csv", ".tsv", ".odt", ".ods", ".odp", ".rtf", ".md", ".markdown", ".mdx", ".txt", ".html",
        ".htm", ".wav", ".mp3", ".srt", ".vtt", ".glb"};
    return kinds.count(detail::lowerAscii(path.extension().u8string())) != 0;
}

}  // namespace

bool isFileLink(const std::string& path) {
    const fs::path p = fs::u8path(path);
#ifdef _WIN32
    WIN32_FIND_DATAW data;
    const HANDLE handle = FindFirstFileW(p.c_str(), &data);
    if (handle == INVALID_HANDLE_VALUE) return false;
    FindClose(handle);
    // Other reparse points (a OneDrive file not downloaded yet) are ordinary files.
    return (data.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0 &&
           (data.dwReserved0 == IO_REPARSE_TAG_SYMLINK || data.dwReserved0 == IO_REPARSE_TAG_MOUNT_POINT);
#else
    std::error_code ec;
    return fs::is_symlink(p, ec);
#endif
}

std::vector<std::string> foldersNamedIn(const std::string& source) {
    std::vector<std::string> folders;
    std::error_code ec;
    const std::string home = keyOf(realPath(fs::u8path(paths::expandUser("~"))));
    for (std::size_t open = source.find_first_of("'\""); open != std::string::npos;
         open = source.find_first_of("'\"", open + 1)) {
        const std::size_t close = source.find(source[open], open + 1);
        if (close == std::string::npos || close == open + 1 || close - open > 400) continue;
        std::string text = source.substr(open + 1, close - open - 1);
        if (text.find('\n') != std::string::npos || cleanUtf8(text) != text) continue;
        for (std::size_t i = 0; (i = text.find("\\\\", i)) != std::string::npos; ++i) text.erase(i, 1);
        const fs::path named = fs::u8path(paths::expandUser(paths::fromShellPath(text)));
        if (!named.is_absolute()) continue;
        const fs::path folder = fs::is_directory(named, ec) ? named : named.parent_path();
        if (!fs::is_directory(folder, ec) || folder == folder.root_path()) continue;
        const fs::path real = realPath(folder);
        if (keyOf(real) == home) continue;
        if (std::find(folders.begin(), folders.end(), real.u8string()) == folders.end()) folders.push_back(real.u8string());
    }
    return folders;
}

std::vector<std::string> missingParents(const std::string& path) {
    std::vector<std::string> missing;
    std::error_code ec;
    for (fs::path parent = fs::u8path(path).parent_path(); parent != parent.parent_path() && !fs::exists(parent, ec);
         parent = parent.parent_path()) {
        missing.push_back(parent.u8string());
    }
    std::reverse(missing.begin(), missing.end());
    return missing;
}

bool isUndoStore(const std::string& path) {
    const std::string root = TurnRecorder::defaultRoot();
    if (root.empty()) return false;
    const std::string store = keyOf(realPath(fs::u8path(root)));
    const std::string key = keyOf(realPath(fs::u8path(path)));
    return key.compare(0, store.size(), store) == 0 &&
           (key.size() == store.size() || key[store.size()] == '/' || key[store.size()] == '\\');
}

// ---------------------------------------------------------------------------
// TurnRecorder
// ---------------------------------------------------------------------------

std::string TurnRecorder::defaultRoot() {
    const std::string home = gaiaHome();
    return home.empty() ? "" : (fs::u8path(home) / "snapshots").u8string();
}

bool TurnRecorder::validId(const std::string& id) {
    return !id.empty() && id.size() <= 128 && id != "." && id != ".." &&
           id.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-") == std::string::npos;
}

bool TurnRecorder::validTurnId(const std::string& id) {
    return id.size() == 23 && id[14] == '-' && id.find_first_not_of("0123456789") == 14 &&
           id.find_first_not_of("0123456789abcdef", 15) == std::string::npos;
}

TurnRecorder::TurnRecorder(const std::string& sessionId, const std::string& turnId, const std::string& root) {
    if (!validId(sessionId)) throw FileChangeError("Invalid session id '" + sessionId + "'.");
    if (!validId(turnId)) throw FileChangeError("Invalid turn id '" + turnId + "'.");
    if (root.empty()) {
        throw FileChangeError("Can't keep undo history: neither GAIA_HOME nor the home folder is set.");
    }
    if (!fs::u8path(root).is_absolute()) {
        throw FileChangeError("An absolute GAIA home folder is required for undo history.");
    }
    dir_ = (fs::u8path(root) / sessionId / turnId).u8string();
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

std::string TurnRecorder::remedy() const {
    return ". Check free space and permissions under " + fs::u8path(dir_).parent_path().parent_path().u8string() + ".";
}

void TurnRecorder::start() {
    const fs::path dir = fs::u8path(dir_);
    makePrivateFolder(dir.parent_path().parent_path());
    makePrivateFolder(dir.parent_path());
    // Never overwrite or remove a previous turn, even if the host reuses its ID.
    makePrivateFolder(dir, !started_);
    started_ = true;
}

void TurnRecorder::save() {
    start();
    const fs::path dir = fs::u8path(dir_);
    // Written beside, then renamed: a reader never sees half a manifest.
    const fs::path tmp = dir / "manifest.json.tmp";
    {
        errno = 0;
        std::ofstream out(tmp, std::ios::binary | std::ios::trunc);
        out << manifest_.dump(2);
        out.close();
        if (!out) throw FileChangeError(tmp.u8string() + ": " + systemError());
    }
    const std::string failed = detail::replaceFile(tmp, dir / "manifest.json");
    if (!failed.empty()) throw FileChangeError((dir / "manifest.json").u8string() + ": " + failed);
}

void TurnRecorder::saveOrThrow(const std::string& target) {
    try {
        save();
    } catch (const std::exception& e) {
        throw FileChangeError("Could not save the undo record for " + target + ", so it was left unchanged: " + e.what() +
                              remedy());
    }
}

void TurnRecorder::saveNote() {
    try {
        save();
    } catch (const std::exception& e) {
        throw FileChangeError(std::string("Could not save the undo record: ") + e.what() + remedy());
    }
}

bool TurnRecorder::captureLocked(const std::string& path, const std::string& tool, bool watched) {
    const fs::path target = realPath(fs::u8path(path));
    const std::string name = target.u8string();
    const std::string key = keyOf(target);
    if (closed_) throw FileChangeError("Undo recording has ended.");
    if (auto known = known_.find(key); known != known_.end()) {
        const auto& entry = manifest_["files"][known->second];
        if (!watched) checkWrittenBytes(entry);
        return false;
    }
    if (cleanUtf8(name) != name) throw FileChangeError("The name of " + cleanUtf8(name) + " can't be recorded for undo.");

    json entry = {{"path", name},           {"tool", tool},            {"existed", false},
                  {"before_blob", nullptr}, {"before_sha256", nullptr}, {"before_size", nullptr},
                  {"mode", nullptr},        {"created_dirs", json::array()},
                  {"after_exists", nullptr}, {"after_blob", nullptr},   {"after_sha256", nullptr}};
    if (watched) entry["watched"] = true;
    std::error_code ec;
    if (fs::is_directory(target, ec)) {
        throw FileChangeError(name + " is a folder; only files can be saved for undo.");
    }
    try {
        const fs::file_status status = fs::status(target, ec);
        if (fs::exists(status) && !fs::is_regular_file(status)) return false;  // a device or a pipe
        if (fs::exists(status)) {
            const std::string blob = blobName(manifest_["files"].size(), "before");
            const fs::path blobs = fs::u8path(dir_) / "blobs";
            start();
            makePrivateFolder(blobs);
            const fs::path copy = blobs / blob;
            std::uintmax_t size = 0;
            entry["before_sha256"] = copyHashed(target, &copy, &size);
            entry["existed"] = true;
            entry["before_blob"] = blob;
            entry["before_size"] = size;
            entry["mode"] = static_cast<int>(status.permissions() & fs::perms::mask);
        } else if (status.type() == fs::file_type::not_found) {
            entry["created_dirs"] = missingParents(name);
        } else {
            throw FileChangeError(ec ? ec.message() : "it can't be read");
        }
    } catch (const std::exception& e) {
        throw FileChangeError("Could not save a copy of " + name + " before changing it, so it was left unchanged: " +
                              e.what() + remedy());
    }
    manifest_["files"].push_back(std::move(entry));
    known_.emplace(key, manifest_["files"].size() - 1);
    return true;
}

void TurnRecorder::capture(const std::string& path, const std::string& tool) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!captureLocked(path, tool, false)) {
        // The next operation may change an earlier direct write.
        const auto known = known_.find(keyOf(realPath(fs::u8path(path))));
        if (known != known_.end()) manifest_["files"][known->second]["after_exists"] = nullptr;
        return;
    }
    const std::string target = manifest_["files"].back()["path"].get<std::string>();
    try {
        saveOrThrow(target);
    } catch (...) {
        // Left out, so a later call for this file tries again.
        known_.erase(keyOf(fs::u8path(target)));
        manifest_["files"].erase(manifest_["files"].size() - 1);
        throw;
    }
}

void TurnRecorder::noteRead(const std::string& path, const std::string& hash) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (closed_ || known_.empty()) return;
    const auto key = keyOf(realPath(fs::u8path(path)));
    const auto found = known_.find(key);
    if (found == known_.end()) return;
    const auto& entry = manifest_["files"][found->second];
    shellFrom_.erase(key);
    const bool changed = hash.empty() ? entry["after_exists"] == true : entry["after_sha256"] != hash;
    if (entry["after_exists"].is_boolean() && changed)
        rereads_[key] = hash;
    else
        rereads_.erase(key);
}

// A read alone does not replace the original. Verify the saved copy against
// that read, and use it only when a subsequent operation changes the file.
void TurnRecorder::reviewedBase(json& entry, const std::string& hash, const std::string& blob) {
    const auto path = entry.at("path").get<std::string>();
    const auto target = fs::u8path(path);
    // A formatter and a concurrent user edit can produce the same bytes.
    // Keep the first version (including absence) as a separate Undo choice.
    if (!entry.contains("turn_start")) {
        auto& first = entry["turn_start"];
        for (const auto* field : {"existed", "before_blob", "before_sha256", "before_size", "mode", "created_dirs"})
            first[field] = entry.value(field, json(nullptr));
    } else if (entry["before_blob"].is_string()) {
        // Undo saves the versions it does not put back.
        entry["earlier_blobs"].push_back(entry["before_blob"]);
    }
    if (hash.empty()) {
        std::error_code ec;
        if (fs::symlink_status(target, ec).type() != fs::file_type::not_found)
            throw FileChangeError(path + " changed again before it could be recreated. Read it first.");
        entry["existed"] = false;
        entry["created_dirs"] = missingParents(path);
        for (const auto* field : {"before_blob", "before_sha256", "before_size", "mode"}) entry[field] = nullptr;
        return;
    }
    std::error_code ec;
    const auto status = fs::symlink_status(target, ec);
    if (ec || !fs::is_regular_file(status)) throw FileChangeError("Undo requires a regular file: " + path);
    const auto blobs = fs::u8path(dir_) / "blobs";
    makePrivateFolder(blobs);
    const auto copy = blobs / blob;
    std::uintmax_t size = 0;
    if (copyHashed(target, &copy, &size) != hash) {
        fs::remove(copy, ec);
        throw FileChangeError(path + " changed again after file_read. Re-read it before editing.");
    }
    entry["existed"] = true;
    entry["created_dirs"] = json::array();
    entry["before_blob"] = blob;
    entry["before_sha256"] = hash;
    entry["before_size"] = size;
    entry["mode"] = static_cast<int>(status.permissions() & fs::perms::mask);
}

std::string TurnRecorder::write(const std::string& path, const std::string& tool, const std::string& bytes,
                                const std::function<std::string()>& apply) {
    // Keep the proposal, filesystem operation and rollback together. Another tool
    // in the same turn cannot replace the record between those steps.
    std::lock_guard<std::mutex> lock(mutex_);
    if (closed_) throw FileChangeError("Undo recording has ended.");
    const auto target = realPath(fs::u8path(path));
    const auto key = keyOf(target);
    const auto read = rereads_.find(key);
    const bool reviewed = read != rereads_.end() && (tool == "file_edit" || tool == "file_write");
    const bool fresh = !reviewed && captureLocked(path, tool, false);
    auto& files = manifest_["files"];
    const auto known = known_.find(key);
    if (known == known_.end()) throw FileChangeError("Undo requires a regular file: " + path);
    auto it = files.begin() + static_cast<json::difference_type>(known->second);
    const json prior = *it;
    const auto blobs = fs::u8path(dir_) / "blobs";
    const auto name = blobName(++revision_, "written");
    const auto base = blobName(revision_, "reviewed");
    const auto rollback = [&] {
        if (fresh) {
            known_.erase(key);
            files.erase(it);
        } else {
            *it = prior;
        }
        saveOrThrow(path);
        std::error_code ec;
        fs::remove(blobs / name, ec);
        if (reviewed) fs::remove(blobs / base, ec);
        if (fresh && prior["before_blob"].is_string())
            fs::remove(blobs / prior["before_blob"].get<std::string>(), ec);
    };
    std::string error;
    try {
        // A user can change the file after this write but before the turn ends.
        // Reading it again at finish() would make Undo discard the user's edit.
        start();
        if (reviewed) reviewedBase(*it, read->second, base);
        Digest sha;
        sha.update(bytes.data(), bytes.size());
        (*it)["after_exists"] = true;
        (*it)["after_size"] = bytes.size();
        (*it)["after_sha256"] = sha.hex();
        (*it)["after_blob"] = nullptr;
        if (bytes.size() <= kMaxAfterCopyBytes) {
            makePrivateFolder(blobs);
            std::ofstream out(blobs / name, std::ios::binary);
            out.write(bytes.data(), static_cast<std::streamsize>(bytes.size()));
            out.close();
            if (!out) throw FileChangeError("Cannot save the edited copy for " + path);
            (*it)["after_blob"] = name;
        }
        saveOrThrow(path);
        error = apply();
    } catch (...) {
        rollback();
        throw;
    }
    if (!error.empty()) {
        rollback();
    } else {
        rereads_.erase(key);
        shellFrom_.erase(key);
        std::error_code ec;
        if (prior["after_blob"].is_string())
            fs::remove(blobs / prior["after_blob"].get<std::string>(), ec);
    }
    return error;
}

std::string recordedWrite(const std::string& path, const std::string& tool, const std::string& bytes,
                          const std::function<std::string()>& apply) {
    TurnRecorder* turn = FileChangeScope::current();
    return turn ? turn->write(path, tool, bytes, apply) : apply();
}

std::string TurnRecorder::fileKey(const std::string& path) {
    return keyOf(realPath(fs::u8path(path)));
}

bool TurnRecorder::checkShellTarget(const std::string& path, bool directory, std::set<std::string>& priorWrites,
                                    bool pythonOnly) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (closed_) throw FileChangeError("Undo recording has ended.");
    const auto target = realPath(fs::u8path(path));
    const auto check = [&](const auto& known) {
        if (pythonOnly && directory) {
            const auto ext = fs::u8path(known.first).extension();
            if (ext != ".py" && ext != ".pyi") return;
        }
        const json& entry = manifest_["files"][known.second];
        const auto read = rereads_.find(known.first);
        if (read == rereads_.end()) {
            checkWrittenBytes(entry);
        } else if (diskVersion(entry) != read->second) {
            throw FileChangeError(entry["path"].get<std::string>() + " changed again after file_read. Re-read it first.");
        }
        priorWrites.insert(known.first);
    };
    const auto exact = known_.find(keyOf(target));
    if (exact != known_.end()) check(*exact);
    // Check the recorded paths even when the folder is too large to watch or
    // a file is now missing. A trailing separator keeps sibling names distinct.
    if (directory) {
        const auto prefix = keyOf(target / "");
        for (auto it = known_.lower_bound(prefix); it != known_.end() && it->first.rfind(prefix, 0) == 0; ++it)
            check(*it);
    }
    return exact != known_.end();
}

bool TurnRecorder::captureShellFiles(const std::vector<std::string>& paths, const std::string& tool,
                                     std::set<std::string>& priorWrites, bool explicitTargets) {
    std::lock_guard<std::mutex> lock(mutex_);
    json& files = manifest_["files"];
    const std::size_t before = files.size();
    try {
        for (const auto& path : paths) {
            captureLocked(path, tool, !explicitTargets);
            const auto known = known_.find(keyOf(realPath(fs::u8path(path))));
            if (known == known_.end()) continue;
            const auto& entry = files[known->second];
            // A user edit made before an unrelated folder operation must never
            // be attributed to the command. Only compare still-current writes.
            if (entry["after_exists"].is_null() || matchesWrittenBytes(entry)) priorWrites.insert(known->first);
        }
        if (files.size() > before) saveOrThrow(files.back()["path"].get<std::string>());
    } catch (const FileChangeError&) {
        while (files.size() > before) {
            const json& entry = files.back();
            known_.erase(keyOf(fs::u8path(entry["path"].get<std::string>())));
            std::error_code ec;
            if (entry["before_blob"].is_string()) {
                fs::remove(fs::u8path(dir_) / "blobs" / entry["before_blob"].get<std::string>(), ec);
            }
            files.erase(files.size() - 1);
        }
        if (explicitTargets) throw;
        return false;
    }
    return true;
}

bool TurnRecorder::shellRewrote(const std::string& path, const std::string& prior, const std::string& current) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (closed_ || shellFrom_.empty()) return false;
    const auto key = keyOf(realPath(fs::u8path(path)));
    const auto from = shellFrom_.find(key);
    if (from == shellFrom_.end() || from->second != prior) return false;
    return manifest_["files"][known_.at(key)]["after_sha256"] == current;
}

TurnRecorder::ShellReviews TurnRecorder::prepareShell(const std::set<std::string>& targets) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (closed_) throw FileChangeError("Undo recording has ended.");
    ShellReviews reviews;
    // Every named target passed preflight. Save any reviewed bytes the
    // command could remove, without changing the active manifest yet.
    for (const auto& key : targets) {
        const auto read = rereads_.find(key);
        if (read == rereads_.end()) continue;
        auto& saved = reviews[key];
        saved.hash = read->second;
        saved.blob = blobName(++revision_, "reviewed");
        saved.entry = manifest_["files"][known_.at(key)];
        reviewedBase(saved.entry, saved.hash, saved.blob);
    }
    return reviews;
}

void TurnRecorder::reconcileShellChanges(const std::set<std::string>& watchedKeys, const ShellReviews& reviews) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (closed_) return;
    for (const auto& [key, saved] : reviews) {
        if (watchedKeys.count(key)) continue;
        std::error_code ec;
        fs::remove(fs::u8path(dir_) / "blobs" / saved.blob, ec);
    }
    for (const auto& key : watchedKeys) {
        const auto known = known_.find(key);
        if (known == known_.end()) continue;
        auto& entry = manifest_["files"][known->second];
        json previous = entry["after_sha256"];
        const auto reviewed = reviews.find(key);
        if (reviewed != reviews.end()) {
            const auto& saved = reviewed->second;
            if (diskVersion(entry) == saved.hash) {
                std::error_code ec;
                fs::remove(fs::u8path(dir_) / "blobs" / saved.blob, ec);
                continue;
            }
            entry = saved.entry;
            previous = saved.hash;
        } else if (entry["after_exists"].is_boolean() && matchesWrittenBytes(entry)) {
            continue;
        }
        saveResult(entry, blobName(++revision_, "shell"));
        rereads_.erase(key);
        // Retain the start of a chain of formatter edits only in this turn.
        // A new folder watch has no previous write and grants no such exception.
        if (entry["after_exists"] != true) shellFrom_.erase(key);
        else if (previous.is_string()) shellFrom_.emplace(key, previous.get<std::string>());
    }
}

void TurnRecorder::noteCreated(const std::vector<std::pair<std::string, std::vector<std::string>>>& created,
                               const std::string& tool) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (closed_ || created.empty()) return;
    // A creation-only command has no earlier preimage. Reserve the turn
    // before adding any entries or writing blobs, even on the first command.
    if (!started_) start();
    std::string last;
    for (const auto& [path, dirs] : created) {
        const fs::path target = realPath(fs::u8path(path));
        if (cleanUtf8(target.u8string()) != target.u8string()) continue;
        if (!known_.emplace(keyOf(target), manifest_["files"].size()).second) continue;
        last = target.u8string();
        manifest_["files"].push_back({{"path", last}, {"tool", tool}, {"existed", false},
                                      {"before_blob", nullptr}, {"before_sha256", nullptr}, {"before_size", nullptr},
                                      {"mode", nullptr}, {"created_dirs", dirs},
                                      {"after_exists", nullptr}, {"after_blob", nullptr}, {"after_sha256", nullptr}});
        saveResult(manifest_["files"].back(), blobName(++revision_, "shell"));
    }
    if (!last.empty()) saveNote();
}

void TurnRecorder::notePublished(const std::string& path, const std::string& tool, const PublishedBytes& expected) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (closed_) throw FileChangeError("Undo recording has ended.");
    if (isFileLink(path)) throw FileChangeError("Cannot record a link as a new file: " + path);
    const auto given = fs::absolute(fs::u8path(path));
    const auto target = realPath(given.parent_path()) / given.filename();
    const auto name = target.u8string();
    if (cleanUtf8(name) != name) throw FileChangeError("Can't record this file for undo: " + cleanUtf8(name));
    const auto key = keyOf(target);
    auto& files = manifest_["files"];
    const auto known = known_.find(key);
    json entry;
    if (known == known_.end()) {
        entry = {{"path", name}, {"tool", tool}, {"existed", false},
                 {"before_blob", nullptr}, {"before_sha256", nullptr}, {"before_size", nullptr},
                 {"mode", nullptr}, {"created_dirs", json::array()},
                 {"after_exists", nullptr}, {"after_blob", nullptr}, {"after_sha256", nullptr}};
    } else {
        // Recreating a file the turn deleted keeps its original before-image.
        // A missing previous write could instead be a deletion by the user.
        entry = files[known->second];
        if (entry["after_exists"] != false) throw FileChangeError(name + " changed since the previous write.");
        entry["tool"] = tool;
    }

    // A failed snapshot must not leave a pending entry. finish() would
    // otherwise adopt any edits the user made after the tool returned.
    if (!started_) start();
    saveResult(entry, blobName(++revision_, "created"), &expected);
    if (entry["after_exists"] != true) throw FileChangeError(name + " is no longer a regular file.");
    if (known == known_.end()) {
        known_.emplace(key, files.size());
        files.push_back(std::move(entry));
    } else {
        files[known->second] = std::move(entry);
        rereads_.erase(key);
        shellFrom_.erase(key);
    }
    published_.insert(key);
    saveNote();
}

void TurnRecorder::noteUntracked(const std::string& kind, const std::string& detail, bool uncertain) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (closed_) return;
    const std::string text = utf8Clip(cleanUtf8(detail), kMaxDetailBytes);
    json& all = manifest_["untracked"];
    // wait_for_condition runs one command many times over.
    if (kind == "shell" && !all.empty() && all.back()["kind"] == kind && all.back()["detail"] == text) return;
    all.push_back({{"kind", kind}, {"detail", text}, {"paths", json::array()}, {"may_write", true}});
    if (uncertain) all.back()["uncertain"] = true;
    saveNote();
}

TurnRecorder::OutputStamps TurnRecorder::recentOutputs(const std::vector<std::string>& folders,
                                                        fs::file_time_type start) {
    // Bound all entries visited, including unrelated logs. Walk outside the recorder lock.
    constexpr std::size_t kMaxEntries = 4096;
    std::size_t left = kMaxEntries;
    OutputStamps outputs;
    for (const auto& folder : folders) {
        if (!left) break;
        std::error_code ec;
        const fs::path real = realPath(fs::u8path(folder));
        for (fs::directory_iterator it(real, ec), end; !ec && it != end && left; it.increment(ec)) {
            --left;
            const fs::path& path = it->path();
            std::error_code gone;
            if (!isResultFile(path) || !fs::is_regular_file(it->symlink_status(gone)) || gone) continue;
            // A file only moved here keeps its older time.
            const auto written = it->last_write_time(gone);
            if (gone || written < start) continue;
            const auto size = it->file_size(gone);
            if (gone) continue;
            const auto name = path.u8string();
            if (cleanUtf8(name) == name) outputs.emplace(name, std::make_pair(written, size));
        }
    }
    return outputs;
}

void TurnRecorder::noteUntrackedOutputs(const std::string& kind, const std::string& detail,
                                         const OutputStamps& before, const OutputStamps& after) {
    constexpr std::size_t kMaxListed = 50;
    std::lock_guard<std::mutex> lock(mutex_);
    if (closed_) return;
    const std::string text = utf8Clip(cleanUtf8(detail), kMaxDetailBytes);
    json& all = manifest_["untracked"];
    const auto note = std::find_if(all.rbegin(), all.rend(),
                                   [&](const json& u) { return u["kind"] == kind && u["detail"] == text; });
    if (note == all.rend()) return;
    json& paths = (*note)["paths"];
    const std::size_t had = paths.size();
    for (const auto& [name, stamp] : after) {
        if (paths.size() >= kMaxListed) break;
        // The time tolerance also includes inputs touched just before the command.
        const auto old = before.find(name);
        if (old != before.end() && old->second == stamp) continue;
        const auto key = keyOf(fs::u8path(name));
        if (known_.count(key) || (!ownFolder_.empty() && key.rfind(ownFolder_, 0) == 0)) continue;
        if (std::find(paths.begin(), paths.end(), json(name)) == paths.end()) paths.push_back(name);
    }
    if (paths.size() != had) saveNote();
}

void TurnRecorder::saveResult(json& entry, const std::string& name, const PublishedBytes* expected) {
    const auto target = fs::u8path(entry["path"].get<std::string>());
    const auto blobs = fs::u8path(dir_) / "blobs";
    std::error_code ec;
    const auto status = fs::symlink_status(target, ec);
    if (ec && status.type() != fs::file_type::not_found)
        throw FileChangeError(target.u8string() + ": " + ec.message());
    json result = entry;
    result["after_exists"] = false;
    result["after_blob"] = nullptr;
    result["after_size"] = nullptr;
    result["after_sha256"] = nullptr;
    if (fs::is_regular_file(status)) {
        std::uintmax_t size = fs::file_size(target, ec);
        if (ec) throw FileChangeError(target.u8string() + ": " + ec.message());
        if (expected && size != expected->size)
            throw FileChangeError(target.u8string() + " changed before its undo copy could be saved.");
        if (size <= kMaxAfterCopyBytes) {
            makePrivateFolder(blobs);
            const fs::path copy = blobs / name;
            result["after_sha256"] = copyHashed(target, &copy, &size, expected);
            result["after_blob"] = name;
        } else {
            result["after_sha256"] = copyHashed(target, nullptr, &size, expected);
        }
        result["after_size"] = size;
        result["after_exists"] = true;
    }
    if (entry["after_blob"].is_string()) fs::remove(blobs / entry["after_blob"].get<std::string>(), ec);
    entry = std::move(result);
}

void TurnRecorder::setOwnFolder(const std::string& folder) {
    std::lock_guard<std::mutex> lock(mutex_);
    ownFolderPath_ = folder;
    ownFolder_ = folder.empty() ? "" : keyOf(realPath(fs::u8path(folder)) / "");
}

std::string TurnRecorder::ownFolder() {
    std::lock_guard<std::mutex> lock(mutex_);
    return ownFolderPath_;
}

void TurnRecorder::markTemporary(const std::string& answer) {
    if (ownFolder_.empty() || answer.empty()) return;
    // An answer writes a path with either slash or with an escaped underscore.
    const auto plain = [](std::string text) {
        const std::pair<const char*, const char*> spellings[] = {{"\\_", "_"}, {"\\", "/"}};
        for (const auto& [from, to] : spellings)
            for (std::size_t at = 0; (at = text.find(from, at)) != std::string::npos; ++at)
                text.replace(at, std::string(from).size(), to);
        return detail::lowerAscii(text);
    };
    const std::string said = plain(answer);
    // Match links as well as literal names. Decode the answer once, never the paths on disk.
    const std::string linked = answer.find('%') == std::string::npos ? "" : plain(httplib::decode_uri_component(answer));
    const auto mentions = [&](const std::string& path) {
        return said.find(path) != std::string::npos || linked.find(path) != std::string::npos;
    };
    std::set<std::string> elsewhere;  // names the person also has in a folder of theirs
    const auto own = [&](const json& entry) {
        return keyOf(fs::u8path(entry["path"].get<std::string>())).rfind(ownFolder_, 0) == 0;
    };
    const auto nameOf = [&](const json& entry) {
        return plain(fs::u8path(entry["path"].get<std::string>()).filename().u8string());
    };
    // Match the app's change list. A deletion or an unchanged file cannot
    // be the result. A re-read can also leave the original Undo point.
    const auto changed = [](const json& entry) {
        if (entry["after_exists"] != true) return false;
        const auto differs = [&](const json& before) {
            return before["existed"] == false || before["before_sha256"] != entry["after_sha256"];
        };
        return differs(entry) || (entry.contains("turn_start") && differs(entry["turn_start"]));
    };
    for (const auto& entry : manifest_["files"])
        if (!own(entry) && changed(entry)) elsewhere.insert(nameOf(entry));

    // Unlike a tracked delivery, an untracked result is only a hint. Suppress its
    // scratch twin only if both name and bytes match. Leave an uncertain copy visible.
    std::multimap<std::string, fs::path> outside;
    for (const auto& note : manifest_["untracked"]) {
        for (const auto& path : note["paths"]) {
            const auto file = fs::u8path(path.get<std::string>());
            outside.emplace(plain(file.filename().u8string()), file);
        }
    }
    std::uintmax_t left = kMaxAfterCopyBytes;
    const auto duplicate = [&](const json& entry, const std::string& name) {
        const auto range = outside.equal_range(name);
        for (auto it = range.first; it != range.second; ++it) {
            std::error_code ec;
            const auto& file = it->second;
            if (!fs::is_regular_file(fs::symlink_status(file, ec)) || ec) continue;
            const auto size = fs::file_size(file, ec);
            if (ec || size > left || size != entry["after_size"]) continue;
            left -= size;
            std::ifstream in(file, std::ios::binary);
            std::string bytes(static_cast<std::size_t>(size), '\0');
            if (!in.read(bytes.data(), static_cast<std::streamsize>(size)) || in.peek() != EOF || in.bad()) continue;
            Digest digest;
            digest.update(bytes.data(), bytes.size());
            if (digest.hex() == entry["after_sha256"]) return true;
        }
        return false;
    };
    const auto result = [&](const json& entry) { return isResultFile(fs::u8path(nameOf(entry))); };
    // Explicitly published media and transcripts are outputs even when the
    // answer just says "Done". A script may likewise leave its only result
    // here. Keep that result visible without listing the script beside it.
    // An outside helper script is not a delivery that replaces the only chart.
    bool delivered = std::any_of(elsewhere.begin(), elsewhere.end(), [](const auto& name) {
        return isResultFile(fs::u8path(name));
    });
    std::vector<json*> unnamed;
    for (auto& entry : manifest_["files"]) {
        if (!own(entry)) continue;
        const auto name = nameOf(entry);
        const auto path = entry["path"].get<std::string>();
        const bool published = published_.count(keyOf(fs::u8path(path))) != 0;
        const bool named = published || mentions(plain(path));
        if (!named && changed(entry) && duplicate(entry, name)) {
            entry["temporary"] = true;
        } else if (named || (!elsewhere.count(name) && mentions(name))) {
            if (changed(entry) && (published || result(entry))) delivered = true;
        } else {
            unnamed.push_back(&entry);
        }
    }
    for (auto* entry : unnamed) {
        if (delivered || !changed(*entry) || !result(*entry)) (*entry)["temporary"] = true;
    }
}

void TurnRecorder::dropUnchangedWatched() {
    json kept = json::array();
    for (auto& entry : manifest_["files"]) {
        // Compare the states bracketing the command, never a later user edit.
        if (entry.contains("watched") && !entry.contains("turn_start") && entry["existed"] == true &&
            entry["after_exists"] == true &&
            entry["before_sha256"] == entry["after_sha256"]) {
            for (const char* key : {"before_blob", "after_blob"}) {
                std::error_code ec;
                if (entry[key].is_string()) fs::remove(fs::u8path(dir_) / "blobs" / entry[key].get<std::string>(), ec);
            }
            continue;
        }
        kept.push_back(std::move(entry));
    }
    manifest_["files"] = std::move(kept);
}

void TurnRecorder::finish(const std::string& answer) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (closed_) return;
    closed_ = true;
    dropUnchangedWatched();
    if (manifest_["files"].empty() && manifest_["untracked"].empty()) {
        std::error_code ec;
        if (started_) fs::remove_all(fs::u8path(dir_), ec);
        return;
    }
    std::size_t position = 0;
    for (auto& entry : manifest_["files"]) {
        if (entry["after_exists"].is_null()) saveResult(entry, blobName(position, "after"));
        ++position;
    }
    markTemporary(answer);
    manifest_["finished_at"] = nowIso();
    save();
}

// ---------------------------------------------------------------------------
// The current turn
// ---------------------------------------------------------------------------

void beforeFileChange(const std::string& path, const std::string& tool) {
    if (TurnRecorder* turn = FileChangeScope::current()) turn->capture(path, tool);
}

std::optional<FolderWatch> watchFolder(const std::string& folder, const std::string& tool, FolderWatchLimits& left,
                                       bool* partial) {
    if (!FileChangeScope::current()) return std::nullopt;
    const fs::path real = realPath(fs::u8path(folder));
    const auto listing = walkFolder(real, &left);
    FolderWatch watch;
    if (!listing || !FileChangeScope::current()->captureShellFiles(listing->files, tool, watch.priorWrites, false))
        return std::nullopt;
    left.files -= listing->files.size();
    left.bytes -= listing->bytes;
    if (partial) {
        std::set<fs::path> filled;
        for (const auto& f : listing->files) {
            for (fs::path p = fs::u8path(f).parent_path(); filled.insert(p).second && p != p.parent_path(); p = p.parent_path()) {
            }
        }
        *partial = *partial || listing->link ||
                   std::any_of(listing->dirs.begin(), listing->dirs.end(),
                               [&filled](const std::string& d) { return filled.count(fs::u8path(d)) == 0; });
    }
    watch.folder = real.u8string();
    watch.tool = tool;
    for (const auto& f : listing->files) watch.files.insert(keyOf(fs::u8path(f)));
    for (const auto& d : listing->dirs) watch.dirs.insert(keyOf(fs::u8path(d)));
    return watch;
}

void noteFolderChanges(const FolderWatch& watch) {
    auto* turn = FileChangeScope::current();
    if (!turn) return;
    turn->reconcileShellChanges(watch.priorWrites);
    std::error_code ec;
    const fs::path folder = fs::u8path(watch.folder);
    if (!fs::is_directory(folder, ec)) return;
    const auto listing = walkFolder(folder, nullptr);
    if (!listing) throw FileChangeError("Can't list " + watch.folder + " to see what was added.");
    std::vector<std::pair<std::string, std::vector<std::string>>> created;
    for (const auto& file : listing->files) {
        const fs::path path = fs::u8path(file);
        if (watch.files.count(keyOf(path))) continue;
        std::vector<std::string> made;
        for (fs::path parent = path.parent_path(); !watch.dirs.count(keyOf(parent)) && parent != parent.parent_path();
             parent = parent.parent_path()) {
            made.push_back(parent.u8string());
        }
        std::reverse(made.begin(), made.end());
        created.emplace_back(file, std::move(made));
    }
    FileChangeScope::current()->noteCreated(created, watch.tool);
}

bool noteNewFolder(const std::string& folder, const std::vector<std::string>& missingBefore, const std::string& tool) {
    if (!FileChangeScope::current()) return true;
    const FolderWatchLimits limits;
    const fs::path real = realPath(fs::u8path(folder));
    const auto listing = walkFolder(real, &limits);
    if (!listing || listing->files.empty() || listing->link) return false;
    std::vector<std::pair<std::string, std::vector<std::string>>> created;
    for (const auto& file : listing->files) {
        std::vector<std::string> made;
        for (fs::path parent = fs::u8path(file).parent_path(); parent != real; parent = parent.parent_path()) {
            made.push_back(parent.u8string());
        }
        made.push_back(real.u8string());
        made.insert(made.end(), missingBefore.rbegin(), missingBefore.rend());
        std::reverse(made.begin(), made.end());
        created.emplace_back(file, std::move(made));
    }
    FileChangeScope::current()->noteCreated(created, tool);
    return true;
}

}  // namespace gaia
