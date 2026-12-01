// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <atomic>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <mutex>
#include <string>
#include <vector>

#ifdef _WIN32
#include <process.h>
#define gaia_getpid _getpid
#else
#include <unistd.h>
#define gaia_getpid getpid
#endif

#include <httplib.h>
#include <thread>

#include <gaia/browser_pane.h>
#include "../agents/gaiacpp/gaia_agent.h"

namespace fs = std::filesystem;

namespace {

struct EnvGuard {
    std::string name;
    bool hadOld = false;
    std::string oldVal;

    EnvGuard(std::string n, const std::string& val) : name(std::move(n)) {
        if (const char* cur = std::getenv(name.c_str())) {
            hadOld = true;
            oldVal = cur;
        }
#ifdef _WIN32
        _putenv_s(name.c_str(), val.c_str());
#else
        setenv(name.c_str(), val.c_str(), 1);
#endif
    }
    ~EnvGuard() {
#ifdef _WIN32
        _putenv_s(name.c_str(), hadOld ? oldVal.c_str() : "");
#else
        if (hadOld) setenv(name.c_str(), oldVal.c_str(), 1);
        else unsetenv(name.c_str());
#endif
    }
};

} // namespace

TEST(BrowserPaneHelpersTest, NormalizesUrlsAndRejectsUnsafeSchemes) {
    EXPECT_EQ(gaia::normalizeBrowserUrl("localhost:5173"), "http://localhost:5173");
    EXPECT_EQ(gaia::normalizeBrowserUrl("127.0.0.1:8080/app"), "http://127.0.0.1:8080/app");
    EXPECT_EQ(gaia::normalizeBrowserUrl("example.com/docs"), "https://example.com/docs");
    EXPECT_EQ(gaia::normalizeBrowserUrl("https://example.com:443/a"), "https://example.com:443/a");

    EXPECT_EQ(gaia::browserOriginOf("https://Example.COM:443/path?x=1"), "https://example.com");
    EXPECT_EQ(gaia::browserOriginOf("http://localhost:80/test"), "http://localhost");
    EXPECT_EQ(gaia::browserOriginOf("http://localhost:5173/test"), "http://localhost:5173");

    EXPECT_TRUE(gaia::isLoopbackBrowserUrl("http://localhost:5173/"));
    EXPECT_TRUE(gaia::isLoopbackBrowserUrl("http://127.0.0.1:3000"));
    EXPECT_FALSE(gaia::isLoopbackBrowserUrl("https://example.com"));

    EXPECT_THROW(gaia::normalizeBrowserUrl(""), std::invalid_argument);
    EXPECT_THROW(gaia::normalizeBrowserUrl("file:///etc/passwd"), std::invalid_argument);
    EXPECT_THROW(gaia::normalizeBrowserUrl("javascript:alert(1)"), std::invalid_argument);
}

TEST(BrowserPaneCommandTest, SplitBrowserCommandParsesAndIgnoresCode) {
    auto s1 = gaia::GaiaAgent::splitBrowserCommand("/gaia-browser");
    ASSERT_TRUE(s1.has_value());
    EXPECT_EQ(s1->first, "");
    EXPECT_EQ(s1->second, "");

    auto s2 = gaia::GaiaAgent::splitBrowserCommand("/gaia-browser open localhost:5173");
    ASSERT_TRUE(s2.has_value());
    EXPECT_EQ(s2->second, "open localhost:5173");

    auto s3 = gaia::GaiaAgent::splitBrowserCommand("[Working folder: /tmp]\ncheck this with /GAIA-BROWSER!");
    ASSERT_TRUE(s3.has_value());
    EXPECT_EQ(s3->first, "[Working folder: /tmp]");
    EXPECT_EQ(s3->second, "check this with");

    EXPECT_FALSE(gaia::GaiaAgent::splitBrowserCommand("run `/gaia-browser` in code").has_value());
    EXPECT_FALSE(gaia::GaiaAgent::splitBrowserCommand("plain message about browser").has_value());
}

