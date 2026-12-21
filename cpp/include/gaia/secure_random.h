// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Random bytes from the operating system, for ids that must not be guessable.
// Experimental: the names here may change in a later release.

#pragma once

#include <cstddef>
#include <string>

#include "gaia/export.h"

namespace gaia {

/// Fill `out` with `n` bytes from the OS generator (getrandom, arc4random_buf, or
/// rand_s on Windows). Not std::random_device: on some CPUs its hardware source
/// returns zeros while reporting success. Safe from any thread.
/// @throws std::runtime_error naming the source when the OS call fails; never
///         falls back to a weaker generator.
GAIA_API void secureRandomBytes(unsigned char* out, size_t n);

/// `digits` lowercase hex digits from secureRandomBytes().
GAIA_API std::string secureRandomHex(size_t digits);

}  // namespace gaia
