// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/shell_guard.h"

#include <algorithm>
#include <cctype>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <map>
#include <optional>
#include <regex>
#include <set>
#include <utility>

#include "gaia/file_tools.h"
#include "gaia/process.h"
#include "gaia/types.h"
#include "gaia/workspace.h"
#include "long_option.h"
#include "path_utils.h"
#include "share_lookups.h"
#include "shell_words.h"
#include "text_util.h"

namespace fs = std::filesystem;

namespace gaia {

namespace {

constexpr size_t kMaxCommandBytes = 64 * 1024;
constexpr int kMaxDepth = 6;
constexpr int kMaxNesting = 64;  // { ! and commands that run their own words, inside one another
constexpr size_t kMaxAlternatives = 32;
constexpr size_t kMaxMatches = 4096;
constexpr size_t kMaxDirEntries = 20000;
constexpr size_t kMaxFolders = 16;

// Stand-ins inside an expanded word: a field break, and text known only when the command runs.
constexpr char kBreak = '\x1F';
constexpr char kUnknown = '\x1E';

// ---------------------------------------------------------------------------
// Lexer: bash's words, quotes, expansions, operators and redirections.
// ---------------------------------------------------------------------------

struct Part {
    enum Kind { Lit, Var, Sub, Unknown } kind = Lit;
    std::string text;     // literal text, variable name, or substitution body
    bool quoted = false;  // inside quotes: no splitting, no wildcard
};

struct Word {
    std::vector<Part> parts;

    void lit(char c, bool quoted) {
        if (parts.empty() || parts.back().kind != Part::Lit || parts.back().quoted != quoted) {
            parts.push_back({Part::Lit, "", quoted});
        }
        parts.back().text += c;
    }
    void lit(const std::string& s, bool quoted) {
        if (s.empty()) {
            if (quoted) parts.push_back({Part::Lit, "", true});
            return;
        }
        for (const char c : s) lit(c, quoted);
    }
    // The word when it is one unquoted literal (a keyword, an option), else "".
    std::string bare() const {
        return parts.size() == 1 && parts[0].kind == Part::Lit && !parts[0].quoted ? parts[0].text : "";
    }
};

struct Token {
    enum Kind { WordT, Op, Redir } kind = WordT;
    Word word;
    std::string text;      // the operator
    std::string heredoc;   // body, for << and <<-
    bool hasBody = false;
    bool bodyExpands = false;  // an unquoted delimiter: the shell expands $ and ` in the body
};

bool isNameStart(char c) { return std::isalpha(static_cast<unsigned char>(c)) || c == '_'; }
bool isNameChar(char c) { return std::isalnum(static_cast<unsigned char>(c)) || c == '_'; }
bool isName(const std::string& s) {
    return !s.empty() && isNameStart(s[0]) && std::all_of(s.begin(), s.end(), isNameChar);
}

class Lexer {
public:
    explicit Lexer(const std::string& s) : s_(s) {}

    // False when the quoting can't be read (an unclosed quote or bracket).
    bool run(std::vector<Token>& out) {
        struct Pending {
            size_t token;
            std::string delimiter;
            bool stripTabs;
        };
        std::vector<Pending> pending;
        size_t i = 0;
        const size_t n = s_.size();
        while (i < n) {
            const char c = s_[i];
            if (c == ' ' || c == '\t' || c == '\r') {
                ++i;
            } else if (c == '\\' && i + 1 < n && s_[i + 1] == '\n') {
                // The shell joins the two lines first, so operators either side become one.
                static const std::string joins = "<>&|;(-\\";
                if (i > 0 && i + 2 < n && joins.find(s_[i - 1]) != std::string::npos && joins.find(s_[i + 2]) != std::string::npos) {
                    uncertain = true;
                }
                i += 2;
            } else if (c == '\n') {
                out.push_back({Token::Op, {}, "\n", "", false});
                ++i;
                for (const auto& p : pending) {
                    std::string body;
                    while (i < n) {
                        const size_t eol = (std::min)(s_.find('\n', i), n);
                        std::string line = s_.substr(i, eol - i);
                        i = eol < n ? eol + 1 : n;
                        std::string probe = line;
                        if (p.stripTabs) probe.erase(0, probe.find_first_not_of('\t'));
                        if (probe == p.delimiter) break;
                        body += line + "\n";
                    }
                    if (out[p.token].bodyExpands && body.find("\\\n") != std::string::npos) uncertain = true;
                    out[p.token].heredoc = body;
                    out[p.token].hasBody = true;
                }
                pending.clear();
            } else if (c == '#') {
                i = (std::min)(s_.find('\n', i), n);
            } else if (c == '&' && i + 1 < n && s_[i + 1] == '>') {
                const bool append = i + 2 < n && s_[i + 2] == '>';
                out.push_back({Token::Redir, {}, append ? "&>>" : "&>", "", false});
                i += append ? 3 : 2;
            } else if (c == ';' || c == '|' || c == '&' || c == '(' || c == ')') {
                std::string op(1, c);
                if (i + 1 < n && ((c == '&' && s_[i + 1] == '&') || (c == '|' && s_[i + 1] == '|') ||
                                  (c == ';' && s_[i + 1] == ';') || (c == '|' && s_[i + 1] == '&'))) {
                    op += s_[i + 1];
                }
                // `((` opens arithmetic or a subshell, which only the shell can settle.
                if (c == '(' && i + 1 < n && s_[i + 1] == '(') uncertain = true;
                i += op.size();
                out.push_back({Token::Op, {}, op, "", false});
            } else if ((c == '<' || c == '>') && !(i + 1 < n && s_[i + 1] == '(')) {
                std::string op(1, c);
                for (const char* longer : {"<<<", "<<-", "<<", "<>", "<&", ">>", ">|", ">&"}) {
                    if (s_.compare(i, std::char_traits<char>::length(longer), longer) == 0) {
                        op = longer;
                        break;
                    }
                }
                i += op.size();
                out.push_back({Token::Redir, {}, op, "", false});
                if (op == "<<" || op == "<<-") {
                    while (i < n && (s_[i] == ' ' || s_[i] == '\t')) ++i;
                    Word delimiter;
                    const size_t from = i;
                    if (!word(i, delimiter)) return false;
                    if (!plainMarker(s_.substr(from, i - from))) uncertain = true;
                    std::string text;
                    out.back().bodyExpands = true;
                    for (const auto& part : delimiter.parts) {
                        text += part.text;
                        if (part.quoted || part.kind != Part::Lit) out.back().bodyExpands = false;
                    }
                    pending.push_back({out.size() - 1, text, op == "<<-"});
                }
            } else {
                // A file descriptor before a redirection: 2>file, 3<&0.
                size_t digits = i;
                while (digits < n && std::isdigit(static_cast<unsigned char>(s_[digits]))) ++digits;
                if (digits > i && digits < n && (s_[digits] == '<' || s_[digits] == '>')) {
                    i = digits;
                    continue;
                }
                Token t;
                const size_t from = i;
                if (!word(i, t.word)) return false;
                // Where a here-doc's body starts is unclear when its line ends inside a word.
                if (!pending.empty() && s_.substr(from, i - from).find('\n') != std::string::npos) uncertain = true;
                out.push_back(std::move(t));
            }
        }
        return true;
    }

private:
    // A here-doc marker with one reading: a plain word, or one quoted whole.
    static bool plainMarker(std::string marker) {
        const bool quoted = marker.size() > 2 && (marker[0] == '\'' || marker[0] == '"') && marker.back() == marker[0];
        if (quoted) marker = marker.substr(1, marker.size() - 2);
        return !marker.empty() && std::all_of(marker.begin(), marker.end(), [&](char c) {
            return isNameChar(c) || c == '-' || c == '.' || (quoted && c == ' ');
        });
    }

    // Index of the bracket closing the one before `from`, quotes and nesting respected; npos when unclosed.
    size_t closing(size_t from, char open, char close) const {
        int depth = 1;
        for (size_t i = from; i < s_.size(); ++i) {
            const char c = s_[i];
            if (c == '\\') {
                ++i;
            } else if (c == '\'') {
                i = s_.find('\'', i + 1);
                if (i == std::string::npos) return i;
            } else if (c == '"') {
                for (++i; i < s_.size() && s_[i] != '"'; ++i) {
                    if (s_[i] == '\\') ++i;
                }
            } else if (c == open) {
                ++depth;
            } else if (c == close && --depth == 0) {
                return i;
            }
        }
        return std::string::npos;
    }

    bool backtick(size_t& i, Word& w, bool quoted) {
        std::string body;
        for (++i; i < s_.size() && s_[i] != '`'; ++i) {
            if (s_[i] == '\\' && i + 1 < s_.size()) ++i;
            body += s_[i];
        }
        if (i >= s_.size()) return false;
        ++i;
        w.parts.push_back({Part::Sub, body, quoted});
        return true;
    }

    // $'...': ANSI-C quoting is decoded before the path is judged.
    bool ansiString(size_t& i, Word& w) {
        std::string out;
        for (++i; i < s_.size() && s_[i] != '\''; ++i) {
            if (s_[i] != '\\' || i + 1 >= s_.size()) {
                out += s_[i];
                continue;
            }
            const char e = s_[++i];
            const auto number = [&](int base, int maxDigits) {
                int value = 0, used = 0;
                while (used < maxDigits && i + 1 < s_.size() && std::isxdigit(static_cast<unsigned char>(s_[i + 1])) &&
                       (base == 16 || (s_[i + 1] >= '0' && s_[i + 1] <= '7'))) {
                    const char d = s_[++i];
                    value = value * base + (std::isdigit(static_cast<unsigned char>(d)) ? d - '0' : (std::tolower(d) - 'a' + 10));
                    ++used;
                }
                return static_cast<char>(value);
            };
            switch (e) {
                case 'n': out += '\n'; break;
                case 't': out += '\t'; break;
                case 'r': out += '\r'; break;
                case 'a': out += '\a'; break;
                case 'b': out += '\b'; break;
                case 'f': out += '\f'; break;
                case 'v': out += '\v'; break;
                case 'e': case 'E': out += '\x1B'; break;
                case 'x': out += number(16, 2); break;
                case 'u': case 'U': case 'c':
                    w.parts.push_back({Part::Unknown, "", true});
                    break;
                default:
                    if (e >= '0' && e <= '7') {
                        --i;
                        out += number(8, 3);
                    } else {
                        out += e;
                    }
            }
        }
        if (i >= s_.size()) return false;
        ++i;
        // The shell ends the text at a NUL, or drops it.
        if (out.find('\0') != std::string::npos) uncertain = true;
        w.lit(out, true);
        return true;
    }

    bool dollar(size_t& i, Word& w, bool quoted) {
        const size_t n = s_.size();
        const char next = i + 1 < n ? s_[i + 1] : '\0';
        if (s_.compare(i + 1, 2, "\\\n") == 0) uncertain = true;
        // $[...] is old arithmetic in bash and plain text in other shells.
        if (next == '[') uncertain = true;
        if (next == '(' && i + 2 < n && s_[i + 2] == '(') {
            const size_t end = closing(i + 3, '(', ')');
            if (end == std::string::npos || end + 1 >= n) return false;
            // Arithmetic is a number, which can't climb a folder, but evaluating it can run a
            // substitution: one written in it, or one held in a variable it names.
            w.parts.push_back({Part::Unknown, "arith:" + s_.substr(i + 3, end - i - 3), quoted});
            i = end + 2;
            return true;
        }
        if (next == '(') {
            const size_t end = closing(i + 2, '(', ')');
            if (end == std::string::npos) return false;
            w.parts.push_back({Part::Sub, s_.substr(i + 2, end - i - 2), quoted});
            i = end + 1;
            return true;
        }
        if (next == '{') {
            const size_t end = closing(i + 2, '{', '}');
            if (end == std::string::npos) return false;
            const std::string body = s_.substr(i + 2, end - i - 2);
            w.parts.push_back({isName(body) ? Part::Var : Part::Unknown, body, quoted});
            i = end + 1;
            return true;
        }
        if (next == '\'' && !quoted) {
            ++i;
            return ansiString(i, w);
        }
        // $"..." is a translated string: the $ is dropped and the quotes read as usual.
        if (next == '"' && !quoted) {
            ++i;
            return true;
        }
        if (isNameStart(next)) {
            size_t end = i + 1;
            while (end < n && isNameChar(s_[end])) ++end;
            if (s_.compare(end, 2, "\\\n") == 0) uncertain = true;
            w.parts.push_back({Part::Var, s_.substr(i + 1, end - i - 1), quoted});
            i = end;
            return true;
        }
        if (std::isdigit(static_cast<unsigned char>(next)) || std::string("@*#?$!-").find(next) != std::string::npos) {
            if (next != '\0') {
                w.parts.push_back({Part::Unknown, std::string(1, next), quoted});
                i += 2;
                return true;
            }
        }
        w.lit('$', quoted);
        ++i;
        return true;
    }

    bool word(size_t& i, Word& w) {
        const size_t n = s_.size();
        while (i < n) {
            const char c = s_[i];
            if (c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == ';' || c == '|' || c == '&' || c == ')') break;
            if (c == '(' && !w.parts.empty()) break;
            if ((c == '<' || c == '>') && i + 1 < n && s_[i + 1] == '(') {
                // Process substitution: the command runs, and the word is a pipe's name.
                const size_t end = closing(i + 2, '(', ')');
                if (end == std::string::npos) return false;
                w.parts.push_back({Part::Sub, s_.substr(i + 2, end - i - 2), true});
                w.parts.back().kind = Part::Sub;
                w.lit("/dev/fd/63", true);
                processSubstitution = true;
                i = end + 1;
                continue;
            }
            if (c == '<' || c == '>' || c == '(') break;
            if (c == '\\') {
                if (i + 1 >= n) {
                    ++i;
                    break;
                }
                if (s_[i + 1] != '\n') w.lit(s_[i + 1], true);
                i += 2;
            } else if (c == '\'') {
                const size_t end = s_.find('\'', i + 1);
                if (end == std::string::npos) return false;
                w.lit(s_.substr(i + 1, end - i - 1), true);
                i = end + 1;
            } else if (c == '"') {
                ++i;
                w.lit("", true);
                while (i < n && s_[i] != '"') {
                    const char q = s_[i];
                    if (q == '\\' && i + 1 < n && std::string("$`\"\\\n").find(s_[i + 1]) != std::string::npos) {
                        if (s_[i + 1] != '\n') w.lit(s_[i + 1], true);
                        i += 2;
                    } else if (q == '$') {
                        if (!dollar(i, w, true)) return false;
                    } else if (q == '`') {
                        if (!backtick(i, w, true)) return false;
                    } else {
                        w.lit(q, true);
                        ++i;
                    }
                }
                if (i >= n) return false;
                ++i;
            } else if (c == '$') {
                if (!dollar(i, w, false)) return false;
            } else if (c == '`') {
                if (!backtick(i, w, false)) return false;
            } else {
                w.lit(c, false);
                ++i;
            }
        }
        return true;
    }

public:
    bool processSubstitution = false;
    bool uncertain = false;  // the shell may read the text another way

