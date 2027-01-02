// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/file_tools.h"

#include "disk_usage.h"
#include "file_metadata.h"
#include "path_utils.h"
#include "settings.h"
#include "sha256.h"
#include "windows_name.h"

#include <algorithm>
#include <array>
#include <atomic>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstdint>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <initializer_list>
#include <iterator>
#include <limits>
#include <map>
#include <mutex>
#include <set>
#include <sstream>
#include <string>
#include <string_view>
#include <system_error>
#include <vector>

#include "gaia/file_changes.h"
#include "gaia/ignore.h"
#include "gaia/process.h"
#include "gaia/secrets.h"
#include "gaia/secure_random.h"
#include "gaia/utf8.h"
#include "text_util.h"
#include "user_folders.h"
#include "utf8_encode.h"

namespace fs = std::filesystem;

namespace gaia {

namespace {

/// Short prefix used in error messages — 12 hex chars is plenty to name a
/// divergence and keeps the message readable.
std::string shortHash(const std::string& full) {
    return full.size() > 12 ? full.substr(0, 12) : full;
}

/// Canonical map key so "./a.txt", "a.txt" and "/abs/a.txt" share a record.
std::string trackerKey(const std::string& path) {
    std::error_code ec;
    fs::path p = fs::weakly_canonical(fs::u8path(path), ec);
    if (ec || p.empty()) {
        p = fs::absolute(fs::u8path(path), ec);
        if (ec) p = fs::u8path(path);
    }
    return p.generic_u8string();
}

/// Read a whole file as raw bytes. Returns false when it cannot be opened.
bool readWholeFile(const std::string& path, std::string& out) {
    std::ifstream file(fs::u8path(path), std::ios::binary);
    if (!file.is_open()) return false;
    std::ostringstream buffer;
    buffer << file.rdbuf();
    out = buffer.str();
    return true;
}

struct LineBreaks {
    size_t crlf = 0;
    size_t loneLf = 0;
    char previous = 0;

    void add(char c) {
        if (c == '\n') ++(previous == '\r' ? crlf : loneLf);
        previous = c;
    }
    void add(const char* data, size_t len) {
        for (size_t i = 0; i < len; ++i) add(data[i]);
    }
    bool crlfFile() const { return crlf > loneLf; }
    bool mixed() const { return crlf > 0 && loneLf > 0; }
};

LineBreaks lineBreaksOf(const std::string& text) {
    LineBreaks breaks;
    breaks.add(text.data(), text.size());
    return breaks;
}

/// False when the file cannot be read to the end.
bool lineBreaksOfFile(const std::string& path, LineBreaks& breaks) {
    std::ifstream file(fs::u8path(path), std::ios::binary);
    if (!file.is_open()) return false;
    std::array<char, 64 * 1024> buffer{};
    while (file.good()) {
        file.read(buffer.data(), static_cast<std::streamsize>(buffer.size()));
        const std::streamsize got = file.gcount();
        if (got <= 0) break;
        breaks.add(buffer.data(), static_cast<size_t>(got));
    }
    return !file.bad();
}

std::string crlfToLf(const std::string& text) {
    std::string out;
    out.reserve(text.size());
    for (size_t i = 0; i < text.size(); ++i) {
        if (text[i] == '\r' && i + 1 < text.size() && text[i + 1] == '\n') continue;
        out.push_back(text[i]);
    }
    return out;
}

std::string lfToCrlf(const std::string& text) {
    std::string out;
    out.reserve(text.size() + text.size() / 16);
    for (size_t i = 0; i < text.size(); ++i) {
        if (text[i] == '\n' && (i == 0 || text[i - 1] != '\r')) out.push_back('\r');
        out.push_back(text[i]);
    }
    return out;
}

/// Where byte `lfOffset` of crlfToLf(raw) sits in `raw`; a "\n" that was "\r\n" maps to its "\r".
size_t rawOffset(const std::string& raw, size_t lfOffset) {
    size_t at = 0;
    for (size_t seen = 0; seen < lfOffset && at < raw.size(); ++seen) {
        at += (raw[at] == '\r' && at + 1 < raw.size() && raw[at + 1] == '\n') ? 2 : 1;
    }
    return at;
}

/// "" when `path` can be opened as a file; else why not. A device name is
/// refused by its spelling: asking Windows about CON or COM1 can itself block.
std::string notAFileReason(const std::string& path) {
#ifdef _WIN32
    const bool devicePath = path.size() >= 4 && (path[0] == '\\' || path[0] == '/') &&
                            (path[1] == '\\' || path[1] == '/') && path[2] == '.' &&
                            (path[3] == '\\' || path[3] == '/');
    // Windows ignores an extension, a stream name and trailing spaces on a device name.
    std::string stem = detail::windowsOpenedName(path);
    stem = stem.substr(0, stem.find('.'));
    while (!stem.empty() && stem.back() == ' ') stem.pop_back();
    std::transform(stem.begin(), stem.end(), stem.begin(),
                   [](unsigned char c) { return static_cast<char>(std::toupper(c)); });
    static const std::set<std::string> devices = {
        "CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
        "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
        "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9"};
    if (devicePath || devices.count(stem)) {
        return path + " names a Windows device, not a file, and was not opened. Use a different file name.";
    }
#endif
    std::error_code ec;
    const fs::file_status status = fs::status(fs::u8path(path), ec);
    if (ec || !fs::exists(status) || fs::is_regular_file(status)) return "";
    if (fs::is_directory(status)) {
        return path + " is a folder, not a file. Use file_search with this path to list what is in it.";
    }
    return path + " is not a regular file (a device, pipe or socket) and was not opened.";
}

size_t countOf(const std::string& text, const std::string& what) {
    size_t count = 0;
    for (size_t at = text.find(what); at != std::string::npos; at = text.find(what, at + what.size())) ++count;
    return count;
}

/// Settings files whose named secrets a read hides. Keep in sync with the list in document_index.cpp.
bool isSettingsFile(const std::string& path) {
    static const std::set<std::string> extensions = {".cfg", ".conf", ".env", ".ini", ".properties", ".toml", ".yaml",
                                                     ".yml"};
    return extensions.count(gaia::detail::lowerAscii(fs::u8path(path).extension().u8string())) > 0;
}

/// A file whose text is values, so a saved marker is a lost one. In code or prose it can be meant.
bool holdsSettingValues(const std::string& path) {
    static const std::set<std::string> data = {".json", ".jsonc", ".json5", ".xml", ".plist"};
    return isSettingsFile(path) || data.count(gaia::detail::lowerAscii(fs::u8path(path).extension().u8string())) > 0;
}

/// Consume one line including its terminator, without copying the file.
std::pair<std::string_view, std::string_view> takeLine(std::string_view& text) {
    const size_t end = std::min(text.find_first_of("\r\n"), text.size());
    const size_t next = end == text.size() ? end : end + (text.substr(end, 2) == "\r\n" ? 2 : 1);
    const auto line = text.substr(0, end);
    const auto ending = text.substr(end, next - end);
    text.remove_prefix(next);
    return {line, ending};
}

/// Text cut into lines, each with the line break that ends it.
std::vector<std::pair<std::string, std::string>> linesWithBreaks(std::string_view text) {
    std::vector<std::pair<std::string, std::string>> lines;
    while (!text.empty()) {
        const auto [line, ending] = takeLine(text);
        lines.emplace_back(line, ending);
    }
    return lines;
}

bool standsInForHidden(std::string_view text) {
    for (const char* marker : {"[redacted]", "[redacted private key]", kHiddenValue, kHiddenRest, "[line hidden]"}) {
        if (text.find(marker) != std::string_view::npos) return true;
    }
    return false;
}

/// Only a literal marker on the same unchanged line can safely survive a rewrite.
bool keepsLiteralMarkers(std::string_view before, std::string_view after) {
    while (!after.empty()) {
        const auto oldLine = takeLine(before).first;
        const auto newLine = takeLine(after).first;
        if (oldLine != newLine && standsInForHidden(newLine)) return false;
    }
    return true;
}

/// "" when file_write may add to or create a credential file made of settings.
std::string credentialSettingsWriteReason(const std::string& path, bool append) {
    std::error_code ec;
    if (!append && fs::exists(fs::u8path(path), ec)) {
        return "Not written. " + path + " holds values that are hidden from you, and replacing it would lose them. "
               "Change lines with file_edit, or add one with append.";
    }
    return "";
}

/// "" unless the write would put "[redacted]" where `current` holds a secret a read showed masked.
std::string maskedSecretReason(const std::string& path, const std::string& current,
                               const std::string& oldText, const std::string& newText) {
    static const std::string marker = "[redacted]";
    const size_t inOld = countOf(oldText, marker);
    const bool addsMarker = countOf(newText, marker) > inOld;
    if (inOld == 0 && !addsMarker) return "";
    std::string what;
    if (inOld > 0 && crlfToLf(current).find(crlfToLf(oldText)) == std::string::npos) {
        what = "old_string";
    } else if (addsMarker && holdsCredentials(current)) {
        what = "The new text";
    } else {
        return "";
    }
    return what + " contains " + marker + ", which stands in for a secret hidden from what you read; it is not "
           "text in " + path + ". Nothing was written. Leave the lines that hold the secret out of old_string "
           "and the new text, or ask the user to change them.";
}

std::string writeInPlace(const fs::path& target, const std::string& path, const std::string& content) {
    // The recorder rolls back failed proposals. Opening a file with truncation
    // can destroy the original even when writing the replacement later fails.
    if (FileChangeScope::current()) {
        return "Cannot replace " + path + " atomically while recording undo. The file is unchanged.";
    }
    std::ofstream out(target, std::ios::binary | std::ios::trunc);
    if (!out.is_open()) return "Cannot open file for writing: " + path;
    out.write(content.data(), static_cast<std::streamsize>(content.size()));
    out.close();
    if (out.fail()) return "Write failed for: " + path + " (the disk may be full).";
    return "";
}

std::string replaceFileContents(const std::string& path, const std::string& content) {
    fs::path target = fs::u8path(path);
    std::error_code ec;
    if (fs::is_symlink(target, ec)) {
        // Written through the link, as opening it would: renaming over it would replace the link itself.
        const fs::path resolved = fs::canonical(target, ec);
        if (ec) return writeInPlace(target, path, content);  // a link to a file not there yet
        target = resolved;
    }
    const bool existed = fs::exists(target, ec);
    // A rename would detach the other names of a hard-linked file.
    if (existed && fs::hard_link_count(target, ec) > 1 && !ec) return writeInPlace(target, path, content);
    if (existed) {
        // A rename would replace a file this process may not write to.
        std::ofstream probe(target, std::ios::binary | std::ios::app);
        if (!probe.is_open()) return "Cannot open file for writing: " + path;
    }

    static std::atomic<unsigned> counter{0};
    fs::path temp = target;
    temp += ".gaia-tmp-" + std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()) + "-" +
            std::to_string(counter.fetch_add(1));
    const auto discard = [&temp] {
        std::error_code removeEc;
        fs::remove(temp, removeEc);
    };
    {
        std::ofstream out(temp, std::ios::binary | std::ios::trunc);
        // No new file can be made beside it (a folder that only lets this file be written).
        if (!out.is_open()) return writeInPlace(target, path, content);
        out.write(content.data(), static_cast<std::streamsize>(content.size()));
        out.close();
        if (out.fail()) {
            discard();
            return "Write failed for: " + path + " (the disk may be full). The file is unchanged.";
        }
    }
    if (existed) {
        const fs::perms mode = fs::status(target, ec).permissions();
        if (!ec) fs::permissions(temp, mode, ec);
        if (ec) {
            const std::string why = ec.message();
            discard();
            return "Write failed for: " + path + " (could not keep its permissions: " + why +
                   "). The file is unchanged.";
        }
    }
    fs::rename(temp, target, ec);
    if (ec) {
        // Another program holds the file open, or it is a mount point: it can still be written.
        discard();
        return writeInPlace(target, path, content);
    }
    return "";
}

/// Locate a whitespace-insensitive near-match for `needle`, so a failed edit
/// can say *why* it failed instead of just "not found".
std::string collapseWhitespace(const std::string& s) {
    std::string out;
    out.reserve(s.size());
    bool pendingSpace = false;
    for (char c : s) {
        if (c == ' ' || c == '\t' || c == '\r' || c == '\n') {
            pendingSpace = !out.empty();
            continue;
        }
        if (pendingSpace) {
            out.push_back(' ');
            pendingSpace = false;
        }
        out.push_back(c);
    }
    return out;
}

/// Diagnose changed runs of blank lines only. Never use this comparison to
/// choose a replacement site. Require a unique starting line and otherwise
/// identical text, including indentation, before suggesting line counts.
std::string blankLineHint(const std::string& text, const std::string& needle) {
    const size_t first = needle.find('\n');
    if (!first || first == std::string::npos || needle.back() == '\n' || needle.size() > 4096 ||
        text.size() > 1024 * 1024) return {};
    const auto anchor = needle.substr(0, first + 1);
    const auto start = text.find(anchor);
    if (start == std::string::npos || text.find(anchor, start + 1) != std::string::npos) return {};

    std::string hint;
    size_t i = first, j = start + first, line = 1;
    while (i < needle.size()) {
        if (j == text.size() || needle[i] != text[j]) return {};
        if (needle[i] != '\n') {
            ++i;
            ++j;
            continue;
        }
        const auto a = i, b = j;
        while (i < needle.size() && needle[i] == '\n') ++i;
        while (j < text.size() && text[j] == '\n') ++j;
        line += i - a;
        if (i - a != j - b) {
            if (hint.size() > 320) return {};
            hint += " Before line " + std::to_string(line) + " of old_string use " +
                    std::to_string(j - b) + (j - b == 1 ? " line break." : " consecutive line breaks.");
        }
    }
    return hint;
}

/// A file in the same folder whose name is within two edits of the missing one, or "".
std::string nearNamedFile(const std::string& path) {
    std::error_code ec;
    const fs::path asked = fs::u8path(path);
    const fs::path dir = asked.has_parent_path() ? asked.parent_path() : fs::path(".");
    if (fs::exists(asked, ec) || !fs::is_directory(dir, ec)) return "";
    const std::string want = gaia::detail::lowerAscii(asked.filename().u8string());
    if (want.size() < 4) return "";
    std::string best;
    size_t bestDistance = 3, seen = 0;
    for (const auto& entry : fs::directory_iterator(dir, ec)) {
        if (++seen > 2000) break;
        if (!entry.is_regular_file(ec)) continue;
        const std::string have = gaia::detail::lowerAscii(entry.path().filename().u8string());
        const size_t gap = have.size() > want.size() ? have.size() - want.size() : want.size() - have.size();
        if (gap > 2) continue;
        std::vector<size_t> row(have.size() + 1);
        for (size_t j = 0; j <= have.size(); ++j) row[j] = j;
        for (size_t i = 1; i <= want.size(); ++i) {
            size_t diagonal = row[0];
            row[0] = i;
            for (size_t j = 1; j <= have.size(); ++j) {
                const size_t above = row[j];
                row[j] = std::min({row[j] + 1, row[j - 1] + 1, diagonal + (want[i - 1] != have[j - 1])});
                diagonal = above;
            }
        }
        if (row[have.size()] < bestDistance) {
            bestDistance = row[have.size()];
            best = entry.path().generic_u8string();
        }
    }
    return best;
}

// For a file that does not exist: what its folder holds instead, so a model that guessed a name
// reads a real one rather than the same guess again.
std::string whatTheFolderHolds(const std::string& path) {
    constexpr size_t kListed = 10;
    std::error_code ec;
    const fs::path asked = fs::u8path(path);
    if (fs::exists(asked, ec)) return "";
    const fs::path dir = asked.has_parent_path() ? asked.parent_path() : fs::path(".");
    if (!fs::is_directory(dir, ec)) {
        return " It does not exist, and neither does its folder " + dir.u8string() + ".";
    }
    const std::string ext = gaia::detail::lowerAscii(asked.extension().u8string());
    std::vector<std::string> alike;
    size_t files = 0, seen = 0;
    for (fs::directory_iterator it(dir, ec), end; !ec && it != end; it.increment(ec)) {
        if (++seen > 2000) break;
        std::error_code fe;
        if (!it->is_regular_file(fe)) continue;
        const std::string name = it->path().filename().u8string();
        if (name.empty() || name[0] == '.') continue;
        ++files;
        if (!ext.empty() && gaia::detail::lowerAscii(it->path().extension().u8string()) == ext) alike.push_back(name);
    }
    std::string out = " It does not exist.";
    if (alike.empty()) {
        out += files == 0 ? " Its folder holds no files."
                          : " Its folder holds " + std::to_string(files) + (files == 1 ? " file" : " files") +
                                (ext.empty() ? "" : ", none of them " + ext) + ".";
    } else {
        std::sort(alike.begin(), alike.end());
        out += " Its folder holds " + std::to_string(alike.size()) + " " + ext + (alike.size() == 1 ? " file: " : " files: ");
        for (size_t i = 0; i < alike.size() && i < kListed; ++i) out += (i ? ", " : "") + alike[i];
        if (alike.size() > kListed) out += ", and " + std::to_string(alike.size() - kListed) + " more";
        out += ".";
    }
    return out + " Read a file that is there, or find the right name with file_search; reading this name again "
                 "will fail the same way.";
}

} // namespace

// ---------------------------------------------------------------------------
// FileStateTracker
// ---------------------------------------------------------------------------

struct FileStateTracker::Impl {
    struct Record {
        std::string hash;
        std::uint64_t size = 0;
    };
    mutable std::mutex mutex;
    std::map<std::string, Record> records;
};

FileStateTracker::Impl& FileStateTracker::impl() {
    static Impl storage;
    return storage;
}

FileStateTracker& FileStateTracker::instance() {
    static FileStateTracker tracker;
    return tracker;
}

std::string FileStateTracker::hashContent(const std::string& contents) {
    Sha256 sha;
    sha.update(contents.data(), contents.size());
    return sha.hex();
}

std::string FileStateTracker::hashFile(const std::string& path) {
    std::ifstream file(fs::u8path(path), std::ios::binary);
    if (!file.is_open()) return "";

    Sha256 sha;
    std::array<char, 64 * 1024> buffer{};
    while (file.good()) {
        file.read(buffer.data(), static_cast<std::streamsize>(buffer.size()));
        const std::streamsize got = file.gcount();
        if (got > 0) sha.update(buffer.data(), static_cast<size_t>(got));
        if (got == 0) break;
    }
    // A read that failed part way through would otherwise be recorded as the
    // hash of the whole file, and the anchor would name bytes that never were.
    if (file.bad()) return "";
    return sha.hex();
}

void FileStateTracker::recordRead(const std::string& path,
                                  const std::string& contents) {
    Impl& storage = impl();
    std::lock_guard<std::mutex> lock(storage.mutex);
    Impl::Record record;
    record.hash = hashContent(contents);
    record.size = static_cast<std::uint64_t>(contents.size());
    storage.records[trackerKey(path)] = std::move(record);
}

void FileStateTracker::recordWrite(const std::string& path,
                                   const std::string& contents) {
    recordRead(path, contents);
}

void FileStateTracker::recordHash(const std::string& path,
                                  const std::string& hash,
                                  std::uint64_t size) {
    if (hash.empty()) return;
    Impl& storage = impl();
    std::lock_guard<std::mutex> lock(storage.mutex);
    Impl::Record record;
    record.hash = hash;
    record.size = size;
    storage.records[trackerKey(path)] = std::move(record);
}

FileStateTracker::Divergence FileStateTracker::check(
        const std::string& path, const std::string& currentContents) const {
    Divergence result;

    Impl& storage = impl();
    std::unique_lock<std::mutex> lock(storage.mutex);
    auto it = storage.records.find(trackerKey(path));
    if (it == storage.records.end()) return result;
    const auto recordedHash = it->second.hash;
    result.sizeAtRead = it->second.size;
    lock.unlock();

    const std::string hashNow = hashContent(currentContents);
    result.hashAtRead = shortHash(recordedHash);
    result.hashNow = shortHash(hashNow);
    result.sizeNow = static_cast<std::uint64_t>(currentContents.size());

    if (hashNow == recordedHash) return result;
    auto* turn = FileChangeScope::current();
    if (turn && turn->shellRewrote(path, recordedHash, hashNow)) return result;

    result.diverged = true;
    result.reason = "content hash at read " + result.hashAtRead +
                    ", on disk now " + result.hashNow + " (" +
                    std::to_string(result.sizeAtRead) + " -> " +
                    std::to_string(result.sizeNow) + " bytes)";
    return result;
}

