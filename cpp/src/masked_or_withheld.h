// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <exception>
#include <optional>
#include <string>
#include <utility>

#include "gaia/secrets.h"
#include "gaia/types.h"

namespace gaia::detail {

/// @p value through @p mask, or nothing when masking throws: the caller then withholds the
/// value rather than send it unmasked.
template <class Mask>
std::optional<json> maskedOrWithheld(Mask&& mask, json value) {
    try {
        return std::forward<Mask>(mask)(std::move(value));
    } catch (const std::exception&) {
        return std::nullopt;
    }
}

inline constexpr const char* kToolOutputWithheld =
    "The tool ran, but its output could not be checked for secrets, so it is withheld.";
inline constexpr const char* kToolErrorWithheld =
    "The tool failed, and its error could not be checked for secrets, so it is withheld.";

/// What @p tool returned, as a program outside the agent may read it; nothing means withhold it.
inline std::optional<json> maskedToolResult(const std::string& tool, json result) {
    return maskedOrWithheld([&tool](json v) { return redactToolResult(tool, std::move(v)); }, std::move(result));
}

/// The message of an exception a tool threw, masked as command output: it can quote a line
/// the tool read from a credential file. Nothing means withhold it.
inline std::optional<std::string> maskedToolError(const std::string& what) {
    const auto masked = maskedOrWithheld([](json v) { return redactToolOutput(std::move(v)); }, json(what));
    if (!masked) return std::nullopt;
    return masked->get<std::string>();
}

}  // namespace gaia::detail
