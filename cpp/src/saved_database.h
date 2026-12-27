// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
#pragma once

#include "gaia/file_changes.h"
#include "gaia/secrets.h"

#include <filesystem>
#include <stdexcept>
#include <string>

namespace gaia::detail {

// Run only after approval and the per-call memory check. SQLite may also open
// adjacent files, including when a database still has a live Python connection.
inline void checkSavedDatabasePath(const std::string& path) {
    namespace fs = std::filesystem;
    const auto file = fs::u8path(path);
    if (!file.is_absolute() || !credentialFileReason(path).empty())
        throw std::runtime_error("Choose an absolute path outside credential storage");
    for (const char* suffix : {"", "-journal", "-wal", "-shm"}) {
        const auto entry = fs::u8path(path + suffix);
        const auto status = fs::symlink_status(entry);
        if (fs::is_symlink(status) || isFileLink(entry.u8string()) ||
            (fs::exists(status) && (!fs::is_regular_file(status) || fs::hard_link_count(entry) != 1)))
            throw std::runtime_error("Saved databases and their journals must be regular, unlinked files");
    }
}

}  // namespace gaia::detail
