// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#ifndef _WIN32

#include <cstddef>

namespace gaia {

/// Writes all of `size` bytes to a pipe or socket. A reader that has gone fails with EPIPE
/// instead of raising SIGPIPE, so the process survives without ignoring the signal itself.
/// @return false with errno set on failure.
bool writeAllNoSigpipe(int fd, const char* data, size_t size);

}  // namespace gaia

#endif