FileStateTracker::Divergence FileStateTracker::checkFile(
        const std::string& path) const {
    Divergence result;

    // Look the record up first: with nothing to compare against there is no
    // reason to touch the file at all.
    std::string recordedHash;
    std::uint64_t recordedSize = 0;
    {
        Impl& storage = impl();
        std::lock_guard<std::mutex> lock(storage.mutex);
        auto it = storage.records.find(trackerKey(path));
        if (it == storage.records.end()) return result;
        recordedHash = it->second.hash;
        recordedSize = it->second.size;
    }

    result.hashAtRead = shortHash(recordedHash);
    result.sizeAtRead = recordedSize;

    // Streamed, so checking a multi-gigabyte file costs bounded memory.
    const std::string hashNow = hashFile(path);
    if (hashNow.empty()) {
        result.diverged = true;
        result.reason = "the file was readable at hash " + result.hashAtRead +
                        " but can no longer be read (deleted, renamed, or "
                        "permissions changed)";
        return result;
    }

    std::error_code ec;
    const auto sizeNow = fs::file_size(fs::u8path(path), ec);
    result.sizeNow = ec ? 0 : static_cast<std::uint64_t>(sizeNow);
    result.hashNow = shortHash(hashNow);

    if (hashNow == recordedHash) return result;
    auto* turn = FileChangeScope::current();
    if (turn && turn->shellRewrote(path, recordedHash, hashNow)) return result;

    result.diverged = true;
    result.reason = "content hash at read " + result.hashAtRead +
                    ", on disk now " + result.hashNow + " (" +
                    std::to_string(result.sizeAtRead) + " -> " +
                    std::to_string(result.sizeNow) + " bytes)";
    return result;
}

bool FileStateTracker::hasRecord(const std::string& path) const {
    Impl& storage = impl();
    std::lock_guard<std::mutex> lock(storage.mutex);
    return storage.records.count(trackerKey(path)) > 0;
}

void FileStateTracker::forget(const std::string& path) {
    Impl& storage = impl();
    std::lock_guard<std::mutex> lock(storage.mutex);
    storage.records.erase(trackerKey(path));
}

void FileStateTracker::clear() {
    Impl& storage = impl();
    std::lock_guard<std::mutex> lock(storage.mutex);
    storage.records.clear();
}

size_t FileStateTracker::size() const {
    Impl& storage = impl();
    std::lock_guard<std::mutex> lock(storage.mutex);
    return storage.records.size();
}

namespace {

/// Build the rejection payload for a diverged file. Shared by write and edit
/// so the model sees one recovery instruction, not two phrasings of it.
json staleRejection(const std::string& path,
                    const std::string& operation,
                    const FileStateTracker::Divergence& divergence) {
    return json{
        {"error", operation + " rejected: " + path +
                      " changed on disk after it was read — " +
                      divergence.reason +
                      ". Nothing was written. Re-read the file with file_read "
                      "and reissue the change against the current contents."},
        {"stale", true},
        {"path", path},
        {"hash_at_read", divergence.hashAtRead},
        {"hash_now", divergence.hashNow},
    };
}

/// 1-based line number of a character offset.
int lineOfOffset(const std::string& content, std::string::size_type offset) {
    return 1 + static_cast<int>(
                   std::count(content.begin(),
                              content.begin() + static_cast<std::ptrdiff_t>(offset),
                              '\n'));
}

/// Every offset at which `needle` occurs, non-overlapping.
std::vector<std::string::size_type> matchOffsets(const std::string& content,
                                                 const std::string& needle) {
    std::vector<std::string::size_type> offsets;
    if (needle.empty()) return offsets;
    for (std::string::size_type pos = content.find(needle); pos != std::string::npos;
         pos = content.find(needle, pos + needle.size())) {
        offsets.push_back(pos);
    }
    return offsets;
}

/// Line the caller was most likely aiming at: the first non-blank line of
/// `oldStr`, matched ignoring indentation — a wrong indent is the commonest
/// reason a match fails, and the excerpt is useless if it lands on line 1 of a
/// thousand-line file. Falls back to the top when nothing resembles it.
int anchorLineFor(const std::string& content, const std::string& oldStr) {
    std::istringstream probeStream(oldStr);
    std::string line;
    std::string probe;
    while (std::getline(probeStream, line)) {
        const auto first = line.find_first_not_of(" \t\r");
        if (first == std::string::npos) continue;
        const auto last = line.find_last_not_of(" \t\r");
        probe = line.substr(first, last - first + 1);
        break;
    }
    if (probe.empty()) return 1;

    const auto pos = content.find(probe);
    return pos == std::string::npos ? 1 : lineOfOffset(content, pos);
}

/// Lines around `centerLine` (1-based), so a rejected edit hands back the
/// current text instead of costing the model a second read to find it.
json excerptAround(const std::string& content, int centerLine) {
    constexpr int kRadius = 12;
    constexpr std::size_t kMaxChars = 4000;

    std::vector<std::string> lines;
    std::string line;
    std::istringstream stream(content);
    while (std::getline(stream, line)) lines.push_back(line);

    const int total = static_cast<int>(lines.size());
    const int start = std::max(1, centerLine - kRadius);
    const int end = std::min(total, centerLine + kRadius);

    std::string excerpt;
    for (int i = start; i <= end; ++i) {
        if (!excerpt.empty()) excerpt += "\n";
        excerpt += lines[static_cast<std::size_t>(i - 1)];
    }
    const bool truncated = excerpt.size() > kMaxChars;
    if (truncated) excerpt.resize(kMaxChars);

    return json{
        {"current_content", excerpt},
        {"current_content_start_line", start},
        {"current_content_end_line", end},
        {"current_content_total_lines", total},
        {"current_content_truncated", truncated},
    };
}

} // namespace

namespace {
thread_local std::function<void()>* t_folderRelease = nullptr;
}  // namespace

static void saveNewFile(const std::string& path, const std::string& bytes, const std::string& tool) {
    const bool download = tool == "download_file";
    std::string leftover;
    const auto error = recordedWrite(path, tool, bytes, [&]() -> std::string {
        const auto target = fs::u8path(path);
        if (target.has_parent_path()) fs::create_directories(target.parent_path());
        const auto temp = target.parent_path() / ((download ? ".gaia-download-" : ".gaia-write-") + secureRandomHex(32));
#ifdef _WIN32
        auto* out = _wfopen(temp.c_str(), L"wbx");
#else
        auto* out = std::fopen(temp.c_str(), "wbx");
#endif
        if (!out) return (download ? "Cannot create a temporary download beside " : "Cannot create a temporary file beside ") + path;
        const auto n = std::fwrite(bytes.data(), 1, bytes.size(), out);
        const auto closed = std::fclose(out);
        std::error_code ec;
        if (n != bytes.size() || closed != 0) {
            fs::remove(temp, ec);
            return download ? "Cannot finish writing the download" : "Cannot finish writing " + path;
        }
        // A destination created while the transfer was running wins, including a dangling symlink.
        fs::create_hard_link(temp, target, ec);
        std::error_code cleanup;
        fs::remove(temp, cleanup);
        if (ec) return "Cannot publish " + path + ": " + ec.message();
        if (cleanup) {
            // The target exists now. Its undo record must survive a cleanup error.
            leftover = temp.u8string();
        }
        return {};
    });
    if (!error.empty()) throw std::runtime_error(error);
    if (!leftover.empty()) {
        throw std::runtime_error(std::string(download ? "Download" : "File") +
                                 " written but cannot remove temporary file: " + leftover);
    }
}

void saveDownload(const std::string& path, const std::string& bytes) {
    saveNewFile(path, bytes, "download_file");
}

WorkingFolderHandoff::WorkingFolderHandoff(std::function<void()> release)
    : release_(std::move(release)), previous_(t_folderRelease) {
    t_folderRelease = &release_;
}

WorkingFolderHandoff::~WorkingFolderHandoff() { t_folderRelease = previous_; }

void WorkingFolderHandoff::release() {
    if (!t_folderRelease || !*t_folderRelease) return;
    const std::function<void()> once = std::move(*t_folderRelease);
    *t_folderRelease = nullptr;
    once();
}

// ---------------------------------------------------------------------------
// registerAll
// ---------------------------------------------------------------------------

void FileIOTools::registerAll(ToolRegistry& registry) {
    registry.registerTool(fileRead());
    registry.registerTool(fileWrite());
    registry.registerTool(fileEdit());
    registry.registerTool(fileSearch());
}

// ---------------------------------------------------------------------------
// fileRead
// ---------------------------------------------------------------------------

ToolInfo FileIOTools::fileRead() { return fileRead({}); }

ToolInfo FileIOTools::fileRead(std::function<std::string(const std::string&)> otherReader) {
    ToolInfo info;
    info.name = "file_read";
    info.shortDescription =
        "Read a file or line range. Later edits and writes refuse a file changed since this "
        "read.";
    info.description =
        "Read a file, or only some of its lines. file_write and file_edit refuse "
        "to touch a file that changed after this read.";
    info.policy = ToolPolicy::ALLOW;
    info.parameters = {
        {"path", ToolParamType::STRING, /*required=*/true,
         "File to read"},
        {"start_line", ToolParamType::INTEGER, /*required=*/false,
         "First line to read, counted from 1"},
        {"end_line", ToolParamType::INTEGER, /*required=*/false,
         "Last line to read, included"},
        {"metadata", ToolParamType::BOOLEAN, false,
         "Instead of the text, return size, dates, type, a preview and any table, log, image or PDF details"},
    };
    info.callback = [otherReader = std::move(otherReader)](const json& args) { return doFileRead(args, otherReader); };
    return info;
}

/// UTF-16 text as UTF-8; the byte order comes from the mark, else from which bytes are NUL.
std::string utf16ToUtf8(const std::string& raw) {
    const auto byte = [&raw](size_t i) { return static_cast<unsigned char>(raw[i]); };
    size_t at = 0;
    bool little = true;
    if (raw.size() >= 2 && byte(0) == 0xFF && byte(1) == 0xFE) at = 2;
    else if (raw.size() >= 2 && byte(0) == 0xFE && byte(1) == 0xFF) { at = 2; little = false; }
    else {
        size_t evenNul = 0, oddNul = 0;
        for (size_t i = 0; i < raw.size() && i < 4096; ++i) (i % 2 ? oddNul : evenNul) += raw[i] == '\0';
        little = oddNul >= evenNul;
    }
    auto unit = [&](size_t i) -> std::uint32_t {
        return little ? byte(i) | (byte(i + 1) << 8) : (byte(i) << 8) | byte(i + 1);
    };
    std::string out;
    for (; at + 1 < raw.size(); at += 2) {
        std::uint32_t cp = unit(at);
        if (cp >= 0xD800 && cp < 0xDC00 && at + 3 < raw.size()) {
            const std::uint32_t low = unit(at + 2);
            if (low >= 0xDC00 && low < 0xE000) {
                cp = 0x10000 + ((cp - 0xD800) << 10) + (low - 0xDC00);
                at += 2;
            }
        }
        if (cp >= 0xD800 && cp < 0xE000) cp = 0xFFFD;  // half of a pair on its own
        detail::appendUtf8(out, cp);
    }
    return out;
}

/// Windows-1252 bytes 0x80-0x9F as code points; 0x81, 0x8D, 0x8F, 0x90 and 0x9D are undefined.
static const std::uint16_t kHigh[32] = {0x20AC, 0x0081, 0x201A, 0x0192, 0x201E, 0x2026, 0x2020, 0x2021,
                                        0x02C6, 0x2030, 0x0160, 0x2039, 0x0152, 0x008D, 0x017D, 0x008F,
                                        0x0090, 0x2018, 0x2019, 0x201C, 0x201D, 0x2022, 0x2013, 0x2014,
                                        0x02DC, 0x2122, 0x0161, 0x203A, 0x0153, 0x009D, 0x017E, 0x0178};

static void appendWindows1252(std::string& out, unsigned char c) {
    const std::uint32_t cp = c < 0xA0 ? kHigh[c - 0x80] : c;
    if (cp < 0x800) {
        out.push_back(static_cast<char>(0xC0 | (cp >> 6)));
    } else {
        out.push_back(static_cast<char>(0xE0 | (cp >> 12)));
        out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
    }
    out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
}

/// Whether legacy bytes read as Western Windows-1252 text: no undefined byte, and most non-ASCII
/// bytes are an accent inside an ASCII word or a currency sign by a digit. Cyrillic and Greek
/// letters run together instead, and would decode to gibberish.
static bool looksLikeWindows1252(const std::string& sample) {
    const auto byte = [&sample](size_t i) { return static_cast<unsigned char>(sample[i]); };
    const auto asciiLetter = [](unsigned char c) { return c < 0x80 && std::isalpha(c); };
    const auto digit = [](unsigned char c) { return c >= '0' && c <= '9'; };
    size_t high = 0, glued = 0;
    for (size_t i = 0; i < sample.size(); ++i) {
        const unsigned char c = byte(i);
        if (c < 0x80) continue;
        if (c == 0x81 || c == 0x8D || c == 0x8F || c == 0x90 || c == 0x9D) return false;
        ++high;
        const unsigned char before = i > 0 ? byte(i - 1) : ' ';
        const unsigned char after = i + 1 < sample.size() ? byte(i + 1) : ' ';
        const bool currency = c == 0x80 || c == 0xA2 || c == 0xA3 || c == 0xA4 || c == 0xA5;
        if (asciiLetter(before) || asciiLetter(after) || (currency && (digit(before) || digit(after)))) ++glued;
    }
    return glued > 0 && glued * 2 >= high;
}

static std::string windows1252ToUtf8(const std::string& text) {
    std::string out;
    out.reserve(text.size() + text.size() / 4);
    for (const char ch : text) {
        const unsigned char c = static_cast<unsigned char>(ch);
        if (c < 0x80) out.push_back(ch);
        else appendWindows1252(out, c);
    }
    return out;
}

std::string decodeLegacyText(const std::string& raw) {
    const std::string head = raw.substr(0, 8192);
    const TextKind kind = textKind(head);
    if (kind == TextKind::Utf16) return utf16ToUtf8(raw);
    if (kind == TextKind::LegacyEncoding && looksLikeWindows1252(head)) return windows1252ToUtf8(raw);
    return raw;
}

size_t repairLegacyBytes(std::string& text) {
    std::string out;
    size_t repaired = 0;
    for (size_t i = 0; i < text.size();) {
        const unsigned char c = static_cast<unsigned char>(text[i]);
        const size_t len = c < 0x80 ? 1 : (c >> 5) == 0x6 ? 2 : (c >> 4) == 0xE ? 3 : (c >> 3) == 0x1E ? 4 : 0;
        bool ok = len > 0;
        for (size_t k = 1; ok && k < len; ++k) {
            ok = i + k < text.size() && (static_cast<unsigned char>(text[i + k]) & 0xC0) == 0x80;
        }
        if (ok) {
            out.append(text, i, len);
            i += len;
            continue;
        }
        appendWindows1252(out, c);
        ++repaired;
        ++i;
    }
    if (repaired) text.swap(out);
    return repaired;
}

// Preserve legacy text when changing ASCII. Never mix new UTF-8 bytes into it.
std::string encodingChangeReason(const std::string& path, const std::string& current,
                                 const std::string& added, const std::string& tool) {
    if (std::none_of(added.begin(), added.end(), [](char c) { return c & 0x80; })) return "";
    std::string probe = current;
    if (repairLegacyBytes(probe) == 0) return "";
    return path + " is text in a legacy encoding (for example Windows-1252), not UTF-8, so " + tool +
           " can't add non-ASCII text to it. Edit it with a program that names the encoding, "
           "for example Python's open(path, encoding='cp1252').";
}

