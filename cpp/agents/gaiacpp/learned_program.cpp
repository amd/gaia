// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia_agent.h"

#include <algorithm>
#include <set>
#include <sstream>

namespace gaia {
namespace {
bool identifier(const std::string& s) {
    return !s.empty() && s.size() <= 32 && s.front() >= 'a' && s.front() <= 'z' &&
           s.find_first_not_of("abcdefghijklmnopqrstuvwxyz_0123456789") == std::string::npos;
}

// A loop-free stack language. Each operand and intermediate is bounded, so
// even multiplying two endpoints fits int64. No calls, literals or host access.
using Value = std::int64_t;
constexpr Value limit = 1000000000;
std::optional<Value> integer(const json& v) {
    if (!v.is_number_integer() || (v.is_number_unsigned() && v.get<std::uint64_t>() > limit)) return {};
    const auto n = v.get<Value>();
    if (n < -limit || n > limit) return {};
    return n;
}

std::optional<Value> evaluate(const std::string& source, const json& inputs) {
    if (!inputs.is_object() || inputs.empty() || inputs.size() > 8 ||
        source.empty() || source.size() > 192 ||
        source.find_first_not_of("abcdefghijklmnopqrstuvwxyz_0123456789 +-*") != std::string::npos) return {};
    std::istringstream stream(source);
    std::set<std::string> used;
    std::vector<Value> stack;
    int count = 0;
    for (std::string op; stream >> op;) {
        if (++count > 32) return {};
        if (identifier(op)) {
            if (!inputs.contains(op)) return {};
            auto value = integer(inputs.at(op));
            if (!value) return {};
            used.insert(op);
            stack.push_back(*value);
        } else {
            if (stack.size() < 2 || (op != "+" && op != "-" && op != "*")) return {};
            const auto b = stack.back();
            stack.pop_back();
            auto& a = stack.back();
            a = op == "+" ? a + b : op == "-" ? a - b : a * b;
            if (a < -limit || a > limit) return {};
        }
    }
    if (count < 3 || stack.size() != 1 || used.size() != inputs.size()) return {};
    return stack.back();
}

std::string field(const json& args, const char* key) {
    return args.contains(key) && args.at(key).is_string() ? args.at(key).get<std::string>() : "";
}
}  // namespace

std::string GaiaAgent::programCard(const json& args) const {
    const auto name = field(args, "name"), version = field(args, "version"), action = field(args, "action");
    if (!promptLive() || !identifier(name) || version.empty()) return {};
    const auto rows = memory_->learnedPrograms(promptScope("programs"), name, *experienceEpoch_);
    if (version != (rows.empty() ? "0" : field(rows.front(), "version"))) return {};
    const std::string old = rows.empty() ? "" : field(rows.front(), "code");
    const auto title = "Local calculation " + name + " (v" + version + ")";
    if (action == "remove" && !old.empty() && args.size() == 3)
        return "Remove " + title + "? Previous code stays in local history.\n" + old;
    const auto code = field(args, "code");
    if (action != "save" || args.size() != 5 || !args.contains("tests") || code == old) return {};
    const auto& tests = args.at("tests");
    if (!tests.is_array() || tests.size() != 2) return {};
    for (const auto& test : tests) {
        if (test.size() != 2 || !test.contains("inputs") || !test.contains("expected")) return {};
        auto value = evaluate(code, test.at("inputs"));
        if (!value || integer(test.at("expected")) != value) return {};
    }
    if (tests[0].at("inputs") == tests[1].at("inputs")) return {};
    return "Save " + title + "? Local integer operations only.\nPrevious: " + old +
           "\nNew: " + code + "\nTwo passing examples: " + tests.dump();
}

void GaiaAgent::registerProgramTools() {
    ToolInfo run;
    run.name = "learned_tool";
    run.description = "List learned calculations, inspect one by name, or run its current version with fresh inputs.";
    run.parameters = {{"name", ToolParamType::STRING, false, "Local calculation"},
                      {"inputs", ToolParamType::OBJECT, false, "All named integer inputs"},
                      {"version", ToolParamType::STRING, false, "Required to run"}};
    run.policy = ToolPolicy::ALLOW;
    run.usesWorkingFolder = false;
    run.callback = [this](const json& args) -> json {
        if (!promptLive()) return {{"error", "Learning unavailable."}};
        const auto name = field(args, "name");
        if (!args.empty() && !identifier(name)) return {{"error", "Provide a valid calculation name."}};
        const auto rows = memory_->learnedPrograms(promptScope("programs"), name, *experienceEpoch_);
        if (args.empty()) return {{"recent", rows}};
        if (args.size() == 1) return {{"history", rows}, {"version", rows.empty() ? "0" : field(rows.front(), "version")}};
        if (args.size() != 3 || !args.contains("inputs") || rows.empty() || rows.front().at("removed") == true ||
            field(args, "version") != field(rows.front(), "version"))
            return {{"error", "Inspect the current version before running a calculation."}};
        const auto value = evaluate(field(rows.front(), "code"), args.at("inputs"));
        if (!value) return {{"error", "Check input names, integer types and range."}};
        return {{"name", name}, {"version", args.at("version")}, {"result", *value}};
    };
    toolRegistry().registerTool(std::move(run));

    ToolInfo edit;
    edit.name = "edit_learned_tool";
    edit.description = "Propose a reusable calculation after repeated work. User reviews every save or removal.";
    edit.parameters = {{"name", ToolParamType::STRING, true, "Lowercase identifier"},
                       {"version", ToolParamType::STRING, true, "Current version, 0 for new"},
                       {"action", ToolParamType::STRING, true, "save or remove"},
                       {"code", ToolParamType::STRING, false, "Postfix integers, e.g. start received + sent -"},
                       {"tests", ToolParamType::ARRAY, false, "For save, two distinct {inputs,expected} examples"}};
    edit.policy = ToolPolicy::CONFIRM;
    edit.atomic = true;
    edit.allowAlways = false;
    edit.usesWorkingFolder = false;
    edit.callback = [this](const json& args) -> json {
        std::string shown;
        {
            std::lock_guard<std::mutex> lock(shownCardsMu_);
            shown.swap(shownPromptCard_);
        }
        if (shown.empty() || shown != programCard(args)) return {{"error", "Reviewed program no longer matches."}};
        const auto name = field(args, "name");
        if (!memory_->reviseProgram(promptScope("programs"), name, field(args, "version"), field(args, "code"),
                                    memorySessionId_, *experienceEpoch_))
            return {{"error", "Stale program or session. Inspect again."}};
        const auto head = memory_->learnedPrograms(promptScope("programs"), name, *experienceEpoch_);
        if (head.empty() || field(head.front(), "code") != field(args, "code"))
            return {{"error", "Saved, then changed or erased. Inspect again."}};
        json result = {{"status", "success"}, {"name", name}, {"action", args.at("action")},
                       {"version", head.front().at("version")}};
        if (args.at("action") == "save") {
            result["tests_passed"] = 2;
            result["verification"] = "Both supplied examples ran and passed. No need to repeat them.";
        }
        return result;
    };
    toolRegistry().registerTool(std::move(edit));
}
}  // namespace gaia
