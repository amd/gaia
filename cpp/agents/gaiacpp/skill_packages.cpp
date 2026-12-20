// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "skill_packages.h"
#include "python_service.h"
#include "text_util.h"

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
        tool.policy = modifiesSkillLibrary(name) ? ToolPolicy::CONFIRM : ToolPolicy::ALLOW;
        tool.allowAlways = false;
        tool.atomic = true;
        tool.callback = [host, name, context, &skills](const json& args) -> json {
            auto params = context();
            params["args"] = args;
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
