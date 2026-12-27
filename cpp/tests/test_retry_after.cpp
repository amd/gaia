// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Retry-After parsing and the wait it feeds: exact numbers, no clock, no
// randomness. The agent's retry loop is covered in test_agent_resilience.cpp.

#include <gtest/gtest.h>

#include <ctime>
#include <optional>
#include <string>

#include "../src/retry_after.h"

using gaia::retry::retryAfterSeconds;
using gaia::retry::retryWaitMs;

namespace {

// 2026-01-01 00:00:00 UTC, fixed so date parsing is deterministic.
std::time_t fixedNow() {
    std::tm t{};
    t.tm_year = 2026 - 1900;
    t.tm_mon = 0;
    t.tm_mday = 1;
    t.tm_hour = 0;
    t.tm_min = 0;
    t.tm_sec = 0;
    return gaia::retry::timegmUtc(&t);
}

}  // namespace

TEST(RetryAfter, DelaySeconds) {
    EXPECT_EQ(retryAfterSeconds("7", fixedNow()), 7);
    EXPECT_EQ(retryAfterSeconds(" 120 ", fixedNow()), 60) << "capped at a minute";
    EXPECT_EQ(retryAfterSeconds("0", fixedNow()), 0) << "zero means retry now";
}

TEST(RetryAfter, DelaySecondsAreCapped) {
    EXPECT_EQ(retryAfterSeconds("300", fixedNow()), gaia::retry::kMaxWaitSec);
    EXPECT_EQ(retryAfterSeconds("999999999999999999999", fixedNow()),
              gaia::retry::kMaxWaitSec);
}

TEST(RetryAfter, ACallerMayAllowALongerWait) {
    EXPECT_EQ(retryAfterSeconds("300", fixedNow(), 900), 300);
    EXPECT_EQ(retryAfterSeconds("999999999999999999999", fixedNow(), 900), 900);
    EXPECT_EQ(retryAfterSeconds("Thu, 01 Jan 2026 00:05:00 GMT", fixedNow(), 900), 300);
    EXPECT_EQ(retryAfterSeconds("Thu, 01 Jan 2026 01:00:00 GMT", fixedNow(), 900), 900);
}

TEST(RetryAfter, HttpDateInTheFuture) {
    // IMF-fixdate, what servers actually send.
    EXPECT_EQ(retryAfterSeconds("Thu, 01 Jan 2026 00:00:30 GMT", fixedNow()), 30);
    EXPECT_EQ(retryAfterSeconds("Thu, 01 Jan 2026 01:00:00 GMT", fixedNow()),
              gaia::retry::kMaxWaitSec) << "an hour out is capped";
}

TEST(RetryAfter, HttpDateInThePastMeansNow) {
    EXPECT_EQ(retryAfterSeconds("Wed, 31 Dec 2025 23:59:00 GMT", fixedNow()), 0);
}

TEST(RetryAfter, ObsoleteHttpDateForms) {
    // RFC 850 and asctime are still legal HTTP-date values.
    EXPECT_EQ(retryAfterSeconds("Thursday, 01-Jan-26 00:00:10 GMT", fixedNow()), 10);
    EXPECT_EQ(retryAfterSeconds("Thu Jan  1 00:00:10 2026", fixedNow()), 10);
}

TEST(RetryAfter, InvalidOrMissingIsIgnored) {
    const std::time_t now = fixedNow();
    EXPECT_EQ(retryAfterSeconds("", now), std::nullopt);
    EXPECT_EQ(retryAfterSeconds("   ", now), std::nullopt);
    EXPECT_EQ(retryAfterSeconds("soon", now), std::nullopt);
    EXPECT_EQ(retryAfterSeconds("-5", now), std::nullopt);
    EXPECT_EQ(retryAfterSeconds("Thu, 99 Jan 2026 00:00:00 GMT", now), std::nullopt);
}

