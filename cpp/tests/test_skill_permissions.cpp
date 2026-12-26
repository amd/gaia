// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Tests for gaia/skill_permissions.h (issue #2799).

#include "gaia/skill_permissions.h"

#include "gaia/mcp_registry.h"
#include "gaia/skill.h"
#include "gaia/skill_library.h"

#include <gmock/gmock.h>
#include <gtest/gtest.h>

#include <chrono>
#include <filesystem>
#include <fstream>
#include <functional>
#include <string>
#include <vector>

namespace fs = std::filesystem;

namespace {

using gaia::ConnectorRequirement;
using gaia::MCPRegistry;
using gaia::Permission;
using gaia::SkillPermissionError;
using gaia::SkillValidationError;
using ::testing::HasSubstr;
using ::testing::Not;

template <typename Exc>
std::string errorFrom(const std::function<void()>& fn) {
    try {
        fn();
    } catch (const Exc& exc) {
        return exc.what();
    } catch (const std::exception& exc) {
        ADD_FAILURE() << "Wrong exception type thrown: " << exc.what();
        return "";
    }
    ADD_FAILURE() << "Expected exception was not thrown";
    return "";
}

struct TempDir {
    fs::path path;
    explicit TempDir(const std::string& label) {
        const auto stamp = std::chrono::steady_clock::now().time_since_epoch().count();
        path = fs::temp_directory_path() /
               ("gaia_test_skill_perms_" + label + "_" + std::to_string(stamp));
        fs::create_directories(path);
    }
    ~TempDir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
    std::string write(const std::string& name, const std::string& content) const {
        const fs::path file = path / name;
        std::ofstream out(file, std::ios::binary);
        out << content;
        return file.string();
    }
};

TEST(SkillPermissionsGrammar, EveryDomainAndLevelParsesAndRoundTrips) {
    const auto& table = gaia::permissionDomainLevels();
    ASSERT_EQ(table.size(), 9u);

    for (const auto& [domain, levels] : table) {
        for (const auto& level : levels) {
            const std::string raw =
                (domain == "program" && level == "run")
                    ? domain + ":" + level + ":soffice"
                    : domain + ":" + level;
            const Permission p = Permission::parse(raw, "demo");
            EXPECT_EQ(p.domain, domain);
            EXPECT_EQ(p.level, level);
            EXPECT_EQ(p.toString(), raw);
            EXPECT_EQ(p.grantsNothing(), level == "none");
            EXPECT_EQ(p.isConnectorBridged(),
                      domain == "mcp" || domain == "network");
            EXPECT_EQ(p.isContextBridged(),
                      domain == "program" || domain == "scratch");
            EXPECT_EQ(p.isBinaryBridged(), false);
            const bool expectedLocal =
                level != "none" &&
                (domain == "database" || domain == "desktop" || domain == "env" ||
                 domain == "filesystem" || domain == "shell");
            EXPECT_EQ(p.isLocalCapability(), expectedLocal) << raw;
        }
    }
}

TEST(SkillPermissionsGrammar, ParsesScopesTrimsWhitespaceAndPreservesColons) {
    const Permission p = Permission::parse("  network : read : https://example.com:8443  ", "demo");
    EXPECT_EQ(p.domain, "network");
    EXPECT_EQ(p.level, "read");
    ASSERT_TRUE(p.scope.has_value());
    EXPECT_EQ(*p.scope, "https://example.com:8443");
    EXPECT_EQ(p.toString(), "network:read:https://example.com:8443");

    const Permission emptyScope = Permission::parse("network:read:   ", "demo");
    EXPECT_FALSE(emptyScope.scope.has_value());
    EXPECT_EQ(emptyScope.toString(), "network:read");

    const Permission gh = Permission::parse("shell:execute:gh", "demo");
    EXPECT_TRUE(gh.isBinaryBridged());
    EXPECT_FALSE(gh.isLocalCapability());
}

struct MalformedCase {
    std::string label;
    std::string raw;
    std::string expected;
};

class SkillPermissionsMalformed : public ::testing::TestWithParam<MalformedCase> {};

TEST_P(SkillPermissionsMalformed, ThrowsSkillValidationError) {
    const auto& c = GetParam();
    const std::string msg = errorFrom<SkillValidationError>([&] {
        (void)Permission::parse(c.raw, "bad-skill");
    });
    EXPECT_THAT(msg, HasSubstr("bad-skill"));
    EXPECT_THAT(msg, HasSubstr(c.expected));
}

INSTANTIATE_TEST_SUITE_P(
    Malformed, SkillPermissionsMalformed,
    ::testing::Values(
        MalformedCase{"Empty", "", "empty permission"},
        MalformedCase{"WhitespaceOnly", "   \t\n ", "empty permission"},
        MalformedCase{"MissingLevel", "networkread", "missing its level"},
        MalformedCase{"UnknownDomain", "teleport:read", "unknown domain"},
        MalformedCase{"UndefinedLevel", "network:teleport", "does not define"},
        MalformedCase{"WrongDomainLevel", "shell:read", "does not define"},
        MalformedCase{"UppercaseLevel", "network:READ", "does not define"},
        MalformedCase{"ProgramMissingScope", "program:run", "without naming the program"},
        MalformedCase{"ProgramEmptyScope", "program:run:   ", "without naming the program"},
        MalformedCase{"ProgramPathScope", "program:run:../soffice", "bare executable name"},
        MalformedCase{"ScratchWithScope", "scratch:write:tmp", "takes no scope"},
        MalformedCase{"ShellPathScope", "shell:execute:/usr/bin/gh", "bare executable name"},
        MalformedCase{"ShellCommandLineScope", "shell:execute:gh pr view", "bare executable name"},
        MalformedCase{"ShellFlagScope", "shell:execute:--help", "bare executable name"},
        MalformedCase{"ShellUppercaseScope", "shell:execute:GH", "bare executable name"},
        MalformedCase{"ProgramUppercaseScope", "program:run:Soffice", "bare executable name"},
        MalformedCase{"ProgramColonScope", "program:run:foo:bar", "bare executable name"},
        MalformedCase{"ShellOversizedScope", "shell:execute:" + std::string(129, 'a'),
                      "bare executable name"}),
    [](const ::testing::TestParamInfo<MalformedCase>& info) { return info.param.label; });

TEST(SkillPermissionsRefusal, NoneIsInertForEveryDomain) {
    std::vector<std::string> raw;
    for (const auto& [domain, _] : gaia::permissionDomainLevels()) {
        raw.push_back(domain + ":none");
    }
    const auto perms = gaia::parsePermissions(raw, "inert");
    for (const auto& p : perms) {
        EXPECT_TRUE(p.grantsNothing());
        EXPECT_FALSE(p.isLocalCapability());
    }
    EXPECT_NO_THROW(gaia::refuseUnbridgedPermissions(perms, "inert"));
    EXPECT_TRUE(gaia::connectorRequirements(perms, "inert", std::vector<std::string>{}).empty());
}

TEST(SkillPermissionsRefusal, RefusesLocalCapabilityPermissionsLoudly) {
    const std::vector<std::string> localGrants = {
        "filesystem:read",
        "filesystem:write:./**",
        "database:read",
        "database:write:main",
        "desktop:control",
        "env:read",
    };
    for (const auto& raw : localGrants) {
        const auto perms = gaia::parsePermissions({raw}, "local-demo");
        ASSERT_TRUE(perms[0].isLocalCapability()) << raw;
        const std::string msg = errorFrom<SkillPermissionError>([&] {
            gaia::refuseUnbridgedPermissions(perms, "local-demo");
        });
        EXPECT_THAT(msg, HasSubstr("local-demo"));
        EXPECT_THAT(msg, HasSubstr(raw));
        EXPECT_THAT(msg, HasSubstr("local-capability"));
        EXPECT_THAT(msg, HasSubstr("drop those permissions"));
    }
}

TEST(SkillPermissionsRefusal, RefusesBareShellAndUnpolicedBinary) {
    const auto bareShell = gaia::parsePermissions({"shell:execute"}, "shell-demo");
    EXPECT_TRUE(bareShell[0].isLocalCapability());
    const std::string bareMsg = errorFrom<SkillPermissionError>([&] {
        gaia::refuseUnbridgedPermissions(bareShell, "shell-demo");
    });
    EXPECT_THAT(bareMsg, HasSubstr("shell:execute"));
    EXPECT_THAT(bareMsg, HasSubstr("whole shell"));
    EXPECT_THAT(bareMsg, HasSubstr("shell:execute:gh"));

    const auto unpoliced = gaia::parsePermissions({"shell:execute:curl"}, "curl-demo");
    const std::string unpolicedMsg = errorFrom<SkillPermissionError>([&] {
        gaia::refuseUnbridgedPermissions(unpoliced, "curl-demo");
    });
    EXPECT_THAT(unpolicedMsg, HasSubstr("shell:execute:curl"));
    EXPECT_THAT(unpolicedMsg, HasSubstr("no command policy"));
    EXPECT_THAT(unpolicedMsg, HasSubstr("gh"));

    // Explicit policed-binary allow-list override works (matched case-insensitively
    // on directly constructed Permission values).
    EXPECT_NO_THROW(gaia::refuseUnbridgedPermissions(
        gaia::parsePermissions({"shell:execute:gh"}, "gh-demo"), "gh-demo"));
    EXPECT_NO_THROW(gaia::refuseUnbridgedPermissions(
        {Permission{"shell", "execute", "Curl"}}, "override-demo", {"Curl"}));

    // Multiple unpoliced binaries are all named; empty policed set prints "(none)".
    const std::string multiMsg = errorFrom<SkillPermissionError>([&] {
        gaia::refuseUnbridgedPermissions(
            gaia::parsePermissions({"shell:execute:curl", "shell:execute:wget"}, "multi"),
            "multi", {});
    });
    EXPECT_THAT(multiMsg, HasSubstr("shell:execute:curl"));
    EXPECT_THAT(multiMsg, HasSubstr("shell:execute:wget"));
    EXPECT_THAT(multiMsg, HasSubstr("(none)"));

    // Mixed bare shell + local-capability names both and gives guidance for both.
    const std::string mixedMsg = errorFrom<SkillPermissionError>([&] {
        gaia::refuseUnbridgedPermissions(
            gaia::parsePermissions({"shell:execute", "filesystem:read"}, "mixed"),
            "mixed");
    });
    EXPECT_THAT(mixedMsg, HasSubstr("shell:execute"));
    EXPECT_THAT(mixedMsg, HasSubstr("filesystem:read"));
    EXPECT_THAT(mixedMsg, HasSubstr("whole shell"));
    EXPECT_THAT(mixedMsg, HasSubstr("local-capability"));
}

TEST(SkillPermissionsRefusal, AllowsBridgedAndContextPermissions) {
    const auto perms = gaia::parsePermissions(
        {"network:read:*.brave.com", "network:write", "mcp:connect:mcp-tavily",
         "shell:execute:gh", "program:run:soffice", "scratch:write", "filesystem:none"},
        "bridged");
    EXPECT_NO_THROW(gaia::refuseUnbridgedPermissions(perms, "bridged"));
}

TEST(SkillPermissionsBridge, ResolvesAgainstMCPRegistryAndRefusesFailures) {
    TempDir dir("registry");
    const std::string configFile = dir.write(
        "mcp_servers.json",
        R"({
          "mcpServers": {
            "mcp-tavily": {"command": "echo", "args": ["ok"]},
            "disabled-srv": {"command": "echo", "args": ["no"], "disabled": true}
          }
        })");
    MCPRegistry registry({configFile});

