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

namespace gaia {

namespace {

std::string dumps(const json& j) { return j.dump(-1, ' ', false, json::error_handler_t::replace); }

std::string clip(const std::string& s, size_t n) {
    if (s.size() <= n) return s;
    size_t cut = n;
    while (cut > 0 && (static_cast<unsigned char>(s[cut]) & 0xC0) == 0x80) --cut;
    return s.substr(0, cut) + "…";
}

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

// Cut to about n bytes and count what was left out: a bare "…" reads as the whole value.
std::string clipCounted(const std::string& s, size_t n) {
    if (s.size() <= n) return s;
    size_t cut = n;
    while (cut > 0 && (static_cast<unsigned char>(s[cut]) & 0xC0) == 0x80) --cut;
    long long hidden = 0;
    for (size_t i = cut; i < s.size(); ++i) hidden += (static_cast<unsigned char>(s[i]) & 0xC0) != 0x80;
    return s.substr(0, cut) + "… [+" + counted(hidden, "more character", "more characters") + " not shown]";
}

struct CodeRange {
    char32_t low, high;
};

// The sets src/gaia/agents/base/person_approval.py shows as a code;
// tests/unit/test_gaiacpp_hidden_text_parity.py keeps them equal.
// Every control, format, line/paragraph separator and default-ignorable
// character except tab, newline, ZWNJ, ZWJ, LRM and RLM, and the variation selectors.
constexpr CodeRange kHidden[] = {
    {0x0000, 0x0008}, {0x000B, 0x001F}, {0x007F, 0x009F}, {0x00AD, 0x00AD},
    {0x034F, 0x034F}, {0x0600, 0x0605}, {0x061C, 0x061C}, {0x06DD, 0x06DD},
    {0x070F, 0x070F}, {0x0890, 0x0891}, {0x08E2, 0x08E2}, {0x115F, 0x1160},
    {0x17B4, 0x17B5}, {0x180B, 0x180F}, {0x200B, 0x200B}, {0x2028, 0x202E},
    {0x2060, 0x206F}, {0x2800, 0x2800}, {0x3164, 0x3164}, {0xFEFF, 0xFEFF},
    {0xFFA0, 0xFFA0}, {0xFFF0, 0xFFFB}, {0x110BD, 0x110BD}, {0x110CD, 0x110CD},
    {0x13430, 0x1343F}, {0x1BCA0, 0x1BCA3}, {0x1D173, 0x1D17A}, {0xE0000, 0xE00FF},
    {0xE01F0, 0xE0FFF},
};
// Extended_Pictographic: an emoji that FE0E/FE0F may follow.
constexpr CodeRange kPictographic[] = {
    {0x00A9, 0x00A9}, {0x00AE, 0x00AE}, {0x203C, 0x203C}, {0x2049, 0x2049},
    {0x2122, 0x2122}, {0x2139, 0x2139}, {0x2194, 0x2199}, {0x21A9, 0x21AA},
    {0x231A, 0x231B}, {0x2328, 0x2328}, {0x23CF, 0x23CF}, {0x23E9, 0x23F3},
    {0x23F8, 0x23FA}, {0x24C2, 0x24C2}, {0x25AA, 0x25AB}, {0x25B6, 0x25B6},
    {0x25C0, 0x25C0}, {0x25FB, 0x25FE}, {0x2600, 0x2604}, {0x260E, 0x260E},
    {0x2611, 0x2611}, {0x2614, 0x2615}, {0x2618, 0x2618}, {0x261D, 0x261D},
    {0x2620, 0x2620}, {0x2622, 0x2623}, {0x2626, 0x2626}, {0x262A, 0x262A},
    {0x262E, 0x262F}, {0x2638, 0x263A}, {0x2640, 0x2640}, {0x2642, 0x2642},
    {0x2648, 0x2653}, {0x265F, 0x2660}, {0x2663, 0x2663}, {0x2665, 0x2666},
    {0x2668, 0x2668}, {0x267B, 0x267B}, {0x267E, 0x267F}, {0x2692, 0x2697},
    {0x2699, 0x2699}, {0x269B, 0x269C}, {0x26A0, 0x26A1}, {0x26A7, 0x26A7},
    {0x26AA, 0x26AB}, {0x26B0, 0x26B1}, {0x26BD, 0x26BE}, {0x26C4, 0x26C5},
    {0x26C8, 0x26C8}, {0x26CE, 0x26CF}, {0x26D1, 0x26D1}, {0x26D3, 0x26D4},
    {0x26E9, 0x26EA}, {0x26F0, 0x26F5}, {0x26F7, 0x26FA}, {0x26FD, 0x26FD},
    {0x2702, 0x2702}, {0x2705, 0x2705}, {0x2708, 0x270D}, {0x270F, 0x270F},
    {0x2712, 0x2712}, {0x2714, 0x2714}, {0x2716, 0x2716}, {0x271D, 0x271D},
    {0x2721, 0x2721}, {0x2728, 0x2728}, {0x2733, 0x2734}, {0x2744, 0x2744},
    {0x2747, 0x2747}, {0x274C, 0x274C}, {0x274E, 0x274E}, {0x2753, 0x2755},
    {0x2757, 0x2757}, {0x2763, 0x2764}, {0x2795, 0x2797}, {0x27A1, 0x27A1},
    {0x27B0, 0x27B0}, {0x27BF, 0x27BF}, {0x2934, 0x2935}, {0x2B05, 0x2B07},
    {0x2B1B, 0x2B1C}, {0x2B50, 0x2B50}, {0x2B55, 0x2B55}, {0x3030, 0x3030},
    {0x303D, 0x303D}, {0x3297, 0x3297}, {0x3299, 0x3299}, {0x1F004, 0x1F004},
    {0x1F02C, 0x1F02F}, {0x1F094, 0x1F09F}, {0x1F0AF, 0x1F0B0}, {0x1F0C0, 0x1F0C0},
    {0x1F0CF, 0x1F0D0}, {0x1F0F6, 0x1F0FF}, {0x1F170, 0x1F171}, {0x1F17E, 0x1F17F},
    {0x1F18E, 0x1F18E}, {0x1F191, 0x1F19A}, {0x1F1AE, 0x1F1E5}, {0x1F201, 0x1F20F},
    {0x1F21A, 0x1F21A}, {0x1F22F, 0x1F22F}, {0x1F232, 0x1F23A}, {0x1F23C, 0x1F23F},
    {0x1F249, 0x1F25F}, {0x1F266, 0x1F321}, {0x1F324, 0x1F393}, {0x1F396, 0x1F397},
    {0x1F399, 0x1F39B}, {0x1F39E, 0x1F3F0}, {0x1F3F3, 0x1F3F5}, {0x1F3F7, 0x1F3FA},
    {0x1F400, 0x1F4FD}, {0x1F4FF, 0x1F53D}, {0x1F549, 0x1F54E}, {0x1F550, 0x1F567},
    {0x1F56F, 0x1F570}, {0x1F573, 0x1F57A}, {0x1F587, 0x1F587}, {0x1F58A, 0x1F58D},
    {0x1F590, 0x1F590}, {0x1F595, 0x1F596}, {0x1F5A4, 0x1F5A5}, {0x1F5A8, 0x1F5A8},
    {0x1F5B1, 0x1F5B2}, {0x1F5BC, 0x1F5BC}, {0x1F5C2, 0x1F5C4}, {0x1F5D1, 0x1F5D3},
    {0x1F5DC, 0x1F5DE}, {0x1F5E1, 0x1F5E1}, {0x1F5E3, 0x1F5E3}, {0x1F5E8, 0x1F5E8},
    {0x1F5EF, 0x1F5EF}, {0x1F5F3, 0x1F5F3}, {0x1F5FA, 0x1F64F}, {0x1F680, 0x1F6C5},
    {0x1F6CB, 0x1F6D2}, {0x1F6D5, 0x1F6E5}, {0x1F6E9, 0x1F6E9}, {0x1F6EB, 0x1F6F0},
    {0x1F6F3, 0x1F6FF}, {0x1F7DA, 0x1F7FF}, {0x1F80C, 0x1F80F}, {0x1F848, 0x1F84F},
    {0x1F85A, 0x1F85F}, {0x1F888, 0x1F88F}, {0x1F8AE, 0x1F8AF}, {0x1F8BC, 0x1F8BF},
    {0x1F8C2, 0x1F8CF}, {0x1F8D9, 0x1F8FF}, {0x1F90C, 0x1F93A}, {0x1F93C, 0x1F945},
    {0x1F947, 0x1F9FF}, {0x1FA58, 0x1FA5F}, {0x1FA6E, 0x1FAFF}, {0x1FC00, 0x1FFFD},
};
// Kept in prose, but coded in a name (Shown::Name): there they only make one name read as another.
// Tab and line feed, then ZWNJ, ZWJ, LRM and RLM.
constexpr CodeRange kKeptInProse[] = {
    {0x0009, 0x000A}, {0x200C, 0x200F},
};
constexpr CodeRange kVariationSelectors[] = {
    {0xFE00, 0xFE0F}, {0xE0100, 0xE01EF},
};
// FE0F followed by U+20E3 makes a keycap of one of these.
constexpr char kKeycapBases[] = "0123456789#*";
// CJK ideographs, which an ideographic variation selector (E0100-E01EF) may follow.
constexpr CodeRange kIdeographs[] = {
    {0x3400, 0x4DBF}, {0x4E00, 0x9FFF}, {0xF900, 0xFAFF}, {0x20000, 0x2A6DF},
    {0x2A700, 0x2B73F}, {0x2B740, 0x2B81F}, {0x2B820, 0x2CEAF}, {0x2CEB0, 0x2EBEF},
    {0x2EBF0, 0x2EE5F}, {0x2F800, 0x2FA1F}, {0x30000, 0x3134F}, {0x31350, 0x323AF},
};

template <size_t N>
bool among(const CodeRange (&ranges)[N], char32_t cp) {
    for (const auto& r : ranges) {
        if (cp >= r.low && cp <= r.high) return true;
    }
    return false;
}

// One code point decoded from s at i, with its byte length; length 0 when s[i] starts no valid UTF-8.
std::pair<char32_t, size_t> decodeAt(const std::string& s, size_t i) {
    const auto c = static_cast<unsigned char>(s[i]);
    if (c < 0x80) return {c, 1};
    const size_t len = c >= 0xF5 ? 0 : c >= 0xF0 ? 4 : c >= 0xE0 ? 3 : c >= 0xC2 ? 2 : 0;
    if (len == 0 || i + len > s.size()) return {0, 0};
    char32_t cp = c & (0x7F >> len);
    for (size_t k = 1; k < len; ++k) {
        const auto b = static_cast<unsigned char>(s[i + k]);
        if ((b & 0xC0) != 0x80) return {0, 0};
        cp = (cp << 6) | (b & 0x3F);
    }
    const char32_t least = len == 2 ? 0x80 : len == 3 ? 0x800 : 0x10000;
    if (cp < least || cp > 0x10FFFF || (cp >= 0xD800 && cp <= 0xDFFF)) return {0, 0};
    return {cp, len};
}

// Whether the variation selector at cps[at] does what Unicode defines, so it stays as written.
bool selectorFits(const std::vector<char32_t>& cps, size_t at) {
    if (at == 0) return false;
    const char32_t cp = cps[at], previous = cps[at - 1];
    if (cp == 0xFE0E || cp == 0xFE0F) {
        if (among(kPictographic, previous)) return true;
        const bool keycapBase = previous != 0 && previous < 0x80 &&
                                std::strchr(kKeycapBases, static_cast<char>(previous)) != nullptr;
        return cp == 0xFE0F && keycapBase && at + 1 < cps.size() && cps[at + 1] == 0x20E3;
    }
    if (cp >= 0xE0100 && cp <= 0xE01EF) return among(kIdeographs, previous);
    return false;
}

}  // namespace

std::string visible(const std::string& raw, Shown how) {
    const bool strict = how == Shown::Name || how == Shown::Command;
    std::string s;
    s.reserve(raw.size());
    for (size_t i = 0; i < raw.size(); ++i) {
        if (how != Shown::Name && raw[i] == '\r' && i + 1 < raw.size() && raw[i + 1] == '\n') continue;
        s += raw[i];
    }
    std::vector<char32_t> cps;
    std::vector<size_t> starts, lengths;
    for (size_t i = 0; i < s.size();) {
        const auto [cp, len] = decodeAt(s, i);
        cps.push_back(len ? cp : 0xFFFD);
        starts.push_back(i);
        lengths.push_back(len ? len : 1);
        i += len ? len : 1;
    }
    std::string out;
    out.reserve(s.size());
    for (size_t k = 0; k < cps.size(); ++k) {
        const char32_t cp = cps[k];
        const bool decoded = !(cp == 0xFFFD && lengths[k] == 1);
        const bool selector = among(kVariationSelectors, cp);
        const bool layout = cp == '\t' || cp == '\n';
        const bool code =
            decoded && ((cp == '\n' && how == Shown::Line) || among(kHidden, cp) ||
                        (strict && among(kKeptInProse, cp) && !(how == Shown::Command && layout)) ||
                        (selector && (strict || !selectorFits(cps, k))));
        if (code) {
            char buf[16];
            std::snprintf(buf, sizeof buf, "[U+%04X]", static_cast<unsigned>(cp));
            out += buf;
        } else {
            out.append(s, starts[k], lengths[k]);
        }
    }
    return out;
}

namespace {

// Up to 12 lines of text a call would write, indented, with the rest counted.
std::string shownBlock(const std::string& text) {
    constexpr size_t kLines = 12;
    std::string out;
    size_t lines = 0, start = 0;
    while (start < text.size()) {
        const size_t end = (std::min)(text.find('\n', start), text.size());
        if (++lines <= kLines) {
            std::string line = text.substr(start, end - start);
            if (!line.empty() && line.back() == '\r') line.pop_back();
            std::string spaced;
            for (const char ch : line) spaced += ch == '\t' ? std::string("    ") : std::string(1, ch);
            out += "    " + clipCounted(visible(spaced), 200) + "\n";
        }
        start = end + 1;
    }
    if (lines > kLines) {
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
    if (tool == "web_fetch") return one("url");
    if (tool == "web_search") return one("query");
    if (tool == "take_screenshot") {
        const std::string to = one("output_path");
        return to.empty() ? "The whole screen" : "The whole screen, saved to " + to;
    }
    if (tool == "generate_image") {
        return clipCounted(visible(argOf(args, "prompt"), Shown::Line), 600) + "\nSaved to " + one("output_path");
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

std::string toolRisk(const std::string& tool) {
    if (isShellTool(tool)) return "execute";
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
