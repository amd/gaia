// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "computer_use.h"

#include <algorithm>
#include <ctime>
#include <filesystem>
#include <map>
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

bool desktopInputError(const json& error) {
    return error == "The user is active. Pause until they ask to resume." ||
           error == "The user resumed control. Recheck the target when idle." ||
           error == "User input interrupted the action. Check the current app and result before continuing. "
                    "Do not replay a previous action.";
}

std::string calculatorExpression(const std::string& request) {
    if (request.size() > 256) return {};
    const auto text = detail::lowerAscii(detail::trim(request));
    if (text.find("calculator") == std::string::npos) return {};
    // Keep mixed requests and non-arithmetic uses on the ordinary tool path.
    static const std::regex simple(
        R"(^(?:please )?(?:(?:open|launch|start|use|in) (?:the )?(?:windows )?calculator(?: app)?[, ]+(?:and )?)?(?:click clear,? (?:then )?)?(?:use (?:the |its )?buttons to )?(?:calculate|compute|enter|work out) +([1-9][0-9]{0,5}) *(times|multiplied by|plus|minus|divided by|[*/+-]|×|÷) *([1-9][0-9]{0,5})(?: (?:in|using) (?:the |its )?(?:windows )?(?:calculator(?: app)?(?: buttons)?|buttons))?[.!]?(?: (?:leave|keep) the result visible[.!]?)?$)");
    std::smatch m;
    if (!std::regex_match(text, m, simple)) return {};
    auto op = m.str(2);
    if (op == "times" || op == "multiplied by" || op == "×") op = "*";
    if (op == "divided by" || op == "÷") op = "/";
    if (op == "plus") op = "+";
    if (op == "minus") op = "-";
    return m.str(1) + op + m.str(3);
}

json clickCalculatorButtons(const std::string& expression, bool launch, bool clear,
                            const std::function<json(const json&)>& dispatch,
                            const json& priorClicks) {
    static const std::regex arithmetic(R"([1-9][0-9]{0,5}[*/+-][1-9][0-9]{0,5})");
    json clicked = json::array();
    auto stop = [&](const std::string& why) {
        return json{{"status", "error"}, {"error", why + " Check Calculator before continuing. Do not replay."},
                    {"confirmed_clicks", clicked}};
    };
    // Preserve takeover signals even when a button was delivered before
    // the worker lost its observation. Never advance to the next button.
    auto interrupted = [&](const json& reply) -> json {
        for (const char* field : {"error", "observation_error"}) {
            if (reply.contains(field) && desktopInputError(reply.at(field)))
                return {{"status", "error"}, {"error", reply.at(field)}, {"confirmed_clicks", clicked}};
        }
        return nullptr;
    };
    if (!std::regex_match(expression, arithmetic)) return stop("Invalid Calculator expression.");
    const std::string app = "app:calculatorapp";
    if (launch && priorClicks.is_null()) {
        const auto opened = dispatch({{"operation", "open"}, {"query", "Calculator"}});
        if (auto pause = interrupted(opened); !pause.is_null()) return pause;
        if (!opened.value("confirmed", false) || opened.value("address", "") != app)
            return stop("Could not verify Windows Calculator launched.");
    }
    static const char* digits[] = {"Zero","One","Two","Three","Four","Five","Six","Seven","Eight","Nine"};
    std::vector<std::string> labels;
    if (clear) labels.push_back("Clear");
    for (char c : expression) {
        if (c >= '0' && c <= '9') labels.push_back(digits[c - '0']);
        else labels.push_back(c == '*' ? "Multiply by" : c == '/' ? "Divide by" : c == '+' ? "Plus" : "Minus");
    }
    labels.push_back("Equals");
    std::string operand;
    size_t key = 0;
    if (!priorClicks.is_null()) {
        if (!priorClicks.is_array() || priorClicks.empty() || priorClicks.size() >= labels.size())
            return stop("Invalid Calculator checkpoint.");
        for (size_t i = 0; i < priorClicks.size(); ++i)
            if (priorClicks.at(i) != labels[i]) return stop("Inconsistent Calculator checkpoint.");
        clicked = priorClicks;
        labels.erase(labels.begin(), labels.begin() + clicked.size());
    }
    // Resolve every distinct button before the first click. The worker
    // independently rechecks window identity, hit target and user input.
    std::map<std::string, std::string> refs;
    for (const auto& label : labels) {
        if (refs.count(label)) continue;
        const auto page = dispatch({{"operation", "controls"}, {"app", "Calculator"}, {"query", label}});
        if (auto pause = interrupted(page); !pause.is_null()) return pause;
        if (page.value("app", "") != app || page.contains("more") || page.contains("error") ||
            !page.contains("results") || !page.at("results").is_array()) return stop("Cannot inspect " + label + ".");
        for (const auto& row : page.at("results")) {
            if (row.value("name", "") != label) continue;
            const auto ref = row.value("address", "");
            const auto properties = row.value("properties", json::object());
            if (refs.count(label) || properties.value("role", "") != "button" ||
                !properties.value("enabled", false) || !row.contains("actions") ||
                std::find(row.at("actions").begin(), row.at("actions").end(), "click") == row.at("actions").end() ||
                !std::regex_match(ref, std::regex(label + R"( \[[a-f0-9]{12}\])")))
                return stop("No unique clickable " + label + " button.");
            refs[label] = ref;
        }
        if (!refs.count(label)) return stop("Missing " + label + " button.");
    }
    // Resolve the remaining references first. Compare the live expression
    // as late as possible, immediately before the first resumed click.
    if (!priorClicks.is_null()) {
        key = clicked.size() - (clear ? 1 : 0);
        const auto prefix = expression.substr(0, key);
        const auto split = prefix.find_first_of("*/+-");
        std::string pending;
        operand = prefix;
        if (split != std::string::npos) {
            const char op = prefix[split];
            pending = "Expression is " + prefix.substr(0, split) + " " +
                      (op == '*' ? "×" : op == '/' ? "÷" : op == '-' ? "−" : "+");
            operand = prefix.substr(split + 1);
        }
        const auto expected = operand.empty() ? (prefix.empty() ? "0" : prefix.substr(0, split)) : operand;
        const auto live = dispatch({{"operation", "controls"}, {"app", "Calculator"}, {"query", "Display"}});
        if (auto pause = interrupted(live); !pause.is_null()) return pause;
        auto normalized = [&](const char* field) {
            if (!live.contains(field) || !live.at(field).is_string()) return std::string("?");
            auto value = live.at(field).get<std::string>();
            value.erase(std::remove(value.begin(), value.end(), ','), value.end());
            return value;
        };
        if (live.contains("error") || live.value("app", "") != app ||
            normalized("calculator_display") != "Display is " + expected ||
            normalized("calculator_expression") != pending)
            return {{"status", "error"}, {"error", kCalculatorCheckpointMismatch}, {"confirmed_clicks", clicked}};
    }
    std::string display;
    for (const auto& label : labels) {
        const auto& ref = refs.at(label);
        const auto result = dispatch({{"operation", "click"}, {"app", app}, {"control", ref}});
        if (auto pause = interrupted(result); !pause.is_null()) return pause;
        if (!result.value("confirmed", false) || result.value("address", "") != ref || result.contains("error"))
            return stop("Unconfirmed " + label + " click.");
        clicked.push_back(label);
        auto changes = result.value("changed", json::array());
        // Clear on zero and Equals on an identity operation can leave the
        // display unchanged. Only use the worker's fresh, same-window read.
        if ((label == "Clear" || label == "Equals") && result.contains("calculator_display")) {
            const auto& displayNow = result.at("calculator_display");
            for (const auto& change : changes) {
                if (change.is_string() && change.get_ref<const std::string&>().rfind("Display is ", 0) == 0 &&
                    change != displayNow) return stop("Conflicting Calculator display.");
            }
            if (std::find(changes.begin(), changes.end(), displayNow) == changes.end())
                changes.push_back(displayNow);
        }
        if (label != "Equals") {
            std::string expected;
            if (label == "Clear") {
                expected = "Display is 0";
            } else {
                const char button = expression.at(key++);
                if (button >= '0' && button <= '9') {
                    operand += button;
                    expected = "Display is " + operand;
                } else {
                    const char* symbol = button == '*' ? "×" : button == '/' ? "÷" : button == '-' ? "−" : "+";
                    expected = "Expression is " + operand + " " + symbol;
                    operand.clear();
                }
            }
            bool matched = false;
            for (const auto& change : changes) {
                if (!change.is_string()) continue;
                auto value = change.get<std::string>();
                value.erase(std::remove(value.begin(), value.end(), ','), value.end());
                // Standard Calculator exposes this localized accessibility
                // label for subtraction, even though the button shows −.
                if (value == expected || (label == "Minus" && value == "Expression is " +
                        expression.substr(0, key - 1) + " Minus (")) matched = true;
            }
            if (!matched) return stop("Unexpected Calculator state after " + label + ".");
        }
        if (label == "Equals") {
            static const std::regex number(R"(Display is (-?[0-9][0-9,]*(?:\.[0-9]+)?))");
            for (const auto& change : changes) {
                if (!change.is_string()) continue;
                std::smatch match;
                const auto& value = change.get_ref<const std::string&>();
                if (std::regex_match(value, match, number)) {
                    if (!display.empty()) return stop("Ambiguous Calculator display.");
                    display = match.str(1);
                }
            }
        }
    }
    if (display.empty()) return stop("Could not verify the result on the display.");
    return {{"confirmed", true}, {"app", app}, {"expression", expression},
            {"display", display}, {"confirmed_clicks", clicked}};
}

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

