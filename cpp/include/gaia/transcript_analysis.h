// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// analyze_transcript's engine: the port of gaiapy's gaia.audio.transcript_analysis.
//
// "List every exercise with its timestamp" can't be answered by a summary: a long recording
// doesn't fit one request. The transcript is read in overlapping windows, the model reports
// items per window as JSON, and everything after that is assembled here. The merge only asks
// which entries at a window boundary are the same thing, so it can't drop any. Each window's
// result is checkpointed; a timestamp the model reports is checked against the lines it was
// shown, and one that matches none is marked approximate.

#pragma once

#include <functional>
#include <map>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include "gaia/export.h"
#include "gaia/transcript.h"

namespace gaia::transcript {

constexpr size_t kWindowChars = 12000;
constexpr size_t kWindowOverlapChars = 1500;
constexpr size_t kMinWindowLines = 8;
constexpr int kAnalyzeMaxTokens = 8192;
constexpr size_t kMergePairsPerCall = 150;
inline const char* const kNotStated = "not stated";
inline const char* const kDefaultField = "details";

/// The model's reply was cut off, or not the JSON the prompt asked for: the window is halved.
class GAIA_API UnreadableReply : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

/// One overlapping span of the transcript, as shown to the model.
struct Window {
    double start = 0;
    double end = 0;
    std::vector<std::string> lines;
    std::vector<double> starts;
    std::vector<double> ends;
    std::string text() const;
};

/// One thing found in the recording.
struct Item {
    std::string title;
    double start = 0;
    double end = 0;
    std::vector<std::pair<std::string, std::string>> fields;  // in the requested order
    bool timed = true;   ///< false when the model's time matched no transcript line
    std::string window;  ///< which read found it; halves of a split window differ
};

/// The finished result of one request over one transcript.
struct Analysis {
    std::string request;
    std::vector<std::string> fields;
    std::string overview;
    std::vector<Item> items;
    size_t windows = 0;
    size_t windowsReused = 0;
    double duration = 0;
    size_t approximateTimestamps() const;
};

/// Sends one prompt and returns the reply; throws UnreadableReply when it was cut off.
using Complete = std::function<std::string(const std::string&)>;
/// Embeds texts, one vector per text, in order.
using Embed = std::function<std::vector<std::vector<float>>(const std::vector<std::string>&)>;

/// The transcript cut into overlapping windows of about `maxChars`, each ending at the best
/// break near its limit: a pause, a sentence end, a change of speaker and (with `embed`) of topic.
GAIA_API std::vector<Window> buildWindows(const std::vector<Segment>& segments, size_t maxChars = kWindowChars,
                                          size_t overlapChars = kWindowOverlapChars, const Embed& embed = {});

/// The prompt for one window.
GAIA_API std::string windowPrompt(const Window& window, size_t index, size_t total, const std::string& request,
                                  const std::vector<std::string>& fields);

/// The items and summary in one window's reply. Throws UnreadableReply for a malformed one.
GAIA_API std::pair<std::vector<Item>, std::string> parseWindowReply(const std::string& reply, const Window& window,
                                                                     const std::string& origin,
                                                                     const std::vector<std::string>& fields);

/// The prompt asking which boundary pairs are the same occurrence.
GAIA_API std::string boundaryPrompt(const std::vector<Item>& items, const std::vector<std::pair<size_t, size_t>>& pairs);

/// Pair numbers from a merge reply; anything unclear merges nothing.
GAIA_API std::vector<size_t> parseMergeReply(const std::string& reply, size_t count);

/// Entries the window overlap reported twice, folded together, sorted by time.
GAIA_API std::vector<Item> mergeBoundaryItems(std::vector<Item> items, const Complete& complete);

/// A cut-off item (a range of a line or two) run on to the next item.
GAIA_API void extendShortRanges(std::vector<Item>& items);

/// The prompt for the overview.
GAIA_API std::string overviewPrompt(const std::string& request, const std::vector<std::string>& summaries,
                                    const std::vector<Item>& items);

/// Progress hooks; each may throw to stop the run (finished windows stay checkpointed).
struct AnalysisHooks {
    std::function<void(size_t index, size_t total, const Window&)> beforeWindow;
    /// Where finished windows are kept; empty keeps none.
    std::string checkpoint;
};

/// Answers `request` across a whole timed transcript.
/// Throws std::invalid_argument for no request or no speech, std::runtime_error when a window
/// can't be read at any size.
GAIA_API Analysis analyzeSegments(const std::vector<Segment>& segments, const std::string& request,
                                  const std::vector<std::string>& fields, const Complete& complete,
                                  const AnalysisHooks& hooks = {}, const Embed& embed = {},
                                  size_t maxChars = kWindowChars);

/// The analysis as a Markdown document.
GAIA_API std::string renderAnalysis(const Analysis& analysis, const std::string& recording, const std::string& source);

}  // namespace gaia::transcript
