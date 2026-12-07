// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include "support/env.h"

#include <gaia/skill_library.h>
#include <gaia/tool_registry.h>

#include <chrono>
#include <filesystem>
#include <fstream>
#include <random>
#include <string>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#endif

using namespace gaia;
namespace fs = std::filesystem;

namespace {

class TempTree {
public:
    TempTree() {
        std::mt19937_64 rng(std::random_device{}());
        path_ = fs::temp_directory_path() / ("gaia-skill-lib-" + std::to_string(rng()));
        fs::create_directories(path_);
    }
    ~TempTree() {
        std::error_code ec;
        fs::remove_all(path_, ec);
    }
    const fs::path& path() const { return path_; }

    void skill(const std::string& root, const std::string& name, const std::string& description,
               const std::string& body) {
        const fs::path dir = path_ / root / name;
        fs::create_directories(dir);
        std::ofstream(dir / "SKILL.md") << "---\nname: " << name << "\ndescription: " << description
                                        << "\n---\n\n" << body << "\n";
    }
    void raw(const std::string& root, const std::string& name, const std::string& text) {
        const fs::path dir = path_ / root / name;
        fs::create_directories(dir);
        std::ofstream(dir / "SKILL.md") << text;
    }
    SkillRoot root(const std::string& label, const std::string& dir, bool listed = true) const {
        return SkillRoot{label, (path_ / dir).string(), listed, !listed};
    }

private:
    fs::path path_;
};

}  // namespace

TEST(SkillLibraryTest, UserRootTrimsAndExpandsVariables) {
    testsupport::EnvGuard home("GAIA_HOME");
    testsupport::EnvGuard rootVar("GAIA_CPP_9763_SKILLS_HOME");
    const fs::path dir = fs::temp_directory_path() / "gaia-9763-skills-home";
    rootVar.set(dir.string());
    home.set("  ${GAIA_CPP_9763_SKILLS_HOME}  ");
    EXPECT_EQ(fs::path(SkillLibrary::userRoot()), dir / "skills");
    bool seen = false;
    for (const auto& r : SkillLibrary::defaultRoots()) {
        if (r.label != "user") continue;
        EXPECT_EQ(fs::path(r.path), dir / "skills");
        seen = true;
    }
    EXPECT_TRUE(seen) << "defaultRoots has no user root";
}

TEST(SkillLibraryTest, UserRootExpandsTilde) {
    testsupport::EnvGuard home("GAIA_HOME");
    const std::string userHome = testsupport::homeDir();
    if (userHome.empty()) GTEST_SKIP() << "HOME is not set";
    home.set("  ~/gaia-9763-skills-home  ");
    const fs::path expected = fs::path(userHome) / "gaia-9763-skills-home" / "skills";
    EXPECT_EQ(fs::path(SkillLibrary::userRoot()), expected);
}

TEST(SkillLibraryTest, EarlierRootShadowsAndIsReported) {
    TempTree t;
    t.skill("bundled", "summarize", "Summarize documents (bundled).", "Bundled body.");
    t.skill("user", "summarize", "Summarize documents (user).", "User body.");
    t.skill("user", "data-explore", "Explore a CSV or spreadsheet.", "Explore body.");
    SkillLibrary lib({t.root("agent-bundled", "bundled"), t.root("user", "user")});

    ASSERT_EQ(lib.skills().size(), 2u);
    EXPECT_EQ(lib.skills().at("summarize").root, "agent-bundled");
    ASSERT_EQ(lib.shadowed().size(), 1u);
    EXPECT_NE(lib.shadowed()[0].find("summarize (user) shadowed by agent-bundled"), std::string::npos);
}

TEST(SkillLibraryTest, BrokenSkillIsReportedNotThrown) {
    TempTree t;
    t.raw("user", "broken", "no frontmatter here\n");
    t.skill("user", "fine", "A fine skill.", "Body.");
    SkillLibrary lib({t.root("user", "user")});
    EXPECT_EQ(lib.skills().count("fine"), 1u);
    ASSERT_EQ(lib.failures().size(), 1u);
    EXPECT_NE(lib.failures()[0].find("broken"), std::string::npos);
}

TEST(SkillLibraryTest, ClaudeSkillWithLongDescriptionAndLooseNameLoadsLikeFullFeatured) {
    TempTree t;
    const std::string longDescription(1500, 'x');
    t.raw("claude", "My_Skill", "---\nname: My_Skill\ndescription: " + longDescription + "\n---\n\nBody.\n");
    t.raw("claude", "no-description", "---\nname: no-description\n---\n\n# Title\n\nFirst paragraph\nof the body.\n");
    SkillLibrary lib({t.root("claude-project", "claude", false)});

    EXPECT_TRUE(lib.failures().empty()) << lib.failures()[0];
    ASSERT_EQ(lib.skills().count("my-skill"), 1u);
    EXPECT_EQ(lib.skills().at("my-skill").description, longDescription);
    EXPECT_EQ(lib.skills().at("no-description").description, "First paragraph of the body.");
    EXPECT_EQ(lib.loadFull("my-skill").body, "Body.");
}

