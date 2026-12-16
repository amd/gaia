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
// Skills that ship their own tools (tools.py) need the Python runtime; here
// they load as instructions only, and load_skill says so.

#pragma once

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
};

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

/// Format the user message sent to the model after activating (or failing to activate) `command`.
/// Mirrors Python's `gaia.skills.command.skill_command_message`.
GAIA_API std::string skillCommandMessage(const SkillCommand& command, bool ok,
                                         const std::string& directory = "",
                                         const std::string& detail = "");

class GAIA_API SkillLibrary : public SkillLoader {
public:
    /// The default roots for this process (see the file comment).
    static std::vector<SkillRoot> defaultRoots();

    /// Skill folders of enabled Claude Code plugins from ~/.claude/plugins/installed_plugins.json
    /// and enabledPlugins in ~/.claude/settings.json (plus projectDir's .claude/settings*.json when non-empty).
    static std::vector<SkillRoot> claudePluginSkillRoots(const std::string& projectDir = "");

    /// The project folder `cwd` belongs to: the nearest folder below the home folder that holds a
    /// .git/.hg/.svn folder or a project manifest, else `cwd` itself. gaiapy's resolve_project_folder.
    static std::string projectFolder(const std::string& cwd);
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
    std::string renderPrompt() const;
    /// The skills the catalog lists: skills() without those from a root that is never offered.
    std::map<std::string, Skill> listedSkills() const;

    /// Full instructions for `name`, parsed from disk. Throws SkillError when
    /// no such skill exists or it no longer parses.
    Skill loadFull(const std::string& name) const;

    /// Learned changes for a skill, composed over its authored body. Must not
    /// throw; a resolver that does leaves the authored text in place.
    using BodyResolver = std::function<ResolvedSkill(const Skill& authored)>;
    void setBodyResolver(BodyResolver resolver) { resolver_ = std::move(resolver); }

    /// Starts a loaded skill's own tools (its tools.py) and returns the names it registered,
    /// or throws why they could not start. `stop` ends them when the skill is unloaded.
    using ToolStarter = std::function<std::vector<std::string>(const Skill&)>;
    void setToolHost(ToolStarter start, std::function<void(const std::string& name)> stop) {
        toolStart_ = std::move(start);
        toolStop_ = std::move(stop);
    }

    /// Start `s`'s own tools and say what the model should know of them: their names, or
    /// why they are not available. "" for a skill that has none. The note is also kept
    /// under the skill's instructions in the prompt while it stays loaded.
    std::string startOwnTools(const Skill& s);

    /// loadFull with the learned changes applied: what the model is given. A
    /// skill held in the prompt is resolved again each time the prompt is built.
    /// `applied` receives how many changes took effect.
    Skill loadEffective(const std::string& name, size_t* applied = nullptr) const;

    /// list_skills and load_skill, plus unload_skill and skill_status on demand.
    /// `onUnloaded` runs after a skill leaves the prompt, so the caller can rebuild it.
    void registerTools(ToolRegistry& registry, std::function<void()> onUnloaded = {});

    /// Drop `name` from the prompt and from the folders opened with load_skill. The skill
    /// stays installed. False when it was neither loaded nor opened.
    bool unloadEverywhere(const std::string& name);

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
    /// the same gate as `gaia skill install --allow-experimental`. `tierOut`
    /// receives verified / community / experimental.
    /// `beforeInstall` sees the validated skill and the tier it would land on before anything
    /// is copied; throwing from it stops the install.
    using InstallGate = std::function<void(const Skill&, const std::string& tier)>;
    static std::string installFromFolder(const std::string& source,
                                         const std::string& destRoot = userRoot(),
                                         bool allowExperimental = false,
                                         std::string* tierOut = nullptr,
                                         const InstallGate& beforeInstall = {});

    /// The skill hub origin: $GAIA_HUB_URL, else https://hub.amd-gaia.ai.
    static std::string hubUrl();

    /// Download `name` (exact `version`, or the latest when empty) from the
    /// hub, check the bundle's SHA-256 against the hub manifest, unpack it and
    /// install it through installFromFolder (signature check and tier gate).
    /// A checksum or signature that does not hold throws SkillVerificationError.
    static std::string installFromHub(const std::string& name, const std::string& version = "",
                                      const std::string& destRoot = userRoot(),
                                      bool allowExperimental = false,
                                      std::string* tierOut = nullptr,
                                      const InstallGate& beforeInstall = {});

    /// Where the hub's catalog is kept for offline use: catalog-cache.json in GAIA's home,
    /// the file the Python side reads and writes.
    static std::string hubCatalogCachePath();

    /// What a hub search came to. `offline`: the hub could not be reached and the entries are
    /// from the cache, generated at `generatedAt`.
    struct HubSearch {
        json entries = json::array();
        bool offline = false;
        std::string generatedAt;
    };

    /// The hub's published skills matching `query` (empty = all of them), best match first.
    /// The catalog is fetched and matched here: the query is never sent anywhere. Throws
    /// SkillError when the hub can't be reached and no cached catalog exists.
    static HubSearch searchHub(const std::string& query, const std::string& cachePath = hubCatalogCachePath());

    /// The skill entries of a catalog's `agents` list that match `query`: an entry matches when
    /// a query word is in its id, name, description or tool names. Most words matched first.
    static json matchHubSkills(const json& agents, const std::string& query);

    /// search_skill_hub, install_skill and remove_skill, all on demand. The last two ask the
    /// user first. `onChanged` runs after a skill is installed or removed.
    void registerHubTools(ToolRegistry& registry, std::function<void()> onChanged = {});

    /// True once a hub install of `name` failed its checksum or signature check in this
    /// session: nothing may bring that skill in by another route.
    bool failedVerification(const std::string& name) const;
    /// Every skill failedVerification() holds, sorted.
    std::vector<std::string> failedVerifications() const;

    /// Name the tool that adds a skill from pasted text, a link or a folder, so list_skills
    /// says how to add one; "" (the default) says nothing.
    void setAddSkillTool(std::string name);
    /// What the model is told about such a skill.
    static std::string failedVerificationMessage(const std::string& name);

    /// Remove an installed skill from `root`. Returns false when absent.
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

    /// Names of the skills loaded into requests or opened with load_skill, sorted.
    std::vector<std::string> loadedNames() const;

    /// The folder of each skill loaded into requests or opened with load_skill, that came from disk.
    std::vector<std::string> loadedDirectories() const;

private:
    std::vector<SkillRoot> roots_;
    std::map<std::string, Skill> skills_;
    std::vector<std::string> failures_;
    std::vector<std::string> shadowed_;
    BodyResolver resolver_;
    ToolStarter toolStart_;
    std::function<void(const std::string&)> toolStop_;
    Skill loadIntoPrompt(const std::string& name, const Skill& meta);
    std::string learnedBody(const Skill& authored, size_t* applied) const;

    mutable std::mutex loadedMutex_;
    std::map<std::string, Skill> loaded_;  // full skills loaded via the seam
    std::map<std::string, std::string> toolNotes_;  // what startOwnTools said, per loaded skill
    std::set<std::string> failedVerification_;  // hub installs that failed their checksum or signature
    std::set<std::string> opened_;         // folders of skills the model opened with load_skill
    std::string addSkillTool_;             // named by list_skills, guarded by loadedMutex_
};

} // namespace gaia
