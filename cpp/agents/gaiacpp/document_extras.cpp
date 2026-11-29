// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "document_extras.h"

#include <algorithm>
#include <cctype>
#include <filesystem>
#include <fstream>
#include <memory>
#include <sstream>

namespace fs = std::filesystem;

namespace gaia {

namespace {

constexpr std::size_t kMaxDirectoryFiles = 500;

std::string lower(std::string s) {
    std::transform(s.begin(), s.end(), s.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    return s;
}

std::vector<std::string> pathParts(const std::string& path) {
    std::vector<std::string> parts;
    std::string part;
    for (const char c : path) {
        if (c == '/' || c == '\\') {
            if (!part.empty()) parts.push_back(part);
            part.clear();
        } else {
            part.push_back(c);
        }
    }
    if (!part.empty()) parts.push_back(part);
    return parts;
}

std::size_t countWords(const std::string& text) {
    std::size_t words = 0;
    bool in = false;
    for (const unsigned char c : text) {
        const bool space = std::isspace(c) != 0;
        if (!space && !in) ++words;
        in = !space;
    }
    return words;
}

// The document's text with a [Page N] line before each page, as the Python agent's cache holds it.
std::string documentText(const std::string& path, int* pages) {
    std::string text;
    int count = 0;
    for (const auto& [page, body] : DocumentIndex::extractPages(path)) {
        if (page > 0) {
            text += "[Page " + std::to_string(page) + "]\n";
            ++count;
        }
        text += body;
        if (text.empty() || text.back() != '\n') text += '\n';
    }
    if (pages) *pages = count;
    return text;
}

json notIndexed(const std::string& name) {
    return {{"status", "error"},
            {"error", "Document '" + name + "' not found in indexed documents. Use index_document first."},
            {"hint", "Use list_indexed_documents to see available documents."}};
}

json ambiguous(const std::string& name, const std::vector<std::string>& matches) {
    return {{"status", "error"},
            {"error", "'" + name + "' matches " + std::to_string(matches.size()) +
                          " indexed documents. Name one of them by its full path."},
            {"matches", matches}};
}

const std::map<std::string, std::string>& summaryStyles() {
    static const std::map<std::string, std::string> styles = {
        {"brief", "Write at most three complete sentences with only two or three essential, concrete takeaways. "
                  "Use no headings or Markdown bullets, and do not begin with filler such as 'Overall' or 'In summary'."},
        {"detailed", "Write a comprehensive summary of at least 250 words and at most 1,000 words covering every "
                     "major topic, key point and important detail in full paragraphs. Keep every number, "
                     "percentage, dollar amount, date and metric. Do not use bullets."},
        {"bullets", "Write only a flat Markdown bullet list with at most three top-level bullets. Keep each bullet "
                    "under 20 words and to one idea; use no headings, numbering, paragraphs or nested sub-bullets."},
    };
    return styles;
}

}  // namespace

std::vector<std::string> matchIndexedFiles(const std::map<std::string, std::size_t>& files, const std::string& query) {
    std::vector<std::string> exact, suffix, part;
    const std::vector<std::string> wanted = pathParts(query);
    if (wanted.empty()) return {};
    const std::string needle = lower(query);
    for (const auto& [file, chunks] : files) {
        const std::vector<std::string> have = pathParts(file);
        if (have == wanted) {
            exact.push_back(file);
        } else if (have.size() >= wanted.size() && std::equal(wanted.begin(), wanted.end(), have.end() - static_cast<std::ptrdiff_t>(wanted.size()))) {
            suffix.push_back(file);
        } else if (lower(file).find(needle) != std::string::npos) {
            part.push_back(file);
        }
    }
    return !exact.empty() ? exact : !suffix.empty() ? suffix : part;
}

std::vector<std::string> splitIntoSections(const std::string& text, std::size_t maxWords) {
    std::vector<std::string> sections;
    if (maxWords == 0) maxWords = 1;
    // Text written without spaces (Chinese, Japanese) is one "word" a line however long it is,
    // so a section is also held to the bytes that many words would be.
    const std::size_t maxBytes = maxWords * 8;
    std::string current;
    std::size_t words = 0;
    const auto flush = [&] {
        if (current.find_first_not_of(" \t\r\n") != std::string::npos) sections.push_back(current);
        current.clear();
        words = 0;
    };
    // One piece no longer than a section, cut between words where there are any, else between characters.
    const auto addPiece = [&](const std::string& piece, bool endOfLine) {
        const std::size_t pieceWords = countWords(piece);
        if (words + pieceWords > maxWords || current.size() + piece.size() > maxBytes) flush();
        current += piece;
        if (endOfLine) current += "\n";
        words += pieceWords;
    };
    std::istringstream lines(text);
    std::string line;
    while (std::getline(lines, line)) {
        if (countWords(line) <= maxWords && line.size() <= maxBytes) {
            addPiece(line, true);
            continue;
        }
        flush();
        std::size_t at = 0;
        while (at < line.size()) {
            // Up to maxWords words and maxBytes bytes, ending on a space or between characters.
            std::size_t end = at, seen = 0, lastSpace = std::string::npos;
            bool inWord = false;
            while (end < line.size() && end - at < maxBytes) {
                const bool space = std::isspace(static_cast<unsigned char>(line[end])) != 0;
                if (space && inWord && ++seen == maxWords) break;
                if (space) lastSpace = end;
                inWord = !space;
                ++end;
            }
            if (end < line.size() && end - at >= maxBytes) {
                if (lastSpace != std::string::npos && lastSpace > at) {
                    end = lastSpace;
                } else {
                    while (end > at + 1 && (static_cast<unsigned char>(line[end]) & 0xC0) == 0x80) --end;
                }
            }
            std::string piece = line.substr(at, end - at);
            const std::size_t first = piece.find_first_not_of(" \t");
            piece = first == std::string::npos ? std::string() : piece.substr(first);
            if (!piece.empty()) {
                current = piece;
                words = countWords(piece);
                flush();
            }
            at = end;
            while (at < line.size() && std::isspace(static_cast<unsigned char>(line[at]))) ++at;
        }
    }
    flush();
    return sections;
}

void registerDocumentExtras(ToolRegistry& registry, DocumentIndex& docs, DocumentExtrasHooks given) {
    const auto hooks = std::make_shared<DocumentExtrasHooks>(std::move(given));
    DocumentIndex* index = &docs;

    ToolInfo status;
    status.name = "rag_status";
    status.description = "Say what is in the document index: how many documents and chunks, their types and names.";
    status.policy = ToolPolicy::ALLOW;
    status.callback = [index](const json&) -> json {
        const std::map<std::string, std::size_t> files = index->files();
        std::size_t chunks = 0;
        std::uintmax_t bytes = 0;
        json names = json::array(), types = json::object();
        for (const auto& [file, count] : files) {
            chunks += count;
            names.push_back(file);
            std::error_code ec;
            const std::uintmax_t size = fs::file_size(fs::u8path(file), ec);
            if (!ec) bytes += size;
            const std::string ext = lower(fs::u8path(file).extension().u8string());
            types[ext] = types.value(ext, 0) + 1;
        }
        return {{"status", "success"},
                {"total_documents", files.size()},
                {"total_chunks", chunks},
                {"indexed_files", std::move(names)},
                {"document_types", std::move(types)},
                {"total_index_size_mb", static_cast<double>(bytes / 10486) / 100.0},
                {"retrieval", index->usesEmbeddings() ? "meaning and keywords" : "keywords"},
                {"embedding_model", index->usesEmbeddings() ? json(index->embeddingModel()) : json(nullptr)}};
    };
    registry.registerTool(std::move(status));

    ToolInfo dir;
    dir.name = "index_directory";
    dir.description =
        "Index every document in a folder so query_documents and summarize_document can use them. Returns "
        "what was indexed, what failed and what was skipped, each with the reason.";
    dir.parameters = {{"directory_path", ToolParamType::STRING, true, "The folder."},
                      {"recursive", ToolParamType::BOOLEAN, false, "Also the folders inside it (default false)."}};
    dir.policy = ToolPolicy::ALLOW;
    dir.callback = [index, hooks](const json& a) -> json {
        const std::string given = a.value("directory_path", "");
        if (given.empty()) return {{"status", "error"}, {"error", "directory_path is required: the folder to index."}};
        if (hooks->checkPath) {
            const std::string why = hooks->checkPath(given);
            if (!why.empty()) return {{"status", "error"}, {"error", why}};
        }
        std::error_code ec;
        const fs::path root = fs::u8path(given);
        if (!fs::is_directory(root, ec)) return {{"status", "error"}, {"error", "Not a folder: " + given}};
        const bool recursive = a.contains("recursive") && a["recursive"].is_boolean() && a["recursive"].get<bool>();
        std::vector<fs::path> found;
        const auto take = [&found](const fs::directory_entry& entry) {
            std::error_code e;
            const std::string name = entry.path().filename().u8string();
            if (!name.empty() && name[0] != '.' && entry.is_regular_file(e)) found.push_back(entry.path());
        };
        if (recursive) {
            for (fs::recursive_directory_iterator it(root, fs::directory_options::skip_permission_denied, ec), end;
                 !ec && it != end; it.increment(ec)) {
                const std::string name = it->path().filename().u8string();
                // Hidden folders and dependency folders hold nothing a person means by "my documents".
                if (it->is_directory(ec) && (name.empty() || name[0] == '.' || name == "node_modules")) {
                    it.disable_recursion_pending();
                    continue;
                }
                take(*it);
                if (found.size() > kMaxDirectoryFiles) break;
            }
        } else {
            for (fs::directory_iterator it(root, fs::directory_options::skip_permission_denied, ec), end;
                 !ec && it != end; it.increment(ec)) {
                take(*it);
                if (found.size() > kMaxDirectoryFiles) break;
            }
        }
        if (found.size() > kMaxDirectoryFiles) {
            return {{"status", "error"},
                    {"error", given + " holds more than " + std::to_string(kMaxDirectoryFiles) +
                                  " files, so nothing was indexed. Index a smaller folder, or the files you need "
                                  "with index_document."}};
        }
        std::sort(found.begin(), found.end());
        json indexed = json::array(), failed = json::array(), skipped = json::array();
        std::size_t chunks = 0;
        for (const fs::path& file : found) {
            if (hooks->stopped && hooks->stopped()) {
                skipped.push_back({{"file", file.u8string()}, {"reason", "stopped before it was reached"}});
                continue;
            }
            const std::string path = file.u8string();
            if (hooks->checkPath) {
                const std::string why = hooks->checkPath(path);
                if (!why.empty()) {
                    skipped.push_back({{"file", path}, {"reason", why}});
                    continue;
                }
            }
            try {
                const std::size_t added = index->indexFile(path);
                if (added == 0) {
                    skipped.push_back({{"file", path}, {"reason", "no text could be read from it"}});
                } else {
                    indexed.push_back(path);
                    chunks += added;
                }
            } catch (const std::exception& e) {
                failed.push_back({{"file", path}, {"reason", e.what()}});
            }
        }
        const bool any = !indexed.empty();
        json out = {{"status", any ? "success" : "error"},
                    {"directory", given},
                    {"indexed_files", indexed.size()},
                    {"indexed", std::move(indexed)},
                    {"failed_files", std::move(failed)},
                    {"skipped_files", std::move(skipped)},
                    {"total_chunks", chunks}};
        if (!any) out["error"] = "No document in " + given + " could be indexed; failed_files and skipped_files say why.";
        return out;
    };
    registry.registerTool(std::move(dir));

    ToolInfo dump;
    dump.name = "dump_document";
    dump.description =
        "Save the text of an indexed document as a Markdown file and return where it is. Without output_path "
        "it goes to GAIA's own cache folder.";
    dump.parameters = {{"file_name", ToolParamType::STRING, true, "Name or path of an indexed document."},
                       {"output_path", ToolParamType::STRING, false, "Where to save the .md file."}};
    dump.policy = ToolPolicy::CONFIRM;
    // GAIA's own cache needs no approval; a path the model names does.
    dump.needsConfirm = [](const json& a) {
        return a.contains("output_path") && a["output_path"].is_string() && !a["output_path"].get<std::string>().empty();
    };
    dump.callback = [index, hooks](const json& a) -> json {
        const std::string name = a.value("file_name", "");
        const std::vector<std::string> matches = matchIndexedFiles(index->files(), name);
        if (matches.empty()) return notIndexed(name);
        if (matches.size() > 1) return ambiguous(name, matches);
        const std::string& source = matches[0];
        int pages = 0;
        std::string text;
        try {
            text = documentText(source, &pages);
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", std::string("Could not read ") + source + ": " + e.what()}};
        }
        if (text.find_first_not_of(" \t\r\n") == std::string::npos) {
            return {{"status", "error"}, {"error", "No text could be read from " + source + "."}};
        }
        std::string out = a.contains("output_path") && a["output_path"].is_string() ? a["output_path"].get<std::string>() : "";
        std::error_code ec;
        if (out.empty()) {
            const std::string cache = hooks->cacheDir ? hooks->cacheDir() : std::string();
            if (cache.empty()) return {{"status", "error"}, {"error", "output_path is required here: there is no cache folder to save to."}};
            fs::create_directories(fs::u8path(cache), ec);
            // Two documents of one name in different folders each get a file.
            const std::string tag = std::to_string(std::hash<std::string>{}(source) % 0xFFFFFF);
            out = (fs::u8path(cache) / (fs::u8path(source).stem().u8string() + "_" + tag + "_extracted.md")).u8string();
        } else {
            if (hooks->checkPath) {
                const std::string why = hooks->checkPath(out);
                if (!why.empty()) return {{"status", "error"}, {"error", why}};
            }
            if (fs::exists(fs::u8path(out), ec)) {
                return {{"status", "error"},
                        {"error", out + " already exists, so nothing was written. Choose another output_path."}};
            }
            try {
                if (hooks->beforeWrite) hooks->beforeWrite(out);
            } catch (const std::exception& e) {
                return {{"status", "error"}, {"error", e.what()}};
            }
            fs::create_directories(fs::u8path(out).parent_path(), ec);
        }
        const std::string body = "# Extracted Text from " + fs::u8path(source).filename().u8string() + "\n\n**Source File:** " +
                                 source + "\n**Pages:** " + (pages > 0 ? std::to_string(pages) : std::string("N/A")) +
                                 "\n\n---\n\n" + text;
        {
            std::ofstream file(fs::u8path(out), std::ios::binary | std::ios::trunc);
            file << body;
            file.close();
            if (!file) return {{"status", "error"}, {"error", "Could not write " + out + "."}};
        }
        return {{"status", "success"},
                {"output_path", out},
                {"source", source},
                {"characters", text.size()},
                {"pages", pages}};
    };
    registry.registerTool(std::move(dump));

    ToolInfo summary;
    summary.name = "summarize_document";
    summary.description =
        "Summarize an indexed document, however long: it is read in sections and the sections are combined. "
        "Use it instead of reading a large document page by page.";
    summary.parameters = {
        {"file_path", ToolParamType::STRING, true, "Name or path of an indexed document."},
        {"summary_type", ToolParamType::STRING, false, "brief, detailed (default) or bullets."},
        {"max_words_per_section", ToolParamType::INTEGER, false, "Most words read at once (default 20000)."},
    };
    summary.policy = ToolPolicy::ALLOW;
    summary.callback = [index, hooks](const json& a) -> json {
        const std::string name = a.value("file_path", "");
        const std::vector<std::string> matches = matchIndexedFiles(index->files(), name);
        if (matches.empty()) return notIndexed(name);
        if (matches.size() > 1) return ambiguous(name, matches);
        const std::string type = a.contains("summary_type") && a["summary_type"].is_string() ? a["summary_type"].get<std::string>() : "detailed";
        const auto style = summaryStyles().find(type);
        if (style == summaryStyles().end()) {
            return {{"status", "error"}, {"error", "Invalid summary_type '" + type + "'. Valid types: brief, detailed, bullets"}};
        }
        if (!hooks->ask) return {{"status", "error"}, {"error", "No model is available to summarize with."}};
        const std::string& source = matches[0];
        std::string text;
        try {
            text = documentText(source, nullptr);
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", std::string("Could not read ") + source + ": " + e.what()}};
        }
        const std::size_t totalWords = countWords(text);
        if (totalWords == 0) return {{"status", "error"}, {"error", "No text could be read from " + source + "."}};
        long long asked = a.contains("max_words_per_section") && a["max_words_per_section"].is_number_integer()
                              ? a["max_words_per_section"].get<long long>()
                              : 20000;
        // What one model call can hold decides, whatever was asked for.
        const std::size_t fits = hooks->sectionWords ? hooks->sectionWords() : 20000;
        const std::size_t perSection = std::max<std::size_t>(200, std::min<std::size_t>(fits, static_cast<std::size_t>(std::clamp<long long>(asked, 200, 20000))));
        const std::string fileName = fs::u8path(source).filename().u8string();
        const auto finish = [&](const std::string& said, std::size_t sections) -> json {
            return {{"status", "success"},
                    {"summary", said},
                    {"summary_type", type},
                    {"file", source},
                    {"total_words", totalWords},
                    {"sections_processed", sections}};
        };
        try {
            const std::vector<std::string> sections = splitIntoSections(text, perSection);
            if (sections.size() <= 1) {
                const std::string said = hooks->ask("Summarize the document \"" + fileName + "\" below. " + style->second +
                                                    " Use only what the document says.\n\n---\n" + text, 4096);
                return finish(said, 1);
            }
            // Notes on each part; when the notes are themselves too long for one call, notes on the notes.
            std::vector<std::string> parts = sections;
            std::string notes;
            for (int pass = 0;; ++pass) {
                notes.clear();
                for (std::size_t i = 0; i < parts.size(); ++i) {
                    if (hooks->stopped && hooks->stopped()) {
                        return {{"status", "cancelled"},
                                {"error", "Stopped after " + std::to_string(i) + " of " + std::to_string(parts.size()) +
                                              " sections; no summary was produced."}};
                    }
                    const std::string part = hooks->ask(
                        "This is section " + std::to_string(i + 1) + " of " + std::to_string(parts.size()) +
                            " of the document \"" + fileName + "\". Extract its key facts, numbers, decisions and names, "
                            "keeping any [Page N] markers beside what they belong to. Write plain notes, at most 300 "
                            "words, using only what this section says.\n\n---\n" + parts[i],
                        2048);
                    notes += "## Section " + std::to_string(i + 1) + "\n" + part + "\n\n";
                }
                parts = splitIntoSections(notes, perSection);
                if (parts.size() <= 1) break;
                if (pass == 3) {
                    return {{"status", "error"},
                            {"error", "This document is too long to summarize in one go at this model's context size (" +
                                          std::to_string(totalWords) + " words). Summarize it a part at a time, or "
                                          "load the model with a larger context."}};
                }
            }
            const std::string said = hooks->ask("These are notes on each section of the document \"" + fileName +
                                                "\", in order. Write one summary of the whole document from them. " +
                                                style->second + " Use only what the notes say.\n\n---\n" + notes, 4096);
            return finish(said, sections.size());
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", std::string("The summary could not be written: ") + e.what()}};
        }
    };
    registry.registerTool(std::move(summary));
}

} // namespace gaia
