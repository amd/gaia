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
// PDFs are read with `pdftotext -layout` (poppler) where it is installed; without it, on a Mac
// by the system's PDFKit and elsewhere by the built-in reader (src/pdf_text.h). Form feeds give
// page numbers. Office Open XML files (.docx, .xlsx, .pptx) are read directly from their zip XML
// parts, with slide numbers for .pptx and sheet headers for .xlsx. Other formats go through
// gaia::extractFile (plain text, Markdown, source) or registerExtractor().

#pragma once

#include <filesystem>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <string>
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

/// One sheet of a workbook: rows of cell text, blank rows left out. A date cell reads as
/// YYYY-MM-DD and a percent cell as "12.5%".
struct GAIA_API SheetTable {
    std::string name;
    std::vector<std::vector<std::string>> rows;
    bool tooWide = false;  // values past the column limit were not read
};

/// Every sheet of an .xlsx workbook, in workbook order; `active` gets the index of the sheet
/// it opens on. Throws std::runtime_error when the file is not a readable workbook or is
/// larger than the reader's limits.
GAIA_API std::vector<SheetTable> readXlsxTables(const std::string& path, size_t* active = nullptr);

class GAIA_API DocumentIndex {
public:
    /// @param embed  Vector embedder, or empty for keyword-only retrieval.
    /// @param embeddingModel  Name recorded with the vectors (reported by tools).
    explicit DocumentIndex(EmbedFunction embed = {}, std::string embeddingModel = "",
                           ChunkingConfig chunking = {});

    /// Split a file into page-tagged text. Throws with the reason a file can't be read.
    static std::vector<std::pair<int, std::string>> extractPages(const std::string& path);

    /// A PDF page's text with each run of unreadable glyphs (U+FFFD, e.g. a
    /// table's dot leaders) and stray control characters made one space.
    static std::string tidyPdfText(const std::string& text);

    /// Index (or re-index) a file. Returns the number of chunks added.
    size_t indexFile(const std::string& path);

    /// A picture of one page, for a reader that turns it into text.
    struct PagePicture {
        std::string mime;   // image/png or image/jpeg
        std::string bytes;  // the encoded picture
        std::string file;   // the document's file name
        int page = 0;
    };
    /// Reads the text off a page picture (a vision model). Throws std::runtime_error saying why
    /// it can't; an empty answer means it found no text.
    using PageReader = std::function<std::string(const PagePicture&)>;

    /// Read PDF pages that are pictures (a scan) through `reader`: a page with almost no text
    /// of its own has its pictures read and the result indexed with the page. Without a reader
    /// such a PDF is refused as having no text layer. `cancelled` stops a long read.
    void setPageReader(PageReader reader, std::function<bool()> cancelled = {});

    /// What reading a document's picture pages came to, the last time it was read.
    struct PageReadReport {
        std::vector<int> readPages;    // read through the page reader
        std::vector<int> unreadPages;  // pictures that could not be read: not in the index
        std::string why;               // why, for unreadPages
    };
    PageReadReport pageReadReport(const std::string& file) const;

    /// extractPages, plus the text the page reader gets from a PDF's picture pages. Throws as
    /// extractPages does, and when no page of a scan could be read.
    std::vector<std::pair<int, std::string>> readPages(const std::string& path);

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

    /// Top `k` chunks for `query`, optionally only from files whose path contains `fileFilter`
    /// (or, with `exactFile`, only from the file whose indexed path is `fileFilter`).
    std::vector<DocumentHit> query(const std::string& query, size_t k = 5,
                                   const std::string& fileFilter = "", bool exactFile = false) const;

    /// The indexed files a name refers to, most specific reading first: the same path, then
    /// the same trailing folders and file name, then a path that contains it. More than one
    /// means the name is ambiguous.
    std::vector<std::string> matchFiles(const std::string& name) const;

    /// Chunks that contain `text`, ignoring case, in index order; at most `limit`. `total`
    /// gets how many matched in all.
    std::vector<DocumentChunk> searchChunks(const std::string& text, size_t limit, size_t* total = nullptr) const;

