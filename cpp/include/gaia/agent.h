// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Core Agent class with state machine and execution loop.
// Ported from Python: src/gaia/agents/base/agent.py
//
// The Agent manages:
//   - LLM conversation via HTTP (OpenAI-compatible API)
//   - Tool registration and execution
//   - Multi-step plan management with state machine
//   - JSON response parsing with fallback strategies
//   - Error recovery and loop detection

#pragma once

#include <atomic>
#include <deque>
#include <exception>
#include <filesystem>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <chrono>
#include <optional>
#include <set>
#include <string>
#include <vector>

#include "agent_events.h"
#include "console.h"
#include "json_utils.h"
#include "lemonade_client.h"
#include "mcp_client.h"
#include "mcp_registry.h"
#include "process.h"
#include "run_budget.h"
#include "security.h"
#include "skill_sets.h"
#include "tool_registry.h"
#include "types.h"
#include "gaia/export.h"

namespace gaia {

namespace detail {
class VisibleFileReads;
struct McpConnection;
class McpStartup;
}

/// Base Agent class providing the core conversation loop and tool execution.
/// Subclass and override registerTools() and getSystemPrompt() for domain agents.
///
/// Mirrors Python Agent class with:
///   - State machine (PLANNING -> EXECUTING_PLAN -> COMPLETION)
///   - processQuery() main loop
///   - JSON parsing with multi-strategy fallback
///   - Error recovery with loop detection
/// Drop <think>…</think> reasoning (and the text before a lone </think>) from a reply.
/// An unclosed <think> is reasoning only when the reply opens with it.
GAIA_API std::string stripReasoning(const std::string& text);

/// Drop tool-call markup a model wrote as text (<tool_call>, <function…>, <parameter…>, their closing
/// tags and what they hold), keeping any prose around it. Text without such markup comes back unchanged.
GAIA_API std::string stripToolCallMarkup(const std::string& text);

/// `text` as the request and answer checks read it: at most `maxBytes` (the start
/// and the end are kept) and no unbroken run of spaces, or of anything else, longer
/// than `maxRun`. A backtracking pattern costs the square of such a run and may run
/// out of stack on it, so the checks never see one. Cuts fall on UTF-8 character boundaries.
GAIA_API std::string textForChecks(const std::string& text, size_t maxBytes = 64 * 1024, size_t maxRun = 256);

/// Runs a tool call on behalf of an Agent (used by multi-chat hosts to guard process-wide state
/// such as the working folder). `tool` is the resolved ToolInfo, or nullptr when the name is
/// unknown or switched off.
using ToolRunner = std::function<json(const ToolInfo* tool, const std::function<json()>& run)>;

/// Taken before each model request (and its load) by a host that runs several agents on one
/// model server: returns a hold on `modelId` for that request, released when destroyed, or
/// null when `cancelled` turned true while it waited.
using ModelGate =
    std::function<std::shared_ptr<void>(const std::string& modelId, const std::function<bool()>& cancelled)>;

/// What kind of failure a model call's exception is, as `gaiacpp -p` reports it in
/// `error_kind`: "model_unreachable" (no answer from the server), "model_missing"
/// (the server lists no such model), "auth" (HTTP 401 or 403), "refused" (Local only
/// blocked a cloud model), "limit" (the reply or time limit, or HTTP 429), or "" when
/// it is none of those. Read from the exception's type and HTTP status, never its text.
GAIA_API std::string errorKindOf(const std::exception& e);

/// A model call's failure in a few fixed words, with the HTTP status when there is one ("the server answered
/// with an error (HTTP 400)"), for a log: never the server's own text.
GAIA_API std::string failureForLog(const std::exception& e);

/// Why a bash_execute command failed, or nullopt when it didn't or `tool` is another tool: a
/// non-zero exit (unless the result marks it expected_exit, as grep's 1 for no match), the time
/// limit, or a stop. The same rule as the Agent UI's tool_result_failed.
GAIA_API std::optional<std::string> shellCommandFailure(const std::string& tool, const json& result);

/// A result the final answer reports that the turn's record doesn't show.
struct ClaimGap {
    enum class Kind {
        NoTestRun,     // no test run on record: a task with no suite, or none run
        Unconfirmed,   // a run whose result can't be read, ran elsewhere, or ran before the last change
        Contradicted,  // a test run after the last change failed, and no later run passed
        NoAction,      // an action claimed as complete never ran; retract that answer
    };
    std::string text;  // for the user: "I couldn't confirm all of this: ..."
    Kind kind = Kind::Unconfirmed;
};

class GAIA_API Agent {
public:
    explicit Agent(const AgentConfig& config = {});
    virtual ~Agent();

    // Non-copyable, non-movable (mutex member prevents move)
    Agent(const Agent&) = delete;
    Agent& operator=(const Agent&) = delete;
    Agent(Agent&&) = delete;
    Agent& operator=(Agent&&) = delete;

    /// Process a user query through the agent loop.
    /// This is the main entry point — mirrors Python Agent.process_query().
    ///
    /// @param userInput The user's query string
    /// @param maxSteps Override max steps (0 = use config default)
    /// @return JSON result with "result" key containing the final answer
    json processQuery(const std::string& userInput, int maxSteps = 0);

    /// VLM convenience overload: text + images in a single user turn.
    /// Images are sent as base64 data-URIs inside an OpenAI-compatible
    /// image_url content part. Stateful and symmetric with the string
    /// overload: history is appended with text-only stripped messages.
    json processQuery(const std::string& userInput,
                      const std::vector<Image>& images,
                      int maxSteps = 0);

    /// Low-level overload: caller composes the turn as a vector of
    /// Messages (which may include pre-set `parts` for mixed content).
    /// The messages are appended to conversationHistory_ (stripped of
    /// image parts on store). Throws std::invalid_argument on empty input.
    json processQuery(const std::vector<Message>& messages, int maxSteps = 0);

    /// Connect to an MCP server and register its tools.
    /// Mirrors Python MCPClientMixin.connect_mcp_server().
    ///
    /// Each discovered tool is registered with ToolPolicy::CONFIRM unless the
    /// server proves it read-only — see mcpToolRequiresConfirmation() in
    /// mcp_client.h. A silentMode agent has no confirm callback, so gated MCP
    /// tools are denied (fail-closed) until one is installed via
    /// setToolConfirmCallback() or the tool is pre-approved in AllowedToolsStore.
    ///
    /// An optional "alwaysAllow" array of globs pre-approves the tools whose own
    /// (unprefixed) names match, for this session only (ToolRegistry::preApprove).
    /// A glob that matches none of the server's tools is a warning, not an error.
    ///
    /// @param name Friendly name for the server
    /// @param config Config with "command" and optional "args"
    /// @return true if connection succeeded
    /// @return true if connection succeeded; false, after printing why, if the server
    ///         could not be started or reached
    /// @throws std::invalid_argument naming the server and the key when the entry itself
    ///         is wrong: "timeout", "alwaysAllow", "command", "args", "env", "type",
    ///         "url" or "headers" of the wrong type or out of range. Nothing is started.
    bool connectMcpServer(const std::string& name, const json& config);

    /// connectMcpServer(), with the reason for a failure in `why`, for a caller whose
    /// user never sees the agent's console.
    bool connectMcpServer(const std::string& name, const json& config, std::string& why);

    /// Connect every server in `registry` that `active` accepts, skipping the
    /// ones marked `"disabled": true`. A server that can't be configured or
    /// reached doesn't stop the others.
    /// @return Why each server that failed is not connected, by id.
    /// @throws MCPRegistryError when the registry's files can't be read at all.
    std::map<std::string, std::string> connectMcpServers(
        const MCPRegistry& registry, const std::function<bool(const std::string&)>& active);

    /// Start the configured servers together. Bad entries throw before any start.
    /// Required servers and headless runs wait for each server's own timeout.
    /// Others still starting after the shared wait can join on the next turn.
    std::map<std::string, std::string> startMcpServers(
        const std::map<std::string, json>& servers,
        std::chrono::milliseconds wait = std::chrono::seconds(3),
        const std::set<std::string>& required = {});
    std::vector<std::string> pendingMcpServers() const;

