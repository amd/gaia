// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "prompt_learning.h"

#include <algorithm>
#include <charconv>
#include <map>
#include <regex>
#include <set>
#include <sstream>

#include "text_util.h"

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
    // Don't hide categories when the aggregate cannot represent them.
    // A single category is meaningful too (including its actual name).
    for (size_t c = 0; c < header.size(); ++c) {
        if (numeric.count(c)) continue;
        if (distinct[c].size() > kMaxGroups) return {};
        std::set<std::string> folded;
        for (const auto& key : distinct[c])
            if (!folded.insert(detail::lowerAscii(key)).second) return {};
    }
    Stats overall;
    std::map<std::string, std::map<std::string, Stats>> by;
    for (size_t i = 0; i < labels.size(); ++i) {
        overall.add(numbers[i], numeric, header);
        for (size_t c = 0; c < header.size(); ++c) {
            if (distinct[c].size() > kMaxGroups) continue;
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

// Share column names across groups on long results. Preserve every
// count and sum, including implicit zeroes for groups without negatives.
json PromptCoach::compactTotals(const json& summary) {
    if (summary.empty()) return {};
    const auto& all = summary.at("all");
    json columns = json::array({"rows"});
    std::vector<std::pair<std::string, std::string>> fields;
    for (const auto* kind : {"sums", "negative_counts"}) {
        if (!all.contains(kind)) continue;
        for (const auto& entry : all.at(kind).items()) {
            fields.emplace_back(kind, entry.key());
            columns.push_back((fields.back().first == "sums" ? "sum " : "negative count ") + entry.key());
        }
    }
    const auto pack = [&](const json& stats) {
        json values = json::array({stats.at("rows")});
        for (const auto& [kind, key] : fields) {
            if (kind == "sums") values.push_back(stats.at(kind).at(key));
            else values.push_back(stats.contains(kind) ? stats.at(kind).value(key, 0) : 0);
        }
        return values;
    };
    json out = {{"columns", columns}, {"all", pack(all)}, {"by", json::object()}};
    for (const auto& [name, groups] : summary.at("by").items())
        for (const auto& [key, stats] : groups.items()) out["by"][name][key] = pack(stats);
    return out.dump().size() + 32 < summary.dump().size() ? out : summary;
}

// Use each group's population as its denominator. Only add evidence
// for unfiltered binary rates over complete two-column inputs. Keep the
// raw rows so the model can check what a one means.
json PromptCoach::groupRates(const std::string& request, const std::string& data, char delimiter) {
    if (data.empty() || data.size() > 8192 || request.size() > 768 ||
        (delimiter != ',' && delimiter != '\t')) return {};
    static const std::regex metric(
        R"(\b(?:each|every|per|by) ([a-z][a-z0-9_-]{0,38}) (?:followed by |and |with )?)"
        R"((?:its |the )?([a-z][a-z0-9_-]{1,39}) (?:percentage|rate)\b)");
    static const std::regex filter(
        R"(\b(?:include|including|exclude|excluding|except|omit|ignore|only|filter|before|after|where|when|)"
        R"(unless|if|without|among|weighted|share|overall|total|unique|distinct|not|zero|false|missing|skip)\b)");
    const auto text = detail::lowerAscii(request);
    std::smatch match;
    if (!std::regex_search(text, match, metric) || std::regex_search(text, filter)) return {};
    std::istringstream input(data);
    std::string line;
    std::getline(input, line);
    const auto names = fields(line, delimiter);
    if (names.size() != 2 || detail::lowerAscii(names[0]) != match[1].str()) return {};
    const auto flag = detail::lowerAscii(names[1]);
    const auto metricName = match[2].str();
    if (flag == match[1].str() || (flag != metricName && flag != metricName + "ed" &&
        flag != metricName + "ive" && flag != metricName + "d")) return {};
    struct Rate { int ones = 0; int rows = 0; };
    std::map<std::string, Rate> counts;
    while (std::getline(input, line)) {
        const auto row = fields(line, delimiter);
        if (row.size() != 2 || (row[1] != "1" && row[1] != "0")) return {};
        const auto group = detail::lowerAscii(row[0]);
        if (group == "total" || group == "subtotal" || group == "na" || group == "null") return {};
        auto& rate = counts[row[0]];
        ++rate.rows;
        rate.ones += row[1] == "1";
        if (counts.size() > kMaxGroups) return {};
    }
    if (counts.size() < 2) return {};
    json rates = json::object();
    for (const auto& [key, value] : counts)
        rates[key] = {{"ones", value.ones}, {"rows", value.rows}, {"percent", 100.0 * value.ones / value.rows}};
    json result = {{"group", names[0]}, {"indicator", names[1]}, {"by_group", std::move(rates)}};
    // A percentage alone leaves the direction of "best" implicit. Only
    // supply an order for unambiguous outcomes with no ties or custom rule.
    static const std::set<std::string> lower = {"defect", "delay", "error", "failure", "crash"};
    static const std::set<std::string> higher = {"success", "completion", "availability"};
    static const std::regex best(R"(\bbest first[.]?\s*$)");
    static const std::regex custom(R"(\b(?:lowest|highest|higher|lower|ascending|descending|reverse|worst|prefer|except)\b)");
    const bool adverse = lower.count(metricName) != 0;
    if ((adverse || higher.count(metricName)) && std::regex_search(text, best) &&
        !std::regex_search(text, custom)) {
        std::vector<std::string> order;
        for (const auto& item : counts) order.push_back(item.first);
        const auto compare = [&](const std::string& left, const std::string& right) {
            const auto& a = counts.at(left);
            const auto& b = counts.at(right);
            // At most 8192 input bytes, so both cross products fit in int.
            const int difference = a.ones * b.rows - b.ones * a.rows;
            return adverse ? difference < 0 : difference > 0;
        };
        std::sort(order.begin(), order.end(), compare);
        for (size_t i = 1; i < order.size(); ++i)
            if (!compare(order[i - 1], order[i])) return result;
        result["best_first"] = std::move(order);
    }
    return result;
}

}  // namespace gaia