TEST(SkillLibraryTest, GaiaOwnedRootStillRefusesALongDescription) {
    TempTree t;
    t.skill("user", "wordy", std::string(1500, 'x'), "Body.");
    SkillLibrary lib({t.root("user", "user")});
    EXPECT_EQ(lib.skills().count("wordy"), 0u);
    ASSERT_EQ(lib.failures().size(), 1u);
}

TEST(SkillLibraryTest, FailureNamesTheSkillFolderNotTheFile) {
    TempTree t;
    t.raw("claude", "broken-skill", "no frontmatter here\n");
    SkillLibrary lib({t.root("claude-project", "claude", false)});
    ASSERT_EQ(lib.failures().size(), 1u);
    const std::string key = lib.failures()[0].substr(0, lib.failures()[0].find(": "));
    EXPECT_EQ(fs::path(key).filename().string(), "broken-skill");
}

TEST(SkillLibraryTest, CatalogListsOnlyListedRootsAndNoBodies) {
    TempTree t;
    t.skill("user", "data-explore", "Explore a CSV or spreadsheet.", "SECRET-BODY-TEXT");
    t.skill("claude", "imported", "Imported from another host.", "Imported body.");
    SkillLibrary lib({t.root("user", "user"), t.root("claude-import", "claude", false)});
    const std::string prompt = lib.renderPrompt();
    EXPECT_NE(prompt.find("==== SKILLS ===="), std::string::npos);
    EXPECT_NE(prompt.find("- data-explore: Explore a CSV or spreadsheet."), std::string::npos);
    EXPECT_EQ(prompt.find("imported"), std::string::npos) << "imports are loadable, not listed";
    EXPECT_EQ(prompt.find("SECRET-BODY-TEXT"), std::string::npos) << "bodies load on demand";
}

TEST(SkillLibraryTest, NoSkillsMeansNoCatalog) {
    TempTree t;
    SkillLibrary lib({t.root("user", "missing-dir")});
    EXPECT_EQ(lib.renderPrompt(), "");
}

TEST(SkillLibraryTest, LoadSkillToolReturnsInstructions) {
    TempTree t;
    t.skill("user", "data-explore", "Explore a CSV.", "Step 1: profile the columns.");
    t.skill("claude", "imported", "Imported.", "Imported body.");
    SkillLibrary lib({t.root("user", "user"), t.root("claude-import", "claude", false)});
    ToolRegistry reg;
    lib.registerTools(reg);

    json r = reg.executeTool("load_skill", json{{"name", "data-explore"}});
    EXPECT_EQ(r["status"], "success");
    EXPECT_NE(r["instructions"].get<std::string>().find("profile the columns"), std::string::npos);

    json imported = reg.executeTool("load_skill", json{{"name", "imported"}});
    EXPECT_EQ(imported["status"], "success") << "unlisted imports still load by name";

    json missing = reg.executeTool("load_skill", json{{"name", "nope"}});
    EXPECT_EQ(missing["status"], "error");
    EXPECT_NE(missing["error"].get<std::string>().find("Installed: data-explore"), std::string::npos);

    json listed = reg.executeTool("list_skills", json::object());
    EXPECT_EQ(listed["skills"].size(), 2u);
}

TEST(SkillLibraryTest, LoaderSeamPutsBodyInPrompt) {
    TempTree t;
    t.skill("user", "coding", "Write and fix code.", "Always run the tests.");
    SkillLibrary lib({t.root("user", "user")});
    EXPECT_FALSE(lib.loadSkill("absent"));
    ASSERT_TRUE(lib.loadSkill("coding"));
    EXPECT_TRUE(lib.isLoaded("coding"));
    EXPECT_NE(lib.renderPrompt().find("Always run the tests."), std::string::npos);
    EXPECT_TRUE(lib.unloadSkill("coding"));
    EXPECT_EQ(lib.renderPrompt().find("Always run the tests."), std::string::npos);
}

