// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// How long to wait before retrying a model call: the server's Retry-After when
// it sent one, else the capped exponential backoff, plus a bounded random
// spread so parallel runs do not retry in lockstep. Header-only and free of
// clocks or randomness so the C++ tests can pin exact numbers.

#pragma once

#include <algorithm>
#include <cctype>
#include <cstdlib>
#include <ctime>
#include <iomanip>
#include <optional>
#include <sstream>
#include <string>

namespace gaia {
namespace retry {

//: Longest wait any source can ask for, in seconds. A headless run should give
//: up rather than hang for minutes because one endpoint is busy.
constexpr int kMaxWaitSec = 60;

//: The most jitter adds, in milliseconds, and the share of the wait it may be.
constexpr int kMaxJitterMs = 5000;

inline std::string trim(const std::string& s) {
    const auto first = s.find_first_not_of(" \t\r\n");
    if (first == std::string::npos) return {};
    const auto last = s.find_last_not_of(" \t\r\n");
    return s.substr(first, last - first + 1);
}

inline std::time_t timegmUtc(std::tm* t) {
#ifdef _WIN32
    return _mkgmtime(t);
#else
    return timegm(t);
#endif
}

inline void gmtimeUtc(std::time_t at, std::tm* out) {
#ifdef _WIN32
    gmtime_s(out, &at);
#else
    gmtime_r(&at, out);
#endif
}

//: Seconds a Retry-After value asks for, capped at kMaxWaitSec, or nullopt when
//: it is neither delay-seconds nor a whole, real HTTP-date (RFC 7231 section
//: 7.1.1.1). A date already past means retry now: 0.
inline std::optional<int> retryAfterSeconds(const std::string& raw, std::time_t now) {
    const std::string value = trim(raw);
    if (value.empty()) return std::nullopt;
    const bool digits = std::all_of(value.begin(), value.end(), [](unsigned char c) {
        return std::isdigit(c) != 0;
    });
    if (digits) {
        const long long secs = std::strtoll(value.c_str(), nullptr, 10);
        return static_cast<int>(std::min<long long>(secs, kMaxWaitSec));
    }
    for (const char* format : {"%a, %d %b %Y %H:%M:%S GMT",   // IMF-fixdate
                               "%A, %d-%b-%y %H:%M:%S GMT",   // RFC 850
                               "%a %b %d %H:%M:%S %Y"}) {    // asctime
        std::tm when{};
        std::istringstream in(value);
        in >> std::get_time(&when, format);
        if (in.fail()) continue;
        in >> std::ws;
        if (!in.eof()) continue;  // trailing text: not a whole HTTP-date
        if (when.tm_mon < 0 || when.tm_mon > 11 || when.tm_mday < 1 ||
            when.tm_mday > 31 || when.tm_hour < 0 || when.tm_hour > 23 ||
            when.tm_min < 0 || when.tm_min > 59 || when.tm_sec < 0 || when.tm_sec > 60) {
            continue;
        }
        std::tm asked = when;  // timegm normalizes its argument in place
        const std::time_t at = timegmUtc(&asked);
        std::tm back{};
        gmtimeUtc(at, &back);
        // get_time range-checks nothing: without this, 31 Feb would become 3 Mar.
        // The weekday is checked too: "Fri, 01 Jan 2026" names a day that date is not.
        if (back.tm_year != when.tm_year || back.tm_mon != when.tm_mon ||
            back.tm_mday != when.tm_mday || back.tm_hour != when.tm_hour ||
            back.tm_min != when.tm_min ||
            (back.tm_sec != when.tm_sec && when.tm_sec != 60) ||
            back.tm_wday != when.tm_wday) {
            continue;
        }
        const long long diff = static_cast<long long>(at) - static_cast<long long>(now);
        return diff <= 0 ? 0 : static_cast<int>(std::min<long long>(diff, kMaxWaitSec));
    }
    return std::nullopt;
}

//: Milliseconds to wait before retry number `retry` (1-based).
//: `retryAfter` is the server's request in seconds, which wins over the
//: backoff; `jitter01` is a random number in [0, 1], so the tests can pass 0
//: and 1 to pin the bounds.
inline int retryWaitMs(int retry, std::optional<int> retryAfter, double jitter01) {
    const int baseSec = retryAfter
                            ? std::min(*retryAfter, kMaxWaitSec)
                            : std::min(30, 2 << std::min(std::max(retry - 1, 0), 4));
    const int baseMs = baseSec * 1000;
    const int spreadMs = std::min(kMaxJitterMs, baseMs / 4);
    const int waitMs =
        baseMs + static_cast<int>(std::clamp(jitter01, 0.0, 1.0) * static_cast<double>(spreadMs));
    // The cap holds after the jitter too, or a 60s Retry-After would wait 65.
    return std::min(waitMs, kMaxWaitSec * 1000);
}

}  // namespace retry
}  // namespace gaia