// How a CSV column writes its amounts and dates: `_decimal_style` and `_numeric_date_order` in
// src/gaia/agents/tools/file_tools.py. tests/fixtures/csv_locale_cases.json runs against both.
namespace {
enum class DecimalStyle { None, Point, Comma, Mixed, MostlyComma, Unclear };
enum class DateOrder { None, DayFirst, MonthFirst, MonthAssumed, Mixed };

/// An amount without currency and percent signs, every kind of space as ' '.
std::string amountText(const std::string& raw) {
    std::string out;
    for (size_t i = 0; i < raw.size();) {
        const auto at = [&](std::string_view s) { return raw.compare(i, s.size(), s) == 0; };
        if (raw[i] == '$' || raw[i] == '%') {
            ++i;
        } else if (at("\xC2\xA3") || at("\xC2\xA0")) {  // pound sign, no-break space
            if (at("\xC2\xA0")) out.push_back(' ');
            i += 2;
        } else if (at("\xE2\x82\xAC")) {  // euro sign
            i += 3;
        } else if (at("\xE2\x80\xAF") || (at("\xE2\x80") && i + 2 < raw.size() &&
                                          static_cast<unsigned char>(raw[i + 2]) <= 0x8A)) {  // thin spaces
            out.push_back(' ');
            i += 3;
        } else {
            out.push_back(raw[i++]);
        }
    }
    return gaia::detail::trimAllSpace(out);
}

struct NumberShape {
    enum Kind { Other, CommaDecimal, PointDecimal, CommaThousands, Either, Invalid };
    Kind kind = Other;
    bool weakComma = false;       // "12,5" may be a slip in a column of "45,000"
    bool zeroLed = false;         // "0,750" can't be thousands
    bool readsWithComma = false;  // a number when the column uses decimal commas
};

/// What the separators in one amount (from amountText) prove.
NumberShape numberShape(const std::string& text) {
    NumberShape shape;
    const size_t from = text.find_first_not_of("()+- ");
    if (from == std::string::npos) return shape;
    // A rejected cell must not decide how to read the rest of the column.
    const size_t sign = text.find_first_of("+-");
    if (sign < from && text.find_first_of("+-", sign + 1) < from) return {NumberShape::Invalid};
    const std::string digits = text.substr(from, text.find_last_not_of("()+- ") - from + 1);
    std::string marks;            // the separators, in order
    std::vector<size_t> runs{0};  // how many digits stand around them
    for (char c : digits) {
        if (c >= '0' && c <= '9') {
            ++runs.back();
        } else if (c == '.' || c == ',' || c == ' ') {
            marks.push_back(c);
            runs.push_back(0);
        } else {
            return shape;
        }
    }
    const size_t n = marks.size(), last = runs.back();
    const size_t commas = static_cast<size_t>(std::count(marks.begin(), marks.end(), ','));
    // The first `count` separators group thousands: "1.234.567".
    const auto thousands = [&runs](size_t count) {
        if (runs[0] < 1 || runs[0] > 3) return false;
        for (size_t i = 1; i <= count; ++i) {
            if (runs[i] != 3) return false;
        }
        return true;
    };
    const bool commaEnds = commas == 1 && marks.back() == ',' && last > 0;
    const size_t grouping = commaEnds ? n - 1 : n;
    shape.readsWithComma = (commas == 0 || commaEnds) && (grouping == 0 || thousands(grouping));
    if (n == 0) return shape;

    if (n > 1 && commaEnds && shape.readsWithComma) {
        // The thousands groups can mix dots and spaces: "1.234 567,89".
        shape.kind = NumberShape::CommaDecimal;
        return shape;
    }
    if (marks.find(' ') != std::string::npos) {
        // In a decimal-comma column "1 234.567" can also be a grouped integer.
        if (shape.readsWithComma) return shape;
        // Spaces must group thousands. Allow a decimal point, including
        // the bare point in Excel's "1 234.", but never turn "10 20" into 1020.
        const bool point = marks.back() == '.';
        const size_t groups = point ? n - 1 : n;
        if (!thousands(groups) || marks.find_first_not_of(' ') < groups) return {NumberShape::Invalid};
        if (point) shape.kind = NumberShape::PointDecimal;
        return shape;
    }
    if (n == 1) {
        const bool comma = marks[0] == ',';
        const bool zeros = runs[0] > 0 && digits.find_first_not_of('0') >= runs[0];
        if (last > 0 && (last != 3 || runs[0] > 3 || zeros)) {
            shape.kind = comma ? NumberShape::CommaDecimal : NumberShape::PointDecimal;
            shape.weakComma = comma && runs[0] >= 1 && runs[0] <= 3 && digits[0] != '0';
            shape.zeroLed = comma && zeros && last == 3;
        } else if (last == 3 && runs[0] > 0) {
            if (comma) shape.kind = NumberShape::CommaThousands;
            else if (digits[0] != '0') shape.kind = NumberShape::Either;
        }
        return shape;
    }
    if (commas == 0) {
        if (thousands(n)) {
            // Even in a decimal-comma column, 192.168.100.200 is an address.
            // A group over 255 rules out an address, as in 123.256.100.200.
            if (n == 3) {
                bool address = true;
                size_t at = 0;
                for (size_t width : runs) {
                    if (width == 3 && digits.compare(at, width, "255") > 0) address = false;
                    at += width + 1;
                }
                // A rounded amount like 1.200.000.000 ends in three zeros.
                // Keep padded addresses such as 0.000.000.000 out of sums.
                const bool roundAmount = digits[0] != '0' && detail::endsWith(digits, ".000");
                if (address && !roundAmount) return {};
            }
            shape.kind = NumberShape::CommaDecimal;
        }
        return shape;
    }
    if (commaEnds) return shape;
    const bool pointEnds = marks.back() == '.';
    if (commas != (pointEnds ? n - 1 : n)) return shape;
    bool indian = commas >= 2 && (runs[0] == 1 || runs[0] == 2) && runs[commas] == 3;  // "12,34,567"
    for (size_t i = 1; indian && i < commas; ++i) indian = runs[i] == 2;
    if (indian || (thousands(commas) && (pointEnds || commas >= 2))) shape.kind = NumberShape::PointDecimal;
    return shape;
}

DecimalStyle decimalStyle(const std::vector<std::vector<std::string>>& data, size_t c,
                          const std::vector<std::string>& footer) {
    size_t comma = 0, point = 0, thousands = 0;
    bool provenComma = false, zeroLed = false, either = false;
    for (const auto& row : data) {
        if (c >= row.size()) continue;
        const NumberShape shape = numberShape(amountText(row[c]));
        if (shape.kind == NumberShape::CommaDecimal) {
            ++comma;
            provenComma = provenComma || !shape.weakComma;
            zeroLed = zeroLed || shape.zeroLed;
        }
        point += shape.kind == NumberShape::PointDecimal;
        thousands += shape.kind == NumberShape::CommaThousands;
        either = either || shape.kind == NumberShape::Either;
    }
    if (comma && (point || (thousands && !provenComma))) {
        // "45,000" counts for the decimal point unless a cell like "0,750" is there.
        return comma > point + (zeroLed ? 0 : thousands) ? DecimalStyle::MostlyComma : DecimalStyle::Mixed;
    }
    if (comma) return DecimalStyle::Comma;
    if (point) return DecimalStyle::Point;
    // "1.234" and "2.345" alone are ambiguous. A matching total of
    // "3.579,00" establishes that the dots are thousands separators.
    if (either && c < footer.size() && numberShape(amountText(footer[c])).kind == NumberShape::CommaDecimal) {
        return DecimalStyle::Comma;
    }
    return either ? DecimalStyle::Unclear : DecimalStyle::None;
}

/// Which reading was used, where the column alone doesn't make it obvious.
std::string decimalNote(DecimalStyle style) {
    const std::string perCell = "Each cell was read by its own style, and ones that fit both ('1.234', '1,234') with a ";
    switch (style) {
        case DecimalStyle::Comma: return "; read with a decimal comma, so '1.234,50' is 1234.50";
        case DecimalStyle::Mixed:
            return "; mixed decimal commas and decimal points. " + perCell +
                   "decimal point. Tell the user to check them";
        case DecimalStyle::MostlyComma:
            return "; mixed decimal commas and decimal points, mostly commas. " + perCell +
                   "decimal comma. Tell the user to check them";
        case DecimalStyle::Unclear:
            return "; read with a decimal point, so '1.234' is 1.234. Nothing in the column rules out 1234. "
                   "Tell the user which reading was used";
        case DecimalStyle::None:
        case DecimalStyle::Point: break;
    }
    return "";
}

bool readNumber(const std::string& raw, bool decimalComma, double& value) {
    std::string text = amountText(raw);
    const NumberShape shape = numberShape(text);
    if (shape.kind == NumberShape::Invalid) return false;
    const auto drop = [&text](char c) { text.erase(std::remove(text.begin(), text.end(), c), text.end()); };
    if (shape.kind == NumberShape::PointDecimal || (shape.kind == NumberShape::CommaThousands && !decimalComma)) {
        drop(',');
    } else if (shape.readsWithComma && (decimalComma || shape.kind == NumberShape::CommaDecimal)) {
        drop('.');
        std::replace(text.begin(), text.end(), ',', '.');
    }
    // A comma left here is malformed: "1,2,3" is not 123.
    const bool negative = text.find('(') != std::string::npos;
    for (char c : {'(', ')', ' '}) drop(c);
    if (text.empty()) return false;
    char* end = nullptr;
    value = std::strtod(text.c_str(), &end);
    if (end != text.c_str() + text.size() || !std::isfinite(value)) return false;
    if (negative) value = -value;
    return true;
}

// "Suma" and "Totale" can also be shop names. Only skip a closing line if its
// numbers agree with the preceding data in the same column and number format.
bool matchesTotals(const std::vector<std::vector<std::string>>& data, const std::vector<std::string>& row) {
    if (data.size() < 2) return false;
    bool matched = false;
    for (size_t c = 1; c < row.size(); ++c) {
        if (detail::trimAllSpace(row[c]).empty()) continue;
        const auto style = decimalStyle(data, c, row);
        const bool comma = style == DecimalStyle::Comma || style == DecimalStyle::MostlyComma;
        double total = 0, sum = 0, magnitude = 0;
        if (!readNumber(row[c], comma, total)) return false;
        for (const auto& record : data) {
            double amount = 0;
            if (c >= record.size() || !readNumber(record[c], comma, amount)) return false;
            sum += amount;
            magnitude += std::abs(amount);
        }
        // Allow for rounding during accumulation, including near zero,
        // without ever rounding away even a cent on a large amount.
        const double error = magnitude * std::numeric_limits<double>::epsilon() * (data.size() + 1);
        if (!std::isfinite(sum) || std::abs(sum - total) > std::min(0.0001, error)) return false;
        matched = true;
    }
    return matched;
}

/// "10.02.2026" or "3/2/2026": the day or the month comes first.
struct NumericDate {
    int a = 0, b = 0;
    int year = 0;  // -1 when it has two digits
    char mark = 0;

    /// "YYYY-MM", or "" when there is no such day. An ISO month is
    /// already known, so never swap it with the day to make the date fit.
    static std::string calendarMonth(int year, int m, int day) {
        static constexpr int kDays[] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
        if (m < 1 || m > 12 || day < 1 || year < 1) return "";
        const bool leap = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
        if (day > kDays[m - 1] + (m == 2 && leap ? 1 : 0)) return "";
        char buf[32];
        std::snprintf(buf, sizeof(buf), "%04d-%02d", year, m);
        return buf;
    }

    std::string month(bool dayFirst) const {
        const bool dayLeads = a > 12 || (dayFirst && b <= 12);
        return dayLeads ? calendarMonth(year, b, a) : calendarMonth(year, a, b);
    }
};

bool weekdayLabel(std::string_view text) {
    if (text.size() < 3 || text.size() > 12) return false;
    if (text.front() == '(' && text.back() == ')') text = text.substr(1, text.size() - 2);
    if (text.back() == '.') text.remove_suffix(1);
    const auto label = detail::lowerAscii(std::string(text));
    for (std::string_view day : {"monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"}) {
        if (day == label || day.substr(0, 3) == label) return true;
    }
    return false;
}

// A malformed clock must not establish a date order for the other rows.
// Read only the local time and offset ranges. Never shift the day to UTC.
bool validTimeSuffix(std::string_view value, size_t at) {
    if (at == value.size()) return true;
    // A named zone can follow the offset, e.g. +01:00[Europe/Berlin].
    if (value.back() == ']') {
        const auto open = value.rfind('[');
        if (open == std::string_view::npos || open <= at || open + 2 >= value.size()) return false;
        const auto zone = value.substr(open + 1, value.size() - open - 2);
        if (zone.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_./+-") !=
            std::string_view::npos) return false;
        value = value.substr(0, open);
    }
    const auto take = [&](std::string_view token) {
        if (value.compare(at, token.size(), token) != 0) return false;
        at += token.size();
        return true;
    };
    const auto space = [&] { return take(" ") || take("\xC2\xA0") || take("\xE2\x80\xAF"); };
    const auto digit = [&] { return at < value.size() && value[at] >= '0' && value[at] <= '9'; };
    const auto pair = [&] {
        if (!digit()) return -1;
        const int tens = value[at++] - '0';
        return digit() ? tens * 10 + value[at++] - '0' : -1;
    };
    const bool isoTime = take("T") || take("t");
    if (!isoTime && !space() && !take(",")) return false;
    while (space()) {}
    // A weekday can stand alone or accompany a clock. Check the clock either way.
    if (!isoTime && !digit()) {
        const auto end = value.find_first_of(" ,", at);
        if (!weekdayLabel(value.substr(at, end - at))) return false;
        if (end == std::string_view::npos) return true;
        at = end;
        take(",");
        while (space()) {}
    } else {
        const auto last = value.rfind(' ');
        if (last != std::string_view::npos && last > at && weekdayLabel(value.substr(last + 1))) {
            value = value.substr(0, last);
            if (value.back() == ',') value.remove_suffix(1);
        }
    }
    if (!digit()) return false;
    int hour = value[at++] - '0';
    if (digit()) hour = hour * 10 + value[at++] - '0';
    if (hour > 24) return false;

    const bool dotted = take(".");
    const bool separated = dotted || take(":");
    bool hourMark = false;
    if (!separated) {
        while (space()) {}
        hourMark = take("h") || take("H");
        if (hourMark && at < value.size() && !digit() && !space()) return false;
        while (space()) {}
    }
    const bool minutesGiven = separated || (hourMark && digit());
    // 24:00 denotes the end of the written day. No smaller unit may be nonzero.
    const int minute = minutesGiven ? pair() : 0;
    if (minute < 0 || minute > 59 || (hour == 24 && (!minutesGiven || minute))) return false;
    if (minutesGiven && (take(":") || (dotted && take(".")))) {
        const int second = pair();
        if (second < 0 || second > 59 || (hour == 24 && second)) return false;
        if (take(".") || take(",")) {
            if (!digit()) return false;
            while (digit()) {
                if (hour == 24 && value[at] != '0') return false;
                ++at;
            }
        }
    }
    while (space()) {}
    // Without minutes an explicit hour marker distinguishes "1 PM" from a stray number.
    const auto marker = detail::lowerAscii(std::string(value.substr(at, 3)));
    if (marker == "uhr") {
        if (hourMark && !minutesGiven) return false;
        at += 3;
    } else if (marker == "a.m" || marker == "p.m" || marker.substr(0, 2) == "am" || marker.substr(0, 2) == "pm") {
        if ((hourMark && !minutesGiven) || hour < 1 || hour > 12) return false;
        at += marker[1] == '.' ? 3 : 2;
        take(".");
    } else if (!minutesGiven && !hourMark) {
        return false;
    }
    while (space()) {}
    if (at == value.size()) return true;
    if (!take("+") && !take("-")) {
        // A local zone abbreviation such as CET or CEST doesn't change the date.
        if (at + 1 == value.size()) return value[at] == 'Z' || value[at] == 'z';
        if (value.size() - at < 3 || value.size() - at > 5) return false;
        const auto zone = detail::lowerAscii(std::string(value.substr(at)));
        return zone == "utc" || zone == "gmt" ||
               std::all_of(value.begin() + at, value.end(), [](char c) { return c >= 'A' && c <= 'Z'; });
    }
    const int offset = pair();
    if (offset < 0 || offset > 23) return false;
    if (at == value.size()) return true;
    take(":");
    const int minutes = pair();
    return minutes >= 0 && minutes < 60 && at == value.size();
}

bool numericDate(const std::string& cell, NumericDate& date) {
    size_t at = 0, width = 0;
    const auto number = [&](int& out) {
        out = 0;
        for (width = 0; width < 5 && at < cell.size() && cell[at] >= '0' && cell[at] <= '9'; ++width) {
            out = out * 10 + (cell[at++] - '0');
        }
        return width > 0;
    };
    if (!number(date.a) || width > 2 || at >= cell.size()) return false;
    date.mark = cell[at++];
    if (date.mark != '.' && date.mark != '/' && date.mark != '-') return false;
    if (!number(date.b) || width > 2 || at >= cell.size() || cell[at++] != date.mark) return false;
    if (!number(date.year) || (width != 2 && width != 4)) return false;
    if (!validTimeSuffix(cell, at)) return false;
    if (width == 2) date.year = -1;
    return width == 2 || (date.a <= 31 && date.b <= 31);
}

/// A part from 13 to 31 can only be the day. Without one, dotted dates are day-first and the others month-first.
/// None when a year has two digits: "26-01-15", "13.02.26" and part codes look alike, so the column stays as written.
DateOrder dateOrder(const std::vector<std::vector<std::string>>& data, size_t c) {
    DateOrder order = DateOrder::None;
    bool monthProven = false, dayProven = false;
    for (const auto& row : data) {
        NumericDate date;
        if (c >= row.size() || !numericDate(gaia::detail::trimAllSpace(row[c]), date)) continue;
        if (date.year < 0) return DateOrder::None;
        // A date that doesn't exist must not move other rows into a different month.
        if (date.b > 12) {
            monthProven = monthProven || !date.month(false).empty();
        } else if (date.a > 12 || date.mark == '.') {
            if (date.month(true).empty()) continue;
            order = DateOrder::DayFirst;
            dayProven = dayProven || date.a > 12;
        } else if (order == DateOrder::None && !date.month(false).empty()) {
            order = DateOrder::MonthAssumed;
        }
    }
    if (monthProven) return dayProven ? DateOrder::Mixed : DateOrder::MonthFirst;
    return order;
}

// Joined headings such as ClientIP must not hide a charge labelled Tip.
bool addressColumn(std::string_view name) {
    name.remove_prefix(name.find_last_of(" \t\r\n_.-") + 1);
    if (name == "address" || name == "host" || name == "subnet") return true;
    if (detail::endsWith(name, "address")) name.remove_suffix(7);
    if (detail::endsWith(name, "ipv4")) name.remove_suffix(4);
    else if (detail::endsWith(name, "ip")) name.remove_suffix(2);
    else return false;
    return name.empty() || name == "client" || name == "server" || name == "source" || name == "destination" ||
           name == "src" || name == "dst" || name == "local" || name == "remote" || name == "host";
}

std::string dateNote(DateOrder order) {
    switch (order) {
        case DateOrder::DayFirst: return " (dates read day first)";
        case DateOrder::MonthFirst: return " (dates read month first)";
        case DateOrder::MonthAssumed:
            return " (dates read month first. Nothing in the column rules out day first. "
                   "Tell the user which reading was used)";
        case DateOrder::Mixed:
            return " (mixed day-first and month-first dates. Each date was read by its own order, and ones that fit "
                   "both ('01.02.2026') month first. Tell the user to check them)";
        case DateOrder::None: break;
    }
    return "";
}
}  // namespace

