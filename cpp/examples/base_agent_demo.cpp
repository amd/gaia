// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Base Agent Demo — what a custom agent gets from gaia::Agent with no extra code:
// a conversation saved turn by turn, a model switch that keeps it, a tool that
// asks the user, a tool allow-list, and a cancel with its own last word.
//
// Needs a running model server. Each step prints PASS or FAIL, so this is also a
// quick live check of a build.
//
// Usage:
//   ./base_agent_demo <model> [second-model]
//
//   ./base_agent_demo Gemma-4-E4B-it-GGUF Qwen3.5-4B-GGUF
//   ./base_agent_demo fireworks.accounts/fireworks/routers/glm-5p3-fast
//
// GAIA_BASE_URL picks the server (default: LEMONADE_BASE_URL, then localhost:13305).

#include <filesystem>
#include <functional>
#include <iostream>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

#include <gaia/agent.h>
#include <gaia/hosted_models.h>
#include <gaia/secure_random.h>
#include <gaia/session.h>

namespace {

int failures = 0;

struct DemoDirectory {
    const std::filesystem::path path =
        std::filesystem::temp_directory_path() / ("gaia_base_agent_demo_" + gaia::secureRandomHex(24));

    DemoDirectory() {
        if (!std::filesystem::create_directory(path)) throw std::runtime_error("Demo folder already exists");
    }

    DemoDirectory(const DemoDirectory&) = delete;
    DemoDirectory& operator=(const DemoDirectory&) = delete;
    ~DemoDirectory() {
        std::error_code error;
        std::filesystem::remove_all(path, error);
        if (error) {
            std::cerr << "Could not remove demo folder " << path << ": " << error.message() << std::endl;
            ++failures;
        }
    }
};

void check(const std::string& label, bool ok, const std::string& detail = "") {
    std::cout << (ok ? "[PASS] " : "[FAIL] ") << label;
    if (!detail.empty()) std::cout << " :: " << detail.substr(0, 200);
    std::cout << std::endl;
    if (!ok) ++failures;
}

bool has(const std::string& text, const std::string& needle) { return text.find(needle) != std::string::npos; }

class DemoAgent : public gaia::Agent {
public:
    explicit DemoAgent(const gaia::AgentConfig& config) : Agent(config) { init(); }
    int additions = 0;
    std::function<void()> duringSlowStep;
    gaia::ToolRegistry& tools() { return toolRegistry(); }

protected:
    void registerTools() override {
        gaia::ToolParameter a, b;
        a.name = "a";
        a.type = gaia::ToolParamType::INTEGER;
        a.description = "First number.";
        b.name = "b";
        b.type = gaia::ToolParamType::INTEGER;
        b.description = "Second number.";
        toolRegistry().registerTool(
            "add", "Add two integers.",
            [this](const gaia::json& args) -> gaia::json {
                ++additions;
                return gaia::json{{"sum", args.value("a", 0) + args.value("b", 0)}};
            },
            {a, b});
        toolRegistry().registerTool("slow_step", "Run the slow step.", [this](const gaia::json&) -> gaia::json {
            if (duringSlowStep) duringSlowStep();
            return gaia::json{{"done", true}};
        });
    }

    std::string getSystemPrompt() const override {
        return "You are a terse assistant. Use the add tool for any addition and the slow_step tool when asked "
               "to run the slow step. When the user asks you to ask them something, call request_user_input. "
               "Answer in one short sentence.";
    }
};

std::string ask(DemoAgent& agent, const std::string& question) {
    const gaia::json result = agent.processQuery(question);
    return result.value("result", "");
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) {
        std::cerr << "usage: base_agent_demo <model> [second-model]\n";
        return 2;
    }
    const std::string model = argv[1];
    const std::string second = argc > 2 ? argv[2] : "";

    gaia::AgentConfig cfg;
    cfg.modelId = model;
    cfg.silentMode = true;
    cfg.maxSteps = 8;
    if (!gaia::cloudProviderOf(model).empty()) cfg.contextSize = gaia::kHostedContextSize;

    try {
        DemoDirectory dir;
        auto store = std::make_shared<gaia::SessionStore>(dir.path.u8string());
        {
            DemoAgent agent(cfg);
            std::cout << "Served by: " << agent.modelServiceLabel() << std::endl;
            agent.startSessionHistory(store, "demo");
            const std::string first = ask(agent, "My name is Sam. What is 17 + 25?");
            check("the model called the add tool", agent.additions > 0, first);
            check("turn 1 answered 42", has(first, "42"), first);
            const std::string again = ask(agent, "What is my name, and what was that sum?");
            check("turn 2 remembers the name and the sum", has(again, "Sam") && has(again, "42"), again);

            try {
                agent.switchModel("no-such-model");
                check("an unknown model is refused", false);
            } catch (const std::runtime_error& e) {
                check("an unknown model is refused, the model kept", agent.config().modelId == model, e.what());
            }
            if (!second.empty()) {
                check("switched to the second model", agent.switchModel(second) == second);
                const std::string after = ask(agent, "Remind me of my name.");
                check("the conversation survived the switch", has(after, "Sam"), after);
            }
        }
        {
            DemoAgent resumed(cfg);
            resumed.startSessionHistory(store, "demo");
            const std::string name = ask(resumed, "What is my name?");
            check("a new agent resumes the saved session", has(name, "Sam"), name);
        }
        {
            DemoAgent agent(cfg);
            std::string asked;
            agent.setUserInputCallback([&](const std::string& question, const std::vector<std::string>&,
                                          std::chrono::milliseconds) {
                asked = question;
                return std::optional<std::string>("green");
            });
            const std::string choice = ask(agent, "Ask me whether I prefer blue or green, then tell me what I chose.");
            check("the model asked the user", !asked.empty(), asked);
            check("the answer was used", has(choice, "green") || has(choice, "Green"), choice);
        }
        {
            DemoAgent agent(cfg);
            agent.setToolScope({"slow_step"});
            const gaia::json refused = agent.tools().executeTool("add", gaia::json{{"a", 1}, {"b", 2}});
            check("a tool outside the scope does not run", refused.value("status", "") == "error" && agent.additions == 0);
        }
        {
            DemoAgent agent(cfg);
            agent.duringSlowStep = [&] { agent.requestCancel("Stopped at your request."); };
            const std::string stopped = ask(agent, "Run the slow step, then say done.");
            check("a cancel ends the turn with its own message", stopped == "Stopped at your request.", stopped);
        }
    } catch (const std::exception& e) {
        check("the demo ran without an exception", false, e.what());
    }

    std::cout << "FAILURES: " << failures << std::endl;
    return failures == 0 ? 0 : 1;
}
