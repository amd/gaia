// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <filesystem>
#include <fstream>
#include <iostream>

#include "gaia/types.h"
#include "path_utils.h"

namespace gaia::detail {

inline std::filesystem::path gaiaConfigPath() {
    const std::string file = paths::normalize(paths::envValue("GAIA_CONFIG_FILE"));
    if (!file.empty()) return std::filesystem::u8path(file);
    for (const char* var : {"GAIA_CONFIG_DIR", "GAIA_HOME"}) {
        const std::string dir = paths::normalize(paths::envValue(var));
        if (!dir.empty()) return std::filesystem::u8path(dir) / "config.json";
    }
    const std::string def = paths::defaultGaiaHome();
    return def.empty() ? std::filesystem::path() : std::filesystem::u8path(def) / "config.json";
}

inline json readGaiaConfig() {
    const std::filesystem::path path = gaiaConfigPath();
    std::error_code ec;
    if (path.empty() || !std::filesystem::is_regular_file(path, ec)) return json::object();
    std::ifstream in(path, std::ios::binary);
    if (!in) {
        std::cerr << "[GAIA] Warning: could not read GAIA config at " << path.u8string()
                  << "; using default settings." << std::endl;
        return json::object();
    }
    json parsed = json::parse(in, nullptr, false);
    if (parsed.is_discarded() || !parsed.is_object()) {
        std::cerr << "[GAIA] Warning: ignoring malformed GAIA config at " << path.u8string()
                  << "; using default settings." << std::endl;
        return json::object();
    }
    return parsed;
}

}  // namespace gaia::detail
