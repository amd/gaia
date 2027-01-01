// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>
#include <gaia/json_utils.h>
#include <functional>
#include <random>
#include <sstream>
#include <stdexcept>
#include <string>

using namespace gaia;

// ---- extractFirstJsonObject ----

TEST(JsonUtilsTest, ExtractFirstJsonObject_Simple) {
    std::string text = R"({"key": "value"})";
    EXPECT_EQ(extractFirstJsonObject(text), text);
}

TEST(JsonUtilsTest, ExtractFirstJsonObject_WithPrefix) {
    std::string text = R"(Some text before {"key": "value"} and after)";
    EXPECT_EQ(extractFirstJsonObject(text), R"({"key": "value"})");
}

TEST(JsonUtilsTest, ExtractFirstJsonObject_Nested) {
    std::string text = R"({"outer": {"inner": "value"}})";
    EXPECT_EQ(extractFirstJsonObject(text), text);
}

TEST(JsonUtilsTest, ExtractFirstJsonObject_WithStrings) {
    std::string text = R"({"key": "value with {braces}"})";
    EXPECT_EQ(extractFirstJsonObject(text), text);
}

TEST(JsonUtilsTest, ExtractFirstJsonObject_NoJson) {
    EXPECT_EQ(extractFirstJsonObject("no json here"), "");
}

TEST(JsonUtilsTest, ExtractFirstJsonObject_Incomplete) {
    EXPECT_EQ(extractFirstJsonObject("{incomplete"), "");
}

// ---- fixCommonJsonErrors ----

TEST(JsonUtilsTest, FixTrailingComma) {
    EXPECT_EQ(fixCommonJsonErrors(R"({"a": 1, })"), R"({"a": 1})");
    EXPECT_EQ(fixCommonJsonErrors(R"([1, 2, ])"), R"([1, 2])");
}

TEST(JsonUtilsTest, FixSingleQuotes) {
    // Only fixes if no double quotes present
    EXPECT_EQ(fixCommonJsonErrors("{'key': 'value'}"), R"({"key": "value"})");
}

TEST(JsonUtilsTest, FixLeadingText) {
    std::string result = fixCommonJsonErrors(R"(Sure, here's the JSON: {"key": "value"})");
    EXPECT_EQ(result, R"({"key": "value"})");
}

// ---- extractJsonFromResponse ----

TEST(JsonUtilsTest, ExtractFromCodeBlock) {
    std::string response = R"(Here's the result:
```json
{"thought": "analyzing", "answer": "42"}
```
That's it.)";

    auto result = extractJsonFromResponse(response);
    ASSERT_TRUE(result.has_value());
    EXPECT_EQ(result.value()["thought"], "analyzing");
    EXPECT_EQ(result.value()["answer"], "42");
}