TEST(SkillLibraryTest, RefreshDiscoversAddedSkillsAndPrunesRemovedLoadedSkills) {
    TempTree t;
    t.skill("user", "alpha", "Alpha skill.", "Alpha body.");
    SkillLibrary lib({t.root("user", "user")});
    ASSERT_TRUE(lib.loadSkill("alpha"));
    EXPECT_TRUE(lib.isLoaded("alpha"));

    // Add a new skill and remove the previously loaded skill on disk.
    t.skill("user", "beta", "Beta skill.", "Beta body.");
    fs::remove_all(t.path() / "user" / "alpha");

    lib.refresh();
    EXPECT_EQ(lib.skills().count("beta"), 1u);
    EXPECT_EQ(lib.skills().count("alpha"), 0u);
    EXPECT_FALSE(lib.isLoaded("alpha")) << "removed skill should be pruned from loaded_";
    const std::string prompt = lib.renderPrompt();
    EXPECT_NE(prompt.find("- beta: Beta skill."), std::string::npos);
    EXPECT_EQ(prompt.find("Alpha body."), std::string::npos);
}

TEST(SkillLibraryTest, RealHubSkillsParse) {
    // The skills GAIA ships must load in the native runtime unchanged.
    const fs::path hub = fs::path(GAIA_CPP_SOURCE_DIR) / ".." / "hub" / "skills";
    if (!fs::is_directory(hub)) GTEST_SKIP() << "hub/skills not present in this checkout";
    SkillLibrary lib({SkillRoot{"agent-bundled", hub.string(), true, false}});
    EXPECT_TRUE(lib.failures().empty()) << lib.failures()[0];
    EXPECT_GE(lib.skills().size(), 10u);
    for (const auto& [name, _] : lib.skills()) {
        EXPECT_NO_THROW(lib.loadFull(name)) << name;
    }
}

TEST(SkillLibraryTest, InstallValidatesCopiesAndReplaces) {
    TempTree t;
    t.skill("src", "data-explore", "Explore a CSV.", "Version one.");
    const std::string dest = (t.path() / "installed").string();
    const std::string where = SkillLibrary::installFromFolder((t.path() / "src" / "data-explore").string(), dest, true);
    EXPECT_TRUE(fs::is_regular_file(fs::path(where) / "SKILL.md"));

    t.skill("src2", "data-explore", "Explore a CSV.", "Version two.");
    SkillLibrary::installFromFolder((t.path() / "src2" / "data-explore").string(), dest, true);
    SkillLibrary lib({SkillRoot{"user", dest, true, false}});
    EXPECT_NE(lib.loadFull("data-explore").body.find("Version two."), std::string::npos);
    for (const auto& e : fs::directory_iterator(dest)) {
        EXPECT_NE(e.path().filename().string()[0], '.') << "no staging leftovers";
    }

    EXPECT_TRUE(SkillLibrary::removeInstalled("data-explore", dest));
    EXPECT_FALSE(SkillLibrary::removeInstalled("data-explore", dest));
    EXPECT_THROW(SkillLibrary::removeInstalled("../etc", dest), SkillError);
}

#ifdef _WIN32
TEST(SkillLibraryTest, InstallAndRemoveUnderANonAsciiUserProfile) {
    testsupport::EnvGuard gaia("GAIA_HOME");
    testsupport::EnvGuard config("GAIA_CONFIG_DIR");
    testsupport::EnvGuard profile("USERPROFILE");
    gaia.clear();
    config.clear();
    TempTree t;
    const fs::path profilePath = t.path() / fs::u8path("perfil-\xD0\x96");
    fs::create_directories(profilePath);
    testsupport::setEnvWide(L"USERPROFILE", profilePath.u8string());

    const fs::path userSkills = profilePath / ".gaia" / "skills";
    EXPECT_EQ(fs::u8path(SkillLibrary::userRoot()), userSkills);

    const fs::path sourceDir = t.path() / "src" / "data-explore";
    fs::create_directories(sourceDir);
    std::ofstream(sourceDir / "SKILL.md")
        << "---\nname: data-explore\ndescription: Explore a CSV.\n---\n\nVersion one.\n";

    const std::string where =
        SkillLibrary::installFromFolder(sourceDir.u8string(), SkillLibrary::userRoot(), true);
    EXPECT_EQ(fs::u8path(where), userSkills / "data-explore");
    EXPECT_TRUE(fs::is_regular_file(userSkills / "data-explore" / "SKILL.md"));

    SkillLibrary lib({SkillRoot{"user", SkillLibrary::userRoot(), true, false}});
    ASSERT_EQ(lib.skills().count("data-explore"), 1u);
    EXPECT_NE(lib.loadFull("data-explore").body.find("Version one."), std::string::npos);

    EXPECT_TRUE(SkillLibrary::removeInstalled("data-explore", SkillLibrary::userRoot()));
    EXPECT_FALSE(fs::exists(userSkills / "data-explore"));
}
#endif

TEST(SkillLibraryTest, AHubInstallRefusesANameThatIsNotPlain) {
    // Refused before any request: the name reaches the unpack command line.
    for (const char* name : {"", "x'; touch pwned; '", "a$b", "a b", "-rf", "../x", "a.b"}) {
        try {
            SkillLibrary::installFromHub(name, "1.0.0", "unused", false, nullptr);
            ADD_FAILURE() << name;
        } catch (const SkillError& e) {
            EXPECT_NE(std::string(e.what()).find("Not a skill name"), std::string::npos) << name << ": " << e.what();
        }
    }
}

