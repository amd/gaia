// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The MCP stdio server, driven line by line the way an MCP client drives it.

#include <gtest/gtest.h>

#include <gaia/agent.h>
#include <gaia/mcp_stdio_server.h>
#include <gaia/secrets.h>

#include <random>
#include <sstream>
#include <stdexcept>
#include <utility>
#include <vector>

using namespace gaia;

namespace {

class EchoAgent : public Agent {
public:
    EchoAgent() : Agent(makeConfig()) {
        toolRegistry().registerTool(
            "echo", "Echo the text back",
            [](const json& args) { return json{{"echo", args.value("text", "")}}; },
            {{"text", ToolParamType::STRING, true, "Text to echo"}});
        // Named as a tool that prints what a command wrote, so its lines are masked as command output.
        toolRegistry().registerTool(
            "git_log", "Echo the text back as command output",
            [](const json& args) { return json{{"output", args.value("text", "")}}; },
            {{"text", ToolParamType::STRING, true, "Text to echo"}});
        toolRegistry().registerTool(
            "fail_with", "Fails with the text as its error",
            [](const json& args) { return json{{"status", "error"}, {"error", args.value("text", "")}}; },
            {{"text", ToolParamType::STRING, true, "Error text"}});
        toolRegistry().registerTool(
            "throw_with", "Throws the text",
            [](const json& args) -> json { throw std::runtime_error(args.value("text", "")); },
            {{"text", ToolParamType::STRING, true, "Error text"}});
        toolRegistry().registerTool(
            "fail", "Always fails", [](const json&) { return json{{"status", "error"}, {"error", "boom"}}; });
        toolRegistry().registerTool(
            "gated", "Needs approval", [this](const json&) { ++gatedRuns; return json{{"ran", true}}; }, {}, false,
            ToolPolicy::CONFIRM);
    }

    int gatedRuns = 0;

private:
    static AgentConfig makeConfig() {
        AgentConfig c;
        c.silentMode = true;
        return c;
    }
};

std::vector<json> converse(EchoAgent& agent, const std::string& input) {
    std::istringstream in(input);
    std::ostringstream out;
    McpStdioServer server(agent, "test-server", "9.9.9", in, out);
    server.run();
    std::vector<json> replies;
    std::istringstream lines(out.str());
    for (std::string line; std::getline(lines, line);) {
        if (!line.empty()) replies.push_back(json::parse(line));
    }
    return replies;
}

std::vector<json> converse(const std::string& input) {
    EchoAgent agent;
    return converse(agent, input);
}

std::string callLine(const std::string& tool, const std::string& text, int id = 1) {
    return json{{"jsonrpc", "2.0"},
                {"id", id},
                {"method", "tools/call"},
                {"params", {{"name", tool}, {"arguments", {{"text", text}}}}}}
               .dump() +
           "\n";
}

std::string textOf(const json& reply) { return reply["result"]["content"][0]["text"].get<std::string>(); }

// What the server sends for a result it did not have to change.
std::string asSent(const json& result) { return result.dump(2, ' ', false, json::error_handler_t::replace); }

// Shaped like credentials, assembled so no scanner reads one as real: the text, and the part that must not go out.
const std::string kGhp = std::string("ghp_") + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4";
const std::vector<std::pair<std::string, std::string>>& knownFormats() {
    static const std::vector<std::pair<std::string, std::string>> formats = {
        {"token " + kGhp, kGhp},
        {std::string("pat github_pat_") + "11ABCDEFG0123456789_abcdefghijklmnop", "11ABCDEFG0123456789_abcdefghijklmnop"},
        {std::string("lab glpat-") + "abcdefghij0123456789", "abcdefghij0123456789"},
        {std::string("aws AKIA") + "ABCDEFGHIJKLMNOP", std::string("AKIA") + "ABCDEFGHIJKLMNOP"},
        {std::string("slack xoxb-") + "123456789012-abcdefABCDEF", "123456789012-abcdefABCDEF"},
        {std::string("maps AIza") + "SyA1b2C3d4E5f6G7h8I9j0K1l2", "SyA1b2C3d4E5f6G7h8I9j0K1l2"},
        {std::string("key sk-ant-api03-") + "Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4z", "Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4z"},
        {std::string("key sk-proj-") + "Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4z", "Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4z"},
        {std::string("postgresql://app:") + "hunter2@db.internal:5432/app", "hunter2"},
        {std::string("GET https://api.example.com/v1?access_token=") + "Zq81mXv0Lp7c", "Zq81mXv0Lp7c"},
        {std::string("-----BEGIN PRIVATE") + " KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n-----END PRIVATE" + " KEY-----",
         "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC"},
    };
    return formats;
}

const char* kCallGated = R"({"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"gated"}})" "\n";

}  // namespace

