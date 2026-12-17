// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// `gaiacpp --acp`: the Agent Client Protocol (ACP version 1: JSON-RPC 2.0, one
// message per line) on stdin/stdout, so ACP clients such as Open WebUI and Zed
// can run GAIA as their agent.
//
// A session runs the StdioServer the GAIA terminal UI drives, fed through an
// in-process pipe, so approvals, Stop and model switching work as they do in
// the terminal app. This server translates between the two protocols, and saves
// each session after every turn so a later process can resume it.

#pragma once

#include <functional>
#include <iosfwd>
#include <memory>
#include <string>

#include "stdio_server.h"

namespace gaia {

class GaiaAgent;

/// One session's agent, and the options its StdioServer runs with.
struct AcpBackend {
    std::unique_ptr<GaiaAgent> agent;
    StdioOptions stdio;
};

struct AcpOptions {
    std::string agentVersion;
    /// Builds the agent for a new or resumed session. Called with the process
    /// already in the session's folder. @throws on a setup the session can't run with.
    std::function<AcpBackend()> open;
    /// Where sessions are saved; empty = SessionStore's default (<GAIA home>/sessions).
    std::string sessionsDir;
    /// Where images a prompt carries are saved for the agent to open; empty = the temp folder.
    std::string attachmentsDir;
    std::ostream* log = nullptr;  // diagnostics; null = std::cerr
    /// Leave the process at once when a write to stdout fails.
    bool exitWhenHostGone = false;
};

class AcpServer {
public:
    static constexpr int kProtocolVersion = 1;

    AcpServer(std::istream& in, std::ostream& out, AcpOptions options);
    ~AcpServer();

    /// Serve until stdin closes. Returns the exit code.
    int run();

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

}  // namespace gaia
