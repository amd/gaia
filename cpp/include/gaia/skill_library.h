// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// SkillLibrary: discovers SKILL.md skills, lists them in the system prompt,
// and loads their instructions on demand — the native counterpart of Python's
// SkillManager + skill catalog + load_skill (progressive disclosure).
//
// Roots, in precedence order (an earlier root's skill shadows a same-named
// later one, and the shadowing is reported, never silent):
//   1. agent-bundled  <exe dir>/skills/<name>/
//   2. user           ~/.gaia/skills/<name>/   ($GAIA_HOME/skills when set)
//   3. claude-project ./.claude/skills/<name>/ (loadable, not listed; only once the user
//      trusts the project folder, as `gaia trust add` records it)
//   4. claude-import  ~/.claude/skills/<name>/ + enabled Claude Code plugins' skills
//                     named <plugin>:<skill> (loadable, not listed)
//
// A host can register run_skill_tool for trusted user packages. Loading the
// instructions itself never imports Python code.
//
// <user root>/skill-lock.json is the record both runtimes keep of what a hub
// install put there (Python's gaia.skills.lock). A load checks the skill
// against it the way gaia.skills.drift and gaia.skills.tiers do.

#pragma once

#include <atomic>
#include <functional>
#include <map>
#include <mutex>
#include <optional>
#include <set>
#include <string>
#include <vector>

#include "gaia/export.h"
#include "gaia/skill.h"
#include "gaia/skill_overlay.h"
#include "gaia/skill_sets.h"
#include "gaia/tool_registry.h"

namespace gaia {

struct GAIA_API SkillRoot {
    std::string label;  // agent-bundled | user | claude-project | claude-import
    std::string path;
    bool listed = true;     // shown in the catalog
    bool readOnly = false;  // imported from another host
    std::string plugin;     // Claude Code plugin name: skills are named "<plugin>:<skill>"
    bool projectPinned = false;  // the project path was resolved before checking trust
};

/// The parameters a skill's tool declares. An unknown or missing type accepts anything.
GAIA_API std::vector<ToolParameter> declaredParameters(const SkillTool& tool);

/// A `/<name>` or `/<plugin>:<name>` skill invocation found in a user message.
struct GAIA_API SkillCommand {
    std::string name;
    std::string request;
    std::string lead;

    bool operator==(const SkillCommand& other) const {
        return name == other.name && request == other.request && lead == other.lead;
    }
    bool operator!=(const SkillCommand& other) const { return !(*this == other); }
};

/// True when `text` contains a whitespace-delimited `/<name>` or `/<plugin>:<name>` token
/// outside code blocks and inline code, whether or not that skill is installed.
GAIA_API bool namesASkill(const std::string& text);

/// The first installed skill `text` names as `/<name>` or `/<plugin>:<name>`, or nullopt.
/// Mirrors Python's `gaia.skills.command.parse_skill_command`, but splits words at ASCII whitespace
/// only: Python also splits at a no-break or other Unicode space. The cases both are tested on
/// are in tests/fixtures/skill_command_cases.json.
GAIA_API std::optional<SkillCommand> parseSkillCommand(const std::string& text,
                                                       const std::set<std::string>& installed);

/// Python's content_digest of a skill folder, as skill-lock.json records it: "sha256:<hex>" over
/// each file's POSIX relative path, NUL, byte length, NUL and raw bytes, in path order. Links,
/// `__pycache__`, `.git` and the tool caches are left out. Throws SkillError on an unreadable file.
GAIA_API std::string skillContentDigest(const std::string& directory);

/// Format the user message sent to the model after activating (or failing to activate) `command`.
/// Mirrors Python's `gaia.skills.command.skill_command_message`.
GAIA_API std::string skillCommandMessage(const SkillCommand& command, bool ok,
                                         const std::string& directory = "",
                                         const std::string& detail = "");

class GAIA_API SkillLibrary : public SkillLoader {
public:
    /// The default roots for this process (see the file comment).
    // A host with several workspaces supplies its scoped project folder.
    // An explicit empty folder prevents discovery from another chat's cwd.
    static std::vector<SkillRoot> defaultRoots(std::optional<std::string> project = std::nullopt);

