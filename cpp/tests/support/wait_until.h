// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Wait for something to happen instead of sleeping a fixed time and hoping it did.

#pragma once

#include <gtest/gtest.h>

#include <chrono>
#include <string>
#include <thread>

namespace testsupport {

/// How long a wait may take before it fails. Only a broken run ever reaches it, so it is generous:
/// a loaded CI runner must never be the reason a wait gives up.
inline constexpr std::chrono::milliseconds kWaitTimeout{30000};

/// Polls `pred` until it holds or `timeout` passes. Fails naming `what` never happened, so
/// `ASSERT_TRUE(waitUntil(...))` reads as the event the test waited for.
template <typename Pred>
::testing::AssertionResult waitUntil(Pred&& pred, const std::string& what,
                                     std::chrono::milliseconds timeout = kWaitTimeout,
                                     std::chrono::milliseconds poll = std::chrono::milliseconds(5)) {
    const auto start = std::chrono::steady_clock::now();
    const auto deadline = start + timeout;
    while (!pred()) {
        if (std::chrono::steady_clock::now() >= deadline) {
            if (pred()) break;
            return ::testing::AssertionFailure() << "waited " << timeout.count() << " ms for " << what
                                                 << ", and it never happened";
        }
        std::this_thread::sleep_for(poll);
    }
    return ::testing::AssertionSuccess();
}

/// Waits for an httplib::Server (or anything with is_running()) to accept connections.
template <typename Server>
::testing::AssertionResult waitListening(const Server& server,
                                         std::chrono::milliseconds timeout = kWaitTimeout) {
    return waitUntil([&] { return server.is_running(); }, "the test server to start listening", timeout,
                     std::chrono::milliseconds(1));
}

}  // namespace testsupport