    /// Adopt completed starts on the agent thread before a tools-only request.
    /// processQuery() already does this at the start of every turn.
    void refreshMcpServers();

    /// Connect to an MCP server named by its configured id, resolving the
    /// launch config through MCPRegistry (`$GAIA_HOME`, else
    /// `$GAIA_CONFIG_DIR`, else `~/.gaia`).
    /// This is what backs a skill declaring `mcp:connect:<id>`.
    ///
    /// Resolution failures throw rather than returning false: an id that
    /// cannot be resolved means the caller asked for capability that is not
    /// there, and silently continuing produces an agent that has quietly lost
    /// its tools. Connection failures keep the connectMcpServer() contract and
    /// return false after printing the error.
    ///
    /// @param id Server id as it appears under "mcpServers" in the config file
    /// @return true if connection succeeded
    /// @throws MCPRegistryError if the id is unknown, no config file exists,
    ///         the config is malformed, or the entry is not launchable.
    bool connectMcpServerById(const std::string& id);

    /// connectMcpServerById() against an explicit registry (tests, embedders
    /// that keep their MCP config somewhere other than the config directory).
    bool connectMcpServerById(const std::string& id, const MCPRegistry& registry);

    /// Disconnect from an MCP server and remove its tools, their "alwaysAllow"
    /// grants and its stored config: a server connected later under the same
    /// name starts from its own config.
    void disconnectMcpServer(const std::string& name);

    /// disconnectMcpServer() for every server.
    void disconnectAllMcp();

    /// Stop the programs behind the MCP servers that run on this PC, to free their
    /// memory while the agent is idle. Their tools stay; the next call to one starts
    /// its server again, without anything it held only in memory. Not during a turn.
    ///
    /// @return the servers stopped
    std::vector<std::string> pauseMcpServers();

    /// Get the tool registry (for inspection/testing).
    const ToolRegistry& tools() const { return tools_; }

    /// Added to the refusal of a call nobody could approve, e.g. the flag that allows it.
    void setUnattendedRemedy(std::string remedy) { tools_.setUnattendedRemedy(std::move(remedy)); }

    /// Set the confirmation callback for CONFIRM-policy tools.
    /// Delegates to ToolRegistry::setConfirmCallback().
    void setToolConfirmCallback(ToolConfirmCallback cb);

    /// Who answers when an MCP server asks the user to confirm something mid-call (MCP
    /// elicitation). `ask` gets kMcpQuestionPrompt and {server, message, confirms}, and must
    /// return a person's own answer: ALLOW_ONCE is a yes, DENY a no, UNATTENDED nobody.
    /// Unset (the default), servers are not told they may ask. Set it before connecting one.
    void setMcpQuestionPrompt(ToolConfirmCallback ask) { mcpQuestionAsk_ = std::move(ask); }

    /// True from an MCP server's question being answered no (by the person, or because nobody
    /// could be asked) until the next turn starts.
    bool mcpQuestionDeclinedThisTurn() const { return mcpQuestionDeclined_.load(); }

    /// Give up the NPU until this agent's next model call. A confirm callback calls it
    /// before it waits on a person, so other agents aren't held up meanwhile.
    void releaseNpu() { npuTurnLock_.reset(); }

    /// Set the default policy for local tools registered without an explicit policy.
    /// Delegates to ToolRegistry::setDefaultPolicy(). Affects only tools
    /// registered afterwards.
    /// For MCP tools discovered by a later connectMcpServer() call this can only
    /// raise the classifier's verdict (ALLOW < CONFIRM < DENY) — a gated MCP
    /// tool is never lowered back to ALLOW.
    void setDefaultPolicy(ToolPolicy policy);

    /// Where "always allow" answers are kept (default: ~/.gaia/security/).
    void setAllowedToolsStore(std::shared_ptr<AllowedToolsStore> store);
    std::shared_ptr<AllowedToolsStore> allowedToolsStore() const { return allowedToolsStore_; }

    /// Get the output handler.
    OutputHandler& console() { return *console_; }

    /// Set a custom output handler.
    void setOutputHandler(std::unique_ptr<OutputHandler> handler);

    /// Get the composed system prompt.
    std::string systemPrompt() const;

    /// Rebuild system prompt (call after adding tools dynamically).
    void rebuildSystemPrompt();

    /// Clear conversation history (start a fresh topic).
    void clearHistory() {
        conversationHistory_.clear();
        priorReasoning_.clear();
        {
            std::lock_guard<std::mutex> lock(toolOutputsMutex_);
            toolOutputs_.clear();
            toolOutputSources_.clear();
            documentSources_.clear();
            callStamps_.clear();
        }
        tokensPerByte_ = 0;
        toldHistoryDropped_ = false;
        toldNoteNotPlaced_ = false;
        foldedPrefix_.reset();
        failedPrefix_.reset();
        summaryBackoff_ = false;
        tools_.forgetDeclinedCalls();
    }

    /// How many messages the last turn removed from the front of the history it
    /// started with: folded into a summary or dropped. A host that knows the
    /// history's length before the turn finds the turn's own messages from it.
    size_t messagesRemovedLastTurn() const { return removedLastTurn_; }

    /// The agent-loop step the query in progress is on (0 before its first step).
    int turnStep() const { return turnStep_; }

    /// Tool calls the query in progress has made, and how many of them failed.
    struct TurnToolCallCounts {
        int calls = 0;
        int errors = 0;
    };
    TurnToolCallCounts turnToolCallCounts() const {
        TurnToolCallCounts counts;
        counts.calls = static_cast<int>(turnToolCalls_.size());
        for (const auto& call : turnToolCalls_) counts.errors += call.ok() ? 0 : 1;
        return counts;
    }

    /// Get a snapshot of the current conversation history (for session persistence).
    /// Returns a copy to avoid races with processQuery() on another thread.
    std::vector<Message> history() const {
        std::lock_guard<std::mutex> lock(configMutex_);
        return conversationHistory_;
    }

    /// Replace conversation history (for session resume).
    /// Must NOT be called while processQuery() is running (guarded by inFlight_).
    /// Broken native tool-call pairs are repaired on ingestion: a session file
    /// written by another build (or hand-edited) can carry a role=tool message
    /// whose assistant tool_calls turn is missing, which the server rejects on
    /// the very first request of the next turn.
    void setHistory(std::vector<Message> history);

    /// Request cancellation of the current processQuery() run.
    /// The agent loop checks this flag between steps and exits early
    /// with a partial result. Safe to call from any thread.
    /// The flag is automatically reset at the start of the next processQuery(),
    /// and counts only while a turn runs: requests made between turns are not cancelled.
    void requestCancel() {
        cancelled_.store(true);
        std::lock_guard<std::mutex> lock(followupMutex_);
        acceptingFollowups_ = false;
        pendingFollowups_.clear();
    }

    /// Hand the running processQuery() turn a user follow-up to fold in at the
    /// next step boundary (or before sealing a final answer). Returns false
    /// when text is blank, the turn is cancelled, or no turn is accepting
    /// follow-ups. Safe to call from any thread.
    bool queueFollowup(const std::string& text);

    /// Drain and return any queued mid-turn follow-ups that were never read.
    /// Safe to call from any thread.
    std::vector<std::string> takePendingFollowups();

    /// Called with each follow-up text when the agent drains it into the
    /// conversation (at a step boundary or before sealing a final answer).
    void setFollowupTakenCallback(std::function<void(const std::string&)> cb) {
        followupTakenCallback_ = std::move(cb);
    }

    /// Called when a turn ends with queued follow-ups that were never read.
    void setFollowupReturnedCallback(std::function<void(const std::vector<std::string>&)> cb) {
        followupReturnedCallback_ = std::move(cb);
    }

    /// Called after each model call Lemonade counted (x_lemonade_context), or for an online
    /// model its provider did (usage), with what it held, in the Agent UI's ``context_usage``
    /// shape (see gaia/context_load.h).
    void setContextCallback(std::function<void(const json&)> cb) { contextCallback_ = std::move(cb); }

    /// Number of queued mid-turn follow-ups waiting to be drained.
    size_t pendingFollowupCount() const;

