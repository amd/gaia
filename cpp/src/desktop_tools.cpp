// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/desktop_tools.h"

#include <algorithm>
#include <map>
#include <sstream>
#include <stdexcept>
#include <utility>

#include "gaia/process.h"
#include "text_util.h"

#ifdef _WIN32
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include "win_utf8.h"
#endif

namespace gaia {

namespace {

// The text travels in the child's environment, never in its command line, so nothing in a
// title or message is read as shell or script syntax.
constexpr const char* kTitleVar = "NOTIFY_DESKTOP_TITLE";
constexpr const char* kMessageVar = "NOTIFY_DESKTOP_MESSAGE";

std::string firstLine(const std::string& text) {
    const std::string trimmed = detail::trim(text);
    return trimmed.substr(0, trimmed.find('\n'));
}

void runNotifier(const std::string& command, const std::map<std::string, std::string>& env, int timeoutMs,
                 const std::string& program) {
    const ProcessResult r = ProcessRunner::run(command, timeoutMs, "", env, 4096);
    if (r.timedOut) throw std::runtime_error("The notification did not finish in time, so it may not have shown.");
    if (r.exitCode != 0) {
        const std::string why = firstLine(r.stderr_output);
        throw std::runtime_error(program + " could not show the notification" +
                                 (why.empty() ? " (exit code " + std::to_string(r.exitCode) + ")." : ": " + why));
    }
}

#ifdef _WIN32

void systemNotify(const std::string& title, const std::string& message, int seconds) {
    // A tray balloon that goes away by itself; the script waits out the time so it is not cut off.
    static const char* const kScript =
        "$ErrorActionPreference='Stop'; Add-Type -AssemblyName System.Windows.Forms; "
        "Add-Type -AssemblyName System.Drawing; $n=New-Object System.Windows.Forms.NotifyIcon; "
        "$n.Icon=[System.Drawing.SystemIcons]::Information; $n.Visible=$true; "
        "$n.ShowBalloonTip([int]$env:NOTIFY_DESKTOP_SECONDS*1000,[string]$env:NOTIFY_DESKTOP_TITLE,"
        "[string]$env:NOTIFY_DESKTOP_MESSAGE,[System.Windows.Forms.ToolTipIcon]::Info); "
        "Start-Sleep -Seconds ([int]$env:NOTIFY_DESKTOP_SECONDS); $n.Dispose()";
    runNotifier("powershell -NoProfile -NonInteractive -WindowStyle Hidden -Command \"iex $env:NOTIFY_DESKTOP_SCRIPT\"",
                {{kTitleVar, title},
                 {kMessageVar, message},
                 {"NOTIFY_DESKTOP_SECONDS", std::to_string(seconds)},
                 {"NOTIFY_DESKTOP_SCRIPT", kScript}},
                (seconds + 20) * 1000, "PowerShell");
}

std::string processName(DWORD pid) {
    HANDLE process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid);
    if (!process) return "";
    wchar_t path[MAX_PATH * 4];
    DWORD size = static_cast<DWORD>(sizeof(path) / sizeof(path[0]));
    std::string name;
    if (QueryFullProcessImageNameW(process, 0, path, &size)) {
        const std::wstring full(path, size);
        const size_t slash = full.find_last_of(L"\\/");
        name = detail::narrow(slash == std::wstring::npos ? full : full.substr(slash + 1));
    }
    CloseHandle(process);
    return name;
}

BOOL CALLBACK collectWindow(HWND hwnd, LPARAM param) {
    auto* out = reinterpret_cast<std::vector<DesktopWindow>*>(param);
    if (!IsWindowVisible(hwnd)) return TRUE;
    const int length = GetWindowTextLengthW(hwnd);
    if (length <= 0) return TRUE;
    std::wstring title(static_cast<size_t>(length) + 1, L'\0');
    const int got = GetWindowTextW(hwnd, &title[0], length + 1);
    if (got <= 0) return TRUE;
    title.resize(static_cast<size_t>(got));
    DWORD pid = 0;
    GetWindowThreadProcessId(hwnd, &pid);
    out->push_back({detail::narrow(title), processName(pid), static_cast<long>(pid)});
    return TRUE;
}

std::vector<DesktopWindow> systemWindows() {
    std::vector<DesktopWindow> out;
    if (!EnumWindows(collectWindow, reinterpret_cast<LPARAM>(&out))) {
        throw std::runtime_error("Windows would not list the open windows.");
    }
    return out;
}

#else

bool installed(const std::string& program) {
    return ProcessRunner::run("command -v " + program, 5000).exitCode == 0;
}

void systemNotify(const std::string& title, const std::string& message, int seconds) {
    const std::map<std::string, std::string> env = {{kTitleVar, title}, {kMessageVar, message}};
#ifdef __APPLE__
    (void)seconds;  // macOS decides how long a notification stays
    runNotifier("osascript -e 'display notification (system attribute \"NOTIFY_DESKTOP_MESSAGE\") with title "
                "(system attribute \"NOTIFY_DESKTOP_TITLE\")'",
                env, 15000, "osascript");
#else
    if (!installed("notify-send")) {
        throw std::runtime_error("This PC has no notify-send program (the libnotify tools), so GAIA can't show a "
                                 "desktop notification.");
    }
    runNotifier("notify-send -t " + std::to_string(seconds * 1000) +
                    " -- \"$NOTIFY_DESKTOP_TITLE\" \"$NOTIFY_DESKTOP_MESSAGE\"",
                env, 15000, "notify-send");
#endif
}

std::vector<DesktopWindow> systemWindows() {
    std::vector<DesktopWindow> out;
#ifdef __APPLE__
    // Program names only: reading window titles needs the Accessibility permission.
    const ProcessResult r = ProcessRunner::run(
        "osascript -e 'tell application \"System Events\" to get name of (processes where background only is "
        "false)'",
        15000);
    if (r.exitCode != 0) {
        throw std::runtime_error("macOS would not list the open apps: " + firstLine(r.stderr_output));
    }
    std::istringstream names(r.stdout_output);
    std::string name;
    while (std::getline(names, name, ',')) {
        name = detail::trim(name);
        if (!name.empty()) out.push_back({name, name, 0});
    }
#else
    if (!installed("wmctrl")) {
        throw std::runtime_error("This PC has no wmctrl program, so GAIA can't list the open windows.");
    }
    const ProcessResult r = ProcessRunner::run("wmctrl -l -p", 15000);
    if (r.exitCode != 0) {
        throw std::runtime_error("wmctrl could not list the open windows: " + firstLine(r.stderr_output));
    }
    // Each line: window id, desktop, pid, host, title.
    std::istringstream lines(r.stdout_output);
    std::string line;
    while (std::getline(lines, line)) {
        std::istringstream fields(line);
        std::string id, desktop, host;
        long pid = 0;
        if (!(fields >> id >> desktop >> pid >> host)) continue;
        std::string title;
        std::getline(fields, title);
        title = detail::trim(title);
        if (!title.empty()) out.push_back({title, "", pid});
    }
#endif
    return out;
}

#endif

}  // namespace

