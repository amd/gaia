// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <gaia/chunking.h>
#include <gaia/document_index.h>
#include <gaia/file_tools.h>
#include <gaia/process.h>
#include <gaia/tool_registry.h>

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <chrono>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <future>
#include <limits>
#include <random>
#include <thread>

#include "../agents/gaiacpp/document_owner.h"
#include "document_coordinator.h"
#include "document_grant.h"
#include "document_preparation.h"
#include "support/env.h"
#include "support/library_upload.h"
#include "support/mock_llm_server.h"
#include "support/pdf_with_blank_pages.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

struct TempDir {
    fs::path path;
    explicit TempDir(const fs::path& base = fs::temp_directory_path()) {
        std::mt19937_64 rng(std::random_device{}());
        path = base / ("gaia-docidx-" + std::to_string(rng()));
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

// Puts a folder first on PATH for one test, and restores PATH after.
struct PathPrefix {
    std::string saved = std::getenv("PATH") ? std::getenv("PATH") : "";
    explicit PathPrefix(const fs::path& dir) {
        setenv("PATH", (dir.string() + ":" + saved).c_str(), 1);
    }
    ~PathPrefix() { setenv("PATH", saved.c_str(), 1); }
};
#endif

const fs::path kNorthwind =
    fs::path(GAIA_REPO_FIXTURES_DIR) / "gaia" / "tiers_documents" / "northwind_annual_report.pdf";

using Preparation = gaia::detail::DocumentPreparation;
const auto allowDocument = [](const std::string&) { return std::string(); };

}  // namespace

TEST(DocumentIndexTest, SettingsSecretsNeverReachEmbeddingsOrSearchResults) {
    std::ifstream in(fs::path(GAIA_REPO_FIXTURES_DIR) / "config_secret_cases.json");
    ASSERT_TRUE(in);
    const json fixture = json::parse(in);
    TempDir d;
    for (const auto& suffix : fixture.at("extensions")) {
        const std::string file = d.write("app" + suffix.get<std::string>(),
                                         "server.port=8443\ndb.password=fixture-blue\n"
                                         "password:\n  fixture:blue\npassword:\n  Zml4dHVyZQ==\n"
                                         "- {name: DB_PASSWORD, kind: text, value: fixture-green}\n");
        SCOPED_TRACE(file);
        std::vector<std::string> sent;
        DocumentIndex idx([&sent](const std::vector<std::string>& texts) {
            sent.insert(sent.end(), texts.begin(), texts.end());
            return letterEmbed(texts);
        }, "letters");
        ASSERT_GT(idx.indexFile(file), 0u);
        ASSERT_FALSE(sent.empty());
        for (const auto& text : sent) {
            for (const auto* secret : {"fixture-blue", "fixture:blue", "Zml4dHVyZQ==", "fixture-green"}) {
                EXPECT_EQ(text.find(secret), std::string::npos);
            }
        }
        const auto hits = idx.query("password", 1);
        ASSERT_EQ(hits.size(), 1u);
        EXPECT_NE(hits[0].chunk.text.find("db.password=[redacted]"), std::string::npos);
        EXPECT_NE(hits[0].chunk.text.find("8443"), std::string::npos);
        EXPECT_EQ(hits[0].chunk.text.find("fixture-blue"), std::string::npos);
    }
}

TEST(DocumentIndexTest, WatchedFolderTracksChangesAndEnforcesReadScope) {
    TempDir d;
    d.write("lease.txt", "twenty");
    DocumentIndex idx;
    const auto first = idx.watchDirectory(d.path.string(), [](const std::string& path) {
        return path.find("private.txt") != std::string::npos ? "Not allowed" : "";
    });
    ASSERT_EQ(first.added.size(), 1u);
    EXPECT_TRUE(idx.refreshWatched().empty());
    d.write("private.txt", "secret");
    d.write("news.txt", "update");
    const auto lease = d.path / "lease.txt";
    const auto oldTime = fs::last_write_time(lease);
    d.write("lease.txt", "thirty");
    fs::last_write_time(lease, oldTime + std::chrono::seconds(2));
    const auto changed = idx.refreshWatched();
    EXPECT_EQ(changed.updated.size(), 1u);
    EXPECT_EQ(changed.added.size(), 1u);
    EXPECT_EQ(changed.failed.size(), 1u);
    EXPECT_TRUE(idx.query("secret").empty());
    EXPECT_TRUE(idx.query("twenty").empty());
    EXPECT_FALSE(idx.query("thirty").empty());
    fs::remove(lease);
    EXPECT_EQ(idx.refreshWatched().removed.size(), 1u);
    EXPECT_TRUE(idx.query("thirty").empty());
}

TEST(DocumentIndexTest, WatchRechecksUnchangedFilesAfterRevocationAndRestoration) {
    TempDir d;
    const auto file = d.write("report.txt", "zebras");
    bool grant = true;
    DocumentIndex idx;
    idx.watchDirectory(d.path.string(), [&](const std::string& name) {
        return name == file && !grant ? "Revoked" : "";
    }, true);
    ASSERT_FALSE(idx.query("zebras").empty());
    grant = false;
    EXPECT_EQ(idx.refreshWatched().failed.size(), 1u);
    EXPECT_TRUE(idx.query("zebras").empty());
    grant = true;
    EXPECT_EQ(idx.refreshWatched().added.size(), 1u);
    EXPECT_FALSE(idx.query("zebras").empty());
    idx.clearChatWatches();
    EXPECT_TRUE(idx.watchedDirectories().empty());
    EXPECT_TRUE(idx.query("zebras").empty());
}

TEST(DocumentIndexTest, StopWatchingFreezesExistingFilesAndDoesNotAddNewOnes) {
    TempDir folder;
    const auto pin = folder.write("pin.txt", "orchards");
    DocumentIndex idx;
    idx.watchDirectory(folder.path.string());
    ASSERT_FALSE(idx.query("orchards").empty());
    idx.stopWatching();
    idx.stopWatching();
    fs::remove(pin);
    folder.write("other.txt", "meadows");
    EXPECT_TRUE(idx.refreshWatched().empty());
    EXPECT_TRUE(idx.watchedDirectories().empty());
    EXPECT_FALSE(idx.query("orchards").empty());
    EXPECT_TRUE(idx.query("meadows").empty());
}

#ifdef _WIN32
TEST(DocumentIndexTest, ReplacingTheSameFileWithDifferentCaseDropsTheOldRevision) {
    TempDir folder;
    const auto file = folder.write("sales.txt", "orchards");
    const auto alternate = (folder.path / "SALES.txt").u8string();
    DocumentIndex idx;
    idx.indexFile(file);
    folder.write("sales.txt", "meadows");
    idx.indexFile(alternate);
    EXPECT_EQ(idx.files().size(), 1u);
    EXPECT_TRUE(idx.query("orchards").empty());
    EXPECT_FALSE(idx.query("meadows").empty());
    EXPECT_EQ(idx.passages(file), idx.passages(alternate));
    idx.removeFile(file);
    EXPECT_TRUE(idx.files().empty());
}
#endif

TEST(DocumentIndexTest, ClearingChatWatchesKeepsStartupWatchesAndExplicitFiles) {
    TempDir launch, chat;
    launch.write("reference.txt", "orchards");
    const auto pinned = chat.write("attached.txt", "apricots");
    chat.write("draft.txt", "pistachios");
    DocumentIndex idx;
    idx.watchDirectory(launch.path.string());
    idx.indexFile(pinned);
    idx.watchDirectory(chat.path.string(), {}, true);
    idx.watchDirectory(chat.path.string(), {}, true);
    EXPECT_EQ(idx.watchedDirectories().size(), 2u);
    idx.clearChatWatches();
    EXPECT_EQ(idx.watchedDirectories().size(), 1u);
    EXPECT_TRUE(idx.query("pistachios").empty());
    EXPECT_FALSE(idx.query("apricots").empty());
    EXPECT_FALSE(idx.query("orchards").empty());
    launch.write("new.txt", "meadows");
    chat.write("ignored.txt", "mustard");
    EXPECT_EQ(idx.refreshWatched().added.size(), 1u);
    EXPECT_FALSE(idx.query("meadows").empty());
    EXPECT_TRUE(idx.query("mustard").empty());
}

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

// Word ids freed by a removed file are reused, so an index that lost and gained files must
// still answer exactly as one built from the files it ends up with.
TEST(DocumentIndexTest, AnIndexThatLostAndGainedFilesAnswersAsAFreshOne) {
    TempDir d;
    const auto words = [](int seed, int n) {
        std::string out;
        for (int i = 0; i < n; ++i) out += "w" + std::to_string((seed * 31 + i * i * 7) % 97) + (i % 12 == 11 ? ". " : " ");
        return out;
    };
    std::vector<std::string> files;
    for (int i = 0; i < 6; ++i) files.push_back(d.write("f" + std::to_string(i) + ".txt", "only" + std::to_string(i) + " " + words(i, 900)));

    DocumentIndex used;
    for (int i : {0, 1, 2, 3}) used.indexFile(files[i]);
    used.removeFile(files[0]);
    used.removeFile(files[2]);
    used.indexFile(files[4]);
    used.removeFile(files[1]);
    used.indexFile(files[5]);
    DocumentIndex fresh;
    for (int i : {3, 4, 5}) fresh.indexFile(files[i]);

    EXPECT_EQ(used.files(), fresh.files());
    for (const std::string gone : {"only0", "only1", "only2"}) EXPECT_TRUE(used.query(gone, 5).empty()) << gone;
    for (const std::string q : {"only3", "only4 w7", "only5", "w1 w2 w3", "w40 w41 w96", "w12 nothing"}) {
        const auto a = used.query(q, 5), b = fresh.query(q, 5);
        ASSERT_EQ(a.size(), b.size()) << q;
        ASSERT_FALSE(a.empty()) << q;
        for (size_t i = 0; i < a.size(); ++i) {
            EXPECT_EQ(a[i].chunk.text, b[i].chunk.text) << q;
            EXPECT_DOUBLE_EQ(a[i].score, b[i].score) << q;
        }
    }
    used.clear();
    EXPECT_TRUE(used.query("w1", 5).empty());
    used.indexFile(files[0]);
    EXPECT_FALSE(used.query("only0", 5).empty());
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

TEST(DocumentIndexTest, AnOverflowingNormalizationCannotReplaceOrEvictAFile) {
    TempDir d;
    const auto a = d.write("a.txt", "alpha original");
    const auto b = d.write("b.txt", "bravo original");
    const auto c = d.write("c.txt", "charlie new");
    std::vector<float> vector{1.f, 0.f};
    DocumentIndex idx([&](const auto& texts) {
        return std::vector<std::vector<float>>(texts.size(), vector);
    }, "test", {}, true);
    idx.setCapacity(2, 0);
    idx.indexFile(a);
    idx.indexFile(b);
    const auto files = idx.files();
    const auto first = idx.exportRevision(a), second = idx.exportRevision(b);

    // The reciprocal of this nonzero length overflows a float. Storing it
    // used to break the next rebuild, even when removing a different file.
    vector[0] = std::numeric_limits<float>::denorm_min();
    d.write("a.txt", "alpha replacement");
    ASSERT_THROW(idx.indexFile(a), std::runtime_error);
    ASSERT_THROW(idx.indexFile(c), std::runtime_error);
    EXPECT_THROW(Preparation::prepare(idx, c, allowDocument), std::runtime_error);
    EXPECT_EQ(idx.files(), files);
    EXPECT_EQ(idx.exportText(a, first), "alpha original");
    EXPECT_EQ(idx.exportText(b, second), "bravo original");

    vector[0] = 1.f;
    idx.removeFile(b);
    EXPECT_EQ(idx.files().size(), 1u);
    EXPECT_EQ(idx.exportRevision(a), first);
    EXPECT_THROW(idx.exportText(b, second), std::invalid_argument);
    const auto hits = idx.query("alpha");
    ASSERT_EQ(hits.size(), 1u);
    EXPECT_EQ(hits.front().chunk.text, "alpha original");

    // Rebuilding down to zero rows must still retain the model's dimension.
    idx.removeFile(a);
    vector.push_back(0.f);
    EXPECT_THROW(idx.indexFile(c), std::runtime_error);
    EXPECT_TRUE(idx.files().empty());
}

TEST(DocumentIndexTest, OnePreparationMatchesColdSearchInIndependentChats) {
    TempDir d;
    std::string table = "Year Amber Juniper\n";
    for (int year = 1980; year < 2025; ++year) table += std::to_string(year) + " 541 368\n";
    const auto file = d.write("inventory.txt", table + "2025 173 8610\n");
    const auto other = d.write("other.txt", "juniper outside the table");
    const auto old = d.write("old.txt", "unrelated words whose IDs can be reused");
    const ChunkingConfig config{32, 2};
    for (bool hybrid : {false, true}) {
        size_t calls = 0;
        const auto count = [&calls](const auto& texts) {
            ++calls;
            return letterEmbed(texts);
        };
        const EmbedFunction embed = hybrid ? EmbedFunction(count) : EmbedFunction{};
        const std::string model = hybrid ? "letters" : "";
        Preparation::File prepared;
        {
            DocumentIndex reader(embed, model, config, true);
            prepared = Preparation::prepare(reader, file, allowDocument);
            EXPECT_TRUE(reader.files().empty());
            EXPECT_EQ(calls, hybrid ? 1u : 0u);
        }
        DocumentIndex cold(embed, model, config, true), first(embed, model, config, true),
            second(embed, model, config, true);
        first.indexFile(old);
        first.removeFile(old);
        cold.indexFile(other);
        first.indexFile(other);
        const auto chunks = cold.indexFile(file);
        ASSERT_GT(chunks, 1u);
        const auto before = calls;
        std::vector<std::string> evicted;
        EXPECT_EQ(Preparation::install(first, file, prepared, allowDocument, evicted), chunks);
        EXPECT_EQ(Preparation::install(second, file, prepared, allowDocument, evicted), chunks);
        EXPECT_EQ(calls, before);
        EXPECT_TRUE(evicted.empty());
        prepared.reset();
        EXPECT_EQ(cold.passages(file), first.passages(file));
        ASSERT_EQ(first.passages(file), second.passages(file));
        const auto passages = second.passages(file);
        ASSERT_EQ(passages.size(), chunks);
        EXPECT_EQ(passages.back().find("Year Amber Juniper"), 0u);
        EXPECT_NE(passages.back().find("2025 173 8610"), std::string::npos);
        const auto a = cold.query("Juniper 8610", 12), b = first.query("Juniper 8610", 12);
        ASSERT_FALSE(a.empty());
        ASSERT_EQ(a.size(), b.size());
        for (size_t i = 0; i < a.size(); ++i) {
            EXPECT_EQ(a[i].chunk.file, b[i].chunk.file);
            EXPECT_EQ(a[i].chunk.page, b[i].chunk.page);
            EXPECT_EQ(a[i].chunk.text, b[i].chunk.text);
            EXPECT_DOUBLE_EQ(a[i].score, b[i].score);
        }
        const auto revision = first.exportRevision(file);
        EXPECT_NE(revision, second.exportRevision(file));
        first.removeFile(file);
        EXPECT_THROW(first.exportText(file, revision), std::invalid_argument);
        EXPECT_EQ(second.exportText(file, second.exportRevision(file)),
                  cold.exportText(file, cold.exportRevision(file)));
        EXPECT_EQ(first.files().count(other), 1u);
    }
}

TEST(DocumentIndexTest, PreparedPdfPreservesExportAndPageCoverage) {
    TempDir d;
    const auto file = (d.path / "mixed.pdf").string();
    std::ofstream(file, std::ios::binary) << test::pdfWithBlankPages();
    DocumentIndex cold({}, "", {}, true), target({}, "", {}, true);
    cold.indexFile(file);
    std::vector<std::string> evicted;
    Preparation::install(target, file, Preparation::prepare(cold, file, allowDocument), allowDocument, evicted);
    const auto a = cold.exportRevision(file), b = target.exportRevision(file);
    const auto text = cold.exportText(file, a);
    ASSERT_EQ(target.exportText(file, b), text);
    EXPECT_EQ(target.pagesWithoutText(file), (std::vector<int>{2, 3, 5}));
    const auto split = text.find("dollars");
    ASSERT_NE(split, std::string::npos);
    for (size_t bytes : {size_t{0}, split, split + 7, text.size()}) {
        const auto expected = cold.pageCoverage(file, a, bytes);
        const auto actual = target.pageCoverage(file, b, bytes);
        EXPECT_EQ(actual.covered, expected.covered);
        EXPECT_EQ(actual.partial, expected.partial);
        EXPECT_EQ(actual.missing, expected.missing);
        EXPECT_EQ(actual.withoutText, "2-3, 5");
    }
}

TEST(DocumentIndexTest, PreparedContentCarriesNeitherAccessNorARevisionGrant) {
    TempDir d;
    const auto file = d.write("report.txt", "earlier 7842");
    const auto other = d.write("other.txt", "unrelated");
    DocumentIndex target({}, "", {}, true);
    target.indexFile(file);
    const auto revision = target.exportRevision(file);
    d.write("report.txt", "updated 6531");
    const auto denied = [](const std::string&) { return "No longer attached"; };
    EXPECT_THROW(Preparation::prepare(target, file, {}), std::invalid_argument);
    EXPECT_THROW(Preparation::prepare(target, file, denied), std::runtime_error);
    EXPECT_THROW(Preparation::prepare(target, d.write(".env", "private"), allowDocument), std::runtime_error);
    const auto size = fs::file_size(fs::u8path(file));
    auto prepared = Preparation::prepare(target, file, allowDocument);
    std::vector<std::string> evicted;
    EXPECT_THROW(Preparation::install(target, file, {}, allowDocument, evicted), std::invalid_argument);
    EXPECT_THROW(Preparation::install(target, file, prepared, {}, evicted), std::invalid_argument);
    EXPECT_THROW(Preparation::install(target, file, prepared, denied, evicted), std::runtime_error);
    EXPECT_THROW(Preparation::install(target, other, prepared, allowDocument, evicted), std::invalid_argument);
    d.write("report.txt", "newer revision 4107");
    const auto invalidated = [&](const std::string& path) {
        EXPECT_EQ(path, file);
        EXPECT_EQ(target.exportRevision(file), revision);  // Authorization must run outside the index lock.
        prepared.reset();
        return fs::file_size(fs::u8path(path)) == size ? "" : "File changed during preparation";
    };
    EXPECT_THROW(Preparation::install(target, file, prepared, invalidated, evicted), std::runtime_error);
    EXPECT_FALSE(prepared);
    EXPECT_TRUE(evicted.empty());
    EXPECT_EQ(target.exportText(file, revision), "earlier 7842");
    EXPECT_TRUE(target.query("6531").empty());
}

TEST(DocumentIndexTest, IncompatiblePreparationNeverReplacesOrEvicts) {
    TempDir d;
    const auto file = d.write("record.txt", "original 4861");
    DocumentIndex target(letterEmbed, "letters", {20, 0}, true);
    target.setCapacity(1, 1);
    target.indexFile(file);
    const auto revision = target.exportRevision(file);
    std::vector<std::string> evicted;
    const auto install = [&](const DocumentIndex& reader, const std::string& path) {
        const auto prepared = Preparation::prepare(reader, path, allowDocument);
        return Preparation::install(target, path, prepared, allowDocument, evicted);
    };
    const auto other = d.write("other.txt", "new file");
    EXPECT_THROW(Preparation::prepare(DocumentIndex(letterEmbed), other, allowDocument), std::invalid_argument);
    EXPECT_THROW(install(DocumentIndex({}, "", {20, 0}, true), other), std::invalid_argument);
    EXPECT_THROW(install(DocumentIndex(letterEmbed, "different", {20, 0}, true), other), std::invalid_argument);
    EXPECT_THROW(install(DocumentIndex(letterEmbed, "letters", {21, 0}, true), other), std::invalid_argument);
    EXPECT_THROW(install(DocumentIndex(letterEmbed, "letters", {20, 1}, true), other), std::invalid_argument);
    EXPECT_THROW(install(DocumentIndex(letterEmbed, "letters", {20, 0}, false), other), std::invalid_argument);
    const auto narrower = [](const auto& texts) {
        return std::vector<std::vector<float>>(texts.size(), {1.f, 0.f});
    };
    try {
        install(DocumentIndex(narrower, "letters", {20, 0}, true), other);
        FAIL() << "Wrong vector dimension was accepted";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("the file was not re-indexed"), std::string::npos);
        EXPECT_NE(std::string(e.what()).find("embedding model letters"), std::string::npos);
    }
    const std::string paragraph(100, 'x');
    d.write("record.txt", paragraph + "\n\n" + paragraph);
    EXPECT_THROW(install(DocumentIndex(letterEmbed, "letters", {20, 0}, true), file), std::runtime_error);
    EXPECT_TRUE(evicted.empty());
    EXPECT_EQ(target.exportText(file, revision), "original 4861");
    EXPECT_EQ(target.files().count(other), 0u);
}

TEST(DocumentIndexTest, PreparedInstallUsesDestinationRecencyAndRevokesReplacedExports) {
    TempDir d;
    const auto first = d.write("one.txt", "first");
    const auto second = d.write("two.txt", "second");
    const auto third = d.write("three.txt", "third");
    DocumentIndex target({}, "", {}, true), reader({}, "", {}, true);
    target.setCapacity(2, 2);
    target.indexFile(first);
    target.indexFile(second);
    const auto old = target.exportRevision(second);
    ASSERT_FALSE(target.query("first").empty());
    std::vector<std::string> evicted;
    const auto prepared = Preparation::prepare(reader, third, allowDocument);
    Preparation::install(target, third, prepared, allowDocument, evicted);
    ASSERT_EQ(evicted, (std::vector<std::string>{second}));
    EXPECT_THROW(target.exportText(second, old), std::invalid_argument);
    const auto previous = target.exportRevision(third);
    Preparation::install(target, third, prepared, allowDocument, evicted);
    EXPECT_THROW(target.exportText(third, previous), std::invalid_argument);
    EXPECT_EQ(evicted.size(), 1u);
    EXPECT_EQ(target.files().count(first), 1u);
}

namespace {
using Coordinator = gaia::detail::DocumentCoordinator;
using JobState = Coordinator::State;

// Every wait has a deadline, including when an earlier assertion aborts the test.
auto stopIfStuck() {
    return [end = std::chrono::steady_clock::now() + std::chrono::seconds(5)] {
        return std::chrono::steady_clock::now() >= end;
    };
}

bool reaches(Coordinator& queue, const Coordinator::Ticket& ticket, JobState state) {
    const auto stop = stopIfStuck();
    while (!stop()) {
        if (queue.status(ticket).state == state) return true;
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    return false;
}

struct FirstBatch {
    std::atomic<int> calls{0};
    std::promise<void> entered, release;
    std::shared_future<void> gate = release.get_future().share();

    auto embed(const std::vector<std::string>& texts) {
        if (++calls == 1) {
            entered.set_value();
            if (gate.wait_for(std::chrono::seconds(10)) != std::future_status::ready)
                throw std::runtime_error("Timed out waiting for the test to release the first batch");
        }
        return letterEmbed(texts);
    }

    bool started() { return entered.get_future().wait_for(std::chrono::seconds(5)) == std::future_status::ready; }
};
}  // namespace

TEST(DocumentIndexTest, AStoppedChatDoesNotCancelAnotherChatsReadOfTheSameFile) {
    TempDir d;
    const auto file = d.write("same.txt", "read just once");
    FirstBatch batch;
    std::atomic<bool> attached{true};
    Coordinator queue({}, [&](const auto& texts) { return batch.embed(texts); }, "letters");
    const auto upload = queue.submit(file, 1, [&](const std::string&) { return attached ? "" : "Detached"; });
    ASSERT_TRUE(batch.started());
    const auto progress = queue.status(upload);
    EXPECT_EQ(progress.stage, "embedding");
    EXPECT_EQ(progress.done, 0u);
    EXPECT_EQ(progress.total, 1u);
    Coordinator::Turn turn(queue);
    const auto first = queue.submit(file, 1, allowDocument);
    const auto second = queue.submit(file, 1, allowDocument);
    DocumentIndex a(letterEmbed, "letters", {}, true), b(letterEmbed, "letters", {}, true);
    std::vector<std::string> evicted;
    int polls = 0;
    EXPECT_THROW(queue.install(first, a, file, 1, allowDocument, evicted, [&] { return ++polls >= 2; }),
                 std::runtime_error);
    EXPECT_EQ(queue.status(first).state, JobState::Cancelled);
    EXPECT_TRUE(a.files().empty());
    attached = false;
    batch.release.set_value();
    EXPECT_EQ(queue.install(second, b, file, 1, allowDocument, evicted, stopIfStuck()), 1u);
    EXPECT_EQ(queue.status(second).state, JobState::Ready);
    attached = true;
    EXPECT_EQ(queue.status(upload).state, JobState::Cancelled);
    const auto third = queue.submit(file, 1, allowDocument);
    EXPECT_EQ(queue.install(third, a, file, 1, allowDocument, evicted, stopIfStuck()), 1u);
    EXPECT_EQ(batch.calls.load(), 1);
    a.removeFile(file);
    EXPECT_EQ(b.exportText(file, b.exportRevision(file)), "read just once");
}

TEST(DocumentIndexTest, CancellingTheLastRequestReachesTheWorkersCommandScope) {
    TempDir d;
    const auto file = d.write("long.txt", "work in progress");
    std::promise<void> entered;
    std::promise<bool> cancelled;
    Coordinator queue({}, [&](const auto& texts) {
        entered.set_value();
        const auto stop = stopIfStuck();
        while (!CommandCancelScope::requested() && !stop())
            std::this_thread::sleep_for(std::chrono::milliseconds(5));
        cancelled.set_value(CommandCancelScope::requested());
        return letterEmbed(texts);
    }, "letters");
    const auto ticket = queue.submit(file, 1, allowDocument);
    ASSERT_EQ(entered.get_future().wait_for(std::chrono::seconds(5)), std::future_status::ready);
    queue.cancel(ticket);
    auto result = cancelled.get_future();
    ASSERT_EQ(result.wait_for(std::chrono::seconds(5)), std::future_status::ready);
    EXPECT_TRUE(result.get());
    EXPECT_EQ(queue.status(ticket).state, JobState::Cancelled);
}

TEST(DocumentIndexTest, WaitingForOneDocumentDoesNotResumeUnrelatedWorkDuringAChat) {
    TempDir d;
    const auto a = d.write("active.txt", "background");
    const auto b = d.write("wanted.txt", "needed now");
    const auto c = d.write("later.txt", "later");
    FirstBatch batch;
    Coordinator queue({}, [&](const auto& texts) { return batch.embed(texts); }, "letters");
    const auto active = queue.submit(a, 1, allowDocument);
    ASSERT_TRUE(batch.started());
    Coordinator::Ticket later;
    {
        Coordinator::Turn turn(queue);
        later = queue.submit(c, 1, allowDocument);
        const auto wanted = queue.submit(b, 1, allowDocument);
        batch.release.set_value();
        ASSERT_TRUE(reaches(queue, active, JobState::Paused));
        DocumentIndex target(letterEmbed, "letters", {}, true);
        std::vector<std::string> evicted;
        ASSERT_EQ(queue.install(wanted, target, b, 1, allowDocument, evicted, stopIfStuck()), 1u);
        EXPECT_EQ(queue.status(active).state, JobState::Paused);
        EXPECT_EQ(queue.status(later).state, JobState::Queued);
        // The paused job is promoted in place, without repeating its first embedding.
        ASSERT_EQ(queue.install(active, target, a, 1, allowDocument, evicted, stopIfStuck()), 1u);
        EXPECT_EQ(batch.calls.load(), 2);
        EXPECT_EQ(queue.status(later).state, JobState::Queued);
    }
    EXPECT_TRUE(reaches(queue, later, JobState::Ready));
    EXPECT_EQ(batch.calls.load(), 3);
}

TEST(DocumentIndexTest, StoppingAPriorityReadLeavesRoomForTheNextQuestion) {
    TempDir d;
    const auto a = d.write("upload.txt", "still attached");
    const auto b = d.write("wanted.txt", "needed now");
    FirstBatch batch;
    Coordinator queue({}, [&](const auto& texts) { return batch.embed(texts); }, "letters");
    Coordinator::Ticket upload;
    {
        Coordinator::Turn turn(queue);
        upload = queue.submit(a, 1, allowDocument);
        const auto first = queue.submit(a, 1, allowDocument);
        DocumentIndex target(letterEmbed, "letters", {}, true);
        std::vector<std::string> evicted;
        bool waiting = false, started = false;
        const auto stop = [&] {
            if (!waiting) {
                waiting = true;
                return false;
            }
            started = batch.started();
            return true;
        };
        EXPECT_THROW(queue.install(first, target, a, 1, allowDocument, evicted, stop), std::runtime_error);
        batch.release.set_value();
        ASSERT_TRUE(started);
        ASSERT_TRUE(reaches(queue, upload, JobState::Queued));
        const auto next = queue.submit(b, 1, allowDocument);
        ASSERT_EQ(queue.install(next, target, b, 1, allowDocument, evicted, stopIfStuck()), 1u);
        EXPECT_EQ(queue.status(upload).state, JobState::Queued);
        EXPECT_EQ(target.files().count(a), 0u);
    }
    EXPECT_TRUE(reaches(queue, upload, JobState::Ready));
}

TEST(DocumentIndexTest, SharingAJobDoesNotShareAGrantOrAProvider) {
    TempDir d;
    const auto file = d.write("record.txt", "earlier");
    DocumentIndex target(letterEmbed, "letters", {}, true);
    target.indexFile(file);
    const auto revision = target.exportRevision(file);
    d.write("record.txt", "new copy");
    std::atomic<bool> allowed{true};
    const auto grant = [&](const std::string&) { return allowed ? "" : "No longer attached"; };
    Coordinator queue({}, letterEmbed, "letters"), changedProvider({}, letterEmbed, "letters");
    const auto attachment = queue.submit(file, 5, grant);
    const auto other = queue.submit(file, 5, allowDocument);
    ASSERT_TRUE(reaches(queue, other, JobState::Ready));
    allowed = false;
    std::vector<std::string> evicted;
    EXPECT_THROW(queue.submit(file, 5, grant), std::runtime_error);
    EXPECT_THROW(queue.install(attachment, target, file, 5, allowDocument, evicted), std::runtime_error);
    EXPECT_EQ(queue.status(attachment).state, JobState::Cancelled);
    EXPECT_THROW(queue.install(other, target, file, 5, grant, evicted), std::runtime_error);
    EXPECT_THROW(queue.install(other, target, file, 6, allowDocument, evicted), std::runtime_error);
    EXPECT_THROW(changedProvider.install(other, target, file, 5, allowDocument, evicted), std::invalid_argument);
    DocumentIndex different(letterEmbed, "letters", {21, 0}, true);
    EXPECT_THROW(queue.install(other, different, file, 5, allowDocument, evicted), std::invalid_argument);
    int checks = 0;
    const auto revoke = [&](const std::string&) {
        if (++checks == 2) queue.cancel(other);
        return "";
    };
    EXPECT_THROW(queue.install(other, target, file, 5, revoke, evicted), std::runtime_error);
    EXPECT_EQ(checks, 2);
    EXPECT_EQ(target.exportText(file, revision), "earlier");
    EXPECT_TRUE(evicted.empty());
}

TEST(DocumentIndexTest, EditingDuringPreparationInvalidatesTheResultAndAllowsARetry) {
    TempDir d;
    const auto file = d.write("edit.txt", "original");
    FirstBatch batch;
    Coordinator queue({}, [&](const auto& texts) { return batch.embed(texts); }, "letters");
    const auto first = queue.submit(file, 1, allowDocument);
    ASSERT_TRUE(batch.started());
    d.write("edit.txt", "updated record");
    batch.release.set_value();
    ASSERT_TRUE(reaches(queue, first, JobState::Failed));
    DocumentIndex target(letterEmbed, "letters", {}, true);
    std::vector<std::string> evicted;
    EXPECT_THROW(queue.install(first, target, file, 1, allowDocument, evicted), std::runtime_error);
    EXPECT_TRUE(target.files().empty());
    const auto next = queue.submit(file, 2, allowDocument);
    EXPECT_EQ(queue.install(next, target, file, 2, allowDocument, evicted, stopIfStuck()), 1u);
    EXPECT_EQ(target.exportText(file, target.exportRevision(file)), "updated record");
    d.write("edit.txt", "changed again");
    EXPECT_EQ(queue.status(next).state, JobState::Expired);
    EXPECT_THROW(queue.install(next, target, file, 2, allowDocument, evicted), std::runtime_error);
    EXPECT_EQ(batch.calls.load(), 2);
}

TEST(DocumentIndexTest, PendingAndCompletedPreparationsAreBoundedEvenWithOutstandingTickets) {
    TempDir d;
    const auto a = d.write("a.txt", "alpha");
    const auto b = d.write("b.txt", "beta");
    Coordinator::Limits limits;
    limits.jobs = 1;
    Coordinator queue(limits);
    Coordinator::Ticket second;
    {
        Coordinator::Turn turn(queue);
        const auto first = queue.submit(a, 1, allowDocument);
        EXPECT_THROW(queue.submit(b, 1, allowDocument), std::runtime_error);
        queue.cancel(first);
        second = queue.submit(b, 1, allowDocument);
    }
    ASSERT_TRUE(reaches(queue, second, JobState::Ready));
    const auto third = queue.submit(a, 2, allowDocument);
    EXPECT_EQ(queue.status(second).state, JobState::Expired);
    EXPECT_TRUE(reaches(queue, third, JobState::Ready));
    limits.jobs = 2;
    limits.bytes = 32 * 1024;
    Coordinator bounded(limits);
    const auto kept = bounded.submit(a, 1, allowDocument);
    ASSERT_TRUE(reaches(bounded, kept, JobState::Ready));
    std::string text;
    for (int i = 0; i < 1000; ++i) text += "This is a long inventory document.\n\n";
    const auto tooLarge = bounded.submit(d.write("large.txt", text), 1, allowDocument);
    EXPECT_TRUE(reaches(bounded, tooLarge, JobState::Expired));
    EXPECT_EQ(bounded.status(kept).state, JobState::Ready);
    limits.bytes = 1024 * 1024;
    limits.lifetime = std::chrono::milliseconds(10);
    Coordinator shortLived(limits);
    const auto timed = shortLived.submit(a, 1, allowDocument);
    EXPECT_TRUE(reaches(shortLived, timed, JobState::Expired));
}

TEST(DocumentIndexTest, AFailedPreparationReportsTheOriginalErrorAndCanBeRetried) {
    TempDir d;
    const auto file = d.write("failed.txt", "record");
    std::atomic<int> calls{0};
    Coordinator queue({}, [&](const auto& texts) {
        if (++calls == 1) throw MissingDocumentReader(file, "reader");
        return letterEmbed(texts);
    }, "letters");
    const auto failed = queue.submit(file, 1, allowDocument);
    DocumentIndex target(letterEmbed, "letters", {}, true);
    std::vector<std::string> evicted;
    EXPECT_THROW(queue.install(failed, target, file, 1, allowDocument, evicted, stopIfStuck()),
                 MissingDocumentReader);
    EXPECT_EQ(queue.status(failed).state, JobState::Failed);
    EXPECT_TRUE(target.files().empty());
    const auto retry = queue.submit(file, 1, allowDocument);
    EXPECT_EQ(queue.install(retry, target, file, 1, allowDocument, evicted, stopIfStuck()), 1u);
    DocumentIndex other(letterEmbed, "letters", {}, true);
    const auto waiter = queue.join(failed, file, 1, allowDocument);
    EXPECT_THROW(queue.install(waiter, other, file, 1, allowDocument, evicted, stopIfStuck()),
                 MissingDocumentReader);
    ToolRegistry tools;
    other.registerTools(tools, allowDocument);
    const auto result = queue.indexViaTool(tools, other, failed, file, 1, allowDocument, allowDocument, stopIfStuck());
    ASSERT_EQ(result.value("status", ""), "error") << result.dump();
    EXPECT_EQ(result.at("failed").at(0).value("missing_program", ""), "reader");
    EXPECT_TRUE(other.files().empty());
    EXPECT_EQ(calls.load(), 2);
}

TEST(DocumentIndexTest, ShutdownDuringJoinClosesAdmissionEvenForReadyWork) {
    TempDir d;
    const auto file = d.write("ready.txt", "prepared before shutdown");
    Coordinator queue({});
    auto upload = queue.submit(file, 5, allowDocument);
    ASSERT_TRUE(reaches(queue, upload, JobState::Ready));
    const auto shutdown = [&](const std::string&) {
        queue.shutdown();
        return std::string();
    };
    EXPECT_THROW(queue.join(upload, file, 5, shutdown), std::runtime_error);
}

TEST(DocumentIndexTest, JoiningRequiresBothGrantsAndTheOriginalJob) {
    TempDir d;
    const auto file = d.write("leased.txt", "shared work");
    const auto other = d.write("other.txt", "shared work");
    Coordinator queue({1}), different({});
    Coordinator::Turn turn(queue);
    auto upload = queue.submit(file, 5, allowDocument);
    const auto denied = [](const std::string&) { return "Detached"; };
    EXPECT_THROW(queue.join(upload, file, 5, denied), std::runtime_error);
    EXPECT_THROW(queue.join(upload, other, 5, allowDocument), std::runtime_error);
    EXPECT_THROW(queue.join(upload, file, 6, allowDocument), std::runtime_error);
    EXPECT_THROW(different.join(upload, file, 5, allowDocument), std::invalid_argument);

    auto waiter = queue.join(upload, file, 5, allowDocument);
    queue.cancel(waiter);
    EXPECT_EQ(queue.status(upload).state, JobState::Queued);
    EXPECT_THROW(queue.join(waiter, file, 5, allowDocument), std::runtime_error);
    const auto revoke = [&](const std::string&) {
        queue.cancel(upload);  // During admission, with no queue or publication lock held.
        return std::string();
    };
    EXPECT_THROW(queue.join(upload, file, 5, revoke), std::runtime_error);
    EXPECT_EQ(queue.status(upload).state, JobState::Cancelled);
    const auto fresh = queue.submit(file, 5, allowDocument);
    EXPECT_THROW(queue.join(upload, file, 5, allowDocument), std::runtime_error);
    const auto joined = queue.join(fresh, file, 5, allowDocument);
    DocumentIndex target({}, "", {}, true);
    std::vector<std::string> evicted;
    ASSERT_EQ(queue.install(joined, target, file, 5, allowDocument, evicted, stopIfStuck()), 1u);
    const auto replacement = queue.submit(other, 6, allowDocument);
    EXPECT_EQ(queue.status(fresh).state, JobState::Expired);
    EXPECT_THROW(queue.join(fresh, file, 5, allowDocument), std::runtime_error);
    ToolRegistry tools;
    target.registerTools(tools, allowDocument);
    const auto revision = target.exportRevision(file);
    const auto expired = queue.indexViaTool(tools, target, fresh, file, 5, allowDocument, allowDocument, stopIfStuck());
    EXPECT_EQ(expired.value("status", ""), "error");
    EXPECT_EQ(target.exportRevision(file), revision);
    EXPECT_EQ(queue.status(replacement).state, JobState::Queued);
}

TEST(DocumentIndexTest, RevokingTheUploadAtPublicationStopsOnlyItsOwnWaiters) {
    TempDir d;
    const auto file = d.write("leased.txt", "document");
    Coordinator queue({});
    const auto upload = queue.submit(file, 1, allowDocument);
    const auto independent = queue.submit(file, 1, allowDocument);
    const auto waiting = queue.join(upload, file, 1, allowDocument);
    EXPECT_THROW(queue.join(waiting, file, 1, allowDocument), std::invalid_argument);
    DocumentIndex target({}, "", {}, true);
    ToolRegistry tools;
    target.registerTools(tools, allowDocument);
    int checks = 0;
    const auto revoke = [&](const std::string&) {
        if (++checks == 2) queue.cancel(upload);
        return std::string();
    };
    const auto result = queue.indexViaTool(tools, target, upload, file, 1, allowDocument, revoke, stopIfStuck());
    EXPECT_EQ(result.value("status", ""), "error") << result.dump();
    EXPECT_TRUE(target.files().empty());
    EXPECT_EQ(queue.status(waiting).state, JobState::Cancelled);
    EXPECT_EQ(queue.status(independent).state, JobState::Ready);
    const auto valid = queue.indexViaTool(tools, target, independent, file, 1, allowDocument, allowDocument, stopIfStuck());
    EXPECT_EQ(valid.value("status", ""), "success") << valid.dump();
}

TEST(DocumentIndexTest, AJobFinishingDuringTheWorkspaceCheckSurvivesUntilTheCallEnds) {
    TempDir d;
    const auto file = d.write("large.txt", "larger than the idle cache");
    FirstBatch batch;
    Coordinator::Limits limits;
    limits.bytes = 0;
    Coordinator queue(limits, [&](const auto& texts) { return batch.embed(texts); }, "letters");
    const auto upload = queue.submit(file, 1, allowDocument);
    ASSERT_TRUE(batch.started());
    DocumentIndex target(letterEmbed, "letters", {}, true);
    ToolRegistry tools;
    bool released = false;
    target.registerTools(tools, [&](const std::string&) {
        if (!released) {
            released = true;
            batch.release.set_value();
            EXPECT_TRUE(reaches(queue, upload, JobState::Ready));
        }
        return std::string();
    });
    const auto result = queue.indexViaTool(tools, target, upload, file, 1, allowDocument, allowDocument, stopIfStuck());
    ASSERT_EQ(result.value("status", ""), "success") << result.dump();
    EXPECT_TRUE(released);
    EXPECT_EQ(queue.status(upload).state, JobState::Expired);
    EXPECT_EQ(target.files().count(file), 1u);
    EXPECT_EQ(batch.calls.load(), 1);
}

TEST(DocumentIndexTest, ASecondChatCanFinishDuringARefusalWithoutSharingItsApproval) {
    TempDir d;
    const auto file = d.write("shared.txt", "shared reading");
    Coordinator::Limits limits;
    limits.bytes = 0;
    Coordinator queue(limits);
    Coordinator::Turn turn(queue);
    const auto upload = queue.submit(file, 1, allowDocument);
    DocumentIndex denied({}, "", {}, true), allowed({}, "", {}, true);
    ToolRegistry first, second;
    allowed.registerTools(second, allowDocument);
    denied.registerTools(first, [&](const std::string&) {
        // A reservation is not a waiter. This turn still pauses background work.
        EXPECT_EQ(queue.status(upload).state, JobState::Queued);
        const auto other = queue.indexViaTool(second, allowed, upload, file, 1, allowDocument, allowDocument,
                                              stopIfStuck());
        EXPECT_EQ(other.value("status", ""), "success") << other.dump();
        EXPECT_EQ(queue.status(upload).state, JobState::Ready);
        return "Detached";
    });
    const auto result = queue.indexViaTool(first, denied, upload, file, 1, allowDocument, allowDocument, stopIfStuck());
    EXPECT_EQ(result.value("error", ""), "Detached");
    EXPECT_TRUE(denied.files().empty());
    EXPECT_EQ(allowed.files().count(file), 1u);
    EXPECT_EQ(queue.status(upload).state, JobState::Expired);
    first.setSettingsCheck([](const ToolInfo&, const json&) -> std::optional<json> {
        return json{{"status", "error"}, {"error", "Disabled"}};
    });
    const auto stale = queue.indexViaTool(first, denied, upload, file, 1, allowDocument, allowDocument, stopIfStuck());
    EXPECT_EQ(stale.value("error", ""), "Disabled");
}

namespace {
using Upload = gaia::detail::LibraryUpload;
namespace projection = gaia::detail::library_document;

// The native reader knows just the two projections. No chat tables, content,
// approved directories or application migrations exist in this fixture.
struct LibraryProfile {
    testsupport::ScopedHome user;
    testsupport::EnvGuard profile{"GAIA_HOME"}, allowed{"GAIA_ALLOWED_PATHS"};
    const fs::path home = fs::canonical(user.path()) / ".gaia";
    const fs::path file = home.parent_path() / "report.TXT";
    const fs::path copy = home / "document-preparations" / (std::string(32, 'c') + ".TXT");
    const Upload::Reference ref{"document", 17, std::string(64, 'a')};
    Database db{(home / "chat" / "gaia_chat.db").u8string()};

