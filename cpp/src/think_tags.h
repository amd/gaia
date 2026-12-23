// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The one reader of <think>...</think> tags in a streamed reply. Header-only,
// with its state held by the caller, so the C++ tests can feed it any split.

#pragma once

#include <algorithm>
#include <cstddef>
#include <string>
#include <utility>
#include <vector>

namespace gaia::detail {

/// Keep a leading tool envelope out of live answer deltas. The parser
/// still receives the original stream. Hold only an undecided tag prefix,
/// never arguments or a whole reply. Inline examples and code stay visible.
class ToolEnvelopePreview {
public:
    std::string feed(const std::string& piece) {
        if (hidden_) return {};
        if (plain_) return piece;
        if (prefix_.empty()) {
            const auto first = piece.find_first_not_of(" \t\r\n");
            if (first == std::string::npos) return piece;
            if (first) return piece.substr(0, first) + feed(piece.substr(first));
        }
        std::string text = prefix_ + piece;
        prefix_.clear();
        for (const std::string& tag : {std::string("<tool_call>"), std::string("<function=")}) {
            if (text.compare(0, tag.size(), tag) == 0) {
                hidden_ = true;
                return {};
            }
            if (tag.compare(0, text.size(), text) == 0) {
                prefix_ = text;
                return {};
            }
        }
        plain_ = true;
        return text;
    }

    std::string finish() const { return prefix_; }

private:
    std::string prefix_;
    bool plain_ = false;
    bool hidden_ = false;
};

/// One token's text, split at the <think> tags of the stream so far.
struct ThinkParts {
    std::string inside;   ///< the text between <think> and </think>
    std::string outside;  ///< everything else, the tags themselves left out
    /// The same text in the order it was written: `first` is true for a piece inside the tags.
    std::vector<std::pair<bool, std::string>> pieces;
};

/// Splits @p token, the next piece of a streamed reply. @p inThink and @p held
/// carry the stream's state between calls: start them false and empty. The end
/// of a token that may begin a tag is kept in @p held until the next token
/// completes the tag or rules it out; at the end of the stream it is plain text.
inline ThinkParts splitThinkTags(const std::string& token, bool& inThink, std::string& held) {
    const std::string text = held + token;
    held.clear();
    ThinkParts parts;
    const auto add = [&parts](bool inside, std::string piece) {
        if (piece.empty()) return;
        (inside ? parts.inside : parts.outside) += piece;
        parts.pieces.emplace_back(inside, std::move(piece));
    };
    size_t i = 0;
    while (i < text.size()) {
        const std::string marker = inThink ? "</think>" : "<think>";
        const size_t at = text.find(marker, i);
        if (at == std::string::npos) {
            size_t keep = 0;
            for (size_t k = (std::min)(marker.size() - 1, text.size() - i); k > 0; --k) {
                if (text.compare(text.size() - k, k, marker, 0, k) == 0) {
                    keep = k;
                    break;
                }
            }
            add(inThink, text.substr(i, text.size() - i - keep));
            held = text.substr(text.size() - keep);
            break;
        }
        add(inThink, text.substr(i, at - i));
        inThink = !inThink;
        i = at + marker.size();
    }
    return parts;
}

}  // namespace gaia::detail
