// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// A model server for helper tests: its reply is chosen from the request, so helpers
// arriving in any order each get their own script.

#pragma once

#include <atomic>
#include <chrono>
#include <functional>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include <httplib.h>

#include <gaia/types.h>

namespace testsupport::routed {

using gaia::json;

// A model server whose reply is chosen from the request, so helpers arriving in any order
// each get their own script.
class RoutedServer {
public:
    struct Reply {
        std::string body;
        int status = 200;
        int delayMs = 0;
    };
    using Responder = std::function<Reply(const json& request)>;

    explicit RoutedServer(Responder responder) : responder_(std::move(responder)) {
        server_.Get("/api/v1/health", [this](const httplib::Request&, httplib::Response& res) {
            std::lock_guard<std::mutex> lock(mu_);
            res.set_content(health_, "application/json");
        });
        server_.Get("/api/v1/models", [](const httplib::Request&, httplib::Response& res) {
            res.set_content(R"({"data":[{"id":"mock-model","labels":["tool-calling"]}]})", "application/json");
        });
        server_.Get(R"(/api/v1/models/(.*))", [](const httplib::Request&, httplib::Response& res) {
            res.set_content(R"({"id":"mock-model","labels":["tool-calling"]})", "application/json");
        });
        server_.Get("/props", [this](const httplib::Request&, httplib::Response& res) {
            std::lock_guard<std::mutex> lock(mu_);
            res.status = props_.empty() ? 404 : 200;
            res.set_content(props_.empty() ? "{}" : props_, "application/json");
        });
        auto chat = [this](const httplib::Request& req, httplib::Response& res) {
            const int now = ++inFlight_;
            int peak = peak_.load();
            while (now > peak && !peak_.compare_exchange_weak(peak, now)) {
            }
            json request = json::parse(req.body, nullptr, false);
            {
                std::lock_guard<std::mutex> lock(mu_);
                bodies_.push_back(request);
            }
            Reply reply = responder_(request);
            if (reply.delayMs > 0) std::this_thread::sleep_for(std::chrono::milliseconds(reply.delayMs));
            --inFlight_;
            res.status = reply.status;
            res.set_content(reply.body, "application/json");
        };
        server_.Post("/api/v1/chat/completions", chat);
        server_.Post("/v1/chat/completions", chat);
        port_ = server_.bind_to_any_port("127.0.0.1");
        thread_ = std::thread([this] { server_.listen_after_bind(); });
        while (!server_.is_running()) std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    ~RoutedServer() {
        server_.stop();
        if (thread_.joinable()) thread_.join();
    }

    std::string lemonadeUrl() const { return "http://127.0.0.1:" + std::to_string(port_) + "/api/v1"; }
    std::string llamaUrl() const { return "http://127.0.0.1:" + std::to_string(port_) + "/v1"; }
    void setHealth(const std::string& body) {
        std::lock_guard<std::mutex> lock(mu_);
        health_ = body;
    }
    void setProps(const std::string& body) {
        std::lock_guard<std::mutex> lock(mu_);
        props_ = body;
    }
    std::vector<json> bodies() const {
        std::lock_guard<std::mutex> lock(mu_);
        return bodies_;
    }
    int peakInFlight() const { return peak_.load(); }

private:
    Responder responder_;
    httplib::Server server_;
    std::thread thread_;
    int port_ = 0;
    mutable std::mutex mu_;
    std::string health_ = R"({"status":"ok","all_models_loaded":[{"model_name":"mock-model","recipe":"llamacpp",)"
                          R"("recipe_options":{"ctx_size":65536,"llamacpp_args":"--parallel 4 --kv-unified"}}]})";
    std::string props_;
    std::vector<json> bodies_;
    std::atomic<int> inFlight_{0};
    std::atomic<int> peak_{0};
};

inline std::string answer(const std::string& text, int promptTokens = 100, int completionTokens = 10) {
    json message = {{"role", "assistant"}, {"content", text}};
    return json{{"choices", json::array({{{"message", message}, {"finish_reason", "stop"}}})},
                {"usage",
                 {{"prompt_tokens", promptTokens},
                  {"completion_tokens", completionTokens},
                  {"total_tokens", promptTokens + completionTokens}}}}
        .dump();
}

inline std::string call(const std::string& name, const json& args) {
    json tc = {{"id", "call_" + name},
               {"type", "function"},
               {"function", {{"name", name}, {"arguments", args.dump()}}}};
    json message = {{"role", "assistant"}, {"content", nullptr}, {"tool_calls", json::array({tc})}};
    return json{{"choices", json::array({{{"message", message}, {"finish_reason", "tool_calls"}}})},
                {"usage", {{"prompt_tokens", 100}, {"completion_tokens", 10}, {"total_tokens", 110}}}}
        .dump();
}

// The request's messages as one string, to route on.
inline std::string text(const json& request) {
    return request.is_object() && request.contains("messages") ? request["messages"].dump() : std::string();
}

inline bool isHelper(const json& request) { return text(request).find("You are a helper working for") != std::string::npos; }

inline bool has(const std::string& haystack, const std::string& needle) { return haystack.find(needle) != std::string::npos; }

inline bool offers(const json& request, const std::string& tool) {
    if (!request.contains("tools")) return false;
    for (const auto& t : request["tools"]) {
        if (t["function"]["name"] == tool) return true;
    }
    return false;
}

}  // namespace testsupport::routed