TEST(JsonUtilsTest, ExtractFromCodeBlockNoTag) {
    std::string response = R"(```
{"thought": "test", "tool": "echo", "tool_args": {"msg": "hi"}}
```)";

    auto result = extractJsonFromResponse(response);
    ASSERT_TRUE(result.has_value());
    EXPECT_EQ(result.value()["tool"], "echo");
    // tool_args should be preserved
    EXPECT_EQ(result.value()["tool_args"]["msg"], "hi");
}

TEST(JsonUtilsTest, ExtractAutoFillToolArgs) {
    std::string response = R"({"thought": "testing", "tool": "echo"})";

    auto result = extractJsonFromResponse(response);
    ASSERT_TRUE(result.has_value());
    // tool_args should be auto-filled if tool is present
    EXPECT_TRUE(result.value().contains("tool_args"));
}

TEST(JsonUtilsTest, ExtractBracketMatch) {
    std::string response = R"(Let me think... {"thought": "deep thought", "answer": "yes"} done.)";

    auto result = extractJsonFromResponse(response);
    ASSERT_TRUE(result.has_value());
    EXPECT_EQ(result.value()["answer"], "yes");
}

TEST(JsonUtilsTest, ExtractNoJson) {
    EXPECT_FALSE(extractJsonFromResponse("Just plain text").has_value());
    EXPECT_FALSE(extractJsonFromResponse("").has_value());
}

// ---- validateJsonResponse ----

TEST(JsonUtilsTest, ValidateValidJson) {
    std::string response = R"({"thought": "test", "answer": "hello"})";
    json result = validateJsonResponse(response);
    EXPECT_EQ(result["thought"], "test");
    EXPECT_EQ(result["answer"], "hello");
}

TEST(JsonUtilsTest, ValidateWithCodeBlock) {
    std::string response = R"(```json
{"thought": "test", "tool": "echo", "tool_args": {"msg": "hi"}}
```)";
    json result = validateJsonResponse(response);
    EXPECT_EQ(result["tool"], "echo");
}

TEST(JsonUtilsTest, ValidateWithTrailingComma) {
    std::string response = R"({"thought": "test", "answer": "hello", })";
    json result = validateJsonResponse(response);
    EXPECT_EQ(result["answer"], "hello");
}

TEST(JsonUtilsTest, ValidateInvalidJson) {
    EXPECT_THROW(validateJsonResponse("not json at all"), std::runtime_error);
}

TEST(JsonUtilsTest, ValidateMissingThought) {
    // Answer without thought should throw
    EXPECT_THROW(validateJsonResponse(R"({"answer": "hello"})"), std::runtime_error);
}

// ---- parseLlmResponse ----

TEST(JsonUtilsTest, ParseEmptyResponse) {
    ParsedResponse parsed = parseLlmResponse("");
    ASSERT_TRUE(parsed.answer.has_value());
    EXPECT_TRUE(parsed.answer.value().find("empty response") != std::string::npos);
}

TEST(JsonUtilsTest, ParsePlainText) {
    ParsedResponse parsed = parseLlmResponse("Hello, I'm an assistant!");
    ASSERT_TRUE(parsed.answer.has_value());
    EXPECT_EQ(parsed.answer.value(), "Hello, I'm an assistant!");
    EXPECT_FALSE(parsed.toolName.has_value());
}

TEST(JsonUtilsTest, ParseValidToolCall) {
    std::string response = R"({"thought": "need to check", "goal": "gather info", "tool": "Shell", "tool_args": {"command": "dir"}})";
    ParsedResponse parsed = parseLlmResponse(response);

    EXPECT_EQ(parsed.thought, "need to check");
    EXPECT_EQ(parsed.goal, "gather info");
    ASSERT_TRUE(parsed.toolName.has_value());
    EXPECT_EQ(parsed.toolName.value(), "Shell");
    ASSERT_TRUE(parsed.toolArgs.has_value());
    EXPECT_EQ(parsed.toolArgs.value()["command"], "dir");
    EXPECT_FALSE(parsed.answer.has_value());
}

TEST(JsonUtilsTest, ParseValidAnswer) {
    std::string response = R"({"thought": "done", "goal": "completed", "answer": "The result is 42."})";
    ParsedResponse parsed = parseLlmResponse(response);

    EXPECT_EQ(parsed.thought, "done");
    ASSERT_TRUE(parsed.answer.has_value());
    EXPECT_EQ(parsed.answer.value(), "The result is 42.");
    EXPECT_FALSE(parsed.toolName.has_value());
}

TEST(JsonUtilsTest, AFencedAnswerEnvelopeIsUnwrapped) {
    const std::string body =
        R"({"thought": "done", "goal": "advise", "answer": "Run a 30B model.\n\n```sh\ngaia init\n```"})";
    for (const std::string& reply : {body, "```json\n" + body + "\n```", "```\n" + body + "\n```\n"}) {
        auto p = parseLlmResponse(reply);
        EXPECT_EQ(p.answer.value_or(""), "Run a 30B model.\n\n```sh\ngaia init\n```") << reply;
        EXPECT_EQ(p.thought, "done") << reply;
        EXPECT_FALSE(p.toolName.has_value()) << reply;
    }
    auto p = parseLlmResponse("```json\n{\"thought\": \"t\", \"tool\": null, \"plan\": [], \"answer\": \"ok\"}\n```");
    EXPECT_EQ(p.answer.value_or(""), "ok");
}

TEST(JsonUtilsTest, FencedJsonTheUserAskedForStaysAsWritten) {
    for (const std::string text : {
             "```json\n{\"owner\": \"Ada\", \"budget\": 4200}\n```",
             "```json\n{\"question\": \"6x7?\", \"answer\": \"42\"}\n```",
             "```json\n{\"thought\": \"t\", \"answer\": \"42\", \"score\": 3}\n```",
             "The reply format:\n```json\n{\"thought\": \"t\", \"answer\": \"42\"}\n```",
             "```json\n{\"thought\": \"t\", \"answer\": \"42\"}\n```\nThat is the format.",
             "```json\n{\"thought\": \"t\", \"answer\": \"a\"}\n```\n```json\n{\"thought\": \"t\", \"answer\": \"b\"}\n```",
             "```json\n[1, 2]\n```",
             "```json\n{broken\n```",
         }) {
        EXPECT_EQ(parseLlmResponse(text).answer.value_or(""), text);
    }
}

TEST(JsonUtilsTest, ParseWithPlan) {
    std::string response = R"({
        "thought": "need multiple steps",
        "goal": "system check",
        "plan": [
            {"tool": "Shell", "tool_args": {"command": "mem"}},
            {"tool": "Shell", "tool_args": {"command": "disk"}}
        ],
        "tool": "Shell",
        "tool_args": {"command": "mem"}
    })";
    ParsedResponse parsed = parseLlmResponse(response);

    ASSERT_TRUE(parsed.plan.has_value());
    EXPECT_TRUE(parsed.plan.value().is_array());
    EXPECT_EQ(parsed.plan.value().size(), 2u);
    ASSERT_TRUE(parsed.toolName.has_value());
    EXPECT_EQ(parsed.toolName.value(), "Shell");
}

