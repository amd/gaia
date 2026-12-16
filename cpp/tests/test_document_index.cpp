// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <gaia/chunking.h>
#include <gaia/document_index.h>
#include <gaia/tool_registry.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <limits>
#include <random>

using namespace gaia;
namespace fs = std::filesystem;

namespace {

struct TempDir {
    fs::path path;
    TempDir() {
        std::mt19937_64 rng(std::random_device{}());
        path = fs::temp_directory_path() / ("gaia-docidx-" + std::to_string(rng()));
        fs::create_directories(path);
    }
    ~TempDir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
    std::string write(const std::string& name, const std::string& text) const {
        std::ofstream(path / name) << text;
        return (path / name).string();
    }
};

// Deterministic stand-in embedder: letter-frequency vectors.
std::vector<std::vector<float>> letterEmbed(const std::vector<std::string>& texts) {
    std::vector<std::vector<float>> out;
    for (const auto& t : texts) {
        std::vector<float> v(26, 0.f);
        for (unsigned char c : t) {
            if (std::isalpha(c)) v[std::tolower(c) - 'a'] += 1.f;
        }
        v[0] += 0.001f;  // never all-zero
        out.push_back(std::move(v));
    }
    return out;
}

#ifndef _WIN32
// Runs with a PATH that holds no pdftotext, as on a PC where poppler was never installed.
struct NoPdftotextOnPath {
    std::string saved = std::getenv("PATH") ? std::getenv("PATH") : "";
    NoPdftotextOnPath() { setenv("PATH", "/nonexistent-gaia-test", 1); }
    ~NoPdftotextOnPath() { setenv("PATH", saved.c_str(), 1); }
};
#endif

const fs::path kNorthwind =
    fs::path(GAIA_REPO_FIXTURES_DIR) / "gaia" / "tiers_documents" / "northwind_annual_report.pdf";

}  // namespace

TEST(DocumentIndexTest, KeywordRetrievalFindsTheRightFile) {
    TempDir d;
    d.write("lease.txt", "The tenant pays rent of $2,400 per month. The lease term is 24 months.");
    d.write("recipe.md", "# Bread\nMix flour, water and yeast. Bake at 230 C for 35 minutes.");
    DocumentIndex idx;
    EXPECT_FALSE(idx.usesEmbeddings());
    idx.indexFile((d.path / "lease.txt").string());
    idx.indexFile((d.path / "recipe.md").string());
    auto hits = idx.query("how much is the monthly rent", 3);
    ASSERT_FALSE(hits.empty());
    EXPECT_NE(hits[0].chunk.file.find("lease.txt"), std::string::npos);
    EXPECT_EQ(hits[0].chunk.page, 0);
    EXPECT_TRUE(idx.query("zebra quantum", 3).empty()) << "no term overlap, no hits";
}

// S-DOC-12: the 2023 row of a long bond-yield table, asked for by the column
// names typed in ASCII, while the page spells them with an en dash and a curly quote.
TEST(DocumentIndexTest, ATableRowIsFoundByItsColumnNames) {
    TempDir d;
    std::string table = "Table B–42. Bond yields and interest rates, 1953–2023\n"
                        "Corporate bonds (Moody’s)\nYear 3-month 10-year Aaa Baa Prime\n";
    for (int year = 1953; year <= 2023; ++year) {
        table += std::to_string(year) + (year == 2023 ? " 5.08 3.96 4.81 5.86 8.20 5.03 4.31 6.81\n"
                                                      : " 1.93 2.85 3.20 3.74 2.72 3.17 1.99 2.47\n");
    }
    d.write("erp.txt", table);
    for (int i = 0; i < 6; ++i) {
        d.write("prose" + std::to_string(i) + ".txt",
                "In 2023 corporate bond yields rose. Moody's spreads between Baa and Aaa issuers are "
                "discussed in chapter " + std::to_string(i) + " of the report.");
    }
    DocumentIndex idx;
    idx.indexDirectory(d.path.string());
    const auto hits = idx.query("Table B-42 Moody's Baa Aaa corporate bond yields 2023", 5);
    const auto row = std::find_if(hits.begin(), hits.end(), [](const DocumentHit& h) {
        return h.chunk.text.find("2023 5.08 3.96 4.81 5.86") != std::string::npos;
    });
    ASSERT_NE(row, hits.end()) << "the 2023 row is not in the top 5";
    EXPECT_EQ(row->chunk.text.rfind("Table B–42.", 0), 0u) << "the row's chunk carries its column names";
    EXPECT_LE(row->chunk.text.size(), 3000u);
}

TEST(DocumentIndexTest, APdfsUnreadableGlyphRunsBecomeOneSpace) {
    EXPECT_EQ(DocumentIndex::tidyPdfText("2023 \b��� 5.08\b�� 5.08\nnext\f"),
              "2023 5.08 5.08\nnext\f");
}

TEST(DocumentIndexTest, ReindexReplacesAFilesChunks) {
    TempDir d;
    const std::string f = d.write("notes.txt", "alpha beta gamma");
    DocumentIndex idx(letterEmbed, "letters");
    idx.indexFile(f);
    d.write("notes.txt", "delta epsilon");
    idx.indexFile(f);
    EXPECT_EQ(idx.files().size(), 1u);
    EXPECT_TRUE(idx.query("alpha", 5).empty() ||
                idx.query("alpha", 5)[0].chunk.text.find("alpha") == std::string::npos);
    auto hits = idx.query("epsilon", 5);
    ASSERT_FALSE(hits.empty());
    EXPECT_NE(hits[0].chunk.text.find("epsilon"), std::string::npos);
}

// A directory run asks shouldStop before each file: stopped at once, nothing is indexed; stopped
// after two files, those two stay; never stopped, or with no check, everything is indexed.
TEST(DocumentIndexTest, ADirectoryRunStopsWhenAsked) {
    TempDir d;
    for (int i = 0; i < 5; ++i) d.write("f" + std::to_string(i) + ".txt", "word" + std::to_string(i) + " shared");
    {
        DocumentIndex idx;
        DirectoryIndexReport r;
        r.filesAttempted = 99;  // a stale report is reset, not added to
        EXPECT_EQ(idx.indexDirectory(d.path.string(), nullptr, [] { return true; }, &r), 0u);
        EXPECT_TRUE(r.stopped);
        EXPECT_EQ(r.filesFound, 5u);
        EXPECT_EQ(r.filesAttempted, 0u);
        EXPECT_TRUE(idx.files().empty());
    }
    {
        DocumentIndex idx;
        DirectoryIndexReport r;
        int asked = 0;
        EXPECT_EQ(idx.indexDirectory(d.path.string(), nullptr, [&asked] { return ++asked > 2; }, &r), 2u);
        EXPECT_TRUE(r.stopped);
        EXPECT_EQ(r.filesAttempted, 2u);
        EXPECT_EQ(idx.files().size(), 2u) << "what was indexed before the stop stays";
    }
    {
        DocumentIndex idx;
        DirectoryIndexReport r;
        EXPECT_EQ(idx.indexDirectory(d.path.string(), nullptr, [] { return false; }, &r), 5u);
        EXPECT_FALSE(r.stopped);
        EXPECT_EQ(r.filesAttempted, 5u);
        EXPECT_EQ(idx.files().size(), 5u);
    }
    {
        DocumentIndex idx;
        EXPECT_EQ(idx.indexDirectory(d.path.string()), 5u) << "no check: unbounded, as before";
    }
}

// Removing a file that was never indexed, or was already removed, changes nothing; the files
// indexed around it keep their chunks and vectors.
TEST(DocumentIndexTest, RemovingAFileNotIndexedLeavesTheIndexIntact) {
    TempDir d;
    const std::string a = d.write("a.txt", "alpha apple");
    const std::string b = d.write("b.txt", "bravo banana");
    const std::string c = d.write("c.txt", "charlie cherry");
    DocumentIndex idx(letterEmbed, "letters");
    idx.indexFile(a);
    idx.indexFile(b);
    idx.removeFile(c);
    EXPECT_EQ(idx.files().size(), 2u);
    idx.removeFile(b);
    EXPECT_EQ(idx.files().size(), 1u);
    idx.removeFile(b);
    EXPECT_EQ(idx.files().size(), 1u) << "a second removal finds nothing to remove";
    idx.indexFile(b);
    idx.indexFile(c);
    idx.removeFile(a);
    const auto files = idx.files();
    EXPECT_EQ(files.size(), 2u);
    const auto hits = idx.query("cherry", 3);
    ASSERT_FALSE(hits.empty());
    EXPECT_NE(hits[0].chunk.text.find("cherry"), std::string::npos);
    idx.clear();
    idx.indexFile(a);
    EXPECT_EQ(idx.files().size(), 1u) << "clear forgets every file";
}

TEST(DocumentIndexTest, ABadEmbeddingLeavesThePreviousIndexIntact) {
    TempDir d;
    const std::string f = d.write("notes.txt", "alpha beta gamma");
    std::atomic<bool> broken{false};
    DocumentIndex idx(
        [&broken](const std::vector<std::string>& t) {
            auto out = letterEmbed(t);
            if (broken) out[0][0] = std::numeric_limits<float>::quiet_NaN();
            return out;
        },
        "letters");
    idx.indexFile(f);
    d.write("notes.txt", "delta epsilon");
    broken = true;
    EXPECT_THROW(idx.indexFile(f), std::runtime_error);
    broken = false;
    EXPECT_EQ(idx.files().size(), 1u);
    auto hits = idx.query("alpha", 5);
    ASSERT_FALSE(hits.empty());
    EXPECT_NE(hits[0].chunk.text.find("alpha"), std::string::npos);
}

TEST(DocumentIndexTest, FolderToolSkipsDependencyAndIgnoredFolders) {
    TempDir d;
    d.write("policy.txt", "Remote work requires manager approval.");
    d.write(".gitignore", "private/");
    fs::create_directories(d.path / "node_modules");
    fs::create_directories(d.path / "private");
    d.write("node_modules/dep.txt", "A vendored dependency readme.");
    d.write("private/secret.txt", "Something the user chose to ignore.");
    DocumentIndex idx;
    ToolRegistry reg;
    idx.registerTools(reg, nullptr);
    json indexed = reg.executeTool("index_document", json{{"path", d.path.string()}});
    ASSERT_EQ(indexed["status"], "success") << indexed.dump();
    ASSERT_EQ(indexed["indexed"].size(), 1u) << indexed.dump();
    EXPECT_NE(indexed["indexed"][0]["file"].get<std::string>().find("policy.txt"),
              std::string::npos);
}

TEST(DocumentIndexTest, FolderToolSaysWhatItSkippedAndFailsWhenThatIsEverything) {
    TempDir d;
    d.write(".gitignore", "drafts/\nsecret.txt\n");
    fs::create_directories(d.path / "build");
    fs::create_directories(d.path / "drafts");
    d.write("build/notes.txt", "Quarterly notes kept in a folder named build.");
    d.write("drafts/a.txt", "An ignored draft.");
    d.write("drafts/b.md", "Another ignored draft.");
    d.write("secret.txt", "An ignored file.");
    d.write("big.txt", std::string((1u << 20) + 1, 'a'));
    DocumentIndex idx;
    ToolRegistry reg;
    idx.registerTools(reg, nullptr);

    json none = reg.executeTool("index_document", json{{"path", d.path.string()}});
    ASSERT_EQ(none["status"], "error") << none.dump();
    EXPECT_EQ(none["skipped_files"], 5) << none.dump();
    EXPECT_EQ(none["skipped"]["ignored_by_gitignore"], 3) << none.dump();
    EXPECT_EQ(none["skipped"]["in_skipped_folder"], 1) << none.dump();
    EXPECT_EQ(none["skipped"]["too_large"], 1) << none.dump();
    const std::string error = none["error"].get<std::string>();
    for (const char* reason : {"3 ignored by .gitignore", "1 in a skipped folder (build)", "1 too large"}) {
        EXPECT_NE(error.find(reason), std::string::npos) << error;
    }

    d.write("policy.txt", "Remote work requires manager approval.");
    json some = reg.executeTool("index_document", json{{"path", d.path.string()}});
    ASSERT_EQ(some["status"], "success") << some.dump();
    EXPECT_EQ(some["indexed"].size(), 1u) << some.dump();
    EXPECT_EQ(some["skipped_files"], 5) << some.dump();
    EXPECT_FALSE(some.contains("error")) << some.dump();

    json byPath = reg.executeTool("index_document", json{{"path", (d.path / "build" / "notes.txt").string()}});
    EXPECT_EQ(byPath["status"], "success") << byPath.dump();
}

TEST(DocumentIndexTest, HybridUsesTheEmbedderForQueriesToo) {
    TempDir d;
    d.write("a.txt", "zzzz zzzz zzzz");
    d.write("b.txt", "aaaa aaaa aaaa");
    std::atomic<int> calls{0};
    DocumentIndex idx(
        [&calls](const std::vector<std::string>& t) {
            ++calls;
            return letterEmbed(t);
        },
        "letters");
    idx.indexFile((d.path / "a.txt").string());
    idx.indexFile((d.path / "b.txt").string());
    auto hits = idx.query("zz", 1);  // no keyword overlap with "zzzz"; vectors find it
    ASSERT_EQ(hits.size(), 1u);
    EXPECT_NE(hits[0].chunk.file.find("a.txt"), std::string::npos);
    EXPECT_EQ(calls.load(), 3);
}