    // Text the shell expands like the inside of double quotes (a heredoc body): its $ and ` parts.
    bool quotedText(Word& w) {
        for (size_t i = 0; i < s_.size();) {
            if (s_[i] == '\\' && i + 1 < s_.size()) {
                w.lit(s_[i + 1], true);
                i += 2;
            } else if (s_[i] == '$') {
                if (!dollar(i, w, true)) return false;
            } else if (s_[i] == '`') {
                if (!backtick(i, w, true)) return false;
            } else {
                w.lit(s_[i++], true);
            }
        }
        return true;
    }

private:
    const std::string& s_;
};

// ---------------------------------------------------------------------------
// Patterns: a field keeps `\` before every character that is not a live wildcard.
// ---------------------------------------------------------------------------

std::string escaped(const std::string& s) {
    std::string out;
    for (const char c : s) {
        if (std::string("*?[]{},\\~").find(c) != std::string::npos) out += '\\';
        out += c;
    }
    return out;
}

std::string unescaped(const std::string& pattern) {
    std::string out;
    for (size_t i = 0; i < pattern.size(); ++i) {
        if (pattern[i] == '\\' && i + 1 < pattern.size()) ++i;
        out += pattern[i];
    }
    return out;
}

bool hasWildcard(const std::string& pattern) {
    for (size_t i = 0; i < pattern.size(); ++i) {
        if (pattern[i] == '\\') ++i;
        else if (pattern[i] == '*' || pattern[i] == '?' || pattern[i] == '[') return true;
    }
    return false;
}

// fnmatch for one path component: * ? [set] and \ escapes.
bool matches(const std::string& p, size_t pi, const std::string& s, size_t si) {
    size_t starP = std::string::npos, starS = 0;
    while (si < s.size()) {
        bool ok = false;
        size_t advance = 1;
        if (pi < p.size()) {
            const char c = p[pi];
            if (c == '*') {
                starP = pi++;
                starS = si;
                continue;
            }
            if (c == '?') {
                ok = true;
            } else if (c == '[') {
                size_t j = pi + 1;
                const bool negate = j < p.size() && (p[j] == '!' || p[j] == '^');
                if (negate) ++j;
                bool hit = false, closed = false;
                for (size_t first = j; j < p.size(); ++j) {
                    if (p[j] == ']' && j > first) {
                        closed = true;
                        break;
                    }
                    char lo = p[j];
                    if (lo == '\\' && j + 1 < p.size()) lo = p[++j];
                    char hi = lo;
                    if (j + 2 < p.size() && p[j + 1] == '-' && p[j + 2] != ']') {
                        j += 2;
                        hi = p[j];
                        if (hi == '\\' && j + 1 < p.size()) hi = p[++j];
                    }
                    if (s[si] >= lo && s[si] <= hi) hit = true;
                }
                if (closed) {
                    ok = hit != negate;
                    advance = j - pi + 1;
                } else {
                    ok = s[si] == '[';
                }
            } else if (c == '\\' && pi + 1 < p.size()) {
                ok = p[pi + 1] == s[si];
                advance = 2;
            } else {
                ok = c == s[si];
            }
        }
        if (ok) {
            pi += advance;
            ++si;
        } else if (starP != std::string::npos) {
            pi = starP + 1;
            si = ++starS;
        } else {
            return false;
        }
    }
    while (pi < p.size() && p[pi] == '*') ++pi;
    return pi == p.size();
}

// {a,b} alternatives of a pattern (live braces only). False when there are too many.
bool expandBraces(const std::string& pattern, std::vector<std::string>& out, size_t depth = 0) {
    // Each list adds an alternative, so a pattern with more lists than this has too many.
    if (depth > kMaxAlternatives) return false;
    struct Brace {
        size_t open;
        size_t close = std::string::npos;
        std::vector<size_t> commas;
    };
    std::vector<Brace> braces;
    std::vector<size_t> unclosed;
    for (size_t i = 0; i < pattern.size(); ++i) {
        if (pattern[i] == '\\') {
            ++i;
        } else if (pattern[i] == '{') {
            unclosed.push_back(braces.size());
            braces.push_back({i});
        } else if (pattern[i] == ',' && !unclosed.empty()) {
            braces[unclosed.back()].commas.push_back(i);
        } else if (pattern[i] == '}' && !unclosed.empty()) {
            braces[unclosed.back()].close = i;
            unclosed.pop_back();
        }
    }
    // A brace that opens no list is a letter.
    std::string before;
    size_t from = 0;
    for (const Brace& brace : braces) {
        before.append(pattern, from, brace.open - from);
        from = brace.open + 1;
        if (brace.close == std::string::npos || brace.commas.empty()) {
            before += "\\{";
            continue;
        }
        std::vector<size_t> ends = brace.commas;
        ends.push_back(brace.close);
        for (const size_t end : ends) {
            if (!expandBraces(before + pattern.substr(from, end - from) + pattern.substr(brace.close + 1), out, depth + 1)) {
                return false;
            }
            from = end + 1;
        }
        return out.size() <= kMaxAlternatives;
    }
    out.push_back(before + pattern.substr(from));
    return out.size() <= kMaxAlternatives;
}

// ---------------------------------------------------------------------------
// What each program does with its words.
// ---------------------------------------------------------------------------

using Names = std::set<std::string>;

// Touch no file their words name.
const Names& inertPrograms() {
    static const Names names = {":", "true", "false", "echo", "printf", "pwd", "exit", "return", "break", "continue",
                                "shift", "wait", "times", "umask", "ulimit", "set", "shopt", "jobs", "fg", "bg",
                                "disown", "kill", "sleep", "seq", "date", "whoami", "id", "groups", "hostname", "uname",
                                "arch", "nproc", "uptime", "tty", "basename", "dirname", "expr", "tr", "cal",
                                "printenv", "which", "type", "getconf", "sw_vers", "logname", "clear"};
    return names;
}

// Read or change exactly the files their words name.
const Names& pathPrograms() {
    static const Names names = {
        "ls", "dir", "cat", "head", "tail", "wc", "stat", "file", "du", "df", "touch", "mkdir", "rmdir", "rm",
        "cp", "mv", "ln", "chmod", "chown", "chgrp", "tee", "sort", "uniq", "cut", "nl", "tac", "rev", "fold",
        "fmt", "comm", "paste", "join", "diff", "cmp", "md5", "md5sum", "shasum", "sha1sum", "sha256sum",
        "sha512sum", "cksum", "sum", "base64", "xxd", "od", "hexdump", "strings", "column", "expand", "unexpand",
        "realpath", "readlink", "tree", "grep", "egrep", "fgrep", "rg", "zcat", "gzcat", "gzip", "gunzip", "bzip2",
        "bunzip2", "xz", "unxz", "zip", "unzip", "tar", "truncate", "dd", "sed", "awk", "gawk", "mawk", "nawk",
        "find", "split", "csplit", "iconv", "pr", "shuf", "tsort", "look", "mktemp", "install", "unlink", "link",
        "b2sum", "numfmt"};
    return names;
}

// Change a file in place, so one with a second name elsewhere must not be among their words.
const Names& inPlaceWriters() {
    static const Names names = {"tee", "chmod", "chown", "chgrp", "truncate"};
    return names;
}

// Change the files their words name, or make new ones.
const Names& changingPrograms() {
    static const Names names = {"touch", "mkdir", "rmdir", "rm", "cp", "mv", "ln", "chmod", "chown", "chgrp", "tee",
                                "truncate", "dd", "sed", "split", "csplit", "mktemp", "install", "unlink", "link",
                                "gzip", "gunzip", "bzip2", "bunzip2", "xz", "unxz", "zip", "unzip", "tar"};
    return names;
}

// Make, move or delete every file their words name.
const Names& alteringPrograms() {
    static const Names names = {"rm", "rmdir", "unlink", "mv", "mkdir", "touch", "ln", "link"};
    return names;
}

// Programs that only ever read the files they name, whatever their flags: the only ones a
// read-only folder (a loaded skill's) is opened to. find qualifies without its actions.
const Names& pureReaders() {
    static const Names names = {"cat", "head", "tail", "wc", "ls", "dir", "grep", "egrep", "fgrep", "stat",
                                "du", "df", "realpath", "readlink", "basename", "dirname", "md5sum", "sha1sum",
                                "sha256sum", "sha512sum", "cksum", "nl", "diff", "cmp", "find", "cd", "pushd",
                                "chdir", "pwd", "echo", "printf", "test", "[", "[[", "true", "false", ":"};
    return names;
}

// Run by the shell itself, never looked up as a file.
const Names& shellBuiltins() {
    static const Names names = {":", "true", "false", "echo", "printf", "pwd", "exit", "return", "break", "continue",
                                "shift", "wait", "times", "umask", "ulimit", "set", "shopt", "jobs", "fg", "bg",
                                "disown", "kill", "test", "[", "[[", "cd", "pushd", "popd", "export", "declare",
                                "typeset", "local", "readonly", "unset", "read", "mapfile", "readarray", "getopts",
                                "eval", "trap", "source", ".", "alias", "type", "hash", "let", "command", "builtin",
                                "exec", "enable", "chdir"};
    return names;
}

// True for a variable that changes which program runs, how words are read, or what a checked
// program does beyond its own words (tar, zip, rg and git all take options or settings from one).
bool steers(const std::string& name) {
    static const Names names = {
        "PATH", "IFS", "BASH_ENV", "ENV", "LD_PRELOAD", "LD_LIBRARY_PATH",
        "LD_AUDIT", "DYLD_INSERT_LIBRARIES", "DYLD_LIBRARY_PATH", "DYLD_FRAMEWORK_PATH", "GCONV_PATH",
        "PROMPT_COMMAND", "PS4", "GLOBIGNORE", "SHELLOPTS", "BASHOPTS", "POSIXLY_CORRECT", "PYTHONSTARTUP",
        "PERL5OPT", "NODE_OPTIONS", "RUBYOPT", "PAGER", "EDITOR", "VISUAL", "LESSOPEN", "LESSCLOSE", "TAR_OPTIONS",
        "GREP_OPTIONS", "RIPGREP_CONFIG_PATH", "ZIPOPT", "UNZIP", "UNZIPOPT", "ZIPINFO", "GZIP", "BZIP2", "BZIP",
        "XZ_OPT", "XZ_DEFAULTS", "TMPDIR"};
    std::string upper = name;
    std::transform(upper.begin(), upper.end(), upper.begin(), [](unsigned char c) { return static_cast<char>(std::toupper(c)); });
    return names.count(upper) > 0 || upper.rfind("GIT_", 0) == 0;
}

// Run the words after their own options as a command.
const Names& wrapperPrograms() {
    static const Names names = {"nohup", "nice", "ionice", "timeout", "gtimeout", "time", "stdbuf", "setsid", "chrt",
                                "taskset", "caffeinate", "sudo", "doas", "unbuffer", "command", "builtin", "exec"};
    return names;
}

const Names& shellPrograms() {
    static const Names names = {"sh", "bash", "zsh", "dash", "ksh", "ash", "mksh"};
    return names;
}

// The language of a program that runs code it is handed, or "".
std::string interpreterLanguage(const std::string& name) {
    static const std::vector<std::pair<const char*, const char*>> prefixes = {
        {"python", "python"}, {"pypy", "python"}, {"node", "node"},     {"deno", "node"},    {"bun", "node"},
        {"perl", "perl"},     {"ruby", "ruby"},   {"php", "php"},       {"lua", "lua"},      {"rscript", "r"},
        {"osascript", "applescript"}, {"swift", "swift"}, {"tclsh", "tcl"}, {"wish", "tcl"}, {"julia", "julia"},
        {"pwsh", "powershell"}, {"powershell", "powershell"}, {"fish", "fish"}, {"csh", "csh"}, {"tcsh", "csh"},
        {"groovy", "groovy"}, {"jshell", "java"}, {"irb", "ruby"}, {"ipython", "python"}};
    if (name == "py") return "python";
    for (const auto& [prefix, language] : prefixes) {
        const std::string p = prefix;
        if (name.compare(0, p.size(), p) != 0) continue;
        // python3.12, lua5.4, node18: a version may follow, a longer word is another program.
        const std::string rest = name.substr(p.size());
        if (rest.find_first_not_of("0123456789.") == std::string::npos) return language;
    }
    return "";
}

// Reach another computer whatever their words are (a local target aside).
const Names& networkPrograms() {
    static const Names names = {
        "nc", "ncat", "netcat", "socat", "telnet", "ssh", "scp", "sftp", "ftp", "tftp", "lftp", "rsync", "rclone",
        "mosh", "nmap", "ping", "ping6", "traceroute", "traceroute6", "tracepath", "mtr", "dig", "nslookup", "host",
        "whois", "drill", "gh", "glab", "hub", "yt-dlp", "youtube-dl", "aria2c", "axel", "lynx", "links", "w3m",
        "elinks", "http", "https", "xh", "curlie", "websocat", "grpcurl", "smbclient", "mail", "mailx", "sendmail",
        "msmtp", "nscurl", "dns-sd", "iperf", "iperf3", "aws", "gcloud", "az", "gsutil", "s3cmd", "kubectl",
        "wget", "wget2", "curl", "fetch"};
    return names;
}

// The fetchers whose target decides: the caller judges their command line, with its flags.
const Names& fetchPrograms() {
    static const Names names = {"curl", "wget", "wget2", "fetch"};
    return names;
}

// `t` is the long option `option`, however it is spelled, or one that starts with it.
bool longIs(const std::string& t, const std::string& option) {
    return t.rfind(option, 0) == 0 || gaia::detail::mayBeLongOption(t, option);
}

// True when the option `t` takes the next word as its value: it is in `valued` (a long one under any spelling).
bool takesNextWord(const std::string& t, const Names& valued) {
    if (valued.count(t)) return true;
    if (t.rfind("--", 0) != 0 || t.find('=') != std::string::npos) return false;
    return std::any_of(valued.begin(), valued.end(),
                       [&](const std::string& option) { return gaia::detail::mayBeLongOption(t, option); });
}

bool isLocalHost(std::string host) {
    const size_t scheme = host.find("://");
    if (scheme != std::string::npos) host.erase(0, scheme + 3);
    host = host.substr(0, host.find_first_of("/?#"));
    const size_t user = host.rfind('@');
    if (user != std::string::npos) host.erase(0, user + 1);
    if (!host.empty() && host[0] == '[') {
        host = host.substr(1, host.find(']') == std::string::npos ? std::string::npos : host.find(']') - 1);
    } else if (std::count(host.begin(), host.end(), ':') == 1) {
        host.erase(host.find(':'));
    }
    host = gaia::detail::lowerAscii(std::move(host));
    return host == "localhost" || host == "::1" || host == "0.0.0.0" || host.rfind("127.", 0) == 0;
}

// True for sed commands that only edit the text: no w, r or e, which write, read or run something else.
bool sedScriptIsPlain(const std::string& script) {
    size_t i = 0;
    const size_t n = script.size();
    const auto skipDelimited = [&](char delimiter) {
        for (; i < n && script[i] != delimiter; ++i) {
            if (script[i] == '\\') {
                ++i;
            } else if (script[i] == '[') {
                size_t j = i + 1;
                if (j < n && script[j] == '^') ++j;
                if (j < n && script[j] == ']') ++j;
                while (j < n && script[j] != ']') ++j;
                if (j < n) i = j;
            } else if (script[i] == '\n') {
                return false;
            }
        }
        if (i >= n) return false;
        ++i;
        return true;
    };
    const auto address = [&] {
        if (i < n && (std::isdigit(static_cast<unsigned char>(script[i])) || script[i] == '$')) {
            while (i < n && (std::isdigit(static_cast<unsigned char>(script[i])) || script[i] == '$' || script[i] == '~')) ++i;
            return true;
        }
        if (i < n && script[i] == '/') {
            ++i;
            if (!skipDelimited('/')) return false;
        } else if (i + 1 < n && script[i] == '\\') {
            const char d = script[i + 1];
            i += 2;
            if (!skipDelimited(d)) return false;
        } else {
            return true;
        }
        while (i < n && (script[i] == 'I' || script[i] == 'M')) ++i;
        return true;
    };
    while (i < n) {
        while (i < n && (script[i] == ' ' || script[i] == '\t' || script[i] == ';' || script[i] == '\n')) ++i;
        if (i >= n) break;
        if (!address()) return false;
        while (i < n && script[i] == ' ') ++i;
        if (i < n && script[i] == ',') {
            ++i;
            if (i < n && (script[i] == '+' || script[i] == '~')) ++i;
            if (!address()) return false;
        }
        while (i < n && (script[i] == ' ' || script[i] == '!')) ++i;
        if (i >= n) return false;
        const char command = script[i++];
        if (command == 's' || command == 'y') {
            if (i >= n) return false;
            const char d = script[i++];
            if (d == '\\' || d == '\n' || !skipDelimited(d) || !skipDelimited(d)) return false;
            for (; i < n && script[i] != ';' && script[i] != '}' && script[i] != '\n'; ++i) {
                if (std::string("gpIiMm0123456789 ").find(script[i]) == std::string::npos) return false;
            }
        } else if (std::string("dDgGhHnNpPxz=lqQ").find(command) != std::string::npos) {
            while (i < n && (std::isdigit(static_cast<unsigned char>(script[i])) || script[i] == ' ')) ++i;
            if (i < n && script[i] != ';' && script[i] != '}' && script[i] != '\n') return false;
        } else if (command == '{' || command == '}') {
            continue;
        } else if (command == 'a' || command == 'i' || command == 'c' || command == '#' || command == 'b' ||
                   command == 't' || command == 'T' || command == ':') {
            const bool text = command == 'a' || command == 'i' || command == 'c' || command == '#';
            while (i < n && script[i] != '\n' && (text || script[i] != ';')) {
                if (script[i] == '\\' && i + 1 < n) ++i;
                ++i;
            }
        } else {
            return false;
        }
    }
    return true;
}

// True for an awk program that only reads its input and prints: no command, no file of its own choosing.
bool awkProgramIsPlain(const std::string& program) {
    bool printing = false;
    char previous = '{';
    for (size_t i = 0; i < program.size(); ++i) {
        const char c = program[i];
        if (c == '"') {
            for (++i; i < program.size() && program[i] != '"'; ++i) {
                if (program[i] == '\\') ++i;
            }
            previous = '"';
            continue;
        }
        if (c == '/' && std::string("(,{};~!&|=\n").find(previous) != std::string::npos) {
            for (++i; i < program.size() && program[i] != '/'; ++i) {
                if (program[i] == '\\') ++i;
            }
            previous = '/';
            continue;
        }
        if (c == '#') {
            i = (std::min)(program.find('\n', i), program.size());
            continue;
        }
        if (c == ';' || c == '{' || c == '}' || c == '\n') printing = false;
        if (c == '@') return false;
        if (c == '|' && !(i + 1 < program.size() && program[i + 1] == '|') && !(i > 0 && program[i - 1] == '|')) return false;
        if (c == '>' && printing) return false;
        if (isNameStart(c) && !(i > 0 && isNameChar(program[i - 1]))) {
            size_t end = i;
            while (end < program.size() && isNameChar(program[end])) ++end;
            const std::string name = program.substr(i, end - i);
            for (const char* bad : {"system", "getline", "ARGV", "ARGC", "close", "ENVIRON", "PROCINFO"}) {
                if (name == bad) return false;
            }
            if (name == "print" || name == "printf") printing = true;
            i = end - 1;
            previous = 'a';
            continue;
        }
        if (c != ' ' && c != '\t') previous = c;
    }
    return true;
}

// A program's name for a message a person reads: a plain name as written, anything else (a path
// with spaces, a name with a hidden character in it) as "this program".
std::string named(const std::string& program) {
    static const std::string plain = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-.+/";
    return !program.empty() && program.size() <= 80 && program.find_first_not_of(plain) == std::string::npos
               ? program
               : "this program";
}

std::string quotedForShell(const std::string& word) {
    if (!word.empty() && word.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
                                                "_-./:=@%+,") == std::string::npos) {
        return word;
    }
    std::string out = "'";
    for (const char c : word) out += c == '\'' ? std::string("'\\''") : std::string(1, c);
    return out + "'";
}

// ---------------------------------------------------------------------------
// The judge: walks the command the way the shell would run it.
// ---------------------------------------------------------------------------

struct Value {
    std::vector<std::string> values;  // every value the variable may hold when read
    bool unknown = false;
};

struct State {
    std::vector<std::string> folders;  // every folder the shell may be standing in
    bool folderUnknown = false;
    bool movedSurely = false;  // the last cd named a folder that is there, so it will not fail
    std::map<std::string, Value> vars;
};

std::vector<std::string> merged(std::vector<std::string> a, const std::vector<std::string>& b) {
    for (const auto& f : b) {
        if (std::find(a.begin(), a.end(), f) == a.end()) a.push_back(f);
    }
    return a;
}

// Quoted text as the shell would read it back: in single quotes, or double quotes when it holds one.
std::string requoted(const std::string& text) {
    if (text.find('\'') == std::string::npos) return "'" + text + "'";
    std::string s = "\"";
    for (const char c : text) {
        if (c == '"' || c == '\\' || c == '$' || c == '`') s += '\\';
        s += c;
    }
    return s + "\"";
}

// A word as the shell reads it, for quoting a command back: quoted text stays quoted.
std::string written(const Word& w) {
    std::string s;
    for (const auto& p : w.parts) {
        std::string part;
        switch (p.kind) {
            case Part::Lit:
                // An empty quoted part only marks the word quoted; it stands alone only as ''.
                if (p.quoted && p.text.empty() && w.parts.size() > 1) continue;
                s += p.quoted ? requoted(p.text) : p.text;
                continue;
            case Part::Var: part = "$" + p.text; break;
            case Part::Sub: part = "$(" + p.text + ")"; break;
            case Part::Unknown:
                if (p.text.rfind("arith:", 0) == 0) part = "$((" + p.text.substr(6) + "))";
                else if (p.text.size() == 1) part = "$" + p.text;
                else if (!p.text.empty()) part = "${" + p.text + "}";
                break;
        }
        s += p.quoted && !part.empty() ? "\"" + part + "\"" : part;
    }
    return s;
}

struct Field {
    std::string pattern;
    bool unknown = false;
    bool wildcard = false;
    std::string text() const { return unescaped(pattern); }
};

// True for a certutil invocation hashing a file, by bare name or by path: the caller passes the
// basename as it computed it (lowercased, .exe set aside).
bool isCertutilHashfile(const std::string& baseName, const std::vector<Field>& fields, size_t from) {
    return baseName == "certutil" &&
           std::any_of(fields.begin() + static_cast<long>(from) + 1, fields.end(), [](const Field& f) {
               return !f.unknown && gaia::detail::lowerAscii(f.text()) == "-hashfile";
           });
}

class Judge {
    using PathUse = Workspace::PathUse;

public:
    Judge(const Workspace* ws, const std::map<std::string, std::string>& env, ShellJudgement& out,
          std::vector<ShellScriptInvocation>* invocations, const std::string& start,
          const std::function<bool(const std::string&)>& outsideShare)
        : ws_(ws), env_(env), out_(out), invocations_(invocations), start_(start), outsideShare_(outsideShare) {
        // The folders programs are looked up in, as this process will hand them to the shell.
        searchPath_ = searchPathFolders(getEnvVar("PATH"));
#ifdef _WIN32
        // Git Bash adds .exe whatever PATHEXT says.
        endings_.push_back(".exe");
        for (auto& ending : gaia::detail::splitNonEmpty(programExtensions(), ';')) endings_.push_back(std::move(ending));
#endif
    }

    bool branches() const { return control_; }

    void script(const std::string& text, State& st, int depth) {
        if (depth > kMaxDepth) {
            hide("it nests commands too deep to read");
            return;
        }
        if (depth > 0) out_.compound = true;
        std::vector<Token> tokens;
        Lexer lexer(text);
        const bool closed = lexer.run(tokens);
        if (lexer.uncertain) out_.uncertain = out_.unlisted = true;
        if (!closed) {
            hide("its quoting can't be read");
            return;
        }
        if (lexer.processSubstitution) out_.compound = out_.unlisted = true;
        depth_ = depth;
        size_t i = 0;
        list(tokens, i, st, false);
        depth_ = depth;
    }

private:
    // --- findings ---------------------------------------------------------

