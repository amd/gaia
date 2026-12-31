// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Tool registry for agent tools.
// Ported from Python: src/gaia/agents/base/tools.py
//
// In Python, tools are registered via @tool decorator into a global dict.
// In C++, we use a ToolRegistry class with explicit registerTool() calls.

#pragma once

#include <functional>
#include <map>
#include <set>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <vector>

#include "gaia/export.h"
#include "gaia/security.h"
#include "gaia/types.h"

namespace gaia {

/// Runs before a tool asks for confirmation. A returned object is the call's
/// result and the tool doesn't run (e.g. internet off for this chat).
using ToolPreCheck = std::function<std::optional<json>(const ToolInfo& tool, const json& args)>;

/// Runs before the pre-check and may correct the arguments the tool will get.
using ToolArgRewrite = std::function<void(const ToolInfo& tool, json& args)>;

/// A tool that an open skill declares.
struct SkillToolRef {
    std::string skill;
    std::string tool;
    std::vector<ToolParameter> parameters;
};

/// The open skills' tools that `name` can mean, in any case: "office-docs/verify_workbook", or just
/// "verify_workbook" for a skill that ships with GAIA.
using SkillToolLookup = std::function<std::vector<SkillToolRef>(const std::string& name)>;

/// Answers a gated call before the confirm callback: true runs it as approved,
/// false puts it to the callback as usual.
using ToolPreApproval = std::function<bool(const ToolInfo& tool, const json& args)>;

/// A risk note for this call, or "". A note sends the call through approval even when its
/// policy allows it, shows the note as `_risk_note` in the args the confirm callback gets,
/// and keeps the answer from saving an "always" grant.
using ToolCallGate = std::function<std::string(const ToolInfo& tool, const json& args)>;

/// True when this call must reach the confirm callback even though a grant or a
/// pre-approval would otherwise run it unasked. The eval scripted user uses it
/// so its matching shell commands are put to the host (#8851).
using ToolForceAsk = std::function<bool(const ToolInfo& tool, const json& args)>;

/// Runs just before a tool's callback, once every check and approval has passed. Throwing
/// stops the call, and the message becomes the tool's error.
using ToolRunObserver = std::function<void(const ToolInfo& tool, const json& args)>;

/// Puts a call to the user in the confirm callback's place. It may call `ask` with a card that lists
/// more than this call, or answer from one already given. Its answer is treated as the callback's.
using ToolConfirmRoute =
    std::function<ToolConfirmResult(const ToolInfo& tool, const json& args, const ToolConfirmCallback& ask)>;

/// The grant an "always" answer to this call records ("bash_execute:cmd:git status"),
/// or "" when the tool refuses standing grants, has no scope rule, or nothing narrow enough to grant.
GAIA_API std::string grantKeyOf(const ToolInfo& tool, const json& args);

/// A connector (MCP) tool's chat-only grant key ("mcp:tide:tide_height"), or "" for any other
/// tool. An MCP tool's next call can do something else, so it is never kept for every chat.
GAIA_API std::string mcpGrantKey(const ToolInfo& tool);

/// The key an "always" answer saves and a later call is matched on, or "" when this call
/// can't be granted. A tool with a scope rule is granted by grantKeyOf(); one without is
/// granted whole, and a connector (MCP) tool by mcpGrantKey(), for this chat only.
GAIA_API std::string standingGrantKey(const ToolInfo& tool, const json& args);

/// Whether a prompt for this call may offer "always allow".
inline bool offersAlways(const ToolInfo& tool, const json& args) { return !standingGrantKey(tool, args).empty(); }

/// Starts the key of an "always" for one exact call: "exact-call:<sha256>:<tool>:<command, if any>".
inline constexpr const char* kExactAnswerPrefix = "exact-call:";

/// The grant a card's "always" records, or "" when it offers none.
GAIA_API std::string alwaysOffer(const ToolInfo* tool, const json& args, const std::string& riskNote);

/// "name(param: type, optional?: type)", as the text tool list shows a tool.
GAIA_API std::string toolSignature(const ToolInfo& tool);

class TurnRecorder;

class GAIA_API ToolRegistry {
public:
    /// Install (or clear, with {}) the argument correction.
    void setArgRewrite(ToolArgRewrite rewrite) { argRewrite_ = std::move(rewrite); }

