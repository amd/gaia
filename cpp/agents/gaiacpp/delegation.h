// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Read-only helper agents for delegate_task: what a helper is, and how many run at once.

#pragma once

#include <cstdint>
#include <functional>
#include <memory>
#include <string>
#include <vector>

#include <gaia/agent.h>
#include <gaia/lemonade_client.h>
#include <gaia/workspace.h>

namespace gaia {

/// How many helpers run at once, and what decided it.
struct HelperWidth {
    int width = 1;
    std::string source;  // "override", "cloud", "npu", "slots", "unknown"
    std::string note;    // why the slot count is unknown
};

inline constexpr int kCloudHelperWidth = 8;
inline constexpr int kLocalHelperWidth = 4;
inline constexpr int kMaxHelperTasks = 16;
/// The most helpers one call runs once the tool has shared a many-file task out.
inline constexpr int kMaxSharedHelpers = 64;

/// True when modelId at baseUrl is served by a hosted provider, read off the names alone.
bool isHostedModel(const std::string& modelId, const std::string& baseUrl);

/// The window `modelId` starts at when nobody set one, from `base`: `hostedWindow()` (its
/// provider's, as Agent::hostedContextWindow reads it) for a hosted model or one `cloud` says
/// Lemonade routes to a provider, else at least the model's listed floor.
int unsetWindowFor(const std::string& modelId, const std::string& baseUrl, int base, bool cloud,
                   const std::function<int()>& hostedWindow);

/// The width for a model: one on the NPU, whatever was asked; else `fixed` above 0; else
/// kCloudHelperWidth for a hosted model; else a local model's slot count, at most
/// kLocalHelperWidth; one when the server does not say.
HelperWidth helperWidth(const std::string& modelId, const std::string& baseUrl,
                        const ModelCapacity& capacity, int fixed);

/// Tokens a helper keeps free of reading, for its prompt, its reasoning and its answer.
inline constexpr int kHelperReserveTokens = 8192;
/// The least window a helper is run with; below it, fewer helpers run at once.
inline constexpr int kMinHelperRoomTokens = 16384;

/// The tokens of window each of `width` helpers has. A model loaded with --kv-unified shares
/// one window among its running requests, the agent's own included; otherwise each slot gets
/// its share. `fallback` (the agent's window) when the server does not report the window.
int helperRoom(const ModelCapacity& capacity, int width, int fallback);

/// `width` lowered until each helper has kMinHelperRoomTokens, never below one; `note` says
/// why when it was lowered.
HelperWidth fitHelperWidth(HelperWidth width, const ModelCapacity& capacity, int fallback);

/// Bytes of files one helper is given to read when it has `roomTokens` of window.
std::uintmax_t helperShareBytes(int roomTokens);

/// One tool call a helper made, as its step log records it.
struct HelperCall {
    std::string name;
    json args;
    bool succeeded = false;
};

/// What the told-to-helpers line promises: their quotes are checked against the files.
extern const char* const kEvidenceBrief;

/// The evidence check of docs/spec/sub-agents.mdx, without a model call: a quote on a line
/// that names a file must be in that file, a quote on a line that names none must be in one of
/// the files the helper read or was given, each path the task gave must have been read or
/// searched, and "not found" needs a look first. Returns {quotes, matched} plus unmatched,
/// unread and unlooked_absence for what it could not confirm. `assigned` are the task's
/// paths; relative paths resolve against `cwd`. Quotes of `brief` are the task's words, not evidence.
json checkHelperEvidence(const std::string& answer, const std::vector<std::string>& assigned,
                         const std::vector<HelperCall>& calls, const std::string& cwd,
                         const std::string& brief = "");

/// True when `evidence` holds something the check could not confirm.
bool evidenceUnconfirmed(const json& evidence);

/// An agent that can only read: file_read, file_search and read_tool_output, inside the
/// folders `workspace` allows (null = anywhere the user can read). It has no
/// delegate_task, so a helper cannot start another. `withheld` are the parent's
/// withheld globs (ToolRegistry::withheldPatterns) and `allowed` its allow-lists
/// (ToolRegistry::allowedPatternSets), so a helper never has a tool the parent may not use.
class HelperAgent : public Agent {
public:
    HelperAgent(const AgentConfig& config, std::shared_ptr<const Workspace> workspace,
                const std::vector<std::string>& withheld = {},
                const std::vector<std::vector<std::string>>& allowed = {},
                std::string workingFolder = "", std::string singleFile = "");

    /// A fresh, already validated assignment from the parent. Never replay on a repair turn.
    void prepareReads(std::vector<std::string> paths) { prepared_ = std::move(paths); }

    /// The tools a helper is built with, in registration order.
    static const std::vector<std::string>& toolNames();

    /// The tool calls of the helper's latest query, with whole arguments.
    const std::vector<ToolCallRecord>& lastCalls() const { return turnToolCalls(); }

protected:
    void registerTools() override;
    std::string getSystemPrompt() const override;
    std::optional<std::pair<std::string, json>> initialRead(size_t index) const override {
        if (index >= prepared_.size()) return std::nullopt;
        return std::make_pair("file_read", json{{"path", prepared_[index]}});
    }
    int initialReadReplyLimit() const override;
    void onTurnEnd() override { prepared_.clear(); }
    std::optional<std::string> announcedStepNote(const std::string& answer) override;

private:
    std::shared_ptr<const Workspace> workspace_;
    std::string workingFolder_;
    // A user-assigned, pre-dispatched helper can read only this file, even on repair.
    std::string singleFile_;
    std::vector<std::string> prepared_;
};

}  // namespace gaia