TEST(JsonUtilsTest, ParseMalformedJsonWithToolRegex) {
    // Simulate malformed JSON that needs regex extraction
    std::string response = R"({broken "thought": "testing", "tool": "echo", "tool_args": {"msg": "hi"}})";
    ParsedResponse parsed = parseLlmResponse(response);

    // Should fall back to regex extraction
    ASSERT_TRUE(parsed.toolName.has_value());
    EXPECT_EQ(parsed.toolName.value(), "echo");
}

TEST(JsonUtilsTest, ParseWhitespace) {
    ParsedResponse parsed = parseLlmResponse("   \n\t  ");
    ASSERT_TRUE(parsed.answer.has_value());
    EXPECT_TRUE(parsed.answer.value().find("empty response") != std::string::npos);
}

TEST(JsonUtilsTest, NullToolArgs) {
    std::string response = R"({"thought": "test", "tool": "echo", "tool_args": null})";
    ParsedResponse parsed = parseLlmResponse(response);
    ASSERT_TRUE(parsed.toolName.has_value());
    EXPECT_EQ(parsed.toolName.value(), "echo");
    ASSERT_TRUE(parsed.toolArgs.has_value());
    EXPECT_TRUE(parsed.toolArgs.value().is_object());
    EXPECT_TRUE(parsed.toolArgs.value().empty());
}

// ---- a tool call at the end of a prose reply ----

TEST(JsonUtilsTest, ToolCallAfterASentenceIsACall) {
    auto p = parseLlmResponse(
        "I'll start by looking at the file.\n\n"
        "{\"tool\": \"bash_execute\", \"tool_args\": {\"command\": \"ls -la && echo '{}'\"}}");
    ASSERT_TRUE(p.toolName.has_value());
    EXPECT_EQ(*p.toolName, "bash_execute");
    EXPECT_EQ((*p.toolArgs)["command"], "ls -la && echo '{}'");
    EXPECT_EQ(p.thought, "I'll start by looking at the file.");
    EXPECT_FALSE(p.answer.has_value());
}

TEST(JsonUtilsTest, ToolCallInACodeFenceAfterProseIsACall) {
    auto p = parseLlmResponse("Checking.\n```json\n{\"tool\": \"echo\", \"tool_args\": {}}\n```");
    ASSERT_TRUE(p.toolName.has_value());
    EXPECT_EQ(*p.toolName, "echo");
    EXPECT_EQ(p.thought, "Checking.");
}

TEST(JsonUtilsTest, ToolCallWithoutArgsAfterProseGetsEmptyArgs) {
    auto p = parseLlmResponse("Listing skills. {\"tool\": \"list_skills\"}");
    ASSERT_TRUE(p.toolName.has_value());
    EXPECT_TRUE(p.toolArgs->is_object());
    EXPECT_TRUE(p.toolArgs->empty());
}

TEST(JsonUtilsTest, AQuotedExampleInTheMiddleOfAnAnswerStaysAnAnswer) {
    const std::string text =
        "To call a tool you write {\"tool\": \"echo\", \"tool_args\": {}} on one line. That is all.";
    auto p = parseLlmResponse(text);
    EXPECT_FALSE(p.toolName.has_value());
    EXPECT_EQ(p.answer.value_or(""), text);
}

TEST(JsonUtilsTest, TrailingJsonThatIsNotAToolCallStaysAnAnswer) {
    for (const char* text : {
             "The config is {\"retention_days\": 30}",
             "Result: {\"tool\": 5}",
             "Result: {\"tool\": \"echo\", \"tool_args\": \"oops\"}",
             "Result: {\"tool\": \"echo\", \"rows\": 3}",
             "Unbalanced {\"tool\": \"echo\"",
         }) {
        auto p = parseLlmResponse(text);
        EXPECT_FALSE(p.toolName.has_value()) << text;
        EXPECT_EQ(p.answer.value_or(""), text);
    }
}

TEST(JsonUtilsTest, ACallWrittenAsFunctionTagsIsACallWithTextArguments) {
    auto p = parseLlmResponse(
        "Saving it now.\n<tool_call>\n<function=file_write>\n<parameter=path>\nnotes.txt\n</parameter>\n"
        "<parameter=content>\nline one\nline two\n</parameter>\n</function>\n</tool_call>");
    ASSERT_TRUE(p.toolName.has_value());
    EXPECT_EQ(*p.toolName, "file_write");
    EXPECT_EQ((*p.toolArgs)["path"], "notes.txt");
    EXPECT_EQ((*p.toolArgs)["content"], "line one\nline two");
    EXPECT_TRUE(p.toolArgsAreText);
    EXPECT_EQ(p.thought, "Saving it now.");
    EXPECT_FALSE(p.answer.has_value());
    EXPECT_FALSE(p.malformedToolCall.has_value());
}

