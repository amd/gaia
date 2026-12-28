// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <functional>
#include <string>
#include <nlohmann/json.hpp>

namespace gaia {

// A transform can only see the supplied JSON value. Empty tables represent
// arrays. Refuse ambiguous, invalid and oversized data instead of coercing it.
struct TransformResult {
    nlohmann::json value;
    std::string error;
    // A completed, otherwise valid result arrived after the wall limit.
    // The caller receives no value. Budget violations are hard failures.
    bool late = false;
    explicit operator bool() const { return error.empty(); }
};
TransformResult runTransform(const std::string& source, const nlohmann::json& input,
                             const std::function<bool()>& cancelled = {});

}  // namespace gaia
