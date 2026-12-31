// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// DocumentIndex: index documents into page-tagged chunks and retrieve the ones
// that answer a question — the native counterpart of the Python RAG SDK's
// index_document / query_documents.
//
// Retrieval is hybrid: BM25 keyword ranking, fused (reciprocal rank fusion)
// with vector ranking when an embedding model is configured. Without one it is
// keyword-only, and every result says which mode produced it.
//
// PDFs are read with `pdftotext -layout -enc UTF-8` where it is installed; without it, on a Mac
// by the system's PDFKit and elsewhere by the built-in reader (src/pdf_text.h). Form feeds give
// page numbers. Office Open XML files (.docx, .xlsx, .pptx) are read directly from their zip XML
// parts, with slide numbers for .pptx and sheet headers for .xlsx. EPUB chapters follow the
// package spine, with one-based chapter numbers. Other formats go through
// gaia::extractFile (plain text, Markdown, source) or registerExtractor().

#pragma once

#include <cstdint>
#include <filesystem>
#include <functional>
#include <map>
#include <set>
#include <memory>
#include <mutex>
#include <string>
#include <unordered_map>
#include <vector>

#include "gaia/chunking.h"
#include "gaia/export.h"
#include "gaia/tool_registry.h"
#include "gaia/types.h"
#include "gaia/vector_index.h"

namespace gaia {

/// Turns text into vectors; throws on failure. Typically wraps
/// LemonadeClient::embeddings for the configured embedding model.
using EmbedFunction = std::function<std::vector<std::vector<float>>(const std::vector<std::string>&)>;

struct GAIA_API DocumentChunk {
    std::string file;
    int page = 0;  // 1-based; 0 when the format has no pages
    std::string text;
};

struct GAIA_API DocumentHit {
    DocumentChunk chunk;
    double score = 0;  // fused reciprocal-rank score, higher is better
};

/// A document needs a program this PC lacks. what() says how to get it, or what to use instead.
struct GAIA_API MissingDocumentReader : std::runtime_error {
    MissingDocumentReader(const std::string& path, std::string program);
    /// What failed and what the user can do, without the note what() adds for the model.
    static std::string remedy(const std::string& file, const std::string& program);
    std::string program;
};

/// How far an indexDirectory run got. `stopped` is set when shouldStop ended it early.
struct GAIA_API DirectoryIndexReport {
    size_t filesFound = 0;
    size_t filesAttempted = 0;  // read, or tried and listed in failures
    bool stopped = false;
};

class GAIA_API DocumentIndex {
public:
    /// @param embed  Vector embedder, or empty for keyword-only retrieval.
    /// @param embeddingModel  Name recorded with the vectors (reported by tools).
    explicit DocumentIndex(EmbedFunction embed = {}, std::string embeddingModel = "",
                           ChunkingConfig chunking = {}, bool retainText = false);

    /// Configure before indexing. A zero limit leaves that dimension unbounded.
    void setCapacity(size_t maxFiles, size_t maxTotalChunks);

    /// Split a file into page-tagged text. Throws with the reason a file can't be read.
    /// `withoutText`, if given, collects the PDF pages that hold no text: blank, or a scan.
    /// Set docxBodyOnly for dictation to omit Word headers and footers.
    static std::vector<std::pair<int, std::string>> extractPages(const std::string& path,
                                                                 std::vector<int>* withoutText = nullptr,
                                                                 bool docxBodyOnly = false);

    /// Collect the PDF pages GAIA's reader could not read and return the rest.
    /// Callers that omit `damaged` still get an error for a damaged page. `partlyRead` collects
    /// the pages that lost some of their text; without it they go in `damaged` too.
    static std::vector<std::pair<int, std::string>> extractPages(const std::string& path,
                                                                 std::vector<int>* withoutText,
                                                                 bool docxBodyOnly,
                                                                 std::vector<int>* damaged,
                                                                 std::vector<int>* partlyRead = nullptr);

    /// A PDF page's text with each run of unreadable glyphs (U+FFFD, e.g. a
    /// table's dot leaders) and stray control characters made one space.
    static std::string tidyPdfText(const std::string& text);

