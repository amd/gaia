// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The one home of the small string helpers gaia_core and gaiacpp share. A local
// copy in a .cpp file fails `python util/lint.py --cpp-helpers`.
//
// Every helper works on bytes and treats only ASCII specially: UTF-8 and other
// bytes >= 0x80 pass through untouched, as do embedded NULs. None of them looks
// at the C locale, so a host that calls setlocale can't change their results.

#pragma once

#include <cstddef>
#include <initializer_list>
#include <string>
#include <string_view>
#include <vector>

namespace gaia::detail {

/// @p s with A-Z lowered; every other byte is left as it is.
inline std::string lowerAscii(std::string s) {
    for (char& c : s) {
        if (c >= 'A' && c <= 'Z') c = static_cast<char>(c - 'A' + 'a');
    }
    return s;
}

/// @p s without leading and trailing spaces, tabs, CRs and LFs.
inline std::string trim(std::string_view s) {
    constexpr std::string_view kSpace = " \t\r\n";
    const size_t first = s.find_first_not_of(kSpace);
    if (first == std::string_view::npos) return {};
    return std::string(s.substr(first, s.find_last_not_of(kSpace) - first + 1));
}

/// Python's str.strip() for ASCII: trim() plus form feed and vertical tab.
inline std::string trimAllSpace(std::string_view s) {
    constexpr std::string_view kSpace = " \t\r\n\f\v";
    const size_t first = s.find_first_not_of(kSpace);
    if (first == std::string_view::npos) return {};
    return std::string(s.substr(first, s.find_last_not_of(kSpace) - first + 1));
}

/// Python's str.split("\n"): every field kept, empty ones too, so "" is one empty line.
inline std::vector<std::string> splitLines(std::string_view s) {
    std::vector<std::string> lines;
    size_t start = 0;
    for (;;) {
        const size_t nl = s.find('\n', start);
        if (nl == std::string_view::npos) {
            lines.emplace_back(s.substr(start));
            return lines;
        }
        lines.emplace_back(s.substr(start, nl - start));
        start = nl + 1;
    }
}

/// The fields of @p s between @p sep, empty ones dropped.
inline std::vector<std::string> splitNonEmpty(std::string_view s, char sep) {
    std::vector<std::string> out;
    size_t start = 0;
    while (start <= s.size()) {
        size_t end = s.find(sep, start);
        if (end == std::string_view::npos) end = s.size();
        if (end > start) out.emplace_back(s.substr(start, end - start));
        start = end + 1;
    }
    return out;
}

/// @p parts with @p sep between each pair.
inline std::string join(const std::vector<std::string>& parts, std::string_view sep) {
    std::string out;
    for (size_t i = 0; i < parts.size(); ++i) {
        if (i) out += sep;
        out += parts[i];
    }
    return out;
}

inline bool startsWith(std::string_view s, std::string_view prefix) {
    return s.size() >= prefix.size() && s.compare(0, prefix.size(), prefix) == 0;
}

inline bool endsWith(std::string_view s, std::string_view suffix) {
    return s.size() >= suffix.size() && s.compare(s.size() - suffix.size(), suffix.size(), suffix) == 0;
}

/// The program a command word runs: folders and Windows suffixes (.exe, .cmd,
/// .bat, .com, stacked ones too) dropped, lowercased. "C:\Git\grep.EXE" is "grep".
inline std::string programName(std::string_view word) {
    const size_t slash = word.find_last_of("/\\");
    if (slash != std::string_view::npos) word.remove_prefix(slash + 1);
    std::string name = lowerAscii(std::string(word));
    for (bool stripped = true; stripped;) {
        stripped = false;
        for (const std::string_view ext : {".exe", ".cmd", ".bat", ".com"}) {
            if (name.size() > ext.size() && endsWith(name, ext)) {
                name.resize(name.size() - ext.size());
                stripped = true;
            }
        }
    }
    return name;
}

}  // namespace gaia::detail
