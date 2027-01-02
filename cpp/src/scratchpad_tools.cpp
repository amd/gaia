// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/scratchpad_tools.h"

#include "gaia/database.h"
#include "gaia/json_utils.h"
#include "gaia/security.h"
#include "gaia/tool_access.h"
#include "saved_database.h"
#include "sqlite3.h"

#include <algorithm>
#include <cmath>
#include <cstring>
#include <filesystem>
#include <limits>
#include <mutex>
#include <set>
#include <sstream>
#include <stdexcept>

namespace gaia {
namespace {

std::string identifier(const std::string& name) {
    if (name.empty() || name.size() > 64 || (name.front() >= '0' && name.front() <= '9') ||
        name.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_") != std::string::npos)
        throw std::invalid_argument("Use a name of 1-64 letters, digits or underscores, starting with a letter or underscore");
    return name;
}

// Construct DDL from tokens. No SQL fragment from the model goes into a write statement.
std::string columns(const std::string& input) {
    if (input.empty() || input.size() > 8192 || input.back() == ',')
        throw std::invalid_argument("Supply column names and types separated by commas (up to 8 KiB)");
    std::istringstream stream(input);
    std::string out, part;
    while (std::getline(stream, part, ',')) {
        std::istringstream field(part);
        std::string name, type, constraint;
        field >> name >> type;
        const auto upper = [](std::string value) {
            for (char& c : value) if (c >= 'a' && c <= 'z') c -= 'a' - 'A';
            return value;
        };
        type = upper(type);
        static const std::set<std::string> types{
            "INTEGER", "INT", "REAL", "FLOAT", "DOUBLE", "TEXT", "NUMERIC", "DECIMAL", "BLOB",
            "DATE", "DATETIME", "TIMESTAMP", "BOOLEAN", "VARCHAR", "BIGINT", "SMALLINT", "TINYINT"};
        if (!types.count(type)) throw std::invalid_argument("Expected a column name and a simple SQLite type");
        if (!out.empty()) out += ", ";
        out += "\"" + identifier(name) + "\" " + type;
        while (field >> constraint) {
            constraint = upper(constraint);
            if (constraint == "NOT" || constraint == "PRIMARY") {
                std::string next;
                field >> next;
                constraint += " " + upper(next);
            }
            if (constraint != "PRIMARY KEY" && constraint != "NOT NULL" && constraint != "UNIQUE")
                throw std::invalid_argument("Supported constraints: PRIMARY KEY, NOT NULL, UNIQUE");
            out += " " + constraint;
        }
    }
    return out;
}

void bindValue(Statement& insert, int position, const json& value) {
    if (value.is_null()) insert.bindNull(position);
    else if (value.is_boolean()) insert.bindBool(position, value.get<bool>());
    else if (value.is_string()) insert.bindText(position, value.get<std::string>());
    else if (value.is_number_unsigned() && value.get<uint64_t>() > uint64_t((std::numeric_limits<int64_t>::max)()))
        throw std::invalid_argument("Integer exceeds SQLite's signed 64-bit range");
    else if (value.is_number_integer()) insert.bindInt64(position, value.get<int64_t>());
    else if (value.is_number_float()) insert.bindDouble(position, value.get<double>());
    else throw std::invalid_argument("Each value must be a string, number, boolean or null");
}

int count(Database& db, const std::string& table) {
    auto stmt = db.prepare("SELECT COUNT(*) FROM " + table);
    stmt.step();
    return stmt.columnInt(0);
}

// Compare what SQLite actually created, so Python's unquoted column names
// and the native writer's quoted ones describe the same saved table.
json tableShape(Database& db, const std::string& table) {
    auto fields = db.prepare("PRAGMA table_info(" + table + ")");
    json shape = json::array();
    while (fields.step()) {
        shape.push_back({fields.columnText(1), fields.columnText(2), fields.columnInt(3),
                         fields.isNull(4) ? json(nullptr) : json(fields.columnText(4)), fields.columnInt(5)});
    }
    auto unique = db.prepare("SELECT l.seq, i.name FROM pragma_index_list(?) l "
                             "JOIN pragma_index_info(l.name) i WHERE l.origin='u' ORDER BY l.seq, i.seqno");
    unique.bindText(1, table);
    while (unique.step()) shape.push_back({unique.columnInt(0), unique.columnText(1)});
    return shape;
}

json insertRows(Database& db, const std::string& table, const std::string& data) {
    if (data.size() > 10 * 1024 * 1024) throw std::invalid_argument("Split the input into batches of at most 10 MiB");
    const auto rows = parseBoundedJson(data);
    if (!rows.is_array() || rows.empty() || rows.size() > 10000)
        throw std::invalid_argument("Pass 1-10000 rows as a JSON array");
    const int before = count(db, table);
    if (before + rows.size() > 1000000) throw std::invalid_argument("A table can hold at most one million rows");
    auto schema = db.prepare("SELECT * FROM " + table + " LIMIT 0");
    const int n = schema.columnCount();
    std::string slots;
    for (int i = 0; i < n; ++i) slots += i ? ",?" : "?";
    auto insert = db.prepare("INSERT INTO " + table + " VALUES (" + slots + ")");
    for (const auto& row : rows) {
        if (!(row.is_object() || row.is_array()) || row.size() != static_cast<size_t>(n))
            throw std::invalid_argument("Each row must supply one value per column in an array or object");
        for (int i = 0; i < n; ++i)
            bindValue(insert, i + 1, row.is_array() ? row.at(i) : row.at(schema.columnName(i)));
        insert.execute();
        insert.reset();
    }
    return {{"status", "success"}, {"inserted", rows.size()}, {"total_rows", before + rows.size()}};
}

// Authorize SQLite operations, including those inside nested expressions. This connection
// has no attached databases, virtual tables, user functions, triggers or extensions.
int selectOnly(void*, int action, const char* table, const char* function, const char* schema, const char*) {
    if (action == SQLITE_SELECT) return SQLITE_OK;
    if (action == SQLITE_READ && table && std::strncmp(table, "scratch_", 8) == 0 &&
        (!schema || std::strcmp(schema, "main") == 0)) return SQLITE_OK;
    if (action == SQLITE_FUNCTION && function &&
        sqlite3_stricmp(function, "load_extension") != 0 &&
        sqlite3_stricmp(function, "fts3_tokenizer") != 0) return SQLITE_OK;
    return SQLITE_DENY;
}

struct QueryScope {
    sqlite3* db;
    int remaining = 10000;
    explicit QueryScope(sqlite3* handle) : db(handle) {
        if (sqlite3_set_authorizer(db, selectOnly, nullptr) != SQLITE_OK)
            throw std::runtime_error("Cannot restrict scratchpad reads");
        sqlite3_progress_handler(db, 1000, [](void* value) -> int {
            return --*static_cast<int*>(value) <= 0;
        }, &remaining);
    }
    ~QueryScope() {
        sqlite3_progress_handler(db, 0, nullptr, nullptr);
        sqlite3_set_authorizer(db, nullptr, nullptr);
    }
};

json query(sqlite3* db, const std::string& sql) {
    if (sql.size() > 32768 || sql.find('\0') != std::string::npos)
        throw std::invalid_argument("Use a SELECT of at most 32 KiB without NUL bytes");
    QueryScope scope(db);
    sqlite3_stmt* raw = nullptr;
    const char* tail = nullptr;
    const int rc = sqlite3_prepare_v3(db, sql.c_str(), -1, SQLITE_PREPARE_NO_VTAB, &raw, &tail);
    std::unique_ptr<sqlite3_stmt, decltype(&sqlite3_finalize)> stmt(raw, sqlite3_finalize);
    if (rc != SQLITE_OK) throw std::invalid_argument(sqlite3_errmsg(db));
    if (!stmt || !sqlite3_stmt_readonly(raw) || sqlite3_stmt_isexplain(raw) ||
        std::string(tail).find_first_not_of(" \r\n\t") != std::string::npos || sqlite3_bind_parameter_count(raw))
        throw std::invalid_argument("Use one complete SELECT against scratch_ tables");
    json names = json::array(), rows = json::array();
    for (int i = 0; i < sqlite3_column_count(raw); ++i) names.push_back(sqlite3_column_name(raw, i));
    size_t bytes = names.dump().size();
    bool truncated = false;
    for (;;) {
        const int step = sqlite3_step(raw);
        if (step == SQLITE_DONE) break;
        if (step != SQLITE_ROW) throw std::runtime_error(sqlite3_errmsg(db));
        if (rows.size() >= 1000) { truncated = true; break; }
        json row = json::array();
        for (int i = 0; i < sqlite3_column_count(raw); ++i) {
            switch (sqlite3_column_type(raw, i)) {
                case SQLITE_INTEGER: row.push_back(sqlite3_column_int64(raw, i)); break;
                case SQLITE_FLOAT: {
                    const double value = sqlite3_column_double(raw, i);
                    if (!std::isfinite(value)) throw std::runtime_error("Non-finite query result");
                    row.push_back(value);
                    break;
                }
                case SQLITE_NULL: row.push_back(nullptr); break;
                case SQLITE_TEXT: {
                    const auto* text = sqlite3_column_text(raw, i);
                    const int len = sqlite3_column_bytes(raw, i);
                    if (!text || len > 65536) throw std::runtime_error("Text result exceeds 64 KiB or could not be read");
                    row.push_back(std::string(reinterpret_cast<const char*>(text), len));
                    break;
                }
                default: throw std::invalid_argument("Use hex() for binary results");
            }
        }
        bytes += row.dump().size();
        if (bytes > 256 * 1024) { truncated = true; break; }
        rows.push_back(std::move(row));
    }
    return {{"status", "success"}, {"columns", names}, {"rows", std::move(rows)}, {"truncated", truncated}};
}

}  // namespace

struct ChatScratchpad {
    std::mutex mutex;
    std::unique_ptr<Database> connection;

