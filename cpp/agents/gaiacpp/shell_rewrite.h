// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Rewrites of a bash command before it is judged and run, so it does what the model wrote:
// inline PowerShell keeps its own $ and `, and a /tmp path leads to the chat's scratch folder.

#pragma once

#include <algorithm>
#include <cctype>
#include <cstring>
#include <functional>
#include <set>
#include <string>
#include <utility>
#include <vector>

#include "text_util.h"

namespace gaia {
namespace shell_rewrite {

/// A bash command cut into pieces, in one pass. Heredoc bodies and comments are left out: both are data.
class Pieces {
public:
    enum class Kind { Plain, Single, Open, Double, Space, Break, Redirect };
    struct Piece {
        Kind kind = Kind::Plain;
        size_t from = 0, to = 0;
        bool opening = false;  // Double: starts right after its opening quote
    };

    explicit Pieces(const std::string& text) : s_(text) {}

    bool next(Piece& p) {
        const size_t n = s_.size();
        p = {};
        if (at_ >= n) return false;
        if (!open_.empty() && open_.back() == '"') return inDouble(p);
        const char c = s_[at_];
        p.from = at_;
        if (c == '#' && wordStart_) {
            at_ = (std::min)(s_.find('\n', at_), n);
            return done(p, Kind::Space);
        }
        if (blank(c)) {
            while (at_ < n && blank(s_[at_])) ++at_;
            return done(p, Kind::Space);
        }
        if (c == '\n') {
            ++at_;
            skipBodies();
            return done(p, Kind::Break);
        }
        if (c == '<' || c == '>' || (c == '&' && s_.compare(at_, 2, "&>") == 0)) {
            if (s_.compare(at_, 3, "<<<") == 0) at_ += 3;
            else if (s_.compare(at_, 2, "<<") == 0) readDelimiter();
            else {
                at_ += c == '&' ? 2 : 1;
                if (at_ < n && std::strchr(">|&", s_[at_])) ++at_;
            }
            return done(p, Kind::Redirect);
        }
        if (std::strchr(";|&()`", c)) {
            ++at_;
            if (c == '(') open_ += '(';
            if (c == ')' && !open_.empty()) open_.pop_back();
            return done(p, Kind::Break);
        }
        if (c == '\'') {
            p.from = at_ + 1;
            p.to = (std::min)(s_.find('\'', p.from), n);
            at_ = (std::min)(p.to + 1, n);
            p.kind = Kind::Single;
            wordStart_ = false;
            return true;
        }
        if (c == '"') {
            open_ += '"';
            opening_ = true;
            ++at_;
            return done(p, Kind::Open);
        }
        while (at_ < n && !blank(s_[at_]) && !std::strchr("\n<>;|&()`'\"", s_[at_])) {
            at_ = (std::min)(at_ + (s_[at_] == '\\' ? 2 : 1), n);
        }
        return done(p, Kind::Plain);
    }

    /// Take the double quote just opened as ending at `quote`, without reading what it holds.
    void closeDouble(size_t quote) {
        open_.pop_back();
        at_ = (std::min)(quote + 1, s_.size());
    }

private:
    static bool blank(char c) { return c == ' ' || c == '\t' || c == '\r'; }

    bool done(Piece& p, Kind kind) {
        p.kind = kind;
        p.to = at_;
        wordStart_ = kind == Kind::Space || kind == Kind::Break || kind == Kind::Redirect;
        return true;
    }

    bool inDouble(Piece& p) {
        const size_t n = s_.size();
        if (s_.compare(at_, 2, "$(") == 0) {
            p.from = at_;
            at_ += 2;
            open_ += '(';
            return done(p, Kind::Break);
        }
        p.from = at_;
        p.opening = opening_;
        opening_ = false;
        while (at_ < n && s_[at_] != '"' && s_.compare(at_, 2, "$(") != 0) at_ += s_[at_] == '\\' ? 2 : 1;
        at_ = (std::min)(at_, n);
        done(p, Kind::Double);
        if (at_ < n && s_[at_] == '"') {
            ++at_;
            open_.pop_back();
        }
        return true;
    }