TEST(DocumentIndexTest, PdfChunksCarryPageNumbers) {
    ASSERT_TRUE(fs::exists(kNorthwind)) << kNorthwind;
    DocumentIndex idx;
    EXPECT_GT(idx.indexFile(kNorthwind.string()), 50u);
    auto hits = idx.query("Reservoir B usable storage capacity", 3);
    ASSERT_FALSE(hits.empty());
    EXPECT_EQ(hits[0].chunk.page, 7);
    EXPECT_NE(hits[0].chunk.text.find("18.4"), std::string::npos);
}

#ifndef _WIN32
// A clean PC: no pdftotext. A Mac reads the PDF with its own reader, other PCs with GAIA's.
TEST(DocumentIndexTest, APdfIsReadWithoutPdftotext) {
    ASSERT_TRUE(fs::exists(kNorthwind)) << kNorthwind;
    NoPdftotextOnPath path;
    const auto pages = DocumentIndex::extractPages(kNorthwind.string());
    ASSERT_GE(pages.size(), 7u);
    const auto seven = std::find_if(pages.begin(), pages.end(), [](const auto& p) { return p.first == 7; });
    ASSERT_NE(seven, pages.end());
    EXPECT_NE(seven->second.find("18.4"), std::string::npos) << seven->second.substr(0, 400);
    TempDir d;
    try {
        DocumentIndex::extractPages(d.write("broken.pdf", "not a pdf"));
        FAIL() << "a broken PDF was read";
    } catch (const MissingDocumentReader&) {
        FAIL() << "no extra program is needed";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("Can't read PDF"), std::string::npos) << e.what();
    }
    DocumentIndex idx;
    ToolRegistry registry;
    idx.registerTools(registry);
    const json r = registry.executeTool("index_document", {{"path", kNorthwind.string()}});
    EXPECT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_FALSE(r.contains("failed")) << r.dump();
}
#endif

TEST(DocumentIndexTest, AMissingPdfReaderSaysWhatToInstallOrUseInstead) {
    const MissingDocumentReader missing("C:/docs/report.pdf", "pdftotext");
    const std::string user = MissingDocumentReader::remedy("report.pdf", "pdftotext");
    for (const char* part : {"report.pdf", "pdftotext", "not installed", "poppler", "Full-featured", "Agent & model",
                             "--agent-program gaiapy"}) {
        EXPECT_NE(user.find(part), std::string::npos) << part << " in: " << user;
    }
    EXPECT_EQ(user.find("Tell the user"), std::string::npos);
    EXPECT_NE(std::string(missing.what()).find("Tell the user"), std::string::npos) << "the model must not improvise";
}

TEST(DocumentIndexTest, UnreadableFilesFailLoudly) {
    TempDir d;
    EXPECT_THROW(DocumentIndex::extractPages((d.path / "missing.pdf").string()), std::runtime_error);
    const std::string fake = d.write("fake.docx", "not a zip");
    EXPECT_THROW(DocumentIndex::extractPages(fake), std::runtime_error);
}

TEST(DocumentIndexTest, ToolsIndexFolderQueryAndRespectPathCheck) {
    TempDir d;
    d.write("policy.txt", "Remote work requires manager approval and a signed agreement.");
    d.write("binary.bin", std::string("\0\1\2", 3));
    DocumentIndex idx;
    ToolRegistry reg;
    idx.registerTools(reg, [&d](const std::string& p) {
        return p.find(d.path.string()) == 0 ? "" : std::string("Refused: outside");
    });

    json none = reg.executeTool("query_documents", json{{"query", "remote work"}});
    EXPECT_EQ(none["status"], "error");
    EXPECT_EQ(none["error"], "No documents are attached to this chat.") << "the step row shows this";
    const std::string note = none["note"].get<std::string>();
    EXPECT_EQ(note.find("Call index_document"), std::string::npos) << "a removed document must not be re-indexed";
    EXPECT_NE(note.find("isn't attached"), std::string::npos) << note;

    json refused = reg.executeTool("index_document", json{{"path", "/etc"}});
    EXPECT_EQ(refused["status"], "error");

    json indexed = reg.executeTool("index_document", json{{"path", d.path.string()}});
    EXPECT_EQ(indexed["status"], "success") << indexed.dump();
    EXPECT_EQ(indexed["indexed"].size(), 1u) << "only supported files are indexed";
    EXPECT_NE(indexed["retrieval"].get<std::string>().find("keyword only"), std::string::npos);

    json q = reg.executeTool("query_documents", json{{"query", "who approves remote work"}});
    ASSERT_EQ(q["status"], "success");
    ASSERT_FALSE(q["results"].empty());
    EXPECT_NE(q["results"][0]["text"].get<std::string>().find("manager approval"), std::string::npos);
}

TEST(DocumentIndexTest, AFolderIndexSkipsALinkThatLeadsOut) {
    TempDir inside, outside;
    inside.write("policy.txt", "Remote work requires manager approval.");
    const std::string secret = outside.write("credentials.txt", "aws_secret_access_key = abc");
    std::error_code ec;
    std::filesystem::create_symlink(secret, inside.path / "notes.txt", ec);
    if (ec) GTEST_SKIP() << "can't create a symlink here: " << ec.message();
    DocumentIndex idx;
    ToolRegistry reg;
    idx.registerTools(reg, [&inside](const std::string& p) {
        return p.find(inside.path.string()) == 0 ? "" : std::string("Refused: outside");
    });
    json indexed = reg.executeTool("index_document", json{{"path", inside.path.string()}});
    ASSERT_EQ(indexed["status"], "success") << indexed.dump();
    ASSERT_EQ(indexed["indexed"].size(), 1u) << indexed.dump();
    EXPECT_NE(indexed["indexed"][0]["file"].get<std::string>().find("policy.txt"), std::string::npos);
}

// A folder link needs no privilege (a junction on Windows), so this one never skips.
TEST(DocumentIndexTest, AFolderIndexDoesNotWalkIntoAFolderLink) {
    TempDir inside, outside;
    inside.write("policy.txt", "Remote work requires manager approval.");
    outside.write("credentials.txt", "aws_secret_access_key = abc");
    fs::create_directories(outside.path / "deeper");
    std::ofstream(outside.path / "deeper" / "more.txt") << "token = xyz";
    const fs::path link = inside.path / "linked";
#ifdef _WIN32
    const std::string make = "cmd /c mklink /J \"" + link.string() + "\" \"" + outside.path.string() + "\" >nul 2>&1";
    ASSERT_EQ(std::system(make.c_str()), 0) << make;
#else
    std::error_code made;
    fs::create_directory_symlink(outside.path, link, made);
    ASSERT_FALSE(made) << made.message();
#endif
    // A link to a folder inside is not walked either: it could loop back on itself.
    fs::create_directories(inside.path / "sub");
    inside.write("sub/notes.txt", "Approvals are logged weekly.");
    const fs::path loop = inside.path / "sub" / "circular";
#ifdef _WIN32
    const std::string makeLoop = "cmd /c mklink /J \"" + loop.string() + "\" \"" + inside.path.string() + "\" >nul 2>&1";
    ASSERT_EQ(std::system(makeLoop.c_str()), 0) << makeLoop;
#else
    fs::create_directory_symlink(inside.path, loop, made);
    ASSERT_FALSE(made) << made.message();
#endif
    DocumentIndex idx;
    ToolRegistry reg;
    // A checker that reads only the spelling, so the walk alone must keep out of the link.
    idx.registerTools(reg, [&inside](const std::string& p) {
        return p.find(inside.path.string()) == 0 ? "" : std::string("Refused: outside");
    });
    json indexed = reg.executeTool("index_document", json{{"path", inside.path.string()}});
    ASSERT_EQ(indexed["status"], "success") << indexed.dump();
    EXPECT_EQ(indexed["indexed"].size(), 2u) << indexed.dump();
    EXPECT_EQ(indexed.dump().find("credentials.txt"), std::string::npos) << indexed.dump();
    EXPECT_EQ(indexed.dump().find("more.txt"), std::string::npos) << indexed.dump();
    EXPECT_EQ(indexed.dump().find("circular"), std::string::npos) << indexed.dump();
    // The links first, so cleaning up cannot reach through them.
    std::error_code ec;
    fs::remove(link, ec);
    fs::remove(loop, ec);
}

namespace {

// A minimal .docx: one stored zip entry, word/document.xml, with two paragraphs.
std::string minimalDocx() {
    static const char* const kDocxHex =
        "504b03041400000000000000215cee71b67b050100000501000011000000776f72642f646f63756d656e742e786d6c3c3f78"
        "6d6c2076657273696f6e3d22312e30223f3e3c773a646f63756d656e7420786d6c6e733a773d22687474703a2f2f73636865"
        "6d61732e6f70656e786d6c666f726d6174732e6f72672f776f726470726f63657373696e676d6c2f323030362f6d61696e22"
        "3e3c773a626f64793e3c773a703e3c773a723e3c773a743e54686520616772656564206275646765742069732034382c3235"
        "30206575726f732e3c2f773a743e3c2f773a723e3c2f773a703e3c773a703e3c773a723e3c773a743e546865206f776e6572"
        "206973204d61726974204f6b73616e656e2e3c2f773a743e3c2f773a723e3c2f773a703e3c2f773a626f64793e3c2f773a64"
        "6f63756d656e743e504b010214001400000000000000215cee71b67b05010000050100001100000000000000000000008001"
        "00000000776f72642f646f63756d656e742e786d6c504b050600000000010001003f000000340100000000";
    std::string bytes;
    for (size_t i = 0; kDocxHex[i] != '\0' && kDocxHex[i + 1] != '\0'; i += 2) {
        bytes.push_back(static_cast<char>(std::stoi(std::string(kDocxHex + i, 2), nullptr, 16)));
    }
    return bytes;
}

void expectDocxIsRead(const fs::path& docx) {
    const std::string bytes = minimalDocx();
    std::ofstream(docx, std::ios::binary).write(bytes.data(), static_cast<std::streamsize>(bytes.size()));

    std::string text;
    try {
        for (const auto& page : DocumentIndex::extractPages(docx.string())) text += page.second + "\n";
    } catch (const std::runtime_error& e) {
        if (std::string(e.what()).find("is not installed") != std::string::npos) {
            GTEST_SKIP() << "no zip reader on this machine: " << e.what();
        }
        FAIL() << e.what();
    }
    EXPECT_NE(text.find("The agreed budget is 48,250 euros."), std::string::npos) << text;
    EXPECT_NE(text.find("The owner is Marit Oksanen."), std::string::npos) << text;
}

std::uint32_t zipCrc32(const std::string& data) {
    std::uint32_t crc = 0xFFFFFFFFu;
    for (unsigned char b : data) {
        crc ^= b;
        for (int i = 0; i < 8; ++i) crc = (crc & 1u) ? (crc >> 1) ^ 0xEDB88320u : (crc >> 1);
    }
    return ~crc;
}

std::string buildStoredZip(const std::vector<std::pair<std::string, std::string>>& entries) {
    auto put16 = [](std::string& out, std::uint16_t v) {
        out.push_back(static_cast<char>(v & 0xFFu));
        out.push_back(static_cast<char>((v >> 8) & 0xFFu));
    };
    auto put32 = [](std::string& out, std::uint32_t v) {
        for (int i = 0; i < 4; ++i) out.push_back(static_cast<char>((v >> (i * 8)) & 0xFFu));
    };

    std::string body;
    std::string central;
    for (const auto& [name, data] : entries) {
        const std::uint32_t offset = static_cast<std::uint32_t>(body.size());
        const std::uint32_t crc = zipCrc32(data);
        const std::uint32_t size = static_cast<std::uint32_t>(data.size());
        const std::uint16_t nameLen = static_cast<std::uint16_t>(name.size());

        put32(body, 0x04034B50u);
        put16(body, 20);
        put16(body, 0);
        put16(body, 0);
        put16(body, 0);
        put16(body, 0x5C21);
        put32(body, crc);
        put32(body, size);
        put32(body, size);
        put16(body, nameLen);
        put16(body, 0);
        body += name;
        body += data;

        put32(central, 0x02014B50u);
        put16(central, 20);
        put16(central, 20);
        put16(central, 0);
        put16(central, 0);
        put16(central, 0);
        put16(central, 0x5C21);
        put32(central, crc);
        put32(central, size);
        put32(central, size);
        put16(central, nameLen);
        put16(central, 0);
        put16(central, 0);
        put16(central, 0);
        put16(central, 0);
        put32(central, 0);
        put32(central, offset);
        central += name;
    }

    const std::uint32_t cdOffset = static_cast<std::uint32_t>(body.size());
    const std::uint32_t cdSize = static_cast<std::uint32_t>(central.size());
    const std::uint16_t count = static_cast<std::uint16_t>(entries.size());

    std::string eocd;
    put32(eocd, 0x06054B50u);
    put16(eocd, 0);
    put16(eocd, 0);
    put16(eocd, count);
    put16(eocd, count);
    put32(eocd, cdSize);
    put32(eocd, cdOffset);
    put16(eocd, 0);

    return body + central + eocd;
}

std::string writeBinary(const fs::path& file, const std::string& bytes) {
    std::ofstream(file, std::ios::binary).write(bytes.data(), static_cast<std::streamsize>(bytes.size()));
    return file.string();
}

}  // namespace