    void opaque(const std::string& why) {
        out_.writes.complete = false;
        if (!out_.opaque.empty()) return;
        out_.opaque = why;
        out_.opaqueAt = current_;
    }
    void hide(const std::string& why) {
        out_.unlisted = true;
        if (out_.hidden.empty()) out_.hidden = why;
        opaque(why);
    }
    void network(const std::string& program) {
        if (out_.network.empty()) out_.network = program;
    }
    void outside(const std::string& word, const std::string& real, const std::string& why = "",
                 PathUse use = PathUse::File) {
        if (!out_.outsideWord.empty()) return;
        out_.outsideWord = word;
        out_.outsidePath = real;
        out_.outsideWhy = why;
        out_.outsideMention = use == PathUse::PossibleMention;
    }

    // --- variables --------------------------------------------------------

    Value lookup(const std::string& name, const State& st) const {
        const auto it = st.vars.find(name);
        if (it != st.vars.end()) return it->second;
        if (name == "PWD") return st.folderUnknown ? Value{{}, true} : Value{st.folders, false};
        for (const char* number : {"RANDOM", "SECONDS", "LINENO", "UID", "EUID", "PPID", "BASHPID", "SRANDOM",
                                   "EPOCHSECONDS", "COLUMNS", "LINES", "SHLVL"}) {
            if (name == number) return {{"0"}, false};
        }
        // bash sets these itself: `_` is the last word of the command before.
        if (name == "_" || name == "OLDPWD" || name == "REPLY" || name == "IFS" || name == "PIPESTATUS" ||
            name.rfind("BASH", 0) == 0) {
            return {{}, true};
        }
        const auto mine = env_.find(name);
        if (mine != env_.end()) return {{mine->second}, false};
        // Not set anywhere this check can see: the shell or the command may give it a value.
        std::string inherited;
        if (readEnvVar(name.c_str(), inherited)) return {{inherited}, false};
        // A Windows app usually has no HOME; the session gives the shell this one.
        if (name == "HOME") inherited = shellHomeFallback();
        return inherited.empty() ? Value{{}, true} : Value{{inherited}, false};
    }

    // True when evaluating arithmetic text could run a command: a substitution in it, or in a variable it names.
    bool arithmeticRuns(const std::string& text, const State& st) const {
        if (text.find("$(") != std::string::npos || text.find('`') != std::string::npos) return true;
        for (size_t i = 0; i < text.size(); ++i) {
            if (!isNameStart(text[i]) || (i > 0 && isNameChar(text[i - 1]))) continue;
            size_t end = i;
            while (end < text.size() && isNameChar(text[end])) ++end;
            const auto it = st.vars.find(text.substr(i, end - i));
            const auto exported = env_.find(text.substr(i, end - i));
            std::vector<std::string> values;
            if (it != st.vars.end()) {
                if (it->second.unknown) return true;
                values = it->second.values;
            } else if (exported != env_.end()) {
                values.push_back(exported->second);
            } else if (std::string inherited; readEnvVar(text.substr(i, end - i).c_str(), inherited)) {
                values.push_back(inherited);
            }
            for (const auto& v : values) {
                if (v.find_first_of("$`[") != std::string::npos) return true;
            }
            i = end;
        }
        return false;
    }

    void assign(State& st, const std::string& name, const Value& value) {
        if (steers(name)) opaque("it sets " + name + ", which changes what its later commands do");
        auto it = st.vars.find(name);
        if (it == st.vars.end()) {
            st.vars[name] = value;
            return;
        }
        // An assignment may be skipped (a && x=1), so the old value stays possible.
        it->second.unknown = it->second.unknown || value.unknown;
        for (const auto& v : value.values) {
            if (std::find(it->second.values.begin(), it->second.values.end(), v) == it->second.values.end()) {
                it->second.values.push_back(v);
            }
        }
        if (it->second.values.size() > kMaxAlternatives) it->second = {{}, true};
    }

    // --- expansion --------------------------------------------------------

    // The fields a word becomes. `subs` collects the commands it runs on the way.
    std::vector<Field> expand(const Word& word, const State& st, std::vector<std::string>& subs, bool split = true) {
        std::vector<std::string> alternatives = {""};
        bool anyQuoted = false;
        for (size_t p = 0; p < word.parts.size(); ++p) {
            const Part& part = word.parts[p];
            anyQuoted = anyQuoted || part.quoted;
            std::vector<std::string> pieces;
            if (part.kind == Part::Lit) {
                std::string text = part.quoted ? escaped(part.text) : part.text;
                // ~ and ~/x at the start of a word are the home folder.
                if (p == 0 && !part.quoted && !text.empty() && text[0] == '~' && (text.size() == 1 || text[1] == '/')) {
                    const Value home = lookup("HOME", st);
                    if (home.unknown || home.values.empty() || home.values[0].empty()) {
                        pieces.push_back(std::string(1, kUnknown));
                    } else {
                        for (const auto& h : home.values) pieces.push_back(escaped(h) + text.substr(1));
                    }
                } else {
                    pieces.push_back(text);
                }
            } else if (part.kind == Part::Var) {
                const Value value = lookup(part.text, st);
                if (value.unknown) pieces.push_back(std::string(1, kUnknown));
                for (const auto& v : value.values) {
                    if (part.quoted || !split) {
                        pieces.push_back(escaped(v));
                        continue;
                    }
                    // Unquoted: the value is split at spaces and its wildcards are live.
                    std::string piece;
                    for (const char c : v) {
                        if (c == ' ' || c == '\t' || c == '\n') {
                            if (piece.empty() || piece.back() != kBreak) piece += kBreak;
                        } else if (c == '\\' || c == '{' || c == '}' || c == ',' || c == '~') {
                            piece += '\\';
                            piece += c;
                        } else {
                            piece += c;
                        }
                    }
                    pieces.push_back(piece);
                }
                if (pieces.empty()) pieces.push_back("");
            } else if (part.kind == Part::Unknown && part.text.rfind("arith:", 0) == 0) {
                if (arithmeticRuns(part.text.substr(6), st)) hide("it does arithmetic on text that can run a command");
                pieces.push_back("0");
            } else {
                if (part.kind == Part::Sub) subs.push_back(part.text);
                else if (part.text.find("$(") != std::string::npos || part.text.find('`') != std::string::npos) {
                    hide("it uses an expansion that runs a command GAIA can't read");
                }
                pieces.push_back(std::string(1, kUnknown));
            }
            std::vector<std::string> next;
            for (const auto& a : alternatives) {
                for (const auto& piece : pieces) {
                    if (next.size() > kMaxAlternatives) break;
                    next.push_back(a + piece);
                }
            }
            alternatives = std::move(next);
        }
        std::vector<Field> fields;
        if (alternatives.size() > kMaxAlternatives) {
            fields.push_back({"", true, false});
            return fields;
        }
        for (const auto& alternative : alternatives) {
            std::vector<std::string> braced;
            if (!expandBraces(alternative, braced)) {
                fields.push_back({"", true, false});
                continue;
            }
            for (const auto& b : braced) {
                size_t from = 0;
                for (;;) {
                    const size_t stop = b.find(kBreak, from);
                    const std::string field = b.substr(from, stop == std::string::npos ? stop : stop - from);
                    if (!field.empty() || anyQuoted) {
                        fields.push_back({field, field.find(kUnknown) != std::string::npos, hasWildcard(field)});
                    }
                    if (stop == std::string::npos) break;
                    from = stop + 1;
                }
            }
        }
        multi_ = alternatives.size() > 1;
        return fields;
    }

    // --- paths ------------------------------------------------------------

    // `text` as a path from `base`, spelled without . and .. (links are not followed).
    static std::string joined(const std::string& base, const std::string& text) {
        const fs::path p = fs::u8path(text);
        return (p.has_root_directory() ? p : fs::u8path(base) / p).lexically_normal().generic_u8string();
    }

    static bool isAbsolute(const std::string& p) {
        return !p.empty() && (p[0] == '/' || p[0] == '\\' ||
                              (p.size() > 2 && std::isalpha(static_cast<unsigned char>(p[0])) && p[1] == ':'));
    }

    bool offLimits(const std::string& path) const {
        return ws_ ? ws_->outsideShare(path) : detail::offLimitsShare(path, start_, outsideShare_);
    }

    // Asked before every lookup of a path the command names.
    bool mayLook(const std::string& path) const {
        if (offLimits(path)) return false;
        if (const auto& watch = detail::beforeShellLookup()) watch(path);
        return true;
    }

    // Every existing path a wildcard pattern matches under `base`. False when there are too many to check.
    bool glob(const std::string& base, const std::string& pattern, std::vector<std::string>& found) {
        std::vector<std::string> components;
        std::string current;
        for (size_t i = 0; i < pattern.size(); ++i) {
            if (pattern[i] == '\\' && i + 1 < pattern.size()) {
                current += pattern[i];
                current += pattern[++i];
            } else if (pattern[i] == '/') {
                components.push_back(current);
                current.clear();
            } else {
                current += pattern[i];
            }
        }
        components.push_back(current);
        std::vector<std::string> at = {isAbsolute(unescaped(pattern)) ? std::string("/") : base};
        for (size_t c = 0; c < components.size(); ++c) {
            const std::string& component = components[c];
            if (component.empty()) continue;
            std::vector<std::string> next;
            if (!hasWildcard(component)) {
                for (const auto& dir : at) next.push_back((fs::u8path(dir) / fs::u8path(unescaped(component))).u8string());
            } else {
                for (const auto& dir : at) {
                    if (!mayLook(dir)) {
                        if (ws_) continue;  // refused by place()
                        return false;
                    }
                    std::error_code ec;
                    // .* also matches the folder above.
                    if (component[0] == '.' && matches(component, 0, "..", 0)) next.push_back(dir + "/..");
                    for (fs::directory_iterator it(fs::u8path(dir), fs::directory_options::skip_permission_denied, ec), end;
                         !ec && it != end; it.increment(ec)) {
                        if (++entriesSeen_ > kMaxDirEntries) return false;
                        const std::string name = it->path().filename().u8string();
                        if (name[0] == '.' && component[0] != '.') continue;
                        if (matches(component, 0, name, 0)) next.push_back((fs::u8path(dir) / fs::u8path(name)).u8string());
                    }
                    if (next.size() > kMaxMatches) return false;
                }
            }
            at = std::move(next);
        }
        found.insert(found.end(), at.begin(), at.end());
        return found.size() <= kMaxMatches;
    }

    // True when `folder` is one the shell looks programs up in.
    bool onSearchPath(const std::string& folder, const std::string& base) const {
#ifdef _WIN32
        // PATH is long on Windows and a command can write many files, so each folder is opened once.
        std::set<std::string>& keys = searchPathKeys_[base];
        if (keys.empty()) {
            for (const auto& entry : searchPath_) {
                keys.insert(pathKey(isAbsolute(entry) ? fs::u8path(entry) : fs::u8path(base) / fs::u8path(entry)));
            }
        }
        return keys.count(pathKey(fs::u8path(folder))) > 0;
#else
        std::error_code ec;
        for (const auto& entry : searchPath_) {
            const fs::path dir = entry.empty() || !isAbsolute(entry) ? fs::u8path(base) / fs::u8path(entry) : fs::u8path(entry);
            if (fs::equivalent(dir, fs::u8path(folder), ec) && !ec) return true;
        }
        return false;
#endif
    }

    // True when `dir` holds a file called `name`.
    bool holdsFile(const fs::path& dir, const std::string& name) const {
        std::error_code ec;
#ifdef _WIN32
        // Listed once, since a long command looks up many programs in every folder on PATH.
        const auto key = [](std::wstring s) {
            for (wchar_t& c : s) c = c >= L'A' && c <= L'Z' ? c + 32 : c;
            return s;
        };
        const auto [at, added] = filesIn_.try_emplace(dir.native());
        if (added) {
            for (fs::directory_iterator it(dir, ec), end; !ec && it != end; it.increment(ec)) {
                at->second.insert(key(it->path().filename().native()));
            }
        }
        return at->second.count(key(fs::u8path(name).native())) > 0;
#else
        return fs::exists(dir / fs::u8path(name), ec);
#endif
    }

    // True when the shell would run a file inside the allowed folders for this bare program name.
    bool runsFromWorkspace(const std::string& program, const State& st) const {
        for (const auto& entry : searchPath_) {
            const bool relative = entry.empty() || !isAbsolute(entry);
            for (const auto& base : relative ? st.folders : std::vector<std::string>{""}) {
                const fs::path dir = relative ? fs::u8path(base) / fs::u8path(entry) : fs::u8path(entry);
                for (const auto& ending : endings_) {
                    if (!holdsFile(dir, program + ending)) continue;
                    const Workspace::Place where = ws_->locate((dir / fs::u8path(program + ending)).u8string(), "");
                    return where.allowed && !where.system;
                }
            }
        }
        return false;
    }

    // The folder of the virtual environment `program` runs from: <venv>/bin/python* (on
    // Windows also <venv>\Scripts\python*) beside <venv>/pyvenv.cfg. "" when it is not one.
    std::string venvRoot(const std::string& program, const State& st) const {
        if (!ws_ || st.folderUnknown) return "";
        const fs::path name = fs::u8path(program).filename();
        if (name.u8string().rfind("python", 0) != 0) return "";
        const bool absolute = isAbsolute(program);
        const std::vector<std::string> bases = absolute ? std::vector<std::string>{""} : st.folders;
        std::error_code ec;
        for (const auto& base : bases) {
            const fs::path link = absolute ? fs::u8path(program) : fs::u8path(base) / fs::u8path(program);
            const fs::path bin = link.parent_path();
            if (!mayLook(link.u8string())) continue;
            if (!isVenvScriptsFolder(bin.filename().u8string()) ||
                !fs::is_regular_file(bin.parent_path() / "pyvenv.cfg", ec)) {
                continue;
            }
            const fs::path root = fs::weakly_canonical(bin.parent_path(), ec);
            if (!ec) return root.u8string();
        }
        return "";
    }

    // A project venv's python: a link in <venv>/bin beside pyvenv.cfg, inside the folders,
    // to an interpreter outside them. It is run like a program on PATH, never opened.
    bool venvPython(const std::string& program, const State& st) const {
        if (!ws_ || st.folderUnknown) return false;
        const fs::path name = fs::u8path(program).filename();
        if (name.u8string().rfind("python", 0) != 0) return false;
        const bool absolute = isAbsolute(program);
        const std::vector<std::string> bases = absolute ? std::vector<std::string>{""} : st.folders;
        if (bases.empty()) return false;
        std::error_code ec;
        for (const auto& base : bases) {
            const fs::path link = absolute ? fs::u8path(program) : fs::u8path(base) / fs::u8path(program);
            if (!mayLook(link.u8string()) || !fs::is_symlink(link, ec)) return false;
            const Workspace::Place bin = ws_->locate(link.parent_path().u8string(), "");
            if (!bin.allowed || bin.system || bin.real.empty()) return false;
            const fs::path binReal = fs::u8path(bin.real);
            if (!isVenvScriptsFolder(binReal.filename().u8string()) ||
                !fs::is_regular_file(binReal.parent_path() / "pyvenv.cfg", ec)) {
                return false;
            }
            const fs::file_status target = fs::status(link, ec);
            if (ec || !fs::is_regular_file(target) || (target.permissions() & fs::perms::owner_exec) == fs::perms::none) {
                return false;
            }
        }
        return true;
    }

    void place(const std::string& path, const std::string& base, const std::string& word, bool onePlace, bool write,
               PathUse use = PathUse::File) {
        const Workspace::Place where = ws_->locate(path, base, use);
        // A folder that may only be read (a loaded skill's) is outside to any program but a pure reader.
        if (!where.allowed || ((write || changing_ || !reader_) && !where.system && ws_->readOnlyAt(where.real))) {
            outside(word, onePlace ? where.real : "", "", use);
            return;
        }
        // A file put where programs are looked up becomes the program a later, checked command runs.
        if ((write || changing_) && !where.system) {
            const fs::path real = fs::u8path(where.real);
            if (onSearchPath(real.u8string(), base) || onSearchPath(real.parent_path().u8string(), base)) {
                opaque("it changes a folder that programs are run from");
            }
        }
        if (!write || where.system || !out_.outsideWord.empty()) return;
        const std::string shared = ws_->sharedFileRefusal(where.real);
        if (shared.empty()) return;
        outside(word, "");
        out_.refusal = ws_->sharedFileRefusal(word);
    }

    // Every place `field` names, for ShellWrites. A wildcard is what it matches now.
    std::vector<std::string> placesOf(const Field& field, const State& st) {
        std::vector<std::string> places;
        const std::string text = field.unknown ? "" : field.text();
        if (field.unknown || (st.folderUnknown && !isAbsolute(text)) || (!text.empty() && text[0] == '~')) {
            out_.writes.complete = false;
            return places;
        }
        for (const auto& base : st.folders) {
            if (!field.wildcard) places.push_back(joined(base, text));
            else if (!glob(base, field.pattern, places)) out_.writes.complete = false;
        }
        for (auto& place : places) {
            while (place.size() > 1 && place.back() == '/' && place[place.size() - 2] != ':') place.pop_back();
        }
        return places;
    }

    // Whether path() will see everything this program changes, and where cp and mv put things.
    void noteWrites(const std::string& name, const std::vector<Field>& fields, size_t from, const State& st) {
        // Only the Undo planner asks for invocations. Keep the normal shell
        // judgement opaque even when Black can report individual rewrites.
        if (invocations_) {
            size_t tool = from;
            if (interpreterLanguage(name) == "python" && from + 2 < fields.size() && fields[from + 1].text() == "-m")
                tool += 2;
            if ((tool == from ? name : fields[tool].text()) == "black") {
                out_.writes.complete = false;
                for (size_t i = tool + 1; i < fields.size(); ++i) {
                    const auto arg = fields[i].text();
                    if (arg == "--check" || arg == "--diff" || arg == "--help" || arg == "--version") return;
                }
                for (size_t i = tool + 1; i < fields.size(); ++i) {
                    if (isOption(fields[i]) || fields[i].text() == "-" || fields[i].unknown) continue;
                    for (const auto& base : st.folders)
                        invocations_->push_back({"black", joined(base, fields[i].text()), base});
                }
                return;
            }
        }
        // Programs whose every change is a file they name, with the options that keep it so.
        static const std::map<std::string, std::string> letters = {
            {"rm", "rRfivdI"}, {"unlink", ""}, {"rmdir", "pv"}, {"mv", "finuv"},    {"cp", "rRafinupvPdL"},
            {"touch", "acm"},  {"mkdir", "pv"}, {"tee", "ai"},  {"echo", "*"},      {"printf", "*"},
            {"cat", "*"},      {"ls", "*"},     {"pwd", "*"},   {"cd", "*"},        {"true", "*"},
            {"false", "*"},    {"test", "*"},   {"[", "*"},     {"head", "*"},      {"tail", "*"},
            {"wc", "*"},       {"grep", "*"},   {"stat", "*"},  {"basename", "*"},  {"dirname", "*"},
            {"sleep", "*"},    {"sed", "*"}};
        static const Names words = {"--recursive", "--force", "--verbose", "--append", "--no-clobber"};
        const auto known = letters.find(name);
        if (known == letters.end()) {
            out_.writes.complete = false;
            return;
        }
        std::vector<Field> operands;
        bool only = false;
        for (size_t i = from + 1; i < fields.size(); ++i) {
            if (only || !isOption(fields[i])) {
                operands.push_back(fields[i]);
                continue;
            }
            const std::string t = fields[i].text();
            if (t == "--") only = true;
            else if (known->second == "*" || words.count(t) || (name == "mkdir" && t == "--parents")) continue;
            else if (t[1] == '-' || t.find_first_not_of(known->second, 1) != std::string::npos) out_.writes.complete = false;
        }
        if ((name != "cp" && name != "mv") || operands.size() < 2) return;
        std::vector<std::string> names;
        for (size_t i = 0; i + 1 < operands.size(); ++i) {
            // `cp -r src/. dst` puts the contents, not the folder, in dst.
            const std::string text = operands[i].unknown ? "" : operands[i].text();
            const std::string last = text.substr(text.find_last_of('/') == std::string::npos ? 0 : text.find_last_of('/') + 1);
            if (last == "." || last == "..") names.push_back("");
            for (const auto& source : placesOf(operands[i], st)) names.push_back(fs::u8path(source).filename().u8string());
        }
        for (const auto& dest : placesOf(operands.back(), st)) out_.writes.into.emplace_back(dest, names);
    }

