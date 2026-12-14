// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The card a tool result is drawn as in the Agent UI and the TUI: the `render` and `data`
// of a tool_result event (docs/spec/agent-ui-query-sse-contract.md, sections 4.2 and 4.3).

#pragma once

#include <optional>
#include <string>

#include "gaia/export.h"
#include "gaia/types.h"

namespace gaia {

struct RenderCard {
    std::string kind;  ///< the event's `render`: "guide", "calculator" or "media"
    json data;         ///< the event's `data`
};

/// The card for `tool`'s `result`, or nullopt when the tool has none or the result is not
/// one to draw: a failed call, a kind that doesn't match the tool, or, for a media tool, a
/// path that isn't an absolute, existing local image or audio file it could have written.
/// `result` may also be the JSON text of the result.
GAIA_API std::optional<RenderCard> renderCardFor(const std::string& tool, const json& result);

}  // namespace gaia
