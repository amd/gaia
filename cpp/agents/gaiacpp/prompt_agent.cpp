// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia_agent.h"

#include <algorithm>
#include <filesystem>
#include <iostream>
#include <regex>
#include <sstream>

#include "learning.h"
#include "prompt_learning.h"
#include "table_guidance.h"
#include "text_util.h"

namespace gaia {
namespace fs = std::filesystem;

namespace {
bool preparedRead(const std::string& name) {
    // Count constituent evidence reads once, excluding the recipe wrapper.
    return name == "file_search" || name == "file_read" || name == "query_documents" || name == "git_status" || name == "git_diff" ||
           name == "delegate_task" || name == "load_skill";
}

// Do not let a project definition, extension tools or a declared permission
// inherit the shortcut. The usual skill loader rechecks availability and
// composes the current approved edits. Never carry instructions across turns.
bool plainSkill(const SkillLibrary& library, const std::string& name) {
    const auto it = library.skills().find(name);
    if (it == library.skills().end()) return false;
    const auto& skill = it->second;
    return SkillLearner::learnable(skill.root) && skill.isInstructionOnly() &&
           skill.gaia.permissions.empty() && skill.gaia.toolsRequired.empty();
}
// A bounded join over two complete, current reads. Only the authorized
// result can carry matching, short identifiers as data. No row enters the
// system prompt, instructions or workflow journal.
json linkedRows(const std::string& mapping, const std::string& other, std::set<std::string>& unmatched) {
    if (mapping.size() > 8192 || other.size() > 8192 || mapping.find("->") == std::string::npos ||
        other.find("->") != std::string::npos) return {};
    static const std::regex pair(R"([ \t]{0,8}([a-zA-Z0-9_./-]{2,96})[ \t]{1,8}->[ \t]{1,8}([a-zA-Z0-9_./-]{1,96})[ \t\r]{0,8})");
    static const std::regex token(R"([a-zA-Z0-9_./-]{1,257})");
    std::set<std::string> keys;
    for (std::sregex_iterator it(other.begin(), other.end(), token), end; it != end; ++it) {
        const auto word = it->str();
        if (word.size() > 256) return {};
        keys.insert(word);
        for (size_t slash = word.find('/'); slash != std::string::npos; slash = word.find('/', slash + 1))
            keys.insert(word.substr(0, slash));
    }
    std::istringstream rows(mapping);
    std::string line;
    std::vector<int> result;
    std::vector<std::string> values;
    std::set<std::string> excluded;
    static const std::regex identifier(R"([a-zA-Z_][a-zA-Z0-9_-]{0,47})");
    int number = 0;
    while (std::getline(rows, line)) {
        std::smatch match;
        if (++number > 64 || !std::regex_match(line, match, pair)) return {};
        const auto value = match[2].str();
        if (!keys.count(match[1].str())) {
            // Only distinctive identifiers, never ordinary words. A value
            // may still match through a different key later in the map.
            if (value.size() >= 4 && std::regex_match(value, identifier) &&
                value.find_first_of("0123456789") != std::string::npos)
                excluded.insert(value);
            continue;
        }
        result.push_back(number);
        if (values.size() < 12 && std::regex_match(value, identifier)) values.push_back(value);
    }
    if (result.empty() || result.size() == static_cast<size_t>(number)) return {};
    json overlap = {{"lines", result}, {"matched_rows", result.size()}, {"total_rows", number}};
    if (values.size() == result.size()) {
        overlap["matching_values"] = values;
        for (const auto& value : values) excluded.erase(value);
        unmatched = std::move(excluded);
    }
    return overlap;
}

// Keep the requested mask upstream of both the model and the recorded tool
// result. This is an output transformation on an authorized read. It must
// never make a user request eligible for an automatic read or edit the file.
bool maskForAnswer(const std::string& request, json& result) {
    if (request.size() > 2048 || request.find('[') == std::string::npos || result.contains("error") ||
        !result.contains("content") || !result.at("content").is_string()) return false;
    // Positive directives only. The marker and field names cannot contain
    // free-form instructions. A quoted example or a qualifier is not a command.
    static const std::regex directive(
        R"((?:^|[.!?] +)(?:please )?(?:replace|mask|redact) (?:each |all |the )?)"
        R"(((?:e-?mails?(?: addresses| address)?|account(?: numbers?| ids?|s)?)))"
        R"((?: and (e-?mails?(?: addresses| address)?|account(?: numbers?| ids?|s)?))? )"
        R"(with (\[(?:redacted|masked|removed)\])[.!]?\s*$)", std::regex::icase);
    std::smatch match;
    if (!std::regex_search(request, match, directive)) return false;
    const auto marker = match[3].str();
    auto& text = result["content"].get_ref<std::string&>();
    const std::string fields = match[1].str().substr(0, 1) + match[2].str().substr(0, 1);
    if (fields.find_first_of("eE") != std::string::npos) {
        // Walk out from @ rather than backtracking across arbitrary file text.
        const auto part = [](unsigned char c) {
            return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') ||
                   c == '-' || c == '_' || c == '.';
        };
        size_t pos = 0, consumed = 0;
        std::string masked;
        while ((pos = text.find('@', pos)) != std::string::npos) {
            size_t begin = pos, end = pos + 1;
            while (begin > consumed && (part(text[begin - 1]) || text[begin - 1] == '+' || text[begin - 1] == '%' ||
                             text[begin - 1] == '\'')) --begin;
            while (end < text.size() && part(text[end])) ++end;
            while (end > pos + 1 && text[end - 1] == '.') --end;
            if (begin < pos && end > pos + 1) {
                masked.append(text, consumed, begin - consumed).append(marker);
                consumed = pos = end;
            } else ++pos;
        }
        if (consumed) {
            masked.append(text, consumed);
            text = std::move(masked);
        }
    }
    if (fields.find_first_of("aA") != std::string::npos) {
        // Numeric account identifiers with an explicit label. Unrelated
        // amounts, dates and record IDs must remain available for the answer.
        static const std::regex account(
            R"((\b(?:account|acct)\b(?:[ \t]{1,8}(?:number|no\.?|id))?[ \t]{0,8}(?:[:=#][ \t]{0,8})?)\d[\d-]{0,47}(?: \d{2,12}){0,5}\b)",
            std::regex::icase);
        text = std::regex_replace(text, account, "$1" + marker);
    }
    result["workflow_note"] = "Return only the masked result. Check for any remaining requested identifiers. "
                              "Never include an original or a before-and-after comparison.";
    return true;
}
}  // namespace

std::string GaiaAgent::promptScope(const std::string& profile) const {
    return sectionDigest(experienceWorkspace_ + "\n" + promptTurn_.base + "\n" + profile);
}

bool GaiaAgent::promptLive() const {
    if (!experienceEpoch_ || !experienceAllowed() || promptTurn_.base.empty() || memorySessionId_.empty() ||
        experienceWorkspace_ != Experience::workspace(workingFolder())) return false;
    try {
        return memory_->eraseCount() == *experienceEpoch_ && !memory_->sessionDeleted(memorySessionId_);
    } catch (const std::exception& e) {
        std::cerr << "learning: cannot validate prompt evidence: " << e.what() << std::endl;
        return false;
    }
}

void GaiaAgent::beginPromptLearning() {
    {
        std::lock_guard<std::mutex> lock(shownCardsMu_);
        promptReviewOffered_ = false;
        shownPromptCard_.clear();
    }
    const auto oldSuffix = std::move(promptTurn_.suffix);
    promptTurn_ = {};
    if (!experienceEpoch_ || !experienceAllowed() || memorySessionId_.empty()) {
        if (!oldSuffix.empty()) rebuildSystemPrompt();
        return;
    }
    try {
        auto& t = promptTurn_;
        // This excludes private memory, installed skill bodies, folder listings, date,
        // query, tool responses and the learned suffix itself. Bump on rule changes.
        t.base = sectionDigest(json::array({"gaiacpp-coach-3", config().modelId, authoredSystemPrompt(),
                                            options_.appendSystemPrompt, options_.answerSchema}).dump());
        if (!promptLive()) {
            if (!oldSuffix.empty()) rebuildSystemPrompt();
            return;
        }
        if (options_.learningMode != "observe" && PromptCoach::rejectsPreviousAnswer(turnRequest())) {
            t.corrected = memory_->rejectLastPromptTrial(
                memorySessionId_, {promptScope("reads"), promptScope("lookup"), promptScope("documents"),
                                   promptScope("git"), promptScope("delegation"), promptScope("tables"),
                                   promptScope("skills")}, *experienceEpoch_);
        }
        t.profile = PromptCoach::profile(turnRequest());
        if (t.profile == "skills" && !plainSkill(*skills_, PromptCoach::requestedSkill(turnRequest())))
            t.profile.clear();
        const auto key = sectionDigest(memorySessionId_ + "\n" + t.base + "\n" + experienceWorkspace_ +
                                       "\n" + std::to_string(*experienceEpoch_));
        auto& s = promptSession_;
        if (s.key != key) {
            s = {};
            s.key = key;
            const auto stored = (options_.learningMode == "prompt" || options_.learningMode == "full")
                                    ? memory_->sessionPrompt(key, memorySessionId_) : std::nullopt;
            s.profile = stored ? stored->profile : t.profile;
            if (!PromptCoach::ruleFor(s.profile).empty()) {
                auto history = memory_->promptHistory(promptScope(s.profile), memorySessionId_);
                if (stored) history.sessionVersion = stored->version;
                s.pin = PromptCoach::pin(history);
            }
        }
        if (!t.profile.empty()) t.scope = promptScope(t.profile);
        if (s.pin.id) {
            const auto h = memory_->promptHistory(promptScope(s.profile), memorySessionId_);
            // Retirements and source deletion override the pin. Never silently
            // substitute a different revision in a running chat.
            if (std::none_of(h.versions.begin(), h.versions.end(), [&](const auto& v) {
                    return v.id == s.pin.id && PromptCoach::valid(v) && v.text == s.pin.text;
                })) s.pin = {};
            if (s.pin.id && (options_.learningMode == "prompt" || options_.learningMode == "full")) {
                t.suffix = "\n## Learned workflow (when applicable)\n" + s.pin.text;
            }
            if (s.profile == t.profile && options_.learningMode != "observe") t.active = s.pin;
        }
        // Topic changes can use current operational knowledge without
        // replacing the system prompt selected for the first request.
        if (!t.profile.empty() && t.profile != s.profile && usesLearnedActions())
            t.active = PromptCoach::pin(memory_->promptHistory(t.scope, memorySessionId_));
        if (t.profile == "skills" && usesLearnedActions()) {
            const auto history = memory_->promptHistory(t.scope, memorySessionId_);
            // A second independent demonstration may not exist yet. The last
            // verified reload can still inform the next ordinary tool result.
            if (!history.recent.empty() && history.head.id == t.active.id) {
                const auto& prior = history.recent.front();
                if (prior.version == t.active.id && !(prior.signals & PromptTrial::Manual)) {
                    t.priorSkillReload = prior.ok && (prior.signals & PromptCoach::SkillReloaded);
                    t.priorSkillRepair = (prior.signals & (PromptCoach::FormatRepair | PromptCoach::LocalFormat)) != 0;
                }
            }
        }
        if (t.profile == "delegation") {
            const auto history = memory_->promptHistory(t.scope, memorySessionId_);
            // Learn even from rejected helper answers. No helper prose crosses this boundary.
            t.repairs = PromptCoach::helperNeedsProof(history);
            // Before an instruction can be earned, a verified assignment
            // can still teach the parent that it opened all the same files.
            // Only the next matching chat can use this one-turn cue.
            if (usesLearnedActions() && !history.recent.empty() && history.versions.empty()) {
                const auto& last = history.recent.front();
                const auto count = PromptCoach::requestedAssignments(turnRequest()).size();
                t.priorParentFirst = count && !last.version && last.ok && !last.sameSession &&
                    !last.repairs && last.shape == static_cast<int>(count) && last.helpers == last.shape &&
                    (last.signals & PromptCoach::ParentFirst) && (last.signals & PromptCoach::Delegated) &&
                    namedFiles(turnRequest()).size() == count;
            }
            if (t.active.id && t.active.id == history.head.id && usesLearnedActions())
                t.parentRereadBefore = PromptCoach::parentRepeatedRead(history,
                    static_cast<int>(PromptCoach::requestedAssignments(turnRequest()).size()));
        }
    } catch (const std::exception& e) {
        promptTurn_ = {};
        std::cerr << "learning: cannot load prompt versions: " << e.what() << std::endl;
    }
    if (oldSuffix != promptTurn_.suffix) rebuildSystemPrompt();
}

void GaiaAgent::learnDelegation() {
    // The parent may decide to delegate without the user naming the tool.
    // Update the action policy, never its pinned system prefix, mid-turn.
    auto& t = promptTurn_;
    if (t.profile == "delegation" || !promptLive()) return;
    try {
        const auto scope = promptScope("delegation");
        const auto h = memory_->promptHistory(scope, memorySessionId_);
        t.profile = "delegation";
        t.scope = scope;
        t.active = usesLearnedActions() ? PromptCoach::pin(h) : PromptVersion{};
        t.repairs = PromptCoach::helperNeedsProof(h);
    } catch (const std::exception& e) {
        std::cerr << "learning: cannot load helper feedback: " << e.what() << std::endl;
    }
}

std::string GaiaAgent::getSystemPromptTail() const {
    const auto tail = systemContext();
    if (promptTurn_.suffix.empty() || !promptLive()) return tail;
    return tail + promptTurn_.suffix;
}

bool GaiaAgent::usesLearnedActions() const {
    return (options_.learningMode == "full" || options_.learningMode == "actions") &&
           !turnHadFollowup() && promptLive();
}

bool GaiaAgent::wantsToolFreeReply(const json& offered) const {
    const auto& t = promptTurn_;
    if (t.skillFormat.empty() || t.profile != "skills" || !(t.flags & PromptCoach::SkillLoaded) ||
        !usesLearnedActions() || pendingFollowupCount() || !options_.answerSchema.empty()) return false;
    const auto& calls = turnToolCalls();
    if (calls.empty() || !std::all_of(calls.begin(), calls.end(), [&](const auto& call) {
            return call.name == "load_skill" && call.executed && call.ok() && call.args == calls.front().args;
        })) return false;
    // A format-only load cannot fill in missing facts. When the only tool
    // left would reload it, ask for the answer or a clarification instead.
    // With other tools available wait for an actual unchanged reload, or
    // for the single format correction which already forbids new actions.
    return (offered.size() == 1 && offered.front().at("function").at("name") == "load_skill") ||
           (t.flags & (PromptCoach::SkillReloaded | PromptCoach::FormatRepair));
}

int GaiaAgent::initialReadReplyLimit() const {
    const auto& calls = turnToolCalls();
    if (!promptTurn_.handoffCeiling || calls.size() != 1 || calls.front().step != 0 ||
        calls.front().name != "delegate_task" || !calls.front().executed || !calls.front().ok() ||
        !usesLearnedActions() || pendingFollowupCount()) return 0;
    return promptTurn_.handoffCeiling;
}

std::optional<std::pair<std::string, json>> GaiaAgent::initialRead(size_t index) const {
    if (auto path = routineRead(index)) return std::make_pair("file_read", json{{"path", *path}});
    const auto& t = promptTurn_;
    if (!t.active.id || !usesLearnedActions() || isCancelled() || !turnResearchBrief_.empty()) return std::nullopt;
    if (!index && t.profile == "skills" && !(t.flags & PromptTrial::Manual) &&
        tools().isListed("load_skill") && tools().isEnabled("load_skill") && !tools().isWithheld("load_skill")) {
        const auto name = PromptCoach::requestedSkill(turnRequest());
        if (!name.empty() && plainSkill(*skills_, name)) return std::make_pair("load_skill", json{{"name", name}});
    }
    if (!index && t.profile == "delegation" && tools().isListed("delegate_task") &&
        tools().isEnabled("delegate_task") && tools().isListed("file_read") && tools().isEnabled("file_read")) {
        const auto sources = PromptCoach::requestedAssignments(turnRequest());
        const auto files = namedFiles(turnRequest());
        if (sources.empty() || files.size() != sources.size()) return std::nullopt;
        const auto folder = fs::u8path(workingFolder());
        json tasks = json::array();
        for (const auto& file : sources) {
            const auto path = folder / fs::u8path(file);
            std::error_code ec;
            if (!folder.is_absolute() || (workspace_ && !workspace_->checkPath(path.u8string()).empty()) ||
                !fs::is_regular_file(fs::symlink_status(path, ec)) || ec) return std::nullopt;
            tasks.push_back({{"task", "Extract the relevant facts and identifiers from this file for the user's "
                                      "question. Leave any cross-file decision to the parent."},
                             {"paths", json::array({file})}});
        }
        return std::make_pair("delegate_task", json{{"tasks", tasks}});
    }
    if (t.profile == "reads" || t.profile == "tables") {
        const auto names = PromptCoach::requestedReads(turnRequest());
        if (index >= names.size()) return std::nullopt;
        return std::make_pair("file_read", json{{"path", names[index]}});
    }
    if (t.nativeRecipe && t.profile == "lookup") {
        if (!tools().isListed("file_search") || !tools().isListed("file_read") || learnedSteps() != offeredSteps_)
            return std::nullopt;
        auto search = PromptCoach::requestedLookup(turnRequest());
        if (search.empty()) return std::nullopt;
        search["max_results"] = 8;
        if (!index) return std::make_pair("file_search", std::move(search));
        const auto& calls = turnToolCalls();
        if (index != 1 || calls.empty()) return std::nullopt;
        const auto& call = calls.back();
        if (!call.executed || !call.ok() || call.step != 0 || call.name != "file_search" || call.args != search)
            return std::nullopt;
        const auto found = json::parse(call.output, nullptr, false);
        const auto* hit = PromptCoach::uniqueLookupHit(found, search, turnRequest());
        if (hit) return std::make_pair("file_read", json{{"path", hit->at("path")}});
        return std::nullopt;
    }
    if (t.profile == "git" && PromptCoach::requestsDiff(turnRequest())) {
        const auto sequence = Experience::format(offeredSteps_);
        if (sequence != "git_status git_diff" && sequence != "git_diff git_status") return std::nullopt;
        if (bundleSteps_) {
            if (index) return std::nullopt;
            return std::make_pair("run_learned_workflow", json{{"recipe", sequence}});
        }
        // A model that already batches both checks gets no new tool schema.
        // A metered trial can still remove the first planning inference.
        if (index < offeredSteps_.size() && tools().isListed("git_diff") && tools().isListed("git_status") &&
            learnedSteps() == offeredSteps_) return std::make_pair(offeredSteps_[index], json::object());
    }
    if (t.profile == "documents" && !index) {
        if (auto query = requestedDocumentQuery()) return std::make_pair("query_documents", *query);
    }
    return std::nullopt;
}

std::optional<json> GaiaAgent::requestedDocumentQuery(bool repairingPath) const {
    if (!docs_ || turnRequest().size() > 768) return std::nullopt;
    // Ordering the fields within a citation is not ordering tool calls.
    // Keep every other clause, including a restriction elsewhere in the request.
    static const std::regex citation(
        R"(\b(?:amount|code|date|dollars|identifier|total|value) followed by (?:its |the )?page(?: number)?\b)",
        std::regex::icase);
    if (!PromptCoach::allowsPreparation(std::regex_replace(turnRequest(), citation, "field and page")))
        return std::nullopt;
    static const std::regex command(
        R"(^(?:i (?:think|believe) [a-z0-9 ,_-]{1,100}\. )?(?:please )?query (?:the )?indexed (?:document )?)"
        R"(([a-z0-9_-]{1,64}\.(?:txt|pdf|docx|md))(?:[.] | for | and (?:report|give|return) ))",
        std::regex::icase);
    std::smatch match;
    static const std::regex direct(
        R"(^(?:please )?(?:query|search) (?:the )?indexed documents? for .{1,240} (?:in|from) ([a-z0-9_-]{1,64}\.(?:txt|pdf|docx|md))[.?!])",
        std::regex::icase);
    const bool leading = std::regex_search(turnRequest(), match, command);
    if (!leading && !std::regex_search(turnRequest(), match, direct)) return std::nullopt;
    const auto indexed = docs_->files();
    // Preparing evidence before inference requires a small document.
    // Repairing an already requested search keeps its query and retrieval
    // limit. It does not make a large document complete.
    if (indexed.size() != 1 || (!repairingPath && indexed.begin()->second > 5) ||
        namedFiles(turnRequest()).size() != 1 ||
        fs::u8path(indexed.begin()->first).filename().u8string() != match[1].str()) return std::nullopt;
    // The question comes from the current request, never a prior turn.
    return json{{"file", match[1].str()}, {"query", leading ? match.suffix().str() : turnRequest()}};
}

// An exact index path is different from a filename. An empty result from
// a path that matched nothing cannot establish that a fact is missing.
void GaiaAgent::coachDocumentFilter(const std::string& name, const json& args, json& result) {
    auto& t = promptTurn_;
    if (t.profile != "documents" || !docs_ || !result.is_object() || !usesLearnedActions() ||
        !result.contains("status") || result.at("status") != "success" || result.contains("error") ||
        result.contains("cancelled") || result.contains("not_executed") || result.contains("executed") ||
        result.contains("truncated") || result.contains("pages_without_text")) return;
    const auto indexed = docs_->files();
    if (indexed.size() != 1) return;
    const auto& path = indexed.begin()->first;
    const auto file = fs::u8path(path).filename().u8string();
    const auto names = namedFiles(turnRequest());
    if (names.size() != 1 || names.front() != file || file.empty()) return;
    if (name == "list_indexed_documents" && result.contains("documents") && result.at("documents").size() == 1) {
        result["workflow_note"] = "For this single document use query_documents with the question alone. "
                                  "A filename is not an exact index path.";
        t.advised = true;
        return;
    }
    if (name != "query_documents" || !args.contains("query") || !args.at("query").is_string() ||
        !result.contains("results") || !result.at("results").is_array()) return;
    if (!result.at("results").empty()) {
        // Offer the user's output constraint only after a learned query
        // or an in-turn path repair delivered the complete named source.
        // Partial or cumulative coverage cannot support "all ... here".
        if (indexed.begin()->second <= 5 && !t.documentHint && (t.active.id || t.retriedDocumentFilter) &&
            coveredDocument_ == file && result.at("results").size() == indexed.begin()->second &&
            options_.answerSchema.empty() && reviewedSourceOnly("") && !pendingFollowupCount() &&
            !result.contains("workflow_note") && !result.contains("filter_correction")) {
            const auto hint = PromptCoach::documentGuidance(turnRequest());
            // Leave space for the outer tool's correction notice.
            if (!hint.empty() && result.dump().size() + hint.size() + 192 <
                static_cast<size_t>((std::max)(0, config().toolResultCharLimit()))) {
                result["workflow_note"] = hint;
                t.documentHint = t.advised = true;
            }
        }
        return;
    }
    if (!args.contains("exact_file") || args.at("exact_file") == path) {
        result["workflow_note"] = "No passage matched this search. This does not establish absence. "
                                  "Try different terms if permitted, or report the gap in coverage.";
        t.advised = true;
        return;
    }
    if (!args.at("exact_file").is_string() || args.contains("file")) return;
    const auto& given = args.at("exact_file").get_ref<const std::string&>();
    result["workflow_note"] = "The exact path matched no attached document. This says nothing about the requested facts. "
                              "Check the listed path. Use file for a filename, exact_file for a complete index path.";
    t.advised = true;
    // Try once, only if the request itself authorizes querying that one
    // attachment. A different directory or merely similar name cannot match.
    bool same = given == file;
#ifdef _WIN32
    if (path.size() > 3 && path[1] == ':' && path[2] == '\\') {
        std::string slash = path, doubled;
        std::replace(slash.begin(), slash.end(), '\\', '/');
        for (char c : path) {
            if (c == '\\') doubled += c;
            doubled += c;
        }
        same = same || given == slash || given == doubled;
    }
#endif
    if (!same || t.retriedDocumentFilter || (args.contains("literal") && args.at("literal") != false) ||
        (args.contains("evaluate") && args.at("evaluate") != false) ||
        !requestedDocumentQuery(/*repairingPath=*/true) || !tools().isEnabled(name) || !tools().isListed(name) ||
        tools().isWithheld(name) || pendingFollowupCount() || isCancelled()) return;
    auto corrected = args;
    corrected["exact_file"] = path;
    t.retriedDocumentFilter = true;
    // Keep the original query and limits. Use the ordinary permission,
    // metering, redaction and coverage checks. A denied retry stays denied.
    auto retried = runToolForTurn(name, corrected);
    if (!retried.is_object()) {
        result["error"] = "Retry on the exact indexed path returned an invalid result.";
        result["status"] = "error";
        return;
    }
    retried["filter_correction"] = "The first exact_file matched no path. Retried once with the exact indexed "
                                   "path of the same requested document.";
    if (indexed.begin()->second > 5 && retried.contains("results") && retried.at("results").is_array() &&
        retried.at("results").size() < indexed.begin()->second)
        retried["filter_correction"] = retried.at("filter_correction").get<std::string>() +
            " These passages cover only part of the document. Check any unresolved items separately.";
    result = std::move(retried);
}

void GaiaAgent::coachLoop(const std::string& name, const json& args, json& result) {
    auto& t = promptTurn_;
    if (turnStep() != 0) t.unmatchedIds.clear();
    // Switching tools ends the single-skill answer check. A previously
    // requested correction still has to pass its original verification.
    if (!(t.flags & PromptCoach::FormatRepair)) t.skillFormat.clear();
    // A missing input can send an agent back to the same folder over
    // and over. Give feedback only on a completed, literal filename check
    // in the current folder. No new path is suggested or remembered.
    if (name == "file_search" && turnRequest().size() <= 768 && result.is_object() &&
        result.contains("total") && result.at("total") == 0 && result.contains("matches") &&
        result.at("matches").is_array() && result.at("matches").empty() && !result.contains("incomplete") &&
        !result.contains("error") && !args.contains("content_pattern") && !args.contains("recent_days") &&
        (!args.contains("path") || args.at("path") == ".") && args.contains("pattern") &&
        args.at("pattern").is_string() && usesLearnedActions()) {
        static const std::regex local(R"(\bin (?:this|the current) (?:directory|folder)\b)", std::regex::icase);
        const auto names = namedFiles(turnRequest());
        if (std::regex_search(turnRequest(), local) &&
            std::find(names.begin(), names.end(), args.at("pattern").get_ref<const std::string&>()) != names.end()) {
            result["workflow_note"] = "No match for that name here. Check any remaining requested names in scope. "
                                      "Report missing inputs and any exclusions. Do not assume a value.";
            t.advised = true;
            return;
        }
    }
    if (name == "list_indexed_documents" || name == "query_documents") {
        coachDocumentFilter(name, args, result);
        if (name == "list_indexed_documents" || result.contains("filter_correction") ||
            result.contains("workflow_note")) return;
    }
    if (name == "load_skill" && t.profile == "skills" && promptLive() && result.is_object() &&
        result.value("status", "") == "success" && result.contains("instructions") &&
        result.at("instructions").is_string() && !result.at("instructions").get_ref<const std::string&>().empty() &&
        result.dump().size() + 256 < static_cast<size_t>((std::max)(0, config().toolResultCharLimit()))) {
        // Discovery loads metadata only. Measure the real instructions after
        // the normal loader has validated the file and applied corrections.
        if (result.at("instructions").get_ref<const std::string&>().size() > 8192) return;
        const auto wanted = PromptCoach::requestedSkill(turnRequest());
        if (wanted.empty() || args != json{{"name", wanted}} || result.value("name", "") != wanted ||
            !plainSkill(*skills_, wanted)) return;
        const auto digest = sectionDigest(result.at("instructions").get_ref<const std::string&>());
        const bool repeated = (t.flags & PromptCoach::SkillLoaded) && t.skillDigest == digest;
        t.skillDigest = digest;
        t.flags |= PromptCoach::SkillLoaded;
        if (repeated) t.flags |= PromptCoach::Repeated | PromptCoach::SkillReloaded;
        if (!usesLearnedActions()) return;
        if (options_.answerSchema.empty() && !(t.flags & PromptCoach::FormatRepair)) {
            t.skillFormat = PromptCoach::skillFormat(turnRequest(),
                result.at("instructions").get_ref<const std::string&>());
        }
        const bool remindFormat = !t.skillFormat.empty() && (turnStep() == 0 || t.priorSkillRepair);
        if (repeated || turnStep() == 0 || t.priorSkillReload || !t.skillFormat.empty()) {
            std::string note = "The requested skill is loaded. Use these current instructions now. "
                               "Do not reload the same instructions.";
            if (!t.skillFormat.empty()) {
                if (t.skillFormat == "object")
                    note = "Use only supplied facts. Return one raw JSON object without Markdown or fences. "
                           "Do not reload the skill.";
                else if (t.skillFormat == "bullets" || t.skillFormat == "numbered")
                    note = "The skill is loaded. Start with the first list item. Do not reload the same instructions.";
                if (remindFormat) note += " Follow the output format even when asking for missing details.";
                note += " Do not invent facts.";
            }
            result["workflow_note"] = std::move(note);
            t.advised = true;
        }
        return;
    }
    if (t.profile.empty() || (name != "file_read" && name != "file_search" && name != "query_documents") ||
        !result.is_object() || !promptLive()) return;
    const auto& calls = turnToolCalls();
    const bool repeated = std::any_of(calls.begin(), calls.end(), [&](const auto& c) {
        return c.name == name && c.args == args;
    });
    if (repeated) t.flags |= PromptCoach::Repeated;
    if (name == "file_read" && !t.quotedSources.empty() && !(t.flags & PromptCoach::ParentReread) &&
        usesLearnedActions()) {
        const auto path = PromptCoach::completeRead(workingFolder(), args, result);
        const auto prior = t.quotedSources.find(path);
        if (prior != t.quotedSources.end() &&
            prior->second == sectionDigest(result.at("content").get_ref<const std::string&>())) {
            t.flags |= PromptCoach::ParentReread | PromptCoach::Repeated;
            result["workflow_note"] = "This matches the complete text already quoted by the helper. "
                                      "Use that evidence and flag any facts it does not establish.";
            t.advised = true;
        }
    }
    const bool beforeHandoff = t.profile == "delegation" && !t.active.id &&
        std::none_of(calls.begin(), calls.end(), [](const auto& c) { return c.name == "delegate_task"; });
    const auto file = name == "file_read" && (t.profile == "reads" || t.profile == "tables" || beforeHandoff)
                        ? PromptCoach::completeRead(workingFolder(), args, result) : std::string{};
    if (!file.empty()) t.completeReads.insert(file);
    // The projection can only consume the result of the ordinary, authorized
    // read. It cannot open a path or access cells outside the returned bytes.
    if (!file.empty() && t.profile == "tables") {
        const auto wanted = PromptCoach::tableSource(turnRequest());
        if (file == wanted) {
            const auto& content = result["content"].get_ref<const std::string&>();
            const char sep = wanted[wanted.size() - 3];
            auto derived = PromptCoach::tableSummary(content, (sep == 't' || sep == 'T') ? '\t' : ',');
            if (!derived.empty()) {
                t.flags |= PromptCoach::Tabular;
                if (turnStep() == 0 && t.active.id && usesLearnedActions()) {
                    auto projection = result;
                    if ((content.size() > 4096 || derived.at("all").at("rows").get<int>() > 128) &&
                        PromptCoach::summaryOnly(turnRequest(), derived) &&
                        detail::standardTableAdvice(result.value("note", ""))) {
                        // The compact result already contains the requested quantities.
                        // Avoid a second prose table or a conflicting suggestion to run
                        // a script. A specific file_read warning keeps the original view.
                        // Retain the evidence marker used by the numerical
                        // answer checks, including a warning on unsupported zeros.
                        projection["summary"] = "Totals for all " + derived.at("all").at("rows").dump() +
                            " rows and single groups. Absent negative counts are zero. No cross-filters.";
                        projection.erase("note");
                        projection["content"] = "For raw rows use file_read with a line range.";
                        projection["aggregate_view"] = true;
                        derived = PromptCoach::compactTotals(derived);
                    } else {
                        projection["scope"] = "All rows or one group at a time. Absent negative counts mean zero. No cross-filters.";
                    }
                    projection["aggregates"] = std::move(derived);
                    if (options_.answerSchema.empty()) {
                        const auto hint = PromptCoach::outputGuidance(turnRequest());
                        if (!hint.empty()) projection["workflow_note"] = hint;
                    }
                    if (projection.dump().size() + 256 < static_cast<size_t>((std::max)(0, config().toolResultCharLimit()))) {
                        result = std::move(projection);
                        t.flags |= PromptCoach::Summarized;
                        t.advised = true;
                    }
                }
            }
        }
    }
    if (!usesLearnedActions()) return;
    // A previously missed assignment can recur even after the reminder
    // at turn start. A parent read is not a helper receipt. Give one
    // example based only on the current request, without dispatching work.
    // An explicit request to use this exact tool is already an
    // instruction on the first turn, before any saved experience. The
    // same one-shot correction is available if the parent misses it.
    if (!file.empty() && beforeHandoff && !turnHadFollowup() &&
        !t.advised && !pendingFollowupCount() && !isCancelled() && turnResearchBrief_.empty() &&
        tools().isEnabled("delegate_task") && tools().isListed("delegate_task") &&
        !tools().isWithheld("delegate_task") && !result.contains("workflow_note") &&
        std::none_of(calls.begin(), calls.end(), [](const auto& c) {
            return c.name == "delegate_task" || !c.executed || !c.ok();
        })) {
        const auto sources = PromptCoach::requestedAssignments(turnRequest());
        static const std::regex exactTool(
            R"(^(?:please )?(?:delegate to|use|assign) (?:two|three|2|3) read-only helpers in (?:one|a single) delegate_task call\b)",
            std::regex::icase);
        const bool explicitCall = std::regex_search(turnRequest(), exactTool);
        if ((t.repairs || t.priorParentFirst || explicitCall) &&
            std::find(sources.begin(), sources.end(), file) != sources.end() &&
            namedFiles(turnRequest()).size() == sources.size()) {
            json batch = {{"tasks", json::array()}};
            for (const auto& source : sources)
                batch["tasks"].push_back({{"task", "Extract the requested facts."}, {"paths", json::array({source})}});
            const auto note = "A parent read does not complete the helper assignments. Use one delegate_task "
                              "call for the requested files and verify the evidence. One possible call is " + batch.dump();
            auto annotated = result;
            annotated["workflow_note"] = note;
            if (annotated.dump().size() <= static_cast<size_t>((std::max)(0, config().toolResultCharLimit()))) {
                result = std::move(annotated);
                t.assignmentReminder = true;
                t.advised = true;
            }
        }
    }
    if (name == "file_read" && t.profile == "reads" && maskForAnswer(turnRequest(), result)) {
        t.advised = true;
        return;
    }
    // Avoid changing the system prefix for a one-off output constraint.
    // Delivery of advice is separate from permission to fetch inputs. Wait
    // for complete, ordinary reads of all the named files in this turn.
    if (t.profile == "reads" && t.active.id && !t.advised && !file.empty() && options_.answerSchema.empty()) {
        const auto hint = PromptCoach::outputGuidance(turnRequest());
        const auto files = namedFiles(turnRequest());
        const std::set<std::string> wanted(files.begin(), files.end());
        if (!hint.empty() && wanted.size() <= 2 && wanted.count(file)) {
            std::string other;
            for (const auto& c : calls) {
                if (c.name != "file_read" || !c.ok() || !c.executed || c.args.size() != 1 ||
                    !c.args.contains("path") || !c.args["path"].is_string()) continue;
                const auto data = json::parse(c.output, nullptr, false);
                const auto earlier = PromptCoach::completeRead(workingFolder(), c.args, data);
                if (earlier != file && wanted.count(earlier)) other = data.at("content").get<std::string>();
            }
            if (wanted.size() == 1 || !other.empty()) {
                result["workflow_note"] = hint;
                t.advised = true;
                if (wanted.size() == 1 && file.size() > 4) {
                    const auto ext = detail::lowerAscii(file.substr(file.size() - 4));
                    if (ext == ".csv" || ext == ".tsv") {
                        auto rates = PromptCoach::groupRates(turnRequest(), result["content"].get_ref<const std::string&>(),
                                                             ext == ".csv" ? ',' : '\t');
                        if (!rates.empty() && result.dump().size() + rates.dump().size() + 64 <
                            static_cast<size_t>((std::max)(0, config().toolResultCharLimit())))
                            result["percent_one"] = std::move(rates);
                    }
                }
                if (!other.empty() && turnStep() == 0 && PromptCoach::requestedReads(turnRequest()).size() == 2) {
                    const auto& current = result["content"].get_ref<const std::string&>();
                    std::set<std::string> unmatched;
                    const auto previous = linkedRows(other, current, unmatched);
                    const auto latest = linkedRows(current, other, unmatched);
                    if (!previous.empty() || !latest.empty()) {
                        auto overlap = previous.empty() ? latest : previous;
                        overlap["mapping_read"] = previous.empty() ? 2 : 1;
                        overlap["meaning"] = "Only these 1-based mapping lines have a matching key or directory "
                                             "prefix in the other input. Check relevance and exclude nonmatches.";
                        if (result.dump().size() + overlap.dump().size() + 256 <
                            static_cast<size_t>((std::max)(0, config().toolResultCharLimit()))) {
                            result["key_overlap"] = std::move(overlap);
                            t.unmatchedIds = std::move(unmatched);
                        }
                    }
                }
            }
        }
    }
    if (t.advised) return;
    // Local feedback travels with this result. It does not rewrite the system
    // message between model calls or promote any text from the tool.
    if (result.contains("error") && name == "file_read" && tools().isEnabled("file_search") &&
        !repeated && !result.contains("executed")) {
        result["workflow_note"] = "Check the requested filename against a directory listing. Respect access refusals. "
                                  "Do not assume a similar filename is the requested file.";
    } else if (repeated && !result.contains("error")) {
        result["workflow_note"] = "This read repeated. Use the current evidence or narrow the next question.";
    } else if (name == "query_documents" && !coveredDocument_.empty() && !result.contains("coverage") &&
               reviewedSourceOnly("")) {
        result["coverage"] = "Complete named source. Mark unstated facts as requested.";
    } else {
        return;
    }
    t.advised = true;
}

void GaiaAgent::finishPromptLearning(const std::string& session, std::int64_t turn, const json& usage, bool complete) {
    const auto& t = promptTurn_;
    if (turnHadFollowup() || !promptLive() || session != memorySessionId_ || t.scope.empty() ||
        options_.learningMode == "observe") return;
    // A user-requested abstention provides no evidence for or against a read strategy.
    if (t.profile != "skills" && turnToolCalls().empty() && !PromptCoach::allowsPreparation(turnRequest())) return;
    PromptTrial trial;
    trial.turn = turn;
    trial.ok = complete;
    trial.version = t.active.id;
    trial.steps = usage.value("steps", 0);
    trial.tokens = usage.value("input_tokens", 0LL) + usage.value("tokens", 0LL);
    trial.fresh = (std::max)(std::int64_t{0}, trial.tokens - usage.value("cached_tokens", std::int64_t{0}));
    trial.millis = static_cast<std::int64_t>(usage.value("elapsed", 0.0) * 1000);
    trial.signals = t.flags;
    bool searched = false, status = false, diff = false, pathDiff = false;
    bool absent = false, otherFailure = false;
    for (const auto& c : turnToolCalls()) {
        if (c.name == "forget_everything" || (t.profile == "skills" && c.name == "unload_skill")) return;
        if (!c.executed || !c.ok()) {
            trial.ok = false;
            if (!absent && c.executed && c.step == 0 && c.name == "file_read" && t.profile == "reads" &&
                c.args.contains("path") && c.args.at("path").is_string() &&
                PromptCoach::sourceAbsent(workingFolder(), c.args.at("path").get<std::string>(),
                                          PromptCoach::requestedReads(turnRequest()))) {
                absent = true;
            } else {
                otherFailure = true;
            }
            continue;
        }
        if (c.name == "git_status" && c.args.empty()) status = true;
        if (c.name == "git_diff" && Experience::step(c.name, c.args) == "git_diff") diff = true;
        if (c.name == "git_diff" && c.args.size() == 1 && c.args.contains("path") &&
            c.args.at("path").is_string() && !c.args.at("path").get_ref<const std::string&>().empty())
            pathDiff = true;
        if (c.name == "file_search") searched = true;
        if (c.name == "file_read" && c.args.contains("path") && c.args.at("path").is_string()) {
            if (searched) trial.signals |= PromptCoach::LookedUp;
        }
        if (c.name == "query_documents" && !coveredDocument_.empty()) trial.signals |= PromptCoach::Indexed;
        if (c.step == 0 && preparedRead(c.name)) trial.signals |= PromptCoach::Prepared;
        if (c.name == "delegate_task") trial.signals |= PromptCoach::Delegated;
    }
    // A successful manually ordered, path-limited diff did not exercise
    // the whole-worktree plan. A denial or a missing check still counts.
    if (t.profile == "git" && trial.ok && status && pathDiff && !diff && !(trial.signals & PromptCoach::Prepared) &&
        !PromptCoach::allowsPreparation(turnRequest())) return;
    if (status && diff) trial.signals |= PromptCoach::Git;
    const auto files = namedFiles(turnRequest());
    const std::set<std::string> named(files.begin(), files.end());
    if (t.profile != "delegation" && !files.empty() && std::all_of(files.begin(), files.end(), [&](const auto& f) {
            return t.completeReads.count(f);
        })) trial.signals |= PromptCoach::Read;
    // A request for selected lines cannot judge a whole-file policy.
    if (t.profile == "reads" && trial.ok && !(trial.signals & (PromptCoach::Read | PromptCoach::Prepared)) &&
        !PromptCoach::allowsPreparation(turnRequest())) return;
    // A label, decimal or quoted field can make a table ineligible for the integer
    // projection. Do not graduate or retire an arithmetic policy on such a turn.
    if (t.profile == "tables" && trial.ok && (trial.signals & PromptCoach::Read) &&
        !(trial.signals & PromptCoach::Tabular)) return;
    trial.shape = static_cast<int>((std::min)(size_t{4}, named.size()));
    if (t.profile == "skills") trial.shape = 1;
    if (t.profile == "documents") trial.shape = docs_ ? static_cast<int>(docs_->files().size()) : 0;
    if (t.profile == "delegation") {
        const auto help = helperStats();
        trial.helpers = help.value("runs", 0);
        trial.steps += help.value("steps", 0);
        trial.repairs = help.value("repairs", 0) + help.value("unconfirmed", 0);
        // Only comparable, explicitly assigned file work can teach a file
        // preparation policy. An unrelated brainstorming job is not a trial.
        if (files.empty()) return;
        const bool covered = help.value("assigned_readers", 0) == trial.helpers &&
                             help.value("assigned_files", size_t{0}) == named.size();
        if (!covered && !trial.repairs && trial.helpers == help.value("ok", 0) &&
            trial.helpers == static_cast<int>(named.size()) && help.value("missing_reads", 0) == 1 &&
            help.value("assigned_readers", 0) + 1 == trial.helpers &&
            help.value("assigned_files", size_t{0}) + 1 == named.size()) absent = true;
        if (!covered) ++trial.repairs;
        trial.ok = trial.ok && covered && trial.helpers && help.value("ok", 0) == trial.helpers &&
                   !help.value("unconfirmed", 0);
        trial.shape = (std::min)(trial.helpers, 4);
        if (trial.repairs || (trial.signals & PromptCoach::AssignmentReview))
            trial.signals |= PromptCoach::Repaired;
        if (!trial.version && trial.ok && !trial.repairs && trial.helpers == static_cast<int>(named.size()) &&
            t.completeReads == named && PromptCoach::requestedAssignments(turnRequest()).size() == named.size())
            trial.signals |= PromptCoach::ParentFirst;
    }
    if (complete && absent && !otherFailure) trial.signals |= PromptCoach::MissingSource;
    const bool skippedAssignment = t.profile == "delegation" && !trial.helpers &&
                                   !PromptCoach::requestedAssignments(turnRequest()).empty();
    if (!trial.version && !skippedAssignment &&
        !(trial.signals & (PromptCoach::Read | PromptCoach::LookedUp | PromptCoach::Indexed |
                           PromptCoach::Delegated | PromptCoach::Git | PromptCoach::Tabular |
                           PromptCoach::SkillLoaded))) return;
    // "List sources first, then query" is useful evidence for building a
    // strategy. After publication it cannot tell us how much prefetch saves.
    // Keep actual failures, negative feedback and costs in the journal.
    // An ordered handoff cannot measure a parallel dispatch either.
    if (trial.version && t.profile != "skills" && !(trial.signals & PromptCoach::Prepared) &&
        !PromptCoach::allowsPreparation(turnRequest())) trial.signals |= PromptTrial::Manual;
    memory_->recordPromptTrial(t.scope, session, *experienceEpoch_, trial, [&](const PromptHistory& h) {
        auto decision = PromptCoach::reflect(h, trial, t.profile);
        // Choose a compact version when a plan can already prepare all
        // requested inputs. Existing and reviewed versions remain byte-stable.
        if (options_.autoSkills && decision.action == PromptDecision::Publish &&
            decision.candidate.rule == "read_together" && !PromptCoach::requestedReads(turnRequest()).empty()) {
            decision.candidate.rule = "read_together.short";
            decision.candidate.text = PromptCoach::render(decision.candidate.rule);
        }
        return decision;
    });
}

void GaiaAgent::promptFailure() {
    if (turnHadFollowup() || !promptTurn_.active.id || !promptLive()) return;
    try {
        memory_->retirePrompt(promptTurn_.scope, promptTurn_.active.id, *experienceEpoch_, "turn failed or timed out");
    } catch (const std::exception& e) {
        std::cerr << "learning: cannot roll back failed trial: " << e.what() << std::endl;
    }
}

std::optional<std::string> GaiaAgent::presentAnswer(const std::string& answer) {
    auto& t = promptTurn_;
    // A plain console cannot replace text that has already been printed.
    if (t.skillFormat.empty() ||
        (config().streaming && !config().structuredEvents && !options_.finalAnswerEvent))
        return std::nullopt;
    const auto& calls = turnToolCalls();
    if (t.profile != "skills" || calls.size() != 1 ||
        calls.front().name != "load_skill" || !calls.front().executed || !calls.front().ok() ||
        !options_.answerSchema.empty() || !usesLearnedActions() || turnHadFollowup() || pendingFollowupCount())
        return std::nullopt;
    auto shown = PromptCoach::skillPresentation(t.skillFormat, answer);
    if (shown.empty()) return std::nullopt;
    t.flags |= PromptCoach::LocalFormat;
    return shown;
}

json GaiaAgent::learningStats() const {
    if (!promptLive()) return json::object();
    const auto& t = promptTurn_;
    const int prepared = static_cast<int>(std::count_if(turnToolCalls().begin(), turnToolCalls().end(),
        [](const auto& call) { return call.step == 0 && preparedRead(call.name); }));
    return {{"profile", t.profile}, {"version", t.active.id}, {"prompt_applied", !t.suffix.empty()},
            {"learned_suffix_bytes", t.suffix.size()},
            {"table_totals", (t.flags & PromptCoach::Summarized) != 0},
            {"rolled_back_on_feedback", t.corrected}, {"prepared", prepared},
            {"in_turn_feedback", t.advised}, {"format_repair", (t.flags & PromptCoach::FormatRepair) != 0},
            {"helper_feedback", t.repairs}, {"handoff_ceiling", t.handoffCeiling},
            {"assignment_reminder", t.assignmentReminder}, {"prior_parent_first", t.priorParentFirst},
            {"explicit_call_reminder", t.assignmentReminder && !t.repairs && !t.priorParentFirst},
            {"assignment_review", (t.flags & PromptCoach::AssignmentReview) != 0},
            {"whole_quotes", (t.flags & PromptCoach::QuotedHandoff) != 0},
            {"parent_reread", (t.flags & PromptCoach::ParentReread) != 0},
            {"document_filter_retry", t.retriedDocumentFilter},
            {"document_hint", t.documentHint},
            {"unchanged_skill_reload", (t.flags & PromptCoach::SkillReloaded) != 0},
            {"prior_skill_hint", t.priorSkillReload && (t.flags & PromptCoach::SkillLoaded) != 0},
            {"skill_format_check", !t.skillFormat.empty()},
            {"local_format", (t.flags & PromptCoach::LocalFormat) != 0},
            {"prior_skill_repair", t.priorSkillRepair && !t.skillFormat.empty() && t.advised},
            {"prior_reread_hint", t.parentRereadBefore && (t.flags & PromptCoach::QuotedHandoff) != 0},
            {"helpers", helperStats()}};
}

std::string GaiaAgent::promptEditCard(const json& args) const {
    const auto& t = promptTurn_;
    if (!promptLive() || t.inspected.empty() || !t.seen || !args.contains("action") ||
        args.size() != (args.at("action") == "rewrite" ? 3u : 2u) ||
        !args.contains("version") || args.at("version") != std::to_string(t.seen)) return {};
    const auto h = memory_->promptHistory(promptScope(t.inspected), memorySessionId_);
    if (h.head.id != t.seen || !PromptCoach::valid(h.head)) return {};
    if (args.at("action") != "rollback" &&
        (!t.inspectedSources.first || h.reviewSources() != t.inspectedSources)) return {};
    std::string target;
    if (args.at("action") == "rollback") {
        if (!h.head.parent) target = "(original prompt)";
        for (const auto& v : h.versions)
            if (v.id == h.head.parent && PromptCoach::valid(v)) target = v.text;
    } else if (args.contains("action") && args.at("action") == "shorten" && h.head.state == "accepted") {
        target = PromptCoach::render(h.head.rule + ".short");
    }
    if (args.at("action") == "rewrite" && h.head.state == "accepted" && args.contains("wording") &&
        args.at("wording").is_string()) {
        target = args.at("wording").get<std::string>();
        if (PromptCoach::reviewedRule(target).empty() || target == h.head.text) return {};
    }
    if (target.empty()) return {};
    return "Change the learned " + t.inspected + " instruction in this folder for future chats?\n\nCurrent\n" +
           h.head.text + "\n\nProposed\n" + target;
}

namespace {
// Only the review tool pays for this summary. The inference prefix contains
// neither these changing counters nor session, tool, document or user text.
json traceCosts(const PromptHistory& h, std::int64_t version) {
    std::int64_t steps = 0, total = 0, fresh = 0, millis = 0, helpers = 0, repairs = 0;
    int n = 0, gaps = 0, repeated = 0, prepared = 0, manual = 0;
    for (const auto& t : h.recent) {
        if (t.version != version || t.olderInSession ||
            (h.head.id && t.shape != h.head.baseline.shape)) continue;
        if (!t.ok) ++gaps;
        if (t.signals & PromptCoach::Repeated) ++repeated;
        if (t.signals & PromptCoach::Prepared) ++prepared;
        helpers += t.helpers;
        repairs += t.repairs;
        if (t.signals & PromptTrial::Manual) {
            ++manual;
            continue;
        }
        if (t.steps <= 0 || t.tokens <= 0 || t.millis <= 0) continue;
        ++n;
        steps += t.steps;
        total += t.tokens;
        fresh += t.fresh;
        millis += t.millis;
    }
    json out = {{"version", std::to_string(version)}, {"metered_chats", n}, {"manual_chats", manual}, {"failed_checks", gaps},
                {"repeat_reads", repeated}, {"prepared_chats", prepared}, {"helpers", helpers},
                {"helper_checks_or_repairs", repairs}};
    if (n) {
        out["mean_steps"] = static_cast<double>(steps) / n;
        out["mean_tokens"] = total / n;
        out["mean_uncached_tokens"] = fresh / n;
        out["mean_ms"] = millis / n;
    }
    return out;
}
}  // namespace

void GaiaAgent::registerPromptTools() {
    registerProgramTools();
    ToolInfo inspect;
    inspect.name = "inspect_learning_prompt";
    inspect.description = "For prompt review only. Inspect built-in workflow, editable system prompt section, version history and costs. "
                          "Private memory and operator text are excluded.";
    inspect.parameters = {{"profile", ToolParamType::STRING, false, "reads, tables, documents, lookup, git, skills or delegation"}};
    inspect.policy = ToolPolicy::ALLOW;
    inspect.usesWorkingFolder = false;
    inspect.callback = [this](const json& args) -> json {
        if (!promptLive()) return {{"error", "Learning is unavailable in this chat."}};
        auto& t = promptTurn_;
        t.inspected.clear();
        t.seen = 0;
        t.inspectedSources = {};
        const auto profile = args.value("profile", promptSession_.profile.empty() ? "reads" : promptSession_.profile);
        if (PromptCoach::ruleFor(profile).empty()) return {{"error", "Unknown workflow."}};
        const auto h = memory_->promptHistory(promptScope(profile), memorySessionId_);
        const auto base = authoredSystemPrompt();
        const auto start = base.find("\n## How to work\n");
        const auto end = base.find("\n## Safety and honesty\n");
        if (start == std::string::npos || end == std::string::npos || end <= start)
            return {{"error", "The built-in workflow section cannot be identified."}};
        json history = json::array();
        for (const auto& v : h.versions) {
            if (history.size() == 8) break;
            if (!PromptCoach::validText(v)) continue;
            history.push_back({{"version", std::to_string(v.id)}, {"parent", std::to_string(v.parent)},
                               {"instruction", v.text}, {"state", v.state}, {"reason", v.reason},
                               {"baseline_steps", v.baseline.steps}, {"baseline_tokens", v.baseline.tokens},
                               {"baseline_ms", v.baseline.millis}});
        }
        t.inspected = profile;
        t.seen = PromptCoach::valid(h.head) ? h.head.id : 0;
        json evidence = {{"current", traceCosts(h, h.head.id)},
                         {"scope", "Latest sample per chat in the recent window, matched by size when a version exists. "
                                   "Tool checks do not establish answer accuracy."}};
        if (t.seen) evidence["parent"] = traceCosts(h, h.head.parent);
        const auto pair = h.reviewPair();
        if (pair) {
            t.inspectedSources = {pair->first.turn, pair->second.turn};
            // The summary includes failures. Show the two successes separately
            // without disclosing chat identifiers or changing the model prefix.
            const auto cost = [](const PromptTrial& sample) {
                return json{{"steps", sample.steps}, {"tokens", sample.tokens},
                            {"uncached_tokens", sample.fresh}, {"ms", sample.millis}};
            };
            evidence["edit_basis"] = "A rewrite compares against these two recent successes. Summary means include failures.";
            evidence["edit_samples"] = json::array({cost(pair->first), cost(pair->second)});
        } else if (h.head.state == "accepted") {
            evidence["edit_blocked"] = "Need two recent successful chats of the same task size with measured costs. "
                                       "A rollback is still available.";
        }
        return {{"profile", profile}, {"base_id", t.base}, {"built_in_workflow", base.substr(start, end - start)},
                {"recent_traces", std::move(evidence)},
                {"pinned_profile", promptSession_.profile},
                {"editable_section", profile == promptSession_.profile ? t.suffix : ""},
                {"pinned_version", profile == promptSession_.profile ? std::to_string(promptSession_.pin.id) : "0"},
                {"latest_version", std::to_string(t.seen)}, {"history", history},
                {"protected", "Safety, identity, tools, permissions, memory and operator instructions are locked."},
                {"eligible_edit", pair ? PromptCoach::render(h.head.rule + ".short") : ""},
                {"rewrite", "Use latest_version as a string. If the user gave exact wording, preserve it. "
                            "Otherwise write a short sentence for the requested change. For | alternatives, "
                            "choose one verb, one phrase and one ending in that order when they fit. "
                            "Use only relevant words. End with a period."},
                {"word_choices", PromptCoach::rewriteGuide(turnRequest())}};
    };
    toolRegistry().registerTool(std::move(inspect));

    ToolInfo edit;
    edit.name = "edit_learning_prompt";
    edit.description = "After inspection, propose a rewrite of the accepted workflow instruction, shorten it, or "
                       "roll it back. The user reviews the exact change. Applies to future sessions.";
    edit.parameters = {{"version", ToolParamType::STRING, true, "Latest version from inspect_learning_prompt"},
                       {"action", ToolParamType::STRING, true, "shorten, rewrite or rollback"},
                       {"wording", ToolParamType::STRING, false, "Only for rewrite. One or two short English sentences "
                        "about evidence or presentation, at most 180 characters. No names, numbers or private data."}};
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
        if (shown.empty() || shown != promptEditCard(args))
            return {{"error", "No matching reviewed card. Inspect the current editable version first."}};
        const auto& t = promptTurn_;
        const auto scope = promptScope(t.inspected);
        const auto current = memory_->promptHistory(scope, memorySessionId_).head;
        if (current.id != t.seen) return {{"error", "Revision changed since review. Inspect it again."}};
        const auto brief = current.rule + ".short";
        const auto text = args.at("action") == "rewrite" ? args.at("wording").get<std::string>()
                                                         : PromptCoach::render(brief);
        const auto next = args.at("action") == "rewrite" ? PromptCoach::reviewedRule(text) : brief;
        const bool changed = args.at("action") == "rollback"
            ? memory_->retirePrompt(scope, t.seen, *experienceEpoch_, "user rollback")
            : memory_->refinePrompt(scope, t.seen, *experienceEpoch_, next, text, memorySessionId_, t.inspectedSources);
        if (!changed) return {{"error", "The version or its supporting evidence changed. Inspect it again."}};
        return {{"status", "success"}, {"applies", "next session"}};
    };
    toolRegistry().registerTool(std::move(edit));
}

}  // namespace gaia
