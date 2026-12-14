// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/clipboard_tools.h"

#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <stdexcept>
#include <utility>
#include <vector>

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

#ifdef _WIN32

// Another program can hold the clipboard for a moment; a few short retries cover that.
class OpenClipboardGuard {
public:
    OpenClipboardGuard() {
        for (int attempt = 0; attempt < 10 && !open_; ++attempt) {
            open_ = OpenClipboard(nullptr) != 0;
            if (!open_) Sleep(30);
        }
        if (!open_) throw std::runtime_error("The clipboard is in use by another program.");
    }
    ~OpenClipboardGuard() {
        if (open_) CloseClipboard();
    }
    OpenClipboardGuard(const OpenClipboardGuard&) = delete;
    OpenClipboardGuard& operator=(const OpenClipboardGuard&) = delete;

private:
    bool open_ = false;
};

std::string systemRead() {
    OpenClipboardGuard guard;
    if (!IsClipboardFormatAvailable(CF_UNICODETEXT)) return "";
    HANDLE data = GetClipboardData(CF_UNICODETEXT);
    if (!data) throw std::runtime_error("The clipboard's text could not be read.");
    const auto* wide = static_cast<const wchar_t*>(GlobalLock(data));
    if (!wide) throw std::runtime_error("The clipboard's text could not be read.");
    std::string text = detail::narrow(std::wstring(wide));
    GlobalUnlock(data);
    return text;
}

void systemWrite(const std::string& text) {
    const std::wstring wide = detail::widen(text);
    const size_t bytes = (wide.size() + 1) * sizeof(wchar_t);
    HGLOBAL block = GlobalAlloc(GMEM_MOVEABLE, bytes);
    if (!block) throw std::runtime_error("Not enough memory to copy that to the clipboard.");
    auto* target = static_cast<wchar_t*>(GlobalLock(block));
    if (!target) {
        GlobalFree(block);
        throw std::runtime_error("Not enough memory to copy that to the clipboard.");
    }
    std::copy(wide.begin(), wide.end(), target);
    target[wide.size()] = L'\0';
    GlobalUnlock(block);
    try {
        OpenClipboardGuard guard;
        // The clipboard owns the block once SetClipboardData takes it.
        if (!EmptyClipboard() || !SetClipboardData(CF_UNICODETEXT, block)) {
            throw std::runtime_error("The clipboard refused the text.");
        }
    } catch (...) {
        GlobalFree(block);
        throw;
    }
}

#else

struct Helper {
    const char* probe;  // a command that exits 0 when the helper is installed
    const char* read;
    const char* write;
};

// The first helper this session can use; nullptr when none is installed.
const Helper* pickHelper() {
#ifdef __APPLE__
    static const Helper mac = {"command -v pbpaste", "pbpaste", "pbcopy"};
    return &mac;
#else
    static const Helper wayland = {"command -v wl-paste", "wl-paste --no-newline", "wl-copy"};
    static const Helper xclip = {"command -v xclip", "xclip -selection clipboard -o", "xclip -selection clipboard"};
    static const Helper xsel = {"command -v xsel", "xsel --clipboard --output", "xsel --clipboard --input"};
    const bool onWayland = std::getenv("WAYLAND_DISPLAY") != nullptr;
    std::vector<const Helper*> order = onWayland ? std::vector<const Helper*>{&wayland, &xclip, &xsel}
                                                 : std::vector<const Helper*>{&xclip, &xsel, &wayland};
    for (const Helper* h : order) {
        if (std::system((std::string(h->probe) + " >/dev/null 2>&1").c_str()) == 0) return h;
    }
    return nullptr;
#endif
}

const Helper& helperOrThrow() {
    const Helper* h = pickHelper();
    if (!h) {
        throw std::runtime_error(
            "This PC has no clipboard program GAIA can use (wl-clipboard, xclip or xsel), so the clipboard "
            "can't be reached.");
    }
    return *h;
}

