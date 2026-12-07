// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The learned overlay on an authored skill: corrections kept in agent memory
// (the skill_deltas table) and composed over SKILL.md when the skill loads. The
// file on disk is never written.
//
// A port of the Python agent's gaia.skills.sections and
// gaia.agents.base.skill_deltas. Both agents read the same rows, so the same
// body and rows must give the same text here as there:
// tests/fixtures/skill_overlay_cases.json holds the two to each other.

#pragma once

#include <string>
#include <utility>
#include <vector>

#include "gaia/export.h"
#include "gaia/types.h"

namespace gaia {

/// One heading-delimited span of a skill body, heading line included.
struct GAIA_API SkillSection {
    std::string slug;     // "_preamble" for text before the first heading
    int level = 0;        // 1-6; 0 for the preamble
    std::string heading;  // heading text, "" for the preamble
    std::string text;

    std::string digest() const;
    bool isPreamble() const;
};

/// The anchor slug for a heading: lowercase, runs of anything else as one dash.
GAIA_API std::string slugifyHeading(const std::string& heading);

/// "sha256:<hex>" over `text` with CRLF and CR read as LF.
GAIA_API std::string sectionDigest(const std::string& text);

/// Split a body at its ATX headings, skipping `#` lines inside fenced code.
/// Rendering the sections gives the body back; only a preamble of nothing but blank space is dropped.
GAIA_API std::vector<SkillSection> parseSkillSections(const std::string& body);
GAIA_API std::string renderSkillSections(const std::vector<SkillSection>& sections);

/// The section named by a slug, or by its heading as written; nullptr when none.
GAIA_API const SkillSection* findSkillSection(const std::vector<SkillSection>& sections,
                                              const std::string& slugOrHeading);

/// Byte spans of `snippet` in `text`: exact matches, else matches with every
/// run of whitespace interchangeable (a quote wrapped differently).
GAIA_API std::vector<std::pair<size_t, size_t>> findSnippetSpans(const std::string& text,
                                                                 const std::string& snippet);
GAIA_API std::string replaceSnippet(const std::string& text, const std::string& snippet,
                                    const std::string& replacement);

/// One row of skill_deltas.
struct GAIA_API SkillDelta {
    static constexpr const char* kReplaceSection = "replace_section";
    static constexpr const char* kReplaceSnippet = "replace_snippet";
    static constexpr const char* kDropSection = "drop_section";
    static constexpr const char* kStaged = "staged";
    static constexpr const char* kActive = "active";
    static constexpr const char* kArchived = "archived";

    std::string id;
    std::string baseName;
    std::string scope;
    std::string kind;
    std::string anchorSection;
    std::string anchorDigest;
    json payload = json::object();
    json provenance = json::object();
    std::string status;
    std::string supersededBy;  // "" when live
    std::string createdAt;
    std::string approvedAt;

    /// Active and not superseded: the only rows that change a skill.
    bool resolvable() const { return status == kActive && supersededBy.empty(); }
};

struct GAIA_API OverlayNote {
    std::string deltaId;
    std::string section;
    std::string outcome;  // applied | orphaned | stale | snippet_not_found | unknown_kind | superseded | malformed_payload
    std::string detail;
};

struct GAIA_API ResolvedSkill {
    std::string body;
    std::vector<OverlayNote> notes;
    std::vector<std::string> applied;  // ids, in the order they applied
};

/// How much larger a learned overlay may make a skill, in estimated tokens.
constexpr int kMaxOverlayTokens = 120;
/// The most text one delta may carry, in characters.
constexpr size_t kMaxDeltaPayloadChars = 2000;

/// Prompt tokens for `text`, as the Python agent estimates them (characters / 4).
GAIA_API int estimateSkillTokens(const std::string& text);

/// `base` with the resolvable `deltas` composed in. Never throws: a delta that
/// cannot apply cleanly is skipped with a note and the authored text stands.
GAIA_API ResolvedSkill resolveSkillBody(const std::string& base, std::vector<SkillDelta> deltas);

/// Why `delta` must not be stored over `base` beside the active rows in
/// `existing`, or "" when it may. Provenance is the caller's to judge.
GAIA_API std::string skillDeltaRefusal(const std::string& base, const SkillDelta& delta,
                                       const std::vector<SkillDelta>& existing);

/// Two deltas with the same key are the same lesson learned twice: the later
/// one retires the earlier instead of stacking on it.
GAIA_API std::string supersessionKey(const SkillDelta& delta);

}  // namespace gaia
