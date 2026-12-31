// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/secrets.h"

#include "path_utils.h"
#include "windows_name.h"
#include "text_util.h"

#include <map>
#include <algorithm>
#include <array>
#include <cctype>
#include <cstring>
#include <filesystem>
#include <regex>
#include <set>
#include <string_view>
#include <vector>

namespace gaia {

namespace {

// `[-–—]` from the Python patterns, spelled in UTF-8 bytes.
#define GAIA_SEP "(?:is|was|to|:|=|-|\xE2\x80\x93|\xE2\x80\x94)"
// Stands in for Python's (?<![\w-]): a token prefix glued to a word or a `-` is part of a name.
#define GAIA_NOT_IN_NAME "(?:^|[^A-Za-z0-9_-])"
// "is in the vault", "is not set": a place or a state follows, not a value.
#define GAIA_NO_VALUE R"((?!\s+(?:in|on|at|with|not|stored|kept|saved|the|a|an)[.,;!?]?(?:\s|$)))"
// ñ, ł and é in either case: icase folds ASCII only.
#define GAIA_N "(?:\xC3\xB1|\xC3\x91|n)"
#define GAIA_L "(?:\xC5\x82|\xC5\x81|l)"
#define GAIA_E "(?:\xC3\xA9|\xC3\x89)(?![A-Za-z0-9_])"

struct Pattern {
    std::regex re;
    bool notAfterGpio;  // Python's (?<!gpio ) lookbehind, which std::regex lacks
    std::size_t group;  // the capture the secret starts at; 0 = the whole match
    bool notInPath;     // a file or folder name can have this shape too
};

struct PatternSource {
    const char* re;
    bool notAfterGpio;
    std::size_t group = 0;
    bool caseSensitive = false;
    bool notInPath = false;
};

const std::vector<Pattern>& credentialPatterns() {
    static const std::vector<Pattern> patterns = [] {
        const auto flags = std::regex::ECMAScript | std::regex::icase | std::regex::optimize;
        const auto casedFlags = std::regex::ECMAScript | std::regex::optimize;
        const std::vector<PatternSource> sources = {
            {GAIA_NOT_IN_NAME R"((sk-ant-[a-zA-Z0-9_-]{10,}))", false, 1},
            {GAIA_NOT_IN_NAME R"((sk-[a-zA-Z0-9_-]{20,}))", false, 1},
            {GAIA_NOT_IN_NAME R"((gh[pousr]_[a-zA-Z0-9]{20,}))", false, 1},
            {GAIA_NOT_IN_NAME R"((github_pat_[a-zA-Z0-9_]{20,}))", false, 1},
            {GAIA_NOT_IN_NAME R"((AKIA[0-9A-Z]{16}\b))", false, 1},
            {GAIA_NOT_IN_NAME R"((AIza[0-9A-Za-z_-]{20,}))", false, 1},
            {GAIA_NOT_IN_NAME R"((xox[baprs]-[a-zA-Z0-9-]{10,}))", false, 1},
            {GAIA_NOT_IN_NAME R"((glpat-[a-zA-Z0-9_-]{20,}))", false, 1},
            {R"(\bBearer\s+[a-zA-Z0-9._-]{20,})", false},
            // Group 1 stands in for a lookbehind: `_` may precede the word (DB_PASSWORD), a letter may not.
            {R"((?:^|[^A-Za-z0-9])((?:password|passphrase|api[_ -]?key|secret(?:[_ -]?(?:access[_ -]?)?key)?|access[_ -]?token|auth[_ -]?token|credential)s?\b\s*(?:is)" GAIA_NO_VALUE
             R"(|:|=)\s*\S+))",
             false, 1},
            // The same in other languages or with an aside: "contraseña es X", "password, by the way, is X".
            {R"((?:^|[^A-Za-z0-9])((?:password|passphrase|passcode|contrase)" GAIA_N
             R"(a|passwort|kennwort|mot de passe|senha|wachtwoord|has)" GAIA_L
             R"(o|api[_ -]?key|secret|access[_ -]?token|auth[_ -]?token|credential)s?\b(?:\s*,[^,\n]{1,40},)?\s*(?:(?:is|was)\b)" GAIA_NO_VALUE
             R"(|(?:es|era|ist|war|est|e|jest)\b|)" GAIA_E R"(|[:=])\s*\S+))",
             false, 1},
            // Short forms need a value shaped like one: "pw is hunter2", never "pwd is /home/me".
            {R"(\b(?:pw|pwd)\b\s*(?:(?:is|es|era|ist|war|est|e|jest|was)\b|)" GAIA_E
             R"(|[:=])\s*(?![/~])(?=\S*[0-9!@#$%^&*])\S{4,})",
             false},
            // A password word right before a value with a letter and a digit or symbol: "password hunter2".
            {R"(\b(?:password|passphrase|passcode|pw|pwd|contrase)" GAIA_N
             R"(a|passwort|kennwort|senha|wachtwoord)\b\s+(?![/~])(?=\S*[A-Za-z])(?=\S*[0-9!@#$%^&*])\S{4,})",
             false},
            // An environment-style name with a value that is not a number, a boolean or a short setting.
            {R"((?:^|[^A-Za-z0-9_])((?:[A-Z0-9]+_)*(?:TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIALS?|(?:API|ACCESS|PRIVATE|SECRET)_KEY))"
             R"((?:[ \t]*[=:][ \t]*(?!(?:[0-9]+|[Tt]rue|TRUE|[Ff]alse|FALSE)[,;]?(?:\s|$))\S+|)"
             R"((?:_[A-Z0-9]+)+[ \t]*[=:][ \t]*(?!(?:[0-9]+|[Tt]rue|TRUE|[Ff]alse|FALSE)[,;]?(?:\s|$))\S{8,})))",
             false, 1, true},
            {R"(\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})", false},
            // A file extension right after it (sales_2024_report.pdf) marks a filename.
            {R"(\b[A-Z][A-Z0-9]{2,}[-_][0-9]{2,}[-_][A-Z][A-Z0-9]{2,}\b(?!\.[A-Za-z0-9]{1,5}\b))", false, 0, false, true},
            {R"(\bpin(?:'s)?(?:\s+number)?\s+(?:for|on|at|of)(?:\s+\w+){1,8}?\s*)" GAIA_SEP
             R"(\s*\d{3,8}\b)",
             false},
            {R"(\bpin(?:'s)?(?:\s+number)?\s+(?:for|on|at|of)(?!\s+page\b)(?:\s+\w+){1,8}?\s+\d{3,8}\b)",
             false},
            {R"(\bpin\s+code\s*(?:)" GAIA_SEP R"(\s*)?\d{3,8}\b)", false},
            {R"(\bpin\s+code\s+(?:for|on|at|of)(?:\s+\w+){1,8}?\s{0,3})" GAIA_SEP
             R"(\s{0,3}\d{3,8}\b)",
             false},
            {R"(\bpin\s+code\s+(?:for|on|at|of)(?!\s+page\b)(?:\s+\w+){1,8}?\s+\d{3,8}\b)", false},
            {R"(\bpin(?:'s)?(?!\s+code\b)(?:\s+number)?\s*)" GAIA_SEP R"(\s*\d{3,8}\b)", true},
            {R"(\bpin(?:'s)?(?!\s+(?:code|on|at|for)\b)(?:\s+number)?\s+\d{3,8}\b)", true},
            {R"(\bpin\s{0,3}(?:#|:|=|\()\s{0,3}\d{3,8}\b\s{0,3}\)?)", false},
            {R"(\b\d{3,8}\s+is\s+(?:(?:my|your|their|the)\s+|user(?:'s)?\s+)?pin\b)", false},
            {R"(\b(?:passcode|pass code|cvv2?|cvc|security code)(?:'s)?\b(?:\s{1,3}(?:number|code)\b)?(?:\s{1,3}(?:for|on|at|of)(?:\s{1,3}\w+){1,3}?)?(?:\s{0,3})" GAIA_SEP
             R"()?\s{0,3}\d{3,8}\b)",
             false},
            {R"(\b\d{3}-\d{2}-\d{4}\b)", false},
            {R"(\b(?:ssn|social security(?: number)?)\b(?:\s{0,3}(?:is|was|:|=))?\s{0,3}\d{3}[ -]?\d{2}[ -]?\d{4}\b)",
             false},
        };
        std::vector<Pattern> out;
        out.reserve(sources.size());
        for (const auto& s : sources) {
            out.push_back({std::regex(s.re, s.caseSensitive ? casedFlags : flags), s.notAfterGpio, s.group, s.notInPath});
        }
        return out;
    }();
    return patterns;
}

#undef GAIA_SEP
#undef GAIA_NOT_IN_NAME
#undef GAIA_NO_VALUE
#undef GAIA_N
#undef GAIA_L
#undef GAIA_E

bool precededByGpio(const std::string& text, std::size_t pos) {
    if (pos < 5) return false;
    std::string before = text.substr(pos - 5, 5);
    before = detail::lowerAscii(std::move(before));
    return before == "gpio ";
}

// Whether @p pos is in a folder name of a path: C:/x, /x, ./x, ../x or ~/x. Anything unclear is not.
bool insidePath(const std::string& text, std::size_t pos) {
    constexpr std::size_t kLongestPath = 1024;
    std::size_t start = pos, slashAt = std::string::npos;
    while (start > 0 && std::strchr(" \t\r\n\"'`()<>=", text[start - 1]) == nullptr) {
        --start;
        if (pos - start > kLongestPath) return false;
        const char c = text[start];
        if (slashAt == std::string::npos) {
            // "./notes.txt-3-CODE": only letters may lead up to it, so the name before is a folder's.
            if (c == '/' || c == '\\') slashAt = start;
            else if (std::isalpha(static_cast<unsigned char>(c)) == 0 && c != '-' && c != '_') return false;
        }
        // "./notes.txt:3:CODE": the path ended before the code. A drive's own colon is part of it.
        if (std::strchr(":,;|", c) != nullptr) {
            const bool drive = c == ':' && start > 0 && std::isalpha(static_cast<unsigned char>(text[start - 1])) != 0 &&
                               (start == 1 || std::strchr(" \t\r\n\"'`()<>=", text[start - 2]) != nullptr);
            if (!drive) return false;
        }
    }
    if (slashAt == std::string::npos) return false;
    // In JSON text "\nCODE" is a line break and a code, not a folder.
    if (text[slashAt] == '\\' && slashAt + 1 < text.size() && std::strchr("nrtu", text[slashAt + 1]) != nullptr) return false;
    const std::string word = text.substr(start, 4);
    const auto slash = [&word](std::size_t i) { return i < word.size() && (word[i] == '/' || word[i] == '\\'); };
    if (word.size() > 2 && std::isalpha(static_cast<unsigned char>(word[0])) != 0 && word[1] == ':') return slash(2);
    if (!word.empty() && word[0] == '~') return slash(1);
    return slash(std::min(word.find_first_not_of('.'), word.size())) && word.compare(0, 3, "...") != 0;
}

// Length in bytes of a card-number separator at @p i, or 0: '.', '-', a dash
// U+2010..U+2015, or whitespace other than a line break — ASCII, U+00A0,
// U+1680, U+2000..U+200A, U+202F, U+205F, U+3000.
std::size_t separatorAt(const std::string& s, std::size_t i) {
    const unsigned char c = static_cast<unsigned char>(s[i]);
    if (c == ' ' || c == '\t' || c == '\v' || c == '\f' || c == '.' || c == '-') return 1;
    const auto at = [&s, i](std::size_t k) {
        return i + k < s.size() ? static_cast<unsigned char>(s[i + k]) : 0;
    };
    if (c == 0xC2 && at(1) == 0xA0) return 2;
    if (c == 0xE1 && at(1) == 0x9A && at(2) == 0x80) return 3;
    if (c == 0xE2 && at(1) == 0x80) {
        const unsigned char d = at(2);
        if ((d >= 0x80 && d <= 0x8A) || (d >= 0x90 && d <= 0x95) || d == 0xAF) return 3;
    }
    if (c == 0xE2 && at(1) == 0x81 && at(2) == 0x9F) return 3;
    if (c == 0xE3 && at(1) == 0x80 && at(2) == 0x80) return 3;
    return 0;
}

bool isDigit(char c) { return c >= '0' && c <= '9'; }

const std::set<std::vector<int>>& cardGroupings() {
    static const std::set<std::vector<int>> groupings = [] {
        std::set<std::vector<int>> g;
        for (int k = 13; k <= 19; ++k) g.insert({k});
        for (const auto& v : std::vector<std::vector<int>>{
                 {4, 4, 4, 4}, {4, 4, 4, 4, 3}, {4, 4, 4, 3}, {4, 4, 5}, {4, 6, 5}, {4, 6, 4}, {6, 13}}) {
            g.insert(v);
        }
        return g;
    }();
    return groupings;
}

bool isGroupingPrefix(const std::vector<int>& groups) {
    for (const auto& g : cardGroupings()) {
        if (g.size() >= groups.size() && std::equal(groups.begin(), groups.end(), g.begin())) return true;
    }
    return false;
}

bool luhnOk(const std::string& digits) {
    int sum = 0;
    bool dbl = false;
    for (auto it = digits.rbegin(); it != digits.rend(); ++it) {
        int d = *it - '0';
        if (dbl) {
            d *= 2;
            if (d > 9) d -= 9;
        }
        sum += d;
        dbl = !dbl;
    }
    return sum % 10 == 0;
}

bool cardPrefixOk(const std::string& digits) {
    static const std::regex prefix(
        R"(4\d{12}(?:\d{3}){0,2}|(?:5[1-5]|2[2-7])\d{14}|3[47]\d{13}|6011\d{12,15}|64[4-9]\d{13,16}|(?:65|35|62)\d{14,17}|(?:30[0-5]|36|38)\d{11,16})",
        std::regex::ECMAScript | std::regex::optimize);
    return std::regex_match(digits, prefix);
}

void cardSpans(const std::string& text, std::vector<std::pair<std::size_t, std::size_t>>& spans) {
    std::size_t i = 0;
    while (i < text.size()) {
        if (!isDigit(text[i]) || (i > 0 && isDigit(text[i - 1]))) {
            ++i;
            continue;
        }
        // One run: digits joined by at most 8 separator bytes-worth of characters.
        std::vector<std::size_t> pos;
        std::size_t j = i;
        while (j < text.size() && isDigit(text[j])) {
            pos.push_back(j++);
            std::size_t k = j;
            int seps = 0;
            while (k < text.size() && seps < 8) {
                const std::size_t len = separatorAt(text, k);
                if (len == 0) break;
                k += len;
                ++seps;
            }
            if (k > j && k < text.size() && isDigit(text[k])) j = k;
        }
        const std::size_t runEnd = j;
        const std::size_t n = pos.size();
        if (n >= 13) {
            std::string digits;
            digits.reserve(n);
            for (auto p : pos) digits.push_back(text[p]);
            std::vector<std::size_t> edges{0};
            for (std::size_t k = 1; k < n; ++k) {
                if (pos[k] != pos[k - 1] + 1) edges.push_back(k);
            }
            edges.push_back(n);
            std::size_t resume = 0;
            for (std::size_t a = 0; a + 1 < edges.size(); ++a) {
                const std::size_t start = edges[a];
                if (start < resume) continue;
                std::vector<std::size_t> ends;
                std::vector<int> groups;
                for (std::size_t b = a + 1; b < edges.size(); ++b) {
                    groups.push_back(static_cast<int>(edges[b] - edges[b - 1]));
                    if (!isGroupingPrefix(groups)) break;
                    if (cardGroupings().count(groups)) ends.push_back(edges[b]);
                }
                for (auto e = ends.rbegin(); e != ends.rend(); ++e) {
                    const std::string window = digits.substr(start, *e - start);
                    if (luhnOk(window) && cardPrefixOk(window)) {
                        spans.emplace_back(pos[start], pos[*e - 1] + 1);
                        resume = *e;
                        break;
                    }
                }
            }
        }
        i = runEnd > i ? runEnd : i + 1;
    }
}

// A PEM private key, from its BEGIN line to its END line (or to the end of the text when cut short).
void privateKeySpans(const std::string& text, std::vector<std::pair<std::size_t, std::size_t>>& spans) {
    static const std::string begin = "-----BEGIN ";
    static const std::string tail = "PRIVATE KEY-----";
    std::size_t at = 0;
    while ((at = text.find(begin, at)) != std::string::npos) {
        const std::size_t dashes = text.find("-----", at + begin.size());
        if (dashes == std::string::npos) break;
        const std::size_t headEnd = dashes + 5;
        if (headEnd - at > 80 || headEnd - at < begin.size() + tail.size() ||
            text.compare(headEnd - tail.size(), tail.size(), tail) != 0) {
            at += begin.size();
            continue;
        }
        std::size_t end = text.size();
        const std::size_t footer = text.find("-----END ", headEnd);
        if (footer != std::string::npos) {
            const std::size_t close = text.find("-----", footer + 9);
            if (close != std::string::npos) end = close + 5;
        }
        spans.emplace_back(at, end);
        at = end;
    }
}

}  // namespace

std::vector<std::pair<std::size_t, std::size_t>> credentialSpans(const std::string& text) {
    std::vector<std::pair<std::size_t, std::size_t>> spans;
    if (text.empty()) return spans;
    cardSpans(text, spans);
    privateKeySpans(text, spans);

    // In bounded windows: std::regex backtracks recursively, and a credential
    // never needs more than a few hundred characters of context. A value may
    // sit on the line after its keyword, so windows cross line breaks.
    constexpr std::size_t kWindow = 4096;
    constexpr std::size_t kOverlap = 256;
    const auto at = [&text](std::size_t i) { return text.begin() + static_cast<std::string::difference_type>(i); };
    for (std::size_t w = 0; w < text.size(); w += kWindow - kOverlap) {
        const std::size_t wEnd = std::min(text.size(), w + kWindow);
        // Past the first window, `^` and `\b` judge the character before it.
        const auto flags = w > 0 ? std::regex_constants::match_prev_avail : std::regex_constants::match_default;
        for (const auto& p : credentialPatterns()) {
            for (std::sregex_iterator it(at(w), at(wEnd), p.re, flags), end; it != end; ++it) {
                const std::size_t s = w + static_cast<std::size_t>(it->position(p.group));
                if (p.notAfterGpio && precededByGpio(text, s)) continue;
                if (p.notInPath && insidePath(text, s)) continue;
                std::size_t e = w + static_cast<std::size_t>(it->position(0) + it->length(0));
                // A match cut by the window edge may run on: match it again from its own start.
                if (e == wEnd && wEnd < text.size()) {
                    const std::string rest = text.substr(s, std::min(text.size(), s + kWindow) - s);
                    std::smatch full;
                    if (std::regex_search(rest, full, p.re, std::regex_constants::match_continuous)) {
                        e = std::max(e, s + static_cast<std::size_t>(full.length(0)));
                    }
                }
                spans.emplace_back(s, e);
            }
        }
        if (wEnd == text.size()) break;
    }

    if (spans.empty()) return spans;
    std::sort(spans.begin(), spans.end());
    std::vector<std::pair<std::size_t, std::size_t>> merged{spans.front()};
    for (std::size_t k = 1; k < spans.size(); ++k) {
        if (spans[k].first <= merged.back().second) {
            merged.back().second = std::max(merged.back().second, spans[k].second);
        } else {
            merged.push_back(spans[k]);
        }
    }
    return merged;
}

bool looksLikeCredential(const std::string& text) { return !credentialSpans(text).empty(); }

std::string maskCredentials(const std::string& text) {
    const auto spans = credentialSpans(text);
    if (spans.empty()) return text;
    std::string out;
    out.reserve(text.size());
    std::size_t cursor = 0;
    for (const auto& [s, e] : spans) {
        out.append(text, cursor, s - cursor);
        out += "[secret removed]";
        cursor = e;
    }
    out.append(text, cursor, std::string::npos);
    return out;
}

namespace {

// The curly quotes Python's value pattern stops at, in UTF-8.
const char* const kCurlyQuotes[] = {"\xE2\x80\x98", "\xE2\x80\x99", "\xE2\x80\x9C", "\xE2\x80\x9D"};

// Python's _PASSWORD_VALUE_RE: a password word, "is" or ":" and the value after it (group 1).
const std::regex& statedPasswordRe() {
    static const std::regex re = [] {
        std::string quote = "[\"'`]", notQuote;
        for (const char* q : kCurlyQuotes) {
            quote += std::string("|") + q;
            notQuote += std::string(notQuote.empty() ? "" : "|") + q;
        }
        const std::string n = "(?:\xC3\xB1|\xC3\x91|n)", l = "(?:\xC5\x82|\xC5\x81|l)";
        const std::string e = "(?:\xC3\xA9|\xC3\x89)(?![A-Za-z0-9_])";
        // The value is bounded: std::regex recurses once per character it repeats over.
        return std::regex(
            R"(\b(?:password|passphrase|passcode|contrase)" + n +
                R"(a|passwort|kennwort|mot de passe|senha|wachtwoord|has)" + l +
                R"(o|api[_ -]?key|secret|access[_ -]?token|auth[_ -]?token|credential)s?\b(?:\s*,[^,\n]{1,40},)?\s*)"
                R"((?:(?:is|es|era|ist|war|est|e|jest|was)\b|)" + e +
                R"(|[:=])\s*[:=]?\s*(?:(?:the|a|an)\s+)?(?:(?:word|phrase)\s+)?(?:)" + quote + R"()?((?:(?!)" +
                notQuote + R"()[^\s"'`,;!?()]){1,256}))",
            std::regex::ECMAScript | std::regex::icase | std::regex::optimize);
    }();
    return re;
}

// `value` without the punctuation and quotes Python strips from its ends.
std::string bareValue(std::string value) {
    static const std::string kAscii = ".,;!?\"'`()[]";
    for (bool cut = true; cut && !value.empty();) {
        cut = false;
        if (kAscii.find(value.front()) != std::string::npos) {
            value.erase(0, 1);
            cut = true;
        } else if (kAscii.find(value.back()) != std::string::npos) {
            value.pop_back();
            cut = true;
        }
        for (const char* q : kCurlyQuotes) {
            if (value.size() >= 3 && value.compare(0, 3, q) == 0) {
                value.erase(0, 3);
                cut = true;
            } else if (value.size() >= 3 && value.compare(value.size() - 3, 3, q) == 0) {
                value.erase(value.size() - 3);
                cut = true;
            }
        }
    }
    return value;
}

// Python's \w at byte `i`: other scripts count as words, general punctuation (curly quotes, dashes) does not.
bool wordByteAt(const std::string& text, std::size_t i) {
    const auto c = static_cast<unsigned char>(text[i]);
    if (c < 0x80) return std::isalnum(c) || c == '_';
    std::size_t lead = i;
    while (lead > 0 && (static_cast<unsigned char>(text[lead]) & 0xC0) == 0x80) --lead;
    return !(static_cast<unsigned char>(text[lead]) == 0xE2 && lead + 1 < text.size() &&
             static_cast<unsigned char>(text[lead + 1]) == 0x80);
}

// Whether `value` stands in `text` as a whole word, letter case aside.
bool holdsWord(const std::string& text, const std::string& value) {
    const std::string hay = detail::lowerAscii(text), needle = detail::lowerAscii(value);
    for (std::size_t at = hay.find(needle); at != std::string::npos; at = hay.find(needle, at + 1)) {
        const std::size_t end = at + needle.size();
        if ((at == 0 || !wordByteAt(text, at - 1)) && (end == text.size() || !wordByteAt(text, end))) return true;
    }
    return false;
}

// A fact that is only a value: three words or fewer, or "label: value".
bool onlyAValue(const std::string& text) {
    std::size_t words = 0;
    bool inWord = false;
    for (const unsigned char c : text) {
        const bool space = std::isspace(c) != 0;
        if (!space && !inWord) ++words;
        inWord = !space;
    }
    if (words <= 3) return true;
    const std::string t = detail::trimAllSpace(text);
    const std::size_t colon = t.find(':');
    if (colon == std::string::npos || colon < 1 || colon > 30 || t.find('\n') < colon) return false;
    const std::string value = detail::trimAllSpace(std::string_view(t).substr(colon + 1));
    return !value.empty() &&
           std::none_of(value.begin(), value.end(), [](unsigned char c) { return std::isspace(c) != 0; });
}

}  // namespace

bool holdsRequestSecret(const std::string& text, const std::string& request) {
    static const std::set<std::string> kStatusWords = {
        "expired", "required", "wrong", "optional", "long", "short", "weak", "strong", "new", "old", "same",
        "reset", "changed", "empty", "blank", "correct", "incorrect", "invalid", "valid", "missing", "locked",
        "falsch", "richtig", "abgelaufen", "erforderlich", "obligatoria", "obligatorio", "incorrecta",
        "incorrecto", "caducada", "caducado", "obligatoire", "expir\xC3\xA9", "expir\xC3\xA9" "e",
        "the", "and", "his", "her", "its", "our", "your", "their"};
    std::vector<std::string> values;
    // In overlapping windows, as credentialSpans() reads a long message.
    constexpr std::size_t kWindow = 4096, kOverlap = 512;
    for (std::size_t w = 0; w < request.size(); w += kWindow - kOverlap) {
        const auto first = request.begin() + static_cast<std::string::difference_type>(w);
        const auto last =
            request.begin() + static_cast<std::string::difference_type>(std::min(request.size(), w + kWindow));
        const auto flags = w > 0 ? std::regex_constants::match_prev_avail : std::regex_constants::match_default;
        for (std::sregex_iterator it(first, last, statedPasswordRe(), flags), end; it != end; ++it) {
            values.push_back((*it)[1].str());
        }
        if (w + kWindow >= request.size()) break;
    }
    for (const auto& [begin, stop] : credentialSpans(request)) {
        const std::string span = detail::trimAllSpace(std::string_view(request).substr(begin, stop - begin));
        const std::size_t cut = span.find_last_of(" \t\r\n\f\v:=");
        const std::string last = cut == std::string::npos ? span : span.substr(cut + 1);
        if (last.find_first_of("0123456789!@#$%^&*") != std::string::npos) values.push_back(last);
    }
    const bool bare = onlyAValue(text);
    for (const std::string& raw : values) {
        const std::string value = bareValue(raw);
        if (value.size() < 3) continue;
        if (!bare && kStatusWords.count(detail::lowerAscii(value))) continue;
        if (holdsWord(text, value)) return true;
    }
    return false;
}

namespace {

constexpr const char* kRedacted = "[redacted]";
constexpr const char* kHiddenLine = "[credential file content hidden]";

bool isSpace(char c) { return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\v' || c == '\f'; }
bool isUpper(char c) { return c >= 'A' && c <= 'Z'; }
bool isLower(char c) { return c >= 'a' && c <= 'z'; }
bool isAlpha(char c) { return isUpper(c) || isLower(c); }
bool isAlnum(char c) { return isAlpha(c) || isDigit(c); }
bool isWord(char c) { return isAlnum(c) || c == '_'; }
bool isUpperName(char c) { return isUpper(c) || isDigit(c) || c == '_'; }
char lowerChar(char c) { return isUpper(c) ? static_cast<char>(c - 'A' + 'a') : c; }

std::string lowerCopy(std::string s) {
    for (char& c : s) c = lowerChar(c);
    return s;
}

// @p word is lower case.
bool startsWithNoCase(const std::string& text, std::size_t at, const char* word, std::size_t len) {
    if (at > text.size() || text.size() - at < len) return false;
    for (std::size_t k = 0; k < len; ++k) {
        if (lowerChar(text[at + k]) != word[k]) return false;
    }
    return true;
}

template <typename Pred>
bool allOf(const std::string& s, std::size_t from, std::size_t to, Pred pred) {
    for (std::size_t i = from; i < to; ++i) {
        if (!pred(s[i])) return false;
    }
    return true;
}

struct TokenShape {
    const char* prefix;  // lower case
    const char* extra;   // body characters besides letters and digits
    std::size_t min;
    bool exact;  // exactly min characters, then a word boundary
};

const TokenShape kTokenShapes[] = {
    {"sk-ant-", "_-", 10, false},   {"sk-", "_-", 20, false},    {"ghp_", "", 20, false},
    {"gho_", "", 20, false},        {"ghu_", "", 20, false},     {"ghs_", "", 20, false},
    {"ghr_", "", 20, false},        {"github_pat_", "_", 20, false}, {"akia", "", 16, true},
    {"aiza", "_-", 20, false},      {"xoxb-", "-", 10, false},   {"xoxa-", "-", 10, false},
    {"xoxp-", "-", 10, false},      {"xoxr-", "-", 10, false},   {"xoxs-", "-", 10, false},
    {"glpat-", "_-", 20, false},
};

// End of the provider token starting at @p at, or npos. A prefix glued to a word or '-' is a name.
std::size_t tokenEndAt(const std::string& text, std::size_t at) {
    const char first = lowerChar(text[at]);
    if (first != 's' && first != 'g' && first != 'a' && first != 'x') return std::string::npos;
    if (at > 0 && (isWord(text[at - 1]) || text[at - 1] == '-')) return std::string::npos;
    for (const TokenShape& shape : kTokenShapes) {
        const std::size_t prefixLen = std::strlen(shape.prefix);
        if (!startsWithNoCase(text, at, shape.prefix, prefixLen)) continue;
        const std::size_t bodyStart = at + prefixLen;
        std::size_t end = bodyStart;
        while (end < text.size() &&
               (isAlnum(text[end]) || (text[end] != '\0' && std::strchr(shape.extra, text[end]) != nullptr))) {
            ++end;
        }
        if (end - bodyStart < shape.min) continue;
        if (shape.exact) {
            end = bodyStart + shape.min;
            if (end < text.size() && isWord(text[end])) continue;
        }
        return end;
    }
    return std::string::npos;
}

// A run of 16+ key characters holding both a letter and a digit: what a generated token has and a hyphenated name lacks.
bool looksGenerated(const std::string& text, std::size_t from, std::size_t to) {
    std::size_t run = 0;
    bool digit = false;
    bool alpha = false;
    for (std::size_t i = from; i <= to; ++i) {
        if (i < to && isWord(text[i])) {
            ++run;
            digit = digit || isDigit(text[i]);
            alpha = alpha || isAlpha(text[i]);
            continue;
        }
        if (run >= 16 && digit && alpha) return true;
        run = 0;
        digit = alpha = false;
    }
    return false;
}

// A template or a stand-in for a secret, not a secret.
bool isPlaceholder(const std::string& v, bool allowExampleWords = true) {
    if (v.empty()) return true;
    static const std::set<std::string> words = {"password", "passwd",  "pass",       "pwd",          "secret",
                                                "token",    "changeme", "example",    "mypassword",   "yourpassword"};
    if (allowExampleWords && words.count(lowerCopy(v))) return true;
    const std::size_t n = v.size();
    if (v[0] == '{') {
        std::size_t i = 1;
        if (i < n && v[i] == '{') ++i;
        while (i < n && v[i] != '{' && v[i] != '}') ++i;
        if (i < n && v[i] == '}') {
            ++i;
            if (i < n && v[i] == '}') ++i;
            if (i == n) return true;
        }
    }
    if (v[0] == '$' && n >= 2) {
        if (v[1] == '{' && n >= 4 && v[n - 1] == '}') {
            const bool env = (isUpper(v[2]) || v[2] == '_') && allOf(v, 3, n - 1, isUpperName);
            const bool camel = isLower(v[2]) && allOf(v, 3, n - 1, isAlnum);
            if (env || camel) return true;
        }
        if ((isUpper(v[1]) || v[1] == '_') && allOf(v, 2, n, isUpperName)) return true;
    }
    const auto noParen = [](char c) { return c != '(' && c != ')'; };
    if (n >= 4 && v[0] == '%' && v[1] == '(' && v[n - 2] == ')' && (v[n - 1] == 's' || v[n - 1] == 'd') &&
        allOf(v, 2, n - 2, noParen)) {
        return true;
    }
    const auto noAngle = [](char c) { return c != '<' && c != '>'; };
    if (n >= 2 && v[0] == '<' && v[n - 1] == '>' && allOf(v, 1, n - 1, noAngle)) return true;
    static const std::string prefixes[] = {"YOUR_", "MY_"};
    for (const std::string& prefix : prefixes) {
        if (n > prefix.size() && v.compare(0, prefix.size(), prefix) == 0 && allOf(v, prefix.size(), n, isUpperName)) {
            return true;
        }
    }
    if (n > 5 && v.compare(n - 5, 5, "_HERE") == 0 && allOf(v, 0, n - 5, isUpperName)) return true;
    const char c = v[0];
    return (c == 'x' || c == 'X' || c == '*' || c == '.') && v.find_first_not_of(c) == std::string::npos;
}

bool endsUserinfo(char c) { return c == '/' || c == '@' || c == '?' || c == '#' || isSpace(c); }
bool endsUserinfoTail(char c) {
    return endsUserinfo(c) || c == ',' || c == '"' || c == '\'' || c == '<' || c == '>';
}

// File text: a bare user ("git@", "postgres@") is a login name, and a placeholder password is no secret.
bool secretUserinfo(const std::string& text, std::size_t start, std::size_t end) {
    const auto first = text.begin() + static_cast<std::ptrdiff_t>(start);
    const auto last = text.begin() + static_cast<std::ptrdiff_t>(end);
    const auto colon = std::find(first, last, ':');
    if (colon == first) return false;
    if (colon == last) return end - start >= 20 && looksGenerated(text, start, end);
    return !isPlaceholder(std::string(colon + 1, last));
}

// What sits between "://" and the "@" before the host.
std::string maskUserinfo(const std::string& text, bool fileText) {
    std::string out;
    std::size_t copied = 0;
    std::size_t at = 0;
    while ((at = text.find("://", at)) != std::string::npos) {
        const std::size_t start = at + 3;
        std::size_t end = start;
        while (end < text.size() && !endsUserinfo(text[end])) ++end;
        at = start;
        if (end == start || end >= text.size() || text[end] != '@') continue;
        // Passwords may contain '@'; extend through later '@' segments without
        // crossing delimiters that separate adjacent URLs or JSON/HTML text.
        std::size_t scan = end;
        while (scan < text.size() && text[scan] == '@') {
            std::size_t next = scan + 1;
            while (next < text.size() && !endsUserinfoTail(text[next])) ++next;
            if (next < text.size() && text[next] == '@') {
                end = next;
                scan = next;
            } else {
                break;
            }
        }
        at = end;
        if (fileText && !secretUserinfo(text, start, end)) continue;
        out.append(text, copied, start - copied);
        out += kRedacted;
        copied = end;
    }
    if (copied == 0) return text;
    out.append(text, copied, std::string::npos);
    return out;
}

// Start of the value of the secret query parameter named after the '?' or '&' at @p at, or npos.
std::size_t secretQueryValueAt(const std::string& text, std::size_t at) {
    static const char* const names[] = {"access_token", "private_token", "token",  "api_key", "apikey", "key",
                                        "secret",       "password",      "passwd", "auth",    "sig",    "signature"};
    for (const char* name : names) {
        const std::size_t len = std::strlen(name);
        const std::size_t equals = at + 1 + len;
        if (equals < text.size() && text[equals] == '=' && startsWithNoCase(text, at + 1, name, len)) return equals + 1;
    }
    return std::string::npos;
}

bool endsQueryValue(char c, bool fileText) {
    if (c == '&' || c == '#' || c == '"' || c == '\'' || c == '<' || c == '>' || isSpace(c)) return true;
    // In file text a value also ends where code closes the string or the call.
    return fileText && (c == '`' || c == '(' || c == ')');
}

std::string maskSecretQueries(const std::string& text, bool fileText) {
    constexpr std::size_t kMinFileSecret = 8;
    std::string out;
    std::size_t copied = 0;
    for (std::size_t i = 0; i < text.size();) {
        const std::size_t valueStart =
            (text[i] == '?' || text[i] == '&') ? secretQueryValueAt(text, i) : std::string::npos;
        if (valueStart == std::string::npos) {
            ++i;
            continue;
        }
        std::size_t end = valueStart;
        while (end < text.size() && !endsQueryValue(text[end], fileText)) ++end;
        if (end == valueStart) {
            ++i;
            continue;
        }
        i = end;
        if (fileText &&
            (end - valueStart < kMinFileSecret || isPlaceholder(text.substr(valueStart, end - valueStart)))) {
            continue;
        }
        out.append(text, copied, valueStart - copied);
        out += kRedacted;
        copied = end;
    }
    if (copied == 0) return text;
    out.append(text, copied, std::string::npos);
    return out;
}

std::string maskTokens(const std::string& text, bool fileText) {
    std::string out;
    std::size_t copied = 0;
    for (std::size_t i = 0; i < text.size();) {
        const std::size_t end = tokenEndAt(text, i);
        if (end == std::string::npos) {
            ++i;
            continue;
        }
        // Only the bare "sk-" prefix collides with ordinary hyphenated names.
        const bool name = fileText && startsWithNoCase(text, i, "sk-", 3) && !looksGenerated(text, i, end);
        if (!name) {
            out.append(text, copied, i - copied);
            out += kRedacted;
            copied = end;
        }
        i = end;
    }
    if (copied == 0) return text;
    out.append(text, copied, std::string::npos);
    return out;
}

const std::set<std::string>& credentialFileNames() {
    static const std::set<std::string> names = {
        ".env",        ".env.local",   ".env.production", ".env.development", "credentials.json",
        "service_account.json",        "secrets.json",    "id_rsa",           "id_ed25519",
        "id_ecdsa",    "id_dsa",       "authorized_keys", "known_hosts",      "shadow",
        "passwd",      "sudoers",      "htpasswd",        ".netrc",           ".pgpass",
        ".my.cnf",     "wallet.dat",   "keystore.jks",    ".npmrc",           ".pypirc",
        ".htpasswd",   ".git-credentials", ".vault-token", ".dockercfg",
        "secrets.yaml", "secrets.yml", "secrets.toml",    "secrets.ini",      "secrets.env",
        "secrets.properties",
        "agent-ui-token",  // the Agent UI's API token
    };
    return names;
}

const std::set<std::string>& credentialFileExtensions() {
    static const std::set<std::string> extensions = {".pem", ".key", ".crt", ".cer",
                                                     ".p12", ".pfx", ".jks", ".keystore"};
    return extensions;
}

// ".env.staging" and the like. A template (".env.example") holds no real values.
bool isEnvironmentVariant(const std::string& lowered) {
    if (lowered.compare(0, 5, ".env.") != 0 || lowered.size() == 5) return false;
    for (const char* word : {"example", "sample", "template", "dist"}) {
        const std::string part = std::string(".") + word;
        const std::size_t at = lowered.find(part, 4);
        if (at != std::string::npos && (at + part.size() == lowered.size() || lowered[at + part.size()] == '.')) {
            return false;
        }
    }
    return true;
}

bool isTerraformState(const std::string& lowered) {
    return detail::endsWith(lowered, ".tfstate") || detail::endsWith(lowered, ".tfstate.backup");
}

// Words as well as file names, so they count only where a file by that name is there.
bool isBareCredentialName(const std::string& lowered) { return lowered == "credentials" || lowered == "kubeconfig"; }

// The extension after the last dot; a name that is only leading dots and a word (".key") has none.
std::string extensionOf(const std::string& name) {
    const std::size_t dot = name.rfind('.');
    if (dot == std::string::npos || name.find_first_not_of('.') >= dot) return "";
    return name.substr(dot);
}

// Names and extensions, longest first, so ".env.local" is tried before ".env".
const std::vector<std::string>& credentialWords() {
    static const std::vector<std::string> words = [] {
        std::vector<std::string> all(credentialFileNames().begin(), credentialFileNames().end());
        all.insert(all.end(), credentialFileExtensions().begin(), credentialFileExtensions().end());
        all.insert(all.end(), {".tfstate", ".tfstate.backup"});
        std::stable_sort(all.begin(), all.end(),
                         [](const std::string& a, const std::string& b) { return a.size() > b.size(); });
        return all;
    }();
    return words;
}

bool startsCredentialWord(char c) {
    static const std::array<bool, 256> starts = [] {
        std::array<bool, 256> table{};
        for (const auto& word : credentialWords()) table[static_cast<unsigned char>(word[0])] = true;
        return table;
    }();
    return starts[static_cast<unsigned char>(lowerChar(c))];
}

std::string stripAnsi(const std::string& s) {
    std::string out;
    out.reserve(s.size());
    for (std::size_t i = 0; i < s.size();) {
        if (s[i] == '\x1b' && i + 1 < s.size() && s[i + 1] == '[') {
            std::size_t j = i + 2;
            while (j < s.size() && (isDigit(s[j]) || s[j] == ';')) ++j;
            if (j < s.size() && isAlpha(s[j])) {
                i = j + 1;
                continue;
            }
        }
        out.push_back(s[i++]);
    }
    return out;
}

// How much of @p line to keep when its "file:" prefix names a credential file, or npos when it does not.
std::size_t credentialPrefixEnd(const std::string& line) {
    constexpr std::size_t kPrefixSpan = 4096;
    const bool coloured = line.find('\x1b') != std::string::npos;
    const std::string stripped = coloured ? stripAnsi(line.substr(0, kPrefixSpan * 4)) : std::string();
    const std::string& plain = coloured ? stripped : line;
    // Select-String marks a match line with "> " and indents context lines.
    std::size_t start = 0;
    while (start < plain.size() && (plain[start] == ' ' || plain[start] == '>')) ++start;
    const std::size_t limit = std::min(plain.size(), start + kPrefixSpan);
    std::size_t nameStart = start;
    std::size_t scanned = start;
    for (std::size_t i = start; i < limit;) {
        std::size_t end = 0;
        if (startsCredentialWord(plain[i])) {
            for (const auto& word : credentialWords()) {
                if (i + word.size() <= limit && startsWithNoCase(plain, i, word.c_str(), word.size())) {
                    end = i + word.size();
                    // ".env.staging": the rest of the name, up to a separator.
                    if (word.compare(0, 4, ".env") == 0) {
                        while (end < limit && (isWord(plain[end]) || plain[end] == '.')) ++end;
                    }
                    break;
                }
            }
        }
        if (end == 0) {
            ++i;
            continue;
        }
        // A prefix ends at ':' (a match), '-' (a context line) or NUL (grep -Z).
        if (end < plain.size() && (plain[end] == ':' || plain[end] == '-' || plain[end] == '\0')) {
            for (std::size_t k = i; k > scanned; --k) {
                const char c = plain[k - 1];
                if (c != '/' && c != '\\' && c != ':') continue;
                if (k - 1 >= nameStart) nameStart = k;
                break;
            }
            scanned = i;
            // Colour codes move the offsets, so a coloured line goes whole.
            if (isCredentialFileName(plain.substr(nameStart, end - nameStart))) return coloured ? 0 : end + 1;
        }
        i = end;
    }
    return std::string::npos;
}

// A .netrc line ("machine host login me password VALUE") names its secret with a space, not a separator.
std::string maskNetrcPasswords(const std::string& text) {
    std::string out;
    out.reserve(text.size());
    for (std::size_t lineStart = 0; lineStart < text.size();) {
        std::size_t lineEnd = text.find('\n', lineStart);
        lineEnd = lineEnd == std::string::npos ? text.size() : lineEnd + 1;
        std::vector<std::pair<std::size_t, std::size_t>> words;
        for (std::size_t i = lineStart; i < lineEnd;) {
            while (i < lineEnd && isSpace(text[i])) ++i;
            const std::size_t from = i;
            while (i < lineEnd && !isSpace(text[i])) ++i;
            if (i > from) words.push_back({from, i});
        }
        const auto is = [&](std::size_t w, const char* word) {
            const std::size_t len = std::strlen(word);
            return words[w].second - words[w].first == len && startsWithNoCase(text, words[w].first, word, len);
        };
        bool netrc = !words.empty() && (is(0, "machine") || is(0, "default") || is(0, "login") ||
                                        is(0, "password") || is(0, "account"));
        std::size_t copied = lineStart;
        for (std::size_t w = 0; netrc && w + 1 < words.size(); ++w) {
            if (!is(w, "password") && !is(w, "account")) continue;
            out.append(text, copied, words[w + 1].first - copied);
            out += kRedacted;
            copied = words[w + 1].second;
            ++w;
        }
        out.append(text, copied, lineEnd - copied);
        lineStart = lineEnd;
    }
    return out;
}

std::string maskCommandOutput(const std::string& text) {
    return redactCredentials(maskNetrcPasswords(maskCredentialFileLines(text)));
}

void mapStrings(json& value, std::string (*mask)(const std::string&)) {
    if (value.is_string()) {
        std::string masked = mask(value.get_ref<const std::string&>());
        value = std::move(masked);
    } else if (value.is_structured()) {
        for (auto& item : value) mapStrings(item, mask);
    }
}

}  // namespace

namespace {
using View = std::string_view;

struct SettingLine {
    View text;
    View ending;
    size_t next;
};

// Keep only the current line and lookahead, even for files with millions of blank lines.
SettingLine settingLine(View input, size_t pos) {
    const auto end = std::min(input.find_first_of("\r\n", pos), input.size());
    const size_t next = end == input.size() ? end : end + (input.substr(end, 2) == "\r\n" ? 2 : 1);
    return {input.substr(pos, end - pos), input.substr(end, next - end), next};
}

constexpr const char* kRedactedKey = "[redacted private key]";

// A key printed by a command (cat id_rsa) is a credential no token pattern matches.
// `breaks`, when given, gets the line breaks each masked key held, by the number of the line it is now on.
using KeyBreaks = std::map<size_t, std::vector<std::string>>;
std::string maskPrivateKeys(std::string text, KeyBreaks* breaks = nullptr) {
    std::vector<std::pair<std::size_t, std::size_t>> spans;
    privateKeySpans(text, spans);
    if (breaks && !spans.empty()) {
        size_t row = 0, at = 0;
        for (const auto& [begin, end] : spans) {
            for (auto line = settingLine(text, at); line.next <= begin && line.next > at; line = settingLine(text, at)) {
                at = line.next;
                ++row;
            }
            const View block = View(text).substr(0, end);
            for (auto line = settingLine(block, begin); !line.ending.empty(); line = settingLine(block, line.next)) {
                (*breaks)[row].emplace_back(line.ending);
                at = line.next;
            }
        }
    }
    for (auto it = spans.rbegin(); it != spans.rend(); ++it) {
        text.replace(it->first, it->second - it->first, kRedactedKey);
    }
    return text;
}

std::string maskFileText(const std::string& text, KeyBreaks* breaks = nullptr) {
    return maskPrivateKeys(maskTokens(maskSecretQueries(maskUserinfo(text, true), true), true), breaks);
}
}  // namespace

std::string redactCredentials(const std::string& text) {
    return maskPrivateKeys(maskTokens(maskSecretQueries(maskUserinfo(text, false), false), false));
}

std::string redactFileText(const std::string& text) {
    return maskFileText(text);
}

namespace {
// Settings-file indexing shares its contract with gaia.credential_shapes and
// tests/fixtures/config_secret_cases.json. Scan, don't recursively parse, long
// lines: a generated settings file may contain an entire table on one line.

View trimSetting(View s, View chars = " \t\"';,") {
    const auto first = s.find_first_not_of(chars);
    if (first == View::npos) return {};
    return s.substr(first, s.find_last_not_of(chars) - first + 1);
}

bool hasSuffix(View s, View suffix) {
    return s.size() >= suffix.size() && s.substr(s.size() - suffix.size()) == suffix;
}

bool secretSettingName(View name) {
    if (hasSuffix(name, "Pass")) return true;
    const std::string lower = lowerCopy(std::string(name));
    View key(lower);
    if (hasSuffix(key, "s") && !hasSuffix(key, "ss")) key.remove_suffix(1);
    for (const auto* suffix : {"password", "passwd", "passphrase", "pwd", "secret", "token",
                               "credential", "requirepass", "masterauth"}) {
        if (hasSuffix(key, suffix)) return true;
    }
    if (hasSuffix(key, "pass")) return key.size() == 4 || !isAlpha(key[key.size() - 5]);
    if (!hasSuffix(key, "key")) return false;
    key.remove_suffix(3);
    while (!key.empty() && View("._- \t").find(key.back()) != View::npos) key.remove_suffix(1);
    for (const auto* prefix : {"api", "access", "account", "auth", "private", "secret", "encryption", "signing", "shared"}) {
        if (hasSuffix(key, prefix)) return true;
    }
    return false;
}

bool secretGroup(View lowerName) {
    return hasSuffix(lowerName, "s") && !hasSuffix(lowerName, "credentials") && !hasSuffix(lowerName, "pass") &&
           secretSettingName(lowerName);
}

// A workflow reference is a path through a context. A literal or
// expression alongside it may contain a value, so require the whole path.
bool workflowReference(View value) {
    if (value.size() < 5 || value.substr(0, 3) != "${{" || !hasSuffix(value, "}}")) return false;
    View ref = trimSetting(value.substr(3, value.size() - 5), " \t");
    const auto dot = ref.find('.');
    if (dot == View::npos) return false;
    const auto context = ref.substr(0, dot);
    if (context != "secrets" && context != "inputs" && context != "env" && context != "vars" &&
        context != "github") return false;
    ref.remove_prefix(dot);
    while (!ref.empty()) {
        ref.remove_prefix(1);  // a dot
        if (ref.empty() || !(isAlpha(ref.front()) || ref.front() == '_')) return false;
        const auto next = ref.find('.');
        for (const char c : ref.substr(0, next)) {
            if (!isWord(c) && c != '-') return false;
        }
        if (next == View::npos) return true;
        ref.remove_prefix(next);
    }
    return false;
}

bool secretSettingValue(View lowerName, View raw, bool grouped = false) {
    const View value = trimSetting(raw);
    if ((!grouped && lowerName == "secrets" && value == "inherit") || workflowReference(value)) return false;
    if (value.empty()) return false;
    if (hasSuffix(lowerName, "tokens") && std::all_of(value.begin(), value.end(), isDigit)) return false;
    static const std::set<std::string> switches = {
        "true", "false", "yes", "no", "on", "off", "none", "null", "~", "read", "write"};
    if (switches.count(lowerCopy(std::string(value)))) return false;
    // A named password such as "changeme" is still a password.
    return !isPlaceholder(std::string(value), false);
}

void skipSettingSpace(View line, size_t& pos) {
    while (pos < line.size() && (line[pos] == ' ' || line[pos] == '\t')) ++pos;
}

struct Setting {
    View name;
    size_t start = 0;
    bool commented = false;
};

bool settingSpace(char c) { return c == ' ' || c == '\t'; }

bool settingQuote(char c) { return c == '"' || c == '\''; }

size_t settingWordEnd(View line, size_t pos) {
    while (pos < line.size()) {
        const char c = line[pos];
        if (!isWord(c) && static_cast<unsigned char>(c) < 128 && c != '.' && c != '-' && c != '[' &&
            c != ']' && c != '/') break;
        ++pos;
    }
    return pos;
}

// The name of up to four words at pos and where its value starts, or no name.
// A spaced one is unquoted and takes only "=".
Setting namedSetting(View line, size_t pos, bool spaced) {
    const auto first = pos;
    for (int words = 0; words < 4; ++words) {
        const auto end = settingWordEnd(line, pos);
        if (end == pos) return {};
        const bool quoted = !spaced && end < line.size() && settingQuote(line[end]);
        const auto afterName = end + (quoted ? 1 : 0);
        pos = afterName;
        skipSettingSpace(line, pos);
        if (pos < line.size() && (line[pos] == '=' || (!spaced && line[pos] == ':'))) {
            ++pos;
            skipSettingSpace(line, pos);
            return {line.substr(first, end - first), pos};
        }
        if (quoted || pos == afterName) return {};
    }
    return {};
}

// The setting a line starts with.
Setting readSetting(View line) {
    size_t pos = line.substr(0, 3) == "\xEF\xBB\xBF" ? 3 : 0;
    skipSettingSpace(line, pos);
    const bool commented = pos < line.size() && View("#;!").find(line[pos]) != View::npos;
    if (commented) pos = std::min(line.find_first_not_of("#;! \t", pos), line.size());
    if (pos + 1 < line.size() && line[pos] == '-' && isSpace(line[pos + 1])) ++pos;
    skipSettingSpace(line, pos);
    for (const auto* command : {"export", "set"}) {
        const auto end = pos + std::strlen(command);
        if (end < line.size() && isSpace(line[end]) && lowerCopy(std::string(line.substr(pos, end - pos))) == command) {
            size_t next = end;
            skipSettingSpace(line, next);
            if (next < line.size() && line[next] != '=' && line[next] != ':') pos = next;
            break;
        }
    }
    if (pos < line.size() && settingQuote(line[pos])) ++pos;
    const auto first = pos;
    pos = settingWordEnd(line, pos);
    if (pos == first) return {};
    const View word = line.substr(first, pos - first);
    Setting named = namedSetting(line, first, false);
    named.commented = commented;
    if (named.name.size() == word.size()) return named;
    if (pos < line.size() && settingQuote(line[pos])) ++pos;
    const auto afterName = pos;
    skipSettingSpace(line, pos);
    // A space alone separates a setting only for forms like "requirepass VALUE".
    const bool oneWord = pos != afterName && pos != line.size() &&
                         trimSetting(line.substr(pos), " \t").find_first_of(" \t") == View::npos;
    if (!named.name.empty() && !(oneWord && secretSettingName(word))) return named;
    if (!oneWord) return {};
    return {word, pos, commented};
}

struct InlineSetting {
    Setting item;
    size_t at = View::npos;
    bool spaced = false;  // a space or "=" came before the name
};

// The setting whose separator is at pos, or no name. After a space or "=" only
// name=value counts, since prose holds colons.
InlineSetting inlineSettingAt(View line, size_t pos) {
    const auto at = pos;
    const bool spaced = line[pos] == '=' || settingSpace(line[pos]);
    skipSettingSpace(line, ++pos);
    if (!spaced && pos < line.size() && settingQuote(line[pos])) ++pos;
    return {namedSetting(line, pos, spaced), at, spaced};
}

InlineSetting nextInlineSetting(View line, size_t pos) {
    while ((pos = line.find_first_of("{,;\"'= \t", pos)) != View::npos) {
        const auto found = inlineSettingAt(line, pos);
        if (!found.item.name.empty()) return found;
        if (settingSpace(line[pos])) skipSettingSpace(line, pos);
        else ++pos;
    }
    return {};
}

bool opensSettingMap(View value) {
    if (value.empty() || value.front() != '{') return false;
    return value.find_first_not_of(" \t", 1) == View::npos || !inlineSettingAt(value, 0).item.name.empty();
}

// Consume one quoted value or nested list, even across lines in an inline
// map. The returned position is relative to the last row, preserving its suffix.
// With oneLine, npos when the value doesn't end on its own line.
size_t delimitedSettingEnd(View input, SettingLine& row, size_t pos, bool oneLine = false) {
    const char first = row.text[pos++];
    char quote = first == '[' ? 0 : first;
    size_t depth = quote ? 0 : 1;
    for (;;) {
        const View line = row.text;
        while (pos < line.size()) {
            const char c = line[pos++];
            if (quote) {
                if (c == '\\') {
                    ++pos;
                } else if (c == quote) {
                    if (pos < line.size() && line[pos] == quote) ++pos;  // doubled quote
                    else if (!depth) return pos;
                    else quote = 0;
                }
            } else if (c == '"' || c == '\'') {
                quote = c;
            } else if (c == '#') {
                break;  // Ignore brackets in a trailing comment.
            } else if (c == '[') {
                ++depth;
            } else if (c == ']' && --depth == 0) {
                return pos;
            }
        }
        if (oneLine) return View::npos;
        if (row.next == input.size()) return line.size();
        row = settingLine(input, row.next);
        pos = 0;
    }
}

// Where a line's text starts, past the "- " of a list item.
size_t nameColumn(View line) {
    size_t pos = 0;
    skipSettingSpace(line, pos);
    while (pos + 1 < line.size() && line[pos] == '-' && settingSpace(line[pos + 1])) skipSettingSpace(line, ++pos);
    return pos;
}

// The name in an INI/TOML section heading such as [app:tokens] or [a."b.c"], or empty.
// Only quoted parts, or a comma, make a list. A trailing comment doesn't end it.
View sectionHeading(View line) {
    const auto at = [&](size_t i) { return i < line.size() ? line[i] : '\0'; };
    const auto word = [&](size_t i) { return isWord(at(i)) || static_cast<unsigned char>(at(i)) >= 128; };
    size_t pos = 0;
    skipSettingSpace(line, pos);
    const auto open = pos;
    while (at(pos) == '[') ++pos;
    const auto first = pos;
    if (first == open) return {};
    bool named = false;
    while (pos < line.size() && line[pos] != ']') {
        const char c = line[pos];
        const bool inWord = c == '\'' && pos > first && word(pos - 1);  // [Bob's tokens]
        if (word(pos) || inWord || View("./\\:-@*").find(c) != View::npos) {
            named = true;
        } else if (settingQuote(c)) {
            while (++pos < line.size() && line[pos] != c) {
                if (c == '"' && line[pos] == '\\') ++pos;
            }
        } else if (!settingSpace(c)) {
            return {};
        }
        ++pos;
    }
    if (!named || pos >= line.size()) return {};
    const View name = trimSetting(line.substr(first, pos - first), " \t\"'");
    while (at(pos) == ']') ++pos;
    skipSettingSpace(line, pos);
    return pos == line.size() || line[pos] == '#' || line[pos] == ';' ? name : View{};
}

// The kind of secret a heading holds, such as "tokens", or empty. Any part can name it:
// [app:tokens], [API Keys "prod"].
std::string headingGroup(View heading) {
    constexpr size_t longest = 40;
    for (size_t end = heading.size(); end; end = heading.find_last_of(" \t:\"'", end - 1)) {
        if (end == View::npos) break;
        const auto from = end > longest ? end - longest : 0;
        const auto lower = lowerCopy(std::string(heading.substr(from, end - from)));
        if (secretGroup(lower)) return lower;
    }
    return "";
}

// True for a heading that reads as a setting too: [password: x].
bool headingHoldsSecret(View line, const Setting& item) {
    return secretSettingName(item.name) && line.substr(0, item.start).find(':') != View::npos;
}

// Where a line's comment marks start and end; the same place when it isn't a comment.
std::pair<size_t, size_t> commentMarks(View line) {
    size_t pos = line.substr(0, 3) == "\xEF\xBB\xBF" ? 3 : 0;
    skipSettingSpace(line, pos);
    const auto mark = pos;
    for (auto next = pos; next < line.size() && View("#;!").find(line[next]) != View::npos; skipSettingSpace(line, next)) {
        pos = ++next;
    }
    return {mark, pos};
}

// True when the line itself opens a secret, so no value runs on into it.
bool startsSecret(View line) {
    if (!headingGroup(sectionHeading(line.substr(commentMarks(line).second))).empty()) return true;
    const View section = sectionHeading(line);
    if (!section.empty()) {
        const Setting item = readSetting(line);
        return !headingGroup(section).empty() || headingHoldsSecret(line, item);
    }
    const auto body = line.find_first_not_of(" \t-");
    if (body != View::npos && line[body] == '{') {
        for (auto found = nextInlineSetting(line, 0); !found.item.name.empty();
             found = nextInlineSetting(line, found.item.start)) {
            if (secretSettingName(found.item.name)) return true;
        }
        return false;
    }
    const Setting item = readSetting(line);
    const auto lower = lowerCopy(std::string(item.name));
    return secretSettingName(item.name) ||
           ((lower == "name" || lower == "key") && secretSettingName(trimSetting(line.substr(item.start), " \t\"',")));
}

// Which quoted string each place on a line is in, read left to right once.
class OpenStrings {
public:
    explicit OpenStrings(View line) : line_(line) {
        for (int i : {0, 1}) left_[i] = std::count(line.begin(), line.end(), kQuotes[i]);
    }

