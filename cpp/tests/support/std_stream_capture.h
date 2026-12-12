// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Points this process's stdout or stderr at a terminal or a pipe for a test, so
// code that asks "is this a terminal?" sees a real answer. POSIX only: Windows
// has no pseudo-terminal to open this way.

#pragma once

#ifndef _WIN32

#include <fcntl.h>
#include <poll.h>
#include <unistd.h>

#include <cstdio>
#include <cstdlib>
#include <iostream>
#include <stdexcept>
#include <string>

namespace testsupport {

/// While alive, `fd` (STDOUT_FILENO or STDERR_FILENO) writes to a fresh
/// pseudo-terminal or pipe; take() returns what reached it. Assert only after
/// it is gone: a failed assertion prints to stdout.
class StdStreamCapture {
public:
    enum class Kind { Terminal, Pipe };

    StdStreamCapture(int fd, Kind kind) : fd_(fd) {
        int writeEnd = -1;
        if (kind == Kind::Terminal) {
            read_ = posix_openpt(O_RDWR | O_NOCTTY);
            if (read_ < 0 || grantpt(read_) != 0 || unlockpt(read_) != 0)
                throw std::runtime_error("cannot open a pseudo-terminal");
            writeEnd = open(ptsname(read_), O_RDWR | O_NOCTTY);
        } else {
            int ends[2];
            if (pipe(ends) != 0) throw std::runtime_error("cannot open a pipe");
            read_ = ends[0];
            writeEnd = ends[1];
        }
        if (writeEnd < 0) throw std::runtime_error("cannot open the capture's write end");
        flushAll();
        saved_ = dup(fd_);
        dup2(writeEnd, fd_);
        close(writeEnd);
    }

    ~StdStreamCapture() {
        flushAll();
        dup2(saved_, fd_);
        close(saved_);
        close(read_);
    }

    StdStreamCapture(const StdStreamCapture&) = delete;
    StdStreamCapture& operator=(const StdStreamCapture&) = delete;

    /// Everything written so far. Keep what a test writes short: the writer
    /// blocks once the buffer fills, and nothing reads it until here.
    std::string take() {
        flushAll();
        std::string out;
        char buf[4096];
        pollfd p{read_, POLLIN, 0};
        while (poll(&p, 1, 100) > 0 && (p.revents & POLLIN)) {
            const ssize_t n = read(read_, buf, sizeof buf);
            if (n <= 0) break;
            out.append(buf, static_cast<size_t>(n));
        }
        return out;
    }

private:
    static void flushAll() {
        std::cout.flush();
        std::cerr.flush();
        std::fflush(nullptr);
    }

    int fd_;
    int saved_ = -1;
    int read_ = -1;
};

}  // namespace testsupport

#endif  // !_WIN32
