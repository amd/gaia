// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/json_event_handler.h"

#include <algorithm>
#include <atomic>
#include <condition_variable>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <iostream>
#include <map>
#include <random>
#include <stdexcept>
#include <vector>

#include "gaia/agent.h"
#include "gaia/file_tools.h"
#include "gaia/shell_guard.h"
#include "gaia/tool_registry.h"

namespace gaia {

namespace {

constexpr const char* kPathAccessPrompt = "allow_path_access";
constexpr const char* kLlmFailure = "Unable to complete task due to LLM error: ";
constexpr auto kTokenBatch = std::chrono::milliseconds(30);
constexpr size_t kMaxEventData = 20000;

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

// --- Approval card text, shared with gaiacpp's stdio server and sidecar -----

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

namespace {

std::string newConfirmId() {
    static std::mutex m;
    static std::mt19937_64 rng(std::random_device{}());
    static const char* hex = "0123456789abcdef";
    std::lock_guard<std::mutex> lock(m);
    std::string s;
    for (int i = 0; i < 16; ++i) s.push_back(hex[rng() & 0xF]);
    return s;
}

bool isDecision(const std::string& d) { return d == "allow" || d == "deny" || d == "always" || d == "timeout"; }

void requireStdio(JsonEventSchema schema, const char* what) {
    if (schema != JsonEventSchema::Stdio) {
        throw std::logic_error(std::string("JsonEventOutputHandler::") + what +
                               " is part of the stdio contract: construct the handler with "
                               "JsonEventOptions{JsonEventSchema::Stdio}");
    }
}

}  // namespace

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

// ---------------------------------------------------------------------------
// Shared state: the output and the open approvals
// ---------------------------------------------------------------------------

// The handler keeps no pointer to an agent: the agent holds this state through the callbacks
// attach() gives it, and only it calls them, so neither can outlive the other's use.
struct JsonEventOutputHandler::State {
    JsonEventSchema schema = JsonEventSchema::Legacy;
    std::ostream* out = nullptr;
    std::chrono::milliseconds timeout{};
    std::function<std::string(const std::string&)> shellNote;

    std::mutex outMutex;
    bool outClosed = false;  // the handler is gone: its stream may be too

    std::mutex m;
    std::condition_variable cv;
    std::map<std::string, std::string> open;  // confirm_id -> decision, "" while waiting
    bool gone = false;                        // handler destroyed or output failed: nobody can answer
    std::atomic<bool> cancelled{false};       // until the next run starts
    std::atomic<bool> readerLost{false};      // the output failed: the run has nobody to report to
    unsigned long long runs = 0;
    std::string runId;
    std::string baseUrl;  // the attached agent's model server, for the error a failed run ends in

    void write(const json& event) {
        bool failed = false;
        {
            std::lock_guard<std::mutex> lock(outMutex);
            if (outClosed) return;
            try {
                *out << dumps(event) << "\n" << std::flush;
                failed = !*out;
            } catch (const std::ios_base::failure&) {
                failed = true;
            }
        }
        if (failed) readerLeft();
    }

    // Nobody can read a card any more, so none can be answered, and the run stops.
    void readerLeft() {
        std::lock_guard<std::mutex> lock(m);
        gone = true;
        readerLost = true;
        cv.notify_all();
    }

    bool stopRequested() const { return cancelled || readerLost; }