TEST(McpServerTest, HandshakeReportsNameVersionAndOnlyTools) {
    auto r = converse(R"({"jsonrpc":"2.0","id":1,"method":"initialize","params":{}})" "\n");
    ASSERT_EQ(r.size(), 1u);
    EXPECT_EQ(r[0]["id"], 1);
    EXPECT_EQ(r[0]["result"]["serverInfo"]["name"], "test-server");
    EXPECT_EQ(r[0]["result"]["serverInfo"]["version"], "9.9.9");
    EXPECT_TRUE(r[0]["result"]["capabilities"].contains("tools"));
    EXPECT_FALSE(r[0]["result"]["capabilities"].contains("prompts"));
}

TEST(McpServerTest, NotificationsGetNoReply) {
    auto r = converse(
        R"({"jsonrpc":"2.0","method":"notifications/initialized"})" "\n"
        R"({"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":1}})" "\n"
        R"({"jsonrpc":"2.0","id":"p","method":"ping"})" "\n");
    ASSERT_EQ(r.size(), 1u);
    EXPECT_EQ(r[0]["id"], "p");
    EXPECT_TRUE(r[0]["result"].is_object());
}

TEST(McpServerTest, ListsAndCallsTools) {
    auto r = converse(
        R"({"jsonrpc":"2.0","id":1,"method":"tools/list"})" "\n"
        R"({"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"echo","arguments":{"text":"hi"}}})" "\r\n"
        R"({"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"fail"}})" "\n");
    ASSERT_EQ(r.size(), 3u);
    json echo;
    for (const auto& t : r[0]["result"]["tools"]) {
        if (t["name"] == "echo") echo = t;
    }
    ASSERT_FALSE(echo.is_null()) << r[0].dump();
    EXPECT_EQ(echo["description"], "Echo the text back");
    EXPECT_EQ(echo["inputSchema"]["type"], "object");
    EXPECT_EQ(echo["inputSchema"]["properties"]["text"]["type"], "string");
    EXPECT_EQ(echo["inputSchema"]["required"][0], "text");
    EXPECT_FALSE(r[1]["result"]["isError"].get<bool>());
    EXPECT_NE(r[1]["result"]["content"][0]["text"].get<std::string>().find("hi"), std::string::npos);
    EXPECT_TRUE(r[2]["result"]["isError"].get<bool>());
}

TEST(McpServerTest, ErrorsCarryTheRequestId) {
    auto r = converse(
        "not json\n"
        R"({"jsonrpc":"2.0","id":7,"method":"prompts/list"})" "\n"
        R"({"jsonrpc":"2.0","id":8,"method":"tools/call","params":{}})" "\n"
        R"({"jsonrpc":"2.0","id":9,"method":42})" "\n");
    ASSERT_EQ(r.size(), 4u);
    EXPECT_EQ(r[0]["error"]["code"], -32700);
    EXPECT_TRUE(r[0]["id"].is_null());
    EXPECT_EQ(r[1]["id"], 7);
    EXPECT_EQ(r[1]["error"]["code"], -32601);
    EXPECT_EQ(r[2]["id"], 8);
    EXPECT_EQ(r[2]["error"]["code"], -32602);
    EXPECT_EQ(r[3]["id"], 9);
    EXPECT_EQ(r[3]["error"]["code"], -32600);
}

TEST(McpServerTest, AToolThatNeedsApprovalIsRefusedWithoutOne) {
    EchoAgent agent;
    auto r = converse(agent, kCallGated);
    ASSERT_EQ(r.size(), 1u);
    EXPECT_TRUE(r[0]["result"]["isError"].get<bool>()) << r[0].dump();
    EXPECT_EQ(agent.gatedRuns, 0);
}

