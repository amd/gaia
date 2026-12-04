// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include "../agents/gaiacpp/skill_tool_host.h"
#include "gaia/mcp_client.h"

using namespace gaia;

TEST(SkillToolHost, TheHostIsStartedAsAStdioMcpServerHeldToTheChatsFolders) {
    const json config = skillToolHostConfig("/opt/gaia/bin/gaia", "/home/u/.gaia/skills/rss-digest", {"/work/a", "/work/b c"});
    EXPECT_EQ(config["type"], "stdio");
    EXPECT_EQ(config["command"], "/opt/gaia/bin/gaia");
    EXPECT_EQ(config["args"], (json{"skill", "tool-host", "--skill-dir", "/home/u/.gaia/skills/rss-digest", "--allow-dir",
                                    "/work/a", "--allow-dir", "/work/b c"}));
    EXPECT_EQ(skillToolHostConfig("gaia", "/s", {})["args"], (json{"skill", "tool-host", "--skill-dir", "/s"}))
        << "no folder named: the host allows none";
    EXPECT_EQ(config[kHostTimeoutKey], kSkillToolCallSeconds) << "a tool may run a program for 15 minutes";
    EXPECT_EQ(skillToolHostConfig("gaia", "/s", {}, true)["args"],
              (json{"skill", "tool-host", "--skill-dir", "/s", "--private"}));
}

TEST(SkillToolHost, OnlyACommandThatAnswersTheProbeCounts) {
    EXPECT_TRUE(isSkillToolHostProbe("gaia-skill-tool-host\n"));
    EXPECT_FALSE(isSkillToolHostProbe("usage: gaia skill [-h] <subcommand>\n"));
    EXPECT_FALSE(isSkillToolHostProbe(""));
}

TEST(SkillToolHost, AServerNameThatKeepsItsToolsInsideAFunctionName) {
    EXPECT_EQ(skillToolHostServer("rss-digest"), "skill-rss-digest");
    EXPECT_EQ(skillToolHostToolName("rss-digest", "fetch_rss"), "mcp_skill-rss-digest_fetch_rss");
    EXPECT_EQ(skillToolHostLabel("mcp_skill-rss-digest_fetch_rss"), "Run fetch_rss from the rss-digest skill");
    EXPECT_EQ(skillToolHostLabel("mcp_github_create_issue"), "") << "a connector's tool is not a skill's";
    EXPECT_EQ(skillToolHostLabel("mcp_skill-broken"), "");
    EXPECT_EQ(skillToolHostLabel("bash_execute"), "");
}

TEST(SkillToolHost, AToolSetIsStartedByNameAndItsToolsKeepAFunctionName) {
    const json config = toolSetHostConfig("/opt/gaia/bin/gaia", "email", {"/work/a"}, true);
    EXPECT_EQ(config["args"], (json{"skill", "tool-host", "--tool-set", "email", "--private", "--allow-dir", "/work/a"}));
    EXPECT_EQ(config[kHostTimeoutKey], kSkillToolCallSeconds);
    EXPECT_EQ(toolSetServer("email"), "gaia-email");
    EXPECT_EQ(toolSetHostConfig("gaia", "audio", {}, false, true)["args"],
              (json{"skill", "tool-host", "--tool-set", "audio", "--offline"}));
    EXPECT_EQ(toolSetHostConfig("gaia", "audio", {})[kHostTimeoutKey], 7230) << "a long recording takes the Python agent two hours too";
    EXPECT_EQ(skillToolHostConfig("gaia", "/s", {}, false, true)["args"],
              (json{"skill", "tool-host", "--skill-dir", "/s", "--offline"}));
    EXPECT_TRUE(toolSetGoesOnline("browser") && toolSetGoesOnline("email") && !toolSetGoesOnline("audio"));
    EXPECT_EQ(toolSetHostConfig("gaia", "dictation", {"/w"}, false, false, "Qwen3.6-35B-A3B-GGUF")["args"],
              (json{"skill", "tool-host", "--tool-set", "dictation", "--model", "Qwen3.6-35B-A3B-GGUF", "--allow-dir", "/w"}))
        << "a tool that asks a model itself uses the chat's own";
    EXPECT_EQ(toolSetHostConfig("gaia", "dictation", {})[kHostTimeoutKey], 3630);
    EXPECT_EQ(toolSetOutputFolder("dictation"), "cache/audio/generations");
    EXPECT_EQ(toolSetOutputFolder("audio"), "transcripts");
    EXPECT_EQ(toolSetOutputFolder("sd"), "cache/sd/images");
    EXPECT_EQ(toolSetOutputFolder("audio_generation"), "cache/audio/generations");
    EXPECT_EQ(toolSetOutputFolder("browser"), "") << "a download goes where the chat's folders allow";
    EXPECT_EQ(toolSetOutputFolder("email"), "");
    EXPECT_TRUE(toolSetWithheldWhenCompact("email") && toolSetWithheldWhenCompact("sd") &&
                !toolSetWithheldWhenCompact("browser"));
    EXPECT_EQ(toolSetToolName("email", "list_inbox"), "mcp_gaia-email_list_inbox");
    const std::map<std::string, std::vector<std::string>> sets = {{"audio", {"transcribe_media"}},
                                                                  {"audio_generation", {"generate_music"}}};
    EXPECT_EQ(toolSetToolOf(sets, "mcp_gaia-audio_generation_generate_music"), "generate_music");
    EXPECT_EQ(toolSetToolOf(sets, "mcp_gaia-audio_transcribe_media"), "transcribe_media");
    EXPECT_EQ(toolSetToolOf(sets, "mcp_gaia-audio_generation_generate_x"), "") << "not a tool the set brings";
    EXPECT_EQ(toolSetToolOf(sets, "mcp_github_create_issue"), "");
}

