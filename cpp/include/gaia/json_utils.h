// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// JSON parsing utilities for agent responses.
// Ported from Python: src/gaia/agents/base/agent.py
//   - _extract_json_from_response()
//   - validate_json_response()
//   - _parse_llm_response()

#pragma once

#include <functional>
#include <istream>
#include <optional>
#include <string>

#include <nlohmann/json.hpp>

#include "types.h"
#include "gaia/export.h"

namespace gaia {

using json = nlohmann::json;

/// Extract JSON from an LLM response using multiple strategies.
/// Mirrors Python Agent._extract_json_from_response().
///
/// Strategies (in order):
///   1. Extract from ```json ... ``` code blocks
///   2. Bracket-matching to find first complete JSON object
///
/// @param response Raw response string from LLM
/// @return Extracted JSON object, or std::nullopt if extraction failed
GAIA_API std::optional<json> extractJsonFromResponse(const std::string& response);

/// Validate and fix a JSON response string.
/// Mirrors Python Agent.validate_json_response().
///
/// Attempts in order:
///   1. Parse as-is
///   2. Extract from code blocks
///   3. Bracket-matching for first complete JSON object
///   4. Fix common syntax errors (trailing commas, single quotes)
///
/// @param responseText Raw response text
/// @return Validated JSON object
/// @throws std::runtime_error if response cannot be parsed
GAIA_API json validateJsonResponse(const std::string& responseText);

/// Says whether a name is a registered tool.
using ToolNameCheck = std::function<bool(const std::string&)>;

/// Parse an LLM response into a structured ParsedResponse.
/// Mirrors Python Agent._parse_llm_response().
///
/// Handles:
///   - Plain text (conversational) responses
///   - Valid JSON responses
///   - Malformed JSON with fallback extraction
///   - Field-by-field extraction as last resort
///
/// @param response Raw response from LLM
/// @param isTool Whether a name is a registered tool. With it, a call whose arguments sit beside
///               "tool" instead of inside "tool_args" still runs when it follows prose.
/// @return Parsed response structure
GAIA_API ParsedResponse parseLlmResponse(const std::string& response, const ToolNameCheck& isTool = {});

/// Fix common JSON syntax errors.
/// - Remove trailing commas before } or ]
/// - Convert single quotes to double quotes (if no double quotes present)
/// - Strip text before first { or [
///
/// @param text Potentially malformed JSON text
/// @return Fixed text
GAIA_API std::string fixCommonJsonErrors(const std::string& text);

/// Use bracket-matching to extract the first complete JSON object from text.
/// Properly handles nested braces, strings, and escape sequences.
///
/// @param text Text containing JSON
/// @return Extracted JSON string, or empty string if not found
GAIA_API std::string extractFirstJsonObject(const std::string& text);

/// A settings or config file nests a few levels; deeper than this is refused, because
/// copying or printing a JSON value recurses once per level and would overflow the stack.
inline constexpr size_t kMaxConfigJsonDepth = 64;

/// The deepest JSON read from outside the process: a model's reply, a tool's arguments or result,
/// an MCP message, a request body, a line of input, a saved file. Real payloads nest a dozen
/// levels (a JSON Schema with nested objects, a chat with tool calls); 256 leaves them twenty
/// times that and keeps a copy, dump or comparison within a few hundred stack frames.
inline constexpr size_t kMaxWireJsonDepth = 256;

/// How deep `text` nests objects and arrays, read as JSON: brackets inside strings don't count.
GAIA_API size_t jsonNestingDepth(const std::string& text);

/// Whether an already-parsed value nests no deeper than `maxDepth` ("[]" is one level). Walks the
/// value without recursing, so it is safe on a value of any depth. Check a value an embedder
/// hands over before copying, dumping or comparing it.
GAIA_API bool jsonDepthWithin(const json& value, size_t maxDepth = kMaxWireJsonDepth);

/// Parse JSON text that came from outside the process. The depth is counted before the parse.
/// @throws json::parse_error when the text is not valid JSON or nests deeper than `maxDepth`
///         (the message then says how deep it nests and how deep is read).
GAIA_API json parseBoundedJson(const std::string& text, size_t maxDepth = kMaxWireJsonDepth);
GAIA_API json parseBoundedJson(std::istream& in, size_t maxDepth = kMaxWireJsonDepth);

/// The same, returning a discarded value (`is_discarded()`) instead of throwing.
GAIA_API json parseBoundedJsonOrDiscarded(const std::string& text, size_t maxDepth = kMaxWireJsonDepth);
GAIA_API json parseBoundedJsonOrDiscarded(std::istream& in, size_t maxDepth = kMaxWireJsonDepth);

/// Parse the text of a settings or config file.
/// @throws std::runtime_error when it is not valid JSON (trailing content included) or nests
///         deeper than kMaxConfigJsonDepth. The message says which; the caller names the file.
GAIA_API json parseConfigJson(const std::string& text);

} // namespace gaia