    // Valid configured MCP server resolves.
    const auto mcpReq = gaia::resolveConnectorRequirement(
        Permission::parse("mcp:connect:mcp-tavily", "search"), "search", registry);
    ASSERT_TRUE(mcpReq.has_value());
    EXPECT_EQ(mcpReq->connectorId, "mcp-tavily");
    EXPECT_TRUE(mcpReq->scopes.empty());
    EXPECT_THAT(mcpReq->reason, HasSubstr("mcp-tavily"));

    // Bare mcp:connect is a validation error naming available servers.
    const std::string bareMsg = errorFrom<SkillValidationError>([&] {
        (void)gaia::resolveConnectorRequirement(
            Permission::parse("mcp:connect", "search"), "search", registry);
    });
    EXPECT_THAT(bareMsg, HasSubstr("without naming an MCP server"));
    EXPECT_THAT(bareMsg, HasSubstr("mcp-tavily"));

    // Unknown id is a validation error naming the id and available servers.
    const std::string unknownMsg = errorFrom<SkillValidationError>([&] {
        (void)gaia::resolveConnectorRequirement(
            Permission::parse("mcp:connect:no-such-server", "search"), "search", registry);
    });
    EXPECT_THAT(unknownMsg, HasSubstr("no-such-server"));
    EXPECT_THAT(unknownMsg, HasSubstr("mcp-tavily"));

