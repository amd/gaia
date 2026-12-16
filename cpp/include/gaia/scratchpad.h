// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The scratchpad: SQLite tables the agent fills with rows it pulled out of documents
// and then queries with SQL. One file per user (scratchpad.db in GAIA's folder), the
// same file and `scratch_` table prefix the Python agent uses, so both see the same tables.

#pragma once

#include <memory>
#include <mutex>
#include <stdexcept>
#include <string>
#include <vector>

#include "gaia/database.h"
#include "gaia/export.h"
#include "gaia/tool_registry.h"
#include "gaia/types.h"

namespace gaia {

/// A request the scratchpad refuses, in words the model can act on.
class GAIA_API ScratchpadRefusal : public std::invalid_argument {
public:
    using std::invalid_argument::invalid_argument;
};

class GAIA_API Scratchpad {
public:
    static constexpr const char* kTablePrefix = "scratch_";
    static constexpr int kMaxTables = 100;
    static constexpr long long kMaxRowsPerTable = 1000000;
    static constexpr long long kMaxTotalBytes = 100LL * 1024 * 1024;
    static constexpr size_t kMaxNameLength = 64;
    static constexpr size_t kMaxColumns = 64;
    static constexpr size_t kMaxInsertRowsPerCall = 10000;
    /// Rows one query hands back; the count of the rest is reported.
    static constexpr size_t kMaxReturnedRows = 500;
    /// A query still running after this long is stopped.
    static constexpr int kQueryTimeoutMs = 20000;

    /// The file is opened on first use, so building an agent touches nothing.
    explicit Scratchpad(std::string dbPath);

    /// scratchpad.db in GAIA's folder. Throws std::runtime_error when that folder is unknown.
    static std::string defaultPath();

    /// Creates `name` (stored as scratch_<name>). An existing table with the same columns is
    /// kept, and the message says how many rows it already holds. Throws ScratchpadRefusal.
    std::string createTable(const std::string& name, const std::string& columns);

    /// Adds rows: objects keyed by column, or arrays in the table's column order.
    /// All or none. Returns how many were added. Throws ScratchpadRefusal.
    long long insertRows(const std::string& table, const json& rows);

    /// Runs one SELECT on a read-only connection.
    /// Returns {"columns": [...], "rows": [[...]], "row_count": n, "truncated": bool}.
    json query(const std::string& sql, int timeoutMs = kQueryTimeoutMs);

    /// [{"name", "columns": [{"name","type"}], "rows"}], names without the prefix.
    json listTables();

    std::string dropTable(const std::string& name);
    long long rowCount(const std::string& name);
    std::vector<std::string> columns(const std::string& name);

    /// Bytes the tables hold; pages freed by a dropped table are not counted.
    long long sizeBytes();

    /// Set once when a damaged file was moved aside and a new one started; cleared by the call.
    std::string takeNotice();

    /// create_table, insert_data, query_data, list_tables and drop_table, all on demand.
    static void registerTools(ToolRegistry& registry, std::shared_ptr<Scratchpad> pad);
    static const std::vector<std::string>& toolNames();

    /// The column list checked for create_table. Throws ScratchpadRefusal.
    static std::string validateColumns(const std::string& columns);
    /// Throws ScratchpadRefusal naming the rule and a name that would pass.
    static void validateName(const std::string& name);

private:
    Database& db();
    std::string fullName(const std::string& name);
    long long countRows(const std::string& fullName);

    std::string path_;
    std::unique_ptr<Database> db_;
    std::string notice_;
    std::mutex mutex_;
};

} // namespace gaia
