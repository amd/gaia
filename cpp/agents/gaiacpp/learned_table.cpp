// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "prompt_learning.h"

#include <algorithm>
#include <charconv>
#include <map>
#include <set>
#include <sstream>

namespace gaia {
namespace {

// An intentionally narrow projection for whole-file arithmetic. Files with
// quoting, empty fields, mixed numbers, dates, decimals, totals rows or many
// categories stay on the ordinary file_read path. Never guess a locale or unit.
using Row = std::vector<std::string>;
constexpr size_t kMaxColumns = 8;
constexpr size_t kMaxGroups = 12;

bool label(const std::string& s) {
    return !s.empty() && s.size() <= 40 &&
           s.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-") ==
               std::string::npos;
}

Row fields(std::string s, char delimiter) {
    if (!s.empty() && s.back() == '\r') s.pop_back();
    if (s.empty() || s.back() == delimiter) return {};
    std::istringstream line(s);
    Row row;
    for (std::string value; std::getline(line, value, delimiter);) {
        if (!label(value) || row.size() == kMaxColumns) return {};
        row.push_back(value);
    }
    return row;
}

struct Stats {
    int rows = 0;
    std::map<std::string, std::int64_t> totals;
    std::map<std::string, int> negative;
    void add(const std::vector<int>& values, const std::set<size_t>& numeric, const Row& header) {
        ++rows;
        for (size_t c : numeric) {
            totals[header[c]] += values[c];
            if (values[c] < 0) ++negative[header[c]];
        }
    }
    json report() const {
        json result = {{"rows", rows}, {"sums", totals}};
        if (!negative.empty()) result["negative_counts"] = negative;
        return result;
    }
};

}  // namespace

json PromptCoach::tableSummary(const std::string& data, char delimiter) {
    if (data.empty() || data.size() > 32768 || (delimiter != ',' && delimiter != '\t')) return {};
    std::istringstream input(data);
    std::string line;
    std::getline(input, line);
    const auto header = fields(line, delimiter);
    if (header.size() < 2) return {};
    std::set<std::string> seen;
    for (auto name : header) {
        if (name.front() >= '0' && name.front() <= '9') return {};
        for (auto& c : name)
            if (c >= 'A' && c <= 'Z') c = static_cast<char>(c + 'a' - 'A');
        if (!seen.insert(name).second) return {};
    }

    std::vector<Row> labels;
    std::vector<std::vector<int>> numbers;
    std::set<size_t> numeric;
    std::vector<std::set<std::string>> distinct(header.size());
    while (std::getline(input, line)) {
        auto row = fields(line, delimiter);
        if (row.size() != header.size() || labels.size() >= 4096) return {};
        std::vector<int> values(header.size(), 0);
        for (size_t c = 0; c < row.size(); ++c) {
            const auto& cell = row[c];
            auto& keys = distinct[c];
            if (keys.size() <= kMaxGroups) keys.insert(cell);
            // Never strip leading zeroes from identifiers or accept overflows.
            const bool integer = cell.find_first_not_of("-0123456789") == std::string::npos;
            if (integer) {
                const char* end = cell.data() + cell.size();
                const auto parsed = std::from_chars(cell.data(), end, values[c]);
                if (parsed.ec != std::errc{} || parsed.ptr != end || std::to_string(values[c]) != cell) return {};
                if (labels.empty()) numeric.insert(c);
            } else {
                auto key = cell;
                for (auto& ch : key)
                    if (ch >= 'A' && ch <= 'Z') ch = static_cast<char>(ch + 'a' - 'A');
                if (key == "total" || key == "subtotal" || key == "null" || key == "na") return {};
            }
            if (integer != (numeric.count(c) != 0)) return {};
        }
        labels.push_back(std::move(row));
        numbers.push_back(std::move(values));
    }
    if (numeric.empty() || labels.size() < 2) return {};
    Stats overall;
    std::map<std::string, std::map<std::string, Stats>> by;
    for (size_t i = 0; i < labels.size(); ++i) {
        overall.add(numbers[i], numeric, header);
        for (size_t c = 0; c < header.size(); ++c) {
            if (distinct[c].size() > kMaxGroups || distinct[c].size() < 2) continue;
            by[header[c]][labels[i][c]].add(numbers[i], numeric, header);
        }
    }
    json result = {{"all", overall.report()}, {"by", json::object()}};
    for (const auto& [name, groups] : by)
        for (const auto& [key, stats] : groups) result["by"][name][key] = stats.report();
    // Tighter than the ordinary tool limit. No truncation of a derived table.
    if (result.dump().size() > 3600) return {};
    return result;
}

}  // namespace gaia