    /// Text that comes with the next query, such as what was piped into the program. The model gets it
    /// after the request, fenced as material rather than instructions, and turnRequest() leaves it out.
    /// Text too long for the window is cut in the middle, which the model and stderr are told.
    void setTurnMaterial(std::string text) { nextMaterial_ = std::move(text); }

    /// Framing prepended to each mid-turn follow-up so the model finishes the
    /// work in progress before addressing the addition.
    static const std::string FOLLOWUP_PREAMBLE;

    // ---- Events: input from the host, not the user ----

    /// Hand the agent an event from `source` (a finished job, a changed file,
    /// fresh state). A running turn appends it at its next step boundary; an
    /// idle agent holds it for processEvents(). It reaches the model as a
    /// user-role message that says it is not from the user (EventInbox::frame).
    /// Returns false when kMaxPending events are already waiting or the agent
    /// is gone; throws std::invalid_argument for a malformed source. Safe from
    /// any thread, from a tool, and from the ready callback.
    bool postEvent(const std::string& source, const std::string& payload) {
        // Its own reference: a ready callback may destroy this agent mid-post.
        const std::shared_ptr<EventInbox> inbox = events_;
        return inbox->post(source, payload);
    }

    /// Run a turn on the waiting events, with no user message. Returns
    /// std::nullopt when none are waiting; throws like processQuery() when a
    /// turn is already running.
    ///
    /// Any turn that throws, or returns without an answer (status other than
    /// "success", or "incomplete" with a "stop_reason"), puts back every event
    /// it took, ahead of newer ones. The ready callback does not fire for them:
    /// the error or status is the signal, and eventInbox()->hasPending() says they wait.
    std::optional<json> processEvents(int maxSteps = 0);

    /// Take over the events waiting on `from`, an agent this one replaces (EventInbox::adopt).
    void adoptEvents(Agent& from) { events_->adopt(*from.events_); }

    /// See EventInbox::setReadyCallback: schedule processEvents() from it.
    void setEventReadyCallback(std::function<void()> cb) { events_->setReadyCallback(std::move(cb)); }

    /// For background work that may outlive this agent: posts to it after the
    /// agent is destroyed return false.
    std::shared_ptr<EventInbox> eventInbox() const { return events_; }

    /// Also stop when `check` returns true. Unlike requestCancel(), it isn't
    /// reset when a run starts, so a Stop that lands just before one holds.
    void setCancelCheck(std::function<bool()> check) { cancelCheck_ = std::move(check); }
    /// One more check beside it. setCancelCheck() replaces only the check it set, never an added one.
    /// With an `owner`, adding again for that owner replaces its check, and the check never runs
    /// once the owner is destroyed (an owner already gone adds nothing). Safe from any thread,
    /// including during a run.
    void addCancelCheck(std::function<bool()> check, std::weak_ptr<const void> owner = {});

    /// Called after every model call and tool call of a turn, as it happens,
    /// so a turn that is killed or hangs still leaves a record.
    void setStepLogger(std::function<void(const json&)> logger) { stepLogger_ = std::move(logger); }

    /// Give the step logger the line for a tool a host ran itself, outside any turn (step 0).
    /// `result` is what the tool returned, already masked. Does nothing without a logger.
    void logHostToolCall(const std::string& name, const json& args, const json& result, double wallSeconds);

    /// Seconds one model request may take, asked before each request; unset = the client's own limit.
    void setRequestTimeout(std::function<int()> seconds) { requestTimeout_ = std::move(seconds); }

    /// Runs each tool call through `runner`, which calls the tool it is given: a host that
    /// shares process-wide state, such as the working folder, between agents holds it here.
    void setToolRunner(ToolRunner runner) { toolRunner_ = std::move(runner); }

    /// Waits on `gate` before each model request, so agents sharing a server don't unload each other's model.
    void setModelGate(ModelGate gate) { modelGate_ = std::move(gate); }

    /// Check whether a cancel has been requested, or the running turn's run budget is spent.
    bool isCancelled() const { return cancelRequested(); }

    /// Why isCancelled() is true: "cancelled" (requestCancel() or the cancel check),
    /// "token_limit_reached" or "time_limit_reached" (the run budget); "" while it is false.
    /// The same name the turn's result will carry. Safe from any thread.
    std::string stopReason() const;

    /// For an agent a tool of `parent` runs inside its turn (a helper): this agent's model
    /// calls also count toward that turn's maxTurnTokens. `parent` must outlive this agent.
    void countTokensToward(Agent& parent) { paidBy_ = &parent.budget_; }

    /// Get a mutable reference to the tool registry (for subclass tool registration).
    ToolRegistry& toolRegistry() { return tools_; }

    /// Get the Lemonade client (for explicit model loading at startup).
    LemonadeClient& lemonade() { return lemonade_; }

    /// Cloud provider reported by the server catalog for cfg's model ("" when local or unknown).
    /// Checks built-in cloud prefixes first, then asks the server once for custom `<provider>.<model>` ids.
    std::string resolveCloudProvider(const AgentConfig& cfg);

    /// Throws the "add funds" refusal when cfg's provider says the account is out of credit. A stream
    /// drops that reason, so it is asked once more with a one-word message.
    void checkCloudCredit(const AgentConfig& cfg);

    /// "Fireworks AI closed the connection before it finished." when `e` is cfg's cloud provider
    /// dropping the connection, seen directly or through Lemonade, or the like for another network
    /// fault Lemonade relays (timeout, offline, TLS; libcurl's own words for one it has no sentence for).
    /// "" for any other failure.
    std::string providerDropCause(const std::exception& e, const AgentConfig& cfg);

    /// Whether the server lists cfg's model as one that runs on it, not in a cloud. False when it can't be told.
    bool isListedAsLocal(const AgentConfig& cfg);

    /// Cached cloud provider name from an earlier catalog lookup for cfg's model, or "".
    std::string cachedCloudProvider(const AgentConfig& cfg) const;

    /// The window cfg's model gets on a hosted provider when nobody chose one: the window
    /// the server's catalogue lists for it, else kHostedDefaultWindow, capped by the user's
    /// max_context_tokens. The catalogue is asked once per model (gaia::hostedContextWindow).
    int hostedContextWindow(const AgentConfig& cfg);

    // ---- Skill sets ----

    /// This agent's parsed `skills:` / `skill_sets:` declarations.
    ///
    /// Read once from `AgentConfig::skillManifest` — or from the gaia-agent.yaml
    /// found beside the running executable — and cached. Falsy (and empty) when
    /// the agent has no manifest, so nothing changes for an agent that does not
    /// use skills.
    ///
    /// @throws SkillValidationError if the manifest is unreadable or its skill
    ///         blocks are malformed. An agent whose own manifest cannot be read
    ///         is broken, not degraded.
    const SkillSets& skillSets() const;

    /// The skill set this agent resolved, or nullopt if it has not loaded one.
    std::optional<std::string> activeSkillSet() const;

    /// Resolve the active set: `requested` -> selectSkillSet() -> the default.
    ///
    /// @param requested Explicit override. Defaults to `AgentConfig::skillSet`.
    /// @throws SkillSetError if the resolved name is not a declared set.
    SkillSetResolution resolveSkillSet(
        const std::optional<std::string>& requested = std::nullopt) const;

