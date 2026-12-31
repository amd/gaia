// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/json_event_handler.h"

#include <algorithm>
#include <atomic>
#include <condition_variable>
#include <iostream>
#include <map>
#include <stdexcept>

#include "gaia/agent.h"
#include "gaia/http_client.h"
#include "gaia/secure_random.h"
#include "gaia/shell_guard.h"
#include "gaia/tool_registry.h"
#include "gaia/utf8.h"
#include "think_tags.h"

namespace gaia {

namespace {

constexpr const char* kLlmFailure = "Unable to complete task due to LLM error: ";
constexpr auto kTokenBatch = std::chrono::milliseconds(30);
constexpr size_t kMaxEventData = 20000;
constexpr auto kStopPoll = std::chrono::milliseconds(50);  // how often a waiting card asks whether its turn stopped

std::string dumps(const json& j) { return j.dump(-1, ' ', false, json::error_handler_t::replace); }

std::string clip(const std::string& s, size_t n) { return s.size() <= n ? s : utf8Clip(s, n) + "…"; }

std::string argOf(const json& args, const char* key) {
    if (args.is_object() && args.contains(key) && args[key].is_string()) return args[key].get<std::string>();
    return "";
}

// Drawn from the OS each time: an id seen on one card must not predict the next.
std::string newConfirmId() { return secureRandomHex(16); }

bool isDecision(const std::string& d) { return d == "allow" || d == "deny" || d == "always" || d == "timeout"; }

void requireStdio(JsonEventSchema schema, const char* what) {
    if (schema != JsonEventSchema::Stdio) {
        throw std::logic_error(std::string("JsonEventOutputHandler::") + what +
                               " is part of the stdio contract: construct the handler with "
                               "JsonEventOptions{JsonEventSchema::Stdio}");
    }
}

}  // namespace

// ---------------------------------------------------------------------------
// Shared state: the output and the open approvals
// ---------------------------------------------------------------------------

// The handler keeps no pointer to an agent: the agent holds this state through the callbacks
// attach() gives it, and only it calls them, so neither can outlive the other's use.
struct JsonEventOutputHandler::State {
    JsonEventSchema schema = JsonEventSchema::Legacy;
    std::ostream* out = nullptr;
    std::chrono::milliseconds timeout{};
    std::function<std::string(const std::string&)> shellNote;
    std::function<std::string(const std::string&)> toolNote;
    std::function<ToolConfirmResult(const std::string&, const json&, const std::function<ToolConfirmResult()>&)> policy;
    std::function<std::optional<std::string>(const std::string&)> grantOffer;
    std::function<void(const json&)> sink;

    std::mutex outMutex;
    bool outClosed = false;  // the handler is gone: its stream may be too

    std::mutex m;
    std::condition_variable cv;
    std::map<std::string, std::string> open;  // confirm_id -> decision, "" while waiting
    bool gone = false;                        // handler destroyed or output failed: nobody can answer
    std::atomic<bool> cancelled{false};       // until the next run starts
    std::atomic<bool> readerLost{false};      // the output failed: the run has nobody to report to
    std::atomic<bool> handlerGone{false};     // the handler was destroyed: it stops no more runs
    unsigned long long runs = 0;
    std::string runId;
    std::string baseUrl;  // the attached agent's model server, for the error a failed run ends in

    void write(const json& event) {
        bool failed = false;
        {
            std::lock_guard<std::mutex> lock(outMutex);
            if (outClosed) return;
            // Repaired first, so the embedder's own dump() of an event never throws.
            if (sink) return sink(json::parse(dumps(event)));
            try {
                *out << dumps(event) << "\n" << std::flush;
                failed = !*out;
            } catch (const std::ios_base::failure&) {
                failed = true;
            }
        }
        if (failed) readerLeft();
    }

    // Nobody can read a card any more, so none can be answered, and the run stops.
    void readerLeft() {
        std::lock_guard<std::mutex> lock(m);
        gone = true;
        readerLost = true;
        cv.notify_all();
    }

    bool stopRequested() const { return cancelled || readerLost; }

