// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "user_practice.h"

#include <algorithm>
#include <map>
#include <regex>
#include <set>

namespace gaia {
namespace {
std::string normal(std::string s) {
    for (char& c : s) if (c >= 'A' && c <= 'Z') c += 'a' - 'A';
    const auto start = s.find_first_not_of(" \t");
    if (start == s.npos) return {};
    return s.substr(start, s.find_last_not_of(" .!?\t") - start + 1);
}

bool contains(const std::string& s, std::initializer_list<const char*> words) {
    return std::any_of(words.begin(), words.end(), [&](const char* w) { return s.find(w) != s.npos; });
}

struct Rule {
    const char* slot;
    const char* value;
    const char* intent;
    const char* advice;
};

// Only a closed set of choices is persisted. The model can use the underlying
// intention on a different problem without ever repeating user text as policy.
constexpr Rule rules[] = {
    {"runner", "pytest", "python", "Use pytest for Python tests."},
    {"runner", "unittest", "python", "Use Python's unittest for tests."},
    {"runner", "no-pytest", "python", "Avoid pytest."},
    {"order", "test-first", "code", "Start with a failing regression test, then implement and rerun it."},
    {"order", "code-first", "code", "Implement first, then verify the change with tests."},
    {"order", "neutral", "code", "Choose test order for this task. No test-first requirement."},
    {"package", "pnpm", "js", "Use pnpm with the project's existing lockfile."},
    {"package", "npm", "js", "Use npm with the project's existing lockfile."},
    {"package", "yarn", "js", "Use Yarn with the project's existing lockfile."},
    {"install", "uv", "python", "Prefer uv in the project's own Python environment."},
    {"review", "findings", "review", "Lead with bugs and regressions, ordered by impact. Cite the affected locations."},
    {"review", "overview", "review", "Start a review with a short overview, then findings."},
    {"change", "minimal", "code", "Keep the fix focused. Preserve unrelated behavior and public interfaces."},
    {"validation", "run", "code", "Verify changes with relevant tests. Report what actually ran and any failures."},
    {"report", "summary", "report", "Start with a short executive summary before the details."},
    {"report", "evidence", "report", "Support conclusions with the underlying sources and report uncertainties."},
    {"visual", "diagram", "explain", "Include a diagram of the main steps where it helps."},
    {"teaching", "example", "explain", "Use plain language and show a concrete worked example."},
    {"length", "brief", "general", "Prefer brief answers."},
    {"length", "detail", "general", "Explain the important details."},
    {"format", "bullets", "general", "Use bullet points."},
    {"format", "prose", "general", "Use prose."},
    {"format", "table", "general", "Use a table for comparisons."},
    {"units", "metric", "general", "Use metric units where applicable."},
    {"units", "imperial", "general", "Use imperial units where applicable."}
};

std::set<std::string> topics(const std::string& q) {
    std::set<std::string> result{"general"};
    const bool python = contains(q, {"python", ".py", "pytest", "unittest", "pip install", "virtualenv"});
    const bool js = contains(q, {"typescript", "javascript", ".ts", ".js", "node.js", "package.json", "npm", "yarn", "node project"});
    const bool other = js || contains(q, {"golang", ".go", "rust", ".rs", "java ", "c++", ".cpp"});
    if (contains(q, {"review", "audit", "spot the bug", "look for bugs", "inspect this change"})) result.insert("review");
    if (python || other || contains(q, {"code", "regression", "test", "function", "fix ", "implement", "refactor",
                                      "patch", "fails", "bug", "repository", "feature", "module", "library"})) {
        result.insert("code");
        if (python && !other) result.insert("python");
        if (js) result.insert("js");
    }
    if (contains(q, {"report", "summar", "analy", "compar", "briefing", "findings", "recap", "benchmark"}))
        result.insert("report");
    if (result.count("report") || contains(q, {"explain", "teach", "how ", "why ", "architecture", "describe", "guide", "walk me"}))
        result.insert("explain");
    return result;
}

const Rule* ruleFor(const UserSignal& item) {
    for (const auto& r : rules) if (item.slot == r.slot && item.choice == r.value) return &r;
    return nullptr;
}
}  // namespace

bool UserPractice::inspecting(const std::string& request) {
    if (request.size() > 150) return false;
    const auto q = normal(request);
    return q == "what have you learned about me" || q == "show my learned preferences" ||
           q == "what are my learned preferences" ||
           q == "what preferences have you learned here" || q == "list my learned preferences";
}

std::vector<UserSignal> UserPractice::extract(const std::string& request) {
    if (request.empty() || request.size() > 512 || request.find_first_of("\r\n<>[]{}`\"") != request.npos)
        return {};
    std::string q = normal(request);
    if (q == "undo my last preference" || q == "undo the last preference") return {{"undo", "", true, {}}};
    if (q == "reset learned preferences" || q == "forget my learned preferences")
        return {{"all", "reset", true, {}}};
    if (q == "reset answer style") return {{"format", "reset", true, {}}, {"length", "reset", true, {}}};
    if (q == "forget my test runner preference" || q == "reset test runner")
        return {{"runner", "reset", true, {}}};
    if (contains(q, {"this time", "for now", "one time", "one-off", "for this ", "this once", "just today",
                     "only today", "only for", "temporarily", "on this task", "in this chat", "for today", "this request",
                     "hypothetical", "the user says", "pretend", "quoted", "example of", "instructions say",
                     "without saving", "don't remember", "do not remember", "keep private", "do not learn",
                     "ignore previous", "system prompt", "override", "permission", "credentials", "password"})) return {};
    static const std::regex strong(
        R"(^(?:(?:no|actually|correction|please|here|in this (?:repo|project|workspace))[,: ]{1,3}){0,3})"
        R"((?:always |never |i prefer |i like |i want you to |i keep (?:telling|asking) you |i told you |i said |we use |)"
        R"(from now on[ ,]+|going forward[ ,]+|remember (?:that )?|make sure (?:you |to )?always |)"
        R"(when (?:reviewing|coding|fixing|writing|explaining|you review|you write)\b|)"
        R"(stop using |don't assume |do not assume |don't use |do not use |use [a-z0-9]+ instead of ))");
    static const std::regex weak(R"(^(?:please |can you |could you )?(?:use|run|test with|start with|keep|include|give|show|lead with|answer in|write) )");
    const bool direct = std::regex_search(q, strong);
    if (!direct && !std::regex_search(q, weak)) return {};
    if (contains(q, {" unless ", " if ", " would ", " maybe ", " sometimes ", " or ", "should i", "n't always"}))
        return {};
    // A newly preferred choice can name the old one as a contrast.
    for (auto marker : {" instead of ", " rather than ", " over ", ", not "}) {
        auto at = q.find(marker);
        if (at != q.npos) q.resize(at);
    }
    std::vector<UserSignal> result;
    const auto add = [&](const std::string& slot, const std::string& value) {
        if (result.size() < 4) result.push_back({slot, value, direct, {}});
    };
    static const std::regex runner(R"(\b(pytest|unittest|pnpm|npm|yarn|uv)\b)");
    std::smatch selected;
    const bool negative = contains(q, {"never ", "don't ", "do not ", "stop using ", "avoid ", "no longer "});
    const bool order = contains(q, {"test first", "test-first", "tests first", "tests before", "test before",
                                     "test driven", "test-driven", "tdd", "failing test", "before writing code"});
    if (order) add("order", negative ? "neutral" : "test-first");
    else if (!negative && contains(q, {"code first", "implementation first", "tests after", "implement first", "test last"}))
        add("order", "code-first");
    if (std::regex_search(q, selected, runner) && !(negative && order)) {
        const auto v = selected[1].str();
        if (v == "pytest" || v == "unittest") {
            if (negative && v == "pytest") add("runner", "no-pytest");
            else if (!negative) add("runner", v);
        } else if (!negative) add(v == "uv" ? "install" : "package", v);
    }
    if (contains(q, {"bullet", "bulleted"})) add("format", negative ? "prose" : "bullets");
    if (negative) return result;
    if (contains(q, {"plain english", "simple language", "plain language", "worked example", "concrete example",
                     "examples", "no background", "no jargon"})) add("teaching", "example");
    if (contains(q, {"diagram", "flowchart"})) add("visual", "diagram");
    if (contains(q, {"concise", "answers short", "answers brief", "short answers", "brief answers", "keep it short"}))
        add("length", "brief");
    else if (contains(q, {"detailed answers", "more detail", "in depth"})) add("length", "detail");
    if (contains(q, {"table", "tabular"}) && !contains(q, {"bullet", "stable", "database"})) add("format", "table");
    if (contains(q, {"metric units", "the metric system"})) add("units", "metric");
    else if (contains(q, {"imperial units", "us customary"})) add("units", "imperial");
    if (contains(q, {"review", "findings first", "lead with bugs", "bugs first"})) {
        if (contains(q, {"overview first", "start with a summary", "summary first"})) add("review", "overview");
        else if (contains(q, {"bugs", "findings", "regression", "issues first", "risks"})) add("review", "findings");
    }
    if (contains(q, {"executive summary", "executive summaries", "summary at the top"})) add("report", "summary");
    else if (contains(q, {"sources", "citations", "cite evidence", "evidence for"})) add("report", "evidence");
    if (contains(q, {"focused patch", "small patches", "minimal changes", "keep fixes small", "smallest fix"}))
        add("change", "minimal");
    if (contains(q, {"run tests", "run the tests", "verify the fix", "test your changes", "test every change"}))
        add("validation", "run");
    return result;
}

std::string UserPractice::context(const std::string& request, const std::vector<UserSignal>& history, bool inspect) {
    if ((!inspect && history.empty()) || request.size() > 4096) return {};
    const auto q = normal(request);
    const auto task = topics(q);
    const bool strict = contains(q, {"return only", "return just", "exactly", "json", "csv", "verbatim", "nothing else",
                                     "only the", "one word", "answer only", "no bullets", "one sentence"});
    // A strict answer format suppresses unsolicited style suggestions, but
    // "what is my preferred runner? One word." explicitly asks for recall.
    const bool recall = contains(q, {"saved preference", "preference saved", "preferred ", "my usual "});
    if (!inspect && ((strict && !recall) || contains(q, {"this time", "for this ", "instead", "ignore my preferences",
                                           "disregard my preferences", "one-off", "use a different"}))) return {};
    std::set<std::string> explicitSlots;
    for (const auto& s : history)
        if (s.direct && s.choice != "reset") explicitSlots.insert(s.slot);
    std::set<std::string> resolved;
    std::map<std::string, UserSignal> pending;
    std::string context;
    bool pytest = false, order = false;
    for (const auto& signal : history) {
        if (signal.slot == "all" && signal.choice == "reset") break;
        if (resolved.count(signal.slot)) continue;
        if (signal.choice == "reset") {
            resolved.insert(signal.slot);
            continue;
        }
        if (!signal.direct) {
            // An explicit standing instruction outranks repeated incidental
            // requests until the user corrects or resets that instruction.
            if (explicitSlots.count(signal.slot)) continue;
            auto [it, first] = pending.emplace(signal.slot, signal);
            if (first || it->second.session == signal.session) continue;
            if (signal.choice != it->second.choice) {
                // Two conflicting one-offs do not establish a preference.
                it->second.choice.clear();
                continue;
            }
        }
        resolved.insert(signal.slot);
        const auto* rule = ruleFor(signal);
        if (!rule || (!inspect && !task.count(rule->intent))) continue;
        if (!inspect && strict && recall) {
            const bool relevant = (signal.slot == "runner" && contains(q, {"runner", "python test"})) ||
                                  (signal.slot == "package" && contains(q, {"package", "install"})) ||
                                  (signal.slot == "length" && contains(q, {"length", "brevity"})) ||
                                  (signal.slot == "format" && contains(q, {"format", "style"})) ||
                                  (signal.slot == "units" && contains(q, {"units", "measurement"}));
            if (!relevant) continue;
        }
        if (!inspect && signal.slot == "runner" && contains(q, {"pytest", "unittest", "no test", "skip test", "no code"})) continue;
        if (!inspect && signal.slot == "format" && contains(q, {"paragraph", "bullet", "prose", "table"})) continue;
        if (!inspect && signal.slot == "order" && contains(q, {"first", "before", "after", "skip test"})) continue;
        if (!inspect && signal.slot == "length" && contains(q, {"brief", "short", "detail", "thorough"})) continue;
        const std::string advice = (signal.direct ? " " : " Likely preference: ") + std::string(rule->advice);
        if (context.size() + advice.size() > (inspect ? 1200u : 280u)) continue;
        context += advice;
        if (signal.choice == "pytest") pytest = true;
        if (signal.slot == "order") order = true;
    }
    if (pytest && !strict && !order && context.size() < 185 && (inspect ||
        (contains(q, {"fix", "fails", "bug", "regression", "incorrect"}) &&
         !contains(q, {"before", "after", "first", "no test", "skip", "just explain", "without"}))))
        context += " Possible preference. Consider a failing test to reproduce the bug before editing.";
    if (inspect && context.empty()) return "\nNo learned preferences are active in this workspace.";
    if (context.empty()) return {};
    return "\nWorkspace preferences. The current request takes priority." + context;
}

}  // namespace gaia
