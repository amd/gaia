// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <algorithm>
#include <cstdio>
#include <list>
#include <memory>
#include <set>
#include <tuple>
#include <vector>

#include "gaia/file_tools.h"
#include "gaia/ignore.h"
#include "gaia/process.h"
#include "gaia/utf8.h"
#include "win_utf8.h"

#ifndef _WIN32
#include <sys/stat.h>
#endif

namespace fs = std::filesystem;

namespace gaia {
namespace {

using Name = fs::path::string_type;
using Size = std::uintmax_t;

std::string shown(const fs::path& path) {
#ifdef _WIN32
    return detail::narrow(path.native());
#else
    return cleanUtf8(path.native());
#endif
}

// Calls `each(name, isFolder, bytes)` for what is in `dir` until it returns false. Links and other drives are left
// out, and so is a folder only the cloud holds; a cloud file not stored here is 0 bytes. False when `dir` can't be read.
template <typename Each>
bool listFolder(const fs::path& dir, const Each& each) {
    bool more = true;
#ifdef _WIN32
    constexpr DWORD kRecall = 0x00440000;  // FILE_ATTRIBUTE_RECALL_ON_OPEN and _ON_DATA_ACCESS
    WIN32_FIND_DATAW data;
    const HANDLE find = FindFirstFileExW((dir / L"*").c_str(), FindExInfoBasic, &data, FindExSearchNameMatch, nullptr,
                                         FIND_FIRST_EX_LARGE_FETCH);
    if (find == INVALID_HANDLE_VALUE) return false;
    do {
        const Name name = data.cFileName;
        const DWORD is = data.dwFileAttributes;
        const bool folder = is & FILE_ATTRIBUTE_DIRECTORY;
        const bool link = (is & FILE_ATTRIBUTE_REPARSE_POINT) && IsReparseTagNameSurrogate(data.dwReserved0);
        if (link || name == L"." || name == L".." || (folder && (is & kRecall))) continue;
        const Size size = (Size(data.nFileSizeHigh) << 32) | data.nFileSizeLow;
        more = each(name, folder, is & (kRecall | FILE_ATTRIBUTE_OFFLINE) ? 0 : size);
    } while (more && FindNextFileW(find, &data));
    const bool whole = !more || GetLastError() == ERROR_NO_MORE_FILES;
    FindClose(find);
    return whole;
#else
    struct stat here {}, is {};
    std::error_code ec;
    if (lstat(dir.c_str(), &here) != 0) return false;
    for (fs::directory_iterator it(dir, ec), end; more && !ec && it != end; it.increment(ec)) {
        const fs::path& path = it->path();
        if (lstat(path.c_str(), &is) != 0 || !(S_ISDIR(is.st_mode) || S_ISREG(is.st_mode))) continue;
#ifdef __APPLE__
        // "/" opens onto the Data volume, a drive of its own that is also mounted below here.
        if (path == "/System/Volumes" || path == "/Volumes") continue;
        if (S_ISDIR(is.st_mode) && (is.st_flags & 0x40000000)) continue;  // SF_DATALESS
#else
        if (S_ISDIR(is.st_mode) && is.st_dev != here.st_dev) continue;
#endif
        more = each(path.filename().native(), S_ISDIR(is.st_mode), (std::min)(Size(is.st_size), Size(is.st_blocks) * 512));
    }
    return !ec;
#endif
}

struct Folder {
    Folder* up = nullptr;  // null for the folder scanned
    Name name;
    bool listed = false;
    std::list<std::unique_ptr<Folder>> open;  // subfolders not counted yet, the next one to read last
    Size bytes = 0, largest = 0;  // `largest` is its largest subfolder
    bool partial = false;