    // Disabled server fails loudly with SkillPermissionError.
    const std::string disabledMsg = errorFrom<SkillPermissionError>([&] {
        (void)gaia::resolveConnectorRequirement(
            Permission::parse("mcp:connect:disabled-srv", "search"), "search", registry);
    });
    EXPECT_THAT(disabledMsg, HasSubstr("disabled-srv"));
    EXPECT_THAT(disabledMsg, HasSubstr("disabled"));

    // Unknown and bare errors omit disabled servers from the "Available:" list.
    EXPECT_THAT(unknownMsg, Not(HasSubstr("disabled-srv")));
    EXPECT_THAT(bareMsg, Not(HasSubstr("disabled-srv")));

    // Network scope matching a disabled server also fails loudly (never silently
    // degrades to the reserved "network" pseudo-connector).
    const std::string netDisabledMsg = errorFrom<SkillPermissionError>([&] {
        (void)gaia::resolveConnectorRequirement(
            Permission::parse("network:write:disabled-srv", "search"), "search", registry);
    });
    EXPECT_THAT(netDisabledMsg, HasSubstr("disabled-srv"));
    EXPECT_THAT(netDisabledMsg, HasSubstr("disabled"));

    // Network scope matching a configured server uses that server id.
    const auto netKnown = gaia::resolveConnectorRequirement(
        Permission::parse("network:write:mcp-tavily", "search"), "search", registry);
    ASSERT_TRUE(netKnown.has_value());
    EXPECT_EQ(netKnown->connectorId, "mcp-tavily");
    EXPECT_EQ(netKnown->scopes, (std::vector<std::string>{"write"}));

