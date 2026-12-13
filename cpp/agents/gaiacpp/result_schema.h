// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The JSON Schema check behind `gaiacpp -p --json-schema`: a caller's schema, and
// whether an answer meets it. Only the keywords listed in resultSchemaKeywords()
// are checked; a schema that uses any other is refused up front rather than
// passed with part of it unchecked.

#pragma once

#include <optional>
#include <string>
#include <vector>

#include <gaia/types.h>

namespace gaia {

/// The keywords the check applies, and those it reads as notes only (title, description...).
const std::vector<std::string>& resultSchemaKeywords();

/// What is wrong with `schema` as a --json-schema, or "" when it can be checked in full:
/// a keyword outside resultSchemaKeywords(), a value of the wrong kind, or a $ref that
/// does not point inside the schema.
std::string resultSchemaProblem(const json& schema);

/// Every way `value` breaks `schema`, one "<where>: <what>" line each ($ for the whole
/// value, $.name and $[0] below it). Empty when `value` meets the schema. `schema` must
/// have passed resultSchemaProblem().
std::vector<std::string> resultSchemaErrors(const json& value, const json& schema);

/// The JSON value an answer holds: the whole text, or the one fenced ```json block it is.
/// nullopt when the text is not a single JSON value.
std::optional<json> answerAsJson(const std::string& answer);

}  // namespace gaia