    // A word a program treats as a file or folder.
    void path(const Field& field, const State& st, bool write = false, PathUse use = PathUse::File) {
        if (write || alters_) {
            auto& list = makes_ ? out_.writes.made : out_.writes.paths;
            for (auto& place : placesOf(field, st)) list.push_back(std::move(place));
        }
        if (write && !field.unknown && !field.wildcard && out_.written.size() < 64) {
            for (const auto& base : st.folders) out_.written.push_back(joined(base, field.text()));
        }
        if ((write || alters_) && !field.unknown) {
            std::string target = field.text();
            if (field.wildcard) {
                const std::string fixed = field.pattern.substr(0, field.pattern.find_first_of("*?["));
                const size_t slash = fixed.rfind('/');
                target = slash == std::string::npos ? std::string(".") : unescaped(fixed.substr(0, slash + 1));
            }
            for (const auto& base : st.folders) {
                const std::string place = joined(base, target);
                // /dev/null and the standard streams are not files in a folder.
                if (place.rfind("/dev/", 0) == 0 && !Workspace::isGitBashDevicePath(place)) continue;
                out_.changed.push_back(place);
            }
        }
        if (!ws_) return;
        if (field.unknown) {
            opaque("a file name in it is worked out while the command runs");
            return;
        }
        const std::string text = field.text();
        if (text.empty() || text == "-" || text.find("://") != std::string::npos) return;
        if (text[0] == '~' && field.pattern[0] != '\\') {
            outside(text, "", "It names another user's home folder.");
            return;
        }
        const bool absolute = isAbsolute(text);
        if (!absolute && st.folderUnknown) {
            opaque("it changes folder to one worked out while the command runs");
            return;
        }
        const std::vector<std::string> bases = absolute ? std::vector<std::string>{""} : st.folders;
        for (const auto& base : bases) {
            if (!field.wildcard) {
                place(text, base, text, true, write, use);
                continue;
            }
            // The folder the wildcard is read from, then everything it matches now. That folder is one
            // place, so a folder outside can be asked about as it is without the wildcard.
            std::string prefix = field.pattern.substr(0, field.pattern.find_first_of("*?["));
            const size_t slash = prefix.rfind('/');
            prefix = slash == std::string::npos ? std::string(".") : unescaped(prefix.substr(0, slash + 1));
            // A root (/, C:\) is no one place to ask about: the card never offers a whole disk.
            const fs::path prefixPath = fs::u8path(prefix);
            place(prefix, base, text, !(prefixPath.has_root_path() && prefixPath.relative_path().empty()), false);
            std::vector<std::string> found;
            if (!glob(base, field.pattern, found)) {
                opaque("a wildcard in it matches too many files to check");
                return;
            }
            for (const auto& match : found) place(match, base, text, false, write);
        }
    }

    // True when a walk that follows links from `field` (a folder) stays inside.
    void followedTree(const Field& field, const State& st) {
        if (!ws_ || field.unknown) return;
        for (const auto& base : st.folders) {
            const Workspace::Place where = ws_->locate(field.text(), base);
            if (where.allowed && !where.system && !ws_->linksStayInside(where.real)) {
                outside(field.text(), "", "It holds a link that leads outside those folders, and this command follows links.");
            }
        }
    }

    // --- cd ---------------------------------------------------------------

    void changeFolder(const std::vector<Field>& fields, State& st) {
        std::vector<Field> operands;
        for (size_t i = 1; i < fields.size(); ++i) {
            const std::string t = fields[i].text();
            if (!fields[i].unknown && t.size() > 1 && t[0] == '-' && operands.empty()) continue;  // -L, -P
            operands.push_back(fields[i]);
        }
        if (operands.empty()) {
            const Value home = lookup("HOME", st);
            if (home.unknown || home.values.empty()) {
                operands.push_back({"", true, false});
            } else {
                operands.push_back({escaped(home.values[0]), false, false});
            }
        }
        const std::string target = operands[0].text();
        // Unset is the usual case, and then `cd name` means the folder here.
        std::string inheritedCdPath;
        const bool cdPathSet =
            st.vars.count("CDPATH") || env_.count("CDPATH") || readEnvVar("CDPATH", inheritedCdPath);
        const Value cdPath = cdPathSet ? lookup("CDPATH", st) : Value{{""}, false};
        const bool searched = cdPath.unknown || (!cdPath.values.empty() && !cdPath.values[0].empty());
        if (operands.size() > 1 || operands[0].unknown || target == "-" ||
            (searched && !isAbsolute(target) && target.rfind("./", 0) != 0 && target.rfind("../", 0) != 0)) {
            opaque("it changes folder to one worked out while the command runs");
            st.folderUnknown = true;
            return;
        }
        // The folder an attached file sits in: the shell may stand there, and every
        // word is still judged as a file of its own, so nothing else there is opened.
        if (ws_ && !operands[0].wildcard) {
            const std::vector<std::string> from = isAbsolute(target) ? std::vector<std::string>{""} : st.folders;
            std::vector<std::string> beside;
            for (const auto& base : from) {
                const Workspace::Place where = ws_->locate(target, base);
                const std::string folder = where.allowed ? "" : ws_->attachedFileFolder(where.real);
                if (folder.empty()) {
                    beside.clear();
                    break;
                }
                beside = merged(std::move(beside), {folder});
            }
            if (!beside.empty()) {
                st.folders = std::move(beside);
                st.movedSurely = true;
                return;
            }
        }
        const bool wasOutside = !out_.outsideWord.empty();
        path(operands[0], st);
        if (!wasOutside && !out_.outsideWord.empty() && out_.outsideWhy.empty()) {
            out_.outsideWhy = "Changing folder there would leave them, and every later command would run outside.";
        }
        // Where the shell stands if the cd works; list() adds back where it stands if it doesn't.
        std::vector<std::string> next;
        bool allThere = !operands[0].wildcard;
        const std::vector<std::string> bases = isAbsolute(target) ? std::vector<std::string>{""} : st.folders;
        for (const auto& base : bases) {
            std::vector<std::string> found;
            if (operands[0].wildcard) {
                if (!glob(base, operands[0].pattern, found)) st.folderUnknown = true;
            } else {
                found.push_back(target);
            }
            for (const auto& f : found) {
                // Undo also resolves later writes from the new directory when
                // the caller has no workspace restrictions to enforce.
                std::string folder;
                if (ws_) {
                    const auto where = ws_->locate(f, base);
                    if (!where.allowed) continue;
                    folder = where.real;
                } else {
                    folder = joined(base, f);
                }
                std::error_code ec;
                if (!mayLook(folder) || !fs::is_directory(fs::u8path(folder), ec)) allThere = false;
                next = merged(std::move(next), {folder});
            }
        }
        if (next.size() > kMaxFolders) st.folderUnknown = true;
        if (next.empty()) return;
        st.folders = std::move(next);
        st.movedSurely = allThere;
    }

    // --- programs ---------------------------------------------------------

    struct Call {
        std::set<std::string> prefixEnv;  // NAME=value words before the program
        bool pipedIn = false;
        bool stdinFromFile = false;
        // What the command reads on stdin, when that can be told: a heredoc, a here-string or
        // `echo text |` as text, `< file` or `cat file |` as a file.
        const std::string* stdinText = nullptr;
        const Field* stdinFile = nullptr;
    };

    static bool isOption(const Field& f) { return !f.unknown && f.pattern.size() > 1 && f.pattern[0] == '-'; }

    // Tells a share from text such as the regex `\\d+`, which names nothing below its first part.
    static bool namesHostAndShare(const std::string& value) {
        const size_t host = value.find_first_not_of("/\\");
        const size_t end = host == std::string::npos ? host : value.find_first_of("/\\", host);
        return end != std::string::npos && value.find_first_not_of("/\\", end) != std::string::npos;
    }

    // Paths in the words of a program GAIA has a rule for: operands, and values attached to options.
    void operands(const std::vector<Field>& fields, size_t from, const State& st, bool write, bool skipFirst = false) {
        bool onlyOperands = false;
        for (size_t i = from; i < fields.size(); ++i) {
            const Field& f = fields[i];
            if (!onlyOperands && isOption(f)) {
                const std::string t = f.text();
                if (t == "--") {
                    onlyOperands = true;
                    continue;
                }
                const size_t eq = t.find('=');
                if (t[1] == '-') {
                    if (eq != std::string::npos && eq + 1 < t.size()) path({escaped(t.substr(eq + 1)), false, false}, st, write);
                    continue;
                }
                // A value written against its flag (-t../out, -Clink): every tail that looks like a path
                // or names something that exists is checked.
                for (size_t cut = 2; cut < t.size() && cut < 64; ++cut) {
                    if ((static_cast<unsigned char>(t[cut]) & 0xC0) == 0x80) continue;  // inside a UTF-8 letter
                    const std::string value = t.substr(cut);
                    bool pathLike = value.size() > 1 && (value[0] == '/' || value.rfind("~/", 0) == 0 ||
                                                         value.rfind("../", 0) == 0 || value == ".." ||
                                                         value.find("/../") != std::string::npos);
                    // In -eC:\\Users\\bob the tail after the drive is a place on it, not a share.
                    const bool afterDrive = cut > 2 && t[cut - 1] == ':' && std::isalpha(static_cast<unsigned char>(t[cut - 2]));
                    pathLike = pathLike || (!afterDrive && namesHostAndShare(value) && offLimits(value));
                    std::error_code ec;
                    for (const auto& base : st.folders) {
                        const fs::path at = fs::u8path(base) / fs::u8path(value);
                        if (pathLike || !mayLook(at.u8string())) continue;
                        pathLike = fs::symlink_status(at, ec).type() != fs::file_type::not_found;
                    }
                    if (pathLike) path({escaped(value), false, false}, st, write);
                }
                continue;
            }
            if (skipFirst) {
                skipFirst = false;
                continue;
            }
            path(f, st, write);
        }
    }

    // Words of a program GAIA has no rule for: checked where they look like paths, and code is searched for them.
    void looseOperands(const std::vector<Field>& fields, size_t from, const State& st) {
        const std::string program = from > 0 && !fields[from - 1].unknown ? fields[from - 1].text() : "";
        for (size_t i = from; i < fields.size(); ++i) {
            if (fields[i].unknown) continue;
            const std::string t = fields[i].text();
            if (gaia::detail::gitBashSwitch(program, t)) continue;
            if (isOption(fields[i])) {
                const size_t eq = t.find('=');
                if (eq != std::string::npos && eq + 1 < t.size()) pathIfLikely(t.substr(eq + 1), st, PathUse::PossibleMention);
                continue;
            }
            if (t.find_first_of(" \t\n;()'\"") != std::string::npos) {
                pathsInCode(t, st, PathUse::PossibleMention);
            } else if (fields[i].wildcard) {
                path(fields[i], st);
            } else {
                pathIfLikely(t, st, PathUse::PossibleMention);
            }
        }
    }

    void pathIfLikely(const std::string& t, const State& st, PathUse use = PathUse::File) {
        if (t.size() < 2 || t.find("://") != std::string::npos) return;
        const bool climbs = t == ".." || t.rfind("../", 0) == 0 || t.find("/../") != std::string::npos ||
                            (t.size() > 3 && t.compare(t.size() - 3, 3, "/..") == 0);
        if (isAbsolute(t) || t.rfind("~/", 0) == 0 || climbs || t.find('/') != std::string::npos) {
            Field f{escaped(t), false, false};
            if (t.rfind("~/", 0) == 0) {
                const Value home = lookup("HOME", st);
                if (home.unknown || home.values.empty()) return;
                f.pattern = escaped(home.values[0] + t.substr(1));
            }
            path(f, st, false, use);
        }
    }

    // Which characters are in a string, reading the quotes from the start of the code or of the line.
    static std::vector<bool> quotedAt(const std::string& code) {
        std::vector<bool> quoted(code.size());
        struct Reader {
            char quote = '\0';
            bool escaped = false;
            void next(char c) {
                if (escaped) escaped = false;
                else if (c == '\\') escaped = true;
                else if (quote != '\0') quote = c == quote ? '\0' : quote;
                else if (c == '\'' || c == '"' || c == '`') quote = c;
            }
        } whole, line;
        for (size_t i = 0; i < code.size(); ++i) {
            quoted[i] = whole.quote != '\0' || line.quote != '\0';
            whole.next(code[i]);
            line.next(code[i]);
            if (code[i] == '\n') line = Reader{};
        }
        return quoted;
    }

    // </b>, </c:chart>, </\1> in a regex. Anything else, as in `cat </var>out`, can be a file.
    static bool closesTag(const std::string& code, const std::string& name) {
        static const std::set<std::string> kTags = {"a", "b", "body", "div", "em", "h1", "h2", "h3", "head", "html", "i", "li",
                                                    "ol", "p", "pre", "script", "span", "strong", "style", "table", "td",
                                                    "th", "title", "tr", "u", "ul"};
        if (name[0] == '\\' || kTags.count(name) > 0) return true;
        for (size_t open = code.find("<" + name); open != std::string::npos; open = code.find("<" + name, open + 1)) {
            const size_t end = open + 1 + name.size();
            if (end < code.size() && std::string(" >:").find(code[end]) != std::string::npos) return true;
        }
        return false;
    }

    // The slashes at code[at] divide, start a comment, close a markup tag or belong to a web address,
    // so `token` names no place.
    static bool slashIsCodeSyntax(const std::string& code, size_t at, const std::string& token, const std::vector<bool>& quoted) {
        if (token[0] != '/') return false;
        const char before = at > 0 ? code[at - 1] : '\0';
        const char after = at + token.size() < code.size() ? code[at + token.size()] : '\0';
        const size_t name = token.find_first_not_of('/');
        const bool lone = name == std::string::npos || token.find('/', name) == std::string::npos;
        // (a+b)/n, xs[i]//n
        if (lone && (before == ')' || before == ']')) return true;
        if (lone && name == 1 && before == '<' && (after == '>' || after == ':')) return closesTag(code, token.substr(1));
        // http://host/page
        if (before == ':' && name == 2) {
            for (const char* scheme : {"http", "https"}) {
                const std::string s = scheme;
                if (at > s.size() && code.compare(at - 1 - s.size(), s.size(), s) == 0 &&
                    (at - 1 == s.size() || !std::isalnum(static_cast<unsigned char>(code[at - 2 - s.size()])))) {
                    return true;
                }
            }
        }
        // a // b, x //4 and a comment: `ls //` ends there, so a slash pair with more after it is no folder.
        if (token.rfind("//", 0) != 0 || quoted[at]) return false;
        if (name != std::string::npos) return token.find_first_not_of("0123456789", name) == std::string::npos;
        const size_t next = code.find_first_not_of(" \t", at + token.size());
        return next != std::string::npos && (std::isalnum(static_cast<unsigned char>(code[next])) || code[next] == '_' || code[next] == '(');
    }

    // Path-shaped text inside a script given on the command line.
    void pathsInCode(const std::string& code, const State& st, PathUse use = PathUse::File) {
        static const std::string kBreaks = " \t\r\n'\"`;|&()<>=,[]{}+:";
        const std::vector<bool> quoted = quotedAt(code);
        size_t checked = 0;
        for (size_t start = code.find_first_not_of(kBreaks); start != std::string::npos && checked < 256;) {
            const size_t end = code.find_first_of(kBreaks, start);
            const std::string token = code.substr(start, end == std::string::npos ? end : end - start);
            const size_t at = start;
            start = end == std::string::npos ? end : code.find_first_not_of(kBreaks, end);
            if (slashIsCodeSyntax(code, at, token, quoted)) continue;
            // `..` alone is a range in several languages, so only a path that climbs counts.
            const bool climbs = token.rfind("../", 0) == 0 || token.find("/../") != std::string::npos ||
                                (token.size() > 3 && token.compare(token.size() - 3, 3, "/..") == 0);
            if (token.size() < 2 || token.size() > 1024) continue;
            if (!(token[0] == '/' || token.rfind("~/", 0) == 0 || climbs)) continue;
            ++checked;
            pathIfLikely(token, st, use);
        }
    }

    // A command as the shell will see its words, for the caller's checks of one command line.
    void resolved(const std::vector<Field>& fields, size_t from) {
        if (out_.resolvedLines.size() >= 64) return;
        std::string line;
        for (size_t i = from; i < fields.size(); ++i) {
            if (fields[i].unknown) return;
            line += (line.empty() ? "" : " ") + quotedForShell(fields[i].text());
        }
        out_.resolvedLines.push_back(line);
    }

