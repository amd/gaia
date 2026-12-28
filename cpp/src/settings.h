// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The environment variables gaia_core and gaiacpp read as settings, by name, in one
// table (settings.cpp). A read of one of them by its literal name anywhere else fails
// `python util/lint.py --cpp-helpers`. A variable that is not in the table is read where
// it is used: where GAIA keeps its files (GAIA_HOME, GAIA_CONFIG_DIR, GAIA_CONFIG_FILE,
// GAIA_VAULT_FILE, GAIA_POLICY_FILE), GAIA_ALLOWED_PATHS, GAIA_STREAMING, LEMONADE_MODEL.
//
// Two ways to read:
//   - setting(Setting::X) reads the variable now. The library reads this way: an
//     embedder or a test may change the environment between calls, and the agent
//     deliberately clears API keys from it once it holds them.
//   - EnvSettings::read() reads every variable that is not a secret, once, into a
//     snapshot. gaiacpp takes one at startup and passes it around.

#pragma once

#include <array>
#include <cstddef>
#include <string>

#include "gaia/export.h"
#include "gaia/types.h"

namespace gaia {

enum class Setting : std::size_t {
    BaseUrl,
    CppBaseUrl,
    ModelId,
    FeatureTier,
    ReasoningEffort,
    ContextSize,
    CppCtxSize,
    MaxSteps,
    AgentMaxSteps,
    MaxTokens,
    MaxHelpers,
    GaiaCtxSize,
    MemoryDisabled,
    ProjectContext,
    ProjectMapAutoIndex,
    ProjectRoot,
    DynamicTools,
    TurnLog,
    StepLog,
    Learning,
    LearningIdleSeconds,
    McpIdleSeconds,
    Fast,
    SkillDiscovery,
    DynamicSkills,
    DynamicSkillsTau,
    SkillSuggest,
    SkillSuggestTau,
    SkillAutoload,
    SkillAutoloadTau,
    SkillAutoloadMargin,
    NoLearnedSkills,
    ConfirmTimeoutMs,
    GaiacppConfig,
    SidecarTokenFile,
    DaemonPid,
    HostKeychainSecretFile,
    LemonadeEmbedded,
    LemonadeBaseUrl,
    WebFetchAllowPrivate,
    WebSearchUrl,
    WebAllowedHosts,
    HubUrl,
    // Secrets: read where they are used, never kept in a snapshot.
    ApiKey,
    LemonadeApiKey,
    FireworksApiKey,
    SidecarToken,
    Count_
};

inline constexpr std::size_t kSettingCount = static_cast<std::size_t>(Setting::Count_);

struct SettingInfo {
    Setting id;
    const char* name;      // the environment variable
    const char* fallback;  // what an unset variable reads as; a set, empty one reads as ""
    bool secret;           // left out of EnvSettings snapshots
    const char* meaning;
};

/// The table entry for @p s.
GAIA_API const SettingInfo& settingInfo(Setting s);

/// The environment variable @p s is read from.
inline const char* settingName(Setting s) { return settingInfo(s).name; }

/// @p s read from the environment now: its value, or its fallback when unset.
GAIA_API std::string setting(Setting s);

/// Read the shared preferences for a new session, honoring GAIA_CONFIG_FILE.
GAIA_API json readGaiaConfig();
/// Missing configuration uses application defaults. A present but unreadable
/// file must not implicitly enable a feature that retains user activity.
GAIA_API json readGaiaConfig(bool& valid);

/// Every setting that is not a secret, read from the environment once.
class GAIA_API EnvSettings {
public:
    static EnvSettings read();

    /// The value read for @p s. Asking for a secret throws std::logic_error: read
    /// secrets with setting() where they are used.
    const std::string& operator[](Setting s) const;

private:
    std::array<std::string, kSettingCount> values_{};
};

}  // namespace gaia
