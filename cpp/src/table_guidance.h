// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
#pragma once

#include <string>

namespace gaia::detail {

// file_read may also include warnings about encoding, cleaning or versions.
// Only these two generic hints can be superseded by a complete projection.
inline constexpr char kTabularScriptAdvice[] =
    "To total, count or compare this data, read the file by its path in a script "
    "(pandas.read_csv or the csv module). Don't paste its rows into a command.";
inline constexpr char kTabularSummaryAdvice[] =
    "The summary field was computed from every data row, with header repeats, blank lines "
    "and totals rows left out and labels matched ignoring case and spacing. Take totals, "
    "counts, averages and shares from it. Some groupings may be omitted. Check the original "
    "rows before calling a label or month absent, and distinguish missing data from zero.";

inline bool standardTableAdvice(const std::string& note) {
    return note.empty() || note == kTabularScriptAdvice || note == kTabularSummaryAdvice ||
           note == std::string(kTabularScriptAdvice) + " " + kTabularSummaryAdvice;
}

}  // namespace gaia::detail