    void run(std::vector<Field> fields, State& st, const Call& call, size_t from = 0) {
        if (fields.size() <= from) return;
        if (++words_ > 4000) {
            opaque("it is too long to check");
            return;
        }
        const Nested level(nesting_);
        if (nesting_ > kMaxNesting) {
            hide("it nests commands too deep to read");
            return;
        }
        const Field& first = fields[from];
        if (first.unknown || (first.wildcard && first.pattern != "[" && first.pattern != "[[")) {
            hide("the program it runs is worked out while the command runs");
            looseOperands(fields, from + 1, st);
            return;
        }
        std::string name = first.text();
        if (name.find('/') != std::string::npos) {
            static const std::vector<std::string> trusted = {"/bin/", "/sbin/", "/usr/bin/", "/usr/sbin/"};
            const bool system = std::any_of(trusted.begin(), trusted.end(),
                                            [&](const std::string& d) { return name.rfind(d, 0) == 0; }) &&
                                name.find("..") == std::string::npos;
            if (!system) {
                // A certutil by path hashes a file just the same: name the checked equivalent.
                const size_t slashAt = name.find_last_of("/\\");
                std::string baseName = gaia::detail::lowerAscii(slashAt == std::string::npos ? name : name.substr(slashAt + 1));
                if (baseName.size() > 4 && baseName.compare(baseName.size() - 4, 4, ".exe") == 0) baseName.resize(baseName.size() - 4);
                const bool certutilHash = isCertutilHashfile(baseName, fields, from);
                if (!venvPython(name, st)) {
                    // A virtual environment outside the folders is asked about as itself, not
                    // as the interpreter its python links to somewhere else.
                    const std::string root = venvRoot(name, st);
                    if (!root.empty()) place(root, "", name, true, false);
                    else {
                        pathIfLikely(name, st);
                        // The same program by its bare name is one GAIA has a rule for: say so.
                        if (out_.outsideWord == name && out_.outsideWhy.empty() && certutilHash) {
                            out_.outsideWhy = "For hashing a file, sha256sum (in Git Bash) is the checked equivalent GAIA allows.";
                        } else if (out_.outsideWord == name && out_.outsideWhy.empty() &&
                                   (pathPrograms().count(baseName) > 0 || inertPrograms().count(baseName) > 0)) {
                            out_.outsideWhy = "Run `" + baseName + "` by name instead. GAIA can check it that way.";
                        }
                    }
                }
                opaque("it runs the program file " + named(name) + ", which GAIA can't inspect" +
                       std::string(certutilHash ? "; for hashing a file, sha256sum (in Git Bash) is the checked equivalent GAIA allows" : ""));
                // An absolute interpreter path stays opaque to the policy
                // check. The recorder still needs the script and its cwd.
                if (!ws_ && invocations_ && interpreterLanguage(baseName) == "python") {
                    noteWrites(baseName, fields, from, st);
                    interpreter(fields, from, st, call, baseName, "python");
                } else {
                    noteScript("file", first, st);
                }
                looseOperands(fields, from + 1, st);
                return;
            }
        }
        name = gaia::detail::lowerAscii(name.substr(name.find_last_of('/') == std::string::npos ? 0 : name.find_last_of('/') + 1));
        if (name.size() > 4 && name.compare(name.size() - 4, 4, ".exe") == 0) name.resize(name.size() - 4);

        noteWrites(name, fields, from, st);
        // A program this one runs (find -exec, a wrapper) is judged as itself, then this one again.
        struct KeepReader {
            bool& reader;
            const bool was;
            ~KeepReader() { reader = was; }
        } keepReader{reader_, reader_};
        reader_ = pureReaders().count(name) > 0;
        if (name == "find") {
            for (size_t i = from + 1; i < fields.size() && reader_; ++i) {
                static const Names actions = {"-delete", "-exec", "-execdir", "-ok", "-okdir",
                                              "-fprint", "-fprint0", "-fprintf", "-fls"};
                if (fields[i].unknown || actions.count(fields[i].text())) reader_ = false;
            }
        }
        // Standing in a read-only folder, a program that may write there writes with no name to judge.
        if (ws_ && !reader_) {
            for (const auto& folder : st.folders) {
                if (ws_->readOnlyAt(folder)) outside(folder, folder, "It may only be read, and this command runs " +
                                                                         named(name) + " there.");
            }
        }

        for (const auto& variable : call.prefixEnv) {
            // Set for one command only, cd reads these too, and their values are not followed here.
            static const Names folderVariables = {"HOME", "CDPATH", "PWD", "OLDPWD"};
            if (steers(variable) || folderVariables.count(variable)) {
                opaque("it sets " + variable + ", which changes what its programs do");
            }
        }
        if (ws_ && first.pattern.find('/') == std::string::npos && !shellBuiltins().count(name) && runsFromWorkspace(name, st)) {
            opaque("the " + named(name) + " it runs is a file in a folder this agent may write to, not the system's program");
        }

        const auto text = [&](size_t i) { return fields[i].unknown ? std::string() : fields[i].text(); };

        // --- shell builtins that carry state --------------------------------
        if (name == "cd" || name == "pushd" || name == "chdir") {
            changeFolder(std::vector<Field>(fields.begin() + static_cast<long>(from), fields.end()), st);
            return;
        }
        if (name == "popd") {
            opaque("it changes folder to one worked out while the command runs");
            st.folderUnknown = true;
            return;
        }
        if (name == "export" || name == "declare" || name == "typeset" || name == "local" || name == "readonly") {
            for (size_t i = from + 1; i < fields.size(); ++i) {
                // -n makes a name stand for another variable, -i evaluates the value: neither is followed here.
                if (isOption(fields[i]) || (!fields[i].unknown && fields[i].pattern[0] == '+')) {
                    if (text(i).find_first_not_of("-xrgp") != std::string::npos) hide(name + " " + named(text(i)) + " changes how a variable is read");
                    continue;
                }
                const std::string t = fields[i].pattern;
                const size_t eq = t.find('=');
                const std::string var = t.substr(0, eq);
                if (!isName(var)) opaque("it sets a variable whose name is worked out while the command runs");
                else if (eq != std::string::npos) assign(st, var, fields[i].unknown ? Value{{}, true} : Value{{unescaped(t.substr(eq + 1))}, false});
            }
            return;
        }
        // A name such as a[$(cmd)] makes the shell run cmd to find the element.
        const auto subscripted = [&](size_t i) {
            return fields[i].unknown || text(i).find_first_of("$`[") != std::string::npos;
        };
        if (name == "unset") {
            for (size_t i = from + 1; i < fields.size(); ++i) {
                if (subscripted(i)) hide("unset is given a name that can run a command");
                else if (isName(text(i))) st.vars[text(i)] = {{}, true};
            }
            return;
        }
        if (name == "read" || name == "mapfile" || name == "readarray" || name == "getopts") {
            for (size_t i = from + 1; i < fields.size(); ++i) {
                if (isOption(fields[i])) continue;
                if (subscripted(i)) hide(name + " is given a name that can run a command");
                else if (isName(text(i))) st.vars[text(i)] = {{}, true};
            }
            st.vars["REPLY"] = {{}, true};
            return;
        }
        if (name == "printf" && fields.size() > from + 2 && text(from + 1) == "-v") {
            if (subscripted(from + 2)) hide("printf -v is given a name that can run a command");
            else st.vars[text(from + 2)] = {{}, true};
            return;
        }
        if (name == "let" || name == "hash") {
            hide(name == "let" ? "let evaluates text that can run a command" : "hash changes which program a name runs");
            return;
        }
        if (name == "test" || name == "[" || name == "[[") {
            static const Names unary = {"-e", "-f", "-d", "-r", "-w", "-x", "-s", "-L", "-h", "-O", "-G", "-N", "-b",
                                        "-c", "-p", "-S", "-u", "-g", "-k"};
            static const Names binary = {"-nt", "-ot", "-ef"};
            for (size_t i = from + 1; i < fields.size(); ++i) {
                // [[ x -eq y ]] and -v evaluate their words, so a[$(cmd)] in one runs cmd.
                if (name == "[[" && subscripted(i) && text(i) != "[[" && text(i) != "]]") {
                    hide("[[ ]] is given a word that can run a command");
                }
                if (fields[i].unknown) continue;
                if (unary.count(text(i)) && i + 1 < fields.size()) path(fields[i + 1], st);
                if (binary.count(text(i)) && i + 1 < fields.size()) {
                    path(fields[i - 1], st);
                    path(fields[i + 1], st);
                }
            }
            return;
        }
        if (name == "eval") {
            std::string joined;
            for (size_t i = from + 1; i < fields.size(); ++i) {
                if (fields[i].unknown) {
                    hide("eval runs text put together while the command runs");
                    return;
                }
                joined += (joined.empty() ? "" : " ") + text(i);
            }
            nested(joined, st, true);
            return;
        }
        if (name == "trap") {
            if (fields.size() > from + 1 && !isOption(fields[from + 1])) {
                if (fields[from + 1].unknown) hide("trap runs text put together while the command runs");
                else nested(text(from + 1), st, false);
            }
            return;
        }
        if (name == "source" || name == ".") {
            opaque("it runs the commands in a file, which GAIA does not read");
            if (fields.size() > from + 1) {
                path(fields[from + 1], st);
                noteScript("sh", fields[from + 1], st);
            }
            return;
        }
        if (name == "alias" || name == "enable" || name == "bind" || name == "complete" || name == "coproc") {
            opaque("it changes what later words in the shell mean");
            return;
        }
        if (name == "env") {
            size_t i = from + 1;
            Call inner = call;
            for (; i < fields.size(); ++i) {
                const std::string t = text(i);
                if (fields[i].unknown) break;
                const bool letters = t.size() > 1 && t[0] == '-' && t[1] != '-';
                // -u and -a take the rest of their word as a name, so an S or C after one is no option.
                const size_t at = letters ? t.find_first_of("uaSC", 1) : std::string::npos;
                const char letter = at == std::string::npos ? 0 : t[at];
                const bool named = letter == 'u' || letter == 'a';
                if ((named && at + 1 == t.size()) || takesNextWord(t, {"--unset", "--argv0"})) {
                    ++i;
                } else if (letter == 'S' || letter == 'C' || longIs(t, "--split-string") || longIs(t, "--chdir")) {
                    hide("env is told to split a string into a command, or to change folder");
                    return;
                } else if (t == "-" || (t.size() > 1 && t[0] == '-')) {
                    continue;
                } else if (t.find('=') != std::string::npos && isName(t.substr(0, t.find('=')))) {
                    inner.prefixEnv.insert(t.substr(0, t.find('=')));
                } else {
                    break;
                }
            }
            run(fields, st, inner, i);
            return;
        }
        if (name == "command" || name == "builtin") {
            if (fields.size() > from + 1 && (text(from + 1) == "-v" || text(from + 1) == "-V")) return;
        }
        if (wrapperPrograms().count(name)) {
            static const std::map<std::string, Names> valued = {
                {"nice", {"-n", "--adjustment"}}, {"ionice", {"-c", "-n", "-p", "--class", "--classdata"}},
                {"timeout", {"-s", "--signal", "-k", "--kill-after"}}, {"gtimeout", {"-s", "--signal", "-k", "--kill-after"}},
                {"sudo", {"-u", "-g", "-h", "-p", "-C", "-T", "-r", "-t", "-U", "--user", "--group"}},
                {"doas", {"-u", "-C"}}, {"caffeinate", {"-t", "-w"}}, {"exec", {"-a"}}, {"stdbuf", {"-i", "-o", "-e"}},
                {"taskset", {"-p"}}, {"chrt", {"-p"}}};
            size_t i = from + 1;
            const auto found = valued.find(name);
            for (; i < fields.size(); ++i) {
                if (fields[i].unknown || !isOption(fields[i])) break;
                const std::string t = text(i);
                if (t == "--") {
                    ++i;
                    break;
                }
                if (name == "sudo" && (t == "-D" || t == "-R" || t == "-E" || t == "-i" || t == "-s" || t == "-e" ||
                                       longIs(t, "--chdir") || longIs(t, "--chroot") || longIs(t, "--preserve-env") ||
                                       longIs(t, "--login") || longIs(t, "--shell") || longIs(t, "--edit"))) {
                    opaque("sudo is told to change folder, shell or environment");
                }
                if (found != valued.end() && takesNextWord(t, found->second)) ++i;
            }
            // timeout 5, taskset 0x3, chrt 10: the wrapper's own first word.
            if ((name == "timeout" || name == "gtimeout" || name == "taskset" || name == "chrt") && i < fields.size()) ++i;
            run(fields, st, call, i);
            return;
        }
        if (inertPrograms().count(name)) {
            // The shell fills a wildcard in before the program runs, which reads the folder it names.
            for (size_t i = from + 1; i < fields.size(); ++i) {
                if (fields[i].wildcard && !fields[i].unknown) path(fields[i], st);
            }
            return;
        }

        // --- programs that run other commands -------------------------------
        if (shellPrograms().count(name)) {
            shell(fields, from, st, call, name);
            return;
        }
        if (name == "xargs" || name == "parallel") {
            if (name == "parallel") {
                opaque("parallel builds commands from its input");
                return;
            }
            static const Names valued = {"-n", "-I", "-L", "-P", "-d", "-E", "-s", "-a", "-J", "-R", "-S",
                                         "--max-args", "--max-procs", "--delimiter", "--arg-file", "--max-chars",
                                         "--process-slot-var"};
            size_t i = from + 1;
            for (; i < fields.size() && isOption(fields[i]); ++i) {
                const std::string t = text(i);
                const bool next = takesNextWord(t, valued);
                if (t == "-a" || longIs(t, "--arg-file")) {
                    if (next) path(fields[i + 1 < fields.size() ? i + 1 : i], st);
                    else path({escaped(t.substr(t.find('=') + 1)), false, false}, st);
                } else if (t.rfind("-a", 0) == 0) {
                    path({escaped(t.substr(2)), false, false}, st);
                }
                if (next) ++i;
            }
            // What xargs reads becomes words nobody can see here.
            fields.push_back({"", true, false});
            if (i + 1 >= fields.size()) return;  // xargs alone echoes
            run(fields, st, call, i);
            return;
        }
        if (name == "find") {
            find(fields, from, st, call);
            return;
        }
        if (name == "flock" || name == "watch" || name == "script" || name == "expect" || name == "at" ||
            name == "batch" || name == "crontab" || name == "launchctl" || name == "systemctl" || name == "screen" ||
            name == "tmux" || name == "open" || name == "xdg-open" || name == "make" || name == "gmake") {
            if (name == "open" || name == "xdg-open") {
                for (size_t i = from + 1; i < fields.size(); ++i) {
                    if (text(i).find("://") != std::string::npos && !isLocalHost(text(i)) && text(i).rfind("file:", 0) != 0) {
                        network(name);
                    }
                }
            }
            opaque(name + " starts other programs, which GAIA can't follow");
            looseOperands(fields, from + 1, st);
            return;
        }

        // --- interpreters ---------------------------------------------------
        const std::string language = interpreterLanguage(name);
        if (!language.empty()) {
            resolved(fields, from);
            interpreter(fields, from, st, call, name, language);
            return;
        }
        if (name == "jq") {
            operands(fields, from + 1, st, false, true);
            return;
        }

        // --- programs that reach another computer -----------------------------
        if (name == "git") {
            git(fields, from, st);
            return;
        }
        if (name == "openssl") {
            for (size_t i = from + 1; i < fields.size(); ++i) {
                if (text(i) == "s_client" || text(i) == "s_time" || text(i) == "ocsp") network("openssl " + text(i));
            }
        }
        if (networkPrograms().count(name)) {
            bool info = fields.size() == from + 2 &&
                        (text(from + 1) == "--version" || text(from + 1) == "--help" || text(from + 1) == "-V" ||
                         text(from + 1) == "-h");
            if (name == "rsync") {
                // Local unless a word names a host (host:path, rsync://) or a remote shell.
                info = true;
                for (size_t i = from + 1; i < fields.size(); ++i) {
                    const std::string t = text(i);
                    const size_t colon = t.find(':');
                    if (fields[i].unknown || t == "-e" || t.rfind("--rsh", 0) == 0 || t.find("://") != std::string::npos ||
                        (colon != std::string::npos && colon > 0 && t.find('/') > colon && !isOption(fields[i]))) {
                        info = false;
                    }
                }
            }
            // Only this PC named: nc -z localhost 8080.
            size_t local = 0, remote = 0;
            for (size_t i = from + 1; i < fields.size(); ++i) {
                const std::string t = text(i);
                if (fields[i].unknown) ++remote;
                else if (isOption(fields[i]) || t.find_first_not_of("0123456789") == std::string::npos) continue;
                else if (isLocalHost(t)) ++local;
                else if (!fetchPrograms().count(name) || t.find("://") != std::string::npos) ++remote;
            }
            if (fetchPrograms().count(name)) {
                // The caller's fetch check reads the flags, so it is handed the line.
                resolved(fields, from);
            } else if (!info && !(local > 0 && remote == 0)) {
                network(name);
            }
            if (info && name != "rsync") return;  // curl --version prints and exits
            opaque(name + " can copy files to and from another computer");
            looseOperands(fields, from + 1, st);
            return;
        }

        // --- programs with a rule ---------------------------------------------
        if (pathPrograms().count(name)) {
            bounded(fields, from, st, name);
            return;
        }
        std::string why = "GAIA has no rule for what " + named(name) + " reads or writes";
        if (isCertutilHashfile(name, fields, from)) {
            why += "; for hashing a file, sha256sum (in Git Bash) is the checked equivalent GAIA allows";
        }
        opaque(why);
        looseOperands(fields, from + 1, st);
    }

    void noteScript(const std::string& language, const Field& file, const State& st) {
        if (file.unknown || file.wildcard) return;
        for (const auto& base : st.folders) {
            const auto path = joined(base, file.text());
            out_.scripts.emplace_back(language, path);
            if (invocations_) invocations_->push_back({language, path, base});
        }
    }

    void nested(const std::string& text, State& st, bool sameShell) {
        const int depth = depth_;
        if (sameShell) {
            script(text, st, depth + 1);
        } else {
            State copy = st;
            script(text, copy, depth + 1);
        }
        depth_ = depth;
    }

    void shell(const std::vector<Field>& fields, size_t from, State& st, const Call& call, const std::string& name) {
        size_t i = from + 1;
        bool command = false, fromStdin = false;
        for (; i < fields.size(); ++i) {
            if (fields[i].unknown || !isOption(fields[i])) break;
            const std::string t = fields[i].text();
            if (t == "--") {
                ++i;
                break;
            }
            if (t == "-o" || t == "-O" || t == "+o" || t == "+O") {
                ++i;
            } else if (t.rfind("--", 0) == 0) {
                if (t == "--rcfile" || t == "--init-file") opaque(name + " is told to run a start-up file");
            } else {
                if (t.find('c') != std::string::npos) command = true;
                if (t.find('s') != std::string::npos) fromStdin = true;
                if (t.find('i') != std::string::npos || t.find('l') != std::string::npos) {
                    opaque(name + " is started as a login or interactive shell, which runs the user's start-up files");
                }
            }
        }
        if (command) {
            if (i >= fields.size() || fields[i].unknown) {
                hide(name + " -c runs text put together while the command runs");
                return;
            }
            nested(fields[i].text(), st, false);
            return;
        }
        if (i < fields.size() && !fromStdin) {
            path(fields[i], st);
            noteScript("sh", fields[i], st);
            opaque(name + " runs a script file, which GAIA does not read");
            return;
        }
        if (call.stdinText) {
            nested(*call.stdinText, st, false);
        } else if (call.stdinFile) {
            path(*call.stdinFile, st);
            noteScript("sh", *call.stdinFile, st);
            opaque(name + " runs a script file, which GAIA does not read");
        } else if (call.pipedIn || call.stdinFromFile) {
            hide(name + " reads its commands from input GAIA can't see");
        }
    }

    // The commands inside the $( ) of a PowerShell script: `rm`, `cat` or `curl` there does what it would
    // in the shell's own $( ), so each is judged the same way.
    void powershellSubstitutions(const std::string& code, const State& st) {
        size_t judged = 0;
        const auto statement = [&](std::string text, bool whole) {
            static const std::regex assigned(R"(^\$[\w:]{1,64}\s*[-+*/]?=\s*)");
            static const Names keywords = {"if", "foreach", "for", "while", "switch", "do", "try", "function", "return"};
            text = gaia::detail::trimAllSpace(text);
            std::smatch m;
            if (text.size() < 4096 && std::regex_search(text, m, assigned)) text.erase(0, m.length(0));
            const bool called = !text.empty() && text[0] == '&';
            if (called) text = gaia::detail::trimAllSpace(text.substr(1));
            if (text.empty() || ++judged > 256) return;
            const std::string first = gaia::detail::lowerAscii(text.substr(0, text.find_first_of(" \t\r\n({")));
            if ((called && (text[0] == '$' || text[0] == '(')) || first == "iex" || first == "invoke-expression") {
                hide("PowerShell runs a command put together while the script runs");
                return;
            }
            if (whole && keywords.count(first)) return;  // its blocks are read as statements
            const bool names = std::isalpha(static_cast<unsigned char>(text[0])) || std::strchr("./~\\_", text[0]) ||
                               (called && (text[0] == '"' || text[0] == '\''));
            State copy = st;
            if (names) nested(text, copy, false);
        };
        for (size_t at = code.find("$("); at != std::string::npos && judged <= 256; at = code.find("$(", at + 2)) {
            size_t end = at + 2, from = end;
            char quote = 0;
            for (int depth = 1; end < code.size(); ++end) {
                const char c = code[end];
                if (quote) {
                    if (c == quote) quote = 0;
                    continue;
                }
                if (c == '\'' || c == '"') quote = c;
                if (c == '(') ++depth;
                if (c == ')' && --depth == 0) break;
                if (std::strchr(";|\n{}()&", c) && c != '\0') {
                    std::string piece = code.substr(from, end - from);
                    if (c == '(' && gaia::detail::trimAllSpace(piece) == "&") piece += c;
                    statement(std::move(piece), false);
                    from = c == '&' ? end : end + 1;
                }
            }
            statement(code.substr(from, end - from), false);
            statement(code.substr(at + 2, end - at - 2), true);
        }
    }

