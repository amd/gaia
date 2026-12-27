// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The stdio protocol the GAIA terminal UI speaks to its agent child, so
// `gaiacpp --stdio` can be that child. Contract:
// tests/fixtures/stdio/gaia_stdio_wire.json.
//
// stdin, one line each: a plain query, {"gaia_query": "..."}, or
// {"gaia_control": verb, ...}. Controls are read on their own thread so an
// approval answer or a cancel lands while a turn is running.
//
// stdout, JSON Lines of canonical events, with exactly one terminal event
// (final or error) per query. Nothing else is written there.

#pragma once

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <deque>
#include <functional>
#include <iosfwd>
#include <memory>
#include <mutex>
#include <optional>
#include <set>
#include <string>
#include <thread>
#include <vector>

#include <gaia/json_event_handler.h>
#include <gaia/security.h>
#include <gaia/types.h>
#include <gaia/visible_text.h>

#include "session_files.h"

namespace gaia {

class GaiaAgent;

struct StdioOptions {
    bool apiRequest = false;  // one isolated structured request, no terminal commands
    bool fullAccess = false;   // approval prompts off
    bool workspace = false;
    bool acceptEdits = false;  // file edits inside editRoots run without asking
    bool autoMode = false;     // GAIA checks each gated call and asks about the ones it flags
    bool preApproveTools = false;  // GAIA_AUTO_APPROVE_TOOLS; full access, which goes further, wins while on
    bool questions = false;    // live host opted into question_answer controls
    bool dev = false;          // step-by-step status lines
    bool reasoningDeltas = false;  // also send `reasoning` events (acp's thought chunks)
    std::string agentVersion;
    std::vector<std::string> editRoots;  // empty = the working directory
    bool memory = true;                  // false = the memory dump says memory is off
    std::string memoryPath;              // empty = MemoryStore::defaultPath()
    // What --native-tools asked for; a model switch falls back to it.
    NativeToolCalls nativeTools = NativeToolCalls::Auto;
    // Effort set explicitly at launch; empty means read config.json's per model (applySavedEffort).
    std::string launchEffort;
    // The window each model starts from when nobody set one; 0 = one was set at launch
    // (--ctx-size, GAIA_CONTEXT_SIZE, the settings file) and every model keeps it. A local
    // model's own size (localWindowFor) replaces it.
    int unsetWindow = 0;
    std::ostream* log = nullptr;  // diagnostics; null = std::cerr
    // Whether anyone can still read stdout. Asked once stdin has closed, so a
    // host that left stops the work at once; unset = stdout is trusted until a
    // write to it fails.
    std::function<bool()> hostAlive;
    // Leave the process the moment the host is known to be gone, without
    // waiting for a model call or a tool that cannot be interrupted.
    bool exitWhenHostGone = false;
    // The terminal UI answers within its own 10 minutes; this only fires when nobody can.
    std::chrono::milliseconds confirmTimeout = std::chrono::minutes(15);
    // --history-file: the SQLite transcript this session replays and adds to; empty = kept in memory only.
    std::string historyFile;
    // --session-kind: also keep a listing beside historyFile, so a host can show and reopen the session.
    std::string sessionKind;
};

/// "fireworks" or "amd" for a cloud model Lemonade routes to, "" for a local one.
std::string cloudProviderOf(const std::string& modelId);

/// Point `cfg` at `modelId` the way this transport runs it: cloud models call
/// tools natively, and the answer streams only on a turn whose tool calls are native.
void applyStdioModel(AgentConfig& cfg, const std::string& modelId, NativeToolCalls launchMode, bool cloud = false);

/// Ids of the chat models this agent's server can run now.
/// @throws std::runtime_error when its model list is unusable.
json switchableChatModels(GaiaAgent& agent);

/// The working directory in UTF-8, the spelling editIsInside() reads.
std::string workingFolderUtf8();

/// Resolve a grant once. Empty means missing, relative or too broad for workspace access.
std::string workspaceGrantRoot(const std::string& folder);

/// True when "accept edits" may write `target` without asking: inside one of
/// `roots`, and not somewhere a write changes what runs (.git, a dotfile or
/// dot-folder, a folder on PATH, a file cmd.exe would run in place of a
/// program). A home folder or a drive root never counts as a root.
bool editIsInside(const std::string& target, const std::vector<std::string>& roots);

/// True when `tool` is a file_write or file_edit whose path editIsInside() accepts.
bool acceptsEdit(const std::string& tool, const json& args, const std::vector<std::string>& roots);

/// The call names a project's MCP server list, whose programs a trusted project starts.
/// Auto always asks about it, whatever its check would say.
bool namesMcpServerList(const std::string& tool, const json& args);

class StdioServer {
public:
    StdioServer(GaiaAgent& agent, std::istream& in, std::ostream& out, StdioOptions options);
    /// Waits for the stdin reader, so `in` must reach end of input first.
    ~StdioServer();

    /// Serve until stdin closes, or until the host is gone. Never throws: an
    /// internal error is logged and returned as exit code 1.
    int run();

