// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// CodeAgent: gaiacode's coding agent on gaia_core. It reads, edits and runs a
// repository's code, and holds its answer to what the turn actually ran.

#pragma once

#include <memory>
#include <mutex>
#include <optional>
#include <set>
#include <string>
#include <vector>

#include <gaia/agent.h>
#include <gaia/document_index.h>
#include <gaia/file_snapshots.h>
#include <gaia/process.h>
#include <gaia/skill_library.h>
#include <gaia/workspace.h>

#include "../../apps/gaia_agent.h"

namespace gaia::code {

/// What a tool call of the turn did, as the test-claim check needs it, in order.
enum class TurnEvent { Edit, TestsPassed, TestsFailed };

class CodeAgent : public GaiaAgent {
public:
    /// The folders, shell, skills and per-chat switches come from GaiaAgent::Options.
    struct Options : GaiaAgent::Options {
        /// GitHub tools (gh_*); off for a run that must not reach GitHub.
        bool github = true;
        /// "owner/name" to work on instead of the git remotes' repository.
        std::string repo;
        /// GitHub writes this run may make: "comment", "pr".
        std::set<std::string> githubWrites;
        /// Each GitHub write is put to a person even with approvals off: set where the kinds
        /// were allowed by default rather than named by the user.
        bool githubWritesAlwaysAsk = false;
    };

    CodeAgent(const AgentConfig& config, Options options);
    ~CodeAgent() override;

    const char* program() const override { return "gaiacode"; }
    std::vector<std::string> capabilities() const override;
    /// File edits are copied before their first change each turn, for undo.
    bool recordsChanges() const override { return true; }
    bool alwaysAsks(const std::string& tool) const override;

    /// Whether the answer says the tests (or the build) pass.
    static bool claimsTestsPass(const std::string& answer);

    /// The answer says the tests pass and no test run after the turn's last edit passed:
    /// a note to send the answer back with; nullopt when the claim holds or none is made.
    static std::optional<std::string> testClaimNote(const std::string& answer, const std::vector<TurnEvent>& events);

    /// What a finished tool call did: an edit, a passing or failing test run, or nothing
    /// (nullopt). Read from the tool's whole result as it returns, never a clipped copy.
    static std::optional<TurnEvent> classify(const std::string& tool, const json& args, const json& result);

    /// The test result a tool call reported, if it ran tests; nullopt when it ran none or its
    /// result can't be read. Says nothing about edits.
    static std::optional<TurnEvent> testResult(const std::string& tool, const json& args, const json& result);

    /// A fingerprint of every file git would see in `folder`'s repository (tracked and untracked,
    /// .gitignore honored), taken through a throwaway index; nullopt outside a git repository.
    static std::optional<std::string> treeFingerprint(const std::string& folder);

    /// What this turn's tool calls did so far, in order.
    std::vector<TurnEvent> events() const;

protected:
    void registerTools() override;
    std::string getSystemPrompt() const override;
    void onTurnStart() override;
    std::optional<std::string> reviewFinalAnswer(const std::string& answer) override;
    std::optional<std::string> unresolvedClaims(const std::string& answer) override;

    ToolInfo adapt(ToolInfo tool) override;
    std::optional<json> preCheck(const ToolInfo& tool, const json& args) override;
    std::optional<json> switchRefusal(const ToolInfo& tool, const json& args) const override;
    bool isShellTool(const std::string& name) const override { return name == "bash_execute" || name == "run_checks"; }
    bool acknowledgesGuard(const std::string& request) const override;
    bool rescansHostileNames() const override { return true; }

private:
    /// `tool` with its callback reporting what it did to the turn's events.
    ToolInfo observed(ToolInfo tool);
    /// index_codebase and search_code over code_.
    void registerCodeTools(std::shared_ptr<const Workspace> ws);

    Options options_;
    std::unique_ptr<DocumentIndex> code_;
    mutable std::mutex eventsMu_;
    std::vector<TurnEvent> events_;
};

}  // namespace gaia::code
