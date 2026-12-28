// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Model capability registry — the C++ mirror of Python's model table.
//
// SOURCE OF TRUTH: ``MODELS`` in ``src/gaia/llm/lemonade_client.py``.
// This file is a hand-maintained mirror of the ``model_id`` -> ``tool_calling``
// column of that table. When a model is added, removed, or has its
// ``tool_calling`` flag flipped in Python, mirror the change here in the same
// commit. ``tests/unit/test_cpp_model_registry_mirror.py`` fails when the two
// tables differ.

#pragma once

#include <functional>
#include <map>
#include <optional>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include "gaia/export.h"

namespace gaia {

/// One row of the mirrored capability table.
struct ModelCapability {
    std::string modelId;
    bool toolCalling;
};

/// The mirrored table, in the same order as Python's ``MODELS``.
GAIA_API const std::vector<ModelCapability>& knownModels();

/// Return true when ``modelId`` is known to support native OpenAI
/// ``tools`` / ``tool_calls`` against the configured server.
///
/// Ports Python's ``is_tool_calling_model`` with ONE deliberate divergence:
/// Python returns ``True`` for an unknown model id (its Tier-0 testing covered
/// every Lemonade GGUF build). The C++ framework is documented to run against
/// *any* OpenAI-compatible server — llama.cpp, Ollama, vLLM — where an
/// unrecognised model id says nothing about tool-calling support. Guessing
/// "yes" there sends a ``tools`` array to a server that may reject it or
/// silently ignore it. Unknown therefore resolves to ``false``: the model keeps
/// the prompt-JSON path that works everywhere, and a caller who knows better
/// opts in explicitly with ``AgentConfig::nativeToolCalls =
/// NativeToolCalls::Always``.
GAIA_API bool isToolCallingModel(const std::string& modelId);

/// What the table says about ``modelId``, or nothing when it is not listed.
/// An agent with a server to ask (Agent::processQuery) settles an unlisted
/// model from the server's own catalog, or a llama.cpp server's /props, instead
/// of assuming "no".
GAIA_API std::optional<bool> knownToolCalling(const std::string& modelId);

/// What a llama.cpp server's ``/props`` says about native tool calls:
/// ``chat_template_caps.supports_tools`` when it is a boolean, else whether
/// ``chat_template`` uses a ``tools`` variable. Nothing when it says neither,
/// so an agent keeps its no-tools default for a server that reports nothing.
GAIA_API std::optional<bool> propsToolCalling(const nlohmann::json& props);

/// The download size in GB of a model whose download is larger than what it
/// loads, since Lemonade lists the smaller figure; 0 for every other model.
/// Mirrors ``size_gb`` of the ``MODELS`` entries that set ``ram_gb``.
GAIA_API double knownDownloadGb(const std::string& modelId);

/// The smallest context window GAIA loads ``modelId`` with, or 0 for a model it
/// does not list. Mirrors ``min_ctx_size`` in Python's ``MODELS``.
GAIA_API int knownMinContext(const std::string& modelId);

/// Whether ``modelId`` runs with thinking on, sent as
/// ``chat_template_kwargs.enable_thinking`` on every request. Mirrors
/// ``thinking`` in Python's ``MODELS`` and matches ids the way Python does:
/// case-insensitive, with or without a ``user.`` prefix. Nothing for a model
/// whose template has no such switch, so the request carries none.
GAIA_API std::optional<bool> knownThinking(const std::string& modelId);

/// Whether ``modelId`` thinks on the first reply of a turn (and after a
/// mid-turn follow-up) even when ``knownThinking`` is false. Mirrors
/// ``think_first_reply`` in Python's ``MODELS``.
GAIA_API bool knownThinkFirstReply(const std::string& modelId);
/// Whether ``modelId`` runs with thinking on when ``reasoningEffort`` is sent
/// on the request, mirroring Python's ``requested_thinking``. Models without
/// the ``enable_thinking`` switch still return nothing; for models with the
/// switch, a non-empty ``reasoningEffort`` overrides the default ("off" is
/// false, any other level is true) so the switch never contradicts the effort.
GAIA_API std::optional<bool> knownThinking(const std::string& modelId,
                                           const std::string& reasoningEffort);

/// The thinking levels ``modelId`` takes as a request's ``reasoning_effort``, or
/// none for a model that offers no choice. Mirrors ``thinking_levels`` in Python's
/// ``MODELS``.
GAIA_API const std::vector<std::string>& knownThinkingLevels(const std::string& modelId);

/// The sampling ``modelId``'s card publishes for the mode it runs in (temperature,
/// top_p, top_k, min_p and penalties), or nothing for a model without a profile.
/// Mirrors ``MODEL_SAMPLING_PROFILES`` in Python and picks the mode the way
/// ``CardSampling.select`` does: ``enableThinking`` when provided, else the
/// ``knownThinking`` choice, else the model's default.
GAIA_API std::optional<nlohmann::json> knownSampling(
    const std::string& modelId,
    std::optional<bool> enableThinking = std::nullopt);

/// True for a small model: no prose copy of the tool list and none of
/// ``compactWithheldTools``, so every step re-reads a shorter prompt. ``small`` in
/// ``models`` of ``src/gaia/harness_modes.json``, compiled in as
/// ``model_limits.inc`` by ``util/sync_harness_modes.py``. An unlisted model gets
/// no small prompt, and a text-only twin follows its original.
GAIA_API bool isCompactModel(const std::string& modelId);

/// The parts (``pictures``, ``helpers``, ...) automatic leaves out for ``modelId`` whatever
/// this PC's RAM, from the same table.
GAIA_API const std::vector<std::string>& partsNotOffered(const std::string& modelId);

/// Whether ``modelId`` is offered ``part``.
GAIA_API bool modelOffersPart(const std::string& modelId, const std::string& part);

/// The tools each part owns in gaiacpp. A part with no tools here (``email``) is absent.
GAIA_API const std::map<std::string, std::vector<std::string>>& partTools();

/// Tools a compact model goes without beside its parts: each has a shell or file-tool
/// equivalent, and their schemas cost every step.
GAIA_API const std::vector<std::string>& compactWithheldTools();

using ToolAvailable = std::function<bool(const std::string&)>;

/// Why gaiacpp can't run a skill that requires `toolsRequired`, as the model is to tell the
/// user, or "" when it can. `imageModelSet` gives a model that isn't offered pictures the
/// image tools back, as the agent does.
GAIA_API std::string skillUnavailableReason(const std::string& skillName,
                                            const std::vector<std::string>& toolsRequired,
                                            const std::string& modelId, bool picturesLimited,
                                            bool imageModelSet, const ToolAvailable& available = {});

/// Apply the model's defaults when there is no session to query.
GAIA_API std::string skillUnavailableReason(const std::string& skillName,
                                            const std::vector<std::string>& toolsRequired,
                                            const std::string& modelId, bool imageModelSet);

/// Describe the tools missing from this session and any parts left out for its model.
GAIA_API std::string unavailableFeaturesPrompt(const std::string& modelId,
                                               const std::vector<std::string>& notOffered,
                                               const ToolAvailable& available, bool picturesOff, bool helpersOff);

/// For clients that only specify whether a compact prompt includes picture tools.
GAIA_API std::string unavailableFeaturesPrompt(const std::string& modelId, bool compact,
                                               bool imageModelSet, const ToolAvailable& available);

} // namespace gaia
