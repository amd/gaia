// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia_agent.h"

#include <algorithm>
#include <cmath>
#include <iostream>
#include <regex>

#include <gaia/json_utils.h>

#include "prompt_learning.h"
#include "transform.h"
#include "user_practice.h"

namespace gaia {
namespace {

std::string lower(std::string s) {
    for (auto& c : s) if (c >= 'A' && c <= 'Z') c += 'a' - 'A';
    return s;
}

std::string trimmed(const std::string& s) {
    const auto i = s.find_first_not_of(" \r\n\t");
    if (i == s.npos) return {};
    return s.substr(i, s.find_last_not_of(" \r\n\t") - i + 1);
}

// A shape deliberately distinguishes booleans, integral values, fractions,
// nulls, missing keys, empty lists and heterogeneous lists.
std::string shape(const json& v) {
    if (v.is_array()) {
        std::set<std::string> types;
        for (const auto& item : v) types.insert(shape(item));
        return sectionDigest(json(types).dump());
    }
    if (v.is_object()) {
        json types = json::object();
        for (auto it = v.begin(); it != v.end(); ++it) types[it.key()] = shape(*it);
        return sectionDigest(types.dump());
    }
    return v.is_number_integer() ? "integer" : std::string(v.type_name());
}

json answerJson(std::string answer) {
    answer = trimmed(answer);
    if (answer.size() > 6 && answer.compare(answer.size() - 3, 3, "```") == 0) {
        if (answer.size() >= 10 && answer.rfind("```json", 0) == 0) answer = answer.substr(7, answer.size() - 10);
        else if (answer.rfind("```", 0) == 0) answer = answer.substr(3, answer.size() - 6);
    }
    const auto parsed = parseBoundedJsonOrDiscarded(answer, 16);
    if (parsed.is_discarded()) return nullptr;
    return parsed;
}

// Model agreement is not an independent check of the user's requested
// format. Use only the instruction before the JSON, never a field value.
enum class OutputForm { Unknown, Object, List, FlatList };

OutputForm outputForm(const std::string& question) {
    const auto instruction = lower(question.substr(0, question.find_first_of("[{")));
    static const std::regex object(R"(\b(?:return|output|give|respond with) (?:only |just )?(?:a |the )?json object\b)");
    static const std::regex array(R"(\b(?:return|output|give|respond with) (?:only |just )?(?:a |the )?json array\b)");
    static const std::regex list(R"((?:^|[.!?]\s+)(?:please )?(?:list |(?:give|return|output) (?:only )?(?:a |the )?list of ))");
    static const std::regex projected(
        R"(^(?:only |just )?(?:the )?(?:top (?:[0-9]+|one|two|three|four|five|ten) )?)"
        R"((?:names|ids|identifiers|keys|labels|numbers|values|strings|emails|dates|codes|titles)\b(?!\s*(?:,|and\b|or\b|with their\b)))");
    if (std::regex_search(instruction, object)) return OutputForm::Object;
    std::smatch match;
    if (std::regex_search(instruction, match, list)) {
        const auto suffix = match.suffix().str();
        return std::regex_search(suffix, projected) ? OutputForm::FlatList : OutputForm::List;
    }
    if (std::regex_search(instruction, array)) return OutputForm::List;
    return OutputForm::Unknown;
}

bool fitsRequest(const std::string& question, const json& answer) {
    switch (outputForm(question)) {
    case OutputForm::Object: return answer.is_object();
    case OutputForm::List: return answer.is_array();
    case OutputForm::FlatList:
        return answer.is_array() && std::all_of(answer.begin(), answer.end(),
            [](const json& item) { return item.is_primitive() && !item.is_null(); });
    default: return true;
    }
}

std::string formatReminder(const std::string& question) {
    switch (outputForm(question)) {
    case OutputForm::Object: return "\nReturn a single JSON object.";
    case OutputForm::List: return "\nReturn the list as a JSON array, without a wrapper object.";
    case OutputForm::FlatList: return "\nReturn a flat JSON array of just the requested values, without records or a wrapper.";
    default: return {};
    }
}

struct Contract {
    std::string key;
    json input;
};

// Keep every byte of the operation, including cutoffs, case and units.
// Generalize over data, never over a changed instruction. No fuzzy match
// can activate an executable skill.
Contract contract(const std::string& question) {
    if (question.size() > 65536) return {};
    const auto start = question.find_first_of("[{");
    if (start == question.npos || start < 24 || start > 1024) return {};
    const auto task = trimmed(question.substr(0, start));
    static const std::regex output(R"(\b(?:return|output|give|respond with) (?:only |just )?(?:a |the )?(?:json|json array|json object)(?: only)?[. ]*(?:input|data|records|rows|json)?[:. ]*$)", std::regex::icase);
    static const std::regex external(R"(\b(?:previous|earlier|history|today|current time|memory|remember|forget|tool|internet|website|file|folder|browse|command|execute|skill|send|email me|system prompt|instructions|instead|simulate)\b)", std::regex::icase);
    if (!std::regex_search(task, output) || std::regex_search(task, external)) return {};
    const auto input = parseBoundedJsonOrDiscarded(question.substr(start), 12);
    if ((!input.is_object() && !input.is_array()) || input.empty()) return {};
    const auto schema = shape(input);
    if (schema.empty()) return {};
    return {sectionDigest(json::array({"data", task, schema}).dump()), input};
}

std::vector<std::string> positiveReads(const std::string& question) {
    auto files = PromptCoach::requestedReads(question);
    if (!files.empty()) return files;
    // Coding requests can explicitly ask for an edit too. Only a positive
    // first sentence may authorize the read. Never synthesize an edit.
    if (question.size() > 768 || question.find_first_of("\r\n/\\<>~$") != question.npos) return {};
    static const std::regex command(
        R"(^(?:please )?read ([a-z0-9_-]{1,64}\.(?:py|js|ts|go|rs|cpp|h|java|cs|c|rb|md))(?:(?:,? and |, )([a-z0-9_-]{1,64}\.(?:py|js|ts|go|rs|cpp|h|java|cs|c|rb|md)))?\. (?:fix|implement|review|refactor|add|diagnose|find|update|repair|debug) )",
        std::regex::icase);
    std::smatch m;
    if (!std::regex_search(question, m, command)) return {};
    // Apply the same scope and sequence checks used by read-only shortcuts.
    if (!PromptCoach::allowsPreparation(question.substr(m.length()))) return {};
    files.push_back(m[1].str());
    if (m[2].matched) {
        if (lower(m[1].str()) == lower(m[2].str())) return {};
        files.push_back(m[2].str());
    }
    return files;
}

// A project script is a lead for the model to inspect, never an executable
// shortcut. Match the named data sources, not arbitrary prior script text.
std::string scriptSources(const std::string& request) {
    if (request.size() > 2048) return {};
    static const std::regex excluded(
        R"(\b(?:do not|don't|never|avoid|without|no) (?:use |using |writing |running |any |a )*(?:scripts?|code|tools?|commands?|changes?|edits?|files?)\b|\b(?:read.only|just explain|only read|return only the contents)\b)");
    static const std::regex operation(
        R"(\b(?:analys[ei]s?|analyze|calculate|compute|aggregate|report|audit|join|group|count|filter|reconcile|summari[sz]e|compare|rank|process|convert|script)\b)");
    static const std::regex source(
        R"((?:^|[ \t,\x60(])([a-z0-9_][a-z0-9_.-]{0,64}\.(?:csv|tsv|json|jsonl|ndjson|xlsx|parquet|log|xml))(?=[ \t,\x60.!?)]|$))");
    if (!std::regex_search(request, operation) || std::regex_search(request, excluded)) return {};
    std::set<std::string> names;
    for (std::sregex_iterator it(request.begin(), request.end(), source), end; it != end; ++it)
        names.insert((*it)[1].str());
    if (names.empty() || names.size() > 8) return {};
    return sectionDigest(json::array({"data-script", names}).dump());
}

std::string safeScriptName(const json& args) {
    if (!args.contains("path") || !args["path"].is_string()) return {};
    auto path = args["path"].get<std::string>();
    if (path.size() > 100) return {};
    if (path.rfind("./", 0) == 0) path.erase(0, 2);
    static const std::regex local(
        R"(^(?:[a-zA-Z0-9_-]+/){0,3}[a-zA-Z0-9_-]+\.(py|js|sh|rb|ps1|mjs|cjs)$)");
    return std::regex_match(path, local) && !MemoryStore::holdsCredential(path) ? path : "";
}

std::string codingTask(const std::string& query) {
    if (query.size() > 4096) return {};
    static const std::regex code(R"(\.(py|cpp|c|go|ts|js|rs|h|java|cs|rb)\b|\b(?:repo|code|codebase|package|library|implementation|module|function|bug|method|regression|class|tests?|refactor|algorithm|compiler|endpoint|kernel)\b)");
    static const std::regex review(R"(\b(review|find|identify|audit|diagnose|spot)\b)");
    static const std::regex fix(R"(\b(fix|repair|debug|correct|resolve|fails|broken|wrong|crash|regression)\b)");
    static const std::regex feature(R"(\b(add|extend|implement|support|introduce|build|refactor|optimi[sz]e|write|speed up)\b)");
    if (!std::regex_search(query, code)) return {};
    if (std::regex_search(query, fix)) return "code-fix";
    if (std::regex_search(query, review)) return "code-review";
    if (std::regex_search(query, feature)) return "code-feature";
    return {};
}

enum Tactic {
    Parallel = 1, ExactEdit = 2, Boundaries = 4, Missing = 8,
    StableOrder = 16, LinearScan = 32, Contracts = 64, Recheck = 128
};

// Infer reusable review questions from the *difference* between before and
// after. No identifiers, snippets, paths or tool results are carried forward.
int codePattern(const json& args) {
    if (!args.contains("old_string") || !args["old_string"].is_string() ||
        !args.contains("new_string") || !args["new_string"].is_string()) return 0;
    const auto& before = args["old_string"].get_ref<const std::string&>();
    const auto& after = args["new_string"].get_ref<const std::string&>();
    if (before.size() + after.size() > 32768) return 0;
    int flags = ExactEdit;
    const auto changed = [&](const std::string& s) {
        return (before.find(s) == before.npos) != (after.find(s) == after.npos);
    };
    if (changed("<=") || changed(">=") || changed("+ 1") || changed("- 1")) flags |= Boundaries;
    if (changed("None") || changed("null") || changed("undefined") || changed(".get(")) flags |= Missing;
    if (changed("sort") || changed("key=") || changed("reverse")) flags |= StableOrder;
    if (changed("set(") || changed("dict(") || changed("map[") || changed("Set(")) flags |= LinearScan;
    return flags;
}

std::string guidance(int tactics) {
    std::string s;
    if (tactics & Parallel) s += " Read independent sources together.";
    if (tactics & Contracts) s += " Compare the implementation with the public contract and tests.";
    if (tactics & ExactEdit) s += " Use a small exact patch against current code.";
    if (tactics & Recheck) s += " Verify the changed behavior and an unchanged case.";
    return s;
}

std::string specificHint(int tactics, const std::string& source) {
    if ((tactics & Missing) && (source.find(" or ") != source.npos || source.find("||") != source.npos))
        return "Check missing values separately from zero, false or an empty string.";
    if ((tactics & Boundaries) && source.find_first_of("<>") != source.npos)
        return "Trace equality and one value on either side of each boundary.";
    if ((tactics & StableOrder) && source.find("sort") != source.npos)
        return "Check equal keys, tie-breaking and preservation of input order.";
    if ((tactics & LinearScan) && source.find("for ") != source.npos)
        return "Check nested scans. Consider a keyed index while preserving duplicates and order.";
    return {};
}

json rankedSkills(json skills, const std::string& sortBy) {
    for (auto& item : skills) {
        item["has_tool"] = item.contains("source");
        item.erase("source");
        const int checks = item.value("checks", 0);
        const int passed = item.value("checks_passed", 0);
        // Lower end of a 95% Wilson interval. One lucky check never looks
        // as reliable as a long series. Completed replies are not checks.
        const double n = (std::max)(1, checks);
        const double p = passed / n;
        const double z = 1.96, z2 = z * z;
        const double confidence = checks ? (p + z2 / (2 * n) -
            z * std::sqrt((p * (1 - p) + z2 / (4 * n)) / n)) / (1 + z2 / n) : 0;
        const int sessions = item.value("sessions", 0);
        const int runs = item.value("reuses", 0);
        const int recent = item.value("recent", 0);
        const auto saturation = [](double value, double scale) { return value / (value + scale); };
        const double value = item.value("net_tokens", 0.0);
        const double seconds = item.value("net_seconds", 0.0);
        const double utility = 0.5 * saturation((std::max)(0.0, value), 10000) +
                               0.5 * saturation((std::max)(0.0, seconds), 30);
        const double reliability = confidence * (recent / 100.0);
        double rank = 45 * reliability + 20 * saturation(runs, 5) + 15 * saturation(sessions, 6) + 20 * utility;
        if (item.value("retired", false) || item.value("shadow", false)) rank = 0;
        item["rating"] = static_cast<int>(std::round(rank));
        item["reliability_lower_bound"] = checks ? json(static_cast<int>(std::round(100 * confidence))) : json(nullptr);
        item["usefulness"] = static_cast<int>(std::round(100 * utility));
        for (const char* field : {"start", "source", "tactics", "named", "costly", "baseline_tokens",
                                  "baseline_seconds", "prepare", "uses"}) item.erase(field);
    }
    const auto metric = sortBy == "frequency" ? "reuses" : sortBy == "reliability" ? "reliability_lower_bound" :
                        sortBy == "durability" ? "sessions" : sortBy == "usefulness" ? "usefulness" : "rating";
    std::stable_sort(skills.begin(), skills.end(), [&](const auto& a, const auto& b) {
        const auto score = [&](const json& x) {
            return x.contains(metric) && !x[metric].is_null() ? x[metric].get<int>() : -1;
        };
        return score(a) > score(b);
    });
    if (skills.size() > 12) skills.erase(skills.begin() + 12, skills.end());
    return skills;
}
std::string skillName(const std::string& kind, const std::string& key) {
    return "learned-" + kind + "-" + key.substr(0, 10);
}
}  // namespace

bool GaiaAgent::routineLive() const {
    const bool control = routine_.kind == "pause" || routine_.kind == "resume";
    if (routine_.scope.empty() || (!control && !routineAllowed()) || !turnEraseCount_ || memorySessionId_.empty() ||
        isCancelled() || turnHadFollowup() || pendingFollowupCount() || !turnResearchBrief_.empty() ||
        routine_.folder != sectionDigest(workingFolder())) return false;
    try {
        if (memory_->eraseCount() != *turnEraseCount_ || memory_->sessionDeleted(memorySessionId_)) return false;
        if (!control && memory_->routine(routine_.folder, "preference", *turnEraseCount_).state.value("paused", false))
            return false;
        return routine_.key.empty() ||
               memory_->routine(routine_.scope, routine_.key, *turnEraseCount_).id == routine_.prior.id;
    } catch (const std::exception& e) {
        std::cerr << "learning: automatic skill is unavailable: " << e.what() << std::endl;
        return false;
    }
}

// Settings are checked before reading any trace, selecting a prompt or
// resolving a learned skill. A pause belongs to the folder across model
// changes, and is kept out of the eviction budget for learned skills.
void GaiaAgent::selectRoutinePolicy() {
    if (!turnEraseCount_ || !options_.learning || !learningEnabled_ || memorySessionId_.empty()) return;
    try {
        auto& t = routine_;
        t.folder = sectionDigest(workingFolder());
        const auto prefix = lower(trimmed(routineText_.substr(0, 2048)));
        static const std::regex stop(
            R"(^(?:please )?(?:stop learning|disable (?:automatic )?learning|do not learn|don't learn|ask (?:me )?before (?:learning|creating skills))(?: here| in this workspace| from now on)?[.!]?$)");
        static const std::regex start(R"(^(?:please )?(?:resume learning|enable automatic learning)(?: here| in this workspace)?[.!]?$)");
        static const std::regex skip(
            R"(\b(?:do not|don't|never|avoid|stop|disable|without|skip|no|ask (?:me )?before) (?:using |creating |saving |automatic |any |a |new |learned ){0,4}(?:learning|learn|skills?|tools?|memori[sz]e|memory|saving|save)\b)");
        const bool pause = std::regex_match(prefix, stop);
        const bool resume = std::regex_match(prefix, start);
        const auto pref = memory_->routine(t.folder, "preference", *turnEraseCount_);
        if ((pause || resume) && routineAllowed()) {
            t.scope = t.folder;
            learningPaused_ = true;
            t.kind = pause ? "pause" : "resume";
            t.prior = pref;
            t.key = "preference";
            return;
        }
        if (pref.state.value("paused", false) || std::regex_search(prefix, skip)) {
            learningPaused_ = true;
            t.event = "disabled";
            return;
        }
    } catch (const std::exception& e) {
        learningPaused_ = true;
        std::cerr << "learning: cannot check workspace preference, disabled: " << e.what() << std::endl;
    }
}

void GaiaAgent::beginRoutine() {
    for (const char* name : {"build_transform", "inspect_learned_skills"}) {
        if (toolRegistry().isEnabled(name)) toolRegistry().setEnabled(name, false);
    }
    if (!turnEraseCount_ || !routineAllowed() || memorySessionId_.empty() || routineText_.empty() ||
        !turnResearchBrief_.empty() || !turnBrowserBrief_.empty()) return;
    try {
        auto& t = routine_;
        t.folder = sectionDigest(workingFolder());
        t.scope = sectionDigest(json::array({"routine-1", config().modelId, t.folder, authoredSystemPrompt()}).dump());
        const auto& question = routineText_;
        const auto prefix = lower(trimmed(question.substr(0, 2048)));
        const auto epoch = *turnEraseCount_;
        if (memory_->sessionDeleted(memorySessionId_)) return;
        if (question.size() <= 4096 && !MemoryStore::holdsCredential(question)) {
            t.signals = UserPractice::extract(question);
            const bool inspect = UserPractice::inspecting(question);
            if (t.signals.empty()) {
                t.preferences = UserPractice::context(question, memory_->userSignals(t.scope, epoch), inspect);
                if (inspect) t.event = "inspected";
            }
        }
        if (question.size() <= 2048 && PromptCoach::rejectsPreviousAnswer(question) &&
            memory_->rejectLastRoutine(t.scope, memorySessionId_, epoch)) {
            t.event = "rejected";
            return;
        }
        if (prefix.find("learned skill") != std::string::npos || prefix.find("learned tool") != std::string::npos ||
            prefix.find("rank my skills") != std::string::npos || prefix.find("most useful skills") != std::string::npos) {
            if (!toolRegistry().isWithheld("inspect_learned_skills")) {
                toolRegistry().setEnabled("inspect_learned_skills", true);
                toolRegistry().setListed("inspect_learned_skills", true);
            }
            return;
        }
        if (!routineFresh_ || !t.signals.empty() || MemoryStore::holdsCredential(question)) return;
        auto data = contract(question);
        if (!data.key.empty()) {
            if (!turnUsesNativeTools() || !tools().hasTool("build_transform") ||
                tools().isWithheld("build_transform")) return;
            t.key = data.key;
            t.kind = "transform";
            t.input = std::move(data.input);
        } else {
            if (question.size() > 4096 || question != turnRequest()) return;
            if (featureAvailable("run_script") && featureAvailable("bash_execute") && featureAvailable("file_read") &&
                (tools().isListed("run_script") || (featureAvailable("call_tool") && featureAvailable("search_tools"))))
                t.key = scriptSources(prefix);
            t.kind = t.key.empty() ? codingTask(prefix) : "project-script";
            if (!t.key.empty()) t.event = "candidate";
            if (t.key.empty()) t.reads = positiveReads(question);
            if (t.kind.empty() && !t.reads.empty() && !promptTurn_.active.id)
                t.kind = "read-" + std::to_string(t.reads.size());
            if (t.kind.empty() || !tools().isEnabled("file_read") || tools().isWithheld("file_read")) return;
            if (t.key.empty()) t.key = sectionDigest(t.kind);
        }
        t.prior = memory_->routine(t.scope, t.key, epoch);
        const auto& state = t.prior.state;
        if (state.value("retired", false)) {
            // Retired skills can observe fresh evidence, never act on it.
            t.event = "relearning";
            return;
        }
        if (t.kind == "transform") {
            if (state.value("format_miss", false)) t.event = "format_hint";
            if (state.contains("source")) {
                // Audit unseen material against an independent model answer.
                // Sending the predicted value would teach the model the test.
                t.audited = state.value("shadow", true) || state.value("uses", 0) >= 8;
                t.event = t.audited ? "audit" : "ready";
            } else if (t.prior.examples.size() >= 2 && state.value("costly", false)) {
                t.offer = std::none_of(t.prior.examples.begin(), t.prior.examples.end(), [&](const auto& sample) {
                    return sample.session == memorySessionId_ || contract(sample.request).input == t.input;
                });
                if (t.offer) {
                    toolRegistry().setEnabled("build_transform", true);
                    toolRegistry().setListed("build_transform", true);
                    t.event = "offered";
                }
            }
        } else if (state.value("revision", 0) > 0) {
            t.event = "matched";
        }
    } catch (const std::exception& e) {
        routine_ = {};
        std::cerr << "learning: cannot select automatic skill: " << e.what() << std::endl;
    }
}

std::string GaiaAgent::routineContext() const {
    const auto& t = routine_;
    if (t.kind == "pause") return "\nAutomatic skill learning will pause here when this chat turn is saved.";
    if (t.kind == "resume") return "\nAutomatic skill learning will resume here when this chat turn is saved.";
    if (t.event == "rejected") return "\nWithdrawn the prior learned shortcut. Recheck the work independently.";
    if (hasTurnMaterial() || (t.event.empty() && t.preferences.empty() && t.signals.empty()) || !routineLive())
        return {};
    if (!t.signals.empty() && t.signals.front().direct)
        return "\nGaia handles this workspace preference automatically after a successful saved turn. "
               "Avoid a duplicate memory entry. Do not claim it has already been saved.";
    if (t.kind == "project-script") {
        const auto script = t.prior.state.value("script", "");
        if (t.event == "matched" && !script.empty() && safeScriptName({{"path", script}}) == script)
            return t.preferences + "\nA past run on these inputs used " + script +
                   ". Inspect the file and new requirements before reuse. Verify output on this data.";
    }
    if (t.key.empty() || t.event.empty() || t.event == "relearning") return t.preferences;
    if (t.kind == "transform" && t.prior.state.value("format_miss", false)) {
        const auto reminder = formatReminder(routineText_);
        if (!t.offer) return t.preferences + reminder;
        return reminder + "\nFirst use build_transform on global input, then answer independently.";
    }
    if (t.offer) return "\nThis data operation recurs. First call build_transform to automate it in Lua. "
                        "Use global input for this JSON, never include data values. Then independently answer the user.";
    if (t.kind.rfind("code-", 0) == 0 && t.event == "matched") {
        auto advice = guidance(t.prior.state.value("tactics", 0));
        if (!advice.empty()) return t.preferences + "\nPrior coding practice, if applicable." + advice;
    }
    return t.preferences;
}

std::optional<std::string> GaiaAgent::routineRead(size_t index) const {
    const auto& t = routine_;
    if (index >= t.reads.size() || t.event != "matched" || !routineLive() ||
        !t.prior.state.value("prepare", false) || !tools().isEnabled("file_read") ||
        tools().isWithheld("file_read") || !tools().isListed("file_read")) return std::nullopt;
    return t.reads[index];
}

void GaiaAgent::adviseRoutine(const std::string& name, json& result) {
    auto& t = routine_;
    if (t.event != "matched" || t.advised || t.kind.rfind("code-", 0) != 0 || name != "file_read" ||
        !result.contains("content") || !result["content"].is_string() || result.contains("error") ||
        !routineLive() || hasTurnMaterial()) return;
    const auto hint = specificHint(t.prior.state.value("tactics", 0), result["content"].get_ref<const std::string&>());
    if (!hint.empty()) {
        result["review_check"] = hint;
        t.advised = true;
    }
}

namespace {
bool matchesExamples(const RoutineSnapshot& snapshot, const std::string& key, const std::string& source,
                     const std::function<bool()>& cancelled) {
    if (snapshot.examples.size() < 2 || source.size() > 4096 || MemoryStore::holdsCredential(source)) return false;
    std::set<std::string> sessions, inputs, answers;
    for (const auto& sample : snapshot.examples) {
        const auto task = contract(sample.request);
        const auto expected = answerJson(sample.answer);
        if (task.key != key || expected.is_null() || !fitsRequest(sample.request, expected) ||
            !sessions.insert(sample.session).second ||
            !inputs.insert(task.input.dump()).second) return false;
        const auto replay = runTransform(source, task.input, cancelled);
        if (!replay || replay.value != expected) return false;
        answers.insert(expected.dump());
    }
    return answers.size() > 1;
}
}  // namespace

void GaiaAgent::registerRoutineTools() {
    ToolInfo build;
    build.name = "build_transform";
    build.description =
        "Write a reusable Lua 5.4 chunk for the recurring JSON task. Global input is the parsed JSON. "
        "Return one Lua table or scalar. Arrays are 1-based. Available: ipairs, pairs, type, tonumber, tostring, "
        "assert, table.sort/insert/concat/remove, math.abs/floor/ceil/min/max/sqrt, string.sub/lower/upper/len, "
        "split(text,separator). No other APIs. Tested locally on earlier cases. Never hardcode this input.";
    build.parameters = {{"code", ToolParamType::STRING, true, "Lua statements ending in return, up to 4096 bytes."}};
    build.policy = ToolPolicy::ALLOW;
    build.usesWorkingFolder = false;
    build.atomic = true;
    build.callback = [this](const json& args) -> json {
        auto& t = routine_;
        if (!t.offer || !routineLive() || hasTurnMaterial() || t.attempts >= 2 || !t.draft.empty() ||
            !args.contains("code") || !args.at("code").is_string())
            return {{"error", "No further build for this request. Answer independently."}};
        ++t.attempts;
        const auto& code = args.at("code").get_ref<const std::string&>();
        const auto result = runTransform(code, t.input, [this] { return isCancelled(); });
        if (result && !fitsRequest(routineText_, result.value)) {
            t.event = "replay_failed";
            return {{"error", "Result has the wrong format." + formatReminder(routineText_)},
                    {"next", t.attempts == 1 ? "Revise once." : "Answer independently now."}};
        }
        if (!result || !matchesExamples(t.prior, t.key, code, [this] { return isCancelled(); })) {
            t.event = "replay_failed";
            return {{"error", !result ? result.error : "Earlier examples disagree with this program."},
                    {"next", t.attempts == 1 ? "Revise once or answer independently." : "Answer independently now."}};
        }
        t.draft = code;
        t.prediction = result.value;
        t.event = "tested";
        return {{"status", "success"}, {"tests_passed", t.prior.examples.size()},
                {"next", "End tool use. Independently answer the user's original question now."}};
    };
    toolRegistry().registerTool(std::move(build));
    toolRegistry().setEnabled("build_transform", false);

    ToolInfo list;
    list.name = "inspect_learned_skills";
    list.description = "List automatically learned skills, versions and tested transforms in this workspace.";
    list.parameters = {{"sort_by", ToolParamType::STRING, false,
                        "overall, frequency, reliability, durability or usefulness"}};
    list.policy = ToolPolicy::ALLOW;
    list.usesWorkingFolder = false;
    list.callback = [this](const json& args) -> json {
        if (!routineLive() || !tools().isEnabled("inspect_learned_skills"))
            return {{"error", "No access to learned skills."}};
        auto skills = memory_->listRoutines(routine_.scope, *turnEraseCount_);
        return {{"skills", rankedSkills(std::move(skills), args.value("sort_by", "overall"))},
                {"guide", "Sessions count distinct retained chats. Checks compare independently produced results. "
                          "Net tokens and seconds are estimates against initial examples, including authoring cost. "
                          "Null means no checks. Execution checks count passing tests or script exits, not answer quality."}};
    };
    toolRegistry().registerTool(std::move(list));
    toolRegistry().setEnabled("inspect_learned_skills", false);
}

std::optional<std::string> GaiaAgent::localDataAnswer() {
    auto& t = routine_;
    if (t.kind != "transform" || !t.prior.state.contains("source") || t.event == "relearning" ||
        !routineLive() || hasTurnMaterial() || tools().isWithheld("build_transform")) return {};
    try {
        const auto& source = t.prior.state.at("source").get_ref<const std::string&>();
        if (!matchesExamples(t.prior, t.key, source, [this] { return isCancelled(); })) {
            t.event = "invalidated";
            return {};
        }
        const auto result = runTransform(source, t.input, [this] { return isCancelled(); });
        if (!result || result.value.is_null() || !fitsRequest(routineText_, result.value)) {
            t.event = "runtime_failed";
            return {};
        }
        t.prediction = result.value;
        if (t.audited || t.prior.examples.size() < 4) return {};
        // Recheck the exact head and the live policy after computation.
        const auto repeat = runTransform(source, t.input, [this] { return isCancelled(); });
        if (!repeat || repeat.value != result.value || !routineLive()) {
            t.event = "invalidated";
            return {};
        }
        t.applied = true;
        t.event = "reused";
        return result.value.dump();
    } catch (const std::exception& e) {
        t.event = "invalidated";
        std::cerr << "learning: cannot run learned skill: " << e.what() << std::endl;
        return {};
    }
}

void GaiaAgent::finishRoutine(std::int64_t request, std::int64_t answer, const std::string& text,
                              const json& usage, bool complete) {
    auto& t = routine_;
    if (!routineLive() || hasTurnMaterial()) return;
    if (!t.signals.empty() && complete) {
        if (!memory_->saveUserSignals(t.scope, *turnEraseCount_, memorySessionId_, request, t.signals))
            t.event = "stale";
        else t.event = t.signals.front().direct ? "preference" : "preference_observed";
    }
    if (t.key.empty()) return;
    json state = t.prior.state;
    bool example = false;
    int revision = state.value("revision", 0);
    int failures = state.value("failures", 0);
    auto save = [&] {
        state["revision"] = revision;
        state["failures"] = failures;
        if (!memory_->saveRoutine(t.scope, t.key, t.prior.id, memorySessionId_, request, answer,
                                  *turnEraseCount_, state, example)) {
            t.event = "stale";
            return;
        }
        t.revision = revision;
    };
    if (t.kind == "pause" || t.kind == "resume") {
        if (t.kind == "resume" && !complete) return;
        state["paused"] = t.kind == "pause";
        t.event = t.kind;
        save();
        return;
    }
    state["name"] = skillName(t.kind, t.key);
    state["kind"] = t.kind;
    const auto& calls = turnToolCalls();
    bool verifiedRun = false;
    const bool rebuilding = t.event == "relearning";
    const bool experienced = revision > 0 && !rebuilding;
    const auto tokens = usage.value("input_tokens", 0LL) + usage.value("tokens", 0LL);
    const double seconds = usage.value("elapsed", 0.0);
    const bool fresh = std::none_of(t.prior.examples.begin(), t.prior.examples.end(),
        [&](const auto& e) { return e.session == memorySessionId_; });
    if (t.kind == "transform") {
        // A successful recovery does not vindicate the failed shortcut. An
        // answer based on other tools is never a training demonstration.
        const bool broken = t.event == "runtime_failed" || t.event == "invalidated";
        if (!broken && std::any_of(calls.begin(), calls.end(),
                                   [](const auto& c) { return c.name != "build_transform"; })) return;
        const auto actual = answerJson(text);
        const bool formatMiss = complete && !actual.is_null() && !fitsRequest(routineText_, actual);
        if (formatMiss) {
            const bool first = !state.value("format_miss", false);
            state["format_miss"] = true;
            if (!broken && !t.audited && t.draft.empty()) {
                // Learn a reminder, never an example of the wrong shape.
                if (first) {
                    t.event = "format_miss";
                    save();
                }
                return;
            }
        }
        // The saved chat is the replay source. Never rely on truncated,
        // redacted, or mechanically generated answers as demonstrations.
        const bool teach = !broken && !formatMiss && complete && fresh && !actual.is_null() && routineText_.size() <= 4000 &&
                           text.size() <= 4000 && !MemoryStore::holdsCredential(text) &&
                           std::none_of(t.prior.examples.begin(), t.prior.examples.end(), [&](const auto& e) {
                               return contract(e.request).input == t.input;
                           });
        if (rebuilding) {
            if (!teach || !calls.empty()) return;
            example = true;
            if (!t.prior.examples.empty() && answerJson(t.prior.examples.front().answer) != actual) {
                state["retired"] = false;
                state["shadow"] = false;
                failures = 0;
                ++revision;
                t.event = "relearned";
            }
        } else if (t.applied) {
            state["uses"] = state.value("uses", 0) + 1;
        } else if (broken ||
                   ((t.audited || !t.draft.empty()) && complete && actual != t.prediction)) {
            // Do not use the disputed answer to validate the repair. The next
            // opportunity is a fresh task with the original replay suite.
            if (state.contains("source")) ++revision;
            state.erase("source");
            state["shadow"] = true;
            t.event = "withdrawn";
            ++failures;
            // Use a disagreement to request a repair, not to establish truth.
            if (t.prior.examples.size() > 2) state["window"] = 2;
        } else if (!t.draft.empty() && teach && actual == t.prediction) {
            state["source"] = t.draft;
            state["window"] = 3;
            state["shadow"] = true;
            state["uses"] = 0;
            t.event = revision > 1 ? "edited" : "authored";
            ++revision;
            example = true;
        } else if (t.audited && complete && actual == t.prediction && !actual.is_null()) {
            if (state.value("shadow", true)) {
                if (!teach || t.prediction.is_null()) return;
                example = true;
                state["shadow"] = false;
                state["window"] = 4;
                failures = 0;
                ++revision;
                t.event = "promoted";
            } else t.event = "audit_passed";
            state["uses"] = 0;
        } else if (t.offer) {
            // A demonstration can itself be wrong. Discard the oldest
            // example only after a fresh independently answered attempt.
            if (teach && t.event == "replay_failed") {
                example = true;
                state["window"] = 2;
            }
            ++failures;
            if (t.event == "offered") t.event = "declined";
        } else if (teach && t.prior.examples.size() < 2 && calls.empty()) {
            if (!t.prior.examples.empty() && answerJson(t.prior.examples.front().answer) == actual) return;
            example = true;
            state["costly"] = state.value("costly", false) || usage.value("tokens", 0) >= 40 ||
                              usage.value("elapsed", 0.0) >= 2.0;
            t.event = "observed";
            if (t.prior.examples.size() == 1) {
                revision = 1;
                state["plan"] = "Apply the same JSON operation to the current records. Verify the output type.";
                t.event = "created";
            }
        } else return;
    } else if (t.kind == "project-script") {
        // Learn only a relative filename inspected or written this turn
        // and then executed successfully via the checked script runner.
        std::set<std::string> inspected, written;
        std::string tested;
        bool attempted = false;
        for (const auto& call : calls) {
            if (call.name == "forget_everything") return;
            const auto path = safeScriptName(call.args);
            if (path.empty() || !call.executed) continue;
            if (call.name == "file_write" || call.name == "file_edit") {
                if (path == tested) tested.clear();
                if (call.ok()) written.insert(path);
            } else if (call.name == "file_read" && call.ok()) {
                inspected.insert(path);
            } else if (call.name == "run_script") {
                attempted = true;
                tested.clear();
                const auto output = json::parse(call.output, nullptr, false);
                if (call.ok() && output.is_object() && output.contains("exit_code") &&
                    output["exit_code"] == 0 && !output.value("timed_out", false) &&
                    (written.count(path) || inspected.count(path))) tested = path;
            }
        }
        if (!attempted) return;
        if (!complete || tested.empty()) {
            if (!experienced) return;
            ++failures;
            t.event = "miss";
            state.erase("script");
        } else if (!fresh) return;
        else {
            const bool changed = written.count(tested) || state.value("script", "") != tested;
            if (changed || !revision || rebuilding) {
                t.event = !revision ? "created" : rebuilding ? "relearned" : "edited";
                ++revision;
                example = true;
                state["script"] = tested;
                state["plan"] = "Inspect the current script, check its input assumptions and verify its output.";
                state["retired"] = false;
            } else t.event = "reused";
            verifiedRun = true;
            state["successful_runs"] = state.value("successful_runs", 0) + 1;
            failures = 0;
        }
    } else {
        int reads = 0, flags = 0, writes = 0;
        bool ok = complete, prepared = false;
        const bool coding = t.kind.rfind("code-", 0) == 0;
        std::set<std::string> seen, failedTests;
        for (const auto& call : calls) {
            if (coding && call.name == "bash_execute" && call.executed) {
                const auto result = json::parse(call.output, nullptr, false);
                if (result.is_object() && isStandaloneTestRun(call.args, result)) {
                    // A red test before the fix is useful evidence only when
                    // the very same test passes after the final edit.
                    const auto command = call.args.at("command").get<std::string>();
                    if (result.at("exit_code") != 0) {
                        failedTests.insert(command);
                    } else if (writes && call.ok()) {
                        failedTests.erase(command);
                        verifiedRun = true;
                    } else if (!call.ok()) ok = false;
                    continue;
                }
            }
            if (!call.executed || !call.ok()) ok = false;
            if (call.name == "file_read" && call.args.contains("path") && call.args["path"].is_string()) {
                if (call.step == 0) prepared = true;
                ++reads;
                const auto path = call.args["path"].get<std::string>();
                seen.insert(path);
                if (lower(path).find("test") != path.npos || lower(path).find("readme") != path.npos)
                    flags |= Contracts;
            } else if (call.name == "file_edit" && call.executed && call.ok()) {
                ++writes;
                verifiedRun = false;
                flags |= codePattern(call.args);
            } else if (call.name == "file_write" && call.executed && call.ok()) {
                ++writes;
                verifiedRun = false;
            } else if (call.name == "forget_everything") return;
        }
        const bool named = !t.reads.empty() && std::all_of(t.reads.begin(), t.reads.end(),
            [&](const auto& path) { return seen.count(path); });
        if (reads >= 2 && seen.size() >= 2) flags |= Parallel;
        ok = ok && failedTests.empty();
        verifiedRun = verifiedRun && ok;
        if (verifiedRun) flags |= Recheck;
        const bool success = ok && reads && (coding ? (writes || t.kind == "code-review") : named);
        if (rebuilding) {
            if (!fresh || !success) return;
            example = true;
            state["tactics"] = flags | state.value("tactics", 0);
            state["prepare"] = named && state.value("named", false);
            state["named"] = named;
            if (!t.prior.examples.empty()) {
                state["retired"] = false;
                state["plan"] = coding ? trimmed(guidance(state.at("tactics").get<int>())) :
                    "Check each requested file against the current question.";
                failures = 0;
                ++revision;
                t.event = "relearned";
            }
        } else if (!success) {
            if (!revision || (!prepared && !t.advised && !coding)) return;
            ++failures;
            t.event = "miss";
        } else if (fresh) {
            const int prior = state.value("tactics", 0);
            const bool prepare = state.value("prepare", false);
            state["prepare"] = prepare || (named && state.value("named", false));
            state["named"] = named;
            state["tactics"] = flags | prior;
            if (!revision && t.prior.examples.empty()) {
                t.event = "observed";
                example = true;
            } else if (!revision || (flags | prior) != prior || prepare != state.at("prepare")) {
                t.event = revision ? "edited" : "created";
                ++revision;
                example = true;
                state["plan"] = coding ? trimmed(guidance(flags | prior)) :
                    "Open only the current requested files together and check the answer against them.";
            } else {
                t.event = "reused";
                state["uses"] = state.value("uses", 0) + 1;
            }
        } else return;
    }
    if (!experienced) {
        const auto average = [&](const char* field, double value) {
            return t.prior.examples.empty() ? value : (value + state.value(field, value)) / 2.0;
        };
        state["baseline_tokens"] = average("baseline_tokens", double(tokens));
        state["baseline_seconds"] = average("baseline_seconds", seconds);
    } else {
        state["net_tokens"] = state.value("net_tokens", 0.0) + state.value("baseline_tokens", 0.0) - tokens;
        state["net_seconds"] = state.value("net_seconds", 0.0) + state.value("baseline_seconds", 0.0) - seconds;
        if (t.event == "reused") state["reuses"] = state.value("reuses", 0) + 1;
        // A green test or a clean script exit checks execution. Neither
        // proves the user's task was solved. Report the evidence separately.
        if (verifiedRun) state["execution_checks"] = state.value("execution_checks", 0) + 1;
        const bool passed = verifiedRun || t.event == "promoted" || t.event == "audit_passed" ||
                            t.event == "authored" || (t.event == "edited" && t.kind == "transform");
        if (passed || failures > t.prior.state.value("failures", 0)) {
            state["checks"] = state.value("checks", 0) + 1;
            state["checks_passed"] = state.value("checks_passed", 0) + int(passed);
            state["recent"] = (state.value("recent", 50) * 2 + (passed ? 100 : 0)) / 3;
        }
    }
    if (!rebuilding && failures >= 2) {
        ++revision;
        state["start"] = request + 1;
        state["window"] = 2;
        state["tactics"] = 0;
        state["prepare"] = state["named"] = false;
        state["retired"] = true;
        state.erase("source");
        state.erase("script");
        t.event = "retired";
    }
    save();
}

json GaiaAgent::routineStats() const {
    const auto& t = routine_;
    if (t.event.empty() && t.preferences.empty()) return json::object();
    return {{"kind", t.kind}, {"event", t.event}, {"attempts", t.attempts},
            {"preference_bytes", t.preferences.size()},
            {"revision", t.revision ? t.revision : t.prior.state.value("revision", 0)},
            {"examples", t.prior.examples.size()}, {"local", t.applied && !turnHadFollowup()},
            {"advice", t.advised}, {"audit", t.audited}};
}

}  // namespace gaia