/// Totals a small model otherwise adds up wrongly: each numeric column, split by each
/// short label column and by month.
static std::string tableSummary(const std::vector<std::string>& names,
                                const std::vector<std::vector<std::string>>& data,
                                const std::vector<std::string>& footer) {
    if (data.size() < 2 || names.size() < 2 || names.size() > 12) return "";
    auto month = [](const std::string& raw, DateOrder order) -> std::string {
        const std::string v = gaia::detail::trimAllSpace(raw);
        NumericDate date;
        if (numericDate(v, date)) return order == DateOrder::None ? "" : date.month(order == DateOrder::DayFirst);
        if (v.size() < 10 || (v[4] != '-' && v[4] != '/') || v[7] != v[4] || !validTimeSuffix(v, 10)) return "";
        const auto digits = [&v](size_t from, size_t count) {
            int value = 0;
            for (size_t i = from; i < from + count; ++i) {
                if (v[i] < '0' || v[i] > '9') return -1;
                value = value * 10 + (v[i] - '0');
            }
            return value;
        };
        return NumericDate::calendarMonth(digits(0, 4), digits(5, 2), digits(8, 2));
    };

    enum class Kind { Other, Number, Label, Month };
    struct Column {
        Kind kind{};  // Other
        bool whole = true;
        size_t notNumbers = 0;
        DecimalStyle style = DecimalStyle::None;
        bool decimalComma = false;
        DateOrder order = DateOrder::None;
        std::vector<std::string> keys;         // per row; empty when the cell is
        std::map<std::string, std::string> shown;  // key -> first spelling seen
    };
    std::vector<Column> cols(names.size());
    for (size_t c = 0; c < names.size(); ++c) {
        size_t filled = 0, numeric = 0, dated = 0;
        bool shortText = true;
        // The same dotted value can be a round amount or a padded network address.
        const auto header = gaia::detail::trimAllSpace(names[c]);
        const auto name = gaia::detail::lowerAscii(header);
        const bool address = addressColumn(name);
        Column& col = cols[c];
        col.style = decimalStyle(data, c, footer);
        col.decimalComma = col.style == DecimalStyle::Comma || col.style == DecimalStyle::MostlyComma;
        col.order = dateOrder(data, c);
        for (const auto& row : data) {
            const std::string cell = c < row.size() ? gaia::detail::trimAllSpace(row[c]) : "";
            std::string key = gaia::detail::lowerAscii(cell);
            if (!cell.empty()) {
                ++filled;
                double v = 0;
                if (!address && readNumber(cell, col.decimalComma, v)) {
                    ++numeric;
                    if (v != std::floor(v)) col.whole = false;
                }
                const std::string m = month(cell, col.order);
                if (!m.empty()) {
                    ++dated;
                    key = m;
                }
                if (m.empty() && cell.size() > 30) shortText = false;
                col.shown.emplace(key, m.empty() ? cell : m);
            }
            col.keys.push_back(key);
        }
        // "Amount Paid" ends like "Order ID". Keep the word boundary in "SepaID" and "SpaId".
        const bool paid = detail::endsWith(name, "paid") && !detail::endsWith(header, "aID") &&
                          !detail::endsWith(header, "Id");
        // "Bid" and "Highest Bid" are amounts. "JobID" ends in the same letters.
        const bool bid = detail::endsWith(name, "bid") &&
                         (name.size() == 3 || detail::endsWith(header, "Bid") ||
                          !std::isalnum(static_cast<unsigned char>(name[name.size() - 4])));
        const bool identifier = name == "year" || name == "zip" || (detail::endsWith(name, "id") && !paid && !bid);
        if (!filled) continue;
        if (dated == filled) col.kind = Kind::Month;
        else if (numeric * 5 >= filled * 4 && !identifier) {
            col.kind = Kind::Number;
            col.notNumbers = filled - numeric;
        } else if (numeric == 0 && shortText && col.shown.size() <= 12) {
            col.kind = Kind::Label;
        } else if (dated > filled / 2) {
            // A long invalid timestamp must not hide all the valid months.
            // Account for its value without printing long cells as labels.
            col.kind = Kind::Month;
            for (size_t i = 0; i < data.size(); ++i) {
                if (!col.keys[i].empty() && month(data[i][c], col.order).empty()) col.keys[i] = "unrecognized date";
            }
            col.shown.emplace("unrecognized date", "unrecognized date");
        }
    }

    auto shown = [](double v, bool whole) {
        char buf[64];
        std::snprintf(buf, sizeof(buf), whole ? "%.0f" : "%.2f", v);
        return std::string(buf);
    };
    static constexpr size_t kMaxBytes = 2400;
    std::string out = "Computed from all " + std::to_string(data.size()) + " data rows:";
    const size_t headerBytes = out.size();
    auto add = [&out](const std::string& line) {
        if (out.size() + line.size() <= kMaxBytes) out += "\n" + line;
    };
    std::vector<size_t> numbers, groups;
    for (size_t c = 0; c < cols.size(); ++c) {
        if (cols[c].kind == Kind::Number && numbers.size() < 4) numbers.push_back(c);
        if ((cols[c].kind == Kind::Label || cols[c].kind == Kind::Month) && groups.size() < 4) groups.push_back(c);
    }
    for (size_t n : numbers) {
        double total = 0, low = 0, high = 0;
        size_t count = 0;
        for (const auto& row : data) {
            double v = 0;
            if (n >= row.size() || !readNumber(row[n], cols[n].decimalComma, v)) continue;
            low = count ? std::min(low, v) : v;
            high = count ? std::max(high, v) : v;
            total += v;
            ++count;
        }
        std::string line = gaia::detail::trimAllSpace(names[n]) + ": total " + shown(total, cols[n].whole) + " over " +
                           std::to_string(count) + " rows (average " +
                           shown(count ? total / static_cast<double>(count) : 0, false) + ", lowest " +
                           shown(low, cols[n].whole) + ", highest " +
                           shown(high, cols[n].whole) + ")";
        if (cols[n].notNumbers) line += "; " + std::to_string(cols[n].notNumbers) + " cells are not numbers and are left out";
        line += decimalNote(cols[n].style);
        add(line);
    }
    for (size_t g : groups) {
        const Column& group = cols[g];
        std::map<std::string, size_t> counts;
        for (const auto& key : group.keys) {
            if (!key.empty()) ++counts[key];
        }
        if (numbers.empty() && counts.size() == data.size()) continue;  // every row its own label
        std::string line = "rows by " + gaia::detail::trimAllSpace(names[g]) + dateNote(group.order) + ":";
        for (const auto& [key, count] : counts) line += " " + group.shown.at(key) + " " + std::to_string(count) + ",";
        line.pop_back();
        add(line);
        for (size_t n : numbers) {
            std::map<std::string, double> sums;
            std::map<std::string, size_t> cells;
            double total = 0;
            bool signedValues = false;
            for (size_t r = 0; r < data.size(); ++r) {
                double v = 0;
                if (group.keys[r].empty() || n >= data[r].size() || !readNumber(data[r][n], cols[n].decimalComma, v)) continue;
                sums[group.keys[r]] += v;
                ++cells[group.keys[r]];
                total += v;
                if (v < 0) signedValues = true;
            }
            std::vector<std::pair<std::string, double>> order(sums.begin(), sums.end());
            if (group.kind == Kind::Label) {
                std::stable_sort(order.begin(), order.end(),
                                 [](const auto& a, const auto& b) { return a.second > b.second; });
            }
            line = gaia::detail::trimAllSpace(names[n]) + " by " + gaia::detail::trimAllSpace(names[g]) + ":";
            for (const auto& [key, sum] : order) {
                line += " " + group.shown.at(key) + " " + shown(sum, cols[n].whole);
                if (!signedValues && total > 0) {
                    char pct[32];
                    std::snprintf(pct, sizeof(pct), " (%.1f%%)", 100.0 * sum / total);
                    line += pct;
                }
                line += ",";
            }
            line.pop_back();
            add(line);
            if (group.kind != Kind::Label || sums.size() == data.size()) continue;  // one row each: nothing to average
            for (auto& entry : order) entry.second /= static_cast<double>(cells[entry.first]);
            std::stable_sort(order.begin(), order.end(), [](const auto& a, const auto& b) { return a.second > b.second; });
            line = "average " + gaia::detail::trimAllSpace(names[n]) + " by " + gaia::detail::trimAllSpace(names[g]) + ":";
            for (const auto& [key, mean] : order) line += " " + group.shown.at(key) + " " + shown(mean, false) + ",";
            line.pop_back();
            add(line);
        }
    }
    if (out.size() == headerBytes) return "";
    if (std::any_of(groups.begin(), groups.end(), [&](size_t g) { return cols[g].kind == Kind::Month; })) {
        add("Dates above are grouped by month. For weekly results use the original dates and verify the "
            "start weekday in code. Pandas periods name the last day: W-SUN starts Monday, W-MON starts Tuesday.");
    }
    return out;
}

namespace {
constexpr std::uintmax_t kMaxSettingsBytes = 4u * 1024u * 1024u;

/// "" when `path` was read into `content` as text whose setting names can be shown.
std::string openCredentialSettings(const std::string& path, std::string& content) {
    std::error_code ec;
    const auto size = fs::file_size(fs::u8path(path), ec);
    if (ec) return "Cannot open file: " + path;
    if (size > kMaxSettingsBytes) return path + " holds credentials and is too large to show with its values hidden.";
    if (!readWholeFile(path, content)) return "Cannot open file: " + path;
    const TextKind kind = textKind(content.substr(0, 8192));
    if (kind == TextKind::Binary || kind == TextKind::Utf16) {
        return path + " holds credentials and isn't plain text, so its setting names can't be shown. The user can "
               "open it themselves.";
    }
    return "";
}

/// file_read for a credential file made of settings: names, never values.
json readCredentialSettings(const std::string& path, const json& args) {
    constexpr size_t kLongest = 32 * 1024;
    if (args.value("metadata", false)) return json{{"error", credentialFileReason(path)}};
    std::string content;
    const std::string failed = openCredentialSettings(path, content);
    if (!failed.empty()) return json{{"error", failed}};
    FileStateTracker::instance().recordRead(path, content);
    const std::string hash = FileStateTracker::hashContent(content);
    if (auto* turn = FileChangeScope::current()) turn->noteRead(path, hash);
    const auto lines = linesWithBreaks(credentialSettingNames(content));
    const int first = std::max(1, args.value("start_line", 0));
    const int last = args.value("end_line", 0) > 0 ? args.value("end_line", 0) : static_cast<int>(lines.size());
    std::string shown;
    bool truncated = false;
    for (int n = first; n <= last && n <= static_cast<int>(lines.size()); ++n) {
        if (shown.size() + lines[n - 1].first.size() > kLongest) {
            truncated = true;
            break;
        }
        if (n > first) shown += '\n';
        shown += lines[n - 1].first;
    }
    if (truncated) shown += "\n... [output truncated at 32 KB]";
    return json{{"content", shown},
                {"lines", static_cast<int>(lines.size())},
                {"path", path},
                {"truncated", truncated},
                {"content_hash", shortHash(hash)},
                {"values_hidden", true},
                {"note", "This file holds credentials, so every value and comment is hidden and only the names are "
                         "shown. Tell the user so when it matters, and don't look for the values another way. To "
                         "change or add a setting, use file_edit with whole lines as shown here: a line you keep as "
                         "shown keeps its real value."}};
}
}  // namespace

json FileIOTools::doFileRead(const json& args, const std::function<std::string(const std::string&)>& otherReader) {
    static constexpr size_t kMaxReadBytes = 32 * 1024;
    static constexpr size_t kChunkBytes = 64 * 1024;

    try {
        const std::string path = paths::expandUser(args.value("path", ""));
        if (path.empty()) {
            return json{{"error", "path is required"}};
        }

        const std::string notAFile = notAFileReason(path);
        if (!notAFile.empty()) return json{{"error", notAFile}};

        const std::string credential = credentialFileReason(path);
        if (!credential.empty()) {
            std::error_code ec;
            const bool there = fs::is_regular_file(fs::u8path(path), ec) && !ec;
            if (there && isCredentialSettingsFile(path)) return readCredentialSettings(path, args);
            return json{{"error", credential}};
        }

        // One pass, so the hash anchors exactly the bytes on disk that were
        // shown — a second read could hash a version the model never saw.
        std::ifstream file(fs::u8path(path), std::ios::binary);
        if (!file.is_open()) {
            const std::string nearby = nearNamedFile(path);
            if (!nearby.empty()) {
                return json{{"error", path + " does not exist. " + nearby + " is in the same folder and has nearly the "
                                      "same name. If you read that one, tell the user the name they gave does not "
                                      "exist and which file you used instead."}};
            }
            return json{{"error", "Cannot open file: " + path + "." + whatTheFolderHolds(path)}};
        }

        if (args.value("metadata", false)) {
            if (args.contains("start_line") || args.contains("end_line"))
                return json{{"error", "Use metadata without a line range"}};
            json details = metadata::inspect(path, file);
            if (isSettingsFile(path) && details.contains("preview") && details["preview"].is_string()) {
                details["preview"] = redactConfigSecrets(details["preview"].get<std::string>());
            }
            return details;
        }
        // A setting's name can be outside the requested lines. Read the complete
        // settings file once and apply the range to the same, masked snapshot.
        std::vector<char> buffer(kChunkBytes);
        std::string onDisk;
        std::istringstream settingsText;
        const bool settingsFile = isSettingsFile(path);
        bool masked = false;
        if (settingsFile) {
            while (file.good()) {
                file.read(buffer.data(), static_cast<std::streamsize>(buffer.size()));
                const auto count = static_cast<size_t>(file.gcount());
                if (onDisk.size() + count > kMaxSettingsBytes) {
                    return json{{"error", path + " exceeds the 4 MiB limit for reading a settings file with "
                                                 "private values hidden. No lines were returned."},
                                {"path", path}};
                }
                onDisk.append(buffer.data(), count);
            }
            if (file.bad() || !file.eof()) return json{{"error", "Cannot read the complete settings file: " + path}};
            const TextKind kind = textKind(onDisk.substr(0, 8192));
            if (kind == TextKind::Utf8 || kind == TextKind::LegacyEncoding) {
                const auto safe = redactConfigSecrets(onDisk, true);
                masked = safe != onDisk;
                settingsText.str(safe);
            } else {
                settingsText.str(onDisk);  // UTF-16 is decoded before masking below.
            }
        }
        std::istream& source = settingsFile ? static_cast<std::istream&>(settingsText) : file;
        const int startLine = args.value("start_line", 0);
        const int endLine = args.value("end_line", 0);

        Sha256 sha;
        std::string content;
        std::string head;  // the first bytes, to tell text from binary
        int lineNumber = 1;        // line the next byte belongs to
        int emittedLines = 0;      // in-range lines started so far
        bool lineOpen = false;     // a line's first in-range byte was seen
        bool truncated = false;
        bool lastByteWasNewline = false;
        bool shownEndsWithCrlfBreak = false;
        LineBreaks breaks;
        std::uint64_t totalBytes = 0;
        // A lone \r (old Mac files) ends a line too. A full read keeps it as the file's own byte, so
        // file_edit matches what was shown; a line range shows its lines joined by '\n' like any other.
        const bool ranged = startLine > 0 || endLine > 0;
        bool crShown = false;      // the last byte added to content is a \r that may end a line
        bool crIsSeparator = false;  // a full read's lone \r already separates the next line
        auto endLoneCrLine = [&]() {
            if (ranged && crShown) content.pop_back();
            if (!ranged && crShown) crIsSeparator = true;
            crShown = false;
            lineOpen = false;
            ++lineNumber;
        };

        while (source.good()) {
            source.read(buffer.data(), static_cast<std::streamsize>(kChunkBytes));
            const std::streamsize got = source.gcount();
            if (got <= 0) break;

            sha.update(buffer.data(), static_cast<size_t>(got));
            totalBytes += static_cast<std::uint64_t>(got);
            if (head.size() < 8192) head.append(buffer.data(), std::min<size_t>(static_cast<size_t>(got), 8192 - head.size()));

            for (std::streamsize i = 0; i < got; ++i) {
                const char c = buffer[static_cast<size_t>(i)];
                const bool afterCr = breaks.previous == '\r';
                if (afterCr && c != '\n') endLoneCrLine();
                breaks.add(c);
                lastByteWasNewline = (c == '\n');

                const bool inRange =
                    (startLine <= 0 || lineNumber >= startLine) &&
                    (endLine <= 0 || lineNumber <= endLine);

                bool shownCr = false;
                if (inRange && !truncated) {
                    if (!lineOpen) {
                        // Included lines are joined by '\n', no trailing one.
                        if (emittedLines > 0 && !crIsSeparator) content.push_back('\n');
                        ++emittedLines;
                        lineOpen = true;
                        shownEndsWithCrlfBreak = false;
                    }
                    if (c == '\n') shownEndsWithCrlfBreak = afterCr;
                    if (c != '\n') {
                        if (content.size() < kMaxReadBytes) {
                            content.push_back(c);
                            shownCr = c == '\r';
                        } else {
                            truncated = true;
                        }
                    }
                }
                crShown = shownCr;
                crIsSeparator = false;

                if (c == '\n') {
                    lineOpen = false;
                    ++lineNumber;
                }
            }
        }

        if (file.bad()) {
            return json{{"error", "Read failed part way through: " + path}};
        }

        if (breaks.previous == '\r') {
            endLoneCrLine();
            lastByteWasNewline = true;
        }
        // Trailing '\n' handling: "a\nb\n" is 2 lines, "a\nb" is also 2.
        int totalLines = lineNumber - 1;
        if (totalBytes > 0 && !lastByteWasNewline) ++totalLines;

        const bool crlfFile = breaks.crlfFile();
        if (crlfFile) {
            if (shownEndsWithCrlfBreak && !content.empty() && content.back() == '\r') content.pop_back();
            content = crlfToLf(content);
        }

        if (truncated) {
            content += "\n... [output truncated at 32 KB]";
        }

        // The hash is always of the bytes on disk, or the next edit would call the file changed.
        if (masked) totalBytes = onDisk.size();
        const std::string hash = masked ? FileStateTracker::hashContent(onDisk) : sha.hex();
        FileStateTracker::instance().recordHash(path, hash, totalBytes);

        // A PDF can be entirely ASCII, even when its contents are compressed.
        const bool pdf = metadata::hasPdfHeader(head);
        const TextKind kind = pdf ? TextKind::Binary : textKind(head);
        bool decodedUtf16 = false;
        bool maskedLate = false;  // hidden after decoding UTF-16
        if (kind == TextKind::Utf16) {
            constexpr std::uint64_t kMaxDecoded = 256 * 1024;
            if (totalBytes > kMaxDecoded) {
                return json{{"error", path + " is UTF-16 text too large for file_read to decode. Read it with a "
                                          "program, for example Python's open(path, encoding='utf-16')."},
                            {"path", path}};
            }
            if (!settingsFile && !readWholeFile(path, onDisk)) return json{{"error", "Cannot read file: " + path}};
            const std::string decoded = utf16ToUtf8(onDisk);
            const std::string safe = settingsFile ? redactConfigSecrets(decoded, true) : decoded;
            maskedLate = safe != decoded;
            std::istringstream lines(safe);
            content.clear();
            truncated = false;
            totalLines = 0;
            int emitted = 0;
            for (std::string line; std::getline(lines, line);) {
                ++totalLines;
                if (!line.empty() && line.back() == '\r') line.pop_back();
                if ((startLine > 0 && totalLines < startLine) || (endLine > 0 && totalLines > endLine) || truncated) continue;
                if (content.size() + line.size() > kMaxReadBytes) {
                    truncated = true;
                    continue;
                }
                if (emitted++) content.push_back('\n');
                content += line;
            }
            if (truncated) content += "\n... [output truncated at 32 KB]";
            decodedUtf16 = true;
        }
        const bool decodedWindows1252 = kind == TextKind::LegacyEncoding && looksLikeWindows1252(head);
        if (decodedWindows1252) content = windows1252ToUtf8(content);
        if (kind == TextKind::LegacyEncoding && !decodedWindows1252) {
            return json{{"error", path + " is text in a legacy encoding, not UTF-8 (for example Windows-1252, "
                                      "CP1251 or Shift-JIS). Read it with a program that names the encoding, for "
                                      "example Python's open(path, encoding='cp1252')."},
                        {"path", path}};
        }
        if (kind == TextKind::Binary) {
            const auto ext = gaia::detail::lowerAscii(fs::u8path(path).extension().u8string());
            const std::string reader = otherReader ? otherReader(pdf ? ".pdf" : ext) : "";
            return json{{"error", path + " is not a text file (" + std::to_string(totalBytes) +
                                      " bytes of binary data). " +
                                      (!reader.empty() ? reader
                                                       : "Don't guess what it says: inspect it with a program "
                                                         "suited to its format (a PDF, Office or image library, or "
                                                         "`file`), or tell the user it can't be read as text.")},
                        {"path", path}};
        }
        if (auto* turn = FileChangeScope::current()) turn->noteRead(path, hash);
        if (totalBytes == 0) {
            return json{{"content", ""},
                        {"lines", 0},
                        {"path", path},
                        {"truncated", false},
                        {"content_hash", shortHash(hash)},
                        {"note", "The file is empty (0 bytes). If a figure was to come from it, that figure is missing, not zero: look for a log or "
                                 "error beside it that says why, and report the figure as unknown."}};
        }

        // Thousands of one repeated character send a small model into a runaway reply.
        // Long lines only: a column of one value per line is data.
        if (startLine <= 0 && endLine <= 0) {
            static const std::string kCut = "\n... [output truncated at 32 KB]";
            std::string dense;
            const size_t shown = truncated && content.size() >= kCut.size() ? content.size() - kCut.size() : content.size();
            for (size_t i = 0; i < shown; ++i) {
                if (!std::isspace(static_cast<unsigned char>(content[i]))) dense.push_back(content[i]);
            }
            constexpr size_t kMinRepeated = 1000, kMaxUnit = 4, kMinLine = 200;
            const bool longLines = dense.size() / static_cast<size_t>(std::max(1, totalLines)) >= kMinLine;
            for (size_t unit = 1; unit <= kMaxUnit && longLines && dense.size() >= kMinRepeated; ++unit) {
                bool repeats = true;
                for (size_t i = unit; i < dense.size() && repeats; ++i) repeats = dense[i] == dense[i - unit];
                if (!repeats) continue;
                const std::string span = truncated ? "the first 32 KB of its " + std::to_string(totalBytes) + " bytes are"
                                                   : "its " + std::to_string(totalBytes) + " bytes are";
                return json{{"content", dense.substr(0, unit * 8) + "..."},
                            {"lines", totalLines},
                            {"path", path},
                            {"truncated", true},
                            {"content_hash", shortHash(hash)},
                            {"note", "This file holds no real content: " + span + " \"" + dense.substr(0, unit) +
                                         "\" repeated, with nothing else but whitespace. Tell the user that; "
                                         "there is nothing in it to summarize or quote."}};
            }
        }

        // Read to the end, so a character cut by the size limit is not taken for a stray byte.
        const size_t legacyBytes = truncated || decodedWindows1252 ? 0 : repairLegacyBytes(content);
        json out{
            {"content", content},
            {"lines", totalLines},
            {"path", path},
            {"truncated", truncated},
            {"content_hash", shortHash(hash)},
        };
        if (crlfFile && !decodedUtf16) out["line_endings"] = "crlf";
        if (decodedWindows1252) {
            out["note"] = "This file is Windows-1252 text; the content shown is decoded. A program that opens it "
                          "must name the encoding (Python: encoding='cp1252'), and file_edit can change only its "
                          "ASCII text.";
        }
        if (decodedUtf16) {
            out["note"] = "This file is UTF-16; the content shown is decoded. A program that opens it must name "
                          "the encoding (Python: encoding='utf-16'), and file_edit cannot change it.";
        }
        if (legacyBytes) {
            out["note"] = std::to_string(legacyBytes) + " byte" + (legacyBytes == 1 ? " is" : "s are") +
                          " not UTF-8 and " + (legacyBytes == 1 ? "is" : "are") +
                          " shown as the Windows-1252 character (a euro sign, an accented letter). "
                          "Quote them as shown.";
        }
        if (masked || maskedLate) {
            out["secrets_hidden"] = true;
            const std::string note = out.value("note", "");
            out["note"] = (note.empty() ? "" : note + " ") +
                          "[redacted] stands in for a password, key or token. The file itself is unchanged. "
                          "Never save the marker. Tell the user if the task needs the value.";
            if (!decodedUtf16) out["note"] = out["note"].get<std::string>() + " Use file_edit to replace a whole line.";
        }
        // Small models copy rows into a script and get them wrong; point at the file instead.
        std::string ext = fs::u8path(path).extension().u8string();
        ext = gaia::detail::lowerAscii(std::move(ext));
        if ((ext == ".csv" || ext == ".tsv") && totalLines > 20) {
            out["note"] = (out.contains("note") ? out["note"].get<std::string>() + " " : std::string()) + "To total, count or compare this data, read the file by its path in a script "
                          "(pandas.read_csv or the csv module). Don't paste its rows into a command.";
        }
        // Rows that are not data, and labels that differ only by case or spacing, are what a
        // small model's script totals wrongly.
        if ((ext == ".csv" || ext == ".tsv") && !truncated && startLine <= 0 && endLine <= 0) {
            // Rows end at \r\n, \n or a lone \r (old Mac files); a line end inside a quoted cell stays in it.
            std::vector<std::string> rows;
            std::vector<size_t> rowLine;
            auto splitRows = [&](bool honourQuotes) {
                rows.clear();
                rowLine.clear();
                std::string row;
                size_t line = 1, start = 1;
                bool quoted = false;
                for (size_t i = 0; i < content.size(); ++i) {
                    const char c = content[i];
                    if (honourQuotes && c == '"') {
                        const bool cellStart = row.empty() || row.back() == ',' || row.back() == ';' || row.back() == '\t';
                        if (!quoted && cellStart) quoted = true;
                        else if (quoted && i + 1 < content.size() && content[i + 1] == '"') row.push_back(content[i++]);
                        else if (quoted) quoted = false;
                    }
                    if (c != '\r' && c != '\n') {
                        row.push_back(c);
                        continue;
                    }
                    const size_t width = c == '\r' && i + 1 < content.size() && content[i + 1] == '\n' ? 2 : 1;
                    ++line;
                    if (quoted) {
                        row.append(content, i, width);
                    } else {
                        rows.push_back(std::move(row));
                        rowLine.push_back(start);
                        row.clear();
                        start = line;
                    }
                    i += width - 1;
                }
                if (!row.empty()) {
                    rows.push_back(std::move(row));
                    rowLine.push_back(start);
                }
                return !quoted;
            };
            // An unclosed quote would swallow every later row, so split as plain lines then.
            if (!splitRows(true)) splitRows(false);
            auto blank = [](const std::string& r) {
                return std::all_of(r.begin(), r.end(), [](unsigned char c) { return std::isspace(c) || c == ',' || c == ';'; });
            };
            auto folded = [](std::string v) {
                while (!v.empty() && std::isspace(static_cast<unsigned char>(v.back()))) v.pop_back();
                size_t lead = 0;
                while (lead < v.size() && std::isspace(static_cast<unsigned char>(v[lead]))) ++lead;
                v.erase(0, lead);
                v = gaia::detail::lowerAscii(std::move(v));
                return v;
            };
            if (!rows.empty() && !blank(rows[0])) {
                const std::string& header = rows[0];
                const char sep = ext == ".tsv" ? '\t'
                                 : (header.find(';') != std::string::npos && header.find(',') == std::string::npos) ? ';' : ',';
                auto cells = [sep](const std::string& r) {
                    std::vector<std::string> out;
                    std::string cell;
                    bool quoted = false;
                    for (char c : r) {
                        if (c == '"') quoted = !quoted;
                        else if (c == sep && !quoted) { out.push_back(cell); cell.clear(); }
                        else cell.push_back(c);
                    }
                    out.push_back(cell);
                    return out;
                };
                const std::vector<std::string> names = cells(header);
                std::vector<std::string> found;
                size_t dataRows = 0, blanks = 0;
                std::vector<std::vector<std::string>> data;
                std::vector<std::string> footer;
                std::vector<std::map<std::string, std::set<std::string>>> spellings(names.size());
                for (size_t i = 1; i < rows.size(); ++i) {
                    if (blank(rows[i])) {
                        if (i + 1 < rows.size()) ++blanks;
                        continue;
                    }
                    const std::string line = std::to_string(rowLine[i]);
                    if (rows[i] == header) {
                        found.push_back("line " + line + " repeats the header");
                        continue;
                    }
                    const std::vector<std::string> row = cells(rows[i]);
                    auto first = folded(row[0]);
                    if (!first.empty() && first.back() == ':') first = folded(first.substr(0, first.size() - 1));
                    const bool total = first == "total" || first == "totals" || first == "grand total" ||
                                       first == "subtotal" || first == "sum" || first == "summe" ||
                                       first == "gesamt" || first == "gesamtsumme" || first == "zwischensumme" ||
                                       first == "total general";
                    const bool closingTotal = (total || first == "suma" || first == "totale") &&
                                              row.size() == names.size() &&
                                              std::all_of(rows.begin() + i + 1, rows.end(), blank) &&
                                              matchesTotals(data, row);
                    if (total || closingTotal) {
                        if (closingTotal) footer = row;
                        found.push_back("line " + line + " is a totals row, not data");
                        continue;
                    }
                    ++dataRows;
                    data.push_back(row);
                    for (size_t c = 0; c < row.size() && c < names.size(); ++c) {
                        const std::string key = folded(row[c]);
                        const bool text = std::any_of(key.begin(), key.end(), [](unsigned char ch) { return std::isalpha(ch); });
                        if (text && key.size() <= 40) spellings[c][key].insert(row[c]);
                    }
                }
                if (blanks) found.push_back(std::to_string(blanks) + " blank line" + (blanks == 1 ? "" : "s") + " among the rows");
                for (size_t c = 0; c < names.size(); ++c) {
                    for (const auto& [key, raw] : spellings[c]) {
                        if (raw.size() < 2) continue;
                        std::string list;
                        for (const auto& r : raw) list += (list.empty() ? "\"" : ", \"") + r + "\"";
                        found.push_back("column " + folded(names[c]) + " spells one value several ways (" + list + ")");
                        break;
                    }
                }
                std::string note;
                if (dataRows == 0) {
                    note = "This file has a header row and no data rows. Its data is missing, not zero: say that, "
                           "report the figure as unknown, and look for a log or error beside it that says why.";
                    std::string logs;
                    std::error_code ec;
                    int budget = 200, named = 0;
                    for (fs::directory_iterator it(fs::u8path(path).parent_path(), ec), end;
                         it != end && !ec && budget-- > 0 && named < 3; it.increment(ec)) {
                        std::string e = it->path().extension().u8string();
                        e = gaia::detail::lowerAscii(std::move(e));
                        if (!it->is_regular_file(ec) || (e != ".log" && e != ".txt" && e != ".err")) continue;
                        logs += (named++ ? ", " : "") + it->path().filename().u8string();
                    }
                    if (named) note += " In the same folder: " + logs + ". Read it and tell the user what it says.";
                } else if (!found.empty() || sep == ';') {
                    if (sep == ';') found.insert(found.begin(), "fields are separated by semicolons (sep=';')");
                    if (found.size() > 6) found.resize(6);
                    for (const auto& f : found) note += (note.empty() ? "Before totalling, note: " : "; ") + f;
                    note += ". Handle these in the script (skip those lines, strip and lower-case that column), "
                            "and tell the user what you cleaned.";
                }
                const std::string summary = tableSummary(names, data, footer);
                if (!summary.empty()) {
                    out["summary"] = summary;
                    note += std::string(note.empty() ? "" : " ") +
                            "The summary field was computed from every data row, with header repeats, blank lines "
                            "and totals rows left out and labels matched ignoring case and spacing. Take totals, "
                            "counts, averages and shares from it. Some groupings may be omitted. Check the original "
                            "rows before calling a label or month absent, and distinguish missing data from zero.";
                }
                if (!note.empty()) out["note"] = out.contains("note") ? out["note"].get<std::string>() + " " + note : note;
            }
        }
        // policy_v1.md beside policy_v2.md, or terms_2024.md beside terms_2026.txt: a small
        // model answers from whichever it opened first.
        static const std::set<std::string> kDocuments = {".md", ".txt", ".pdf", ".docx", ".html", ".htm", ".rst"};
        auto series = [](const fs::path& file, long& number) -> std::string {
            std::string ext = file.extension().u8string();
            ext = gaia::detail::lowerAscii(std::move(ext));
            if (!kDocuments.count(ext)) return "";
            std::string stem = file.stem().u8string();
            stem = gaia::detail::lowerAscii(std::move(stem));
            size_t digits = stem.size();
            while (digits && std::isdigit(static_cast<unsigned char>(stem[digits - 1]))) --digits;
            const std::string num = stem.substr(digits);
            if (num.empty() || num.size() > 6) return "";
            const bool versioned = digits && stem[digits - 1] == 'v';
            const bool year = num.size() == 4 && (num.compare(0, 2, "19") == 0 || num.compare(0, 2, "20") == 0);
            if (!versioned && !year) return "";
            const std::string key = stem.substr(0, versioned ? digits - 1 : digits);
            if (key.empty() || std::isalnum(static_cast<unsigned char>(key.back()))) return "";
            number = std::stol(num);
            return key;
        };
        long mine = 0;
        const fs::path self = fs::u8path(path);
        const std::string key = series(self, mine);
        if (!key.empty()) {
            std::error_code ec;
            long latest = mine, previous = -1;
            std::string later, earlier;
            int budget = 500;
            for (fs::directory_iterator it(self.parent_path(), ec), end; it != end && !ec && budget-- > 0;
                 it.increment(ec)) {
                long theirs = 0;
                if (!it->is_regular_file(ec) || series(it->path(), theirs) != key) continue;
                if (theirs > latest) {
                    latest = theirs;
                    later = it->path().filename().u8string();
                } else if (theirs < mine && theirs > previous) {
                    previous = theirs;
                    earlier = it->path().filename().u8string();
                }
            }
            if (later.empty() && !earlier.empty()) {
                const std::string note = earlier + " in the same folder looks like an earlier version of this "
                                         "document. Read it too: if the two give different figures, give the user "
                                         "both, the old figure and this one, and say this version replaces the "
                                         "earlier one, since they may be relying on the old figure.";
                out["note"] = out.contains("note") ? out["note"].get<std::string>() + " " + note : note;
            }
            if (!later.empty()) {
                const std::string note = later + " in the same folder looks like a later version of this document. "
                                         "Read it too: where the two disagree, the later one applies unless the "
                                         "user asked about this one. Give the user both figures, the old and the "
                                         "new, and say that this one is superseded.";
                out["note"] = out.contains("note") ? out["note"].get<std::string>() + " " + note : note;
            }
        }
        return out;
    } catch (const std::exception& e) {
        return json{{"error", std::string("file_read failed: ") + e.what()}};
    }
}