TEST(DocumentIndexTest, AWordFileInAFolderWithASpaceIsRead) {
    TempDir d;
    fs::create_directories(d.path / "my docs");
    expectDocxIsRead(d.path / "my docs" / "halden note.docx");
}

TEST(DocumentIndexTest, AWordFileWithPercentSignsInItsNameIsRead) {
    // cmd.exe would expand %PATH% in the name if it reached the command line.
    TempDir d;
    expectDocxIsRead(d.path / "budget %PATH% 100%.docx");
}

TEST(DocumentIndexTest, XlsxExtractsMultipleSheetsSharedAndInlineStringsNumbersAndEntities) {
    TempDir d;
    const std::string workbook =
        R"(<?xml version="1.0" encoding="UTF-8"?>)"
        R"(<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" )"
        R"(xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">)"
        R"(<sheets>)"
        R"(<sheet name="Budget &amp; Plan" sheetId="1" r:id="rId1"/>)"
        R"(<sheet name="Q4 Breakdown" sheetId="2" r:id="rId2"/>)"
        R"(</sheets></workbook>)";
    const std::string rels =
        R"(<?xml version="1.0" encoding="UTF-8"?>)"
        R"(<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">)"
        R"(<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>)"
        R"(<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="/xl/worksheets/sheet2.xml"/>)"
        R"(</Relationships>)";
    const std::string sharedStrings =
        R"(<?xml version="1.0" encoding="UTF-8"?>)"
        R"(<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">)"
        R"(<si><t>Department</t></si>)"
        R"(<si><t>Allocated</t></si>)"
        R"(<si><t>Approved</t></si>)"
        R"(<si><t>Notes</t></si>)"
        R"(<si><r><t>R&amp;D </t></r><r><t>Core&#x2019;s Team</t></r><rPh sb="0" eb="1"><t>IGNORE_PHONETIC</t></rPh></si>)"
        R"(<si><t>Metric</t></si>)"
        R"(<si><t>Value</t></si>)"
        R"(<si><t>Target Margin</t></si>)"
        R"(</sst>)";
    const std::string sheet1 =
        R"(<?xml version="1.0" encoding="UTF-8"?>)"
        R"(<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>)"
        R"(<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1" t="s"><v>2</v></c><c r="D1" t="s"><v>3</v></c></row>)"
        R"(<row r="2"><c r="A2" t="s"><v>4</v></c><c r="B2"><f>100000+48250</f><v>148250</v></c><c r="C2" t="b"><v>1</v></c><c r="D2" t="inlineStr"><is><t>Cap &lt; 150k</t></is></c></row>)"
        R"(<row r="3"><c r="A3" t="str"><v>Marketing</v></c><c r="B3"><v>62400</v></c><c r="C3" t="b"><v>0</v></c></row>)"
        R"(</sheetData></worksheet>)";
    const std::string sheet2 =
        R"(<?xml version="1.0" encoding="UTF-8"?>)"
        R"(<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>)"
        R"(<row r="1"><c r="A1" t="s"><v>5</v></c><c r="B1" t="s"><v>6</v></c></row>)"
        R"(<row r="2"><c r="A2" t="s"><v>7</v></c><c r="B2"><v>38.5</v></c></row>)"
        R"(</sheetData></worksheet>)";

    const std::string xlsx = writeBinary(
        d.path / "budget_sheet.xlsx",
        buildStoredZip({{"xl/workbook.xml", workbook},
                        {"xl/_rels/workbook.xml.rels", rels},
                        {"xl/sharedStrings.xml", sharedStrings},
                        {"xl/worksheets/sheet1.xml", sheet1},
                        {"xl/worksheets/sheet2.xml", sheet2}}));

    std::vector<std::pair<int, std::string>> pages;
    try {
        pages = DocumentIndex::extractPages(xlsx);
    } catch (const std::runtime_error& e) {
        if (std::string(e.what()).find("is not installed") != std::string::npos) {
            GTEST_SKIP() << "no zip reader on this machine: " << e.what();
        }
        FAIL() << e.what();
    }
    ASSERT_EQ(pages.size(), 2u);
    EXPECT_EQ(pages[0].first, 0);
    EXPECT_NE(pages[0].second.find("Sheet: Budget & Plan"), std::string::npos) << pages[0].second;
    EXPECT_NE(pages[0].second.find("R&D Core\xE2\x80\x99s Team"), std::string::npos) << pages[0].second;
    EXPECT_EQ(pages[0].second.find("IGNORE_PHONETIC"), std::string::npos) << pages[0].second;
    EXPECT_NE(pages[0].second.find("148250"), std::string::npos) << pages[0].second;
    EXPECT_NE(pages[0].second.find("TRUE"), std::string::npos) << pages[0].second;
    EXPECT_NE(pages[0].second.find("FALSE"), std::string::npos) << pages[0].second;
    EXPECT_NE(pages[0].second.find("Cap < 150k"), std::string::npos) << pages[0].second;
    EXPECT_NE(pages[0].second.find("Marketing"), std::string::npos) << pages[0].second;
    EXPECT_NE(pages[1].second.find("Sheet: Q4 Breakdown"), std::string::npos) << pages[1].second;
    EXPECT_NE(pages[1].second.find("Target Margin"), std::string::npos) << pages[1].second;
    EXPECT_NE(pages[1].second.find("38.5"), std::string::npos) << pages[1].second;

    DocumentIndex idx;
    EXPECT_GE(idx.indexFile(xlsx), 2u);
    auto hits = idx.query("Target Margin Q4 Breakdown", 3);
    ASSERT_FALSE(hits.empty());
    EXPECT_NE(hits[0].chunk.text.find("38.5"), std::string::npos) << hits[0].chunk.text;
}

TEST(DocumentIndexTest, XlsxFallsBackToNumericWorksheetOrderWithoutWorkbookXml) {
    TempDir d;
    const std::string s10 =
        R"(<?xml version="1.0"?><worksheet><sheetData><row><c t="inlineStr"><is><t>TenthSheetMarker</t></is></c></row></sheetData></worksheet>)";
    const std::string s2 =
        R"(<?xml version="1.0"?><worksheet><sheetData><row><c t="inlineStr"><is><t>SecondSheetMarker</t></is></c></row></sheetData></worksheet>)";
    const std::string xlsx = writeBinary(
        d.path / "minimal.xlsx",
        buildStoredZip({{"xl/worksheets/sheet10.xml", s10}, {"xl/worksheets/sheet2.xml", s2}}));

    const auto pages = DocumentIndex::extractPages(xlsx);
    ASSERT_EQ(pages.size(), 2u);
    EXPECT_NE(pages[0].second.find("SecondSheetMarker"), std::string::npos) << pages[0].second;
    EXPECT_NE(pages[1].second.find("TenthSheetMarker"), std::string::npos) << pages[1].second;
}

TEST(DocumentIndexTest, PptxExtractsSlidesInNumericOrderWithNotesAndTables) {
    TempDir d;
    std::vector<std::pair<std::string, std::string>> entries;
    // Insert slide10 before slide2 to verify numeric slide sorting, not lexicographical.
    for (int n : {10, 9, 8, 7, 6, 5, 4, 3, 2, 1}) {
        std::string xml =
            R"(<?xml version="1.0" encoding="UTF-8"?>)"
            R"(<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" )"
            R"(xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"><p:cSld><p:spTree>)"
            R"(<p:sp><p:txBody><a:p><a:r><a:t>Milestone &amp; Goal #)" +
            std::to_string(n) + R"(</a:t></a:r></a:p></p:txBody></p:sp>)";
        if (n == 3) {
            xml += R"(<p:graphicFrame><a:graphic><a:graphicData><a:tbl>)"
                   R"(<a:tr><a:tc><a:txBody><a:p><a:r><a:t>Region</a:t></a:r></a:p></a:txBody></a:tc>)"
                   R"(<a:tc><a:txBody><a:p><a:r><a:t>ARR</a:t></a:r></a:p></a:txBody></a:tc></a:tr>)"
                   R"(<a:tr><a:tc><a:txBody><a:p><a:r><a:t>EMEA</a:t></a:r></a:p></a:txBody></a:tc>)"
                   R"(<a:tc><a:txBody><a:p><a:r><a:t>$4.2M</a:t></a:r></a:p></a:txBody></a:tc></a:tr>)"
                   R"(</a:tbl></a:graphicData></a:graphic></p:graphicFrame>)";
        }
        xml += R"(</p:spTree></p:cSld></p:sld>)";
        entries.emplace_back("ppt/slides/slide" + std::to_string(n) + ".xml", xml);
    }
    entries.emplace_back(
        "ppt/slides/_rels/slide2.xml.rels",
        R"(<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">)"
        R"(<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" Target="../notesSlides/notesSlide2.xml"/>)"
        R"(</Relationships>)");
    entries.emplace_back(
        "ppt/notesSlides/notesSlide2.xml",
        R"(<?xml version="1.0"?><p:notes xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">)"
        R"(<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Remind investors about Q3 runway.</a:t></a:r></a:p></p:txBody></p:sp>)"
        R"(<p:sp><p:txBody><a:p><a:fld type="slidenum"><a:t>2</a:t></a:fld></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:notes>)");
    // Slide 4 has a notes slide containing only the slide number placeholder — must not add empty notes.
    entries.emplace_back(
        "ppt/notesSlides/notesSlide4.xml",
        R"(<?xml version="1.0"?><p:notes xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">)"
        R"(<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:fld type="slidenum"><a:t>4</a:t></a:fld></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:notes>)");

    const std::string pptx = writeBinary(d.path / "pitch_deck.pptx", buildStoredZip(entries));
    const auto pages = DocumentIndex::extractPages(pptx);
    ASSERT_EQ(pages.size(), 10u);
    for (int i = 0; i < 10; ++i) {
        EXPECT_EQ(pages[i].first, i + 1);
        EXPECT_EQ(pages[i].second.rfind("Slide " + std::to_string(i + 1) + "\n", 0), 0u) << pages[i].second;
        EXPECT_NE(pages[i].second.find("Milestone & Goal #" + std::to_string(i + 1)), std::string::npos)
            << pages[i].second;
    }
    EXPECT_NE(pages[1].second.find("Speaker Notes:"), std::string::npos) << pages[1].second;
    EXPECT_NE(pages[1].second.find("Remind investors about Q3 runway."), std::string::npos) << pages[1].second;
    EXPECT_NE(pages[2].second.find("EMEA | $4.2M"), std::string::npos) << pages[2].second;
    EXPECT_EQ(pages[3].second.find("Speaker Notes:"), std::string::npos) << pages[3].second;

    DocumentIndex idx;
    EXPECT_GE(idx.indexFile(pptx), 10u);
    auto hits = idx.query("Q3 runway investors", 3);
    ASSERT_FALSE(hits.empty());
    EXPECT_EQ(hits[0].chunk.page, 2);
    EXPECT_NE(hits[0].chunk.text.find("Slide 2"), std::string::npos);
}

TEST(DocumentIndexTest, PptxRespectsPresentationSlideOrder) {
    TempDir d;
    const std::string pres =
        R"(<?xml version="1.0"?><p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">)"
        R"(<p:sldIdLst><p:sldId id="256" r:id="rId2"/><p:sldId id="257" r:id="rId1"/></p:sldIdLst></p:presentation>)";
    const std::string rels =
        R"(<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">)"
        R"(<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide1.xml"/>)"
        R"(<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide2.xml"/>)"
        R"(</Relationships>)";
    const std::string slide1 =
        R"(<?xml version="1.0"?><p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"><p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Second In Deck</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>)";
    const std::string slide2 =
        R"(<?xml version="1.0"?><p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"><p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>First In Deck</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>)";
    const std::string pptx = writeBinary(
        d.path / "reordered.pptx",
        buildStoredZip({{"ppt/presentation.xml", pres},
                        {"ppt/_rels/presentation.xml.rels", rels},
                        {"ppt/slides/slide1.xml", slide1},
                        {"ppt/slides/slide2.xml", slide2}}));
    const auto pages = DocumentIndex::extractPages(pptx);
    ASSERT_EQ(pages.size(), 2u);
    EXPECT_EQ(pages[0].first, 1);
    EXPECT_NE(pages[0].second.find("First In Deck"), std::string::npos);
    EXPECT_EQ(pages[1].first, 2);
    EXPECT_NE(pages[1].second.find("Second In Deck"), std::string::npos);
}

