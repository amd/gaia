// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The words a person reads about a tool call: the approval card, the "always"
// label, and the one-line narration and preview of a call and its result.
// Shared by JsonEventOutputHandler, `gaiacpp --stdio` and the gaiacpp sidecar.

#pragma once

#include <string>

#include <nlohmann/json.hpp>

#include "gaia/export.h"

namespace gaia {

using json = nlohmann::json;

/// The action name of a prompt to let a path in: its card has no `risk` and no "always".
constexpr const char* kPathAccessPrompt = "allow_path_access";

/// How visible() writes a field. Prose keeps its line breaks; Line codes them.
/// Name (a path, URL, id, program or "always allow" label) codes every character
/// kept in prose and every variation selector too, CR included, as Python's
/// visible_strict does; Command does the same to a command's words but keeps
/// its tabs and line breaks.
enum class Shown { Prose, Line, Name, Command };

/// Characters that hide or reorder text written as [U+XXXX], as the Python agent's
/// approval cards show them, so the card reads as the call. Bytes that aren't
/// UTF-8 pass through unchanged. Every approval card goes through it.
GAIA_API std::string visible(const std::string& raw, Shown how = Shown::Prose);

/// The body of an approval card: what the call will do, with no tool name or JSON,
/// and `shellNote` (see JsonEventOptions::shellNote) under a command.
GAIA_API std::string approvalSummary(const std::string& tool, const json& args,
                                     const std::string& shellNote = "");

/// A card's `risk`: execute, read or write.
GAIA_API std::string toolRisk(const std::string& tool);

/// What an "always" answer covers, as a card's `always_scope` says it, from its grant key.
GAIA_API std::string grantLabel(const std::string& key);

/// The one-line `narration` of a tool_call event, "" for a tool with none.
GAIA_API std::string toolNarration(const std::string& tool, const json& args);

/// The `preview` of a tool_result event: one plain line on what the call did.
GAIA_API std::string toolResultPreview(const std::string& tool, const json& result);

} // namespace gaia
