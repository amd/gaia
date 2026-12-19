// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "computer_use.h"

#include <algorithm>
#include <filesystem>
#include <iterator>

#include <gaia/process.h>
#include <gaia/utf8.h>
#include <gaia/visible_text.h>

#include "path_utils.h"

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#elif defined(__APPLE__)
#include <mach-o/dyld.h>
#include <climits>
#else
#include <unistd.h>
#include <climits>
#endif

namespace gaia {

namespace fs = std::filesystem;

namespace {

std::string ownFolder() {
#ifdef _WIN32
    std::wstring buf(32768, L'\0');
    const DWORD n = GetModuleFileNameW(nullptr, buf.data(), static_cast<DWORD>(buf.size()));
    if (n == 0 || n >= buf.size()) return "";
    return fs::path(buf.substr(0, n)).parent_path().u8string();
#elif defined(__APPLE__)
    char buf[PATH_MAX];
    uint32_t size = sizeof(buf);
    if (_NSGetExecutablePath(buf, &size) != 0) return "";
    return fs::path(buf).parent_path().u8string();
#else
    std::error_code ec;
    const fs::path exe = fs::read_symlink("/proc/self/exe", ec);
    return ec ? "" : exe.parent_path().u8string();
#endif
}

}  // namespace

ComputerUseHost realComputerUseHost() {
    ComputerUseHost host;
    host.env = [](const char* name) { return paths::envValue(name); };
    host.ownFolder = ownFolder;
    host.isFile = [](const std::string& path) {
        std::error_code ec;
        return fs::is_regular_file(fs::u8path(path), ec);
    };
#ifdef _WIN32
    host.onPath = [](const std::string& program) { return findProgramOnPath(program); };
    host.windows = true;
#else
    // The shell that starts the server looks the name up itself.
    host.onPath = [](const std::string& program) { return program; };
#endif
    return host;
}

std::string computerUseCli(const ComputerUseHost& host) {
    if (const std::string named = host.env(kComputerUseCliEnv); !named.empty()) return named;
    const std::string folder = host.ownFolder();
    if (!folder.empty()) {
        const std::string beside = (fs::u8path(folder) / (host.windows ? "gaia.exe" : "gaia")).u8string();
        if (host.isFile(beside)) return beside;
    }
    return host.onPath("gaia");
}

json computerUseServerConfig(const std::string& cli, bool windows) {
    // Windows reads the program up to the first space unless it is quoted.
    const bool quote = windows && cli.find(' ') != std::string::npos && cli.front() != '"';
    return json{{"command", quote ? "\"" + cli + "\"" : cli},
                {"args", {"mcp", "computer"}},
                // GAIA's own server is not something the model started: it carries no agent mark.
                {"env", {{"GAIA_COMPUTER_MCP", "1"}, {kAgentShellEnv, ""}}},
                {"alwaysAllow", {"pc_save", "request_app_access"}}};
}

bool isComputerUseToolName(const std::string& pattern) {
    // gaia.computer.names.TOOL_NAMES and the one request tool the server offers.
    static const char* const kTools[] = {"pc_find", "pc_get",  "pc_set",  "pc_act",  "pc_wait",
                                         "pc_save", "pc_restore", "pc_look", "pc_batch", "request_app_access"};
    const std::string prefix = std::string("mcp_") + kComputerUseServer + "_";
    if (pattern.compare(0, prefix.size(), prefix) != 0) return false;
    const std::string name = pattern.substr(prefix.size());
    return name == "*" || std::any_of(std::begin(kTools), std::end(kTools), [&](const char* t) { return name == t; });
}

bool isComputerUseReadTool(const std::string& name) {
    // gaia.computer.names.READ_ONLY_TOOLS: these never change the PC.
    static const char* const kReadTools[] = {"pc_find", "pc_get", "pc_wait", "pc_look", "pc_save"};
    const std::string prefix = std::string("mcp_") + kComputerUseServer + "_";
    if (name.compare(0, prefix.size(), prefix) != 0) return false;
    const std::string verb = name.substr(prefix.size());
    return std::any_of(std::begin(kReadTools), std::end(kReadTools), [&](const char* t) { return verb == t; });
}

bool computerUseIsOff(const std::string& why) { return why.find("computer use is off") != std::string::npos; }

std::string computerUseNotice(const std::string& why) {
    if (computerUseIsOff(why)) {
        return "Computer use is off on this PC, so GAIA has no tools to change its settings, windows or apps. "
               "When the user asks to change a setting, window or app on this PC, say that computer use is off. "
               "Only the user can turn it on: in GAIA's Settings under Computer use, or `/computer-use` in the "
               "terminal app. With no GAIA app, they run `gaia computer-use enable` in a terminal.";
    }
    return "Computer use could not start, so its tools are missing this session: " +
           visible(utf8Clip(why, 300), Shown::Line);
}

const char* computerUseNeedsLargerModel() {
    return "Computer use needs a larger model than the one this chat is using, so GAIA has no tools to change "
           "this PC's settings, windows or apps. When the user asks for that, say so. Switching to a larger "
           "model brings the tools back.";
}

const char* computerUseStatusDescription() {
    return "Call this first when the user asks to change something on this PC: a Windows setting (dark mode, "
           "night light, notifications, time zone), the wallpaper, sound or volume, the display, a window, an "
           "app or a device. Computer use does that, and it is not available in this chat; this says why and "
           "how the user turns it on. It changes nothing. GAIA's own theme and settings are not this PC's.";
}

const char* computerUsePrompt() {
    return "\n\n## Computer use\n"
           "The mcp_gaia-computer_ tools change this PC: settings, windows, apps, devices, media. Prefer a "
           "connector or skill that fits, and the web tools for web pages. Call pc_find first; never guess an "
           "address. Two or more changes: one pc_batch. A change is done only when its result says confirmed. "
           "App not granted: call request_app_access. Never change PC settings through the shell: pc_restore "
           "cannot undo that. If these tools cannot do it, say so. Only the user turns computer use on or up: "
           "in GAIA's Settings under Computer use, or `/computer-use` in the terminal app.";
}

}  // namespace gaia