    /// Skill folders of enabled Claude Code plugins from ~/.claude/plugins/installed_plugins.json
    /// and enabledPlugins in ~/.claude/settings.json (plus projectDir's .claude/settings*.json when non-empty).
    static std::vector<SkillRoot> claudePluginSkillRoots(const std::string& projectDir = "");

    /// The project folder `cwd` belongs to: the nearest folder below the home folder that holds a
    /// .git/.hg/.svn folder or a project manifest, else `cwd` itself. gaiapy's resolve_project_folder.
    static std::string projectFolder(const std::string& cwd);
    /// An explicit GAIA_PROJECT_ROOT takes precedence over the enclosing repository.
    static std::string projectRoot(const std::string& cwd);
    /// True for a directory containing a VCS marker or build manifest.
    static bool isRepository(const std::string& folder);
    /// Whether project_trust.json (beside GAIA's config.json) marks `folder` "trusted". A missing,
    /// unreadable or declined entry is not: a cloned repository's skills never load unasked.
    static bool projectTrusted(const std::string& folder);

    explicit SkillLibrary(std::vector<SkillRoot> roots = defaultRoots());

    /// Scan every root again. Parse failures are kept in failures(), not thrown.
    void refresh();

    /// Replace discovery roots and rescan.
    void setRoots(std::vector<SkillRoot> roots);

    /// Name -> skill metadata (body not loaded), winners of precedence only.
    const std::map<std::string, Skill>& skills() const { return skills_; }

    /// "path: reason" for each SKILL.md that failed to parse.
    const std::vector<std::string>& failures() const { return failures_; }

    /// "name (root) shadowed by root" for each same-named skill that lost.
    const std::vector<std::string>& shadowed() const { return shadowed_; }

    /// The system-prompt catalog ("==== SKILLS ====" + one line per listed
    /// skill), or "" when there are none. Bodies of skills loaded through the
    /// SkillLoader seam follow it.
    /// Omit the catalog when this run cannot load skills.
    std::string renderPrompt() const;

    /// Full instructions for `name`, parsed from disk. Throws SkillError when
    /// no such skill exists, it no longer parses, or skill-lock.json refuses it:
    /// a hub install at community or verified whose files, version or tier changed,
    /// any hub install whose SKILL.md now claims a higher tier, a permission above
    /// the tier it was installed at, or a lock file that can't be read.
    Skill loadFull(const std::string& name) const;

    /// The tier skill-lock.json holds `skill` to: the lower of its claim and the
    /// tier recorded at install. nullopt when it has no hub install record.
    static std::optional<std::string> heldTier(const Skill& skill);

    /// Learned changes for a skill, composed over its authored body. Must not
    /// throw; a resolver that does leaves the authored text in place.
    using BodyResolver = std::function<ResolvedSkill(const Skill& authored)>;
    void setBodyResolver(BodyResolver resolver) { resolver_ = std::move(resolver); }

    /// Why this agent can't run a skill (a tool it needs isn't offered here), or "" when it can.
    /// load_skill refuses with that reason instead of handing over instructions the model can't follow.
    using AvailabilityCheck = std::function<std::string(const Skill& skill)>;
    void setAvailabilityCheck(AvailabilityCheck check) { availability_ = std::move(check); }
    std::string unavailableReason(const Skill& skill) const { return availability_ ? availability_(skill) : ""; }

    /// How a skill stands for this chat: hidden from the model (turned off), or offered
    /// with a note the catalog and list_skills show beside it.
    struct Standing {
        bool hidden = false;
        std::string note;
        /// Hidden because the person turned it off: the prompt gives its name, and nothing else of it.
        bool off = false;
    };
    /// Unset = every skill offered as it is. Must not throw.
    using StandingResolver = std::function<Standing(const Skill& skill)>;
    void setStandingResolver(StandingResolver resolver) { standing_ = std::move(resolver); }
    Standing standingOf(const Skill& skill) const { return standing_ ? standing_(skill) : Standing{}; }

    /// loadFull with the learned changes applied: what the model is given. A
    /// skill held in the prompt is resolved again each time the prompt is built.
    /// `applied` receives how many changes took effect.
    Skill loadEffective(const std::string& name, size_t* applied = nullptr) const;

