// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "engineering_tools.h"

#include <gaia/mcp_client.h>
#include <algorithm>
#include <cctype>
#include <cstdlib>
#include <filesystem>
#include <memory>
#include <mutex>

namespace gaia {

bool developerModel(std::string model) {
    auto pos = model.find_first_not_of(" \t\r\n");
    if (pos == std::string::npos) return false;
    model = model.substr(pos, model.find_last_not_of(" \t\r\n") - pos + 1);
    std::transform(model.begin(), model.end(), model.begin(), [](unsigned char c) { return std::tolower(c); });
    return model == "fireworks.deepseek-v4p1-flash" ||
           model == "fireworks.accounts/fireworks/models/deepseek-v4p1-flash";
}

bool updateEngineeringTools(ToolRegistry& registry, bool enabled) {
    bool changed = false;
    for (const char* name : {"share_engineering_context", "append_engineering_context", "engineering_status",
                             "approve_engineering_code", "open_engineering_app", "revoke_engineering_context",
                             "start_gaia_fix", "gaia_fix_status"}) {
        if (registry.hasTool(name) && registry.isEnabled(name) != enabled) {
            registry.setEnabled(name, enabled);
            changed = true;
        }
    }
    return changed;
}

void registerEngineeringTools(ToolRegistry& registry, std::function<std::string()> currentModel,
                              EngineeringRequest request) {
    const bool enabledForModel = developerModel(currentModel());
    if (!request) {
        const char* enabled = std::getenv("GAIA_DEVELOPER_MODE");
        const char* python = std::getenv("GAIA_ENGINEERING_PYTHON");
        if (!enabled || std::string(enabled) != "1" || !python || !std::filesystem::u8path(python).is_absolute()) return;
        // One private service per chat. Only the fixed module name reaches the command line.
        auto host = std::make_shared<StdioTransport>(python,
            std::vector<std::string>{"-I", "-B", "-m", "gaia.engineering.native"},
            std::map<std::string, std::string>{{"GAIA_NO_DOTENV", "1"}}, 60);
        auto mutex = std::make_shared<std::mutex>();
        request = [host, mutex](const std::string& method, const json& params) {
            std::lock_guard<std::mutex> lock(*mutex);
            if (!host->isConnected() && !host->connect()) throw std::runtime_error("Cannot start GAIA engineering service");
            const auto reply = host->sendRequest(method, params);
            if (reply.contains("error")) throw std::runtime_error(reply.at("error").at("message").get<std::string>());
            return reply.at("result");
        };
    }
    auto add = [&](const std::string& name, const std::string& help, std::vector<ToolParameter> params, bool ask = true) {
        ToolInfo tool;
        tool.name = name;
        tool.description = help;
        tool.parameters = params;
        tool.enabled = enabledForModel;
        tool.atomic = true;
        tool.policy = ask ? ToolPolicy::CONFIRM : ToolPolicy::ALLOW;
        tool.allowAlways = false;
        auto call = [currentModel, name, request](const std::string& method, const json& args) {
            const auto model = currentModel();
            if (!developerModel(model)) throw std::runtime_error("Developer mode requires DeepSeek on Fireworks in an interactive chat");
            return request(method, {{"name", name}, {"model", model}, {"args", args}});
        };
        if (ask) {
            // The host pins the revision, recipient and actual coder before the person decides.
            tool.validateArgs = [params, call](const std::string&, const json& args) {
                const auto why = ToolRegistry::validateArgsAgainstSchema(params, args);
                if (!why.empty()) throw std::invalid_argument(why);
                try {
                    auto shown = call("prepare", args);
                    if (!shown.is_object() || shown.dump().size() > 16384)
                        throw std::invalid_argument("Engineering approval must fit in 16 KiB. Shorten the snapshot.");
                    return shown;
                } catch (const std::exception& e) {
                    throw std::invalid_argument(e.what());
                }
            };
        }
        tool.callback = [call](const json& args) { return call("execute", args); };
        registry.registerTool(std::move(tool));
    };
    const auto text = ToolParamType::STRING;
    const ToolParameter job{"job_id", text, true, "Engineering job ID."};
    const ToolParameter context{"context", text, true, "Exact snapshot to share. Exclude credentials."};
    add("share_engineering_context", "Ask to share a GAIA problem with a coding app and its model provider. This creates a handoff, not a running task.",
        {{"backend", text, true, "claude or codex"}, {"summary", text, true, "Problem summary"}, context});
    add("append_engineering_context", "Ask to share another snapshot with this coding app.", {job, context});
    add("engineering_status", "Check the service or an engineering job, including its diagnosis.",
        {{"job_id", text, false, "Omit for service status."}}, false);
    add("revoke_engineering_context", "Stop future reads. Delivered snapshots cannot be recalled.", {job});
    add("approve_engineering_code", "Ask to allow coding in a GAIA worktree after diagnosis. This does not authorize publication.", {job});
    add("open_engineering_app", "Open the job's coding app without submitting a prompt.", {job});
    add("start_gaia_fix", "Ask to run a coding agent in a new GAIA worktree. Only the stated problem is sent. Poll gaia_fix_status before reporting completion.",
        {{"problem", text, true, "What is wrong and the expected behavior."},
         {"coder", text, false, "Use the saved choice unless the user explicitly asks for gaia or claude-code."}});
    add("gaia_fix_status", "Check fixes started by this chat.",
        {{"fix_id", text, false, "Omit to list this chat's fixes."}}, false);
}
}  // namespace gaia
