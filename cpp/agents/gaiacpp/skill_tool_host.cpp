// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "skill_tool_host.h"

#include <algorithm>
#include <filesystem>
#include <mutex>
#include <sstream>

#include "gaia/mcp_client.h"
#include "gaia/process.h"

#ifndef _WIN32
#include <unistd.h>
#endif

namespace gaia {

namespace fs = std::filesystem;

namespace {

#ifdef _WIN32
constexpr bool kWindows = true;
constexpr char kPathSeparator = ';';
const char* const kNames[] = {"gaia.exe", "gaia.cmd"};
#else
constexpr bool kWindows = false;
constexpr char kPathSeparator = ':';
const char* const kNames[] = {"gaia"};
#endif

bool runnable(const fs::path& file) {
    std::error_code ec;
    if (!fs::is_regular_file(file, ec)) return false;
#ifdef _WIN32
    return true;
#else
    return ::access(file.c_str(), X_OK) == 0;
#endif
}

std::string onPath() {
    std::istringstream dirs(getEnvVar("PATH"));
    std::string dir;
    while (std::getline(dirs, dir, kPathSeparator)) {
        if (dir.empty()) continue;  // the current folder: never run a `gaia` found there
        for (const char* name : kNames) {
            const fs::path candidate = fs::u8path(dir) / name;
            if (candidate.is_absolute() && runnable(candidate)) return candidate.u8string();
        }
    }
    return "";
}

struct Resolved {
    std::string command;
    std::string problem;
};

Resolved resolve() {
    const std::string named = getEnvVar("GAIA_SKILL_HOST");
    if (named == "0" || named == "off" || named == "false") {
        return {"", "running a skill's Python tools is turned off (GAIA_SKILL_HOST=" + named + ")."};
    }
    const std::string command = named.empty() ? onPath() : named;
    if (command.empty()) {
        return {"", "no `gaia` command was found on PATH to run them. Install GAIA's command line, or set "
                    "GAIA_SKILL_HOST to it."};
    }
    const std::string probe = StdioTransport::quoteArgument(command, kWindows) + " skill tool-host --probe";
    try {
        const ProcessResult ran = ProcessRunner::run(probe, 60000);
        if (ran.exitCode == 0 && isSkillToolHostProbe(ran.stdout_output)) return {command, ""};
        std::string said = ran.stderr_output.empty() ? ran.stdout_output : ran.stderr_output;
        if (said.size() > 300) said = said.substr(said.size() - 300);
        return {"", command + " cannot run them: `skill tool-host --probe` " +
                    (ran.timedOut ? "did not answer in 60 seconds" : "exited with " + std::to_string(ran.exitCode)) +
                    (said.empty() ? "" : " (" + said + ")") +
                    ". It may be a GAIA from before this command existed: update it, or set GAIA_SKILL_HOST to a newer one."};
    } catch (const std::exception& e) {
        return {"", command + " could not be started to run them (" + e.what() + "). Set GAIA_SKILL_HOST to a working "
                    "`gaia` command."};
    }
}

const Resolved& resolved() {
    static std::once_flag once;
    static Resolved result;
    std::call_once(once, [] { result = resolve(); });
    return result;
}

}  // namespace

bool isSkillToolHostProbe(const std::string& output) {
    return output.find("gaia-skill-tool-host") != std::string::npos;
}

std::string skillToolHostCommand() { return resolved().command; }

std::string skillToolHostProblem() { return resolved().problem; }

json skillToolHostConfig(const std::string& command, const std::string& skillDir,
                         const std::vector<std::string>& allowDirs, bool privateChat, bool webOff,
                         const std::string& model) {
    json args = {"skill", "tool-host", "--skill-dir", skillDir};
    if (privateChat) args.push_back("--private");
    if (webOff) args.push_back("--offline");
    if (!model.empty()) {
        args.push_back("--model");
        args.push_back(model);
    }
    for (const auto& dir : allowDirs) {
        args.push_back("--allow-dir");
        args.push_back(dir);
    }
    return {{"type", "stdio"}, {"command", command}, {"args", args}, {kHostTimeoutKey, kSkillToolCallSeconds}};
}

std::string skillToolHostServer(const std::string& skill) { return "skill-" + skill; }

std::string skillToolHostToolName(const std::string& skill, const std::string& tool) {
    return "mcp_" + skillToolHostServer(skill) + "_" + tool;
}

std::map<std::string, std::vector<std::string>> parseToolSets(const std::string& output) {
    std::map<std::string, std::vector<std::string>> sets;
    const std::size_t open = output.find('{');
    if (open == std::string::npos) return sets;
    const json listed = json::parse(output.substr(open), nullptr, false);
    if (!listed.is_object()) return sets;
    for (const auto& [name, tools] : listed.items()) {
        // A name that would not make a valid server or tool name is not offered.
        if (name.empty() || name.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789_") != std::string::npos) continue;
        if (!tools.is_array()) continue;
        std::vector<std::string> names;
        for (const auto& tool : tools) {
            if (!tool.is_string()) continue;
            const std::string t = tool.get<std::string>();
            if (t.empty() || t.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789_") != std::string::npos) continue;
            if (toolSetToolName(name, t).size() <= 64) names.push_back(t);
        }
        if (!names.empty()) sets[name] = std::move(names);
    }
    return sets;
}

const std::map<std::string, std::vector<std::string>>& skillToolHostSets() {
    static std::once_flag once;
    static std::map<std::string, std::vector<std::string>> sets;
    std::call_once(once, [] {
        const std::string command = skillToolHostCommand();
        if (command.empty()) return;
        try {
            const ProcessResult ran = ProcessRunner::run(
                StdioTransport::quoteArgument(command, kWindows) + " skill tool-host --list-tool-sets", 60000);
            if (ran.exitCode == 0) sets = parseToolSets(ran.stdout_output);
        } catch (const std::exception&) {
            // No listing: no tool set is offered, and the skills that need one say which tool is missing.
        }
    });
    return sets;
}

json toolSetHostConfig(const std::string& command, const std::string& set,
                       const std::vector<std::string>& allowDirs, bool privateChat, bool webOff,
                       const std::string& model) {
    json args = {"skill", "tool-host", "--tool-set", set};
    if (privateChat) args.push_back("--private");
    if (webOff) args.push_back("--offline");
    // A tool that asks a model itself (rewording a document to read aloud) uses the chat's own.
    if (!model.empty()) {
        args.push_back("--model");
        args.push_back(model);
    }
    for (const auto& dir : allowDirs) {
        args.push_back("--allow-dir");
        args.push_back(dir);
    }
    // Transcribing or analysing a long recording may take two hours on the Python agent too.
    // A sign-in waits up to five minutes for the user, as on the Python agent.
    const int timeout = set == "audio" ? 7230 : set == "dictation" ? 3630 : set == "browser_use" ? 390 : kSkillToolCallSeconds;
    return {{"type", "stdio"}, {"command", command}, {"args", args}, {kHostTimeoutKey, timeout}};
}

std::string speechUnprovenReason(const std::string& platform) {
#if defined(_WIN32)
    const std::string here = "win32";
#elif defined(__APPLE__)
    const std::string here = "darwin";
#else
    const std::string here = "linux";
#endif
    const std::string p = platform.empty() ? here : platform;
    if (p == "win32" || p == "linux") return "";
    const std::string name = p == "darwin" ? "macOS" : p;
    return "Reading aloud and dictation aren't offered on " + name +
           " yet, because GAIA hasn't verified its local voice there. They work on Windows and Linux; follow "
           "https://github.com/amd/gaia/issues/8831 for " + name + ".";
}

std::string noSpeechPrompt(const std::string& platform) {
    const std::string reason = speechUnprovenReason(platform);
    if (reason.empty()) return "";
    return "\n\n**NO SPEECH OUTPUT ON THIS PC:** " + reason +
           " Asked to read aloud, dictate, or turn text into spoken audio (MP3/WAV) → reply with that and stop. "
           "Never make speech another way: no shell commands (`say`, ffmpeg), scripts, other tools, installs or "
           "downloads.";
}

std::string toolSetOutputFolder(const std::string& set) {
    if (set == "audio") return "transcripts";
    if (set == "sd") return "cache/sd/images";
    if (set == "audio_generation") return "cache/audio/generations";
    if (set == "dictation") return "cache/audio/generations";
    return "";
}

bool toolSetGoesOnline(const std::string& set) { return set == "browser" || set == "browser_use" || set == "email"; }

bool toolSetWithheldWhenCompact(const std::string& set) { return set == "email" || set == "sd"; }

std::string toolSetServer(const std::string& set) { return "gaia-" + set; }

std::string toolSetToolName(const std::string& set, const std::string& tool) {
    return "mcp_" + toolSetServer(set) + "_" + tool;
}

json hostedToolResult(const json& result) {
    if (!result.is_object()) return result;
    const bool failed = result.contains("isError") && result["isError"].is_boolean() && result["isError"].get<bool>();
    if (!failed && result.contains("structuredContent") && result["structuredContent"].is_object()) {
        return result["structuredContent"];
    }
    const auto content = result.find("content");
    if (content == result.end() || !content->is_array() || content->size() != 1) return result;
    const json& only = (*content)[0];
    if (!only.is_object() || !only.contains("text") || !only["text"].is_string()) return result;
    const std::string text = only["text"].get<std::string>();
    const json parsed = json::parse(text, nullptr, false);
    if (parsed.is_object()) {
        // A refusal the tool wrote as an object keeps its fields; one the host wrote is plain text.
        if (failed && !parsed.contains("error") && !parsed.contains("status")) return {{"status", "error"}, {"error", text}};
        return parsed;
    }
    if (failed) return {{"status", "error"}, {"error", text}};
    return {{"status", "success"}, {"result", parsed.is_discarded() ? json(text) : parsed}};
}

std::string toolSetToolOf(const std::map<std::string, std::vector<std::string>>& sets,
                          const std::string& registeredName) {
    for (const auto& [set, tools] : sets) {
        const std::string prefix = "mcp_" + toolSetServer(set) + "_";
        if (registeredName.rfind(prefix, 0) != 0) continue;
        const std::string tool = registeredName.substr(prefix.size());
        if (std::find(tools.begin(), tools.end(), tool) != tools.end()) return tool;
    }
    return "";
}

std::string skillToolHostLabel(const std::string& registeredName) {
    const std::string prefix = "mcp_skill-";
    // A skill's name has no underscore, so the first one ends it.
    const std::size_t cut = registeredName.find('_', prefix.size());
    if (registeredName.rfind(prefix, 0) != 0 || cut == std::string::npos || cut + 1 >= registeredName.size()) {
        // One of GAIA's own served tools is called by its own name.
        const std::string served = toolSetToolOf(skillToolHostSets(), registeredName);
        return served.empty() ? "" : "Use " + served;
    }
    return "Run " + registeredName.substr(cut + 1) + " from the " +
           registeredName.substr(prefix.size(), cut - prefix.size()) + " skill";
}

} // namespace gaia
