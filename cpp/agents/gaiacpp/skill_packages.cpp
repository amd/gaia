// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "skill_packages.h"
#include "embedded_skills.h"
#include "python_service.h"
#include <gaia/agent.h>
#include <gaia/file_changes.h>
#include <gaia/security.h>
#include "text_util.h"

#include <algorithm>
#include <filesystem>

namespace gaia {

namespace {

// One checked call. Skill code never shares a process with package management or another call, and
// what the check prepared (an email built for its card) lives only as long as this does.
class SkillCall {
public:
    SkillCall(const std::string& python, std::function<bool()> cancelled)
        : service_(python, "gaia.skill_service", kLongestToolSeconds, std::move(cancelled)) {}
    ~SkillCall() {
        try {
            // Closing the pipe kills the process, which would leave its scratch folder behind.
            if (service_.running()) service_.request("cancel_skill_tool", json::object());
        } catch (const std::exception&) {
        }
    }
    json request(const std::string& method, const json& params) { return service_.request(method, params); }
    std::string untracked;
    bool reportFiles = false;

private:
    // A dev server may take five minutes to answer. Stop ends any call sooner.
    static constexpr int kLongestToolSeconds = 360;
    PythonService service_;
};

// Which code may run: a compiled-in starter's own files, or the open installed skill's folder.
json skillCallParams(SkillLibrary& skills, json params, const json& args) {
    // The card shows what the check adds, so nothing the model sent may pass for it.
    if (args.size() != 3) throw std::runtime_error("run_skill_tool takes a skill, a tool and arguments, nothing else");
    params["args"] = args;
    if (!params.at("online").get<bool>())
        throw std::runtime_error("Python skill tools require internet access to be enabled");
    const auto loaded = skills.loadFull(args.at("skill").get<std::string>());
    const auto folders = skills.loadedDirectories();
    const auto names = loaded.toolNames();
    const auto operation = args.at("tool").get<std::string>();
    if ((loaded.root != "user" && loaded.root != "agent-bundled") || loaded.readOnly || loaded.directory().empty() ||
        std::find(folders.begin(), folders.end(), loaded.directory()) == folders.end())
        throw std::runtime_error("Open the installed skill with load_skill before calling its tools");
    if (std::find(names.begin(), names.end(), operation) == names.end())
        throw std::runtime_error("This tool is not declared by the open skill");
    params["directory"] = loaded.directory();
    if (loaded.root == "agent-bundled") {
        // Never import code from the writable unpack cache or an
        // adjacent folder that happens to have a starter's name.
        namespace fs = std::filesystem;
        const auto pack = fs::u8path(embeddedSkillsCache(gaiaHome())) / embeddedSkillsDigest();
        if (!hasEmbeddedSkills() || fs::u8path(loaded.directory()) != pack / loaded.name)
            throw std::runtime_error("Only compiled-in starter skills and installed user skills can run tools");
        const std::string prefix = loaded.name + "/";
        std::size_t count = 0;
        const auto* files = embeddedSkillFiles(&count);
        json bundle = json::object();
        for (std::size_t i = 0; i < count; ++i) {
            const std::string path = files[i].path;
            if (path.rfind(prefix, 0) == 0)
                bundle[path.substr(prefix.size())] = base64Encode(files[i].data, files[i].size);
        }
        if (!bundle.contains("tools.py")) throw std::runtime_error("This starter has no Python tools");
        params["starter"] = std::move(bundle);
    }
    return params;
}

ToolInfo skillTool(const std::string& python, SkillLibrary& skills, std::function<json()> context,
                   std::function<bool()> cancelled, std::function<void(const json&)> reportSaved) {
    struct State {
        std::weak_ptr<SkillCall> checked;
        json uncertain = json::array();  // sends that may have gone out, for their next card
        json made = json::object();      // files these tools created in this chat, and their hashes
    };
    auto state = std::make_shared<State>();
    ToolInfo tool;
    tool.name = "run_skill_tool";
    tool.description = "Run a declared Python tool of an open, trusted skill. "
                       "Use the exact tool name and parameters from load_skill.";
    tool.parameters = {{"skill", ToolParamType::STRING, true, "Installed skill name."},
                       {"tool", ToolParamType::STRING, true, "Declared tool name without the skill prefix."},
                       {"arguments", ToolParamType::OBJECT, true, "Named parameters as a JSON object."}};
    tool.policy = ToolPolicy::CONFIRM;
    // Only the check below sets _grant, for a starter tool that says "always" may cover it.
    tool.grantScope = [](const json& args) { return args.value("_grant", ""); };
    tool.atomic = true;
    tool.preview = [state, python, context, cancelled, &skills, report = bool(reportSaved)](const json& args) {
        json params = skillCallParams(skills, context(), args);
        params["uncertain"] = state->uncertain;
        params["made"] = state->made;
        auto call = std::make_shared<SkillCall>(python, cancelled);
        // Only our compiled-in tool's worker can supply evidence for the desktop's Outputs.
        call->reportFiles = report && params.contains("starter") && params.value("surface", "") == "agent_ui";
        if (call->reportFiles) params["report_saved_files"] = true;
        const json checked = call->request("prepare_skill_tool", params);
        ToolPreview preview;
        if (checked.contains("refused")) {
            preview.refused = checked["refused"];
            preview.refused->erase("uncertain");
            preview.refused->erase("made");
            preview.refused->erase("saved_files");
            return preview;
        }
        preview.asks = checked.value("asks", true);
        const bool saves = checked.contains("shown") && !checked["shown"].value("_new_files", json::array()).empty();
        if (checked.value("changes", preview.asks || saves))
            call->untracked = args.at("skill").get<std::string>() + "/" + args.at("tool").get<std::string>();
        if (checked.contains("shown")) {
            json shown = checked["shown"];
            if (shown.contains("_risk_note")) {
                preview.shown["_risk_note"] = shown["_risk_note"];
                shown.erase("_risk_note");
            }
            const bool personal = shown.value("_needs_person", false);
            preview.shown["_shown"] = std::move(shown);
            if (checked.value("chat_grant", false) && !personal) {
                preview.shown["_grant"] = args.at("skill").get<std::string>() + "/" + args.at("tool").get<std::string>();
            }
        }
        state->checked = call;
        preview.held = call;
        return preview;
    };
    tool.callback = [state, reportSaved = std::move(reportSaved)](const json&) -> json {
        const auto call = state->checked.lock();
        if (!call) throw std::runtime_error("This skill call was not checked, so it did not run");
        // The Python worker cannot record file snapshots in the desktop turn.
        json result;
        try {
            result = call->request("run_skill_tool", json::object());
        } catch (...) {
            if (!call->untracked.empty()) noteUntrackedWork(call->untracked, "", true);
            throw;
        }
        // The service's "uncertain" lists the chat's unconfirmed emails; a result's own says it of this call.
        if (result.contains("uncertain")) {
            state->uncertain = result["uncertain"];
            result.erase("uncertain");
        }
        if (result.contains("made")) {
            state->made = result["made"];
            result.erase("made");
        }
        if (result.value("may_have_acted", false)) result["uncertain"] = true;
        result.erase("may_have_acted");
        recordSkillOutcome(call->untracked, result);
        // Keep the worker's private, per-call report out of model history. The tool's
        // own return value (including any paths it claims to have saved) lives in result.result.
        if (result.contains("saved_files")) {
            if (call->reportFiles && !call->untracked.empty() && result["saved_files"].is_array() &&
                result.value("skill_tool", "") == call->untracked && result.value("status", "") == "success" &&
                Agent::callOutcome(result) == Agent::CallOutcome::Acted)
                reportSaved({{"skill_tool", call->untracked}, {"saved_files", result["saved_files"]}});
            result.erase("saved_files");
        }
        return result;
    };
    return tool;
}

}  // namespace

void recordSkillOutcome(const std::string& kind, const json& result) {
    if (kind.empty()) return;
    // A reply can stop at the draft, before the email was sent.
    if ((kind == "send-email/reply_to_message" || kind == "send-email/create_draft") &&
        result.contains("draft_created")) {
        const auto& draft = result["draft_created"];
        if (draft == true || draft == "unknown") {
            noteUntrackedWork("send-email/create_draft", "", draft == "unknown");
            return;
        }
    }
    const auto outcome = Agent::callOutcome(result);
    if (outcome != Agent::CallOutcome::DidNothing)
        noteUntrackedWork(kind, "", outcome == Agent::CallOutcome::MayHaveActed);
}

std::function<void()> registerSkillPackages(ToolRegistry& registry, SkillLibrary& skills, bool web,
                                             std::function<json()> context, std::function<bool()> cancelled,
                                             std::function<void(const json&)> reportSaved) {
    const auto python = getEnvVar("GAIA_SKILL_PYTHON");
    if (!std::filesystem::u8path(python).is_absolute()) return {};
    // Verification failures stay with the service for the life of this chat.
    auto host = std::make_shared<PythonService>(python, "gaia.skill_service");
    const auto add = [&](const std::string& name, const std::string& description,
                         std::vector<ToolParameter> parameters) {
        ToolInfo tool;
        tool.name = name;
        tool.description = description;
        tool.parameters = std::move(parameters);
        tool.policy = modifiesSkillLibrary(name) ? ToolPolicy::CONFIRM : ToolPolicy::ALLOW;
        tool.allowAlways = false;
        tool.atomic = true;
        // The version the check found, kept for the install that follows its card.
        auto checked = std::make_shared<std::weak_ptr<std::string>>();
        if (name == "install_skill") {
            // Checked before anyone is asked, so a skill that can't be installed is refused with its reason.
            tool.preview = [host, context, checked](const json& args) {
                auto params = context();
                params["args"] = args;
                json found;
                try {
                    found = host->request("check_skill_install", params);
                } catch (const ServiceUnansweredError&) {
                    throw std::runtime_error("GAIA couldn't finish checking this skill, so nothing was installed. "
                                             "Try again.");
                }
                ToolPreview preview;
                if (found.contains("refused")) {
                    preview.refused = found["refused"];
                    return preview;
                }
                const auto version = std::make_shared<std::string>(found.at("version").get<std::string>());
                preview.shown["version"] = *version;
                *checked = version;
                preview.held = version;
                return preview;
            };
        }
        tool.callback = [host, name, context, checked, &skills](const json& args) -> json {
            auto params = context();
            params["args"] = args;
            // A range could resolve to a newer version than the one the card showed.
            if (const auto version = checked->lock()) params["args"]["version"] = *version;
            const auto skill = detail::trim(args.value("name", ""));
            if (name == "remove_skill" && skills.isLoaded(skill)) {
                return {{"status", "error"}, {"error", "Cannot remove a skill pinned by the user or the active role."}};
            }
            auto result = host->request(name, params);
            if (result.value("status", "") != "success") return result;
            if (name == "remove_skill") {
                result["unloaded_from_session"] = skills.unloadSkill(result.at("name").get<std::string>());
                skills.refresh();
            } else if (name == "install_skill" || name == "capture_skill") {
                skills.refresh();  // load_skill can be the next call
            } else if (name == "search_skill_hub") {
                for (auto& item : result.at("results")) {
                    item["installed"] = skills.skills().count(item.at("name").get<std::string>()) != 0;
                }
            }
            return result;
        };
        registry.registerTool(std::move(tool));
    };
    const ToolParameter name{"name", ToolParamType::STRING, true, "Bare skill name."};
    if (web) {
        registry.registerTool(skillTool(python, skills, context, std::move(cancelled), std::move(reportSaved)));
        add("search_skill_hub", "Search published GAIA skills. An empty query lists them all.",
            {{"query", ToolParamType::STRING, false, "Words in the name, description or tools."}});
        add("install_skill", "Install a verified skill in the user library. load_skill can open it right away.",
            {name, {"version", ToolParamType::STRING, false, "Version constraint. Default *."}});
    }
    add("capture_skill", "Save a skill from pasted SKILL.md text, a local folder, ZIP or URL after audit. "
                         "Code is not activated. load_skill can open it right away.",
        {{"source", ToolParamType::STRING, true, "Exact text, folder, ZIP or URL supplied by the user."},
         {"name", ToolParamType::STRING, false, "Optional local skill name."}});
    add("remove_skill", "Delete an installed skill from the user's library, including its files.", {name});
    return [host] { host->clear(); };
}
}  // namespace gaia
