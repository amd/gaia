// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "skill_packages.h"
#include "embedded_skills.h"
#include "python_service.h"
#include <gaia/security.h>
#include "text_util.h"

#include <algorithm>
#include <filesystem>

namespace gaia {

std::function<void()> registerSkillPackages(ToolRegistry& registry, SkillLibrary& skills, bool web,
                                             std::function<json()> context) {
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
        tool.policy = (modifiesSkillLibrary(name) || name == "run_skill_tool") ? ToolPolicy::CONFIRM : ToolPolicy::ALLOW;
        tool.allowAlways = false;
        tool.atomic = true;
        tool.callback = [host, python, name, context, &skills](const json& args) -> json {
            auto params = context();
            params["args"] = args;
            if (name == "run_skill_tool") {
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
                // Skill code must not share a process with package management
                // or a different invocation, even within the same chat.
                PythonService invocation(python, "gaia.skill_service");
                return invocation.request(name, params);
            }
            const auto skill = detail::trim(args.value("name", ""));
            if (name == "remove_skill" && skills.isLoaded(skill)) {
                return {{"status", "error"}, {"error", "Cannot remove a skill pinned by the user or the active role."}};
            }
            auto result = host->request(name, params);
            if (result.value("status", "") != "success") return result;
            if (name == "remove_skill") {
                result["unloaded_from_session"] = skills.unloadSkill(result.at("name").get<std::string>());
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
        add("run_skill_tool", "Run a declared Python tool of an open, trusted skill with explicit approval. "
                              "Use the exact tool name and parameters from load_skill.",
            {{"skill", ToolParamType::STRING, true, "Installed skill name."},
             {"tool", ToolParamType::STRING, true, "Declared tool name without the skill prefix."},
             {"arguments", ToolParamType::OBJECT, true, "Named parameters as a JSON object."}});
        add("search_skill_hub", "Search the public GAIA skill catalog. An empty query lists published skills.",
            {{"query", ToolParamType::STRING, false, "Words in the name, description or tools."}});
        add("install_skill", "Install a verified Hub skill in the user library. Check list_skills next turn.",
            {name, {"version", ToolParamType::STRING, false, "Version constraint. Default *."}});
    }
    add("capture_skill", "Save a skill from pasted SKILL.md text, a local folder, ZIP or URL after audit. "
                         "Code is not activated. Check list_skills next turn.",
        {{"source", ToolParamType::STRING, true, "Exact text, folder, ZIP or URL supplied by the user."},
         {"name", ToolParamType::STRING, false, "Optional local skill name."}});
    add("remove_skill", "Delete an installed skill from the user's library, including its files.", {name});
    return [host] { host->clear(); };
}
}  // namespace gaia
