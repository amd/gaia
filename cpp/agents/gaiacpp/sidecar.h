// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// gaiacpp as the GAIA daemon's "gaia" sidecar: the HTTP + SSE contract the
// Agent UI speaks to the Python flagship (hub/agents/gaia/python/gaiapy/
// server.py), at API 2.14 — chat with streaming, tool activity, approvals,
// Stop and bypass. Started by the daemon as `gaiacpp --host H --port P`.

#pragma once

#include <chrono>
#include <optional>
#include <string>
#include <vector>

#include "gaia/types.h"
#include "gaia/web_tools.h"

namespace gaia {

struct SidecarOptions {
    std::string host = "127.0.0.1";
    int port = 0;
    std::string defaultModel;  // used when a /query names none
    std::string baseUrl;       // --base-url; beats GAIA_BASE_URL. "" = that variable, else GAIA's own server
    int maxHelpers = -1;       // delegate_task: -1 = sized to the model, 0 = no tool
    std::string featureTier;   // "", "auto", "full", or "compact"
    // Off for every chat; a request can't turn them back on.
    bool noMemory = false;
    WebRequestLimits webLimits;
    bool noWeb = false;
    bool noSkills = false;
    bool noLearnedSkills = false;  // skills run as written, without corrections saved in memory
    size_t mcpToolLimit = 0;  // Zero leaves the configured tool set intact.
    size_t chunkSize = 500;
    std::optional<size_t> chunkOverlap;
    size_t maxChunks = 0;  // No additional ceiling on document retrieval.
    std::string embeddingModel;  // optional override for local document search
    bool noDocuments = false;  // no document or code search, and no embedding model
    bool noBrowser = false;
    bool noFileTools = false;
    bool noScratchpad = false;
    bool noStepList = false;
    bool noImageGeneration = false;
    bool enable3dTools = false;
    bool noAudioGeneration = false;
    bool noMedia = false;
    std::string transcribeModel, imageModel;
    bool noVision = false;     // no analyze_image; a turn that attaches an image is refused
    int ctxSize = 0;  // context window; 0 = 32768
    // What --native-tools asked for, for every chat's every turn. Empty keeps the
    // old choice: fireworks.* -> Always, others -> Auto.
    std::optional<NativeToolCalls> nativeToolCalls;
    // GAIA_RESEND_REASONING=1: send a reply's reasoning back within its turn, as -p does.
    bool resendReasoning = false;
    // The settings file's role, for every chat: a /query adds to disallowedTools, never removes.
    std::string skillManifest;  // absolute; the folder changes with each chat
    std::string skillSet;
    std::vector<std::string> disallowedTools;
    std::vector<std::string> allowedTools;  // a /query's allowed_tools narrows it further, never widens
    std::string settingsFile;  // where they came from, for a message
    // Suggest skill corrections from what the user typed, while no chat is running. A person approves each one.
    bool learning = false;
    bool learningFromSettings = false;
    bool reviewInstalledSkills = false;
    bool autoSkills = true;  // bounded, workspace-only skills from independent successful turns
    std::string learningMode = "full";
    int learningIdleSeconds = 60;  // how long the sidecar is quiet before a review starts
    int mcpIdleSeconds = 15 * 60;  // how long a chat goes unused before its MCP servers stop
    // How long an approval card waits before the call is refused; GAIA_CONFIRM_TIMEOUT_MS sets it.
    std::chrono::milliseconds confirmTimeout = std::chrono::minutes(10);
    // GAIA_AUTO_APPROVE_TOOLS: gated tools run unasked in every chat, as on the Python agent.
    // A run's own skip_permissions or full access, which go further, still decide for that run.
    bool preApproveTools = false;
    bool enableImageEditing = false;
};

/// A refusal or failure (failed) and the time limit put a notice in "answer".
/// Only a completed reply can tell Undo which scratch files to leave out of Outputs.
inline std::string answerForFileChanges(const json& terminal) {
    if (terminal.value("type", "") != "final" || terminal.value("failed", false) ||
        terminal.value("time_limit_reached", false)) return {};
    return terminal.value("answer", "");
}

/// Serve until stopped. Throws std::runtime_error when the token is missing
/// or the port can't be bound.
int runSidecar(const SidecarOptions& options);

} // namespace gaia
