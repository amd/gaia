// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// summarize_document, dump_document, index_directory and rag_status: the
// document tools skills name beyond index_document and query_documents. Names,
// arguments and result fields follow the Python agent's tools of the same names.

#pragma once

#include <functional>
#include <map>
#include <string>
#include <vector>

#include "gaia/document_index.h"
#include "gaia/file_tools.h"
#include "gaia/tool_registry.h"

namespace gaia {

struct DocumentExtrasHooks {
    /// Why the agent may not use this path, or "".
    std::function<std::string(const std::string& path)> checkPath;
    /// One model call: the reply text. Throws when the model can't be reached.
    std::function<std::string(const std::string& prompt, int maxTokens)> ask;
    /// The most words of a document one model call can take with room to answer.
    std::function<std::size_t()> sectionWords;
    std::function<bool()> stopped;
    /// Folder for a dump with no output_path.
    std::function<std::string()> cacheDir;
    /// Called before dump_document writes to a path the caller named.
    FileIOTools::BeforeChange beforeWrite;
};

/// The indexed files `query` names: an exact path, then trailing path parts
/// ("report.pdf", "docs/report.pdf"), then a substring. The first tier with a
/// match wins, so "report.pdf" never means "q3_report.pdf" when both are indexed.
std::vector<std::string> matchIndexedFiles(const std::map<std::string, std::size_t>& files, const std::string& query);

/// The text of `document` split into runs of at most `maxWords` words, on line ends where it can.
std::vector<std::string> splitIntoSections(const std::string& text, std::size_t maxWords);

void registerDocumentExtras(ToolRegistry& registry, DocumentIndex& docs, DocumentExtrasHooks hooks);

} // namespace gaia
