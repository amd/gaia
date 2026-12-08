// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <filesystem>
#include <string>

namespace gaia::detail {

/// Rename @p tmp over @p target. On Windows a program holding @p target open
/// blocks the rename, so it is retried for up to three seconds. "" on success,
/// else why it failed; @p tmp is removed on failure.
std::string replaceFile(const std::filesystem::path& tmp, const std::filesystem::path& target);

}  // namespace gaia::detail