    char quote() const { return quote_; }

    void move(size_t to) {
        while (at_ < to) {
            const char c = line_[at_++];
            if (c == '\\') at_ = std::min(at_ + 1, to);
            else if (isQuote(c) && (!quote_ || quote_ == c)) quote_ = quote_ ? 0 : c;
        }
    }

    void skip(size_t to) { at_ = to; }

    // Where the open string ends on this line, or npos.
    size_t close() {
        if (!quote_) return View::npos;
        size_t& found = close_[quote_ == kQuotes[1]];
        if (found != View::npos && found <= at_) {
            for (found = at_ + 1; found < line_.size() && line_[found] != quote_; ++found) {
                if (line_[found] == '\\') ++found;
            }
            if (found >= line_.size()) found = View::npos;
        }
        return found;
    }

    // True when the line after pos holds an odd number of this quote.
    bool oddAfter(char quote, size_t pos) {
        for (; counted_ < pos; ++counted_) {
            for (int i : {0, 1}) left_[i] -= line_[counted_] == kQuotes[i];
        }
        return left_[quote == kQuotes[1]] % 2 == 1;
    }

    static bool isQuote(char c) { return c == kQuotes[0] || c == kQuotes[1]; }

private:
    static constexpr char kQuotes[2] = {'"', '\''};
    View line_;
    char quote_ = 0;
    size_t at_ = 0, counted_ = 0;
    size_t close_[2] = {0, 0};
    std::ptrdiff_t left_[2] = {0, 0};
};

// What can follow a complete inline value.
bool settingValueEnded(View line, size_t pos) {
    skipSettingSpace(line, pos);
    return pos >= line.size() || View(",;})]#").find(line[pos]) != View::npos;
}

// Where a template such as ${NAME}, {{ name }} or <name> at pos ends, or npos.
size_t settingTemplateEnd(View line, size_t pos) {
    if (pos >= line.size()) return View::npos;
    const auto at = [&](size_t i) { return i < line.size() ? line[i] : '\0'; };
    size_t end = View::npos;
    if (line[pos] == '$' && at(pos + 1) == '{') {
        end = line.find_first_of("} \t,;\"'", pos + 2);
        if (end == View::npos || line[end++] != '}') return View::npos;
    } else if (line[pos] == '$') {
        end = pos + 1;
        while (isUpperName(at(end))) ++end;
        if (end == pos + 1 || isDigit(line[pos + 1])) return View::npos;
    } else if (line[pos] == '{') {
        const bool twice = at(pos + 1) == '{';
        end = line.find_first_of("{}", pos + (twice ? 2 : 1));
        if (end == View::npos || line[end++] != '}') return View::npos;
        if (twice && at(end++) != '}') return View::npos;
    } else if (line[pos] == '<') {
        end = line.find_first_of("<>", pos + 1);
        if (end == View::npos || line[end++] != '>') return View::npos;
    } else {
        return View::npos;
    }
    return end == line.size() || View(" \t,;\"'}").find(line[end]) != View::npos ? end : View::npos;
}

// Where an unquoted value after a space or "=" ends: the next "name=", or limit.
size_t spacedSettingEnd(View line, size_t pos, size_t limit) {
    const auto end = settingTemplateEnd(line, pos);
    if (end != View::npos) return end;
    constexpr View gaps = " \t,;";
    line = line.substr(0, limit);
    while ((pos = line.find_first_of(gaps, pos)) != View::npos) {
        const auto word = std::min(line.find_first_not_of(gaps, pos), line.size());
        const auto wordEnd = settingWordEnd(line, word);
        auto sep = wordEnd;
        skipSettingSpace(line, sep);
        const bool runStart = pos == 0 || gaps.find(line[pos - 1]) == View::npos;
        if (runStart && wordEnd > word && sep < line.size() && line[sep] == '=') return pos;
        pos = wordEnd;
    }
    return limit;
}

// Where an unquoted value ends, in a string that ends at close or in none (npos).
size_t plainSettingEnd(View line, size_t pos, size_t close, bool spaced) {
    const auto limit = std::min(close, line.size());
    if (spaced) return spacedSettingEnd(line, pos, limit);
    for (; (pos = line.find_first_of(",;}", pos)) < limit; ++pos) {
        // In a string, "a,b" is one value unless a setting follows the comma.
        if (close == View::npos || line[pos] == '}' || pos + 1 == close) return pos;
        const View name = inlineSettingAt(line, pos).item.name;
        // One word only after a comma: in "password=a,b host=c" the value is "a,b".
        if (!name.empty() && (line[pos] == ';' || name.find_first_of(" \t") == View::npos)) return pos;
    }
    return limit;
}

// Where the inline secret at pos ends; row moves to its last line. A quote there can
// open the value or close the string around it, as in "jdbc:x;PASSWORD=". When the end
// found doesn't fit what follows it, the rest of the line is part of the value; after
// several lines, the rest of the text.
size_t inlineSettingEnd(View input, SettingLine& row, size_t pos, OpenStrings& strings, bool spaced) {
    const View line = row.text;
    strings.move(pos);
    const char around = strings.quote();
    const char first = pos < line.size() ? line[pos] : 0;
    if (first == '\\') {
        const auto quote = line.find_first_not_of('\\', pos);
        if (quote != View::npos && OpenStrings::isQuote(line[quote])) {
            const View escaped = line.substr(pos, quote + 1 - pos);
            const auto end = line.find(escaped, quote + 1);
            return end == View::npos ? line.size() : end + escaped.size();
        }
    }
    if (first != '[' && !OpenStrings::isQuote(first)) {
        return plainSettingEnd(line, pos, strings.close(), spaced);
    }
    if (first == around && settingValueEnded(line, pos + 1)) return pos;
    const auto close = strings.close();
    const auto start = row.next;
    const auto stop = delimitedSettingEnd(input, row, pos, close != View::npos);
    if (stop == View::npos) return close;
    const bool crossed = row.next != start;
    bool fits = settingValueEnded(row.text, stop) || (around && row.text[stop] == around);
    if (crossed && startsSecret(row.text)) fits = false;
    if (fits && OpenStrings::isQuote(first) && first != around) {
        fits = !(crossed ? OpenStrings(row.text).oddAfter(first, stop) : strings.oddAfter(first, stop));
    }
    if (fits) return stop;
    if (crossed) {
        while (row.next < input.size()) row = settingLine(input, row.next);
    }
    return row.text.size();
}

void appendInlineSettings(std::string& out, View input, SettingLine& row, size_t pos, std::string group = {}) {
    View line = row.text;
    OpenStrings strings(line);
    size_t copied = 0, previous = pos;
    bool namesValue = false;
    for (;;) {
        const auto found = nextInlineSetting(line, pos);
        const Setting& item = found.item;
        if (item.name.empty()) break;
        if (line.substr(previous, found.at - previous).find('}') != View::npos) {
            group.clear();
            namesValue = false;
        }
        previous = pos = item.start;
        const auto lower = lowerCopy(std::string(item.name));
        if (opensSettingMap(line.substr(pos))) {
            if (secretGroup(lower)) group = lower;
            continue;
        }
        const bool secret = !group.empty() || secretSettingName(item.name) || (namesValue && lower == "value");
        if (!secret) {
            if (lower == "name" || lower == "key") {
                size_t begin = pos;
                if (begin < line.size() && (line[begin] == '"' || line[begin] == '\'')) ++begin;
                size_t end = begin;
                while (end < line.size() && (isWord(line[end]) || line[end] == '-' || line[end] == '.')) ++end;
                namesValue = secretSettingName(line.substr(begin, end - begin));
            }
            if (!namesValue) {
                do --pos; while (settingSpace(line[pos]));  // the value can be a setting too: "dsn=password=x"
            }
            continue;
        }
        const auto next = row.next;
        const auto end = inlineSettingEnd(input, row, pos, strings, found.spaced);
        if (row.next != next || secretSettingValue(group.empty() ? lower : group, line.substr(pos, end - pos), !group.empty())) {
            out += line.substr(copied, pos - copied);
            out += kRedacted;
            line = row.text;
            if (row.next != next) strings = OpenStrings(line);
            strings.skip(end);
            previous = copied = pos = end;
        } else if (found.spaced) {
            previous = pos = end;
        }
    }
    out += line.substr(copied);
}

bool childSetting(View body) {
    if (body.substr(0, 2) == "- " || body.substr(0, 2) == "-\t") body.remove_prefix(2);
    const auto end = body.find_first_of(" \t:=");
    if (end == 0 || end == View::npos) return false;
    const auto sep = body.find_first_not_of(" \t", end);
    if (sep == View::npos) return false;
    // Continuation values like "fixture:blue" and base64 padding aren't fields.
    if (body[sep] == ':') return sep + 1 == body.size() || isSpace(body[sep + 1]);
    const auto value = body.find_first_not_of(" \t", sep + 1);
    return body[sep] == '=' && value != View::npos && body[value] != '=';
}

// Where the list that opens at pos ends: the start of the line after it. When a setting or
// the end of the text comes first it never closed: 0, and stopped is set to that place.
size_t closedListEnd(View input, SettingLine row, size_t pos, size_t& stopped) {
    char quote = 0;
    size_t depth = 0;
    for (;;) {
        const View line = row.text;
        for (; pos < line.size(); ++pos) {
            const char c = line[pos];
            if (quote) {
                if (c == '\\') ++pos;
                else if (c == quote) quote = 0;
            } else if (settingQuote(c)) {
                quote = c;
            } else if (c == '#') {
                break;
            } else if (c == '[') {
                ++depth;
            } else if (c == ']' && --depth == 0) {
                return row.next;
            }
        }
        stopped = row.next;
        if (row.next == input.size()) return 0;
        row = settingLine(input, row.next);
        pos = 0;
        const View body = trimSetting(row.text, " \t");
        if (!body.empty() && View("[{\"'#").find(body.front()) == View::npos && childSetting(body)) return 0;
    }
}

// True when the value starts a quoted string that doesn't end on its line. .env files
// also allow backticks.
bool opensQuote(View value) {
    if (value.empty() || (!settingQuote(value.front()) && value.front() != '`')) return false;
    SettingLine row{value, {}, 0};
    return delimitedSettingEnd({}, row, 0, true) == View::npos;
}

// Last line of the quoted value at pos: the last of all when its end doesn't fit.
SettingLine quotedSettingEnd(View input, SettingLine row, size_t pos) {
    const char quote = row.text[pos];
    const auto stop = delimitedSettingEnd(input, row, pos);
    const View rest = row.text.substr(std::min(stop, row.text.size()));
    if (settingValueEnded(rest, 0) && !startsSecret(row.text) && std::count(rest.begin(), rest.end(), quote) % 2 == 0) {
        return row;
    }
    while (row.next < input.size()) row = settingLine(input, row.next);
    return row;
}

SettingLine settingEnd(View input, SettingLine first, View value) {
    SettingLine last = first;
    if (hasSuffix(value, "\\")) {
        while (last.next < input.size() && hasSuffix(last.text, "\\")) {
            const auto next = settingLine(input, last.next);
            if (startsSecret(next.text)) break;
            last = next;
        }
        return last;
    }
    const auto quote = value.substr(0, 3);
    if (quote == "\"\"\"" || quote == "\'\'\'") {
        if (value.find(quote, 3) != View::npos) return first;
        while (last.next < input.size()) {
            last = settingLine(input, last.next);
            if (last.text.find(quote) == View::npos) continue;
            const Setting opened = readSetting(last.text);
            if (opened.name.empty() || last.text.substr(opened.start, 3) != quote) break;
            // This opens another block, so the first never closed.
            while (last.next < input.size()) last = settingLine(input, last.next);
        }
        return last;
    }
    if (opensQuote(value)) return quotedSettingEnd(input, first, first.text.size() - value.size());
    if (!value.empty() && value.front() == '[') {
        delimitedSettingEnd(input, last, first.text.size() - value.size());
        return last;
    }
    const auto indent = first.text.find_first_not_of(" \t");
    const auto column = nameColumn(first.text);
    const bool levelList = first.text[indent] != '-' && (value.empty() || value.substr(0, 2) == "# ");
    for (size_t pos = first.next; pos < input.size();) {
        const auto next = settingLine(input, pos);
        pos = next.next;
        const auto level = next.text.find_first_not_of(" \t");
        if (level == View::npos) continue;
        const View body = next.text.substr(level);
        if (!headingGroup(sectionHeading(next.text)).empty()) break;
        const bool list = body == "-" || body.substr(0, 2) == "- ";
        if (level < indent || (level == indent && !(list && levelList))) break;
        if (level <= column && body.front() != '-' && childSetting(body)) break;  // the list item's next setting
        if (last.next == first.next && trimSetting(value, " \t\"'").empty() && childSetting(body)) break;
        last = next;
        const Setting found = readSetting(next.text);
        const auto opened = found.name.empty() ? next.text.find_first_not_of("- \t", level) : found.start;
        if (opened != View::npos && opensQuote(next.text.substr(opened))) {
            last = quotedSettingEnd(input, next, opened);
            pos = last.next;
        }
    }
    return last;
}

// The comment that starts at pos, its marks blanked out to keep every offset.
std::string commentText(View input, size_t pos) {
    std::string out;
    while (pos < input.size()) {
        const auto row = settingLine(input, pos);
        const auto [mark, end] = commentMarks(row.text);
        if (mark == end && !trimSetting(row.text, " \t").empty()) break;
        out += row.text.substr(0, mark);
        out.append(end - mark, ' ');
        out += input.substr(pos + end, row.next - pos - end);
        pos = row.next;
    }
    return out;
}

// One word or quoted string, maybe with a note; not a sentence.
bool oneValue(View text) {
    if (text.find("-----BEGIN ") != View::npos) return true;
    const auto first = text.find_first_not_of("- \t");
    if (first == View::npos) return true;
    text.remove_prefix(first);
    size_t end = 0;
    if (settingQuote(text[0])) {
        end = text.find(text[0], 1);
        if (end == View::npos) return true;
        ++end;
    } else {
        end = std::min(text.find_first_of(" \t"), text.size());
    }
    const auto rest = text.find_first_not_of(" \t,;", end);
    return rest == View::npos || text[rest] == '#';
}

// True when a sentence, not a value, starts below a commented-out name.
bool explains(View input, size_t pos, size_t end) {
    while (pos < end) {
        const auto row = settingLine(input, pos);
        if (!trimSetting(row.text, " \t").empty()) return !oneValue(row.text);
        pos = row.next;
    }
    return true;
}

// The commented-out "api_keys:" or "[tokens]" a commented line is below.
class CommentedGroup {
public:
    std::string name;

