// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/approval_text.h"

#include <algorithm>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <utility>
#include <vector>

#include "gaia/file_tools.h"
#include "gaia/shell_guard.h"
#include "gaia/utf8.h"
#include "gaia/web_tools.h"

namespace gaia {

namespace {

std::string dumps(const json& j) { return j.dump(-1, ' ', false, json::error_handler_t::replace); }

std::string clip(const std::string& s, size_t n) { return s.size() <= n ? s : utf8Clip(s, n) + "…"; }

std::string argOf(const json& args, const char* key) {
    if (args.is_object() && args.contains(key) && args[key].is_string()) return args[key].get<std::string>();
    return "";
}

std::string counted(long long n, const char* one, const char* many) {
    return std::to_string(n) + " " + (n == 1 ? one : many);
}

std::string leafOf(const std::string& path) {
    const size_t cut = path.find_last_of("/\\");
    return cut == std::string::npos ? path : path.substr(cut + 1);
}

// What a finished call did, when its result is counts and flags and not text.
std::string outcomeOf(const std::string& tool, const json& r) {
    if (r.contains("error")) return "";
    const std::string name = r.contains("path") && r["path"].is_string() ? leafOf(r["path"].get<std::string>()) : "the file";
    const auto number = [&r](const char* key) { return r.contains(key) && r[key].is_number_integer(); };
    if (tool == "file_edit" && number("replacements")) {
        return "Changed " + counted(r["replacements"].get<long long>(), "place", "places") + " in " + name;
    }
    if (tool == "file_write" && number("bytes_written") && number("file_bytes")) {
        return "Added " + counted(r["bytes_written"].get<long long>(), "byte", "bytes") + " to " + name;
    }
    if (tool == "file_write" && number("bytes_written")) {
        return "Saved " + name + " (" + counted(r["bytes_written"].get<long long>(), "byte", "bytes") + ")";
    }
    if (tool == "file_read" && number("lines")) {
        return "Read " + counted(r["lines"].get<long long>(), "line", "lines") + " from " + name;
    }
    if (tool == "file_search" && number("total")) {
        return "Found " + counted(r["total"].get<long long>(), "match", "matches");
    }
    if (tool == "bash_execute" && number("exit_code")) {
        if (r.value("timed_out", false)) return "Timed out";
        std::string said;
        for (const char* key : {"stdout", "stderr"}) {
            if (said.empty() && r.contains(key) && r[key].is_string()) said = r[key].get<std::string>();
        }
        const long long code = r["exit_code"].get<long long>();
        if (code == 0) return said.empty() ? "Finished with no output" : clip(said, 200);
        if (r.contains("expected_exit") && r["expected_exit"].is_string()) {
            return r["expected_exit"].get<std::string>() + " (exit " + std::to_string(code) + ")";
        }
        return "Failed (exit " + std::to_string(code) + ")" + (said.empty() ? "" : ": " + clip(said, 160));
    }
    if (tool == "web_fetch" && number("total_chars")) {
        return "Read " + counted(r["total_chars"].get<long long>(), "character", "characters") + " from the page";
    }
    if (tool == "web_search" && r.contains("results") && r["results"].is_array()) {
        const auto n = static_cast<long long>(r["results"].size());
        return n == 0 ? "No results found" : "Found " + counted(n, "result", "results");
    }
    return "";
}

// A result with no line of text, as "key: value" pairs instead of its JSON.
std::string plainPairs(const json& result) {
    std::string out;
    for (const auto& [key, value] : result.items()) {
        if (!value.is_primitive() || value.is_null()) continue;
        std::string word = key;
        std::replace(word.begin(), word.end(), '_', ' ');
        if (!out.empty()) out += ", ";
        out += word + ": " + (value.is_string() ? value.get<std::string>() : dumps(value));
    }
    return out;
}

// Set while building a prompt's uncut copy, which the terminal UI scrolls through.
thread_local bool tUncut = false;

struct UncutPrompt {
    UncutPrompt() { tUncut = true; }
    ~UncutPrompt() { tUncut = false; }
    UncutPrompt(const UncutPrompt&) = delete;
    UncutPrompt& operator=(const UncutPrompt&) = delete;
};

// The uncut copy is bounded too; past this its cut is announced like any other.
constexpr size_t kFullSummaryBytes = 256 * 1024;

// Cut to about n bytes and count what was left out: a bare "…" reads as the whole value.
std::string clipCounted(const std::string& s, size_t n) {
    if (tUncut || s.size() <= n) return s;
    size_t cut = n;
    while (cut > 0 && (static_cast<unsigned char>(s[cut]) & 0xC0) == 0x80) --cut;
    long long hidden = 0;
    for (size_t i = cut; i < s.size(); ++i) hidden += (static_cast<unsigned char>(s[i]) & 0xC0) != 0x80;
    return s.substr(0, cut) + "… [+" + counted(hidden, "more character", "more characters") + " not shown]";
}

// Up to 12 lines of text a call would write, indented, with the rest counted.
std::string shownBlock(const std::string& text) {
    constexpr size_t kLines = 12;
    std::string out;
    size_t lines = 0, start = 0;
    while (start < text.size()) {
        const size_t end = (std::min)(text.find('\n', start), text.size());
        if (++lines <= kLines || tUncut) {
            std::string line = text.substr(start, end - start);
            if (!line.empty() && line.back() == '\r') line.pop_back();
            std::string spaced;
            for (const char ch : line) spaced += ch == '\t' ? std::string("    ") : std::string(1, ch);
            out += "    " + clipCounted(visible(spaced), 200) + "\n";
        }
        start = end + 1;
    }
    if (lines > kLines && !tUncut) {
        out += "    … [+" + counted(static_cast<long long>(lines - kLines), "more line", "more lines") + " not shown]\n";
    }
    if (!out.empty()) out.pop_back();
    return out.empty() ? "    (nothing)" : out;
}

// A list of flat objects (the steps of a batch) as numbered lines of "key: value" pairs, the
// first 12 with the rest counted. "" for anything else, which is shown as its JSON.
std::string numberedItems(const json& list) {
    constexpr size_t kItems = 12;
    if (!list.is_array() || list.empty()) return "";
    std::string out;
    for (size_t i = 0; i < list.size(); ++i) {
        const json& item = list[i];
        if (!item.is_object() || item.empty()) return "";
        std::string pairs;
        for (const auto& [key, value] : item.items()) {
            if (!value.is_primitive()) return "";
            const std::string text = value.is_string() ? value.get<std::string>() : dumps(value);
            pairs += (pairs.empty() ? "" : ", ") + visible(key, Shown::Name) + ": " + visible(text, Shown::Line);
        }
        if (i < kItems || tUncut) out += "    " + std::to_string(i + 1) + ". " + clipCounted(pairs, 300) + "\n";
    }
    if (list.size() > kItems && !tUncut) {
        out += "    … [+" + counted(static_cast<long long>(list.size() - kItems), "more item", "more items") +
               " not shown]\n";
    }
    out.pop_back();
    return out;
}

// Translate only complete, known calls. If anything else would be hidden,
// use the normal connector summary, including all arguments, for the card.
std::string desktopSettingStep(const json& step, bool batch) {
    if (!step.is_object() || argOf(step, "property") != "value") return {};
    const std::string verb = batch ? argOf(step, "do") : "set";
    const bool wait = verb == "wait";
    if (!wait && verb != "set") return {};
    if (step.size() != (batch ? 4u : 3u) + (wait && step.contains("timeout_seconds") ? 1u : 0u)) return {};
    const std::string address = argOf(step, "address");
    std::string value = argOf(step, wait ? "equals" : "value");
    std::string name;
    if (address == "setting:dark_mode" || address == "setting:mute") {
        if (value != "on" && value != "off") return {};
        name = address == "setting:dark_mode" ? "dark mode" : "speaker mute";
    } else if (address == "setting:volume" || address == "setting:microphone_volume") {
        if (value.empty() || value.size() > 3 || value.find_first_not_of("0123456789") != std::string::npos ||
            (value.size() > 1 && value.front() == '0') || (value.size() == 3 && value != "100")) return {};
        name = address == "setting:volume" ? "speaker volume" : "microphone volume";
        value += "%";
    } else {
        return {};
    }
    if (!wait) return "Set " + name + " to " + value;
    const auto timeout = step.find("timeout_seconds");
    if (timeout != step.end() && !timeout->is_number()) return {};
    const double seconds = timeout == step.end() ? 30.0 : timeout->get<double>();
    if (!(seconds >= 0 && seconds <= 120) || seconds != static_cast<int>(seconds)) return {};
    const std::string condition = name + " is " + value;
    if (seconds == 0) return "Continue only if " + condition;
    return "Wait up to " + counted(static_cast<int>(seconds), "second", "seconds") + " until " + condition;
}

std::string desktopSettingSummary(const std::string& tool, const json& args) {
    if (tool == "mcp_gaia-computer_pc_set") {
        const std::string step = desktopSettingStep(args, false);
        return step.empty() ? "" : "gaia-computer: " + step;
    }
    if (tool != "mcp_gaia-computer_pc_batch" || !args.is_object() || args.size() != 1) return {};
    const auto steps = args.find("steps");
    if (steps == args.end() || !steps->is_array() || steps->empty() || steps->size() > 20) return {};
    std::string out = "gaia-computer will run these steps in order and stop if a step fails:";
    for (size_t i = 0; i < steps->size(); ++i) {
        const std::string step = desktopSettingStep((*steps)[i], true);
        if (step.empty()) return {};
        out += "\n    " + std::to_string(i + 1) + ". " + step;
    }
    return out;
}

// The body of an approval prompt: what the call will do, with no tool name or JSON.
// The command keeps its line breaks; a path, URL or id is one line, so its
// own text can't add a line that reads as part of the card, and a joiner or
// mark in a name can't make it read as another.
std::string promptSummary(const std::string& tool, const json& args) {
    const auto one = [&args](const char* key) { return visible(argOf(args, key), Shown::Name); };
    if (tool == "pc_app") {
        return "Allow GAIA to find, open and control desktop apps for this request? "
               "This includes making changes.";
    }
    if (tool == kPathAccessPrompt) {
        const std::string kind = argOf(args, "kind");
        if (kind == "folder") return "Allow GAIA to use the folder " + one("path") + " and everything in it for this session?";
        if (kind == "files" && args.contains("paths") && args["paths"].is_array()) {
            std::string list;
            for (const auto& path : args["paths"]) {
                if (path.is_string()) list += "\n    " + visible(path.get<std::string>(), Shown::Name);
            }
            return "Allow GAIA to use these " + std::to_string(args["paths"].size()) + " files for this session?\n" + list;
        }
        if (kind == "file") return "Allow GAIA to use the file " + one("path") + " for this session?";
        return "Allow GAIA to use " + one("path") + " for this session?";
    }
    if (tool == kMcpQuestionPrompt) {
        // The server's words are set apart and indented, so they can't pass for GAIA's own.
        std::string out = "The MCP server " + one("server") + " is asking you this, in its own words (not GAIA's):\n" +
                          shownBlock(argOf(args, "message"));
        std::string yes;
        const auto confirms = args.is_object() ? args.find("confirms") : args.end();
        if (confirms != args.end() && confirms->is_array()) {
            for (const auto& item : *confirms) {
                if (!item.is_string()) continue;
                yes += "\n    " + clipCounted(visible(item.get<std::string>(), Shown::Line), 300);
            }
        }
        if (!yes.empty()) out += "\n\nAllowing answers yes to:" + yes;
        return out + "\n\nAllow sends your yes to that server only, for this one question. Deny sends a no.";
    }
    if (isShellTool(tool)) return visible(argOf(args, "command"), Shown::Command);
    if (tool == "file_write") {
        const auto append = args.is_object() ? args.find("append") : args.end();
        const bool adds = append != args.end() && append->is_boolean() && append->get<bool>();
        const std::string content = argOf(args, "content");
        if (!adds) return one("path") + "\n\nWhat will be saved:\n" + shownBlock(content);
        const auto newLine = args.find("new_line");
        const bool breaks = newLine != args.end() && newLine->is_boolean() && newLine->get<bool>();
        const FileIOTools::AppendLanding landing = FileIOTools::appendLanding(argOf(args, "path"), content, breaks);
        if (!landing.fileHasText) return one("path") + "\n\nWhat will be added to the end:\n" + shownBlock(content);
        return one("path") + "\n\nThe file ends with:\n" + shownBlock(landing.lastLine) +
               (landing.newLine ? "\n\nWhat will be added on a new line:\n"
                                : "\n\nWhat will be added to the end of that line:\n") +
               shownBlock(content);
    }
    if (tool == kWriteFilesPrompt && args.is_object() && args.contains("files") && args["files"].is_array()) {
        std::string out = counted(static_cast<long long>(args["files"].size()), "new file", "new files") + " in " + one("folder");
        for (const auto& file : args["files"]) {
            const bool adds = file.is_object() && file.value("append", false);
            out += "\n\n" + visible(leafOf(argOf(file, "path")), Shown::Name) + (adds ? " (added to the end):\n" : ":\n") +
                   shownBlock(argOf(file, "content"));
        }
        return out;
    }
    if (tool == "file_edit") {
        return one("path") + "\n\nBefore:\n" + shownBlock(argOf(args, "old_string")) + "\n\nAfter:\n" +
               shownBlock(argOf(args, "new_string"));
    }
    if (tool == "web_fetch") {
        const std::string passed = WebTools::forwardedUrl(argOf(args, "url"));
        return passed.empty() ? one("url") : "Send " + visible(passed, Shown::Name) + " to another site: " + one("url");
    }
    if (tool == "open_url") return one("url");
    if (tool == "web_search") return one("query");
    if (tool.rfind("git_", 0) == 0) {
        return "This repository's own git settings name a program for git to start. Run git here anyway?";
    }
    if (tool == "take_screenshot") {
        const std::string to = one("output_path");
        return to.empty() ? "The whole screen" : "The whole screen, saved to " + to;
    }
    if (tool == "generate_image") {
        const std::string to = one("output_path");
        const std::string p = clipCounted(visible(argOf(args, "prompt"), Shown::Line), 600);
        return to.empty() ? p : p + "\nSaved to " + to;
    }
    if (const auto settings = desktopSettingSummary(tool, args); !settings.empty()) return settings;
    // An MCP server names its own tools, so the name is coded like any other field.
    std::string name = visible(tool, Shown::Name);
    std::replace(name.begin(), name.end(), '_', ' ');
    std::string out = "Use " + name;
    if (args.is_object()) {
        for (const auto& [key, value] : args.items()) {
            if (value.is_string() && value.get<std::string>().find('\n') != std::string::npos) {
                out += "\n" + visible(key, Shown::Name) + ":\n" + shownBlock(value.get<std::string>());
                continue;
            }
            if (const std::string steps = numberedItems(value); !steps.empty()) {
                out += "\n" + visible(key, Shown::Name) + ":\n" + steps;
                continue;
            }
            const std::string text = value.is_string() ? value.get<std::string>() : dumps(value);
            out += "\n" + visible(key, Shown::Name) + ": " + clipCounted(visible(text, Shown::Line), 300);
        }
    }
    return out;
}

}  // namespace

std::string approvalSummary(const std::string& tool, const json& args, const std::string& shellNote) {
    // The person reads the summary as the card's body, so the warning goes under the command.
    return promptSummary(tool, args) + (shellNote.empty() ? "" : "\n\n" + visible(shellNote, Shown::Line));
}

std::string approvalFullSummary(const std::string& tool, const json& args) {
    const std::string body = promptSummary(tool, args);
    std::string uncut;
    {
        UncutPrompt scope;
        uncut = promptSummary(tool, args);
    }
    return uncut == body ? "" : clipCounted(uncut, kFullSummaryBytes);
}

std::string forwardingQuestion(const json& args) {
    const std::string url = argOf(args, "url");
    return "Send " + visible(WebTools::forwardedUrl(url), Shown::Name) + " to another site? GAIA would fetch " +
           visible(url, Shown::Name);
}

std::string forwardingNote(const std::string& url) {
    const std::string passed = WebTools::forwardedUrl(url);
    if (passed.empty()) return "";
    const size_t from = url.find("://") + 3;
    std::string site = url.substr(from, url.find_first_of("/?#", from) - from);
    if (const size_t at = site.rfind('@'); at != std::string::npos) site.erase(0, at + 1);
    return "This sends " + visible(passed, Shown::Name) + " to " + visible(site, Shown::Name) + ", another site.";
}

std::string toolRisk(const std::string& tool) {
    if (isShellTool(tool) || tool.rfind("git_", 0) == 0) return "execute";
    if (tool == "web_fetch" || tool == "web_search" || tool == "take_screenshot" ||
        tool == "browser_open" || tool == "browser_snapshot" || tool == "browser_scroll" ||
        tool == "browser_batch" || tool == "browser_find" || tool == "browser_back" ||
        tool == "browser_tabs" || tool == "browser_wait_for_login") return "read";
    return "write";
}

std::string grantLabel(const std::string& key) {
    if (key == "pc_app:desktop") return "desktop app control in this chat";
    for (const char* tool : {"bash_execute:", "wait_for_condition:"}) {
        const std::string shell = tool;
        if (key.rfind(shell, 0) != 0) continue;
        const std::string scope = key.substr(shell.size());
        if (scope.rfind("cmd:", 0) == 0) return "Run " + visible(scope.substr(4), Shown::Name) + " commands";
        if (scope.rfind("exact:", 0) == 0) return "Run `" + visible(scope.substr(6), Shown::Name) + "`";
    }
    const std::string family = std::string(FileIOTools::kFileChangeFamily) + ":";
    if (key.rfind(family, 0) == 0 && key.size() >= family.size() + 2) {
        const std::string folder = key.substr(family.size(), key.size() - family.size() - 2);
        return "changes to files in " + visible(std::filesystem::u8path(folder).make_preferred().u8string(), Shown::Name);
    }
    for (const auto& [grant, words] : {std::pair<const char*, const char*>{FileIOTools::kNewFilesFamily, "new files in "},
                                       {FileIOTools::kFileReadsFamily, "reading files in "}}) {
        const std::string start = std::string(grant) + ":";
        if (key.rfind(start, 0) != 0 || key.size() < start.size() + 2) continue;
        const std::string folder = key.substr(start.size(), key.size() - start.size() - 2);
        return words + visible(std::filesystem::u8path(folder).make_preferred().u8string(), Shown::Name);
    }
    const size_t colon = key.find(':');
    if (colon != std::string::npos) {
        const std::string scope = key.substr(colon + 1);
        if (scope.rfind("site:", 0) == 0) {
            return "Use GAIA Browser on " + visible(scope.substr(5), Shown::Name);
        }
    }
    return "Use " + visible(key.substr(0, colon), Shown::Name);
}

std::string toolNarration(const std::string& tool, const json& args) {
    if (tool == "file_read") return "Reading " + argOf(args, "path");
    if (tool == "file_write") return "Writing " + argOf(args, "path");
    if (tool == "file_edit") return "Editing " + argOf(args, "path");
    if (tool == "file_search") return "Searching files";
    if (tool == "bash_execute") return "Running " + clip(argOf(args, "command"), 120);
    if (tool == "wait_for_condition") return "Waiting until " + clip(argOf(args, "command"), 120) + " succeeds";
    if (tool == "get_shell_state") return "Checking the shell session";
    if (tool == "reset_shell_session") return "Resetting the shell session";
    if (tool == "web_fetch") return "Reading " + argOf(args, "url");
    if (tool == "web_search") return "Searching the web for " + clip(argOf(args, "query"), 120);
    if (tool == "remember") return "Saving to memory";
    if (tool == "recall") return "Checking memory";
    if (tool == "load_skill") return "Loading the " + argOf(args, "name") + " skill";
    if (tool == "query_documents") return "Searching the documents";
    if (tool == "index_document") return "Indexing " + argOf(args, "path");
    if (tool == "search_code") return "Searching the code";
    if (tool == "get_index_status") return "Checking code index status";
    if (tool == "clear_code_index") return "Clearing code index";
    if (tool == "delegate_task") {
        const size_t n = args.is_object() && args.contains("tasks") && args["tasks"].is_array() ? args["tasks"].size() : 0;
        return n > 0 ? "Handing " + std::to_string(n) + (n == 1 ? " task" : " tasks") + " to helpers"
                     : "Handing work to helpers";
    }
    return "";
}

std::string toolResultPreview(const std::string& tool, const json& result) {
    if (result.is_string()) return clip(result.get<std::string>(), 200);
    if (result.is_object()) {
        const std::string outcome = outcomeOf(tool, result);
        if (!outcome.empty()) return outcome;
        // A delegation's "error" also carries advice meant for the model; its summary is the line for a person.
        if (result.contains("helpers") && result["helpers"].is_array() && result.contains("summary") &&
            result["summary"].is_string()) {
            return clip(result["summary"].get<std::string>(), 200);
        }
        for (const char* key : {"error", "message", "output", "stdout", "content", "summary"}) {
            if (result.contains(key) && result[key].is_string() && !result[key].get<std::string>().empty()) {
                return clip(result[key].get<std::string>(), 200);
            }
        }
        const std::string pairs = plainPairs(result);
        return pairs.empty() ? "Done" : clip(pairs, 200);
    }
    return clip(dumps(result), 200);
}

} // namespace gaia
