// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// One card for a job, not one per file: a card lists every new file (or named file to read) a model
// step puts in one folder, and its answer may cover that folder for the chat. Places are always judged
// after links are resolved, and once more when the tool runs.

#include "gaia_agent.h"

#include <algorithm>
#include <map>
#include <set>
#include <system_error>
#include <utility>

#include <gaia/approval_text.h>
#include <gaia/file_tools.h>
#include <gaia/secrets.h>
#include <gaia/security.h>
#include <gaia/shell_guard.h>

#include "bash_tools.h"
#include "path_utils.h"
#include "shell_words.h"
#include "text_util.h"

namespace fs = std::filesystem;

namespace gaia {

namespace {

constexpr const char* kOutsideNewNote =
    "This is outside this chat's folders. Allowing it once covers only what is shown here, and "
    "reading it back.";
constexpr const char* kOutsideExistingNote =
    "This file is already there, outside this chat's folders. Allowing it once covers only this change.";

std::string argOf(const json& args, const char* key) {
    return args.is_object() && args.contains(key) && args[key].is_string() ? args[key].get<std::string>() : "";
}

std::string nativePath(const std::string& path) { return fs::u8path(path).make_preferred().u8string(); }

// Where `path` leads once its links are followed, as the system spells it; "" when that can't be told.
std::string landing(const std::string& path) {
    const std::string at = path.empty() ? "" : resolveWriteTarget(paths::expandUser(path));
    return at.empty() ? "" : nativePath(at);
}

bool nothingAt(const std::string& path) {
    std::error_code ec;
    return fs::symlink_status(fs::u8path(path), ec).type() == fs::file_type::not_found;
}

bool isFile(const std::string& path) {
    std::error_code ec;
    return fs::is_regular_file(fs::u8path(path), ec);
}

std::string folderKey(const std::string& path) {
    return GaiaAgent::refusedPathKey(fs::u8path(path).parent_path().u8string());
}

// A write as a card lists it, and as a later call is matched to that card.
json listedWrite(const std::string& target, const json& args) {
    json file = {{"path", target}, {"content", argOf(args, "content")}};
    for (const char* flag : {"append", "new_line"}) {
        if (args.contains(flag) && args[flag].is_boolean() && args[flag].get<bool>()) file[flag] = true;
    }
    return file;
}

bool plainWrite(const json& args) {
    if (argOf(args, "path").empty() || !args.contains("content") || !args["content"].is_string()) return false;
    for (const char* flag : {"append", "new_line"}) {
        if (args.contains(flag) && !args[flag].is_boolean()) return false;
    }
    return true;
}

}  // namespace

std::string GaiaAgent::refusedPathKey(const std::string& path) {
    if (path.empty()) return "";
    const std::string resolved = resolveWriteTarget(path);
    const fs::path p = resolved.empty() ? fs::u8path(path).lexically_normal() : fs::u8path(resolved);
    std::string s = p.generic_u8string();
#ifdef _WIN32
    s = detail::lowerAscii(std::move(s));
#endif
    while (s.size() > 1 && s.back() == '/') s.pop_back();
    return s;
}

void GaiaAgent::setFileCards(FileCards cards) {
    fileCards_ = std::move(cards);
    if (fileCards_.askReads) {
        fileCards_.askReads = [this, ask = std::move(fileCards_.askReads)](const std::vector<std::string>& files,
                                                                            const std::string& grant) {
            const auto asked = std::chrono::steady_clock::now();
            const ToolConfirmResult answer = ask(files, grant);
            addApprovalWait(std::chrono::duration<double>(std::chrono::steady_clock::now() - asked).count());
            return answer;
        };
    }
    toolRegistry().setConfirmRoute([this](const ToolInfo& tool, const json& args, const ToolConfirmCallback& ask) {
        try {
            const ToolConfirmResult answer = putFileCard(tool, args, ask);
            if (answer != ToolConfirmResult::ALLOW_ONCE && answer != ToolConfirmResult::ALWAYS_ALLOW) approvedTarget_.clear();
            return answer;
        } catch (...) {
            approvedTarget_.clear();
            throw;
        }
    });
    rebuildSystemPrompt();
}

bool GaiaAgent::cardsShown() const { return fileCards_.shown && fileCards_.shown() && !preApprovalActive(); }

bool GaiaAgent::refusedThisTurn(const std::string& path) const {
    const std::string key = refusedPathKey(path);
    std::lock_guard<std::mutex> lock(turnListingMu_);
    return std::any_of(turnRefusedPaths_.begin(), turnRefusedPaths_.end(), [&](const std::string& refused) {
        return key == refused || refused == "/" ||
               (key.size() > refused.size() && key.compare(0, refused.size(), refused) == 0 && key[refused.size()] == '/');
    });
}

bool GaiaAgent::madeHere(const std::string& target) const {
    const auto made = madeFiles_.find(refusedPathKey(target));
    if (made == madeFiles_.end() || !isFile(target)) return false;
    std::error_code ec;
    if (fs::hard_link_count(fs::u8path(target), ec) > 1 || ec) return false;
    return !made->second.empty() && FileStateTracker::hashFile(target) == made->second;
}

bool GaiaAgent::holdsOnlyOurs(const std::string& folder) const {
    std::error_code ec;
    size_t files = 0;
    for (fs::directory_iterator it(fs::u8path(folder), ec), end; !ec && it != end; it.increment(ec)) {
        const std::string entry = nativePath(it->path().u8string());
        if (++files > madeFiles_.size() || fs::is_symlink(it->symlink_status(ec)) || ec || !madeHere(entry)) return false;
    }
    return !ec && files > 0;
}

namespace {
// Never a system, credential, hidden or broad folder: those are allowed one command at a time.
bool mayStayOpen(const std::string& place) {
    const fs::path at = fs::u8path(place);
    return credentialFileReason(place).empty() &&
           !FileIOTools::offerableFolder(isFile(place) ? place : (at / "x").u8string()).empty();
}

// Whether `command` seems only to look at files. It decides where the model is pointed, never what may run.
bool onlyLooks(const std::string& command, const std::string& cwd, const std::map<std::string, std::string>& env,
               const Workspace& ws) {
    static const std::set<std::string> lookers = {
        "awk", "basename", "cat", "cd", "cksum", "cmp", "column", "cut", "diff", "dir", "dirname", "du", "echo", "egrep",
        "false", "fgrep", "file", "find", "gawk", "grep", "head", "hexdump", "jq", "less", "ls", "md5sum", "more", "nl",
        "od", "printf", "pwd", "realpath", "rg", "sed", "sha1sum", "sha256sum", "sort", "stat", "tac", "tail", "test",
        "tr", "tree", "true", "type", "uniq", "wc", "xxd"};
    size_t commands = 0;
    for (const auto& words : detail::shellWords(command).segments) {
        if (words.empty()) continue;
        ++commands;
        if (!lookers.count(detail::programName(words[0]))) return false;
    }
    if (commands == 0) return false;
    const ShellJudgement judged = judgeShellCommand(command, cwd, env, &ws);
    return judged.hidden.empty() && judged.written.empty() && judged.changed.empty();
}
}  // namespace

// The file tools answer this from what GAIA wrote; the shell would ask for the whole folder first.
std::string GaiaAgent::ownFilesReadNote(const std::string& command,
                                        const std::function<std::string()>& outsidePlace) {
    ShellSession& session = options_.shell ? *options_.shell : BashTools::defaultSession();
    if (!workspace_ || !cardsShown() || madeFiles_.empty()) return "";
    const bool posix = !BashTools::detectShell().empty();
    const bool plainRead = isReadOnlyShellCommand(command, posix, session.cwd());
    if (!plainRead &&
        !(posix && onlyLooks(command, session.cwd(), session.environment(), *workspace_->forReading()))) {
        return "";
    }
    const std::string asked = outsidePlace();
    const std::string place = asked.empty() ? "" : nativePath(asked);
    if (place.empty() || refusedThisTurn(place) || (fileCards_.covers && !fileCards_.covers(place))) return "";
    const bool file = madeHere(place);
    if (!file && !holdsOnlyOurs(place)) return "";
    {
        std::lock_guard<std::mutex> lock(turnListingMu_);
        if (!turnOwnPlacesPointedAt_.insert(refusedPathKey(place)).second) return "";
    }
    return "Not run. " + place + (file ? " is a file you wrote" : " holds only files you wrote") +
           ", so file_search lists it and file_read opens its files without asking the user. Use those instead." +
           (plainRead ? "" : " Run this again only if the job needs what the command works out: the user is then asked.");
}

bool GaiaAgent::folderAnswered(const char* family, const std::string& target) const {
    if (!allowedToolsStore() || (fileCards_.covers && !fileCards_.covers(target))) return false;
    const std::string folder = FileIOTools::offerableFolder(target);
    return !folder.empty() && allowedToolsStore()->isAlwaysAllowed(std::string(family) + ":" + folder);
}

bool GaiaAgent::settlesOutsideFile(const ToolInfo& tool, const json& args) {
    const bool reads = tool.name == "file_read";
    const bool writes = tool.name == "file_write";
    if (!workspace_ || !askPathAccess_ || !fileCards_.shown) return false;
    // A folder grant only covers the destination. Exporting private passages needs its own card.
    if (writes && args.contains("from_document")) return false;
    if (tool.name == "file_search") {
        const std::string folder =
            workspace_->forReading()->judgePath(fileSearchScope(argOf(args, "path"), argOf(args, "pattern")).target).askPath;
        const std::string target = folder.empty() ? "" : nativePath(folder);
        if (target.empty() || refusedThisTurn(target) || (fileCards_.covers && !fileCards_.covers(target))) return false;
        if (!holdsOnlyOurs(target)) return false;
        outsideFile_ = OutsideFile{target, /*answered=*/true, /*gaiasOnly=*/true, /*reads=*/true};
        return true;
    }
    if (!reads && !writes && tool.name != "file_edit") return false;
    const std::string path = argOf(args, "path");
    const Workspace::Outside out =
        (reads ? workspace_->forReading() : std::shared_ptr<const Workspace>(workspace_))->judgePath(path);
    if (out.refusal.empty() || out.askPath.empty()) return false;
    const std::string target = nativePath(out.askPath);
    if (refusedThisTurn(target)) return false;
    const bool isNew = nothingAt(target);
    if (folderAnswered(FileIOTools::kNewFilesFamily, target) && ((writes && isNew) || madeHere(target))) {
        outsideFile_ = OutsideFile{target, /*answered=*/true, /*gaiasOnly=*/true, reads};
        return true;
    }
    if (!reads && changeable_.count(refusedPathKey(target)) && isFile(target) && allowedToolsStore() &&
        (!fileCards_.covers || fileCards_.covers(target))) {
        const std::string changes = standingGrantKey(tool, {{"path", target}});
        if (!changes.empty() && allowedToolsStore()->isAlwaysAllowed(changes)) {
            outsideFile_ = OutsideFile{target, true, false, false};
            return true;
        }
    }
    if (reads) {
        if (!isFile(target)) return false;
        // What it wrote, unchanged since: reading it back tells GAIA nothing new.
        if (madeHere(target) && FileIOTools::sharesCard(target) && (!fileCards_.covers || fileCards_.covers(target))) {
            outsideFile_ = OutsideFile{target, true, true, true};
            return true;
        }
        if (folderAnswered(FileIOTools::kFileReadsFamily, target)) {
            outsideFile_ = OutsideFile{target, true, false, true};
            return true;
        }
        return cardsShown() && opensReads(target);
    }
    if (!writes || !cardsShown()) return false;
    // The older answer, "changes to files in", already opens a new file without a card.
    const std::string changes = standingGrantKey(tool, {{"path", target}});
    if (isNew && !changes.empty() && allowedToolsStore() && allowedToolsStore()->isAlwaysAllowed(changes)) return false;
    outsideFile_ = OutsideFile{target, false, isNew, false};
    return true;
}

std::string GaiaAgent::outsideFileNote(const std::string& tool) const {
    if (!outsideFile_ || outsideFile_->reads || (tool != "file_write" && tool != "file_edit")) return "";
    return outsideFile_->gaiasOnly ? kOutsideNewNote : kOutsideExistingNote;
}

// Asks about every file this step still reads in the folder; false leaves `target` to the folder card.
bool GaiaAgent::opensReads(const std::string& target) {
    if (!fileCards_.askReads || !FileIOTools::sharesCard(target)) return false;
    if (fileCards_.covers && !fileCards_.covers(target)) return false;
    const auto view = workspace_->forReading();
    std::vector<std::string> files = {target};
    for (const auto& [name, args] : stepCallsLeft()) {
        if (toolRegistry().resolveName(name) != "file_read") continue;
        const std::string ask = view->judgePath(argOf(args, "path")).askPath;
        const std::string other = ask.empty() ? "" : nativePath(ask);
        if (other.empty() || folderKey(other) != folderKey(target) || !isFile(other) || refusedThisTurn(other)) continue;
        if (!FileIOTools::sharesCard(other) || (fileCards_.covers && !fileCards_.covers(other))) continue;
        if (std::find(files.begin(), files.end(), other) == files.end()) files.push_back(other);
    }
    const std::string folder = allowedToolsStore() ? FileIOTools::offerableFolder(target) : "";
    const std::string grant = folder.empty() ? "" : std::string(FileIOTools::kFileReadsFamily) + ":" + folder;
    if (files.size() == 1 && grant.empty()) return false;
    const ToolConfirmResult answer = fileCards_.askReads(files, grant);
    if (answer == ToolConfirmResult::ALWAYS_ALLOW && !grant.empty()) {
        allowedToolsStore()->addAlwaysAllowed(grant);
        outsideFile_ = OutsideFile{target, true, false, true};
        return true;
    }
    const bool allowed = answer == ToolConfirmResult::ALLOW_ONCE || answer == ToolConfirmResult::ALWAYS_ALLOW;
    for (const auto& file : files) {
        const bool open = allowed && workspace_->openPlace(file);
        std::lock_guard<std::mutex> lock(turnListingMu_);
        if (open) openedFolders_.push_back(file);
        else if (!allowed) turnRefusedPaths_.insert(refusedPathKey(file));
    }
    return allowed;
}

Workspace::Outside GaiaAgent::judgeOutside(const std::string& command, const Places& open, ShellJudgement& judged) {
    ShellSession& session = options_.shell ? *options_.shell : BashTools::defaultSession();
    const Workspace::Outside named =
        shellScope_(command, false, open)->judgeCommand(command, !BashTools::detectShell().empty(), session.cwd());
    if (!named.refusal.empty()) return named;
    // What the command reaches once the shell has expanded and resolved its words.
    returnShellInside(*workspace_, session);
    judged = judgeShell(command, shellScope_(command, false, open).get());
    if (judged.outsideWord.empty()) return {};
    if (!judged.refusal.empty()) return {judged.refusal, ""};
    // Through judgePath, which offers nothing no approval can open.
    return {workspace_->outsideRefusal(judged.outsideWord, judged.outsideWhy), workspace_->judgePath(judged.outsidePath).askPath};
}

GaiaAgent::Reach GaiaAgent::reachOf(const std::string& command) {
    Reach reach;
    for (;;) {
        const Workspace::Outside out = judgeOutside(command, reach.places, reach.judged);
        if (out.refusal.empty()) return reach;
        const bool tried = std::find(reach.places.begin(), reach.places.end(), out.askPath) != reach.places.end();
        if (!askPathAccess_ || out.askPath.empty() || tried) {
            reach.refusal = out.refusal;
            return reach;
        }
        reach.places.push_back(out.askPath);
    }
}

bool GaiaAgent::Reach::covers(const Reach& now) const {
    return now.refusal.empty() && (now.judged.opaque.empty() || now.judged.opaque == judged.opaque) &&
           (now.judged.hidden.empty() || now.judged.hidden == judged.hidden) &&
           std::all_of(now.places.begin(), now.places.end(), [&](const std::string& place) {
               return std::find(places.begin(), places.end(), place) != places.end();
           });
}

std::string GaiaAgent::movedSinceAllowed(const std::string& command) {
    if (command != outsideCommand_.command) return "";
    Reach allowed = outsideCommand_.reach;
    if (!outsideCommand_.allowed) allowed.places.clear();
    const Reach now = reachOf(command);
    if (allowed.covers(now)) return "";
    return !now.refusal.empty() ? now.refusal
                                : "Not done: what this command reaches changed after it was checked. Try again so the "
                                  "user can be asked.";
}

std::string GaiaAgent::outsidePlacesNote(const std::string& tool) const {
    if (tool != "bash_execute" || outsideCommand_.reach.places.empty()) return "";
    std::string note = "This command reaches outside this chat's folders:";
    for (const auto& place : outsideCommand_.reach.places) note += (note.back() == ':' ? " `" : ", `") + nativePath(place) + "`";
    return note + ".";
}

// One card for the command and every place it reaches: open for this run, or for the chat.
ToolConfirmResult GaiaAgent::putCommandCard(const json& args, const ToolConfirmCallback& ask) {
    const std::string others = detail::trimAllSpace(argOf(args, "_risk_note").substr(outsidePlacesNote("bash_execute").size()));
    for (;;) {
        const Reach listed = outsideCommand_.reach;
        fileCard_ = {};
        fileCard_.outside = !listed.places.empty();
        if (fileCard_.outside && std::all_of(listed.places.begin(), listed.places.end(), mayStayOpen)) fileCard_.grant = kPlacesGrant;
        for (const auto& place : listed.places) fileCard_.places.push_back(nativePath(place));
        json shown = args;
        std::string why = outsidePlacesNote("bash_execute");
        why += (why.empty() || others.empty() ? "" : " ") + others;
        if (!why.empty()) shown["_risk_note"] = why;
        const ToolConfirmResult answer = ask("bash_execute", shown);
        if (answer != ToolConfirmResult::ALLOW_ONCE && answer != ToolConfirmResult::ALWAYS_ALLOW) {
            outsideCommand_ = {};
            std::lock_guard<std::mutex> lock(turnListingMu_);
            for (const auto& place : listed.places) turnRefusedPaths_.insert(refusedPathKey(place));
            return answer;
        }
        // A link can be pointed elsewhere while the card waits: the yes covers only what it listed.
        outsideCommand_.reach = reachOf(outsideCommand_.command);
        const Reach& now = outsideCommand_.reach;
        if (!now.refusal.empty()) return ToolConfirmResult::ALLOW_ONCE;  // refused when it runs, saying why
        if (!listed.covers(now)) continue;
        outsideCommand_.allowed = true;
        if (listed.places.empty()) return answer;
        if (answer == ToolConfirmResult::ALWAYS_ALLOW && !fileCard_.grant.empty()) {
            std::vector<std::string> opened;
            for (const auto& place : now.places) {
                if (workspace_->openPlace(place)) opened.push_back(nativePath(place));
            }
            {
                std::lock_guard<std::mutex> lock(turnListingMu_);
                openedFolders_.insert(openedFolders_.end(), opened.begin(), opened.end());
            }
            if (fileCards_.opened) fileCards_.opened(opened);
        }
        return ToolConfirmResult::ALLOW_ONCE;
    }
}

ToolConfirmResult GaiaAgent::putFileCard(const ToolInfo& tool, const json& args, const ToolConfirmCallback& ask) {
    if (outsideFile_ && outsideFile_->answered) return ToolConfirmResult::ALLOW_ONCE;
    const bool outside = outsideFile_.has_value();
    const bool changesFile = tool.name == "file_write" || tool.name == "file_edit";
    const std::string target = !changesFile ? "" : outside ? outsideFile_->path : landing(argOf(args, "path"));
    struct Asking {
        FileCard& card;
        ~Asking() { card = {}; }
    } asking{fileCard_};
    approvedTarget_ = target;  // the tool is held to it when it runs
    if (tool.name == "bash_execute" && !outsideCommand_.command.empty()) return putCommandCard(args, ask);
    if (!workspace_ || tool.name != "file_write" || !plainWrite(args) || !(outside || cardsShown())) {
        fileCard_.landsAt = target;
        return ask(tool.name, args);
    }
    const bool isNew = !target.empty() && nothingAt(target);
    const json listed = listedWrite(target, args);
    if (cardStep_ != stepSerial()) {
        cardStep_ = stepSerial();
        listedYes_.clear();
        listedUnanswered_.clear();
    }
    const auto take = [&listed](std::vector<json>& from) {
        const auto at = std::find(from.begin(), from.end(), listed);
        if (at == from.end()) return false;
        from.erase(at);
        return true;
    };
    if (take(listedUnanswered_)) return ToolConfirmResult::UNATTENDED;
    if ((isNew || madeHere(target)) && take(listedYes_)) {
        if (outside) outsideFile_->answered = true;
        return ToolConfirmResult::ALLOW_ONCE;
    }

    std::vector<json> others;       // the listed form of each other file on the card
    std::vector<json> othersAsked;  // the calls themselves, as the registry remembers a no
    if (isNew && FileIOTools::sharesCard(target)) {
        for (const auto& [name, call] : stepCallsLeft()) {
            if (toolRegistry().resolveName(name) != "file_write" || !plainWrite(call)) continue;
            const std::string path = argOf(call, "path");
            const Workspace::Outside judged = workspace_->judgePath(path);
            if (judged.refusal.empty() == outside || (outside && judged.askPath.empty())) continue;
            const std::string other = outside ? nativePath(judged.askPath) : landing(path);
            if (other.empty() || folderKey(other) != folderKey(target) || !nothingAt(other)) continue;
            if (!FileIOTools::sharesCard(other) || refusedThisTurn(other)) continue;
            if (toolRegistry().wasDeclined("file_write", call)) continue;
            others.push_back(listedWrite(other, call));
            othersAsked.push_back(call);
        }
    }

    const std::string folder = outside && allowedToolsStore() ? FileIOTools::offerableFolder(target) : "";
    const std::string changes = folder.empty() ? "" : standingGrantKey(tool, {{"path", target}});
    const std::string grant = !outside                   ? grantKeyOf(tool, args)
                              : folder.empty() || !isNew ? changes
                                                         : std::string(FileIOTools::kNewFilesFamily) + ":" + folder;
    fileCard_ = {outside, grant, outside && isNew ? changes : "", target};
    ToolConfirmResult answer;
    if (others.empty()) {
        json shown = args;
        if (outside) shown["path"] = target;
        answer = ask(tool.name, shown);
    } else {
        json files = json::array({listed});
        for (const auto& other : others) files.push_back(other);
        json shown = {{"folder", fs::u8path(target).parent_path().u8string()}, {"files", std::move(files)}};
        if (args.contains("_risk_note")) shown["_risk_note"] = args["_risk_note"];
        answer = ask(kWriteFilesPrompt, shown);
    }

    if (answer == ToolConfirmResult::ALWAYS_ALLOW && outside) {
        if (!fileCard_.grant.empty()) {
            allowedToolsStore()->addAlwaysAllowed(fileCard_.grant);
            if (!isNew) changeable_.insert(refusedPathKey(target));
        }
        answer = ToolConfirmResult::ALLOW_ONCE;
    }
    if (answer == ToolConfirmResult::ALLOW_ONCE || answer == ToolConfirmResult::ALWAYS_ALLOW) {
        listedYes_.insert(listedYes_.end(), others.begin(), others.end());
        if (outside) outsideFile_->answered = true;
    } else {
        if (answer == ToolConfirmResult::DENY) {
            for (const auto& call : othersAsked) toolRegistry().declineToo("file_write", call);
        } else {
            // Nobody is there: the rest of the list doesn't wait on a card each.
            listedUnanswered_.insert(listedUnanswered_.end(), others.begin(), others.end());
        }
        // A timeout also ends questions about these paths for this turn, without recording a user denial.
        if (outside) {
            std::lock_guard<std::mutex> lock(turnListingMu_);
            turnRefusedPaths_.insert(refusedPathKey(target));
            for (const auto& other : others) turnRefusedPaths_.insert(refusedPathKey(other["path"].get<std::string>()));
        }
    }
    return answer;
}

ToolInfo GaiaAgent::withFileAnswers(ToolInfo confined, ToolCallback direct) {
    confined.callback = [this, name = confined.name, inside = std::move(confined.callback),
                         direct = std::move(direct)](const json& args) -> json {
        const std::optional<OutsideFile> answered =
            outsideFile_ && outsideFile_->answered ? std::exchange(outsideFile_, std::nullopt) : std::nullopt;
        if (name == "file_search") {
            if (!answered) return inside(args);
            if (!holdsOnlyOurs(answered->path)) {
                return json{{"status", "error"},
                            {"error", "Not done: " + answered->path +
                                          " changed since GAIA wrote it. Try again so the user can be asked."},
                            {"executed", false}};
            }
            json resolved = args;
            resolved["path"] = answered->path;
            resolved["pattern"] = fileSearchScope(argOf(args, "path"), argOf(args, "pattern")).pattern;
            return direct(resolved);
        }
        const std::string target = landing(argOf(args, "path"));
        const bool writes = name != "file_read";
        const std::string approved = std::exchange(approvedTarget_, "");
        // Both were resolved when they were read: following links again here would follow one put there since.
        if (writes && !approved.empty() && target != approved) {
            return json{{"status", "error"},
                        {"error", "Not done: this was approved for " + approved +
                                      ", and the path leads somewhere else now. Try again so the user can be asked."},
                        {"executed", false}};
        }
        const bool gaias = !target.empty() && ((name == "file_write" && nothingAt(target)) || madeHere(target));
        json result;
        if (!answered) {
            result = inside(args);
        } else if (target != answered->path || (answered->gaiasOnly && !gaias)) {
            return json{{"status", "error"},
                        {"error", "Not done: " + answered->path +
                                      " changed after the user answered, so that answer no longer covers it. Try "
                                      "again so they can be asked."},
                        {"executed", false}};
        } else {
            json resolved = args;
            resolved["path"] = answered->path;
            result = direct(resolved);
        }
        if (writes && gaias && !(result.is_object() && result.contains("error"))) {
            madeFiles_[refusedPathKey(target)] = FileStateTracker::hashFile(target);
        }
        return result;
    };
    return confined;
}

}  // namespace gaia
