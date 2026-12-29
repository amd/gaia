// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/approval_text.h"

#include <algorithm>
#include <array>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <map>
#include <utility>
#include <vector>

#include "gaia/file_tools.h"
#include "gaia/media_tools.h"
#include "gaia/shell_guard.h"
#include "gaia/tool_access.h"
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
    if (r.contains("error") || argOf(r, "status") == "error") return "";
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
    const auto listed = [&r](const char* key) {
        return r.contains(key) && r[key].is_array() ? static_cast<long long>(r[key].size()) : 0LL;
    };
    if ((tool == "web_search" || tool == "search_skill_hub") && r.contains("results") && r["results"].is_array()) {
        const long long n = listed("results");
        const bool skills = tool == "search_skill_hub";
        if (n == 0) return skills ? "No skills found" : "No results found";
        return "Found " + (skills ? counted(n, "skill", "skills") : counted(n, "result", "results"));
    }
    if (tool == "insert_data" && number("inserted")) {
        return "Added " + counted(r["inserted"].get<long long>(), "row", "rows");
    }
    if (tool == "recall" && number("sensitive_withheld") && r["sensitive_withheld"] > 0) {
        const long long n = listed("memories");
        const auto held = counted(r["sensitive_withheld"].get<long long>(), "private memory", "private memories");
        return (n == 0 ? "" : counted(n, "memory", "memories") + ", ") + held + " not shown";
    }
    if (tool == "search_tools") {
        const long long tools = listed("tools"), skills = listed("skills");
        if (tools + skills == 0) return "Nothing matches";
        std::string found = tools ? counted(tools, "tool", "tools") : "";
        if (skills) found += (tools ? " and " : "") + counted(skills, "skill", "skills");
        return "Found " + found;
    }
    // Its message tells the model what to say next.
    if ((tool == "remember" || tool == "update_memory") && argOf(r, "status") == "skipped") return "Not saved to memory";
    if (argOf(r, "status") != "success") return "";
    static const std::map<std::string, std::string> skillVerbs = {
        {"load_skill", "Loaded"}, {"unload_skill", "Closed"}, {"install_skill", "Installed"}, {"remove_skill", "Removed"}};
    if (const auto verb = skillVerbs.find(tool); verb != skillVerbs.end()) {
        const std::string skill = argOf(r, "name");
        return verb->second + (skill.empty() ? " the skill" : " the " + clip(skill, 120) + " skill");
    }
    // A private memory gets a fixed sentence. The Agent UI words it the same way (event_narration.py).
    if (r.value("sensitive", json()) == true) {
        if (tool == "remember") return "Saved a private memory";
        if (tool == "update_memory") return "Updated a private memory";
        if (tool == "forget") return "Forgot a private memory";
    }
    if (tool == "remember" && argOf(r, "message").empty()) return "Saved to memory";
    if (tool == "update_memory" && argOf(r, "message").empty()) return "Updated the memory";
    if (tool == "forget") {
        const std::string text = argOf(r, "erased");
        return text.empty() ? "Forgot a memory" : "Forgot: " + clip(text, 180);
    }
    return "";
}

// "3 memories" for a result whose only news is a list; "" when it has none a person would know.
std::string countLine(const json& result) {
    static const std::vector<std::array<const char*, 3>> lists = {
        {"results", "result", "results"},       {"memories", "memory", "memories"},
        {"skills", "skill", "skills"},          {"tools", "tool", "tools"},
        {"automations", "automation", "automations"}, {"suggestions", "suggestion", "suggestions"},
        {"documents", "document", "documents"}, {"tables", "table", "tables"},
        {"files", "file", "files"},             {"matches", "match", "matches"},
        {"messages", "message", "messages"},    {"resources", "resource", "resources"},
        {"bookmarks", "bookmark", "bookmarks"}, {"rows", "row", "rows"},
        {"items", "item", "items"},             {"entries", "entry", "entries"}};
    for (const auto& [key, one, many] : lists) {
        if (!result.contains(key) || !result[key].is_array()) continue;
        const auto n = static_cast<long long>(result[key].size());
        return n == 0 ? std::string("No ") + many : counted(n, one, many);
    }
    return "";
}