    // Unmatched network scope records against the reserved "network" pseudo-connector.
    const auto netPseudo = gaia::resolveConnectorRequirement(
        Permission::parse("network:read:*.brave.com", "search"), "search", registry);
    ASSERT_TRUE(netPseudo.has_value());
    EXPECT_EQ(netPseudo->connectorId, gaia::NETWORK_CONNECTOR_ID);
    EXPECT_EQ(netPseudo->scopes, (std::vector<std::string>{"read:*.brave.com"}));

    // Non-bridged and :none return nullopt.
    EXPECT_FALSE(gaia::resolveConnectorRequirement(
                     Permission::parse("mcp:none", "search"), "search", registry)
                     .has_value());
    EXPECT_FALSE(gaia::resolveConnectorRequirement(
                     Permission::parse("scratch:write", "search"), "search", registry)
                     .has_value());
}

TEST(SkillPermissionsBridge, MissingAndMalformedRegistryRefuseMcpConnectAndScopedNetwork) {
    TempDir missingDir("missing");
    MCPRegistry missingRegistry({(missingDir.path / "mcp_servers.json").string()});

    const std::string missingMsg = errorFrom<SkillPermissionError>([&] {
        (void)gaia::resolveConnectorRequirement(
            Permission::parse("mcp:connect:mcp-tavily", "s"), "s", missingRegistry);
    });
    EXPECT_THAT(missingMsg, HasSubstr("mcp-tavily"));

    const auto netWithoutConfig = gaia::resolveConnectorRequirement(
        Permission::parse("network:read:*.example.com", "s"), "s", missingRegistry);
    ASSERT_TRUE(netWithoutConfig.has_value());
    EXPECT_EQ(netWithoutConfig->connectorId, gaia::NETWORK_CONNECTOR_ID);

    TempDir badDir("malformed");
    const std::string badFile = badDir.write("mcp_servers.json", "{ not valid json");
    MCPRegistry badRegistry({badFile});
    const std::string badMsg = errorFrom<SkillPermissionError>([&] {
        (void)gaia::resolveConnectorRequirement(
            Permission::parse("mcp:connect:mcp-tavily", "s"), "s", badRegistry);
    });
    EXPECT_THAT(badMsg, HasSubstr("mcp-tavily"));

    const std::string badNetMsg = errorFrom<SkillPermissionError>([&] {
        (void)gaia::resolveConnectorRequirement(
            Permission::parse("network:read:*.example.com", "s"), "s", badRegistry);
    });
    EXPECT_THAT(badNetMsg, HasSubstr("network:read:*.example.com"));

    // Unscoped network access does not consult the registry, so it still passes.
    const auto unscopedNet = gaia::resolveConnectorRequirement(
        Permission::parse("network:read", "s"), "s", badRegistry);
    ASSERT_TRUE(unscopedNet.has_value());
    EXPECT_EQ(unscopedNet->connectorId, gaia::NETWORK_CONNECTOR_ID);
    EXPECT_EQ(unscopedNet->scopes, (std::vector<std::string>{"read:*"}));
}

