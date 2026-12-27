// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Two agents with distinct roles, orchestrated by the caller: a planner proposes a
// plan, a reviewer approves it or sends it back with feedback, until approval or a
// round limit. Each agent hands back its decision through a tool whose signature
// is the schema (submit_plan, submit_verdict), so the caller reads typed fields,
// never prose. An agent that ends its turn without that call is an error.
//
// Used by plan_review_agents.cpp and by tests/test_plan_review_example.cpp.

#pragma once

#include <optional>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <gaia/agent.h>
#include <gaia/types.h>

namespace plan_review {

struct Plan {
    std::string summary;
    std::vector<std::string> steps;
};

struct Verdict {
    bool approved = false;
    std::string feedback;
};

/// Run one turn and return the decision `agent` recorded through its tool. Throws
/// if the turn ended without one: a decision the model only wrote as text is not one.
template <typename AgentT>
auto decide(AgentT& agent, const std::string& prompt, const char* toolName) {
    agent.clearDecision();
    gaia::json result = agent.processQuery(prompt);
    if (agent.decision()) return *agent.decision();
    const std::string reply = result.value("result", gaia::json("")).dump();
    if (result.value("status", "") != "success") {
        throw std::runtime_error("The agent's turn failed before it called " + std::string(toolName) + ": " + reply);
    }
    throw std::runtime_error(std::string("The agent ended its turn without calling ") + toolName +
                             ", so it made no decision. Its last reply: " + reply);
}

class PlannerAgent : public gaia::Agent {
public:
    explicit PlannerAgent(const gaia::AgentConfig& cfg) : Agent(cfg) { init(); }

    const std::optional<Plan>& decision() const { return plan_; }
    void clearDecision() { plan_.reset(); }

protected:
    std::string getSystemPrompt() const override {
        return "You are a planner. Break the task into a short list of concrete steps. "
               "Deliver the plan only by calling submit_plan; a plan written as text is ignored.";
    }

    void registerTools() override {
        toolRegistry().registerTool(
            "submit_plan", "Submit your plan for review.",
            [this](const gaia::json& args) -> gaia::json {
                Plan plan;
                plan.summary = args.at("summary").get<std::string>();
                for (const auto& step : args.at("steps")) {
                    if (!step.is_string() || step.get<std::string>().empty()) {
                        throw std::invalid_argument("every step must be a non-empty string");
                    }
                    plan.steps.push_back(step.get<std::string>());
                }
                if (plan.steps.empty()) throw std::invalid_argument("a plan needs at least one step");
                plan_ = std::move(plan);  // the last valid submission in a turn counts
                return {{"status", "submitted"}};
            },
            {{"summary", gaia::ToolParamType::STRING, true, "One sentence describing the plan"},
             {"steps", gaia::ToolParamType::ARRAY, true, "The steps, in order",
              gaia::json{{"type", "array"}, {"items", {{"type", "string"}}}}}});
    }

private:
    std::optional<Plan> plan_;
};

class ReviewerAgent : public gaia::Agent {
public:
    explicit ReviewerAgent(const gaia::AgentConfig& cfg) : Agent(cfg) { init(); }

    const std::optional<Verdict>& decision() const { return verdict_; }
    void clearDecision() { verdict_.reset(); }

protected:
    std::string getSystemPrompt() const override {
        return "You are a reviewer. Judge whether a plan fully and safely accomplishes its task. "
               "Deliver your verdict only by calling submit_verdict; a verdict written as text is ignored.";
    }

    void registerTools() override {
        toolRegistry().registerTool(
            "submit_verdict", "Approve the plan, or send it back with what to change.",
            [this](const gaia::json& args) -> gaia::json {
                Verdict v;
                v.approved = args.at("approved").get<bool>();
                v.feedback = args.at("feedback").get<std::string>();
                if (!v.approved && v.feedback.empty()) {
                    throw std::invalid_argument("a rejection must say what to change in 'feedback'");
                }
                verdict_ = std::move(v);
                return {{"status", "submitted"}};
            },
            {{"approved", gaia::ToolParamType::BOOLEAN, true, "true to approve the plan as it is"},
             {"feedback", gaia::ToolParamType::STRING, true, "What to change; may be empty on approval"}});
    }

private:
    std::optional<Verdict> verdict_;
};

struct Outcome {
    Plan plan;
    Verdict verdict;
    int rounds = 0;
};

inline std::string describe(const Plan& plan) {
    std::string out = plan.summary + "\n";
    for (size_t i = 0; i < plan.steps.size(); ++i) {
        out += std::to_string(i + 1) + ". " + plan.steps[i] + "\n";
    }
    return out;
}

/// The caller owns the loop: plan, review, feed the feedback back, stop on approval
/// or after `maxRounds`. The returned verdict says which.
inline Outcome planAndReview(PlannerAgent& planner, ReviewerAgent& reviewer,
                             const std::string& task, int maxRounds = 3) {
    if (maxRounds < 1) {
        throw std::invalid_argument("planAndReview: maxRounds must be at least 1, got " +
                                    std::to_string(maxRounds));
    }
    Outcome out;
    std::string request = "Task: " + task;
    for (int round = 1;; ++round) {
        out.rounds = round;
        out.plan = decide(planner, request, "submit_plan");
        out.verdict = decide(reviewer, "Task: " + task + "\n\nProposed plan:\n" + describe(out.plan),
                             "submit_verdict");
        if (out.verdict.approved || round == maxRounds) return out;
        request = "The reviewer sent your plan back: " + out.verdict.feedback + "\nSubmit a revised plan.";
    }
}

}  // namespace plan_review
