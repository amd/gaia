// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Sub-agents ("helpers") for delegate_task: what a helper is, the kinds a harness offers,
// how many run at once, and the one tool that runs them.

#pragma once

#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <vector>

#include "gaia/agent.h"
#include "gaia/lemonade_client.h"
#include "gaia/workspace.h"

namespace gaia {

/// How many helpers run at once, and what decided it.
struct HelperWidth {
    int width = 1;
    std::string source;  // "override", "cloud", "npu", "slots", "unknown", "exclusive"
    std::string note;    // why the slot count is unknown
};

// The values below are the sub-agent contract (docs/spec/sub-agents.mdx), which the Python
// agent follows too; tests/unit/test_subagents_contract_parity.py holds the three together.
inline constexpr const char* kDelegateToolName = "delegate_task";
/// The kind a task gets when it names none; every harness offers it first.
inline constexpr const char* kDefaultHelperKind = "explore";
/// The status phase an app shows on the running delegate_task row.
inline constexpr const char* kHelperProgressPhase = "helpers";
/// A hosted model serves far more requests at once than a local one has slots.
inline constexpr int kCloudHelperWidth = 64;
inline constexpr int kLocalHelperWidth = 8;
inline constexpr int kMaxHelperTasks = 16;
/// The most helpers one call runs once the tool has shared a many-file task out.
inline constexpr int kMaxSharedHelpers = 64;
/// A helper's step and time limits, unless its kind sets its own.
inline constexpr int kHelperMaxSteps = 30;
inline constexpr int kHelperTimeoutSeconds = 600;
/// Most characters of one helper's conclusion, task echo and error in the result.
inline constexpr int kConclusionChars = 2000;
inline constexpr int kTaskEchoChars = 200;
inline constexpr int kHelperErrorChars = 600;
/// About 8,000 tokens of reading per helper when a many-file task is shared out.
inline constexpr int kHelperShareBytes = 32768;
/// A task smaller than this (about 10,000 tokens) is not worth spreading across helpers.
inline constexpr int kWorthSpreadingBytes = 40000;

/// True when modelId at baseUrl is served by a hosted provider, read off the names alone.
GAIA_API bool isHostedModel(const std::string& modelId, const std::string& baseUrl);

/// The width for a model: one on the NPU, whatever was asked; else `fixed` above 0; else
/// kCloudHelperWidth for a hosted model; else a local model's slot count, at most
/// kLocalHelperWidth; one when the server does not say.
GAIA_API HelperWidth helperWidth(const std::string& modelId, const std::string& baseUrl,
                                 const ModelCapacity& capacity, int fixed);

/// A tool call a helper made, for the parent's answer checks.
struct HelperCall {
    std::string name;
    json args;
    std::string output;  // what the tool returned, clipped
    bool succeeded = false;
    /// How many tool calls the parent had made this turn when the helper was started.
    size_t at = 0;
};

/// What a helper is built from besides the model settings.
struct HelperEnv {
    /// The folders the parent's tools are confined to; null = anywhere the user can read.
    std::shared_ptr<const Workspace> workspace;
};

/// A kind of helper a harness offers. The model picks one per task by name.
struct HelperType {
    std::string name;     // what a task's "agent" says: "explore", "code"
    std::string summary;  // a few words for the tool description: "reads and searches files"
    /// Builds the agent that does the work; unset = a HelperAgent that only reads.
    /// The agent must not offer delegate_task: a helper never starts another.
    std::function<std::unique_ptr<Agent>(const AgentConfig&, const HelperEnv&)> make;
    /// Runs commands or writes files: such a helper runs alone, never beside another.
    bool exclusive = false;
    /// Changes files. The parent is told to report the work, not to redo it.
    bool writes = false;
    /// A call that needs approval goes to the parent's user. False: nobody is asked and
    /// the call is refused. Either way none of the parent's saved "always allow" applies.
    /// Only a kind that works alone may ask: the parent's prompt is answered on its thread.
    bool asksUser = false;
    /// Rewrites a call before the parent's user is asked about it, for a tool the parent's
    /// own approval card does not know: the card must show what will really run.
    std::function<void(std::string& tool, json& args)> askAs;
    /// The helper's tool calls are kept for the parent's answer checks (calls()).
    bool reportsCalls = false;
    int maxSteps = 0;        // 0 = the parent's helper step budget
    int timeoutSeconds = 0;  // 0 = the parent's helper time limit
};

/// An agent that works for another agent on one brief. Built with no arguments beyond the
/// folders, it can only read: file_read, file_search and read_tool_output, inside the
/// folders `workspace` allows (null = anywhere the user can read). It has no
/// delegate_task, so a helper cannot start another.
class GAIA_API HelperAgent : public Agent {
public:
    /// What sets one kind of reading helper apart from another.
    struct Spec {
        /// What the helper is and can do, in place of the reader's opening lines; "" = the reader's.
        std::string role;
        /// Tools besides file_read and file_search. Runs once, as the helper is built.
        std::function<void(ToolRegistry&)> moreTools;
        /// A note sent back when the answer only announces a step (the parent's own check).
        std::function<std::optional<std::string>(const std::string& answer, const std::vector<HelperCall>& calls)>
            stepNote;
    };