    fs::path under(const fs::path& root) const {
        std::vector<const Name*> names;
        for (const Folder* f = this; f->up; f = f->up) names.push_back(&f->name);
        fs::path path = root;
        for (auto name = names.rbegin(); name != names.rend(); ++name) path /= **name;
        return path;
    }
};

std::string sizeText(Size bytes) {
    const double mb = static_cast<double>(bytes) / (1024.0 * 1024.0);
    char text[40];
    std::snprintf(text, sizeof text, mb >= 1024 ? "%.1f GB" : "%.2f MB", mb >= 1024 ? mb / 1024 : mb);
    return text;
}

// The largest few: size, path, and whether part of it was not read.
struct Largest : std::set<std::tuple<Size, std::string, bool>> {
    void offer(size_t most, Size bytes, const fs::path& dir, const Name& name, bool partial) {
        if (bytes == 0 || (size() >= most && bytes <= std::get<0>(*begin()))) return;
        emplace(bytes, shown(name.empty() ? dir : dir / name), partial);
        if (size() > most) erase(begin());
    }
    json listed() const {
        json rows = json::array();
        for (auto row = rbegin(); row != rend(); ++row) {
            rows.push_back({{"path", std::get<1>(*row)}, {"size", sizeText(std::get<0>(*row))}});
            if (std::get<2>(*row)) rows.back()["at_least"] = true;
        }
        return rows;
    }
};

}  // namespace

json FileIOTools::diskUsage(const fs::path& root, const std::string& pattern, std::chrono::milliseconds limit, size_t rows) {
    constexpr size_t kFairLevels = 6, kWide = 20000, kMostWaiting = 300000, kNamed = 8, kUnread = 20;
    const auto deadline = std::chrono::steady_clock::now() + limit;
    fs::path opened = root;
#ifdef _WIN32
    const Name native = fs::path(root).make_preferred().native();
    if (native.rfind(L"\\\\", 0) != 0) opened = L"\\\\?\\" + native;  // opens a path of any length
#endif
    Folder top;
    size_t waiting = 1;
    Largest folders, files;
    Size total = 0, fileCount = 0, refused = 0, seen = 0;
    std::set<std::string> refusedNames;
    std::vector<std::pair<Size, std::string>> cut;  // the parts of `root` not fully read, and what was counted of each
    bool stopped = false, late = false;
    const auto ended = [&] {
        if (!stopped && !late) stopped = CommandCancelScope::requested();
        late = late || std::chrono::steady_clock::now() >= deadline;
        return stopped || late;
    };

    while (!top.listed || !top.open.empty()) {
        // Neighbours take turns, so one branch full of small files can't hide a larger one. Once many wait, the
        // deeper levels finish one folder at a time instead, which keeps the list short.
        Folder* folder = &top;
        for (size_t level = 0; folder->listed; ++level) {
            auto& open = folder->open;
            if (level < kFairLevels || waiting < kWide) open.splice(open.end(), open, open.begin());
            folder = open.back().get();
        }
        folder->listed = true;
        --waiting;
        const fs::path named = folder->under(root);
        const bool read = ended() || listFolder(folder->under(opened), [&](const Name& name, bool isFolder, Size bytes) {
            if (++seen % 512 == 0 && ended()) return false;
            if (isFolder && waiting >= kMostWaiting) {
                folder->partial = true;
            } else if (isFolder) {
                folder->open.push_back(std::make_unique<Folder>());
                folder->open.back()->up = folder;
                folder->open.back()->name = name;
                ++waiting;
            } else if (pattern == "*" || globMatch(pattern, shown(name), {})) {
                ++fileCount;
                folder->bytes += bytes;
                files.offer(rows, bytes, named, name, false);
            }
            return true;
        });
        if (!read && ++refused <= kNamed) refusedNames.insert(shown(named));
        folder->partial = folder->partial || stopped || late;
        if (folder->partial && !folder->up) cut.push_back({folder->bytes, shown(root)});
        // Its last part counted, a folder counts towards the one above.
        while (folder->open.empty()) {
            total = folder->bytes;
            Folder* const up = folder->up;
            if (!up) break;
            // Nearly all one subfolder: that row says it already.
            if (folder->largest / 9 <= folder->bytes / 10) {
                folders.offer(rows, folder->bytes, folder->under(root), {}, folder->partial);
            }
            up->bytes += folder->bytes;
            up->largest = (std::max)(up->largest, folder->bytes);
            if (folder->partial && !up->up) cut.push_back({folder->bytes, shown(folder->under(root))});
            up->partial = up->partial || folder->partial;
            up->open.pop_back();
            folder = up;
        }
    }

    const auto joined = [](const std::set<std::string>& names) {
        std::string text;
        for (const auto& name : names) text += (text.empty() ? "" : ", ") + name;
        return text;
    };
    std::string note = "A folder's size includes its subfolders. Links, other drives and cloud files not stored here are not counted.";
    json result = {{"folder", shown(root)}, {"size", sizeText(total)}, {"files", fileCount}};
    std::error_code ec;
    const fs::space_info drive = root == root.root_path() ? fs::space(root, ec) : fs::space_info{};
    if (!ec && drive.capacity > drive.free) result["drive_used"] = sizeText(drive.capacity - drive.free);
    if (!cut.empty()) {
        result["incomplete"] = true;
        std::sort(cut.rbegin(), cut.rend());
        json& unread = result["not_fully_read"] = json::array();
        for (const auto& [bytes, path] : cut) {
            if (unread.size() < kUnread) unread.push_back({{"path", path}, {"counted", sizeText(bytes)}});
        }
        if (cut.size() > kUnread) note += " " + std::to_string(cut.size() - kUnread) + " more were not fully read.";
        note += std::string(" PARTIAL: the scan ") + (stopped ? "was stopped" : "ran out of time or room") +
                ", so sizes marked at_least are only what was counted, and any folder in not_fully_read may be the "
                "largest, whatever the order here. Tell the user that, how much was counted, and those folders' names. "
                "Call the first ones the largest found so far, never the largest. Scan one by itself to see more.";
    }
    if (refused > 0) note += " " + std::to_string(refused) + " folder(s) could not be opened: " + joined(refusedNames) + ".";
    result["note"] = note;
    result["largest_folders"] = folders.listed();
    result["largest_files"] = files.listed();
    return result;
}

}  // namespace gaia