    /// Resolve and load this agent's declared skills. Returns what loaded.
    ///
    /// A no-op returning {} when the agent declares no skills. Otherwise it
    /// loads the always-on `skills:` list plus the resolved set. A skill
    /// declared `required: false` that is missing is reported and skipped;
    /// every other failure propagates, because an agent launched with the wrong
    /// capabilities is worse than one that refuses to launch.
    ///
    /// Call it again with a different name to switch sets mid-session. The
    /// previous set's skills are unloaded only *after* the new set has loaded,
    /// and only the ones the previous set brought in — an always-on skill, and
    /// a skill some other caller loaded by hand, both survive the switch.
    ///
    /// **All-or-nothing.** A failure part-way through leaves the agent exactly
    /// as it was: the previous set still loaded, activeSkillSet() still
    /// accurate. A half-switched agent reporting one set while carrying
    /// another's skills is worse than a thrown error.
    ///
    /// The switch is not sticky: a later bare loadSkillSet() re-runs the full
    /// resolution and returns to whatever that yields. Pass the name again to
    /// stay on it.
    ///
    /// With no loader installed (see setSkillLoader()) the set still resolves
    /// and activeSkillSet() still reports it, but nothing registers and this
    /// returns {} after warning. Treat activeSkillSet() as "which set was
    /// chosen", not as proof the skills are present.
    ///
    /// **Not thread-safe.** Like connectMcpServer() and setHistory(), this
    /// mutates agent state the caller must serialize: do not call it
    /// concurrently with itself, with setSkillLoader(), or while
    /// processQuery() is running. A lock here would not help — the loader may
    /// call back into the agent (registering tools, rebuilding the prompt),
    /// and configMutex_ is not recursive. Reading activeSkillSet() /
    /// skillSetLoaded() from another thread is safe.
    ///
    /// @throws SkillSetError on an undeclared set name — never a silent
    ///         fallback to the default — or when a set is already loaded and
    ///         the loader that registered it has since been detached.
    std::vector<std::string> loadSkillSet(
        const std::optional<std::string>& requested = std::nullopt);

    /// Names the active set brought in, in load order. Excludes anything loaded
    /// outside a set — that is what makes a switch retire only its own skills.
    /// Returned by value: a switch replaces the list, so a reference into it
    /// would dangle.
    std::vector<std::string> skillSetLoaded() const;

    /// Install the loader that actually registers skills.
    /// Not owned; must outlive the agent. Passing nullptr detaches it.
    ///
    /// **Not thread-safe** — setup-time call, serialized with loadSkillSet()
    /// by the caller. See loadSkillSet().
    void setSkillLoader(SkillLoader* loader) { skillLoader_ = loader; }

    // ---- Dynamic reconfiguration ----

    /// Get a copy of the current config (thread-safe snapshot).
    AgentConfig config() const;

    /// Whether a final answer may be sent back to the model before it is accepted, so a
    /// transport that can't take back streamed text holds the answer until the turn ends.
    /// True for an unattended run's final check; an agent that reviews answers says so too.
    virtual bool reviewsAnswers() const;

    /// Replace the entire config. Validates before applying; propagates to LemonadeClient.
    /// Throws std::invalid_argument if the config is invalid.
    /// Changes take effect on the next processQuery() call. A model, endpoint or credential
    /// change during a turn throws std::runtime_error instead of redirecting the active request.
    void setConfig(const AgentConfig& newConfig);

    /// Change the model between turns. A switch during a turn throws std::runtime_error.
    void setModel(const std::string& modelId);

    /// Convenience setters — take effect on the next processQuery() call.
    void setMaxSteps(int maxSteps);
    void setMaxTokens(int maxTokens);
    void setTemperature(double temperature);
    void setDebug(bool debug);

    /// What a finished tool call did outside the chat.
    enum class CallOutcome { DidNothing, MayHaveActed, Acted };
    /// The one reading of a tool's result: "uncertain" and "acted" say it outright, else success or failure does.
    /// brokeOff: the tool threw partway, so a failure doesn't prove it did nothing.
    static CallOutcome callOutcome(const json& result, bool brokeOff = false);

protected:
    /// Chat and tools that call the same model share a temporary window through the end of the turn.
    void ensureTurnModelLoaded(const AgentConfig& cfg);

    /// The time left before this turn's time limit, if it has one.
    std::optional<std::chrono::steady_clock::duration> turnTimeLeft(bool reserveAnswer = false) const;

    std::chrono::steady_clock::time_point turnClock() const { return std::chrono::steady_clock::now() + clockSkew_; }

    /// Tests only: move the clock the time limit is measured on forward, as a long command would.
    void advanceClockForTest(std::chrono::steady_clock::duration d) { clockSkew_ += d; }

    /// This agent holds a chat: its turns go to the model's conversation slot
    /// (LemonadeClient::conversationSlot); side questions and summaries go to its side slot.
    /// A helper running beside it leaves this off.
    void setPinsConversationSlot(bool pins) { pinsConversationSlot_ = pins; }

    /// The private folder a very large tool result is saved to (AgentConfig::toolResultSummaries);
    /// "" (the default) sends such a result clipped, with a notice saying why.
    void setToolResultFolder(std::string dir) { toolResultFolder_ = std::move(dir); }

    /// Initialize the agent after construction.
    /// Call this at the end of subclass constructors to register tools.
    /// This exists because virtual dispatch doesn't work from base constructors in C++.
    void init() {
        registerTools();
        registerBuiltinTools();
        systemPromptDirty_ = true;
    }

    /// Register domain-specific tools.
    /// Override in subclasses to add tools.
    virtual void registerTools() {}

    /// Return agent-specific system prompt additions.
    /// Override to customize agent behavior.
    virtual std::string getSystemPrompt() const { return ""; }

    /// Native schema projection only. Null keeps every enabled tool. Never grants permission.
    virtual const std::set<std::string>* nativeToolSelection() const { return nullptr; }

    /// Narrow the model-facing schema for a turn without changing registered
    /// tools, argument validation or approval. Also used for context accounting.
    virtual json nativeToolSchemas() const {
        return tools_.buildOpenAiToolSchemas(nativeToolSelection());
    }

    /// A complete, verified reply after a single successful native call. Return
    /// empty to continue reasoning. Never pass untrusted tool text through here.
    virtual std::string completedToolAnswer() const { return {}; }

    /// A terminal pause after a failed native or prompt-JSON tool call. Return only a trusted
    /// message, or empty for normal error recovery. Never implies tool success.
    virtual std::string toolPauseAnswer(const std::string&, const json&) const { return {}; }

    /// Override the model's default thinking mode for a tool turn. An explicit
    /// reasoning effort and per-call overrides (e.g. a retry) take precedence.
    virtual std::optional<bool> turnThinking(const std::string&) const { return std::nullopt; }
    /// A rule about how to call tools, kept next to the reply format where the model reads it
    /// last; with native tool calls (no format section) it ends the prompt instead.
    virtual std::string toolCallRule() const { return ""; }

    /// What differs from one session to the next (the folder, the date). It goes
    /// after the tool list, so a model server can reuse everything before it.
    virtual std::string getSystemPromptTail() const { return ""; }

    /// Selector hook: which skill set fits this launch's runtime state?
    ///
    /// Called only when no explicit set was requested — an explicit choice must
    /// never be second-guessed by agent state. Override to key the active set
    /// off something the agent already knows: a connected account's type, a
    /// workspace mode, a device profile.
    ///
    /// Returning nullopt (or an empty string) means "no opinion", which defers
    /// to the manifest's `default_skill_set`. Returning a name this agent does
    /// not declare fails loudly rather than falling back — a selector that
    /// computed an undeclared name is a wiring bug, not a reason to guess.
    virtual std::optional<std::string> selectSkillSet() const { return std::nullopt; }

    /// Review a final answer before it is accepted. Return a note to send it
    /// back to the model once (e.g. "it says report.md was saved, but there is
    /// no such file"); nullopt accepts it. Called at most once per query.
    virtual std::optional<std::string> reviewFinalAnswer(const std::string& /*answer*/) {
        return std::nullopt;
    }

    /// The reply says a step comes next and calls no tool, so the turn would end with it
    /// undone. Return a note to send it back; asked at most three times in a row.
    virtual std::optional<std::string> announcedStepNote(const std::string& /*answer*/) {
        return std::nullopt;
    }

    /// If a correction used tools, check the new work once before accepting
    /// the revised answer. Uses the existing second review opportunity. A
    /// note goes to the model only. It is never appended to the user reply.
    virtual std::optional<std::string> reviewCorrection(const std::string& /*answer*/, size_t /*firstNewCall*/) {
        return std::nullopt;
    }

    /// What is still untrue in the answer given after a send-back, in words for the
    /// user. It is added under that answer; nullopt adds nothing.
    virtual std::optional<std::string> unresolvedClaims(const std::string& /*answer*/) {
        return std::nullopt;
    }

