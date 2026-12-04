// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The scratchpad: SQL tables the agent fills from documents and then queries,
// so totals come from a database and not from the model's arithmetic. The
// same five tools, limits and messages as the Python agent's, on the same
// file (<GAIA home>/scratchpad.db), so a table made by one agent is there for
// the other.

#pragma once

#include <chrono>
#include <functional>
#include <memory>
#include <string>
#include <vector>

#include "gaia/database.h"
#include "gaia/tool_registry.h"

namespace gaia {

class Scratchpad {
public:
    static constexpr int kMaxTables = 100;
    static constexpr std::int64_t kMaxRowsPerTable = 1'000'000;
    static constexpr std::int64_t kMaxTotalBytes = 100 * 1024 * 1024;
    static constexpr std::size_t kMaxNameLength = 64;
    static constexpr std::size_t kMaxInsertRowsPerCall = 10'000;
    static constexpr std::size_t kMaxInsertJsonBytes = 10 * 1024 * 1024;
    static constexpr std::size_t kMaxQueryRows = 1000;
    static constexpr std::chrono::milliseconds kQueryTimeLimit{30000};

    /// <GAIA home>/scratchpad.db. Throws std::runtime_error when no home is set.
    static std::string defaultPath();

    /// Opens (or creates) the database. Throws DatabaseError when it can't. A query ends early,
    /// as an error, once `stopped` returns true (the user stopped the turn).
    explicit Scratchpad(const std::string& path, std::function<bool()> stopped = {});

    /// Every method returns the text the tool hands the model, and throws
    /// std::invalid_argument, worded for the model, when the request is refused.
    std::string createTable(const std::string& name, const std::string& columns);
    std::string insertRows(const std::string& table, const json& rows);
    std::string query(const std::string& sql);
    std::string listTables();
    std::string dropTable(const std::string& name);

private:
    std::string checkedName(const std::string& name) const;
    bool tableExists(const std::string& fullName);
    std::int64_t rowCount(const std::string& fullName);

    std::string path_;
    Database db_;
    std::function<bool()> stopped_;
};

/// create_table, insert_data, query_data, list_tables and drop_table, on the
/// database at `path` ("" = defaultPath()). It is opened on the first call, so
/// a file that can't be opened is that call's error, naming the file.
/// A running query ends once `stopped` returns true.
void registerScratchpadTools(ToolRegistry& registry, const std::string& path = "", std::function<bool()> stopped = {});

} // namespace gaia
