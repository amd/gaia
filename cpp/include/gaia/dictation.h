// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Turn a document's text into what a text-to-speech voice should say.
//
// Two forms. As written keeps the author's words and only removes what a page
// carries that speech does not (page marks, line wraps). Listening is a rewrite
// by the chat model, part by part, for text that makes no sense by ear: tables,
// charts, footnotes, web addresses and reference codes.
//
// Nothing here talks to a model or writes a file; the dictation tool supplies
// both, so every rule can be tested on plain strings. Ported from gaiapy's
// gaia.audio.dictation. Lengths count bytes where Python counts characters.

#pragma once

#include <functional>
#include <optional>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include "gaia/export.h"

namespace gaia::dictation {

constexpr const char* kAsWritten = "as_written";
constexpr const char* kListening = "listening";

/// Most text one dictation speaks: about two hours of audio at a normal pace.
constexpr size_t kMaxChars = 120000;
/// Source text handed to the model per rewrite request.
constexpr size_t kRewritePartChars = 6000;
/// Reply limit for one rewritten part; a rewrite is about as long as its source.
constexpr int kRewriteMaxTokens = 4096;
/// Speaking pace used to tell the user how long the audio will be.
constexpr int kWordsPerMinute = 150;

/// The document cannot be dictated as asked; the message says what to do.
class GAIA_API DictationError : public std::invalid_argument {
public:
    using std::invalid_argument::invalid_argument;
};

/// A heading or a run of prose, in reading order.
struct Block {
    std::string text;
    bool heading = false;
    bool operator==(const Block& o) const { return text == o.text && heading == o.heading; }
};

/// What in `text` a voice cannot read as written, in plain words ("tables", "footnotes", ...).
GAIA_API std::vector<std::string> listeningReasons(const std::string& text);

/// The form to dictate in ("as_written" or "listening") and what decided it. `form` is
/// "auto", "as_written" or "listening"; anything else throws DictationError.
GAIA_API std::pair<std::string, std::vector<std::string>> chooseForm(const std::string& text,
                                                                     const std::string& form = "auto");

/// (page number or nullopt, text) from extracted text with [Page N] lines.
GAIA_API std::vector<std::pair<std::optional<int>, std::string>> splitPages(const std::string& text);

/// (first, last) from "12" or "3-10"; throws DictationError otherwise.
GAIA_API std::pair<int, int> parsePageRange(const std::string& pages);

/// The part of `text` on the pages named, with its [Page N] lines.
GAIA_API std::string selectPages(const std::string& text, const std::string& pages, const std::string& name);

/// The refusal for text longer than one dictation speaks, naming a page range that fits.
GAIA_API DictationError tooLongError(const std::string& text, const std::string& name);

/// Reading-order blocks from extracted PDF, Word, Excel or plain text.
GAIA_API std::vector<Block> plainBlocks(const std::string& text);

/// Reading-order blocks from Markdown: a listening script or a .md document.
GAIA_API std::vector<Block> markdownBlocks(const std::string& text);

/// `text` with the forms the voice misreads (decimals, footnote marks, abbreviations) rewritten.
GAIA_API std::string speakable(const std::string& text);

/// The text of each speech request, in order. A heading always opens a new piece.
GAIA_API std::vector<std::string> speechPieces(const std::vector<Block>& blocks, size_t limit = 1800);

/// Roughly how long `pieces` take to say, in minutes.
GAIA_API double spokenMinutes(const std::vector<std::string>& pieces);

/// The system prompt for one part of the listening rewrite.
GAIA_API const std::string& listeningSystemPrompt();

/// Document text in parts the model rewrites one at a time; whole pages stay together.
GAIA_API std::vector<std::string> rewriteParts(const std::string& text, size_t limit = kRewritePartChars);

/// The request for part `index` of `total`; `tail` is how the script ends so far.
GAIA_API std::string rewritePrompt(const std::string& part, size_t index, size_t total, const std::string& title,
                                   const std::string& tail);

/// Every whole number `text` states, in digits or English words, as decimal strings with no
/// leading zeros: "13,100" and "thirteen thousand one hundred" are both "13100".
GAIA_API std::vector<std::string> figures(const std::string& text);

/// (invented, missing): figures of 10 or more the script states that the source does not,
/// and ones the source states that the script left out. Each list in numeric order.
GAIA_API std::pair<std::vector<std::string>, std::vector<std::string>> figureDifferences(const std::string& source,
                                                                                         const std::string& script);

/// The listening script for `text`, as Markdown. `ask(systemPrompt, prompt)` returns the model's reply.
/// A part that states a figure the document does not is asked for again once, and fails the rewrite if
/// it still does; figures a part leaves out after its retry are added to `leftOut`.
GAIA_API std::string rewriteForListening(const std::string& text, const std::string& title,
                                         const std::function<std::string(const std::string&, const std::string&)>& ask,
                                         const std::function<void(size_t, size_t)>& onPart = {},
                                         std::vector<std::string>* leftOut = nullptr,
                                         size_t limit = kRewritePartChars);

/// "13100" as "13,100".
GAIA_API std::string withCommas(const std::string& digits);

}  // namespace gaia::dictation
