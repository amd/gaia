// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// A transcript's saved timings and the files written from them: the port of the
// timing and subtitle half of gaiapy's gaia.audio.transcript_analysis.
//
// A transcript <name>.txt (or a refined <name>.transcript.md) keeps its timings beside
// it in <file>.timing.json: {"source", "duration", "speakers": [...], "segments":
// [{"start", "end", "text", "speaker"?}]}. gaiapy and gaiacpp read and write the same file.

#pragma once

#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include "gaia/export.h"

namespace gaia::transcript {

/// A timings file that is missing its segments or holds a malformed one.
class GAIA_API TranscriptError : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

/// One stretch of speech.
struct Segment {
    double start = 0;
    double end = 0;
    std::string text;
    std::string speaker;  ///< empty when no speaker was identified
};

/// The formats export_transcript writes.
GAIA_API const std::vector<std::string>& exportFormats();

/// MM:SS, or HH:MM:SS once a recording passes an hour. Seconds are truncated.
GAIA_API std::string formatTimestamp(double seconds);

/// Seconds from MM:SS or HH:MM:SS (brackets allowed), or nothing.
GAIA_API std::optional<double> parseTimestamp(const std::string& value);

/// "<file>.timing.json" beside a transcript.
GAIA_API std::string timingsPathFor(const std::string& transcriptPath);

/// The timings saved beside a transcript, or an empty object when there are none or
/// they can't be read (as gaiapy: a transcript without timings is still a transcript).
GAIA_API nlohmann::json readTimings(const std::string& transcriptPath);

/// The segments in a timings object. Throws TranscriptError for a malformed one.
GAIA_API std::vector<Segment> segmentsOf(const nlohmann::json& timings);

/// The recording's name, whichever of its transcript files was given.
GAIA_API std::string recordingName(const std::string& transcriptFileName);

/// One "[time] text" line per spoken segment, naming speakers when there are several.
GAIA_API std::vector<std::string> transcriptLines(const std::vector<Segment>& segments);

/// SubRip subtitles.
GAIA_API std::string toSrt(const std::vector<Segment>& segments);

/// WebVTT subtitles.
GAIA_API std::string toVtt(const std::vector<Segment>& segments);

// ---- refine_transcript: speaker turns and their names -------------------------------------

/// A pause this long or longer may start another speaker's turn (seconds).
constexpr double kTurnGapSeconds = 0.8;
/// Turns named in one model call, and the fewest a call is halved to.
constexpr int kRefineTurnsPerCall = 40;
constexpr int kMinTurnsPerCall = 4;
/// The most distinct speakers a recording is given.
constexpr size_t kMaxSpeakers = 8;
/// The reply budget of each naming call.
constexpr int kRefineMaxTokens = 4096;
/// A speaker's paragraph is cut every minute so each keeps a time.
constexpr double kParagraphSeconds = 60.0;

using Turn = std::vector<Segment>;
/// A speaker's name and what they said in one turn.
using Named = std::pair<std::string, std::string>;

/// A recording's voices as diarization found them: who spoke from when to when.
struct SpeakerSpan {
    double start = 0;
    double end = 0;
    std::string speaker;
};

/// The speaker spans in a timings object (empty when diarization did not run).
GAIA_API std::vector<SpeakerSpan> speakersOf(const nlohmann::json& timings);

/// Segments grouped into turns on pauses of at least `gapSeconds`.
GAIA_API std::vector<Turn> turnsFromGaps(const std::vector<Segment>& segments, double gapSeconds = kTurnGapSeconds);

/// Segments grouped into turns by the voice that covers most of each; a segment no voice
/// covers stays with the previous speaker. Returns the turns and each turn's voice.
GAIA_API std::pair<std::vector<Turn>, std::vector<std::string>> turnsFromSpeakers(
    const std::vector<Segment>& segments, const std::vector<SpeakerSpan>& spans);

/// What one turn said, its segments joined.
GAIA_API std::string turnText(const Turn& turn);

/// The prompt that asks the model who speaks each turn of `batch`.
GAIA_API std::string nameTurnsPrompt(const std::vector<Turn>& batch, const std::vector<std::string>& knownSpeakers);

/// "N: Name" lines read into one label per turn; a skipped turn keeps the previous speaker.
GAIA_API std::vector<std::string> parseTurnLabels(const std::string& reply, size_t count);

/// The labels of one naming call made final: a label past the speaker cap joins the previous
/// speaker. Adds new names to `knownSpeakers`.
GAIA_API std::vector<Named> cleanTurnLabels(const std::vector<std::string>& labels, const std::vector<std::string>& texts,
                                            std::vector<std::string>& knownSpeakers);

/// The prompt that asks for real names for separated voices.
GAIA_API std::string nameVoicesPrompt(const std::vector<Named>& named);

/// The prompt that asks which labels from batched naming are the same person, or "" when
/// there are too few labels to merge.
GAIA_API std::string consolidatePrompt(const std::vector<Named>& named);

/// "Old -> New" lines read into a rename map over `known` labels, with chains resolved.
GAIA_API std::vector<std::pair<std::string, std::string>> parseAliasMap(const std::string& reply,
                                                                      const std::vector<std::string>& known);

/// `named` with the renames applied. With `keepDistinct`, a name two voices were both given is dropped.
GAIA_API std::vector<Named> applyAliases(std::vector<Named> named,
                                         std::vector<std::pair<std::string, std::string>> mapping, bool keepDistinct);

/// Consecutive turns by the same speaker joined.
GAIA_API std::vector<Named> mergeAdjacent(const std::vector<Named>& named);

/// The speakers in order of first appearance.
GAIA_API std::vector<std::string> speakersIn(const std::vector<Named>& named);

/// "[time] Name: text" paragraphs, a new one at each change of speaker and every kParagraphSeconds.
GAIA_API std::vector<std::string> timedParagraphs(const std::vector<Turn>& turns, const std::vector<Named>& named);

/// The refined transcript's Markdown.
GAIA_API std::string renderRefined(const std::string& sourcePath, const std::string& sourceStem,
                                   const std::vector<std::string>& speakers, const std::vector<std::string>& paragraphs,
                                   bool acoustic);

/// The refined transcript's timings: `timings` with each segment given its speaker.
GAIA_API nlohmann::json refinedTimings(nlohmann::json timings, const std::vector<Turn>& turns,
                                       const std::vector<Named>& named);

}  // namespace gaia::transcript
