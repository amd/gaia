// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// MCP server registry — resolves a server *id* to a launchable server config.
// Reads the same on-disk format the Python runtime uses:
//   - src/gaia/mcp/client/config.py       (MCPConfig, the read path)
//   - src/gaia/connectors/mcp_server.py   (McpServerHandler, the write path)
//
// A server configured once is reachable from both runtimes; `$keyring`
// references are read from the OS keyring.

#pragma once

#include <map>
#include <mutex>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include "gaia/export.h"

namespace gaia {

using json = nlohmann::json;

#ifdef _MSC_VER
#pragma warning(push)
#pragma warning(disable : 4275)  // exported type derives from non-exported std::runtime_error
#endif

/// Raised when the registry cannot hand back a launchable server config:
/// no config file, malformed JSON, unknown id, disabled entry, or an entry
/// whose credentials this runtime cannot resolve.
///
/// Every message names the id (when there is one), the paths searched, and
/// what the caller can do about it. A skill that silently loses its MCP tools
/// produces an agent confidently claiming it cannot do something it was
/// configured to do, so nothing here degrades quietly.
class GAIA_API MCPRegistryError : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

#ifdef _MSC_VER
#pragma warning(pop)
#endif

/// Read-only registry over the `mcpServers` map on disk.
///
/// File shape (identical to Python's, and to the Anthropic/Claude convention):
/// @code
///   {
///     "mcpServers": {
///       "mcp-github": {
///         "command": "npx",
///         "args": ["-y", "@modelcontextprotocol/server-github"],
///         "env": {"GITHUB_TOKEN": "ghp_..."},
///         "description": "GitHub repository access"
///       },
///       "remote-tools": {
///         "type": "http",
///         "url": "http://localhost:8000/mcp",
///         "headers": {"Authorization": "Bearer ${MCP_API_KEY}"}
///       }
///     }
///   }
/// @endcode
/// Ids are whatever the file uses; servers added by `gaia connectors` are keyed
/// by their catalog id (for example `mcp-github` or `mcp-memory`).
/// Unknown top-level keys are ignored, so the package-shipped descriptor at
/// `src/gaia/mcp/mcp.json` (which also carries `clients`, `tools`, …) loads
/// unchanged. `servers` is accepted as an alias for `mcpServers`, matching
/// Python's `MCPConfig._read_servers()`.
///
/// Search paths, lowest precedence first, under the GAIA home (`$GAIA_HOME`,
/// else `$GAIA_CONFIG_DIR`, else `~/.gaia`):
///   1. `mcp.json`         — accepted for hand-written configs
///   2. `mcp_servers.json` — what `gaia connectors` writes and the Python
///                           runtime reads; wins on conflicting ids
///
/// Python does not read `mcp.json` from the GAIA home, so an id that lives only
/// there resolves in C++ and is invisible to Python. Prefer `mcp_servers.json`
/// for anything both runtimes must see; gaiacpp connects the user's servers
/// from that file alone.
///
/// Unlike Python, the C++ registry deliberately does **not** pick up an
/// `mcp_servers.json` from the current working directory: this registry
/// launches subprocesses, and a native binary that spawns commands named by a
/// file in whatever directory it happens to be started from is an attack
/// surface an OEM-shipped agent should not have.
///
/// Usage:
/// @code
///   MCPRegistry registry;
///   json config = registry.require("mcp-github");  // throws with the available ids
///   agent.connectMcpServer("mcp-github", config);
/// @endcode
class GAIA_API MCPRegistry {
public:
    /// Construct over the default search paths (see class docs).
    MCPRegistry();

    /// Construct over explicit files, lowest precedence first (tests, embedders).
    /// @throws std::invalid_argument if `searchPaths` is empty.
    explicit MCPRegistry(std::vector<std::string> searchPaths);

    /// The GAIA home: `$GAIA_HOME`, else `$GAIA_CONFIG_DIR`, else `~/.gaia`
    /// (`%USERPROFILE%\.gaia` on Windows).
    static std::string configDir();

    /// Files the default-constructed registry reads, lowest precedence first.
    static std::vector<std::string> defaultSearchPaths();

