// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The Full access audit trail: one line per shell command run with nobody asked, in the
// file and format the Python agent writes (src/gaia/security.py, audit_shell_command).

#include <gtest/gtest.h>

#include <gaia/shell_audit.h>
#include <gaia/tool_registry.h>

#include <filesystem>
#include <fstream>
#include <regex>
#include <sstream>
#include <string>
#include <vector>

#include "support/env.h"
#include "support/unique_temp.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

class ShellAuditTest : public ::testing::Test {
protected:
    void SetUp() override {
        home_ = fs::temp_directory_path() / testsupport::perProcess("gaia_shell_audit");
        fs::remove_all(home_);
        fs::create_directories(home_);
        testsupport::setEnv("GAIA_HOME", home_.string());
        registry_.registerTool("bash_execute", "Run a command",
                               [this](const json&) {
                                   ++ran_;
                                   return json{{"exit_code", 0}};
                               },
                               {{"command", ToolParamType::STRING, true, "The command"}}, false, ToolPolicy::ALLOW);
        registry_.registerTool("file_read", "Read a file",
                               [](const json&) { return json{{"content", ""}}; },
                               {{"command", ToolParamType::STRING, false, "Unused"}}, false, ToolPolicy::ALLOW);
    }
    void TearDown() override {
        testsupport::unsetEnv("GAIA_HOME");
        fs::remove_all(home_);
    }

    fs::path log() const { return home_ / "cache" / "file_audit.log"; }
    std::vector<std::string> lines() const {
        std::vector<std::string> out;
        std::ifstream in(log());
        for (std::string line; std::getline(in, line);) out.push_back(line);
        return out;
    }

    fs::path home_;
    ToolRegistry registry_;
    int ran_ = 0;
    bool fullAccess_ = true;
};

TEST_F(ShellAuditTest, AFullAccessCommandIsWrittenInThePythonAgentsLineFormat) {
    registry_.setRunObserver(shellAuditObserver([this] { return fullAccess_; }, [] { return std::string("/work"); }));

    const json result = registry_.executeTool("bash_execute", json{{"command", "git status --short"}});

    EXPECT_EQ(result.value("exit_code", -1), 0) << result.dump();
    EXPECT_EQ(shellAuditLogPath(), log().u8string());
    const std::vector<std::string> written = lines();
    ASSERT_EQ(written.size(), 1u);
    const std::regex shape(R"(^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} \| INFO \| SHELL \| bypass \| cwd=/work \| )"
                           R"(git status --short \| segments=\[\]$)");
    EXPECT_TRUE(std::regex_match(written[0], shape)) << written[0];
}

TEST_F(ShellAuditTest, CredentialsInTheCommandAreMaskedInTheLog) {
    const std::string token = "ghp_abcdefghijklmnopqrstuvwxyz0123456789";
    auditShellCommand("git push https://alice:" + token + "@github.com/amd/gaia.git", "/work");

    const std::vector<std::string> written = lines();
    ASSERT_EQ(written.size(), 1u);
    EXPECT_EQ(written[0].find(token), std::string::npos) << written[0];
    EXPECT_NE(written[0].find("git push https://[redacted]@github.com/amd/gaia.git"), std::string::npos)
        << written[0];
}

TEST_F(ShellAuditTest, OnlyShellCommandsRunUnderFullAccessAreWritten) {
    registry_.setRunObserver(shellAuditObserver([this] { return fullAccess_; }, [] { return std::string("/work"); }));

    registry_.executeTool("file_read", json{{"command", "not a shell command"}});
    fullAccess_ = false;
    registry_.executeTool("bash_execute", json{{"command", "ls"}});
    EXPECT_FALSE(fs::exists(log()));
    EXPECT_EQ(ran_, 1);

    fullAccess_ = true;
    registry_.executeTool("bash_execute", json{{"command", "ls -la"}});
    registry_.executeTool("bash_execute", json{{"command", "pwd"}});
    const std::vector<std::string> written = lines();
    ASSERT_EQ(written.size(), 2u);
    EXPECT_NE(written[0].find(" | ls -la | "), std::string::npos) << written[0];
    EXPECT_NE(written[1].find(" | pwd | "), std::string::npos) << written[1];
}

TEST_F(ShellAuditTest, ACommandThatCannotBeRecordedDoesNotRunAndSaysWhy) {
    // The home is a file, so the log's folder can't be made.
    const fs::path blocked = home_ / "not-a-folder";
    std::ofstream(blocked) << "x";
    testsupport::setEnv("GAIA_HOME", blocked.string());
    registry_.setRunObserver(shellAuditObserver([] { return true; }, [] { return std::string("/work"); }));

    ::testing::internal::CaptureStderr();
    const json result = registry_.executeTool("bash_execute", json{{"command", "rm -rf build"}});
    const std::string logged = ::testing::internal::GetCapturedStderr();

    EXPECT_EQ(ran_, 0);
    EXPECT_EQ(result.value("status", ""), "error") << result.dump();
    const std::string error = result.value("error", "");
    EXPECT_NE(error.find("file_audit.log"), std::string::npos) << error;
    EXPECT_NE(error.find("could not be written"), std::string::npos) << error;
    EXPECT_NE(error.find("GAIA_HOME"), std::string::npos) << error;
    EXPECT_NE(logged.find("file_audit.log"), std::string::npos) << logged;
}

}  // namespace