    /// Index (or re-index) a file. Returns the number of chunks added.
    size_t indexFile(const std::string& path);

    /// With retainText, authorize a particular indexed revision, then export only
    /// that revision's extracted pages without repeating overlapping chunks.
    uint64_t exportRevision(const std::string& file) const;
    std::string exportText(const std::string& file, uint64_t revision) const;

    /// PDF pages covered by a prefix of exportText ending at its last non-space byte.
    /// Other formats return empty ranges.
    struct PageCoverage {
        std::string covered, partial, missing, withoutText, damaged, partlyRead;
    };
    PageCoverage pageCoverage(const std::string& file, uint64_t revision, size_t bytes) const;

    /// Remove a file's chunks and vectors from the index.
    void removeFile(const std::string& path);

    /// Remove every chunk and vector from the index.
    void clear();

    /// Index every supported file under `root`, skipping what .gitignore
    /// ignores, VCS / dependency / build folders and files over 1 MB.
    /// `failures` collects "path: reason" for files that couldn't be read.
    /// `shouldStop` (may be empty) is asked before each file; once it returns
    /// true no new file is started, what was indexed stays, and `report` (if
    /// given) says how far the run got.
    size_t indexDirectory(const std::string& root, std::vector<std::string>* failures = nullptr,
                          const std::function<bool()>& shouldStop = {},
                          DirectoryIndexReport* report = nullptr);

    /// Recheck each candidate against the current workspace before reading.
    /// The cancellation check also runs periodically while scanning large trees.
    size_t indexDirectoryChecked(const std::string& root, std::vector<std::string>* failures,
                                 const std::function<bool()>& shouldStop, DirectoryIndexReport* report,
                                 const std::function<std::string(const std::string&)>& checkPath,
                                 size_t* evictedFiles = nullptr);

    /// Top `k` chunks for `query`, optionally only from files whose path contains `fileFilter`.
    /// With exactFile, match the full indexed name verbatim.
    std::vector<DocumentHit> query(const std::string& query, size_t k = 5,
                                   const std::string& fileFilter = "", bool exactFile = false) const;

    /// Use the foreground caller's cancellable embedding request for a
    /// completed index. The callback is never retained by the index.
    std::vector<DocumentHit> queryWithEmbedder(const std::string& query, size_t k, const std::string& fileFilter,
                                               const EmbedFunction& embed) const;

    /// What bringing watched folders up to date changed.
    struct WatchChange {
        std::vector<std::string> added, updated, removed, evicted;
        std::vector<std::pair<std::string, std::string>> failed;  // file, reason
        bool empty() const { return added.empty() && updated.empty() && removed.empty() && evicted.empty() && failed.empty(); }
    };

    /// Watch a folder: index the supported files in it now, and from then on index what is
    /// added or changed and drop what is deleted each time refreshWatched() runs. `check`
    /// (may be empty) returns a refusal for a path that may not be read. Throws when `dir`
    /// is not a folder.
    WatchChange watchDirectory(const std::string& dir, const std::function<std::string(const std::string&)>& check = {},
                               bool chatOnly = false);

    /// Forget watches added in chat and the passages they introduced. Keep launch-time watches.
    /// Report files held only by chat grants, including those already evicted.
    bool clearChatWatches(std::set<std::string>* removed = nullptr);

    /// Stop refreshing folders. Retain the current index for explicit searches.
    void stopWatching();
    std::vector<std::string> watchedDirectories() const;

    /// Bring every watched folder up to date, judging new files with the check its folder
    /// was added with. The CLI calls it before each turn, so no background
    /// thread is needed.
    WatchChange refreshWatched();

    /// Indexed files and their chunk counts.
    std::map<std::string, size_t> files() const;

    /// The PDF pages of an indexed file that held no text, so nothing on them can be found.
    std::vector<int> pagesWithoutText(const std::string& path) const;

    /// The PDF pages of an indexed file that are damaged, so nothing on them can be found.
    std::vector<int> damagedPages(const std::string& path) const;

