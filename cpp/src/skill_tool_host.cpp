// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/skill_tool_host.h"

#include <algorithm>
#include <iostream>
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
    Skill skill;                     // the skill served; unnamed for a builtin
    std::string builtin;             // the builtin served, e.g. "python"; "" for a skill
    std::vector<std::string> tools;  // registered names: <skill>/<tool>, or a builtin's own
    std::function<json()> meta;      // a builtin's extra _meta fields
    int timeoutSec = 0;              // 0 = the options'
    bool cancellable = true;         // Stop ends a request in flight
    std::mutex callMu;               // one call at a time: the host runs them one by one
    std::unique_ptr<MCPClient> client;
    std::map<std::string, nlohmann::json> resend;  // a builtin's state, sent again to a restarted host

    std::string who() const {
        return builtin.empty() ? "The tools of skill '" + skill.name + "'" : std::string("GAIA's Python tools");
    }
    std::string shown(const std::string& tool) const { return builtin.empty() ? skill.name + "/" + tool : tool; }
};

SkillToolHost::SkillToolHost(ToolRegistry& registry, SkillToolHostOptions options)
    : registry_(registry), options_(std::move(options)) {}

SkillToolHost::~SkillToolHost() {
    std::vector<std::shared_ptr<Host>> hosts;
    {
        std::lock_guard<std::mutex> lock(mu_);
        for (auto* map : {&hosts_, &builtins_}) {
            for (auto& [_, host] : *map) hosts.push_back(host);
            map->clear();
        }
    }
    for (auto& host : hosts) {
        for (const auto& name : host->tools) registry_.removeTool(name);
        std::lock_guard<std::mutex> lock(host->callMu);
        if (host->client) host->client->disconnect();
    }
}

std::string SkillToolHost::pythonFromEnv() { return paths::trim(paths::envValue("GAIA_TOOLHOST_PYTHON")); }

void SkillToolHost::connect(Host& host) {
    // -I keeps the working folder and PYTHONPATH off sys.path, so a project's own
    // json.py or gaia/ can't stand in for the real ones; -I also drops PYTHONUTF8.
    std::vector<std::string> args{"-I", "-X", "utf8", "-m", "gaia.toolhost"};
    if (host.builtin.empty()) {
        args.insert(args.end(), {"--skill", host.skill.directory(), "--root", host.skill.root});
    } else {
        args.insert(args.end(), {"--builtin", host.builtin});
    }
    auto transport = std::make_unique<StdioTransport>(options_.python, std::move(args),
                                                      std::map<std::string, std::string>{},
                                                      host.timeoutSec > 0 ? host.timeoutSec : options_.timeoutSec);
    const std::string label = host.builtin.empty() ? "skill:" + host.skill.name : "builtin:" + host.builtin;
    auto client = std::make_unique<MCPClient>(label, std::move(transport));
    if (options_.cancelled && host.cancellable) client->setCancelCheck(options_.cancelled);
    if (!client->connect()) {
        std::string why = client->lastError();
        if (why.rfind(kInitFailed, 0) == 0) why = why.substr(std::char_traits<char>::length(kInitFailed));
        throw std::runtime_error(host.who() + " did not start: " + why);
    }
    // A restarted builtin host starts empty: give it back what the last one was told. One it
    // refuses now is dropped, loudly, so the builtin's other tools still work; what it set up
    // then answers "unknown tool", which asks a person rather than letting a call through.
    for (auto it = host.resend.begin(); it != host.resend.end();) {
        try {
            client->request(it->first, it->second);
            ++it;
        } catch (const std::exception& e) {
            std::cerr << "gaiacpp: " << host.who() << " restarted but refused '" << it->first
                      << "' again, so what it set up is off: " << e.what() << std::endl;
            it = host.resend.erase(it);
        }
    }
    host.client = std::move(client);
}

void SkillToolHost::addBuiltin(const std::string& builtin, ToolInfo info, std::function<json()> meta,
                               std::function<void(const json&)> after) {
    if (after) {
        info.callback = [after = std::move(after)](const json& result) -> json {
            after(result);
            return result;
        };
    }
    std::vector<ToolInfo> infos;
    infos.push_back(std::move(info));
    addBuiltinTools(builtin, std::move(infos), std::move(meta));
}

void SkillToolHost::addBuiltinTools(const std::string& builtin, std::vector<ToolInfo> infos,
                                    std::function<json()> meta) {
    if (options_.python.empty()) {
        throw std::runtime_error("'" + (infos.empty() ? builtin : infos.front().name) +
                                 "' needs GAIA's Python tools, which this install does not have.");
    }
    std::lock_guard<std::mutex> lock(mu_);
    if (builtins_.count(builtin)) throw std::runtime_error("The builtin '" + builtin + "' is already added.");
    auto host = std::make_shared<Host>();
    host->builtin = builtin;
    host->meta = std::move(meta);
    std::weak_ptr<Host> weak = host;
    for (auto& info : infos) {
        host->tools.push_back(info.name);
        // A callback set before this point sees each result before the model does.
        info.callback = [this, weak, tool = info.name, after = std::move(info.callback)](const json& args) -> json {
            const auto h = weak.lock();
            if (!h) return json{{"status", "error"}, {"error", "GAIA's Python tools were stopped."}};
            json result = call(h, tool, args);
            return after ? after(result) : result;
        };
        registry_.registerTool(std::move(info));
    }
    builtins_[builtin] = host;
}

