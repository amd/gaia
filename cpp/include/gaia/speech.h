// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// GAIA's local voice: Lemonade's Kokoro speech model, and the pieces that turn
// a reply from it into one WAV or MP3 file.

#pragma once

#include <array>
#include <cstdint>
#include <stdexcept>
#include <string>
#include <vector>

#include "gaia/export.h"

namespace gaia::speech {

constexpr const char* kModel = "kokoro-v1";
constexpr const char* kDefaultVoice = "af_bella";
/// Read-aloud speed, as a percentage of normal; the same range as the apps' setting.
constexpr int kMinSpeedPercent = 50;
constexpr int kMaxSpeedPercent = 200;
/// Characters sent to Lemonade in one /audio/speech request.
constexpr size_t kChunkChars = 1800;

struct Voice {
    const char* id;
    const char* name;  // "American Female - Bella"
};

/// The voices kokoro-v1 accepts, in the order the apps list them.
GAIA_API const std::vector<Voice>& voices();
GAIA_API bool isVoice(const std::string& id);

/// Why GAIA doesn't offer its voice on this platform, or "" where it does (Windows and Linux).
GAIA_API std::string unofferedReason();

/// `text` cut at sentence ends into pieces of at most `limit` bytes, no text dropped.
/// A run with no sentence end is cut at its last space, and a single long word at a character boundary.
GAIA_API std::vector<std::string> splitText(const std::string& text, size_t limit = kChunkChars);

/// Why `seconds` of audio is far too short to have said `text`, or "" when it is not.
GAIA_API std::string tooShort(const std::string& text, double seconds, double speed);

struct Mp3 {
    std::string frames;  // bare Layer III frames: no ID3 tag, no Xing/Info/VBRI header frame
    double seconds = 0;
};

/// The frames of an MP3 file and their length. Throws std::invalid_argument for anything else.
GAIA_API Mp3 mp3Frames(const std::string& data);

/// What two runs of MP3 frames must share to play as one file: version, sample rate and channel mode.
GAIA_API std::array<int, 3> mp3Shape(const std::string& frames);

/// A 44-byte header for 16-bit mono PCM at `rate` Hz, `dataBytes` long.
GAIA_API std::string wavHeader(int rate, uint32_t dataBytes);

}  // namespace gaia::speech
