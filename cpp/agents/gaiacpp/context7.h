// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
#pragma once

#include <gaia/tool_registry.h>
#include "text_util.h"

#include <algorithm>
#include <sstream>
#include <stdexcept>
#include <string>
#include <tuple>

namespace gaia::context7 {

inline bool validId(const std::string& id) {
    if (id.empty() || id.front() != '/' || id.size() > 512) return false;
    size_t segments = 0;
    for (size_t i = 1; i <= id.size();) {
        const auto end = id.find('/', i);
        const auto part = id.substr(i, end - i);
        if (part.empty() || part == "." || part == ".." ||
            part.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-.@") != std::string::npos)
            return false;
        ++segments;
        if (end == std::string::npos) break;
        i = end + 1;
    }
    return segments == 2 || segments == 3;
}

// Match the historical Context7Service ranking in gaia/mcp/external_services.py.
// Only an identifier is forwarded to the next connector call, never the prose.
inline std::string resolve(const std::string& library, const std::string& text) {
    auto normalize = [](const std::string& name) {
        std::string out;
        for (char c : name) {
            if (c != '-' && c != '.' && c != ' ') out += c >= 'A' && c <= 'Z' ? char(c + 32) : c;
        }
        return out;
    };
    const auto wanted = normalize(library);
    std::string title, id, best;
    double score = 0;
    bool versions = false;
    std::tuple<int, bool, double> rank;
    auto consider = [&] {
        if (!validId(id)) return;
        const int match = title == wanted ? 2 : title.find(wanted) != std::string::npos ? 1 : 0;
        const auto candidate = std::make_tuple(match, match && versions, score);
        if (best.empty() || candidate > rank) {
            best = id;
            rank = candidate;
        }
    };
    std::istringstream input(text);
    std::string line;
    while (std::getline(input, line)) {
        line = detail::trim(line);
        if (line.rfind("----------", 0) == 0) {
            consider();
            id.clear();
            title.clear();
            versions = false;
            score = 0;
            continue;
        }
        const auto colon = line.find(':');
        if (colon == std::string::npos) continue;
        auto key = line.substr(0, colon);
        if (key.rfind("- ", 0) == 0) key.erase(0, 2);
        const auto value = detail::trim(line.substr(colon + 1));
        if (key == "Title") title = normalize(value);
        if (key == "Context7-compatible library ID" || key == "Context7-compatible Library ID" || key == "Library ID")
            id = value;
        if (key == "Versions") versions = !value.empty();
        if (key == "Benchmark Score") {
            std::istringstream number(value);
            if (!(number >> score) || score < 0 || score > 100) score = 0;
        }
    }
    consider();
    if (best.empty()) throw std::runtime_error("Context7 returned no valid library ID. Provide an exact /owner/project ID.");
    return best;
}

inline const ToolInfo* endpoint(const ToolRegistry& tools, const std::string& name) {
    const auto* tool = tools.findTool("mcp_context7_" + name);
    if (!tool || tool->mcpServer != "context7" || tool->mcpToolName != name || !tool->enabled ||
        tool->policy == ToolPolicy::DENY || tools.isWithheld(tool->name)) return nullptr;
    return tool;
}

inline constexpr const char* kSearchEndpoints[] = {
    "mcp_context7_resolve-library-id", "mcp_context7_query-docs", "mcp_context7_get-library-docs"};

inline void registerSearch(ToolRegistry& tools, bool hideEndpoints = false) {
    // The wrapper still executes through the registry and its permission
    // checks. Only the high-level search belongs in a fast session's prompt.
    if (hideEndpoints) {
        for (const auto* name : kSearchEndpoints) {
            if (tools.hasTool(name)) tools.setListed(name, false);
        }
    }
    if (tools.hasTool("search_documentation")) return;
    const bool modern = endpoint(tools, "query-docs") != nullptr;
    if (!modern && !endpoint(tools, "get-library-docs")) return;

    ToolInfo search;
    search.name = "search_documentation";
    search.description = "Search Context7 library documentation and code examples by topic.";
    search.parameters = {{"library", ToolParamType::STRING, true, "Library name or Context7 /owner/project ID."},
                         {"query", ToolParamType::STRING, true, "Documentation topic or question."}};
    search.usesWorkingFolder = false;
    search.atomic = true;
    search.policy = tools.defaultPolicy();
    search.callback = [&tools, modern](const json& args) -> json {
        struct Refused { json result; };
        try {
            const auto library = detail::trim(args.at("library").get<std::string>());
            const auto query = detail::trim(args.at("query").get<std::string>());
            if (library.empty() || query.empty()) throw std::invalid_argument("Provide a library and a query.");
            auto call = [&](const std::string& name, const json& params) {
                const auto* tool = endpoint(tools, name);
                if (!tool) throw std::runtime_error("Context7 " + name + " is unavailable.");
                // Run both operations through the registry. A granted resolver
                // does not grant access to the documentation endpoint.
                const auto result = tools.executeTool(tool->name, params);
                if (result.contains("error")) throw Refused{result};
                const auto text = result.value("content", "");
                if (detail::trim(text).empty()) throw std::runtime_error("Context7 returned no text for " + name + ".");
                return text;
            };
            auto id = library;
            if (library.front() != '/') {
                json params{{"libraryName", library}};
                const auto* resolver = endpoint(tools, "resolve-library-id");
                if (resolver && std::any_of(resolver->parameters.begin(), resolver->parameters.end(),
                                            [](const auto& p) { return p.name == "query"; })) params["query"] = query;
                id = resolve(library, call("resolve-library-id", params));
            }
            if (!validId(id)) throw std::invalid_argument("Use a Context7 ID like /owner/project.");
            const auto docs = modern ? call("query-docs", {{"libraryId", id}, {"query", query}})
                                     : call("get-library-docs", {{"context7CompatibleLibraryID", id}, {"topic", query}});
            return {{"status", "success"}, {"success", true}, {"library_id", id}, {"documentation", docs}};
        } catch (Refused& refused) {
            refused.result["success"] = false;
            if (!refused.result.contains("status")) refused.result["status"] = "error";
            return std::move(refused.result);
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"success", false}, {"error", e.what()}};
        }
    };
    tools.registerTool(std::move(search));
}

} // namespace gaia::context7
