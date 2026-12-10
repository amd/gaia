// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Turn a document's text into what a text-to-speech voice should say: the
// native counterpart of Python's gaia.audio.dictation.
//
// Two forms. As written keeps the author's words and only removes what a page
// carries that speech does not (page markers, line wraps). Listening is a
// rewrite by the chat model, part by part, for text that makes no sense by ear:
// tables, charts, footnotes, web addresses and reference codes.
//
// Nothing here talks to a model or writes a file; the speech tools supply both,
// so every rule can be tested on plain strings. Page-tagged text carries one
// "[Page N]" line before each page, as Python's extractor writes it.

#pragma once

#include <functional>
#include <optional>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include "gaia/export.h"

namespace gaia {
namespace dictation {

inline constexpr const char* kAsWritten = "as_written";
inline constexpr const char* kListening = "listening";

/// Longest text sent in one speech request; longer text is split at sentences.
inline constexpr size_t kSpeechChunkChars = 1800;
/// Most text one dictation speaks: about two hours of audio at a normal pace.
inline constexpr size_t kMaxDictationChars = 120000;
/// Source text handed to the model per rewrite request.
inline constexpr size_t kRewritePartChars = 6000;
/// Reply limit for one rewritten part; a rewrite is about as long as its source.
inline constexpr int kRewriteMaxTokens = 4096;
/// Speaking pace used to tell the user how long the audio will be.
inline constexpr int kWordsPerMinute = 150;

/// The document cannot be dictated as asked; what() says what to do.
struct GAIA_API DictationError : std::runtime_error {
    using std::runtime_error::runtime_error;
};

/// A heading or a run of prose, in reading order.
struct GAIA_API Block {
    std::string text;
    bool heading = false;
};

/// Split speech at sentence ends without dropping any text; a run with no
/// sentence end is cut at its last space inside the limit.
GAIA_API std::vector<std::string> splitText(const std::string& text, size_t limit);

/// Length in code points: every limit here counts characters, as the Python agent's do.
GAIA_API size_t charLength(const std::string& text);

/// What in `text` a voice cannot read as written, in plain words.
GAIA_API std::vector<std::string> listeningReasons(const std::string& text);

/// (form, reasons): `auto` picks listening only when there are reasons.
/// Throws DictationError for a form other than auto, as_written or listening.
GAIA_API std::pair<std::string, std::vector<std::string>> chooseForm(const std::string& text,
                                                                     const std::string& form);

/// [(page number or 0, text)] from page-tagged text.
GAIA_API std::vector<std::pair<int, std::string>> splitPages(const std::string& text);

/// The part of `text` on the pages named ("12" or "3-10"), with its [Page N] lines.
GAIA_API std::string selectPages(const std::string& text, const std::string& pages, const std::string& name);

/// The refusal for text longer than one dictation speaks, naming the page range that fits.
GAIA_API DictationError tooLongError(const std::string& text, const std::string& name);

/// Reading-order blocks from extracted PDF, Word or plain text.
GAIA_API std::vector<Block> plainBlocks(const std::string& text);

/// Reading-order blocks from Markdown: a listening script or a .md document.
GAIA_API std::vector<Block> markdownBlocks(const std::string& text);

/// `text` with the forms the voice misreads (decimals, footnote marks,
/// abbreviations) rewritten so it says them right. The words stay the author's.
GAIA_API std::string speakable(const std::string& text);

/// The text of each speech request, in order. A heading always opens a new piece.
GAIA_API std::vector<std::string> speechPieces(const std::vector<Block>& blocks,
                                               size_t limit = kSpeechChunkChars);

/// Roughly how long `pieces` take to say, in minutes.
GAIA_API double spokenMinutes(const std::vector<std::string>& pieces);

/// Every whole number `text` states, in digits or in English words.
GAIA_API std::vector<long long> figures(const std::string& text);

/// (invented, missing): figures the script states that the source does not,
/// and figures the source states that the script left out.
GAIA_API std::pair<std::vector<long long>, std::vector<long long>> figureDifferences(const std::string& source,
                                                                                     const std::string& script);

/// The system prompt for one listening-rewrite request.
GAIA_API const std::string& listeningSystemPrompt();

/// Parts the model rewrites one at a time; whole pages stay together while they fit.
GAIA_API std::vector<std::string> rewriteParts(const std::string& text, size_t limit = kRewritePartChars);

/// (system prompt, prompt) -> the model's reply.
using AskFunction = std::function<std::string(const std::string&, const std::string&)>;

/// The listening script for `text`, as Markdown. Each part's figures are checked
/// against the page and asked for once more when they differ; a part that still
/// states a number the document does not, or comes back empty, throws
/// DictationError. Figures the script drops are added to `leftOut`.
/// `onPart(index, total)` runs before each part and may throw to stop.
GAIA_API std::string rewriteForListening(const std::string& text, const std::string& title, const AskFunction& ask,
                                         const std::function<void(size_t, size_t)>& onPart = {},
                                         std::vector<long long>* leftOut = nullptr,
                                         size_t limit = kRewritePartChars);

}  // namespace dictation
}  // namespace gaia