    /// Lets canonicalizeCall() find the tools of the skills open in this chat.
    void setSkillTools(SkillToolLookup lookup) { skillTools_ = std::move(lookup); }

    /// Install (or clear, with {}) the pre-confirmation check.
    void setPreCheck(ToolPreCheck check) { preCheck_ = std::move(check); }

    /// Install (or clear, with {}) the check on settings that can change while a card is open. Runs
    /// with the pre-check and again once the call is approved, so it must only read.
    void setSettingsCheck(ToolPreCheck check) { settingsCheck_ = std::move(check); }

    /// Install (or clear, with {}) the pre-approval consulted before the confirm callback.
    void setPreApproval(ToolPreApproval approve) { preApproval_ = std::move(approve); }

    /// Variables every process a tool's callback starts on its thread gets (see ChildEnvScope),
    /// such as the marker that tells a program an agent started it. Empty sets none.
    void setToolChildEnv(std::map<std::string, std::string> vars) { toolChildEnv_ = std::move(vars); }

    /// Where the tools' file changes are recorded for undo (see file_changes.h). Null records nothing.
    void setChangeRecorder(std::shared_ptr<TurnRecorder> recorder) { changeRecorder_ = std::move(recorder); }

    /// Install (or clear, with {}) the per-call gate, consulted after the pre-check.
    void setCallGate(ToolCallGate gate) { callGate_ = std::move(gate); }

    /// Install (or clear, with {}) the force-ask check: a true answer puts the
    /// call to the confirm callback past grants and pre-approval alike.
    void setForceAsk(ToolForceAsk ask) { forceAsk_ = std::move(ask); }

    /// Whether a shell call's command matches one of *entries* the way the
    /// Python scripted eval user matches them: the entry's words are a prefix
    /// of a command segment's words, with test runners canonicalized
    /// (`python -m pytest` and `pytest` are one entry). Non-shell args never
    /// match. Exposed for the sidecar, which holds the current entries.
    static bool scriptedDeclineMatch(const json& args, const std::vector<std::string>& entries);

    /// An isolated executor may handle a gated command instead of allowing the normal callback.
    /// A result is final, including errors. nullopt leaves the approval policy unchanged.
    void setSandboxExecutor(ToolPreCheck run) { sandboxExecutor_ = std::move(run); }

    /// Install (or clear, with {}) the observer told of each call that is about to run.
    void setRunObserver(ToolRunObserver observer) { runObserver_ = std::move(observer); }

    /// Register a tool with the registry.
    /// @param info Complete tool information including callback.
    /// A name withholdTools() matched is dropped without registering.
    /// @throws std::runtime_error if a tool with the same name is already registered,
    ///         or the name is longer than 256 characters.
    void registerTool(ToolInfo info);

    /// Register a tool with individual parameters (convenience overload).
    /// If policy is omitted, the registry's defaultPolicy() is used.
    void registerTool(const std::string& name,
                      const std::string& description,
                      ToolCallback callback,
                      std::vector<ToolParameter> params = {},
                      bool atomic = false,
                      std::optional<ToolPolicy> policy = std::nullopt);

    /// Look up a tool by exact name.
    /// @return Pointer to ToolInfo if found, nullptr otherwise.
    const ToolInfo* findTool(const std::string& name) const;

    /// The registered tool a call by this name runs: the exact name first, then the
    /// same name in another case, then a unique ending (an MCP name without its prefix).
    /// @return Resolved name, or empty string if none, several, or the name isKeptOut().
    std::string resolveName(const std::string& name) const;

