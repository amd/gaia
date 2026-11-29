// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <filesystem>
#include <fstream>
#include <random>
#include <string>
#include <vector>

#include "../agents/gaiacpp/document_extras.h"
#include "support/unique_temp.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

struct Folder {
    fs::path path;
    Folder() {
        std::mt19937_64 rng(std::random_device{}());
        path = fs::temp_directory_path() / testsupport::perProcess("gaia-doc-extras-" + std::to_string(rng()));
        fs::create_directories(path / "docs");
        path = fs::canonical(path);
    }
    ~Folder() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
    std::string put(const std::string& name, const std::string& text) const {
        const fs::path file = path / "docs" / name;
        fs::create_directories(file.parent_path());
        std::ofstream(file, std::ios::binary) << text;
        return file.u8string();
    }
};

struct Tools {
    DocumentIndex docs;
    ToolRegistry reg;
    std::vector<std::string> prompts;
    std::string blocked;      // a path prefix the agent may not use
    std::size_t words = 20000;
    bool stop = false;
    explicit Tools(const Folder& f) {
        DocumentExtrasHooks hooks;
        hooks.checkPath = [this](const std::string& p) {
            return !blocked.empty() && p.rfind(blocked, 0) == 0 ? std::string("Outside the folders this chat may use: ") + p : std::string();
        };
        hooks.ask = [this](const std::string& prompt, int) {
            prompts.push_back(prompt);
            return "SUMMARY " + std::to_string(prompts.size());
        };
        hooks.sectionWords = [this] { return words; };
        hooks.stopped = [this] { return stop; };
        hooks.cacheDir = [&f] { return (f.path / "cache").u8string(); };
        reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
        registerDocumentExtras(reg, docs, std::move(hooks));
    }
    json run(const char* tool, const json& args = json::object()) { return reg.executeTool(tool, args); }
};

std::string slurp(const std::string& path) {
    std::ifstream in(fs::u8path(path), std::ios::binary);
    return std::string(std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>());
}

}  // namespace

TEST(DocumentExtras, AFileIsNamedByItsPathItsTailOrPartOfItsName) {
    const std::map<std::string, std::size_t> files = {{"/w/docs/report.pdf", 3}, {"/w/docs/q3_report.pdf", 2}, {"/w/other/notes.md", 1}};
    EXPECT_EQ(matchIndexedFiles(files, "/w/docs/report.pdf"), std::vector<std::string>{"/w/docs/report.pdf"});
    // The plain name is the file of that name, not every file that contains it.
    EXPECT_EQ(matchIndexedFiles(files, "report.pdf"), std::vector<std::string>{"/w/docs/report.pdf"});
    EXPECT_EQ(matchIndexedFiles(files, "docs/q3_report.pdf"), std::vector<std::string>{"/w/docs/q3_report.pdf"});
    EXPECT_EQ(matchIndexedFiles(files, "NOTES"), std::vector<std::string>{"/w/other/notes.md"});
    EXPECT_EQ(matchIndexedFiles(files, "report").size(), 2u) << "two files hold the word: the caller must say which";
    EXPECT_TRUE(matchIndexedFiles(files, "budget.xlsx").empty());
    EXPECT_TRUE(matchIndexedFiles(files, "").empty());
}

TEST(DocumentExtras, SectionsBreakOnLinesAndNeverExceedTheLimit) {
    std::string text;
    for (int i = 0; i < 10; ++i) text += "one two three four five\n";
    const auto sections = splitIntoSections(text, 12);
    ASSERT_EQ(sections.size(), 5u);
    for (const auto& s : sections) EXPECT_EQ(s, "one two three four five\none two three four five\n");
    // A single line longer than the limit is cut between words.
    const auto cut = splitIntoSections("a b c d e f g", 3);
    ASSERT_EQ(cut.size(), 3u);
    EXPECT_EQ(cut[0], "a b c");
    EXPECT_EQ(cut[2], "g");
    EXPECT_TRUE(splitIntoSections("  \n\n", 5).empty());
    // Text with no spaces is still cut: by size, between characters.
    std::string unbroken;
    for (int i = 0; i < 300; ++i) unbroken += "\xE6\x97\xA5";  // 300 three-byte characters, one "word"
    const auto pieces = splitIntoSections(unbroken, 10);
    ASSERT_GT(pieces.size(), 5u);
    std::string joined;
    for (const auto& piece : pieces) {
        EXPECT_LE(piece.size(), 80u);
        EXPECT_EQ(piece.size() % 3, 0u) << "cut inside a character";
        joined += piece;
    }
    EXPECT_EQ(joined, unbroken);
}

