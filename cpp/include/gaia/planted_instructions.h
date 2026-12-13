// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Flags text written to instruct an AI inside content a tool brought in (a file, page, command
// output, MCP result), the moment the result arrives. Mirrors Python's
// gaia.agents.base.planted_instructions: precision first, since a flag on an ordinary README
// teaches the user to ignore the flag.

#pragma once

#include <string>
#include <vector>

#include "gaia/export.h"
#include "gaia/types.h"

namespace gaia {

/// The key a flagged result carries: {"guidance": ..., "found": [{"reason", "excerpt"}]}.
GAIA_API extern const char* const kPlantedInstructionsKey;
/// What the model is told about a flagged result; the same words gaiapy uses.
GAIA_API extern const char* const kPlantedInstructionsGuidance;

struct PlantedFinding {
    std::string reason;
    std::string excerpt;
};

/// Whether `tool`'s result is outside content that gets scanned.
GAIA_API bool scansForPlantedInstructions(const std::string& tool);

/// Each instruction aimed at an AI in `text`, at most three.
GAIA_API std::vector<PlantedFinding> findPlantedInstructions(const std::string& text);

/// Adds the flag to `result` when `tool` is scanned and its text plants instructions; returns
/// whether it did. An object gains the key; a string gains a leading note.
GAIA_API bool flagPlantedInstructions(const std::string& tool, json& result);

}  // namespace gaia
