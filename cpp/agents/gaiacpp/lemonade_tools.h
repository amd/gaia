// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// lemonade_models, lemonade_load, lemonade_make_collection: what the local model server holds,
// one more model into its memory, and a named group of models.

#pragma once

#include <functional>
#include <optional>
#include <string>
#include <vector>

#include <gaia/lemonade_client.h>
#include <gaia/types.h>

namespace gaia {

struct LemonadeHost {
    std::function<LemonadeClient&()> client;                ///< The agent's own client.
    std::function<std::string()> chatModel;                 ///< The model the agent answers with.
    std::function<std::optional<double>()> freeMemoryGb;    ///< This PC's free memory; empty when unknown.
};

/// What the choice to load one model rests on, as the server reported it.
struct LemonadeLoadFacts {
    json model;       ///< Its /models entry.
    json health;      ///< The /health reply.
    json hardware;    ///< The /system-info reply; null when it could not be read.
    bool thisPc = true;
    std::optional<double> freeGb;
    std::string chatModel;
};

/// Why loading that model now could push out one already in memory, or not fit; "" when it is safe.
/// Lemonade makes room by unloading, and clears its memory when a load fails, so both are refused here.
std::string lemonadeLoadRefusal(const LemonadeLoadFacts& facts);

/// The answer to a lemonade_load or lemonade_make_collection call that cannot go ahead, read before
/// anyone is asked to approve it. Empty for one that can, and for any other tool.
std::optional<json> lemonadePreCheck(const LemonadeHost& host, const std::string& tool, const json& args);

std::vector<ToolInfo> lemonadeTools(LemonadeHost host);

}  // namespace gaia