bool managedFlightSearchAvailable(const ComputerUseHost& host) {
    if (!host.windows) return false;
    const auto root = host.env("ProgramFiles");
    return !root.empty() && host.isFile((fs::u8path(root) / "Google/Chrome/Application/chrome.exe").u8string());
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

bool needsGridObservation(const json& args, const std::string& request) {
    // Both operations replace the page. A button from before a refresh
    // cannot be used, even when the route and dates remain the same.
    const auto op = args.value("operation", "");
    if (!((op == "open" && detail::lowerAscii(args.value("query", "")) == "google flights") ||
          (op == "refresh" && args.value("app", "") == "app:managedchrome"))) return false;
    const auto text = detail::lowerAscii(request);
    return text.find("date grid") != std::string::npos ||
           (text.find("grid") != std::string::npos && requestedStayNights(text));
}

bool gridButton(const std::string& ref) {
    static const std::regex button(R"(Date grid \[[0-9a-f]{12}\])");
    return std::regex_match(ref, button);
}

std::string pendingQuoteReview(const std::string& answer, const json& page) {
    if (!page.contains("flight_search") || page.contains("compared_listings") ||
        page.contains("error") || page.contains("observation_error")) return {};
    const auto& search = page.at("flight_search");
    if (!search.contains("cheapest_pending") || search.at("cheapest_pending") != true ||
        !search.contains("results_status") || search.at("results_status") != "loaded" ||
        !search.contains("lowest_listed_round_trip_usd")) return {};
    const auto& fare = search.at("lowest_listed_round_trip_usd");
    if (!fare.is_number_integer() || fare <= 0 || fare > 999999) return {};
    static const std::regex money(R"((?:\$\s*|\bUSD\s*)(\d[\d,]*)(?:\.\d+)?|\b(\d[\d,]*)\s+(?:dollars?|USD)\b)",
                                  std::regex::icase);
    for (std::sregex_iterator it(answer.begin(), answer.end(), money), end; it != end; ++it) {
        auto amount = it->str(1) + it->str(2);
        amount.erase(std::remove(amount.begin(), amount.end(), ','), amount.end());
        if (amount != fare.dump())
            return "The current trip's only verified listing starts at $" + fare.dump() +
                ". Cheapest is still loading. Report just this trip and no price for that tab. Do not click again.";
    }
    return {};
}

std::string fareComparisonReview(const std::string& answer) {
    if (answer.size() > 1024 || answer.find('$') == std::string::npos) return {};
    auto text = detail::lowerAscii(answer);
    text.erase(std::remove(text.begin(), text.end(), '*'), text.end());
    // Require a named winner and two unambiguous, same-month date ranges.
    // Avoid inferring prices from savings, taxes, advertised fares or prose order.
    static const std::string range =
        R"(\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?) +([1-9]|[12]\d|3[01]) *(?:-|–|—|to) *([1-9]|[12]\d|3[01])\b)";
    static const std::regex winner(range + R"( (?:is|was) (?:the )?(?:cheaper|less expensive)\b)");
    static const std::regex priced(range + R"((?: (?:is|was|costs?)| *[:—–-]) *\$([1-9]\d{0,5})(?!\d|[.,]\d))");
    std::smatch claim;
    if (!std::regex_search(text, claim, winner) || std::count(text.begin(), text.end(), '$') != 2) return {};
    auto key = [](const std::smatch& m) { return m.str(1).substr(0, 3) + " " + m.str(2) + "-" + m.str(3); };
    int chosen = 0, other = 0;
    for (std::sregex_iterator it(text.begin(), text.end(), priced), end; it != end; ++it) {
        if (std::stoi(it->str(2)) >= std::stoi(it->str(3))) return {};
        (key(*it) == key(claim) ? chosen : other) = std::stoi(it->str(4));
    }
    if (!chosen || !other || chosen < other) return {};
    const auto math = chosen == other ? "The two quoted prices are equal."
        : "$" + std::to_string(other) + " is $" + std::to_string(chosen - other) +
          " less than $" + std::to_string(chosen) + ".";
    return math + " Your cheaper date range contradicts the prices you quoted. Check both dates against "
                  "the observed listings and correct the comparison. Distinguish earlier observations from fresh ones.";
}

bool listingDayArrow(const std::string& direction) {
    return direction == "Departure next day arrow" || direction == "Departure previous day arrow" ||
           direction == "Return next day arrow" || direction == "Return previous day arrow";
}

std::string gridArrowReference(const json& page, const std::string& direction) {
    if (!page.contains("app") || page.at("app") != "app:managedchrome" ||
        page.contains("error") || page.contains("not_granted") || page.contains("more") ||
        page.contains("observation_error") || page.contains("lookup_only") ||
        !page.contains("results") || !page.at("results").is_array()) return {};
    if (listingDayArrow(direction) || direction == "Date grid") {
        if (page.contains("status") || page.contains("calendar") || !page.contains("flight_search")) return {};
        const auto& search = page.at("flight_search");
        if (!search.contains("results_status") || search.at("results_status") != "loaded" ||
            !search.contains("dates_iso") || !search.at("dates_iso").is_array() ||
            search.at("dates_iso").size() != 2) return {};
    } else {
        if (direction != "Cancel" && direction != "Scroll left" && direction != "Scroll right" &&
            direction != "Scroll up" && direction != "Scroll down") return {};
        if (!page.contains("calendar") && !(page.contains("status") && page.at("status") == "loading" &&
                                           page.contains("visible_date_ranges"))) return {};
    }
    static const std::regex suffix(R"( \[[0-9a-f]{12}\])");
    std::string found;
    for (const auto& row : page.at("results")) {
        if (!row.contains("address") || !row.at("address").is_string()) continue;
        const auto& address = row.at("address").get_ref<const std::string&>();
        if (address.rfind(direction + " ", 0) != 0) continue;
        if (!found.empty() || !std::regex_match(address.substr(direction.size()), suffix) ||
            !row.contains("actions") || !row.at("actions").is_array()) return {};
        const auto& actions = row.at("actions");
        if (std::find(actions.begin(), actions.end(), "click") == actions.end()) return {};
        found = address;
    }
    return found;
}

std::string gridFareQuery(const json& page, const std::string& label) {
    if (label.size() > 48 || !page.contains("app") || page.at("app") != "app:managedchrome" ||
        page.contains("error") || page.contains("not_granted") || page.contains("observation_error") ||
        page.contains("status") || page.contains("lookup_only") || !page.contains("calendar")) return {};
    const auto& grid = page.at("calendar");
    if (grid.contains("partial") || !grid.contains("lowest_first") || !grid.at("lowest_first").is_array()) return {};
    static const std::regex fare(R"(\$[1-9]\d{0,5}, ([A-Z][a-z]{2} [1-9]\d? to [A-Z][a-z]{2} [1-9]\d?))");
    std::smatch match;
    if (!std::regex_match(label, match, fare)) return {};
    const auto pair = match.str(1);
    if (grid.contains("selected") && grid.at("selected") == pair) return {};
    const auto& cells = grid.at("lowest_first");
    return std::count(cells.begin(), cells.end(), label) == 1 ? pair : std::string{};
}

std::string gridFareReference(const json& page, const std::string& label) {
    const auto pair = gridFareQuery(page, label);
    if (pair.empty() || page.contains("more") || !page.contains("results") ||
        !page.at("results").is_array() || page.at("results").size() != 1) return {};
    const auto& row = page.at("results").front();
    if (!row.contains("address") || !row.at("address").is_string() ||
        !row.contains("actions") || !row.at("actions").is_array() ||
        (row.contains("selected") && row.at("selected") != false)) return {};
    const auto& actions = row.at("actions");
    if (std::find(actions.begin(), actions.end(), "click") == actions.end()) return {};
    const auto& ref = row.at("address").get_ref<const std::string&>();
    static const std::regex button(R"(\$([1-9]\d{0,5}|[1-9]\d{0,2},\d{3}), (?:(?:cheapest|low|high) price, )?([A-Z][a-z]{2} [1-9]\d? to [A-Z][a-z]{2} [1-9]\d?) \[[0-9a-f]{12}\])");
    std::smatch match;
    if (!std::regex_match(ref, match, button) || match.str(2) != pair) return {};
    auto price = match.str(1);
    price.erase(std::remove(price.begin(), price.end(), ','), price.end());
    return "$" + price + ", " + pair == label ? ref : std::string{};
}

bool asksForCheapestTab(const std::string& request) {
    static const std::regex tab(R"(\bcheapest["']? +tab\b|\btab (?:marked|called|named) ["']?cheapest\b)");
    return request.size() <= 1024 && std::regex_search(detail::lowerAscii(request), tab);
}

bool baggageDismissal(const json& cancelResult, const json& current, const std::string& control) {
    static const std::regex cancel(R"(Cancel \[[a-f0-9]{12}\])");
    static const std::regex close(R"(Close dialog \[[a-f0-9]{12}\])");
    if (!std::regex_match(control, close) || !cancelResult.contains("address") ||
        !cancelResult.at("address").is_string() ||
        !std::regex_match(cancelResult.at("address").get_ref<const std::string&>(), cancel) ||
        !cancelResult.contains("confirmed") || cancelResult.at("confirmed") != true ||
        !cancelResult.contains("bags_dialog") || cancelResult.at("bags_dialog") != true) return false;
    // Cancel can return the button itself, or the next read can issue a
    // replacement address. Neither observation may contain other buttons.
    for (const auto* page : {&cancelResult, &current}) {
        if (!page->contains("app") || page->at("app") != "app:managedchrome" ||
            page->contains("error") || page->contains("more") || page->contains("not_granted") ||
            page->contains("observation_error") || page->contains("lookup_only") ||
            !page->contains("results")) return false;
        const auto& rows = page->at("results");
        if (!rows.is_array() || rows.size() != 1 || !rows[0].contains("actions") ||
            rows[0].at("actions") != json::array({"click"}) || !rows[0].contains("address") ||
            !rows[0].at("address").is_string() ||
            !std::regex_match(rows[0].at("address").get_ref<const std::string&>(), close)) return false;
    }
    return current.at("results")[0].at("address") == control;
}

bool completeFlightLookup(const std::string& request, const json& result) {
    if (!asksForCheapestTab(request) || !result.contains("app") ||
        result.at("app") != "app:managedchrome" || !result.contains("confirmed") ||
        result.at("confirmed") != true || result.contains("reused") || result.contains("error") ||
        !result.contains("flight_search")) return false;
    // Only a simple listed-price and tab lookup is complete. Leave itinerary
    // details, filters, comparisons and other work available to the model.
    const auto text = detail::lowerAscii(request);
    static const std::regex more(R"(\b(airlines?|carriers?|times?|nonstop|direct|stops?|bags?|baggage|layovers?|duration|earliest|latest|compare|also|then|if|grid|calendar|flexible|details?|links?|save|send|share|screenshot|schedule)\b)");
    if (text.find("listed") == std::string::npos || std::regex_search(text, more)) return false;
    return observedListingAndTab(result);
}

bool observedListingAndTab(const json& result) {
    if (!result.contains("flight_search") || result.contains("error") || result.contains("observation_error") ||
        result.contains("status") || result.contains("calendar_status") || result.contains("calendar")) return false;
    const auto& s = result.at("flight_search");
    if (!s.contains("results_status") || s.at("results_status") != "loaded" ||
        !s.contains("dates_iso") || !s.at("dates_iso").is_array() || s.at("dates_iso").size() != 2) return false;
    const auto& dates = s.at("dates_iso");
    if (!dates[0].is_string() || !dates[1].is_string() || dates[0] >= dates[1]) return false;
    auto price = [&](const char* key) {
        return s.contains(key) && s.at(key).is_number_integer() && s.at(key) > 0 && s.at(key) <= 999999;
    };
    if (!price("lowest_listed_round_trip_usd")) return false;
    // On open the worker already sampled a loading tab several times.
    // The model can report that state without polling the same pending label.
    if (s.contains("cheapest_pending") && s.at("cheapest_pending") == true)
        return !s.contains("cheapest_tab_from_usd") && !s.contains("cheapest_matches_listing");
    return price("cheapest_tab_from_usd") ||
           (s.contains("cheapest_matches_listing") && s.at("cheapest_matches_listing") == true);
}