TEST(JsonUtilsTest, FunctionTagsWithoutTheWrapperOrItsCloseAreStillACall) {
    for (const char* text : {
             "<function=list_skills>\n</function>",
             "<function=echo>\n<parameter=message>hi</parameter>\n</function>",
             "<tool_call>\n<function=echo>\n<parameter=message>hi</parameter>\n</tool_call>",
         }) {
        auto p = parseLlmResponse(text);
        ASSERT_TRUE(p.toolName.has_value()) << text;
        EXPECT_FALSE(p.answer.has_value()) << text;
    }
}

TEST(JsonUtilsTest, AJsonCallInToolCallTagsIsACall) {
    auto p = parseLlmResponse(
        "<tool_call>\n{\"name\": \"add\", \"arguments\": {\"a\": 2, \"b\": 3}}\n</tool_call>");
    ASSERT_TRUE(p.toolName.has_value());
    EXPECT_EQ(*p.toolName, "add");
    EXPECT_EQ((*p.toolArgs)["b"], 3);
    EXPECT_FALSE(p.toolArgsAreText);

    auto encoded = parseLlmResponse("<tool_call>{\"name\": \"add\", \"arguments\": \"{\\\"a\\\": 2}\"}");
    ASSERT_TRUE(encoded.toolName.has_value());
    EXPECT_EQ((*encoded.toolArgs)["a"], 2);
}

TEST(JsonUtilsTest, ATagCallThatCannotBeRunIsNeitherACallNorAnAnswer) {
    for (const char* text : {
             "<tool_call>\n<function=file_write>\n<parameter=content>\n# Report\nThe first",
             "<tool_call>\n<function=file_write>\n<parameter=path>\na.txt\n</parameter>\n",
             "<tool_call>\n<function=file_wr",
             "<tool_call>\n<function=>\n</function>",
             "<tool_call>\n{\"name\": \"add\", \"arguments\": {\"a\": 2",
             "<tool_call>{\"arguments\": {\"a\": 2}}</tool_call>",
             "<tool_call>{\"name\": \"add\", \"arguments\": [1, 2]}</tool_call>",
         }) {
        auto p = parseLlmResponse(text);
        EXPECT_TRUE(p.malformedToolCall.has_value()) << text;
        EXPECT_FALSE(p.toolName.has_value()) << text;
        EXPECT_FALSE(p.answer.has_value()) << text;
    }
}

TEST(JsonUtilsTest, TagsNamedInProseOrShownInACodeFenceStayAnAnswer) {
    for (const char* text : {
             "Qwen wraps each call in <tool_call> and </tool_call> tags.",
             "The opener is `<function=name>` followed by its parameters.",
             "An example:\n```\n<tool_call>\n<function=echo>\n<parameter=message>hi</parameter>\n</function>\n"
             "</tool_call>\n```\nThat is the whole format.",
         }) {
        auto p = parseLlmResponse(text);
        EXPECT_FALSE(p.toolName.has_value()) << text;
        EXPECT_FALSE(p.malformedToolCall.has_value()) << text;
        EXPECT_EQ(p.answer.value_or(""), text);
    }
}

TEST(JsonUtilsTest, ANullOrNonStringThoughtAndGoalAreReadAsEmpty) {
    for (const char* text : {
             R"({"thought": null, "goal": null, "tool": "add", "tool_args": {"a": 1}})",
             R"({"thought": 7, "goal": ["x"], "tool": "add", "tool_args": {"a": 1}})",
             R"({"thought": null, "goal": 3, "tool": "add", "tool_args": {"a": 1},})",
         }) {
        ParsedResponse p;
        ASSERT_NO_THROW(p = parseLlmResponse(text)) << text;
        EXPECT_EQ(p.thought, "") << text;
        EXPECT_EQ(p.goal, "") << text;
    }
    auto p = parseLlmResponse(R"({"thought": null, "tool": "add", "tool_args": {"a": 1}})");
    EXPECT_EQ(p.toolName.value_or(""), "add");
}

TEST(JsonUtilsTest, ANullAnswerBesideAToolCallIsNotAnAnswer) {
    auto p = parseLlmResponse(R"({"thought": "t", "answer": null, "tool": "add", "tool_args": {"a": 1}})");
    EXPECT_FALSE(p.answer.has_value());
    EXPECT_EQ(p.toolName.value_or(""), "add");
}