    // `agent` is the caller when the attached agent asks; null for an embedder's own prompt.
    ToolConfirmResult confirm(const std::string& tool, const json& args, Agent* agent) {
        const bool pathAccess = tool == kPathAccessPrompt;
        // "Always" is offered only where the grant is narrower than the tool; a chained line gets
        // it only as the programs it names, as gaiacpp --stdio does.
        const ToolInfo* info = agent ? agent->tools().findTool(tool) : nullptr;
        const std::string scope = info && info->grantScope ? info->grantScope(args) : "";
        const bool chained = info && isShellTool(tool) && scope.rfind("cmd:", 0) != 0 &&
                             judgeShellCommand(argOf(args, "command"), "", {}, nullptr).compound;
        const std::string key = info && !chained ? grantKeyOf(*info, args) : "";
        const std::string note = shellNote && isShellTool(tool) ? shellNote(argOf(args, "command")) : "";
        const std::string summary = approvalSummary(tool, args, note);

        std::unique_lock<std::mutex> lock(m);
        if (cancelled || gone) return ToolConfirmResult::UNATTENDED;
        std::string id;
        do id = newConfirmId();
        while (open.count(id));
        json event = {{"type", "needs_confirmation"},
                      {"run_id", runId},
                      {"action", tool},
                      {"summary", summary},
                      {"confirm_id", id}};
        if (!pathAccess) event["risk"] = toolRisk(tool);
        if (!key.empty()) event["always_scope"] = grantLabel(key);
        // Open before the card goes out, so an answer to it is never early.
        open[id] = "";
        lock.unlock();
        if (agent) agent->releaseNpu();
        write(event);
        lock.lock();
        const auto settled = [&] { return !open[id].empty() || cancelled || gone; };
        const auto now = std::chrono::steady_clock::now();
        // A timeout past the clock's end would overflow now + timeout: it means no deadline.
        if (timeout >= std::chrono::duration_cast<std::chrono::milliseconds>(
                           std::chrono::steady_clock::time_point::max() - now)) {
            cv.wait(lock, settled);
        } else {
            cv.wait_until(lock, now + timeout, settled);
        }
        const std::string decision = open[id];
        open.erase(id);
        if (decision == "allow") return ToolConfirmResult::ALLOW_ONCE;
        // Without a grant key "always" was not offered: it allows this one call.
        if (decision == "always") return key.empty() ? ToolConfirmResult::ALLOW_ONCE : ToolConfirmResult::ALWAYS_ALLOW;
        // Only an answered "deny" is the user's no; timeouts, cancels and a gone reader are not.
        return decision == "deny" ? ToolConfirmResult::DENY : ToolConfirmResult::UNATTENDED;
    }

    bool answer(const std::string& id, std::string decision, std::string* why) {
        const auto say = [why](const std::string& s) {
            if (why) *why = s;
        };
        if (!isDecision(decision)) {
            say("unknown decision '" + decision + "': denied");
            decision = "deny";
        } else {
            say("");
        }
        std::lock_guard<std::mutex> lock(m);
        if (id.empty()) {
            if (decision != "deny" && decision != "timeout") {
                say("dropped '" + decision + "': approving needs the confirm_id of the card");
                return false;
            }
            bool any = false;
            for (auto& [_, d] : open) {
                if (d.empty()) {
                    d = decision;
                    any = true;
                }
            }
            if (!any) {
                say("dropped '" + decision + "': nothing is waiting for an answer");
                return false;
            }
            cv.notify_all();
            return true;
        }
        const auto it = open.find(id);
        if (it == open.end()) {
            say("dropped '" + decision + "' for " + id + ": no open approval has that confirm_id");
            return false;
        }
        if (!it->second.empty()) {
            say("dropped '" + decision + "' for " + id + ": it was already answered '" + it->second + "'");
            return false;
        }
        it->second = decision;
        cv.notify_all();
        return true;
    }

