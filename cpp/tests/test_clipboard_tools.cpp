// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// read_clipboard and write_clipboard, against a clipboard of the test's own: no test
// here reads or replaces what the developer has copied.

#include <gtest/gtest.h>

#include <cstdlib>
#include <memory>
#include <stdexcept>
#include <string>

#include <gaia/clipboard_tools.h>
#include <gaia/egress.h>
#include <gaia/tool_registry.h>

using namespace gaia;

namespace {

struct FakeClipboard {
    std::shared_ptr<std::string> text = std::make_shared<std::string>();
    ClipboardBackend backend() const {
        auto held = text;
        return {[held] { return *held; }, [held](const std::string& t) { *held = t; }};
    }
};

ToolRegistry registryWith(const ClipboardBackend& backend, ToolConfirmResult answer, int* asked = nullptr) {
    ToolRegistry r;
    registerClipboardTools(r, backend);
    r.setConfirmCallback([answer, asked](const std::string&, const json&) {
        if (asked) ++*asked;
        return answer;
    });
    return r;
}

}  // namespace

TEST(ClipboardToolsTest, BothAskFirstAndAreOnDemand) {
    FakeClipboard clip;
    *clip.text = "the door code";
    int asked = 0;
    ToolRegistry r = registryWith(clip.backend(), ToolConfirmResult::DENY, &asked);
    for (const char* name : {"read_clipboard", "write_clipboard"}) {
        const ToolInfo* tool = r.findTool(name);
        ASSERT_NE(tool, nullptr) << name;
        EXPECT_EQ(tool->policy, ToolPolicy::CONFIRM) << name;
        EXPECT_FALSE(r.isListed(name)) << name;
    }
    const json read = r.executeTool("read_clipboard", json::object());
    EXPECT_EQ(read.value("status", ""), "denied");
    EXPECT_EQ(read.dump().find("door code"), std::string::npos) << "a refused read returns nothing copied";
    EXPECT_EQ(r.executeTool("write_clipboard", json{{"text", "new"}}).value("status", ""), "denied");
    EXPECT_EQ(asked, 2);
    EXPECT_EQ(*clip.text, "the door code") << "a refused write leaves the clipboard alone";
}

TEST(ClipboardToolsTest, WritesThenReadsTheSameText) {
    FakeClipboard clip;
    ToolRegistry r = registryWith(clip.backend(), ToolConfirmResult::ALLOW_ONCE);
    const std::string text = "Zo\xC3\xAB said: \"caf\xC3\xA9 at 5\"\nline two";
    const json wrote = r.executeTool("write_clipboard", json{{"text", text}});
    EXPECT_EQ(wrote.value("status", ""), "success") << wrote.dump();
    EXPECT_EQ(*clip.text, text);
    const json read = r.executeTool("read_clipboard", json::object());
    EXPECT_EQ(read.value("status", ""), "success");
    EXPECT_EQ(read.value("content", ""), text);
    EXPECT_EQ(read.value("length", 0), static_cast<int>(text.size()));
}

TEST(ClipboardToolsTest, AnEmptyClipboardIsAnAnswerNotAnError) {
    FakeClipboard clip;
    ToolRegistry r = registryWith(clip.backend(), ToolConfirmResult::ALLOW_ONCE);
    const json read = r.executeTool("read_clipboard", json::object());
    EXPECT_EQ(read.value("status", ""), "success");
    EXPECT_EQ(read.value("content", "x"), "");
    EXPECT_NE(read.value("message", "").find("no text"), std::string::npos);
}

TEST(ClipboardToolsTest, AHugeClipboardIsCutBetweenCharactersAndSaysSo) {
    FakeClipboard clip;
    // Two-byte characters, so a cut at an odd byte would split one.
    for (size_t i = 0; i < kClipboardReadMaxBytes; ++i) *clip.text += "\xC3\xA9";
    ToolRegistry r = registryWith(clip.backend(), ToolConfirmResult::ALLOW_ONCE);
    const json read = r.executeTool("read_clipboard", json::object());
    ASSERT_EQ(read.value("status", ""), "success");
    const std::string shown = read.value("content", "");
    EXPECT_LE(shown.size(), kClipboardReadMaxBytes);
    EXPECT_EQ(shown.size() % 2, 0u) << "cut inside a character";
    EXPECT_TRUE(read.value("truncated", false));
    EXPECT_NO_THROW(read.dump());
}

TEST(ClipboardToolsTest, RefusesAWriteItCannotMakeAndLeavesTheClipboardAlone) {
    FakeClipboard clip;
    *clip.text = "kept";
    ToolRegistry r = registryWith(clip.backend(), ToolConfirmResult::ALLOW_ONCE);
    EXPECT_EQ(r.executeTool("write_clipboard", json{{"text", ""}}).value("status", ""), "error");
    EXPECT_EQ(r.executeTool("write_clipboard", json::object()).value("status", ""), "error");
    const json big = r.executeTool("write_clipboard", json{{"text", std::string(kClipboardWriteMaxBytes + 1, 'a')}});
    EXPECT_EQ(big.value("status", ""), "error");
    EXPECT_NE(big.value("error", "").find("too long"), std::string::npos);
    EXPECT_EQ(*clip.text, "kept");
}

TEST(ClipboardToolsTest, AClipboardThatFailsIsReportedInWords) {
    ClipboardBackend broken{[]() -> std::string { throw std::runtime_error("The clipboard is in use by another program."); },
                            [](const std::string&) { throw std::runtime_error("The clipboard refused the text."); }};
    ToolRegistry r = registryWith(broken, ToolConfirmResult::ALLOW_ONCE);
    const json read = r.executeTool("read_clipboard", json::object());
    EXPECT_EQ(read.value("status", ""), "error");
    EXPECT_NE(read.value("error", "").find("in use"), std::string::npos);
    const json wrote = r.executeTool("write_clipboard", json{{"text", "x"}});
    EXPECT_EQ(wrote.value("status", ""), "error");
    EXPECT_NE(wrote.value("error", "").find("Nothing was copied"), std::string::npos);
}

// What was copied is private: once read, it must not ride out in a web request unasked.
TEST(ClipboardToolsTest, WhatWasReadCountsAsPrivateData) {
    EXPECT_EQ(egress::privateSource("read_clipboard"), "your clipboard");
}

// The PC's own clipboard, only when asked for: it replaces what the developer copied for a
// moment. Run with GAIA_TEST_REAL_CLIPBOARD=1; text already there is put back.
TEST(ClipboardToolsTest, TheRealClipboardRoundTripsText) {
    const char* wanted = std::getenv("GAIA_TEST_REAL_CLIPBOARD");
    if (!wanted || std::string(wanted) != "1") GTEST_SKIP() << "set GAIA_TEST_REAL_CLIPBOARD=1 to touch the real clipboard";
    const ClipboardBackend real = systemClipboard();
    const std::string before = real.read();
    const std::string text = "gaiacpp clipboard check: caf\xC3\xA9 \xE2\x9C\x93";
    real.write(text);
    EXPECT_EQ(real.read(), text);
    if (!before.empty()) {
        real.write(before);
        EXPECT_EQ(real.read(), before);
    }
}
