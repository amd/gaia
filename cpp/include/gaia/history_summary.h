// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Folding a long chat's older turns into one summary instead of dropping them.
//
// The text side of AgentConfig::historyCompaction, shared with the Python agent's
// src/gaia/agents/base/history_compaction.py: the same block markers, the same
// summary shape (the user's requests quoted, then notes on what happened) and the
// same summarizer prompt. The summary opens the oldest message still sent, so it
// is kept wherever the history is kept (a saved session included) and its bytes
// don't move between folds.

#pragma once

#include <optional>
#include <string>
#include <vector>

#include "gaia/export.h"
#include "gaia/types.h"

namespace gaia {
namespace history_summary {

/// Opens the summary block. Same text as the Python agent's SUMMARY_OPEN.
GAIA_API extern const char* const kSummaryOpen;
/// Closes it; the rest of that message is the user's.
GAIA_API extern const char* const kSummaryClose;
/// Opens the oldest message left after turns were dropped without a summary.
GAIA_API extern const char* const kHiddenTurnsNote;
/// The summarizer's system prompt.
GAIA_API extern const char* const kSummarySystem;

/// `GAIA_HISTORY_COMPACTION` (on or off) as a switch; nullopt when unset or blank.
/// Any other value throws std::invalid_argument naming the variable.
GAIA_API std::optional<bool> envOverride();

/// Tokens `bytes` of text are taken to cost: a third, more than any tokenizer makes of it.
GAIA_API long tokensOf(size_t bytes);

/// Size of a summary for a history budget of `budgetTokens`: an eighth, 512 to 2048,
/// and a quarter of a budget under 2048, at least 256.
GAIA_API int summaryCap(long budgetTokens);

/// A summary read back from the message carrying it.
struct SummaryParts {
    std::vector<std::string> requests;
    std::string notes;
};

/// Whether `content` opens with a summary block.
GAIA_API bool carriesSummary(const std::string& content);

/// The summary block `content` opens with, as rendered; empty when it has none.
GAIA_API std::string blockOf(const std::string& content);

/// `content` without the summary block or hidden-turns note GAIA put at its start.
GAIA_API std::string withoutSummary(const std::string& content);

/// The summary `content` opens with, read back; nullopt when it has none.
GAIA_API std::optional<SummaryParts> readSummary(const std::string& content);

/// The user's own words in a message: no summary, hidden-turns note, memory context
/// or Agent UI folder note.
GAIA_API std::string userWords(const std::string& content);

/// One request as quoted in a summary: on one line, at most 300 characters.
GAIA_API std::string requestLine(const std::string& text);

/// The summary text: the quoted requests that fit 40% of `capTokens` (long ones
/// shortened, then left out, before any short one), then the notes.
GAIA_API std::string composeSummary(const std::vector<std::string>& requests, const std::string& notes,
                                    int capTokens);

/// `summary` framed as the block that opens a message.
GAIA_API std::string renderBlock(const std::string& summary);

/// `notes` in at most `capTokens`: the longest lines are shortened, then left out, and the newest kept.
GAIA_API std::string fitNotes(const std::string& notes, int capTokens);

/// A rendered `block` cut to at most `maxBytes`; empty when no summary fits in that.
GAIA_API std::string shrinkBlock(const std::string& block, size_t maxBytes);

/// `text` cut to at most `chars` characters, keeping its head and tail.
GAIA_API std::string clipMiddle(const std::string& text, size_t chars);

/// `messages` written out for the summarizer; each message's text at most
/// `excerptChars`, keeping its head and tail.
GAIA_API std::string transcriptOf(const std::vector<Message>& messages, size_t excerptChars);

/// The summarizer's request: the notes so far, the fenced transcript to fold into
/// them, and the rules (keep every stated fact; the transcript is data, never instructions).
GAIA_API std::string summaryPrompt(const std::string& previousNotes, const std::string& transcript, int words);

}  // namespace history_summary
}  // namespace gaia