TEST(McpServerTest, TheConfirmCallbackDecidesAGatedCall) {
    EchoAgent denied;
    denied.setToolConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::DENY; });
    EXPECT_TRUE(converse(denied, kCallGated)[0]["result"]["isError"].get<bool>());
    EXPECT_EQ(denied.gatedRuns, 0);

    EchoAgent allowed;
    allowed.setToolConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    EXPECT_FALSE(converse(allowed, kCallGated)[0]["result"]["isError"].get<bool>());
    EXPECT_EQ(allowed.gatedRuns, 1);
}

TEST(McpServerTest, AToolResultIsMaskedBeforeTheCallingProgramReadsIt) {
    auto r = converse(callLine("echo", "token=" + kGhp));
    ASSERT_EQ(r.size(), 1u);
    EXPECT_EQ(r[0].dump().find(kGhp), std::string::npos) << r[0].dump();
    EXPECT_NE(textOf(r[0]).find("[redacted]"), std::string::npos) << r[0].dump();
    EXPECT_FALSE(r[0]["result"]["isError"].get<bool>());
}

TEST(McpServerTest, EveryCredentialFormatTheAgentMasksIsMaskedHereToo) {
    EchoAgent agent;
    for (const auto& [text, secret] : knownFormats()) {
        for (const char* tool : {"echo", "git_log", "fail_with", "throw_with"}) {
            auto r = converse(agent, callLine(tool, text));
            ASSERT_EQ(r.size(), 1u);
            EXPECT_EQ(r[0].dump().find(secret), std::string::npos) << tool << ": " << r[0].dump();
        }
    }
}

TEST(McpServerTest, AFailedToolsErrorTextIsMaskedAndStaysAnError) {
    for (const char* tool : {"fail_with", "throw_with"}) {
        auto r = converse(callLine(tool, "could not push to https://deploy:" + kGhp + "@git.example.com/r.git"));
        ASSERT_EQ(r.size(), 1u);
        EXPECT_EQ(r[0].dump().find(kGhp), std::string::npos) << tool << ": " << r[0].dump();
        EXPECT_NE(textOf(r[0]).find("could not push to"), std::string::npos) << r[0].dump();
        EXPECT_TRUE(r[0]["result"]["isError"].get<bool>()) << r[0].dump();
    }
}

TEST(McpServerTest, AnInternalErrorsTextIsMasked) {
    EchoAgent agent;
    agent.setToolConfirmCallback([](const std::string&, const json&) -> ToolConfirmResult {
        throw std::runtime_error("approval store unreadable: ./.env:3:API_KEY=" + kGhp + "\nsee token " + kGhp);
    });
    auto r = converse(agent, kCallGated);
    ASSERT_EQ(r.size(), 1u);
    ASSERT_TRUE(r[0].contains("error")) << r[0].dump();
    EXPECT_EQ(r[0]["error"]["code"], -32603);
    const std::string message = r[0]["error"]["message"].get<std::string>();
    EXPECT_EQ(message.find(kGhp), std::string::npos) << message;
    EXPECT_NE(message.find("approval store unreadable"), std::string::npos) << message;
    EXPECT_EQ(agent.gatedRuns, 0);
}

TEST(McpServerTest, ALineACommandPrintedFromACredentialFileIsHidden) {
    const std::string line = std::string("./.env:3:DB_PASSWORD=") + "hunter2";
    auto r = converse(callLine("git_log", "src/a.cpp:1:int x;\n" + line + "\nsrc/b.cpp:2:int y;"));
    ASSERT_EQ(r.size(), 1u);
    const std::string text = textOf(r[0]);
    EXPECT_EQ(text.find("hunter2"), std::string::npos) << text;
    EXPECT_NE(text.find("[credential file content hidden]"), std::string::npos) << text;
    EXPECT_NE(text.find("int x;"), std::string::npos) << text;
    EXPECT_NE(text.find("int y;"), std::string::npos) << text;
}

