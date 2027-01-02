// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Notices a reply that has turned into a chain of unrelated words. Header-only,
// with its state held by the caller, so the C++ tests can feed it any split.

#pragma once

#include <algorithm>
#include <cstddef>
#include <deque>
#include <string>
#include <unordered_map>
#include <utility>

namespace gaia::detail {

/// Watches a streamed reply for word salad: many words in a row with only spaces
/// between them, almost none repeated and hardly any short. Code, JSON, tables and lists have
/// symbols, digits or line breaks, and prose has punctuation.
/// Only Latin letters count, since Thai, for one, is written without full stops.
/// Still taken for salad outside a code block: 200 words separated by spaces alone in a word
/// list, in a text with its small words removed, in dense technical English, or in ordinary
/// Finnish, Turkish or Indonesian written without punctuation.
class WordSaladCheck {
public:
    static constexpr size_t kWords = 200;        ///< words in a row that are looked at
    static constexpr size_t kMinDistinct = 180;  ///< how many of them must differ
    static constexpr size_t kMaxShort = 20;      ///< how many may have three letters or fewer

    /// Adds the next piece of the reply; true once the reply has lost coherence.
    bool add(const std::string& piece) {
        for (const char c : piece) {
            if (found_) break;
            // A code block's backticks come before any word on their line.
            ticks_ = c == '`' && !lineHasWord_ ? ticks_ + 1 : 0;
            if (ticks_ == 3) inCode_ = !inCode_;
            lineHasWord_ = c != '\n' && (lineHasWord_ || isLetter(c));
            if (inCode_) continue;
            if (isLetter(c) || joinsWord(c)) {
                word_ += c >= 'A' && c <= 'Z' ? static_cast<char>(c - 'A' + 'a') : c;
            } else if (c == ' ') {
                endWord();
            } else {
                word_.clear();
                run_.clear();
                counts_.clear();
                short_ = 0;
            }
        }
        return found_;
    }

private:
    // ASCII, or a UTF-8 byte of an accented Latin letter (U+00C0 to U+027F).
    bool isLetter(char c) const {
        const auto lead = [](char b) {
            const auto u = static_cast<unsigned char>(b);
            return u >= 0xC3 && u <= 0xC9;
        };
        if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || lead(c)) return true;
        return (static_cast<unsigned char>(c) & 0xC0) == 0x80 && !word_.empty() && lead(word_.back());
    }

    // The apostrophe or hyphen in "don't" and "well-known", or a byte of a curly apostrophe (U+2019).
    bool joinsWord(char c) const {
        if (word_.empty()) return false;
        const char last = word_.back();
        return c == '\'' || c == '-' || c == '\xE2' || (c == '\x80' && last == '\xE2') ||
               (c == '\x99' && last == '\x80');
    }

    static bool isShort(const std::string& word) {
        return std::count_if(word.begin(), word.end(),
                             [](char c) { return (static_cast<unsigned char>(c) & 0xC0) != 0x80; }) <= 3;
    }

    void endWord() {
        if (word_.empty()) return;
        ++counts_[word_];
        short_ += isShort(word_);
        run_.push_back(std::exchange(word_, {}));
        if (run_.size() > kWords) {
            const auto oldest = counts_.find(run_.front());
            if (--oldest->second == 0) counts_.erase(oldest);
            short_ -= isShort(run_.front());
            run_.pop_front();
        }
        found_ = run_.size() == kWords && counts_.size() >= kMinDistinct && short_ <= kMaxShort;
    }

    std::string word_;             // the word being written
    std::deque<std::string> run_;  // the last kWords words with nothing but spaces between them
    std::unordered_map<std::string, int> counts_;
    size_t short_ = 0;
    int ticks_ = 0;
    bool lineHasWord_ = false;
    bool inCode_ = false;
    bool found_ = false;
};

}  // namespace gaia::detail