    std::function<std::string()> savedPath;

    static std::unique_ptr<Database> open(const std::string& path) {
        // Do not change the journal mode of an existing Python scratchpad.
        Database::Options options;
        options.walMode = false;
        auto db = std::make_unique<Database>(path, options);
        db->execute("PRAGMA trusted_schema=OFF; PRAGMA temp_store=MEMORY");
        sqlite3_limit(db->handle(), SQLITE_LIMIT_LENGTH, 1024 * 1024);
        sqlite3_limit(db->handle(), SQLITE_LIMIT_COLUMN, 128);
        sqlite3_limit(db->handle(), SQLITE_LIMIT_COMPOUND_SELECT, 16);
        auto page = db->prepare("PRAGMA page_size");
        if (!page.step() || page.columnInt(0) <= 0) throw std::runtime_error("Cannot read scratchpad page size");
        const int pages = 100 * 1024 * 1024 / page.columnInt(0);
        db->execute("PRAGMA max_page_count=" + std::to_string(pages));
        return db;
    }

    static void checkSchema(Database& db) {
        // Older Python tables have ordinary columns and sometimes autoindexes.
        // A trigger, view or cascading foreign key could affect a different table.
        auto schema = db.prepare("SELECT type, name FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*'");
        while (schema.step()) {
            const auto table = schema.columnText(1);
            if (schema.columnText(0) != "table" || table.rfind("scratch_", 0) != 0)
                throw std::runtime_error("Unexpected schema in scratchpad.db. Only scratch_ tables are supported.");
            identifier(table.substr(8));
            auto keys = db.prepare("PRAGMA foreign_key_list(" + table + ")");
            if (keys.step()) throw std::runtime_error("Saved scratchpad tables cannot have foreign keys");
        }
        auto special = db.prepare("SELECT 1 FROM pragma_table_list WHERE schema='main' AND type!='table'");
        if (special.step()) throw std::runtime_error("Saved scratchpad tables must be ordinary SQLite tables");
    }