    /// Look up a server id.
    /// @return For a stdio entry, the entry with `command`, `args` and `env`
    ///         normalized (`args` an array of strings, `env` an object of
    ///         strings, both present even when the file omits them). For a
    ///         Streamable HTTP entry (`"type": "http"` / `"streamable-http"`,
    ///         or a `url` with no `type` and no `command`), the entry with
    ///         `headers` normalized to an object of strings; `${VAR}` in header
    ///         values is kept for `MCPClient::fromConfig()` to expand. Every
    ///         other key is left intact — ready for `MCPClient::fromConfig()` /
    ///         `Agent::connectMcpServer()`. `std::nullopt` when no entry with
    ///         that id exists.
    /// @throws MCPRegistryError if no config file exists, a config file is
    ///         malformed, or the entry exists but is not launchable: missing
    ///         `command` (stdio) or http(s) `url` (HTTP), both `command` and
    ///         `url` with no `type`, `disabled: true`, a `type` other than
    ///         stdio/http/streamable-http, or a `$keyring` credential
    ///         reference the OS keyring can't answer.
    std::optional<json> resolve(const std::string& id) const;

    /// Like resolve(), but an unknown id is an error naming the id, the paths
    /// searched, and the ids that *are* available.
    /// @throws MCPRegistryError always, when the id cannot be resolved.
    json require(const std::string& id) const;

    /// True when the entry is marked `"disabled": true`. Lets a caller walk
    /// listServers() and skip switched-off servers instead of taking the throw
    /// from resolve().
    /// @throws MCPRegistryError if the id is unknown, or on any load failure.
    bool isDisabled(const std::string& id) const;

    /// All configured server ids, sorted, including entries marked `disabled`.
    /// @throws MCPRegistryError if no config file exists or one is malformed.
    std::vector<std::string> listServers() const;

    /// The file entries are read from — the highest-precedence file that
    /// exists. When none exists, the path the user should create
    /// (`<configDir>/mcp_servers.json` for a default-constructed registry).
    std::string configPath() const;

    /// Every path this registry searches, lowest precedence first.
    const std::vector<std::string>& searchPaths() const { return searchPaths_; }

    /// True when at least one searched file exists. Use this to probe before
    /// calling resolve() on a machine with no MCP config at all.
    /// @throws MCPRegistryError if a path cannot be stat'd (e.g. permissions) —
    ///         "could not tell" is not the same answer as "not configured".
    bool configExists() const;

    /// Drop the cached parse so the next call re-reads from disk.
    void reload();

    // Holds a mutex guarding the parse cache, so instances are pinned.
    MCPRegistry(const MCPRegistry&) = delete;
    MCPRegistry& operator=(const MCPRegistry&) = delete;

private:
    /// Parse the search paths into servers_. Caller must hold mutex_.
    void ensureLoadedLocked() const;

    /// Validate and normalize one raw entry into a launchable config.
    /// Caller must hold mutex_.
    /// @throws MCPRegistryError with an actionable message.
    json normalizeEntry(const std::string& id, const json& entry) const;

    /// Build the "not configured, here is what is" error. Caller must hold mutex_.
    MCPRegistryError unknownIdError(const std::string& id) const;

    /// fs::exists() that turns an un-stat-able path into a loud error.
    static bool pathExists(const std::string& path);

    /// "searched: a, b" — reused by every error message.
    std::string searchedPathsSuffix() const;

    /// The file a user should write to: the highest-precedence search path.
    std::string writeTargetPath() const;

    std::vector<std::string> searchPaths_;

    mutable std::mutex mutex_;
    mutable bool loaded_ = false;
    mutable std::map<std::string, json> servers_;
    /// id -> the file it came from, so errors name the file the reader must edit.
    mutable std::map<std::string, std::string> entrySource_;
};

/// The flagship agent's id in GAIA's activations ledger.
inline constexpr char kFlagshipAgentId[] = "installed:gaia";

/// Every id in GAIA's connector catalog (`gaia.connectors.registry.REGISTRY`).
/// A catalog MCP server stays off for an agent until it is activated for it.
GAIA_API const std::vector<std::string>& connectorCatalogIds();

/// Where GAIA keeps the per-agent activations ledger:
/// `~/.gaia/connectors/activations.json`. The Python runtime reads it there
/// whatever `GAIA_HOME` says, so this does too.
GAIA_API std::string mcpActivationsPath();

/// The ledger's `{connector_id: {agent_id: bool}}` map, or an empty object
/// when the file doesn't exist.
/// @throws MCPRegistryError when the file can't be read or has the wrong shape.
GAIA_API json loadMcpActivations(const std::string& path);

/// Whether `agentId` gets MCP server `serverId`'s tools, by the rule Python's
/// `is_mcp_server_active()` applies: an entry in `activations` wins; with none,
/// a server the user added is on for the flagship and a catalog one is off.
GAIA_API bool isMcpServerActive(const std::string& serverId, const std::string& agentId,
                                const json& activations);

} // namespace gaia