TEST(SkillPermissionsBridge, VectorOverloadAndEmptyDirectScope) {
    // Bare mcp:connect and unknown id fail loudly via vector overload too.
    EXPECT_THAT(errorFrom<SkillValidationError>([&] {
                    (void)gaia::resolveConnectorRequirement(
                        Permission::parse("mcp:connect", "s"), "s",
                        std::vector<std::string>{});
                }),
                HasSubstr("(none configured)"));
    EXPECT_THAT(errorFrom<SkillValidationError>([&] {
                    (void)gaia::resolveConnectorRequirement(
                        Permission::parse("mcp:connect:ghost", "s"), "s",
                        std::vector<std::string>{"srv1"});
                }),
                HasSubstr("srv1"));

    // Directly constructed empty scope behaves identically to std::nullopt.
    const Permission emptyScope{"network", "read", std::string("")};
    const auto req =
        gaia::resolveConnectorRequirement(emptyScope, "s", std::vector<std::string>{});
    ASSERT_TRUE(req.has_value());
    EXPECT_EQ(req->connectorId, gaia::NETWORK_CONNECTOR_ID);
    EXPECT_EQ(req->scopes, (std::vector<std::string>{"read:*"}));
    EXPECT_EQ(gaia::describePermission(emptyScope),
              "Read pages and data from any website or web service");
}

TEST(SkillPermissionsBridge, DeduplicatesAndPreservesOrder) {
    const auto perms = gaia::parsePermissions(
        {"network:read:*.a.com", "mcp:connect:srv1", "network:read:srv1",
         "network:read:*.a.com", "filesystem:none", "scratch:write", "network:write"},
        "dedup");
    const auto reqs = gaia::connectorRequirements(perms, "dedup", {"srv1"});
    ASSERT_EQ(reqs.size(), 4u);
    EXPECT_EQ(reqs[0].connectorId, "network");
    EXPECT_EQ(reqs[0].scopes, (std::vector<std::string>{"read:*.a.com"}));
    EXPECT_EQ(reqs[1].connectorId, "srv1");
    EXPECT_TRUE(reqs[1].scopes.empty());
    EXPECT_EQ(reqs[2].connectorId, "srv1");
    EXPECT_EQ(reqs[2].scopes, (std::vector<std::string>{"read"}));
    EXPECT_EQ(reqs[3].connectorId, "network");
    EXPECT_EQ(reqs[3].scopes, (std::vector<std::string>{"write:*"}));
}

TEST(SkillPermissionsDescribe, CoversEveryDomainAndNone) {
    for (const auto& [domain, levels] : gaia::permissionDomainLevels()) {
        for (const auto& level : levels) {
            const std::string raw =
                (domain == "program" && level == "run")
                    ? domain + ":" + level + ":soffice"
                    : domain + ":" + level;
            const Permission p = Permission::parse(raw, "desc");
            const std::string text = gaia::describePermission(p);
            EXPECT_FALSE(text.empty()) << raw;
            if (level == "none") {
                EXPECT_THAT(text, HasSubstr("nothing"));
            }
        }
    }

    const auto list = gaia::describePermissions(
        gaia::parsePermissions(
            {"network:read:*.brave.com", "env:read", "shell:execute:gh",
             "filesystem:write:./src", "database:read:app", "mcp:connect"},
            "desc"));
    ASSERT_EQ(list.size(), 6u);
    EXPECT_EQ(list[0].grant, "network:read:*.brave.com");
    EXPECT_THAT(list[0].text, HasSubstr("*.brave.com"));
    EXPECT_EQ(list[1].grant, "env:read");
    EXPECT_THAT(list[1].text, HasSubstr("passwords and keys"));
    EXPECT_THAT(list[2].text, HasSubstr("'gh' command"));
    EXPECT_THAT(list[2].text, HasSubstr("reads issues, pull requests, releases, and runs"));
    EXPECT_THAT(list[2].text, HasSubstr("per-command approval"));
    EXPECT_THAT(list[3].text, HasSubstr("under ./src"));
    EXPECT_THAT(list[4].text, HasSubstr("'app' database"));
    EXPECT_THAT(list[5].text, HasSubstr("any of your connectors"));
}

