// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <algorithm>
#include <array>
#include <set>
#include <string>
#include <thread>
#include <vector>

#include <gaia/secure_random.h>

using namespace gaia;

TEST(SecureRandom, FillsEveryLengthAndWritesNothingPastIt) {
    for (size_t n = 0; n <= 64; ++n) {
        // Guard bytes either side; whether the fill really changes the middle is checked over many tries.
        std::vector<unsigned char> buf(n + 16, 0xA5);
        bool changed = n == 0;
        for (int attempt = 0; attempt < 20 && !changed; ++attempt) {
            std::fill(buf.begin() + 8, buf.begin() + 8 + static_cast<std::ptrdiff_t>(n), 0xA5);
            secureRandomBytes(buf.data() + 8, n);
            changed = std::any_of(buf.begin() + 8, buf.begin() + 8 + static_cast<std::ptrdiff_t>(n),
                                  [](unsigned char b) { return b != 0xA5; });
        }
        EXPECT_TRUE(changed) << "length " << n << " was never filled";
        for (size_t i = 0; i < 8; ++i) {
            EXPECT_EQ(buf[i], 0xA5) << "length " << n << " wrote before the buffer";
            EXPECT_EQ(buf[n + 8 + i], 0xA5) << "length " << n << " wrote past the buffer";
        }
    }
    secureRandomBytes(nullptr, 0);  // nothing to fill, nothing touched
}

TEST(SecureRandom, EveryByteOfAFillVaries) {
    // A source that leaves one position fixed (a short word, a stuck byte) shows here.
    for (size_t n : {size_t{1}, size_t{3}, size_t{4}, size_t{5}, size_t{16}, size_t{33}}) {
        std::vector<std::set<unsigned char>> seen(n);
        for (int round = 0; round < 64; ++round) {
            std::vector<unsigned char> buf(n);
            secureRandomBytes(buf.data(), n);
            for (size_t i = 0; i < n; ++i) seen[i].insert(buf[i]);
        }
        for (size_t i = 0; i < n; ++i) {
            EXPECT_GT(seen[i].size(), 8u) << "byte " << i << " of " << n << " took " << seen[i].size() << " values in 64 fills";
        }
    }
}

TEST(SecureRandom, TwoCallsDiffer) {
    std::array<unsigned char, 32> a{}, b{};
    secureRandomBytes(a.data(), a.size());
    secureRandomBytes(b.data(), b.size());
    EXPECT_NE(a, b);
    EXPECT_NE(secureRandomHex(32), secureRandomHex(32));
}

// Loose enough never to flake: each bound is many standard deviations from what a fair source gives.
TEST(SecureRandom, AHundredThousandBytesLookRandom) {
    std::vector<unsigned char> buf(100000);
    secureRandomBytes(buf.data(), buf.size());
    std::array<int, 256> count{};
    size_t zeroRun = 0, longestZeroRun = 0, equalRun = 1, longestEqualRun = 1;
    for (size_t i = 0; i < buf.size(); ++i) {
        ++count[buf[i]];
        zeroRun = buf[i] == 0 ? zeroRun + 1 : 0;
        longestZeroRun = (std::max)(longestZeroRun, zeroRun);
        equalRun = i > 0 && buf[i] == buf[i - 1] ? equalRun + 1 : 1;
        longestEqualRun = (std::max)(longestEqualRun, equalRun);
    }
    // A failing hardware source hands back a whole zero word of eight bytes; five in a row by
    // chance is about one run in ten million.
    EXPECT_LT(longestZeroRun, 5u) << "a run of " << longestZeroRun << " zero bytes";
    EXPECT_LT(longestEqualRun, 6u);
    // About 391 of each value, standard deviation about 20.
    for (int v = 0; v < 256; ++v) {
        EXPECT_GT(count[v], 200) << "byte value " << v << " is rare";
        EXPECT_LT(count[v], 600) << "byte value " << v << " is common";
    }
}

TEST(SecureRandom, HexHasTheLengthAndAlphabetAskedFor) {
    EXPECT_EQ(secureRandomHex(0), "");
    for (size_t digits = 1; digits <= 65; ++digits) {
        const std::string s = secureRandomHex(digits);
        EXPECT_EQ(s.size(), digits);
        EXPECT_EQ(s.find_first_not_of("0123456789abcdef"), std::string::npos) << s;
    }
    // Every digit takes every value, the odd last one included.
    for (size_t digits : {size_t{16}, size_t{7}}) {
        std::vector<std::set<char>> seen(digits);
        for (int i = 0; i < 400; ++i) {
            const std::string s = secureRandomHex(digits);
            for (size_t k = 0; k < digits; ++k) seen[k].insert(s[k]);
        }
        for (size_t k = 0; k < digits; ++k) EXPECT_EQ(seen[k].size(), 16u) << "digit " << k << " of " << digits;
    }
}

TEST(SecureRandom, TenThousandIdsNeverRepeatOrComeOutZero) {
    std::set<std::string> ids;
    for (int i = 0; i < 10000; ++i) {
        const std::string id = secureRandomHex(16);
        EXPECT_NE(id, "0000000000000000");
        EXPECT_TRUE(ids.insert(id).second) << id << " came twice";
    }
}

TEST(SecureRandom, ManyThreadsDrawAtOnce) {
    std::vector<std::thread> threads;
    std::vector<std::vector<std::string>> drawn(8);
    for (size_t t = 0; t < drawn.size(); ++t) {
        threads.emplace_back([&drawn, t] {
            for (int i = 0; i < 2000; ++i) drawn[t].push_back(secureRandomHex(16));
        });
    }
    for (auto& th : threads) th.join();
    std::set<std::string> all;
    for (const auto& ids : drawn) all.insert(ids.begin(), ids.end());
    EXPECT_EQ(all.size(), drawn.size() * 2000);
}
