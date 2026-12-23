// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// How full a model call left the context, as Lemonade or the online provider counted it.
//
// Lemonade adds ``x_lemonade_context`` to a chat completion: that request's
// whole prompt and the window one request gets. It belongs to the request,
// unlike /stats, which is whichever request the server finished last. It sends
// none for a cloud model, whose provider's ``usage`` counts the whole prompt.

#pragma once

#include "gaia/export.h"
#include "gaia/types.h"

#include <string>
#include <vector>

namespace gaia {

/// Take Lemonade's ``x_lemonade_context`` into *usage*'s server count.
/// Leaves *usage* alone when *context* is not an object or holds no prompt count.
GAIA_API void readServerContext(const json& context, UsageStats& usage);

/// Whose count of a call to report: ``measured.source`` "lemonade" or "provider".
enum class ContextCount { Lemonade, Provider };

/// The Agent UI's ``context_usage`` event (without ``type``) for one counted call.
///
/// ``used`` is the counted prompt plus the reply, ``window`` the server's window
/// (else *fallbackWindow*, always so for a provider's count). The parts are
/// estimated from *messages* (what was sent) at about four bytes a token,
/// fitted down to the total when they overshoot it; ``other`` is what they leave over: tool schemas, chat
/// formatting. Null when *count*'s own number is missing.
GAIA_API json measuredContextUsage(const UsageStats& call, const std::vector<Message>& messages,
                                   const std::string& systemPrompt, int fallbackWindow, int replyReserve,
                                   const std::string& model, ContextCount count = ContextCount::Lemonade);

/// The Context & performance panel's rows for a measuredContextUsage() result,
/// as the Python agent sends them on ``final.context``: their tokens add up to ``used``.
GAIA_API json contextCategories(const json& usage);

}  // namespace gaia
