// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "fresh_check.h"

#include <algorithm>
#include <cctype>
#include <cstdint>
#include <chrono>
#include <cstring>
#include <fstream>
#include <random>
#include <iterator>
#include <set>
#include <sstream>
#include <utility>

#include <gaia/process.h>

#ifndef _WIN32
#include <cerrno>
#include <signal.h>
#include <stdlib.h>
#include <unistd.h>
#else
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#endif

namespace gaia::fresh {

namespace fs = std::filesystem;

namespace {

constexpr int kGitTimeoutMs = 120000;
constexpr size_t kListBytes = 16 * 1024 * 1024;
// Limits on what is copied: past them the copy would take too long, and the check is skipped.
constexpr size_t kMaxTrackedFiles = 100000;
constexpr std::uintmax_t kMaxNewFileBytes = 20ull * 1024 * 1024;
constexpr std::uintmax_t kMaxNewFilesBytes = 200ull * 1024 * 1024;
// Free space left on the disk after the copy of the ignored files.
constexpr std::uintmax_t kFreeSpaceMargin = 1024ull * 1024 * 1024;

struct GitOut {
    int exitCode = -1;
    std::string out;
};

GitOut git(const std::string& dir, const std::string& args, size_t maxBytes = kListBytes, int timeoutMs = kGitTimeoutMs) {
    const ProcessResult r = ProcessRunner::run("git -C " + shellQuoted(dir) + " " + args, timeoutMs, "", {}, maxBytes);
    return {r.timedOut ? -1 : r.exitCode, r.stdout_output};
}

// Size and change time: enough to tell that a file was written.
std::string stampOf(const fs::path& p) {
    std::error_code ec;
    const fs::file_status st = fs::symlink_status(p, ec);
    if (ec || !fs::exists(st)) return "-";
    if (fs::is_symlink(st)) return "link:" + fs::read_symlink(p, ec).u8string();
    const auto size = fs::is_regular_file(st) ? fs::file_size(p, ec) : 0;
    const auto time = fs::last_write_time(p, ec).time_since_epoch().count();
    return std::to_string(size) + ":" + std::to_string(static_cast<long long>(time));
}

std::string firstLine(const std::string& text) {
    const size_t end = text.find_first_of("\r\n");
    return end == std::string::npos ? text : text.substr(0, end);
}

std::vector<std::string> splitNul(const std::string& text) {
    std::vector<std::string> out;
    std::string item;
    std::istringstream in(text);
    while (std::getline(in, item, '\0')) {
        if (!item.empty()) out.push_back(item);
    }
    return out;
}

std::string withoutSlash(std::string p) {
    while (!p.empty() && p.back() == '/') p.pop_back();
    return p;
}

std::string slashed(const fs::path& p) { return p.generic_u8string(); }

// Whether `inner` is `outer` or below it (both relative, '/'-separated).
bool within(const std::string& inner, const std::string& outer) {
    return inner == outer || (inner.size() > outer.size() && inner.compare(0, outer.size(), outer) == 0 &&
                              inner[outer.size()] == '/');
}

void collectChanged(const fs::path& root, const fs::path& entry, fs::file_time_type since, size_t& seen, size_t maxSeen,
                    std::vector<std::string>& out) {
    std::error_code ec;
    const std::string rel = slashed(fs::relative(entry, root, ec));
    if (ec || isScratchPath(rel)) return;
    if (fs::is_symlink(entry, ec)) return;
    if (fs::is_regular_file(entry, ec)) {
        ++seen;
        if (fs::last_write_time(entry, ec) > since && !ec) out.push_back(rel);
        return;
    }
    if (!fs::is_directory(entry, ec)) return;
    for (fs::directory_iterator it(entry, fs::directory_options::skip_permission_denied, ec), end; !ec && it != end;
         it.increment(ec)) {
        if (seen >= maxSeen) return;
        collectChanged(root, it->path(), since, seen, maxSeen, out);
    }
}

// Where a copied link should point: one into the project points at the same place in the copy, so
// nothing reached through the copy is the project's. Any other target is kept.
fs::path movedTarget(const fs::path& target, const fs::path& root, const fs::path& dest) {
    if (!target.is_absolute()) return target;
    const std::string t = target.generic_u8string();
    const std::string r = root.generic_u8string();
    if (t == r) return dest;
    if (t.size() > r.size() && t.compare(0, r.size(), r) == 0 && t[r.size()] == '/') {
        return dest / fs::u8path(t.substr(r.size() + 1));
    }
    return target;
}

// A symbolic link at `dst` like the one at `src`, retargeted by movedTarget.
bool copyLink(const fs::path& src, const fs::path& dst, const fs::path& root, const fs::path& dest) {
    std::error_code ec;
    const fs::path target = fs::read_symlink(src, ec);
    if (ec) return false;
    const fs::path moved = movedTarget(target, root, dest);
    if (fs::is_directory(src, ec)) {
        fs::create_directory_symlink(moved, dst, ec);
    } else {
        fs::create_symlink(moved, dst, ec);
    }
#ifdef _WIN32
    // No privilege for a symbolic link: what it points to, copied.
    if (ec) {
        ec.clear();
        fs::copy(src, dst, fs::copy_options::recursive | fs::copy_options::overwrite_existing, ec);
    }
#endif
    return !ec;
}

// Where `path` is in `text` from `from` on (ignoring case on Windows, where paths do); npos when not.
size_t findPath(const std::string& text, const std::string& path, size_t from) {
#ifdef _WIN32
    if (from > text.size()) return std::string::npos;
    const auto same = [](char a, char b) {
        return std::tolower(static_cast<unsigned char>(a)) == std::tolower(static_cast<unsigned char>(b));
    };
    const auto it = std::search(text.begin() + static_cast<long>(from), text.end(), path.begin(), path.end(), same);
    return it == text.end() ? std::string::npos : static_cast<size_t>(it - text.begin());
#else
    return text.find(path, from);
#endif
}

// `text` as UTF-16 (little-endian), as a binary may hold a path.
std::string utf16(const std::string& text) {
    std::string out;
    for (const char16_t c : fs::u8path(text).u16string()) out += {static_cast<char>(c & 0xff), static_cast<char>(c >> 8)};
    return out;
}

// The ways a file may name the project's root (as given, with the system's separators, with '/'), each
// with the copy's in the same form.
using Names = std::vector<std::pair<std::string, std::string>>;
Names rootNames(const fs::path& root, const fs::path& dest) {
    Names names = {{root.u8string(), dest.u8string()}};
    fs::path r = root, d = dest;
    if (r.make_preferred().u8string() != root.u8string()) names.emplace_back(r.u8string(), d.make_preferred().u8string());
    if (root.generic_u8string() != root.u8string()) names.emplace_back(root.generic_u8string(), dest.generic_u8string());
    return names;
}

// A launcher (a binary in an environment's bin or Scripts, whatever made it: pip, uv) names the
// interpreter it starts by its full path in the project, ended however its format ends it (a NUL, a
// quote, a line end, the zip that follows). Only the project's part of each such path is rewritten,
// as where the copy is seen from the launcher's own folder, so what follows is untouched: in a `#!`
// line (quoted or not) of a launcher that knows the word, `<launcher_dir>/…` (pip's; a relative path
// there is read from the working folder), otherwise relative (uv's read it from their own folder).
// Padded with "./" to the same length, so nothing in the binary moves; a `#!` line too short for it
// grows (it is text the launcher reads to its end, before a zip that is found from the file's end).
// False when the project is still named (also as UTF-16): the launcher would start its Python.
bool repointLauncher(std::string& bin, const fs::path& file, const fs::path& dest, const Names& names) {
    const std::string sep(1, static_cast<char>(fs::path::preferred_separator));
    const bool knowsDir = bin.find("<launcher_dir>") != std::string::npos || bin.find(utf16("<launcher_dir>")) != std::string::npos;
    const std::string rel = dest.lexically_relative(file.parent_path()).make_preferred().u8string();
    for (const auto& [from, to] : names) {
        for (size_t at = findPath(bin, from, 0); at != std::string::npos; at = findPath(bin, from, at + 1)) {
            const size_t end = at + from.size();
            if (end >= bin.size() || (bin[end] != '/' && bin[end] != '\\')) continue;  // another name that starts so
            const size_t quote = at >= 1 && bin[at - 1] == '"' ? 1 : 0;
            const bool shebang = at >= 2 + quote && bin.compare(at - 2 - quote, 2, "#!") == 0;
            const std::string head = shebang && knowsDir ? "<launcher_dir>" + sep : "";
            if (rel.empty()) return false;
            if (head.size() + rel.size() > from.size()) {
                if (!shebang) return false;
                bin.replace(at, from.size(), head + rel);
                continue;
            }
            const size_t pad = from.size() - head.size() - rel.size();
            std::string fill;
            for (size_t i = 0; i + 1 < pad; i += 2) fill += "." + sep;
            // An odd one more is a separator after the copy's place: a doubled separator reads as one.
            bin.replace(at, from.size(), head + fill + rel + (pad % 2 ? sep : ""));
        }
    }
    return std::none_of(names.begin(), names.end(), [&](const auto& n) {
        return findPath(bin, n.first, 0) != std::string::npos || findPath(bin, utf16(n.first), 0) != std::string::npos;
    });
}

// Copies `src` to `dst` in this process, but what `leaveOut` names under it (`rel` is `src` relative to
// the project), keeping each file's time (a make in the copy rebuilds what it would in the project). A
// junction (pnpm's links on Windows) is copied as the folder it shows. Each folder copied that is a
// Python environment (it holds a pyvenv.cfg or conda-meta), at any depth and whatever its name, is
// added to `environments` (as it is in the copy): the walk sees every entry, so none is missed. False
// when a part couldn't be copied.
bool copyTree(const fs::path& src, const fs::path& dst, const std::string& rel, const std::vector<std::string>& leaveOut,
              const fs::path& root, const fs::path& dest, std::vector<fs::path>& environments) {
    for (const auto& out : leaveOut) {
        if (within(rel, out)) return true;
    }
    std::error_code ec;
    const fs::file_status st = fs::symlink_status(src, ec);
    if (ec) return false;
    if (fs::is_symlink(st)) return copyLink(src, dst, root, dest);
    if (fs::is_directory(st)) {
        fs::create_directories(dst, ec);
        if (ec) return false;
        for (fs::directory_iterator it(src, fs::directory_options::skip_permission_denied, ec), end; !ec && it != end;
             it.increment(ec)) {
            const std::string name = it->path().filename().u8string();
            if (name == "pyvenv.cfg" || name == "conda-meta") environments.push_back(dst);
            if (!copyTree(it->path(), dst / it->path().filename(), rel + "/" + name, leaveOut, root, dest, environments)) {
                return false;
            }
        }
        return !ec;
    }
#ifdef _WIN32
    // The system's copy, which keeps the time: several times faster than copy_file here.
    return CopyFileW(src.wstring().c_str(), dst.wstring().c_str(), FALSE) != 0;
#else
    fs::copy_file(src, dst, fs::copy_options::overwrite_existing, ec);
    if (!ec) fs::last_write_time(dst, fs::last_write_time(src, ec), ec);
    return !ec;
#endif
}

// A Python environment copied from the project (a virtualenv, a conda environment) still names the
// project's in its scripts (each `#!` line, activate's VIRTUAL_ENV, the launchers on Windows) and the
// project's source in an editable install's .pth: run from the copy, they would start the project's
// Python and import the project's files. Pointed at the copy; a launcher that can't be is removed, and
// returned (relative to `dest`).
std::vector<std::string> pointEnvironmentAtCopy(const fs::path& env, const fs::path& root, const fs::path& dest) {
    std::vector<std::string> removed;
    std::error_code ec;
    const Names names = rootNames(root, dest);
    const auto rewrite = [&](const fs::path& file) {
        if (!fs::is_regular_file(fs::symlink_status(file, ec))) return;
        std::string text;
        {
            std::ifstream in(file, std::ios::binary);
            text.assign(std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>());
        }
        const std::string was = text;
        if (text.find('\0') != std::string::npos) {
            if (!repointLauncher(text, file, dest, names)) {
                fs::remove(file, ec);
                removed.push_back(file.lexically_relative(dest).generic_u8string());
                return;
            }
        } else {
            for (const auto& [from, to] : names) {
                for (size_t at = findPath(text, from, 0); at != std::string::npos; at = findPath(text, from, at + to.size())) {
                    text.replace(at, from.size(), to);
                }
            }
        }
        if (text != was) std::ofstream(file, std::ios::binary | std::ios::trunc) << text;
    };
    std::vector<fs::path> folders = {env / "bin", env / "Scripts", env / "Lib" / "site-packages"};
    for (fs::directory_iterator it(env / "lib", ec), end; !ec && it != end; it.increment(ec)) {
        folders.push_back(it->path() / "site-packages");
    }
    for (const fs::path& folder : folders) {
        ec.clear();
        for (fs::directory_iterator it(folder, ec), end; !ec && it != end; it.increment(ec)) {
            const std::string name = it->path().filename().u8string();
            const std::string ext = it->path().extension().u8string();
            if (folder.filename() != "site-packages" || ext == ".pth" || ext == ".egg-link" ||
                name.rfind("__editable__", 0) == 0) {
                rewrite(it->path());
            }
        }
    }
    return removed;
}

// Adds up the files under `entries` of `root` into `bytes` and `files`, as far as the limits; false
// past them.
bool sizeUp(const fs::path& root, const std::vector<std::string>& entries, std::uintmax_t& bytes, size_t& files,
            std::uintmax_t maxBytes, size_t maxFiles) {
    std::error_code ec;
    const auto tooLarge = [&] { return bytes > maxBytes || files > maxFiles; };
    for (size_t i = 0; i < entries.size() && !tooLarge(); ++i) {
        const fs::path from = root / fs::u8path(entries[i]);
        ++files;
        if (fs::is_regular_file(fs::symlink_status(from, ec))) bytes += fs::file_size(from, ec);
        if (!fs::is_directory(fs::symlink_status(from, ec))) continue;
        for (auto it = fs::recursive_directory_iterator(from, fs::directory_options::skip_permission_denied, ec);
             !ec && it != fs::recursive_directory_iterator() && !tooLarge(); it.increment(ec)) {
            ++files;
            if (it->is_regular_file(ec) && !it->is_symlink(ec)) bytes += it->file_size(ec);
        }
        ec.clear();
    }
    return !tooLarge();
}

// Copies `entries` of `root` into the copy (`leaveOut` under them left out), each added to `into`;
// then points each environment among them at the copy, a launcher that can't be added to `leftOut`.
// "" or why not.
std::string copyEntries(CleanCopy& copy, const std::string& root, const std::vector<std::string>& entries,
                        const std::vector<std::string>& leaveOut, std::vector<std::string>& into) {
    std::error_code ec;
    std::vector<fs::path> environments;
    for (const auto& rel : entries) {
        const fs::path to = fs::u8path(copy.dir) / fs::u8path(rel);
        fs::create_directories(to.parent_path(), ec);
        if (fs::u8path(rel).filename() == "pyvenv.cfg") environments.push_back(to.parent_path());  // a new one
        if (!copyTree(fs::u8path(root) / fs::u8path(rel), to, rel, leaveOut, fs::u8path(root), fs::u8path(copy.dir),
                      environments)) {
            return "could not copy " + rel;
        }
        into.push_back(rel);
    }
    for (const fs::path& env : environments) {
        for (std::string& gone : pointEnvironmentAtCopy(env, fs::u8path(root), fs::u8path(copy.dir))) {
            copy.leftOut.push_back(std::move(gone));
        }
    }
    return "";
}
}  // namespace

std::string shellQuoted(const std::string& path) {
#ifdef _WIN32
    return "\"" + path + "\"";
#else
    std::string out = "'";
    for (const char ch : path) {
        if (ch == '\'') out += "'\\''";
        else out += ch;
    }
    return out + "'";
#endif
}

std::string gitRoot(const std::string& folder) {
    if (folder.empty()) return "";
    const GitOut r = git(folder, "rev-parse --show-toplevel", 65536);
    if (r.exitCode != 0) return "";
    const std::string root = firstLine(r.out);
    // Git names the root with links resolved (macOS: /private/var for /var); commands name it as the
    // folder does, so the root is spelled as that folder's own ancestor.
    std::error_code ec;
    for (fs::path p = fs::u8path(folder).lexically_normal(); !p.empty(); p = p.parent_path()) {
        if (fs::equivalent(p, fs::u8path(root), ec)) {
            // Only a different place in the path is respelled; git's own spelling (C:/x) is kept.
            const std::string spelled = p.generic_u8string();
            const auto same = [](std::string a, std::string b) {
#ifdef _WIN32
                for (std::string* t : {&a, &b}) {
                    std::replace(t->begin(), t->end(), '\\', '/');
                    std::transform(t->begin(), t->end(), t->begin(),
                                   [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
                }
#endif
                return a == b;
            };
            return same(spelled, root) ? root : spelled;
        }
        if (p == p.parent_path()) break;
    }
    return root;
}

std::string headCommit(const std::string& root) {
    const GitOut r = git(root, "rev-parse --verify -q HEAD", 65536);
    return r.exitCode == 0 ? firstLine(r.out) : "";
}

namespace {

std::string trimmedLine(std::istream& in) {
    std::string line;
    if (!std::getline(in, line)) return "";
    while (!line.empty() && (line.back() == '\r' || line.back() == ' ')) line.pop_back();
    return line;
}

// The commit the stash names, read from the repository's own files (the work tree's `.git`, the
// common folder a linked work tree shares, a loose ref, then packed-refs): no process. "none" when
// there is no stash; "" when the files can't tell (a reftable repository), for the caller to ask git.
std::string stashFromFiles(const fs::path& root) {
    std::error_code ec;
    fs::path gitDir = root / ".git";
    if (fs::is_regular_file(gitDir, ec)) {
        std::ifstream in(gitDir, std::ios::binary);
        const std::string line = trimmedLine(in);
        if (line.rfind("gitdir: ", 0) != 0) return "";
        const fs::path named = fs::u8path(line.substr(8));
        gitDir = named.is_absolute() ? named : root / named;
    } else if (!fs::is_directory(gitDir, ec)) {
        return "";
    }
    fs::path common = gitDir;
    {
        std::ifstream in(gitDir / "commondir", std::ios::binary);
        const std::string line = in ? trimmedLine(in) : "";
        if (!line.empty()) {
            const fs::path named = fs::u8path(line);
            common = named.is_absolute() ? named : gitDir / named;
        }
    }
    if (fs::exists(common / "reftable", ec) || !fs::is_directory(common / "refs", ec)) return "";
    {
        std::ifstream in(common / "refs" / "stash", std::ios::binary);
        if (in) {
            const std::string oid = trimmedLine(in);
            return oid.empty() || oid.rfind("ref:", 0) == 0 ? "" : oid;
        }
    }
    std::ifstream packed(common / "packed-refs", std::ios::binary);
    for (std::string line; std::getline(packed, line);) {
        while (!line.empty() && line.back() == '\r') line.pop_back();
        const std::string name = " refs/stash";
        if (line.size() > name.size() && line.compare(line.size() - name.size(), name.size(), name) == 0) {
            return line.substr(0, line.size() - name.size());
        }
    }
    return "none";
}

}  // namespace

TreeState treeState(const std::string& gitRoot, int timeoutMs) {
    TreeState state;
    if (gitRoot.empty()) return state;  // outside git: see folderState
    // One status call gives the changes and the commit HEAD names (`# branch.oid`); the stash is read
    // from the repository's files, so a snapshot is one process. Its commit, not how many stashes
    // there are: a stash dropped and another pushed is a change.
    const GitOut status = git(gitRoot, "--no-optional-locks status --porcelain=v2 --branch -z -uall --no-renames",
                              kListBytes, timeoutMs);
    if (status.exitCode != 0) return state;
    const fs::path base = fs::u8path(gitRoot);
    std::string head = "?";
    const std::vector<std::string> entries = splitNul(status.out);
    for (size_t i = 0; i < entries.size(); ++i) {
        const std::string& entry = entries[i];
        if (entry.rfind("# branch.oid ", 0) == 0) {
            head = entry.substr(13);
            continue;
        }
        if (entry.size() < 3 || entry[1] != ' ') continue;
        // `1 XY sub mH mI mW hH hI path`, `2 ... score path` then the old path, `u XY ... h3 path`,
        // `? path`; ignored files (`!`) are not listed without --ignored.
        const char kind = entry[0];
        size_t fields = kind == '1' ? 8 : kind == '2' ? 9 : kind == 'u' ? 10 : kind == '?' ? 1 : 0;
        if (fields == 0) continue;
        size_t at = 0;
        for (size_t f = 0; f < fields && at != std::string::npos; ++f) {
            at = entry.find(' ', at);
            if (at != std::string::npos) ++at;
        }
        if (at == std::string::npos || at >= entry.size()) continue;
        const std::string rel = entry.substr(at);
        const std::string code = kind == '?' ? "??" : entry.substr(2, 2);
        if (kind != '?') state.trackedChanges = true;
        state.files[rel] = code + " " + stampOf(base / fs::u8path(rel));
        if (kind == '2') ++i;  // the old path
    }
    std::string stash = stashFromFiles(base);
    if (stash.empty()) {
        const GitOut top = git(gitRoot, "rev-parse -q --verify refs/stash", 65536, timeoutMs);
        stash = top.exitCode == 0 ? firstLine(top.out) : "none";
    }
    // Only what this turn's own work moves: HEAD (a commit, a reset, a checkout of another commit) and
    // the stash. Other branches, and a new branch at the same commit, are not a change.
    state.refs = "HEAD " + head + "\nstash " + stash + "\n";
    state.known = true;
    return state;
}

TreeState folderState(const std::string& folder, size_t maxFiles, int walkMs) {
    TreeState state;
    if (folder.empty()) return state;
    const auto started = std::chrono::steady_clock::now();
    std::error_code ec;
    const fs::path base = fs::u8path(folder);
    fs::recursive_directory_iterator it(base, fs::directory_options::skip_permission_denied, ec), end;
    for (; !ec && it != end; it.increment(ec)) {
        const std::string rel = slashed(it->path().lexically_relative(base));
        const bool folderEntry = it->is_directory(ec) && !it->is_symlink(ec);
        if (isScratchPath(rel)) {
            if (folderEntry) it.disable_recursion_pending();
            continue;
        }
        if (folderEntry) continue;
        if (state.files.size() >= maxFiles ||
            std::chrono::steady_clock::now() - started > std::chrono::milliseconds(walkMs)) {
            return TreeState{};  // too large to stamp: not known
        }
        state.files[rel] = stampOf(it->path());
    }
    state.known = !ec;
    return state;
}

bool treeChanged(const TreeState& before, const TreeState& after) {
    return !before.known || !after.known || before.files != after.files || before.refs != after.refs;
}

namespace {
bool isLink(const fs::path& p) {
    std::error_code ec;
    if (fs::is_symlink(fs::symlink_status(p, ec))) return true;
#ifdef _WIN32
    // A junction, or any other reparse point: not always reported as a symbolic link.
    const DWORD attrs = GetFileAttributesW(p.wstring().c_str());
    return attrs != INVALID_FILE_ATTRIBUTES && (attrs & FILE_ATTRIBUTE_REPARSE_POINT) != 0;
#else
    return false;
#endif
}

void removeTreeAt(const fs::path& p) {
    std::error_code ec;
    if (isLink(p)) {
#ifdef _WIN32
        // A folder link is removed as a folder (its target untouched), a file link as a file.
        if (!RemoveDirectoryW(p.wstring().c_str())) DeleteFileW(p.wstring().c_str());
#else
        fs::remove(p, ec);
#endif
        return;
    }
    const fs::file_status st = fs::symlink_status(p, ec);
    if (ec || !fs::exists(st)) return;
    if (fs::is_directory(st)) {
        std::vector<fs::path> children;
        for (fs::directory_iterator it(p, ec), end; !ec && it != end; it.increment(ec)) children.push_back(it->path());
        for (const fs::path& child : children) removeTreeAt(child);
    }
#ifdef _WIN32
    // Read-only files (git's objects) and folders (attrib +r) are not removed until they are writable.
    SetFileAttributesW(p.wstring().c_str(), fs::is_directory(st) ? FILE_ATTRIBUTE_DIRECTORY : FILE_ATTRIBUTE_NORMAL);
#endif
    fs::remove(p, ec);
}
}  // namespace

void removeTree(const std::string& path) {
    if (!path.empty()) removeTreeAt(fs::u8path(path));
}

namespace {
// Whether the process that made `dir` (privateTempDir's owner.pid) still runs: its folder is in use.
bool ownerRunning(const fs::path& dir) {
    std::ifstream in(dir / "owner.pid");
    unsigned long pid = 0;
    if (!(in >> pid) || pid == 0) return false;
#ifdef _WIN32
    const HANDLE process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, static_cast<DWORD>(pid));
    if (!process) return false;
    DWORD code = 0;
    const bool running = GetExitCodeProcess(process, &code) && code == STILL_ACTIVE;
    CloseHandle(process);
    return running;
#else
    return kill(static_cast<pid_t>(pid), 0) == 0 || errno == EPERM;
#endif
}
}  // namespace

void removeStaleTempDirs(const std::string& prefix, std::chrono::hours age) {
    std::error_code ec;
    const fs::path temp = fs::temp_directory_path(ec);
    if (ec || prefix.empty()) return;
    const auto before = fs::file_time_type::clock::now() - age;
    std::vector<fs::path> stale;
    for (fs::directory_iterator it(temp, fs::directory_options::skip_permission_denied, ec), end; !ec && it != end;
         it.increment(ec)) {
        if (it->path().filename().u8string().rfind(prefix, 0) == 0 && it->is_directory(ec) && !it->is_symlink(ec) &&
            it->last_write_time(ec) < before && !ec && !ownerRunning(it->path())) {
            stale.push_back(it->path());
        }
        ec.clear();
    }
    for (const fs::path& dir : stale) removeTreeAt(dir);
}

std::vector<std::string> untouchedSince(const TreeState& before, const TreeState& after) {
    std::vector<std::string> out;
    for (const auto& [rel, stamp] : after.files) {
        if (stamp.rfind("?? ", 0) != 0) continue;
        const auto was = before.files.find(rel);
        if (was != before.files.end() && was->second == stamp) out.push_back(rel);
    }
    return out;
}

std::string turnBase(const std::string& root, const TreeState& start) {
    if (!start.trackedChanges) return headCommit(root);
    const GitOut stash = git(root, "stash create", 65536, 30000);
    const std::string made = stash.exitCode == 0 ? firstLine(stash.out) : "";
    return made.empty() ? headCommit(root) : made;
}

std::string privateTempDir(const std::string& prefix) {
    std::error_code ec;
    const fs::path temp = fs::temp_directory_path(ec);
    if (ec) return "";
#ifndef _WIN32
    std::string pattern = (temp / (prefix + "XXXXXX")).u8string();
    if (!mkdtemp(pattern.data())) return "";  // made with mode 0700
    std::ofstream(fs::u8path(pattern) / "owner.pid") << getpid();  // see removeStaleTempDirs
    return pattern;
#else
    std::random_device rd;
    for (int attempt = 0; attempt < 8; ++attempt) {
        const fs::path dir = temp / (prefix + std::to_string(rd()) + std::to_string(rd()));
        if (fs::create_directory(dir, ec) && !ec) {  // fails when it exists
            std::ofstream(dir / "owner.pid") << GetCurrentProcessId();  // see removeStaleTempDirs
            return dir.u8string();
        }
    }
    return "";
#endif
}

bool isScratchPath(const std::string& relative) {
    static const std::set<std::string> folders = {
        "node_modules", ".venv",       "venv",         "env",          "site-packages", "__pycache__", ".pytest_cache",
        ".mypy_cache",  ".ruff_cache", ".cache",       ".tox",         ".nox",          ".gradle",     ".idea",
        ".vscode",      ".git",        "target",       ".next",        ".turbo",        ".parcel-cache",
        "coverage",     ".nyc_output", "htmlcov",      ".eggs",        ".hypothesis",   ".benchmarks", ".deno",
        ".pnpm-store",  ".yarn",       ".npm",         ".cargo",       ".rustup",       ".m2",         ".ipynb_checkpoints"};
    std::string part;
    std::istringstream in(relative);
    while (std::getline(in, part, '/')) {
        if (folders.count(part)) return true;
        if (part.size() > 9 && part.compare(part.size() - 9, 9, ".egg-info") == 0) return true;
    }
    for (const char* ext : {".pyc", ".pyo", ".log", ".tsbuildinfo", ".swp", ".coverage", ".DS_Store"}) {
        const std::string e = ext;
        if (relative.size() >= e.size() && relative.compare(relative.size() - e.size(), e.size(), e) == 0) return true;
    }
    return relative.find("/.coverage") != std::string::npos || relative.rfind(".coverage", 0) == 0;
}

namespace {
std::string lastPart(const std::string& relative) {
    const size_t slash = relative.find_last_of('/');
    return slash == std::string::npos ? relative : relative.substr(slash + 1);
}
}  // namespace

bool isDependencyPath(const std::string& relative) {
    static const std::set<std::string> folders = {"node_modules", ".venv",  "venv",  "env",   "site-packages",
                                                  "vendor",       ".yarn",  ".pnpm-store", "bower_components",
                                                  "Pods",         ".bundle", "jspm_packages"};
    return folders.count(lastPart(relative)) > 0;
}

bool isBuildOutput(const std::string& relative) {
    static const std::set<std::string> folders = {"target", "_build", "obj", ".gradle", ".tox", ".nox", "CMakeFiles"};
    const std::string name = lastPart(relative);
    return folders.count(name) > 0 || name.rfind("cmake-build-", 0) == 0;
}

bool isRebuiltCache(const std::string& relative) {
    static const std::set<std::string> caches = {"__pycache__", ".pytest_cache", ".mypy_cache",  ".ruff_cache",
                                                  ".hypothesis", ".nyc_output",   ".ipynb_checkpoints", "htmlcov"};
    std::string part;
    std::istringstream in(relative);
    while (std::getline(in, part, '/')) {
        if (caches.count(part)) return true;
    }
    for (const char* ext : {".pyc", ".pyo"}) {
        const std::string e = ext;
        if (relative.size() >= e.size() && relative.compare(relative.size() - e.size(), e.size(), e) == 0) return true;
    }
    return false;
}

std::vector<std::string> changedIgnoredFiles(const std::string& root, fs::file_time_type since, size_t maxSeen) {
    std::vector<std::string> out;
    const GitOut r = git(root, "ls-files -z --others --ignored --exclude-standard --directory");
    if (r.exitCode != 0) return out;
    size_t seen = 0;
    const fs::path base = fs::u8path(root);
    for (const auto& entry : splitNul(r.out)) {
        if (seen >= maxSeen) break;
        const std::string rel = withoutSlash(entry);
        if (rel.empty() || isScratchPath(rel)) continue;
        collectChanged(base, base / fs::u8path(rel), since, seen, maxSeen, out);
    }
    std::sort(out.begin(), out.end());
    out.erase(std::unique(out.begin(), out.end()), out.end());
    return out;
}

// The generated build folders at or under the ignored entry `rel` of `root` (see CleanCopy).
void generatedBuildsIn(const std::string& root, const std::string& rel, std::vector<std::string>& found);

CleanCopy makeCleanCopy(const std::string& root, const std::string& dest, const std::vector<std::string>& leaveOut,
                        std::uintmax_t maxIgnoredBytes, size_t maxIgnoredFiles) {
    CleanCopy copy;
    const std::string head = headCommit(root);
    if (head.empty()) {
        copy.error = "the repository has no commit to start from";
        return copy;
    }
    std::error_code ec;
    // Submodules and LFS files are not in the copy: still a copy to review in, not one to rerun in.
    if (fs::exists(fs::u8path(root) / ".gitmodules", ec)) copy.partial = "the repository has submodules";
    {
        std::ifstream attributes(fs::u8path(root) / ".gitattributes", std::ios::binary);
        const std::string text((std::istreambuf_iterator<char>(attributes)), std::istreambuf_iterator<char>());
        if (text.find("filter=lfs") != std::string::npos) copy.partial = "the repository keeps files in LFS";
    }
    const GitOut tracked = git(root, "ls-files -z");
    if (tracked.exitCode != 0 || static_cast<size_t>(std::count(tracked.out.begin(), tracked.out.end(), '\0')) >
                                     kMaxTrackedFiles) {
        copy.error = "the repository is too large to copy";
        return copy;
    }
    // Untracked files git doesn't ignore: new files the change adds. Sized up first.
    const GitOut untracked = git(root, "ls-files -z --others --exclude-standard");
    const std::vector<std::string> added = splitNul(untracked.out);
    std::uintmax_t addedBytes = 0;
    for (const auto& rel : added) {
        const fs::path from = fs::u8path(root) / fs::u8path(rel);
        const std::uintmax_t size = fs::is_regular_file(fs::symlink_status(from, ec)) ? fs::file_size(from, ec) : 0;
        if (ec) ec.clear();
        addedBytes += size;
        if (size > kMaxNewFileBytes || addedBytes > kMaxNewFilesBytes) {
            copy.error = "the new files are too large to copy (" + rel + ")";
            return copy;
        }
    }
    // What git ignores, as it is in the project (dependencies, data), less what this run changed: copied,
    // never linked, so nothing a run in the copy does can reach the project. git can list a folder and
    // files inside it (`__pycache__/` and its `.pyc` files when only `*.pyc` is ignored): what is inside
    // a copied folder is already there. Left out: caches a run only rebuilds, build output a run makes
    // again (target, .gradle, .tox), and generated builds, whose files name the project's paths (a build
    // there builds the project; automake's rules rewrite config.status), and, with the project itself a
    // generated build, all of its ignored files but dependencies.
    const GitOut ignored = git(root, "ls-files -z --others --ignored --exclude-standard --directory");
    std::vector<std::string> done;
    for (const auto& entry : splitNul(ignored.out)) {
        const std::string rel = withoutSlash(entry);
        if (rel.empty() || isRebuiltCache(rel)) continue;
        if (std::any_of(done.begin(), done.end(), [&](const std::string& d) { return within(rel, d); })) continue;
        done.push_back(rel);
        if (!isScratchPath(rel)) generatedBuildsIn(root, rel, copy.generatedBuilds);
    }
    const bool inTree = std::count(copy.generatedBuilds.begin(), copy.generatedBuilds.end(), ".") > 0;
    std::vector<std::string> take;
    for (const auto& rel : done) {
        const bool holdsBuild = std::any_of(copy.generatedBuilds.begin(), copy.generatedBuilds.end(),
                                            [&](const std::string& b) { return b != "." && within(b, rel); });
        const bool out = !isDependencyPath(rel) && (inTree || holdsBuild || isBuildOutput(rel));
        const bool changed = std::any_of(leaveOut.begin(), leaveOut.end(), [&](const std::string& o) { return within(rel, o); });
        if (changed && !out) {
            copy.withheld.push_back(rel);
            continue;
        }
        (out ? copy.leftOut : take).push_back(rel);
        if (out && !changed && !inTree && !holdsBuild) copy.buildOutput.push_back(rel);
    }
    // What `leaveOut` names inside a folder copied: withheld too.
    for (const auto& o : leaveOut) {
        if (std::any_of(take.begin(), take.end(), [&](const std::string& t) { return o != t && within(o, t); })) {
            copy.withheld.push_back(o);
        }
    }
    // Sized first, counted only as far as the limits: past them, or past the free space, no copy (a rerun
    // in a copy without the dependencies would fail for that, not for the change).
    std::uintmax_t bytes = 0;
    size_t files = 0;
    if (!sizeUp(fs::u8path(root), take, bytes, files, maxIgnoredBytes, maxIgnoredFiles)) {
        copy.error = "the project's ignored files (dependencies, data) are too large to copy: over " +
                     std::to_string(maxIgnoredBytes >> 20) + " MB or " + std::to_string(maxIgnoredFiles) + " files";
        return copy;
    }
    const fs::space_info space = fs::space(fs::u8path(dest).parent_path(), ec);
    if (!ec && space.available < bytes + kFreeSpaceMargin) {
        copy.error = "not enough free disk space to copy the project's ignored files (" + std::to_string(bytes >> 20) +
                     " MB)";
        return copy;
    }
    removeTree(dest);
    // The copy writes line endings as the project does, its own settings included.
    std::string lineEndings;
    for (const std::pair<const char*, std::set<std::string>>& key :
         {std::pair<const char*, std::set<std::string>>{"core.autocrlf", {"true", "false", "input"}},
          std::pair<const char*, std::set<std::string>>{"core.eol", {"lf", "crlf", "native"}}}) {
        const std::string value = firstLine(git(root, std::string("config --get ") + key.first).out);
        if (key.second.count(value)) lineEndings += std::string(" -c ") + key.first + "=" + value;
    }
    const ProcessResult cloned = ProcessRunner::run(
        "git clone -q --shared --no-checkout" + lineEndings + " " + shellQuoted(root) + " " + shellQuoted(dest),
        kGitTimeoutMs);
    if (cloned.exitCode != 0) {
        copy.error = "git clone failed: " + firstLine(cloned.stderr_output);
        return copy;
    }
    // The clone's `origin` is the project itself: removed, so a command run in the copy can't push or
    // fetch there by that name (a path to the project still works; the rerun refuses git commands).
    git(dest, "remote remove origin");
    if (git(dest, "-c advice.detachedHead=false -c filter.lfs.smudge= -c filter.lfs.process= "
                  "-c filter.lfs.required=false checkout -q --detach " + head)
            .exitCode != 0) {
        copy.error = "git checkout of " + head + " failed";
        return copy;
    }
    // The changes not committed yet, binary files included.
    const fs::path patch = fs::u8path(dest + ".patch");
    if (git(root, "diff --binary HEAD --output=" + shellQuoted(patch.u8string())).exitCode != 0) {
        copy.error = "git diff failed";
        return copy;
    }
    if (fs::file_size(patch, ec) > 0 && !ec) {
        // Into the index as well: a new file the agent staged (`git add`) is tracked in the copy, so it
        // is in the review diff and its paths, not an untracked file nobody lists.
        if (git(dest, "apply --index --binary --whitespace=nowarn " + shellQuoted(patch.u8string())).exitCode != 0) {
            copy.error = "the uncommitted changes did not apply to a clean copy of HEAD";
            fs::remove(patch, ec);
            return copy;
        }
    }
    fs::remove(patch, ec);
    // New files, then what git ignores. A copy missing a new file would fail its tests for a reason
    // that isn't the change.
    copy.dir = dest;
    copy.error = copyEntries(copy, root, added, {}, copy.untracked);
    if (copy.error.empty()) copy.error = copyEntries(copy, root, take, leaveOut, copy.copied);
    if (!copy.error.empty()) {
        removeTree(dest);
        copy.dir.clear();
        return copy;
    }
    copy.copiedBytes = bytes;
    copy.copiedFiles = files;
    return copy;
}

bool addLeftOut(CleanCopy& copy, const std::string& root, const std::vector<std::string>& leaveOut,
                std::uintmax_t maxIgnoredBytes, size_t maxIgnoredFiles) {
    if (copy.dir.empty() || copy.buildOutput.empty()) return false;
    std::uintmax_t bytes = copy.copiedBytes;
    size_t files = copy.copiedFiles;
    std::error_code ec;
    const fs::space_info space = fs::space(fs::u8path(copy.dir), ec);
    if (!sizeUp(fs::u8path(root), copy.buildOutput, bytes, files, maxIgnoredBytes, maxIgnoredFiles) ||
        (!ec && space.available < bytes - copy.copiedBytes + kFreeSpaceMargin)) {
        return false;
    }
    // Each entry whole or not at all: what a rerun made there (its own .tox) is removed first, and an
    // entry that can't be copied is removed again and stays left out. Only under the copy's real root:
    // not where a folder above the entry is a link (a rerun's, into the project), nor over what can't
    // be removed; one that can't be removed again ends the rerun (not rechecked).
    bool added = false;
    for (const auto& rel : std::exchange(copy.buildOutput, {})) {
        fs::path at = fs::u8path(copy.dir);
        bool linked = false;
        for (const fs::path& part : fs::u8path(rel)) {
            linked = linked || isLink(at);
            at /= part;
        }
        if (linked) continue;
        removeTree(at.u8string());
        if (fs::exists(fs::symlink_status(at, ec))) continue;
        if (!copyEntries(copy, root, {rel}, leaveOut, copy.copied).empty()) {
            removeTree(at.u8string());
            if (fs::exists(fs::symlink_status(at, ec))) return false;
            continue;
        }
        copy.leftOut.erase(std::find(copy.leftOut.begin(), copy.leftOut.end(), rel));
        added = true;
    }
    copy.copiedBytes = bytes;
    copy.copiedFiles = files;
    return added;
}

void generatedBuildsIn(const std::string& root, const std::string& rel, std::vector<std::string>& found) {
    static const std::set<std::string> markers = {"CMakeCache.txt", "build.ninja", "config.status", "meson-private"};
    const auto add = [&found](const std::string& folder) {
        const std::string f = folder.empty() ? "." : folder;
        if (std::find(found.begin(), found.end(), f) == found.end()) found.push_back(f);
    };
    const fs::path top = fs::u8path(root) / fs::u8path(rel);
    std::error_code ec;
    if (markers.count(top.filename().u8string())) {
        add(fs::u8path(rel).parent_path().generic_u8string());
        return;
    }
    if (!fs::is_directory(top, ec) || fs::is_symlink(top, ec)) return;
    // Three levels down (out/build/<preset>), a few thousand entries at most.
    size_t seen = 0;
    for (auto it = fs::recursive_directory_iterator(top, fs::directory_options::skip_permission_denied, ec);
         !ec && it != fs::recursive_directory_iterator() && ++seen < 5000; it.increment(ec)) {
        if (it.depth() >= 3) {
            it.disable_recursion_pending();
            continue;
        }
        if (markers.count(it->path().filename().u8string())) {
            add(it->path().parent_path().lexically_relative(fs::u8path(root)).generic_u8string());
            it.disable_recursion_pending();
        }
    }
}

std::string movedCommand(const std::string& command, const std::string& root, const std::string& copy) {
    if (root.empty() || root == "/") return command;
    std::string out;
    size_t i = 0;
    while (i < command.size()) {
        const size_t at = command.find(root, i);
        if (at == std::string::npos) break;
        const size_t after = at + root.size();
        const bool startsPath = at == 0 || std::string(" \t\n'\"=:;&|(`").find(command[at - 1]) != std::string::npos;
        const bool endsPath = after == command.size() || std::string("/ \t\n'\";&|)`").find(command[after]) != std::string::npos;
        out += command.substr(i, at - i);
        out += startsPath && endsPath ? copy : root;
        i = after;
    }
    return out + command.substr(i);
}

std::string changeDiff(const CleanCopy& copy, const std::string& base, size_t maxChars,
                       const std::vector<std::string>& notChanged) {
    if (copy.dir.empty()) return "";
    const std::string list = copy.dir + ".paths";
    const std::set<std::string> skip(notChanged.begin(), notChanged.end());
    size_t listed = 0;
    {
        std::ofstream paths(fs::u8path(list), std::ios::binary);
        for (const auto& rel : copy.untracked) {
            if (skip.count(rel)) continue;
            paths << rel << '\0';
            ++listed;
        }
    }
    git(copy.dir, "add -u");
    if (listed > 0) {
        git(copy.dir, "add -f --pathspec-from-file=" + shellQuoted(list) + " --pathspec-file-nul");
    }
    std::error_code ec;
    fs::remove(fs::u8path(list), ec);
    const GitOut stat = git(copy.dir, "diff --cached --stat " + (base.empty() ? std::string("HEAD") : base), 65536);
    const GitOut diff = git(copy.dir, "diff --cached " + (base.empty() ? std::string("HEAD") : base), maxChars + 4096);
    std::string text = stat.out + "\n" + diff.out;
    if (text.size() > maxChars) {
        size_t cut = maxChars;
        while (cut > 0 && (static_cast<unsigned char>(text[cut]) & 0xC0) == 0x80) --cut;
        text = text.substr(0, cut) + "\n[... the diff goes on; read the files in the copy for the rest]";
    }
    return text;
}

std::vector<std::string> changedPaths(const CleanCopy& copy, const std::string& base) {
    if (copy.dir.empty()) return {};
    return splitNul(git(copy.dir, "diff --cached --name-only -z " + (base.empty() ? std::string("HEAD") : base)).out);
}

std::vector<std::string> statusLines(const std::string& dir) {
    std::vector<std::string> out;
    const GitOut r = git(dir, "status --porcelain -uall");
    std::istringstream in(r.out);
    std::string line;
    while (std::getline(in, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (!line.empty()) out.push_back(line);
    }
    return out;
}

}  // namespace gaia::fresh
