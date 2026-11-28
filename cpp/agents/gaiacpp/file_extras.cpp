// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "file_extras.h"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cstdio>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <set>
#include <string>
#include <vector>

namespace gaia {

namespace fs = std::filesystem;

namespace {

json failed(const std::string& why) { return json{{"status", "error"}, {"error", why}}; }

std::string humanSize(std::uintmax_t bytes) {
    static const char* const units[] = {"B", "KB", "MB", "GB", "TB"};
    double value = static_cast<double>(bytes);
    int unit = 0;
    while (value >= 1024.0 && unit < 4) {
        value /= 1024.0;
        ++unit;
    }
    char text[32];
    std::snprintf(text, sizeof text, unit == 0 ? "%.0f %s" : "%.1f %s", value, units[unit]);
    return text;
}

std::string localTime(fs::file_time_type when) {
    const auto system = std::chrono::time_point_cast<std::chrono::system_clock::duration>(
        when - fs::file_time_type::clock::now() + std::chrono::system_clock::now());
    const std::time_t t = std::chrono::system_clock::to_time_t(system);
    std::tm local{};
#ifdef _WIN32
    localtime_s(&local, &t);
#else
    localtime_r(&t, &local);
#endif
    char text[32];
    std::strftime(text, sizeof text, "%Y-%m-%d %H:%M:%S", &local);
    return text;
}

bool looksLikeText(const std::string& extension) {
    static const std::set<std::string> text = {
        ".txt", ".md",  ".py",   ".js",  ".ts",  ".java", ".c",   ".cpp",  ".h",   ".json", ".xml", ".yaml", ".yml", ".csv",
        ".tsv", ".log", ".ini",  ".conf", ".sh", ".bat",  ".html", ".css", ".sql", ".toml", ".cfg", ".rst",  ".tex", ".go",
        ".rs",  ".hpp", ".cc",   ".tsx", ".jsx", ".mdx"};
    return text.count(extension) > 0;
}

} // namespace

ToolInfo listFilesTool() {
    ToolInfo info;
    info.name = "list_files";
    info.description = "List the files and folders directly inside a folder (not its subfolders). "
                       "Use file_search to look deeper or to match by name or content.";
    info.policy = ToolPolicy::ALLOW;
    info.parameters = {
        {"path", ToolParamType::STRING, false, "Folder to list (default: the current folder)"},
    };
    info.callback = [](const json& args) -> json {
        std::string path = args.contains("path") && args["path"].is_string() ? args["path"].get<std::string>() : "";
        if (path.empty()) path = ".";
        std::error_code ec;
        const fs::path dir = fs::u8path(path);
        if (!fs::exists(dir, ec)) return failed("Directory not found: " + path);
        if (!fs::is_directory(dir, ec)) return failed("Not a folder: " + path + ". Use get_file_info for a file.");
        std::vector<std::string> files, directories;
        fs::directory_iterator it(dir, ec);
        if (ec) return failed("Can't list " + path + ": " + ec.message());
        for (const fs::directory_iterator end; it != end; it.increment(ec)) {
            if (ec) return failed("Can't list " + path + ": " + ec.message());
            std::error_code kind;
            (it->is_directory(kind) ? directories : files).push_back(it->path().filename().u8string());
        }
        std::sort(files.begin(), files.end());
        std::sort(directories.begin(), directories.end());
        return json{{"status", "success"},
                    {"path", fs::absolute(dir, ec).lexically_normal().u8string()},
                    {"files", files},
                    {"directories", directories},
                    {"total", files.size() + directories.size()}};
    };
    return info;
}

ToolInfo getFileInfoTool(ToolCallback readFile) {
    ToolInfo info;
    info.name = "get_file_info";
    info.description = "Size, type and modified time of a file and, for a text file, its line count and "
                       "first 20 lines. Use it to size up a file before reading it.";
    info.policy = ToolPolicy::ALLOW;
    info.parameters = {
        {"file_path", ToolParamType::STRING, true, "Path to the file"},
    };
    info.callback = [readFile](const json& args) -> json {
        const std::string path =
            args.contains("file_path") && args["file_path"].is_string() ? args["file_path"].get<std::string>() : "";
        if (path.empty()) return failed("file_path is required");
        std::error_code ec;
        const fs::path file = fs::u8path(path);
        if (!fs::exists(file, ec)) return failed("File not found: " + path);
        if (!fs::is_regular_file(file, ec)) return failed("Path is not a file: " + path);
        const std::uintmax_t size = fs::file_size(file, ec);
        if (ec) return failed("Can't read the size of " + path + ": " + ec.message());
        std::string extension = file.extension().u8string();
        std::transform(extension.begin(), extension.end(), extension.begin(),
                       [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
        json out = {{"status", "success"},
                    {"file_name", file.filename().u8string()},
                    {"file_path", fs::absolute(file, ec).lexically_normal().u8string()},
                    {"file_size_bytes", size},
                    {"file_size", humanSize(size)},
                    {"extension", extension},
                    {"modified", localTime(fs::last_write_time(file, ec))},
                    {"is_text", looksLikeText(extension)}};
        if (!looksLikeText(extension)) return out;

        // Counting lines reads the whole file; past this size the count isn't worth the wait.
        static constexpr std::uintmax_t kCountLinesUpTo = 16 * 1024 * 1024;
        if (size <= kCountLinesUpTo) {
            std::ifstream in(file, std::ios::binary);
            std::size_t lines = 0;
            bool open = false;  // text after the last newline
            char buffer[65536];
            while (in.read(buffer, sizeof buffer) || in.gcount() > 0) {
                const std::streamsize got = in.gcount();
                lines += static_cast<std::size_t>(std::count(buffer, buffer + got, '\n'));
                open = buffer[got - 1] != '\n';
            }
            out["line_count"] = lines + (open ? 1 : 0);
        }
        // The same reader as file_read, so a file it refuses shows no preview here either.
        const json head = readFile(json{{"path", path}, {"start_line", 1}, {"end_line", 20}});
        if (head.is_object() && head.contains("content") && head["content"].is_string()) {
            out["preview"] = head["content"];
        } else if (head.is_object() && head.contains("error")) {
            out["preview_unavailable"] = head["error"];
        }
        return out;
    };
    return info;
}

} // namespace gaia