    /// True once a write to stdout failed: the host left, maybe without closing stdin.
    bool hostGone() const { return hostGone_.load(); }

    /// Every event `type` this server writes.
    static const std::vector<std::string>& eventTypes();
    /// Every `gaia_control` verb of the terminal UI's protocol it acts on.
    static const std::vector<std::string>& controlVerbs();
    /// The verbs only gaiacpp has, for a host that posts events (experimental).
    static const std::vector<std::string>& hostVerbs();
    /// The front-end GAIA_AGENT_SURFACE names, "tui" when unset: a messaging bridge sets "messaging".
    /// Throws std::invalid_argument on a name this agent does not serve.
    static std::string surfaceFromEnv();
    /// Every `tool_decision` answer it accepts.
    static const std::vector<std::string>& decisions();

private:
    struct Item {
        enum Kind { Query, Clear, Stop, Reject, Events, LoadSkill, UnloadSkill, ListTools,
                    ReindexFile, StopWatching } kind;
        std::string text;
        bool cancelled = false;
    };

    /// Write one event line (thread-safe). The library's events come through here too.
    void write(const json& event);
    void pumpStdin();
    /// @throws std::invalid_argument when a field has the wrong type.
    void applyControl(const json& message);
    void cancelInFlightLocked(const std::string& why);
    void refuseOpenApprovals();
    void hostLeft(const std::string& why);
    void watchHost();
    /// Forget the history and this session's "always" grants.
    void clearConversation();
    /// Exactly one terminal event per query, whatever fails. `events`: a turn on
    /// the waiting events instead, or one status when none wait.
    void runQuery(const std::string& query, bool events = false);
    json runApiRequest(const std::string& line);
    bool applyTurnEffort(AgentConfig& cfg) const;
    bool documentControls() const;
    bool apiRequestSeen_ = false;
    /// post_event: hand the agent the event and write one status, queued or refused.
    void postEvent(const json& message);
    /// Tell the host that events wait with no turn to take them; after the terminal event while a query runs.
    void eventsWaiting();
    static json inboxStatus(const std::string& state, const std::string& message);
    json runModelCommand(const std::string& arg);
    json warmUp();
    // Sizes cfg's window to its model when no window was set at launch.
    void resizeUnsetWindow(AgentConfig& cfg, bool cloud) const;
    json memoryDump();
    json switchableModels();
    ToolConfirmResult decide(const std::string& tool, const json& args,
                             const std::function<ToolConfirmResult()>& ask);
    /// The terminal UI's folder prompt: true when the user let `path` in.
    bool askForPath(const std::string& path);
    ToolConfirmResult askToRead(const std::vector<std::string>& files, const std::string& grant);
    /// Whether the user said no to `path`, or to a place it is in, in this turn.
    bool declinedThisTurn(const std::string& path) const;
    json statusEvent();
    std::ostream& log();
    /// One update of the session's listing. A failure is said on the wire and in the log, never thrown:
    /// the listing is a convenience, and losing the event it follows would hang the host.
    void listing(const std::function<void(SessionIndex&)>& update);
    /// Saves the turn that just ran: the messages the agent kept after the first `before`.
    void recordTurn(size_t before);

    GaiaAgent& agent_;
    std::istream& in_;
    std::ostream& out_;
    StdioOptions options_;
    std::mutex outMutex_;
    std::mutex logMutex_;
    std::atomic<bool> hostGone_{false};
    std::thread reader_;

    std::mutex mutex_;
    std::condition_variable queueCv_;
    std::deque<Item> queue_;

    std::unique_ptr<SessionTranscript> transcript_;
    std::unique_ptr<SessionIndex> index_;
    std::atomic<bool> listingFailing_{false};

    // Owned by the agent as its output handler: the events and the approval wait.
    JsonEventOutputHandler* events_ = nullptr;

    // Permission state, shared between the turn thread and the stdin reader.
    std::shared_ptr<AllowedToolsStore> grants_;
    bool fullAccess_;
    bool acceptEdits_;
    bool auto_;
    // What the person typed here: queries and answers. Never tool, file, page or event text.
    std::vector<std::string> said_;
    AutoVerdict reviewInAuto(const std::string& tool, const json& args, bool warned);
    bool workspace_;
    std::condition_variable doneCv_;
    std::condition_variable questionCv_;
    std::string questionId_;
    std::optional<std::string> reply_;
    bool interactiveQuery_ = false;
    json askQuestion(const json& args, const json& card, std::chrono::milliseconds wait);
    bool inFlight_ = false;  // a query was taken off the queue and has no terminal event yet
    bool waitingOwed_ = false;  // events were left waiting while a query was in flight
    bool finished_ = false;
    bool inputClosed_ = false;
    std::atomic<bool> cancelled_{false};
    int openCards_ = 0;     // approvals this server let through to a card, for the log
    std::string answered_;  // the last decision a card took, for the log
    std::string readGrant_;  // what "always" covers on the read card being asked
    std::set<std::string> declinedPaths_;  // folder prompts answered no in this turn
};

}  // namespace gaia
