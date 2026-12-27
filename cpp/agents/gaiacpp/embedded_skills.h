// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The starter skills gaiacpp carries inside its own binary, so a fresh install
// has them without a separate download. They are unpacked once per pack digest
// into <GAIA home>/cache/gaiacpp-skills/<digest>/ and read from there like any
// other skill root.

#pragma once

#include <cstddef>
#include <optional>
#include <string>
#include <vector>

#include "gaia/skill_library.h"

namespace gaia {

struct EmbeddedSkillFile {
    const char* path;  // relative to the skills folder, '/' separated
    const unsigned char* data;
    std::size_t size;
};

/// The files compiled in (none when built with GAIACPP_EMBED_SKILLS=OFF).
const EmbeddedSkillFile* embeddedSkillFiles(std::size_t* count);

/// True when this binary carries compiled-in starter skills (does no disk I/O).
bool hasEmbeddedSkills();

/// SHA-256 over every embedded file's path and content; names the unpack folder.
const char* embeddedSkillsDigest();

/// Where the built-in skills of `gaiaHome` live: <gaiaHome>/cache/gaiacpp-skills.
std::string embeddedSkillsCache(const std::string& gaiaHome);

/// Write `files` to <cacheRoot>/<digest>/ unless that pack is already complete,
/// and return the folder. Throws std::runtime_error when it can't be written.
std::string unpackSkillFiles(const EmbeddedSkillFile* files, std::size_t count,
                             const std::string& digest, const std::string& cacheRoot);

/// Unpack the built-in skills under `cacheRoot` (once per pack) and return
/// their folder, or "" when this binary carries none.
std::string materializeEmbeddedSkills(const std::string& cacheRoot);

/// Verify a loaded object and every file next to it against the compiled
/// pack. A sibling skills/ directory and a .complete stamp are not proof.
bool matchesSkillPack(const Skill& skill, const std::string& packPath,
                      const EmbeddedSkillFile* files, std::size_t count);
bool isEmbeddedSkill(const Skill& skill);

/// The skill roots gaiacpp reads: SkillLibrary's defaults, with the built-in
/// pack among the agent-bundled roots. Throws std::runtime_error naming how to
/// run without skills when the pack can't be unpacked. `configuredSetOnly` is
/// for a run with skills already off that loads a configured skill set: the
/// error then says how to start without that set.
std::vector<SkillRoot> gaiacppSkillRoots(bool configuredSetOnly = false,
                                        std::optional<std::string> project = std::nullopt);

}  // namespace gaia
