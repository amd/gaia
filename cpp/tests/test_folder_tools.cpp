// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// browse_directory, tree and file_info against a folder the test builds.

#include <gtest/gtest.h>

#include <algorithm>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <string>
#include <vector>

#include <gaia/folder_tools.h>
#include <gaia/tool_registry.h>

using namespace gaia;
namespace fs = std::filesystem;

namespace {

class FolderToolsTest : public ::testing::Test {
protected:
    void SetUp() override {
        root_ = fs::temp_directory_path() /
                ("gaia-folder-tools-" + std::to_string(::testing::UnitTest::GetInstance()->random_seed()) + "-" +
                 ::testing::UnitTest::GetInstance()->current_test_info()->name());
        fs::remove_all(root_);
        fs::create_directories(root_ / "src" / "deep" / "deeper");
        fs::create_directories(root_ / "docs");
        fs::create_directories(root_ / ".git" / "objects");
        write("README.md", "one\ntwo\nthree");
        std::string binary;
        while (binary.size() < 3000) binary += std::string("\x00\x01\xFF" "ab", 5);
        write("big.bin", binary);
        write(".hidden", "x\n");
        write("src/main.cpp", "int main() {}\n");
        write("src/util.py", "pass\n");
        write("src/deep/deeper/leaf.txt", "leaf\n");
        write("docs/guide.md", "# Guide\n");
        write(".git/objects/blob", "blob");
        FolderTools::registerAll(reg_);
    }
    void TearDown() override {
        std::error_code ec;
        fs::remove_all(root_, ec);
    }
    void write(const std::string& rel, const std::string& content) {
        std::ofstream(root_ / fs::u8path(rel), std::ios::binary) << content;
    }
    json run(const std::string& tool, json args) {
        if (!args.contains("path")) args["path"] = root_.u8string();
        return reg_.executeTool(tool, args);
    }
    static std::vector<std::string> names(const json& r) {
        std::vector<std::string> out;
        for (const auto& item : r["items"]) out.push_back(item.value("name", ""));
        return out;
    }

    fs::path root_;
    ToolRegistry reg_;
};

}  // namespace

TEST_F(FolderToolsTest, AllThreeAreFreeAndOnDemand) {
    for (const char* name : {"browse_directory", "tree", "file_info"}) {
        const ToolInfo* t = reg_.findTool(name);
        ASSERT_NE(t, nullptr) << name;
        EXPECT_TRUE(t->onDemand) << name;
        EXPECT_EQ(t->policy, ToolPolicy::ALLOW) << name;
    }
}

TEST_F(FolderToolsTest, BrowseListsFoldersFirstAndLeavesHiddenNamesOut) {
    const json r = run("browse_directory", json::object());
    ASSERT_FALSE(r.contains("error")) << r.dump();
    EXPECT_EQ(names(r), (std::vector<std::string>{"docs", "src", "big.bin", "README.md"}));
    EXPECT_EQ(r["folders"], 2);
    EXPECT_EQ(r["files"], 2);
    EXPECT_EQ(r["total"], 4);
    EXPECT_EQ(r["items"][0]["type"], "folder");
    EXPECT_FALSE(r["items"][0].contains("size"));
    EXPECT_EQ(r["items"][2]["size"], 3000);
    EXPECT_EQ(r["items"][2]["size_text"], "2.9 KB");
    EXPECT_EQ(r["items"][3]["modified"].get<std::string>().size(), 16u) << "YYYY-MM-DD HH:MM";

    const json all = run("browse_directory", {{"show_hidden", true}});
    EXPECT_EQ(all["total"], 6) << all.dump();
}

TEST_F(FolderToolsTest, BrowseSortsFiltersAndCapsWhatItReturns) {
    const json bySize = run("browse_directory", {{"sort_by", "size"}});
    EXPECT_EQ(names(bySize), (std::vector<std::string>{"docs", "src", "big.bin", "README.md"}));

    const json onlyMd = run("browse_directory", {{"filter_type", ".MD"}});
    EXPECT_EQ(names(onlyMd), (std::vector<std::string>{"README.md"})) << "a type filter lists files only";

    const json capped = run("browse_directory", {{"max_items", 1}});
    EXPECT_EQ(capped["items"].size(), 1u);
    EXPECT_EQ(capped["total"], 4) << "the count still says how many there are";

    EXPECT_NE(run("browse_directory", {{"sort_by", "colour"}}).value("error", "").find("sort_by must be"),
              std::string::npos);
}

