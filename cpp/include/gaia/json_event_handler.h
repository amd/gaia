// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// JSON-line event output handler for TUI / WebUI integration.
//
// Two schemas, one JSON object per line:
//   - Legacy (default): the SSE event protocol in docs/plans/cpp-webui-integration.md.
//   - Stdio: the `gaiacpp --stdio` contract (docs/cpp/gaia-agent.mdx), approvals included.
//
// Usage (legacy):
//   agent.setOutputHandler(std::make_unique<gaia::JsonEventOutputHandler>());
//   agent.config().structuredEvents = true;
//   agent.config().streaming = false;  // avoid raw JSON tokens
//
// Usage (stdio contract, with approvals):
//   auto events = std::make_unique<gaia::JsonEventOutputHandler>(
//       gaia::JsonEventOptions{gaia::JsonEventSchema::Stdio});
//   gaia::JsonEventOutputHandler* h = events.get();
//   h->attach(agent);  // CONFIRM tools now raise needs_confirmation
//   agent.setOutputHandler(std::move(events));
//   // any thread: h->answerConfirmation(confirmId, "allow");
//   h->emitRunResult(agent.processQuery(q));  // the turn's one final/error

#pragma once

#include <chrono>
#include <functional>
#include <iostream>
#include <memory>
#include <mutex>
#include <optional>
#include <string>

#include "gaia/approval_text.h"
#include "gaia/auto_review.h"
#include "gaia/console.h"
#include "gaia/export.h"

namespace gaia {

class Agent;

enum class JsonEventSchema {
    Legacy,  ///< step / thinking / tool_start / tool_result / answer ... (SSE protocol)
    Stdio,   ///< status / token / tool_call / tool_result / needs_confirmation / final / error
};

struct JsonEventOptions {
    JsonEventSchema schema = JsonEventSchema::Legacy;
    /// Where lines go; null = std::cout. Must outlive the handler.
    std::ostream* out = nullptr;
    /// How long an approval waits before it is refused as unanswered. An attached agent's
    /// card is also refused as soon as its turn stops: a Stop, a cancel check, or the run
    /// budget (maxTurnTokens / maxTurnSeconds).
    std::chrono::milliseconds confirmTimeout = std::chrono::minutes(15);
    /// The warning a shell command's card carries under the command, "" for none. With
    /// gaiacpp's GaiaAgent: `[&agent](const std::string& c) { return agent.shellApprovalNote(c); }`.
    std::function<std::string(const std::string& command)> shellNote;
    /// One more line a tool's card carries under its summary, "" for none: something the
    /// person should know before approving that the call's arguments don't show.
    std::function<std::string(const std::string& tool)> toolNote;
    /// The grant key "always" covers on this card in place of the tool's own ("" offers none), or
    /// nullopt to leave it to the tool. "Always" is then returned as ALWAYS_ALLOW; saving it is the embedder's.
    std::function<std::optional<std::string>(const std::string& tool)> grantOffer;
    /// The embedder's policy around every approval: return a result to settle the call with
    /// no card, or `ask()` to raise the card and wait. Runs on the asking thread, no lock held.
    /// The approval is open from before it runs, so a deny or timeout with no id sent once
    /// the policy has started is never lost.
    std::function<ToolConfirmResult(const std::string& tool, const json& args,
                                    const std::function<ToolConfirmResult()>& ask)>
        confirmPolicy;
    /// Asked just before a card goes out: an allow runs the call with no card, anything else
    /// puts its cardFields() on the card. `warned` says GAIA's own checks put a warning on it.
    std::function<AutoVerdict(const std::string& tool, const json& args, bool warned)> review;
    /// Takes every event in place of `out`, one call at a time, for an embedder that writes
    /// the lines itself. A reader that left is then the embedder's to notice. Every string
    /// in an event is valid UTF-8 (bytes that are not become U+FFFD), so dump() never throws.
    /// What the sink throws reaches the caller of the handler's method.
    std::function<void(const json& event)> sink;
    /// Carry the engine outcome on stdio finals for SDK clients.
    bool includeRunStatus = false;
    /// Stdio only: also send the model's reasoning as it streams, as
    /// `{"type": "reasoning", "delta"}` events (reasoning_content, or text inside
    /// <think> tags). Off by default, so a reader of the stdio contract sees no new event.
    bool reasoningDeltas = false;
};

/// A checklist the agent keeps (printPlan with a current step) as the `plan` a `status`
/// event carries: `{"steps": [{"description"} or {"tool", "args"}], "current_step"}`.
GAIA_API json planOnWire(const json& plan, int currentStep);

/// Emits structured JSONL events for gaia-tui, the Agent UI, or any embedder.
///
/// Thread-safe: lines are written whole under a mutex, and requestConfirmation(),
/// answerConfirmation(), applyControl() and cancelConfirmations() may be called
/// from any thread while the handler exists. Only a wait inside requestConfirmation()
/// (and the attached agent's own card) may still be running when the handler is
/// destroyed; every other call must have returned first.
class GAIA_API JsonEventOutputHandler : public OutputHandler {
public:
    JsonEventOutputHandler();
    explicit JsonEventOutputHandler(JsonEventOptions options);
    /// Refuses (UNATTENDED) every approval still waiting.
    ~JsonEventOutputHandler() override;

