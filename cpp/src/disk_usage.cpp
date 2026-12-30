// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "disk_usage.h"

#include <algorithm>
#include <array>
#include <atomic>
#include <condition_variable>
#include <cstdio>
#include <exception>
#include <list>
#include <memory>
#include <mutex>
#include <set>
#include <system_error>
#include <thread>
#include <tuple>
#include <unordered_set>
#include <vector>

#include "gaia/ignore.h"
#include "gaia/process.h"
#include "gaia/utf8.h"
#include "win_utf8.h"

#ifndef _WIN32
#include <sys/stat.h>
#include <sys/statvfs.h>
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

enum class Kind { File, Folder, Drive, Unknown };  // Unknown: the entry's metadata could not be read

// Calls `each(name, kind, bytes, id)` for what is in `dir` until it returns false. Links are left out, and so is a
// folder only the cloud holds; a cloud file not stored here is 0 bytes. `id` is not 0 for a file that may have a second
// name (a hard link). False when `dir` can't be read.
template <typename Each>
bool listFolder(const fs::path& dir, const Each& each) {
    bool more = true;
#ifdef _WIN32
    constexpr DWORD kRecall = 0x00440000;  // FILE_ATTRIBUTE_RECALL_ON_OPEN and _ON_DATA_ACCESS
    const HANDLE open = CreateFileW(dir.c_str(), FILE_LIST_DIRECTORY, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                                    nullptr, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
    if (open == INVALID_HANDLE_VALUE) return false;
    const std::unique_ptr<void, decltype(&CloseHandle)> closed(open, &CloseHandle);
    std::vector<LONGLONG> room(8 * 1024);
    while (more && GetFileInformationByHandleEx(open, FileIdBothDirectoryInfo, room.data(),
                                                static_cast<DWORD>(room.size() * sizeof(LONGLONG)))) {
        const char* at = reinterpret_cast<const char*>(room.data());
        for (DWORD step = 1; more && step != 0; at += step) {
            const auto& entry = *reinterpret_cast<const FILE_ID_BOTH_DIR_INFO*>(at);
            step = entry.NextEntryOffset;
            const Name name(entry.FileName, entry.FileNameLength / sizeof(wchar_t));
            const DWORD is = entry.FileAttributes;
            const bool folder = is & FILE_ATTRIBUTE_DIRECTORY;
            // For a reparse point, EaSize holds its tag.
            const bool link = (is & FILE_ATTRIBUTE_REPARSE_POINT) && IsReparseTagNameSurrogate(entry.EaSize);
            if (link || name == L"." || name == L".." || (folder && (is & kRecall))) continue;
            const Size size = is & (kRecall | FILE_ATTRIBUTE_OFFLINE) ? 0 : static_cast<Size>(entry.EndOfFile.QuadPart);
            const Size id = entry.FileId.QuadPart != -1 ? static_cast<Size>(entry.FileId.QuadPart) : 0;
            more = each(name, folder ? Kind::Folder : Kind::File, size, id);
        }
    }
    return !more || GetLastError() == ERROR_NO_MORE_FILES;
#else
    struct stat here {}, is {};
    std::error_code ec;
    if (lstat(dir.c_str(), &here) != 0) return false;
    for (fs::directory_iterator it(dir, ec), end; more && !ec && it != end; it.increment(ec)) {
        const fs::path& path = it->path();
        if (lstat(path.c_str(), &is) != 0) {
            more = each(path.filename().native(), Kind::Unknown, 0, 0);
            continue;
        }
        if (!(S_ISDIR(is.st_mode) || S_ISREG(is.st_mode))) continue;
#ifdef __APPLE__
        // "/" opens onto the Data volume, a drive of its own that is also mounted below here.
        if (path == "/System/Volumes" || path == "/Volumes") continue;
        if (S_ISDIR(is.st_mode) && (is.st_flags & 0x40000000)) continue;  // SF_DATALESS
        const bool drive = false;
#else
        const bool drive = is.st_dev != here.st_dev;
#endif
        const Kind kind = !S_ISDIR(is.st_mode) ? Kind::File : drive ? Kind::Drive : Kind::Folder;
        more = each(path.filename().native(), kind, (std::min)(Size(is.st_size), Size(is.st_blocks) * 512),
                    S_ISREG(is.st_mode) && is.st_nlink > 1 ? Size(is.st_ino) ^ (Size(is.st_dev) << 40) : 0);
    }
    return !ec;
#endif
}

// Not /proc, /dev and the like, which hold no files on a disk.
bool holdsFiles([[maybe_unused]] const fs::path& drive) {
#ifdef _WIN32
    return true;
#else
    struct statvfs is {};
    return drive != "/dev" && drive != "/run" && statvfs(drive.c_str(), &is) == 0 && is.f_blocks > 0;
#endif
}

struct Folder {
    Folder* up = nullptr;  // null for the folder scanned
    Name name;
    bool taken = false, listed = false;       // a reader has it; its own entries are counted
    size_t ready = 1;                         // folders in this branch, itself included, no reader has taken yet
    std::list<std::unique_ptr<Folder>> open;  // subfolders not counted yet, the next one to read last
    std::list<std::unique_ptr<Folder>>::iterator self;  // where `up` holds it
    Size bytes = 0, largest = 0, files = 0;  // `largest` is its largest subfolder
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

// The largest few: size, path, whether part of it was not read, and how many files a folder holds.
struct Largest : std::set<std::tuple<Size, std::string, bool, Size>> {
    bool wants(size_t most, Size bytes) const {
        return most > 0 && bytes > 0 && (size() < most || bytes > std::get<0>(*begin()));
    }
    void offer(size_t most, Size bytes, const fs::path& dir, const Name& name, bool partial, Size files = 0) {
        if (!wants(most, bytes)) return;
        emplace(bytes, shown(name.empty() ? dir : dir / name), partial, files);
        if (size() > most) erase(begin());
    }
    void merge(size_t most, const Largest& other) {
        insert(other.begin(), other.end());
        while (size() > most) erase(begin());
    }
    json listed() const {
        json rows = json::array();
        for (auto row = rbegin(); row != rend(); ++row) {
            rows.push_back({{"path", std::get<1>(*row)}, {"size", sizeText(std::get<0>(*row))}});
            if (std::get<3>(*row) > 0) rows.back()["files"] = std::get<3>(*row);
            if (std::get<2>(*row)) rows.back()["at_least"] = true;
        }
        return rows;
    }
};

}  // namespace

json diskUsage(const fs::path& root, const std::string& pattern, std::chrono::milliseconds limit, size_t rows,
               const std::function<bool(const fs::path&)>& otherDrive) {
    constexpr size_t kFairLevels = 6, kWide = 20000, kMostWaiting = 300000, kNamed = 8, kUnread = 20;
    constexpr size_t kReaders = 4, kAloneUpTo = 4096;  // a small tree is read sooner than threads start
    const auto deadline = std::chrono::steady_clock::now() + limit;
    fs::path opened = root;
#ifdef _WIN32
    const Name native = fs::path(root).make_preferred().native();
    if (native.rfind(L"\\\\", 0) != 0) opened = L"\\\\?\\" + native;  // opens a path of any length
#endif
    // `lock` guards everything down to `failed`; a folder is listed without it.
    std::mutex lock;
    std::condition_variable changed;
    Folder top;
    size_t waiting = 1, reading = 0;
    Largest folders, files;
    Size total = 0, fileCount = 0, refused = 0, missingMetadata = 0, seen = 0;
    bool rootCut = false, outOfRoom = false;
    std::set<std::string> refusedNames;
    std::vector<fs::path> drives;
    std::vector<std::pair<Size, std::string>> cut;  // the parts of `root` not fully read, and what was counted of each
    std::exception_ptr failed;
    // Windows lists file IDs but no link counts. Spread them across locks so four
    // readers can check every size without waiting on a single set.
    struct FileIds {
        std::mutex mutex;
        std::unordered_set<Size> seen;
    };
    std::array<FileIds, 32> ids;
    std::atomic<bool> stopped{false}, late{false};
    const auto caller = std::this_thread::get_id();
    const auto ended = [&] {
        // Stop is known on the caller's thread only.
        if (!stopped && !late && std::this_thread::get_id() == caller && CommandCancelScope::requested()) stopped = true;
        if (std::chrono::steady_clock::now() >= deadline) late = true;
        return stopped || late;
    };

    // The next folder to list. Neighbours take turns, so one branch full of small files can't hide a larger one. Once
    // many wait, the deeper levels finish one folder at a time instead, which keeps the list short.
    const auto take = [&] {
        Folder* folder = &top;
        for (size_t level = 0; folder->taken; ++level) {
            auto& open = folder->open;
            const bool turns = level < kFairLevels || waiting < kWide;
            if (turns) {
                do open.splice(open.end(), open, open.begin());
                while (open.back()->ready == 0);
                folder = open.back().get();
            } else {
                auto next = open.rbegin();
                while ((*next)->ready == 0) ++next;
                folder = next->get();
            }
        }
        folder->taken = true;
        for (Folder* f = folder; f; f = f->up) --f->ready;
        --waiting;
        return folder;
    };
    // Its last part counted, a folder counts towards the one above.
    const auto close = [&](Folder* folder) {
        while (folder->listed && folder->open.empty()) {
            total = folder->bytes;
            Folder* const up = folder->up;
            if (!up) break;
            // Nearly all one subfolder: that row says it already.
            if (folder->largest / 9 <= folder->bytes / 10 && folders.wants(rows, folder->bytes)) {
                folders.offer(rows, folder->bytes, folder->under(root), {}, folder->partial, folder->files);
            }
            up->bytes += folder->bytes;
            up->files += folder->files;
            up->largest = (std::max)(up->largest, folder->bytes);
            if (folder->partial && !up->up) cut.push_back({folder->bytes, shown(folder->under(root))});
            up->partial = up->partial || folder->partial;
            up->open.erase(folder->self);
            folder = up;
        }
    };
    const auto readFolders = [&](bool alone) {
        std::unique_lock<std::mutex> held(lock);
        while (!alone || seen < kAloneUpTo) {
            // The caller wakes now and then to see Stop.
            while (top.ready == 0 && reading > 0 && !failed) {
                changed.wait_for(held, std::chrono::milliseconds(50));
                ended();
            }
            if (top.ready == 0 || failed) return;
            // What is left is only marked as not read, which one reader does soonest.
            if (std::this_thread::get_id() != caller && ended()) return;
            Folder* const folder = take();
            ++reading;
            if (ended()) {
                --reading;
                folder->listed = folder->partial = true;
                if (!folder->up) rootCut = true;
                close(folder);
                continue;
            }
            const fs::path named = folder->under(root), from = folder->under(opened);
            held.unlock();

            std::vector<Name> inside;
            std::vector<fs::path> mounted;
            Largest big;
            Size bytes = 0, count = 0, entries = 0, unknown = 0;
            const bool read = listFolder(from, [&](const Name& name, Kind kind, Size size, Size id) {
                if (++entries % 512 == 0 && ended()) return false;
                if (kind == Kind::Folder && otherDrive && otherDrive(named / name)) kind = Kind::Drive;
                if (kind == Kind::Unknown) {
                    ++unknown;
                } else if (kind == Kind::Drive) {
                    if (holdsFiles(named / name)) mounted.push_back(named / name);
                } else if (kind == Kind::Folder) {
                    inside.push_back(name);
                } else if (pattern == "*" || globMatch(pattern, shown(name), {/*pathMode=*/false, /*caseInsensitive=*/true})) {
                    ++count;
                    if (size && id) {
                        auto& group = ids[id % ids.size()];
                        const std::lock_guard<std::mutex> own(group.mutex);
                        if (!group.seen.insert(id).second) size = 0;
                    }
                    bytes += size;
                    big.offer(rows, size, named, name, false);
                }
                return true;
            });

            held.lock();
            --reading;
            seen += entries;
            fileCount += count;
            missingMetadata += unknown;
            folder->bytes += bytes;
            folder->files += count;
            folder->listed = true;
            files.merge(rows, big);
            drives.insert(drives.end(), mounted.begin(), mounted.end());
            if (!read && ++refused <= kNamed) refusedNames.insert(shown(named));
            const size_t room = kMostWaiting - (std::min)(waiting, kMostWaiting), added = (std::min)(room, inside.size());
            for (size_t n = 0; n < added; ++n) {
                folder->open.push_back(std::make_unique<Folder>());
                Folder& child = *folder->open.back();
                child.up = folder;
                child.name = std::move(inside[n]);
                child.self = std::prev(folder->open.end());
            }
            waiting += added;
            for (Folder* f = folder; f; f = f->up) f->ready += added;
            if (added < inside.size()) outOfRoom = true;
            folder->partial = !read || unknown || added < inside.size() || stopped || late;
            if (folder->partial && !folder->up) rootCut = true;
            close(folder);
            changed.notify_all();
        }
    };
    const auto guarded = [&](bool alone) {
        try {
            readFolders(alone);
        } catch (...) {
            const std::lock_guard<std::mutex> held(lock);
            if (!failed) failed = std::current_exception();
            changed.notify_all();
        }
    };
    guarded(true);
    if (top.ready > 0 && !failed) {
        std::vector<std::thread> helpers;
        try {
            for (size_t n = 1; n < kReaders; ++n) helpers.emplace_back(guarded, false);
        } catch (const std::system_error&) {
            // No more threads to be had: those there are read it all.
        }
        guarded(false);
        for (auto& helper : helpers) helper.join();
    }
    if (failed) std::rethrow_exception(failed);
    if (rootCut) cut.push_back({total, shown(root)});

    const auto joined = [](const std::set<std::string>& names) {
        std::string text;
        for (const auto& name : names) text += (text.empty() ? "" : ", ") + name;
        return text;
    };
    std::string note = "Largest first. A folder's size and files include its subfolders. Hidden files are counted. "
                       "Symbolic links, junctions and other drives are skipped. On Windows, offline files count "
                       "toward the file total but add no bytes. Each hard link counts as a file. When file IDs are "
                       "available, the size of a hard-linked file is counted once.";
    json result = {{"folder", shown(root)}, {"size", sizeText(total)}, {"files", fileCount}};
    std::error_code ec;
    const fs::space_info drive = fs::space(root, ec);
    if (!ec && drive.capacity > drive.free) {
        result["drive"] = sizeText(drive.capacity - drive.free) + " used, " + sizeText(drive.available) + " free of " +
                          sizeText(drive.capacity);
    }
    if (!cut.empty()) {
        result["incomplete"] = true;
        std::sort(cut.rbegin(), cut.rend());
        json& unread = result["not_fully_read"] = json::array();
        for (const auto& [bytes, path] : cut) {
            if (unread.size() < kUnread) unread.push_back({{"path", path}, {"counted", sizeText(bytes)}});
        }
        if (cut.size() > kUnread) note += " " + std::to_string(cut.size() - kUnread) + " more were not fully read.";
        const char* reason = stopped ? "was stopped" : late || outOfRoom ? "ran out of time or room" : "could not read all entries";
        note += std::string(" PARTIAL: the scan ") + reason +
                ", so sizes marked at_least are only what was counted, and any folder in not_fully_read may be the "
                "largest, whatever the order here. Tell the user that, how much was counted, and those folders' names. "
                "Call the first ones the largest found so far, never the largest. Scan one by itself to see more.";
    }
    if (!drives.empty()) {
        std::set<std::string> names;
        for (const auto& drive : drives) {
            if (names.size() < kNamed) names.insert(shown(drive));
        }
        const size_t unnamed = drives.size() - names.size();
        note += " Folders on other drives, to scan by themselves: " + joined(names) +
                (unnamed > 0 ? ", and " + std::to_string(unnamed) + " more." : ".");
    }
    if (refused > 0) {
        result["unreadable_folders"] = refused;
        note += " " + std::to_string(refused) + " folder(s) could not be opened: " + joined(refusedNames) + ".";
    }
    if (missingMetadata > 0) {
        result["metadata_unavailable"] = missingMetadata;
        note += " Could not inspect " + std::to_string(missingMetadata) + " entries.";
    }
    result["note"] = note;
    result["largest_folders"] = folders.listed();
    result["largest_files"] = files.listed();
    return result;
}

}  // namespace gaia
