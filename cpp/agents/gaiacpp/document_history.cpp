// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "document_history.h"
#include "document_sources.h"
#include "path_utils.h"
#include <gaia/file_tools.h>
#include <gaia/document_index.h>
#include <gaia/json_utils.h>

#include <algorithm>
#include <filesystem>
#include <functional>
#include <map>
#include <regex>
#include <utility>

namespace fs = std::filesystem;

namespace gaia::document_history {

// Whether `m` is a document search's result; `prefix` gets what stands before its JSON.
static bool isDocumentSearchResult(const Message& m, std::string& prefix) {
    // A tool call the model wrote as text comes back as a user message with this prefix (Message::toJson).
    static const std::string textResult = "[Result from query_documents]: ";
    static const std::string summaryResult = "[Result from summarize_document]: ";
    prefix.clear();
    if (m.role == MessageRole::USER) {
        if (m.content.rfind(textResult, 0) == 0) prefix = textResult;
        else if (m.content.rfind(summaryResult, 0) == 0) prefix = summaryResult;
        return !prefix.empty();
    }
    return m.role == MessageRole::TOOL && (m.name == "query_documents" || m.name == "summarize_document");
}

// The passages of `file` that earlier searches in this chat returned.
std::vector<std::string> passagesSeen(const std::vector<Message>& history, const std::string& file) {
    std::vector<std::string> seen;
    std::string prefix;
    for (const auto& m : history) {
        if (!isDocumentSearchResult(m, prefix)) continue;
        const json result = parseBoundedJsonOrDiscarded(m.content.substr(prefix.size()));
        if (!result.is_object() || !result.contains("results") || !result["results"].is_array()) continue;
        for (const auto& r : result["results"]) {
            if (r.is_object() && r.contains("file") && r["file"] == file &&
                r.contains("text") && r["text"].is_string()) {
                seen.push_back(r["text"].get<std::string>());
            }
        }
    }
    return seen;
}

Changes::Changes(const std::string& folder, const std::set<std::string>& detached,
                 const std::set<std::string>& unreadable, const std::set<std::string>& refreshed)
    : base(folder) {
    if (base.empty()) {
        std::error_code ec;
        base = fs::current_path(ec).u8string();
    }
    for (const auto& p : detached) gone.insert(key(p));
    for (const auto& p : unreadable) lost.insert(key(p));
    for (const auto& p : refreshed) changed.insert(key(p));
}

std::string Changes::key(const std::string& file) const {
    // Use the same canonical identity as the workspace checks. A direct read
    // may name an attachment through a symlink or relative path.
    return pathKey(fs::u8path(base) / fs::u8path(paths::expandUser(file)));
}

bool Changes::affects(const std::string& file) const {
    if (gone.empty() && lost.empty() && changed.empty()) return false;
    const auto id = key(file);
    return gone.count(id) || lost.count(id) || changed.count(id);
}

// Legacy text calls and clipped results may not be whole JSON objects.
static std::string firstPath(const std::string& text) {
    static const std::regex pathField(R"re("path"\s*:\s*"((?:[^"\\]|\\.)*)")re");
    std::smatch m;
    if (!std::regex_search(text, m, pathField)) return "";
    const auto value = parseBoundedJsonOrDiscarded("\"" + m[1].str() + "\"");
    return value.is_string() ? value.get<std::string>() : "";
}

// Only the desktop replays unmodified tool results between turns. Match a
// source within a particular result, so a new read of the same file survives
// and mixed searches keep unrelated hits. No document text is retained.
struct ResultSources {
    const Changes& changes;
    const Replay* replay;
    Replay& next;
    size_t result;

    bool removed(const std::string& id, bool missing = false) const {
        bool stale = missing || changes.gone.count(id) || changes.lost.count(id) || changes.changed.count(id);
        if (replay) {
            const auto source = std::hash<std::string>{}(id);
            const auto before = replay->removed.find(result);
            if (before != replay->removed.end() && before->second.count(source)) stale = true;
            if (stale) next.removed[result].insert(source);
        }
        return stale;
    }
};

static bool prunePassages(json& result, const std::string& body, const ResultSources& sources,
                          const std::set<std::string>* indexed) {
    const auto& changes = sources.changes;
    auto files = document_sources::sources("query_documents", result);
    if (result.is_object() && result.contains("file") && result["file"].is_string())
        files.insert(result["file"].get<std::string>());
    if (!result.is_object()) {
        static const std::regex fileField(R"re("file"\s*:\s*"((?:[^"\\]|\\.)*)")re");
        for (std::sregex_iterator it(body.begin(), body.end(), fileField), end; it != end; ++it) {
            const auto value = parseBoundedJsonOrDiscarded("\"" + (*it)[1].str() + "\"");
            if (value.is_string()) files.insert(value.get<std::string>());
        }
    }
    std::set<std::string> removed;
    std::string names, empty, changed;
    for (const auto& file : files) {
        const auto id = changes.key(file);
        if (!sources.removed(id, indexed && !indexed->count(id))) continue;
        removed.insert(file);
        const bool detached = changes.gone.count(id) || (indexed && !indexed->count(id));
        auto& to = changes.lost.count(id) ? empty : detached ? names : changed;
        to += (to.empty() ? "" : ", ") + fs::u8path(file).filename().u8string();
    }
    if (removed.empty()) return false;
    std::string note;
    if (!names.empty()) {
        note = "No longer attached to this chat: " + names +
               ". Its passages were taken out. If the user asks about it, say it isn't attached "
               "anymore and they can attach it again.";
    }
    if (!empty.empty()) {
        note += (note.empty() ? "" : " ") + std::string("No text can be read from this attached file now: ") + empty +
                ". Its earlier passages were taken out, so don't answer from them.";
    }
    if (!changed.empty()) {
        note += (note.empty() ? "" : " ") + std::string("Refreshed: ") + changed +
                ". Check the current document before answering. Earlier answers may be out of date.";
    }
    // Only an intact search result can retain hits from other files. A
    // summary, evaluation, or partial result may mix evidence across files.
    json kept = json::array();
    if (result.is_object() && result.contains("results") && result["results"].is_array()) {
        for (const auto& r : result["results"]) {
            if (r.is_object() && r.contains("file") && r["file"].is_string() &&
                !removed.count(r["file"].get_ref<const std::string&>())) kept.push_back(r);
        }
    }
    result = {{"status", "success"}, {"results", std::move(kept)}, {"note", note}};
    return true;
}

bool prune(std::vector<Message>& history, const DocumentIndex* docs, const Changes& changes,
           const std::set<int>& invalidOutputs, Replay* replay) {
    Replay next;
    if (history.empty()) {
        if (replay) replay->removed.clear();
        return false;
    }
    std::set<std::string> indexed;
    if (docs) {
        for (const auto& entry : docs->files()) indexed.insert(changes.key(entry.first));
    }
    bool pruned = false;
    std::map<std::string, std::string> callName, callPath;
    std::string lastAssistantText;
    for (auto& m : history) {
        if (m.role == MessageRole::ASSISTANT) {
            lastAssistantText = m.content;
            for (const auto& tc : m.toolCalls) {
                callName[tc.id] = tc.name;
                if (tc.name == "file_read") callPath[tc.id] = firstPath(tc.arguments);
            }
            continue;
        }
        std::string prefix, tool, path;
        if (m.role == MessageRole::USER && m.content.rfind("[Result from ", 0) == 0) {
            const auto end = m.content.find("]: ");
            if (end == std::string::npos) continue;
            prefix = m.content.substr(0, end + 3);
            tool = m.content.substr(13, end - 13);
        } else if (m.role == MessageRole::TOOL) {
            tool = m.name.value_or("");
            if (m.toolCallId) {
                if (tool.empty()) tool = callName[*m.toolCallId];
                if (tool == "file_read") path = callPath[*m.toolCallId];
            }
        }
        if (!document_sources::tracks(tool)) continue;
        const auto body = m.content.substr(prefix.size());
        const ResultSources sources{changes, replay, next, replay ? std::hash<std::string>{}(body) : 0};
        json result = parseBoundedJsonOrDiscarded(body);
        const bool hasId = result.is_object() && result.contains("output_id") && result["output_id"].is_number_integer();
        const bool derived = (result.is_object() && result.contains(document_sources::kTag)) ||
                             body.rfind(document_sources::kTrailer) != std::string::npos;
        bool revoked = hasId && invalidOutputs.count(result["output_id"].get<int>());
        if (derived) {
            for (const auto& file : document_sources::fromText(tool, body)) {
                if (sources.removed(changes.key(file))) revoked = true;
            }
        }
        if (revoked) {
            result = {{"status", "error"}, {"note", "A source changed or became unavailable. "
                                                    "Check the current document before answering."}};
        } else if (tool == "file_read") {
            if (path.empty()) path = firstPath(body);
            if (path.empty() && !prefix.empty()) path = firstPath(lastAssistantText);
            if (path.empty()) continue;
            const auto id = changes.key(path);
            if (!sources.removed(id)) continue;
            const auto name = fs::u8path(path).filename().u8string();
            std::string note;
            if (changes.lost.count(id)) {
                note = "Still attached but unreadable: " + name + ". Its earlier text was removed. Do not answer from it.";
            } else if (!changes.gone.count(id)) {
                note = "Refreshed: " + name + ". Read it again before answering. Earlier answers may be out of date.";
            } else {
                note = "No longer attached to this chat: " + name +
                       ". Its text was taken out. If the user asks about it, say it isn't "
                       "attached anymore and they can attach it again.";
            }
            result = {{"path", path}, {"note", note}};
        } else if (tool == "read_tool_output" || !prunePassages(result, body, sources, docs ? &indexed : nullptr)) {
            continue;
        }
        m.content = prefix + result.dump(-1, ' ', false, json::error_handler_t::replace);
        pruned = true;
    }
    if (replay) *replay = std::move(next);
    if (pruned || !invalidOutputs.empty()) {
        for (auto& m : history) m.reasoning.reset();
    }
    return pruned;
}

}  // namespace gaia::document_history
