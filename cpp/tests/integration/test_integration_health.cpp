// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Integration tests for System Health Agent use-cases.
// Tests the full stack: LLM reasoning + MCP transport + windows-mcp PowerShell tool.
// Mirrors the real health_agent architecture: connectMcpServer("windows", ...)
// auto-discovers mcp_windows_PowerShell and the LLM calls it to run PowerShell.
//
// Requires:
//   - Windows (PowerShell + windows-mcp)
//   - uvx installed (pip install uv)
//   - lemonade-server running with the test model loaded
//
// Env vars:
//   GAIA_CPP_TEST_MODEL  — model ID (default: Qwen3-4B-Instruct-2507-GGUF)
//   GAIA_CPP_BASE_URL    — LLM endpoint (default: http://localhost:13305/api/v1)

#include <gtest/gtest.h>
#include <gaia/agent.h>
#include <gaia/types.h>

#include <algorithm>
#include <cctype>
#include <cstdlib>
#include <regex>
#include <string>

#ifndef _WIN32
TEST(IntegrationHealth, SkipNonWindows) {
    GTEST_SKIP() << "Health integration tests require Windows";
}
#else

// ---------------------------------------------------------------------------
// Env var helpers
// ---------------------------------------------------------------------------

static std::string testModel() {
    return gaia::getEnvVar("GAIA_CPP_TEST_MODEL", "Qwen3-4B-Instruct-2507-GGUF");
}

static std::string testBaseUrl() {
    return gaia::getEnvVar("GAIA_CPP_BASE_URL", "http://localhost:13305/api/v1");
}

static std::string toLower(std::string s) {
    std::transform(s.begin(), s.end(), s.begin(),
                   [](unsigned char c) { return std::tolower(c); });
    return s;
}

static gaia::AgentConfig healthTestConfig(int maxSteps = 3) {
    gaia::AgentConfig cfg;
    cfg.baseUrl    = testBaseUrl();
    cfg.modelId    = testModel();
    cfg.maxSteps   = maxSteps;
    cfg.temperature = 0.0;
    cfg.silentMode = true;
    return cfg;
}

// ---------------------------------------------------------------------------
// Health Test Agent — uses MCP (windows-mcp) just like the real health_agent
// Exercise the same PowerShell-only tool set as the diagnostic example.
// The LLM calls mcp_windows_PowerShell with PowerShell commands.
// ---------------------------------------------------------------------------

static constexpr const char* kMemory =
    "Get-CimInstance Win32_OperatingSystem | Select-Object TotalVisibleMemorySize, FreePhysicalMemory | ConvertTo-Json";
static constexpr const char* kCPU =
    "Get-CimInstance Win32_Processor | Select-Object Name, LoadPercentage, NumberOfCores | ConvertTo-Json";
static constexpr const char* kDisk =
    "Get-CimInstance Win32_LogicalDisk | Select-Object DeviceID, FreeSpace | ConvertTo-Json";

class HealthTestAgent : public gaia::Agent {
public:
    explicit HealthTestAgent(int maxSteps = 3)
        : Agent(healthTestConfig(maxSteps)) {
        init();

        // MCP tools are CONFIRM-gated unless the server proves them read-only,
        // and a silentMode agent gets no confirm callback (fail-closed). This
        // harness exists to exercise mcp_windows_PowerShell, so it opts in.
        setToolConfirmCallback([](const std::string& name, const gaia::json& args) {
            // Only approve the read-only command lines supplied by this fixture.
            const auto command = args.value("command", std::string{});
            if (name == "mcp_windows_PowerShell" &&
                (command == kMemory || command == kCPU || command == kDisk)) {
                return gaia::ToolConfirmResult::ALLOW_ONCE;
            }
            ADD_FAILURE() << "Unexpected diagnostic request: " << name << " " << command;
            return gaia::ToolConfirmResult::DENY;
        });

        // Connect to Windows MCP server — same as health_agent.cpp
        bool ok = connectMcpServer("windows", {
            {"command", "uvx"},
            {"args", {"windows-mcp@0.8.2", "serve", "--tools", "PowerShell"}}
        });
        if (!ok) {
            throw std::runtime_error("Failed to connect to Windows MCP server (uvx windows-mcp)");
        }
    }

