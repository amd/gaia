// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <algorithm>
#include "gaia/types.h"

namespace gaia::detail {

// A Lemonade catalog can identify a cloud model without a cloud-shaped id.
// The model picker and the agent must make the same decision.
inline bool catalogCloud(const json& entry) {
    const auto recipe = entry.find("recipe");
    if (recipe != entry.end() && *recipe == "cloud") return true;
    const auto provider = entry.find("cloud_provider");
    if (provider != entry.end() && provider->is_string() && !provider->get_ref<const std::string&>().empty()) return true;
    const auto labels = entry.find("labels");
    return labels != entry.end() && labels->is_array() &&
           std::find(labels->begin(), labels->end(), "cloud") != labels->end();
}

}  // namespace gaia::detail
