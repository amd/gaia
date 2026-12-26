// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The user's network policy (~/.gaia/policy.json). Under "Local only" no chat
// may reach a cloud model. Mirrors Python's gaia.llm.local_only and the TUI's
// reader: the same file, the same limits, the same fail-closed read. Local only
// is about models only; it never stops web search or fetch.

#pragma once

#include <functional>
#include <stdexcept>
#include <string>
#include <vector>

#include "gaia/export.h"

namespace gaia {

/// How to turn Local only off; the same words Python and the TUI use.
GAIA_API extern const char* const kLocalOnlyHint;

/// A request would reach a cloud model, or one GAIA can't confirm is local, while Local only is on.
class GAIA_API CloudDisabledError : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

/// GAIA_POLICY_FILE, else <GAIA_HOME or GAIA_CONFIG_DIR or ~/.gaia>/policy.json. "" when no home is set.
GAIA_API std::string policyPath();

/// Whether the policy file at `path` blocks cloud models. A missing file allows them; an empty
/// path, an unreadable file, or one outside the shared limits counts as Local only.
GAIA_API bool localOnlyAt(const std::string& path);

/// localOnlyAt(policyPath()), read fresh on every call so a switch in another app applies at once.
GAIA_API bool localOnly();

/// Whether Lemonade runs a model with this recipe on this machine ("llamacpp", "flm", ...).
GAIA_API bool isLocalRecipe(const std::string& recipe);

/// The company behind `baseUrl` when it is a provider's own cloud address, else "".
GAIA_API std::string cloudServerName(const std::string& baseUrl);

/// Under Local only, why a chat with `model` at `baseUrl` must not be sent; "" when it may be.
/// A Lemonade server (a URL ending in /api/v1) is asked through `recipesOf`, which returns the
/// catalog recipe of every entry `model` names and may throw when the catalog can't be read;
/// every one must be local. Any other server is allowed only on this machine (a loopback host).
GAIA_API std::string localOnlyRefusal(const std::string& model, const std::string& baseUrl,
                                      const std::function<std::vector<std::string>(const std::string&)>& recipesOf);

/// The recipes of the catalog entries in `catalog` ({"data": [...]}) that `model` names: an
/// exact id, else every id equal ignoring case and a leading "user.".
GAIA_API std::vector<std::string> recipesInCatalog(const std::string& model, const std::string& catalogJson);

}  // namespace gaia
