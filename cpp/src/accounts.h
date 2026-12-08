// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// GAIA's accounts (#10108), as gaiacpp sees them: which account this process
// works for, and where that account keeps its data. Mirrors src/gaia/home.py:
// <machine home>/accounts.json lists the accounts, <machine home>/accounts/<id>
// keeps one account's chats, memory, sign-ins and settings. A process runs for
// GAIA_ACCOUNT, else the account opened last; before the PC has accounts,
// everything stays in the machine home.

#pragma once

#include <filesystem>
#include <optional>
#include <string>

#include <nlohmann/json.hpp>

#include "gaia/export.h"

namespace gaia {
namespace accounts {

struct Account {
    std::string id;
    /// Its keyring entries carry no prefix (made from GAIA's data before accounts).
    bool legacyKeyring = false;
};

/// The account a process works for under machineHome, or none before accounts.
/// Throws when accounts.json exists but can't be read.
GAIA_API std::optional<Account> current(const std::string& machineHome);

/// The folder keeping the current account's data below machineHome; machineHome itself
/// before the PC has accounts, and "" for an empty machineHome.
GAIA_API std::string homeUnder(const std::string& machineHome);

/// homeUnder(paths::gaiaHome()): where gaiacpp keeps the account's data.
GAIA_API std::string home();

/// Prepended to every keyring username the account saves ("" for the first account).
GAIA_API std::string keyringPrefix();

/// True for a config.json key that belongs to a person (kept in the account's own file).
GAIA_API bool isAccountConfigKey(const std::string& key);

/// machineDoc (the PC's config.json, read from machineConfig) with the account's own
/// keys over it, when machineConfig is the PC's file and the PC has accounts.
GAIA_API nlohmann::json mergeConfig(const std::filesystem::path& machineConfig, nlohmann::json machineDoc);

}  // namespace accounts
}  // namespace gaia
