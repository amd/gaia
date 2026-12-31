// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/tool_registry.h"
#include "gaia/file_changes.h"
#include "gaia/file_tools.h"
#include "gaia/json_utils.h"
#include "gaia/utf8.h"

#include "gaia/ignore.h"
#include "gaia/process.h"
#include "gaia/security.h"
#include "gaia/utf8.h"
#include "sha256.h"
#include "tool_limits.h"
#include "text_util.h"

#include <algorithm>
#include <cctype>
#include <cstring>
#include <set>
#include <sstream>
#include <stdexcept>

namespace gaia {

namespace {

// Plain action wording for model-facing denial payloads so internal snake_case
// tool IDs (e.g. bash_execute) are not echoed back to the user.
std::string deniedActionLabel(const std::string& tool) {
    if (tool == "bash_execute") return "Running that shell command";
    if (tool == "file_write") return "Writing that file";
    if (tool == "file_edit") return "Editing that file";
    if (tool == "web_fetch") return "Reading that web page";
    if (tool == "web_search") return "Searching the web";
    if (tool == "take_screenshot") return "Taking a screenshot";
    if (tool == "dictate_document") return "Dictating";
    if (tool == "text_to_speech") return "Speaking";
    if (tool == "generate_music") return "Generating music";
    if (tool == "generate_sound_effect") return "Generating a sound effect";
    if (tool == "generate_image") return "Generating an image";
    if (tool == "edit_image") return "Editing an image";
    if (tool == "upscale_image") return "Upscaling an image";
    if (tool == "generate_3d_model") return "Generating a 3D model";
    if (tool == "create_automation") return "Creating that automation";
    if (tool == "edit_automation") return "Editing that automation";
    if (tool == "remove_automation") return "Removing that automation";
    return "This action";
}

// Argument names only GAIA sets, never the model. Python's agent.py omits the native
// skill preview's `_grant` and `_shown` fields.
const std::set<std::string> kReservedArgs = {
    "_exact_text",     "_grant",              "_needs_person", "_new_files",
    "_rerun_question", "_resolved_file_path", "_risk_note",    "_scratch_dir",
    "_script",         "_shown",              "_site",
};

// The reserved names in `args`, comma-separated, or "".
std::string reservedArgsIn(const json& args) {
    std::string found;
    if (!args.is_object()) return found;
    for (const auto& name : kReservedArgs) {
        if (args.contains(name)) found += (found.empty() ? "" : ", ") + name;
    }
    return found;
}

std::optional<json> reservedArgsRefusal(const std::string& tool, const json& args) {
    const std::string reserved = reservedArgsIn(args);
    if (reserved.empty()) return std::nullopt;
    return json{{"status", "error"},
                {"error", "Unexpected argument(s) for " + tool + ": " + reserved + ". Call the tool again without them."},
                {"executed", false}};
}

}  // namespace

std::string mcpGrantKey(const ToolInfo& tool) {
    if (!tool.mcpServer || !tool.mcpToolName) return "";
    return "mcp:" + *tool.mcpServer + ":" + *tool.mcpToolName;
}

std::string grantKeyOf(const ToolInfo& tool, const json& args) {
    if (!tool.allowAlways) return "";
    if (tool.mcpServer) return mcpGrantKey(tool);
    if (!tool.grantScope) return "";
    const std::string scope = tool.grantScope(args);
    if (scope.empty()) return "";
    return (tool.grantFamily.empty() ? tool.name : tool.grantFamily) + ":" + scope;
}

std::string standingGrantKey(const ToolInfo& tool, const json& args) {
    if (!tool.allowAlways) return "";
    if (tool.mcpServer || tool.grantScope) return grantKeyOf(tool, args);
    return tool.name;
}

void ToolRegistry::registerTool(ToolInfo info) {
    if (info.name.size() > detail::kMaxToolName) {
        throw std::runtime_error("Tool name '" + info.name.substr(0, 64) + "...' is " +
                                 std::to_string(info.name.size()) + " characters long; a tool name is at most " +
                                 std::to_string(detail::kMaxToolName) + ".");
    }
    if (isWithheld(info.name)) {
        // Remembered so a call by this name is refused rather than resolved to a near-named tool.
        withheldNames_.insert(info.name);
        return;
    }
    if (tools_.count(info.name)) {
        throw std::runtime_error("Tool already registered: " + info.name);
    }
    if (!info.draftArgument.empty()) {
        const bool isText = std::any_of(info.parameters.begin(), info.parameters.end(), [&](const ToolParameter& p) {
            return p.name == info.draftArgument && p.type == ToolParamType::STRING;
        });
        if (!isText) {
            throw std::runtime_error("Tool '" + info.name + "' sets draftArgument '" + info.draftArgument +
                                     "', which is not one of its string parameters. Name a string parameter "
                                     "or leave draftArgument empty.");
        }
    } else if (info.draftTarget) {
        throw std::runtime_error("Tool '" + info.name + "' sets draftTarget without draftArgument: the target "
                                 "names the file a draft is for. Set draftArgument too.");
    }
    std::string name = info.name;
    std::lock_guard<std::mutex> lock(*catalogMu_);
    tools_.emplace(std::move(name), std::move(info));
}

void ToolRegistry::registerTool(const std::string& name,
                                const std::string& description,
                                ToolCallback callback,
                                std::vector<ToolParameter> params,
                                bool atomic,
                                std::optional<ToolPolicy> policy) {
    ToolInfo info;
    info.name = name;
    info.description = description;
    info.callback = std::move(callback);
    info.parameters = std::move(params);
    info.atomic = atomic;
    info.policy = policy.value_or(defaultPolicy_);
    registerTool(std::move(info));
}

const ToolInfo* ToolRegistry::findTool(const std::string& name) const {
    auto it = tools_.find(name);
    if (it != tools_.end()) {
        return &it->second;
    }
    return nullptr;
}

std::string ToolRegistry::resolveName(const std::string& name) const {
    bool ambiguous = false;
    return resolveNameForCall(name, ambiguous);
}

std::string ToolRegistry::resolveNameForCall(const std::string& name, bool& ambiguous) const {
    ambiguous = false;
    if (tools_.count(name)) return name;
    if (isKeptOut(name)) return "";

    // The same name in another case, before a unique ending (an MCP name without its prefix).
    const std::string lower = toLower(name);
    const std::string suffix = "_" + lower;
    std::vector<std::string> same, ending;
    for (const auto& [registeredName, _] : tools_) {
        const std::string regLower = toLower(registeredName);
        if (regLower == lower) same.push_back(registeredName);
        else if (detail::endsWith(regLower, suffix)) ending.push_back(registeredName);
    }
    const auto& matches = same.empty() ? ending : same;
    if (matches.size() == 1) return matches[0];

    ambiguous = matches.size() > 1;
    return "";
}

namespace {

std::string signatureOf(const ToolInfo& tool) {
    std::string args;
    for (const auto& p : tool.parameters) {
        args += (args.empty() ? "" : ", ") + (p.required ? p.name : "[" + p.name + "]");
    }
    return tool.name + "(" + args + ")";
}

}  // namespace

std::string ToolRegistry::guessRefusal(const std::string& name, const ToolInfo& guessed, const json& args) const {
    if (!guessed.enabled || guessed.mcpServer || !args.is_object() || toLower(name) == toLower(guessed.name)) return "";
    const auto known = [&](const std::string& key) {
        return std::any_of(guessed.parameters.begin(), guessed.parameters.end(),
                           [&](const ToolParameter& p) { return p.name == key; });
    };
    bool lost = false;
    for (auto it = args.begin(); it != args.end(); ++it) lost = lost || !known(it.key());
    if (!lost) return "";
    std::string stem = toLower(name), family;
    if (stem.size() > 3 && stem.back() == 's') stem.pop_back();
    size_t listed = 0;
    for (const auto& [other, tool] : tools_) {
        if (listed == 8) break;
        if (!tool.enabled || toLower(other).find(stem) == std::string::npos) continue;
        family += (family.empty() ? "" : ", ") + signatureOf(tool);
        ++listed;
    }
    return "There is no tool named '" + name + "', so nothing was done. Call one of these by its full name: " + family +
           ".";
}

json ToolRegistry::callIdentity(const std::string& name, const json& args) const {
    const ToolInfo* tool = findTool(name);
    if (!tool) {
        const std::string resolved = resolveName(name);
        if (!resolved.empty()) tool = findTool(resolved);
    }
    if (!tool || !args.is_object()) return args;
    // Pending calls on a declined card may still have the model's original arguments.
    json out = tool->validateArgs || tool->parameters.empty() ? args : coerceArgsToSchema(tool->parameters, args);
    for (const auto& key : tool->displayOnlyArgs) out.erase(key);
    return out;
}

bool ToolRegistry::offersExactAnswers(const std::string& name, const json& args) const {
    if (!allowedStore_ || !exactAnswers_ || !exactAnswers_->personPresent || !exactAnswers_->personPresent()) return false;
    if (exactAnswers_->asksEachTime && exactAnswers_->asksEachTime(name, args)) return false;
    if (!isShellTool(name) || !args.is_object() || !args.contains("command") || !args["command"].is_string()) return true;
    const std::string command = args["command"].get<std::string>();
    return !approvedOneTimeOnly(command, true) && !approvedOneTimeOnly(command, false);
}

std::string ToolRegistry::exactAnswerKey(const std::string& name, const json& args) const {
    if (!offersExactAnswers(name, args)) return "";
    const ToolInfo* tool = findTool(name);
    if (!tool) return "";
    json call = callIdentity(name, args);
    // A file's note says only whether the file was there; the same write is still the same write.
    if (tool->grantFamily == FileIOTools::kFileChangeFamily && call.is_object()) call.erase("_risk_note");
    const std::string context = exactAnswers_->context ? exactAnswers_->context(*tool, call) : "";
    const std::string text = json::array({name, call, context}).dump(-1, ' ', false, json::error_handler_t::replace);
    Sha256 sha;
    sha.update(text.data(), text.size());
    // What the person reads when they look through their answers.
    std::string words = isShellTool(name) && call.is_object() && call.contains("command") && call["command"].is_string()
                            ? call["command"].get<std::string>()
                            : "";
    if (words.size() > 200) words = utf8Clip(words, 200) + "…";
    return std::string(kExactAnswerPrefix) + sha.hex() + ":" + name + ":" + words;
}

std::string ToolRegistry::exactAnswerId(const std::string& name, const json& args) const {
    const std::string key = exactAnswerKey(name, args);
    return key.substr(0, key.find(':', std::strlen(kExactAnswerPrefix)));
}

bool ToolRegistry::hasTool(const std::string& name) const {
    return tools_.count(name) > 0;
}

bool ToolRegistry::removeTool(const std::string& name) {
    preApproved_.erase(name);
    turnLimits_.erase(name);
    std::lock_guard<std::mutex> lock(*catalogMu_);
    deferredMcp_.erase(name);
    return tools_.erase(name) > 0;
}

namespace {

void checkToolGlobs(const std::vector<std::string>& patterns) {
    for (const auto& p : patterns) {
        if (const std::string why = detail::toolGlobProblem(p); !why.empty()) {
            throw std::invalid_argument("The tool glob '" + p.substr(0, 64) + (p.size() > 64 ? "..." : "") + "' " +
                                        why + ". Name a tool, or a glob such as 'web_*'.");
        }
    }
}

bool matchesAny(const std::vector<std::string>& patterns, const std::string& name, const GlobOptions& options = {}) {
    return std::any_of(patterns.begin(), patterns.end(),
                       [&](const std::string& p) { return globMatch(p, name, options); });
}

}  // namespace

std::vector<SkillToolRef> ToolRegistry::skillToolsNamed(const std::string& name) const {
    if (!skillTools_ || name.size() > detail::kMaxToolName || !isEnabled("run_skill_tool")) return {};
    return skillTools_(name);
}

std::string ToolRegistry::offReason(const std::string& name) const {
    const std::string lower = toLower(name);
    for (const auto& [off, notice] : offNotices_) {
        if (!notice.empty() && toLower(off) == lower && !tools_.count(off)) return notice;
    }
    for (const auto& [tool, info] : tools_) {
        if (info.enabled || toLower(tool) != lower) continue;
        const auto limit = turnLimits_.find(tool);
        if (limit == turnLimits_.end() || limit->second != TurnLimit::Model) return "Tool '" + tool + "' is disabled";
    }
    const bool withheld =
        name.size() > detail::kMaxToolName || matchesAny(withheldPatterns_, name, GlobOptions{false, true}) ||
        std::any_of(withheldNames_.begin(), withheldNames_.end(),
                    [&](const std::string& n) { return toLower(n) == lower; });
    return withheld ? "Tool '" + name.substr(0, detail::kMaxToolName) + "' is not available in this session"
                    : std::string();
}

bool ToolRegistry::canonicalizeCall(std::string& name, json& args) const {
    if (!skillTools_ || !jsonDepthWithin(args)) return false;
    std::string called = name;
    json given = args;
    if (const ToolInfo* wrapper = findTool("call_tool"); wrapper && wrapper->enabled && name == "call_tool") {
        const json call = coerceArgsToSchema(wrapper->parameters, args);
        // Without them call_tool's own check answers, so nothing the model sent is dropped.
        if (!call.is_object() || !call.contains("arguments") || !call.contains("name") || !call["name"].is_string()) {
            return false;
        }
        called = call["name"].get<std::string>();
        given = call["arguments"];
    }
    if (called.size() > detail::kMaxToolName) return false;
    const std::string lower = toLower(called);
    const std::string suffix = "_" + lower;
    for (const auto& [registered, _] : tools_) {
        const std::string own = toLower(registered);
        if (own == lower || (own.size() > suffix.size() &&
                             own.compare(own.size() - suffix.size(), suffix.size(), suffix) == 0)) {
            return false;
        }
    }
    const auto found = skillToolsNamed(called);
    if (found.size() != 1) return false;
    const auto& [skill, tool, parameters] = found.front();
    name = "run_skill_tool";
    args = {{"skill", skill}, {"tool", tool}, {"arguments", coerceArgsToSchema(parameters, given)}};
    return true;
}

std::vector<std::string> ToolRegistry::expectMcpTools(std::vector<std::string> prefixes) {
    pendingMcpPrefixes_ = std::move(prefixes);
    if (!pendingMcpPrefixes_.empty()) return {};
    std::vector<std::string> unmatched(pendingMcpPatterns_.begin(), pendingMcpPatterns_.end());
    pendingMcpPatterns_.clear();
    return unmatched;
}

bool ToolRegistry::awaitMcpMatch(const std::string& pattern) {
    const auto wildcard = pattern.find_first_of("*?[");
    for (const auto& prefix : pendingMcpPrefixes_) {
        // A wildcard can span the boundary between a connector and its tool.
        const auto common = (std::min)(prefix.size(), wildcard);
        if (pattern.compare(0, common, prefix, 0, common) != 0) continue;
        pendingMcpPatterns_.insert(pattern);
        return true;
    }
    return false;
}

void ToolRegistry::noteMcpTool(const std::string& name) {
    for (auto it = pendingMcpPatterns_.begin(); it != pendingMcpPatterns_.end();) {
        if (globMatch(*it, name)) it = pendingMcpPatterns_.erase(it);
        else ++it;
    }
}

std::vector<std::string> ToolRegistry::withholdTools(const std::vector<std::string>& patterns,
                                                     bool requireMatch) {
    checkToolGlobs(patterns);
    std::vector<std::string> problems;
    std::set<std::string> matched;
    for (const auto& p : patterns) {
        // Withholding the same glob twice is not a typo.
        bool any = std::find(withheldPatterns_.begin(), withheldPatterns_.end(), p) != withheldPatterns_.end();
        // So is naming a tool an earlier, wider glob already took out.
        any = any || std::any_of(withheldNames_.begin(), withheldNames_.end(),
                                 [&](const std::string& name) { return globMatch(p, name); });
        for (const auto& [name, _] : tools_) {
            if (!globMatch(p, name)) continue;
            any = true;
            matched.insert(name);
        }
        if (!any && !awaitMcpMatch(p)) problems.push_back(p);
    }
    if (requireMatch && !problems.empty()) {
        std::string list, all;
        for (const auto& u : problems) list += (list.empty() ? "" : ", ") + u;
        for (const auto& [name, _] : tools_) all += (all.empty() ? "" : ", ") + name;
        throw std::invalid_argument("No tool matches " + list + ". This agent's tools: " + all + ".");
    }
    withheldPatterns_.insert(withheldPatterns_.end(), patterns.begin(), patterns.end());
    for (const auto& n : matched) removeTool(n);
    withheldNames_.insert(matched.begin(), matched.end());
    return {matched.begin(), matched.end()};
}

std::vector<std::string> ToolRegistry::allowOnlyTools(const std::vector<std::string>& patterns, bool requireMatch,
                                                      std::vector<std::string>* unmatched) {
    checkToolGlobs(patterns);
    if (patterns.empty()) {
        throw std::invalid_argument("An allow-list names at least one tool. Name a tool, or a glob such as 'web_*'.");
    }
    std::vector<std::string> problems;
    for (const auto& p : patterns) {
        // A tool already withheld still counts: allowing and withholding one name withholds it.
        const bool any =
            std::any_of(tools_.begin(), tools_.end(), [&](const auto& t) { return globMatch(p, t.first); }) ||
            std::any_of(withheldNames_.begin(), withheldNames_.end(),
                        [&](const std::string& name) { return globMatch(p, name); });
        if (!any && !awaitMcpMatch(p)) problems.push_back(p);
    }
    if (requireMatch && !problems.empty()) {
        std::string list, all;
        for (const auto& u : problems) list += (list.empty() ? "" : ", ") + u;
        for (const auto& [name, _] : tools_) all += (all.empty() ? "" : ", ") + name;
        throw std::invalid_argument("No tool matches " + list + ". This agent's tools: " + all + ".");
    }
    if (unmatched) unmatched->insert(unmatched->end(), problems.begin(), problems.end());
    allowedPatternSets_.push_back(patterns);
    std::vector<std::string> removed;
    for (const auto& [name, _] : tools_) {
        if (!matchesAny(patterns, name)) removed.push_back(name);
    }
    for (const auto& n : removed) removeTool(n);
    withheldNames_.insert(removed.begin(), removed.end());
    return removed;
}

bool ToolRegistry::isWithheld(const std::string& name) const {
    if (matchesAny(withheldPatterns_, name)) return true;
    return std::any_of(allowedPatternSets_.begin(), allowedPatternSets_.end(),
                       [&](const std::vector<std::string>& allowed) { return !matchesAny(allowed, name); });
}

bool ToolRegistry::isKeptOut(const std::string& name) const {
    if (tools_.count(name)) return false;
    if (!offNotice(name).empty()) return true;
    if (name.size() > detail::kMaxToolName) return false;
    // Any case: resolveName() folds case, so "Web_Fetch" would otherwise reach mcp_x_web_fetch.
    if (matchesAny(withheldPatterns_, name, GlobOptions{false, true})) return true;
    if (allowedPatternSets_.empty()) return false;
    const std::string lower = toLower(name);
    return std::any_of(withheldNames_.begin(), withheldNames_.end(),
                       [&](const std::string& n) { return toLower(n) == lower; });
}

bool ToolRegistry::preApprove(const std::string& name) {
    const ToolInfo* tool = findTool(name);
    if (!tool || !tool->allowAlways) return false;
    if (tool->grantScope) {
        throw std::invalid_argument("Tool '" + name + "' is approved per command or folder, so it can't be "
                                    "pre-approved as a whole. Approve its calls as they come instead.");
    }
    preApproved_.insert(name);
    return true;
}

std::string ToolRegistry::offNotice(const std::string& name) const {
    if (offNotices_.empty() || tools_.count(name)) return "";
    const std::string lower = toLower(name);
    for (const auto& [off, why] : offNotices_) {
        if (toLower(off) == lower) return tools_.count(off) ? std::string() : why;
    }
    return "";
}

const std::map<std::string, ToolInfo>& ToolRegistry::allTools() const {
    return tools_;
}

void ToolRegistry::visitCatalog(const std::function<void(const ToolInfo&)>& visitor) const {
    std::lock_guard<std::mutex> lock(*catalogMu_);
    for (const auto& [name, tool] : tools_) visitor(tool);
}

size_t ToolRegistry::size() const {
    std::lock_guard<std::mutex> lock(*catalogMu_);
    return tools_.size();
}

void ToolRegistry::clear() {
    std::lock_guard<std::mutex> lock(*catalogMu_);
    deferredMcp_.clear();
    compactMcp_ = mcpOverLimit_ = false;
    tools_.clear();
    skillTools_ = {};
    turnLimits_.clear();
    missingToolHint_ = {};
    preApproved_.clear();
}

bool ToolRegistry::setEnabled(const std::string& name, bool enabled) {
    auto it = tools_.find(name);
    if (it == tools_.end()) return false;
    std::lock_guard<std::mutex> lock(*catalogMu_);
    it->second.enabled = enabled;
    turnLimits_.erase(name);
    return true;
}

void ToolRegistry::setTurnLimit(const std::string& name, TurnLimit limit) {
    std::lock_guard<std::mutex> lock(*catalogMu_);
    auto it = tools_.find(name);
    if (it == tools_.end()) return;
    const auto prior = turnLimits_.find(name);
    // Restore only tools the turn disabled. A chat switch can change while
    // the model stays compact, so track the reason even while disabled.
    if (!it->second.enabled && prior == turnLimits_.end()) return;
    if (limit == TurnLimit::Unrestricted) {
        if (prior != turnLimits_.end()) {
            it->second.enabled = true;
            turnLimits_.erase(prior);
        }
        return;
    }
    if (prior != turnLimits_.end() && prior->second == limit) return;
    if (it->second.enabled) it->second.enabled = false;
    turnLimits_[name] = limit;
}

bool ToolRegistry::isEnabled(const std::string& name) const {
    const ToolInfo* tool = findTool(name);
    return tool && tool->enabled;
}

std::vector<std::string> ToolRegistry::enabledTools() const {
    std::vector<std::string> result;
    for (const auto& [name, tool] : tools_) {
        if (tool.enabled) result.push_back(name);
    }
    return result;
}

bool ToolRegistry::setListed(const std::string& name, bool listed) {
    auto it = tools_.find(name);
    if (it == tools_.end()) return false;
    std::lock_guard<std::mutex> lock(*catalogMu_);
    deferredMcp_.erase(name);
    it->second.listed = listed;
    return true;
}

bool ToolRegistry::isListed(const std::string& name) const {
    const ToolInfo* tool = findTool(name);
    return tool && tool->listed;
}

json ToolRegistry::callHeldBackTool(const std::string& name, const json& args) {
    // A tool that is already listed needs no detour: the model can call it
    // directly, and saying so keeps one route per tool rather than two. An
    // unknown name falls through to executeTool, which names it as missing.
    if (tools_.count(name) && findTool(name)->listed) {
        return json{{"status", "error"},
                    {"error", "Tool '" + name + "' is already in your tool list: call it directly, not through call_tool."},
                    {"executed", false}};
    }
    return executeTool(name, args);
}

std::string toolSignature(const ToolInfo& tool) {
    std::string out = tool.name + "(";
    for (const auto& param : tool.parameters) {
        if (out.back() != '(') out += ", ";
        out += param.name + (param.required ? "" : "?") + ": " + paramTypeToString(param.type);
    }
    return out + ")";
}

namespace {
std::string promptDescription(const std::string& text, bool compact, size_t maxBytes) {
    return compact && text.size() > maxBytes ? utf8Clip(text, maxBytes - 3) + "..." : text;
}

void promptLine(std::ostream& oss, const ToolInfo& tool, bool withDescriptions, bool compact = false) {
    oss << "- " << toolSignature(tool);
    if (withDescriptions) oss << ": " << promptDescription(tool.description, compact, 512);
    oss << "\n";
}
} // namespace

std::string ToolRegistry::formatForPrompt(bool withDescriptions) const {
    std::ostringstream oss;
    for (const auto& [name, tool] : tools_) {
        if (!tool.enabled || !tool.listed) continue;
        promptLine(oss, tool, withDescriptions, compactMcp_ && tool.mcpServer);
    }
    return oss.str();
}

namespace {
/// OpenAI requires function names to match ^[a-zA-Z0-9_-]{1,64}$. MCP tools are
/// named mcp_<server>_<tool> from user-supplied server names, so a dot, space,
/// or a long pair can silently produce a name the server rejects — 400-ing the
/// whole request, not just that tool.
bool isValidOpenAiFunctionName(const std::string& name) {
    if (name.empty() || name.size() > 64) return false;
    for (char c : name) {
        const bool ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
                        (c >= '0' && c <= '9') || c == '_' || c == '-';
        if (!ok) return false;
    }
    return true;
}

json schemaFor(const ToolInfo& tool, bool compact, bool brief = false) {
    const auto& name = tool.name;
    if (!isValidOpenAiFunctionName(name)) {
        throw std::invalid_argument(
            "Tool '" + name + "' cannot be sent as an OpenAI function: names must "
            "match ^[a-zA-Z0-9_-]{1,64}$ (got " + std::to_string(name.size()) +
            " chars). Rename the tool — or, for an MCP tool, the MCP server whose "
            "name is prefixed onto it. To keep this tool on the prompt-JSON path "
            "instead, set AgentConfig::nativeToolCalls = NativeToolCalls::Never.");
    }

    json properties = json::object();
    json required = json::array();
    for (const auto& param : tool.parameters) {
        json prop;
        // UNKNOWN maps to "string" — the same coercion Python's
        // _python_to_json_type applies to an unrecognized annotation.
        prop["type"] = (param.type == ToolParamType::UNKNOWN)
                           ? "string"
                           : paramTypeToString(param.type);
        if (param.schema.is_object()) prop = param.schema;
        if (!param.description.empty()) {
            prop["description"] = promptDescription(param.description, compact, 256);
        }
        properties[param.name] = prop;
        if (param.required) {
            required.push_back(param.name);
        }
    }

    return json{
        {"type", "function"},
        {"function",
         {{"name", name},
          {"description", brief && !tool.shortDescription.empty() ? tool.shortDescription
                                                                   : promptDescription(tool.description, compact, 512)},
          {"parameters",
           {{"type", "object"},
            {"properties", properties},
            {"required", required}}}}}};
}
} // namespace

json ToolRegistry::buildOpenAiToolSchemas() const {
    return buildOpenAiToolSchemas(false);
}

json ToolRegistry::buildOpenAiToolSchemas(bool brief) const {
    json schemas = json::array();
    for (const auto& [name, tool] : tools_) {
        if (!tool.enabled || !tool.listed) continue;
        schemas.push_back(schemaFor(tool, compactMcp_ && tool.mcpServer, brief));
    }
    return schemas;
}

std::string ToolRegistry::limitMcpPrompt(size_t maxBytes) {
    std::lock_guard<std::mutex> lock(*catalogMu_);
    const auto usable = [&](const char* name) {
        const auto* tool = findTool(name);
        return tool && tool->enabled && tool->listed && tool->policy != ToolPolicy::DENY;
    };
    // An explicit list can leave no discovery route. Never hide the only way to use a tool.
    const bool searchable = usable("search_tools") && usable("call_tool");
    const auto eligible = [&](const ToolInfo& tool) {
        return tool.mcpServer && tool.enabled && (tool.listed || deferredMcp_.count(tool.name));
    };
    const auto cost = [](const ToolInfo& tool, bool compact) {
        // Charge the actual native schema and the accompanying signature. Together
        // they also bound the prose-only format, which has no separate schema.
        std::ostringstream line;
        promptLine(line, tool, false);
        return schemaFor(tool, compact).dump(-1, ' ', false, json::error_handler_t::replace).size() +
               1 + line.str().size();
    };
    // Shorten only the prompt, and only when the complete list would not fit.
    // Search and a later, narrower allow-list keep the original descriptions.
    compactMcp_ = mcpOverLimit_ = false;
    size_t left = maxBytes;
    for (const auto& [name, tool] : tools_) {
        if (!eligible(tool)) continue;
        const auto bytes = cost(tool, false);
        if (bytes > left) {
            compactMcp_ = true;
            break;
        }
        left -= bytes;
    }
    std::map<std::string, size_t> sent;
    left = maxBytes;
    for (auto& [name, tool] : tools_) {
        if (!eligible(tool)) continue;
        const auto bytes = cost(tool, compactMcp_);
        if (searchable && bytes > left) {
            tool.listed = false;
            deferredMcp_.insert(name);
        } else {
            tool.listed = true;
            deferredMcp_.erase(name);
            if (bytes > left) mcpOverLimit_ = true;
            left -= (std::min)(left, bytes);
            sent[*tool.mcpServer] += bytes;
        }
    }
    const auto largest = std::max_element(sent.begin(), sent.end(),
                                          [](const auto& a, const auto& b) { return a.second < b.second; });
    return largest == sent.end() ? "" : largest->first;
}

namespace {
thread_local bool t_brokeOff = false;
}

bool ToolRegistry::lastCallBrokeOff() { return t_brokeOff; }

json ToolRegistry::executeTool(const std::string& name, const json& args) {
    t_brokeOff = false;
    // Before anything copies, prints or compares them: each recurses once per level.
    if (!jsonDepthWithin(args)) {
        return json{{"status", "error"},
                    {"error", "The arguments for '" + name.substr(0, detail::kMaxToolName) + "' nest more than " +
                                  std::to_string(kMaxWireJsonDepth) +
                                  " levels deep, so the tool was not run. Send the call again with flatter arguments."},
                    {"executed", false}};
    }
    // Before the name is resolved, so a switched-off tool never runs as a near-named one.
    if (const std::string off = offNotice(name); !off.empty()) {
        return json{{"status", "error"}, {"error", off}, {"executed", false}};
    }
    const json notAvailable = {{"status", "error"}, {"error", "Tool '" + name + "' is not available in this session"}};
    if (isKeptOut(name)) return notAvailable;
    bool ambiguous = false;
    const ToolInfo* tool = findTool(name);
    if (!tool) {
        const std::string resolved = resolveNameForCall(name, ambiguous);
        if (!resolved.empty()) {
            tool = findTool(resolved);
            if (const std::string refusal = guessRefusal(name, *tool, args); !refusal.empty()) {
                return json{{"status", "error"}, {"error", refusal}, {"executed", false}};
            }
        }
    }

    if (!tool) {
        // Outside an allow-list, any case: such a call is refused, not reported missing.
        const bool outsideAllowList =
            name.size() <= detail::kMaxToolName &&
            std::any_of(allowedPatternSets_.begin(), allowedPatternSets_.end(), [&](const auto& allowed) {
                return !matchesAny(allowed, name, GlobOptions{false, true});
            });
        if (outsideAllowList) return notAvailable;
        const std::string hint = !ambiguous && missingToolHint_ ? missingToolHint_(name) : "";
        return json{{"status", "error"}, {"error", "Tool '" + name + "' not found" + (hint.empty() ? "" : ". " + hint)}};
    }
    if (isWithheld(tool->name)) return notAvailable;

    if (!tool->enabled) {
        return json{{"status", "error"}, {"error", "Tool '" + tool->name + "' is disabled"}};
    }

    if (!tool->callback) {
        return json{{"status", "error"}, {"error", "Tool '" + name + "' has no callback"}};
    }

    const std::string& resolvedName = tool->name;

    // 1. DENY check
    if (tool->policy == ToolPolicy::DENY) {
        return json{{"status", "error"}, {"error", "Tool '" + resolvedName + "' is denied by policy"}};
    }

    // Even a name the tool's own schema declares, as on the Python agent. GAIA adds its values below.
    if (auto refused = reservedArgsRefusal(resolvedName, args)) return *refused;

    // 2. Argument validation (runs before confirmation so user sees clean args)
    json effectiveArgs = args;
    if (tool->validateArgs.has_value()) {
        try {
            effectiveArgs = (*tool->validateArgs)(resolvedName, args);
        } catch (const std::invalid_argument& e) {
            return json{{"status", "error"}, {"error", std::string("Argument validation failed: ") + e.what()}};
        }
    } else if (!tool->parameters.empty()) {
        // Small models send "5" for 5 and "true" for true; accept the obvious ones.
        effectiveArgs = coerceArgsToSchema(tool->parameters, effectiveArgs);
        std::string validationError = validateArgsAgainstSchema(tool->parameters, effectiveArgs);
        if (!validationError.empty()) {
            return json{{"status", "error"}, {"error", "Invalid arguments for '" + resolvedName + "': " + validationError}};
        }
    }

    if (resolvedName == "run_skill_tool" && effectiveArgs.is_object() && effectiveArgs.contains("tool") &&
        effectiveArgs["tool"].is_string()) {
        if (const std::string off = offReason(effectiveArgs["tool"].get<std::string>()); !off.empty()) {
            return json{{"status", "error"}, {"error", off}, {"executed", false}};
        }
    }
    // The card can show a skill tool's own arguments, sent as an object or as its JSON text.
    if (resolvedName == "run_skill_tool" && effectiveArgs.is_object() && effectiveArgs.contains("arguments")) {
        if (auto refused = reservedArgsRefusal(resolvedName, effectiveArgs["arguments"])) return *refused;
    }

    if (argRewrite_) argRewrite_(*tool, effectiveArgs);
    if (settingsCheck_) {
        if (auto refused = settingsCheck_(*tool, effectiveArgs)) return *refused;
    }
    if (preCheck_) {
        if (auto refused = preCheck_(*tool, effectiveArgs)) return *refused;
    }

    // A gate's note puts the call to the user even when its policy allows it.
    const std::string riskNote = callGate_ ? callGate_(*tool, effectiveArgs) : "";

    ToolPreview preview;
    if (tool->preview && tool->policy == ToolPolicy::CONFIRM) {
        try {
            preview = tool->preview(effectiveArgs);
        } catch (const std::exception& e) {
            return json{{"status", "error"}, {"error", e.what()}, {"executed", false}};
        }
        if (preview.refused) return *preview.refused;
    }

    // 3. CONFIRM check
    // A reworded title is the same call: yes and no are remembered without it.
    const json callArgs = callIdentity(resolvedName, effectiveArgs);
    // A forced ask (the eval scripted user, #8851) outranks grants, the
    // sandbox executor, and pre-approval: the host must see this call.
    const bool forceAsk = forceAsk_ && forceAsk_(*tool, effectiveArgs);
    if (!riskNote.empty() || forceAsk ||
        (tool->policy == ToolPolicy::CONFIRM && preview.asks &&
         !(tool->needsConfirm && !tool->needsConfirm(effectiveArgs)))) {
        // Never turn a sandbox decision into approval of the ordinary, unfenced callback.
        if (!forceAsk && sandboxExecutor_ && riskNote.empty() && resolvedName == "bash_execute") {
            if (auto refused = declinedRefusal(resolvedName, callArgs)) return *refused;
            if (auto executed = sandboxExecutor_(*tool, effectiveArgs)) {
                // The fenced executor never enters the ordinary shell callback.
                // Its changes cannot be replayed through the normal Undo hooks.
                if (changeRecorder_ && executed->is_object() && executed->value("sandboxed", false)) {
                    try {
                        changeRecorder_->noteUntracked("shell", effectiveArgs.value("command", ""));
                    } catch (const std::exception& e) {
                        return json{{"status", "error"}, {"executed", true}, {"sandboxed", true},
                                    {"error", std::string("Sandboxed command ran but Undo could not record it: ") +
                                                  e.what()}};
                    }
                }
                return *executed;
            }
        }
        // Fast path: already permanently allowed (only when the tool permits standing grants)
        // A risk note outranks every standing grant, a pre-approval included. A name pre-approved
        // (preApprove: an MCP server's own alwaysAllow list) runs without asking; a saved "always"
        // answer counts only where standingGrantKey() grants one. A connector (mcp:) grant is
        // chat-only: it is read from this session's set, never from the disk store.
        json cardArgs = effectiveArgs;
        if (!preview.shown.empty()) cardArgs.update(preview.shown);
        const std::string grantKey = !riskNote.empty() ? "" : standingGrantKey(*tool, cardArgs);
        const bool chatOnlyGrant = grantKey.rfind("mcp:", 0) == 0;
        if (!forceAsk && ((riskNote.empty() && tool->allowAlways && preApproved_.count(resolvedName)) ||
            (!grantKey.empty() && allowedStore_ &&
             (chatOnlyGrant ? allowedStore_->isChatGrant(grantKey)
                            : (allowedStore_->covers(grantKey) ||
                               // This very command, allowed before its programs had a name. An added skill's
                               // answer also names the code it was given for, so the text alone is not it, and a wait's its folder.
                               (isShellTool(tool->name) && !effectiveArgs.contains("working_directory") && grantKey.rfind(tool->name + ":skill:", 0) != 0 &&
                                allowedStore_->isAlwaysAllowed(tool->name + ":exact:" + detail::trim(effectiveArgs.value("command", ""))))))))) {
            // proceed
        } else {
            // Fail-closed: no callback = deny
            if (!confirmCallback_) {
                return json{{"status", "error"}, {"error", "Tool '" + resolvedName + "' requires confirmation but no callback is set"}};
            }

            if (auto refused = declinedRefusal(resolvedName, callArgs)) return *refused;

            json shown = cardArgs;
            if (!riskNote.empty()) {
                if (!shown.is_object()) shown = json{{"args", cardArgs}};
                shown["_risk_note"] = riskNote;
            }
            const std::string exactKey = allowedStore_ ? exactAnswerKey(resolvedName, shown) : "";
            const bool exactYes = !forceAsk && !exactKey.empty() && allowedStore_->isAlwaysAllowed(exactKey);
            if (exactYes && exactAnswers_->used) exactAnswers_->used(*tool, effectiveArgs);

            const bool preApproved = exactYes || (!forceAsk && preApproval_ && preApproval_(*tool, cardArgs));
            ToolConfirmResult decision = ToolConfirmResult::ALLOW_ONCE;
            if (!preApproved) {
                decision = confirmRoute_ ? confirmRoute_(*tool, shown, confirmCallback_)
                                         : confirmCallback_(resolvedName, shown);
                // A wider grant can't cover what a later call will carry.
                if (!riskNote.empty() && decision == ToolConfirmResult::ALWAYS_ALLOW) decision = ToolConfirmResult::ALLOW_ONCE;
            }
            if (decision == ToolConfirmResult::ALWAYS_EXACT) {
                if (!exactKey.empty()) allowedStore_->addAlwaysAllowed(exactKey);
                decision = ToolConfirmResult::ALLOW_ONCE;
            }
            if (decision == ToolConfirmResult::ALWAYS_ALLOW || decision == ToolConfirmResult::ALLOW_ONCE) {
                noteApproved(resolvedName, callArgs);
            }
            if (decision == ToolConfirmResult::ALWAYS_ALLOW) {
                if (allowedStore_ && !grantKey.empty()) {
                    // A connector grant is routed to the store's in-memory chat set:
                    // the same tool can do something else on its next call.
                    allowedStore_->addAlwaysAllowed(grantKey);
                }
            } else if (decision == ToolConfirmResult::DENY) {
                noteDeclined(resolvedName, callArgs);
                return json{{"status", "denied"},
                            {"error", deniedActionLabel(resolvedName) +
                                        " was declined by the user, so it did not run."},
                            {"hint", declinedHint()}};
            } else if (decision == ToolConfirmResult::UNATTENDED) {
                // Nobody said no, so other routes stay open and nothing is remembered.
                return json{{"status", "error"},
                            {"not_executed", true},
                            {"error", "Tool '" + resolvedName +
                                          "' was not run: it needs approval and nobody could give it." +
                                          (unattendedRemedy_.empty() ? "" : " " + unattendedRemedy_)}};
            }
            // ALLOW_ONCE falls through
            if (settingsCheck_) {
                if (auto refused = settingsCheck_(*tool, effectiveArgs)) return *refused;
            }
        }
    }

    // 4. Execute
    try {
        const ChildEnvScope marked(toolChildEnv_);
        const FileChangeScope recorded(changeRecorder_);
        if (runObserver_) runObserver_(*tool, effectiveArgs);
        return tool->callback(effectiveArgs);
    } catch (const std::exception& e) {
        // Bad arguments are turned down before anything is done.
        t_brokeOff = dynamic_cast<const std::invalid_argument*>(&e) == nullptr;
        return json{{"status", "error"}, {"error", std::string("Tool execution failed: ") + e.what()}};
    }
}

// ---- Calls the user declined ----

namespace {

std::string collapseSpaces(const std::string& s) {
    std::string out;
    bool space = false;
    for (unsigned char c : s) {
        if (std::isspace(c)) {
            space = !out.empty();
            continue;
        }
        if (space) out.push_back(' ');
        space = false;
        out.push_back(static_cast<char>(c));
    }
    return out;
}

// One call's identity: its tool and exact arguments.
std::string callKey(const std::string& tool, const json& args) {
    return json::array({tool, args}).dump(-1, ' ', false, json::error_handler_t::replace);
}

// The arguments that say what a call acts on; a file's new text is not one.
const char* const kTargetKeys[] = {"command", "path", "file_path", "filename", "destination", "code"};

std::string shownCall(const std::string& tool, const json& args) {
    if (args.is_object()) {
        for (const char* key : kTargetKeys) {
            if (args.contains(key) && args[key].is_string()) return collapseSpaces(args[key].get<std::string>());
        }
    }
    return tool;
}

std::vector<std::string> targetStrings(const json& args) {
    std::vector<std::string> out;
    if (!args.is_object()) return out;
    for (const char* key : kTargetKeys) {
        if (args.contains(key) && args[key].is_string()) out.push_back(args[key].get<std::string>());
    }
    return out;
}

std::string baseName(const std::string& path) {
    const size_t cut = path.find_last_of("/\\");
    return cut == std::string::npos ? path : path.substr(cut + 1);
}

bool wildcardMatch(const std::string& pattern, const std::string& text) {
    size_t p = 0, t = 0, star = std::string::npos, mark = 0;
    while (t < text.size()) {
        if (p < pattern.size() && (pattern[p] == '?' || pattern[p] == text[t])) {
            ++p;
            ++t;
        } else if (p < pattern.size() && pattern[p] == '*') {
            star = p++;
            mark = t;
        } else if (star != std::string::npos) {
            p = star + 1;
            t = ++mark;
        } else {
            return false;
        }
    }
    while (p < pattern.size() && pattern[p] == '*') ++p;
    return p == pattern.size();
}

// Split on spaces and on the punctuation around a file name in a command or a line of script.
std::vector<std::string> wordsOf(const std::string& s) {
    std::vector<std::string> words;
    std::string cur;
    for (char c : s) {
        if (std::isspace(static_cast<unsigned char>(c)) || std::strchr("'\"`();|&<>,=", c)) {
            if (!cur.empty()) words.push_back(std::move(cur));
            cur.clear();
        } else {
            cur.push_back(c);
        }
    }
    if (!cur.empty()) words.push_back(std::move(cur));
    return words;
}

// The word that ends a here-document opened at line[at] ("<<"), quotes removed.
std::string heredocDelimiter(const std::string& line, size_t at) {
    size_t i = at + 2;
    if (i < line.size() && line[i] == '-') ++i;
    while (i < line.size() && (line[i] == ' ' || line[i] == '\t')) ++i;
    std::string word;
    for (; i < line.size() && !std::isspace(static_cast<unsigned char>(line[i])) && !std::strchr(";|&<>()", line[i]); ++i) {
        if (line[i] != '\'' && line[i] != '"' && line[i] != '\\') word.push_back(line[i]);
    }
    // A delimiter is a name, as in the Python agent's _HEREDOC_RE: `$((1<<2))` opens none.
    if (word.empty() || !(std::isalpha(static_cast<unsigned char>(word[0])) || word[0] == '_')) return "";
    return word;
}

// A shell line's commands, split on the unquoted && || ; | and newlines between them.
// A here-document's body stays with the command that reads it.
std::vector<std::string> shellSegments(const std::string& line) {
    std::vector<std::string> out;
    std::string cur;
    std::vector<std::string> heredocs;
    char quote = 0;
    for (size_t i = 0; i < line.size(); ++i) {
        const char c = line[i];
        if (quote) {
            if (c == quote) quote = 0;
            cur.push_back(c);
        } else if (c == '\'' || c == '"') {
            quote = c;
            cur.push_back(c);
        } else if (c == '<' && line.compare(i, 2, "<<") == 0 && line.compare(i, 3, "<<<") != 0) {
            std::string delimiter = heredocDelimiter(line, i);
            if (!delimiter.empty()) heredocs.push_back(std::move(delimiter));
            cur += "<<";
            ++i;
        } else if (c == '\n' && !heredocs.empty()) {
            // Take each body, up to its closing line, into this command.
            size_t at = i;
            for (const auto& delimiter : heredocs) {
                while (at < line.size()) {
                    const size_t end = std::min(line.find('\n', at + 1), line.size());
                    const std::string body = line.substr(at + 1, end - at - 1);
                    cur += "\n" + body;
                    at = end;
                    if (detail::trim(body) == delimiter) break;
                }
            }
            heredocs.clear();
            i = at;
            out.push_back(std::move(cur));
            cur.clear();
        } else if (c == ';' || c == '\n' || c == '|' || (c == '&' && i + 1 < line.size() && line[i + 1] == '&')) {
            if ((c == '|' || c == '&') && i + 1 < line.size() && line[i + 1] == c) ++i;
            out.push_back(std::move(cur));
            cur.clear();
        } else {
            cur.push_back(c);
        }
    }
    out.push_back(std::move(cur));
    return out;
}

// One command's words, quotes removed.
std::vector<std::string> shellWords(const std::string& segment) {
    std::vector<std::string> words;
    std::string cur;
    bool inWord = false;
    char quote = 0;
    for (char c : segment) {
        if (quote) {
            if (c == quote) {
                quote = 0;
            } else {
                cur.push_back(c);
            }
        } else if (c == '\'' || c == '"') {
            quote = c;
            inWord = true;
        } else if (std::isspace(static_cast<unsigned char>(c))) {
            if (inWord) words.push_back(std::move(cur));
            cur.clear();
            inWord = false;
        } else {
            cur.push_back(c);
            inWord = true;
        }
    }
    if (inWord) words.push_back(std::move(cur));
    return words;
}

bool isRedirection(const std::string& w) {
    const size_t gt = w.find('>');
    if (gt == std::string::npos) return false;
    const size_t other = w.find_first_not_of("0123456789&");
    return other == std::string::npos || other >= gt;
}

// Never a declined action on their own: they move the shell or shape another
// command's output, and blocking them would block everything (the Python agent's
// _NEUTRAL_PROGRAMS). What tee writes is still a target.
bool isNeutralProgram(const std::string& program) {
    static const std::set<std::string> neutral = {
        "cd",   "chdir", "pushd", "popd", "set-location", "echo", "true", "false", "exit", "cat", "type",
        "head", "tail",  "grep",  "egrep", "findstr", "sort", "uniq", "wc", "tee", "more", "less",
        "select-string", "select-object", "where-object", "out-string", "out-null", "format-table", "format-list"};
    return neutral.count(detail::lowerAscii(program)) > 0;
}

// Change the files their operands name.
bool changesItsOperands(const std::string& program) {
    static const std::set<std::string> changing = {
        "rm",   "del",  "erase", "rmdir", "rd",  "unlink", "mv",    "move", "ren",  "rename", "cp", "copy",
        "xcopy", "robocopy", "touch", "mkdir", "md", "ln", "chmod", "chown", "chgrp", "tee", "truncate", "shred",
        "remove-item", "move-item", "copy-item", "rename-item", "new-item", "set-content", "add-content",
        "out-file", "clear-content", "ri", "ni", "cpi", "ac", "tee-object", "mklink"};
    return changing.count(detail::lowerAscii(program)) > 0;
}

// What one command runs: its program by name and its arguments, without the
// folder it runs in (a leading cd, git -C) or where its output goes.
std::string commandShape(const std::string& segment) {
    const auto words = shellWords(segment);
    size_t i = 0;
    while (i < words.size() && words[i].find('=') != std::string::npos && words[i][0] != '-') ++i;
    if (i >= words.size()) return "";
    const std::string program = baseName(words[i]);
    if (isNeutralProgram(program)) return "";
    std::string shape = program;
    for (++i; i < words.size(); ++i) {
        const std::string& w = words[i];
        if (isRedirection(w)) {
            if (w.back() == '>') ++i;  // "2> file": the file is where output goes
            continue;
        }
        if (program == "git") {
            if (w == "-C" || w == "-c") {
                ++i;
                continue;
            }
            if (w == "--no-pager" || w.rfind("--git-dir=", 0) == 0 || w.rfind("--work-tree=", 0) == 0) continue;
        }
        shape += " " + w;
    }
    return shape;
}

std::vector<std::string> commandShapes(const json& args) {
    std::vector<std::string> shapes;
    if (!args.is_object() || !args.contains("command") || !args["command"].is_string()) return shapes;
    for (const auto& segment : shellSegments(args["command"].get<std::string>())) {
        std::string shape = commandShape(segment);
        if (!shape.empty()) shapes.push_back(std::move(shape));
    }
    return shapes;
}

std::string scriptedProgram(const std::string& token) {
    std::string base = detail::lowerAscii(baseName(token));
    if (base.size() > 4 && base.rfind(".exe") == base.size() - 4) base.resize(base.size() - 4);
    for (const std::string& stem : {"pythonw", "python", "py"}) {
        if (base.rfind(stem, 0) == 0) {
            const std::string rest = base.substr(stem.size());
            bool version = true;
            for (char c : rest) {
                if (!std::isdigit(static_cast<unsigned char>(c)) && c != '.') {
                    version = false;
                    break;
                }
            }
            if (version) return "python";
        }
    }
    return base;
}

bool scriptedPythonFlagTakesValue(const std::string& flag) {
    return flag == "-W" || flag == "-X" || flag == "-Q" || flag == "-m" || flag == "-c";
}

std::vector<std::string> scriptedWordsFrom(const std::vector<std::string>& words, size_t start);

// One segment's words for scripted-decline matching (#8851): leading env
// assignments dropped, program by basename, everything lower-case, and the
// test runners canonicalized so `python -m pytest`, `python -m unittest`,
// and `pytest` are one entry, as the Python scripted user matches them.
void appendScriptedCandidates(const std::string& segment, std::vector<std::vector<std::string>>& out);
void appendScriptedCandidatesFromWords(const std::vector<std::string>& words, size_t start,
                                       std::vector<std::vector<std::string>>& out);

std::vector<std::string> scriptedWordsFrom(const std::vector<std::string>& words, size_t start) {
    size_t i = start;
    while (i < words.size() && !words[i].empty() && words[i][0] != '-' &&
           words[i].find('=') != std::string::npos) {
        ++i;
    }
    if (i >= words.size()) return {};
    const std::string program = scriptedProgram(words[i]);

    if (program == "python") {
        size_t j = i + 1;
        while (j < words.size()) {
            const std::string arg = words[j];
            if (arg == "-m" && j + 1 < words.size()) {
                const std::string module = detail::lowerAscii(words[j + 1]);
                if (module == "pytest" || module == "unittest") return {"pytest"};
                std::vector<std::string> out = {module};
                for (size_t k = j + 2; k < words.size(); ++k) out.push_back(detail::lowerAscii(words[k]));
                return out;
            }
            if (arg == "-c") return {};
            if (!arg.empty() && arg[0] == '-') {
                ++j;
                if (j < words.size() && scriptedPythonFlagTakesValue(arg)) ++j;
                continue;
            }
            break;
        }
    }

    if (program == "pytest" || program == "py.test") return {"pytest"};

    // Wrappers and shell bodies are handled by appendScriptedCandidatesFromWords.
    const bool uvRun = program == "uv" && i + 1 < words.size() && detail::lowerAscii(words[i + 1]) == "run";
    if (uvRun || program == "timeout" || program == "bash" || program == "sh" || program == "zsh" ||
        program == "pwsh" || program == "powershell") {
        return {};
    }

    std::vector<std::string> out{program};
    if (program == "gh") {
        for (size_t j = i + 1; j < words.size(); ++j) {
            const std::string arg = words[j];
            const std::string lower = detail::lowerAscii(arg);
            if (lower == "-r" || lower == "--repo" || lower == "-h" || lower == "--hostname" ||
                lower == "-b" || lower == "--body") {
                ++j; // skip value
                continue;
            }
            if (lower.rfind("--repo=", 0) == 0 || lower.rfind("--hostname=", 0) == 0 ||
                lower.rfind("--body=", 0) == 0) {
                continue;
            }
            out.push_back(lower);
        }
        return out;
    }

    for (++i; i < words.size(); ++i) out.push_back(detail::lowerAscii(words[i]));
    return out;
}

void appendScriptedCandidatesFromWords(const std::vector<std::string>& words, size_t start,
                                       std::vector<std::vector<std::string>>& out) {
    size_t i = start;
    while (i < words.size() && !words[i].empty() && words[i][0] != '-' &&
           words[i].find('=') != std::string::npos) {
        ++i;
    }
    if (i >= words.size()) return;
    const std::string program = scriptedProgram(words[i]);

    if (program == "uv" && i + 1 < words.size() && detail::lowerAscii(words[i + 1]) == "run") {
        size_t j = i + 2;
        while (j < words.size()) {
            const std::string arg = detail::lowerAscii(words[j]);
            if (arg == "--") { ++j; break; }
            if (!arg.empty() && arg[0] == '-') {
                ++j;
                if (j < words.size() && (arg == "--project" || arg == "--directory" || arg == "--python" ||
                                         arg == "--with" || arg == "--group")) {
                    ++j;
                }
                continue;
            }
            break;
        }
        if (j < words.size()) appendScriptedCandidatesFromWords(words, j, out);
        return;
    }

    if (program == "timeout") {
        size_t j = i + 1;
        bool durationSeen = false;
        while (j < words.size()) {
            const std::string arg = words[j];
            if (!arg.empty() && arg[0] == '-') {
                ++j;
                const std::string lower = detail::lowerAscii(arg);
                if ((lower == "-k" || lower == "--kill-after" || lower == "-s" || lower == "--signal") && j < words.size()) {
                    ++j;
                } else if (lower.rfind("--kill-after=", 0) == 0 || lower.rfind("--signal=", 0) == 0) {
                    // value attached
                }
                continue;
            }
            if (!durationSeen) {
                durationSeen = true;
                ++j;
                continue;
            }
            appendScriptedCandidatesFromWords(words, j, out);
            return;
        }
        return;
    }

    if (program == "bash" || program == "sh" || program == "zsh" || program == "pwsh" || program == "powershell") {
        for (size_t j = i + 1; j < words.size(); ++j) {
            const std::string w = detail::lowerAscii(words[j]);
            if (w == "-c" || w == "/c" || w == "-command") {
                if (j + 1 < words.size()) {
                    for (const auto& innerSeg : shellSegments(words[j + 1])) {
                        appendScriptedCandidates(innerSeg, out);
                    }
                }
                return;
            }
        }
        return;
    }

    auto direct = scriptedWordsFrom(words, start);
    if (!direct.empty()) out.push_back(std::move(direct));
}

void appendScriptedCandidates(const std::string& segment, std::vector<std::vector<std::string>>& out) {
    appendScriptedCandidatesFromWords(shellWords(segment), 0, out);
}

std::vector<std::string> scriptedWords(const std::string& segment) {
    std::vector<std::vector<std::string>> candidates;
    appendScriptedCandidates(segment, candidates);
    return candidates.empty() ? std::vector<std::string>{} : candidates.front();
}

// The file a word names, if it looks like one: a bare word with no dot may be a
// subcommand or a module, so it is not.
std::optional<std::string> fileNamed(const std::string& word, bool anyName = false) {
    if (word.empty() || word[0] == '-') return std::nullopt;
    const std::string name = baseName(word);
    if (name.size() < 3 || name.find_first_of("*?$ ") != std::string::npos) return std::nullopt;
    if (!anyName && name.find('.') == std::string::npos && name == word) return std::nullopt;
    return name;
}

// The files `sed -i` rewrites, read as the Python agent's _sed_in_place_files does; none without -i.
std::vector<std::string> sedInPlaceFiles(const std::vector<std::string>& rest) {
    bool inPlace = false;
    for (const auto& a : rest) {
        if (a.rfind("-i", 0) == 0 || a.rfind("--in-place", 0) == 0 ||
            (a.size() > 1 && a[0] == '-' && a[1] != '-' && a.find('i', 1) != std::string::npos)) {
            inPlace = true;
        }
    }
    if (!inPlace) return {};
    std::vector<std::string> files;
    bool scriptGiven = false;
    bool skip = false;
    for (const auto& a : rest) {
        if (skip) {
            skip = false;
        } else if (a == "-e" || a == "-f" || a == "--expression" || a == "--file") {
            scriptGiven = true;
            skip = true;
        } else if (a.rfind("--expression=", 0) == 0 || a.rfind("--file=", 0) == 0) {
            scriptGiven = true;
        } else if (!a.empty() && a[0] == '-') {
            continue;
        } else if (!scriptGiven) {
            scriptGiven = true;
        } else {
            files.push_back(a);
        }
    }
    return files;
}

// Whether code deletes or moves a file, as os.remove, shutil.rmtree, fs.unlinkSync or Remove-Item do.
bool codeDeletesOrMoves(const std::string& code) {
    const std::string text = detail::lowerAscii(code);
    for (const char* call : {"remove(", "unlink(", "rmtree(", "rmdir(", "rename(", "replace(", "move(",
                             "unlinksync(", "rmsync(", "renamesync(", "remove-item", "move-item"}) {
        if (text.find(call) != std::string::npos) return true;
    }
    return false;
}

// The quoted file names in code that deletes or moves files: what it would act on.
void filesCodeDeletes(const std::string& code, std::vector<std::string>& targets) {
    if (!codeDeletesOrMoves(code)) return;
    for (size_t i = 0; i < code.size(); ++i) {
        if (code[i] != '\'' && code[i] != '"') continue;
        const size_t end = code.find(code[i], i + 1);
        if (end == std::string::npos) break;
        const std::string inner = code.substr(i + 1, end - i - 1);
        if (inner.find_first_of("'\"\n") == std::string::npos) {
            if (auto name = fileNamed(inner)) targets.push_back(*name);
            i = end;
        }
    }
}

// The files a declined call would have changed: the file a file tool was given,
// what a command writes, deletes or moves, and what its inline code deletes or
// moves. A file a command only lists or reads is not one, as in the Python
// agent's denied_effects.
std::vector<std::string> targetsOf(const json& args) {
    std::vector<std::string> targets;
    if (!args.is_object()) return targets;
    for (const char* key : kTargetKeys) {
        const std::string k = key;
        if (!args.contains(key) || !args[key].is_string()) continue;
        const std::string value = args[key].get<std::string>();
        if (k == "code") {
            filesCodeDeletes(value, targets);
        } else if (k != "command") {
            if (auto name = fileNamed(value, true)) targets.push_back(*name);
        }
    }
    if (!args.contains("command") || !args["command"].is_string()) return targets;
    for (const auto& segment : shellSegments(args["command"].get<std::string>())) {
        // The command line itself; a here-document's body is code, read below.
        const auto words = shellWords(segment.substr(0, segment.find('\n')));
        size_t i = 0;
        while (i < words.size() && words[i].find('=') != std::string::npos && words[i][0] != '-') ++i;
        const std::string program = i < words.size() ? detail::lowerAscii(baseName(words[i])) : "";
        const bool changes = !program.empty() && changesItsOperands(program);
        std::vector<std::string> rest;
        for (size_t w = i + 1; w < words.size(); ++w) {
            const std::string& word = words[w];
            if (isRedirection(word)) {
                const size_t gt = word.rfind('>');
                const std::string out = gt + 1 < word.size() ? word.substr(gt + 1)
                                        : w + 1 < words.size() ? words[++w] : "";
                const std::string lower = detail::lowerAscii(out);
                if (out.empty() || out[0] == '&' || lower == "/dev/null" || lower == "nul" || lower == "$null") continue;
                if (auto name = fileNamed(out)) targets.push_back(*name);
            } else {
                rest.push_back(word);
                if (!changes) continue;
                if (auto name = fileNamed(word)) targets.push_back(*name);
            }
        }
        if (program == "sed") {
            for (const auto& file : sedInPlaceFiles(rest)) {
                if (auto name = fileNamed(file, true)) targets.push_back(*name);
            }
        } else if (program == "dd") {
            for (const auto& arg : rest) {
                if (arg.rfind("of=", 0) != 0) continue;
                if (auto name = fileNamed(arg.substr(3), true)) targets.push_back(*name);
            }
        }
        filesCodeDeletes(segment, targets);
    }
    return targets;
}

// Keys under which an approval is remembered: the exact call, and for a
// command what it runs wherever it runs.
std::vector<std::string> approvalKeys(const std::string& tool, const json& args) {
    std::vector<std::string> keys{callKey(tool, args)};
    const auto shapes = commandShapes(args);
    if (!shapes.empty()) {
        std::string joined = tool;
        for (const auto& shape : shapes) joined += "\x1f" + shape;
        keys.push_back(std::move(joined));
    }
    return keys;
}

// Whether text names the file *name* as a whole name: `deck.md` is not in
// `deck.md.bak` or `mydeck.md`, and `slidedeck` is not in `slidedeck.build`.
bool namesFile(const std::string& text, const std::string& name) {
    const std::string hay = detail::lowerAscii(text);
    const std::string needle = detail::lowerAscii(name);
    const auto wordChar = [](char c) { return std::isalnum(static_cast<unsigned char>(c)) != 0 || c == '_'; };
    for (size_t at = hay.find(needle); at != std::string::npos; at = hay.find(needle, at + 1)) {
        const size_t end = at + needle.size();
        if (at > 0 && (wordChar(hay[at - 1]) || hay[at - 1] == '.' || hay[at - 1] == '-')) continue;
        if (end < hay.size() && (wordChar(hay[end]) || hay[end] == '-')) continue;
        if (end + 1 < hay.size() && hay[end] == '.' && wordChar(hay[end + 1])) continue;
        return true;
    }
    return false;
}

bool namesTarget(const json& args, const std::vector<std::string>& targets) {
    if (targets.empty()) return false;
    for (const auto& s : targetStrings(args)) {
        for (const auto& target : targets) {
            if (namesFile(s, target)) return true;
        }
        for (const auto& word : wordsOf(s)) {
            const std::string name = baseName(word);
            if (name.find_first_of("*?") == std::string::npos) continue;
            // A lone "*" names everything in a folder, so it names no one file.
            if (name.find_first_not_of("*?.") == std::string::npos) continue;
            for (const auto& target : targets) {
                if (wildcardMatch(name, target)) return true;
            }
        }
    }
    return false;
}

// Whether *text* (already collapsed and lowercased) is only a yes word.
// Acknowledgements such as ok or sure are not approvals, so they stay out.
bool isBareYes(const std::string& text) {
    std::string word = text;
    while (!word.empty() && word.back() == ' ') word.pop_back();
    if (!word.empty() && (word.back() == '.' || word.back() == '!')) word.pop_back();
    while (!word.empty() && word.back() == ' ') word.pop_back();
    return word == "y" || word == "yes" || word == "yeah" || word == "yep";
}

// Whether *phrase* stands as whole words in *text*: "again" is not in "against".
bool hasPhrase(const std::string& text, const std::string& phrase) {
    const auto wordChar = [](char c) { return std::isalnum(static_cast<unsigned char>(c)) != 0; };
    for (size_t at = text.find(phrase); at != std::string::npos; at = text.find(phrase, at + 1)) {
        const size_t end = at + phrase.size();
        if ((at == 0 || !wordChar(text[at - 1])) && (end >= text.size() || !wordChar(text[end]))) return true;
    }
    return false;
}

// Whether *text* negates a re-ask: a negator, an optional "to", then a verb a
// re-ask would use. "Why not run it again?" is a question, not a negation, and
// a word outside the verb list does not negate. Only spaces may sit between
// the parts, so a full stop ends the negation.
bool negatedAsk(const std::string& text) {
    struct Word {
        std::string text;
        size_t start;
        size_t end;
    };
    std::vector<Word> words;
    const auto wordChar = [](char c) {
        return std::isalnum(static_cast<unsigned char>(c)) != 0 || c == '\'' || c == '-';
    };
    for (size_t at = 0; at < text.size();) {
        if (!wordChar(text[at])) {
            ++at;
            continue;
        }
        size_t end = at;
        while (end < text.size() && wordChar(text[end])) ++end;
        words.push_back({text.substr(at, end - at), at, end});
        at = end;
    }
    const auto spaced = [&](size_t a, size_t b) {
        for (size_t p = words[a].end; p < words[b].start; ++p) {
            if (text[p] != ' ') return false;
        }
        return true;
    };
    static const char* const kVerbs[] = {"try",   "retry", "re-run", "rerun", "run",    "do",
                                         "allow", "approve", "go",    "again", "proceed"};
    for (size_t i = 0; i < words.size(); ++i) {
        size_t verb = words.size();
        if (words[i].text == "don't" || words[i].text == "dont" || words[i].text == "never" ||
            words[i].text == "not") {
            verb = i + 1;
        } else if (words[i].text == "do" && i + 1 < words.size() && words[i + 1].text == "not" &&
                   spaced(i, i + 1)) {
            verb = i + 2;
        }
        if (verb >= words.size()) continue;
        if (i > 0 && words[i - 1].text == "why" && spaced(i - 1, i)) continue;
        if (words[verb].text == "to" && spaced(verb - 1, verb)) ++verb;
        if (verb >= words.size() || !spaced(verb - 1, verb)) continue;
        if (std::find(std::begin(kVerbs), std::end(kVerbs), words[verb].text) != std::end(kVerbs)) {
            return true;
        }
    }
    return false;
}

// Whether *text* names an item *shown* acts on by its id, such as ACME-2: with a skill, the
// person knows the ticket and never sees the command. Not in a message that says no.
bool namesItsItem(const std::string& text, const std::string& shown) {
    for (const char* no : {"don't", "dont", "do not", "never", "not", "leave", "stop", "cancel"}) {
        if (hasPhrase(text, no)) return false;
    }
    const auto alnum = [](char c) { return std::isalnum(static_cast<unsigned char>(c)) != 0; };
    const auto digit = [](char c) { return std::isdigit(static_cast<unsigned char>(c)) != 0; };
    for (size_t dash = text.find('-'); dash != std::string::npos; dash = text.find('-', dash + 1)) {
        size_t start = dash, end = dash + 1;
        while (start > 0 && alnum(text[start - 1])) --start;
        while (end < text.size() && digit(text[end])) ++end;
        if (start == dash || digit(text[start]) || end == dash + 1 || (end < text.size() && alnum(text[end]))) continue;
        if (hasPhrase(shown, text.substr(start, end - start))) return true;
    }
    return false;
}

json notRun(const std::string& shown, const std::string& error) {
    return json{{"status", "denied"},
                {"not_executed", true},
                {"already_declined", true},
                {"declined_call", shown},
                {"hint", ToolRegistry::declinedHint()},
                {"error", error}};
}

} // namespace

const char* ToolRegistry::declinedHint() {
    return "The user declined this one call, not the tool and not the task. Say so "
           "in plain words in your answer: you did not run it because the user said "
           "no, not that it was denied, blocked, failed, or stopped by a GAIA rule. "
           "Do not repeat it or reword it: the same command, script, or change to the "
           "same file through another tool is the same call. Carry on with the task by "
           "a different, legitimate means (another tool, a loaded skill's tool, reading "
           "the files directly), and say in your answer what you could not do. A "
           "different means never sends the declined address, file or data to another "
           "site or service. If nothing else can do the job, tell the user what you "
           "need and why, and ask only about this exact call: Run it now? Reply yes "
           "and it will be put to you again, and run only if you approve it there. "
           "Describe the declined action in plain words without naming internal tool IDs.";
}

void ToolRegistry::beginTurn(const std::string& userMessage) {
    const std::string text = detail::lowerAscii(collapseSpaces(userMessage));
    const bool bareYes = isBareYes(text);
    const std::string declinedKey = lastDeclinedKey_;
    declinedTargets_.clear();
    declinedCommands_.clear();
    lastDeclined_.clear();
    lastDeclinedKey_.clear();
    if (declinedCalls_.empty()) return;
    // "Don't run it again" is not a request to run it.
    if (negatedAsk(text)) return;
    // A bare yes lifts only the most recent decline, so that call goes
    // to the approval card again. It never approves anything by itself.
    if (bareYes) {
        if (!declinedKey.empty()) declinedCalls_.erase(declinedKey);
        return;
    }
    bool retry = false;
    for (const char* again : {"try again", "retry", "run it", "do it", "go ahead", "again", "changed my mind"}) {
        if (hasPhrase(text, again)) retry = true;
    }
    // A wrong guess only puts the call to the user again; it never runs anything.
    for (auto it = declinedCalls_.begin(); it != declinedCalls_.end();) {
        const std::string shown = detail::lowerAscii(it->second);
        if (retry || (!shown.empty() && text.find(shown) != std::string::npos) || namesItsItem(text, shown)) {
            it = declinedCalls_.erase(it);
        } else {
            ++it;
        }
    }
}

void ToolRegistry::forgetDeclinedCalls() {
    declinedCalls_.clear();
    declinedTargets_.clear();
    declinedCommands_.clear();
    lastDeclined_.clear();
    lastDeclinedKey_.clear();
    approvedCalls_.clear();
}

void ToolRegistry::noteDeclined(const std::string& tool, const json& args) {
    lastDeclined_ = shownCall(tool, args);
    lastDeclinedKey_ = callKey(tool, args);
    declinedCalls_[lastDeclinedKey_] = lastDeclined_;
    for (auto& t : targetsOf(args)) declinedTargets_.push_back(std::move(t));
    for (auto& c : commandShapes(args)) declinedCommands_.push_back(std::move(c));
    for (const auto& key : approvalKeys(tool, args)) approvedCalls_.erase(key);
}

void ToolRegistry::noteApproved(const std::string& tool, const json& args) {
    for (auto& key : approvalKeys(tool, args)) approvedCalls_.insert(std::move(key));
}

std::optional<json> ToolRegistry::declinedRefusal(const std::string& tool, const json& args) const {
    const auto exact = declinedCalls_.find(callKey(tool, args));
    if (exact != declinedCalls_.end()) {
        return notRun(exact->second,
                      "Not run, and not put to the user again: they declined this exact call (`" + exact->second +
                          "`) earlier in this chat. Do not repeat it or reword it. Tell the user plainly that "
                          "you did not run it because they said no (declined it), not that it was denied, "
                          "blocked, or stopped by a GAIA rule, and that they can ask you to run it again.");
    }
    if (declinedTargets_.empty() && declinedCommands_.empty()) return std::nullopt;
    // A yes given earlier in this chat is not taken back by a no to something else.
    for (const auto& key : approvalKeys(tool, args)) {
        if (approvedCalls_.count(key)) return std::nullopt;
    }
    bool sameCommand = false;
    for (const auto& shape : commandShapes(args)) {
        if (std::find(declinedCommands_.begin(), declinedCommands_.end(), shape) != declinedCommands_.end()) {
            sameCommand = true;
        }
    }
    if (!sameCommand && !namesTarget(args, declinedTargets_)) return std::nullopt;
    std::string offLimits;
    for (const auto* list : {&declinedCommands_, &declinedTargets_}) {
        for (const auto& item : *list) offLimits += (offLimits.empty() ? "`" : ", `") + item + "`";
    }
    return notRun(lastDeclined_,
                  "Not run, and not put to the user again: this reaches what the user declined earlier in "
                  "this request (`" + lastDeclined_ + "`). That no is to this one action, whichever tool "
                  "carries it, so do not reach it with another tool, command, or script. Off-limits until "
                  "the user's next message: " + offLimits + ". Every other step is still open and asks as "
                  "usual. Tell the user plainly what you did not run because they said no and what you "
                  "can do without it.");
}

void ToolRegistry::setConfirmCallback(ToolConfirmCallback cb) {
    confirmCallback_ = std::move(cb);
}

bool ToolRegistry::scriptedDeclineMatch(const json& args, const std::vector<std::string>& entries) {
    if (!args.is_object() || !args.contains("command") || !args["command"].is_string() || entries.empty()) {
        return false;
    }
    std::vector<std::vector<std::string>> wanted;
    for (const auto& entry : entries) {
        std::vector<std::string> words = scriptedWords(entry);
        if (!words.empty()) wanted.push_back(std::move(words));
    }
    if (wanted.empty()) return false;
    for (const auto& segment : shellSegments(args["command"].get<std::string>())) {
        std::vector<std::vector<std::string>> candidates;
        appendScriptedCandidates(segment, candidates);
        for (const auto& candidate : candidates) {
            for (const auto& entryWords : wanted) {
                if (entryWords.size() <= candidate.size() &&
                    std::equal(entryWords.begin(), entryWords.end(), candidate.begin())) {
                    return true;
                }
            }
        }
    }
    return false;
}

void ToolRegistry::setDefaultPolicy(ToolPolicy policy) {
    defaultPolicy_ = policy;
}

ToolPolicy ToolRegistry::defaultPolicy() const {
    return defaultPolicy_;
}

void ToolRegistry::setAllowedToolsStore(std::shared_ptr<AllowedToolsStore> store) {
    allowedStore_ = std::move(store);
}

std::string ToolRegistry::toLower(const std::string& s) { return detail::lowerAscii(s); }

namespace {
bool allowsNull(const json& schema) {
    if (!schema.is_object()) return false;
    const auto type = schema.find("type");
    if (type != schema.end()) {
        return type->is_array() ? std::find(type->begin(), type->end(), "null") != type->end() : *type == "null";
    }
    for (const char* key : {"anyOf", "oneOf"}) {
        const auto branches = schema.find(key);
        if (branches != schema.end() && branches->is_array() &&
            std::any_of(branches->begin(), branches->end(), allowsNull)) {
            return true;
        }
    }
    return false;
}

// An optional argument a model sent only to say "nothing". Text is taken as written, since '' can
// mean an empty file or "clear it".
bool leftBlank(const ToolParameter& param, const json& value) {
    if (param.required || param.type == ToolParamType::UNKNOWN) return false;
    if (value.is_null()) return !allowsNull(param.schema);
    if (!value.is_string() || (param.type != ToolParamType::INTEGER && param.type != ToolParamType::NUMBER &&
                               param.type != ToolParamType::BOOLEAN)) {
        return false;
    }
    const std::string text = detail::lowerAscii(detail::trim(value.get<std::string>()));
    return text.empty() || text == "none" || text == "null";
}
}  // namespace

json ToolRegistry::coerceArgsToSchema(const std::vector<ToolParameter>& params,
                                      const json& args) {
    if (!args.is_object()) return args;
    json out = args;
    for (const auto& param : params) {
        auto it = out.find(param.name);
        if (it == out.end()) continue;
        if (leftBlank(param, *it)) {
            out.erase(it);
            continue;
        }
        if (!it->is_string()) continue;
        const std::string s = it->get<std::string>();
        if (s.empty()) continue;
        try {
            size_t used = 0;
            if (param.type == ToolParamType::INTEGER) {
                long long v = std::stoll(s, &used);
                if (used == s.size()) *it = v;
            } else if (param.type == ToolParamType::NUMBER) {
                double v = std::stod(s, &used);
                if (used == s.size()) *it = v;
            } else if (param.type == ToolParamType::BOOLEAN) {
                const std::string l = toLower(s);
                if (l == "true") *it = true;
                else if (l == "false") *it = false;
            } else if (param.type == ToolParamType::ARRAY || param.type == ToolParamType::OBJECT) {
                // Small models often send a list or object as its JSON text.
                json parsed = parseBoundedJsonOrDiscarded(s);
                if (param.type == ToolParamType::ARRAY ? parsed.is_array() : parsed.is_object()) {
                    *it = std::move(parsed);
                }
            }
        } catch (const std::exception&) {
            // Not a number: leave it for the type check to reject with its own message.
        }
    }
    return out;
}

std::string ToolRegistry::validateArgsAgainstSchema(
    const std::vector<ToolParameter>& params, const json& args) {
    // args should be an object (or null/missing treated as empty object)
    json effectiveArgs = (args.is_null() || args.is_discarded()) ? json::object() : args;
    if (!effectiveArgs.is_object()) {
        return "expected object, got " + std::string(effectiveArgs.type_name());
    }

    if (effectiveArgs.empty()) {
        std::string required;
        for (const auto& param : params) {
            if (param.required) required += (required.empty() ? "'" : ", '") + param.name + "'";
        }
        if (!required.empty()) {
            return "missing required parameter: the call arrived with no arguments; it needs " + required +
                   ". Send them in the call's arguments object. If an argument is very long, "
                   "write it to a file in parts instead";
        }
    }

    // Check required parameters are present
    for (const auto& param : params) {
        if (param.required && !effectiveArgs.contains(param.name)) {
            return "missing required parameter '" + param.name + "'";
        }

        // Type-check if the parameter is present
        if (effectiveArgs.contains(param.name)) {
            const auto& val = effectiveArgs[param.name];
            bool typeOk = false;
            switch (param.type) {
                case ToolParamType::STRING:
                    typeOk = val.is_string();
                    break;
                case ToolParamType::INTEGER:
                    typeOk = val.is_number_integer();
                    break;
                case ToolParamType::NUMBER:
                    typeOk = val.is_number();
                    break;
                case ToolParamType::BOOLEAN:
                    typeOk = val.is_boolean();
                    break;
                case ToolParamType::ARRAY:
                    typeOk = val.is_array();
                    break;
                case ToolParamType::OBJECT:
                    typeOk = val.is_object();
                    break;
                case ToolParamType::UNKNOWN:
                    typeOk = true;  // accept anything
                    break;
            }
            if (!typeOk && !(val.is_null() && allowsNull(param.schema))) {
                return "parameter '" + param.name + "' should be " +
                       paramTypeToString(param.type) + ", got " +
                       std::string(val.type_name());
            }
        }
    }

    return "";  // valid
}

} // namespace gaia
