// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "support/env.h"
#include "support/unique_temp.h"
#include <gtest/gtest.h>
#include <gaia/types.h>

#include <cstdlib>
#include <filesystem>
#include <fstream>

using namespace gaia;

// ---- AgentState Tests ----

TEST(TypesTest, AgentStateToString) {
    EXPECT_EQ(agentStateToString(AgentState::PLANNING), "PLANNING");
    EXPECT_EQ(agentStateToString(AgentState::EXECUTING_PLAN), "EXECUTING_PLAN");
    EXPECT_EQ(agentStateToString(AgentState::DIRECT_EXECUTION), "DIRECT_EXECUTION");
    EXPECT_EQ(agentStateToString(AgentState::ERROR_RECOVERY), "ERROR_RECOVERY");
    EXPECT_EQ(agentStateToString(AgentState::COMPLETION), "COMPLETION");
}

// ---- MessageRole Tests ----

TEST(TypesTest, RoleToString) {
    EXPECT_EQ(roleToString(MessageRole::SYSTEM), "system");
    EXPECT_EQ(roleToString(MessageRole::USER), "user");
    EXPECT_EQ(roleToString(MessageRole::ASSISTANT), "assistant");
    EXPECT_EQ(roleToString(MessageRole::TOOL), "tool");
}

// ---- Message Tests ----

TEST(TypesTest, MessageToJson) {
    Message msg;
    msg.role = MessageRole::USER;
    msg.content = "Hello, world!";

    json j = msg.toJson();
    EXPECT_EQ(j["role"], "user");
    EXPECT_EQ(j["content"], "Hello, world!");
    EXPECT_FALSE(j.contains("name"));
    EXPECT_FALSE(j.contains("tool_call_id"));
}

TEST(TypesTest, MessageToJsonWithOptionals) {
    Message msg;
    msg.role = MessageRole::TOOL;
    msg.content = "result data";
    msg.name = "my_tool";
    msg.toolCallId = "call_123";

    json j = msg.toJson();
    EXPECT_EQ(j["role"], "tool");
    EXPECT_EQ(j["content"], "result data");
    EXPECT_EQ(j["name"], "my_tool");
    EXPECT_EQ(j["tool_call_id"], "call_123");
}

// ---- ToolParamType Tests ----

TEST(TypesTest, ParamTypeToString) {
    EXPECT_EQ(paramTypeToString(ToolParamType::STRING), "string");
    EXPECT_EQ(paramTypeToString(ToolParamType::INTEGER), "integer");
    EXPECT_EQ(paramTypeToString(ToolParamType::NUMBER), "number");
    EXPECT_EQ(paramTypeToString(ToolParamType::BOOLEAN), "boolean");
    EXPECT_EQ(paramTypeToString(ToolParamType::ARRAY), "array");
    EXPECT_EQ(paramTypeToString(ToolParamType::OBJECT), "object");
    EXPECT_EQ(paramTypeToString(ToolParamType::UNKNOWN), "unknown");
}

// ---- AgentConfig Tests ----

TEST(TypesTest, AgentConfigDefaults) {
    AgentConfig config;
    EXPECT_EQ(config.maxSteps, 50);
    EXPECT_EQ(config.maxPlanIterations, 3);
    EXPECT_EQ(config.maxConsecutiveRepeats, 4);
    EXPECT_EQ(config.contextSize, 16384);
    EXPECT_EQ(config.maxTokens, 4096);
    EXPECT_FALSE(config.debug);
    EXPECT_FALSE(config.showPrompts);
    EXPECT_FALSE(config.streaming);
    EXPECT_FALSE(config.silentMode);
}

TEST(TypesTest, AgentConfigStreamingCanBeEnabled) {
    AgentConfig config;
    config.streaming = true;
    EXPECT_TRUE(config.streaming);
}

TEST(TypesTest, DefaultStreamingReturnsBool) {
    // Verifies defaultStreaming() is callable and returns a bool.
    // Value depends on GAIA_STREAMING env var; we just assert it doesn't crash
    // and matches what AgentConfig picks up.
    AgentConfig config;
    EXPECT_EQ(config.streaming, defaultStreaming());
}

