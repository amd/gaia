// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/folder_tools.h"

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <map>
#include <stdexcept>
#include <string>
#include <system_error>
#include <utility>
#include <vector>

#include "gaia/file_tools.h"
#include "gaia/ignore.h"
#include "text_util.h"

#ifdef _WIN32
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#endif

namespace gaia {

namespace {

namespace fs = std::filesystem;

// Local time, to the minute; empty when the date cannot be read.
std::string modifiedOf(const fs::path& p) {
    std::error_code ec;
    const auto written = fs::last_write_time(p, ec);
    if (ec) return "";
    const auto onSystemClock = std::chrono::time_point_cast<std::chrono::system_clock::duration>(
        written - fs::file_time_type::clock::now() + std::chrono::system_clock::now());
    const std::time_t t = std::chrono::system_clock::to_time_t(onSystemClock);
    std::tm local{};
#ifdef _WIN32
    if (localtime_s(&local, &t) != 0) return "";
#else
    if (!localtime_r(&t, &local)) return "";
#endif
    char buf[32];
    return std::strftime(buf, sizeof buf, "%Y-%m-%d %H:%M", &local) ? buf : "";
}

std::string readableSize(std::uintmax_t bytes) {
    static const char* const units[] = {"B", "KB", "MB", "GB", "TB"};
    double value = static_cast<double>(bytes);
    size_t unit = 0;
    while (value >= 1024.0 && unit + 1 < sizeof units / sizeof *units) {
        value /= 1024.0;
        ++unit;
    }
    char buf[32];
    std::snprintf(buf, sizeof buf, unit == 0 ? "%.0f %s" : "%.1f %s", value, units[unit]);
    return buf;
}

// A folder reached through a link (or a Windows junction) can lead out of the folder or loop.
bool isFolderLink(const fs::directory_entry& entry) {
    std::error_code ec;
    if (fs::is_symlink(entry.symlink_status(ec)) || ec) return true;
#ifdef _WIN32
    // By the link's own tag: not every toolchain reports or resolves a junction. A cloud-synced
    // folder is a reparse point too and is an ordinary folder here.
    WIN32_FIND_DATAW found;
    const HANDLE h = FindFirstFileW(entry.path().c_str(), &found);
    if (h == INVALID_HANDLE_VALUE) return true;
    FindClose(h);
    if ((found.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0 &&
        (found.dwReserved0 == IO_REPARSE_TAG_MOUNT_POINT || found.dwReserved0 == IO_REPARSE_TAG_SYMLINK)) {
        return true;
    }
#endif
    return false;
}

bool hiddenName(const std::string& name) { return !name.empty() && name[0] == '.'; }

struct Entry {
    std::string name;
    bool folder = false;
    bool link = false;
    std::uintmax_t size = 0;
    fs::file_time_type written{};
    fs::path path;
};

// One folder's entries; an entry that cannot be read is left out, a folder that cannot throws.
std::vector<Entry> entriesOf(const fs::path& dir) {
    std::error_code ec;
    fs::directory_iterator it(dir, fs::directory_options::skip_permission_denied, ec);
    if (ec) throw std::runtime_error("Cannot list " + dir.u8string() + ": " + ec.message());
    std::vector<Entry> out;
    for (; it != fs::directory_iterator(); it.increment(ec)) {
        if (ec) break;
        Entry e;
        e.path = it->path();
        e.name = e.path.filename().u8string();
        std::error_code one;
        e.folder = it->is_directory(one) && !one;
        e.link = e.folder && isFolderLink(*it);
        one.clear();
        if (!e.folder) {
            e.size = it->file_size(one);
            if (one) e.size = 0;
        }
        one.clear();
        e.written = it->last_write_time(one);
        out.push_back(std::move(e));
    }
    return out;
}

// A folder argument resolved, or an error result in `error`.
bool folderArg(const json& args, fs::path& dir, std::string& shown, json& error) {
    shown = args.contains("path") && args["path"].is_string() ? args["path"].get<std::string>() : std::string(".");
    if (shown.empty()) shown = ".";
    dir = fs::u8path(shown);
    std::error_code ec;
    if (!fs::exists(dir, ec) || ec) {
        error = json{{"error", "Path does not exist: " + shown}};
        return false;
    }
    if (!fs::is_directory(dir, ec) || ec) {
        error = json{{"error", "Not a folder: " + shown + ". Use file_info for one file."}};
        return false;
    }
    return true;
}

int intArg(const json& args, const char* key, int fallback, int low, int high) {
    if (!args.contains(key) || !args[key].is_number_integer()) return fallback;
    return static_cast<int>((std::max)(static_cast<long long>(low),
                                       (std::min)(static_cast<long long>(high), args[key].get<long long>())));
}

bool flagArg(const json& args, const char* key) { return args.contains(key) && args[key].is_boolean() && args[key].get<bool>(); }

std::string textArg(const json& args, const char* key) {
    return args.contains(key) && args[key].is_string() ? args[key].get<std::string>() : std::string();
}

json doBrowse(const json& args) {
    try {
        fs::path dir;
        std::string shown;
        json error;
        if (!folderArg(args, dir, shown, error)) return error;
        const std::string sortBy = textArg(args, "sort_by").empty() ? "name" : detail::lowerAscii(textArg(args, "sort_by"));
        if (sortBy != "name" && sortBy != "size" && sortBy != "modified" && sortBy != "type") {
            return json{{"error", "sort_by must be name, size, modified or type, not '" + sortBy + "'."}};
        }
        std::string ext = detail::lowerAscii(textArg(args, "filter_type"));
        if (!ext.empty() && ext[0] == '.') ext.erase(0, 1);
        const bool showHidden = flagArg(args, "show_hidden");
        const int maxItems = intArg(args, "max_items", 50, 1, 500);

        std::vector<Entry> entries;
        int folders = 0;
        int files = 0;
        for (auto& e : entriesOf(dir)) {
            if (!showHidden && hiddenName(e.name)) continue;
            if (!ext.empty()) {
                // A type filter is about files; folders would only pad the list.
                if (e.folder) continue;
                std::string own = detail::lowerAscii(e.path.extension().u8string());
                if (!own.empty()) own.erase(0, 1);
                if (own != ext) continue;
            }
            ++(e.folder ? folders : files);
            entries.push_back(std::move(e));
        }
        const auto byName = [](const Entry& a, const Entry& b) { return detail::lowerAscii(a.name) < detail::lowerAscii(b.name); };
        std::stable_sort(entries.begin(), entries.end(), [&](const Entry& a, const Entry& b) {
            if (a.folder != b.folder) return a.folder;
            if (sortBy == "size" && a.size != b.size) return a.size > b.size;
            if (sortBy == "modified" && a.written != b.written) return a.written > b.written;
            if (sortBy == "type") {
                const std::string x = detail::lowerAscii(a.path.extension().u8string());
                const std::string y = detail::lowerAscii(b.path.extension().u8string());
                if (x != y) return x < y;
            }
            return byName(a, b);
        });

        json items = json::array();
        for (const auto& e : entries) {
            if (static_cast<int>(items.size()) >= maxItems) break;
            json item = {{"name", e.name}, {"type", e.folder ? "folder" : "file"}, {"modified", modifiedOf(e.path)}};
            if (!e.folder) {
                item["size"] = e.size;
                item["size_text"] = readableSize(e.size);
            }
            if (e.link) item["link"] = true;
            items.push_back(std::move(item));
        }
        std::error_code ec;
        const fs::path full = fs::weakly_canonical(dir, ec);
        return json{{"path", ec ? shown : full.generic_u8string()},
                    {"items", std::move(items)},
                    {"total", folders + files},
                    {"folders", folders},
                    {"files", files}};
    } catch (const std::exception& e) {
        return json{{"error", std::string("browse_directory failed: ") + e.what()}};
    }
}

struct TreeWalk {
    int maxDepth = 3;
    bool showSizes = false;
    bool dirsOnly = false;
    bool showHidden = false;
    std::string include;
    std::string exclude;
    std::string out;
    int folders = 0;
    int files = 0;
    int drawn = 0;
    int left = 0;  // entries past the limit, counted and not drawn
    int unreadable = 0;

    void line(const std::string& prefix, bool last, const std::string& text) {
        out += prefix + (last ? "`-- " : "|-- ") + text + "\n";
        ++drawn;
    }

    void walk(const fs::path& dir, const std::string& prefix, int depth) {
        std::vector<Entry> entries;
        try {
            entries = entriesOf(dir);
        } catch (const std::exception&) {
            ++unreadable;
            return;
        }
        std::vector<Entry> kept;
        for (auto& e : entries) {
            if (!showHidden && hiddenName(e.name)) continue;
            if (e.name == ".git") continue;
            if (!exclude.empty() && globMatch(exclude, e.name)) continue;
            if (!e.folder && (dirsOnly || (!include.empty() && !globMatch(include, e.name)))) continue;
            kept.push_back(std::move(e));
        }
        std::sort(kept.begin(), kept.end(), [](const Entry& a, const Entry& b) {
            if (a.folder != b.folder) return a.folder;
            return detail::lowerAscii(a.name) < detail::lowerAscii(b.name);
        });
        for (size_t i = 0; i < kept.size(); ++i) {
            const Entry& e = kept[i];
            if (drawn >= FolderTools::kTreeMaxEntries) {
                left += static_cast<int>(kept.size() - i);
                return;
            }
            const bool last = i + 1 == kept.size();
            ++(e.folder ? folders : files);
            if (!e.folder) {
                line(prefix, last, showSizes ? e.name + " (" + readableSize(e.size) + ")" : e.name);
                continue;
            }
            line(prefix, last, e.name + (e.link ? "/ (link, not entered)" : "/"));
            if (!e.link && depth < maxDepth) walk(e.path, prefix + (last ? "    " : "|   "), depth + 1);
        }
    }
};

json doTree(const json& args) {
    try {
        fs::path dir;
        std::string shown;
        json error;
        if (!folderArg(args, dir, shown, error)) return error;
        TreeWalk w;
        w.maxDepth = intArg(args, "max_depth", 3, 1, 10);
        w.showSizes = flagArg(args, "show_sizes");
        w.dirsOnly = flagArg(args, "dirs_only");
        w.showHidden = flagArg(args, "show_hidden");
        w.include = textArg(args, "include_pattern");
        w.exclude = textArg(args, "exclude_pattern");
        if (w.include.size() > 256 || w.exclude.size() > 256) {
            return json{{"error", "include_pattern and exclude_pattern are limited to 256 bytes each."}};
        }
        std::error_code ec;
        const fs::path full = fs::weakly_canonical(dir, ec);
        const std::string root = ec ? shown : full.generic_u8string();
        w.out = root + "\n";
        w.walk(dir, "", 1);
        json result = {{"path", root},
                       {"tree", w.out},
                       {"folders", w.folders},
                       {"files", w.files},
                       {"truncated", w.left > 0}};
        if (w.left > 0) {
            result["not_shown"] = w.left;
            result["note"] = "The tree stops at " + std::to_string(FolderTools::kTreeMaxEntries) +
                             " entries. Call tree on a subfolder, lower max_depth, or pass dirs_only.";
        }
        if (w.unreadable > 0) result["unreadable_folders"] = w.unreadable;
        return result;
    } catch (const std::exception& e) {
        return json{{"error", std::string("tree failed: ") + e.what()}};
    }
}

std::uint32_t be32(const unsigned char* p) {
    return (std::uint32_t(p[0]) << 24) | (std::uint32_t(p[1]) << 16) | (std::uint32_t(p[2]) << 8) | p[3];
}

// Width and height from a PNG, GIF or JPEG header; false for anything else or a cut-off file.
bool imageSize(const fs::path& p, int& width, int& height, std::string& format) {
    std::ifstream in(p, std::ios::binary);
    if (!in) return false;
    unsigned char head[26] = {};
    in.read(reinterpret_cast<char*>(head), sizeof head);
    const std::streamsize got = in.gcount();
    static const unsigned char kPng[8] = {0x89, 'P', 'N', 'G', 0x0D, 0x0A, 0x1A, 0x0A};
    if (got >= 24 && std::equal(kPng, kPng + 8, head)) {
        width = static_cast<int>(be32(head + 16));
        height = static_cast<int>(be32(head + 20));
        format = "PNG";
        return true;
    }
    if (got >= 10 && head[0] == 'G' && head[1] == 'I' && head[2] == 'F' && head[3] == '8') {
        width = head[6] | (head[7] << 8);
        height = head[8] | (head[9] << 8);
        format = "GIF";
        return true;
    }
    if (got < 4 || head[0] != 0xFF || head[1] != 0xD8) return false;
    in.clear();
    in.seekg(2);
    // Walk the segments to the first start-of-frame; a cap keeps a damaged file from a long scan.
    for (int segments = 0; segments < 512; ++segments) {
        unsigned char m[4];
        if (!in.read(reinterpret_cast<char*>(m), 4) || m[0] != 0xFF) return false;
        const unsigned marker = m[1];
        const unsigned length = (unsigned(m[2]) << 8) | m[3];
        if (length < 2) return false;
        const bool frame = marker >= 0xC0 && marker <= 0xCF && marker != 0xC4 && marker != 0xC8 && marker != 0xCC;
        if (frame) {
            unsigned char f[5];
            if (!in.read(reinterpret_cast<char*>(f), 5)) return false;
            height = (f[1] << 8) | f[2];
            width = (f[3] << 8) | f[4];
            format = "JPEG";
            return true;
        }
        in.seekg(static_cast<std::streamoff>(length) - 2, std::ios::cur);
    }
    return false;
}

json fileDetails(const fs::path& p, const std::string& shown) {
    std::error_code ec;
    const std::uintmax_t size = fs::file_size(p, ec);
    if (ec) return json{{"error", "Cannot read the size of " + shown + ": " + ec.message()}};
    json out = {{"path", fs::weakly_canonical(p, ec).generic_u8string()},
                {"type", "file"},
                {"name", p.filename().u8string()},
                {"extension", detail::lowerAscii(p.extension().u8string())},
                {"size", size},
                {"size_text", readableSize(size)},
                {"modified", modifiedOf(p)}};
    int width = 0;
    int height = 0;
    std::string format;
    if (imageSize(p, width, height, format)) {
        out["kind"] = "image";
        out["image"] = {{"format", format}, {"width", width}, {"height", height}};
        return out;
    }
    std::ifstream in(p, std::ios::binary);
    if (!in) {
        out["kind"] = "unreadable";
        return out;
    }
    std::string head(8192, '\0');
    in.read(&head[0], static_cast<std::streamsize>(head.size()));
    head.resize(static_cast<size_t>(in.gcount()));
    const TextKind kind = textKind(head);
    if (kind == TextKind::Binary) {
        out["kind"] = "binary";
        return out;
    }
    out["kind"] = "text";
    out["encoding"] = kind == TextKind::Utf8 ? "utf-8" : kind == TextKind::Utf16 ? "utf-16" : "legacy";
    // Counting lines reads the whole file, so a very large one is described without it.
    constexpr std::uintmax_t kMaxCountedBytes = 64u * 1024u * 1024u;
    if (kind == TextKind::Utf8 && size <= kMaxCountedBytes) {
        in.clear();
        in.seekg(0);
        long long lines = 0;
        char last = '\n';
        char buf[65536];
        while (in.read(buf, sizeof buf) || in.gcount() > 0) {
            const std::streamsize n = in.gcount();
            lines += std::count(buf, buf + n, '\n');
            last = buf[n - 1];
        }
        if (size > 0 && last != '\n') ++lines;
        out["lines"] = lines;
    }
    return out;
}

json folderDetails(const fs::path& dir) {
    std::error_code ec;
    json out = {{"path", fs::weakly_canonical(dir, ec).generic_u8string()},
                {"type", "folder"},
                {"name", dir.filename().u8string()},
                {"modified", modifiedOf(dir)}};
    int directFolders = 0;
    int directFiles = 0;
    for (const auto& e : entriesOf(dir)) ++(e.folder ? directFolders : directFiles);
    out["items"] = directFolders + directFiles;
    out["folders"] = directFolders;
    out["files"] = directFiles;

    std::uintmax_t total = 0;
    long long allFiles = 0;
    int seen = 0;
    bool partial = false;
    std::map<std::string, long long> byExt;
    ec.clear();
    for (auto it = fs::recursive_directory_iterator(dir, fs::directory_options::skip_permission_denied, ec);
         !ec && it != fs::recursive_directory_iterator(); it.increment(ec)) {
        if (++seen > FolderTools::kInfoMaxEntries) {
            partial = true;
            break;
        }
        std::error_code one;
        // The entry's cached kind can call a junction neither a folder nor a link, and still walk into it.
        const fs::file_status status = fs::status(it->path(), one);
        if (one || fs::is_directory(status)) {
            if (one || isFolderLink(*it) || it->path().filename() == ".git") it.disable_recursion_pending();
            continue;
        }
        if (!fs::is_regular_file(status)) continue;
        const std::uintmax_t size = it->file_size(one);
        if (!one) total += size;
        ++allFiles;
        std::string ext = detail::lowerAscii(it->path().extension().u8string());
        ++byExt[ext.empty() ? "(none)" : ext];
    }
    out["all_files"] = allFiles;
    out["total_size"] = total;
    out["total_size_text"] = readableSize(total);
    if (partial || ec) {
        out["partial"] = true;
        out["note"] = "The totals cover the first " + std::to_string(FolderTools::kInfoMaxEntries) +
                      " entries only; this folder holds more.";
    }
    std::vector<std::pair<std::string, long long>> ranked(byExt.begin(), byExt.end());
    std::stable_sort(ranked.begin(), ranked.end(), [](const auto& a, const auto& b) { return a.second > b.second; });
    json types = json::array();
    for (size_t i = 0; i < ranked.size() && i < 10; ++i) {
        types.push_back({{"extension", ranked[i].first}, {"files", ranked[i].second}});
    }
    out["file_types"] = std::move(types);
    return out;
}

json doFileInfo(const json& args) {
    try {
        const std::string shown = textArg(args, "path");
        if (shown.empty()) return json{{"error", "path is required"}};
        const fs::path p = fs::u8path(shown);
        std::error_code ec;
        if (!fs::exists(p, ec) || ec) return json{{"error", "Path does not exist: " + shown}};
        if (fs::is_directory(p, ec) && !ec) return folderDetails(p);
        if (!fs::is_regular_file(p, ec) || ec) return json{{"error", "Not a file or a folder: " + shown}};
        return fileDetails(p, shown);
    } catch (const std::exception& e) {
        return json{{"error", std::string("file_info failed: ") + e.what()}};
    }
}

}  // namespace

void FolderTools::registerAll(ToolRegistry& registry) {
    registry.registerTool(browseDirectory());
    registry.registerTool(tree());
    registry.registerTool(fileInfo());
}

ToolInfo FolderTools::browseDirectory() {
    ToolInfo info;
    info.name = "browse_directory";
    info.description =
        "List one folder: each entry's name, whether it is a file or a folder, its size and when it last "
        "changed. Folders come first. Use it to see what a folder holds; use file_search to look through "
        "subfolders, and tree for the whole layout.";
    info.policy = ToolPolicy::ALLOW;
    info.onDemand = true;
    info.parameters = {
        {"path", ToolParamType::STRING, false, "Folder to list (default: the current folder)"},
        {"show_hidden", ToolParamType::BOOLEAN, false, "Include names that start with a dot (default: false)"},
        {"sort_by", ToolParamType::STRING, false, "name, size, modified or type (default: name)"},
        {"filter_type", ToolParamType::STRING, false, "Only files with this extension, e.g. 'pdf'"},
        {"max_items", ToolParamType::INTEGER, false, "Most entries to return, 1 to 500 (default: 50)"},
    };
    info.callback = doBrowse;
    return info;
}

ToolInfo FolderTools::tree() {
    ToolInfo info;
    info.name = "tree";
    info.description =
        "Draw a folder and its subfolders as a text tree, to understand how a project or folder is laid "
        "out. Hidden names and .git are left out, a folder link is named but not entered, and the tree "
        "stops at 400 entries.";
    info.policy = ToolPolicy::ALLOW;
    info.onDemand = true;
    info.parameters = {
        {"path", ToolParamType::STRING, false, "Folder to draw (default: the current folder)"},
        {"max_depth", ToolParamType::INTEGER, false, "Levels to draw, 1 to 10 (default: 3)"},
        {"show_sizes", ToolParamType::BOOLEAN, false, "Show each file's size (default: false)"},
        {"include_pattern", ToolParamType::STRING, false, "Only files whose name matches this glob, e.g. '*.py'"},
        {"exclude_pattern", ToolParamType::STRING, false,
         "Leave out files and folders whose name matches this glob, e.g. 'node_modules'"},
        {"dirs_only", ToolParamType::BOOLEAN, false, "Draw folders only (default: false)"},
        {"show_hidden", ToolParamType::BOOLEAN, false, "Include names that start with a dot (default: false)"},
    };
    info.callback = doTree;
    return info;
}

ToolInfo FolderTools::fileInfo() {
    ToolInfo info;
    info.name = "file_info";
    info.description =
        "Describe one file or folder without reading it out. A file: size, last change, whether it is "
        "text, binary or an image, the line count of a text file, and the width and height of a PNG, GIF "
        "or JPEG. A folder: how many entries it holds, its total size and its commonest file types.";
    info.policy = ToolPolicy::ALLOW;
    info.onDemand = true;
    info.parameters = {
        {"path", ToolParamType::STRING, true, "The file or folder to describe"},
    };
    info.callback = doFileInfo;
    return info;
}

}  // namespace gaia