TEST(DocumentIndexTest, PptxDoesNotAttachNotesSlide1ToSlide1WhenRelsLinkItToSlide2) {
    TempDir d;
    // python-pptx numbers notes slides sequentially starting at notesSlide1.xml even when only slide 2 has notes.
    const std::string slide1 =
        R"(<?xml version="1.0"?><p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"><p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Overview Slide</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>)";
    const std::string slide2 =
        R"(<?xml version="1.0"?><p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"><p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Traction Slide</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>)";
    const std::string slide1Rels =
        R"(<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/></Relationships>)";
    const std::string slide2Rels =
        R"(<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" Target="../notesSlides/notesSlide1.xml"/></Relationships>)";
    const std::string notes1 =
        R"(<?xml version="1.0"?><p:notes xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"><p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Slide 2 private runway note.</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:notes>)";
    const std::string pptx = writeBinary(
        d.path / "sparse_notes.pptx",
        buildStoredZip({{"ppt/slides/slide1.xml", slide1},
                        {"ppt/slides/slide2.xml", slide2},
                        {"ppt/slides/_rels/slide1.xml.rels", slide1Rels},
                        {"ppt/slides/_rels/slide2.xml.rels", slide2Rels},
                        {"ppt/notesSlides/notesSlide1.xml", notes1}}));

    const auto pages = DocumentIndex::extractPages(pptx);
    ASSERT_EQ(pages.size(), 2u);
    EXPECT_EQ(pages[0].second.find("runway"), std::string::npos) << pages[0].second;
    EXPECT_NE(pages[1].second.find("Slide 2 private runway note."), std::string::npos) << pages[1].second;
}

TEST(DocumentIndexTest, CorruptAndPasswordProtectedXlsxAndPptxFailLoudly) {
    TempDir d;
    const std::string corruptXlsx = writeBinary(d.path / "corrupt.xlsx", std::string("PK\x03\x04\x00\x00truncated", 15));
    const std::string corruptPptx = writeBinary(d.path / "corrupt.pptx", std::string("PK\x03\x04\x00\x00truncated", 15));
    const std::string ole2Header("\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1" "encrypted", 17);
    const std::string lockedXlsx = writeBinary(d.path / "locked.xlsx", ole2Header);
    const std::string lockedPptx = writeBinary(d.path / "locked.pptx", ole2Header);
    const std::string emptyXlsx = writeBinary(
        d.path / "empty.xlsx",
        buildStoredZip({{"xl/worksheets/sheet1.xml",
                         R"(<?xml version="1.0"?><worksheet><sheetData/></worksheet>)"}}));
    const std::string emptyPptx = writeBinary(
        d.path / "empty.pptx",
        buildStoredZip({{"ppt/slides/slide1.xml",
                         R"(<?xml version="1.0"?><p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"><p:cSld><p:spTree/></p:cSld></p:sld>)"}}));

    EXPECT_THROW(DocumentIndex::extractPages(corruptXlsx), std::runtime_error);
    EXPECT_THROW(DocumentIndex::extractPages(corruptPptx), std::runtime_error);
    EXPECT_THROW(DocumentIndex::extractPages(emptyXlsx), std::runtime_error);
    EXPECT_THROW(DocumentIndex::extractPages(emptyPptx), std::runtime_error);

    for (const std::string& locked : {lockedXlsx, lockedPptx}) {
        try {
            DocumentIndex::extractPages(locked);
            FAIL() << "locked archive should have failed: " << locked;
        } catch (const std::runtime_error& e) {
            EXPECT_NE(std::string(e.what()).find("password-protected"), std::string::npos) << e.what();
        }
    }
}

TEST(DocumentIndexTest, FolderIndexIncludesXlsxAndPptx) {
    TempDir d;
    writeBinary(
        d.path / "numbers.xlsx",
        buildStoredZip({{"xl/worksheets/sheet1.xml",
                         R"(<?xml version="1.0"?><worksheet><sheetData><row><c t="inlineStr"><is><t>Revenue</t></is></c><c><v>91000</v></c></row></sheetData></worksheet>)"}}));
    writeBinary(
        d.path / "slides.pptx",
        buildStoredZip({{"ppt/slides/slide1.xml",
                         R"(<?xml version="1.0"?><p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"><p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Roadmap Launch Q2</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>)"}}));
    DocumentIndex idx;
    ToolRegistry reg;
    idx.registerTools(reg, nullptr);
    const json res = reg.executeTool("index_document", json{{"path", d.path.string()}});
    ASSERT_EQ(res["status"], "success") << res.dump();
    EXPECT_EQ(res["indexed"].size(), 2u) << res.dump();
}

TEST(DocumentIndexTest, XlsxFormatsBuiltInDateAndPercentStyles) {
    TempDir d;
    const std::string stylesXml = R"(<?xml version="1.0"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <cellXfs count="3">
    <xf numFmtId="0"/>
    <xf numFmtId="14"/>
    <xf numFmtId="10"/>
  </cellXfs>
</styleSheet>)";
    const std::string sheetXml = R"(<?xml version="1.0"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <sheetData>
    <row r="1">
      <c r="A1" t="inlineStr"><is><t>Milestone</t></is></c>
      <c r="B1" t="inlineStr"><is><t>Date</t></is></c>
      <c r="C1" t="inlineStr"><is><t>Margin</t></is></c>
    </row>
    <row r="2">
      <c r="A2" t="inlineStr"><is><t>Launch</t></is></c>
      <c r="B2" s="1"><v>45231</v></c>
      <c r="C2" s="2"><v>0.15</v></c>
    </row>
  </sheetData>
</worksheet>)";
    const std::string xlsxPath = writeBinary(
        d.path / "dates_percent.xlsx",
        buildStoredZip({{"xl/styles.xml", stylesXml}, {"xl/worksheets/sheet1.xml", sheetXml}}));
    const auto pages = DocumentIndex::extractPages(xlsxPath);
    ASSERT_EQ(pages.size(), 1u);
    EXPECT_NE(pages[0].second.find("2023-11-01"), std::string::npos) << pages[0].second;
    EXPECT_NE(pages[0].second.find("15%"), std::string::npos) << pages[0].second;
    EXPECT_EQ(pages[0].second.find("45231"), std::string::npos) << pages[0].second;
}

TEST(DocumentIndexTest, APartWithBracketsInItsNameIsReadByItsExactName) {
    TempDir d;
    const std::string workbookXml = R"(<?xml version="1.0"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheets><sheet name="Bad" sheetId="1" r:id="rId1"/></sheets>
</workbook>)";
    const std::string relsXml = R"(<?xml version="1.0"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet[1].xml"/>
</Relationships>)";
    const std::string badXlsx = writeBinary(
        d.path / "wildcard.xlsx",
        buildStoredZip({
            {"xl/workbook.xml", workbookXml},
            {"xl/_rels/workbook.xml.rels", relsXml},
            {"xl/worksheets/sheet[1].xml", "<worksheet><sheetData><row><c><v>1</v></c></row></sheetData></worksheet>"},
        }));
    const auto pages = DocumentIndex::extractPages(badXlsx);
    ASSERT_EQ(pages.size(), 1u);
    EXPECT_NE(pages[0].second.find("Sheet: Bad"), std::string::npos) << pages[0].second;
}

TEST(DocumentIndexTest, UnsupportedOfficeFormatsReportPlainEnglishErrors) {
    TempDir d;
    const std::string xls = d.write("legacy_budget.xls", std::string("\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1", 8));
    const std::string ppt = d.write("legacy_deck.ppt", std::string("\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1", 8));
    const std::string doc = d.write("legacy_note.doc", std::string("\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1", 8));
    const std::string bin = d.write("blob.bin", std::string("\x00\x01\x02\x03", 4));

    for (const auto& [file, expectedFormat] :
         std::vector<std::pair<std::string, std::string>>{{xls, "Excel"}, {ppt, "PowerPoint"}, {doc, "legacy Word"}, {bin, "binary"}}) {
        try {
            DocumentIndex::extractPages(file);
            FAIL() << "unsupported file should have failed: " << file;
        } catch (const std::runtime_error& e) {
            const std::string msg = e.what();
            EXPECT_NE(msg.find(expectedFormat), std::string::npos) << msg;
            EXPECT_NE(msg.find("Excel (.xlsx)"), std::string::npos) << msg;
            EXPECT_NE(msg.find("PowerPoint (.pptx)"), std::string::npos) << msg;
            EXPECT_EQ(msg.find("registerExtractor"), std::string::npos) << "leaked C++ SDK jargon: " << msg;
            EXPECT_EQ(msg.find("NUL bytes"), std::string::npos) << "leaked binary NUL jargon: " << msg;
        }
    }
}

TEST(DocumentIndexTest, AReaderTheAppRegisteredForAnUnsupportedFormatStillRuns) {
    // .epub is on the unsupported list and no other test registers it (the registry is process-global).
    registerExtractor(".epub", [](const std::string&) { return std::string("Chapter one text 6621"); });
    TempDir d;
    const std::string book = d.write("novel.epub", "PK binary");
    const auto pages = DocumentIndex::extractPages(book);
    ASSERT_EQ(pages.size(), 1u);
    EXPECT_EQ(pages[0].second, "Chapter one text 6621");
}

// ---- Hostile .xlsx / .pptx files -------------------------------------------------------------

namespace {

const char* kWorkbookOneSheet =
    R"(<?xml version="1.0"?><workbook xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">)"
    R"(<sheets><sheet name="S" sheetId="1" r:id="rId1"/></sheets></workbook>)";

std::string workbookRels(const std::string& target, const std::string& extra = "") {
    return R"(<?xml version="1.0"?><Relationships><Relationship Id="rId1" Target=")" + target + "\"" + extra +
           "/></Relationships>";
}

std::string sheetWithText(const std::string& text) {
    return R"(<?xml version="1.0"?><worksheet><sheetData><row><c t="inlineStr"><is><t>)" + text +
           "</t></is></c></row></sheetData></worksheet>";
}

// Overwrites a 32-bit field of the index-th central-directory record.
void patchCentral32(std::string& zip, size_t index, size_t field, std::uint32_t v) {
    size_t at = 0;
    for (size_t n = 0;; ++n) {
        at = zip.find(std::string("PK\x01\x02", 4), n == 0 ? 0 : at + 4);
        ASSERT_NE(at, std::string::npos);
        if (n == index) break;
    }
    for (int i = 0; i < 4; ++i) zip[at + field + i] = static_cast<char>((v >> (i * 8)) & 0xFFu);
}

void patchCentral16(std::string& zip, size_t index, size_t field, std::uint16_t v) {
    size_t at = 0;
    for (size_t n = 0;; ++n) {
        at = zip.find(std::string("PK\x01\x02", 4), n == 0 ? 0 : at + 4);
        ASSERT_NE(at, std::string::npos);
        if (n == index) break;
    }
    zip[at + field] = static_cast<char>(v & 0xFFu);
    zip[at + field + 1] = static_cast<char>((v >> 8) & 0xFFu);
}

// The error extractPages raises, or "" when it read the file. Skips the test without a zip tool.
std::string extractError(const std::string& file, std::vector<std::pair<int, std::string>>* pages = nullptr) {
    try {
        auto got = DocumentIndex::extractPages(file);
        if (pages) *pages = std::move(got);
        return "";
    } catch (const std::runtime_error& e) {
        return e.what();
    }
}

bool zipToolMissing(const std::string& error) { return error.find("is not installed") != std::string::npos; }

std::vector<std::string> filesIn(const fs::path& dir) {
    std::vector<std::string> out;
    for (const auto& e : fs::recursive_directory_iterator(dir)) out.push_back(e.path().filename().string());
    std::sort(out.begin(), out.end());
    return out;
}

}  // namespace

TEST(OfficeReaderHardeningTest, PartNamesAreOnlyEverLookedUpInsideTheArchive) {
    TempDir d;
    for (const std::string& name :
         {std::string("xl/worksheets/a&b.xml"), std::string("xl/worksheets/a%PATH%b.xml"),
          std::string("xl/worksheets/a$b.xml"), std::string("xl/worksheets/a`b.xml"),
          std::string("xl/worksheets/a;b|c.xml"), std::string("xl/worksheets/a'b.xml"),
          std::string("xl/worksheets/a^b!c.xml"), std::string("xl/worksheets/a*?.xml"),
          std::string("xl/worksheets/caf\xC3\xA9.xml"), std::string("-x.xml")}) {
        const std::string target = name[0] == '-' ? "/" + name : name.substr(3);
        const std::string xlsx = writeBinary(
            d.path / "names.xlsx", buildStoredZip({{"xl/workbook.xml", kWorkbookOneSheet},
                                                    {"xl/_rels/workbook.xml.rels", workbookRels(target)},
                                                    {name, sheetWithText("InsideOnly")}}));
        std::vector<std::pair<int, std::string>> pages;
        const std::string err = extractError(xlsx, &pages);
        ASSERT_EQ(err, "") << name;
        ASSERT_EQ(pages.size(), 1u) << name;
        EXPECT_NE(pages[0].second.find("InsideOnly"), std::string::npos) << name;
    }
    EXPECT_EQ(filesIn(d.path), std::vector<std::string>{"names.xlsx"}) << "the reader wrote a file";
}

