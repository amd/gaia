// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Listing every item in a long text document: the document is read in small
// overlapping pages, each page is asked for its items twice (the second pass
// looks only for what the first missed), every item must quote the page word
// for word, and the same item found on two pages is merged by where it sits in
// the source. Mirrors gaia.agents.base.extraction in the Python agent.

#pragma once

#include <cstddef>
#include <functional>
#include <map>
#include <mutex>
#include <optional>
#include <set>
#include <string>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include "gaia/export.h"
#include "gaia/tool_registry.h"

namespace gaia {

class GAIA_API DocumentItems {
public:
    using json = nlohmann::json;

    static constexpr std::size_t kPageChars = 4000;
    static constexpr std::size_t kOverlap = 600;
    static constexpr std::size_t kMaxChars = 256000;
    static constexpr std::size_t kMaxItems = 512;
    static constexpr int kMaxSeconds = 1800;
    static constexpr std::size_t kMaxPromptChars = 40000;
    static constexpr int kMaxTokens = 16384;

    /// Offsets into the source, counted in characters (code points), end exclusive.
    struct Span {
        std::size_t start = 0;
        std::size_t end = 0;
        bool operator==(const Span& o) const { return start == o.start && end == o.end; }
        bool operator<(const Span& o) const { return start != o.start ? start < o.start : end < o.end; }
    };

    struct Entry {
        std::size_t start = 0;
        std::size_t end = 0;
        std::string text;
        std::string quote;  // the source's own text
        std::vector<std::pair<std::string, std::string>> fields;
        std::optional<Span> anchor;  // where the item's identifying value sits
        std::vector<Span> choices;   // every place that value sits, when the quote names it more than once
        std::string note;            // shown with the item: its label could not be traced to the quote
    };

    struct Reply {
        std::string text;
        bool cutOff = false;  // it stopped at its output limit
    };

    struct Host {
        /// One model call with no tools and no history. Throws when the call fails.
        std::function<Reply(const std::string& system, const std::string& prompt)> ask;
        std::function<bool()> cancelled;
        std::function<void(const std::string& line)> progress;
        /// Writes a file the way the agent's own write tool does, approval included.
        std::function<json(const std::string& path, const std::string& content)> write;
        /// What this turn asked for, with the instructions of a loaded extraction skill.
        std::function<std::string()> request;
        /// Whether this turn is one the tools are for.
        std::function<bool()> offered;
    };

    /// True for a request to list every one of something ("list all", "find every").
    static bool exhaustiveRequest(const std::string& text);

    /// The names after "fields:" in a request, in order.
    static std::vector<std::string> requestedFields(const std::string& request);

    /// The span of every overlapping page of a source of `length` characters.
    static std::vector<Span> pageWindows(const std::u32string& source);

    /// The items one reply names, each located in `page` (which starts at `base`).
    /// Throws std::runtime_error naming what is wrong with the reply.
    static std::vector<Entry> parsePage(const std::string& reply, const std::u32string& page, std::size_t base,
                                        const std::vector<std::string>& fields);

    /// Two readings of one item merged, or nullopt when they are two items.
    static std::optional<Entry> reconcile(const Entry& first, const Entry& second);

    using Ask = std::function<std::string(const std::string& system, const std::string& prompt)>;

    /// Every item in `source`, in source order, and how many pages were read.
    static std::pair<std::vector<Entry>, int> extractPages(
        const std::u32string& source, const std::string& request, const Ask& ask,
        const std::function<void()>& checkCancelled, const std::vector<std::string>& fields,
        const std::function<void(int page, int total)>& progress, const std::vector<std::string>& terms);

    /// Start a turn: forget the last turn's inventory.
    void beginTurn(const std::string& request);

    json extract(const std::string& path, const json& args, const Host& host);
    json save(const std::string& path, const Host& host);

    /// The inventory in words, "" when nothing was extracted this turn.
    std::string render() const;

    /// The inventory as the file `path` should hold: JSON, CSV, or the words of render().
    std::string exportAs(const std::string& path) const;

    /// What is unfinished, in words for the user: a source whose extraction failed,
    /// a saved file that no longer holds the whole inventory.
    std::vector<std::string> gaps() const;

    /// What goes under the turn's answer: the inventory, and the files it was saved to and checked in.
    std::string appendix() const;

    /// extract_document_items and save_extracted_items.
    std::vector<ToolInfo> tools(Host host);

private:
    struct Result {
        std::vector<Entry> entries;
        int pages = 0;
        std::string digest;
    };

    json run(const std::string& path, const json& args, const Host& host);
    std::string renderLocked() const;
    std::string exportLocked(const std::string& path) const;
    std::vector<std::string> outputProblemsLocked(std::vector<std::string>* verified) const;

    mutable std::mutex mu_;
    std::vector<std::string> fields_;
    std::set<std::string> sources_;
    std::map<std::string, Result> results_;
    std::map<std::string, std::vector<std::string>> terms_;
    std::map<std::string, std::string> errors_;
    std::set<std::string> exported_;
};

}  // namespace gaia
