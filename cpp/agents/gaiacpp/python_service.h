// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include "../../src/mcp_limits.h"
#include <gaia/mcp_client.h>
#include <gaia/secrets.h>
#include <iostream>
#include <memory>
#include <mutex>

namespace gaia {

// The service was sent a request and gave no answer, so what it asked for may have been done.
class ServiceUnansweredError : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

// A private tool service, launched only when needed. The module and executable
// come from the host. Data from the model travels on the JSON-RPC pipe.
class PythonService {
public:
    PythonService(const std::string& python, const std::string& module, int timeout = 60,
                  std::function<bool()> cancelled = {})
        : transport_(python, std::vector<std::string>{"-I", "-B", "-m", module},
                     std::map<std::string, std::string>{{"GAIA_NO_DOTENV", "1"}}, timeout) {
        transport_.setCancelCheck(std::move(cancelled));
    }

    json request(const std::string& method, const json& params) {
        std::lock_guard<std::mutex> lock(mutex_);
        if (!transport_.isConnected()) {
            // A helper may have exited between calls. Reap it before reconnecting.
            transport_.disconnect();
            start();
        }
        json reply;
        try {
            reply = transport_.sendRequest(method, params);
        } catch (const MCPCancelledError&) {
            throw;
        } catch (const detail::StdioTimeout& e) {
            const auto seconds = std::chrono::duration_cast<std::chrono::seconds>(e.limit).count();
            const auto duration = seconds % 60 == 0
                ? std::to_string(seconds / 60) + (seconds == 60 ? " minute" : " minutes")
                : std::to_string(seconds) + (seconds == 1 ? " second" : " seconds");
            unanswered(e, "GAIA's helper timed out after " + duration + ".", "If it failed, try a smaller step.");
        } catch (const std::exception& e) {
            unanswered(e, "GAIA's helper program stopped or gave no usable reply.", "If it happens again, restart GAIA.");
        }
        // Keep an explicit rejection from the helper intact. A malformed reply
        // tells us nothing about whether the operation completed.
        try {
            if (reply.contains("error")) throw std::runtime_error(reply.at("error").at("message").get<std::string>());
            return reply.at("result");
        } catch (const json::exception& e) {
            unanswered(e, "GAIA couldn't read its helper's reply.", "If it happens again, restart GAIA.");
        }
    }

    bool running() {
        std::lock_guard<std::mutex> lock(mutex_);
        return transport_.isConnected();
    }

    void clear(std::chrono::milliseconds grace = {}) {
        std::lock_guard<std::mutex> lock(mutex_);
        if (grace.count() > 0) transport_.disconnectAfterEof(grace);
        else transport_.disconnect();
    }

private:
    void start() {
        try {
            if (transport_.connect()) return;
        } catch (const std::runtime_error& e) {
            // A missing interpreter on PATH may throw before the process starts.
            std::cerr << "[gaiacpp] Cannot launch helper: " << redactCredentials(e.what()) << std::endl;
        }
        throw std::runtime_error("GAIA couldn't start its helper program, so this step did not run. "
                                 "Restart GAIA and try again.");
    }

    [[noreturn]] void unanswered(const std::exception& error, const std::string& cause, const std::string& advice) {
        // A broken reply can leave a live process with unread output. Never replay the request.
        transport_.disconnect();
        std::cerr << "[gaiacpp] GAIA's helper program gave no answer: " << redactCredentials(error.what()) << std::endl;
        throw ServiceUnansweredError(cause + " This step may already have succeeded. Check what happened before "
                                             "repeating it. " + advice);
    }

    std::mutex mutex_;
    StdioTransport transport_;
};
}  // namespace gaia