    /// Turn a model's call that names an open skill's tool, directly or through call_tool, into the
    /// run_skill_tool call it stands for. Run it before anything checks, shows or records the call.
    /// A registered tool's own name, or one that could mean several connectors' tools, is never rewritten.
    /// @return Whether the call changed.
    bool canonicalizeCall(std::string& name, json& args) const;

    /// Whether `name` is an open skill's tool that run_skill_tool can run here.
    bool isSkillTool(const std::string& name) const { return !skillToolsNamed(name).empty(); }

    /// Why no tool of this name, in any case, may run in this chat; empty when none is off.
    std::string offReason(const std::string& name) const;

    /// *args* without the tool's display-only arguments: what makes two calls the same call.
    json callIdentity(const std::string& name, const json& args) const;

    /// Check if a tool is registered.
    bool hasTool(const std::string& name) const;

    /// Remove a tool from the registry.
    bool removeTool(const std::string& name);

    /// Remove every tool whose name matches one of `patterns` (bare-name globs of at
    /// most 256 characters: `*`, `?`, `[a-z]`, `\x`), and drop any tool registered
    /// later under a matching name, so an MCP server connected or reconnected
    /// afterwards can't bring one back. Mirrors the Python agent's deny_tools().
    /// @param requireMatch false skips the check that every pattern matches a tool
    ///        here: for an agent this one starts (a helper), whose tools a parent's
    ///        globs must also cover.
    /// @return The names removed now, sorted.
    /// @throws std::invalid_argument naming every pattern that is empty, too long or
    ///         (with requireMatch) matches no registered tool (a glob already
    ///         withheld, or one matching a tool an earlier call removed, counts
    ///         as matched), and the tools there are. Nothing is withheld then.
    std::vector<std::string> withholdTools(const std::vector<std::string>& patterns, bool requireMatch = true);

    /// The globs withholdTools() keeps.
    const std::vector<std::string>& withheldPatterns() const { return withheldPatterns_; }

    /// Keep only the tools whose name matches one of `patterns` (the globs
    /// withholdTools() takes): remove every other tool, and drop any tool registered
    /// later whose name matches none, so an allow-list fails closed when an MCP
    /// server or a skill adds a tool afterwards. Each call narrows: a tool must match
    /// every list given. A tool withholdTools() also matches stays withheld.
    /// @param requireMatch false skips the check that every pattern matches a tool
    ///        here (a helper, a chat whose tools vary).
    /// @param unmatched When set, receives the patterns that match no tool here.
    /// @return The names removed now, sorted.
    /// @throws std::invalid_argument as withholdTools() does. Nothing changes then.
    std::vector<std::string> allowOnlyTools(const std::vector<std::string>& patterns, bool requireMatch = true,
                                            std::vector<std::string>* unmatched = nullptr);

    /// The lists allowOnlyTools() keeps, one per call.
    const std::vector<std::vector<std::string>>& allowedPatternSets() const { return allowedPatternSets_; }

    /// Whether withholdTools() or allowOnlyTools() keeps a tool of this name out.
    bool isWithheld(const std::string& name) const;

    /// Whether a call by this name is for a tool that is switched off or withheld, in any case.
    /// It is refused, never run as a tool with a similar name.
    bool isKeptOut(const std::string& name) const;

    /// Run this CONFIRM tool without asking, as a standing "always allow" grant
    /// would. A DENY policy and a disabled tool still refuse. Forgotten when the
    /// tool is removed, so a tool registered later under the same name doesn't
    /// inherit it.
    /// @return false when no such tool is registered or it refuses standing grants.
    /// @throws std::invalid_argument for a tool granted per scope (a command, a
    ///         folder), which this would approve for every scope.
    bool preApprove(const std::string& name);

    /// Name a tool the user switched off: a call to it gets `why` instead of "not found".
    void setOffNotice(const std::string& name, std::string why) { offNotices_[name] = std::move(why); }

