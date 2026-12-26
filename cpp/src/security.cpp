// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/security.h"
#include "gaia/json_utils.h"

#include <algorithm>
#include <cctype>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <mutex>
#include <set>
#include <sstream>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

#include "gaia/clean_console.h"
#include "gaia/process.h"
#include "gaia/secrets.h"
#include "long_option.h"
#include "text_util.h"
#include "path_utils.h"
#include "shell_words.h"

#ifdef _WIN32
#   include <windows.h>
#   include <direct.h>
#   include "win_utf8.h"
#else
#   include <cerrno>
#   include <climits>
#   include <cstdlib>
#   include <fcntl.h>
#   include <sys/stat.h>
#   include <unistd.h>
#endif

#include <nlohmann/json.hpp>

namespace gaia {

using json = nlohmann::json;

// ---------------------------------------------------------------------------
// Internal helpers
// ---------------------------------------------------------------------------

namespace {

/// Create all missing directories along the given path.
void mkdirp(const std::string& path) {
#ifdef _WIN32
    // Folders and user names are UTF-8 here, so create them through the wide API.
    const std::wstring wide = detail::widen(path);
    for (size_t i = 0; i < wide.size(); ++i) {
        if ((wide[i] == L'\\' || wide[i] == L'/') && i > 0) {
            ::CreateDirectoryW(wide.substr(0, i).c_str(), nullptr);
        }
    }
    ::CreateDirectoryW(wide.c_str(), nullptr);
#else
    for (size_t i = 1; i < path.size(); ++i) {
        if (path[i] == '/') {
            std::string sub = path.substr(0, i);
            ::mkdir(sub.c_str(), 0755);
        }
    }
    ::mkdir(path.c_str(), 0755);
#endif
}

std::string canonicalize(const std::string& path) {
#ifdef _WIN32
    const std::wstring wide = detail::widen(path);
    wchar_t buf[MAX_PATH];
    if (::GetFullPathNameW(wide.c_str(), MAX_PATH, buf, nullptr) == 0) {
        return "";
    }
    // Require existence to match realpath() semantics on POSIX.
    if (::GetFileAttributesW(buf) == INVALID_FILE_ATTRIBUTES) {
        return "";
    }
    return detail::narrow(buf);
#else
    char buf[PATH_MAX];
    if (::realpath(path.c_str(), buf) == nullptr) {
        return "";
    }
    return std::string(buf);
#endif
}

} // anonymous namespace

// ---------------------------------------------------------------------------
// validatePath
// ---------------------------------------------------------------------------

bool validatePath(const std::string& basePath, const std::string& requestedPath) {
    if (basePath.empty() || requestedPath.empty()) {
        return false;
    }

    std::string base = canonicalize(basePath);
    std::string req  = canonicalize(requestedPath);

    if (base.empty() || req.empty()) {
        return false;
    }

#ifdef _WIN32
    // GetFullPathNameA returns backslashes; normalize to forward slash so the
    // prefix comparison below works regardless of which separator appears.
    std::replace(base.begin(), base.end(), '\\', '/');
    std::replace(req.begin(),  req.end(),  '\\', '/');
#endif

    // Ensure base ends with separator for prefix comparison
    if (base.back() != '/') {
        base += '/';
    }

    return req.substr(0, base.size()) == base || req == base.substr(0, base.size() - 1);
}

// ---------------------------------------------------------------------------
// isSafeShellArg
// ---------------------------------------------------------------------------

bool isSafeShellArg(const std::string& arg) {
    if (arg.empty()) {
        return false;
    }
    // Reject characters with special meaning in POSIX or Windows shells.
    // Backslash is intentionally excluded: it is a path separator on Windows
    // and must be accepted for paths like "C:\Users\foo". Callers that target
    // POSIX shells exclusively should add their own backslash check.
    static const std::string kUnsafe = " \t\n\r;|&<>$`\"'!{}()[]~*?#^%=";
    return arg.find_first_of(kUnsafe) == std::string::npos;
}

// ---------------------------------------------------------------------------
// makeStdinConfirmCallback
// ---------------------------------------------------------------------------

ToolConfirmResult promptStdinConfirm(const std::string& toolName, bool allowAlways) {
    std::cerr << "\n"
              << "  \"" << toolName << "\" requires confirmation. Allow this tool to run?\n"
              << color::CYAN
              << "  ============================================\n"
              << color::RESET
              << color::YELLOW << "  [1] " << color::RESET << color::WHITE << "Allow once\n" << color::RESET;
    if (allowAlways) {
        std::cerr << color::YELLOW << "  [2] " << color::RESET << color::WHITE << "Always allow\n" << color::RESET
                  << color::YELLOW << "  [3] " << color::RESET << color::WHITE << "Deny\n" << color::RESET;
    } else {
        std::cerr << color::YELLOW << "  [2] " << color::RESET << color::WHITE << "Deny\n" << color::RESET;
    }
    std::cerr << color::CYAN
              << "  ============================================\n"
              << color::RESET
              << "  Choice: " << std::flush;

    std::string input;
    if (!std::getline(std::cin, input)) return ToolConfirmResult::UNATTENDED;
    if (input == "1" || input == "o" || input == "O") return ToolConfirmResult::ALLOW_ONCE;
    if (allowAlways && (input == "2" || input == "a" || input == "A")) return ToolConfirmResult::ALWAYS_ALLOW;
    return ToolConfirmResult::DENY;
}

ToolConfirmCallback makeStdinConfirmCallback() {
    return [](const std::string& toolName, const json& /*args*/) -> ToolConfirmResult {
        return promptStdinConfirm(toolName, true);
    };
}

// ---------------------------------------------------------------------------
// AllowedToolsStore
// ---------------------------------------------------------------------------

std::string gaiaHome() { return paths::gaiaHome(); }

// ---------------------------------------------------------------------------
// Owner-only data (Linux and macOS; Windows profiles are private already)
// ---------------------------------------------------------------------------

namespace {
#ifndef _WIN32
[[noreturn]] void failPrivate(const std::string& path, int err) {
    throw std::runtime_error("Could not make " + path + " private to your account: " + std::strerror(err) +
                             ". Run `chmod -R go-rwx " + path + "` and try again.");
}

// Clears the group and other bits; a link is left alone, never followed.
void dropGroupAndOther(const std::string& path) {
    struct stat st {};
    if (::lstat(path.c_str(), &st) != 0) {
        if (errno == ENOENT) return;
        failPrivate(path, errno);
    }
    if (S_ISLNK(st.st_mode) || (st.st_mode & 077) == 0) return;
    if (::chmod(path.c_str(), st.st_mode & 07700) != 0) failPrivate(path, errno);
}

void tightenTree(const std::string& root) {
    namespace fs = std::filesystem;
    struct stat st {};
    if (::lstat(root.c_str(), &st) != 0 || S_ISLNK(st.st_mode)) return;
    dropGroupAndOther(root);
    if (!S_ISDIR(st.st_mode)) return;
    std::error_code ec;
    for (auto it = fs::recursive_directory_iterator(fs::u8path(root), ec);
         !ec && it != fs::recursive_directory_iterator(); it.increment(ec)) {
        dropGroupAndOther(it->path().u8string());
    }
}
#endif
}  // namespace

void makePrivateDir(const std::string& dir) {
    namespace fs = std::filesystem;
    std::error_code ec;
    fs::create_directories(fs::u8path(dir), ec);
    if (ec && !fs::is_directory(fs::u8path(dir))) {
        throw std::runtime_error("Could not create " + dir + ": " + ec.message());
    }
#ifndef _WIN32
    dropGroupAndOther(dir);
#endif
}

void makePrivateFile(const std::string& path) {
#ifndef _WIN32
    const int fd = ::open(path.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd >= 0) {
        ::close(fd);
        return;
    }
    if (errno != EEXIST) failPrivate(path, errno);
    dropGroupAndOther(path);
#else
    (void)path;
#endif
}

std::vector<std::string> hardenGaiaHome() {
    std::vector<std::string> homes;
#ifndef _WIN32
    for (const std::string& home : {paths::gaiaHome(), paths::defaultGaiaHome()}) {
        if (home.empty() || std::find(homes.begin(), homes.end(), home) != homes.end()) continue;
        struct stat st {};
        if (::lstat(home.c_str(), &st) != 0 || !S_ISDIR(st.st_mode) || st.st_uid != ::getuid()) continue;
        homes.push_back(home);
        dropGroupAndOther(home);
        for (const char* name : {"chat", "documents", "sessions", "logs", "memory.db", "memory.db-wal",
                                 "memory.db-shm", "gaia.log"}) {
            tightenTree((std::filesystem::u8path(home) / name).u8string());
        }
    }
#endif
    return homes;
}

std::optional<std::vector<std::string>> envAllowedPaths() {
    namespace fs = std::filesystem;
    std::string value;
    if (!readEnvVar("GAIA_ALLOWED_PATHS", value)) return std::nullopt;
#ifdef _WIN32
    const char sepChar = ';';
    const char* sepName = ";";
#else
    const char sepChar = ':';
    const char* sepName = ":";
#endif
    std::vector<std::string> roots, problems;
    size_t start = 0;
    for (int position = 1;; ++position) {
        const size_t end = value.find(sepChar, start);
        auto entry = value.substr(start, end == value.npos ? value.npos : end - start);
        while (!entry.empty() && (entry.back() == ' ' || entry.back() == '\t')) entry.pop_back();
        while (!entry.empty() && (entry.front() == ' ' || entry.front() == '\t')) entry.erase(0, 1);
        const fs::path p = fs::u8path(entry);
        std::error_code ec;
        if (entry.empty()) {
            problems.push_back("entry " + std::to_string(position) + " is empty");
        } else if (!p.is_absolute()) {
            problems.push_back("'" + p.u8string() + "' is not an absolute path");
        } else if (!fs::exists(p, ec) || ec) {
            problems.push_back("'" + p.u8string() + "' does not exist");
        } else {
            const fs::path real = fs::weakly_canonical(p, ec);
            if (ec) problems.push_back("'" + p.u8string() + "' cannot be resolved: " + ec.message());
            else roots.push_back(real.u8string());
        }
        if (end == value.npos) break;
        start = end + 1;
    }
    if (!problems.empty()) {
        std::string why;
        for (const auto& p : problems) why += (why.empty() ? "" : "; ") + p;
        throw std::invalid_argument("GAIA_ALLOWED_PATHS cannot be used: " + why +
                                    ". Set it to existing absolute folders separated by '" + sepName +
                                    "', or unset it to use the agent's default scope. See "
                                    "https://amd-gaia.ai/docs/reference/cli#narrowing-file-access");
    }
    return roots;
}

std::string AllowedToolsStore::defaultConfigDir() {
#ifdef _WIN32
    const char* name = "USERPROFILE";
    const char* sep = "\\";
#else
    const char* name = "HOME";
    const char* sep = "/";
#endif
    const std::string home = gaiaHome();
    if (home.empty()) {
        // A shared folder such as /tmp would let another account pre-approve tools.
        throw std::runtime_error(std::string("Neither GAIA_HOME nor ") + name +
                                 " is set, so there is no private folder for saved tool approvals. Set " + name +
                                 " to your home folder, or pass a folder to AllowedToolsStore.");
    }
    return home + sep + "security";
}

AllowedToolsStore::AllowedToolsStore()
    : AllowedToolsStore(defaultConfigDir()) {}

AllowedToolsStore::AllowedToolsStore(const std::string& dir) {
    if (dir.empty()) return;  // memory only: nothing loaded or saved
    mkdirp(dir);
#ifdef _WIN32
    filePath_ = dir + "\\allowed_tools.json";
#else
    filePath_ = dir + "/allowed_tools.json";
#endif
    load();
}

bool AllowedToolsStore::isAlwaysAllowed(const std::string& toolName) const {
    std::lock_guard<std::mutex> lock(mu_);
    return allowed_.count(toolName) > 0;
}

void AllowedToolsStore::addAlwaysAllowed(const std::string& toolName) {
    std::lock_guard<std::mutex> lock(mu_);
    allowed_.insert(toolName);
    save();
}

void AllowedToolsStore::removeAlwaysAllowed(const std::string& toolName) {
    std::lock_guard<std::mutex> lock(mu_);
    allowed_.erase(toolName);
    save();
}

void AllowedToolsStore::clearAll() {
    std::lock_guard<std::mutex> lock(mu_);
    allowed_.clear();
    save();
}

std::vector<std::string> AllowedToolsStore::allAllowed() const {
    std::lock_guard<std::mutex> lock(mu_);
    return std::vector<std::string>(allowed_.begin(), allowed_.end());
}

void AllowedToolsStore::load() {
    if (filePath_.empty()) return;
    std::ifstream f(std::filesystem::u8path(filePath_));
    if (!f.is_open()) {
        return; // File doesn't exist yet — start empty
    }
    try {
        json j = parseBoundedJson(f);
        if (j.contains("allowed_tools") && j["allowed_tools"].is_array()) {
            for (const auto& item : j["allowed_tools"]) {
                if (item.is_string()) {
                    allowed_.insert(item.get<std::string>());
                }
            }
        }
    } catch (const std::exception& e) {
        // An unreadable file means no "always" answers; say so rather than hide it.
        std::cerr << "[gaia] warning: ignoring unreadable " << filePath_ << ": " << e.what() << "\n";
        allowed_.clear();
    }
}

void AllowedToolsStore::save() const {
    if (filePath_.empty()) return;
    json j;
    j["version"] = 1;
    j["allowed_tools"] = json::array();
    for (const auto& name : allowed_) {
        j["allowed_tools"].push_back(name);
    }
    // Write beside the file and rename, so a crash never leaves half a list.
    const std::string tmp = filePath_ + ".tmp";
    try {
        makePrivateFile(tmp);
    } catch (const std::exception& e) {
        std::cerr << "[gaia] warning: could not write allowed_tools store: " << e.what() << "\n";
        return;
    }
    {
        std::ofstream f(std::filesystem::u8path(tmp), std::ios::trunc);
        f << j.dump(2) << "\n";
        if (!f.flush()) {
            std::cerr << "[gaia] warning: could not write allowed_tools store: " << tmp << "\n";
            return;
        }
    }
    std::error_code ec;
    std::filesystem::rename(std::filesystem::u8path(tmp), std::filesystem::u8path(filePath_), ec);
    if (ec) {
        std::cerr << "[gaia] warning: could not replace " << filePath_ << ": " << ec.message() << "\n";
        std::filesystem::remove(std::filesystem::u8path(tmp), ec);
    }
}

using detail::lowerAscii;
using detail::programName;

bool splitShellCommand(const std::string& line, bool posixShell, std::vector<std::vector<std::string>>& segments) {
    segments.assign(1, {});
    std::string word;
    bool inWord = false;
    char quote = 0;
    // cmd.exe's cd and chdir, after an optional /d, take the rest of their command as one path, spaces and all.
    const auto cdRest = [&] {
        const auto& seg = segments.back();
        if (posixShell || seg.empty() || seg.size() > 2) return false;
        const std::string program = lowerAscii(seg[0]);
        if (program != "cd" && program != "chdir") return false;
        return seg.size() == 1 ? lowerAscii(word) != "/d" : lowerAscii(seg[1]) == "/d";
    };
    // cmd.exe also splits words at , ; = and the other blanks below.
    static const std::string kCmdBlanks = " \t\v\f,;=";
    auto endWord = [&] {
        if (inWord && cdRest()) {
            word.erase(word.find_last_not_of(" \t") + 1);
            // Where cmd's cd stops at a , ; or = is not settled, so such a folder is never proven.
            if (word.find_first_of(",;=") != std::string::npos) return false;
        }
        if (inWord) segments.back().push_back(word);
        word.clear();
        inWord = false;
        return true;
    };
    for (size_t i = 0; i < line.size(); ++i) {
        const char c = line[i];
        if (c == '`' || c == '$' || c == '%' || c == '^' || c == '!' || c == '\n' || c == '\r') return false;
        // cmd.exe reads some control and non-ASCII characters as blanks; only plain ASCII words are proven.
        const unsigned char u = static_cast<unsigned char>(c);
        if (!posixShell && (u >= 0x7f || (u < 0x20 && c != '\t'))) return false;
        // bash removes a backslash outside quotes, and inside "..." before these; cmd.exe keeps it.
        if (posixShell && c == '\\' && quote != '\'') {
            static const std::string kEscapedInDouble = "$`\"\\\n";
            if (!quote || i + 1 == line.size() || kEscapedInDouble.find(line[i + 1]) != std::string::npos) return false;
        }
        if (quote) {
            if (c == quote) quote = 0;
            else word += c;
            continue;
        }
        // cmd.exe has one quote character; ' is an ordinary letter there.
        if (c == '"' || (posixShell && c == '\'')) {
            // A quoted program name is resolved differently by each shell.
            if (segments.back().empty()) return false;
            quote = c;
            inWord = true;
            continue;
        }
        if (c == ' ' || c == '\t' || (!posixShell && kCmdBlanks.find(c) != std::string::npos)) {
            if (inWord && cdRest()) {
                word += c;
                continue;
            }
            if (!endWord()) return false;
            continue;
        }
        const bool dbl = i + 1 < line.size() && line[i + 1] == c;
        if (c == ';' || c == '|' || (c == '&' && dbl)) {
            if (!endWord()) return false;
            if (segments.back().empty()) return false;  // `ls ||`, `; ls`
            segments.emplace_back();
            if (dbl) ++i;
            continue;
        }
        if (c == '&' || c == '>' || c == '<' || c == '(' || c == ')' || c == '{' || c == '}') return false;
        word += c;
        inWord = true;
    }
    if (quote) return false;
    if (!endWord()) return false;
    return !segments.back().empty();
}

// Throwing away output or merging stderr writes nothing. Each shell has its
// own null device; the other shell's name would be a real file, except that a
// ShellSession sends nul to /dev/null before Git Bash runs the command.
std::string dropQuietRedirects(const std::string& command, bool posixShell) {
#ifdef _WIN32
    std::string cmd = " " + (posixShell ? rewriteCmdNullRedirects(command) : command) + " ";
#else
    std::string cmd = " " + command + " ";
#endif
    if (!posixShell) {
        for (const char* q : {" 2>nul ", " >nul ", " 2>&1 "}) {
            for (size_t at; (at = cmd.find(q)) != std::string::npos;) cmd.replace(at, std::strlen(q), " ");
        }
        return cmd;
    }
    std::string out;
    char quote = 0;
    for (size_t i = 0; i < cmd.size(); ++i) {
        const char c = cmd[i];
        if (!quote && i > 0 && (cmd[i - 1] == ' ' || cmd[i - 1] == '\t')) {
            size_t len = 0;
            for (const std::string q : {"2>/dev/null", ">/dev/null", "2>&1"}) {
                if (cmd.compare(i, q.size(), q) == 0) len = q.size();
            }
            // A blank or a separator ends the word; after anything else it names another file.
            if (len && std::string(" \t;|&").find(cmd[i + len]) != std::string::npos) {
                i += len - 1;
                continue;
            }
        }
        if (quote) {
            if (c == quote) quote = 0;
        } else if (c == '"' || c == '\'') {
            quote = c;
        }
        out += c;
    }
    return out;
}

std::string echoedExitStatusAsNumber(const std::string& command) {
    std::string out, program;
    char quote = 0;
    bool inProgram = true;  // still reading the first word of this command
    for (size_t i = 0; i < command.size(); ++i) {
        const char c = command[i];
        if (c == '$' && quote != '\'' && !inProgram && program == "echo" && i + 1 < command.size() &&
            command[i + 1] == '?' && command[i - 1] != '\\' && command[i - 1] != '$') {
            out += '0';
            ++i;
            continue;
        }
        out += c;
        if (quote) {
            if (c == quote) quote = 0;
        } else if (c == ';' || c == '|' || c == '&') {
            program.clear();
            inProgram = true;
            continue;
        } else if (c == '"' || c == '\'') {
            quote = c;
        }
        if (!inProgram) continue;
        if (!quote && (c == ' ' || c == '\t')) inProgram = program.empty();
        else program += c;
    }
    return out;
}

namespace {
bool onlyFrom(const std::string& text, size_t from, const char* allowed) {
    return text.find_first_not_of(allowed, from) == std::string::npos;
}

// sort, uniq and sed can write a file or run a program, so each runs only in a form known not to.
// `argv` holds the words as bash passes them on, wildcards still unfilled.
bool cannotWrite(const std::vector<std::string>& argv) {
    const std::string& program = argv[0];
    if (program == "uniq") {
        // Its second file is the one it writes, so it takes none here.
        static const std::set<std::string> longFlags = {"--count", "--repeated", "--unique", "--ignore-case"};
        return std::all_of(argv.begin() + 1, argv.end(), [](const std::string& w) {
            if (w.size() < 2 || w[0] != '-') return false;
            const bool counted = w.size() > 2 && std::strchr("fsw", w[1]) && onlyFrom(w, 2, "0123456789");
            return counted || onlyFrom(w, 1, "cduDiz") || longFlags.count(w) != 0;
        });
    }
    const auto isFile = [](const std::string& w) {
        // bash fills a wildcard in with names such as -oout, which the program takes for a flag.
        return !w.empty() && w[0] != '-' && w.find_first_of("*?[") == std::string::npos;
    };
    if (program == "sed") {
        if (argv.size() < 3 || argv[1] != "-n") return false;
        // N or N,M and p, nothing else.
        const std::string& script = argv[2];
        const size_t comma = script.find(',');
        const auto number = [](const std::string& n) { return !n.empty() && onlyFrom(n, 0, "0123456789"); };
        if (script.empty() || script.back() != 'p') return false;
        const std::string lines = script.substr(0, script.size() - 1);
        if (!(comma == std::string::npos ? number(lines)
                                         : number(lines.substr(0, comma)) && number(lines.substr(comma + 1)))) {
            return false;
        }
        return std::all_of(argv.begin() + 3, argv.end(), isFile);
    }
    // sort: ordering flags only. -o writes, -T picks where it writes, --compress-program runs a program.
    static const std::set<std::string> longFlags = {"--reverse", "--numeric-sort", "--unique", "--ignore-case",
                                                    "--human-numeric-sort", "--version-sort", "--stable"};
    return std::all_of(argv.begin() + 1, argv.end(), [&](const std::string& w) {
        if (w.empty() || w[0] != '-') {
#ifdef _WIN32
            // Windows' own sort takes /o for its output file.
            if (!w.empty() && w[0] == '/') return false;
#endif
            return isFile(w);
        }
        if (longFlags.count(w)) return true;
        const size_t value = w.find_first_not_of("bdfghiMnRruVzsc", 1);
        if (value == std::string::npos) return w.size() > 1;
        // What follows -t or -k in its word is the value; a value in the next word is judged like any other word.
        return w[value] == 't' || (w[value] == 'k' && onlyFrom(w, value + 1, "0123456789.,bdfghiMnRrV"));
    });
}

// True when a folder or file name in `word` starts with a dot, `.` itself aside. A name after a
// backslash counts where the program takes a backslash as a folder break (`backslashBreaks`),
// and on Windows, where an escaped dot in a pattern (grep "v1\.2") looks the same, once the
// folder or file it names exists under `cwd`, as written or with ~ expanded.
bool namesDotPath(const std::string& word, bool backslashBreaks, const std::filesystem::path& cwd) {
    namespace fs = std::filesystem;
    bool afterBackslash = false;
    for (size_t from = 0; from < word.size();) {
        const size_t stop = (std::min)(word.find_first_of("/\\", from), word.size());
        if (word[from] == '.' && stop - from > 1) {
            if (!afterBackslash) return true;
#ifdef _WIN32
            if (backslashBreaks) return true;
            const std::string prefix = paths::fromShellPath(word.substr(0, stop));
            for (const std::string& spelled : {prefix, paths::expandUser(prefix)}) {
                std::error_code ec;
                fs::path named = fs::u8path(spelled);
                if (named.is_relative()) named = cwd / named;
                if (fs::exists(named, ec)) return true;
            }
#else
            (void)cwd;
            if (backslashBreaks) return true;
#endif
        }
        afterBackslash = stop < word.size() && word[stop] == '\\';
        from = stop + 1;
    }
    return false;
}

// The file an option word names inside itself (`--file=X`, grep's `-fX` or `-ifX`), or "".
std::string attachedFile(const std::string& program, const std::string& word) {
    if (word.rfind("--file=", 0) == 0) return word.substr(7);
    if (program != "grep" || word.size() < 3 || word[0] != '-' || word[1] == '-') return "";
    for (size_t i = 1; i + 1 < word.size(); ++i) {
        if (word[i] == 'f') return word.substr(i + 1);
        // The rest of the word is this option's value, not more flags.
        if (std::string("eABCmdD").find(word[i]) != std::string::npos) return "";
    }
    return "";
}
}  // namespace

bool isReadOnlyShellCommand(const std::string& command, bool posixShell, const std::string& cwd) {
    if (command.find_first_not_of(" \t") == std::string::npos) return false;
    // An empty base leaves a relative name to the process's own folder.
    const std::filesystem::path base =
        cwd.empty() ? std::filesystem::path() : std::filesystem::u8path(paths::fromShellPath(cwd));
    // After a cd the shell no longer stands in `base`, so what a backslash name reaches is unknown.
    bool moved = false;
    std::string cmd = dropQuietRedirects(command, posixShell);
    if (posixShell) cmd = echoedExitStatusAsNumber(cmd);
    std::vector<std::vector<std::string>> segments;
    if (!splitShellCommand(cmd, posixShell, segments)) return false;
    // bash expands an unquoted * ? or [ into folder entries, so a file named
    // -delete becomes a find action after this check has run.
    bool unquotedGlob = false;
    if (posixShell) {
        char q = 0;
        for (const char c : cmd) {
            if (q) {
                if (c == q) q = 0;
            } else if (c == '"' || c == '\'') {
                q = c;
            } else if (c == '*' || c == '?' || c == '[') {
                unquotedGlob = true;
                break;
            }
        }
    }
    // Only programs with no flag that writes, deletes or runs code, or the forms of
    // one cannotWrite() allows. Under cmd.exe only built-ins: cmd runs a find.bat in
    // the current folder before the real find.
    static const std::set<std::string> posixReaders = {
        "ls", "dir", "cat", "head", "tail", "wc", "find", "grep", "pwd", "echo", "cd",
        "which", "whoami", "hostname", "uname", "stat", "du", "df", "basename", "dirname", "realpath",
        "sort", "uniq", "sed"};
    static const std::set<std::string> cmdReaders = {"dir", "type", "cd", "echo"};
    const auto& readers = posixShell ? posixReaders : cmdReaders;
    for (const auto& argv : segments) {
        // cmd.exe ignores case; bash runs a different program for LS.
        const std::string program = posixShell ? argv[0] : lowerAscii(argv[0]);
        if (!readers.count(program)) return false;
        if ((program == "sort" || program == "uniq" || program == "sed") && !cannotWrite(argv)) return false;
#ifdef _WIN32
        const bool backslashBreaks = !posixShell || moved;
#else
        const bool backslashBreaks = !posixShell;
#endif
        if (program == "cd" || program == "chdir" || program == "pushd") moved = true;
        for (size_t i = 1; i < argv.size(); ++i) {
            const std::string& a = argv[i];
            if (a.empty()) continue;
            // \\host\share and //host/share read from the network.
            if (a.rfind("//", 0) == 0 || a.rfind("\\\\", 0) == 0) return false;
            // A `..` step can climb out of the chat's folders, which the folder check doesn't follow.
            for (size_t dots = a.find(".."); dots != std::string::npos; dots = a.find("..", dots + 1)) {
                const size_t next = dots + 2;
                if (next == a.size() || a[next] == '/' || a[next] == '\\') return false;
                // cmd.exe also ends an argument at a comma, a semicolon, an equals sign or any blank.
                if (!posixShell && std::string(" \t\v\f,;=").find(a[next]) != std::string::npos) return false;
            }
            // cmd.exe finds \x (and /x/y) on the current drive's root and D:x in drive D's own current folder.
            if (!posixShell && program != "echo") {
                for (size_t from = 0; from <= a.size();) {
                    const size_t stop = (std::min)(a.find_first_of(",;=", from), a.size());
                    const std::string piece = a.substr(from, stop - from);
                    from = stop + 1;
                    // type a,b prints both, and only the last name is looked at below.
                    if (stop < a.size()) return false;
                    if (piece.empty()) continue;
                    if (piece[0] == '\\') return false;
                    if (piece[0] == '/' && piece.find_first_of("/\\", 1) != std::string::npos) return false;
                    const bool drive = piece.size() >= 2 && std::isalpha(static_cast<unsigned char>(piece[0])) &&
                                       piece[1] == ':';
                    if (drive && (piece.size() == 2 || (piece[2] != '\\' && piece[2] != '/'))) return false;
                }
            }
            // file_read refuses a key or .env file; reading one through the shell at least asks.
            if (a[0] != '-' && isCredentialFileName(a.substr(a.find_last_of("/\\") + 1))) return false;
            // No list keeps up with dot-files (.env.staging, .git-credentials), so naming one asks.
            if (a[0] != '-' && namesDotPath(a, backslashBreaks, base)) return false;
            const std::string attached = attachedFile(program, a);
            if (!attached.empty() && namesDotPath(attached, backslashBreaks, base)) return false;
            // hostname with a name sets it.
            if (program == "hostname" && a[0] != '-') return false;
            if (program != "find") continue;
            if (unquotedGlob) return false;
            for (const char* bad : {"-exec", "-ok", "-delete", "-fprint", "-fls"}) {
                if (a.rfind(bad, 0) == 0) return false;
            }
        }
    }
    return true;
}

namespace detail {
ShellWords shellWords(const std::string& command) {
    ShellWords out;
    std::string word;
    bool inWord = false;
    enum class Next { Word, Input, Output, HereDoc } next = Next::Word;
    char quote = 0;
    bool inBackquote = false;
    const auto endWord = [&] {
        if (inWord) {
            if (next == Next::Input) out.inputs.push_back(word);
            else if (next == Next::Word) out.segments.back().push_back(word);
            next = Next::Word;
        }
        word.clear();
        inWord = false;
    };
    const auto newSegment = [&] {
        endWord();
        next = Next::Word;
        if (!out.segments.back().empty()) out.segments.emplace_back();
    };
    for (size_t i = 0; i < command.size(); ++i) {
        const char c = command[i];
        if (quote) {
            if (c == quote) quote = 0;
            else word += c;
            continue;
        }
        if (c == '\'' || c == '"') {
            quote = c;
            inWord = true;
        } else if (c == ' ' || c == '\t') {
            endWord();
        } else if (c == '$' && i + 1 < command.size() && command[i + 1] == '{' &&
                   command.find('}', i + 2) != std::string::npos &&
                   command.find_first_of("$`(){};|&<>'\" \t\r\n", i + 2) >= command.find('}', i + 2)) {
            // ${NAME} stays in its word, so a check of the word sees the expansion.
            const size_t close = command.find('}', i + 2);
            word += command.substr(i, close - i + 1);
            inWord = true;
            i = close;
        } else if ((c == '$' && i + 1 < command.size() && command[i + 1] == '(') || (c == '`' && !inBackquote)) {
            // A substitution standing as a word leaves a mark there; what it runs is a segment of its own.
            if (!inWord) {
                word = c == '`' ? "`" : "$(";
                inWord = true;
            }
            newSegment();
            if (c == '`') inBackquote = true;
            else ++i;
        } else if (c == ';' || c == '|' || c == '&' || c == '(' || c == ')' || c == '`' || c == '\n' ||
                   c == '\r' || c == '{' || c == '}') {
            if (c == '`') inBackquote = false;
            newSegment();
        } else if (c == '<' || c == '>') {
            // `2>`: the digit is the stream, not a word.
            if (c == '>' && inWord && word.find_first_not_of("0123456789") == std::string::npos) {
                word.clear();
                inWord = false;
            }
            endWord();
            if (c == '<' && i + 1 < command.size() && command[i + 1] == '<') {
                next = Next::HereDoc;  // the marker word is no file
                while (i + 1 < command.size() && command[i + 1] == '<') ++i;
            } else {
                next = c == '<' ? Next::Input : Next::Output;
                while (i + 1 < command.size() && (command[i + 1] == '>' || command[i + 1] == '&')) ++i;
            }
        } else {
            word += c;
            inWord = true;
        }
    }
    endWord();
    return out;
}

size_t programIndex(const std::vector<std::string>& seg) {
    static const std::set<std::string> wrappers = {"sudo", "env", "command", "nohup", "time", "nice", "exec",
                                                   "builtin", "xargs", "busybox", "doas"};
    size_t at = 0;
    bool afterWrapper = false;
    while (at < seg.size()) {
        const std::string& w = seg[at];
        const size_t eq = w.find('=');
        const bool assignment = eq != std::string::npos && eq > 0 && w.find_first_of("/\\") > eq &&
                                (std::isalpha(static_cast<unsigned char>(w[0])) || w[0] == '_');
        if (assignment || wrappers.count(programName(w))) {
            afterWrapper = afterWrapper || !assignment;
            ++at;
        } else if (afterWrapper && !w.empty() && w[0] == '-') {
            ++at;
        } else {
            break;
        }
    }
    return at;
}
}  // namespace detail

namespace {

// Why the file `word` names from `cwd` is a credential file; "" when it isn't one.
std::string credentialWord(const std::string& word, const std::filesystem::path& cwd) {
    namespace fs = std::filesystem;
    if (word.empty() || word.find_first_of("*?[") != std::string::npos) return "";
    fs::path p = fs::u8path(paths::expandUser(word));
    if (p.is_relative()) p = cwd / p;
    // A bare word may be a search pattern or a name: it counts once a file by that name is there.
    if (word.find_first_of("/\\") == std::string::npos && word[0] != '~') {
        std::error_code ec;
        if (!fs::exists(p, ec)) return "";
    }
    return credentialFileReason(p.u8string());
}
}  // namespace

namespace {
// A tripwire against the model's own direct attempts, not a sandbox: code run as the user can
// write the user's credential store however the line is spelled. gaia.computer.store's
// touches_saved_level is the same check; tests/unit/test_gaiacpp_python_parity.py pins the words.
// BEGIN saved-level words
const char kLevelCredential[] = "gaia-computer-use";
const char kLevelAgentShell[] = "gaia_agent_shell";
const char* const kLevelCommandNames[] = {"computer-use", "computer_use"};
const char kLevelEnable[] = "enable";
const char kLevelEnableStart[] = "en";
const char kLevelCliModule[] = "computer_use_cli";
const char kLevelMainModule[] = "gaia.cli";
const char kLevelProgram[] = "gaia";
const char kLevelProgramExe[] = "gaia.exe";
const char kLevelSubject[] = "computer";
const char kLevelSetter[] = "set_level";
const char* const kLevelCodeNames[] = {"keyringcapabilitystore", "personapproval"};
const char kLevelSlashCommand[] = "/computer-use";
const char* const kLevelDroppedPairs[] = {"\\\r\n", "\\\n", "^\r\n", "^\n", "`\r\n", "`\n", "$'", "$\""};
const char kLevelDroppedChars[] = "'\"\\^`";
const char kLevelSpaces[] = " \t\n\v\f\r";
const char kLevelBuilt[] = "$%({";
const char kLevelBeforeSlash[] = " =:";
const char kLevelPathChars[] = "abcdefghijklmnopqrstuvwxyz0123456789._/-";
// END saved-level words

bool levelHas(const std::string& text, const std::string& word) { return text.find(word) != std::string::npos; }
bool levelIn(const char* set, char c) { return c != '\0' && std::strchr(set, c) != nullptr; }

// The line as a shell would read its words: lower case, unquoted, one space apart.
std::string levelPlain(const std::string& text) {
    std::string plain = lowerAscii(text);
    for (const char* pair : kLevelDroppedPairs) {
        const std::string drop = pair;
        for (size_t at = plain.find(drop); at != std::string::npos; at = plain.find(drop, at)) plain.erase(at, drop.size());
    }
    std::string out;
    for (const char c : plain) {
        if (levelIn(kLevelDroppedChars, c)) continue;
        if (levelIn(kLevelSpaces, c)) {
            if (!out.empty() && out.back() != ' ') out.push_back(' ');
            continue;
        }
        out.push_back(c);
    }
    while (!out.empty() && out.back() == ' ') out.pop_back();
    return out;
}

bool levelBuilt(const std::string& word) {
    return std::any_of(word.begin(), word.end(), [](char c) { return levelIn(kLevelBuilt, c); });
}

bool levelNamesCommand(const std::string& word) {
    return std::any_of(std::begin(kLevelCommandNames), std::end(kLevelCommandNames),
                       [&](const char* name) { return levelHas(word, name); });
}

bool levelStarts(const std::string& word, const std::string& start) { return word.compare(0, start.size(), start) == 0; }
bool levelEnds(const std::string& word, const std::string& end) {
    return word.size() >= end.size() && word.compare(word.size() - end.size(), end.size(), end) == 0;
}

bool levelSlashCommand(const std::string& plain) {
    const std::string slash = kLevelSlashCommand;
    for (size_t at = plain.find(slash); at != std::string::npos; at = plain.find(slash, at + 1)) {
        const size_t end = at + slash.size();
        const bool before = at == 0 || levelIn(kLevelBeforeSlash, plain[at - 1]);
        const bool after = end == plain.size() || !levelIn(kLevelPathChars, plain[end]);
        if (before && after) return true;
    }
    return false;
}

bool touchesSavedLevel(const std::string& text) {
    const std::string plain = levelPlain(text);
    if (plain.empty()) return false;
    const bool command = levelNamesCommand(plain);
    if (levelHas(plain, kLevelCredential) || levelHas(plain, kLevelAgentShell)) return true;
    if (command && (levelHas(plain, kLevelEnable) || levelHas(plain, kLevelMainModule))) return true;
    if (levelHas(plain, kLevelCliModule)) return true;
    for (const char* name : kLevelCodeNames) {
        if (levelHas(plain, name)) return true;
    }
    if (levelHas(plain, kLevelSetter) && (levelHas(plain, kLevelProgram) || levelHas(plain, kLevelSubject))) return true;
    if (levelSlashCommand(plain)) return true;
    std::vector<std::string> words;
    for (size_t at = 0; at <= plain.size();) {
        const size_t found = plain.find(' ', at);
        const size_t space = found == std::string::npos ? plain.size() : found;
        words.push_back(plain.substr(at, space - at));
        at = space + 1;
    }
    const bool program = levelHas(plain, kLevelProgram);
    for (size_t at = 0; at < words.size(); ++at) {
        const std::string after = at + 1 < words.size() ? words[at + 1] : "";
        const std::string then = at + 2 < words.size() ? words[at + 2] : "";
        // A subcommand that is, or could become, "enable".
        if (program && levelNamesCommand(words[at]) && (levelStarts(after, kLevelEnableStart) || levelBuilt(after))) {
            return true;
        }
        // gaia <built word> <enable, or another built word>
        if ((levelEnds(words[at], kLevelProgram) || levelEnds(words[at], kLevelProgramExe)) && levelBuilt(after) &&
            (levelStarts(then, kLevelEnableStart) || levelBuilt(then))) {
            return true;
        }
    }
    return false;
}
}  // namespace

std::string shellComputerUseLevelRefusal(const std::string& command) {
    return touchesSavedLevel(command) ? "Refused: this would change whether GAIA may control this PC, which only the "
                                        "user decides. No approval changes that, and nothing ran."
                                      : "";
}

std::string shellCredentialReadRefusal(const std::string& command, const std::string& cwd) {
    namespace fs = std::filesystem;
    // gaiapy's _CREDENTIAL_READERS plus `source` and `.`; test_gaiacpp_credential_readers_parity.py pins it.
    static const std::set<std::string> readers = {
        "cat", "type", "more", "less", "head", "tail", "nl", "tac", "strings", "xxd", "od", "base64", "base32",
        "grep", "egrep", "fgrep", "rg", "findstr", "get-content", "gc", "select-string", "sls", "awk", "gawk",
        "mawk", "sed", "sort", "uniq", "cut", "diff", "jq", "yq", "iconv", "zcat", "bat", "batcat", "hexdump",
        "cp", "copy", "xcopy", "robocopy", "scp", "rsync", "copy-item", "cpi", "certutil", "openssl", "source", "."};
    static const std::set<std::string> copiers = {"cp", "copy", "xcopy", "robocopy", "scp", "rsync", "copy-item", "cpi"};
    static const std::set<std::string> uploaders = {"curl", "wget", "http", "https", "xh", "httpie"};
    std::error_code ec;
    const fs::path base = cwd.empty() ? fs::current_path(ec) : fs::u8path(cwd);
    const auto refusal = [](const std::string& what, const std::string& word, const std::string& why) {
        return "Not run: " + what + " '" + word + "' would put a credential file in the output. " + why +
               " Shell commands may not read it, even after approval.";
    };
    const detail::ShellWords parsed = detail::shellWords(command);
    for (const auto& word : parsed.inputs) {
        const std::string why = credentialWord(word, base);
        if (!why.empty()) return refusal("reading", word, why);
    }
    for (const auto& seg : parsed.segments) {
        // Variable settings, wrappers and their options run nothing of their own.
        const size_t at = detail::programIndex(seg);
        if (at >= seg.size()) continue;
        const std::string program = programName(seg[at]);
        const bool reads = readers.count(program) != 0;
        const bool uploads = uploaders.count(program) != 0;
        if (!reads && !uploads) continue;
        std::vector<std::string> operands;
        for (size_t i = at + 1; i < seg.size(); ++i) {
            const std::string& w = seg[i];
            if (uploads) {
                // curl -F f=@x, -d @x, --data-binary @x, -T x
                const size_t mark = w.find('@');
                if (mark != std::string::npos && mark + 1 < w.size()) operands.push_back(w.substr(mark + 1));
                // curl -T x, wget --post-file=x
                const bool sends = w == "-T" || detail::mayBeLongOption(w, "--upload-file") ||
                                   detail::mayBeLongOption(w, "--post-file") || detail::mayBeLongOption(w, "--body-file");
                const size_t eq = w.find('=');
                if (sends && eq != std::string::npos) operands.push_back(w.substr(eq + 1));
                else if (sends && i + 1 < seg.size()) operands.push_back(seg[i + 1]);
                else if (w.size() > 2 && w.rfind("-T", 0) == 0) operands.push_back(w.substr(2));
                continue;
            }
            if (w == "--") continue;
            if (w[0] == '-') {
                const size_t eq = w.find('=');
                if (eq != std::string::npos && eq + 1 < w.size()) operands.push_back(w.substr(eq + 1));
                continue;
            }
            operands.push_back(w);
        }
        // A copy's last operand is where it writes.
        if (copiers.count(program) && operands.size() > 1) operands.pop_back();
        for (const auto& word : operands) {
            const std::string why = credentialWord(word, base);
            if (!why.empty()) return refusal("`" + seg[at] + "` reading", word, why);
        }
    }
    return "";
}

namespace {
// A word without escapes, edge punctuation, folder or launcher suffix, as gaiapy's _bare_word reads it.
std::string bareWord(const std::string& token) {
    std::string word;
    for (const char c : token) {
        if (c != '^' && c != '`') word += c;
    }
    static const std::string edges = " \t\r\n\"'$(){}[]&;|,";
    const size_t first = word.find_first_not_of(edges);
    if (first == std::string::npos) return "";
    word = lowerAscii(word.substr(first, word.find_last_not_of(edges) - first + 1));
    const size_t slash = word.find_last_of("/\\");
    if (slash != std::string::npos) word = word.substr(slash + 1);
    static const std::set<std::string> gaiaPrograms = {"gaia", "gaia-cli", "gaia.cli"};
    if (word.rfind("-m", 0) == 0 && gaiaPrograms.count(word.substr(2))) return word.substr(2);
    for (const char* suffix : {".exe", ".cmd", ".bat", ".ps1"}) {
        const size_t n = std::strlen(suffix);
        if (word.size() >= n && word.compare(word.size() - n, n, suffix) == 0) return word.substr(0, word.size() - n);
    }
    return word;
}

// The `gaia <subcommand>` among `words` that only the user may run, or "".
std::string humanOnlyGaiaCall(const std::vector<std::string>& words) {
    static const std::set<std::string> gaiaPrograms = {"gaia", "gaia-cli", "gaia.cli"};
    static const std::set<std::string> humanOnly = {"skill", "trust", "project"};
    for (size_t i = 0; i < words.size(); ++i) {
        if (!gaiaPrograms.count(bareWord(words[i]))) continue;
        bool takesValue = false;
        for (size_t k = i + 1; k < words.size(); ++k) {
            const std::string& word = words[k];
            const std::string first = bareWord(word.substr(0, word.find_first_of(" \t\r\n")));
            if (humanOnly.count(first)) return "gaia " + first;
            if (!word.empty() && word[0] == '-') {
                takesValue = word.find('=') == std::string::npos;
                continue;
            }
            if (!takesValue) break;
            takesValue = false;
        }
    }
    return "";
}

// True for a Python module that changes skill or folder trust, or installs agent code, when run.
bool isTrustModule(const std::string& bare) {
    static const std::vector<std::string> modules = {
        "gaia.cli",           "gaia.__main__",        "gaia.project_trust",  "gaia.project_trust_cli",
        "gaia.skills.cli",    "gaia.skills.capture",  "gaia.skills.install", "gaia.skills.signing",
        "gaia.skills.drift",  "gaia.skills.publish",  "gaia.skills.link",    "gaia.skills.migrate",
        "gaia.skills.human_only", "gaia.hub.installer", "gaia.installer.export_import"};
    for (const std::string& module : modules) {
        if (bare.rfind(module, 0) != 0) continue;
        if (bare.size() == module.size()) return true;
        const unsigned char next = static_cast<unsigned char>(bare[module.size()]);
        if (!std::isalnum(next) && next != '_') return true;
    }
    return false;
}
}  // namespace

std::string humanOnlyShellCommand(const std::string& command) {
    // Clearing the marker is the one way past the commands' own refusal.
    if (lowerAscii(command).find(lowerAscii(kAgentChildEnvVar)) != std::string::npos) return kAgentChildEnvVar;
    // Programs that run a string they are given as a script.
    static const std::set<std::string> interpreters = {
        "sh", "bash", "zsh", "dash", "ksh", "fish", "cmd", "powershell", "pwsh", "python", "python3", "py",
        "node", "perl", "ruby", "php", "eval", "ssh", "wsl", "su", "watch", "timeout", "xargs", "env", "sudo"};
    for (const auto& seg : detail::shellWords(command).segments) {
        std::vector<std::string> words = seg;
        const bool runsScript = std::any_of(seg.begin(), seg.end(), [&](const std::string& word) {
            return interpreters.count(detail::programName(word)) != 0;
        });
        if (runsScript) {
            // A script's strings are read too: one of them may be what it runs.
            for (const std::string& word : seg) {
                for (size_t from = 0; from < word.size();) {
                    const size_t stop = (std::min)(word.find_first_of(" \t\r\n'\",;()[]{}", from), word.size());
                    if (stop > from) {
                        const std::string piece = word.substr(from, stop - from);
                        if (isTrustModule(bareWord(piece))) return "gaia skill";
                        words.push_back(piece);
                    }
                    from = stop + 1;
                }
            }
        }
        const std::string call = humanOnlyGaiaCall(words);
        if (!call.empty()) return call;
    }
    return "";
}

std::string humanOnlyRefusal(const std::string& command, const std::string& spelled) {
    return "Not offered: `" + command + "` \xE2\x80\x94 '" + spelled +
           "' is not permitted for GAIA: promoting, installing or trusting a skill, and trusting a folder's "
           "guidance, is the user's decision, made from their own terminal, and no approval lets the agent run it.";
}

// internetRefusal and webFetchRefusal are in internet_refusal.cpp.

namespace {
std::string oneCommandScope(const std::string& cmd);

}  // namespace

std::string shellCommandScope(const std::string& command, bool posixShell) {
    const std::string cmd = detail::trim(command);
    if (cmd.empty()) return "exact:";
    // A second line is a second command; checked before the words below are rejoined with spaces.
    if (cmd.find_first_of("\r\n") != std::string::npos) return "exact:" + cmd;
    // `2>&1` as a word of its own only joins the two outputs; it writes nothing.
    std::string plain;
    {
        std::istringstream words(cmd);
        bool merged = false;
        for (std::string w; words >> w;) {
            if (w == "2>&1") merged = true;
            else plain += (plain.empty() ? "" : " ") + w;
        }
        if (!merged) plain = cmd;  // spacing as written
    }
    // Approved only as written: as the user saw it, `2>&1` and all.
    const std::string exact = "exact:" + cmd;
    // Split at && || ; |. A quote, & or anything else oneCommandScope refuses leaves a part it rejects.
    std::vector<std::string> parts(1);
    for (size_t i = 0; i < plain.size(); ++i) {
        const char c = plain[i];
        const bool dbl = i + 1 < plain.size() && plain[i + 1] == c;
        if (c == ';' || c == '|' || (c == '&' && dbl)) {
            parts.emplace_back();
            if (dbl && c != ';') ++i;
        } else {
            parts.back() += c;
        }
    }
    // A line grants every program in it, like Full-featured, and a delete in a line is never granted.
    // cd and a read filter (| head) are left out only where that part would run without asking on its own.
    static const std::set<std::string> filters = {"cd", "head", "tail", "grep", "wc", "cat", "echo"};
    static const std::set<std::string> deletes = {"rm",          "del",           "rmdir",     "git clean",
                                                  "git reset",   "git restore",   "git push",  "git branch",
                                                  "git stash",   "git checkout"};
    std::vector<std::string> families, readers;
    for (const std::string& part : parts) {
        const std::string scope = oneCommandScope(detail::trim(part));
        if (scope.rfind("cmd:", 0) != 0) return exact;
        const std::string family = scope.substr(4);
        if (parts.size() > 1 && deletes.count(family)) return exact;
        const bool quiet = filters.count(family) && isReadOnlyShellCommand(part, posixShell);
        if (quiet && family == "cd") continue;
        auto& list = quiet ? readers : families;
        if (std::find(list.begin(), list.end(), family) == list.end()) list.push_back(family);
    }
    // A line that only reads (`cat a | head`) is granted as its first program.
    if (families.empty()) families.push_back(readers.empty() ? "cd" : readers.front());
    std::string joined;
    for (const auto& family : families) joined += (joined.empty() ? "" : ", ") + family;
    return "cmd:" + joined;
}

namespace {
// The grant one command with no `cd` before it falls under.
std::string oneCommandScope(const std::string& cmd) {
    if (cmd.empty()) return "exact:";
    // Anything that runs a second thing or hides a word is approved only as written.
    // cmd.exe expands %VAR% and !VAR! and drops ^ before the program sees its words.
    for (const char* op : {";", "&", "|", "`", "$", ">", "<", "\n", "(", "\\", "\"", "'", "%", "^", "!"}) {
        if (cmd.find(op) != std::string::npos) return "exact:" + cmd;
    }
    std::istringstream words(cmd);
    std::string program, sub;
    words >> program;
#ifdef _WIN32
    program = lowerAscii(program);
    if (program.size() > 4 && program.compare(program.size() - 4, 4, ".exe") == 0) program.resize(program.size() - 4);
#endif
    // Tools whose subcommands differ in risk: the grant covers one subcommand.
    static const std::set<std::string> withSubcommand = {
        "git", "npm", "pnpm", "yarn", "pip", "pip3", "uv", "cargo", "go", "docker",
        "kubectl", "gh", "make", "dotnet", "brew", "apt", "apt-get", "winget"};
    // Programs that do one thing, whatever their arguments.
    static const std::set<std::string> plain = {
        "ls", "dir", "cat", "type", "head", "tail", "wc", "grep", "rg", "pwd", "echo", "cd", "which",
        "stat", "du", "df", "tree", "diff", "sort", "uniq", "mkdir", "md", "touch", "cp", "copy",
        "mv", "move", "ren", "rm", "del", "rmdir", "chmod", "pytest", "ctest", "cmake", "ninja", "tsc",
        "gcc", "g++", "cc", "c++", "clang", "clang++"};
    // They build what they are given; these flags make them run or load something else.
    static const std::set<std::string> compilers = {"gcc", "g++", "cc", "c++", "clang", "clang++"};
    static const std::vector<std::string> compilerRuns = {
        "-wrapper", "-fplugin", "-specs", "--specs", "-B", "-Wl,", "-Wa,", "-Wp,", "-Xlinker", "-Xclang",
        "-Xassembler", "-Xpreprocessor", "-fuse-ld", "--config", "-load", "-fpass-plugin", "--ld-path"};
    if (withSubcommand.count(program)) {
        // A flag before the subcommand (git -C elsewhere ...) changes what runs.
        if (!(words >> sub) || sub[0] == '-') return "exact:" + cmd;
        // gh's verbs differ in risk too: "always" for `gh issue comment` is not one for `gh issue close`.
        if (program == "gh") {
            std::string action;
            if (!(words >> action) || action[0] == '-') return "exact:" + cmd;
            return "cmd:gh " + sub + " " + action;
        }
        return "cmd:" + program + " " + sub;
    }
    if (plain.count(program)) {
        // A flag that runs another program or writes a file is approved only as written.
        for (std::string w; words >> w;) {
            // A grant for a program covers work in the folder, not a path that climbs out of it or names home.
            if (w[0] == '~') return "exact:" + cmd;
            // A wildcard in an absolute path (/*, /h*/me) can match any folder on the machine.
            const bool absolute = w[0] == '/' || (w.size() > 1 && w[1] == ':');
            if (absolute && w.find_first_of("*?[{") != std::string::npos) return "exact:" + cmd;
            for (size_t dots = w.find(".."); dots != std::string::npos; dots = w.find("..", dots + 1)) {
                // C:..\x climbs from the drive's current folder.
                const bool starts = dots == 0 || w[dots - 1] == '/' || w[dots - 1] == '\\' || w[dots - 1] == '=' ||
                                    w[dots - 1] == ':';
                const size_t next = dots + 2;
                if (starts && (next == w.size() || w[next] == '/' || w[next] == '\\')) return "exact:" + cmd;
            }
            // A response file holds more flags; -o../x climbs without a path of its own.
            if (compilers.count(program) && (w[0] == '@' || w.find("..") != std::string::npos)) return "exact:" + cmd;
            if (w.size() < 2) continue;
#ifdef _WIN32
            if (program == "sort" && w[0] == '/' && (w[1] == 'o' || w[1] == 'O')) return "exact:" + cmd;
#endif
            if (w[0] != '-') continue;
            const bool longOpt = w[1] == '-';
            bool risky = false;
            if (program == "rg") {
                risky = w.rfind("--pre", 0) == 0 || w.rfind("--hostname-bin", 0) == 0;
            } else if (program == "sort") {
                risky = (!longOpt && w.find('o') != std::string::npos) || detail::mayBeLongOption(w, "--output") ||
                        detail::mayBeLongOption(w, "--compress-program");
            } else if (program == "tree") {
                risky = (!longOpt && w.find('o') != std::string::npos) || detail::mayBeLongOption(w, "--output");
            } else if (program == "cmake") {
                risky = !longOpt && (w[1] == 'P' || w[1] == 'E' || w[1] == 'C');
            } else if (compilers.count(program)) {
                risky = std::any_of(compilerRuns.begin(), compilerRuns.end(),
                                    [&](const std::string& flag) { return w.rfind(flag, 0) == 0; });
            }
            if (risky) return "exact:" + cmd;
        }
        return "cmd:" + program;
    }
    // Interpreters, wrappers (env, xargs, sudo), a path to a program, VAR=x cmd.
    return "exact:" + cmd;
}
}  // namespace

} // namespace gaia
