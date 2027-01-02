// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// C++ port of src/gaia/skills/permissions.py. See include/gaia/skill_permissions.h.

#include "gaia/skill_permissions.h"

#include "gaia/mcp_registry.h"
#include "skill_yaml.h"
#include "text_util.h"

#include <algorithm>
#include <cstddef>
#include <regex>

namespace gaia {

namespace {

using detail::pyRepr;

constexpr const char* kPermissionIssuesUrl = "https://github.com/amd/gaia/issues/2863";

std::string sortedSetJoin(const std::set<std::string>& items) {
    return detail::join(std::vector<std::string>(items.begin(), items.end()), ", ");
}

std::string sortedListJoin(const std::vector<std::string>& items) {
    std::vector<std::string> copy = items;
    std::sort(copy.begin(), copy.end());
    return detail::join(copy, ", ");
}

void validateBinaryScope(const std::optional<std::string>& scope,
                         const std::string& raw,
                         const std::string& skillName) {
    if (!scope || scope->empty()) return;
    static const std::regex kBinaryName(R"(^[a-z][a-z0-9._+-]*$)");
    if (scope->size() > 128 || !std::regex_match(*scope, kBinaryName)) {
        throw SkillValidationError(
            "Skill '" + skillName + "' declares " + pyRepr(raw) + ", whose scope " +
            pyRepr(*scope) + " is not a bare executable name. Name the command as it "
            "is typed — 'gh', not a path, a flag, or a full command line. Grammar: " +
            FORMAT_DOCS_URL + "#permission-model");
    }
}

const std::map<std::string, std::string>& domainNouns() {
    static const std::map<std::string, std::string> kNouns = {
        {"database", "databases"},
        {"desktop", "your screen, mouse and keyboard"},
        {"env", "environment variables"},
        {"filesystem", "your files"},
        {"mcp", "your connectors"},
        {"network", "the internet"},
        {"program", "other programs"},
        {"scratch", "a temporary folder"},
        {"shell", "the command line"},
    };
    return kNouns;
}

ConnectorRequirement networkRequirement(const Permission& permission,
                                        const std::string& skillName,
                                        bool matchesKnownConnector) {
    const bool hasScope = permission.scope && !permission.scope->empty();
    const std::string scope = hasScope ? *permission.scope : "*";
    if (hasScope && matchesKnownConnector) {
        return ConnectorRequirement{
            *permission.scope,
            {permission.level},
            "Skill '" + skillName + "' needs " + permission.level + " access via the '" +
                *permission.scope + "' connector.",
        };
    }
    return ConnectorRequirement{
        NETWORK_CONNECTOR_ID,
        {permission.level + ":" + scope},
        "Skill '" + skillName + "' declares " + permission.level + " network access to " +
            scope + ".",
    };
}

std::string safeConfigPath(const MCPRegistry& registry) {
    try {
        return registry.configPath();
    } catch (const MCPRegistryError&) {
        return "MCP server config (mcp_servers.json)";
    }
}

std::vector<std::string> enabledServerIds(const MCPRegistry& registry) {
    std::vector<std::string> enabled;
    for (const auto& id : registry.listServers()) {
        if (!registry.isDisabled(id)) enabled.push_back(id);
    }
    return enabled;
}

std::string formatAvailableEnabled(const MCPRegistry& registry,
                                   const std::string& fallbackOnError) {
    try {
        const auto ids = enabledServerIds(registry);
        return ids.empty() ? "(none configured)" : sortedListJoin(ids);
    } catch (const MCPRegistryError&) {
        return fallbackOnError;
    }
}

void appendUnique(std::vector<ConnectorRequirement>& out,
                  const std::optional<ConnectorRequirement>& req) {
    if (!req) return;
    if (std::find(out.begin(), out.end(), *req) == out.end()) {
        out.push_back(*req);
    }
}

}  // namespace

const std::map<std::string, std::set<std::string>>& permissionDomainLevels() {
    static const std::map<std::string, std::set<std::string>> kLevels = {
        {"database", {"read", "write", "none"}},
        {"desktop", {"control", "none"}},
        {"env", {"read", "none"}},
        {"filesystem", {"read", "write", "none"}},
        {"mcp", {"connect", "none"}},
        {"network", {"read", "write", "none"}},
        {"program", {"run", "none"}},
        {"scratch", {"write", "none"}},
        {"shell", {"execute", "none"}},
    };
    return kLevels;
}

const std::set<std::string>& connectorBridgedDomains() {
    static const std::set<std::string> kDomains = {"mcp", "network"};
    return kDomains;
}

const std::set<std::string>& binaryBridgedDomains() {
    static const std::set<std::string> kDomains = {"shell"};
    return kDomains;
}

const std::set<std::string>& contextBridgedDomains() {
    static const std::set<std::string> kDomains = {"program", "scratch"};
    return kDomains;
}

const std::set<std::string>& localCapabilityDomains() {
    static const std::set<std::string> kDomains = {
        "database", "desktop", "env", "filesystem"};
    return kDomains;
}

const std::set<std::string>& cppPolicedBinaries() {
    // Only `gh` currently has a C++ command policy (gaia/gh_policy.h).
    static const std::set<std::string> kBinaries = {"gh"};
    return kBinaries;
}

std::string Permission::toString() const {
    const std::string base = domain + ":" + level;
    if (scope && !scope->empty()) return base + ":" + *scope;
    return base;
}

bool Permission::operator==(const Permission& other) const {
    return domain == other.domain && level == other.level && scope == other.scope;
}

bool Permission::isConnectorBridged() const {
    return connectorBridgedDomains().count(domain) > 0;
}

bool Permission::isBinaryBridged() const {
    return binaryBridgedDomains().count(domain) > 0 && level == "execute" &&
           scope.has_value() && !scope->empty();
}

bool Permission::isContextBridged() const {
    return contextBridgedDomains().count(domain) > 0;
}

bool Permission::grantsNothing() const { return level == "none"; }

bool Permission::isLocalCapability() const {
    if (grantsNothing()) return false;
    if (binaryBridgedDomains().count(domain) > 0) return !isBinaryBridged();
    return localCapabilityDomains().count(domain) > 0;
}

Permission Permission::parse(const std::string& raw, const std::string& skillName) {
    const std::string trimmed = detail::trimAllSpace(raw);
    if (trimmed.empty()) {
        throw SkillValidationError(
            "Skill '" + skillName +
            "' declares an empty permission. Each entry of metadata.gaia.permissions "
            "must be a '<domain>:<level>[:scope]' string, e.g. 'network:read:*.brave.com'. "
            "Grammar: " + FORMAT_DOCS_URL + "#permission-model");
    }

    const size_t firstColon = trimmed.find(':');
    if (firstColon == std::string::npos) {
        throw SkillValidationError(
            "Skill '" + skillName + "' declares permission " + pyRepr(raw) +
            ", which is missing its level. Use '<domain>:<level>[:scope]', e.g. "
            "'network:read' or 'mcp:connect:mcp-tavily'. Grammar: " + FORMAT_DOCS_URL +
            "#permission-model");
    }
    const size_t secondColon = trimmed.find(':', firstColon + 1);

    const std::string domain = detail::trimAllSpace(trimmed.substr(0, firstColon));
    const std::string level = detail::trimAllSpace(
        trimmed.substr(firstColon + 1, secondColon == std::string::npos
                                           ? std::string::npos
                                           : secondColon - firstColon - 1));
    std::optional<std::string> scope;
    if (secondColon != std::string::npos) {
        const std::string s = detail::trimAllSpace(trimmed.substr(secondColon + 1));
        if (!s.empty()) scope = s;
    }

    const auto& levels = permissionDomainLevels();
    const auto domainIt = levels.find(domain);
    if (domainIt == levels.end()) {
        std::vector<std::string> domains;
        domains.reserve(levels.size());
        for (const auto& entry : levels) domains.push_back(entry.first);
        throw SkillValidationError(
            "Skill '" + skillName + "' declares permission " + pyRepr(raw) +
            " with unknown domain " + pyRepr(domain) + ". Valid domains: " +
            detail::join(domains, ", ") + ". Grammar: " + FORMAT_DOCS_URL +
            "#permission-model");
    }

    static const std::regex kToken(R"(^[a-z][a-z0-9_]*$)");
    if (level.size() > 64 || !std::regex_match(level, kToken) ||
        domainIt->second.count(level) == 0) {
        throw SkillValidationError(
            "Skill '" + skillName + "' declares permission " + pyRepr(raw) +
            " with level " + pyRepr(level) + ", which " + pyRepr(domain) +
            " does not define. Valid levels for " + pyRepr(domain) + ": " +
            sortedSetJoin(domainIt->second) + ". Grammar: " + FORMAT_DOCS_URL +
            "#permission-model");
    }

    if (binaryBridgedDomains().count(domain) > 0 && level == "execute") {
        validateBinaryScope(scope, raw, skillName);
    }
    if (domain == "program" && level == "run") {
        if (!scope || scope->empty()) {
            throw SkillValidationError(
                "Skill '" + skillName + "' declares " + pyRepr(raw) +
                " without naming the program. Scope it to the one executable its code "
                "runs, e.g. 'program:run:soffice'. Grammar: " + FORMAT_DOCS_URL +
                "#permission-model");
        }
        validateBinaryScope(scope, raw, skillName);
    }
    if (domain == "scratch" && scope && !scope->empty()) {
        throw SkillValidationError(
            "Skill '" + skillName + "' declares " + pyRepr(raw) +
            "; 'scratch' takes no scope. The folder is a fresh temporary one per tool "
            "call. Declare 'scratch:write'. Grammar: " + FORMAT_DOCS_URL +
            "#permission-model");
    }

    return Permission{domain, level, scope};
}

std::vector<Permission> parsePermissions(const std::vector<std::string>& raw,
                                         const std::string& skillName) {
    std::vector<Permission> out;
    out.reserve(raw.size());
    for (const auto& entry : raw) {
        out.push_back(Permission::parse(entry, skillName));
    }
    return out;
}

void refuseUnpolicedBinaries(const std::vector<Permission>& permissions,
                             const std::string& skillName,
                             const std::set<std::string>& policedBinaries) {
    std::set<std::string> normalized;
    for (const auto& name : policedBinaries) {
        normalized.insert(detail::lowerAscii(name));
    }
    std::vector<std::string> missing;
    for (const auto& permission : permissions) {
        if (!permission.isBinaryBridged()) continue;
        const std::string binary = detail::lowerAscii(*permission.scope);
        if (normalized.count(binary) > 0) continue;
        const std::string label = "shell:execute:" + binary;
        if (std::find(missing.begin(), missing.end(), label) == missing.end()) {
            missing.push_back(label);
        }
    }
    if (missing.empty()) return;

    const std::string available =
        normalized.empty() ? "(none)" : sortedSetJoin(normalized);
    const std::string what =
        missing.size() == 1 ? pyRepr(missing[0].substr(sizeof("shell:execute:") - 1))
                            : std::string("those binaries");
    throw SkillPermissionError(
        "Skill '" + skillName + "' declares " + detail::join(missing, ", ") +
        ", but this runtime ships no command policy for " + what +
        ", so the grant cannot be enforced and the skill is refused rather than "
        "loaded unenforced. Declarable binaries: " + available +
        ". To add one, contribute a C++ command policy (see gaia/gh_policy.h) and list "
        "it in cppPolicedBinaries(). See " + FORMAT_DOCS_URL + "#permission-model");
}

void refuseLocalCapabilities(const std::vector<Permission>& permissions,
                             const std::string& skillName,
                             const std::set<std::string>& policedBinaries) {
    std::vector<std::string> unbridged;
    bool hasShell = false;
    bool hasLocal = false;
    for (const auto& permission : permissions) {
        if (!permission.isLocalCapability()) continue;
        unbridged.push_back(permission.toString());
        if (binaryBridgedDomains().count(permission.domain) > 0) {
            hasShell = true;
        } else {
            hasLocal = true;
        }
    }
    if (unbridged.empty()) return;

    const std::string declared = detail::join(unbridged, ", ");
    if (hasShell && !hasLocal) {
        std::set<std::string> normalized;
        for (const auto& name : policedBinaries) normalized.insert(detail::lowerAscii(name));
        const std::string available =
            normalized.empty() ? "(none)" : sortedSetJoin(normalized);
        throw SkillPermissionError(
            "Skill '" + skillName + "' declares " + declared +
            ", which asks for the whole shell. GAIA grants shell access one binary at "
            "a time: scope it to the CLI the skill actually runs, e.g. "
            "'shell:execute:gh'. Declarable binaries: " + available +
            ". The sandbox that would contain unrestricted shell is deferred to a later "
            "phase. See " + FORMAT_DOCS_URL + "#permission-model and " +
            kPermissionIssuesUrl + ".");
    }
    if (hasShell && hasLocal) {
        std::set<std::string> normalized;
        for (const auto& name : policedBinaries) normalized.insert(detail::lowerAscii(name));
        const std::string available =
            normalized.empty() ? "(none)" : sortedSetJoin(normalized);
        throw SkillPermissionError(
            "Skill '" + skillName + "' declares unbridged permission(s): " + declared +
            ". Unrestricted 'shell:execute' asks for the whole shell (scope it to a "
            "policed binary; declarable binaries: " + available +
            "), and the sandbox enforcing " + sortedSetJoin(localCapabilityDomains()) +
            " is deferred to a later phase, so this skill is refused rather than loaded "
            "without enforcement. Scope the shell grant and drop local-capability "
            "permissions to load it now. See " + FORMAT_DOCS_URL +
            "#permission-model and " + kPermissionIssuesUrl + ".");
    }
    throw SkillPermissionError(
        "Skill '" + skillName + "' declares local-capability permission(s): " +
        declared + ". GAIA's skills runtime bridges connector-backed permissions (" +
        sortedSetJoin(connectorBridgedDomains()) +
        ") and scoped binary grants (shell:execute:<binary>); the sandbox that enforces " +
        sortedSetJoin(localCapabilityDomains()) +
        " is deferred to a later phase, so this skill is refused rather than loaded "
        "without enforcement. To load it now, drop those permissions and use the agent's "
        "own tools for local access, or wait for the permission sandbox. See " +
        FORMAT_DOCS_URL + "#permission-model and " + kPermissionIssuesUrl + ".");
}

void refuseUnbridgedPermissions(const std::vector<Permission>& permissions,
                                const std::string& skillName,
                                const std::set<std::string>& policedBinaries) {
    refuseUnpolicedBinaries(permissions, skillName, policedBinaries);
    refuseLocalCapabilities(permissions, skillName, policedBinaries);
}

bool ConnectorRequirement::operator==(const ConnectorRequirement& other) const {
    return connectorId == other.connectorId && scopes == other.scopes &&
           reason == other.reason;
}

std::optional<ConnectorRequirement> resolveConnectorRequirement(
    const Permission& permission,
    const std::string& skillName,
    const std::vector<std::string>& availableServerIds) {
    if (permission.grantsNothing() || !permission.isConnectorBridged()) {
        return std::nullopt;
    }

    const std::string available = availableServerIds.empty()
                                      ? "(none configured)"
                                      : sortedListJoin(availableServerIds);

    if (permission.domain == "mcp") {
        if (!permission.scope || permission.scope->empty()) {
            throw SkillValidationError(
                "Skill '" + skillName +
                "' declares 'mcp:connect' without naming an MCP server. Scope it to a "
                "configured server id, e.g. 'mcp:connect:mcp-tavily'. Available servers: " +
                available + ". Configure servers in mcp_servers.json.");
        }
        const std::string& id = *permission.scope;
        if (std::find(availableServerIds.begin(), availableServerIds.end(), id) ==
            availableServerIds.end()) {
            throw SkillValidationError(
                "Skill '" + skillName + "' declares " + pyRepr("mcp:connect:" + id) +
                ", but no MCP server with id " + pyRepr(id) +
                " is configured. Available: " + available +
                ". Add it to mcp_servers.json or drop the permission.");
        }
        return ConnectorRequirement{
            id,
            {},
            "Skill '" + skillName + "' connects to the '" + id + "' MCP server.",
        };
    }

    const bool hasScope = permission.scope && !permission.scope->empty();
    const bool known = hasScope &&
                       std::find(availableServerIds.begin(), availableServerIds.end(),
                                 *permission.scope) != availableServerIds.end();
    return networkRequirement(permission, skillName, known);
}

std::optional<ConnectorRequirement> resolveConnectorRequirement(
    const Permission& permission,
    const std::string& skillName,
    const MCPRegistry& registry) {
    if (permission.grantsNothing() || !permission.isConnectorBridged()) {
        return std::nullopt;
    }

    if (permission.domain == "mcp") {
        if (!permission.scope || permission.scope->empty()) {
            const std::string available =
                formatAvailableEnabled(registry, "(registry unavailable)");
            throw SkillValidationError(
                "Skill '" + skillName +
                "' declares 'mcp:connect' without naming an MCP server. Scope it to a "
                "configured server id, e.g. 'mcp:connect:mcp-tavily'. Available servers: " +
                available + ". Configure servers in " + safeConfigPath(registry) + ".");
        }

        const std::string& id = *permission.scope;
        std::optional<json> resolved;
        try {
            resolved = registry.resolve(id);
        } catch (const MCPRegistryError& exc) {
            throw SkillPermissionError(
                "Skill '" + skillName + "' declares " + pyRepr("mcp:connect:" + id) +
                ", which could not be resolved through the MCP registry: " + exc.what());
        }

        if (!resolved) {
            std::string available = "(none configured)";
            try {
                const auto ids = enabledServerIds(registry);
                if (!ids.empty()) available = sortedListJoin(ids);
            } catch (const MCPRegistryError& exc) {
                throw SkillPermissionError(
                    "Skill '" + skillName + "' declares " + pyRepr("mcp:connect:" + id) +
                    ", which could not be verified against the MCP registry: " +
                    exc.what());
            }
            throw SkillValidationError(
                "Skill '" + skillName + "' declares " + pyRepr("mcp:connect:" + id) +
                ", but no MCP server with id " + pyRepr(id) +
                " exists in the MCP registry. Available: " + available +
                ". Add it to " + safeConfigPath(registry) + " or drop the permission.");
        }

        return ConnectorRequirement{
            id,
            {},
            "Skill '" + skillName + "' connects to the '" + id + "' MCP server.",
        };
    }

    // network:<level>[:scope] — match against configured server ids without reading
    // unrelated $keyring credentials, and fail loudly on registry errors or a disabled
    // matching server rather than silently degrading to the pseudo-connector.
    bool matchesKnownServer = false;
    if (permission.scope && !permission.scope->empty()) {
        try {
            if (registry.configExists()) {
                const auto ids = registry.listServers();
                if (std::find(ids.begin(), ids.end(), *permission.scope) != ids.end()) {
                    matchesKnownServer = registry.resolve(*permission.scope).has_value();
                }
            }
        } catch (const MCPRegistryError& exc) {
            throw SkillPermissionError(
                "Skill '" + skillName + "' declares " + pyRepr(permission.toString()) +
                ", which could not be verified against the MCP registry: " + exc.what());
        }
    }
    return networkRequirement(permission, skillName, matchesKnownServer);
}

std::vector<ConnectorRequirement> connectorRequirements(
    const std::vector<Permission>& permissions,
    const std::string& skillName,
    const std::vector<std::string>& availableServerIds) {
    std::vector<ConnectorRequirement> resolved;
    for (const auto& permission : permissions) {
        appendUnique(resolved,
                     resolveConnectorRequirement(permission, skillName, availableServerIds));
    }
    return resolved;
}

std::vector<ConnectorRequirement> connectorRequirements(
    const std::vector<Permission>& permissions,
    const std::string& skillName,
    const MCPRegistry& registry) {
    std::vector<ConnectorRequirement> resolved;
    for (const auto& permission : permissions) {
        appendUnique(resolved, resolveConnectorRequirement(permission, skillName, registry));
    }
    return resolved;
}

std::string describePermission(const Permission& permission) {
    const std::string& domain = permission.domain;
    const std::string& level = permission.level;
    const std::optional<std::string>& scope = permission.scope;

    if (permission.grantsNothing()) {
        const auto it = domainNouns().find(domain);
        const std::string noun = it != domainNouns().end() ? it->second : domain;
        return "Declares it uses nothing from " + noun;
    }
    const bool hasScope = scope.has_value() && !scope->empty();
    if (domain == "network") {
        const std::string where =
            hasScope ? "sites matching " + *scope : "any website or web service";
        if (level == "read") return "Read pages and data from " + where;
        return "Send your data to " + where + ", which can carry it off this PC";
    }
    if (domain == "mcp") {
        if (hasScope) return "Use your '" + *scope + "' connector and what it can reach";
        return "Use any of your connectors";
    }
    if (domain == "shell") {
        if (!hasScope) return "Run any command on this PC";
        if (detail::lowerAscii(*scope) == "gh") {
            return "Run the '" + *scope +
                   "' command: GitHub CLI — reads issues, pull requests, releases, "
                   "and runs; comments, pull requests, and labels only with your "
                   "per-command approval.";
        }
        return "Run the '" + *scope + "' command on this PC";
    }
    if (domain == "program") {
        return "Start the program '" + (hasScope ? *scope : std::string()) + "' on this PC";
    }
    if (domain == "scratch") {
        return "Write files in a temporary folder that is emptied after each use";
    }
    if (domain == "filesystem") {
        const std::string where = hasScope ? "under " + *scope : "anywhere on this PC";
        if (level == "read") return "Read your files " + where;
        return "Change or delete your files " + where;
    }
    if (domain == "env") {
        return "Read environment variables, which can hold passwords and keys";
    }
    if (domain == "database") {
        const std::string what =
            hasScope ? "the '" + *scope + "' database" : "databases";
        if (level == "read") return "Read " + what;
        return "Change or delete data in " + what;
    }
    if (domain == "desktop") {
        return "Control your screen, mouse and keyboard";
    }
    throw SkillValidationError(
        "No plain-language text for permission " + permission.toString() +
        ". Add one to describePermission in cpp/src/skill_permissions.cpp.");
}

bool PermissionDescription::operator==(const PermissionDescription& other) const {
    return grant == other.grant && text == other.text;
}

std::vector<PermissionDescription> describePermissions(
    const std::vector<Permission>& permissions) {
    std::vector<PermissionDescription> out;
    out.reserve(permissions.size());
    for (const auto& permission : permissions) {
        out.push_back(PermissionDescription{
            permission.toString(), describePermission(permission)});
    }
    return out;
}

}  // namespace gaia
