// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Whether this account can open this Linux PC's GPU. Mirrors gaia/llm/gpu_linux.py.

#pragma once

#include <filesystem>
#include <optional>
#include <string>

#include "gaia/export.h"

namespace gaia::gpu_linux {

/// A GPU this account can't use.
struct BlockedGpu {
    std::string device;    ///< its /dev/dri/renderD* node
    std::string group;     ///< the group that can open it, or "" when no group but root's can
    bool missing = false;  ///< the node isn't there at all, as in a container without /dev/dri
};

/// The first GPU, when this account can open none of them. Empty when one can be opened, when
/// there is none to judge, and on other systems.
GAIA_API std::optional<BlockedGpu> blockedGpu();

/// What is wrong with `gpu` and how to fix it.
GAIA_API std::string describe(const BlockedGpu& gpu);

/// Whether process `pid` is known to belong to another account, whose GPU access may differ.
GAIA_API bool ownedByAnotherAccount(long long pid);

/// What stops this account from using the GPU and how to fix it. Empty when a GPU can be
/// opened, when there is none to judge, and on other systems.
GAIA_API std::string accessProblem();

namespace testing {
/// Look for the GPU under `root` instead of "/".
GAIA_API void setRoot(const std::filesystem::path& root);
}  // namespace testing

}  // namespace gaia::gpu_linux