std::string failedFlightTabAnswer(const json& action, const json& observation) {
    if (!action.is_object() || !observation.is_object() ||
        !action.contains("app") || action.at("app") != "app:managedchrome" ||
        !action.contains("operation") ||
        (action.at("operation") != "select" && action.at("operation") != "click") ||
        !action.contains("control") || !action.at("control").is_string() ||
        action.at("control").get_ref<const std::string&>().rfind("Cheapest from ", 0) != 0 ||
        !observation.contains("app") || observation.at("app") != "app:managedchrome" ||
        !observation.contains("flight_search")) return {};
    const auto& search = observation.at("flight_search");
    if (!search.contains("results_status") || search.at("results_status") != "error") return {};
    return "Google Flights showed a search error when I tried to check the Cheapest tab. "
           "I couldn't verify a cheaper listing. I can refresh the search once and check again.";
}

std::string comparedListingAnswer(const std::string& request, const json& result) {
    if (!result.is_object() || result.contains("error") || result.contains("observation_error") ||
        request.size() > 512 || asksForCheapestTab(request)) return {};
    const bool grid = result.contains("calendar") && result.contains("app") &&
                      result.at("app") == "app:managedchrome";
    if (!grid && (!result.contains("compared_listings") || !result.contains("confirmed") ||
                  result.at("confirmed") != true)) return {};
    // Only finish a direct price comparison. Leave follow-up actions, other
    // constraints, or a larger set of alternatives to the normal agent loop.
    const auto text = detail::lowerAscii(request);
    static const std::regex question(R"(\b(cheaper|less expensive|costs? less)\b)");
    static const std::regex more(R"(\b(then|also|after|nonstop|direct|bags?|baggage|airlines?|times?|hours?|nights?|save|write|send|schedule|restore|reset|reopen|switch back|change back|leave|select|choose|book(?! anything))\b)");
    static const std::regex keepCheaper(R"(\b(?:leave|keep) (?:the )?(?:cheaper|less expensive) (?:trip|option|flight|one) open\b)");
    static const std::regex negate(R"(\b(?:don't|do not|never|without|dont|not) (?:leave|keep)\b)");
    const bool keep = !grid && std::regex_search(text, keepCheaper) && !std::regex_search(text, negate);
    const auto task = keep ? std::regex_replace(text, keepCheaper, "") : text;
    if (!std::regex_search(text, question) || std::regex_search(task, more)) return {};
    static const std::regex date(R"(\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?) +([0-3]?\d)(?:st|nd|rd|th)?\b)");
    std::vector<std::string> named;
    for (std::sregex_iterator it(text.begin(), text.end(), date), end; it != end; ++it) {
        named.push_back(it->str(1).substr(0, 3) + " " + std::to_string(std::stoi(it->str(2))));
        // Spoken alternatives often omit the second month ("June 8 or 9").
        if (keep) {
            static const std::regex alternative(R"(^,? +(?:or|versus|vs\.?) +([0-3]?\d)(?:st|nd|rd|th)?\b)");
            const auto rest = it->suffix().str();
            std::smatch day;
            if (std::regex_search(rest, day, alternative))
                named.push_back(it->str(1).substr(0, 3) + " " + std::to_string(std::stoi(day.str(1))));
        }
    }
    if (keep && named.size() == 3) {
        static const std::regex returningFirst(R"(\b(?:returning|coming back|return(?: date)?) (?:on )?$)");
        std::smatch first;
        if (std::regex_search(text, first, date) && std::regex_search(first.prefix().str(), returningFirst))
            std::rotate(named.begin(), named.begin() + 1, named.end());
    }
    if (named.size() != 3 || named[0] == named[1]) return {};
    static const std::regex year(R"(\b20\d\d\b)");
    static const char* months[] = {"Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"};
    static const char* weekdays[] = {"Sunday","Monday","Tuesday","Wednesday","Thursday","Friday","Saturday"};
    static const std::regex iso(R"(20\d\d-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01]))");
    struct Fare { std::string day; int price; };
    Fare fares[2];
    std::string returning;
    bool pending = false, advertised = false;
    if (grid) {
        // The two cells are enough evidence. Clicking one would change the
        // selection and can hit an overlay while Chrome repaints the grid.
        const auto& calendar = result.at("calendar");
        if (!calendar.contains("lowest_first") || !calendar.at("lowest_first").is_array() ||
            !calendar.contains("weekday_headers") || !calendar.at("weekday_headers").is_object() ||
            result.contains("not_granted")) return {};
        static const std::regex action(R"(\b(click|apply|open|close|navigate|refresh|change|move|check|verify|confirm|select|purchase|reserve)\b)");
        static const std::regex fallback(R"(\bif (?:the )?(?:date )?(?:grid|calendar) (?:is stuck|stays blank|fails|does not load|won.t load)\b[^.!?]*)");
        static const std::regex readGrid(R"(\bcheck (?:the |this )?(?:current |open )?(?:google flights )?date grid\b)");
        if (std::regex_search(std::regex_replace(std::regex_replace(text, fallback, ""), readGrid, ""), action)) return {};
        for (std::sregex_iterator it(text.begin(), text.end(), year), end; it != end; ++it)
            if (!calendar.contains("year") || calendar.at("year") != std::stoi(it->str())) return {};
        const auto& headers = calendar.at("weekday_headers");
        static const std::regex cell(R"(\$([1-9]\d{0,5}), ([A-Z][a-z]{2} [1-9]\d?) to ([A-Z][a-z]{2} [1-9]\d?))");
        for (const auto& label : calendar.at("lowest_first")) {
            std::smatch match;
            if (!label.is_string() || !std::regex_match(label.get_ref<const std::string&>(), match, cell)) return {};
            if (detail::lowerAscii(match.str(3)) != named[2]) continue;
            const auto from = match.str(2);
            const auto it = std::find(named.begin(), named.begin()+2, detail::lowerAscii(from));
            if (it == named.begin()+2) continue;
            auto& fare = fares[it - named.begin()];
            if (!fare.day.empty() || !headers.contains(from)) return {};
            for (const auto* day : weekdays) {
                if (headers.at(from) == std::string(day, 3)) fare.day = std::string(day) + ", " + from;
            }
            if (fare.day.empty()) return {};
            fare.price = std::stoi(match.str(1));
            returning = match.str(3);
        }
        if (fares[0].day.empty() || fares[1].day.empty()) return {};
    } else {
        const auto& rows = result.at("compared_listings");
        if (!rows.is_array() || rows.size() != 2) return {};
        for (size_t i = 0; i < 2; ++i) {
            const auto& row = rows[i];
            if (!row.contains("dates_iso") || !row.contains("lowest_listed_round_trip_usd")) return {};
            const auto& dates = row.at("dates_iso");
            const auto& price = row.at("lowest_listed_round_trip_usd");
            if (!dates.is_array() || dates.size() != 2 || !price.is_number_integer() ||
                price <= 0 || price > 999999 || dates[0] >= dates[1] || dates[1] != rows[0]["dates_iso"][1]) return {};
            fares[i].price = price.get<int>();
            if (row.contains("cheapest_pending") && row.at("cheapest_pending") == true) pending = true;
            if (row.contains("cheapest_tab_from_usd")) {
                const auto& teaser = row.at("cheapest_tab_from_usd");
                if (!teaser.is_number_integer() || teaser <= 0 || teaser >= price) return {};
                advertised = true;
            }
            for (size_t j = 0; j < 2; ++j) {
                if (!dates[j].is_string()) return {};
                const auto& value = dates[j].get_ref<const std::string&>();
                if (!std::regex_match(value, iso)) return {};
                for (std::sregex_iterator it(text.begin(), text.end(), year), end; it != end; ++it)
                    if (value.compare(0, 4, it->str()) != 0) return {};
                const int month = std::stoi(value.substr(5, 2)) - 1, day = std::stoi(value.substr(8));
                std::tm d{};
                d.tm_year = std::stoi(value.substr(0, 4)) - 1900;
                d.tm_mon = month;
                d.tm_mday = day;
                d.tm_hour = 12;
                d.tm_isdst = -1;
                if (std::mktime(&d) == -1 || d.tm_mon != month) return {};
                const auto label = std::string(months[month]) + " " + std::to_string(day);
                if (j == 1) {
                    if (named[2] != detail::lowerAscii(label)) return {};
                    returning = label;
                } else {
                    const auto match = std::find(named.begin(), named.begin() + 2, detail::lowerAscii(label));
                    if (match == named.begin() + 2) return {};
                    match->clear();
                    fares[i].day = std::string(weekdays[d.tm_wday]) + ", " + label;
                }
            }
        }
    }
    static const std::regex spokenDay(R"(\b(sunday|monday|tuesday|wednesday|thursday|friday|saturday),? +([a-z]{3})[a-z]* +([0-3]?\d)(?:st|nd|rd|th)?\b)");
    for (std::sregex_iterator it(text.begin(), text.end(), spokenDay), end; it != end; ++it) {
        const auto label = it->str(2) + " " + std::to_string(std::stoi(it->str(3)));
        for (const auto& fare : fares) {
            const auto actual = detail::lowerAscii(fare.day);
            if (actual.substr(actual.find(", ") + 2) == label && actual != it->str(1) + ", " + label) return {};
        }
    }
    if (keep) {
        // Stop on the verified listing itself. A second navigation could
        // undo the requested end state even after a correct comparison.
        if (!result.contains("flight_search") || fares[1].price >= fares[0].price) return {};
        const auto& active = result.at("flight_search");
        const auto& last = result.at("compared_listings")[1];
        if (!active.contains("results_status") || active.at("results_status") != "loaded" ||
            !active.contains("dates_iso") || active.at("dates_iso") != last.at("dates_iso") ||
            !active.contains("lowest_listed_round_trip_usd") ||
            active.at("lowest_listed_round_trip_usd") != fares[1].price) return {};
    }
    if (fares[1].price < fares[0].price) std::swap(fares[0], fares[1]);
    const auto& low = fares[0];
    const auto& high = fares[1];
    const auto amount = "$" + std::to_string(low.price);
    const auto answer = low.price == high.price
        ? low.day + " and " + high.day + " both cost " + amount
        : low.day + " is $" + std::to_string(high.price - low.price) + " cheaper. It's " + amount +
          " versus $" + std::to_string(high.price) + " for " + high.day;
    const auto scope = advertised || pending ? "Among the visible listings, " : "";
    const auto caveat = advertised ? " The Cheapest tab advertised a lower fare I couldn't verify."
                      : pending ? " The Cheapest tab was still loading." : "";
    return scope + answer + (grid ? ". Both grid fares return " : ". Both round-trip listings return ") +
           returning + "." + caveat + (keep ? " I left the cheaper trip open." : "");
}

