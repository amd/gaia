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
    }};
#else
    DesktopHost host;
    std::string paste, copy;
#ifdef __APPLE__
    paste = "/usr/bin/pbpaste";
    copy = "/usr/bin/pbcopy";
#else
    using std::filesystem::exists;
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
    tool.allowAlways = false;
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
