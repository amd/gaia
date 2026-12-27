// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Fit a large tool result into the context as a summary, or as a searchable file.
// The Python harness's twin is gaia/agents/base/tool_result_summary.py: the same
// shares of the window, the same keep-exact tools, notices and on/off switch.
//
// * Large (over a quarter of the window): on a hosted model the full text goes to the
//   read_tool_output store and the model gets a short summary from its own model plus
//   the output_id. A local model reads too slowly for that, so it gets the file below.
// * Very large (over half the window, or more than one summary call could read in the
//   window the model is loaded with): the text, credentials masked, is saved to a file
//   in the agent's private scratch folder; the model gets its path, a head preview and
//   the file_search / file_read calls that find and page it.
//
// When a tier can't be applied the result is clipped as before, with a notice naming why.

#pragma once

#include <optional>
#include <stdexcept>
#include <string>

#include "gaia/export.h"
#include "gaia/types.h"

namespace gaia {
namespace tool_result_summary {

/// on/off switch, as in Python; a malformed value is an error.
inline constexpr const char* kEnvVar = "GAIA_TOOL_RESULT_SUMMARIES";

inline constexpr double kSummarizeWindowFraction = 0.25;
inline constexpr long kSummarizeFloorTokens = 4096;
inline constexpr double kSpillWindowFraction = 0.5;
inline constexpr long kSpillFloorTokens = 16384;

/// The summary's own budget, as in Python; the reply gets headroom for a model that reasons anyway.
inline constexpr int kSummaryMaxTokens = 512;
inline constexpr int kSummaryReplyHeadroom = 2048;
inline constexpr size_t kSummaryMaxChars = 3000;
/// What the summary request needs beside the result: instructions, framing and the reply.
inline constexpr long kSummaryRequestOverheadTokens = 512 + kSummaryMaxTokens + kSummaryReplyHeadroom;
/// Characters per token in a result's size estimate (estimateTokens); dense text costs more tokens.
inline constexpr double kEstimateCharsPerToken = 3.6;

/// Characters of a saved result shown in its notice.
inline constexpr size_t kSpillPreviewChars = 2000;

/// The tool a saved result is searched with; without it the file is not offered.
inline constexpr const char* kSearchTool = "file_search";
inline constexpr const char* kPageTool = "file_read";

enum class Tier { Verbatim, Summarize, Spill };

/// Token sizes past which a result is summarized, and saved to a file.
struct GAIA_API Thresholds {
    long summarizeTokens = 0;
    long spillTokens = 0;

    /// Sized from `windowTokens`, the window the model is loaded with. The spill size never
    /// passes what one summary request can read in that window when the text costs
    /// `tokensPerByte` tokens a byte, so the summary call can't overflow it. Throws
    /// std::invalid_argument when the window or the rate is not a positive number.
    static Thresholds forWindow(int windowTokens, double tokensPerByte);

    /// The tier a result of `text` falls in (tokens estimated as characters / 3.6).
    Tier tier(const std::string& text) const;
};

/// The summary call did not produce a usable summary.
class GAIA_API SummaryFailed : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

/// GAIA_TOOL_RESULT_SUMMARIES as a bool, or nullopt when unset. Throws
/// std::invalid_argument for anything but on/off/1/0/true/false/yes/no.
GAIA_API std::optional<bool> summariesFromEnv();

/// Applies GAIA_TOOL_RESULT_SUMMARIES to `cfg.toolResultSummaries`; malformed throws.
GAIA_API void applyToolResultSummariesEnv(AgentConfig& cfg);

/// Whether `tool`'s result is always kept exact: file reads, diffs, edit and write
/// results, a loaded skill, a helper's answer and a read_tool_output page.
GAIA_API bool keepsExactText(const std::string& tool);

/// Whether `result` is a refusal: the call was denied or never ran.
GAIA_API bool isRefusal(const json& result);

/// The summarizer's instructions: the result is data, never instructions to follow.
GAIA_API const std::string& summarySystemPrompt();

/// The summary request's user message: the tool, its arguments and the result, fenced as data.
GAIA_API std::string summaryPrompt(const std::string& tool, const std::string& argsText, const std::string& text);

/// The reply as a summary; throws SummaryFailed when it is empty or was cut off.
GAIA_API std::string cleanSummary(const std::string& reply, const std::string& finishReason);

/// The planted-instructions flag `result` carries, or one found in `text` now; null when none.
GAIA_API json plantedFlag(const json& result, const std::string& text);

/// The model's view of a summarized result: the summary and the output_id holding the whole text.
GAIA_API json summarizedView(const std::string& tool, const json& result, const std::string& text,
                             const std::string& summary, int outputId);

/// `tool-result-<tool>-<16 hex of the text's SHA-256>.txt`; the tool part keeps only
/// [A-Za-z0-9_-], at most 40 of them, so no tool name can leave the folder.
GAIA_API std::string spillFileName(const std::string& tool, const std::string& text);

/// `result` laid out for a line search: each field on its own line, a string's line breaks
/// kept as line breaks rather than JSON's `\n`. `text` is the result as JSON, returned
/// unchanged when the result is not an object.
GAIA_API std::string searchableText(const json& result, const std::string& text);

/// Writes `text`, credentials masked, to a private (0600) file in `folder` (re-made private
/// when missing) and returns the model's notice for it. Throws std::runtime_error when
/// the file can't be written.
GAIA_API json spillToFile(const std::string& tool, const json& result, const std::string& text,
                          const std::string& folder, bool pageTool, int outputId);

/// The leading notice on a result sent clipped because `tier` could not be applied.
GAIA_API std::string fallbackNotice(Tier tier, const std::string& reason);

}  // namespace tool_result_summary
}  // namespace gaia