TEST(OfficeReaderHardeningTest, RelationshipsCannotReachOutsideThePackage) {
    TempDir d;
    const std::string outside = (d.path / "secret.xml").string();
    std::ofstream(outside) << sheetWithText("OUTSIDE_SECRET");
    for (const std::string& target :
         {std::string("../../../../../../") + "secret.xml", outside, std::string("/../secret.xml"),
          std::string("C:\\Windows\\win.ini"), std::string("file:///etc/passwd"),
          std::string("http://example.invalid/sheet.xml")}) {
        const std::string xlsx = writeBinary(
            d.path / "rels.xlsx",
            buildStoredZip({{"xl/workbook.xml", kWorkbookOneSheet},
                            {"xl/_rels/workbook.xml.rels", workbookRels(target)},
                            {"xl/worksheets/sheet1.xml", sheetWithText("InsideMarker")}}));
        std::vector<std::pair<int, std::string>> pages;
        const std::string err = extractError(xlsx, &pages);
        if (zipToolMissing(err)) GTEST_SKIP() << err;
        ASSERT_EQ(err, "") << target;
        std::string all;
        for (const auto& p : pages) all += p.second;
        EXPECT_NE(all.find("InsideMarker"), std::string::npos) << target << ": " << all;
        EXPECT_EQ(all.find("OUTSIDE_SECRET"), std::string::npos) << target << ": " << all;
        EXPECT_EQ(all.find("root:"), std::string::npos) << target << ": " << all;
    }
    // An external relationship is never followed, even to a part name inside the package.
    const std::string external = writeBinary(
        d.path / "external.xlsx",
        buildStoredZip({{"xl/workbook.xml", kWorkbookOneSheet},
                        {"xl/_rels/workbook.xml.rels", workbookRels(outside, R"( TargetMode="External")")},
                        {"xl/worksheets/sheet1.xml", sheetWithText("InsideMarker")}}));
    const std::string err = extractError(external);
    if (zipToolMissing(err)) GTEST_SKIP() << err;
    EXPECT_EQ(err, "");
    // A part whose own name climbs out of the package is refused.
    const std::string climbing = writeBinary(
        d.path / "climb.xlsx", buildStoredZip({{"xl/workbook.xml", kWorkbookOneSheet},
                                                {"xl/_rels/workbook.xml.rels", workbookRels("/../evil.xml")},
                                                {"../evil.xml", sheetWithText("ClimbMarker")}}));
    std::vector<std::pair<int, std::string>> pages;
    const std::string climbErr = extractError(climbing, &pages);
    for (const auto& p : pages) EXPECT_EQ(p.second.find("ClimbMarker"), std::string::npos) << p.second;
    EXPECT_FALSE(climbErr.empty());
    EXPECT_EQ(filesIn(d.path),
              (std::vector<std::string>{"climb.xlsx", "external.xlsx", "rels.xlsx", "secret.xml"}));
}

TEST(OfficeReaderHardeningTest, DeclaredDecompressedSizeOverTheCapIsRefusedBeforeExtraction) {
    TempDir d;
    std::string zip = buildStoredZip({{"xl/worksheets/sheet1.xml", sheetWithText("x")}});
    patchCentral32(zip, 0, 24, 0x7FFFFFFFu);  // a 2 GB part, as a zip bomb declares
    const std::string err = extractError(writeBinary(d.path / "bomb.xlsx", zip));
    EXPECT_NE(err.find("exceeds 64 MB"), std::string::npos) << err;

    std::string zip64 = buildStoredZip({{"xl/worksheets/sheet1.xml", sheetWithText("x")}});
    patchCentral32(zip64, 0, 24, 0xFFFFFFFFu);  // Zip64 marker
    const std::string err64 = extractError(writeBinary(d.path / "zip64.xlsx", zip64));
    EXPECT_NE(err64.find("too large"), std::string::npos) << err64;
}

TEST(OfficeReaderHardeningTest, APartHoldingMoreThanItsDeclaredSizeIsRefused) {
    TempDir d;
    std::string zip = buildStoredZip({{"ppt/slides/slide1.xml", sheetWithText(std::string(5000, 'A'))}});
    patchCentral32(zip, 0, 24, 16);  // says 16 bytes, holds 5 KB
    const std::string err = extractError(writeBinary(d.path / "liar.pptx", zip));
    if (zipToolMissing(err)) GTEST_SKIP() << err;
    EXPECT_FALSE(err.empty());
    EXPECT_EQ(err.find(std::string(100, 'A')), std::string::npos) << err;
}

TEST(OfficeReaderHardeningTest, TooManyEntriesIsRefused) {
    TempDir d;
    std::vector<std::pair<std::string, std::string>> entries;
    for (int i = 0; i < 4097; ++i) entries.emplace_back("xl/worksheets/sheet" + std::to_string(i) + ".xml", "");
    const std::string err = extractError(writeBinary(d.path / "many.xlsx", buildStoredZip(entries)));
    EXPECT_NE(err.find("too many entries"), std::string::npos) << err;
}

TEST(OfficeReaderHardeningTest, DuplicateAndEncryptedEntriesAreRefused) {
    TempDir d;
    const std::string dup = writeBinary(
        d.path / "dup.xlsx", buildStoredZip({{"xl/worksheets/sheet1.xml", sheetWithText("first")},
                                              {"xl/worksheets/sheet1.xml", sheetWithText("second")}}));
    EXPECT_NE(extractError(dup).find("not a valid .xlsx"), std::string::npos) << extractError(dup);

    std::string enc = buildStoredZip({{"ppt/slides/slide1.xml", sheetWithText("hidden")}});
    patchCentral16(enc, 0, 8, 1);  // general-purpose flag bit 0: encrypted
    const std::string err = extractError(writeBinary(d.path / "enc.pptx", enc));
    EXPECT_NE(err.find("password-protected"), std::string::npos) << err;
}

TEST(OfficeReaderHardeningTest, TruncatedAndMangledArchivesFailCleanly) {
    TempDir d;
    const std::string good = buildStoredZip({{"xl/workbook.xml", kWorkbookOneSheet},
                                             {"xl/_rels/workbook.xml.rels", workbookRels("worksheets/sheet1.xml")},
                                             {"xl/worksheets/sheet1.xml", sheetWithText("WholeMarker")}});
    for (size_t cut = 4; cut < good.size(); cut += std::max<size_t>(1, good.size() / 40)) {
        const std::string err = extractError(writeBinary(d.path / "cut.xlsx", good.substr(0, cut)));
        EXPECT_FALSE(err.empty()) << "a file cut at byte " << cut << " was read";
    }
    // Central directory offset and size pointing past the end of the file.
    std::string badOffset = good;
    const size_t eocd = badOffset.rfind(std::string("PK\x05\x06", 4));
    ASSERT_NE(eocd, std::string::npos);
    for (int i = 0; i < 4; ++i) badOffset[eocd + 16 + i] = static_cast<char>(0x7F);
    EXPECT_FALSE(extractError(writeBinary(d.path / "offset.xlsx", badOffset)).empty());
    std::string badCount = good;
    badCount[eocd + 10] = static_cast<char>(0xFF);
    badCount[eocd + 11] = static_cast<char>(0xFF);
    EXPECT_FALSE(extractError(writeBinary(d.path / "count.xlsx", badCount)).empty());
    // A name length that runs past the central directory.
    std::string badName = good;
    patchCentral16(badName, 2, 28, 0xFFFF);
    EXPECT_FALSE(extractError(writeBinary(d.path / "name.xlsx", badName)).empty());
}

TEST(OfficeReaderHardeningTest, DtdsAreRefusedSoNoEntityIsExpandedOrFetched) {
    TempDir d;
    const std::string laughs =
        R"(<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">)"
        R"(<!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">)"
        R"(<!ENTITY lol3 "&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;">]>)"
        R"(<sst><si><t>&lol3;</t></si></sst>)";
    const std::string xxe = R"(<?xml version="1.0"?><!doctype sst [<!entity xxe SYSTEM "file:///etc/passwd">]>)"
                            R"(<sst><si><t>&xxe;</t></si></sst>)";
    const std::string sheet =
        R"(<?xml version="1.0"?><worksheet><sheetData><row><c t="s"><v>0</v></c></row></sheetData></worksheet>)";
    for (const std::string& ss : {laughs, xxe}) {
        const std::string xlsx = writeBinary(
            d.path / "dtd.xlsx",
            buildStoredZip({{"xl/sharedStrings.xml", ss}, {"xl/worksheets/sheet1.xml", sheet}}));
        const std::string err = extractError(xlsx);
        if (zipToolMissing(err)) GTEST_SKIP() << err;
        EXPECT_NE(err.find("not a valid .xlsx"), std::string::npos) << err;
        EXPECT_EQ(err.find("lollol"), std::string::npos) << err;
        EXPECT_EQ(err.find("root:"), std::string::npos) << err;
    }
    // Without a DTD an undeclared entity stays literal text; only the XML built-ins decode.
    const std::string plain = writeBinary(d.path / "plain.xlsx",
                                          buildStoredZip({{"xl/worksheets/sheet1.xml",
                                                           sheetWithText("&xxe; &lt;ok&gt; &#65;")}}));
    std::vector<std::pair<int, std::string>> pages;
    const std::string err = extractError(plain, &pages);
    if (zipToolMissing(err)) GTEST_SKIP() << err;
    ASSERT_EQ(err, "");
    ASSERT_EQ(pages.size(), 1u);
    EXPECT_NE(pages[0].second.find("&xxe; <ok> A"), std::string::npos) << pages[0].second;
}

TEST(OfficeReaderHardeningTest, OneHugeSharedStringRepeatedInEveryCellIsRefused) {
    TempDir d;
    const std::string big(1u << 20, 'B');
    const std::string ss = "<sst><si><t>" + big + "</t></si><si><t>Head</t></si></sst>";
    std::string cells;
    for (int i = 0; i < 300; ++i) cells += R"(<row><c r="A1" t="s"><v>0</v></c></row>)";
    const std::string xlsx = writeBinary(
        d.path / "amplify.xlsx",
        buildStoredZip({{"xl/sharedStrings.xml", ss},
                        {"xl/worksheets/sheet1.xml", "<worksheet><sheetData>" + cells + "</sheetData></worksheet>"}}));
    const auto start = std::chrono::steady_clock::now();
    const std::string err = extractError(xlsx);
    if (zipToolMissing(err)) GTEST_SKIP() << err;
    EXPECT_NE(err.find("more than 64 MB of text"), std::string::npos) << err.substr(0, 300);
    EXPECT_LT(std::chrono::steady_clock::now() - start, std::chrono::seconds(30));

    // A huge header name repeats on every row of the formatted text.
    std::string rows = R"(<row><c r="A1" t="s"><v>0</v></c></row>)";
    for (int i = 0; i < 100; ++i) rows += R"(<row><c r="A1"><v>7</v></c></row>)";
    const std::string header = writeBinary(
        d.path / "header.xlsx",
        buildStoredZip({{"xl/sharedStrings.xml", ss},
                        {"xl/worksheets/sheet1.xml", "<worksheet><sheetData>" + rows + "</sheetData></worksheet>"}}));
    const std::string headerErr = extractError(header);
    EXPECT_NE(headerErr.find("more than 64 MB of text"), std::string::npos) << headerErr.substr(0, 300);
}

TEST(OfficeReaderHardeningTest, WideAndSparseRowsAreCappedAtTheColumnLimit) {
    TempDir d;
    std::string row = "<row>";
    for (int i = 0; i < 2000; ++i) row += R"(<c t="inlineStr"><is><t>v)" + std::to_string(i) + "</t></is></c>";
    row += R"(<c r="XFD1" t="inlineStr"><is><t>FarColumn</t></is></c></row>)";
    const std::string xlsx = writeBinary(
        d.path / "wide.xlsx",
        buildStoredZip({{"xl/worksheets/sheet1.xml", "<worksheet><sheetData>" + row + "</sheetData></worksheet>"}}));
    std::vector<std::pair<int, std::string>> pages;
    const std::string err = extractError(xlsx, &pages);
    if (zipToolMissing(err)) GTEST_SKIP() << err;
    ASSERT_EQ(err, "");
    ASSERT_EQ(pages.size(), 1u);
    EXPECT_NE(pages[0].second.find("v255"), std::string::npos);
    EXPECT_EQ(pages[0].second.find("v256"), std::string::npos);
    EXPECT_EQ(pages[0].second.find("FarColumn"), std::string::npos);
    EXPECT_NE(pages[0].second.find("values past column 256; those columns were not read"), std::string::npos)
        << pages[0].second;

    // A sheet within the cap carries no such note.
    const std::string narrow = writeBinary(d.path / "narrow.xlsx",
                                           buildStoredZip({{"xl/worksheets/sheet1.xml", sheetWithText("Fits")}}));
    const std::string narrowErr = extractError(narrow, &pages);
    ASSERT_EQ(narrowErr, "");
    EXPECT_EQ(pages[0].second.find("not read"), std::string::npos) << pages[0].second;
}