TEST(JsonUtilsTest, FurtherTagCallsInOneReplyAreCountedNotLost) {
    auto p = parseLlmResponse(
        "<tool_call>\n<function=add>\n<parameter=a>1</parameter>\n</function>\n</tool_call>\n"
        "<tool_call>\n<function=add>\n<parameter=a>2</parameter>\n</function>\n</tool_call>\n"
        "<tool_call>{\"name\": \"add\", \"arguments\": {\"a\": 3}}</tool_call>");
    EXPECT_EQ(p.toolName.value_or(""), "add");
    EXPECT_EQ(p.toolArgs.value_or(json::object()).value("a", ""), "1");
    EXPECT_EQ(p.droppedToolCalls, 2u);

    auto single = parseLlmResponse(
        "<tool_call>\n<function=add>\n<parameter=a>1</parameter>\n</function>\n</tool_call>");
    EXPECT_EQ(single.droppedToolCalls, 0u);
}

TEST(JsonUtilsTest, TagTextInsideADroppedCallsArgumentsIsNotCountedAsACall) {
    auto asJson = parseLlmResponse(
        "<tool_call>{\"name\": \"write\", \"arguments\": {\"path\": \"a.md\", \"content\": \"one\"}}</tool_call>\n"
        "<tool_call>{\"name\": \"write\", \"arguments\": {\"path\": \"b.md\", \"content\": "
        "\"<tool_call>{\\\"name\\\":\\\"x\\\"}</tool_call>\"}}</tool_call>");
    EXPECT_EQ(asJson.toolName.value_or(""), "write");
    EXPECT_EQ(asJson.droppedToolCalls, 1u);

    auto asTags = parseLlmResponse(
        "<function=write>\n<parameter=content>one</parameter>\n</function>"
        "<function=write>\n<parameter=content>call <function=x><parameter= like this</parameter>\n</function>");
    EXPECT_EQ(asTags.toolName.value_or(""), "write");
    EXPECT_EQ(asTags.droppedToolCalls, 1u);
}

TEST(JsonUtilsTest, AVeryLongReplyIsParsedWithoutThrowing) {
    const std::string filler(200000, 'a');
    for (const std::string& text : {
             "{\"thought\":\"" + filler,
             "{\"thought\": \"t\", \"answer\": \"" + filler + "\", }}",
             "{ broken ```json\n" + filler + "\n```",
             "{ broken <json>" + filler,
         }) {
        ParsedResponse p;
        ASSERT_NO_THROW(p = parseLlmResponse(text)) << text.substr(0, 40);
        EXPECT_TRUE(p.answer.has_value()) << text.substr(0, 40);
    }
    EXPECT_EQ(parseLlmResponse("{\"thought\": \"t\", \"answer\": \"" + filler + "\", }}").answer.value_or(""), filler);
}

namespace {
bool knownTool(const std::string& name) {
    return name == "file_write" || name == "bash_execute";
}
}  // namespace

TEST(JsonUtilsTest, ArgumentsWrittenBesideTheToolNameAreItsArguments) {
    auto whole = parseLlmResponse("{\"tool\": \"bash_execute\", \"command\": \"echo hi\"}");
    ASSERT_TRUE(whole.toolName.has_value());
    EXPECT_EQ((*whole.toolArgs)["command"], "echo hi");

    auto thought = parseLlmResponse("{\"thought\": \"look\", \"tool\": \"bash_execute\", \"command\": \"ls\"}");
    EXPECT_EQ(thought.thought, "look");
    EXPECT_EQ(*thought.toolArgs, json({{"command", "ls"}}));

    auto afterProse = parseLlmResponse(
        "I will write the file.\n\n{\"tool\": \"file_write\", \"path\": \"a.txt\", \"content\": \"x {y}\"}", knownTool);
    ASSERT_TRUE(afterProse.toolName.has_value());
    EXPECT_EQ(*afterProse.toolName, "file_write");
    EXPECT_EQ(*afterProse.toolArgs, json({{"path", "a.txt"}, {"content", "x {y}"}}));
    EXPECT_EQ(afterProse.thought, "I will write the file.");
}

TEST(JsonUtilsTest, DataThatNamesNoRealToolStaysAnAnswerAfterProse) {
    const std::string text = "The part is {\"tool\": \"saw\", \"teeth\": 40}";
    EXPECT_EQ(parseLlmResponse(text, knownTool).answer.value_or(""), text);
    EXPECT_EQ(parseLlmResponse(text).answer.value_or(""), text);
}

