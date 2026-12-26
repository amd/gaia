// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The `<domain>:<level>[:scope]` permission grammar, local-capability refusal
// gate, and MCP/network connector bridge — the C++ port of
// src/gaia/skills/permissions.py (issue #2799).
//
// Rule: refuse, never warn. SkillLibrary::loadFull() and installFromFolder() /
// installFromHub() enforce refuseLocalCapabilities() so local-capability grants
// (`filesystem`, `database`, `desktop`, `env`) and bare `shell:execute` fail
// loudly with SkillPermissionError before loading or copying files.
// Enforcing refuseUnpolicedBinaries() at load time is a follow-up because
// shipped hub/skills/ such as `automations` and `coding` declare
// `shell:execute:gaia`, `pytest`, `git`, `python`, and `python3`, which do not
// yet have C++ command policies.
//
// Parity notes:
// - Whitespace trimming is ASCII-only (`text_util.h::trimAllSpace`), matching
//   the rest of gaia_core.
// - Level tokens are bounded to 64 bytes and binary names to 128 bytes.
// - The MCPRegistry overload resolves `mcp:connect:<id>` against configured
//   `mcp_servers.json` / `mcp.json` entries (per issue #2799), whereas Python
//   checks its connector catalog.
// - A malformed/unreadable MCP config or a disabled matching server refuses
//   scoped `network:<level>:<scope>` with SkillPermissionError rather than
//   silently degrading to the reserved `"network"` pseudo-connector; unscoped
//   `network:<level>` does not consult the registry and still passes.

#pragma once

#include <map>
#include <optional>
#include <set>
#include <string>
#include <vector>

#include "gaia/export.h"
#include "gaia/skill.h"

namespace gaia {

class MCPRegistry;

#ifdef _MSC_VER
#pragma warning(push)
#pragma warning(disable : 4275)  // SkillError derives from std::runtime_error
#endif

/// Raised when a skill declares a permission this runtime cannot enforce:
/// a local-capability domain (`filesystem`, `database`, `desktop`, `env`),
/// a bare `shell:execute`, a `shell:execute:<binary>` with no command policy,
/// or an `mcp:connect:<id>` whose registry entry cannot be loaded.
class GAIA_API SkillPermissionError : public SkillError {
public:
    using SkillError::SkillError;
};

#ifdef _MSC_VER
#pragma warning(pop)
#endif

/// Reserved pseudo-connector id recording declared raw outbound HTTP egress.
inline constexpr const char* NETWORK_CONNECTOR_ID = "network";

/// Allowed levels per permission domain, matching Python's DOMAIN_LEVELS.
GAIA_API const std::map<std::string, std::set<std::string>>& permissionDomainLevels();

/// Domains that map onto the connector grant model (`mcp`, `network`).
GAIA_API const std::set<std::string>& connectorBridgedDomains();

/// Domains bridged by a scoped, policy-gated binary grant (`shell`).
/// Only meaningful with a scope — see Permission::isBinaryBridged().
GAIA_API const std::set<std::string>& binaryBridgedDomains();

/// Domains a skill's code reaches only through a scoped context (`program`, `scratch`).
GAIA_API const std::set<std::string>& contextBridgedDomains();

/// Domains requiring the deferred sandbox (`database`, `desktop`, `env`, `filesystem`).
GAIA_API const std::set<std::string>& localCapabilityDomains();

/// Binaries for which the C++ runtime currently ships a command policy (`gh` via
/// gaia/gh_policy.h). Callers may pass an explicit override when testing or
/// extending policed binaries; nothing unpoliced is ever silently allowed.
GAIA_API const std::set<std::string>& cppPolicedBinaries();

/// One parsed `<domain>:<level>[:scope]` permission grant.
struct GAIA_API Permission {
    std::string domain;
    std::string level;
    std::optional<std::string> scope;

    /// Render back to `<domain>:<level>` or `<domain>:<level>:<scope>`.
    std::string toString() const;

    bool operator==(const Permission& other) const;
    bool operator!=(const Permission& other) const { return !(*this == other); }

    /// True when this domain maps onto the connector grant model (`network`, `mcp`).
    bool isConnectorBridged() const;

    /// True for `shell:execute:<binary>` — one named, scoped CLI grant.
    bool isBinaryBridged() const;

    /// True for `program` / `scratch` context-bridged grants.
    bool isContextBridged() const;

    /// True for an explicit `<domain>:none` denial — inert either way.
    bool grantsNothing() const;

    /// True when this grant requires the deferred permission sandbox.
    /// `<domain>:none` is excluded; a bare `shell:execute` is included because
    /// only a scoped binary grant is bridged.
    bool isLocalCapability() const;

