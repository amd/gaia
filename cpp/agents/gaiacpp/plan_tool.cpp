// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "plan_tool.h"

#include <string>

namespace gaia {

namespace {

json refusal(const std::string& error) {
    return {{"status", "error"}, {"error", error}, {"executed", false}, {"has_errors", true}};
}

std::string trimmed(const std::string& s) {
    const char* space = " \t\r\n";
    const size_t start = s.find_first_not_of(space);
    if (start == std::string::npos) return "";
    return s.substr(start, s.find_last_not_of(space) - start + 1);
}

size_t characters(const std::string& s) {
    size_t n = 0;
    for (unsigned char c : s) n += (c & 0xC0) != 0x80;
    return n;
}

std::string shown(const json& value) {
    std::string text = value.dump();
    if (text.size() > 80) text = text.substr(0, 80) + "...";
    return text;
}

json checkPlan(const json& args) {
    if (!args.is_object() || !args.contains("items") || !args["items"].is_array()) {
        return refusal("items must be a list of stages, got " +
                       (args.is_object() && args.contains("items") ? shown(args["items"]) : std::string("none")));
    }
    const json& items = args["items"];
    if (items.empty() || items.size() > kPlanMaxItems) {
        return refusal("items needs 1 to " + std::to_string(kPlanMaxItems) + " stages, got " +
                       std::to_string(items.size()));
    }
    int inProgress = 0;
    for (size_t i = 0; i < items.size(); ++i) {
        const json& item = items[i];
        const std::string which = "stage " + std::to_string(i + 1);
        if (!item.is_object() || !item.contains("content") || !item["content"].is_string()) {
            return refusal(which + " must be {\"content\": \"<short line>\", \"status\": \"pending\"}, got " +
                           shown(item));
        }
        const std::string content = trimmed(item["content"].get<std::string>());
        if (content.empty()) return refusal(which + " has empty content");
        if (characters(content) > kPlanMaxItemChars) {
            return refusal(which + " is " + std::to_string(characters(content)) + " characters, more than " +
                           std::to_string(kPlanMaxItemChars) + ": say it in fewer words");
        }
        const std::string status =
            item.contains("status") && item["status"].is_string() ? item["status"].get<std::string>() : "";
        if (status != "pending" && status != "in_progress" && status != "completed") {
            return refusal(which + " status must be pending, in_progress or completed, got " +
                           (item.contains("status") ? shown(item["status"]) : std::string("none")));
        }
        inProgress += status == "in_progress";
    }
    if (inProgress > 1) {
        return refusal("at most one stage can be in_progress, got " + std::to_string(inProgress));
    }
    return {{"status", "success"}, {"message", "The user sees the plan."}};
}

}  // namespace

ToolInfo updatePlanTool() {
    ToolInfo info;
    info.name = "update_plan";
    info.description =
        "Show the user the stages of a task that will take several tool calls, and tick them off. Send the whole "
        "list each time: 2 to 5 short stages in plain words (what you are finding out or doing, not which tool "
        "you call), each pending, in_progress or completed. Send it with the next stage's first tool call, never "
        "alone; the final answer closes the last stage.";
    info.policy = ToolPolicy::ALLOW;
    ToolParameter items;
    items.name = "items";
    items.type = ToolParamType::ARRAY;
    items.required = true;
    items.description =
        "The whole list, each {\"content\": \"<stage in plain words>\", \"status\": \"pending\" | "
        "\"in_progress\" | \"completed\"}.";
    items.schema = {
        {"type", "array"},
        {"items",
         {{"type", "object"},
          {"properties",
           {{"content", {{"type", "string"}}},
            {"status", {{"type", "string"}, {"enum", json::array({"pending", "in_progress", "completed"})}}}}},
          {"required", json::array({"content", "status"})}}}};
    info.parameters = {items};
    info.callback = checkPlan;
    return info;
}

}  // namespace gaia