TEST(RetryAfter, TrailingTextIsNotAWholeHttpDate) {
    const std::time_t now = fixedNow();
    EXPECT_EQ(retryAfterSeconds("Thu, 01 Jan 2026 00:00:30 GMT extra", now),
              std::nullopt);
    EXPECT_EQ(retryAfterSeconds("30s", now), std::nullopt)
        << "delay-seconds is digits only";
}

TEST(RetryAfter, ImpossibleDatesAreRejected) {
    const std::time_t now = fixedNow();
    EXPECT_EQ(retryAfterSeconds("Thu, 31 Feb 2026 00:00:00 GMT", now),
              std::nullopt) << "get_time accepts it; the calendar does not";
    EXPECT_EQ(retryAfterSeconds("Thu, 01 Jan 2026 24:00:00 GMT", now),
              std::nullopt);
}

TEST(RetryAfter, AWeekdayThatDoesNotMatchTheDateIsRejected) {
    // 1 Jan 2026 is a Thursday.
    EXPECT_EQ(retryAfterSeconds("Fri, 01 Jan 2026 00:00:30 GMT", fixedNow()),
              std::nullopt);
    EXPECT_EQ(retryAfterSeconds("Thu, 01 Jan 2026 00:00:30 GMT", fixedNow()), 30)
        << "the right weekday still parses";
}

TEST(RetryAfter, TheLeapDayIsARealDate) {
    std::tm t{};
    t.tm_year = 2024 - 1900;
    t.tm_mon = 1;
    t.tm_mday = 28;
    t.tm_hour = 23;
    t.tm_min = 59;
    t.tm_sec = 40;
    const std::time_t now = gaia::retry::timegmUtc(&t);
    EXPECT_EQ(retryAfterSeconds("Thu, 29 Feb 2024 00:00:10 GMT", now), 30);
}

TEST(RetryAfter, MissingHeaderKeepsTheExponentialBackoff) {
    const std::optional<int> none;
    EXPECT_EQ(retryWaitMs(1, none, 0.0), 2000);
    EXPECT_EQ(retryWaitMs(2, none, 0.0), 4000);
    EXPECT_EQ(retryWaitMs(3, none, 0.0), 8000);
    EXPECT_EQ(retryWaitMs(4, none, 0.0), 16000);
    EXPECT_EQ(retryWaitMs(5, none, 0.0), 30000);
    EXPECT_EQ(retryWaitMs(6, none, 0.0), 30000) << "backoff stops at 30s";
    EXPECT_EQ(retryWaitMs(9, none, 0.0), 30000);
}

TEST(RetryAfter, TheServerAskWinsOverTheBackoff) {
    EXPECT_EQ(retryWaitMs(6, 5, 0.0), 5000);
    EXPECT_EQ(retryWaitMs(1, 0, 0.0), 0);
}

TEST(RetryAfter, TheWaitIsCappedEvenWithFullJitter) {
    // Regression: jitter was added after the cap, so the longest wait was 65s.
    EXPECT_EQ(retryWaitMs(1, gaia::retry::kMaxWaitSec, 0.0),
              gaia::retry::kMaxWaitSec * 1000);
    EXPECT_EQ(retryWaitMs(1, gaia::retry::kMaxWaitSec, 1.0),
              gaia::retry::kMaxWaitSec * 1000);
    EXPECT_EQ(retryWaitMs(9, gaia::retry::kMaxWaitSec, 0.5),
              gaia::retry::kMaxWaitSec * 1000);
}

TEST(RetryAfter, JitterIsBounded) {
    const std::optional<int> none;
    // A quarter of the wait, and never more than five seconds of it.
    EXPECT_EQ(retryWaitMs(1, none, 1.0) - retryWaitMs(1, none, 0.0), 500);
    EXPECT_EQ(retryWaitMs(6, none, 1.0) - retryWaitMs(6, none, 0.0),
              gaia::retry::kMaxJitterMs);
    // Out-of-range draws are clamped, never negative and never past the spread.
    EXPECT_EQ(retryWaitMs(1, none, -1.0), retryWaitMs(1, none, 0.0));
    EXPECT_EQ(retryWaitMs(1, none, 2.0), retryWaitMs(1, none, 1.0));
}
