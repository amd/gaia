// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "code_helpers.h"

#include <algorithm>

#include <gaia/git_tools.h>

#include "../gaiacpp/bash_tools.h"
#include "check_runner.h"
#include "code_agent.h"

namespace gaia::code {

namespace {

// The git tools that only read, inside `ws` when there is one.
void addGitReads(ToolRegistry& reg, const std::shared_ptr<const Workspace>& ws) {
    for (ToolInfo tool : {GitTools::gitStatus(), GitTools::gitDiff(), GitTools::gitLog(), GitTools::gitShow()}) {
        reg.registerTool(ws ? Workspace::confine(std::move(tool), ws, {"path"}) : std::move(tool));
    }
}

const char* kReads = "file_read returns a file's text, file_search finds files by name or content, and "
                     "git_status, git_diff, git_log and git_show read the repository's state and history.";

}  // namespace

HelperType coderHelper(std::shared_ptr<ShellSession> shell, std::function<ToolPreCheck()> preCheck) {
    HelperType t;
    t.name = "code";
    t.summary = "writes and tests code, works alone";
    t.exclusive = true;
    t.writes = true;
    t.asksUser = true;
    t.reportsCalls = true;
    t.maxSteps = 60;
    t.timeoutSeconds = 1800;
    // The parent has no run_checks: its user is asked about the shell line that will run.
    t.askAs = [shell](std::string& tool, json& args) {
        if (tool != "run_checks") return;
        const std::string line = checkCommandLine(args, (shell ? *shell : BashTools::defaultSession()).cwd());
        tool = "bash_execute";
        args = json{{"command", line.empty() ? std::string("run_checks ") + args.dump() : line}};
    };
    t.make = [shell, preCheck](const AgentConfig& cfg, const HelperEnv& env) -> std::unique_ptr<Agent> {
        CodeAgent::Options o;
        if (env.workspace) {
            o.workspaceRoots = env.workspace->roots();
        } else {
            o.fullAccess = true;
        }
        o.shell = shell;
        o.github = false;
        o.skills = false;
        o.maxHelpers = 0;
        if (preCheck) o.preCheck = preCheck();
        return std::make_unique<CodeAgent>(cfg, std::move(o));
    };
    return t;
}

SubAgents::Options CodeAgent::helperOptions(std::shared_ptr<const Workspace> ws) {
    SubAgents::Options o;
    o.maxHelpers = options_.maxHelpers;
    o.maxSteps = options_.helperMaxSteps;
    o.timeoutSeconds = options_.helperTimeoutSeconds;
    o.workspace = ws;

    HelperType explore;
    explore.name = "explore";
    explore.summary = "finds and reads code";
    explore.make = [](const AgentConfig& cfg, const HelperEnv& env) -> std::unique_ptr<Agent> {
        HelperAgent::Spec spec;
        spec.role = std::string("You can only read: ") + kReads +
                    " You cannot write, run commands, go online or ask questions.";
        spec.moreTools = [ws = env.workspace](ToolRegistry& reg) { addGitReads(reg, ws); };
        return std::make_unique<HelperAgent>(cfg, env.workspace, std::move(spec));
    };
    o.types.push_back(std::move(explore));

    HelperType review;
    review.name = "review";
    review.summary = "reads a change for bugs";
    review.make = [](const AgentConfig& cfg, const HelperEnv& env) -> std::unique_ptr<Agent> {
        HelperAgent::Spec spec;
        spec.role = std::string("You review a code change and you can only read: ") + kReads +
                    " Start from git_diff (the uncommitted change) unless the task names another one, then read "
                    "the code around it. Look for bugs, callers and tests the change missed, and behaviour it "
                    "breaks. Report only problems you can point to, worst first, each with file and line and why "
                    "it is wrong; when you find none, say so in one line. You cannot write, run commands, go "
                    "online or ask questions, and you do not fix anything.";
        spec.moreTools = [ws = env.workspace](ToolRegistry& reg) { addGitReads(reg, ws); };
        return std::make_unique<HelperAgent>(cfg, env.workspace, std::move(spec));
    };
    o.types.push_back(std::move(review));

    HelperType test;
    test.name = "test";
    test.summary = "runs the tests, explains failures, works alone";
    test.exclusive = true;
    test.asksUser = true;
    test.timeoutSeconds = (std::max)(options_.helperTimeoutSeconds, 900);
    // The parent's own run_checks, so a run the helper makes counts in this turn's record
    // (the test-claim check, and what Undo is told a command may have written).
    test.make = [this](const AgentConfig& cfg, const HelperEnv& env) -> std::unique_ptr<Agent> {
        HelperAgent::Spec spec;
        spec.role = "You run the project's tests and work out why they fail. run_checks runs them and returns "
                    "how many passed and failed and the failing tests' names; file_read and file_search read the "
                    "code. Run the tests first, as the task says or with no command for the project's own "
                    "runner. Report the counts exactly as run_checks gave them, then for each failure the test, "
                    "the error and the file and line you believe causes it. If the tests could not run, say that "
                    "and why. You cannot edit files, go online or ask questions, and you do not fix anything.";
        const ToolPreCheck check = toolRegistry().preCheck();
        spec.moreTools = [this, check, ws = env.workspace](ToolRegistry& reg) {
            reg.registerTool(observed(runChecksTool(options_.shell, ws)));
            if (check) reg.setPreCheck(check);
        };
        return std::make_unique<HelperAgent>(cfg, env.workspace, std::move(spec));
    };
    o.types.push_back(std::move(test));
    return o;
}

}  // namespace gaia::code
