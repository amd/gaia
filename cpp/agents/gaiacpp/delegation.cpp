// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// gaiacpp's helpers: a reader for independent reading, and gaiacode's coding agent for a
// coding job inside a larger task. The mechanism is gaia::SubAgents.

#include "delegation.h"

#include <filesystem>
#include <regex>

#include "../gaiacode/check_runner.h"
#include "../gaiacode/code_helpers.h"
#include "bash_tools.h"
#include "gaia_agent.h"

namespace gaia {

SubAgents::Options GaiaAgent::helperOptions() {
    SubAgents::Options o;
    o.maxHelpers = options_.maxHelpers;
    o.maxSteps = options_.helperMaxSteps;
    o.timeoutSeconds = options_.helperTimeoutSeconds;
    o.workspace = workspace_;

    HelperType explore;
    explore.name = "explore";
    explore.summary = "reads files, runs side by side";
    explore.make = [](const AgentConfig& cfg, const HelperEnv& env) -> std::unique_ptr<Agent> {
        HelperAgent::Spec spec;
        spec.stepNote = [](const std::string& answer, const std::vector<HelperCall>& calls) {
            std::vector<CallSeen> seen;
            for (const auto& c : calls) seen.push_back({c.name, c.args, c.output});
            return GaiaAgent::announcedStepNote(answer, seen);
        };
        return std::make_unique<HelperAgent>(cfg, env.workspace, std::move(spec));
    };
    o.types.push_back(std::move(explore));

    if (options_.codeHelper && toolRegistry().hasTool("bash_execute")) {
        // Read when the helper is built: this agent's own check is installed after its tools.
        const std::shared_ptr<ShellSession> session = options_.shell;
        o.types.push_back(code::coderHelper(options_.shell, [this, session]() -> ToolPreCheck {
            const ToolPreCheck own = toolRegistry().preCheck();
            if (!own) return {};
            return [own, session](const ToolInfo& tool, const json& args) -> std::optional<json> {
                if (tool.name != "run_checks") return own(tool, args);
                // run_checks runs a shell command: the one it is given, else the project's own
                // runner. Either is judged as this agent's shell command would be.
                std::string command = args.is_object() && args.contains("command") && args["command"].is_string()
                                          ? args["command"].get<std::string>()
                                          : "";
                if (command.empty()) {
                    namespace fs = std::filesystem;
                    fs::path dir = fs::u8path(code::nativeFolder((session ? *session : BashTools::defaultSession()).cwd()));
                    if (args.is_object() && args.contains("path") && args["path"].is_string()) {
                        const fs::path given = fs::u8path(args["path"].get<std::string>());
                        dir = given.is_absolute() ? given : dir / given;
                    }
                    command = code::detectCheckCommand(dir);
                }
                if (command.empty()) return std::nullopt;  // nothing to run: the tool says so
                ToolInfo shell;
                shell.name = "bash_execute";
                return own(shell, json{{"command", command}});
            };
        }));
    }
    return o;
}

ToolInfo GaiaAgent::delegateTaskTool() {
    if (!helpers_) helpers_ = std::make_unique<SubAgents>(*this, helperOptions());
    return helpers_->tool();
}

json GaiaAgent::helperStats() const { return helpers_ ? helpers_->stats() : SubAgents::noStats(); }

UsageStats GaiaAgent::sideUsage() const { return helpers_ ? helpers_->usage() : UsageStats{}; }

void GaiaAgent::addHelperCalls(std::vector<CallSeen>& seen) const {
    if (!helpers_) return;
    const std::vector<HelperCall> calls = helpers_->calls();
    if (calls.empty()) return;
    std::vector<CallSeen> merged;
    size_t next = 0;
    auto addUpTo = [&](size_t at) {
        for (; next < calls.size() && calls[next].at <= at; ++next) {
            const HelperCall& c = calls[next];
            if (c.name != "run_checks") {
                merged.push_back({c.name, c.args, c.output, c.succeeded});
                continue;
            }
            // run_checks reports the command it ran and what it printed, as a shell run does.
            std::string command = c.args.is_object() ? c.args.value("command", "") : "";
            if (command.empty()) {
                static const std::regex ran(R"rx("command":"((?:[^"\\]|\\.)*)")rx");
                static const std::regex escaped(R"(\\(.))");
                std::smatch m;
                if (std::regex_search(c.output, m, ran)) command = std::regex_replace(m[1].str(), escaped, "$1");
            }
            merged.push_back({"bash_execute", json{{"command", command}}, c.output, c.succeeded});
        }
    };
    for (size_t i = 0; i < seen.size(); ++i) {
        addUpTo(i);
        merged.push_back(std::move(seen[i]));
    }
    addUpTo(static_cast<size_t>(-1));
    seen = std::move(merged);
}

}  // namespace gaia