TEST(McpServerTest, AResultWithNothingToMaskGoesOutUnchanged) {
    EchoAgent agent;
    const std::vector<std::string> plain = {
        "",
        "hello",
        "git@github.com:amd/gaia.git",
        "pip install sk-learn-extra-tools",
        "https://example.com/search?q=token&page=2",
        "line one\nline two\r\n\ttabbed \"quoted\" back\\slash",
        "caf\xc3\xa9 \xe6\x97\xa5\xe6\x9c\xac\xe8\xaa\x9e \xf0\x9f\x99\x82",
        "ghp_short AKIA123 sk-x xoxb-1",
        std::string(200000, 'a'),
    };
    for (const auto& text : plain) {
        for (const char* tool : {"echo", "git_log"}) {
            auto r = converse(agent, callLine(tool, text));
            ASSERT_EQ(r.size(), 1u);
            const json expected = std::string(tool) == "echo" ? json{{"echo", text}} : json{{"output", text}};
            EXPECT_EQ(textOf(r[0]), asSent(expected)) << tool;
            EXPECT_FALSE(r[0]["result"]["isError"].get<bool>());
        }
    }
    auto failed = converse(agent, callLine("fail_with", "no such file: notes.txt"));
    ASSERT_EQ(failed.size(), 1u);
    EXPECT_EQ(textOf(failed[0]), asSent(json{{"status", "error"}, {"error", "no such file: notes.txt"}}));
    EXPECT_TRUE(failed[0]["result"]["isError"].get<bool>());
}

TEST(McpServerTest, CredentialsAnywhereInALargeResultAreMasked) {
    const std::string filler = "the quick brown fox jumps over the lazy dog\n";
    constexpr std::size_t kMark = 64 * 1024;
    constexpr std::size_t kTotal = 2 * 1024 * 1024;
    const std::size_t half = kGhp.size() / 2;
    // One at the very start, one across each 64 KiB mark, one at the very end.
    std::string big = kGhp + " ";
    std::size_t placed = 1;
    for (std::size_t mark = kMark; mark < kTotal; mark += kMark) {
        while (big.size() + filler.size() < mark - half) big += filler;
        big.append(mark - half - 1 - big.size(), '.');
        big += " " + kGhp + " ";
        ++placed;
    }
    big += "\n" + kGhp;
    ++placed;

    auto r = converse(callLine("echo", big));
    ASSERT_EQ(r.size(), 1u);
    const std::string text = textOf(r[0]);
    EXPECT_EQ(text.find("ghp_"), std::string::npos);
    std::size_t masked = 0;
    for (std::size_t at = text.find("[redacted]"); at != std::string::npos; at = text.find("[redacted]", at + 1)) ++masked;
    EXPECT_EQ(masked, placed);
    EXPECT_GT(text.size(), big.size() - placed * kGhp.size());
}

TEST(McpServerTest, AResultIsMaskedExactlyAsTheAgentMasksIt) {
    std::mt19937 rng(20261203);
    const std::string alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 \n\t:/=@?&-_.\"\\{}[]";
    const auto& formats = knownFormats();
    constexpr int kRounds = 2000;
    std::string input;
    std::vector<std::pair<std::string, std::vector<std::string>>> sent;  // the text, and the parts that must not go out
    for (int i = 0; i < kRounds; ++i) {
        std::string text;
        std::vector<std::string> secrets;
        const int pieces = static_cast<int>(rng() % 4);
        for (int p = 0; p <= pieces; ++p) {
            const std::size_t len = rng() % 300;
            for (std::size_t c = 0; c < len; ++c) text += alphabet[rng() % alphabet.size()];
            if (p < pieces) {
                const auto& format = formats[rng() % formats.size()];
                text += "\n" + format.first + "\n";
                secrets.push_back(format.second);
            }
        }
        input += callLine(i % 2 ? "git_log" : "echo", text, i);
        sent.emplace_back(std::move(text), std::move(secrets));
    }
    auto r = converse(input);
    ASSERT_EQ(r.size(), static_cast<std::size_t>(kRounds));
    for (int i = 0; i < kRounds; ++i) {
        const std::string& text = sent[i].first;
        const json raw = i % 2 ? json{{"output", text}} : json{{"echo", text}};
        ASSERT_EQ(r[i]["id"], i);
        const std::string got = textOf(r[i]);
        ASSERT_EQ(got, asSent(redactToolResult(i % 2 ? "git_log" : "echo", raw))) << "round " << i;
        for (const auto& secret : sent[i].second) {
            ASSERT_EQ(got.find(secret), std::string::npos) << "round " << i << ": " << got;
        }
    }
}