TEST(BrowserPaneBridgeTest, DrivesMockBridgeOverLoopbackHttp) {
    const std::string token = "test-bridge-token-123";
    std::mutex reqMu;
    std::vector<std::pair<std::string, gaia::json>> calls;

    httplib::Server server;
    auto checkAuth = [&](const httplib::Request& req) {
        return req.get_header_value("Authorization") == "Bearer " + token;
    };

    auto registerOp = [&](const std::string& op, std::function<gaia::json(const gaia::json&)> fn) {
        server.Post("/v1/" + op, [&, op, fn](const httplib::Request& req, httplib::Response& res) {
            if (!checkAuth(req)) {
                res.status = 401;
                res.set_content(R"({"error":{"code":"unauthorized","message":"bad token"}})", "application/json");
                return;
            }
            gaia::json body = gaia::json::parse(req.body);
            {
                std::lock_guard<std::mutex> lock(reqMu);
                calls.emplace_back(op, body);
            }
            res.status = 200;
            res.set_content(fn(body).dump(), "application/json");
        });
    };

    registerOp("tabs", [](const gaia::json& b) -> gaia::json {
        const std::string op = b.value("op", "");
        if (op == "show" || op == "list" || op == "open" || op == "select") {
            return {
                {"activeTabId", "tab-1"},
                {"tabs", gaia::json::array({
                    {{"id", "tab-1"}, {"url", nullptr}, {"title", ""}, {"active", true}, {"openedBy", b["sessionId"]}, {"control", "shared"}},
                })},
            };
        }
        return {{"activeTabId", nullptr}, {"tabs", gaia::json::array()}};
    });
    registerOp("navigate", [](const gaia::json& b) -> gaia::json {
        return {{"tabId", "tab-1"}, {"url", b.value("to", "")}, {"title", "Example"}};
    });
    registerOp("evaluate", [](const gaia::json& b) -> gaia::json {
        if (b.value("frames", "") == "main") {
            return {{"tabId", "tab-1"}, {"url", "https://example.com"},
                    {"frames", gaia::json::array({
                        {{"frameId", nullptr}, {"url", "https://example.com"}, {"ok", true},
                         {"value", {{"url", "https://example.com"}, {"title", "Example"}, {"matches", gaia::json::array({"Example Domain"})}}}}
                    })}};
        }
        return {{"tabId", "tab-1"}, {"url", "https://example.com"},
                {"frames", gaia::json::array({
                    {{"frameId", nullptr}, {"url", "https://example.com"}, {"ok", true},
                     {"value", {
                         {"url", "https://example.com"},
                         {"title", "Example Domain"},
                         {"elements", gaia::json::array({{{"ref", "g1e1"}, {"role", "link"}, {"name", "More information"}}})},
                         {"truncated", false},
                         {"text", "Example Domain body text"},
                         {"text_truncated", false},
                     }}}
                })}};
    });
    registerOp("act", [](const gaia::json&) -> gaia::json {
        return {{"ok", true}, {"url", "https://example.com"}};
    });
    registerOp("origin", [](const gaia::json&) -> gaia::json {
        return {{"tabId", "tab-1"}, {"url", "https://example.com"}, {"origin", "https://example.com"}, {"hasCookies", false}, {"frameOrigins", gaia::json::array()}};
    });
    registerOp("dialog", [](const gaia::json&) -> gaia::json {
        return {{"released", true}};
    });

    const int port = server.bind_to_any_port("127.0.0.1");
    ASSERT_GT(port, 0);
    std::thread serverThread([&] { server.listen_after_bind(); });
    struct StopGuard {
        httplib::Server& srv;
        std::thread& t;
        ~StopGuard() {
            srv.stop();
            if (t.joinable()) t.join();
        }
    } stopGuard{server, serverThread};

    const fs::path discFile = fs::temp_directory_path() / ("gaia-bp-test-" + std::to_string(gaia_getpid()) + ".json");
    {
        std::ofstream out(discFile);
        out << gaia::json({{"port", port}, {"token", token}, {"pid", static_cast<int64_t>(gaia_getpid())}, {"protocol", 1}}).dump();
    }
    EnvGuard guard("GAIA_BROWSER_PANE_DISCOVERY", discFile.u8string());

    auto internetOff = std::make_shared<std::atomic<bool>>(false);
    auto session = std::make_shared<gaia::BrowserPaneSession>("chat-test-1", internetOff);

    gaia::ToolRegistry reg;
    int confirmCalls = 0;
    reg.setConfirmCallback([&](const std::string&, const gaia::json&) {
        ++confirmCalls;
        return gaia::ToolConfirmResult::ALLOW_ONCE;
    });
    gaia::BrowserPaneSession::registerTools(reg, session);

    // Empty url reveals pane without confirmation card.
    auto showRes = reg.executeTool("browser_open", gaia::json::object());
    EXPECT_EQ(showRes.value("status", ""), "ok");
    EXPECT_TRUE(showRes.value("pane_visible", false));
    EXPECT_EQ(confirmCalls, 0);

    // Non-empty url asks confirmation once and returns fenced snapshot.
    auto openRes = reg.executeTool("browser_open", {{"url", "https://example.com"}});
    EXPECT_EQ(openRes.value("status", ""), "ok");
    EXPECT_EQ(confirmCalls, 1);
    EXPECT_NE(openRes.value("snapshot", "").find("UNTRUSTED PAGE CONTENT"), std::string::npos);
    EXPECT_NE(openRes.value("snapshot", "").find("[g1e1] link \"More information\""), std::string::npos);

    // Click and find work through the bridge.
    auto clickRes = reg.executeTool("browser_click", {{"ref", "g1e1"}});
    EXPECT_EQ(clickRes.value("status", ""), "ok");
    EXPECT_EQ(confirmCalls, 2);

    auto findRes = reg.executeTool("browser_find", {{"text", "Example"}});
    EXPECT_EQ(findRes.value("status", ""), "ok");
    EXPECT_NE(findRes.value("result", "").find("Example Domain"), std::string::npos);

    // Internet off blocks public URLs while permitting localhost.
    internetOff->store(true);
    auto blockedRes = reg.executeTool("browser_open", {{"url", "https://example.com"}});
    EXPECT_EQ(blockedRes.value("status", ""), "error");
    auto localRes = reg.executeTool("browser_open", {{"url", "http://localhost:5173"}});
    EXPECT_EQ(localRes.value("status", ""), "ok");

    session->releaseDialogsIfTouched();
    std::error_code ec;
    fs::remove(discFile, ec);
}
