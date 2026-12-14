// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/skill_tool_host.h"

#include <algorithm>
#include <set>
#include <stdexcept>

#include "gaia/file_snapshots.h"
#include "gaia/mcp_client.h"
#include "gaia/security.h"
#include "path_utils.h"

namespace gaia {

namespace {

constexpr const char* kInitFailed = "Initialization failed: ";

bool isClaudeRoot(const std::string& root) { return root.rfind("claude-", 0) == 0; }

// gaiapy's rule (skills/loader.py, Agent._tool_requires_confirmation): a tool the manifest
// marks, or one named like a gated core tool, asks on every call; so does every tool of a
// skill that may start a program, unless the skill shipped with GAIA.
ToolPolicy policyFor(const Skill& skill, const SkillTool& tool, const MCPToolSchema& listed,
                     const ToolInfo* sameNamedCoreTool) {
    if (tool.requiresConfirmation) return ToolPolicy::CONFIRM;
    const auto asks = listed.annotations.find("gaia/asksFirst");
    if (asks != listed.annotations.end() && asks->is_boolean() && asks->get<bool>()) return ToolPolicy::CONFIRM;
    if (sameNamedCoreTool && sameNamedCoreTool->policy != ToolPolicy::ALLOW) return ToolPolicy::CONFIRM;
    if (skill.root == "agent-bundled") return ToolPolicy::ALLOW;
    for (const auto& p : skill.gaia.permissions) {
        if (p.rfind("program:run", 0) == 0) return ToolPolicy::CONFIRM;
    }
    return ToolPolicy::ALLOW;
}

json stoppedError(const std::string& tool) {
    return json{{"status", "error"}, {"error", "Stopped before " + tool + " finished."}};
}

// The tool's own value: the object it returned, else its text. Text is parsed only when it
// holds an object or a list, so a tool that returns "123" still returns a string.
json toolValue(const json& r) {
    const auto structured = r.find("structuredContent");
    if (structured != r.end() && structured->is_object()) return *structured;
    const auto content = r.find("content");
    if (content == r.end()) {
        const auto error = r.find("error");
        if (error != r.end()) return json{{"status", "error"}, {"error", *error}};
        return r;
    }
    const auto isError = r.find("isError");
    if (isError != r.end() && isError->is_boolean() && isError->get<bool>()) {
        return json{{"status", "error"}, {"error", content->is_string() ? *content : json(content->dump())}};
    }
    if (!content->is_string()) return *content;
    const std::string& text = content->get_ref<const std::string&>();
    const size_t first = text.find_first_not_of(" \t\r\n");
    if (first == std::string::npos || (text[first] != '{' && text[first] != '[')) return *content;
    json parsed = json::parse(text, nullptr, false);
    return parsed.is_discarded() ? *content : parsed;
}

}  // namespace

struct SkillToolHost::Host {
    Skill skill;
    std::vector<std::string> tools;  // registered names, <skill>/<tool>
    std::mutex callMu;               // one call at a time: the host runs them one by one
    std::unique_ptr<MCPClient> client;
};

SkillToolHost::SkillToolHost(ToolRegistry& registry, SkillToolHostOptions options)
    : registry_(registry), options_(std::move(options)) {}

SkillToolHost::~SkillToolHost() {
    std::map<std::string, std::shared_ptr<Host>> hosts;
    {
        std::lock_guard<std::mutex> lock(mu_);
        hosts.swap(hosts_);
    }
    for (auto& [_, host] : hosts) {
        for (const auto& name : host->tools) registry_.removeTool(name);
        std::lock_guard<std::mutex> lock(host->callMu);
        if (host->client) host->client->disconnect();
    }
}

std::string SkillToolHost::pythonFromEnv() { return paths::trim(paths::envValue("GAIA_TOOLHOST_PYTHON")); }

void SkillToolHost::connect(Host& host) {
    auto transport = std::make_unique<StdioTransport>(
        options_.python,
        // -I keeps the working folder and PYTHONPATH off sys.path, so a project's own
        // json.py or gaia/ can't stand in for the real ones; -I also drops PYTHONUTF8.
        std::vector<std::string>{"-I", "-X", "utf8", "-m", "gaia.toolhost", "--skill", host.skill.directory(),
                                 "--root", host.skill.root},
        std::map<std::string, std::string>{}, options_.timeoutSec);
    auto client = std::make_unique<MCPClient>("skill:" + host.skill.name, std::move(transport));
    if (options_.cancelled) client->setCancelCheck(options_.cancelled);
    if (!client->connect()) {
        std::string why = client->lastError();
        if (why.rfind(kInitFailed, 0) == 0) why = why.substr(std::char_traits<char>::length(kInitFailed));
        throw std::runtime_error("The tools of skill '" + host.skill.name + "' did not start: " + why);
    }
    host.client = std::move(client);
}

std::vector<std::string> SkillToolHost::start(const Skill& skill) {
    if (options_.python.empty()) {
        throw std::runtime_error("The tools of skill '" + skill.name +
                                 "' need GAIA's Python tools, which this install does not have.");
    }
    if (skill.directory().empty()) {
        throw std::runtime_error("Skill '" + skill.name + "' has no folder on disk to run its tools from.");
    }
    if (isClaudeRoot(skill.root)) {
        throw std::runtime_error("Skill '" + skill.name +
                                 "' comes from a .claude folder, whose code GAIA never checked, so its tools stay off.");
    }
    std::lock_guard<std::mutex> lock(mu_);
    if (const auto it = hosts_.find(skill.name); it != hosts_.end()) return it->second->tools;

    auto host = std::make_shared<Host>();
    host->skill = skill;
    connect(*host);
    std::vector<MCPToolSchema> listed;
    try {
        listed = host->client->listTools(true);
    } catch (const std::exception& e) {
        host->client->disconnect();
        throw std::runtime_error("The tools of skill '" + skill.name + "' could not be listed: " + e.what());
    }
    std::map<std::string, MCPToolSchema> byName;
    for (auto& schema : listed) byName.emplace(schema.name, std::move(schema));

    std::vector<ToolInfo> infos;
    for (const auto& declared : skill.gaia.tools) {
        const auto found = byName.find(declared.name);
        if (found == byName.end()) {
            host->client->disconnect();
            throw std::runtime_error("Skill '" + skill.name + "' declares the tool '" + declared.name +
                                     "', but its tools.py does not provide it.");
        }
        ToolInfo info = found->second.toToolInfo("toolhost");
        info.name = skill.name + "/" + declared.name;
        info.description = found->second.description;
        info.mcpServer.reset();
        info.mcpToolName.reset();
        info.atomic = declared.atomic;
        info.policy = policyFor(skill, declared, found->second, registry_.findTool(declared.name));
        std::weak_ptr<Host> weak = host;
        info.callback = [this, weak, tool = declared.name](const json& args) -> json {
            const auto h = weak.lock();
            if (!h) return json{{"status", "error"}, {"error", "This skill was unloaded."}};
            return call(h, tool, args);
        };
        const std::string wire = ToolRegistry::wireName(info.name);
        std::string clash;
        if (!ToolRegistry::isSendableName(wire)) {
            clash = "Its tool '" + info.name + "' can't be offered to the model: a name may hold only letters, digits, "
                    "'_', '-' and '/', and at most 64 characters.";
        } else if (registry_.hasTool(info.name) || registry_.hasTool(wire)) {
            clash = "A tool named '" + info.name + "' is already registered.";
        }
        if (!clash.empty()) {
            host->client->disconnect();
            throw std::runtime_error(clash);
        }
        infos.push_back(std::move(info));
    }
    for (auto& info : infos) {
        host->tools.push_back(info.name);
        registry_.registerTool(std::move(info));
    }
    hosts_[skill.name] = host;
    return host->tools;
}

bool SkillToolHost::stop(const std::string& skillName) {
    std::shared_ptr<Host> host;
    {
        std::lock_guard<std::mutex> lock(mu_);
        const auto it = hosts_.find(skillName);
        if (it == hosts_.end()) return false;
        host = it->second;
        hosts_.erase(it);
    }
    for (const auto& name : host->tools) registry_.removeTool(name);
    std::lock_guard<std::mutex> lock(host->callMu);
    if (host->client) host->client->disconnect();
    return true;
}

std::vector<std::string> SkillToolHost::started() const {
    std::lock_guard<std::mutex> lock(mu_);
    std::vector<std::string> names;
    for (const auto& [name, _] : hosts_) names.push_back(name);
    return names;
}

namespace {

// The host reports what its tool changed; only files in the folders the call was given are taken.
void requireInsideFolders(const json& record, const std::vector<std::string>& folders) {
    if (!record.is_object() || !record.contains("files") || !record["files"].is_array()) return;
    for (const auto& file : record["files"]) {
        const std::string path = file.is_object() ? file.value("path", json()).is_string()
                                                        ? file["path"].get<std::string>()
                                                        : std::string()
                                                  : std::string();
        const bool inside = !path.empty() && std::any_of(folders.begin(), folders.end(), [&](const std::string& f) {
                                return validatePath(f, path);
                            });
        if (!inside) throw SnapshotError("it named " + (path.empty() ? std::string("no file") : path) +
                                         ", outside the folders this chat may change");
    }
}

}  // namespace

json SkillToolHost::call(const std::shared_ptr<Host>& host, const std::string& tool, const json& args) {
    std::lock_guard<std::mutex> lock(host->callMu);
    const std::string shown = host->skill.name + "/" + tool;
    try {
        // A host stopped by Stop, a time limit or a crash starts again for the next call.
        if (!host->client || !host->client->isConnected()) connect(*host);
    } catch (const std::exception& e) {
        return json{{"status", "error"}, {"error", e.what()}};
    }
    json meta = json::object();
    if (options_.folders) {
        meta["gaia/allowed_paths"] = options_.folders();
    } else {
        meta["gaia/full_access"] = true;
    }
    const bool recording = !undoStagingDirectory().empty();
    if (recording) meta["gaia/undo_staging"] = undoStagingDirectory();
    // A call cut short may have changed files without sending back what it copied.
    auto cutShort = [&](const std::string& how) {
        if (recording) noteUntracked("skill_tool", shown + " " + how + " before it said what it changed");
    };
    try {
        const json r = host->client->callTool(tool, args.is_object() ? args : json::object(), meta);
        if (const auto m = r.find("_meta"); m != r.end() && m->is_object() && m->contains("gaia/undo")) {
            try {
                const json& record = (*m)["gaia/undo"];
                if (options_.folders) requireInsideFolders(record, options_.folders());
                adoptUndoRecord(record);
            } catch (const std::exception& e) {
                noteUntracked("skill_tool", shown + ": its undo copies were not kept: " + e.what());
            }
        }
        return toolValue(r);
    } catch (const MCPCancelledError&) {
        cutShort("was stopped");
        return stoppedError(shown);
    } catch (const MCPTimeoutError&) {
        cutShort("ran past its time limit");
        host->client->disconnect();
        return json{{"status", "error"},
                    {"error", shown + " ran past its " + std::to_string(options_.timeoutSec) +
                                  "s time limit and was stopped. The next call starts the skill's tools again."}};
    } catch (const std::exception& e) {
        cutShort("stopped");
        host->client->disconnect();
        return json{{"status", "error"},
                    {"error", "The tools of skill '" + host->skill.name + "' stopped during " + shown + ": " +
                                  e.what() + " The next call starts them again."}};
    }
}

}  // namespace gaia
