// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Memory upkeep: after a finished turn, gaiacpp queues what the turn said and
// did; while no chat has a turn open, the tool host's memory builtin
// (python -m gaia.toolhost --builtin memory) decides what of it to keep, with
// the Python agent's own guards, in the memory.db both share. gaiacpp decides
// when a job may run; the host decides what is kept.
//
// A chat turn that starts mid-job stops it through a cancel file the host
// watches, never by stopping the host, so memory stays open and nothing is cut
// off halfway. The host process is started for one Lemonade server, with that
// server and gaiacpp's key for it in its environment, so the Python agent's
// own rule sends the key there and nowhere else; another server gets a new
// host.
//
// The same host recalls the procedures the Python agent learned when a turn
// starts, as gaiapy does per turn: only memory's code knows which embedder
// made their vectors.

#pragma once

#include <atomic>
#include <chrono>
#include <cstdint>
#include <deque>
#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <thread>
#include <vector>

#include <nlohmann/json.hpp>

namespace gaia {

class SkillToolHost;
class ToolRegistry;

/// One finished turn waiting for memory upkeep.
struct UpkeepTurn {
    std::string sessionId;
    std::string userInput;  // the user's own words, without any context framed around them
    std::string answer;
    nlohmann::json toolCalls = nlohmann::json::array();  // {tool, arguments, result[, error]}, non-memory tools
    std::string saidAt;                                   // ISO 8601, when the turn began
    std::optional<std::int64_t> eraseCount;               // the store's erase counter as the turn began
    bool userForgot = false;                              // the user's own forget removed something this turn
    std::vector<std::string> savedIds;                    // rows this turn's remember / update_memory wrote
    std::string context = "global";
    std::string folder;   // the chat's folder: which workspace a project fact belongs to
    std::string modelId;  // the chat's model, which reads it
    bool lessonsDone = false;  // its tool calls were already replayed, so a resumed job skips them
    // What recall() put in the turn ({id, tools}) and the person's answers to its approval prompts
    // ([tool, approved]): counted on those procedures, as gaiapy counts them.
    nlohmann::json procedures = nlohmann::json::array();
    nlohmann::json decisions = nlohmann::json::array();
    bool outcomeDone = false;
    // Asked again just before the job runs: false once the chat's memory was switched off or made private.
    std::function<bool()> stillAllowed;
};

class MemoryUpkeep {
public:
    /// The model server a job's model call goes to.
    struct Server {
        std::string baseUrl;
        std::string apiKey;  // gaiacpp's key for baseUrl; goes only into that server's host
        bool operator==(const Server& o) const { return baseUrl == o.baseUrl && apiKey == o.apiKey; }
    };
    /// Sends one gaia/memory/* request to the host and returns its result. Throws when it fails.
    using Request = std::function<nlohmann::json(const std::string& method, const nlohmann::json& params)>;

    enum class Outcome {
        Idle,         // nothing was waiting
        Saved,        // the job ran; the counts are in the detail
        Interrupted,  // a chat started: the turn went back to the front of the queue
        Dropped,      // memory was switched off, or the chat made private, since the turn ended,
                      // or its model is a cloud provider's own endpoint, whose key the host never gets
        Failed,       // the host or the model could not do it; the turn is not tried again
    };

    static constexpr std::size_t kMaxQueued = 4;   // gaiapy's EXTRACTION_QUEUE_MAX
    static constexpr std::size_t kMinWords = 5;    // gaiapy's MIN_EXTRACTION_WORDS
    static constexpr std::size_t kMaxToolCalls = 50;  // the host keeps fewer for extraction
    static constexpr int kIdleSeconds = 3;         // gaiapy's EXTRACTION_IDLE_S
    static constexpr int kRecallWaitSeconds = 5;   // how long a turn waits for memory to be free or open
    static constexpr int kExitWaitSeconds = 15;    // gaiapy's EXTRACTION_EXIT_WAIT_S
    static constexpr int kHostTimeoutSeconds = 180;

    /// Runs jobs in `python -m gaia.toolhost --builtin memory`. `busy` is true while a chat has
    /// a turn open: a job's model call then stops, and the turn waits for the next quiet spell.
    MemoryUpkeep(std::string python, std::function<bool()> busy);
    /// For tests: jobs go to `request`. `cancelPath` is the file a stopped job is told to look for.
    MemoryUpkeep(Request request, std::function<bool()> busy, std::string cancelPath = {});
    ~MemoryUpkeep();
    MemoryUpkeep(const MemoryUpkeep&) = delete;
    MemoryUpkeep& operator=(const MemoryUpkeep&) = delete;