    /// A conditional reminder does not require a complete list of output paths.
    virtual bool canSuggestFileWrites() { return false; }
    /// Explicitly requested text files safe to offer for creation before an early stop.
    virtual std::vector<std::string> pendingOutputFiles() { return {}; }
    bool creatingClosingFile() const { return step_.calls && step_.createOnly; }

    /// What the turn already changed, in words for the user: files written, commands run.
    /// Added under the reason when a turn fails, so the work done is not lost from view.
    virtual std::string workSoFar() const { return ""; }

    /// What the final answer reports that no tool this turn shows, in words for the user,
    /// whether or not the answer was sent back. It is added under the answer and the turn
    /// ends incomplete; nullopt adds nothing.
    virtual std::optional<ClaimGap> unconfirmedClaims(const std::string& /*answer*/) {
        return std::nullopt;
    }

    /// Unattended, before the first answer stands: tests this turn that ran only part of a
    /// multi-package project (one Cargo package of a workspace), as a note naming the command for
    /// the whole of it; nullopt when the record shows nothing missing.
    virtual std::optional<std::string> partialSuiteNote() { return std::nullopt; }

    /// A broader test run after focused checks passed may use at most the usual shell timeout.
    virtual bool optionalSuite(const std::string& /*command*/) const { return false; }

    /// For a subclass acting on the turn's answer: run a tool as the loop would, recorded in the turn.
    json runToolForTurn(const std::string& name, const json& args) { return executeTool(name, args); }
    /// One plain reply from the model with no tools offered and thinking off: a short side answer.
    std::string askModelPlain(const std::vector<Message>& messages, const std::string& systemPrompt);
    std::string askModelPlain(const std::vector<Message>& messages, const std::string& systemPrompt,
                              std::optional<std::chrono::steady_clock::time_point> deadline);

    /// Unattended, only send work back for checking when a task file may have changed.
    virtual bool turnMayHaveChangedFiles() const;

    /// Whether a review changed files after the answer it was checking.
    virtual bool changedFilesSince(size_t firstCall) const;

    /// A refused test or build calls for a read-back instead of another run.
    virtual bool verificationRefused() const { return false; }

    /// True only for an explicit coding assignment where the agent can edit files.
    virtual bool wantsCodeEdit() const { return false; }

    /// Whether an executed shell call ran just a test suite, even if a test failed.
    virtual bool isStandaloneTestRun(const json& /*args*/, const json& /*result*/) const { return false; }

    /// Called once as a query starts, before its first model call. Override to
    /// capture what the system prompt should hold fixed for the whole query.
    virtual void onTurnStart() {}

    /// Reapply launch-time decisions after a late server joins, before the next prompt.
    virtual void onMcpServersReady() {}
    /// Show the same advice for a late failure as for a server that failed at launch.
    virtual void onMcpServersFailed(const std::map<std::string, std::string>& failed);
    void updateMcpPrompt();

    /// Facts that change every turn (such as the clock), called once after
    /// onTurnStart(). They go after the user's message, fenced off from it,
    /// so the system prompt stays the same from turn to turn. Empty adds nothing.
    virtual std::string turnContext() const { return ""; }

    /// Restore any context omitted because it was in an earlier turn that
    /// no longer fits. Only the current turn's note should change.
    virtual void onHistoryTrimmed(std::vector<Message>& /*messages*/, size_t /*turnStart*/) const {}

    /// Called before userMessages are appended to conversation history and before
    /// onTurnStart(). Override to rewrite slash commands (such as /research) into
    /// their clean user message and per-turn prompt state.
    virtual void prepareTurnMessages(std::vector<Message>& /*userMessages*/) {}

    /// Refresh host-controlled context in the copy sent to the model, before adding the new request.
    virtual void prepareTurnHistory(std::vector<Message>& /*history*/) {}
    /// The first half of connectMcpServer(): start the server and shake hands. Touches no tool or
    /// connection of this agent, so it may run on another thread while the agent is otherwise idle.
    /// `abandoned` returning true gives the handshake up. Null with the reason in `why` on failure.
    /// @throws std::invalid_argument for an entry that is wrong.
    std::unique_ptr<MCPClient> openMcpClient(const std::string& name, const json& config, std::string& why,
                                             std::function<bool()> abandoned = nullptr);
    /// Register an open client's tools on the agent thread. After applying
    /// any per-tool policies the caller must call updateMcpPrompt() on success.
    bool adoptMcpClient(const std::string& name, const json& config, std::unique_ptr<MCPClient> client,
                        std::string& why);

    /// Called once when processQueryInternal exits (normal return or exception),
    /// to clear any per-turn state installed by prepareTurnMessages().
    virtual void onTurnEnd() {}

    /// A private session cannot carry reasoning into a later turn, even when explicitly requested.
    virtual bool allowReasoningHistory() const { return true; }

    /// Called with each tool result once secrets are masked and before anything reads it, so a
    /// subclass can note or flag what the tool brought in. `name` is the resolved tool name.
    virtual void onToolResult(const std::string& /*name*/, const json& /*args*/, json& /*result*/) {}

    /// The calls the model made in this step that come after the one running now, with their arguments.
    std::vector<std::pair<std::string, json>> stepCallsLeft() const;

    /// Changes with every model step that made calls, so an answer about one step is not used in another.
    unsigned long long stepSerial() const { return step_.serial; }

    /// Model usage this turn outside the agent's own calls (its helpers'), added to the turn's usage.
    virtual UsageStats sideUsage() const { return {}; }

    /// For work a tool runs inside a turn (helpers): true once the turn's model calls, and
    /// those of agents that countTokensToward() this one, reach maxTurnTokens, which then
    /// ends the turn too. Safe from any thread; false with no token budget or outside a turn.
    bool turnTokenBudgetSpent() const;

    /// Tokens still available for tool results after reserving the next reply.
    /// Empty before the model has answered or outside a turn.
    std::optional<long> roomForToolResults() const { return toolRoom_; }

    /// One tool call made during the current query.
    struct ToolCallRecord {
        std::string name;
        json args;
        bool succeeded = false;
        int step = 0;
        double wallSeconds = 0.0;
        /// When the call began, on the clock file timestamps use.
        std::filesystem::file_time_type started{};
        /// The start of what the tool returned (for answer review), at most 20000 characters.
        std::string output;
        /// Part of wallSeconds spent waiting on a person to answer an approval or folder prompt.
        double approvalWaitSeconds = 0.0;
        /// False when the call was stopped before reaching the tool (e.g. denied confirmation).
        bool executed = true;
        /// Failure message reported by the tool, empty on success.
        std::string error;
        /// Why a command the tool ran failed (shellCommandFailure()), empty when it didn't. The
        /// tool still did its job, so succeeded stays true: the command ran, and checks of what
        /// ran read it that way.
        std::string commandFailure;
        /// Absolute requested file, before resolving symlinks, captured in the tool runner's folder.
        std::filesystem::path readPath;
        CallOutcome outcome = CallOutcome::Acted;
        /// Whether the call worked, as the step log, the telemetry and the apps count it.
        bool ok() const { return succeeded && commandFailure.empty(); }
    };

    /// Plain notes, reminders and unsuccessful writes need no coding checklist.
    static bool needsFileCheck(const ToolCallRecord& call);
    static bool needsFileCheckForPath(const std::string& path);

    /// Called once after each tool execution finishes and is added to turnToolCalls().
    virtual void onToolCallRecorded(const ToolCallRecord& /*call*/) {}

    /// Optional ceiling for one tool-loop reply. Re-evaluated when the available
    /// tools change. Does not change context size or the next turn's settings.
    virtual std::optional<int> stepReplyLimit(const AgentConfig&) const { return std::nullopt; }
    /// Ask for a natural-language answer from a complete observation. Keep the
    /// tool schemas for providers that require them with tool-call history.
    virtual bool readyToSummarize() const { return false; }
    /// Optional task-specific advice when steps or time run low. Only the
    /// wording changes. Thresholds and the closing answer stay in the loop.
    virtual std::string taskBudgetGuidance() const { return {}; }