std::string systemRead() {
    const Helper& h = helperOrThrow();
    FILE* pipe = popen((std::string(h.read) + " 2>/dev/null").c_str(), "r");
    if (!pipe) throw std::runtime_error("The clipboard program could not be started.");
    std::string text;
    char buffer[4096];
    size_t n = 0;
    while ((n = fread(buffer, 1, sizeof(buffer), pipe)) > 0) text.append(buffer, n);
    // An empty clipboard makes these helpers exit non-zero with no output: that is "empty".
    pclose(pipe);
    return text;
}

void systemWrite(const std::string& text) {
    const Helper& h = helperOrThrow();
    FILE* pipe = popen((std::string(h.write) + " >/dev/null 2>&1").c_str(), "w");
    if (!pipe) throw std::runtime_error("The clipboard program could not be started.");
    const size_t written = fwrite(text.data(), 1, text.size(), pipe);
    const int status = pclose(pipe);
    if (written != text.size() || status != 0) {
        throw std::runtime_error("The clipboard program refused the text.");
    }
}

#endif

// `text` cut to at most `limit` bytes without splitting a UTF-8 character.
std::string cutUtf8(const std::string& text, size_t limit) {
    if (text.size() <= limit) return text;
    size_t end = limit;
    while (end > 0 && (static_cast<unsigned char>(text[end]) & 0xC0) == 0x80) --end;
    return text.substr(0, end);
}

}  // namespace

ClipboardBackend systemClipboard() { return {systemRead, systemWrite}; }

void registerClipboardTools(ToolRegistry& registry, ClipboardBackend backend) {
    ToolInfo read;
    read.name = "read_clipboard";
    read.description = "Read the text the user last copied. Use when they say 'my clipboard' or 'what I copied'.";
    read.policy = ToolPolicy::CONFIRM;
    read.onDemand = true;
    read.callback = [backend](const json&) -> json {
        try {
            const std::string text = backend.read();
            if (text.empty()) {
                return {{"status", "success"},
                        {"content", ""},
                        {"length", 0},
                        {"message", "The clipboard holds no text (it may be empty, or hold an image or a file)."}};
            }
            const std::string shown = cutUtf8(text, kClipboardReadMaxBytes);
            json out = {{"status", "success"}, {"content", shown}, {"length", text.size()}};
            if (shown.size() < text.size()) {
                out["truncated"] = true;
                out["message"] = "Only the start of the clipboard is shown: it is longer than " +
                                 std::to_string(kClipboardReadMaxBytes) + " bytes.";
            }
            return out;
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", e.what()}};
        }
    };
    registry.registerTool(std::move(read));

    ToolInfo write;
    write.name = "write_clipboard";
    write.description = "Copy text to the clipboard, replacing what is there. Use when the user asks you to copy "
                        "something.";
    write.parameters = {{"text", ToolParamType::STRING, true, "The text to copy."}};
    write.policy = ToolPolicy::CONFIRM;
    write.onDemand = true;
    write.callback = [backend](const json& args) -> json {
        const auto given = args.find("text");
        if (given == args.end() || !given->is_string() || given->get<std::string>().empty()) {
            return {{"status", "error"}, {"error", "write_clipboard needs text to copy; nothing was copied."}};
        }
        const std::string text = given->get<std::string>();
        if (text.size() > kClipboardWriteMaxBytes) {
            return {{"status", "error"},
                    {"error", "That is too long for the clipboard (" + std::to_string(text.size()) +
                                  " bytes; the most is " + std::to_string(kClipboardWriteMaxBytes) +
                                  "). Nothing was copied. Save it to a file instead."}};
        }
        try {
            backend.write(text);
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", std::string(e.what()) + " Nothing was copied."}};
        }
        return {{"status", "success"}, {"length", text.size()}};
    };
    registry.registerTool(std::move(write));
}

}  // namespace gaia
