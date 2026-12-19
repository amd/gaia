// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "computer_use.h"

#include <filesystem>
#include <regex>

#include <gaia/process.h>
#include <gaia/utf8.h>
#include <gaia/visible_text.h>

#include "path_utils.h"
#include "text_util.h"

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
                {"env", {{"GAIA_COMPUTER_MCP", "1"}}},
                {"alwaysAllow", {"pc_save", "request_app_access"}}};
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

bool gridButton(const std::string& ref) {
    static const std::regex button(R"(Date grid \[[0-9a-f]{12}\])");
    return std::regex_match(ref, button);
}

std::string pendingGridAnswer(const json& args, const json& result, bool refreshed) {
    if (!result.is_object() || result.contains("error") || result.contains("observation_error") ||
        result.contains("calendar") || !result.contains("visible_date_ranges")) return {};
    const auto operation = args.value("operation", "");
    const bool read = operation == "controls" && !refreshed &&
        args.value("app", "") == "app:managedchrome" && result.value("app", "") == "app:managedchrome" &&
        result.value("status", "") == "loading";
    if (!read && (operation != "click" || !result.value("confirmed", false) ||
        result.value("calendar_status", "") != "loading" || !gridButton(args.value("control", "")))) return {};
    const auto& ranges = result.at("visible_date_ranges");
    if (!ranges.is_object()) return {};
    // The worker reads these labels from Chrome. Only speak validated dates.
    static const std::string day = R"((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) (?:[1-9]|[12]\d|3[01]))";
    static const std::regex range(day + " to " + day);
    for (const auto* key : {"departures", "returns"}) {
        if (!ranges.contains(key) || !ranges.at(key).is_string() ||
            !std::regex_match(ranges.at(key).get_ref<const std::string&>(), range)) return {};
    }
    if (read) return "The calendar prices are still loading, so I can't compare fares yet. I left the grid open.";
    return std::string(refreshed ? "I refreshed the search and reopened the date grid. " : "The date grid is open. ") +
           "Departures run from " + ranges.at("departures").get<std::string>() + " and returns from " +
           ranges.at("returns").get<std::string>() + ". Prices are still loading.";
}

namespace {
const std::string stayNumber = R"(([1-9][0-9]?|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen))";
int stayNumberValue(const std::string& token) {
    static const char* words[] = {"one", "two", "three", "four", "five", "six", "seven",
                                  "eight", "nine", "ten", "eleven", "twelve", "thirteen", "fourteen"};
    int n = 0;
    for (auto word : words) {
        ++n;
        if (token == word) return n;
    }
    return std::stoi(token);
}
}  // namespace

std::vector<int> comparedStayNights(const std::string& request) {
    if (request.size() > 1024) return {};
    const auto text = detail::lowerAscii(request);
    static const std::regex pair("\\b" + stayNumber + R"((?:[ -]+nights?)? +(or|and|vs\.?|versus) +)" +
                                 stayNumber + R"([ -]+nights?\b)");
    static const std::regex ambiguous(R"(\b(at least|at most|up to|more than|less than|fewer than|minimum|maximum|about|around|roughly|not(?! book\b)|except|between|longer|shorter)\b)");
    static const std::regex extra("\\b" + stayNumber + R"((?:[ -]+(nights?|or|and|to)\b|, *$))");
    std::smatch match;
    if (!std::regex_search(text, match, pair) || std::regex_search(text, ambiguous) ||
        std::regex_search(match.prefix().str(), extra) || std::regex_search(match.suffix().str(), extra)) return {};
    const int first = stayNumberValue(match[1]), second = stayNumberValue(match[3]);
    if (first == second) return {};
    return {first, second};
}

int requestedStayNights(const std::string& request) {
    if (request.size() > 1024) return 0;
    const auto text = detail::lowerAscii(request);
    static const std::regex length("\\b" + stayNumber + R"([ -]+nights?\b)");
    static const std::regex flexible(R"(\b(at least|at most|up to|more than|less than|fewer than|minimum|maximum|about|around|roughly|not(?! book\b)|except|or|between|longer|shorter)\b|\d\s*(-|/|to|and)\s*\d+[ -]+nights?)");
    std::smatch match;
    if (!std::regex_search(text, match, length) || std::regex_search(text, flexible) ||
        std::regex_search(match.suffix().str(), length)) return 0;
    return stayNumberValue(match[1]);
}

