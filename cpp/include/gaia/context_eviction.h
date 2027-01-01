// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Evict stale tool results from the request sent to the model, before the
// window fills. The Python harness's twin is gaia/agents/base/context_eviction.py:
// both take their limits as shares of the window the model is loaded with and
// read the same GAIA_EVICT_* variables as absolute overrides.

#pragma once

#include <string>
#include <unordered_map>
#include <vector>

#include "gaia/export.h"
#include "gaia/types.h"

namespace gaia {

/// Start evicting once the measured prompt passes this share of the window.
inline constexpr double kEvictThresholdFraction = 0.5;
/// ...and holds at least this share of it beyond the instructions and tools, which clearing can't shrink.
inline constexpr double kEvictWorkFraction = 0.25;
/// Evict only when the batch frees this share: a cache break must pay for itself. The same
/// share at every window, as in Python: at 16K a bigger batch plus the keep budget leaves
/// almost no room for message overhead next to the small-model load and the reply reserve.
inline constexpr double kEvictMinBatchFraction = 0.15;
/// Recent steps stay whole only up to this share of the threshold; the latest always does.
inline constexpr double kEvictKeepBudgetOfThreshold = 0.5;

struct EvictionLimits {
    long threshold = 0;
    long minBatch = 0;
    long keepBudget = 0;
};

/// The limits for a `window`-token model; a positive override replaces its share. The keep
/// budget is half the threshold, so an explicit threshold alone behaves like a smaller window.
/// Throws std::invalid_argument when the window is not a positive count.
GAIA_API EvictionLimits evictionLimits(int window, long thresholdTokens = 0, long minBatchTokens = 0);

/// Token estimate for text the backend has not measured (3.6 characters a token).
GAIA_API long estimateTokens(const std::string& text);

/// "off", "on" or "auto"; anything else throws std::invalid_argument naming `source`.
GAIA_API std::string parseContextEvictionMode(const std::string& value, const std::string& source);

/// Whether eviction runs: on/off as said; auto is on for a local model and, for a
/// hosted one, only when its cached/uncached input price ratio is known and at least 0.1.
GAIA_API bool resolveContextEviction(const std::string& mode, const std::string& modelId, bool hosted);

/// The tokens a request may take in a `window`-token model once room for the reply is kept.
GAIA_API long requestRoom(int window, int replyTokens);

/// Applies GAIA_CONTEXT_EVICTION, GAIA_EVICT_THRESHOLD, GAIA_EVICT_KEEP and
/// GAIA_EVICT_MIN_BATCH to `cfg`; a malformed value throws std::invalid_argument.
GAIA_API void applyContextEvictionEnv(AgentConfig& cfg);

/// The text a result's message holds after the "[Result from X]: " prefix, if any.
GAIA_API size_t resultBodyOffset(const Message& m);

/// Whether `m` is a tool result: a tool message, or one replayed from history as text.
GAIA_API bool isToolResultMessage(const Message& m);

/// Whether a result body is already a stub left by eviction or the overflow retry.
GAIA_API bool isEvictedStub(const std::string& body);

/// Per-turn eviction state: which results arrived at which step.
class GAIA_API ContextEvictor {
public:
    ContextEvictor(int keepSteps, long thresholdTokens, long minBatchTokens);

    /// The indices of the results to evict at the head of `step`, oldest first, or none.
    /// `liveTokens` is the last measured prompt; `window` the loaded window in tokens; `fixedTokens` the
    /// part of the prompt no clearing can shrink. An explicit threshold is used as given.
    std::vector<size_t> select(const std::vector<Message>& messages, int step, long liveTokens, int window,
                               long fixedTokens = 0);

    /// For a model whose cached input is too cheap to clear early: the results to evict so a request of
    /// `requestTokens` fits `roomTokens`, oldest first, or none while it fits. Clears down to half the
    /// room, so the prompt cache breaks seldom. The newest step's results go only when nothing else is
    /// enough, and its last one never does. With a `windowTokens`, a request that still fits that window
    /// is left alone unless the batch is worth a cache break.
    std::vector<size_t> selectToFit(const std::vector<Message>& messages, int step, long requestTokens,
                                    long roomTokens, int windowTokens = 0);

private:
    struct Live {
        size_t index;
        int age;
        long tokens;
    };
    /// The results that may be evicted, oldest first; a result is dated the first time it is seen.
    std::vector<Live> evictable(const std::vector<Message>& messages, int step);

    int keepSteps_;
    long thresholdTokens_;
    long minBatchTokens_;
    std::unordered_map<std::string, int> resultStep_;
};

}  // namespace gaia
