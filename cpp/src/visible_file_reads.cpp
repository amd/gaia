// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "visible_file_reads.h"

#include "gaia/context_eviction.h"
#include "gaia/security.h"
#include "path_utils.h"
#include "text_util.h"

#include <algorithm>
#include <limits>
#include <regex>
#include <set>

namespace gaia::detail {
namespace fs = std::filesystem;
namespace {

struct Range {
    fs::path path;
    int first;
    int last;
    bool numbered = false;
};

std::string field(const json& object, const char* key) {
    const auto it = object.find(key);
    return it != object.end() && it->is_string() ? it->get<std::string>() : "";
}

// Match only literal, single-file reads after the shell ran. Never rewrite or approve commands here.
std::optional<Range> shellRange(const json& args, const json& result) {
    if (!result.contains("exit_code") || result["exit_code"] != 0 || !field(result, "stderr").empty() ||
        result.contains("output_truncated") || result.contains("cancelled") ||
        (result.contains("timed_out") && result["timed_out"] != false)) return {};
    const std::string command = field(args, "command");
    if (command.size() > 1024 || command.find('\0') != std::string::npos) return {};
    std::vector<std::vector<std::string>> parts;
    if (!splitShellCommand(command, true, parts) || parts.size() > 2) return {};
    const auto& first = parts.front();
    const auto& filter = parts.back();
    const bool numbered = parts.size() == 2;
    if (numbered && (first.size() != 4 || first[0] != "grep" || first[1] != "-n" || !first[2].empty() ||
                     command.find('|') == std::string::npos || command.find("||") != std::string::npos ||
                     command.find_first_of(";&") != std::string::npos)) return {};

    static const std::regex literal(R"((?:[A-Za-z]:/)?[A-Za-z0-9_./][A-Za-z0-9_./ -]*)");
    static const std::regex slice(R"(([1-9]\d{0,8}),([1-9]\d{0,8})p)");
    static const std::regex awk(
        R"(NR[ \t]*>=[ \t]*([1-9]\d{0,8})[ \t]*&&[ \t]*NR[ \t]*<=[ \t]*([1-9]\d{0,8}))"
        R"((?:[ \t]*\{[ \t]*print[ \t]*\})?)");
    static const std::regex count(R"(([1-9]\d{0,8}))");
    static const std::regex from(R"(\+([1-9]\d{0,8}))");
    if (!std::regex_match(first.back(), literal)) return {};
    auto p = fs::u8path(paths::fromShellPath(first.back()));
    if (!p.is_absolute()) {
        const auto cwd = fs::u8path(paths::fromShellPath(field(result, "cwd")));
        if (!cwd.is_absolute() || p.has_root_directory()) return {};
        p = cwd / p;
    }
    std::smatch m;
    if ((filter[0] == "sed" && filter.size() == (numbered ? 3u : 4u) && filter[1] == "-n" &&
         std::regex_match(filter[2], m, slice)) ||
        (!numbered && first[0] == "awk" && first.size() == 3 && std::regex_match(first[1], m, awk))) {
        const int start = std::stoi(m[1]), end = std::stoi(m[2]);
        if (start <= end) return Range{p, start, end, numbered};
    }
    if (numbered) return {};
    if (first[0] == "cat" && first.size() == 2) return Range{p, 1, std::numeric_limits<int>::max()};
    if (first.size() == 4 && first[1] == "-n") {
        if (first[0] == "head" && std::regex_match(first[2], m, count)) return Range{p, 1, std::stoi(m[1])};
        if (first[0] == "tail" && std::regex_match(first[2], m, from))
            return Range{p, std::stoi(m[1]), std::numeric_limits<int>::max()};
    }
    return {};
}

std::optional<Range> fileRange(const json& args, const json& result, const fs::path& readPath) {
    if (!result.contains("lines") || !result["lines"].is_number_integer()) return {};
    for (const char* key : {"start_line", "end_line"}) {
        if (args.contains(key) && !args[key].is_number_integer()) return {};
    }
    const int first = std::max(1, args.value("start_line", 1));
    const int total = result["lines"].get<int>(), last = args.value("end_line", 0);
    return Range{readPath, first, last > 0 ? std::min(last, total) : total};
}

}  // namespace

std::optional<VisibleFileReads::Version> VisibleFileReads::version(const fs::path& path) {
    std::error_code ec;
    const auto file = fs::canonical(path, ec);
    if (ec || !fs::is_regular_file(file, ec)) return {};
    const auto modified = fs::last_write_time(file, ec);
    if (ec) return {};
    const auto size = fs::file_size(file, ec);
    if (ec) return {};
    return Version{file, modified, size};
}

bool VisibleFileReads::changed(size_t index) const {
    const auto it = pages_.find(index);
    if (it == pages_.end()) return false;
    const auto current = version(it->second.requested);
    return !current || !(*current == it->second.file);
}

bool VisibleFileReads::record(const std::string& tool, const json& args, const json& result,
                              const fs::path& readPath, size_t index, Message& reply, size_t limit) {
    const bool shell = tool == "bash_execute";
    if ((!shell && tool != "file_read") || !result.is_object() || !args.is_object()) return false;
    const auto range = shell ? shellRange(args, result) : fileRange(args, result, readPath);
    if (!range || !range->path.is_absolute()) return false;
    const auto stamp = version(range->path);
    if (!stamp) return false;
    Page& page = pages_[index];
    page = {range->path, *stamp, request_, range->first, range->last, shell, range->numbered, 0, {}};
    const char* key = shell ? "stdout" : "content";
    // A clipped, summarized or spilled result never establishes coverage.
    if ((!shell && (!result.contains("truncated") || result["truncated"] != false)) ||
        !result.contains(key) || !result[key].is_string()) return true;
    const auto& text = result[key].get_ref<const std::string&>();
    if (text.empty() || text.size() > limit || text.find('\0') != std::string::npos ||
        range->last < range->first || reply.content != result.dump(-1, ' ', false, json::error_handler_t::replace))
        return true;
    page.limit = limit;
    compact(index, page, result, reply);
    return true;
}

void VisibleFileReads::compact(size_t index, Page& page, const json& result, Message& reply) {
    const char* key = page.shell ? "stdout" : "content";
    const auto& text = result.at(key).get_ref<const std::string&>();
    auto& seen = lines_[{page.request, page.file.path}];
    auto rows = splitLines(text);
    if (page.shell && text.back() == '\n') rows.pop_back();
    const auto requested = static_cast<size_t>(page.last - page.first + 1);
    if (rows.size() > requested || (!page.shell && rows.size() != requested)) return;
    std::vector<size_t> offsets{0};
    for (size_t i = 0; i < rows.size(); ++i) {
        auto& line = rows[i];
        offsets.push_back(std::min(text.size(), offsets.back() + line.size() + 1));
        if (page.numbered) {
            const auto prefix = std::to_string(page.first + i) + ":";
            if (line.rfind(prefix, 0) != 0) return;
            line.erase(0, prefix.size());
        }
    }

    std::string view;
    bool omitted = false;
    for (size_t i = 0; i < rows.size();) {
        const size_t first = i;
        for (; i < rows.size(); ++i) {
            const auto found = seen.find(page.first + static_cast<int>(i));
            if (found == seen.end()) break;
            const auto& earlier = found->second;
            if (!(pages_.at(earlier.message).file == page.file) || earlier.text != rows[i]) break;
        }
        if (i == first) {
            seen.insert_or_assign(page.first + static_cast<int>(i), Line{index, std::move(rows[i])});
            view.append(text, offsets[i], offsets[i + 1] - offsets[i]);
            ++i;
        } else {
            omitted = true;
            view += "[Lines " + std::to_string(page.first + first) + "-" + std::to_string(page.first + i - 1) +
                    " unchanged, already shown. Reread if cleared.]";
            if (i < rows.size()) view += '\n';
        }
    }
    if (omitted) {
        json compact = result;
        compact[key] = std::move(view);
        auto body = compact.dump(-1, ' ', false, json::error_handler_t::replace);
        if (body.size() < reply.content.size() && body.size() <= page.limit) {
            page.full = std::move(reply.content);
            reply.content = std::move(body);
        }
    }
}

VisibleFileReads::Growth VisibleFileReads::beforeEviction(std::vector<Message>& messages,
                                                         const std::vector<size_t>& selected) {
    std::set<Source> affected;
    for (const auto index : selected) {
        auto it = pages_.find(index);
        if (it == pages_.end() || !it->second.limit) continue;
        it->second.limit = 0;  // Still keep its version for the exact-read guard.
        affected.emplace(it->second.request, it->second.file.path);
    }
    Growth growth;
    if (affected.empty()) return growth;
    // Replay only the affected files, using the redacted results from the original calls.
    // The earliest surviving copy takes over, even if several later reads overlap it.
    for (const auto& source : affected) lines_.erase(source);
    for (auto& [index, page] : pages_) {
        if ((!page.limit && page.full.empty()) || !affected.count({page.request, page.file.path})) continue;
        auto& reply = messages.at(index);
        growth.bytes -= static_cast<long long>(reply.content.size());
        growth.tokens -= estimateTokens(reply.content);
        if (!page.full.empty()) {
            reply.content = std::move(page.full);
            page.full.clear();
        }
        if (page.limit) compact(index, page, json::parse(reply.content), reply);
        growth.bytes += static_cast<long long>(reply.content.size());
        growth.tokens += estimateTokens(reply.content);
    }
    return growth;
}

long VisibleFileReads::restore(std::vector<Message>& messages) {
    long growth = 0;
    for (auto& [index, page] : pages_) {
        if (page.full.empty()) continue;
        auto& msg = messages.at(index);
        growth += estimateTokens(page.full) - estimateTokens(msg.content);
        msg.content = std::move(page.full);
    }
    return growth;
}

}  // namespace gaia::detail
