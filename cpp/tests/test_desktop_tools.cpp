// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include "../agents/gaiacpp/cli_setup.h"
#include "../agents/gaiacpp/desktop_tools.h"

namespace gaia {

TEST(DesktopTools, ReadAndWriteRequireSeparateApprovalsEvenWithPreApproval) {
    ToolRegistry tools;
    int reads = 0, writes = 0, lists = 0, asked = 0;
    std::string clipboard = u8"café";
    registerDesktopTools(tools, {[&] { ++reads; return clipboard; },
                                 [&](const std::string& text) { ++writes; clipboard = text; },
                                 [&] { ++lists; return json::array({{{"title", "Report"}}}); }});
    for (const char* name : {"read_clipboard", "write_clipboard", "list_windows"}) {
        EXPECT_TRUE(needsPersonToApprove(name));
        tools.preApprove(name);
        EXPECT_EQ(tools.executeTool(name, {{"text", "ignored"}})["status"], "error");
    }
    EXPECT_EQ(reads + writes + lists, 0);
    tools.setConfirmCallback([&](const std::string&, const json&) {
        ++asked;
        return ToolConfirmResult::ALWAYS_ALLOW;
    });
    auto read = tools.executeTool("read_clipboard", json::object());
    EXPECT_EQ(read["length"], 4);
    EXPECT_EQ(read["content"], clipboard);
    EXPECT_EQ(tools.executeTool("list_windows", json::object())["count"], 1);
    EXPECT_EQ(tools.executeTool("write_clipboard", {{"text", "$HOME\n'quoted'"}})["status"], "success");
    EXPECT_EQ(tools.executeTool("read_clipboard", json::object())["content"], "$HOME\n'quoted'");
    EXPECT_EQ(asked, 4);
    EXPECT_EQ(reads, 2);
    EXPECT_EQ(lists, 1);
    EXPECT_EQ(writes, 1);
}

TEST(DesktopTools, UnsupportedOperationsAreAbsentAndInvalidTextCannotReplaceClipboard) {
    ToolRegistry tools;
    int writes = 0;
    registerDesktopTools(tools, {{}, [&](const std::string&) { ++writes; }, {}});
    EXPECT_FALSE(tools.hasTool("list_windows"));
    EXPECT_FALSE(tools.hasTool("read_clipboard"));
    tools.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    for (auto text : {std::string("a\0b", 3), std::string(65537, 'a')}) {
        EXPECT_EQ(tools.executeTool("write_clipboard", {{"text", text}})["status"], "error");
    }
    EXPECT_EQ(writes, 0);
}

}  // namespace gaia
