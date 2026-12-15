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
// page numbers. With a page reader set, a scanned PDF page (little text, an image on it) is
// rendered with `pdftoppm` and read by a vision model. Office Open XML files (.docx, .xlsx,
// .pptx) are read directly from their zip XML parts, with slide numbers for .pptx and sheet
// headers for .xlsx. Other formats go through
// gaia::extractFile (plain text, Markdown, source) or registerExtractor().

#pragma once

#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <stdexcept>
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

/// Reads the text on a rendered PDF page, e.g. through a vision model. Returns the page's text;
/// throws with the reason when it can't read it.
using PageImageReader = std::function<std::string(const Image& page, int pageNumber)>;

/// Draws one page of a PDF as an image. The default runs poppler's `pdftoppm`.
using PageImageDrawer = std::function<Image(const std::string& pdfPath, int pageNumber)>;

/// Thrown by a PageImageReader to stop indexing the file (the user stopped the turn), rather
/// than leave the page unread and go on to the next.
struct GAIA_API PageReadStopped : std::runtime_error {
    using std::runtime_error::runtime_error;
};

struct GAIA_API DocumentChunk {
    std::string file;
    int page = 0;  // 1-based; 0 when the format has no pages
    std::string text;
    bool fromImage = false;  // read off a scanned page by the page reader, so it may hold misreadings
};

/// What indexing one file did beyond its chunks.
struct GAIA_API IndexReport {
    std::vector<int> imagePages;       // pages whose text was read off an image of the page
    std::vector<std::string> warnings;  // pages left unread, and why
    std::vector<int> unreadPages;       // every page those warnings are about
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
                           ChunkingConfig chunking = {});

    /// Split a file into page-tagged text. Throws with the reason a file can't be read.
    static std::vector<std::pair<int, std::string>> extractPages(const std::string& path);

    /// A PDF page's text with each run of unreadable glyphs (U+FFFD, e.g. a
    /// table's dot leaders) and stray control characters made one space.
    static std::string tidyPdfText(const std::string& text);

    /// Index (or re-index) a file. Returns the number of chunks added.
    size_t indexFile(const std::string& path, IndexReport* report = nullptr);

    /// Read scanned PDF pages with @p reader from now on; empty = leave them unread.
    void setPageImageReader(PageImageReader reader);

    /// Scanned pages read through the page reader per document, unless setMaxImagePages says otherwise.
    static constexpr size_t kMaxImagePagesPerDocument = 50;

    /// Read at most @p pages scanned pages of one document; the rest are reported unread.
    void setMaxImagePages(size_t pages);

    /// Draw page images in @p folder, which must be private to the user. Default: privatePageImageFolder().
    void setPageImageFolder(std::string folder);

    /// Draw scanned pages with @p drawer, for an app with its own PDF renderer; empty = pdftoppm.
    void setPageImageDrawer(PageImageDrawer drawer);

    /// A user-owned 0700 folder inside the temp folder (see stableScratchDir) for page images.
    /// Throws when no private folder can be made: the shared temp folder is never used instead.
    static std::string privatePageImageFolder();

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

    /// Top `k` chunks for `query`, optionally only from files whose path contains `fileFilter`.
    std::vector<DocumentHit> query(const std::string& query, size_t k = 5,
                                   const std::string& fileFilter = "") const;

    /// Indexed files and their chunk counts.
    std::map<std::string, size_t> files() const;

    bool usesEmbeddings() const { return static_cast<bool>(embed_); }
    const std::string& embeddingModel() const { return embeddingModel_; }

    /// index_document, query_documents, list_indexed_documents. `checkPath`
    /// (may be empty) returns a refusal for paths the agent may not read.
    /// index_document also refuses a credential file, as file_read does.
    void registerTools(ToolRegistry& registry,
                       std::function<std::string(const std::string&)> checkPath = {});

private:
    void removeFileLocked(const std::string& file);
    std::vector<std::string> tokens(const std::string& text) const;

    std::vector<std::pair<int, std::string>> extractPdfWithImages(const std::string& path,
                                                                  IndexReport& report) const;

    EmbedFunction embed_;
    PageImageReader readPage_;
    PageImageDrawer drawPage_;
    size_t maxImagePages_ = kMaxImagePagesPerDocument;
    std::string pageImageFolder_;
    std::string embeddingModel_;
    ChunkingConfig chunking_;

    mutable std::mutex mutex_;
    std::vector<DocumentChunk> chunks_;
    std::vector<std::map<std::string, int>> termFreq_;
    std::vector<size_t> lengths_;
    std::map<std::string, int> docFreq_;
    std::map<std::string, size_t> fileChunks_;
    std::unique_ptr<VectorIndex> vectors_;
};

} // namespace gaia