    /// Why `name` is switched off, in any case; "" when it isn't.
    std::string offNotice(const std::string& name) const;

    /// Get all registered tools (ordered by name).
    const std::map<std::string, ToolInfo>& allTools() const;

    /// Read-only metadata for concurrent catalog requests. The visitor must not call the registry.
    void visitCatalog(const std::function<void(const ToolInfo&)>& visitor) const;

    /// A filter can name a tool before its server finishes starting. Check names once they arrive.
    std::vector<std::string> expectMcpTools(std::vector<std::string> prefixes);
    void noteMcpTool(const std::string& name);

    /// Cap the connector tools sent up front when search is available. Return
    /// the largest contributor by server name. Without search, keep every tool.
    std::string limitMcpPrompt(size_t maxBytes);
    bool hasDeferredMcp() const { return !deferredMcp_.empty(); }
    bool mcpPromptOverShare() const { return mcpOverLimit_; }

    /// Get the number of registered tools.
    size_t size() const;

    /// Clear all registered tools. Withheld names stay withheld, and allow-lists stay.
    void clear();

    /// Format tools as a string for LLM system prompt.
    /// Mirrors Python Agent._format_tools_for_prompt(). Without descriptions it is
    /// only each tool's signature, for a request whose tool definitions carry the rest.
    std::string formatForPrompt(bool withDescriptions = true) const;

    /// Build OpenAI function-calling schemas for every *enabled* tool.
    /// Mirrors Python Agent._build_openai_tool_schemas(). Returns a JSON array
    /// suitable for the ``tools`` field of a /chat/completions request; the
    /// array is empty when no tool is enabled.
    json buildOpenAiToolSchemas() const;

    /// Use the shorter descriptions supplied by tools for a small context window.
    /// Arguments, requirements and tools without a short description stay unchanged.
    json buildOpenAiToolSchemas(bool brief) const;

    /// Execute a tool by name.
    /// Resolves the name if not found directly.
    /// Enforces policy, argument validation, and confirmation before invoking.
    /// @return Tool execution result as JSON.
    json executeTool(const std::string& name, const json& args);
    /// Whether the last executeTool() on this thread ended in a tool that threw partway, so it may have acted.
    static bool lastCallBrokeOff();

    /// Validate tool arguments against declared ToolParameter schemas.
    /// Called automatically by executeTool() when no custom validateArgs is set.
    /// Checks: required params present, types match ToolParamType, no unknown params.
    /// @return empty string on success, error description on failure.
    static std::string validateArgsAgainstSchema(const std::vector<ToolParameter>& params,
                                                 const json& args);

    /// Turn whole-string numbers and "true"/"false" into the declared type, and leave out an
    /// optional argument sent as null, or an optional number or flag sent as "", "none" or "null".
    /// Anything else is returned unchanged for validation to judge.
    static json coerceArgsToSchema(const std::vector<ToolParameter>& params, const json& args);

    // ---- Enable / disable ----

    /// Enable or disable a tool by name.
    /// Disabled tools are hidden from formatForPrompt() and rejected in executeTool().
    /// When used through an Agent, call Agent::rebuildSystemPrompt() afterward to
    /// flush the cached system prompt so the change is reflected in the next LLM call.
    /// @return false if the tool is not registered.
    bool setEnabled(const std::string& name, bool enabled);

    /// A turn can hide a built-in for a small model or because the chat
    /// switched it off. Only the latter switches off a skill's tool of that name.
    /// Neither change can turn on a tool disabled separately by setEnabled().
    enum class TurnLimit { Unrestricted, Model, Chat };
    void setTurnLimit(const std::string& name, TurnLimit limit);

    /// Return whether a tool is enabled (returns false if not registered).
    bool isEnabled(const std::string& name) const;

    /// Return names of all currently enabled tools (in registration order).
    std::vector<std::string> enabledTools() const;

