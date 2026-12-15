// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/run_budget.h"

#include <chrono>
#include <sstream>
#include <stdexcept>

namespace gaia {

namespace {
long long steadyNowNs() {
    return std::chrono::duration_cast<std::chrono::nanoseconds>(
               std::chrono::steady_clock::now().time_since_epoch())
        .count();
}
}  // namespace

void RunBudget::validate(long long maxTokens, double maxSeconds) {
    if (maxTokens < 0)
        throw std::invalid_argument("maxTurnTokens must be >= 0 (0 = no limit), got " + std::to_string(maxTokens));
    // Bounded so the deadline can't overflow the clock; a billion seconds is over 30 years.
    if (!(maxSeconds >= 0.0 && maxSeconds <= 1e9))
        throw std::invalid_argument("maxTurnSeconds must be a number from 0 (no limit) to 1e9, got " +
                                    std::to_string(maxSeconds));
}

const char* RunBudget::reason(Stop stop) {
    return stop == Stop::Tokens ? "token_limit_reached" : stop == Stop::Time ? "time_limit_reached" : "";
}

std::string RunBudget::describe(Stop stop, long long maxTokens, double maxSeconds) {
    if (stop == Stop::Tokens) return "Stopped at the turn's token limit of " + std::to_string(maxTokens);
    if (stop != Stop::Time) return "";
    std::ostringstream seconds;
    seconds << maxSeconds;
    return "Stopped at the turn's time limit of " + seconds.str() + " s";
}

RunBudget::Turn::Turn(RunBudget& budget, long long maxTokens, double maxSeconds) : budget_(budget) {
    budget_.stop_.store(0);
    budget_.tokens_.store(0);
    budget_.tokenLimit_.store(maxTokens);
    budget_.deadlineNs_.store(maxSeconds > 0 ? steadyNowNs() + static_cast<long long>(maxSeconds * 1e9) : 0);
    budget_.open_.store(true);
}

RunBudget::Turn::~Turn() {
    budget_.open_.store(false);  // first: see latch()
    budget_.deadlineNs_.store(0);
    budget_.tokenLimit_.store(0);
    budget_.stop_.store(0);
}

bool RunBudget::stopped() const {
    if (stop() != Stop::None) return true;
    const long long deadline = deadlineNs_.load();
    if (deadline == 0 || steadyNowNs() < deadline) return false;
    latch(Stop::Time);
    return true;
}

bool RunBudget::tokensSpent() const {
    const long long limit = tokenLimit_.load();
    return limit > 0 && tokens_.load() >= limit;
}

void RunBudget::latch(Stop stop) const {
    if (!open_.load()) return;
    int none = 0;
    stop_.compare_exchange_strong(none, static_cast<int>(stop));
    // A check that began as the turn closed must not leave its latch for the idle agent.
    if (!open_.load()) stop_.store(0);
}

}  // namespace gaia
