// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <exception>
#include <optional>

#include "gaia/types.h"

namespace gaia::detail {

/// Provider counts on a completed chat error, if the server supplied them.
std::optional<UsageStats> chatErrorUsage(const std::exception& failure);

/// Whether Lemonade explicitly reported a retryable backend loss on a chat request.
bool retryableBackendLoss(const std::exception& failure);

/// Counts for a generated call the server could not parse. No value for request or transport errors.
std::optional<UsageStats> rejectedToolCall(const std::exception& failure);

}  // namespace gaia::detail