// Set while building a prompt's uncut copy, which the terminal UI scrolls through.
thread_local bool tUncut = false;

struct UncutPrompt {
    const bool previous = tUncut;
    UncutPrompt() { tUncut = true; }
    ~UncutPrompt() { tUncut = previous; }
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
std::string promptSummary(const std::string& tool, const json& args, bool inspectTarget = true) {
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
        // The MCP client already bounds the question and schema. Every requested
        // action must be present on the card, including in clients without a full-text view.
        UncutPrompt scope;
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
    if (tool == "browser_login") return "Open " + one("url") + " for you to sign in and save the session encrypted?";
    if (tool == "browser_sessions") return "Read sites and dates of saved browser sign-ins into this chat?";
    if (tool == "browser_open" && args.contains("use_saved_login") && args["use_saved_login"] == true)
        return "Open " + one("url") + " with your saved sign-in and read the page into this chat?";
    if (tool == "browser_open") return "Open and read " + one("url") + "?";
    if (tool.rfind("browser_", 0) == 0 && args.contains("site")) {
        const auto site = one("site");
        if (tool == "browser_type") return "Enter " + one("text") + " in " + one("ref") + " on " + site +
            (args.contains("press_enter") && args["press_enter"] == true ? " and press Enter?" : "?");
        if (tool == "browser_click") return "Click " + one("ref") + " on " + site + "?";
        if (tool == "browser_find") return "Search " + site + " for " + one("text") + "?";
        if (tool == "browser_back") return "Go back from " + site + " and read the previous page?";
        return "Read the current page on " + site + "?";
    }
    if (tool == "sign_in_cli")
        return "Sign in to GitHub CLI on this PC with repository and organization read access? "
               "The repo scope also allows writing to repositories.\n" + visible(argOf(args, "command"), Shown::Command);
    if (isShellTool(tool)) return visible(argOf(args, "command"), Shown::Command);
    if (tool == "add_watch_directory")
        return "Index " + one("directory") + " and its subfolders now and before each turn in this chat? "
               "New and changed documents can be sent to the configured models.";
    if (tool == "download_file")
        return "Download " + one("url") + " to a new file at " + one("path") +
               "? Only save files from sources you trust.";
    if (tool == "file_write") {
        if (args.contains("from_document")) {
            return "Save all indexed text from " + one("from_document") + " to " + one("path") +
                   "? This replaces any existing destination file.";
        }
        const auto append = args.is_object() ? args.find("append") : args.end();
        const bool adds = append != args.end() && append->is_boolean() && append->get<bool>();
        const std::string content = argOf(args, "content");
        if (!adds) return one("path") + "\n\nWhat will be saved:\n" + shownBlock(content);
        const auto newLine = args.find("new_line");
        const bool breaks = newLine != args.end() && newLine->is_boolean() && newLine->get<bool>();
        if (!inspectTarget) {
            return one("path") + (breaks ? "\n\nAppend on a new line:\n" : "\n\nAppend to the end:\n") +
                   shownBlock(content);
        }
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
    if (tool == "bookmark") {
        if (argOf(args, "action") == "remove") return "Remove the saved bookmark for " + one("path") + "?";
        if (argOf(args, "action") == "add")
            return "Save a bookmark across chats for " + one("path") + "?\n" + one("label");
        return "Read saved file and folder bookmarks into this chat?";
    }
    if (argOf(args, "scope") == "saved") {
        const std::string table = one("table_name");
        if (tool == "drop_table") return "Permanently delete saved table " + table + " and all its rows from this PC?";
        if (tool == "create_table") return "Create saved table " + table + " for future chats on this PC?\n" + one("columns");
        if (tool == "insert_data")
            return "Append these rows to saved table " + table + " for future chats on this PC?\n" +
                   shownBlock(argOf(args, "data"));
        if (tool == "query_data" || tool == "list_tables")
            return std::string(tool == "list_tables" ? "List saved tables and columns" : "Read saved tables") +
                   " on this PC? Results go to the chat model, which may run in the cloud." +
                   (tool == "query_data" ? "\n" + one("sql") : "");
    }
    if (tool == "run_skill_tool" && args.contains("_shown")) {
        const CardCall card = cardCall(tool, args);
        // The skill's own text is the decision: the email as it will go out.
        if (const std::string exact = argOf(card.args, "_exact_text"); !exact.empty()) return shownBlock(exact);
        json rest = card.args;
        for (const char* marker : {"_risk_note", "_needs_person", "_site", "_new_files"}) rest.erase(marker);
        const std::string site = argOf(card.args, "_site");
        return "Run " + visible(card.tool, Shown::Name) + (site.empty() ? "" : " on " + visible(site, Shown::Name)) + "?\n" +
               shownBlock(dumps(rest));
    }
    if (tool == "run_skill_tool")
        return "Run Python code from installed skill " + one("skill") + " for tool " + one("tool") +
               "? It runs with your account's access to files and the network. Results go to the chat model.\n" +
               shownBlock(args.contains("arguments") ? dumps(args["arguments"]) : "{}");
    if (tool == "capture_skill")
        return "Save a skill for future chats. Its instructions can influence later answers. Name: " +
               one("name") + "\nSource:\n" + shownBlock(argOf(args, "source"));
    if (tool == "install_skill")
        return "Install this skill for future chats: " + one("name") + " " + one("version");
    if (tool == "remove_skill")
        return "Permanently delete the installed skill and its files: " + one("name");
    if (tool == "open_url") return one("url");
    if (tool == "web_search") return one("query");
    if (tool.rfind("git_", 0) == 0) {
        return "This repository's own git settings name a program for git to start. Run git here anyway?";
    }
    if (tool == "list_connected_mailboxes" || tool == "check_mailbox_access" || tool == "list_inbox" ||
        tool == "search_email" || tool == "read_email" || tool == "get_thread" ||
        tool == "list_mail_folders" || tool == "list_waiting_on_you") {
        std::string action = tool;
        std::replace(action.begin(), action.end(), '_', ' ');
        std::string text = "Use the mailbox to " + action +
                           ". Results go to the chat model, which may run in the cloud.";
        for (const auto& [key, value] : args.items()) {
            text += "\n" + visible(key, Shown::Name) + ": " +
                    visible(value.is_string() ? value.get<std::string>() : dumps(value), Shown::Line);
        }
        return text;
    }
    if (tool == "read_clipboard") return "Share the clipboard text with the chat model. It may contain private data.";
    if (tool == "notify_desktop") return "Show a GAIA desktop notification: " + one("title") + " - " + one("message");
    if (tool == "list_windows") return "Share window titles and process IDs with the chat model.";
    if (tool == "write_clipboard") return "Replace the clipboard contents with " + one("text");
    if (tool == "take_screenshot") {
        const std::string to = one("output_path");
        return to.empty() ? "The whole screen" : "The whole screen, saved to " + to;
    }
    if (tool == "transcribe_media" || tool == "refine_transcript" || tool == "analyze_transcript" ||
        tool == "export_transcript") {
        const auto output = one("output_path");
        if (tool == "transcribe_media" && MediaTools::onlineRecording(argOf(args, "file_path")))
            return "Download this public recording and send its audio to the speech model? " + one("file_path") +
                   ". Save the transcript and timings to " + (output.empty() ? "recording.txt" : output);
        std::string action = tool == "transcribe_media" ? "Send this recording to the speech model: " + one("file_path")
            : tool == "export_transcript" ? "Export subtitles or text from " + one("transcript_path")
            : "Send the full timed transcript to the chat model: " + one("transcript_path");
        return action + (output.empty() ? ". Save beside the source." : ". Save to " + output) +
            (tool == "transcribe_media" || tool == "refine_transcript" ? " Also save segment timings." : "");
    }
    if (tool == "dictate_document") {
        std::string message = "Read aloud " + one("file_path");
        if (one("form") != "as_written") message += ". The chat model may rewrite it for listening";
        if (!one("output_path").empty()) message += ". Save audio and any listening script to " + one("output_path");
        return message;
    }
    if (tool == "text_to_speech") {
        const std::string to = one("output_path");
        return to.empty() ? "Generate speech" : "Save speech to " + to;
    }
    if (tool == "edit_image" || tool == "upscale_image") {
        const bool edit = tool == "edit_image";
        const auto model = one("model");
        const auto n = args.find("n");
        const auto count = n != args.end() && n->is_number_integer() ? n->get<long long>() : 1;
        std::string text = "Read " + one("image_path") + " with local " +
                           (model.empty() ? (edit ? "Flux-2-Klein-4B" : "RealESRGAN-x4plus") : model);
        if (!edit) return text + " and save an upscaled copy";
        return text + " and save " + counted(count, "edited image", "edited images") + "\n" +
               clipCounted(visible(argOf(args, "prompt"), Shown::Line), 600);
    }
    if (tool == "generate_3d_model") {
        const auto model = one("model");
        return "Read " + one("image_path") + " and save a GLB model with local " +
               (model.empty() ? "TRELLIS-3D" : model);
    }
    if (tool == "generate_image" || tool == "generate_music" || tool == "generate_sound_effect") {
        const std::string to = one(tool == "generate_image" ? "output_path" : "save_to");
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

CardCall cardCall(const std::string& tool, const json& args) {
    if (tool != "run_skill_tool" || !args.is_object() || !args.contains("_shown") || !args["_shown"].is_object())
        return {tool, args};
    return {argOf(args, "skill") + "/" + argOf(args, "tool"), args["_shown"]};
}

std::string savedFileOf(const CardCall& call) {
    if (call.tool == "file_write" || call.tool == "file_edit") return argOf(call.args, "path");
    if (call.tool.find('/') == std::string::npos) return "";
    const std::string output = argOf(call.args, "output_path");
    const bool changesDeck = call.tool == "slide-decks/add_slide" || call.tool == "slide-decks/update_slide";
    return output.empty() && changesDeck ? argOf(call.args, "deck_path") : output;
}

std::string approvalSummary(const std::string& tool, const json& args, const std::string& shellNote) {
    // The person reads the summary as the card's body, so the warning goes under the command.
    return promptSummary(tool, args) + (shellNote.empty() ? "" : "\n\n" + visible(shellNote, Shown::Line));
}

namespace {

std::pair<std::string, std::string> approvalText(const std::string& tool, const json& args, bool inspectTarget) {
    std::string body = promptSummary(tool, args, inspectTarget);
    UncutPrompt scope;
    const std::string uncut = promptSummary(tool, args, inspectTarget);
    const auto full = uncut == body ? "" : clipCounted(uncut, kFullSummaryBytes);
    return {std::move(body), full};
}

}  // namespace

std::string approvalFullSummary(const std::string& tool, const json& args) {
    return approvalText(tool, args, true).second;
}

std::pair<std::string, std::string> fileApprovalText(const std::string& tool, const json& args) {
    return approvalText(tool, args, false);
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
    return readsOnly(tool) ? "read" : "write";
}

std::string grantLabel(const std::string& key) {
    if (key == "pc_app:desktop") return "desktop app control in this chat";
    for (const char* tool : {"bash_execute:", "wait_for_condition:"}) {
        const std::string shell = tool;
        if (key.rfind(shell, 0) != 0) continue;
        const std::string scope = key.substr(shell.size());
        static const std::map<std::string, std::string> languages = {{"python", "Python"}, {"node", "JavaScript"},
            {"perl", "Perl"}, {"ruby", "Ruby"}, {"php", "PHP"}, {"rscript", "R"}};
        if (scope.rfind("chat:", 0) == 0) {
            const auto language = languages.find(scope.substr(5));
            return "Run " + (language != languages.end() ? language->second + " code" : visible(scope.substr(5), Shown::Name) + " commands") +
                   ", which can read and change any file you can, start other programs and use the internet";
        }
        if (scope.rfind("cmd:", 0) == 0) return "Run " + visible(scope.substr(4), Shown::Name) + " commands";
        if (scope.rfind("exact:", 0) == 0) return "Run `" + visible(scope.substr(6), Shown::Name) + "`";
    }
    // A connector tool's chat-only key: mcp:<server>:<tool> (mcpGrantKey in tool_registry.cpp).
    if (key.rfind("mcp:", 0) == 0) {
        const std::string rest = key.substr(4);
        const size_t sep = rest.find(':');
        const std::string server = visible(rest.substr(0, sep), Shown::Name);
        const std::string tool = sep == std::string::npos ? "" : visible(rest.substr(sep + 1), Shown::Name);
        return tool.empty() ? server : tool + " (" + server + ")";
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
    // The words the Agent UI saved an "always" under before (_FAMILY_TOOLS in tool_grants.py), so it still counts.
    for (const auto& [tool, words] : {std::pair<const char*, const char*>{"read_clipboard", "reading your clipboard"},
                                      {"write_clipboard", "replacing your clipboard"},
                                      {"list_windows", "listing your open windows"},
                                      {"notify_desktop", "desktop notifications"}}) {
        if (key.substr(0, key.find(':')) == tool) return words;
    }
    if (key == "run_skill_tool:send-email/create_draft") return "new drafts in your mailbox";
    if (key == "run_skill_tool:slide-decks/update_deck_prefs") return "changes to your saved deck style";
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
    if (tool == "analyze_data_file") return "Analyzing " + argOf(args, "path");
    if (tool == "file_read") return "Reading " + argOf(args, "path");
    if (tool == "file_write") return "Writing " + argOf(args, "path");
    if (tool == "file_edit") return "Editing " + argOf(args, "path");
    if (tool == "file_search") return "Searching files";
    if (tool == "bash_execute") return "Running " + clip(argOf(args, "command"), 120);
    if (tool == "sleep") return "Waiting";
    if (tool == "wait_for_condition") return "Waiting until " + clip(argOf(args, "command"), 120) + " succeeds";
    if (tool == "get_shell_state") return "Checking the shell session";
    if (tool == "reset_shell_session") return "Resetting the shell session";
    if (tool == "download_file") return "Downloading " + argOf(args, "url");
    if (tool == "web_fetch") return "Reading " + argOf(args, "url");
    if (tool == "web_search") return "Searching the web for " + clip(argOf(args, "query"), 120);
    if (tool == "remember") return "Saving to memory";
    if (tool == "recall") return "Checking memory";
    if (tool == "search_skill_hub") return "Searching skills";
    if (tool == "install_skill") return "Installing the " + argOf(args, "name") + " skill";
    if (tool == "remove_skill") return "Removing the " + argOf(args, "name") + " skill";
    if (tool == "run_skill_tool") return "Running " + argOf(args, "tool") + " from " + argOf(args, "skill");
    if (tool == "capture_skill") return "Saving a skill";
    if (tool == "skill_status") return "Checking which skills are active";
    if (tool == "unload_skill") return "Closing the " + argOf(args, "name") + " skill";
    if (tool == "load_skill") return "Loading the " + argOf(args, "name") + " skill";
    if (tool == "summarize_document") return "Summarizing " + argOf(args, "file_path");
    if (tool == "query_documents") return "Searching the documents";
    if (tool == "add_watch_directory") return "Watching " + argOf(args, "directory");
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
        // Never the fields themselves: they can hold a skill's text or anything else meant for the model.
        if (argOf(result, "status") == "error" || result.contains("error")) return "Failed";
        const std::string count = countLine(result);
        return count.empty() ? "Done" : count;
    }
    return result.is_array() || result.is_null() ? "Done" : clip(dumps(result), 200);
}

} // namespace gaia