bool offerDayArrows(const json& args, const std::string& request) {
    if (args.value("operation", "") != "open" ||
        detail::lowerAscii(args.value("query", "")) != "google flights" ||
        request.empty() || request.size() > 1024) return false;
    const auto text = detail::lowerAscii(request);
    static const std::regex shift(R"(\b(arrows?|(?:one|a|1) day (?:earlier|later)|(?:previous|next) day)\b)");
    static const std::regex grid(R"(\b(grid|calendar|scroll)\b)");
    return std::regex_search(text, shift) && !std::regex_search(text, grid);
}

// Only narrow a live comparison for an explicit pair of alternative departure
// days. Keep the original evidence if any departure weekday is unverified.
static void filterDepartureDays(json& grid, const std::string& request) {
    if (request.empty() || request.size() > 512 || !grid.at("matches_by_nights").is_object()) return;
    static const std::string day = "(monday|tuesday|wednesday|thursday|friday|saturday|sunday)";
    static const std::regex pair("\\b(?:leave|leaving|depart|departing|fly out) (?:on )?(?:a )?" +
                                 day + " or (?:a )?" + day + "\\b");
    static const std::regex other("\\b" + day + "\\b");
    static const std::regex ambiguous(R"(\b(not|never|except|avoid|exclude|can't|cannot|won't|prefer|ideally|unless|don't|instead)\b)");
    static const std::regex preserve(R"(\b(don't|do not) change anything\b)");
    const auto text = std::regex_replace(detail::lowerAscii(request), preserve, "");
    std::smatch match;
    if (!std::regex_search(text, match, pair) || std::regex_search(text, ambiguous) ||
        std::regex_search(match.prefix().str(), other) || std::regex_search(match.suffix().str(), other)) return;
    const auto a = match[1].str().substr(0, 3), b = match[2].str().substr(0, 3);
    static const std::regex row(R"(([1-9][0-9]?) nights \| (Mon|Tue|Wed|Thu|Fri|Sat|Sun) .+ \| ([^0-9]+[0-9,]+))");
    json counts = grid.at("matches_by_nights");
    for (auto& count : counts) count = 0;
    json rows = json::array();
    json lowest = json::object(), prices = json::object();
    for (const auto& fare : grid.at("lowest_first")) {
        if (!fare.is_string() || !std::regex_match(fare.get_ref<const std::string&>(), match, row) ||
            !counts.contains(match[1].str())) return;
        const auto weekday = detail::lowerAscii(match[2].str());
        if (weekday != a && weekday != b) continue;
        rows.push_back(fare);
        const auto length = match[1].str();
        // The worker sorts the entire grid by numeric price. Filtering
        // preserves that ordering and the first occurrence of every tie.
        if (!prices.contains(length)) prices[length] = match[3].str();
        if (prices.at(length) == match[3].str()) lowest[length].push_back(fare);
        auto& count = counts.at(length);
        count = count.get<int>() + 1;
    }
    grid["departure_days"] = {a, b};
    grid["matches_by_nights"] = counts;
    grid["visible_pairs"] = rows.size();
    grid["lowest_first"] = std::move(rows);
    grid["lowest_by_length"] = std::move(lowest);
}

