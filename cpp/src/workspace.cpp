// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/workspace.h"
#include "gaia/ignore.h"
#include "gaia/secrets.h"
#include "gaia/security.h"
#include "lower_ascii.h"

#include <algorithm>
#include <cctype>
#include <cstdlib>
#include <filesystem>
#include <functional>
#include <iterator>
#include <regex>
#include <set>
#include <sstream>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <winioctl.h>
#include <cstring>
#include <vector>
#endif

namespace fs = std::filesystem;

namespace gaia {

bool isLinkPath(const std::string& path) {
    const fs::path p = fs::u8path(path);
    std::error_code ec;
    if (fs::is_symlink(fs::symlink_status(p, ec))) return true;
#ifdef _WIN32
    // Not every C++ library reports a junction, or a link at all, on Windows.
    const DWORD attributes = GetFileAttributesW(p.c_str());
    if (attributes == INVALID_FILE_ATTRIBUTES || (attributes & FILE_ATTRIBUTE_REPARSE_POINT) == 0) return false;
    // Only a symbolic link or a junction leads elsewhere: a cloud-synced file is a reparse point too.
    std::wstring name = p.native();
    while (name.size() > 1 && (name.back() == L'\\' || name.back() == L'/')) name.pop_back();
    WIN32_FIND_DATAW found;
    const HANDLE search = FindFirstFileW(name.c_str(), &found);
    if (search == INVALID_HANDLE_VALUE) return true;  // a reparse point that can't be told apart
    FindClose(search);
    return found.dwReserved0 == IO_REPARSE_TAG_SYMLINK || found.dwReserved0 == IO_REPARSE_TAG_MOUNT_POINT;
#else
    return false;
#endif
}

std::string realPathOf(const std::string& path) {
#ifdef _WIN32
    const HANDLE file = CreateFileW(fs::u8path(path).c_str(), 0, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                                    nullptr, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS, nullptr);
    if (file == INVALID_HANDLE_VALUE) return "";
    std::wstring real(32768, L'\0');
    const DWORD length = GetFinalPathNameByHandleW(file, real.data(), static_cast<DWORD>(real.size()),
                                                   FILE_NAME_NORMALIZED | VOLUME_NAME_DOS);
    CloseHandle(file);
    if (length == 0 || length >= real.size()) return "";
    real.resize(length);
    // \\?\C:\folder and \\?\UNC\host\share, as the system spells a final path.
    if (real.rfind(L"\\\\?\\UNC\\", 0) == 0) real = L"\\\\" + real.substr(8);
    else if (real.rfind(L"\\\\?\\", 0) == 0) real = real.substr(4);
    return fs::path(real).u8string();
#else
    std::error_code ec;
    const fs::path real = fs::canonical(fs::u8path(path), ec);
    return ec ? "" : real.u8string();
#endif
}

namespace {

// Folders and paths are UTF-8 strings here, as a model and the UI write them.
std::string spelled(const fs::path& abs) {
    std::string s = abs.generic_u8string();
#ifdef _WIN32
    std::transform(s.begin(), s.end(), s.begin(),
                   [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
#endif
    while (s.size() > 1 && s.back() == '/') s.pop_back();
    return s;
}

bool isLink(const fs::file_status& st);

// True when a name along @p p, as written, is a link or another reparse point.
bool crossesLink(const fs::path& p) {
    std::error_code ec;
    const fs::path abs = fs::absolute(p, ec);
    if (ec) return false;
    fs::path at = abs.root_path();
    for (const auto& name : abs.relative_path()) {
        if (name.empty() || name == ".") continue;
        if (name == "..") {
            at = at.parent_path();
            continue;
        }
        at /= name;
        const fs::file_status st = fs::symlink_status(at, ec);
        if (!ec && (isLink(st) || st.type() == fs::file_type::unknown || isLinkPath(at.u8string()))) return true;
    }
    return false;
}

// The path's real place, spelled for comparison; "" (under no folder) for a link that can't be followed.
std::string normalized(const fs::path& p) {
    const std::string target = resolveWriteTarget(p.u8string());
    if (!target.empty()) return spelled(fs::u8path(target));
    if (crossesLink(p)) return "";
    std::error_code ec;
    fs::path abs = fs::weakly_canonical(fs::absolute(p, ec), ec);
    if (ec) abs = fs::absolute(p).lexically_normal();
    return spelled(abs);
}

bool under(const std::string& path, const std::string& root) {
    if (path.empty() || root.empty()) return false;
    if (path == root) return true;
    if (root == "/") return true;
    return path.size() > root.size() && path.compare(0, root.size(), root) == 0 &&
           path[root.size()] == '/';
}

// True for a \\host\share, //host/share, \\?\ or \\.\ path that lies under no root. Decided
// on the spelling alone: resolving such a path makes Windows contact the host.
bool outsideNetworkPath(const std::string& path, const std::vector<std::string>& roots) {
#ifdef _WIN32
    const auto slash = [](char c) { return c == '\\' || c == '/'; };
    if (path.size() < 2 || !slash(path[0]) || !slash(path[1])) return false;
    std::string s = fs::u8path(path).lexically_normal().generic_u8string();
    std::transform(s.begin(), s.end(), s.begin(),
                   [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    while (s.size() > 1 && s.back() == '/') s.pop_back();
    return std::none_of(roots.begin(), roots.end(), [&](const std::string& r) { return under(s, r); });
#else
    (void)path;
    (void)roots;
    return false;
#endif
}

// Longer than any real command, and std::regex recurses once per character matched.
constexpr size_t kMaxCommandBytes = 64 * 1024;

// Places programs and scratch space live; commands may name them freely.
const std::vector<std::string>& systemDirs() {
#ifdef _WIN32
    static const std::vector<std::string> dirs = {};
#else
    static const std::vector<std::string> dirs = {
        "/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32", "/opt", "/etc",
        "/sys", "/dev", "/tmp", "/var/tmp", "/snap", "/nix",
#ifdef __APPLE__
        // macOS keeps these under /private and links to them; a path is judged after links are followed.
        "/private/etc", "/private/tmp", "/private/var/tmp", "/private/var/folders",
#endif
        // Machine facts only: /proc/<pid> holds other programs' environments.
        "/proc/cpuinfo", "/proc/meminfo", "/proc/version", "/proc/uptime", "/proc/loadavg"};
#endif
    return dirs;
}

std::string expandHome(const std::string& p) {
    if (p.size() >= 1 && p[0] == '~' && (p.size() == 1 || p[1] == '/')) {
#ifdef _WIN32
        // Read wide: the narrow environment is in the code page, not UTF-8.
        const wchar_t* profile = _wgetenv(L"USERPROFILE");
        const std::string home = profile ? fs::path(profile).u8string() : std::string();
#else
        const std::string home = getEnvVar("HOME");
#endif
        if (!home.empty()) return home + p.substr(1);
    }
    return p;
}

// Git Bash spells C:\Users as /c/Users or /cygdrive/c/Users.
std::string fromShellPath(std::string p) {
#ifdef _WIN32
    if (p.rfind("/cygdrive/", 0) == 0) p.erase(0, 9);
    if (p.size() >= 2 && p[0] == '/' && std::isalpha(static_cast<unsigned char>(p[1])) &&
        (p.size() == 2 || p[2] == '/')) {
        p = std::string(1, p[1]) + ":" + (p.size() == 2 ? "/" : p.substr(2));
    }
#endif
    return p;
}

bool inSystemDir(const std::string& abs) {
    return std::any_of(systemDirs().begin(), systemDirs().end(),
                       [&](const std::string& d) { return under(abs, d); });
}

// An absolute path whose top-level folder doesn't exist is a pattern, not a place (grep '/api/v1').
bool looksLikePattern(const std::string& abs) {
    const fs::path ap(abs);
    const fs::path rel = ap.relative_path();
    if (rel.empty()) return false;
    // /proc is a place wherever it would be read, including on a system that has none.
    if (abs.compare(0, 6, "/proc/") == 0) return false;
    std::error_code ec;
    return !fs::exists(ap.root_path() / *rel.begin(), ec);
}

}  // namespace

namespace {
bool isLink(const fs::file_status& st) {
#ifdef _MSC_VER
    if (st.type() == fs::file_type::junction) return true;
#endif
    return fs::is_symlink(st);
}
}  // namespace

bool isVenvScriptsFolder(const std::string& name) {
    if (name == "bin") return true;
#ifdef _WIN32
    std::string lower = name;
    std::transform(lower.begin(), lower.end(), lower.begin(),
                   [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    return lower == "scripts";
#else
    return false;
#endif
}

// The folder of the virtual environment whose python `path` is (<venv>/bin/python* or, on
// Windows, <venv>\Scripts\python*, beside <venv>/pyvenv.cfg), or "" when it is not one.
std::string venvRootOf(const std::string& path) {
    const fs::path program = fs::u8path(path);
    std::error_code ec;
    if (program.filename().u8string().rfind("python", 0) != 0 ||
        !isVenvScriptsFolder(program.parent_path().filename().u8string())) {
        return "";
    }
    if (!fs::is_regular_file(program.parent_path().parent_path() / "pyvenv.cfg", ec)) return "";
    return program.parent_path().parent_path().u8string();
}

#ifdef _WIN32
namespace {
// Where a junction or symbolic link points, read from the link itself, which the C++ library of
// some compilers can't do. Empty when `link` is neither or can't be read.
fs::path linkTargetOf(const fs::path& link) {
    const HANDLE file = CreateFileW(link.c_str(), 0, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr,
                                    OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
    if (file == INVALID_HANDLE_VALUE) return {};
    std::vector<unsigned char> data(16 * 1024);  // the largest a reparse point holds
    DWORD got = 0;
    const BOOL read = DeviceIoControl(file, FSCTL_GET_REPARSE_POINT, nullptr, 0, data.data(),
                                      static_cast<DWORD>(data.size()), &got, nullptr);
    CloseHandle(file);
    if (!read || got < 20) return {};
    // REPARSE_DATA_BUFFER: tag (4 bytes), length and reserved (2 each), then the 16-bit offset and
    // length of the substitute and print names; a symbolic link has 4 bytes of flags before the names.
    DWORD tag = 0;
    std::memcpy(&tag, data.data(), sizeof tag);
    const auto word = [&data](size_t at) {
        unsigned short value = 0;
        std::memcpy(&value, data.data() + at, sizeof value);
        return static_cast<size_t>(value);
    };
    size_t names = 0;
    if (tag == IO_REPARSE_TAG_MOUNT_POINT) names = 16;
    else if (tag == IO_REPARSE_TAG_SYMLINK) names = 20;
    else return {};
    const size_t offset = word(8), length = word(10);
    if (names + offset + length > got) return {};
    std::wstring target(length / sizeof(wchar_t), L'\0');
    std::memcpy(target.data(), data.data() + names + offset, target.size() * sizeof(wchar_t));
    // \??\C:\folder is how the system spells an absolute target; a volume name is no place to judge.
    if (target.rfind(L"\\??\\", 0) == 0) {
        target = target.substr(4);
        if (target.rfind(L"UNC\\", 0) == 0) target = L"\\\\" + target.substr(4);
        else if (!fs::path(target).is_absolute()) return {};
    }
    return fs::path(target);
}
}  // namespace
#endif

std::string resolveWriteTarget(const std::string& path) {
    if (path.empty()) return "";
    std::error_code ec;
    fs::path abs = fs::absolute(fs::u8path(path), ec);
    if (ec) return "";
#ifdef _WIN32
    // Windows takes `..` out of a path before it opens anything, so `link\..` is the link's own folder.
    abs = abs.lexically_normal();
#endif
    // Walked one name at a time, so a link anywhere is followed even when what it names isn't there yet.
    const fs::path rel = abs.relative_path();
    std::vector<fs::path> todo(rel.begin(), rel.end());
    std::reverse(todo.begin(), todo.end());
    fs::path at = abs.root_path();
    int hops = 0;
    while (!todo.empty()) {
        const fs::path name = todo.back();
        todo.pop_back();
        if (name.empty() || name == ".") continue;
        if (name == "..") {
            at = at.parent_path();
            continue;
        }
        // Every name is looked at, even under a folder not there yet: `..` can climb back out of it.
        const fs::path next = at / name;
        const fs::file_status st = fs::symlink_status(next, ec);
        if (ec && st.type() != fs::file_type::not_found) return "";
        if (st.type() == fs::file_type::not_found) {
            at = next;
            continue;
        }
        if (!isLink(st) && !isLinkPath(next.u8string())) {
            // Some other reparse point: judged by where it opens, or refused when it opens nowhere.
            if (st.type() == fs::file_type::unknown && !fs::exists(next, ec)) return "";
            at = next;
            continue;
        }
        if (++hops > 40) return "";  // a loop, or a chain too long to trust
        // A link to something that exists: the system says where it leads.
        const std::string real = realPathOf(next.u8string());
        if (!real.empty()) {
            at = fs::u8path(real);
            continue;
        }
#ifdef _WIN32
        const fs::path target = linkTargetOf(next);
        if (target.empty()) return "";
#else
        const fs::path target = fs::read_symlink(next, ec);
        if (ec || target.empty()) return "";
#endif
        const fs::path targetRel = target.relative_path();
        std::vector<fs::path> parts(targetRel.begin(), targetRel.end());
        for (auto it = parts.rbegin(); it != parts.rend(); ++it) todo.push_back(*it);
        if (target.has_root_path()) {
            if (!target.is_absolute()) return "";  // drive- or root-relative: not relative to the link
            at = target.root_path();
        }
    }
    const fs::path real = fs::weakly_canonical(at, ec);
    if (ec) return "";
    return real.u8string();
}

Workspace::Workspace(std::vector<std::string> roots) {
    if (roots.empty()) {
        std::error_code ec;
        roots.push_back(fs::current_path(ec).u8string());
    }
    for (const auto& r : roots) roots_.push_back(normalized(fs::u8path(expandHome(r))));
}

std::vector<std::string> Workspace::roots() const {
    std::lock_guard<std::mutex> lock(mu_);
    return roots_;
}

void Workspace::addRoot(const std::string& path) {
    const std::string root = normalized(fs::u8path(expandHome(path)));
    std::lock_guard<std::mutex> lock(mu_);
    if (std::find(roots_.begin(), roots_.end(), root) == roots_.end()) roots_.push_back(root);
}

void Workspace::setRemedy(std::string remedy) {
    std::lock_guard<std::mutex> lock(mu_);
    remedy_ = std::move(remedy);
}

bool Workspace::contains(const std::string& path) const {
    const std::string expanded = expandHome(path);
    const std::vector<std::string> roots = this->roots();
    if (outsideNetworkPath(expanded, roots)) return false;
    // Against the working directory, which is where a tool opens a relative path.
    const std::string target = resolveWriteTarget(expanded);
    if (target.empty()) return false;  // can't tell where it lands
    const std::string abs = spelled(fs::u8path(target));
    return std::any_of(roots.begin(), roots.end(),
                       [&](const std::string& r) { return under(abs, r); });
}

std::string Workspace::refusal(const std::string& path) const {
    std::string list, remedy;
    {
        std::lock_guard<std::mutex> lock(mu_);
        for (const auto& r : roots_) list += (list.empty() ? "" : ", ") + r;
        remedy = remedy_;
    }
    if (remedy.empty()) {
        remedy = "If the user needs another folder, say so: they can start the agent with --allow-dir <folder>.";
    }
    return "Refused: " + path + " is outside the folders this agent may use (" + list +
           "). Work inside them. " + remedy;
}

std::string Workspace::outsideRefusal(const std::string& word, const std::string& why) const {
    return refusal(word) + (why.empty() ? "" : " " + why);
}

Workspace::Place Workspace::locate(const std::string& path, const std::string& cwd) const {
    const std::vector<std::string> roots = this->roots();
    const std::string expanded = expandHome(fromShellPath(path));
    if (outsideNetworkPath(expanded, roots)) return {};
    fs::path p = fs::u8path(expanded);
    const bool absolute = p.has_root_directory();
    if (!absolute && !cwd.empty()) p = fs::u8path(fromShellPath(cwd)) / p;
    Place place;
    place.real = resolveWriteTarget(p.u8string());
    if (place.real.empty()) return place;
    const std::string abs = spelled(fs::u8path(place.real));
    if (std::any_of(roots.begin(), roots.end(), [&](const std::string& r) { return under(abs, r); })) {
        place.allowed = true;
    } else if (inSystemDir(abs) || (absolute && looksLikePattern(abs))) {
        place.allowed = place.system = true;
    }
    return place;
}

std::string Workspace::sharedFileRefusal(const std::string& path) const {
    const std::string target = resolveWriteTarget(expandHome(path));
    if (target.empty()) return "";
    std::error_code ec;
    const fs::path real = fs::u8path(target);
    if (!fs::is_regular_file(real, ec) || fs::hard_link_count(real, ec) <= 1 || ec) return "";
    return "Refused: " + path + " has a second name (a hard link), which may be a file outside the folders this "
           "agent may use, and writing to it here would change that file too. To change only this copy, replace "
           "it with a fresh one first (copy it to a new name, then move the copy over it).";
}

std::string Workspace::checkPath(const std::string& path) const { return judgePath(path).refusal; }

Workspace::Outside Workspace::judgePath(const std::string& path) const {
    if (path.empty() || contains(path)) return {};
    Outside out{refusal(path), ""};
    const std::string expanded = expandHome(path);
    if (outsideNetworkPath(expanded, roots())) return out;
    const std::string target = resolveWriteTarget(expanded);
    out.askPath = target;  // as the system spells it: the user reads this on the card
    return out;
}

namespace {
// /s, /b, /a:d, /-c, /? : a cmd.exe switch rather than a place.
bool looksLikeCmdSwitch(const std::string& token) {
    static const std::regex switchRe(R"(/-?[A-Za-z?](?::[^/\\]*)?)");
    return token.size() <= 64 && std::regex_match(token, switchRe);
}
} // namespace

bool Workspace::isGitBashDevicePath(const std::string& path) {
    if (path.rfind("/proc/", 0) == 0) return true;  // /proc/registry is the Windows registry
    if (path.rfind("/dev/", 0) != 0) return false;
    const std::string name = path.substr(5);
    for (const char* harmless : {"null", "zero", "stdin", "stdout", "stderr", "tty", "random", "urandom"}) {
        if (name == harmless) return false;
    }
    return name.rfind("fd/", 0) != 0;
}

std::string Workspace::checkCommand(const std::string& command, bool posixShell) const {
    return judgeCommand(command, posixShell).refusal;
}

Workspace::Outside Workspace::judgeCommand(const std::string& command, bool posixShell,
                                           const std::string& cwd) const {
    const auto refused = [](std::string why) { return Outside{std::move(why), ""}; };
    const std::vector<std::string> roots = this->roots();
    if (command.size() > kMaxCommandBytes) {
        return refused("Refused: the command is " + std::to_string(command.size()) + " bytes long and the limit is " +
                       std::to_string(kMaxCommandBytes) + ". Write long input to a file and have the command read it.");
    }
    // Absolute POSIX paths, ~/ paths and Windows drive paths, as standalone words. Found by hand:
    // std::regex recurses once per character, and a 60,000-character word overflows the stack.
    std::vector<std::pair<size_t, std::string>> pathWords;
    for (size_t i = 0; i < command.size(); ++i) {
        static const std::string kBefore = " \t\n\v\f\r'\"=(:,`", kEnds = " \t\n\v\f\r'\"`;|&()<>,";
        if (i > 0 && kBefore.find(command[i - 1]) == std::string::npos) continue;
        const char c = command[i];
        const char next = i + 1 < command.size() ? command[i + 1] : '\0';
        const char third = i + 2 < command.size() ? command[i + 2] : '\0';
        const bool starts = c == '/' || (c == '~' && next == '/') ||
                            (std::isalpha(static_cast<unsigned char>(c)) && next == ':' &&
                             (third == '\\' || third == '/'));
        if (!starts) continue;
        const size_t end = (std::min)(command.find_first_of(kEnds, i), command.size());
        pathWords.emplace_back(i, command.substr(i, end - i));
        i = end;  // the character that ended this word may open the next
    }
    static const std::set<std::string> fsCommands = {
        "find", "ls", "du", "cd", "rm", "cp", "mv", "tar", "chmod", "chown", "grep", "cat", "head", "tail",
        "rg", "fd", "locate", "tree", "stat", "rsync", "zip", "7z", "dir", "type", "del", "Get-ChildItem"};
    // The program of the command segment a word at `at` belongs to.
    const auto programBefore = [&command](size_t at) {
        const size_t segStart = command.find_last_of(";|&\n(", at);
        std::istringstream seg(command.substr(segStart == std::string::npos ? 0 : segStart + 1,
                                              at - (segStart == std::string::npos ? 0 : segStart + 1)));
        std::string w, program;
        while (seg >> w) {
            if (program.empty() && w.find('=') == std::string::npos && w != "sudo") program = w;
        }
        return fs::u8path(program).filename().u8string();
    };
    // The word at `at` is what grep or rg searches for, not where: their first plain argument,
    // unless an option before it (-e, -f) already gave the pattern.
    const auto isSearchPattern = [&](size_t at) {
        const std::string program = programBefore(at);
        if (program != "grep" && program != "rg") return false;
        const size_t segStart = command.find_last_of(";|&\n(", at);
        const size_t from = segStart == std::string::npos ? 0 : segStart + 1;
        std::istringstream seg(command.substr(from, at - from));
        std::string w;
        bool sawProgram = false;
        while (seg >> w) {
            if (!sawProgram) {
                sawProgram = fs::u8path(w).filename().u8string() == program;
                continue;
            }
            if (w == "'" || w == "\"") continue;  // the quote this word opens with
            if (w[0] != '-') return false;  // an earlier plain argument was the pattern
            if (w.rfind("--regexp", 0) == 0 || w.rfind("--file", 0) == 0) return false;
            if (w.rfind("--", 0) != 0 && w.find_first_of("ef") != std::string::npos) return false;
        }
        return sawProgram;
    };
    for (const auto& [tokenAt, tokenText] : pathWords) {
        std::string token = tokenText;
        if (!posixShell && looksLikeCmdSwitch(token)) continue;
        if (token.rfind("//", 0) == 0) {
            // After a colon it is the tail of a URL (https://…).
            const size_t at = tokenAt;
            if (at > 0 && command[at - 1] == ':') continue;
            const size_t name = token.find_first_not_of('/');
            if (name == std::string::npos) {
                // Slashes alone are the root only as a whole argument to a file command;
                // elsewhere they open a comment or divide (`x // y`, sed '…// note…').
                const char before = at == 0 ? ' ' : command[at - 1];
                const size_t endAt = at + token.size();
                const char after = endAt < command.size() ? command[endAt] : ' ';
                const bool quoted = before == '\'' || before == '"';
                const bool whole = quoted ? after == before
                                          : std::isspace(static_cast<unsigned char>(before)) &&
                                                (std::isspace(static_cast<unsigned char>(after)) ||
                                                 std::string(";|&>)").find(after) != std::string::npos);
                if (!whole || !fsCommands.count(programBefore(at)) || isSearchPattern(at)) continue;
                return refused(refusal(token));
            }
            bool share = true;  // //host/share
#ifndef _WIN32
            // Outside Windows //name is /name and is judged below as that path: //TODO passes, //Users doesn't.
            share = token.find('/', name) != std::string::npos;
#endif
            if (share) return refused(refusal(token));
            token.erase(0, name - 1);
        }
        if (token == "/") {
            // The root only as a standalone word (find / …), not a regex
            // delimiter such as awk's gsub(/ /, …).
            const size_t at = tokenAt;
            const char before = at == 0 ? ' ' : command[at - 1];
            const char after = at + 1 < command.size() ? command[at + 1] : ' ';
            const bool word = std::isspace(static_cast<unsigned char>(before)) &&
                              (std::isspace(static_cast<unsigned char>(after)) ||
                               std::string(";|&>").find(after) != std::string::npos);
            if (!word) continue;
            // ...and only as an argument to a command that walks or changes the
            // filesystem; `a / b` in inline code is division.
            if (!fsCommands.count(programBefore(tokenAt))) continue;
        }
#ifdef _WIN32
        // Not files: no folder check can place them, and they reach the clipboard and the registry.
        if (posixShell && isGitBashDevicePath(token)) return refused(refusal(token));
#endif
        const std::string expanded = expandHome(fromShellPath(token));
        if (contains(expanded)) continue;
        // A virtual environment's python inside an allowed environment runs like a program on PATH.
        const std::string venv = venvRootOf(expanded);
        if (!venv.empty() && contains(venv)) continue;
        const std::string abs = normalized(fs::u8path(expanded));
        // Unquoted after a file command, /* or /h*/me is expanded by the shell into real folders.
        const bool unquoted = tokenAt == 0 || std::isspace(static_cast<unsigned char>(command[tokenAt - 1]));
        const fs::path rel = fs::u8path(expanded).relative_path();
        const bool globbedTop = unquoted && !rel.empty() &&
                                rel.begin()->u8string().find_first_of("*?[{") != std::string::npos &&
                                fsCommands.count(programBefore(tokenAt));
        if (inSystemDir(abs) || (!globbedTop && looksLikePattern(abs))) continue;
        if (looksLikeCmdSwitch(token)) {
            return refused(refusal(token) + " Commands here run in bash, where " + token +
                           " is a path, not a switch: use bash commands such as ls -R or find "
                           "instead of cmd.exe switches.");
        }
        // A wildcard is read from one folder: the one before its first wildcard, asked about as itself.
        // A wildcard in a root (/*, C:\*) names no one place: the card never offers a whole disk.
        const size_t wild = expanded.find_first_of("*?[{");
        std::string place = expanded;
        if (wild != std::string::npos) {
            const size_t slash = expanded.find_last_of("/\\", wild);
            place = slash == std::string::npos ? "" : expanded.substr(0, slash + 1);
            if (!place.empty() && fs::u8path(place).relative_path().empty()) place.clear();
        } else if (!venv.empty()) {
            // A virtual environment's python is asked about as its environment, not the interpreter it links to.
            place = venv;
        }
        return Outside{refusal(token), place.empty() ? "" : resolveWriteTarget(place)};
    }
    // \\host\share, which the path pattern above does not see.
    for (size_t at = command.find("\\\\"); at != std::string::npos; at = command.find("\\\\", at + 1)) {
        static const std::string kBefore = " \t\n\v\f\r'\"=(,`", kEnds = " \t\n\v\f\r\\'\"";
        if (at > 0 && kBefore.find(command[at - 1]) == std::string::npos) continue;
        const size_t end = (std::min)(command.find_first_of(kEnds, at + 2), command.size());
        if (end > at + 2) return refused(refusal(command.substr(at, end - at)));
    }
    // A relative `cd` out of the folders: every later relative name would be read from there.
    {
        std::error_code startError;
        fs::path at = cwd.empty() ? fs::current_path(startError) : fs::u8path(fromShellPath(cwd));
        for (size_t from = 0; !startError && from < command.size();) {
            const size_t to = (std::min)(command.find_first_of(";|&\n()", from), command.size());
            std::istringstream segment(command.substr(from, to - from));
            from = to + 1;
            std::string program, word;
            if (!(segment >> program >> word)) continue;
            program = detail::lowerAscii(program);
            if (program != "cd" && program != "chdir" && program != "pushd") continue;
            if (!posixShell && detail::lowerAscii(word) == "/d" && !(segment >> word)) continue;
            if (word.size() >= 2 && (word.front() == '"' || word.front() == '\'') && word.back() == word.front()) {
                word = word.substr(1, word.size() - 2);
            }
            const fs::path dest = fs::u8path(fromShellPath(word));
            // An absolute or ~ destination is judged above as a path word.
            if (word.empty() || word[0] == '-' || word[0] == '~' || dest.has_root_directory() || dest.has_root_name()) {
                continue;
            }
            at /= dest;
            const std::string abs = normalized(at);
            if (abs.empty() || contains(abs) || inSystemDir(abs) || !attachedFileFolder(abs).empty()) continue;
            return Outside{outsideRefusal(word, "Changing folder there would leave them, and every later command "
                                                "would run outside."),
                           abs};
        }
    }
    // A relative name that exists here but resolves elsewhere is a link out of the folder.
    static const std::string kBreaks = " \t\r\n'\"`;|&()<>=,";
    std::error_code cwdError;
    const fs::path here = fs::current_path(cwdError);
    const std::string hereResolved = cwdError ? "" : normalized(here);
    size_t checked = 0;
    for (size_t start = command.find_first_not_of(kBreaks);
         start != std::string::npos && checked < 256 && !hereResolved.empty();) {
        const size_t end = command.find_first_of(kBreaks, start);
        const std::string word = command.substr(start, end == std::string::npos ? end : end - start);
        start = end == std::string::npos ? end : command.find_first_not_of(kBreaks, end);
        if (word.empty() || word.size() > 1024 || word[0] == '-' || word[0] == '~') continue;
        // The program being run: a virtual environment's python is a link to the real one.
        const size_t wordAt = end == std::string::npos ? command.size() - word.size() : end - word.size();
        const size_t before = wordAt == 0 ? std::string::npos : command.find_last_not_of(" \t'\"", wordAt - 1);
        if (before == std::string::npos || std::string(";|&\n").find(command[before]) != std::string::npos) continue;
        const fs::path rel = fs::u8path(fromShellPath(word));
        if (rel.has_root_directory() || rel.has_root_name()) continue;
        ++checked;
        // Only a name that stays inside as written: `..` is not this check's business.
        std::string written = (fs::u8path(hereResolved) / rel).lexically_normal().generic_u8string();
        while (written.size() > 1 && written.back() == '/') written.pop_back();
        if (!std::any_of(roots.begin(), roots.end(), [&](const std::string& r) { return under(written, r); })) {
            continue;
        }
        const std::string abs = normalized(here / rel);
        if (std::any_of(roots.begin(), roots.end(), [&](const std::string& r) { return under(abs, r); }) ||
            inSystemDir(abs)) {
            continue;
        }
        return refused(refusal(word) +
                       (abs.empty() ? " It is a link GAIA cannot follow." : " It is a link that leads to " + abs + "."));
    }
    return {};
}

namespace {
using Inside = std::function<bool(const std::string&)>;

// An entry the shell could read through to somewhere else.
bool mayLeadOut(const fs::directory_entry& entry, std::error_code& ec) {
    if (entry.is_symlink(ec) || isLinkPath(entry.path().u8string())) return true;
#ifdef _WIN32
    // A junction is not a symlink to the standard library, so a folder is judged by where it resolves.
    if (entry.is_directory(ec)) return true;
#endif
    return false;
}

// The shell expands a wildcard and reads through a link it matches, and the word never names that
// link. False when the wildcard's folder holds a link that leads out, or can't be told to hold none.
bool wildcardStaysInside(const fs::path& folder, const std::string& word, const Inside& inside) {
    const fs::path pattern = fs::u8path(expandHome(fromShellPath(word)));
    const fs::path parent = pattern.parent_path();
    if (parent.u8string().find_first_of("*?[") != std::string::npos) return false;
    std::error_code ec;
    size_t seen = 0;
    for (fs::directory_iterator it(pattern.is_absolute() ? parent : folder / parent,
                                   fs::directory_options::skip_permission_denied, ec), end;
         !ec && it != end; it.increment(ec)) {
        if (++seen > 5000) return false;
        if (mayLeadOut(*it, ec) && !inside(normalized(it->path()))) return false;
    }
    return true;
}

// For a command that follows links as it walks (grep -R, find -L): false when the tree holds a
// link that leads out, or is too large to tell.
bool treeStaysInside(const fs::path& root, const Inside& inside, bool printsContents = false) {
    std::error_code ec;
    size_t seen = 0;
    // Through folder links, as the command goes: one that leads back up brings the rest of the
    // tree with it. The count below ends a loop of links, and the answer is then "can't tell".
    for (fs::recursive_directory_iterator it(root,
                                             fs::directory_options::skip_permission_denied |
                                                 fs::directory_options::follow_directory_symlink,
                                             ec),
         end;
         !ec && it != end; it.increment(ec)) {
        if (++seen > 20000) return false;
        if (!mayLeadOut(*it, ec)) continue;
        const std::string real = normalized(it->path());
        if (!inside(real)) return false;
        // A link with a plain name that leads to a key file is read as that file.
        if (printsContents && isLinkPath(it->path().u8string()) &&
            isCredentialFileName(fs::u8path(real).filename().u8string())) {
            return false;
        }
    }
    return true;
}

// What a wildcard word hands a program that prints file contents: how many names in `folder` the shell
// can expand it to, and whether one is a key or .env file, by its own name or as a link to one.
struct WildcardRead {
    size_t names = 0;
    bool keyFile = false;
    bool linkToKeyFile = false;
    bool option = false;
};

WildcardRead wildcardRead(const fs::path& folder, const std::string& word) {
    WildcardRead read;
    const fs::path pattern = fs::u8path(expandHome(fromShellPath(word)));
    const std::string leaf = pattern.filename().u8string();
    if (leaf.find_first_of("*?[") == std::string::npos) return read;
    std::error_code ec;
    size_t seen = 0;
    for (fs::directory_iterator it(pattern.is_absolute() ? pattern.parent_path() : folder / pattern.parent_path(),
                                   fs::directory_options::skip_permission_denied, ec), end;
         !ec && it != end; it.increment(ec)) {
        if (++seen > 5000) return {seen, true, true};  // too many to tell
        const std::string name = it->path().filename().u8string();
        // The shell's * and ? pass over a dot file unless the pattern starts with the dot.
        if (!name.empty() && name[0] == '.' && leaf[0] != '.') continue;
        if (!shellWildcardMayMatch(leaf, name)) continue;
        ++read.names;
        // With no folder in front of it, a name that starts with a dash is read as an option.
        if (name[0] == '-' && !pattern.has_parent_path()) read.option = true;
        if (isCredentialFileName(name)) read.keyFile = true;
        if (isLinkPath(it->path().u8string()) &&
            isCredentialFileName(fs::u8path(normalized(it->path())).filename().u8string())) {
            read.linkToKeyFile = true;
        }
    }
    return read;
}

// For a search that prints matches without their file names, which is what hides a key file's lines.
bool treeHoldsCredentialFile(const fs::path& root, bool throughLinks) {
    std::error_code ec;
    size_t seen = 0;
    // A search that follows folder links reads what is behind them; the count below ends a loop of links.
    const fs::directory_options how =
        throughLinks ? fs::directory_options::skip_permission_denied | fs::directory_options::follow_directory_symlink
                     : fs::directory_options::skip_permission_denied;
    for (fs::recursive_directory_iterator it(root, how, ec), end;
         !ec && it != end; it.increment(ec)) {
        if (++seen > 20000) return true;
        const std::string name = it->path().filename().u8string();
        if (name == ".git" && it->is_directory(ec)) {
            it.disable_recursion_pending();
            continue;
        }
        if (isCredentialFileName(name)) return true;
    }
    return false;
}

bool printsFileContents(const std::string& program) {
    static const std::set<std::string> readers = {"cat", "head", "tail", "grep", "type"};
    return readers.count(program) > 0;
}

// GNU programs take any prefix of a long option that names only one: --rec is --recursive.
bool abbreviates(const std::string& word, const char* option) {
    const std::string name = word.substr(0, word.find('='));
    return name.size() > 2 && name.rfind("--", 0) == 0 && std::string(option).rfind(name, 0) == 0;
}

// The files and folders a grep command is given: its words less the options, their values and
// the pattern (the first plain word, unless -e or -f gave one).
std::vector<std::string> grepFileOperands(const std::vector<std::string>& words) {
    static const char* const takesValue[] = {"--regexp",        "--file",         "--max-count",   "--label",
                                             "--binary-files",  "--devices",      "--directories", "--context",
                                             "--after-context", "--before-context", "--include",   "--exclude",
                                             "--exclude-dir",   "--exclude-from", "--group-separator"};
    // grep takes options wherever they stand, so an -e after the first plain word still makes
    // that word a file.
    std::vector<std::string> plain;
    bool patternGiven = false, optionsEnded = false;
    for (size_t i = 1; i < words.size(); ++i) {
        const std::string& w = words[i];
        if (!optionsEnded && w == "--") {
            optionsEnded = true;
            continue;
        }
        if (!optionsEnded && w.size() > 1 && w[0] == '-') {
            if (w[1] == '-') {
                const bool valued = std::any_of(std::begin(takesValue), std::end(takesValue),
                                                [&](const char* option) { return abbreviates(w, option); });
                if (abbreviates(w, "--regexp") || abbreviates(w, "--file")) patternGiven = true;
                if (valued && w.find('=') == std::string::npos) ++i;
                continue;
            }
            const size_t valued = w.find_first_of("efmABCdDX", 1);
            if (valued != std::string::npos && (w[valued] == 'e' || w[valued] == 'f')) patternGiven = true;
            if (valued == w.size() - 1) ++i;
            continue;
        }
        plain.push_back(w);
    }
    if (!patternGiven && !plain.empty()) plain.erase(plain.begin());
    return plain;
}

// grep -h / --no-filename, or -z, which names the file once and not on each line: matches come
// back without the file they are from. A count or a list of names (-c, -l, -L, -q) prints no line at all.
bool dropsFileNames(const std::vector<std::string>& words, bool cutLater = false) {
    if (words[0] != "grep") return false;
    // Long options whose value may be the next word, which is then no option whatever it looks like.
    static const char* const takesValue[] = {"--regexp",        "--file",         "--max-count",   "--label",
                                             "--binary-files",  "--devices",      "--directories", "--context",
                                             "--after-context", "--before-context", "--include",   "--exclude",
                                             "--exclude-dir",   "--exclude-from", "--group-separator"};
    bool drops = false;
    for (size_t i = 1; i < words.size(); ++i) {
        const std::string& w = words[i];
        if (w == "--") break;  // the rest are the pattern and the files
        if (w.size() < 2 || w[0] != '-') continue;
        if (w[1] == '-') {
            // First: --file is a whole option, and also the start of --files-with-matches.
            if (std::any_of(std::begin(takesValue), std::end(takesValue),
                            [&](const char* option) { return abbreviates(w, option); })) {
                if (w.find('=') == std::string::npos) ++i;
                continue;
            }
            if (abbreviates(w, "--count") || abbreviates(w, "--files-with-matches") ||
                abbreviates(w, "--files-without-match") || abbreviates(w, "--quiet") || abbreviates(w, "--silent")) {
                return false;
            }
            // --null alone is -Z, which keeps each file's name.
            drops = drops || abbreviates(w, "--no-filename") ||
                    (abbreviates(w, "--null-data") && w.substr(0, w.find('=')) != "--null");
            continue;
        }
        // Letters after one that takes a value (-e, -f, -m, -A, -X...) are that value, not more options.
        const size_t valued = w.find_first_of("efmABCdDX", 1);
        const std::string flags = w.substr(1, valued - 1);
        if (valued == w.size() - 1) ++i;  // its value is the next word
        if (flags.find_first_of("clLq") != std::string::npos) return false;
        drops = drops || flags.find_first_of("hz") != std::string::npos;
    }
    // A later step of the command that may not hand each line on whole takes the file name off too.
    return drops || cutLater;
}

// A later step of a command that hands on each line it is given whole and unchanged, or prints
// nothing of it: what a search printed still starts with the file each line came from. Only forms
// known to do that count; any other option (tail -c, grep -o, cat -n, -z, --color, --label) may
// cut the name off or put something in front of it.
bool keepsLinesWhole(const std::vector<std::string>& words) {
    const std::string& program = words[0];
    static const std::set<std::string> readsItsInput = {"cat", "head", "tail", "grep"};
    if (!readsItsInput.count(program)) return true;  // wc counts; the rest print their own text
    const auto wholeNumber = [](const std::string& text) {
        return !text.empty() && std::all_of(text.begin(), text.end(), [](unsigned char c) { return std::isdigit(c); });
    };
    static const char* const grepKeeps[] = {"--ignore-case",     "--invert-match",  "--word-regexp", "--line-regexp",
                                            "--extended-regexp", "--fixed-strings", "--basic-regexp", "--perl-regexp",
                                            "--count",           "--quiet",         "--silent",       "--no-messages",
                                            "--line-number"};
    for (size_t i = 1; i < words.size(); ++i) {
        const std::string& w = words[i];
        // tail's old +N starts at a line, but +Nc and +Nb start at a byte, part-way into one.
        if (program == "tail" && w.size() > 1 && w[0] == '+' && !wholeNumber(w.substr(1))) return false;
        if (w.size() < 2 || w[0] != '-') continue;  // a pattern, a count, a file, or - for the input
        if (program == "cat") return false;
        if (program == "grep") {
            if (w[1] == '-') {
                // --regexp=... gives a pattern; nothing else long is taken on trust.
                if (abbreviates(w, "--regexp") && !abbreviates(w, "--recursive")) {
                    if (w.find('=') == std::string::npos) ++i;
                    continue;
                }
                if (std::none_of(std::begin(grepKeeps), std::end(grepKeeps),
                                 [&](const char* option) { return abbreviates(w, option); })) {
                    return false;
                }
                continue;
            }
            // -i -v -w -x -E -F -G -P -c -q -s -n, then -e PATTERN or -m NUM ending the cluster.
            const size_t valued = w.find_first_of("em", 1);
            if (w.substr(1, valued - 1).find_first_not_of("ivwxEFGPcqsn") != std::string::npos) return false;
            if (valued == w.size() - 1) ++i;
            continue;
        }
        // head and tail: a number of lines, in any of its spellings.
        if (w == "-n" || (abbreviates(w, "--lines") && w.find('=') == std::string::npos)) {
            ++i;
            continue;
        }
        if (w == "-q" || w == "-v" || abbreviates(w, "--quiet") || abbreviates(w, "--silent") ||
            abbreviates(w, "--verbose")) {
            continue;  // whether each file's name is printed above its lines
        }
        const size_t digits = w.find_first_not_of("+-", 2);
        const bool lines = (w[1] == 'n' && digits != std::string::npos && wholeNumber(w.substr(digits))) ||
                           wholeNumber(w.substr(1)) ||
                           (abbreviates(w, "--lines") && w.find('=') != std::string::npos);
        if (!lines) return false;
    }
    return true;
}

// Programs that read the folder they run in when given no path, as the read-only check allows them.
bool readsItsFolder(const std::vector<std::string>& words) {
    static const std::set<std::string> listers = {"ls", "dir", "find", "du"};
    if (listers.count(words[0])) return true;
    if (words[0] != "grep") return false;
    for (size_t i = 1; i < words.size(); ++i) {
        const std::string& w = words[i];
        if (abbreviates(w, "--recursive") || abbreviates(w, "--dereference-recursive") ||
            abbreviates(w, "--directories") || w == "recurse") {
            return true;
        }
        if (w.size() > 1 && w[0] == '-' && w[1] != '-' && w.find_first_of("rR") != std::string::npos) return true;
    }
    return false;
}

bool followsLinks(const std::vector<std::string>& words) {
    const std::string& program = words[0];
    for (size_t i = 1; i < words.size(); ++i) {
        const std::string& w = words[i];
        if (w.size() < 2 || w[0] != '-') continue;
        if (abbreviates(w, "--dereference") || abbreviates(w, "--dereference-recursive") ||
            abbreviates(w, "--follow") || w == "-follow") {
            return true;
        }
        if (w[1] == '-') continue;
        if (program == "find") {
            if (w == "-L") return true;
        } else if (program == "grep") {
            if (w.find('R') != std::string::npos) return true;  // -L lists files; -R follows links
        } else if (w.find('L') != std::string::npos) {
            return true;
        }
    }
    return false;
}
}  // namespace

bool Workspace::linksStayInside(const std::string& dir) const {
    const std::vector<std::string> roots = this->roots();
    const Inside inside = [&roots](const std::string& abs) {
        return std::any_of(roots.begin(), roots.end(), [&](const std::string& r) { return under(abs, r); });
    };
    std::error_code ec;
    const fs::path p = fs::u8path(dir);
    if (!fs::is_directory(p, ec)) return true;
    return treeStaysInside(p, inside);
}

bool Workspace::holdsLinks(const std::string& path) {
    std::error_code ec;
    const fs::path p = fs::u8path(path);
    const fs::file_status st = fs::symlink_status(p, ec);
    if (ec || st.type() == fs::file_type::not_found) return false;
    if (isLink(st) || isLinkPath(path)) return true;
    if (!fs::is_directory(st)) return false;
    size_t seen = 0;
    for (fs::recursive_directory_iterator it(p, fs::directory_options::skip_permission_denied, ec), end;
         !ec && it != end; it.increment(ec)) {
        if (++seen > 20000) return true;
        if (it->is_symlink(ec) || isLinkPath(it->path().u8string())) return true;
    }
    return false;
}

bool Workspace::readsStayInside(const std::vector<std::vector<std::string>>& segments,
                                const std::string& cwd) const {
    const std::vector<std::string> roots = this->roots();
    const Inside inside = [&roots](const std::string& abs) {
        return std::any_of(roots.begin(), roots.end(), [&](const std::string& r) { return under(abs, r); });
    };
    struct Folder {
        std::string path;
        bool inside;
    };
    // `cd` in a pipeline changes nothing and `cd` after ; or && does, so a
    // later word is checked against every folder the command could be in.
    const std::string start = normalized(fs::u8path(cwd.empty() ? roots.front() : fromShellPath(cwd)));
    if (start.empty()) return false;
    std::vector<Folder> folders = {{start, inside(start)}};
    for (const auto& words : segments) {
        if (words.empty()) return false;
        const bool cutLater = std::any_of(&words + 1, segments.data() + segments.size(),
                                          [](const std::vector<std::string>& later) {
                                              return !later.empty() && !keepsLinesWhole(later);
                                          });
        const bool cd = words[0] == "cd";
        // Home, or the previous folder: `cd`, `cd -`, and `cd` with only an option (`cd --`, `cd -P`).
        if (cd && (words.size() != 2 || words[1].empty() || words[1][0] == '-')) return false;
        // The shell picks the folder a wildcard stands for, and every later word is read from it.
        if (cd && words[1].find_first_of("*?[") != std::string::npos) return false;
        // With CDPATH set, `cd name` can land in a folder that is not under this one.
        const char* cdPath = std::getenv("CDPATH");
        if (cd && cdPath != nullptr && *cdPath != '\0') return false;
        if (followsLinks(words)) {
            bool named = false;
            for (size_t i = 1; i < words.size(); ++i) {
                if (words[i].empty() || words[i][0] == '-') continue;
                for (const auto& folder : folders) {
                    const fs::path p = fs::u8path(expandHome(fromShellPath(words[i])));
                    const fs::path dir = p.is_absolute() ? p : fs::u8path(folder.path) / p;
                    std::error_code ec;
                    if (!fs::is_directory(dir, ec)) continue;
                    named = true;
                    if (!treeStaysInside(dir, inside, printsFileContents(words[0]))) return false;
                }
            }
            for (const auto& folder : folders) {
                if (!named && !(folder.inside && treeStaysInside(fs::u8path(folder.path), inside,
                                                                 printsFileContents(words[0])))) {
                    return false;
                }
            }
        }
        for (size_t i = 1; i < words.size(); ++i) {
            std::string w = words[i];
            if (w.empty()) continue;
            if (w[0] == '-') {
                const size_t eq = w.find('=');
                if (eq != std::string::npos) w = w.substr(eq + 1);
                else if (w.find_first_of("/\\") != std::string::npos) return false;  // -f/etc/x
                else {
                    // -fname and -Xname: a file of patterns, written against its option letter.
                    const char* takesFile = words[0] == "grep" ? "f" : words[0] == "du" ? "X" : "";
                    const size_t at = w[1] == '-' ? std::string::npos : w.find_first_of(takesFile, 1);
                    if (at == std::string::npos || at + 1 >= w.size()) continue;
                    w = w.substr(at + 1);
                }
                if (w.empty()) continue;
            }
            if (w[0] == '~' && w != "~" && w.rfind("~/", 0) != 0) return false;  // ~other-user
            if (outsideNetworkPath(w, roots)) return false;
            // A component such as .* can match the parent folder.
            for (size_t at = 0; at < w.size(); ++at) {
                if (w[at] != '.' || (at > 0 && w[at - 1] != '/' && w[at - 1] != '\\')) continue;
                const size_t end = w.find_first_of("/\\", at);
                if (w.substr(at, end - at).find_first_of("*?[") != std::string::npos) return false;
            }
            const fs::path p = fs::u8path(expandHome(fromShellPath(w)));
            const bool relative = !p.has_root_directory() && !p.has_root_name();
            if (w.find_first_of("*?[") != std::string::npos) {
                for (const auto& folder : folders) {
                    if (relative && !folder.inside) return false;  // it could match any file there
                    if (!wildcardStaysInside(fs::u8path(folder.path), w, inside)) return false;
                    const WildcardRead read = wildcardRead(fs::u8path(folder.path), w);
                    if (read.option) return false;
                    if (!printsFileContents(words[0])) continue;
                    // Reading several files, grep names the file on each line, and a key file's lines are hidden.
                    const bool named = words[0] == "grep" && read.names > 1 && !dropsFileNames(words, cutLater);
                    if (read.linkToKeyFile || (read.keyFile && !named)) return false;
                }
            }
            const size_t known = folders.size();
            for (size_t f = 0; f < known; ++f) {
                const fs::path at = p.is_absolute() ? p : fs::u8path(folders[f].path) / p;
                const std::string abs = normalized(at);
                if (inside(abs)) {
                    if (cd) folders.push_back({abs, true});
                    // A link named notes.txt that leads to .env is read as .env.
                    else if (printsFileContents(words[0]) &&
                             isCredentialFileName(fs::u8path(abs).filename().u8string())) {
                        return false;
                    }
                    continue;
                }
                // The shell may stand beside an attached file and read it, nothing else there.
                if (cd) {
                    if (attachedFileFolder(abs).empty()) return false;
                    folders.push_back({abs, false});
                    continue;
                }
                if (p.has_root_directory() && (inSystemDir(abs) || looksLikePattern(abs))) continue;
                // In an outside folder a word that names nothing there is a search term, not a file.
                std::error_code ec;
                if (!folders[f].inside && relative && fs::symlink_status(at, ec).type() == fs::file_type::not_found) {
                    continue;
                }
                return false;
            }
        }
        if (dropsFileNames(words, cutLater) && readsItsFolder(words)) {
            bool named = false;
            for (const std::string& operand : grepFileOperands(words)) {
                // The shell picks the folders a wildcard stands for.
                if (operand.find_first_of("*?[") != std::string::npos) return false;
                for (const auto& folder : folders) {
                    const fs::path p = fs::u8path(expandHome(fromShellPath(operand)));
                    const fs::path dir = p.is_absolute() ? p : fs::u8path(folder.path) / p;
                    std::error_code ec;
                    // A file that is named is judged by its own name, above.
                    if (fs::exists(dir, ec)) named = true;
                    if (!fs::is_directory(dir, ec)) continue;
                    if (treeHoldsCredentialFile(dir, followsLinks(words))) return false;
                }
            }
            for (const auto& folder : folders) {
                if (!named && treeHoldsCredentialFile(fs::u8path(folder.path), followsLinks(words))) return false;
            }
        }
        // From an attached file's folder, a lister or recursive search reads every other upload there,
        // even one that names the granted file in an option (ls --ignore=it, grep -r -f it).
        for (const auto& folder : folders) {
            if (!folder.inside && readsItsFolder(words)) return false;
        }
    }
    return true;
}

std::string Workspace::attachedFileFolder(const std::string& folder) const {
    if (folder.empty()) return "";
    const std::string abs = normalized(fs::u8path(fromShellPath(folder)));
    const std::vector<std::string> roots = this->roots();
    if (abs.empty() || std::any_of(roots.begin(), roots.end(), [&](const std::string& r) { return under(abs, r); })) {
        return "";
    }
    const bool holds = std::any_of(roots.begin(), roots.end(), [&](const std::string& r) {
        std::error_code ec;
        return !fs::is_directory(fs::u8path(r), ec) && normalized(fs::u8path(r).parent_path()) == abs;
    });
    return holds ? abs : "";
}

ToolInfo Workspace::confine(ToolInfo tool, std::shared_ptr<const Workspace> ws,
                            std::vector<std::string> pathArgs) {
    ToolCallback inner = std::move(tool.callback);
    tool.callback = [inner, ws, pathArgs](const json& args) -> json {
        for (const auto& name : pathArgs) {
            if (!args.contains(name) || !args[name].is_string()) continue;
            const std::string why = ws->checkPath(args[name].get<std::string>());
            if (!why.empty()) return json{{"status", "error"}, {"error", why}};
        }
        return inner(args);
    };
    return tool;
}

ToolInfo Workspace::confineShell(ToolInfo tool, std::shared_ptr<const Workspace> ws,
                                 std::string commandArg, bool posixShell,
                                 std::function<bool(const json&)> provenInside,
                                 std::function<std::string()> shellCwd) {
    ToolCallback inner = std::move(tool.callback);
    tool.callback = [inner, ws, commandArg, posixShell, provenInside, shellCwd](const json& args) -> json {
        if (args.contains(commandArg) && args[commandArg].is_string() && !(provenInside && provenInside(args))) {
            const std::string why = ws->judgeCommand(args[commandArg].get<std::string>(), posixShell,
                                                     shellCwd ? shellCwd() : "")
                                        .refusal;
            if (!why.empty()) return json{{"status", "error"}, {"error", why}};
        }
        return inner(args);
    };
    return tool;
}

}  // namespace gaia
