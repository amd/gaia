// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// SSE (Server-Sent Events) parser for OpenAI-compatible streaming endpoints.
//
// Parses text/event-stream responses from POST /chat/completions with
// "stream": true. Extracts choices[0].delta.content tokens and invokes
// a callback for each non-empty token.
//
// Usage:
//   SseParser parser([](const std::string& token) {
//       std::cout << token << std::flush;
//   });
//   // Feed raw HTTP response chunks as they arrive:
//   bool more = parser.feed(data, len);  // false when [DONE] received

#pragma once

#include <algorithm>
#include <functional>
#include <limits>
#include <map>
#include <set>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include "gaia/export.h"
#include "gaia/types.h"

namespace gaia {

using json = nlohmann::json;

namespace detail {

/// One provider request may report cumulative counters in several separate events.
/// Keep missing fields distinct from zero so a partial bill never looks complete.
class ReplyUsage {
public:
    bool observe(const json& usage) {
        if (!usage.is_object()) return false;
        bool progress = update(usage, "prompt_tokens", prompt_);
        progress |= update(usage, "completion_tokens", completion_);
        progress |= update(usage, "total_tokens", total_);
        const auto details = usage.find("prompt_tokens_details");
        if (details != usage.end() && details->is_object()) update(*details, "cached_tokens", cached_);
        return progress;
    }

    UsageStats counts() const {
        UsageStats out;
        out.promptTokens = count(prompt_);
        out.completionTokens = count(completion_);
        out.cachedTokens = (std::min)(out.promptTokens, count(cached_));
        out.peakContextTokens = out.promptAndCompletion();
        out.totalTokens = (std::max)(count(total_), out.peakContextTokens);
        // A chat request always has input. Some servers report zero until the
        // final tally. A zero completion count, on the other hand, can be final.
        out.incomplete = out.promptTokens == 0 || completion_ < 0 || cached_ > prompt_;
        return out;
    }

private:
    static bool update(const json& from, const char* field, double& highest) {
        const auto it = from.find(field);
        if (it == from.end() || !it->is_number()) return false;
        const double value = it->get<double>();
        if (!(value >= 0 && value > highest)) return false;
        highest = value;
        return true;
    }

    static int count(double value) {
        constexpr double maxCount = (std::numeric_limits<int>::max)();
        return static_cast<int>(std::clamp(value, 0.0, maxCount));
    }

    double prompt_ = -1, completion_ = -1, total_ = -1, cached_ = -1;
};

}  // namespace detail

/// Stateful SSE parser for OpenAI-compatible streaming chat completions.
///
/// Thread-safety: NOT thread-safe. Use from a single thread only.
class GAIA_API SseParser {
public:
    using TokenCallback = std::function<void(const std::string& token)>;

    /// Construct with a per-token callback.
    explicit SseParser(TokenCallback cb);

    /// Called with each piece of the model's reasoning (``delta.reasoning_content``), which
    /// is never part of the answer.
    void setReasoningCallback(TokenCallback cb) { reasoning_ = std::move(cb); }

    /// Called each time a ``tool_calls`` delta grows a call, with that call as
    /// written so far: its arguments are incomplete JSON until the stream ends.
    void setToolCallCallback(std::function<void(const ToolCall&)> cb) { toolCallProgress_ = std::move(cb); }

    /// Stop before emitting any later deltas from a reply that must be discarded.
    void setStopOnMalformed(bool stop) { stopOnMalformed_ = stop; }

    /// Counts already reported by the server, even if the stream stopped early.
    UsageStats reportedUsage() const;

    /// Feed raw HTTP response bytes into the parser.
    ///
    /// May invoke the token callback zero or more times per call. Buffers
    /// partial lines across calls so chunks may be split anywhere.
    ///
    /// @param data  Pointer to raw bytes (not NUL-terminated)
    /// @param len   Number of bytes
    /// @return false on [DONE] or, with setStopOnMalformed(true), the first malformed event.
    bool feed(const char* data, size_t len);

    /// Return true if the [DONE] sentinel has been received.
    bool done() const { return done_; }

    /// Return true if the server said the reply is over: a ``finish_reason`` or [DONE].
    bool finished() const { return done_ || hasFinishReason_; }

