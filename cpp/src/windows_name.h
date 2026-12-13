// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <string>

namespace gaia::detail {

/// The last part of @p path as Windows opens it: a stream suffix (":$DATA",
/// ":name") and trailing dots and spaces dropped, so ".env. " opens ".env".
inline std::string windowsOpenedName(const std::string& path) {
    std::string name = path.substr(path.find_last_of("/\\") + 1);
    name = name.substr(0, name.find(':'));
    while (!name.empty() && (name.back() == '.' || name.back() == ' ')) name.pop_back();
    return name;
}

}  // namespace gaia::detail
