// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <algorithm>
#include <limits>
#include <map>
#include <optional>
#include <set>

#include "document_owner.h"
#include "gaia/json_utils.h"
#include "sidecar.h"

namespace gaia::sidecar_documents {

using Owner = detail::DocumentOwner;
using State = detail::DocumentCoordinator::State;
namespace library = detail::library_document;
using Selection = std::map<std::string, library::Row>;
struct Expected {
    std::string documentId;
    int64_t revision;
};
using Expectations = std::map<std::string, Expected>;
inline constexpr auto retry = " In Documents, reindex the file or remove it from this chat, then send your question again.";

inline std::string retryLibrary() { return std::string("Cannot verify this library document.") + retry; }

// Only the default desktop role has a known background policy. A library
// grant is independent of any one chat's workspace or approval cards.
inline bool supported(const SidecarOptions& options) {
    return !options.noDocuments && options.allowedTools.empty() && options.disallowedTools.empty() &&
           options.skillSet.empty() && options.skillManifest.empty() && !paths::isSet("GAIA_ALLOWED_PATHS");
}

// The relay can reconnect to a different process at the same URL. The
// non-secret prefix identifies the intended reader even if a turn arrives
// before prepare. Library authorization still requires the entire grant.
inline bool forHost(const Owner::Reference& ref, const std::string& host) {
    return ref.lease.compare(0, host.size(), host) == 0;
}

// An in-place edit can restore size and mtime. A changed metadata stamp
// sends a cached attachment through the guarded digest check again.
inline uint64_t changeStamp(const library::Row& row) {
    library::File original;
    uint64_t stamp = 0;
    original.open(std::filesystem::u8path(row.file), false, &stamp);
    library::require(library::matches(row, original, false));
    return stamp;
}

inline std::optional<Owner::Reference> request(const std::string& body) {
    if (body.size() > 1024) return {};
    const auto data = parseBoundedJsonOrDiscarded(body, 2);
    if (!data.is_object() || data.size() != 3 || !data.contains("document_id") || !data["document_id"].is_string() ||
        !data.contains("revision") || !data["revision"].is_number_integer() ||
        !data.contains("lease") || !data["lease"].is_string()) return {};
    Owner::Reference ref{data["document_id"].get<std::string>(), data["revision"].get<int64_t>(),
                         data["lease"].get<std::string>()};
    if (!ref.valid()) return {};
    return ref;
}

// The desktop waited for these exact library uploads. The list is a condition
// on documents, never a source of additional paths or a substitute for a grant.
inline std::optional<Expectations> expectations(const json& list, const std::vector<std::string>& documents) {
    if (!list.is_array() || list.empty() || list.size() > detail::DocumentCoordinator::Limits{}.jobs) return {};
    Expectations result;
    std::set<std::string> ids;
    std::set<int64_t> revisions;  // Primary key of native_document_copies, across all documents.
    for (const auto& item : list) {
        if (!item.is_object() || item.size() != 3 || !item.contains("path") || !item["path"].is_string() ||
            !item.contains("document_id") || !item["document_id"].is_string() ||
            !item.contains("revision") || !item["revision"].is_number_integer()) return {};
        const auto& path = item["path"].get_ref<const std::string&>();
        const auto& id = item["document_id"].get_ref<const std::string&>();
        const auto& number = item["revision"];
        if (path.find('\0') != std::string::npos || std::find(documents.begin(), documents.end(), path) == documents.end() ||
            id.empty() || id.size() > 128 || id.find('\0') != std::string::npos ||
            (number.is_number_unsigned() && number.get<uint64_t>() > (std::numeric_limits<int64_t>::max)())) return {};
        const auto revision = number.get<int64_t>();
        if (revision <= 0 || !revisions.insert(revision).second || !ids.insert(id).second ||
            !result.emplace(path, Expected{id, revision}).second) return {};
    }
    return result;
}

inline bool matches(const Expectations& expected, const Selection& selected) {
    // A direct attachment may have acquired a grant since the desktop checked.
    if (selected.size() != expected.size()) return false;
    for (const auto& [path, wanted] : expected) {
        const auto row = selected.find(path);
        if (row == selected.end() || row->second.ref.documentId != wanted.documentId ||
            row->second.ref.revision != wanted.revision) return false;
    }
    return true;
}

inline json progress(const Owner::Status& status) {
    const auto& step = status.progress;
    static const std::map<State, std::string> names = {
        {State::Queued, "queued"}, {State::Running, "running"}, {State::Paused, "paused"},
        {State::Ready, "ready"}, {State::Failed, "failed"}, {State::Cancelled, "cancelled"},
        {State::Expired, "expired"}};
    json result = {{"revision", status.revision}, {"state", names.at(step.state)},
                   {"source_closed", status.sourceClosed}};
    static const std::set<std::string> stages = {
        "checking", "reading", "chunking", "embedding", "validating", "indexing", "finishing"};
    if (stages.count(step.stage)) result["stage"] = step.stage;
    if (step.total) {
        result["done"] = step.done;
        result["total"] = step.total;
    }
    return result;
}

// One short-lived reader for this turn's selection, no open transaction.
// Do not open the library for clients that have never opted into uploads.
inline Selection select(const std::string& session, const std::vector<std::string>& paths, const std::string& host) {
    Selection selected;
    if (paths.empty()) return selected;
    const auto root = std::filesystem::u8path(gaia::paths::gaiaHome());
    std::error_code ec;
    if (root.empty()) return selected;
    const bool exists = std::filesystem::exists(root / "document-preparations", ec);
    library::require(!ec);
    if (!exists) return selected;
    // An old staging directory can outlive the entire chat database.
    // A present but unreadable or redirected database still fails closed.
    const auto database = std::filesystem::symlink_status(root / "chat" / "gaia_chat.db", ec);
    if (database.type() == std::filesystem::file_type::not_found) return selected;
    library::require(!ec);
    auto reader = std::make_shared<library::Reader>();
    for (const auto& path : paths) {
        if (CommandCancelScope::requested()) throw std::runtime_error("Document preparation cancelled.");
        if (auto row = library::read(nullptr, session, path, reader)) {
            library::require(forHost(row->ref, host));
            selected.emplace(path, std::move(*row));
        }
    }
    return selected;
}

}  // namespace gaia::sidecar_documents
