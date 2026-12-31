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

/// The first and last @p chars characters of @p s with @p note between them; @p s itself when it
/// isn't longer than both. Cuts at a space when one is near, never inside a character.
inline std::string utf8Ends(const std::string& s, size_t chars, const std::string& note) {
    const auto starts = [&](size_t i) { return (static_cast<unsigned char>(s[i]) & 0xC0) != 0x80; };
    const auto space = [&](size_t i) { return s[i] == ' ' || s[i] == '\n'; };
    constexpr size_t kNear = 80;
    size_t head = 0, tail = s.size();
    for (size_t n = 0; head < s.size(); ++head) {
        if (starts(head) && n++ == chars) break;
    }
    for (size_t n = 0; tail > 0 && n < chars;) {
        if (starts(--tail)) ++n;
    }
    if (head >= tail) return s;
    for (size_t i = head; i > 0 && head - i < kNear; --i) {
        if (space(i)) { head = i; break; }
    }
    for (size_t i = tail; i < s.size() && i - tail < kNear; ++i) {
        if (space(i)) { tail = i + 1; break; }
    }
    return s.substr(0, head) + note + s.substr(tail);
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

/// Fold common Latin, Greek and Cyrillic case pairs for search, preserving UTF-8 byte offsets.
inline std::string utf8CaseFold(std::string s) {
    for (size_t i = 0; i < s.size();) {
        const size_t length = utf8SequenceLength(s, i);
        if (length <= 1) {
            if (s[i] >= 'A' && s[i] <= 'Z') s[i] = static_cast<char>(s[i] + 32);
            ++i;
            continue;
        }
        const auto low = [&](size_t k) { return static_cast<unsigned>(static_cast<unsigned char>(s[i + k]) & 0x3F); };
        const auto in = [](unsigned c, unsigned from, unsigned to) { return c >= from && c <= to; };
        if (length == 2) {
            unsigned c = (static_cast<unsigned>(static_cast<unsigned char>(s[i]) & 0x1F) << 6) | low(1);
            if ((in(c, 0xC0, 0xDE) && c != 0xD7) || (in(c, 0x391, 0x3AB) && c != 0x3A2) || in(c, 0x410, 0x42F)) c += 32;
            else if (c == 0x178) c = 0xFF;
            else if (c == 0x386) c = 0x3AC;
            else if (in(c, 0x388, 0x38A)) c += 37;
            else if (c == 0x38C) c = 0x3CC;
            else if (in(c, 0x38E, 0x38F)) c += 63;
            else if (c == 0x3C2) c = 0x3C3;  // Final sigma and ordinary sigma share the same capital.
            else if (in(c, 0x400, 0x40F)) c += 80;
            else if (in(c, 0x139, 0x148) || in(c, 0x179, 0x17E) || in(c, 0x4C1, 0x4CE)) c += c & 1;
            else if ((in(c, 0x100, 0x177) && !in(c, 0x130, 0x131) && c != 0x138) || in(c, 0x460, 0x481) ||
                     in(c, 0x48A, 0x4BF) || in(c, 0x4D0, 0x52F)) c |= 1;
            s[i] = static_cast<char>(0xC0 | (c >> 6));
            s[i + 1] = static_cast<char>(0x80 | (c & 0x3F));
        } else if (length == 3) {  // Vietnamese and other accented Latin
            const unsigned c = (static_cast<unsigned>(static_cast<unsigned char>(s[i]) & 0x0F) << 12) | (low(1) << 6) | low(2);
            if (in(c, 0x1E00, 0x1E95) || in(c, 0x1EA0, 0x1EFF)) s[i + 2] = static_cast<char>(s[i + 2] | 1);
        }
        i += length;
    }
    return s;
}

}  // namespace gaia