    json run(const std::string& tool, const json& args) {
        std::lock_guard<std::mutex> lock(mutex);
        const auto scope = args.value("scope", "chat");
        std::unique_ptr<Database> saved;
        if (scope == "saved") {
            if (!savedPath) throw std::runtime_error("Saved tables require an interactive chat with memory enabled");
            const auto path = savedPath();
            const auto file = std::filesystem::u8path(path);
            detail::checkSavedDatabasePath(path);
            if (std::filesystem::exists(file)) {
                // Refuse an unrelated database before tightening its permissions.
                Database::Options options;
                options.readOnly = true;
                options.walMode = false;
                Database existing(path, options);
                existing.execute("PRAGMA trusted_schema=OFF");
                checkSchema(existing);
            }
            if (!std::filesystem::exists(file.parent_path())) makePrivateDir(file.parent_path().u8string());
            makePrivateFile(path);
            saved = open(path);
        } else if (scope == "chat") {
            if (!connection) connection = open(":memory:");
        } else {
            throw std::invalid_argument("Use scope chat or saved");
        }
        auto& db = saved ? *saved : *connection;
        // Check schema and count limits in the same snapshot as the operation,
        // even when other sessions have the saved database open.
        const bool read = tool == "query_data" || tool == "list_tables";
        Transaction tx(db, read ? Transaction::Behavior::Deferred : Transaction::Behavior::Immediate);
        if (saved) checkSchema(db);
        auto result = execute(db, tool, args);
        tx.commit();
        if (saved) result["scope"] = "saved";
        return result;
    }

