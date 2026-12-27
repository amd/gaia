// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <filesystem>

namespace gaia::detail {

/// Whether `folder` (absolute, links resolved) holds too much of the person's life or their PC for one
/// answer to cover it: a drive or share root, the home folder or one that holds it, Documents, Desktop,
/// Downloads and the like themselves (wherever Windows, OneDrive or XDG put them), an app's data folder,
/// or the shared temp folder. A folder of the person's own inside Documents is not broad.
bool isBroadFolder(const std::filesystem::path& folder);

}  // namespace gaia::detail
