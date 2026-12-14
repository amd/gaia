// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// notify_desktop and list_windows, against a desktop of the test's own: no test here puts
// anything on the developer's screen unless asked to.

#include <gtest/gtest.h>

#include <cstdlib>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

#include <gaia/desktop_tools.h>
#include <gaia/egress.h>
#include <gaia/tool_registry.h>

using namespace gaia;

namespace {

struct Shown {
    std::string title, message;
    int seconds = 0;
};

struct FakeDesktop {
    std::shared_ptr<std::vector<Shown>> shown = std::make_shared<std::vector<Shown>>();
    std::vector<DesktopWindow> open;
    DesktopBackend backend() const {
        auto log = shown;
        auto windows = open;
        return {[log](const std::string& t, const std::string& m, int s) { log->push_back({t, m, s}); },
                [windows] { return windows; }};
    }
};

ToolRegistry registryWith(const DesktopBackend& backend, ToolConfirmResult answer, int* asked = nullptr) {
    ToolRegistry r;
    registerDesktopTools(r, backend);
    r.setConfirmCallback([answer, asked](const std::string&, const json&) {
        if (asked) ++*asked;
        return answer;
    });
    return r;
}

}  // namespace

TEST(DesktopToolsTest, BothAskFirstAndAreOnDemand) {
    FakeDesktop desk;
    desk.open = {{"Tax return 2026.xlsx - Excel", "EXCEL.EXE", 4120}};
    int asked = 0;
    ToolRegistry r = registryWith(desk.backend(), ToolConfirmResult::DENY, &asked);
    for (const char* name : {"notify_desktop", "list_windows"}) {
        const ToolInfo* tool = r.findTool(name);
        ASSERT_NE(tool, nullptr) << name;
        EXPECT_EQ(tool->policy, ToolPolicy::CONFIRM) << name;
        EXPECT_FALSE(r.isListed(name)) << name;
    }
    EXPECT_EQ(r.executeTool("notify_desktop", json{{"title", "Hi"}, {"message", "There"}}).value("status", ""),
              "denied");
    const json listed = r.executeTool("list_windows", json::object());
    EXPECT_EQ(listed.value("status", ""), "denied");
    EXPECT_EQ(listed.dump().find("Tax return"), std::string::npos) << "a refused list names no window";
    EXPECT_EQ(asked, 2);
    EXPECT_TRUE(desk.shown->empty());
}

TEST(DesktopToolsTest, ShowsANotificationForAsLongAsAskedWithinTheLimit) {
    FakeDesktop desk;
    ToolRegistry r = registryWith(desk.backend(), ToolConfirmResult::ALLOW_ONCE);
    const json ok = r.executeTool("notify_desktop", json{{"title", " Build done "}, {"message", "All tests pass."}});
    EXPECT_EQ(ok.value("status", ""), "success") << ok.dump();
    r.executeTool("notify_desktop", json{{"title", "a"}, {"message", "b"}, {"timeout", 999}});
    r.executeTool("notify_desktop", json{{"title", "a"}, {"message", "b"}, {"timeout", 0}});
    ASSERT_EQ(desk.shown->size(), 3u);
    EXPECT_EQ((*desk.shown)[0].title, "Build done");
    EXPECT_EQ((*desk.shown)[0].message, "All tests pass.");
    EXPECT_EQ((*desk.shown)[0].seconds, kNotifyDefaultSeconds);
    EXPECT_EQ((*desk.shown)[1].seconds, kNotifyMaxSeconds);
    EXPECT_EQ((*desk.shown)[2].seconds, 1);
}

TEST(DesktopToolsTest, RefusesANotificationItCannotShow) {
    FakeDesktop desk;
    ToolRegistry r = registryWith(desk.backend(), ToolConfirmResult::ALLOW_ONCE);
    EXPECT_EQ(r.executeTool("notify_desktop", json{{"title", "  "}, {"message", "x"}}).value("status", ""), "error");
    EXPECT_EQ(r.executeTool("notify_desktop", json{{"title", "x"}, {"message", ""}}).value("status", ""), "error");
    const json big = r.executeTool(
        "notify_desktop", json{{"title", "x"}, {"message", std::string(kNotifyMessageMaxBytes + 1, 'a')}});
    EXPECT_EQ(big.value("status", ""), "error");
    EXPECT_NE(big.value("error", "").find("too long"), std::string::npos);
    EXPECT_TRUE(desk.shown->empty());
}

TEST(DesktopToolsTest, ListsWindowsAndSaysWhenThereWereMore) {
    FakeDesktop desk;
    desk.open = {{"Inbox - Mail", "mail.exe", 10}, {"Untitled", "", 0}};
    ToolRegistry r = registryWith(desk.backend(), ToolConfirmResult::ALLOW_ONCE);
    json listed = r.executeTool("list_windows", json::object());
    ASSERT_EQ(listed.value("status", ""), "success") << listed.dump();
    EXPECT_EQ(listed.value("count", 0), 2);
    EXPECT_EQ(listed["windows"][0], (json{{"title", "Inbox - Mail"}, {"process", "mail.exe"}, {"pid", 10}}));
    EXPECT_EQ(listed["windows"][1], (json{{"title", "Untitled"}})) << "unknown program and pid are left out";
    EXPECT_FALSE(listed.contains("truncated"));

    desk.open.assign(kListWindowsMax + 5, DesktopWindow{"w", "p", 1});
    ToolRegistry many = registryWith(desk.backend(), ToolConfirmResult::ALLOW_ONCE);
    listed = many.executeTool("list_windows", json::object());
    EXPECT_EQ(listed["windows"].size(), kListWindowsMax);
    EXPECT_EQ(listed.value("count", 0), static_cast<int>(kListWindowsMax + 5));
    EXPECT_TRUE(listed.value("truncated", false));
}

TEST(DesktopToolsTest, ADesktopThatFailsIsReportedInWords) {
    DesktopBackend broken{
        [](const std::string&, const std::string&, int) { throw std::runtime_error("No notification program."); },
        []() -> std::vector<DesktopWindow> { throw std::runtime_error("No window list program."); }};
    ToolRegistry r = registryWith(broken, ToolConfirmResult::ALLOW_ONCE);
    const json n = r.executeTool("notify_desktop", json{{"title", "a"}, {"message", "b"}});
    EXPECT_EQ(n.value("status", ""), "error");
    EXPECT_EQ(n.value("error", ""), "No notification program.");
    const json w = r.executeTool("list_windows", json::object());
    EXPECT_EQ(w.value("status", ""), "error");
    EXPECT_EQ(w.value("error", ""), "No window list program.");
}

// Window titles name documents, mail and sites: once read, they must not ride out unasked.
TEST(DesktopToolsTest, WindowTitlesCountAsPrivateData) {
    EXPECT_EQ(egress::privateSource("list_windows"), "your open windows");
}

// The real desktop, only when asked for: it shows a balloon on the developer's screen.
TEST(DesktopToolsTest, TheRealDesktopListsWindowsAndShowsANotification) {
    const char* wanted = std::getenv("GAIA_TEST_REAL_DESKTOP");
    if (!wanted || std::string(wanted) != "1") GTEST_SKIP() << "set GAIA_TEST_REAL_DESKTOP=1 to use the real desktop";
    const DesktopBackend real = systemDesktop();
    const std::vector<DesktopWindow> open = real.windows();
    EXPECT_FALSE(open.empty());
    for (const auto& w : open) EXPECT_FALSE(w.title.empty());
    EXPECT_NO_THROW(real.notify("gaiacpp test", "A test notification; \"quotes\" & $signs stay as text.", 2));
}
