// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Events the host hands an agent: a finished background job, a changed file,
// fresh state. Not user input, and framed so the model can tell.

#pragma once

#include <condition_variable>
#include <cstddef>
#include <deque>
#include <functional>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include "gaia/export.h"

namespace gaia {

struct AgentEvent {
    std::string source;
    std::string payload;
};

/// Thread-safe queue of events for one Agent. The Agent owns it through a
/// shared_ptr, so background work can keep posting after the Agent is gone:
/// those posts return false instead of touching freed memory.
class GAIA_API EventInbox {
public:
    /// Posts beyond this many waiting events are refused (post() returns false);
    /// nothing already queued is ever dropped.
    static constexpr size_t kMaxPending = 64;
    /// Longer payloads are cut at a UTF-8 boundary and end with a truncation marker.
    static constexpr size_t kMaxPayloadBytes = 4096;
    /// A source is 1-64 characters of [A-Za-z0-9._:/-].
    static constexpr size_t kMaxSourceBytes = 64;
    /// Opening line of every event message.
    static const std::string kHeader;

    /// Queue an event. Returns false when the queue is full or the Agent is
    /// destroyed. Throws std::invalid_argument for a malformed source.
    /// Invalid UTF-8 in the payload becomes U+FFFD. Safe from any thread,
    /// from a tool, and from the ready callback.
    bool post(const std::string& source, const std::string& payload);

    bool hasPending() const;
    size_t pendingCount() const;

    /// Remove and return the waiting events, oldest first, for a host that
    /// handles them without a turn.
    std::vector<AgentEvent> take();

    /// Called with no lock held when events are waiting and no turn will pick
    /// them up: on a post to an empty queue while no turn runs, and when a turn
    /// ends with events still queued. It runs on the posting thread or on the
    /// thread finishing the turn, so it must only schedule work (it must not
    /// run a turn itself) and must not throw: an exception ends the program.
    void setReadyCallback(std::function<void()> cb);

    /// The user-role message text that carries `events` to the model. Payloads
    /// are entity-escaped (&, <, >) so none can close its block or open another.
    static std::string frame(const std::vector<AgentEvent>& events);

    /// True when `text` begins with kHeader.
    static bool isFramed(const std::string& text);

private:
    friend class Agent;
    void openTurn();
    void closeTurn();
    /// Put back events a failed turn took, ahead of any posted since.
    void restore(std::vector<AgentEvent> events);
    /// Refuse further posts, drop what's queued, and wait out callbacks
    /// running on other threads.
    void close();
    void fire(std::unique_lock<std::mutex>& lock);

    mutable std::mutex mu_;
    std::condition_variable callbacksDone_;
    std::deque<AgentEvent> queue_;
    std::function<void()> onReady_;
    std::vector<std::thread::id> inCallback_;
    bool turnOpen_ = false;
    bool closed_ = false;
};

}  // namespace gaia
