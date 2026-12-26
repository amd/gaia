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
#include <regex>
#include <sstream>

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
std::string copyHashed(const fs::path& from, const fs::path* to, std::uintmax_t* size) {
    errno = 0;
    std::ifstream in(from, std::ios::binary);
    if (!in) throw FileChangeError(from.u8string() + ": " + systemError());
    std::ofstream out;
    if (to) {
        out.open(*to, std::ios::binary | std::ios::trunc);
        if (!out) throw FileChangeError(to->u8string() + ": " + systemError());
    }
    Digest sha;
    std::uintmax_t total = 0;
    std::vector<char> block(1024 * 1024);
    while (in) {
        in.read(block.data(), static_cast<std::streamsize>(block.size()));
        const std::streamsize got = in.gcount();
        if (got <= 0) break;
        sha.update(block.data(), static_cast<std::size_t>(got));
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
    if (size) *size = total;
    return sha.hex();
}

// Only this user may look inside; on Windows the profile folder's own access rules say so.
void makePrivateFolder(const fs::path& dir) {
    std::error_code ec;
    const bool made = fs::create_directories(dir, ec);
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

std::optional<std::vector<std::string>> filesPythonSaves(const std::string& command) {
    constexpr std::size_t kMaxCode = 16 * 1024;
    static const std::regex inlinePython(R"re(^\s*(?:python3?|py)(?:\.exe)?\s+(?:-c\s|-?\s*<<))re");
    static const std::regex imports(
        R"re(\bfrom\s+([\w.]+)\s+import\b|\bimport\s+([\w.]+(?:\s+as\s+\w+)?(?:\s*,\s*[\w.]+(?:\s+as\s+\w+)?)*))re");
    static const std::set<std::string> harmless = {
        "calendar", "collections", "csv", "datetime", "decimal", "docx", "functools", "importlib", "itertools", "json",
        "math", "openpyxl", "pdfplumber", "pptx", "pypdf", "re", "statistics", "string", "sys", "textwrap", "time"};
    static const std::regex risky(
        R"re(__|\$\(|`|\b(?:os|system|exec\w*|eval|compile|vars|globals|locals|getattr|import_module|load_module|modules|write\w*|dump|remove|unlink|rename|extract\w*|repair|outfile|\w*[Ww]riter|\w*[Mm]erger)\b)re");
    static const std::regex opens(R"re(\bopen\b)re");
    static const std::regex reads(
        R"re(\bopen\([^(),]{1,300}(?:,\s*['"][rbt]{1,2}['"])?(?:,\s*(?:encoding|newline|errors)\s*=\s*['"][^'"]{0,20}['"])*\s*\))re");
    static const std::regex saves(R"re(\bsave\w*)re");
    static const std::regex saveTo(R"re(\.save\(\s*(?:(r?)(['"])([^'"\n]{1,300})\2|([A-Za-z_]\w*))\s*\))re");
    const auto count = [&](const std::regex& what) {
        return std::distance(std::sregex_iterator(command.begin(), command.end(), what), std::sregex_iterator());
    };
    if (command.size() > kMaxCode || !std::regex_search(command, inlinePython) || std::regex_search(command, risky) ||
        count(opens) != count(reads) || count(saves) != count(saveTo)) {
        return std::nullopt;
    }
    for (std::sregex_iterator m(command.begin(), command.end(), imports), end; m != end; ++m) {
        std::stringstream names((*m)[1].matched ? (*m)[1].str() : (*m)[2].str());
        for (std::string name; std::getline(names, name, ',');) {
            name.erase(0, name.find_first_not_of(" \t"));
            if (!harmless.count(name.substr(0, name.find_first_of(". \t")))) return std::nullopt;
        }
    }
    std::vector<std::string> files;
    for (std::sregex_iterator m(command.begin(), command.end(), saveTo), end; m != end; ++m) {
        std::string raw = (*m)[1].str(), file = (*m)[3].str();
        if ((*m)[4].matched) {
            // `path = r"C:\x.xlsx"`, then save(path): the name must be given its value once, in full.
            const std::string word = "\\b" + (*m)[4].str(), name = word + "\\s*=";
            const std::regex given(name + R"re(\s*(r?)(['"])([^'"\n]{1,300})\2\s*(?:[;\n]|$))re");
            std::smatch value;
            // `for path in`, `as path`, `path += x` and `path, n = f()` would each make it name another file.
            const std::regex rebound("\\b(?:for|as|global)\\s[^\\n:]*" + word + "\\b|" + word +
                                     "\\s*(?:[-+*/%|&@:]+=|,[^\\n()=]*=[^=])");
            if (count(std::regex(name)) != 1 || std::regex_search(command, rebound) ||
                !std::regex_search(command, value, given)) {
                return std::nullopt;
            }
            raw = value[1].str();
            file = value[3].str();
        }
        // The shell or Python would still turn these into something else.
        if (file.find_first_of("$`{%") != std::string::npos) return std::nullopt;
        if (raw.empty() && file.find('\\') != std::string::npos) return std::nullopt;
        files.push_back(file);
    }
    return files;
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

void TurnRecorder::save() {
    const fs::path dir = fs::u8path(dir_);
    makePrivateFolder(dir.parent_path().parent_path());
    makePrivateFolder(dir.parent_path());
    makePrivateFolder(dir);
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
    if (closed_ || known_.count(key)) return false;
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
            makePrivateFolder(fs::u8path(dir_).parent_path().parent_path());
            makePrivateFolder(fs::u8path(dir_).parent_path());
            makePrivateFolder(fs::u8path(dir_));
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
    known_.insert(key);
    return true;
}

void TurnRecorder::capture(const std::string& path, const std::string& tool) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!captureLocked(path, tool, false)) return;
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

bool TurnRecorder::captureFolderFiles(const std::vector<std::string>& paths, const std::string& tool) {
    std::lock_guard<std::mutex> lock(mutex_);
    json& files = manifest_["files"];
    const std::size_t before = files.size();
    try {
        for (const auto& path : paths) captureLocked(path, tool, true);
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
        return false;
    }
    if (files.size() > before) saveOrThrow(files.back()["path"].get<std::string>());
    return true;
}

void TurnRecorder::noteCreated(const std::vector<std::pair<std::string, std::vector<std::string>>>& created,
                               const std::string& tool) {
    std::lock_guard<std::mutex> lock(mutex_);
    std::string last;
    for (const auto& [path, dirs] : created) {
        const fs::path target = realPath(fs::u8path(path));
        if (closed_ || cleanUtf8(target.u8string()) != target.u8string() || !known_.insert(keyOf(target)).second) continue;
        last = target.u8string();
        manifest_["files"].push_back({{"path", last}, {"tool", tool}, {"existed", false},
                                      {"before_blob", nullptr}, {"before_sha256", nullptr}, {"before_size", nullptr},
                                      {"mode", nullptr}, {"created_dirs", dirs},
                                      {"after_exists", nullptr}, {"after_blob", nullptr}, {"after_sha256", nullptr}});
    }
    if (!last.empty()) saveNote();
}

void TurnRecorder::noteUntracked(const std::string& kind, const std::string& detail) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (closed_) return;
    const std::string text = utf8Clip(cleanUtf8(detail), kMaxDetailBytes);
    json& all = manifest_["untracked"];
    // wait_for_condition runs one command many times over.
    if (!all.empty() && all.back()["kind"] == kind && all.back()["detail"] == text) return;
    all.push_back({{"kind", kind}, {"detail", text}, {"paths", json::array()}, {"may_write", true}});
    saveNote();
}

void TurnRecorder::dropUnchangedWatched() {
    json kept = json::array();
    for (auto& entry : manifest_["files"]) {
        const fs::path target = fs::u8path(entry["path"].get<std::string>());
        std::error_code ec;
        if (entry.contains("watched") && entry["existed"] == true && fs::is_regular_file(target, ec) &&
            fs::file_size(target, ec) == entry["before_size"].get<std::uintmax_t>() && !ec) {
            bool same = false;
            try {
                same = copyHashed(target, nullptr, nullptr) == entry["before_sha256"].get<std::string>();
            } catch (const FileChangeError&) {
                same = false;  // unreadable now: keep the copy
            }
            if (same) {
                fs::remove(fs::u8path(dir_) / "blobs" / entry["before_blob"].get<std::string>(), ec);
                continue;
            }
        }
        kept.push_back(std::move(entry));
    }
    manifest_["files"] = std::move(kept);
}

void TurnRecorder::finish() {
    std::lock_guard<std::mutex> lock(mutex_);
    if (closed_) return;
    closed_ = true;
    dropUnchangedWatched();
    if (manifest_["files"].empty() && manifest_["untracked"].empty()) {
        std::error_code ec;
        fs::remove_all(fs::u8path(dir_), ec);
        return;
    }
    const fs::path blobs = fs::u8path(dir_) / "blobs";
    std::size_t position = 0;
    for (auto& entry : manifest_["files"]) {
        const fs::path target = fs::u8path(entry["path"].get<std::string>());
        entry["after_exists"] = false;
        entry["after_blob"] = nullptr;
        entry["after_size"] = nullptr;
        entry["after_sha256"] = nullptr;
        std::error_code ec;
        if (fs::is_regular_file(target, ec)) {
            std::uintmax_t size = fs::file_size(target, ec);
            if (ec) throw FileChangeError(target.u8string() + ": " + ec.message());
            if (size <= kMaxAfterCopyBytes) {
                makePrivateFolder(blobs);
                const std::string name = blobName(position, "after");
                const fs::path copy = blobs / name;
                entry["after_sha256"] = copyHashed(target, &copy, &size);
                entry["after_blob"] = name;
            } else {
                entry["after_sha256"] = copyHashed(target, nullptr, &size);
            }
            entry["after_size"] = size;
            entry["after_exists"] = true;
        }
        ++position;
    }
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
    if (!listing || !FileChangeScope::current()->captureFolderFiles(listing->files, tool)) return std::nullopt;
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
    FolderWatch watch;
    watch.folder = real.u8string();
    watch.tool = tool;
    for (const auto& f : listing->files) watch.files.insert(keyOf(fs::u8path(f)));
    for (const auto& d : listing->dirs) watch.dirs.insert(keyOf(fs::u8path(d)));
    return watch;
}

void noteFolderChanges(const FolderWatch& watch) {
    if (!FileChangeScope::current()) return;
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