    void interpreter(const std::vector<Field>& fields, size_t from, const State& st, const Call& call,
                     const std::string& name, const std::string& language) {
        opaque(name + " runs code, which can read and write anywhere you can");
        bool codeGiven = false, fileGiven = false;
        bool moduleGiven = false;  // python -m: what follows is the module's to read, not a script to run
        bool fromStdin = false;    // python - a.csv: the script is read from its input, what follows is the script's to read
        for (size_t i = from + 1; i < fields.size(); ++i) {
            if (fields[i].unknown) continue;
            const std::string t = fields[i].text();
            if (!fileGiven && !codeGiven && isOption(fields[i])) {
                const bool cluster = t[1] != '-';
                bool takesCode = false;
                if (language == "python") takesCode = cluster && t.find('c') != std::string::npos;
                else if (language == "node") takesCode = t == "-e" || t == "--eval" || t == "-p" || t == "--print" || t == "-pe";
                else if (language == "perl" || language == "ruby") takesCode = cluster && t.find_first_of("eE") != std::string::npos;
                else if (language == "php") takesCode = t == "-r";
                else if (language == "powershell") takesCode = false;  // its switches are read by the web check
                else takesCode = t == "-e" || t == "-c" || t == "-E" || t == "--eval";
                if (takesCode && i + 1 < fields.size()) {
                    codeGiven = true;
                    const Field& code = fields[++i];
                    if (code.unknown) {
                        hide(name + " runs code put together while the command runs");
                    } else {
                        pathsInCode(code.text(), st);
                        if (language == "applescript") shellInAppleScript(code.text(), st);
                    }
                } else if (t == "-m" && language == "python" && i + 1 < fields.size()) {
                    // Standard modules that are a network client when run as a program.
                    static const Names clients = {"webbrowser", "urllib.request", "http.client", "ftplib", "telnetlib",
                                                  "smtplib", "poplib", "imaplib", "nntplib", "xmlrpc.client"};
                    // Modules that test, compile or check the files named after them; any other may run one.
                    static const Names checkers = {"pytest", "unittest", "py_compile", "compileall", "mypy", "pyright",
                                                   "pylint", "flake8", "pyflakes", "pycodestyle", "ruff", "black",
                                                   "isort", "autopep8", "yapf", "bandit", "ast", "tokenize",
                                                   "tabnanny", "dis"};
                    if (!moduleGiven && !fields[i + 1].unknown) {
                        const std::string module = fields[i + 1].text();
                        if (clients.count(module)) network("python -m " + module);
                        moduleGiven = checkers.count(module) > 0;
                    }
                    ++i;
                } else if (t == "-m" || t == "-W" || t == "-X" || t == "-I" || t == "-l" || t == "-s") {
                    ++i;
                } else {
                    const size_t eq = t.find('=');
                    if (eq != std::string::npos) pathIfLikely(t.substr(eq + 1), st);
                }
                continue;
            }
            // First only: `php -c - get.php` gives `-` to an option.
            if (t == "-" && language == "python" && i == from + 1) fromStdin = true;
            if (!codeGiven && !fileGiven && t != "-" && language != "powershell") {
                fileGiven = true;
                path(fields[i], st);
                if (!moduleGiven && !fromStdin) noteScript(language, fields[i], st);
                continue;
            }
            if (t.find_first_of(" \t\n;()'\"") != std::string::npos) pathsInCode(t, st);
            else pathIfLikely(t, st);
            if (language == "powershell") powershellSubstitutions(t, st);
        }
        if (language == "powershell" && call.stdinText) powershellSubstitutions(*call.stdinText, st);
        if (codeGiven || (fileGiven && !fromStdin) || language == "powershell") return;
        if (call.stdinText) {
            pathsInCode(*call.stdinText, st);
            if (language == "applescript") shellInAppleScript(*call.stdinText, st);
        } else if (call.stdinFile) {
            path(*call.stdinFile, st);
            noteScript(language, *call.stdinFile, st);
        } else if (call.pipedIn || call.stdinFromFile) {
            hide(name + " reads its code from input GAIA can't see");
        }
    }

    // do shell script "..." hands a line to /bin/sh, and a web address is opened by whatever handles it.
    void shellInAppleScript(const std::string& code, const State& st) {
        static const std::string marker = "do shell script";
        const std::string lower = gaia::detail::lowerAscii(code);
        for (size_t at = code.find("://"); at != std::string::npos; at = code.find("://", at + 1)) {
            size_t begin = at, end = at;
            while (begin > 0 && isNameChar(code[begin - 1])) --begin;
            while (end < code.size() && std::string(" \t\n\"'<>").find(code[end]) == std::string::npos) ++end;
            const std::string url = code.substr(begin, end - begin);
            if (url.rfind("file:", 0) != 0 && !isLocalHost(url)) network("osascript");
        }
        for (size_t at = lower.find(marker); at != std::string::npos; at = lower.find(marker, at + 1)) {
            size_t i = code.find_first_not_of(" \t", at + marker.size());
            if (i == std::string::npos || code[i] != '"') {
                hide("osascript runs a shell command put together while the script runs");
                continue;
            }
            std::string line;
            for (++i; i < code.size() && code[i] != '"'; ++i) {
                if (code[i] == '\\' && i + 1 < code.size()) ++i;
                line += code[i];
            }
            // More text joined on (&) means the line is not all here.
            const size_t after = code.find_first_not_of(" \t", i + 1);
            if (after != std::string::npos && code[after] == '&') {
                hide("osascript runs a shell command put together while the script runs");
            }
            State copy = st;
            nested(line, copy, false);
        }
    }

    void find(std::vector<Field> fields, size_t from, State& st, const Call& call) {
        size_t i = from + 1;
        bool follows = false;
        for (; i < fields.size() && isOption(fields[i]); ++i) {
            const std::string t = fields[i].text();
            if (t == "-L" || t == "-H") follows = true;
            else if (t == "-f") ++i;
            else if (t != "-P" && t != "-E" && t != "-X" && t != "-d" && t != "-s" && t != "-x" && t != "-O") break;
        }
        std::vector<Field> roots;
        for (; i < fields.size(); ++i) {
            const std::string t = fields[i].unknown ? "" : fields[i].text();
            if (!fields[i].unknown && (t[0] == '-' || t == "(" || t == ")" || t == "!" || t == ",")) break;
            roots.push_back(fields[i]);
            path(fields[i], st);
        }
        if (roots.empty()) roots.push_back({".", false, false});
        for (; i < fields.size(); ++i) {
            const std::string t = fields[i].unknown ? "" : fields[i].text();
            if (t == "-follow") follows = true;
            if ((t == "-newer" || t == "-anewer" || t == "-cnewer" || t == "-samefile" || t == "-fprint" ||
                 t == "-fprint0" || t == "-fls" || t == "-fprintf" || t == "-newermt" || t == "-files0-from") &&
                i + 1 < fields.size()) {
                if (t != "-newermt") path(fields[i + 1], st, t[1] == 'f' && t != "-files0-from");
                ++i;
                continue;
            }
            if (t != "-exec" && t != "-execdir" && t != "-ok" && t != "-okdir") continue;
            // The command runs once per match, with {} standing for a path under the roots.
            std::vector<Field> inner;
            for (++i; i < fields.size(); ++i) {
                const std::string w = fields[i].unknown ? "" : fields[i].text();
                if (!fields[i].unknown && (w == ";" || w == "+")) break;
                if (w == "{}") {
                    for (const auto& r : roots) inner.push_back(r);
                } else if (w.find("{}") != std::string::npos) {
                    inner.push_back({"", true, false});
                } else {
                    inner.push_back(fields[i]);
                }
            }
            State copy = st;
            run(inner, copy, call, 0);
        }
        if (follows) {
            for (const auto& r : roots) followedTree(r, st);
        }
    }

    void git(const std::vector<Field>& fields, size_t from, State& st) {
        size_t i = from + 1;
        for (; i < fields.size() && isOption(fields[i]); ++i) {
            const std::string t = fields[i].text();
            if (t == "-C" || t == "--git-dir" || t == "--work-tree") {
                if (i + 1 < fields.size()) path(fields[++i], st);
                opaque("git is pointed at another folder");
            } else if (t == "-c" || t == "--config-env" || t.rfind("--exec-path", 0) == 0) {
                opaque("git is given a setting that can name a program to run");
                if (t == "-c" || t == "--config-env") ++i;
            } else if (t.rfind("--git-dir=", 0) == 0 || t.rfind("--work-tree=", 0) == 0) {
                path({escaped(t.substr(t.find('=') + 1)), false, false}, st);
                opaque("git is pointed at another folder");
            }
        }
        if (i >= fields.size() || fields[i].unknown) {
            if (i < fields.size()) hide("the git command is worked out while the command runs");
            return;
        }
        const std::string sub = fields[i].text();
        const std::string second = i + 1 < fields.size() && !fields[i + 1].unknown ? fields[i + 1].text() : "";
        static const Names remote = {"clone", "fetch", "pull", "push", "ls-remote", "send-email", "request-pull", "svn",
                                     "archimport", "cvsimport", "p4", "daemon", "http-fetch", "http-push", "fetch-pack",
                                     "send-pack", "upload-pack", "receive-pack", "imap-send"};
        static const Names remoteSecond = {"update", "show", "prune", "set-head"};
        bool online = remote.count(sub) > 0 || (sub == "remote" && remoteSecond.count(second)) ||
                      (sub == "submodule" && (second == "update" || second == "add" || second == "sync" || second == "init")) ||
                      (sub == "lfs" && (second == "fetch" || second == "pull" || second == "push" || second == "clone")) ||
                      (sub == "bundle" && second == "fetch");
        for (size_t j = i + 1; j < fields.size(); ++j) {
            const std::string t = fields[j].unknown ? "" : fields[j].text();
            if (sub == "archive" && longIs(t, "--remote")) online = true;
        }
        // A repository in a folder on this PC is not another computer: a path, not a host or a saved
        // name. Only the repository word counts: the first word that isn't an option, after options
        // known to take no value (in `git pull -s . origin`, the . is -s's value and origin the
        // repository). Pushes and every other command stay online: where they land depends on settings
        // and hooks the command line doesn't show.
        if (online && (sub == "clone" || sub == "fetch" || sub == "pull" || sub == "ls-remote")) {
            static const Names noValue = {"-q", "--quiet", "-v", "--verbose", "--bare", "--mirror", "--ff-only", "--ff",
                                          "--no-ff", "--rebase", "--no-rebase", "--tags", "--no-tags", "-t", "-p",
                                          "--prune", "-f", "--force", "--heads", "--refs", "-h", "--no-checkout",
                                          "-n", "--single-branch", "--no-single-branch", "--progress", "--no-progress",
                                          "--no-recurse-submodules", "--no-edit", "--stat", "--no-stat", "--shared",
                                          "-s", "-l", "--local", "--no-local", "--no-hardlinks", "--update-head-ok"};
            for (size_t j = i + 1; j < fields.size(); ++j) {
                if (fields[j].unknown) break;
                const std::string t = fields[j].text();
                if (isOption(fields[j])) {
                    // A clone's branch, depth and remote name take a value that names no host.
                    static const Names cloneValue = {"-b", "--branch", "--depth", "-o", "--origin"};
                    if (sub == "clone" && cloneValue.count(t) && j + 1 < fields.size() && !fields[j + 1].unknown) {
                        ++j;
                        continue;
                    }
                    if (sub == "clone" && (t.rfind("--branch=", 0) == 0 || t.rfind("--depth=", 0) == 0 ||
                                           t.rfind("--origin=", 0) == 0)) {
                        continue;
                    }
                    // -s is --shared for clone and --strategy (with a value) for pull.
                    const bool flag = noValue.count(t) > 0 && !(t == "-s" && sub != "clone") &&
                                      !(t == "-l" && sub != "clone") && !(t == "-t" && sub == "clone");
                    if (flag) continue;
                    break;  // an option this rule doesn't know may take the next word as its value
                }
                const bool written = t.rfind("/", 0) == 0 || t.rfind("./", 0) == 0 || t.rfind("../", 0) == 0 ||
                                     t.rfind("~/", 0) == 0 || t == "." || t == "..";
                if (written && t.find("://") == std::string::npos && t.find("::") == std::string::npos) online = false;
                break;
            }
        }
        if (online) network("git " + sub + (sub == "remote" || sub == "submodule" || sub == "lfs" ? " " + named(second) : ""));
        // Only plumbing that runs nothing the repository's own settings name; the rest asks first.
        static const Names reads = {"branch", "rev-parse", "rev-list", "ls-tree", "merge-base", "name-rev", "remote",
                                    "version", "--version"};
        bool plain = reads.count(sub) > 0 && !online;
        for (size_t j = i + 1; j < fields.size(); ++j) {
            const std::string t = fields[j].unknown ? "" : fields[j].text();
            if (!isOption(fields[j])) continue;
            // A patch or a pickaxe search converts file contents with the repository's programs.
            static const Names showsContent = {"-p", "-u", "--patch", "-c", "--cc", "-m", "--raw", "--stat",
                                               "--numstat", "--shortstat", "--dirstat", "--summary", "--check"};
            static const Names runsPrograms = {"--ext-diff", "--textconv", "--exec", "--upload-pack",
                                               "--open-files-in-pager", "--output", "--file", "--edit",
                                               "--edit-description", "--show-signature", "--verify"};
            const auto named = [&t](const std::string& option) { return longIs(t, option); };
            if (t.substr(0, t.find('=')) == "--short") continue;  // an option of its own, not a short --shortstat
            if (showsContent.count(t) || t.rfind("-S", 0) == 0 || t.rfind("-G", 0) == 0 || t.rfind("-L", 0) == 0 ||
                t == "-O" || t == "-F" || t == "-e" || t.find("%G") != std::string::npos ||
                std::any_of(showsContent.begin(), showsContent.end(), [&t](const std::string& option) {
                    return gaia::detail::mayBeLongOption(t, option);
                }) || std::any_of(runsPrograms.begin(), runsPrograms.end(), named)) {
                plain = false;
            }
        }
        if (!plain) opaque("git " + named(sub) + " can run programs the repository's own settings name");
        // A leading commit message is prose. Keep the approval above and check every file operand,
        // including a path following the end-of-options marker or a message read with -F.
        size_t first = i + 1;
        while (sub == "commit" && first < fields.size() && !fields[first].unknown) {
            const std::string opt = fields[first].text();
            if ((opt == "-m" || opt == "--message") && first + 1 < fields.size()) {
                first += 2;
            } else if (opt.rfind("--message=", 0) == 0 || (opt.size() > 2 && opt.rfind("-m", 0) == 0)) {
                ++first;
            } else {
                break;
            }
        }
        // In git grep, a pattern is text. Only skip known switches and patterns.
        // A pattern file (-f), an unfamiliar option or -- leaves the rest to the file checks.
        if (sub == "grep") {
            static const Names flags = {"-n", "--line-number", "-i", "--ignore-case", "-F", "--fixed-strings",
                                        "-E", "--extended-regexp", "-l", "--files-with-matches", "-w", "--word-regexp"};
            bool explicitPattern = false;
            while (first < fields.size() && !fields[first].unknown && !fields[first].wildcard) {
                const std::string word = fields[first].text();
                if (flags.count(word)) {
                    ++first;
                } else if (word == "-e" && first + 1 < fields.size() && !fields[first + 1].unknown &&
                           !fields[first + 1].wildcard) {
                    explicitPattern = true;
                    first += 2;
                } else {
                    if (!explicitPattern && !isOption(fields[first])) ++first;
                    break;
                }
            }
        }
        operands(fields, first, st, false);
    }

