// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/security.h"
#include "gaia/json_utils.h"
#include "gaia/web_tools.h"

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
#include "gaia/secrets.h"
#include "text_util.h"
#include "path_utils.h"
#include "settings.h"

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
        // bash removes a backslash everywhere but inside '...'; cmd.exe keeps it.
        if (posixShell && c == '\\' && quote != '\'') return false;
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

bool isReadOnlyShellCommand(const std::string& command, bool posixShell) {
    if (command.find_first_not_of(" \t") == std::string::npos) return false;
    // Throwing away output or merging stderr writes nothing. Each shell has its
    // own null device; the other shell's name would be a real file.
    std::string cmd = " " + command + " ";
    const std::vector<const char*> quiet = posixShell
        ? std::vector<const char*>{" 2>/dev/null ", " >/dev/null ", " 2>&1 "}
        : std::vector<const char*>{" 2>nul ", " >nul ", " 2>&1 "};
    for (const char* q : quiet) {
        for (size_t at; (at = cmd.find(q)) != std::string::npos;) cmd.replace(at, std::strlen(q), " ");
    }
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
    // Only programs with no flag that writes, deletes or runs code. Under
    // cmd.exe only built-ins: cmd runs a find.bat in the current folder before
    // the real find.
    static const std::set<std::string> posixReaders = {
        "ls", "dir", "cat", "head", "tail", "wc", "find", "grep", "pwd", "echo", "cd",
        "which", "whoami", "hostname", "uname", "stat", "du", "df", "basename", "dirname", "realpath"};
    static const std::set<std::string> cmdReaders = {"dir", "type", "cd", "echo"};
    const auto& readers = posixShell ? posixReaders : cmdReaders;
    for (const auto& argv : segments) {
        // cmd.exe ignores case; bash runs a different program for LS.
        const std::string program = posixShell ? argv[0] : lowerAscii(argv[0]);
        if (!readers.count(program)) return false;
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

namespace {
struct CredentialWords {
    std::vector<std::vector<std::string>> segments{{}};
    std::vector<std::string> inputs;  // words after `<`
};

// Words by segment, tolerant where isReadOnlyShellCommand is strict: any shell's operators end a
// command, `$(` and backquotes open one, and a redirection's target is set aside.
CredentialWords credentialWords(const std::string& command) {
    CredentialWords out;
    std::string word;
    bool inWord = false;
    enum class Next { Word, Input, Output, HereDoc } next = Next::Word;
    char quote = 0;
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
        } else if (c == ';' || c == '|' || c == '&' || c == '(' || c == ')' || c == '`' || c == '\n' ||
                   c == '\r' || c == '{' || c == '}') {
            newSegment();
        } else if (c == '$' && i + 1 < command.size() && command[i + 1] == '(') {
            newSegment();
            ++i;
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

// Words by segment for the private-fetch check: like credentialWords, tolerant
// where isReadOnlyShellCommand is strict, but braces stay in a word so a curl
// URL glob (`http://{a,b}/`) still reads as one word. A redirection's target
// word is dropped.
std::vector<std::vector<std::string>> fetchWords(const std::string& command) {
    std::vector<std::vector<std::string>> segments{{}};
    std::string word;
    bool inWord = false;
    bool dropNext = false;
    char quote = 0;
    const auto endWord = [&] {
        if (inWord && !dropNext) segments.back().push_back(word);
        if (inWord) dropNext = false;
        word.clear();
        inWord = false;
    };
    const auto newSegment = [&] {
        endWord();
        if (!segments.back().empty()) segments.emplace_back();
    };
    for (size_t i = 0; i < command.size(); ++i) {
        const char c = command[i];
        if (quote) {
            if (c == quote) {
                quote = 0;
            } else {
                word += c;
            }
            continue;
        }
        if (c == '\'' || c == '"') {
            quote = c;
            inWord = true;
        } else if (c == ' ' || c == '\t') {
            endWord();
        } else if (c == ';' || c == '|' || c == '&' || c == '(' || c == ')' || c == '`' || c == '\n' ||
                   c == '\r') {
            newSegment();
        } else if (c == '$' && i + 1 < command.size() && command[i + 1] == '(') {
            newSegment();
            ++i;
        } else if (c == '<' || c == '>') {
            // `2>`: the digit is the stream, not a word.
            if (c == '>' && inWord && word.find_first_not_of("0123456789") == std::string::npos) {
                word.clear();
                inWord = false;
            }
            endWord();
            dropNext = true;
            while (i + 1 < command.size() && (command[i + 1] == '>' || command[i + 1] == '&')) ++i;
        } else {
            word += c;
            inWord = true;
        }
    }
    endWord();
    if (segments.back().empty() && segments.size() > 1) segments.pop_back();
    return segments;
}

bool isFetcherProgram(const std::string& program) {
    static const std::set<std::string> fetchers = {"curl", "wget", "wget2", "fetch", "invoke-webrequest", "iwr",
                                                   "invoke-restmethod", "irm"};
    return fetchers.count(program) != 0;
}

std::string normalizedHost(std::string host) {
    host = detail::lowerAscii(std::move(host));
    const size_t zone = host.find('%');
    if (zone != std::string::npos) host.erase(zone);
    while (!host.empty() && host.back() == '.') host.pop_back();
    if (!host.empty() && host.front() == '[' && host.back() == ']') host = host.substr(1, host.size() - 2);
    return host;
}

bool endsWithText(const std::string& text, const std::string& suffix) {
    return text.size() >= suffix.size() && text.compare(text.size() - suffix.size(), suffix.size(), suffix) == 0;
}

// True when `host` (already normalized) is a name that always answers with a
// local address, or one only a local network uses. Names are read as written:
// no name is looked up, mirroring the Python shell guard.
bool localTextualName(const std::string& host, bool& loopbackName) {
    loopbackName = host == "localhost" || endsWithText(host, ".localhost") || host == "localtest.me" ||
                   host == "lvh.me" || host == "vcap.me" || endsWithText(host, ".localtest.me") ||
                   endsWithText(host, ".lvh.me") || endsWithText(host, ".vcap.me");
    if (loopbackName) return true;
    // A name carrying its address (127.0.0.1.nip.io, app-10-0-0-1.sslip.io):
    // the last four number groups before the ending are the address.
    for (const char* ending : {".nip.io", ".sslip.io", ".xip.io", ".traefik.me"}) {
        if (!endsWithText(host, ending)) continue;
        std::string label = host.substr(0, host.size() - std::strlen(ending));
        std::vector<std::string> groups;
        for (size_t at = label.size(); at > 0 && groups.size() < 4;) {
            size_t begin = at;
            while (begin > 0 && std::isdigit(static_cast<unsigned char>(label[begin - 1]))) --begin;
            if (begin == at || begin == 0) break;
            // A group longer than three digits belongs to the name before it.
            if (at - begin > 3) break;
            groups.push_back(label.substr(begin, at - begin));
            if (groups.size() == 4) {
                std::string dotted;
                for (size_t g = groups.size(); g-- > 0;) dotted += (dotted.empty() ? "" : ".") + groups[g];
                return !WebTools::blockedLiteralAddress(dotted).empty();
            }
            if (begin == 0 || (label[begin - 1] != '.' && label[begin - 1] != '-')) break;
            at = begin - 1;
        }
        return false;
    }
    return endsWithText(host, ".local") || endsWithText(host, ".lan") || endsWithText(host, ".internal") ||
           endsWithText(host, ".home.arpa");
}

bool privateFetchHost(const std::string& writtenHost) {
    const std::string host = normalizedHost(writtenHost);
    if (host.empty()) return false;
    if (!WebTools::blockedLiteralAddress(host).empty()) return true;
    bool loopbackName = false;
    if (!localTextualName(host, loopbackName)) return false;
    // A loopback name the user allowlisted for the web tools stays allowed,
    // as a loopback literal does; other local names get no such exemption.
    return !(loopbackName && WebTools::loopbackAllowed(host));
}

// The host in an authority (`user:pw@host:port`, `[::1]:8080`): the last `@`
// ends the user part, brackets keep their colons, one trailing `:port` goes.
std::string authorityHost(std::string authority) {
    const size_t at = authority.rfind('@');
    if (at != std::string::npos) authority.erase(0, at + 1);
    if (!authority.empty() && authority[0] == '[') {
        const size_t end = authority.find(']');
        return end == std::string::npos ? authority.substr(1) : authority.substr(1, end - 1);
    }
    const size_t colon = authority.find(':');
    if (colon != std::string::npos) authority.erase(colon);
    return authority;
}

// curl URL globs written out: `{a,b}` alternatives and a `[start-end]` range's
// two ends, at most 32 authorities (the Python guard's limit).
std::vector<std::string> unglobbedAuthority(const std::string& authority) {
    std::vector<std::string> done, todo{authority};
    while (!todo.empty() && done.size() + todo.size() <= 32) {
        std::string text = todo.back();
        todo.pop_back();
        bool expanded = false;
        const size_t open = text.find('{');
        if (open != std::string::npos) {
            const size_t close = text.find('}', open + 1);
            if (close != std::string::npos && text.find('{', open + 1) >= close) {
                const std::string inside = text.substr(open + 1, close - open - 1);
                for (size_t at = 0;;) {
                    const size_t comma = inside.find(',', at);
                    todo.push_back(text.substr(0, open) +
                                   inside.substr(at, comma == std::string::npos ? std::string::npos : comma - at) +
                                   text.substr(close + 1));
                    if (comma == std::string::npos) break;
                    at = comma + 1;
                }
                expanded = true;
            }
        }
        if (!expanded) {
            const size_t openAt = text.find('[');
            const size_t dash = openAt == std::string::npos ? std::string::npos : text.find('-', openAt + 1);
            const size_t closeAt = dash == std::string::npos ? std::string::npos : text.find(']', dash + 1);
            if (closeAt != std::string::npos && text.find(':', openAt + 1) >= closeAt) {
                const std::string first = text.substr(openAt + 1, dash - openAt - 1);
                const std::string last = text.substr(dash + 1, closeAt - dash - 1);
                const auto endpoint = [](const std::string& part) {
                    return !part.empty() && part.find_first_not_of("0123456789") == std::string::npos ||
                           part.size() == 1;
                };
                if (endpoint(first) && endpoint(last)) {
                    todo.push_back(text.substr(0, openAt) + first + text.substr(closeAt + 1));
                    todo.push_back(text.substr(0, openAt) + last + text.substr(closeAt + 1));
                    expanded = true;
                }
            }
        }
        if (!expanded) done.push_back(std::move(text));
    }
    done.insert(done.end(), todo.begin(), todo.end());
    return done;
}

bool bareNumberIsAddress(const std::string& host) {
    // A bare count (`curl 3`) is not an address; `0` and a decimal address
    // (2130706433) are. Hex counts read the same way.
    uint64_t value = 0;
    size_t i = 0;
    unsigned base = 10;
    if (host.size() > 2 && host[0] == '0' && (host[1] == 'x' || host[1] == 'X')) {
        base = 16;
        i = 2;
    }
    if (i >= host.size()) return false;
    for (; i < host.size(); ++i) {
        const char c = host[i];
        unsigned digit = 99;
        if (c >= '0' && c <= '9') digit = static_cast<unsigned>(c - '0');
        else if (base == 16 && c >= 'a' && c <= 'f') digit = static_cast<unsigned>(c - 'a' + 10);
        else if (base == 16 && c >= 'A' && c <= 'F') digit = static_cast<unsigned>(c - 'A' + 10);
        if (digit >= base) return false;
        value = value * base + digit;
        if (value >= (1ull << 24)) return true;
    }
    return value == 0;
}

// The hosts a fetcher connects to for one operand word: a URL's authority, or
// a bare address (`127.0.0.1:8000/x`, `2130706433`). A `file:` URL opens a
// file. Only the authority counts: an address in a path or query is data.
void wordHosts(const std::string& word, bool curlGlobs, std::vector<std::string>& hosts) {
    std::string rest = word;
    bool schemed = false;
    if (const size_t schemeEnd = word.find("://"); schemeEnd != std::string::npos) {
        const std::string scheme = detail::lowerAscii(word.substr(0, schemeEnd));
        if (scheme == "file") return;
        rest = word.substr(schemeEnd + 3);
        schemed = true;
    } else if (word.rfind("//", 0) == 0) {
        rest = word.substr(2);
        schemed = true;
    }
    const std::string authority = rest.substr(0, rest.find_first_of("/?#"));
    const std::vector<std::string> written =
        curlGlobs ? unglobbedAuthority(authority) : std::vector<std::string>{authority};
    for (const std::string& entry : written) {
        const std::string host = authorityHost(entry);
        if (host.empty()) continue;
        const std::string shown = normalizedHost(host);
        const bool addressLike =
            schemed || host.find(':') != std::string::npos || host.find('.') != std::string::npos ||
            entry.find('@') != std::string::npos || shown == "localhost" || endsWithText(shown, ".localhost") ||
            bareNumberIsAddress(host);
        if (addressLike) hosts.push_back(host);
    }
}

std::vector<std::string> splitSubWords(const std::string& word) {
    std::vector<std::string> out;
    for (size_t at = 0; at < word.size();) {
        while (at < word.size() && (word[at] == ' ' || word[at] == '\t')) ++at;
        const size_t end = word.find_first_of(" \t", at);
        if (at < word.size()) out.push_back(word.substr(at, end == std::string::npos ? std::string::npos : end - at));
        at = end == std::string::npos ? word.size() : end + 1;
    }
    return out;
}

// The address part of a curl --resolve/--connect-to value, written alone so
// wordHosts reads it as a bare operand.
std::string embeddedAddressOf(const std::string& optName, const std::string& value) {
    if (optName == "resolve") {
        const size_t first = value.find(':');
        const size_t second = first == std::string::npos ? first : value.find(':', first + 1);
        return second == std::string::npos ? value : value.substr(second + 1);
    }
    if (optName == "connect-to") {
        const size_t first = value.find(':');
        const size_t second = first == std::string::npos ? first : value.find(':', first + 1);
        if (second == std::string::npos) return value;
        std::string rest = value.substr(second + 1);
        if (!rest.empty() && rest.front() == '[') {
            const size_t close = rest.find(']');
            return close == std::string::npos ? rest : rest.substr(0, close + 1);
        }
        return rest.substr(0, rest.find(':'));
    }
    return value;
}

// The first private host the fetcher `program` connects to among `words`
// (its operands, options read as the fetcher reads them), or "".
std::string privateHostAmong(const std::string& program, const std::vector<std::string>& words) {
    // Options whose value is where the fetcher connects.
    static const std::set<std::string> destinations = {
        "x",        "proxy",       "preproxy", "socks5",        "socks5-hostname", "socks4",   "socks4a",
        "url",      "doh-url",     "resolve",  "connect-to",    "dns-servers",     "uri",      "base"};
    // Long options that take a value the fetcher does not connect to: an
    // output file, data, a header, a timeout. Short spellings for curl,
    // wget and fetch are case-sensitive and read before this set applies.
    static const std::set<std::string> takesValue = {
        "o",       "output",       "output-document", "out",     "outfile",     "d",        "data",
        "data-raw", "data-binary", "data-urlencode", "data-ascii", "json",       "h",        "header",
        "headers", "a",            "user-agent",      "e",        "referer",     "u",        "user",
        "f",       "form",         "b",               "cookie",   "c",            "cookie-jar", "m",
        "max-time", "connect-timeout", "retry",      "retry-delay", "retry-max-time", "t",    "upload-file",
        "k",       "config",       "x-command",      "request",  "method",      "body",     "contenttype",
        "content-type", "interface", "local-port",   "max-filesize", "limit-rate", "speed-limit", "speed-time",
        "tries",   "timeout",      "timeoutsec",     "wait",     "level",       "quota",    "proxy-user",
        "noproxy", "no-proxy",     "write-out",      "output-dir", "directory-prefix", "post-data", "post-file",
        "infile",  "p",            "w",              "curves",   "cert",        "key",      "cacert",   "capath",
        "ciphers", "engine",       "resolve-interface", "connect-to-host"};
    const bool curlGlobs = program == "curl";
    const auto checkWord = [&](const std::string& value, bool embedded) -> std::string {
        std::vector<std::string> hosts;
        wordHosts(value, curlGlobs, hosts);
        (void)embedded;  // an embedded address is read as a bare operand word
        for (const std::string& host : hosts) {
            if (privateFetchHost(host)) return host;
        }
        return "";
    };
    bool afterDashDash = false;
    for (size_t i = 0; i < words.size(); ++i) {
        const std::string& w = words[i];
        if (!afterDashDash && w == "--") {
            afterDashDash = true;
            continue;
        }
        if (!afterDashDash && w.size() > 1 && w[0] == '-') {
            std::string opt = w;
            std::string attached;
            bool hasAttached = false;
            if (const size_t eq = w.find('='); eq != std::string::npos) {
                opt = w.substr(0, eq);
                attached = w.substr(eq + 1);
                hasAttached = true;
            } else if (const size_t colon = w.find(':'); colon > 1 && w[1] != '-') {
                // PowerShell spells a value `-Uri:http://...`.
                const std::string name = detail::lowerAscii(w.substr(1, colon - 1));
                if (destinations.count(name) != 0) {
                    opt = w.substr(0, colon);
                    attached = w.substr(colon + 1);
                    hasAttached = true;
                }
            }
            std::string optName = detail::lowerAscii(opt);
            while (!optName.empty() && optName.front() == '-') optName.erase(optName.begin());
            if (!hasAttached && opt.size() > 1 && opt[1] != '-' &&
                (program == "curl" || program == "wget" || program == "wget2" || program == "fetch")) {
                // Short options are case-sensitive here: curl's `-O` (remote
                // name) takes no value where `-o` (output file) does, and a
                // cluster's last letter decides the next word (`-sf URL`).
                const auto shortTakesValue = [&program](char c) {
                    switch (c) {
                        case 'o': case 'd': case 'H': case 'A': case 'e': case 'u': case 'F': case 'b':
                        case 'c': case 'm': case 'T': case 'K': case 'X': case 'P': case 'E': case 'U':
                        case 'w': case 'D': case 'r': case 'C': case 't': case 'y': case 'z': case 'Y':
                            return true;
                        case 'O':
                            return program == "wget" || program == "wget2";
                        default:
                            return false;
                    }
                };
                const std::string shorts = opt.substr(1);
                if (shorts.size() == 1) {
                    if (shorts[0] == 'x' && i + 1 < words.size()) {
                        const std::string host = checkWord(words[++i], true);
                        if (!host.empty()) return host;
                    } else if (shortTakesValue(shorts[0]) && i + 1 < words.size()) {
                        ++i;
                    }
                    continue;
                }
                if (shorts[0] == 'x') {
                    const std::string host = checkWord(shorts.substr(1), true);
                    if (!host.empty()) return host;
                    continue;
                }
                if (shortTakesValue(shorts[0])) continue;  // attached value, not a destination
                if (shorts.back() == 'x' && i + 1 < words.size()) {
                    const std::string host = checkWord(words[++i], true);
                    if (!host.empty()) return host;
                } else if (shortTakesValue(shorts.back()) && i + 1 < words.size()) {
                    ++i;
                }
                continue;
            }
            if (!hasAttached && optName.size() > 1 && opt.size() > 1 && opt[1] != '-') {
                // A cluster (`-sLo out`) or an attached short value (`-oout`,
                // `-x10.0.0.5:3128`): the second letter decides when a value
                // follows it in the same word, else the last letter does.
                const std::string second(1, optName[0]);
                if (destinations.count(second) != 0 || takesValue.count(second) != 0) {
                    if (optName.size() > 1) {
                        optName = second;
                        attached = w.substr(2);
                        hasAttached = true;
                    }
                } else {
                    const std::string last(1, optName.back());
                    if (destinations.count(last) != 0) {
                        optName = last;
                    } else if (takesValue.count(last) != 0) {
                        if (i + 1 < words.size()) ++i;
                        continue;
                    }
                }
            }
            if (destinations.count(optName) != 0) {
                std::string value;
                if (hasAttached) {
                    value = attached;
                } else if (i + 1 < words.size()) {
                    value = words[++i];
                } else {
                    continue;
                }
                if (optName == "dns-servers") {
                    for (size_t at = 0;;) {
                        const size_t comma = value.find(',', at);
                        const std::string host =
                            checkWord(value.substr(at, comma == std::string::npos ? std::string::npos : comma - at),
                                      true);
                        if (!host.empty()) return host;
                        if (comma == std::string::npos) break;
                        at = comma + 1;
                    }
                    continue;
                }
                const std::string host = checkWord(embeddedAddressOf(optName, value), true);
                if (!host.empty()) return host;
                continue;
            }
            if (hasAttached) continue;
            if (takesValue.count(optName) != 0 && i + 1 < words.size()) ++i;
            continue;
        }
        const std::string host = checkWord(w, false);
        if (!host.empty()) return host;
    }
    return "";
}
}  // namespace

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
    static const std::set<std::string> wrappers = {"sudo", "env", "command", "nohup", "time", "nice", "exec",
                                                   "builtin", "xargs", "busybox", "doas"};
    std::error_code ec;
    const fs::path base = cwd.empty() ? fs::current_path(ec) : fs::u8path(cwd);
    const auto refusal = [](const std::string& what, const std::string& word, const std::string& why) {
        return "Not run: " + what + " '" + word + "' would put a credential file in the output. " + why +
               " Shell commands may not read it, even after approval.";
    };
    const CredentialWords parsed = credentialWords(command);
    for (const auto& word : parsed.inputs) {
        const std::string why = credentialWord(word, base);
        if (!why.empty()) return refusal("reading", word, why);
    }
    for (const auto& seg : parsed.segments) {
        size_t at = 0;
        // Variable settings, wrappers and their options run nothing of their own.
        bool afterWrapper = false;
        while (at < seg.size()) {
            const std::string& w = seg[at];
            const size_t eq = w.find('=');
            const bool assignment = eq != std::string::npos && eq > 0 && w.find_first_of("/\\") > eq &&
                                    (std::isalpha(static_cast<unsigned char>(w[0])) || w[0] == '_');
            if (assignment || wrappers.count(programName(w))) {
                afterWrapper = afterWrapper || !assignment;
                ++at;
            } else if (afterWrapper && w[0] == '-') {
                ++at;
            } else {
                break;
            }
        }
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
                if ((w == "-T" || w == "--upload-file") && i + 1 < seg.size()) operands.push_back(seg[i + 1]);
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

std::string shellPrivateFetchRefusal(const std::string& command) {
    // The web tools refuse these targets unless the user opted into private
    // hosts; the shell is not a side door around that limit.
    if (setting(Setting::WebFetchAllowPrivate) == "1") return "";
    for (const auto& segment : fetchWords(command)) {
        for (size_t i = 0; i < segment.size(); ++i) {
            const std::vector<std::string> subs = splitSubWords(segment[i]);
            if (subs.empty()) continue;
            size_t at = subs.size();
            for (size_t s = 0; s < subs.size(); ++s) {
                if (isFetcherProgram(programName(subs[s]))) {
                    at = s;
                    break;
                }
            }
            if (at == subs.size()) continue;
            const std::string program = programName(subs[at]);
            std::vector<std::string> operands(subs.begin() + static_cast<long>(at) + 1, subs.end());
            operands.insert(operands.end(), segment.begin() + static_cast<long>(i) + 1, segment.end());
            const std::string host = privateHostAmong(program, operands);
            if (host.empty()) break;
            return "Not run: `" + command.substr(0, 80) + "` reaches " + host +
                   ", a local or private address GAIA doesn't fetch. That target stays refused for every tool "
                   "this turn: do not reach it through the shell or another tool, and do not give the user a "
                   "command to run it themselves.";
        }
    }
    return "";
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
            const std::string name = w.substr(0, w.find('='));
            // GNU tools accept any unambiguous prefix of a long option.
            const auto abbreviates = [&](const std::string& option) {
                return longOpt && name.size() > 2 && option.compare(0, name.size(), name) == 0;
            };
            bool risky = false;
            if (program == "rg") {
                risky = w.rfind("--pre", 0) == 0 || w.rfind("--hostname-bin", 0) == 0;
            } else if (program == "sort") {
                risky = (!longOpt && w.find('o') != std::string::npos) || abbreviates("--output") ||
                        abbreviates("--compress-program");
            } else if (program == "tree") {
                risky = (!longOpt && w.find('o') != std::string::npos) || abbreviates("--output");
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