    LibraryProfile() {
        profile.set(home.u8string());
        allowed.clear();
        testsupport::libraryUpload(db, file, copy, ref);
    }

    bool reaches(Coordinator& queue, const Upload& upload, JobState state) const {
        const auto stop = stopIfStuck();
        while (!stop()) {
            if (upload.status(queue).progress.state == state) return true;
            std::this_thread::sleep_for(std::chrono::milliseconds(5));
        }
        return false;
    }
};
}  // namespace

namespace {
using Owner = gaia::detail::DocumentOwner;
using Provider = gaia::detail::DocumentProvider;

AgentConfig documentEndpoint(const std::string& url = "http://127.0.0.1:1") {
    AgentConfig cfg;
    cfg.baseUrl = url;
    cfg.apiKey = "fixture-only";
    return cfg;
}

Provider keywordProvider(uint64_t revision = 1) {
    return Provider::keywords(documentEndpoint(), {}, false, GaiaAgent::Options{}, revision);
}
}  // namespace

TEST(DocumentIndexTest, ReusedLibraryReaderSeesAnotherConnectionAndDoesNotQueueChecksBehindIt) {
    LibraryProfile fixture;
    auto reader = std::make_shared<projection::Reader>();
    const auto first = projection::read(&fixture.ref, {}, {}, reader);
    ASSERT_TRUE(first && reader->connection);
    EXPECT_FALSE(reader->connection->inTransaction());
    EXPECT_THROW(reader->connection->execute("DELETE FROM copies"), DatabaseError);
    Database other(fixture.db.path());
    other.execute("UPDATE copies SET snapshot = NULL, snapshot_id = NULL");
    EXPECT_TRUE(projection::current(*first, false));
    EXPECT_FALSE(projection::current(*first, true));
    ASSERT_FALSE(reader->connection->inTransaction());
    other.execute("DELETE FROM copies");
    std::unique_lock<std::mutex> busy(reader->mutex);
    auto query = std::async(std::launch::async, [&] { return projection::current(*first, false); });
    const auto done = query.wait_for(std::chrono::seconds(5));
    busy.unlock();
    EXPECT_EQ(done, std::future_status::ready);
    EXPECT_FALSE(query.get());
    EXPECT_FALSE(projection::current(*first, false));
}

TEST(DocumentIndexTest, EarlyLibraryJoinAndLateDispatchShareTheDownloadedLocalModelAndOneJob) {
    LibraryProfile fixture;
    bench::MockLlmServer server;
    server.setModelsList(R"({"data":[{"id":"tiny","recipe":"llamacpp","downloaded":true}]})");
    const json vector = {{"index", 0}, {"embedding", letterEmbed({"morning"}).front()}};
    server.setEmbeddingResponse(json{{"data", json::array({vector})}}.dump());
    Owner owner(allowDocument);
    Owner::Turn turn(owner);  // A queue first created during a turn must already be paused.
    const auto cfg = documentEndpoint(server.baseUrl());
    GaiaAgent::Options options;
    options.embeddingModel = "tiny";
    const auto id = owner.configure([&] {
        auto selected = Provider::local(cfg, {}, false, options, 1);
        EXPECT_EQ(selected.embeddingModel(), "tiny");
        return selected;
    });
    ToolRegistry tools;
    DocumentIndex target(letterEmbed, "tiny", options.documentChunks(), options.retainDocumentText());
    target.registerTools(tools, allowDocument);
    const auto index = [&](const char* session) {
        return owner.indexViaTool(id, tools, target, session, fixture.file.u8string(), allowDocument, stopIfStuck());
    };
    EXPECT_FALSE(index("unattached"));
    const auto early = index("first");
    ASSERT_TRUE(early);
    ASSERT_EQ(early->value("status", ""), "success") << early->dump();
    const auto status = owner.status(id, fixture.ref);
    ASSERT_TRUE(status.sourceClosed);
    EXPECT_EQ(status.progress.state, JobState::Ready);
    fixture.db.execute("UPDATE copies SET snapshot = NULL, snapshot_id = NULL");
    ASSERT_TRUE(fs::remove(fixture.copy));
    EXPECT_EQ(owner.prepare(id, fixture.ref).progress.state, JobState::Ready);
    target.removeFile(fixture.file.u8string());
    const auto second = index("second");
    ASSERT_TRUE(second);
    EXPECT_EQ(second->value("status", ""), "success") << second->dump();
    EXPECT_FALSE(target.query("morning").empty());
    ASSERT_EQ(server.embeddingRequests().size(), 1u);
    EXPECT_EQ(json::parse(server.embeddingRequests().front()).at("model"), "tiny");
    EXPECT_EQ(server.modelsRequestCount(), 1);
    EXPECT_TRUE(server.receivedLoadBodies().empty());
    EXPECT_TRUE(server.receivedPullBodies().empty());

    // A failed refresh cannot turn an explicit embedding request into a
    // keyword job or continue using the previous generation.
    server.setModelsList(R"({"data":[{"id":"tiny","recipe":"llamacpp","cloud_provider":"hosted"}]})");
    EXPECT_THROW(owner.configure([&] { return Provider::local(cfg, {}, false, options, 1); }), std::runtime_error);
    EXPECT_THROW(owner.status(id, fixture.ref), std::runtime_error);
    EXPECT_THROW(Provider::keywords(cfg, {}, false, options, 1), std::invalid_argument);
}

TEST(DocumentIndexTest, DispatchRacingAnAdmissionCannotStartATwinAndOneStoppedWaiterLeavesItQueued) {
    LibraryProfile fixture;
    std::promise<void> admitted, release;
    auto gate = release.get_future().share();
    std::atomic<int> checks{0};
    Owner owner([&](const std::string&) {
        if (++checks == 1) {
            admitted.set_value();
            if (gate.wait_for(std::chrono::seconds(10)) != std::future_status::ready) return "Timed out";
        }
        return "";
    });
    Owner::Turn turn(owner);
    const auto id = owner.configure([] { return keywordProvider(); });
    auto dispatch = std::async(std::launch::async, [&] { return owner.prepare(id, fixture.ref); });
    ASSERT_EQ(admitted.get_future().wait_for(std::chrono::seconds(5)), std::future_status::ready);
    const auto concurrent = owner.prepare(id, fixture.ref);
    EXPECT_EQ(concurrent.progress.state, JobState::Queued);
    EXPECT_FALSE(concurrent.sourceClosed);
    ToolRegistry tools;
    DocumentIndex target({}, "", {}, true);
    target.registerTools(tools, allowDocument);
    int polls = 0;
    EXPECT_THROW(owner.indexViaTool(id, tools, target, "first", fixture.file.u8string(), allowDocument,
                                    [&] { return ++polls == 2; }), std::runtime_error);
    EXPECT_EQ(checks.load(), 1);
    release.set_value();
    ASSERT_EQ(dispatch.get().progress.state, JobState::Queued);
    const auto second = owner.indexViaTool(id, tools, target, "second", fixture.file.u8string(), allowDocument,
                                          stopIfStuck());
    ASSERT_TRUE(second);
    EXPECT_EQ(second->value("status", ""), "success") << second->dump();
    EXPECT_EQ(target.files().size(), 1u);
}

TEST(DocumentIndexTest, RolloverJoinsTheOldWorkerWithoutBlockingANewTurn) {
    LibraryProfile fixture;
    const auto caller = std::this_thread::get_id();
    std::atomic<bool> hold{true};
    std::promise<void> entered, release;
    auto gate = release.get_future().share();
    Owner owner([&](const std::string&) {
        if (std::this_thread::get_id() != caller && hold.exchange(false)) {
            entered.set_value();
            if (gate.wait_for(std::chrono::seconds(10)) != std::future_status::ready) return "Timed out";
        }
        return "";
    });
    const auto old = owner.configure([] { return keywordProvider(); });
    owner.prepare(old, fixture.ref);
    ASSERT_EQ(entered.get_future().wait_for(std::chrono::seconds(5)), std::future_status::ready);
    auto change = std::async(std::launch::async, [&] { return owner.configure([] { return keywordProvider(2); }); });
    const auto deadline = stopIfStuck();
    bool retired = false;
    while (!retired && !deadline()) {
        try {
            owner.status(old, fixture.ref);
            std::this_thread::yield();
        } catch (const std::runtime_error&) {
            retired = true;
        }
    }
    EXPECT_TRUE(retired);
    Owner::Turn duringRefresh(owner);  // No host lock is held over the join.
    EXPECT_EQ(change.wait_for(std::chrono::milliseconds(0)), std::future_status::timeout);
    release.set_value();
    const auto fresh = change.get();
    ASSERT_NE(old, fresh);
    EXPECT_THROW(owner.prepare(old, fixture.ref), std::runtime_error);
    EXPECT_EQ(owner.prepare(fresh, fixture.ref).progress.state, JobState::Queued);
    EXPECT_EQ(owner.cancel(fresh, fixture.ref).progress.state, JobState::Cancelled);
    EXPECT_EQ(owner.prepare(fresh, fixture.ref).progress.state, JobState::Cancelled);
}

TEST(DocumentIndexTest, FailedPermissionCallbackCopyClosesTheReservedSource) {
    struct Check {
        Check() = default;
        Check(Check&&) noexcept = default;
        Check(const Check&) { throw std::runtime_error("Cannot copy permission check"); }
        std::string operator()(const std::string&) const { return {}; }
    };
    LibraryProfile fixture;
    Owner owner{Check{}};
    const auto id = owner.configure([] { return keywordProvider(); });
    EXPECT_THROW(owner.prepare(id, fixture.ref), std::runtime_error);
    const auto failed = owner.status(id, fixture.ref);
    EXPECT_EQ(failed.progress.state, JobState::Failed);
    EXPECT_TRUE(failed.sourceClosed);
    EXPECT_EQ(owner.prepare(id, fixture.ref).progress.state, JobState::Failed);
}

TEST(DocumentIndexTest, CancellingDuringAdmissionStopsThePendingUploadAndItsLateDispatch) {
    LibraryProfile fixture;
    std::promise<void> entered, release;
    auto gate = release.get_future().share();
    std::atomic<int> checks{0};
    Owner owner([&](const std::string&) {
        if (++checks == 1) {
            entered.set_value();
            if (gate.wait_for(std::chrono::seconds(10)) != std::future_status::ready) return "Timed out";
        }
        return "";
    });
    const auto id = owner.configure([] { return keywordProvider(); });
    auto dispatch = std::async(std::launch::async, [&] { return owner.prepare(id, fixture.ref); });
    ASSERT_EQ(entered.get_future().wait_for(std::chrono::seconds(5)), std::future_status::ready);
    const auto cancelled = owner.cancel(id, fixture.ref);
    EXPECT_EQ(cancelled.progress.state, JobState::Cancelled);
    EXPECT_FALSE(cancelled.sourceClosed);
    release.set_value();
    EXPECT_THROW(dispatch.get(), std::runtime_error);
    const auto late = owner.prepare(id, fixture.ref);
    EXPECT_EQ(late.progress.state, JobState::Cancelled);
    EXPECT_TRUE(late.sourceClosed);
    EXPECT_EQ(checks.load(), 1);
}

TEST(DocumentIndexTest, ChangingTheProviderDuringAJoinInvalidatesTheReceivingIndex) {
    LibraryProfile fixture;
    Owner owner(allowDocument);
    const auto id = owner.configure([] { return keywordProvider(); });
    Owner::Turn turn(owner);
    ToolRegistry tools;
    DocumentIndex target({}, "", {}, true);
    target.registerTools(tools, allowDocument);
    int checks = 0;
    const auto change = [&](const std::string&) {
        if (++checks == 2) owner.disable();
        return std::string();
    };
    EXPECT_THROW(owner.indexViaTool(id, tools, target, "first", fixture.file.u8string(), change, stopIfStuck()),
                 std::runtime_error);
    EXPECT_EQ(checks, 2);
    EXPECT_TRUE(target.files().empty());
}

TEST(DocumentIndexTest, DocumentGenerationIncludesEffectiveBindingAndIndexSettingsNotRetrievalCount) {
    Owner owner(allowDocument);
    auto cfg = documentEndpoint();
    ServerOrigin origin;
    bool shared = false;
    GaiaAgent::Options options;
    const auto configure = [&] {
        return owner.configure([&] { return Provider::keywords(cfg, origin, shared, options, 4); });
    };
    options.chunkSize = 250;
    EXPECT_EQ(options.documentChunks().chunkOverlap, 50u);
    auto current = configure();
    options.maxChunks = 2;
    options.chunkOverlap = 50;
    EXPECT_EQ(configure(), current);
    const auto changed = [&] {
        const auto next = configure();
        EXPECT_NE(next, current);
        current = next;
    };
    cfg.apiKey = "rotated-fixture";
    changed();
    cfg.apiKeyHeader = "api-key";
    changed();
    cfg.baseUrl = "http://127.0.0.1:2";
    changed();
    cfg.usersServer = true;
    changed();
    shared = true;
    changed();
    origin.source = ServerSource::Flag;
    changed();
    options.maxTotalChunks = 20;
    changed();
    options.chunkOverlap = 4;
    changed();
    options.chunkSize = 200;
    changed();
    options.unattended = true;
    changed();
    EXPECT_FALSE(options.retainDocumentText());
    options.documentsOff = true;
    EXPECT_THROW(configure(), std::invalid_argument);
}

TEST(DocumentIndexTest, OwnerDoesNotRepeatExpiredWorkAndReclaimsWithdrawnLeasesAtCapacity) {
    LibraryProfile fixture;
    Coordinator::Limits limits;
    limits.jobs = 1;
    limits.bytes = 0;
    Owner owner(allowDocument, limits);
    const auto id = owner.configure([] { return keywordProvider(); });
    owner.prepare(id, fixture.ref);
    const auto stop = stopIfStuck();
    while (owner.status(id, fixture.ref).progress.state != JobState::Expired && !stop())
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
    EXPECT_EQ(owner.prepare(id, fixture.ref).progress.state, JobState::Expired);
    Owner::Turn turn(owner);
    auto another = fixture.ref;
    ++another.revision;
    EXPECT_THROW(owner.prepare(id, another), std::runtime_error);
    fixture.db.execute("UPDATE copies SET revision = revision + 1");
    EXPECT_EQ(owner.prepare(id, another).progress.state, JobState::Queued);
    EXPECT_THROW(owner.status(id, fixture.ref), std::runtime_error);
    fixture.db.execute("DELETE FROM copies");
    owner.sweep(id);
    EXPECT_THROW(owner.status(id, another), std::runtime_error);
}

TEST(DocumentIndexTest, EarlyRefusalsReclaimOnlyVerifiedWithdrawalsWithOrWithoutAProvider) {
    for (const bool active : {false, true}) {
        SCOPED_TRACE(active);
        LibraryProfile fixture;
        Coordinator::Limits limits;
        limits.jobs = 1;
        Owner owner(allowDocument, limits, Owner::Lifetime::AppLease);
        if (active) owner.configure([] { return keywordProvider(); });
        ASSERT_TRUE(owner.refusePending(fixture.ref).sourceClosed);
        auto fresh = fixture.ref;
        ++fresh.revision;
        fresh.lease.assign(64, 'd');
        EXPECT_THROW(owner.refusePending(fresh), Owner::Full);
        fixture.db.execute("UPDATE copies SET file_size = -1");
        EXPECT_THROW(owner.refusePending(fresh), std::runtime_error);
        EXPECT_TRUE(owner.poll(fixture.ref));
        EXPECT_FALSE(owner.poll(fresh));
        fixture.db.run("UPDATE copies SET revision = ?, lease = ?, file_size = 7", fresh.revision, fresh.lease);
        EXPECT_EQ(owner.refusePending(fresh).progress.state, JobState::Cancelled);
        EXPECT_FALSE(owner.poll(fixture.ref));
        EXPECT_TRUE(owner.poll(fresh));
        EXPECT_EQ(owner.active() != 0, active);
    }
}

TEST(DocumentIndexTest, RefusalPressureWaitsForAWithdrawnAdmissionToClose) {
    LibraryProfile fixture;
    Coordinator::Limits limits;
    limits.jobs = 1;
    std::promise<void> entered, release;
    auto gate = release.get_future().share();
    Owner owner([&](const std::string&) {
        entered.set_value();
        return gate.wait_for(std::chrono::seconds(10)) == std::future_status::ready ? "" : "Timed out";
    }, limits, Owner::Lifetime::AppLease);
    const auto id = owner.configure([] { return keywordProvider(); });
    auto preparing = std::async(std::launch::async, [&] { return owner.prepare(id, fixture.ref); });
    ASSERT_EQ(entered.get_future().wait_for(std::chrono::seconds(5)), std::future_status::ready);
    auto fresh = fixture.ref;
    ++fresh.revision;
    fresh.lease.assign(64, 'd');
    fixture.db.run("UPDATE copies SET revision = ?, lease = ?", fresh.revision, fresh.lease);
    EXPECT_THROW(owner.refusePending(fresh), Owner::Full);
    EXPECT_FALSE(owner.status(id, fixture.ref).sourceClosed);
    release.set_value();
    EXPECT_THROW(preparing.get(), std::runtime_error);
    EXPECT_EQ(owner.refusePending(fresh).progress.state, JobState::Cancelled);
    EXPECT_FALSE(owner.poll(fixture.ref));
}

TEST(DocumentIndexTest, EvictingTheSharedCopyAfterInstallDoesNotRevokeTheReceivingChat) {
    LibraryProfile fixture;
    Coordinator::Limits limits;
    limits.bytes = 0;
    Owner owner(allowDocument, limits, Owner::Lifetime::AppLease);
    Owner::Turn turn(owner);
    const auto id = owner.configure([] { return keywordProvider(); });
    ToolRegistry tools;
    DocumentIndex target({}, "", {}, true);
    target.registerTools(tools, allowDocument);
    const auto installed = owner.indexViaTool(id, tools, target, "first", fixture.file.u8string(),
                                               allowDocument, stopIfStuck());
    ASSERT_TRUE(installed);
    ASSERT_EQ(installed->value("status", ""), "success") << installed->dump();
    EXPECT_EQ(owner.status(id, fixture.ref).progress.state, JobState::Expired);
    EXPECT_TRUE(owner.mayKeepInstalled(id, fixture.ref));
    EXPECT_FALSE(target.query("morning").empty());
    owner.cancel(id, fixture.ref);
    EXPECT_FALSE(owner.mayKeepInstalled(id, fixture.ref));
}

TEST(DocumentIndexTest, StaleCatalogueReplyCannotReplaceTheProviderOrCancelAnotherUpload) {
    LibraryProfile fixture;
    Owner owner(allowDocument, {}, Owner::Lifetime::AppLease);
    Owner::Turn turn(owner);
    const auto first = owner.configure([] { return keywordProvider(1); });
    EXPECT_EQ(owner.prepare(first, fixture.ref).progress.state, JobState::Queued);
    const auto next = owner.configure([] { return keywordProvider(2); });
    const auto expired = owner.poll(fixture.ref);
    ASSERT_TRUE(expired);
    EXPECT_TRUE(expired->sourceClosed);
    EXPECT_EQ(expired->progress.state, JobState::Expired);
    EXPECT_EQ(owner.prepare(next, fixture.ref).progress.state, JobState::Expired);

    auto fresh = fixture.ref;
    ++fresh.revision;
    fresh.lease.assign(64, 'b');
    fixture.db.run("UPDATE copies SET revision = ?, lease = ?", fresh.revision, fresh.lease);
    ASSERT_EQ(owner.prepare(next, fresh).progress.state, JobState::Queued);
    EXPECT_THROW(owner.configure([] { return keywordProvider(1); }, [] { return false; }), std::runtime_error);
    EXPECT_EQ(owner.active(), next);
    EXPECT_EQ(owner.status(next, fresh).progress.state, JobState::Queued);
    owner.sweep(next);
    EXPECT_FALSE(owner.poll(fixture.ref));
    EXPECT_EQ(owner.status(next, fresh).progress.state, JobState::Queued);
}

TEST(DocumentIndexTest, AnEarlyLibraryAttachmentFindsTheExactUploadAndOutlivesItsCopy) {
    LibraryProfile fixture;
    const auto file = fixture.file.u8string();
    const auto early = Upload::lookup("first", file);
    ASSERT_TRUE(early && *early == fixture.ref);
    EXPECT_FALSE(Upload::lookup("another", file));
    EXPECT_FALSE(Upload::lookup("first", fixture.copy.u8string()));
    EXPECT_FALSE(Upload::lookup("first", file + " "));
    Coordinator queue({});
    const auto upload = Upload::submit(queue, *early, allowDocument);
    ASSERT_TRUE(fixture.reaches(queue, upload, JobState::Ready));
    const auto status = upload.status(queue);
    EXPECT_EQ(status.revision, fixture.ref.revision);
    ASSERT_TRUE(status.sourceClosed);
    fixture.db.execute("UPDATE copies SET snapshot = NULL, snapshot_id = NULL");
    ASSERT_TRUE(fs::remove(fixture.copy));
    EXPECT_THROW(Upload::submit(queue, fixture.ref, allowDocument), std::runtime_error);
    ASSERT_TRUE(Upload::lookup("second", file));

    DocumentIndex target({}, "", {}, true);
    ToolRegistry tools;
    target.registerTools(tools, allowDocument);
    const auto index = [&](const auto& session) {
        return upload.indexViaTool(queue, tools, target, session, file, allowDocument, stopIfStuck());
    };
    fixture.db.execute("DELETE FROM chats WHERE session_id = 'first'");
    EXPECT_EQ(index("first").value("status", ""), "error");
    EXPECT_TRUE(target.files().empty());
    const auto result = index("second");
    ASSERT_EQ(result.value("status", ""), "success") << result.dump();
    EXPECT_EQ(result.dump().find(fixture.ref.lease), std::string::npos);
    EXPECT_EQ(result.dump().find(fixture.copy.filename().u8string()), std::string::npos);
    EXPECT_EQ(target.exportText(file, target.exportRevision(file)), "morning");
    fixture.db.execute("DELETE FROM copies");
    EXPECT_EQ(upload.status(queue).progress.state, JobState::Cancelled);
    EXPECT_FALSE(Upload::lookup("second", file));
}

TEST(DocumentIndexTest, ANewLeaseOrExpiredLibraryRowCannotStandInForTheOriginal) {
    LibraryProfile fixture;
    Coordinator queue({});
    Coordinator::Turn turn(queue);
    auto ref = fixture.ref;
    ++ref.revision;
    EXPECT_THROW(Upload::submit(queue, ref, allowDocument), std::runtime_error);
    ref = fixture.ref;
    ref.lease[0] = 'b';
    EXPECT_THROW(Upload::submit(queue, ref, allowDocument), std::runtime_error);
    ref = fixture.ref;
    ref.documentId = "elsewhere";
    EXPECT_THROW(Upload::submit(queue, ref, allowDocument), std::runtime_error);
    EXPECT_THROW(Upload::submit(queue, fixture.ref, {}), std::runtime_error);
    EXPECT_THROW(Upload::submit(queue, fixture.ref, [](const auto&) { return "Disabled"; }), std::runtime_error);
    const auto first = Upload::submit(queue, fixture.ref, allowDocument);
    EXPECT_EQ(first.status(queue).progress.state, JobState::Queued);
    fixture.db.execute("UPDATE copies SET revision = revision + 1");
    EXPECT_EQ(first.status(queue).progress.state, JobState::Cancelled);
    const auto next = Upload::lookup("first", fixture.file.u8string());
    ASSERT_TRUE(next);
    const auto second = Upload::submit(queue, *next, allowDocument);
    fixture.db.execute("UPDATE copies SET expires_at = 0");
    EXPECT_EQ(second.status(queue).progress.state, JobState::Cancelled);
    EXPECT_FALSE(Upload::lookup("first", fixture.file.u8string()));
    EXPECT_THROW(Upload::submit(queue, *next, allowDocument), std::runtime_error);
}

TEST(DocumentIndexTest, DetachingAtTheLastReceivingCheckRevokesOnlyThatWaiter) {
    LibraryProfile fixture;
    Coordinator queue({});
    const auto upload = Upload::submit(queue, fixture.ref, allowDocument);
    ASSERT_TRUE(fixture.reaches(queue, upload, JobState::Ready));
    DocumentIndex target({}, "", {}, true);
    ToolRegistry tools;
    target.registerTools(tools, allowDocument);
    const auto file = fixture.file.u8string();
    int calls = 0;
    const auto detach = [&](const std::string&) {
        // Before waiting, after waiting, then after hashing the logical file.
        if (++calls == 3) fixture.db.execute("DELETE FROM chats WHERE session_id = 'first'");
        return std::string();
    };
    const auto denied = upload.indexViaTool(queue, tools, target, "first", file, detach, stopIfStuck());
    EXPECT_EQ(calls, 3);
    EXPECT_EQ(denied.value("status", ""), "error");
    EXPECT_TRUE(target.files().empty());
    EXPECT_EQ(upload.status(queue).progress.state, JobState::Ready);
    const auto accepted = upload.indexViaTool(queue, tools, target, "second", file, allowDocument, stopIfStuck());
    EXPECT_EQ(accepted.value("status", ""), "success") << accepted.dump();
}

TEST(DocumentIndexTest, StoppingDuringTheFinalUploadCheckLeavesTheOtherChatReady) {
    LibraryProfile fixture;
    std::atomic<bool> finalCheck{false}, stopped{false};
    Coordinator queue({});
    const auto upload = Upload::submit(queue, fixture.ref, [&](const std::string&) {
        if (finalCheck.exchange(false)) stopped = true;
        return std::string();
    });
    ASSERT_TRUE(fixture.reaches(queue, upload, JobState::Ready));
    DocumentIndex target({}, "", {}, true);
    ToolRegistry tools;
    target.registerTools(tools, allowDocument);
    const auto file = fixture.file.u8string();
    int calls = 0;
    const auto receiving = [&](const std::string&) {
        if (++calls == 3) finalCheck = true;  // After hashing, before rechecking both grants.
        return std::string();
    };
    const auto denied = upload.indexViaTool(queue, tools, target, "first", file, receiving,
                                            [&] { return stopped.load(); });
    ASSERT_TRUE(stopped.load());
    EXPECT_EQ(denied.value("status", ""), "error");
    EXPECT_TRUE(target.files().empty());
    EXPECT_EQ(upload.status(queue).progress.state, JobState::Ready);
    const auto accepted = upload.indexViaTool(queue, tools, target, "second", file, allowDocument, stopIfStuck());
    EXPECT_EQ(accepted.value("status", ""), "success") << accepted.dump();
}

TEST(DocumentIndexTest, AmbiguousOrInvalidProjectionsNeverSelectAnArbitraryFile) {
    LibraryProfile fixture;
    Coordinator queue({});
    const auto file = fixture.file.u8string();
    fixture.allowed.set(fixture.home.parent_path().u8string());
    EXPECT_THROW(Upload::submit(queue, fixture.ref, allowDocument), std::runtime_error);
    fixture.allowed.clear();
    fixture.db.execute("INSERT INTO chats VALUES ('first')");
    EXPECT_THROW(Upload::lookup("first", file), std::runtime_error);
    EXPECT_TRUE(Upload::lookup("second", file));
    fixture.db.execute("UPDATE copies SET snapshot = '../other.txt'");
    EXPECT_THROW(Upload::submit(queue, fixture.ref, allowDocument), std::runtime_error);
    fixture.db.run("UPDATE copies SET snapshot = ?", fixture.copy.filename().u8string());
    fixture.db.execute("INSERT INTO copies SELECT * FROM copies");
    EXPECT_THROW(Upload::submit(queue, fixture.ref, allowDocument), std::runtime_error);
    fixture.db.execute("DROP VIEW native_document_grants_v1");
    try {
        (void)Upload::submit(queue, fixture.ref, allowDocument);
        FAIL() << "A missing projection was accepted";
    } catch (const std::runtime_error& error) {
        EXPECT_EQ(error.what(), std::string(projection::unavailable));
    }
    fixture.db.execute("DROP VIEW native_document_sessions_v1");
    EXPECT_FALSE(Upload::lookup("first", file));  // Before the first upload.
    EXPECT_THROW(Upload::submit(queue, fixture.ref, allowDocument), std::runtime_error);
    // A read-only consumer must never create the library or run a migration.
    const auto unused = fixture.home / "elsewhere";
    fixture.profile.set(unused.u8string());
    EXPECT_THROW(Upload::lookup("first", file), std::runtime_error);
    EXPECT_FALSE(fs::exists(unused));
}

TEST(DocumentIndexTest, LibraryChecksFileIdentityEvenWhenBytesAndTimesMatch) {
#ifdef _WIN32
    FILE_ID_128 wide{};
    wide.Identifier[15] = 1;
    EXPECT_EQ(projection::File::index(wide), "1329227995784915872903807060280344576");
#endif
    LibraryProfile fixture;
    Coordinator queue({});
    const auto original = Upload::submit(queue, fixture.ref, allowDocument);
    ASSERT_TRUE(fixture.reaches(queue, original, JobState::Ready));
    const auto timestamp = fs::last_write_time(fixture.file);
    const auto previous = fixture.file.parent_path() / "previous.txt";
    fs::rename(fixture.file, previous);
    fs::copy_file(previous, fixture.file);
    fs::last_write_time(fixture.file, timestamp);
    EXPECT_EQ(original.status(queue).progress.state, JobState::Cancelled);
    EXPECT_THROW(Upload::submit(queue, fixture.ref, allowDocument), std::runtime_error);
    fs::remove(fixture.file);
    fs::rename(previous, fixture.file);
    fs::rename(fixture.copy, previous);
    fs::copy_file(previous, fixture.copy);
    const auto changed = Upload::submit(queue, fixture.ref, allowDocument);
    EXPECT_TRUE(fixture.reaches(queue, changed, JobState::Failed));
    EXPECT_TRUE(changed.status(queue).sourceClosed);
}

TEST(DocumentIndexTest, APrivateCopyStaysPinnedAcrossExtractionAndIsRecheckedOnClosure) {
    LibraryProfile fixture;
    const auto row = projection::read(&fixture.ref);
    ASSERT_TRUE(row);
    const auto snapshot = projection::snapshot(std::make_shared<const projection::Row>(*row));
    bool pinned = false;
    const auto checkpoint = [&](const char* stage, size_t, size_t) {
        if (std::string(stage) != "reading") return;
#ifdef _WIN32
        const auto handle = CreateFileW(fixture.copy.c_str(), DELETE, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                                        nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
        pinned = handle == INVALID_HANDLE_VALUE && GetLastError() == ERROR_SHARING_VIOLATION;
        if (handle != INVALID_HANDLE_VALUE) CloseHandle(handle);
#else
        const auto fd = ::open(fixture.copy.c_str(), O_RDONLY | O_CLOEXEC);
        pinned = fd >= 0 && ::flock(fd, LOCK_EX | LOCK_NB) != 0 && errno == EWOULDBLOCK;
        if (fd >= 0) ::close(fd);
#endif
        fixture.db.execute("UPDATE copies SET snapshot = NULL, snapshot_id = NULL");
    };
    std::vector<int> missing;
    EXPECT_THROW(snapshot.read(row->file, &missing, checkpoint), std::runtime_error);
    EXPECT_TRUE(pinned);
    EXPECT_TRUE(fs::remove(fixture.copy));
}

TEST(DocumentIndexTest, OneStoppedLibraryWaiterLeavesTheUploadForTheOtherChat) {
    LibraryProfile fixture;
    FirstBatch batch;
    Coordinator queue({}, [&](const auto& texts) { return batch.embed(texts); }, "letters");
    const auto upload = Upload::submit(queue, fixture.ref, allowDocument);
    ASSERT_TRUE(batch.started());
    Coordinator::Turn turn(queue);
    DocumentIndex first(letterEmbed, "letters", {}, true), second(letterEmbed, "letters", {}, true);
    ToolRegistry firstTools, secondTools;
    first.registerTools(firstTools, allowDocument);
    second.registerTools(secondTools, allowDocument);
    const auto file = fixture.file.u8string();
    int polls = 0;
    const auto stopped = upload.indexViaTool(queue, firstTools, first, "first", file, allowDocument,
                                             [&] { return ++polls >= 3; });
    EXPECT_EQ(stopped.value("status", ""), "error");
    EXPECT_TRUE(first.files().empty());
    EXPECT_EQ(upload.status(queue).progress.state, JobState::Running);
    batch.release.set_value();
    const auto result = upload.indexViaTool(queue, secondTools, second, "second", file, allowDocument, stopIfStuck());
    ASSERT_EQ(result.value("status", ""), "success") << result.dump();
    EXPECT_EQ(second.exportText(file, second.exportRevision(file)), "morning");
    EXPECT_EQ(batch.calls.load(), 1);
}

TEST(DocumentIndexTest, ACancelledUploadDoesNotPromiseClosureWhileItsWorkerIsStillRunning) {
    LibraryProfile fixture;
    FirstBatch batch;
    Coordinator queue({}, [&](const auto& texts) { return batch.embed(texts); }, "letters");
    const auto upload = Upload::submit(queue, fixture.ref, allowDocument);
    ASSERT_TRUE(batch.started());
    upload.cancel(queue);
    const auto status = upload.status(queue);
    EXPECT_EQ(status.progress.state, JobState::Cancelled);
    EXPECT_FALSE(status.sourceClosed);
    batch.release.set_value();
    const auto stop = stopIfStuck();
    while (!upload.status(queue).sourceClosed && !stop()) std::this_thread::sleep_for(std::chrono::milliseconds(5));
    EXPECT_TRUE(upload.status(queue).sourceClosed);
    EXPECT_TRUE(fs::remove(fixture.copy));
}

TEST(DocumentIndexTest, AFailedOwnerCheckWithdrawsQueuedWorkAndKeepsItsDetailsPrivate) {
    LibraryProfile fixture;
    std::atomic<bool> enabled{true};
    Coordinator queue({});
    Coordinator::Turn turn(queue);
    const auto upload = Upload::submit(queue, fixture.ref, [&](const std::string&) {
        if (!enabled) throw std::runtime_error(fixture.copy.u8string());
        return std::string();
    });
    enabled = false;
    const auto status = upload.status(queue);
    EXPECT_EQ(status.progress.state, JobState::Cancelled);
    EXPECT_TRUE(status.progress.stage.empty());
    EXPECT_TRUE(status.sourceClosed);
}

TEST(DocumentIndexTest, APreparedCopyCanBeDeletedBeforeTheChatAndStillCitesTheOriginal) {
    TempDir d;
    const auto file = (d.path / "annual.pdf").string();
    const auto copy = (d.path / "private-copy.pdf").string();
    std::ofstream(file, std::ios::binary) << test::pdfWithBlankPages();
    fs::copy_file(file, copy);
    std::atomic<int> checks{0};
    Coordinator::Snapshot source{copy, FileStateTracker::hashFile(file), [&](const std::string& name) {
        ++checks;
        return name == copy ? "" : "Wrong snapshot";
    }};
    Coordinator queue({});
    const auto upload = queue.submit(file, 1, allowDocument, source);
    ASSERT_TRUE(reaches(queue, upload, JobState::Ready));
    EXPECT_GE(checks.load(), 2);
    EXPECT_THROW(queue.submit(file, 1, allowDocument), std::invalid_argument);
    auto other = source;
    other.path = d.write("private-other.pdf", "different");
    EXPECT_THROW(queue.submit(file, 1, allowDocument, other), std::invalid_argument);
    ASSERT_TRUE(fs::remove(copy));
    DocumentIndex target({}, "", {}, true);
    ToolRegistry tools;
    target.registerTools(tools, allowDocument);
    const auto result = queue.indexViaTool(tools, target, upload, file, 1, allowDocument, allowDocument, stopIfStuck());
    ASSERT_EQ(result.value("status", ""), "success") << result.dump();
    EXPECT_EQ(result.at("indexed").at(0).value("pages_without_text", ""), "2-3, 5");
    EXPECT_EQ(result.dump().find("private-copy"), std::string::npos);
    EXPECT_EQ(target.files().count(file), 1u);
    EXPECT_EQ(target.files().count(copy), 0u);
    EXPECT_EQ(target.pagesWithoutText(file), (std::vector<int>{2, 3, 5}));
    const auto hits = target.query("dollars");
    ASSERT_FALSE(hits.empty());
    EXPECT_EQ(hits.front().chunk.file, file);
    EXPECT_NE(target.exportText(file, target.exportRevision(file)).find("dollars"), std::string::npos);
}

TEST(DocumentIndexTest, AChangedOrUnapprovedCopyNeverReachesTheEmbedder) {
    TempDir d;
    const auto file = d.write("report.txt", "first");
    const auto copy = d.write("secret-name.txt", "other");
    const auto hash = FileStateTracker::hashFile(file);
    std::atomic<int> calls{0}, checks{0};
    Coordinator queue({}, [&](const auto& texts) {
        ++calls;
        return letterEmbed(texts);
    }, "letters");
    DocumentIndex target(letterEmbed, "letters", {}, true);
    std::vector<std::string> evicted;
    const auto reject = [&](Coordinator::Snapshot source) {
        const auto upload = queue.submit(file, 1, allowDocument, source);
        EXPECT_THROW(queue.install(upload, target, file, 1, allowDocument, evicted, stopIfStuck()),
                     std::runtime_error);
        EXPECT_EQ(queue.status(upload).state, JobState::Failed);
    };
    reject({copy, hash, allowDocument});
    d.write("secret-name.txt", "first");
    reject({copy, hash, {}});
    reject({copy, hash, [](const std::string&) { return "No grant"; }});
    reject({file, hash, allowDocument});
    reject({d.write("copy.md", "first"), hash, allowDocument});
    reject({copy, hash, [&](const std::string&) {
        if (++checks == 2) d.write("secret-name.txt", "other");
        return std::string();
    }});
    EXPECT_EQ(checks.load(), 2);
    EXPECT_EQ(calls.load(), 0);
    EXPECT_TRUE(target.files().empty());
}

TEST(DocumentIndexTest, AReadyCopyCannotReplaceAnEditWithTheSameSizeAndTimestamp) {
    TempDir d;
    const auto file = d.write("report.txt", "first");
    const auto copy = d.write("copy.txt", "first");
    const auto modified = fs::last_write_time(file);
    Coordinator queue({});
    Coordinator::Snapshot source{copy, FileStateTracker::hashFile(file), allowDocument};
    const auto upload = queue.submit(file, 7, allowDocument, source);
    ASSERT_TRUE(reaches(queue, upload, JobState::Ready));
    d.write("report.txt", "later");
    fs::last_write_time(file, modified);
    DocumentIndex target({}, "", {}, true);
    target.indexFile(file);
    const auto revision = target.exportRevision(file);
    std::vector<std::string> evicted;
    EXPECT_THROW(queue.install(upload, target, file, 7, allowDocument, evicted), std::runtime_error);
    EXPECT_EQ(target.exportText(file, revision), "later");
    EXPECT_TRUE(evicted.empty());
}

TEST(DocumentIndexTest, AReaderFailureNamesOnlyTheOriginalDocument) {
    TempDir d;
    const auto file = d.write("public-report.docx", "broken");
    const auto copy = d.write("private-snapshot.docx", "broken");
    Coordinator queue({});
    Coordinator::Snapshot source{copy, FileStateTracker::hashFile(file), allowDocument};
    const auto upload = queue.submit(file, 1, allowDocument, source);
    ToolRegistry tools;
    DocumentIndex target({}, "", {}, true);
    target.registerTools(tools, allowDocument);
    const auto result = queue.indexViaTool(tools, target, upload, file, 1, allowDocument, allowDocument, stopIfStuck());
    ASSERT_EQ(result.value("status", ""), "error") << result.dump();
    const auto error = result.value("error", "");
    EXPECT_NE(error.find("public-report.docx"), std::string::npos);
    EXPECT_NE(error.find("not a valid .docx"), std::string::npos);
    EXPECT_EQ(result.dump().find("private-snapshot"), std::string::npos);
    EXPECT_TRUE(target.files().empty());
}

TEST(DocumentIndexTest, APreparedInstallBelongsToOneCheckedCallEvenWhenAHookIndexesTheSameFile) {
    TempDir d;
    const auto file = d.write("lease.txt", "deposit");
    std::atomic<int> reads{0};
    Coordinator queue({}, [&](const auto& texts) {
        ++reads;
        return letterEmbed(texts);
    }, "letters");
    Coordinator::Turn turn(queue);
    const auto upload = queue.submit(file, 1, allowDocument);
    int direct = 0;
    DocumentIndex target([&](const auto& texts) {
        ++direct;
        return letterEmbed(texts);
    }, "letters", {}, true);
    ToolRegistry tools;
    target.registerTools(tools, allowDocument);
    bool nested = false;
    const json request = {{"path", file}};
    tools.setPreCheck([&](const ToolInfo&, const json& args) -> std::optional<json> {
        EXPECT_EQ(args, request);  // No token reaches approval cards or history.
        if (!nested) {
            nested = true;
            const auto inner = tools.executeTool("index_document", args);
            EXPECT_EQ(inner.value("status", ""), "success") << inner.dump();
            EXPECT_EQ(direct, 1);
            EXPECT_EQ(queue.status(upload).state, JobState::Queued);
        }
        return std::nullopt;
    });
    const auto result = queue.indexViaTool(tools, target, upload, file, 1, allowDocument, allowDocument, stopIfStuck());
    EXPECT_TRUE(nested);
    ASSERT_EQ(result.value("status", ""), "success") << result.dump();
    EXPECT_EQ(result.at("indexed").at(0).at("file"), file);
    EXPECT_EQ(direct, 1);
    EXPECT_EQ(reads.load(), 1);
    EXPECT_EQ(queue.status(upload).state, JobState::Ready);
    tools.setPreCheck({});
    EXPECT_EQ(tools.executeTool("index_document", request).value("status", ""), "success");
    EXPECT_EQ(direct, 2);
}

TEST(DocumentIndexTest, ARefusedOrRewrittenPreparedCallCannotReadEitherFile) {
    TempDir d;
    const auto file = d.write("selected.txt", "selected");
    const auto other = d.write("unrelated.txt", "unrelated");
    std::atomic<int> requests{0};
    Coordinator queue({});
    Coordinator::Turn turn(queue);
    const auto upload = queue.submit(file, 1, allowDocument);
    DocumentIndex target({}, "", {}, true), wrong({}, "", {}, true);
    const auto lease = [&](const std::string&) {
        ++requests;
        return std::string();
    };
    const auto reject = [&](ToolRegistry& tools) {
        const auto result = queue.indexViaTool(tools, target, upload, file, 1, lease, allowDocument, stopIfStuck());
        EXPECT_EQ(result.value("status", ""), "error") << result.dump();
        EXPECT_EQ(queue.status(upload).state, JobState::Queued);
        EXPECT_TRUE(target.files().empty());
        EXPECT_EQ(requests.load(), 0);
    };
    ToolRegistry tools, noWorkspace, otherAgent;
    wrong.registerTools(otherAgent, allowDocument);
    reject(otherAgent);
    EXPECT_TRUE(wrong.files().empty());
    target.registerTools(noWorkspace);
    reject(noWorkspace);
    bool allowed = false;
    target.registerTools(tools, [&](const std::string&) { return allowed ? "" : "Access was removed"; });
    reject(tools);
    allowed = true;
    tools.setSettingsCheck([](const ToolInfo&, const json&) -> std::optional<json> {
        return json{{"status", "error"}, {"error", "Disabled in settings"}};
    });
    reject(tools);
    tools.setSettingsCheck({});
    tools.setCallGate([](const ToolInfo&, const json&) { return "Requires approval"; });
    reject(tools);  // No approval callback.
    tools.setCallGate({});
    tools.setArgRewrite([&](const ToolInfo&, json& args) { args["path"] = other; });
    reject(tools);
    tools.setArgRewrite({});
    tools.withholdTools({"index_document"});
    reject(tools);
}

TEST(DocumentIndexTest, APreparedWaitRechecksTheWorkspaceAndNeverReadsColdOnStopOrCancellation) {
    TempDir d;
    const auto file = d.write("joined.txt", "joined");
    FirstBatch batch;
    Coordinator queue({}, [&](const auto& texts) { return batch.embed(texts); }, "letters");
    const auto upload = queue.submit(file, 1, allowDocument);
    ASSERT_TRUE(batch.started());
    DocumentIndex target(letterEmbed, "letters", {}, true);
    ToolRegistry tools;
    bool allowed = true;
    target.registerTools(tools, [&](const std::string&) { return allowed ? "" : "Detached"; });
    const auto index = [&](Coordinator::Stop stop) {
        return queue.indexViaTool(tools, target, upload, file, 1, allowDocument, allowDocument, stop);
    };
    int polls = 0;
    EXPECT_EQ(index([&] { return ++polls >= 3; }).value("status", ""), "error");
    EXPECT_EQ(queue.status(upload).state, JobState::Running);
    const auto deadline = stopIfStuck();
    polls = 0;
    const auto refused = index([&] {
        if (++polls == 3) {
            allowed = false;
            batch.release.set_value();
        }
        return deadline();
    });
    EXPECT_EQ(refused.value("status", ""), "error") << refused.dump();
    EXPECT_NE(refused.value("error", "").find("Detached"), std::string::npos);
    EXPECT_EQ(queue.status(upload).state, JobState::Ready);
    EXPECT_TRUE(target.files().empty());
    allowed = true;
    queue.cancel(upload);
    EXPECT_EQ(index(stopIfStuck()).value("status", ""), "error");
    EXPECT_TRUE(target.files().empty());
    EXPECT_EQ(batch.calls.load(), 1);
}

TEST(DocumentIndexTest, QueuedEmbeddingBatchesKeepTheOrderAndScoresOfTheDirectRead) {
    TempDir d;
    std::string text;
    for (int i = 0; i < 100; ++i) text += "inventory count for the warehouse " + std::to_string(i) + "\n\n";
    const auto file = d.write("inventory.txt", text);
    const ChunkingConfig chunks{10, 0};
    std::vector<size_t> calls;
    const auto count = [&](const auto& texts) {
        calls.push_back(texts.size());
        return letterEmbed(texts);
    };
    DocumentIndex cold(count, "letters", chunks, true), target(letterEmbed, "letters", chunks, true);
    const auto total = cold.indexFile(file);
    ASSERT_GT(total, 32u);
    ASSERT_EQ(calls, (std::vector<size_t>{total}));
    calls.clear();
    Coordinator queue({}, count, "letters", chunks);
    const auto ticket = queue.submit(file, 1, allowDocument);
    std::vector<std::string> evicted;
    ASSERT_EQ(queue.install(ticket, target, file, 1, allowDocument, evicted, stopIfStuck()), total);
    ASSERT_EQ(calls.size(), (total + 31) / 32);
    EXPECT_EQ(calls.front(), 32u);
    EXPECT_EQ(calls.back(), (total - 1) % 32 + 1);
    EXPECT_EQ(target.passages(file), cold.passages(file));
    const auto queued = target.query("warehouse 76"), direct = cold.query("warehouse 76");
    ASSERT_FALSE(direct.empty());
    ASSERT_EQ(queued.size(), direct.size());
    for (size_t i = 0; i < direct.size(); ++i) {
        EXPECT_EQ(queued[i].chunk.text, direct[i].chunk.text);
        EXPECT_DOUBLE_EQ(queued[i].score, direct[i].score);
    }
}

TEST(DocumentIndexTest, EvaluationUsesOnlyReturnedPassagesAndCountsCharacters) {
    TempDir d;
    DocumentIndex idx;
    ToolRegistry reg;
    idx.registerTools(reg);
    const auto shortFile = d.write("short.txt", u8"invoice 金額金額金額金額金額金額金額金額");
    idx.indexFile(shortFile);
    idx.indexFile(d.write("long.txt", "Invoice totals include all orders entered after the start of the current quarter."));
    json args = {{"query", "invoice"}, {"literal", true}, {"exact_file", shortFile}};
    EXPECT_FALSE(reg.executeTool("query_documents", args).contains("evaluation"));
    args["evaluate"] = true;
    auto result = reg.executeTool("query_documents", args);
    EXPECT_EQ(result["evaluation"]["keyword_overlap"], 1);
    EXPECT_EQ(result["evaluation"]["sufficient"], false);
    args.erase("exact_file");
    args["literal"] = false;
    args["query"] = "invoice missing";
    result = reg.executeTool("query_documents", args);
    EXPECT_EQ(result["evaluation"]["keyword_overlap"], 0.5);
    EXPECT_EQ(result["evaluation"]["confidence"], "medium");
    EXPECT_EQ(result["evaluation"]["sufficient"], true);
    args["literal"] = true;
    result = reg.executeTool("query_documents", args);
    EXPECT_EQ(result["evaluation"]["keyword_overlap"], 0);
    EXPECT_EQ(result["evaluation"]["confidence"], "low");
}

TEST(DocumentIndexTest, LiteralSearchPreservesOriginalTextAndNeverEmbedsQuery) {
    TempDir d;
    std::vector<std::string> embedded;
    DocumentIndex idx([&](const std::vector<std::string>& inputs) {
        embedded.insert(embedded.end(), inputs.begin(), inputs.end());
        return letterEmbed(inputs);
    }, "letters");
    ToolRegistry reg;
    idx.registerTools(reg);
    const std::string original = u8"الكِتَابُ رقم ١٢٣٤ محفوظ. REF-४८७. 早⼄⼥綾⾹. ΟΣ Straße.";
    const auto file = d.write("current.txt", original);
    idx.indexFile(file);
    idx.indexFile(d.write("archive.txt", "ref-487"));
    ASSERT_EQ(embedded.size(), 2u);
    EXPECT_EQ(embedded.front(), u8"الكتاب رقم 1234 محفوظ. REF-487. 早乙女綾香. ΟΣ Straße.");
    json args = {{"literal", true}, {"top_k", 1}, {"query", "ref-487"}};
    const auto both = reg.executeTool("query_documents", args);
    ASSERT_EQ(both["count"], 2) << both;
    ASSERT_EQ(both["results"].size(), 1u);
    EXPECT_EQ(both["retrieval"], "literal");
    args["exact_file"] = file;
    for (const auto* text : {u8"ﻛﺘﺎب رقم 1234", u8"早乙女綾香", "ref-487", u8"ος", "STRASSE"}) {
        args["query"] = text;
        const auto result = reg.executeTool("query_documents", args);
        ASSERT_EQ(result["count"], 1) << result;
        EXPECT_EQ(result["results"][0]["file"], file);
        EXPECT_EQ(result["results"][0]["text"], original);
    }
    args["query"] = "REF.487";
    const auto noMatch = reg.executeTool("query_documents", args);
    EXPECT_EQ(noMatch["count"], 0) << noMatch;
    args["query"] = "   ";
    const auto blank = reg.executeTool("query_documents", args);
    EXPECT_EQ(blank["status"], "error");
    EXPECT_EQ(embedded.size(), 2u);
    idx.query(u8"١٢٣٤");
    EXPECT_EQ(embedded.back(), "1234");
    DocumentIndex keyword;
    keyword.indexFile(file);
    EXPECT_EQ(keyword.query("487").size(), 1u);
}

TEST(DocumentIndexTest, ExactFileCanRankBelowGlobalVectorCutoff) {
    TempDir d;
    DocumentIndex idx(letterEmbed, "letters");
    const auto selected = d.write("selected.txt", "zzzz");
    idx.indexFile(selected);
    for (int i = 0; i < 70; ++i) idx.indexFile(d.write(std::to_string(i) + ".txt", "aaaa"));
    const auto hits = idx.query("aa", 1, selected, true);
    ASSERT_EQ(hits.size(), 1u);
    EXPECT_EQ(hits.front().chunk.file, selected);
}

TEST(DocumentIndexTest, ARelativeIndexReportsTheAbsoluteFileItRead) {
    TempDir d(fs::current_path());
    d.write("manual.txt", "The filter needs replacing in September.");
    const auto relative = d.path.filename() / "manual.txt";
    DocumentIndex idx;
    ToolRegistry reg;
    idx.registerTools(reg);
    const auto result = reg.executeTool("index_document", {{"path", relative.u8string()}});
    ASSERT_EQ(result["indexed"].size(), 1u) << result;
    EXPECT_EQ(result["indexed"][0]["file"], (d.path / "manual.txt").u8string());
}

TEST(DocumentIndexTest, FolderDepthAndExactPathConstrainSearch) {
    TempDir d;
    d.write("report.txt", "Quarterly revenue from books.");
    fs::create_directories(d.path / "archive");
    d.write("archive/report.txt", "Quarterly revenue from music.");
    d.write("archive/report.txt.bak.txt", "Quarterly revenue from shows.");
    DocumentIndex idx;
    ToolRegistry reg;
    idx.registerTools(reg);
    json args = {{"path", d.path.string()}, {"recursive", false}};
    const auto top = reg.executeTool("index_document", args);
    ASSERT_EQ(top["indexed"].size(), 1u) << top;
    EXPECT_EQ(top["indexed"][0]["file"], (d.path / "report.txt").string());
    args.erase("recursive");
    const auto all = reg.executeTool("index_document", args);
    ASSERT_EQ(all["indexed"].size(), 3u) << all;

    json query = {{"query", "revenue"}, {"file", "report.txt"}};
    const auto partial = reg.executeTool("query_documents", query);
    ASSERT_EQ(partial["results"].size(), 3u) << partial;
    query["exact_file"] = (d.path / "archive" / "report.txt").string();
    const auto ambiguous = reg.executeTool("query_documents", query);
    EXPECT_EQ(ambiguous["status"], "error");
    query.erase("file");
    const auto one = reg.executeTool("query_documents", query);
    ASSERT_EQ(one["results"].size(), 1u) << one;
    EXPECT_EQ(one["results"][0]["file"], query["exact_file"]);
    query["exact_file"] = "report.txt";
    const auto missing = reg.executeTool("query_documents", query);
    EXPECT_EQ(missing["results"], json::array()) << missing;
    query["exact_file"] = "";
    const auto empty = reg.executeTool("query_documents", query);
    EXPECT_EQ(empty["status"], "error");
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

TEST(DocumentIndexTest, EightShortReportsFitWithoutOverridingAnExplicitLimit) {
    TempDir d;
    DocumentIndex idx;
    ToolRegistry reg;
    idx.registerTools(reg);
    std::string text = "Revenue ";
    for (int i = 0; i < 500; ++i) text += u8"金";
    for (int i = 0; i < 8; ++i) idx.indexFile(d.write("region" + std::to_string(i) + ".txt", text));
    idx.indexFile(d.write("unrelated.txt", "PISTACHIOS"));
    json args = {{"query", "revenue"}};
    auto result = reg.executeTool("query_documents", args);
    EXPECT_EQ(result["results"].size(), 8u);
    EXPECT_EQ(result.dump().find("PISTACHIOS"), std::string::npos);
    args["top_k"] = 3;
    EXPECT_EQ(reg.executeTool("query_documents", args)["results"].size(), 3u);
    args.erase("top_k");
    args["literal"] = true;
    EXPECT_EQ(reg.executeTool("query_documents", args)["results"].size(), 5u);
}

TEST(DocumentIndexTest, CapacityKeepsRecentlyReadFilesAndRevokesEvictedExports) {
    TempDir d;
    const auto first = d.write("first.txt", "quarterly revenue");
    const auto second = d.write("second.txt", "quarterly margin");
    const auto third = d.write("third.txt", "quarterly expenses");
    for (bool literal : {false, true}) {
        DocumentIndex idx({}, "", {}, true);
        idx.setCapacity(2, 0);
        ToolRegistry reg;
        idx.registerTools(reg);
        idx.indexFile(first);
        idx.indexFile(second);
        const auto token = idx.exportRevision(second);
        const auto read = reg.executeTool("query_documents", {{"query", "revenue"}, {"literal", literal},
                                                              {"exact_file", first}});
        ASSERT_EQ(read["results"].size(), 1u);
        const auto added = reg.executeTool("index_document", {{"path", third}});
        EXPECT_EQ(added["evicted"], json::array({second}));
        EXPECT_THROW(idx.exportText(second, token), std::invalid_argument);
        EXPECT_EQ(idx.files().count(first), 1u);
        EXPECT_EQ(idx.files().count(third), 1u);
        idx.indexFile(first);
        EXPECT_EQ(idx.files().size(), 2u);
    }
}

TEST(DocumentIndexTest, ChunkCapacityRejectsOversizeReplacementAndDoesNotReloadUnchangedWatches) {
    TempDir d;
    DocumentIndex idx({}, "", ChunkingConfig{20, 0}, true);
    idx.setCapacity(0, 2);
    const auto first = d.write("a.txt", "original");
    idx.indexFile(first);
    const auto revision = idx.exportRevision(first);
    // Long, indivisible lines stay whole. Three paragraphs exceed the passage budget.
    const auto paragraph = std::string(100, 'a');
    d.write("a.txt", paragraph + "\n\n" + paragraph + "\n\n" + paragraph);
    EXPECT_THROW(idx.indexFile(first), std::runtime_error);
    EXPECT_EQ(idx.exportText(first, revision), "original");
    idx.clear();
    d.write("a.txt", "one");
    d.write("b.txt", "two");
    d.write("c.txt", "three");
    const auto change = idx.watchDirectory(d.path.string());
    ASSERT_EQ(change.evicted.size(), 1u);
    EXPECT_EQ(change.evicted.front(), first);
    EXPECT_EQ(idx.files().size(), 2u);
    EXPECT_TRUE(idx.refreshWatched().empty());
    d.write("d.txt", "four");
    EXPECT_EQ(idx.refreshWatched().evicted.size(), 1u);
    EXPECT_EQ(idx.files().size(), 2u);
}

TEST(DocumentIndexTest, HostPassageLimitAppliesToAutomaticExplicitAndLiteralQueries) {
    TempDir d;
    DocumentIndex idx;
    ToolRegistry reg;
    idx.registerTools(reg, {}, 2);
    for (int i = 0; i < 4; ++i) idx.indexFile(d.write(std::to_string(i) + ".txt", "revenue"));
    json args = {{"query", "revenue"}};
    EXPECT_EQ(reg.executeTool("query_documents", args)["results"].size(), 2u);
    for (bool literal : {false, true}) {
        args["literal"] = literal;
        args["top_k"] = 20;
        const auto result = reg.executeTool("query_documents", args);
        EXPECT_EQ(result["results"].size(), 2u);
        if (literal) EXPECT_EQ(result["count"], 4);
        args["top_k"] = 1;
        EXPECT_EQ(reg.executeTool("query_documents", args)["results"].size(), 1u);
    }
}

TEST(DocumentIndexTest, AutomaticBudgetGrowsWithTheSelectedFileAndExplicitLimitsStillWin) {
    TempDir d;
    DocumentIndex idx({}, "", ChunkingConfig{80, 0});
    ToolRegistry reg;
    idx.registerTools(reg);
    const auto other = d.write("other.txt", "revenue");
    idx.indexFile(other);
    for (const auto& [sections, limit] : std::vector<std::pair<int, size_t>>{{2800, 20}, {4800, 25}}) {
        std::string report;
        for (int i = 0; i < sections; ++i) report += "Total quote price. ";
        ASSERT_GT(report.size(), limit * 2000) << "exercise the ranked budget, not whole-index coverage";
        const auto path = d.write("large.txt", report);
        const auto count = idx.indexFile(path);
        ASSERT_GT(count, limit == 20 ? 100u : 200u);
        if (limit == 20) ASSERT_LE(count, 200u);
        json args = {{"query", "quote"}, {"exact_file", path}};
        const auto result = reg.executeTool("query_documents", args);
        EXPECT_EQ(result["results"].size(), limit);
        args["top_k"] = 50;
        EXPECT_EQ(reg.executeTool("query_documents", args)["results"].size(), 20u);
    }
}

TEST(DocumentIndexTest, ALongQuoteCannotCrowdOutTheOtherFiveFiles) {
    TempDir d;
    std::string quote;
    for (int i = 0; i < 1400; ++i) quote += "Total quote price. ";
    for (const bool hybrid : {false, true}) {
        const auto embed = [](const std::vector<std::string>& inputs) {
            std::vector<std::vector<float>> out;
            for (const auto& text : inputs) {
                if (text.find("due") != std::string::npos) out.push_back({0, 1});
                else out.push_back({1, 0});
            }
            return out;
        };
        DocumentIndex idx(hybrid ? EmbedFunction(embed) : EmbedFunction{}, "quotes", ChunkingConfig{80, 0});
        ToolRegistry reg;
        idx.registerTools(reg);
        const auto main = d.write("vendorA.txt", quote);
        const auto large = idx.indexFile(main);
        ASSERT_GT(large, 50u);
        ASSERT_LE(large + 5, 100u);
        for (int i = 1; i <= 5; ++i) {
            const auto offer = hybrid ? "Amount due " : "Amount due for this quote ";
            idx.indexFile(d.write("vendor" + std::to_string(i) + ".txt", offer + std::to_string(i * 100)));
        }
        idx.indexFile(d.write("excluded.txt", "Total quote price. PRIVATE"));
        json args = {{"query", "total quote price"}, {"file", "vendor"}};
        const auto balanced = reg.executeTool("query_documents", args);
        const auto& hits = balanced.at("results");
        ASSERT_EQ(hits.size(), 15u) << balanced.dump().substr(0, 300);
        EXPECT_EQ(hits.dump().find("PRIVATE"), std::string::npos);
        for (size_t j = 1; j < hits.size(); ++j)
            EXPECT_LE(hits[j]["score"], hits[j - 1]["score"]);
        for (int i = 1; i <= 5; ++i)
            EXPECT_NE(hits.dump().find("vendor" + std::to_string(i) + ".txt"), std::string::npos);
        args["top_k"] = 10;
        const auto limited = reg.executeTool("query_documents", args);
        ASSERT_EQ(limited["results"].size(), 10u);
        for (size_t j = 0; j < 10; ++j) {
            EXPECT_EQ(hits[j], limited["results"][j]);
            EXPECT_EQ(hits[j]["file"], main);
        }
        args.erase("file");
        args.erase("top_k");
        args["exact_file"] = main;
        EXPECT_EQ(reg.executeTool("query_documents", args)["results"].size(), 10u);
    }
}

// Regression from test_query_keyword_fusion.py: weak overlap with a
// running header must not displace the best semantic and keyword evidence.
TEST(DocumentIndexTest, WeakHeaderCannotBuryTheStrongestHybridMatches) {
    TempDir d;
    DocumentIndex idx([](const std::vector<std::string>& texts) {
        std::vector<std::vector<float>> out;
        for (const auto& text : texts) {
            if (text == "cost schedule") out.push_back({-1, 0});
            else if (text.find("header") != std::string::npos) out.push_back({0.6f, 0.8f});
            else out.push_back({1, 0});
        }
        return out;
    }, "test");
    ToolRegistry reg;
    idx.registerTools(reg);
    const auto keyword = d.write("schedule.txt", "cost schedule");
    const auto semantic = d.write("quote.txt", "Annual price is $40.");
    std::string header = "cost header";
    for (int i = 0; i < 80; ++i) header += " appendix";
    idx.indexFile(keyword);
    idx.indexFile(semantic);
    idx.indexFile(d.write("appendix.txt", header));

    const auto result = reg.executeTool("query_documents", {{"query", "cost"}, {"top_k", 2}});
    const auto& hits = result.at("results");
    ASSERT_EQ(hits.size(), 2u);
    EXPECT_EQ(hits[0]["file"], semantic);
    EXPECT_EQ(hits[1]["file"], keyword);
    EXPECT_EQ(hits[0]["score"], 0.5);
    EXPECT_EQ(hits[1]["score"], 0.5);
    const auto filtered = reg.executeTool("query_documents", {{"query", "cost"}, {"exact_file", keyword}});
    EXPECT_EQ(filtered["results"][0]["score"], 1.0) << "nonpositive dense scores use rank alone";
    EXPECT_LT(idx.query("cost", 1).front().score, 0.04) << "code search keeps its original scale";
}

TEST(DocumentIndexTest, DocumentQuestionsBatchVariantsAndGiveEachPassageOneDenseRank) {
    TempDir d;
    using Vectors = std::vector<std::vector<float>>;
    std::vector<std::string> last;
    bool incomplete = false;
    DocumentIndex idx([&](const std::vector<std::string>& keys) {
        last = keys;
        Vectors out;
        for (const auto& key : keys) {
            if (key == "Glossary" || key == "GPU definition") out.push_back({1, 0});
            else if (key == "Other") out.push_back({0, 1});
            else out.push_back({-0.6f, 0.8f});
        }
        if (incomplete) out.pop_back();
        return out;
    }, "test");
    ToolRegistry reg;
    idx.registerTools(reg);
    const auto other = d.write("other.txt", "Other");
    idx.indexFile(other);
    idx.indexFile(d.write("glossary.txt", "Glossary"));
    json args = {{"query", "What is GPU?"}};
    const auto result = reg.executeTool("query_documents", args);
    EXPECT_EQ(last, (std::vector<std::string>{"What is GPU?", "gpu", "GPU definition", "GPU explanation"}));
    ASSERT_EQ(result["results"].size(), 2u) << result;
    EXPECT_EQ(result["results"][0]["text"], "Glossary");
    EXPECT_EQ(result["results"][0]["score"], 0.5);  // the semantic channel contributes once
    args["exact_file"] = other;
    const auto filtered = reg.executeTool("query_documents", args);
    ASSERT_EQ(filtered["results"].size(), 1u) << filtered;
    EXPECT_EQ(filtered["results"][0]["file"], other);
    args["query"] = "How to index the folder?";
    reg.executeTool("query_documents", args);
    EXPECT_EQ(last, (std::vector<std::string>{"How to index the folder?", "index folder",
                                              "index the folder steps", "index the folder guide"}));
    args["query"] = "folder";
    reg.executeTool("query_documents", args);
    EXPECT_EQ(last, (std::vector<std::string>{"folder"}));
    idx.query("What is GPU?");
    EXPECT_EQ(last, (std::vector<std::string>{"What is GPU?"})) << "code search uses the original query";

    incomplete = true;
    args["query"] = "What is GPU?";
    const auto failed = reg.executeTool("query_documents", args);
    EXPECT_EQ(failed["status"], "error") << failed;
    EXPECT_NE(failed["error"].get<std::string>().find("3 vectors for 4 search keys"), std::string::npos);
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

TEST(DocumentIndexTest, PdftotextMustBeAskedForUtf8OnEveryPlatform) {
    TempDir d;
    const std::string text = "Café … 12 €";
    const std::string pdf = d.write("cafe prices.pdf", text);
    const fs::path bin = d.path / "pdf tools";
    fs::create_directories(bin);
#ifdef _WIN32
    std::ofstream(bin / "pdftotext.cmd")
        << "@echo off\nif not \"%~1 %~2 %~3 %~5\"==\"-layout -enc UTF-8 -\" exit /b 41\n"
           "type \"%~4\"\n";
#else
    std::ofstream(bin / "pdftotext")
        << "#!/bin/sh\n[ \"$1 $2 $3 $5\" = '-layout -enc UTF-8 -' ] || exit 41\n/bin/cat \"$4\"\n";
    fs::permissions(bin / "pdftotext", fs::perms::owner_exec, fs::perm_options::add);
#endif
    testsupport::EnvGuard path("PATH");
    path.set(bin.u8string());
    const auto pages = DocumentIndex::extractPages(pdf);
    ASSERT_EQ(pages.size(), 1u);
    EXPECT_EQ(pages.front().second, text);
}

TEST(DocumentIndexTest, AReaderThatExitsSilentlyCannotIndexPartialText) {
    TempDir d;
    const std::string pdf = d.write("report.pdf", "%PDF-1.4\n");
#ifdef _WIN32
    std::ofstream(d.path / "pdftotext.cmd")
        << "@echo off\necho partial\nexit /b " << static_cast<int>(0xC0000374u) << '\n';
    const std::string code = "exit code 0xC0000374";
    const std::string advice = "Update or remove that program";
#else
    std::ofstream(d.path / "pdftotext") << "#!/bin/sh\necho partial\nexit 17\n";
    fs::permissions(d.path / "pdftotext", fs::perms::owner_exec, fs::perm_options::add);
    const std::string code = "exit code 17";
    const std::string advice = "save a new copy";
#endif
    testsupport::EnvGuard path("PATH");
    path.set(d.path.u8string());
    DocumentIndex idx;
    ToolRegistry registry;
    idx.registerTools(registry);
    const json r = registry.executeTool("index_document", {{"path", pdf}});
    ASSERT_EQ(r.value("status", ""), "error") << r.dump();
    EXPECT_TRUE(idx.files().empty());
    const auto why = r.value("error", "");
    EXPECT_NE(why.find(code), std::string::npos) << why;
    EXPECT_NE(why.find(advice), std::string::npos) << why;
}

TEST(DocumentIndexTest, PagesWithoutTextAreNamed) {
    TempDir d;
    const std::string mixed = (d.path / "mixed.pdf").string();
    std::ofstream(mixed, std::ios::binary) << test::pdfWithBlankPages();
    DocumentIndex idx({}, "", {}, true);
    ToolRegistry registry;
    idx.registerTools(registry);
    const json indexed = registry.executeTool("index_document", {{"path", mixed}});
    ASSERT_EQ(indexed.value("status", ""), "success") << indexed.dump();
    EXPECT_EQ(indexed["indexed"][0].value("pages_without_text", ""), "2-3, 5") << indexed.dump();
    EXPECT_NE(indexed.value("note", "").find("scanned"), std::string::npos) << indexed.dump();
    const json found = registry.executeTool("query_documents", {{"query", "deposit"}});
    ASSERT_EQ(found["pages_without_text"].size(), 1u) << found.dump();
    EXPECT_EQ(found["pages_without_text"].begin().value(), "2-3, 5");
    const json listed = registry.executeTool("list_indexed_documents", json::object());
    EXPECT_EQ(listed["documents"][0].value("pages_without_text", ""), "2-3, 5") << listed.dump();
    const auto revision = idx.exportRevision(mixed);
    const auto extracted = idx.exportText(mixed, revision);
    const auto first = extracted.find("dollars");
    ASSERT_NE(first, std::string::npos);
    const auto midPage = idx.pageCoverage(mixed, revision, first);
    EXPECT_EQ(midPage.covered, "");
    EXPECT_EQ(midPage.partial, "1");
    EXPECT_EQ(midPage.missing, "4");
    EXPECT_EQ(midPage.withoutText, "2-3, 5");
    const auto onePage = idx.pageCoverage(mixed, revision, first + std::string("dollars").size());
    EXPECT_EQ(onePage.covered, "1");
    EXPECT_EQ(onePage.partial, "");
    EXPECT_EQ(onePage.missing, "4");
    EXPECT_EQ(idx.pageCoverage(mixed, revision, extracted.size()).covered, "1, 4");
    // Once the file has text throughout, nothing is left over from the earlier version.
    d.write("mixed.pdf", "");
    fs::copy_file(kNorthwind, fs::u8path(mixed), fs::copy_options::overwrite_existing);
    EXPECT_FALSE(registry.executeTool("index_document", {{"path", mixed}}).contains("note"));
    EXPECT_THROW(idx.pageCoverage(mixed, revision, extracted.size()), std::invalid_argument);
}

#ifndef _WIN32
TEST(DocumentIndexTest, ALockedPdfTellsTheAgentToAskForThePassword) {
    TempDir d;
    const std::string pdf = d.write("locked.pdf", "%PDF-1.4\n");
    // A stand-in pdftotext that fails the way poppler does on a locked PDF.
    const fs::path bin = d.path / "bin";
    fs::create_directories(bin);
    std::ofstream(bin / "pdftotext")
        << "#!/bin/sh\necho 'Command Line Error: Incorrect password' >&2\nexit 1\n";
    fs::permissions(bin / "pdftotext",
                    fs::perms::owner_read | fs::perms::owner_write | fs::perms::owner_exec,
                    fs::perm_options::replace);
    PathPrefix path(bin);
    try {
        DocumentIndex::extractPages(pdf);
        FAIL() << "a locked PDF was read";
    } catch (const std::runtime_error& e) {
        const std::string why = e.what();
        EXPECT_NE(why.find("locked.pdf"), std::string::npos) << why;
        EXPECT_NE(why.find("password-protected"), std::string::npos) << why;
        EXPECT_NE(why.find("save an unlocked copy"), std::string::npos) << why;
        EXPECT_NE(why.find("Never guess or try passwords"), std::string::npos) << why;
    }
}
#endif

TEST(DocumentIndexTest, AMissingPdfReaderSaysWhatToInstallOrUseInstead) {
    const MissingDocumentReader missing("C:/docs/report.pdf", "pdftotext");
    const std::string user = MissingDocumentReader::remedy("report.pdf", "pdftotext");
    for (const char* part : {"report.pdf", "pdftotext", "not installed", "poppler", "Full-featured", "Settings > Models",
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

TEST(DocumentIndexTest, APathInTheHomeFolderIsJudgedAndIndexedThere) {
    testsupport::ScopedHome home;
    std::ofstream(home.path() / "policy.txt") << "Remote work requires manager approval.";
    DocumentIndex idx;
    ToolRegistry reg;
    std::vector<std::string> judged;
    idx.registerTools(reg, [&judged](const std::string& p) {
        judged.push_back(p);
        return std::string();
    });
    const json r = reg.executeTool("index_document", json{{"path", "~/policy.txt"}});
    EXPECT_EQ(r["status"], "success") << r.dump();
    ASSERT_FALSE(judged.empty());
    EXPECT_TRUE(fs::equivalent(fs::u8path(judged[0]), home.path() / "policy.txt")) << judged[0];
    EXPECT_EQ(idx.files().count((home.path() / "policy.txt").u8string()), 1u);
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

    DocumentIndex idx({}, "", {}, true);
    EXPECT_GE(idx.indexFile(pptx), 10u);
    EXPECT_TRUE(idx.pageCoverage(pptx, idx.exportRevision(pptx), 0).missing.empty());
    auto hits = idx.query("Q3 runway investors", 3);
    ASSERT_FALSE(hits.empty());
    EXPECT_EQ(hits[0].chunk.page, 2);
    EXPECT_NE(hits[0].chunk.text.find("Slide 2"), std::string::npos);
}

TEST(DocumentIndexTest, PptxLineBreakInATableCellStaysInItsRow) {
    TempDir d;
    const std::string xml =
        R"(<p:sld><p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Plans</a:t></a:r><a:br/>)"
        R"(<a:r><a:t>2026</a:t></a:r></a:p></p:txBody></p:sp><a:tbl>)"
        R"(<a:tr><a:tc><a:p><a:r><a:t>Pro</a:t></a:r></a:p></a:tc>)"
        R"(<a:tc><a:p><a:r><a:t>SSO</a:t></a:r><a:br/><a:r><a:t>Audit  log</a:t></a:r></a:p>)"
        R"(<a:p><a:r><a:t>Support</a:t></a:r></a:p></a:tc></a:tr>)"
        R"(<a:tr><a:tc><a:p><a:r><a:t>Free</a:t></a:r></a:p></a:tc>)"
        R"(<a:tc><a:p><a:r><a:t>Chat</a:t></a:r></a:p></a:tc></a:tr>)"
        R"(</a:tbl></p:spTree></p:cSld></p:sld>)";
    const auto pages =
        DocumentIndex::extractPages(writeBinary(d.path / "plans.pptx", buildStoredZip({{"ppt/slides/slide1.xml", xml}})));
    ASSERT_EQ(pages.size(), 1u);
    EXPECT_EQ(pages[0].second, "Slide 1\nPlans\n2026\nPro | SSO Audit log Support\nFree | Chat");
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

TEST(DocumentIndexTest, FolderIndexReadsDataAndMdxButNeverEnvironmentFiles) {
    TempDir d;
    for (const auto& name : {"readme.mdx", "costs.csv", "table.TSV", "values.json", "build.bat", "view.tsx"})
        d.write(name, "quarterly figures");
    for (const auto& name : {".env", "private.env", "config.ENV", ".env.production.json", "credentials.json"})
        d.write(name, "private settings");
    DocumentIndex idx;
    ToolRegistry reg;
    idx.registerTools(reg, nullptr);
    const json res = reg.executeTool("index_document", json{{"path", d.path.string()}});
    ASSERT_EQ(res["status"], "success") << res.dump();
    std::vector<std::string> names;
    for (const auto& file : res["indexed"]) {
        names.push_back(fs::u8path(file.at("file").get<std::string>()).filename().u8string());
    }
    std::sort(names.begin(), names.end());
    EXPECT_EQ(names, (std::vector<std::string>{"build.bat", "costs.csv", "readme.mdx", "table.TSV",
                                               "values.json", "view.tsx"}));
}

TEST(DocumentIndexTest, WordIncludesAMovedRunOnlyAtItsDestination) {
    TempDir d;
    const auto file = writeBinary(d.path / "moved.docx", buildStoredZip({{"word/document.xml", R"xml(
        <w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:other="urn:other">
          <w:body><w:p><w:r><w:t>Old</w:t></w:r>
            <w:moveFrom w:id="1"><w:r><w:t> 100</w:t></w:r></w:moveFrom></w:p>
            <w:p><w:r><w:t>New</w:t></w:r>
              <w:moveTo w:id="2"><w:r><w:t> 100</w:t></w:r></w:moveTo>
              <other:moveFrom><w:r><w:t> due</w:t></w:r></other:moveFrom>
            </w:p></w:body>
        </w:document>)xml"}}));
    const auto pages = DocumentIndex::extractPages(file);
    ASSERT_EQ(pages.size(), 1u);
    EXPECT_EQ(pages.front().second, "Old\nNew 100 due");
}

TEST(DocumentIndexTest, WordPreservesCharacterElementsAndVisibleRunsInOrder) {
    TempDir d;
    const auto file = writeBinary(d.path / "run.docx", buildStoredZip({{"word/document.xml", R"xml(
        <w:document><w:body>
          <w:p><w:r><w:t>2019</w:t><w:noBreakHyphen/><w:t>2021</w:t>
            <w:ptab w:alignment="left"/><w:t>Q4</w:t><w:br w:type="page"/><w:t>East</w:t><w:cr/>
            <w:t/><w:t>25 &amp; </w:t><!-- <w:t>wrong</w:t> --><w:t><![CDATA[<50]]></w:t></w:r></w:p>
          <w:p/><w:p><w:r><w:t>before</w:t><w:tab/></w:r>
            <w:hyperlink><w:r><w:t>link</w:t></w:r></w:hyperlink>
            <mc:AlternateContent><mc:Choice><w:p><w:r><w:t>!</w:t></w:r></w:p></mc:Choice>
              <mc:Fallback><w:p><w:r><w:t>duplicate</w:t></w:r></w:p></mc:Fallback>
            </mc:AlternateContent></w:p>
        </w:body></w:document>)xml"}}));
    const auto pages = DocumentIndex::extractPages(file);
    ASSERT_EQ(pages.size(), 1u);
    EXPECT_EQ(pages.front().second, "2019-2021\tQ4\nEast\n25 & <50\nbefore\tlink!");
}

TEST(DocumentIndexTest, WordPreservesEmptyColumnsNestedTablesAndContentControls) {
    TempDir d;
    const auto file = writeBinary(d.path / "rows.docx", buildStoredZip({{"word/document.xml", R"xml(
        <x:document xmlns:x="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><x:body>
          <x:tbl><x:sdt><x:sdtContent><x:tr>
            <x:tc><x:p><x:r><x:t>North</x:t></x:r></x:p>
              <x:tbl><x:tr><x:tc><x:p><x:r><x:t>net</x:t></x:r></x:p></x:tc>
                <x:tc><x:p><x:r><x:t>5</x:t></x:r></x:p></x:tc></x:tr></x:tbl>
            </x:tc><x:tc/><x:tc><x:p><x:r><x:t>EUR</x:t></x:r></x:p></x:tc>
          </x:tr></x:sdtContent></x:sdt><x:tr><x:tc/><x:tc/></x:tr></x:tbl>
          <x:p><x:r><x:t>End</x:t></x:r></x:p>
        </x:body></x:document>)xml"}}));
    const auto pages = DocumentIndex::extractPages(file);
    ASSERT_EQ(pages.size(), 1u);
    EXPECT_EQ(pages.front().second, "North net | 5 |  | EUR\nEnd");
}

TEST(DocumentIndexTest, WordFollowsScopedNamespaceBindingsAndRequiresClosedContainers) {
    TempDir d;
    const std::string doc = R"xml(
        <x:document xmlns:x="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
                    xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
          <x:body><w:p><w:r><w:t>INV</w:t><x:noBreakHyphen/>
            <w:t xmlns:w="urn:example:other">not text</w:t><w:t>487</w:t></w:r></w:p>)xml";
    const auto file = [&](const std::string& suffix) {
        return writeBinary(d.path / "aliased.docx", buildStoredZip({{"word/document.xml", doc + suffix}}));
    };
    const auto pages = DocumentIndex::extractPages(file("</x:body></x:document>"));
    ASSERT_EQ(pages.size(), 1u);
    EXPECT_EQ(pages.front().second, "INV-487");
    EXPECT_THROW(DocumentIndex::extractPages(file("")), std::runtime_error);
    EXPECT_THROW(DocumentIndex::extractPages(file("</x:document>")), std::runtime_error);
    EXPECT_THROW(DocumentIndex::extractPages(file("</x:body>")), std::runtime_error);
}

TEST(DocumentIndexTest, WordRejectsAnIncompleteRunOrExcessiveNesting) {
    TempDir d;
    std::string deep;
    for (int i = 0; i < 140; ++i) deep += "<w:p>";
    for (int i = 0; i < 140; ++i) deep += "</w:p>";
    for (const auto& body : {deep, std::string("<w:p><w:t>truncated</w:p>")}) {
        const auto file = writeBinary(d.path / "broken.docx", buildStoredZip({{"word/document.xml",
            "<w:document><w:body>" + body + "</w:body></w:document>"}}));
        EXPECT_THROW(DocumentIndex::extractPages(file), std::runtime_error);
    }
}

TEST(DocumentIndexTest, EpubUsesTheSpineOnceInReadingOrder) {
    TempDir d;
    const auto book = writeBinary(d.path / "novel.epub", buildStoredZip({
        {"META-INF/container.xml", R"(<container><rootfiles><rootfile full-path="OPS/book.opf"/></rootfiles></container>)"},
        {"OPS/book.opf", R"(<package><opf:manifest>
            <opf:item id="later" href="second.html" media-type="text/html"/>
            <opf:item id="cover" href="cover.jpg" media-type="image/jpeg"/>
            <opf:item id="picture" href="cover.xhtml" media-type="application/xhtml+xml"/>
            <opf:item id="first" href="../Text/first%20part.xhtml#start" media-type="application/xhtml+xml"/>
            <opf:item id="toc" href="menu.xhtml" media-type="application/xhtml+xml"/>
          </opf:manifest><opf:spine>
            <opf:itemref idref="cover"/><opf:itemref idref="picture"/><opf:itemref idref="first"/>
            <opf:itemref idref="first"/><opf:itemref idref="later"/>
          </opf:spine></package>)"},
        {"OPS/cover.xhtml", "\xEF\xBB\xBF<html><body><img src='cover.jpg'/><!-- Image > text --></body></html>"},
        {"OPS/second.html", "<script>if (a < b) run()</script><p>Second page.</p>"},
        {"OPS/menu.xhtml", "<p>Unlisted</p>"},
        {"Text/first part.xhtml", "<!DOCTYPE html><html><head><title>Metadata</title></head><body>"
                                  "<script src='a.js'/><script>ignored()</script><style>hidden</style>"
                                  "<svg:svg/><style/><script/>"
                                  "<h1>First &amp; only</h1><p>Chapter 617.</p></body></html>"},
        {"META-INF/encryption.xml", R"(<enc:CipherReference URI="fonts/unused.ttf"/>)"},
    }));
    auto chapters = DocumentIndex::extractPages(book);
    ASSERT_EQ(chapters.size(), 2u);
    EXPECT_EQ(chapters[0].first, 1);
    EXPECT_NE(chapters[0].second.find("First & only"), std::string::npos);
    EXPECT_NE(chapters[0].second.find("Chapter 617."), std::string::npos);
    for (const auto* hidden : {"Metadata", "ignored()", "hidden", "Unlisted", "<h1>"})
        EXPECT_EQ(chapters[0].second.find(hidden), std::string::npos);
    EXPECT_EQ(chapters[1].first, 2);
    EXPECT_EQ(chapters[1].second, "Second page.");
    DocumentIndex idx({}, "", {}, true);
    ToolRegistry reg;
    idx.registerTools(reg, nullptr);
    const auto result = reg.executeTool("index_document", json{{"path", d.path.string()}});
    ASSERT_EQ(result["status"], "success") << result.dump();
    EXPECT_EQ(result["indexed"].size(), 1u);
    EXPECT_TRUE(idx.pageCoverage(book, idx.exportRevision(book), 0).missing.empty());
}

TEST(DocumentIndexTest, EpubRejectsMissingEncryptedAndUnreadableChapters) {
    TempDir d;
    auto check = [&](const std::string& href, const std::string& body, const std::string& encryption,
                     const std::string& reason) {
        const auto book = writeBinary(d.path / "bad.epub", buildStoredZip({
            {"META-INF/container.xml", R"(<rootfile full-path="book.opf"/>)"},
            {"book.opf", "<package><manifest><item id='a' href='" + href +
                         "' media-type='application/xhtml+xml'/></manifest>"
                         "<spine><itemref idref='a'/></spine></package>"},
            {"chapter.xhtml", body}, {"META-INF/encryption.xml", encryption},
        }));
        try {
            DocumentIndex::extractPages(book);
            FAIL() << "unexpected success for " << reason;
        } catch (const std::runtime_error& e) {
            EXPECT_NE(std::string(e.what()).find(reason), std::string::npos) << e.what();
        }
    };
    check("missing.xhtml", "body", "", "missing");
    check("https://example.invalid/chapter", "body", "", "path");
    check("../chapter.xhtml", "body", "", "path");
    check("chapter.xhtml", "body", R"(<CipherReference URI="./chapter%2Exhtml"/>)", "encrypted");
    check("chapter.xhtml", "<img src='picture.png'/>", "", "readable");
    check("chapter.xhtml", std::string(400001, '<'), "", "tags");
    check("chapter.xhtml", "<!DOCTYPE html [<!ENTITY test 'no'>]><p>&test;</p>", "", "valid");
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
    // .pages is on the unsupported list and no other test registers it (the registry is process-global).
    registerExtractor(".pages", [](const std::string&) { return std::string("Chapter one text 6621"); });
    TempDir d;
    const std::string book = d.write("novel.pages", "PK binary");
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

TEST(DocumentIndexTest, EpubMetadataHasASmallerLimitThanTheWholeArchive) {
    TempDir d;
    std::string zip = buildStoredZip({{"META-INF/container.xml", R"(<rootfile full-path="book.opf"/>)"}});
    patchCentral32(zip, 0, 24, 1024u * 1024u + 1);
    const auto err = extractError(writeBinary(d.path / "oversized.epub", zip));
    EXPECT_NE(err.find("limit of 1048576 bytes"), std::string::npos) << err;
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

std::string docxBodyFile(const TempDir& d, const std::string& body) {
    return writeBinary(
        d.path / "body.docx",
        buildStoredZip({{"word/document.xml", "<w:document><w:body>" + body + "</w:body></w:document>"}}));
}

// The shared extractor joins paragraphs like the Python reader, without a trailing separator.
std::string docxBodyText(const TempDir& d, const std::string& body) {
    std::vector<std::pair<int, std::string>> pages;
    EXPECT_EQ(extractError(docxBodyFile(d, body), &pages), "");
    return pages.empty() ? "" : pages[0].second;
}

TEST(DocxTextTest, CharactersStoredAsElementsAreKept) {
    TempDir d;
    EXPECT_EQ(docxBodyText(d, "<w:p><w:r><w:t>555</w:t><w:noBreakHyphen/><w:t>0199</w:t></w:r></w:p>"), "555-0199");
    EXPECT_EQ(docxBodyText(d, "<w:p><w:r><w:t>2019</w:t><w:noBreakHyphen /><w:t>2021</w:t></w:r></w:p>"),
              "2019-2021");
    EXPECT_EQ(docxBodyText(d, R"(<w:p><w:r><w:t>Invoice</w:t><w:ptab w:relativeTo="margin" w:alignment="right" )"
                              R"(w:leader="none"/><w:t>42</w:t></w:r></w:p>)"),
              "Invoice\t42");
}

TEST(DocxTextTest, TabStopDefinitionsAddNoText) {
    TempDir d;
    EXPECT_EQ(docxBodyText(d, R"(<w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="720"/></w:tabs></w:pPr>)"
                              R"(<w:r><w:t>A</w:t><w:tab/><w:t>B</w:t></w:r></w:p>)"),
              "A\tB");
}

TEST(DocxTextTest, TrackedMoveIsReadOnceAtItsNewPlace) {
    TempDir d;
    EXPECT_EQ(docxBodyText(d, R"(<w:p><w:r><w:t>A.</w:t></w:r><w:moveFrom w:id="1" w:author="a>b"><w:r>)"
                              R"(<w:t>Pay 100.</w:t><w:noBreakHyphen/></w:r></w:moveFrom></w:p>)"
                              R"(<w:p><w:r><w:t>B.</w:t></w:r><w:moveTo w:id="2" w:author="me"><w:r>)"
                              R"(<w:t>Pay 100.</w:t></w:r></w:moveTo></w:p>)"),
              "A.\nB.Pay 100.");
}

TEST(DocxTextTest, MoveMarkersWithoutContentSwallowNothing) {
    TempDir d;
    // Word marks a moved paragraph with an empty <w:moveFrom/> in its properties.
    EXPECT_EQ(docxBodyText(d, R"(<w:p><w:moveFromRangeStart w:id="1" w:name="move1"/><w:pPr><w:rPr>)"
                              R"(<w:moveFrom w:id="2" w:author="me"/></w:rPr></w:pPr><w:r><w:t>Kept.</w:t></w:r>)"
                              R"(<w:moveFrom w:id="3"><w:r><w:t>Moved.</w:t></w:r></w:moveFrom>)"
                              R"(<w:moveFromRangeEnd w:id="1"/></w:p><w:p><w:r><w:t>After.</w:t></w:r></w:p>)"),
              "Kept.\nAfter.");
}

TEST(DocxTextTest, UnmatchedMoveMarkersRejectTheDocumentWithoutPartialText) {
    TempDir d;
    // A truncated revision must not silently expose deleted text or hide later paragraphs.
    const auto broken = docxBodyFile(d, R"(</w:moveFrom><w:p><w:moveFrom w:id="1"><w:r><w:t>One.</w:t></w:r></w:p>)"
                                       R"(<w:p><w:r><w:t>Two.</w:t></w:r><w:moveFrom w:id="2"><w:r><w:t>Gone.</w:t></w:r>)"
                                       R"(</w:moveFrom></w:p><w:p><w:r><w:t>Three.</w:t></w:r></w:p>)");
    EXPECT_EQ(extractError(broken), "Unmatched closing tag in Word document.");
    std::string many;
    for (int i = 0; i < 200000; ++i) many += "<w:moveFrom>";
    const auto start = std::chrono::steady_clock::now();
    const auto deep = docxBodyFile(d, many + "<w:p><w:r><w:t>End.</w:t></w:r></w:p><w:moveFrom");
    EXPECT_EQ(extractError(deep), "Invalid Word document structure.");
    EXPECT_LT(std::chrono::steady_clock::now() - start, std::chrono::seconds(5));
}

std::string mathRun(const std::string& text) { return "<m:r><m:t>" + text + "</m:t></m:r>"; }

std::string mathArg(const std::string& tag, const std::string& text) {
    return "<m:" + tag + ">" + mathRun(text) + "</m:" + tag + ">";
}

std::string noteRef(const std::string& kind, int id) {
    return "<w:r><w:" + kind + "Reference w:id=\"" + std::to_string(id) + "\"/></w:r>";
}

std::string wordRun(const std::string& text) { return "<w:r><w:t>" + text + "</w:t></w:r>"; }

std::string wordCell(const std::string& runs) { return "<w:tc><w:p>" + runs + "</w:p></w:tc>"; }

// A notes part the way Word writes it: a separator, then a numbered note per text.
std::string notesPart(const std::string& kind, const std::vector<std::string>& runs) {
    std::string xml = "<w:" + kind + "s><w:" + kind +
                      R"( w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:)" + kind + ">";
    for (size_t i = 0; i < runs.size(); ++i) {
        xml += "<w:" + kind + " w:id=\"" + std::to_string(i + 1) + "\"><w:p><w:r><w:" + kind + "Ref/></w:r>" + runs[i] +
               "</w:p></w:" + kind + ">";
    }
    return xml + "</w:" + kind + "s>";
}

using ZipEntries = std::vector<std::pair<std::string, std::string>>;

// The notes parts are not named footnotes.xml and endnotes.xml, so only their relationships find them.
ZipEntries docxWithNotes(const std::string& body, const std::string& footnotes, const std::string& endnotes) {
    const std::string type = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/";
    return {{"word/document.xml", "<w:document><w:body>" + body + "</w:body></w:document>"},
            {"word/_rels/document.xml.rels",
             "<Relationships><Relationship Id=\"rId1\" Type=\"" + type + "footnotes\" Target=\"notes1.xml\"/>" +
                 "<Relationship Id=\"rId2\" Type=\"" + type + "endnotes\" Target=\"/word/notes2.xml\"/></Relationships>"},
            {"word/notes1.xml", footnotes},
            {"word/notes2.xml", endnotes}};
}

std::string docxZipText(const TempDir& d, const std::string& zip) {
    std::vector<std::pair<int, std::string>> pages;
    EXPECT_EQ(extractError(writeBinary(d.path / "notes.docx", zip), &pages), "");
    return pages.empty() ? "" : pages[0].second;
}

std::string docxNotesText(const TempDir& d, const std::string& body, const std::vector<std::string>& footnotes,
                          const std::vector<std::string>& endnotes = {}) {
    return docxZipText(d, buildStoredZip(docxWithNotes(body, notesPart("footnote", footnotes),
                                                       notesPart("endnote", endnotes))));
}

TEST(DocxTextTest, NotesFollowTheirParagraph) {
    TempDir d;
    EXPECT_EQ(docxNotesText(d, "<w:p>" + wordRun("The fee is 5%") + noteRef("footnote", 1) + wordRun(" of sales.") +
                                   noteRef("endnote", 1) + "</w:p><w:p>" + wordRun("End.") + "</w:p>",
                            {wordRun(" Except in January &amp; May.")}, {wordRun(" See the 2024 report.")}),
              "The fee is 5% of sales.\nFootnote: Except in January & May.\nEndnote: See the 2024 report.\nEnd.");
}

TEST(DocxTextTest, ANoteWithTwoParagraphsStaysInItsTableRow) {
    TempDir d;
    EXPECT_EQ(docxNotesText(d, "<w:tbl><w:tr>" + wordCell(wordRun("Rent")) +
                                   wordCell(wordRun("900") + noteRef("footnote", 1)) + wordCell(wordRun("Due")) +
                                   "</w:tr></w:tbl>",
                            {wordRun("First.") + "</w:p><w:p>" + wordRun("Second.")}),
              "Rent | 900 Footnote: First. Second. | Due");
}

TEST(DocxTextTest, NotesInATextboxAndAnEquationFollowTheOuterParagraph) {
    TempDir d;
    EXPECT_EQ(docxNotesText(d, "<w:p>" + wordRun("Before.") + "<w:r><w:txbxContent><w:p>" + wordRun("Boxed.") +
                                   noteRef("footnote", 1) + "</w:p></w:txbxContent></w:r><m:oMath>" + mathRun("x") +
                                   noteRef("footnote", 2) + "</m:oMath></w:p>",
                            {wordRun("Note."), "<m:oMath>" + mathRun("x=2") + "</m:oMath>"}),
              "Before.x\nBoxed.\nFootnote: Note.\nFootnote: x=2");
}

TEST(DocxTextTest, TextboxesAndNotesStayInReferenceOrderInsideACell) {
    TempDir d;
    const auto box = "<w:r><w:txbxContent><w:p>" + wordRun("Box.") + noteRef("footnote", 2) +
                     "</w:p></w:txbxContent></w:r>";
    const auto cell = wordRun("See") + noteRef("footnote", 1) + box + wordRun(" page 4.") + noteRef("endnote", 1);
    EXPECT_EQ(docxNotesText(d, "<w:tbl><w:tr>" + wordCell(cell) + wordCell(wordRun("Next")) + "</w:tr></w:tbl>",
                            {wordRun("First."), wordRun("Inside.")}, {wordRun("Last.")}),
              "See page 4. Footnote: First. Box. Footnote: Inside. Endnote: Last. | Next");
}

TEST(DocxTextTest, ADeletedNoteIsNotRead) {
    TempDir d;
    // Track Changes keeps the reference of a deleted note.
    EXPECT_EQ(docxNotesText(d, "<w:p>" + wordRun("Kept.") + R"(<w:del w:id="9" w:author="me">)" + noteRef("footnote", 1) +
                                   "</w:del></w:p>",
                            {wordRun("Old note.")}),
              "Kept.");
}

TEST(DocxTextTest, ADeletedRowLeavesItsNotesForTheLiveReferences) {
    TempDir d;
    const std::string old = "<w:tr><w:trPr><w:del w:id='8' w:author='me'/></w:trPr>" +
                            wordCell(wordRun("Old") + noteRef("footnote", 1) + noteRef("endnote", 1)) + "</w:tr>";
    const std::string live = "<w:tr>" + wordCell(wordRun("Dose")) +
                             wordCell("<m:oMath>" + mathRun("x=2") + "</m:oMath>" + noteRef("footnote", 1)) +
                             wordCell(wordRun("Daily")) + "</w:tr>";
    const auto body = "<w:tbl>" + old + live + "</w:tbl><w:p>" + wordRun("Source.") + noteRef("endnote", 1) + "</w:p>";
    EXPECT_EQ(docxNotesText(d, body, {wordRun("With food.")}, {wordRun("Chart.")}),
              "Dose | x=2 Footnote: With food. | Daily\nSource.\nEndnote: Chart.");
}

TEST(DocxTextTest, NotesAndReferencesUseTheWordIdInScope) {
    TempDir d;
    const std::string body =
        "<w:p><w:r><w:t>Rent.</w:t><w:footnoteReference xmlns:x='urn:metadata' x:id='2' "
        "xmlns:n='http://schemas.openxmlformats.org/wordprocessingml/2006/main' n:id='007'/></w:r></w:p>";
    const std::string notes =
        "<w:footnotes xmlns:x='urn:metadata'><w:footnote x:id='3' w:id='7' w:type='normal'><w:p>" +
        wordRun("Due Monday.") + "</w:p></w:footnote><w:footnote w:id='2'><w:p>" + wordRun("Other.") +
        "</w:p></w:footnote></w:footnotes>";
    EXPECT_EQ(docxZipText(d, buildStoredZip(docxWithNotes(body, notes, ""))), "Rent.\nFootnote: Due Monday.");
}

TEST(DocxTextTest, OnlyAnUnambiguousNoteOfTheRightKindIsRead) {
    TempDir d;
    const auto body = "<w:p>" + wordRun("Terms.") + noteRef("footnote", 1) + noteRef("footnote", 2) +
                      noteRef("endnote", 1) + "</w:p>";
    const auto part = [](const std::string& attrs, const std::string& text) {
        return "<w:footnote " + attrs + "><w:p>" + wordRun(text) + "</w:p></w:footnote>";
    };
    const std::string notes = "<w:footnotes>" + part("w:id='1'", "Old.") + part("w:id='01'", "New.") +
                              part("w:id='2'", "Kept.") + part("w:id='2' w:type='separator'", "Separator.") +
                              "<w:endnote w:id='1'><w:p>" + wordRun("Wrong part.") + "</w:p></w:endnote></w:footnotes>";
    const auto entries = docxWithNotes(body, notes, notesPart("endnote", {wordRun("Source.")}));
    EXPECT_EQ(docxZipText(d, buildStoredZip(entries)),
              "Terms.\nFootnote: [not readable: more than one note has this id]\nFootnote: Kept.\nEndnote: Source.");
}

TEST(DocxTextTest, AStrictNotesRelationshipCanPointToAnotherFolder) {
    TempDir d;
    const ZipEntries entries = {
        {"word/document.xml",
         "<d:document xmlns:d='http://purl.oclc.org/ooxml/wordprocessingml/main'><d:body><d:p>"
         "<d:r><d:t>Fee.</d:t></d:r><d:r><d:footnoteReference d:id='0'/></d:r></d:p></d:body></d:document>"},
        {"word/_rels/document.xml.rels",
         "<Relationships xmlns='http://schemas.openxmlformats.org/package/2006/relationships'>"
         "<Relationship Id='extension' Type='urn:other/footnotes' Target='notes1.xml'/>"
         "<Relationship Id='notes' Type='http://purl.oclc.org/ooxml/officeDocument/relationships/footnotes' "
         "Target='../notes/terms.xml'/></Relationships>"},
        {"word/notes1.xml", "<other/>"},
        {"notes/terms.xml",
         "<n:footnotes xmlns:n='http://purl.oclc.org/ooxml/wordprocessingml/main'><n:footnote n:id='0'>"
         "<n:p><n:r><n:t>120 euros.</n:t></n:r></n:p></n:footnote></n:footnotes>"}};
    EXPECT_EQ(docxZipText(d, buildStoredZip(entries)), "Fee.\nFootnote: 120 euros.");
}

TEST(DocxTextTest, NotesThatReferToEachOtherAreReadOnce) {
    TempDir d;
    EXPECT_EQ(docxNotesText(d, "<w:p>" + wordRun("Body") + noteRef("footnote", 1) + noteRef("footnote", 1) + "</w:p>",
                            {wordRun("One.") + noteRef("footnote", 2), wordRun("Two.") + noteRef("footnote", 1)}),
              "Body\nFootnote: One.");
}

TEST(DocxTextTest, UnreadableNotesAreNamedBesideTheirSentenceAndTheRestIsRead) {
    TempDir d;
    const std::string body = "<w:p>" + wordRun("The tenant pays a cleaning fee.") + noteRef("footnote", 1) + "</w:p><w:p>" +
                             wordRun("Pets are welcome.") + noteRef("endnote", 1) + "</w:p>";
    const std::string good = notesPart("footnote", {wordRun("It is 120 euros.")});
    const std::string ends = notesPart("endnote", {wordRun("Except snakes.")});
    const auto withFootnote = [](const std::string& said) {
        return "The tenant pays a cleaning fee.\nFootnote: " + said + "\nPets are welcome.\nEndnote: Except snakes.";
    };
    const auto read = [&](const ZipEntries& entries) { return docxZipText(d, buildStoredZip(entries)); };
    const std::string damaged = "[not readable: the file's footnotes part is damaged or too large]";

    ASSERT_EQ(read(docxWithNotes(body, good, ends)), withFootnote("It is 120 euros."));

    auto missing = docxWithNotes(body, good, ends);
    missing.erase(missing.begin() + 2);
    EXPECT_EQ(read(missing), withFootnote("[not readable: the file's footnotes part is missing]"));

    EXPECT_EQ(read(docxWithNotes(body, good.substr(0, good.size() - 20), ends)), withFootnote(damaged)) << "cut short";
    EXPECT_EQ(read(docxWithNotes(body, "not XML", ends)), withFootnote(damaged));
    EXPECT_EQ(read(docxWithNotes(body, notesPart("footnote", {}), ends)),
              withFootnote("[not readable: the file's footnotes part doesn't contain it]"));

    std::string bomb = buildStoredZip(docxWithNotes(body, good, ends));
    patchCentral32(bomb, 2, 24, 0x7FFFFFFFu);  // says it holds 2 GB
    EXPECT_EQ(docxZipText(d, bomb), withFootnote(damaged));
    std::string flipped = buildStoredZip(docxWithNotes(body, good, ends));
    flipped[flipped.find("120 euros")] = '9';  // no longer matches its checksum
    EXPECT_EQ(docxZipText(d, flipped), withFootnote(damaged));

    auto noLinks = docxWithNotes(body, good, ends);
    noLinks.erase(noLinks.begin() + 1);
    const std::string text = read(noLinks);
    EXPECT_NE(text.find("fee.\nFootnote: [not readable: the file's footnotes part is missing]\nPets"), std::string::npos)
        << text;
}

TEST(DocxTextTest, DamagedNotesNothingRefersToAreNoProblem) {
    TempDir d;
    // Word adds a notes part to files that have no notes.
    EXPECT_EQ(docxZipText(d, buildStoredZip(docxWithNotes("<w:p>" + wordRun("Body.") + "</w:p>", "not XML", "not XML"))),
              "Body.");
}

TEST(DocumentIndexTest, AQuestionFindsAnAmountThatIsOnlyInAFootnote) {
    TempDir d;
    const std::string file = writeBinary(
        d.path / "lease.docx",
        buildStoredZip(docxWithNotes("<w:p>" + wordRun("The tenant pays a cleaning fee.") + noteRef("footnote", 1) + "</w:p>",
                                     notesPart("footnote", {wordRun("It is 120 euros.")}), notesPart("endnote", {}))));
    DocumentIndex index;
    index.indexFile(file);
    const auto hits = index.query("cleaning fee");
    ASSERT_FALSE(hits.empty());
    EXPECT_NE(hits[0].chunk.text.find("120 euros"), std::string::npos) << hits[0].chunk.text;
}

// The same equations as tests/unit/rag/test_docx_extraction.py, and three more.
TEST(DocxTextTest, AnEquationIsPartOfItsSentence) {
    TempDir d;
    const std::string limit =
        "<m:limLow>" + mathArg("e", "lim") + mathArg("lim", u8"x\u2192" "0") + "</m:limLow>";
    const std::vector<std::pair<std::string, std::string>> cases = {
        {mathRun("D=5 mg"), "D=5 mg"},
        {"<m:f>" + mathArg("num", "a+b") + mathArg("den", "c") + "</m:f>", "(a+b)/c"},
        {"<m:sSup>" + mathArg("e", "x") + mathArg("sup", "2") + "</m:sSup>", "x^2"},
        {"<m:sSup>" + mathArg("e", "x") + mathArg("sup", "2a") + "</m:sSup>", "x^(2a)"},
        {"<m:sSup>" + mathArg("e", "(a+b)") + mathArg("sup", "2") + "</m:sSup>", "(a+b)^2"},
        {"<m:sSup>" + mathArg("e", "(a)+(b)") + mathArg("sup", "2") + "</m:sSup>", "((a)+(b))^2"},
        {"<m:func><m:fName>" + limit + "</m:fName>" + mathArg("e", "f") + "</m:func>", u8"lim_(x\u2192" "0)(f)"},
        {"<m:limUpp>" + mathArg("e", "x") + mathArg("lim", "n") + "</m:limUpp>", "x^n"},
        {"<m:sSub>" + mathArg("e", "x") + mathArg("sub", "i+1") + "</m:sSub>", "x_(i+1)"},
        {"<m:rad><m:deg/>" + mathArg("e", "x") + "</m:rad>", u8"\u221A(x)"},
        {"<m:rad>" + mathArg("deg", "3") + mathArg("e", "x") + "</m:rad>", "root 3 of (x)"},
        {u8"<m:nary><m:naryPr><m:chr m:val='\u2211'/></m:naryPr>" + mathArg("sub", "i=1") + mathArg("sup", "n") +
             mathArg("e", "i") + "</m:nary>",
         u8"\u2211_(i=1)^n i"},
        {"<m:d>" + mathArg("e", "a") + mathArg("e", "b") + "</m:d>", "(a|b)"},
        {"<m:d><m:dPr><m:begChr m:val='['/><m:endChr m:val=''/></m:dPr>" + mathArg("e", "a") + "</m:d>", "[a"},
        {"<m:func>" + mathArg("fName", "sin") + mathArg("e", "x") + "</m:func>", "sin(x)"},
        {"<m:m><m:mr>" + mathArg("e", "1") + mathArg("e", "2") + "</m:mr><m:mr>" + mathArg("e", "3") +
             mathArg("e", "4") + "</m:mr></m:m>",
         "[1, 2; 3, 4]"},
        {"<w:del w:id='1' w:author='me'>" + mathRun("9") + "</w:del>" + mathRun("8"), "8"},
        {"<m:sSup>" + mathArg("e", u8"\u03B1") + mathArg("sup", u8"\u00E9") + "</m:sSup>", u8"\u03B1^\u00E9"},
        {"<m:nary>" + mathArg("e", "x") + "</m:nary>", u8"\u222B x"},
        {mathRun("a &lt; b &amp;amp; c"), "a < b &amp; c"},
    };
    for (const auto& [omml, expected] : cases) {
        EXPECT_EQ(docxBodyText(d, "<w:p><w:r><w:t>Dose </w:t></w:r><m:oMath>" + omml +
                                      "</m:oMath><w:r><w:t> per day</w:t></w:r></w:p>"),
                  "Dose " + expected + " per day")
            << omml;
    }
}

TEST(DocxTextTest, OnlyTheLiveSideOfATrackedEquationIsRead) {
    TempDir d;
    const auto tracked = [](const std::string& tag, const std::string& text) {
        return "<w:" + tag + " w:id='1' w:author='me'><m:oMath>" + mathRun(text) + "</m:oMath></w:" + tag + ">";
    };
    const auto word = [](const std::string& text) { return "<w:r><w:t>" + text + "</w:t></w:r>"; };
    const auto row = [](const std::string& properties, const std::string& text) {
        return "<w:tr>" + properties + "<w:tc><w:p><m:oMath>" + mathRun(text) + "</m:oMath></w:p></w:tc></w:tr>";
    };
    EXPECT_EQ(docxBodyText(d, "<w:p>" + word("Dose ") + tracked("del", "D=5") + tracked("ins", "D=10") + "</w:p>"),
              "Dose D=10");
    EXPECT_EQ(docxBodyText(d, "<w:p>" + word("A ") + tracked("moveFrom", "x=1") + "</w:p><w:p>" + word("B ") +
                                  tracked("moveTo", "x=1") + "</w:p>"),
              "A\nB x=1");
    EXPECT_EQ(docxBodyText(d, "<w:p><w:pPr><w:rPr><w:del w:id='2'/></w:rPr></w:pPr>" + tracked("del", "x=1") +
                                  "</w:p><w:p>" + word("B") + "</w:p>"),
              "B");
    EXPECT_EQ(docxBodyText(d, "<w:tbl>" + row("<w:trPr><w:del w:id='2'/></w:trPr>", "x=1") + row("", "y=2") +
                                  "</w:tbl>"),
              "y=2");
    EXPECT_EQ(docxBodyText(d, "<w:p><m:oMath>" + mathRun("a") +
                                  "<m:f><m:fPr><m:ctrlPr><w:del w:id='2'/></m:ctrlPr></m:fPr><m:num><w:del w:id='3'>" +
                                  mathRun("b") + "</w:del></m:num><m:den><w:del w:id='4'>" + mathRun("c") +
                                  "</w:del></m:den></m:f></m:oMath></w:p>"),
              "a");
}

TEST(DocxTextTest, DisplayEquationsAreOnePerLine) {
    TempDir d;
    EXPECT_EQ(docxBodyText(d, "<w:p><m:oMathPara><m:oMath><m:r><m:t>a=1</m:t></m:r></m:oMath><m:oMath><m:r>"
                              "<m:t>b=2</m:t></m:r></m:oMath></m:oMathPara></w:p>"),
              "a=1\nb=2");
}

TEST(DocxTextTest, WordTextInsideAnEquationStaysInPlaceAfterAnEdit) {
    TempDir d;
    EXPECT_EQ(docxBodyText(d, "<w:p><m:oMath>" + mathRun("x=") +
                                  "<w:del><w:r><w:t>2</w:t></w:r></w:del>"
                                  "<w:ins><w:r><w:t>5</w:t></w:r></w:ins>"
                                  "<mc:Fallback><w:r><w:t>fallback</w:t></w:r></mc:Fallback>"
                                  "<w:t xmlns:w='urn:other'>foreign</w:t>" + mathRun("+y") + "</m:oMath></w:p>"),
              "x=5+y");
}

TEST(DocxTextTest, EquationsFollowScopedNamespacesAndTableCells) {
    TempDir d;
    const std::string math = "http://schemas.openxmlformats.org/officeDocument/2006/math";
    EXPECT_EQ(docxBodyText(d, "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Length</w:t></w:r></w:p></w:tc>"
                              "<w:tc><w:p><eq:oMath xmlns:eq='" + math + "'><eq:sSup><eq:e><eq:r><eq:t>x</eq:t>"
                              "</eq:r></eq:e><eq:sup><eq:r><eq:t>2</eq:t></eq:r></eq:sup></eq:sSup></eq:oMath>"
                              "<m:oMath xmlns:m='urn:other'><m:r><m:t>foreign</m:t></m:r></m:oMath>"
                              "<m:oMath><m:r><m:t>+y</m:t></m:r></m:oMath></w:p></w:tc></w:tr></w:tbl>"),
              "Length | x^2+y");
    EXPECT_EQ(docxBodyText(d, "<w:p><eq:oMath xmlns:eq='" + math + "'><eq:d><eq:dPr><eq:begChr eq:val='['/>"
                              "<eq:endChr eq:val=']'/></eq:dPr><eq:e><eq:r><eq:t>a</eq:t></eq:r></eq:e>"
                              "</eq:d></eq:oMath></w:p>"),
              "[a]");
}

TEST(DocxTextTest, DamagedOrExcessivelyNestedEquationsRejectTheDocument) {
    TempDir d;
    const auto broken = docxBodyFile(d, "<w:p><m:oMath><m:f></w:p><w:p><w:r><w:t>After.</w:t></w:r></w:p>");
    EXPECT_EQ(extractError(broken), "Unmatched closing tag in Word document.");
    std::string open, close;
    for (int i = 0; i < 128; ++i) {
        open += "<m:d><m:e>";
        close += "</m:e></m:d>";
    }
    const auto deep = docxBodyFile(d, "<w:p><m:oMath>" + open + mathRun("x") + close + "</m:oMath></w:p>");
    EXPECT_EQ(extractError(deep), "Invalid Word document structure.");
}

TEST(DocxTextTest, LineBreaksBecomeNewlines) {
    TempDir d;
    EXPECT_EQ(docxBodyText(d, "<w:p><w:r><w:t>Total</w:t><w:br/><w:t>100</w:t></w:r></w:p>"), "Total\n100");
    EXPECT_EQ(docxBodyText(d, R"(<w:p><w:r><w:t>Page one</w:t><w:br w:type="page"/><w:t>Page two</w:t>)"
                              R"(<w:cr/><w:t>End</w:t></w:r></w:p>)"),
              "Page one\nPage two\nEnd");
}

TEST(DocxTextTest, LineBreakInATableCellStaysInItsRow) {
    TempDir d;
    const auto cell = [](const std::string& run) { return "<w:tc><w:p><w:r>" + run + "</w:r></w:p></w:tc>"; };
    const auto table = [](const std::string& cells) { return "<w:tbl><w:tr>" + cells + "</w:tr></w:tbl>"; };
    const std::string pro = cell("<w:t>Pro</w:t>");
    EXPECT_EQ(docxBodyText(d, table(pro + cell("<w:t>SSO</w:t><w:br/><w:t>Audit log</w:t><w:cr/><w:t>Support</w:t>"))),
              "Pro | SSO Audit log Support");
    EXPECT_EQ(docxBodyText(d, table(pro + "<w:tc><w:p/>" + table(cell("<w:t>a</w:t><w:br/><w:t>b</w:t>")) + "</w:tc>")),
              "Pro | a b");
    // A cell with only a break is an empty column, and a row of them is an empty row.
    EXPECT_EQ(docxBodyText(d, table(cell("<w:br/>") + pro) + table(cell("<w:br/>"))), " | Pro");
}

TEST(DocxTextTest, TextboxIsReadOnceNotFromItsFallbackCopy) {
    TempDir d;
    EXPECT_EQ(docxBodyText(d, R"(<w:p><w:r><w:t>Before.</w:t></w:r><w:r><mc:AlternateContent><mc:Choice Requires="wps">)"
                              R"(<w:drawing><wps:txbx><w:txbxContent><w:p><w:r><w:t>Boxed.</w:t></w:r></w:p>)"
                              R"(</w:txbxContent></wps:txbx></w:drawing></mc:Choice><mc:Fallback><w:pict><v:textbox>)"
                              R"(<w:txbxContent><w:p><w:r><w:t>Boxed.</w:t></w:r></w:p></w:txbxContent></v:textbox>)"
                              R"(</w:pict></mc:Fallback></mc:AlternateContent></w:r></w:p>)"
                              R"(<w:p><w:r><w:t>After.</w:t></w:r></w:p>)"),
              "Before.\nBoxed.\nAfter.");
    const auto broken = docxBodyFile(d, R"(<w:p><mc:Fallback><w:r><w:t>Kept.</w:t></w:r></w:p>)");
    EXPECT_EQ(extractError(broken), "Unmatched closing tag in Word document.");
}

TEST(DocxTextTest, TextboxParagraphsAndRowsFollowTheWholeSentence) {
    TempDir d;
    const auto file = docxBodyFile(d, R"xml(
        <w:p><w:r><w:t xml:space="preserve">Orders ship </w:t></w:r>
          <w:r><w:drawing><wps:txbx><w:txbxContent>
            <w:p><w:r><w:t>Refund policy</w:t></w:r></w:p>
            <w:customXml><w:p><w:r><w:t>30 days</w:t></w:r></w:p></w:customXml>
            <w:tbl>
              <w:tr><w:tc><w:p><w:r><w:t>Fee</w:t></w:r></w:p></w:tc>
                    <w:tc><w:p><w:r><w:t>5%</w:t></w:r></w:p></w:tc></w:tr>
              <w:tr><w:tc><w:p><w:r><w:t>Express</w:t></w:r></w:p></w:tc>
                    <w:tc><w:p><w:r><w:t>10%</w:t></w:r></w:p></w:tc></w:tr>
            </w:tbl>
          </w:txbxContent></wps:txbx></w:drawing></w:r>
          <w:r><w:t>on Monday.</w:t></w:r></w:p>
        <w:p><w:r><w:t>Next paragraph.</w:t></w:r></w:p>)xml");
    const auto pages = DocumentIndex::extractPages(file);
    ASSERT_EQ(pages.size(), 1u);
    EXPECT_EQ(pages.front().second,
              "Orders ship on Monday.\nRefund policy\n30 days\nFee | 5%\nExpress | 10%\nNext paragraph.");
    DocumentIndex index;
    index.indexFile(file);
    EXPECT_FALSE(index.query("policy").empty());
    EXPECT_FALSE(index.query("days").empty());
    EXPECT_TRUE(index.query("policy30 dayson").empty());
}

TEST(DocxTextTest, AnEmptyAnchorKeepsVisibleBoxesInOrder) {
    TempDir d;
    EXPECT_EQ(docxBodyText(d, R"xml(
        <w:p><w:r><w:txbxContent/></w:r><w:r><w:txbxContent>
          <w:p/><w:p><w:r><w:t>First</w:t></w:r></w:p><w:p><w:r><w:t>Second</w:t></w:r></w:p>
        </w:txbxContent></w:r>
        <w:del><w:r><w:txbxContent><w:p><w:r><w:t>Deleted</w:t></w:r></w:p></w:txbxContent></w:r></w:del>
        <w:r><x:txbxContent xmlns:x="http://purl.oclc.org/ooxml/wordprocessingml/main">
          <x:p><x:r><x:t>Third</x:t></x:r></x:p>
        </x:txbxContent></w:r></w:p>)xml"),
              "First\nSecond\nThird");
}

TEST(DocxTextTest, ATextboxInATableCellStaysInThatCell) {
    TempDir d;
    EXPECT_EQ(docxBodyText(d, R"xml(
        <w:tbl><w:tr><w:tc><w:p><w:r><w:t>Return</w:t><w:pict><v:textbox><w:txbxContent>
          <w:p><w:r><w:t>Policy</w:t></w:r></w:p><w:p><w:r><w:t>30 days</w:t></w:r></w:p>
        </w:txbxContent></v:textbox></w:pict><w:t>s</w:t></w:r></w:p></w:tc>
        <w:tc><w:p><w:r><w:t>Open</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
        <w:p><w:r><w:t>Next</w:t></w:r></w:p>)xml"),
              "Returns Policy 30 days | Open\nNext");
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
