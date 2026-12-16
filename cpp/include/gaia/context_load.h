// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// What a model call put on the model server, as Lemonade counted it.
//
// Lemonade adds ``x_lemonade_context`` to a chat completion: that request's
// whole prompt and the window one request gets. It belongs to the request,
// unlike /stats, which is whichever request the server finished last.

#pragma once

#include "gaia/export.h"
#include "gaia/types.h"

#include <string>
#include <vector>

namespace gaia {

/// Take Lemonade's ``x_lemonade_context`` into *usage*'s server count.
/// Leaves *usage* alone when *context* is not an object or holds no prompt count.
GAIA_API void readServerContext(const json& context, UsageStats& usage);

/// The Agent UI's ``context_usage`` event (without ``type``) for one call Lemonade counted.
///
/// ``used`` is the server's prompt plus the reply, ``window`` the server's window
/// (else *fallbackWindow*). The parts are estimated from *messages* (what was
/// sent) at about four bytes a token, fitted down to the total when they
/// overshoot it; ``other`` is what they leave over: tool schemas, chat
/// formatting. Null when the server sent no count.
GAIA_API json measuredContextUsage(const UsageStats& call, const std::vector<Message>& messages,
                                   const std::string& systemPrompt, int fallbackWindow, int replyReserve,
                                   const std::string& model);

/// *usage* (an Agent::contextUsage() estimate) totalled: the server's count in *measured*
/// (a measuredContextUsage() result's ``measured``), else the estimate, as the Python agent's
/// ``_with_load`` does. The parts stay estimates, scaled down when they overshoot the count;
/// ``other`` is what they leave over. Sets ``thinking``, ``estimated_used``, ``other`` and ``measured``.
GAIA_API json withServerLoad(json usage, const json& measured);

/// The Context & performance panel's rows for a measuredContextUsage() result,
/// as the Python agent sends them on ``final.context``: their tokens add up to ``used``.
GAIA_API json contextCategories(const json& usage);

}  // namespace gaia
