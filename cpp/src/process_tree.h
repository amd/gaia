// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#ifdef _WIN32
#include "win_utf8.h"

namespace gaia {

/// A job whose processes, and all they start, end when its last handle closes, so also when this
/// process ends in any way. Null when Windows refuses; GetLastError() says why.
HANDLE killOnCloseJob();

}  // namespace gaia

#else

#include <sys/types.h>

#include <string>
#include <vector>

namespace gaia {

namespace detail {

/// The fields of /proc/<pid>/stat used to identify a process or a finished program.
struct ProcStat {
    pid_t pid = 0;
    pid_t ppid = 0;
    unsigned long long startTime = 0;
    bool zombie = false;
};

bool parseProcStat(pid_t pid, const std::string& line, ProcStat& out);

}  // namespace detail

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