    /// A chat can turn off Python tools without closing the skill or unregistering its runner.
    void setToolRunnerCheck(std::function<bool()> check) { toolRunnerCheck_ = std::move(check); }

    /// list_skills and load_skill.
    void registerTools(ToolRegistry& registry);

    /// The same eligibility and active set used by the prompt and load_skill.
    using BundleVerifier = std::function<bool(const Skill&)>;
    void setBundleVerifier(BundleVerifier verify) { verifyBundle_ = std::move(verify); }
    void setCatalogEnabled(bool enabled) { catalogEnabled_ = enabled; }
    /// Give each listed skill one sentence when the prompt must stay short.
    /// `combining` keeps the long header, which tells a larger model to load every skill that fits.
    void setBriefCatalog(bool brief, bool combining = false) {
        briefCatalog_ = brief;
        combiningHeader_ = combining;
    }
    bool offered(const Skill& skill) const;
    std::set<std::string> activeNames() const;

    /// Strong load_skill recommendations use the same provenance and grant
    /// checks as automatic loading, without activating the skill.
    bool canRecommend(const std::string& name, bool fullAccess) const;

    /// Opt-in semantic selection. False leaves the match as a suggestion.
    /// A load still checks provenance, availability, size and shell grants.
    bool loadMatched(const std::string& name, int contextSize, bool fullAccess);
    void beginSkillTurn(bool fullAccess);
    /// Hide unrelated skill-set bodies for this turn only. User pins, open
    /// skills and automatic loads are never hidden. The catalogue stays visible.
    void deferBodies(const std::set<std::string>& names);
    void inheritUnloads(const SkillLibrary& previous, bool fullAccess);

    /// For a compact model, leave out a skill that needs a tool its tier withholds or that can run
    /// none of the tools it needs: a compact model improvises a stand-in for a missing tool, while a
    /// full model reads why and says what it can't do.
    void setCompact(bool compact) { compact_ = compact; }

    /// Keep terminal diagnostics out of app replies without changing which skills may load.
    void setAppGuidance(bool enabled) { appGuidance_ = enabled; }

    /// The user root (~/.gaia/skills, or $GAIA_HOME/skills).
    static std::string userRoot();

    /// Copy the skill folder `source` (holding SKILL.md) into `destRoot`,
    /// replacing an installed copy of the same name. The skill must validate
    /// and its folder must be named after it. Returns the installed folder.
    /// Throws SkillError / std::runtime_error naming what was wrong.
    ///
    /// A signed bundle (SIGNATURE.json) must verify, or the install is refused
    /// as tampered. A skill that is unsigned, or signed by a key the trust store
    /// doesn't know, is experimental and installs only with allowExperimental —
    /// the same gate as `gaia skill install --allow-experimental`.
    ///
    /// A folder install is not recorded in skill-lock.json, and an entry left by
    /// a hub install of the same name is dropped. `tierOut` receives verified /
    /// community / experimental.
    static std::string installFromFolder(const std::string& source,
                                         const std::string& destRoot = userRoot(),
                                         bool allowExperimental = false,
                                         std::string* tierOut = nullptr);

    /// The skill hub origin: $GAIA_HUB_URL, else https://hub.amd-gaia.ai.
    static std::string hubUrl();

    /// Download `name` (exact `version`, or the latest when empty) from the
    /// hub, check the bundle's SHA-256 against the hub manifest, unpack it and
    /// install it with installFromFolder's signature check and tier gate. The
    /// skill lands at the lower of the tier it claims and the tier its signature
    /// earned (`tierOut`; SKILL.md is rewritten when that lowers the claim), and
    /// the install is recorded in skill-lock.json as `gaia skill install` records it.
    static std::string installFromHub(const std::string& name, const std::string& version = "",
                                      const std::string& destRoot = userRoot(),
                                      bool allowExperimental = false,
                                      std::string* tierOut = nullptr);

    /// Remove an installed skill from `root`, and its skill-lock.json entry.
    /// Returns false when absent.
    static bool removeInstalled(const std::string& name, const std::string& root = userRoot());