    HelperAgent(const AgentConfig& config, std::shared_ptr<const Workspace> workspace);
    HelperAgent(const AgentConfig& config, std::shared_ptr<const Workspace> workspace, Spec spec);

    /// The tools a plain reading helper is built with, in registration order.
    static const std::vector<std::string>& toolNames();

protected:
    void registerTools() override;
    std::string getSystemPrompt() const override;
    std::optional<std::string> announcedStepNote(const std::string& answer) override;

private:
    std::shared_ptr<const Workspace> workspace_;
    Spec spec_;
};

/// delegate_task for one agent: runs helpers on stated tasks and returns their bounded
/// conclusions. The agent that owns it lends its model settings, cancellation, step log
/// and approval prompt; a helper's own tool output never reaches the parent's context.
class GAIA_API SubAgents {
public:
    struct Options {
        /// -1 = as many helpers at once as the model serves, N = that many at once.
        int maxHelpers = -1;
        int maxSteps = kHelperMaxSteps;              // one helper's step budget
        int timeoutSeconds = kHelperTimeoutSeconds;  // one helper's wall-clock limit
        /// The kinds offered; the first is used when a task names none. Empty = one plain reader.
        std::vector<HelperType> types;
        /// The parent's folders, checked against each task's paths and handed to helpers.
        std::shared_ptr<const Workspace> workspace;
    };

    SubAgents(Agent& parent, Options options);

    /// The delegate_task tool. Its schema names "agent" only when more than one kind is offered.
    ToolInfo tool();

    /// Run a delegate_task call.
    json run(const json& args);

    /// What this turn's helpers did and used, for a run's JSON output.
    json stats() const;
    /// stats() of an agent that ran no helper.
    static json noStats();
    /// Model usage of this turn's helpers.
    UsageStats usage() const;
    /// This turn's tool calls by helpers whose kind reports them, in order.
    std::vector<HelperCall> calls() const;
    /// Forget the turn's totals and calls; the owner calls it as a turn starts.
    void resetTurn();

    const std::vector<HelperType>& types() const { return options_.types; }

private:
    struct Totals {
        int runs = 0, ok = 0, partial = 0, failed = 0, width = 0;
        UsageStats usage;
        double wallSeconds = 0.0;
    };

    const HelperType* typeNamed(const std::string& name) const;

    Agent& parent_;
    Options options_;
    mutable std::mutex mu_;  // the totals and calls, and the parent's step log and console while helpers run
    std::mutex askMu_;       // one approval card at a time
    Totals totals_;
    std::vector<HelperCall> calls_;
};

}  // namespace gaia
