// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Helpers both gaiacpp transports (the HTTP sidecar and the stdio server) use.

#pragma once

#include <chrono>
#include <cstddef>
#include <string>

#include <nlohmann/json.hpp>

#include <gaia/secure_random.h>

namespace gaia::wire {

/// One-line JSON for the wire; invalid UTF-8 is replaced rather than thrown on.
inline std::string dumps(const nlohmann::json& j) {
    return j.dump(-1, ' ', false, nlohmann::json::error_handler_t::replace);
}

/// @p n hex digits from the OS generator, for ids nobody may guess, such as a confirmation's.
inline std::string randomHex(size_t n) { return secureRandomHex(n); }

/// An approval wait in words: "10 minutes", "1 second", "200 ms".
inline std::string waitWords(std::chrono::milliseconds wait) {
    const long long ms = wait.count();
    auto unit = [](long long n, const char* word) { return std::to_string(n) + " " + word + (n == 1 ? "" : "s"); };
    if (ms > 0 && ms % 60000 == 0) return unit(ms / 60000, "minute");
    if (ms > 0 && ms % 1000 == 0) return unit(ms / 1000, "second");
    return std::to_string(ms) + " ms";
}

}  // namespace gaia::wire
