// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Joining Lemonade speech responses. Mirrors gaia/audio/lemonade_tts.py.
#pragma once

#include <cctype>
#include <cstdint>
#include <stdexcept>
#include <string>
#include <vector>

namespace gaia::speech {

inline std::vector<std::string> split(const std::string& text) {
    std::vector<std::string> chunks;
    for (size_t first = 0; first < text.size();) {
        if (std::isspace(static_cast<unsigned char>(text[first]))) {
            ++first;
            continue;
        }
        size_t end = first, sentence = 0, word = 0;
        for (size_t i = 0; end < text.size() && i < 1800; ++i) {
            if (std::isspace(static_cast<unsigned char>(text[end]))) {
                word = end;
                if (std::string(".!?").find(text[end - 1]) != std::string::npos ||
                    (end >= 3 && (text.compare(end - 3, 3, "\xe3\x80\x82") == 0 ||
                                  text.compare(end - 3, 3, "\xef\xbc\x81") == 0 ||
                                  text.compare(end - 3, 3, "\xef\xbc\x9f") == 0))) sentence = end;
            }
            do { ++end; } while (end < text.size() && (text[end] & 0xc0) == 0x80);
        }
        if (end < text.size() && !std::isspace(static_cast<unsigned char>(text[end]))) {
            if (sentence) end = sentence;
            else if (word) end = word;
        }
        chunks.push_back(text.substr(first, end - first));
        first = end;
    }
    return chunks;
}

inline std::string wavHeader(uint32_t bytes, uint32_t rate) {
    std::string header = "RIFF";
    auto put = [&](uint32_t n) {
        for (int i = 0; i < 4; ++i) header.push_back(static_cast<char>((n >> (8 * i)) & 255));
    };
    put(36 + bytes);
    header += "WAVEfmt ";
    put(16);
    put(0x00010001); // mono PCM
    put(rate);
    put(rate * 2);
    put(0x00100002); // 16 bits, 2 bytes per sample
    header += "data";
    put(bytes);
    return header;
}

// Discard per-piece tags and seek tables, which would truncate playback of the
// joined file. Validate every frame, including the last, before writing a piece.
inline double mp3Frames(std::string& data, int& shape) {
    static constexpr int rates[][3] = {{11025, 12000, 8000}, {}, {22050, 24000, 16000}, {44100, 48000, 32000}};
    static constexpr int bitrates[][15] = {{0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160},
                                           {0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320}};
    size_t start = 0, end = data.size();
    if (end >= 10 && data.compare(0, 3, "ID3") == 0) {
        for (int i = 6; i < 10; ++i) {
            if (data[i] & 128) throw std::runtime_error("Invalid MP3 tag size");
            start = (start << 7) + data[i];
        }
        start += (data[5] & 16) ? 20 : 10;
    }
    if (start > end) throw std::runtime_error("Truncated MP3 tag");
    if (end - start >= 128 && data.compare(end - 128, 3, "TAG") == 0) end -= 128;
    double seconds = 0;
    for (size_t pos = start; pos < end;) {
        const auto* h = reinterpret_cast<const unsigned char*>(data.data() + pos);
        if (end - pos < 4 || h[0] != 255 || (h[1] & 0xe6) != 0xe2)
            throw std::runtime_error("Invalid MP3 frame");
        const int version = (h[1] >> 3) & 3, br = h[2] >> 4, ri = (h[2] >> 2) & 3, mode = h[3] >> 6;
        if (version == 1 || br == 0 || br == 15 || ri == 3) throw std::runtime_error("Unsupported MP3 header");
        const bool mpeg1 = version == 3;
        const int rate = rates[version][ri], samples = mpeg1 ? 1152 : 576;
        const size_t length = samples / 8 * bitrates[mpeg1][br] * 1000 / rate + ((h[2] >> 1) & 1);
        if (length > end - pos) throw std::runtime_error("Truncated MP3 frame");
        const size_t tag = 4 + (mpeg1 ? (mode == 3 ? 17 : 32) : (mode == 3 ? 9 : 17));
        if (pos == start && ((length >= tag + 4 && (data.compare(pos + tag, 4, "Xing") == 0 ||
                                                     data.compare(pos + tag, 4, "Info") == 0)) ||
                             (length >= 40 && data.compare(pos + 36, 4, "VBRI") == 0))) {
            start = pos += length;
            continue;
        }
        const int frameShape = rate * 4 + mode;
        if (shape && shape != frameShape) throw std::runtime_error("MP3 format changed during speech");
        shape = frameShape;
        seconds += static_cast<double>(samples) / rate;
        pos += length;
    }
    if (!seconds) throw std::runtime_error("No MP3 speech frames");
    data.resize(end);
    data.erase(0, start);
    return seconds;
}

} // namespace gaia::speech
