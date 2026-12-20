// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/scratchpad_tools.h"

#include "gaia/database.h"
#include "gaia/json_utils.h"
#include "sqlite3.h"

#include <algorithm>
#include <cmath>
#include <cstring>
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
    Transaction batch(db);
    auto insert = db.prepare("INSERT INTO " + table + " VALUES (" + slots + ")");
    for (const auto& row : rows) {
        if (!(row.is_object() || row.is_array()) || row.size() != static_cast<size_t>(n))
            throw std::invalid_argument("Each row must supply one value per column in an array or object");
        for (int i = 0; i < n; ++i)
            bindValue(insert, i + 1, row.is_array() ? row.at(i) : row.at(schema.columnName(i)));
        insert.execute();
        insert.reset();
    }
    batch.commit();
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

    json run(const std::string& tool, const json& args) {
        std::lock_guard<std::mutex> lock(mutex);
        if (!connection) {
            auto created = std::make_unique<Database>(":memory:");
            created->execute("PRAGMA page_size=4096; PRAGMA max_page_count=25600; PRAGMA temp_store=MEMORY");
            sqlite3_limit(created->handle(), SQLITE_LIMIT_LENGTH, 1024 * 1024);
            sqlite3_limit(created->handle(), SQLITE_LIMIT_COLUMN, 128);
            sqlite3_limit(created->handle(), SQLITE_LIMIT_COMPOUND_SELECT, 16);
            connection = std::move(created);
        }
        auto& db = *connection;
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
            if (count(db, "sqlite_schema WHERE type='table'") >= 100) throw std::runtime_error("Limit of 100 scratchpad tables");
            db.execute("CREATE TABLE " + table + " (" + columns(args.at("columns").get<std::string>()) + ")");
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

std::function<void()> registerScratchpadTools(ToolRegistry& registry) {
    auto pad = std::make_shared<ChatScratchpad>();
    auto add = [&](const std::string& name, const std::string& description, std::vector<ToolParameter> parameters) {
        ToolInfo tool;
        tool.name = name;
        tool.description = description;
        tool.parameters = std::move(parameters);
        tool.atomic = true;
        tool.callback = [pad, name](const json& args) { return pad->run(name, args); };
        registry.registerTool(std::move(tool));
    };
    const auto text = ToolParamType::STRING;
    const ToolParameter table{"table_name", text, true, "Table name without the scratch_ prefix."};
    add("create_table", "Create a temporary SQLite table for this chat. Clearing the chat deletes the data.",
        {table, {"columns", text, true, "Comma-separated definitions, e.g. id INTEGER PRIMARY KEY, item TEXT, amount REAL."}});
    add("insert_data", "Append a batch of rows atomically to a chat table.",
        {table, {"data", text, true, "JSON array of objects or ordered arrays. One value per column."}});
    add("query_data", "Read the chat tables with a SQL SELECT. Use scratch_ before table names.",
        {{"sql", text, true, "Example: SELECT item, SUM(amount) FROM scratch_sales GROUP BY item"}});
    add("list_tables", "List this chat's temporary tables with columns and row counts.", {});
    add("drop_table", "Delete a temporary table from this chat.", {table});
    return [pad] {
        std::lock_guard<std::mutex> lock(pad->mutex);
        pad->connection.reset();
    };
}
}  // namespace gaia
