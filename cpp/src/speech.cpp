// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/speech.h"

#include <cmath>
#include <cstdio>
#include <sstream>

#include "text_util.h"

namespace gaia::speech {

const std::vector<Voice>& voices() {
    // Mirrors tui/internal/speech/voices.json; tests/unit/test_tui_voices_drift.py checks the three agree.
    static const std::vector<Voice> kVoices = {
        {"af_alloy", "American Female - Alloy"},
        {"af_aoede", "American Female - Aoede"},
        {"af_bella", "American Female - Bella"},
        {"af_jessica", "American Female - Jessica"},
        {"af_kore", "American Female - Kore"},
        {"af_nicole", "American Female - Nicole"},
        {"af_nova", "American Female - Nova"},
        {"af_river", "American Female - River"},
        {"af_sarah", "American Female - Sarah"},
        {"af_sky", "American Female - Sky"},
        {"am_adam", "American Male - Adam"},
        {"am_echo", "American Male - Echo"},
        {"am_eric", "American Male - Eric"},
        {"am_fenrir", "American Male - Fenrir"},
        {"am_liam", "American Male - Liam"},
        {"am_michael", "American Male - Michael"},
        {"am_onyx", "American Male - Onyx"},
        {"am_puck", "American Male - Puck"},
        {"bf_alice", "British Female - Alice"},
        {"bf_emma", "British Female - Emma"},
        {"bf_isabella", "British Female - Isabella"},
        {"bf_lily", "British Female - Lily"},
        {"bm_daniel", "British Male - Daniel"},
        {"bm_fable", "British Male - Fable"},
        {"bm_george", "British Male - George"},
        {"bm_lewis", "British Male - Lewis"},
    };
    return kVoices;
}

bool isVoice(const std::string& id) {
    for (const Voice& v : voices()) {
        if (id == v.id) return true;
    }
    return false;
}

std::string unofferedReason() {
#if defined(_WIN32) || defined(__linux__)
    return "";
#else
    return "Reading aloud and dictation aren't offered on macOS yet, because GAIA hasn't verified its local voice "
           "there. They work on Windows and Linux; follow https://github.com/amd/gaia/issues/8831 for macOS.";
#endif
}

namespace {

bool isSpace(char c) { return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\f' || c == '\v'; }

// True when text[0, end) finishes with a sentence-ending mark: . ! ? or the full-width 。！？
bool endsSentence(const std::string& text, size_t end) {
    if (end == 0) return false;
    const char last = text[end - 1];
    if (last == '.' || last == '!' || last == '?') return true;
    if (end < 3) return false;
    const std::string tail = text.substr(end - 3, 3);
    return tail == "\xE3\x80\x82" || tail == "\xEF\xBC\x81" || tail == "\xEF\xBC\x9F";
}

// The largest cut at or below `at` that doesn't split a UTF-8 character.
size_t charBoundary(const std::string& text, size_t at) {
    while (at > 0 && at < text.size() && (static_cast<unsigned char>(text[at]) & 0xC0) == 0x80) --at;
    return at;
}

}  // namespace

std::vector<std::string> splitText(const std::string& raw, size_t limit) {
    if (limit < 4) throw std::invalid_argument("speech chunk limit must be at least 4 bytes");
    if (raw.size() <= limit) return {raw};
    const std::string text = detail::trim(raw);
    std::vector<std::string> sentences;
    size_t start = 0;
    for (size_t i = 0; i < text.size();) {
        if (isSpace(text[i]) && endsSentence(text, i)) {
            sentences.push_back(text.substr(start, i - start));
            while (i < text.size() && isSpace(text[i])) ++i;
            start = i;
        } else {
            ++i;
        }
    }
    if (start < text.size()) sentences.push_back(text.substr(start));
    std::vector<std::string> chunks;
    std::string current;
    for (const std::string& piece : sentences) {
        if (!current.empty() && current.size() + piece.size() + 1 > limit) {
            chunks.push_back(current);
            current = piece;
        } else {
            current = detail::trim(current.empty() ? piece : current + " " + piece);
        }
    }
    if (!current.empty()) chunks.push_back(current);
    std::vector<std::string> out;
    for (std::string chunk : chunks) {
        while (chunk.size() > limit) {
            size_t cut = chunk.rfind(' ', limit);
            if (cut == std::string::npos || cut == 0) cut = charBoundary(chunk, limit);
            if (cut == 0) cut = limit;
            out.push_back(chunk.substr(0, cut));
            size_t next = cut;
            while (next < chunk.size() && isSpace(chunk[next])) ++next;
            chunk.erase(0, next);
        }
        if (!chunk.empty()) out.push_back(chunk);
    }
    return out;
}

std::string tooShort(const std::string& text, double seconds, double speed) {
    constexpr double kMaxWordsPerSecond = 3.0;
    constexpr double kTruncatedFraction = 0.25;
    constexpr size_t kMinWords = 10;
    size_t words = 0;
    std::istringstream in(text);
    for (std::string w; in >> w;) ++words;
    if (words < kMinWords) return "";
    const double fastest = static_cast<double>(words) / (kMaxWordsPerSecond * std::max(speed, 0.01));
    if (seconds >= fastest * kTruncatedFraction) return "";
    char said[32];
    std::snprintf(said, sizeof(said), "%.1f", seconds);
    return "Lemonade's speech model returned " + std::string(said) + " s of audio for " + std::to_string(words) +
           " words, which take at least " + std::to_string(static_cast<long long>(std::lround(fastest))) +
           " s to say, so the speech is cut off and GAIA did not use it. This is a fault in Lemonade's "
           "text-to-speech runtime: update Lemonade Server and try again, and check its log for the speech request. "
           "Known issue: https://github.com/amd/gaia/issues/8831";
}

namespace {

int mp3Bitrate(bool mpeg1, int index) {
    static const int kMpeg1[] = {0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320};
    static const int kMpeg2[] = {0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160};
    return (mpeg1 ? kMpeg1 : kMpeg2)[index];
}

int mp3Rate(int version, int index) {
    static const int kV1[] = {44100, 48000, 32000};
    static const int kV2[] = {22050, 24000, 16000};
    static const int kV25[] = {11025, 12000, 8000};
    return (version == 3 ? kV1 : version == 2 ? kV2 : kV25)[index];
}

unsigned char at(const std::string& d, size_t i) { return static_cast<unsigned char>(d[i]); }

// A silent Xing/Info or VBRI frame describes one file's length, which a joined file must not carry.
bool isVbrInfoFrame(const std::string& d, size_t pos, bool mpeg1) {
    const bool mono = (at(d, pos + 3) >> 6) == 0x03;
    const size_t side = mpeg1 ? (mono ? 17 : 32) : (mono ? 9 : 17);
    const size_t tag = pos + 4 + side;
    if (tag + 4 <= d.size()) {
        const std::string t = d.substr(tag, 4);
        if (t == "Xing" || t == "Info") return true;
    }
    return pos + 40 <= d.size() && d.compare(pos + 36, 4, "VBRI") == 0;
}

}  // namespace

Mp3 mp3Frames(const std::string& data) {
    size_t start = 0, end = data.size();
    if (data.size() >= 10 && data.compare(0, 3, "ID3") == 0) {
        const size_t size = (static_cast<size_t>(at(data, 6) & 0x7F) << 21) | (static_cast<size_t>(at(data, 7) & 0x7F) << 14) |
                            (static_cast<size_t>(at(data, 8) & 0x7F) << 7) | (at(data, 9) & 0x7F);
        start = 10 + size + ((at(data, 5) & 0x10) ? 10 : 0);
        if (start > end) throw std::invalid_argument("the ID3 tag runs past the end of the file");
    }
    if (end - start >= 128 && data.compare(end - 128, 3, "TAG") == 0) end -= 128;
    size_t pos = start;
    double seconds = 0;
    while (pos < end) {
        if (end - pos < 4 || at(data, pos) != 0xFF || (at(data, pos + 1) & 0xE0) != 0xE0) {
            throw std::invalid_argument("no MPEG frame at byte " + std::to_string(pos));
        }
        const int version = (at(data, pos + 1) >> 3) & 0x03;
        const int layer = (at(data, pos + 1) >> 1) & 0x03;
        const int bitrateIndex = at(data, pos + 2) >> 4;
        const int rateIndex = (at(data, pos + 2) >> 2) & 0x03;
        if (version == 1 || layer != 1 || bitrateIndex == 0 || bitrateIndex == 15 || rateIndex == 3) {
            throw std::invalid_argument("unsupported MPEG frame header at byte " + std::to_string(pos));
        }
        const bool mpeg1 = version == 3;
        const int rate = mp3Rate(version, rateIndex);
        const long long bitrate = static_cast<long long>(mp3Bitrate(mpeg1, bitrateIndex)) * 1000;
        const int samples = mpeg1 ? 1152 : 576;
        const size_t length = static_cast<size_t>(samples / 8 * bitrate / rate + ((at(data, pos + 2) >> 1) & 0x01));
        if (length == 0 || pos + length > end) throw std::invalid_argument("the last MPEG frame is cut short");
        if (pos == start && isVbrInfoFrame(data, pos, mpeg1)) {
            start = pos = pos + length;
            continue;
        }
        pos += length;
        seconds += static_cast<double>(samples) / rate;
    }
    if (pos == start) throw std::invalid_argument("no MPEG frames");
    return {data.substr(start, end - start), seconds};
}

std::array<int, 3> mp3Shape(const std::string& frames) {
    if (frames.size() < 4) throw std::invalid_argument("no MPEG frame");
    return {(at(frames, 1) >> 3) & 0x03, (at(frames, 2) >> 2) & 0x03, at(frames, 3) >> 6};
}

std::string wavHeader(int rate, uint32_t dataBytes) {
    std::string h;
    auto u32 = [&h](uint32_t v) {
        for (int i = 0; i < 4; ++i) h.push_back(static_cast<char>((v >> (8 * i)) & 0xFF));
    };
    auto u16 = [&h](uint16_t v) {
        h.push_back(static_cast<char>(v & 0xFF));
        h.push_back(static_cast<char>(v >> 8));
    };
    h += "RIFF";
    u32(36 + dataBytes);
    h += "WAVEfmt ";
    u32(16);
    u16(1);  // PCM
    u16(1);  // mono
    u32(static_cast<uint32_t>(rate));
    u32(static_cast<uint32_t>(rate) * 2);
    u16(2);
    u16(16);
    h += "data";
    u32(dataBytes);
    return h;
}

}  // namespace gaia::speech