TEST(TypesTest, AgentConfigToJson) {
    AgentConfig config;
    config.maxTokens = 8192;
    config.temperature = 0.5;
    config.debug = true;

    json j = config.toJson();
    EXPECT_EQ(j["maxTokens"], 8192);
    EXPECT_DOUBLE_EQ(j["temperature"].get<double>(), 0.5);
    EXPECT_EQ(j["debug"], true);
    EXPECT_EQ(j["maxSteps"], 50);
    EXPECT_EQ(j["contextSize"], 16384);
}

TEST(TypesTest, AgentConfigFromJsonRoundTrip) {
    AgentConfig orig;
    orig.maxSteps = 10;
    orig.maxTokens = 2048;
    orig.modelId = "test-model";
    orig.temperature = 1.0;

    json j = orig.toJson();
    AgentConfig restored = AgentConfig::fromJson(j);

    EXPECT_EQ(restored.maxSteps, 10);
    EXPECT_EQ(restored.maxTokens, 2048);
    EXPECT_EQ(restored.modelId, "test-model");
    EXPECT_DOUBLE_EQ(restored.temperature, 1.0);
}

TEST(TypesTest, AgentConfigFromJsonPartial) {
    // Only override a subset of fields — the rest should retain defaults
    json j = json::object();
    j["maxTokens"] = 512;
    j["debug"] = true;

    AgentConfig config = AgentConfig::fromJson(j);
    EXPECT_EQ(config.maxTokens, 512);
    EXPECT_TRUE(config.debug);
    EXPECT_EQ(config.maxSteps, 50);           // default
    EXPECT_EQ(config.contextSize, 16384);     // default
    EXPECT_DOUBLE_EQ(config.temperature, 0.7); // default
}

TEST(TypesTest, ReasoningEffortRoundTripsAndDefaultsToUnset) {
    EXPECT_EQ(AgentConfig{}.reasoningEffort, "") << "unset: no reasoning_effort is sent";
    AgentConfig config;
    config.reasoningEffort = "high";
    EXPECT_EQ(config.toJson()["reasoningEffort"], "high");
    EXPECT_EQ(AgentConfig::fromJson(config.toJson()).reasoningEffort, "high");
}

TEST(TypesTest, ReasoningEffortMustBeOneWord) {
    for (const char* ok : {"", "low", "medium", "high", "xhigh", "max", "very_high", "level-2"}) {
        EXPECT_TRUE(validReasoningEffort(ok)) << ok;
    }
    for (const char* bad : {"High", "very high", "low;", "\"high\"", "lowwwwwwwwwwwwwwwwwwwwwwwwwwwwwwww",
                            "-", "_", "---", "5", "-high", " high", "high\n", "h\xc3\xa9"}) {
        EXPECT_FALSE(validReasoningEffort(bad)) << bad;
    }
    EXPECT_THROW(AgentConfig::fromJson(json{{"reasoningEffort", "very high"}}), std::invalid_argument);
}

TEST(TypesTest, AgentConfigNeverSerializesApiKey) {
    AgentConfig config;
    config.apiKey = "sk-secret";
    config.apiKeyEnv = "MY_KEY";
    const std::string dumped = config.toJson().dump();
    EXPECT_EQ(dumped.find("sk-secret"), std::string::npos);
    EXPECT_EQ(config.toJson()["apiKeyEnv"], "MY_KEY");
}

TEST(TypesTest, AgentConfigRejectsApiKeyInFile) {
    json j;
    j["apiKey"] = "sk-secret";
    EXPECT_THROW(AgentConfig::fromJson(j), std::invalid_argument);
}

TEST(TypesTest, ApiKeyHeaderDefaultsToBearerAuthorization) {
    EXPECT_EQ(apiKeyHeaderFor("k1", ""), (std::pair<std::string, std::string>{"Authorization", "Bearer k1"}));
    EXPECT_EQ(apiKeyHeaderFor("k1", "api-key"), (std::pair<std::string, std::string>{"api-key", "k1"}));
    // Naming Authorization sends the bare key, for a gateway that wants no Bearer prefix.
    EXPECT_EQ(apiKeyHeaderFor("k1", "Authorization"), (std::pair<std::string, std::string>{"Authorization", "k1"}));
}