// Notes on eighty sections don't fit one call either: they are read in sections too.
TEST(DocumentExtras, NotesTooLongForOneCallAreReducedAgain) {
    Folder f;
    std::string text;
    for (int i = 0; i < 400; ++i) text += "Line " + std::to_string(i) + " says alpha beta gamma delta epsilon zeta.\n";
    const std::string file = f.put("huge.md", text);
    Tools t(f);
    t.words = 60;
    // Each note is as long as a section, so one pass of notes can't be combined in one call.
    DocumentExtrasHooks hooks;
    std::size_t calls = 0, longest = 0;
    hooks.ask = [&](const std::string& prompt, int) {
        ++calls;
        longest = std::max(longest, prompt.size());
        return prompt.find("These are notes on each section") != std::string::npos
                   ? std::string("FINAL")
                   : std::string("note one two three four five six seven eight nine ten");
    };
    hooks.sectionWords = [] { return std::size_t{60}; };
    ToolRegistry reg;
    DocumentIndex docs;
    docs.indexFile(file);
    registerDocumentExtras(reg, docs, std::move(hooks));
    const json r = reg.executeTool("summarize_document", {{"file_path", file}});
    ASSERT_EQ(r["status"], "success") << r.dump();
    EXPECT_EQ(r["summary"], "FINAL");
    EXPECT_LT(longest, 3000u) << "a call was sent more than a section holds";
    EXPECT_GT(calls, r["sections_processed"].get<std::size_t>() + 1) << "the notes were reduced in a second pass";
}

TEST(DocumentExtras, AFolderIsIndexedAndTheStatusSaysWhatItHolds) {
    Folder f;
    f.put("a.md", "# Alpha\n\nThe launch is on the third of March.\n");
    f.put("b.txt", "Beta notes about the budget.\n");
    f.put(".hidden.md", "not a document the user means\n");
    f.put("deep/c.md", "Gamma is in a folder below.\n");
    Tools t(f);

    const json flat = t.run("index_directory", {{"directory_path", (f.path / "docs").u8string()}});
    ASSERT_EQ(flat["status"], "success") << flat.dump();
    EXPECT_EQ(flat["indexed_files"], 2) << flat.dump();
    EXPECT_GT(flat["total_chunks"].get<int>(), 0);

    const json deep = t.run("index_directory", {{"directory_path", (f.path / "docs").u8string()}, {"recursive", true}});
    EXPECT_EQ(deep["indexed_files"], 3) << deep.dump();

    const json status = t.run("rag_status");
    EXPECT_EQ(status["status"], "success");
    EXPECT_EQ(status["total_documents"], 3);
    EXPECT_EQ(status["document_types"][".md"], 2);
    EXPECT_EQ(status["document_types"][".txt"], 1);
    EXPECT_EQ(status["retrieval"], "keywords");
}

TEST(DocumentExtras, AFolderTheChatMayNotUseOrThatIsNotOneIsRefused) {
    Folder f;
    f.put("a.md", "Alpha.\n");
    Tools t(f);
    t.blocked = (f.path / "docs").u8string();
    const json denied = t.run("index_directory", {{"directory_path", (f.path / "docs").u8string()}});
    EXPECT_EQ(denied["status"], "error");
    EXPECT_NE(denied.value("error", "").find("Outside the folders"), std::string::npos) << denied.dump();
    t.blocked.clear();
    EXPECT_EQ(t.run("index_directory", {{"directory_path", (f.path / "nowhere").u8string()}})["status"], "error");
    EXPECT_EQ(t.run("index_directory")["status"], "error");
    const json empty = t.run("index_directory", {{"directory_path", (f.path / "cache").u8string()}});
    EXPECT_EQ(empty["status"], "error") << "a folder that isn't there";
}

TEST(DocumentExtras, AShortDocumentIsSummarizedInOneCallInTheStyleAsked) {
    Folder f;
    const std::string file = f.put("plan.md", "The plan has three steps. Budget is 40,000 dollars.\n");
    Tools t(f);
    t.docs.indexFile(file);

    const json r = t.run("summarize_document", {{"file_path", "plan.md"}, {"summary_type", "bullets"}});
    ASSERT_EQ(r["status"], "success") << r.dump();
    EXPECT_EQ(r["summary"], "SUMMARY 1");
    EXPECT_EQ(r["summary_type"], "bullets");
    EXPECT_EQ(r["sections_processed"], 1);
    EXPECT_EQ(r["file"], file);
    ASSERT_EQ(t.prompts.size(), 1u);
    EXPECT_NE(t.prompts[0].find("flat Markdown bullet list"), std::string::npos);
    EXPECT_NE(t.prompts[0].find("40,000 dollars"), std::string::npos) << "the document itself was not sent";
}