TEST(OfficeReaderHardeningTest, WordFilesGetTheSameChecks) {
    TempDir d;
    const std::string doc = R"(<w:document><w:body><w:p><w:r><w:t>WordMarker</w:t></w:r></w:p></w:body></w:document>)";
    std::string bomb = buildStoredZip({{"word/document.xml", doc}});
    patchCentral32(bomb, 0, 24, 0x7FFFFFFFu);
    const std::string bombErr = extractError(writeBinary(d.path / "bomb.docx", bomb));
    EXPECT_NE(bombErr.find("Can't read Word file bomb.docx: decompressed content exceeds 64 MB"), std::string::npos)
        << bombErr;

    std::string enc = buildStoredZip({{"word/document.xml", doc}});
    patchCentral16(enc, 0, 8, 1);
    EXPECT_NE(extractError(writeBinary(d.path / "enc.docx", enc)).find("password-protected"), std::string::npos);

    const std::string noBody = extractError(
        writeBinary(d.path / "nobody.docx", buildStoredZip({{"docProps/app.xml", "<Properties/>"}})));
    EXPECT_NE(noBody.find("Can't read Word file nobody.docx: it is not a valid .docx file."), std::string::npos)
        << noBody;

    const std::string dtd = extractError(writeBinary(
        d.path / "dtd.docx",
        buildStoredZip({{"word/document.xml", R"(<!DOCTYPE d [<!ENTITY e "x">]><w:document/>)"}})));
    if (zipToolMissing(dtd)) GTEST_SKIP() << dtd;
    EXPECT_NE(dtd.find("not a valid .docx"), std::string::npos) << dtd;

    // A damaged Word file names only the file, never its folder or the tool's output.
    const std::string damaged = d.write("damaged.docx", "not a zip at all");
    const std::string damagedErr = extractError(damaged);
    EXPECT_NE(damagedErr.find("Can't read Word file damaged.docx"), std::string::npos) << damagedErr;
    EXPECT_EQ(damagedErr.find(d.path.filename().string()), std::string::npos) << damagedErr;
}

TEST(OfficeReaderHardeningTest, ASheetOrSlideNamedManyTimesIsReadOnce) {
    TempDir d;
    std::string sheets;
    for (int i = 0; i < 20000; ++i) sheets += R"(<sheet name="S" r:id="rId1"/>)";
    const std::string workbook =
        R"(<workbook xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>)" +
        sheets + "</sheets></workbook>";
    const std::string xlsx = writeBinary(
        d.path / "repeat.xlsx", buildStoredZip({{"xl/workbook.xml", workbook},
                                                 {"xl/_rels/workbook.xml.rels", workbookRels("worksheets/sheet1.xml")},
                                                 {"xl/worksheets/sheet1.xml", sheetWithText("OnceMarker")}}));
    const auto start = std::chrono::steady_clock::now();
    std::vector<std::pair<int, std::string>> pages;
    const std::string err = extractError(xlsx, &pages);
    if (zipToolMissing(err)) GTEST_SKIP() << err;
    ASSERT_EQ(err, "");
    EXPECT_EQ(pages.size(), 1u);
    EXPECT_LT(std::chrono::steady_clock::now() - start, std::chrono::seconds(30));

    std::string ids;
    for (int i = 0; i < 20000; ++i) ids += R"(<p:sldId r:id="rId1"/>)";
    const std::string pres = R"(<p:presentation xmlns:p="p" xmlns:r="r"><p:sldIdLst>)" + ids +
                             "</p:sldIdLst></p:presentation>";
    const std::string pptx = writeBinary(
        d.path / "repeat.pptx",
        buildStoredZip({{"ppt/presentation.xml", pres},
                        {"ppt/_rels/presentation.xml.rels", workbookRels("slides/slide1.xml")},
                        {"ppt/slides/slide1.xml", R"(<p:sld><a:p><a:r><a:t>SlideOnce</a:t></a:r></a:p></p:sld>)"}}));
    const std::string pErr = extractError(pptx, &pages);
    ASSERT_EQ(pErr, "");
    EXPECT_EQ(pages.size(), 1u);
}

TEST(OfficeReaderHardeningTest, DeeplyNestedAndUnclosedXmlDoesNotCrashOrHang) {
    TempDir d;
    const size_t depth = 200000;
    std::string nested;
    nested.reserve(depth * 9);
    for (size_t i = 0; i < depth; ++i) nested += "<si>";
    nested += "<t>DeepMarker</t>";
    for (size_t i = 0; i < depth; ++i) nested += "</si>";
    std::string unclosed;
    for (size_t i = 0; i < depth; ++i) unclosed += "<a:p><a:t>";
    const std::string sheet =
        R"(<worksheet><sheetData><row><c t="s"><v>0</v></c><c t="inlineStr"><is><t>Anchor</t></is></c></row></sheetData></worksheet>)";
    const std::string xlsx = writeBinary(
        d.path / "deep.xlsx",
        buildStoredZip({{"xl/sharedStrings.xml", "<sst>" + nested + "</sst>"}, {"xl/worksheets/sheet1.xml", sheet}}));
    const std::string pptx = writeBinary(
        d.path / "deep.pptx", buildStoredZip({{"ppt/slides/slide1.xml", "<p:sld>" + unclosed}}));
    const auto start = std::chrono::steady_clock::now();
    const std::string xErr = extractError(xlsx);
    if (zipToolMissing(xErr)) GTEST_SKIP() << xErr;
    EXPECT_EQ(xErr, "");
    extractError(pptx);  // either text or a clean error; reaching here is the check
    EXPECT_LT(std::chrono::steady_clock::now() - start, std::chrono::seconds(30));
}

TEST(OfficeReaderHardeningTest, ANestedArchiveIsNeverOpened) {
    TempDir d;
    std::string inner = buildStoredZip({{"xl/worksheets/sheet1.xml", sheetWithText("x")}});
    patchCentral32(inner, 0, 24, 0x7FFFFFFFu);
    const std::string xlsx = writeBinary(
        d.path / "outer.xlsx",
        buildStoredZip({{"xl/embeddings/inner.xlsx", inner},
                        {"xl/worksheets/sheet1.xml", sheetWithText("OuterMarker")}}));
    std::vector<std::pair<int, std::string>> pages;
    const std::string err = extractError(xlsx, &pages);
    if (zipToolMissing(err)) GTEST_SKIP() << err;
    ASSERT_EQ(err, "");
    ASSERT_EQ(pages.size(), 1u);
    EXPECT_NE(pages[0].second.find("OuterMarker"), std::string::npos);
    EXPECT_EQ(filesIn(d.path), std::vector<std::string>{"outer.xlsx"});
}

namespace {

std::string hexBytes(const std::string& hex) {
    std::string out;
    for (size_t i = 0; i + 1 < hex.size(); i += 2) {
        out.push_back(static_cast<char>(std::stoi(hex.substr(i, 2), nullptr, 16)));
    }
    return out;
}

// A one-part zip whose part is deflated (method 8), with the sizes and CRC it declares.
std::string deflatedZip(const std::string& name, const std::string& packed, std::uint32_t size, std::uint32_t crc) {
    std::string zip = buildStoredZip({{name, packed}});
    for (size_t at : {size_t{0}, zip.find(std::string("PK\x01\x02", 4))}) {
        const bool central = at != 0;
        zip[at + (central ? 10 : 8)] = 8;  // method: deflate
        const size_t crcAt = at + (central ? 16 : 14);
        const size_t sizeAt = at + (central ? 24 : 22);
        for (int i = 0; i < 4; ++i) {
            zip[crcAt + i] = static_cast<char>((crc >> (i * 8)) & 0xFFu);
            zip[sizeAt + i] = static_cast<char>((size >> (i * 8)) & 0xFFu);
        }
    }
    return zip;
}

const char* kDeflatedSlideHex =
    "458e4d0ac2301085f7827708b3b7b1e0424a9382883b57d6038464d4629a842496f6f626add2cd376ffe5fdd8cbd2603fad059c3a0"
    "2cf640d048ab3af364706f2fbb2390108551425b830c260cd0f0eda67655d08aa46d132ac140c04f3b060e786acb9b563906d77ac4"
    "4565c6f164d5c46b51b90c9f11f9191f5a445444a17c57448b8f912fd2db2195a22557e1535a1e8a9ae6e94c3f33dda0eb4dba3ca1"
    "eb57fa374267c3fc0b";

}  // namespace

TEST(OfficeReaderHardeningTest, DeflatedPartsAreInflatedAndChecked) {
    TempDir d;
    const std::string packed = hexBytes(kDeflatedSlideHex);
    std::vector<std::pair<int, std::string>> pages;
    const std::string ok = writeBinary(d.path / "deflated.pptx",
                                       deflatedZip("ppt/slides/slide1.xml", packed, 241, 0xDFC290CDu));
    ASSERT_EQ(extractError(ok, &pages), "");
    ASSERT_EQ(pages.size(), 1u);
    EXPECT_NE(pages[0].second.find("Deflated deck: launch moved to March 14."), std::string::npos) << pages[0].second;

    // A wrong checksum, a wrong size, or a cut stream is a damaged file.
    for (const auto& [file, zip] : std::vector<std::pair<std::string, std::string>>{
             {"crc.pptx", deflatedZip("ppt/slides/slide1.xml", packed, 241, 0x12345678u)},
             {"size.pptx", deflatedZip("ppt/slides/slide1.xml", packed, 240, 0xDFC290CDu)},
             {"cut.pptx", deflatedZip("ppt/slides/slide1.xml", packed.substr(0, 100), 241, 0xDFC290CDu)}}) {
        const std::string err = extractError(writeBinary(d.path / file, zip));
        EXPECT_NE(err.find("not a valid .pptx"), std::string::npos) << file << ": " << err;
    }
}

TEST(OfficeReaderHardeningTest, ADeflateBombStopsAtItsDeclaredSize) {
    TempDir d;
    // About 1 KB of deflate that inflates to a megabyte, declared as 64 bytes.
    const std::string bomb = hexBytes("edc1310d003008003049fc8420840f0ff8cf44ec6d5b9bd703" + std::string(2030, '0') +
                                      "f0a962f3fa01");
    const auto start = std::chrono::steady_clock::now();
    const std::string err =
        extractError(writeBinary(d.path / "bomb.pptx", deflatedZip("ppt/slides/slide1.xml", bomb, 64, 0x9DFD9B84u)));
    EXPECT_NE(err.find("not a valid .pptx"), std::string::npos) << err;
    EXPECT_LT(std::chrono::steady_clock::now() - start, std::chrono::seconds(5));
}

TEST(OfficeReaderHardeningTest, ABigDeckIsReadQuicklyAndInOrder) {
    TempDir d;
    const int slides = 400;
    std::vector<std::pair<std::string, std::string>> parts;
    std::string ids;
    std::string rels;
    for (int i = 1; i <= slides; ++i) {
        const std::string n = std::to_string(i);
        ids += R"(<p:sldId r:id="rId)" + n + R"("/>)";
        rels += R"(<Relationship Id="rId)" + n + R"(" Target="slides/slide)" + n + R"(.xml"/>)";
        parts.emplace_back("ppt/slides/slide" + n + ".xml",
                           R"(<p:sld><a:p><a:r><a:t>Body )" + n + R"(</a:t></a:r></a:p></p:sld>)");
        parts.emplace_back("ppt/slides/_rels/slide" + n + ".xml.rels",
                           R"(<Relationships><Relationship Id="rIdN" Type="notesSlide" Target="../notesSlides/notesSlide)" +
                               n + R"(.xml"/></Relationships>)");
        parts.emplace_back("ppt/notesSlides/notesSlide" + n + ".xml",
                           R"(<p:notes><a:p><a:r><a:t>Note )" + n + R"(</a:t></a:r></a:p></p:notes>)");
    }
    parts.emplace_back("ppt/presentation.xml", R"(<p:presentation><p:sldIdLst>)" + ids + "</p:sldIdLst></p:presentation>");
    parts.emplace_back("ppt/_rels/presentation.xml.rels", "<Relationships>" + rels + "</Relationships>");
    const std::string deck = writeBinary(d.path / "big.pptx", buildStoredZip(parts));

    const auto start = std::chrono::steady_clock::now();
    std::vector<std::pair<int, std::string>> pages;
    ASSERT_EQ(extractError(deck, &pages), "");
    const auto took = std::chrono::steady_clock::now() - start;
    ASSERT_EQ(pages.size(), static_cast<size_t>(slides));
    for (int i : {1, 2, 10, 399, 400}) {
        const std::string& page = pages[static_cast<size_t>(i - 1)].second;
        EXPECT_EQ(pages[static_cast<size_t>(i - 1)].first, i);
        EXPECT_NE(page.find("Body " + std::to_string(i) + "\n"), std::string::npos) << page;
        EXPECT_NE(page.find("Note " + std::to_string(i)), std::string::npos) << page;
    }
    EXPECT_LT(took, std::chrono::seconds(5)) << "1,200 parts should take no extraction program";
}

namespace {

struct ThreeDocuments {
    TempDir d;
    DocumentIndex idx;
    ToolRegistry reg;
    std::string report, q3, notes;
    int asked = 0;

