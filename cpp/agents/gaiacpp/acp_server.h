// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// `gaiacpp acp`: the Agent Client Protocol (version 1) on stdin and stdout, so
// an ACP client (Open WebUI through Open Terminal, Zed, ...) drives gaiacpp.
// Contract: tests/fixtures/acp/gaiacpp_acp_wire.json.
//
// JSON-RPC 2.0, one message per line. Each session is a StdioServer behind an
// in-memory pipe: this server only translates, so approvals, cancel and model
// switches behave exactly as they do for the GAIA terminal UI.

#pragma once

#include <chrono>
#include <condition_variable>
#include <functional>
#include <iosfwd>
#include <istream>
#include <map>
#include <memory>
#include <mutex>
#include <ostream>
#include <string>
#include <thread>
#include <vector>

#include <gaia/types.h>

#include "stdio_server.h"

namespace gaia {

class GaiaAgent;

/// One session's agent, spoken to in the `--stdio` protocol.
class AcpBackend {
public:
    virtual ~AcpBackend() = default;
    /// One `--stdio` input message: {"gaia_query": ...} or {"gaia_control": ...}.
    virtual void send(const json& message) = 0;
    /// Ids of the chat models the session can switch to.
    /// @throws std::exception when the model server does not list them.
    virtual json models() = 0;
};

/// What `session/new` asked for.
struct AcpSessionRequest {
    std::string cwd;  // absolute
    // name -> an entry in the `mcp.json` shape Agent::connectMcpServer() reads.
    json mcpServers = json::object();
};

/// Receives every `--stdio` event the session writes. May be called before the factory returns.
using AcpEventSink = std::function<void(const json&)>;

/// Builds a session's agent. @throws std::exception with a message the client can show.
using AcpBackendFactory = std::function<std::unique_ptr<AcpBackend>(const AcpSessionRequest&, AcpEventSink)>;

struct AcpOptions {
    std::string agentVersion;
    // How long session/new waits for the session's first status line.
    std::chrono::milliseconds startTimeout = std::chrono::seconds(60);
    std::ostream* log = nullptr;  // diagnostics; null = std::cerr
};

class AcpServer {
public:
    AcpServer(std::istream& in, std::ostream& out, AcpBackendFactory factory, AcpOptions options);
    ~AcpServer();

    /// Serve until stdin closes. Running turns are told to stop on the way out.
    int run();

    /// True while a turn or a model switch is still running in some session.
    bool busy();

    /// Every method this server answers, and every `sessionUpdate` it sends.
    static const std::vector<std::string>& methods();
    static const std::vector<std::string>& updateKinds();

    static constexpr int kProtocolVersion = 1;

private:
    struct Call {
        std::string id;
        std::string tool;
        bool awaitingRun = false;  // raised by an approval; the tool has not started
    };
    struct Permission {
        std::string confirmId;
        std::string callId;
        bool folderPrompt = false;
        bool offeredAlways = false;  ///< "always" was one of the options; otherwise it counts as no
        bool wasRunning = false;  ///< the card showed the call running before the approval was asked
    };
    struct Session {
        std::string id;
        std::string model;
        std::string instructions;  // session/new's systemPrompt, added to every prompt
        bool started = false;
        json modelIds = json::array();
        enum class Op { None, Prompt, Model } op = Op::None;
        json opId;                 // the request owed a reply
        bool legacyModelReply = false;  // session/set_model answers {}
        bool cancelRequested = false;
        bool streamed = false;     // answer text already went out as chunks
        bool retracted = false;    // the streamed answer is being tried again
        int nextCall = 0;
        std::vector<Call> open;
        std::map<std::string, Permission> permissions;  // by the id of our request
        // Last, so it goes first: ending it waits for the thread that writes the fields above.
        std::unique_ptr<AcpBackend> backend;
    };

    void handleLine(const std::string& line);
    void handleRequest(const json& id, const std::string& method, const json& params);
    void handleNotification(const std::string& method, const json& params);
    void handleResponse(const json& message);

    json initialize();
    void newSession(const json& id, const json& params);
    void prompt(const json& id, const json& params);
    void setModel(const json& id, const json& params, bool legacy);
    void cancel(const json& params);

    /// Called on the session's own thread for each `--stdio` event.
    void onEvent(Session& s, const json& event);
    void onToolCall(Session& s, const json& event);
    void onToolResult(Session& s, const json& event);
    void onConfirmation(Session& s, const json& event);
    void onTerminal(Session& s, const json& event, bool failed);
    void closeCalls(Session& s, bool failed);

    std::shared_ptr<Session> findSession(const json& params);
    static json configOptions(const Session& s);
    static json legacyModels(const Session& s);

    void update(const Session& s, json update);
    void respond(const json& id, const json& result);
    void respondError(const json& id, int code, const std::string& message);
    void writeMessage(const json& message);
    void note(const std::string& line);

    std::istream& in_;
    std::ostream& out_;
    AcpBackendFactory factory_;
    AcpOptions options_;

    std::mutex outMutex_;
    std::mutex logMutex_;
    std::mutex mutex_;  // sessions and their state
    std::condition_variable startedCv_;
    std::map<std::string, std::shared_ptr<Session>> sessions_;
    bool initialized_ = false;
    int nextRequest_ = 0;
};

/// The text of a `session/prompt` content array, as one query. The session's instructions
/// and text marked for the assistant alone (an app's instructions) go first, labelled as such.
/// @throws std::invalid_argument naming the block gaiacpp can't read.
std::string acpPromptText(const json& blocks, const std::string& sessionInstructions = "");

/// `session/new`'s `systemPrompt` as text, "" when absent. Only `append` mode and text blocks.
/// @throws std::invalid_argument naming what gaiacpp can't take.
std::string acpSystemPrompt(const json& systemPrompt);

/// ACP's `usage` for a `--stdio` final's usage object.
json acpUsage(const json& usage);

/// `session/new`'s `mcpServers` as name -> `mcp.json` entry.
/// @throws std::invalid_argument naming the entry that is wrong or unsupported.
json acpMcpServers(const json& servers);

/// ACP's tool kind for a gaiacpp tool: `risk` from an approval when known, else the tool's name.
std::string acpToolKind(const std::string& tool, const std::string& risk = "");

/// An AcpBackend that runs a real GaiaAgent behind a StdioServer.
class StdioAcpBackend : public AcpBackend {
public:
    StdioAcpBackend(std::unique_ptr<GaiaAgent> agent, StdioOptions options, AcpEventSink sink);
    /// Stops the running turn and waits for the session to end.
    ~StdioAcpBackend() override;

    void send(const json& message) override;
    json models() override;

private:
    class InBuf;
    class OutBuf;

    std::unique_ptr<GaiaAgent> agent_;
    std::unique_ptr<InBuf> inBuf_;
    std::unique_ptr<OutBuf> outBuf_;
    std::istream in_;
    std::ostream out_;
    std::unique_ptr<StdioServer> server_;
    std::thread thread_;
};

}  // namespace gaia
