// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <cstddef>
#include <string>
#include <vector>

namespace gaia {
namespace detail {

/// Whether a sentence of the user's message, not a question, marks a change.
bool statesCorrection(const std::string& said);

/// Indexes of the `existing` facts that `fact` replaces: the same thing with another value.
/// `said` is the user's own message, which holds what a stored fact often drops: the value
/// they called wrong, or that the new one is only for Fridays. When several stored facts
/// differ from each other, none is replaced unless the user named it. Anything uncertain
/// is kept.
std::vector<std::size_t> replacedFacts(const std::string& fact, const std::vector<std::string>& existing,
                                       const std::string& said);

}  // namespace detail
}  // namespace gaia
