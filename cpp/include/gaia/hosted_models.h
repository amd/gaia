// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Which service answers a model: a local server, or a cloud provider reached
// directly or through Lemonade. One place, so an agent, its failure messages
// and a host's model picker cannot disagree.

#pragma once

#include <stdexcept>
#include <string>
#include <vector>

#include "gaia/export.h"
#include "gaia/lemonade_client.h"
#include "gaia/types.h"

namespace gaia {

/// Fireworks' OpenAI-compatible endpoint, used by `AgentConfig::provider = "fireworks"`.
inline constexpr const char* kFireworksBaseUrl = "https://api.fireworks.ai/inference/v1";

/// The context window a hosted model is given when none was configured.
inline constexpr int kHostedContextSize = kHostedDefaultWindow;

/// The cloud provider a Lemonade model id names ("fireworks", "amd"), or "".
/// Lemonade routes `<provider>.<model>` upstream.
GAIA_API std::string cloudProviderOf(const std::string& modelId);

/// True when chat with this model leaves the machine: a Lemonade cloud id, a
/// bare Fireworks account path, or a known hosted endpoint.
GAIA_API bool isHostedModel(const std::string& modelId, const std::string& baseUrl);

/// Who serves this model, for a failed turn's message: "Fireworks AI", "Anthropic", "AMD
/// LLM Gateway", "Lemonade on this machine" for the default local address, or
/// "The model server at host:port" for an address the caller chose.
GAIA_API std::string modelServiceLabel(const std::string& modelId, const std::string& baseUrl);

/// The chat models in a Lemonade `/models?show_all` catalog that can be
/// switched to now: downloaded local ones and discovered cloud ones, without
/// embedding, image, speech and other non-chat models. Throws
/// std::runtime_error when the catalog has no `data` array.
GAIA_API std::vector<std::string> switchableChatModels(const json& catalog);

/// A hosted provider cannot serve this agent; what() says what to set.
class GAIA_API HostedProviderError : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

/// Apply `cfg.provider` to the rest of the config.
///
///   ""          leave everything as configured
///   "lemonade"  a local model; a cloud model id is refused
///   "fireworks" Fireworks AI directly: its endpoint, FIREWORKS_API_KEY unless
///               a key is configured, native tool calls and a hosted window
///   "amd"       the AMD LLM gateway through Lemonade: the `amd.` id prefix
///               and a hosted window; Lemonade holds the key
///
/// Throws std::invalid_argument for an unknown provider, a missing model or a
/// conflicting model or endpoint, and HostedProviderError when Fireworks
/// has no key. A rejected selection leaves the config unchanged.
GAIA_API void applyProvider(AgentConfig& cfg);

}  // namespace gaia
