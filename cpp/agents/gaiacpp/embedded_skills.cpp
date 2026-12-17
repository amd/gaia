// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "embedded_skills.h"

#include <chrono>
#include <filesystem>
#include <fstream>
#include <random>
#include <stdexcept>

#include "gaia/security.h"

namespace gaia {

namespace fs = std::filesystem;

namespace {

const char* const kComplete = ".complete";
const auto kStalePack = std::chrono::hours(24 * 30);
const auto kStaleStaging = std::chrono::hours(24);

std::string randomSuffix() {
    std::random_device rd;
    static const char hex[] = "0123456789abcdef";
    std::string out;
    out.reserve(8);
    for (int i = 0; i < 8; ++i) out += hex[rd() % 16];
    return out;
}

void writeFile(const fs::path& path, const unsigned char* data, std::size_t size) {
    std::error_code ec;
    fs::create_directories(path.parent_path(), ec);
    if (ec) throw std::runtime_error("can't create " + path.parent_path().u8string() + ": " + ec.message());
    std::ofstream out(path, std::ios::binary | std::ios::trunc);
    if (size > 0) out.write(reinterpret_cast<const char*>(data), static_cast<std::streamsize>(size));
    out.close();
    if (!out) throw std::runtime_error("can't write " + path.u8string());
}

// Packs of other gaiacpp versions; one still installed unpacks its own again.
void removeStalePacks(const fs::path& cacheRoot, const fs::path& current) {
    std::error_code ec;
    const auto now = fs::file_time_type::clock::now();
    const auto packCutoff = now - kStalePack;
    const auto stagingCutoff = now - kStaleStaging;
    for (fs::directory_iterator it(cacheRoot, ec), end; !ec && it != end; it.increment(ec)) {
        if (it->path() == current) continue;
        const std::string leaf = it->path().filename().u8string();
        const bool isStaging = leaf.rfind(".unpacking-", 0) == 0;
        std::error_code timeEc;
        const auto written = fs::last_write_time(it->path(), timeEc);
        if (timeEc) continue;
        if (written >= (isStaging ? stagingCutoff : packCutoff)) continue;
        std::error_code removeEc;
        fs::remove_all(it->path(), removeEc);
    }
}

}  // namespace

#ifndef GAIACPP_EMBED_SKILLS
// Built without the starter pack: the generated table is absent.
const EmbeddedSkillFile* embeddedSkillFiles(std::size_t* count) {
    *count = 0;
    return nullptr;
}
const char* embeddedSkillsDigest() { return ""; }
#endif

bool hasEmbeddedSkills() {
    std::size_t count = 0;
    embeddedSkillFiles(&count);
    return count > 0;
}

std::string embeddedSkillsCache(const std::string& gaiaHome) {
    return (fs::u8path(gaiaHome) / "cache" / "gaiacpp-skills").u8string();
}

std::string unpackSkillFiles(const EmbeddedSkillFile* files, std::size_t count,
                             const std::string& digest, const std::string& cacheRoot) {
    if (digest.empty() || digest[0] == '.' || digest.find_first_of("/\\") != std::string::npos) {
        throw std::runtime_error("invalid embedded skills digest");
    }
    const fs::path root = fs::u8path(cacheRoot);
    const fs::path pack = root / fs::u8path(digest);
    std::error_code ec;
    if (fs::is_regular_file(pack / kComplete, ec)) {
        // Marks the pack as in use, so another version's clean-up leaves it alone.
        fs::last_write_time(pack, fs::file_time_type::clock::now(), ec);
        return pack.u8string();
    }

    // Unpack beside the final folder, then rename: a second gaiacpp starting
    // at the same moment must never read half a pack.
    const fs::path staging = root / (std::string(".unpacking-") + randomSuffix());
    try {
        for (std::size_t i = 0; i < count; ++i) {
            writeFile(staging / fs::u8path(files[i].path), files[i].data, files[i].size);
        }
        writeFile(staging / kComplete, nullptr, 0);
    } catch (...) {
        fs::remove_all(staging, ec);
        throw;
    }
    if (fs::is_regular_file(pack / kComplete, ec)) {  // another gaiacpp finished it meanwhile
        fs::remove_all(staging, ec);
        return pack.u8string();
    }
    fs::remove_all(pack, ec);  // a half-written pack from a run that was killed
    fs::rename(staging, pack, ec);
    if (ec) {
        const std::string why = ec.message();
        std::error_code ignore;
        fs::remove_all(staging, ignore);
        // Another gaiacpp finished the same pack first.
        if (fs::is_regular_file(pack / kComplete, ignore)) return pack.u8string();
        throw std::runtime_error("can't move the unpacked skills to " + pack.u8string() + ": " + why);
    }
    removeStalePacks(root, pack);
    return pack.u8string();
}

std::string materializeEmbeddedSkills(const std::string& cacheRoot) {
    std::size_t count = 0;
    const EmbeddedSkillFile* files = embeddedSkillFiles(&count);
    if (count == 0) return "";
    return unpackSkillFiles(files, count, embeddedSkillsDigest(), cacheRoot);
}

std::vector<SkillRoot> gaiacppSkillRoots(bool configuredSetOnly) {
    std::vector<SkillRoot> roots = SkillLibrary::defaultRoots();
    if (!hasEmbeddedSkills()) return roots;

    const std::string home = gaiaHome();
    const std::string hint =
        configuredSetOnly ? " The configured skill set may name one of them. To start without it, remove "
                            "--skill-manifest / --skill-set, or \"skillManifest\" / \"skillSet\" from the settings file."
                          : " Run with --no-skills to work without skills.";
    if (home.empty()) {
        throw std::runtime_error("GAIA's built-in skills have nowhere to be unpacked: neither GAIA_HOME nor "
                                 "the home folder is set." +
                                 hint);
    }
    const std::string cache = embeddedSkillsCache(home);
    std::string pack;
    try {
        pack = materializeEmbeddedSkills(cache);
    } catch (const std::exception& e) {
        throw std::runtime_error("GAIA's built-in skills could not be unpacked into " + cache + ": " + e.what() +
                                 ". Free some space or fix that folder's permissions." + hint);
    }
    // After a skills folder beside the program, before the user's own.
    auto at = roots.begin();
    while (at != roots.end() && at->label == "agent-bundled") ++at;
    roots.insert(at, SkillRoot{"agent-bundled", pack, true, false});
    return roots;
}

}  // namespace gaia
