// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <filesystem>
#include <fstream>

#include "document_grant.h"

namespace testsupport {

inline void addLibraryUpload(gaia::Database& db, const std::filesystem::path& file, const std::filesystem::path& copy,
                             const gaia::detail::LibraryUpload::Reference& ref, const std::string& contents) {
    namespace fs = std::filesystem;
    fs::create_directories(copy.parent_path());
#ifndef _WIN32
    fs::permissions(copy.parent_path(), fs::perms::owner_all);
#endif
    std::ofstream(file) << contents;
    fs::copy_file(file, copy);
    gaia::detail::library_document::File original, staged;
    original.open(file);
    staged.open(copy);
    db.run("INSERT INTO copies VALUES(?, ?, ?, ?, ?, ?, ?, ?, strftime('%s','now') + 300, ?, ?)",
           ref.documentId, ref.revision, ref.lease, file.u8string(), gaia::FileStateTracker::hashFile(file.u8string()),
           original.size, original.mtime, original.identity, copy.filename().u8string(), staged.identity);
}

// The app owns migrations. A native host sees just two read-only projections.
inline void libraryUpload(gaia::Database& db, const std::filesystem::path& file, const std::filesystem::path& copy,
                          const gaia::detail::LibraryUpload::Reference& ref) {
    db.execute(
        "CREATE TABLE copies(document_id TEXT, revision INTEGER, lease TEXT, filepath TEXT, file_hash TEXT, "
        "file_size INTEGER, file_mtime REAL, original_id TEXT, expires_at INTEGER, snapshot TEXT, snapshot_id TEXT);"
        "CREATE TABLE chats(session_id TEXT);"
        "INSERT INTO chats VALUES ('first'), ('second');"
        "CREATE VIEW native_document_grants_v1 AS SELECT * FROM copies "
        "WHERE expires_at > CAST(strftime('%s','now') AS INTEGER);"
        "CREATE VIEW native_document_sessions_v1 AS SELECT session_id, document_id, filepath, revision "
        "FROM chats CROSS JOIN native_document_grants_v1;");
    addLibraryUpload(db, file, copy, ref, "morning");
}

}  // namespace testsupport
