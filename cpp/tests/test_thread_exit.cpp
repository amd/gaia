// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// A thread_local object's destructor runs while its thread's storage is still there.
// MinGW's runtime frees the storage first; src/mingw_thread_exit.cpp puts that right.

#include <gtest/gtest.h>

#include <atomic>
#include <thread>

namespace {

std::atomic<int> destroyed{0};
std::atomic<int> storageAlreadyGone{0};

// Storage that was freed is made afresh on the next use, so it reads 0 again.
thread_local int marker = 0;

struct ReadsMarkerOnExit {
    ~ReadsMarkerOnExit() {
        ++destroyed;
        if (marker != 42) ++storageAlreadyGone;
    }
    void use() { marker = 42; }
};

}  // namespace

TEST(ThreadExit, AThreadLocalsDestructorRunsBeforeItsStorageIsFreed) {
    constexpr int kThreads = 20;
    destroyed = 0;
    storageAlreadyGone = 0;
    for (int i = 0; i < kThreads; ++i) {
        std::thread([] {
            thread_local ReadsMarkerOnExit object;
            object.use();
        }).join();
    }
    EXPECT_EQ(destroyed.load(), kThreads);
    EXPECT_EQ(storageAlreadyGone.load(), 0);
}
