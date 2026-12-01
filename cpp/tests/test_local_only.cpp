// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>
#include <httplib.h>

#include <atomic>
#include <chrono>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <string>
#include <thread>

#include <nlohmann/json.hpp>

#include "gaia/local_only.h"
#include "gaia/media_tools.h"
#include "gaia/tool_registry.h"
#include "gaia/web_tools.h"
#include "support/unique_temp.h"

using namespace gaia;
using json = nlohmann::json;
namespace fs = std::filesystem;

namespace {

struct ScopedEnv {
    std::string name, prev;
    bool had = false;
    ScopedEnv(const std::string& n, const std::string& value) : name(n) {
        if (const char* v = std::getenv(n.c_str())) {
            had = true;
            prev = v;
        }
        set(value.c_str());
    }
    ~ScopedEnv() { had ? set(prev.c_str()) : unset(); }
    void set(const char* v) {
#ifdef _WIN32
        _putenv_s(name.c_str(), v);
#else
        setenv(name.c_str(), v, 1);
#endif
    }
    void unset() {
#ifdef _WIN32
        _putenv_s(name.c_str(), "");
#else
        unsetenv(name.c_str());
#endif
    }
};

fs::path tempDir() {
    const fs::path d = fs::temp_directory_path() / testsupport::perProcess("gaia-local-only");
    fs::create_directories(d);
    return d;
}

void writeFile(const fs::path& p, const std::string& bytes) {
    std::ofstream out(p, std::ios::binary | std::ios::trunc);
    out << bytes;
}

}  // namespace

// The same cases gaia.llm.local_only and the TUI's reader must pass, so all three read one file alike.
TEST(LocalOnlyTest, ReadsEverySharedPolicyCaseLikePythonAndGo) {
    std::ifstream in(fs::path(GAIA_REPO_FIXTURES_DIR) / "local_only_policy_cases.json", std::ios::binary);
    ASSERT_TRUE(in) << "missing tests/fixtures/local_only_policy_cases.json";
    const json cases = json::parse(in)["cases"];
    ASSERT_GT(cases.size(), 40u);
    const fs::path file = tempDir() / "policy.json";
    for (const auto& c : cases) {
        const std::string name = c["name"].get<std::string>();
        fs::remove(file);
        if (c.contains("build")) {
            const json& b = c["build"];
            std::string bytes = MediaTools::base64Decode(b["prefix"].get<std::string>());
            const std::string repeat = MediaTools::base64Decode(b["repeat"].get<std::string>());
            for (int i = 0; i < b["times"].get<int>(); ++i) bytes += repeat;
            bytes += MediaTools::base64Decode(b["suffix"].get<std::string>());
            writeFile(file, bytes);
        } else if (!c["content"].is_null()) {
            writeFile(file, MediaTools::base64Decode(c["content"].get<std::string>()));
        } else if (name == "empty file") {
            writeFile(file, "");
        }
        EXPECT_EQ(localOnlyAt(file.u8string()), c["local_only"].get<bool>()) << name;
    }
    fs::remove(file);
}

TEST(LocalOnlyTest, PolicyFollowsGaiaHome) {
    const fs::path home = tempDir() / "home";
    fs::create_directories(home);
    ScopedEnv noOverride("GAIA_POLICY_FILE", "");
    ScopedEnv gaiaHome("GAIA_HOME", home.u8string());
    EXPECT_EQ(networkPolicyPath(), (home / "policy.json").u8string());
    fs::remove(home / "policy.json");
    EXPECT_FALSE(localOnly());
    writeFile(home / "policy.json", R"({"network_policy": "local_ai_only"})");
    EXPECT_TRUE(localOnly());
    fs::remove(home / "policy.json");
}

// Settings > Privacy > Local only promises no web search; Full-featured refuses it before any request.
TEST(LocalOnlyTest, WebSearchIsRefusedWhileLocalOnlyIsOnAndRunsWhenItIsOff) {
    httplib::Server srv;
    std::atomic<int> hits{0};
    srv.Post("/html/", [&](const httplib::Request&, httplib::Response& res) {
        ++hits;
        res.set_content(R"(<html><body><div class="result">
            <a class="result__a" href="https://example.org/fuji">Mount Fuji</a>
            <a class="result__snippet">3,776 m</a></div></body></html>)",
                        "text/html");
    });
    const int port = srv.bind_to_any_port("127.0.0.1");
    ASSERT_GT(port, 0);
    std::thread runner([&] { srv.listen_after_bind(); });
    struct StopServer {
        httplib::Server& s;
        std::thread& t;
        ~StopServer() {
            s.stop();
            if (t.joinable()) t.join();
        }
    } stop{srv, runner};

    const fs::path policy = tempDir() / "web-policy.json";
    ScopedEnv policyFile("GAIA_POLICY_FILE", policy.u8string());
    ScopedEnv searchUrl("GAIA_WEB_SEARCH_URL", "http://127.0.0.1:" + std::to_string(port) + "/html/");
    ScopedEnv allowPrivate("GAIA_WEB_FETCH_ALLOW_PRIVATE", "1");
    ToolRegistry registry;
    registry.registerTool(WebTools::webSearch());

    writeFile(policy, R"({"network_policy": "local_ai_only"})");
    json r = registry.executeTool("web_search", json{{"query", "height of Mount Fuji"}});
    EXPECT_EQ(r.value("status", ""), "error") << r.dump();
    EXPECT_EQ(r.value("error", ""), kLocalOnlyWebSearchRefusal) << r.dump();
    EXPECT_FALSE(r.value("executed", true)) << r.dump();
    EXPECT_EQ(hits.load(), 0) << "Local only must refuse before any request leaves the PC";

    writeFile(policy, R"({"network_policy": "cloud_allowed"})");
    r = registry.executeTool("web_search", json{{"query", "height of Mount Fuji"}});
    EXPECT_EQ(r.value("status", ""), "success") << r.dump();
    EXPECT_EQ(hits.load(), 1);
    fs::remove(policy);
}