    void readDelimiter() {
        at_ += 2;
        const bool tabs = at_ < s_.size() && s_[at_] == '-';
        if (tabs) ++at_;
        while (at_ < s_.size() && blank(s_[at_])) ++at_;
        std::string name;
        size_t end = at_;
        for (; end < s_.size() && !blank(s_[end]) && !std::strchr("\n<>;|&()`", s_[end]); ++end) {
            if (!std::strchr("'\"\\", s_[end])) name += s_[end];
        }
        // $((1 << 2)) opens no heredoc.
        if (name.empty() || std::isdigit(static_cast<unsigned char>(name[0]))) return;
        at_ = end;
        bodies_.emplace_back(name, tabs);
    }

    void skipBodies() {
        for (const auto& [name, tabs] : bodies_) {
            while (at_ < s_.size()) {
                size_t from = at_;
                while (tabs && from < s_.size() && s_[from] == '\t') ++from;
                const size_t eol = (std::min)(s_.find('\n', at_), s_.size());
                size_t to = eol;
                if (to > from && s_[to - 1] == '\r') --to;
                at_ = (std::min)(eol + 1, s_.size());
                if (from <= eol && s_.compare(from, to - from, name) == 0) break;
            }
        }
        bodies_.clear();
    }

    const std::string& s_;
    size_t at_ = 0;
    std::string open_;  // what is open: " or (
    bool wordStart_ = true, opening_ = false;
    std::vector<std::pair<std::string, bool>> bodies_;  // heredocs waiting for the line to end
};

/// Text to put into a command, by position.
class Edits {
public:
    void add(size_t at, size_t cut, std::string text) { edits_.push_back({at, cut, std::move(text)}); }
    std::string apply(const std::string& text) const {
        std::string out;
        size_t from = 0;
        for (const Edit& e : edits_) {
            out.append(text, from, e.at - from);
            out += e.text;
            from = e.at + e.cut;
        }
        return out.append(text, from, std::string::npos);
    }

private:
    struct Edit {
        size_t at, cut;
        std::string text;
    };
    std::vector<Edit> edits_;  // in order
};

inline bool nameChar(char c) { return std::isalnum(static_cast<unsigned char>(c)) || c == '_'; }

/// The variables a PowerShell script sets itself: `$x =`, `$x +=`, `$x in`.
inline std::set<std::string> powershellSets(const std::string& script) {
    std::set<std::string> names;
    for (size_t at = script.find('$'); at != std::string::npos; at = script.find('$', at + 1)) {
        size_t end = at + 1;
        while (end < script.size() && nameChar(script[end])) ++end;
        size_t next = end;
        while (next < script.size() && script[next] == ' ') ++next;
        const bool in = next > end && script.compare(next, 3, "in ") == 0;
        if (next < script.size() && std::strchr("+-*/", script[next])) ++next;
        if (in || (next < script.size() && script[next] == '=')) names.insert(script.substr(at + 1, end - at - 1));
    }
    return names;
}

/// Puts a backslash before each $ and ` of the PowerShell in text[from, to) that bash would act on.
inline void keepPowerShellSpan(const std::string& text, size_t from, size_t to, const std::set<std::string>& shellSets,
                               Edits& edits) {
    // Windows names PowerShell only knows as $env:NAME, so a bare one was meant for bash.
    static const std::set<std::string> environment = {
        "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "SYSTEMROOT", "SYSTEMDRIVE",
        "WINDIR", "COMPUTERNAME", "USERNAME", "USERDOMAIN", "OS", "PATH", "TEMP", "TMP", "HOMEDRIVE", "HOMEPATH"};
    const std::set<std::string> own = powershellSets(text.substr(from, to - from));
    for (size_t i = from; i < to; ++i) {
        if (text[i] == '\\') {
            ++i;
            continue;
        }
        if (text[i] == '`') edits.add(i, 0, "\\");
        if (text[i] != '$' || i + 1 >= to) continue;
        const char next = text[i + 1];
        if (!nameChar(next) && !std::strchr("({$?^", next)) continue;
        const bool braced = next == '{';
        const size_t at = i + (braced ? 2 : 1);
        size_t end = at;
        while (end < to && nameChar(text[end])) ++end;
        const std::string name = text.substr(at, end - at);
        const bool whole = !braced || (end < to && text[end] == '}');
        if (whole && !own.count(name) && (shellSets.count(name) || environment.count(name))) continue;
        edits.add(i, 0, "\\");
        if (next == '$') ++i;
    }
}

/// How PowerShell reads a word before its script. It takes any prefix of a switch's name, in any case.
enum class PowerShellWord { Script, Command, Args, TakesValue, Switch };
inline PowerShellWord powershellWord(const std::string& word) {
    if (word.empty() || (word[0] != '-' && word[0] != '/')) return PowerShellWord::Script;
    const std::string name = detail::lowerAscii(word.substr(word.rfind("--", 0) == 0 ? 2 : 1));
    const auto shortens = [&name](const char* full) { return !name.empty() && std::string(full).rfind(name, 0) == 0; };
    if (shortens("command")) return PowerShellWord::Command;
    if (name.empty() || name == "ec" || shortens("encodedcommand") || shortens("file") || shortens("help")) {
        return PowerShellWord::Args;
    }
    for (const char* valued : {"executionpolicy", "ep", "windowstyle", "outputformat", "inputformat", "version",
                               "workingdirectory", "wd", "configurationname", "psconsolefile", "settingsfile"}) {
        if (shortens(valued)) return PowerShellWord::TakesValue;
    }
    return PowerShellWord::Switch;
}

/// The command with the inline PowerShell it holds in double quotes (`powershell -Command "…"`) kept as
/// written: bash would fill in its $ and run its backticks. A quote left open by a path ending in a
/// backslash ("dir C:\") is closed. `shellSets` names the variables the shell itself has set.
inline std::string keepPowerShell(const std::string& command, const std::set<std::string>& shellSets) {
    using Kind = Pieces::Kind;
    enum class At { Start, Other, Switches, Value, Script, Args };
    static const std::set<std::string> leads = {"then", "do", "else", "if", "while", "until", "!", "{", "time",
                                                "exec", "env", "sudo", "nohup", "command"};
    Edits edits;
    At state = At::Start;
    bool bare = false;       // text with no switch before it is a script: powershell.exe, not pwsh
    bool inWord = false, quoted = false, target = false;
    std::string word;
    const auto endWord = [&] {
        if (!inWord) return;
        const std::string w = std::exchange(word, "");
        inWord = false;
        const bool wasQuoted = std::exchange(quoted, false);
        if (std::exchange(target, false)) return;
        if (state == At::Start || state == At::Other) {
            const std::string name = detail::programName(w);
            if (name == "powershell" || name == "pwsh") {
                bare = state == At::Start && name == "powershell";
                state = At::Switches;
            } else if (state == At::Start) {
                const bool sets = !wasQuoted && w.find('=') != std::string::npos;
                if (!sets && !leads.count(w)) state = At::Other;
            }
        } else if (state == At::Value) {
            state = At::Switches;
        } else if (state == At::Switches) {
            switch (powershellWord(w)) {
                case PowerShellWord::Command: state = At::Script; break;
                case PowerShellWord::Script: state = bare ? At::Script : At::Args; break;
                case PowerShellWord::Args: state = At::Args; break;
                case PowerShellWord::TakesValue: state = At::Value; break;
                case PowerShellWord::Switch: break;
            }
        }
    };
    Pieces pieces(command);
    for (Pieces::Piece p; pieces.next(p);) {
        if (p.kind == Kind::Space || p.kind == Kind::Break || p.kind == Kind::Redirect) {
            endWord();
            if (p.kind == Kind::Break) state = At::Start;
            target = p.kind == Kind::Redirect || (target && p.kind == Kind::Space);
            continue;
        }
        const bool script = !target && (state == At::Script || (state == At::Switches && bare && !inWord));
        inWord = true;
        if (p.kind == Kind::Open && script) {
            state = At::Script;
            size_t close = p.to, lastEscaped = std::string::npos, escaped = 0;
            for (; close < command.size() && command[close] != '"'; ++close) {
                if (command[close] != '\\') continue;
                if (++close < command.size() && command[close] == '"') {
                    lastEscaped = close;
                    ++escaped;
                }
            }
            // Never closed, so bash would refuse it: the odd \" was a path's backslash and the closing quote.
            size_t end = (std::min)(close, command.size());
            const bool pathEnd = close >= command.size() && escaped % 2 == 1;
            if (pathEnd) end = lastEscaped - 1;
            keepPowerShellSpan(command, p.to, end, shellSets, edits);
            if (pathEnd) edits.add(end, 0, "\\");
            pieces.closeDouble(pathEnd ? lastEscaped : end);
            continue;
        }
        if (p.kind != Kind::Plain) quoted = true;
        if (p.kind == Kind::Open) continue;
        for (size_t i = p.from; i < p.to; ++i) {
            // A backslash before a line break joins the lines.
            if (p.kind == Kind::Plain && command[i] == '\\' && i + 1 < p.to && command[i + 1] == '\n') ++i;
            else word += command[i];
        }
        if (p.kind == Kind::Plain && word.empty()) inWord = false;
    }
    return edits.apply(command);
}

/// The name right under /tmp that `path` starts with ("a" for /tmp/a/b); "" when it is no such path.
inline std::string tmpName(const std::string& path) {
    if (path.rfind("/tmp/", 0) != 0) return "";
    const std::string name = path.substr(5, path.find('/', 5) - 5);
    return name == "." || name == ".." ? "" : name;
}

/// The command with /tmp swapped for `scratch` (spelled with forward slashes) in each path whose name
/// under /tmp is `ours`. Heredoc bodies stay as written: they may be a file for another PC.
inline std::string tmpToScratch(const std::string& command, const std::string& scratch,
                                const std::function<bool(const std::string&)>& ours) {
    using Kind = Pieces::Kind;
    static const std::string tmp = "/tmp";
    const bool plainScratch = std::all_of(scratch.begin(), scratch.end(), [](unsigned char c) {
        return std::isalnum(c) || c >= 0x80 || std::strchr("/._:~+-", c);
    });
    std::string escaped;
    for (const char c : scratch) {
        if (std::strchr("\"\\$`", c)) escaped += '\\';
        escaped += c;
    }
    const bool apostrophe = scratch.find('\'') != std::string::npos;
    const std::string quotedScratch = plainScratch ? scratch : apostrophe ? '"' + escaped + '"' : "'" + scratch + "'";
    Edits edits;
    bool wordStart = true;  // this piece is the first of its word, or follows a =
    Pieces pieces(command);
    for (Pieces::Piece p; pieces.next(p);) {
        if (p.kind == Kind::Space || p.kind == Kind::Break || p.kind == Kind::Redirect) {
            wordStart = true;
            continue;
        }
        if (p.kind == Kind::Open) continue;
        for (size_t at = command.find(tmp + "/", p.from); at != std::string::npos && at < p.to;
             at = command.find(tmp + "/", at + 1)) {
            const char before = at > p.from ? command[at - 1] : '\0';
            const bool first = before == '\0' && wordStart && (p.kind != Kind::Double || p.opening);
            // Text inside a quote: '/tmp/x' in a script, or a path after a space.
            const bool inner = p.kind != Kind::Plain && plainScratch &&
                               (before == ' ' || before == (p.kind == Kind::Double ? '\'' : '"'));
            if (!first && !inner && before != '=') continue;
            if (p.kind == Kind::Single && apostrophe) continue;
            const size_t from = at + tmp.size() + 1;
            const size_t slash = (std::min)(command.find_first_of("/'\"\n", from), p.to);
            const size_t space = (std::min)(command.find_first_of(" \t;|)", from), slash);
            const auto named = [&](size_t end) {
                const std::string name = command.substr(from, end - from);
                return !name.empty() && name != "." && name != ".." && ours(name);
            };
            if (!named(slash) && !named(space)) continue;
            edits.add(at, tmp.size(), p.kind == Kind::Plain ? quotedScratch : p.kind == Kind::Double ? escaped : scratch);
        }
        wordStart = p.to > p.from && command[p.to - 1] == '=';
    }
    return edits.apply(command);
}

}  // namespace shell_rewrite
}  // namespace gaia