    /// Whether `userInput` is long enough to say something worth keeping.
    static bool worthKeeping(const std::string& userInput);

    /// Queues a turn; past kMaxQueued the oldest is dropped. False when it was too short to queue,
    /// though any memory-on turn makes the once-a-session upkeep due, as in gaiapy.
    bool enqueue(UpkeepTurn turn);
    std::size_t queued() const;

    /// Runs the oldest queued turn against `server`.
    Outcome runNext(const Server& server, std::string* detail = nullptr);

    /// gaiapy's once-a-session upkeep (settling contradictions, folding old chats into notes),
    /// due once a memory-on turn has run: Saved when done, Interrupted when a chat stopped it
    /// (it runs again later), Dropped while the model runs in the cloud (it waits for another
    /// model), Idle when it is not due.
    Outcome runTidy(const Server& server, std::string* detail = nullptr);

    /// Runs queued turns in the background while nothing is busy for kIdleSeconds.
    void start(std::function<Server()> server);
    /// Lets the job in flight finish and runs what is still queued, busy or not, for up to
    /// `seconds` in all; a model call still running then is stopped. Returns how many turns
    /// were left unsaved.
    std::size_t drain(int seconds);

    /// The learned procedures that match `goal`, for a turn about to start: {prompt, procedures}.
    /// Waits up to `wait` for memory to be free and open on `server`; past it, or when memory
    /// fails, says why on stderr and returns nothing, and the turn runs without them. A memory
    /// not yet open is opened in the background, so the next turn has it.
    std::optional<nlohmann::json> recall(const Server& server, const std::string& model, const std::string& goal,
                                         bool privateChat,
                                         std::chrono::milliseconds wait = std::chrono::seconds(kRecallWaitSeconds));
    /// Opens memory on `server` in the background now, so a first turn's recall finds it open.
    void prepare(const Server& server, const std::string& model);

    /// The file whose appearance stops a job's model call.
    const std::string& cancelPath() const { return cancelPath_; }

    /// Whether a job may send this server its turns: not a cloud provider's own endpoint.
    static bool serverAllowed(const std::string& baseUrl);

private:
    void loop();
    bool interrupted() const;
    void signalCancel();
    void openOnce(const Server& server);
    void open(const Server& server, const std::string& model);  // throws when memory can't open
    void useServer(const Server& server);  // a host for `server`, started fresh when it changed
    /// Sends one job request with the cancel file the host watches, dropped when interrupted().
    nlohmann::json requestStoppable(const std::string& method, nlohmann::json params);
    bool tidyDue() const;
    bool openFor(const Server& server, const std::string& model) const;  // under hostMu_
    void openWanted();  // the loop's: opens what prepare() or recall() asked for

    std::string python_;
    std::unique_ptr<ToolRegistry> registry_;
    // Held by whoever uses the host: the upkeep thread's jobs, and a turn's recall.
    mutable std::recursive_timed_mutex hostMu_;
    std::unique_ptr<SkillToolHost> host_;  // under hostMu_, like hostServer_ and openFor_
    std::optional<Server> hostServer_;
    Request request_;
    std::function<bool()> busy_;
    std::function<Server()> server_;

    mutable std::mutex mu_;
    std::deque<UpkeepTurn> queue_;
    std::string cancelPath_;
    std::atomic<bool> quit_{false};    // the background loop starts no further job
    std::atomic<bool> kill_{false};    // only on destruction without a drain: the host is stopped
    std::atomic<bool> opening_{false}; // gaia/memory/open in flight: past the drain's deadline it is stopped
    bool openTried_ = false;           // the upkeep thread's own, like those below
    std::string openFor_;              // the model memory was opened for on the current host, "" if none
    bool tidyDone_ = false;
    std::string tidyHeldFor_;          // the cloud model the tidy last waited on
    std::string tidyModel_;            // under mu_: the last memory-on turn's model
    std::optional<std::pair<Server, std::string>> wantOpen_;  // under mu_: a server and model to open
    std::atomic<bool> draining_{false};  // a drain runs even while a chat is busy, until its deadline
    std::atomic<std::chrono::steady_clock::rep> drainEnds_{0};
    std::thread thread_;
};

/// One turn's tool record for memory upkeep, as gaiapy's _record_tool_call keeps it.
nlohmann::json upkeepToolCall(const std::string& tool, const nlohmann::json& args, const std::string& result,
                              const std::string& error);

}  // namespace gaia
