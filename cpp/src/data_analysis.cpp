// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/data_analysis.h"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <map>
#include <regex>
#include <set>
#include <stdexcept>

#include "gaia/document_index.h"
#include "path_utils.h"
#include "text_util.h"
#include "utf8_encode.h"

namespace gaia {

namespace {

namespace fs = std::filesystem;
using detail::lowerAscii;
using detail::trim;

using Row = std::vector<std::string>;

json failure(std::string why) {
    return {{"status", "error"}, {"error", std::move(why)}, {"has_errors", true}, {"operation", "analyze_data_file"}};
}

double round2(double v) { return std::round(v * 100.0) / 100.0; }

bool blank(const std::string& cell) { return trim(cell).empty(); }

void dropAll(std::string& s, const char* what) {
    const std::string w(what);
    for (size_t at = s.find(w); at != std::string::npos; at = s.find(w, at)) s.erase(at, w.size());
}

// A cell without the marks a spreadsheet adds to a number.
std::string withoutMoneyMarks(std::string s) {
    for (const char* mark : {",", "$", "\xC2\xA3", "\xE2\x82\xAC"}) dropAll(s, mark);
    return trim(s);
}

// What Python's float() reads: a decimal number with an optional exponent, inf or nan.
bool readFloat(const std::string& text, double* out = nullptr) {
    const std::string t = trim(text);
    if (t.empty()) return false;
    size_t i = t[0] == '+' || t[0] == '-' ? 1 : 0;
    const std::string body = lowerAscii(t.substr(i));
    if (body == "inf" || body == "infinity" || body == "nan") {
        if (out) *out = body == "nan" ? std::nan("") : (t[0] == '-' ? -HUGE_VAL : HUGE_VAL);
        return true;
    }
    size_t digits = 0;
    size_t p = 0;
    while (p < body.size() && std::isdigit(static_cast<unsigned char>(body[p]))) ++p, ++digits;
    if (p < body.size() && body[p] == '.') {
        ++p;
        while (p < body.size() && std::isdigit(static_cast<unsigned char>(body[p]))) ++p, ++digits;
    }
    if (digits == 0) return false;
    if (p < body.size() && body[p] == 'e') {
        ++p;
        if (p < body.size() && (body[p] == '+' || body[p] == '-')) ++p;
        const size_t from = p;
        while (p < body.size() && std::isdigit(static_cast<unsigned char>(body[p]))) ++p;
        if (p == from) return false;
    }
    if (p != body.size()) return false;
    if (out) *out = std::strtod(t.c_str(), nullptr);
    return true;
}

// A cell that counts as a number when a column's type is judged.
bool looksNumeric(const std::string& cell) {
    std::string cleaned = withoutMoneyMarks(cell);
    if (cleaned.size() >= 2 && cleaned.front() == '(' && cleaned.back() == ')') cleaned = cleaned.substr(1, cleaned.size() - 2);
    return readFloat(cleaned);
}

std::string columnType(const std::vector<const std::string*>& values) {
    size_t numeric = 0, dates = 0, total = 0;
    for (const std::string* v : values) {
        if (blank(*v)) continue;
        ++total;
        if (looksNumeric(*v)) {
            ++numeric;
            continue;
        }
        const std::string t = trim(*v);
        if (t.size() >= 6 && t.find_first_of("/-") != std::string::npos) ++dates;
    }
    if (total == 0) return "empty";
    if (static_cast<double>(numeric) / static_cast<double>(total) > 0.7) return "numeric";
    if (static_cast<double>(dates) / static_cast<double>(total) > 0.7) return "date";
    return "text";
}

// ---- reading the file ----------------------------------------------------------------------

// File bytes as UTF-8: a byte-order mark is honoured, and text that is not UTF-8 is read as
// Latin-1. Throws when the bytes are not text at all.
std::string decodeText(const std::string& bytes, const std::string& name) {
    const auto b = [&bytes](size_t i) { return static_cast<unsigned char>(bytes[i]); };
    if (bytes.size() >= 3 && b(0) == 0xEF && b(1) == 0xBB && b(2) == 0xBF) return bytes.substr(3);
    if (bytes.size() >= 2 && ((b(0) == 0xFF && b(1) == 0xFE) || (b(0) == 0xFE && b(1) == 0xFF))) {
        const bool little = b(0) == 0xFF;
        std::string out;
        for (size_t i = 2; i + 1 < bytes.size(); i += 2) {
            std::uint32_t unit = little ? b(i) | (b(i + 1) << 8) : (b(i) << 8) | b(i + 1);
            if (unit >= 0xD800 && unit <= 0xDBFF && i + 3 < bytes.size()) {
                const std::uint32_t low = little ? b(i + 2) | (b(i + 3) << 8) : (b(i + 2) << 8) | b(i + 3);
                if (low >= 0xDC00 && low <= 0xDFFF) {
                    unit = 0x10000 + ((unit - 0xD800) << 10) + (low - 0xDC00);
                    i += 2;
                }
            }
            detail::appendUtf8(out, detail::isUnicodeScalar(unit) ? unit : 0xFFFD);
        }
        return out;
    }
    bool utf8 = true;
    for (size_t i = 0; i < bytes.size() && utf8;) {
        const unsigned char c = b(i);
        const size_t n = c < 0x80 ? 1 : (c >> 5) == 0x6 ? 2 : (c >> 4) == 0xE ? 3 : (c >> 3) == 0x1E ? 4 : 0;
        if (n == 0 || i + n > bytes.size()) utf8 = false;
        for (size_t k = 1; utf8 && k < n; ++k) {
            if ((b(i + k) & 0xC0) != 0x80) utf8 = false;
        }
        i += n ? n : 1;
    }
    if (utf8) return bytes;
    for (unsigned char c : bytes) {
        if (c < 0x20 && c != '\t' && c != '\n' && c != '\r' && c != 0x0C) {
            throw std::runtime_error("Could not decode " + name + " as text (tried UTF-8, UTF-16 and Latin-1). Re-save it "
                                     "as UTF-8 CSV and try again.");
        }
    }
    std::string out;
    for (unsigned char c : bytes) detail::appendUtf8(out, c);
    return out;
}

// Delimited text as records; a quoted field may hold the delimiter, a doubled quote or a line break.
std::vector<Row> parseDelimited(const std::string& text, char delimiter) {
    std::vector<Row> rows;
    Row row;
    std::string field;
    bool quoted = false, any = false;
    const auto endRow = [&] {
        if (any || !field.empty() || !row.empty()) {
            row.push_back(field);
            rows.push_back(row);
        }
        row.clear();
        field.clear();
        any = false;
    };
    for (size_t i = 0; i < text.size(); ++i) {
        const char c = text[i];
        if (quoted) {
            if (c == '"' && i + 1 < text.size() && text[i + 1] == '"') {
                field += '"';
                ++i;
            } else if (c == '"') {
                quoted = false;
            } else {
                field += c;
            }
        } else if (c == '"' && field.empty()) {
            quoted = true;
            any = true;
        } else if (c == delimiter) {
            row.push_back(field);
            field.clear();
            any = true;
        } else if (c == '\n' || c == '\r') {
            if (c == '\r' && i + 1 < text.size() && text[i + 1] == '\n') ++i;
            endRow();
        } else {
            field += c;
        }
    }
    endRow();
    return rows;
}

// The delimiter the first lines agree on: the same count, above zero, on every one.
char sniffDelimiter(const std::string& sample, char fallback) {
    char best = 0;
    size_t bestCount = 0;
    for (char candidate : {',', '\t', ';', '|'}) {
        std::vector<size_t> counts;
        size_t count = 0;
        bool quoted = false, content = false;
        const auto endLine = [&] {
            if (content) counts.push_back(count);
            count = 0;
            content = false;
        };
        for (char c : sample) {
            if (c == '"') quoted = !quoted;
            if (quoted) {
                content = true;
                continue;
            }
            if (c == '\n' || c == '\r') {
                endLine();
                if (counts.size() >= 20) break;
                continue;
            }
            content = true;
            if (c == candidate) ++count;
        }
        if (counts.size() < 20 && sample.size() < 4096) endLine();  // a cut last line is not counted
        if (counts.empty() || counts[0] == 0) continue;
        const bool agree = std::all_of(counts.begin(), counts.end(), [&](size_t n) { return n == counts[0]; });
        if (agree && counts[0] > bestCount) {
            best = candidate;
            bestCount = counts[0];
        }
    }
    return best ? best : fallback;
}

// Python's csv.Sniffer.has_header: a column whose rows share a type or a length votes on whether
// the first row breaks that pattern.
bool firstRowLooksLikeAHeader(const std::vector<Row>& rows) {
    if (rows.empty()) return true;
    const Row& header = rows[0];
    struct Kind {
        bool set = false, dropped = false, number = false;
        size_t length = 0;
    };
    std::vector<Kind> kinds(header.size());
    size_t checked = 0;
    for (size_t r = 1; r < rows.size() && checked <= 20; ++r) {
        ++checked;
        if (rows[r].size() != header.size()) continue;
        for (size_t c = 0; c < header.size(); ++c) {
            Kind& k = kinds[c];
            if (k.dropped) continue;
            const bool number = readFloat(rows[r][c]);
            const size_t length = rows[r][c].size();
            if (!k.set) {
                k.set = true;
                k.number = number;
                k.length = length;
            } else if (k.number != number || (!number && k.length != length)) {
                k.dropped = true;
            }
        }
    }
    int votes = 0;
    for (size_t c = 0; c < header.size(); ++c) {
        const Kind& k = kinds[c];
        if (k.dropped || !k.set) continue;
        if (k.number) votes += readFloat(header[c]) ? -1 : 1;
        else votes += header[c].size() != k.length ? 1 : -1;
    }
    return votes > 0;
}

bool yearLike(const std::string& cell) {
    const std::string t = trim(cell);
    if (t.empty() || !std::all_of(t.begin(), t.end(), [](unsigned char c) { return std::isdigit(c); })) return false;
    const long year = t.size() > 6 ? 0 : std::strtol(t.c_str(), nullptr, 10);
    return year >= 1900 && year <= 2100;
}

Row fitted(Row row, size_t width) {
    row.resize(width);
    return row;
}

// ---- dates ---------------------------------------------------------------------------------

bool leap(int y) { return (y % 4 == 0 && y % 100 != 0) || y % 400 == 0; }

int daysIn(int y, int m) {
    static const int kDays[] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
    return m == 2 && leap(y) ? 29 : kDays[m - 1];
}

bool validDate(int y, int m, int d) { return y >= 1 && y <= 9999 && m >= 1 && m <= 12 && d >= 1 && d <= daysIn(y, m); }

std::string ym(int y, int m) {
    char buf[16];
    std::snprintf(buf, sizeof buf, "%04d-%02d", y, m);
    return buf;
}

std::string ymd(int y, int m, int d) {
    char buf[24];
    std::snprintf(buf, sizeof buf, "%04d-%02d-%02d", y, m, d);
    return buf;
}

// Two-digit years as Python's %y reads them: 69-99 are 1900s, 00-68 are 2000s.
int pivotYear(int yy) { return yy >= 69 ? 1900 + yy : 2000 + yy; }

std::pair<std::string, std::string> quarterSpan(int year, int quarter) {
    return {ym(year, quarter * 3 - 2), ym(year, quarter * 3)};
}

const std::regex& re(const char* pattern) {
    static std::map<std::string, std::regex> cache;
    auto it = cache.find(pattern);
    if (it == cache.end()) it = cache.emplace(pattern, std::regex(pattern, std::regex::ECMAScript | std::regex::icase)).first;
    return it->second;
}

#define GAIA_QN "(?:Q|Qtr\\.?|Quarter)\\s*([1-4])"
#define GAIA_TICK "(?:'|\xE2\x80\x99)"

// One date expression as an inclusive month span; `day` is set when it names a day.
std::optional<std::pair<std::string, std::string>> parseDateValue(const std::string& value, std::string* day = nullptr) {
    const std::string v = trim(value);
    std::smatch m;
    if (std::regex_match(v, m, re("^(\\d{4})\\s*[-/]?\\s*" GAIA_QN "$"))) return quarterSpan(std::stoi(m[1]), std::stoi(m[2]));
    if (std::regex_match(v, m, re("^" GAIA_QN "\\s*[-/,]?\\s*(\\d{4})$"))) return quarterSpan(std::stoi(m[2]), std::stoi(m[1]));
    if (std::regex_match(v, m, re("^" GAIA_QN "\\s*" GAIA_TICK "(\\d{2})$"))) {
        return quarterSpan(pivotYear(std::stoi(m[2])), std::stoi(m[1]));
    }
    if (std::regex_match(v, m, re("^([1-4])Q\\s*[-/]?\\s*(\\d{4})$"))) return quarterSpan(std::stoi(m[2]), std::stoi(m[1]));
    if (std::regex_match(v, m, re("^([1-4])Q\\s*" GAIA_TICK "?(\\d{2})$"))) {
        return quarterSpan(pivotYear(std::stoi(m[2])), std::stoi(m[1]));
    }
    if (std::regex_match(v, m, re("^(first|second|third|fourth|1st|2nd|3rd|4th)\\s+quarter\\s+(?:of\\s+)?(\\d{4})$"))) {
        const std::string ord = lowerAscii(m[1].str());
        const int q = ord == "first" || ord == "1st" ? 1 : ord == "second" || ord == "2nd" ? 2 : ord == "third" || ord == "3rd" ? 3 : 4;
        return quarterSpan(std::stoi(m[2]), q);
    }
    if (std::regex_match(v, m, re("^(\\d{4})$"))) return std::make_pair(ym(std::stoi(m[1]), 1), ym(std::stoi(m[1]), 12));
    if (std::regex_match(v, m, re("^(\\d{4})-(\\d{1,2})$"))) {
        const int month = std::stoi(m[2]);
        if (month >= 1 && month <= 12) return std::make_pair(ym(std::stoi(m[1]), month), ym(std::stoi(m[1]), month));
        return std::nullopt;
    }
    if (std::regex_match(v, m, re("^(\\d{4})-(\\d{1,2})-(\\d{1,2})$"))) {
        const int y = std::stoi(m[1]), mo = std::stoi(m[2]), d = std::stoi(m[3]);
        if (!validDate(y, mo, d)) return std::nullopt;
        if (day) *day = ymd(y, mo, d);
        return std::make_pair(ym(y, mo), ym(y, mo));
    }
    return std::nullopt;
}

int monthNamed(const std::string& word) {
    static const char* kMonths[] = {"january", "february", "march",     "april",   "may",      "june",
                                    "july",    "august",   "september", "october", "november", "december"};
    const std::string w = lowerAscii(word);
    if (w.size() < 3) return 0;
    for (int i = 0; i < 12; ++i) {
        const std::string full = kMonths[i];
        if (w == full || w == full.substr(0, 3) || (i == 8 && w == "sept")) return i + 1;
    }
    return 0;
}

// The date forms people type that parseDateValue does not cover: 3/15/2025, 2025/03/15,
// 15 Mar 2025, March 15, 2025, Mar 2025, 20250315, and any of them followed by a time.
std::optional<DataAnalysis::CellDate> looseDate(const std::string& text) {
    std::smatch m;
    int y = 0, mo = 0, d = 0;
    if (std::regex_match(text, m, re("^(\\d{4})[-/.](\\d{1,2})[-/.](\\d{1,2})(?:[T\\s].*)?$"))) {
        y = std::stoi(m[1]), mo = std::stoi(m[2]), d = std::stoi(m[3]);
    } else if (std::regex_match(text, m, re("^(\\d{1,2})[-/.](\\d{1,2})[-/.](\\d{4}|\\d{2})(?:[T\\s].*)?$"))) {
        mo = std::stoi(m[1]), d = std::stoi(m[2]);
        y = m[3].length() == 2 ? pivotYear(std::stoi(m[3])) : std::stoi(m[3]);
        if (mo > 12 && d <= 12) std::swap(mo, d);  // 15/03/2025 can only be day first
    } else if (std::regex_match(text, m, re("^(\\d{4})(\\d{2})(\\d{2})$"))) {
        y = std::stoi(m[1]), mo = std::stoi(m[2]), d = std::stoi(m[3]);
    } else {
        std::vector<std::string> numbers;
        std::string token;
        const auto endToken = [&] {
            if (token.empty()) return;
            if (std::isdigit(static_cast<unsigned char>(token[0]))) {
                if (numbers.size() < 4 && token.size() <= 4) numbers.push_back(token);
            } else if (mo == 0) {
                mo = monthNamed(token);
            }
            token.clear();
        };
        for (unsigned char c : text) {
            const bool digit = std::isdigit(c) != 0, letter = std::isalpha(c) != 0;
            if ((!digit && !letter) || (!token.empty() && (std::isdigit(static_cast<unsigned char>(token[0])) != 0) != digit)) {
                endToken();
            }
            if (c == ':') break;  // a time follows; the date came first
            if (digit || letter) token += static_cast<char>(c);
        }
        endToken();
        if (mo == 0 || numbers.empty()) return std::nullopt;
        size_t yearAt = numbers.size();
        for (size_t i = 0; i < numbers.size(); ++i) {
            if (numbers[i].size() == 4) yearAt = i;
        }
        if (yearAt == numbers.size()) {
            if (numbers.size() < 2) return std::nullopt;  // "Mar 15" names no year
            yearAt = 1;
            y = pivotYear(std::stoi(numbers[1]));
        } else {
            y = std::stoi(numbers[yearAt]);
        }
        for (size_t i = 0; i < numbers.size() && d == 0; ++i) {
            if (i != yearAt && std::stoi(numbers[i]) >= 1 && std::stoi(numbers[i]) <= 31) d = std::stoi(numbers[i]);
        }
        if (d == 0) {
            if (y < 1 || y > 9999) return std::nullopt;
            return DataAnalysis::CellDate{ym(y, mo), ym(y, mo), ""};
        }
    }
    if (!validDate(y, mo, d)) return std::nullopt;
    return DataAnalysis::CellDate{ym(y, mo), ym(y, mo), ymd(y, mo, d)};
}

// The breakdown a cell belongs in: a month ("2025-03") or a calendar quarter ("2025-Q1").
struct Period {
    bool quarter = false;
    std::string key;
    std::string day;
};

std::optional<Period> cellPeriod(const std::string& cell) {
    if (blank(cell)) return std::nullopt;
    const auto date = DataAnalysis::readCellDate(cell);
    if (!date) return std::nullopt;
    if (date->first == date->last) return Period{false, date->first, date->day};
    const std::string year = date->first.substr(0, 4);
    const int start = std::stoi(date->first.substr(5)), end = std::stoi(date->last.substr(5));
    if (date->last.substr(0, 4) == year && start % 3 == 1 && end == start + 2) {
        return Period{true, year + "-Q" + std::to_string(end / 3), ""};
    }
    return std::nullopt;  // a year names no single month or quarter
}

// Python's strftime("%Y-W%W"): weeks start on Monday, and the days before the first Monday are week 00.
std::string weekKey(const std::string& day) {
    const int y = std::stoi(day.substr(0, 4)), m = std::stoi(day.substr(5, 2)), d = std::stoi(day.substr(8, 2));
    int yday = d - 1;
    for (int i = 1; i < m; ++i) yday += daysIn(y, i);
    // Days since 1970-01-01, a Thursday.
    const int yy = m <= 2 ? y - 1 : y;
    const int era = (yy >= 0 ? yy : yy - 399) / 400;
    const int yoe = yy - era * 400;
    const int doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
    const long long days = static_cast<long long>(era) * 146097 + (yoe * 365 + yoe / 4 - yoe / 100 + doy) - 719468;
    const int monday0 = static_cast<int>(((days % 7) + 7 + 3) % 7);
    char buf[16];
    std::snprintf(buf, sizeof buf, "%04d-W%02d", y, (yday + 7 - monday0) / 7);
    return buf;
}

const char* const kDateRangeFormats =
    "quarter ('2025-Q1', 'Q1 2025', 'Q1-2025', '2025 Q1', \"Q1'25\", 'first quarter 2025'), year ('2025'), "
    "month ('2025-03'), day ('2025-03-15'), or a range of those joined by ' to ' or ':' ('2025-01 to 2025-06')";

// ---- the table -----------------------------------------------------------------------------

std::vector<std::string> columnsNamed(const std::vector<std::string>& columns, std::initializer_list<const char*> keywords) {
    std::vector<std::string> found;
    for (const auto& col : columns) {
        const std::string low = lowerAscii(col);
        for (const char* kw : keywords) {
            if (low.find(kw) != std::string::npos) {
                found.push_back(col);
                break;
            }
        }
    }
    return found;
}

// The column a name means: exact, else the one column equal once case is ignored.
std::string matchColumn(const std::string& name, const std::vector<std::string>& columns) {
    const std::string wanted = trim(name);
    if (std::find(columns.begin(), columns.end(), wanted) != columns.end()) return wanted;
    std::vector<std::string> folded;
    for (const auto& c : columns) {
        if (lowerAscii(trim(c)) == lowerAscii(wanted)) folded.push_back(c);
    }
    return folded.size() == 1 ? folded[0] : "";
}

std::string joined(const std::vector<std::string>& parts, const char* sep = ", ") {
    std::string out;
    for (const auto& p : parts) out += (out.empty() ? "" : sep) + p;
    return out;
}

std::string quotedList(const std::vector<std::string>& parts) {
    std::string out;
    for (const auto& p : parts) out += (out.empty() ? "'" : ", '") + p + "'";
    return out;
}

bool textCell(const std::string& cell) {
    const std::string t = trim(cell);
    if (t.empty()) return false;
    std::string number = withoutMoneyMarks(t);
    if (!number.empty() && number.back() == '%') number.pop_back();
    return !readFloat(number) && !std::regex_match(t, re("^\\d{4}-\\d{2}-\\d{2}$"));
}

// The row that names a sheet's columns, below any title or note rows.
size_t headerRowIndex(const std::vector<Row>& rows) {
    std::vector<Row> filled;
    for (size_t i = 0; i < rows.size() && i < 20; ++i) {
        Row cells;
        for (const auto& c : rows[i]) {
            if (!blank(c)) cells.push_back(c);
        }
        filled.push_back(std::move(cells));
    }
    const auto allText = [](const Row& cells) { return std::all_of(cells.begin(), cells.end(), textCell); };
    if (filled.empty()) return 0;
    if (filled[0].size() >= 2 && allText(filled[0])) return 0;
    size_t width = 0;
    for (const auto& cells : filled) width = std::max(width, cells.size());
    if (width < 2) return 0;
    for (size_t i = 0; i < filled.size(); ++i) {
        if (filled[i].size() == width && allText(filled[i])) return i;
    }
    return 0;
}

struct Loaded {
    DataAnalysis::Table table;
    std::string error;
    json sheetFields = json::object();
    bool typedCells = false;  // a workbook's cells are numbers or text; a CSV's are all text
};

Loaded loadWorkbook(const std::string& path, const std::string& sheet) {
    Loaded out;
    std::vector<SheetTable> sheets;
    size_t active = 0;
    try {
        sheets = readXlsxTables(path, &active);
    } catch (const std::exception& e) {
        out.error = std::string("Error reading Excel file: ") + e.what();
        return out;
    }
    std::vector<std::string> names;
    for (const auto& s : sheets) names.push_back(s.name);
    size_t chosen = active;
    if (!trim(sheet).empty()) {
        const std::string wanted = lowerAscii(trim(sheet));
        chosen = sheets.size();
        for (size_t i = 0; i < sheets.size() && chosen == sheets.size(); ++i) {
            if (lowerAscii(trim(sheets[i].name)) == wanted) chosen = i;
        }
        if (chosen == sheets.size()) {
            out.error = "No sheet named '" + sheet + "'. Sheets: " + joined(names);
            return out;
        }
    }
    out.typedCells = true;
    out.sheetFields = {{"sheet", sheets[chosen].name}, {"sheets", names}};
    std::vector<std::string> others;
    for (size_t i = 0; i < names.size(); ++i) {
        if (i != chosen) others.push_back(names[i]);
    }
    if (!others.empty()) {
        out.sheetFields["other_sheets_note"] = "This covers sheet '" + sheets[chosen].name + "' only. The workbook also has " +
                                              quotedList(others) + "; pass sheet=<name> to analyze one.";
    }
    if (sheets[chosen].tooWide) {
        out.sheetFields["width_note"] = "This sheet has values past column 256; those columns were not read.";
    }
    const std::vector<Row>& rows = sheets[chosen].rows;
    if (rows.empty()) return out;
    const size_t header = headerRowIndex(rows);
    for (size_t i = 0; i < rows[header].size(); ++i) {
        out.table.columns.push_back(blank(rows[header][i]) ? "Column_" + std::to_string(i) : rows[header][i]);
    }
    for (size_t r = header + 1; r < rows.size(); ++r) {
        if (std::all_of(rows[r].begin(), rows[r].end(), blank)) continue;
        out.table.rows.push_back(fitted(rows[r], out.table.columns.size()));
    }
    return out;
}

}  // namespace

DataAnalysis::Table DataAnalysis::readDelimited(const std::string& text, char fallback) {
    Table table;
    const std::string sample = text.substr(0, 4096);
    const char delimiter = sniffDelimiter(sample, fallback);
    std::vector<Row> rows = parseDelimited(text, delimiter);
    if (rows.empty()) return table;
    bool numbered = false;
    if (rows.size() > 1) {
        const Row& first = rows[0];
        const Row& second = rows[1];
        std::vector<std::string> repeated;  // a number in the first row above a number in the second
        for (size_t i = 0; i < first.size(); ++i) {
            if (readFloat(first[i]) && i < second.size() && readFloat(second[i])) repeated.push_back(first[i]);
        }
        if (!repeated.empty() && !firstRowLooksLikeAHeader(parseDelimited(sample, delimiter))) {
            if (!std::all_of(repeated.begin(), repeated.end(), yearLike)) {
                numbered = true;
                table.headerNote = "This file has no header row, so every row was read as data and the columns are "
                                   "numbered 1, 2, \xE2\x80\xA6 in file order.";
            } else {
                std::string preview = "[" + quotedList(Row(first.begin(), first.begin() + std::min<size_t>(first.size(), 10))) + "]";
                if (first.size() > 10 || preview.size() > 200) preview = preview.substr(0, 200) + "...";
                table.headerNote = "The first row was read as column names. If it is actually data, row counts and "
                                   "totals exclude it; check the file to confirm. First row: " + preview + ".";
            }
        }
    }
    if (numbered) {
        for (size_t i = 0; i < rows[0].size(); ++i) table.columns.push_back(std::to_string(i + 1));
    } else {
        table.columns = rows[0];
        rows.erase(rows.begin());
    }
    for (auto& row : rows) table.rows.push_back(fitted(std::move(row), table.columns.size()));
    return table;
}

double DataAnalysis::parseNumber(const std::string& cell) {
    std::string cleaned = withoutMoneyMarks(cell);
    bool negative = false;
    if (cleaned.size() >= 2 && cleaned.front() == '(' && cleaned.back() == ')') {
        cleaned = cleaned.substr(1, cleaned.size() - 2);
        negative = true;
    }
    if (!cleaned.empty() && cleaned[0] == '-') {
        cleaned.erase(0, 1);
        negative = true;
    }
    double value = 0;
    if (!readFloat(cleaned, &value)) return 0.0;
    return negative ? -value : value;
}

std::optional<DataAnalysis::CellDate> DataAnalysis::readCellDate(const std::string& cell) {
    const std::string text = trim(cell);
    std::string day;
    if (const auto span = parseDateValue(text, &day)) return CellDate{span->first, span->second, day};
    // Quarter-looking text no pattern reads ("Q1", "Q3 FY25") must not be filed under a made-up month.
    if (std::regex_search(text, re("\\bQ[1-4]\\b|\\b[1-4]Q|\\bqtrs?\\b|\\bquarter"))) return std::nullopt;
    return looseDate(text);
}

std::optional<std::pair<std::string, std::string>> DataAnalysis::parseDateRange(const std::string& text) {
    const std::string t = trim(text);
    std::vector<std::string> parts;
    const std::regex& split = re("\\s+to\\s+|\\s*:\\s*");
    for (std::sregex_token_iterator it(t.begin(), t.end(), split, -1), end; it != end; ++it) parts.push_back(it->str());
    if (parts.size() == 1) return parseDateValue(parts[0]);
    if (parts.size() != 2) return std::nullopt;
    const auto first = parseDateValue(parts[0]), last = parseDateValue(parts[1]);
    if (!first || !last || first->first > last->second) return std::nullopt;
    return std::make_pair(first->first, last->second);
}

json DataAnalysis::analyze(const Request& request) {
    const std::string type = lowerAscii(trim(request.analysisType.empty() ? "summary" : request.analysisType));
    if (type != "summary" && type != "spending" && type != "trends" && type != "full") {
        return failure("Unknown analysis_type '" + request.analysisType + "'. Use 'summary', 'spending', 'trends' or 'full'.");
    }
    std::error_code ec;
    const fs::path path = fs::absolute(fs::u8path(paths::expandUser(trim(request.filePath))), ec).lexically_normal();
    if (ec || trim(request.filePath).empty() || !fs::is_regular_file(path, ec)) {
        json out = failure("File not found: " + request.filePath);
        out["hint"] = "Check the path with browse_directory or file_search, or list_indexed_documents for an attached file.";
        return out;
    }
    const std::string name = path.filename().u8string();
    const std::string ext = lowerAscii(path.extension().u8string());
    static const std::set<std::string> kImages = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff"};
    if (kImages.count(ext)) {
        return failure(name + " is an image, not a spreadsheet. If it is attached or indexed, search its text with "
                              "query_documents. To look at it, call analyze_image with its path and what the user asked.");
    }
    if (ext == ".xls") {
        return failure(name + " is in the old Excel format (.xls), which GAIA cannot read. Save it as .xlsx or CSV and "
                              "analyze that file.");
    }
    if (ext != ".csv" && ext != ".tsv" && ext != ".xlsx") {
        return failure("Unsupported file type: " + ext + ". Supported types: .csv, .tsv, .xlsx");
    }

    Loaded loaded;
    if (ext == ".xlsx") {
        loaded = loadWorkbook(path.u8string(), request.sheet);
    } else {
        const auto size = fs::file_size(path, ec);
        if (ec || size > kMaxFileBytes) {
            return failure(name + " is larger than 64 MB, the most this tool reads. Split it, or load the rows you need "
                                  "into a scratchpad table with insert_data and query them there.");
        }
        std::ifstream in(path, std::ios::binary);
        std::string bytes((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
        if (!in && !in.eof()) return failure("Could not read " + name + ". Check that the file is not open in another program.");
        try {
            loaded.table = readDelimited(decodeText(bytes, name), ext == ".tsv" ? '\t' : ',');
        } catch (const std::runtime_error& e) {
            return failure(e.what());
        }
        if (!loaded.table.headerNote.empty()) loaded.sheetFields["header_note"] = loaded.table.headerNote;
    }
    if (!loaded.error.empty()) return failure(loaded.error);

    const std::vector<std::string>& columns = loaded.table.columns;
    std::vector<Row> rows = std::move(loaded.table.rows);
    const auto indexOf = [&columns](const std::string& column) {
        return static_cast<size_t>(std::find(columns.begin(), columns.end(), column) - columns.begin());
    };
    const auto withSheet = [&loaded](json out) {
        for (auto it = loaded.sheetFields.begin(); it != loaded.sheetFields.end(); ++it) out[it.key()] = it.value();
        return out;
    };
    if (rows.empty()) {
        return withSheet({{"status", "success"}, {"file", name}, {"row_count", 0}, {"columns", columns},
                          {"message", "File is empty or contains only headers."}});
    }

    // ---- date range ----
    const std::string dateRange = trim(request.dateRange);
    std::pair<std::string, std::string> range;
    std::string dateFilterColumn;
    size_t unreadable = 0;
    if (!dateRange.empty()) {
        const auto parsed = parseDateRange(dateRange);
        if (!parsed) return failure("Unsupported date_range: '" + dateRange + "'. Use a " + kDateRangeFormats + ".");
        range = *parsed;
        const auto candidates = columnsNamed(columns, {"date", "time", "posted", "period", "month", "year", "quarter"});
        if (candidates.empty()) {
            return failure("date_range '" + dateRange + "' given, but no date column was found (looked for a column name "
                           "containing date/time/posted/period/month/year/quarter). Available columns: " + joined(columns));
        }
        dateFilterColumn = candidates[0];
        const size_t at = indexOf(dateFilterColumn);
        std::vector<Row> kept;
        std::vector<std::string> examples;
        size_t dated = 0;
        for (auto& row : rows) {
            if (blank(row[at])) continue;
            const auto cell = readCellDate(row[at]);
            if (!cell) {
                ++unreadable;
                if (examples.size() < 3) examples.push_back(trim(row[at]));
                continue;
            }
            ++dated;
            if (range.first <= cell->first && cell->last <= range.second) kept.push_back(std::move(row));
        }
        if (unreadable > 0 && dated == 0) {
            return failure("date_range '" + dateRange + "' could not be applied: no value in column '" + dateFilterColumn +
                           "' reads as a date (e.g. " + quotedList(examples) + "). Cells must hold a quarter ('2025-Q1', "
                           "'Q1 2025'), year, month ('2025-03') or date. Call again without date_range, using group_by='" +
                           dateFilterColumn + "' to split the rows by it.");
        }
        rows = std::move(kept);
        if (rows.empty()) {
            json out = {{"status", "success"}, {"file", name}, {"row_count", 0}, {"date_filter_applied", dateRange},
                        {"date_filter_parsed", {{"start", range.first}, {"end", range.second}}},
                        {"date_column", dateFilterColumn},
                        {"message", "No rows in column '" + dateFilterColumn + "' fall between " + range.first + " and " +
                                        range.second + " (inclusive), parsed from date_range '" + dateRange + "'."}};
            if (unreadable) out["date_rows_unreadable"] = unreadable;
            return out;
        }
    }

    // ---- focus columns ----
    std::vector<std::string> focus = columns;
    const bool focused = !trim(request.columns).empty();
    if (focused) {
        focus.clear();
        for (const auto& asked : detail::splitNonEmpty(request.columns, ',')) {
            const std::string match = matchColumn(asked, columns);
            if (!match.empty()) focus.push_back(match);
        }
        if (focus.empty()) return failure("None of the requested columns found. Available columns: " + joined(columns));
    }

    json result = withSheet({{"status", "success"}, {"file", name}, {"file_path", path.u8string()}});
    result["row_count"] = rows.size();
    result["columns"] = columns;
    result["column_count"] = columns.size();
    if (!dateRange.empty()) {
        result["date_filter_applied"] = dateRange;
        result["date_filter_parsed"] = {{"start", range.first}, {"end", range.second}};
        result["date_column"] = dateFilterColumn;
        if (unreadable) result["date_rows_unreadable"] = unreadable;
    }

    std::map<std::string, std::string> types;
    for (size_t c = 0; c < columns.size(); ++c) {
        std::vector<const std::string*> values;
        values.reserve(rows.size());
        for (const auto& row : rows) values.push_back(&row[c]);
        types[columns[c]] = columnType(values);
    }
    result["column_types"] = types;
    const auto numericColumns = [&] {
        std::vector<std::string> out;
        for (const auto& col : columns) {
            if (types[col] == "numeric") out.push_back(col);
        }
        return out;
    };
    const auto amountOf = [&rows](size_t row, size_t column) { return parseNumber(rows[row][column]); };

    // ---- summary ----
    if (type == "summary" || type == "full") {
        json summary = json::object();
        std::vector<std::string> groupable;
        bool anyNumeric = false;
        for (const auto& col : focus) {
            const size_t at = indexOf(col);
            json info = {{"type", types[col]}};
            if (types[col] == "numeric") {
                anyNumeric = true;
                std::vector<double> values;
                for (const auto& row : rows) {
                    if (!blank(row[at])) values.push_back(parseNumber(row[at]));
                }
                if (!values.empty()) {
                    std::vector<double> sorted = values;
                    std::sort(sorted.begin(), sorted.end());
                    double sum = 0;
                    for (double v : values) sum += v;
                    const size_t mid = sorted.size() / 2;
                    info["min"] = round2(sorted.front());
                    info["max"] = round2(sorted.back());
                    info["sum"] = round2(sum);
                    info["mean"] = round2(sum / static_cast<double>(values.size()));
                    info["median"] = round2(sorted.size() % 2 == 0 ? (sorted[mid - 1] + sorted[mid]) / 2 : sorted[mid]);
                    info["count"] = values.size();
                }
            } else {
                std::vector<std::pair<std::string, size_t>> counts;  // in first-seen order
                std::map<std::string, size_t> where;
                size_t nonEmpty = 0;
                for (const auto& row : rows) {
                    const std::string value = trim(row[at]);
                    if (value.empty()) continue;
                    ++nonEmpty;
                    const auto [it, fresh] = where.emplace(value, counts.size());
                    if (fresh) counts.emplace_back(value, 0);
                    ++counts[it->second].second;
                }
                const size_t unique = counts.size();
                std::stable_sort(counts.begin(), counts.end(), [](const auto& a, const auto& b) { return a.second > b.second; });
                json top = json::array();
                for (size_t i = 0; i < counts.size() && i < 10; ++i) top.push_back({{"value", counts[i].first}, {"count", counts[i].second}});
                info["unique_values"] = unique;
                info["top_values"] = std::move(top);
                info["total_non_empty"] = nonEmpty;
                if (unique > 1 && unique <= 20) groupable.push_back(col);
            }
            summary[col] = std::move(info);
        }
        result["summary"] = std::move(summary);
        if (!groupable.empty() && anyNumeric && trim(request.groupBy).empty()) {
            result["per_group_totals"] = "Not computed in this summary. Call analyze_data_file again with group_by set to "
                                         "one of [" + quotedList(groupable) + "] to sum every numeric column per value.";
        }
        json samples = json::array();
        for (size_t r = 0; r < rows.size() && r < 5; ++r) {
            json sample = json::object();
            for (size_t c = 0; c < columns.size() && c < 20; ++c) {
                const std::string& cell = rows[r][c];
                double number = 0;
                if (!loaded.typedCells) sample[columns[c]] = cell;
                else if (blank(cell)) sample[columns[c]] = nullptr;
                else if (readFloat(cell, &number) && std::isfinite(number)) sample[columns[c]] = number;
                else sample[columns[c]] = cell;
            }
            if (columns.size() > 20) sample["_note"] = "Showing 20 of " + std::to_string(columns.size()) + " columns";
            samples.push_back(std::move(sample));
        }
        result["sample_rows"] = std::move(samples);
    }

    // ---- spending ----
    if (type == "spending" || type == "full") {
        json spending = json::object();
        std::vector<std::string> amountCols = columnsNamed(
            columns, {"amount", "debit", "credit", "total", "balance", "price", "cost", "payment", "charge", "withdrawal",
                      "deposit", "net", "gross", "fee"});
        const std::vector<std::string> dateCols =
            columnsNamed(columns, {"date", "time", "posted", "transaction", "effective", "settlement", "booking"});
        const std::vector<std::string> descCols = columnsNamed(
            columns, {"description", "desc", "memo", "merchant", "payee", "category", "name", "vendor", "details",
                      "narrative", "reference", "particulars"});
        if (amountCols.empty()) amountCols = numericColumns();
        spending["detected_amount_columns"] = amountCols;
        spending["detected_date_columns"] = dateCols;
        spending["detected_description_columns"] = descCols;
        if (!amountCols.empty()) {
            const size_t amountAt = indexOf(amountCols[0]);
            double sum = 0, spent = 0, earned = 0, largestExpense = 0, largestIncome = 0;
            size_t count = 0;
            for (size_t r = 0; r < rows.size(); ++r) {
                if (blank(rows[r][amountAt])) continue;
                const double a = amountOf(r, amountAt);
                ++count;
                sum += a;
                if (a < 0) spent += a, largestExpense = std::min(largestExpense, a);
                if (a > 0) earned += a, largestIncome = std::max(largestIncome, a);
            }
            spending["primary_amount_column"] = amountCols[0];
            spending["total_transactions"] = count;
            spending["total_spending"] = round2(std::fabs(spent));
            spending["total_income"] = round2(earned);
            spending["net"] = round2(sum);
            spending["avg_transaction"] = count ? round2(sum / static_cast<double>(count)) : 0.0;
            spending["largest_expense"] = round2(largestExpense);
            spending["largest_income"] = round2(largestIncome);

            const auto holding = [&amountCols](std::initializer_list<const char*> words) -> std::string {
                for (const auto& col : amountCols) {
                    for (const char* w : words) {
                        if (lowerAscii(col).find(w) != std::string::npos) return col;
                    }
                }
                return "";
            };
            const std::string debitCol = holding({"debit", "withdrawal", "charge"});
            const std::string creditCol = holding({"credit", "deposit"});
            if (!debitCol.empty() && !creditCol.empty()) {
                const size_t debitAt = indexOf(debitCol), creditAt = indexOf(creditCol);
                double debits = 0, credits = 0;
                for (size_t r = 0; r < rows.size(); ++r) {
                    if (!blank(rows[r][debitAt])) debits += std::fabs(amountOf(r, debitAt));
                    if (!blank(rows[r][creditAt])) credits += std::fabs(amountOf(r, creditAt));
                }
                spending["separate_columns_detected"] = true;
                spending["debit_column"] = debitCol;
                spending["credit_column"] = creditCol;
                spending["total_debits"] = round2(debits);
                spending["total_credits"] = round2(credits);
            }
            if (!descCols.empty()) {
                const size_t descAt = indexOf(descCols[0]);
                std::vector<std::pair<std::string, double>> byCategory;
                std::map<std::string, size_t> where;
                for (size_t r = 0; r < rows.size(); ++r) {
                    const double a = amountOf(r, amountAt);
                    if (a >= 0) continue;
                    std::string desc = trim(rows[r][descAt]);
                    if (desc.empty()) desc = "Unknown";
                    const auto [it, fresh] = where.emplace(desc, byCategory.size());
                    if (fresh) byCategory.emplace_back(desc, 0.0);
                    byCategory[it->second].second += std::fabs(a);
                }
                std::stable_sort(byCategory.begin(), byCategory.end(), [](const auto& a, const auto& b) { return a.second > b.second; });
                json categories = json::array();
                for (size_t i = 0; i < byCategory.size() && i < 20; ++i) {
                    categories.push_back({{"category", byCategory[i].first}, {"total", round2(byCategory[i].second)}});
                }
                spending["spending_by_category"] = std::move(categories);
                spending["description_column"] = descCols[0];
            }
            if (!dateCols.empty()) {
                const size_t dateAt = indexOf(dateCols[0]);
                struct Sums {
                    double net = 0, spent = 0, income = 0;
                };
                std::map<std::string, Sums> monthly, quarterly;
                size_t unplaced = 0;
                for (size_t r = 0; r < rows.size(); ++r) {
                    const auto period = cellPeriod(rows[r][dateAt]);
                    if (!period) {
                        ++unplaced;
                        continue;
                    }
                    const double a = amountOf(r, amountAt);
                    Sums& s = (period->quarter ? quarterly : monthly)[period->key];
                    s.net += a;
                    if (a < 0) s.spent += std::fabs(a);
                    else s.income += a;
                }
                const auto breakdown = [&](const char* key, const char* label, const std::map<std::string, Sums>& sums) {
                    if (sums.empty()) return;
                    json list = json::array();
                    for (const auto& [period, s] : sums) {
                        list.push_back({{label, period}, {"net", round2(s.net)}, {"spending", round2(s.spent)}, {"income", round2(s.income)}});
                    }
                    spending[key] = std::move(list);
                    spending["date_column"] = dateCols[0];
                };
                breakdown("monthly_breakdown", "month", monthly);
                breakdown("quarterly_breakdown", "quarter", quarterly);
                if (unplaced) spending["date_rows_unplaced"] = unplaced;
            }
        } else {
            spending["message"] = "Could not auto-detect amount columns. Try specifying columns manually with the "
                                  "'columns' parameter.";
        }
        result["spending_analysis"] = std::move(spending);
    }

    // ---- trends ----
    if (type == "trends" || type == "full") {
        json trends = json::object();
        const std::vector<std::string> dateCols = columnsNamed(columns, {"date", "time", "posted", "transaction", "effective"});
        std::vector<std::string> amountCols = columnsNamed(columns, {"amount", "debit", "credit", "total", "price", "cost", "payment"});
        if (amountCols.empty()) amountCols = numericColumns();
        if (!dateCols.empty() && !amountCols.empty()) {
            const size_t dateAt = indexOf(dateCols[0]), amountAt = indexOf(amountCols[0]);
            struct Bucket {
                double total = 0;
                size_t count = 0;
            };
            std::map<std::string, Bucket> monthly, weekly, quarterly;
            size_t unplaced = 0;
            for (size_t r = 0; r < rows.size(); ++r) {
                const auto period = cellPeriod(rows[r][dateAt]);
                if (!period) {
                    ++unplaced;
                    continue;
                }
                const double a = amountOf(r, amountAt);
                const auto add = [a](Bucket& b) { b.total += a, ++b.count; };
                if (period->quarter) {
                    add(quarterly[period->key]);
                    continue;
                }
                add(monthly[period->key]);
                if (!period->day.empty()) add(weekly[weekKey(period->day)]);
            }
            const auto listed = [](const std::map<std::string, Bucket>& buckets, bool average) {
                json list = json::array();
                for (const auto& [period, b] : buckets) {
                    json one = {{"period", period}, {"total", round2(b.total)}, {"count", b.count}};
                    if (average) one["average"] = round2(b.total / static_cast<double>(b.count));
                    list.push_back(std::move(one));
                }
                return list;
            };
            if (!monthly.empty()) {
                const json months = listed(monthly, true);
                trends["monthly"] = months;
                if (months.size() > 1) {
                    std::vector<json> byTotal(months.begin(), months.end());
                    std::stable_sort(byTotal.begin(), byTotal.end(), [](const json& a, const json& b) {
                        return a["total"].get<double>() < b["total"].get<double>();
                    });
                    trends["lowest_period"] = byTotal.front();
                    trends["highest_period"] = byTotal.back();
                }
            }
            if (!weekly.empty()) {
                json weeks = listed(weekly, false);
                if (weeks.size() > 20) weeks = json(weeks.end() - 20, weeks.end());
                trends["weekly"] = std::move(weeks);
            }
            if (!quarterly.empty()) trends["quarterly"] = listed(quarterly, true);
            if (unplaced) trends["date_rows_unplaced"] = unplaced;
            trends["date_column"] = dateCols[0];
            trends["amount_column"] = amountCols[0];
        } else {
            trends["message"] = "Could not detect both date and amount columns for trend analysis. Date columns found: [" +
                                quotedList(dateCols) + "], Amount columns found: [" + quotedList(amountCols) + "]";
        }
        result["trends_analysis"] = std::move(trends);
    }

    // ---- group by ----
    if (!trim(request.groupBy).empty()) {
        std::string groupBy = matchColumn(request.groupBy, columns);
        if (groupBy.empty()) {
            result["group_by_error"] = "Column '" + trim(request.groupBy) + "' not found. Available: " + joined(columns);
        } else {
            const size_t groupAt = indexOf(groupBy);
            std::vector<std::string> sumCols;
            for (const auto& col : focused ? focus : columns) {
                if (types[col] == "numeric" && col != groupBy) sumCols.push_back(col);
            }
            struct Group {
                std::string key;
                size_t rows = 0;
                std::vector<double> sums;
            };
            std::vector<Group> groups;
            std::map<std::string, size_t> where;
            for (const auto& row : rows) {
                std::string key = trim(row[groupAt]);
                if (key.empty()) key = "(empty)";
                const auto [it, fresh] = where.emplace(key, groups.size());
                if (fresh) groups.push_back({key, 0, std::vector<double>(sumCols.size(), 0.0)});
                Group& g = groups[it->second];
                ++g.rows;
                for (size_t c = 0; c < sumCols.size(); ++c) {
                    const std::string& raw = row[indexOf(sumCols[c])];
                    if (!blank(raw)) g.sums[c] += parseNumber(raw);
                }
            }
            size_t sortAt = sumCols.size();
            for (const char* word : {"revenue", "sales", "total", "amount", "gross", "net", "value"}) {
                for (size_t c = 0; c < sumCols.size() && sortAt == sumCols.size(); ++c) {
                    if (lowerAscii(sumCols[c]).find(word) != std::string::npos) sortAt = c;
                }
                if (sortAt != sumCols.size()) break;
            }
            if (sortAt == sumCols.size() && !sumCols.empty()) sortAt = 0;
            if (sortAt < sumCols.size()) {
                std::stable_sort(groups.begin(), groups.end(), [sortAt](const Group& a, const Group& b) { return a.sums[sortAt] > b.sums[sortAt]; });
            }
            json list = json::array();
            for (size_t i = 0; i < groups.size() && i < 25; ++i) {
                json entry = {{groupBy, groups[i].key}, {"row_count", groups[i].rows}};
                for (size_t c = 0; c < sumCols.size(); ++c) entry[sumCols[c] + "_total"] = round2(groups[i].sums[c]);
                list.push_back(std::move(entry));
            }
            result["group_by"] = groupBy;
            result["group_by_sort_column"] = sortAt < sumCols.size() ? json(sumCols[sortAt]) : json(nullptr);
            result["group_count"] = groups.size();
            if (!list.empty()) result["top_1"] = list[0];
            result["group_by_results"] = std::move(list);
        }
    }
    return result;
}

ToolInfo DataAnalysis::analyzeDataFile() {
    ToolInfo info;
    info.name = "analyze_data_file";
    info.description =
        "Compute figures from a CSV, TSV or Excel (.xlsx) file: per-column statistics, totals per group, spending by "
        "category and totals per month or quarter. Use it for any total, average or count from a data file; never add "
        "up rows yourself. A workbook is read one sheet at a time and the result's 'sheets' lists them all, so check "
        "it before saying data is not in the file.";
    info.parameters = {
        {"file_path", ToolParamType::STRING, true, "Path to the data file"},
        {"analysis_type", ToolParamType::STRING, false,
         "'summary' (default: statistics per column), 'spending', 'trends' or 'full'"},
        {"columns", ToolParamType::STRING, false, "Comma-separated column names to focus on"},
        {"group_by", ToolParamType::STRING, false,
         "Column to group rows by; numeric columns are summed per group, largest first"},
        {"date_range", ToolParamType::STRING, false,
         "Keep rows dated in this period: a quarter ('2025-Q1', \"Q1'25\"), year, month ('2025-03'), day, or a "
         "range ('2025-01 to 2025-06')"},
        {"sheet", ToolParamType::STRING, false,
         "Workbook sheet to analyze (default: the sheet the workbook opens on). Ignored for CSV/TSV"},
    };
    info.policy = ToolPolicy::ALLOW;
    info.onDemand = true;
    info.callback = [](const json& args) -> json {
        const auto text = [&args](const char* key) {
            return args.contains(key) && args[key].is_string() ? args[key].get<std::string>() : std::string();
        };
        Request request;
        request.filePath = text("file_path");
        request.analysisType = text("analysis_type");
        request.columns = text("columns");
        request.groupBy = text("group_by");
        request.dateRange = text("date_range");
        request.sheet = text("sheet");
        try {
            return analyze(request);
        } catch (const std::exception& e) {
            return failure(e.what());
        }
    };
    return info;
}

}  // namespace gaia