    /// The largest SKILL.md loadSkill() puts in the system prompt: four times the longest in
    /// this repository, since every byte is sent with every request.
    static constexpr size_t kMaxLoadedSkillBytes = 256 * 1024;

    /// Load a skill explicitly invoked by the user (for example `/<name>` or `/<plugin>:<name>`),
    /// including read-only Claude imports and plugin skills. Enforces kMaxLoadedSkillBytes.
    /// Throws SkillError when absent, unreadable, or over the size limit.
    Skill activateSkill(const std::string& name);

    // ---- SkillLoader (manifest skill sets) ----
    /// Loads from the bundled and installed roots only: a skill that exists only under a
    /// `.claude/skills` root is not found (false). Throws SkillError naming a skill larger than
    /// kMaxLoadedSkillBytes.
    bool loadSkill(const std::string& name) override;
    bool unloadSkill(const std::string& name) override;
    bool isLoaded(const std::string& name) const override;
    std::string loadedVersion(const std::string& name) const override;

    /// The folder of each skill loaded into requests or opened with load_skill, that came from disk.
    std::vector<std::string> loadedDirectories() const;

    /// The Python tools of the skills open in this chat, by skill name. Empty where run_skill_tool can't run.
    std::vector<std::pair<std::string, SkillTool>> openTools() const;

    /// Whether a skill loaded into requests or opened with load_skill declares `shell:execute:<binary>`
    /// and may hold it: bundled or installed, not imported, and not experimental.
    bool grantsBinary(const std::string& binary, bool fullAccess = false) const;

private:
    std::string renderPromptWithStatus(json* status) const;
    std::vector<SkillRoot> roots_;
    std::map<std::string, Skill> skills_;
    std::vector<std::string> failures_;
    std::vector<std::string> shadowed_;
    BodyResolver resolver_;
    AvailabilityCheck availability_;
    StandingResolver standing_;
    std::function<bool()> toolRunnerCheck_;
    Skill checkedPromptSkill(const std::string& name, const Skill& meta) const;
    Skill loadIntoPrompt(const std::string& name, const Skill& meta, bool userPin);
    std::string learnedBody(const Skill& authored, size_t* applied) const;
    /// What a skill needs and this agent lacks: its own tools, and built-in ones it names.
    std::string toolsNotice(const Skill& skill) const;
    /// Prepend guidance for the tools named in the effective instructions.
    std::string instructionsFor(const Skill& skill, const std::string& body) const;
    /// Whether this agent can run the tools `skill` ships, through run_skill_tool.
    bool runsToolsOf(const Skill& skill) const;
    /// Keep known names for dispatch even when a chat setting temporarily prevents execution.
    std::vector<std::pair<std::string, SkillTool>> toolsOfOpenSkills() const;
    bool useCallToolForSkills() const;
    /// How to call `name`, when it is a tool of a skill in use; else "".
    std::string skillToolHint(const std::string& name) const;
    /// Why the skill can't be offered to this model, or empty: it needs a tool withheld on this PC or,
    /// with compact_, one the tier withholds, or it can run none of the tools it needs.
    std::string cannotOffer(const Skill& skill) const;

    const ToolRegistry* registry_ = nullptr;  // owned by the agent that owns this library
    std::atomic<bool> compact_{false};
    std::atomic<bool> appGuidance_{false};

    mutable std::mutex loadedMutex_;
    std::map<std::string, Skill> loaded_;  // full skills loaded via the seam
    std::set<std::string> opened_;  // folders of skills the model opened with load_skill
    BundleVerifier verifyBundle_;
    bool trustedMatch(const Skill& skill) const;
    std::optional<Skill> checkedMatch(const std::string& name, bool fullAccess) const;
    bool catalogEnabled_ = true;
    bool briefCatalog_ = false;
    bool combiningHeader_ = false;
    std::map<std::string, int> autoLoaded_;  // turns left including the current turn
    std::set<std::string> userPins_;  // explicit session or slash-command activations
    std::set<std::string> deferred_;  // loaded but omitted from this turn's prompt
    std::set<std::string> collapsed_;
    std::set<std::string> unloaded_;  // no further automatic loads in this session
};

} // namespace gaia
