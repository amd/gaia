// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "user_folders.h"

#include <algorithm>
#include <array>
#include <fstream>
#include <map>
#include <string>
#include <system_error>
#include <utility>
#include <vector>

#include "gaia/types.h"
#include "path_utils.h"
#include "text_util.h"

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <initguid.h>
#include <knownfolders.h>
#include <shlobj.h>
#endif

namespace fs = std::filesystem;

namespace gaia::detail {

namespace {

// Case-folded everywhere: on a disk that tells cases apart this only withholds an offer.
std::string keyOf(const fs::path& p) {
    std::error_code ec;
    fs::path real = fs::weakly_canonical(p, ec);
    if (ec) real = p.lexically_normal();
    std::string key = lowerAscii(real.generic_u8string());
    while (key.size() > 1 && key.back() == '/') key.pop_back();
    return key;
}

bool sameOrAbove(const std::string& folder, const std::string& path) {
    return path == folder || (path.size() > folder.size() && path.compare(0, folder.size(), folder) == 0 &&
                              path[folder.size()] == '/');
}

// gaiapy's _USER_FOLDER_NAMES, with the two Windows and Linux add.
constexpr std::array<const char*, 9> kLibraries = {"Desktop", "Documents", "Downloads", "Movies", "Music",
                                                   "Pictures", "Videos",   "Public",    "Templates"};

#ifdef _WIN32
fs::path knownFolder(const KNOWNFOLDERID& id) {
    PWSTR path = nullptr;
    fs::path at;
    if (SUCCEEDED(SHGetKnownFolderPath(id, KF_FLAG_DONT_VERIFY, nullptr, &path)) && path) at = path;
    CoTaskMemFree(path);
    return at;
}
#endif

// Where the system says the person's libraries are, when they were moved or carry a translated name.
std::vector<std::pair<std::string, fs::path>> movedLibraries(const fs::path& home) {
    std::vector<std::pair<std::string, fs::path>> found;
#ifdef _WIN32
    (void)home;
    const std::pair<const char*, const KNOWNFOLDERID*> libraries[] = {
        {"Desktop", &FOLDERID_Desktop}, {"Documents", &FOLDERID_Documents}, {"Downloads", &FOLDERID_Downloads},
        {"Music", &FOLDERID_Music},     {"Pictures", &FOLDERID_Pictures},   {"Videos", &FOLDERID_Videos},
        {"Public", &FOLDERID_Public}};
    for (const auto& [name, id] : libraries) {
        if (fs::path at = knownFolder(*id); !at.empty()) found.emplace_back(name, std::move(at));
    }
#else
    const std::map<std::string, std::string> names = {
        {"XDG_DESKTOP_DIR", "Desktop"}, {"XDG_DOCUMENTS_DIR", "Documents"}, {"XDG_DOWNLOAD_DIR", "Downloads"},
        {"XDG_PICTURES_DIR", "Pictures"}};
    std::ifstream dirs(home / ".config" / "user-dirs.dirs");
    for (std::string line; std::getline(dirs, line);) {
        const size_t open = line.find("=\"");
        const size_t close = line.rfind('"');
        if (line.rfind("XDG_", 0) != 0 || open == std::string::npos || close <= open + 1) continue;
        std::string value = line.substr(open + 2, close - open - 2);
        if (value.rfind("$HOME", 0) == 0) value = home.string() + value.substr(5);
        const auto name = names.find(line.substr(0, open));
        if (!value.empty() && value[0] == '/') {
            found.emplace_back(name == names.end() ? "" : name->second, fs::u8path(value));
        }
    }
#endif
    return found;
}

}  // namespace

bool isBroadFolder(const fs::path& folder) {
    if (folder.empty() || folder.relative_path().empty()) return true;
    const std::string key = keyOf(folder);
    // A share's own root (//server/share), and where Linux and macOS attach a drive.
    if (key.rfind("//", 0) == 0 && key.find('/', key.find('/', 2) + 1) == std::string::npos) return true;
    const std::vector<std::pair<std::string, long>> mounts = {
        {"/mnt", 1}, {"/volumes", 1}, {"/media", 2}, {"/run/media", 2}};
    for (const auto& [place, driveAt] : mounts) {
        if (sameOrAbove(place, key) && std::count(key.begin() + place.size(), key.end(), '/') <= driveAt) return true;
    }
    std::error_code ec;
    const std::string temp = keyOf(fs::temp_directory_path(ec));
    if (!ec && key == temp) return true;
#ifndef _WIN32
    if (key == keyOf("/tmp") || key == keyOf("/var/tmp") || key == keyOf("/usr") || key == keyOf("/usr/local")) return true;
#else
    if (sameOrAbove("c:/programdata", key)) return true;
#endif
    const std::string homeDir = paths::homeDir();
    if (homeDir.empty()) return false;
    const fs::path home = fs::u8path(homeDir);
    const std::string homeKey = keyOf(home);
    if (sameOrAbove(key, homeKey)) return true;
    // An app's own settings and data: a file there can change what the app does.
    const bool inTemp = !ec && sameOrAbove(temp, key);
    for (const char* data : {"AppData", "Library"}) {
        if (!inTemp && sameOrAbove(keyOf(home / data), key)) return true;
    }
    std::vector<fs::path> holders = {home};
    for (fs::directory_iterator it(home, fs::directory_options::skip_permission_denied, ec), end; !ec && it != end;
         it.increment(ec)) {
        // "OneDrive", "OneDrive - Company"
        if (lowerAscii(it->path().filename().u8string()).rfind("onedrive", 0) != 0) continue;
        if (keyOf(it->path()) == key) return true;
        holders.push_back(it->path());
    }
    for (const auto& holder : holders) {
        for (const char* name : kLibraries) {
            if (keyOf(holder / name) == key) return true;
        }
    }
    for (const auto& [name, library] : movedLibraries(home)) {
        if (sameOrAbove(key, keyOf(library))) return true;
    }
    return false;
}

std::vector<std::pair<std::string, fs::path>> namedUserFolders(const fs::path& home) {
    auto moved = movedLibraries(home);
#ifdef _WIN32
    // Windows answers for the account's own profile, not for another home GAIA was started with.
    if (keyOf(knownFolder(FOLDERID_Profile)) != keyOf(home)) moved.clear();
#endif
    std::vector<std::pair<std::string, fs::path>> folders;
    for (const char* name : {"Documents", "Desktop", "Downloads", "Pictures"}) {
        fs::path at = home / name;
        for (const auto& [library, path] : moved) {
            if (library == name) at = path;
        }
        std::error_code ec;
        // Linux points a folder the person turned off at the home folder itself.
        const bool there = fs::is_directory(at, ec) && keyOf(at) != keyOf(home);
        folders.emplace_back(name, there ? at : fs::path());
    }
    return folders;
}

bool pathSaysMore(const std::string& name, const fs::path& folder, const fs::path& home) {
    const auto same = [&](const fs::path& p) { return lowerAscii(p.generic_u8string()) == lowerAscii(folder.generic_u8string()); };
    return !folder.empty() && !same(home / name) && !same(home / "OneDrive" / name);
}

std::string whereWithoutPath(const std::string& name, const fs::path& folder, const fs::path& home) {
    for (const char* variable : {"OneDrive", "OneDriveCommercial"}) {
        const std::string value = getEnvVar(variable);
        if (!value.empty() && keyOf(fs::u8path(value) / name) == keyOf(folder)) {
            return "$" + std::string(variable) + "/" + name + " in the shell";
        }
    }
    return sameOrAbove(keyOf(home), keyOf(folder)) ? "moved, look in the home folder" : "moved, ask the user where";
}

}  // namespace gaia::detail
