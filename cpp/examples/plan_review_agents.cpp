// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Plan and review: a planner agent and a reviewer agent, coordinated by this
// program (see plan_review.h). Needs a running Lemonade Server.
//
// Usage:
//   ./plan_review_agents "Move the team wiki to a new host"
//
// Environment:
//   LEMONADE_BASE_URL   (default: http://localhost:13305/api/v1)
//   GAIA_MODEL_ID       (default: Gemma-4-E4B-it-GGUF)

#include <exception>
#include <iostream>
#include <string>

#include "plan_review.h"

int main(int argc, char** argv) {
    const std::string task = argc > 1 ? argv[1] : "Back up a laptop's documents to an external drive";

    gaia::AgentConfig cfg;
    cfg.modelId = gaia::getEnvVar("GAIA_MODEL_ID", "Gemma-4-E4B-it-GGUF");
    cfg.silentMode = true;
    cfg.maxSteps = 6;

    try {
        plan_review::PlannerAgent planner(cfg);
        plan_review::ReviewerAgent reviewer(cfg);
        const plan_review::Outcome out = plan_review::planAndReview(planner, reviewer, task, 3);

        std::cout << "Plan after " << out.rounds << " round(s):\n" << plan_review::describe(out.plan);
        std::cout << (out.verdict.approved ? "Approved" : "Not approved") << ". "
                  << out.verdict.feedback << "\n";
        return out.verdict.approved ? 0 : 2;
    } catch (const std::exception& e) {
        std::cerr << "plan_review_agents: " << e.what() << "\n";
        return 1;
    }
}