TEST(DocumentExtras, ALongDocumentIsReadInSectionsThenCombined) {
    Folder f;
    std::string text;
    for (int i = 0; i < 60; ++i) text += "Line " + std::to_string(i) + " says alpha beta gamma delta epsilon.\n";
    const std::string file = f.put("long.md", text);
    Tools t(f);
    t.words = 200;  // what one call can hold
    t.docs.indexFile(file);

    const json r = t.run("summarize_document", {{"file_path", file}});
    ASSERT_EQ(r["status"], "success") << r.dump();
    const std::size_t sections = r["sections_processed"].get<std::size_t>();
    EXPECT_GT(sections, 1u);
    ASSERT_EQ(t.prompts.size(), sections + 1) << "one call a section, then one to combine";
    EXPECT_NE(t.prompts.front().find("section 1 of " + std::to_string(sections)), std::string::npos);
    // The last call sees the notes, not the document.
    EXPECT_NE(t.prompts.back().find("SUMMARY 1"), std::string::npos);
    EXPECT_EQ(t.prompts.back().find("alpha beta gamma"), std::string::npos);
    EXPECT_EQ(r["summary"], "SUMMARY " + std::to_string(sections + 1));
}

TEST(DocumentExtras, ASummaryNamesWhatIsWrongInsteadOfGuessing) {
    Folder f;
    const std::string a = f.put("report.md", "First report.\n");
    const std::string b = f.put("old/report.md", "Second report.\n");
    Tools t(f);
    EXPECT_EQ(t.run("summarize_document", {{"file_path", "report.md"}})["status"], "error") << "nothing indexed yet";
    t.docs.indexFile(a);
    t.docs.indexFile(b);
    const json two = t.run("summarize_document", {{"file_path", "report.md"}});
    EXPECT_EQ(two["status"], "error");
    EXPECT_EQ(two["matches"].size(), 2u) << two.dump();
    const json style = t.run("summarize_document", {{"file_path", a}, {"summary_type", "haiku"}});
    EXPECT_NE(style.value("error", "").find("Valid types: brief, detailed, bullets"), std::string::npos);
    EXPECT_TRUE(t.prompts.empty()) << "no model call was owed";
}

TEST(DocumentExtras, AStopBetweenSectionsEndsTheSummary) {
    Folder f;
    std::string text;
    for (int i = 0; i < 60; ++i) text += "Line " + std::to_string(i) + " says alpha beta gamma delta epsilon.\n";
    const std::string file = f.put("long.md", text);
    Tools t(f);
    t.words = 200;
    t.docs.indexFile(file);
    t.stop = true;
    const json r = t.run("summarize_document", {{"file_path", file}});
    EXPECT_EQ(r["status"], "cancelled") << r.dump();
    EXPECT_TRUE(t.prompts.empty());
}

TEST(DocumentExtras, ADumpGoesToTheCacheOrWhereAskedAndNeverOverAFile) {
    Folder f;
    const std::string file = f.put("plan.md", "The plan has three steps.\n");
    Tools t(f);
    t.docs.indexFile(file);

    const json cached = t.run("dump_document", {{"file_name", "plan.md"}});
    ASSERT_EQ(cached["status"], "success") << cached.dump();
    EXPECT_EQ(fs::u8path(cached["output_path"].get<std::string>()).parent_path(), f.path / "cache");
    const std::string saved = slurp(cached["output_path"]);
    EXPECT_NE(saved.find("# Extracted Text from plan.md"), std::string::npos);
    EXPECT_NE(saved.find("The plan has three steps."), std::string::npos);

    const std::string out = (f.path / "docs" / "out" / "plan_text.md").u8string();
    ASSERT_EQ(t.run("dump_document", {{"file_name", file}, {"output_path", out}})["status"], "success");
    EXPECT_NE(slurp(out).find("three steps"), std::string::npos);
    const json again = t.run("dump_document", {{"file_name", file}, {"output_path", out}});
    EXPECT_EQ(again["status"], "error");
    EXPECT_NE(again.value("error", "").find("already exists"), std::string::npos);

    t.blocked = (f.path / "docs" / "secret").u8string();
    const json denied = t.run("dump_document", {{"file_name", file}, {"output_path", t.blocked + "/x.md"}});
    EXPECT_EQ(denied["status"], "error");
    EXPECT_FALSE(fs::exists(t.blocked + "/x.md"));
}

TEST(DocumentExtras, OnlyADumpToANamedPathNeedsApproval) {
    Folder f;
    Tools t(f);
    const ToolInfo& dump = t.reg.allTools().at("dump_document");
    EXPECT_EQ(dump.policy, ToolPolicy::CONFIRM);
    EXPECT_FALSE(dump.needsConfirm(json{{"file_name", "a.md"}})) << "GAIA's own cache needs no card";
    EXPECT_TRUE(dump.needsConfirm(json{{"file_name", "a.md"}, {"output_path", "/somewhere/a.md"}}));
    for (const char* name : {"rag_status", "index_directory", "summarize_document"}) {
        EXPECT_EQ(t.reg.allTools().at(name).policy, ToolPolicy::ALLOW) << name;
    }
}
