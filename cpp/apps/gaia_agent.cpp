// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia_agent.h"

#include <algorithm>
#include <cctype>
#include <cstring>
#include <filesystem>
#include <regex>
#include <set>

#include <gaia/file_tools.h>
#include <gaia/security.h>
#include <gaia/shell_guards.h>

#include "bash_tools.h"

namespace gaia {

namespace fs = std::filesystem;

namespace {

// A string argument, or "" when it is missing or not a string (a model's call can be malformed).
std::string strArg(const json& args, const char* key) {
    if (!args.is_object()) return "";
    const auto it = args.find(key);
    return it != args.end() && it->is_string() ? it->get<std::string>() : std::string();
}

bool hasCommand(const json& args) {
    return args.is_object() && args.contains("command") && args["command"].is_string();
}

}  // namespace

GaiaAgent::GaiaAgent(const AgentConfig& config, const Options& options) : Agent(config), base_(options) {
    if (base_.skills) {
        skills_ = std::make_unique<SkillLibrary>();
        setSkillLoader(skills_.get());
    }
}

GaiaAgent::~GaiaAgent() = default;

std::vector<std::string> GaiaAgent::capabilities() const {
    std::vector<std::string> out;
    if (skills_) out.push_back("skills");
    if (recordsChanges()) out.push_back("undo");
    return out;
}

bool GaiaAgent::offers(const std::string& capability) const {
    const std::vector<std::string> all = capabilities();
    return std::find(all.begin(), all.end(), capability) != all.end();
}

json GaiaAgent::refusal(const std::string& why) {
    return json{{"status", "error"}, {"error", why}, {"executed", false}};
}

ShellSession& GaiaAgent::shellSession() const {
    return base_.shell ? *base_.shell : BashTools::defaultSession();
}

std::string GaiaAgent::shellFolder() const { return shellSession().cwd(); }

void GaiaAgent::ensureWorkspace() {
    if (workspaceReady_) return;
    workspaceReady_ = true;
    if (!base_.fullAccess) workspace_ = std::make_shared<Workspace>(base_.workspaceRoots);
}

void GaiaAgent::registerFileTools() {
    ensureWorkspace();
    auto& reg = toolRegistry();
    const std::shared_ptr<Workspace> ws = workspace_;
    const auto placed = [&ws](ToolInfo tool) {
        return ws ? Workspace::confine(std::move(tool), ws, {"path"}) : tool;
    };
    const auto changing = [&](ToolInfo tool) {
        tool = placed(std::move(tool));
        return recordsChanges() ? recorded(std::move(tool)) : tool;
    };
    reg.registerTool(adapt(placed(FileIOTools::fileRead())));
    reg.registerTool(adapt(changing(FileIOTools::fileWrite())));
    reg.registerTool(adapt(changing(FileIOTools::fileEdit())));
    reg.registerTool(adapt(placed(FileIOTools::fileSearch())));
}

bool GaiaAgent::readStaysInside(const std::string& command) const {
    const std::shared_ptr<Workspace> ws = workspace_;
    if (!ws) return false;
    const bool posix = !BashTools::detectShell().empty();
    std::string cmd = " " + command + " ";
    if (!isReadOnlyShellCommand(cmd, posix)) return false;
    ShellSession& session = shellSession();
    if (posix && !judgeShellCommand(command, session.cwd(), session.environment(), ws.get()).inside()) {
        return false;
    }
    // An exported PATH or preload decides which program `ls` is.
    for (const auto& [name, value] : session.environment()) {
        static const std::set<std::string> steering = {
            "PATH", "LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT", "DYLD_INSERT_LIBRARIES",
            "DYLD_LIBRARY_PATH", "GCONV_PATH", "BASH_ENV", "ENV", "PS4", "CDPATH", "PROMPT_COMMAND", "IFS"};
        std::string upper = name;
        std::transform(upper.begin(), upper.end(), upper.begin(),
                       [](unsigned char c) { return static_cast<char>(std::toupper(c)); });
        if (steering.count(upper)) return false;
    }
    for (const char* q : {" 2>/dev/null ", " >/dev/null ", " 2>nul ", " >nul ", " 2>&1 "}) {
        for (size_t at; (at = cmd.find(q)) != std::string::npos;) cmd.replace(at, std::strlen(q), " ");
    }
    std::vector<std::vector<std::string>> segments;
    if (!splitShellCommand(cmd, posix, segments)) return false;
    return ws->readsStayInside(segments, session.cwd());
}

void GaiaAgent::registerShellTool() {
    ensureWorkspace();
    auto& reg = toolRegistry();
    const std::shared_ptr<Workspace> ws = workspace_;
    if (!ws) {
        reg.registerTool(adapt(BashTools::bashExecute(base_.shell)));
        return;
    }
    const std::shared_ptr<ShellSession> shell = base_.shell;
    // Such a read runs without a card, and its `cd` to an attached file's folder isn't refused.
    const auto proven = [this](const json& args) { return readStaysInside(args.value("command", "")); };
    ToolInfo sh = Workspace::confineShell(
        BashTools::bashExecute(shell), ws, "command", !BashTools::detectShell().empty(), proven,
        [shell] { return (shell ? *shell : BashTools::defaultSession()).cwd(); });
    // A command approved unread (a script, an interpreter) can leave the shell outside the folders.
    ToolCallback runShell = std::move(sh.callback);
    sh.callback = [ws, shell, runShell](const json& args) -> json {
        ShellSession& session = shell ? *shell : BashTools::defaultSession();
        returnShellInside(*ws, session);
        json result = runShell(args);
        const std::string left = returnShellInside(*ws, session);
        if (!left.empty() && result.is_object()) {
            result["cwd"] = session.cwd();
            result["note"] = "The command left the shell in " + left + ", outside the folders this agent may "
                             "use, so the shell was moved back to " + session.cwd() + ".";
        }
        return result;
    };
    sh.needsConfirm = [proven](const json& args) { return !proven(args); };
    reg.registerTool(adapt(std::move(sh)));
}

void GaiaAgent::registerSkillTools() {
    if (skills_ && !skills_->skills().empty()) {
        skills_->registerTools(toolRegistry());
        skillToolsRegistered_ = true;
    }
}

void GaiaAgent::refreshSkills() {
    if (!skills_) return;
    skills_->refresh();
    const bool hasSkills = !skills_->skills().empty();
    if (hasSkills && !skillToolsRegistered_) {
        skills_->registerTools(toolRegistry());
        skillToolsRegistered_ = true;
    }
    for (const char* name : {"list_skills", "load_skill"}) {
        if (toolRegistry().hasTool(name) && toolRegistry().isEnabled(name) != hasSkills) {
            toolRegistry().setEnabled(name, hasSkills);
        }
    }
    rebuildSystemPrompt();
}

void GaiaAgent::scanHostileNames() {
    std::vector<std::string> hostile = shellguards::hostileNames(foldersInUse());
    std::lock_guard<std::mutex> lock(harnessMu_);
    turnHostileNames_ = std::move(hostile);
    hostileNamesScanned_ = true;
}

void GaiaAgent::installGuards() {
    ensureWorkspace();
    // The model means the script's own $; the shell would blank it and the script would still exit 0.
    toolRegistry().setArgRewrite([this](const ToolInfo& tool, json& args) {
        if (!isShellTool(tool.name) || !hasCommand(args)) return;
#ifdef _WIN32
        if (BashTools::detectShell().empty()) return;  // cmd and PowerShell don't expand $name in quotes this way
#endif
        std::string ran;  // the shell session keeps what earlier commands exported
        for (const auto& c : turnToolCalls()) {
            if (isShellTool(c.name) && hasCommand(c.args)) ran += c.args["command"].get<std::string>() + "\n";
        }
        args["command"] = shellguards::keepScriptDollars(args["command"].get<std::string>(), ran);
    });
    toolRegistry().setPreCheck(
        [this](const ToolInfo& tool, const json& args) -> std::optional<json> { return preCheck(tool, args); });
}

std::optional<json> GaiaAgent::preCheck(const ToolInfo& tool, const json& args) {
    if (auto refused = switchRefusal(tool, args)) return refused;
    const std::shared_ptr<Workspace> ws = workspace_;
    if (!ws) return std::nullopt;
    // Asks the user about each outside place the call names; "" once it may run.
    const auto openOutside = [this, &ws](const std::function<Workspace::Outside()>& judge) -> std::string {
        std::string asked;
        for (;;) {
            const Workspace::Outside out = judge();
            if (out.refusal.empty()) return "";
            if (!askPathAccess_ || out.askPath.empty() || out.askPath == asked) return out.refusal;
            asked = out.askPath;
            if (!askPathAccess_(asked)) {
                return "Refused: the user did not allow GAIA to use " + asked +
                       ". Don't ask again or reach it another way this turn. Tell the user what you "
                       "could not do without it. That no is for this turn only: if the user asks for it "
                       "again in a later message, try again so they can be asked.";
            }
            ws->addRoot(asked);
            std::lock_guard<std::mutex> lock(harnessMu_);
            openedFolders_.push_back(asked);
        }
    };
    // Refused here, the user is never asked to approve a location the tool would turn down.
    std::string why;
    if (isShellTool(tool.name)) {
        if (!hasCommand(args)) return std::nullopt;
        const std::string command = args["command"].get<std::string>();
        if (!readStaysInside(command)) {
            // A shell left in an attached file's folder opens nothing else there.
            const std::string beside = ws->attachedFileFolder(shellFolder());
            if (!beside.empty()) why = openOutside([&] { return ws->judgePath(beside); });
            if (why.empty()) {
                why = openOutside(
                    [&] { return ws->judgeCommand(command, !BashTools::detectShell().empty(), shellFolder()); });
            }
            // What the command reaches once the shell has expanded and resolved its words.
            if (why.empty()) {
                returnShellInside(*ws, shellSession());
                ShellJudgement judged;
                why = openOutside([&] {
                    judged = judgeShell(command);
                    if (judged.outsideWord.empty()) return Workspace::Outside{};
                    if (!judged.refusal.empty()) return Workspace::Outside{judged.refusal, ""};
                    return Workspace::Outside{ws->outsideRefusal(judged.outsideWord, judged.outsideWhy),
                                              judged.outsidePath};
                });
                if (why.empty() && !judged.opaque.empty() && base_.unattended) {
                    size_t cut = std::min<size_t>(command.size(), 80);
                    while (cut > 0 && cut < command.size() && (static_cast<unsigned char>(command[cut]) & 0xC0) == 0x80) --cut;
                    why = "Not run: `" + command.substr(0, cut) +
                          "` needs a person's approval, because " + judged.opaque +
                          ", so GAIA can't check that it stays inside the folders this agent may use. Nobody "
                          "can approve it in this run. Do the task with the file tools or with commands GAIA "
                          "can check (ls, cat, grep, cp, mv, mkdir and the like, on paths inside those "
                          "folders). If that can't be done, tell the user the exact command to run "
                          "themselves, or to start " + program() + " with --full-access.";
                }
            }
        }
        if (why.empty()) {
            bool scanned;
            {
                std::lock_guard<std::mutex> lock(harnessMu_);
                scanned = hostileNamesScanned_;
            }
            // Before any turn began, or in a harness whose own commands bring files in.
            if (!scanned || rescansHostileNames()) scanHostileNames();
            std::vector<std::string> names;
            {
                std::lock_guard<std::mutex> lock(harnessMu_);
                names = turnHostileNames_;
            }
            why = shellguards::unquotedHostileName(command, names);
        }
        // Advice, not safety: it reads the command with any very long word cut short, since
        // its patterns cost the square of one.
        if (why.empty()) why = shellAdvice(tool, textForChecks(command, 64 * 1024, 1024));
    } else if (args.is_object() && args.contains("path") && args["path"].is_string()) {
        const std::string path = args["path"].get<std::string>();
        const bool writes = tool.name == "file_write" || tool.name == "file_edit";
        why = openOutside([&] { return ws->judgePath(path); });
        if (why.empty()) why = fileAdvice(tool, args);
        if (why.empty() && writes) why = ws->sharedFileRefusal(path);
        if (why.empty() && writes && !acknowledgesGuard(turnRequest())) {
            const std::string guard = shellguards::guardedFileReason(fs::u8path(path));
            if (!guard.empty()) {
                why = path + " is guarded: " + guard +
                      ". Don't edit it or work around the guard. Tell the user what holds it, quote any release "
                      "step it documents, and ask before changing it.";
            }
        }
    }
    if (why.empty()) return std::nullopt;
    return refusal(why);
}

std::optional<json> GaiaAgent::switchRefusal(const ToolInfo& tool, const json& args) const {
    const bool offline = internetOff();
    if (!offline && !base_.webOff) return std::nullopt;
    // What an earlier command exported decides which program a later `$TOOL` is.
    std::map<std::string, std::string> shellEnv;
    std::string shellDir;
    if (tool.name == "bash_execute") {
        ShellSession& session = shellSession();
        shellEnv = session.environment();
        shellDir = session.cwd();
    }
    if (offline) {
        const std::string why = internetRefusal(tool, args, shellEnv, shellDir);
        if (!why.empty()) return refusal(why);
    }
    if (base_.webOff) {
        const std::string why = webFetchRefusal(tool, args, shellEnv, shellDir);
        if (!why.empty()) return refusal(why);
    }
    return std::nullopt;
}

std::string GaiaAgent::shellAdvice(const ToolInfo& tool, const std::string& advised) {
    std::string why = shellguards::oneLineBlockRefusal(advised);
    if (why.empty() && tool.name == "bash_execute") why = repeatedCommandAdvice(advised);
    return why;
}

bool GaiaAgent::acknowledgesGuard(const std::string& request) const {
    // Whole words: a folder named locked_config is not the user acknowledging a lock.
    static const std::regex mentionsLock(R"(\b(?:lock|locked|lockfile|managed|anyway)\b)", std::regex::icase);
    return std::regex_search(withoutPaths(request), mentionsLock);
}

std::string GaiaAgent::repeatedCommandAdvice(const std::string& advised) const {
    std::vector<CallSeen> earlier;
    for (const auto& c : turnToolCalls()) {
        json ranArgs = c.args;  // compare what ran, with the same dollars kept
        if (c.name == "bash_execute" && hasCommand(ranArgs)) {
            ranArgs["command"] = shellguards::keepScriptDollars(ranArgs["command"].get<std::string>());
        }
        earlier.push_back({c.name, ranArgs, c.output});
    }
    return repeatedCommandRefusal(advised, earlier);
}

std::string GaiaAgent::repeatedCommandRefusal(const std::string& command, const std::vector<CallSeen>& calls) {
    constexpr size_t kPrefix = 120;
    constexpr int kRuns = 3;
    // Waiting on something (a server coming up, a log growing) repeats on purpose.
    static const std::regex waits(R"(\b(?:sleep|until|while|watch|curl|wget|ping|tail|timeout)\b)");
    if (std::regex_search(command, waits)) return "";
    // Only back-to-back runs count: an edit in between may be the fix the rerun checks.
    std::vector<const CallSeen*> runs;
    for (auto it = calls.rbegin(); it != calls.rend() && static_cast<int>(runs.size()) < kRuns; ++it) {
        if (it->name != "bash_execute") return "";
        runs.push_back(&*it);
    }
    if (static_cast<int>(runs.size()) < kRuns) return "";
    const std::string key = command.substr(0, kPrefix);
    for (const CallSeen* r : runs) {
        if (strArg(r->args, "command").substr(0, kPrefix) != key || r->output != runs.front()->output) return "";
    }
    return "You have run nearly the same command " + std::to_string(kRuns) +
           " times in a row and it printed the same output each time; running it again won't change that. "
           "Answer from that output, or take a different approach.";
}

std::string GaiaAgent::withoutPaths(const std::string& text) {
    // A token holding a slash is a path; its folder names are not the user's words.
    std::string out;
    out.reserve(text.size());
    for (size_t i = 0; i < text.size();) {
        if (std::isspace(static_cast<unsigned char>(text[i]))) {
            out += text[i++];
            continue;
        }
        const size_t end = std::find_if(text.begin() + static_cast<std::ptrdiff_t>(i), text.end(),
                                        [](char c) { return std::isspace(static_cast<unsigned char>(c)) != 0; }) -
                           text.begin();
        const std::string token = text.substr(i, end - i);
        out += token.find_first_of("/\\") == std::string::npos ? token : std::string(" ");
        i = end;
    }
    return out;
}

std::string GaiaAgent::returnShellInside(const Workspace& ws, ShellSession& session) {
    const std::string at = session.cwd();
    if (ws.locate(at, "").allowed || !ws.attachedFileFolder(at).empty()) return "";
    const std::string start = session.startCwd();
    session.setCwd(ws.locate(start, "").allowed ? start : ws.roots().front());
    return at;
}

ShellJudgement GaiaAgent::judgeShell(const std::string& command) const {
    ShellSession& session = shellSession();
    if (BashTools::detectShell().empty()) {
        // cmd.exe: only its plain reads are understood.
        ShellJudgement out;
        if (!isReadOnlyShellCommand(command, false)) out.opaque = "cmd.exe runs it, and GAIA reads only bash commands";
        return out;
    }
    return judgeShellCommand(command, session.cwd(), session.environment(), workspace_.get());
}

std::string GaiaAgent::shellApprovalNote(const std::string& command) const {
    if (!workspace_) return "";
    const ShellJudgement judged = judgeShell(command);
    if (judged.opaque.empty()) return "";
    return "GAIA can't check where this command reads or writes: " + judged.opaque +
           ". It can reach files outside the folders this chat may use" +
           (base_.webOff ? ", and GAIA can't tell whether it goes online." : ".");
}

std::vector<std::string> GaiaAgent::foldersInUse() const {
    std::vector<std::string> folders = base_.workspaceRoots;
    std::lock_guard<std::mutex> lock(harnessMu_);
    folders.insert(folders.end(), openedFolders_.begin(), openedFolders_.end());
    return folders;
}

std::vector<std::string> GaiaAgent::openedFolders() const {
    std::lock_guard<std::mutex> lock(harnessMu_);
    return openedFolders_;
}

void GaiaAgent::setPathAccessPrompt(std::function<bool(const std::string& path)> ask) {
    askPathAccess_ = std::move(ask);
    if (workspace_ && askPathAccess_) {
        workspace_->setRemedy("That location can't be opened from this chat: if the user needs it, tell them so.");
    }
}

void GaiaAgent::setChangeRecorder(std::shared_ptr<TurnRecorder> recorder) {
    std::lock_guard<std::mutex> lock(harnessMu_);
    recorder_ = std::move(recorder);
}

std::shared_ptr<TurnRecorder> GaiaAgent::changeRecorder() const {
    std::lock_guard<std::mutex> lock(harnessMu_);
    return recorder_;
}

ToolInfo GaiaAgent::recorded(ToolInfo tool) {
    ToolCallback inner = std::move(tool.callback);
    const std::string name = tool.name;
    tool.callback = [this, inner = std::move(inner), name](const json& args) -> json {
        const std::shared_ptr<TurnRecorder> recorder = changeRecorder();
        const std::string path = strArg(args, "path");
        // A copy before the first change to each file, or no change at all. A path the tool
        // will refuse (a credential file, a device) is never copied.
        bool captured = false;
        if (recorder && !path.empty() && FileIOTools::refusesPath(path).empty() &&
            (!workspace_ || workspace_->checkPath(path).empty())) {
            try {
                captured = recorder->capture(path, name);
            } catch (const SnapshotError& e) {
                return json{{"status", "error"}, {"error", e.what()}};
            }
        }
        json result = inner(args);
        const bool failed = !result.is_object() || result.value("status", "") == "error" || result.contains("error");
        if (captured && failed) {
            // The tool turned the change down (old text not found, a stale read): keep no copy.
            try {
                recorder->discard(path);
            } catch (const SnapshotError& e) {
                if (result.is_object()) result["undo_warning"] = e.what();
            }
        }
        return result;
    };
    return tool;
}

}  // namespace gaia
