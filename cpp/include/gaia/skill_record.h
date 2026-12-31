// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// SkillRecord: gaiacpp's reader for <skills root>/skill-lock.json, the record
// the backend writes for each skill it installs or a person reviews. The
// Python side is src/gaia/skills/lock.py; both read the fixtures in
// tests/fixtures/skill_record/, so they agree on every field.
//
// gaiacpp only reads the record. Fields it does not know are ignored here and
// kept by the backend when it rewrites the file.

#pragma once

#include <map>
#include <optional>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include "gaia/export.h"

namespace gaia {

/// What a person allowed a reviewed skill to do. Unset: the skill was never
/// reviewed in an app and keeps today's rules.
enum class SkillAccess { Unset, Off, ReadOnly, ReadWrite };

/// What running a reviewed command does.
enum class CommandKind { Read, Change, Irreversible };

/// Result of a safety-check tier. Unset: that tier has not run.
enum class SafetyResult { Unset, Passed, Review, Blocked };

enum class SetupState { Unset, Needed, Done, Failed };

struct GAIA_API ReviewedCommand {
    std::string id;
    /// Script path relative to the skill folder, or the absolute path of a
    /// program this skill's setup installed.
    std::string program;
    CommandKind kind = CommandKind::Change;
    std::string label;
    std::string templateText;
    std::string programSha256;
    std::vector<std::string> subcommand;
    std::vector<std::string> flags;
    /// The flags allowed that take no value, such as `--json`.
    std::vector<std::string> switches;
};

struct GAIA_API SafetyCheck {
    SafetyResult result = SafetyResult::Unset;
    SafetyResult scripted = SafetyResult::Unset;
    SafetyResult review = SafetyResult::Unset;
    std::string model;
    std::string checklist;
    std::string digest;
    std::string checkedAt;
};

struct GAIA_API AlwaysRunGrant {
    std::string action;
    bool allChanges = false;
    std::string commandDigest;
    std::string grantedAt;
    std::string via;
};

struct GAIA_API SkillRecord {
    std::string name;
    std::string version;
    std::string source;
    std::string installedTier;
    std::string contentDigest;
    std::string codeDigest;
    bool captured = false;
    bool codeTrusted = true;
    SkillAccess access = SkillAccess::Unset;
    std::vector<ReviewedCommand> commands;
    SetupState setupState = SetupState::Unset;
    SafetyCheck safety;
    std::vector<AlwaysRunGrant> alwaysRun;
    std::map<std::string, std::string> fileDigests;
    std::vector<std::string> signInFiles;
    /// Whether the skill's own code goes online, and whether it can reach a hosted model by
    /// itself. True unless the review said no.
    bool goesOnline = true;
    bool hostedModel = true;
    /// Environment variables a reviewed command gets its secrets in. Each value is read from
    /// GAIA's secret store, slot "skill:<name>:<variable>"; it is never in this file.
    std::vector<std::string> secretEnv;
    /// GAIA's own skills for the same service, and the ones the person chose this skill over.
    std::vector<std::string> overlaps;
    std::vector<std::string> replaces;

    /// The reviewed command with this id, or nullptr.
    const ReviewedCommand* command(const std::string& id) const;
};

/// Records keyed by skill name.
using SkillRecords = std::map<std::string, SkillRecord>;

/// The record file name inside a skills root.
GAIA_API extern const char* const kSkillRecordFile;

/// The list of what added skills did, one JSON object a line, beside the record.
/// src/gaia/skills/activity.py reads it for the activity list and the health word.
GAIA_API extern const char* const kSkillActivityFile;

/// Add `line` to <skillsRoot>/skill-activity.jsonl with the time as `at`. Throws std::runtime_error.
GAIA_API void appendSkillActivity(const std::string& skillsRoot, nlohmann::json line);

/// Parse the text of a skill-lock.json. Throws SkillValidationError naming the
/// field and the fix when the text is not a valid record.
GAIA_API SkillRecords parseSkillRecords(const std::string& text,
                                        const std::string& where = kSkillRecordFile);

/// Read <skillsRoot>/skill-lock.json. A missing file is an empty record set;
/// an unreadable or invalid one throws SkillValidationError.
GAIA_API SkillRecords loadSkillRecords(const std::string& skillsRoot);

}  // namespace gaia
