// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/workspace.h"
#include "gaia/ignore.h"
#include "gaia/process.h"
#include "gaia/secrets.h"
#include "gaia/security.h"
#include "gaia/shell_guard.h"
#include "long_option.h"
#include "path_utils.h"
#include "sha256.h"
#include "shell_words.h"
#include "text_util.h"

#include <algorithm>
#include <atomic>
#include <cctype>
#include <cerrno>
#include <chrono>
#include <condition_variable>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <functional>
#include <iomanip>
#include <iostream>
#include <iterator>
#include <map>
#include <mutex>
#include <optional>
#include <random>
#include <regex>
#include <set>
#include <sstream>
#include <stdexcept>
#include <system_error>
#include <thread>

#ifdef _WIN32
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace fs = std::filesystem;

namespace gaia {

namespace {

// Folders and paths are UTF-8 strings here, as a model and the UI write them.
std::string spelled(const fs::path& abs) {
    std::string s = abs.generic_u8string();
#ifdef _WIN32
    s = gaia::detail::lowerAscii(std::move(s));
#endif
    // A drive keeps its slash: "c:" alone is the current folder on that drive.
    const size_t least = abs.has_root_name() && s.size() > 2 && s[1] == ':' ? 3 : 1;
    while (s.size() > least && s.back() == '/') s.pop_back();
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
        if (!ec && (isLink(st) || st.type() == fs::file_type::unknown)) return true;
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
    return path.size() > root.size() && path.compare(0, root.size(), root) == 0 &&
           (root.back() == '/' || path[root.size()] == '/');
}

// True for a network or device path that lies under no root. Decided on the spelling alone.
bool outsideNetworkPath(const std::string& path, const std::vector<std::string>& roots) {
#ifdef _WIN32
    const auto slash = [](char c) { return c == '\\' || c == '/'; };
    if (path.size() < 2 || !slash(path[0])) return false;
    const bool nt = path.size() > 3 && path[1] == '?' && path[2] == '?' && slash(path[3]);
    if (!slash(path[1]) && !nt) return false;
    std::string s = fs::u8path(path).lexically_normal().generic_u8string();
    s = gaia::detail::lowerAscii(std::move(s));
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

// The file tools expand ~ with the same function, so what is judged is what is opened.
std::string expandHome(const std::string& p) { return paths::expandUser(p); }

using paths::fromShellPath;

// expandHome for a word of a command. To a shell, ~\x is a name and not a place in the home folder.
std::string homeInShell(const std::string& word) {
    const std::string named = fromShellPath(word);
    return named.rfind("~\\", 0) == 0 ? named : expandHome(named);
}

#ifdef _WIN32
// The line cmd.exe runs: each %NAME% this process has a value for, replaced by it. A name with no
// value, or a form such as %NAME:~0,2%, stays as written.
std::string expandCmdVariables(const std::string& command) {
    std::string out;
    size_t at = 0;
    for (size_t open; (open = command.find('%', at)) != std::string::npos;) {
        const size_t close = command.find('%', open + 1);
        if (close == std::string::npos) break;
        const std::string name = command.substr(open + 1, close - open - 1);
        const bool plain = !name.empty() && std::all_of(name.begin(), name.end(), [](char c) {
            return static_cast<unsigned char>(c) > ' ' && static_cast<unsigned char>(c) < 0x7f && c != ':' && c != '=';
        });
        std::string value;
        out.append(command, at, open - at);
        if (plain && readEnvVar(name.c_str(), value)) {
            out += value;
            at = close + 1;
        } else {
            out += '%';
            at = open + 1;
        }
    }
    out.append(command, at, std::string::npos);
    return out;
}

// Where cmd.exe finds \x or /x (the current drive's root) or D:x (drive D's current folder) for a shell
// standing in `cwd`. Another drive's current folder is the one cmd.exe inherits in =D:, else its
// root. "" when that drive does not exist, so the word names nothing.
std::string cmdDrivePlace(const std::string& word, const std::string& cwd) {
    std::error_code ec;
    const fs::path here = cwd.empty() ? fs::current_path(ec) : fs::u8path(fromShellPath(cwd));
    const std::string drive = here.root_name().u8string();
    if (word[0] == '\\' || word[0] == '/') return drive + word;
    const std::string rest = word.substr(2);
    if (drive.size() == 2 && std::tolower(static_cast<unsigned char>(drive[0])) ==
                                 std::tolower(static_cast<unsigned char>(word[0]))) {
        return rest.empty() ? here.u8string() : (here / fs::u8path(rest)).u8string();
    }
    const std::wstring name = {L'=', static_cast<wchar_t>(std::toupper(static_cast<unsigned char>(word[0]))), L':'};
    std::wstring current(GetEnvironmentVariableW(name.c_str(), nullptr, 0), L'\0');
    const DWORD got = current.empty() ? 0 : GetEnvironmentVariableW(name.c_str(), current.data(),
                                                                    static_cast<DWORD>(current.size()));
    current.resize(got < current.size() ? got : 0);
    const fs::path folder =
        current.empty() ? fs::path(std::wstring(name.begin() + 1, name.end()) + L"\\") : fs::path(current);
    if (!fs::exists(folder.root_path(), ec)) return "";
    return rest.empty() ? folder.u8string() : (folder / fs::u8path(rest)).u8string();
}
#endif

// One argument as cmd.exe reads it: its text without the quotes, and where each character sits in the line.
struct CmdWord {
    std::string text;
    std::vector<size_t> at;
    std::vector<bool> quoted;
    std::string program;  // of its command, lowercased, without a leading @
    size_t index = 0;     // 0 for the program itself
    bool cdPath = false;  // everything a cd or chdir names
};

bool isCmdCd(const std::string& program) { return program == "cd" || program == "chdir"; }

std::string cmdProgramName(const std::string& word) {
    const std::string lower = detail::lowerAscii(word);
    return lower.empty() || lower[0] != '@' ? lower : lower.substr(1);
}

// The words of a cmd.exe line. A " runs to the closing quote and is dropped, so D:"\x" is D:\x, and an
// unquoted ^ is dropped. cd and chdir, after an optional /d, take the rest of their command up to
// & | < or > as one path, spaces and all.
std::vector<CmdWord> cmdWords(const std::string& line) {
    std::vector<CmdWord> words;
    CmdWord w;
    // cmd.exe ends a command at & | ) outside its own quotes, which ^" neither opens nor closes; the
    // program then groups its words by every quote it sees, ^" included.
    bool lineQuote = false, quote = false, begun = false, cd = false;
    size_t index = 0;
    int depth = 0;
    std::string program;
    const auto erase = [&w](size_t from, size_t to) {
        w.text.erase(from, to - from);
        w.at.erase(w.at.begin() + static_cast<std::ptrdiff_t>(from), w.at.begin() + static_cast<std::ptrdiff_t>(to));
        w.quoted.erase(w.quoted.begin() + static_cast<std::ptrdiff_t>(from),
                       w.quoted.begin() + static_cast<std::ptrdiff_t>(to));
    };
    const auto blankAt = [&w](size_t k) {
        return !w.quoted[k] && std::string(" \t\v\f,;=").find(w.text[k]) != std::string::npos;
    };
    const auto flush = [&] {
        if (cd && index > 0) {
            size_t lead = 0;
            while (lead < w.text.size() && blankAt(lead)) ++lead;
            erase(0, lead);
            if (w.text.size() >= 2 && !w.quoted[0] && w.text[0] == '/' && (w.text[1] == 'd' || w.text[1] == 'D')) {
                erase(0, 2);
                lead = 0;
                while (lead < w.text.size() && blankAt(lead)) ++lead;
                erase(0, lead);
            }
            size_t tail = w.text.size();
            while (tail > 0 && !w.quoted[tail - 1] && (w.text[tail - 1] == ' ' || w.text[tail - 1] == '\t')) --tail;
            erase(tail, w.text.size());
            w.cdPath = true;
        }
        if (begun) {
            if (index == 0) {
                program = cmdProgramName(w.text);
                cd = isCmdCd(program);
            }
            w.program = program;
            w.index = index++;
            if (!w.text.empty()) words.push_back(std::move(w));
        }
        w = CmdWord{};
        begun = false;
    };
    const auto endCommand = [&] {
        flush();
        quote = false;
        index = 0;
        program.clear();
        cd = false;
    };
    for (size_t i = 0; i < line.size(); ++i) {
        char c = line[i];
        bool escaped = false;
        if (!lineQuote && c == '^' && i + 1 < line.size()) {
            c = line[++i];
            escaped = true;
        }
        // cd"x", cd..\x, cd\x and cd/d x are cd with an argument.
        if (!quote && index == 0 && begun && std::string(".\\/\"").find(c) != std::string::npos &&
            isCmdCd(cmdProgramName(w.text))) {
            flush();
        }
        if (c == '"') {
            if (!escaped) lineQuote = !lineQuote;
            quote = !quote;
            begun = true;
            continue;
        }
        if (!lineQuote && !escaped) {
            if (c == '&' || c == '|' || c == '\n' || c == '\r' || (c == ')' && depth > 0)) {
                if (c == ')') --depth;
                endCommand();
                continue;
            }
            if (c == '(' && index == 0 && !begun) {
                ++depth;
                continue;
            }
            if (c == '<' || c == '>') {
                // cmd.exe takes a redirect out of the command: a cd's path runs on around it.
                const bool inCd = cd && index > 0;
                if (!inCd) {
                    flush();
                } else if (!w.text.empty() && std::isdigit(static_cast<unsigned char>(w.text.back())) &&
                           (w.text.size() == 1 || w.text[w.text.size() - 2] == ' ' ||
                            w.text[w.text.size() - 2] == '\t')) {
                    erase(w.text.size() - 1, w.text.size());  // the 2 of 2>nul
                }
                size_t j = i + 1;
                if (j < line.size() && line[j] == c) ++j;
                if (j < line.size() && line[j] == '&') ++j;
                while (j < line.size() && (line[j] == ' ' || line[j] == '\t')) ++j;
                CmdWord target;
                for (bool q = false; j < line.size(); ++j) {
                    char t = line[j];
                    if (!q && t == '^' && j + 1 < line.size()) {
                        t = line[++j];
                        if (t != '"') {
                            target.text += t;
                            target.at.push_back(j);
                            target.quoted.push_back(true);
                        }
                        continue;
                    }
                    if (t == '"') {
                        q = !q;
                        continue;
                    }
                    const bool ends = std::string(" \t\v\f&|<>\r\n").find(t) != std::string::npos;
                    if (!q && (ends || (t == ')' && depth > 0))) break;
                    target.text += t;
                    target.at.push_back(j);
                    target.quoted.push_back(q);
                }
                target.program = program;
                target.index = index > 0 ? index++ : 1;  // never taken for the program
                if (!target.text.empty()) words.push_back(std::move(target));
                i = j - 1;
                continue;
            }
        }
        if (!quote && (c == ' ' || c == '\t' || c == '\v' || c == '\f' ||
                       (index == 0 && (c == ',' || c == ';' || c == '=')))) {
            if (cd && index > 0 && begun) {
                w.text += c;
                w.at.push_back(i);
                w.quoted.push_back(false);
                continue;
            }
            flush();
            continue;
        }
        w.text += c;
        w.at.push_back(i);
        w.quoted.push_back(quote);
        begun = true;
    }
    flush();
    return words;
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
    lower = gaia::detail::lowerAscii(std::move(lower));
    return lower == "scripts";
#else
    return false;
#endif
}

namespace {

bool makePrivateDir(const fs::path& dir, std::string& error) {
#ifdef _WIN32
    std::error_code ec;
    fs::create_directory(dir, ec);
    if (ec) {
        error = ec.message();
        return false;
    }
    const fs::file_status st = fs::symlink_status(dir, ec);
    if (ec || isLink(st) || st.type() != fs::file_type::directory) {
        error = "not a directory";
        return false;
    }
    return true;
#else
    if (::mkdir(dir.c_str(), 0700) != 0 && errno != EEXIST) {
        error = std::strerror(errno);
        return false;
    }
    struct stat st {};
    if (::lstat(dir.c_str(), &st) != 0) {
        error = std::strerror(errno);
        return false;
    }
    if (S_ISLNK(st.st_mode) || !S_ISDIR(st.st_mode)) {
        error = "not a directory";
        return false;
    }
    if (st.st_uid != ::getuid()) {
        error = "owned by another user";
        return false;
    }
    if ((st.st_mode & 0777) != 0700 && ::chmod(dir.c_str(), 0700) != 0) {
        error = std::strerror(errno);
        return false;
    }
    return true;
#endif
}

std::string canonicalOrRaw(const fs::path& p) {
    std::error_code ec;
    const fs::path real = fs::canonical(p, ec);
    return (ec ? p : real).u8string();
}

#ifdef _WIN32
constexpr const char* kScratchFix = "free some disk space or point TEMP at a folder you can write to.\n";
#else
constexpr const char* kScratchFix = "free some disk space or point TMPDIR at a folder you can write to.\n";
#endif
}  // namespace

std::string stableScratchDir(const std::string& anchor) {
    constexpr const char* kScratchPrefix = "gaia-scratch-";
    std::error_code ec;
    const fs::path tempRoot = fs::temp_directory_path(ec);
    if (ec || tempRoot.empty()) {
        std::cerr << "gaiacpp: no scratch folder, because the system temp folder can't be used ("
                  << (ec ? ec.message() : "it has no path") << "). Large tool results will be shown clipped; " << kScratchFix;
        return "";
    }

#ifdef _WIN32
    const std::string owner = getEnvVar("USERNAME");
#else
    const std::string owner = std::to_string(static_cast<unsigned long>(::getuid()));
#endif
    const fs::path anchorPath = anchor.empty() ? fs::current_path(ec) : fs::u8path(expandHome(anchor));
    std::string resolvedAnchor = normalized(anchorPath);
    if (resolvedAnchor.empty()) {
        resolvedAnchor = spelled(fs::absolute(anchorPath, ec).lexically_normal());
    }

    Sha256 hasher;
    const std::string key = owner + ":" + resolvedAnchor;
    hasher.update(key.data(), key.size());
    const std::string digest = hasher.hex().substr(0, 12);

    const fs::path candidate = tempRoot / (std::string(kScratchPrefix) + digest);
    std::string err;
    if (makePrivateDir(candidate, err)) {
        return canonicalOrRaw(candidate);
    }

    // The deterministic path is unusable (symlink, wrong owner, non-directory, etc.):
    // fall back to a fresh unique private directory and warn loudly, matching gaiapy.
#ifdef _WIN32
    std::mt19937_64 rng(std::random_device{}());
    for (int attempt = 0; attempt < 32; ++attempt) {
        std::ostringstream oss;
        oss << kScratchPrefix << std::hex << std::setw(12) << std::setfill('0') << (rng() & 0xffffffffffffULL);
        const fs::path fallback = tempRoot / oss.str();
        std::error_code fbEc;
        if (fs::create_directory(fallback, fbEc) && !fbEc) {
            const fs::file_status st = fs::symlink_status(fallback, fbEc);
            if (!fbEc && !isLink(st) && st.type() == fs::file_type::directory) {
                const std::string chosen = canonicalOrRaw(fallback);
                std::cerr << "gaiacpp: scratch directory " << candidate.u8string() << " is unusable (" << err
                          << "); using " << chosen << " for this session\n";
                return chosen;
            }
        }
    }
#else
    const std::string tmpl = (tempRoot / (std::string(kScratchPrefix) + "XXXXXX")).string();
    std::vector<char> buf(tmpl.begin(), tmpl.end());
    buf.push_back('\0');
    if (char* made = ::mkdtemp(buf.data())) {
        const std::string chosen = canonicalOrRaw(fs::path(made));
        std::cerr << "gaiacpp: scratch directory " << candidate.u8string() << " is unusable (" << err
                  << "); using " << chosen << " for this session\n";
        return chosen;
    }
#endif
    std::cerr << "gaiacpp: scratch directory " << candidate.u8string() << " is unusable (" << err
              << ") and no fallback scratch directory could be created. Large tool results will be shown clipped; "
              << kScratchFix;
    return "";
}

namespace {

constexpr const char* kScratchDirPrefix = "gaia-scratch-";
constexpr std::chrono::hours kScratchStaleAfter{24};
// Well under kScratchStaleAfter, so a folder in use never looks stale.
constexpr std::chrono::hours kScratchHeartbeat{1};

std::mutex& scratchMu() {
    static std::mutex mu;
    return mu;
}

// Serialize the check and removal with the next process opening the same
// folder. Never keep a thread-owned mutex across turns or across threads.
std::unique_ptr<MachineLock> scratchOperation() {
    try {
        auto guard = std::make_unique<MachineLock>("native-scratch-cleanup");
        if (guard->acquire(5000)) return guard;
        std::cerr << "gaiacpp: timed out waiting for scratch folder cleanup\n";
    } catch (const std::exception& e) {
        std::cerr << "gaiacpp: cannot coordinate scratch folders: " << e.what() << "\n";
    }
    return {};
}

// The OS drops the last reference on process exit, including a crash. On
// Windows use a named object so an open handle never blocks folder recreation.
class ScratchLease {
public:
    ScratchLease(const fs::path& path, bool exclusive) {
#ifdef _WIN32
        Sha256 hash;
        const auto key = spelled(path);
        hash.update(key.data(), key.size());
        const auto name = "Local\\gaia-scratch-holder-" + hash.hex();
        handle_ = CreateEventA(nullptr, TRUE, FALSE, name.c_str());
        if (handle_ && exclusive && GetLastError() == ERROR_ALREADY_EXISTS) {
            CloseHandle(handle_);
            handle_ = nullptr;
        }
#else
        fd_ = ::open(path.c_str(), O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC | O_RDONLY);
        if (fd_ >= 0 && ::flock(fd_, (exclusive ? LOCK_EX : LOCK_SH) | LOCK_NB) != 0) {
            ::close(fd_);
            fd_ = -1;
        }
#endif
    }
    ScratchLease(const ScratchLease&) = delete;
    ScratchLease& operator=(const ScratchLease&) = delete;
#ifdef _WIN32
    ~ScratchLease() { if (handle_) CloseHandle(handle_); }
    bool held() const { return handle_ != nullptr; }
    bool covers(const fs::path&) const { return held(); }  // Named by path, independent of the directory.

private:
    HANDLE handle_ = nullptr;
#else
    ~ScratchLease() { if (fd_ >= 0) ::close(fd_); }
    bool held() const { return fd_ >= 0; }
    bool covers(const fs::path& path) const {
        struct stat held {}, current {};
        return fd_ >= 0 && ::fstat(fd_, &held) == 0 && ::lstat(path.c_str(), &current) == 0 &&
               held.st_dev == current.st_dev && held.st_ino == current.st_ino;
    }

private:
    int fd_ = -1;
#endif
};

struct ScratchHolders {
    int count = 0;
    std::unique_ptr<ScratchLease> lease;
};

std::map<std::string, ScratchHolders>& scratchHolders() {
    static std::map<std::string, ScratchHolders> holders;
    return holders;
}

bool scratchSwept = false;

bool isScratchFolderName(const fs::path& dir) {
    return dir.filename().u8string().rfind(kScratchDirPrefix, 0) == 0;
}

// A folder itself, never a link to one.
bool isRealFolder(const fs::path& path) {
#ifdef _WIN32
    // Asked of Windows: not every C++ library tells a junction from a folder.
    const DWORD attrs = ::GetFileAttributesW(path.c_str());
    return attrs != INVALID_FILE_ATTRIBUTES && (attrs & FILE_ATTRIBUTE_DIRECTORY) != 0 &&
           (attrs & FILE_ATTRIBUTE_REPARSE_POINT) == 0;
#else
    std::error_code ec;
    return fs::symlink_status(path, ec).type() == fs::file_type::directory;
#endif
}

void setChangedNow(const fs::path& dir, std::error_code& ec) {
#ifdef _WIN32
    // MinGW's last_write_time() can't change a folder.
    const HANDLE h = ::CreateFileW(dir.c_str(), FILE_WRITE_ATTRIBUTES,
                                   FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr, OPEN_EXISTING,
                                   FILE_FLAG_BACKUP_SEMANTICS, nullptr);
    FILETIME now;
    ::GetSystemTimeAsFileTime(&now);
    const bool ok = h != INVALID_HANDLE_VALUE && ::SetFileTime(h, nullptr, nullptr, &now);
    ec = ok ? std::error_code() : std::error_code(static_cast<int>(::GetLastError()), std::system_category());
    if (h != INVALID_HANDLE_VALUE) ::CloseHandle(h);
#else
    fs::last_write_time(dir, fs::file_time_type::clock::now(), ec);
#endif
}

void touchFolder(const fs::path& dir) {
    std::error_code ec;
    const fs::file_time_type changed = fs::last_write_time(dir, ec);
    if (!ec && fs::file_time_type::clock::now() - changed < std::chrono::hours(1)) return;  // new, or in use already
    setChangedNow(dir, ec);
    if (ec) std::cerr << "gaiacpp: could not mark scratch folder " << dir.u8string() << " in use: " << ec.message() << "\n";
}

// The newest change time of @p dir and the entries directly in it.
fs::file_time_type lastActivity(const fs::path& dir, std::error_code& ec) {
    fs::file_time_type newest = fs::last_write_time(dir, ec);
    if (ec) return newest;
    for (fs::directory_iterator it(dir, ec), end; !ec && it != end; it.increment(ec)) {
        std::error_code entryEc;
        const fs::file_time_type t = fs::last_write_time(it->path(), entryEc);
        if (!entryEc && t > newest) newest = t;
    }
    return newest;
}

// Deletes @p dir one entry at a time, so @p stop is obeyed within one file. A link goes, never what it names.
void removeFolder(const fs::path& dir, const std::atomic<bool>& stop, std::error_code& ec) {
    std::vector<fs::path> entries;
    for (fs::directory_iterator it(dir, ec), end; !ec && it != end; it.increment(ec)) entries.push_back(it->path());
    for (const fs::path& entry : entries) {
        if (ec || stop) return;
        if (isRealFolder(entry)) {
            removeFolder(entry, stop, ec);
        } else {
            fs::remove(entry, ec);
        }
    }
    if (!ec && !stop) fs::remove(dir, ec);
}

// Renames @p dir, when it is stale and not held here, so nobody can take it up while it is deleted.
// Returns the new path, or an empty one when the folder stays.
fs::path claimStaleFolder(const fs::path& dir, fs::file_time_type cutoff, std::error_code& ec) {
    std::lock_guard<std::mutex> lock(scratchMu());
    if (scratchHolders().count(spelled(dir))) return {};
    auto guard = scratchOperation();
    if (!guard || !isRealFolder(dir)) return {};
    ScratchLease removal(dir, true);
    if (!removal.held()) return {};
    std::error_code ageEc;
    const fs::file_time_type last = lastActivity(dir, ageEc);
    if (ageEc || last > cutoff) return {};
    std::ostringstream name;
    name << kScratchDirPrefix << "old-" << std::hex << std::random_device{}() << std::random_device{}();
    const fs::path claimed = dir.parent_path() / name.str();
    fs::rename(dir, claimed, ec);
    if (ec == std::errc::no_such_file_or_directory) ec.clear();  // another process swept it first
    else if (!ec) return claimed;
    return {};
}

ScratchSweep sweepScratchDirs(const fs::path& tempRoot, std::chrono::seconds staleAfter, const std::atomic<bool>& stop) {
    ScratchSweep sweep;
    sweep.thread = std::this_thread::get_id();
    const fs::file_time_type cutoff = fs::file_time_type::clock::now() - staleAfter;
    std::vector<fs::path> candidates;
    std::error_code ec;
    for (fs::directory_iterator it(tempRoot, ec), end; !ec && it != end; it.increment(ec)) {
        if (stop) return sweep;
        if (!isScratchFolderName(it->path()) || !isRealFolder(it->path())) continue;
        // Its own time is one of the times lastActivity() looks at: when that is recent, so is the folder.
        std::error_code timeEc;
        const fs::file_time_type changed = it->last_write_time(timeEc);
        if (!timeEc && changed <= cutoff) candidates.push_back(it->path());
    }
    int failed = 0;
    std::string firstFailure;
    for (const fs::path& dir : candidates) {
        if (stop) break;
#ifndef _WIN32
        struct stat st {};
        if (::lstat(dir.c_str(), &st) != 0 || st.st_uid != ::getuid()) continue;
#endif
        ++sweep.opened;
        std::error_code rmEc;
        const fs::path claimed = claimStaleFolder(dir, cutoff, rmEc);
        if (!claimed.empty()) removeFolder(claimed, stop, rmEc);
        if (rmEc) {
            if (failed++ == 0) firstFailure = (claimed.empty() ? dir : claimed).u8string() + ": " + rmEc.message();
        } else if (!claimed.empty() && !stop) {
            ++sweep.removed;
        }
    }
    if (failed > 0) {
        std::cerr << "gaiacpp: could not remove " + std::to_string(failed) + " stale scratch folder(s), first: " +
                         firstFailure + "\n";
    }
    return sweep;
}

fs::path scratchTempRoot() {
    std::error_code ec;
    const fs::path tempRoot = fs::temp_directory_path(ec);
    return ec || tempRoot.empty() ? fs::path() : fs::u8path(canonicalOrRaw(tempRoot));
}

}  // namespace

void touchHeldScratchDirs() {
    std::vector<fs::path> held;
    {
        std::lock_guard<std::mutex> lock(scratchMu());
        for (const auto& holder : scratchHolders()) held.push_back(fs::u8path(holder.first));
    }
    for (const fs::path& dir : held) {
        if (isRealFolder(dir)) touchFolder(dir);
    }
}

namespace {

// The thread that clears stale scratch folders, then keeps the held ones marked in use.
// Stopped and joined when the process exits.
class ScratchKeeper {
public:
    static ScratchKeeper& instance() {
        static ScratchKeeper keeper;
        return keeper;
    }

    void start(const fs::path& tempRoot) {
        std::lock_guard<std::mutex> starting(startMu_);
        stop();
        {
            std::lock_guard<std::mutex> lock(mu_);
            stop_ = false;
            swept_ = false;
        }
        try {
            thread_ = std::thread([this, tempRoot] { run(tempRoot); });
        } catch (const std::system_error& e) {
            std::lock_guard<std::mutex> lock(mu_);
            swept_ = true;
            std::cerr << "gaiacpp: stale scratch folders were not cleared, because no thread could be started: "
                      << e.what() << "\n";
        }
    }

    ScratchSweep wait() {
        std::unique_lock<std::mutex> lock(mu_);
        changed_.wait(lock, [this] { return swept_; });
        return sweep_;
    }

private:
    // Built after what the thread uses, so destroyed (and the thread joined) before it.
    ScratchKeeper() {
        scratchMu();
        scratchHolders();
    }
    ~ScratchKeeper() { stop(); }

    void stop() {
        {
            std::lock_guard<std::mutex> lock(mu_);
            stop_ = true;
        }
        changed_.notify_all();
        if (thread_.joinable()) thread_.join();
    }

    void run(const fs::path& tempRoot) {
        ScratchSweep sweep;
        try {
            sweep = sweepScratchDirs(tempRoot, kScratchStaleAfter, stop_);
        } catch (const std::exception& e) {
            std::cerr << std::string("gaiacpp: clearing stale scratch folders failed: ") + e.what() + "\n";
        }
        std::unique_lock<std::mutex> lock(mu_);
        sweep_ = sweep;
        swept_ = true;
        changed_.notify_all();
        while (!changed_.wait_for(lock, kScratchHeartbeat, [this] { return stop_.load(); })) {
            lock.unlock();
            try {
                touchHeldScratchDirs();
            } catch (const std::exception& e) {
                std::cerr << std::string("gaiacpp: could not mark scratch folders in use: ") + e.what() + "\n";
            }
            lock.lock();
        }
    }

    std::mutex startMu_;
    std::mutex mu_;
    std::condition_variable changed_;
    std::atomic<bool> stop_{false};
    bool swept_ = true;
    ScratchSweep sweep_;
    std::thread thread_;
};

bool removeScratchDir(const fs::path& path) {
    // Only ever a folder this code made in temp, whatever the caller passed.
    if (!isScratchFolderName(path)) return false;
    ScratchLease removal(path, true);
    if (!removal.held()) return false;
    std::error_code ec;
    fs::remove_all(path, ec);
    if (ec) {
        std::cerr << "gaiacpp: could not remove scratch folder " << path.u8string() << ": " << ec.message() << "\n";
        return false;
    }
    return true;
}

}  // namespace

ScratchSweep sweepStaleScratchDirs(std::chrono::seconds staleAfter) {
    const fs::path tempRoot = scratchTempRoot();
    if (tempRoot.empty()) return {};
    return sweepScratchDirs(tempRoot, staleAfter, std::atomic<bool>{false});
}

ScratchSweep waitForScratchSweep() {
    const ScratchSweep sweep = ScratchKeeper::instance().wait();
    std::lock_guard<std::mutex> lock(scratchMu());
    scratchSwept = false;
    return sweep;
}

std::string acquireScratchDir(const std::string& anchor) {
    std::string dir;
    bool sweep = false;
    {
        // Held throughout: the sweep must not take a folder between it being found here and counted as held.
        std::lock_guard<std::mutex> lock(scratchMu());
        auto guard = scratchOperation();
        if (!guard) return "";
        dir = stableScratchDir(anchor);
        if (dir.empty()) return dir;
        const auto path = fs::u8path(dir);
        auto& held = scratchHolders()[spelled(path)];
        if (!held.lease || !held.lease->covers(path)) {
            held.lease = std::make_unique<ScratchLease>(path, false);
            if (!held.lease->held()) {
                if (!held.count) scratchHolders().erase(spelled(path));
                std::cerr << "gaiacpp: could not hold scratch folder " << dir << "\n";
                return "";
            }
        }
        ++held.count;
        touchFolder(path);
        sweep = !scratchSwept;
        scratchSwept = true;
    }
    if (sweep) {
        if (const fs::path tempRoot = scratchTempRoot(); !tempRoot.empty()) ScratchKeeper::instance().start(tempRoot);
    }
    return dir;
}

bool releaseScratchDir(const std::string& dir) {
    if (dir.empty()) return false;
    const fs::path path = fs::u8path(dir);
    std::lock_guard<std::mutex> lock(scratchMu());
    auto& holders = scratchHolders();
    const auto it = holders.find(spelled(path));
    if (it == holders.end() || --it->second.count > 0) return false;
    auto guard = scratchOperation();
    holders.erase(it);
    return guard && removeScratchDir(path);
}

void releaseAllScratchDirs() {
    std::lock_guard<std::mutex> lock(scratchMu());
    auto guard = scratchOperation();
    auto& holders = scratchHolders();
    for (auto& holder : holders) {
        holder.second.lease.reset();
        if (guard) removeScratchDir(fs::u8path(holder.first));
    }
    holders.clear();
}

bool ensureScratchDir(const std::string& dir) {
    if (dir.empty()) return false;
    const fs::path path = fs::u8path(dir);
    std::error_code ec;
    const fs::file_status st = fs::symlink_status(path, ec);
    const bool exists = !ec && st.type() == fs::file_type::directory;
    std::lock_guard<std::mutex> lock(scratchMu());
    auto it = scratchHolders().find(spelled(path));
    if (exists && (it == scratchHolders().end() || it->second.lease->covers(path))) return false;
    auto guard = scratchOperation();
    if (!guard) throw std::runtime_error("Cannot coordinate scratch folder recreation");
    std::string err;
    if (!makePrivateDir(path, err)) {
        throw std::runtime_error("scratch folder " + dir + " was deleted and could not be re-created: " + err);
    }
    if (it != scratchHolders().end()) {
        auto lease = std::make_unique<ScratchLease>(path, false);
        if (!lease->held()) throw std::runtime_error("Cannot hold re-created scratch folder " + dir);
        it->second.lease = std::move(lease);
    }
    if (exists) return false;  // Another process already recreated it.
    std::cerr << "gaiacpp: scratch folder " << dir << " had been deleted; re-created it\n";
    return true;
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

std::string resolveWriteTarget(const std::string& path) {
    if (path.empty()) return "";
    std::error_code ec;
    const fs::path abs = fs::absolute(fs::u8path(path), ec);
    if (ec) return "";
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
        if (!isLink(st)) {
            // Some other reparse point: judged by where it opens, or refused when it opens nowhere.
            if (st.type() == fs::file_type::unknown && !fs::exists(next, ec)) return "";
            at = next;
            continue;
        }
        if (++hops > 40) return "";  // a loop, or a chain too long to trust
        if (fs::exists(next, ec) && !ec) {
            // A link to something that exists: the system says where it leads.
            at = fs::canonical(next, ec);
            if (ec) return "";
            continue;
        }
        const fs::path target = fs::read_symlink(next, ec);
        if (ec || target.empty()) return "";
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
    if (const auto env = envAllowedPaths()) {
        ceiling_.emplace();
        for (const auto& e : *env) ceiling_->push_back(normalized(fs::u8path(e)));
    }
    for (const auto& r : roots) {
        for (auto& kept : withinCeiling(normalized(fs::u8path(expandHome(r))))) {
            if (std::find(roots_.begin(), roots_.end(), kept) == roots_.end()) roots_.push_back(std::move(kept));
        }
    }
}

std::vector<std::string> Workspace::withinCeiling(const std::string& root) const {
    if (!ceiling_) return {root};
    std::vector<std::string> kept;
    for (const auto& limit : *ceiling_) {
        if (under(root, limit)) kept.push_back(root);
        else if (under(limit, root)) kept.push_back(limit);
    }
    return kept;
}

std::vector<std::string> Workspace::roots() const {
    std::lock_guard<std::mutex> lock(mu_);
    return roots_;
}

void Workspace::addRoot(const std::string& path) {
    const std::vector<std::string> kept = withinCeiling(normalized(fs::u8path(expandHome(path))));
    std::lock_guard<std::mutex> lock(mu_);
    for (const auto& root : kept) {
        if (std::find(roots_.begin(), roots_.end(), root) == roots_.end()) roots_.push_back(root);
    }
}

void Workspace::setRemedy(std::string remedy) {
    std::lock_guard<std::mutex> lock(mu_);
    remedy_ = std::move(remedy);
}

void Workspace::setReadOnlyRoots(std::function<std::vector<std::string>()> provider) {
    std::lock_guard<std::mutex> lock(mu_);
    readOnly_ = std::move(provider);
}

void Workspace::setScratch(std::string dir) {
    std::lock_guard<std::mutex> lock(mu_);
    scratch_ = std::move(dir);
}

namespace {
// A shared temp folder as `path` spells it, and the part after it as "/x"; nullopt when it is under none.
std::optional<std::pair<std::string, std::string>> underSharedTemp(const std::string& path) {
    for (const char* temp : {"/tmp", "/var/tmp", "/private/tmp", "/private/var/tmp", "$TMPDIR", "$TEMP", "$TMP"}) {
        const size_t n = std::strlen(temp);
        if (path.compare(0, n, temp) != 0 || (path.size() > n && path[n] != '/' && path[n] != '\\')) continue;
        std::string rest = fs::u8path(path.substr(n)).generic_u8string();
        while (!rest.empty() && rest.back() == '/') rest.pop_back();
        if ((rest + "/").find("/../") != std::string::npos) return std::nullopt;
        return std::make_pair(std::string(temp), rest);
    }
    return std::nullopt;
}
}  // namespace

std::string Workspace::scratchPathFor(const std::string& path) const {
    std::string scratch;
    {
        std::lock_guard<std::mutex> lock(mu_);
        scratch = scratch_;
    }
    const auto rest = scratch.empty() ? std::nullopt : underSharedTemp(path);
    // Forward slashes read the same in bash, in PowerShell and to the file tools.
    return rest ? fs::u8path(scratch).generic_u8string() + rest->second : "";
}

std::string Workspace::scratchPathForNew(const std::string& path) const {
    const std::string instead = scratchPathFor(path);
    if (instead.empty()) return "";
    // A subfolder already there can be another project or an export destination, however deep in it the
    // new file goes. Keep its usual approval.
    const auto [folder, rest] = *underSharedTemp(path);
    const std::string top = rest.substr(0, rest.find('/', 1));
    const auto taken = [&top](const std::string& temp) {
        std::error_code ec;
        return fs::symlink_status(fs::u8path(temp + top), ec).type() != fs::file_type::not_found;
    };
    if (path[0] != '$' && taken(folder)) return "";
    // $TMPDIR, and Git Bash's /tmp, are the system's temp folder.
    std::error_code ec;
    const fs::path temp = fs::temp_directory_path(ec);
    return ec || taken(temp.u8string()) ? "" : instead;
}

std::shared_ptr<const Workspace> Workspace::forReading() const {
    std::vector<std::string> roots;
    std::function<std::vector<std::string>()> provider;
    std::string remedy, scratch;
    {
        std::lock_guard<std::mutex> lock(mu_);
        roots = roots_;
        provider = readOnly_;
        remedy = remedy_;
        scratch = scratch_;
    }
    // The constructor holds every root to GAIA_ALLOWED_PATHS again.
    auto view = std::make_shared<Workspace>(std::move(roots));
    view->setRemedy(std::move(remedy));
    view->setScratch(std::move(scratch));
    if (!provider) return view;
    for (const auto& extra : provider()) {
        if (extra.empty()) continue;
        for (auto& kept : view->withinCeiling(normalized(fs::u8path(expandHome(extra))))) {
            std::lock_guard<std::mutex> lock(view->mu_);
            if (std::find(view->roots_.begin(), view->roots_.end(), kept) != view->roots_.end()) continue;
            view->roots_.push_back(kept);
            view->readOnlyRoots_.push_back(std::move(kept));
        }
    }
    return view;
}

std::shared_ptr<const Workspace> Workspace::including(const std::vector<std::string>& extra) const {
    std::vector<std::string> roots;
    std::string remedy;
    {
        std::lock_guard<std::mutex> lock(mu_);
        roots = roots_;
        remedy = remedy_;
    }
    roots.insert(roots.end(), extra.begin(), extra.end());
    auto view = std::make_shared<Workspace>(std::move(roots));
    view->setRemedy(std::move(remedy));
    return view;
}

bool Workspace::readOnlyAt(const std::string& real) const {
    if (real.empty()) return false;
    const std::string abs = spelled(fs::u8path(real));
    std::lock_guard<std::mutex> lock(mu_);
    const auto readOnly = [&](const std::string& r) {
        return std::find(readOnlyRoots_.begin(), readOnlyRoots_.end(), r) != readOnlyRoots_.end();
    };
    bool inReadOnly = false;
    for (const auto& r : roots_) {
        if (!under(abs, r)) continue;
        if (!readOnly(r)) return false;
        inReadOnly = true;
    }
    return inReadOnly;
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

bool Workspace::outsideShare(const std::string& path) const {
    return paths::namesShare(path) && outsideNetworkPath(path, roots());
}

std::string Workspace::noFolderRefusal() const {
    if (!roots().empty()) return "";
    std::string limits;
    for (const auto& limit : ceiling_.value_or(std::vector<std::string>{})) limits += (limits.empty() ? "" : ", ") + limit;
    return "Refused: no folder is open to GAIA in this chat, so it can't run commands. "
           "GAIA_ALLOWED_PATHS limits GAIA to " + (limits.empty() ? "no folder" : limits) +
           ", and the chat's folder is outside that. Don't try another command. Tell the user to choose a "
           "folder inside that limit for this chat, or to change GAIA_ALLOWED_PATHS.";
}

std::string Workspace::refusal(const std::string& path, bool suggestScratch) const {
    std::string list, remedy;
    {
        std::lock_guard<std::mutex> lock(mu_);
        for (const auto& r : roots_) list += (list.empty() ? "" : ", ") + r;
        remedy = remedy_;
    }
    if (remedy.empty()) {
        remedy = "If the user needs another folder, say so: they can start the agent with --allow-dir <folder>.";
    }
    if (ceiling_) {
        std::string limits;
        for (const auto& c : *ceiling_) limits += (limits.empty() ? "" : ", ") + c;
        remedy = "GAIA_ALLOWED_PATHS limits this run to " + limits + ", and no approval can widen that. " + remedy;
    }
    if (list.empty()) list = "none are open";
    if (const std::string instead = suggestScratch ? scratchPathForNew(path) : ""; !instead.empty()) {
        return "Refused: use " + instead + " instead of " + path + ". The shared temp folder is outside the "
               "folders this agent may use (" + list + "). Keep every other temporary file in that folder too.";
    }
    const std::string own = suggestScratch ? scratchPathFor(path) : "";
    return "Refused: " + path + " is outside the folders this agent may use (" + list + "). Work inside them. " +
           (own.empty() ? "" : "For a temporary file of your own, use " + own + ". ") + remedy;
}

std::string Workspace::outsideRefusal(const std::string& word, const std::string& why, bool suggestScratch) const {
    return refusal(word, suggestScratch) + (why.empty() ? "" : " " + why);
}

Workspace::Place Workspace::locate(const std::string& path, const std::string& cwd, PathUse use) const {
    const std::vector<std::string> roots = this->roots();
    const std::string expanded = homeInShell(path);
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
    } else if (inSystemDir(abs) ||
               (absolute && looksLikePattern(abs) && (use == PathUse::PossibleMention || scratchPathFor(path).empty()))) {
        // Git Bash knows /tmp even if it is absent at the drive root. Apply that extra check to
        // files the shell uses. A word in a message or remote command can refer to another machine.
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
    Outside out{refusal(path), "", scratchPathForNew(path)};
    const std::string expanded = expandHome(path);
    if (outsideNetworkPath(expanded, roots())) return out;
    const std::string target = resolveWriteTarget(expanded);
    // Approving a place outside GAIA_ALLOWED_PATHS could not let it through, so don't ask.
    if (!target.empty() && withinCeiling(spelled(fs::u8path(target))).empty()) return out;
    out.askPath = target;  // as the system spells it: the user reads this on the card
    return out;
}

namespace {
// /s, /b, /a:d, /-c, /? : a cmd.exe switch rather than a place.
bool looksLikeCmdSwitch(const std::string& token) {
    static const std::regex switchRe(R"(/-?[A-Za-z?](?::[^/\\]*)?)");
    return token.size() <= 64 && std::regex_match(token, switchRe);
}

// No network-share host holds these, so a "host" that does is a regex (`\\S+`, `/\d{3}`).
const char* const kRegexSyntax = "+*{}()[]|^$";

// The /g or //g closing a lone s command of sed; anything it can't prove from the text stays a path.
bool closesPlainSedSubstitution(const std::string& command, size_t at, const std::string& token) {
    const size_t slashes = token.find_first_not_of('/');
    if (slashes != 1 && slashes != 2) return false;
    if (slashes + 1 != token.size() || std::string("gpiIMm").find(token.back()) == std::string::npos) return false;
    const size_t end = at + token.size();
    if (end >= command.size()) return false;
    if (end + 1 < command.size() && std::string(" \t\n;|&<>").find(command[end + 1]) == std::string::npos) return false;
    static const std::string kPlain = "-_./,:+@%";
    static const std::set<std::string> kOptions = {"-n", "-E", "-r", "-i", "-e", "-s", "-u", "-z"};
    std::vector<std::pair<std::string, bool>> words;  // the segment's finished words, and whether quoted
    std::string word;
    bool inWord = false, quotedWord = false, scriptOpensWord = false;
    char quote = '\0';
    size_t scriptStart = 0;
    const auto flush = [&] {
        if (inWord) words.emplace_back(word, quotedWord);
        word.clear();
        inWord = quotedWord = false;
    };
    for (size_t i = 0; i < at; ++i) {
        const char c = command[i];
        if (quote != '\0') {
            if (c == quote) {
                quote = '\0';
            } else if (quote == '"') {
                // Only what bash leaves as written inside double quotes.
                if (c == '$' || c == '`') return false;
                if (c == '\\' && !std::isalnum(static_cast<unsigned char>(command[i + 1]))) return false;
            }
            continue;
        }
        if (c == '\'' || c == '"') {
            quote = c;
            scriptStart = i + 1;
            scriptOpensWord = !inWord;
            inWord = quotedWord = true;
        } else if (c == ' ' || c == '\t') {
            flush();
        } else if (c == '|' || c == ';' || c == '&' || c == '\n') {
            flush();
            words.clear();
        } else if (std::isalnum(static_cast<unsigned char>(c)) || kPlain.find(c) != std::string::npos) {
            word += c;
            inWord = true;
        } else {
            return false;
        }
    }
    if (quote == '\0' || command[end] != quote || !scriptOpensWord) return false;
    if (words.empty() || words[0].second || words[0].first != "sed") return false;
    bool sawExpression = false;
    for (size_t i = 1; i < words.size(); ++i) {
        if (words[i].second) {
            // A quoted word before the script is an earlier -e script, never a bare argument.
            if (words[i - 1].second || words[i - 1].first != "-e") return false;
            continue;
        }
        if (!kOptions.count(words[i].first)) return false;
        sawExpression = sawExpression || words[i].first == "-e";
    }
    if (sawExpression && (words.back().second || words.back().first != "-e")) return false;
    const std::string script = command.substr(scriptStart, at - scriptStart);
    if (script.rfind("s/", 0) != 0 || script.find('\n') != std::string::npos) return false;
    return std::count(script.begin(), script.end(), '/') == (slashes == 1 ? 2 : 1);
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

bool Workspace::reportsOnlySizes(const std::string& program, const std::vector<std::string>& args) {
    if (program == "df") return true;
    if (program != "du") return false;
    // Exact words only: GNU du also takes abbreviations, so --al is --all.
    static const std::set<std::string> plainLong = {
        "--", "--null", "--apparent-size", "--bytes", "--total", "--dereference-args", "--human-readable", "--si",
        "--inodes", "--dereference", "--count-links", "--no-dereference", "--separate-dirs", "--summarize",
        "--one-file-system"};
    static const std::string plainShort = "0bcDHhkLlmPSsxAgr";
    bool summarizes = false;
    for (const std::string& word : args) {
        if (word.find_first_of("$`") != std::string::npos) return false;
        std::string a;  // as the shell passes it: '-a' and \-a are -a
        std::copy_if(word.begin(), word.end(), std::back_inserter(a), [](char c) { return c != '\'' && c != '"' && c != '\\'; });
        if (a.size() < 2 || a[0] != '-') continue;
        if (a[1] == '-') {
            if (!plainLong.count(a)) return false;
            summarizes = summarizes || a == "--summarize";
        } else {
            if (a.find_first_not_of(plainShort, 1) != std::string::npos) return false;
            summarizes = summarizes || a.find('s') != std::string::npos;
        }
    }
    return summarizes;
}

std::string Workspace::checkCommand(const std::string& command, bool posixShell) const {
    return judgeCommand(command, posixShell).refusal;
}

Workspace::Outside Workspace::judgeCommand(const std::string& written, bool posixShell,
                                           const std::string& cwd) const {
    const auto refused = [](std::string why) { return Outside{std::move(why), "", ""}; };
    const std::vector<std::string> roots = this->roots();
    const auto tooLong = [&](size_t size) {
        return refused("Refused: the command is " + std::to_string(size) + " bytes long and the limit is " +
                       std::to_string(kMaxCommandBytes) + ". Write long input to a file and have the command read it.");
    };
    if (written.size() > kMaxCommandBytes) return tooLong(written.size());
#ifdef _WIN32
    // cmd.exe expands %NAME% before any program sees the line; bash is given nul as /dev/null.
    const std::string command = posixShell ? rewriteCmdNullRedirects(written) : expandCmdVariables(written);
    if (command.size() > kMaxCommandBytes) return tooLong(command.size());
#else
    const std::string& command = written;
#endif
    // Absolute POSIX paths, ~/ paths and Windows drive paths, as standalone words. Found by hand:
    // std::regex recurses once per character, and a 60,000-character word overflows the stack.
    std::vector<std::pair<size_t, std::string>> pathWords;
    std::set<size_t> cmdRelativeAt;
    const std::vector<CmdWord> cmdLine = posixShell ? std::vector<CmdWord>{} : cmdWords(command);
    // A path word starting at `k` of `text`, whose character before it is `before` (0 at its start).
    const auto pathStart = [&](const std::string& text, size_t k, char before, bool& cmdRelative) {
        const char c = text[k];
        const char next = k + 1 < text.size() ? text[k + 1] : '\0';
        const char third = k + 2 < text.size() ? text[k + 2] : '\0';
        const bool starts = c == '/' || (c == '~' && next == '/') ||
                            (std::isalpha(static_cast<unsigned char>(c)) && next == ':' &&
                             (third == '\\' || third == '/'));
        // cmd.exe: \x on the current drive's root, D:x in drive D's current folder.
        cmdRelative = false;
#ifdef _WIN32
        cmdRelative = !posixShell && !starts && before != ':' &&
                      ((c == '\\' && next != '\\') || (std::isalpha(static_cast<unsigned char>(c)) && next == ':'));
        // ...and /x is \x there, not Git Bash's spelling of a drive.
        if (!posixShell && c == '/' && next != '/') cmdRelative = true;
#else
        (void)before;
#endif
        return starts || cmdRelative;
    };
    if (posixShell) {
        for (size_t i = 0; i < command.size(); ++i) {
            static const std::string kBefore = " \t\n\v\f\r'\"=(:,`", kEnds = " \t\n\v\f\r'\"`;|&()<>,";
            if (i > 0 && kBefore.find(command[i - 1]) == std::string::npos) continue;
            bool cmdRelative = false;
            if (!pathStart(command, i, i > 0 ? command[i - 1] : '\0', cmdRelative)) continue;
            const size_t end = (std::min)(command.find_first_of(kEnds, i), command.size());
            // A PowerShell string embedded in a Bash argument can end in /dev/null\".
            // The backslash quotes the double quote. Keep the device name for the usual check.
            size_t wordEnd = end;
            if (end < command.size() && command[end] == '"' && command.compare(i, 5, "/dev/") == 0 &&
                command[end - 1] == '\\' && command[end - 2] != '\\') {
                --wordEnd;
            }
            pathWords.emplace_back(i, command.substr(i, wordEnd - i));
            i = end;  // the character that ended this word may open the next
        }
    } else {
        // cmd.exe's own words, quotes taken out; within one, a path may also start after = : , ; and the like.
        static const std::string kBefore = "'=(:,`;", kEnds = "'`;()<>,";
        for (const CmdWord& w : cmdLine) {
            const std::string& t = w.text;
            for (size_t k = 0; k < t.size(); ++k) {
                if (k > 0 && (w.cdPath || w.quoted[k - 1] || kBefore.find(t[k - 1]) == std::string::npos)) continue;
                bool cmdRelative = false;
                if (!pathStart(t, k, k > 0 ? t[k - 1] : '\0', cmdRelative)) continue;
                size_t end = k;
                while (end < t.size() && (w.cdPath || w.quoted[end] || kEnds.find(t[end]) == std::string::npos)) ++end;
                pathWords.emplace_back(w.at[k], t.substr(k, end - k));
                if (cmdRelative) cmdRelativeAt.insert(w.at[k]);
                // As for a relative cd below: the part before a , ; or = is judged too.
                for (size_t cut = 0; w.cdPath && cut < t.size(); ++cut) {
                    if (w.quoted[cut] || std::string(",;=").find(t[cut]) == std::string::npos) continue;
                    if (cut > 0) pathWords.emplace_back(w.at[0], t.substr(0, cut));
                    break;
                }
                k = end;
            }
        }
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
    // The words after the program in the command segment a word at `at` belongs to.
    const auto argsAround = [&command](size_t at) {
        const size_t segStart = command.find_last_of(";|&\n(", at);
        const size_t from = segStart == std::string::npos ? 0 : segStart + 1;
        const size_t segEnd = command.find_first_of(";|&\n)", at);
        std::istringstream seg(command.substr(from, segEnd == std::string::npos ? std::string::npos : segEnd - from));
        std::vector<std::string> args;
        std::string w;
        bool sawProgram = false;
        while (seg >> w) {
            if (sawProgram) args.push_back(w);
            else sawProgram = w.find('=') == std::string::npos && w != "sudo";
        }
        return args;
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
            if (detail::mayBeLongOption(w, "--regexp") || detail::mayBeLongOption(w, "--file")) return false;
            if (w.rfind("--", 0) != 0 && w.find_first_of("ef") != std::string::npos) return false;
        }
        return sawProgram;
    };
    std::optional<std::string> outsideWord;  // the first place outside that the shell guard finds in this line
    for (const auto& [tokenAt, tokenText] : pathWords) {
        std::string token = tokenText;
        if (!posixShell && looksLikeCmdSwitch(token)) continue;
        // A size is not the files' contents: a folder df or du -s names gets a run card, never a grant of it.
        if (reportsOnlySizes(programBefore(tokenAt), argsAround(tokenAt))) continue;
        if (posixShell && closesPlainSedSubstitution(command, tokenAt, token)) continue;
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
        // `(/\S+)` in inline code is a regex: Windows would read /\ as a network root, and no host is named S+.
        if (token.size() > 2 && token[0] == '/' && token[1] == '\\') {
            const size_t from = token.find_first_not_of("\\/");
            const std::string host =
                from == std::string::npos ? "" : token.substr(from, token.find_first_of("\\/", from) - from);
            if (host.find_first_of(kRegexSyntax) != std::string::npos) continue;
            // sed's s/x/\n/ or s/x/\1/: a one-letter name with nothing after it is an escape.
            if (host.size() == 1 && from + 1 == token.size()) continue;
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
        std::string expanded = homeInShell(token);
#ifdef _WIN32
        if (cmdRelativeAt.count(tokenAt)) {
            // A lone \ is the root only as a whole argument, and echo only prints it.
            const size_t after = tokenAt + token.size();
            const bool whole =
                after == command.size() || std::string(" \t\r\n\";|&").find(command[after]) != std::string::npos;
            const size_t lead = tokenAt == 0 ? std::string::npos : command.find_last_not_of(" \t\"", tokenAt - 1);
            const bool redirected = lead != std::string::npos && (command[lead] == '>' || command[lead] == '<');
            if ((!redirected && detail::lowerAscii(programBefore(tokenAt)) == "echo") || (token == "\\" && !whole)) {
                continue;
            }
            expanded = paths::namesShare(token) ? token : cmdDrivePlace(token, cwd);
            if (expanded.empty()) continue;
        }
#endif
        if (contains(expanded)) continue;
        // Unquoted after a file command, /* or /h*/me is expanded by the shell into real folders.
        const bool unquoted = tokenAt == 0 || std::isspace(static_cast<unsigned char>(command[tokenAt - 1]));
        const fs::path rel = fs::u8path(expanded).relative_path();
        const bool globbedTop = unquoted && !rel.empty() &&
                                rel.begin()->u8string().find_first_of("*?[{") != std::string::npos &&
                                fsCommands.count(programBefore(tokenAt));
        if (outsideNetworkPath(expanded, roots)) {
            // Never looked up, so a regex such as '/\bfoo\b/' is told from a share by how the shell reads it.
            if (posixShell && !globbedTop) {
                if (!outsideWord) {
                    const auto judged = judgeShellCommand(command, cwd, {}, this);
                    outsideWord = judged.outsideMention ? std::string() : judged.outsideWord;
                }
                if (outsideWord->rfind(token, 0) != 0) continue;
            } else if (!posixShell) {
                // /\name alone names no share to open.
                const size_t share = expanded.find_first_of("/\\", expanded.find_first_not_of("/\\"));
                if (share == std::string::npos || expanded.find_first_not_of("/\\", share) == std::string::npos) continue;
            }
            return refused(refusal(token));
        }
        // As with a relative cd below: the shell may step beside an attached file, and what runs there is judged then.
        const std::string program = programBefore(tokenAt);
        if ((program == "cd" || program == "chdir" || program == "pushd") && !attachedFileFolder(expanded).empty()) {
            continue;
        }
        // A virtual environment's python inside an allowed environment runs like a program on PATH.
        const std::string venv = venvRootOf(expanded);
        if (!venv.empty() && contains(venv)) continue;
        const std::string abs = normalized(fs::u8path(expanded));
        // D:x reads from a folder GAIA can only guess at, so a name missing there is no sign of a pattern.
        const bool driveRelative = cmdRelativeAt.count(tokenAt) && token[0] != '\\' && token[0] != '/';
        if (inSystemDir(abs) || (!globbedTop && !driveRelative && looksLikePattern(abs))) continue;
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
        const std::string ask = place.empty() ? "" : resolveWriteTarget(place);
        const std::string instead = scratchPathForNew(token);
        // The raw scan also sees prose in commit messages and heredocs. Preserve the usual
        // folder check, but only redirect a temporary file the shell would actually open.
        if (!instead.empty() && posixShell) {
            const auto judged = judgeShellCommand(command, cwd, {}, this);
            if (judged.outsideMention || judged.outsideWord != token) {
                return Outside{refusal(token, /*suggestScratch=*/false), ask, ""};
            }
        }
        return Outside{refusal(token), ask, instead};
    }
    // \\host\share, which the path pattern above does not see.
    for (size_t at = command.find("\\\\"); at != std::string::npos; at = command.find("\\\\", at + 1)) {
        static const std::string kBefore = " \t\n\v\f\r'\"=(,`", kEnds = " \t\n\v\f\r\\'\"";
        if (at > 0 && kBefore.find(command[at - 1]) == std::string::npos) continue;
        const size_t end = (std::min)(command.find_first_of(kEnds, at + 2), command.size());
        if (end <= at + 2) continue;
        // A regex or string escape (`'\\S+'`, `'\\n'`) names no host: no host name holds + { ( and the like,
        // and a one-letter name with no share after it is an escape.
        const size_t hostEnd = (std::min)(command.find_first_of("\\/", at + 2), end);
        const std::string host = command.substr(at + 2, hostEnd - at - 2);
        const bool regexLike = host.find_first_of(kRegexSyntax) != std::string::npos;
        const bool shareAfter = hostEnd < command.size() && (command[hostEnd] == '\\' || command[hostEnd] == '/');
        if (regexLike || (host.size() == 1 && host != "?" && host != "." && !shareAfter)) continue;
        return refused(refusal(command.substr(at, end - at)));
    }
    // A relative `cd` out of the folders: every later relative name would be read from there.
    {
        std::vector<std::string> cdTo;
        std::set<size_t> probeOnly;  // judged from where the shell stands, without moving it
        if (posixShell) {
            for (size_t from = 0; from < command.size();) {
                const size_t to = (std::min)(command.find_first_of(";|&\n()", from), command.size());
                std::istringstream segment(command.substr(from, to - from));
                from = to + 1;
                std::string program, word;
                if (!(segment >> program >> word)) continue;
                program = detail::lowerAscii(program);
                if (program != "cd" && program != "chdir" && program != "pushd") continue;
                if (word.size() >= 2 && (word.front() == '"' || word.front() == '\'') && word.back() == word.front()) {
                    word = word.substr(1, word.size() - 2);
                }
                cdTo.push_back(word);
            }
        } else {
            for (const CmdWord& w : cmdLine) {
                if (!w.cdPath && !(w.program == "pushd" && w.index == 1)) continue;
                // Whether cd stops at a , ; or = is not settled here, so the part before one is judged too.
                for (size_t k = 0; w.cdPath && k < w.text.size(); ++k) {
                    if (w.quoted[k] || std::string(",;=").find(w.text[k]) == std::string::npos) continue;
                    probeOnly.insert(cdTo.size());
                    cdTo.push_back(w.text.substr(0, k));
                    break;
                }
                cdTo.push_back(w.text);
            }
        }
        std::error_code startError;
        fs::path at = cwd.empty() ? fs::current_path(startError) : fs::u8path(fromShellPath(cwd));
        for (size_t n = 0; n < cdTo.size(); ++n) {
            const std::string& word = cdTo[n];
            if (startError) break;
            const fs::path dest = fs::u8path(fromShellPath(word));
            // An absolute or ~ destination is judged above as a path word.
            if (word.empty() || word[0] == '-' || word[0] == '~' || dest.has_root_directory() || dest.has_root_name()) {
                continue;
            }
            const fs::path next = at / dest;
            if (!probeOnly.count(n)) at = next;
            const std::string abs = normalized(next);
            if (abs.empty() || contains(abs) || inSystemDir(abs) || !attachedFileFolder(abs).empty()) continue;
            return Outside{outsideRefusal(word, "Changing folder there would leave them, and every later command "
                                                "would run outside."),
                           abs, ""};
        }
    }
    // A relative name that exists here but resolves elsewhere is a link out of the folder.
    std::vector<std::string> names;
    if (posixShell) {
        static const std::string kBreaks = " \t\r\n'\"`;|&()<>=,";
        for (size_t start = command.find_first_not_of(kBreaks); start != std::string::npos;) {
            const size_t end = command.find_first_of(kBreaks, start);
            const std::string word = command.substr(start, end == std::string::npos ? end : end - start);
            start = end == std::string::npos ? end : command.find_first_not_of(kBreaks, end);
            // The program being run: a virtual environment's python is a link to the real one.
            const size_t wordAt = end == std::string::npos ? command.size() - word.size() : end - word.size();
            const size_t before = wordAt == 0 ? std::string::npos : command.find_last_not_of(" \t'\"", wordAt - 1);
            if (before == std::string::npos || std::string(";|&\n").find(command[before]) != std::string::npos) {
                continue;
            }
            names.push_back(word);
        }
    } else {
        // cmd.exe's own words; an argument also ends at an unquoted , ; or =.
        static const std::string kBreaks = "'`;=,()";
        for (const CmdWord& w : cmdLine) {
            if (w.index == 0) continue;
            std::string piece;
            for (size_t k = 0; k <= w.text.size(); ++k) {
                if (k < w.text.size() && (w.cdPath || w.quoted[k] || kBreaks.find(w.text[k]) == std::string::npos)) {
                    piece += w.text[k];
                    continue;
                }
                names.push_back(piece);
                piece.clear();
            }
        }
    }
    std::error_code cwdError;
    const fs::path here = fs::current_path(cwdError);
    const std::string hereResolved = cwdError ? "" : normalized(here);
    size_t checked = 0;
    for (const std::string& word : names) {
        if (checked >= 256 || hereResolved.empty()) break;
        if (word.empty() || word.size() > 1024 || word[0] == '-' || word[0] == '~') continue;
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
    if (entry.is_symlink(ec)) return true;
#ifdef _WIN32
    // A junction is not a symlink to the standard library, so a folder is judged by where it resolves.
    if (entry.is_directory(ec)) return true;
#endif
    return false;
}

// The shell expands a wildcard and reads through a link it matches, and the word never names that
// link. False when the wildcard's folder holds a link that leads out, or can't be told to hold none.
bool wildcardStaysInside(const fs::path& folder, const std::string& word, const Inside& inside) {
    const fs::path pattern = fs::u8path(fromShellPath(word));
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
bool treeStaysInside(const fs::path& root, const Inside& inside) {
    std::error_code ec;
    size_t seen = 0;
    for (fs::recursive_directory_iterator it(root, fs::directory_options::skip_permission_denied, ec), end;
         !ec && it != end; it.increment(ec)) {
        if (++seen > 20000) return false;
        if (mayLeadOut(*it, ec) && !inside(normalized(it->path()))) return false;
    }
    return true;
}

// Programs that read the folder they run in when given no path, as the read-only check allows them.
bool readsItsFolder(const std::vector<std::string>& words) {
    static const std::set<std::string> listers = {"ls", "dir", "find", "du"};
    if (listers.count(words[0])) return true;
    if (words[0] != "grep") return false;
    // GNU grep takes any unambiguous prefix of a long option (--recur) and of a -d value (-d rec), so
    // a long option counts as recursive unless it is spelled in full and known not to be.
    static const std::set<std::string> plainLong = {
        "--ignore-case", "--no-ignore-case", "--line-number", "--with-filename", "--no-filename",
        "--files-with-matches", "--files-without-match", "--count", "--only-matching", "--quiet", "--silent",
        "--invert-match", "--word-regexp", "--line-regexp", "--extended-regexp", "--fixed-strings",
        "--basic-regexp", "--perl-regexp", "--text", "--null", "--null-data", "--no-messages", "--byte-offset",
        "--initial-tab", "--binary", "--line-buffered", "--color", "--colour"};
    static const std::set<std::string> valued = {
        "--regexp", "--file", "--include", "--exclude", "--exclude-dir", "--exclude-from", "--max-count",
        "--context", "--after-context", "--before-context", "--label", "--binary-files", "--devices",
        "--color", "--colour", "--group-separator"};
    const auto recursiveValue = [](const std::string& v) { return v != "read" && v != "skip"; };
    for (size_t i = 1; i < words.size(); ++i) {
        const std::string& w = words[i];
        if (w == "--") break;
        if (w.size() < 2 || w[0] != '-') continue;
        if (w[1] == '-') {
            const size_t eq = w.find('=');
            const std::string name = w.substr(0, eq);
            if (name == "--directories") {
                if (eq != std::string::npos ? recursiveValue(w.substr(eq + 1))
                                            : i + 1 >= words.size() || recursiveValue(words[++i])) {
                    return true;
                }
                continue;
            }
            if (eq == std::string::npos && plainLong.count(name)) continue;
            if (valued.count(name)) {
                if (eq == std::string::npos) ++i;  // its value is the next word
                continue;
            }
            return true;
        }
        for (size_t c = 1; c < w.size(); ++c) {
            if (w[c] == 'r' || w[c] == 'R') return true;
            if (w[c] == 'd') {
                if (c + 1 < w.size() ? recursiveValue(w.substr(c + 1))
                                     : i + 1 >= words.size() || recursiveValue(words[++i])) {
                    return true;
                }
                break;
            }
            if (std::string("ABCDefm").find(w[c]) != std::string::npos) {
                if (c + 1 == w.size()) ++i;  // its value is the next word
                break;
            }
        }
    }
    return false;
}

bool followsLinks(const std::vector<std::string>& words) {
    const std::string& program = words[0];
    for (size_t i = 1; i < words.size(); ++i) {
        const std::string& w = words[i];
        if (w.size() < 2 || w[0] != '-') continue;
        if (w == "-follow") return true;
        for (const char* option : {"--dereference", "--dereference-recursive", "--follow"}) {
            if (detail::mayBeLongOption(w, option)) return true;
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

#ifdef _WIN32
// The word grep takes as its pattern, or 0 when an option gives it (-e, -f) or may have taken a word.
// GNU grep reads options after plain words too, so every word is checked before the first plain one counts.
size_t grepPatternIndex(const std::vector<std::string>& words) {
    size_t first = 0;
    for (size_t i = 1; i < words.size(); ++i) {
        const std::string& w = words[i];
        if (w.size() < 2 || w[0] != '-') {
            if (first == 0) first = i;
            continue;
        }
        if (w == "--") {
            if (first != 0) return first;
            return i + 1 < words.size() ? i + 1 : 0;
        }
        if (w[1] == '-') {
            // Without = it may take the next word; --file and --regexp give the pattern.
            if (w.find('=') == std::string::npos) return 0;
            if (detail::mayBeLongOption(w, "--file") || detail::mayBeLongOption(w, "--regexp")) return 0;
            continue;
        }
        if (w.find_first_of("ef") != std::string::npos) return 0;
        if (std::string("ABCmdD").find(w.back()) != std::string::npos) ++i;  // its value is the next word
    }
    return first;
}

// True when word `i` is text the program prints or searches for, never a file it opens.
bool namesNoFile(const std::vector<std::string>& words, size_t i) {
    const std::string& program = words[0];
    if (program == "echo" || program == "basename" || program == "dirname") return true;
    // The shell fills an unquoted wildcard in with file names before grep sees it.
    if (program != "grep" || words[i].find_first_of("*?[") != std::string::npos) return false;
    return i == grepPatternIndex(words);
}
#endif
// Entries one command's credential check may look at; past that the command is asked about.
constexpr size_t kMaxCredentialScan = 20000;
// Entries a refusal's check may look at, as gaiapy's _TREE_CHECK_LIMIT; past that the search is refused.
constexpr size_t kMaxCredentialTreeCheck = 100000;

// Programs that print what is in the files they are given.
bool printsFileContents(const std::string& program) {
    static const std::set<std::string> printers = {"cat", "head", "tail", "grep", "type", "sort", "uniq", "sed"};
    return printers.count(program) != 0;
}

// Judged by the name the system holds: a link, a Windows short name (SERVER~1.KEY) or a trailing
// dot opens a file whose own name the word never spells.
bool isCredentialFile(const fs::path& file) {
    if (isCredentialFileName(file.filename().u8string()) || isGaiaPrivateFile(file)) return true;
    std::error_code ec;
    const fs::path real = fs::canonical(file, ec);
    return !ec && isCredentialFileName(real.filename().u8string());
}

bool namesCredentialFile(const fs::directory_entry& entry) {
    if (isCredentialFileName(entry.path().filename().u8string()) || isGaiaPrivateFile(entry.path())) return true;
    std::error_code ec;
    return entry.is_symlink(ec) && isCredentialFile(entry.path());
}

// Whether a shell could fill the wildcard `pattern` in with `entry`. Errs towards yes: case is
// ignored and a leading dot matched, as a shell option or cmd.exe would have it.
bool wildcardMayMatch(const std::string& pattern, const fs::path& entry) {
    if (pattern.find("[:") != std::string::npos) return true;
    GlobOptions loose;
    loose.caseInsensitive = true;
    const std::string name = entry.filename().u8string();
    if (globMatch(pattern, name, loose)) return true;
#ifdef _WIN32
    // cmd.exe: ? may match nothing, *.* and a trailing dot match a name with no dot, and the 8.3 name counts.
    std::string dos = pattern;
    std::replace(dos.begin(), dos.end(), '?', '*');
    while (!dos.empty() && dos.back() == '.') dos.pop_back();
    if (dos.size() >= 2 && dos.compare(dos.size() - 2, 2, ".*") == 0) dos.erase(dos.size() - 2, 1);
    if (globMatch(dos, name, loose)) return true;
    wchar_t shortName[MAX_PATH];
    const DWORD got = GetShortPathNameW(entry.c_str(), shortName, MAX_PATH);
    if (got > 0 && got < MAX_PATH) {
        const std::string alias = fs::path(shortName).filename().u8string();
        return globMatch(pattern, alias, loose) || globMatch(dos, alias, loose);
    }
#endif
    return false;
}

// True when a search down `root` would read a credential file, or the tree can't be walked to its end.
// With --include patterns grep reads only the files they match.
bool treeHoldsCredentialFile(const fs::path& root, const std::vector<std::string>& includes, bool followLinks,
                             size_t& scanned, std::string* found = nullptr, size_t limit = kMaxCredentialScan) {
    auto options = fs::directory_options::skip_permission_denied;
    if (followLinks) options |= fs::directory_options::follow_directory_symlink;
    std::error_code ec;
    for (fs::recursive_directory_iterator it(root, options, ec), end; !ec && it != end; it.increment(ec)) {
        if (++scanned > limit) return true;
        std::error_code entryError;
        if (it->is_directory(entryError) || !namesCredentialFile(*it)) continue;
        bool read = includes.empty();
        for (const std::string& include : includes) read = read || wildcardMayMatch(include, it->path());
        if (!read) continue;
        if (found) *found = it->path().u8string();
        return true;
    }
    return static_cast<bool>(ec);
}

// True when a program that prints file contents, given the word that resolves to `at`, would print
// a credential file: the file itself, one its wildcard matches, or one under a folder it searches.
bool readsCredentialFile(const fs::path& at, bool wildcard, bool searchesDown, const std::vector<std::string>& includes,
                         bool followLinks, size_t& scanned) {
    std::error_code ec;
    if (!wildcard) {
        const fs::file_status st = fs::status(at, ec);
        if (ec || !fs::exists(st)) return false;
        if (fs::is_directory(st)) return searchesDown && treeHoldsCredentialFile(at, includes, followLinks, scanned);
        return isCredentialFile(at);
    }
    const std::string pattern = at.filename().u8string();
    // With globstar set, ** reaches every folder below.
    if (pattern.empty() || pattern.find("**") != std::string::npos) return true;
    const fs::path parent = at.parent_path();
    if (!fs::is_directory(parent, ec)) {
        // A wildcard in a folder part can match folders this check does not walk.
        if (parent.u8string().find_first_of("*?[") != std::string::npos) return true;
        return ec && ec != std::errc::no_such_file_or_directory;
    }
    for (fs::directory_iterator it(parent, fs::directory_options::skip_permission_denied, ec), end;
         !ec && it != end; it.increment(ec)) {
        if (++scanned > kMaxCredentialScan) return true;
        std::error_code entryError;
        const bool dir = it->is_directory(entryError);
        if (dir ? !searchesDown : !namesCredentialFile(*it)) continue;
        if (!wildcardMayMatch(pattern, it->path())) continue;
        if (!dir || treeHoldsCredentialFile(it->path(), includes, followLinks, scanned)) return true;
    }
    return static_cast<bool>(ec);
}

constexpr size_t kPatternUnknown = std::string::npos;

// Which word grep takes as its pattern: 0 when an option gives it (-e, -f), kPatternUnknown when
// an option GAIA has no rule for may have taken a word.
size_t grepSearchTextIndex(const std::vector<std::string>& words) {
    static const std::set<std::string> flags = {
        "--recursive", "--dereference-recursive", "--ignore-case", "--no-ignore-case", "--line-number",
        "--with-filename", "--no-filename", "--files-with-matches", "--files-without-match", "--count",
        "--only-matching", "--quiet", "--silent", "--invert-match", "--word-regexp", "--line-regexp",
        "--extended-regexp", "--fixed-strings", "--basic-regexp", "--perl-regexp", "--text", "--null",
        "--null-data", "--no-messages", "--byte-offset", "--initial-tab", "--binary", "--line-buffered",
        "--color", "--colour"};
    for (size_t i = 1; i < words.size(); ++i) {
        const std::string& w = words[i];
        if (w.size() < 2 || w[0] != '-') return i;
        if (w == "--") return i + 1 < words.size() ? i + 1 : 0;
        if (w[1] != '-') {
            // As getopt reads it: a letter that takes a value takes the rest of the word, else the next word.
            for (size_t k = 1; k < w.size(); ++k) {
                if (std::string("ABCDXdefm").find(w[k]) == std::string::npos) continue;
                if (w[k] == 'e' || w[k] == 'f') return 0;
                if (k + 1 == w.size()) ++i;
                break;
            }
            continue;
        }
        if (w.find('=') == std::string::npos && flags.count(w)) continue;
        if (detail::mayBeLongOption(w, "--file") || detail::mayBeLongOption(w, "--regexp")) return 0;
        if (w.find('=') == std::string::npos) return kPatternUnknown;
    }
    return 0;
}

// A word the shell rewrites before the program sees it, as gaiapy's _UNRESOLVED_EXPANSION reads it.
bool hasUnresolvedExpansion(const std::string& w) {
    for (size_t i = 0; i < w.size(); ++i) {
        if (w[i] == '`') return true;
        if (w[i] == '$' && i + 1 < w.size()) {
            const unsigned char next = static_cast<unsigned char>(w[i + 1]);
            if (next == '(' || next == '{' || next == '_' || std::isalpha(next)) return true;
        }
        if (w[i] == '%') {
            const size_t close = w.find('%', i + 1);
            if (close != std::string::npos && close > i + 1) return true;
        }
    }
    return false;
}

// A glob the shell fills in, not one inside ${...} (${PWD%/*} cuts a suffix and matches no files).
bool globOutsideExpansion(const std::string& w) {
    std::string bare;
    for (size_t i = 0; i < w.size(); ++i) {
        if (w.compare(i, 2, "${") == 0) {
            const size_t close = w.find('}', i + 2);
            if (close != std::string::npos) {
                i = close;
                continue;
            }
        }
        bare += w[i];
    }
    return bare.find_first_of("*?[") != std::string::npos;
}

// The --include patterns of a grep; none when one is spelled another way, so every file counts.
std::vector<std::string> grepIncludes(const std::vector<std::string>& words) {
    static const std::string option = "--include=";
    std::vector<std::string> includes;
    for (const std::string& w : words) {
        if (w.rfind(option, 0) == 0) includes.push_back(w.substr(option.size()));
        else if (detail::mayBeLongOption(w, "--include")) return {};
    }
    return includes;
}
}  // namespace

namespace detail {
FolderWideRead folderWideCredentialRead(const std::vector<std::string>& words, const std::string& cwd,
                                        const std::function<bool(const std::string&)>& outsideShare) {
    // gaiapy's _CONTENT_READERS; test_shell_tier_fixture.py pins both lists.
    static const std::set<std::string> contentReaders = {
        "cat", "type", "more", "less", "head", "tail", "nl", "tac", "strings", "xxd", "od", "base64", "base32",
        "grep", "egrep", "fgrep", "rg", "findstr", "get-content", "gc", "select-string", "sls", "zcat", "bat",
        "batcat", "hexdump"};
    static const std::set<std::string> greps = {"grep", "egrep", "fgrep"};
    // gaiapy's _TREE_SEARCHERS and rg: they walk the folder they are given, or their own, with no option.
    static const std::set<std::string> treeSearchers = {"rg", "rgrep", "ugrep", "ug", "ag", "ack", "ack-grep",
                                                        "sift", "pt"};
    FolderWideRead out;
    if (words.empty()) return out;
    const std::string& program = words[0];
    std::vector<std::string> asGrep = words;
    asGrep[0] = "grep";
    const bool grep = greps.count(program) != 0;
    const auto has = [&](std::initializer_list<const char*> options) {
        return std::any_of(words.begin() + 1, words.end(), [&](const std::string& w) {
            return std::any_of(options.begin(), options.end(),
                               [&](const char* o) { return lowerAscii(w) == o; });
        });
    };
    const bool findRuns = program == "find" && has({"-exec", "-execdir", "-ok", "-okdir"});
    const bool searchesDown = (grep && readsItsFolder(asGrep)) || treeSearchers.count(program) != 0 || findRuns ||
                              (program == "findstr" && has({"/s"}));
    if (!contentReaders.count(program) && !searchesDown) return out;
    const std::vector<std::string> includes = grep && searchesDown ? grepIncludes(words) : std::vector<std::string>{};
    const bool follows = followsLinks(grep ? asGrep : words);
    const size_t pattern = grep ? grepSearchTextIndex(asGrep) : 0;
    // rg and the like take their pattern first: a $ in it is regex, not the shell's.
    size_t searchText = pattern;
    if (treeSearchers.count(program) && !has({"-e", "--regexp", "-f", "--file"})) {
        for (size_t i = 1; i < words.size() && searchText == 0; ++i) {
            if (!words[i].empty() && words[i][0] != '-') searchText = i;
        }
    }
    const fs::path base = fs::u8path(fromShellPath(cwd));
    size_t scanned = 0;
    const auto searched = [&](const fs::path& folder) {
        std::string found;
        if (!treeHoldsCredentialFile(folder, includes, follows, scanned, &found, kMaxCredentialTreeCheck)) return false;
        out.search = true;
        out.file = found;
        if (found.empty()) out.folder = folder.u8string();
        return true;
    };
    bool namedPlace = false;
    for (size_t i = 1; i < words.size(); ++i) {
        const std::string& w = words[i];
        if (w.empty() || w[0] == '-') {
            // find's start folders come before its first test.
            if (findRuns && !w.empty() && w != "-L" && w != "-H" && w != "-P") break;
            continue;
        }
        const bool wildcard = w.find_first_of("*?[") != std::string::npos;
        if (i == pattern && !wildcard) continue;
        // Where it points is only known once the shell expands it, so it can't be checked.
        // The value of an option that takes a pattern or a filter is not a place either.
        static const std::set<std::string> valueOptions = {"-e", "--regexp", "-f", "--file", "-g", "--glob",
                                                           "--include", "--exclude", "-t", "--type", "-m",
                                                           "--max-count"};
        const bool optionValue = valueOptions.count(words[i - 1]) != 0;
        if ((searchesDown || (wildcard && globOutsideExpansion(w))) && i != searchText && !optionValue &&
            hasUnresolvedExpansion(w)) {
            out.folder = w;
            out.search = searchesDown;
            out.unresolved = true;
            return out;
        }
        const fs::path p = fs::u8path(expandHome(fromShellPath(w)));
        const fs::path at = p.has_root_directory() || p.has_root_name() ? p : base / p;
        const bool share = outsideShare && outsideShare(at.u8string());
        std::error_code ec;
        if (!wildcard) {
            if (share) continue;
            if (fs::is_directory(at, ec)) {
                namedPlace = true;
                if (searchesDown && searched(at)) return out;
            } else if (fs::exists(at, ec)) {
                namedPlace = true;
            }
            continue;
        }
        namedPlace = true;
        const std::string name = at.filename().u8string();
        const fs::path parent = at.parent_path();
        if (name.find_first_of("*?[") == std::string::npos) {
            // dir*/.env: the name is spelled out, whichever folders the wildcard picks.
            if (isCredentialFileName(name)) {
                out.file = w;
                return out;
            }
            continue;
        }
        if (share || !fs::is_directory(parent, ec)) continue;
        for (fs::directory_iterator it(parent, fs::directory_options::skip_permission_denied, ec), end;
             !ec && it != end; it.increment(ec)) {
            if (++scanned > kMaxCredentialTreeCheck) {
                out.folder = parent.u8string();
                return out;
            }
            if (!wildcardMayMatch(name, it->path())) continue;
            std::error_code entryError;
            if (it->is_directory(entryError)) {
                if (searchesDown && searched(it->path())) return out;
            } else if (namesCredentialFile(*it)) {
                out.file = it->path().u8string();
                return out;
            }
        }
    }
    // A search given no place reads the folder the shell is in.
    if (searchesDown && !namedPlace) searched(base);
    return out;
}
}  // namespace detail

std::string shellFolderWideCredentialRefusal(const std::string& command, const std::string& cwd,
                                             const std::function<bool(const std::string&)>& outsideShare) {
    std::error_code ec;
    const fs::path base = cwd.empty() ? fs::current_path(ec) : fs::u8path(cwd);
    for (const auto& seg : detail::shellWords(command).segments) {
        // Variable settings, wrappers and their options run nothing of their own.
        const size_t at = detail::programIndex(seg);
        if (at >= seg.size()) continue;
        std::vector<std::string> words(seg.begin() + static_cast<std::ptrdiff_t>(at), seg.end());
        words[0] = detail::programName(seg[at]);
        const detail::FolderWideRead found = detail::folderWideCredentialRead(words, base.u8string(), outsideShare);
        const std::string unchecked =
            found.unresolved
                ? "which folder '" + found.folder + "' names is only known once the shell expands it, so it "
                  "can't be checked for credential files (.env, *.pem, ...). Write the folder out instead."
                : "'" + found.folder + "' is too large or can't be read to its end, so it can't be checked "
                  "for credential files (.env, *.pem, ...). Name the files, or search a smaller folder.";
        if (found.search) {
            return "Not run: `" + seg[at] + "` searches every file under a folder, and " +
                   (found.file.empty() ? unchecked : "that takes in the credential file '" + found.file + "'.") +
                   " Credential files never take part in a search, even after approval.";
        }
        if (found) {
            std::string why;
            if (!found.file.empty()) {
                why = "would put the credential file '" + found.file + "' in the output.";
            } else if (found.unresolved) {
                why = "in '" + found.folder + "' can't be checked for credential files (.env, *.pem, ...): where "
                      "it points is only known once the shell expands it. Write the folder out instead.";
            } else {
                why = "in '" + found.folder + "' can't be checked for credential files (.env, *.pem, ...).";
            }
            return "Not run: `" + seg[at] + "` reading a wildcard " + why +
                   " Shell commands may not read it, even after approval.";
        }
    }
    return "";
}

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
    if (isLink(st)) return true;
    if (!fs::is_directory(st)) return false;
    size_t seen = 0;
    for (fs::recursive_directory_iterator it(p, fs::directory_options::skip_permission_denied, ec), end;
         !ec && it != end; it.increment(ec)) {
        if (++seen > 20000) return true;
        if (it->is_symlink(ec)) return true;
    }
    return false;
}

bool Workspace::readsStayInside(const std::vector<std::vector<std::string>>& segments,
                                const std::string& cwd, bool posixShell) const {
#ifndef _WIN32
    (void)posixShell;
#endif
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
    if (roots.empty()) return false;
    const std::string start = normalized(fs::u8path(cwd.empty() ? roots.front() : fromShellPath(cwd)));
    if (start.empty()) return false;
    std::vector<Folder> folders = {{start, inside(start)}};
    size_t scanned = 0;
    for (const auto& words : segments) {
        if (words.empty()) return false;
        const bool cd = words[0] == "cd";
        const std::string program = detail::lowerAscii(words[0]);
        const bool prints = printsFileContents(program);
        const bool follows = followsLinks(words);
        // grep -r reads every file under the folders it is given, or under its own.
        const bool searchesDown = program == "grep" && readsItsFolder(words);
        const std::vector<std::string> includes = searchesDown ? grepIncludes(words) : std::vector<std::string>{};
        const size_t pattern = program == "grep" ? grepSearchTextIndex(words) : 0;
        bool namedPlace = false;
        if (cd && (words.size() != 2 || words[1] == "-")) return false;  // home, or the previous folder
        // With CDPATH set, `cd name` can land in a folder that is not under this one.
        if (cd && !getEnvVar("CDPATH").empty()) return false;
        if (follows) {
            bool named = false;
            for (size_t i = 1; i < words.size(); ++i) {
                if (words[i].empty() || words[i][0] == '-') continue;
                for (const auto& folder : folders) {
                    const fs::path p = fs::u8path(homeInShell(words[i]));
                    const fs::path dir = p.is_absolute() ? p : fs::u8path(folder.path) / p;
                    if (outsideNetworkPath(dir.u8string(), roots)) return false;
                    std::error_code ec;
                    if (!fs::is_directory(dir, ec)) continue;
                    named = true;
                    if (!treeStaysInside(dir, inside)) return false;
                }
            }
            for (const auto& folder : folders) {
                if (!named && !(folder.inside && treeStaysInside(fs::u8path(folder.path), inside))) return false;
            }
        }
        for (size_t i = 1; i < words.size(); ++i) {
            std::string w = words[i];
            if (w.empty()) continue;
            if (w[0] == '-') {
                const size_t eq = w.find('=');
                if (eq != std::string::npos) w = w.substr(eq + 1);
                else if (w.find_first_of("/\\") != std::string::npos) return false;  // -f/etc/x
                else continue;
                if (w.empty()) continue;
            }
            if (w[0] == '~' && w != "~" && w.rfind("~/", 0) != 0) return false;  // ~other-user
            if (outsideNetworkPath(w, roots)) return false;
#ifdef _WIN32
            // Git Bash serves these from the clipboard, the registry and its own folders, where no folder check reaches.
            if (posixShell && isGitBashDevicePath(w)) return false;
            if (posixShell && w[0] == '/' && fromShellPath(w)[0] == '/' && !namesNoFile(words, i)) return false;
#endif
            const bool wildcard = w.find_first_of("*?[") != std::string::npos;
            // What grep searches for is no file, unless the shell fills a wildcard in with file names.
            const bool searchText = i == pattern && !wildcard;
            // A component such as .* can match the parent folder.
            for (size_t at = 0; at < w.size(); ++at) {
                if (w[at] != '.' || (at > 0 && w[at - 1] != '/' && w[at - 1] != '\\')) continue;
                const size_t end = w.find_first_of("/\\", at);
                if (w.substr(at, end - at).find_first_of("*?[") != std::string::npos) return false;
            }
            const fs::path p = fs::u8path(homeInShell(w));
            const bool relative = !p.has_root_directory() && !p.has_root_name();
            if (wildcard) {
                for (const auto& folder : folders) {
                    if (relative && !folder.inside) return false;  // it could match any file there
                    if (!wildcardStaysInside(fs::u8path(folder.path), w, inside)) return false;
                }
            }
            // file_read refuses a credential file, so a command that would print one asks first.
            for (size_t f = 0; prints && !searchText && f < folders.size(); ++f) {
                const fs::path at = relative ? fs::u8path(folders[f].path) / p : p;
                if (readsCredentialFile(at, wildcard, searchesDown, includes, follows, scanned)) return false;
                std::error_code ec;
                namedPlace = namedPlace || (i != pattern && words[i][0] != '-' && (wildcard || fs::exists(at, ec)));
            }
            const size_t known = folders.size();
            for (size_t f = 0; f < known; ++f) {
                const fs::path at = p.is_absolute() ? p : fs::u8path(folders[f].path) / p;
                const std::string abs = normalized(at);
                if (inside(abs)) {
                    if (cd) folders.push_back({abs, true});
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
        // A recursive search given no place reads the folder the shell is in.
        if (searchesDown && (!namedPlace || pattern == kPatternUnknown)) {
            for (const auto& folder : folders) {
                if (treeHoldsCredentialFile(fs::u8path(folder.path), includes, follows, scanned)) return false;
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
    if (tool.draftTarget) {
        // A draft is never named after a file the call would be refused.
        tool.draftTarget = [target = std::move(tool.draftTarget), ws, pathArgs](const json& written) {
            for (const auto& name : pathArgs) {
                if (!written.contains(name) || !written[name].is_string()) continue;
                if (!ws->checkPath(written[name].get<std::string>()).empty()) return std::string();
            }
            return target(written);
        };
    }
    return tool;
}

ToolInfo Workspace::confineRead(ToolInfo tool, std::shared_ptr<const Workspace> ws,
                                std::vector<std::string> pathArgs) {
    ToolCallback inner = std::move(tool.callback);
    tool.callback = [inner, ws, pathArgs](const json& args) -> json {
        const std::shared_ptr<const Workspace> view = ws->forReading();
        for (const auto& name : pathArgs) {
            if (!args.contains(name) || !args[name].is_string()) continue;
            const std::string why = view->checkPath(args[name].get<std::string>());
            if (!why.empty()) return json{{"status", "error"}, {"error", why}};
        }
        return inner(args);
    };
    return tool;
}

ToolInfo Workspace::confineShell(ToolInfo tool, std::shared_ptr<const Workspace> ws,
                                 std::string commandArg, bool posixShell,
                                 std::function<bool(const json&)> provenInside,
                                 std::function<std::string()> shellCwd,
                                 std::function<std::shared_ptr<const Workspace>(const std::string&)> scopeFor) {
    ToolCallback inner = std::move(tool.callback);
    tool.callback = [inner, ws, commandArg, posixShell, provenInside, shellCwd, scopeFor](const json& args) -> json {
        if (args.contains(commandArg) && args[commandArg].is_string() && !(provenInside && provenInside(args))) {
            const std::string command = args[commandArg].get<std::string>();
            const std::shared_ptr<const Workspace> scope = scopeFor ? scopeFor(command) : ws;
            const std::string why = scope->judgeCommand(command, posixShell, shellCwd ? shellCwd() : "").refusal;
            if (!why.empty()) return json{{"status", "error"}, {"error", why}};
        }
        return inner(args);
    };
    return tool;
}

}  // namespace gaia