    /// Count `seconds` the running tool spent waiting on a person to answer a prompt.
    void addApprovalWait(double seconds) { toolApprovalWait_ += seconds; }

    /// Every tool call of the query in progress, in order (for answer review).
    const std::vector<ToolCallRecord>& turnToolCalls() const { return turnToolCalls_; }

    /// The user's request for the query in progress, as textForChecks() gives it
    /// (for answer review): what the user typed, minus input no check should scan.
    const std::string& turnRequest() const { return turnRequest_; }

    /// The turn's resolved protocol, including tool support discovered from the server.
    bool turnUsesNativeTools() const { return turnUsesNativeTools_; }
    /// Whether the query in progress came with setTurnMaterial() text.
    bool hasTurnMaterial() const { return hasTurnMaterial_; }

    /// Keep text for read_tool_output and return its output_id.
    int storeToolOutput(const std::string& text, const std::set<std::string>& files = {});

    /// Between turns, invalidate every cached page derived from one of the named sources.
    std::set<int> discardDocumentOutputs(const std::function<bool(const std::string&)>& stale);

    /// Write one line to the step log, if one is set. The caller serializes concurrent writers.
    void logStep(const json& line) {
        if (stepLogger_) stepLogger_(line);
    }

    /// The tool runner installed on this agent, if any (for helpers spawned by a tool).
    const ToolRunner& toolRunner() const { return toolRunner_; }

    /// The model gate installed on this agent, if any (for helpers and tools that call a model).
    const ModelGate& modelGate() const { return modelGate_; }

private:
    /// Unified entry point for all processQuery overloads. Owns the full
    /// conversation turn: concurrency guard, empty-input validation,
    /// ensureModelLoaded, history prepend, LLM loop, and end-of-turn
    /// history write (text-only; image parts stripped).
    /// `taken`: events this turn already holds (processEvents), put back if it isn't answered.
    json processQueryInternal(const std::vector<Message>& userMessages, int maxSteps,
                              std::vector<AgentEvent> taken = {});

    void applyFollowups(const std::deque<std::string>& batch, std::vector<Message>& messages,
                        bool replacingDraft = false);
    size_t drainFollowups(std::vector<Message>& messages);
    bool drainFollowupsOrSeal(std::vector<Message>& messages, bool canContinue);

    /// Whether to send native ``tools`` for cfg's model under the Auto policy:
    /// the built-in table, else ``tool-calling`` or cloud metadata in the server's catalog.
    bool autoNativeToolCalls(const AgentConfig& cfg);

    // ---- LLM Communication ----

    struct LlmResult {
        std::string content;
        UsageStats usage;
        /// Native OpenAI tool calls, when the model answered with them.
        /// Always empty on the prompt-JSON path.
        std::vector<ToolCall> toolCalls;
        /// The server's finish_reason ("stop", "length", "tool_calls"); empty when not reported.
        std::string finishReason;
        /// The reply carried reasoning text, whether or not it answered.
        bool reasoned = false;
        /// The reply was stopped part-way because its reasoning passed cfg.reasoningBudget.
        bool reasoningCapped = false;
        /// When stopped at the budget: the last part of the reasoning (at most about 16 KB, from a line
        /// start), so the next ask can act on the plan or draft instead of working it out again.
        std::string stoppedReasoning;
        /// The reply's reasoning as the server returned it (empty when it sent none, or when
        /// cfg.resendReasoning is off), kept on the assistant message for the rest of the turn.
        std::string reasoningText;
        std::string reasoningField;  // the field the server used for it
        /// Set when the server reported a reply cut off at the limit as an error instead of a
        /// "length" finish: what it said, so the user sees the server's own words.
        std::string cutOffReport;
    };

    /// Send messages to the LLM and get a response with usage stats.
    /// Uses OpenAI-compatible chat completions API.
    /// @param cfg  Config snapshot from the current processQuery() call.
    /// @param allowTools  false disables tool calls while preserving valid history.
    /// @param thinkingOverride  when set, overrides knownThinking(cfg.modelId) for this call.
    /// @param deadline  Optional cutoff for a tool's own model request.
    /// @param newFiles  When set, offer only creation of these files.
    LlmResult callLlm(const std::vector<Message>& messages, const std::string& systemPrompt,
                      const AgentConfig& cfg, bool allowTools = true,
                      std::optional<bool> thinkingOverride = std::nullopt,
                      std::optional<std::chrono::steady_clock::time_point> deadline = std::nullopt,
                      const std::vector<std::string>& newFiles = {});

    /// callLlm with cfg.llmRetries extra attempts on transient failures, and
    /// a single attempt to restore a shrunken window before trimming the request in stages.
    /// Each elided result's whole text goes into `originals`, keyed by its stub.
    LlmResult callLlmResilient(std::vector<Message>& messages, std::map<std::string, std::string>& originals,
                               detail::VisibleFileReads& fileReads, const std::string& systemPrompt,
                               const AgentConfig& cfg, bool allowTools = true,
                               std::optional<bool> thinkingOverride = std::nullopt);

    // ---- History summaries (AgentConfig::historyCompaction) ----

    /// Tokens of history the window leaves once the reply, system prompt and tools
    /// (`overheadBytes`) have their room. When that is little, history borrows up to an
    /// eighth of the window from the reply, never more than is free; 0 when nothing is.
    long historyBudget(const AgentConfig& cfg, int window, size_t overheadBytes) const;

    /// Fold the oldest turns of `messages` into a summary once they pass 90% of the
    /// history budget, down to half of it. `turnStart` (where this turn's own
    /// messages begin) moves with them; the count removed is added to `removed`.
    /// A failed summary drops turns only when they no longer fit, and says so; a chat resent
    /// unchanged keeps them dropped until the turns after them outgrow the room.
    /// False when `window` is too small to summarize in, so old turns drop as before.
    bool foldOlderTurns(std::vector<Message>& messages, size_t& turnStart, const AgentConfig& cfg, int window,
                        size_t overheadBytes, size_t& removed);

    /// Without a summary: drop the oldest turns until the rest fits `roomBytes`, before the request.
    /// `raw` is the history the turn began with, its first `rawOffset` messages already folded.
    void dropTurnsThatDoNotFit(std::vector<Message>& messages, size_t& turnStart, const std::vector<Message>& raw,
                               size_t rawOffset, double roomBytes, size_t& removed);

    /// Say, once per conversation, that the oldest turns no longer reach the model.
    void tellHistoryDropped(int turns, long tokens);

    /// One summary side call: no tools, thinking off, the side slot, bounded in time, its tokens
    /// charged to the budget. `replyTokens` is the reply's own budget, before reasoning headroom.
    LlmResult callSummarizer(const std::string& system, const std::string& prompt, const AgentConfig& cfg,
                             int replyTokens);

    /// One summarizer call: the notes it wrote, cut to `notesCap` tokens.
    std::string writeSummaryNotes(const std::string& prompt, const AgentConfig& cfg, int notesCap);

    // ---- Tool output store ----

    /// Registers read_tool_output (every agent, as in Python), before any server thread can read the registry.
    void registerBuiltinTools();

    /// `full`, stored as output `id`, cut to its head and tail with a marker naming the id.
    static std::string clippedOutput(const std::string& full, int maxChars, int id);

    /// `toolResult` as the model sees it: verbatim or clipped, or, for a result too large for the
    /// window, a summary or a saved-file notice (tool_result_summary.h). A tier that fails is
    /// logged, shown as a warning, and sent clipped with a notice naming why.
    std::string toolResultForModel(const std::string& tool, const json& toolArgs, const json& toolResult,
                                   const AgentConfig& cfg);

    /// One side call, thinking off and off the conversation's slot: a short summary of `text`.
    std::string summarizeToolText(const std::string& tool, const json& toolArgs, const std::string& text,
                                  const AgentConfig& cfg);

    /// The most characters of `tool`'s result that go into the conversation.
    int resultCharLimit(const std::string& tool, const AgentConfig& cfg) const;

    /// Replace older tool outputs in `messages` with a pointer to the store,
    /// keeping the newest `keepRecent`, recording each whole one in `originals`. Returns the characters freed.
    size_t elideOldToolOutputs(std::vector<Message>& messages, size_t keepRecent,
                               std::map<std::string, std::string>& originals, detail::VisibleFileReads& fileReads);