TEST(TypesTest, ApiKeyHeaderMustBeAHeaderName) {
    for (const char* ok : {"api-key", "Ocp-Apim-Subscription-Key", "X_Key.1", "Authorization"}) {
        EXPECT_TRUE(validApiKeyHeader(ok)) << ok;
    }
    for (const char* bad : {"", "api key", "api-key:", "x\r\nInjected: 1", "k\xc3\xa9y", "(key)", "a/b",
                            "Content-Type", "content-length", "Host", "Transfer-Encoding"}) {
        EXPECT_FALSE(validApiKeyHeader(bad)) << bad;
        if (!*bad) continue;  // empty is "no header": Authorization: Bearer
        EXPECT_THROW(AgentConfig::fromJson(json{{"apiKeyHeader", bad}}), std::invalid_argument) << bad;
        EXPECT_THROW(apiKeyHeaderFor("k1", bad), std::invalid_argument) << bad;
    }
    AgentConfig c = AgentConfig::fromJson(json{{"apiKeyHeader", "api-key"}});
    EXPECT_EQ(c.apiKeyHeader, "api-key");
    c.apiKey = "sk-secret";
    EXPECT_EQ(c.toJson()["apiKeyHeader"], "api-key");
    EXPECT_EQ(c.toJson().dump().find("sk-secret"), std::string::npos);
    EXPECT_EQ(AgentConfig::fromJson(c.toJson()).apiKeyHeader, "api-key");
    // A key still never comes from the file, whatever header it would go in.
    EXPECT_THROW(AgentConfig::fromJson(json{{"apiKeyHeader", "api-key"}, {"apiKey", "sk-secret"}}),
                 std::invalid_argument);
}

TEST(TypesTest, ResolveApiKeyOrder) {
    AgentConfig config;
    config.apiKey = "direct";
    EXPECT_EQ(resolveApiKey(config), "direct");

    config.apiKey.clear();
    config.apiKeyEnv = "GAIA_TEST_UNSET_KEY_VAR_12345";
    EXPECT_THROW(resolveApiKey(config), std::invalid_argument);

#ifndef _WIN32
    setenv("LEMONADE_API_KEY", "lemonade-key", 1);
    unsetenv("GAIA_API_KEY");
    config.apiKeyEnv.clear();
    config.baseUrl = "http://127.0.0.1:13305/api/v1";
    EXPECT_EQ(resolveApiKey(config), "lemonade-key");
    config.baseUrl = "https://api.example.com/v1";
    EXPECT_EQ(resolveApiKey(config), "") << "the local Lemonade key must not leave the machine";
    config.baseUrl = "http://127.evil.example/v1";
    EXPECT_EQ(resolveApiKey(config), "");
    unsetenv("LEMONADE_API_KEY");

    setenv("GAIA_TEST_KEY_VAR", "from-env", 1);
    config.apiKeyEnv = "GAIA_TEST_KEY_VAR";
    EXPECT_EQ(resolveApiKey(config), "from-env");
    unsetenv("GAIA_TEST_KEY_VAR");
#endif
}

// LEMONADE_API_KEY goes to the server LEMONADE_BASE_URL names, wherever it is, and to no other host (#10215).
TEST(TypesTest, ResolveApiKeySendsTheLemonadeKeyToTheServerLemonadeBaseUrlNames) {
    testsupport::EnvGuard url("LEMONADE_BASE_URL"), key("LEMONADE_API_KEY"), gaiaKey("GAIA_API_KEY");
    gaiaKey.clear();
    key.set("remote-key");
    url.set("http://192.168.1.50:8000/api/v1");
    AgentConfig config;
    config.baseUrl = "http://192.168.1.50:8000/api/v1";
    EXPECT_EQ(resolveApiKey(config), "remote-key");
    config.baseUrl = "http://192.168.1.50:8000/api/v0/";
    EXPECT_EQ(resolveApiKey(config), "remote-key");
    config.baseUrl = "http://10.0.0.9:8000/api/v1";
    EXPECT_EQ(resolveApiKey(config), "") << "a --base-url elsewhere got LEMONADE_BASE_URL's key";
    config.baseUrl = "http://127.0.0.1:13305/api/v1";
    EXPECT_EQ(resolveApiKey(config), "remote-key") << "loopback is unchanged";
    url.clear();
    config.baseUrl = "http://192.168.1.50:8000/api/v1";
    EXPECT_EQ(resolveApiKey(config), "") << "no LEMONADE_BASE_URL, no remote server";
}

