// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The JSON Schema check behind `gaiacpp -p --json-schema`.

#include <gtest/gtest.h>

#include <string>
#include <vector>

#include "../agents/gaiacpp/result_schema.h"

using gaia::json;

namespace {

std::string joined(const std::vector<std::string>& lines) {
    std::string s;
    for (const auto& l : lines) s += l + "\n";
    return s;
}

bool mentions(const std::vector<std::string>& lines, const std::string& text) {
    return joined(lines).find(text) != std::string::npos;
}

const json kFindings = json::parse(R"({
  "type": "object",
  "required": ["files", "verdict"],
  "additionalProperties": false,
  "properties": {
    "verdict": {"enum": ["pass", "fail"]},
    "files": {
      "type": "array", "minItems": 1,
      "items": {
        "type": "object", "required": ["path", "line"],
        "properties": {"path": {"type": "string", "minLength": 1}, "line": {"type": "integer", "minimum": 1}}
      }
    }
  }
})");

}  // namespace

TEST(ResultSchema, AValueThatMeetsTheSchemaHasNoErrors) {
    const json v = json::parse(R"({"verdict": "fail", "files": [{"path": "a.cpp", "line": 3}]})");
    EXPECT_TRUE(gaia::resultSchemaErrors(v, kFindings).empty()) << joined(gaia::resultSchemaErrors(v, kFindings));
    EXPECT_TRUE(gaia::resultSchemaErrors(json::parse(R"({"verdict":"pass","files":[{"path":"b","line":2.0}]})"),
                                         kFindings).empty())
        << "2.0 is a whole number";
}

TEST(ResultSchema, EveryBreakIsNamedWithWhereItIs) {
    const json v = json::parse(R"({"files": [{"path": "", "line": 0}, {"line": "7"}], "extra": 1})");
    const auto errors = gaia::resultSchemaErrors(v, kFindings);
    EXPECT_TRUE(mentions(errors, "$.verdict: required, but missing")) << joined(errors);
    EXPECT_TRUE(mentions(errors, "$.extra: not a property this schema allows")) << joined(errors);
    EXPECT_TRUE(mentions(errors, "$.files[0].path: shorter than 1")) << joined(errors);
    EXPECT_TRUE(mentions(errors, "$.files[0].line: below the minimum 1")) << joined(errors);
    EXPECT_TRUE(mentions(errors, "$.files[1].path: required, but missing")) << joined(errors);
    EXPECT_TRUE(mentions(errors, "$.files[1].line: expected integer, got string")) << joined(errors);
}

TEST(ResultSchema, TheWholeValueMustBeTheRightKind) {
    const auto errors = gaia::resultSchemaErrors(json("a list of files"), kFindings);
    ASSERT_EQ(errors.size(), 1u) << joined(errors);
    EXPECT_EQ(errors[0], "$: expected object, got string");
    EXPECT_TRUE(gaia::resultSchemaErrors(json::array({1, 2}), json{{"type", "array"}, {"items", {{"type", "integer"}}}})
                    .empty());
    EXPECT_FALSE(gaia::resultSchemaErrors(json(1.5), json{{"type", "integer"}}).empty());
    EXPECT_TRUE(gaia::resultSchemaErrors(json(nullptr), json{{"type", json::array({"string", "null"})}}).empty());
}

TEST(ResultSchema, CombinersRefsAndStringRulesAreChecked) {
    const json schema = json::parse(R"({
      "$defs": {"id": {"type": "string", "pattern": "^[A-Z]+-[0-9]+$"}},
      "type": "object",
      "properties": {
        "ticket": {"$ref": "#/$defs/id"},
        "size": {"oneOf": [{"type": "integer"}, {"type": "string", "maxLength": 2}]},
        "tags": {"type": "array", "uniqueItems": true, "maxItems": 2},
        "score": {"type": "number", "exclusiveMaximum": 1, "multipleOf": 0.25},
        "note": {"not": {"const": ""}}
      }
    })");
    ASSERT_EQ(gaia::resultSchemaProblem(schema), "");
    EXPECT_TRUE(gaia::resultSchemaErrors(json::parse(R"({"ticket":"GAIA-12","size":3,"tags":["a"],"score":0.5,"note":"x"})"),
                                         schema).empty());
    const auto errors = gaia::resultSchemaErrors(
        json::parse(R"({"ticket":"gaia 12","size":"big","tags":["a","a","b"],"score":1,"note":""})"), schema);
    EXPECT_TRUE(mentions(errors, "$.ticket: does not match the pattern")) << joined(errors);
    EXPECT_TRUE(mentions(errors, "$.size: must match exactly one of the oneOf choices, matches 0")) << joined(errors);
    EXPECT_TRUE(mentions(errors, "$.tags: more than 2 items")) << joined(errors);
    EXPECT_TRUE(mentions(errors, "$.tags: items 0 and 1 are the same")) << joined(errors);
    EXPECT_TRUE(mentions(errors, "$.score: must be below 1")) << joined(errors);
    EXPECT_TRUE(mentions(errors, "$.note: matches a schema it must not match")) << joined(errors);
}

TEST(ResultSchema, StringLengthCountsCharactersNotBytes) {
    const json schema = {{"type", "string"}, {"maxLength", 2}};
    EXPECT_TRUE(gaia::resultSchemaErrors(json("\xC3\xA9\xC3\xA9"), schema).empty()) << "two characters, four bytes";
    EXPECT_FALSE(gaia::resultSchemaErrors(json("abc"), schema).empty());
}

