// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <chrono>
#include <cstddef>
#include <filesystem>
#include <functional>
#include <string>

#include "gaia/export.h"
#include "gaia/types.h"

namespace gaia {

/// file_search with "largest": the `rows` largest folders and files under `root` (links resolved), by space used.
/// `otherDrive` is true for a folder to treat as another drive, besides those the system says are one.
GAIA_API json diskUsage(const std::filesystem::path& root, const std::string& pattern, std::chrono::milliseconds limit,
                        size_t rows, const std::function<bool(const std::filesystem::path&)>& otherDrive = {});

}  // namespace gaia
