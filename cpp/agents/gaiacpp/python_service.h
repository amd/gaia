// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <gaia/mcp_client.h>
#include <memory>
#include <mutex>

namespace gaia {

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
        const auto reply = transport_.sendRequest(method, params);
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
