// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <cstdlib>
#include <map>

#include "../agents/gaiacpp/desktop_tools.h"

using namespace gaia;

namespace {
std::map<std::string, ToolInfo> byName() {
    std::map<std::string, ToolInfo> tools;
    for (ToolInfo& tool : desktopTools()) tools.emplace(tool.name, std::move(tool));
    return tools;
}
}  // namespace

#ifdef _WIN32
TEST(DesktopTools, NoneAreOfferedWhereTheyAreNotBuilt) { EXPECT_TRUE(desktopTools().empty()); }
#else
TEST(DesktopTools, TheFourToolsCarryThePythonNamesAndAskWhereTheClipboardIsTouched) {
    const auto tools = byName();
    ASSERT_EQ(tools.size(), 4u);
    EXPECT_EQ(tools.at("read_clipboard").policy, ToolPolicy::CONFIRM) << "what was last copied may be a password";
    EXPECT_EQ(tools.at("write_clipboard").policy, ToolPolicy::CONFIRM);
    EXPECT_EQ(tools.at("notify_desktop").policy, ToolPolicy::CONFIRM) << "its text appears as the system's own";
    EXPECT_EQ(tools.at("list_windows").policy, ToolPolicy::ALLOW);
}

TEST(DesktopTools, ABadCallSaysWhatIsNeeded) {
    const auto tools = byName();
    EXPECT_NE(tools.at("write_clipboard").callback(json::object()).value("error", "").find("needs text"), std::string::npos);
    EXPECT_NE(tools.at("write_clipboard").callback({{"text", 5}}).value("error", "").find("needs text"), std::string::npos);
    EXPECT_NE(tools.at("notify_desktop").callback({{"title", "x"}}).value("error", "").find("needs message"),
              std::string::npos);
    EXPECT_NE(tools.at("notify_desktop").callback({{"message", "x"}}).value("error", "").find("needs title"),
              std::string::npos);
}

// Touches the real clipboard, so it runs only when asked: GAIA_TEST_DESKTOP=1. What was on the
// clipboard is put back.
TEST(DesktopToolsLive, TextGoesToTheClipboardAndComesBackAsWritten) {
    const char* on = std::getenv("GAIA_TEST_DESKTOP");
    if (!on || std::string(on) != "1") GTEST_SKIP() << "set GAIA_TEST_DESKTOP=1 to use this desktop's clipboard";
    const auto tools = byName();
    const json before = tools.at("read_clipboard").callback(json::object());
    ASSERT_EQ(before.value("status", ""), "success") << before.dump();

    // Quotes, a dollar sign, a backslash, a newline and two-byte letters: nothing a shell may touch.
    const std::string text = "it's \"quoted\" $HOME `id` \\n back\\slash\nsecond line caf\xC3\xA9 \xC3\xBC";
    const json wrote = tools.at("write_clipboard").callback({{"text", text}});
    ASSERT_EQ(wrote.value("status", ""), "success") << wrote.dump();
    EXPECT_NE(wrote.value("message", "").find("Copied 57 characters"), std::string::npos) << wrote.dump();
    const json read = tools.at("read_clipboard").callback(json::object());
    EXPECT_EQ(read.value("content", ""), text);
    EXPECT_EQ(read.value("length", 0), 57);

    tools.at("write_clipboard").callback({{"text", before.value("content", "")}});
    EXPECT_EQ(tools.at("read_clipboard").callback(json::object()).value("content", ""), before.value("content", ""));
}
#endif