TextKind textKind(const std::string& head) {
    if (head.empty()) return TextKind::Utf8;
    const auto byte = [&head](size_t i) { return static_cast<unsigned char>(head[i]); };
    if (head.size() >= 2 && ((byte(0) == 0xFF && byte(1) == 0xFE) || (byte(0) == 0xFE && byte(1) == 0xFF))) {
        return TextKind::Utf16;
    }
    // UTF-16 without a mark: every other byte is NUL.
    size_t evenNul = 0, oddNul = 0;
    for (size_t i = 0; i < head.size(); ++i) (i % 2 ? oddNul : evenNul) += head[i] == '\0';
    const size_t half = head.size() / 2;
    if (half >= 8 && (evenNul * 10 > half * 8 || oddNul * 10 > half * 8)) return TextKind::Utf16;
    if (evenNul + oddNul > 0) return TextKind::Binary;
    size_t invalid = 0, control = 0;
    for (size_t i = 0; i < head.size();) {
        const unsigned char c = byte(i);
        const size_t len = c < 0x80 ? 1 : (c >> 5) == 0x6 ? 2 : (c >> 4) == 0xE ? 3 : (c >> 3) == 0x1E ? 4 : 0;
        if (len > 1 && i + len > head.size()) break;  // a character cut at the end of the sample
        bool ok = len > 0;
        for (size_t k = 1; ok && k < len; ++k) ok = (byte(i + k) & 0xC0) == 0x80;
        if (!ok) {
            ++invalid;
            ++i;
            continue;
        }
        if (len == 1 && c < 0x20 && c != '\t' && c != '\n' && c != '\r' && c != '\f') ++control;
        i += len;
    }
    if (control * 20 > head.size()) return TextKind::Binary;
    if (invalid * 10 > head.size()) return control * 100 > head.size() ? TextKind::Binary : TextKind::LegacyEncoding;
    // A sprinkling of legacy bytes (an accented name in Windows-1252) still reads mostly fine.
    return TextKind::Utf8;
}

static std::string absoluteResultPath(const std::string& path) {
    const fs::path p = fs::u8path(path);
    if (p.is_absolute()) return path;
    std::error_code ec;
    const fs::path abs = fs::absolute(p, ec);
    return ec ? path : abs.lexically_normal().u8string();
}

namespace {
#ifdef _WIN32
constexpr char kPathListSep = ';';
#else
constexpr char kPathListSep = ':';
#endif

std::string keyAsWritten(const fs::path& p) {
    std::string key = p.generic_u8string();
    while (key.size() > 1 && key.back() == '/' && key[key.size() - 2] != ':') key.pop_back();
#ifdef _WIN32
    key = gaia::detail::lowerAscii(key);
#endif
    return key;
}
}  // namespace

std::string pathKey(const fs::path& p) {
    std::error_code ec;
    const fs::path real = fs::weakly_canonical(p, ec);
    return keyAsWritten(ec ? p.lexically_normal() : real);
}

std::vector<std::string> searchPathFolders(const std::string& pathList) {
    std::vector<std::string> folders;
#ifdef _WIN32
    for (std::string entry : gaia::detail::splitNonEmpty(pathList, kPathListSep)) {
        entry.erase(std::remove(entry.begin(), entry.end(), '"'), entry.end());
        if (!entry.empty()) folders.push_back(entry);
    }
#else
    for (size_t from = 0; from <= pathList.size();) {
        const size_t end = (std::min)(pathList.find(kPathListSep, from), pathList.size());
        folders.push_back(pathList.substr(from, end - from));
        from = end + 1;
    }
#endif
    return folders;
}

std::string programExtensions() { return getEnvVar("PATHEXT", ".COM;.EXE;.BAT;.CMD"); }

bool shadowsAProgram(const fs::path& target, const std::string& pathList, const std::string& pathext) {
    const std::string ext = gaia::detail::lowerAscii(target.extension().u8string());
    const std::vector<std::string> exts = gaia::detail::splitNonEmpty(gaia::detail::lowerAscii(pathext), ';');
    if (ext.empty() || std::find(exts.begin(), exts.end(), ext) == exts.end()) return false;
    const std::string stem = target.stem().u8string();
    for (const auto& dir : searchPathFolders(pathList)) {
        for (const auto& e : exts) {
            std::error_code ec;
            if (fs::exists(fs::u8path(dir) / fs::u8path(stem + e), ec)) return true;
        }
    }
    return false;
}

namespace {
// gaiapy's STARTUP_EXECUTION_FILE_NAMES: files a shell, a login or git runs on their own.
const std::set<std::string>& startupFileNames() {
    static const std::set<std::string> names = {
        ".bashrc", ".bash_profile", ".bash_login", ".bash_logout", ".bash_aliases", ".profile", ".zshrc",
        ".zshenv", ".zprofile", ".zlogin", ".zlogout", ".kshrc", ".cshrc", ".tcshrc", ".login", ".logout",
        ".inputrc", "config.fish", ".xinitrc", ".xprofile", ".xsession", ".xsessionrc", "profile.ps1",
        "microsoft.powershell_profile.ps1", "microsoft.vscode_profile.ps1", ".gitconfig", "gitconfig",
        "crontab"};
    return names;
}

// Folders whose contents run regardless of name, as runs of lower-case path parts above the file.
const std::vector<std::vector<std::string>>& startupFolderMarkers() {
    static const std::vector<std::vector<std::string>> markers = {
        {".git"},
        {".config", "autostart"},
        {".config", "systemd", "user"},
        {"launchagents"},
        {"launchdaemons"},
        {"windowspowershell"},
        {"documents", "powershell"},
        {"start menu", "programs", "startup"},
        // gaiacpp's settings file: it picks the model server and the key sent there.
        {".config", "gaiacpp"},
        {"appdata", "roaming", "gaiacpp"}};
    return markers;
}

// gaiapy's GAIA_STATE_USER_CONTENT_SUBDIRS: the user's files inside GAIA's home; all else there is GAIA's own.
const std::set<std::string>& gaiaContentFolders() {
    static const std::set<std::string> folders = {"documents", "chat", "screenshots", "eval"};
    return folders;
}

// gaiapy's _get_blocked_directories: system and key folders no write may land in.
std::vector<std::string> systemFolders() {
    std::vector<std::string> folders;
    const std::string home = paths::homeDir();
    const auto inHome = [&](std::initializer_list<const char*> parts) {
        if (home.empty()) return;
        fs::path p = fs::u8path(home);
        for (const char* part : parts) p /= part;
        folders.push_back(p.u8string());
    };
#ifdef _WIN32
    const std::string windir = paths::trim(getEnvVar("WINDIR"));
    folders = {windir.empty() ? "C:\\Windows" : windir, "C:\\Program Files", "C:\\Program Files (x86)",
               "C:\\ProgramData\\Microsoft"};
    inHome({".ssh"});
    inHome({"AppData", "Roaming", "Microsoft", "Windows", "Start Menu", "Programs", "Startup"});
#else
    folders = {"/bin",  "/sbin", "/usr/bin", "/usr/sbin", "/usr/lib", "/usr/local/bin", "/usr/local/sbin",
               "/etc",  "/boot", "/sys",     "/proc",     "/dev",     "/var/run",       "/var/log",
               "/var/lib", "/var/spool", "/opt", "/Library/LaunchDaemons", "/Library/LaunchAgents"};
    inHome({".ssh"});
    inHome({".gnupg"});
    inHome({"Library", "LaunchAgents"});
#endif
    return folders;
}

// pathKey, case-folded where the filesystem opens .SSH as .ssh. `bySpelling` leaves the path untouched.
std::string foldedKey(const fs::path& p, bool bySpelling = false) {
    std::string key = bySpelling ? keyAsWritten(p.lexically_normal()) : pathKey(p);
#ifdef __APPLE__
    key = gaia::detail::lowerAscii(key);
#endif
    return key;
}

// The part of `target` below `root`, "" when it is not below it; `same` when it is `root` itself.
std::string partBelow(const std::string& target, const std::string& root, bool& same) {
    same = target == root;
    const bool rootEndsInSlash = !root.empty() && root.back() == '/';
    const size_t skip = rootEndsInSlash ? root.size() : root.size() + 1;
    if (target.size() <= skip || target.compare(0, root.size(), root) != 0) return "";
    if (!rootEndsInSlash && target[root.size()] != '/') return "";
    return target.substr(skip);
}

std::vector<std::string> lowerParts(const fs::path& p) {
    std::vector<std::string> parts;
    for (const auto& part : p) {
        const std::string s = part.u8string();
        if (s.empty() || s == "/" || s == "\\") continue;
#ifdef _WIN32
        parts.push_back(gaia::detail::lowerAscii(detail::windowsOpenedName(s)));
#else
        parts.push_back(gaia::detail::lowerAscii(s));
#endif
    }
    return parts;
}

// The GAIA or system folder `p` lies in, "" for neither. `gaias` says which.
std::string guardedFolderOf(const fs::path& p, bool& gaias, bool bySpelling) {
    const std::string target = foldedKey(p, bySpelling);
    bool same = false;
    for (const std::string& home : {paths::gaiaHome(), paths::defaultGaiaHome(),
                                    paths::normalize(paths::envValue("GAIA_CONFIG_DIR"))}) {
        if (home.empty()) continue;
        const std::string rest = partBelow(target, foldedKey(fs::u8path(home)), same);
        if (rest.empty() && !same) continue;
        if (gaiaContentFolders().count(gaia::detail::lowerAscii(rest.substr(0, rest.find('/'))))) continue;
        gaias = true;
        return home;
    }
    for (const std::string& folder : systemFolders()) {
        const std::string rest = partBelow(target, foldedKey(fs::u8path(folder)), same);
        if (rest.empty() && !same) continue;
        gaias = false;
        return folder;
    }
    return "";
}

std::string guardedFolder(const fs::path& p, bool bySpelling) {
    bool gaias = false;
    return guardedFolderOf(p, gaias, bySpelling);
}

std::string writeBlockOf(const fs::path& p, bool bySpelling) {
#ifdef _WIN32
    // Judged by the file Windows would open, which a name can spell in more than one way.
    for (const auto& part : p.relative_path()) {
        const std::string s = part.u8string();
        if (s.find(':') != std::string::npos && !(s.size() == 2 && s[1] == ':')) {
            return "'" + s + "' names a stream inside a file, not a file";
        }
    }
    const std::string name = gaia::detail::lowerAscii(detail::windowsOpenedName(p.filename().u8string()));
#else
    const std::string name = gaia::detail::lowerAscii(p.filename().u8string());
#endif
    if (startupFileNames().count(name)) {
        return "'" + p.filename().u8string() + "' runs on its own when a shell, a login or a git command starts";
    }
    const std::vector<std::string> parts = lowerParts(p.parent_path());
    for (const auto& marker : startupFolderMarkers()) {
        if (marker.size() > parts.size()) continue;
        for (size_t at = 0; at + marker.size() <= parts.size(); ++at) {
            if (std::equal(marker.begin(), marker.end(), parts.begin() + static_cast<std::ptrdiff_t>(at))) {
                std::string joined;
                for (const auto& m : marker) joined += (joined.empty() ? "" : "/") + m;
                return "'" + p.u8string() + "' is inside '" + joined +
                       "', whose files run or are read on their own (at login, on a git command, or when GAIA starts)";
            }
        }
    }
    bool gaias = false;
    const std::string folder = guardedFolderOf(p, gaias, bySpelling);
    if (gaias) {
        return "'" + p.u8string() + "' is inside GAIA's own folder '" + folder +
               "', which holds its settings, permissions, memory and sessions";
    }
    if (!folder.empty()) return "'" + p.u8string() + "' is inside protected directory '" + folder + "'";
    const std::string settings = paths::trim(setting(Setting::GaiacppConfig));
    if (!settings.empty() && foldedKey(fs::u8path(settings)) == foldedKey(p, bySpelling)) {
        return "'" + p.u8string() + "' is gaiacpp's settings file";
    }
    return "";
}

// `judge` on the path as written, then on where its links lead (unless `outsideShare` says not to look).
std::string judgedAsWrittenAndReal(const std::string& path, std::string (*judge)(const fs::path&, bool),
                                   const std::function<bool(const std::string&)>& outsideShare) {
    if (path.empty()) return "";
    std::error_code ec;
    const std::string named = paths::expandUser(path);
    const fs::path given = fs::absolute(fs::u8path(named), ec).lexically_normal();
    if (ec) return "";
    const bool bySpelling = outsideShare && (outsideShare(named) || outsideShare(given.u8string()));
    std::string found = judge(given, bySpelling);
    if (found.empty() && !bySpelling) {
        const fs::path real = fs::weakly_canonical(given, ec);
        if (!ec && real != given) found = judge(real, false);
    }
    return found;
}
}  // namespace

