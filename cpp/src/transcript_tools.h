// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include "gaia/media_tools.h"

namespace gaia::transcript {
// Positions on the recording card in RecordingProgress.tsx.
enum class Stage { Download, Decode, Transcribe, Voices, Prepare, Analyze };
enum class State { Running, Done, Skipped };
inline void progress(const MediaToolsOptions& opts, Stage stage, State state, const std::string& message,
                     int percent = -1) {
    if (!opts.recordingProgress) return;
    json fields = {{"stage", static_cast<int>(stage)}, {"state", static_cast<int>(state)}};
    if (percent >= 0) fields["percent"] = percent;
    opts.recordingProgress("recording", message, fields);
}
// Completed chunks are removed only after both output files have been published.
using Transcribe = std::function<json(const json&, std::function<void()>&)>;
void registerTools(ToolRegistry& reg, std::shared_ptr<MediaToolsOptions> opts, Transcribe timed);
void saveNew(const std::string& path, const std::string& body, const json& timings,
             const std::string& tool, json& result);
}  // namespace gaia::transcript
