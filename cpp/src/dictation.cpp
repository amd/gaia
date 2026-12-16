// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/dictation.h"

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <limits>
#include <map>
#include <regex>
#include <set>
#include <sstream>

#include "gaia/speech.h"
#include "text_util.h"

namespace gaia::dictation {

namespace {

using detail::startsWith;
using detail::trim;

bool isSpace(char c) { return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\f' || c == '\v'; }
bool isDigit(char c) { return c >= '0' && c <= '9'; }
bool isAsciiUpper(char c) { return c >= 'A' && c <= 'Z'; }
bool isAsciiLower(char c) { return c >= 'a' && c <= 'z'; }
bool isAsciiAlpha(char c) { return isAsciiUpper(c) || isAsciiLower(c); }

// The code point at `i` and its length in bytes; a stray byte counts as itself.
uint32_t codePoint(const std::string& s, size_t i, size_t* len) {
    const auto b = [&s](size_t k) { return static_cast<unsigned char>(s[k]); };
    const unsigned char c = b(i);
    size_t n = c < 0x80 ? 1 : (c >> 5) == 0x6 ? 2 : (c >> 4) == 0xE ? 3 : (c >> 3) == 0x1E ? 4 : 1;
    if (i + n > s.size()) n = 1;
    for (size_t k = 1; k < n; ++k) {
        if ((b(i + k) & 0xC0) != 0x80) n = 1;
    }
    *len = n;
    if (n == 1) return c;
    uint32_t cp = c & (0xFF >> (n + 1));
    for (size_t k = 1; k < n; ++k) cp = (cp << 6) | (b(i + k) & 0x3F);
    return cp;
}

size_t charCount(const std::string& s) {
    size_t n = 0;
    for (size_t i = 0; i < s.size();) {
        size_t len = 1;
        codePoint(s, i, &len);
        i += len;
        ++n;
    }
    return n;
}

uint32_t firstCodePoint(const std::string& s) {
    if (s.empty()) return 0;
    size_t len = 1;
    return codePoint(s, 0, &len);
}

// Uppercase in the scripts a document is most often in: ASCII, Latin-1, Greek and Cyrillic.
bool isUpperCp(uint32_t c) {
    return (c >= 'A' && c <= 'Z') || (c >= 0xC0 && c <= 0xDE && c != 0xD7) || (c >= 0x391 && c <= 0x3A9) ||
           (c >= 0x400 && c <= 0x42F);
}
bool isLowerCp(uint32_t c) {
    return (c >= 'a' && c <= 'z') || (c >= 0xDF && c <= 0xFF && c != 0xF7) || (c >= 0x3B1 && c <= 0x3C9) ||
           (c >= 0x430 && c <= 0x45F);
}
// A letter, as str.isalpha: the cased scripts above, plus the uncased ones (CJK, Arabic, Hebrew, Indic, ...),
// but not digits, symbols, sub- or superscripts.
bool isLetterCp(uint32_t c) {
    if (isUpperCp(c) || isLowerCp(c) || c == 0xAA || c == 0xBA || c == 0xB5) return true;
    if (c < 0x100 || (c >= 0x2000 && c <= 0x2BFF) || (c >= 0x3000 && c <= 0x303F) || (c >= 0xFF00 && c <= 0xFF20)) {
        return false;
    }
    return (c >= 0x100 && c <= 0x24F) || (c >= 0x370 && c <= 0x52F) || (c >= 0x5D0 && c <= 0x5EA) ||
           (c >= 0x620 && c <= 0x64A) || (c >= 0x900 && c <= 0xDFF) || (c >= 0x1E00 && c <= 0x1FFF) ||
           (c >= 0x3040 && c <= 0x9FFF) || (c >= 0xAC00 && c <= 0xD7A3);
}
// The code point that ends just before byte `end`.
uint32_t lastCodePointBefore(const std::string& s, size_t end) {
    if (end == 0) return 0;
    size_t start = end - 1;
    while (start > 0 && end - start < 4 && (static_cast<unsigned char>(s[start]) & 0xC0) == 0x80) --start;
    size_t len = 1;
    return codePoint(s, start, &len);
}
bool startsUpperOrDigit(const std::string& s) {
    const uint32_t c = firstCodePoint(s);
    return isUpperCp(c) || (c >= '0' && c <= '9');
}

std::vector<std::string> words(const std::string& s) {
    std::vector<std::string> out;
    std::istringstream in(s);
    for (std::string w; in >> w;) out.push_back(w);
    return out;
}

std::vector<std::string> lines(const std::string& s) {
    std::vector<std::string> out;
    size_t start = 0;
    while (start <= s.size()) {
        size_t nl = s.find('\n', start);
        if (nl == std::string::npos) nl = s.size();
        std::string line = s.substr(start, nl - start);
        if (!line.empty() && line.back() == '\r') line.pop_back();
        out.push_back(line);
        start = nl + 1;
    }
    if (!out.empty() && out.back().empty() && (s.empty() || s.back() == '\n')) out.pop_back();
    return out;
}

// [.!?:;。！？] followed only by closing quotes and brackets, at the end of `s`.
bool sentenceEnd(const std::string& s) {
    size_t end = s.size();
    for (;;) {
        if (end >= 1 && (s[end - 1] == '"' || s[end - 1] == '\'' || s[end - 1] == ')' || s[end - 1] == ']')) {
            --end;
        } else if (end >= 3 && (s.compare(end - 3, 3, "\xE2\x80\x9D") == 0 || s.compare(end - 3, 3, "\xE2\x80\x99") == 0)) {
            end -= 3;
        } else {
            break;
        }
    }
    if (end == 0) return false;
    const char c = s[end - 1];
    if (c == '.' || c == '!' || c == '?' || c == ':' || c == ';') return true;
    if (end < 3) return false;
    const std::string tail = s.substr(end - 3, 3);
    return tail == "\xE3\x80\x82" || tail == "\xEF\xBC\x81" || tail == "\xEF\xBC\x9F";
}

// ^[($€£+\-−]*\d[\d,.]*[%)]*$
bool numberToken(const std::string& s) {
    if (s.size() > 64) return false;
    size_t i = 0;
    for (;;) {
        if (i < s.size() && (s[i] == '(' || s[i] == '$' || s[i] == '+' || s[i] == '-')) {
            ++i;
        } else if (s.compare(i, 3, "\xE2\x82\xAC") == 0 || s.compare(i, 3, "\xE2\x88\x92") == 0) {
            i += 3;  // € and −
        } else if (s.compare(i, 2, "\xC2\xA3") == 0) {
            i += 2;  // £
        } else {
            break;
        }
    }
    if (i >= s.size() || !isDigit(s[i])) return false;
    ++i;
    while (i < s.size() && (isDigit(s[i]) || s[i] == ',' || s[i] == '.')) ++i;
    while (i < s.size() && (s[i] == '%' || s[i] == ')')) ++i;
    return i == s.size();
}

std::string withoutSpaces(const std::string& s) {
    std::string out;
    for (char c : s) {
        if (c != ' ') out.push_back(c);
    }
    return out;
}

// ^\s*(?:page\s+)?\d{1,4}(?:\s*(?:of|/)\s*\d{1,4})?\s*$, any case.
bool pageNumberLine(const std::string& raw) {
    const std::string s = detail::lowerAscii(trim(raw));
    if (s.empty() || s.size() > 40) return false;
    size_t i = 0;
    if (startsWith(s, "page") && s.size() > 4 && isSpace(s[4])) {
        i = 4;
        while (i < s.size() && isSpace(s[i])) ++i;
    }
    auto digits = [&s, &i]() {
        const size_t from = i;
        while (i < s.size() && isDigit(s[i])) ++i;
        return i - from >= 1 && i - from <= 4;
    };
    if (!digits()) return false;
    if (i == s.size()) return true;
    while (i < s.size() && isSpace(s[i])) ++i;
    if (s.compare(i, 2, "of") == 0) {
        i += 2;
    } else if (i < s.size() && s[i] == '/') {
        ++i;
    } else {
        return false;
    }
    while (i < s.size() && isSpace(s[i])) ++i;
    return digits() && i == s.size();
}

// "[Page N]" alone on a line, N its number.
std::optional<int> pageMarker(const std::string& line) {
    const std::string s = trim(line);
    if (s.size() < 8 || !startsWith(s, "[Page ") || s.back() != ']' || line.find_first_not_of(" \t\r") != 0) {
        return std::nullopt;
    }
    const std::string n = s.substr(6, s.size() - 7);
    if (n.empty() || n.size() > 9 || !std::all_of(n.begin(), n.end(), isDigit)) return std::nullopt;
    return std::stoi(n);
}

size_t tableRows(const std::string& text) {
    size_t rows = 0;
    for (std::string line : lines(text)) {
        std::replace(line.begin(), line.end(), '|', ' ');
        size_t n = 0;
        for (const std::string& cell : words(line)) n += numberToken(cell) ? 1 : 0;
        if (n >= 3) ++rows;
    }
    return rows;
}

bool isShort(const std::string& line) {
    return charCount(line) <= 80 && words(line).size() <= 10 && !sentenceEnd(line) &&
           !(line.size() && line.back() == ',');
}

// A run of short lines is a table when it holds figures or only labels.
bool areCells(const std::vector<std::string>& run) {
    size_t figuresIn = 0;
    bool allLabels = true;
    for (const std::string& line : run) {
        figuresIn += numberToken(withoutSpaces(line)) ? 1 : 0;
        allLabels = allLabels && words(line).size() <= 2;
    }
    return figuresIn * 4 >= run.size() || allLabels;
}

constexpr size_t kCellRun = 4;

std::vector<bool> cellLines(const std::vector<std::string>& ls) {
    std::vector<bool> cells(ls.size(), false);
    std::optional<size_t> start;
    for (size_t i = 0; i <= ls.size(); ++i) {
        const bool shortLine = i < ls.size() && !ls[i].empty() && isShort(ls[i]);
        if (shortLine && !start) {
            start = i;
        } else if (!shortLine && start) {
            if (i - *start >= kCellRun && areCells({ls.begin() + *start, ls.begin() + i})) {
                std::fill(cells.begin() + *start, cells.begin() + i, true);
            }
            start.reset();
        }
    }
    return cells;
}

// Symbols, private-use and control characters a PDF's bullet glyph extracts as.
bool bulletGlyph(uint32_t c) {
    return c == 0x2022 || c == 0x25AA || c == 0x25E6 || c == 0xB7 || c == 0x2023 || c < 0x20 ||
           (c >= 0xE000 && c <= 0xF8FF) || (c >= 0x2190 && c <= 0x21FF) || (c >= 0x2500 && c <= 0x27BF) ||
           (c >= 0x2B00 && c <= 0x2BFF) || (c >= 0x1F300 && c <= 0x1FAFF);
}

std::string withoutBullet(const std::string& line) {
    size_t len = 1;
    if (!line.empty()) {
        const uint32_t first = codePoint(line, 0, &len);
        if (line.size() > len + 1 && isSpace(line[len]) && charCount(line) > 2 && bulletGlyph(first)) {
            return trim(line.substr(len + 1)).empty() ? std::string() : line.substr(line.find_first_not_of(" \t", len + 1));
        }
    }
    // ^[-–—*]\s+(?=\S)
    size_t mark = 0;
    if (!line.empty() && (line[0] == '-' || line[0] == '*')) mark = 1;
    else if (line.compare(0, 3, "\xE2\x80\x93") == 0 || line.compare(0, 3, "\xE2\x80\x94") == 0) mark = 3;
    if (mark && line.size() > mark && isSpace(line[mark])) {
        size_t i = mark;
        while (i < line.size() && isSpace(line[i])) ++i;
        if (i < line.size()) return line.substr(i);
    }
    return line;
}

// (\*\*|__|\*|`|~~)(?=\S)(.{1,400}?)(?<=\S)\1, replaced by the text between the marks.
std::string withoutEmphasisOnce(const std::string& s) {
    static const char* const kMarks[] = {"**", "__", "*", "`", "~~"};
    std::string out;
    size_t i = 0;
    while (i < s.size()) {
        bool done = false;
        for (const char* mark : kMarks) {
            const size_t m = std::char_traits<char>::length(mark);
            if (s.compare(i, m, mark) != 0) continue;
            const size_t open = i + m;
            if (open >= s.size() || isSpace(s[open])) continue;
            size_t chars = 1;  // characters between the marks, at most 400 as `.{1,400}?`
            for (size_t j = open + 1; j < s.size() && chars <= 400; ++j) {
                if ((static_cast<unsigned char>(s[j]) & 0xC0) == 0x80) continue;
                if (s.compare(j, m, mark) == 0 && !isSpace(s[j - 1])) {
                    out += s.substr(open, j - open);
                    i = j + m;
                    done = true;
                    break;
                }
                ++chars;
            }
            if (done) break;
        }
        if (!done) out.push_back(s[i++]);
    }
    return out;
}

// [label](target) and ![alt](target) as their label, brackets balanced, as gaia.utils.markdown_text.
std::string stripMarkdownLinks(const std::string& text) {
    if (text.find('[') == std::string::npos || text.find("](") == std::string::npos ||
        text.find(')') == std::string::npos) {
        return text;
    }
    std::vector<long long> match(text.size(), -1);
    std::vector<size_t> stack;
    for (size_t i = 0; i < text.size(); ++i) {
        if (text[i] == '[') stack.push_back(i);
        else if (text[i] == ']' && !stack.empty()) {
            match[stack.back()] = static_cast<long long>(i);
            stack.pop_back();
        }
    }
    std::string out;
    size_t i = 0;
    while (i < text.size()) {
        if (text[i] != '[' || match[i] < 0) {
            out.push_back(text[i++]);
            continue;
        }
        const size_t close = static_cast<size_t>(match[i]);
        if (close + 1 >= text.size() || text[close + 1] != '(') {
            out.push_back(text[i++]);
            continue;
        }
        const size_t target = close + 2;
        const size_t paren = target < text.size() ? text.find(')', target) : std::string::npos;
        if (paren == std::string::npos) {
            out.push_back(text[i++]);
            continue;
        }
        if (i > 0 && text[i - 1] == '!' && !out.empty()) out.pop_back();
        out += text.substr(i + 1, close - i - 1);
        i = paren + 1;
    }
    return out;
}

std::string plainMarkdown(const std::string& line) {
    std::string s = stripMarkdownLinks(line);
    for (std::string previous; previous != s;) {
        previous = s;
        s = withoutEmphasisOnce(s);
    }
    return trim(s);
}

// Each match of `re` in `s` replaced with fn(match).
std::string replaceEach(const std::string& s, const std::regex& re, const std::function<std::string(const std::smatch&)>& fn) {
    std::string out;
    auto last = s.cbegin();
    for (std::sregex_iterator it(s.cbegin(), s.cend(), re), end; it != end; ++it) {
        out.append(last, (*it)[0].first);
        out += fn(*it);
        last = (*it)[0].second;
    }
    out.append(last, s.cend());
    return out;
}

// A one- or two-digit note number glued after a full stop or comma: "rose 4%.3 The" → "rose 4%. The".
// Not after "p.", "pp.", "No." or "Fig.", where the number is a page or item.
bool noteDigitAt(const std::string& s, size_t i, size_t* len) {
    if (i < 2 || !isDigit(s[i])) return false;
    const char punct = s[i - 1];
    const char before = s[i - 2];
    if (punct != '.' && punct != ',' && punct != ';') return false;
    if (!(isAsciiLower(before) || before == ')' || before == '%')) return false;
    size_t n = 0;
    while (i + n < s.size() && isDigit(s[i + n])) ++n;
    if (n > 2) return false;
    size_t k = i + n;
    if (k >= s.size() || !isSpace(s[k])) return false;
    while (k < s.size() && isSpace(s[k])) ++k;
    if (k >= s.size() || !isAsciiUpper(s[k])) return false;
    for (const char* abbr : {"p.", "pp.", "No.", "Fig."}) {
        const size_t a = std::char_traits<char>::length(abbr);
        if (i >= a && s.compare(i - a, a, abbr) == 0) {
            const size_t at = i - a;
            if (at == 0 || !(isAsciiAlpha(s[at - 1]) || isDigit(s[at - 1]) || s[at - 1] == '_')) return false;
        }
    }
    *len = n;
    return true;
}

std::string dropNoteDigits(const std::string& s) {
    std::string out;
    for (size_t i = 0; i < s.size();) {
        size_t n = 0;
        if (noteDigitAt(s, i, &n)) {
            i += n;
            continue;
        }
        out.push_back(s[i++]);
    }
    return out;
}

const char* const kNoteMarkBefore = "([A-Za-z0-9_.,;:!?%)\"]|\xE2\x80\x9D)";

bool hasFootnote(const std::string& text) {
    static const std::regex bracket(std::string(kNoteMarkBefore) + R"(\[\d{1,3}\])");
    static const std::regex superscript("\xC2\xB9|\xC2\xB2|\xC2\xB3|\xE2\x81\xB4|\xE2\x81\xB5|\xE2\x81\xB6|\xE2\x81\xB7|\xE2\x81\xB8|\xE2\x81\xB9");
    for (const std::string& line : lines(text)) {
        if (std::regex_search(line, bracket) || std::regex_search(line, superscript)) return true;
        // ^[*†‡]\s?\S
        size_t mark = 0;
        if (!line.empty() && line[0] == '*') mark = 1;
        else if (line.compare(0, 3, "\xE2\x80\xA0") == 0 || line.compare(0, 3, "\xE2\x80\xA1") == 0) mark = 3;
        if (mark) {
            size_t k = mark;
            if (k < line.size() && isSpace(line[k])) ++k;
            if (k < line.size() && !isSpace(line[k])) return true;
        }
    }
    // Over the whole text: a note number can end a line, with the next sentence on the next one.
    for (size_t i = 0; i < text.size(); ++i) {
        size_t n = 0;
        if (noteDigitAt(text, i, &n)) return true;
    }
    return false;
}

bool anyLine(const std::string& text, const std::regex& re) {
    for (const std::string& line : lines(text)) {
        if (std::regex_search(line, re)) return true;
    }
    return false;
}

// ^\s*<word>\s+\d at the start of some line.
// The spaces after the word may run onto the next line, as `\s+` does in gaiapy.
bool lineOpensWith(const std::string& text, const std::vector<std::string>& openers) {
    for (size_t start = 0; start < text.size();) {
        size_t at = start;
        while (at < text.size() && isSpace(text[at])) ++at;
        for (const std::string& w : openers) {
            if (text.compare(at, w.size(), w) != 0 || at + w.size() >= text.size() || !isSpace(text[at + w.size()])) continue;
            size_t k = at + w.size();
            while (k < text.size() && isSpace(text[k])) ++k;
            if (k < text.size() && isDigit(text[k])) return true;
        }
        const size_t nl = text.find('\n', start);
        if (nl == std::string::npos) break;
        start = nl + 1;
    }
    return false;
}

std::string joinAnd(const std::vector<std::string>& items) {
    if (items.size() <= 1) return items.empty() ? "" : items[0];
    std::string out;
    for (size_t i = 0; i + 1 < items.size(); ++i) out += (i ? ", " : "") + items[i];
    return out + " and " + items.back();
}

std::string canonicalNumber(const std::string& digits) {
    const size_t nz = digits.find_first_not_of('0');
    return nz == std::string::npos ? "0" : digits.substr(nz);
}

bool numericLess(const std::string& a, const std::string& b) {
    return a.size() != b.size() ? a.size() < b.size() : a < b;
}

struct NumericLess {
    bool operator()(const std::string& a, const std::string& b) const { return numericLess(a, b); }
};
using FigureSet = std::set<std::string, NumericLess>;

}  // namespace

std::vector<std::string> listeningReasons(const std::string& text) {
    std::vector<std::string> reasons;
    std::vector<std::string> ls;
    size_t pipeRows = 0;
    for (const std::string& line : lines(text)) {
        const std::string t = trim(line);
        ls.push_back(t);
        if (startsWith(t, "|") && std::count(t.begin(), t.end(), '|') >= 3) ++pipeRows;
    }
    const std::vector<bool> cells = cellLines(ls);
    if (tableRows(text) >= 2 || pipeRows >= 2 || std::find(cells.begin(), cells.end(), true) != cells.end() ||
        lineOpensWith(text, {"Table"})) {
        reasons.push_back("tables");
    }
    if (lineOpensWith(text, {"Figure", "Fig.", "Chart", "Exhibit"})) reasons.push_back("charts or figures");
    if (hasFootnote(text)) reasons.push_back("footnotes");
    static const std::regex url(R"(https?://\S|\bwww\.\S|\b[A-Za-z0-9_.+-]{1,64}@[A-Za-z0-9_-]{1,63}\.[A-Za-z0-9_.-]{1,63}\b)");
    if (anyLine(text, url)) reasons.push_back("web or email addresses");
    static const std::regex code(
        R"(\b(?=[A-Z0-9-]{0,40}[A-Z])(?=[A-Z0-9-]{0,40}\d)(?:[A-Z0-9]{1,20}(?:-[A-Z0-9]{1,20}){2,6}|[A-Z]{1,20}-[A-Z0-9]{0,17}\d{3}[A-Z0-9]{0,17})\b)");
    if (anyLine(text, code)) reasons.push_back("reference codes");
    return reasons;
}

std::pair<std::string, std::vector<std::string>> chooseForm(const std::string& text, const std::string& form) {
    if (form != "auto" && form != kAsWritten && form != kListening) {
        throw DictationError("form must be one of auto, as_written, listening; got '" + form + "'.");
    }
    std::vector<std::string> reasons = listeningReasons(text);
    if (form != "auto") return {form, reasons};
    return {reasons.empty() ? kAsWritten : kListening, reasons};
}

std::vector<std::pair<std::optional<int>, std::string>> splitPages(const std::string& text) {
    std::vector<std::pair<std::optional<int>, std::string>> pages;
    std::optional<int> number;
    std::string body;
    bool seenMarker = false;
    auto flush = [&]() {
        const std::string t = trim(body);
        if (seenMarker || !t.empty()) pages.emplace_back(number, t);
        body.clear();
    };
    for (const std::string& line : lines(text)) {
        if (const auto n = pageMarker(line)) {
            flush();
            number = n;
            seenMarker = true;
            continue;
        }
        body += line;
        body += '\n';
    }
    flush();
    return pages;
}

std::pair<int, int> parsePageRange(const std::string& raw) {
    static const std::regex range(R"(\s*(\d{1,9})\s*(?:(?:-|\xE2\x80\x93)\s*(\d{1,9}))?\s*)");
    std::smatch m;
    if (raw.size() > 64 || !std::regex_match(raw, m, range)) {
        throw DictationError("pages must be one page or a range such as '3-10'; got '" + raw + "'.");
    }
    const int first = std::stoi(m[1].str());
    const int last = m[2].matched ? std::stoi(m[2].str()) : first;
    if (first < 1 || last < first) throw DictationError("pages must count up from 1, such as '3-10'; got '" + raw + "'.");
    return {first, last};
}

std::string selectPages(const std::string& text, const std::string& pages, const std::string& name) {
    const auto [first, last] = parsePageRange(pages);
    std::vector<std::pair<int, std::string>> numbered;
    for (auto& [n, body] : splitPages(text)) {
        if (n && *n) numbered.emplace_back(*n, body);
    }
    if (numbered.empty()) {
        throw DictationError(name + " has no page numbers to select from; leave pages empty to dictate all of it.");
    }
    const int total = numbered.back().first;
    if (first > total) {
        throw DictationError(name + " has " + std::to_string(total) + " pages; page " + std::to_string(first) +
                             " does not exist.");
    }
    std::string out;
    for (const auto& [n, body] : numbered) {
        if (n < first || n > last) continue;
        out += (out.empty() ? "" : "\n\n") + std::string("[Page ") + std::to_string(n) + "]\n" + body;
    }
    return out;
}

DictationError tooLongError(const std::string& text, const std::string& name) {
    const double hours = static_cast<double>(words(text).size()) / kWordsPerMinute / 60;
    std::optional<std::pair<int, int>> fits;
    size_t size = 0;
    for (const auto& [n, body] : splitPages(text)) {
        if (!n) continue;
        size += ("[Page " + std::to_string(*n) + "]\n" + body + "\n\n").size();
        if (size > kMaxChars) break;
        fits = fits ? std::make_pair(fits->first, *n) : std::make_pair(*n, *n);
    }
    const std::string how =
        fits ? "Dictate it in parts: pages='" + std::to_string(fits->first) + "-" + std::to_string(fits->second) +
                   "' fits in one, then continue from the next page. Tell the user it will be several files."
             : std::string("Ask the user which part they want, and dictate that part from its own file.");
    char h[32];
    std::snprintf(h, sizeof(h), "%.1f", hours);
    return DictationError(name + " is about " + h + " hours of audio, longer than one dictation makes. " + how);
}

std::vector<Block> plainBlocks(const std::string& text) {
    std::vector<std::string> ls;
    for (const auto& [number, body] : splitPages(text)) {
        std::vector<std::string> page;
        for (const std::string& line : lines(trim(body))) page.push_back(trim(line));
        // A page number sits at the top or bottom edge. A bare number there that is not this
        // page's own, next to another figure, is a table cell.
        for (const bool bottom : {true, false}) {
            if (page.empty()) continue;
            const size_t edge = bottom ? page.size() - 1 : 0;
            if (!pageNumberLine(page[edge])) continue;
            const std::string beside = page.size() > 1 ? page[bottom ? page.size() - 2 : 1] : "";
            const bool own = number && trim(page[edge]) == std::to_string(*number);
            if (own || !numberToken(withoutSpaces(beside))) page.erase(page.begin() + static_cast<long>(edge));
        }
        if (!ls.empty()) ls.emplace_back();
        for (const std::string& line : page) {
            if (startsWith(line, "[Sheet: ") && trim(line).back() == ']' && trim(line).size() > 9) {
                const std::string t = trim(line);
                ls.insert(ls.end(), {"", "Sheet: " + t.substr(8, t.size() - 9) + ".", ""});
            } else {
                ls.push_back(withoutBullet(line));
            }
        }
    }
    const std::vector<bool> cells = cellLines(ls);
    std::vector<Block> blocks;
    std::string current;
    std::vector<std::string> row;
    auto flush = [&]() {
        if (!row.empty()) {
            std::string joined;
            for (const std::string& c : row) joined += (joined.empty() ? "" : ", ") + c;
            blocks.push_back({joined + ".", false});
            row.clear();
        }
        if (!trim(current).empty()) blocks.push_back({trim(current), false});
        current.clear();
    };
    for (size_t i = 0; i < ls.size(); ++i) {
        const std::string& line = ls[i];
        if (line.empty()) {
            // A blank line ends a paragraph only where the sentence ended too.
            if (current.empty() || sentenceEnd(current)) flush();
            continue;
        }
        if (cells[i]) {
            if (row.empty()) flush();
            row.push_back(line);
            continue;
        }
        if (!row.empty()) flush();
        std::string following;
        for (size_t k = i + 1; k < ls.size(); ++k) {
            if (!ls[k].empty()) {
                following = ls[k];
                break;
            }
        }
        if ((current.empty() || sentenceEnd(current)) && isShort(line) && startsUpperOrDigit(line) &&
            (following.empty() || startsUpperOrDigit(following))) {
            flush();
            blocks.push_back({line, true});
            continue;
        }
        const bool hyphenated = current.size() >= 2 && current.back() == '-' && isLowerCp(firstCodePoint(line)) &&
                                isLetterCp(lastCodePointBefore(current, current.size() - 1));
        current = hyphenated ? current.substr(0, current.size() - 1) + line : trim(current + " " + line);
    }
    flush();
    return blocks;
}

std::vector<Block> markdownBlocks(const std::string& text) {
    std::vector<Block> blocks;
    std::vector<std::string> current;
    auto flush = [&]() {
        if (current.empty()) return;
        std::string joined;
        for (const std::string& c : current) joined += (joined.empty() ? "" : " ") + c;
        blocks.push_back({joined, false});
        current.clear();
    };
    for (const std::string& raw : lines(text)) {
        const std::string t = trim(raw);
        // ^\s*(?:[-*_]\s*){3,}$
        const bool rule = !t.empty() && std::count_if(t.begin(), t.end(), [](char c) { return c == '-' || c == '*' || c == '_'; }) >= 3 &&
                          std::all_of(t.begin(), t.end(), [](char c) { return c == '-' || c == '*' || c == '_' || isSpace(c); });
        if (t.empty() || rule) {
            flush();
            continue;
        }
        // ^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$
        const size_t lead = raw.find_first_not_of(" \t");
        size_t hashes = 0;
        while (lead + hashes < raw.size() && raw[lead + hashes] == '#') ++hashes;
        if (lead <= 3 && hashes >= 1 && hashes <= 6 && lead + hashes < raw.size() && isSpace(raw[lead + hashes])) {
            flush();
            std::string title = trim(raw.substr(lead + hashes));
            while (!title.empty() && title.back() == '#') title.pop_back();
            title = plainMarkdown(trim(title));
            if (!title.empty()) blocks.push_back({title, true});
            continue;
        }
        // ^\s*(?:[-*+•]|\d{1,3}[.)])\s+
        size_t k = raw.find_first_not_of(" \t");
        size_t after = std::string::npos;
        if (raw[k] == '-' || raw[k] == '*' || raw[k] == '+') after = k + 1;
        else if (raw.compare(k, 3, "\xE2\x80\xA2") == 0) after = k + 3;
        else {
            size_t d = 0;
            while (k + d < raw.size() && isDigit(raw[k + d])) ++d;
            if (d >= 1 && d <= 3 && k + d < raw.size() && (raw[k + d] == '.' || raw[k + d] == ')')) after = k + d + 1;
        }
        if (after != std::string::npos && after < raw.size() && isSpace(raw[after])) {
            flush();
            const std::string item = plainMarkdown(raw.substr(after));
            if (!item.empty()) blocks.push_back({item, false});
            continue;
        }
        const std::string line = plainMarkdown(raw);
        if (!line.empty()) current.push_back(line);
    }
    flush();
    return blocks;
}

std::string speakable(const std::string& input) {
    using Fn = std::function<std::string(const std::smatch&)>;
    const auto literal = [](const std::string& s) { return Fn([s](const std::smatch&) { return s; }); };
    const auto keep1 = [](const std::string& s) { return Fn([s](const std::smatch& m) { return m[1].str() + s; }); };
    const auto spaced = [](const std::string& d) {
        std::string out;
        for (char c : d) out += (out.empty() ? "" : " ") + std::string(1, c);
        return out;
    };
    static const std::map<std::string, std::string> kMonths = {
        {"Jan", "January"}, {"Feb", "February"}, {"Mar", "March"},     {"Apr", "April"},
        {"Jun", "June"},    {"Jul", "July"},     {"Aug", "August"},    {"Sep", "September"},
        {"Sept", "September"}, {"Oct", "October"}, {"Nov", "November"}, {"Dec", "December"}};
    static const std::map<std::string, std::string> kFractions = {
        {"1/2", "one half"}, {"1/3", "one third"}, {"2/3", "two thirds"}, {"1/4", "one quarter"}, {"3/4", "three quarters"}};
    const std::string magnitude = "(thousand|million|billion|trillion)";
    const auto money = [](const std::smatch& m) {
        const std::string whole = m[1].str(), cents = m[2].str();
        if (cents == "00") return whole + " dollars";
        const size_t nz = cents.find_first_not_of('0');
        return whole + " dollars and " + (nz == std::string::npos ? "0" : cents.substr(nz)) + " cents";
    };
    // Each rule fixes one thing the Kokoro voice was heard to misread; order matters.
    static const std::vector<std::pair<std::regex, Fn>> kRules = {
        {std::regex(R"(\bpp\.\s{0,20}(?=\d))"), literal("pages ")},
        {std::regex(R"(\bp\.\s{0,20}(?=\d))"), literal("page ")},
        {std::regex(R"(\bNo\.\s{0,20}(?=\d))"), literal("number ")},
        {std::regex(R"(\bFig\.\s{0,20}(?=\d))"), literal("Figure ")},
        {std::regex(std::string(kNoteMarkBefore) + R"(\[\d{1,3}\])"), keep1("")},
        // One mark at a time: a repeated group recurses per repetition and a long run would overflow the stack.
        {std::regex("\xC2\xB9|\xC2\xB2|\xC2\xB3|\xE2\x81\xB4|\xE2\x81\xB5|\xE2\x81\xB6|\xE2\x81\xB7|\xE2\x81\xB8|\xE2\x81\xB9|\xE2\x81\xB0"), literal("")},
        {std::regex(R"(\bhttps?://(?=\S))"), literal("")},
        {std::regex(R"(\be\.g\.,?)", std::regex::icase), literal("for example,")},
        {std::regex(R"(\bi\.e\.,?)", std::regex::icase), literal("that is,")},
        {std::regex(R"(\bvs\.?(?=\s))"), literal("versus")},
        {std::regex(R"((^|[^A-Za-z0-9_&])#(?=\d))"), keep1("number ")},
        {std::regex(R"((\s)&(?=\s))"), keep1("and")},
        {std::regex(R"(\b(Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.?(?=\s{1,20}\d))"),
         Fn([](const std::smatch& m) { return kMonths.at(m[1].str()); })},
        {std::regex(R"(\$(\d[\d,]{0,30})\.(\d{1,30})\s{0,20})" + magnitude + R"(\b)", std::regex::icase),
         Fn([spaced](const std::smatch& m) { return m[1].str() + " point " + spaced(m[2].str()) + " " + m[3].str() + " dollars"; })},
        {std::regex(R"(\$(\d[\d,]{0,30})\s{0,20})" + magnitude + R"(\b)", std::regex::icase),
         Fn([](const std::smatch& m) { return m[1].str() + " " + m[2].str() + " dollars"; })},
        {std::regex(R"(\$(\d[\d,]{0,30})\.(\d{2})(?![\d.]{0,20}\d))"), Fn(money)},
        {std::regex(R"(\$(\d[\d,]{0,30})\.(\d{1,30})(?![\d.]{0,20}\d))"),
         Fn([spaced](const std::smatch& m) { return m[1].str() + " point " + spaced(m[2].str()) + " dollars"; })},
        {std::regex(R"(\bv(?=\d{1,20}\.\d))"), literal("version ")},
        {std::regex(R"((\d)x\b)"), keep1(" times")},
        {std::regex("(\\d)\\s{1,20}(?:x|\xC3\x97)\\s{1,20}(?=\\d)"), keep1(" times ")},
        {std::regex(R"(~(?=\d))"), literal("about ")},
        // Dotted numbers with several parts (versions, sections, IP addresses), not dates.
        {std::regex(R"((^|[^\d.])(?!\d{1,2}\.\d{1,2}\.\d{4}\b)(\d{1,10}(?:\.\d{1,10}){2,8})(?![\d.]{0,20}\d))"),
         Fn([](const std::smatch& m) {
             std::string n = m[2].str();
             const bool four = std::count(n.begin(), n.end(), '.') == 3;
             std::string out;
             for (char c : n) out += c == '.' ? (four ? " dot " : " point ") : std::string(1, c);
             return m[1].str() + out;
         })},
        {std::regex(R"((^|[^\d.])(\d[\d,]{0,30})\.(\d{1,30})(?![\d.]{0,20}\d))"),
         Fn([spaced](const std::smatch& m) { return m[1].str() + m[2].str() + " point " + spaced(m[3].str()); })},
        {std::regex(R"((^|[^\d/])(1/2|1/3|2/3|1/4|3/4)(?![\d/]))"),
         Fn([](const std::smatch& m) { return m[1].str() + kFractions.at(m[2].str()); })},
        {std::regex("(\\d)\\s?(?:\xE2\x80\x93|\xE2\x80\x94)\\s?(?=\\d)"), keep1(" to ")},
    };
    std::string text = input;
    for (size_t r = 0; r < kRules.size(); ++r) {
        text = replaceEach(text, kRules[r].first, kRules[r].second);
        if (r == 5) text = dropNoteDigits(text);  // the superscript-digit rule sits after the superscripts
    }
    std::string out;
    for (size_t i = 0; i < text.size(); ++i) {
        const bool blank = text[i] == ' ' || text[i] == '\t';
        if (blank && i + 1 < text.size() && (text[i + 1] == ' ' || text[i + 1] == '\t')) {
            size_t k = i;
            while (k < text.size() && (text[k] == ' ' || text[k] == '\t')) ++k;
            out.push_back(' ');
            i = k - 1;
            continue;
        }
        out.push_back(text[i]);
    }
    return trim(out);
}

std::vector<std::string> speechPieces(const std::vector<Block>& blocks, size_t limit) {
    std::vector<std::string> pieces;
    std::string current;
    auto flush = [&]() {
        if (!current.empty()) pieces.push_back(current);
        current.clear();
    };
    for (const Block& block : blocks) {
        const std::string text = speakable(block.text);
        if (text.empty()) continue;
        if (block.heading) {
            flush();
            current = sentenceEnd(text) ? text : text + ".";
            continue;
        }
        for (const std::string& part : speech::splitText(text, limit)) {
            if (!current.empty() && current.size() + part.size() + 1 > limit) flush();
            current = trim(current + " " + part);
        }
    }
    flush();
    return pieces;
}

double spokenMinutes(const std::vector<std::string>& pieces) {
    size_t n = 0;
    for (const std::string& p : pieces) n += words(p).size();
    return static_cast<double>(n) / kWordsPerMinute;
}

const std::string& listeningSystemPrompt() {
    static const std::string kPrompt =
        "You turn part of a written document into a script that a text-to-speech voice will read aloud. The listener "
        "cannot see the page.\n\n"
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
        "- Reference codes and part numbers: keep them, with the letters and digits spaced so each is said (\"Q X, 4 "
        "4 7 1, B\").\n"
        "- Lists: turn bullets into sentences.\n"
        "- Page headers, footers and page numbers: leave out.\n\n"
        "Write numbers so a voice says them clearly:\n"
        "- Quantities in digits with the unit in words: \"15 minutes\", \"18 percent\", \"8,400 dollars\", \"72 "
        "degrees\".\n"
        "- Decimals as \"3 point 5\". Money with cents as \"237 dollars and 50 cents\". Simple fractions in words: "
        "\"one half\".\n"
        "- Ranges as \"10 to 12\". Times as \"6:30 in the morning\". Dates in full: \"August 4, 2026\".\n"
        "- Spell out abbreviations: \"for example\", \"page 14\", \"number 4\", \"versus\", full month names, \"third "
        "quarter\" for Q3.\n\n"
        "Output only the script, as plain paragraphs. Put each section heading on its own line starting with \"## \". "
        "Use no other formatting, no bullet points, and no remarks about what you changed.";
    return kPrompt;
}

std::vector<std::string> rewriteParts(const std::string& text, size_t limit) {
    std::vector<std::string> units;
    auto pages = splitPages(text);
    if (pages.empty()) pages.emplace_back(std::nullopt, trim(text));
    for (auto& [n, body] : pages) {
        (void)n;
        while (body.size() > limit) {
            size_t cut = std::string::npos;
            for (const char sep : {'\n', ' '}) {
                const size_t at = body.rfind(sep, limit - 1);
                if (at != std::string::npos && at >= limit / 2 && at > 0) {
                    cut = at;
                    break;
                }
            }
            if (cut == std::string::npos) {
                cut = limit;
                while (cut > 0 && (static_cast<unsigned char>(body[cut]) & 0xC0) == 0x80) --cut;
                if (cut == 0) cut = limit;
            }
            units.push_back(trim(body.substr(0, cut)));
            body = trim(body.substr(cut));
        }
        if (!body.empty()) units.push_back(body);
    }
    std::vector<std::string> parts;
    std::string current;
    for (const std::string& unit : units) {
        if (!current.empty() && current.size() + unit.size() + 2 > limit) {
            parts.push_back(current);
            current = unit;
        } else {
            current = trim(current + "\n\n" + unit);
        }
    }
    if (!current.empty()) parts.push_back(current);
    return parts;
}

std::string rewritePrompt(const std::string& part, size_t index, size_t total, const std::string& title,
                          const std::string& tail) {
    const std::string where = total == 1 ? "This is the whole document, \"" + title + "\"."
                                         : "This is part " + std::to_string(index) + " of " + std::to_string(total) +
                                               " of the document \"" + title + "\".";
    const std::string opening =
        index == 1 ? std::string("Open with one sentence saying what this document is, then begin.")
                   : "The script so far ends with the lines below. Continue straight on from them: no greeting, no "
                     "recap, and do not repeat them. If the text carries on a section the script has already headed, "
                     "do not write its heading again.\n\n--- script so far ends ---\n" +
                         tail + "\n--- end ---";
    return where + " " + opening + "\n\n--- document text ---\n" + part + "\n--- end of text ---";
}

std::vector<std::string> figures(const std::string& input) {
    static const std::map<std::string, uint64_t> kWords = [] {
        std::map<std::string, uint64_t> m;
        const char* units[] = {"zero",    "one",     "two",       "three",    "four",     "five",    "six",
                               "seven",   "eight",   "nine",      "ten",      "eleven",   "twelve",  "thirteen",
                               "fourteen", "fifteen", "sixteen",  "seventeen", "eighteen", "nineteen"};
        for (uint64_t i = 0; i < 20; ++i) m[units[i]] = i;
        const char* tens[] = {"twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"};
        for (uint64_t i = 0; i < 8; ++i) m[tens[i]] = (i + 2) * 10;
        for (const auto& [w, v] : std::map<std::string, uint64_t>{
                 {"first", 1}, {"second", 2}, {"third", 3}, {"fifth", 5}, {"eighth", 8}, {"ninth", 9}, {"twelfth", 12}}) {
            m[w] = v;
        }
        return m;
    }();
    static const std::map<std::string, uint64_t> kScales = {
        {"thousand", 1000ULL}, {"million", 1000000ULL}, {"billion", 1000000000ULL}};
    constexpr uint64_t kCap = std::numeric_limits<uint64_t>::max() / 1000000000ULL;

    std::string text;
    for (const std::string& line : lines(input)) {
        if (!pageMarker(line)) text += line + "\n";
    }
    std::vector<std::string> found;
    uint64_t total = 0, current = 0;
    bool counting = false;
    auto close = [&]() {
        if (counting) found.push_back(std::to_string(total + current));
        total = current = 0;
        counting = false;
    };
    for (size_t i = 0; i < text.size();) {
        const char c = text[i];
        if (isSpace(c) || c == '-') {
            ++i;
            continue;
        }
        if (isDigit(c)) {
            size_t n = 1;
            while (n <= 30 && i + n < text.size() && (isDigit(text[i + n]) || text[i + n] == ',')) ++n;
            std::string digits;
            for (size_t k = i; k < i + n; ++k) {
                if (text[k] != ',') digits.push_back(text[k]);
            }
            close();
            found.push_back(canonicalNumber(digits));
            i += n;
            continue;
        }
        if (isAsciiAlpha(c)) {
            size_t n = 0;
            while (i + n < text.size() && isAsciiAlpha(text[i + n])) ++n;
            const std::string word = detail::lowerAscii(text.substr(i, n));
            i += n;
            const auto w = kWords.find(word);
            if (w != kWords.end()) {
                const uint64_t value = w->second;
                // A year said in pairs: "twenty twenty-six" is 2026.
                if (counting && !total && (current == 19 || current == 20) && value >= 10) {
                    current = current * 100 + value;
                    continue;
                }
                // "twenty" then "two" is 22; "two" then "twenty" is two numbers.
                if (counting && ((value >= 10 && current % 100) || (current % 10 && value < 10))) close();
                current += value;
                counting = true;
            } else if (word == "hundred" && counting && current) {
                if (current > kCap) close();
                else current *= 100;
            } else if (kScales.count(word) && counting && current) {
                if (current > kCap || total > std::numeric_limits<uint64_t>::max() / 2) close();
                else {
                    total += current * kScales.at(word);
                    current = 0;
                }
            } else if (word != "and" || !counting) {
                close();
            }
            continue;
        }
        close();  // punctuation, or any byte of another script
        ++i;
    }
    close();
    return found;
}

namespace {

bool sameFigure(const std::string& scriptFigure, const FigureSet& source) {
    if (source.count(scriptFigure)) return true;
    for (const std::string& digits : source) {
        if (startsWith(scriptFigure, digits) &&
            scriptFigure.find_first_not_of('0', digits.size()) == std::string::npos) {
            return true;
        }
        if (digits.size() == 2 && (scriptFigure == "19" + digits || scriptFigure == "20" + digits)) return true;
    }
    return false;
}

FigureSet checkedFigures(const std::string& text) {
    FigureSet out;
    for (const std::string& f : figures(text)) {
        if (f.size() >= 2) out.insert(f);  // below 10: list marks and section numbers as often as facts
    }
    return out;
}

std::string listFigures(const std::vector<std::string>& ns, size_t most = 0) {
    std::string out;
    for (size_t i = 0; i < ns.size() && (!most || i < most); ++i) out += (i ? ", " : "") + withCommas(ns[i]);
    return out;
}

}  // namespace

std::string withCommas(const std::string& digits) {
    std::string out;
    const size_t n = digits.size();
    for (size_t i = 0; i < n; ++i) {
        if (i && (n - i) % 3 == 0) out.push_back(',');
        out.push_back(digits[i]);
    }
    return out;
}

std::pair<std::vector<std::string>, std::vector<std::string>> figureDifferences(const std::string& source,
                                                                                const std::string& script) {
    const FigureSet sourceFigures = checkedFigures(source);
    const FigureSet scriptFigures = checkedFigures(script);
    std::vector<std::string> invented;
    for (const std::string& n : scriptFigures) {
        if (!sameFigure(n, sourceFigures)) invented.push_back(n);
    }
    std::string covered;
    for (const std::string& f : figures(script)) covered += f;
    std::set<std::string> ownPages;
    for (const auto& [n, body] : splitPages(source)) {
        (void)body;
        if (n) ownPages.insert(std::to_string(*n));
    }
    std::vector<std::string> missing;
    for (const std::string& n : sourceFigures) {
        if (scriptFigures.count(n) || ownPages.count(n)) continue;
        if (covered.find(n) == std::string::npos) missing.push_back(n);
    }
    return {invented, missing};
}

std::string rewriteForListening(const std::string& text, const std::string& title,
                                const std::function<std::string(const std::string&, const std::string&)>& ask,
                                const std::function<void(size_t, size_t)>& onPart, std::vector<std::string>* leftOut,
                                size_t limit) {
    const std::vector<std::string> parts = rewriteParts(text, limit);
    if (parts.empty()) throw DictationError(title + " has no text to rewrite.");
    std::vector<std::string> script;
    const std::string of = " of " + std::to_string(parts.size());
    for (size_t index = 1; index <= parts.size(); ++index) {
        const std::string& part = parts[index - 1];
        if (onPart) onPart(index, parts.size());
        std::string sofar;
        for (const std::string& s : script) sofar += (sofar.empty() ? "" : "\n\n") + s;
        std::vector<std::string> tailLines = lines(sofar);
        std::string tail;
        for (size_t k = tailLines.size() > 6 ? tailLines.size() - 6 : 0; k < tailLines.size(); ++k) {
            tail += (tail.empty() ? "" : "\n") + tailLines[k];
        }
        const std::string prompt = rewritePrompt(part, index, parts.size(), title, tail);
        std::string reply = trim(ask(listeningSystemPrompt(), prompt));
        auto diff = reply.empty() ? decltype(figureDifferences("", "")){} : figureDifferences(part, reply);
        if (!diff.first.empty() || !diff.second.empty()) {
            std::vector<std::string> said;
            if (!diff.first.empty()) said.push_back("it states " + listFigures(diff.first) + ", which the document does not");
            if (!diff.second.empty()) said.push_back("it leaves out " + listFigures(diff.second) + " from the document");
            std::string joined;
            for (const std::string& s : said) joined += (joined.empty() ? "" : "; and ") + s;
            const std::string again = prompt + "\n\nYour last script got numbers wrong: " + joined +
                                      ". Write the script for this part again, copying every number from the "
                                      "document digit for digit.";
            reply = trim(ask(listeningSystemPrompt(), again));
            diff = reply.empty() ? decltype(diff){} : figureDifferences(part, reply);
        }
        if (reply.empty()) {
            throw DictationError("The model returned nothing for part " + std::to_string(index) + of + " of " + title +
                                 ", so the listening script would have a gap. Try again, or dictate it as written.");
        }
        if (!diff.first.empty()) {
            throw DictationError("The listening script for part " + std::to_string(index) + of + " of " + title +
                                 " states " + listFigures(diff.first) +
                                 ", which the document does not, and a second attempt did not fix it. Nothing was "
                                 "recorded. Dictate it as written, which keeps the document's own figures, or use a "
                                 "larger chat model for the rewrite.");
        }
        if (leftOut) leftOut->insert(leftOut->end(), diff.second.begin(), diff.second.end());
        script.push_back(reply);
    }
    std::string out;
    for (const std::string& s : script) out += (out.empty() ? "" : "\n\n") + s;
    return out + "\n";
}

}  // namespace gaia::dictation