std::string protectedFolderOf(const std::string& path, const std::function<bool(const std::string&)>& outsideShare) {
    return judgedAsWrittenAndReal(path, guardedFolder, outsideShare);
}

std::string protectedWriteReason(const std::string& path, const std::function<bool(const std::string&)>& outsideShare) {
    const std::string why = judgedAsWrittenAndReal(path, writeBlockOf, outsideShare);
    if (why.empty()) return "";
    return "Not written: " + why + ". A write there would make what the agent writes run, or change what GAIA may "
           "do, without anyone asking, so no approval allows it. Tell the user what to change, and they can edit it "
           "themselves.";
}

bool listsMcpServers(const fs::path& path) {
    return gaia::detail::lowerAscii(detail::windowsOpenedName(path.filename().u8string())) == "mcp_servers.json";
}

bool landsWhereCodeRuns(const fs::path& resolved) {
    if (listsMcpServers(resolved)) return true;
    for (const auto& part : resolved) {
        if (gaia::detail::lowerAscii(part.u8string()) == ".git") return true;
    }
    const std::string pathList = getEnvVar("PATH");
    const std::string parent = pathKey(resolved.parent_path());
    for (const auto& dir : searchPathFolders(pathList)) {
        if (pathKey(fs::u8path(dir.empty() ? "." : dir)) == parent) return true;
    }
#ifdef _WIN32
    if (shadowsAProgram(resolved, pathList, programExtensions())) return true;
#endif
    return false;
}

namespace {
fs::path homeFolder() {
#ifdef _WIN32
    const std::string home = getEnvVar("USERPROFILE");
#else
    const std::string home = getEnvVar("HOME");
#endif
    return home.empty() ? fs::path() : fs::u8path(home);
}

// GAIA's documents folder is where chats save by default, and sits in the hidden ~/.gaia: judged from there down.
bool hiddenPart(const fs::path& p) {
    fs::path judged = p;
    for (const std::string& home : {paths::gaiaHome(), paths::defaultGaiaHome()}) {
        bool same = false;
        const std::string below =
            home.empty() ? "" : partBelow(foldedKey(p), foldedKey(fs::u8path(home) / "documents"), same);
        if (!below.empty()) judged = fs::u8path(below);
    }
    for (const auto& part : judged) {
        const std::string name = part.u8string();
        if (name.size() > 1 && name[0] == '.' && name != "..") return true;
    }
    return false;
}

#ifdef _WIN32
// Stricter than the shared rule: a program file asks every time.
bool programFile(const fs::path& target) {
    const std::string ext = gaia::detail::lowerAscii(target.extension().u8string());
    return ext == ".com" || ext == ".exe" || ext == ".bat" || ext == ".cmd";
}
#endif

// Whether the file itself needs its own question, whatever folder it is in.
bool asksAlone(const fs::path& p) {
#ifdef _WIN32
    if (programFile(p)) return true;
#endif
    return hiddenPart(p) || landsWhereCodeRuns(p);
}
}  // namespace

bool FileIOTools::sharesCard(const std::string& path) {
    if (path.empty() || !protectedWriteReason(path).empty() || !credentialFileReason(path).empty()) return false;
    std::error_code ec;
    const fs::path target = fs::absolute(fs::u8path(paths::expandUser(path)), ec).lexically_normal();
    if (ec || !target.has_filename() || fs::is_symlink(fs::symlink_status(target, ec))) return false;
    const fs::path real = fs::weakly_canonical(target, ec);
    return !ec && !asksAlone(target) && !asksAlone(real);
}

std::string FileIOTools::offerableFolder(const std::string& path) {
    const std::string scope = changeScope(path);
    if (scope.empty()) return "";
    std::error_code ec;
    const fs::path folder = fs::weakly_canonical(fs::u8path(scope.substr(0, scope.size() - 2)), ec);
    if (ec) return "";
    const std::string named = folder.u8string();
    if (detail::isBroadFolder(folder) || !protectedFolderOf(named).empty() || !credentialFolderOf(named).empty() ||
        !credentialFileReason(path).empty()) {
        return "";
    }
    return folder.generic_u8string() + "/*";
}

std::string FileIOTools::changeScope(const std::string& path) {
    if (path.empty()) return "";
    std::error_code ec;
    const fs::path target = fs::absolute(fs::u8path(paths::expandUser(path)), ec).lexically_normal();
    if (ec || !target.has_filename()) return "";
    const fs::path parent = target.parent_path();
    if (parent.empty() || parent == parent.root_path()) return "";
    const fs::path realTarget = fs::weakly_canonical(target, ec);
    if (ec) return "";
    const fs::path realParent = fs::weakly_canonical(parent, ec);
    if (ec) return "";
    // A link that leads out of the folder is asked about on its own.
    if (pathKey(realTarget.parent_path()) != pathKey(realParent)) return "";
    const fs::path home = homeFolder();
    for (const fs::path& folder : {parent, realParent}) {
        if (folder == folder.root_path()) return "";
        if (!home.empty() && pathKey(folder) == pathKey(home)) return "";
    }
    for (const fs::path& p : {target, realTarget}) {
        if (asksAlone(p)) return "";
    }
    // Writes go into the file in place, so another name for it would change too.
    std::error_code linkEc;
    if (fs::is_regular_file(realTarget, linkEc)) {
        const auto links = fs::hard_link_count(realTarget, linkEc);
        if (linkEc || links > 1) return "";
    }
    return parent.generic_u8string() + "/*";
}

// ---------------------------------------------------------------------------
// fileWrite
// ---------------------------------------------------------------------------

// Small models copy the working folder's last names into a relative path
// (todo-3/work/x.md inside …/todo-3/work), which would land a folder too deep.
static std::string repeatedWorkingFolderReason(const std::string& path) {
    const fs::path rel = fs::u8path(path);
    if (rel.is_absolute() || rel.has_root_name() || rel.has_root_directory()) return "";
    std::error_code ec;
    const fs::path cwd = fs::current_path(ec);
    if (ec) return "";
    const fs::path landed = (cwd / rel).lexically_normal();
    if (fs::exists(landed.parent_path(), ec) || ec) return "";

    const auto segment = [](const fs::path& p) {
#ifdef _WIN32
        return gaia::detail::lowerAscii(p.u8string());
#else
        return p.u8string();
#endif
    };
    std::vector<fs::path> relParts;
    for (const auto& part : rel.lexically_normal()) {
        if (part.empty() || part == "." || part == "..") return "";
        relParts.push_back(part);
    }
    std::vector<fs::path> cwdParts;
    for (const auto& part : cwd.relative_path()) {
        if (!part.empty()) cwdParts.push_back(part);
    }
    if (relParts.size() < 2) return "";
    const size_t most = std::min(relParts.size() - 1, cwdParts.size());
    for (size_t k = most; k >= 1; --k) {
        bool repeats = true;
        for (size_t i = 0; i < k && repeats; ++i) {
            repeats = segment(relParts[i]) == segment(cwdParts[cwdParts.size() - k + i]);
        }
        if (!repeats) continue;
        fs::path meant = cwd;
        for (size_t i = k; i < relParts.size(); ++i) meant /= relParts[i];
        return "Nothing was written: " + path + " repeats the end of the working folder's path (" +
               cwd.u8string() + "), so it would create " + landed.parent_path().u8string() +
               ", a folder that doesn't exist. If the file belongs in the working folder, write " +
               meant.lexically_normal().u8string() + ". If you do want that new subfolder, write again " +
               "with its absolute path.";
    }
    return "";
}

namespace {

// Give the model feedback on the actual saved Python text, without starting
// an interpreter or executing the file. Flag a module only if every bare
// occurrence is an attribute lookup. Any possible binding (an import, an
// alias, a parameter or an assignment) suppresses the hint. This deliberately
// trades missed cases for fewer false alarms. It never changes the edit.
void notePythonImports(json& result, const std::string& path, const std::string& text) {
    if (text.size() > 256 * 1024 || path.size() < 3 || path.compare(path.size() - 3, 3, ".py") != 0) return;
    static const std::set<std::string> modules{
        "argparse", "collections", "csv", "datetime", "functools", "hashlib", "io", "itertools",
        "json", "logging", "math", "os", "pathlib", "random", "re", "shutil", "subprocess", "sys",
        "tempfile", "time", "typing", "unittest", "urllib", "uuid", "warnings", "zipfile"};
    std::map<std::string, bool> lookups;
    const auto identifier = [](unsigned char c) { return std::isalnum(c) || c == '_' || c >= 128; };
    bool importLine = false;
    for (size_t i = 0; i < text.size();) {
        if (text[i] == '#') {
            i = text.find('\n', i);
        } else if (text[i] == '"' || text[i] == '\'') {
            const char quote = text[i];
            const size_t width = i + 2 < text.size() && text[i + 1] == quote && text[i + 2] == quote ? 3 : 1;
            const std::string delimiter(width, quote);
            i += width;
            while (i < text.size() && text.compare(i, width, delimiter) != 0) i += text[i] == '\\' ? 2 : 1;
            i += width;
        } else if (identifier(text[i])) {
            const size_t begin = i++;
            while (i < text.size() && identifier(text[i])) ++i;
            if (i - begin > 12 || (begin && text[begin - 1] == '.')) continue;
            const auto name = text.substr(begin, i - begin);
            if (name == "from" || name == "import") importLine = true;
            if (!modules.count(name)) continue;
            auto& onlyLookups = lookups.emplace(name, true).first->second;
            if (importLine || i == text.size() || text[i] != '.') onlyLookups = false;
        } else {
            if (text[i] == '\n' || text[i] == ';') importLine = false;
            ++i;
        }
    }
    std::string missing;
    for (const auto& [name, unbound] : lookups) {
        if (unbound) missing += (missing.empty() ? "" : ", ") + name;
    }
    if (!missing.empty()) {
        result["check_imports"] = missing;
        result["note"] = "The saved file uses " + missing + " without an apparent import or definition. "
                         "Check for a NameError now. Add missing imports with file_edit and test the changed path.";
    }
}

} // namespace

ToolInfo FileIOTools::fileWrite() {
    return fileWrite({});
}

ToolInfo FileIOTools::fileWrite(std::function<bool()> createOnly) {
    ToolInfo info;
    info.name = "file_write";
    info.shortDescription =
        "Write a file, creating parent folders. Replaces unless append is true. Read again if "
        "the file changed.";
    info.description =
        "Write content to a file, creating parent directories. Replaces the file "
        "unless append is true, which adds to its end so a long file can go in "
        "parts. Rejected if the file changed since the last file_read: re-read it first.";
    info.policy = ToolPolicy::CONFIRM;
    info.parameters = {
        {"path", ToolParamType::STRING, /*required=*/true, "Path of the file to write"},
        {"content", ToolParamType::STRING, /*required=*/true, "The text to write"},
        {"append", ToolParamType::BOOLEAN, /*required=*/false,
         "Add to the end instead of replacing (default false)"},
        {"new_line", ToolParamType::BOOLEAN, /*required=*/false,
         "With append, to add a line: start it on a new line. Not for parts of one file"},
    };
    info.callback = [createOnly = std::move(createOnly)](const json& args) {
        return doFileWrite(args, createOnly && createOnly());
    };
    info.grantScope = [](const json& args) { return changeScope(args.value("path", "")); };
    info.grantFamily = kFileChangeFamily;
    info.draftArgument = "content";
    info.draftTarget = [](const json& written) {
        const std::string path = paths::expandUser(written.value("path", ""));
        return path.empty() ? path : absoluteResultPath(path);
    };
    return info;
}

std::string FileIOTools::breakBeforeAppend(const std::string& existing, const std::string& content) {
    if (existing.empty() || content.empty()) return "";
    const char last = existing.back();
    if (last == '\n' || last == '\r' || content.front() == '\n' || content.front() == '\r') return "";
    return lineBreaksOf(existing).crlfFile() ? "\r\n" : "\n";
}

FileIOTools::AppendLanding FileIOTools::appendLanding(const std::string& path, const std::string& content,
                                                      bool newLine) {
    AppendLanding landing;
    const std::string expanded = paths::expandUser(path);
    std::error_code ec;
    if (expanded.empty() || !fs::is_regular_file(fs::u8path(expanded), ec) || ec) return landing;
    std::string existing;
    if (!readWholeFile(expanded, existing) || existing.empty()) return landing;
    landing.fileHasText = true;
    std::string body = existing;
    if (!body.empty() && body.back() == '\n') body.pop_back();
    if (!body.empty() && body.back() == '\r') body.pop_back();
    const size_t cut = body.find_last_of('\n');
    landing.lastLine = cut == std::string::npos ? body : body.substr(cut + 1);
    const bool endsInBreak = existing.back() == '\n' || existing.back() == '\r';
    const bool startsWithBreak = !content.empty() && (content.front() == '\n' || content.front() == '\r');
    landing.newLine = endsInBreak || startsWithBreak || (newLine && !breakBeforeAppend(existing, content).empty());
    return landing;
}

json FileIOTools::doFileWrite(const json& args, bool createOnly) {
    try {
        const std::string path = paths::expandUser(args.value("path", ""));
        if (path.empty()) {
            return json{{"error", "path is required"}};
        }

        if (!args.contains("content") || !args["content"].is_string()) {
            return json{{"error", "content is required and must be a string"}};
        }
        const std::string& given = args["content"].get_ref<const std::string&>();
        const bool append = args.value("append", false);

        const std::string notAFile = notAFileReason(path);
        if (!notAFile.empty()) return json{{"error", notAFile}};

        const std::string credential = credentialFileReason(path);
        const bool settings = !credential.empty() && isCredentialSettingsFile(path);
        const std::string refused = settings ? credentialSettingsWriteReason(path, append) : credential;
        if (!refused.empty()) return json{{"error", refused}};
        const std::string protectedWrite = protectedWriteReason(path);
        if (!protectedWrite.empty()) return json{{"error", protectedWrite}};
        const std::string repeated = repeatedWorkingFolderReason(path);
        if (!repeated.empty()) return json{{"error", repeated}};

        FileStateTracker& tracker = FileStateTracker::instance();
        bool recreated = false;
        bool keepCrlf = false;
        std::error_code existsEc;
        const bool exists = fs::exists(fs::u8path(path), existsEc);
        const bool settingsFile = settings || isSettingsFile(path);
        const bool marked = (settings || holdsSettingValues(path)) && standsInForHidden(given);
        const auto rejectMarker = [&] {
            return json{{"error", "Not written. A marker such as [redacted] or [hidden] stands in for a hidden value. "
                                  "Provide the actual value, leave it empty, or use file_edit to keep unchanged lines."},
                        {"error_type", "redacted_secret"}, {"path", path}};
        };
        if (marked && (append || !exists || existsEc)) return rejectMarker();
        if (exists && !existsEc) {
            if (createOnly) return json{{"error", "Not written. The file already exists: " + path}};
            const auto divergence = tracker.checkFile(path);
            if (divergence.diverged) {
                return staleRejection(path, "file_write", divergence);
            }
            if (marked || (!append && given.find("[redacted]") != std::string::npos)) {
                std::string current;
                if (!readWholeFile(path, current)) {
                    return json{{"error", "Cannot read " + path +
                                          " to check what the write would replace. Nothing was written."}};
                }
                if (marked) {
                    const TextKind kind = textKind(current.substr(0, 8192));
                    if (kind == TextKind::Utf16 || kind == TextKind::Binary || !keepsLiteralMarkers(current, given)) {
                        return rejectMarker();
                    }
                } else {
                    const std::string masked = maskedSecretReason(path, current, "", given);
                    if (!masked.empty()) {
                        return json{{"error", masked}, {"error_type", "redacted_secret"}, {"path", path}};
                    }
                }
            }
            if (given.find('\n') != std::string::npos && given.find('\r') == std::string::npos) {
                LineBreaks existing;
                if (!lineBreaksOfFile(path, existing)) {
                    return json{{"error", "Cannot read " + path + " to keep its line endings. Nothing was written."}};
                }
                keepCrlf = existing.crlfFile();
            }
        } else if (!existsEc) {
            // A prior shell write may have an Undo entry but no file-tool record.
            if (auto* turn = FileChangeScope::current()) turn->noteRead(path, "");
            if (tracker.hasRecord(path)) {
                // Report that the write brought back a file the user removed.
                recreated = true;
                tracker.forget(path);
            }
        }

        const fs::path filePath = fs::u8path(path);
        const std::string converted = keepCrlf ? lfToCrlf(given) : std::string();
        const std::string& content = keepCrlf ? converted : given;

        std::string whole;
        std::error_code readEc;
        if (append && fs::exists(filePath, readEc) && !readEc && !readWholeFile(path, whole)) {
            return json{{"error", "Cannot read " + path + " to add to its end. Nothing was written."}};
        }
        // The end of a file with hidden values can't be seen, so an added setting always gets its own line.
        if (append && settingsFile && !whole.empty()) {
            const TextKind kind = textKind(whole.substr(0, 8192));
            if (kind == TextKind::Utf16 || kind == TextKind::Binary) {
                return json{{"error", "Cannot append plain text to a UTF-16 or binary file. Nothing was written."}};
            }
            const std::string reason = encodingChangeReason(path, whole, content, "file_write");
            if (!reason.empty()) return json{{"error", reason}};
        }
        const bool newLine = append && (settings || args.value("new_line", false));
        const std::string lineBreak = newLine ? breakBeforeAppend(whole, content) : std::string();
        whole += lineBreak;
        whole += content;
        if (createOnly) {
            saveNewFile(path, whole, "file_write");
        } else {
            const auto writeError = recordedWrite(path, "file_write", whole, [&] {
                if (filePath.has_parent_path()) {
                    std::error_code ec;
                    fs::create_directories(filePath.parent_path(), ec);
                    if (ec) return "Failed to create parent directories: " + ec.message();
                }
                return replaceFileContents(path, whole);
            });
            if (!writeError.empty()) return json{{"error", writeError}};
        }

        tracker.recordWrite(path, whole);

        json result{
            {"success", true},
            {"path", absoluteResultPath(path)},
            {"bytes_written", static_cast<int>(lineBreak.size() + content.size())},
            {"content_hash", shortHash(FileStateTracker::hashContent(whole))},
        };
        if (append) result["file_bytes"] = static_cast<int>(whole.size());
        if (!lineBreak.empty()) result["line_break_added"] = true;
        if (keepCrlf) result["line_endings"] = "crlf";
        if (recreated) result["recreated"] = true;
        notePythonImports(result, path, whole);
        return result;
    } catch (const std::exception& e) {
        return json{{"error", std::string("file_write failed: ") + e.what()}};
    }
}

