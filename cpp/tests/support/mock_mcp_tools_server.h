// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// A Streamable HTTP MCP server on a free loopback port that lists whatever
// tools it is given and answers every call with "ran <tool>", counting calls.

#pragma once

#include <atomic>
#include <chrono>
#include <map>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

#include <httplib.h>
#include <nlohmann/json.hpp>

#include "wait_until.h"

namespace bench {

class MockMcpToolsServer {
public:
    /// Tools by name; none of them claims to be read-only, so each one asks.
    explicit MockMcpToolsServer(std::vector<std::string> toolNames)
        : names_(std::move(toolNames)), server_(std::make_unique<httplib::Server>()) {
        server_->Post("/mcp", [this](const httplib::Request& req, httplib::Response& res) { handle(req, res); });
        // One request per connection, so stop() never waits out a client's idle keep-alive.
        server_->set_keep_alive_max_count(1);
        port_ = server_->bind_to_any_port("127.0.0.1");
        if (port_ <= 0) throw std::runtime_error("MockMcpToolsServer: bind failed");
        thread_ = std::thread([this] { server_->listen_after_bind(); });
        EXPECT_TRUE(testsupport::waitListening(*server_));
    }

    ~MockMcpToolsServer() {
        server_->stop();
        if (thread_.joinable()) thread_.join();
    }

    /// Answer tools/list with exactly `tools`, right or wrong. Call before anything connects.
    void setToolList(nlohmann::json tools) { toolList_ = std::move(tools); }

    MockMcpToolsServer(const MockMcpToolsServer&) = delete;
    MockMcpToolsServer& operator=(const MockMcpToolsServer&) = delete;

    std::string url() const { return "http://127.0.0.1:" + std::to_string(port_) + "/mcp"; }

    /// The entry an MCP config file or connectMcpServer() takes, plus `extra` keys.
    nlohmann::json config(nlohmann::json extra = nlohmann::json::object()) const {
        nlohmann::json c = {{"type", "http"}, {"url", url()}};
        for (auto& [k, v] : extra.items()) c[k] = v;
        return c;
    }

    int calls(const std::string& tool) const {
        std::lock_guard<std::mutex> lk(mu_);
        const auto it = calls_.find(tool);
        return it == calls_.end() ? 0 : it->second;
    }

private:
    void handle(const httplib::Request& req, httplib::Response& res) {
        const nlohmann::json body = nlohmann::json::parse(req.body, nullptr, false);
        if (!body.is_object()) {
            res.status = 400;
            return;
        }
        if (!body.contains("id")) {  // notification
            res.status = 202;
            return;
        }
        const std::string method = body.value("method", "");
        nlohmann::json result;
        if (method == "initialize") {
            res.set_header("Mcp-Session-Id", "s1");
            result = {{"protocolVersion", "2025-06-18"},
                      {"capabilities", {{"tools", nlohmann::json::object()}}},
                      {"serverInfo", {{"name", "mock-tools"}, {"version", "1.0"}}}};
        } else if (method == "tools/list") {
            nlohmann::json tools = nlohmann::json::array();
            for (const auto& n : names_) {
                tools.push_back({{"name", n}, {"description", "Does " + n}, {"inputSchema", {{"type", "object"}}}});
            }
            result = {{"tools", toolList_.is_null() ? tools : toolList_}};
        } else if (method == "tools/call") {
            const std::string tool = body["params"].value("name", "");
            {
                std::lock_guard<std::mutex> lk(mu_);
                ++calls_[tool];
            }
            result = {{"content", nlohmann::json::array({{{"type", "text"}, {"text", "ran " + tool}}})}};
        } else {
            res.set_content(nlohmann::json{{"jsonrpc", "2.0"},
                                           {"id", body["id"]},
                                           {"error", {{"code", -32601}, {"message", "Method not found"}}}}
                                .dump(),
                            "application/json");
            return;
        }
        res.set_content(nlohmann::json{{"jsonrpc", "2.0"}, {"id", body["id"]}, {"result", result}}.dump(),
                        "application/json");
    }

    std::vector<std::string> names_;
    nlohmann::json toolList_;
    std::unique_ptr<httplib::Server> server_;
    std::thread thread_;
    int port_ = 0;
    mutable std::mutex mu_;
    std::map<std::string, int> calls_;
};

}  // namespace bench
