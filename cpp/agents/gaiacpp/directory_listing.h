// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <algorithm>
#include <filesystem>
#include <set>
#include <sstream>
#include <vector>

#include <gaia/ignore.h>
#include <gaia/visible_text.h>
#include <gaia/workspace.h>

namespace gaia::listing {
namespace fs = std::filesystem;

inline bool excluded(const std::string& name) {
    // Keep the tree defaults aligned with filesystem_tools._get_default_excludes.
    static const std::set<std::string> names = {
        "__pycache__", "node_modules", "venv", "__MACOSX",
#ifdef _WIN32
        "$Recycle.Bin", "$RECYCLE.BIN", "System Volume Information", "Recovery", "PerfLogs"
#else
        "proc", "sys", "dev", "run", "snap"
#endif
    };
    return (!name.empty() && name.front() == '.') || names.count(name) != 0;
}

class Tree {
public:
    Tree(const json& args, std::shared_ptr<const Workspace> reads)
        : reads_(std::move(reads)), depth_(args.value("max_depth", 3LL)),
          sizes_(args.value("show_sizes", false)), dirs_(args.value("dirs_only", false)),
          include_(args.value("include_pattern", "")), exclude_(args.value("exclude_pattern", "")) {}

    json render(const std::string& path) {
        if (depth_ < 1 || depth_ > 32) throw std::invalid_argument("max_depth must be between 1 and 32");
        if (include_.size() > 256 || exclude_.size() > 256) throw std::invalid_argument("Use globs up to 256 bytes");
        out_ << visible(path, Shown::Line);
        visit(fs::canonical(fs::u8path(path)), "", 1);
        return {{"status", "success"}, {"path", path}, {"tree", out_.str()}, {"file_count", files_},
                {"directory_count", folders_}, {"size_bytes", bytes_}, {"skipped_links", links_}};
    }

private:
    struct Entry {
        std::string name;
        bool folder;
        std::uintmax_t bytes;
    };

    void check(const fs::path& path) const {
        if (reads_) {
            const auto why = reads_->checkPath(path.u8string());
            if (!why.empty()) throw std::runtime_error(why);
        }
    }

    void visit(const fs::path& dir, const std::string& prefix, int depth) {
        if (fs::canonical(dir) != dir) throw std::runtime_error("Directory changed during traversal");
        check(dir);
        std::vector<Entry> entries;
        GlobOptions options;
#ifdef _WIN32
        options.caseInsensitive = true;
#endif
        for (const auto& item : fs::directory_iterator(dir)) {
            if (++seen_ > 4096) throw std::runtime_error("Tree exceeds 4096 entries. Reduce max_depth or narrow the folder.");
            const auto name = item.path().filename().u8string();
            if (excluded(name) || (!exclude_.empty() && globMatch(exclude_, name, options))) continue;
            const auto st = item.symlink_status();
            const bool folder = fs::is_directory(st);
            // A Windows junction can look like a directory. Never descend into a redirected child.
            if (fs::is_symlink(st) || fs::canonical(item.path()) != item.path()) {
                ++links_;
                continue;
            }
            if (!folder && (dirs_ || (!include_.empty() && !globMatch(include_, name, options)))) continue;
            if (!folder && !fs::is_regular_file(st)) continue;
            check(item.path());
            entries.push_back({name, folder, folder ? 0 : item.file_size()});
        }
        std::sort(entries.begin(), entries.end(), [](const Entry& a, const Entry& b) {
            return a.folder != b.folder ? a.folder : a.name < b.name;
        });
        for (size_t i = 0; i < entries.size(); ++i) {
            const auto& entry = entries[i];
            const bool last = i + 1 == entries.size();
            out_ << '\n' << prefix << (last ? "`-- " : "|-- ") << visible(entry.name, Shown::Line);
            if (entry.folder) {
                ++folders_;
                out_ << '/';
                if (depth < depth_) visit(dir / fs::u8path(entry.name), prefix + (last ? "    " : "|   "), depth + 1);
            } else {
                ++files_;
                bytes_ += entry.bytes;
                if (sizes_) out_ << " (" << entry.bytes << " bytes)";
            }
        }
    }

    std::shared_ptr<const Workspace> reads_;
    long long depth_;
    bool sizes_, dirs_;
    std::string include_, exclude_;
    std::ostringstream out_;
    size_t seen_ = 0, folders_ = 0, files_ = 0, links_ = 0;
    std::uintmax_t bytes_ = 0;
};

}  // namespace gaia::listing
