// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/bookmark_tool.h"
#include "gaia/database.h"
#include "gaia/secrets.h"
#include "gaia/security.h"
#include "gaia/tool_access.h"
#include "saved_database.h"

#include <filesystem>

namespace gaia {
namespace {
namespace fs = std::filesystem;

// The Python file index also has ordinary tables, a full-text index, and
// maintenance triggers on files. The bookmarks table itself must be inert.
void checkIndex(Database& db) {
    auto populated = db.prepare("SELECT 1 FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*' LIMIT 1");
    if (!populated.step()) return;
    // A table called "files" or "bookmarks" alone does not identify a GAIA
    // store. In particular DELETE must never match several unrelated rows.
    auto columns = db.prepare(
        "SELECT name, upper(type), pk, [notnull], hidden FROM pragma_table_xinfo('bookmarks') ORDER BY cid");
    for (const auto* name : {"id", "path", "label", "category", "created_at"}) {
        const std::string field = name;
        const char* type = field == "id" ? "INTEGER" : field == "created_at" ? "TIMESTAMP" : "TEXT";
        if (!columns.step() || columns.columnText(0) != field || columns.columnText(1) != type ||
            columns.columnInt(2) != (field == "id" ? 1 : 0) || columns.columnInt(3) != (field == "path" ? 1 : 0) ||
            columns.columnInt(4) != 0)
            throw std::runtime_error("Expected a GAIA file index with a compatible bookmarks table");
    }
    auto uniquePath = db.prepare(
        "SELECT 1 FROM pragma_index_list('bookmarks') AS i JOIN pragma_index_xinfo(i.name) AS x "
        "WHERE i.[unique]=1 AND i.partial=0 AND x.[key]=1 GROUP BY i.name "
        "HAVING count(*)=1 AND max(x.name)='path' AND max(x.coll)='BINARY'");
    if (columns.step() || !uniquePath.step())
        throw std::runtime_error("Expected a GAIA bookmarks table with unique paths");
    auto schema = db.prepare(
        "SELECT name FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*' AND ("
        "(type='table' AND name NOT IN ('bookmarks','schema_version','files','file_categories','scan_log',"
        "'files_fts','files_fts_data','files_fts_idx','files_fts_content','files_fts_docsize','files_fts_config')) OR "
        "(type='trigger' AND tbl_name!='files') OR type='view') LIMIT 1");
    if (schema.step()) throw std::runtime_error("Unexpected schema in the file index");
    auto special = db.prepare(
        "SELECT 1 FROM pragma_table_list WHERE schema='main' AND name='bookmarks' AND type!='table'");
    auto keys = db.prepare(
        "SELECT 1 FROM sqlite_schema AS s JOIN pragma_foreign_key_list(s.name) AS k "
        "WHERE s.type='table' AND (s.name='bookmarks' OR k.'table'='bookmarks' COLLATE NOCASE) LIMIT 1");
    if (special.step() || keys.step())
        throw std::runtime_error("Bookmarks require an ordinary table without foreign keys");
}

bool validText(const std::string& value, size_t limit) {
    return value.size() <= limit && value.find_first_of("\r\n\0", 0, 3) == std::string::npos;
}

// Match FileSystemIndexService, including existing category and creation time on rename.
json bookmark(const json& args, const std::string& file, const std::function<bool(const std::string&)>& permitted) {
    const auto action = args.value("action", "list");
    const auto input = args.value("path", "");
    const auto label = args.value("label", "");
    if (!validText(input, 4096) || !validText(label, 256) || (action != "add" && !label.empty()))
        throw std::invalid_argument("Use a single line path and a label of at most 256 bytes only when adding");
    auto allowed = [&](const std::string& path) {
        return validText(path, 4096) && fs::u8path(path).is_absolute() && permitted(path) &&
               credentialFileReason(path).empty();
    };
    detail::checkSavedDatabasePath(file);
    if (action == "list") {
        if (!input.empty()) throw std::invalid_argument("Choose add or remove when passing a path");
        json rows = json::array();
        bool more = false;
        if (fs::exists(fs::u8path(file))) {
            Database::Options options;
            options.readOnly = true;
            options.walMode = false;
            Database db(file, options);
            db.execute("PRAGMA trusted_schema=OFF");
            Transaction tx(db, Transaction::Behavior::Deferred);
            checkIndex(db);
            if (db.tableExists("bookmarks")) {
                auto query = db.prepare("SELECT path, label FROM bookmarks ORDER BY created_at DESC, id DESC");
                while (query.step()) {
                    const auto path = query.columnText(0);
                    if (!allowed(path)) continue;
                    if (rows.size() == 100) {
                        more = true;
                        break;
                    }
                    rows.push_back({{"path", path}, {"label", query.isNull(1) ? "" : query.columnText(1)}});
                }
            }
            tx.commit();
        }
        return {{"status", "success"}, {"bookmarks", std::move(rows)}, {"truncated", more}};
    }
    if ((action != "add" && action != "remove") || input.empty())
        throw std::invalid_argument("Use list, add or remove. Add and remove require a path");
    const auto path = fs::absolute(fs::u8path(input));
    if (!allowed(path.u8string())) throw std::invalid_argument("Bookmark path is outside the allowed files");
    const auto resolved = fs::weakly_canonical(path);
    const auto key = resolved.u8string();
    if (!allowed(key)) throw std::invalid_argument("Bookmark target is outside the allowed files");
    if (action == "add" && !fs::is_regular_file(resolved) && !fs::is_directory(resolved))
        throw std::invalid_argument("Choose an existing file or directory");
    const auto location = fs::u8path(file);
    if (!fs::exists(location.parent_path())) makePrivateDir(location.parent_path().u8string());
    if (!fs::exists(location)) makePrivateFile(file);
    Database::Options options;
    options.walMode = false;
    Database db(file, options);
    db.execute("PRAGMA trusted_schema=OFF");
    Transaction tx(db, Transaction::Behavior::Immediate);
    checkIndex(db);
    db.execute("CREATE TABLE IF NOT EXISTS bookmarks (id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE,"
               "label TEXT, category TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)");
    if (action == "add") {
        db.run("INSERT INTO bookmarks(path,label) VALUES(?,?) "
               "ON CONFLICT(path COLLATE BINARY) DO UPDATE SET label=excluded.label",
               key, label);
    } else {
        db.run("DELETE FROM bookmarks WHERE path COLLATE BINARY=?", key);
        if (!db.changes()) throw std::invalid_argument("No bookmark for this path");
    }
    tx.commit();
    return {{"status", "success"}, {"action", action}, {"path", key}};
}
}  // namespace

void registerBookmarkTool(ToolRegistry& registry, std::function<std::string()> database,
                          std::function<bool(const std::string&)> permitted) {
    ToolInfo tool;
    tool.name = "bookmark";
    tool.description = "Save, remove or list local file and folder bookmarks across chats. Lists up to 100 in scope.";
    tool.parameters = {{"action", ToolParamType::STRING, false, "list (default), add or remove"},
                       {"path", ToolParamType::STRING, false, "File or folder for add or remove"},
                       {"label", ToolParamType::STRING, false, "Optional name for add"}};
    tool.policy = ToolPolicy::CONFIRM;
    tool.allowAlways = false;
    tool.needsConfirm = [](const json& args) { return !readsOnly("bookmark", args); };
    tool.atomic = true;
    tool.callback = [database, permitted](const json& args) -> json {
        try {
            return bookmark(args, database(), permitted);
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", e.what()}};
        }
    };
    registry.registerTool(std::move(tool));
}

}  // namespace gaia
