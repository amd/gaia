// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Speech output over Lemonade's POST /audio/speech (the Kokoro voice, model
// kokoro-v1), the native counterpart of the Python flagship's tools:
//   text_to_speech    text -> one WAV or MP3
//   dictate_document  a PDF, Word, text or Markdown file -> one WAV or MP3
// Names and arguments match the Python tools, so the apps show both the same.
// Recordings go to GAIA's audio folder, where the Agent UI plays them; an
// output_path adds a copy where the user asked.

#pragma once

#include <functional>
#include <string>
#include <utility>

#include "gaia/dictation.h"
#include "gaia/export.h"
#include "gaia/media_tools.h"
#include "gaia/tool_registry.h"

namespace gaia {

struct GAIA_API SpeechToolsOptions {
    /// The Lemonade server, resolved per call so it follows the agent's endpoint.
    std::function<MediaEndpoint()> endpoint;
    /// A refusal for a path the agent may not read or write ("" = ok).
    std::function<std::string(const std::string&)> checkPath;
    /// GAIA's audio folder (<GAIA config dir>/cache/audio/generations); created on use.
    std::function<std::string()> audioFolder;
    /// The read-aloud voice ("" for none saved) and speed (1.0 is normal) the user
    /// chose in the apps. Throws with the reason the saved settings can't be read.
    std::function<std::pair<std::string, double>()> savedVoice;
    /// The chat model, for a listening rewrite. Empty: dictate_document reads as written only.
    dictation::AskFunction ask;
    /// True once the user pressed Stop; checked between pieces.
    std::function<bool()> cancelled;
    /// Progress for the running tool's row ("Recording about 4 min of audio: part 2 of 9").
    std::function<void(const std::string&)> progress;
    std::string model = "kokoro-v1";
};

class GAIA_API SpeechTools {
public:
    /// Registers text_to_speech and dictate_document, except where unofferedReason() says why not.
    static void registerAll(ToolRegistry& registry, SpeechToolsOptions options);

    /// Why GAIA doesn't offer its local voice on this platform, or "" where it does.
    /// Mirrors Python's speech_output_unproven_reason(): proven on Windows and Linux.
    static std::string unofferedReason();

    /// (the MPEG Layer III frames in `data`, their length in seconds), without ID3
    /// tags or a Xing/Info header, so several replies join into one file.
    /// Throws std::invalid_argument when `data` holds anything else.
    static std::pair<std::string, double> mp3Frames(const std::string& data);

    static constexpr const char* kDefaultVoice = "af_bella";
};

}  // namespace gaia