DesktopBackend systemDesktop() { return {systemNotify, systemWindows}; }

void registerDesktopTools(ToolRegistry& registry, DesktopBackend backend) {
    ToolInfo notify;
    notify.name = "notify_desktop";
    notify.description = "Show the user a desktop notification. Use it when they ask to be notified or reminded on "
                         "screen, not to deliver an answer.";
    notify.parameters = {{"title", ToolParamType::STRING, true, "Notification title."},
                         {"message", ToolParamType::STRING, true, "Notification body text."},
                         {"timeout", ToolParamType::INTEGER, false, "Seconds to show it (default 5, at most 30)."}};
    notify.policy = ToolPolicy::CONFIRM;
    notify.onDemand = true;
    notify.callback = [backend](const json& args) -> json {
        const auto text = [&args](const char* key) {
            const auto it = args.find(key);
            return it != args.end() && it->is_string() ? detail::trim(it->get<std::string>()) : std::string();
        };
        const std::string title = text("title");
        const std::string message = text("message");
        if (title.empty() || message.empty()) {
            return {{"status", "error"}, {"error", "notify_desktop needs a title and a message; nothing was shown."}};
        }
        if (title.size() > kNotifyTitleMaxBytes || message.size() > kNotifyMessageMaxBytes) {
            return {{"status", "error"},
                    {"error", "That is too long for a notification (title at most " +
                                  std::to_string(kNotifyTitleMaxBytes) + " bytes, message at most " +
                                  std::to_string(kNotifyMessageMaxBytes) + "). Nothing was shown. Shorten it."}};
        }
        int seconds = kNotifyDefaultSeconds;
        const auto given = args.find("timeout");
        if (given != args.end() && given->is_number()) seconds = static_cast<int>(given->get<double>());
        seconds = std::clamp(seconds, 1, kNotifyMaxSeconds);
        try {
            backend.notify(title, message, seconds);
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", e.what()}};
        }
        return {{"status", "success"}, {"message", "Notification shown: " + title}, {"seconds", seconds}};
    };
    registry.registerTool(std::move(notify));

    ToolInfo windows;
    windows.name = "list_windows";
    windows.description = "List the windows open on the user's desktop: title, program and process id.";
    windows.policy = ToolPolicy::CONFIRM;
    windows.onDemand = true;
    windows.callback = [backend](const json&) -> json {
        std::vector<DesktopWindow> found;
        try {
            found = backend.windows();
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", e.what()}};
        }
        json rows = json::array();
        for (const auto& w : found) {
            if (rows.size() >= kListWindowsMax) break;
            json row = {{"title", w.title}};
            if (!w.process.empty()) row["process"] = w.process;
            if (w.pid > 0) row["pid"] = w.pid;
            rows.push_back(std::move(row));
        }
        json out = {{"status", "success"}, {"count", found.size()}, {"windows", rows}};
        if (found.size() > rows.size()) {
            out["truncated"] = true;
            out["message"] = "Only the first " + std::to_string(rows.size()) + " of " + std::to_string(found.size()) +
                             " windows are listed.";
        }
        return out;
    };
    registry.registerTool(std::move(windows));
}

}  // namespace gaia
