// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
#pragma once

#include <algorithm>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <functional>
#include <mutex>
#include <set>
#include <stdexcept>
#include <string>

#include <gaia/types.h>
#include "sha256.h"

namespace gaia {

// Version 1 of gaia.agents.base.file_snapshots. Only the host chooses the
// session and turn. The model never supplies a blob name or a snapshot root.
class TurnSnapshots {
    using Path = std::filesystem::path;
    std::mutex mutex_;
    Path dir_;
    json manifest_;
    bool started_ = false;
    bool finished_ = false;
    size_t serial_ = 0;

    static std::string now() {
        std::time_t seconds = std::time(nullptr);
        std::tm utc{};
#ifdef _WIN32
        gmtime_s(&utc, &seconds);
#else
        gmtime_r(&seconds, &utc);
#endif
        char out[32]{};
        std::strftime(out, sizeof(out), "%Y-%m-%dT%H:%M:%S+00:00", &utc);
        return out;
    }

    static void writeNew(const Path& target, const std::string& bytes) {
        if (std::filesystem::exists(std::filesystem::symlink_status(target)))
            throw std::runtime_error("Undo file already exists");
        std::ofstream out;
        out.exceptions(std::ios::failbit | std::ios::badbit);
        out.open(target, std::ios::binary);
        out.write(bytes.data(), static_cast<std::streamsize>(bytes.size()));
        out.close();
    }

    void save() {
        const Path temp = dir_ / ("manifest-" + std::to_string(++serial_) + ".tmp");
        writeNew(temp, manifest_.dump());
        std::filesystem::rename(temp, dir_ / "manifest.json");
    }

    void start() {
        namespace fs = std::filesystem;
        if (finished_) throw std::runtime_error("Undo recording has already ended");
        if (started_) return;
        const Path session = dir_.parent_path();
        const Path root = session.parent_path();
        fs::create_directories(root.parent_path());
        for (const auto& folder : {root, session, dir_, dir_ / "blobs"}) {
            const bool created = fs::create_directory(folder);
            if ((!created && folder == dir_) || fs::is_symlink(folder) ||
                fs::canonical(folder).parent_path() != fs::canonical(folder.parent_path()))
                throw std::runtime_error("Unsafe or reused undo folder");
#ifndef _WIN32
            if (created) fs::permissions(folder, fs::perms::owner_all);
#endif
        }
        started_ = true;
    }

public:
    TurnSnapshots(const std::string& home, const std::string& session, const std::string& turn)
        : dir_(std::filesystem::u8path(home) / "snapshots" / session / turn),
          manifest_({{"version", 1}, {"session_id", session}, {"turn_id", turn}, {"message_id", nullptr},
                     {"started_at", now()}, {"finished_at", nullptr}, {"restored_at", nullptr},
                     {"files", json::array()}, {"untracked", json::array()}}) {
        if (!dir_.is_absolute()) throw std::runtime_error("Undo requires an absolute GAIA home folder");
    }

    std::function<void()> capture(const std::string& path, const std::string& content, const char* tool) {
        namespace fs = std::filesystem;
        std::lock_guard<std::mutex> lock(mutex_);
        start();
        const Path requested = fs::absolute(fs::u8path(path));
        if (fs::is_symlink(requested) && !fs::exists(requested))
            throw std::runtime_error("Cannot record undo for a dangling link");
        const Path target = fs::weakly_canonical(requested);
        auto& files = manifest_["files"];
        const auto match = std::find_if(files.begin(), files.end(), [&](const json& e) {
            const auto earlier = fs::u8path(e.at("path").get<std::string>());
            return earlier == target || (fs::exists(target) && fs::exists(earlier) && fs::equivalent(earlier, target));
        });
        const bool first = match == files.end();
        const std::string id = std::to_string(++serial_);
        json entry;
        if (first) {
            entry = {{"path", target.u8string()}, {"tool", tool}, {"existed", fs::exists(target)},
                     {"before_blob", nullptr}, {"before_sha256", nullptr}, {"before_size", nullptr},
                     {"mode", nullptr}, {"created_dirs", json::array()}};
            if (entry.at("existed").get<bool>()) {
                if (!fs::is_regular_file(target)) throw std::runtime_error("Undo requires a regular file");
                const std::string name = id + ".before";
                const auto blob = dir_ / "blobs" / name;
                fs::copy_file(target, blob);
#ifndef _WIN32
                fs::permissions(blob, fs::perms::owner_read | fs::perms::owner_write);
#endif
                std::ifstream in(blob, std::ios::binary);
                Sha256 hash;
                char buffer[32768];
                while (in.read(buffer, sizeof(buffer)) || in.gcount()) hash.update(buffer, in.gcount());
                if (!in.eof() || in.bad()) throw std::runtime_error("Could not verify the undo copy");
                entry["before_blob"] = name;
                entry["before_size"] = fs::file_size(blob);
                entry["before_sha256"] = hash.hex();
                entry["mode"] = static_cast<unsigned>(fs::status(target).permissions()) & 0777;
            } else {
                for (Path p = target.parent_path(); p != p.parent_path() && !fs::exists(p); p = p.parent_path())
                    entry["created_dirs"].push_back(p.u8string());
                auto& dirs = entry["created_dirs"];
                std::reverse(dirs.begin(), dirs.end());
            }
        } else {
            entry = *match;
        }

        // Hash the bytes about to be written. A later edit by someone else
        // must cause a restore conflict, even if it happened before turn end.
        Sha256 hash;
        hash.update(content.data(), content.size());
        entry["after_sha256"] = hash.hex();
        entry["after_exists"] = true;
        entry["after_size"] = content.size();
        entry["after_blob"] = nullptr;
        if (content.size() <= 8 * 1024 * 1024) {
            const std::string name = id + ".after";
            writeNew(dir_ / "blobs" / name, content);
            entry["after_blob"] = name;
        }
        const auto prior = first ? json(nullptr) : *match;
        const auto revert = [this, prior, targetPath = entry.at("path")] {
            auto& changed = manifest_["files"];
            auto it = std::find_if(changed.begin(), changed.end(),
                                   [&](const json& item) { return item.at("path") == targetPath; });
            if (it == changed.end()) throw std::runtime_error("Missing undo entry");
            if (prior.is_null()) changed.erase(it);
            else *it = prior;
        };
        if (first) files.push_back(std::move(entry));
        else *match = std::move(entry);
        try {
            save();
        } catch (...) {
            revert();
            throw;
        }
        return [this, revert] {
            std::lock_guard<std::mutex> guard(mutex_);
            revert();
            save();
        };
    }

    void noteUntracked(const std::set<std::string>& tools) {
        if (tools.empty()) return;
        std::lock_guard<std::mutex> lock(mutex_);
        start();
        for (const auto& name : tools) {
            manifest_["untracked"].push_back({{"kind", name}, {"paths", json::array()}, {"may_write", true},
                {"detail", "Changes made by " + name + " are outside file undo."}});
        }
    }

    void finish() {
        std::lock_guard<std::mutex> lock(mutex_);
        finished_ = true;
        if (!started_ || (manifest_["files"].empty() && manifest_["untracked"].empty())) return;
        manifest_["finished_at"] = now();
        save();
    }
};

}  // namespace gaia