    /// Drop the oldest outputs of earlier turns past the cap. Caller holds toolOutputsMutex_.
    void trimToolOutputs();

    /// Replace the results at `indices` with a stub naming the read_tool_output call
    /// that returns them whole, recording each stub's whole result in `originals`.
    /// Returns the tokens freed (estimated).
    long evictToolOutputs(std::vector<Message>& messages, const std::vector<size_t>& indices,
                          std::map<std::string, std::string>& originals);

    /// Whether `cfg.modelId` runs on a hosted provider rather than a local server.
    bool runsOnHostedProvider(const AgentConfig& cfg) const;
    /// The model's engine on this PC died, so GAIA may ask again: no other machine is billed or left running.
    bool localEngineDied(const std::exception& e, const AgentConfig& cfg);

    /// The window, in tokens, a turn on `cfg` is sized against: the loaded one, or for a
    /// hosted model whose window nobody chose, its provider's (hostedContextWindow).
    int turnWindow(const AgentConfig& cfg, bool hosted);

    // ---- Execution Helpers ----

    /// Execute a single tool call. @p callId, when set, keeps the named file's state as
    /// this call left it, so a stored output of the call can tell when it is out of date.
    json executeTool(const std::string& toolName, const json& toolArgs, const std::string& callId = "");

    /// Compose the full system prompt from parts, using a live config snapshot.
    std::string composeSystemPrompt() const;

    /// Compose against an explicit config. The agent loop uses this with its
    /// turn snapshot so the prompt and the request body can never disagree
    /// about which tool protocol is active (a concurrent setModel() would
    /// otherwise flip one and not the other mid-turn).
    std::string composeSystemPromptFor(const AgentConfig& cfg) const;

    /// Call an MCP tool with automatic reconnect on connection failure.
    json callMcpTool(const std::string& serverName, const std::string& toolName, const json& args);

    /// Generic tools for MCP resources / prompts, registered once a server offers them.
    void registerMcpResourceTools();
    void registerMcpPromptTools();

    /// Attempt to reconnect to a previously registered MCP server using its stored config.
    bool reconnectMcpServer(const std::string& name);
    void dropMcpServerTools(const std::string& name);
    std::unique_ptr<detail::McpConnection> prepareMcpServer(const std::string& name, const json& config);
    std::map<std::string, std::string> runMcpStartup(
        std::unique_ptr<detail::McpStartup> batch, std::chrono::milliseconds wait,
        const std::set<std::string>& required = {});
    std::map<std::string, std::string> collectMcpServers(
        detail::McpStartup& batch, std::vector<std::string>& pendingPrefixes);
    bool registerMcpServer(detail::McpConnection& server, std::string& why);
    std::string mcpContextAdvice() const;

    /// The explicit skill-set choice: `requested`, else `AgentConfig::skillSet`.
    /// One place, so a caller cannot read the config field twice and disagree.
    std::optional<std::string> requestedSkillSet(
        const std::optional<std::string>& requested) const;

    /// Report a declared `version:` pin against the version actually on disk.
    /// GAIA cannot enforce pins until versioned installs land (#2467), so it
    /// says so loudly rather than accepting the pin in silence (#2864).
    void reportVersionPin(const SkillRef& ref) const;

    // ---- State ----
    AgentConfig config_;
    ToolRegistry tools_;
    std::unique_ptr<OutputHandler> console_;
    LemonadeClient lemonade_;

    // Concurrency guard — Agent is NOT re-entrant. A second processQuery
    // call on the same Agent (from any thread) throws std::runtime_error.
    std::atomic<bool> inFlight_{false};
    /// The NPU, kept from a turn's first model call to its end.
    std::unique_ptr<MachineLock> npuTurnLock_;

    // Cancel flag — set by requestCancel(), checked between loop steps.
    // Reset at the start of each processQuery().
    std::atomic<bool> cancelled_{false};
    /// Set while a streamed reply's reasoning has passed cfg.reasoningBudget: the stream stops.
    std::atomic<bool> reasoningStopped_{false};
    // When the model call in flight must end, wall clock (turnClock ticks; 0 = no limit). A reply
    // that keeps streaming never trips a read timeout, so the stream is stopped at this time.
    std::atomic<std::chrono::steady_clock::rep> callCutoff_{0};
    bool pastCallCutoff() const {
        const auto at = callCutoff_.load();
        return at != 0 && turnClock().time_since_epoch().count() >= at;
    }
    std::function<bool()> cancelCheck_;
    struct AddedCancelCheck {
        std::function<bool()> check;
        std::weak_ptr<const void> owner;
        bool owned = false;
    };
    // Copied on write: helper and MCP threads read it while an embedder may add to it.
    mutable std::mutex addedCancelChecksMutex_;
    std::shared_ptr<const std::vector<AddedCancelCheck>> addedCancelChecks_ =
        std::make_shared<const std::vector<AddedCancelCheck>>();
    std::function<void(const json&)> stepLogger_;
    std::function<int()> requestTimeout_;
    ToolRunner toolRunner_;
    ModelGate modelGate_;
    RunBudget budget_;  // the running turn's (AgentConfig::maxTurnTokens / maxTurnSeconds)
    RunBudget* paidBy_ = nullptr;  // countTokensToward()
    UsageStats discardedUsage_;    // replies paid for and thrown away, until the turn's total takes them
    void nameBudgetStop(json& toolResult) const;
    bool userCancelRequested() const {
        // A stopped turn's flag stays set until the next turn starts; between turns it must not
        // cancel a model-list or load request made outside one.
        if ((cancelled_.load() && inFlight_.load()) || (cancelCheck_ && cancelCheck_())) return true;
        std::shared_ptr<const std::vector<AddedCancelCheck>> added;
        {
            std::lock_guard<std::mutex> lock(addedCancelChecksMutex_);
            added = addedCancelChecks_;
        }
        for (const auto& entry : *added) {
            // Held across the call, so a check never runs once its owner is gone.
            std::shared_ptr<const void> owner;
            if (entry.owned && !(owner = entry.owner.lock())) continue;
            if (entry.check()) return true;
        }
        return false;
    }
    // A user's stop is checked first, so one seen at the same moment as the budget wins.
    bool cancelRequested() const { return userCancelRequested() || budget_.stopped(); }

    // Mid-turn follow-up queue guarded by followupMutex_.
    mutable std::mutex followupMutex_;
    std::deque<std::string> pendingFollowups_;
    bool acceptingFollowups_ = false;
    std::function<void(const std::string&)> followupTakenCallback_;
    std::function<void(const std::vector<std::string>&)> followupReturnedCallback_;
    std::function<void(const json&)> contextCallback_;
    /// Hand the call's own count to contextCallback_: Lemonade's, else an online provider's.
    void reportContext(const UsageStats& call, const std::vector<Message>& messages,
                       const std::string& systemPrompt, const AgentConfig& cfg);
    std::shared_ptr<EventInbox> events_ = std::make_shared<EventInbox>();
    /// Append waiting events to `messages`, and to `taken`: what the running turn must answer.
    void drainEvents(std::vector<Message>& messages, std::vector<AgentEvent>& taken);

    struct StepCalls {
        const std::vector<ToolCall>* calls = nullptr;  // null outside a step
        const std::vector<json>* args = nullptr;
        size_t at = 0;
        unsigned long long serial = 0;
        bool createOnly = false;
    };
    StepCalls step_;

    AgentState executionState_ = AgentState::PLANNING;
    int planIterations_ = 0;

    struct ServerModelInfo {
        bool toolCalling = false;
        bool propsChecked = false;
        bool cloud = false;
        bool local = false;
        std::string cloudProvider;
        int contextWindow = 0;  // catalogContextWindow of the entry, 0 = none listed
    };
    std::optional<ServerModelInfo> lookupServerModel(const AgentConfig& cfg);

