// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <filesystem>
#include <fstream>
#include <iterator>
#include <random>
#include <string>

#include "../agents/gaiacpp/embedded_skills.h"
#include "support/unique_temp.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

const unsigned char kSkill[] = "---\nname: demo\ndescription: Demo.\n---\n\nBody.\n";
const unsigned char kAsset[] = {0x00, 0xff, 0x10};
const EmbeddedSkillFile kPack[] = {
    {"demo/SKILL.md", kSkill, sizeof kSkill - 1},
    {"demo/assets/blob.bin", kAsset, sizeof kAsset},
    {"demo/empty.txt", kAsset, 0},
};

struct TempDir {
    fs::path path;
    TempDir() {
        std::mt19937_64 rng(std::random_device{}());
        path = fs::temp_directory_path() / testsupport::perProcess("gaia-embedded-skills-" + std::to_string(rng()));
        fs::create_directories(path);
    }
    ~TempDir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

std::string slurp(const fs::path& path) {
    std::ifstream in(path, std::ios::binary);
    return std::string(std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>());
}

}  // namespace

TEST(EmbeddedSkills, AreUnpackedByteForByteIntoAFolderNamedByTheirDigest) {
    TempDir tmp;
    const std::string pack = unpackSkillFiles(kPack, 3, "abc123", tmp.path.u8string());

    EXPECT_EQ(fs::u8path(pack), tmp.path / "abc123");
    EXPECT_EQ(slurp(tmp.path / "abc123" / "demo" / "SKILL.md"),
              std::string(reinterpret_cast<const char*>(kSkill), sizeof kSkill - 1));
    EXPECT_EQ(slurp(tmp.path / "abc123" / "demo" / "assets" / "blob.bin"), std::string("\x00\xff\x10", 3));
    EXPECT_TRUE(fs::is_regular_file(tmp.path / "abc123" / "demo" / "empty.txt"));
    EXPECT_EQ(fs::file_size(tmp.path / "abc123" / "demo" / "empty.txt"), 0u);
    int entries = 0;
    for (const auto& e : fs::directory_iterator(tmp.path)) {
        (void)e;
        ++entries;
    }
    EXPECT_EQ(entries, 1);
}

TEST(EmbeddedSkills, OnlyTheOriginalInstructionsAndTheirAssetsQualifyForAutoLoad) {
    TempDir tmp;
    const auto pack = unpackSkillFiles(kPack, 3, "abc123", tmp.path.u8string());
    const auto dir = fs::u8path(pack) / "demo";
    auto skill = parseSkillFile(dir.u8string(), "agent-bundled");
    ASSERT_TRUE(matchesSkillPack(skill, pack, kPack, 3));
    auto different = skill;
    different.body += " extra";
    EXPECT_FALSE(matchesSkillPack(different, pack, kPack, 3));
    const auto other = unpackSkillFiles(kPack, 3, "adjacent", tmp.path.u8string());
    EXPECT_FALSE(matchesSkillPack(skill, other, kPack, 3));
    SkillLibrary lib({{"agent-bundled", pack}});
    lib.setBundleVerifier([&](const Skill& s) { return matchesSkillPack(s, pack, kPack, 3); });
    EXPECT_TRUE(lib.loadMatched("demo", 32768, false));
    std::ofstream(dir / "extra.py") << "different";
    EXPECT_FALSE(matchesSkillPack(skill, pack, kPack, 3));
    fs::remove(dir / "extra.py");
    std::ofstream(dir / "assets" / "blob.bin", std::ios::binary) << "xyz";
    EXPECT_FALSE(matchesSkillPack(skill, pack, kPack, 3));
    fs::remove(dir / "assets" / "blob.bin");
    EXPECT_FALSE(matchesSkillPack(skill, pack, kPack, 3));
    std::ofstream(dir / "assets" / "blob.bin", std::ios::binary).write(reinterpret_cast<const char*>(kAsset), 3);
    ASSERT_TRUE(matchesSkillPack(skill, pack, kPack, 3));
    std::ofstream(dir / "SKILL.md", std::ios::app) << "extra";
    EXPECT_FALSE(matchesSkillPack(skill, pack, kPack, 3));
    lib.beginSkillTurn(false);
    EXPECT_FALSE(lib.isLoaded("demo"));
    EXPECT_FALSE(lib.loadMatched("demo", 32768, false));
}

TEST(EmbeddedSkills, ACompletePackIsNotWrittenAgain) {
    TempDir tmp;
    const std::string pack = unpackSkillFiles(kPack, 3, "abc123", tmp.path.u8string());
    std::ofstream(fs::u8path(pack) / "demo" / "SKILL.md") << "edited";

    EXPECT_EQ(unpackSkillFiles(kPack, 3, "abc123", tmp.path.u8string()), pack);
    EXPECT_EQ(slurp(fs::u8path(pack) / "demo" / "SKILL.md"), "edited");
}

TEST(EmbeddedSkills, APackLeftHalfWrittenIsReplaced) {
    TempDir tmp;
    fs::create_directories(tmp.path / "abc123" / "demo");
    std::ofstream(tmp.path / "abc123" / "demo" / "SKILL.md") << "half";

    const std::string pack = unpackSkillFiles(kPack, 3, "abc123", tmp.path.u8string());
    EXPECT_NE(slurp(fs::u8path(pack) / "demo" / "SKILL.md").find("name: demo"), std::string::npos);
    EXPECT_TRUE(fs::is_regular_file(fs::u8path(pack) / "demo" / "assets" / "blob.bin"));
}

TEST(EmbeddedSkills, AFolderThatCantBeWrittenIsAnErrorNotAnEmptyPack) {
    TempDir tmp;
    const fs::path notAFolder = tmp.path / "cache";
    std::ofstream(notAFolder) << "a file where the cache folder should be";

    EXPECT_THROW(unpackSkillFiles(kPack, 3, "abc123", notAFolder.u8string()), std::runtime_error);
}

TEST(EmbeddedSkills, RejectsUnsafeDigest) {
    TempDir tmp;
    for (const char* bad : {"", ".", "..", "../escape", "a/b", "a\\b"}) {
        EXPECT_THROW(unpackSkillFiles(kPack, 3, bad, tmp.path.u8string()), std::runtime_error) << bad;
    }
}

// The unit-test build carries no pack, so in-process agent tests keep an empty skill list.
TEST(EmbeddedSkills, ABinaryBuiltWithoutThePackUnpacksNothing) {
    TempDir tmp;
    EXPECT_FALSE(hasEmbeddedSkills());
    EXPECT_EQ(materializeEmbeddedSkills(tmp.path.u8string()), "");
    EXPECT_TRUE(fs::is_empty(tmp.path));
}
