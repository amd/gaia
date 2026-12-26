// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include "gaia/json_utils.h"
#include "gaia/types.h"

#include <set>
#include <string>

namespace gaia::document_sources {

// Keep the source with a page or summary even when the original result has
// left the conversation. These tags can invalidate a read, never grant one.
using Files = std::set<std::string>;
inline constexpr char kTag[] = "document_sources";
inline constexpr char kTrailer[] = "\n[Document sources: ";

inline bool tracks(const std::string& name) {
    return name == "file_read" || name == "query_documents" || name == "summarize_document" ||
           name == "read_tool_output";
}

inline Files sources(const std::string& tool, const json& result) {
    Files files;
    if (!tracks(tool) || !result.is_object()) return files;
    auto add = [&](const json& path) {
        if (!path.is_string()) return;
        const auto& name = path.get_ref<const std::string&>();
        if (!name.empty()) files.insert(name);
    };
    if (result.contains(kTag) && result[kTag].is_array()) {
        for (const auto& file : result[kTag]) add(file);
    }
    if (tool == "file_read" && result.contains("path")) add(result["path"]);
    if (tool == "summarize_document" && result.contains("file")) add(result["file"]);
    if (tool == "query_documents" && result.contains("results") && result["results"].is_array()) {
        for (const auto& hit : result["results"]) {
            if (hit.is_object() && hit.contains("file")) add(hit["file"]);
        }
    }
    return files;
}

// Clipped and evicted text need not be valid JSON. Preserve a machine-readable
// suffix alongside the output id so even a restored session can discard it.
inline std::string trailer(const Files& files) {
    return files.empty() ? "" : kTrailer + json(files).dump(-1, ' ', false, json::error_handler_t::replace) + "]";
}

inline Files fromText(const std::string& tool, const std::string& body) {
    if (!tracks(tool)) return {};
    const auto at = body.rfind(kTrailer);
    if (at != std::string::npos && body.back() == ']') {
        const size_t start = at + sizeof(kTrailer) - 1;
        const auto array = parseBoundedJsonOrDiscarded(body.substr(start, body.size() - start - 1));
        if (array.is_array()) return sources(tool, json{{kTag, array}});
    }
    return sources(tool, parseBoundedJsonOrDiscarded(body));
}

}  // namespace gaia::document_sources
