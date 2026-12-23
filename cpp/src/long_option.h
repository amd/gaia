// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <string>

namespace gaia::detail {

/// True when a program that reads its options as GNU getopt does could take `word` for the long
/// option `option` ("--output"): spelled in full or cut short, with or without "=value". A start
/// that fits several options counts for each of them, so a check leans towards asking. Where a
/// full option is the start of another ("--exclude" of "--exclude-from"), the caller sets it aside.
inline bool mayBeLongOption(const std::string& word, const std::string& option) {
    const std::string name = word.substr(0, word.find('='));
    return name.size() > 2 && name.compare(0, 2, "--") == 0 && option.compare(0, name.size(), name) == 0;
}

}  // namespace gaia::detail
