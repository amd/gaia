// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// A check program that never finishes on its own: it counts into heartbeat.txt beside
// itself every 20 ms, for up to two minutes, so a test can tell it was killed.

#include <chrono>
#include <filesystem>
#include <fstream>
#include <thread>

int main(int argc, char** argv) {
    if (argc < 1) return 2;
    const std::filesystem::path beat = std::filesystem::u8path(argv[0]).parent_path() / "heartbeat.txt";
    for (long n = 1; n <= 6000; ++n) {
        std::ofstream(beat, std::ios::trunc) << n;
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
    }
    return 0;
}