    std::vector<ToolCallRecord> turnToolCalls_;
    std::string turnRequest_;
    bool turnUsesNativeTools_ = false;
    /// setTurnMaterial() text as the model gets it: fenced, and cut to `maxBytes`.
    std::string frameTurnMaterial(const std::string& text, size_t maxBytes);
    std::string nextMaterial_;
    bool hasTurnMaterial_ = false;
    mutable std::mutex serverModelInfoMutex_;
    std::map<std::string, ServerModelInfo> serverModelInfo_;  // base URL + model id -> catalog metadata
    std::map<std::string, bool> toldNoProbeAnswer_;  // base URL + model id -> fallback already said; same mutex
    std::map<std::string, int> hostedWindows_;  // base URL + model id -> catalogue window (0 = none); same mutex
    int turnStep_ = 0;
    std::optional<long> toolRoom_;
    /// The reasoning of the reply callLlm() last read (streamed or not), for resendReasoning.
    std::string lastReasoning_;
    std::string lastReasoningField_;  // the field it came in
    size_t lastToolSchemaBytes_ = 0;  // the latest request's `tools` field as sent; 0 when it had none
    /// A server turned a request away for a reasoning field: nothing is sent back for the rest of the run.
    bool reasoningRefused_ = false;
    /// The model that refused an optional reasoning effort; it is sent none for the rest of the run.
    std::string effortRefusedBy_;
    /// When the turn's time limit (cfg.timeLimitSec) runs out; a tool's own timeout is cut to it.
    std::optional<std::chrono::steady_clock::time_point> turnDeadline_;
    /// The clock the time limit is measured on: the steady clock, moved on by `clockSkew_`, which
    /// only tests set (to run a 15-minute limit in a second).
    std::chrono::steady_clock::duration clockSkew_{};
    // Retries spent after a transient model failure this turn, and how many
    // of them followed an HTTP 429. Reset at the start of each turn.
    int turnLlmRetries_ = 0;
    int turnRateLimited_ = 0;
    struct WindowRetry {
        enum Phase { None, Restore, UseServerWindow } phase = None;
        std::string modelId;
        int size = 0;

        bool usingServerWindow(const std::string& model) const {
            return phase == UseServerWindow && modelId == model;
        }
    } turnWindowRetry_;
    double toolApprovalWait_ = 0.0;
    // The latest streamed request: when it went out and when its first piece arrived.
    std::optional<std::chrono::steady_clock::time_point> requestSentAt_, firstPieceAt_;
    // Whether the latest streamed request, which failed, had begun its answer or a tool call: thinking doesn't count.
    bool replyBegan_ = false;
    std::vector<Message> conversationHistory_;
    // Indexed only against the retained history. Keep the text out of history(), transcripts,
    // saved chats and exports. Cleared on any replacement of that history or model switch.
    std::vector<std::pair<size_t, std::string>> priorReasoning_;

    // Full text of recent tool outputs, by id, for read_tool_output.
    mutable std::mutex toolOutputsMutex_;
    std::map<int, std::string> toolOutputs_;
    std::map<int, std::set<std::string>> documentSources_;
    /// A file as it was when a tool last ran on it: a stored output of it is stale once it differs.
    struct FileStamp {
        std::string path;
        std::filesystem::file_time_type modified;
        std::uintmax_t size = 0;
    };
    std::map<std::string, FileStamp> callStamps_;  // tool-call id -> its file as that call left it
    std::map<int, FileStamp> toolOutputSources_;
    std::filesystem::path stampFileSource(const json& toolArgs, const std::string& callId);
    void rememberOutputSource(int id, const std::string& callId);
    /// "changed", "gone" or "" for a stored output's source file. Caller holds toolOutputsMutex_.
    std::string staleOutputReason(int id) const;
    int nextToolOutputId_ = 1;
    int turnFirstOutputId_ = 1;  // outputs from here on belong to the running turn
    std::atomic<int> readPageChars_{1 << 30};  // a read_tool_output page's most JSON characters
    // Said once per conversation: the oldest turns no longer reach the model.
    bool toldHistoryDropped_ = false;
    // Said once per conversation: turns were dropped with no user message left to carry the note.
    bool toldNoteNotPlaced_ = false;
    // Said once: the window is too small for a summary, so old turns are dropped.
    bool toldSummaryFloor_ = false;
    // The history messages a summary stands for, so a host that sends the whole chat
    // each turn (the sidecar) gets the same summary back without another model call.
    struct FoldedPrefix {
        size_t count = 0;
        std::string hash;
        std::string block;
    };
    std::optional<FoldedPrefix> foldedPrefix_;
    // The prefix whose summary call failed, or that a window too small to summarize
    // in has no room for (`count` == `drop`), matched like foldedPrefix_, so a host
    // that resends the whole chat each turn does not pay for the same failure every
    // turn. `drop` is where that attempt stopped sending turns, and `block` is the
    // summary (or note) that preceded them.
    struct FailedPrefix {
        size_t count = 0;
        std::string hash;
        size_t drop = 0;
        std::string block;
        // A server refusal overrides the byte estimate until the window grows.
        int refusedWindow = 0;
    };
    std::optional<FailedPrefix> failedPrefix_;
    // A summary call failed: the next try waits until the history outgrows its budget.
    bool summaryBackoff_ = false;
    // Tokens per byte of prompt text, measured on the last turn; 0 until then.
    double tokensPerByte_ = 0;
    size_t removedLastTurn_ = 0;
    // A summary call is running: thinking off, and at most this many seconds.
    int sideCallTimeoutSec_ = 0;
    bool pinsConversationSlot_ = false;
    std::string toolResultFolder_;  // where a very large tool result is saved; "" for none
    // callLlmResilient is sending the chat's own history: the one call that may take its slot.
    bool chatCall_ = false;

    // Security: persistent allowed-tools store (shared with tools_)
    std::shared_ptr<AllowedToolsStore> allowedToolsStore_;

    std::vector<std::unique_ptr<detail::McpStartup>> mcpStarts_;
    std::vector<MCPWarning> mcpStartupWarnings_;
    std::string mcpPendingNotice_;
    std::map<std::string, std::string> mcpLateFailures_;
    std::string mcpLargestServer_;
    std::string mcpSizeWarned_;

    // MCP clients and their configs (configs stored for reconnect)
    std::map<std::string, std::unique_ptr<MCPClient>> mcpClients_;
    std::map<std::string, json> mcpServerConfigs_;
    std::set<std::string> pausedMcpServers_;  // stopped by pauseMcpServers(), not lost
    ToolConfirmCallback mcpQuestionAsk_;
    std::atomic<bool> mcpQuestionDeclined_{false};
    /// Routes a server's question to mcpQuestionAsk_; a no-op while that is unset.
    void answerMcpQuestions(MCPClient& client, bool discovering = false);
    // The client for `name`, its server started again if it was paused; null when unknown.
    MCPClient* mcpClient(const std::string& name);

    // Cached system prompt
    mutable std::string cachedSystemPrompt_;
    mutable bool systemPromptDirty_ = true;

    // ---- Skill sets ----
    // Parsed lazily from the manifest on first skillSets() call, then cached.
    mutable std::optional<SkillSets> skillSets_;
    // The set currently active, and exactly which skills it brought in. The
    // second is what makes a switch retire only its own skills: anything loaded
    // outside a set is absent from it and therefore never unloaded.
    //
    // Written only by loadSkillSet(), which the caller serializes (see its
    // docs). The two writes take configMutex_ so the accessors can be read from
    // any thread; the writer's own reads are unlocked because it is the only
    // writer. skillLoader_ is mutation-side only and needs no lock.
    std::optional<std::string> activeSkillSet_;
    std::vector<std::string> skillSetLoaded_;
    SkillLoader* skillLoader_ = nullptr;

    // Mutex protecting config_ for concurrent setters / processQuery()
    mutable std::mutex configMutex_;

    // Response format templates (shared across all agents). Neither is sent
    // when native tool calling is active — the model then uses the OpenAI
    // function-calling protocol it was trained on.
    static const std::string RESPONSE_FORMAT_TEMPLATE;              // ResponseMode::Planning
    static const std::string CONVERSATIONAL_FORMAT_TEMPLATE;        // ResponseMode::Conversational
};

} // namespace gaia
