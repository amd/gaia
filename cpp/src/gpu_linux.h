// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Whether this account can open this Linux PC's GPU. Mirrors gaia/llm/gpu_linux.py.

#pragma once

#include <filesystem>
#include <string>

#include "gaia/export.h"

namespace gaia::gpu_linux {

/// What stops this account from using the GPU and how to fix it. Empty when a GPU can be
/// opened, when there is none to judge, and on other systems.
GAIA_API std::string accessProblem();

namespace testing {
/// Look for the GPU under `root` instead of "/".
GAIA_API void setRoot(const std::filesystem::path& root);
}  // namespace testing

}  // namespace gaia::gpu_linux
