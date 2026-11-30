// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// A native harness (gaiacpp, gaiacode) as the GAIA daemon's "gaia" sidecar: the HTTP + SSE
// contract the Agent UI speaks to the Python flagship (hub/agents/gaia/python/gaiapy/
// server.py), at API 2.27 — chat with streaming, tool activity, approvals,
// Stop and bypass. Started by the daemon as `<program> --host H --port P`.

#pragma once

#include <functional>
#include <memory>
#include <string>

#include "gaia_agent.h"

namespace gaia {

struct SidecarOptions {
    std::string host = "127.0.0.1";
    int port = 0;
    std::string defaultModel;  // used when a /query names none
    /// The model when neither the query nor defaultModel names one. Unset, such a query is
    /// refused: the harness has no model proven for it yet.
    std::function<std::string()> fallbackModel;
    /// Names the program in its log and error lines: "gaiacpp". Required.
    std::string program;
    /// What /version reports.
    std::string version;
    /// Whether the harness keeps a memory store, which the /memory routes then serve.
    bool memory = true;
    /// Builds one chat's agent from the folders, shell and switches the sidecar keeps for it.
    /// Required.
    std::function<std::unique_ptr<GaiaAgent>(const AgentConfig&, const GaiaAgent::Options&)> makeAgent;
};

/// Serve until stopped. Throws std::runtime_error when the token is missing
/// or the port can't be bound.
int runSidecar(const SidecarOptions& options);

} // namespace gaia
