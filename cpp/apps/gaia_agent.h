// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// GaiaAgent: what every native GAIA harness (gaiacpp, gaiacode) does the same
// way. It owns the folders the tools may touch, the confined file tools, the
// shell tool and the checks a call passes before it runs, the skill library,
// and the switches an app sets per chat. A harness derives from it and adds its
// own tools, prompt and answer checks; the sidecar and the stdio server drive
// any harness through this class.

#pragma once

#include <atomic>
#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <vector>

#include <gaia/agent.h>
#include <gaia/file_snapshots.h>
#include <gaia/process.h>
#include <gaia/shell_guard.h>
#include <gaia/skill_library.h>
#include <gaia/workspace.h>

namespace gaia {

class DocumentIndex;

class GaiaAgent : public Agent {
public:
    struct Options {
        // Folders the tools may touch; empty = the working directory. Ignored
        // with fullAccess, which lets the tools reach anywhere the user can.
        std::vector<std::string> workspaceRoots;
        bool fullAccess = false;
        // Approvals are answered by a switch, not a person (a headless run, MCP, serve). A shell
        // command GAIA can't check then doesn't run: only fullAccess, the user's own choice, runs it.
        bool unattended = false;
        bool skills = true;  // SKILL.md catalog, list_skills, load_skill
        bool webOff = false;  // the model is told not to use the web, and shell fetches are refused
        // The shell this agent's commands run in; unset = one per process.
        std::shared_ptr<ShellSession> shell;
        // Read on every call, so a chat can flip them mid-turn. Unset = on.
        std::shared_ptr<std::atomic<bool>> internetOff;    // nothing that goes online runs
        // For a harness that keeps memory; one that keeps none ignores them.
        std::shared_ptr<std::atomic<bool>> memoryOff;      // memory neither read nor written
        std::shared_ptr<std::atomic<bool>> memoryPrivate;  // memory read, nothing saved
    };

    ~GaiaAgent() override;

    /// The program's name, for a message that tells the user what to run: "gaiacpp".
    virtual const char* program() const = 0;

    /// What this harness offers beyond files and a shell, for a host that adapts to it:
    /// "skills", "undo", "documents", "memory", "web", "helpers", "github".
    virtual std::vector<std::string> capabilities() const;
    bool offers(const std::string& capability) const;

    /// Have a host ask the user before a tool is refused a path outside the
    /// folders: `ask` returns true to let that path in for the agent's lifetime.
    /// Never set, such a call is refused with the terminal's --allow-dir advice.
    void setPathAccessPrompt(std::function<bool(const std::string& path)> ask);

    /// What the approval card for a shell command must say besides the command: that GAIA can't
    /// check where it reads or writes, and why. "" when the command was checked.
    std::string shellApprovalNote(const std::string& command) const;

    /// A tool a person must approve each time, even where approvals are switched off (full
    /// access, a run that pre-approves gated tools). It covers that tool only: a shell command
    /// that does the same thing follows the shell's own approval.
    virtual bool alwaysAsks(const std::string& /*tool*/) const { return false; }

    /// The index attached documents go into; null for a harness that reads them with its file tools.
    virtual DocumentIndex* documents() { return nullptr; }

    /// Kept for the tools recorded() wraps. A harness says it records by overriding recordsChanges().
    void setChangeRecorder(std::shared_ptr<TurnRecorder> recorder) override;

    /// What a chat user can do about a reply cut off at the limit: the app and the terminal UI
    /// set the limit themselves, so "--max-tokens" names nothing they can reach.
    static constexpr const char* kChatReplyLimitRemedy = "Break the request into smaller steps";

    /// What an Agent UI user can do about a reasoning-only reply: the sidecar picks the tool
    /// protocol per turn, so "--native-tools" names nothing they can reach.
    static constexpr const char* kChatNativeToolsRemedy = "choose a model that supports tool calling.";

    /// A tool call of the turn, as the checks see it.
    struct CallSeen {
        std::string name;
        json args;
        std::string output;  // what the tool returned, clipped
        bool succeeded = true;
    };

    /// Why command must not run: the last three shell commands began the same way and printed
    /// the same output. "" otherwise.
    static std::string repeatedCommandRefusal(const std::string& command, const std::vector<CallSeen>& calls);

    /// text with every path-like token (one holding a slash) blanked out.
    static std::string withoutPaths(const std::string& text);

protected:
    GaiaAgent(const AgentConfig& config, const Options& options);

