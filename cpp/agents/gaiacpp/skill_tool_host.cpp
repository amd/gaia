// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "skill_tool_host.h"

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
                         const std::vector<std::string>& allowDirs, bool privateChat) {
    json args = {"skill", "tool-host", "--skill-dir", skillDir};
    if (privateChat) args.push_back("--private");
    for (const auto& dir : allowDirs) {
        args.push_back("--allow-dir");
        args.push_back(dir);
    }
    return {{"type", "stdio"}, {"command", command}, {"args", args}, {"timeout", kSkillToolCallSeconds}};
}

std::string skillToolHostServer(const std::string& skill) { return "skill-" + skill; }

std::string skillToolHostToolName(const std::string& skill, const std::string& tool) {
    return "mcp_" + skillToolHostServer(skill) + "_" + tool;
}

std::string skillToolHostLabel(const std::string& registeredName) {
    const std::string prefix = "mcp_skill-";
    // A skill's name has no underscore, so the first one ends it.
    const std::size_t cut = registeredName.find('_', prefix.size());
    if (registeredName.rfind(prefix, 0) != 0 || cut == std::string::npos || cut + 1 >= registeredName.size()) return "";
    return "Run " + registeredName.substr(cut + 1) + " from the " +
           registeredName.substr(prefix.size(), cut - prefix.size()) + " skill";
}

} // namespace gaia
