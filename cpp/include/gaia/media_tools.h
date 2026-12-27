// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Media tools over OpenAI-compatible endpoints, which Lemonade serves:
//   text_to_speech / dictate_document POST /audio/speech (local Kokoro)
//   transcribe_audio  POST /audio/transcriptions (Whisper)
//   generate_music / generate_sound_effect  POST /audio/generations (Lemonade WAV)
//   generate_image    POST /images/generations   (Stable Diffusion / TheNoise)
//   list_sd_models    GET  /models               (downloaded image models)

#pragma once

#include <cstdint>
#include <functional>
#include <memory>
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

struct GAIA_API MediaToolsOptions {
    std::string transcribeModel;  // empty: no transcribe_audio
    bool localTranscription = false;  // require a downloaded model on this PC
    std::string imageModel;       // explicit override (e.g. --image-model); also enables image tools
    bool enableImageTools = false;  // register image generation, history and model discovery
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
    bool enableAudioGeneration = false;
    std::function<std::shared_ptr<void>(const std::string&)> holdModel;
    std::function<bool()> cancelled;
    std::function<void(const std::string&)> speechProgress;
    /// Read-only attachments may be outside the writable workspace.
    std::function<std::string(const std::string&)> checkDocument;
    /// One plain chat-model reply, with tools disabled, for a listening script.
    std::function<std::string(const std::string&)> rewriteForListening;
    /// Recording stages and findings use the same event fields as the Agent UI.
    std::function<void(const std::string&, const std::string&, const json&)> recordingProgress;
    /// Stream decoded 16 kHz mono signed 16-bit PCM. An empty chunk signals EOF.
    struct AudioStream {
        std::function<std::string()> read;
        std::function<json()> speakerSpans;
        // Private decoder storage for the current chunk. Empty in private chats.
        std::function<json(const std::string&, const json&)> checkpoint;
        std::string notice;
        uint64_t downloadedBytes = 0;
    };
    std::function<AudioStream(const std::string&, uint64_t, int, bool)> decodeAudio;
    /// System instructions and one untrusted transcript window. No tools.
    std::function<std::string(const std::string&, const std::string&)> transcriptReply;
    bool enable3dTools = false;  // opt-in local image-to-GLB, also requires image tools
    bool enableImageEditing = false;
};

class GAIA_API MediaTools {
public:
    static void registerAll(ToolRegistry& registry, MediaToolsOptions options);

    /// Return a host-only reset hook for sessions that support clearing conversation history.
    static void registerAll(ToolRegistry& registry, MediaToolsOptions options, std::function<void()>& clearImages);

    /// Read image_model, image_size, image_steps from GAIA's config.json
    /// (GAIA_CONFIG_FILE -> GAIA_CONFIG_DIR -> GAIA_HOME -> ~/.gaia).
    /// Throws std::runtime_error if config.json exists but is malformed.
    static ImageSettings loadImageSettingsFromConfig();

    /// Default generated images folder (<GAIA_CONFIG_DIR>/cache/sd/images).
    static std::string defaultImageOutputDir();

    /// take_screenshot: capture the screen to a PNG with the OS's own tool
    /// (PowerShell + System.Drawing, screencapture, grim / gnome-screenshot /
    /// scrot / ImageMagick). CONFIRM: a screenshot can show anything.
    static ToolInfo screenshotTool(std::function<std::string(const std::string&)> checkPath = {});

    /// Use the same classification for approval, web policy and the decoder.
    static bool onlineRecording(const std::string& path);

    /// Standard base64 decode; throws std::invalid_argument on bad input.
    static std::string base64Decode(const std::string& in);
};

} // namespace gaia
