// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <gaia/tool_registry.h>

namespace gaia {

struct DesktopHost {
    std::function<std::string()> read;
    std::function<void(const std::string&)> write;
    std::function<json()> windows;
    std::function<void(const std::string&, const std::string&, int)> notify = {};
};

DesktopHost systemDesktop();
void registerDesktopTools(ToolRegistry& registry, DesktopHost host);

}  // namespace gaia
