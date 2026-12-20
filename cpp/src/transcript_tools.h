// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include "gaia/media_tools.h"

namespace gaia::transcript {
using Transcribe = std::function<json(const json&)>;
void registerTools(ToolRegistry& reg, std::shared_ptr<MediaToolsOptions> opts, Transcribe timed);
void saveNew(const std::string& path, const std::string& body, const json& timings);
}  // namespace gaia::transcript
