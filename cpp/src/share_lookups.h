// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Which paths a check made before an approval may look up.

#pragma once

#include <functional>
#include <string>

#include "gaia/export.h"

namespace gaia::detail {

/// True when such a check must not look `path` up, read from its spelling alone: `outsideShare` says
/// so, or with none given it is on a share and not below `from` ("" = this process's folder).
GAIA_API bool offLimitsShare(const std::string& path, const std::string& from,
                             const std::function<bool(const std::string&)>& outsideShare = nullptr);

/// Called with each path the shell checks are about to look up. For tests, which may count or throw.
GAIA_API std::function<void(const std::string&)>& beforeShellLookup();

}  // namespace gaia::detail
