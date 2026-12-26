// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include "../agents/gaiacpp/cli_setup.h"
#include "../agents/gaiacpp/desktop_tools.h"
#include "gaia/approval_text.h"

#include <filesystem>
#include <fstream>

namespace gaia {

TEST(DesktopTools, EachAsksOnItsOwnUntilItsAlwaysIsKept) {
    ToolRegistry tools;
    int reads = 0, writes = 0, lists = 0, asked = 0;
    std::string clipboard = u8"café";
    registerDesktopTools(tools, {[&] { ++reads; return clipboard; },
                                 [&](const std::string& text) { ++writes; clipboard = text; },
                                 [&] { ++lists; return json::array({{{"title", "Report"}}}); }});
    for (const char* name : {"read_clipboard", "write_clipboard", "list_windows"}) {
        EXPECT_FALSE(needsPersonToApprove(name));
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
    tools.setAllowedToolsStore(std::make_shared<AllowedToolsStore>(""));
    for (int i = 0; i < 2; ++i) EXPECT_EQ(tools.executeTool("read_clipboard", json::object())["length"], 14);
    EXPECT_EQ(asked, 5) << "the second read is covered by the first one's always";
    EXPECT_EQ(tools.executeTool("list_windows", json::object())["count"], 1);
    EXPECT_EQ(asked, 6) << "reading the clipboard says nothing about the windows";
}

TEST(DesktopTools, AnAlwaysIsWordedAsTheAppSavedIt) {
    std::ifstream in(std::filesystem::path(GAIA_REPO_FIXTURES_DIR) / "gaiacpp_tools.json");
    ASSERT_TRUE(in);
    const auto words = json::parse(in).at("always_words");
    ToolRegistry tools;
    DesktopHost host;
    host.read = [] { return std::string(); };
    host.write = [](const std::string&) {};
    host.windows = [] { return json::array(); };
    host.notify = [](const std::string&, const std::string&, int) {};
    registerDesktopTools(tools, host);
    ASSERT_EQ(words.size(), tools.allTools().size());
    for (const auto& [name, info] : tools.allTools())
        EXPECT_EQ(grantLabel(grantKeyOf(info, json::object())), words.at(name).get<std::string>()) << name;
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

TEST(DesktopTools, NotificationsAskAndPassTextAsData) {
    ToolRegistry tools;
    int requests = 0, delivered = 0;
    DesktopHost host;
    host.notify = [&](const std::string& title, const std::string& body, int seconds) {
        EXPECT_EQ(title, "GAIA - Update");
        EXPECT_EQ(body, "Quote '$HOME' & <text>");
        EXPECT_EQ(seconds, delivered == 0 ? 5 : 10);
        ++delivered;
    };
    registerDesktopTools(tools, host);
    tools.setConfirmCallback([&](const std::string&, const json&) {
        return ++requests == 1 ? ToolConfirmResult::DENY : ToolConfirmResult::ALWAYS_ALLOW;
    });
    json args = {{"title", "Update"}, {"message", "Quote '$HOME' & <text>"}};
    auto declined = args;
    declined["title"] = "Decline";
    EXPECT_EQ(tools.executeTool("notify_desktop", declined)["status"], "denied");
    EXPECT_EQ(delivered, 0);
    EXPECT_EQ(tools.executeTool("notify_desktop", args)["status"], "success");
    args["timeout"] = 10;
    EXPECT_EQ(tools.executeTool("notify_desktop", args)["status"], "success");
    EXPECT_EQ(requests, 3);
    args["timeout"] = 61;
    EXPECT_EQ(tools.executeTool("notify_desktop", args)["status"], "error");
    args["timeout"] = 5;
    args["message"] = std::string("a\0b", 3);
    EXPECT_EQ(tools.executeTool("notify_desktop", args)["status"], "error");
    EXPECT_EQ(delivered, 2);
}

}  // namespace gaia
