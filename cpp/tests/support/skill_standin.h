// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The acme-tracker stand-in, installed into a GAIA home as a reviewed skill.

#pragma once

#include <filesystem>
#include <fstream>
#include <string>

#include <gaia/skill_gate.h>

namespace testsupport {

/// Copies the stand-in to <home>/skills/acme-tracker and records it at `access` ("" = copied in
/// with no record). Returns its folder.
inline std::filesystem::path installTracker(const std::filesystem::path& home, const std::string& access) {
    namespace fs = std::filesystem;
    const fs::path tracker = home / "skills" / "acme-tracker";
    const fs::path standins = fs::u8path(GAIA_REPO_FIXTURES_DIR) / "skill_standins";
    fs::create_directories(tracker.parent_path());
    fs::copy(standins / "acme-tracker", tracker, fs::copy_options::recursive);
    // A run of the stand-in by the Python tests leaves a cache in the fixture folder.
    fs::remove_all(tracker / "scripts" / "__pycache__");
    if (access.empty()) return tracker;
    std::ifstream in(standins / "records.json", std::ios::binary);
    gaia::json entry = gaia::json::parse(in)["skills"]["acme-tracker"];
    entry["access"] = access;
    for (const auto& f : fs::recursive_directory_iterator(tracker)) {
        const std::string rel = fs::relative(f.path(), tracker).generic_u8string();
        if (f.is_regular_file() && rel.find("__pycache__") == std::string::npos) {
            entry["file_digests"][rel] = gaia::SkillGate::fileDigest(f.path().u8string());
        }
    }
    std::ofstream(home / "skills" / "skill-lock.json", std::ios::binary)
        << gaia::json{{"schema_version", 1}, {"skills", {{"acme-tracker", entry}}}}.dump();
    return tracker;
}

/// Gives one of the stand-in's scripts another body, reviewed as it now is, and merges `fields`
/// into the skill's record.
inline void rewriteTrackerScript(const std::filesystem::path& tracker, const std::string& script,
                                 const std::string& body, const gaia::json& fields = gaia::json::object()) {
    const std::filesystem::path file = tracker / "scripts" / script;
    std::ofstream(file, std::ios::binary) << body;
    const std::filesystem::path lock = tracker.parent_path() / "skill-lock.json";
    std::ifstream in(lock, std::ios::binary);
    gaia::json all = gaia::json::parse(in);
    in.close();
    gaia::json& entry = all["skills"]["acme-tracker"];
    entry["file_digests"]["scripts/" + script] = gaia::SkillGate::fileDigest(file.u8string());
    entry.update(fields);
    std::ofstream(lock, std::ios::binary) << all.dump();
}

/// Gives the stand-in instructions with no declared permissions, as many packages come: with
/// them the skill can't be loaded.
inline void rewriteTrackerNotes(const std::filesystem::path& tracker) {
    const std::filesystem::path file = tracker / "SKILL.md";
    std::ofstream(file, std::ios::binary) << "---\nname: acme-tracker\ndescription: Reads tickets.\n---\n\nRun it.\n";
    const std::filesystem::path lock = tracker.parent_path() / "skill-lock.json";
    std::ifstream in(lock, std::ios::binary);
    gaia::json all = gaia::json::parse(in);
    in.close();
    all["skills"]["acme-tracker"]["file_digests"]["SKILL.md"] = gaia::SkillGate::fileDigest(file.u8string());
    std::ofstream(lock, std::ios::binary) << all.dump();
}

/// The command line that runs one of the stand-in's scripts.
inline std::string trackerCommand(const std::filesystem::path& tracker, const std::string& script,
                                  const std::string& rest) {
    return "python " + (tracker / "scripts" / script).generic_u8string() + " " + rest;
}

}  // namespace testsupport