// ---------------------------------------------------------------------------
// fileEdit
// ---------------------------------------------------------------------------

ToolInfo FileIOTools::fileEdit() {
    ToolInfo info;
    info.name = "file_edit";
    info.shortDescription =
        "Replace one exact, unique match. Include enough context. Read again if the file "
        "changed.";
    info.description =
        "Replace text in a file. old_string must match exactly one place: include "
        "enough surrounding lines to make it unique. If it doesn't, or the file "
        "changed after the last file_read, the file is left untouched.";
    info.policy = ToolPolicy::CONFIRM;
    info.parameters = {
        {"path", ToolParamType::STRING, /*required=*/true,
         "File to edit"},
        {"old_string", ToolParamType::STRING, /*required=*/true,
         "The exact text to replace"},
        {"new_string", ToolParamType::STRING, /*required=*/true,
         "The text to put in its place"},
    };
    info.callback = doFileEdit;
    info.grantScope = [](const json& args) { return changeScope(args.value("path", "")); };
    info.grantFamily = kFileChangeFamily;
    return info;
}

namespace {
/// For each line of `given`, the line of `wanted` it is, or npos. Where a hidden line could stand for
/// two different values, `unclear` is set: the longest common run of lines decides, and only when every
/// such run agrees.
std::vector<size_t> linesKept(const std::vector<std::string>& given, const std::vector<std::string>& wanted,
                              const std::vector<std::string>& real, bool& unclear) {
    constexpr size_t kNone = std::string::npos;
    const size_t rows = given.size(), cols = wanted.size();
    std::vector<size_t> kept(rows, kNone);
    std::vector<std::vector<std::uint32_t>> before(rows + 1, std::vector<std::uint32_t>(cols + 1, 0));
    auto after = before;
    for (size_t n = 0; n < rows; ++n) {
        for (size_t k = 0; k < cols; ++k) {
            before[n + 1][k + 1] = given[n] == wanted[k] ? before[n][k] + 1 : std::max(before[n][k + 1], before[n + 1][k]);
        }
    }
    for (size_t n = rows; n-- > 0;) {
        for (size_t k = cols; k-- > 0;) {
            after[n][k] = given[n] == wanted[k] ? after[n + 1][k + 1] + 1 : std::max(after[n + 1][k], after[n][k + 1]);
        }
    }
    size_t next = 0;
    for (size_t n = 0; n < rows; ++n) {
        std::vector<size_t> could;
        size_t same = 0, only = kNone;
        for (size_t k = 0; k < cols; ++k) {
            if (given[n] != wanted[k]) continue;
            ++same;
            only = k;
            if (before[n][k] + 1 + after[n + 1][k + 1] == before[rows][cols]) could.push_back(k);
        }
        if (same == 0) continue;
        if (could.empty() && same == 1) could.push_back(only);  // moved to another place
        const bool hidden = std::any_of(wanted.begin(), wanted.end(), [&](const std::string& line) {
            return line == given[n] && real[static_cast<size_t>(&line - wanted.data())] != line;
        });
        if (hidden && (could.empty() || std::any_of(could.begin(), could.end(),
                                                    [&](size_t k) { return real[k] != real[could.front()]; }) ||
                       static_cast<size_t>(std::count(given.begin(), given.end(), given[n])) > same)) {
            unclear = true;
            return kept;
        }
        if (could.empty()) continue;
        const auto later = std::find_if(could.begin(), could.end(), [&](size_t k) { return k >= next; });
        kept[n] = later == could.end() ? could.front() : *later;
        next = kept[n] + 1;
    }
    return kept;
}

/// file_edit for a file whose values a read hides; `view` is that read's text. Whole lines are matched as
/// shown, and a line kept as shown stays exactly as it is on disk. No error repeats the file's text.
json editHiddenSettings(const std::string& path, const std::string& content, const std::string& view,
                        const std::string& oldStr, const std::string& newStr) {
    FileStateTracker& tracker = FileStateTracker::instance();
    const auto divergence = tracker.check(path, content);
    if (divergence.diverged) return staleRejection(path, "file_edit", divergence);
    const auto refuse = [&](const std::string& why) {
        return json{{"error", why + " Nothing was written."}, {"error_type", "redacted_secret"}, {"path", path},
                    {"replacements", 0}};
    };

    const auto disk = linesWithBreaks(content);
    const auto shown = linesWithBreaks(view);
    std::vector<std::string> wanted, given;
    for (const auto& line : linesWithBreaks(oldStr)) wanted.push_back(line.first);
    for (const auto& line : linesWithBreaks(newStr)) given.push_back(line.first);
    // Every line that differs from the disk must say so, or the two are out of step.
    bool inStep = disk.size() == shown.size();
    for (size_t n = 0; inStep && n < disk.size(); ++n) {
        inStep = disk[n].first == shown[n].first || standsInForHidden(shown[n].first) ||
                 shown[n].first.find("[redacted") != std::string::npos;
    }
    if (!inStep || wanted.empty()) return refuse("The lines of " + path + " can't be matched to what file_read shows.");
    constexpr size_t kLargestCompare = 4u * 1024u * 1024u;
    if ((wanted.size() + 1) * (given.size() + 1) > kLargestCompare) return refuse("That edit is too long to check. Change fewer lines at once.");

    // The first line may come without its indent, as a snippet often does.
    std::vector<size_t> places;
    for (const bool looseIndent : {false, true}) {
        for (size_t at = 0; at + wanted.size() <= shown.size(); ++at) {
            const std::string& top = shown[at].first;
            bool fits = top == wanted[0] ||
                        (looseIndent && !wanted[0].empty() && top.size() > wanted[0].size() &&
                         top.find_first_not_of(" \t") == top.size() - wanted[0].size() &&
                         top.compare(top.size() - wanted[0].size(), std::string::npos, wanted[0]) == 0);
            for (size_t k = 1; fits && k < wanted.size(); ++k) fits = shown[at + k].first == wanted[k];
            if (fits) places.push_back(at);
        }
        if (!places.empty()) break;
    }
    if (places.empty()) {
        return refuse("old_string isn't in " + path + " as file_read shows it. Some of its values are hidden, so copy "
                      "whole lines from file_read.");
    }
    if (places.size() > 1) {
        return refuse("old_string fits more than one place in " + path + ". Add enough of the lines around it to fit one place.");
    }
    const size_t at = places[0], until = at + wanted.size();
    if (!given.empty() && shown[at].first != wanted[0]) {
        given[0].insert(0, shown[at].first, 0, shown[at].first.size() - wanted[0].size());
    }
    wanted[0] = shown[at].first;

    std::vector<std::string> real;
    for (size_t k = at; k < until; ++k) real.push_back(disk[k].first);
    bool unclear = false;
    const auto kept = linesKept(given, wanted, real, unclear);
    if (unclear) {
        return refuse("The new text keeps a hidden value that could be more than one of those in " + path + ". Change one "
                      "entry at a time, with only its own lines in old_string.");
    }
    std::vector<size_t> placeOf(wanted.size(), std::string::npos);
    size_t valuesKept = 0;
    for (size_t n = 0; n < given.size(); ++n) {
        if (kept[n] == std::string::npos) {
            if (standsInForHidden(given[n])) {
                return refuse("The new text has a marker for a hidden value"
                              " on a line that isn't in old_string as shown, so there is no value to keep. Give the "
                              "real value, or ask the user to fill it in.");
            }
            continue;
        }
        placeOf[kept[n]] = n;
        if (real[kept[n]] != wanted[kept[n]]) ++valuesKept;
    }
    // A value over several lines is kept or replaced whole, or part of the old one would stay behind.
    // A blank row inside a block can be visible between its masked lines.
    std::vector<bool> continues(shown.size() + 1, false);
    for (size_t n = shown.size(); n-- > 0;) {
        continues[n] = (shown[n].first == kHiddenRest && disk[n].first != kHiddenRest) ||
                       (continues[n + 1] && shown[n].first.find_first_not_of(" \t") == std::string::npos);
    }
    for (size_t head = 0; head < until; ++head) {
        if (continues[head] || !continues[head + 1]) continue;
        size_t end = head + 1;
        while (continues[end]) ++end;
        if (end <= at) continue;
        const size_t from = std::max(head, at), to = std::min(end, until);
        size_t stays = 0, blanks = 0;  // a new value's blank row may match the old one's
        bool together = true;
        for (size_t line = from; line < to; ++line) {
            const size_t n = placeOf[line - at];
            if (n == std::string::npos) continue;
            ++(shown[line].first.find_first_not_of(" \t") == std::string::npos ? blanks : stays);
            if (line > from && placeOf[line - 1 - at] + 1 != n) together = false;
            if (line == from && head < at && n != 0) together = false;
            if (line + 1 == until && end > until && n + 1 != given.size()) together = false;
        }
        const bool all = stays + blanks == to - from && together;
        const bool none = stays == 0 && from == head && to == end;
        if (!all && !none) {
            return refuse("A value in " + path + " runs over several lines (each further line shows as " +
                          std::string(kHiddenRest) + "). Put all of its lines in old_string, and either keep them all "
                          "or give the whole new value.");
        }
    }

    const std::string newline = lineBreaksOf(content).crlfFile() ? "\r\n" : "\n";
    std::string whole;
    for (size_t n = 0; n < at; ++n) whole += disk[n].first + disk[n].second;
    for (size_t n = 0; n < given.size(); ++n) {
        whole += kept[n] == std::string::npos ? given[n] : real[kept[n]];
        whole += n + 1 == given.size() ? disk[until - 1].second : newline;
    }
    for (size_t n = until; n < disk.size(); ++n) whole += disk[n].first + disk[n].second;
    const auto writeError = recordedWrite(path, "file_edit", whole, [&] { return replaceFileContents(path, whole); });
    if (!writeError.empty()) return json{{"error", writeError}};
    tracker.recordWrite(path, whole);
    return json{{"success", true}, {"path", absoluteResultPath(path)}, {"replacements", 1},
                {"hidden_values_kept", valuesKept},
                {"content_hash", shortHash(FileStateTracker::hashContent(whole))}};
}

json editCredentialSettings(const std::string& path, const std::string& oldStr, const std::string& newStr) {
    std::string content;
    const std::string failed = openCredentialSettings(path, content);
    if (!failed.empty()) return json{{"error", failed}};
    const std::string reason = encodingChangeReason(path, content, newStr, "file_edit");
    if (!reason.empty()) return json{{"error", reason}};
    return editHiddenSettings(path, content, credentialSettingNames(content), oldStr, newStr);
}
}  // namespace

json FileIOTools::doFileEdit(const json& args) {
    try {
        const std::string path = paths::expandUser(args.value("path", ""));
        if (path.empty()) {
            return json{{"error", "path is required"}};
        }

        std::string oldStr = args.value("old_string", "");
        if (oldStr.empty()) {
            return json{{"error", "old_string is required and must not be empty"}};
        }

        std::string newStr = args.value("new_string", "");

        const std::string notAFile = notAFileReason(path);
        if (!notAFile.empty()) return json{{"error", notAFile}};

        const std::string credential = credentialFileReason(path);
        const bool settings = !credential.empty() && isCredentialSettingsFile(path);
        if (!credential.empty() && !settings) return json{{"error", credential}};
        const std::string protectedWrite = protectedWriteReason(path);
        if (!protectedWrite.empty()) return json{{"error", protectedWrite}};
        if (settings) return editCredentialSettings(path, oldStr, newStr);

        std::string content;
        if (!readWholeFile(path, content)) {
            return json{{"error", "Cannot open file: " + path}};
        }
        const std::string reason = encodingChangeReason(path, content, newStr, "file_edit");
        if (!reason.empty()) return json{{"error", reason}};

        const LineBreaks breaks = lineBreaksOf(content);
        const bool crlfFile = breaks.crlfFile();
        const std::string contentLf = breaks.crlf > 0 ? crlfToLf(content) : std::string();
        const std::string& shown = crlfFile ? contentLf : content;
        const std::string oldLf = crlfToLf(oldStr);
        const std::string newLf = crlfToLf(newStr);

        // What an error may repeat back: the text as file_read shows it.
        const auto readable = [&] { return isSettingsFile(path) ? redactConfigSecrets(shown, true) : shown; };

        // A read may have hidden values, even if they came from a different file.
        if (isSettingsFile(path) && (standsInForHidden(oldStr) || standsInForHidden(newStr))) {
            return editHiddenSettings(path, content, redactConfigSecrets(content, true), oldStr, newStr);
        }
        // A literal marker elsewhere in old_string does not supply a value
        // for another field. Require the same unchanged lines as file_write.
        const bool addsMarker = holdsSettingValues(path) && standsInForHidden(newStr) &&
                                !keepsLiteralMarkers(oldStr, newStr);
        const std::string masked = addsMarker
            ? "The new text has a marker such as [redacted], which stands in for a value hidden from you. Give the real "
              "value, or ask the user to fill it in."
            : maskedSecretReason(path, content, oldStr, newStr);
        if (!masked.empty()) {
            return json{{"error", masked}, {"error_type", "redacted_secret"}, {"path", path}};
        }

        FileStateTracker& tracker = FileStateTracker::instance();
        const auto divergence = tracker.check(path, content);
        if (divergence.diverged) {
            json rejection = staleRejection(path, "file_edit", divergence);
            rejection.update(excerptAround(readable(), anchorLineFor(shown, oldLf)));
            // Handing the content back is a read, so re-anchor — otherwise the
            // ledger keeps the superseded hash and the corrected retry is
            // rejected as stale too. file_write stays strict: it names no
            // old_string, so a blind retry would clobber the newer contents.
            tracker.recordRead(path, content);
            return rejection;
        }

        // old_string must identify exactly one place. Replacing the first of
        // several edits the wrong region; replacing all of them edits regions
        // the model never named. Both report success, so ambiguity is an error.
        // Mixed endings: the bytes as given first, so an exact edit touches nothing else.
        bool matchedLf = breaks.crlf > 0 && !breaks.mixed();
        auto offsets = matchedLf ? matchOffsets(contentLf, oldLf)
                                 : matchOffsets(content, breaks.mixed() ? oldStr : oldLf);
        if (offsets.empty() && breaks.mixed()) {
            offsets = matchOffsets(contentLf, oldLf);
            matchedLf = !offsets.empty();
        }
        const std::string& searched = matchedLf ? contentLf : content;

        if (offsets.empty()) {
            // A silent no-op is the failure mode this tool exists to avoid:
            // say what did not match and what to do about it.
            std::string hint;
            if (collapseWhitespace(content).find(collapseWhitespace(oldLf)) !=
                std::string::npos) {
                const auto blanks = blankLineHint(shown, oldLf);
                hint = " A whitespace-insensitive match does exist.";
                if (!blanks.empty()) {
                    hint += " Only the blank line counts differ." + blanks;
                } else {
                    hint += " Check indentation, tabs, spaces and line endings in old_string.";
                }
                hint += " Use a smaller unique edit instead of replacing the whole file.";
            }
            // A second layer of JSON escaping can turn a whole source
            // file into one line. Diagnose it, but never unescape edits:
            // literal backslashes may be significant in either argument.
            if (oldLf.find("\\n") != std::string::npos && oldLf.find('\n') == std::string::npos) {
                const auto decoded = json::parse("\"" + oldLf + "\"", nullptr, false);
                if (decoded.is_string() && shown.find(decoded.get_ref<const std::string&>()) != std::string::npos) {
                    hint = " old_string is double-escaped. Use actual line breaks and quotes in both strings. "
                           "Retry with just the smallest unique lines that need changing.";
                }
            }
            json result = json{
                {"error", "old_string not found in file: " + path +
                              " — no replacement was made and the file is "
                              "unchanged." + hint +
                              " The current content is included as "
                              "current_content; copy old_string verbatim "
                              "from it."},
                {"path", path},
                {"replacements", 0},
            };
            result.update(excerptAround(readable(), anchorLineFor(shown, oldLf)));
            return result;
        }

        if (offsets.size() > 1) {
            std::string lineList;
            json matchLines = json::array();
            for (const auto offset : offsets) {
                const int lineNo = lineOfOffset(searched, offset);
                matchLines.push_back(lineNo);
                if (!lineList.empty()) lineList += ", ";
                lineList += std::to_string(lineNo);
            }
            json result = json{
                {"error", "Ambiguous edit: old_string matches " +
                              std::to_string(offsets.size()) + " locations in " +
                              path + " (lines " + lineList +
                              ") — nothing was written, because there is no way "
                              "to tell which one you meant. Extend old_string "
                              "with enough surrounding lines to match exactly "
                              "one location, then reissue the edit."},
                {"ambiguous", true},
                {"path", path},
                {"replacements", 0},
                {"match_lines", matchLines},
            };
            result.update(excerptAround(readable(), lineOfOffset(searched, offsets[0])));
            return result;
        }

        if (matchedLf) {
            const size_t from = rawOffset(content, offsets[0]);
            const size_t to = rawOffset(content, offsets[0] + oldLf.size());
            content.replace(from, to - from, crlfFile ? lfToCrlf(newLf) : newLf);
        } else if (breaks.mixed()) {
            content.replace(offsets[0], oldStr.size(), newStr);
        } else {
            content.replace(offsets[0], oldLf.size(), newLf);
        }
        const int replacements = 1;

        const auto writeError =
            recordedWrite(path, "file_edit", content, [&] { return replaceFileContents(path, content); });
        if (!writeError.empty()) return json{{"error", writeError}};

        tracker.recordWrite(path, content);

        json result{
            {"success", true},
            {"path", absoluteResultPath(path)},
            {"replacements", replacements},
            {"content_hash", shortHash(FileStateTracker::hashContent(content))},
        };
        if (crlfFile) result["line_endings"] = "crlf";
        notePythonImports(result, path, content);
        return result;
    } catch (const std::exception& e) {
        return json{{"error", std::string("file_edit failed: ") + e.what()}};
    }
}