    void cancel() {
        std::lock_guard<std::mutex> lock(m);
        cancelled = true;
        cv.notify_all();
    }
};

// ---------------------------------------------------------------------------
// Construction
// ---------------------------------------------------------------------------

JsonEventOutputHandler::JsonEventOutputHandler() : JsonEventOutputHandler(JsonEventOptions{}) {}

JsonEventOutputHandler::JsonEventOutputHandler(JsonEventOptions options)
    : options_(std::move(options)), state_(std::make_shared<State>()) {
    if (options_.confirmTimeout.count() <= 0) {
        throw std::invalid_argument("JsonEventOptions::confirmTimeout must be positive, got " +
                                    std::to_string(options_.confirmTimeout.count()) + " ms");
    }
    state_->schema = options_.schema;
    state_->out = options_.out ? options_.out : &std::cout;
    state_->timeout = options_.confirmTimeout;
    state_->shellNote = options_.shellNote;
}

JsonEventOutputHandler::~JsonEventOutputHandler() {
    {
        std::lock_guard<std::mutex> lock(state_->outMutex);
        state_->outClosed = true;
    }
    std::lock_guard<std::mutex> lock(state_->m);
    state_->gone = true;
    state_->cv.notify_all();
}

// ---------------------------------------------------------------------------
// Approvals and run boundaries
// ---------------------------------------------------------------------------

void JsonEventOutputHandler::attach(Agent& agent) {
    requireStdio(options_.schema, "attach()");
    {
        std::lock_guard<std::mutex> lock(state_->m);
        state_->baseUrl = agent.config().baseUrl;
    }
    // Hold the state, not the handler, so a wait can outlive a replaced handler. `self` is only
    // used when the agent itself calls, so it is alive then.
    std::shared_ptr<State> state = state_;
    Agent* self = &agent;
    agent.setToolConfirmCallback(
        [state, self](const std::string& tool, const json& args) { return state->confirm(tool, args, self); });
    // Keep a check the embedder set earlier rather than silently replacing it.
    std::function<bool()> earlier = agent.cancelCheck();
    agent.setCancelCheck([state, earlier] { return state->stopRequested() || (earlier && earlier()); });
}

ToolConfirmResult JsonEventOutputHandler::requestConfirmation(const std::string& tool, const json& args) {
    requireStdio(options_.schema, "requestConfirmation()");
    flushTokens();
    return state_->confirm(tool, args, nullptr);
}

bool JsonEventOutputHandler::answerConfirmation(const std::string& confirmId, const std::string& decision,
                                                std::string* why) {
    return state_->answer(confirmId, decision, why);
}

bool JsonEventOutputHandler::applyControl(const json& message, std::string* why) {
    const auto say = [why](const std::string& s) {
        if (why) *why = s;
    };
    if (!message.is_object() || !message.contains("gaia_control") || !message["gaia_control"].is_string()) {
        say("not a control message: it needs a string 'gaia_control'");
        return false;
    }
    const std::string verb = message["gaia_control"].get<std::string>();
    if (verb == "cancel") {
        cancelConfirmations();
        say("");
        return true;
    }
    if (verb != "tool_decision") {
        say("'" + verb + "' is not handled by JsonEventOutputHandler: it is the embedder's own policy");
        return false;
    }
    std::string fields[2];
    const char* names[2] = {"decision", "confirm_id"};
    for (int i = 0; i < 2; ++i) {
        if (!message.contains(names[i]) || message[names[i]].is_null()) continue;
        if (!message[names[i]].is_string()) {
            // An unreadable answer is not consent: the open approvals are denied.
            state_->answer("", "deny", nullptr);
            say(std::string("'") + names[i] + "' must be a string, got " + message[names[i]].type_name() +
                ": denied the open approvals");
            return false;
        }
        fields[i] = message[names[i]].get<std::string>();
    }
    return state_->answer(fields[1], fields[0], why);
}

void JsonEventOutputHandler::cancelConfirmations() { state_->cancel(); }

void JsonEventOutputHandler::emitRunResult(const json& result) {
    requireStdio(options_.schema, "emitRunResult()");
    if (!result.is_object()) {
        throw std::invalid_argument(std::string("emitRunResult() needs the object Agent::processQuery() returns, got ") +
                                    result.type_name());
    }
    flushTokens();
    resetStream();
    const std::string answer = result.value("result", "");
    const std::string status = result.value("status", "success");
    if (status == "cancelled") {
        emit({{"type", "final"}, {"answer", ""}});
        return;
    }
    if (status == "error" && answer.rfind(kLlmFailure, 0) == 0) {
        std::string baseUrl;
        {
            std::lock_guard<std::mutex> lock(state_->m);
            baseUrl = state_->baseUrl;
        }
        const std::string where = baseUrl.empty() ? std::string("The model server") : "The model server at " + baseUrl;
        emit({{"type", "error"},
              {"detail", where + " did not answer: " + answer.substr(std::string(kLlmFailure).size())}});
        return;
    }
    json terminal = {{"type", "final"}, {"answer", answer}};
    json usage = json::object();
    if (result.value("steps_taken", 0) > 0) usage["steps"] = result["steps_taken"];
    if (result.contains("usage") && result["usage"].is_object()) {
        const json& u = result["usage"];
        if (u.value("prompt_tokens", 0) > 0) {
            usage["input_tokens"] = u["prompt_tokens"];
            usage["cached_tokens"] = u.value("cached_tokens", 0);
        }
        if (u.value("completion_tokens", 0) > 0) usage["tokens"] = u["completion_tokens"];
    }
    if (result.value("tool_calls", 0) > 0) usage["tools_used"] = result["tool_calls"];
    if (!usage.empty()) terminal["usage"] = usage;
    emit(terminal);
}

void JsonEventOutputHandler::emitRunError(const std::string& detail) {
    requireStdio(options_.schema, "emitRunError()");
    flushTokens();
    resetStream();
    emit({{"type", "error"}, {"detail", detail}});
}

// ---------------------------------------------------------------------------
// Core emit — one JSON object per line, flushed immediately
// ---------------------------------------------------------------------------

void JsonEventOutputHandler::emit(const json& event) {
    state_->write(event);
}

void JsonEventOutputHandler::status(const std::string& message) {
    flushTokens();
    if (!message.empty()) emit({{"type", "status"}, {"message", message}});
}

void JsonEventOutputHandler::flushTokens() {
    std::lock_guard<std::mutex> lock(streamMutex_);
    flushTokensLocked();
}

void JsonEventOutputHandler::flushTokensLocked() {
    if (pending_.empty()) return;
    emit({{"type", "token"}, {"delta", pending_}});
    pending_.clear();
    lastTokens_ = std::chrono::steady_clock::now();
}

void JsonEventOutputHandler::resetStream() {
    std::lock_guard<std::mutex> lock(streamMutex_);
    inThink_ = false;
    held_.clear();
    pending_.clear();
}

// ---------------------------------------------------------------------------
// Core Progress/State
// ---------------------------------------------------------------------------

void JsonEventOutputHandler::printProcessingStart(const std::string& /*query*/,
                                                   int maxSteps,
                                                   const std::string& /*modelId*/) {
    // Reset counters for the new query.
    stepsTaken_ = 0;
    stepsLimit_ = maxSteps;
    toolsUsed_ = 0;
    currentTool_.clear();
    if (!stdio()) return;  // No event — matches Python SSEOutputHandler behavior.
    {
        std::lock_guard<std::mutex> lock(state_->m);
        state_->runId = "run-" + std::to_string(++state_->runs);
        state_->cancelled = false;
    }
    resetStream();
    status("Thinking");
}

void JsonEventOutputHandler::printStepHeader(int stepNum, int stepLimit) {
    stepsTaken_ = stepNum;
    stepsLimit_ = stepLimit;
    if (stdio()) return;
    emit({{"type", "step"},
          {"step", stepNum},
          {"total", stepLimit},
          {"status", "started"}});
}

void JsonEventOutputHandler::printStateInfo(const std::string& message) {
    if (stdio()) return;
    emit({{"type", "status"},
          {"status", "warning"},
          {"message", message}});
}

void JsonEventOutputHandler::printThought(const std::string& thought) {
    if (thought.empty() || stdio()) return;
    emit({{"type", "thinking"},
          {"content", thought}});
}

void JsonEventOutputHandler::printGoal(const std::string& goal) {
    if (goal.empty() || stdio()) return;
    emit({{"type", "status"},
          {"status", "working"},
          {"message", goal}});
}

void JsonEventOutputHandler::printPlan(const json& plan, int currentStep) {
    if (stdio()) return;
    emit({{"type", "plan"},
          {"steps", plan},
          {"current_step", currentStep}});
}

// ---------------------------------------------------------------------------
// Tool Execution
// ---------------------------------------------------------------------------

void JsonEventOutputHandler::printToolUsage(const std::string& toolName) {
    currentTool_ = toolName;
    ++toolsUsed_;
    if (stdio()) {
        flushTokens();
        return;
    }
    emit({{"type", "tool_start"},
          {"tool", toolName}});
}

void JsonEventOutputHandler::printToolComplete() {
    if (stdio()) return;
    emit({{"type", "tool_end"},
          {"success", true}});
}

void JsonEventOutputHandler::prettyPrintJson(const json& data,
                                              const std::string& title) {
    if (stdio()) {
        if (title == "Tool Args") {
            json event = {{"type", "tool_call"}, {"tool", currentTool_},
                          {"args", data.is_object() ? data : json::object()}};
            const std::string narration = toolNarration(currentTool_, data);
            if (!narration.empty()) event["narration"] = narration;
            emit(event);
        } else if (title == "Tool Result") {
            json shown = data;
            const std::string dumped = dumps(data);
            if (dumped.size() > kMaxEventData) shown = {{"truncated", true}, {"text", clip(dumped, kMaxEventData)}};
            emit({{"type", "tool_result"}, {"tool", currentTool_}, {"data", shown},
                  {"preview", toolResultPreview(currentTool_, data)}});
        }
        return;
    }
    if (title == "Tool Args") {
        // Emit tool_args with the full argument object.
        emit({{"type", "tool_args"},
              {"tool", currentTool_},
              {"args", data}});
    } else if (title == "Tool Result") {
        // Build a tool_result event from the result JSON.
        std::string status;
        if (data.is_object() && data.contains("status") && data["status"].is_string()) {
            status = data["status"].get<std::string>();
        }
        json event = {
            {"type", "tool_result"},
            {"title", currentTool_},
            {"success", status != "error" && status != "denied"}
        };

        // Include command_output if the tool result has stdout/stderr.
        if (data.contains("stdout") || data.contains("stderr") || data.contains("output")) {
            json cmdOutput;
            if (data.contains("stdout")) cmdOutput["stdout"] = data["stdout"];
            if (data.contains("stderr")) cmdOutput["stderr"] = data["stderr"];
            if (data.contains("output")) cmdOutput["output"] = data["output"];
            event["command_output"] = cmdOutput;
        }

        // Summary: prefer error message, then a short description.
        if (data.contains("error")) {
            event["summary"] = data["error"];
        } else if (data.contains("stdout") && data["stdout"].is_string()) {
            const auto& out = data["stdout"].get_ref<const std::string&>();
            event["summary"] = out.size() > 200 ? out.substr(0, 200) + "..." : out;
        } else {
            event["summary"] = status.empty() ? std::string("completed") : status;
        }

        event["result_data"] = data;
        emit(event);
    } else {
        // Generic JSON output — emit as status info.
        emit({{"type", "status"},
              {"status", "info"},
              {"message", data.dump(-1, ' ', false, json::error_handler_t::replace)}});
    }
}

void JsonEventOutputHandler::printToolProgress(const std::string& phase, const std::string& message) {
    if (!stdio()) {
        OutputHandler::printToolProgress(phase, message);
        return;
    }
    emit({{"type", "status"}, {"message", message}, {"phase", phase}});
}

void JsonEventOutputHandler::printReasoningProgress(size_t words) {
    if (!stdio()) return;
    emit({{"type", "status"}, {"phase", "reasoning"}, {"words", words},
          {"message", "Reasoning - " + std::to_string(words) + " words so far"}});
}

// ---------------------------------------------------------------------------
// Status Messages
// ---------------------------------------------------------------------------

void JsonEventOutputHandler::printError(const std::string& message) {
    // Under the stdio contract `error` ends a run, so a step's error is a status line.
    if (stdio()) return status(message);
    emit({{"type", "agent_error"},
          {"content", message}});
}

void JsonEventOutputHandler::printWarning(const std::string& message) {
    if (stdio()) return status(message);
    emit({{"type", "status"},
          {"status", "warning"},
          {"message", message}});
}

void JsonEventOutputHandler::printInfo(const std::string& message) {
    if (stdio()) return status(message);
    emit({{"type", "status"},
          {"status", "info"},
          {"message", message}});
}

// ---------------------------------------------------------------------------
// Progress Indicators
// ---------------------------------------------------------------------------

void JsonEventOutputHandler::startProgress(const std::string& message) {
    if (stdio()) return;
    emit({{"type", "status"},
          {"status", "working"},
          {"message", message}});
}

void JsonEventOutputHandler::stopProgress() {
    // No event — progress end is implicit when the next event arrives.
}

// ---------------------------------------------------------------------------
// Completion
// ---------------------------------------------------------------------------

void JsonEventOutputHandler::printFinalAnswer(const std::string& answer,
                                               const UsageStats& usage) {
    // Stdio: the run's `final` comes from emitRunResult(), once per run.
    if (stdio()) return;
    json event = {{"type", "answer"},
                  {"content", answer},
                  {"steps", stepsTaken_},
                  {"tools_used", toolsUsed_}};
    if (usage.totalTokens > 0) {
        event["usage"] = usage.toJson();
    }
    emit(event);
}

void JsonEventOutputHandler::printCompletion(int stepsTaken, int stepsLimit) {
    if (stdio()) return;
    emit({{"type", "status"},
          {"status", "complete"},
          {"steps", stepsTaken},
          {"total", stepsLimit}});
}

// ---------------------------------------------------------------------------
// Streaming
// ---------------------------------------------------------------------------

void JsonEventOutputHandler::printStreamToken(const std::string& token) {
    if (!stdio()) {
        emit({{"type", "chunk"},
              {"content", token}});
        return;
    }
    std::lock_guard<std::mutex> lock(streamMutex_);
    // Reasoning stays out of the answer. A tag may be split across tokens, so a possible
    // tag prefix is held back.
    std::string text = held_ + token;
    held_.clear();
    std::string visibleText;
    size_t i = 0;
    while (i < text.size()) {
        const std::string marker = inThink_ ? "</think>" : "<think>";
        const size_t at = text.find(marker, i);
        if (at == std::string::npos) {
            size_t keep = 0;
            for (size_t k = (std::min)(marker.size() - 1, text.size() - i); k > 0; --k) {
                if (text.compare(text.size() - k, k, marker, 0, k) == 0) {
                    keep = k;
                    break;
                }
            }
            if (!inThink_) visibleText += text.substr(i, text.size() - i - keep);
            held_ = text.substr(text.size() - keep);
            break;
        }
        if (!inThink_) visibleText += text.substr(i, at - i);
        inThink_ = !inThink_;
        i = at + marker.size();
    }
    // One event per token fills a pipe faster than a UI draws it, so tokens go in small batches.
    pending_ += visibleText;
    if (std::chrono::steady_clock::now() - lastTokens_ >= kTokenBatch) flushTokensLocked();
}

void JsonEventOutputHandler::printStreamEnd() {
    // Legacy: no event — stream end is signaled by the answer event.
    if (!stdio()) return;
    {
        std::lock_guard<std::mutex> lock(streamMutex_);
        if (!inThink_) pending_ += held_;
        flushTokensLocked();
    }
    resetStream();
}

void JsonEventOutputHandler::printAnswerRetracted(const std::string&) {
    if (stdio()) {
        resetStream();
        emit({{"type", "status"},
              {"phase", "answer_check"},
              {"message", "Checking the answer"},
              {"retracts_answer", true}});
        return;
    }
    emit({{"type", "status"},
          {"status", "working"},
          {"phase", "answer_check"},
          {"message", "Checking the answer"},
          {"retracts_answer", true}});
}

} // namespace gaia
