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
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include "gaia/export.h"

namespace gaia {

struct AgentEvent {
    std::string source;
    std::string payload;
    /// Delivered once already, in a turn that ended without answering it and whose
    /// messages stayed in the history; the model is told it is the same event.
    bool redelivered = false;
};

/// Thread-safe queue of events for one Agent. The Agent owns it through a
/// shared_ptr, so background work can keep posting after the Agent is gone:
/// those posts return false instead of touching freed memory.
class GAIA_API EventInbox : public std::enable_shared_from_this<EventInbox> {
public:
    /// The most events held at once: those waiting plus those the running turn took
    /// and may put back. A post beyond it is refused (post() returns false); nothing
    /// already queued is ever dropped.
    static constexpr size_t kMaxPending = 64;
    /// Longer payloads are cut at a UTF-8 boundary and end with a truncation marker.
    static constexpr size_t kMaxPayloadBytes = 4096;
    /// A source is 1-64 characters of [A-Za-z0-9._:/-].
    static constexpr size_t kMaxSourceBytes = 64;
    /// Opening line of every event message.
    static const std::string kHeader;

    /// Queue an event. Returns false when the queue is full or the Agent is
    /// destroyed. Once another Agent has adopted this one's events, a post goes
    /// to that Agent while it lives. Throws std::invalid_argument for a malformed source.
    /// Invalid UTF-8 in the payload becomes U+FFFD. Safe from any thread,
    /// from a tool, and from the ready callback.
    bool post(const std::string& source, const std::string& payload);

    bool hasPending() const;

    /// Move every event waiting in `from` to the back of this queue as it is,
    /// for a host replacing one agent with another. Calls no ready callback,
    /// and is not held to kMaxPending. A turn still running on `from` hands the
    /// events it holds to this queue too, ahead of the rest, if it ends without
    /// answering them (while this inbox is alive and owned by a shared_ptr).
    void adopt(EventInbox& from);

    /// Called with no lock held when a new event is waiting and no turn will
    /// pick it up: on the first post while no turn runs since the last turn
    /// ended (or ever), and when a turn ends with events posted during it still
    /// queued. Events a turn took back because it ended without an answer don't
    /// call it; the turn's error or status says so, and the next post does. It
    /// runs on the posting thread or on the thread finishing the turn, so it
    /// must only schedule work and must not throw: an
    /// exception ends the program. Destroying the agent waits for a callback
    /// running on another thread, so don't destroy it while holding a lock that
    /// callback takes.
    void setReadyCallback(std::function<void()> cb);

    /// The user-role message text that carries `events` to the model. Payloads
    /// are entity-escaped (&, <, >) so none can close its block or open another.
    static std::string frame(const std::vector<AgentEvent>& events);

    /// True when `text` begins with kHeader.
    static bool isFramed(const std::string& text);

private:
    friend class Agent;
    friend struct EventInboxPeer;  // tests
    size_t pendingCount() const;
    /// `forTurn`: a turn took them and closeTurn() follows, so they count against kMaxPending until then.
    std::vector<AgentEvent> take(bool forTurn = false);
    void openTurn();
    /// Put `unanswered` back ahead of anything posted since, without waking the host for them.
    /// `shown`: the turn's messages, these events among them, were kept in the history.
    void closeTurn(std::vector<AgentEvent> unanswered, bool shown);
    /// Refuse further posts, drop what's queued, and wait out callbacks
    /// running on other threads.
    void close();
    void fire(std::unique_lock<std::mutex>& lock);
    /// Events a turn on a replaced inbox put back: to the front, or on to this one's own heir.
    void inherit(std::vector<AgentEvent> events);

    mutable std::mutex mu_;
    std::condition_variable callbacksDone_;
    std::deque<AgentEvent> queue_;
    std::function<void()> onReady_;
    std::vector<std::thread::id> inCallback_;
    int turnsOpen_ = 0;
    size_t inTurn_ = 0;      // taken by the running turn, which may put them back
    bool hostTold_ = false;  // the callback ran for waiting work since the last turn ended
    bool closed_ = false;
    std::weak_ptr<EventInbox> heir_;  // the inbox that adopted this one's events
};

}  // namespace gaia