    // ---- registration, called from a harness's registerTools() in the order it lists its tools ----

    /// file_read, file_write, file_edit and file_search, kept to the folders unless fullAccess.
    void registerFileTools();
    /// bash_execute: confined to the folders, and a read that stays inside them runs unasked.
    void registerShellTool();
    /// list_skills and load_skill, when there is a skill to offer.
    void registerSkillTools();
    /// The pre-check and argument rewrite every call passes. Call once, after the tools.
    void installGuards();

    /// A tool the base registers, as this harness wants it (to watch what it did, say).
    virtual ToolInfo adapt(ToolInfo tool) { return tool; }

    /// `tool` saving a copy of each file before its first change this turn, for undo.
    ToolInfo recorded(ToolInfo tool);
    /// The turn's recorder; null between turns and for a turn nobody asked to record.
    std::shared_ptr<TurnRecorder> changeRecorder() const;

    // ---- the pre-check, in order: switches, where the call reaches, then advice ----

    /// Every check on a call before it can ask for approval; a refusal as the tool's result.
    virtual std::optional<json> preCheck(const ToolInfo& tool, const json& args);
    /// The chat's switches (internet off, no web). A harness adds its own.
    virtual std::optional<json> switchRefusal(const ToolInfo& tool, const json& args) const;
    /// Tools whose `command` argument a shell runs.
    virtual bool isShellTool(const std::string& name) const { return name == "bash_execute"; }
    /// Why a shell command that may run where it reaches should still not run as written; "".
    /// `advised` is the command with any very long word cut short.
    virtual std::string shellAdvice(const ToolInfo& tool, const std::string& advised);
    /// Why a file tool's call inside the folders should not go ahead as written; "".
    virtual std::string fileAdvice(const ToolInfo& /*tool*/, const json& /*args*/) { return ""; }
    /// Whether the hostile-name scan runs before every shell call rather than once a turn: for a
    /// harness whose turns bring in files it did not write (a cloned repository).
    virtual bool rescansHostileNames() const { return false; }
    /// Whether the user's request says to change a file something guards (a lock, a managed-file notice).
    virtual bool acknowledgesGuard(const std::string& request) const;

    /// The last three shell commands of the turn, against `advised`: repeatedCommandRefusal().
    std::string repeatedCommandAdvice(const std::string& advised) const;

    // ---- per turn, called from a harness's onTurnStart() ----

    /// Rescan installed skills, so one added or removed mid-chat takes effect at once.
    void refreshSkills();
    /// Note the file names holding shell syntax, as the turn begins.
    void scanHostileNames();

    // ---- state a harness reads ----

    /// The folders the tools are kept to; null with full access, and until a tool is registered.
    const std::shared_ptr<Workspace>& workspace() const { return workspace_; }
    SkillLibrary* skills() const { return skills_.get(); }
    ShellSession& shellSession() const;
    /// The shell's folder as the file tools spell it.
    std::string shellFolder() const;
    /// The folders the agent started with, then those the user opened since.
    std::vector<std::string> foldersInUse() const;
    /// Those the user opened since the start.
    std::vector<std::string> openedFolders() const;
    /// The command judged as this chat's shell will run it: its folder, its exported variables.
    ShellJudgement judgeShell(const std::string& command) const;
    /// Whether a command only reads, and everything it names is inside the folders.
    bool readStaysInside(const std::string& command) const;
    bool internetOff() const { return base_.internetOff && base_.internetOff->load(); }
    bool webOff() const { return base_.webOff; }

    /// Moves a shell standing outside the folders back to where it started. Returns the
    /// folder it had drifted to, "" when it was inside.
    static std::string returnShellInside(const Workspace& ws, ShellSession& session);

    static json refusal(const std::string& why);

private:
    void ensureWorkspace();

    Options base_;
    std::unique_ptr<SkillLibrary> skills_;
    bool skillToolsRegistered_ = false;
    std::shared_ptr<Workspace> workspace_;
    bool workspaceReady_ = false;
    std::function<bool(const std::string& path)> askPathAccess_;
    mutable std::mutex harnessMu_;                // the four below
    std::vector<std::string> openedFolders_;      // opened by the user since the start
    std::vector<std::string> turnHostileNames_;   // file names holding shell syntax, as the turn began
    bool hostileNamesScanned_ = false;
    std::shared_ptr<TurnRecorder> recorder_;
};

}  // namespace gaia