    JsonEventOutputHandler(const JsonEventOutputHandler&) = delete;
    JsonEventOutputHandler& operator=(const JsonEventOutputHandler&) = delete;

    // --- Approvals (Stdio schema) ---

    /// Route the agent's CONFIRM-policy tools through needs_confirmation events,
    /// and stop its run on cancelConfirmations() or a failed output. Replaces the
    /// agent's confirm callback and adds a cancel check beside the embedder's own
    /// (Agent::addCancelCheck). Attaching again replaces that check rather than adding
    /// another. The handler keeps no reference to the agent, so either may be destroyed
    /// first; a destroyed handler's check is dropped.
    /// Throws std::logic_error under the Legacy schema.
    void attach(Agent& agent);

    /// Emit needs_confirmation for one call and block until it is answered,
    /// cancelled, timed out or the handler is destroyed. For an embedder's own
    /// prompts, from any thread; its cards offer no "always". `stopped`, when given,
    /// is asked several times a second, with no lock held, while the card waits: true
    /// refuses it (UNATTENDED). Pass `[&agent] { return agent.isCancelled(); }` for a
    /// prompt raised inside a turn, so the turn's Stop and run budget end the wait.
    ToolConfirmResult requestConfirmation(const std::string& tool, const json& args,
                                          const std::function<bool()>& stopped = {});

    /// Answer an open approval, as the `tool_decision` control does:
    /// `decision` is allow, deny, always or timeout; any other value denies.
    /// With an empty id, deny and timeout answer every open approval and
    /// allow/always are dropped, so a late yes can't approve the next card.
    /// Returns false, changing nothing, for an unknown, closed or already
    /// answered id; `why` (optional) then says which.
    bool answerConfirmation(const std::string& confirmId, const std::string& decision,
                            std::string* why = nullptr);

    /// Apply a `{"gaia_control": "tool_decision" | "cancel", ...}` message as
    /// `gaiacpp --stdio` does. A tool_decision with a field of the wrong type
    /// denies the open approvals and returns false. Other verbs are the
    /// embedder's own policy: they return false and change nothing.
    bool applyControl(const json& message, std::string* why = nullptr);

    /// Refuse every open approval, and every new one until the next run starts.
    /// An attached agent stops its run at its next cancel check.
    void cancelConfirmations();

    // --- Run boundaries (Stdio schema) ---

    /// Emit the run's one terminal event from Agent::processQuery()'s result:
    /// `final` with `usage`, an empty `final` when cancelled, or `error` naming
    /// the model server the agent had when attached, when
    /// the model server could not answer.
    void emitRunResult(const json& result);

    /// Emit an `error` terminal event, e.g. for an exception processQuery() threw.
    void emitRunError(const std::string& detail);

    // === Core Progress/State ===
    void printProcessingStart(const std::string& query, int maxSteps,
                              const std::string& modelId) override;
    void printStepHeader(int stepNum, int stepLimit) override;
    void printStateInfo(const std::string& message) override;
    void printThought(const std::string& thought) override;
    void printGoal(const std::string& goal) override;
    void printPlan(const json& plan, int currentStep) override;

    // === Tool Execution ===
    void printToolUsage(const std::string& toolName) override;
    void printToolComplete() override;
    void prettyPrintJson(const json& data, const std::string& title) override;
    void printToolProgress(const std::string& phase, const std::string& message) override;
    void printStructuredProgress(const std::string& phase, const std::string& message, const json& fields) override;
    void printToolOutput(const std::vector<std::string>& lines) override;
    void printHistoryCut(const std::string& message, int turns, long tokens, bool lost) override;
    void printReasoningProgress(size_t words) override;
    void printReasoningDelta(const std::string& piece) override;

    // === Status Messages ===
    void printError(const std::string& message) override;
    void printWarning(const std::string& message) override;
    void printKeyedWarning(const std::string& message, const std::string& key, const json& params) override;
    void printInfo(const std::string& message) override;

    // === Progress Indicators ===
    void startProgress(const std::string& message) override;
    void stopProgress() override;

    // === Completion ===
    void printFinalAnswer(const std::string& answer,
                          const UsageStats& usage = {}) override;
    void printCompletion(int stepsTaken, int stepsLimit) override;

    // === Streaming ===
    void printStreamToken(const std::string& token) override;
    void printStreamEnd() override;
    void printAnswerRetracted(const std::string& detail) override;

private:
    /// Shared with the confirm callback, so a wait outlives a destroyed handler safely.
    struct State;

    /// Write a JSON object as a single line.
    void emit(const json& event);
    bool stdio() const { return options_.schema == JsonEventSchema::Stdio; }

    // Stdio schema: a non-empty status line, after any held answer text.
    void status(const std::string& message);
    void flushTokens();
    void flushTokensLocked();
    void emitReasoningLocked(const std::string& piece);
    void resetStream();

    JsonEventOptions options_;
    std::shared_ptr<State> state_;

    std::string currentTool_;
    int stepsTaken_ = 0;
    int stepsLimit_ = 0;
    int toolsUsed_ = 0;

    // Stdio schema: answer text held back from <think> tags and batched, under streamMutex_
    // because requestConfirmation() may flush it from another thread.
    std::mutex streamMutex_;
    bool inThink_ = false;
    std::string held_;
    std::string pending_;
    std::chrono::steady_clock::time_point lastTokens_{};
};

} // namespace gaia
