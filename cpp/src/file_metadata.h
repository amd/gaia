// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <algorithm>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <map>
#include <string_view>
#include <vector>
#include <sys/stat.h>

#include "gaia/file_tools.h"
#include "gaia/visible_text.h"
#include "pdf_text.h"
#include "text_util.h"

namespace gaia::metadata {

// Record boundaries are outside quotes. Do not count a newline inside a field as a row.
inline void table(json& result, const std::string& text, char separator) {
    size_t records = 0;
    std::vector<std::string> columns;
    std::string field;
    bool quoted = false, nonempty = false, start = true;
    for (size_t i = 0; i <= text.size(); ++i) {
        char c = i == text.size() ? '\n' : text[i];
        if (c == '"') {
            if (quoted && i + 1 < text.size() && text[i + 1] == '"') ++i;
            else if (quoted || start) {
                quoted = !quoted;
                nonempty = true;
                start = false;
                continue;
            }
        }
        if (!quoted && (c == separator || c == '\r' || c == '\n')) {
            if (c == separator) nonempty = true;
            if (records == 0 && nonempty) {
                if (columns.size() >= 256 || i > 8192) {
                    result["table_notice"] = "Header exceeds 256 columns or 8192 bytes";
                    return;
                }
                columns.push_back(field);
                field.clear();
            }
            if (c != separator && nonempty) {
                ++records;
                nonempty = false;
            }
            start = true;
            continue;
        }
        if (!records && field.size() >= 8192) {
            result["table_notice"] = "Header exceeds 8192 bytes";
            return;
        }
        if (!records) field += c;
        nonempty = true;
        start = false;
    }
    if (quoted) {
        result["table_notice"] = "Unclosed quoted field";
    } else if (records) {
        result["columns"] = columns;
        result["data_rows"] = records - 1;
    }
}

inline bool dimensions(json& result, const std::string& raw) {
    const auto* p = reinterpret_cast<const unsigned char*>(raw.data());
    auto be16 = [p](size_t offset) { return unsigned(p[offset]) * 256 + p[offset + 1]; };
    auto be32 = [be16](size_t offset) { return (be16(offset) << 16) | be16(offset + 2); };
    if (raw.size() >= 24 && raw.compare(0, 8, "\x89PNG\r\n\x1a\n") == 0 && raw.compare(12, 4, "IHDR") == 0) {
        result["mime_type"] = "image/png";
        result["width"] = be32(16);
        result["height"] = be32(20);
    } else if (raw.size() >= 10 && (raw.compare(0, 6, "GIF87a") == 0 || raw.compare(0, 6, "GIF89a") == 0)) {
        result["mime_type"] = "image/gif";
        result["width"] = unsigned(p[7]) * 256 + p[6];
        result["height"] = unsigned(p[9]) * 256 + p[8];
    } else if (raw.size() >= 3 && p[0] == 255 && p[1] == 216 && p[2] == 255) {
        result["mime_type"] = "image/jpeg";
        for (size_t i = 2; i + 3 < raw.size() && p[i] == 255;) {
            if (p[i + 1] == 255) { ++i; continue; }
            const auto marker = p[i + 1];
            const auto len = be16(i + 2);
            if (len < 2 || i + 2 + len > raw.size() || marker == 0xda) break;
            if (marker >= 0xc0 && marker <= 0xcf && marker != 0xc4 && marker != 0xc8 && marker != 0xcc && len >= 7) {
                result["height"] = be16(i + 5);
                result["width"] = be16(i + 7);
                return true;
            }
            i += 2 + len;
        }
        result["image_notice"] = "No complete JPEG frame header in the inspected bytes";
    } else {
        return false;
    }
    return true;
}

// Parse a severity field at the beginning of a line or after a timestamp.
// Count only explicit component labels. Colons in times or in the message
// itself do not identify the component. Keep storage and the result bounded.
inline void logCounts(json& result, std::string_view text) {
    struct Level {
        size_t lines = 0, unlabeled = 0;
        std::map<std::string, size_t> components;
    };
    std::map<std::string_view, Level> levels;
    size_t unknown = 0, labels = 0;
    auto word = [](std::string_view& line) {
        line.remove_prefix((std::min)(line.find_first_not_of(" \t"), line.size()));
        const auto first = line.substr(0, line.find_first_of(" \t\r"));
        line.remove_prefix(first.size());
        return first;
    };
    while (!text.empty()) {
        auto line = text.substr(0, text.find('\n'));
        text.remove_prefix(line.size() + (line.size() < text.size()));
        auto field = word(line);
        for (int i = 0; i < 2 && !field.empty(); ++i) {
            auto date = field;
            if (date.front() == '[') date.remove_prefix(1);
            if (date.empty() || date.front() < '0' || date.front() > '9' ||
                date.find_first_of("-:/") == std::string_view::npos) break;
            field = word(line);
        }
        if (field.size() >= 2 && field.front() == '[' && field.back() == ']')
            field = field.substr(1, field.size() - 2);
        if (field != "TRACE" && field != "DEBUG" && field != "INFO" && field != "NOTICE" && field != "WARN" &&
            field != "WARNING" && field != "ERROR" && field != "CRITICAL" && field != "FATAL") {
            ++unknown;
            continue;
        }
        auto& group = levels[field];
        ++group.lines;
        auto name = word(line);
        if (name.size() > 1 && name.back() == ':') name.remove_suffix(1);
        else if (name.size() > 2 && name.front() == '[' && name.back() == ']') name = name.substr(1, name.size() - 2);
        else name = {};
        constexpr std::string_view letters = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ";
        if (name.empty() || name.size() > 64 || letters.find(name.front()) == std::string_view::npos ||
            name.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-") !=
                std::string_view::npos) {
            ++group.unlabeled;
        } else if (labels <= 32) {
            auto [entry, inserted] = group.components.try_emplace(std::string(name), 0);
            if (inserted) ++labels;
            ++entry->second;
        }
    }
    if (levels.empty()) return;
    json counts = json::object();
    for (const auto& [name, group] : levels) {
        auto& row = counts[std::string(name)];
        row["lines"] = group.lines;
        if (labels <= 32 && !group.components.empty()) row["components"] = group.components;
        if (group.unlabeled) row["unlabeled"] = group.unlabeled;
    }
    result["log_summary"] = {{"levels", std::move(counts)}, {"unparsed_lines", unknown}};
    if (labels > 32) result["log_summary"]["notice"] = "Too many labels. Component counts omitted.";
}

inline bool hasPdfHeader(std::string_view bytes) {
    // A note can quote a PDF header. Allow only a UTF-8 BOM and whitespace before it.
    const auto start = bytes.substr(0, 3) == "\xef\xbb\xbf" ? 3 : 0;
    const auto at = bytes.substr(0, 1024).find_first_not_of(" \t\r\n\f", start);
    return at != std::string_view::npos && bytes.substr(at, 5) == "%PDF-";
}

// Metadata is a preview, never an edit anchor. Called after file_read's access checks.
inline json inspect(const std::string& path, std::ifstream& input) {
    const auto file = std::filesystem::u8path(path);
#ifdef _WIN32
    struct _stat64 st {};
    const bool ok = ::_wstat64(file.c_str(), &st) == 0;
#else
    struct stat st {};
    const bool ok = ::stat(file.c_str(), &st) == 0;
#endif
    if (!ok || st.st_size < 0) return {{"error", "Cannot inspect " + path}};
    const auto size = static_cast<uint64_t>(st.st_size);
    const auto ext = detail::lowerAscii(file.extension().u8string());
    static const std::map<std::string, std::string> types = {
        {".txt","text/plain"}, {".md","text/markdown"}, {".csv","text/csv"}, {".tsv","text/tab-separated-values"},
        {".html","text/html"}, {".json","application/json"}, {".xml","application/xml"}, {".py","text/x-python"},
        {".pdf","application/pdf"}, {".zip","application/zip"}, {".webp","image/webp"},
        {".xlsx","application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"},
        {".docx","application/vnd.openxmlformats-officedocument.wordprocessingml.document"},
        {".pptx","application/vnd.openxmlformats-officedocument.presentationml.presentation"}
    };
    const auto type = types.find(ext);
    json result = {{"status", "success"}, {"path", path}, {"name", file.filename().u8string()},
                   {"extension", ext}, {"size_bytes", size}, {"modified_unix", st.st_mtime},
                   {"mime_type", type == types.end() ? "application/octet-stream" : type->second}};
#ifdef _WIN32
    result["created_unix"] = st.st_ctime;
#else
    result["changed_unix"] = st.st_ctime;
#endif
    constexpr uint64_t limit = 8 * 1024 * 1024;
    std::string raw(static_cast<size_t>(size > limit ? 8192 : size), '\0');
    if (!input.read(raw.data(), static_cast<std::streamsize>(raw.size()))) return {{"error", "Read failed: " + path}};
    if (size > limit) result["notice"] = "Above 8 MiB. Only the first 8192 bytes were inspected.";
    if (dimensions(result, raw)) return result;
    if (hasPdfHeader(raw)) {
        result["mime_type"] = "application/pdf";
        if (size <= limit) {
            try {
                std::vector<int> damaged, partlyRead;
                const auto pages = detail::pdfText(raw, limit, &damaged, &partlyRead);
                result["pages"] = std::count(pages.begin(), pages.end(), '\f');
                if (!damaged.empty()) result["pages_damaged"] = detail::pageRanges(damaged);
                if (!partlyRead.empty()) result["pages_partly_read"] = detail::pageRanges(partlyRead);
            } catch (const std::runtime_error& e) {
                result["pdf_notice"] = e.what();
            }
        }
        return result;
    }
    const auto kind = textKind(raw.substr(0, 8192));
    if (kind == TextKind::Binary) return result;
    auto text = decodeLegacyText(raw);
    if (kind == TextKind::LegacyEncoding && text == raw) {
        result["encoding"] = "unknown";
        return result;
    }
    result["encoding"] = kind == TextKind::Utf16 ? "UTF-16" : kind == TextKind::Utf8 ? "UTF-8" : "Windows-1252";
    if (text.compare(0, 3, "\xef\xbb\xbf") == 0) text.erase(0, 3);
    if (type == types.end() || (ext == ".pdf" && size > 0)) result["mime_type"] = "text/plain";
    size_t end = 0;
    while (end < text.size() && end < 1024) {
        const auto unit = decodeUtf8At(text, end);
        if (!unit.second || end + unit.second > 1024) break;
        end += unit.second;
    }
    result["preview"] = text.substr(0, end);
    result["preview_truncated"] = end < text.size() || size > limit;
    if (size <= limit) {
        result["lines"] = std::count(text.begin(), text.end(), '\n') + (!text.empty() && text.back() != '\n');
        if (ext == ".csv" || ext == ".tsv") table(result, text, ext == ".csv" ? ',' : '\t');
        if (ext == ".log") logCounts(result, text);
    }
    return result;
}

}  // namespace gaia::metadata