    /// Return true if any reasoning text has arrived.
    bool hasReasoning() const { return hasReasoning_; }

    /// Return true if at least one token has been emitted via the callback.
    bool hasTokens() const { return hasTokens_; }

    /// Native tool calls accumulated from ``choices[0].delta.tool_calls``.
    ///
    /// Servers fragment these across chunks: the first delta for an index
    /// carries the id and (usually) the function name, and the JSON argument
    /// string then arrives in arbitrary pieces. A server may instead send the
    /// arguments already decoded, as one JSON object; that object is kept as the
    /// call's arguments. Arguments of any other type, or an object mixed with
    /// text pieces or with a different object for the same call, make the event
    /// malformed (see malformedEventCount()). Entries are returned ordered by
    /// their ``index`` field, which is how parallel calls are distinguished.
    /// Valid only once done() is true — the arguments string is incomplete
    /// before then.
    std::vector<ToolCall> toolCalls() const;

    /// Return true if any tool_calls delta has been seen.
    bool hasToolCalls() const { return invalidToolList_ || !toolCallsByIndex_.empty(); }

    /// A complete JSON event can contain a broken list of calls. Keep reading
    /// the text and usage but withhold every call, including any earlier ones.
    bool invalidToolList() const { return invalidToolList_; }

    /// Number of distinct tool calls begun so far, complete or not.
    size_t toolCallCount() const { return toolCallsByIndex_.size(); }

    /// Process a final line the server sent without a trailing newline.
    ///
    /// Call once after the transport reports end-of-body. Without it an
    /// unterminated last event (often an error object) is never seen.
    void finish();

    /// Return true if a ``data:`` event carried a top-level ``error`` object.
    bool hasError() const { return !errorEvent_.is_null(); }

    /// The first ``data:`` event that carried an ``error`` (null if none).
    const json& errorEvent() const { return errorEvent_; }

    /// Number of ``data:`` events that were not valid chat-completion JSON.
    ///
    /// A malformed event is a lost delta, so callers must treat a non-zero
    /// count as a failed stream rather than a short answer.
    size_t malformedEventCount() const { return malformedEvents_; }

    /// Payload of the first malformed event (truncated), for error messages.
    const std::string& firstMalformedEvent() const { return firstMalformed_; }

    /// Number of events so far that carried new output: answer or reasoning text, a piece
    /// of a tool call, a token count (prompt, completion or total) higher than any seen so far
    /// in this stream, or ``[DONE]``. Comment lines, empty events, empty deltas and token
    /// counts that repeat or go back never count, so a caller can tell a server that is still
    /// producing from one that is only keeping the connection open.
    size_t progressCount() const { return progress_; }

private:
    /// Process one complete SSE line (after newline stripping).
    void processLine(const std::string& line);

    /// Handle the payload of a data: SSE line.
    void processData(const std::string& payload);

    /// Merge one ``delta.tool_calls`` array into the accumulator.
    /// Throws, for processData to record, on arguments that cannot be kept as sent.
    /// @return true when a call gained an id, a name or arguments
    bool accumulateToolCalls(const json& deltaToolCalls);

    void recordMalformed(const std::string& data);

    TokenCallback callback_;
    std::string   buffer_;     // Accumulates partial lines across feed() calls
    TokenCallback reasoning_;
    std::function<void(const ToolCall&)> toolCallProgress_;
    bool          done_      = false;
    bool          hasFinishReason_ = false;
    bool          hasTokens_ = false;
    bool          hasReasoning_ = false;
    bool          stopOnMalformed_ = false;
    bool          invalidToolList_ = false;
    json          errorEvent_;
    size_t        malformedEvents_ = 0;
    std::string   firstMalformed_;
    size_t        progress_ = 0;
    detail::ReplyUsage usage_;

    // Keyed by the delta's ``index`` so parallel calls stay separate and
    // out-of-order chunks land in the right slot. std::map keeps index order.
    std::map<int, ToolCall> toolCallsByIndex_;
    // Slot of the last id-carrying delta that had no ``index``; its fragments follow it there.
    int unindexedSlot_ = -1;
    // Slots whose arguments arrived as one decoded object rather than as text.
    std::set<int> decodedSlots_;
};

} // namespace gaia
