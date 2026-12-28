// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "settings.h"

#include <fstream>
#include <iostream>
#include <stdexcept>

#include "path_utils.h"

namespace gaia {

namespace {

// In Setting's order; the static_asserts below hold it there.
constexpr SettingInfo kSettings[] = {
    {Setting::BaseUrl, "GAIA_BASE_URL", "", false, "LLM server URL"},
    {Setting::CppBaseUrl, "GAIA_CPP_BASE_URL", "", false, "Older name for GAIA_BASE_URL"},
    {Setting::ModelId, "GAIA_MODEL_ID", "", false, "Model id"},
    {Setting::FeatureTier, "GAIA_FEATURE_TIER", "", false, "Tool tier: full or compact"},
    {Setting::ReasoningEffort, "GAIA_REASONING_EFFORT", "", false, "Reasoning effort, such as low or high"},
    {Setting::ContextSize, "GAIA_CONTEXT_SIZE", "", false, "Context window in tokens"},
    {Setting::CppCtxSize, "GAIA_CPP_CTX_SIZE", "", false, "Older name for GAIA_CONTEXT_SIZE"},
    {Setting::MaxSteps, "GAIA_MAX_STEPS", "", false, "Most steps in one turn"},
    {Setting::AgentMaxSteps, "GAIA_AGENT_MAX_STEPS", "", false, "gaiacpp's step limit; GAIA_MAX_STEPS wins"},
    {Setting::MaxTokens, "GAIA_MAX_TOKENS", "", false, "Most tokens in one reply"},
    {Setting::MaxHelpers, "GAIA_MAX_HELPERS", "", false, "Most helpers a turn may start, 0 to 64"},
    {Setting::GaiaCtxSize, "GAIA_CTX_SIZE", "", false, "Context window for local models; GAIA_CONTEXT_SIZE wins"},
    {Setting::MemoryDisabled, "GAIA_MEMORY_DISABLED", "", false, "1 turns memory off"},
    {Setting::ProjectContext, "GAIA_PROJECT_CONTEXT", "auto", false, "Trusted project guidance: auto, full or off"},
    {Setting::ProjectMapAutoIndex, "GAIA_PROJECT_MAP_AUTO_INDEX", "0", false, "Start an in-memory code index on the first turn in a trusted repository"},
    {Setting::ProjectRoot, "GAIA_PROJECT_ROOT", "", false, "Folder for trusted project instructions and skills"},
    {Setting::DynamicTools, "GAIA_DYNAMIC_TOOLS", "", false, "0 lists all eligible tools in each new session"},
    {Setting::TurnLog, "GAIA_TURN_LOG", "", false, "File gaiacpp appends one line per turn to"},
    {Setting::StepLog, "GAIA_STEP_LOG", "", false, "File gaiacpp appends one line per step to"},
    {Setting::Learning, "GAIA_LEARNING", "", false, "0 disables workspace learning, 1 includes idle skill review"},
    {Setting::LearningIdleSeconds, "GAIA_LEARNING_IDLE_SECONDS", "", false, "Idle seconds before learning runs"},
    {Setting::McpIdleSeconds, "GAIA_MCP_IDLE_SECONDS", "", false, "Idle seconds before a chat's MCP servers stop"},
    {Setting::Fast, "GAIA_FAST", "", false, "Short conversational prompt with shell, CLI setup and optional searches"},
    {Setting::SkillDiscovery, "GAIA_SKILL_DISCOVERY", "", false, "0 hides the skill catalogue and disables matching"},
    {Setting::DynamicSkills, "GAIA_DYNAMIC_SKILLS", "", false, "0 keeps all loaded skill bodies in every prompt"},
    {Setting::DynamicSkillsTau, "GAIA_DYNAMIC_SKILLS_TAU", "", false, "Similarity floor for skill-set bodies (default 0.20)"},
    {Setting::SkillSuggest, "GAIA_SKILL_SUGGEST", "", false, "1 enables local skill suggestions, 0 disables them"},
    {Setting::SkillSuggestTau, "GAIA_SKILL_SUGGEST_TAU", "", false, "Skill suggestion similarity floor (default 0.37)"},
    {Setting::SkillAutoload, "GAIA_SKILL_AUTOLOAD", "", false, "1 auto-loads strong trusted local skill matches"},
    {Setting::SkillAutoloadTau, "GAIA_SKILL_AUTOLOAD_TAU", "", false, "Skill auto-load similarity floor (default 0.40)"},
    {Setting::SkillAutoloadMargin, "GAIA_SKILL_AUTOLOAD_MARGIN", "", false, "Minimum lead for skill auto-load (default 0.03)"},
    {Setting::NoLearnedSkills, "GAIA_NO_LEARNED_SKILLS", "", false, "1 hides learned skills"},
    {Setting::ConfirmTimeoutMs, "GAIA_CONFIRM_TIMEOUT_MS", "", false, "How long a tool approval waits, in ms"},
    {Setting::GaiacppConfig, "GAIACPP_CONFIG", "", false, "gaiacpp's config.json path"},
    {Setting::SidecarTokenFile, "GAIA_GAIA_SIDECAR_TOKEN_FILE", "", false, "File holding the sidecar's bearer token"},
    {Setting::DaemonPid, "GAIA_DAEMON_PID", "", false, "The daemon's process id; its agent stops when that ends"},
    {Setting::HostKeychainSecretFile, "GAIA_HOST_KEYCHAIN_SECRET_FILE", "", false,
     "Keychain secret file the daemon hands over"},
    {Setting::LemonadeEmbedded, "GAIA_LEMONADE_EMBEDDED", "", false,
     "1 when GAIA's own Lemonade exported LEMONADE_* for itself"},
    {Setting::LemonadeBaseUrl, "LEMONADE_BASE_URL", "", false, "Lemonade Server URL"},
    {Setting::WebFetchAllowPrivate, "GAIA_WEB_FETCH_ALLOW_PRIVATE", "", false, "1 lets web fetch reach loopback and private ranges, never link-local"},
    {Setting::WebSearchUrl, "GAIA_WEB_SEARCH_URL", "", false, "Web search endpoint override"},
    {Setting::WebAllowedHosts, "GAIA_WEB_ALLOWED_HOSTS", "", false, "Hosts web tools may reach"},
    {Setting::HubUrl, "GAIA_HUB_URL", "https://hub.amd-gaia.ai", false, "Skill hub URL"},
    {Setting::ApiKey, "GAIA_API_KEY", "", true, "API key for the LLM server"},
    {Setting::LemonadeApiKey, "LEMONADE_API_KEY", "", true, "API key for Lemonade Server"},
    {Setting::FireworksApiKey, "FIREWORKS_API_KEY", "", true, "API key for Fireworks"},
    {Setting::SidecarToken, "GAIA_GAIA_SIDECAR_TOKEN", "", true, "The sidecar's bearer token"},
};
static_assert(sizeof(kSettings) / sizeof(kSettings[0]) == kSettingCount, "one kSettings row per Setting");

constexpr bool inOrder() {
    for (std::size_t i = 0; i < kSettingCount; ++i) {
        if (static_cast<std::size_t>(kSettings[i].id) != i) return false;
    }
    return true;
}
static_assert(inOrder(), "kSettings rows must follow Setting's order");

}  // namespace

const SettingInfo& settingInfo(Setting s) {
    const auto i = static_cast<std::size_t>(s);
    if (i >= kSettingCount) throw std::out_of_range("no setting numbered " + std::to_string(i));
    return kSettings[i];
}

std::string setting(Setting s) {
    const SettingInfo& info = settingInfo(s);
    return getEnvVar(info.name, info.fallback);
}

json readGaiaConfig() {
    bool valid;
    return readGaiaConfig(valid);
}

json readGaiaConfig(bool& valid) {
    valid = false;
    const std::filesystem::path path = paths::configFile();
    std::error_code ec;
    if (path.empty()) return json::object();
    const auto status = std::filesystem::status(path, ec);
    if (!std::filesystem::is_regular_file(status)) {
        valid = status.type() == std::filesystem::file_type::not_found &&
                (!ec || ec == std::errc::no_such_file_or_directory);
        if (!valid) std::cerr << "[GAIA] Cannot access settings file " << path.u8string() << std::endl;
        return json::object();
    }
    std::ifstream in(path, std::ios::binary);
    if (!in) {
        std::cerr << "[GAIA] Warning: could not read GAIA config at " << path.u8string()
                  << "; using default settings." << std::endl;
        return json::object();
    }
    json parsed = json::parse(in, nullptr, false);
    if (parsed.is_discarded() || !parsed.is_object()) {
        std::cerr << "[GAIA] Warning: ignoring malformed GAIA config at " << path.u8string()
                  << "; using default settings." << std::endl;
        return json::object();
    }
    valid = !in.bad();
    return parsed;
}

EnvSettings EnvSettings::read() {
    EnvSettings out;
    for (const SettingInfo& info : kSettings) {
        if (!info.secret) out.values_[static_cast<std::size_t>(info.id)] = getEnvVar(info.name, info.fallback);
    }
    return out;
}

const std::string& EnvSettings::operator[](Setting s) const {
    const SettingInfo& info = settingInfo(s);
    if (info.secret) {
        throw std::logic_error(std::string(info.name) +
                               " is a secret and is never kept in EnvSettings; read it with gaia::setting().");
    }
    return values_[static_cast<std::size_t>(s)];
}

}  // namespace gaia