    /// What bringing watched folders up to date changed.
    struct WatchChange {
        std::vector<std::string> added, updated, removed;
        std::vector<std::pair<std::string, std::string>> failed;  // file, reason
        bool empty() const { return added.empty() && updated.empty() && removed.empty() && failed.empty(); }
    };

    /// Watch a folder: index the supported files in it now, and from then on index what is
    /// added or changed and drop what is deleted each time refreshWatched() runs. `check`
    /// (may be empty) returns a refusal for a path that may not be read. Throws when `dir`
    /// is not a folder.
    WatchChange watchDirectory(const std::string& dir, const std::function<std::string(const std::string&)>& check = {});

    /// Bring every watched folder up to date, judging new files with the check its folder
    /// was added with. The document tools call it before they search, so no background
    /// thread is needed.
    WatchChange refreshWatched();

    /// The folders being watched, in the order they were added.
    std::vector<std::string> watchedDirectories() const;

    /// Where dump_document may write. Gets the path the model asked for (empty for the
    /// default) and the default file name; sets `path` to the absolute file to write and
    /// returns a refusal, or "" to allow it.
    using OutputCheck = std::function<std::string(std::string& path, const std::string& defaultName)>;

    /// Indexed files and their chunk counts.
    std::map<std::string, size_t> files() const;

    bool usesEmbeddings() const;
    std::string embeddingModel() const;

    /// What an embedder chosen late came to: the function and its model, or an empty function
    /// and why search stays keyword-only.
    struct EmbedderChoice {
        EmbedFunction embed;
        std::string model;
        std::string keywordOnlyReason;
    };

    /// Choose the embedder the first time a file is indexed instead of at construction, so
    /// asking the model server what it has costs nothing until documents are used. `choose`
    /// runs once; if it throws, search is keyword-only and says why. Call before indexing.
    void chooseEmbedderOnFirstIndex(std::function<EmbedderChoice()> choose);

    /// How search works now, for a tool result: "hybrid (keyword + <model>)" or
    /// "keyword only (<why>)".
    std::string retrievalMode() const;

    /// index_document, query_documents, list_indexed_documents. `checkPath`
    /// (may be empty) returns a refusal for paths the agent may not read.
    /// index_document also refuses a credential file, as file_read does.
    /// Also, on demand: add_watch_directory, query_specific_file, search_indexed_chunks,
    /// rag_status and dump_document, which writes a document's extracted text where `checkOutput` allows
    /// (the current folder when it is empty) and asks first.
    void registerTools(ToolRegistry& registry,
                       std::function<std::string(const std::string&)> checkPath = {},
                       OutputCheck checkOutput = {});

private:
    void removeFileLocked(const std::string& file);
    std::vector<std::string> tokens(const std::string& text) const;

    EmbedFunction embed_;
    std::string embeddingModel_;
    ChunkingConfig chunking_;

    mutable std::mutex mutex_;
    std::vector<DocumentChunk> chunks_;
    std::vector<std::map<std::string, int>> termFreq_;
    std::vector<size_t> lengths_;
    std::map<std::string, int> docFreq_;
    std::map<std::string, size_t> fileChunks_;
    std::unique_ptr<VectorIndex> vectors_;

    struct WatchedFolder {
        std::string dir;
        // Each file seen there and when it was last written; a file that failed stays
        // listed so it is not retried until it changes.
        std::map<std::string, std::filesystem::file_time_type> seen;
        std::map<std::string, bool> indexed;
        std::function<std::string(const std::string&)> check;
    };
    void syncWatched(WatchedFolder& folder, WatchChange& change);
    struct PictureRead {
        std::pair<std::filesystem::file_time_type, std::uintmax_t> stamp;
        std::vector<std::pair<int, std::string>> pages;
        PageReadReport report;
    };
    mutable std::mutex pageMutex_;
    PageReader pageReader_;
    std::function<bool()> pageReadCancelled_;
    std::map<std::string, PictureRead> pictureReads_;

    void settleEmbedder();
    mutable std::mutex embedderMutex_;
    std::function<EmbedderChoice()> chooseEmbedder_;
    std::string keywordOnlyReason_ = "no embedding model configured";

    mutable std::mutex watchMutex_;
    std::vector<WatchedFolder> watched_;
};

} // namespace gaia
