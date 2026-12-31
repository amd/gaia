// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Kept apart from shell_guard.cpp, so secrets.cpp doesn't link all of it into a small program.

#include "share_lookups.h"

#include <filesystem>
#include <system_error>

#include "path_utils.h"
#include "text_util.h"

namespace fs = std::filesystem;

namespace gaia::detail {

bool offLimitsShare(const std::string& path, const std::string& from,
                    const std::function<bool(const std::string&)>& outsideShare) {
    if (outsideShare) return outsideShare(path);
    if (!paths::namesShare(path)) return false;
    const auto spelled = [](const fs::path& p) { return lowerAscii(p.lexically_normal().generic_u8string()); };
    std::error_code ec;
    std::string folder = spelled(from.empty() ? fs::current_path(ec) : fs::u8path(from));
    if (!paths::namesShare(folder)) return true;
    if (folder.back() != '/') folder += '/';
    return (spelled(fs::u8path(path)) + "/").rfind(folder, 0) != 0;
}

std::function<void(const std::string&)>& beforeShellLookup() {
    static std::function<void(const std::string&)> watch;
    return watch;
}

}  // namespace gaia::detail
