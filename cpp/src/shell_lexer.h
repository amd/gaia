// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// How bash splits a command line. Every check of a posix command's words reads them here.

#pragma once

#include <algorithm>
#include <cctype>
#include <numeric>
#include <string>
#include <utility>
#include <vector>

namespace gaia::detail::shell {

// ---------------------------------------------------------------------------
// Lexer: bash's words, quotes, expansions, operators and redirections.
// ---------------------------------------------------------------------------

struct Part {
    enum Kind { Lit, Var, Sub, Unknown } kind = Lit;
    std::string text;     // literal text, variable name, or substitution body
    bool quoted = false;  // inside quotes: no splitting, no wildcard
    std::vector<size_t> at = {};  // where each character of a Lit or Sub text sits in the line
};

struct Word {
    std::vector<Part> parts;

    void lit(char c, bool quoted, size_t at = 0) {
        if (parts.empty() || parts.back().kind != Part::Lit || parts.back().quoted != quoted) {
            parts.push_back({Part::Lit, "", quoted});
        }
        parts.back().text += c;
        parts.back().at.push_back(at);
    }
    // `s` was written in one piece at `at`.
    void lit(const std::string& s, bool quoted, size_t at = 0) {
        if (s.empty()) {
            if (quoted) parts.push_back({Part::Lit, "", true});
            return;
        }
        for (const char c : s) lit(c, quoted, at++);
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
    size_t heredocAt = 0;
    Word delimiter;
    bool hasBody = false;
    bool bodyExpands = false;  // an unquoted delimiter: the shell expands $ and ` in the body
};

inline bool isNameStart(char c) { return std::isalpha(static_cast<unsigned char>(c)) || c == '_'; }
inline bool isNameChar(char c) { return std::isalnum(static_cast<unsigned char>(c)) || c == '_'; }
inline bool isName(const std::string& s) {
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
                i += 2;
            } else if (c == '\n') {
                out.push_back({Token::Op, {}, "\n", "", false});
                ++i;
                for (const auto& p : pending) {
                    std::string body;
                    out[p.token].heredocAt = i;
                    while (i < n) {
                        const size_t eol = (std::min)(s_.find('\n', i), n);
                        std::string line = s_.substr(i, eol - i);
                        i = eol < n ? eol + 1 : n;
                        std::string probe = line;
                        if (p.stripTabs) probe.erase(0, probe.find_first_not_of('\t'));
                        if (probe == p.delimiter) break;
                        body += line + "\n";
                    }
                    out[p.token].heredoc = body;
                    out[p.token].hasBody = true;
                }
                pending.clear();
            } else if (c == '#') {
                const size_t from = i + 1;
                i = (std::min)(s_.find('\n', i), n);
                comments.emplace_back(from, i);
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
                    if (!word(i, delimiter)) return false;
                    std::string text;
                    out.back().bodyExpands = true;
                    for (const auto& part : delimiter.parts) {
                        text += part.text;
                        if (part.quoted || part.kind != Part::Lit) out.back().bodyExpands = false;
                    }
                    pending.push_back({out.size() - 1, text, op == "<<-"});
                    out.back().delimiter = std::move(delimiter);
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
                if (!word(i, t.word)) return false;
                out.push_back(std::move(t));
            }
        }
        return true;
    }

    // The positions from `from` up to `to`.
    static std::vector<size_t> span(size_t from, size_t to) {
        std::vector<size_t> at(to - from);
        std::iota(at.begin(), at.end(), from);
        return at;
    }

private:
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
        std::vector<size_t> at;
        for (++i; i < s_.size() && s_[i] != '`'; ++i) {
            if (s_[i] == '\\' && i + 1 < s_.size()) ++i;
            body += s_[i];
            at.push_back(i);
        }
        if (i >= s_.size()) return false;
        ++i;
        w.parts.push_back({Part::Sub, body, quoted, at});
        return true;
    }

    // $'...': ANSI-C quoting is decoded before the path is judged.
    bool ansiString(size_t& i, Word& w) {
        std::string out;
        const size_t from = i + 1;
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
        w.lit(out, true, from);
        return true;
    }

    bool dollar(size_t& i, Word& w, bool quoted) {
        const size_t n = s_.size();
        const char next = i + 1 < n ? s_[i + 1] : '\0';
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
            w.parts.push_back({Part::Sub, s_.substr(i + 2, end - i - 2), quoted, span(i + 2, end)});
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
        w.lit('$', quoted, i);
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
                w.parts.push_back({Part::Sub, s_.substr(i + 2, end - i - 2), true, span(i + 2, end)});
                w.parts.back().kind = Part::Sub;
                w.lit("/dev/fd/63", true, i);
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
                if (s_[i + 1] != '\n') w.lit(s_[i + 1], true, i + 1);
                i += 2;
            } else if (c == '\'') {
                const size_t end = s_.find('\'', i + 1);
                if (end == std::string::npos) return false;
                w.lit(s_.substr(i + 1, end - i - 1), true, i + 1);
                i = end + 1;
            } else if (c == '"') {
                ++i;
                w.lit("", true);
                while (i < n && s_[i] != '"') {
                    const char q = s_[i];
                    if (q == '\\' && i + 1 < n && std::string("$`\"\\\n").find(s_[i + 1]) != std::string::npos) {
                        if (s_[i + 1] != '\n') w.lit(s_[i + 1], true, i + 1);
                        i += 2;
                    } else if (q == '$') {
                        if (!dollar(i, w, true)) return false;
                    } else if (q == '`') {
                        if (!backtick(i, w, true)) return false;
                    } else {
                        w.lit(q, true, i);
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
                w.lit(c, false, i);
                ++i;
            }
        }
        return true;
    }

public:
    bool processSubstitution = false;
    std::vector<std::pair<size_t, size_t>> comments;  // where each one starts and ends, without its #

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

// One argument as the shell reads it: its text without the quotes, and where each character sits in the line.
struct CmdWord {
    std::string text;
    std::vector<size_t> at;
    std::vector<bool> quoted;
    std::string program;  // of its command, lowercased, without a leading @
    size_t index = 0;     // 0 for the program itself
    bool cdPath = false;  // everything a cd or chdir names
    bool nested = false;  // read from text another word hands on
};

// The words of `line` as bash splits them, then those of the text they hand on. `code` is text already handed on.
std::vector<CmdWord> bashWords(const std::string& line, bool code = false);

// No network-share host holds these, so a "host" that does is a regex (`\\S+`, `/\d{3}`).
inline constexpr const char* kRegexSyntax = "+*{}()[]|^$";

// `(/\S+)` in inline code is a regex: Windows would read /\ as a network root, and no host is named S+.
bool isRegexText(const std::string& path);

struct NamedPath {
    size_t at = 0;
    std::string path;
    std::string cut;  // `path` up to its first space or shell character: the program, where a shell runs the text
};

// The absolute and ~/ paths written in `line`, whose words are `words`, each to its end. In `code` also those
// that climb (../x), and those joined to a value: f"{folder}/x", str(p)/x.
std::vector<NamedPath> pathsNamed(const std::string& line, const std::vector<CmdWord>& words, bool code = false);

}  // namespace gaia::detail::shell
