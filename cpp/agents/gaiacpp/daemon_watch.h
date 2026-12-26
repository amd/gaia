// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Tells the sidecar when the GAIA daemon that started it is gone. The daemon
// stops its agents on a clean shutdown; one that was killed can't, and would
// leave them running with nothing to stop them. The Python agent's twin is
// src/gaia/sidecar/parent_watch.py.

#pragma once

#include <condition_variable>
#include <functional>
#include <mutex>
#include <string>
#include <thread>

namespace gaia {

class DaemonWatch {
public:
    /// Watch the process @p pid names (GAIA_DAEMON_PID's value); "" watches nothing.
    /// @p onGone runs once, on the watch's own thread.
    /// Throws std::runtime_error when @p pid is not a process id, can't be watched,
    /// or is already gone.
    DaemonWatch(const std::string& pid, std::function<void()> onGone);
    ~DaemonWatch();
    DaemonWatch(const DaemonWatch&) = delete;
    DaemonWatch& operator=(const DaemonWatch&) = delete;

private:
    bool gone() const;

    long long pid_ = 0;
#ifdef _WIN32
    void* process_ = nullptr;  // held open, so the id can't pass to another process
#else
    bool child_ = false;  // the daemon started us itself, so losing it shows as a new parent
#endif
    std::mutex mu_;
    std::condition_variable cv_;
    bool stopping_ = false;
    std::thread thread_;
};

}  // namespace gaia
