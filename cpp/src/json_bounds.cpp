// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The nesting limit on JSON read from outside. Its own file, so a program that only
// reads config does not link the model-reply parser in json_utils.cpp with it.

#include "gaia/json_utils.h"

#include <istream>
#include <iterator>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

namespace gaia {

size_t jsonNestingDepth(const std::string& text) {
    size_t depth = 0, deepest = 0;
    bool inString = false, escaped = false;
    for (const char c : text) {
        if (inString) {
            if (escaped) escaped = false;
            else if (c == '\\') escaped = true;
            else if (c == '"') inString = false;
        } else if (c == '"') {
            inString = true;
        } else if (c == '{' || c == '[') {
            ++depth;
            if (depth > deepest) deepest = depth;
        } else if (c == '}' || c == ']') {
            if (depth > 0) --depth;
        }
    }
    return deepest;
}

bool jsonDepthWithin(const json& value, size_t maxDepth) {
    std::vector<std::pair<const json*, size_t>> open;  // an explicit stack: no recursion
    if (value.is_structured()) open.emplace_back(&value, 1);
    while (!open.empty()) {
        const auto [node, depth] = open.back();
        open.pop_back();
        if (depth > maxDepth) return false;
        for (const json& child : *node) {
            if (child.is_structured()) open.emplace_back(&child, depth + 1);
        }
    }
    return true;
}

namespace {
std::string slurp(std::istream& in) {
    return std::string((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
}
}  // namespace

json parseBoundedJson(const std::string& text, size_t maxDepth) {
    const size_t depth = jsonNestingDepth(text);
    if (depth > maxDepth) {
        throw json::parse_error::create(101, 0,
                                        "it nests " + std::to_string(depth) + " levels deep, and at most " +
                                            std::to_string(maxDepth) + " are read",
                                        nullptr);
    }
    return json::parse(text);
}

json parseBoundedJson(std::istream& in, size_t maxDepth) { return parseBoundedJson(slurp(in), maxDepth); }

json parseBoundedJsonOrDiscarded(const std::string& text, size_t maxDepth) {
    if (jsonNestingDepth(text) > maxDepth) return json(json::value_t::discarded);
    return json::parse(text, nullptr, false);
}

json parseBoundedJsonOrDiscarded(std::istream& in, size_t maxDepth) {
    return parseBoundedJsonOrDiscarded(slurp(in), maxDepth);
}

json parseConfigJson(const std::string& text) {
    try {
        return parseBoundedJson(text, kMaxConfigJsonDepth);
    } catch (const json::parse_error& e) {
        throw std::runtime_error(e.what());
    }
}

}  // namespace gaia
