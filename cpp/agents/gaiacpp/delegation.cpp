// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// gaiacpp's helpers: a reader for independent reading, and gaiacode's coding agent for a
// coding job inside a larger task. The mechanism is gaia::SubAgents.

#include "delegation.h"

#include <atomic>
#include <filesystem>
#include <regex>
#include <stdexcept>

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
            return [this, own, session](const ToolInfo& tool, const json& args) -> std::optional<json> {
                // A helper's call opens no new folder: its own tools would still refuse the place.
                struct InHelper {
                    std::atomic<bool>& flag;
                    explicit InHelper(std::atomic<bool>& f) : flag(f) { flag.store(true); }
                    ~InHelper() { flag.store(false); }
                } inHelper{helperCall_};
                if (tool.name != "run_checks") return own(tool, args);
                // run_checks runs a shell line: `cd` to its folder, then the command it is given or
                // the project's own runner. That line is judged as this agent's shell command would be.
                std::string dir;
                const std::string cwd = (session ? *session : BashTools::defaultSession()).cwd();
                // The folder first: finding the project's runner reads files in it.
                if (args.is_object() && args.contains("path") && args["path"].is_string() && workspace_) {
                    const std::filesystem::path given = std::filesystem::u8path(args["path"].get<std::string>());
                    const std::string full =
                        (given.is_absolute() ? given : std::filesystem::u8path(code::nativeFolder(cwd)) / given)
                            .u8string();
                    const std::string why = workspace_->checkPath(full);
                    if (!why.empty()) return json{{"status", "error"}, {"error", why}, {"executed", false}};
                }
                const std::string line = code::checkCommandLine(args, cwd, &dir);
                if (line.empty()) return std::nullopt;  // malformed, or no runner: the tool says so
                ToolInfo shell;
                shell.name = "bash_execute";
                return own(shell, json{{"command", line}});
            };
        }));
    }
    return o;
}

bool GaiaAgent::codeHelperFromEnv() {
    const std::string v = getEnvVar("GAIA_CODE_HELPER");
    if (v.empty() || v == "0" || v == "false") return false;
    if (v == "1" || v == "true") return true;
    throw std::invalid_argument("GAIA_CODE_HELPER=" + v + " is not a setting gaiacpp knows. Set it to 1 to offer "
                                "the code helper, or to 0 (or unset it) to leave it off.");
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
            // The arguments are as the model sent them, so any shape may be here.
            std::string command = c.args.is_object() && c.args.contains("command") && c.args["command"].is_string()
                                      ? c.args["command"].get<std::string>()
                                      : "";
            if (command.empty()) {
                static const std::regex ran(R"rx("command":"((?:[^"\\]|\\.)*)")rx");
                static const std::regex escaped(R"(\\(.))");
                std::smatch m;
                if (std::regex_search(c.output, m, ran)) command = std::regex_replace(m[1].str(), escaped, "$1");
            }
            if (json::parse(c.output, nullptr, false).is_object()) {
                merged.push_back({"bash_execute", json{{"command", command}}, c.output, c.succeeded});
                continue;
            }
            // The record was clipped past its end, and the runner's summary went with it. Its
            // start still holds the folder, the exit code and the failure count (the keys are
            // sorted, and a quote inside a string is escaped, so these match only the real keys).
            // run_checks keeps its result short enough not to be clipped, so this is the rare
            // case of a very long command. A run that exited with an error is rebuilt small and
            // whole, since it can only speak against a claim; anything else backs nothing.
            static const std::regex exitCode(R"rx("exit_code":(-?\d+))rx");
            static const std::regex failedCount(R"rx("failed":(\d+))rx");
            static const std::regex cwdText(R"rx("cwd":("(?:[^"\\]|\\.)*"))rx");
            std::smatch m;
            long long code = 0, failures = 0;
            if (std::regex_search(c.output, m, exitCode) && m[1].length() < 12) code = std::stoll(m[1].str());
            if (std::regex_search(c.output, m, failedCount) && m[1].length() < 12) failures = std::stoll(m[1].str());
            if (code == 0) {
                merged.push_back({"bash_execute", json{{"command", command}}, R"({"executed":false})", false});
                continue;
            }
            json rebuilt = {{"exit_code", code},
                            {"output", std::to_string(failures > 0 ? failures : 1) + " failed in 0.00s"}};
            if (std::regex_search(c.output, m, cwdText)) {
                const json folder = json::parse(m[1].str(), nullptr, false);
                if (folder.is_string()) rebuilt["cwd"] = folder;
            }
            merged.push_back({"bash_execute", json{{"command", command}}, rebuilt.dump(), c.succeeded});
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
