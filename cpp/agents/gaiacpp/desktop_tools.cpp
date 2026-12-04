// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "desktop_tools.h"

#include <cstdio>
#include <filesystem>
#include <fstream>
#include <sstream>

#include "../../src/shell_quote.h"
#include "gaia/process.h"

#ifndef _WIN32
#include <unistd.h>
#endif

namespace gaia {

namespace fs = std::filesystem;

namespace {

using detail::shellQuote;

constexpr std::size_t kMaxClipboardBytes = 1024 * 1024;

json failed(const std::string& why) { return {{"status", "error"}, {"error", why}}; }

// Characters, not bytes: the count the Python tools report.
std::size_t chars(const std::string& s) {
    std::size_t n = 0;
    for (const unsigned char c : s) n += (c & 0xC0) != 0x80;
    return n;
}

#ifndef _WIN32
bool onPath(const std::string& program) {
    std::istringstream dirs(getEnvVar("PATH"));
    for (std::string dir; std::getline(dirs, dir, ':');) {
        if (dir.empty() || dir[0] != '/') continue;
        const std::string candidate = dir + "/" + program;
        if (::access(candidate.c_str(), X_OK) == 0) return true;
    }
    return false;
}

json ranBadly(const std::string& program, const ProcessResult& ran) {
    std::string said = ran.stderr_output.empty() ? ran.stdout_output : ran.stderr_output;
    if (said.size() > 300) said.resize(300);
    json out = failed(program + (ran.timedOut ? " did not finish in time" : " exited with " + std::to_string(ran.exitCode)) +
                      (said.empty() ? "." : ": " + said));
    out["return_code"] = ran.exitCode;
    return out;
}

#ifdef __APPLE__
const char* const kPaste = "pbpaste";
std::string copyCommand() { return "pbcopy"; }
const char* const kClipboardMissing = "";
#else
std::string pasteCommand() {
    if (onPath("wl-paste")) return "wl-paste --no-newline";
    if (onPath("xclip")) return "xclip -selection clipboard -o";
    if (onPath("xsel")) return "xsel --clipboard --output";
    return "";
}
std::string copyCommand() {
    if (onPath("wl-copy")) return "wl-copy";
    if (onPath("xclip")) return "xclip -selection clipboard";
    if (onPath("xsel")) return "xsel --clipboard --input";
    return "";
}
const char* const kClipboardMissing =
    "No clipboard program was found. Install wl-clipboard (Wayland), or xclip or xsel (X11), then try again.";
#endif

json readClipboard(const json&) {
#ifdef __APPLE__
    const std::string command = kPaste;
#else
    const std::string command = pasteCommand();
    if (command.empty()) return failed(kClipboardMissing);
#endif
    const ProcessResult ran = ProcessRunner::run(command, 10000, "", {}, kMaxClipboardBytes);
    if (ran.exitCode != 0) return ranBadly(command.substr(0, command.find(' ')), ran);
    json out = {{"status", "success"}, {"content", ran.stdout_output}, {"length", chars(ran.stdout_output)}};
    if (ran.stdout_output.size() >= kMaxClipboardBytes) {
        out["truncated"] = true;
        out["note"] = "The clipboard holds more than 1 MB of text; only the first 1 MB is here.";
    }
    return out;
}

json writeClipboard(const json& args) {
    if (!args.contains("text") || !args["text"].is_string()) {
        return failed("write_clipboard needs text: the text to put on the clipboard.");
    }
    const std::string text = args["text"].get<std::string>();
    const std::string command = copyCommand();
    if (command.empty()) return failed(kClipboardMissing);
    // The text reaches the program on its input, from a file only this user can read.
    std::error_code ec;
    const fs::path temp = fs::temp_directory_path(ec);
    if (ec) return failed("No temporary folder is available for the clipboard text (" + ec.message() + ").");
    std::string pattern = (temp / "gaiacpp-clip-XXXXXX").string();
    const int fd = ::mkstemp(pattern.data());
    if (fd < 0) return failed("Could not make a temporary file for the clipboard text in " + pattern + ".");
    ::close(fd);
    // Removed however this ends, a thrown error included.
    struct Removed {
        std::string path;
        ~Removed() {
            std::error_code gone;
            fs::remove(path, gone);
        }
    } removed{pattern};
    {
        std::ofstream out(pattern, std::ios::binary | std::ios::trunc);
        out << text;
        out.close();
        if (!out) return failed("Could not write the clipboard text to " + pattern + ".");
    }
    const ProcessResult ran = ProcessRunner::run(command + " < " + shellQuote(pattern), 10000);
    if (ran.exitCode != 0) return ranBadly(command.substr(0, command.find(' ')), ran);
    return {{"status", "success"}, {"message", "Copied " + std::to_string(chars(text)) + " characters to clipboard"}};
}

json notifyDesktop(const json& args) {
    for (const char* key : {"title", "message"}) {
        if (!args.contains(key) || !args[key].is_string()) {
            return failed(std::string("notify_desktop needs ") + key + " as text.");
        }
    }
    const std::string title = args["title"].get<std::string>();
    const std::string message = args["message"].get<std::string>();
    int timeout = 5;
    if (args.contains("timeout") && args["timeout"].is_number_integer()) {
        timeout = std::max(1, std::min(args["timeout"].get<int>(), 3600));
    }
#ifdef __APPLE__
    (void)timeout;  // macOS decides how long a notification stays
    // The title and message are arguments to the script, never part of its text.
    const std::string command =
        "osascript -e 'on run argv' -e 'display notification (item 2 of argv) with title (item 1 of argv)' "
        "-e 'end run' -- " + shellQuote(title) + " " + shellQuote(message);
    const char* program = "osascript";
#else
    if (!onPath("notify-send")) {
        return failed("notify-send was not found. Install libnotify (the notify-send program), then try again.");
    }
    const std::string command = "notify-send -t " + std::to_string(timeout * 1000) + " -- " + shellQuote(title) + " " +
                                shellQuote(message);
    const char* program = "notify-send";
#endif
    const ProcessResult ran = ProcessRunner::run(command, 10000);
    if (ran.exitCode != 0) return ranBadly(program, ran);
    return {{"status", "success"}, {"message", "Notification sent: " + title}};
}

json listWindows(const json&) {
    json windows = json::array();
#ifdef __APPLE__
    const ProcessResult ran = ProcessRunner::run(
        "osascript -e 'tell application \"System Events\" to get name of every process whose background only is false'",
        10000);
    if (ran.exitCode != 0) {
        json out = ranBadly("osascript", ran);
        out["hint"] = "macOS may have blocked this: allow gaiacpp's terminal or the GAIA app under Privacy & "
                      "Security > Automation > System Events.";
        return out;
    }
    std::istringstream names(ran.stdout_output);
    for (std::string name; std::getline(names, name, ',');) {
        const std::size_t a = name.find_first_not_of(" \t\r\n");
        if (a == std::string::npos) continue;
        name = name.substr(a, name.find_last_not_of(" \t\r\n") - a + 1);
        windows.push_back({{"title", name}, {"process", name}});
    }
    return {{"status", "success"}, {"windows", windows}, {"count", windows.size()},
            {"note", "macOS: visible apps from System Events (Mission Control equivalent)"}};
#else
    if (!onPath("wmctrl")) return failed("Window listing needs wmctrl, which was not found. Install wmctrl, then try again.");
    const ProcessResult ran = ProcessRunner::run("wmctrl -l", 5000);
    if (ran.exitCode != 0) return ranBadly("wmctrl", ran);
    std::istringstream lines(ran.stdout_output);
    for (std::string line; std::getline(lines, line);) {
        // <id> <desktop> <host> <title>
        std::istringstream fields(line);
        std::string id, desktop, host, title;
        if (!(fields >> id >> desktop >> host)) continue;
        std::getline(fields, title);
        const std::size_t a = title.find_first_not_of(' ');
        windows.push_back({{"title", a == std::string::npos ? "" : title.substr(a)}, {"id", id}});
    }
    return {{"status", "success"}, {"windows", windows}, {"count", windows.size()}};
#endif
}
#endif  // !_WIN32

}  // namespace

std::vector<ToolInfo> desktopTools() {
    std::vector<ToolInfo> tools;
#ifndef _WIN32
    ToolInfo read;
    read.name = "read_clipboard";
    read.description = "Read the current text content of the system clipboard.";
    read.policy = ToolPolicy::CONFIRM;  // what was last copied may be a password
    read.callback = readClipboard;
    tools.push_back(std::move(read));

    ToolInfo write;
    write.name = "write_clipboard";
    write.description = "Write text to the system clipboard.";
    write.parameters = {{"text", ToolParamType::STRING, true, "Text content to copy to clipboard"}};
    write.policy = ToolPolicy::CONFIRM;
    write.callback = writeClipboard;
    tools.push_back(std::move(write));

    ToolInfo notify;
    notify.name = "notify_desktop";
    notify.description = "Send a desktop notification to the user.";
    notify.parameters = {{"title", ToolParamType::STRING, true, "Notification title"},
                         {"message", ToolParamType::STRING, true, "Notification body text"},
                         {"timeout", ToolParamType::INTEGER, false,
                          "How long to show the notification in seconds (default: 5)"}};
    notify.policy = ToolPolicy::CONFIRM;  // as on the Python agent: its text appears as the system's own
    notify.callback = notifyDesktop;
    tools.push_back(std::move(notify));

    ToolInfo windows;
    windows.name = "list_windows";
    windows.description = "List the open windows or apps on the desktop with their titles.";
    windows.policy = ToolPolicy::ALLOW;
    windows.callback = listWindows;
    tools.push_back(std::move(windows));
#endif
    return tools;
}

} // namespace gaia
