// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "daemon_watch.h"

#include <algorithm>
#include <chrono>
#include <stdexcept>
#include <utility>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#else
#include <cerrno>
#include <signal.h>
#include <unistd.h>
#endif

namespace gaia {

namespace {
constexpr std::chrono::seconds kPoll{2};
#ifdef _WIN32
constexpr long long kMaxPid = 0xffffffffLL;
#else
constexpr long long kMaxPid = 0x7fffffffLL;
#endif
}

DaemonWatch::DaemonWatch(const std::string& pid, std::function<void()> onGone) {
    if (pid.empty()) return;
    const bool digits = pid.size() <= 10 && std::all_of(pid.begin(), pid.end(), [](char c) { return c >= '0' && c <= '9'; });
    pid_ = digits ? std::stoll(pid) : 0;
    if (pid_ <= 0 || pid_ > kMaxPid) {
        throw std::runtime_error("GAIA_DAEMON_PID is \"" + pid + "\", which is not a process id. The GAIA daemon sets it "
                                 "when it starts this agent; unset it to run gaiacpp by hand.");
    }
#ifdef _WIN32
    process_ = OpenProcess(SYNCHRONIZE, FALSE, static_cast<DWORD>(pid_));
    if (!process_ && GetLastError() != ERROR_INVALID_PARAMETER) {
        throw std::runtime_error("Can't watch the GAIA daemon (pid " + pid + "): Windows error " +
                                 std::to_string(GetLastError()) + ". Run gaiacpp as the same user as the daemon.");
    }
#else
    child_ = getppid() == static_cast<pid_t>(pid_);
#endif
    if (gone()) {
#ifdef _WIN32
        if (process_) CloseHandle(process_);
#endif
        throw std::runtime_error("The GAIA daemon (pid " + pid + ") that started this agent is already gone, so the "
                                 "agent is not starting. Start GAIA again.");
    }
    thread_ = std::thread([this, onGone = std::move(onGone)] {
        std::unique_lock<std::mutex> lock(mu_);
        while (!cv_.wait_for(lock, kPoll, [this] { return stopping_; })) {
            if (!gone()) continue;
            lock.unlock();
            onGone();
            return;
        }
    });
}

DaemonWatch::~DaemonWatch() {
    {
        std::lock_guard<std::mutex> lock(mu_);
        stopping_ = true;
    }
    cv_.notify_all();
    if (thread_.joinable()) thread_.join();
#ifdef _WIN32
    if (process_) CloseHandle(process_);
#endif
}

bool DaemonWatch::gone() const {
#ifdef _WIN32
    return !process_ || WaitForSingleObject(process_, 0) == WAIT_OBJECT_0;
#else
    if (child_) return getppid() != static_cast<pid_t>(pid_);
    return kill(static_cast<pid_t>(pid_), 0) != 0 && errno == ESRCH;
#endif
}

}  // namespace gaia