    // `agent` is the caller when the attached agent asks; null for an embedder's own prompt.
    // `stop`, when set, is asked while the card waits: true refuses it.
    ToolConfirmResult confirm(const std::string& tool, const json& asked, Agent* agent,
                              const std::function<bool()>& stop) {
        // The registry's risk note goes under the summary, not in the arguments shown.
        json args = asked;
        std::string riskNote;
        if (args.is_object() && args.contains("_risk_note")) {
            if (args["_risk_note"].is_string()) riskNote = args["_risk_note"].get<std::string>();
            args.erase("_risk_note");
        }
        std::string id;
        {
            std::lock_guard<std::mutex> lock(m);
            if (cancelled || gone) return ToolConfirmResult::UNATTENDED;
            do id = newConfirmId();
            while (open.count(id));
            // Open before the policy runs and the card goes out, so an answer is never early.
            open[id] = "";
        }
        struct Close {
            State& state;
            const std::string& id;
            ~Close() {
                std::lock_guard<std::mutex> lock(state.m);
                state.open.erase(id);
            }
        } close{*this, id};
        const std::function<ToolConfirmResult()> ask = [&] { return raise(id, tool, args, riskNote, agent, stop); };
        return policy ? policy(tool, args, ask) : ask();
    }

    // Send the card for the open approval `id` and wait for its answer.
    ToolConfirmResult raise(const std::string& id, const std::string& tool, const json& args,
                            const std::string& riskNote, Agent* agent, const std::function<bool()>& stop) {
        const std::optional<std::string> offered = grantOffer ? grantOffer(tool) : std::nullopt;
        const ToolInfo* info = agent ? agent->tools().findTool(tool) : nullptr;
        const std::string key = offered ? *offered : alwaysOffer(info, args, riskNote);
        const std::string note = shellNote && isShellTool(tool) ? shellNote(argOf(args, "command")) : "";
        const std::string extra = toolNote ? toolNote(tool) : "";
        const std::string notes = (extra.empty() ? "" : "\n\n" + visible(extra, Shown::Line)) +
                                  (riskNote.empty() ? "" : "\n\n" + visible(riskNote, Shown::Line));
        json event = {{"type", "needs_confirmation"},
                      {"run_id", ""},
                      {"action", visible(cardCall(tool, args).tool, Shown::Name)},
                      {"summary", approvalSummary(tool, args, note) + notes},
                      {"confirm_id", id}};
        // The summary cuts long text; the terminal UI shows this copy and asks for it to be read to the end.
        const std::string uncut = approvalFullSummary(tool, args);
        if (!uncut.empty()) {
            event["full_summary"] = uncut + (note.empty() ? "" : "\n\n" + visible(note, Shown::Line)) + notes;
        }
        if (tool != kPathAccessPrompt) event["risk"] = toolRisk(tool);
        if (!key.empty()) event["always_scope"] = grantLabel(key);
        // Which connector an MCP tool belongs to, so a card can name it.
        if (info && info->mcpServer) {
            event["mcp_server"] = *info->mcpServer;
            if (info->mcpToolName) event["mcp_tool"] = *info->mcpToolName;
        }

        std::unique_lock<std::mutex> lock(m);
        event["run_id"] = runId;
        lock.unlock();
        if (agent) agent->releaseNpu();
        write(event);
        lock.lock();
        const auto settled = [&] { return !open[id].empty() || cancelled || gone; };
        const auto now = std::chrono::steady_clock::now();
        // A timeout past the clock's end would overflow now + timeout: it means no deadline.
        const bool forever = timeout >= std::chrono::duration_cast<std::chrono::milliseconds>(
                                            (std::chrono::steady_clock::time_point::max)() - now);
        if (!stop) {
            if (forever) cv.wait(lock, settled);
            else cv.wait_until(lock, now + timeout, settled);
        } else {
            // A stopped turn (a Stop, a cancel check, the run budget) ends the wait too.
            // Asked with no lock held: a cancel check is the embedder's code.
            const auto deadline = forever ? (std::chrono::steady_clock::time_point::max)() : now + timeout;
            while (!settled()) {
                lock.unlock();
                const bool stopped = stop();
                lock.lock();
                if (stopped) return ToolConfirmResult::UNATTENDED;
                const auto tick = std::chrono::steady_clock::now();
                if (tick >= deadline) break;
                cv.wait_until(lock, (std::min)(deadline, tick + kStopPoll), settled);
            }
        }
        const std::string decision = open[id];
        if (stop && (decision == "allow" || decision == "always")) {
            // Asked once more: a stop requested since the last poll must win over an approval.
            lock.unlock();
            const bool stopped = stop();
            lock.lock();
            if (stopped) return ToolConfirmResult::UNATTENDED;
        }
        if (decision == "allow") return ToolConfirmResult::ALLOW_ONCE;
        // Without a grant key "always" was not offered: it allows this one call.
        if (decision == "always") return key.empty() ? ToolConfirmResult::ALLOW_ONCE : ToolConfirmResult::ALWAYS_ALLOW;
        // Only an answered "deny" is the user's no; timeouts, cancels and a gone reader are not.
        return decision == "deny" ? ToolConfirmResult::DENY : ToolConfirmResult::UNATTENDED;
    }