std::string openedGridAnswer(const std::string& request, const json& args, const json& result) {
    if (request.size() > 512 || args.value("operation", "") != "click" ||
        args.value("app", "") != "app:managedchrome" || !gridButton(args.value("control", "")) ||
        !result.contains("confirmed") || result.at("confirmed") != true ||
        result.contains("error") || result.contains("observation_error") ||
        result.contains("not_granted") || !result.contains("calendar")) return {};
    // A comparison or a second task needs the normal model turn. A simple
    // view request doesn't need the model to infer stays from dozens of fares.
    const auto text = detail::lowerAscii(request);
    static const std::regex extra(R"([?]|\b(what|when|which|how|why|tell|list|report|read|find|look|compare|check|costs?|save|fares?|prices?|cheap\w*|lowest|best|nights?|stays?|nearby|alternatives?|also|refresh|reload|scroll|summarize)\b)");
    if (text.find("date grid") == std::string::npos || std::regex_search(text, extra)) return {};
    const auto& grid = result.at("calendar");
    if (!grid.contains("selected") || !grid.at("selected").is_string() ||
        !grid.contains("lowest_first") || !grid.at("lowest_first").is_array()) return {};
    const auto pair = grid.at("selected").get<std::string>();
    static const std::string day = R"((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) (?:[1-9]|[12]\d|3[01]))";
    static const std::regex dates(day + " to " + day);
    if (pair.size() > 20 || !std::regex_match(pair, dates)) return {};
    std::string price;
    static const std::regex usd(R"(\$[1-9]\d{0,5})");
    for (const auto& row : grid.at("lowest_first")) {
        if (!row.is_string()) continue;
        const auto& label = row.get_ref<const std::string&>();
        const auto split = label.find(", ");
        if (split == std::string::npos || label.substr(split + 2) != pair) continue;
        if (!price.empty() || split > 7) return {};
        price = label.substr(0, split);
        if (!std::regex_match(price, usd)) return {};
    }
    if (price.empty()) return {};
    return "The date grid is open. The selected round trip, " + pair + ", is listed at " + price + "." +
           (grid.contains("partial") ? " Some prices are still loading." : "");
}

// A read invalidates all old button addresses. If the model checks the
// pending grid again, resolve the previous suggestion against this read.
bool refreshGridSuggestion(const json& previous, const json& args, json& current) {
    if (!previous.is_object() || !previous.contains("suggested_click") ||
        !previous.value("confirmed", false) || previous.value("calendar_status", "") != "loading" ||
        !previous.contains("visible_date_ranges") || previous.contains("calendar") ||
        previous.contains("error") || previous.contains("observation_error") ||
        !args.is_object() || args.value("operation", "") != "controls" ||
        pendingGridAnswer(args, current, false).empty() ||
        previous.at("visible_date_ranges") != current.at("visible_date_ranges")) return false;
    const auto& action = previous.at("suggested_click");
    if (!action.is_object() || action.value("operation", "") != "click" ||
        action.value("app", "") != "app:managedchrome" || !action.contains("control") ||
        !action.at("control").is_string()) return false;
    static const std::regex button(R"((Scroll left|Scroll right|Scroll up|Scroll down|Cancel) \[[0-9a-f]{12}\])");
    std::smatch match;
    if (!std::regex_match(action.at("control").get_ref<const std::string&>(), match, button)) return false;
    const auto fresh = gridArrowReference(current, match[1]);
    if (fresh.empty()) return false;
    current["suggested_click"] = {{"operation", "click"}, {"app", "app:managedchrome"}, {"control", fresh}};
    current["note"] = "The same dates still have no prices. Use this fresh suggested_click now. "
                      "Do not repeat the lookup or change the trip.";
    current.erase("results");
    current.erase("total");
    return true;
}

bool repeatedPendingGrid(const json& previousArgs, const json& previous,
                         const json& args, const json& current) {
    return previousArgs.is_object() && args.is_object() &&
        previousArgs.value("operation", "") == "controls" && args.value("operation", "") == "controls" &&
        !pendingGridAnswer(previousArgs, previous, false).empty() &&
        !pendingGridAnswer(args, current, false).empty() &&
        previous.at("visible_date_ranges") == current.at("visible_date_ranges");
}

std::string pendingGridAnswer(const json& args, const json& result, bool refreshed) {
    if (!result.is_object() || result.contains("error") || result.contains("observation_error") ||
        result.contains("calendar") || !result.contains("visible_date_ranges")) return {};
    const auto operation = args.value("operation", "");
    const bool read = operation == "controls" && !refreshed &&
        args.value("app", "") == "app:managedchrome" && result.value("app", "") == "app:managedchrome" &&
        result.value("status", "") == "loading";
    const bool centered = result.value("axis", "") == "departure" &&
        args.value("control", "").rfind("Scroll left [", 0) == 0;
    const bool exhausted = result.value("grid_recovery_exhausted", false) &&
        args.value("app", "") == "app:managedchrome" && result.value("app", "") == "app:managedchrome" &&
        args.value("control", "") == result.value("address", "") &&
        (centered || (result.value("axis", "") == "return" && args.value("control", "").rfind("Scroll down [", 0) == 0));
    if (!read && (operation != "click" || !result.value("confirmed", false) ||
        result.value("calendar_status", "") != "loading" || (!exhausted && !gridButton(args.value("control", ""))))) return {};
    const auto& ranges = result.at("visible_date_ranges");
    if (!ranges.is_object()) return {};
    // The worker reads these labels from Chrome. Only speak validated dates.
    static const std::string day = R"((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) (?:[1-9]|[12]\d|3[01]))";
    static const std::regex range(day + " to " + day);
    for (const auto* key : {"departures", "returns"}) {
        if (!ranges.contains(key) || !ranges.at(key).is_string() ||
            !std::regex_match(ranges.at(key).get_ref<const std::string&>(), range)) return {};
    }
    if (exhausted && centered)
        return "Google Flights shows departures from " + ranges.at("departures").get<std::string>() +
               " and returns from " + ranges.at("returns").get<std::string>() +
               ". Prices are still loading, so I couldn't compare fares. I left the grid open.";
    if (exhausted) return "Google Flights still hasn't shown prices after I reopened and scrolled the date grid. "
                          "I couldn't verify the cheapest trip. I left the grid open and the trip dates unchanged.";
    if (read) return "Calendar prices are still loading. I couldn't verify any priced trips yet. I left the grid open.";
    return std::string(refreshed ? "I refreshed the search and reopened the date grid. " : "The date grid is open. ") +
           "Departures run from " + ranges.at("departures").get<std::string>() + " and returns from " +
           ranges.at("returns").get<std::string>() + ". Prices are still loading.";
}

namespace {
const std::string stayNumber = R"(([1-9][0-9]?|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen))";
// A restriction on desktop actions does not negate a stay length. Keep
// genuine duration exclusions such as "not five nights" intact.
std::string stayText(const std::string& request) {
    static const std::regex action(R"(\bdo not (?:change|click|scroll|move|select|book|refresh|close|apply)\b)");
    // Date flexibility does not relax a separately stated stay length.
    // Keep "around five nights" and "about four or five nights" ambiguous.
    static const std::regex dates(R"(\b(?:around|about) (?:these|those|the same|my|our|the original) (?:travel )?dates\b)");
    // "What about five-night trips?" introduces a follow-up. A second
    // "about" or another qualifier still makes the duration ambiguous.
    static const std::regex followUp(R"(^\s*(?:what|how) about\s+)");
    auto text = std::regex_replace(detail::lowerAscii(request), action, " ");
    text = std::regex_replace(text, followUp, " ");
    return std::regex_replace(text, dates, " ");
}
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
    const auto text = stayText(request);
    static const std::regex pair("\\b" + stayNumber + R"((?:[ -]+nights?|-)? +(or|and|vs\.?|versus) +)" +
                                 stayNumber + R"([ -]+nights?\b)");
    static const std::regex ambiguous(R"(\b(at least|at most|up to|more than|less than|fewer than|minimum|maximum|about|around|roughly|not(?! book\b)|except|between|longer|shorter)\b)");
    static const std::regex extra("\\b" + stayNumber + R"((?:[ -]+(nights?|or|and|to)\b|, *$))");
    std::smatch match;
    if (!std::regex_search(text, match, pair) || std::regex_search(text, ambiguous) ||
        std::regex_search(match.suffix().str(), extra)) return {};
    const int first = stayNumberValue(match[1]), second = stayNumberValue(match[3]);
    if (first == second) return {};
    // "Four nights instead of five? Compare four- and five-night fares."
    // Ignore a restatement only when both lengths agree with the comparison.
    auto prefix = match.prefix().str();
    static const std::regex instead("\\b" + stayNumber + " nights? instead of " + stayNumber +
                                    R"((?: nights?)?(?=[?.!,]|$))");
    std::smatch prior;
    if (std::regex_search(prefix, prior, instead)) {
        const int a = stayNumberValue(prior[1]), b = stayNumberValue(prior[2]);
        if (!((a == first && b == second) || (a == second && b == first))) return {};
        prefix.erase(prior.position(), prior.length());
    }
    if (std::regex_search(prefix, extra)) return {};
    return {first, second};
}

int requestedStayNights(const std::string& request) {
    if (request.size() > 1024) return 0;
    const auto text = stayText(request);
    static const std::regex length("\\b" + stayNumber + R"([ -]+nights?\b)");
    static const std::regex flexible(R"(\b(at least|at most|up to|more than|less than|fewer than|minimum|maximum|about|around|roughly|not(?! book\b)|except|or|between|longer|shorter|nights? instead of)\b|\d\s*(-|/|to|and)\s*\d+[ -]+nights?)");
    if (std::regex_search(text, flexible)) return 0;
    // A request can repeat the same stay in a follow-up clause, e.g.
    // "cheapest five-night trip, and how many 5-night options did you check?"
    int nights = 0;
    for (std::sregex_iterator it(text.begin(), text.end(), length), end; it != end; ++it) {
        const int value = stayNumberValue(it->str(1));
        if (nights && value != nights) return 0;
        nights = value;
    }
    return nights;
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
    grid["grid_matches_by_nights"] = grid.at("matches_by_nights");
    grid["matches_by_nights"] = counts;
    grid["visible_pairs"] = rows.size();
    grid["lowest_first"] = std::move(rows);
    grid["lowest_by_length"] = std::move(lowest);
}

