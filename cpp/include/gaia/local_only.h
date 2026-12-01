// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The user's network policy (Settings > Privacy > Local only), read the way
// gaia.llm.local_only reads it so gaiacpp keeps the same promise.

#pragma once

#include <string>

#include "gaia/export.h"

namespace gaia {

/// What web_search answers while Local only is on, word for word as Full-featured says it.
inline constexpr const char* kLocalOnlyWebSearchRefusal =
    "Web search is unavailable while Local only is on. Turn it off with `gaia config set network_policy "
    "cloud_allowed` (Settings > Privacy > Local only in the Agent UI) and try again.";

/// Where the policy lives: $GAIA_POLICY_FILE when set, else policy.json in gaiaHome().
/// Empty when neither names a folder.
GAIA_API std::string networkPolicyPath();

/// True while Local only is on. Read on every call, never cached. A file that
/// can't be read or parsed counts as Local only (fail closed); a missing one doesn't.
GAIA_API bool localOnly();

/// localOnly() for the policy file at `path`.
GAIA_API bool localOnlyAt(const std::string& path);

}  // namespace gaia
