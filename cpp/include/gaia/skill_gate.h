// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// SkillGate: decides what happens to a shell command that runs an added
// skill's code, from the skill's record in <skills root>/skill-lock.json.
//
//   NotASkillCommand  no added skill's script or program; GAIA's ordinary rules apply
//   Runs              a listed read, or a change the person always allows
//   Asks              a change at Read-write: ask, offering "Always run" for this action
//   NotRun            Off, Read-only, nobody present, unreviewed or untrusted code
//
// A command is a skill's when it runs a script inside that skill's folder in the
// user skills root, a file with the same fingerprint as one, or a program the
// skill's record names. Reads are an exact allow-list: the command must be one
// plain line whose words match a recorded command's sub-command, flags (one
// value each) and positional count. Anything else that runs the skill's code is
// unknown, and unknown means change. Skills in other roots (bundled, project,
// plugins) are not judged here.
//
// The cases live in tests/fixtures/skill_standins/rule_table.json.

#pragma once

#include <functional>
#include <map>
#include <mutex>
#include <optional>
#include <string>
#include <vector>

#include "gaia/export.h"
#include "gaia/skill_record.h"
#include "gaia/types.h"

namespace gaia {

/// One chat's own skill levels, shared by every agent built for the chat: a change applies from
/// the next command. A level here only ever lowers the skill's own.
class GAIA_API ChatSkillLevels {
public:
    /// Unset clears the chat's choice for `skill`.
    void set(const std::string& skill, SkillAccess level);
    void replace(std::map<std::string, SkillAccess> levels);
    std::map<std::string, SkillAccess> all() const;

private:
    mutable std::mutex mu_;
    std::map<std::string, SkillAccess> levels_;
};

/// "off", "read-only" or "read-write"; "" for Unset.
GAIA_API const char* skillAccessName(SkillAccess level);
/// "read", "change" or "irreversible".
GAIA_API const char* commandKindName(CommandKind kind);

/// {"<skill>": "off" | "read-only" | "read-write"} as the apps send it.
/// Throws std::invalid_argument naming the entry that can't be read.
GAIA_API std::map<std::string, SkillAccess> parseSkillLevels(const json& levels);
/// The same shape back.
GAIA_API json skillLevelsJson(const std::map<std::string, SkillAccess>& levels);

struct GAIA_API SkillGateSettings {
    /// The user skills root (GAIA_HOME/skills): the only root whose skills are judged.
    std::string userSkillsRoot;
    SkillRecords records;
    /// Why the record file could not be read; non-empty refuses every user skill's code.
    std::string recordsError;
    /// With recordsError set, the records as they were last read (empty = never in this process): the
    /// programs they name stay refused too, and nothing in them is allowed.
    SkillRecords lastRecords;
    /// Per-chat levels; a skill's effective level is the lower of this and its record's.
    std::map<std::string, SkillAccess> chatLevels;
    /// A skill folder with no record is code nobody reviewed (true), or keeps today's
    /// rules (false) while no app can review it yet.
    bool holdUnrecorded = true;
    /// False for runs nobody can answer (schedules, one-shot runs, the API): no change runs.
    bool personPresent = true;
    /// The person chose to run commands without asking.
    bool fullAccess = false;
    /// Internet off: a skill that goes online runs nothing.
    bool internetOff = false;
    /// Local only: a skill that can reach a hosted model by itself runs nothing.
    bool localOnly = false;
    /// The chat's model is a compact-tier one, none of which has passed the change evals for
    /// an added skill yet: every skill is Read-only.
    bool smallModel = false;
    /// Read the line as bash would (true) or as cmd.exe would (false).
    bool posixShell = true;
    /// Names of the variables the chat's shell has exported; one that steers which
    /// program runs (PATH, PYTHONPATH...) makes no command a listed read, and nor does one
    /// that can redirect a request (HTTPS_PROXY, ACME_URL) for a skill given a sign-in.
    std::vector<std::string> sessionVariables;
    /// Where a bare program name is looked up; empty = the PATH environment variable.
    std::vector<std::string> searchPath;
    /// What the files a line names hold, run in a folder; nullopt when that can't be told, and
    /// then no "Always run" is offered for an unlisted command. Unset = the folder alone counts.
    std::function<std::optional<std::string>(const std::string& command, const std::string& cwd)> filesHeld;
    /// Whether a path is on another computer and must not be looked up. Unset = every share
    /// but the one the command runs in; the skills root's own is always looked up.
    std::function<bool(const std::string&)> outsideShare;
};

enum class SkillOutcome { NotASkillCommand, Runs, Asks, NotRun };

struct GAIA_API SkillCommandDecision {
    SkillOutcome outcome = SkillOutcome::NotASkillCommand;
    /// The skill the command belongs to; for a shared program, the one whose level decided.
    std::string skill;
    /// The recorded command it matched; "" when the command is unknown.
    std::string actionId;
    CommandKind kind = CommandKind::Change;
    /// The recorded label and its sentence with the command's values filled in; "" when unknown.
    std::string label;
    std::string sentence;
    /// The key an "Always run" for this command is kept under; "" when none is offered. It names the
    /// state of the reviewed code, and for an unlisted command the folder and the files it names too.
    std::string grantScope;
    /// SkillGate::commandDigest() of the listed command, for keeping "Always run" in every chat.
    std::string commandDigest;
    /// The key "Always run all changes from this skill" is kept under; only for a recorded change.
    std::string allChangesScope;
    /// For a recorded command, the variables its secrets go in (SkillRecord::secretEnv).
    std::vector<std::string> secretEnv;
    /// For NotRun, the plain reason the model is given.
    std::string why;
    /// For NotRun, whether `why` says to write the command another way.
    bool offersRetry = false;
    /// A look-up written with a last `| head -5` or `| tail`: run this instead, then shorten() what it
    /// printed. Piped, the script's exit code is lost, and with it that it is signed out.
    std::string runAs;
    size_t keepLines = 0;
    bool keepLast = false;