    // Read the next line: true when it is a comment in the group's first level.
    bool holds(View line) {
        line = withoutBom(line);
        const auto [mark, end] = commentMarks(line);
        if (mark == end) {
            if (!trimSetting(line, " \t").empty()) name.clear();
            return false;
        }
        const View heading = sectionHeading(line.substr(end));
        if (!heading.empty()) {
            name = headingGroup(heading);
            indent_ = View::npos;
            return false;
        }
        const auto column = line.find_first_not_of(" \t", end);
        if (column == View::npos) return false;
        if (indent_ != View::npos && column <= indent_) name.clear();
        if (child_ == View::npos) child_ = column;
        return !name.empty() && (indent_ == View::npos || column == child_);
    }

    bool belowHeading() const { return indent_ == View::npos; }

    void open(const std::string& group, View line) {
        line = withoutBom(line);
        name = group;
        child_ = View::npos;
        indent_ = std::min(line.find_first_not_of(" \t-", commentMarks(line).second), line.size());
    }

private:
    static View withoutBom(View line) { return line.substr(0, 3) == "\xEF\xBB\xBF" ? line.substr(3) : line; }
    size_t indent_ = View::npos, child_ = View::npos;  // no indent: below a heading
};

bool atLineEnd(View text, size_t pos) { return pos >= text.size() || text[pos] == '\r' || text[pos] == '\n'; }

size_t lineEnd(View text, size_t pos) { return std::min(text.find_first_of("\r\n", pos), text.size()); }

struct ListItem {
    size_t at = View::npos;
    bool marked = false;  // by "- "
};

// The list item below the line that ends at pos.
ListItem nextListItem(View text, size_t pos) {
    for (int rows = 0; rows < 100 && pos < text.size(); ++rows) {
        pos += text.substr(pos, 2) == "\r\n" ? 2 : 1;
        skipSettingSpace(text, pos);
        const bool comment = pos < text.size() && View("#;!").find(text[pos]) != View::npos;
        if (comment) pos = std::min(text.find_first_not_of("#;! \t", pos), text.size());
        if (pos + 1 < text.size() && text[pos] == '-' && settingSpace(text[pos + 1])) {
            skipSettingSpace(text, ++pos);
            return {pos, true};
        }
        if (pos < text.size() && settingQuote(text[pos])) return {pos, false};
        if (!comment && !atLineEnd(text, pos)) break;
        pos = lineEnd(text, pos);
    }
    return {};
}

// True when text ends in the "- " of a list item, and maybe a quote.
bool endsInItemMark(View text) {
    if (!text.empty() && settingQuote(text.back())) text.remove_suffix(1);
    const auto dash = text.find_last_not_of(" \t");
    if (dash == View::npos || dash + 1 == text.size() || text[dash] != '-') return false;
    return dash == 0 || View(" \t#;!").find(text[dash - 1]) != View::npos;
}

// True when text ends inside "[" and outside a quoted string.
bool inOpenList(View text) {
    int depth = 0;
    for (size_t i = 0; i < text.size(); ++i) {
        const char c = text[i];
        if (c == '[') ++depth;
        else if (c == ']') --depth;
        else if (settingQuote(c) && (i == 0 || View(" \t[,").find(text[i - 1]) != View::npos)) {
            for (++i; i < text.size() && text[i] != c; ++i) {
                if (text[i] == '\\') ++i;
            }
            if (i >= text.size()) return false;
        }
    }
    return depth > 0;
}

// Where the template such as {{ name }}, ${NAME} or $(command) that starts at pos ends, or npos.
size_t flagTemplateEnd(View text, size_t pos) {
    const auto at = [&](size_t i) { return i < text.size() ? text[i] : '\0'; };
    size_t end = View::npos;
    const auto closes = [&](size_t from, const char* stops, View close) {
        const auto stop = text.find_first_of(stops, from);
        if (stop != View::npos && text.substr(stop, close.size()) == close) end = stop + close.size();
    };
    if (at(pos) == '<') {
        closes(pos + 1, "<>", ">");
    } else if (at(pos) == '%' || at(pos) == '$') {
        if (at(pos + 1) == '(') closes(pos + 2, "()", ")");
        if (at(pos) == '%' && end != View::npos) end = at(end) == 's' || at(end) == 'd' ? end + 1 : View::npos;
    }
    const auto brace = pos + (at(pos) == '$' ? 1 : 0);
    if (at(brace) == '{') {
        if (at(brace + 1) == '{') closes(brace + 2, "{}", "}}");
        else closes(brace + 1, "{}", "}");
    }
    if (end < text.size() && View(" \t,;\"'`])}").find(text[end]) == View::npos) return View::npos;
    return end;
}

// {{ name }} or ${{ name }}, without a value of its own such as a default.
bool namedTemplate(View value) {
    if (value.substr(0, 1) == "$") value.remove_prefix(1);
    return value.size() >= 4 && value.substr(0, 2) == "{{" && value.find_first_of("{}\"'", 2) == value.size() - 2 &&
           hasSuffix(value, "}}");
}

// What follows a flag in a sentence: "use --password to set it".
bool sentenceWord(View value) {
    static const std::set<std::string> words = {
        "a",    "an",     "and",  "are", "as",        "at",   "but",  "by",  "can",  "flag", "for",
        "from", "has",    "if",   "in",  "instead",   "is",   "isn't", "it", "must", "not",  "of",
        "option", "or",   "parameter", "so", "that",  "the",  "then", "to",  "was",  "when", "which",
        "will", "with"};
    while (!value.empty() && View(".,:;").find(value.back()) != View::npos) value.remove_suffix(1);
    return words.count(lowerCopy(std::string(value))) > 0;
}

// Where the value after a command-line flag is, or an empty range. It follows on the
// same line, which ends at rowEnd, or is the list's next item.
std::pair<size_t, size_t> flagValue(View text, size_t flag, size_t nameEnd, size_t rowEnd) {
    const auto from = flag > 1024 ? flag - 1024 : 0;
    View before = text.substr(from, flag - from);
    before.remove_prefix(before.find_last_of("\r\n") + 1);  // npos + 1 is 0
    size_t pos = nameEnd;
    const bool quoted = pos < text.size() && settingQuote(text[pos]);
    if (quoted) ++pos;
    const bool inList = !quoted && inOpenList(before);
    const auto gap = pos;
    skipSettingSpace(text, pos);
    const bool comma = pos < text.size() && text[pos] == ',';
    if (comma) skipSettingSpace(text, ++pos);
    if (pos + 1 < text.size() && text[pos] == '\\' && atLineEnd(text, pos + 1)) {
        pos += text.substr(pos + 1, 2) == "\r\n" ? 3 : 2;
        pos = std::min(text.find_first_not_of("#;! \t", pos), text.size());
    }
    if ((pos == gap && !atLineEnd(text, pos)) || (comma && !quoted && !inList)) return {};
    bool item = false;
    if (atLineEnd(text, pos) || text[pos] == '#') {
        item = endsInItemMark(before);
        if (!item && !comma) return {};
        const auto next = nextListItem(text, rowEnd);
        if (next.at == View::npos || next.marked != item) return {};
        pos = next.at;
    }
    if (pos > rowEnd) rowEnd = lineEnd(text, pos);
    const View row = text.substr(0, rowEnd);
    auto quote = pos;
    while (quote < rowEnd && row[quote] == '\\') ++quote;
    if (quote < rowEnd && settingQuote(row[quote])) {
        const View mark = row.substr(pos, quote + 1 - pos);
        pos = quote + 1;
        return {pos, std::min(row.find(mark, pos), rowEnd)};
    }
    if (const auto end = flagTemplateEnd(row, pos); end != View::npos) return {pos, end};
    auto end = pos;
    if (item) {
        while (end < rowEnd) {
            auto next = end;
            skipSettingSpace(row, next);
            if (next == rowEnd || (next > end && row[next] == '#')) break;
            end = next + 1;
        }
        if (row.substr(pos, end - pos).find(": ") != View::npos) return {};
        return {pos, end};
    }
    for (; end < rowEnd && !settingSpace(row[end]); ++end) {
        if (inList ? row[end] == ',' || row[end] == ']'
                   : (settingQuote(row[end]) || row[end] == '`') &&
                         (end + 1 == rowEnd || View(" \t,;])}").find(row[end + 1]) != View::npos)) break;
    }
    return {pos, end};
}

// Mask "--password VALUE", also as two items of a list.
std::string maskFlagValues(const std::string& masked) {
    const View text(masked);
    std::string out;
    size_t copied = 0, rowEnd = 0;
    for (size_t flag = 0; (flag = text.find('-', flag)) != View::npos;) {
        auto pos = flag + 1;
        const bool inWord = flag && (isWord(text[flag - 1]) || text[flag - 1] == '-');
        if (pos < text.size() && text[pos] == '-') ++pos;
        const auto first = pos;
        if (!inWord && pos < text.size() && isAlpha(text[pos])) {
            while (pos < text.size() && (isWord(text[pos]) || text[pos] == '.' || text[pos] == '-')) ++pos;
        }
        const auto start = flag;
        flag = pos;
        const View name = text.substr(first, pos - first);
        if (start < copied || !secretSettingName(name) || name.substr(0, 3) == "no-") continue;
        if (rowEnd < pos) rowEnd = lineEnd(text, pos);
        const auto [at, end] = flagValue(text, start, pos, rowEnd);
        const View value = text.substr(at, end - at);
        if (value.substr(0, 1) == "-" || value.substr(0, 2) == "$(" || sentenceWord(value) || namedTemplate(value)) {
            continue;
        }
        // {{ pw | default('x') }} holds a value of its own.
        const bool own = value.find("{{") != View::npos && value.find_first_of("\"'") != View::npos;
        if (!own && !secretSettingValue(lowerCopy(std::string(name)), value)) continue;
        out += text.substr(copied, at - copied);
        out += kRedacted;
        copied = end;
    }
    out += text.substr(copied);
    return out;
}

}  // namespace

std::string redactConfigSecrets(const std::string& text, bool keepLines) {
    // The scan is the same either way, so keepLines never shows more: the lines a key or a value
    // gave up are put back afterwards.
    KeyBreaks keyBreaks;
    const std::string masked = maskFlagValues(maskFileText(text, keepLines ? &keyBreaks : nullptr));
    const View input(masked);
    std::string out;
    out.reserve(input.size());
    // After "- name: DB_PASSWORD" comes "value: ...", maybe past other settings.
    bool namesValue = false;
    size_t labelColumn = 0;
    std::string group;
    size_t groupIndent = View::npos, childIndent = View::npos;
    std::string comment;  // the comment read last, which starts at commentAt
    size_t commentAt = 0;
    CommentedGroup commentedGroup;
    size_t listEnd = 0, listTried = 0;  // the lines before listEnd are inside an open list
    size_t row = 0;       // the line of `input` the loop is at
    size_t written = 0;   // where this pass of the loop began in `out`
    size_t passStart = 0;
    const auto restoreLines = [&](const SettingLine& last) {
        if (!keepLines) return;
        std::vector<std::string> gone;
        size_t lines = 0;
        for (size_t at = passStart; at < last.next; ++lines) {
            const auto held = keyBreaks.find(row + lines);
            if (held != keyBreaks.end()) gone.insert(gone.end(), held->second.begin(), held->second.end());
            const auto read = settingLine(input, at);
            at = read.next;
            if (at < last.next) gone.emplace_back(read.ending);
        }
        // A pass that wrote several lines itself needs only the missing ones.
        for (size_t at = written; at < out.size() && !gone.empty();) {
            const auto shown = settingLine(out, at);
            if (shown.ending.empty()) break;
            gone.erase(gone.begin());
            at = shown.next;
        }
        for (const auto& lineBreak : gone) out += lineBreak + kHiddenRest;
        row += lines;
    };
    for (size_t offset = 0; offset < input.size();) {
        passStart = offset;
        written = out.size();
        auto current = settingLine(input, offset);
        const View line = current.text;
        Setting item = readSetting(line);
        const bool commentHeld = commentedGroup.holds(line);
        const View body = trimSetting(line, " \t");
        const auto indent = line.find_first_not_of(" \t");
        if (!body.empty() && !item.commented) {
            const View heading = offset < listEnd ? View{} : sectionHeading(line);
            if (!heading.empty()) {
                group = headingGroup(heading);
                groupIndent = childIndent = View::npos;  // INI/TOML section
                namesValue = false;
                if (headingHoldsSecret(line, item)) {
                    out += line.substr(0, item.start);
                    out += kRedacted;
                } else {
                    appendInlineSettings(out, input, current, 0);
                }
                restoreLines(current);
                out += current.ending;
                offset = current.next;
                continue;
            }
            const size_t opens = item.start < line.size() && !item.name.empty() ? item.start : nameColumn(line);
            if (offset >= std::max(listEnd, listTried) && opens < line.size() && line[opens] == '[') {
                listEnd = closedListEnd(input, current, opens, listTried);
            }
            if (groupIndent != View::npos && indent <= groupIndent) group.clear();
            else if (childIndent == View::npos) childIndent = indent;
        }
        // "- x" below a heading such as [tokens].
        size_t itemStart = nameColumn(line);
        bool listed = !group.empty() && groupIndent == View::npos && !item.commented &&
                      (body.substr(0, 2) == "- " || body.substr(0, 2) == "-\t");
        if (commentHeld && commentedGroup.belowHeading()) {
            const auto marks = std::min(line.find_first_not_of("#;! \t", commentMarks(line).second), line.size());
            itemStart = marks + nameColumn(line.substr(marks));
            listed = itemStart > marks && oneValue(line.substr(itemStart));
        }
        if (listed) item = {{}, itemStart, item.commented};
        const auto lower = lowerCopy(std::string(item.name));
        const View value = line.substr(item.start);
        const bool below = groupIndent == View::npos || indent == childIndent;  // a heading's settings can sit anywhere
        const bool inGroup = !item.name.empty() && ((!group.empty() && below) || commentHeld) && body.front() != '-' &&
                             !(item.commented && !oneValue(value));
        const std::string label = !(inGroup || listed) ? lower : commentHeld ? commentedGroup.name : group;
        const bool secret = inGroup || listed || secretSettingName(item.name) || (namesValue && lower == "value");
        const bool plural = secretGroup(lower);
        const bool heads = plural && (value.empty() || trimSetting(value, " \t") == "{");
        if (heads && item.commented) {
            commentedGroup.open(lower, line);
        } else if (heads) {
            group = lower;
            groupIndent = line.find_first_not_of(" \t-");
            childIndent = View::npos;
        }
        const bool labelLine = lower == "name" || lower == "key";
        if (labelLine && secretSettingName(trimSetting(value))) {
            namesValue = true;
            labelColumn = nameColumn(line);
        } else if (!body.empty() && View("#;![").find(body.front()) == View::npos) {
            // Another name, the next list item or the end of this one.
            if (labelLine || body.front() == '-' || indent < labelColumn) namesValue = false;
        }
        const bool present = !trimSetting(value).empty();
        if (secret && opensSettingMap(value)) {
            appendInlineSettings(out, input, current, item.start, plural ? lower : "");
        } else if (!secret || (present && !secretSettingValue(label, value, inGroup || listed) &&
                               !opensQuote(value))) {
            appendInlineSettings(out, input, current, 0);
        } else {
            auto last = current;
            if (item.commented) {
                if (offset >= commentAt + comment.size()) {
                    comment = commentText(input, offset);
                    commentAt = offset;
                }
                const auto first = settingLine(comment, offset - commentAt);
                const auto end = settingEnd(comment, first, first.text.substr(item.start));
                if (present || !explains(comment, first.next, end.next)) {
                    last = {{}, end.ending, commentAt + end.next};
                }
            } else {
                last = settingEnd(input, current, value);
            }
            if (present || last.next != current.next) {
                out += line.substr(0, item.start);
                out += kRedacted;
            } else {
                out += line;
            }
            current = last;
        }
        restoreLines(current);
        out += current.ending;
        offset = current.next;
    }
    if (keepLines && !keyBreaks.empty()) {
        for (size_t at = 0; (at = out.find(kRedactedKey, at)) != std::string::npos;) out.replace(at, std::strlen(kRedactedKey), kRedacted);
    }
    return out;
}

bool holdsCredentials(const std::string& text) { return !text.empty() && redactFileText(text) != text; }

bool isCredentialFileName(const std::string& name) {
#ifdef _WIN32
    const std::string lowered = lowerCopy(detail::windowsOpenedName(name));
#else
    const std::string lowered = lowerCopy(name);
#endif
    return credentialFileNames().count(lowered) > 0 || credentialFileExtensions().count(extensionOf(lowered)) > 0 ||
           isEnvironmentVariant(lowered) || isTerraformState(lowered);
}

bool isCredentialSettingsName(const std::string& name) {
#ifdef _WIN32
    const std::string lowered = lowerCopy(detail::windowsOpenedName(name));
#else
    const std::string lowered = lowerCopy(name);
#endif
    static const std::set<std::string> settings = {
        ".env",         "credentials.json", "service_account.json", "secrets.json", "secrets.yaml",
        "secrets.yml",  "secrets.toml",     "secrets.ini",          "secrets.env",  "secrets.properties",
        ".dockercfg",   ".pypirc"};
    return settings.count(lowered) > 0 || isEnvironmentVariant(lowered) || isTerraformState(lowered) ||
           isBareCredentialName(lowered);
}

const char* const kHiddenValue = "[hidden]";
const char* const kHiddenRest = "[rest of value hidden]";

namespace {
constexpr const char* kHiddenSettingLine = "[line hidden]";

struct NamedSetting {
    std::size_t from = 0;   // where the name starts
    std::size_t end = 0;    // just past the separator
    char separator = 0;     // '=' or ':'; 0 when the line names no setting
};

// The setting `line` names. A name is one plain word, so no part of a value is taken for one.
NamedSetting namedSetting(const std::string& line) {
    constexpr std::size_t kLongestName = 64;
    const auto blank = [&](std::size_t at) { return at < line.size() && (line[at] == ' ' || line[at] == '\t'); };
    std::size_t pos = 0;
    while (blank(pos)) ++pos;
    if (line.compare(pos, 7, "export ") == 0) pos += 7;
    else if (line.compare(pos, 2, "- ") == 0) pos += 2;
    while (blank(pos)) ++pos;
    const char quote = pos < line.size() && (line[pos] == '"' || line[pos] == '\'') ? line[pos++] : '\0';
    const std::size_t from = pos;
    while (pos < line.size() && (isWord(line[pos]) || line[pos] == '.' || line[pos] == '-')) ++pos;
    if (pos == from || pos - from > kLongestName || isDigit(line[from])) return {};
    if (looksGenerated(line, from, pos)) return {};
    if (quote && (pos >= line.size() || line[pos++] != quote)) return {};
    while (blank(pos)) ++pos;
    if (pos >= line.size() || (line[pos] != '=' && line[pos] != ':')) return {};
    // "host:port" in a list is a value; YAML and JSON names take a space or the line's end.
    if (line[pos] == ':' && pos + 1 < line.size() && !blank(pos + 1)) return {};
    if (line[pos] == '=' && pos + 1 < line.size() && line[pos + 1] == '=') return {};  // base64 padding
    return {from, pos + 1, line[pos]};
}

std::size_t indentOf(const std::string& line) { return std::min(line.find_first_not_of(" \t"), line.size()); }

// The quote that ends the string `value` opens, when that isn't on its own line; else "".
std::string quoteLeftOpen(const std::string& value) {
    if (value.empty() || (value[0] != '"' && value[0] != '\'')) return "";
    const std::string triple(3, value[0]);
    if (value.compare(0, 3, triple) == 0) return value.find(triple, 3) == std::string::npos ? triple : "";
    for (std::size_t i = 1; i < value.size(); ++i) {
        if (value[i] == '\\' && value[0] == '"') ++i;
        else if (value[i] == value[0]) return "";
    }
    return std::string(1, value[0]);
}

bool closesQuote(const std::string& line, const std::string& quote) {
    for (std::size_t i = 0; i < line.size(); ++i) {
        if (line[i] == '\\' && quote[0] == '"') ++i;
        else if (line.compare(i, quote.size(), quote) == 0) return true;
    }
    return false;
}
}  // namespace

std::string credentialSettingNames(const std::string& text) {
    std::vector<std::string> lines;
    for (std::size_t at = 0; at < text.size();) {
        const std::size_t end = std::min(text.find_first_of("\r\n", at), text.size());
        lines.push_back(text.substr(at, end - at));
        at = end + (text.compare(end, 2, "\r\n") == 0 ? 2 : 1);
    }
    std::string out;
    char style = 0;                               // the separator this file uses
    std::string openQuote;                        // inside a value that runs over several lines
    bool afterUnknown = false;                    // the line above may be part of a value
    std::size_t blockIndent = std::string::npos;  // lines deeper than this belong to the value above
    for (std::size_t i = 0; i < lines.size(); ++i) {
        const std::string& line = lines[i];
        if (i) out += '\n';
        const std::size_t indent = indentOf(line);
        if (indent == line.size()) {
            out += line;  // Keep whitespace-only rows in sync for whole-block edits.
            afterUnknown = false;
            continue;
        }
        if (!openQuote.empty()) {
            if (closesQuote(line, openQuote)) openQuote.clear();
            out += kHiddenRest;
            continue;
        }
        if (blockIndent != std::string::npos && indent > blockIndent) {
            out += kHiddenRest;
            continue;
        }
        blockIndent = std::string::npos;
        if (line.find_first_not_of("{}[], \t") == std::string::npos) {
            out += line;
            continue;
        }
        const NamedSetting setting = namedSetting(line);
        std::string value =
            setting.separator ? line.substr(std::min(line.find_first_not_of(" \t", setting.end), line.size())) : "";
        while (!value.empty() && isSpace(value.back())) value.pop_back();
        // "QmFzZTY0=" below an unknown line is the end of a key, not a name.
        const bool keyTail = setting.separator == '=' && value.empty() && afterUnknown;
        if (setting.separator && !keyTail && (!style || style == setting.separator)) {
            style = setting.separator;
            afterUnknown = false;
            out.append(line, 0, setting.end);
            if (value.empty()) continue;
            // An opening bracket alone is structure, not a value.
            if (value == "{" || value == "[" || value == "{}" || value == "[]" || value == "{}," || value == "[],") {
                out += " " + value;
                continue;
            }
            if (style == '=' && setting.end < line.size() && !isSpace(line[setting.end])) out += kHiddenValue;
            else out += std::string(" ") + kHiddenValue;
            // JSON's comma is kept, so a line written back in its place stays valid.
            if (value.back() == ',' && setting.from > 0 && line[setting.from - 1] == '"') out += ',';
            openQuote = quoteLeftOpen(value);
            blockIndent = setting.from;
            // A value cut with a backslash goes on below, whatever the indent.
            while (openQuote.empty() && !lines[i].empty() && lines[i].back() == '\\' && i + 1 < lines.size()) {
                ++i;
                out += std::string("\n") + kHiddenRest;
            }
            continue;
        }
        // [section]: a heading of plain words.
        const std::string word = line.substr(indent);
        if (word.size() > 2 && word.size() <= 66 && word.front() == '[' && word.back() == ']' &&
            std::all_of(word.begin() + 1, word.end() - 1,
                        [](char c) { return isWord(c) || c == '.' || c == '-' || c == ' '; }) &&
            !looksGenerated(word, 1, word.size() - 1)) {
            out += line;
            continue;
        }
        out += kHiddenSettingLine;
        afterUnknown = line[indent] != '#' && line[indent] != ';';
    }
    if (!text.empty() && (text.back() == '\n' || text.back() == '\r')) out += '\n';
    return out;
}

namespace {
// A path as compared with a folder: absolute, `.` and `..` resolved, '/' separators, and on
// Windows and macOS (case-insensitive file systems) in lower case.
std::string comparablePath(const std::filesystem::path& p) {
    std::string s = p.lexically_normal().generic_u8string();
    while (s.size() > 1 && s.back() == '/') s.pop_back();
#if defined(_WIN32) || defined(__APPLE__)
    s = lowerCopy(s);
#endif
    return s;
}

bool isWithin(const std::string& path, const std::string& folder) {
    return path == folder || (path.size() > folder.size() && path.compare(0, folder.size(), folder) == 0 &&
                              path[folder.size()] == '/');
}
}  // namespace

std::string credentialFolderOf(const std::string& path, bool bySpelling) {
    namespace fs = std::filesystem;
    const std::string home = paths::homeDir();
    if (home.empty() || path.empty()) return "";
    std::error_code ec;
    const fs::path given = fs::absolute(fs::u8path(paths::expandUser(path)), ec);
    if (ec) return "";
    std::vector<std::string> forms = {comparablePath(given)};
    if (!bySpelling) {
        const fs::path real = fs::weakly_canonical(given, ec);
        if (!ec) forms.push_back(comparablePath(real));
    }
    // Python's list in gaia.security._secret_directories.
    static const std::vector<std::vector<const char*>> folders = {
        {".ssh"}, {".gnupg"}, {".aws"}, {".azure"}, {".kube"}, {".docker"},
        {".config", "gcloud"}, {"AppData", "Roaming", "gcloud"}};
    for (const auto& parts : folders) {
        fs::path folder = fs::u8path(home);
        for (const char* part : parts) folder /= fs::u8path(part);
        std::vector<std::string> folderForms = {comparablePath(folder)};
        const fs::path realFolder = fs::weakly_canonical(folder, ec);
        if (!ec) folderForms.push_back(comparablePath(realFolder));
        for (const auto& f : folderForms) {
            for (const auto& p : forms) {
                if (isWithin(p, f)) return folder.u8string();
            }
        }
    }
    return "";
}

bool isCredentialSettingsFile(const std::string& path) {
    namespace fs = std::filesystem;
    std::error_code ec;
    const fs::path real = fs::weakly_canonical(fs::u8path(path), ec);
    return !ec && isCredentialSettingsName(real.filename().u8string()) && credentialFolderOf(path).empty();
}

std::string credentialFileReason(const std::string& path, bool bySpelling) {
    namespace fs = std::filesystem;
    const fs::path given = fs::u8path(path);
    std::error_code ec;
    const fs::path real = bySpelling ? given : fs::weakly_canonical(given, ec);
    const std::string name = (ec ? given : real).filename().u8string();
    std::error_code fileEc;
    const bool bareName =
        isBareCredentialName(lowerCopy(name)) && !bySpelling && fs::is_regular_file(real, fileEc) && !fileEc;
    if (isCredentialFileName(name) || bareName) {
        const std::string why = "'" + name + "' holds credentials, keys or secrets, so ";
        if (isCredentialSettingsName(name) && credentialFolderOf(path, bySpelling).empty()) {
            return why + "its values stay hidden. file_read shows its setting names, and file_edit or file_write "
                   "with append can change or add a line. If a value itself is needed, tell the user which "
                   "setting it is; they can open the file themselves.";
        }
        return why + "the agent may not read or change it. Tell the user what you needed it for; they can open "
               "it themselves.";
    }
    const std::string folder = credentialFolderOf(path, bySpelling);
    if (folder.empty()) return "";
    return "'" + path + "' is inside " + folder + ", which holds credentials and tool configuration, so the agent "
           "may not read or change it. Open it yourself if you need its contents.";
}

std::string maskCredentialFileLines(const std::string& text) {
    std::string out;
    std::size_t copied = 0;
    std::size_t lineStart = 0;
    while (lineStart < text.size()) {
        std::size_t lineEnd = text.find_first_of("\r\n", lineStart);
        if (lineEnd == std::string::npos) lineEnd = text.size();
        std::size_t next = lineEnd;
        if (next < text.size()) next += (text[next] == '\r' && next + 1 < text.size() && text[next + 1] == '\n') ? 2 : 1;
        if (lineEnd > lineStart) {
            const std::string line = text.substr(lineStart, lineEnd - lineStart);
            const std::size_t keep = credentialPrefixEnd(line);
            if (keep != std::string::npos) {
                out.append(text, copied, lineStart - copied);
                out.append(line, 0, keep);
                out += kHiddenLine;
                copied = lineEnd;
            }
        }
        lineStart = next;
    }
    if (copied == 0) return text;
    out.append(text, copied, std::string::npos);
    return out;
}

json redactToolOutput(json value) {
    mapStrings(value, maskCommandOutput);
    return value;
}

json redactFileContent(json value) {
    mapStrings(value, redactFileText);
    return value;
}

json redactToolResult(const std::string& tool, json value) {
    static const std::set<std::string> printsCommandOutput = {"bash_execute", "wait_for_condition", "git_status",
                                                              "git_diff", "git_log", "git_show"};
    return printsCommandOutput.count(tool) > 0 ? redactToolOutput(std::move(value))
                                               : redactFileContent(std::move(value));
}

}  // namespace gaia
