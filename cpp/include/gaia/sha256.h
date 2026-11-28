// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// SHA-256 with no dependency, for the places that must hash whether or not
// the build has OpenSSL (the undo record compares files by it).

#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <string>

#include "gaia/export.h"

namespace gaia {

/// Incremental SHA-256 (FIPS 180-4).
class GAIA_API Sha256 {
public:
    Sha256();
    void update(const void* data, std::size_t size);
    /// The digest as 64 lowercase hex digits. Call once; the object is spent afterwards.
    std::string hex();

private:
    void block(const std::uint8_t* chunk);

    std::array<std::uint32_t, 8> state_;
    std::array<std::uint8_t, 64> buffer_;
    std::size_t buffered_ = 0;
    std::uint64_t total_ = 0;
};

/// SHA-256 of `data`, as lowercase hex.
GAIA_API std::string sha256HexOf(const std::string& data);

/// SHA-256 of the file at `path` (UTF-8), read in pieces. Throws
/// std::runtime_error naming the file when it can't be read.
GAIA_API std::string sha256HexOfFile(const std::string& path);

} // namespace gaia
