// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <string>

namespace gaia::detail {

/// @p text lowercased, with compatibility forms, every script's digits and Arabic vowel marks folded as
/// document search folds them. Accents stay.
std::string searchFold(const std::string& text);

}  // namespace gaia::detail
