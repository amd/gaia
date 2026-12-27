// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include "gaia/types.h"

#include <filesystem>
#include <map>

namespace gaia::detail {

// Per turn. Only the copy sent to the model may omit lines; execution and audit stay intact.
class VisibleFileReads {
public:
    bool record(const std::string& tool, const json& args, const json& result,
                const std::filesystem::path& readPath, size_t index, Message& reply, size_t limit);
    bool changed(size_t index) const;
    void newRequest() {
        lines_.clear();
        ++request_;
    }

    // Restore selected pages for paging, then rebuild overlapping results around the
    // remaining sources. Charge this change against what eviction actually frees.
    struct Growth {
        long long bytes = 0;
        long tokens = 0;
    };
    Growth beforeEviction(std::vector<Message>& messages, const std::vector<size_t>& selected);
    long restore(std::vector<Message>& messages);

private:
    struct Version {
        std::filesystem::path path;
        std::filesystem::file_time_type modified;
        std::uintmax_t size;
        bool operator==(const Version& other) const {
            return path == other.path && modified == other.modified && size == other.size;
        }
    };
    static std::optional<Version> version(const std::filesystem::path& path);

    struct Page {
        std::filesystem::path requested;
        Version file;
        size_t request;
        int first, last;
        bool shell, numbered;
        size_t limit = 0;
        std::string full;
    };
    struct Line {
        size_t message;
        std::string text;
    };
    void compact(size_t index, Page& page, const json& result, Message& reply);
    size_t request_ = 0;
    std::map<size_t, Page> pages_;
    using Source = std::pair<size_t, std::filesystem::path>;  // Follow-ups start fresh even for the same file.
    std::map<Source, std::map<int, Line>> lines_;
};

}  // namespace gaia::detail
