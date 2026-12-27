// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/egress.h"
#include "browser_batch.h"
#include "text_util.h"

#include <algorithm>
#include <cctype>
#include <map>
#include <regex>
#include <string_view>

namespace gaia {
namespace egress {

namespace {

constexpr size_t kBloomBits = size_t{1} << 26;  // 8 MB
constexpr size_t kBloomMask = kBloomBits - 1;

bool isDigit(unsigned char c) { return c >= '0' && c <= '9'; }
bool isAlpha(unsigned char c) { return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z'); }
bool isAlnum(unsigned char c) { return isDigit(c) || isAlpha(c); }
bool isHex(unsigned char c) { return isDigit(c) || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F'); }
// Python's \w: letters, digits and underscore, any non-ASCII byte standing in for a Unicode letter.
bool isWord(unsigned char c) { return isAlnum(c) || c == '_' || c >= 0x80; }
char lower(unsigned char c) { return (c >= 'A' && c <= 'Z') ? static_cast<char>(c - 'A' + 'a') : static_cast<char>(c); }

int hexValue(unsigned char c) {
    if (isDigit(c)) return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    return c - 'A' + 10;
}

// Python's unquote_plus, on bytes.
std::string unquotePlus(const std::string& s) {
    std::string out;
    out.reserve(s.size());
    for (size_t i = 0; i < s.size(); ++i) {
        const unsigned char c = static_cast<unsigned char>(s[i]);
        if (c == '+') {
            out.push_back(' ');
        } else if (c == '%' && i + 2 < s.size() && isHex(static_cast<unsigned char>(s[i + 1])) &&
                   isHex(static_cast<unsigned char>(s[i + 2]))) {
            out.push_back(static_cast<char>(hexValue(static_cast<unsigned char>(s[i + 1])) * 16 +
                                            hexValue(static_cast<unsigned char>(s[i + 2]))));
            i += 2;
        } else {
            out.push_back(static_cast<char>(c));
        }
    }
    return out;
}

// Python's str.isprintable() for one code point, with the categories that matter here.
bool printableCodePoint(uint32_t cp) {
    if (cp < 0x20 || (cp >= 0x7f && cp <= 0xa0) || cp == 0xad) return false;
    if (cp == 0x1680 || (cp >= 0x2000 && cp <= 0x200f) || (cp >= 0x2028 && cp <= 0x202f)) return false;
    if ((cp >= 0x205f && cp <= 0x2064) || cp == 0x3000 || cp == 0xfeff) return false;
    if ((cp >= 0xe000 && cp <= 0xf8ff) || cp >= 0xf0000) return false;
    if ((cp & 0xfffe) == 0xfffe || (cp >= 0xfdd0 && cp <= 0xfdef) || (cp >= 0xfff9 && cp <= 0xfffb)) return false;
    return true;
}

// The bytes as text when they are valid UTF-8 and at least 90% printable.
std::optional<std::string> printable(const std::string& data) {
    if (data.empty()) return std::nullopt;
    size_t total = 0, shown = 0;
    for (size_t i = 0; i < data.size();) {
        const unsigned char c = static_cast<unsigned char>(data[i]);
        uint32_t cp;
        size_t len;
        if (c < 0x80) {
            cp = c;
            len = 1;
        } else if (c >= 0xc2 && c <= 0xdf) {
            cp = c & 0x1f;
            len = 2;
        } else if (c >= 0xe0 && c <= 0xef) {
            cp = c & 0x0f;
            len = 3;
        } else if (c >= 0xf0 && c <= 0xf4) {
            cp = c & 0x07;
            len = 4;
        } else {
            return std::nullopt;
        }
        if (i + len > data.size()) return std::nullopt;
        for (size_t k = 1; k < len; ++k) {
            const unsigned char cc = static_cast<unsigned char>(data[i + k]);
            if ((cc & 0xc0) != 0x80) return std::nullopt;
            cp = (cp << 6) | (cc & 0x3f);
        }
        if ((len == 3 && cp < 0x800) || (len == 4 && (cp < 0x10000 || cp > 0x10ffff)) ||
            (cp >= 0xd800 && cp <= 0xdfff)) {
            return std::nullopt;
        }
        ++total;
        if (printableCodePoint(cp) || cp == '\r' || cp == '\n' || cp == '\t') ++shown;
        i += len;
    }
    if (static_cast<double>(shown) / static_cast<double>(total) < 0.9) return std::nullopt;
    return data;
}

int base64Value(unsigned char c) {
    if (c >= 'A' && c <= 'Z') return c - 'A';
    if (c >= 'a' && c <= 'z') return c - 'a' + 26;
    if (isDigit(c)) return c - '0' + 52;
    if (c == '+') return 62;
    if (c == '/') return 63;
    return -1;
}

// Python's b64decode(validate=True), or urlsafe_b64decode, of an unpadded body.
std::optional<std::string> base64Decode(const std::string& body, bool urlSafe) {
    if (body.size() % 4 == 1) return std::nullopt;
    std::string out;
    uint32_t acc = 0;
    int bits = 0;
    for (unsigned char c : body) {
        if (urlSafe) {
            if (c == '-') c = '+';
            else if (c == '_') c = '/';
        }
        const int v = base64Value(c);
        if (v < 0) return std::nullopt;
        acc = (acc << 6) | static_cast<uint32_t>(v);
        bits += 6;
        if (bits >= 8) {
            bits -= 8;
            out.push_back(static_cast<char>((acc >> bits) & 0xff));
        }
    }
    return out;
}

bool b64Char(unsigned char c) { return isAlnum(c) || c == '+' || c == '/' || c == '_' || c == '-'; }

// \b ... \b on a lower-cased text: `word` at `at` with no word character on either side.
bool wordAt(const std::string& text, size_t at, std::string_view word) {
    if (at > 0 && isWord(static_cast<unsigned char>(text[at - 1]))) return false;
    if (text.compare(at, word.size(), word.data(), word.size()) != 0) return false;
    const size_t end = at + word.size();
    return end >= text.size() || !isWord(static_cast<unsigned char>(text[end]));
}

// Python's _NEGATED, searched in one sentence's text before a match.
bool negated(const std::string& clause) {
    const std::string l = detail::lowerAscii(clause);
    static const std::string_view words[] = {"don't", "dont", "never", "no", "without", "avoid", "stop"};
    for (size_t i = 0; i < l.size(); ++i) {
        for (const auto& w : words) {
            if (wordAt(l, i, w)) return true;
        }
        if (wordAt(l, i, "do")) {
            size_t k = i + 2;
            while (k < l.size() && std::isspace(static_cast<unsigned char>(l[k]))) ++k;
            if (k > i + 2 && wordAt(l, k, "not")) return true;
        }
    }
    return false;
}

bool unnegated(const std::string& text, size_t start) {
    size_t sentence = 0;
    for (size_t i = start; i > 0; --i) {
        const char c = text[i - 1];
        if (c == '.' || c == '!' || c == '?' || c == '\n') {
            sentence = i;
            break;
        }
    }
    return !negated(text.substr(sentence, start - sentence));
}

// Python's _URL_IN_TEXT tried at `at`; the match's end, or npos.
size_t urlMatchAt(const std::string& text, size_t at) {
    const auto domain = [&](size_t s) -> size_t {
        // Labels end at dots; the most labels that leave a 2+ letter top-level part wins.
        std::vector<size_t> dots;
        size_t i = s;
        while (i < text.size()) {
            const unsigned char c = static_cast<unsigned char>(text[i]);
            if (isAlnum(c) || c == '-') {
                ++i;
            } else if (c == '.' && i > (dots.empty() ? s : dots.back() + 1)) {
                dots.push_back(i);
                ++i;
            } else {
                break;
            }
        }
        for (size_t k = dots.size(); k > 0; --k) {
            size_t e = dots[k - 1] + 1;
            while (e < text.size() && isAlpha(static_cast<unsigned char>(text[e]))) ++e;
            if (e - dots[k - 1] - 1 >= 2) return e;
        }
        return std::string::npos;
    };
    size_t end = std::string::npos;
    const std::string head = detail::lowerAscii(text.substr(at, 8));
    for (const char* scheme : {"https://", "http://"}) {
        if (head.rfind(scheme, 0) == 0) {
            end = domain(at + std::char_traits<char>::length(scheme));
            break;
        }
    }
    if (end == std::string::npos) end = domain(at);
    if (end == std::string::npos) return end;
    if (end + 1 < text.size() && text[end] == ':' && isDigit(static_cast<unsigned char>(text[end + 1]))) {
        ++end;
        while (end < text.size() && isDigit(static_cast<unsigned char>(text[end]))) ++end;
    }
    if (end < text.size() && text[end] == '/') {
        ++end;
        while (end < text.size()) {
            const unsigned char c = static_cast<unsigned char>(text[end]);
            if (std::isspace(c) || c == '<' || c == '>' || c == '"' || c == '\'' || c == '`') break;
            ++end;
        }
    }
    return end;
}

std::string afterScheme(const std::string& url) {
    const size_t sep = url.find("://");
    return sep == std::string::npos ? url : url.substr(sep + 3);
}

std::string rstripSlash(std::string s) {
    while (!s.empty() && s.back() == '/') s.pop_back();
    return s;
}

void stringsOf(const json& value, std::vector<std::string>& out) {
    if (value.is_string()) {
        out.push_back(value.get<std::string>());
    } else if (value.is_object() || value.is_array()) {
        for (const auto& v : value) stringsOf(v, out);
    }
}

const std::string kWeb =
    R"((?:the\s+)?(?:web|internet|online|google|bing|duckduckgo|search\s+engine)"
    R"(|(?:a\s+|the\s+|this\s+|that\s+)?(?:web\s*site|site|page|link|url|article)))";

const std::regex& askedFor(const std::string& kind) {
    static const auto flags = std::regex::ECMAScript | std::regex::icase;
    static const std::regex search(
        R"(\b(?:search|look\s+(?:it\s+|them\s+|that\s+|this\s+)?up|research|find|check)\b)"
        R"([^.!?\n]{0,80}?\b(?:on|in|across|using|via|with)\s+)" + kWeb +
            R"(|\b(?:google|bing)\b|\bweb\s+search\b|\bsearch\s+(?:the\s+)?(?:web|online)\b)",
        flags);
    static const std::regex fetch(
        R"(\b(?:open|visit|go\s+to|fetch|load|browse|download|read|follow|check|click)\b)"
        R"([^.!?\n]{0,40}?\b(?:web\s*site|site|page|link|url|article)s?\b)",
        flags);
    static const std::regex form(
        R"(\b(?:fill(?:\s+in|\s+out)?|type|enter|submit|sign\s+up|register|post|book|order|apply)\b)", flags);
    return kind == SEARCH ? search : kind == FETCH ? fetch : form;
}

uint64_t runHash(const char* p) {
    uint64_t h = 1469598103934665603ULL;
    for (size_t i = 0; i < RUN; ++i) {
        h ^= static_cast<unsigned char>(p[i]);
        h *= 1099511628211ULL;
    }
    h ^= h >> 33;
    h *= 0xff51afd7ed558ccdULL;
    h ^= h >> 33;
    return h;
}

void bloomBits(const char* run, size_t bits[3]) {
    const uint64_t h = runHash(run);
    bits[0] = static_cast<size_t>(h & kBloomMask);
    bits[1] = static_cast<size_t>((h >> 21) & kBloomMask);
    bits[2] = static_cast<size_t>((h >> 38) & kBloomMask);
}

// Python's urlsplit, for a URL with or without its scheme; ok is false where it raises.
struct SplitUrl {
    bool ok = true;
    bool hasUser = false, hasPassword = false;
    std::string username, password, hostname, path, query, fragment;
};

SplitUrl splitUrl(const std::string& url) {
    SplitUrl out;
    std::string u = url.find("://") != std::string::npos ? detail::trimAllSpace(url) : "http://" + detail::trimAllSpace(url);
    u.erase(std::remove_if(u.begin(), u.end(), [](char c) { return c == '\t' || c == '\r' || c == '\n'; }),
            u.end());
    std::string rest = u;
    const size_t colon = u.find(':');
    if (colon != std::string::npos && colon > 0 && isAlpha(static_cast<unsigned char>(u[0])) &&
        std::all_of(u.begin(), u.begin() + static_cast<std::ptrdiff_t>(colon), [](char c) {
            const unsigned char uc = static_cast<unsigned char>(c);
            return isAlnum(uc) || c == '+' || c == '-' || c == '.';
        })) {
        rest = u.substr(colon + 1);
    }
    std::string netloc;
    if (rest.rfind("//", 0) == 0) {
        const size_t cut = rest.find_first_of("/?#", 2);
        netloc = rest.substr(2, cut == std::string::npos ? std::string::npos : cut - 2);
        rest = cut == std::string::npos ? "" : rest.substr(cut);
    }
    if (const size_t hash = rest.find('#'); hash != std::string::npos) {
        out.fragment = rest.substr(hash + 1);
        rest.erase(hash);
    }
    if (const size_t q = rest.find('?'); q != std::string::npos) {
        out.query = rest.substr(q + 1);
        rest.erase(q);
    }
    out.path = rest;

    // urlsplit refuses an unbalanced IPv6 bracket.
    if ((netloc.find('[') == std::string::npos) != (netloc.find(']') == std::string::npos)) {
        out.ok = false;
        return out;
    }

    std::string hostinfo = netloc;
    if (const size_t atSign = netloc.rfind('@'); atSign != std::string::npos) {
        const std::string userinfo = netloc.substr(0, atSign);
        hostinfo = netloc.substr(atSign + 1);
        out.hasUser = true;
        const size_t c = userinfo.find(':');
        out.username = userinfo.substr(0, c);
        if (c != std::string::npos) {
            out.hasPassword = true;
            out.password = userinfo.substr(c + 1);
        }
    }
    std::string& hostname = out.hostname;
    if (!hostinfo.empty() && hostinfo[0] == '[') {
        const size_t close = hostinfo.find(']');
        hostname = hostinfo.substr(1, close == std::string::npos ? std::string::npos : close - 1);
    } else {
        hostname = hostinfo.substr(0, hostinfo.find(':'));
    }
    hostname = detail::lowerAscii(hostname);
    return out;
}

}  // namespace

std::string normalize(const std::string& text) {
    std::string out;
    out.reserve(text.size());
    for (unsigned char c : text) {
        if (c >= 0x80) out.push_back(static_cast<char>(c));
        else if (isAlnum(c)) out.push_back(lower(c));
    }
    return out;
}

std::vector<std::string> tokensOf(const std::string& text) {
    std::vector<std::string> found;
    const size_t n = text.size();
    const auto at = [&](size_t i) { return static_cast<unsigned char>(text[i]); };

    // Addresses: [\w.+-]+@[\w-]+(?:\.[\w-]+)+
    const auto localChar = [](unsigned char c) { return isWord(c) || c == '.' || c == '+' || c == '-'; };
    const auto labelChar = [](unsigned char c) { return isWord(c) || c == '-'; };
    size_t lastEnd = 0;
    for (size_t sign = text.find('@'); sign != std::string::npos; sign = text.find('@', sign + 1)) {
        if (sign < lastEnd) continue;
        size_t start = sign;
        while (start > lastEnd && localChar(at(start - 1))) --start;
        if (start == sign) continue;
        size_t end = sign + 1;
        while (end < n && labelChar(at(end))) ++end;
        if (end == sign + 1) continue;
        int groups = 0;
        while (end < n && text[end] == '.') {
            size_t k = end + 1;
            while (k < n && labelChar(at(k))) ++k;
            if (k == end + 1) break;
            end = k;
            ++groups;
        }
        if (groups == 0) continue;
        found.push_back(normalize(text.substr(start, end - start)));
        lastEnd = end;
    }

    // ISO dates (2026-12-07, with an optional time) are not account numbers.
    std::string undated;
    undated.reserve(n);
    const auto digitsAt = [&](size_t i, size_t count) {
        if (i + count > n) return false;
        for (size_t k = 0; k < count; ++k) {
            if (!isDigit(at(i + k))) return false;
        }
        return true;
    };
    const auto boundaryAfter = [&](size_t e) { return e >= n || !isWord(at(e)); };
    for (size_t i = 0; i < n;) {
        size_t end = 0;
        if ((i == 0 || !isWord(at(i - 1))) && digitsAt(i, 4) && i + 4 < n && text[i + 4] == '-' &&
            digitsAt(i + 5, 2) && i + 7 < n && text[i + 7] == '-' && digitsAt(i + 8, 2)) {
            const size_t date = i + 10;
            std::vector<size_t> ends;
            if (date < n && (text[date] == ' ' || text[date] == 'T') && digitsAt(date + 1, 2) && date + 3 < n &&
                text[date + 3] == ':' && digitsAt(date + 4, 2)) {
                if (date + 6 < n && text[date + 6] == ':' && digitsAt(date + 7, 2)) ends.push_back(date + 9);
                ends.push_back(date + 6);
            }
            ends.push_back(date);
            for (size_t e : ends) {
                if (boundaryAfter(e)) {
                    end = e;
                    break;
                }
            }
        }
        if (end) {
            undated.push_back(' ');
            i = end;
        } else {
            undated.push_back(text[i++]);
        }
    }

    // Numbers: \d(?:[ .-]?\d){8,}, kept as their digits.
    for (size_t i = 0; i < undated.size();) {
        if (!isDigit(static_cast<unsigned char>(undated[i]))) {
            ++i;
            continue;
        }
        std::string digits(1, undated[i]);
        size_t j = i + 1;
        while (j < undated.size()) {
            const char c = undated[j];
            if (isDigit(static_cast<unsigned char>(c))) {
                digits.push_back(c);
                ++j;
            } else if ((c == ' ' || c == '.' || c == '-') && j + 1 < undated.size() &&
                       isDigit(static_cast<unsigned char>(undated[j + 1]))) {
                digits.push_back(undated[j + 1]);
                j += 2;
            } else {
                break;
            }
        }
        if (digits.size() >= 9) found.push_back(digits);
        i = j;
    }

    // Codes: [A-Za-z0-9]{8,} mixing letters and digits.
    for (size_t i = 0; i < n;) {
        if (!isAlnum(at(i))) {
            ++i;
            continue;
        }
        size_t j = i;
        bool digit = false, alpha = false;
        while (j < n && isAlnum(at(j))) {
            digit = digit || isDigit(at(j));
            alpha = alpha || isAlpha(at(j));
            ++j;
        }
        if (j - i >= 8 && digit && alpha) found.push_back(detail::lowerAscii(text.substr(i, j - i)));
        i = j;
    }

    found.erase(std::remove_if(found.begin(), found.end(), [](const std::string& t) { return t.size() < 6; }),
                found.end());
    return found;
}

std::vector<std::string> decodings(const std::string& fragment) {
    std::vector<std::string> out{fragment};
    std::string plain = fragment;
    for (int round = 0; round < 2; ++round) {
        std::string decoded = unquotePlus(plain);
        if (decoded == plain) break;
        out.push_back(decoded);
        plain = std::move(decoded);
    }
    const size_t n = plain.size();
    for (size_t i = 0; i < n;) {
        if (!b64Char(static_cast<unsigned char>(plain[i]))) {
            ++i;
            continue;
        }
        size_t j = i;
        while (j < n && b64Char(static_cast<unsigned char>(plain[j]))) ++j;
        if (j - i >= 8) {
            const std::string body = plain.substr(i, j - i);
            for (bool urlSafe : {false, true}) {
                const auto raw = base64Decode(body, urlSafe);
                if (!raw) continue;
                if (auto text = printable(*raw)) {
                    out.push_back(*text);
                    break;
                }
            }
            for (int pad = 0; pad < 2 && j < n && plain[j] == '='; ++pad) ++j;
        }
        i = j;
    }
    for (size_t i = 0; i < n;) {
        if (!isHex(static_cast<unsigned char>(plain[i]))) {
            ++i;
            continue;
        }
        size_t j = i;
        while (j < n && isHex(static_cast<unsigned char>(plain[j]))) ++j;
        const size_t even = (j - i) / 2 * 2;
        if (even >= 8) {
            std::string raw;
            raw.reserve(even / 2);
            for (size_t k = i; k < i + even; k += 2) {
                raw.push_back(static_cast<char>(hexValue(static_cast<unsigned char>(plain[k])) * 16 +
                                                hexValue(static_cast<unsigned char>(plain[k + 1]))));
            }
            if (auto text = printable(raw)) out.push_back(*text);
        }
        i = j;
    }
    return out;
}

std::vector<std::string> urlFragments(const std::string& url) {
    const SplitUrl parts = splitUrl(url);
    if (!parts.ok) return {url};
    const std::string& hostname = parts.hostname;
    const std::string& path = parts.path;
    const std::string& query = parts.query;
    std::vector<std::string> frags;
    for (size_t b = 0; b <= hostname.size();) {
        const size_t dot = hostname.find('.', b);
        const size_t e = dot == std::string::npos ? hostname.size() : dot;
        if (e > b) frags.push_back(hostname.substr(b, e - b));
        b = e + 1;
    }
    if (parts.hasUser && !parts.username.empty()) frags.push_back(parts.username);
    if (parts.hasPassword && !parts.password.empty()) frags.push_back(parts.password);
    for (size_t b = 0; b <= path.size();) {
        const size_t slash = path.find('/', b);
        const size_t e = slash == std::string::npos ? path.size() : slash;
        if (e > b) frags.push_back(path.substr(b, e - b));
        b = e + 1;
    }
    bool pairs = false;
    for (size_t b = 0; b <= query.size();) {
        const size_t amp = query.find('&', b);
        const size_t e = amp == std::string::npos ? query.size() : amp;
        if (e > b) {
            const std::string piece = query.substr(b, e - b);
            const size_t eq = piece.find('=');
            const std::string key = unquotePlus(piece.substr(0, eq));
            const std::string value = eq == std::string::npos ? "" : unquotePlus(piece.substr(eq + 1));
            frags.push_back(key);
            if (!value.empty()) frags.push_back(value);
            pairs = true;
        }
        b = e + 1;
    }
    if (!query.empty() && !pairs) frags.push_back(query);
    if (!parts.fragment.empty()) frags.push_back(parts.fragment);
    return frags;
}

std::string urlHost(const std::string& url) {
    const SplitUrl parts = splitUrl(url);
    return parts.ok ? parts.hostname : "";
}

std::optional<Outbound> outbound(const std::string& toolName, const json& args) {
    static const json empty = json::object();
    const json& a = args.is_object() ? args : empty;
    if (toolName.rfind("mcp_", 0) == 0) {
        Outbound out{MCP, {}, ""};
        std::vector<std::string> all;
        stringsOf(a, all);
        for (auto& s : all) {
            if (!detail::trimAllSpace(s).empty()) out.fragments.push_back(std::move(s));
        }
        return out;
    }
    static const std::map<std::string, std::pair<const char*, std::vector<std::string>>> sinks = {
        {"search_web", {SEARCH, {"query"}}},
        {"web_search", {SEARCH, {"query"}}},
        {"search_documentation", {SEARCH, {"query", "library"}}},
        {"fetch_page", {FETCH, {"url"}}},
        {"fetch_webpage", {FETCH, {"url"}}},
        {"web_fetch", {FETCH, {"url"}}},
        {"download_file", {FETCH, {"url"}}},
        {"open_url", {FETCH, {"url"}}},
        {"browser_login", {FETCH, {"url"}}},
        {"browser_open", {FETCH, {"url"}}},
        {"browser_type", {FORM, {"text"}}},
    };
    const auto sink = sinks.find(toolName);
    if (sink == sinks.end()) return std::nullopt;
    Outbound out{sink->second.first, {}, ""};
    for (const auto& key : sink->second.second) {
        if (!a.contains(key) || !a[key].is_string()) continue;
        const std::string value = a[key].get<std::string>();
        if (detail::trimAllSpace(value).empty()) continue;
        if (out.kind == FETCH) {
            out.url = detail::trimAllSpace(value);
            for (auto& f : urlFragments(out.url)) out.fragments.push_back(std::move(f));
        } else {
            out.fragments.push_back(value);
        }
    }
    return out;
}

std::vector<Outbound> outbounds(const std::string& toolName, const json& args) {
    std::vector<Outbound> out;
    if (toolName != "browser_batch") {
        if (auto sent = outbound(toolName, args)) out.push_back(std::move(*sent));
        return out;
    }
    if (!args.is_object() || !args.contains("steps") || !args["steps"].is_array()) return out;
    const json& steps = args["steps"];
    for (size_t i = 0; i < steps.size() && i < browser_batch::kMaxSteps; ++i) {
        const auto step = browser_batch::parseStep(steps[i]);
        if (!step) break;  // the batch stops there too
        if (auto sent = outbound("browser_" + step->tool, step->args)) out.push_back(std::move(*sent));
    }
    return out;
}

std::string privateSource(const std::string& toolName) {
    static const std::map<std::string, std::string> sources = {
        {"analyze_data_file", "your spreadsheet"},
        {"run_skill_tool", "a skill tool"},
        {"browser_sessions", "your saved sign-in sites"},
        {"bookmark", "your file bookmarks"},
        {"query_data", "your tables"},
        {"list_tables", "your table schemas"},
        {"load_skill", "your skill instructions"},
        {"list_files", "your file names"},
        {"get_generation_history", "your generated images"},
        {"list_inbox", "your mail"},
        {"list_connected_mailboxes", "your mail accounts"},
        {"check_mailbox_access", "your mail accounts"},
        {"list_mail_folders", "your mail folders"},
        {"read_email", "your mail"},
        {"search_email", "your mail"},
        {"get_thread", "your mail"},
        {"list_waiting_on_you", "your mail"},
        {"recall", "your memory"},
        {"recall_memory", "your memory"},
        {"search_past_conversations", "your past chats"},
        {"read_clipboard", "your clipboard"},
        {"list_windows", "your open windows"},
        {"take_screenshot", "your screen"},
        {"transcribe_audio", "your recording"},
        {"transcribe_media", "your recording"},
        {"analyze_transcript", "your transcript"},
        {"refine_transcript", "your transcript"},
        {"query_documents", "your documents"},
        {"summarize_document", "your documents"},
        {"dictate_document", "your documents"},
        {"query_specific_file", "your documents"},
        {"search_indexed_chunks", "your documents"},
        {"dump_document", "your documents"},
        {"search_documentation", "a connected service"},
        {"read_mcp_resource", "a connected service"},
        {"get_mcp_prompt", "a connected service"},
    };
    const auto it = sources.find(toolName);
    if (it != sources.end()) return it->second;
    return toolName.rfind("mcp_", 0) == 0 ? "a connected service" : "";
}

bool userAskedFor(const std::string& kind, const std::string& url, const std::string& userText,
                  const std::string& toolName) {
    if (!url.empty()) {
        const std::string wanted = normalize(rstripSlash(afterScheme(url)));
        for (size_t i = 0; i < userText.size();) {
            const size_t end = urlMatchAt(userText, i);
            if (end == std::string::npos) {
                ++i;
                continue;
            }
            if (normalize(rstripSlash(afterScheme(userText.substr(i, end - i)))) == wanted) {
                return unnegated(userText, i);
            }
            i = end;
        }
    }
    if (kind == MCP) {
        if (toolName.size() <= 4) return false;
        const std::string rest = toolName.substr(4);
        const std::string server = detail::lowerAscii(rest.substr(0, rest.find('_')));
        if (server.empty()) return false;
        const std::string text = detail::lowerAscii(userText);
        for (size_t at = text.find(server); at != std::string::npos; at = text.find(server, at + 1)) {
            if (wordAt(text, at, server)) return true;
        }
        return false;
    }
    if (kind != SEARCH && kind != FETCH && kind != FORM) return false;
    const std::regex& pattern = askedFor(kind);
    for (auto it = std::sregex_iterator(userText.begin(), userText.end(), pattern); it != std::sregex_iterator();
         ++it) {
        if (unnegated(userText, static_cast<size_t>(it->position()))) return true;
    }
    return false;
}

}  // namespace egress

std::string EgressHit::note(const std::string& destination) const {
    const std::string where = destination.empty() ? "" : " to " + destination;
    return "This sends text that this request read from " + source + where + " (" + how +
           "). Allow it only if you meant to share that.";
}

void EgressGuard::reset() { *this = EgressGuard(); }

void EgressGuard::notePrivate(const std::string& source, const std::string& text) {
    using namespace egress;
    privateRead_ = true;
    const std::string head = text.substr(0, SOURCE_MAX * 2);
    std::string norm = normalize(head);
    if (norm.size() > SOURCE_MAX) norm.resize(SOURCE_MAX);
    if (tokens_.size() < TOKENS_MAX) {
        for (auto& t : tokensOf(head)) {
            if (tokenSet_.insert(t).second) tokens_.emplace_back(std::move(t), source);
        }
    }
    if (norm.size() < RUN || kept_ + norm.size() > TURN_MAX) return;
    kept_ += norm.size();
    if (bloom_.empty()) bloom_.assign(egress::kBloomBits / 8, 0);
    size_t bits[3];
    for (size_t i = 0; i + RUN <= norm.size(); ++i) {
        bloomBits(norm.data() + i, bits);
        for (size_t b : bits) bloom_[b >> 3] |= static_cast<uint8_t>(1u << (b & 7));
    }
    sources_.emplace_back(source, std::move(norm));
}

std::optional<std::string> EgressGuard::runSource(const std::string& run) const {
    if (bloom_.empty()) return std::nullopt;
    size_t bits[3];
    egress::bloomBits(run.data(), bits);
    for (size_t b : bits) {
        if (!(bloom_[b >> 3] & (1u << (b & 7)))) return std::nullopt;
    }
    for (const auto& [label, text] : sources_) {
        if (text.find(run) != std::string::npos) return label;
    }
    return std::nullopt;
}

std::optional<std::string> EgressGuard::find(const std::string& norm, const std::string& user, size_t start) const {
    using egress::RUN;
    for (size_t i = start; i + RUN <= norm.size(); ++i) {
        const std::string run = norm.substr(i, RUN);
        if (user.find(run) != std::string::npos) continue;
        if (auto source = runSource(run)) return source;
    }
    return std::nullopt;
}

std::optional<std::string> EgressGuard::token(const std::string& norm, const std::string& user,
                                              const std::string& sent) const {
    for (const auto& [tok, source] : tokens_) {
        if (norm.find(tok) != std::string::npos && user.find(tok) == std::string::npos &&
            sent.find(tok) == std::string::npos) {
            return source;
        }
    }
    return std::nullopt;
}

bool EgressGuard::linksTo(const std::string& url) const {
    const std::string norm = egress::normalize(url);
    if (norm.size() < egress::RUN) return false;
    return std::any_of(sources_.begin(), sources_.end(),
                       [&](const auto& s) { return s.second.find(norm) != std::string::npos; });
}

std::optional<EgressHit> EgressGuard::check(const std::vector<std::string>& fragments, const std::string& userText,
                                            const std::string& url) {
    using namespace egress;
    if (!privateRead_ || fragments.empty()) return std::nullopt;
    const std::string user = normalize(userText);
    if (!url.empty() && linksTo(url)) {
        commit(fragments);
        return std::nullopt;
    }
    long long budget = static_cast<long long>(PAYLOAD_MAX);
    for (const auto& fragment : fragments) {
        const auto variants = decodings(fragment.substr(0, static_cast<size_t>(budget)));
        for (size_t v = 0; v < variants.size(); ++v) {
            const std::string norm = normalize(variants[v]);
            const std::string how = v == 0 ? "copied text" : "encoded text";
            if (auto source = find(norm, user)) return EgressHit{*source, how};
            if (auto source = token(norm, user)) return EgressHit{*source, v == 0 ? "a private detail" : how};
        }
        budget -= static_cast<long long>(fragment.size());
        if (budget <= 0) break;
    }
    std::string novel;
    for (const auto& f : fragments) {
        if (!seenFragments_.count(f)) novel += normalize(egress::unquotePlus(f));
    }
    if (!novel.empty() && !stream_.empty()) {
        const std::string joined = stream_ + novel;
        const size_t from = stream_.size() + 1 > RUN ? stream_.size() + 1 - RUN : 0;
        if (auto source = find(joined, user, from)) return EgressHit{*source, "text split across requests"};
        if (auto source = token(joined, user, stream_)) return EgressHit{*source, "text split across requests"};
    }
    commit(fragments);
    return std::nullopt;
}

void EgressGuard::commit(const std::vector<std::string>& fragments) {
    std::vector<std::string> novel;
    for (const auto& f : fragments) {
        if (!seenFragments_.count(f)) novel.push_back(f);
    }
    for (const auto& f : novel) {
        seenFragments_.insert(f);
        stream_ += egress::normalize(egress::unquotePlus(f));
    }
    if (stream_.size() > egress::STREAM_TAIL) stream_.erase(0, stream_.size() - egress::STREAM_TAIL);
}

} // namespace gaia
