// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <filesystem>
#include <string>
#include <utility>
#include <vector>

namespace gaia::detail {

/// Whether `folder` (absolute, links resolved) holds too much of the person's life or their PC for one
/// answer to cover it: a drive or share root, the home folder or one that holds it, Documents, Desktop,
/// Downloads and the like themselves (wherever Windows, OneDrive or XDG put them), an app's data folder,
/// or the shared temp folder. A folder of the person's own inside Documents is not broad.
bool isBroadFolder(const std::filesystem::path& folder);

/// The person's Desktop, Documents, Downloads and Pictures and where each really is: Windows and Linux can
/// keep them elsewhere, such as in OneDrive or under a translated name. An empty path is one that isn't there.
std::vector<std::pair<std::string, std::filesystem::path>> namedUserFolders(const std::filesystem::path& home);

/// Whether the path of the `name` folder says more than the home path does: anything but <home>/<name> and
/// <home>/OneDrive/<name>, such as "OneDrive - Company".
bool pathSaysMore(const std::string& name, const std::filesystem::path& folder, const std::filesystem::path& home);

/// How to find such a folder without saying its path.
std::string whereWithoutPath(const std::string& name, const std::filesystem::path& folder,
                             const std::filesystem::path& home);

}  // namespace gaia::detail
