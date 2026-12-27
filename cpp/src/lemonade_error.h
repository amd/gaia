// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <exception>

namespace gaia::detail {

/// Whether Lemonade explicitly reported a retryable backend loss on a chat request.
bool retryableBackendLoss(const std::exception& failure);

}  // namespace gaia::detail
