// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include "gaia/mcp_client.h"
#include "mcp_limits.h"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <memory>
#include <mutex>
#include <set>
#include <string>
#include <thread>
#include <vector>

namespace gaia::detail {

// Workers own only their transport. The agent collects results between turns.
struct McpConnection {
    std::string name;
    json config;
    std::vector<std::string> alwaysAllow;
    std::atomic<bool> stopped{false};
    std::unique_ptr<MCPClient> client;
    std::vector<MCPToolSchema> tools;
    std::string error;
    std::vector<MCPWarning> warnings;
    bool ready = false;
    bool paused = false;

    void discover() {
        try {
            client->setCancelCheck([this] { return stopped.load(); });
            if (!client->connect()) {
                error = client->lastError();
                return;
            }
            if (stopped) return;
            tools = client->listTools();
            warnings = client->toolWarnings();
        } catch (const std::exception& e) {
            error = e.what();
        }
    }
};

class McpStartup {
public:
    using Slot = std::unique_ptr<McpConnection>;
    std::vector<Slot> servers;

    ~McpStartup() {
        {
            std::lock_guard<std::mutex> lock(mu_);
            for (auto& s : servers) if (s) s->stopped = true;
        }
        for (auto& worker : workers_) worker.join();
    }

    void start(std::chrono::milliseconds wait) {
        const auto deadline = std::chrono::steady_clock::now() + wait;
        const auto count = (std::min)(servers.size(), size_t{8});
        workers_.reserve(count);
        for (size_t i = 0; i < count; ++i) {
            workers_.emplace_back([this] {
                for (;;) {
                    const size_t i = next_++;
                    if (i >= servers.size()) return;
                    auto& s = servers[i];
                    if (!s->stopped) s->discover();
                    Slot abandoned;
                    {
                        std::lock_guard<std::mutex> lock(mu_);
                        if (s->stopped) abandoned = std::move(s);
                        else s->ready = true;
                        ++finished_;
                    }
                    done_.notify_one();
                }
            });
        }
        std::unique_lock<std::mutex> lock(mu_);
        done_.wait_until(lock, deadline, [&] { return finished_ == servers.size(); });
    }

    // Only the transport knows its own timeout, including progress and pagination.
    // A required name can also depend on an earlier connector with a shared prefix.
    bool waitForRequired(std::vector<std::string>& prefixes, const std::set<std::string>& required = {},
                         bool all = false) {
        std::unique_lock<std::mutex> lock(mu_);
        bool matched = false;
        // Walk backwards: an optional connector listed later cannot take a required tool's name.
        for (auto it = servers.rbegin(); it != servers.rend(); ++it) {
            const auto& s = *it;
            if (!s || s->stopped) continue;
            const auto prefix = mcpPrefix(s->name);
            if (!all && !required.count(s->name) && !overlaps(prefix, prefixes)) continue;
            prefixes.push_back(prefix);
            matched = true;
            done_.wait(lock, [&] { return !s || s->ready; });
        }
        return matched;
    }

    std::vector<Slot> takeReady(std::vector<std::string>& pendingPrefixes) {
        std::lock_guard<std::mutex> lock(mu_);
        std::vector<Slot> ready;
        for (auto& s : servers) {
            if (!s || s->stopped) continue;
            const auto prefix = mcpPrefix(s->name);
            // "a"/"b_c" and "a_b"/"c" can name the same tool. Keep the configured order in that case.
            if (!s->ready || overlaps(prefix, pendingPrefixes)) pendingPrefixes.push_back(prefix);
            else ready.push_back(std::move(s));
        }
        return ready;
    }

    void pending(std::vector<std::string>& names) const {
        std::lock_guard<std::mutex> lock(mu_);
        for (const auto& s : servers) if (s && !s->stopped) names.push_back(s->name);
    }

    // A chat can go idle before it collects a slow local server.
    void pause(std::vector<std::string>& stopped) {
        std::lock_guard<std::mutex> lock(mu_);
        for (const auto& s : servers) {
            if (!s || !s->ready || !s->error.empty() || !s->config.contains("command") ||
                !s->client->isConnected()) continue;
            s->client->disconnect();
            s->paused = true;
            stopped.push_back(s->name);
        }
    }

    void cancel(const std::string& name) {
        Slot abandoned;
        std::lock_guard<std::mutex> lock(mu_);
        for (auto& s : servers) {
            if (!s || s->name != name) continue;
            s->stopped = true;
            if (s->ready) abandoned = std::move(s);
        }
    }

private:
    static bool overlaps(const std::string& prefix, const std::vector<std::string>& prefixes) {
        return std::any_of(prefixes.begin(), prefixes.end(), [&](const auto& other) {
            return prefix.rfind(other, 0) == 0 || other.rfind(prefix, 0) == 0;
        });
    }

    mutable std::mutex mu_;
    std::condition_variable done_;
    std::vector<std::thread> workers_;
    std::atomic<size_t> next_{0};
    size_t finished_ = 0;
};

} // namespace gaia::detail
