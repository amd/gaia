// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// analyze_data_file: totals, groups and trends computed from a CSV, TSV or Excel file, so the
// model reports figures the tool counted and never adds up rows itself.

#pragma once

#include <optional>
#include <string>
#include <utility>
#include <vector>

#include "gaia/export.h"
#include "gaia/tool_registry.h"
#include "gaia/types.h"

namespace gaia {

class GAIA_API DataAnalysis {
public:
    /// The largest CSV or TSV file read.
    static constexpr size_t kMaxFileBytes = 64u * 1024u * 1024u;

    /// analyze_data_file, under the Python agent's name and parameters. Reads only; on demand.
    /// The caller confines `file_path` (Workspace::confineRead) where reads are confined.
    static ToolInfo analyzeDataFile();

    struct Request {
        std::string filePath;
        std::string analysisType = "summary";  // summary, spending, trends or full
        std::string columns;                   // comma-separated names to focus on
        std::string groupBy;
        std::string dateRange;
        std::string sheet;
    };
    /// The tool's result: {"status": "success", ...} or {"status": "error", "error": ...}.
    static json analyze(const Request& request);

    /// A table as read: column names and one row of cell text per record.
    struct Table {
        std::vector<std::string> columns;
        std::vector<std::vector<std::string>> rows;
        std::string headerNote;  // set when the first row may be data
    };
    /// Delimited text as a table. The delimiter is found among , tab ; and |, else `fallback`.
    static Table readDelimited(const std::string& text, char fallback);

    /// An inclusive ("YYYY-MM", "YYYY-MM") span for a quarter, year, month, day, or a range of
    /// those joined by " to " or ":". nullopt when the text is none of them.
    static std::optional<std::pair<std::string, std::string>> parseDateRange(const std::string& text);

    /// Where a data cell falls: its inclusive month span, and its day as "YYYY-MM-DD" when it
    /// names one. nullopt when the cell does not read as a date.
    struct CellDate {
        std::string first, last;
        std::string day;
    };
    static std::optional<CellDate> readCellDate(const std::string& cell);

    /// A number as a spreadsheet shows it: thousands commas, $ £ €, (1.50) and -1.50. 0 otherwise.
    static double parseNumber(const std::string& cell);
};

} // namespace gaia