    bool answer(const std::string& id, std::string decision, std::string* why) {
        const auto say = [why](const std::string& s) {
            if (why) *why = s;
        };
        if (!isDecision(decision)) {
            say("unknown decision '" + decision + "': denied");
            decision = "deny";
        } else {
            say("");
        }
        std::lock_guard<std::mutex> lock(m);
        if (id.empty()) {
            if (decision != "deny" && decision != "timeout") {
                say("dropped '" + decision + "': approving needs the confirm_id of the card");
                return false;
            }
            bool any = false;
            for (auto& [_, d] : open) {
                if (d.empty()) {
                    d = decision;
                    any = true;
                }
            }
            if (!any) {
                say("dropped '" + decision + "': nothing is waiting for an answer");
                return false;
            }
            cv.notify_all();
            return true;
        }
        const auto it = open.find(id);
        if (it == open.end()) {
            say("dropped '" + decision + "' for " + id + ": no open approval has that confirm_id");
            return false;
        }
        if (!it->second.empty()) {
            say("dropped '" + decision + "' for " + id + ": it was already answered '" + it->second + "'");
            return false;
        }
        it->second = decision;
        cv.notify_all();
        return true;
    }

    void cancel() {
        std::lock_guard<std::mutex> lock(m);
        cancelled = true;
        cv.notify_all();
    }
};

// ---------------------------------------------------------------------------
// Construction
// ---------------------------------------------------------------------------

JsonEventOutputHandler::JsonEventOutputHandler() : JsonEventOutputHandler(JsonEventOptions{}) {}

JsonEventOutputHandler::JsonEventOutputHandler(JsonEventOptions options)
    : options_(std::move(options)), state_(std::make_shared<State>()) {
    if (options_.confirmTimeout.count() <= 0) {
        throw std::invalid_argument("JsonEventOptions::confirmTimeout must be positive, got " +
                                    std::to_string(options_.confirmTimeout.count()) + " ms");
    }
    state_->schema = options_.schema;
    state_->out = options_.out ? options_.out : &std::cout;
    state_->timeout = options_.confirmTimeout;
    state_->shellNote = options_.shellNote;
    state_->toolNote = options_.toolNote;
    state_->grantOffer = options_.grantOffer;
    state_->policy = options_.confirmPolicy;
    state_->sink = options_.sink;
}

JsonEventOutputHandler::~JsonEventOutputHandler() {
    {
        std::lock_guard<std::mutex> lock(state_->outMutex);
        state_->outClosed = true;
    }
    state_->handlerGone = true;
    std::lock_guard<std::mutex> lock(state_->m);
    state_->gone = true;
    state_->cv.notify_all();
}

// ---------------------------------------------------------------------------
// Approvals and run boundaries
// ---------------------------------------------------------------------------

void JsonEventOutputHandler::attach(Agent& agent) {
    requireStdio(options_.schema, "attach()");
    {
        std::lock_guard<std::mutex> lock(state_->m);
        // Shown in an error, so without any user:password@ part.
        state_->baseUrl = redactUrlCredentials(agent.config().baseUrl);
    }
    // Hold the state, not the handler, so a wait can outlive a replaced handler. `self` is only
    // used when the agent itself calls, so it is alive then.
    std::shared_ptr<State> state = state_;
    Agent* self = &agent;
    agent.setToolConfirmCallback(
        [state, self](const std::string& tool, const json& args) {
            return state->confirm(tool, args, self, [self] { return self->isCancelled(); });
        });
    // Weak: a handler since replaced must not keep stopping the agent's runs. Owned by the state,
    // so attaching again replaces this check and a destroyed handler's is dropped.
    std::weak_ptr<State> weak = state_;
    agent.addCancelCheck(
        [weak] {
            // The agent's confirm callback keeps the state alive past the handler, so ask it.
            const std::shared_ptr<State> alive = weak.lock();
            return alive && !alive->handlerGone && alive->stopRequested();
        },
        std::weak_ptr<const void>(state_));
}

ToolConfirmResult JsonEventOutputHandler::requestConfirmation(const std::string& tool, const json& args,
                                                              const std::function<bool()>& stopped) {
    requireStdio(options_.schema, "requestConfirmation()");
    flushTokens();
    // The handler may be destroyed while this waits: nothing of it is touched from here on.
    const std::shared_ptr<State> state = state_;
    return state->confirm(tool, args, nullptr, stopped);
}

bool JsonEventOutputHandler::answerConfirmation(const std::string& confirmId, const std::string& decision,
                                                std::string* why) {
    return state_->answer(confirmId, decision, why);
}

bool JsonEventOutputHandler::applyControl(const json& message, std::string* why) {
    const auto say = [why](const std::string& s) {
        if (why) *why = s;
    };
    if (!message.is_object() || !message.contains("gaia_control") || !message["gaia_control"].is_string()) {
        say("not a control message: it needs a string 'gaia_control'");
        return false;
    }
    const std::string verb = message["gaia_control"].get<std::string>();
    if (verb == "cancel") {
        cancelConfirmations();
        say("");
        return true;
    }
    if (verb != "tool_decision") {
        say("'" + verb + "' is not handled by JsonEventOutputHandler: it is the embedder's own policy");
        return false;
    }
    std::string fields[2];
    const char* names[2] = {"decision", "confirm_id"};
    for (int i = 0; i < 2; ++i) {
        if (!message.contains(names[i]) || message[names[i]].is_null()) continue;
        if (!message[names[i]].is_string()) {
            // An unreadable answer is not consent: the open approvals are denied.
            state_->answer("", "deny", nullptr);
            say(std::string("'") + names[i] + "' must be a string, got " + message[names[i]].type_name() +
                ": denied the open approvals");
            return false;
        }
        fields[i] = message[names[i]].get<std::string>();
    }
    return state_->answer(fields[1], fields[0], why);
}

void JsonEventOutputHandler::cancelConfirmations() { state_->cancel(); }

json JsonEventOutputHandler::finalUsage(const json& result) {
    json usage = json::object();
    const auto totals = result.find("usage");
    if (totals == result.end() || !totals->is_object()) return usage;
    const bool partial = totals->value("estimated", false);
    if (partial) {
        usage["estimated"] = true;
        if (!totals->contains("reported") || !totals->at("reported").is_object()) return usage;
        usage["reported"] = totals->at("reported");
    }
    // Older consumers understand only the flat keys. Give them the same
    // measured minimum, never the outer estimates. Do not add the two.
    const auto& measured = partial ? totals->at("reported") : *totals;
    const int input = measured.value(partial ? "input_tokens" : "prompt_tokens", 0);
    const int output = measured.value(partial ? "output_tokens" : "completion_tokens", 0);
    if (input > 0) {
        usage["input_tokens"] = input;
        usage["cached_tokens"] = measured.value("cached_tokens", 0);
    }
    if (output > 0 || (input > 0 && measured.contains(partial ? "output_tokens" : "completion_tokens")))
        usage["tokens"] = output;
    return usage;
}

void JsonEventOutputHandler::emitRunResult(const json& result) {
    requireStdio(options_.schema, "emitRunResult()");
    if (!result.is_object()) {
        throw std::invalid_argument(std::string("emitRunResult() needs the object Agent::processQuery() returns, got ") +
                                    result.type_name());
    }
    const std::string answer = result.value("result", "");
    const std::string status = result.value("status", "success");
    if (status == "cancelled") {
        resetStream();  // text of a stopped answer not sent yet is dropped with it
        json cancelled = {{"type", "final"}, {"answer", ""}};
        const auto measured = finalUsage(result);
        if (!measured.empty()) cancelled["usage"] = measured;
        if (options_.includeRunStatus) cancelled["status"] = status;
        emit(cancelled);
        return;
    }
    flushTokens();
    resetStream();
    // The text already streamed stands: a `final` would replace it with the reason it ends there.
    // A full context is the request's doing: the server did answer.
    if (status == "error" && (result.contains("reply_cut") || result.value("context_full", false))) {
        emit({{"type", "error"}, {"detail", answer}});
        return;
    }
    if (status == "error" && answer.rfind(kLlmFailure, 0) == 0) {
        std::string baseUrl;
        {
            std::lock_guard<std::mutex> lock(state_->m);
            baseUrl = state_->baseUrl;
        }
        const std::string where = baseUrl.empty() ? std::string("The model server") : "The model server at " + baseUrl;
        emit({{"type", "error"},
              {"detail", where + " did not answer: " + answer.substr(std::string(kLlmFailure).size())}});
        return;
    }
    json terminal = {{"type", "final"}, {"answer", answer}};
    if (options_.includeRunStatus) {
        terminal["status"] = status;
        if (result.contains("stop_reason") && result["stop_reason"].is_string()) {
            terminal["stop_reason"] = result["stop_reason"];
        }
    }
    json usage = finalUsage(result);
    if (result.value("steps_taken", 0) > 0) usage["steps"] = result["steps_taken"];
    // The step list's own calls are bookkeeping, not tools the turn used.
    long toolsUsed = result.value("tool_calls", 0L);
    if (result.contains("telemetry") && result["telemetry"].is_object() &&
        result["telemetry"].contains("tool_calls") && result["telemetry"]["tool_calls"].is_array()) {
        const json& calls = result["telemetry"]["tool_calls"];
        toolsUsed = static_cast<long>(std::count_if(calls.begin(), calls.end(), [](const json& c) {
            return !(c.is_object() && c.value("name", "") == "update_plan");
        }));
    }
    if (toolsUsed > 0) usage["tools_used"] = toolsUsed;
    if (result.value("cleared_tool_results", 0) > 0) {
        usage["cleared_tool_results"] = result["cleared_tool_results"];
        usage["cleared_tool_tokens"] = result.value("cleared_tool_tokens", 0L);
    }
    if (status == "error") {
        terminal["failed"] = true;
        if (result.contains("provider_error")) terminal["provider_error"] = result["provider_error"];
    }
    if (!usage.empty()) terminal["usage"] = usage;
    emit(terminal);
}

void JsonEventOutputHandler::emitRunError(const std::string& detail) {
    requireStdio(options_.schema, "emitRunError()");
    flushTokens();
    resetStream();
    emit({{"type", "error"}, {"detail", detail}});
}

// ---------------------------------------------------------------------------
// Core emit — one JSON object per line, flushed immediately
// ---------------------------------------------------------------------------

void JsonEventOutputHandler::emit(const json& event) {
    state_->write(event);
}

void JsonEventOutputHandler::status(const std::string& message) {
    flushTokens();
    if (!message.empty()) emit({{"type", "status"}, {"message", message}});
}

void JsonEventOutputHandler::flushTokens() {
    std::lock_guard<std::mutex> lock(streamMutex_);
    flushTokensLocked();
}

void JsonEventOutputHandler::flushTokensLocked() {
    if (pending_.empty()) return;
    // Taken out first: a sink that throws on it must not meet it again on every later event.
    const std::string text = std::move(pending_);
    pending_.clear();
    lastTokens_ = std::chrono::steady_clock::now();
    emit({{"type", "token"}, {"delta", text}});
}

void JsonEventOutputHandler::resetStream() {
    std::lock_guard<std::mutex> lock(streamMutex_);
    inThink_ = false;
    held_.clear();
    pending_.clear();
}

// ---------------------------------------------------------------------------
// Core Progress/State
// ---------------------------------------------------------------------------

void JsonEventOutputHandler::printProcessingStart(const std::string& /*query*/,
                                                   int maxSteps,
                                                   const std::string& /*modelId*/) {
    // Reset counters for the new query.
    stepsTaken_ = 0;
    stepsLimit_ = maxSteps;
    toolsUsed_ = 0;
    currentTool_.clear();
    ranTool_.clear();
    if (!stdio()) return;  // No event — matches Python SSEOutputHandler behavior.
    {
        std::lock_guard<std::mutex> lock(state_->m);
        state_->runId = "run-" + std::to_string(++state_->runs);
        state_->cancelled = false;
    }
    resetStream();
    status("Thinking");
}

void JsonEventOutputHandler::printStepHeader(int stepNum, int stepLimit) {
    stepsTaken_ = stepNum;
    stepsLimit_ = stepLimit;
    if (stdio()) return;
    emit({{"type", "step"},
          {"step", stepNum},
          {"total", stepLimit},
          {"status", "started"}});
}

void JsonEventOutputHandler::printStateInfo(const std::string& message) {
    if (stdio()) return;
    emit({{"type", "status"},
          {"status", "warning"},
          {"message", message}});
}

void JsonEventOutputHandler::printThought(const std::string& thought) {
    if (thought.empty() || stdio()) return;
    emit({{"type", "thinking"},
          {"content", thought}});
}

void JsonEventOutputHandler::printGoal(const std::string& goal) {
    if (goal.empty() || stdio()) return;
    emit({{"type", "status"},
          {"status", "working"},
          {"message", goal}});
}

json planOnWire(const json& plan, int currentStep) {
    json steps = json::array();
    for (const auto& step : plan) {
        if (step.is_string()) {
            steps.push_back({{"description", step}});
        } else if (step.is_object() && step.contains("tool") && step["tool"].is_string()) {
            json s = {{"tool", step["tool"]}};
            if (step.contains("tool_args") && step["tool_args"].is_object()) s["args"] = step["tool_args"];
            if (step.contains("description") && step["description"].is_string()) s["description"] = step["description"];
            steps.push_back(std::move(s));
        }
    }
    return {{"steps", std::move(steps)}, {"current_step", currentStep}};
}

void JsonEventOutputHandler::printPlan(const json& plan, int currentStep) {
    if (stdio()) {
        // -1 is a plan the model only sketched in its JSON reply; the checklist it keeps has a step.
        if (currentStep < 0 || !plan.is_array() || plan.empty()) return;
        flushTokens();
        emit({{"type", "status"}, {"message", ""}, {"plan", planOnWire(plan, currentStep)}});
        return;
    }
    emit({{"type", "plan"},
          {"steps", plan},
          {"current_step", currentStep}});
}

// ---------------------------------------------------------------------------
// Tool Execution
// ---------------------------------------------------------------------------

void JsonEventOutputHandler::printToolUsage(const std::string& toolName) {
    currentTool_ = ranTool_ = toolName;
    ++toolsUsed_;
    if (stdio()) {
        flushTokens();
        return;
    }
    emit({{"type", "tool_start"},
          {"tool", toolName}});
}

void JsonEventOutputHandler::printToolComplete() {
    if (stdio()) return;
    emit({{"type", "tool_end"},
          {"success", true}});
}

void JsonEventOutputHandler::prettyPrintJson(const json& data,
                                              const std::string& title) {
    if (stdio()) {
        // The checklist itself is the plan event; its bookkeeping call is not a step of the work.
        if (currentTool_ == "update_plan") return;
        if (title == "Tool Args") {
            if (currentTool_ == "call_tool" && data.is_object() && data.contains("name") && data["name"].is_string()) {
                ranTool_ = data["name"].get<std::string>();
            }
            json event = {{"type", "tool_call"}, {"tool", currentTool_},
                          {"args", data.is_object() ? data : json::object()}};
            const std::string narration = toolNarration(currentTool_, data);
            if (!narration.empty()) event["narration"] = narration;
            emit(event);
        } else if (title == "Tool Result") {
            json shown = data;
            const std::string dumped = dumps(data);
            if (dumped.size() > kMaxEventData) shown = {{"truncated", true}, {"text", clip(dumped, kMaxEventData)}};
            // Only the same data-only skill cards as the Agent UI's render map.
            // Never let an arbitrary package nominate a media file to open.
            if (currentTool_ == "run_skill_tool" && shown.is_object() && shown.value("status", "") == "success") {
                const auto name = shown.value("skill_tool", "");
                const bool calculator = name == "calculators/show_tip_calculator" ||
                                        name == "calculators/show_loan_calculator";
                const bool guide = name == "guides/show_recipe" || name == "guides/show_workout" ||
                                   name == "guides/show_how_to" || name == "guides/show_checklist" ||
                                   name == "guides/show_itinerary";
                const auto& result = shown["result"];
                if ((calculator || guide) && result.is_object() && result.contains("ok") && result["ok"] == true &&
                    result.contains("data") && result["data"].is_object() && result["data"].contains("kind") &&
                    result["data"]["kind"] == (calculator ? "calculator" : "guide")) {
                    emit({{"type", "tool_result"}, {"tool", currentTool_}, {"data", result["data"]},
                          {"render", result["data"]["kind"]}, {"preview", toolResultPreview(currentTool_, data)}});
                    return;
                }
            }
            emit({{"type", "tool_result"}, {"tool", currentTool_}, {"data", shown},
                  {"preview", toolResultPreview(ranTool_, data)}});
        }
        return;
    }
    if (title == "Tool Args") {
        // Emit tool_args with the full argument object.
        emit({{"type", "tool_args"},
              {"tool", currentTool_},
              {"args", data}});
    } else if (title == "Tool Result") {
        // Build a tool_result event from the result JSON.
        std::string status;
        if (data.is_object() && data.contains("status") && data["status"].is_string()) {
            status = data["status"].get<std::string>();
        }
        const auto commandFailure = shellCommandFailure(currentTool_, data);
        json event = {
            {"type", "tool_result"},
            {"title", currentTool_},
            {"success", status != "error" && status != "denied" && !commandFailure}
        };

        // Include command_output if the tool result has stdout/stderr.
        if (data.contains("stdout") || data.contains("stderr") || data.contains("output")) {
            json cmdOutput;
            if (data.contains("stdout")) cmdOutput["stdout"] = data["stdout"];
            if (data.contains("stderr")) cmdOutput["stderr"] = data["stderr"];
            if (data.contains("output")) cmdOutput["output"] = data["output"];
            event["command_output"] = cmdOutput;
        }

        // Summary: prefer error message, then a short description.
        if (data.contains("error")) {
            event["summary"] = data["error"];
        } else if (commandFailure) {
            event["summary"] = *commandFailure;
        } else if (data.contains("stdout") && data["stdout"].is_string()) {
            const auto& out = data["stdout"].get_ref<const std::string&>();
            event["summary"] = out.size() > 200 ? out.substr(0, 200) + "..." : out;
        } else {
            event["summary"] = status.empty() ? std::string("completed") : status;
        }

        event["result_data"] = data;
        emit(event);
    } else {
        // Generic JSON output — emit as status info.
        emit({{"type", "status"},
              {"status", "info"},
              {"message", data.dump(-1, ' ', false, json::error_handler_t::replace)}});
    }
}

void JsonEventOutputHandler::printToolProgress(const std::string& phase, const std::string& message) {
    if (!stdio()) {
        OutputHandler::printToolProgress(phase, message);
        return;
    }
    emit({{"type", "status"}, {"message", message}, {"phase", phase}});
}

void JsonEventOutputHandler::printStructuredProgress(const std::string& phase, const std::string& message,
                                                     const json& fields) {
    if (!stdio()) return printToolProgress(phase, message);
    json event = fields;
    event.update(json{{"type", "status"}, {"message", message}, {"phase", phase}});
    emit(event);
}

void JsonEventOutputHandler::printToolOutput(const std::vector<std::string>& lines) {
    if (!stdio() || lines.empty()) return;
    emit({{"type", "status"}, {"phase", "command_output"}, {"message", lines.back()}, {"lines", lines}});
}

void JsonEventOutputHandler::printHistoryCut(const std::string& message, int turns, long tokens, bool lost) {
    if (!stdio()) {
        OutputHandler::printHistoryCut(message, turns, tokens, lost);
        return;
    }
    flushTokens();
    emit({{"type", "status"}, {"message", message}, {"history_cut", {{"turns", turns}, {"tokens", tokens}}}});
}

void JsonEventOutputHandler::printReasoningProgress(size_t words) {
    if (!stdio()) return;
    emit({{"type", "status"}, {"phase", "reasoning"}, {"words", words},
          {"message", "Reasoning - " + std::to_string(words) + " words so far"}});
}

void JsonEventOutputHandler::printReasoningDelta(const std::string& piece) {
    std::lock_guard<std::mutex> lock(streamMutex_);
    emitReasoningLocked(piece);
}

void JsonEventOutputHandler::emitReasoningLocked(const std::string& piece) {
    if (!stdio() || !options_.reasoningDeltas || piece.empty()) return;
    flushTokensLocked();  // answer text the model wrote before this thought goes first
    emit({{"type", "reasoning"}, {"delta", piece}});
}

// ---------------------------------------------------------------------------
// Status Messages
// ---------------------------------------------------------------------------

void JsonEventOutputHandler::printError(const std::string& message) {
    // Under the stdio contract `error` ends a run, so a step's error is a status line.
    if (stdio()) return status(message);
    emit({{"type", "agent_error"},
          {"content", message}});
}

void JsonEventOutputHandler::printWarning(const std::string& message) {
    if (stdio()) return status(message);
    emit({{"type", "status"},
          {"status", "warning"},
          {"message", message}});
}

void JsonEventOutputHandler::printKeyedWarning(const std::string& message, const std::string& key,
                                               const json& params) {
    if (!stdio()) return printWarning(message);
    flushTokens();
    emit({{"type", "status"}, {"message", message}, {"level", "warning"}, {"key", key}, {"params", params}});
}

void JsonEventOutputHandler::printInfo(const std::string& message) {
    if (stdio()) return status(message);
    emit({{"type", "status"},
          {"status", "info"},
          {"message", message}});
}

// ---------------------------------------------------------------------------
// Progress Indicators
// ---------------------------------------------------------------------------

void JsonEventOutputHandler::startProgress(const std::string& message) {
    if (stdio()) return;
    emit({{"type", "status"},
          {"status", "working"},
          {"message", message}});
}

void JsonEventOutputHandler::stopProgress() {
    // No event — progress end is implicit when the next event arrives.
}

// ---------------------------------------------------------------------------
// Completion
// ---------------------------------------------------------------------------

void JsonEventOutputHandler::printFinalAnswer(const std::string& answer,
                                               const UsageStats& usage) {
    // Stdio: the run's `final` comes from emitRunResult(), once per run.
    if (stdio()) return;
    json event = {{"type", "answer"},
                  {"content", answer},
                  {"steps", stepsTaken_},
                  {"tools_used", toolsUsed_}};
    if (usage.totalTokens > 0) {
        event["usage"] = usage.toJson();
    }
    emit(event);
}

void JsonEventOutputHandler::printCompletion(int stepsTaken, int stepsLimit) {
    if (stdio()) return;
    emit({{"type", "status"},
          {"status", "complete"},
          {"steps", stepsTaken},
          {"total", stepsLimit}});
}

// ---------------------------------------------------------------------------
// Streaming
// ---------------------------------------------------------------------------

void JsonEventOutputHandler::printStreamToken(const std::string& token) {
    if (!stdio()) {
        emit({{"type", "chunk"},
              {"content", token}});
        return;
    }
    std::lock_guard<std::mutex> lock(streamMutex_);
    // Reasoning stays out of the answer. A tag may be split across tokens, so a possible
    // tag prefix is held back.
    // One event per token fills a pipe faster than a UI draws it, so tokens go in small batches.
    for (const auto& [inside, piece] : detail::splitThinkTags(token, inThink_, held_).pieces) {
        if (inside) {
            emitReasoningLocked(piece);
        } else {
            pending_ += piece;
        }
    }
    if (std::chrono::steady_clock::now() - lastTokens_ >= kTokenBatch) flushTokensLocked();
}

void JsonEventOutputHandler::printStreamEnd() {
    // Legacy: no event — stream end is signaled by the answer event.
    if (!stdio()) return;
    {
        std::lock_guard<std::mutex> lock(streamMutex_);
        if (!inThink_) pending_ += held_;
        flushTokensLocked();
    }
    resetStream();
}

void JsonEventOutputHandler::printAnswerRetracted(const std::string&) {
    if (stdio()) {
        resetStream();
        emit({{"type", "status"},
              {"phase", "answer_check"},
              {"message", "Checking the answer"},
              {"retracts_answer", true}});
        return;
    }
    emit({{"type", "status"},
          {"status", "working"},
          {"phase", "answer_check"},
          {"message", "Checking the answer"},
          {"retracts_answer", true}});
}

} // namespace gaia