TEST(TypesTest, AgentConfigValidateEmptyBaseUrl) {
    json j;
    j["baseUrl"] = "";
    EXPECT_THROW(AgentConfig::fromJson(j), std::invalid_argument);
}

TEST(TypesTest, AgentConfigValidateEmptyModelId) {
    json j;
    j["modelId"] = "";
    EXPECT_THROW(AgentConfig::fromJson(j), std::invalid_argument);
}

TEST(TypesTest, AgentConfigValidateInvalidMaxSteps) {
    json j;
    j["maxSteps"] = 0;
    EXPECT_THROW(AgentConfig::fromJson(j), std::invalid_argument);
}

TEST(TypesTest, AgentConfigValidateInvalidMaxTokens) {
    json j;
    j["maxTokens"] = -1;
    EXPECT_THROW(AgentConfig::fromJson(j), std::invalid_argument);
}

TEST(TypesTest, AgentConfigValidateInvalidTemperature) {
    json j;
    j["temperature"] = 3.0;
    EXPECT_THROW(AgentConfig::fromJson(j), std::invalid_argument);
}

TEST(TypesTest, AgentConfigValidateInvalidContextSize) {
    json j;
    j["contextSize"] = 0;
    EXPECT_THROW(AgentConfig::fromJson(j), std::invalid_argument);
}

TEST(TypesTest, AgentConfigFromJsonFileNotFound) {
    EXPECT_THROW(AgentConfig::fromJsonFile("/nonexistent/path/config.json"),
                 std::runtime_error);
}

TEST(TypesTest, AgentConfigFromJsonFileMalformed) {
    // Write a temp file with invalid JSON
    std::string tmpPath = (std::filesystem::temp_directory_path() / testsupport::perProcess("gaia_test_malformed.json")).string();
    {
        std::ofstream f(tmpPath);
        f << "{ invalid json }";
    }
    EXPECT_THROW(AgentConfig::fromJsonFile(tmpPath), std::runtime_error);
    std::remove(tmpPath.c_str());
}

TEST(TypesTest, AgentConfigFromJsonFileValid) {
    std::string tmpPath = (std::filesystem::temp_directory_path() / testsupport::perProcess("gaia_test_valid.json")).string();
    {
        std::ofstream f(tmpPath);
        f << R"({"maxSteps": 5, "maxTokens": 1024, "temperature": 0.3})";
    }
    AgentConfig config = AgentConfig::fromJsonFile(tmpPath);
    EXPECT_EQ(config.maxSteps, 5);
    EXPECT_EQ(config.maxTokens, 1024);
    EXPECT_DOUBLE_EQ(config.temperature, 0.3);
    std::remove(tmpPath.c_str());
}

// ---- MIME detection tests (Ttest1) ----

TEST(TypesTest, DetectImageMimeFromPng) {
    const std::uint8_t png[] = {0x89,'P','N','G',0x0D,0x0A,0x1A,0x0A,0,0,0,13};
    EXPECT_EQ(detectImageMimeType(png, sizeof(png)), "image/png");
}
TEST(TypesTest, DetectImageMimeFromJpeg) {
    const std::uint8_t jpg[] = {0xFF,0xD8,0xFF,0xE0,0,0x10,'J','F','I','F',0,0};
    EXPECT_EQ(detectImageMimeType(jpg, sizeof(jpg)), "image/jpeg");
}
TEST(TypesTest, DetectImageMimeFromGif87a) {
    const std::uint8_t gif[] = {'G','I','F','8','7','a',0,0,0,0,0,0};
    EXPECT_EQ(detectImageMimeType(gif, sizeof(gif)), "image/gif");
}
TEST(TypesTest, DetectImageMimeFromGif89a) {
    const std::uint8_t gif[] = {'G','I','F','8','9','a',0,0,0,0,0,0};
    EXPECT_EQ(detectImageMimeType(gif, sizeof(gif)), "image/gif");
}
TEST(TypesTest, DetectImageMimeFromWebp) {
    const std::uint8_t webp[] = {'R','I','F','F',0x24,0,0,0,'W','E','B','P'};
    EXPECT_EQ(detectImageMimeType(webp, sizeof(webp)), "image/webp");
}
TEST(TypesTest, DetectImageMimeFromBmp) {
    const std::uint8_t bmp[] = {'B','M',0,0,0,0,0,0,0,0,0,0};
    EXPECT_EQ(detectImageMimeType(bmp, sizeof(bmp)), "image/bmp");
}
TEST(TypesTest, DetectImageMimeFromShortBufferFallsBackToPng) {
    // AC-15e: 1, 5, 11-byte buffers must not OOB-read the WebP offset-8 probe.
    const std::uint8_t one[] = {0xFF};
    EXPECT_EQ(detectImageMimeType(one, 1), "image/png");
    const std::uint8_t five[] = {'R','I','F','F',0x24};
    EXPECT_EQ(detectImageMimeType(five, 5), "image/png");
    const std::uint8_t eleven[] = {'R','I','F','F',0x24,0,0,0,'W','E','B'};
    EXPECT_EQ(detectImageMimeType(eleven, 11), "image/png");
    // Null buffer guard
    EXPECT_EQ(detectImageMimeType(nullptr, 0), "image/png");
}

