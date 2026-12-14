// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Media tools over OpenAI-compatible endpoints, which Lemonade serves:
//   transcribe_audio  POST /audio/transcriptions (Whisper)
//   generate_image    POST /images/generations   (Stable Diffusion / TheNoise)
//   list_sd_models    GET  /models               (downloaded image models)
//   generate_music, generate_sound_effect  POST /audio/generations (Lemonade's WAV extension)
//   list_audio_generation_models           GET  /models (downloaded music and sound models)

#pragma once

#include <cstdint>
#include <functional>
#include <stdexcept>
#include <string>

#include "gaia/export.h"
#include "gaia/tool_registry.h"

namespace gaia {

struct GAIA_API MediaEndpoint {
    std::string baseUrl;  // e.g. http://localhost:13305/api/v1
    std::string apiKey;        // sent as Authorization: Bearer, or in apiKeyHeader
    std::string apiKeyHeader;  // non-empty: send apiKey bare in this header
};

/// Saved image creation defaults from GAIA's config.json.
struct GAIA_API ImageSettings {
    std::string model;  // empty = default ("SDXL-Turbo")
    std::string size;   // optional "WIDTHxHEIGHT", empty = model default
    int steps = 0;      // optional 1..100, 0 = model default
};

/// Whether transcribe_media reads `text` as a link (a URL, or a YouTube link pasted without
/// https://) rather than a path on this PC.
GAIA_API bool isMediaLink(const std::string& text);

/// No embedding model is set up for this run, as opposed to one that failed. Thrown by
/// MediaToolsOptions::embed; analysis then cuts sections at pauses and says so.
class EmbedderMissing : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

struct GAIA_API MediaToolsOptions {
    std::string transcribeModel;  // empty: no transcribe_audio
    std::string imageModel;       // explicit override (e.g. --image-model); also enables image tools
    bool enableImageTools = false;  // register generate_image and list_sd_models
    /// Read saved image settings fresh per call (default: GAIA's config.json).
    std::function<ImageSettings()> imageSettings;
    /// Default folder for generated images when output_path is omitted
    /// (default: <GAIA_CONFIG_DIR>/cache/sd/images).
    std::function<std::string()> imageOutputDir;
    /// Where to send each request, resolved per call (so it follows the
    /// agent's endpoint). The audio endpoint may differ (Fireworks hosts
    /// transcription on its own host).
    std::function<MediaEndpoint()> chatEndpoint;
    std::function<MediaEndpoint()> audioEndpoint;  // empty: use chatEndpoint
    /// Returns a refusal for paths the agent may not read or write ("" = ok).
    std::function<std::string(const std::string&)> checkPath;
    /// Register text_to_speech, on demand: GAIA's Kokoro voice from Lemonade's /audio/speech.
    bool enableSpeech = false;
    /// Embeds texts for analyze_transcript, so its sections end where the topic changes. Throws
    /// EmbedderMissing when none is set up, then sections end at pauses and sentences; any
    /// other error ends the analysis.
    std::function<std::vector<std::vector<float>>(const std::vector<std::string>&)> embed;
    /// Register the transcript tools, on demand: refine_transcript, analyze_transcript and export_transcript.
    bool enableTranscripts = false;
    /// Index a file so query_documents and summarize_document can read it: "" on success, else why not.
    std::function<std::string(const std::string&)> indexDocument;
    /// Register dictate_document, on demand: a document read aloud into one MP3 or WAV.
    /// Needs askModel for the listening rewrite.
    bool enableDictation = false;
    /// What one model call returned.
    struct ModelReply {
        std::string text;     ///< without its reasoning
        bool cutOff = false;  ///< it stopped at maxTokens
    };
    /// One reply from the chat model, outside the conversation: (system prompt, prompt, maxTokens).
    /// Throws when the model fails.
    std::function<ModelReply(const std::string&, const std::string&, int)> askModel;
    /// Returns a refusal for paths the agent may not read ("" = ok). Unset = every path may be read.
    std::function<std::string(const std::string&)> checkRead;
    /// True once the user has stopped the turn.
    std::function<bool()> cancelled;
    /// A line of progress for the user while a long tool runs.
    std::function<void(const std::string&)> progress;
    /// Register generate_music, generate_sound_effect and list_audio_generation_models, on demand.
    bool enableAudioGeneration = false;
    /// Folder each generated WAV is kept in (default: <GAIA_CONFIG_DIR>/cache/audio/generations).
    std::function<std::string()> audioOutputDir;
};

class GAIA_API MediaTools {
public:
    static void registerAll(ToolRegistry& registry, MediaToolsOptions options);

    /// Read image_model, image_size, image_steps from GAIA's config.json
    /// (GAIA_CONFIG_FILE -> GAIA_CONFIG_DIR -> GAIA_HOME -> ~/.gaia).
    /// Throws std::runtime_error if config.json exists but is malformed.
    static ImageSettings loadImageSettingsFromConfig();

    /// Default generated images folder (<GAIA_CONFIG_DIR>/cache/sd/images).
    static std::string defaultImageOutputDir();
    /// Default generated audio folder (<GAIA_CONFIG_DIR>/cache/audio/generations).
    static std::string defaultAudioOutputDir();
    /// True when `head` (a file's first bytes) opens a WAV file and the file is at least a header long.
    static bool looksLikeWav(const std::string& head, std::uintmax_t size);

    /// take_screenshot: capture the screen to a PNG with the OS's own tool
    /// (PowerShell + System.Drawing, screencapture, grim / gnome-screenshot /
    /// scrot / ImageMagick). CONFIRM: a screenshot can show anything.
    static ToolInfo screenshotTool(std::function<std::string(const std::string&)> checkPath = {});

    /// Standard base64 decode; throws std::invalid_argument on bad input.
    static std::string base64Decode(const std::string& in);
};

} // namespace gaia