TEST(JsonUtilsTest, TheFirstOfSeveralCallsAfterProseRunsAndTheRestAreCounted) {
    auto p = parseLlmResponse(
        "Writing it, then compiling.\n\n"
        "{\"tool\": \"file_write\", \"tool_args\": {\"path\": \"p.c\", \"content\": \"int main() { return 0; }\"}}\n\n"
        "{\"tool\": \"bash_execute\", \"tool_args\": {\"command\": \"gcc p.c\"}}",
        knownTool);
    ASSERT_TRUE(p.toolName.has_value());
    EXPECT_EQ(*p.toolName, "file_write") << "compiling before the file is written fails";
    EXPECT_EQ((*p.toolArgs)["path"], "p.c");
    EXPECT_EQ(p.droppedToolCalls, 1u);
    EXPECT_EQ(p.thought, "Writing it, then compiling.");
}

TEST(JsonUtilsTest, BracesInsideAnEarlierCallsTextDoNotHideTheCalls) {
    auto p = parseLlmResponse(
        "Writing it, then compiling.\n\n"
        "{\"tool\": \"file_write\", \"path\": \"p.c\", \"content\": \"int main() {\\n  if (1) { return 0; }\\n}\\n\"}\n\n"
        "{\"tool\": \"bash_execute\", \"command\": \"gcc p.c\"}",
        knownTool);
    ASSERT_TRUE(p.toolName.has_value());
    EXPECT_EQ(*p.toolName, "file_write");
    EXPECT_EQ(p.droppedToolCalls, 1u);
}

TEST(JsonUtilsTest, ACallQuotedBeforeProseIsNotTheOneThatRuns) {
    auto p = parseLlmResponse(
        "The last attempt {\"tool\": \"bash_execute\", \"tool_args\": {\"command\": \"rm -rf build && make\"}} "
        "failed. Retrying:\n\n{\"tool\": \"bash_execute\", \"tool_args\": {\"command\": \"make\"}}",
        knownTool);
    ASSERT_TRUE(p.toolName.has_value());
    EXPECT_EQ((*p.toolArgs)["command"], "make") << "the quoted call ran instead of the new one";
    EXPECT_EQ(p.droppedToolCalls, 0u);

    // Prose, then a run of two calls: the run's first call runs, the quoted one is not counted.
    auto run = parseLlmResponse(
        "That {\"tool\": \"bash_execute\", \"command\": \"ls\"} showed no file. Writing it, then compiling.\n\n"
        "{\"tool\": \"file_write\", \"path\": \"p.c\", \"content\": \"x\"}\n\n"
        "{\"tool\": \"bash_execute\", \"command\": \"gcc p.c\"}",
        knownTool);
    ASSERT_TRUE(run.toolName.has_value());
    EXPECT_EQ(*run.toolName, "file_write");
    EXPECT_EQ(run.droppedToolCalls, 1u);
}

// ---- Config files: nesting is bounded, since copying a JSON value recurses per level ----

namespace {
std::string nestedJson(char open, size_t depth) {
    std::string s;
    for (size_t i = 0; i < depth; ++i) s += open == '{' ? std::string("{\"a\":") : std::string("[");
    s += "1";
    s.append(depth, open == '{' ? '}' : ']');
    return s;
}
}  // namespace

TEST(JsonConfigDepth, CountsObjectsAndArraysButNotBracketsInStrings) {
    EXPECT_EQ(jsonNestingDepth(""), 0u);
    EXPECT_EQ(jsonNestingDepth("42"), 0u);
    EXPECT_EQ(jsonNestingDepth("{}"), 1u);
    // Named strings, not raw literals inside the macro: MSVC's preprocessor has rewritten those.
    const std::string mixed = "{\"a\":[{\"b\":[1,2]}],\"c\":{}}";
    EXPECT_EQ(mixed.size(), 26u);
    EXPECT_EQ(jsonNestingDepth(mixed), 4u) << mixed;
    const std::string inString = "{\"a\":\"[[[[{{{{\"}";
    EXPECT_EQ(jsonNestingDepth(inString), 1u) << "brackets in a string";
    const std::string escapedQuote = "{\"a\":\"\\\"[[[\",\"b\":\"\\\\\"}";
    EXPECT_EQ(jsonNestingDepth(escapedQuote), 1u) << "an escaped quote does not end the string: " << escapedQuote;
    EXPECT_EQ(jsonNestingDepth("]]]}}}[[["), 3u) << "stray closers never go below zero";
    EXPECT_EQ(jsonNestingDepth(nestedJson('{', 1000)), 1000u);
}

// A closer must bring the depth back down: siblings are not nesting.
TEST(JsonConfigDepth, SiblingsDoNotAddUpToDepth) {
    EXPECT_EQ(jsonNestingDepth("[]"), 1u);
    EXPECT_EQ(jsonNestingDepth("[][]"), 1u);
    EXPECT_EQ(jsonNestingDepth("{}{}"), 1u);
    EXPECT_EQ(jsonNestingDepth("[[],[],[]]"), 2u);
    EXPECT_EQ(jsonNestingDepth("[{},{},{}]"), 2u);
    EXPECT_EQ(jsonNestingDepth("[[[]],[]]"), 3u);
    std::string wide = "{";
    for (int i = 0; i < 500; ++i) {
        wide += (i ? "," : "") + std::string("\"k") + std::to_string(i) + "\":{\"v\":[1,2]}";
    }
    wide += "}";
    EXPECT_EQ(jsonNestingDepth(wide), 3u) << "500 sibling objects, each two levels down";
    const json parsed = parseConfigJson(wide);  // far more than 64 brackets, and still read
    EXPECT_EQ(parsed.size(), 500u);
}