json SkillToolHost::confirmation(const std::string& builtin, const std::string& tool, const json& args) {
    std::shared_ptr<Host> host;
    {
        std::lock_guard<std::mutex> lock(mu_);
        const auto it = builtins_.find(builtin);
        if (it == builtins_.end() || !it->second) throw std::runtime_error("The builtin '" + builtin + "' isn't added.");
        host = it->second;
    }
    std::lock_guard<std::mutex> lock(host->callMu);
    if (!host->client || !host->client->isConnected()) connect(*host);
    json answer;
    try {
        answer = host->client->request(
            "gaia/confirmation",
            {{"name", tool}, {"arguments", args.is_object() ? args : json::object()}, {"_meta", metaFor(*host)}});
    } catch (const MCPTimeoutError&) {
        host->client->disconnect();  // hung: the next call starts it again
        throw;
    }  // a refusal comes from a host that answered: it and its browser stay
    const auto needed = answer.find("needed");
    const auto note = answer.find("note");
    if (needed == answer.end() || !needed->is_boolean() || note == answer.end() || !note->is_string()) {
        throw std::runtime_error("gaia/confirmation gave no answer for " + tool + ": " + answer.dump());
    }
    return answer;
}

json SkillToolHost::callBuiltin(const std::string& builtin, const std::string& tool, const json& args) {
    if (options_.python.empty()) {
        throw std::runtime_error("'" + tool + "' needs GAIA's Python tools, which this install does not have.");
    }
    std::shared_ptr<Host> host;
    {
        std::lock_guard<std::mutex> lock(mu_);
        auto& slot = builtins_[builtin];
        if (!slot) {
            slot = std::make_shared<Host>();  // registers nothing, so its tool list stays empty
            slot->builtin = builtin;
        }
        host = slot;
    }
    return call(host, tool, args);
}

json SkillToolHost::requestBuiltin(const std::string& builtin, const std::string& method, const json& params,
                                   const BuiltinRequest& how) {
    if (options_.python.empty()) {
        throw std::runtime_error("GAIA's Python tools aren't installed here, so '" + method + "' can't be asked.");
    }
    std::shared_ptr<Host> host;
    {
        std::lock_guard<std::mutex> lock(mu_);
        auto& slot = builtins_[builtin];
        if (!slot) {
            slot = std::make_shared<Host>();  // registers nothing, so its tool list stays empty
            slot->builtin = builtin;
            slot->timeoutSec = how.timeoutSec;
            slot->cancellable = how.cancellable;
        }
        host = slot;
    }
    std::lock_guard<std::mutex> lock(host->callMu);
    if (!host->client || !host->client->isConnected()) connect(*host);
    const json sent = params.is_object() ? params : json::object();
    json answer;
    try {
        answer = host->client->request(method, sent);
    } catch (const MCPTimeoutError&) {
        host->client->disconnect();  // hung: the next request starts it again
        throw;
    }
    if (how.resendOnRestart) host->resend[method] = sent;
    return answer;
}

void SkillToolHost::forgetRequest(const std::string& builtin, const std::string& method) {
    std::shared_ptr<Host> host;
    {
        std::lock_guard<std::mutex> lock(mu_);
        const auto it = builtins_.find(builtin);
        if (it == builtins_.end() || !it->second) return;
        host = it->second;
    }
    std::lock_guard<std::mutex> lock(host->callMu);
    host->resend.erase(method);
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

json SkillToolHost::metaFor(const Host& host) const {
    json meta = json::object();
    if (options_.folders) {
        meta["gaia/allowed_paths"] = options_.folders();
    } else {
        meta["gaia/full_access"] = true;
    }
    const json extra = host.meta                                        ? host.meta()
                       : host.builtin.empty() && options_.skillMeta ? options_.skillMeta(host.skill.name)
                                                                    : json();
    if (extra.is_object()) {
        static const std::set<std::string> reserved = {"gaia/allowed_paths", "gaia/full_access",
                                                       "gaia/undo_staging"};
        for (const auto& [key, value] : extra.items()) {
            if (!reserved.count(key)) meta[key] = value;  // never widens the folders set here
        }
    }
    return meta;
}

json SkillToolHost::call(const std::shared_ptr<Host>& host, const std::string& tool, const json& args) {
    std::lock_guard<std::mutex> lock(host->callMu);
    const std::string shown = host->shown(tool);
    const std::string kind = host->builtin.empty() ? std::string("skill_tool") : tool;
    try {
        // A host stopped by Stop, a time limit or a crash starts again for the next call.
        if (!host->client || !host->client->isConnected()) connect(*host);
    } catch (const std::exception& e) {
        return json{{"status", "error"}, {"error", e.what()}};
    }
    json meta = metaFor(*host);
    const bool recording = !undoStagingDirectory().empty();
    if (recording) meta["gaia/undo_staging"] = undoStagingDirectory();
    // A call cut short may have changed files without sending back what it copied.
    auto cutShort = [&](const std::string& how) {
        if (recording) noteUntracked(kind, shown + " " + how + " before it said what it changed");
    };
    try {
        const json r = host->client->callTool(tool, args.is_object() ? args : json::object(), meta);
        if (const auto m = r.find("_meta"); m != r.end() && m->is_object() && m->contains("gaia/undo")) {
            try {
                const json& record = (*m)["gaia/undo"];
                if (options_.folders) requireInsideFolders(record, options_.folders());
                adoptUndoRecord(record);
            } catch (const std::exception& e) {
                noteUntracked(kind, shown + ": its undo copies were not kept: " + e.what());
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
                                  "s time limit and was stopped. The next call starts " +
                                  (host->builtin.empty() ? "the skill's tools" : "them") + " again."}};
    } catch (const std::exception& e) {
        cutShort("stopped");
        host->client->disconnect();
        return json{{"status", "error"},
                    {"error", host->who() + " stopped during " + shown + ": " + e.what() +
                                  " The next call starts them again."}};
    }
}

}  // namespace gaia
