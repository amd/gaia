// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "pc_settings.h"

#include <algorithm>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <set>
#include <sstream>
#include <string>
#include <utility>
#include <vector>

#ifdef _WIN32
#include <winsock2.h>
#include <windows.h>
#include <iphlpapi.h>
#endif
#ifdef __APPLE__
#include <sys/sysctl.h>
#include <gaia/process.h>
#endif

namespace gaia {

namespace {

namespace fs = std::filesystem;

constexpr size_t kMostPrograms = 300;

#ifdef _WIN32

std::string utf8(const wchar_t* wide) {
    const int size = WideCharToMultiByte(CP_UTF8, 0, wide, -1, nullptr, 0, nullptr, nullptr);
    if (size <= 1) return {};
    std::string out(static_cast<size_t>(size), '\0');
    WideCharToMultiByte(CP_UTF8, 0, wide, -1, out.data(), size, nullptr, nullptr);
    out.pop_back();
    return out;
}

std::string registryText(HKEY root, const wchar_t* key, const wchar_t* value) {
    wchar_t text[512]{};
    DWORD size = sizeof text;
    return RegGetValueW(root, key, value, RRF_RT_REG_SZ, nullptr, text, &size) == ERROR_SUCCESS ? utf8(text) : std::string();
}

json registryNumber(HKEY root, const wchar_t* key, const wchar_t* value) {
    DWORD number = 0, size = sizeof number;
    if (RegGetValueW(root, key, value, RRF_RT_REG_DWORD, nullptr, &number, &size) != ERROR_SUCCESS) return nullptr;
    return number;
}

// A function of a Windows library, loaded from System32 only and kept for the life of the process.
template <typename F>
F windowsCall(const wchar_t* library, const char* name) {
    const HMODULE module = LoadLibraryExW(library, nullptr, LOAD_LIBRARY_SEARCH_SYSTEM32);
    return module ? reinterpret_cast<F>(reinterpret_cast<void*>(GetProcAddress(module, name))) : nullptr;
}

json systemVersion() {
    static const wchar_t* kKey = L"SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion";
    const std::string build = registryText(HKEY_LOCAL_MACHINE, kKey, L"CurrentBuildNumber");
    if (build.empty()) return nullptr;
    // ProductName still says "Windows 10" on Windows 11.
    std::string name = registryText(HKEY_LOCAL_MACHINE, kKey, L"ProductName");
    if (std::atoi(build.c_str()) >= 22000 && name.rfind("Windows 10", 0) == 0) name.replace(0, 10, "Windows 11");
    const json revision = registryNumber(HKEY_LOCAL_MACHINE, kKey, L"UBR");
    return {{"name", name},
            {"version", registryText(HKEY_LOCAL_MACHINE, kKey, L"DisplayVersion")},
            {"build", build + (revision.is_null() ? "" : "." + revision.dump())}};
}

BOOL CALLBACK addDisplay(HMONITOR monitor, HDC, LPRECT, LPARAM out) {
    MONITORINFOEXW info{};
    info.cbSize = sizeof info;
    DEVMODEW mode{};
    mode.dmSize = sizeof mode;
    if (!GetMonitorInfoW(monitor, &info) || !EnumDisplaySettingsW(info.szDevice, ENUM_CURRENT_SETTINGS, &mode)) return TRUE;
    json display = {{"resolution", std::to_string(mode.dmPelsWidth) + "x" + std::to_string(mode.dmPelsHeight)},
                    {"refresh_hz", mode.dmDisplayFrequency},
                    {"main", (info.dwFlags & MONITORINFOF_PRIMARY) != 0}};
    using GetDpi = HRESULT(WINAPI*)(HMONITOR, int, UINT*, UINT*);
    static const auto getDpi = windowsCall<GetDpi>(L"shcore.dll", "GetDpiForMonitor");
    UINT x = 0, y = 0;
    if (getDpi && getDpi(monitor, 0, &x, &y) == S_OK) display["scaling_percent"] = (x * 100 + 48) / 96;
    reinterpret_cast<json*>(out)->push_back(std::move(display));
    return TRUE;
}

json displays() {
    // Unless the thread says it knows about scaling, Windows reports every screen at 100%.
    using SetAwareness = HANDLE(WINAPI*)(HANDLE);
    const auto setAwareness = windowsCall<SetAwareness>(L"user32.dll", "SetThreadDpiAwarenessContext");
    const HANDLE before = setAwareness ? setAwareness(reinterpret_cast<HANDLE>(static_cast<INT_PTR>(-3))) : nullptr;
    json out = json::array();
    EnumDisplayMonitors(nullptr, nullptr, addDisplay, reinterpret_cast<LPARAM>(&out));
    if (before) setAwareness(before);
    return out.empty() ? json(nullptr) : out;
}

json darkMode() {
    const json light = registryNumber(HKEY_CURRENT_USER, L"Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize",
                                      L"AppsUseLightTheme");
    return light.is_null() ? json(nullptr) : json(light == 0);
}

json powerPlan() {
    using GetScheme = DWORD(WINAPI*)(HKEY, GUID**);
    using ReadName = DWORD(WINAPI*)(HKEY, const GUID*, const GUID*, const GUID*, UCHAR*, DWORD*);
    const auto getScheme = windowsCall<GetScheme>(L"powrprof.dll", "PowerGetActiveScheme");
    const auto readName = windowsCall<ReadName>(L"powrprof.dll", "PowerReadFriendlyName");
    GUID* scheme = nullptr;
    if (!getScheme || !readName || getScheme(nullptr, &scheme) != ERROR_SUCCESS) return nullptr;
    wchar_t name[256]{};
    DWORD size = sizeof name - sizeof(wchar_t);
    const DWORD result = readName(nullptr, scheme, nullptr, nullptr, reinterpret_cast<UCHAR*>(name), &size);
    LocalFree(scheme);
    return result == ERROR_SUCCESS && name[0] ? json(utf8(name)) : json(nullptr);
}

json defaultBrowser() {
    const std::string id = registryText(
        HKEY_CURRENT_USER, L"Software\\Microsoft\\Windows\\Shell\\Associations\\UrlAssociations\\https\\UserChoice", L"ProgId");
    if (id.empty()) return nullptr;
    for (const auto& [start, name] : {std::pair<const char*, const char*>{"MSEdge", "Microsoft Edge"},
                                      {"Chrome", "Google Chrome"},
                                      {"Firefox", "Mozilla Firefox"},
                                      {"Brave", "Brave"},
                                      {"Opera", "Opera"},
                                      {"Vivaldi", "Vivaldi"}}) {
        if (id.rfind(start, 0) == 0) return name;
    }
    return id;
}

json timeZone() {
    DYNAMIC_TIME_ZONE_INFORMATION zone{};
    if (GetDynamicTimeZoneInformation(&zone) == TIME_ZONE_ID_INVALID) return nullptr;
    return utf8(zone.TimeZoneKeyName);
}

json language() {
    ULONG count = 0, size = 0;
    if (!GetUserPreferredUILanguages(MUI_LANGUAGE_NAME, &count, nullptr, &size) || size == 0) return nullptr;
    std::wstring names(size, L'\0');
    if (!GetUserPreferredUILanguages(MUI_LANGUAGE_NAME, &count, names.data(), &size)) return nullptr;
    return utf8(names.c_str());  // the first of the list is the one in use
}

json network() {
    using GetAdapters = ULONG(WINAPI*)(ULONG, ULONG, PVOID, PIP_ADAPTER_ADDRESSES, PULONG);
    const auto getAdapters = windowsCall<GetAdapters>(L"iphlpapi.dll", "GetAdaptersAddresses");
    if (!getAdapters) return nullptr;
    ULONG size = 32 * 1024;
    std::vector<ULONGLONG> buffer;
    ULONG result = ERROR_BUFFER_OVERFLOW;
    for (int tries = 0; tries < 3 && result == ERROR_BUFFER_OVERFLOW; ++tries) {
        buffer.assign(size / sizeof(ULONGLONG) + 1, 0);
        result = getAdapters(AF_UNSPEC, GAA_FLAG_INCLUDE_GATEWAYS, nullptr,
                             reinterpret_cast<PIP_ADAPTER_ADDRESSES>(buffer.data()), &size);
    }
    if (result == ERROR_NO_DATA) return "not connected";
    if (result != ERROR_SUCCESS) return nullptr;
    std::set<std::string> kinds;
    for (auto* adapter = reinterpret_cast<PIP_ADAPTER_ADDRESSES>(buffer.data()); adapter; adapter = adapter->Next) {
        if (adapter->OperStatus != IfOperStatusUp || !adapter->FirstGatewayAddress) continue;
        kinds.insert(adapter->IfType == IF_TYPE_IEEE80211            ? "Wi-Fi"
                     : adapter->IfType == IF_TYPE_ETHERNET_CSMACD    ? "Ethernet"
                     : adapter->IfType == 243 || adapter->IfType == 244 ? "mobile"
                                                                        : "other");
    }
    std::string out;
    for (const auto& kind : kinds) out += (out.empty() ? "" : ", ") + kind;
    return out.empty() ? "not connected" : out;
}

json wifi() {
    struct Interface {  // WLAN_INTERFACE_INFO
        GUID id;
        WCHAR description[256];
        int state;
    };
    struct List {  // WLAN_INTERFACE_INFO_LIST
        DWORD count, index;
        Interface items[1];
    };
    struct Radio {  // WLAN_RADIO_STATE
        DWORD count;
        struct { DWORD index; int software, hardware; } phys[64];
    };
    const auto open = windowsCall<DWORD(WINAPI*)(DWORD, PVOID, PDWORD, PHANDLE)>(L"wlanapi.dll", "WlanOpenHandle");
    const auto close = windowsCall<DWORD(WINAPI*)(HANDLE, PVOID)>(L"wlanapi.dll", "WlanCloseHandle");
    const auto list = windowsCall<DWORD(WINAPI*)(HANDLE, PVOID, List**)>(L"wlanapi.dll", "WlanEnumInterfaces");
    const auto query = windowsCall<DWORD(WINAPI*)(HANDLE, const GUID*, int, PVOID, PDWORD, PVOID*, void*)>(
        L"wlanapi.dll", "WlanQueryInterface");
    const auto release = windowsCall<void(WINAPI*)(PVOID)>(L"wlanapi.dll", "WlanFreeMemory");
    if (!open || !close || !list || !query || !release) return nullptr;
    DWORD version = 0;
    HANDLE client = nullptr;
    if (open(2, nullptr, &version, &client) != ERROR_SUCCESS) return nullptr;
    json out = nullptr;
    List* found = nullptr;
    if (list(client, nullptr, &found) == ERROR_SUCCESS && found) {
        if (found->count == 0) out = "no Wi-Fi adapter";
        for (DWORD i = 0; i < found->count && out != "on"; ++i) {
            DWORD size = 0;
            PVOID data = nullptr;
            constexpr int kRadioState = 4;  // wlan_intf_opcode_radio_state
            if (query(client, &found->items[i].id, kRadioState, nullptr, &size, &data, nullptr) != ERROR_SUCCESS || !data) continue;
            const auto* radio = static_cast<const Radio*>(data);
            out = "off";
            for (DWORD p = 0; p < radio->count && p < 64; ++p) {
                if (radio->phys[p].software == 1 && radio->phys[p].hardware == 1) out = "on";
            }
            release(data);
        }
        release(found);
    }
    close(client, nullptr);
    return out;
}

json bluetooth() {
    const auto first = windowsCall<HANDLE(WINAPI*)(const DWORD*, HANDLE*)>(L"bthprops.cpl", "BluetoothFindFirstRadio");
    const auto close = windowsCall<BOOL(WINAPI*)(HANDLE)>(L"bthprops.cpl", "BluetoothFindRadioClose");
    if (!first || !close) return nullptr;
    const DWORD params = sizeof(DWORD);  // BLUETOOTH_FIND_RADIO_PARAMS is its own size
    HANDLE radio = nullptr;
    const HANDLE search = first(&params, &radio);
    if (!search) return "no adapter found, or turned off";
    if (radio) CloseHandle(radio);
    close(search);
    return "adapter found; on or off is not known";
}

std::set<std::string> programNames() {
    std::set<std::string> out;
    static const wchar_t* kKey = L"SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall";
    for (const auto& [root, view] : {std::pair<HKEY, REGSAM>{HKEY_LOCAL_MACHINE, KEY_WOW64_64KEY},
                                     {HKEY_LOCAL_MACHINE, KEY_WOW64_32KEY},
                                     {HKEY_CURRENT_USER, 0}}) {
        HKEY list = nullptr;
        if (RegOpenKeyExW(root, kKey, 0, KEY_READ | view, &list) != ERROR_SUCCESS) continue;
        wchar_t entry[256];
        for (DWORD i = 0, size = 256; RegEnumKeyExW(list, i, entry, &size, nullptr, nullptr, nullptr, nullptr) == ERROR_SUCCESS;
             ++i, size = 256) {
            // Hidden parts and updates, as Windows' own list leaves them out.
            if (registryNumber(list, entry, L"SystemComponent") == 1) continue;
            if (!registryText(list, entry, L"ParentKeyName").empty()) continue;
            if (std::string name = registryText(list, entry, L"DisplayName"); !name.empty()) out.insert(std::move(name));
        }
        RegCloseKey(list);
    }
    return out;
}

#else  // macOS and Linux

json zoneFromLink() {
    std::error_code ec;
    const std::string target = fs::read_symlink("/etc/localtime", ec).string();
    const size_t at = target.find("zoneinfo/");
    return ec || at == std::string::npos ? json(nullptr) : json(target.substr(at + 9));
}

json timeZone() { return zoneFromLink(); }

#ifdef __APPLE__

// Runs one of the fixed commands below, for at most 3 seconds.
ProcessResult readCommand(const char* command) { return ProcessRunner::run(command, 3000); }

json systemVersion() {
    char version[64]{};
    size_t size = sizeof version - 1;
    if (sysctlbyname("kern.osproductversion", version, &size, nullptr, 0) != 0) return nullptr;
    return {{"name", "macOS"}, {"version", version}};
}

json darkMode() {
    const ProcessResult read = readCommand("/usr/bin/defaults read -g AppleInterfaceStyle");
    if (read.timedOut || read.cancelled || read.exitCode < 0) return nullptr;
    // The key exists only while dark mode is on, so a failed read means light.
    return read.exitCode == 0 && read.stdout_output.find("Dark") != std::string::npos;
}

json language() {
    const ProcessResult read = readCommand("/usr/bin/defaults read -g AppleLanguages");
    if (read.exitCode != 0 || read.timedOut) return nullptr;
    const std::string& out = read.stdout_output;
    const size_t from = out.find_first_not_of("( \n\t\"");
    const size_t to = from == std::string::npos ? from : out.find_first_of("\",\n)", from);
    return to == std::string::npos ? json(nullptr) : json(out.substr(from, to - from));
}

json wifi() {
    const ProcessResult read = readCommand("/usr/sbin/networksetup -getairportpower en0");
    if (read.exitCode != 0 || read.timedOut) return nullptr;
    const std::string& out = read.stdout_output;
    if (out.find(": On") != std::string::npos) return "on";
    return out.find(": Off") != std::string::npos ? json("off") : json(nullptr);
}

json displays() { return nullptr; }
json powerPlan() { return nullptr; }
json defaultBrowser() { return nullptr; }
json network() { return nullptr; }
json bluetooth() { return nullptr; }

std::set<std::string> programNames() {
    std::set<std::string> out;
    std::error_code ec;
    for (fs::directory_iterator it("/Applications", ec), end; !ec && it != end; it.increment(ec)) {
        if (it->path().extension() == ".app") out.insert(it->path().stem().string());
    }
    return out;
}

#else  // Linux

std::string firstLine(const fs::path& path) {
    std::ifstream in(path);
    std::string line;
    std::getline(in, line);
    return line;
}

// The value of `key=` in an ini-style file, without its quotes.
std::string iniValue(const fs::path& path, const std::string& key) {
    std::ifstream in(path);
    for (std::string line; std::getline(in, line);) {
        if (line.rfind(key + "=", 0) != 0) continue;
        std::string value = line.substr(key.size() + 1);
        if (value.size() > 1 && value.front() == '"' && value.back() == '"') value = value.substr(1, value.size() - 2);
        return value;
    }
    return {};
}

fs::path configFolder() {
    if (const char* set = std::getenv("XDG_CONFIG_HOME"); set && *set) return set;
    const char* home = std::getenv("HOME");
    return home && *home ? fs::path(home) / ".config" : fs::path();
}

std::vector<fs::path> entries(const char* folder) {
    std::vector<fs::path> out;
    std::error_code ec;
    for (fs::directory_iterator it(folder, ec), end; !ec && it != end; it.increment(ec)) out.push_back(it->path());
    std::sort(out.begin(), out.end());
    return out;
}

json textOrNull(const std::string& value) { return value.empty() ? json(nullptr) : json(value); }

json systemVersion() {
    const std::string name = iniValue("/etc/os-release", "PRETTY_NAME");
    return name.empty() ? json(nullptr) : json{{"name", name}};
}

json displays() {
    json out = json::array();
    for (const auto& port : entries("/sys/class/drm")) {
        const std::string best = firstLine(port / "status") == "connected" ? firstLine(port / "modes") : std::string();
        if (!best.empty()) out.push_back({{"native_resolution", best}});
    }
    return out.empty() ? json(nullptr) : out;
}

json darkMode() {
    const std::string dark = iniValue(configFolder() / "gtk-3.0" / "settings.ini", "gtk-application-prefer-dark-theme");
    return dark.empty() ? json(nullptr) : json(dark == "1" || dark == "true");
}

json powerPlan() { return textOrNull(firstLine("/sys/firmware/acpi/platform_profile")); }

json defaultBrowser() {
    std::string id = iniValue(configFolder() / "mimeapps.list", "x-scheme-handler/https");
    id = id.substr(0, id.find(';'));
    if (const size_t end = id.rfind(".desktop"); end != std::string::npos) id.resize(end);
    return textOrNull(id);
}

json language() {
    for (const char* name : {"LC_ALL", "LC_MESSAGES", "LANG"}) {
        if (const char* value = std::getenv(name); value && *value) return value;
    }
    return nullptr;
}

json network() {
    std::set<std::string> kinds;
    const std::vector<fs::path> cards = entries("/sys/class/net");
    if (cards.empty()) return nullptr;
    for (const auto& card : cards) {
        std::error_code ec;
        // Only a real card has a device behind it; bridges and tunnels do not.
        if (!fs::exists(card / "device", ec) || firstLine(card / "operstate") != "up") continue;
        kinds.insert(fs::exists(card / "wireless", ec)                ? "Wi-Fi"
                     : iniValue(card / "uevent", "DEVTYPE") == "wwan" ? "mobile"
                                                                      : "Ethernet");
    }
    std::string out;
    for (const auto& kind : kinds) out += (out.empty() ? "" : ", ") + kind;
    return out.empty() ? "not connected" : out;
}

// rfkill says whether a radio is blocked, not whether it is powered.
json radio(const std::string& type) {
    json out = nullptr;
    for (const auto& entry : entries("/sys/class/rfkill")) {
        if (firstLine(entry / "type") != type) continue;
        if (firstLine(entry / "state") == "1") return "not blocked; on or off is not known";
        out = "off";
    }
    return out;
}

json wifi() { return radio("wlan"); }
json bluetooth() { return radio("bluetooth"); }

std::set<std::string> programNames() {
    std::set<std::string> out;
    for (const auto& file : entries("/usr/share/applications")) {
        if (file.extension() != ".desktop" || iniValue(file, "NoDisplay") == "true") continue;
        if (std::string name = iniValue(file, "Name"); !name.empty()) out.insert(std::move(name));
    }
    return out;
}

#endif
#endif

}  // namespace

json pcSettings() {
    json out = {{"status", "success"}};
    std::string missing;
    for (const auto& [name, read] : {std::pair<const char*, json (*)()>{"system", systemVersion},
                                     {"displays", displays},
                                     {"dark_mode", darkMode},
                                     {"power_plan", powerPlan},
                                     {"default_browser", defaultBrowser},
                                     {"time_zone", timeZone},
                                     {"language", language},
                                     {"network", network},
                                     {"wifi", wifi},
                                     {"bluetooth", bluetooth}}) {
        json value = read();
        if (value.is_null()) {
            missing += (missing.empty() ? "" : ", ") + std::string(name);
        } else {
            out[name] = std::move(value);
        }
    }
    if (!missing.empty()) out["note"] = "This machine did not report: " + missing + ".";
    return out;
}

json installedPrograms() {
    const std::set<std::string> names = programNames();
    if (names.empty()) return {{"status", "error"}, {"error", "This machine did not list its installed programs."}};
    json shown = json::array();
    for (const auto& name : names) {
        if (shown.size() == kMostPrograms) break;
        shown.push_back(name);
    }
    json out = {{"status", "success"}, {"count", names.size()}, {"installed_programs", std::move(shown)}};
    if (names.size() > kMostPrograms) out["more"] = names.size() - kMostPrograms;
    return out;
}

ToolInfo withPcSettings(ToolInfo info) {
    info.description +=
        " `section` reads something else instead: this PC's settings (Windows version, display resolution and scaling, "
        "dark mode, power plan, default browser, time zone, language, network type, Wi-Fi, Bluetooth), or the names of "
        "the installed programs.";
    info.parameters.push_back({"section", ToolParamType::STRING, false, "\"settings\" or \"installed_programs\".",
                               json{{"type", "string"}, {"enum", json::array({"settings", "installed_programs"})}}});
    info.callback = [hardware = std::move(info.callback)](const json& args) -> json {
        const auto found = args.find("section");
        if (found == args.end() || found->is_null() || *found == "") return hardware(args);
        if (*found == "settings") return pcSettings();
        if (*found == "installed_programs") return installedPrograms();
        return {{"status", "error"}, {"error", "`section` is \"settings\" or \"installed_programs\", or left out."}};
    };
    return info;
}

}  // namespace gaia