    /// `text` as the command's own `head` or `tail` would have left it; unchanged without one.
    std::string shorten(const std::string& text) const;
};

class GAIA_API SkillGate {
public:
    explicit SkillGate(SkillGateSettings settings);

    /// Decide `command`, run with the shell standing in `cwd`. `alwaysAllowed` answers
    /// whether this chat holds an "Always run" under a grant scope; the record's own
    /// grants are checked as well. Unset = none in this chat.
    SkillCommandDecision decide(const std::string& command, const std::string& cwd,
                                const std::function<bool(const std::string&)>& alwaysAllowed = {}) const;

    const SkillGateSettings& settings() const { return settings_; }

    /// "sha256:<hex>" over a file's bytes, the form skill-lock.json keeps in file_digests.
    static std::string fileDigest(const std::string& path);

    /// "sha256:<hex>" over a recorded command's reviewed parts: an "Always run" grant
    /// keeps it in command_digest and lapses when the command is reviewed differently.
    /// Python's ReviewedCommand.digest() computes the same value.
    static std::string commandDigest(const ReviewedCommand& command);

private:
    SkillGateSettings settings_;
};

/// Whether a skill's finished, failed command says its service signed the person out.
GAIA_API bool saysSignedOut(const std::string& output);

/// How an added skill in the user skills root is offered to the model this chat:
/// hidden when it is Off, or with a short note when its scripts can't run or it is
/// Read-only. Its folder is <userSkillsRoot>/<skill>.
struct GAIA_API SkillOffer {
    bool hidden = false;
    std::string note;
};
GAIA_API SkillOffer skillOffer(const SkillGateSettings& settings, const std::string& skill);

/// The added skill the person chose over GAIA's own skill `builtIn`, while that one is offered; "" when none is.
GAIA_API std::string skillUsedInstead(const SkillGateSettings& settings, const std::string& builtIn);

/// GAIA's own skills for the same service that the added `skill` was not chosen over.
GAIA_API std::vector<std::string> builtInsUsedInstead(const SkillGateSettings& settings, const std::string& skill);

}  // namespace gaia
