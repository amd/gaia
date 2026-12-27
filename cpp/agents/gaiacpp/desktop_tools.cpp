// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "desktop_tools.h"

#include <algorithm>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <sstream>
#include <stdexcept>

#ifdef _WIN32
#include "../../src/win_utf8.h"
#include <wtsapi32.h>
#else
#include <gaia/process.h>
#endif

namespace gaia {
namespace {

constexpr size_t kLimit = 65536;

void checkText(const std::string& text) {
    if (text.size() > kLimit) throw std::runtime_error("Clipboard text exceeds 64 KiB.");
    if (text.find('\0') != std::string::npos) throw std::runtime_error("Expected plain text without NUL bytes.");
    (void)json(text).dump();  // Reject malformed UTF-8 before touching the desktop.
}

#ifdef _WIN32
class Clipboard {
    // EmptyClipboard requires an owner window for the subsequent SetClipboardData.
    HWND owner = CreateWindowExW(0, L"STATIC", L"", 0, 0, 0, 0, 0, HWND_MESSAGE, nullptr, nullptr, nullptr);
public:
    Clipboard() {
        if (!owner || !OpenClipboard(owner)) {
            if (owner) DestroyWindow(owner);
            throw std::runtime_error("Can't open the clipboard. It may be busy.");
        }
    }
    ~Clipboard() {
        CloseClipboard();
        DestroyWindow(owner);
    }
    Clipboard(const Clipboard&) = delete;
    Clipboard& operator=(const Clipboard&) = delete;
};

std::string readText() {
    Clipboard clipboard;
    HANDLE data = GetClipboardData(CF_UNICODETEXT);
    if (!data) throw std::runtime_error("No readable text on the clipboard.");
    size_t n = std::min(GlobalSize(data) / sizeof(wchar_t), kLimit + 1);
    auto* text = static_cast<const wchar_t*>(GlobalLock(data));
    if (!text) throw std::runtime_error("Can't read clipboard memory.");
    struct Unlock {
        HANDLE data;
        ~Unlock() { GlobalUnlock(data); }
    } unlock{data};
    const auto end = std::find(text, text + n, L'\0');
    if (end == text + n) throw std::runtime_error("Clipboard text is too long or incomplete.");
    return detail::narrow(text, end - text);
}

void writeText(const std::string& text) {
    const auto wide = detail::widen(text);
    const size_t bytes = (wide.size() + 1) * sizeof(wchar_t);
    Clipboard clipboard;
    HANDLE data = GlobalAlloc(GMEM_MOVEABLE, bytes);
    void* dest = data ? GlobalLock(data) : nullptr;
    if (!dest) {
        if (data) GlobalFree(data);
        throw std::runtime_error("Can't allocate clipboard memory.");
    }
    std::memcpy(dest, wide.c_str(), bytes);
    GlobalUnlock(data);
    if (!EmptyClipboard() || !SetClipboardData(CF_UNICODETEXT, data)) {
        GlobalFree(data);
        throw std::runtime_error("Can't set the clipboard. Its previous contents may have been cleared.");
    }
}

BOOL CALLBACK collectWindow(HWND window, LPARAM param) {
    auto& out = *reinterpret_cast<json*>(param);
    if (!IsWindowVisible(window)) return TRUE;
    wchar_t title[512];
    const int n = GetWindowTextW(window, title, 512);
    if (n > 0) {
        DWORD pid = 0;
        GetWindowThreadProcessId(window, &pid);
        out.push_back({{"title", detail::narrow(title, n)}, {"process", pid}, {"visible", true}});
    }
    return out.size() < 100;
}
#else
std::string runDesktop(const std::string& command, const std::map<std::string, std::string>& env = {}) {
    CommandOutputScope quiet([](const std::string&) {});
    auto result = ProcessRunner::run(command, 5000, "", env, kLimit);
    if (result.timedOut || result.exitCode != 0) throw std::runtime_error("Desktop utility failed. Check display access.");
    if (result.stdoutDropped) throw std::runtime_error("Desktop output exceeds 64 KiB.");
    return result.stdout_output;
}
#endif

}  // namespace

DesktopHost systemDesktop() {
#ifdef _WIN32
    return {readText, writeText, [] {
        json out = json::array();
        if (!EnumWindows(collectWindow, reinterpret_cast<LPARAM>(&out)) && out.size() < 100)
            throw std::runtime_error("Can't enumerate open windows.");
        return out;
    }, [](const std::string& title, const std::string& body, int seconds) {
        auto caption = detail::widen(title);
        auto message = detail::widen(body);
        DWORD response = 0;
        if (!WTSSendMessageW(WTS_CURRENT_SERVER_HANDLE, WTS_CURRENT_SESSION,
                             caption.data(), static_cast<DWORD>(caption.size() * sizeof(wchar_t)),
                             message.data(), static_cast<DWORD>(message.size() * sizeof(wchar_t)),
                             MB_OK | MB_ICONINFORMATION, seconds, &response, FALSE)) {
            throw std::runtime_error("Windows refused the desktop notification: " + std::to_string(GetLastError()));
        }
    }};
#else
    DesktopHost host;
    std::string paste, copy;
#ifdef __APPLE__
    paste = "/usr/bin/pbpaste";
    copy = "/usr/bin/pbcopy";
    if (std::filesystem::exists("/usr/bin/osascript")) {
        host.notify = [](const std::string& title, const std::string& body, int) {
            runDesktop(R"osa(/usr/bin/osascript -e 'display notification (system attribute "GAIA_NOTIFY_MESSAGE") with title (system attribute "GAIA_NOTIFY_TITLE")')osa",
                       {{"GAIA_NOTIFY_TITLE", title}, {"GAIA_NOTIFY_MESSAGE", body}});
        };
    }
#else
    using std::filesystem::exists;
    if ((std::getenv("DISPLAY") || std::getenv("WAYLAND_DISPLAY")) && exists("/usr/bin/notify-send")) {
        host.notify = [](const std::string& title, const std::string& body, int seconds) {
            // Desktop notification servers can render markup in the body.
            std::string plain;
            for (char c : body) {
                if (c == '&') plain += "&amp;";
                else if (c == '<') plain += "&lt;";
                else if (c == '>') plain += "&gt;";
                else plain += c;
            }
            runDesktop(R"(/usr/bin/notify-send -a GAIA -t "$GAIA_NOTIFY_MS" -- "$GAIA_NOTIFY_TITLE" "$GAIA_NOTIFY_MESSAGE")",
                       {{"GAIA_NOTIFY_TITLE", title}, {"GAIA_NOTIFY_MESSAGE", plain},
                        {"GAIA_NOTIFY_MS", std::to_string(seconds * 1000)}});
        };
    }
    if (std::getenv("WAYLAND_DISPLAY")) {
        if (exists("/usr/bin/wl-paste")) paste = "/usr/bin/wl-paste --no-newline --type text";
        if (exists("/usr/bin/wl-copy")) copy = "/usr/bin/wl-copy";
    } else if (std::getenv("DISPLAY") && exists("/usr/bin/xclip")) {
        paste = "/usr/bin/xclip -selection clipboard -out";
        copy = "/usr/bin/xclip -selection clipboard -in";
    }
    if (std::getenv("DISPLAY") && exists("/usr/bin/wmctrl")) {
        host.windows = [] {
            std::istringstream rows(runDesktop("/usr/bin/wmctrl -lp"));
            json out = json::array();
            std::string line;
            while (out.size() < 100 && std::getline(rows, line)) {
                std::istringstream row(line);
                std::string id, workspace, machine, title;
                int pid;
                if (row >> id >> workspace >> pid >> machine && std::getline(row >> std::ws, title))
                    out.push_back({{"title", title}, {"process", pid}});
            }
            return out;
        };
    }
#endif
    if (!paste.empty()) host.read = [paste] { return runDesktop(paste); };
    if (!copy.empty()) host.write = [copy](const std::string& text) {
        // Only fixed program names enter the command. Keep text out of argv and the clipboard owner's environment.
        runDesktop(R"(value="$GAIA_COPY_TEXT"; unset GAIA_COPY_TEXT; printf '%s' "$value" | )" + copy +
                   " >/dev/null 2>&1", {{"GAIA_COPY_TEXT", text}});
    };
    return host;
#endif
}

void registerDesktopTools(ToolRegistry& registry, DesktopHost host) {
    ToolInfo tool;
    tool.policy = ToolPolicy::CONFIRM;
    tool.grantScope = [](const json&) { return std::string("any"); };  // each does one thing
    if (host.read) {
        tool.name = "read_clipboard";
        tool.description = "Read plain text from the desktop clipboard when the user asks.";
        tool.callback = [read = host.read](const json&) {
            auto text = read();
            checkText(text);
            const auto length = std::count_if(text.begin(), text.end(), [](unsigned char c) { return (c & 192) != 128; });
            return json{{"status", "success"}, {"content", text}, {"length", length}};
        };
        registry.registerTool(tool);
    }
    if (host.windows) {
        tool.name = "list_windows";
        tool.description = "List up to 100 desktop window titles and process IDs.";
        tool.callback = [list = host.windows](const json&) {
            auto windows = list();
            return json{{"status", "success"}, {"windows", windows}, {"count", windows.size()}};
        };
        registry.registerTool(tool);
    }
    if (host.notify) {
        tool.name = "notify_desktop";
        tool.description = "Show a plain-text GAIA notification on the user's desktop when requested.";
        tool.parameters = {{"title", ToolParamType::STRING, true, "Notification title (up to 128 bytes)."},
                           {"message", ToolParamType::STRING, true, "Message (up to 1024 bytes)."},
                           {"timeout", ToolParamType::INTEGER, false, "Requested duration in seconds (1-60, default 5)."}};
        tool.callback = [notify = host.notify](const json& args) {
            const auto title = args.at("title").get<std::string>();
            const auto message = args.at("message").get<std::string>();
            checkText(title);
            checkText(message);
            if (title.empty() || title.size() > 128 || message.empty() || message.size() > 1024)
                throw std::runtime_error("Supply a title of 1-128 bytes and a message of 1-1024 bytes.");
            const auto seconds = args.value("timeout", json(5));
            if (!seconds.is_number_integer() || seconds < 1 || seconds > 60)
                throw std::runtime_error("Notification timeout must be 1-60 seconds.");
            notify("GAIA - " + title, message, seconds.get<int>());
            return json{{"status", "success"}, {"message", "Notification sent: " + title}};
        };
        registry.registerTool(tool);
    }
    if (host.write) {
        tool.name = "write_clipboard";
        tool.description = "Replace the desktop clipboard with plain text when the user asks.";
        tool.parameters = {{"text", ToolParamType::STRING, true, "Exact text to copy (up to 64 KiB)."}};
        tool.callback = [write = host.write](const json& args) {
            const auto text = args.at("text").get<std::string>();
            checkText(text);
            write(text);
            return json{{"status", "success"}, {"message", "Copied text to the clipboard."}};
        };
        registry.registerTool(tool);
    }
}

}  // namespace gaia