    void bounded(const std::vector<Field>& fields, size_t from, const State& st, const std::string& name) {
        const auto text = [&](size_t i) { return fields[i].unknown ? std::string() : fields[i].text(); };
        changing_ = changingPrograms().count(name) > 0;
        alters_ = alteringPrograms().count(name) > 0;
        makes_ = name == "mkdir" || name == "touch";
        std::string shortFlags;
        bool dereference = false, expression = false, scriptFile = false, recursive = false, keepsLinks = false, symbolic = false;
        // Harmless options that are the start of one in the list below, by the programs that have them.
        static const std::map<std::string, Names> ownOptions = {
            {"grep", {"--exclude", "--include", "--file"}}, {"egrep", {"--exclude", "--include", "--file"}},
            {"fgrep", {"--exclude", "--include", "--file"}}, {"rg", {"--file", "--files"}},
            {"du", {"--exclude"}}, {"diff", {"--exclude"}}, {"tar", {"--exclude", "--compress", "--file"}},
            {"sed", {"--file"}}, {"zip", {"--exclude", "--include"}},
            {"touch", {"--reference"}}, {"truncate", {"--reference"}}, {"date", {"--reference"}},
            {"chmod", {"--reference"}}, {"chown", {"--reference"}}, {"chgrp", {"--reference"}}};
        const auto own = ownOptions.find(name);
        for (size_t i = from + 1; i < fields.size(); ++i) {
            if (!isOption(fields[i])) continue;
            const std::string t = text(i);
            if (t == "--") break;
            const bool itsOwn = own != ownOptions.end() && own->second.count(t.substr(0, t.find('='))) > 0;
            // Options that run a program, or take their file names from a file or from input.
            for (const char* runs : {"--pre", "--hostname-bin", "--compress-program", "--filter", "--unzip-command",
                                     "--names-stdin",
                                     "--files0-from", "--files-from", "--to-file", "--from-file", "--exclude-from",
                                     "--include-from", "--reference-file"}) {
                if (!itsOwn && longIs(t, runs)) opaque(name + " is given " + std::string(runs) + ", which names a program or a list of files");
            }
            if ((name == "tar" && (t == "-T" || t == "-X")) || (name == "zip" && (t == "-@" || t == "-TT" || t == "-i@")) ||
                (name == "file" && t == "-f") ||
                ((name == "xz" || name == "unxz") && longIs(t, "--files"))) {
                opaque(name + " " + t + " takes its file names from a file or from input");
            }
            if (t[1] != '-') shortFlags += t.substr(1);
            for (const char* option : {"--dereference", "--dereference-recursive", "--follow", "--recursive-dereference"}) {
                dereference = dereference || gaia::detail::mayBeLongOption(t, option);
            }
            recursive = recursive || longIs(t, "--recursive") || longIs(t, "--recurse-paths") || longIs(t, "--recurse-patterns");
            keepsLinks = keepsLinks || longIs(t, "--archive") || longIs(t, "--no-dereference") || longIs(t, "--symlinks");
            symbolic = symbolic || longIs(t, "--symbolic");
            if (t == "-e" || t == "-f" || longIs(t, "--regexp") || longIs(t, "--file") || longIs(t, "--expression")) expression = true;
            if (t == "-f" || longIs(t, "--file")) scriptFile = true;
        }
        const auto flag = [&](char c) { return shortFlags.find(c) != std::string::npos; };
        const bool grepLike = name == "grep" || name == "egrep" || name == "fgrep" || name == "rg";
        bool follows = dereference;
        if (grepLike) follows = follows || (name != "rg" && flag('R')) || (name == "rg" && flag('L'));
        else if (name == "zip") follows = follows || ((flag('r') || recursive) && !flag('y') && !keepsLinks);
        else if (name == "diff") follows = follows || flag('r') || recursive;
        else if (name == "tar") follows = follows || flag('h') || flag('L');
        else if (name == "cp" || name == "du" || name == "ls" || name == "chmod" || name == "chown" || name == "chgrp" ||
                 name == "stat" || name == "file" || name == "tree") {
            follows = follows || flag('L') || (name != "ls" && name != "stat" && name != "file" && flag('H')) ||
                      (name == "tree" && flag('l'));
        }

        size_t first = from + 1;
        bool skipFirst = false;
        if (grepLike) {
            skipFirst = !expression;
        } else if (name == "sed") {
            const bool inPlace = flag('i') || std::any_of(fields.begin(), fields.end(), [](const Field& f) {
                return !f.unknown && longIs(f.text(), "--in-place");
            });
            std::vector<std::string> scripts;
            size_t operandAt = std::string::npos;
            for (size_t i = from + 1; i < fields.size(); ++i) {
                const std::string t = text(i);
                if (fields[i].unknown) {
                    opaque("a sed script or file name is worked out while the command runs");
                    return;
                }
                // Its value follows = or the option's letter (-ne1p), else it is the next word.
                const bool letters = t.size() > 1 && t[0] == '-' && t[1] != '-';
                const size_t at = letters ? t.find_first_of("efil", 1) : t.find('=');
                const std::string value = at == std::string::npos ? "" : t.substr(at + 1);
                const char letter = letters && at != std::string::npos ? t[at] : 0;
                // -i.bak keeps the old file under another name.
                if ((letter == 'i' || longIs(t, "--in-place")) && !value.empty()) out_.writes.complete = false;
                if (letter == 'e' || longIs(t, "--expression")) {
                    if (!value.empty()) scripts.push_back(value);
                    else if (i + 1 < fields.size()) scripts.push_back(text(++i));
                } else if (letter == 'f' || longIs(t, "--file")) {
                    opaque("sed runs a script file, which GAIA does not read");
                    if (!value.empty()) path({escaped(value), false, false}, st);
                    else if (i + 1 < fields.size()) path(fields[++i], st);
                } else if (isOption(fields[i])) {
                    if ((letter == 'l' && value.empty()) || takesNextWord(t, {"--line-length"})) ++i;
                    continue;
                } else if (scripts.empty() && operandAt == std::string::npos && !scriptFile) {
                    scripts.push_back(t);
                    operandAt = i;
                } else {
                    path(fields[i], st, inPlace);
                }
            }
            for (const auto& s : scripts) {
                if (sedScriptIsPlain(s)) continue;
                opaque("the sed script can write, read or run something else (w, r, e)");
                // `e command` runs the rest of the line in a shell.
                for (size_t at = 0; at < s.size(); ++at) {
                    if (s[at] != 'e' || (at > 0 && std::isalpha(static_cast<unsigned char>(s[at - 1]))) || at + 1 >= s.size() || s[at + 1] != ' ') continue;
                    State copy = st;
                    nested(s.substr(at + 2, s.find('\n', at) == std::string::npos ? std::string::npos : s.find('\n', at) - at - 2), copy, false);
                }
            }
            return;
        } else if (name == "awk" || name == "gawk" || name == "mawk" || name == "nawk") {
            bool programSeen = false;
            // A letter that names a program or a file, unless -v or -F took the rest of the word first.
            const auto steersAwk = [](const std::string& t) {
                const size_t at = t.find_first_of("vFfeEildopDW", 1);
                return at != std::string::npos && t[at] != 'v' && t[at] != 'F';
            };
            // Every other long option of gawk can name a program, a file to read or a file to write.
            static const Names harmless = {"--assign", "--field-separator", "--posix", "--traditional", "--sandbox",
                                           "--re-interval", "--characters-as-bytes", "--bignum", "--csv",
                                           "--non-decimal-data", "--lint", "--optimize", "--no-optimize",
                                           "--use-lc-numeric", "--version", "--help"};
            for (size_t i = from + 1; i < fields.size(); ++i) {
                const std::string t = text(i);
                if (fields[i].unknown) {
                    opaque("an awk program or file name is worked out while the command runs");
                    return;
                }
                if (!programSeen && (t == "-f" || t == "-i" || t == "-l" || t == "-E")) {
                    opaque("awk runs a program file, which GAIA does not read");
                    programSeen = true;
                    if (i + 1 < fields.size()) path(fields[++i], st);
                } else if (!programSeen && t.size() > 1 && t[0] == '-' && t != "--" &&
                           (t[1] == '-' ? !harmless.count(t.substr(0, t.find('='))) : steersAwk(t))) {
                    opaque("awk is given " + t.substr(0, t.find('=')) + ", which can name a program or a file");
                    for (size_t j = i; j < fields.size(); ++j) commandsInAwk(text(j), st);
                    looseOperands(fields, i, st);
                    return;
                } else if (!programSeen && (t == "-v" || t == "-F" || t == "--assign" || t == "--field-separator")) {
                    ++i;
                } else if (!programSeen && isOption(fields[i])) {
                    continue;
                } else if (!programSeen) {
                    programSeen = true;
                    if (!awkProgramIsPlain(t)) {
                        opaque("the awk program can run a command or choose its own files");
                        commandsInAwk(t, st);
                    }
                } else if (t.find('=') == std::string::npos || !isName(t.substr(0, t.find('=')))) {
                    path(fields[i], st);
                }
            }
            return;
        } else if (name == "dd") {
            for (size_t i = from + 1; i < fields.size(); ++i) {
                const std::string t = fields[i].pattern;
                if (fields[i].unknown) opaque("a file name in it is worked out while the command runs");
                else if (t.rfind("if=", 0) == 0) path({t.substr(3), false, hasWildcard(t.substr(3))}, st);
                else if (t.rfind("of=", 0) == 0) path({t.substr(3), false, hasWildcard(t.substr(3))}, st, true);
            }
            return;
        } else if (name == "tar") {
            // tar xzf a.tgz: the first word is the flags.
            if (first < fields.size() && !isOption(fields[first]) && !fields[first].unknown) {
                shortFlags += text(first);
                ++first;
            }
            for (size_t i = from + 1; i < fields.size(); ++i) {
                const std::string t = text(i);
                static const Names steers = {"--to-command", "--use-compress-program", "--checkpoint-action",
                                             "--rsh-command", "--info-script", "--new-volume-script",
                                             "--absolute-names", "--to-stdout", "--transform", "--xform",
                                             "--strip-components"};
                if (t.substr(0, t.find('=')) == "--checkpoint") continue;
                if (t == "-I" || t == "-s" ||
                    std::any_of(steers.begin(), steers.end(), [&t](const std::string& o) { return longIs(t, o); })) {
                    opaque("tar is given an option that runs a program or changes where files land");
                }
            }
            if (shortFlags.find('P') != std::string::npos) opaque("tar keeps absolute paths (-P)");
            if (shortFlags.find('x') != std::string::npos || std::any_of(fields.begin(), fields.end(), [](const Field& f) {
                    return !f.unknown && (gaia::detail::mayBeLongOption(f.text(), "--extract") ||
                                          gaia::detail::mayBeLongOption(f.text(), "--get"));
                })) {
                unpacking();
            }
        } else if (name == "unzip" || name == "gunzip" || name == "bunzip2" || name == "unxz") {
            if (name == "unzip") {
                // -l, -t, -v, -Z and -p only list, test or print. Any extraction flag present
                // (-o, -x, -d, -j, -q and their kin, in any short cluster) makes it an unpack.
                const bool listed = shortFlags.find_first_of("ltvZp") != std::string::npos;
                bool extracts = shortFlags.find_first_of("confuxdjq") != std::string::npos;
                for (size_t i = from + 1; i < fields.size() && !extracts; ++i) {
                    if (fields[i].unknown) continue;
                    const std::string t = text(i);
                    if (t == "--") break;
                    if (t.rfind("--", 0) == 0) extracts = true;
                }
                if (!listed || extracts) unpacking();
            }
        } else if (name == "ln") {
            link(fields, from, st, flag('s') || symbolic);
            return;
        } else if (name == "cp" || name == "mv" || name == "install") {
            // A link that is moved or copied as a link points somewhere new.
            const bool movesLinks = name == "mv" || recursive || keepsLinks || flag('R') || flag('r') || flag('a') ||
                                    flag('P') || flag('d');
            if (ws_ && movesLinks) {
                for (size_t i = first; i < fields.size(); ++i) {
                    if (fields[i].unknown || isOption(fields[i])) continue;
                    for (const auto& base : st.folders) {
                        const std::string real = (fs::u8path(base) / fs::u8path(fields[i].text())).u8string();
                        const std::string source = isAbsolute(fields[i].text()) ? fields[i].text() : real;
                        if (mayLook(source) && Workspace::holdsLinks(source)) movingLinks();
                    }
                }
            }
        }
        // A size is not the files' contents: a folder named here gets a run card, never a grant of it.
        if (std::none_of(fields.begin() + from + 1, fields.end(), [](const Field& f) { return f.unknown; })) {
            std::vector<std::string> args;
            for (size_t i = from + 1; i < fields.size(); ++i) args.push_back(fields[i].text());
            if (Workspace::reportsOnlySizes(name, args)) return;
        }
        operands(fields, first, st, inPlaceWriters().count(name) > 0, skipFirst);
        if (name == "sort" || name == "shuf" || name == "tree" || name == "iconv") {
            // -o FILE is written in place.
            for (size_t i = first; i + 1 < fields.size(); ++i) {
                if (takesNextWord(text(i), {"-o", "--output"})) path(fields[i + 1], st, true);
            }
            for (size_t i = first; i < fields.size(); ++i) {
                const std::string t = text(i);
                const size_t eq = t.find('=');
                if (eq != std::string::npos && gaia::detail::mayBeLongOption(t, "--output")) {
                    path({escaped(t.substr(eq + 1)), false, false}, st, true);
                }
            }
        }
        if (name == "cp" || name == "install") {
            // Copying over a file writes into it, so the last word is checked as a write.
            for (size_t i = fields.size(); i-- > first;) {
                if (fields[i].unknown || isOption(fields[i])) continue;
                path(fields[i], st, true);
                break;
            }
        }
        if (!follows) return;
        bool named = false;
        for (size_t i = first; i < fields.size(); ++i) {
            if (fields[i].unknown || isOption(fields[i])) continue;
            named = true;
            followedTree(fields[i], st);
        }
        if (!named) followedTree({".", false, false}, st);
    }

    // The command lines an awk program hands to a shell: system("..."), "..." | getline, print | "...".
    void commandsInAwk(const std::string& program, const State& st) {
        for (size_t i = 0; i < program.size(); ++i) {
            if (program[i] != '"') continue;
            std::string text;
            const size_t open = i;
            for (++i; i < program.size() && program[i] != '"'; ++i) {
                if (program[i] == '\\' && i + 1 < program.size()) ++i;
                text += program[i];
            }
            const size_t before = program.find_last_not_of(" \t", open == 0 ? 0 : open - 1);
            const size_t after = program.find_first_not_of(" \t", i + 1);
            const bool piped = (before != std::string::npos && open > 0 && program[before] == '|') ||
                               (after != std::string::npos && program[after] == '|');
            const bool called = before != std::string::npos && open > 0 && program[before] == '(' && before >= 6 &&
                                program.compare(before - 6, 6, "system") == 0;
            if (!piped && !called) continue;
            State copy = st;
            nested(text, copy, false);
        }
    }

    // ln: a link made here must not lead outside, since a later word on the same line can read through it.
    void link(const std::vector<Field>& fields, size_t from, const State& st, bool symbolic) {
        std::vector<Field> names;
        for (size_t i = from + 1; i < fields.size(); ++i) {
            if (fields[i].unknown) {
                opaque("a file name in it is worked out while the command runs");
                return;
            }
            if (!isOption(fields[i])) names.push_back(fields[i]);
        }
        if (names.empty()) return;
        if (!symbolic) {
            for (const auto& n : names) path(n, st);
            return;
        }
        // The last word is the link (or the folder it goes in); a relative target is read from there.
        const Field where = names.size() > 1 ? names.back() : Field{".", false, false};
        path(where, st);
        if (!ws_) return;
        for (size_t i = 0; i + (names.size() > 1 ? 1 : 0) < names.size(); ++i) {
            const std::string target = names[i].text();
            if (isAbsolute(target) || target[0] == '~') path(names[i], st);
            for (const auto& base : st.folders) {
                std::error_code ec;
                fs::path linkDir = fs::u8path(isAbsolute(where.text()) ? where.text() : (fs::u8path(base) / fs::u8path(where.text())).u8string());
                if (!mayLook(linkDir.u8string())) continue;
                if (!fs::is_directory(linkDir, ec)) linkDir = linkDir.parent_path();
                if (!isAbsolute(target)) place(target, linkDir.u8string(), target, true, false);
            }
        }
    }

    // --- grammar ----------------------------------------------------------

    // Counts how deep the command being read is nested. Each level uses stack.
    struct Nested {
        int& depth;
        explicit Nested(int& d) : depth(d) { ++depth; }
        ~Nested() { --depth; }
    };

    static bool isOp(const std::vector<Token>& t, size_t i, const char* op) {
        return i < t.size() && t[i].kind == Token::Op && t[i].text == op;
    }

    void list(const std::vector<Token>& t, size_t& i, State& st, bool untilParen) {
        // Folders the shell is still in if a cd earlier in this && chain failed or was skipped.
        std::vector<std::string> fallback;
        std::string before;  // the operator before this command
        while (i < t.size()) {
            if (isOp(t, i, ")")) {
                if (untilParen) break;
                ++i;
                continue;
            }
            if (t[i].kind == Token::Op) {
                // The && after a leading cd into an allowed folder is not a second command.
                if (!(t[i].text == "&&" && leadingCd_)) {
                    leadingCd_ = false;
                    if (t[i].text != "\n") out_.compound = true;
                }
                before = t[i].text;
                // A pipe met here follows a subshell; what it feeds is not told apart from the rest of the line.
                if (before == "|" || before == "|&") groupPiped_ = true;
                if (before != "&&") {
                    st.folders = merged(std::move(st.folders), fallback);
                    fallback.clear();
                }
                ++i;
                continue;
            }
            // A pipeline: each part runs in its own shell, so nothing it sets or changes lasts.
            bool piped = false;
            for (;;) {
                State part = st;
                part.movedSurely = false;
                // What this command reads from the pipe, when the command before it shows that.
                pipeText_ = piped ? outText_ : std::nullopt;
                pipeFile_ = piped ? outFile_ : std::nullopt;
                outText_.reset();
                outFile_.reset();
                command(t, i, part, piped);
                const bool more = isOp(t, i, "|") || isOp(t, i, "|&");
                if (!more && !piped) {
                    const std::vector<std::string> was = st.folders;
                    st = part;
                    if (st.folders != was) {
                        // The cd is certain when nothing could skip it and its folder is there. Otherwise the
                        // commands after && run only where it worked; anything later may run where it didn't.
                        const bool certain = st.movedSurely && !control_ && before != "&&" && before != "||";
                        if (!certain && isOp(t, i, "&&") && before != "||") fallback = merged(std::move(fallback), was);
                        else if (!certain) st.folders = merged(std::move(st.folders), was);
                    }
                }
                if (!more) break;
                piped = true;
                out_.compound = true;
                ++i;
            }
        }
        st.folders = merged(std::move(st.folders), fallback);
        if (st.folders.size() > kMaxFolders) st.folderUnknown = true;
    }

    void command(const std::vector<Token>& t, size_t& i, State& st, bool pipedIn) {
        if (i >= t.size()) return;
        const Nested level(nesting_);
        if (nesting_ > kMaxNesting) {
            hide("it nests commands too deep to read");
            i = t.size();
            return;
        }
        if (isOp(t, i, "(")) {
            ++i;
            out_.compound = true;
            State inner = st;
            list(t, i, inner, true);
            if (isOp(t, i, ")")) ++i;
        } else if (t[i].kind == Token::WordT) {
            const std::string keyword = t[i].word.bare();
            static const Names opens = {"{", "!", "time", "if", "then", "elif", "else", "while", "until", "do"};
            static const Names closes = {"fi", "done", "}", "esac", "]]"};
            if (opens.count(keyword)) {
                ++i;
                if (keyword != "!" && keyword != "time") out_.compound = control_ = true;
                if (i < t.size() && t[i].kind != Token::Op) command(t, i, st, pipedIn);
                return;
            }
            if (closes.count(keyword)) {
                ++i;
            } else if (keyword == "for" || keyword == "select") {
                forLoop(t, i, st);
                return;
            } else if (keyword == "case" || keyword == "function") {
                opaque(keyword == "case" ? "it branches on a value worked out while the command runs"
                                         : "it defines a shell function");
                out_.unlisted = true;
                out_.compound = true;
                while (i < t.size() && t[i].kind != Token::Op) ++i;
                return;
            } else if (isOp(t, i + 1, "(") && isOp(t, i + 2, ")")) {
                opaque("it defines a shell function");
                out_.unlisted = true;
                out_.compound = true;
                i += 3;
                return;
            }
        }
        std::vector<std::pair<std::string, Word>> assigns;
        std::vector<Word> words;
        std::vector<const Token*> redirs;
        std::vector<Word> targets;
        while (i < t.size() && t[i].kind != Token::Op) {
            if (t[i].kind == Token::Redir) {
                const Token* redir = &t[i++];
                Word target;
                if (redir->text != "<<" && redir->text != "<<-" && i < t.size() && t[i].kind == Token::WordT) target = t[i++].word;
                redirs.push_back(redir);
                targets.push_back(target);
                continue;
            }
            const Word& w = t[i++].word;
            if (words.empty() && !w.parts.empty() && w.parts[0].kind == Part::Lit && !w.parts[0].quoted) {
                const std::string& head = w.parts[0].text;
                size_t eq = head.find('=');
                const std::string name = eq == std::string::npos ? "" : head.substr(0, eq > 0 && head[eq - 1] == '+' ? eq - 1 : eq);
                if (isName(name)) {
                    Word value = w;
                    value.parts[0].text = head.substr(eq + 1);
                    assigns.emplace_back(name, value);
                    continue;
                }
            }
            words.push_back(w);
        }
        record(assigns, words, redirs, targets, pipedIn);
        simple(assigns, words, redirs, targets, st, pipedIn);
    }

