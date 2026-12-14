// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// transcribe_media's engine: the port of gaiapy's gaia.audio.lemonade_asr.
//
// A 16 kHz WAV goes to Lemonade's /audio/transcriptions in chunks of at most 40 minutes,
// overlapping by 30 s and cut at the overlap's midpoint, each finished chunk kept on disk so a
// failure late in a long recording costs none of the earlier ones. Whisper sometimes repeats
// one line over and over; such a run is re-decoded from just its sound, and one that still
// loops is kept once and reported as unclear.

#pragma once

#include <functional>
#include <optional>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include "gaia/export.h"

namespace gaia::asr {

inline const char* const kDefaultModel = "Whisper-Large-v3-Turbo";
constexpr double kMaxChunkSeconds = 40 * 60;
constexpr double kChunkOverlapSeconds = 30;
constexpr int kLoopMinRepeats = 5;
constexpr int kLoopRepairPasses = 3;
constexpr double kSilenceDbfs = -50;
constexpr double kQuietGapSeconds = 3;
constexpr double kConfidenceThreshold = 0.6;
constexpr size_t kContextWords = 6;

class AsrError : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

struct Word {
    std::string word;
    double start = 0, end = 0, probability = 0;
};

struct Segment {
    double start = 0, end = 0;
    std::string text;
    double avgLogprob = 0;
    std::vector<Word> words;
};

struct LowConfidenceSpan {
    std::string text, context;
    double start = 0, end = 0, minProbability = 0;
};

struct Transcript {
    std::vector<Segment> segments;
    std::string language;
    double duration = 0;
    std::string model;
    std::string rawText;
    std::vector<std::pair<double, double>> unclearSpans;
    /// The whole transcript as one string.
    std::string text() const;
    /// Runs of words below `threshold`, with `contextWords` either side. Throws AsrError
    /// when there are segments but none carries word confidence.
    std::vector<LowConfidenceSpan> lowConfidenceSpans(double threshold = kConfidenceThreshold,
                                                      size_t contextWords = kContextWords) const;
};

struct Chunk {
    int index = 0;
    double start = 0, end = 0;
};

/// A 16-bit PCM (or other) WAV file's layout.
struct WavInfo {
    int channels = 0, sampleWidth = 0, rate = 0;
    uint64_t frames = 0;
    uint64_t dataOffset = 0;
    double seconds() const { return rate ? static_cast<double>(frames) / rate : 0; }
};

/// Reads a WAV header. Throws AsrError when it is not a PCM WAV.
GAIA_API WavInfo readWavInfo(const std::string& path);
/// Writes [start, end) seconds of `source` as its own WAV.
GAIA_API void writeWavSpan(const std::string& source, double start, double end, const std::string& dest);
/// The stretches of [start, end) that aren't silence; pauses under kQuietGapSeconds are kept.
GAIA_API std::vector<std::pair<double, double>> loudParts(const std::string& source, double start, double end);

/// How a recording of `seconds` is split for upload.
GAIA_API std::vector<Chunk> chunkPlan(double seconds);
/// One transcript per chunk, each in its own timeline, made into one.
GAIA_API Transcript mergeChunks(const std::vector<Transcript>& parts, const std::vector<Chunk>& chunks);

/// The words of a line, lower-cased, without a leading "and", "but", "so" or "or".
GAIA_API std::string loopKey(const std::string& text);
/// Python's difflib.SequenceMatcher(None, a, b).ratio(), over code points.
GAIA_API double similarity(const std::string& a, const std::string& b);
/// [first, stop) of the first run of at least kLoopMinRepeats near-identical segments starting
/// at or after `after` seconds.
GAIA_API std::optional<std::pair<size_t, size_t>> findLoop(const std::vector<Segment>& segments, double after = 0);

/// True for Lemonade's NPU (FLM) Whisper builds, which return no timestamps.
GAIA_API bool isFlmModel(const std::string& model);

/// A /audio/transcriptions verbose_json reply.
GAIA_API Transcript parseTranscript(const nlohmann::json& payload, const std::string& model);

struct TranscribeHooks {
    /// Sends one WAV and returns the reply; throws AsrError with the reason.
    std::function<nlohmann::json(const std::string& wavPath)> post;
    /// A line for the user, once per chunk and per repair.
    std::function<void(const std::string&)> progress;
    /// After each chunk, the fraction of the recording done.
    std::function<void(double)> chunkDone;
    /// Where finished chunks are kept; empty keeps none.
    std::string checkpointDir;
    /// Where span WAVs are written while they are sent.
    std::string scratchDir;
};

/// Transcribes a 16 kHz WAV, chunked, checkpointed and with loops repaired.
GAIA_API Transcript transcribeWav(const std::string& wavPath, const std::string& model, const TranscribeHooks& hooks);

/// Repeated lines re-decoded from their sound, or kept once and reported as unclear.
GAIA_API void repairLoops(Transcript& transcript, const std::string& source, const TranscribeHooks& hooks);

}  // namespace gaia::asr
