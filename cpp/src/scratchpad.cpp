// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/scratchpad.h"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <filesystem>
#include <functional>
#include <map>
#include <set>
#include <thread>
#include <utility>

#include "gaia/security.h"
#include "text_util.h"

namespace gaia {

namespace {

namespace fs = std::filesystem;

const char* const kNameRule =
    "Table names may use only letters, digits and underscores, and must not start with a digit.";

bool isIdentifier(const std::string& s) {
    if (s.empty() || (s[0] >= '0' && s[0] <= '9')) return false;
    return std::all_of(s.begin(), s.end(), [](unsigned char c) {
        return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_';
    });
}

std::string upperAscii(std::string s) {
    for (char& c : s) {
        if (c >= 'a' && c <= 'z') c = static_cast<char>(c - 'a' + 'A');
    }
    return s;
}

// A name close to `name` that would pass, for the refusal.
std::string suggestedName(const std::string& name) {
    std::string clean;
    for (unsigned char c : name) clean += std::isalnum(c) && c < 0x80 ? static_cast<char>(c) : '_';
    if (!clean.empty() && clean[0] >= '0' && clean[0] <= '9') clean = "t_" + clean;
    return clean.substr(0, Scratchpad::kMaxNameLength);
}

// Split on `sep` outside parentheses.
std::vector<std::string> splitTopLevel(const std::string& text, char sep) {
    std::vector<std::string> parts;
    std::string current;
    int depth = 0;
    for (char c : text) {
        if (c == '(') ++depth;
        if (c == ')') --depth;
        if (c == sep && depth == 0) {
            parts.push_back(current);
            current.clear();
        } else {
            current += c;
        }
    }
    parts.push_back(current);
    return parts;
}

std::vector<std::string> words(const std::string& text, size_t limit) {
    std::vector<std::string> out;
    size_t i = 0;
    while (i < text.size() && out.size() < limit) {
        while (i < text.size() && std::isspace(static_cast<unsigned char>(text[i]))) ++i;
        if (i >= text.size()) break;
        if (out.size() + 1 == limit) {
            out.push_back(text.substr(i));
            break;
        }
        size_t j = i;
        while (j < text.size() && !std::isspace(static_cast<unsigned char>(text[j]))) ++j;
        out.push_back(text.substr(i, j - i));
        i = j;
    }
    return out;
}

const std::set<std::string>& sqlTypes() {
    static const std::set<std::string> kTypes = {
        "TEXT",    "INTEGER", "REAL",    "NUMERIC", "BLOB",   "BOOLEAN",  "DATE",    "DATETIME", "TIMESTAMP",
        "VARCHAR", "CHAR",    "DECIMAL", "BIGINT",  "SMALLINT", "TINYINT", "FLOAT",  "DOUBLE"};
    return kTypes;
}

// SQL with every quoted run emptied, so a keyword inside a string or a quoted name is not seen.
std::string withoutQuoted(const std::string& sql) {
    std::string out;
    for (size_t i = 0; i < sql.size(); ++i) {
        const char q = sql[i];
        if (q != '\'' && q != '"') {
            out += q;
            continue;
        }
        size_t j = i + 1;
        while (j < sql.size()) {
            if (sql[j] == q) {
                if (j + 1 < sql.size() && sql[j + 1] == q) {
                    j += 2;
                    continue;
                }
                break;
            }
            ++j;
        }
        out += "''";
        i = j;
    }
    return out;
}

// The model reads this, so it gets SQLite's own words without the file path, statement or result code.
std::string firstLine(const std::string& what) {
    std::string line = what.substr(0, what.find('\n'));
    for (const char* lead : {"cannot prepare statement: ", "statement failed: ", "cannot execute SQL: "}) {
        if (line.rfind(lead, 0) == 0) line.erase(0, std::string(lead).size());
    }
    const size_t code = line.rfind(" [code=");
    if (code != std::string::npos && !line.empty() && line.back() == ']') line.erase(code);
    return line;
}

// One column of PRAGMA table_info, in the form two declarations are compared by.
struct ColumnShape {
    std::string name, type, defaultValue;
    bool notNull = false;
    int primaryKey = 0;
    bool operator==(const ColumnShape& o) const {
        return name == o.name && type == o.type && defaultValue == o.defaultValue && notNull == o.notNull &&
               primaryKey == o.primaryKey;
    }
};

std::vector<ColumnShape> shapeOf(Database& db, const std::string& table, std::string* shown = nullptr) {
    std::vector<ColumnShape> out;
    auto stmt = db.prepare("PRAGMA table_info(" + table + ")");
    while (stmt.step()) {
        ColumnShape c;
        c.name = stmt.columnText(1);
        const std::string declared = stmt.columnText(2);
        // Types that differ only by case or spacing are the same type.
        for (unsigned char ch : declared) {
            if (!std::isspace(ch)) c.type += static_cast<char>(ch);
        }
        c.type = upperAscii(c.type);
        c.notNull = stmt.columnInt(3) != 0;
        c.defaultValue = stmt.isNull(4) ? std::string("\x01null") : stmt.columnText(4);
        c.primaryKey = stmt.columnInt(5);
        if (shown) *shown += (shown->empty() ? "" : ", ") + detail::trim(c.name + " " + declared);
        out.push_back(std::move(c));
    }
    return out;
}

long long pragmaInt(Database& db, const char* name) {
    auto stmt = db.prepare(std::string("PRAGMA ") + name);
    return stmt.step() ? stmt.columnInt64(0) : 0;
}

std::string megabytes(long long bytes) {
    char buf[32];
    std::snprintf(buf, sizeof buf, "%.1f", static_cast<double>(bytes) / (1024.0 * 1024.0));
    return buf;
}

void bindJson(Statement& stmt, int index, const json& value, size_t row, const std::string& column) {
    if (value.is_null()) {
        stmt.bindNull(index);
    } else if (value.is_boolean()) {
        stmt.bindBool(index, value.get<bool>());
    } else if (value.is_number_integer()) {
        stmt.bindInt64(index, value.get<std::int64_t>());
    } else if (value.is_number()) {
        stmt.bindDouble(index, value.get<double>());
    } else if (value.is_string()) {
        stmt.bindText(index, value.get<std::string>());
    } else {
        throw ScratchpadRefusal("Row " + std::to_string(row) + " column '" + column +
                                "' holds a list or an object. A cell holds text, a number, true/false or null.");
    }
}

json cell(Statement& stmt, int col) {
    switch (stmt.columnType(col)) {
        case ColumnType::Null: return nullptr;
        case ColumnType::Integer: return stmt.columnInt64(col);
        case ColumnType::Float: return stmt.columnDouble(col);
        case ColumnType::BlobValue: return "<" + std::to_string(stmt.columnBlob(col).size()) + " bytes>";
        case ColumnType::Text: break;
    }
    return stmt.columnText(col);
}

// Interrupts `db` when the time is up, unless stopped first.
class Watchdog {
public:
    Watchdog(Database& db, int timeoutMs)
        : thread_([this, &db, timeoutMs] {
              std::unique_lock<std::mutex> lock(m_);
              if (!cv_.wait_for(lock, std::chrono::milliseconds(timeoutMs), [this] { return done_; })) {
                  fired_ = true;
                  db.interrupt();
              }
          }) {}
    ~Watchdog() {
        {
            std::lock_guard<std::mutex> lock(m_);
            done_ = true;
        }
        cv_.notify_all();
        thread_.join();
    }
    bool fired() {
        std::lock_guard<std::mutex> lock(m_);
        return fired_;
    }

private:
    std::mutex m_;
    std::condition_variable cv_;
    bool done_ = false;
    bool fired_ = false;
    std::thread thread_;
};

}  // namespace

Scratchpad::Scratchpad(std::string dbPath) : path_(std::move(dbPath)) {}

std::string Scratchpad::defaultPath() {
    const std::string home = gaiaHome();
    if (home.empty()) {
        throw std::runtime_error(
            "The scratchpad has nowhere to keep its tables: neither GAIA_HOME nor the home folder is set.");
    }
    return (fs::u8path(home) / "scratchpad.db").u8string();
}

Database& Scratchpad::db() {
    if (db_) return *db_;
    if (path_.empty()) path_ = defaultPath();
    const auto open = [this] {
        auto db = std::make_unique<Database>(path_);
        auto check = db->prepare("PRAGMA quick_check");
        if (!check.step() || check.columnText(0) != "ok") {
            throw DatabaseError("the scratchpad file failed its consistency check", 11, path_, "PRAGMA quick_check");
        }
        return db;
    };
    try {
        db_ = open();
    } catch (const DatabaseError& e) {
        // A locked or unreadable file is not damage: leave it alone and say what happened.
        if (!e.damagedFile()) throw;
        const std::string aside = path_ + ".damaged";
        std::error_code ec;
        fs::remove(fs::u8path(aside), ec);
        ec.clear();
        fs::rename(fs::u8path(path_), fs::u8path(aside), ec);
        if (ec) {
            throw std::runtime_error("The scratchpad file " + path_ + " is damaged and could not be moved aside (" +
                                     ec.message() + "). Close other GAIA windows and try again.");
        }
        for (const char* extra : {"-wal", "-shm"}) fs::remove(fs::u8path(path_ + extra), ec);
        db_ = open();
        notice_ = "The scratchpad file was damaged, so it was set aside as " + aside +
                  " and a new empty one started. Tables from earlier work are gone.";
    }
    return *db_;
}

std::string Scratchpad::takeNotice() {
    std::lock_guard<std::mutex> lock(mutex_);
    std::string out;
    out.swap(notice_);
    return out;
}

void Scratchpad::validateName(const std::string& name) {
    if (name.empty()) throw ScratchpadRefusal(std::string("Table name cannot be empty. ") + kNameRule);
    if (name.size() > kMaxNameLength) {
        throw ScratchpadRefusal("Table name '" + name.substr(0, 20) + "...' is " + std::to_string(name.size()) +
                                " characters; the limit is " + std::to_string(kMaxNameLength) +
                                ". Choose a shorter name.");
    }
    if (!isIdentifier(name)) {
        throw ScratchpadRefusal("Invalid table name '" + name + "'. " + kNameRule + " For example: '" +
                                suggestedName(name) + "'.");
    }
}

std::string Scratchpad::fullName(const std::string& name) {
    validateName(name);
    return std::string(kTablePrefix) + name;
}

std::string Scratchpad::validateColumns(const std::string& columns) {
    const std::string trimmed = detail::trim(columns);
    if (trimmed.empty()) throw ScratchpadRefusal("Column definitions cannot be empty.");
    // With no separator and no comment the text can only ever be part of one CREATE TABLE.
    for (const char* forbidden : {";", "--", "/*", "*/"}) {
        if (trimmed.find(forbidden) != std::string::npos) {
            throw ScratchpadRefusal(std::string("Invalid column definitions: contains forbidden token '") + forbidden +
                                    "'.");
        }
    }
    int depth = 0;
    for (char c : trimmed) {
        if (c == '(') ++depth;
        if (c == ')' && --depth < 0) break;
    }
    if (depth != 0) throw ScratchpadRefusal("Invalid column definitions: unbalanced parentheses.");

    std::vector<std::string> defs;
    for (const auto& part : splitTopLevel(trimmed, ',')) {
        const std::string d = detail::trim(part);
        if (!d.empty()) defs.push_back(d);
    }
    if (defs.empty()) throw ScratchpadRefusal("Column definitions cannot be empty.");
    if (defs.size() > kMaxColumns) {
        throw ScratchpadRefusal("Too many columns (max " + std::to_string(kMaxColumns) + ").");
    }
    std::set<std::string> seen;
    for (const auto& part : defs) {
        const std::vector<std::string> tokens = words(part, 3);
        const std::string first = upperAscii(tokens[0].substr(0, tokens[0].find('(')));
        // A table-level constraint, not a column.
        if (first == "CHECK" || first == "PRIMARY" || first == "FOREIGN" || first == "UNIQUE" || first == "CONSTRAINT") {
            continue;
        }
        if (tokens.size() < 2) {
            throw ScratchpadRefusal("Invalid column definition '" + part + "': expected '<name> <TYPE> [constraints...]'.");
        }
        if (!isIdentifier(tokens[0])) {
            throw ScratchpadRefusal("Invalid column name '" + tokens[0] +
                                    "': use letters, digits and underscores, not starting with a digit.");
        }
        if (!seen.insert(detail::lowerAscii(tokens[0])).second) {
            throw ScratchpadRefusal("Duplicate column name: '" + tokens[0] + "'.");
        }
        const std::string root = upperAscii(tokens[1].substr(0, tokens[1].find('(')));
        if (!sqlTypes().count(root)) {
            std::string allowed;
            for (const auto& t : sqlTypes()) allowed += (allowed.empty() ? "" : ", ") + t;
            throw ScratchpadRefusal("Invalid column type '" + tokens[1] + "'. Allowed types: " + allowed + ".");
        }
    }
    return trimmed;
}

long long Scratchpad::countRows(const std::string& full) {
    auto stmt = db().prepare("SELECT COUNT(*) FROM " + full);
    return stmt.step() ? stmt.columnInt64(0) : 0;
}

long long Scratchpad::sizeBytes() {
    std::lock_guard<std::mutex> lock(mutex_);
    Database& d = db();
    return (pragmaInt(d, "page_count") - pragmaInt(d, "freelist_count")) * pragmaInt(d, "page_size");
}

std::string Scratchpad::createTable(const std::string& name, const std::string& columns) {
    std::lock_guard<std::mutex> lock(mutex_);
    const std::string full = fullName(name);
    const std::string safe = validateColumns(columns);
    Database& d = db();

    if (d.tableExists(full)) {
        // An existing table keeps its columns; a different request is refused, not ignored.
        Database probe = Database::inMemory();
        try {
            probe.execute("CREATE TABLE t (" + safe + ")");
        } catch (const DatabaseError& e) {
            throw ScratchpadRefusal("Invalid column definitions: " + firstLine(e.what()));
        }
        std::string actual;
        if (!(shapeOf(d, full, &actual) == shapeOf(probe, "t"))) {
            throw ScratchpadRefusal("Table '" + name + "' already exists with different columns (" + actual +
                                    "). Use the existing columns, or drop_table first to change the schema.");
        }
        // Tables outlive the chat that made them; rows added on top of old ones inflate every total.
        const long long held = countRows(full);
        std::string note;
        if (held > 0) {
            note = " It already holds " + std::to_string(held) +
                   " row(s) from earlier work: rows you insert are added to them. Call drop_table first to start empty.";
        }
        return "Table '" + name + "' already exists with columns: " + safe + "." + note;
    }

    auto count = d.prepare("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name LIKE 'scratch\\_%' ESCAPE '\\'");
    if (count.step() && count.columnInt64(0) >= kMaxTables) {
        throw ScratchpadRefusal("Table limit reached (" + std::to_string(kMaxTables) +
                                "). Drop unused tables before creating new ones.");
    }
    try {
        d.execute("CREATE TABLE " + full + " (" + safe + ")");
    } catch (const DatabaseError& e) {
        throw ScratchpadRefusal("Invalid column definitions: " + firstLine(e.what()));
    }
    return "Table '" + name + "' created with columns: " + safe;
}

std::vector<std::string> Scratchpad::columns(const std::string& name) {
    std::lock_guard<std::mutex> lock(mutex_);
    const std::string full = fullName(name);
    if (!db().tableExists(full)) {
        throw ScratchpadRefusal("Table '" + name + "' does not exist. Create it first with create_table.");
    }
    std::vector<std::string> out;
    for (const auto& c : shapeOf(db(), full)) out.push_back(c.name);
    return out;
}

long long Scratchpad::rowCount(const std::string& name) {
    std::lock_guard<std::mutex> lock(mutex_);
    const std::string full = fullName(name);
    if (!db().tableExists(full)) {
        throw ScratchpadRefusal("Table '" + name + "' does not exist. Create it first with create_table.");
    }
    return countRows(full);
}

long long Scratchpad::insertRows(const std::string& table, const json& rows) {
    std::lock_guard<std::mutex> lock(mutex_);
    const std::string full = fullName(table);
    Database& d = db();
    if (!d.tableExists(full)) {
        throw ScratchpadRefusal("Table '" + table + "' does not exist. Create it first with create_table.");
    }
    if (!rows.is_array()) throw ScratchpadRefusal("Data must be a JSON array of rows.");
    if (rows.empty()) throw ScratchpadRefusal("Data array is empty.");
    if (rows.size() > kMaxInsertRowsPerCall) {
        throw ScratchpadRefusal("Too many rows in one insert (" + std::to_string(rows.size()) + "). Max per call: " +
                                std::to_string(kMaxInsertRowsPerCall) + ". Split into batches.");
    }
    std::vector<std::string> order;
    for (const auto& c : shapeOf(d, full)) order.push_back(c.name);

    // Each row as (column, value) pairs, checked before anything is written.
    std::vector<std::vector<std::pair<std::string, const json*>>> shaped;
    shaped.reserve(rows.size());
    for (size_t i = 0; i < rows.size(); ++i) {
        const json& item = rows[i];
        std::vector<std::pair<std::string, const json*>> row;
        if (item.is_object()) {
            if (item.empty()) throw ScratchpadRefusal("Row " + std::to_string(i) + " is empty.");
            for (auto it = item.begin(); it != item.end(); ++it) {
                if (!isIdentifier(it.key())) {
                    throw ScratchpadRefusal("Row " + std::to_string(i) + " has invalid column name '" + it.key() +
                                            "': use letters, digits and underscores, not starting with a digit.");
                }
                row.emplace_back(it.key(), &it.value());
            }
        } else if (item.is_array()) {
            if (item.size() != order.size()) {
                std::string expected;
                for (const auto& c : order) expected += (expected.empty() ? "" : ", ") + c;
                throw ScratchpadRefusal(
                    "Item " + std::to_string(i) + " has " + std::to_string(item.size()) + " value(s), but table '" +
                    table + "' has " + std::to_string(order.size()) + " columns: " + expected +
                    ". Array rows need one value per column, in that order; pass null for an INTEGER PRIMARY KEY "
                    "that SQLite should assign.");
            }
            for (size_t k = 0; k < order.size(); ++k) row.emplace_back(order[k], &item[k]);
        } else {
            throw ScratchpadRefusal("Item " + std::to_string(i) +
                                    " is not an object keyed by column name or an array of values in column order.");
        }
        shaped.push_back(std::move(row));
    }

    const long long current = countRows(full);
    if (current + static_cast<long long>(shaped.size()) > kMaxRowsPerTable) {
        throw ScratchpadRefusal("Row limit would be exceeded. Current: " + std::to_string(current) + ", adding: " +
                                std::to_string(shaped.size()) + ", max: " + std::to_string(kMaxRowsPerTable) + ".");
    }
    const long long size = (pragmaInt(d, "page_count") - pragmaInt(d, "freelist_count")) * pragmaInt(d, "page_size");
    if (size >= kMaxTotalBytes) {
        throw ScratchpadRefusal("Scratchpad size limit reached (" + megabytes(size) + " MB / " +
                                std::to_string(kMaxTotalBytes / (1024 * 1024)) +
                                " MB). Drop unused tables before inserting more rows.");
    }

    try {
        Transaction tx(d, Transaction::Behavior::Immediate);
        std::map<std::string, Statement> prepared;  // by column list
        for (size_t i = 0; i < shaped.size(); ++i) {
            std::string cols, marks;
            for (const auto& [name, _] : shaped[i]) {
                cols += (cols.empty() ? "" : ", ") + name;
                marks += marks.empty() ? "?" : ", ?";
            }
            try {
                auto it = prepared.find(cols);
                if (it == prepared.end()) {
                    it = prepared
                             .emplace(cols, d.prepare("INSERT INTO " + full + " (" + cols + ") VALUES (" + marks + ")"))
                             .first;
                }
                Statement& stmt = it->second;
                stmt.reset();
                stmt.clearBindings();
                int index = 1;
                for (const auto& [name, value] : shaped[i]) bindJson(stmt, index++, *value, i, name);
                stmt.execute();
            } catch (const DatabaseError& e) {
                throw ScratchpadRefusal("Row " + std::to_string(i) + " was refused, so nothing was inserted: " +
                                        firstLine(e.what()));
            }
        }
        prepared.clear();
        tx.commit();
    } catch (const DatabaseError& e) {
        throw ScratchpadRefusal("Nothing was inserted: " + firstLine(e.what()));
    }
    return static_cast<long long>(shaped.size());
}

json Scratchpad::query(const std::string& sql, int timeoutMs) {
    std::string normalized = detail::trim(sql);
    while (!normalized.empty() && (normalized.back() == ';' || std::isspace(static_cast<unsigned char>(normalized.back())))) {
        normalized.pop_back();
    }
    const std::string scan = upperAscii(withoutQuoted(normalized));
    if (scan.rfind("SELECT", 0) != 0) {
        throw ScratchpadRefusal(
            "Only SELECT queries run here. Use insert_data to add rows and drop_table to remove a table.");
    }
    if (scan.find(';') != std::string::npos) {
        throw ScratchpadRefusal("Send one SELECT at a time: this query holds a ';' between statements.");
    }
    static const std::set<std::string> kDangerous = {"INSERT", "UPDATE", "DELETE", "DROP",   "ALTER",
                                                     "CREATE", "ATTACH", "DETACH", "PRAGMA", "VACUUM", "REINDEX"};
    std::string word;
    for (size_t i = 0; i <= scan.size(); ++i) {
        const unsigned char c = i < scan.size() ? static_cast<unsigned char>(scan[i]) : ' ';
        if (std::isalnum(c) || c == '_') {
            word += static_cast<char>(c);
            continue;
        }
        if (kDangerous.count(word)) throw ScratchpadRefusal("Query contains disallowed keyword: " + word);
        word.clear();
    }

    {
        // Make sure the file exists (and is healthy) before a read-only connection opens it.
        std::lock_guard<std::mutex> lock(mutex_);
        db();
    }
    Database::Options readOnly;
    readOnly.readOnly = true;
    try {
        Database ro(path_, readOnly);
        json columns = json::array();
        json rows = json::array();
        long long total = 0;
        Watchdog watchdog(ro, timeoutMs);
        try {
            auto stmt = ro.prepare(normalized);
            const int n = stmt.columnCount();
            for (int c = 0; c < n; ++c) columns.push_back(stmt.columnName(c));
            while (stmt.step()) {
                ++total;
                if (rows.size() >= kMaxReturnedRows) continue;
                json row = json::array();
                for (int c = 0; c < n; ++c) row.push_back(cell(stmt, c));
                rows.push_back(std::move(row));
            }
        } catch (const DatabaseError& e) {
            if (e.interrupted() && watchdog.fired()) {
                throw ScratchpadRefusal("The query ran longer than " + std::to_string(timeoutMs / 1000) +
                                        " seconds and was stopped. Narrow it with WHERE or LIMIT, or join on a key.");
            }
            throw;
        }
        json out = {{"columns", std::move(columns)},
                    {"rows", std::move(rows)},
                    {"row_count", total},
                    {"truncated", total > static_cast<long long>(kMaxReturnedRows)}};
        if (out["truncated"].get<bool>()) {
            out["note"] = "Only the first " + std::to_string(kMaxReturnedRows) + " of " + std::to_string(total) +
                          " rows are shown. Add LIMIT and OFFSET, or summarize with GROUP BY.";
        }
        return out;
    } catch (const DatabaseError& e) {
        throw ScratchpadRefusal(firstLine(e.what()) +
                                ". Tables are named with a scratch_ prefix: call list_tables to see them.");
    }
}

json Scratchpad::listTables() {
    std::lock_guard<std::mutex> lock(mutex_);
    Database& d = db();
    std::vector<std::string> names;
    {
        auto stmt = d.prepare(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'scratch\\_%' ESCAPE '\\' ORDER BY name");
        while (stmt.step()) names.push_back(stmt.columnText(0));
    }
    json out = json::array();
    const size_t prefix = std::string(kTablePrefix).size();
    for (const auto& full : names) {
        json cols = json::array();
        auto info = d.prepare("PRAGMA table_info(" + full + ")");
        while (info.step()) cols.push_back({{"name", info.columnText(1)}, {"type", info.columnText(2)}});
        out.push_back({{"name", full.substr(prefix)},
                       {"query_as", full},
                       {"columns", std::move(cols)},
                       {"rows", countRows(full)}});
    }
    return out;
}

std::string Scratchpad::dropTable(const std::string& name) {
    std::lock_guard<std::mutex> lock(mutex_);
    const std::string full = fullName(name);
    Database& d = db();
    if (!d.tableExists(full)) return "Table '" + name + "' does not exist.";
    d.execute("DROP TABLE IF EXISTS " + full);
    return "Table '" + name + "' dropped.";
}

const std::vector<std::string>& Scratchpad::toolNames() {
    static const std::vector<std::string> kNames = {"create_table", "insert_data", "query_data", "list_tables",
                                                    "drop_table"};
    return kNames;
}

void Scratchpad::registerTools(ToolRegistry& registry, std::shared_ptr<Scratchpad> pad) {
    // Every call answers in the same shape; a refusal is the model's to fix, anything else is a fault.
    const auto guarded = [pad](std::function<json(const json&)> body) {
        return [pad, body = std::move(body)](const json& args) -> json {
            try {
                json out = body(args);
                const std::string notice = pad->takeNotice();
                if (!notice.empty()) out["notice"] = notice;
                return out;
            } catch (const ScratchpadRefusal& e) {
                return json{{"error", e.what()}};
            } catch (const std::exception& e) {
                return json{{"error", std::string("The scratchpad could not do that: ") + firstLine(e.what())}};
            }
        };
    };
    const auto text = [](const json& args, const char* key) {
        return args.contains(key) && args[key].is_string() ? args[key].get<std::string>() : std::string();
    };

    ToolInfo create;
    create.name = "create_table";
    create.description =
        "Create a table in the scratchpad database for rows extracted from documents or files. Create it "
        "before filling it with insert_data. Tables stay until dropped, across chats.";
    create.policy = ToolPolicy::ALLOW;
    create.onDemand = true;
    create.parameters = {
        {"table_name", ToolParamType::STRING, true,
         "Letters, digits and underscores, not starting with a digit (e.g. 'sales_2025')"},
        {"columns", ToolParamType::STRING, true,
         "SQLite column definitions, e.g. 'date TEXT, description TEXT, amount REAL, source_file TEXT'"},
    };
    create.callback = guarded([pad, text](const json& args) {
        return json{{"message", pad->createTable(text(args, "table_name"), text(args, "columns"))}};
    });
    registry.registerTool(std::move(create));

    ToolInfo insert;
    insert.name = "insert_data";
    insert.description =
        "Insert rows into a scratchpad table. Either every row goes in or none does. At most 10,000 rows a "
        "call; send more in batches.";
    insert.policy = ToolPolicy::ALLOW;
    insert.onDemand = true;
    insert.parameters = {
        {"table_name", ToolParamType::STRING, true, "The scratchpad table to insert into"},
        {"data", ToolParamType::ARRAY, true,
         "The rows, as a JSON array: objects keyed by column, or value arrays in column order with one value "
         "per column (null for an INTEGER PRIMARY KEY SQLite should assign)"},
    };
    insert.callback = guarded([pad, text](const json& args) {
        const std::string table = text(args, "table_name");
        // The registry has already turned a list sent as JSON text into a list.
        const long long added = pad->insertRows(table, args.contains("data") ? args["data"] : json());
        const long long held = pad->rowCount(table);
        return json{{"message", "Inserted " + std::to_string(added) + " row(s) into '" + table + "'; it now holds " +
                                    std::to_string(held) + " row(s)."},
                    {"inserted", added},
                    {"rows", held}};
    });
    registry.registerTool(std::move(insert));

    ToolInfo query;
    query.name = "query_data";
    query.description =
        "Run one SQL SELECT against the scratchpad database. Full SQLite: aggregates, GROUP BY, JOINs, "
        "subqueries. Table names take a 'scratch_' prefix: a table created as 'transactions' is queried as "
        "'scratch_transactions'. At most 500 rows come back; the total is reported.";
    query.policy = ToolPolicy::ALLOW;
    query.onDemand = true;
    query.parameters = {
        {"sql", ToolParamType::STRING, true,
         "SELECT query, e.g. 'SELECT category, SUM(amount) AS total FROM scratch_transactions GROUP BY category'"},
    };
    query.callback = guarded([pad, text](const json& args) { return pad->query(text(args, "sql")); });
    registry.registerTool(std::move(query));

    ToolInfo list;
    list.name = "list_tables";
    list.description =
        "List the scratchpad tables with their columns and row counts, to see what data earlier steps or "
        "earlier chats left there.";
    list.policy = ToolPolicy::ALLOW;
    list.onDemand = true;
    list.callback = guarded([pad](const json&) {
        json tables = pad->listTables();
        const size_t n = tables.size();
        json out = {{"tables", std::move(tables)}, {"count", n}};
        if (n == 0) out["message"] = "No scratchpad tables exist yet. Use create_table to create one.";
        return out;
    });
    registry.registerTool(std::move(list));

    ToolInfo drop;
    drop.name = "drop_table";
    drop.description = "Remove a scratchpad table and every row in it, when the analysis is finished. This cannot be undone.";
    drop.policy = ToolPolicy::ALLOW;
    drop.onDemand = true;
    drop.parameters = {
        {"table_name", ToolParamType::STRING, true, "The scratchpad table to drop"},
    };
    drop.callback = guarded([pad, text](const json& args) {
        return json{{"message", pad->dropTable(text(args, "table_name"))}};
    });
    registry.registerTool(std::move(drop));
}

}  // namespace gaia
