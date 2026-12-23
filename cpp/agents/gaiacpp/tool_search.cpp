// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "tool_search.h"

#include <algorithm>
#include <cctype>
#include <set>
#include <sstream>
#include <vector>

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

std::set<std::string> selectTurnTools(const ToolRegistry& registry, const std::string& request,
                                      bool expanding) {
    // Native equivalents of the Python flagship's FULL_CORE_TOOLS, plus desktop and planning.
    std::set<std::string> selected = {
        "search_tools", "call_tool", "read_tool_output", "request_user_input", "set_loop_state", "update_plan",
        "file_read", "file_write", "file_edit", "file_search", "bash_execute", "query_documents",
        "web_search", "web_fetch", "remember", "recall", "list_skills", "load_skill", "app_help",
        "pc_app", "mcp_gaia-computer_pc_find",
    };
    const auto terms = words(request.substr(0, kMaxToolSearchChars));
    const std::set<std::string> wanted(terms.begin(), terms.end());
    std::vector<std::pair<std::string, int>> scores;
    for (const auto& [name, tool] : registry.allTools()) {
        if (!tool.enabled || selected.count(name)) continue;
        // User-configured connectors must be discoverable even when the
        // request doesn't repeat their tool descriptions. They don't use
        // up a ranked slot. The registry still applies its policy at send.
        if (tool.listed && name.rfind("mcp_", 0) == 0) {
            selected.insert(name);
            continue;
        }
        const int relevance = score(wanted, name, tool.description);
        // Keep the cached tool prefix stable on follow-ups. Require evidence
        // equivalent to two name words, or a complete short tool name.
        // Explicit search_tools still finds weak description matches.
        if (expanding && relevance < 4) {
            const auto parts = words(name);
            if (parts.empty() || !std::all_of(parts.begin(), parts.end(),
                                              [&](const auto& part) { return wanted.count(part); })) continue;
        }
        scores.emplace_back(name, relevance);
    }
    for (const auto& hit : top(scores, kToolHits)) selected.insert(hit.first);
    return selected;
}

json searchTools(const ToolRegistry& registry, const std::map<std::string, std::string>& skills,
                 const std::string& rawQuery) {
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
    for (const auto& [name, tool] : registry.allTools()) {
        // Held-back tools stay searchable: hidden from the sent list is not off.
        if (!tool.enabled || name == "search_tools" || name == "call_tool") continue;
        toolScores.emplace_back(name, score(wanted, name, tool.description));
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
                 "Nothing matches. Tell the user this is not available. Asked for a new skill: say you "
                 "can't find or install skills, and they add one in Settings > Abilities > Skills > Add skills."}};
    }

    json toolNames = json::array();
    std::string docs;
    for (size_t i = 0; i < tools.size(); ++i) {
        toolNames.push_back(tools[i].first);
        if (i < kToolDocs) {
            docs += (docs.empty() ? "" : "\n\n") + formatDocs(*registry.findTool(tools[i].first));
        }
    }
    json skillList = json::array();
    for (const auto& [name, _] : skillHits) skillList.push_back({{"name", name}, {"description", skills.at(name)}});
    return {{"status", "success"},
            {"tools", toolNames},
            {"skills", skillList},
            {"docs", docs},
            // A held-back hit runs through call_tool, which keeps the sent list (and the
            // prompt cache behind it) unchanged for the rest of the run.
            {"next_step", "Call a tool above directly, or through call_tool when it is not in your tool list. "
                          "Call load_skill first for a skill."}};
}

/// Run one held-back tool by name, through every check the direct call gets.
/// Always listed, so finding a tool never has to change the sent list mid-run.
ToolInfo callToolTool(ToolRegistry& registry, const std::set<std::string>* deferred) {
    ToolInfo info;
    info.name = "call_tool";
    info.description =
        "Run a tool that search_tools found but that is not in your tool list, by name, with its arguments. "
        "Every check a direct call gets applies, approval included.";
    info.parameters = {{"name", ToolParamType::STRING, true, "The tool's name, as search_tools returned it."},
                       {"arguments", ToolParamType::OBJECT, true, "The arguments the tool takes, as an object."}};
    info.policy = ToolPolicy::ALLOW;
    info.usesWorkingFolder = false;
    info.callback = [&registry, deferred](const json& args) -> json {
        const auto name = args.value("name", "");
        const auto arguments = args.value("arguments", json::object());
        // The projection can hide a normally listed tool. Only exact search
        // hits get this route. executeTool rechecks enabled state and approval.
        if (deferred && deferred->count(name)) return registry.executeTool(name, arguments);
        return registry.callHeldBackTool(name, arguments);
    };
    return info;
}

std::vector<std::string> startingToolSet(ToolRegistry& registry, const std::string& firstRequest) {
    // One leading segment of a tool name, at least five letters, that a word in
    // the request starts with. Longer segments win, so "screenshot" matching
    // take_screenshot does not also pull in every "take_*" tool on noise alone.
    const std::vector<std::string> wanted = words(firstRequest);
    std::vector<std::pair<std::string, size_t>> hits;
    for (const auto& [name, tool] : registry.allTools()) {
        if (!tool.enabled || tool.listed || name == "search_tools" || name == "call_tool") continue;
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
            if (part.size() < 5) continue;
            for (const auto& w : wanted) {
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
        if (registry.setListed(name, true)) picked.push_back(name);
    }
    return picked;
}

ToolInfo searchToolsTool(const ToolRegistry& registry, std::function<std::map<std::string, std::string>()> skills,
                         std::function<int()> searchesThisTurn) {
    ToolInfo info;
    info.name = "search_tools";
    info.description =
        "Call before saying you can't do something: finds any tool or skill. Tools it finds can be called on "
        "your next step. A skill it finds needs load_skill first.";
    info.parameters = {{"query", ToolParamType::STRING, true, "What you want to do, in plain words."}};
    info.policy = ToolPolicy::ALLOW;
    info.usesWorkingFolder = false;
    info.callback = [&registry, skills = std::move(skills), searchesThisTurn = std::move(searchesThisTurn)](
                        const json& args) -> json {
        if (searchesThisTurn && searchesThisTurn() >= kMaxToolSearches) {
            return {{"status", "error"},
                    {"error", "Searched " + std::to_string(kMaxToolSearches) +
                                  " times this turn. Use a tool from your list, or tell the user what is missing."},
                    {"executed", false}};
        }
        return searchTools(registry, skills ? skills() : std::map<std::string, std::string>{},
                           args.value("query", ""));
    };
    return info;
}

}  // namespace gaia
