// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// summarize_document: a summary of a whole indexed document, however long. A document that
// fits one request is summarized in one; a longer one is cut into sections on page
// boundaries, each section is reduced to its facts, and the facts are combined. A summary
// that runs out of time or loses a section says which pages it covers and which it leaves out.
#pragma once

#include <functional>
#include <string>
#include <utility>
#include <vector>

#include "gaia/document_index.h"
#include "gaia/export.h"
#include "gaia/types.h"

namespace gaia {

class GAIA_API DocumentSummary {
public:
    static constexpr int kDefaultSectionWords = 20000;
    /// Most sections one summary takes on; past this it cannot finish in time.
    static constexpr int kMaxSections = 24;
    /// Seconds of section summaries before stopping with what is done.
    static constexpr double kTimeBudgetSeconds = 420.0;

    struct Reply {
        std::string text;
        bool cutOff = false;  // the reply hit its output limit
    };

    struct Host {
        /// One model call with no history; throws when the call fails.
        std::function<Reply(const std::string& prompt)> ask;
        /// True once the user has stopped the turn.
        std::function<bool()> cancelled;
        /// A line for the user while a long summary runs ("Summarizing section 2 of 5").
        std::function<void(const std::string&)> progress;
        /// The most words one request can carry at the model's current window; 0 = no limit known.
        std::function<int()> sectionWordLimit;
        /// Seconds since some fixed point; the steady clock when empty.
        std::function<double()> now;
    };

    /// Words in `text`; a run of text with no spaces (Chinese, Japanese) counts by its characters.
    static size_t countWords(const std::string& text);

    /// `pages` as "[Page N]"-marked text grouped into sections of at most `maxWords`, each
    /// starting with the previous section's last page so nothing is lost at a boundary.
    static std::vector<std::string> sections(const std::vector<std::pair<int, std::string>>& pages, int maxWords);

    /// "12-19" for the page markers in `section`, "" with none.
    static std::string pageSpan(const std::string& section);

    /// The summary of `pages` (as DocumentIndex::extractPages returns them) of the document `name`.
    static json summarize(const std::string& name, const std::vector<std::pair<int, std::string>>& pages,
                          const std::string& summaryType, int maxWordsPerSection, const Host& host);

    /// The on-demand tool. It summarizes a document `index` holds.
    static ToolInfo tool(DocumentIndex& index, Host host);
};

}  // namespace gaia