    /// Hold a tool back from the sent tool list without disabling it: it stays
    /// searchable and runnable (call_tool reaches it), but its schema is not
    /// sent. False when the tool is not registered.
    bool setListed(const std::string& name, bool listed);

    /// Whether a tool is in the sent tool list. False when not registered.
    bool isListed(const std::string& name) const;

    /// Run the tool `call_tool` names, through every check executeTool
    /// applies. The stopgap that lets a held-back tool run without changing
    /// the sent list mid-run, which would break prompt caching.
    json callHeldBackTool(const std::string& name, const json& args);

    // ---- Security configuration ----

    /// Set the confirmation callback used when a tool's policy is CONFIRM.
    /// If no callback is set and policy is CONFIRM, the tool is denied (fail-closed).
    void setConfirmCallback(ToolConfirmCallback cb);

    /// Put a card of the host's own to the person, outside any call's approval. UNATTENDED with no callback.
    ToolConfirmResult askPerson(const std::string& prompt, const json& args) const {
        return confirmCallback_ ? confirmCallback_(prompt, args) : ToolConfirmResult::UNATTENDED;
    }

    /// Install (or clear, with {}) what stands between a gated call and the confirm callback.
    void setConfirmRoute(ToolConfirmRoute route) { confirmRoute_ = std::move(route); }

    /// What keeping an "always" for one exact call needs from its host. The answer goes in the
    /// AllowedToolsStore, so use a store that lives as long as the answer should.
    struct ExactAnswers {
        /// Whether somebody could answer now. An exact answer is never used without one.
        std::function<bool()> personPresent;
        /// Whether the host puts this call to a person every time.
        std::function<bool(const std::string& name, const json& args)> asksEachTime;
        /// What the call's meaning depends on beside its arguments: the shell's folder, the open page.
        std::function<std::string(const ToolInfo& tool, const json& args)> context;
        /// Told of a call about to run on an earlier exact answer.
        std::function<void(const ToolInfo& tool, const json& args)> used;
    };
    /// Let a card with no narrower "always" offer one for the exact call it shows, a flagged
    /// call or one with allowAlways = false included. Off by default: ALWAYS_EXACT is then ALLOW_ONCE.
    void keepExactAnswers(ExactAnswers host) { exactAnswers_ = std::move(host); }

    /// Whether a card may offer an "always" for the exact call it shows. Never for a call that
    /// needs a person, nor a command approvedOneTimeOnly() names (`gh auth token`, `git push`).
    bool offersExactAnswers(const std::string& name, const json& args) const;

    /// The key an exact "always" for this call is kept under; `args` may carry the card's
    /// `_risk_note`, which is part of the key. "" when exact answers are off or nobody is present.
    std::string exactAnswerKey(const std::string& name, const json& args) const;
    /// The same key without the words a person reads, for a card.
    std::string exactAnswerId(const std::string& name, const json& args) const;

    /// Set the default policy for tools registered without an explicit policy.
    void setDefaultPolicy(ToolPolicy policy);

    /// Get the current default policy.
    ToolPolicy defaultPolicy() const;

    /// Inject a shared AllowedToolsStore.
    /// The store is checked before calling the confirm callback.
    void setAllowedToolsStore(std::shared_ptr<AllowedToolsStore> store);

    // ---- Calls the user declined ----

    /// The instruction put on a declined call: the Python agent's DECLINED_HINT.
    static const char* declinedHint();

    /// A new user message. Forgets what was declined last turn, and lets an
    /// exact call the message asks for again be put to the user again.
    void beginTurn(const std::string& userMessage);

    /// A cleared chat starts with no declined calls.
    void forgetDeclinedCalls();

    /// Remember the user's no to a call that was on the declined card but has not been made yet.
    void declineToo(const std::string& tool, const json& args) { noteDeclined(tool, callIdentity(tool, args)); }