    explicit ThreeDocuments(DocumentIndex::OutputCheck output = {}) {
        report = d.write("report.txt", "Invoice INV-2041 was paid in March. The vendor is Northwind Traders.");
        fs::create_directories(d.path / "finance");
        q3 = d.write("finance/q3_report.txt", "Third quarter revenue rose. Invoice inv-2041 is referenced again here.");
        notes = d.write("notes.md", "# Standup\n\nThe launch moved to Friday. Nothing about invoices.");
        idx.registerTools(reg, nullptr, std::move(output));
        reg.setConfirmCallback([this](const std::string&, const json&) {
            ++asked;
            return ToolConfirmResult::ALLOW_ONCE;
        });
        for (const auto& f : {report, q3, notes}) idx.indexFile(f);
    }
};

std::string slurp(const fs::path& p) {
    std::ifstream in(p, std::ios::binary);
    return std::string((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
}

}  // namespace

TEST(DocumentToolsTest, ANameResolvesToTheMostSpecificIndexedFile) {
    ThreeDocuments t;
    // report.txt is itself indexed, so it never means q3_report.txt.
    ASSERT_EQ(t.idx.matchFiles("report.txt").size(), 1u);
    EXPECT_NE(t.idx.matchFiles("report.txt")[0].find("report.txt"), std::string::npos);
    EXPECT_EQ(t.idx.matchFiles("report.txt")[0].find("q3_report"), std::string::npos);
    EXPECT_EQ(t.idx.matchFiles("finance/q3_report.txt").size(), 1u);
    EXPECT_EQ(t.idx.matchFiles("finance\\q3_report.txt").size(), 1u) << "either slash";
    EXPECT_EQ(t.idx.matchFiles("q3").size(), 1u) << "part of a name finds it when nothing closer does";
    EXPECT_EQ(t.idx.matchFiles("report").size(), 2u) << "and is ambiguous when two contain it";
    EXPECT_TRUE(t.idx.matchFiles("budget.xlsx").empty());
    EXPECT_TRUE(t.idx.matchFiles("").empty());
}

TEST(DocumentToolsTest, OneDocumentIsSearchedWithoutTheOthers) {
    ThreeDocuments t;
    for (const char* name : {"query_specific_file", "search_indexed_chunks", "rag_status", "dump_document"}) {
        ASSERT_NE(t.reg.findTool(name), nullptr) << name;
        EXPECT_TRUE(t.reg.findTool(name)->onDemand) << name;
    }
    const json r = t.reg.executeTool("query_specific_file", {{"file_path", "q3_report.txt"}, {"query", "invoice"}});
    ASSERT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_NE(r.value("file", "").find("q3_report.txt"), std::string::npos);
    ASSERT_EQ(r["results"].size(), 1u) << r.dump();
    EXPECT_NE(r["results"][0].value("text", "").find("Third quarter"), std::string::npos);

    // The other file that mentions invoices is not searched.
    const json only = t.reg.executeTool("query_specific_file", {{"file_path", "notes.md"}, {"query", "Northwind vendor"}});
    EXPECT_EQ(only.value("status", ""), "success") << only.dump();
    EXPECT_TRUE(only["results"].empty()) << only.dump();
    EXPECT_NE(only.value("message", "").find("doesn't cover"), std::string::npos);

    const json ambiguous = t.reg.executeTool("query_specific_file", {{"file_path", "report"}, {"query", "invoice"}});
    EXPECT_EQ(ambiguous.value("status", ""), "error") << ambiguous.dump();
    EXPECT_EQ(ambiguous["candidates"].size(), 2u) << ambiguous.dump();
    const json missing = t.reg.executeTool("query_specific_file", {{"file_path", "budget.xlsx"}, {"query", "x"}});
    EXPECT_NE(missing.value("error", "").find("is not an indexed document"), std::string::npos) << missing.dump();
}

TEST(DocumentToolsTest, ExactTextIsFoundWhateverItsCaseWithItsFile) {
    ThreeDocuments t;
    const json r = t.reg.executeTool("search_indexed_chunks", {{"pattern", "INV-2041"}});
    ASSERT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(r["count"], 2) << r.dump();
    EXPECT_EQ(r["showing"], 2);
    for (const auto& m : r["matches"]) {
        EXPECT_NE(m.value("file", "").find("report.txt"), std::string::npos);
        EXPECT_FALSE(m.contains("page")) << "a text file has no pages to cite";
    }
    const json none = t.reg.executeTool("search_indexed_chunks", {{"pattern", "INV-9999"}});
    EXPECT_EQ(none["count"], 0) << none.dump();
    EXPECT_NE(none.value("message", "").find("is not in the indexed documents"), std::string::npos);
    EXPECT_EQ(t.reg.executeTool("search_indexed_chunks", {{"pattern", "  "}}).value("status", ""), "error");

    // More than ten matches: the count is the truth, the list is capped.
    DocumentIndex many;
    ToolRegistry reg;
    many.registerTools(reg);
    TempDir d;
    for (int i = 0; i < 12; ++i) many.indexFile(d.write("f" + std::to_string(i) + ".txt", "needle in file " + std::to_string(i)));
    const json capped = reg.executeTool("search_indexed_chunks", {{"pattern", "needle"}});
    EXPECT_EQ(capped["count"], 12) << capped.dump();
    EXPECT_EQ(capped["matches"].size(), 10u);

    DocumentIndex empty;
    ToolRegistry emptyReg;
    empty.registerTools(emptyReg);
    for (const json& args : {json{{"pattern", "x"}}}) {
        EXPECT_NE(emptyReg.executeTool("search_indexed_chunks", args).value("error", "").find("No documents are indexed"),
                  std::string::npos);
    }
}

TEST(DocumentToolsTest, StatusCountsWhatIsIndexedAndSaysHowItSearches) {
    ThreeDocuments t;
    const json r = t.reg.executeTool("rag_status", json::object());
    ASSERT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(r["indexed_files"], 3);
    EXPECT_EQ(r["total_chunks"], 3);
    EXPECT_EQ(r["document_types"], (json{{".txt", 2}, {".md", 1}}));
    EXPECT_NE(r.value("retrieval", "").find("keyword only"), std::string::npos);
    EXPECT_FALSE(r.contains("embedding_model"));
    EXPECT_EQ(r["config"]["chunk_size"], 500);

    DocumentIndex vectors([](const std::vector<std::string>& texts) {
        return std::vector<std::vector<float>>(texts.size(), std::vector<float>{1.0f, 0.5f});
    }, "embed-test");
    ToolRegistry reg;
    vectors.registerTools(reg);
    const json withModel = reg.executeTool("rag_status", json::object());
    EXPECT_EQ(withModel.value("embedding_model", ""), "embed-test") << withModel.dump();
    EXPECT_EQ(withModel["indexed_files"], 0);
}

TEST(DocumentToolsTest, ADocumentsTextIsSavedOnceAfterAskingAndNeverOverAFile) {
    ThreeDocuments t;
    EXPECT_EQ(t.reg.findTool("dump_document")->policy, ToolPolicy::CONFIRM);
    const fs::path out = t.d.path / "out" / "report_text.md";
    const json r = t.reg.executeTool("dump_document", {{"file_name", "report.txt"}, {"output_path", out.u8string()}});
    ASSERT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(t.asked, 1) << "writing a file asks first";
    const std::string saved = slurp(out);
    EXPECT_NE(saved.find("# Extracted text from report.txt"), std::string::npos) << saved;
    EXPECT_NE(saved.find("Invoice INV-2041 was paid in March."), std::string::npos) << saved;
    EXPECT_EQ(saved.find("Third quarter"), std::string::npos) << "only the named document";

    const json again = t.reg.executeTool("dump_document", {{"file_name", "report.txt"}, {"output_path", out.u8string()}});
    EXPECT_EQ(again.value("status", ""), "error") << again.dump();
    EXPECT_NE(again.value("error", "").find("already exists"), std::string::npos);
    EXPECT_EQ(slurp(out), saved);

    const json ambiguous = t.reg.executeTool("dump_document", {{"file_name", "report"}});
    EXPECT_EQ(ambiguous["candidates"].size(), 2u) << ambiguous.dump();
    const json denied = [&] {
        t.reg.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::DENY; });
        return t.reg.executeTool("dump_document", {{"file_name", "notes.md"}, {"output_path", (t.d.path / "n.md").u8string()}});
    }();
    EXPECT_FALSE(fs::exists(t.d.path / "n.md")) << denied.dump();
}

TEST(DocumentToolsTest, TheHostDecidesWhereADocumentsTextMayLand) {
    TempDir home;
    std::string askedFor = "unset", defaultName;
    ThreeDocuments t([&](std::string& path, const std::string& name) -> std::string {
        askedFor = path;
        defaultName = name;
        if (path.find("outside") != std::string::npos) return "That folder is outside the folders GAIA may use.";
        path = (home.path / (path.empty() ? name : path)).u8string();
        return "";
    });
    const json r = t.reg.executeTool("dump_document", {{"file_name", "finance/q3_report.txt"}});
    ASSERT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(askedFor, "");
    EXPECT_EQ(defaultName, "q3_report_extracted.md");
    EXPECT_TRUE(fs::exists(home.path / "q3_report_extracted.md")) << r.dump();

    const json refused = t.reg.executeTool("dump_document", {{"file_name", "notes.md"}, {"output_path", "outside/n.md"}});
    EXPECT_EQ(refused.value("status", ""), "error") << refused.dump();
    EXPECT_NE(refused.value("error", "").find("outside the folders"), std::string::npos);
    EXPECT_FALSE(fs::exists(home.path / "outside"));
}

TEST(DocumentWatchTest, AWatchedFolderIsBroughtCurrentBeforeEachSearch) {
    TempDir d;
    d.write("leave.txt", "Leave is twenty days a year.");
    d.write("travel.md", "Flights over six hours may be business class.");
    DocumentIndex idx;
    ToolRegistry reg;
    idx.registerTools(reg);
    ASSERT_NE(reg.findTool("add_watch_directory"), nullptr);
    EXPECT_TRUE(reg.findTool("add_watch_directory")->onDemand);
    EXPECT_EQ(reg.findTool("add_watch_directory")->policy, ToolPolicy::ALLOW);

    const json first = reg.executeTool("add_watch_directory", {{"directory", d.path.string()}});
    ASSERT_EQ(first.value("status", ""), "success") << first.dump();
    EXPECT_NE(first.value("message", "").find("Now watching: "), std::string::npos);
    EXPECT_EQ(first["files_indexed"], 2);
    EXPECT_EQ(first["watched_directories"].size(), 1u);
    EXPECT_EQ(idx.files().size(), 2u);

    const json again = reg.executeTool("add_watch_directory", {{"directory", d.path.string()}});
    EXPECT_NE(again.value("message", "").find("Already watching: "), std::string::npos) << again.dump();
    EXPECT_EQ(again["files_indexed"], 0) << "nothing changed, so nothing is read twice";
    EXPECT_EQ(again["watched_directories"].size(), 1u);

    // A new file is found by the next search with no further call.
    d.write("expenses.txt", "Meals are reimbursed up to forty dollars a day.");
    const json hit = reg.executeTool("search_indexed_chunks", {{"pattern", "forty dollars"}});
    EXPECT_EQ(hit["count"], 1) << hit.dump();

    // A changed file is re-read, and its old text is gone.
    const fs::path leave = d.path / "leave.txt";
    std::ofstream(leave) << "Leave is twenty-five days a year.";
    fs::last_write_time(leave, fs::last_write_time(leave) + std::chrono::seconds(5));
    EXPECT_EQ(reg.executeTool("search_indexed_chunks", {{"pattern", "twenty-five days"}})["count"], 1);
    EXPECT_EQ(reg.executeTool("search_indexed_chunks", {{"pattern", "twenty days"}})["count"], 0);

    // A deleted file stops being searched.
    fs::remove(d.path / "travel.md");
    const json listed = reg.executeTool("list_indexed_documents", json::object());
    EXPECT_EQ(listed["documents"].size(), 2u) << listed.dump();
    EXPECT_EQ(listed.dump().find("travel.md"), std::string::npos);
    EXPECT_EQ(reg.executeTool("rag_status", json::object())["watched_directories"].size(), 1u);

    const json missing = reg.executeTool("add_watch_directory", {{"directory", (d.path / "nowhere").string()}});
    EXPECT_EQ(missing.value("status", ""), "error") << missing.dump();
    EXPECT_NE(missing.value("error", "").find("Directory not found"), std::string::npos);
    EXPECT_EQ(idx.watchedDirectories().size(), 1u);
}

TEST(DocumentWatchTest, AWatchKeepsTheReadCheckForFilesThatArriveLater) {
    TempDir d;
    d.write("ok.txt", "An ordinary note.");
    DocumentIndex idx;
    ToolRegistry reg;
    int checks = 0;
    idx.registerTools(reg, [&checks](const std::string& path) {
        ++checks;
        return path.find("private") != std::string::npos ? std::string("That file is outside the folders GAIA may use.")
                                                         : std::string();
    });
    const json first = reg.executeTool("add_watch_directory", {{"directory", d.path.string()}});
    ASSERT_EQ(first.value("status", ""), "success") << first.dump();
    EXPECT_EQ(first["files_indexed"], 1);

    d.write("private_notes.txt", "The door code is 4417.");
    d.write(".env", "API_KEY=sk-not-a-real-key");
    const int before = checks;
    const json hit = reg.executeTool("search_indexed_chunks", {{"pattern", "4417"}});
    EXPECT_EQ(hit["count"], 0) << "a refused file's text is never indexed: " << hit.dump();
    EXPECT_GT(checks, before) << "the file that arrived later was judged";
    EXPECT_EQ(reg.executeTool("search_indexed_chunks", {{"pattern", "sk-not-a-real-key"}})["count"], 0);
    EXPECT_EQ(idx.files().size(), 1u);
    // A refused file is not judged again until it changes.
    const int settled = checks;
    reg.executeTool("search_indexed_chunks", {{"pattern", "note"}});
    EXPECT_EQ(checks, settled);

    const json refused = reg.executeTool("add_watch_directory", {{"directory", (d.path / "private").string()}});
    EXPECT_EQ(refused.value("status", ""), "error") << refused.dump();
    EXPECT_NE(refused.value("error", "").find("outside the folders"), std::string::npos);
}

