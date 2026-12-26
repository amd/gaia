// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <regex>
#include <string>

namespace gaia::detail {

/// A std::regex that stays linear on long text when @p pattern begins with alternatives. Up to VS 2022,
/// MSVC scans ahead for each alternative from every position; a leading assertion turns that off.
///
/// That library also matches `^` and `$` at every line break, here too. For the ends of the text, search
/// with std::regex_constants::match_continuous and close the pattern with `(?![\s\S])`.
inline std::regex longTextRegex(const std::string& pattern,
                                std::regex::flag_type flags = std::regex::ECMAScript) {
#if defined(_MSVC_STL_VERSION) && _MSVC_STL_VERSION < 145
    return std::regex(R"((?![^\s\S])(?:)" + pattern + ")", flags);
#else
    return std::regex(pattern, flags);
#endif
}

}  // namespace gaia::detail