TEST_F(FolderToolsTest, AMissingFolderOrAFileIsAnErrorThatSaysWhatToDo) {
    const json gone = reg_.executeTool("browse_directory", {{"path", (root_ / "nope").u8string()}});
    EXPECT_NE(gone.value("error", "").find("does not exist"), std::string::npos) << gone.dump();
    const json file = reg_.executeTool("tree", {{"path", (root_ / "README.md").u8string()}});
    EXPECT_NE(file.value("error", "").find("Use file_info"), std::string::npos) << file.dump();
    EXPECT_NE(reg_.executeTool("file_info", json::object()).dump().find("path"), std::string::npos);
}

TEST_F(FolderToolsTest, TreeDrawsToTheDepthAskedAndSkipsGitAndHiddenNames) {
    const json r = run("tree", json::object());
    ASSERT_FALSE(r.contains("error")) << r.dump();
    const std::string tree = r["tree"].get<std::string>();
    EXPECT_NE(tree.find("|-- docs/\n|   `-- guide.md\n"), std::string::npos) << tree;
    EXPECT_NE(tree.find("|   |-- deep/\n|   |   `-- deeper/\n"), std::string::npos) << tree;
    EXPECT_EQ(tree.find("leaf.txt"), std::string::npos) << "the fourth level is past max_depth 3";
    EXPECT_EQ(tree.find(".git"), std::string::npos) << tree;
    EXPECT_EQ(tree.find(".hidden"), std::string::npos) << tree;
    EXPECT_FALSE(r["truncated"].get<bool>());
    EXPECT_EQ(r["folders"], 4);
    EXPECT_EQ(r["files"], 5);

    const std::string shallow = run("tree", {{"max_depth", 1}})["tree"].get<std::string>();
    EXPECT_EQ(shallow.find("main.cpp"), std::string::npos) << shallow;
    EXPECT_NE(run("tree", {{"max_depth", 4}})["tree"].get<std::string>().find("leaf.txt"), std::string::npos);
}

TEST_F(FolderToolsTest, TreeTakesPatternsSizesAndFoldersOnly) {
    const std::string py = run("tree", {{"include_pattern", "*.py"}})["tree"].get<std::string>();
    EXPECT_NE(py.find("util.py"), std::string::npos) << py;
    EXPECT_EQ(py.find("main.cpp"), std::string::npos) << py;
    EXPECT_NE(py.find("docs/"), std::string::npos) << "folders stay so the shape is readable";

    const std::string noSrc = run("tree", {{"exclude_pattern", "src"}})["tree"].get<std::string>();
    EXPECT_EQ(noSrc.find("src/"), std::string::npos) << noSrc;

    const json dirs = run("tree", {{"dirs_only", true}});
    EXPECT_EQ(dirs["files"], 0) << dirs.dump();

    EXPECT_NE(run("tree", {{"show_sizes", true}})["tree"].get<std::string>().find("big.bin (2.9 KB)"),
              std::string::npos);
}

TEST_F(FolderToolsTest, TreeStopsAtItsLimitAndSaysHowMuchIsLeft) {
    for (int i = 0; i < FolderTools::kTreeMaxEntries + 25; ++i) write("docs/n" + std::to_string(i) + ".txt", "");
    const json r = run("tree", json::object());
    EXPECT_TRUE(r["truncated"].get<bool>()) << r.dump().substr(0, 300);
    EXPECT_GT(r["not_shown"].get<int>(), 0);
    EXPECT_NE(r.value("note", "").find("subfolder"), std::string::npos);
    const std::string tree = r["tree"].get<std::string>();
    EXPECT_LE(std::count(tree.begin(), tree.end(), '\n'), FolderTools::kTreeMaxEntries + 1);
}

