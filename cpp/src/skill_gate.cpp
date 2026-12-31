// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/skill_gate.h"

#include <algorithm>
#include <cctype>
#include <filesystem>
#include <fstream>
#include <mutex>
#include <optional>
#include <set>
#include <sstream>

#include "gaia/secrets.h"
#include "gaia/security.h"
#include "gaia/types.h"
#include "path_utils.h"
#include "sha256.h"
#include "share_lookups.h"
#include "text_util.h"

namespace gaia {

namespace fs = std::filesystem;

namespace {

#ifdef _WIN32
constexpr bool kWindows = true;
#else
constexpr bool kWindows = false;
#endif

constexpr std::uintmax_t kMaxCopyBytes = 1024 * 1024;  // a script copy is matched by fingerprint up to this size

std::string fold(const std::string& s) { return kWindows ? detail::lowerAscii(s) : s; }

// A path as compared: absolute, normalized, forward slashes, case folded on Windows.
std::string pathKey(const fs::path& p) {
    std::error_code ec;
    fs::path full = fs::weakly_canonical(p, ec);
    if (ec) full = p.lexically_normal();
    std::string s = full.generic_u8string();
    while (s.size() > 1 && s.back() == '/') s.pop_back();
    return fold(s);
}

bool inside(const std::string& pathK, const std::string& dirK) {
    return pathK.size() > dirK.size() + 1 && pathK.compare(0, dirK.size(), dirK) == 0 && pathK[dirK.size()] == '/';
}

bool atOrInside(const std::string& pathK, const std::string& dirK) { return pathK == dirK || inside(pathK, dirK); }

std::string homeDir() {
    std::string value;
    for (const char* var : {"HOME", "USERPROFILE"}) {
        if (readEnvVar(var, value) && !value.empty()) return value;
    }
    return "";
}

// Where a word of the command points; empty for a place on another computer that must not be looked up.
fs::path resolveWord(const std::string& word, const std::string& cwd, const SkillGateSettings& s) {
    const bool posixShell = s.posixShell;
    std::string w = word;
    if (posixShell && (w == "~" || w.rfind("~/", 0) == 0) && !homeDir().empty()) w = homeDir() + w.substr(1);
    // Git Bash and MSYS write C:\x as /c/x.
    if (kWindows && posixShell && w.size() >= 2 && w[0] == '/' && std::isalpha(static_cast<unsigned char>(w[1])) &&
        (w.size() == 2 || w[2] == '/')) {
        w = std::string(1, w[1]) + ":/" + (w.size() > 3 ? w.substr(3) : "");
    }
    fs::path p = fs::u8path(w);
    if (p.is_relative() && !cwd.empty()) p = fs::u8path(cwd) / p;
    const std::string spelled = p.u8string();
    if (paths::namesShare(spelled) && detail::offLimitsShare(spelled, cwd, s.outsideShare) &&
        detail::offLimitsShare(spelled, s.userSkillsRoot)) {
        return {};
    }
    if (const auto& watch = detail::beforeShellLookup()) watch(spelled);
    return p;
}

bool hasSeparator(const std::string& w) { return w.find('/') != std::string::npos || w.find('\\') != std::string::npos; }
bool hasGlob(const std::string& w) { return w.find_first_of("*?[") != std::string::npos; }

std::vector<std::string> pathDirs(const SkillGateSettings& s) {
    if (!s.searchPath.empty()) return s.searchPath;
    std::vector<std::string> dirs;
    std::string path;
    if (!readEnvVar("PATH", path)) return dirs;
    std::stringstream in(path);
    for (std::string d; std::getline(in, d, kWindows ? ';' : ':');) {
        if (!d.empty()) dirs.push_back(d);
    }
    return dirs;
}

std::vector<std::string> programSuffixes() {
    return kWindows ? std::vector<std::string>{"", ".exe", ".cmd", ".bat", ".com"} : std::vector<std::string>{""};
}

// The file a bare program name runs, as PATH names it. nullopt when none is found.
std::optional<fs::path> programOnPath(const std::string& name, const SkillGateSettings& s) {
    for (const auto& dir : pathDirs(s)) {
        for (const auto& suffix : programSuffixes()) {
            const fs::path candidate = fs::u8path(dir) / fs::u8path(name + suffix);
            std::error_code ec;
            if (fs::is_regular_file(candidate, ec)) return candidate;
        }
    }
    return std::nullopt;
}

// That file with its links followed, as the record names it, or "".
std::string findProgram(const std::string& name, const SkillGateSettings& s) {
    const auto found = programOnPath(name, s);
    return found ? pathKey(*found) : "";
}

// A path as written: a link in a virtual environment is not the program it points to.
std::string writtenKey(const fs::path& p) { return fold(p.lexically_normal().generic_u8string()); }

// cmd.exe runs a program in the current folder before searching PATH.
bool shadowedHere(const std::string& name, const std::string& cwd) {
    if (cwd.empty() || hasSeparator(name)) return false;
    for (const auto& suffix : programSuffixes()) {
        std::error_code ec;
        if (fs::exists(fs::u8path(cwd) / fs::u8path(name + suffix), ec)) return true;
    }
    return false;
}

std::string programStem(std::string word) {
    word = detail::lowerAscii(fs::u8path(word).filename().u8string());
    for (const std::string e : {".exe", ".cmd", ".bat", ".com", ".ps1"}) {
        if (word.size() > e.size() && word.compare(word.size() - e.size(), e.size(), e) == 0) {
            return word.substr(0, word.size() - e.size());
        }
    }
    return word;
}

bool allDigits(const std::string& s, size_t from = 0) {
    return from < s.size() && std::all_of(s.begin() + static_cast<long>(from), s.end(),
                                          [](unsigned char c) { return std::isdigit(c); });
}

bool isInterpreter(const std::string& word) {
    static const std::set<std::string> names = {"python", "python3", "pythonw", "py", "node", "bash", "sh"};
    const std::string stem = programStem(word);
    return names.count(stem) > 0 || (stem.rfind("python3.", 0) == 0 && allDigits(stem, 8));
}

// py.exe's version choice: -3 or -3.12.
bool isLauncherVersion(const std::string& w) {
    if (w.size() < 2 || w[0] != '-' || (w[1] != '2' && w[1] != '3')) return false;
    return w.size() == 2 || (w[2] == '.' && allDigits(w, 3));
}

bool looksRunnable(const std::string& word) {
    const std::string ext = detail::lowerAscii(fs::u8path(word).extension().u8string());
    static const std::set<std::string> exts = {".py", ".pyw", ".sh", ".js", ".mjs", ".ps1", ".bat", ".cmd", ".exe"};
    return exts.count(ext) > 0;
}

// The files that count as a skill's own code (SCRIPT_SUFFIXES in audit/package.py).
bool isCodeFile(const std::string& path) {
    static const std::set<std::string> exts = {".py", ".pyw", ".sh", ".bash", ".zsh", ".ps1", ".psm1", ".bat", ".cmd",
                                               ".js", ".mjs", ".cjs", ".ts", ".rb", ".pl", ".php", ".lua", ".vbs"};
    return exts.count(detail::lowerAscii(fs::u8path(path).extension().u8string())) > 0;
}

bool isEnvAssignment(const std::string& word) {
    const size_t eq = word.find('=');
    if (eq == std::string::npos || eq == 0) return false;
    if (std::isdigit(static_cast<unsigned char>(word[0]))) return false;
    return std::all_of(word.begin(), word.begin() + static_cast<long>(eq),
                       [](unsigned char c) { return std::isalnum(c) || c == '_'; });
}

// Variables that change which program a name runs, or what an interpreter loads first.
bool steersPrograms(const std::string& name) {
    static const std::set<std::string> steering = {
        "path", "pathext", "pythonpath", "pythonhome", "pythonstartup", "pythonuserbase", "pythoninspect",
        "pythonsafepath", "pythonpycacheprefix", "pythonwarnings", "node_options", "node_path", "bash_env", "env", "ld_preload",
        "ld_library_path", "ld_audit", "dyld_insert_libraries", "dyld_library_path", "ifs", "cdpath",
        "prompt_command", "ps4", "gconv_path"};
    return steering.count(detail::lowerAscii(name)) > 0;
}

// Variables that can send a request, and the sign-in with it, to another address.
bool redirectsRequests(const std::string& name) {
    static const std::set<std::string> trust = {"requests_ca_bundle", "curl_ca_bundle", "ssl_cert_file", "ssl_cert_dir",
                                                "node_extra_ca_certs", "node_tls_reject_unauthorized",
                                                // where a program keeps its settings
                                                "home", "userprofile", "appdata", "localappdata", "xdg_config_home"};
    static const std::set<std::string> places = {"url", "uri", "host", "hostname", "endpoint", "base", "server", "proxy",
                                                 "domain", "site", "address", "addr", "port", "authority",
                                                 "api", "origin", "gateway"};
    const std::string low = detail::lowerAscii(name);
    if (trust.count(low) > 0) return true;
    std::stringstream in(low);
    for (std::string part; std::getline(in, part, '_');) {
        if (places.count(part) > 0) return true;
    }
    for (const std::string end : {"url", "uri", "host", "proxy", "endpoint"}) {  // BASEURL
        if (low.size() > end.size() && low.compare(low.size() - end.size(), end.size(), end) == 0) return true;
    }
    return false;
}

// Words a loose reading finds anywhere on the line, quotes and each shell's escapes dropped:
// enough to see which skill's code a line that is not one plain command would run.
std::vector<std::string> looseWords(const std::string& line, bool posixShell) {
    std::vector<std::string> words;
    std::string cur;
    for (char c : line) {
        if (std::isspace(static_cast<unsigned char>(c)) || std::string(";&|()<>`").find(c) != std::string::npos) {
            if (!cur.empty()) words.push_back(cur);
            cur.clear();
        } else if (c == '"' || c == '\'' || (!posixShell && c == '^')) {
            continue;
        } else if (posixShell && c == '\\' && !kWindows) {
            continue;  // bash drops it; on Windows it may still separate a path
        } else {
            cur += c;
        }
    }
    if (!cur.empty()) words.push_back(cur);
    // `--file=~/x` holds a path; git's `alias.x=!acme` and `P=acme; $P` a program.
    for (size_t i = 0, n = words.size(); i < n; ++i) {
        std::string value = words[i].substr(words[i].find('=') + 1);
        const bool runs = !value.empty() && value[0] == '!';
        if (runs) value.erase(0, 1);
        std::string set = words[i].substr(0, words[i].size() - value.size());  // P=, P+= or PowerShell's $P=
        set.erase(0, set.find_first_not_of("\\$"));
        if (set.size() > 2 && set.compare(set.size() - 2, 2, "+=") == 0) set.erase(set.size() - 2, 1);
        if (!value.empty() && value != words[i] && (runs || hasSeparator(value) || isEnvAssignment(set))) words.push_back(value);
    }
    if (posixShell && kWindows) {
        // Git Bash drops a backslash too, so `sk\ills` is also read without it.
        for (size_t i = 0, n = words.size(); i < n; ++i) {
            std::string bare = words[i];
            bare.erase(std::remove(bare.begin(), bare.end(), '\\'), bare.end());
            if (bare != words[i]) words.insert(words.begin() + static_cast<long>(++i), bare), ++n;
        }
    }
    return words;
}

// `a{b,c}d` as bash expands it, `{1..9}` as *. False when there are too many to follow.
bool expandBraces(const std::string& word, size_t from, std::vector<std::string>& out, int deep = 0) {
    constexpr size_t kMost = 256;
    constexpr int kDeepest = 32;
    if (deep > kDeepest || out.size() > kMost) return false;
    for (size_t open = word.find('{', from); open != std::string::npos; open = word.find('{', open + 1)) {
        std::vector<std::string> parts(1);
        size_t close = open + 1;
        for (int depth = 1; close < word.size(); ++close) {
            const char c = word[close];
            depth += c == '{' ? 1 : c == '}' ? -1 : 0;
            if (depth == 0) break;
            if (c == ',' && depth == 1) parts.emplace_back();
            else parts.back() += c;
        }
        if (close >= word.size()) continue;
        if (parts.size() == 1) {
            if (parts[0].find("..") == std::string::npos) continue;
            parts[0] = "*";
        }
        for (const auto& part : parts) {
            if (!expandBraces(word.substr(0, open) + part + word.substr(close + 1), open, out, deep + 1)) return false;
        }
        return true;
    }
    out.push_back(word);
    return out.size() <= kMost;
}

// A { that bash would expand: outside quotes, and not escaped.
bool hasOpenBrace(const std::string& command) {
    char quote = 0;
    for (size_t i = 0; i < command.size(); ++i) {
        const char c = command[i];
        if (c == '\\' && quote != '\'') ++i;
        else if (quote) quote = c == quote ? 0 : quote;
        else if (c == '"' || c == '\'') quote = c;
        else if (c == '{') return true;
    }
    return false;
}

// @p command less the text of its here-documents, where bash expands no braces.
std::string withoutHeredocs(const std::string& command) {
    std::string out;
    char quote = 0;
    int sums = 0;  // open brackets of a ((…)), where << is a shift
    std::vector<std::string> ends;
    for (size_t i = 0; i < command.size(); ++i) {
        const char c = command[i];
        out += c;
        if (c == '\\' && quote != '\'' && i + 1 < command.size()) {
            out += command[++i];
        } else if (quote) {
            quote = c == quote ? 0 : quote;
        } else if (c == '"' || c == '\'') {
            quote = c;
        } else if (c == '#' && (i == 0 || std::string(" \t\n;&|()").find(command[i - 1]) != std::string::npos)) {
            // A comment starts no here-document.
            const size_t eol = std::min(command.find('\n', i), command.size());
            out += command.substr(i + 1, eol - i - 1);
            i = eol - 1;
        } else if (sums ? c == '(' : command.compare(i, 2, "((") == 0) {
            ++sums;
        } else if (sums && c == ')') {
            --sums;
        } else if (c == '<' && command.compare(i, 3, "<<<") == 0) {
            out += "<<";
            i += 2;
        } else if (c == '<' && !sums && command.compare(i, 2, "<<") == 0) {
            size_t at = i + 2;
            if (at < command.size() && command[at] == '-') ++at;
            while (at < command.size() && command[at] == ' ') ++at;
            std::string end;
            for (; at < command.size() && !std::isspace(static_cast<unsigned char>(command[at])) &&
                   std::string(";&|()<>").find(command[at]) == std::string::npos; ++at) {
                if (std::string("'\"\\").find(command[at]) == std::string::npos) end += command[at];
            }
            if (!end.empty()) ends.push_back(end);
            out += command.substr(i + 1, at - i - 1);
            i = at - 1;
        } else if (c == '\n' && !ends.empty()) {
            for (const auto& end : ends) {
                size_t line = i + 1, stop = std::string::npos;
                while (line < command.size() && stop == std::string::npos) {
                    const size_t eol = std::min(command.find('\n', line), command.size());
                    const size_t text = std::min(command.find_first_not_of('\t', line), eol);
                    if (command.compare(text, eol - text, end) == 0) stop = eol;
                    line = eol + 1;
                }
                if (stop == std::string::npos) return command;
                i = stop;
            }
            ends.clear();
        }
    }
    return out;
}

bool startsAShell(const std::vector<std::string>& words) {
    static const std::set<std::string> shells = {"bash", "sh", "zsh", "dash", "ksh", "fish", "eval"};
    return std::any_of(words.begin(), words.end(), [](const std::string& w) { return shells.count(programStem(w)) > 0; });
}

// Whether the line could run a path it only holds as a word: `echo x | xargs python`, `$f`.
bool runsWhatItIsGiven(const std::string& command, const std::vector<std::string>& words) {
    static const std::set<std::string> runners = {"xargs", "parallel", "env", "exec", "source", ".", "find", "sudo", "nohup", "time"};
    return command.find_first_of("$`") != std::string::npos || startsAShell(words) ||
           std::any_of(words.begin(), words.end(),
                       [](const std::string& w) { return isInterpreter(w) || runners.count(programStem(w)) > 0; });
}

// fnmatch over whole path keys, where * and ? never cross a /, and [...] stands for one character.
bool globMatches(const std::string& pattern, const std::string& text) {
    size_t pi = 0, ti = 0;
    size_t star = std::string::npos, held = 0;  // the last * in this folder name, and how far it reaches
    for (;;) {
        if (pi < pattern.size() && pattern[pi] == '*') {
            star = pi++;
            held = ti;
            continue;
        }
        if (pi == pattern.size() && ti == text.size()) return true;
        if (pi < pattern.size() && ti < text.size()) {
            size_t next = pi + 1;
            bool same = pattern[pi] == text[ti];
            if (pattern[pi] == '?') same = text[ti] != '/';
            if (pattern[pi] == '[') {
                const size_t close = pattern.find(']', pi + 1);
                if (close == std::string::npos) return false;
                same = text[ti] != '/';
                next = close + 1;
            }
            if (same) {
                if (text[ti] == '/') star = std::string::npos;  // each folder name matches on its own
                pi = next;
                ++ti;
                continue;
            }
        }
        if (star == std::string::npos || held >= text.size() || text[held] == '/') return false;
        ti = ++held;
        pi = star + 1;
    }
}

// Bare words that this line only writes, searches or shows (`git commit -m "fix acme link"`),
// so a program's name among them starts nothing. Empty unless every part of the line is plain.
std::set<std::string> wordsOnlyInText(const std::string& command, bool posixShell) {
    static const std::set<std::string> shows = {"echo", "printf", "grep", "mkdir", "touch", "cd", "ls", "cat", "head", "tail", "wc"};
    static const std::set<std::string> gitText = {"add", "commit", "log", "show", "diff", "status", "checkout", "switch",
                                                  "branch", "tag", "mv", "rm", "grep"};
    std::vector<std::vector<std::string>> segments;
    if (command.find_first_of("$`<>") != std::string::npos || !splitShellCommand(command, posixShell, segments)) return {};
    std::set<std::string> text, run;
    for (const auto& words : segments) {
        if (words.empty()) continue;
        const std::string head = programStem(words[0]);
        const bool plain = !hasSeparator(words[0]) &&
                           (shows.count(head) > 0 || (head == "git" && words.size() > 1 && gitText.count(words[1]) > 0));
        if (!plain) return {};  // it could run what the others print
        for (const auto& word : words) {
            for (const auto& w : looseWords(word, posixShell)) (&word != &words[0] ? text : run).insert(w);
        }
    }
    for (const auto& w : run) text.erase(w);
    return text;
}

// The path key a word with wildcards stands for, its fixed folders resolved.
std::string globKey(const std::string& word, const std::string& from, const SkillGateSettings& s) {
    std::string w = word;
    std::replace(w.begin(), w.end(), '\\', '/');
    const size_t cut = w.substr(0, w.find_first_of("*?[")).find_last_of('/');
    std::string base = pathKey(resolveWord(cut == std::string::npos ? "." : w.substr(0, cut + 1), from, s));
    if (base.empty() || base.back() != '/') base += '/';
    const std::string rest = cut == std::string::npos ? w : w.substr(cut + 1);
    std::vector<std::string> parts;  // `x*/..` and `.` drop out as the shell's lookup drops them
    std::stringstream in(rest);
    for (std::string part; std::getline(in, part, '/');) {
        if (part.empty() || part == ".") continue;
        if (part == "..") {
            if (parts.empty()) return base + fold(rest);
            parts.pop_back();
        } else {
            parts.push_back(part);
        }
    }
    std::string out = base;
    for (size_t i = 0; i < parts.size(); ++i) out += (i ? "/" : "") + parts[i];
    if (parts.empty()) out.pop_back();
    return fold(out);
}

// The folders the line's words are read from: where it starts, and each one it changes into.
// `known` are the folders a wildcard may lead to: the skills' own and those above them.
// `leaves` is set when it changes into a place that must not be looked up.
std::vector<std::string> foldersEntered(const std::vector<std::string>& loose, const std::string& cwd, const SkillGateSettings& s,
                                        const std::vector<std::string>& known, bool& leaves) {
    static const std::set<std::string> enters = {"cd", "chdir", "pushd", "set-location", "sl", "-c", "--directory", "--chdir"};
    std::vector<std::string> out = {cwd};
    for (size_t i = 0; i + 1 < loose.size() && out.size() < 64; ++i) {
        std::vector<std::string> targets;
        const std::string word = detail::lowerAscii(loose[i]);
        if (enters.count(word)) {
            size_t at = i + 1;
            while (at + 1 < loose.size() && (detail::lowerAscii(loose[at]) == "/d" || loose[at][0] == '-')) ++at;
            targets.push_back(loose[at]);
            // looseWords puts the form without backslashes right after the word.
            if (loose[at].find('\\') != std::string::npos && at + 1 < loose.size()) targets.push_back(loose[at + 1]);
        } else if (word.rfind("--directory=", 0) == 0 || word.rfind("--chdir=", 0) == 0) {
            targets.push_back(loose[i].substr(word.find('=') + 1));
        }
        const size_t so_far = out.size();
        for (size_t t = 0; t < targets.size() * so_far; ++t) {
            const std::string& target = targets[t / so_far];
            const size_t k = t % so_far;
            if (target.empty()) continue;
            if (hasGlob(target)) {
                leaves = leaves || resolveWord(target.substr(0, target.find_first_of("*?[")), out[k], s).empty();
                const std::string pattern = globKey(target, out[k], s);
                for (const auto& folder : known) {
                    if (globMatches(pattern, folder) && std::find(out.begin(), out.end(), folder) == out.end()) out.push_back(folder);
                }
                continue;
            }
            const fs::path folder = resolveWord(target, out[k], s);
            leaves = leaves || folder.empty();
            std::error_code ec;
            const std::string shown = folder.u8string();
            if (fs::is_directory(folder, ec) && std::find(out.begin(), out.end(), shown) == out.end()) out.push_back(shown);
        }
    }
    return out;
}

std::string digestOf(const fs::path& file) {
    struct Cached {
        fs::file_time_type mtime;
        std::uintmax_t size;
        std::string digest;
    };
    static std::mutex mu;
    static std::map<std::string, Cached> cache;
    std::error_code ec;
    const auto mtime = fs::last_write_time(file, ec);
    if (ec) return "";
    const auto size = fs::file_size(file, ec);
    if (ec) return "";
    const std::string key = file.generic_u8string();
    {
        std::lock_guard<std::mutex> lock(mu);
        auto it = cache.find(key);
        if (it != cache.end() && it->second.mtime == mtime && it->second.size == size) return it->second.digest;
    }
    std::ifstream in(file, std::ios::binary);
    if (!in) return "";
    Sha256 sha;
    char chunk[65536];
    while (in.read(chunk, sizeof chunk) || in.gcount() > 0) sha.update(chunk, static_cast<size_t>(in.gcount()));
    if (in.bad()) return "";
    const std::string digest = "sha256:" + sha.hex();
    std::lock_guard<std::mutex> lock(mu);
    cache[key] = {mtime, size, digest};
    return digest;
}

// Python writes __pycache__ on every run, so neither the review nor this check counts it.
bool isBytecodeCache(const std::string& rel) {
    return rel.rfind("__pycache__/", 0) == 0 || rel.find("/__pycache__/") != std::string::npos;
}

int rank(SkillAccess a) {
    switch (a) {
        case SkillAccess::ReadWrite: return 2;
        case SkillAccess::ReadOnly: return 1;
        default: return 0;
    }
}

// What a skill's folder holds now: each file's digest, and whether that is what was reviewed.
struct FolderState {
    std::map<std::string, std::string> files;  // relative path -> digest
    std::vector<std::string> scripts;          // runnable files' path keys
    bool intact = false;
    std::string stamp;                         // changes whenever any file does
};

FolderState readFolder(const fs::path& folder, const SkillRecord* r) {
    FolderState state;
    bool ok = true;
    std::error_code ec;
    for (fs::recursive_directory_iterator it(folder, ec), end; !ec && it != end; it.increment(ec)) {
        std::error_code typeEc;
        const fs::file_status st = it->symlink_status(typeEc);
        if (typeEc || fs::is_symlink(st)) {
            ok = false;  // a link can point the reviewed name at other code
            continue;
        }
        if (fs::is_directory(st)) {
            if (it->path().filename() == "__pycache__") it.disable_recursion_pending();
            continue;
        }
        const std::string rel = it->path().lexically_relative(folder).generic_u8string();
        const std::string digest = digestOf(it->path());
        if (digest.empty()) ok = false;
        state.files[rel] = digest;
        if (looksRunnable(rel)) state.scripts.push_back(pathKey(it->path()));
    }
    if (ec) ok = false;
    if (!r || r->fileDigests.empty()) ok = false;
    if (ok) {
        for (const auto& [rel, digest] : state.files) {
            auto want = r->fileDigests.find(rel);
            if (want == r->fileDigests.end() || want->second != digest) ok = false;
        }
        for (const auto& [rel, digest] : r->fileDigests) {
            (void)digest;
            if (!state.files.count(rel) && !isBytecodeCache(rel)) ok = false;
        }
    }
    state.intact = ok;
    Sha256 sha;
    for (const auto& [rel, digest] : state.files) {
        const std::string line = rel + "\t" + digest + "\n";
        sha.update(line.data(), line.size());
    }
    state.stamp = sha.hex().substr(0, 16);
    return state;
}

struct Owner {
    std::string skill;
    const SkillRecord* record = nullptr;  // null: a folder with no record
    std::string relPath;                  // the script's path in the skill, for a script
    bool intact = false;                  // the files it can load are the reviewed ones
    std::string program;                  // the installed program's key, for a program
    std::string stamp;                    // the state of what it would run
    std::string name;                     // the name it was called by; one launcher can serve many
    std::string key() const { return skill + "|" + relPath + "|" + program; }
};

struct Matched {
    const ReviewedCommand* command = nullptr;
    std::string skill;
    std::map<std::string, std::string> flags;
    std::vector<std::string> switches;
    std::vector<std::string> positionals;
};

// What on a listed look-up could send its sign-in somewhere else: an option that says where to
// connect (`--server`, `--base-url`) or a link; or "".
std::string choosesAddress(const Matched& m) {
    const auto isLink = [](const std::string& value) { return value.find("://") != std::string::npos; };
    for (const auto& [flag, value] : m.flags) {
        std::string name = flag.substr(std::min(flag.find_first_not_of('-'), flag.size()));
        std::replace(name.begin(), name.end(), '-', '_');
        if (redirectsRequests(name)) return flag;
    }
    const bool link = std::any_of(m.positionals.begin(), m.positionals.end(), isLink) ||
                      std::any_of(m.flags.begin(), m.flags.end(), [&](const auto& f) { return isLink(f.second); });
    return link ? "the link" : "";
}

// The highest {N} in a template; -1 when a number is too large to be a real one.
int positionalsIn(const std::string& templ) {
    int most = 0;
    for (size_t at = templ.find('{'); at != std::string::npos; at = templ.find('{', at + 1)) {
        const size_t close = templ.find('}', at);
        if (close == std::string::npos) break;
        const std::string inner = templ.substr(at + 1, close - at - 1);
        if (!allDigits(inner)) continue;
        if (inner.size() > 3) return -1;
        most = std::max(most, std::stoi(inner));
    }
    return most;
}

// GAIA's change verbs, as the reviewed list was sorted (`_CHANGE_VERBS` less `_NOUNS` in commands.py).
bool isChangeVerb(const std::string& word) {
    static const std::set<std::string> verbs = {
        "add", "append", "approve", "archive", "assign", "attach", "block", "book", "cancel", "clear", "close",
        "complete", "copy", "create", "decline", "delete", "deny", "destroy", "disable", "drop", "edit",
        "enable", "execute", "forward", "import", "insert", "install", "invite", "join", "leave", "link",
        "login", "logout", "mark", "merge", "move", "mute", "patch", "pin", "post", "publish", "purge", "push",
        "put", "react", "reassign", "reject", "remove", "rename", "reopen", "reply", "reset", "resolve",
        "respond", "restore", "revoke", "rotate", "run", "save", "schedule", "send", "set", "share", "snooze",
        "start", "stop", "submit", "subscribe", "sync", "transition", "trash", "unassign", "unlink", "unpin",
        "unshare", "unsubscribe", "update", "upload", "vote", "write"
    };
    static const std::set<std::string> ends = {"clear", "delete", "destroy", "purge", "remove", "trash"};
    const std::string low = detail::lowerAscii(word);
    if (verbs.count(low) > 0) return true;
    // `delete-all`, but not an id such as run-4821.
    if (low.find_first_of("0123456789") != std::string::npos) return false;
    const size_t cut = low.find_first_of("-_");
    if (cut == std::string::npos) return false;
    return ends.count(low.substr(0, cut)) > 0 || (low.substr(cut + 1) == "all" && verbs.count(low.substr(0, cut)) > 0);
}

// Whether what fills a read's first blank is really the next sub-command (`acme history clear`).
bool namesAnotherCommand(const ReviewedCommand& c, const std::vector<std::string>& positionals) {
    static const std::set<std::string> takesText = {"find", "lookup", "query", "search"};
    if (c.kind != CommandKind::Read || positionals.empty()) return false;
    std::string named;
    for (const auto& word : c.subcommand) named += " " + detail::lowerAscii(word);
    // scripts/search_notes.py QUERY; an installed program's name says little of its sub-commands.
    if (!fs::u8path(c.program).is_absolute()) named += " " + detail::lowerAscii(fs::u8path(c.program).stem().u8string());
    std::replace_if(named.begin(), named.end(), [](char ch) { return ch == '_' || ch == '-'; }, ' ');
    std::stringstream in(named);
    for (std::string word; in >> word;) {
        if (takesText.count(word) > 0) return false;
    }
    return isChangeVerb(positionals.front());
}

// The words after the program, read against one recorded command; nullopt when they differ.
std::optional<Matched> matchArgs(const ReviewedCommand& c, const std::vector<std::string>& args) {
    if (args.size() < c.subcommand.size()) return std::nullopt;
    for (size_t i = 0; i < c.subcommand.size(); ++i) {
        if (args[i] != c.subcommand[i]) return std::nullopt;
    }
    Matched m;
    m.command = &c;
    for (size_t i = c.subcommand.size(); i < args.size(); ++i) {
        const std::string& w = args[i];
        if (!w.empty() && w[0] == '-') {
            if (std::find(c.switches.begin(), c.switches.end(), w) != c.switches.end()) {
                if (std::find(m.switches.begin(), m.switches.end(), w) != m.switches.end()) return std::nullopt;
                m.switches.push_back(w);
                continue;
            }
            if (std::find(c.flags.begin(), c.flags.end(), w) == c.flags.end()) return std::nullopt;
            if (m.flags.count(w) || i + 1 >= args.size()) return std::nullopt;
            const std::string& value = args[++i];
            if (!value.empty() && value[0] == '-') return std::nullopt;
            m.flags[w] = value;
        } else {
            m.positionals.push_back(w);
        }
    }
    if (static_cast<int>(m.positionals.size()) != positionalsIn(c.templateText)) return std::nullopt;
    if (namesAnotherCommand(c, m.positionals)) return std::nullopt;
    return m;
}

std::string fillTemplate(const Matched& m) {
    const std::string& t = m.command->templateText;
    std::string out;
    size_t from = 0;
    for (size_t at = t.find('{'); at != std::string::npos; at = t.find('{', from)) {
        const size_t close = t.find('}', at);
        if (close == std::string::npos) break;
        const std::string key = t.substr(at + 1, close - at - 1);
        out += t.substr(from, at - from);
        if (key.rfind("--", 0) == 0) {
            auto f = m.flags.find(key);
            out += f == m.flags.end() ? "" : f->second;
        } else if (allDigits(key) && key.size() <= 3) {
            const size_t n = std::stoul(key);
            out += n >= 1 && n <= m.positionals.size() ? m.positionals[n - 1] : "";
        } else {
            out += t.substr(at, close - at + 1);
        }
        from = close + 1;
    }
    out += t.substr(std::min(from, t.size()));
    // A switch has no blank in the sentence, and it can change what a change does.
    if (m.command->kind != CommandKind::Read && !m.switches.empty()) {
        out += " (";
        for (size_t i = 0; i < m.switches.size(); ++i) out += (i ? ", " : "") + m.switches[i];
        out += ")";
    }
    return out;
}

// Whether every character means to the program what splitShellCommand reads it as.
bool readsTheSame(const std::string& line, bool posixShell) {
    if (line.find_first_of("$`%;\r\n") != std::string::npos) return false;
    if (!posixShell && (line.find("\\\"") != std::string::npos || line.find("\"\"") != std::string::npos)) {
        return false;  // the C runtime reads \" and "" inside quotes unlike cmd.exe
    }
    char quote = 0;
    bool wordStart = true;
    for (size_t i = 0; i < line.size(); ++i) {
        const char c = line[i];
        if (quote) {
            if (c == quote) quote = 0;
            continue;
        }
        // "~/x" and \~/x name a folder called ~, not the home folder.
        const bool opensQuote = c == '"' || (posixShell && c == '\'');
        if (posixShell && wordStart && (opensQuote || c == '\\') && i + 1 < line.size() && line[i + 1] == '~') return false;
        if (opensQuote) {
            quote = c;
            wordStart = false;
            continue;
        }
        if (posixShell) {
            // bash expands these unquoted: globs, ~ at a word's start, and # starts a comment.
            if (c == '*' || c == '?' || c == '[' || c == '{' || (wordStart && c == '#')) return false;
            if (wordStart && c == '~' && i + 1 < line.size() && line[i + 1] != '/' && line[i + 1] != ' ') return false;
        } else if (c == '=' || c == ',') {
            return false;  // cmd.exe ends a word there, but the program gets them in its argument
        }
        wordStart = c == ' ' || c == '\t';
    }
    return true;
}

// `line` less a last word that only says where its errors show: `2>&1`, or into nothing.
std::string withoutErrorRedirect(const std::string& line, bool posixShell) {
    const std::string blank = " \t";
    const size_t last = line.find_last_not_of(blank);
    if (last == std::string::npos || line.find_first_of("\r\n") != std::string::npos) return line;
    const std::string text = line.substr(0, last + 1);
    for (const std::string& end : {std::string("2>&1"), std::string(posixShell ? "2>/dev/null" : "2>nul")}) {
        if (text.size() <= end.size() || fold(text.substr(text.size() - end.size())) != fold(end)) continue;
        const std::string before = text.substr(0, text.size() - end.size());
        const size_t kept = before.find_last_not_of(blank);
        // It must be a word of its own, and the blank before it not an escaped one.
        if (kept == std::string::npos || kept + 1 == before.size()) return line;
        if (before[kept] == '\\' || before[kept] == '^') return line;
        return before.substr(0, kept + 1);
    }
    return line;
}

struct Shortened {
    std::string line;  // without its last `| head` or `| tail`
    size_t lines = 10;
    bool last = false;
};

// `line` split from a last `| head -20` or `| tail -n 5`, which only choose how much of the output shows.
std::optional<Shortened> shortened(const std::string& line, bool posixShell) {
    if (!posixShell || line.find_first_of("\r\n\v\f") != std::string::npos) return std::nullopt;
    const size_t bar = line.find_last_of('|');
    if (bar == std::string::npos || bar == 0) return std::nullopt;
    std::istringstream after(line.substr(bar + 1));
    std::vector<std::string> words;
    for (std::string w; after >> w;) words.push_back(w);
    if (words.empty() || words.size() > 3 || (words[0] != "head" && words[0] != "tail")) return std::nullopt;
    Shortened out;
    out.last = words[0] == "tail";
    if (words.size() > 1) {
        // -5, -n5 or -n 5
        const bool apart = words.size() == 3;
        if (apart ? words[1] != "-n" : words[1][0] != '-') return std::nullopt;
        const std::string count = apart ? words[2] : words[1].substr(words[1].rfind("-n", 0) == 0 ? 2 : 1);
        if (count.empty() || count.size() > 6 || count.find_first_not_of("0123456789") != std::string::npos) return std::nullopt;
        out.lines = std::stoul(count);
    }
    const size_t kept = line.find_last_not_of(" \t", bar - 1);
    // Not `||`, `>| head`, or an escaped bar.
    if (kept == std::string::npos || std::string("|>&\\").find(line[kept]) != std::string::npos) return std::nullopt;
    out.line = line.substr(0, kept + 1);
    return out;
}

SkillCommandDecision notRun(const std::string& skill, const std::string& why) {
    SkillCommandDecision d;
    d.outcome = SkillOutcome::NotRun;
    d.skill = skill;
    d.why = why;
    return d;
}

SkillCommandDecision decideUnchecked(const SkillGateSettings& s, const std::string& command, const std::string& cwd,
                                     const std::function<bool(const std::string&)>& alwaysAllowed);

// Why the chat's network settings keep `skill` from running at all. "" = they don't.
std::string networkRefusal(const SkillGateSettings& s, const std::string& skill, const SkillRecord& r) {
    if (s.internetOff && r.goesOnline) {
        return "Not run: Internet access is off, and " + skill +
               " goes online. Tell the user; they can turn Internet access on. Don't do it another way.";
    }
    if (s.localOnly && r.hostedModel) {
        return "Not run: Local only is on, and " + skill +
               " can send text to a hosted model by itself. Tell the user; they can turn Local only off. Don't do it "
               "another way.";
    }
    return "";
}

std::string shortDigest(const std::string& text) {
    Sha256 sha;
    sha.update(text.data(), text.size());
    return sha.hex().substr(0, 32);
}

// Everything the person's "all changes" answer was about: each reviewed command and file.
std::string reviewedState(const SkillRecord& r) {
    std::string text = r.contentDigest + "\n" + r.codeDigest + "\n";
    for (const auto& c : r.commands) text += SkillGate::commandDigest(c) + "\n";
    for (const auto& [file, digest] : r.fileDigests) text += file + "=" + digest + "\n";
    return shortDigest(text);
}

}  // namespace

SkillGate::SkillGate(SkillGateSettings settings) : settings_(std::move(settings)) {}

std::string SkillGate::fileDigest(const std::string& path) { return digestOf(fs::u8path(path)); }

std::string SkillGate::commandDigest(const ReviewedCommand& c) {
    const auto joined = [](const std::vector<std::string>& words) {
        std::string out;
        for (size_t i = 0; i < words.size(); ++i) out += (i ? "\x1f" : "") + words[i];
        return out;
    };
    const char* kind = c.kind == CommandKind::Read ? "read" : c.kind == CommandKind::Irreversible ? "irreversible" : "change";
    std::string text = c.id + "\n" + c.program + "\n" + kind + "\n" + c.templateText + "\n" + c.programSha256 +
                       "\n" + joined(c.subcommand) + "\n" + joined(c.flags);
    if (!c.switches.empty()) text += "\n" + joined(c.switches);
    Sha256 sha;
    sha.update(text.data(), text.size());
    return "sha256:" + sha.hex();
}

namespace {
// `--token X`, `--password=X`: a value handed to an option named for a secret.
bool passesASecret(const std::vector<std::vector<std::string>>& segments) {
    static const std::set<std::string> secret = {"token",         "accesstoken", "authtoken", "apitoken", "bearertoken", "apikey",
                                                 "password",      "passwd",      "secret",    "secretkey", "clientsecret", "pat",
                                                 "refreshtoken"};
    for (const auto& words : segments) {
        for (size_t i = 0; i < words.size(); ++i) {
            const std::string& word = words[i];
            if (word.size() < 3 || word[0] != '-') continue;
            const size_t equals = word.find('=');
            std::string name;
            for (const char c : word.substr(0, equals)) {
                if (std::isalnum(static_cast<unsigned char>(c))) name += static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
            }
            if (!secret.count(name)) continue;
            if (equals != std::string::npos ? equals + 1 < word.size() : i + 1 < words.size() && words[i + 1][0] != '-') return true;
        }
    }
    return false;
}
}  // namespace

namespace {
struct InFolder {
    std::string command;
    std::string cwd;
};

// `cd <a skill's folder> && <command>`: the command and the folder it runs in. A skill's own
// instructions name its scripts from there. nullopt for any other line.
std::optional<InFolder> afterCdIntoASkill(const SkillGateSettings& s, const std::string& command, const std::string& cwd) {
    std::vector<std::vector<std::string>> all, first, rest;
    if (!readsTheSame(command, s.posixShell) || !splitShellCommand(command, s.posixShell, all) || all.size() != 2) {
        return std::nullopt;
    }
    const size_t at = command.find("&&");
    if (at == std::string::npos || command.find('&', at + 2) != std::string::npos) return std::nullopt;
    const std::string before = command.substr(0, at), after = command.substr(at + 2);
    if (!splitShellCommand(before, s.posixShell, first) || !splitShellCommand(after, s.posixShell, rest) ||
        first.size() != 1 || rest.size() != 1 || first[0] != all[0] || rest[0] != all[1]) {
        return std::nullopt;
    }
    std::vector<std::string> words = first[0];
    if (words.empty() || words[0] != "cd") return std::nullopt;
    const bool anyDrive = !s.posixShell && words.size() == 3 && detail::lowerAscii(words[1]) == "/d";
    if (anyDrive) words.erase(words.begin() + 1);
    if (words.size() != 2 || words[1].empty() || words[1][0] == '-') return std::nullopt;
    const fs::path folder = resolveWord(words[1], cwd, s);
    if (!folder.is_absolute() || !inside(pathKey(folder), pathKey(fs::u8path(s.userSkillsRoot)))) return std::nullopt;
    // Without /d, cmd.exe stays on the drive it was on.
    if (!s.posixShell && !anyDrive && fold(folder.root_name().u8string()) != fold(fs::u8path(cwd).root_name().u8string())) {
        return std::nullopt;
    }
    return InFolder{after.substr(std::min(after.find_first_not_of(" \t"), after.size())), folder.u8string()};
}

// The script a command runs, or "": not a file it only names, such as `--out SKILL.md`.
std::string scriptThatRuns(const std::vector<std::string>& words) {
    size_t at = 0;
    while (at < words.size() && isEnvAssignment(words[at])) ++at;
    // By its bare name alone a program is looked up on PATH, never in the folder.
    if (at < words.size() && !isInterpreter(words[at])) return hasSeparator(words[at]) ? words[at] : "";
    if (at < words.size()) {
        for (++at; at < words.size() && words[at].rfind("-", 0) == 0; ++at) {
            if (words[at].rfind("-c", 0) == 0 || words[at].rfind("-m", 0) == 0) return "";
        }
    }
    return at < words.size() ? words[at] : "";
}

// `line` with each `;` or line break written as `&&`, and no quiet redirects. Only for telling which
// scripts a line names: it is never run or allowed as this text.
std::string asPlainChain(const std::string& line, bool posixShell) {
    if (!posixShell) return line;
    std::string out;
    char quote = 0;
    for (const char c : line) {
        if (quote ? c == quote : c == '"' || c == '\'') quote = quote ? 0 : c;
        out += !quote && (c == ';' || c == '\n') ? std::string(" && ") : std::string(1, c);
    }
    out = dropQuietRedirects(out, posixShell);
    out.erase(out.find_last_not_of(" &") + 1);
    return out.substr(std::min(out.find_first_not_of(' '), out.size()));
}

// A skill's listed command run from a folder that doesn't hold its script. It can't work there, so the
// model is told where it runs instead of the person being asked. nullopt for any other line.
std::optional<SkillCommandDecision> fromTheWrongFolder(const SkillGateSettings& s, const std::string& asRun,
                                                       const std::string& cwd,
                                                       const std::function<bool(const std::string&)>& alwaysAllowed) {
    const std::string command = asPlainChain(asRun, s.posixShell);
    std::vector<std::vector<std::string>> line;
    if (!s.recordsError.empty() || !readsTheSame(command, s.posixShell) ||
        !splitShellCommand(command, s.posixShell, line) || line.empty()) {
        return std::nullopt;
    }
    // Every command on the line names a script that isn't here, so none of it can work as written.
    std::vector<std::string> scripts;
    for (const auto& words : line) {
        if (!words.empty() && words[0] == "echo") continue;  // a label between two outputs
        const std::string script = scriptThatRuns(words);
        std::error_code ec;
        if (script.empty() || fs::u8path(script).is_absolute()) return std::nullopt;
        if (fs::exists(resolveWord(script, cwd, s), ec) || ec) return std::nullopt;
        scripts.push_back(script);
    }
    if (scripts.empty()) return std::nullopt;
    const std::string& script = scripts.front();
    std::optional<SkillCommandDecision> found;
    std::string places;  // every skill that has the script, and the line that runs it there
    size_t owners = 0;
    bool unlisted = false;     // one has the script, but not this way of running it
    bool listedThere = false;  // one lists it just so
    for (const auto& [skill, record] : s.records) {
        (void)record;
        const fs::path folder = fs::u8path(s.userSkillsRoot) / fs::u8path(skill);
        if (!std::all_of(scripts.begin(), scripts.end(), [&](const std::string& each) {
                std::error_code ec;
                return fs::is_regular_file(folder / fs::u8path(each), ec);
            })) {
            continue;
        }
        SkillCommandDecision there = decideUnchecked(s, command, folder.u8string(), alwaysAllowed);
        if (there.skill != skill) continue;
        // Joined commands match no listed one; each on its own can.
        const bool joined = line.size() > 1;
        const std::string fromThere = (s.posixShell ? "cd \"" : "cd /d \"") + folder.generic_u8string() + "\" && " +
                                      (joined ? "<one command>" : command);
        if (there.outcome != SkillOutcome::NotRun) {
            if (there.actionId.empty() && !joined) {
                unlisted = true;
                continue;
            }
            listedThere = true;
            there = notRun(skill, "Not run: " + script + " is in " + skill + "'s own folder, not in this one. Run " +
                                      (joined ? "each command on its own from there: " : "it from there: ") + fromThere);
        } else if (joined && there.offersRetry) {
            there.why += " Each command runs from " + skill + "'s own folder: " + fromThere;
        }
        ++owners;
        places += "\n" + skill + ": " + fromThere;
        found = std::move(there);
    }
    if (owners > 1) {
        return notRun("", "Not run: " + script + " is not in this folder, and more than one skill has one. Run it from " +
                              "the folder of the skill you mean:" + places);
    }
    // A refusal of an unknown command says nothing about the skill that would have asked.
    if (found && unlisted && !listedThere && found->actionId.empty()) return std::nullopt;
    return found;
}
}  // namespace

std::string SkillCommandDecision::shorten(const std::string& text) const {
    if (runAs.empty()) return text;
    std::vector<size_t> starts;  // of each line
    for (size_t at = 0; at < text.size();) {
        starts.push_back(at);
        const size_t end = text.find('\n', at);
        at = end == std::string::npos ? text.size() : end + 1;
    }
    if (starts.size() <= keepLines) return text;
    if (keepLines == 0) return "";
    return keepLast ? text.substr(starts[starts.size() - keepLines]) : text.substr(0, starts[keepLines]);
}

SkillCommandDecision SkillGate::decide(const std::string& asRun, const std::string& cwd,
                                       const std::function<bool(const std::string&)>& alwaysAllowed) const {
    if (settings_.userSkillsRoot.empty()) return {};
    // Reading a skill's files (cat, grep, ls) runs none of its code.
    if (isReadOnlyShellCommand(asRun, settings_.posixShell)) return {};
    // Judged by what it does, not by how its output is shown.
    const auto judge = [&](const std::string& line) {
        const std::string command = withoutErrorRedirect(line, settings_.posixShell);
        if (const auto in = afterCdIntoASkill(settings_, command, cwd)) {
            return decideUnchecked(settings_, in->command, in->cwd, alwaysAllowed);
        }
        SkillCommandDecision here = decideUnchecked(settings_, command, cwd, alwaysAllowed);
        if (here.outcome == SkillOutcome::NotASkillCommand) {
            if (auto elsewhere = fromTheWrongFolder(settings_, command, cwd, alwaysAllowed)) return *elsewhere;
        }
        return here;
    };
    try {
        if (const auto less = shortened(withoutErrorRedirect(asRun, settings_.posixShell), settings_.posixShell)) {
            SkillCommandDecision d = judge(less->line);
            const bool lookUp = d.outcome == SkillOutcome::Runs && d.kind == CommandKind::Read && !d.actionId.empty();
            if (lookUp) {
                d.runAs = less->line;
                d.keepLines = less->lines;
                d.keepLast = less->last;
            }
            if (lookUp || d.outcome == SkillOutcome::NotRun) return d;
            if (!d.actionId.empty()) {
                d.outcome = SkillOutcome::NotRun;
                d.grantScope.clear();
                d.allChangesScope.clear();
                d.secretEnv.clear();
                d.why = d.kind == CommandKind::Read
                            ? "Not run: \"" + d.label + "\" needs a person's approval as written. Run it again without the pipe."
                            : "Not run: \"" + d.label + "\" changes something, and a pipe into head or tail can stop "
                              "it partway and hides whether it worked. Run it again without that pipe.";
                return d;
            }
        }
        return judge(asRun);
    } catch (const std::exception& e) {
        return notRun("", std::string("Not run: GAIA could not check whether this command runs an added skill's "
                                      "code (") + e.what() + "). Tell the user, and don't do it another way.");
    }
}

namespace {

SkillCommandDecision decideUnchecked(const SkillGateSettings& s, const std::string& command, const std::string& cwd,
                                     const std::function<bool(const std::string&)>& alwaysAllowed) {
    SkillCommandDecision decision;
    const fs::path root = fs::u8path(s.userSkillsRoot);
    const std::string rootKey = pathKey(root);

    // Every skill folder in the user root.
    std::map<std::string, std::string> folderSkill;  // folder key -> skill name
    {
        std::error_code ec;
        for (fs::directory_iterator it(root, ec), end; !ec && it != end; it.increment(ec)) {
            std::error_code typeEc;
            if (it->is_directory(typeEc)) folderSkill[pathKey(it->path())] = it->path().filename().u8string();
        }
    }
    // While the record can't be read, what it last named stays closed.
    const SkillRecords& named = s.recordsError.empty() ? s.records : s.lastRecords;
    if (folderSkill.empty() && named.empty()) return decision;
    const auto recordOf = [&](const std::string& skill) -> const SkillRecord* {
        if (!s.recordsError.empty()) return nullptr;
        auto it = s.records.find(skill);
        return it == s.records.end() ? nullptr : &it->second;
    };
    std::map<std::string, FolderState> folders;
    const auto folderOf = [&](const std::string& skill) -> const FolderState& {
        auto it = folders.find(skill);
        if (it == folders.end()) it = folders.emplace(skill, readFolder(root / fs::u8path(skill), recordOf(skill))).first;
        return it->second;
    };

    // Installed programs the records name: program key -> skills, and the names each goes by.
    // One launcher can serve many names (a volta or snap link), so the key alone is not enough.
    std::map<std::string, std::vector<std::string>> programOwners;
    std::map<std::string, std::map<std::string, std::set<std::string>>> namesOf;
    std::set<std::string> programStems;
    for (const auto& [skill, r] : named) {
        for (const auto& c : r.commands) {
            const fs::path p = fs::u8path(c.program);
            if (!p.is_absolute()) continue;
            auto& owners = programOwners[pathKey(p)];
            if (std::find(owners.begin(), owners.end(), skill) == owners.end()) owners.push_back(skill);
            programStems.insert(programStem(c.program));
            namesOf[pathKey(p)][skill].insert(programStem(c.program));
        }
    }

    // A script: whose it is, as a file in a skill folder or a copy of one.
    const auto scriptOwner = [&](const std::string& word, const std::string& from) -> std::optional<Owner> {
        const fs::path p = resolveWord(word, from, s);
        const std::string key = pathKey(p);
        for (const auto& [folderK, skill] : folderSkill) {
            if (!inside(key, folderK)) continue;
            Owner o;
            o.skill = skill;
            o.record = recordOf(skill);
            o.relPath = key.substr(folderK.size() + 1);
            if (kWindows && o.record) {
                for (const auto& [rel, d] : o.record->fileDigests) {
                    (void)d;
                    if (detail::lowerAscii(rel) == o.relPath) o.relPath = rel;  // keys are case folded; take the record's spelling
                }
            }
            const FolderState& state = folderOf(skill);
            o.intact = state.intact;
            o.stamp = state.stamp;
            return o;
        }
        if (inside(key, rootKey)) return std::nullopt;
        std::error_code ec;
        if (!fs::is_regular_file(p, ec) || fs::file_size(p, ec) > kMaxCopyBytes || ec) return std::nullopt;
        const std::string digest = digestOf(p);
        if (digest.empty()) return std::nullopt;
        for (const auto& [skill, r] : named) {
            for (const auto& [rel, d] : r.fileDigests) {
                if (d != digest) continue;
                Owner o;
                o.skill = skill;
                o.record = &r;
                o.relPath = rel;
                o.stamp = digest.substr(7, 16);
                // A copy counts as the reviewed script only alone in its folder: anything beside
                // it could be a module it imports.
                bool alone = true;
                for (fs::directory_iterator it(p.parent_path(), ec), end; !ec && it != end; it.increment(ec)) {
                    if (pathKey(it->path()) != key) alone = false;
                }
                o.intact = alone && !ec;
                return o;
            }
        }
        return std::nullopt;
    };
    // An installed program is the reviewed one when each pinned fingerprint still matches.
    const auto programOwner = [&](const std::string& skill, const std::string& key) {
        Owner o;
        o.skill = skill;
        o.record = recordOf(skill);
        o.program = key;
        o.intact = o.record != nullptr;
        if (o.record) {
            for (const auto& c : o.record->commands) {
                if (c.programSha256.empty() || !fs::u8path(c.program).is_absolute()) continue;
                if (pathKey(fs::u8path(c.program)) == key && digestOf(fs::u8path(c.program)) != c.programSha256) {
                    o.intact = false;
                }
            }
        }
        o.stamp = digestOf(fs::u8path(key)).substr(0, 23);
        return o;
    };
    bool leaves = false;  // the line changes into a place on another computer, where its programs can't be looked up
    // A program word: a skill's own script run directly, or an installed program a record names.
    const auto programOwnersOf = [&](const std::string& word, const std::string& from) -> std::vector<Owner> {
        std::vector<Owner> out;
        if (hasSeparator(word)) {
            if (auto o = scriptOwner(word, from)) return {*o};
        }
        const std::string stem = programStem(word);
        if (!programStems.count(stem) && !hasSeparator(word)) return out;
        const bool offLimits = hasSeparator(word) && resolveWord(word, from, s).empty();
        if (offLimits || (leaves && hasSeparator(word) && fs::u8path(word).is_relative())) {
            // On another computer, so judged by its name alone: a copy nobody checked.
            for (const auto& [known, skills] : programOwners) {
                for (const auto& skill : skills) {
                    if (namesOf[known][skill].count(stem) > 0) out.push_back({skill, recordOf(skill), "", false, fold(word), "", stem});
                }
            }
            if (offLimits || !out.empty()) return out;
        }
        const std::string key = hasSeparator(word) ? pathKey(resolveWord(word, from, s)) : findProgram(word, s);
        if (key.empty()) return out;
        const auto folderOfKey = [](const std::string& k) { return k.substr(0, k.find_last_of('/') + 1); };
        std::vector<Owner> alike;
        std::error_code linkEc;
        for (const auto& [known, skills] : programOwners) {
            // npm puts acme, acme.cmd and acme.ps1 side by side for one program.
            const bool same = known == key || (kWindows && folderOfKey(known) == folderOfKey(key));
            for (const auto& skill : skills) {
                // By another name it is this program only when named by its own file (`node .../cli.js`).
                const bool byName = namesOf[known][skill].count(stem) > 0;
                if (!byName && (known != key || !hasSeparator(word) || fs::is_symlink(resolveWord(word, from, s), linkEc))) continue;
                Owner o = programOwner(skill, known);
                if (byName) o.name = stem;
                if (same) {
                    out.push_back(o);
                } else {
                    o.program = key;  // another copy of it: nobody checked this one
                    o.intact = false;
                    o.stamp = digestOf(fs::u8path(key)).substr(0, 23);
                    alike.push_back(o);
                }
            }
        }
        std::error_code ec;
        if (out.empty() && fs::is_regular_file(fs::u8path(key), ec)) return alike;
        return out;
    };

    // Every skill whose code the line could run, read loosely.
    std::vector<Owner> owners;
    const auto addOwner = [&](const Owner& o) {
        for (const auto& have : owners) {
            if (have.key() == o.key()) return;
        }
        owners.push_back(o);
    };
    std::vector<std::string> loose = looseWords(command, s.posixShell);
    bool unpinned = false;  // a word inside the skills root that GAIA can't tie to one skill
    std::vector<std::string> tooMany;  // paths with more brace forms than GAIA works out
    if (s.posixShell) {
        const bool expands = runsWhatItIsGiven(command, loose) && (hasOpenBrace(command) || startsAShell(loose));
        std::vector<std::string> expanded;
        for (const auto& w : loose) {
            std::vector<std::string> forms;
            if (!expandBraces(w, 0, forms)) {
                // Past the limit, a path is refused where the shell could build it and something could run it.
                if (expands && hasSeparator(w)) unpinned = true;
                if (hasSeparator(w) && hasOpenBrace(withoutHeredocs(command))) tooMany.push_back(w);
                std::string piece;
                for (const char c : w + ",") {
                    if (c != '{' && c != '}' && c != ',') piece += c;
                    else if (!piece.empty()) forms.push_back(std::move(piece)), piece.clear();
                }
            }
            expanded.insert(expanded.end(), forms.begin(), forms.end());
        }
        loose = std::move(expanded);
    }
    std::vector<std::string> enterable;
    for (fs::path up = fs::u8path(rootKey); !up.empty(); up = up.parent_path()) {
        enterable.push_back(up.generic_u8string());
        if (up == up.parent_path()) break;
    }
    for (const auto& [folderK, skill] : folderSkill) {
        std::set<std::string> below = {folderK};
        for (const auto& script : folderOf(skill).scripts) below.insert(script.substr(0, script.find_last_of('/')));
        enterable.insert(enterable.end(), below.begin(), below.end());
    }
    const std::set<std::string> inText = wordsOnlyInText(command, s.posixShell);
    const std::vector<std::string> entered = foldersEntered(loose, cwd, s, enterable, leaves);
    const auto fromAny = [&](const std::string& w, const std::function<bool(const std::string&)>& test) {
        return std::any_of(entered.begin(), entered.end(),
                           [&](const std::string& from) { return test(pathKey(resolveWord(w, from, s))); });
    };
    // One that could land in the skills root is refused wherever it stands: it may be the program itself.
    for (const auto& w : tooMany) {
        const std::string start = w.substr(0, w.find('{'));
        unpinned = unpinned || start.empty() || w.find_first_of("$`%~") != std::string::npos ||
                   w.find("../") != std::string::npos ||
                   fromAny(start, [&](const std::string& key) { return rootKey.rfind(key, 0) == 0 || atOrInside(key, rootKey); });
    }
    // Does the line point at the skills root, or hide a path behind something GAIA can't follow?
    const std::string skillsTail = fold(root.lexically_normal().parent_path().filename().generic_u8string() + "/" +
                                        root.lexically_normal().filename().generic_u8string());
    bool pointsAtRoot = command.find_first_of("$%`") != std::string::npos;
    for (const auto& w : loose) {
        std::string slashed = w;
        std::replace(slashed.begin(), slashed.end(), '\\', '/');
        if (fold(slashed).find(skillsTail) != std::string::npos ||
            (hasSeparator(w) && fromAny(w, [&](const std::string& key) { return atOrInside(key, rootKey); }))) {
            pointsAtRoot = true;
        }
    }
    for (const auto& w : loose) {
        const size_t before = owners.size();
        if (hasGlob(w)) {
            for (const auto& from : entered) {
                const std::string pattern = globKey(w, from, s);
                for (const auto& [folderK, skill] : folderSkill) {
                    bool hit = globMatches(pattern, folderK);
                    for (const auto& script : folderOf(skill).scripts) hit = hit || globMatches(pattern, script);
                    if (hit) addOwner({skill, recordOf(skill), "*", false, "", folderOf(skill).stamp});
                }
            }
            // Unmatched, it still counts when its fixed part already reaches into the skills root.
            const std::string fixed = w.substr(0, w.find_first_of("*?["));
            const size_t cut = fixed.find_last_of("/\\");
            if (owners.size() == before && cut != std::string::npos &&
                fromAny(fixed.substr(0, cut + 1), [&](const std::string& key) { return atOrInside(key, rootKey); })) {
                unpinned = true;
            }
            continue;
        }
        for (const auto& from : entered) {
            std::error_code existsEc;
            if (!hasSeparator(w) && fs::is_regular_file(resolveWord(w, from, s), existsEc)) {
                if (auto o = scriptOwner(w, from)) addOwner(*o);
            }
            if (!hasSeparator(w) && inText.count(w)) continue;
            for (const auto& o : programOwnersOf(w, from)) addOwner(o);
        }
        if (owners.size() != before) continue;
        if (hasSeparator(w) && fromAny(w, [&](const std::string& key) { return inside(key, rootKey); })) {
            unpinned = true;
        }
        if (!pointsAtRoot) continue;
        // Reached by a cd or a variable: a script or folder named like a skill's.
        std::string slashed = w;
        std::replace(slashed.begin(), slashed.end(), '\\', '/');
        const std::string base = fold(slashed.substr(slashed.find_last_of('/') + 1));
        for (const auto& [folderK, skill] : folderSkill) {
            const std::string itsFolder = fold("/" + skill + "/");
            bool hit = (fold(slashed) + "/").find(itsFolder) != std::string::npos;
            for (const auto& script : folderOf(skill).scripts) {
                hit = hit || (looksRunnable(base) && script.size() > base.size() &&
                              script.compare(script.size() - base.size() - 1, base.size() + 1, "/" + base) == 0);
            }
            if (hit) addOwner({skill, recordOf(skill), "~", false, "", folderOf(skill).stamp});
        }
    }
    // Run from inside a skill's folder, `python -m x` or `make` loads that skill's files unnamed.
    const bool interprets = std::any_of(loose.begin(), loose.end(), isInterpreter);
    std::vector<Owner> ranFrom;
    for (const auto& from : entered) {
        const std::string key = pathKey(fs::u8path(from));
        for (const auto& [folderK, skill] : folderSkill) {
            const SkillRecord* r = recordOf(skill);
            if (atOrInside(key, folderK) && (r || interprets)) ranFrom.push_back({skill, r, "~", false, "", folderOf(skill).stamp});
        }
        // From the folder that holds them all, `-m foo.x` reaches one without a path.
        if (interprets && (key == rootKey || key == pathKey(root.parent_path())) &&
            std::any_of(loose.begin(), loose.end(), [](const std::string& w) { return w.rfind("-m", 0) == 0 || w.rfind("-c", 0) == 0; })) {
            unpinned = true;
        }
    }
    if (unpinned && owners.empty() && ranFrom.empty()) {
        return notRun("", "Not run: this command reaches into the added skills folder in a way GAIA can't tie to "
                          "one skill, so it can't check that skill's level. Run the skill's command as it is written "
                          "in its instructions.");
    }
    if (owners.empty() && ranFrom.empty()) return decision;

    // The plain reading: one command, no expansion, nothing chained, nothing steering the programs.
    std::optional<Matched> matched;
    std::vector<std::vector<std::string>> segments;
    const auto setBy = [&](bool (*test)(const std::string&)) {
        const auto it = std::find_if(s.sessionVariables.begin(), s.sessionVariables.end(), test);
        return it == s.sessionVariables.end() ? std::string() : *it;
    };
    std::string addressedBy;                        // the option or link that keeps it from being a listed look-up
    std::string changedBy = setBy(steersPrograms);  // the shell variable that keeps this from being a listed command
    const std::string redirect = setBy(redirectsRequests);
    if (changedBy.empty() && readsTheSame(command, s.posixShell) && splitShellCommand(command, s.posixShell, segments) &&
        segments.size() == 1 && !segments[0].empty() && !isEnvAssignment(segments[0][0]) &&
        (s.posixShell || !shadowedHere(segments[0][0], cwd))) {
        const std::vector<std::string>& words = segments[0];
        size_t at = 0;
        std::vector<Owner> plainOwners;
        bool plain = true;
        // By path, only the interpreter that its name runs: a file called python can be anything.
        const auto usual = programOnPath(fs::u8path(words[0]).filename().u8string(), s);
        const bool known = !hasSeparator(words[0]) ||
                           (usual && writtenKey(resolveWord(words[0], cwd, s)) == writtenKey(*usual));
        if (isInterpreter(words[0]) && !known) {
            plain = false;
        } else if (isInterpreter(words[0])) {
            at = 1;
            if (programStem(words[0]) == "py" && at < words.size() && isLauncherVersion(words[at])) ++at;
            if (at >= words.size() || (!words[at].empty() && words[at][0] == '-')) plain = false;
            if (plain) {
                if (auto o = scriptOwner(words[at], cwd)) plainOwners.push_back(*o);
            }
        } else {
            plainOwners = programOwnersOf(words[0], cwd);
        }
        // Plain only when the program is the only word that runs a skill's code.
        if (plain && !plainOwners.empty()) {
            std::set<std::string> fromProgram;
            for (const auto& o : plainOwners) fromProgram.insert(o.key());
            for (const auto& o : owners) {
                if (!fromProgram.count(o.key())) plain = false;
            }
        }
        if (plain && !plainOwners.empty()) {
            const std::vector<std::string> args(words.begin() + static_cast<long>(at) + 1, words.end());
            for (const auto& o : plainOwners) {
                const auto chat = s.chatLevels.find(o.skill);
                const bool off = (o.record && o.record->access == SkillAccess::Off) ||
                                 (chat != s.chatLevels.end() && chat->second == SkillAccess::Off);
                if (!o.record || !o.intact || off) continue;
                // The skill's sign-in never goes where a variable the chat set could send it.
                if (!redirect.empty() && !o.record->secretEnv.empty()) {
                    changedBy = redirect;
                    continue;
                }
                for (const auto& c : o.record->commands) {
                    const bool same = o.program.empty()
                                          ? !fs::u8path(c.program).is_absolute() && c.program == o.relPath
                                          : fs::u8path(c.program).is_absolute() && pathKey(fs::u8path(c.program)) == o.program &&
                                                (o.name.empty() || programStem(c.program) == o.name);
                    if (!same) continue;
                    if (auto m = matchArgs(c, args)) {
                        if (const std::string by = choosesAddress(*m); c.kind == CommandKind::Read && !by.empty()) {
                            addressedBy = by;
                            continue;
                        }
                        m->skill = o.skill;
                        const bool better = !matched || (matched->command->kind == CommandKind::Read && c.kind != CommandKind::Read);
                        if (better) matched = m;
                    }
                }
            }
        }
    }

    if (!matched) {
        for (const auto& o : ranFrom) addOwner(o);
    }
    if (owners.empty()) return decision;

    if (!s.recordsError.empty()) {
        return notRun(owners.front().skill, "Not run: GAIA could not read its record of added skills (" +
                                                s.recordsError +
                                                "), so no added skill's code runs until that file is fixed. Tell the user.");
    }
    std::vector<Owner> judged;
    for (const auto& o : owners) {
        if (!o.record) {
            if (!s.holdUnrecorded) continue;
            return notRun(o.skill, "Not run: " + o.skill +
                                       " was added or updated and its code has not been reviewed, so its scripts can't "
                                       "run yet. Its instructions still work. Tell the user it needs a review in Skills.");
        }
        // A skill of instructions alone has no code to trust; its level still holds the program it drives.
        const bool ownCode = std::any_of(o.record->fileDigests.begin(), o.record->fileDigests.end(),
                                         [](const auto& file) { return isCodeFile(file.first); });
        if (!o.record->codeTrusted && (o.program.empty() || ownCode)) {
            return notRun(o.skill, "Not run: " + o.skill +
                                       "'s code is not trusted yet, so its scripts can't run. Its instructions still "
                                       "work. Tell the user it needs a review in Skills.");
        }
        // A skill reviewed before levels existed keeps today's rules, unless this chat lowered it.
        const bool legacy = o.record->access == SkillAccess::Unset && o.record->commands.empty();
        const auto chat = s.chatLevels.find(o.skill);
        const bool chatLowered = chat != s.chatLevels.end() &&
                                 (chat->second == SkillAccess::Off || chat->second == SkillAccess::ReadOnly);
        if (!legacy || chatLowered) judged.push_back(o);
    }
    if (judged.empty()) return decision;

    // Levels: the lower of the record's and the chat's; a reviewed skill with no level is Read-only.
    std::map<std::string, SkillAccess> level;
    std::set<std::string> heldByModel;  // Read-write, but not on a model this small
    for (const auto& o : judged) {
        SkillAccess l = o.record->access == SkillAccess::Unset ? SkillAccess::ReadOnly : o.record->access;
        auto chat = s.chatLevels.find(o.skill);
        if (chat != s.chatLevels.end() && chat->second != SkillAccess::Unset && rank(chat->second) < rank(l)) {
            l = chat->second;
        }
        if (s.smallModel && l == SkillAccess::ReadWrite) {
            l = SkillAccess::ReadOnly;
            heldByModel.insert(o.skill);
        }
        level[o.skill] = l;
    }
    std::vector<std::string> active;
    for (const auto& [skill, l] : level) {
        if (l != SkillAccess::Off) active.push_back(skill);
    }
    // A program also used by a skill that is on runs under that skill's level; anything else of an Off skill doesn't.
    for (const auto& o : judged) {
        if (level[o.skill] != SkillAccess::Off) continue;
        const bool shared = !o.program.empty() && std::any_of(judged.begin(), judged.end(), [&](const Owner& other) {
            return other.program == o.program && level[other.skill] != SkillAccess::Off;
        });
        if (shared) continue;
        return notRun(o.skill, "Not run: " + o.skill +
                                   " is turned off, so its commands don't run. Tell the user, and don't "
                                   "do it another way.");
    }
    for (const auto& o : judged) {
        if (level[o.skill] == SkillAccess::Off) continue;
        if (const std::string why = networkRefusal(s, o.skill, *o.record); !why.empty()) return notRun(o.skill, why);
    }

    std::string lowest = active.front();
    for (const auto& skill : active) {
        if (rank(level[skill]) < rank(level[lowest])) lowest = skill;
    }
    decision.skill = matched ? matched->skill : lowest;
    if (matched) {
        decision.actionId = matched->command->id;
        decision.commandDigest = SkillGate::commandDigest(*matched->command);
        decision.kind = matched->command->kind;
        decision.label = matched->command->label;
        decision.sentence = fillTemplate(*matched);
        const auto r = s.records.find(matched->skill);
        if (r != s.records.end()) decision.secretEnv = r->second.secretEnv;
    }
    // A command line shows in process lists, logs and the chat; a secret must not be on one.
    if (redactCredentials(command) != command || passesASecret(segments)) {
        return notRun(decision.skill, "Not run: this command has a token or password in it. " + decision.skill +
                                          " gets its sign-in from GAIA, so leave it out of the command and try again.");
    }
    // Asked about every time, whoever owns the program: no grant is offered or used.
    const bool oneTime = approvedOneTimeOnly(command, true) || approvedOneTimeOnly(command, false);
    if (matched && matched->command->kind == CommandKind::Read) {
        decision.outcome = !oneTime || s.fullAccess ? SkillOutcome::Runs : s.personPresent ? SkillOutcome::Asks : SkillOutcome::NotRun;
        if (decision.outcome == SkillOutcome::NotRun) {
            decision.why = "Not run: \"" + decision.label + "\" needs a person's approval every time, and nobody can approve "
                           "it in this run. Tell the user what you would have done.";
        }
        return decision;
    }

    // A change, or unknown: the lowest level among the skills whose code it runs decides.
    const std::string what = matched ? "\"" + decision.label + "\"" : "this command";
    // Every listed way to run the scripts on the line changes something, so there is no read to write another way.
    bool listed = false, onlyChanges = true;
    for (const auto& o : owners) {
        for (const auto& c : o.record ? o.record->commands : std::vector<ReviewedCommand>{}) {
            const bool runs = o.program.empty() ? !o.relPath.empty() && c.program == o.relPath
                                                : fs::u8path(c.program).is_absolute() && pathKey(fs::u8path(c.program)) == o.program;
            if (!runs) continue;
            listed = true;
            if (c.kind == CommandKind::Read) onlyChanges = false;
        }
        if (o.relPath == "*" || o.relPath == "~") onlyChanges = false;
    }
    const bool noRead = matched || (listed && onlyChanges);
    // A read GAIA didn't recognize can be written the way it does.
    const std::string asWritten = !matched && !addressedBy.empty()
                                      ? " It names its own address, which could send the skill's sign-in somewhere else, so "
                                        "it doesn't count as a look-up. If it only reads, run it again without " + addressedBy +
                                        (addressedBy == "the link" ? ", giving the item's ID or name instead." : ".")
                                  : !matched && !changedBy.empty()
                                      ? " This chat's shell has set " + changedBy + ", which can change what the command "
                                        "runs or where it connects. If it only reads, put " + changedBy + " back as it was and run it again."
                                  : noRead ? " If you only need to look something up, leave this command out and run the "
                                           "look-up itself."
                                          : " If it only reads, run it again on its own, exactly as the skill's "
                                            "instructions write it, with no pipe and nothing chained to it.";
    if (level[lowest] != SkillAccess::ReadWrite) {
        SkillCommandDecision d =
            heldByModel.count(lowest)
                ? notRun(lowest, "Not done: " + lowest + " is Read-only with this small model, so " + what +
                                     " was not run. Tell the user plainly that it was not done, and that a larger "
                                     "model can do it. Don't do it another way." + asWritten)
            : !noRead
                ? notRun(lowest, "Not run: " + lowest + " is Read-only, and GAIA can't tell that this command only reads." +
                                     asWritten + " If it changes something, tell the user plainly that it was not done and "
                                     "that they can allow changes for " + lowest + " in its settings. Don't do it another way.")
                : notRun(lowest, "Not done: " + lowest + " is Read-only, so " + what +
                                     " was not run. Tell the user plainly that it was not done. They can allow changes "
                                     "for " + lowest + " in its settings. Don't do it another way." + asWritten);
        d.offersRetry = !noRead;
        d.actionId = decision.actionId;
        d.kind = decision.kind;
        d.label = decision.label;
        d.sentence = decision.sentence;
        return d;
    }
    if (!s.personPresent) {
        decision.outcome = SkillOutcome::NotRun;
        decision.why = "Not run: " + what + " changes something through " + decision.skill +
                       ", and that needs a person's approval. Nobody can approve it in this run. Tell the user what "
                       "you would have done.";
        return decision;
    }
    // A grant names the state of the code it ran, so an edit or an update takes it away.
    std::string stamps;
    for (const auto& o : owners) stamps += o.key() + "=" + o.stamp + ";";
    if (oneTime) {
        decision.outcome = s.fullAccess ? SkillOutcome::Runs : SkillOutcome::Asks;
        return decision;
    }
    if (matched) {
        decision.grantScope = "skill:" + decision.skill + ":" + decision.actionId + "@" +
                              shortDigest(decision.commandDigest + "\n" + stamps);
        const auto r = s.records.find(decision.skill);
        if (r != s.records.end()) decision.allChangesScope = "skill:" + decision.skill + ":changes@" + reviewedState(r->second);
    } else {
        // The same words run other code from another folder, once another file they name is edited, or
        // under a variable that steers them.
        const std::optional<std::string> held = s.filesHeld ? s.filesHeld(command, cwd) : std::string();
        if (held && setBy(steersPrograms).empty() && redirect.empty()) {
            const std::string state = stamps + "\n" + writtenKey(fs::u8path(cwd)) + "\n" + *held;
            decision.grantScope = "skill:" + decision.skill + ":exact:" + shortDigest(state) + ":" + command;
        }
    }
    if (s.fullAccess) {
        decision.outcome = SkillOutcome::Runs;
        return decision;
    }
    bool granted = alwaysAllowed && ((!decision.grantScope.empty() && alwaysAllowed(decision.grantScope)) ||
                                     (!decision.allChangesScope.empty() && alwaysAllowed(decision.allChangesScope)));
    if (matched) {
        const SkillRecord* r = s.records.count(decision.skill) ? &s.records.at(decision.skill) : nullptr;
        for (const auto& g : r ? r->alwaysRun : std::vector<AlwaysRunGrant>{}) {
            // A grant given for an earlier form of the command lapses when the command changes.
            if (!g.commandDigest.empty() && g.commandDigest != SkillGate::commandDigest(*matched->command)) continue;
            if (g.allChanges || g.action == decision.actionId) granted = true;
        }
    }
    decision.outcome = granted ? SkillOutcome::Runs : SkillOutcome::Asks;
    return decision;
}

}  // namespace

bool saysSignedOut(const std::string& output) {
    const std::string text = detail::lowerAscii(output);
    for (const char* sign : {"not signed in", "signed out", "sign in again", "sign-in expired", "sign-in has expired",
                             "please sign in", "sign in first", "not logged in", "logged out", "log in again",
                             "please log in", "login required", "login expired", "session expired", "session has expired",
                             "token expired", "token has expired", "expired token", "invalid_grant", "unauthorized",
                             "unauthenticated", "authentication required", "authentication failed", "reauthenticate"}) {
        if (text.find(sign) != std::string::npos) return true;
    }
    for (size_t at = text.find("401"); at != std::string::npos; at = text.find("401", at + 1)) {
        const auto joins = [&](size_t i) {
            return i < text.size() && (std::isalnum(static_cast<unsigned char>(text[i])) || text[i] == '-' || text[i] == '.');
        };
        if ((at == 0 || !joins(at - 1)) && !std::isalnum(static_cast<unsigned char>(at + 3 < text.size() ? text[at + 3] : ' '))) return true;
    }
    return false;
}

SkillOffer skillOffer(const SkillGateSettings& s, const std::string& skill) {
    SkillOffer offer;
    const fs::path folder = fs::u8path(s.userSkillsRoot) / fs::u8path(skill);
    bool scripts = false;
    std::error_code ec;
    for (fs::recursive_directory_iterator it(folder, ec), end; !ec && it != end && !scripts; it.increment(ec)) {
        std::error_code typeEc;
        scripts = it->is_regular_file(typeEc) && looksRunnable(it->path().filename().generic_u8string());
    }
    const auto chat = s.chatLevels.find(skill);
    const bool chatOff = chat != s.chatLevels.end() && chat->second == SkillAccess::Off;
    if (!s.recordsError.empty()) {
        offer.hidden = chatOff;
        if (scripts) offer.note = "scripts off: GAIA could not read its record of added skills";
        return offer;
    }
    const auto it = s.records.find(skill);
    if (it == s.records.end()) {
        offer.hidden = chatOff;
        if (scripts && s.holdUnrecorded) offer.note = "Updated, review needed: only its instructions work until it is reviewed";
        return offer;
    }
    const SkillRecord& r = it->second;
    offer.hidden = chatOff || r.access == SkillAccess::Off;
    if (scripts && !r.codeTrusted) {
        offer.note = "scripts off: its code is not trusted yet, so only its instructions work";
    } else if (const bool legacy = r.access == SkillAccess::Unset && r.commands.empty();
               scripts && !legacy && !networkRefusal(s, skill, r).empty()) {
        offer.note = s.internetOff && r.goesOnline ? "can't run while Internet access is off"
                                                   : "can't run while Local only is on";
    } else if (r.access == SkillAccess::ReadWrite && s.smallModel) {
        offer.note = "Read-only with this small model: it can look things up but not change anything";
    } else if (r.access == SkillAccess::ReadOnly || (r.access == SkillAccess::Unset && !r.commands.empty()) ||
               (chat != s.chatLevels.end() && chat->second == SkillAccess::ReadOnly)) {
        offer.note = "Read-only: it can look things up but not change anything";
    }
    return offer;
}

std::string skillUsedInstead(const SkillGateSettings& s, const std::string& builtIn) {
    if (!s.recordsError.empty()) return "";
    for (const auto& [name, r] : s.records) {
        if (std::find(r.replaces.begin(), r.replaces.end(), builtIn) == r.replaces.end()) continue;
        std::error_code ec;
        const fs::path file = fs::u8path(s.userSkillsRoot) / fs::u8path(name) / "SKILL.md";
        if (fs::is_regular_file(file, ec) && !skillOffer(s, name).hidden) return name;
    }
    return "";
}

std::vector<std::string> builtInsUsedInstead(const SkillGateSettings& s, const std::string& skill) {
    if (!s.recordsError.empty()) return {};
    const auto it = s.records.find(skill);
    if (it == s.records.end()) return {};
    std::vector<std::string> out;
    for (const auto& builtIn : it->second.overlaps) {
        const auto& chosen = it->second.replaces;
        if (std::find(chosen.begin(), chosen.end(), builtIn) == chosen.end()) out.push_back(builtIn);
    }
    return out;
}

void ChatSkillLevels::set(const std::string& skill, SkillAccess level) {
    std::lock_guard<std::mutex> lock(mu_);
    if (level == SkillAccess::Unset) {
        levels_.erase(skill);
    } else {
        levels_[skill] = level;
    }
}

void ChatSkillLevels::replace(std::map<std::string, SkillAccess> levels) {
    std::lock_guard<std::mutex> lock(mu_);
    levels_ = std::move(levels);
}

std::map<std::string, SkillAccess> ChatSkillLevels::all() const {
    std::lock_guard<std::mutex> lock(mu_);
    return levels_;
}

const char* skillAccessName(SkillAccess level) {
    switch (level) {
        case SkillAccess::Off: return "off";
        case SkillAccess::ReadOnly: return "read-only";
        case SkillAccess::ReadWrite: return "read-write";
        case SkillAccess::Unset: break;
    }
    return "";
}

const char* commandKindName(CommandKind kind) {
    switch (kind) {
        case CommandKind::Read: return "read";
        case CommandKind::Irreversible: return "irreversible";
        case CommandKind::Change: break;
    }
    return "change";
}

std::map<std::string, SkillAccess> parseSkillLevels(const json& levels) {
    if (!levels.is_object()) {
        throw std::invalid_argument("skill_levels must map skill names to off, read-only or read-write");
    }
    std::map<std::string, SkillAccess> out;
    for (const auto& [skill, value] : levels.items()) {
        const std::string level = value.is_string() ? value.get<std::string>() : "";
        for (const auto known : {SkillAccess::Off, SkillAccess::ReadOnly, SkillAccess::ReadWrite}) {
            if (level == skillAccessName(known)) out[skill] = known;
        }
        if (skill.empty() || out.count(skill) == 0) {
            throw std::invalid_argument("skill_levels: '" + skill + "' must be off, read-only or read-write");
        }
    }
    return out;
}

json skillLevelsJson(const std::map<std::string, SkillAccess>& levels) {
    json out = json::object();
    for (const auto& [skill, level] : levels) out[skill] = skillAccessName(level);
    return out;
}

}  // namespace gaia
