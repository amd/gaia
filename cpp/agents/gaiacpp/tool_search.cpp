// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "tool_search.h"

#include "skill_packages.h"

#include <algorithm>
#include <cctype>
#include <set>
#include <sstream>
#include <vector>

#include <gaia/skill_library.h>

namespace gaia {

namespace {

constexpr size_t kToolHits = 5;
constexpr size_t kSkillHits = 3;
constexpr size_t kToolDocs = 2;

std::vector<std::string> words(const std::string& text) {
    static const std::set<std::string> skip = {"the", "and", "for", "with", "that", "this", "from", "you", "your",
                                               "can", "how", "use", "any", "are", "has", "have", "tool", "tools",
                                               "when", "what", "who", "its", "into", "not", "one", "all"};
    std::vector<std::string> out;
    std::string word;
    const auto flush = [&] {
        if (word.size() > 3 && word.back() == 's') word.pop_back();  // screenshots -> screenshot
        if (word.size() >= 3 && !skip.count(word)) out.push_back(word);
        word.clear();
    };
    for (unsigned char c : text) {
        if (std::isalnum(c)) {
            word += static_cast<char>(std::tolower(c));
        } else {
            flush();
        }
    }
    flush();
    return out;
}

// How many distinct query words `text` shares, a word in the name counting double.
int score(const std::set<std::string>& query, const std::string& name, const std::string& text) {
    std::set<std::string> inName;
    for (auto& w : words(name)) inName.insert(std::move(w));
    std::set<std::string> inText;
    for (auto& w : words(text)) inText.insert(std::move(w));
    int total = 0;
    for (const auto& q : query) {
        if (inName.count(q)) total += 2;
        else if (inText.count(q)) total += 1;
    }
    return total;
}

std::string formatDocs(const ToolInfo& tool) {
    std::ostringstream out;
    out << "[Tool docs: " << tool.name << "]\n" << tool.description;
    if (!tool.parameters.empty()) out << "\nParameters:";
    for (const auto& p : tool.parameters) {
        out << "\n- " << p.name << " (" << (p.type == ToolParamType::UNKNOWN ? "string" : paramTypeToString(p.type))
            << ", " << (p.required ? "required" : "optional") << ")";
        if (!p.description.empty()) out << ": " << p.description;
    }
    return out.str();
}

std::vector<std::pair<std::string, int>> top(const std::vector<std::pair<std::string, int>>& scored, size_t limit) {
    std::vector<std::pair<std::string, int>> hits;
    for (const auto& s : scored) {
        if (s.second > 0) hits.push_back(s);
    }
    std::sort(hits.begin(), hits.end(), [](const auto& a, const auto& b) {
        return a.second != b.second ? a.second > b.second : a.first < b.first;
    });
    if (hits.size() > limit) hits.resize(limit);
    return hits;
}

}  // namespace

json searchTools(const ToolRegistry& registry, const std::map<std::string, std::string>& skills,
                 const std::string& rawQuery, const std::vector<ToolInfo>& skillTools, bool compact) {
    std::string query;
    std::istringstream in(rawQuery);
    for (std::string w; in >> w;) query += (query.empty() ? "" : " ") + w;
    if (query.size() > kMaxToolSearchChars) query.resize(kMaxToolSearchChars);
    if (query.empty()) {
        return {{"status", "error"}, {"error", "Say what you want to do in `query`."}, {"executed", false}};
    }

    const auto queryWords = words(query);
    const std::set<std::string> wanted(queryWords.begin(), queryWords.end());

    std::vector<std::pair<std::string, int>> toolScores;
    std::map<std::string, const ToolInfo*> byName;
    const auto search = compact ? std::string{} : SkillLibrary::searchInstruction(registry);
    for (const auto& [name, tool] : registry.allTools()) {
        // Held-back tools stay searchable: hidden from the sent list is not off.
        if (!tool.enabled || tool.policy == ToolPolicy::DENY || registry.isWithheld(name) ||
            name == "search_tools" || name == "call_tool" || (name == "search_skill_hub" && search.empty())) continue;
        if (modifiesSkillLibrary(name) && !registry.canSuggestTool(name, json::object())) continue;
        // Connector names often differ only in short codes that words() omits.
        const bool exact = tool.mcpServer && (name == query || tool.mcpToolName == query);
        const int points = exact ? static_cast<int>(2 * wanted.size() + 1) : score(wanted, name, tool.description);
        toolScores.emplace_back(name, points);
        byName[name] = &tool;
    }
    const auto available = [&](const std::string& name, bool listed) {
        const auto* tool = registry.findTool(name);
        return tool && tool->listed == listed && tool->enabled && tool->policy != ToolPolicy::DENY &&
               !registry.isWithheld(name);
    };
    const bool throughCaller = available("call_tool", true);
    const bool directRunner = available("run_skill_tool", true);
    if (directRunner || (throughCaller && available("run_skill_tool", false))) {
        for (const auto& tool : skillTools) {
            if (!registry.offReason(tool.name.substr(tool.name.find('/') + 1)).empty()) continue;
            toolScores.emplace_back(tool.name, score(wanted, tool.name, tool.description));
            byName[tool.name] = &tool;
        }
    }
    std::vector<std::pair<std::string, int>> skillScores;
    for (const auto& [name, description] : skills) skillScores.emplace_back(name, score(wanted, name, description));

    const auto tools = top(toolScores, kToolHits);
    const auto skillHits = top(skillScores, kSkillHits);
    if (tools.empty() && skillHits.empty()) {
        return {{"status", "success"},
                {"tools", json::array()},
                {"skills", json::array()},
                {"message",
                 search.empty()
                     ? "Nothing matches. For a new skill see Settings > Abilities > Skills > Add skills."
                     : "Nothing matches. For a new skill " + search + "."}};
    }

    json toolNames = json::array();
    std::string docs;
    for (size_t i = 0; i < tools.size(); ++i) {
        toolNames.push_back(tools[i].first);
        if (i < kToolDocs) {
            docs += (docs.empty() ? "" : "\n\n") + formatDocs(*byName.at(tools[i].first));
        }
    }
    json skillList = json::array();
    for (const auto& [name, _] : skillHits) skillList.push_back({{"name", name}, {"description", skills.at(name)}});
    // A host can offer search without call_tool. Give the same route as load_skill
    // without adding an open skill's tools to the model's fixed list.
    std::string next = "Call listed tools directly.";
    if (directRunner && std::any_of(tools.begin(), tools.end(), [&](const auto& hit) {
            return std::any_of(skillTools.begin(), skillTools.end(),
                               [&](const ToolInfo& tool) { return tool.name == hit.first; });
        })) {
        next += " For a skill/tool name, call run_skill_tool with skill, tool and arguments.";
    }
    if (throughCaller) next += " For other tools outside the list, use call_tool(name, arguments).";
    if (!skillHits.empty() && available("load_skill", true)) next += " Call load_skill first for a skill.";
    return {{"status", "success"}, {"tools", toolNames}, {"skills", skillList}, {"docs", docs}, {"next_step", next}};
}

std::vector<ToolInfo> searchableSkillTools(const std::vector<std::pair<std::string, SkillTool>>& open) {
    std::vector<ToolInfo> out;
    for (const auto& [skill, tool] : open) {
        ToolInfo info;
        info.name = skill + "/" + tool.name;
        info.description = tool.description;
        info.parameters = declaredParameters(tool);
        out.push_back(std::move(info));
    }
    return out;
}

/// Run one held-back tool by name, through every check the direct call gets.
/// Always listed, so finding a tool never has to change the sent list mid-run.
ToolInfo callToolTool(ToolRegistry& registry) {
    ToolInfo info;
    info.name = "call_tool";
    info.description =
        "Run a tool outside your tool list that search_tools found or GAIA's note names, with its arguments. "
        "Every check a direct call gets applies, approval included.";
    info.parameters = {{"name", ToolParamType::STRING, true, "The tool's name, exactly as given."},
                       {"arguments", ToolParamType::OBJECT, true, "The arguments the tool takes, as an object."}};
    info.policy = ToolPolicy::ALLOW;
    info.usesWorkingFolder = false;
    info.callback = [&registry](const json& args) -> json {
        return registry.callHeldBackTool(args.value("name", ""), args.value("arguments", json::object()));
    };
    return info;
}

std::string toolHintLine(const ToolInfo& tool) {
    constexpr size_t kMaxChars = 160;
    std::string what = tool.description.substr(0, tool.description.find('\n'));
    // A sentence ends before a capital, so "e.g. a" and "report.pdf" don't end one.
    for (size_t at = what.find(". "); at != std::string::npos; at = what.find(". ", at + 1)) {
        if (at + 2 < what.size() && std::isupper(static_cast<unsigned char>(what[at + 2]))) {
            what.resize(at + 1);
            break;
        }
    }
    if (what.size() > kMaxChars) {
        size_t cut = what.rfind(' ', kMaxChars);
        what = what.substr(0, cut == std::string::npos ? 0 : cut) + "...";
    }
    return "- " + toolSignature(tool) + ": " + what;
}

std::vector<std::string> toolsForRequest(const std::vector<std::string>& candidates, const std::string& request) {
    // One leading segment of a tool name, at least five letters, that a word in
    // the request starts with. Longer segments win, so "screenshot" matching
    // take_screenshot does not also pull in every "take_*" tool on noise alone.
    const std::vector<std::string> wanted = words(request);
    std::vector<std::pair<std::string, size_t>> hits;
    for (const auto& name : candidates) {
        size_t best = 0;
        for (const auto& part : [&] {
                 std::vector<std::string> parts;
                 std::string cur;
                 for (char c : name) {
                     if (c == '_') {
                         parts.push_back(cur);
                         cur.clear();
                     } else cur += static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
                 }
                 parts.push_back(cur);
                 return parts;
             }()) {
            // "Write a poem" is no sign of write_clipboard: writing goes in the reply or a file.
            if (part.size() < 5 || part == "write") continue;
            for (const auto& w : wanted) {
                if (w.size() < 4) continue;  // "his" is no reason to offer get_generation_history.
                const bool prefix = w.size() >= part.size() ? w.compare(0, part.size(), part) == 0
                                                            : part.compare(0, w.size(), w) == 0;
                if (prefix) best = std::max(best, part.size());
            }
        }
        if (best >= 5) hits.emplace_back(name, best);
    }
    std::sort(hits.begin(), hits.end(), [](const auto& a, const auto& b) {
        return a.second != b.second ? a.second > b.second : a.first < b.first;
    });
    std::vector<std::string> picked;
    for (const auto& [name, width] : hits) {
        if (picked.size() >= 4) break;
        picked.push_back(name);
    }
    return picked;
}

ToolInfo searchToolsTool(const ToolRegistry& registry, std::function<std::map<std::string, std::string>()> skills,
                         std::function<int()> searchesThisTurn, std::function<std::vector<ToolInfo>()> skillTools,
                         std::function<bool()> compact) {
    ToolInfo info;
    info.name = "search_tools";
    info.description =
        "Call before saying you can't do something: finds any tool or skill. Tools it finds can be called on "
        "your next step. A skill it finds needs load_skill first.";
    info.parameters = {{"query", ToolParamType::STRING, true, "What you want to do, in plain words."}};
    info.policy = ToolPolicy::ALLOW;
    info.usesWorkingFolder = false;
    info.callback = [&registry, skills = std::move(skills), searchesThisTurn = std::move(searchesThisTurn),
                     skillTools = std::move(skillTools), compact = std::move(compact)](const json& args) -> json {
        if (searchesThisTurn && searchesThisTurn() >= kMaxToolSearches) {
            return {{"status", "error"},
                    {"error", "Searched " + std::to_string(kMaxToolSearches) +
                                  " times this turn. Use a tool from your list, or tell the user what is missing."},
                    {"executed", false}};
        }
        return searchTools(registry, skills ? skills() : std::map<std::string, std::string>{},
                           args.value("query", ""), skillTools ? skillTools() : std::vector<ToolInfo>{},
                           compact && compact());
    };
    return info;
}

}  // namespace gaia
