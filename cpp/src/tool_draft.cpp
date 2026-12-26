// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/tool_draft.h"
#include "utf8_encode.h"

#include <algorithm>
#include <cctype>
#include <cstdint>
#include <exception>

namespace gaia {

namespace {

/// Offset just past `"key" : "`, or npos when the field has not started.
size_t valueStart(const std::string& arguments, const std::string& key) {
    const std::string quoted = "\"" + key + "\"";
    for (size_t at = arguments.find(quoted); at != std::string::npos; at = arguments.find(quoted, at + 1)) {
        size_t i = at + quoted.size();
        while (i < arguments.size() && std::isspace(static_cast<unsigned char>(arguments[i]))) ++i;
        if (i >= arguments.size() || arguments[i] != ':') continue;
        ++i;
        while (i < arguments.size() && std::isspace(static_cast<unsigned char>(arguments[i]))) ++i;
        if (i < arguments.size() && arguments[i] == '"') return i + 1;
    }
    return std::string::npos;
}

/// Whether boolean `key` has fully arrived as true in `arguments`. A partly
/// written value ("tru") is not true yet, and a false one never is.
bool writtenTrue(const std::string& arguments, const std::string& key) {
    const std::string quoted = "\"" + key + "\"";
    for (size_t at = arguments.find(quoted); at != std::string::npos; at = arguments.find(quoted, at + 1)) {
        size_t i = at + quoted.size();
        while (i < arguments.size() && std::isspace(static_cast<unsigned char>(arguments[i]))) ++i;
        if (i >= arguments.size() || arguments[i] != ':') continue;
        ++i;
        while (i < arguments.size() && std::isspace(static_cast<unsigned char>(arguments[i]))) ++i;
        if (arguments.compare(i, 4, "true") != 0) continue;
        const size_t end = i + 4;
        if (end >= arguments.size() || !std::isalnum(static_cast<unsigned char>(arguments[end]))) return true;
    }
    return false;
}

/// Four hex digits at `at`, or nullopt when they are cut off or not hex.
std::optional<std::uint32_t> hex4(const std::string& s, size_t at) {
    if (at + 4 > s.size()) return std::nullopt;
    std::uint32_t unit = 0;
    for (size_t i = at; i < at + 4; ++i) {
        const unsigned char c = static_cast<unsigned char>(s[i]);
        if (!std::isxdigit(c)) return std::nullopt;
        unit = unit * 16 + (std::isdigit(c) ? c - '0' : std::tolower(c) - 'a' + 10);
    }
    return unit;
}

/// Drops a multi-byte character the stream cut in half at the end.
void dropCutCharacter(std::string& text) {
    size_t lead = text.size();
    while (lead > 0 && (static_cast<unsigned char>(text[lead - 1]) & 0xC0) == 0x80) --lead;
    if (lead == 0) return;
    const unsigned char first = static_cast<unsigned char>(text[lead - 1]);
    const size_t need = first >= 0xF0 ? 4 : first >= 0xE0 ? 3 : first >= 0xC0 ? 2 : 1;
    if (need > 1 && text.size() - (lead - 1) < need) text.erase(lead - 1);
}

}  // namespace

std::optional<std::string> partialJsonString(const std::string& arguments, const std::string& key) {
    size_t i = valueStart(arguments, key);
    if (i == std::string::npos) return std::nullopt;
    const size_t n = arguments.size();
    std::string out;
    bool closed = false;
    while (i < n) {
        const char ch = arguments[i];
        if (ch == '"') {
            closed = true;
            break;
        }
        if (ch != '\\') {
            out.push_back(ch);
            ++i;
            continue;
        }
        if (i + 1 >= n) break;
        const char esc = arguments[i + 1];
        if (esc != 'u') {
            switch (esc) {
                case 'n': out.push_back('\n'); break;
                case 't': out.push_back('\t'); break;
                case 'r': out.push_back('\r'); break;
                case 'b': out.push_back('\b'); break;
                case 'f': out.push_back('\f'); break;
                default: out.push_back(esc); break;  // \" \\ \/
            }
            i += 2;
            continue;
        }
        auto unit = hex4(arguments, i + 2);
        if (!unit) break;
        if (*unit >= 0xDC00 && *unit <= 0xDFFF) break;
        size_t used = 6;
        if (*unit >= 0xD800 && *unit <= 0xDBFF) {
            // Half of a pair: alone it cannot be encoded as UTF-8.
            if (arguments.compare(i + 6, 2, "\\u") != 0) break;
            const auto low = hex4(arguments, i + 8);
            if (!low || *low < 0xDC00 || *low > 0xDFFF) break;
            unit = 0x10000 + ((*unit - 0xD800) << 10) + (*low - 0xDC00);
            used = 12;
        }
        detail::appendUtf8(out, *unit);
        i += used;
    }
    if (!closed) dropCutCharacter(out);
    return out;
}

std::optional<ToolCallDraft> toolCallDraft(const ToolInfo& tool, const std::string& arguments) {
    if (tool.draftArgument.empty()) return std::nullopt;
    auto text = partialJsonString(arguments, tool.draftArgument);
    if (!text || text->empty()) return std::nullopt;
    ToolCallDraft draft{std::move(*text), ""};
    // An appending write's draft is only the new part: say so, so a preview
    // can show it as added to the end rather than as the whole file.
    const bool takesAppend = std::any_of(tool.parameters.begin(), tool.parameters.end(), [](const ToolParameter& p) {
        return p.name == "append" && p.type == ToolParamType::BOOLEAN;
    });
    draft.append = takesAppend && writtenTrue(arguments, "append");
    if (!tool.draftTarget) return draft;

    // Only an argument written before the draft text is whole.
    const size_t draftAt = arguments.find("\"" + tool.draftArgument + "\"");
    json written = json::object();
    for (const auto& param : tool.parameters) {
        if (param.name == tool.draftArgument || param.type != ToolParamType::STRING) continue;
        const size_t at = arguments.find("\"" + param.name + "\"");
        if (at == std::string::npos || at >= draftAt) continue;
        if (auto value = partialJsonString(arguments, param.name)) written[param.name] = std::move(*value);
    }
    if (written.empty()) return draft;
    try {
        draft.target = tool.draftTarget(written);
    } catch (const std::exception&) {
        // The call itself reports a bad path when it runs; the draft goes unnamed.
        draft.target.clear();
    }
    return draft;
}

ToolDraftReporter::ToolDraftReporter(FindTool findTool, Sink sink, std::chrono::milliseconds interval, Clock clock)
    : findTool_(std::move(findTool)), sink_(std::move(sink)), interval_(interval), clock_(std::move(clock)) {}

void ToolDraftReporter::onToolCall(const ToolCall& call) {
    const ToolInfo* tool = findTool_(call.name);
    if (tool == nullptr || tool->draftArgument.empty()) return;
    const auto now = clock_();
    if (next_ && now < *next_) return;
    const auto draft = toolCallDraft(*tool, call.arguments);
    if (!draft) return;
    next_ = now + interval_;
    sink_(call.name, *draft);
}

}  // namespace gaia
