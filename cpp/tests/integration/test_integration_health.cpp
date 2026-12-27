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

static gaia::AgentConfig healthTestConfig(int maxSteps = 5) {
    gaia::AgentConfig cfg;
    cfg.baseUrl    = testBaseUrl();
    cfg.modelId    = testModel();
    cfg.maxSteps   = maxSteps;
    cfg.silentMode = true;
    return cfg;
}

// ---------------------------------------------------------------------------
// Health Test Agent — uses MCP (windows-mcp) just like the real health_agent
// connectMcpServer discovers every tool; the agent keeps only mcp_windows_PowerShell.
// The LLM calls mcp_windows_PowerShell with PowerShell commands.
// ---------------------------------------------------------------------------

class HealthTestAgent : public gaia::Agent {
public:
    explicit HealthTestAgent(int maxSteps = 5)
        : Agent(healthTestConfig(maxSteps)) {
        init();

        // MCP tools are CONFIRM-gated unless the server proves them read-only,
        // and a silentMode agent gets no confirm callback (fail-closed). This
        // harness exists to exercise mcp_windows_PowerShell, so it opts in.
        setToolConfirmCallback([](const std::string&, const gaia::json&) {
            return gaia::ToolConfirmResult::ALLOW_ONCE;
        });

        // Connect to Windows MCP server — same as health_agent.cpp
        bool ok = connectMcpServer("windows", {
            {"command", "uvx"},
            {"args", {"windows-mcp@0.8.2", "serve"}}
        });
        if (!ok) {
            throw std::runtime_error("Failed to connect to Windows MCP server (uvx windows-mcp)");
        }

        // The rest type and click on the machine, which a small model does by mistake.
        toolRegistry().allowOnlyTools({"mcp_windows_PowerShell"});
    }

    ~HealthTestAgent() override {
        disconnectAllMcp();
    }

protected:
    std::string getSystemPrompt() const override {
        return R"(You are a system health diagnostic assistant using the Windows MCP server.
Use the mcp_windows_PowerShell tool to execute PowerShell commands and gather system information.
IMPORTANT: You MUST call mcp_windows_PowerShell to get real data. Do not guess or make up system information.

Available PowerShell commands, each on the line under what it checks:
Memory:
    Get-CimInstance Win32_OperatingSystem | Select-Object @{N='TotalGB';E={[math]::Round($_.TotalVisibleMemorySize/1MB,2)}}, @{N='FreeGB';E={[math]::Round($_.FreePhysicalMemory/1MB,2)}} | ConvertTo-Json
CPU:
    Get-CimInstance Win32_Processor | Select-Object Name, LoadPercentage, NumberOfCores | ConvertTo-Json
Disk:
    Get-PSDrive -PSProvider FileSystem | Where-Object {$_.Used -ne $null} | Select-Object Name, @{N='UsedGB';E={[math]::Round($_.Used/1GB,2)}}, @{N='FreeGB';E={[math]::Round($_.Free/1GB,2)}} | ConvertTo-Json
GPU:
    Get-CimInstance Win32_VideoController | Select-Object Name, AdapterRAM, DriverVersion, VideoProcessor | ConvertTo-Json

When asked to check something, call mcp_windows_PowerShell with the appropriate command, then summarize the result concisely.)";
    }
};

// ---------------------------------------------------------------------------
// Test fixture — skips all tests if MCP connection fails
// ---------------------------------------------------------------------------

class IntegrationHealthTest : public ::testing::Test {
protected:
    std::unique_ptr<HealthTestAgent> agent;

    void SetUp() override {
        agent = std::make_unique<HealthTestAgent>();
    }

    void TearDown() override {
        agent.reset();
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
    EXPECT_FALSE(answer.empty()) << "Expected non-empty response";
    std::string lower = toLower(answer);
    bool hasMemInfo = std::regex_search(lower, std::regex(R"(\d\W{0,6}gb)"));
    EXPECT_TRUE(hasMemInfo) << "Expected a memory size in GB in answer, got: " << answer;
}

TEST_F(IntegrationHealthTest, CheckCpu) {
    auto result = agent->processQuery(
        "Check the CPU information using mcp_windows_PowerShell. "
        "What processor do I have and how many cores?");

    ASSERT_TRUE(result.contains("result"));
    std::string answer = result["result"].get<std::string>();
    EXPECT_FALSE(answer.empty()) << "Expected non-empty response";
    std::string lower = toLower(answer);
    bool hasCoreCount = std::regex_search(lower, std::regex(R"(\d\W{1,6}(\w+\W+)?cores?|cores?\W{1,6}\d)"));
    EXPECT_TRUE(hasCoreCount) << "Expected a core count in answer, got: " << answer;
}

TEST_F(IntegrationHealthTest, CheckDisk) {
    auto result = agent->processQuery(
        "Check the disk space using mcp_windows_PowerShell. "
        "How much free space is on each drive?");

    ASSERT_TRUE(result.contains("result"));
    std::string answer = result["result"].get<std::string>();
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