// ---- ContentPart tests ----

TEST(TypesTest, ContentPartTextToJson) {
    auto p = ContentPart::makeText("hi");
    json j = p.toJson();
    EXPECT_EQ(j["type"], "text");
    EXPECT_EQ(j["text"], "hi");
}
TEST(TypesTest, ContentPartImageUrlToJson) {
    auto p = ContentPart::makeImageUrl("data:image/png;base64,abc");
    json j = p.toJson();
    EXPECT_EQ(j["type"], "image_url");
    EXPECT_EQ(j["image_url"]["url"], "data:image/png;base64,abc");
}

// ---- Message VLM tests (Ttest3) ----

TEST(TypesTest, MessageBackwardCompatStringContent) {
    // AC-6: text-only message with no parts → content is a JSON string.
    Message msg;
    msg.role = MessageRole::USER;
    msg.content = "hello";
    json j = msg.toJson();
    EXPECT_TRUE(j["content"].is_string());
    EXPECT_EQ(j["content"], "hello");
}

TEST(TypesTest, MessageToJsonArrayForm) {
    // AC-7: with parts set, content is a JSON array of parts.
    Message msg;
    msg.role = MessageRole::USER;
    msg.parts = std::vector<ContentPart>{
        ContentPart::makeText("look"),
        ContentPart::makeImageUrl("data:image/png;base64,abc"),
    };
    json j = msg.toJson();
    ASSERT_TRUE(j["content"].is_array());
    EXPECT_EQ(j["content"].size(), 2u);
    EXPECT_EQ(j["content"][0]["type"], "text");
    EXPECT_EQ(j["content"][0]["text"], "look");
    EXPECT_EQ(j["content"][1]["type"], "image_url");
    EXPECT_EQ(j["content"][1]["image_url"]["url"], "data:image/png;base64,abc");
}

TEST(TypesTest, MessageFromUserTextOnly) {
    Message m = Message::fromUser("plain text", {});
    json j = m.toJson();
    EXPECT_TRUE(j["content"].is_string());
    EXPECT_EQ(j["content"], "plain text");
}

TEST(TypesTest, MessageFromUserWithOneImage) {
    std::vector<std::uint8_t> pngBytes = {0x89,'P','N','G',0x0D,0x0A,0x1A,0x0A,0,0,0,13,0,0,0,0};
    Image img = Image::fromBytes(pngBytes);
    Message m = Message::fromUser("hello", {img});
    json j = m.toJson();
    ASSERT_TRUE(j["content"].is_array());
    EXPECT_EQ(j["content"].size(), 2u);
    EXPECT_EQ(j["content"][0]["type"], "text");
    EXPECT_EQ(j["content"][0]["text"], "hello");
    EXPECT_EQ(j["content"][1]["type"], "image_url");
    std::string url = j["content"][1]["image_url"]["url"].get<std::string>();
    EXPECT_EQ(url.rfind("data:image/png;base64,", 0), 0u);
}

TEST(TypesTest, MessageFromUserWithMultipleImages) {
    std::vector<std::uint8_t> pngBytes = {0x89,'P','N','G',0x0D,0x0A,0x1A,0x0A,0,0,0,13,0,0,0,0};
    std::vector<std::uint8_t> jpgBytes = {0xFF,0xD8,0xFF,0xE0,0,0x10,'J','F','I','F',0,0,0,0,0,0};
    Image a = Image::fromBytes(pngBytes);
    Image b = Image::fromBytes(jpgBytes);
    Message m = Message::fromUser("see these", {a, b});
    json j = m.toJson();
    ASSERT_EQ(j["content"].size(), 3u);
    EXPECT_EQ(j["content"][0]["type"], "text");
    EXPECT_EQ(j["content"][1]["image_url"]["url"].get<std::string>().substr(0, 22),
              "data:image/png;base64,");
    EXPECT_EQ(j["content"][2]["image_url"]["url"].get<std::string>().substr(0, 23),
              "data:image/jpeg;base64,");
}

