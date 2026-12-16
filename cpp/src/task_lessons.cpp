// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/task_lessons.h"

#include <algorithm>
#include <cctype>

#include "gaia/utf8.h"
#include "text_util.h"

namespace gaia {

const char* const TaskLessons::kNote =
    "Failures so far in this task. Don't repeat a form that already failed; "
    "use what worked, or a different approach.";

namespace {

std::string squashed(const std::string& text) {
    std::string out;
    bool space = false;
    for (char c : text) {
        if (std::isspace(static_cast<unsigned char>(c))) {
            space = !out.empty();
            continue;
        }
        if (space) out += ' ';
        space = false;
        out += c;
    }
    return out;
}

std::string clipped(const std::string& text, std::size_t max) {
    return text.size() <= max ? text : utf8Clip(text, max - 3) + "...";
}

std::string callText(const json& args) {
    const std::string text = args.contains("command") && args["command"].is_string()
                                 ? args["command"].get<std::string>()
                                 : args.dump(-1, ' ', false, json::error_handler_t::replace);
    return clipped(squashed(text), 120);
}

std::string errorBrief(const json& result) {
    if (result.is_object()) {
        for (const char* key : {"error", "message", "stderr"}) {
            if (!result.contains(key)) continue;
            const json& v = result[key];
            std::string text;
            if (v.is_string()) text = v.get<std::string>();
            else if (v.is_object() && v.contains("message") && v["message"].is_string()) text = v["message"];
            text = squashed(text);
            if (!text.empty()) return clipped(text, 200);
        }
    } else if (result.is_string()) {
        const std::string text = squashed(result.get<std::string>());
        if (!text.empty()) return clipped(text, 200);
    }
    return "the tool returned an error";
}

// `cd <dir> &&` or `cd <dir>;` at the start of a command line, as the Python agent strips it.
bool stripCd(std::string& text) {
    std::size_t i = 0;
    while (i < text.size() && std::isspace(static_cast<unsigned char>(text[i]))) ++i;
    if (text.size() - i < 3 || detail::lowerAscii(text.substr(i, 2)) != "cd" ||
        !std::isspace(static_cast<unsigned char>(text[i + 2])))
        return false;
    i += 2;
    while (i < text.size() && std::isspace(static_cast<unsigned char>(text[i]))) ++i;
    if (detail::lowerAscii(text.substr(i, 3)) == "/d " || detail::lowerAscii(text.substr(i, 3)) == "/d\t") {
        i += 2;
        while (i < text.size() && std::isspace(static_cast<unsigned char>(text[i]))) ++i;
    }
    if (i >= text.size()) return false;
    if (text[i] == '"' || text[i] == '\'') {
        const std::size_t end = text.find(text[i], i + 1);
        if (end == std::string::npos) return false;
        i = end + 1;
    } else {
        while (i < text.size() && !std::isspace(static_cast<unsigned char>(text[i])) && text[i] != ';' &&
               text.compare(i, 2, "&&") != 0)
            ++i;
    }
    while (i < text.size() && std::isspace(static_cast<unsigned char>(text[i]))) ++i;
    if (text.compare(i, 2, "&&") == 0) i += 2;
    else if (i < text.size() && text[i] == ';') i += 1;
    else return false;
    text = text.substr(i);
    return true;
}

}  // namespace

std::string TaskLessons::streakKey(const std::string& tool, const json& args) {
    if (!args.is_object() || !args.contains("command") || !args["command"].is_string()) return tool;
    std::string text = args["command"].get<std::string>();
    while (stripCd(text)) {
    }
    std::size_t start = 0;
    while (start < text.size() && std::isspace(static_cast<unsigned char>(text[start]))) ++start;
    std::size_t end = start;
    while (end < text.size() && !std::isspace(static_cast<unsigned char>(text[end]))) ++end;
    if (start == end) return tool;
    std::string word = text.substr(start, end - start);
    while (!word.empty() && (word.front() == '"' || word.front() == '\'')) word.erase(0, 1);
    while (!word.empty() && (word.back() == '"' || word.back() == '\'')) word.pop_back();
    const std::size_t slash = word.find_last_of("/\\");
    std::string program = detail::lowerAscii(slash == std::string::npos ? word : word.substr(slash + 1));
    if (program.size() > 4 && program.compare(program.size() - 4, 4, ".exe") == 0) program.resize(program.size() - 4);
    return tool + " (" + program + ")";
}

bool TaskLessons::failed(const json& result) {
    if (!result.is_object()) return false;
    if (result.contains("return_code") || result.contains("exit_code")) return false;
    if (result.value("rate_limited", json()) == true) return false;
    const std::string status = result.contains("status") && result["status"].is_string()
                                   ? detail::lowerAscii(result["status"].get<std::string>())
                                   : "";
    if (status == "error" || status == "denied") return true;
    if (result.value("success", json()) == false) return true;
    if (result.value("ok", json()) == false) return true;
    if (result.value("isError", json()) == true) return true;
    if (result.contains("error") && !result["error"].is_null() && !result["error"].is_boolean() &&
        status != "success")
        return true;
    return false;
}

std::optional<std::vector<std::string>> TaskLessons::record(const std::string& tool, const json& args,
                                                            const json& result) {
    const json noArgs = json::object();
    const json& a = args.is_object() ? args : noArgs;
    const std::string key = streakKey(tool, a);
    auto it = std::find_if(lessons_.begin(), lessons_.end(), [&](const auto& p) { return p.first == key; });
    if (failed(result)) {
        Lesson lesson;
        if (it != lessons_.end()) {
            lesson = std::move(it->second);
            lessons_.erase(it);
        }
        lesson.failures += 1;
        lesson.error = errorBrief(result);
        lesson.failedCall = callText(a);
        lessons_.emplace_back(key, std::move(lesson));
        while (lessons_.size() > kMaxLessons) lessons_.erase(lessons_.begin());
        // A first failure's own result already says everything.
        if (lessons_.back().second.failures > 1 || lessons_.size() > 1) return lines();
        return std::nullopt;
    }
    if (it != lessons_.end()) it->second.worked = callText(a);
    return std::nullopt;
}

std::vector<std::string> TaskLessons::lines() const {
    std::vector<std::string> out;
    for (const auto& [key, lesson] : lessons_) {
        std::string line = key;
        if (lesson.failures > 1) line += " (" + std::to_string(lesson.failures) + "x)";
        line += ": `" + lesson.failedCall + "` failed: " + lesson.error;
        if (!lesson.worked.empty()) line += " — later worked: `" + lesson.worked + "`";
        out.push_back(std::move(line));
    }
    return out;
}

json withTaskLessons(json result, const std::vector<std::string>& lines) {
    if (lines.empty() || !result.is_object()) return result;
    result["task_lessons"] = {{"note", TaskLessons::kNote}, {"lessons", lines}};
    return result;
}

}  // namespace gaia