TEST(SkillPermissionsIntegration, ParseSkillValidatesGrammarGateRefusesLocalCapability) {
    const std::string text =
        "---\nname: local-skill\ndescription: Reads files.\n"
        "metadata:\n  gaia:\n    permissions:\n      - filesystem:write:./**\n---\n\nBody.\n";
    const gaia::Skill skill = gaia::parseSkill(text);
    const auto perms = gaia::parsePermissions(skill.gaia.permissions, skill.name);
    const std::string msg = errorFrom<SkillPermissionError>([&] {
        gaia::refuseUnbridgedPermissions(perms, skill.name);
    });
    EXPECT_THAT(msg, HasSubstr("filesystem:write:./**"));

    const std::string badBinary =
        "---\nname: bad-bin\ndescription: Bad scope.\n"
        "metadata:\n  gaia:\n    permissions:\n      - shell:execute:/usr/bin/gh\n---\n\nBody.\n";
    EXPECT_THAT(errorFrom<SkillValidationError>([&] { (void)gaia::parseSkill(badBinary); }),
                HasSubstr("bare executable name"));
}

TEST(SkillPermissionsIntegration, SkillLibraryLoadFullAndInstallRefuseLocalAndBareShell) {
    TempDir dir("library");
    const auto writeSkill = [&](const fs::path& root, const std::string& name,
                                const std::string& permission) {
        const fs::path skillDir = root / name;
        fs::create_directories(skillDir);
        std::ofstream(skillDir / "SKILL.md", std::ios::binary)
            << "---\nname: " << name << "\ndescription: Test skill.\n"
            << "metadata:\n  gaia:\n    permissions:\n      - " << permission
            << "\n---\n\nBody.\n";
        return skillDir;
    };

    const fs::path userRoot = dir.path / "skills";
    writeSkill(userRoot, "fs-writer", "filesystem:write:./**");
    writeSkill(userRoot, "bare-shell", "shell:execute");
    writeSkill(userRoot, "inert-fs", "filesystem:none");
    writeSkill(userRoot, "gh-reader", "shell:execute:gh");
    // Scoped binary grants without a C++ policy remain allowed in loadFull until
    // shipped hub/skills/ binaries (gaia, pytest, git, python, python3) have policies.
    writeSkill(userRoot, "git-helper", "shell:execute:git");

    gaia::SkillLibrary lib({gaia::SkillRoot{"user", userRoot.string(), true, false}});

    const std::string fsErr = errorFrom<SkillPermissionError>([&] {
        (void)lib.loadFull("fs-writer");
    });
    EXPECT_THAT(fsErr, HasSubstr("fs-writer"));
    EXPECT_THAT(fsErr, HasSubstr("filesystem:write:./**"));

    const std::string shellErr = errorFrom<SkillPermissionError>([&] {
        (void)lib.loadFull("bare-shell");
    });
    EXPECT_THAT(shellErr, HasSubstr("bare-shell"));
    EXPECT_THAT(shellErr, HasSubstr("whole shell"));

    EXPECT_NO_THROW((void)lib.loadFull("inert-fs"));
    EXPECT_NO_THROW((void)lib.loadFull("gh-reader"));
    EXPECT_NO_THROW((void)lib.loadFull("git-helper"));

    // installFromFolder also refuses local-capability skills before copying anything.
    const fs::path srcRoot = dir.path / "src";
    const fs::path srcSkill = writeSkill(srcRoot, "env-reader", "env:read");
    const fs::path destRoot = dir.path / "dest";
    const std::string installErr = errorFrom<SkillPermissionError>([&] {
        (void)gaia::SkillLibrary::installFromFolder(srcSkill.string(), destRoot.string(), true);
    });
    EXPECT_THAT(installErr, HasSubstr("env-reader"));
    EXPECT_THAT(installErr, HasSubstr("env:read"));
    EXPECT_FALSE(fs::exists(destRoot));
    EXPECT_FALSE(fs::exists(destRoot / "env-reader"));
}

}  // namespace
