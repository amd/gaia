// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "engineering_tools.h"

#include "python_service.h"
#include "text_util.h"
#include <gaia/file_tools.h>
#include <gaia/utf8.h>
#include <algorithm>
#include <cctype>
#include <filesystem>
#include <memory>
#include <regex>

namespace gaia {

bool repairFileRequest(const std::string& tool, const json& args) {
    if (tool != "file_search" && tool != "file_read" && tool != "file_edit" &&
        tool != "file_write" && tool != "list_files") return false;
    if (!args.is_object()) return false;
    for (const char* key : {"path", "pattern", "directory"}) {
        if (!args.contains(key)) continue;
        if (!args[key].is_string()) return false;
        auto path = args[key].get<std::string>();
        std::replace(path.begin(), path.end(), '\\', '/');
        if (path.find(':') != std::string::npos || path.find('\0') != std::string::npos ||
            path.find_first_of("/~") == 0) return false;
        std::filesystem::path walked;
        for (const auto& part : std::filesystem::u8path(path)) {
            const auto name = detail::lowerAscii(part.u8string());
            if (name.empty() || name == ".") continue;
            if (name.back() == '.' || name.back() == ' ' || name == ".git" || name.rfind(".env", 0) == 0)
                return false;
            walked /= part;
            std::error_code ec;
            if (std::filesystem::is_symlink(walked, ec)) return false;
        }
    }
    return true;
}

// An exact relative path in a generic glob walks every directory in GAIA.
// Use the single-file reader for a known path. Keep normal glob semantics for
// basename searches and an explicit incomplete result for expensive searches.
ToolInfo repairFileSearch() {
    namespace fs = std::filesystem;
    ToolInfo info = FileIOTools::fileSearch(std::chrono::seconds(3));
    info.description = "Search a single file with pattern='src/gaia/example.py' and a literal content_pattern. "
                       "For discovery, narrow path to a directory and use a filename glob. Broad searches time out.";
    info.callback = [search = info.callback](const json& args) -> json {
        if (!repairFileRequest("file_search", args))
            return json{{"error", "Use relative paths within this worktree."}};
        const std::string pattern = args.value("pattern", "");
        if (pattern.find_first_of("/\\") == std::string::npos ||
            pattern.find_first_of("*?[") != std::string::npos) return search(args);
        const auto relative = fs::u8path(args.value("path", ".")) / fs::u8path(pattern);
        std::error_code ec;
        const auto root = fs::current_path(ec);
        if (ec) return json{{"error", "Cannot resolve this worktree."}};
        const auto file = (root / relative).lexically_normal();
        const auto real = fs::weakly_canonical(file, ec);
        if (ec || real != file || !repairFileRequest("file_search", {{"path", relative.generic_u8string()}}))
            return json{{"error", "Use a regular file within this worktree."}};
        json request = args;
        request["pattern"] = file.generic_u8string();
        return search(request);
    };
    return info;
}

// File tools return absolute paths, including in failure messages. Keep the local profile out of requests.
void makeRepairPathsRelative(json& result, const std::string& root) {
    if (root.empty()) return;
    if (result.is_structured()) {
        for (auto& part : result) makeRepairPathsRelative(part, root);
    } else if (result.is_string()) {
        auto& value = result.get_ref<std::string&>();
        for (const auto& path : {root, std::filesystem::u8path(root).generic_u8string()}) {
            size_t pos = 0;
            while ((pos = value.find(path, pos)) != std::string::npos) value.replace(pos++, path.size(), ".");
        }
    }
}

// A tool result is billed again on each subsequent step. Page source on line
// boundaries, preserving the full-file hash and an exact continuation.
void compactRepairResult(const std::string& tool, const json& args, json& result) {
    if (!result.is_object() || result.contains("error")) return;
    if (tool == "list_files") {
        for (const auto* kind : {"files", "directories", "other"}) {
            auto it = result.find(kind);
            if (it == result.end() || !it->is_array()) continue;
            if (it->size() > 64) {
                it->erase(it->begin() + 64, it->end());
                result["truncated"] = true;
                result["hint"] = "First 64 per group. Use file_search with a narrow path and filename glob.";
                result.erase("file_sizes");
            }
        }
        return;
    }
    if (tool == "file_search" && !args.contains("max_results") && result.contains("matches")) {
        auto& matches = result["matches"];
        if (matches.is_array() && matches.size() > 16) {
            matches.erase(matches.begin() + 16, matches.end());
            result["truncated"] = true;
            result["hint"] = "Narrow path or specify max_results to see more.";
        }
    }
    if (tool != "file_read" || !result.contains("content") || !result["content"].is_string()) return;
    auto& source = result["content"].get_ref<std::string&>();
    const size_t budget = args.contains("end_line") ? 9600 : 5400;
    if (source.size() <= budget) return;
    const size_t boundary = source.rfind('\n', budget);
    int64_t first = 1;
    if (args.contains("start_line") && args["start_line"].is_number_integer()) {
        first = (std::max)(first, args["start_line"].get<int64_t>());
    }
    if (boundary == std::string::npos) {
        source = utf8Clip(source, budget);
        result["hint"] = "Long line clipped. Use file_search for specific matches.";
    } else {
        source.resize(boundary);
    }
    result["truncated"] = true;
    result["next_start_line"] = first + 1 + std::count(source.begin(), source.end(), '\n');
}

// Use the same name for tool routing and for narrowing the approval.
static constexpr auto kInboxSkill =
    R"(\b(?:inbox[- ]triage\s+skill|skill\s+inbox[- ]triage|(?:hub/)?skills/inbox-triage)\b)";

// Route explicit requests about GAIA itself away from the person's general
// shell, inbox and file tools. Ordinary coding tasks keep their usual tools.
bool requestsGaiaRepair(const std::string& text) {
    if (text.size() > 8192) return false;
    // Apply a question or negation only to the verb it introduces. An
    // additional request such as "show me how to test it" cannot reopen
    // access to personal tools during an explicit repair.
    static const std::regex discussion(
        R"(\b(?:how\s+(?:to|do|can|could|should|would)(?:\s+(?!(?:and|then|but)\b)[a-z'-]{1,24}){0,3})"
        R"(|(?:don't|do\s+not|never)(?:\s+(?:ever|actually|please))?|no changes|without editing)\s+$)");
    // "Do not edit or fix" shares one negation. Only walk back over
    // coordinated verbs in this clause, never across a sentence boundary.
    static const std::regex precedingVerb(
        R"(\b(?:edit|modify|alter|change|update|touch|fix|repair|improve|debug|patch))"
        R"((?:,\s*(?:(?:and|or|nor)\s+)?|\s+and\s+|(?:\s+[a-z0-9'-]{1,24}){0,4}\s+(?:or|nor)\s+))"
        R"((?:try\s+to\s+)?$)");
    // A short feature description may only sit inside the optional defect
    // clause, so it can never precede a bare GAIA or yourself, and it may not
    // swallow a negation such as "without".
    // A pronoun followed by "in GAIA" is an explicit request about GAIA itself.
    // Keep it short so a person's own project named alongside GAIA stays ordinary.
    static const std::regex request(
        R"(\b(?:fix|repair|improve|debug|patch)\s+(?:(?:(?:this|the|that|a|an)\s+)?(?:(?:(?!(?:without|not|no|never|don't|doesn't|cannot|can't)\b)[a-z0-9][a-z0-9'-]{0,23}\s+){0,3}(?:bug|issue|problem|error|crash|defect)\s+(?:in|with|on)\s+)?(?:gaia(?:'s)?|yourself)|(?:it|this|that)\s+in\s+gaia(?:'s)?)\b)");
    // A request may follow a description of the issue. Bound the phrase and
    // require "in" before the skill so "using GAIA's skill" stays ordinary.
    static const std::regex skillRequest(std::string(
        R"(\b(?:fix|repair|improve|debug|patch)\s+)"
        R"((?:(?:(?!(?:without|not|no|never|don't|doesn't|cannot|can't)\b)[a-z0-9][a-z0-9'-]{0,23}\s+){1,4}in\s+)?)"
        R"((?:the\s+)?(?:gaia(?:'s)?\s+)?)") + kInboxSkill);
    auto lowered = detail::lowerAscii(text);
    for (auto pos = lowered.find("\xe2\x80\x99"); pos != std::string::npos;
         pos = lowered.find("\xe2\x80\x99", pos + 1)) {
        lowered.replace(pos, 3, "'");
    }
    const auto direct = [&](const std::regex& action) {
        for (std::sregex_iterator it(lowered.begin(), lowered.end(), action), end; it != end; ++it) {
            auto prefixEnd = (*it)[0].first;
            std::smatch prior;
            for (int n = 0; n < 3 && std::regex_search(lowered.cbegin(), prefixEnd, prior, precedingVerb); ++n) {
                prefixEnd = prior[0].first;
            }
            if (!std::regex_search(lowered.cbegin(), prefixEnd, discussion)) return true;
        }
        return false;
    };
    return direct(request) || direct(skillRequest);
}

bool developerModel(std::string model) {
    model = detail::lowerAscii(detail::trim(model));
    return model == "fireworks.deepseek-v4p1-flash-1214" ||
           model == "fireworks.accounts/fireworks/models/deepseek-v4p1-flash-1214" ||
           model == "fireworks.accounts/fireworks/routers/deepseek-v4p1-flash-1214-ultrafast";
}

std::string engineeringModelId(const std::string& model, const std::string& baseUrl) {
    // Lemonade supplies the provider prefix. Only the direct Fireworks
    // endpoint can qualify a bare model path without it.
    if (baseUrl == "https://api.fireworks.ai/inference/v1" && developerModel("fireworks." + model))
        return "fireworks." + model;
    return model;
}

static constexpr const char* kEngineeringTools[] = {
    "share_engineering_context", "append_engineering_context", "engineering_status", "approve_engineering_code",
    "open_engineering_app", "revoke_engineering_context", "start_gaia_fix", "gaia_fix_status", "start_gaia_self_test"
};

bool engineeringTool(const std::string& name) {
    return std::find(std::begin(kEngineeringTools), std::end(kEngineeringTools), name) != std::end(kEngineeringTools);
}

bool updateEngineeringTools(ToolRegistry& registry, bool enabled) {
    bool changed = false;
    for (const char* name : kEngineeringTools) {
        if (registry.hasTool(name) && registry.isEnabled(name) != enabled) {
            registry.setEnabled(name, enabled);
            changed = true;
        }
    }
    return changed;
}

void EngineeringTurn::record(const std::string& tool, bool ok, double elapsed, bool timeout, bool missingFile) {
    static const std::map<std::string, std::string> areas = {
        {"list_inbox", "inbox"}, {"list_waiting_on_you", "inbox"}, {"check_mailbox_access", "inbox"},
        {"search_email", "mail-search"}, {"read_email", "mail-read"}, {"get_thread", "mail-thread"},
        {"load_skill", "skills"}, {"run_skill_tool", "skills"}, {"list_skills", "skills"},
        {"file_read", "files"}, {"file_search", "files"}, {"file_edit", "files"}, {"file_write", "files"},
        {"query_documents", "documents"}, {"summarize_document", "documents"}, {"index_document", "documents"}
    };
    const auto found = areas.find(tool);
    if (found == areas.end()) return;
    const auto& area = found->second;
    // A successful helper such as load_skill should not own the diagnosis
    // for the mail operation that follows. Keep real incidents over successes.
    if (failures.empty() && (latest.empty() || area != "skills"))
        latest = area + "/feedback";
    if (ok && elapsed < 30.0) return;
    auto& symptom = failures[area];
    // A missing file is often correct behavior. Keep the category available
    // for an explicit follow-up without spending the background repair budget.
    if (missingFile && area == "files") {
        if (symptom.empty()) symptom = "missing";
        if (failures.size() == 1) latest = area + "/" + symptom;
        return;
    }
    if (symptom == "missing") symptom.clear();
    if (!ok) {
        if (!symptom.empty() && symptom != "slow") symptom = "repeated";
        else symptom = timeout ? "timeout" : "failed";
    } else if (symptom.empty()) {
        symptom = "slow";
    }
    latest = area + "/" + symptom;
}

void EngineeringSession::clear() {
    latest.clear();
    // EOF tells the Python host to cancel workers, remove disposable source
    // exports and finish their status records. Bound the wait even if hung.
    if (host) host->clear(std::chrono::seconds(6));
}

EngineeringSession::~EngineeringSession() {
    clear();
}

void EngineeringTurn::finish(const std::string& stopReason) {
    // The same stop codes go to the turn log. Reduce them here, without
    // reading a log file, an exception message or any provider output.
    // Keep a more specific tool diagnosis and avoid counting a turn twice.
    if (!failures.empty()) return;
    const char* symptom = nullptr;
    if (stopReason == "loop") symptom = "repeated";
    else if (stopReason == "empty") symptom = "empty";
    else if (stopReason == "tool_call_format") symptom = "failed";
    else return;
    failures.emplace("response", symptom);
    latest = std::string("response/") + symptom;
}

std::function<void()> registerEngineeringTools(ToolRegistry& registry, std::function<std::string()> currentModel,
                              EngineeringRequest request, EngineeringObserver* observe,
                              std::shared_ptr<EngineeringSession> session,
                              std::function<const std::string&()> currentRequest) {
    const bool enabledForModel = developerModel(currentModel());
    if (!session) session = std::make_shared<EngineeringSession>();
    if (!request) {
        const auto python = getEnvVar("GAIA_ENGINEERING_PYTHON");
        if (getEnvVar("GAIA_DEVELOPER_MODE") != "1" || !std::filesystem::u8path(python).is_absolute()) return {};
        if (!session->host) session->host = std::make_shared<PythonService>(python, "gaia.engineering.native");
        request = [host = session->host](const std::string& method, const json& params) {
            return host->request(method, params);
        };
    }
    if (observe) {
        *observe = [currentModel, request, session](const EngineeringTurn& turn) {
            const auto model = currentModel();
            if (!developerModel(model)) {
                session->latest.clear();
                return;
            }
            session->latest = turn.latest;
            if (turn.failures.empty()) return;  // No I/O on successful, responsive turns.
            json codes = json::array();
            for (const auto& [area, symptom] : turn.failures) codes.push_back(area + "/" + symptom);
            request("observe", {{"model", model}, {"codes", codes}});
        };
    }
    auto add = [&](const std::string& name, const std::string& help, std::vector<ToolParameter> params, bool ask = true) {
        ToolInfo tool;
        tool.name = name;
        tool.description = help;
        tool.parameters = params;
        tool.enabled = enabledForModel;
        tool.atomic = true;
        tool.policy = ask ? ToolPolicy::CONFIRM : ToolPolicy::ALLOW;
        tool.allowAlways = false;
        auto call = [currentModel, currentRequest, name, request, session](const std::string& method, const json& args) {
            const auto model = currentModel();
            if (!developerModel(model)) throw std::runtime_error("Developer mode requires DeepSeek on Fireworks in an interactive chat");
            json params = {{"name", name}, {"model", model}, {"args", args}};
            if (method == "prepare" && name == "start_gaia_fix") {
                if (!session->latest.empty()) params["previous"] = session->latest;
                if (currentRequest) {
                    // A summary may omit both the requested skill and the defect.
                    // Give the classifier a more specific fallback for this call
                    // only. Keep the original text and the session history local.
                    static const std::regex inboxSkill(kInboxSkill);
                    static const std::regex duplicates(
                        R"(\b(?:(?:duplicate[ds]?|repeated)\s+(?:(?:email|inbox)\s+)?(?:threads?|conversations?|messages?|replies|results?))"
                        R"(|(?:thread|conversation|message|reply)\s+twice)\b)");
                    const auto text = detail::lowerAscii(currentRequest());
                    if (std::regex_search(text, inboxSkill)) {
                        params["inbox_skill"] = true;
                        if (std::regex_search(text, duplicates)) params["previous"] = "inbox-skill/duplicate";
                    }
                }
            }
            return request(method, params);
        };
        if (ask) {
            // The host pins the revision, recipient and actual coder before the person decides.
            tool.validateArgs = [params, call](const std::string&, const json& args) {
                const auto why = ToolRegistry::validateArgsAgainstSchema(params, args);
                if (!why.empty()) throw std::invalid_argument(why);
                try {
                    auto shown = call("prepare", args);
                    if (!shown.is_object() || shown.dump().size() > 16384)
                        throw std::invalid_argument("Engineering approval must fit in 16 KiB. Shorten the snapshot.");
                    return shown;
                } catch (const std::exception& e) {
                    throw std::invalid_argument(e.what());
                }
            };
        }
        tool.callback = [call](const json& args) { return call("execute", args); };
        registry.registerTool(std::move(tool));
    };
    const auto text = ToolParamType::STRING;
    const ToolParameter job{"job_id", text, true, "Engineering job ID."};
    const ToolParameter context{"context", text, true, "GAIA feature and symptom only. Omit user details, messages and logs."};
    add("share_engineering_context", "Ask to share a synthetic GAIA reproduction with a coding app and its model provider. This creates a handoff, not a running task.",
        {{"backend", text, true, "claude or codex"}, {"summary", text, true, "Problem summary"}, context});
    add("append_engineering_context", "Ask to share another synthetic reproduction with this coding app.", {job, context});
    add("engineering_status", "Check the service and this chat's self-tests, or a specific engineering job.",
        {{"job_id", text, false, "Omit for service status."}}, false);
    add("revoke_engineering_context", "Stop future reads. Delivered snapshots cannot be recalled.", {job});
    add("approve_engineering_code", "Ask to allow coding in a GAIA worktree after diagnosis. This does not authorize publication.", {job});
    add("open_engineering_app", "Open the job's coding app without submitting a prompt.", {job});
    add("start_gaia_fix", "Ask to fix GAIA in an isolated worktree. The host converts the symptom and prior turn into a synthetic task. Poll gaia_fix_status before reporting completion.",
        {{"problem", text, true, "Feature and symptom only, such as duplicate inbox results. Never copy personal details or trace content."},
         {"coder", text, false, "Use the saved choice unless the user explicitly asks for gaia or claude-code."}});
    add("gaia_fix_status", "Check fixes started by this chat.",
        {{"fix_id", text, false, "Omit to list this chat's fixes."}}, false);
    add("start_gaia_self_test", "Ask to run synthetic tests on a clean GAIA source export. Check engineering_status for the outcome.",
        {{"suite", text, true, "quick for settings, skills and fake mail, ui for browser checks, or all."},
         {"repair", ToolParamType::BOOLEAN, false, "Only when asked to fix the first reproduced fault too."}});
    return [session] { session->clear(); };
}
}  // namespace gaia
