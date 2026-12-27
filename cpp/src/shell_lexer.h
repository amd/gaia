// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// How bash splits a command line. Every check of a posix command's words reads them here.

#pragma once

#include <algorithm>
#include <cctype>
#include <numeric>
#include <set>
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
    size_t from = 0;      // where the part starts in the line
    std::vector<size_t> at = {};  // where each character written in the line sits; empty when none is
    std::vector<bool> slash = {};  // of a Lit: bash dropped an unquoted \ in front of this character
};

struct Word {
    std::vector<Part> parts;

    // One character, written at `at`; `slash` when an unquoted \ before it is dropped.
    void lit(char c, bool quoted, size_t at, bool slash = false) {
        if (parts.empty() || parts.back().kind != Part::Lit || parts.back().quoted != quoted ||
            parts.back().at.size() != parts.back().text.size()) {
            parts.push_back({Part::Lit, "", quoted, at});
        }
        parts.back().text += c;
        parts.back().at.push_back(at);
        parts.back().slash.push_back(slash);
    }
    // Marks the word quoted even when the quotes hold nothing.
    void open(size_t at) {
        if (parts.empty() || parts.back().kind != Part::Lit || !parts.back().quoted || parts.back().at.size() != parts.back().text.size()) {
            parts.push_back({Part::Lit, "", true, at});
        }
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

// Whether bash drops a carriage return before it reads a line. Git Bash does, everywhere; elsewhere it is a letter.
#ifdef _WIN32
constexpr bool kDropsReturns = true;
#else
constexpr bool kDropsReturns = false;
#endif

class Lexer {
public:
    explicit Lexer(const std::string& s) : s_(s) {}

    // False when the line can't be read for sure (an unclosed quote or bracket, a `case` in a substitution).
    bool run(std::vector<Token>& out) {
        size_t i = 0;
        return read(i, out, false);
    }

    // Text the shell expands like the inside of double quotes (a heredoc body): its $ and ` parts.
    bool quotedText(Word& w) {
        for (size_t i = 0; i < s_.size();) {
            if (!quotedPiece(i, w, false)) return false;
        }
        return true;
    }

    // The positions from `from` up to `to`.
    static std::vector<size_t> span(size_t from, size_t to) {
        std::vector<size_t> at(to - from);
        std::iota(at.begin(), at.end(), from);
        return at;
    }

    bool processSubstitution = false;
    bool uncertain = false;  // another shell, or another reading of the text, gives other words
    bool codePoints = false;  // a \u or \U was read, which some shells leave as written
    std::vector<std::pair<size_t, size_t>> comments;  // where each one starts and ends, without its #

private:
    static constexpr size_t npos = std::string::npos;
    static constexpr int kMaxOpen = 64;  // brackets inside one another

    static constexpr int kMaxTries = 4096;  // brackets read, some of them more than once

    struct Opened {
        Lexer& lexer;
        // Only the end is looked for here. What is inside is judged when it is read as text of its own.
        const bool uncertain, codePoints;
        explicit Opened(Lexer& l) : lexer(l), uncertain(l.uncertain), codePoints(l.codePoints) { ++lexer.open_, ++lexer.tries_; }
        ~Opened() { --lexer.open_, lexer.uncertain = uncertain, lexer.codePoints = codePoints; }
        bool tooMany() const { return lexer.open_ > kMaxOpen || lexer.tries_ > kMaxTries; }
    };

    char peek(size_t i) const { return i < s_.size() ? s_[i] : '\0'; }

    // Tokens from `i` to the end or, when `nested`, to the ) that closes a substitution.
    bool read(size_t& i, std::vector<Token>& out, bool nested) {
        struct Pending {
            size_t token;
            std::string delimiter;
            bool stripTabs, expands;
        };
        std::vector<Pending> pending;
        const size_t n = s_.size();
        int groups = 0;
        while (i < n) {
            const char c = s_[i];
            if (c == ' ' || c == '\t') {
                ++i;
            } else if (c == '\\' && peek(i + 1) == '\n') {
                // The shell joins the two lines first, so operators either side become one.
                static const std::string joins = "<>&|;(-\\";
                if (i > 0 && i + 2 < n && joins.find(s_[i - 1]) != npos && joins.find(s_[i + 2]) != npos) uncertain = true;
                i += 2;
            } else if (c == '\n') {
                out.push_back({Token::Op, {}, "\n", "", false});
                ++i;
                for (const auto& p : pending) {
                    const size_t from = i;
                    size_t bodyEnd = i;
                    while (i < n) {
                        // Where the body expands, a \ that ends a line joins it to the next one.
                        std::string line;
                        for (bool more = true; more && i < n;) {
                            const size_t eol = (std::min)(s_.find('\n', i), n);
                            line.append(s_, i, eol - i);
                            i = eol < n ? eol + 1 : n;
                            size_t slashes = 0;
                            while (slashes < line.size() && line[line.size() - 1 - slashes] == '\\') ++slashes;
                            more = p.expands && slashes % 2 == 1 && eol < n;
                            if (more) line.pop_back();
                        }
                        if (p.stripTabs) line.erase(0, line.find_first_not_of('\t'));
                        if (line == p.delimiter) break;
                        bodyEnd = i;
                    }
                    if (p.expands && s_.substr(from, i - from).find("\\\n") != npos) uncertain = true;
                    out[p.token].heredocAt = from;
                    out[p.token].heredoc = s_.substr(from, bodyEnd - from);
                    if (bodyEnd == n && n > from && s_[n - 1] != '\n') out[p.token].heredoc += '\n';
                    out[p.token].hasBody = true;
                }
                pending.clear();
            } else if (c == '#') {
                const size_t from = i + 1;
                i = (std::min)(s_.find('\n', i), n);
                comments.emplace_back(from, i);
            } else if (c == '&' && peek(i + 1) == '>') {
                const bool append = peek(i + 2) == '>';
                out.push_back({Token::Redir, {}, append ? "&>>" : "&>", "", false});
                i += append ? 3 : 2;
            } else if (c == ';' || c == '|' || c == '&' || c == '(' || c == ')') {
                if (nested && c == ')' && groups == 0) return pending.empty();
                groups += c == '(' ? 1 : c == ')' ? -1 : 0;
                std::string op(1, c);
                const char next = peek(i + 1);
                if ((c == '&' && next == '&') || (c == '|' && next == '|') || (c == ';' && next == ';') || (c == '|' && next == '&')) {
                    op += next;
                }
                // `((` opens arithmetic or a subshell, which only the shell can settle.
                if (c == '(' && next == '(') uncertain = true;
                i += op.size();
                out.push_back({Token::Op, {}, op, "", false});
            } else if ((c == '<' || c == '>') && peek(i + 1) != '(') {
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
                    while (peek(i) == ' ' || peek(i) == '\t') ++i;
                    Word delimiter;
                    const size_t from = i;
                    if (!word(i, delimiter)) return false;
                    if (!plainMarker(s_.substr(from, i - from))) uncertain = true;
                    std::string text;
                    out.back().bodyExpands = true;
                    for (const auto& part : delimiter.parts) {
                        // <<$X ends at a line that says $X, and no command line needs that.
                        if (part.kind != Part::Lit) return false;
                        text += part.text;
                        if (part.quoted) out.back().bodyExpands = false;
                    }
                    pending.push_back({out.size() - 1, text, op == "<<-", out.back().bodyExpands});
                    out.back().delimiter = std::move(delimiter);
                }
            } else {
                // A file descriptor before a redirection: 2>file, 3<&0.
                size_t digits = i;
                while (std::isdigit(static_cast<unsigned char>(peek(digits)))) ++digits;
                if (digits > i && (peek(digits) == '<' || peek(digits) == '>')) {
                    i = digits;
                    continue;
                }
                Token t;
                const size_t from = i;
                if (!word(i, t.word)) return false;
                // Where a here-doc's body starts is unclear when its line ends inside a word.
                if (!pending.empty() && s_.substr(from, i - from).find('\n') != npos) uncertain = true;
                // The ) after a `case` pattern closes nothing, so where the substitution ends is a guess.
                if (nested && t.word.bare() == "case" && startsCommand(out)) return false;
                out.push_back(std::move(t));
            }
        }
        return !nested;
    }

    // A here-doc marker with one reading: a plain word, or one quoted whole.
    static bool plainMarker(std::string marker) {
        const bool quoted = marker.size() > 2 && (marker[0] == '\'' || marker[0] == '"') && marker.back() == marker[0];
        if (quoted) marker = marker.substr(1, marker.size() - 2);
        return !marker.empty() && std::all_of(marker.begin(), marker.end(), [&](char c) {
            return isNameChar(c) || c == '-' || c == '.' || (quoted && c == ' ');
        });
    }

    static bool startsCommand(const std::vector<Token>& before) {
        if (before.empty() || before.back().kind == Token::Op) return true;
        static const std::set<std::string> kLeads = {"then", "do", "else", "elif", "if", "while", "until", "{", "!", "time"};
        return kLeads.count(before.back().word.bare()) > 0;
    }

    // Index of the ) that closes the $( or <( whose text starts at `from`, as bash finds it; npos when unsure.
    size_t commandEnd(size_t from) {
        const Opened level(*this);
        if (level.tooMany()) return npos;
        const size_t seen = comments.size();
        std::vector<Token> inside;
        size_t i = from;
        const bool closed = read(i, inside, true);
        comments.resize(seen);
        return closed ? i : npos;
    }

    // Index of the `close` that ends the arithmetic starting at `from`; npos when it is none or can't be read.
    size_t arithmeticEnd(size_t from, char open, char close) {
        const Opened level(*this);
        if (level.tooMany()) return npos;
        Word ignored;
        int depth = 0;
        for (size_t i = from; i < s_.size();) {
            const char c = s_[i];
            if (c == '\'') return npos;
            if (c == close && depth-- == 0) return i;
            if (c == open) ++depth;
            if (c == '"') {
                if (!doubleQuoted(++i, ignored)) return npos;
            } else if (!quotedPiece(i, ignored, false)) {
                return npos;
            }
        }
        return npos;
    }

    // Index of the } that ends the ${ whose text starts at `from`; npos when it can't be read.
    size_t braceEnd(size_t from, bool quoted) {
        const Opened level(*this);
        if (level.tooMany()) return npos;
        Word ignored;
        for (size_t i = from; i < s_.size();) {
            const char c = s_[i];
            if (c == '}') return i;
            if (c == '\\') {
                i += 2;
            } else if (c == '"') {
                if (!doubleQuoted(++i, ignored)) return npos;
            } else if (c == '\'') {
                // Inside double quotes it depends on the operator whether ' is a quote.
                if (quoted) return npos;
                i = s_.find('\'', i + 1);
                if (i == npos) return npos;
                ++i;
            } else if (c == '$') {
                if (!dollar(i, ignored, quoted)) return npos;
            } else if (c == '`') {
                if (!backtick(i, ignored, quoted)) return npos;
            } else {
                ++i;
            }
        }
        return npos;
    }

    bool backtick(size_t& i, Word& w, bool quoted) {
        Part part{Part::Sub, "", quoted, i};
        for (++i; i < s_.size() && s_[i] != '`'; ++i) {
            // Only these lose their \ here; every other one is still there when the text is read as a command.
            const char next = peek(i + 1);
            if (s_[i] == '\\' && i + 1 < s_.size()) {
                if (next == '$' || next == '`' || next == '\\' || (quoted && next == '"')) {
                    ++i;
                } else {
                    part.text += s_[i];
                    part.at.push_back(i++);
                }
            }
            part.text += s_[i];
            part.at.push_back(i);
        }
        if (i >= s_.size()) return false;
        ++i;
        w.parts.push_back(std::move(part));
        return true;
    }

    // $'...': ANSI-C quoting is decoded before the path is judged. `i` is past its opening quote.
    bool ansiString(size_t& i, Word& w) {
        w.open(i);
        const auto unsure = [&w](size_t at) { w.parts.push_back({Part::Unknown, "", true, at}); };
        while (i < s_.size() && s_[i] != '\'') {
            const size_t from = i;
            if (s_[i] != '\\' || i + 1 >= s_.size()) {
                w.lit(s_[i++], true, from);
                continue;
            }
            const char e = s_[i + 1];
            i += 2;
            static const std::string kNamed = "ntrabfveE\\'\"?", kMeans = "\n\t\r\a\b\f\v\x1B\x1B\\'\"?";
            const size_t named = kNamed.find(e);
            const bool octal = e >= '0' && e <= '7';
            if (named != npos) {
                w.lit(kMeans[named], true, from);
            } else if (octal || e == 'x' || e == 'u' || e == 'U') {
                if (octal) --i;
                const size_t digits = i;
                const size_t most = octal ? 3 : e == 'x' ? 2 : e == 'u' ? 4 : 8;
                unsigned long value = 0;
                while (i < s_.size() && i - digits < most && std::isxdigit(static_cast<unsigned char>(s_[i])) && (!octal || (s_[i] >= '0' && s_[i] <= '7'))) {
                    const char d = s_[i++];
                    value = value * (octal ? 8 : 16) + static_cast<unsigned long>(std::isdigit(static_cast<unsigned char>(d)) ? d - '0' : std::tolower(d) - 'a' + 10);
                }
                const bool wide = e == 'u' || e == 'U';
                if (!wide) value &= 0xFF;
                if (wide) codePoints = true;
                else if (value == 0) uncertain = true;  // the shell ends the text at a NUL, or drops it
                if (i == digits && !(e == 'x' && peek(i) == '{')) {
                    w.lit('\\', true, from);
                    w.lit(e, true, from + 1);
                } else if (value == 0 || value > 0x7F) {
                    unsure(from);  // \0 ends the text, \x{ is read by some versions, the rest follows the locale
                } else {
                    w.lit(static_cast<char>(value), true, from);
                }
            } else if (e == 'c') {
                unsure(from);
            } else {
                w.lit('\\', true, from);
                w.lit(e, true, from + 1);
            }
        }
        if (i >= s_.size()) return false;
        ++i;
        return true;
    }

    // The $ at `i` and what it expands.
    bool dollar(size_t& i, Word& w, bool quoted) {
        const size_t from = i, n = s_.size();
        const char next = peek(i + 1);
        // $[...] is old arithmetic in bash and plain text in other shells.
        if (next == '[' || (next == '\\' && peek(i + 2) == '\n')) uncertain = true;
        const auto part = [&](Part::Kind kind, size_t start, size_t end, size_t after) {
            w.parts.push_back({kind, s_.substr(start, end - start), quoted, from, span(start, end)});
            i = after;
            return true;
        };
        // Arithmetic is a number, which can't climb a folder, but evaluating it can run a
        // substitution: one written in it, or one held in a variable it names.
        const bool brackets = next == '[';
        if (brackets || (next == '(' && peek(i + 2) == '(')) {
            const size_t start = i + (brackets ? 2 : 3);
            const size_t end = brackets ? arithmeticEnd(start, '[', ']') : arithmeticEnd(start, '(', ')');
            if (end != npos && (brackets || peek(end + 1) == ')')) {
                part(Part::Unknown, start, end, end + (brackets ? 1 : 2));
                w.parts.back().text.insert(0, "arith:");
                return true;
            }
            if (brackets) return false;
            // $((a) | b) is a command in ( ), not arithmetic.
        }
        if (next == '(') {
            const size_t end = commandEnd(i + 2);
            return end != npos && part(Part::Sub, i + 2, end, end + 1);
        }
        if (next == '{') {
            const size_t end = braceEnd(i + 2, quoted);
            if (end == npos) return false;
            const char first = peek(i + 2);
            // ${ cmd; } and ${| cmd; } run a command in newer versions.
            const bool runs = first == ' ' || first == '\t' || first == '\n' || first == '|';
            const bool name = isName(s_.substr(i + 2, end - i - 2));
            return part(runs ? Part::Sub : name ? Part::Var : Part::Unknown, i + 2, end, end + 1);
        }
        if (next == '\'' && !quoted) {
            i += 2;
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
            return part(Part::Var, i + 1, end, end);
        }
        if (next != '\0' && (std::isdigit(static_cast<unsigned char>(next)) || std::string("@*#?$!-").find(next) != npos)) {
            return part(Part::Unknown, i + 1, i + 2, i + 2);
        }
        w.lit('$', quoted, i++);
        return true;
    }

    // One character or expansion inside double quotes; in a heredoc body (`strings` false) \" keeps its \.
    bool quotedPiece(size_t& i, Word& w, bool strings) {
        const char c = s_[i], next = peek(i + 1);
        if (c == '\\' && i + 1 < s_.size() && (next == '$' || next == '`' || next == '\\' || next == '\n' || (strings && next == '"'))) {
            if (next != '\n') w.lit(next, true, i + 1);
            i += 2;
            return true;
        }
        if (c == '$') return dollar(i, w, true);
        if (c == '`') return backtick(i, w, true);
        w.lit(c, true, i++);
        return true;
    }

    // The rest of a "string" whose opening quote is behind `i`.
    bool doubleQuoted(size_t& i, Word& w) {
        w.open(i);
        while (i < s_.size() && s_[i] != '"') {
            if (!quotedPiece(i, w, true)) return false;
        }
        return i++ < s_.size();
    }

    bool word(size_t& i, Word& w) {
        const size_t n = s_.size();
        while (i < n) {
            const char c = s_[i];
            if (c == ' ' || c == '\t' || c == '\n' || c == ';' || c == '|' || c == '&' || c == ')') break;
            if ((c == '<' || c == '>') && peek(i + 1) == '(') {
                // Process substitution: the command runs, and the word is a pipe's name.
                const size_t end = commandEnd(i + 2);
                if (end == npos) return false;
                w.parts.push_back({Part::Sub, s_.substr(i + 2, end - i - 2), true, i, span(i + 2, end)});
                w.parts.push_back({Part::Lit, "/dev/fd/63", true, i});
                processSubstitution = true;
                i = end + 1;
                continue;
            }
            if (c == '<' || c == '>' || c == '(') break;
            if (c == '\\') {
                if (i + 1 >= n) {
                    w.lit('\\', true, i++);  // the last character: nothing for it to quote
                    break;
                }
                if (s_[i + 1] != '\n') w.lit(s_[i + 1], true, i + 1, true);
                i += 2;
            } else if (c == '\'') {
                const size_t end = s_.find('\'', i + 1);
                if (end == npos) return false;
                w.open(i);
                for (++i; i < end; ++i) w.lit(s_[i], true, i);
                ++i;
            } else if (c == '"') {
                if (!doubleQuoted(++i, w)) return false;
            } else if (c == '$') {
                if (!dollar(i, w, false)) return false;
            } else if (c == '`') {
                if (!backtick(i, w, false)) return false;
            } else {
                w.lit(c, false, i++);
            }
        }
        return true;
    }

    const std::string& s_;
    int open_ = 0, tries_ = 0;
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
    bool also = false;  // the first word of a path already named at `at`
    bool unread = false;  // cut at the longest length read, and its text climbs (..) somewhere
};

// The absolute and ~/ paths written in `line`, whose words are `words`, each to its end. In `code` also those
// that climb (../x), and those joined to a value: f"{folder}/x", str(p)/x.
std::vector<NamedPath> pathsNamed(const std::string& line, const std::vector<CmdWord>& words, bool code = false);

}  // namespace gaia::detail::shell