bool keepCheaperTripOpen(const std::string& request) {
    if (request.empty() || request.size() > 512) return false;
    const auto text = detail::lowerAscii(request);
    static const std::regex travel(R"(\b(leaving|departing|departures?|flying|fly|returning|return (dates?|trip|flight)|com(e|ing) (back|home)|fares?|flights?|round trip)\b)");
    static const std::regex display(R"(\b((leave|keep) (the |whichever (is )?)?(cheaper|less expensive)( (one|option|trip|flight|itinerary|dates?))? open|open the (cheaper|less expensive) (one|option|trip|flight|itinerary))\b)");
    static const std::regex conflict(R"(\b((don't|dont|do not|never|without|not) +(leave|keep|open|close|dismiss|click|change|select|touch)\w*|read[- ]only|grid only|calendar only|(grid|calendar) open|scroll)\b)");
    return std::regex_search(text, travel) && std::regex_search(text, display) &&
           !std::regex_search(text, conflict);
}

bool guideGridComparison(const json& args, json& result, const std::string& request, int previousOpens) {
    if (args.value("operation", "") != "click" || args.value("app", "") != "app:managedchrome" ||
        !result.is_object() || !result.value("confirmed", false) || result.contains("calendar") ||
        result.contains("error") || result.contains("observation_error") || result.contains("not_granted") ||
        result.contains("lookup_only") || result.contains("status") || !requestedStayNights(request)) return false;
    const auto text = detail::lowerAscii(request);
    static const std::regex nearby(R"(\b(two|2) days? (either (side|way)|before and after)\b)");
    static const std::regex restricted(R"(\b(scroll|pan|move|only|just|listings?|refresh|reload|once|without|stay put|do not click|don't click|leave (the |it )?grid open|do not close|don't close)\b)");
    if (text.find("date grid") == std::string::npos || !std::regex_search(text, nearby) ||
        std::regex_search(text, restricted)) return false;
    const auto ref = args.value("control", "");
    if (ref.empty() || result.value("address", "") != ref) return false;
    static const std::regex cancel(R"(Cancel \[[a-f0-9]{12}\])");
    // Cancel may uncover a baggage popup. Closing it returns listing arrows
    // too, but changing dates would abandon the requested grid comparison.
    static const std::regex popup(R"(Close dialog \[[a-f0-9]{12}\])");
    const bool closed = std::regex_match(ref, cancel) &&
                        (result.value("grid_closed", false) || result.contains("flight_search"));
    const bool uncovered = std::regex_match(ref, popup) && result.contains("flight_search") &&
                           result.at("flight_search").is_object() &&
                           result.at("flight_search").value("results_status", "") == "loaded";
    if (previousOpens == 1 && (closed || uncovered) && !result.contains("bags_dialog")) {
        result.erase("results");
        result.erase("total");
        result["note"] = "Grid closed. Read controls query Date grid in app:managedchrome. Verify the same "
                         "trip and reopen the grid once. Keep dates fixed. This listing is not a grid price.";
        return true;
    }
    if (result.value("calendar_status", "") != "loading" || !result.contains("visible_date_ranges")) return false;
    // A centered seven-day grid can move one step on each axis while keeping
    // all five dates visible. Use only controls from the just-confirmed click.
    static const std::regex right(R"(Scroll right \[[a-f0-9]{12}\])");
    static const std::regex down(R"(Scroll down \[[a-f0-9]{12}\])");
    auto page = result;
    page["status"] = "loading";
    std::string direction;
    // A horizontal shift alone can leave the return rows unpopulated.
    // Try the other axis before discarding the current grid.
    static const std::regex up(R"(Scroll up \[[a-f0-9]{12}\])");
    static const std::regex left(R"(Scroll left \[[a-f0-9]{12}\])");
    if (gridButton(ref) && previousOpens == 0) direction = "Scroll left";
    else if (previousOpens == 1 && std::regex_match(ref, left) && result.value("axis", "") == "departure")
        direction = gridArrowReference(page, "Scroll up").empty() ? "Cancel" : "Scroll up";
    else if (previousOpens == 1 && std::regex_match(ref, up) && result.value("axis", "") == "return")
        direction = "Cancel";
    else if (gridButton(ref) && previousOpens == 1) direction = "Scroll right";
    else if (previousOpens == 2 && std::regex_match(ref, right) && result.value("axis", "") == "departure")
        direction = "Scroll down";
    else if (previousOpens == 2 && std::regex_match(ref, down) && result.value("axis", "") == "return") {
        result.erase("results");
        result.erase("total");
        result["grid_recovery_exhausted"] = true;
        result["note"] = "Still loading after reopening and moving both axes. Report incomplete grid coverage now. "
                         "Do not change dates or quote listings as grid prices.";
        return true;
    } else return false;
    const auto arrow = gridArrowReference(page, direction);
    if (arrow.empty()) return false;
    result["suggested_click"] = {{"operation", "click"}, {"app", "app:managedchrome"}, {"control", arrow}};
    result["note"] = direction == "Cancel"
        ? "No prices yet. Use suggested_click now to dismiss the loading grid, then reopen it once on the same trip."
        : "Use suggested_click once now to reveal nearby fares without changing the trip. Do not poll or close it.";
    result.erase("results");
    result.erase("total");
    return true;
}

static bool departureWindow(const std::string& text, std::smatch& match) {
    static const std::string month = R"((jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?))";
    static const std::string day = R"(([1-9]|[12]\d|3[01])(?:st|nd|rd|th)?\b)";
    // Dictation often supplies ordinals and omits a repeated month. "To"
    // could indicate the return date, so only accept an explicit through range.
    static const std::regex window(std::string(R"(\b(?:leave|leaving|depart|departing|fly out) )") +
        "(?:(one|two|three|[123]) days? either side of " + month + " " + day +
        "|" + month + " " + day + " through (?:" + month + " )?" + day + ")");
    static const std::regex conflict(R"(\b(not|never|except|exclude|avoid|can't|cannot|won't|instead|prefer|ideally|or|outside|also|all dates)\b)");
    return std::regex_search(text, match, window) && !std::regex_search(text, conflict) &&
           !std::regex_search(match.suffix().str(), window);
}

static bool shortDepartureRange(const std::smatch& match) {
    if (match[1].matched || (match[6].matched && match[4].str().substr(0, 3) != match[6].str().substr(0, 3)))
        return false;
    const int span = std::stoi(match[7]) - std::stoi(match[5]);
    return span >= 0 && span <= 6;
}

bool gridRangeComparison(const std::string& request) {
    if (request.size() > 512) return false;
    const auto text = detail::lowerAscii(request);
    static const std::regex listing(R"(\b(listings?|next day|previous day|day arrows?)\b)");
    std::smatch range;
    return text.find("grid") != std::string::npos && !std::regex_search(text, listing) &&
           requestedStayNights(request) && departureWindow(text, range) && shortDepartureRange(range);
}

// Calendar snapshots are useful while navigating, but replaying every
// transient matrix teaches the next turn stale prices and stale controls.
// Keep one historical observation per turn and every user-facing answer.
// Only drop intact, single-call pairs for successful grid reads and pans.
void compactGridHistory(json& messages, size_t liveResults) {
    bool previous = false, retained = false;
    std::vector<bool> skip(messages.size());
    for (size_t i = messages.size(); i-- > 1;) {
        auto& reply = messages[i];
        // Reviews and follow-ups may add another user message mid-turn.
        if (liveResults) {
            if (reply.value("role", "") == "tool") --liveResults;
            continue;
        }
        if (reply.value("role", "") == "user") {
            previous = true;
            retained = false;
            continue;
        }
        if (!previous || reply.value("role", "") != "tool" || reply.value("name", "") != "pc_app" ||
            !reply.contains("content") || !reply.at("content").is_string()) continue;
        const auto& assistant = messages[i - 1];
        if (assistant.value("role", "") != "assistant" || !assistant.contains("tool_calls") ||
            !assistant.at("tool_calls").is_array() || assistant.at("tool_calls").size() != 1) continue;
        const auto& call = assistant.at("tool_calls").front();
        if (!call.contains("function") || call.value("id", "").empty() ||
            call.at("id") != reply.value("tool_call_id", "")) continue;
        const auto& fn = call.at("function");
        if (fn.value("name", "") != "pc_app" || !fn.contains("arguments") || !fn.at("arguments").is_string()) continue;
        const auto args = json::parse(fn.at("arguments").get_ref<const std::string&>(), nullptr, false);
        if (!args.contains("app") || args.at("app") != "app:managedchrome" || !args.contains("operation")) continue;
        const auto page = json::parse(reply.at("content").get_ref<const std::string&>(), nullptr, false);
        if (!page.contains("calendar") || !page.at("calendar").is_object() ||
            page.contains("error") || page.contains("observation_error") || page.contains("not_granted") ||
            page.contains("applied") || (page.contains("app") && page.at("app") != "app:managedchrome")) continue;
        if (args.at("operation") == "click") {
            static const std::regex navigation(R"((?:Date grid|Scroll (?:right|left|up|down))(?: \[[0-9a-f]{12}\])?)");
            if (!page.contains("confirmed") || page.at("confirmed") != true || !args.contains("control") ||
                !args.at("control").is_string() ||
                !std::regex_match(args.at("control").get_ref<const std::string&>(), navigation)) continue;
        } else if (args.at("operation") != "controls") continue;

        const auto& grid = page.at("calendar");
        if (!grid.contains("lowest_first") || !grid.at("lowest_first").is_array()) continue;
        if (retained) {
            skip[i] = skip[i - 1] = true;
            continue;
        }
        retained = true;
        json old = {{"app", "app:managedchrome"}, {"historical", true}};
        for (const auto* key : {"nights", "selected", "year", "departure_window", "partial",
                                "unpriced_requested_departures", "lowest_first"})
            if (grid.contains(key)) old["calendar"][key] = grid.at(key);
        reply["content"] = old.dump();
    }
    if (std::none_of(skip.begin(), skip.end(), [](bool value) { return value; })) return;
    json projected = json::array();
    for (size_t i = 0; i < messages.size(); ++i)
        if (!skip[i]) projected.push_back(std::move(messages[i]));
    messages = std::move(projected);
}