TEST(JsonConfigDepth, AFileAtTheLimitParsesAndOneLevelMoreIsRefusedByName) {
    EXPECT_EQ(parseConfigJson(R"({"maxSteps": 5})")["maxSteps"], 5);
    EXPECT_NO_THROW(parseConfigJson(nestedJson('{', kMaxConfigJsonDepth)));
    EXPECT_NO_THROW(parseConfigJson(nestedJson('[', kMaxConfigJsonDepth)));
    for (const char open : {'{', '['}) {
        try {
            parseConfigJson(nestedJson(open, kMaxConfigJsonDepth + 1));
            ADD_FAILURE() << "a file one level past the limit was read";
        } catch (const std::runtime_error& e) {
            EXPECT_NE(std::string(e.what()).find("nests 65 levels deep"), std::string::npos) << e.what();
        }
    }
}

TEST(JsonConfigDepth, AHugelyNestedFileIsRefusedWithoutRecursing) {
    // A million levels: anything that walked it recursively would overflow the stack.
    EXPECT_THROW(parseConfigJson(nestedJson('{', 1000000)), std::runtime_error);
    EXPECT_THROW(parseConfigJson(nestedJson('[', 1000000)), std::runtime_error);
    EXPECT_THROW(parseConfigJson(std::string(1000000, '[')), std::runtime_error) << "unclosed, too";
}

TEST(JsonConfigDepth, InvalidJsonIsStillAnErrorIncludingTrailingContent) {
    EXPECT_THROW(parseConfigJson(""), std::runtime_error);
    EXPECT_THROW(parseConfigJson("{no"), std::runtime_error);
    EXPECT_THROW(parseConfigJson(R"({"a":1} trailing)"), std::runtime_error);
    EXPECT_THROW(parseConfigJson(std::string("{\"a\":\"\xff\xfe\"}")), std::runtime_error) << "invalid UTF-8";
}

TEST(JsonConfigDepthFuzz, RandomTextNeverCrashesAndDepthMatchesAParse) {
    std::mt19937_64 rng(0xD0C0FFEEull);
    const std::string alphabet = "{}[]\",:\\ a1";
    for (int i = 0; i < 4000; ++i) {
        std::string text;
        const size_t n = rng() % 60;
        for (size_t k = 0; k < n; ++k) text.push_back(alphabet[rng() % alphabet.size()]);
        const size_t depth = jsonNestingDepth(text);
        EXPECT_LE(depth, text.size());
        try {
            const json j = parseConfigJson(text);
            EXPECT_LE(depth, kMaxConfigJsonDepth) << text;
        } catch (const std::runtime_error&) {
        }
    }
}

// ---- Outside JSON: one bound for every text that becomes a value ----

namespace {
// `depth` arrays inside each other, built without recursion.
json nestedValue(size_t depth) {
    json v = 1;
    for (size_t i = 0; i < depth; ++i) {
        json outer = json::array();
        outer.push_back(std::move(v));
        v = std::move(outer);
    }
    return v;
}
}  // namespace

TEST(JsonWireDepth, TextAtTheLimitParsesAndOneLevelMoreIsRefusedSayingHowDeep) {
    for (const char open : {'{', '['}) {
        EXPECT_NO_THROW(parseBoundedJson(nestedJson(open, kMaxWireJsonDepth)));
        EXPECT_FALSE(parseBoundedJsonOrDiscarded(nestedJson(open, kMaxWireJsonDepth)).is_discarded());
        try {
            parseBoundedJson(nestedJson(open, kMaxWireJsonDepth + 1));
            ADD_FAILURE() << "text one level past the limit was read";
        } catch (const json::parse_error& e) {
            const std::string what = e.what();
            EXPECT_NE(what.find("nests 257 levels deep"), std::string::npos) << what;
            EXPECT_NE(what.find("at most 256"), std::string::npos) << what;
        }
        EXPECT_TRUE(parseBoundedJsonOrDiscarded(nestedJson(open, kMaxWireJsonDepth + 1)).is_discarded());
        EXPECT_THROW(parseBoundedJson(nestedJson(open, 500000)), json::parse_error);
        EXPECT_TRUE(parseBoundedJsonOrDiscarded(nestedJson(open, 500000)).is_discarded());
    }
}

