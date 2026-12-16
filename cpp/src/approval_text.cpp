// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/approval_text.h"

#include "text_util.h"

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
    if (tool == "file_write" && number("bytes_written")) {
        return "Saved " + name + " (" + counted(r["bytes_written"].get<long long>(), "byte", "bytes") + ")";
    }
    if (tool == "download_file" && number("size")) {
        return "Saved " + name + " (" + counted(r["size"].get<long long>(), "byte", "bytes") + ")";
    }
    if (tool == "file_read" && number("lines")) {
        return "Read " + counted(r["lines"].get<long long>(), "line", "lines") + " from " + name;
    }
    if (tool == "file_search" && number("total")) {
        return "Found " + counted(r["total"].get<long long>(), "match", "matches");
    }
    if (tool == "analyze_data_file" && number("row_count")) {
        const std::string file = r.contains("file") && r["file"].is_string() ? r["file"].get<std::string>() : "the file";
        return "Analyzed " + counted(r["row_count"].get<long long>(), "row", "rows") + " of " + file;
    }
    if (tool == "browse_directory" && number("total")) {
        return "Listed " + counted(r["total"].get<long long>(), "item", "items") + " in " + name;
    }
    if (tool == "tree" && number("folders") && number("files")) {
        return "Drew " + counted(r["folders"].get<long long>(), "folder", "folders") + " and " +
               counted(r["files"].get<long long>(), "file", "files");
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

// The body of an approval prompt: what the call will do, with no tool name or JSON.
// The command keeps its line breaks; a path, URL or id is one line, so its
// own text can't add a line that reads as part of the card, and a joiner or
// mark in a name can't make it read as another.
std::string promptSummary(const std::string& tool, const json& args) {
    const auto one = [&args](const char* key) { return visible(argOf(args, key), Shown::Name); };
    if (tool == kPathAccessPrompt) {
        const std::string kind = argOf(args, "kind");
        if (kind == "folder") return "Allow GAIA to use the folder " + one("path") + " and everything in it for this session?";
        if (kind == "file") return "Allow GAIA to use the file " + one("path") + " for this session?";
        return "Allow GAIA to use " + one("path") + " for this session?";
    }
    if (isShellTool(tool)) return visible(argOf(args, "command"), Shown::Command);
    if (tool == "file_write") {
        return one("path") + "\n\nWhat will be saved:\n" + shownBlock(argOf(args, "content"));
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
    if (tool == "download_file") {
        const std::string folder = argOf(args, "save_to");
        return one("url") + "\n\nSave in: " + (folder.empty() ? std::string("the working folder") : one("save_to"));
    }
    if (tool == "install_skill") {
        const std::string version = argOf(args, "version");
        return "Install the " + one("name") + " skill from the GAIA skill hub" +
               (version.empty() || version == "*" ? std::string() : "\n\nVersion: " + one("version"));
    }
    if (tool == "remove_skill") return "Delete the " + one("name") + " skill from your skills folder";
    if (tool == "capture_skill") {
        const std::string source = detail::trimAllSpace(argOf(args, "source"));
        const bool link = source.rfind("http://", 0) == 0 || source.rfind("https://", 0) == 0;
        const std::string what = link ? "Add the skill at " + one("source")
                                 : source.find('\n') != std::string::npos
                                     ? "Add this skill:\n\n" + visible(source, Shown::Prose)
                                     : "Add the skill in " + one("source");
        const std::string name = argOf(args, "name");
        return what + " to your skills folder" + (name.empty() ? std::string() : "\n\nSave as: " + one("name"));
    }
    if (tool == "dump_document") {
        const std::string target = argOf(args, "output_path");
        return "Save the text of " + one("file_name") + "\n\nSave as: " +
               (target.empty() ? std::string("a new file in the working folder") : one("output_path"));
    }
    if (tool == "web_search") return one("query");
    if (tool.rfind("git_", 0) == 0) {
        return "This repository's own git settings name a program for git to start. Run git here anyway?";
    }
    if (tool == "take_screenshot") {
        const std::string to = one("output_path");
        return to.empty() ? "The whole screen" : "The whole screen, saved to " + to;
    }
    if (tool == "generate_music" || tool == "generate_sound_effect") {
        const std::string to = one("save_to");
        const std::string p = clipCounted(visible(argOf(args, "prompt"), Shown::Line), 600);
        return to.empty() ? p : p + "\nA copy saved to " + to;
    }
    if (tool == "generate_image") {
        const std::string to = one("output_path");
        const std::string p = clipCounted(visible(argOf(args, "prompt"), Shown::Line), 600);
        return to.empty() ? p : p + "\nSaved to " + to;
    }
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
    if (tool == "web_fetch" || tool == "web_search" || tool == "take_screenshot") return "read";
    return "write";
}

std::string grantLabel(const std::string& key) {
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
    return "Use " + visible(key.substr(0, key.find(':')), Shown::Name);
}

std::string toolNarration(const std::string& tool, const json& args) {
    if (tool == "file_read") return "Reading " + argOf(args, "path");
    if (tool == "file_write") return "Writing " + argOf(args, "path");
    if (tool == "file_edit") return "Editing " + argOf(args, "path");
    if (tool == "file_search") return "Searching files";
    if (tool == "browse_directory" || tool == "tree") {
        const std::string folder = argOf(args, "path").empty() ? "this folder" : argOf(args, "path");
        return (tool == "tree" ? "Mapping the folders under " : "Listing ") + folder;
    }
    if (tool == "file_info") return "Inspecting " + argOf(args, "path");
    if (tool == "analyze_data_file") return "Working out the figures in " + argOf(args, "file_path");
    if (tool == "create_table") return "Creating the " + argOf(args, "table_name") + " table";
    if (tool == "insert_data") return "Adding rows to the " + argOf(args, "table_name") + " table";
    if (tool == "query_data") return "Querying the scratchpad";
    if (tool == "list_tables") return "Listing the scratchpad tables";
    if (tool == "drop_table") return "Removing the " + argOf(args, "table_name") + " table";
    if (tool == "bash_execute") return "Running " + clip(argOf(args, "command"), 120);
    if (tool == "wait_for_condition") return "Waiting until " + clip(argOf(args, "command"), 120) + " succeeds";
    if (tool == "get_shell_state") return "Checking the shell session";
    if (tool == "reset_shell_session") return "Resetting the shell session";
    if (tool == "web_fetch") return "Reading " + argOf(args, "url");
    if (tool == "download_file") return "Downloading " + argOf(args, "url");
    if (tool == "web_search") return "Searching the web for " + clip(argOf(args, "query"), 120);
    if (tool == "remember") return "Saving to memory";
    if (tool == "recall") return "Checking memory";
    if (tool == "load_skill") return "Loading the " + argOf(args, "name") + " skill";
    if (tool == "install_skill") return "Installing the " + argOf(args, "name") + " skill";
    if (tool == "remove_skill") return "Removing the " + argOf(args, "name") + " skill";
    if (tool == "capture_skill") return "Saving a skill";
    if (tool == "search_skill_hub") {
        const std::string query = argOf(args, "query");
        return query.empty() ? std::string("Browsing the skill hub") : "Searching the skill hub for " + query;
    }
    if (tool == "query_documents") return "Searching the documents";
    if (tool == "query_specific_file") return "Searching " + argOf(args, "file_path");
    if (tool == "search_indexed_chunks") return "Looking for " + argOf(args, "pattern") + " in the documents";
    if (tool == "rag_status") return "Checking the document index";
    if (tool == "add_watch_directory") return "Watching " + argOf(args, "directory");
    if (tool == "summarize_document") return "Summarizing " + argOf(args, "file_path");
    if (tool == "generate_music") return "Making music";
    if (tool == "generate_sound_effect") return "Making a sound effect";
    if (tool == "text_to_speech") return "Speaking";
    if (tool == "export_transcript") return "Exporting transcript";
    if (tool == "transcribe_media") return "Transcribing " + argOf(args, "file_path");
    if (tool == "refine_transcript") return "Naming the speakers";
    if (tool == "analyze_transcript") return "Reading the recording";
    if (tool == "dictate_document") return "Dictating " + argOf(args, "file_path");
    if (tool == "extract_document_items") return "Listing every item in " + argOf(args, "file_path");
    if (tool == "save_extracted_items") return "Saving the full list to " + argOf(args, "file_path");
    if (tool == "dump_document") return "Saving the text of " + argOf(args, "file_name");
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
