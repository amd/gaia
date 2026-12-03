// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// A plan the model writes once and the agent loop ticks.
// Ported from Python: src/gaia/agents/base/plan_tracker.py
//
// The model opens its reply to a multi-step request with "Plan:" and a numbered
// list. From then on nothing here asks the model anything: a step is marked
// done, failed or left open from the results of the tool calls alone.
//
// Invariant: a step that names a file or web address, or describes a change, is
// never marked done without a successful tool call of this request behind it.

#pragma once

#include <cstddef>
#include <map>
#include <optional>
#include <set>
#include <string>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>
#include "gaia/export.h"

namespace gaia {

using json = nlohmann::json;

/// The system-prompt section that asks for a plan.
GAIA_API extern const char* const kPlanInstruction;
/// Sent with each request, where a model attends more than to its system prompt.
GAIA_API extern const char* const kPlanHint;
/// Rides on a tool result once, when a request is several calls in with no plan.
GAIA_API extern const char* const kPlanReminder;
/// The one note after a step fails; `{step}` is replaced with the step.
GAIA_API extern const char* const kPlanRevise;

/// Whether the agent asks for a plan and ticks it. On unless GAIA_AGENT_PLANS
/// says otherwise; throws std::invalid_argument for a value that is not a boolean.
GAIA_API bool plansEnabled();

/// Whether the user's own words ask for a plan, which is then theirs to read.
GAIA_API bool asksForPlan(const std::string& request);

/// The list under a "Plan:" line (or a plan written on one line), if any.
/// Steps a first plan needs; a revision may list only the steps left (1).
constexpr size_t kPlanMinSteps = 3;
GAIA_API std::optional<std::vector<std::string>> parsePlan(const std::string& text,
                                                           size_t minSteps = kPlanMinSteps);

/// The longest numbered list of steps in a model's thinking text, if it reads as a plan.
GAIA_API std::optional<std::vector<std::string>> planFromThinking(const std::string& text);

/// `text` without its "Plan:" block. With `only`, the block is removed only
/// when it is that plan: a plan the user asked for is theirs to read.
GAIA_API std::string stripPlan(const std::string& text, const std::vector<std::string>* only = nullptr,
                               size_t minSteps = kPlanMinSteps);

/// The file names and web addresses a step mentions, lower-cased.
GAIA_API std::set<std::string> planTargetsIn(const std::string& text);

/// What a tool call worked on: file names and web addresses in its arguments.
GAIA_API std::set<std::string> planTargetsOf(const json& args);
/// The folder a step names right before each file name, by file name.
GAIA_API std::map<std::string, std::string> planFoldersIn(const std::string& text);
/// The folder each file a tool call named sits in, or "" when it gave none.
GAIA_API std::map<std::string, std::string> planFoldersOf(const json& args);

/// The note that sends an early answer back, naming the steps still to do.
GAIA_API std::string planSendBackNote(const std::vector<std::string>& steps);

/// Keeps a streamed reply's opening "Plan:" block off the screen.
///
/// Leading thinking inside <think> tags passes straight through, and the reply
/// is judged from where it ends. A reply that does not open with a plan passes
/// straight through too. One that does is held whole until it ends, because
/// only then is it known whether it was a step of the work (the plan is
/// dropped) or the answer (it is shown).
class GAIA_API PlanTextFilter {
public:
    /// Add `chunk`; returns the text that is safe to show now.
    std::string feed(const std::string& chunk);
    /// The reply ended; returns what was held, without the plan unless `keepPlan`.
    std::string flush(bool keepPlan, size_t minSteps = kPlanMinSteps);

private:
    std::pair<std::string, bool> step();

    std::string held_;
    bool passing_ = false;
    bool thinking_ = false;
    bool rearmed_ = false;  // thinking ended once; the reply after it is judged once
};

/// Marks the steps of a plan from what the tool calls of this request did.
class GAIA_API PlanTracker {
public:
    enum class Status { Open, Done, Failed };

    /// The tools the agent has, and which of them change something.
    void configure(const std::set<std::string>& toolNames, const std::set<std::string>& changeTools);

    /// A new user request: forget what earlier tool calls did.
    void resetRequest();

    /// Adopt `items` as the plan. Returns whether the list changed.
    bool setSteps(const std::vector<std::string>& items);

    /// Record one finished tool call. Returns whether any step changed.
    bool onToolResult(const std::string& tool, const json& args, bool ok);

    /// The model gave its answer. Returns whether any step changed.
    bool finish();

    /// Open steps a tool call can still settle: what a send-back names.
    std::vector<std::string> unfinishedChecked() const;

    bool hasSteps() const { return !steps_.empty(); }
    bool hasFailed() const;
    int failedCalls() const { return failedCalls_; }
    int toolCalls() const { return toolCalls_; }
    bool plannedThisRequest() const { return plannedThisRequest_; }
    /// Whether the one plan reminder is due for this request.
    bool needsReminder() const;
    /// The one note, after a step fails, that the plan may be revised; empty once sent.
    std::optional<std::string> revisionNote();

    /// The plan as the model wrote it, for telling it from another plan.
    const std::vector<std::string>& rawPlan() const { return raw_; }
    /// Every plan the model wrote for this request, newest first.
    std::vector<std::vector<std::string>> plansWritten() const;
    /// (text, status) per step.
    std::vector<std::pair<std::string, Status>> snapshot() const;

    /// The list as the `task_list` event carries it (the Python agent's shape).
    json taskList();

    bool reminded = false;
    bool sentBack = false;
    bool revised = false;
    bool reviseNoted = false;

private:
    struct Step {
        std::string text;
        std::set<std::string> tools;
        std::set<std::string> targets;
        std::map<std::string, std::string> folders;  // file name -> the folder the step named
        bool change = false;
        bool reads = false;
        Status status = Status::Open;
    };
    struct Times {
        double started = 0;
        double completed = 0;
    };

    std::string clean(const std::string& text) const;
    void evaluate(bool final);

    std::set<std::string> toolNames_;
    std::set<std::string> changeTools_;
    std::vector<Step> steps_;
    std::vector<std::string> raw_;
    std::vector<std::vector<std::string>> writtenPlans_;  // earlier plans of this request
    std::set<std::string> read_;
    std::set<std::string> written_;
    std::set<std::string> failed_;
    // File name -> the folders a successful call found it in ("" for none given).
    std::map<std::string, std::set<std::string>> readIn_;
    std::map<std::string, std::set<std::string>> writtenIn_;
    std::set<std::string> failedIn_;  // "folder/name" of calls that failed
    std::vector<std::set<std::string>> changes_;
    std::optional<std::set<std::string>> lastChangeFailed_;
    std::set<std::string> okVerbs_;
    std::set<std::string> okTools_;
    int okCalls_ = 0;
    int failedCalls_ = 0;
    int toolCalls_ = 0;
    bool plannedThisRequest_ = false;
    std::vector<std::pair<std::string, Times>> times_;  // per step text, for the event
};

} // namespace gaia
