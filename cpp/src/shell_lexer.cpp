// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "shell_lexer.h"

#include <filesystem>
#include <set>
#include <string_view>

#include "text_util.h"

namespace gaia::detail::shell {

namespace {

const char* const kEnds = " \t\n\v\f\r'\"`;|&()<>,";
// Whether `text` ends in a drive's letter and colon.
bool endsInDrive(const std::string& text) {
    const size_t n = text.size();
    return n > 1 && text[n - 1] == ':' && std::isalpha(static_cast<unsigned char>(text[n - 2])) && (n == 2 || !isNameChar(text[n - 3]));
}

const char* const kHandedOn = " \t\n'\"`;|&()<>";  // quoted, these make a word text for something else to read

// The words of `text` as bash splits them, then those of the text it hands on: a quoted argument (sh -c, python -c),
// a substitution, a here-document, a comment. `at` places each character in the line. A line whose quotes
// can't be read is one word with nothing quoted.
void readWords(const std::string& text, const std::vector<size_t>& at, int depth, bool runs, std::vector<CmdWord>& words) {
    if (kDropsReturns && text.find('\r') != std::string::npos) {
        std::string read;
        std::vector<size_t> places;
        for (size_t k = 0; k < text.size(); ++k) {
            if (text[k] == '\r') continue;
            read += text[k];
            places.push_back(at[k]);
        }
        readWords(read, places, depth, runs, words);
        return;
    }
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
        if (text.empty()) return;
        words.push_back({text, at, std::vector<bool>(text.size(), false), "", 0, false, true});
        // Its plain words too: a cd here names a folder as well.
        std::string program;
        size_t index = 0;
        for (size_t from = 0; from < text.size();) {
            const size_t end = (std::min)(text.find_first_of(" \t\r;|&()", from), text.size());
            if (end > from) {
                CmdWord w{text.substr(from, end - from), {at.begin() + static_cast<std::ptrdiff_t>(from), at.begin() + static_cast<std::ptrdiff_t>(end)},
                          std::vector<bool>(end - from, false), "", index, false, true};
                if (index++ == 0) program = lowerAscii(w.text);
                w.program = program;
                words.push_back(std::move(w));
            }
            if (end < text.size() && std::string_view(";|&()").find(text[end]) != std::string_view::npos) index = 0;
            from = end + 1;
        }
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
        if (t.kind != Token::WordT && t.delimiter.parts.empty()) continue;
        CmdWord w;
        w.nested = depth > 0;
        const auto add = [&w, &at](char c, size_t place, bool quoted) {
            w.text += c;
            w.at.push_back(at[place]);
            w.quoted.push_back(quoted);
        };
        for (const Part& part : t.kind == Token::WordT ? t.word.parts : t.delimiter.parts) {
            if (part.kind == Part::Lit) {
                for (size_t k = 0; k < part.at.size(); ++k) {
                    const char c = part.text[k];
                    // C:\Users unquoted: bash drops the backslash, and the path meant is the one written.
                    if (part.slash[k] && (isNameChar(c) || std::string(".*?[-+@%=:^").find(c) != std::string::npos || endsInDrive(w.text))) {
                        add('\\', part.at[k] - 1, true);
                    }
                    add(c, part.at[k], part.quoted);
                }
                continue;
            }
            add('$', part.from, false);
            if (part.kind != Part::Sub) {
                for (const size_t place : part.at) add(text[place], place, false);
                // ${X:-/a/b}: what follows the operator is read as a word of its own.
                const std::string body = text.substr(part.at.empty() ? 0 : part.at[0], part.at.size());
                const size_t op = body.find_first_of("-=+?");
                if (op != std::string::npos && op > 0) slice(part.at[0] + op + 1, part.at[0] + body.size(), false);
                continue;
            }
            inner(part.text, part.at, true);
            // In a program's text `...` may be a string of that language, spaces and all.
            if (depth > 0 && text[part.from] == '`') {
                CmdWord literal{part.text, part.at, std::vector<bool>(part.text.size(), true), "", 1, false, true};
                for (size_t& place : literal.at) place = at[place];
                if (!literal.text.empty()) words.push_back(std::move(literal));
            }
        }
        if (t.kind == Token::WordT) {
            if (index == 0) program = runs ? lowerAscii(w.text) : "";
            w.program = program;
            w.index = index++;
        } else {
            w.index = 2;  // neither a program nor what it starts with
        }
        if (w.text.empty()) continue;
        words.push_back(w);
        if (w.text.find_first_of(kHandedOn) != std::string::npos) readWords(w.text, w.at, depth + 1, false, words);
    }
    for (const auto& [from, to] : lexer.comments) slice(from, to, false);
}

// Whether t[k] is inside a web address: https://host/a?b=/c. One that opens a quote of its own may be a place.
bool inAddress(const std::string& line, const CmdWord& w, size_t k) {
    const std::string& t = w.text;
    size_t from = k;
    while (from > 0 && std::string_view(kEnds).find(t[from - 1]) == std::string_view::npos) --from;
    const size_t at = t.find("://", from);
    if (at == std::string::npos || at >= k) return false;
    if (k >= at + 3 && w.at[k] != w.at[k - 1] + 1 && std::string_view("'\"").find(line[w.at[k] - 1]) != std::string_view::npos) return false;
    size_t scheme = at;
    while (scheme > from && std::isalpha(static_cast<unsigned char>(t[scheme - 1]))) --scheme;
    static const std::set<std::string> kSchemes = {"http", "https", "ws", "wss", "ftp", "ftps", "sftp", "git", "ssh"};
    return kSchemes.count(lowerAscii(t.substr(scheme, at - scheme))) > 0;
}

// The longest path judged as one; a longer text is judged by its first word too.
constexpr size_t kLongestPath = 4096;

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

// Every place a path may start is reported: what the quotes say can make a path longer, never drop it.
std::vector<NamedPath> pathsNamed(const std::string& line, const std::vector<CmdWord>& words, bool code) {
    const std::string kBefore = std::string(" \t\n\v\f\r'\"=(:,`") + (code ? ";|&)<>[]{}+" : "");
    std::vector<NamedPath> paths, cuts;
    std::set<size_t> taken;
#ifdef _WIN32
    std::error_code ec;
    const std::string cwd = std::filesystem::current_path(ec).u8string();
    const int here = cwd.empty() ? 0 : std::tolower(static_cast<unsigned char>(cwd[0]));
#endif
    for (const CmdWord& w : words) {
        const std::string& t = w.text;
        const bool climbs = code && t.find("..") != std::string::npos;
        const size_t handedOn = t.find_first_of(kHandedOn);
        const size_t lastClimb = t.rfind("..");
        std::vector<size_t> wordEnds(t.size() + 1, t.size());
        for (size_t k = t.size(); k-- > 0;) wordEnds[k] = std::string_view(kEnds).find(t[k]) != std::string_view::npos ? k : wordEnds[k + 1];
        [[maybe_unused]] size_t drive = std::string::npos;  // where the last C:/ started, its letters written side by side
        for (size_t k = 0; k < t.size(); ++k) {
            const char before = w.at[k] > 0 ? line[w.at[k] - 1] : ' ';
            const bool opened = before == '\'' || before == '"' || before == '`';
            if (k > 0 && !opened && kBefore.find(t[k - 1]) == std::string::npos &&
                !(code && kBefore.find(before) != std::string::npos)) {
                continue;
            }
#ifdef _WIN32
            // The slash of that C:/ is the same place on this drive; on another, code can take it by itself.
            if (drive != std::string::npos && k == drive + 2 && (!code || std::tolower(static_cast<unsigned char>(t[drive])) == here)) continue;
#endif
            const std::string head = t.substr(k, 3);
#ifdef _WIN32
            const bool onDrive = std::isalpha(static_cast<unsigned char>(head[0])) && (head.find(":/") == 1 || head.find(":\\") == 1);
#else
            const bool onDrive = std::isalpha(static_cast<unsigned char>(head[0])) && head.find(":\\") == 1;  // in a:/x the / starts the path
#endif
            const bool absolute = head[0] == '/' || head.rfind("~/", 0) == 0 || onDrive;
            if (!absolute && !climbs) continue;
            // a:"/x" is a key and a path as much as it is a drive.
            if (onDrive && w.at[k + 2] == w.at[k] + 2) drive = k;
            size_t cutAt = wordEnds[k];
            // {"k": "/x"}: a string of code ends at its quote, unless a name goes on after it ("/x"/y).
            size_t close = k;
            while (w.nested && opened && close < t.size() && close - k <= kLongestPath && w.quoted[close]) ++close;
            const bool closed = close > k && close < t.size() && std::string("}]+:=").find(t[close]) != std::string::npos;
            if (closed) cutAt = (std::min)(cutAt, close);
            const std::string cut = t.substr(k, (std::min)(cutAt - k, kLongestPath));
            const std::string whole = "/" + cut + "/";
            const size_t up = whole.find("/../");
            if (!absolute && (cut == ".." || up == std::string::npos)) continue;
            if (isRegexText(cut) || (!code && before == ':' && cut.rfind("//", 0) == 0) || inAddress(line, w, k)) continue;
            size_t end = k;
            const size_t stop = (std::min)(closed ? close : t.size(), k + kLongestPath);
            while (end < stop && (w.quoted[end] || std::string_view(kEnds).find(t[end]) == std::string_view::npos)) ++end;
            std::string path = t.substr(k, end - k);
            const size_t from = w.at[k];
            if (cut.find_first_not_of("/\\") == std::string::npos) {
                if (code && !opened) continue;  // x // 2
                path = cut;  // "// a note": no name follows
            } else if (w.nested && opened && !w.quoted[k]) {
                // Another language's quote, not bash's: the text runs to its closing one.
                const size_t quote = line.find_first_of(std::string("\n") + before, from);
                path = line.substr(from, (std::min)(quote == std::string::npos ? line.size() : quote, from + kLongestPath) - from);
            } else if (path != cut && (handedOn < k || path.find("\\ ") != std::string::npos)) {
                cuts.push_back({from, cut, cut});  // inside text handed on: its own words say where it ends
                continue;
            }
            if (!taken.insert(from).second) continue;
            const bool unread = path.size() >= kLongestPath && lastClimb != std::string::npos && lastClimb > k;
            paths.push_back({from, path, cut, false, unread});
            // Code may use only the first word of the text, and a text that is no one path is judged by it too.
            const bool leaves = cut.size() > 2 && cut.compare(cut.size() - 3, 3, "/..") == 0;
            if (path != cut && (leaves || path.size() > 1024 || path.find("://") != std::string::npos)) cuts.push_back({from, cut, cut, true});
        }
    }
    for (NamedPath& c : cuts) {
        if (c.also || taken.insert(c.at).second) paths.push_back(std::move(c));
    }
    std::stable_sort(paths.begin(), paths.end(), [](const NamedPath& a, const NamedPath& b) { return a.at < b.at; });
    return paths;
}

}  // namespace gaia::detail::shell
