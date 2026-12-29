// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// MCP (Model Context Protocol) client for interacting with MCP servers.
// Ported from Python:
//   - src/gaia/mcp/client/mcp_client.py (MCPClient, MCPTool)
//   - src/gaia/mcp/client/transports/base.py (MCPTransport)
//   - src/gaia/mcp/client/transports/stdio.py (StdioTransport)
//   - src/gaia/mcp/client/transports/http.py  (HttpTransport)
//
// The MCP client speaks JSON-RPC 2.0 over a pluggable transport: a subprocess
// on stdin/stdout (StdioTransport) or MCP Streamable HTTP (HttpTransport).

#pragma once

#include <chrono>
#include <functional>
#include <map>
#include <memory>
#include <stdexcept>
#include <optional>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include "types.h"
#include "gaia/http_client.h"
#include "gaia/export.h"

namespace gaia {

using json = nlohmann::json;

/// Decide whether an MCP tool must be gated behind user confirmation.
///
/// Fails closed: a tool is exempt ONLY when the server proves it read-only.
/// All of these must hold:
///   1. the tool has a name;
///   2. `annotations["readOnlyHint"]` is the JSON boolean `true` (a string
///      "true", a missing key, or a non-object `annotations` does not count); and
///   3. the tool name contains no state-changing verb.
///
/// Everything else — no annotations, `readOnlyHint: false`, a non-boolean
/// value, or a read-only claim contradicted by a name like `delete_file` —
/// requires confirmation. MCP tool names are chosen by the server, so they can
/// never be matched against a static allowlist; this classifier is what stands
/// between an injected `mcp_*_delete_file` call and execution.
///
/// Note that condition 2 trusts the server's own claim; condition 3 is the
/// counterweight, and it only knows the verbs listed in mcp_client.cpp. Treat
/// the exemption as protection against a careless server, not a hostile one.
///
/// Name matching is case-insensitive and ASCII-only. It splits snake_case,
/// kebab-case, camelCase and screaming-camel (`WRITEFile`) names and matches
/// verbs both as whole words and — for verbs of 4+ characters — as prefixes,
/// so `WRITEfile`, `write2file` and `deletes` are all caught.
GAIA_API bool mcpToolRequiresConfirmation(const std::string& toolName, const json& annotations);

/// The server's own `"timeout"` (seconds) from its mcp_servers.json entry, rounded up
/// to whole seconds, else `fallback`. Mirrors Python server_timeout().
/// @throws std::invalid_argument naming the server when `timeout` is set but is not a
///         number in (0, 600]: a string, a boolean, 0, a negative number, NaN or more.
GAIA_API int mcpServerTimeout(const std::string& name, const json& config, int fallback);

/// The server's own `"alwaysAllow"` from its mcp_servers.json entry: globs over that
/// server's tool names, to pre-approve for the session. Empty when the entry has none.
/// @throws std::invalid_argument naming the server and the entry when it is not an
///         array of non-empty strings no longer than a tool-name glob may be.
GAIA_API std::vector<std::string> mcpAlwaysAllow(const std::string& name, const json& config);

/// A `tools/call` result as the model reads it: the `content[]` blocks joined into one
/// `content` string (text as written, a text resource's text, a line naming an image,
/// audio, binary resource or link), with `structuredContent` kept. When the text is that
/// same structured content as JSON (whole, or the value under its only key `result`), it
/// is kept once, without indentation. `isError: true` comes back as
/// `{"isError": true, "error": <the text>}`. A result with no `content` array is
/// returned unchanged.
GAIA_API json mcpToolResultForModel(const json& result);

/// A request the caller stopped waiting for (its cancel check returned true). The
/// message names the method and the JSON-RPC request id. A stdio server was stopped;
/// an HTTP server was sent `notifications/cancelled` for that id (never for
/// `initialize`, which the spec forbids cancelling).
class GAIA_API MCPCancelledError : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

/// A connector diagnostic for both text consoles and translated app messages.
struct MCPWarning {
    std::string message;
    std::string key;
    json params;
};

/// A yes/no question a server put to the user mid-call (MCP `elicitation/create`, form
/// mode), once checked. Every string is the server's own and untrusted.
struct GAIA_API MCPElicitation {
    std::string server;                 ///< the client's name for the server that asked
    std::string message;                ///< the server's question, as sent
    std::vector<std::string> confirms;  ///< what a yes answers true: each required boolean, described
};

/// The three answers MCP defines: the person agreed, refused, or was never heard from.
enum class MCPElicitationAction { Accept, Decline, Cancel };

struct GAIA_API MCPElicitationAnswer {
    MCPElicitationAction action = MCPElicitationAction::Decline;
    std::string note;  ///< what the model is told with the call's result; "" for nothing
};

/// Who answers a server's question. Setting `ask` before connect() is what makes the client
/// offer the `elicitation` capability (form mode, on a stdio server).
struct GAIA_API MCPElicitationHost {
    /// Puts the question to a person and waits. Runs on the thread inside callTool().
    std::function<MCPElicitationAnswer(const MCPElicitation&)> ask;
    /// One line on a question that was answered no without asking anyone, and why.
    std::function<void(const std::string&)> refused;
};

/// The most questions one tools/call may put to the user; later ones are declined unasked.
constexpr int kMaxMcpElicitationsPerCall = 3;
/// The longest question (bytes) and schema (bytes of JSON) a server may send.
// A desktop approval may quote a whole replacement document or a batch of actions.
constexpr size_t kMaxMcpElicitationMessageBytes = 64 * 1024;
constexpr size_t kMaxMcpElicitationSchemaBytes = 16 * 1024;

/// Represents an MCP tool with its JSON Schema.
/// Mirrors Python MCPTool dataclass.
struct GAIA_API MCPToolSchema {
    std::string name;
    std::string description;
    json inputSchema; // JSON Schema for tool parameters