    /// Whether this call would be refused because the user declined it or what it reaches.
    bool wasDeclined(const std::string& tool, const json& args) const {
        return declinedRefusal(tool, callIdentity(tool, args)).has_value();
    }

    /// Added to the refusal of a call nobody could approve, e.g. the flag that allows it.
    void setUnattendedRemedy(std::string remedy) { unattendedRemedy_ = std::move(remedy); }

    /// Given the name of a tool that isn't registered, says how to reach it, or "".
    /// Added to the "not found" answer unless the name already matches more than one registered tool.
    void setMissingToolHint(std::function<std::string(const std::string&)> hint) { missingToolHint_ = std::move(hint); }

private:
    std::vector<SkillToolRef> skillToolsNamed(const std::string& name) const;

    /// Why a call that reached `guessed` only by a unique ending must not run: it carries
    /// arguments that tool does not take. Empty for connector tools, whose prefix models drop.
    std::string guessRefusal(const std::string& name, const ToolInfo& guessed, const json& args) const;

    /// The refusal for a call that repeats or reroutes a declined one, else nullopt.
    std::optional<json> declinedRefusal(const std::string& tool, const json& args) const;
    void noteDeclined(const std::string& tool, const json& args);
    void noteApproved(const std::string& tool, const json& args);

    /// As resolveName, distinguishing several registered matches from no match at all.
    std::string resolveNameForCall(const std::string& name, bool& ambiguous) const;

    std::map<std::string, std::string> declinedCalls_;  // call key -> as shown; kept for the chat
    std::vector<std::string> declinedTargets_;          // files this turn's declined calls named
    std::vector<std::string> declinedCommands_;         // program + arguments this turn's declined commands ran
    std::string lastDeclined_;                          // this turn's latest declined call, as shown
    std::string lastDeclinedKey_;                       // its key in declinedCalls_
    std::set<std::string> approvedCalls_;               // calls the user approved in this chat
    std::string unattendedRemedy_;
    std::optional<ExactAnswers> exactAnswers_;
    std::function<std::string(const std::string&)> missingToolHint_;

    ToolPreCheck preCheck_;
    ToolPreCheck settingsCheck_;
    ToolPreCheck sandboxExecutor_;
    ToolArgRewrite argRewrite_;
    SkillToolLookup skillTools_;
    ToolPreApproval preApproval_;
    ToolCallGate callGate_;
    ToolForceAsk forceAsk_;
    std::map<std::string, std::string> toolChildEnv_;
    std::shared_ptr<TurnRecorder> changeRecorder_;
    ToolRunObserver runObserver_;
    // Catalog requests may arrive as a late connector joins between turns.
    std::shared_ptr<std::mutex> catalogMu_ = std::make_shared<std::mutex>();
    std::vector<std::string> pendingMcpPrefixes_;
    std::set<std::string> pendingMcpPatterns_;
    bool awaitMcpMatch(const std::string& pattern);
    bool compactMcp_ = false;
    bool mcpOverLimit_ = false;
    std::set<std::string> deferredMcp_;
    std::map<std::string, ToolInfo> tools_;
    std::map<std::string, TurnLimit> turnLimits_;
    std::map<std::string, std::string> offNotices_;  // tools left out on purpose -> what a call is told
    ToolConfirmCallback confirmCallback_;
    ToolConfirmRoute confirmRoute_;
    ToolPolicy defaultPolicy_ = ToolPolicy::ALLOW;
    std::shared_ptr<AllowedToolsStore> allowedStore_;
    std::vector<std::string> withheldPatterns_;  // kept so a tool registered later is dropped too
    std::set<std::string> withheldNames_;        // tools withheld: removed, or dropped at registration
    std::vector<std::vector<std::string>> allowedPatternSets_;  // a tool must match one glob of each
    std::set<std::string> preApproved_;

    /// Convert string to lowercase for case-insensitive matching.
    static std::string toLower(const std::string& s);
};

} // namespace gaia