// A fixed stay needs both axes. A partly painted week can have a visible
// heading but no fares anywhere in that row or column. Prefer the interior
// of the grid, keeping every requested pair in view once it enters.
bool guideTripWindow(const json& args, json& page, const std::string& request, bool continuing) {
    if (request.size() > 512 || !page.is_object() || args.value("app", "") != "app:managedchrome" ||
        page.value("app", "app:managedchrome") != "app:managedchrome" || page.contains("error") ||
        page.contains("observation_error") || page.contains("not_granted") || page.contains("lookup_only") ||
        page.contains("more") || page.contains("applied")) return false;
    const bool read = args.value("operation", "") == "controls";
    const auto control = args.value("control", "");
    if (!read && (args.value("operation", "") != "click" || !page.value("confirmed", false) ||
        control != page.value("address", "") || (!gridButton(control) && control.rfind("Scroll ", 0) != 0)))
        return false;
    const auto text = detail::lowerAscii(request);
    static const std::regex restricted(R"(\b(move|shift|scroll|pan|just|only|without|once|if|then|refresh|close|cancel|listings?|stay put|do not click|don't click|dont click|read[- ]only)\b)");
    std::smatch range;
    const int nights = requestedStayNights(request);
    // "What if we go later?" is a proposal, not a conditional action.
    // Keep any later "if" clause subject to the normal restriction.
    const auto instruction = text.rfind("what if ", 0) == 0 ? text.substr(8) : text;
    // A destination leaves the number of moves open. Match a standalone
    // imperative so negatives and explicit step instructions still opt out.
    static const std::regex destination(R"((^|[.?!] +)(?:please )?move (?:back )?to (?:those|these) dates(?=[.?!]| and |$))");
    const auto constraints = std::regex_replace(instruction, destination, " ", std::regex_constants::format_first_only);
    if (!nights || text.find("grid") == std::string::npos || std::regex_search(constraints, restricted) ||
        !departureWindow(text, range) || !shortDepartureRange(range)) return false;
    const int first = std::stoi(range[5]), last = std::stoi(range[7]);
    const auto month = range[4].str().substr(0, 3);
    // Avoid inferring a year at a month boundary. Leave other cases to the
    // normal grid reader, including the initial blank-grid reload strategy.
    const int limit = month == "feb" ? 28 : (month == "apr" || month == "jun" || month == "sep" || month == "nov") ? 30 : 31;
    if (last + nights > limit) return false;
    const bool priced = page.contains("calendar");
    if (!priced && ((!read && !continuing) || !page.contains("visible_date_ranges") ||
        page.value(read ? "status" : "calendar_status", "") != "loading")) return false;
    const auto& grid = page.at(priced ? "calendar" : "visible_date_ranges");
    if (!grid.is_object() || (priced && (grid.value("nights", 0) != nights ||
        grid.contains("departure_window") || (!grid.contains("offscreen_departure") &&
        !grid.contains("unpriced_requested_departures"))))) return false;
    auto label = [&](int day) { return month + " " + std::to_string(day); };
    auto startOf = [&](const char* key) {
        if (!grid.contains(key)) return 0;
        const auto& week = grid.at(key);
        for (int start = 1; start + 6 <= limit; ++start) {
            if (!priced) {
                if (week.is_string() && detail::lowerAscii(week.get_ref<const std::string&>()) ==
                    label(start) + " to " + label(start + 6)) return start;
                continue;
            }
            if (!week.is_array() || week.size() != 7) return 0;
            int i = 0;
            while (i < 7 && week[i].is_string() &&
                   detail::lowerAscii(week[i].get_ref<const std::string&>()) == label(start + i)) ++i;
            if (i == 7) return start;
        }
        return 0;
    };
    const int departure = startOf("departures"), back = startOf("returns");
    if (!departure || !back || departure > last || departure + 6 < first ||
        back > last + nights || back + 6 < first + nights) return false;
    auto delta = [&](int start, int offset, const char* missing) {
        const int lo = first + offset, hi = last + offset;
        if (lo < start) return -1;
        if (hi > start + 6) return 1;
        if (hi - lo > 4) return 0;
        auto blank = [&](int d) {
            if (!priced) return continuing;
            if (!grid.contains(missing) || !grid.at(missing).is_array()) return false;
            for (const auto& day : grid.at(missing))
                if (day.is_string() && detail::lowerAscii(day.get_ref<const std::string&>()) == label(d)) return true;
            return false;
        };
        if (lo == start && blank(lo)) return -1;
        if (hi == start + 6 && blank(hi)) return 1;
        return 0;
    };
    const int x = delta(departure, 0, "unpriced_departures");
    const int y = delta(back, nights, "unpriced_returns");
    if (!x && !y) return false;
    const std::string arrow = x ? (x < 0 ? "Scroll left" : "Scroll right") : (y < 0 ? "Scroll up" : "Scroll down");
    auto observation = page;
    if (!priced) observation["status"] = "loading";
    auto ref = gridArrowReference(observation, arrow);
    // A fully painted click may have no attached controls. The dispatcher
    // resolves a plain direction from a new controls read.
    if (ref.empty()) {
        if (page.contains("results") && !page.at("results").empty()) return false;
        ref = arrow;
    }
    page["suggested_click"] = {{"operation", "click"}, {"app", "app:managedchrome"}, {"control", ref}};
    page["window_axis"] = x ? "departure" : "return";
    // Both weeks cover the requested stays. One entire edge is still
    // unpriced, and a one-day pan keeps every requested pair in view.
    if (priced && first >= departure && last <= departure + 6 &&
        first + nights >= back && last + nights <= back + 6) {
        page["unpriced_edge"] = true;
        page["calendar"]["comparison"] = "One requested edge is still blank. Before answering, use "
                                         "suggested_click once to move it inside the grid. Compare the new prices.";
    }
    page["note"] = "Some requested trips are outside the priced area. Use suggested_click once now. "
                   "Follow fresh suggestions until all requested trips are visible. Keep selected dates unchanged.";
    page.erase("results");
    page.erase("total");
    return true;
}

void attachWindowArrow(json& result, const json& fresh) {
    // Never offer the reference consumed by the preceding click. Chrome
    // may also have moved between the click confirmation and the read.
    const auto& grid = result.at("calendar");
    auto& action = result.at("suggested_click");
    const auto ref = gridArrowReference(fresh, action.at("control").get<std::string>());
    if (!ref.empty() && fresh.contains("calendar") &&
        fresh.at("calendar").contains("departures") && fresh.at("calendar").contains("returns") &&
        fresh.at("calendar").at("departures") == grid.at("departures") &&
        fresh.at("calendar").at("returns") == grid.at("returns") &&
        fresh.at("calendar").contains("lowest_first") &&
        fresh.at("calendar").at("lowest_first") == grid.at("lowest_first") &&
        ref != result.value("address", "")) {
        action["control"] = ref;
        return;
    }
    result.erase("suggested_click");
    result.erase("window_axis");
    if (result.contains("unpriced_edge"))
        result["calendar"]["comparison"] = "Read the current grid once before reporting missing edge prices.";
    result["note"] = "Grid moved. The next arrow could not be verified. Read Scroll before any further move.";
}

// The worker normally suggests scrolling right on a loading grid. If the
// requested range starts at the left edge, that would hide its first day.
// Keep explicit navigation requests and read-only turns on their own paths.
static bool preserveGridEdge(const json& args, json& result, const std::string& request) {
    if (!result.contains("visible_date_ranges") || request.size() > 512 || args.value("app", "") != "app:managedchrome" ||
        result.value("app", "") != "app:managedchrome" || result.contains("calendar") ||
        result.contains("error") || result.contains("observation_error") || result.contains("not_granted") ||
        !result.at("visible_date_ranges").is_object() || !requestedStayNights(request)) return false;
    const auto op = args.value("operation", "");
    const auto control = args.value("control", "");
    const bool shifted = control.rfind("Scroll left [", 0) == 0 && result.value("axis", "") == "departure";
    if (op == "click") {
        if (!result.value("confirmed", false) || result.value("calendar_status", "") != "loading" ||
            result.value("address", "") != control || (!shifted && !gridButton(control))) return false;
    } else if (op != "controls" || args.value("query", "") != "Scroll" ||
               result.value("status", "") != "loading") return false;
    const auto text = detail::lowerAscii(request);
    static const std::regex navigate(R"(\b(scroll|pan|shift|move|listing|listings|fallback|instead|stay put|only|just|without|do not click|don't click|leave the grid)\b)");
    std::smatch match;
    if (std::regex_search(text, navigate) || !departureWindow(text, match) || !shortDepartureRange(match)) return false;
    const auto& ranges = result.at("visible_date_ranges");
    if (!ranges.contains("departures") || !ranges.at("departures").is_string()) return false;
    const auto first = match[4].str().substr(0, 3) + " " + match[5].str();
    if (shifted && op == "click" && result.contains("visible_dates")) {
        const auto& days = result.at("visible_dates");
        if (!days.is_array() || days.size() != 7 || !days[1].is_string() ||
            detail::lowerAscii(days[1].get<std::string>()) != first) return false;
        result.erase("results");
        result.erase("total");
        result.erase("more");
        // A grid comparison does not authorize changing the trip to force a reload.
        if (text.find("date grid") != std::string::npos && text.find("compare") != std::string::npos &&
            text.find("if ") == std::string::npos && text.find("then ") == std::string::npos)
            result["grid_recovery_exhausted"] = true;
        result["note"] = "Departure window centered. Prices still loading. Report visible ranges. Do not reverse the scroll.";
        return true;
    }
    if (shifted || detail::lowerAscii(ranges.at("departures").get<std::string>()).rfind(first + " to ", 0) != 0)
        return false;
    // A one-day move left keeps up to six requested dates in view.
    auto page = result;
    page["status"] = "loading";
    const auto left = gridArrowReference(page, "Scroll left");
    result.erase("results");
    result.erase("total");
    result.erase("more");
    if (op == "click" && !left.empty() && std::stoi(match[7]) - std::stoi(match[5]) < 6) {
        result["suggested_click"] = {{"operation", "click"}, {"app", "app:managedchrome"}, {"control", left}};
        result["note"] = "Use suggested_click once to center the requested departures. Right would hide the first day.";
        return true;
    }
    result["note"] = "The first requested departure is at the left edge. Scrolling right would hide it. "
                     "Leave the grid in place. Report the visible ranges and that fares are still loading.";
    return true;
}

// Supply dates for a new grid search, never for a follow-up or a booking.
// The model still selects the route and action. No system clock or inferred year.
std::string gridSearchDates(const std::string& request) {
    if (request.size() > 512) return {};
    const auto text = detail::lowerAscii(request);
    if (text.find("date grid") == std::string::npos) return {};
    const int nights = requestedStayNights(request);
    std::smatch anchor;
    if (!nights || !departureWindow(text, anchor) || !anchor[1].matched) return {};
    static const std::regex year(R"(^,? (20\d\d)\b)");
    static const std::regex other(R"(\b(returning|come back|arrive|instead|start with|keep|unchanged|20\d\d)\b)");
    const auto suffix = anchor.suffix().str();
    std::smatch y;
    if (!std::regex_search(suffix, y, year) || std::regex_search(anchor.prefix().str(), other) ||
        std::regex_search(y.suffix().str(), other)) return {};
    static const std::string months = "janfebmaraprmayjunjulaugsepoctnovdec";
    const auto month = months.find(anchor[2].str().substr(0, 3));
    if (month == std::string::npos) return {};
    std::tm date{};
    date.tm_year = std::stoi(y[1]) - 1900;
    date.tm_mon = static_cast<int>(month / 3);
    date.tm_mday = std::stoi(anchor[3]);
    date.tm_hour = 12;
    date.tm_isdst = -1;
    const auto expected = date.tm_mday;
    char start[11], end[11];
    if (std::mktime(&date) == -1 || date.tm_mday != expected ||
        !std::strftime(start, sizeof start, "%Y-%m-%d", &date)) return {};
    date.tm_mday += nights;
    date.tm_isdst = -1;
    if (std::mktime(&date) == -1 || date.tm_year > 199 ||
        !std::strftime(end, sizeof end, "%Y-%m-%d", &date)) return {};
    return std::string(start) + " " + end;
}

