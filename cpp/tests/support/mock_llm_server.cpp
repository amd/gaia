// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// gaia::testing::MockLlmServer forwards to the mock server gaia_core's own tests
// run against, compiled here as gaia::testing::detail rather than bench::.

#include <gaia/testing/mock_llm_server.h>

#include <nlohmann/json.hpp>

#define GAIA_MOCK_LLM_SERVER_NAMESPACE gaia::testing::detail
#include "mock_llm_server.h"

namespace gaia {
namespace testing {

struct MockLlmServer::Impl {
    explicit Impl(bool reportModelLoaded) : server(reportModelLoaded) {}
    detail::MockLlmServer server;
};

MockLlmServer::MockLlmServer(bool reportModelLoaded)
    : impl_(std::make_unique<Impl>(reportModelLoaded)) {}
MockLlmServer::~MockLlmServer() = default;

int MockLlmServer::port() const { return impl_->server.port(); }
std::string MockLlmServer::baseUrl() const { return impl_->server.baseUrl(); }

void MockLlmServer::pushResponse(const std::string& body, int status) {
    impl_->server.pushResponse(body, status);
}
void MockLlmServer::pushResponses(const std::string& body, int n) {
    impl_->server.pushResponses(body, n);
}
void MockLlmServer::clearQueue() { impl_->server.clearQueue(); }

void MockLlmServer::setHealth(const std::string& body) { impl_->server.setHealth(body); }
void MockLlmServer::setModelsList(const std::string& body) { impl_->server.setModelsList(body); }
void MockLlmServer::setLoadStatus(int status) { impl_->server.setLoadStatus(status); }

int MockLlmServer::requestCount() const { return impl_->server.requestCount(); }
int MockLlmServer::loadRequestCount() const { return impl_->server.loadRequestCount(); }
std::vector<std::string> MockLlmServer::receivedBodies() const { return impl_->server.receivedBodies(); }
std::vector<std::string> MockLlmServer::receivedAuthorization() const {
    return impl_->server.receivedAuthorization();
}

std::string MockLlmServer::defaultAnswer() { return detail::kDefaultAnswer; }

std::string chatAnswer(const std::string& text) {
    using nlohmann::json;
    return json{{"choices", json::array({{{"message", {{"role", "assistant"}, {"content", text}}}}})}}.dump();
}

std::string chatToolCall(const std::string& id, const std::string& name,
                         const std::string& argumentsJson) {
    using nlohmann::json;
    json call = {{"id", id}, {"type", "function"}, {"function", {{"name", name}, {"arguments", argumentsJson}}}};
    json message = {{"role", "assistant"}, {"content", nullptr}, {"tool_calls", json::array({call})}};
    return json{{"choices", json::array({{{"message", message}}})}}.dump();
}

}  // namespace testing
}  // namespace gaia
