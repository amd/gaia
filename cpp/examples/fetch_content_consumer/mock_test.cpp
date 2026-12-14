// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Testing an agent without a model: the installed mock LLM server answers with a
// tool call, then a final answer. Exits 0 when the agent ran the tool and
// returned the answer.

#include <gaia/agent.h>
#include <gaia/testing/mock_llm_server.h>

#include <iostream>
#include <string>

class ProbeAgent : public gaia::Agent {
public:
    explicit ProbeAgent(const gaia::AgentConfig& cfg) : Agent(cfg) { init(); }
    bool toolRan = false;

protected:
    std::string getSystemPrompt() const override { return "Test agent."; }
    void registerTools() override {
        toolRegistry().registerTool(
            "mark", "Record that the tool ran.",
            [this](const gaia::json&) -> gaia::json {
                toolRan = true;
                return {{"status", "ok"}};
            },
            {});
    }
};

int main() {
    gaia::testing::MockLlmServer mock;
    mock.pushResponse(gaia::testing::chatToolCall("c1", "mark", "{}"));
    mock.pushResponse(gaia::testing::chatAnswer("done"));

    gaia::AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "Gemma-4-E4B-it-GGUF";  // a model that calls tools natively
    cfg.silentMode = true;
    cfg.streaming = false;
    ProbeAgent agent(cfg);
    const gaia::json result = agent.processQuery("go");

    if (!agent.toolRan || result.value("result", "") != "done" || mock.requestCount() != 2) {
        std::cerr << "mock_test FAILED: " << result.dump() << "\n";
        return 1;
    }
    std::cout << "mock_test passed\n";
    return 0;
}
