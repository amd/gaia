// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// search_tools: the native counterpart of the Python flagship's tool of the same name.
// Finds registered tools and installed skills that match what the user wants to do,
// so the model checks before it says "I can't".

#pragma once

#include <functional>
#include <map>
#include <set>
#include <string>

#include <gaia/tool_registry.h>
#include <gaia/types.h>

namespace gaia {

/// Common native tools plus the best matches for this request. Registry policy still applies.
std::set<std::string> selectTurnTools(const ToolRegistry& registry, const std::string& request,
                                      bool expanding = false);

/// Most searches one turn may run, and the longest query read.
inline constexpr int kMaxToolSearches = 3;
inline constexpr size_t kMaxToolSearchChars = 500;

/// The result of one search over `registry` and the not-yet-loaded `skills` (name -> description).
/// Same shape as the Python tool: {status, tools, skills, docs, next_step}, or a "Nothing matches"
/// message, or {status: "error", executed: false} for an empty query.
json searchTools(const ToolRegistry& registry, const std::map<std::string, std::string>& skills,
                 const std::string& query);

/// The search_tools tool. `skills` is read at call time; `searchesThisTurn` says how many
/// searches this turn already ran.
ToolInfo searchToolsTool(const ToolRegistry& registry,
                         std::function<std::map<std::string, std::string>()> skills,
                         std::function<int()> searchesThisTurn);

/// The one always-listed route to a held-back tool: runs it through the
/// registry's own checks, so finding a tool never changes the sent list.
/// deferred, when supplied, must outlive the registered callback.
ToolInfo callToolTool(ToolRegistry& registry, const std::set<std::string>* deferred = nullptr);

/// The tools a run starts with: the critical set, plus held-back tools whose
/// name shares a long-enough prefix with a word in the first request. Picked
/// once, before the first call, and never changed mid-run on its own, so the
/// sent list (and the prompt cache behind it) stays stable. Returns the names
/// newly listed (the critical set is assumed already listed).
std::vector<std::string> startingToolSet(ToolRegistry& registry, const std::string& firstRequest);

}  // namespace gaia
