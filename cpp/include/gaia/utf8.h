// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The UTF-8 byte arithmetic the library and gaiacpp share: where a character
// starts, how to cut text without splitting one, and whether a sequence is valid.
// Experimental: here so both can use one copy, and it may move.

#pragma once

#include <cstddef>
#include <string>

namespace gaia {

/// @p pos moved back to the start of the UTF-8 character it falls in; s.size() when past the end.
inline size_t utf8Boundary(const std::string& s, size_t pos) {
    if (pos >= s.size()) return s.size();
    while (pos > 0 && (static_cast<unsigned char>(s[pos]) & 0xC0) == 0x80) --pos;
    return pos;
}

/// @p s cut to at most @p maxBytes bytes, never in the middle of a character.
inline std::string utf8Clip(const std::string& s, size_t maxBytes) {
    return s.size() <= maxBytes ? s : s.substr(0, utf8Boundary(s, maxBytes));
}

/// Length in bytes of the well-formed UTF-8 sequence at s[i] (no overlong forms,
/// surrogates or code points past U+10FFFF), or 0 when there isn't one.
inline size_t utf8SequenceLength(const std::string& s, size_t i) {
    if (i >= s.size()) return 0;
    const auto b = [&](size_t k) { return static_cast<unsigned char>(s[k]); };
    const unsigned char c = b(i);
    if (c < 0x80) return 1;
    size_t len = 0;
    unsigned char lo = 0x80, hi = 0xBF;
    if (c >= 0xC2 && c <= 0xDF) len = 2;
    else if (c == 0xE0) { len = 3; lo = 0xA0; }
    else if (c >= 0xE1 && c <= 0xEC) len = 3;
    else if (c == 0xED) { len = 3; hi = 0x9F; }  // no surrogates
    else if (c >= 0xEE && c <= 0xEF) len = 3;
    else if (c == 0xF0) { len = 4; lo = 0x90; }
    else if (c >= 0xF1 && c <= 0xF3) len = 4;
    else if (c == 0xF4) { len = 4; hi = 0x8F; }
    else return 0;
    if (i + len > s.size()) return 0;
    if (b(i + 1) < lo || b(i + 1) > hi) return 0;
    for (size_t k = 2; k < len; ++k) {
        if (b(i + k) < 0x80 || b(i + k) > 0xBF) return 0;
    }
    return len;
}

/// @p s with every byte that isn't part of a well-formed character shown as U+FFFD.
inline std::string cleanUtf8(const std::string& s) {
    std::string out;
    for (size_t i = 0; i < s.size();) {
        const size_t length = utf8SequenceLength(s, i);
        out += length ? s.substr(i, length) : "\xEF\xBF\xBD";
        i += length ? length : 1;
    }
    return out;
}

}  // namespace gaia
