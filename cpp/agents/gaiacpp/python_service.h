// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <gaia/mcp_client.h>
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
        if (!transport_.isConnected() && !transport_.connect())
            throw std::runtime_error("Cannot start GAIA tool service");
        json reply;
        try {
            reply = transport_.sendRequest(method, params);
        } catch (const MCPCancelledError&) {
            throw;
        } catch (const std::exception& e) {
            std::cerr << "[gaiacpp] GAIA's helper program gave no answer: " << e.what() << std::endl;
            throw ServiceUnansweredError("GAIA's helper program stopped or gave no answer, so this step has no result. "
                                         "If it happens again, restart GAIA.");
        }
        if (reply.contains("error")) throw std::runtime_error(reply.at("error").at("message").get<std::string>());
        return reply.at("result");
    }

    bool running() {
        std::lock_guard<std::mutex> lock(mutex_);
        return transport_.isConnected();
    }

    void clear() {
        std::lock_guard<std::mutex> lock(mutex_);
        transport_.disconnect();
    }

private:
    std::mutex mutex_;
    StdioTransport transport_;
};
}  // namespace gaia
