// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <gaia/skill_library.h>

namespace gaia {
inline bool modifiesSkillLibrary(const std::string& tool) {
    return tool == "install_skill" || tool == "capture_skill" || tool == "remove_skill";
}

// Record the effect reported by the native skill service, without its retry state.
void recordSkillOutcome(const std::string& kind, const json& result);

std::function<void()> registerSkillPackages(ToolRegistry& registry, SkillLibrary& skills, bool web,
                                             std::function<json()> context,
                                             std::function<bool()> cancelled = {},
                                             std::function<void(const json&)> reportSaved = {});
}  // namespace gaia
