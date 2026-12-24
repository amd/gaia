// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <cerrno>
#include <chrono>
#include <condition_variable>
#include <cstdlib>
#include <functional>
#include <memory>
#include <mutex>
#include <streambuf>
#include <string>
#include <thread>
#include <utility>

#ifdef _WIN32
#include <windows.h>
#else
#include <unistd.h>
#endif

namespace gaia {

/// Stdin for a mode whose loop blocks on it. Once `stopped` returns true the input ends, even
/// while a read is waiting, so the loop finishes as it does when the client closes the pipe.
/// The process exits with 143 when it is still there `grace` later.
class StoppableStdin final : public std::streambuf {
public:
    StoppableStdin(std::function<bool()> stopped, std::chrono::seconds grace) : stopped_(stopped) {
        // Both outlive this object: a read that is waiting can't be interrupted.
        std::thread([s = state_] { readOnDemand(*s); }).detach();
        std::thread([s = state_, stopped = std::move(stopped), grace] {
            while (!stopped()) std::this_thread::sleep_for(std::chrono::milliseconds(50));
            {
                std::lock_guard<std::mutex> lock(s->mu);
                s->ended = true;
            }
            s->changed.notify_all();
            std::this_thread::sleep_for(grace);
            std::_Exit(143);
        }).detach();
    }

protected:
    int_type underflow() override {
        std::unique_lock<std::mutex> lock(state_->mu);
        // Asked directly too: the thread that wakes a waiting read notices a stop a moment later.
        if (state_->ended || stopped_()) return traits_type::eof();
        if (at_ == text_.size()) {
            state_->wanted = true;
            state_->changed.notify_all();
            state_->changed.wait(lock, [this] { return state_->ended || !state_->wanted; });
            if (state_->ended || stopped_()) return traits_type::eof();
            text_ = std::move(state_->text);
            at_ = 0;
        }
        // One line at a time, so a stop is seen before the next message is taken.
        const size_t newline = text_.find('\n', at_);
        const size_t end = newline == std::string::npos ? text_.size() : newline + 1;
        setg(text_.data() + at_, text_.data() + at_, text_.data() + end);
        at_ = end;
        return traits_type::to_int_type(*gptr());
    }

private:
    struct State {
        std::mutex mu;
        std::condition_variable changed;
        bool wanted = false;
        bool ended = false;
        std::string text;
    };

    // Reads only when asked: on Windows a child process that starts while stdin is being read can hang.
    static void readOnDemand(State& s) {
        std::string chunk(65536, '\0');
        for (;;) {
            {
                std::unique_lock<std::mutex> lock(s.mu);
                s.changed.wait(lock, [&s] { return s.wanted || s.ended; });
                if (s.ended) return;
            }
            const size_t got = readSome(chunk);
            {
                std::lock_guard<std::mutex> lock(s.mu);
                s.text.assign(chunk, 0, got);
                s.wanted = false;
                if (got == 0) s.ended = true;
            }
            s.changed.notify_all();
        }
    }

    // Straight from the system: a read through the C library would hold its lock on stdin and block exit.
    static size_t readSome(std::string& into) {
#ifdef _WIN32
        DWORD got = 0;
        const HANDLE in = GetStdHandle(STD_INPUT_HANDLE);
        return ReadFile(in, into.data(), static_cast<DWORD>(into.size()), &got, nullptr) ? got : 0;
#else
        ssize_t got = 0;
        do {
            got = ::read(STDIN_FILENO, into.data(), into.size());
        } while (got < 0 && errno == EINTR);
        return got > 0 ? static_cast<size_t>(got) : 0;
#endif
    }

    std::function<bool()> stopped_;
    std::shared_ptr<State> state_ = std::make_shared<State>();
    std::string text_;
    size_t at_ = 0;
};

}  // namespace gaia
