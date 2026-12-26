// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "shell_lexer.h"

#include <set>
#include <utility>

#include "text_util.h"

namespace gaia::detail::shell {

namespace {

const char* const kEnds = " \t\n\v\f\r'\"`;|&()<>,";
const char* const kHandedOn = " \t\n'\"`;|&()<>";  // quoted, these make a word text for something else to read
constexpr size_t kLongPath = 1024;  // of paths longer than this, only a word's first is read whole

// The words of `text` as bash splits them, then those of the text it hands on: a quoted argument (sh -c, python -c),
// a substitution, a here-document, a comment. `at` places each character in the line. A line whose quotes
// can't be read is one word with nothing quoted.
void readWords(const std::string& text, const std::vector<size_t>& at, int depth, bool runs, std::vector<CmdWord>& words) {
    std::vector<Token> tokens;
    Lexer lexer(text);
    if (depth > 6 || !lexer.run(tokens)) {
        for (size_t from = 0; depth <= 6 && text.find('\n') != std::string::npos; runs = true) {
            const size_t eol = (std::min)(text.find('\n', from), text.size());
            const auto start = at.begin();
            readWords(text.substr(from, eol - from), {start + static_cast<std::ptrdiff_t>(from), start + static_cast<std::ptrdiff_t>(eol)},
                      depth, runs, words);
            if (eol == text.size()) return;
            from = eol + 1;
        }
        if (!text.empty()) words.push_back({text, at, std::vector<bool>(text.size(), false), "", 0, false, true});
        return;
    }
    const auto inner = [&](const std::string& body, std::vector<size_t> places, bool command) {
        for (size_t& place : places) place = at[place];
        readWords(body, places, depth + 1, command, words);
    };
    const auto slice = [&](size_t from, size_t to, bool command) {
        inner(text.substr(from, to - from), Lexer::span(from, to), command);
    };
    std::string program;
    size_t index = 0;
    for (const Token& t : tokens) {
        if (t.hasBody) slice(t.heredocAt, (std::min)(t.heredocAt + t.heredoc.size(), text.size()), true);
        if (t.kind == Token::Op) index = 0, runs = true;
        // In code << may be an operator, and what follows it a string.
        if (t.kind != Token::WordT && (depth == 0 || t.delimiter.parts.empty())) continue;
        CmdWord w;
        w.nested = depth > 0;
        const auto add = [&w, &at](char c, size_t place, bool quoted) {
            w.text += c;
            w.at.push_back(at[place]);
            w.quoted.push_back(quoted);
        };
        size_t last = 0;
        for (const Part& part : t.kind == Token::WordT ? t.word.parts : t.delimiter.parts) {
            if (!part.at.empty()) last = part.at[0];
            if (part.kind != Part::Lit) {
                for (const char c : part.kind == Part::Sub ? "$" : "$" + part.text) add(c, last, false);
                if (part.kind == Part::Sub) inner(part.text, part.at, true);
                continue;
            }
            for (size_t k = 0; k < part.text.size(); ++k) {
                const char c = part.text[k];
                const size_t place = part.at[k];
                // C:\Users unquoted: bash drops the backslash, and the path meant is the one written.
                if (place > 0 && text[place - 1] == '\\' && (w.at.empty() || w.at.back() != at[place - 1]) &&
                    (isNameChar(c) || std::string(".*?[").find(c) != std::string::npos)) {
                    add('\\', place - 1, true);
                }
                add(c, place, part.quoted);
                last = place;
            }
        }
        if (index == 0) program = runs ? lowerAscii(w.text) : "";
        w.program = program;
        w.index = index++;
        if (w.text.empty()) continue;
        words.push_back(w);
        if (w.text.find_first_of(kHandedOn) != std::string::npos) readWords(w.text, w.at, depth + 1, false, words);
    }
    for (const auto& [from, to] : lexer.comments) slice(from, to, false);
}

}  // namespace

std::vector<CmdWord> bashWords(const std::string& line, bool code) {
    std::vector<CmdWord> words;
    readWords(line, Lexer::span(0, line.size()), code ? 1 : 0, !code, words);
    return words;
}

bool isRegexText(const std::string& path) {
    if (path.size() < 3 || path[0] != '/' || path[1] != '\\') return false;
    const size_t from = path.find_first_not_of("\\/");
    if (from == std::string::npos) return false;
    const std::string host = path.substr(from, path.find_first_of("\\/", from) - from);
    // sed's s/x/\n/ or s/x/\1/: a one-letter name with nothing after it is an escape.
    return host.find_first_of(kRegexSyntax) != std::string::npos || (host.size() == 1 && from + 1 == path.size());
}

std::vector<NamedPath> pathsNamed(const std::string& line, const std::vector<CmdWord>& words, bool code) {
    const std::string kBefore = std::string(" \t\n\v\f\r'\"=(:,`") + (code ? ";|&)<>[]{}+" : "");
    std::vector<NamedPath> paths;
    std::set<std::pair<size_t, std::string>> taken;
    for (const CmdWord& w : words) {
        const std::string& t = w.text;
        const bool climbs = code && t.find("..") != std::string::npos;
        const size_t handedOn = t.find_first_of(kHandedOn);
        // Where the quoting around each character ends, and where a path starting there does.
        std::vector<size_t> quoteEnd(t.size() + 1, t.size()), pathEnd(t.size() + 1, t.size());
        for (size_t k = t.size(); k-- > 0;) {
            quoteEnd[k] = w.quoted[k] ? quoteEnd[k + 1] : k;
            pathEnd[k] = w.quoted[k] || std::string(kEnds).find(t[k]) == std::string::npos ? pathEnd[k + 1] : k;
        }
        size_t longEnd = std::string::npos;  // where the last long path read whole ends
        for (size_t k = 0; k < t.size(); ++k) {
            const char before = w.at[k] > 0 ? line[w.at[k] - 1] : ' ';
            const bool opened = before == '\'' || before == '"' || before == '`';
            if (k > 0 && !opened && kBefore.find(t[k - 1]) == std::string::npos &&
                !(code && kBefore.find(before) != std::string::npos)) {
                continue;
            }
            const std::string head = t.substr(k, 3);
            const bool absolute = head[0] == '/' || head.rfind("~/", 0) == 0 ||
                                  (std::isalpha(static_cast<unsigned char>(head[0])) && (head.find(":/") == 1 || head.find(":\\") == 1));
            if (!absolute && !climbs) continue;
            size_t cutAt = (std::min)(t.find_first_of(kEnds, k), t.size());
            // {"k": "/x"}: a string of code ends at its quote, unless a name goes on after it ("/x"/y).
            const size_t close = w.nested && opened ? quoteEnd[k] : k;
            const bool closed = close > k && close < t.size() && std::string("}]+:=").find(t[close]) != std::string::npos;
            if (closed) cutAt = (std::min)(cutAt, close);
            const std::string cut = t.substr(k, cutAt - k);
            if (!absolute && (cut == ".." || ("/" + cut + "/").find("/../") == std::string::npos)) continue;
            const size_t end = closed ? (std::min)(pathEnd[k], close) : pathEnd[k];
            std::string path = cut;
            const size_t start = k;
            k = cutAt;  // the character that ended this word may open the next
            if (cut.find_first_not_of("/\\") == std::string::npos) {
                if (code && !opened) continue;  // x // 2
                // "// a note": no name follows, so the path is the cut
            } else if (w.nested && opened && !w.quoted[start]) {
                // Another language's quote, not bash's: the text runs to its closing one.
                const size_t from = w.at[start];
                const size_t stop = line.find_first_of(std::string("\n") + before, from);
                path = line.substr(from, stop == std::string::npos ? stop : stop - from);
            } else if (end != cutAt) {
                if (handedOn < start) continue;  // inside text handed on, which is read as its own words
                if (end - start > kLongPath && end == longEnd) {
                    // Later in one very long word: whole again for each comma would be quadratic.
                    if (handedOn != std::string::npos) continue;
                } else {
                    if (end - start > kLongPath) longEnd = end;
                    path = t.substr(start, end - start);
                    if (path.find("\\ ") != std::string::npos) continue;  // handed on too
                }
            }
            if (isRegexText(cut) || (before == ':' && cut.rfind("//", 0) == 0)) continue;  // https://...
            // All of ${...} is placed at one character of the line, so there the text tells its paths apart.
            const bool shared = (start > 0 && w.at[start - 1] == w.at[start]) ||
                                (start + 1 < t.size() && w.at[start + 1] == w.at[start]);
            if (taken.emplace(w.at[start], shared ? path : "").second) paths.push_back({w.at[start], path, cut});
        }
    }
    std::stable_sort(paths.begin(), paths.end(), [](const NamedPath& a, const NamedPath& b) { return a.at < b.at; });
    return paths;
}

}  // namespace gaia::detail::shell