TEST(SkillLibraryTest, InstallLeftoversAreIgnoredAndDoNotBlockInstalls) {
    TempTree t;
    t.skill("src", "data-explore", "Explore a CSV.", "Version one.");
    t.skill("installed", ".data-explore.installing", "Explore a CSV.", "Half-copied.");
    t.skill("installed", ".data-explore.installing-1a2b-0", "Explore a CSV.", "Half-copied.");
    t.skill("installed", ".data-explore.old-1a2b-0", "Explore a CSV.", "Superseded.");
    const std::string dest = (t.path() / "installed").string();

    SkillLibrary before({SkillRoot{"user", dest, true, false}});
    EXPECT_TRUE(before.failures().empty()) << before.failures()[0];

    EXPECT_NO_THROW(
        SkillLibrary::installFromFolder((t.path() / "src" / "data-explore").string(), dest, true));
    EXPECT_TRUE(fs::exists(fs::path(dest) / ".data-explore.installing-1a2b-0"))
        << "a staging folder that may belong to a running install is left alone";
    SkillLibrary after({SkillRoot{"user", dest, true, false}});
    EXPECT_TRUE(after.failures().empty()) << after.failures()[0];
    EXPECT_EQ(after.skills().count("data-explore"), 1u);
}

TEST(SkillLibraryTest, InstallRefusesBundlesWithSymlinks) {
    TempTree t;
    t.skill("src", "data-explore", "Explore a CSV.", "Body.");
    std::ofstream(t.path() / "outside.txt") << "not part of the bundle\n";
    std::error_code ec;
    fs::create_symlink(t.path() / "outside.txt", t.path() / "src" / "data-explore" / "notes.txt", ec);
    if (ec) GTEST_SKIP() << "this account can't create symlinks: " << ec.message();
    const std::string dest = (t.path() / "installed").string();
    EXPECT_THROW(
        SkillLibrary::installFromFolder((t.path() / "src" / "data-explore").string(), dest, true),
        SkillError);
    EXPECT_FALSE(fs::exists(fs::path(dest) / "data-explore"));
}

TEST(SkillLibraryTest, InstallRefusesInvalidSkills) {
    TempTree t;
    t.raw("src", "broken", "no frontmatter\n");
    EXPECT_THROW(SkillLibrary::installFromFolder((t.path() / "src" / "broken").string(),
                                                 (t.path() / "dest").string()),
                 SkillError);
    // Folder name must match the skill's name.
    t.skill("src", "wrong-folder", "x", "y");
    fs::rename(t.path() / "src" / "wrong-folder", t.path() / "src" / "other-name");
    EXPECT_THROW(SkillLibrary::installFromFolder((t.path() / "src" / "other-name").string(),
                                                 (t.path() / "dest").string()),
                 SkillError);
    EXPECT_THROW(SkillLibrary::installFromFolder((t.path() / "nowhere").string(),
                                                 (t.path() / "dest").string()),
                 SkillError);
}

#ifdef _WIN32
// The bundled skills ship beside gaiacpp.exe, so the root follows the running
// executable's folder (GetModuleFileNameW), not the process's current folder.
TEST(SkillLibraryTest, BundledRootIsBesideTheExecutableNotTheWorkingFolder) {
    wchar_t exe[MAX_PATH];
    const DWORD n = GetModuleFileNameW(nullptr, exe, MAX_PATH);
    ASSERT_GT(n, 0u);
    ASSERT_LT(n, static_cast<DWORD>(MAX_PATH));
    const fs::path expected = fs::path(std::wstring(exe, n)).parent_path() / "skills";

    const fs::path before = fs::current_path();
    const fs::path elsewhere = fs::temp_directory_path() /
                               ("gaia-skill-exe-cwd-" + std::to_string(GetCurrentProcessId()));
    fs::create_directories(elsewhere);
    fs::current_path(elsewhere);
    const std::vector<SkillRoot> roots = SkillLibrary::defaultRoots();
    fs::current_path(before);
    std::error_code ec;
    fs::remove_all(elsewhere, ec);

    bool seen = false;
    for (const auto& root : roots) {
        if (root.label != "agent-bundled") continue;
        seen = true;
        EXPECT_EQ(fs::path(root.path), expected) << "the bundled root follows the executable, not the working folder";
        EXPECT_TRUE(root.listed);
        EXPECT_FALSE(root.readOnly);
    }
    EXPECT_TRUE(seen) << "defaultRoots has no agent-bundled root";
}
#endif