TEST(TypesTest, MessageFromUserEmptyTextImageOnly) {
    // AC-8b: empty text + images → array with ONLY image parts.
    std::vector<std::uint8_t> pngBytes = {0x89,'P','N','G',0x0D,0x0A,0x1A,0x0A,0,0,0,13,0,0,0,0};
    Image img = Image::fromBytes(pngBytes);
    Message m = Message::fromUser("", {img});
    json j = m.toJson();
    ASSERT_TRUE(j["content"].is_array());
    EXPECT_EQ(j["content"].size(), 1u);
    EXPECT_EQ(j["content"][0]["type"], "image_url");
}

TEST(TypesTest, MessageToolMessageUnaffected) {
    Message msg;
    msg.role = MessageRole::TOOL;
    msg.content = "tool output";
    msg.name = "my_tool";
    msg.toolCallId = "call_42";
    json j = msg.toJson();
    EXPECT_EQ(j["role"], "tool");
    EXPECT_TRUE(j["content"].is_string());
    EXPECT_EQ(j["content"], "tool output");
    EXPECT_EQ(j["name"], "my_tool");
    EXPECT_EQ(j["tool_call_id"], "call_42");
}

// ---- ParsedResponse Tests ----

TEST(TypesTest, ParsedResponseDefaults) {
    ParsedResponse parsed;
    EXPECT_TRUE(parsed.thought.empty());
    EXPECT_TRUE(parsed.goal.empty());
    EXPECT_FALSE(parsed.answer.has_value());
    EXPECT_FALSE(parsed.toolName.has_value());
    EXPECT_FALSE(parsed.toolArgs.has_value());
    EXPECT_FALSE(parsed.plan.has_value());
}

TEST(TypesTest, AToolResultWithNoCallIdIsSentAsAUserMessage) {
    Message msg;
    msg.role = MessageRole::TOOL;
    msg.content = "{\"ok\":true}";
    msg.name = "read_file";
    json j = msg.toJson();
    EXPECT_EQ(j["role"], "user");
    EXPECT_EQ(j["content"], "[Result from read_file]: {\"ok\":true}");
    EXPECT_FALSE(j.contains("tool_call_id"));
    EXPECT_FALSE(j.contains("name"));

    msg.name.reset();
    EXPECT_EQ(msg.toJson()["content"], "[Result from tool]: {\"ok\":true}");
}

TEST(IsLoopbackUrlTest, OnlyCompleteHttpAuthoritiesWithValidPortsAreLocal) {
    for (const auto* url : {"http://[::1]", "https://[::1]:443/api/v1", "http://localhost",
                            "http://127.0.0.2:65535/"})
        EXPECT_TRUE(isLoopbackUrl(url)) << url;
    for (const auto* url : {"other://localhost", "http://localhost?x", "http://localhost#x",
                            "http://localhost:0", "http://localhost:", "http://127.0.0.1:65536",
                            "http://127.0.0.1.", "http://127.00.0.1", "http://[::1]extra", "http://[::1]:bad",
                            "http://[::1]:443:80", "https://[::1]:80#x", "http://[::1]?x@invalid.example/"})
        EXPECT_FALSE(isLoopbackUrl(url)) << url;
}

TEST(IsLoopbackUrlTest, AnAddressWithASignInPartIsNeverTreatedAsLoopback) {
    EXPECT_TRUE(isLoopbackUrl("http://127.0.0.1:13305/api/v1"));
    EXPECT_TRUE(isLoopbackUrl("http://localhost:13305/api/v1"));
    EXPECT_FALSE(isLoopbackUrl("http://user:pw-example@127.0.0.1:13305/api/v1"));
    EXPECT_FALSE(isLoopbackUrl("http://localhost:1@example.com/api/v1"));
    EXPECT_FALSE(isLoopbackUrl("http://127.0.0.1@example.com/"));
}