    // Note a brace list in the word ({a,b}, {1..3}), and whether what it gives may be an option, a path
    // outside the folder or a wildcard. Anything not settled at a glance counts.
    static void noteBraces(const Word& w, ShellPart& part) {
        std::string text, marks;  // `marks` keeps the braces and commas bash reads as such
        bool literal = true;
        for (const Part& p : w.parts) {
            literal = literal && p.kind == Part::Lit;
            const bool plain = p.kind == Part::Lit && !p.quoted;
            for (const char c : p.kind == Part::Lit ? p.text : std::string("$")) {
                text += c;
                marks += plain && (c == '{' || c == ',' || c == '}') ? c : ' ';
            }
        }
        const size_t open = marks.find('{'), close = marks.rfind('}');
        if (open == std::string::npos || close == std::string::npos || close < open) return;
        if (marks.find(',', open) >= close && text.find("..", open) >= close) return;
        part.braces = true;
        // An empty choice ({,a}) lets what follows a list start the word.
        const bool emptyChoice = marks.find("{,") != std::string::npos || marks.find(",,") != std::string::npos ||
                                 marks.find(",}") != std::string::npos;
        const auto leaves = [](char c) { return c == '-' || c == '/'; };
        bool hides = !literal || leaves(text[0]) || text.find_first_of("~*?[:\\") != std::string::npos ||
                     text.find("..") != std::string::npos;
        bool dotStarts = false, dotEnds = false;  // two choices may join into `..`
        for (size_t i = 0; i < text.size(); ++i) {
            const char before = i > 0 ? marks[i - 1] : ' ';
            hides = hides || (open == 0 && leaves(text[i]) && (before == '{' || before == ',' || (before == '}' && emptyChoice)));
            dotStarts = dotStarts || (text[i] == '.' && before != ' ');
            dotEnds = dotEnds || (text[i] == '.' && i + 1 < text.size() && marks[i + 1] != ' ');
        }
        part.bracesHide = part.bracesHide || hides || (dotStarts && dotEnds);
    }

    // Add this command to what the line runs.
    void record(const std::vector<std::pair<std::string, Word>>& assigns, const std::vector<Word>& words,
                const std::vector<const Token*>& redirs, const std::vector<Word>& targets, bool pipedIn) {
        ShellPart part;
        part.fed = pipedIn || groupPiped_;
        const auto text = [&](const Word& w) {
            std::string out;
            for (const Part& p : w.parts) {
                // `$?` is a number; anything else worked out here could be any word.
                if (p.kind == Part::Sub || (p.kind == Part::Unknown && p.text != "?")) out_.unlisted = true;
                out += (p.kind == Part::Lit ? "" : "$") + p.text;
            }
            return out;
        };
        for (const auto& [name, value] : assigns) {
            text(value);
            if (steers(name)) out_.unlisted = true;
            part.redirects = true;
        }
        for (const Word& w : words) {
            part.words.push_back(text(w));
            part.text += (part.text.empty() ? "" : " ") + written(w);
            part.expands = part.expands || std::any_of(w.parts.begin(), w.parts.end(), [](const Part& p) { return p.kind != Part::Lit; });
            noteBraces(w, part);
            part.quotes = part.quotes || std::any_of(w.parts.begin(), w.parts.end(), [](const Part& p) { return p.quoted; });
        }
        size_t appends = 0;
        bool onlyAppend = assigns.empty();
        for (size_t r = 0; r < redirs.size(); ++r) {
            const std::string to = text(targets[r]);
            const std::string& body = redirs[r]->heredoc;
            if (redirs[r]->bodyExpands && (body.find('`') != std::string::npos || body.find("$(") != std::string::npos)) out_.unlisted = true;
            const bool stream = redirs[r]->text == ">&" && to.find_first_not_of("0123456789-") == std::string::npos;
            part.redirects = part.redirects || (!redirs[r]->hasBody && to != "/dev/null" && !stream);
            part.fed = part.fed || redirs[r]->text[0] == '<';
            // Joining stderr to stdout (2>&1) adds no file destination.
            if (redirs[r]->text == ">>") ++appends;
            else if (!stream || to != "1") onlyAppend = false;
        }
        part.appendRedirect = onlyAppend && appends == 1;
        out_.commands.push_back(std::move(part));
    }

    void forLoop(const std::vector<Token>& t, size_t& i, State& st) {
        out_.compound = control_ = true;
        ++i;
        const std::string name = i < t.size() && t[i].kind == Token::WordT ? t[i].word.bare() : "";
        if (i < t.size() && t[i].kind == Token::WordT) ++i;
        Value value;
        if (!isName(name) || i >= t.size() || t[i].kind != Token::WordT || t[i].word.bare() != "in") {
            opaque("it loops over values worked out while the command runs");
            value.unknown = true;
        } else {
            for (++i; i < t.size() && t[i].kind == Token::WordT; ++i) {
                std::vector<std::string> subs;
                const std::vector<Field> listed = expand(t[i].word, st, subs);
                for (const auto& s : subs) nested(s, st, false);
                for (const auto& f : listed) {
                    if (f.unknown) {
                        value.unknown = true;
                    } else if (!f.wildcard) {
                        value.values.push_back(f.text());
                    } else {
                        // The names the shell fills in: read from a folder, so that folder is checked.
                        path(f, st);
                        for (const auto& base : st.folders) {
                            std::vector<std::string> found;
                            if (!glob(base, f.pattern, found)) value.unknown = true;
                            for (const auto& m : found) {
                                value.values.push_back(m);
                                if (f.pattern.find('/') == std::string::npos) value.values.push_back(fs::u8path(m).filename().u8string());
                            }
                        }
                    }
                }
            }
            if (value.values.size() > kMaxAlternatives) value = {{}, true};
        }
        if (isName(name)) st.vars[name] = value;
    }

    void simple(const std::vector<std::pair<std::string, Word>>& assigns, const std::vector<Word>& words,
                const std::vector<const Token*>& redirs, const std::vector<Word>& targets, State& st, bool pipedIn) {
        // The command after a leading cd into an allowed folder counts as the first one.
        const bool afterLeadingCd = leadingCd_;
        leadingCd_ = false;
        if (++commands_ > 1 && !afterLeadingCd) out_.compound = true;
        changing_ = alters_ = makes_ = false;
        // This command, for a refusal to quote; a substitution judged inside it restores it.
        std::string mine;
        for (const auto& [name, word] : assigns) mine += (mine.empty() ? "" : " ") + name + "=" + written(word);
        for (const auto& w : words) mine += (mine.empty() ? "" : " ") + written(w);
        struct Restore {
            std::string& slot;
            std::string saved;
            ~Restore() { slot = std::move(saved); }
        } restore{current_, std::exchange(current_, std::move(mine))};
        std::vector<std::string> subs;
        std::vector<Field> fields;
        bool programMulti = false;
        for (size_t w = 0; w < words.size(); ++w) {
            const std::vector<Field> expanded = expand(words[w], st, subs);
            if (w == 0) programMulti = multi_;
            fields.insert(fields.end(), expanded.begin(), expanded.end());
        }
        Call call;
        call.pipedIn = pipedIn;
        std::string stdinText;
        Field stdinFile;
        if (pipedIn && pipeText_) {
            stdinText = *pipeText_;
            call.stdinText = &stdinText;
        } else if (pipedIn && pipeFile_) {
            stdinFile = *pipeFile_;
            call.stdinFile = &stdinFile;
        }
        for (size_t r = 0; r < redirs.size(); ++r) {
            const std::string& op = redirs[r]->text;
            if (op == "<<" || op == "<<-") {
                if (!redirs[r]->hasBody) {
                    call.stdinFromFile = true;
                    continue;
                }
                stdinText = redirs[r]->heredoc;
                call.stdinText = &stdinText;
                if (redirs[r]->bodyExpands) {
                    // The shell runs every $( ) in the body before the command reads it.
                    Word body;
                    Lexer lexer(redirs[r]->heredoc);
                    const bool closed = lexer.quotedText(body);
                    if (lexer.uncertain) out_.uncertain = out_.unlisted = true;
                    if (!closed) {
                        hide("a heredoc's quoting can't be read");
                    } else {
                        const std::vector<Field> text = expand(body, st, subs);
                        if (text.size() == 1 && !text[0].unknown) stdinText = text[0].text();
                        else call.stdinText = nullptr, call.stdinFromFile = true;
                    }
                }
                continue;
            }
            const std::vector<Field> target = expand(targets[r], st, subs);
            if (op == "<<<") {
                if (target.size() == 1 && !target[0].unknown) {
                    stdinText = target[0].text();
                    call.stdinText = &stdinText;
                } else {
                    call.stdinFromFile = true;
                }
                continue;
            }
            if (op == "<" || op == "<>") {
                call.stdinFromFile = true;
                call.stdinText = nullptr;
                if (target.size() == 1 && !target[0].unknown && !target[0].wildcard) {
                    stdinFile = target[0];
                    call.stdinFile = &stdinFile;
                }
            }
            for (const auto& f : target) {
                const std::string text = f.unknown ? "" : f.text();
                if ((op == ">&" || op == "<&") && !f.unknown &&
                    (text == "-" || text.find_first_not_of("0123456789") == std::string::npos)) {
                    continue;
                }
                path(f, st, op[0] == '>' || op[0] == '&' || op == "<>");
            }
        }
        for (const auto& [name, word] : assigns) {
            const std::vector<Field> value = expand(word, st, subs, false);
            Value v;
            for (const auto& f : value) {
                if (f.unknown) v.unknown = true;
                else v.values.push_back(f.text());
            }
            if (value.empty()) v.values.push_back("");
            if (words.empty()) assign(st, name, v);
            else call.prefixEnv.insert(name);
        }
        for (const auto& body : subs) nested(body, st, false);
        if (fields.empty()) return;
        if (programMulti) {
            hide("the program it runs is worked out while the command runs");
            return;
        }
        // What a plain echo or cat hands the next command in a pipe.
        if (!fields[0].unknown) {
            const std::string program = fields[0].text();
            std::vector<const Field*> named;
            bool known = true;
            for (size_t i = 1; i < fields.size(); ++i) {
                known = known && !fields[i].unknown && !fields[i].wildcard;
                if (!isOption(fields[i])) named.push_back(&fields[i]);
            }
            if (program == "echo" && known && named.size() + 1 == fields.size()) {
                std::string text;
                for (const Field* f : named) text += (text.empty() ? "" : " ") + f->text();
                outText_ = text;
            } else if (program == "cat" && known && named.size() == 1) {
                outFile_ = *named[0];
            } else if (program == "cat" && named.empty() && call.stdinText) {
                outText_ = *call.stdinText;
            } else if (program == "cat" && named.empty() && call.stdinFile) {
                outFile_ = *call.stdinFile;
            }
        }
        run(fields, st, call, 0);
        // A first-command cd that certainly landed in a folder the agent may use (and may
        // change) is set aside for the && and the one command after it: they are judged as
        // that command alone would be. Anything else about the line keeps counting.
        if (!afterLeadingCd && commands_ == 1 && depth_ == 0 && !control_ && ws_ && !fields[0].unknown &&
            fields[0].text() == "cd" && out_.outsideWord.empty() && out_.opaque.empty() && out_.hidden.empty() &&
            !st.folderUnknown && st.movedSurely && !st.folders.empty() &&
            std::all_of(st.folders.begin(), st.folders.end(),
                        [&](const std::string& folder) { return ws_->locate(folder, "").allowed && !ws_->readOnlyAt(folder); })) {
            leadingCd_ = true;
        }
    }

    const Workspace* ws_;
    const std::map<std::string, std::string>& env_;
    ShellJudgement& out_;
    std::vector<ShellScriptInvocation>* invocations_;
    const std::string start_;  // the folder the shell is in
    const std::function<bool(const std::string&)>& outsideShare_;
    int depth_ = 0;
    int nesting_ = 0;
    int commands_ = 0;
    size_t words_ = 0;
    size_t entriesSeen_ = 0;
    bool multi_ = false;
    bool leadingCd_ = false;  // a leading cd into an allowed folder, set aside for one && command
    bool groupPiped_ = false;  // a subshell's output was piped on, so any later command may read it
    bool control_ = false;  // an if, a loop or a group was seen: a command may be skipped or repeated
    bool changing_ = false;  // the program being judged makes or changes the files it names
    bool alters_ = false;    // ...and every file it names is made, moved or deleted
    bool makes_ = false;     // ...or only made: mkdir, touch
    bool reader_ = true;     // the program being judged only reads (pureReaders()), so may read a read-only folder
    std::vector<std::string> searchPath_;
    std::vector<std::string> endings_{""};  // what the shell may add to a program's name
#ifdef _WIN32
    mutable std::map<std::string, std::set<std::string>> searchPathKeys_;  // by the folder relative entries start from
    mutable std::map<std::wstring, std::set<std::wstring>> filesIn_;  // lower-cased names, by folder
#endif
    std::optional<std::string> outText_, pipeText_;
    std::optional<Field> outFile_, pipeFile_;
    std::string current_;  // the command being judged, roughly as written

    void unpacking() {
        if (!unpacks_) unpackAt_ = current_;
        unpacks_ = true;
    }
    void movingLinks() {
        if (!movesLinks_) linkAt_ = current_;
        movesLinks_ = true;
    }

public:
    bool unpacks_ = false;     // an archive is unpacked: links it holds appear mid-line
    bool movesLinks_ = false;  // a link is moved or copied as a link
    std::string unpackAt_, linkAt_;
};

}  // namespace

namespace detail {
bool offLimitsShare(const std::string& path, const std::string& from,
                    const std::function<bool(const std::string&)>& outsideShare) {
    if (outsideShare) return outsideShare(path);
    if (!paths::namesShare(path)) return false;
    const auto spelled = [](const fs::path& p) { return lowerAscii(p.lexically_normal().generic_u8string()); };
    std::error_code ec;
    std::string folder = spelled(from.empty() ? fs::current_path(ec) : fs::u8path(from));
    if (!paths::namesShare(folder)) return true;
    if (folder.back() != '/') folder += '/';
    return (spelled(fs::u8path(path)) + "/").rfind(folder, 0) != 0;
}

std::function<void(const std::string&)>& beforeShellLookup() {
    static std::function<void(const std::string&)> watch;
    return watch;
}
}  // namespace detail

ShellJudgement judgeShellCommand(const std::string& command, const std::string& cwd,
                                 const std::map<std::string, std::string>& env, const Workspace* ws,
                                 const std::function<bool(const std::string&)>& outsideShare) {
    return judgeShellCommandWithScripts(command, cwd, env, ws, nullptr, outsideShare);
}

ShellJudgement judgeShellCommandWithScripts(
    const std::string& command, const std::string& cwd, const std::map<std::string, std::string>& env,
    const Workspace* ws, std::vector<ShellScriptInvocation>* invocations,
    const std::function<bool(const std::string&)>& outsideShare) {
    if (invocations) invocations->clear();
    ShellJudgement out;
    // Shells differ on a carriage return: a blank, a letter or nothing.
    if (command.find('\r') != std::string::npos) out.uncertain = out.unlisted = true;
    if (command.size() > kMaxCommandBytes) {
        out.opaque = out.hidden = "it is too long to check";
        return out;
    }
    State st;
    std::string start = cwd;
    if (start.empty()) {
        if (ws && !ws->roots().empty()) {
            start = ws->roots().front();
        } else {
            std::error_code ec;
            start = fs::current_path(ec).u8string();
        }
    }
    st.folders.push_back(start);
    // The shell drops a NUL byte, so the command would not run as it reads here.
    if (command.find('\0') != std::string::npos) {
        out.outsideWord = "a NUL byte";
        out.refusal = "Refused: the command holds a NUL byte, which the shell drops before it runs the line, so the "
                      "line can't be checked as written. Send the command without it.";
        return out;
    }
    for (const auto& [name, value] : env) {
        if (steers(name)) out.opaque = "an earlier command changed " + named(name) + ", which decides what later commands do";
        (void)value;
    }
    Judge judge(ws, env, out, invocations, start, outsideShare);
#ifdef _WIN32
    judge.script(rewriteCmdNullRedirects(command), st, 0);  // as ShellSession hands it to bash
#else
    judge.script(command, st, 0);
#endif
    // Which branch runs, and what each round of a loop names, is not known here.
    if (judge.branches()) out.writes.complete = false;
    // A link that appears part-way through a line can't be followed by a check made before the line runs.
    if (out.compound && (judge.unpacks_ || judge.movesLinks_) && out.opaque.empty()) {
        out.opaque = judge.unpacks_ ? "it unpacks an archive, and the archive may hold links: run the unpack as its own command"
                                    : "it moves a link and then runs more commands";
        out.opaqueAt = judge.unpacks_ ? judge.unpackAt_ : judge.linkAt_;
    }
    return out;
}

ShellLine parseShellLine(const std::string& command) {
    std::vector<Token> tokens;
    if (command.size() > kMaxCommandBytes || !Lexer(command).run(tokens)) return {};
    static const Names opens = {"{", "if", "while", "until", "for", "select", "case"};
    static const Names closes = {"}", "fi", "done", "esac"};
    static const Names leads = {"then", "elif", "else", "do", "!", "time"};
    const auto plain = [](const Word& w) {
        std::string text;
        for (const Part& p : w.parts) text += (p.kind == Part::Lit ? "" : "$") + p.text;
        return text;
    };
    ShellLine line;
    auto& steps = line.steps;
    std::size_t shell = 0;
    struct Group {
        bool paren;
        size_t listStart;  // of the list around it
        size_t first;      // its first step
    };
    std::vector<Group> groups;
    size_t listStart = 0;  // first step a `&` here would put in the background
    size_t pipeFrom = 0;   // first step a `|` here would read from
    const auto open = [&](bool paren) {
        if (paren) {
            // A nested group can start a job before its parent runs its first command.
            line.parents.push_back(shell);
            shell = line.parents.size() - 1;
        }
        groups.push_back({paren, listStart, steps.size()});
        listStart = steps.size();
    };
    const auto close = [&](bool paren) {
        if (groups.empty() || groups.back().paren != paren) return;
        if (paren) shell = line.parents[shell];
        listStart = groups.back().listStart;
        pipeFrom = groups.back().first;
        groups.pop_back();
    };
    for (size_t i = 0; i < tokens.size();) {
        if (tokens[i].kind == Token::Op) {
            const std::string& op = tokens[i++].text;
            if (op == "(") {
                open(true);
            } else if (op == ")") {
                close(true);
            } else if (op == "&") {
                bool first = true;
                for (size_t s = listStart; s < steps.size(); ++s) {
                    if (steps[s].background) continue;
                    steps[s].startsJob = first;
                    first = false;
                    steps[s].background = true;
                    steps[s].jobOwner = shell;
                }
                listStart = steps.size();
            } else if (op == ";" || op == "\n" || op == ";;") {
                listStart = steps.size();
            } else if (op == "|" || op == "|&") {
                for (size_t s = pipeFrom; s < steps.size(); ++s) {
                    if (!steps[s].pipesTo) steps[s].pipesTo = steps.size();
                }
            }
            continue;
        }
        const std::string keyword = tokens[i].kind == Token::WordT ? tokens[i].word.bare() : "";
        if (closes.count(keyword) || leads.count(keyword)) {
            if (closes.count(keyword)) close(false);
            ++i;
            continue;
        }
        if (opens.count(keyword)) {
            open(false);
            ++i;
            // What follows these is a name and its values, not a command.
            if (keyword == "for" || keyword == "select" || keyword == "case") {
                while (i < tokens.size() && tokens[i].kind != Token::Op) {
                    if (tokens[i++].word.bare() == "in" && keyword == "case") break;
                }
            }
            continue;
        }
        ShellStep step;
        for (; i < tokens.size() && tokens[i].kind != Token::Op; ++i) {
            if (tokens[i].kind == Token::WordT) {
                step.words.push_back(plain(tokens[i].word));
                continue;
            }
            const Token& redir = tokens[i];
            if (redir.hasBody) step.input = redir.heredoc;
            if (redir.text == "<<" || redir.text == "<<-") continue;
            if (i + 1 >= tokens.size() || tokens[i + 1].kind != Token::WordT) continue;
            ++i;
            if (redir.text == "<<<") step.input = plain(tokens[i].word);
        }
        if (step.words.empty()) continue;
        step.shell = shell;
        pipeFrom = steps.size();
        steps.push_back(std::move(step));
    }
    return line;
}

}  // namespace gaia
