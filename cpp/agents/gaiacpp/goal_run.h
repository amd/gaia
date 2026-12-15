// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Goal mode: after each turn, decide whether the goal holds, and whether to run
// another. Nothing here runs a turn, a command or a model call itself; the host
// hands those in (GoalCheckHost). Design: docs/plans/goal-mode.mdx.

#pragma once

#include <functional>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

#include <gaia/types.h>

namespace gaia {

/// What the user asked to hold, and the bounds on getting there.
struct GoalSpec {
    std::string condition;
    std::vector<std::string> checks;  ///< commands that must exit 0, as the user typed them
    int maxRounds = 20;
    double maxSeconds = 2 * 60 * 60;
};

/// `/goal` and what follows it.
struct GoalCommand {
    enum class Kind { Show, Clear, Resume, Set, Invalid };
    Kind kind = Kind::Show;
    GoalSpec spec;        ///< Set
    std::string problem;  ///< Invalid: what to type instead
};

/// Read the text after `/goal`: nothing, "clear", "resume", or a condition with any
/// `--check "command"` and `--max-rounds N`.
GoalCommand parseGoalCommand(const std::string& args);

/// One check of the goal after a round.
struct GoalVerdict {
    bool met = false;
    std::vector<std::string> missing;
    std::vector<std::string> evidence;  ///< quotes found word for word in real output
    bool blocked = false;
    std::string question;  ///< when blocked: what the user must answer
    enum class By { Check, Outputs, Evaluator } decidedBy = By::Evaluator;
    size_t checksPassed = 0;
};

/// A tool call of the round, as the check reads it.
struct GoalCall {
    std::string name;
    json args;
    std::string output;
    bool executed = true;
};

/// What has been done and what is left, kept outside the conversation, which drops old turns.
class GoalLedger {
public:
    /// Add a round, noting whether it moved the goal on: a new file, new proof, fewer things
    /// missing, or a check failing another way. Reworded text alone is not progress.
    void record(const GoalVerdict& verdict, const std::vector<std::string>& writtenFiles, double seconds);
    /// Remember what the agent wrote into this round's calls, so reading it back later is not proof.
    void noteTyped(const std::vector<GoalCall>& calls);
    /// Start a fresh budget, for a goal the user resumed. Proof and files are kept.
    void renewBudget();

    size_t rounds() const { return rounds_; }
    size_t roundsThisBudget() const { return rounds_ - budgetFrom_; }
    double secondsThisBudget() const { return seconds_; }
    const std::optional<GoalVerdict>& last() const { return last_; }
    const std::vector<std::string>& written() const { return written_; }
    /// Quotes earlier rounds proved against real output.
    const std::vector<std::string>& proven() const { return proven_; }
    /// What the agent wrote into the calls of earlier rounds.
    const std::string& typed() const { return typed_; }
    /// True after kStallRounds rounds in a row with no progress.
    bool stalled() const { return idleRounds_ >= kStallRounds; }

    static constexpr int kStallRounds = 3;

private:
    size_t rounds_ = 0;
    size_t budgetFrom_ = 0;
    double seconds_ = 0;
    int idleRounds_ = 0;
    std::optional<GoalVerdict> last_;
    std::vector<std::string> written_;
    std::vector<std::string> proven_;
    std::string typed_;
};

/// How a goal run ended. Only Met is success.
enum class GoalEnd { Met, NeedsUser, Stalled, Budget };

/// How the run ends after its latest round, or nullopt to run another.
std::optional<GoalEnd> goalEnd(const GoalSpec& spec, const GoalLedger& ledger);

/// The name on the wire: "met", "needs_user", "stalled" or "budget".
const char* goalEndName(GoalEnd end);

/// The text the next round runs. The first is the user's own condition.
std::string goalRoundPrompt(const GoalSpec& spec, const GoalLedger& ledger);

/// What the user is told when the run ends. Reads as success only for Met.
std::string goalEndText(GoalEnd end, const GoalLedger& ledger);

struct GoalCheckRun {
    std::string command;
    int exitCode = -1;
    std::string output;
};

/// What the check needs from its host.
struct GoalCheckHost {
    std::function<GoalCheckRun(const std::string& command)> runCheck;
    std::function<bool(const std::string& path)> exists;
    /// One model reply to `user` under `system`, as JSON matching `responseFormat`.
    std::function<std::string(const std::string& system, const std::string& user, const json& responseFormat)> ask;
    /// Output files the condition names.
    std::function<std::vector<std::string>(const std::string& condition)> namedOutputs;
};

/// The goal could not be checked, so nothing is claimed about it.
struct GoalCheckError : std::runtime_error {
    using std::runtime_error::runtime_error;
};

/// Does the goal hold after this round? The user's check commands decide first, then the files the
/// goal names, then the model, which can say "met" only with a quote that really is in this round's
/// tool output or check output. The agent's answer is passed on as a claim, never as proof.
/// @throws GoalCheckError when the model's verdict can't be had or read.
GoalVerdict checkGoal(const GoalSpec& spec, const GoalLedger& ledger, const std::vector<GoalCall>& calls,
                      const std::string& answer, const GoalCheckHost& host);

/// The model's verdict from its JSON reply, keeping only quotes found in this round's output or
/// already proven. A "met" with no quote from this round becomes not met. Text the agent wrote
/// itself and then read back counts only when it comes from a file the condition names.
GoalVerdict parseGoalVerdict(const std::string& reply, const std::string& condition, const GoalLedger& ledger,
                             const std::vector<GoalCall>& calls, const std::vector<GoalCheckRun>& checks);

}  // namespace gaia