TEST(ResultSchema, ASchemaWithAKeywordThatIsNotCheckedIsRefusedNotHalfChecked) {
    EXPECT_EQ(gaia::resultSchemaProblem(kFindings), "");
    EXPECT_EQ(gaia::resultSchemaProblem(json{{"type", "object"}, {"title", "notes only"}, {"format", "date"}}), "");
    const std::string ifThen = gaia::resultSchemaProblem(json{{"if", {{"type", "string"}}}, {"then", true}});
    EXPECT_NE(ifThen.find("\"if\" is not a keyword gaiacpp checks"), std::string::npos) << ifThen;
    const std::string nested =
        gaia::resultSchemaProblem(json{{"properties", {{"a", {{"patternProperties", json::object()}}}}}});
    EXPECT_NE(nested.find("#/properties/a"), std::string::npos) << nested;
    EXPECT_NE(gaia::resultSchemaProblem(json{{"type", "text"}}).find("not a JSON type"), std::string::npos);
    EXPECT_NE(gaia::resultSchemaProblem(json{{"$ref", "https://example.com/s.json"}}).find("is not a schema gaiacpp can follow"),
              std::string::npos);
    EXPECT_NE(gaia::resultSchemaProblem(json{{"pattern", "("}}).find("not a regular expression"), std::string::npos);
    EXPECT_NE(gaia::resultSchemaProblem(json::array()).find("must be a JSON object"), std::string::npos);
}

TEST(ResultSchema, ASelfReferringSchemaStopsInsteadOfLoopingForever) {
    const json schema = {{"$ref", "#"}};
    ASSERT_EQ(gaia::resultSchemaProblem(schema), "");
    const auto errors = gaia::resultSchemaErrors(json(1), schema);
    EXPECT_TRUE(mentions(errors, "too deeply")) << joined(errors);
}

TEST(ResultSchema, AnAnswerIsReadAsJsonWholeOrInOneFence) {
    EXPECT_EQ(gaia::answerAsJson(R"( {"a": 1} )").value_or(json()), json({{"a", 1}}));
    EXPECT_EQ(gaia::answerAsJson("```json\n[1, 2]\n```").value_or(json()), json::array({1, 2}));
    EXPECT_EQ(gaia::answerAsJson("```\n\"x\"\n```\n").value_or(json()), json("x"));
    EXPECT_FALSE(gaia::answerAsJson("Here it is: {\"a\": 1}").has_value());
    EXPECT_FALSE(gaia::answerAsJson("```json\n{\"a\": 1}\n```\nAnd a note after it.").has_value());
    EXPECT_FALSE(gaia::answerAsJson("").has_value());
    EXPECT_FALSE(gaia::answerAsJson("```python\nx = 1\n```").has_value());
    EXPECT_FALSE(gaia::answerAsJson("```json\n1\n```\n```json\n2\n```").has_value()) << "two fences";
    EXPECT_FALSE(gaia::answerAsJson("``````").has_value());
}

TEST(ResultSchema, ALongFencedAnswerIsReadWithoutRunningOutOfStack) {
    const std::string big(4 * 1024 * 1024, 'x');
    const std::string answer = "```json\n\"" + big + "\"\n```";
    EXPECT_EQ(gaia::answerAsJson(answer).value_or(json()), json(big));
}

TEST(ResultSchema, ARefMayOnlyPointAtTheRootOrANamedDefinition) {
    const json named = json::parse(R"({"definitions": {"n": {"type": "integer"}}, "items": {"$ref": "#/definitions/n"},
                                       "type": "array"})");
    ASSERT_EQ(gaia::resultSchemaProblem(named), "");
    EXPECT_TRUE(mentions(gaia::resultSchemaErrors(json::array({1, "x"}), named), "$[1]: expected integer"));

    // Each of these would otherwise let every answer through, or throw while checking one.
    for (const char* ref : {"#/$defs", "#/definitions", "#/type", "#/$defs/n/type", "#/$defs/n/properties",
                            "#/$defs/missing", "#/properties/a", "http://example.com/s.json", "#n", ""}) {
        const json schema = {{"$defs", {{"n", {{"type", "object"}, {"properties", {{"a", {{"type", "string"}}}}}}}}},
                             {"type", "array"},
                             {"properties", {{"a", true}}},
                             {"items", {{"$ref", ref}}}};
        EXPECT_NE(gaia::resultSchemaProblem(schema).find("is not a schema gaiacpp can follow"), std::string::npos)
            << ref << ": " << gaia::resultSchemaProblem(schema);
    }
}

TEST(ResultSchema, ABoundWrittenAsAWholeFloatCountsAsAWholeNumber) {
    const json schema = json::parse(R"({"type": "array", "minItems": 2.0, "items": {"type": "string", "maxLength": 3.0}})");
    ASSERT_EQ(gaia::resultSchemaProblem(schema), "");
    EXPECT_TRUE(gaia::resultSchemaErrors(json::array({"ab", "abc"}), schema).empty());
    const auto errors = gaia::resultSchemaErrors(json::array({"abcd"}), schema);
    EXPECT_TRUE(mentions(errors, "$: fewer than 2.0 items")) << joined(errors);
    EXPECT_TRUE(mentions(errors, "$[0]: longer than 3.0 characters")) << joined(errors);
    EXPECT_NE(gaia::resultSchemaProblem(json{{"minItems", 1.5}}).find("must be a whole number"), std::string::npos);
    EXPECT_NE(gaia::resultSchemaProblem(json{{"minItems", -1}}).find("must be 0 or more"), std::string::npos);
}