bool filterDesktopObservation(const json& args, json& result, bool gridOnly, bool lookupOnly,
                              const std::string& request) {
    if (!result.is_object()) return false;
    // A single requested pan is complete even if the price service stalls.
    // Do not offer the next axis as a way to fill an empty grid.
    if (args.value("operation", "") == "click" && args.value("app", "") == "app:managedchrome" &&
        args.value("control", "").rfind("Scroll ", 0) == 0 && result.value("confirmed", false) &&
        result.value("calendar_status", "") == "loading" && request.size() <= 512) {
        static const std::regex single(R"(\b(once|(one|1|a) (step|row|column|day))\b)");
        static const std::regex more(R"(\b(then|both|again|repeat|keep going|until|if|another|also)\b)");
        const auto text = detail::lowerAscii(request);
        std::smatch match;
        if (std::regex_search(text, match, single) && !std::regex_search(match.suffix().str(), single) &&
            !std::regex_search(text, more)) {
            result.erase("results");
            result.erase("more");
            result.erase("total");
            result["note"] = "The requested single scroll is complete. Prices are pending. "
                             "Report the visible dates and stop. Do not move either axis again.";
            return true;
        }
    }
    // Dismissing the dialog needs a fresh Cancel reference. Repeating up to
    // 49 fares here can distract the model from the original trip behind it.
    if (args.value("operation", "") == "controls" && args.value("query", "") == "Cancel" &&
        args.value("app", "") == "app:managedchrome" && result.value("app", "") == "app:managedchrome" &&
        result.contains("results") && result["results"].is_array() && !result["results"].empty() &&
        !lookupOnly && !gridOnly) {
        result.erase("calendar");
    }
    // A pending grid already had its bounded wait in the worker. The
    // navigation controls are irrelevant when the view must stay put.
    if (gridOnly && !result.contains("calendar") && args.value("app", "") == "app:managedchrome" &&
        (result.value("calendar_status", "") == "loading" || result.value("status", "") == "loading")) {
        result.erase("results");
        result.erase("total");
        result.erase("more");
        result["note"] = result.contains("visible_date_ranges")
            ? "Report both visible_date_ranges now. The date headings are verified. Only prices are pending. No more tools."
            : "Grid open. No fares visible after waiting. Answer now. No more tools.";
        return true;
    }
    // Keep the answer format beside the live data. Earlier chat turns can
    // contain long explanations and prices for different constraints.
    if (lookupOnly && args.value("operation", "") == "controls" &&
        result.value("app", "") == "app:managedchrome" && result.contains("calendar")) {
        auto& grid = result.at("calendar");
        if (grid.contains("matches_by_nights") && grid.contains("lowest_first") &&
            grid.at("lowest_first").is_array() && !grid.at("lowest_first").empty()) {
            filterDepartureDays(grid, request);
            result["reply"] = "For cheapest trips use lowest_by_length when present and apply any extra constraints. "
                              "Unless asked for more, output only one line per length: N nights, $price, departure to return. "
                              "Include ties and missing coverage. Omit runners-up, intro, recap and confirmation.";
        }
    }
    // flight_search is a summary, not a literal button. A successful
    // summary may still carry the empty control search's diagnostic.
    if (args.at("operation") == "controls" && args.value("query", "") == "flight_search" &&
        result.contains("flight_search") && result.contains("results") && result.at("results").empty() &&
        result.value("app", "") == "app:managedchrome" &&
        result.value("note", "").find("Nothing of kind 'control' matches") == 0) {
        result.erase("note");
        result.erase("total");
        result.erase("results");
    }
    if ((gridOnly || (args.at("operation") == "controls" && lookupOnly)) &&
        result.contains("results") && result["results"].is_array()) {
        // Retain visible names, but don't advertise actions or opaque handles.
        bool offeredGrid = false;
        for (auto& row : result["results"]) {
            if (!row.is_object()) continue;
            if (gridOnly && result.value("app", "") == "app:managedchrome" &&
                (args.at("operation") == "controls" ||
                 ((args.at("operation") == "open" || args.at("operation") == "refresh") &&
                  result.value("confirmed", false) && result.contains("flight_search"))) &&
                gridButton(row.value("address", "")) &&
                row.contains("actions") && row.at("actions") == json::array({"click"})) {
                offeredGrid = true;
                continue;
            }
            if (!row.contains("name") && row.contains("address") && row["address"].is_string()) {
                const auto ref = row["address"].get<std::string>();
                row["name"] = ref.substr(0, ref.rfind(" ["));
            }
            row.erase("address");
            row.erase("actions");
        }
        if (!gridOnly) result["lookup_only"] = true;
        else if (offeredGrid && result.contains("flight_search"))
            result["note"] = "Grid closed. This is the button, not the grid. Click its address once now.";
        return true;
    }
    return false;
}

bool listedDesktopControl(const json& page, const std::string& control) {
    if (control.empty() || !page.is_object() || !page.contains("app") || !page.at("app").is_string() ||
        !page.contains("results") || !page.at("results").is_array()) return false;
    for (const auto& row : page.at("results")) {
        if (row.is_object() && row.contains("address") && row.at("address") == control) return true;
    }
    return false;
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