    /// The PDF pages of an indexed file that are damaged partway, so only some of their text can be found.
    std::vector<int> partlyReadPages(const std::string& path) const;

    /// One file's chunk texts, in order; empty when it isn't indexed.
    std::vector<std::string> passages(const std::string& path) const;

    bool usesEmbeddings() const { return static_cast<bool>(embed_); }
    const std::string& embeddingModel() const { return embeddingModel_; }

    /// index_document, query_documents, list_indexed_documents. `checkPath`
    /// (may be empty) returns a refusal for paths the agent may not read.
    /// index_document also refuses a credential file, as file_read does.
    void registerTools(ToolRegistry& registry,
                       std::function<std::string(const std::string&)> checkPath = {});
    /// Bound query_documents results even when the model requests more. Zero keeps automatic coverage.
    void registerTools(ToolRegistry& registry, std::function<std::string(const std::string&)> checkPath,
                       size_t maxChunks);
    /// An agent can turn off file opening while document search stays available.
    /// Check at query time so the hint reflects the current chat settings.
    void registerTools(ToolRegistry& registry, std::function<std::string(const std::string&)> checkPath,
                       size_t maxChunks, std::function<bool()> canOpenFile);

private:
    struct Term {
        uint32_t id = 0;
        uint32_t chunks = 0;  // how many chunks contain it
    };
    struct TermCount {
        uint32_t term = 0;
        uint32_t count = 0;
    };

    // Expand natural-language document questions only. Code search keeps the original identifiers.
    std::vector<DocumentHit> rank(const std::string& query, size_t k, const std::string& fileFilter,
                                  bool exactFile, bool expand, size_t maxChunks, const EmbedFunction& embed) const;
    size_t indexFile(const std::string& path, std::vector<std::string>& evicted);
    void removeFileLocked(const std::string& file);
    /// How often each term occurs in one chunk, sorted by term id; counts the chunk in `terms_`.
    std::vector<TermCount> countTermsLocked(const std::vector<std::string>& toks);
    std::vector<std::string> tokens(const std::string& text) const;

    EmbedFunction embed_;
    std::string embeddingModel_;
    ChunkingConfig chunking_;
    bool retainText_;
    uint64_t nextRevision_ = 0;
    struct Extract {
        uint64_t revision;
        std::string text;
        std::vector<std::pair<int, size_t>> pageEnds;
    };
    std::map<std::string, Extract> extracts_;

    mutable std::mutex mutex_;
    std::vector<DocumentChunk> chunks_;
    // Each term's text is stored once, in `terms_`; chunks refer to it by id.
    std::vector<std::vector<TermCount>> termFreq_;
    std::vector<size_t> lengths_;
    std::unordered_map<std::string, Term> terms_;
    std::vector<const std::string*> termText_;  // by id; null for an id in `freeTerms_`
    std::vector<uint32_t> freeTerms_;
    size_t maxFiles_ = 0, maxTotalChunks_ = 0;
    mutable uint64_t accessOrder_ = 0;
    // Keep the original UTF-8 spelling for display. On Windows, re-reading
    // the same path with different casing must replace the previous chunks.
    struct FileLess {
        bool operator()(const std::string& a, const std::string& b) const;
    };
    mutable std::map<std::string, uint64_t, FileLess> lastUsed_;
    std::map<std::string, std::vector<int>, FileLess> pagesWithoutText_, damagedPages_, partlyReadPages_;
    std::unique_ptr<VectorIndex> vectors_;

    struct WatchedFolder {
        std::string dir;
        // Each file seen there and when it was last written; a file that failed stays
        // listed so it is not retried until it changes.
        std::map<std::string, std::filesystem::file_time_type, FileLess> seen;
        std::map<std::string, bool, FileLess> indexed;
        std::function<std::string(const std::string&)> check;
        bool chatOnly;
        std::map<std::string, bool, FileLess> preexisting;
    };
    void syncWatched(WatchedFolder& folder, WatchChange& change);
    mutable std::mutex watchMutex_;
    std::vector<WatchedFolder> watched_;
};

} // namespace gaia