    static json execute(Database& db, const std::string& tool, const json& args) {
        if (tool == "query_data") return query(db.handle(), args.at("sql").get<std::string>());
        if (tool == "list_tables") {
            auto tables = db.prepare("SELECT name FROM sqlite_schema WHERE type='table' AND name GLOB 'scratch_*' ORDER BY name");
            json result = json::array();
            while (tables.step()) {
                const auto name = identifier(tables.columnText(0).substr(8));
                const auto table = "scratch_" + name;
                auto info = db.prepare("PRAGMA table_info(" + table + ")");
                json fields = json::array();
                while (info.step()) fields.push_back({{"name", info.columnText(1)}, {"type", info.columnText(2)}});
                result.push_back({{"name", name}, {"columns", fields}, {"rows", count(db, table)}});
            }
            return {{"status", "success"}, {"tables", std::move(result)}};
        }
        const auto table = "scratch_" + identifier(args.at("table_name").get<std::string>());
        if (tool == "create_table") {
            const auto definition = columns(args.at("columns").get<std::string>());
            const auto shape = tableShape(db, table);
            if (!shape.empty()) {
                Database expected(":memory:");
                expected.execute("CREATE TABLE expected (" + definition + ")");
                if (shape != tableShape(expected, "expected"))
                    throw std::invalid_argument(table + " already exists with different columns. Use list_tables to inspect it.");
                return {{"status", "success"}, {"table", table}, {"already_exists", true}, {"rows", count(db, table)},
                        {"message", "Table already exists. Inserts append to its existing rows."}};
            }
            if (count(db, "sqlite_schema WHERE type='table' AND name GLOB 'scratch_*'") >= 100)
                throw std::runtime_error("Limit of 100 scratchpad tables");
            db.execute("CREATE TABLE " + table + " (" + definition + ")");
        } else if (tool == "insert_data") {
            return insertRows(db, table, args.at("data").get<std::string>());
        } else if (tool == "drop_table") {
            db.execute("DROP TABLE " + table);
        } else {
            throw std::invalid_argument("Unknown scratchpad operation");
        }
        return {{"status", "success"}, {"table", table}};
    }
};

std::function<void()> registerScratchpadTools(ToolRegistry& registry, std::function<std::string()> savedPath) {
    auto pad = std::make_shared<ChatScratchpad>();
    pad->savedPath = std::move(savedPath);
    auto add = [&](const std::string& name, const std::string& description, std::vector<ToolParameter> parameters) {
        ToolInfo tool;
        tool.name = name;
        tool.description = description;
        if (pad->savedPath) {
            parameters.push_back({"scope", ToolParamType::STRING, false,
                "chat (default, cleared with history) or saved (shared across chats on this PC, changes ask first)."});
            tool.description += " Use scope saved only for the user's saved tables.";
            if (!readsOnly(name)) {
                tool.policy = ToolPolicy::CONFIRM;
                tool.allowAlways = false;
                tool.needsConfirm = [](const json& args) { return args.value("scope", "chat") == "saved"; };
            }
        } else {
            tool.withheldArgs = {"scope"};
        }
        tool.parameters = std::move(parameters);
        tool.atomic = true;
        tool.callback = [pad, name](const json& args) { return pad->run(name, args); };
        registry.registerTool(std::move(tool));
    };
    const auto text = ToolParamType::STRING;
    const ToolParameter table{"table_name", text, true, "Table name without the scratch_ prefix."};
    add("create_table", "Create a SQLite table. The default chat table is cleared with chat history.",
        {table, {"columns", text, true, "Comma-separated definitions, e.g. id INTEGER PRIMARY KEY, item TEXT, amount REAL."}});
    add("insert_data", "Append a batch of rows atomically to a table.",
        {table, {"data", text, true, "JSON array of objects or ordered arrays. One value per column."}});
    add("query_data", "Read tables with a SQL SELECT. Use scratch_ before table names.",
        {{"sql", text, true, "Example: SELECT item, SUM(amount) FROM scratch_sales GROUP BY item"}});
    add("list_tables", "List tables with columns and row counts.", {});
    add("drop_table", "Delete a table and its rows.", {table});
    return [pad] {
        std::lock_guard<std::mutex> lock(pad->mutex);
        pad->connection.reset();
    };
}
}  // namespace gaia
