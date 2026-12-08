// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Port of Python's gaia.audio.dictation. std::regex has no lookbehind, so each
// Python rule that uses one is a regex plus a check of the text before the match.
// libstdc++'s regex recurses once per repetition, so a PDF that extracts as one long
// run would overflow the stack: every repeat here is bounded (a run of more than 200
// spaces inside one rule is not text anyone reads), or the rule is written by hand.

#include "gaia/dictation.h"

#include <algorithm>
#include <cctype>
#include <cstdio>
#include <map>
#include <mutex>
#include <regex>
#include <set>
#include <sstream>

namespace gaia {
namespace dictation {

namespace {

// ---- text helpers ----------------------------------------------------------

bool isSpace(unsigned char c) { return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\f' || c == '\v'; }

std::string strip(const std::string& s) {
    size_t a = 0, b = s.size();
    while (a < b && isSpace(static_cast<unsigned char>(s[a]))) ++a;
    while (b > a && isSpace(static_cast<unsigned char>(s[b - 1]))) --b;
    return s.substr(a, b - a);
}

std::string lstrip(const std::string& s) {
    size_t a = 0;
    while (a < s.size() && isSpace(static_cast<unsigned char>(s[a]))) ++a;
    return s.substr(a);
}

bool endsWith(const std::string& s, const std::string& tail) {
    return s.size() >= tail.size() && s.compare(s.size() - tail.size(), tail.size(), tail) == 0;
}

bool startsWith(const std::string& s, const std::string& head) { return s.rfind(head, 0) == 0; }

std::vector<std::string> splitLines(const std::string& text) {
    std::vector<std::string> lines;
    std::string cur;
    for (size_t i = 0; i < text.size(); ++i) {
        const char c = text[i];
        if (c == '\n' || c == '\r') {
            lines.push_back(cur);
            cur.clear();
            if (c == '\r' && i + 1 < text.size() && text[i + 1] == '\n') ++i;
        } else {
            cur.push_back(c);
        }
    }
    if (!cur.empty()) lines.push_back(cur);
    return lines;
}

std::vector<std::string> words(const std::string& s) {
    std::vector<std::string> out;
    std::istringstream in(s);
    std::string w;
    while (in >> w) out.push_back(w);
    return out;
}

std::string join(const std::vector<std::string>& parts, const std::string& sep) {
    std::string out;
    for (size_t i = 0; i < parts.size(); ++i) {
        if (i) out += sep;
        out += parts[i];
    }
    return out;
}

// One UTF-8 code point at `i`: (code point, byte length). A bad byte reads as itself.
std::pair<char32_t, size_t> decode(const std::string& s, size_t i) {
    const unsigned char c = static_cast<unsigned char>(s[i]);
    auto cont = [&](size_t k) { return i + k < s.size() && (static_cast<unsigned char>(s[i + k]) & 0xC0) == 0x80; };
    if (c < 0x80) return {c, 1};
    if ((c & 0xE0) == 0xC0 && cont(1)) return {((c & 0x1Fu) << 6) | (s[i + 1] & 0x3F), 2};
    if ((c & 0xF0) == 0xE0 && cont(1) && cont(2)) {
        return {((c & 0x0Fu) << 12) | ((s[i + 1] & 0x3Fu) << 6) | (s[i + 2] & 0x3F), 3};
    }
    if ((c & 0xF8) == 0xF0 && cont(1) && cont(2) && cont(3)) {
        return {((c & 0x07u) << 18) | ((s[i + 1] & 0x3Fu) << 12) | ((s[i + 2] & 0x3Fu) << 6) | (s[i + 3] & 0x3F), 4};
    }
    return {c, 1};
}

size_t charCount(const std::string& s) {
    size_t n = 0;
    for (size_t i = 0; i < s.size(); i += decode(s, i).second) ++n;
    return n;
}

// Byte offset of code point `n` (s.size() past the end). Lengths here count code points, as Python's do.
size_t byteOffset(const std::string& s, size_t n) {
    size_t i = 0;
    for (size_t k = 0; k < n && i < s.size(); ++k) i += decode(s, i).second;
    return i;
}

// Python's s.rfind(c, start, end) in code points, returned as a byte offset; npos when absent.
size_t rfindChar(const std::string& s, char c, size_t startChars, size_t endChars) {
    const size_t from = byteOffset(s, startChars), to = byteOffset(s, endChars);
    if (to <= from) return std::string::npos;
    const size_t at = s.rfind(c, to - 1);
    return at == std::string::npos || at < from ? std::string::npos : at;
}

bool isWordByte(unsigned char c) { return std::isalnum(c) || c == '_'; }

bool firstIsUpperOrDigit(const std::string& s) {
    if (s.empty()) return false;
    const auto [cp, n] = decode(s, 0);
    (void)n;
    if (cp < 0x80) return std::isupper(static_cast<int>(cp)) || std::isdigit(static_cast<int>(cp));
    // Superscript digits count as digits, as Python's isdigit() says.
    if (cp == 0xB2 || cp == 0xB3 || cp == 0xB9 || (cp >= 0x2070 && cp <= 0x2079)) return true;
    // Latin-1 and Greek/Cyrillic capitals; other scripts have no case and read as not upper.
    return (cp >= 0xC0 && cp <= 0xDE && cp != 0xD7) || (cp >= 0x391 && cp <= 0x3A9) || (cp >= 0x410 && cp <= 0x42F);
}

bool firstIsLower(const std::string& s) {
    if (s.empty()) return false;
    const char32_t cp = decode(s, 0).first;
    if (cp < 0x80) return std::islower(static_cast<int>(cp));
    return (cp >= 0xDF && cp <= 0xFF && cp != 0xF7) || (cp >= 0x3B1 && cp <= 0x3C9) || (cp >= 0x430 && cp <= 0x44F);
}

// A regex replacement where a match is taken only when `guard(text, start)` holds:
// the lookbehind Python writes into the pattern.
using Guard = std::function<bool(const std::string&, size_t)>;
using Replacer = std::function<std::string(const std::smatch&)>;

std::string sub(const std::string& s, const std::regex& re, const Replacer& rep, const Guard& guard = {}) {
    std::string out;
    size_t pos = 0;
    std::smatch m;
    while (pos <= s.size()) {
        const auto flags = pos > 0 ? std::regex_constants::match_prev_avail : std::regex_constants::match_default;
        if (!std::regex_search(s.cbegin() + static_cast<std::ptrdiff_t>(pos), s.cend(), m, re, flags)) break;
        const size_t start = pos + static_cast<size_t>(m.position(0));
        const size_t len = static_cast<size_t>(m.length(0));
        if (guard && !guard(s, start)) {
            const size_t step = start < s.size() ? decode(s, start).second : 1;
            out.append(s, pos, start + step - pos);
            pos = start + step;
            continue;
        }
        out.append(s, pos, start - pos);
        out += rep(m);
        if (len == 0) {
            if (start >= s.size()) {
                pos = s.size() + 1;
                break;
            }
            const size_t step = decode(s, start).second;
            out.append(s, start, step);
            pos = start + step;
        } else {
            pos = start + len;
        }
    }
    if (pos < s.size()) out.append(s, pos, std::string::npos);
    return out;
}

std::string sub(const std::string& s, const std::regex& re, const std::string& literal, const Guard& guard = {}) {
    return sub(s, re, [&](const std::smatch&) { return literal; }, guard);
}

bool searchGuarded(const std::string& s, const std::regex& re, const Guard& guard) {
    bool found = false;
    sub(s, re, [&](const std::smatch& m) {
        found = true;
        return m.str(0);
    }, guard);
    return found;
}

const std::regex& re(const char* pattern, bool icase = false) {
    // Patterns are string literals, so their address is a stable key. Tools may run on
    // several threads; a compiled regex is only read once it is in the map.
    static std::mutex mu;
    static std::map<const char*, std::regex> plain, folded;
    std::lock_guard<std::mutex> lock(mu);
    auto& cache = icase ? folded : plain;
    auto it = cache.find(pattern);
    if (it == cache.end()) {
        auto flags = std::regex::ECMAScript | std::regex::optimize;
        if (icase) flags |= std::regex::icase;
        it = cache.emplace(pattern, std::regex(pattern, flags)).first;
    }
    return it->second;
}

bool search(const std::string& s, const char* pattern, bool icase = false) {
    return std::regex_search(s, re(pattern, icase));
}

// ---- shared patterns --------------------------------------------------------

constexpr const char* kPageNumberLine =
    R"(^\s{0,200}(?:page\s{1,200})?\d{1,4}(?:\s{0,200}(?:of|/)\s{0,200}\d{1,4})?\s{0,200}$)";

// Python's [.!?:;。！？]["'”’)\]]*$: a sentence mark, then only closing quotes and brackets.
bool sentenceEnds(const std::string& s) {
    size_t end = s.size();
    while (end > 0) {
        const size_t start = [&] {
            size_t j = end - 1;
            while (j > 0 && (static_cast<unsigned char>(s[j]) & 0xC0) == 0x80) --j;
            return j;
        }();
        const char32_t cp = decode(s, start).first;
        if (cp == '"' || cp == '\'' || cp == ')' || cp == ']' || cp == 0x201D || cp == 0x2019) {
            end = start;
            continue;
        }
        return cp == '.' || cp == '!' || cp == '?' || cp == ':' || cp == ';' || cp == 0x3002 || cp == 0xFF01 ||
               cp == 0xFF1F;
    }
    return false;
}

// Python's ^[($€£+\-−]*\d[\d,.]*[%)]*$.
bool isNumberToken(const std::string& s) {
    size_t i = 0;
    while (i < s.size()) {
        const auto [cp, n] = decode(s, i);
        if (!(cp == '(' || cp == '$' || cp == '+' || cp == '-' || cp == 0x20AC || cp == 0xA3 || cp == 0x2212)) break;
        i += n;
    }
    if (i >= s.size() || !std::isdigit(static_cast<unsigned char>(s[i]))) return false;
    ++i;
    while (i < s.size() && (std::isdigit(static_cast<unsigned char>(s[i])) || s[i] == ',' || s[i] == '.')) ++i;
    while (i < s.size() && (s[i] == '%' || s[i] == ')')) ++i;
    return i == s.size();
}

std::string withoutSpaces(std::string s) {
    s.erase(std::remove(s.begin(), s.end(), ' '), s.end());
    return s;
}

// The "[Page N]" line, alone on its line: N, else 0.
int pageMarker(const std::string& line) {
    static const std::regex marker(R"(^\[Page (\d{1,9})\]$)");
    std::smatch m;
    size_t end = line.size();
    while (end > 0 && isSpace(static_cast<unsigned char>(line[end - 1]))) --end;
    if (end < 8 || line.compare(0, 6, "[Page ") != 0) return 0;
    const std::string bare = line.substr(0, end);
    if (!std::regex_match(bare, m, marker)) return 0;
    return std::stoi(m.str(1));
}

// Python's footnote guards, shared by detection and speakable().
bool bracketNoteGuard(const std::string& s, size_t start) {
    if (start == 0) return false;
    const unsigned char c = static_cast<unsigned char>(s[start - 1]);
    if (isWordByte(c) || std::string(".,;:!?%)\"").find(static_cast<char>(c)) != std::string::npos) return true;
    return start >= 3 && s.compare(start - 3, 3, "\xE2\x80\x9D") == 0;  // ”
}

bool gluedNoteGuard(const std::string& s, size_t start) {
    if (start < 2) return false;
    const char punct = s[start - 1];
    const char before = s[start - 2];
    if (std::string(".,;").find(punct) == std::string::npos) return false;
    if (!(std::islower(static_cast<unsigned char>(before)) || before == ')' || before == '%')) return false;
    // Not a page, number or figure reference: "p.", "pp.", "No.", "Fig.".
    for (const char* abbr : {"p.", "pp.", "No.", "Fig."}) {
        const size_t n = std::char_traits<char>::length(abbr);
        if (start >= n && s.compare(start - n, n, abbr) == 0 &&
            (start == n || !isWordByte(static_cast<unsigned char>(s[start - n - 1])))) {
            return false;
        }
    }
    return true;
}

constexpr const char* kBracketNote = R"(\[\d{1,3}\])";
constexpr const char* kGluedNote = R"(\d{1,2}(?=\s{1,200}[A-Z]))";
// One at a time: removing each mark is the same as removing a run, without the recursion.
constexpr const char* kSuperscripts = "(?:\xC2\xB9|\xC2\xB2|\xC2\xB3|\xE2\x81\xB4|\xE2\x81\xB5|\xE2\x81\xB6|\xE2\x81\xB7|"
                                      "\xE2\x81\xB8|\xE2\x81\xB9|\xE2\x81\xB0)";
constexpr const char* kSuperscriptsNoZero =
    "(?:\xC2\xB9|\xC2\xB2|\xC2\xB3|\xE2\x81\xB4|\xE2\x81\xB5|\xE2\x81\xB6|\xE2\x81\xB7|\xE2\x81\xB8|\xE2\x81\xB9)";

// ---- tables ------------------------------------------------------------------

int tableRows(const std::vector<std::string>& lines) {
    int rows = 0;
    for (std::string line : lines) {
        std::replace(line.begin(), line.end(), '|', ' ');
        int numbers = 0;
        for (const auto& cell : words(line)) numbers += isNumberToken(cell) ? 1 : 0;
        if (numbers >= 3) ++rows;
    }
    return rows;
}

constexpr size_t kCellRun = 4;

bool isShort(const std::string& line) {
    return charCount(line) <= 80 && words(line).size() <= 10 && !sentenceEnds(line) && !endsWith(line, ",");
}

bool areCells(const std::vector<std::string>& lines, size_t from, size_t to) {
    size_t figuresCount = 0;
    bool allLabels = true;
    for (size_t i = from; i < to; ++i) {
        if (isNumberToken(withoutSpaces(lines[i]))) ++figuresCount;
        if (words(lines[i]).size() > 2) allLabels = false;
    }
    return figuresCount * 4 >= to - from || allLabels;
}

std::vector<bool> cellLines(const std::vector<std::string>& lines) {
    std::vector<bool> cells(lines.size(), false);
    std::optional<size_t> start;
    for (size_t i = 0; i <= lines.size(); ++i) {
        const bool shortLine = i < lines.size() && !lines[i].empty() && isShort(lines[i]);
        if (shortLine && !start) {
            start = i;
        } else if (!shortLine && start) {
            if (i - *start >= kCellRun && areCells(lines, *start, i)) {
                std::fill(cells.begin() + static_cast<std::ptrdiff_t>(*start), cells.begin() + static_cast<std::ptrdiff_t>(i),
                          true);
            }
            start.reset();
        }
    }
    return cells;
}

// ---- bullets -------------------------------------------------------------------

// A glyph a PDF's bullet extracts as, by Python's unicodedata categories So, Co and Cc: the
// symbol ranges of Latin-1 and U+2000-U+2BFF (bullets, shapes, dingbats; not arrows like ->,
// which are math symbols), private use (Wingdings), emoji and control characters.
bool bulletGlyph(char32_t cp) {
    static const std::pair<char32_t, char32_t> kSymbols[] = {
        {0xA6, 0xA6}, {0xA9, 0xA9}, {0xAE, 0xAE}, {0xB0, 0xB0}, {0x2100, 0x2101}, {0x2103, 0x2106},
        {0x2108, 0x2109}, {0x2114, 0x2114}, {0x2116, 0x2117}, {0x211E, 0x2123}, {0x2125, 0x2125}, {0x2127, 0x2127},
        {0x2129, 0x2129}, {0x212E, 0x212E}, {0x213A, 0x213B}, {0x214A, 0x214A}, {0x214C, 0x214D}, {0x214F, 0x214F},
        {0x218A, 0x218B}, {0x2195, 0x2199}, {0x219C, 0x219F}, {0x21A1, 0x21A2}, {0x21A4, 0x21A5}, {0x21A7, 0x21AD},
        {0x21AF, 0x21CD}, {0x21D0, 0x21D1}, {0x21D3, 0x21D3}, {0x21D5, 0x21F3}, {0x2300, 0x2307}, {0x230C, 0x231F},
        {0x2322, 0x2328}, {0x232B, 0x237B}, {0x237D, 0x239A}, {0x23B4, 0x23DB}, {0x23E2, 0x2426}, {0x2440, 0x244A},
        {0x249C, 0x24E9}, {0x2500, 0x25B6}, {0x25B8, 0x25C0}, {0x25C2, 0x25F7}, {0x2600, 0x266E}, {0x2670, 0x2767},
        {0x2794, 0x27BF}, {0x2800, 0x28FF}, {0x2B00, 0x2B2F}, {0x2B45, 0x2B46}, {0x2B4D, 0x2B73}, {0x2B76, 0x2B95},
        {0x2B97, 0x2BFF}};
    if (cp < 0x20 || (cp >= 0x7F && cp <= 0x9F) || (cp >= 0xE000 && cp <= 0xF8FF) || (cp >= 0x1F300 && cp <= 0x1FAFF)) {
        return true;
    }
    for (const auto& [lo, hi] : kSymbols) {
        if (cp >= lo && cp <= hi) return true;
    }
    return false;
}

std::string withoutBullet(const std::string& line) {
    if (!line.empty()) {
        const auto [cp, n] = decode(line, 0);
        if (n < line.size() && charCount(line) > 2 && isSpace(static_cast<unsigned char>(line[n])) &&
            (cp == 0x2022 || cp == 0x25AA || cp == 0x25E6 || cp == 0xB7 || cp == 0x2023 || bulletGlyph(cp))) {
            return lstrip(line.substr(n + 1));
        }
    }
    static const std::regex dash("^(?:[-*]|\xE2\x80\x93|\xE2\x80\x94)\\s{1,200}(?=\\S)");
    return std::regex_replace(line, dash, "", std::regex_constants::format_first_only);
}

// ---- markdown --------------------------------------------------------------------

std::string stripMarkdownLinks(const std::string& text) {
    if (text.find('[') == std::string::npos || text.find("](") == std::string::npos ||
        text.find(')') == std::string::npos) {
        return text;
    }
    // Matching close bracket for each open bracket.
    std::vector<long> match(text.size(), -1);
    std::vector<size_t> stack;
    for (size_t i = 0; i < text.size(); ++i) {
        if (text[i] == '[') {
            stack.push_back(i);
        } else if (text[i] == ']' && !stack.empty()) {
            match[stack.back()] = static_cast<long>(i);
            stack.pop_back();
        }
    }
    std::string out;
    size_t i = 0;
    while (i < text.size()) {
        if (text[i] != '[') {
            out.push_back(text[i++]);
            continue;
        }
        const long close = match[i];
        if (close < 0 || static_cast<size_t>(close) + 1 >= text.size() || text[static_cast<size_t>(close) + 1] != '(') {
            out.push_back(text[i++]);
            continue;
        }
        const size_t targetStart = static_cast<size_t>(close) + 2;
        const size_t closeParen = text.find(')', targetStart);
        if (closeParen == std::string::npos) {
            out.push_back(text[i++]);
            continue;
        }
        if (i > 0 && text[i - 1] == '!' && !out.empty()) out.pop_back();
        out += text.substr(i + 1, static_cast<size_t>(close) - i - 1);
        i = closeParen + 1;
    }
    return out;
}

std::string plainMarkdown(const std::string& markdownLine) {
    static const std::regex emphasis(R"((\*\*|__|\*|`|~~)(?=\S)([^\n]{0,399}?\S)\1)");
    std::string line = stripMarkdownLinks(markdownLine);
    std::string previous;
    do {
        previous = line;
        line = std::regex_replace(line, emphasis, "$2");
    } while (previous != line);
    return strip(line);
}

// ---- numbers said clearly ----------------------------------------------------------

std::string digitsSpaced(const std::string& run) {
    std::string out;
    for (size_t i = 0; i < run.size(); ++i) {
        if (i) out += ' ';
        out += run[i];
    }
    return out;
}

const std::map<std::string, std::string>& months() {
    static const std::map<std::string, std::string> m = {
        {"Jan", "January"}, {"Feb", "February"}, {"Mar", "March"},     {"Apr", "April"},
        {"Jun", "June"},    {"Jul", "July"},     {"Aug", "August"},    {"Sep", "September"},
        {"Sept", "September"}, {"Oct", "October"}, {"Nov", "November"}, {"Dec", "December"}};
    return m;
}

bool notAfterDigitOrDot(const std::string& s, size_t start) {
    return start == 0 || !(std::isdigit(static_cast<unsigned char>(s[start - 1])) || s[start - 1] == '.');
}

bool afterDigit(const std::string& s, size_t start) {
    return start > 0 && std::isdigit(static_cast<unsigned char>(s[start - 1]));
}

std::string applySpeakable(std::string text) {
    text = sub(text, re(R"(\bpp\.\s{0,200}(?=\d))"), "pages ");
    text = sub(text, re(R"(\bp\.\s{0,200}(?=\d))"), "page ");
    text = sub(text, re(R"(\bNo\.\s{0,200}(?=\d))"), "number ");
    text = sub(text, re(R"(\bFig\.\s{0,200}(?=\d))"), "Figure ");
    // "[1]" is read out as "one"; a footnote mark is not part of the sentence.
    text = sub(text, re(kBracketNote), "", bracketNoteGuard);
    text = sub(text, re(kSuperscripts), "");
    // A superscript note number extracts as a digit glued to the full stop.
    text = sub(text, re(kGluedNote), "", gluedNoteGuard);
    text = sub(text, re(R"(\bhttps?://(?=\S))"), "");
    text = sub(text, re(R"(\be\.g\.,?)", true), "for example,");
    text = sub(text, re(R"(\bi\.e\.,?)", true), "that is,");
    text = sub(text, re(R"(\bvs\.?(?=\s))"), "versus");
    text = sub(text, re(R"(#(?=\d))"), "number ", [](const std::string& s, size_t start) {
        return start == 0 || !(isWordByte(static_cast<unsigned char>(s[start - 1])) || s[start - 1] == '&');
    });
    text = sub(text, re(R"(&(?=\s))"), "and", [](const std::string& s, size_t start) {
        return start > 0 && isSpace(static_cast<unsigned char>(s[start - 1]));
    });
    text = sub(text, re(R"(\b(Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.?(?=\s{1,200}\d))"),
               [](const std::smatch& m) { return months().at(m.str(1)); });
    // A decimal point is read as a full stop: "3.5" comes out "three. five".
    const char* magnitude = R"((thousand|million|billion|trillion)\b)";
    static const std::regex moneyDecimalScale(std::string(R"(\$(\d[\d,]{0,30})\.(\d{1,30})\s{0,200})") + magnitude,
                                              std::regex::ECMAScript | std::regex::icase);
    static const std::regex moneyScale(std::string(R"(\$(\d[\d,]{0,30})\s{0,200})") + magnitude,
                                       std::regex::ECMAScript | std::regex::icase);
    text = sub(text, moneyDecimalScale, [](const std::smatch& m) {
        return m.str(1) + " point " + digitsSpaced(m.str(2)) + " " + m.str(3) + " dollars";
    });
    text = sub(text, moneyScale, [](const std::smatch& m) { return m.str(1) + " " + m.str(2) + " dollars"; });
    text = sub(text, re(R"(\$(\d[\d,]{0,30})\.(\d{2})(?![\d.]{0,20}\d))"), [](const std::smatch& m) {
        const std::string whole = m.str(1), cents = m.str(2);
        if (cents == "00") return whole + " dollars";
        std::string c = cents;
        c.erase(0, c.find_first_not_of('0'));
        return whole + " dollars and " + (c.empty() ? "0" : c) + " cents";
    });
    text = sub(text, re(R"(\$(\d[\d,]{0,30})\.(\d{1,30})(?![\d.]{0,20}\d))"), [](const std::smatch& m) {
        return m.str(1) + " point " + digitsSpaced(m.str(2)) + " dollars";
    });
    text = sub(text, re(R"(\bv(?=\d{1,30}\.\d))"), "version ");
    text = sub(text, re(R"(x\b)"), " times", afterDigit);
    text = sub(text, re("\\s{1,200}(?:x|\xC3\x97)\\s{1,200}(?=\\d)"), " times ", afterDigit);
    text = sub(text, re(R"(~(?=\d))"), "about ");
    // Dotted numbers with several parts (versions, sections, IP addresses), not dates.
    text = sub(
        text, re(R"((?!\d{1,2}\.\d{1,2}\.\d{4}\b)\d{1,10}(?:\.\d{1,10}){2,8}(?![\d.]{0,20}\d))"),
        [](const std::smatch& m) {
            const std::string run = m.str(0);
            const std::string dot = std::count(run.begin(), run.end(), '.') == 3 ? " dot " : " point ";
            std::string out;
            for (const char c : run) out += c == '.' ? dot : std::string(1, c);
            return out;
        },
        notAfterDigitOrDot);
    text = sub(text, re(R"((\d[\d,]{0,30})\.(\d{1,30})(?![\d.]{0,20}\d))"),
               [](const std::smatch& m) { return m.str(1) + " point " + digitsSpaced(m.str(2)); }, notAfterDigitOrDot);
    text = sub(
        text, re(R"((1/2|1/3|2/3|1/4|3/4)(?![\d/]))"),
        [](const std::smatch& m) {
            static const std::map<std::string, std::string> words = {{"1/2", "one half"},
                                                                     {"1/3", "one third"},
                                                                     {"2/3", "two thirds"},
                                                                     {"1/4", "one quarter"},
                                                                     {"3/4", "three quarters"}};
            return words.at(m.str(1));
        },
        [](const std::string& s, size_t start) {
            return start == 0 || !(std::isdigit(static_cast<unsigned char>(s[start - 1])) || s[start - 1] == '/');
        });
    text = sub(text, re("\\s?(?:\xE2\x80\x93|\xE2\x80\x94)\\s?(?=\\d)"), " to ", afterDigit);
    // [ \t]{2,} -> one space.
    std::string collapsed;
    for (size_t i = 0; i < text.size(); ++i) {
        const bool blank = text[i] == ' ' || text[i] == '\t';
        size_t j = i;
        while (blank && j < text.size() && (text[j] == ' ' || text[j] == '\t')) ++j;
        if (blank && j - i >= 2) {
            collapsed += ' ';
            i = j - 1;
        } else {
            collapsed += text[i];
        }
    }
    return strip(collapsed);
}

// ---- figures -----------------------------------------------------------------------

const std::map<std::string, long long>& wordValues() {
    static const std::map<std::string, long long> values = [] {
        std::map<std::string, long long> v;
        const char* units[] = {"zero",    "one",     "two",       "three",    "four",     "five",    "six",
                               "seven",   "eight",   "nine",      "ten",      "eleven",   "twelve",  "thirteen",
                               "fourteen", "fifteen", "sixteen",  "seventeen", "eighteen", "nineteen"};
        for (int i = 0; i < 20; ++i) v[units[i]] = i;
        const char* tens[] = {"twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"};
        for (int i = 0; i < 8; ++i) v[tens[i]] = (i + 2) * 10;
        v["first"] = 1;
        v["second"] = 2;
        v["third"] = 3;
        v["fifth"] = 5;
        v["eighth"] = 8;
        v["ninth"] = 9;
        v["twelfth"] = 12;
        return v;
    }();
    return values;
}

// Figures below this are list markers, footnote marks and section numbers as often as facts.
constexpr long long kCheckedFrom = 10;

std::string withoutPageMarkers(const std::string& text) {
    std::string out;
    for (const auto& line : splitLines(text)) {
        if (pageMarker(line)) continue;
        out += line;
        out += '\n';
    }
    return out;
}

bool sameFigure(long long scriptFigure, const std::set<long long>& source) {
    if (source.count(scriptFigure)) return true;
    const std::string text = std::to_string(scriptFigure);
    for (const long long figure : source) {
        const std::string digits = std::to_string(figure);
        if (startsWith(text, digits) && text.find_first_not_of('0', digits.size()) == std::string::npos) return true;
        if (digits.size() == 2 && (text == "19" + digits || text == "20" + digits)) return true;
    }
    return false;
}

std::string formatThousands(long long n) {
    std::string digits = std::to_string(n < 0 ? -n : n);
    std::string out;
    for (size_t i = 0; i < digits.size(); ++i) {
        if (i && (digits.size() - i) % 3 == 0) out += ',';
        out += digits[i];
    }
    return n < 0 ? "-" + out : out;
}

std::string listFigures(const std::vector<long long>& figs) {
    std::vector<std::string> parts;
    for (const long long n : figs) parts.push_back(formatThousands(n));
    return join(parts, ", ");
}

std::string figureFeedback(const std::vector<long long>& invented, const std::vector<long long>& missing) {
    std::vector<std::string> said;
    if (!invented.empty()) said.push_back("it states " + listFigures(invented) + ", which the document does not");
    if (!missing.empty()) said.push_back("it leaves out " + listFigures(missing) + " from the document");
    return "Your last script got numbers wrong: " + join(said, "; and ") +
           ". Write the script for this part again, copying every number from the document digit for digit.";
}

std::string rewritePrompt(const std::string& part, size_t index, size_t total, const std::string& title,
                          const std::string& tail) {
    std::string where = total == 1 ? "This is the whole document, \"" + title + "\"."
                                   : "This is part " + std::to_string(index) + " of " + std::to_string(total) +
                                         " of the document \"" + title + "\".";
    std::string opening;
    if (index == 1) {
        opening = "Open with one sentence saying what this document is, then begin.";
    } else {
        opening =
            "The script so far ends with the lines below. Continue straight on from them: no greeting, no recap, and "
            "do not repeat them. If the text carries on a section the script has already headed, do not write its "
            "heading again.\n\n--- script so far ends ---\n" +
            tail + "\n--- end ---";
    }
    return where + " " + opening + "\n\n--- document text ---\n" + part + "\n--- end of text ---";
}

std::optional<std::pair<int, int>> fittingPageRange(const std::string& text) {
    std::vector<std::pair<int, std::string>> numbered;
    for (auto& page : splitPages(text)) {
        if (page.first) numbered.push_back(page);
    }
    size_t size = 0;
    std::optional<int> last;
    for (const auto& [number, body] : numbered) {
        size += charCount("[Page " + std::to_string(number) + "]\n" + body + "\n\n");
        if (size > kMaxDictationChars) break;
        last = number;
    }
    if (!last) return std::nullopt;
    return std::make_pair(numbered.front().first, *last);
}

}  // namespace

size_t charLength(const std::string& text) { return charCount(text); }

// ---- public ------------------------------------------------------------------------

std::vector<std::string> splitText(const std::string& text, size_t limit) {
    if (limit < 1) throw std::invalid_argument("speech chunk limit must be positive");
    if (charCount(text) <= limit) return {text};
    // Sentences: cut after . ! ? (or their CJK forms) and the whitespace after them.
    std::vector<std::string> pieces;
    const std::string body = strip(text);
    size_t start = 0, i = 0;
    while (i < body.size()) {
        const auto [cp, n] = decode(body, i);
        const bool end = cp == '.' || cp == '!' || cp == '?' || cp == 0x3002 || cp == 0xFF01 || cp == 0xFF1F;
        i += n;
        if (end && i < body.size() && isSpace(static_cast<unsigned char>(body[i]))) {
            pieces.push_back(body.substr(start, i - start));
            while (i < body.size() && isSpace(static_cast<unsigned char>(body[i]))) ++i;
            start = i;
        }
    }
    pieces.push_back(body.substr(start));
    std::vector<std::string> chunks;
    std::string current;
    for (const auto& piece : pieces) {
        if (!current.empty() && charCount(current) + charCount(piece) + 1 > limit) {
            chunks.push_back(current);
            current = piece;
        } else {
            current = strip(current + " " + piece);
        }
    }
    if (!current.empty()) chunks.push_back(current);
    // A run with no sentence end is cut at its last space inside the limit, else at the limit.
    std::vector<std::string> result;
    for (std::string chunk : chunks) {
        while (charCount(chunk) > limit) {
            size_t at = rfindChar(chunk, ' ', 0, limit + 1);
            if (at == std::string::npos || at == 0) at = byteOffset(chunk, limit);
            result.push_back(chunk.substr(0, at));
            chunk = lstrip(chunk.substr(at));
        }
        if (!chunk.empty()) result.push_back(chunk);
    }
    return result;
}

std::vector<std::string> listeningReasons(const std::string& text) {
    std::vector<std::string> reasons;
    std::vector<std::string> lines;
    for (const auto& line : splitLines(text)) lines.push_back(strip(line));
    int pipeRows = 0;
    bool tableRef = false, figure = false, footnote = false, address = false, code = false;
    for (const auto& line : lines) {
        if (startsWith(line, "|") && std::count(line.begin(), line.end(), '|') >= 3) ++pipeRows;
    }
    for (const auto& raw : splitLines(text)) {
        const std::string line = lstrip(raw);
        if (!tableRef) tableRef = startsWith(line, "Table") && search(line, R"(^Table\s{1,200}\d)");
        if (!figure) figure = search(line, R"(^(?:Figure|Fig\.|Chart|Exhibit)\s{1,200}\d)");
        if (!footnote) {
            footnote = searchGuarded(raw, re(kBracketNote), bracketNoteGuard) || search(raw, kSuperscriptsNoZero) ||
                       search(raw, "^(?:[*]|\xE2\x80\xA0|\xE2\x80\xA1)\\s?\\S") ||
                       searchGuarded(raw, re(kGluedNote), gluedNoteGuard);
        }
        if (!address) {
            address = search(raw, R"(https?://\S|\bwww\.\S|\b[\w.+-]{1,64}@[\w-]{1,63}\.[\w.-]{1,63}\b)");
        }
        if (!code) {
            code = search(raw, R"(\b(?=[A-Z0-9-]{0,40}[A-Z])(?=[A-Z0-9-]{0,40}\d)(?:[A-Z0-9]{1,20}(?:-[A-Z0-9]{1,20}){2,6}|[A-Z]{1,20}-[A-Z0-9]{0,17}\d{3}[A-Z0-9]{0,17})\b)");
        }
    }
    const auto cells = cellLines(lines);
    if (tableRows(lines) >= 2 || pipeRows >= 2 || std::find(cells.begin(), cells.end(), true) != cells.end() ||
        tableRef) {
        reasons.push_back("tables");
    }
    if (figure) reasons.push_back("charts or figures");
    if (footnote) reasons.push_back("footnotes");
    if (address) reasons.push_back("web or email addresses");
    if (code) reasons.push_back("reference codes");
    return reasons;
}

std::pair<std::string, std::vector<std::string>> chooseForm(const std::string& text, const std::string& form) {
    if (form != "auto" && form != kAsWritten && form != kListening) {
        throw DictationError("form must be one of auto, as_written, listening; got '" + form + "'.");
    }
    auto reasons = listeningReasons(text);
    std::string chosen = form;
    if (form == "auto") chosen = reasons.empty() ? kAsWritten : kListening;
    return {chosen, reasons};
}

std::vector<std::pair<int, std::string>> splitPages(const std::string& text) {
    std::vector<std::pair<int, std::string>> pages;
    std::string current;
    int number = 0;
    bool sawMarker = false;
    auto flush = [&] {
        const std::string body = strip(current);
        if (sawMarker || !body.empty()) {
            if (number || !body.empty()) pages.emplace_back(number, body);
        }
        current.clear();
    };
    for (const auto& line : splitLines(text)) {
        if (const int n = pageMarker(line)) {
            flush();
            number = n;
            sawMarker = true;
            continue;
        }
        current += line;
        current += '\n';
    }
    flush();
    return pages;
}

std::string selectPages(const std::string& text, const std::string& pages, const std::string& name) {
    static const std::regex range("^\\s*(\\d{1,9})\\s*(?:(?:-|\xE2\x80\x93)\\s*(\\d{1,9}))?\\s*$");
    std::smatch m;
    if (!std::regex_match(pages, m, range)) {
        throw DictationError("pages must be one page or a range such as '3-10'; got '" + pages + "'.");
    }
    const int first = std::stoi(m.str(1));
    const int last = m[2].matched ? std::stoi(m.str(2)) : first;
    if (first < 1 || last < first) {
        throw DictationError("pages must count up from 1, such as '3-10'; got '" + pages + "'.");
    }
    std::vector<std::pair<int, std::string>> numbered;
    for (auto& page : splitPages(text)) {
        if (page.first) numbered.push_back(page);
    }
    if (numbered.empty()) {
        throw DictationError(name + " has no page numbers to select from; leave pages empty to dictate all of it.");
    }
    const int total = numbered.back().first;
    if (first > total) {
        throw DictationError(name + " has " + std::to_string(total) + " pages; page " + std::to_string(first) +
                             " does not exist.");
    }
    std::vector<std::string> kept;
    for (const auto& [n, body] : numbered) {
        if (n >= first && n <= last) kept.push_back("[Page " + std::to_string(n) + "]\n" + body);
    }
    return join(kept, "\n\n");
}

DictationError tooLongError(const std::string& text, const std::string& name) {
    const double hours = static_cast<double>(words(text).size()) / kWordsPerMinute / 60.0;
    std::string how;
    if (const auto fits = fittingPageRange(text)) {
        how = "Dictate it in parts: pages='" + std::to_string(fits->first) + "-" + std::to_string(fits->second) +
              "' fits in one, then continue from the next page. Tell the user it will be several files.";
    } else {
        how = "Ask the user which part they want, and dictate that part from its own file.";
    }
    char hoursText[32];
    std::snprintf(hoursText, sizeof hoursText, "%.1f", hours);
    return DictationError(name + " is about " + hoursText + " hours of audio, longer than one dictation makes. " + how);
}

std::vector<Block> plainBlocks(const std::string& text) {
    // Python's ^\[Sheet: (.+)\]\s*$: the name runs to the last ] before trailing space.
    const auto sheetName = [](const std::string& line) -> std::optional<std::string> {
        size_t end = line.size();
        while (end > 0 && isSpace(static_cast<unsigned char>(line[end - 1]))) --end;
        if (!startsWith(line, "[Sheet: ") || end < 10 || line[end - 1] != ']') return std::nullopt;
        return line.substr(8, end - 9);
    };
    std::vector<std::string> lines;
    for (const auto& [number, raw] : splitPages(text)) {
        std::vector<std::string> page;
        for (const auto& line : splitLines(strip(raw))) page.push_back(strip(line));
        // A page number sits at the top or bottom edge. A bare number there that is not this
        // page's own, next to another figure, is a table cell.
        for (const bool bottom : {true, false}) {
            if (page.empty()) continue;
            const size_t edge = bottom ? page.size() - 1 : 0;
            if (!search(page[edge], kPageNumberLine, true)) continue;
            std::string beside;
            if (page.size() > 1) beside = bottom ? page[page.size() - 2] : page[1];
            const bool own = number > 0 && strip(page[edge]) == std::to_string(number);
            if (own || !isNumberToken(withoutSpaces(beside))) page.erase(page.begin() + static_cast<std::ptrdiff_t>(edge));
        }
        if (!lines.empty()) lines.emplace_back();
        for (const auto& line : page) {
            if (const auto name = sheetName(line)) {
                lines.emplace_back();
                lines.push_back("Sheet: " + *name + ".");
                lines.emplace_back();
            } else {
                lines.push_back(withoutBullet(line));
            }
        }
    }
    const auto cells = cellLines(lines);

    std::vector<Block> blocks;
    std::string current;
    std::vector<std::string> row;
    auto flush = [&] {
        if (!row.empty()) {
            blocks.push_back({join(row, ", ") + ".", false});
            row.clear();
        }
        if (!strip(current).empty()) blocks.push_back({strip(current), false});
        current.clear();
    };
    for (size_t i = 0; i < lines.size(); ++i) {
        const std::string& line = lines[i];
        if (line.empty()) {
            // A blank line ends a paragraph only where the sentence ended too.
            if (current.empty() || sentenceEnds(current)) flush();
            continue;
        }
        if (cells[i]) {
            if (row.empty()) flush();
            row.push_back(line);
            continue;
        }
        if (!row.empty()) flush();
        std::string following;
        for (size_t j = i + 1; j < lines.size(); ++j) {
            if (!lines[j].empty()) {
                following = lines[j];
                break;
            }
        }
        if ((current.empty() || sentenceEnds(current)) && isShort(line) && firstIsUpperOrDigit(line) &&
            (following.empty() || firstIsUpperOrDigit(following))) {
            flush();
            blocks.push_back({line, true});
            continue;
        }
        if (endsWith(current, "-") && firstIsLower(line) && current.size() >= 2 &&
            std::isalpha(static_cast<unsigned char>(current[current.size() - 2]))) {
            current = current.substr(0, current.size() - 1) + line;
        } else {
            current = strip(current + " " + line);
        }
    }
    flush();
    return blocks;
}

std::vector<Block> markdownBlocks(const std::string& text) {
    static const std::regex bullet("^\\s{0,200}(?:[-*+]|\xE2\x80\xA2|\\d{1,3}[.)])\\s{1,200}");
    // Python's ^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$: the title without its closing hashes.
    const auto headingTitle = [](const std::string& line) -> std::optional<std::string> {
        size_t i = 0;
        while (i < line.size() && i < 3 && isSpace(static_cast<unsigned char>(line[i]))) ++i;
        const size_t hashes = i;
        while (i < line.size() && line[i] == '#' && i - hashes < 7) ++i;
        if (i == hashes || i - hashes > 6 || i >= line.size() || !isSpace(static_cast<unsigned char>(line[i]))) {
            return std::nullopt;
        }
        std::string title = strip(line.substr(i));
        while (!title.empty() && title.back() == '#') title.pop_back();
        return strip(title);
    };
    // Python's ^\s*(?:[-*_]\s*){3,}$.
    const auto isRule = [](const std::string& line) {
        size_t marks = 0;
        for (const char c : line) {
            if (c == '-' || c == '*' || c == '_') {
                ++marks;
            } else if (!isSpace(static_cast<unsigned char>(c))) {
                return false;
            }
        }
        return marks >= 3;
    };
    std::vector<Block> blocks;
    std::vector<std::string> current;
    auto flush = [&] {
        if (!current.empty()) {
            blocks.push_back({join(current, " "), false});
            current.clear();
        }
    };
    for (const auto& raw : splitLines(text)) {
        if (strip(raw).empty() || isRule(raw)) {
            flush();
            continue;
        }
        if (const auto heading = headingTitle(raw)) {
            flush();
            const std::string title = plainMarkdown(*heading);
            if (!title.empty()) blocks.push_back({title, true});
            continue;
        }
        std::smatch m;
        if (std::regex_search(raw, m, bullet)) {
            flush();
            const std::string item = plainMarkdown(raw.substr(static_cast<size_t>(m.length(0))));
            if (!item.empty()) blocks.push_back({item, false});
            continue;
        }
        const std::string line = plainMarkdown(raw);
        if (!line.empty()) current.push_back(line);
    }
    flush();
    return blocks;
}

std::string speakable(const std::string& text) { return applySpeakable(text); }

std::vector<std::string> speechPieces(const std::vector<Block>& blocks, size_t limit) {
    std::vector<std::string> pieces;
    std::string current;
    auto flush = [&] {
        if (!current.empty()) pieces.push_back(current);
        current.clear();
    };
    for (const auto& block : blocks) {
        const std::string text = speakable(block.text);
        if (text.empty()) continue;
        if (block.heading) {
            flush();
            current = sentenceEnds(text) ? text : text + ".";
            continue;
        }
        for (const auto& part : splitText(text, limit)) {
            if (!current.empty() && charCount(current) + charCount(part) + 1 > limit) flush();
            current = strip(current + " " + part);
        }
    }
    flush();
    return pieces;
}

double spokenMinutes(const std::vector<std::string>& pieces) {
    size_t count = 0;
    for (const auto& piece : pieces) count += words(piece).size();
    return static_cast<double>(count) / kWordsPerMinute;
}

std::vector<long long> figures(const std::string& raw) {
    const std::string text = withoutPageMarkers(raw);
    const auto& values = wordValues();
    static const std::map<std::string, long long> scales = {
        {"thousand", 1000LL}, {"million", 1000000LL}, {"billion", 1000000000LL}};
    std::vector<long long> found;
    long long total = 0, current = 0;
    bool counting = false;
    auto close = [&] {
        if (counting) found.push_back(total + current);
        total = current = 0;
        counting = false;
    };
    size_t i = 0;
    while (i < text.size()) {
        const unsigned char c = static_cast<unsigned char>(text[i]);
        if (isSpace(c) || c == '-') {
            ++i;
            continue;
        }
        if (std::isdigit(c)) {
            size_t j = i + 1;
            while (j < text.size() && j - i < 31 &&
                   (std::isdigit(static_cast<unsigned char>(text[j])) || text[j] == ',')) {
                ++j;
            }
            std::string digits;
            for (size_t k = i; k < j; ++k) {
                if (text[k] != ',') digits += text[k];
            }
            close();
            // Beyond 18 digits a run is an identifier, not a figure anyone checks by ear.
            if (digits.size() <= 18) found.push_back(std::stoll(digits));
            i = j;
            continue;
        }
        if (std::isalpha(c)) {
            size_t j = i;
            while (j < text.size() && std::isalpha(static_cast<unsigned char>(text[j]))) ++j;
            std::string word = text.substr(i, j - i);
            std::transform(word.begin(), word.end(), word.begin(),
                           [](unsigned char ch) { return static_cast<char>(std::tolower(ch)); });
            i = j;
            const auto value = values.find(word);
            if (value != values.end()) {
                const long long v = value->second;
                // A year said in pairs: "twenty twenty-six" is 2026.
                if (counting && !total && (current == 19 || current == 20) && v >= 10) {
                    current = current * 100 + v;
                    continue;
                }
                // "twenty" then "two" is 22; "two" then "twenty" is two numbers.
                if (counting && ((v >= 10 && current % 100) || (current % 10 && v < 10))) close();
                current += v;
                counting = true;
            } else if (word == "hundred" && counting && current) {
                current *= 100;
            } else if (scales.count(word) && counting && current) {
                total += current * scales.at(word);
                current = 0;
            } else if (word != "and" || !counting) {
                close();
            }
            continue;
        }
        // Punctuation is a token too, so "three hundred thirty, six" is two numbers.
        close();
        i += decode(text, i).second;
    }
    close();
    return found;
}

std::pair<std::vector<long long>, std::vector<long long>> figureDifferences(const std::string& source,
                                                                             const std::string& script) {
    std::set<long long> sourceFigures, scriptFigures;
    for (const long long n : figures(source)) {
        if (n >= kCheckedFrom) sourceFigures.insert(n);
    }
    std::string covered;
    for (const long long n : figures(script)) {
        if (n >= kCheckedFrom) scriptFigures.insert(n);
        covered += std::to_string(n);
    }
    std::vector<long long> invented, missing;
    for (const long long n : scriptFigures) {
        if (!sameFigure(n, sourceFigures)) invented.push_back(n);
    }
    // A page's printed number is a footer, left out on purpose.
    std::set<long long> ownPages;
    for (const auto& line : splitLines(source)) {
        if (const int n = pageMarker(line)) ownPages.insert(n);
    }
    for (const long long n : sourceFigures) {
        // A code spelled out digit by digit ("4 4 7 1") still states it.
        if (!scriptFigures.count(n) && !ownPages.count(n) && covered.find(std::to_string(n)) == std::string::npos) {
            missing.push_back(n);
        }
    }
    return {invented, missing};
}

const std::string& listeningSystemPrompt() {
    static const std::string prompt =
        "You turn part of a written document into a script that a text-to-speech voice will read aloud. The "
        "listener cannot see the page.\n\n"
        "Keep every fact, figure, name and date. Add nothing that is not in the text. Copy every number digit for "
        "digit, as digits (\"13,100\", never \"thirteen thousand one hundred\"): a number that differs from the page "
        "is the one mistake that cannot be heard. Do not summarize, and leave prose that already reads well aloud as "
        "it is. Rewrite only what does not work by ear:\n"
        "- Tables: say what the table shows, then go through it row by row in full sentences, each number attached "
        "to what it measures.\n"
        "- Charts and figures: say what the figure shows from what the text gives (its title, the trend, the highest "
        "and lowest values). If only a caption is there, name the figure in one sentence and move on.\n"
        "- Footnotes: fold the note into the sentence it explains. Never read out a marker such as [1] or an "
        "asterisk.\n"
        "- Web and email addresses: name the site in words (\"the report page on example dot com\") instead of "
        "spelling the address out.\n"
        "- Reference codes and part numbers: keep them, with the letters and digits spaced so each is said (\"Q X, "
        "4 4 7 1, B\").\n"
        "- Lists: turn bullets into sentences.\n"
        "- Page headers, footers and page numbers: leave out.\n\n"
        "Write numbers so a voice says them clearly:\n"
        "- Quantities in digits with the unit in words: \"15 minutes\", \"18 percent\", \"8,400 dollars\", \"72 "
        "degrees\".\n"
        "- Decimals as \"3 point 5\". Money with cents as \"237 dollars and 50 cents\". Simple fractions in words: "
        "\"one half\".\n"
        "- Ranges as \"10 to 12\". Times as \"6:30 in the morning\". Dates in full: \"August 4, 2026\".\n"
        "- Spell out abbreviations: \"for example\", \"page 14\", \"number 4\", \"versus\", full month names, "
        "\"third quarter\" for Q3.\n\n"
        "Output only the script, as plain paragraphs. Put each section heading on its own line starting with \"## \". "
        "Use no other formatting, no bullet points, and no remarks about what you changed.";
    return prompt;
}

std::vector<std::string> rewriteParts(const std::string& text, size_t limit) {
    std::vector<std::string> units;
    auto pages = splitPages(text);
    if (pages.empty()) pages.emplace_back(0, strip(text));
    for (auto& [number, body] : pages) {
        (void)number;
        while (charCount(body) > limit) {
            size_t cut = rfindChar(body, '\n', limit / 2, limit);
            if (cut == std::string::npos || cut == 0) cut = rfindChar(body, ' ', limit / 2, limit);
            if (cut == std::string::npos || cut == 0) cut = byteOffset(body, limit);
            units.push_back(strip(body.substr(0, cut)));
            body = strip(body.substr(cut));
        }
        if (!body.empty()) units.push_back(body);
    }
    std::vector<std::string> parts;
    std::string current;
    for (const auto& unit : units) {
        if (!current.empty() && charCount(current) + charCount(unit) + 2 > limit) {
            parts.push_back(current);
            current = unit;
        } else {
            current = strip(current + "\n\n" + unit);
        }
    }
    if (!current.empty()) parts.push_back(current);
    return parts;
}

std::string rewriteForListening(const std::string& text, const std::string& title, const AskFunction& ask,
                                const std::function<void(size_t, size_t)>& onPart, std::vector<long long>* leftOut,
                                size_t limit) {
    const auto parts = rewriteParts(text, limit);
    if (parts.empty()) throw DictationError(title + " has no text to rewrite.");
    std::vector<std::string> script;
    for (size_t index = 1; index <= parts.size(); ++index) {
        const std::string& part = parts[index - 1];
        if (onPart) onPart(index, parts.size());
        const auto soFar = splitLines(join(script, "\n\n"));
        std::vector<std::string> tailLines(soFar.size() > 6 ? soFar.end() - 6 : soFar.begin(), soFar.end());
        const std::string prompt = rewritePrompt(part, index, parts.size(), title, join(tailLines, "\n"));
        std::string reply = strip(ask(listeningSystemPrompt(), prompt));
        auto diff = reply.empty() ? std::make_pair(std::vector<long long>{}, std::vector<long long>{})
                                  : figureDifferences(part, reply);
        if (!diff.first.empty() || !diff.second.empty()) {
            reply = strip(ask(listeningSystemPrompt(), prompt + "\n\n" + figureFeedback(diff.first, diff.second)));
            diff = reply.empty() ? std::make_pair(std::vector<long long>{}, std::vector<long long>{})
                                 : figureDifferences(part, reply);
        }
        const std::string where = "part " + std::to_string(index) + " of " + std::to_string(parts.size());
        if (reply.empty()) {
            throw DictationError("The model returned nothing for " + where + " of " + title +
                                 ", so the listening script would have a gap. Try again, or dictate it as written.");
        }
        if (!diff.first.empty()) {
            throw DictationError("The listening script for " + where + " of " + title + " states " +
                                 listFigures(diff.first) +
                                 ", which the document does not, and a second attempt did not fix it. Nothing was "
                                 "recorded. Dictate it as written, which keeps the document's own figures, or use a "
                                 "larger chat model for the rewrite.");
        }
        if (leftOut) leftOut->insert(leftOut->end(), diff.second.begin(), diff.second.end());
        script.push_back(reply);
    }
    return join(script, "\n\n") + "\n";
}

}  // namespace dictation
}  // namespace gaia