    ~HealthTestAgent() override {
        disconnectAllMcp();
    }

protected:
    std::string getSystemPrompt() const override {
        return std::string("Use mcp_windows_PowerShell to get live system information. "
                           "Copy the relevant command exactly into the command argument.\n")
            + "Memory (KiB): " + kMemory + "\nCPU: " + kCPU + "\nDisk (bytes): " + kDisk
            + "\nQuote the measured numbers in their original units without conversion. Do not guess.";
    }
};

// ---------------------------------------------------------------------------
// Test fixture
// ---------------------------------------------------------------------------

class IntegrationHealthTest : public ::testing::Test {
protected:
    std::unique_ptr<HealthTestAgent> agent;

    void SetUp() override {
        agent = std::make_unique<HealthTestAgent>();
        ASSERT_TRUE(agent->tools().isEnabled("mcp_windows_PowerShell"));
        EXPECT_FALSE(agent->tools().isEnabled("mcp_windows_Type"));
    }

    // A refusal or the user's question can contain words like "memory".
    // Require evidence from the corresponding command as well as the answer.
    bool measured(const std::string& field, std::string answer) const {
        // The JSON from ConvertTo-Json can be escaped inside an MCP result.
        const std::regex value(field + R"(\\?"\s*:\s*([0-9]+))");
        answer.erase(std::remove(answer.begin(), answer.end(), ','), answer.end());
        const auto history = agent->history();
        return std::any_of(history.begin(), history.end(), [&](const auto& message) {
            std::smatch match;
            return message.role == gaia::MessageRole::TOOL &&
                   message.name == "mcp_windows_PowerShell" &&
                   std::regex_search(message.content, match, value) &&
                   std::regex_search(answer, std::regex("\\b" + match.str(1) + "\\b"));
        });
    }
};

// ---------------------------------------------------------------------------
// Tests — LLM + MCP + real PowerShell
// ---------------------------------------------------------------------------

TEST_F(IntegrationHealthTest, CheckMemory) {
    auto result = agent->processQuery(
        "Check the system memory using mcp_windows_PowerShell. "
        "How much total RAM do I have and how much is free?");

    ASSERT_TRUE(result.contains("result"));
    std::string answer = result["result"].get<std::string>();
    EXPECT_TRUE(measured("FreePhysicalMemory", answer)) << answer;
    EXPECT_TRUE(measured("TotalVisibleMemorySize", answer)) << answer;
    EXPECT_FALSE(answer.empty()) << "Expected non-empty response";
    std::string lower = toLower(answer);
    bool hasMemInfo = lower.find("gb") != std::string::npos
                   || lower.find("memory") != std::string::npos
                   || lower.find("ram") != std::string::npos;
    EXPECT_TRUE(hasMemInfo) << "Expected memory info in answer, got: " << answer;
}

TEST_F(IntegrationHealthTest, CheckCpu) {
    auto result = agent->processQuery(
        "Check the CPU information using mcp_windows_PowerShell. "
        "What processor do I have and how many cores?");

    ASSERT_TRUE(result.contains("result"));
    std::string answer = result["result"].get<std::string>();
    EXPECT_TRUE(measured("NumberOfCores", answer)) << answer;
    EXPECT_FALSE(answer.empty()) << "Expected non-empty response";
    std::string lower = toLower(answer);
    bool hasCpuInfo = lower.find("core") != std::string::npos
                   || lower.find("processor") != std::string::npos
                   || lower.find("cpu") != std::string::npos
                   || lower.find("amd") != std::string::npos
                   || lower.find("intel") != std::string::npos
                   || lower.find("ryzen") != std::string::npos;
    EXPECT_TRUE(hasCpuInfo) << "Expected CPU info in answer, got: " << answer;
}

TEST_F(IntegrationHealthTest, CheckDisk) {
    auto result = agent->processQuery(
        "Check the disk space using mcp_windows_PowerShell. "
        "How much free space is on each drive?");

    ASSERT_TRUE(result.contains("result"));
    std::string answer = result["result"].get<std::string>();
    EXPECT_TRUE(measured("FreeSpace", answer)) << answer;
    EXPECT_FALSE(answer.empty()) << "Expected non-empty response";
    std::string lower = toLower(answer);
    bool hasDiskInfo = lower.find("gb") != std::string::npos
                    || lower.find("drive") != std::string::npos
                    || lower.find("disk") != std::string::npos
                    || lower.find("c:") != std::string::npos
                    || lower.find("free") != std::string::npos;
    EXPECT_TRUE(hasDiskInfo) << "Expected disk info in answer, got: " << answer;
}

#endif // _WIN32