TEST(SkillToolHost, TheListingOfToolSetsIsReadStrictly) {
    const auto sets = parseToolSets(
        "log line\n{\"email\": [\"list_inbox\", \"read_email\"], \"browser\": [\"search_web\"], \"Bad Name\": [\"x\"], "
        "\"sd\": \"not a list\", \"audio\": [\"ok_tool\", \"bad tool\", 7, \"\"], \"empty\": []}");
    EXPECT_EQ(sets.size(), 3u);
    EXPECT_EQ(sets.at("email"), (std::vector<std::string>{"list_inbox", "read_email"}));
    EXPECT_EQ(sets.at("browser"), (std::vector<std::string>{"search_web"}));
    EXPECT_EQ(sets.at("audio"), (std::vector<std::string>{"ok_tool"})) << "a name that is not a plain tool name is dropped";
    EXPECT_TRUE(parseToolSets("usage: gaia skill ...").empty());
    EXPECT_TRUE(parseToolSets("[1, 2]").empty());
    EXPECT_TRUE(parseToolSets("{broken").empty());
    // A tool whose registered name would pass 64 characters is not offered.
    const std::string longTool(60, 'x');
    EXPECT_TRUE(parseToolSets("{\"email\": [\"" + longTool + "\"]}").empty());
}

TEST(SkillToolHost, AHostedToolsResultIsHandedOnAsTheToolReturnedIt) {
    const json image = {{"status", "success"}, {"image_path", "/home/u/.gaia/cache/sd/images/cat.png"}};
    // What the host sends: the tool's JSON as text, and the same object beside it.
    EXPECT_EQ(hostedToolResult({{"content", {{{"type", "text"}, {"text", image.dump()}}}}, {"isError", false},
                                {"structuredContent", image}}),
              image);
    EXPECT_EQ(hostedToolResult({{"content", {{{"type", "text"}, {"text", image.dump()}}}}}), image);
    // A tool that returns text, a list, or a number.
    EXPECT_EQ(hostedToolResult({{"content", {{{"type", "text"}, {"text", "Web search results for: x"}}}}}),
              (json{{"status", "success"}, {"result", "Web search results for: x"}}));
    EXPECT_EQ(hostedToolResult({{"content", {{{"type", "text"}, {"text", "[1, 2]"}}}}}),
              (json{{"status", "success"}, {"result", {1, 2}}}));
    // A failure: the tool's own error object is kept, the host's plain refusal becomes one.
    const json refused = {{"status", "error"}, {"error", "Access denied"}, {"executed", false}};
    EXPECT_EQ(hostedToolResult({{"content", {{{"type", "text"}, {"text", refused.dump()}}}}, {"isError", true}}), refused);
    EXPECT_EQ(hostedToolResult({{"content", {{{"type", "text"}, {"text", "read_note failed: boom"}}}}, {"isError", true}}),
              (json{{"status", "error"}, {"error", "read_note failed: boom"}}));
    EXPECT_EQ(hostedToolResult({{"content", {{{"type", "text"}, {"text", "{\"ok\": true}"}}}}, {"isError", true},
                                {"structuredContent", {{"ok", true}}}}),
              (json{{"status", "error"}, {"error", "{\"ok\": true}"}}))
        << "a failure is never read as the success beside it";
    // Anything that is not the host's shape is left alone.
    const json other = {{"error", "Not connected"}};
    EXPECT_EQ(hostedToolResult(other), other);
    const json twoParts = {{"content", {{{"type", "text"}, {"text", "a"}}, {{"type", "text"}, {"text", "b"}}}}};
    EXPECT_EQ(hostedToolResult(twoParts), twoParts);
    EXPECT_EQ(hostedToolResult("text"), json("text"));
}

TEST(SkillToolHost, TheLiveBrowserGoesOnlineAndWaitsForASignIn) {
    EXPECT_TRUE(toolSetGoesOnline("browser_use"));
    EXPECT_EQ(toolSetHostConfig("gaia", "browser_use", {})[kHostTimeoutKey], 390);
}

TEST(SkillToolHost, SpeechIsOffWhereGaiaHasNotProvenItsVoice) {
    EXPECT_EQ(speechUnprovenReason("win32"), "");
    EXPECT_EQ(speechUnprovenReason("linux"), "");
    EXPECT_EQ(noSpeechPrompt("linux"), "");
    // The wording is the Python agent's own (gaia.config.speech_output_unproven_reason).
    EXPECT_EQ(speechUnprovenReason("darwin"),
              "Reading aloud and dictation aren't offered on macOS yet, because GAIA hasn't verified its local "
              "voice there. They work on Windows and Linux; follow https://github.com/amd/gaia/issues/8831 for "
              "macOS.");
    const std::string note = noSpeechPrompt("darwin");
    EXPECT_NE(note.find("NO SPEECH OUTPUT ON THIS PC"), std::string::npos);
    EXPECT_NE(note.find("`say`"), std::string::npos);
}
