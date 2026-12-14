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
        if (!tool.enabled || name == "search_tools") continue;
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
                {"message", "Nothing matches. Tell the user this is not available."}};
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
            {"next_step", "Call a tool above directly. Call load_skill first for a skill."}};
}

ToolInfo searchToolsTool(ToolRegistry& registry, std::function<std::map<std::string, std::string>()> skills,
                         std::function<int()> searchesThisTurn, std::function<void()> onRevealed) {
    ToolInfo info;
    info.name = "search_tools";
    info.description =
        "Call before saying you can't do something: finds any tool or skill. Tools it finds can be called on "
        "your next step. A skill it finds needs load_skill first.";
    info.parameters = {{"query", ToolParamType::STRING, true, "What you want to do, in plain words."}};
    info.policy = ToolPolicy::ALLOW;
    info.usesWorkingFolder = false;
    info.callback = [&registry, skills = std::move(skills), searchesThisTurn = std::move(searchesThisTurn),
                     onRevealed = std::move(onRevealed)](const json& args) -> json {
        if (searchesThisTurn && searchesThisTurn() >= kMaxToolSearches) {
            return {{"status", "error"},
                    {"error", "Searched " + std::to_string(kMaxToolSearches) +
                                  " times this turn. Use a tool from your list, or tell the user what is missing."},
                    {"executed", false}};
        }
        json found = searchTools(registry, skills ? skills() : std::map<std::string, std::string>{},
                                 args.value("query", ""));
        bool changed = false;
        // Only the hits whose docs the model was just shown: listing a weak match would change
        // the prompt, and the model server would re-read the whole chat for a tool nobody wanted.
        if (found.contains("tools")) {
            size_t shown = 0;
            for (const auto& name : found["tools"]) {
                if (shown++ >= kToolDocs) break;
                changed = registry.reveal(name.get<std::string>()) || changed;
            }
        }
        if (changed && onRevealed) onRevealed();
        return found;
    };
    return info;
}

}  // namespace gaia