// A stay-length match alone can include cheaper departures outside the
// traveler's window. Only reduce a complete, unambiguous comparison. Use the
// worker's ordered week so month boundaries don't require guessing the year.
static void filterDepartureWindow(json& grid, const std::string& request) {
    if (request.size() > 512 || !grid.is_object() || grid.contains("departure_window") || !grid.contains("nights") ||
        grid.at("nights") != requestedStayNights(request) || !grid.contains("departures") ||
        !grid.at("departures").is_array() || grid.at("departures").size() != 7 ||
        !grid.contains("lowest_first") || !grid.at("lowest_first").is_array() ||
        !grid.contains("visible_pairs") || grid.at("visible_pairs") != grid.at("lowest_first").size()) return;
    const auto text = detail::lowerAscii(request);
    std::smatch match;
    if (!departureWindow(text, match)) return;
    const auto& days = grid.at("departures");
    for (const auto& d : days)
        if (!d.is_string() || std::count(days.begin(), days.end(), d) != 1) return;
    const auto indexOf = [&](int m, int d) {
        const auto label = match[m].str().substr(0, 3) + " " + match[d].str();
        for (int i = 0; i < 7; ++i)
            if (detail::lowerAscii(days[i].get<std::string>()) == label) return i;
        return -1;
    };
    int first, last;
    if (match[1].matched) {
        const int center = indexOf(2, 3), radius = stayNumberValue(match[1]);
        first = center - radius;
        last = center + radius;
    } else {
        first = indexOf(4, 5);
        last = indexOf(match[6].matched ? 6 : 4, 7);
    }
    if (first < 0 || last < 0 || last >= 7) {
        if (shortDepartureRange(match) && (first >= 0 || last >= 0)) {
            grid["offscreen_departure"] = first < 0
                ? match[4].str().substr(0, 3) + " " + match[5].str()
                : match[4].str().substr(0, 3) + " " + match[7].str();
            grid["comparison"] = "A requested departure is outside the visible week. Do not call it pending "
                                 "or claim a cheapest trip across the whole request. Report only matching fares.";
        }
        return;
    }
    if (first > last) return;
    std::map<std::string, bool> wanted;
    for (int i = first; i <= last; ++i) wanted[days[i].get<std::string>()] = false;
    json rows = json::array();
    static const std::regex fare(R"([^0-9]+[0-9,]+, ([A-Z][a-z]{2} \d{1,2}) to [A-Z][a-z]{2} \d{1,2})");
    for (const auto& row : grid.at("lowest_first")) {
        if (!row.is_string() || !std::regex_match(row.get_ref<const std::string&>(), match, fare)) return;
        auto it = wanted.find(match[1].str());
        if (it == wanted.end()) continue;
        if (it->second) return;
        it->second = true;
        rows.push_back(row);
    }
    if (rows.size() != wanted.size()) {
        // A shifted departure week can still have the wrong return week.
        // Preserve all evidence, but explicitly identify gaps in the stay.
        json missing = json::array();
        for (int i = first; i <= last; ++i)
            if (!wanted.at(days[i].get<std::string>())) missing.push_back(days[i]);
        grid["unpriced_requested_departures"] = std::move(missing);
        grid["comparison"] = "Incomplete departure window. Check the return headings too. "
                             "If permitted, use the grid arrows to reveal missing pairs. "
                             "Otherwise report the missing dates and only the lowest verified fare. "
                             "The overall cheapest trip is unknown.";
        return;
    }
    // Keep the worker's duration count separate from the smaller date
    // window. grid_priced_pairs includes trips of every duration.
    grid["grid_stay_matches"] = grid.at("visible_pairs");
    grid["departure_window"] = {days[first], days[last]};
    grid["visible_pairs"] = rows.size();
    grid["lowest_first"] = std::move(rows);
    grid["comparison"] = "Only requested departures are listed. visible_pairs counts this window only. "
                         "grid_stay_matches counts verified stays of this length across the grid.";
}

bool followsWindowArrow(const json& prior, const std::string& control) {
    if (!prior.contains("window_axis") || !prior.contains("suggested_click")) return false;
    const auto& action = prior.at("suggested_click");
    if (!action.contains("control") || !action.at("control").is_string() ||
        !action.contains("app") || action.at("app") != "app:managedchrome" ||
        !action.contains("operation") || action.at("operation") != "click") return false;
    const auto& expected = action.at("control").get_ref<const std::string&>();
    static const std::regex arrow(R"((Scroll (?:right|left|up|down))(?: \[[a-f0-9]{12}\])?)");
    std::smatch match;
    return std::regex_match(expected, match, arrow) && (control == expected || control == match[1].str());
}

std::string suggestedWindowReference(const json& prior, const std::string& label) {
    // The previous tool already fetched the next arrow. Using its exact
    // handle avoids a second accessibility scan for the same model action.
    if (label.find('[') != std::string::npos || prior.contains("error") || prior.contains("not_granted") ||
        prior.contains("observation_error") || prior.contains("lookup_only") ||
        (prior.contains("app") && prior.at("app") != "app:managedchrome") ||
        !followsWindowArrow(prior, label)) return {};
    const auto& ref = prior.at("suggested_click").at("control").get_ref<const std::string&>();
    if (ref == label || (prior.contains("address") && prior.at("address") == ref)) return {};
    const bool horizontal = label == "Scroll right" || label == "Scroll left";
    if (prior.at("window_axis") != (horizontal ? "departure" : "return")) return {};
    return ref;
}

namespace {
bool advancedOneDay(const json& before, const json& after, const std::string& direction) {
    const bool horizontal = direction == "Scroll left" || direction == "Scroll right";
    const bool forward = direction == "Scroll right" || direction == "Scroll down";
    const char* axis = horizontal ? "departure" : "return";
    const char* moving = horizontal ? "departures" : "returns";
    const char* fixed = horizontal ? "returns" : "departures";
    if (!before.contains("calendar") || !after.contains("calendar") || !after.contains("visible_dates") ||
        !after.contains("axis") || after.at("axis") != axis) return false;
    const auto& a = before.at("calendar");
    const auto& b = after.at("calendar");
    for (const auto* key : {moving, fixed}) {
        for (const auto* grid : {&a, &b}) {
            if (!grid->contains(key) || !grid->at(key).is_array() || grid->at(key).size() != 7) return false;
        }
    }
    if (a.at(fixed) != b.at(fixed) || b.at(moving) != after.at("visible_dates") ||
        !a.contains("nights") || !b.contains("nights") || a.at("nights") != b.at("nights")) return false;
    for (const auto* key : {"year", "selected"})
        if (a.contains(key) && b.contains(key) && a.at(key) != b.at(key)) return false;
    for (size_t i = 0; i < 6; ++i)
        if (a.at(moving)[i + forward] != b.at(moving)[i + !forward]) return false;
    return true;
}
}  // namespace

bool finishTripPan(const json& prior, json params, json& result, const std::string& request,
                   const std::function<json(const json&)>& dispatch, const std::function<bool()>& stop) {
    // The model chose the first scroll. A fixed-stay comparison can need
    // several one-day moves. Never cross an axis or a change of direction.
    const auto first = params.value("control", "");
    const auto label = first.substr(0, first.find(" ["));
    json previous = prior;
    json moves = json::array();
    bool filtered = false;
    for (;;) {
        filtered = (!result.contains("calendar") && guideTripWindow(params, result, request, true)) ||
                   filterDesktopObservation(params, result, false, false, request) ||
                   guideTripWindow(params, result, request, true);
        if (!result.contains("confirmed") || result.at("confirmed") != true ||
            !result.contains("address") || result.at("address") != params.at("control")) break;
        moves.push_back(result.at("address"));
        if (!filtered || !result.contains("window_axis") || !result.contains("calendar") || stop()) break;
        auto ref = suggestedWindowReference(result, label);
        if (result.at("suggested_click").at("control").get_ref<const std::string&>().find('[') == std::string::npos) {
            const json read = {{"operation", "controls"}, {"app", "app:managedchrome"},
                               {"query", "Scroll"}, {"_turn", params.at("_turn")},
                               {"_stay_nights", result.at("calendar").at("nights")}};
            const auto fresh = dispatch(read);
            attachWindowArrow(result, fresh);
            if (fresh.contains("error")) result["observation_error"] = fresh.at("error");
            ref = suggestedWindowReference(result, label);
        }
        if (moves.size() >= 4 || ref.empty() || result.contains("unpriced_edge") ||
            previous.contains("unpriced_edge") || !followsWindowArrow(previous, params.at("control")) ||
            !advancedOneDay(previous, result, label) ||
            std::find(moves.begin(), moves.end(), ref) != moves.end() || stop()) break;
        params["control"] = ref;
        previous = std::move(result);
        result = dispatch(params);
    }
    // The worker journal records each individual click. Report only the
    // final page's prices and retain the path for the agent trace.
    if (moves.size() > 1 || (!moves.empty() && result.contains("error")))
        result["confirmed_scrolls"] = std::move(moves);
    return filtered;
}