TEST_F(FolderToolsTest, AFolderLinkIsNamedButNeverEntered) {
    const fs::path outside = root_.parent_path() / (root_.filename().u8string() + "-outside");
    fs::create_directories(outside);
    std::ofstream(outside / "secret.txt") << "s";
#ifdef _WIN32
    // A junction needs no privilege, and not every toolchain reports it as a link.
    const std::string make =
        "cmd /c mklink /J \"" + (root_ / "link").string() + "\" \"" + outside.string() + "\" >nul";
    ASSERT_EQ(std::system(make.c_str()), 0);
#else
    fs::create_directory_symlink(outside, root_ / "link");
#endif
    const std::string tree = run("tree", json::object())["tree"].get<std::string>();
    const json info = run("file_info", json::object());
    fs::remove_all(outside);
    EXPECT_NE(tree.find("link/ (link, not entered)"), std::string::npos) << tree;
    EXPECT_EQ(tree.find("secret.txt"), std::string::npos) << tree;
    EXPECT_EQ(info["all_files"], 7) << "the linked folder's file is not counted: " << info.dump();
}

TEST_F(FolderToolsTest, FileInfoDescribesTextBinaryAndImages) {
    const json text = reg_.executeTool("file_info", {{"path", (root_ / "README.md").u8string()}});
    ASSERT_FALSE(text.contains("error")) << text.dump();
    EXPECT_EQ(text["kind"], "text");
    EXPECT_EQ(text["lines"], 3) << "a last line with no line break still counts";
    EXPECT_EQ(text["size"], 13);
    EXPECT_EQ(text["extension"], ".md");

    const json bin = reg_.executeTool("file_info", {{"path", (root_ / "big.bin").u8string()}});
    EXPECT_EQ(bin["kind"], "binary");
    EXPECT_FALSE(bin.contains("lines"));

    const unsigned char png[] = {0x89, 'P', 'N', 'G', 0x0D, 0x0A, 0x1A, 0x0A, 0, 0, 0, 13, 'I', 'H', 'D', 'R',
                                 0,    0,   2,   0x80, 0,   0,    1,    0xE0, 8, 2, 0, 0,  0};
    write("shot.png", std::string(reinterpret_cast<const char*>(png), sizeof png));
    const json image = reg_.executeTool("file_info", {{"path", (root_ / "shot.png").u8string()}});
    EXPECT_EQ(image["kind"], "image") << image.dump();
    EXPECT_EQ(image["image"]["width"], 640);
    EXPECT_EQ(image["image"]["height"], 480);

    const unsigned char jpeg[] = {0xFF, 0xD8, 0xFF, 0xE0, 0, 4, 'J', 'F', 0xFF, 0xC0, 0, 11, 8, 0, 100, 0, 200, 3};
    write("photo.jpg", std::string(reinterpret_cast<const char*>(jpeg), sizeof jpeg));
    const json photo = reg_.executeTool("file_info", {{"path", (root_ / "photo.jpg").u8string()}});
    EXPECT_EQ(photo["image"]["format"], "JPEG") << photo.dump();
    EXPECT_EQ(photo["image"]["width"], 200);
    EXPECT_EQ(photo["image"]["height"], 100);

    write("cut.jpg", std::string("\xFF\xD8\xFF", 3));
    EXPECT_FALSE(reg_.executeTool("file_info", {{"path", (root_ / "cut.jpg").u8string()}}).contains("image"))
        << "a cut-off picture reports no size";
}

TEST_F(FolderToolsTest, FileInfoAddsUpAFolder) {
    const json r = run("file_info", json::object());
    ASSERT_FALSE(r.contains("error")) << r.dump();
    EXPECT_EQ(r["type"], "folder");
    EXPECT_EQ(r["folders"], 3) << "docs, src and .git";
    EXPECT_EQ(r["files"], 3);
    EXPECT_EQ(r["all_files"], 7) << ".git is not walked";
    EXPECT_FALSE(r.contains("partial"));
    EXPECT_EQ(r["file_types"][0]["extension"], ".md");
    EXPECT_EQ(r["file_types"][0]["files"], 2);
}