// ---------------------------------------------------------------------------
// fileSearch
// ---------------------------------------------------------------------------

ToolInfo FileIOTools::fileSearch(std::chrono::milliseconds timeLimit) {
    ToolInfo info;
    info.name = "file_search";
    info.shortDescription =
        "Find files by glob, content or age. Patterns containing / match relative paths. "
        "Git-ignored files and .git are skipped.";
    info.description =
        "Find files by name, text or age. Skip .git and ignored files. Text ignores case if no exact match. "
        "Use largest for disk usage.";
    info.policy = ToolPolicy::ALLOW;
    info.parameters = {
        {"pattern", ToolParamType::STRING, /*required=*/true,
         "Name glob (*, ?, [abc]). Use / for paths and ** for folders, e.g. src/**/*.h. A full path sets the folder."},
        {"path", ToolParamType::STRING, /*required=*/false,
         "Search folder (default current directory)"},
        {"content_pattern", ToolParamType::STRING, /*required=*/false,
         "Literal text to find in files"},
        {"max_results", ToolParamType::INTEGER, /*required=*/false,
         "Default: 50"},
        {"recent_days", ToolParamType::INTEGER, false,
         "Modified in the last 1-36500 days, newest first with size and age. No content_pattern. Limit 200."},
        {"largest", ToolParamType::BOOLEAN, /*required=*/false,
         "Largest folders and files under path, sizes and counts in about 20 s. Includes ignored files. "
         "Match names ignoring case (* or *.mp4). No content_pattern or recent_days."},
    };
    info.callback = [timeLimit](const json& args) { return doFileSearch(args, timeLimit); };
    return info;
}

FileSearchScope fileSearchScope(const std::string& path, std::string pattern,
                                const std::function<bool(const std::string&)>& outsideShare) {
    FileSearchScope scope;
#ifdef _WIN32
    // On Windows `\` separates folders; the glob escape it would be elsewhere has no use here.
    std::replace(pattern.begin(), pattern.end(), '\\', '/');
#endif
    scope.absolutePattern = !pattern.empty() && fs::u8path(pattern).is_absolute();
    if (!scope.absolutePattern) {
        scope.target = paths::expandUser(path);
        scope.pattern = pattern;
        return scope;
    }
    // The folders before the first wildcard are the root; the rest is matched under it.
    std::string dir;
    std::string rest;
    bool wild = false;
    for (const fs::path& part : fs::u8path(pattern)) {
        const std::string piece = part.generic_u8string();
        if (piece.empty()) continue;
        if (piece == "/") {
            if (dir.empty() || dir.back() != '/') dir += '/';
            continue;
        }
        wild = wild || piece.find_first_of("*?[") != std::string::npos;
        std::string& side = wild ? rest : dir;
        if (!side.empty() && side.back() != '/') side += '/';
        side += piece;
    }
    if (!wild) {
        std::error_code dirEc;
        if (!(outsideShare && outsideShare(dir)) && fs::is_directory(fs::u8path(dir), dirEc)) {
            scope.target = dir;
            scope.error = "pattern " + pattern +
                          " names a folder. Pass it as path and a pattern such as * to list what is in it.";
            return scope;
        }
        scope.target = dir;
        scope.singleFile = true;
        return scope;
    }
    scope.target = dir;
    scope.pattern = rest;
    return scope;
}

json FileIOTools::doFileSearch(const json& args, std::chrono::milliseconds timeLimit) {
    const auto deadline = std::chrono::steady_clock::now() + timeLimit;
    try {
        static constexpr size_t kMaxPatternBytes = 512;

        std::string pattern = args.value("pattern", "");
        if (pattern.empty()) {
            return json{{"error", "pattern is required"}};
        }
        if (pattern.size() > kMaxPatternBytes) {
            // The matcher's memo table is pattern-length times path-length, so
            // an unbounded pattern is an unbounded allocation per file.
            return json{{"error",
                         "pattern is " + std::to_string(pattern.size()) +
                             " bytes; the limit is " +
                             std::to_string(kMaxPatternBytes) +
                             ". Use a shorter glob and filter the results, or "
                             "pass content_pattern for a substring search."}};
        }

        const FileSearchScope scope = fileSearchScope(args.value("path", "."), pattern);
        if (!scope.error.empty()) return json{{"error", scope.error}};
        if (isUndoStore(scope.target)) {
            return json{{"error", scope.target + " holds GAIA's own copies for undo, which are never searched."}};
        }
        const bool absolutePattern = scope.absolutePattern;
        const std::string searchPath = scope.singleFile ? std::string() : scope.target;
        pattern = scope.pattern;
        std::string contentPattern = args.value("content_pattern", "");
        const bool recent = args.contains("recent_days");
        const bool largest = args.value("largest", false);
        if (largest) {
            if (pattern.rfind("**/", 0) == 0) pattern.erase(0, 3);
            if (scope.singleFile || pattern.find('/') != std::string::npos || !contentPattern.empty() || recent) {
                return json{{"error", "largest takes a file name pattern such as * or *.mp4, a folder in path, and "
                                      "neither content_pattern nor recent_days."}};
            }
        }
        if (recent) {
            const auto& days = args.at("recent_days");
            if (!days.is_number_integer() || days < 1 || days > 36500)
                return json{{"error", "recent_days must be an integer between 1 and 36500."}};
            if (!contentPattern.empty())
                return json{{"error", "Choose recent_days or content_pattern. One counts files, the other counts lines."}};
            if (args.contains("max_results")) {
                const auto& count = args.at("max_results");
                if (!count.is_number_integer() || count < 1 || count > 200)
                    return json{{"error", "Recent searches require max_results between 1 and 200."}};
            }
        }
        // Keep only the newest N throughout the walk. Equal timestamps sort by path.
        const auto now = fs::file_time_type::clock::now();
        const auto cutoff = now - std::chrono::hours(24 * args.value("recent_days", 0));
        using RecentKey = std::pair<fs::file_time_type, std::string>;
        const auto newest = [](const RecentKey& a, const RecentKey& b) {
            return a.first != b.first ? a.first > b.first : a.second < b.second;
        };
        std::map<RecentKey, std::uintmax_t, decltype(newest)> latest(newest);
        int statSkipped = 0;
        int maxResults = args.value("max_results", 50);
        if (maxResults <= 0) maxResults = 50;

        json matches = json::array();
        int total = 0;
        // Lines that differ from content_pattern only in upper and lower case: the answer when none is exact.
        json otherCase = json::array();
        int otherCaseTotal = 0;
        const std::string foldedPattern = utf8CaseFold(contentPattern);
        int ignoredSkipped = 0;
        int unreadableFolders = 0;
        int unreadableFiles = 0;
        int credentialSkipped = 0;
        int tooLargeSkipped = 0;
        bool stopped = false;
        bool outOfTime = false;
        const auto ended = [&] {
            if (!stopped && !outOfTime) {
                stopped = CommandCancelScope::requested();
                outOfTime = !stopped && std::chrono::steady_clock::now() >= deadline;
            }
            return stopped || outOfTime;
        };
        // getline reads a file with no line breaks into one string.
        constexpr std::uintmax_t kMaxSearchedFileBytes = 64u * 1024u * 1024u;

        // Whether file_read refuses `file`. A walk visits a folder's files together, so its folder is checked once.
        fs::path checkedFolder;
        bool folderHoldsCredentials = false;
        const auto holdsCredentials = [&](const fs::path& file, const std::string& filename) {
            if (isCredentialFileName(filename) || isCredentialSettingsName(filename)) return true;
            std::error_code linkEc;
            if (fs::is_symlink(file, linkEc) || linkEc) return !credentialFileReason(file.u8string()).empty();
            if (file.parent_path() != checkedFolder) {
                checkedFolder = file.parent_path();
                folderHoldsCredentials = !credentialFolderOf(checkedFolder.u8string()).empty();
            }
            return folderHoldsCredentials;
        };

        // Records a file whose name matched: as one hit, or as its lines holding content_pattern.
        const auto consider = [&](const fs::path& file, const std::string& filename, const std::string& shown) {
            if (recent) {
                std::error_code ec;
                const auto modified = fs::last_write_time(file, ec);
                if (ec) { ++statSkipped; return; }
                if (modified < cutoff || modified > now) return;
                const auto bytes = fs::file_size(file, ec);
                if (ec) { ++statSkipped; return; }
                ++total;
                latest.emplace(RecentKey{modified, shown}, bytes);
                if (latest.size() > static_cast<size_t>(maxResults)) latest.erase(std::prev(latest.end()));
                return;
            }
            if (contentPattern.empty()) {
                ++total;
                if (static_cast<int>(matches.size()) < maxResults) matches.push_back(json{{"path", shown}});
                return;
            }
            // A match line would hand over what file_read refuses to show.
            if (holdsCredentials(file, filename)) {
                ++credentialSkipped;
                return;
            }
            std::error_code sizeEc;
            const auto bytes = fs::file_size(file, sizeEc);
            if (sizeEc) { ++statSkipped; return; }
            if (bytes > kMaxSearchedFileBytes) {
                ++tooLargeSkipped;
                return;
            }
            std::ifstream in(file);
            if (!in.is_open()) { ++unreadableFiles; return; }
            const bool settingsFile = isSettingsFile(filename);
            std::vector<std::pair<std::string, std::string>> onDisk, masked;
            // A value can be secret because of the lines above it, so the whole file is masked, as in file_read.
            const auto asShown = [&](std::string raw, int number) -> std::string {
                if (onDisk.empty()) {
                    std::string whole;
                    if (!readWholeFile(file.u8string(), whole)) return "[redacted]";
                    onDisk = linesWithBreaks(whole);
                    masked = linesWithBreaks(redactConfigSecrets(whole, true));
                }
                if (!raw.empty() && raw.back() == '\r') raw.pop_back();
                const size_t at = static_cast<size_t>(number) - 1;
                const bool matches = onDisk.size() == masked.size() && at < onDisk.size() && onDisk[at].first == raw;
                return matches ? masked[at].first : "[redacted]";
            };
            std::string line;
            int lineNum = 0;
            while (std::getline(in, line)) {
                ++lineNum;
                if (lineNum % 4096 == 0 && ended()) break;
                const bool exact = line.find(contentPattern) != std::string::npos;
                if (!exact && (total > 0 || utf8CaseFold(line).find(foldedPattern) == std::string::npos)) continue;
                json& found = exact ? matches : otherCase;
                ++(exact ? total : otherCaseTotal);
                if (static_cast<int>(found.size()) < maxResults) {
                    const std::string safe = settingsFile ? asShown(line, lineNum) : line;
                    const std::string context = safe.size() > 200 ? utf8Clip(safe, 200) + "..." : safe;
                    found.push_back(json{{"path", shown}, {"line", lineNum}, {"context", context}});
                }
            }
            if (in.bad() || (in.fail() && !in.eof())) ++unreadableFiles;
        };
        const auto finish = [&](const fs::path& searched) {
            for (const auto& [key, bytes] : latest) {
                using Seconds = std::chrono::seconds;
                const auto age = std::chrono::duration_cast<Seconds>(now.time_since_epoch()) -
                                 std::chrono::duration_cast<Seconds>(key.first.time_since_epoch());
                matches.push_back({{"path", key.second}, {"size_bytes", bytes}, {"age_seconds", age.count()}});
            }
            const bool looser = total == 0 && otherCaseTotal > 0;
            json result{
                {"matches", looser ? otherCase : matches},
                {"searched", searched.generic_u8string()},
                {"total", looser ? otherCaseTotal : total},
                {"ignored_skipped", ignoredSkipped},
            };
            if (looser) result["other_case"] = "No exact match in the lines searched. These matches differ only in case.";
            if (statSkipped > 0) result["metadata_unavailable"] = statSkipped;
            if (credentialSkipped > 0) result["credential_files_skipped"] = credentialSkipped;
            if (tooLargeSkipped > 0) result["files_over_64mb_skipped"] = tooLargeSkipped;
            if (unreadableFolders > 0) result["unreadable_folders"] = unreadableFolders;
            if (unreadableFiles > 0) result["unreadable_files"] = unreadableFiles;
            if (unreadableFolders > 0 || unreadableFiles > 0 || statSkipped > 0) {
                result["incomplete"] = true;
                result["note"] = "Some files or folders could not be checked. There may be more matches.";
            }
            if (stopped) {
                result["incomplete"] = true;
                result["note"] = "The search was stopped before it finished, so there may be more matches.";
            } else if (outOfTime) {
                result["incomplete"] = true;
                result["note"] =
                    "The search reached its " +
                    std::to_string(std::chrono::duration_cast<std::chrono::seconds>(timeLimit).count()) +
                    "-second time limit before every folder was read, so there may be more matches. "
                    "Search a smaller folder with path.";
            }
            return result;
        };

        // A full path to one file is that file: no walk of the folder it sits in.
        if (scope.singleFile) {
            const fs::path file = fs::u8path(scope.target);
            std::error_code fileEc;
            if (fs::is_regular_file(file, fileEc)) {
                consider(file, file.filename().u8string(), file.generic_u8string());
            } else if (fileEc && fileEc != std::errc::no_such_file_or_directory &&
                       fileEc != std::errc::not_a_directory) {
                return json{{"error", "Cannot check " + scope.target + ": " + fileEc.message()}};
            }
            json result = finish(file);
            if (total == 0 && contentPattern.empty() && !result.contains("incomplete")) {
                result["note"] = (recent ? "No recent match at " : "No file at ") + scope.target + ".";
            }
            return result;
        }

        const fs::path searchDir = fs::u8path(searchPath);
        if (!fs::exists(searchDir)) {
            return json{{"error", "Search path does not exist: " + searchPath}};
        }

        if (!fs::is_directory(searchDir)) {
            return json{{"error", "Search path is not a directory: " + searchPath}};
        }

        // The walk never reads the working folder, so another chat may move it once it starts.
        std::error_code absEc;
        const fs::path walkDir = fs::absolute(searchDir, absEc);
        if (absEc) {
            return json{{"error", "Cannot resolve search path " + searchPath + ": " + absEc.message()}};
        }
        // Matches are shown as the path was written: "src/a.cpp" for a search of "src".
        const auto shownPath = [&](const fs::path& entry) {
            if (searchDir.is_absolute()) return entry.generic_u8string();
            return (searchDir / entry.lexically_relative(walkDir)).generic_u8string();
        };

        std::error_code rootEc;
        const fs::path root = fs::canonical(walkDir, rootEc);
        if (rootEc) {
            return json{{"error", "Cannot resolve search path " + searchPath + ": " + rootEc.message()}};
        }
        if (largest) {
            WorkingFolderHandoff::release();
            return diskUsage(root, pattern == "**" || pattern == "*.*" ? "*" : pattern, (std::min)(timeLimit, kDiskUsageTimeLimit),
                             static_cast<size_t>((std::min)(maxResults, 15)));
        }
        // Opening a cloud-only .gitignore can download it. Only ordinary searches need its rules.
        GitignoreMatcher ignore = GitignoreMatcher::forDirectory(walkDir.u8string());
        // By resolved path, not by is_symlink: a Windows junction is not a symlink.
        const auto resolvesInsideRoot = [&root](const fs::path& entry) {
            std::error_code linkEc;
            const fs::path target = fs::canonical(entry, linkEc);
            if (linkEc) return false;
            const fs::path fromRoot = target.lexically_relative(root);
            return !fromRoot.empty() && *fromRoot.begin() != fs::path("..");
        };

        // A pattern with a separator, or one that began as a full path, addresses a path; otherwise a file name.
        const bool pathPattern = absolutePattern || pattern.find('/') != std::string::npos;
        const GlobOptions globOpts{/*pathMode=*/pathPattern,
                                   /*caseInsensitive=*/false};

        WorkingFolderHandoff::release();
        struct Folder {
            fs::directory_iterator entries;
            fs::path visited;
        };
        std::error_code ec;
        fs::directory_iterator first(walkDir, ec), end;
        if (ec) return json{{"error", "Cannot list " + walkDir.generic_u8string() + ": " + ec.message()}};
        std::vector<Folder> folders{{first, {}}};
        const auto enterFolder = [&](const fs::directory_entry& dir) {
            // Junctions, like symlinks, can loop back even when their target stays inside.
            std::error_code statusEc;
            const auto status = dir.symlink_status(statusEc);
            if (fs::is_symlink(status)) return false;
#ifdef _MSC_VER
            if (status.type() == fs::file_type::junction) return false;
#endif
            const fs::path& path = dir.path();
            if (statusEc || !resolvesInsideRoot(path)) {
                ++unreadableFolders;
                return false;
            }
            if (path.filename() == ".git" || (path.filename() == "snapshots" && isUndoStore(path.u8string())))
                return false;
            if (ignore.isIgnored(path.u8string(), /*isDirectory=*/true)) {
                ++ignoredSkipped;
                return false;
            }
            fs::directory_iterator entries(path, statusEc);
            if (statusEc) {
                ++unreadableFolders;
                return false;
            }
            ignore.addFile((path / ".gitignore").u8string());
            folders.push_back({entries, {}});
            return true;
        };

        // Start down the branch to home only through entries the ordinary walk can enter.
        // Compare spellings without probing home or changing the paths used for access checks.
        const auto orderPath = [](const fs::path& path) {
#ifdef _WIN32
            return fs::u8path(detail::lowerAscii(path.u8string()));
#else
            return path;
#endif
        };
        const auto home = orderPath(homeFolder().lexically_normal());
        const auto route = home.lexically_relative(orderPath(walkDir.lexically_normal()));
        if (home.is_absolute() && !route.empty() && *route.begin() != ".." && route != ".") {
            fs::path parent = walkDir;
            for (const auto& part : route) {
                fs::directory_iterator child(parent, ec);
                while (!ec && child != end && orderPath(child->path().filename()) != part && !ended())
                    child.increment(ec);
                if (ec || child == end || ended() || !child->is_directory(ec)) break;
                parent = child->path();
                folders.back().visited = parent;
                if (!enterFolder(*child)) break;
            }
        }

        while (!folders.empty()) {
            auto& folder = folders.back();
            if (folder.entries == end) {
                folders.pop_back();
                continue;
            }
            if (ended()) break;
            const auto entry = *folder.entries;
            folder.entries.increment(ec);
            if (ec) ++unreadableFolders;
            const fs::path& entryPath = entry.path();
            if (entryPath == folder.visited) continue;
            const bool directory = entry.is_directory(ec);
            if (ec) {
                // A dangling link has no file to search.
                std::error_code linkEc;
                if (ec != std::errc::no_such_file_or_directory || !entry.is_symlink(linkEc)) ++statSkipped;
                continue;
            }
            if (directory) {
                enterFolder(entry);
                continue;
            }
            if (!entry.is_regular_file(ec)) {
                if (ec) ++statSkipped;
                continue;
            }

            // A file's own folder was checked on the way in, so only a link can lead out.
            const bool fileLink = entry.is_symlink(ec);
            if (ec) { ++statSkipped; continue; }
            if (fileLink && (!resolvesInsideRoot(entryPath) || isUndoStore(entryPath.u8string()))) continue;

            if (ignore.isIgnored(entryPath.u8string(), /*isDirectory=*/false)) {
                ++ignoredSkipped;
                continue;
            }

            const std::string filename = entryPath.filename().u8string();
            bool nameMatches;
            if (pathPattern) {
                std::error_code relEc;
                fs::path rel = fs::relative(entryPath, root, relEc);
                const std::string relStr =
                    relEc ? entryPath.generic_u8string() : rel.generic_u8string();
                nameMatches = globMatch(pattern, relStr, globOpts);
            } else {
                nameMatches = globMatch(pattern, filename, globOpts);
            }
            if (!nameMatches) continue;

            consider(entryPath, filename, shownPath(entryPath));
        }

        return finish(walkDir);
    } catch (const std::exception& e) {
        return json{{"error", std::string("file_search failed: ") + e.what()}};
    }
}

} // namespace gaia
