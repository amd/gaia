// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "accounts.h"

#include <fstream>
#include <regex>
#include <set>
#include <sstream>
#include <stdexcept>

#include "path_utils.h"

namespace fs = std::filesystem;

namespace gaia {
namespace accounts {

namespace {

const std::regex& idPattern() {
    static const std::regex re("^[a-z0-9]{6,32}$");
    return re;
}

// Mirrors src/gaia/accounts/keys.py ACCOUNT_CONFIG_KEYS; a Python test keeps them equal.
const std::set<std::string>& accountKeys() {
    static const std::set<std::string> keys = {
        "default_model",
        "vision_model",
        "full_access",
        "last_provider",
        "last_model",
        "cloud_reasoning_effort",
        "thinking_levels",
        "undo_retention_days",
        "undo_max_mb",
        "chat_retention_days",
        "project_context",
        "image_model",
        "image_size",
        "image_steps",
        "read_aloud_voice",
        "read_aloud_speed",
        "read_aloud_auto",
        "dynamic_tools",
        "history_compaction",
        "developer_mode",
        "developer_coder",
        "developer_coder_model",
        "feature_tier",
        "flagship_agent",
        "hybrid_cheap_model",
        "hybrid_strong_model",
        "hybrid_classifier_model",
        "hybrid_classifier_timeout",
        "hybrid_policy",
        "run_mode",
        "run_profiles",
        "reduced_motion",
        "harness_mode",
        "harness_parts",
        "features_notice_seen",
        "harness_last_mode",
        "cloud_providers",
    };
    return keys;
}

std::optional<nlohmann::json> readJson(const fs::path& path) {
    std::ifstream in(path, std::ios::binary);
    if (!in) {
        std::error_code ec;
        if (!fs::exists(path, ec)) return std::nullopt;
        throw std::runtime_error("Can't read " + path.u8string());
    }
    std::stringstream buf;
    buf << in.rdbuf();
    try {
        return nlohmann::json::parse(buf.str());
    } catch (const nlohmann::json::exception& e) {
        throw std::runtime_error(path.u8string() + " is not valid JSON (" + e.what() +
                                 "). Restore it from a backup, or run `gaia account reset-admin`.");
    }
}

}  // namespace

std::optional<Account> current(const std::string& machineHome) {
    if (machineHome.empty()) return std::nullopt;
    const std::optional<nlohmann::json> doc = readJson(fs::u8path(machineHome) / "accounts.json");
    if (!doc || !doc->is_object() || !doc->contains("accounts") || !(*doc)["accounts"].is_array()) {
        return std::nullopt;
    }
    std::string id = paths::trim(paths::envValue("GAIA_ACCOUNT"));
    if (id.empty() && doc->contains("last_account_id") && (*doc)["last_account_id"].is_string()) {
        id = (*doc)["last_account_id"].get<std::string>();
    }
    const nlohmann::json* admin = nullptr;
    for (const auto& a : (*doc)["accounts"]) {
        if (!a.is_object() || !a.contains("id") || !a["id"].is_string()) continue;
        if (a.value("role", "") == "admin" && admin == nullptr) admin = &a;
        if (a["id"].get<std::string>() != id) continue;
        if (!std::regex_match(id, idPattern())) throw std::runtime_error("accounts.json has a damaged account id");
        return Account{id, a.value("legacy_keyring", false)};
    }
    if (admin != nullptr) {
        const std::string adminId = (*admin)["id"].get<std::string>();
        if (std::regex_match(adminId, idPattern())) return Account{adminId, admin->value("legacy_keyring", false)};
    }
    return std::nullopt;
}

std::string homeUnder(const std::string& machineHome) {
    const std::optional<Account> account = current(machineHome);
    if (!account) return machineHome;
    return (fs::u8path(machineHome) / "accounts" / account->id).u8string();
}

std::string home() { return homeUnder(paths::gaiaHome()); }

std::string keyringPrefix() {
    const std::optional<Account> account = current(paths::gaiaHome());
    if (!account || account->legacyKeyring) return "";
    return "acct-" + account->id + ":";
}

bool isAccountConfigKey(const std::string& key) { return accountKeys().count(key) > 0; }

nlohmann::json mergeConfig(const fs::path& machineConfig, nlohmann::json machineDoc) {
    if (!paths::trim(paths::envValue("GAIA_CONFIG_FILE")).empty()) return machineDoc;
    const std::string machine = paths::gaiaHome();
    if (machine.empty() || machineConfig != fs::u8path(machine) / "config.json") return machineDoc;
    const std::optional<Account> account = current(machine);
    if (!account) return machineDoc;
    nlohmann::json merged = nlohmann::json::object();
    if (machineDoc.is_object()) {
        for (const auto& [key, value] : machineDoc.items()) {
            if (!isAccountConfigKey(key)) merged[key] = value;
        }
    }
    const std::optional<nlohmann::json> own =
        readJson(fs::u8path(machine) / "accounts" / account->id / "config.json");
    if (own && own->is_object()) {
        for (const auto& [key, value] : own->items()) {
            if (isAccountConfigKey(key)) merged[key] = value;
        }
    }
    return merged;
}

}  // namespace accounts
}  // namespace gaia