void settleTripWindow(json& result, const std::string& request, const std::function<json(int)>& read,
                      bool alreadyClosed) {
    if (!result.contains("confirmed") || result.at("confirmed") != true ||
        !result.contains("app") || result.at("app") != "app:managedchrome" ||
        result.contains("suggested_click") || result.contains("error") ||
        result.contains("observation_error") || result.contains("not_granted") ||
        !result.contains("calendar")) return;
    const auto& grid = result.at("calendar");
    if (!grid.contains("partial") || grid.at("partial") != true ||
        !grid.contains("unpriced_requested_departures") || !grid.contains("returns") ||
        !grid.contains("departures") || !grid.contains("nights")) return;
    const int nights = requestedStayNights(request);
    if (!nights || grid.at("nights") != nights) return;

    // A fresh controls read invalidates earlier addresses. Never splice fares
    // across snapshots, even when only one of the requested cells was missing.
    result.erase("results");
    result.erase("total");
    result.erase("more");
    auto fresh = read(nights);
    if (!fresh.contains("app") || fresh.at("app") != "app:managedchrome" ||
        fresh.contains("error") || fresh.contains("observation_error") ||
        fresh.contains("not_granted") || !fresh.contains("calendar")) {
        result["observation_error"] = "Could not verify the remaining grid prices. Only the earlier partial view is available.";
        for (const auto* field : {"error", "observation_error"})
            if (fresh.contains(field) && fresh.at(field).is_string()) {
                result["observation_error"] = fresh.at(field);
                break;
            }
        return;
    }
    auto& next = fresh.at("calendar");
    for (const auto* key : {"nights", "departures", "returns", "selected", "year"}) {
        if (next.contains(key) != grid.contains(key) || (next.contains(key) && next.at(key) != grid.at(key))) {
            result["observation_error"] = "The grid changed during the price check. Read the current controls again.";
            return;
        }
    }
    filterDepartureWindow(next, request);
    if (!next.contains("departure_window")) {
        // The same cells can stay blank indefinitely. A single Cancel and
        // reopen restores the matrix without selecting a fare or refreshing.
        if (!next.contains("unpriced_requested_departures") ||
            next.at("unpriced_requested_departures") != grid.at("unpriced_requested_departures") ||
            !next.contains("lowest_first") || !grid.contains("lowest_first") ||
            next.at("lowest_first") != grid.at("lowest_first")) return;
        static const std::regex restricted(
            R"(\b(stay|leave|keep|close|cancel|dismiss|only|just|without|once|refresh|reload|do not click|don't click|read[- ]only)\b)");
        const auto cancel = gridArrowReference(fresh, "Cancel");
        if (!alreadyClosed && !cancel.empty() && !std::regex_search(detail::lowerAscii(request), restricted)) {
            result["suggested_click"] = {{"operation", "click"}, {"app", "app:managedchrome"}, {"control", cancel}};
            result["note"] = "Both weeks are in view but prices stalled. Use suggested_click to cancel, then read "
                             "Date grid controls and reopen once for the same trip. Do not apply dates or refresh.";
        } else {
            result["note"] = "Both weeks are in view. Missing cells stayed blank on recheck. Report the verified "
                             "requested prices and gaps now. Do not repeat reads or reverse direction.";
        }
        return;
    }
    result["calendar"] = std::move(next);
    result["note"] = "All requested stays are priced in one fresh observation. Compare only lowest_first.";
}

bool filterDesktopObservation(const json& args, json& result, bool gridOnly, bool lookupOnly,
                              const std::string& request) {
    if (!result.is_object()) return false;
    // The listing's day arrows change the search itself. They are not
    // substitutes for scrolling when the price matrix fails to load.
    if (!gridOnly && !lookupOnly && result.contains("app") && result.at("app") == "app:managedchrome" &&
        result.contains("flight_search") && result.at("flight_search").is_object() &&
        gridRangeComparison(request)) {
        const auto& search = result.at("flight_search");
        if (search.contains("results_status") && search.at("results_status") == "error") {
            result.erase("results");
            result.erase("suggested_click");
            // Keep the worker's confirmed action and any independent error
            // (especially a user interrupt). The comparison itself failed.
            if (!result.contains("error") && !result.contains("not_granted") &&
                !result.contains("observation_error")) {
                result["status"] = "error";
                result["error"] = "Google Flights could not load the date grid.";
            }
            return true;
        }
        if (result.contains("results") && result.at("results").is_array()) {
            auto& rows = result.at("results");
            rows.erase(std::remove_if(rows.begin(), rows.end(), [](const json& row) {
                if (!row.contains("address") || !row.at("address").is_string()) return false;
                const auto& ref = row.at("address").get_ref<const std::string&>();
                return listingDayArrow(ref.substr(0, ref.find(" [")));
            }), rows.end());
        }
    }
    // Chrome aliases and implicit reads can resolve to the managed window.
    // Prefer the worker's actual window when supplied.
    if (result.contains("calendar") && (result.contains("app") ? result.at("app") == "app:managedchrome"
                                                             : args.value("app", "") == "app:managedchrome") &&
        !result.contains("not_granted") && !result.contains("error") && !result.contains("observation_error"))
        filterDepartureWindow(result.at("calendar"), request);
    if (!gridOnly && !lookupOnly && preserveGridEdge(args, result, request)) return true;
    // The listing is already visible. A conditional request to compare listings
    // need not reopen a calendar which may still be waiting for prices.
    if (!gridOnly && !lookupOnly && args.value("operation", "") == "controls" &&
        args.value("app", "") == "app:managedchrome" && args.value("query", "") == "arrow" &&
        result.contains("flight_search") && result.at("flight_search").contains("lowest_listed_round_trip_usd") &&
        detail::lowerAscii(request).find("listing") != std::string::npos &&
        (!gridArrowReference(result, "Departure previous day arrow").empty() ||
         !gridArrowReference(result, "Departure next day arrow").empty())) {
        result["note"] = result.value("note", "") +
            " Listings already open. For an allowed adjacent departure comparison use the matching "
            "Departure arrow address here (previous = earlier, next = later). No grid needed.";
    }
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
    // A loading grid hides the date arrows. For an explicit listing
    // comparison the existing Cancel reference is the useful next step.
    if (!gridOnly && !lookupOnly && args.value("operation", "") == "controls" &&
        result.value("app", "") == "app:managedchrome" && result.value("status", "") == "loading" &&
        !result.contains("calendar") && result.contains("results") && result.at("results").is_array()) {
        const auto text = detail::lowerAscii(request);
        const bool comparison = text.find("compare") != std::string::npos ||
            (text.find("check") != std::string::npos && text.find("cheaper") != std::string::npos);
        if (keepCheaperTripOpen(request) || (comparison && text.find("listing") != std::string::npos &&
            (text.find("grid") != std::string::npos || text.find("calendar") != std::string::npos) &&
            text.find("scroll") == std::string::npos && text.find("leave the grid open") == std::string::npos)) {
            json cancel;
            for (const auto& row : result.at("results")) {
                if (!row.contains("address") || !row.at("address").is_string() ||
                    row.at("address").get_ref<const std::string&>().rfind("Cancel [", 0) != 0) continue;
                if (!cancel.is_null()) return false;
                cancel = row;
            }
            if (!cancel.is_null() && !result.contains("more") && !result.contains("not_granted") &&
                cancel.contains("actions") && cancel.at("actions") == json::array({"click"})) {
                result["results"] = json::array({cancel});
                result["total"] = 1;
                result["note"] = "No grid fares. Cancel closes the grid without changing dates. "
                                 "To compare listings use the suggested click once. Do not repeat controls. "
                                 "If asked to keep the grid open, stop instead.";
                result["suggested_click"] = {{"operation", "click"}, {"app", "app:managedchrome"},
                                             {"control", cancel.at("address")}};
            }
        }
    }
    // A date-grid comparison can start with the button from the launch
    // observation. No second tree scan or automatic click is needed.
    if (!gridOnly && !lookupOnly && args.value("operation", "") == "open" &&
        detail::lowerAscii(args.value("query", "")) == "google flights" &&
        detail::lowerAscii(request).find("date grid") != std::string::npos &&
        result.value("app", "") == "app:managedchrome" && result.value("confirmed", false) &&
        result.contains("flight_search") && result.contains("results") &&
        result.at("results").is_array() && result.at("results").size() == 1 &&
        result.at("results")[0].is_object() && gridButton(result.at("results")[0].value("address", "")) &&
        result.at("results")[0].contains("actions") &&
        result.at("results")[0].at("actions") == json::array({"click"})) {
        result["note"] = "Route and dates checked. If the requested trip matches and you need the grid, "
                         "click this Date grid address directly. No controls lookup needed.";
        return true;
    }
    // Keep the answer format beside the live data. Earlier chat turns can
    // contain long explanations and prices for different constraints.
    if (lookupOnly && args.value("operation", "") == "controls" &&
        result.value("app", "") == "app:managedchrome" && result.contains("calendar")) {
        auto& grid = result.at("calendar");
        if (grid.contains("nights") && grid.contains("visible_pairs") &&
            grid.contains("lowest_first") && grid.at("lowest_first").is_array() &&
            grid.at("visible_pairs") == grid.at("lowest_first").size()) {
            result["reply"] = grid.contains("offscreen_departure")
                ? "Report the missing departure as off screen. Compare only visible requested dates. Omit grid totals."
                : grid.contains("departure_window")
                ? "Report requested dates and prices from lowest_first. Include ties. Omit counts unless asked. "
                  "Do not extrapolate from this departure window to the whole grid."
                : "Use only this live list. visible_pairs counts verified stays of this length before any further "
                  "constraints. Include ties and missing coverage. Give counts only if asked.";
        }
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

std::string issuedClickReference(const json& page, const std::string& app, const std::string& control) {
    static const std::regex prefix(R"((\[[0-9a-f]{12}\])(?: (.{1,64}))?)");
    std::smatch parts;
    if (!std::regex_match(control, parts, prefix) || !page.contains("app") || page.at("app") != app ||
        !page.contains("results") || !page.at("results").is_array() || page.contains("error")) return {};
    const auto suffix = " " + parts.str(1);
    std::string match;
    for (const auto& row : page.at("results")) {
        if (!row.contains("address") || !row.at("address").is_string()) continue;
        const auto& address = row.at("address").get_ref<const std::string&>();
        if (address.size() <= suffix.size() ||
            address.compare(address.size() - suffix.size(), suffix.size(), suffix) != 0) continue;
        if (!match.empty() || !row.contains("actions") || !row.at("actions").is_array()) return {};
        const auto& actions = row.at("actions");
        if (std::find(actions.begin(), actions.end(), "click") == actions.end()) return {};
        match = address;
    }
    if (parts[2].matched && match != parts.str(2) + suffix) return {};
    return match;
}

bool normalizeManagedClick(const json& page, json& args) {
    if (!args.is_object() || args.value("operation", "") != "click" ||
        args.contains("value") || args.contains("offset") || page.contains("lookup_only") ||
        page.contains("not_granted") || page.contains("observation_error")) return false;
    const auto app = args.value("app", "");
    if (!app.empty() && app != "app:managedchrome" && app != "Managed Chrome") return false;
    const auto query = args.value("query", "");
    const auto control = args.value("control", "");
    if (!query.empty() && !control.empty()) return false;
    const auto& label = query.empty() ? control : query;
    const auto pos = label.rfind(" [");
    if (pos == std::string::npos || pos == 0 || pos > 64 ||
        issuedClickReference(page, "app:managedchrome", label.substr(pos + 1)) != label) return false;
    args["app"] = "app:managedchrome";
    args["control"] = label;
    args.erase("query");
    return true;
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
