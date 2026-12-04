// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// gaiacpp as the GAIA daemon's "gaia" sidecar: the HTTP + SSE contract the
// Agent UI speaks to the Python flagship (hub/agents/gaia/python/gaiapy/
// server.py), at API 2.14 — chat with streaming, tool activity, approvals,
// Stop and bypass. Started by the daemon as `gaiacpp --host H --port P`.

#pragma once

#include <chrono>
#include <string>

namespace gaia {

struct SidecarOptions {
    std::string host = "127.0.0.1";
    int port = 0;
    std::string defaultModel;  // used when a /query names none
    int maxHelpers = -1;       // delegate_task: -1 = sized to the model, 0 = no tool
    // The step limit when a /query names none: a backstop for a runaway turn, high enough that
    // real work never reaches it. The Python flagship's FLAGSHIP_MAX_STEPS.
    int maxSteps = 1000;
    bool skillHints = false;  // name the skill that clearly fits a request
    std::string featureTier;   // "", "auto", "full", or "compact"
    // Off for every chat; a request can't turn them back on.
    bool noMemory = false;
    bool noWeb = false;
    bool noSkills = false;
    bool noLearnedSkills = false;  // skills run as written, without corrections saved in memory
    bool noDocuments = false;  // no document or code search, and no embedding model
    bool noVision = false;     // no analyze_image; a turn that attaches an image is refused
    int ctxSize = 0;  // context window; 0 = 32768
    // How long an approval card waits before the call is refused; GAIA_CONFIRM_TIMEOUT_MS sets it.
    std::chrono::milliseconds confirmTimeout = std::chrono::minutes(10);
};

/// Serve until stopped. Throws std::runtime_error when the token is missing
/// or the port can't be bound.
int runSidecar(const SidecarOptions& options);

} // namespace gaia