    /// MCP tool annotations (`annotations` in the tools/list response).
    /// Always an object: a missing or non-object value is stored as `{}`, which
    /// classifies as "requires confirmation" — never as trusted.
    json annotations = json::object();

    /// Whether this tool must be gated behind user confirmation.
    /// Convenience wrapper over mcpToolRequiresConfirmation().
    bool requiresConfirmation() const;

    /// Convert to GAIA ToolInfo format.
    /// Mirrors Python MCPTool.to_gaia_format().
    /// Stamps `policy = CONFIRM` unless requiresConfirmation() is false.
    ToolInfo toToolInfo(const std::string& serverName) const;
};

/// Abstract transport interface for MCP communication.
/// Mirrors Python MCPTransport ABC.
class GAIA_API MCPTransport {
public:
    virtual ~MCPTransport() = default;

    virtual bool connect() = 0;
    virtual void disconnect() = 0;
    virtual json sendRequest(const std::string& method, const json& params = json::object()) = 0;
    virtual bool isConnected() const = 0;

    /// Send a JSON-RPC notification (no id, no reply expected).
    /// The default throws std::logic_error: a transport that cannot notify must
    /// not let MCPClient::connect() believe the handshake completed.
    virtual void sendNotification(const std::string& method, const json& params = json::object());

    /// Polled while a request waits for its reply. When it returns true the wait
    /// ends with MCPCancelledError (see it for what the server is told). Unset (the default), a request waits out its timeout.
    virtual void setCancelCheck(std::function<bool()> check) { cancelCheck_ = std::move(check); }

    /// Receives the `params` of each `notifications/progress` for the tools/call
    /// in flight. Setting one makes tools/call carry `_meta.progressToken`; on
    /// stdio each matching progress also restarts the call's timeout. Over HTTP
    /// the callback runs on the request's helper thread when a cancel check is set.
    virtual void setProgressCallback(std::function<void(const json&)> onProgress) {
        onProgress_ = std::move(onProgress);
    }

    /// Answers a request the server sends while `inFlight` (the client's own request) waits:
    /// returns the whole JSON-RPC reply to write back, or null to leave it unanswered.
    /// Only a transport whose answersServerRequests() is true calls it. Time spent in it is
    /// not counted against the request's timeout.
    using ServerRequestHandler = std::function<json(const std::string& inFlight, const json& request)>;
    virtual void setServerRequestHandler(ServerRequestHandler handler) {
        serverRequestHandler_ = std::move(handler);
    }
    /// Whether this transport can write back a reply to a server's request.
    virtual bool answersServerRequests() const { return false; }

    /// For tests only: the most one call may take, in place of 10x the timeout
    /// (which is at least 10 s), so a test of that limit needn't wait it out.
    void setTotalCallLimitForTest(std::chrono::milliseconds limit) { totalLimitForTest_ = limit; }

protected:
    bool cancelRequested() const { return cancelCheck_ && cancelCheck_(); }
    /// The most one call may take with a `timeoutSec` timeout: 10x it, at most an hour.
    std::chrono::milliseconds totalCallLimit(int timeoutSec) const;

    std::function<bool()> cancelCheck_;
    std::function<void(const json&)> onProgress_;
    ServerRequestHandler serverRequestHandler_;
    std::chrono::milliseconds totalLimitForTest_{0};  // 0 = not set
};

/// Stdio-based transport using subprocess.
/// Mirrors Python StdioTransport.
///
/// Launches an MCP server as a subprocess and communicates via stdin/stdout
/// using newline-delimited JSON-RPC 2.0.
class GAIA_API StdioTransport : public MCPTransport {
public:
    /// Construct with a shell command string (legacy mode).
    explicit StdioTransport(const std::string& command, int timeout = 30, bool debug = false);