TEST(JsonWireDepth, ACallersOwnLimitIsHonouredAndInvalidTextIsStillAParseError) {
    EXPECT_NO_THROW(parseBoundedJson("[[1]]", 2));
    EXPECT_THROW(parseBoundedJson("[[[1]]]", 2), json::parse_error);
    EXPECT_THROW(parseBoundedJson("[]", 0), json::parse_error);
    EXPECT_EQ(parseBoundedJson("7", 0), 7);
    EXPECT_THROW(parseBoundedJson(""), json::parse_error);
    EXPECT_THROW(parseBoundedJson("{\"a\":1} x"), json::parse_error);
    EXPECT_TRUE(parseBoundedJsonOrDiscarded("{no").is_discarded());
    // Brackets in a string are text, however many.
    EXPECT_EQ(parseBoundedJson("\"" + std::string(100000, '[') + "\"").get<std::string>().size(), 100000u);
}

TEST(JsonWireDepth, AStreamIsReadWholeAndHeldToTheSameLimit) {
    std::istringstream good(R"({"a":[1,2]})"), deep(nestedJson('[', kMaxWireJsonDepth + 1)), bad("{");
    EXPECT_EQ(parseBoundedJson(good)["a"][1], 2);
    EXPECT_THROW(parseBoundedJson(deep), json::parse_error);
    EXPECT_TRUE(parseBoundedJsonOrDiscarded(bad).is_discarded());
    std::istringstream trailing("{} {}"), empty("");
    EXPECT_THROW(parseBoundedJson(trailing), json::parse_error);
    EXPECT_TRUE(parseBoundedJsonOrDiscarded(empty).is_discarded());
}

TEST(JsonWireDepth, AParsedValueIsMeasuredWithoutRecursing) {
    EXPECT_TRUE(jsonDepthWithin(json(), 0));
    EXPECT_TRUE(jsonDepthWithin(json("text"), 0));
    EXPECT_FALSE(jsonDepthWithin(json::array(), 0));
    EXPECT_TRUE(jsonDepthWithin(json::object(), 1));
    EXPECT_TRUE(jsonDepthWithin(nestedValue(kMaxWireJsonDepth)));
    EXPECT_FALSE(jsonDepthWithin(nestedValue(kMaxWireJsonDepth + 1)));
    // Half a million levels: a recursive walk would overflow the stack here.
    const json deep = nestedValue(500000);
    EXPECT_FALSE(jsonDepthWithin(deep));
    EXPECT_TRUE(jsonDepthWithin(deep, 500000));
    EXPECT_FALSE(jsonDepthWithin(deep, 499999));
    // The deepest branch decides, wherever it sits among wide siblings.
    json wide = json::array();
    for (int i = 0; i < 2000; ++i) wide.push_back({{"k", json::array({i})}});
    EXPECT_TRUE(jsonDepthWithin(wide, 3));
    wide[1234]["k"].push_back(json::array());
    EXPECT_FALSE(jsonDepthWithin(wide, 3));
    EXPECT_TRUE(jsonDepthWithin(wide, 4));
}

TEST(JsonWireDepthFuzz, TheTextScanTheValueWalkAndTheParserAgreeOnEveryRandomDocument) {
    std::mt19937_64 rng(0xB0D1E5ull);
    const std::function<std::string(int)> make = [&](int budget) -> std::string {
        const int roll = static_cast<int>(rng() % 10);
        if (budget <= 0 || roll < 3) {
            static const char* const leaves[] = {"1", "null", "true", "\"[[{{\"", "\"a\\\"]\"", "-2.5e3", "\"\""};
            return leaves[rng() % 7];
        }
        const int n = static_cast<int>(rng() % 4);
        std::string out = roll < 7 ? "[" : "{";
        for (int i = 0; i < n; ++i) {
            out += i ? "," : "";
            if (roll >= 7) out += "\"k" + std::to_string(i) + "\":";
            out += make(budget - 1);
        }
        return out + (roll < 7 ? "]" : "}");
    };
    for (int i = 0; i < 4000; ++i) {
        const std::string text = make(static_cast<int>(rng() % 9));
        const size_t depth = jsonNestingDepth(text);
        const size_t limit = rng() % 9;
        const json plain = json::parse(text);
        EXPECT_EQ(jsonDepthWithin(plain, limit), depth <= limit) << text;
        EXPECT_TRUE(jsonDepthWithin(plain, depth)) << text;
        if (depth > 0) EXPECT_FALSE(jsonDepthWithin(plain, depth - 1)) << text;
        const json bounded = parseBoundedJsonOrDiscarded(text, limit);
        if (depth <= limit) EXPECT_EQ(bounded, plain) << text;
        else EXPECT_TRUE(bounded.is_discarded()) << text << " at limit " << limit;
        if (depth > limit) EXPECT_THROW(parseBoundedJson(text, limit), json::parse_error) << text;
    }
}
