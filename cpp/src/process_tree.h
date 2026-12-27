// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#ifndef _WIN32

#include <sys/types.h>

#include <vector>

namespace gaia {

/// A running process, with its start time so a recycled pid is never mistaken for it.
struct ProcessId {
    pid_t pid = 0;
    unsigned long long startTime = 0;
};

/// Every process below `root` by parent chain, at any session or group. Empty where /proc is missing.
std::vector<ProcessId> processDescendants(pid_t root);

/// SIGKILLs each still-running process that started at the recorded time.
void killProcesses(const std::vector<ProcessId>& processes);

/// Stops `root`'s descendants until none appear, then SIGKILLs them, root's group and root.
/// The caller still reaps root.
void killProcessTree(pid_t root);

}  // namespace gaia

#endif
