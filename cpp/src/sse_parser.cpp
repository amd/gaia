// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/sse_parser.h"
#include "gaia/json_utils.h"

#include <algorithm>
#include <limits>

namespace gaia {

namespace {
// Tool-call arguments that can be neither kept as sent nor joined to what came before.
struct UnusableArguments {};
}  // namespace

SseParser::SseParser(TokenCallback cb) : callback_(std::move(cb)) {}

UsageStats SseParser::reportedUsage() const {
    // A repeated usage event reports the same work. Don't add it twice.
    const auto count = [](double n) {
        constexpr double maxCount = (std::numeric_limits<int>::max)();
        return static_cast<int>(std::clamp(n, 0.0, maxCount));
    };
    UsageStats usage;
    usage.promptTokens = count(highestUsage_[0]);
    usage.completionTokens = count(highestUsage_[1]);
    usage.peakContextTokens = count(double(usage.promptTokens) + usage.completionTokens);
    usage.totalTokens = (std::max)(count(highestUsage_[2]), usage.peakContextTokens);
    return usage;
}

bool SseParser::feed(const char* data, size_t len) {
    if (done_ || (stopOnMalformed_ && malformedEvents_)) return false;

    buffer_.append(data, len);

    // Process all complete lines in the buffer
    size_t pos = 0;
    while (pos < buffer_.size()) {
        const size_t nl = buffer_.find('\n', pos);
        if (nl == std::string::npos) break; // Incomplete line — wait for more data

        // Extract the line, stripping trailing \r if present (\r\n support)
        std::string line = buffer_.substr(pos, nl - pos);
        if (!line.empty() && line.back() == '\r') {
            line.pop_back();
        }

        processLine(line);
        if (stopOnMalformed_ && malformedEvents_) {
            buffer_.clear();
            return false;
        }
        pos = nl + 1;

        if (done_) break;
    }

    // Remove consumed bytes from the buffer
    if (pos > 0) {
        buffer_.erase(0, pos);
    }

    return !done_;
}

void SseParser::processLine(const std::string& line) {
    // Empty lines are SSE event separators — ignore
    if (line.empty()) return;

    // SSE comments start with ':'
    if (line[0] == ':') return;

    // Handle data: lines — strip the prefix and process the payload
    if (line.size() >= 6 && line.substr(0, 6) == "data: ") {
        processData(line.substr(6));
    } else if (line.size() >= 5 && line.substr(0, 5) == "data:") {
        processData(line.substr(5));
    }
    // Ignore event:, id:, retry: lines — not needed for chat completions
}

void SseParser::processData(const std::string& payload) {
    // Trim a single leading space that SSE may add after 'data:'
    const std::string& data = (!payload.empty() && payload[0] == ' ')
                              ? payload.substr(1) : payload;

    // [DONE] sentinel signals end of stream
    if (data == "[DONE]") {
        done_ = true;
        ++progress_;
        return;
    }

    // An empty data: field is legal SSE (keep-alive shims send one).
    if (data.empty()) return;

    struct Progress {
        size_t& count;
        bool made = false;
        ~Progress() { count += made ? 1 : 0; }
    } progress{progress_};

    std::string token;
    try {
        const json j = parseBoundedJson(data);

        if (j.is_object() && j.contains("error") && !j["error"].is_null()) {
            if (errorEvent_.is_null()) errorEvent_ = j;
            return;
        }

        // Only a count above any seen before is progress; resent, reordered or falling counts are not.
        if (j.contains("usage") && j["usage"].is_object()) {
            const auto& usage = j["usage"];
            const char* const keys[] = {"prompt_tokens", "completion_tokens", "total_tokens"};
            for (size_t i = 0; i < 3; ++i) {
                const auto it = usage.find(keys[i]);
                if (it == usage.end() || !it->is_number()) continue;
                const double n = it->get<double>();
                if (n >= 0 && n > highestUsage_[i]) {
                    highestUsage_[i] = n;
                    progress.made = true;
                }
            }
        }

        if (!j.contains("choices") || !j["choices"].is_array() || j["choices"].empty()) {
            return;
        }

        const auto& choice = j["choices"][0];
        // Some servers send an empty finish_reason with every piece.
        if (const auto finish = choice.find("finish_reason");
            finish != choice.end() && finish->is_string() && !finish->get_ref<const std::string&>().empty()) {
            hasFinishReason_ = true;
        }
        if (!choice.contains("delta")) return;

        const auto& delta = choice["delta"];

        if (delta.contains("tool_calls") && delta["tool_calls"].is_array()) {
            if (accumulateToolCalls(delta["tool_calls"])) progress.made = true;
        }

        for (const char* key : {"reasoning_content", "reasoning"}) {
            if (delta.contains(key) && delta[key].is_string() && !delta[key].get_ref<const std::string&>().empty()) {
                progress.made = true;
                hasReasoning_ = true;
                if (reasoning_) reasoning_(delta[key].get<std::string>());
                break;
            }
        }

        if (!delta.contains("content") || delta["content"].is_null()) return;

        token = delta["content"].get<std::string>();
    } catch (const json::exception&) {
        recordMalformed(data);
        return;
    } catch (const UnusableArguments&) {
        recordMalformed(data);
        return;
    }

    if (!token.empty()) {
        hasTokens_ = true;
        progress.made = true;
        callback_(token);
    }
}

void SseParser::recordMalformed(const std::string& data) {
    if (malformedEvents_++ == 0) {
        constexpr size_t kMaxSnippet = 200;
        firstMalformed_ = data.size() > kMaxSnippet ? data.substr(0, kMaxSnippet) + "..."
                                                    : data;
    }
}

void SseParser::finish() {
    if (done_ || buffer_.empty()) return;
    std::string line;
    line.swap(buffer_);
    if (!line.empty() && line.back() == '\r') line.pop_back();
    processLine(line);
}

bool SseParser::accumulateToolCalls(const json& deltaToolCalls) {
    int positional = 0;
    bool grew = false;
    for (const auto& entry : deltaToolCalls) {
        if (!entry.is_object()) continue;

        // A delta carrying an `id` is a first-or-restated call; one without is a
        // continuation fragment. That distinction is what keeps a repeated
        // `{"id":..,"name":"echo"}` from accumulating into "echoecho" while
        // still reassembling a genuinely split name.
        const bool hasId = entry.contains("id") && entry["id"].is_string() &&
                           !entry["id"].get<std::string>().empty();

        // `index` is how parallel calls stay apart across deltas. When a server
        // omits it, fall back to the entry's position within THIS delta —
        // servers that drop `index` send the whole array in one delta, so
        // slotting everything at 0 would merge N calls into one mangled call.
        int index = positional;
        if (entry.contains("index") && entry["index"].is_number_integer()) {
            index = entry["index"].get<int>();
        } else if (hasId) {
            // Without `index`, a new id is a new call even when it arrives in a later delta.
            const std::string id = entry["id"].get<std::string>();
            const auto held = toolCallsByIndex_.find(index);
            if (held != toolCallsByIndex_.end() && !held->second.id.empty() && held->second.id != id) {
                index = toolCallsByIndex_.rbegin()->first + 1;
                for (const auto& [slot, call] : toolCallsByIndex_) {
                    if (call.id == id) index = slot;
                }
            }
            if (positional == 0) unindexedSlot_ = index;
        } else if (positional == 0 && unindexedSlot_ >= 0) {
            index = unindexedSlot_;
        }
        ++positional;
        auto [slot, inserted] = toolCallsByIndex_.try_emplace(index);
        ToolCall& tc = slot->second;
        const bool gainedId = tc.id.empty() && hasId;
        if (gainedId) {
            tc.id = entry["id"].get<std::string>();
            grew = true;
        }

        if (!entry.contains("function") || !entry["function"].is_object()) {
            // A slot or id can arrive before the function. The call has already begun.
            if (toolCallProgress_ && (inserted || gainedId)) toolCallProgress_(tc);
            continue;
        }
        const auto& fn = entry["function"];

        if (fn.contains("name") && fn["name"].is_string()) {
            if (hasId) {
                tc.name = fn["name"].get<std::string>();   // (re)statement
            } else {
                tc.name += fn["name"].get<std::string>();  // continuation
            }
            grew = grew || !fn["name"].get_ref<const std::string&>().empty();
        }
        if (fn.contains("arguments") && !fn["arguments"].is_null()) {
            const json& args = fn["arguments"];
            const bool decoded = decodedSlots_.count(index) > 0;
            if (args.is_string()) {
                const std::string& piece = args.get_ref<const std::string&>();
                // Text cannot continue an object that already arrived whole.
                if (decoded && !piece.empty()) throw UnusableArguments{};
                tc.arguments += piece;
                grew = grew || !piece.empty();
            } else if (args.is_object() || (args.is_array() && args.empty())) {
                // A decoded [] is an empty argument map, complete just like {}.
                std::string whole = args.is_array() ? "{}" : args.dump();
                if (tc.arguments.empty()) {
                    tc.arguments = std::move(whole);
                    decodedSlots_.insert(index);
                    grew = true;
                } else if (!decoded || tc.arguments != whole) {
                    throw UnusableArguments{};
                }
            } else {
                throw UnusableArguments{};
            }
        }
        if (toolCallProgress_) toolCallProgress_(tc);
    }
    return grew;
}

std::vector<ToolCall> SseParser::toolCalls() const {
    std::vector<ToolCall> out;
    out.reserve(toolCallsByIndex_.size());
    for (const auto& [index, tc] : toolCallsByIndex_) {
        (void)index;
        out.push_back(tc);
    }
    return out;
}

} // namespace gaia
