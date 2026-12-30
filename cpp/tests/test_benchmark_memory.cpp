// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <sstream>
#include <stdexcept>

#include "../benchmarks/bench_utils.h"

TEST(BenchmarkMemory, ReadsResidentPagesOnly) {
    std::istringstream status("VmSize: 50000 kB\nVmRSS: 11708 kB\n");
    EXPECT_EQ(bench::MemoryTracker::readRssKb(status, "VmRSS:"), 11708);
    std::istringstream rollup(
        "00400000-7ffff000 ---p 00000000 00:00 0  [rollup]\n"
        "Rss:               11708 kB\n"
        "Pss:                9100 kB\n");
    EXPECT_EQ(bench::MemoryTracker::readRssKb(rollup, "Rss:"), 11708);
}

TEST(BenchmarkMemory, RejectsMissingOrInvalidRss) {
    for (const auto* text : {"", "VmRSS: 11192 kB\n", "Pss: 128 kB\n", "Rss: bad kB\n",
                             "Rss: 0 kB\n", "Rss: -4 kB\n", "Rss: 10 MB\n"}) {
        SCOPED_TRACE(text);
        std::istringstream rollup(text);
        EXPECT_THROW(bench::MemoryTracker::readRssKb(rollup, "Rss:"), std::runtime_error);
    }
}

TEST(BenchmarkMemory, RejectsUnreadableRollup) {
    std::istringstream rollup;
    rollup.setstate(std::ios::failbit);
    EXPECT_THROW(bench::MemoryTracker::readRssKb(rollup, "Rss:"), std::runtime_error);
}

#if defined(__linux__)
TEST(BenchmarkMemory, ReadsTheRunningProcess) {
    EXPECT_GT(bench::MemoryTracker::getCurrentRssKb(), 0);
}
#endif
