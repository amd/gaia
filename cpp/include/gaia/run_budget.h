// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// One turn's run budget: a token limit and a deadline (AgentConfig::maxTurnTokens /
// maxTurnSeconds). Experimental: the names here may change in a later release.

#pragma once

#include <atomic>
#include <string>

#include "gaia/export.h"

namespace gaia {

/// Counts a turn's tokens against a limit and watches its deadline. The first limit
/// reached is latched, so the turn reports one reason however it is asked. Every
/// method is safe from any thread; one Turn is open at a time.
class GAIA_API RunBudget {
public:
    enum class Stop { None, Tokens, Time };

    /// @throws std::invalid_argument when `maxTokens` is negative or `maxSeconds`
    ///         is not a number from 0 to 1e9 (0 = no limit for either).
    static void validate(long long maxTokens, double maxSeconds);

    /// The result's "stop_reason" for `stop`: "token_limit_reached", "time_limit_reached", or "".
    static const char* reason(Stop stop);

    /// "Stopped at the turn's token limit of N" (or time limit of N s); "" for Stop::None.
    static std::string describe(Stop stop, long long maxTokens, double maxSeconds);

    /// Opens the budget for one turn, whole; closing it clears the limits and the latch.
    class GAIA_API Turn {
    public:
        Turn(RunBudget& budget, long long maxTokens, double maxSeconds);
        ~Turn();
        Turn(const Turn&) = delete;
        Turn& operator=(const Turn&) = delete;

    private:
        RunBudget& budget_;
    };

    /// Count tokens (input plus output) spent on the turn, by its agent or by a helper working for it.
    /// A negative count is ignored.
    void addTokens(long long n) {
        if (n > 0) tokens_ += n;
    }
    long long tokens() const { return tokens_.load(); }

    /// True once a limit is latched or the deadline has passed (which latches Stop::Time).
    bool stopped() const;

    /// True once tokens() reaches the token limit. Latches nothing: the caller
    /// latches Stop::Tokens unless a user's stop got there first.
    bool tokensSpent() const;

    /// Name `stop` as what ended the turn, unless a limit is already latched.
    /// Does nothing outside a turn.
    void latch(Stop stop) const;

    /// The limit that stopped the turn, as latched.
    Stop stop() const { return static_cast<Stop>(stop_.load()); }

private:
    mutable std::atomic<int> stop_{0};
    std::atomic<bool> open_{false};         // a Turn is alive
    std::atomic<long long> deadlineNs_{0};  // steady_clock ns; 0 = no limit
    std::atomic<long long> tokenLimit_{0};  // 0 = no limit
    std::atomic<long long> tokens_{0};
};

}  // namespace gaia
