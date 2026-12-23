// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// How browser_batch reads its steps, for the pane that runs them and the check
// on what they send.

#pragma once

#include <cstddef>
#include <optional>
#include <string>

#include "gaia/types.h"
#include "text_util.h"

namespace gaia {
namespace browser_batch {

/// Steps run per call; later ones are ignored.
constexpr std::size_t kMaxSteps = 20;

struct Step {
    std::string tool;  // "open", "click", "type"...: lower case, without "browser_"
    json args;         // always an object
};

/// `step` as it runs, or nullopt when it names no tool.
inline std::optional<Step> parseStep(const json& step) {
    if (!step.is_object() || !step.contains("tool") || !step["tool"].is_string()) return std::nullopt;
    Step out{detail::lowerAscii(detail::trimAllSpace(step["tool"].get<std::string>())), json::object()};
    if (out.tool.rfind("browser_", 0) == 0) out.tool = out.tool.substr(8);
    if (step.contains("args") && step["args"].is_object()) out.args = step["args"];
    return out;
}

}  // namespace browser_batch
}  // namespace gaia