    /// Parse one permission string, failing loudly on any malformed part.
    /// Splits on `:`, at most 3 parts (so scopes may contain colons).
    /// @throws SkillValidationError on empty input, missing level, unknown domain,
    ///         invalid level token or domain/level pair, missing `program:run` scope,
    ///         unexpected `scratch` scope, or malformed binary name scope.
    static Permission parse(const std::string& raw,
                            const std::string& skillName = "<unknown>");
};

/// Parse every permission string of a skill, preserving declaration order.
GAIA_API std::vector<Permission> parsePermissions(
    const std::vector<std::string>& raw,
    const std::string& skillName = "<unknown>");

/// Refuse any `shell:execute:<binary>` grant whose binary has no command policy.
/// @throws SkillPermissionError naming the offending binary and policed binaries.
GAIA_API void refuseUnpolicedBinaries(
    const std::vector<Permission>& permissions,
    const std::string& skillName,
    const std::set<std::string>& policedBinaries = cppPolicedBinaries());

/// Refuse local-capability domains (`filesystem`, `database`, `desktop`, `env`)
/// and bare `shell:execute`, leaving scoped `shell:execute:<binary>` grants to
/// refuseUnpolicedBinaries(). Enforced by SkillLibrary on load and install.
/// @throws SkillPermissionError naming what failed, why, and what to do.
GAIA_API void refuseLocalCapabilities(
    const std::vector<Permission>& permissions,
    const std::string& skillName,
    const std::set<std::string>& policedBinaries = cppPolicedBinaries());

/// Refuse a skill that asks for any capability this runtime cannot enforce:
/// unpoliced `shell:execute:<binary>`, local-capability domains (`filesystem`,
/// `database`, `desktop`, `env`), or bare `shell:execute`.
/// @throws SkillPermissionError naming what failed, why, and what to do.
GAIA_API void refuseUnbridgedPermissions(
    const std::vector<Permission>& permissions,
    const std::string& skillName,
    const std::set<std::string>& policedBinaries = cppPolicedBinaries());

/// Connector requirement resolved from a connector-bridged permission.
struct GAIA_API ConnectorRequirement {
    std::string connectorId;
    std::vector<std::string> scopes;
    std::string reason;

    bool operator==(const ConnectorRequirement& other) const;
    bool operator!=(const ConnectorRequirement& other) const { return !(*this == other); }
};

/// Resolve one connector-bridged permission against an explicit list of known
/// connector / MCP server ids.
/// Returns `std::nullopt` for `<domain>:none` and non-connector-bridged domains.
/// @throws SkillValidationError for a bare `mcp:connect` or an unknown `mcp:connect:<id>`.
GAIA_API std::optional<ConnectorRequirement> resolveConnectorRequirement(
    const Permission& permission,
    const std::string& skillName,
    const std::vector<std::string>& availableServerIds);

/// Resolve one connector-bridged permission through the C++ MCPRegistry.
/// Returns `std::nullopt` for `<domain>:none` and non-connector-bridged domains.
/// Never silently accepts an unresolvable `mcp:connect:<id>`:
/// - bare `mcp:connect` or unknown id throws `SkillValidationError`;
/// - registry failures (missing config, malformed JSON, disabled entry,
///   unresolvable credentials) throw `SkillPermissionError` — both for
///   `mcp:connect:<id>` and when verifying a scoped `network:<level>:<scope>`.
GAIA_API std::optional<ConnectorRequirement> resolveConnectorRequirement(
    const Permission& permission,
    const std::string& skillName,
    const MCPRegistry& registry);

/// Resolve every connector-bridged permission to a deduplicated requirement list,
/// preserving declaration order.
GAIA_API std::vector<ConnectorRequirement> connectorRequirements(
    const std::vector<Permission>& permissions,
    const std::string& skillName,
    const std::vector<std::string>& availableServerIds);

/// Resolve every connector-bridged permission through `registry`, deduplicated
/// in declaration order.
GAIA_API std::vector<ConnectorRequirement> connectorRequirements(
    const std::vector<Permission>& permissions,
    const std::string& skillName,
    const MCPRegistry& registry);

/// Plain-language description of one parsed permission.
GAIA_API std::string describePermission(const Permission& permission);

/// `{grant, text}` pairs in declared order for user-facing permission prompts.
struct GAIA_API PermissionDescription {
    std::string grant;
    std::string text;

    bool operator==(const PermissionDescription& other) const;
    bool operator!=(const PermissionDescription& other) const { return !(*this == other); }
};

GAIA_API std::vector<PermissionDescription> describePermissions(
    const std::vector<Permission>& permissions);

}  // namespace gaia