    /// One argument as it must be written on the server's command line so the
    /// server receives exactly `arg`: for /bin/sh, or for a Windows command line.
    static std::string quoteArgument(const std::string& arg, bool windows);

    /// Construct with command + args (modern mode, matches Anthropic config format).
    StdioTransport(const std::string& command, const std::vector<std::string>& args,
                   int timeout = 30, bool debug = false);

    /// Construct with command + args + environment overrides.
    /// @param env  Additional environment variables to set in the server process.
    ///             These are merged with the parent process environment.
    StdioTransport(const std::string& command, const std::vector<std::string>& args,
                   const std::map<std::string, std::string>& env,
                   int timeout = 30, bool debug = false);

    ~StdioTransport() override;

    // Non-copyable, movable
    StdioTransport(const StdioTransport&) = delete;
    StdioTransport& operator=(const StdioTransport&) = delete;
    StdioTransport(StdioTransport&& other) noexcept;
    StdioTransport& operator=(StdioTransport&& other) noexcept;

    bool connect() override;
    void disconnect() override;
    json sendRequest(const std::string& method, const json& params = json::object()) override;
    void sendNotification(const std::string& method, const json& params = json::object()) override;
    bool isConnected() const override;
    bool answersServerRequests() const override { return true; }

private:
    std::string command_;
    std::vector<std::string> args_;
    std::map<std::string, std::string> envVars_; // Additional env vars for the server process
    int timeout_;
    bool debug_;
    int requestId_ = 0;

    // Platform-specific process handle
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

/// MCP Streamable HTTP transport (MCP spec 2025-03-26 and later).
/// Mirrors Python HTTPTransport.
///
/// Every JSON-RPC message is a POST to one endpoint URL with
/// `Accept: application/json, text/event-stream`. The server answers with a
/// JSON body or an SSE stream; the event whose `id` matches the request is the
/// reply, and server messages sent ahead of it are skipped, except an
/// `elicitation/create`: this transport cannot answer one, so the call fails. The
/// `Mcp-Session-Id` returned by `initialize` and the negotiated
/// `MCP-Protocol-Version` are sent on every later request.
///
/// Every failure throws (HttpError or std::runtime_error) naming the URL, the
/// HTTP status when there is one, and what to check.
class GAIA_API HttpTransport : public MCPTransport {
public:
    /// @param url      The server's MCP endpoint, http:// or https://.
    /// @param headers  Sent on every request (e.g. Authorization). Values are
    ///                 used verbatim; `${VAR}` expansion is fromConfig()'s job.
    /// @throws std::invalid_argument if the URL is not http(s) or timeout <= 0.
    HttpTransport(std::string url, HttpHeaders headers = {}, int timeout = 30,
                  bool debug = false);
    ~HttpTransport() override;

    HttpTransport(const HttpTransport&) = delete;
    HttpTransport& operator=(const HttpTransport&) = delete;

    /// Marks the transport ready; HTTP has nothing to open until `initialize`.
    bool connect() override;
    void disconnect() override;
    json sendRequest(const std::string& method, const json& params = json::object()) override;
    /// POSTs the notification; the server must accept it with a 2xx (spec: 202).
    void sendNotification(const std::string& method, const json& params = json::object()) override;
    bool isConnected() const override;

    const std::string& url() const { return url_; }
    /// Session id the server assigned on `initialize` (empty if it assigned none).
    const std::string& sessionId() const { return sessionId_; }
    /// Protocol version the server answered `initialize` with (empty before).
    const std::string& protocolVersion() const { return protocolVersion_; }

    void setCancelCheck(std::function<bool()> check) override;

private:
    HttpHeaders requestHeaders() const;
    [[noreturn]] void rethrowHttpError(const HttpError& e, const std::string& method,
                                       const std::string& note = "");
    /// Best-effort `notifications/cancelled` for `id`; returns what went wrong, or "".
    std::string cancelOnServer(int id, const std::string& reason);

    std::string url_;
    std::string displayUrl_;  // url_ with its sign-in part and secret query values redacted
    int timeout_;
    int connectTimeout_;
    bool debug_;
    int requestId_ = 0;
    bool connected_ = false;
    std::string sessionId_;
    std::string protocolVersion_;
    std::unique_ptr<HttpClient> http_;
};

/// Expand `${VAR}` references in an MCP config value from the environment.
/// A referenced variable that is unset is an error naming it, never an empty
/// substitution (which would send `Authorization: Bearer ` and surface later
/// as a confusing 401). A `$` not followed by `{` is kept literally.
/// @param context  Where the value came from, for the error message.
/// @throws std::invalid_argument on an unset variable or an unterminated `${`.
GAIA_API std::string expandMcpEnvVars(const std::string& value, const std::string& context);

/// MCP client for interacting with an MCP server.
/// Mirrors Python MCPClient.
class GAIA_API MCPClient {
public:
    /// Create client with a transport.
    MCPClient(const std::string& name, std::unique_ptr<MCPTransport> transport,
              bool debug = false);

