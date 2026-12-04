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
//   3. claude-project ./.claude/skills/<name>/ (loadable, not listed)
//   4. claude-import  ~/.claude/skills/<name>/ (loadable, not listed)
//
// Skills that ship their own tools (tools.py) need the Python runtime; here
// they load as instructions only, and load_skill says so.

#pragma once

#include <functional>
#include <map>
#include <mutex>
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
};

class GAIA_API SkillLibrary : public SkillLoader {
public:
    /// The default roots for this process (see the file comment).
    static std::vector<SkillRoot> defaultRoots();

    explicit SkillLibrary(std::vector<SkillRoot> roots = defaultRoots());

    /// Scan every root again. Parse failures are kept in failures(), not thrown.
    void refresh();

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

    /// Full instructions for `name`, parsed from disk. Throws SkillError when
    /// no such skill exists or it no longer parses.
    Skill loadFull(const std::string& name) const;

    /// Learned changes for a skill, composed over its authored body. Must not
    /// throw; a resolver that does leaves the authored text in place.
    using BodyResolver = std::function<ResolvedSkill(const Skill& authored)>;
    void setBodyResolver(BodyResolver resolver) { resolver_ = std::move(resolver); }

    /// loadFull with the learned changes applied: what the model is given. A
    /// skill held in the prompt is resolved again each time the prompt is built.
    /// `applied` receives how many changes took effect.
    Skill loadEffective(const std::string& name, size_t* applied = nullptr) const;

    /// list_skills and load_skill.
    void registerTools(ToolRegistry& registry);

    /// Tell the library which tools this agent has, so skills written against
    /// another agent's tool names work here. `aliases` maps a name a skill may
    /// use to this agent's name for the same tool (read_file -> file_read);
    /// `has` says whether a tool, by this agent's name, can be called now.
    /// Once set, a skill that ships its own tools or requires one `has`
    /// rejects is unavailable: left out of the catalog, and refused by
    /// load_skill with the names that are missing.
    void setToolView(std::map<std::string, std::string> aliases,
                     std::function<bool(const std::string&)> has);

    /// The tools `skill` needs that this agent lacks, by the skill's own names.
    /// Empty when it can run here, or when no tool view is set.
    /// A skill's own tools this host implements itself, by registered name ("guides/show_recipe").
    /// Such a tool is not missing, though the skill ships it as Python.
    void setBuiltInSkillTools(std::set<std::string> names) { builtInSkillTools_ = std::move(names); }

    /// Asked whether the host can run a skill's other own tools some other way (a Python tool
    /// host). While it answers true, no own tool counts as missing.
    void setSkillToolHost(std::function<bool()> available) { skillToolHost_ = std::move(available); }

    /// For a tool a skill requires that this agent does not have itself: the name it is reached
    /// under when the host can serve it from elsewhere (a Python tool set), or "" when it can't.
    /// Such a tool is not missing, and skill instructions name it by the returned name.
    void setServedTools(std::function<std::string(const std::string&)> nameFor) { servedTool_ = std::move(nameFor); }

    /// The required tools of `skill` that are neither this agent's own nor served: missingTools()
    /// without the skill's own tools. And the ones that are served, by the skill's names.
    std::vector<std::string> servedTools(const Skill& skill) const;

    /// The tools `skill` ships that the host has not built in, by the skill's own names.
    std::vector<std::string> hostedTools(const Skill& skill) const;

    std::vector<std::string> missingTools(const Skill& skill) const;

    /// The skills whose instructions the model has, as it was given them: loaded for the chat,
    /// or handed over by load_skill. A copy changed on disk since is not what is returned.
    std::map<std::string, Skill> skillsInUse() const;

    /// Skills this host never offers, whatever is installed (one that only works beside the
    /// GAIA desktop window, in a host that has none). Applies from the next refresh().
    void setExcludedSkills(std::set<std::string> names) { excluded_ = std::move(names); }

    /// Tools this PC withholds whatever the agent, each with the reason the user is told.
    void setWithheldTools(std::map<std::string, std::string> reasons) { withheldTools_ = std::move(reasons); }

    /// Why a skill missing `missing` can't run: the PC's reason when every one is withheld
    /// here, else that this agent lacks them.
    std::string missingToolsReason(const std::vector<std::string>& missing) const;

    /// `text` with every tool name a skill may use replaced by this agent's. Fenced code
    /// blocks are left as written: there the same word may be the code's own identifier.
    std::string withOwnToolNames(const std::string& text) const;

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
    static std::string installFromFolder(const std::string& source,
                                         const std::string& destRoot = userRoot(),
                                         bool allowExperimental = false,
                                         std::string* tierOut = nullptr);

    /// The skill hub origin: $GAIA_HUB_URL, else https://hub.amd-gaia.ai.
    static std::string hubUrl();

    /// Download `name` (exact `version`, or the latest when empty) from the
    /// hub, check the bundle's SHA-256 against the hub manifest, unpack it and
    /// install it through installFromFolder (signature check and tier gate).
    static std::string installFromHub(const std::string& name, const std::string& version = "",
                                      const std::string& destRoot = userRoot(),
                                      bool allowExperimental = false,
                                      std::string* tierOut = nullptr);

    /// The hub's published skills that match `query` (every one when empty), best
    /// match first: {name, description, version, tier, own_tools}. A word of the
    /// query matches when it appears in a skill's name or description, ignoring
    /// case; one- and two-letter words count only when the query has no longer
    /// one. Throws SkillError when the catalog can't be read.
    static json searchHub(const std::string& query);

    /// search_skill_hub, install_skill and remove_skill: the hub, from a chat.
    /// install_skill and remove_skill ask first, act on the user's own skill
    /// folder (`destRoot`), and install signed skills only.
    void registerHubTools(ToolRegistry& registry, const std::string& destRoot = userRoot());

    /// Remove an installed skill from `root`. Returns false when absent.
    static bool removeInstalled(const std::string& name, const std::string& root = userRoot());

    // ---- SkillLoader (manifest skill sets) ----
    bool loadSkill(const std::string& name) override;
    bool unloadSkill(const std::string& name) override;
    bool isLoaded(const std::string& name) const override;
    std::string loadedVersion(const std::string& name) const override;

private:
    std::vector<SkillRoot> roots_;
    std::map<std::string, Skill> skills_;
    std::vector<std::string> failures_;
    std::vector<std::string> shadowed_;
    BodyResolver resolver_;
    std::string learnedBody(const Skill& authored, size_t* applied) const;

    std::map<std::string, std::string> toolAliases_;
    std::function<bool(const std::string&)> hasTool_;
    std::set<std::string> builtInSkillTools_;
    std::function<bool()> skillToolHost_;
    std::function<std::string(const std::string&)> servedTool_;
    std::map<std::string, std::string> withheldTools_;
    std::set<std::string> excluded_;
    std::string ownName(const std::string& required) const;

    mutable std::mutex loadedMutex_;
    std::map<std::string, Skill> loaded_;  // full skills loaded via the seam
    mutable std::map<std::string, Skill> handed_;  // skills load_skill handed to the model
};

} // namespace gaia