TEST(DocumentEmbedderChoiceTest, TheEmbedderIsChosenOnceWhenTheFirstFileIsIndexed) {
    TempDir d;
    const std::string a = d.write("a.txt", "Cats sleep most of the day.");
    const std::string b = d.write("b.txt", "Invoices are due in thirty days.");
    int chosen = 0, embedded = 0;
    DocumentIndex idx;
    idx.chooseEmbedderOnFirstIndex([&]() -> DocumentIndex::EmbedderChoice {
        ++chosen;
        return {[&embedded](const std::vector<std::string>& texts) {
                    ++embedded;
                    return std::vector<std::vector<float>>(texts.size(), std::vector<float>{1.0f, 0.5f});
                },
                "embed-test", ""};
    });
    ToolRegistry reg;
    idx.registerTools(reg);
    EXPECT_EQ(chosen, 0) << "nothing is asked until documents are used";
    EXPECT_FALSE(idx.usesEmbeddings());
    EXPECT_NE(reg.executeTool("rag_status", json::object()).value("retrieval", "").find("chosen then"), std::string::npos);

    const json first = reg.executeTool("index_document", {{"path", a}});
    ASSERT_EQ(first.value("status", ""), "success") << first.dump();
    EXPECT_EQ(first.value("retrieval", ""), "hybrid (keyword + embed-test)");
    idx.indexFile(b);
    EXPECT_EQ(chosen, 1);
    EXPECT_TRUE(idx.usesEmbeddings());
    EXPECT_EQ(idx.embeddingModel(), "embed-test");
    const int before = embedded;
    EXPECT_FALSE(idx.query("invoices", 2).empty());
    EXPECT_EQ(embedded, before + 1) << "a search embeds its question";
    EXPECT_EQ(reg.executeTool("rag_status", json::object()).value("embedding_model", ""), "embed-test");
}

TEST(DocumentEmbedderChoiceTest, WithoutAnEmbedderSearchIsKeywordOnlyAndSaysWhy) {
    TempDir d;
    const std::string a = d.write("a.txt", "Invoices are due in thirty days.");
    DocumentIndex missing;
    missing.chooseEmbedderOnFirstIndex([]() -> DocumentIndex::EmbedderChoice {
        return {nullptr, "", "the embedding model embed-test is not downloaded"};
    });
    missing.indexFile(a);
    EXPECT_FALSE(missing.usesEmbeddings());
    EXPECT_EQ(missing.retrievalMode(), "keyword only (the embedding model embed-test is not downloaded)");
    EXPECT_FALSE(missing.query("invoices", 2).empty()) << "keyword search still finds it";

    // The model server cannot be asked: the file is still indexed, and the reason is reported.
    DocumentIndex unreachable;
    int asked = 0;
    unreachable.chooseEmbedderOnFirstIndex([&asked]() -> DocumentIndex::EmbedderChoice {
        ++asked;
        throw std::runtime_error("no answer from http://127.0.0.1:9");
    });
    EXPECT_EQ(unreachable.indexFile(a), 1u);
    unreachable.indexFile(a);
    EXPECT_EQ(asked, 1) << "it is not asked again on every file";
    EXPECT_NE(unreachable.retrievalMode().find("could not be chosen: no answer from http://127.0.0.1:9"), std::string::npos)
        << unreachable.retrievalMode();

    DocumentIndex plain;
    EXPECT_EQ(plain.retrievalMode(), "keyword only (no embedding model configured)");
}

namespace {

const fs::path kScannedInvoice =
    fs::path(GAIA_REPO_FIXTURES_DIR) / "gaia" / "tiers_documents" / "scanned_invoice.pdf";

// A PDF whose pages are given as (page text, picture filter): "" text draws nothing, and a
// filter of "" stores a plain gray picture, "none" no picture, anything else that codec.
std::string scanPdf(const std::vector<std::pair<std::string, std::string>>& pages) {
    std::vector<std::string> objects = {"<< /Type /Catalog /Pages 2 0 R >>", ""};
    std::string kids;
    const auto stream = [](const std::string& data, const std::string& dict) {
        return "<< /Length " + std::to_string(data.size()) + dict + " >>\nstream\n" + data + "\nendstream";
    };
    objects.push_back("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>");
    for (const auto& [text, filter] : pages) {
        const size_t page = objects.size() + 1, content = page + 1, picture = page + 2;
        kids += std::to_string(page) + " 0 R ";
        std::string resources = "/Font << /F1 3 0 R >>";
        if (filter != "none") resources += " /XObject << /Im0 " + std::to_string(picture) + " 0 R >>";
        objects.push_back("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << " + resources +
                          " >> /Contents " + std::to_string(content) + " 0 R >>");
        // Sixty characters a line, so a long text stays on the page.
        std::string drawn = text.empty() ? "" : "BT /F1 10 Tf 14 TL 40 700 Td ";
        for (size_t at = 0; at < text.size(); at += 60) drawn += "(" + text.substr(at, 60) + ") Tj T* ";
        objects.push_back(stream(text.empty() ? "" : drawn + "ET", ""));
        objects.push_back(stream(std::string(80 * 80, '\xEE'),
                                 " /Type /XObject /Subtype /Image /Width 80 /Height 80 /ColorSpace /DeviceGray "
                                 "/BitsPerComponent 8" + (filter.empty() || filter == "none" ? "" : " /Filter /" + filter)));
    }
    objects[1] = "<< /Type /Pages /Kids [" + kids + "] /Count " + std::to_string(pages.size()) + " >>";
    std::string pdf = "%PDF-1.4\n";
    std::vector<size_t> offsets;
    for (size_t i = 0; i < objects.size(); ++i) {
        offsets.push_back(pdf.size());
        pdf += std::to_string(i + 1) + " 0 obj\n" + objects[i] + "\nendobj\n";
    }
    const size_t xref = pdf.size();
    pdf += "xref\n0 " + std::to_string(objects.size() + 1) + "\n0000000000 65535 f \n";
    for (size_t off : offsets) {
        char line[24];
        std::snprintf(line, sizeof line, "%010zu 00000 n \n", off);
        pdf += line;
    }
    return pdf + "trailer\n<< /Size " + std::to_string(objects.size() + 1) + " /Root 1 0 R >>\nstartxref\n" +
           std::to_string(xref) + "\n%%EOF\n";
}

std::string writeBytes(const TempDir& d, const std::string& name, const std::string& bytes) {
    const fs::path p = d.path / name;
    std::ofstream(p, std::ios::binary) << bytes;
    return p.string();
}

}  // namespace

TEST(DocumentScanTest, AScannedPdfIsRefusedWithoutAReaderAndIndexedWithOne) {
    DocumentIndex plain;
    try {
        plain.indexFile(kScannedInvoice.string());
        FAIL() << "a scan has nothing to index without a reader";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("no text layer"), std::string::npos) << e.what();
    }

    DocumentIndex idx;
    std::vector<DocumentIndex::PagePicture> seen;
    idx.setPageReader([&seen](const DocumentIndex::PagePicture& picture) {
        seen.push_back(picture);
        return std::string("INVOICE 4471\n\nTotal due: 1,250.00 to Northwind Traders");
    });
    ToolRegistry reg;
    idx.registerTools(reg);
    const json r = reg.executeTool("index_document", {{"path", kScannedInvoice.string()}});
    ASSERT_EQ(r.value("status", ""), "success") << r.dump();
    ASSERT_EQ(seen.size(), 1u);
    EXPECT_EQ(seen[0].mime, "image/png");
    EXPECT_EQ(seen[0].bytes.compare(0, 4, "\x89PNG"), 0);
    EXPECT_EQ(seen[0].file, "scanned_invoice.pdf");
    EXPECT_EQ(seen[0].page, 1);
    EXPECT_EQ(r["indexed"][0]["pages_read_from_pictures"], json::array({1})) << r.dump();
    EXPECT_FALSE(r["indexed"][0].contains("pages_not_read"));
    const auto hits = idx.query("total due Northwind", 3);
    ASSERT_FALSE(hits.empty());
    EXPECT_EQ(hits[0].chunk.page, 1);
    EXPECT_NE(hits[0].chunk.text.find("1,250.00"), std::string::npos);

    // One model call a page: reading it again for an export or a summary reuses the text.
    const auto again = idx.readPages(kScannedInvoice.string());
    ASSERT_EQ(again.size(), 1u);
    EXPECT_NE(again[0].second.find("INVOICE 4471"), std::string::npos);
    EXPECT_EQ(seen.size(), 1u);
}

TEST(DocumentScanTest, AScanThatCannotBeReadSaysWhy) {
    const auto whyFor = [](DocumentIndex::PageReader reader) -> std::string {
        DocumentIndex idx;
        idx.setPageReader(std::move(reader));
        try {
            idx.indexFile(kScannedInvoice.string());
        } catch (const std::runtime_error& e) {
            return e.what();
        }
        return "";
    };
    const std::string failed = whyFor([](const DocumentIndex::PagePicture&) -> std::string {
        throw std::runtime_error("The model tiny-text can't read images.");
    });
    EXPECT_NE(failed.find("could not be read as pictures: The model tiny-text can't read images."), std::string::npos)
        << failed;
    const std::string silent = whyFor([](const DocumentIndex::PagePicture&) { return std::string("  \n"); });
    EXPECT_NE(silent.find("the vision model found no text on it"), std::string::npos) << silent;
}

TEST(DocumentScanTest, OnlyPicturePagesAreReadAndUnreadPagesAreReported) {
    TempDir d;
    const std::string body(260, 'a');
    // Page 1 has its own text, 2 and 4 are scans, 3 is a scan in a codec GAIA can't decode, 5 is blank.
    const std::string file = writeBytes(
        d, "mixed.pdf", scanPdf({{"Minutes " + body, ""}, {"", ""}, {"", "JBIG2Decode"}, {"", ""}, {"", "none"}}));
    DocumentIndex idx;
    std::vector<int> asked;
    idx.setPageReader([&asked](const DocumentIndex::PagePicture& picture) {
        asked.push_back(picture.page);
        return "Scanned words of page " + std::to_string(picture.page);
    });
    ToolRegistry reg;
    idx.registerTools(reg);
    const json r = reg.executeTool("index_document", {{"path", file}});
    ASSERT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(asked, (std::vector<int>{2, 4})) << "a page with its own text is not sent to the model";
    const json& entry = r["indexed"][0];
    EXPECT_EQ(entry["pages_read_from_pictures"], json::array({2, 4})) << r.dump();
    EXPECT_EQ(entry["pages_not_read"], json::array({3})) << r.dump();
    EXPECT_NE(entry.value("pages_not_read_why", "").find("JBIG2Decode"), std::string::npos) << r.dump();
    const auto pages = idx.readPages(file);
    ASSERT_EQ(pages.size(), 3u);
    EXPECT_EQ(pages[1].first, 2);
    EXPECT_EQ(pages[2].second, "Scanned words of page 4");
}

TEST(DocumentScanTest, AModelThatKeepsFailingIsNotAskedForEveryPageAndAStopIsAStop) {
    TempDir d;
    const std::string body(260, 'a');
    const std::string file =
        writeBytes(d, "long.pdf", scanPdf({{"Cover " + body, ""}, {"", ""}, {"", ""}, {"", ""}, {"", ""}}));
    DocumentIndex idx;
    int calls = 0;
    idx.setPageReader([&calls](const DocumentIndex::PagePicture&) -> std::string {
        ++calls;
        throw std::runtime_error("Image analysis with vision-x failed: HTTP 500.");
    });
    EXPECT_EQ(idx.indexFile(file), 1u) << "the page with text is still indexed";
    EXPECT_EQ(calls, 2) << "two failures with nothing read end the attempts";
    const auto report = idx.pageReadReport(file);
    EXPECT_EQ(report.unreadPages, (std::vector<int>{2, 3, 4, 5}));
    EXPECT_NE(report.why.find("HTTP 500"), std::string::npos) << report.why;

    DocumentIndex stopped;
    bool stop = false;
    int read = 0;
    stopped.setPageReader(
        [&](const DocumentIndex::PagePicture&) {
            ++read;
            stop = true;
            return std::string("words");
        },
        [&stop] { return stop; });
    EXPECT_THROW(stopped.indexFile(file), std::runtime_error);
    EXPECT_EQ(read, 1);
    EXPECT_TRUE(stopped.files().empty());
}
