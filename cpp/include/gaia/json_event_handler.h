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
#include <string>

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
    /// How long an approval waits before it is refused as unanswered.
    std::chrono::milliseconds confirmTimeout = std::chrono::minutes(15);
    /// The warning a shell command's card carries under the command, "" for none. With
    /// gaiacpp's GaiaAgent: `[&agent](const std::string& c) { return agent.shellApprovalNote(c); }`.
    std::function<std::string(const std::string& command)> shellNote;
};

/// How visible() writes a field. Prose keeps its line breaks; Line codes them.
/// Name (a path, URL, id, program or "always allow" label) codes every character
/// kept in prose and every variation selector too, CR included, as Python's
/// visible_strict does; Command does the same to a command's words but keeps
/// its tabs and line breaks.
enum class Shown { Prose, Line, Name, Command };

/// Characters that hide or reorder text written as [U+XXXX], as the Python agent's
/// approval cards show them, so the card reads as the call. Bytes that aren't
/// UTF-8 pass through unchanged. Every approval card goes through it.
GAIA_API std::string visible(const std::string& raw, Shown how = Shown::Prose);

/// The body of an approval card: what the call will do, with no tool name or JSON,
/// and `shellNote` (see JsonEventOptions::shellNote) under a command.
GAIA_API std::string approvalSummary(const std::string& tool, const json& args,
                                     const std::string& shellNote = "");

/// A card's `risk`: execute, read or write.
GAIA_API std::string toolRisk(const std::string& tool);

/// What an "always" answer covers, as a card's `always_scope` says it, from its grant key.
GAIA_API std::string grantLabel(const std::string& key);

/// The one-line `narration` of a tool_call event, "" for a tool with none.
GAIA_API std::string toolNarration(const std::string& tool, const json& args);

/// The `preview` of a tool_result event: one plain line on what the call did.
GAIA_API std::string toolResultPreview(const std::string& tool, const json& result);

/// Emits structured JSONL events for gaia-tui, the Agent UI, or any embedder.
///
/// Thread-safe: lines are written whole under a mutex, and requestConfirmation(),
/// answerConfirmation(), applyControl() and cancelConfirmations() may be called
/// from any thread while the handler exists.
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
    /// agent's confirm callback; a cancel check set before attach() still stops
    /// the run, but one set after it replaces the handler's. Attach once. The
    /// handler keeps no reference to the agent, so either may be destroyed first.
    /// Throws std::logic_error under the Legacy schema.
    void attach(Agent& agent);

    /// Emit needs_confirmation for one call and block until it is answered,
    /// cancelled, timed out or the handler is destroyed. For an embedder's own
    /// prompts, from any thread; its cards offer no "always".
    ToolConfirmResult requestConfirmation(const std::string& tool, const json& args);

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
    void printReasoningProgress(size_t words) override;

    // === Status Messages ===
    void printError(const std::string& message) override;
    void printWarning(const std::string& message) override;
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

    /// Shared with the confirm callback, so a wait outlives a destroyed handler safely.
    struct State;

private:
    /// Write a JSON object as a single line.
    void emit(const json& event);
    bool stdio() const { return options_.schema == JsonEventSchema::Stdio; }

    // Stdio schema: a non-empty status line, after any held answer text.
    void status(const std::string& message);
    void flushTokens();
    void flushTokensLocked();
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
