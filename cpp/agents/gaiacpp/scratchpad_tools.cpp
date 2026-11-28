// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "scratchpad_tools.h"

#include <algorithm>
#include <cctype>
#include <cstdio>
#include <filesystem>
#include <functional>
#include <mutex>
#include <set>
#include <sstream>
#include <stdexcept>

#include "gaia/security.h"

namespace gaia {

namespace fs = std::filesystem;

namespace {

const char* const kPrefix = "scratch_";
const char* const kNameRule =
    "Table names may use only letters, digits and underscores, and must not start with a digit "
    "(pattern [A-Za-z_][A-Za-z0-9_]*).";

bool isIdentifier(const std::string& s) {
    if (s.empty() || !(std::isalpha(static_cast<unsigned char>(s[0])) || s[0] == '_')) return false;
    return std::all_of(s.begin(), s.end(), [](unsigned char c) { return std::isalnum(c) != 0 || c == '_'; });
}

std::string upper(std::string s) {
    std::transform(s.begin(), s.end(), s.begin(), [](unsigned char c) { return static_cast<char>(std::toupper(c)); });
    return s;
}

std::string trimmed(const std::string& s) {
    const auto first = s.find_first_not_of(" \t\r\n");
    if (first == std::string::npos) return "";
    return s.substr(first, s.find_last_not_of(" \t\r\n") - first + 1);
}

// Split on `separator` outside parentheses.
std::vector<std::string> splitTopLevel(const std::string& text, char separator) {
    std::vector<std::string> parts;
    std::string current;
    int depth = 0;
    for (char c : text) {
        if (c == '(') ++depth;
        if (c == ')') --depth;
        if (c == separator && depth == 0) {
            parts.push_back(current);
            current.clear();
        } else {
            current += c;
        }
    }
    parts.push_back(current);
    return parts;
}

std::vector<std::string> words(const std::string& text, std::size_t limit) {
    std::vector<std::string> out;
    std::istringstream in(text);
    for (std::string word; out.size() < limit && in >> word;) out.push_back(word);
    return out;
}

// The column definitions of CREATE TABLE, checked so they can only be column definitions:
// no second statement, no comment, balanced parentheses, and each column a name and a known type.
std::string checkedColumns(const std::string& columns) {
    if (trimmed(columns).empty()) throw std::invalid_argument("Column definitions cannot be empty.");
    for (const char* forbidden : {";", "--", "/*", "*/"}) {
        if (columns.find(forbidden) != std::string::npos) {
            throw std::invalid_argument(std::string("Invalid column definitions: contains forbidden token '") +
                                        forbidden + "'");
        }
    }
    if (std::count(columns.begin(), columns.end(), '(') != std::count(columns.begin(), columns.end(), ')')) {
        throw std::invalid_argument("Invalid column definitions: unbalanced parentheses.");
    }
    static const std::set<std::string> types = {"TEXT",     "INTEGER", "REAL",    "NUMERIC",  "BLOB",   "BOOLEAN",
                                                "DATE",     "DATETIME", "TIMESTAMP", "VARCHAR", "CHAR",   "DECIMAL",
                                                "BIGINT",   "SMALLINT", "TINYINT", "FLOAT",    "DOUBLE"};
    static const std::set<std::string> tableLevel = {"CHECK", "PRIMARY", "FOREIGN", "UNIQUE", "CONSTRAINT"};
    std::set<std::string> seen;
    std::size_t count = 0;
    for (const auto& raw : splitTopLevel(columns, ',')) {
        const std::string part = trimmed(raw);
        if (part.empty()) continue;
        if (++count > 64) throw std::invalid_argument("Too many columns (max 64).");
        const std::vector<std::string> tokens = words(part, 2);
        // CHECK(...) and the like are table constraints, not columns.
        if (tableLevel.count(upper(tokens[0].substr(0, tokens[0].find('('))))) continue;
        if (tokens.size() < 2) {
            throw std::invalid_argument("Invalid column definition '" + part +
                                        "': expected '<name> <TYPE> [constraints...]'.");
        }
        if (!isIdentifier(tokens[0])) {
            throw std::invalid_argument("Invalid column name '" + tokens[0] + "': must match [A-Za-z_][A-Za-z0-9_]*");
        }
        std::string lowered = tokens[0];
        std::transform(lowered.begin(), lowered.end(), lowered.begin(),
                       [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
        if (!seen.insert(lowered).second) throw std::invalid_argument("Duplicate column name: '" + tokens[0] + "'");
        const std::string root = upper(tokens[1].substr(0, tokens[1].find('(')));
        if (!types.count(root)) {
            throw std::invalid_argument("Invalid column type '" + tokens[1] +
                                        "'. Use TEXT, INTEGER, REAL, NUMERIC, BLOB, BOOLEAN, DATE, DATETIME, "
                                        "TIMESTAMP, VARCHAR, CHAR, DECIMAL, BIGINT, SMALLINT, TINYINT, FLOAT or DOUBLE.");
        }
    }
    if (count == 0) throw std::invalid_argument("Column definitions cannot be empty.");
    return trimmed(columns);
}

// "name TYPE" pairs as SQLite reports them, for comparing a request with an existing table.
std::vector<std::pair<std::string, std::string>> columnsOf(Database& db, const std::string& fullName) {
    std::vector<std::pair<std::string, std::string>> out;
    Statement info = db.prepare("PRAGMA table_info(" + fullName + ")");
    while (info.step()) out.push_back({info.columnText(1), upper(info.columnText(2))});
    return out;
}

std::string cell(const Statement& row, int col) {
    if (row.isNull(col)) return "None";  // as the Python agent prints a NULL
    switch (row.columnType(col)) {
        case ColumnType::Integer:
            return std::to_string(row.columnInt64(col));
        case ColumnType::Float: {
            char text[64];
            std::snprintf(text, sizeof text, "%.15g", row.columnDouble(col));
            return text;
        }
        case ColumnType::BlobValue:
            return "<" + std::to_string(row.columnBlob(col).size()) + " bytes>";
        default:
            return row.columnText(col);
    }
}

std::string padded(std::string text, std::size_t width) {
    if (text.size() > 40) text.resize(40);
    if (text.size() < width) text.append(width - text.size(), ' ');
    return text;
}

} // namespace

std::string Scratchpad::defaultPath() {
    const std::string home = gaiaHome();
    if (home.empty()) {
        throw std::runtime_error("Can't place the scratchpad: neither GAIA_HOME nor the home folder is set");
    }
    return (fs::u8path(home) / "scratchpad.db").u8string();
}

Scratchpad::Scratchpad(const std::string& path, std::function<bool()> stopped)
    : path_(path), db_(path), stopped_(std::move(stopped)) {}

std::string Scratchpad::checkedName(const std::string& name) const {
    if (name.size() > kMaxNameLength) {
        throw std::invalid_argument("Table name is " + std::to_string(name.size()) + " characters; the limit is " +
                                    std::to_string(kMaxNameLength) + ". Choose a shorter name.");
    }
    if (!isIdentifier(name)) throw std::invalid_argument("Invalid table name '" + name + "'. " + kNameRule);
    return name;
}

bool Scratchpad::tableExists(const std::string& fullName) {
    Statement found = db_.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?");
    found.bind(1, fullName);
    return found.step();
}

std::int64_t Scratchpad::rowCount(const std::string& fullName) {
    Statement count = db_.prepare("SELECT COUNT(*) FROM " + fullName);
    return count.step() ? count.columnInt64(0) : 0;
}

std::string Scratchpad::createTable(const std::string& name, const std::string& columns) {
    const std::string safe = checkedName(name);
    const std::string full = kPrefix + safe;
    const std::string safeColumns = checkedColumns(columns);

    if (tableExists(full)) {
        // An existing table keeps its columns: compare what was asked for with what is there.
        Database probe = Database::inMemory();
        probe.execute("CREATE TABLE asked (" + safeColumns + ")");
        const auto existing = columnsOf(db_, full);
        if (columnsOf(probe, "asked") != existing) {
            std::string actual;
            for (const auto& [column, type] : existing) actual += (actual.empty() ? "" : ", ") + column + " " + type;
            throw std::invalid_argument("Table '" + safe + "' already exists with different columns (" + actual +
                                        "). Use the existing columns, or drop_table first to change the schema.");
        }
        // Tables outlive the chat that made them; rows added now land on top of the old ones.
        const std::int64_t held = rowCount(full);
        return "Table '" + safe + "' already exists with columns: " + columns + "." +
               (held ? " It already holds " + std::to_string(held) +
                           " row(s) from earlier work: rows you insert are added to them. Call drop_table first to "
                           "start empty."
                     : "");
    }
    Statement tables = db_.prepare("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name LIKE 'scratch\\_%' ESCAPE '\\'");
    if (tables.step() && tables.columnInt64(0) >= kMaxTables) {
        throw std::invalid_argument("Table limit reached (" + std::to_string(kMaxTables) +
                                    "). Drop unused tables before creating new ones.");
    }
    db_.execute("CREATE TABLE " + full + " (" + safeColumns + ")");
    return "Table '" + safe + "' created with columns: " + columns;
}

std::string Scratchpad::insertRows(const std::string& table, const json& rows) {
    const std::string safe = checkedName(table);
    const std::string full = kPrefix + safe;
    if (!tableExists(full)) {
        throw std::invalid_argument("Table '" + safe + "' does not exist. Create it first with create_table.");
    }
    if (!rows.is_array()) throw std::invalid_argument("Data must be a JSON array of objects.");
    if (rows.empty()) throw std::invalid_argument("Data array is empty.");
    if (rows.size() > kMaxInsertRowsPerCall) {
        throw std::invalid_argument("Too many rows in one insert (" + std::to_string(rows.size()) +
                                    "). Max per call: " + std::to_string(kMaxInsertRowsPerCall) +
                                    ". Split into batches.");
    }
    for (std::size_t i = 0; i < rows.size(); ++i) {
        if (!rows[i].is_object()) {
            throw std::invalid_argument("Item " + std::to_string(i) +
                                        " is not a JSON object. Each item must be an object with column names as keys.");
        }
        if (rows[i].empty()) throw std::invalid_argument("Row " + std::to_string(i) + " has no columns.");
        for (const auto& item : rows[i].items()) {
            if (!isIdentifier(item.key())) {
                throw std::invalid_argument("Row " + std::to_string(i) + " has invalid column name '" + item.key() +
                                            "': must match [A-Za-z_][A-Za-z0-9_]*");
            }
        }
    }
    const std::int64_t held = rowCount(full);
    if (held + static_cast<std::int64_t>(rows.size()) > kMaxRowsPerTable) {
        throw std::invalid_argument("Row limit would be exceeded. Current: " + std::to_string(held) + ", Adding: " +
                                    std::to_string(rows.size()) + ", Max: " + std::to_string(kMaxRowsPerTable));
    }
    std::int64_t pages = 0, pageSize = 0;
    {
        Statement count = db_.prepare("PRAGMA page_count");
        if (count.step()) pages = count.columnInt64(0);
        Statement size = db_.prepare("PRAGMA page_size");
        if (size.step()) pageSize = size.columnInt64(0);
    }
    if (pages * pageSize >= kMaxTotalBytes) {
        char mb[32];
        std::snprintf(mb, sizeof mb, "%.1f", static_cast<double>(pages * pageSize) / (1024.0 * 1024.0));
        throw std::invalid_argument(std::string("Scratchpad size limit reached (") + mb + " MB / " +
                                    std::to_string(kMaxTotalBytes / (1024 * 1024)) +
                                    " MB). Drop unused tables before inserting more rows.");
    }

    try {
        Transaction txn(db_);
        for (const auto& row : rows) {
            std::string names, marks;
            for (const auto& item : row.items()) {
                names += (names.empty() ? "" : ", ") + item.key();
                marks += marks.empty() ? "?" : ", ?";
            }
            Statement insert = db_.prepare("INSERT INTO " + full + " (" + names + ") VALUES (" + marks + ")");
            int index = 1;
            for (const auto& item : row.items()) {
                const json& value = item.value();
                if (value.is_null()) insert.bindNull(index);
                else if (value.is_boolean()) insert.bindBool(index, value.get<bool>());
                else if (value.is_number_integer() || value.is_number_unsigned()) insert.bindInt64(index, value.get<std::int64_t>());
                else if (value.is_number_float()) insert.bindDouble(index, value.get<double>());
                else if (value.is_string()) insert.bindText(index, value.get<std::string>());
                else insert.bindText(index, value.dump());  // a list or object is stored as its JSON text
                ++index;
            }
            insert.execute();
        }
        txn.commit();
    } catch (const DatabaseError& e) {
        // Nothing of this batch was kept.
        throw std::invalid_argument(std::string("No rows were inserted: ") + e.what());
    }
    return "Inserted " + std::to_string(rows.size()) + " row(s) into '" + safe + "'; it now holds " +
           std::to_string(rowCount(full)) + " row(s).";
}

std::string Scratchpad::query(const std::string& sql) {
    const std::string statement = trimmed(sql);
    const std::string head = upper(statement.substr(0, 6));
    if (head != "SELECT" && upper(statement.substr(0, 4)) != "WITH") {
        throw std::invalid_argument("Only SELECT queries are allowed via query_data. Use insert_data for inserts or "
                                    "drop_table for deletions.");
    }
    // SQLite compiles the first statement and ignores the rest; a second one must not pass unseen.
    char quote = 0;
    for (std::size_t i = 0; i < statement.size(); ++i) {
        const char c = statement[i];
        if (quote) {
            if (c == quote) quote = 0;
        } else if (c == '\'' || c == '"') {
            quote = c;
        } else if (c == ';' && statement.find_first_not_of(" \t\r\n;", i) != std::string::npos) {
            throw std::invalid_argument("query_data runs one SELECT at a time: remove everything after the first ';'.");
        }
    }
    // A connection of its own that cannot write, with everything but a read refused by SQLite itself.
    Database::Options options;
    options.readOnly = true;
    Database reader(path_, options);
    reader.allowReadsOnly();
    // An endless recursion would otherwise run until the process is killed.
    reader.interruptAfter(kQueryTimeLimit, stopped_);
    std::vector<std::string> columns;
    std::vector<std::vector<std::string>> rows;
    std::size_t total = 0;
    try {
        Statement select = reader.prepare(statement);
        for (int i = 0; i < select.columnCount(); ++i) columns.push_back(select.columnName(i));
        while (select.step()) {
            if (++total > kMaxQueryRows) continue;  // counted, not kept
            std::vector<std::string> row;
            for (int i = 0; i < select.columnCount(); ++i) row.push_back(cell(select, i));
            rows.push_back(std::move(row));
        }
    } catch (const DatabaseError& e) {
        const std::string why = e.what();
        if (why.find("interrupted") != std::string::npos) {
            throw std::invalid_argument("The query was stopped: it was still running after " +
                                        std::to_string(kQueryTimeLimit.count() / 1000) +
                                        " seconds, or the turn was stopped. A recursive query needs a condition "
                                        "that ends it; add LIMIT, or filter and aggregate.");
        }
        if (why.find("not authorized") != std::string::npos || why.find("readonly") != std::string::npos) {
            throw std::invalid_argument("That query does more than read: query_data runs SELECT statements only. (" +
                                        why + ")");
        }
        throw std::invalid_argument("The query failed: " + why +
                                    " Table names take a 'scratch_' prefix: a table created as 'sales' is queried "
                                    "as 'scratch_sales'.");
    }
    if (total == 0) return "Query returned no results.";

    std::vector<std::size_t> widths;
    for (const auto& column : columns) widths.push_back(column.size());
    for (std::size_t r = 0; r < rows.size() && r < 100; ++r) {
        for (std::size_t c = 0; c < columns.size(); ++c) {
            widths[c] = std::max(widths[c], std::min<std::size_t>(rows[r][c].size(), 40));
        }
    }
    std::string out;
    for (std::size_t c = 0; c < columns.size(); ++c) out += (c ? " | " : "") + padded(columns[c], widths[c]);
    out += "\n";
    for (std::size_t c = 0; c < columns.size(); ++c) out += (c ? "-+-" : "") + std::string(widths[c], '-');
    for (const auto& row : rows) {
        out += "\n";
        for (std::size_t c = 0; c < columns.size(); ++c) out += (c ? " | " : "") + padded(row[c], widths[c]);
    }
    out += "\n\n(" + std::to_string(total) + " row" + (total == 1 ? "" : "s") + " returned";
    if (total > rows.size()) {
        out += "; the first " + std::to_string(rows.size()) + " are shown. Add LIMIT, or aggregate, to see less at once";
    }
    return out + ")";
}

std::string Scratchpad::listTables() {
    std::vector<std::string> names;
    Statement tables = db_.prepare("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'scratch\\_%' ESCAPE '\\' ORDER BY name");
    while (tables.step()) names.push_back(tables.columnText(0));
    if (names.empty()) return "No scratchpad tables exist yet. Use create_table to create one.";
    std::string out = "Scratchpad Tables:\n";
    for (const auto& full : names) {
        std::string columns;
        for (const auto& [column, type] : columnsOf(db_, full)) {
            columns += (columns.empty() ? "" : ", ") + column + " (" + type + ")";
        }
        out += "\n  " + full.substr(std::string(kPrefix).size()) + " (" + std::to_string(rowCount(full)) + " rows)\n" +
               "    Columns: " + columns + "\n";
    }
    return out;
}

std::string Scratchpad::dropTable(const std::string& name) {
    const std::string safe = checkedName(name);
    const std::string full = kPrefix + safe;
    if (!tableExists(full)) return "Table '" + safe + "' does not exist.";
    db_.execute("DROP TABLE IF EXISTS " + full);
    return "Table '" + safe + "' dropped.";
}

namespace {
// The database, opened by the first tool call that needs it.
struct LazyScratchpad {
    std::string path;
    std::function<bool()> stopped;
    std::mutex mutex;
    std::unique_ptr<Scratchpad> opened;

    Scratchpad* operator->() {
        std::lock_guard<std::mutex> lock(mutex);
        if (!opened) {
            const std::string file = path.empty() ? Scratchpad::defaultPath() : path;
            try {
                opened = std::make_unique<Scratchpad>(file, stopped);
            } catch (const std::exception& e) {
                throw std::runtime_error("The scratchpad database at " + file + " could not be opened: " + e.what() +
                                         ". Move that file aside to start a new one.");
            }
        }
        return opened.get();
    }
};
} // namespace

void registerScratchpadTools(ToolRegistry& registry, const std::string& path, std::function<bool()> stopped) {
    auto scratchpad = std::make_shared<LazyScratchpad>();
    scratchpad->path = path;
    scratchpad->stopped = std::move(stopped);
    const auto text = [](const json& args, const char* name) {
        return args.contains(name) && args[name].is_string() ? args[name].get<std::string>() : std::string();
    };
    // Run one scratchpad call: its text on success, the refusal's own words as the error.
    const auto run = [](const std::function<std::string()>& call) -> json {
        try {
            return json{{"status", "success"}, {"result", call()}};
        } catch (const std::exception& e) {
            return json{{"status", "error"}, {"error", e.what()}};
        }
    };

    ToolInfo create;
    create.name = "create_table";
    create.description =
        "Create a table in the scratchpad database for data you extract. Set the table up before processing "
        "documents into it, then fill it with insert_data. Tables outlive the chat that made them.";
    create.parameters = {
        {"table_name", ToolParamType::STRING, true,
         "Letters, digits and underscores, not starting with a digit (e.g. \"sales_2025\")"},
        {"columns", ToolParamType::STRING, true,
         "SQLite column definitions, e.g. \"date TEXT, description TEXT, amount REAL, source_file TEXT\""},
    };
    create.policy = ToolPolicy::ALLOW;
    create.callback = [scratchpad, text, run](const json& args) {
        return run([&] { return (*scratchpad)->createTable(text(args, "table_name"), text(args, "columns")); });
    };
    registry.registerTool(std::move(create));

    ToolInfo insert;
    insert.name = "insert_data";
    insert.description = "Insert rows into a scratchpad table. Use after extracting structured data from a document.";
    insert.parameters = {
        {"table_name", ToolParamType::STRING, true, "Name of the scratchpad table to insert into"},
        {"data", ToolParamType::STRING, true,
         "JSON array of row objects keyed by column name, e.g. '[{\"date\": \"2026-01-05\", \"amount\": 15.99}]'"},
    };
    insert.policy = ToolPolicy::ALLOW;
    // Most models send `data` as the JSON text the schema asks for; some send the array itself.
    const std::vector<ToolParameter> insertParams = insert.parameters;
    insert.validateArgs = [insertParams](const std::string&, const json& args) -> json {
        json checked = args;
        if (checked.is_object() && checked.contains("data") && checked["data"].is_array()) {
            checked["data"] = checked["data"].dump();
        }
        const std::string wrong = ToolRegistry::validateArgsAgainstSchema(insertParams, checked);
        if (!wrong.empty()) throw std::invalid_argument(wrong);
        return checked;
    };
    insert.callback = [scratchpad, text, run](const json& args) {
        return run([&]() -> std::string {
            json rows = args.contains("data") ? args["data"] : json();
            if (rows.is_string()) {
                const std::string raw = rows.get<std::string>();
                if (raw.size() > Scratchpad::kMaxInsertJsonBytes) {
                    throw std::invalid_argument("JSON payload too large. Max: " +
                                                std::to_string(Scratchpad::kMaxInsertJsonBytes / (1024 * 1024)) +
                                                " MB. Split the insert into smaller batches.");
                }
                rows = json::parse(raw, nullptr, false);
                if (rows.is_discarded()) throw std::invalid_argument("Invalid JSON data: `data` must be a JSON array of row objects.");
            }
            return (*scratchpad)->insertRows(text(args, "table_name"), rows);
        });
    };
    registry.registerTool(std::move(insert));

    ToolInfo query;
    query.name = "query_data";
    query.description =
        "Run a SQL SELECT against the scratchpad database. Full SQLite: aggregates, GROUP BY, JOINs, subqueries. "
        "Table names take a 'scratch_' prefix: a table created as 'transactions' is queried as "
        "'scratch_transactions'.";
    query.parameters = {
        {"sql", ToolParamType::STRING, true,
         "SELECT query, e.g. \"SELECT category, SUM(amount) AS total FROM scratch_transactions GROUP BY category\""},
    };
    query.policy = ToolPolicy::ALLOW;
    query.callback = [scratchpad, text, run](const json& args) {
        return run([&] { return (*scratchpad)->query(text(args, "sql")); });
    };
    registry.registerTool(std::move(query));

    ToolInfo list;
    list.name = "list_tables";
    list.description = "List every scratchpad table with its columns and row count: what has been accumulated so far.";
    list.policy = ToolPolicy::ALLOW;
    list.callback = [scratchpad, run](const json&) { return run([&] { return (*scratchpad)->listTables(); }); };
    registry.registerTool(std::move(list));

    ToolInfo drop;
    drop.name = "drop_table";
    drop.description = "Remove a scratchpad table when its analysis is done. The data is permanently deleted.";
    drop.parameters = {{"table_name", ToolParamType::STRING, true, "Name of the scratchpad table to drop"}};
    drop.policy = ToolPolicy::ALLOW;
    drop.callback = [scratchpad, text, run](const json& args) {
        return run([&] { return (*scratchpad)->dropTable(text(args, "table_name")); });
    };
    registry.registerTool(std::move(drop));
}

} // namespace gaia