    /// Create client from a shell command (convenience).
    static MCPClient fromCommand(const std::string& name, const std::string& command,
                                 int timeout = 30, bool debug = false);

    /// Create client from config dict (Anthropic / Claude Code format).
    ///
    /// stdio: `{"command": "...", "args": [...], "env": {...}}`, optionally
    ///        with `"type": "stdio"`.
    /// HTTP:  `{"type": "http" | "streamable-http", "url": "...",
    ///          "headers": {"Authorization": "Bearer ${LEMONADE_API_KEY}"}}`;
    ///        `type` may be omitted when the entry has a `url` and no
    ///        `command`. Header values expand `${VAR}` (see expandMcpEnvVars()).
    /// Either may set `"timeout"` (seconds, at most 600); `timeout` is used only
    /// when it does not (see mcpServerTimeout()).
    /// @throws std::invalid_argument on an unknown `type`, a missing `command`
    ///         or `url`, an entry carrying both without a `type`, non-string
    ///         headers, an unset `${VAR}`, or a bad `"timeout"`.
    static MCPClient fromConfig(const std::string& name, const json& config,
                                int timeout = 30, bool debug = false);

    ~MCPClient();
    MCPClient(MCPClient&&) noexcept;
    MCPClient& operator=(MCPClient&&) noexcept;

    /// Connect and initialize the MCP server.
    /// @return true if connection and initialization succeeded.
    bool connect();

    /// Disconnect from the MCP server.
    void disconnect();

    /// Check connection status.
    bool isConnected() const;

    /// List available tools from the server.
    /// @param refresh Force refresh from server (default: use cache).
    std::vector<MCPToolSchema> listTools(bool refresh = false);

    /// Entries skipped when the server last listed its tools, with the reason.
    const std::vector<MCPWarning>& toolWarnings() const { return toolWarnings_; }

    /// Call a tool on the MCP server.
    /// @return Tool response as JSON.
    /// @throws std::runtime_error if not connected.
    json callTool(const std::string& toolName, const json& arguments);

    /// What the server declared in `initialize` (tools, resources, prompts…).
    const json& capabilities() const { return capabilities_; }

    /// resources/list — every entry ({uri, name, description, mimeType}),
    /// following pagination. Throws on a JSON-RPC error or when not connected.
    json listResources();

    /// resources/read — the `contents` array for `uri`. Throws on error.
    json readResource(const std::string& uri);

    /// prompts/list — every prompt ({name, description, arguments}). Throws on error.
    json listPrompts();

    /// prompts/get — {description, messages} with `arguments` filled in. Throws on error.
    json getPrompt(const std::string& name, const json& arguments = json::object());

    /// Lets the server put a yes/no question to the user during a tools/call (MCP
    /// elicitation, form mode). Set it before connect(): the capability is offered only
    /// then, and only on a transport that can answer (stdio). The server's request is
    /// answered `decline` without asking when its form is more than required booleans,
    /// or once a call has asked kMaxMcpElicitationsPerCall times; a malformed or oversized
    /// request gets a JSON-RPC error. callTool() then reports it in `client_note`.
    void setElicitationHost(MCPElicitationHost host);
    /// Drain refusals from discovery on the owner thread, before the first tool call.
    std::vector<std::string> takeDiscoveryRefusals();

    /// See MCPTransport::setCancelCheck(): a call in flight ends with MCPCancelledError.
    void setCancelCheck(std::function<bool()> check);

    /// See MCPTransport::setProgressCallback().
    void setProgressCallback(std::function<void(const json&)> onProgress);

    /// setProgressCallback() for a console: each report becomes one line,
    /// "server: message (3/10)", with the server's text clipped and its hidden or
    /// control characters written as [U+XXXX]. At most one line every 250 ms, since a
    /// server may report thousands of times a second.
    void setProgressLineCallback(std::function<void(const std::string&)> show);

    /// Get the server name.
    const std::string& name() const { return name_; }

    /// Get the last error message (if any).
    const std::string& lastError() const { return lastError_; }

private:
    std::string name_;
    std::unique_ptr<MCPTransport> transport_;
    bool debug_;
    json serverInfo_;
    json capabilities_ = json::object();

    /// Send a request and return its `result`; throws naming the server and
    /// method when not connected or the server answers with an error.
    json request(const std::string& method, const json& params);

    struct Elicitation;  // the host, and what the call in flight was asked
    std::shared_ptr<Elicitation> elicitation_;
    std::optional<std::vector<MCPToolSchema>> cachedTools_;
    std::vector<MCPWarning> toolWarnings_;
    std::string lastError_;
};

} // namespace gaia
