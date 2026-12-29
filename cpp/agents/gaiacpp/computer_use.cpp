// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "computer_use.h"

#include <algorithm>
#include <chrono>
#include <thread>
#include <filesystem>
#include <iterator>
#include <map>
#include <regex>
#include <set>
#include <sstream>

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

std::string desktopWindowTitle(const std::string& request) {
    if (request.size() > 512) return {};
    // Quoted window titles or a single filename directly before "window".
    // Other mentions (e.g. a file to save) are not window selectors.
    static const std::regex named(
        R"win((?:"([^"\r\n|]{1,160})"|(?:^|[\s(])([a-z0-9_][a-z0-9_.-]{0,144}\.[a-z0-9]{1,12}))\s+window\b|\bwindow\s+(?:named|titled|called)\s+"([^"\r\n|]{1,160})")win",
        std::regex::icase);
    auto it = std::sregex_iterator(request.begin(), request.end(), named);
    const auto end = std::sregex_iterator();
    if (it == end) return {};
    const auto first = *it;
    if (++it != end) return {};
    return detail::trim(first.str(1) + first.str(2) + first.str(3));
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

std::string calculatorAmount(const std::string& request) {
    if (request.size() > 400) return {};
    const auto text = detail::lowerAscii(detail::trim(request));
    static const std::regex task(
        R"(^(?:please )?(?:open|launch|start|use|in) (?:the )?(?:windows )?calculator(?: app)?[, ]+(?:and )?(?:use (?:the |its )?(?:mouse|buttons) to )?(?:work out|calculate|compute|split|figure out|find|what is|how much)\b)");
    static const std::regex mixed(
        R"(\b(not|never|don't|without|send|email|save|copy|paste|type|close|history|memory|instead|keyboard|screenshot|image|read|then|scientific|convert)\b)");
    static const std::regex money(R"(\$([1-9][0-9]{0,5}(?:\.[0-9]{1,2})?)(?![0-9.,][0-9]|[0-9a-z]))");
    std::smatch match;
    if (std::count(text.begin(), text.end(), '$') != 1 || !std::regex_search(text, task) ||
        std::regex_search(text, mixed) || !std::regex_search(text, match, money)) return {};
    auto amount = match.str(1);
    if (amount.find('.') != std::string::npos) {
        while (amount.back() == '0') amount.pop_back();
        if (amount.back() == '.') amount.pop_back();
    }
    return amount;
}

bool validCalculatorPlan(const std::string& expression) {
    // Standard Calculator evaluates from left to right. Do not silently
    // reinterpret expressions whose usual precedence would differ.
    static const std::regex arithmetic(
        R"((?:[1-9][0-9]{0,5}(?:\.[0-9]{0,3}[1-9])?|0\.[0-9]{0,3}[1-9])(?:[*/+-](?:[1-9][0-9]{0,5}(?:\.[0-9]{0,3}[1-9])?|0\.[0-9]{0,3}[1-9])){1,3})");
    if (expression.size() > 24) return false;
    const auto add = expression.find_first_of("+-");
    return std::regex_match(expression, arithmetic) &&
        (add == std::string::npos || expression.find_first_of("*/", add) == std::string::npos);
}

std::string calculatorMoneyAnswer(const std::string& expression, const std::string& display) {
    // Keep sub-cent results exact. Rounding each share can change the total.
    std::string amount = display;
    const auto point = amount.find('.');
    if (point == std::string::npos) amount += ".00";
    else if (point + 2 == amount.size()) amount += "0";
    std::string equation;
    for (const char c : expression) {
        if (c == '*') equation += " × ";
        else if (c == '/') equation += " ÷ ";
        else if (c == '+') equation += " + ";
        else if (c == '-') equation += " − ";
        else equation += c;
    }
    return "**$" + amount + "**\n\n" + equation + " = " + display;
}

json clickCalculatorButtons(const std::string& expression, bool launch, bool clear,
                            const std::function<json(const json&)>& dispatch,
                            const json& priorClicks) {
    json clicked = json::array();
    auto stop = [&](const std::string& why) {
        return json{{"status", "error"}, {"error", why + " Check Calculator before continuing. Do not replay."},
                    {"confirmed_clicks", clicked}};
    };
    // Preserve takeover signals even when a button was delivered before
    // the worker lost its observation. Never advance to the next button.
    auto interrupted = [&](const json& reply) -> json {
        for (const char* field : {"error", "observation_error"}) {
            if (reply.contains(field) &&
                (desktopInputError(reply.at(field)) || reply.at(field) == kWindowsPromptBlocked))
                return {{"status", "error"}, {"error", reply.at(field)}, {"confirmed_clicks", clicked}};
        }
        return nullptr;
    };
    if (!validCalculatorPlan(expression)) return stop("Invalid Calculator expression.");
    const bool extended = expression.find('.') != std::string::npos ||
        expression.find_first_of("*/+-") != expression.find_last_of("*/+-");
    if (extended && !priorClicks.is_null()) return stop("Cannot resume a compound expression.");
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
    bool hasOperator = false;
    for (char c : expression) {
        if (c == '.') {
            labels.push_back("Decimal separator");
            continue;
        }
        if (c < '0' || c > '9') {
            if (hasOperator) labels.push_back("Equals");
            hasOperator = true;
        }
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
    std::string display, pending;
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
                } else if (button == '.') {
                    expected = "Display is " + operand + " point";
                    operand += button;
                } else {
                    const char* symbol = button == '*' ? "×" : button == '/' ? "÷" : button == '-' ? "−" : "+";
                    expected = "Expression is " + operand + " " + symbol;
                    pending = expected;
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
            display.clear();
            bool verifiedExpression = false;
            static const std::regex number(R"(Display is (-?[0-9][0-9,]*(?:\.[0-9]+)?))");
            for (const auto& change : changes) {
                if (!change.is_string()) continue;
                std::smatch match;
                const auto& value = change.get_ref<const std::string&>();
                if (extended && value.rfind("Expression is ", 0) == 0) {
                    auto equation = value;
                    equation.erase(std::remove(equation.begin(), equation.end(), ','), equation.end());
                    if (equation != pending + " " + operand + "=")
                        return stop("Calculator evaluated a different expression.");
                    verifiedExpression = true;
                }
                if (std::regex_match(value, match, number)) {
                    if (!display.empty()) return stop("Ambiguous Calculator display.");
                    display = match.str(1);
                }
            }
            if (display.empty() || (extended && !verifiedExpression))
                return stop("Could not verify Calculator equation and result.");
            operand = display;
            operand.erase(std::remove(operand.begin(), operand.end(), ','), operand.end());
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

// A queue can reorder after every click. Use the literal attributes and
// threshold in one affirmative request to rule out contradictory rows.
// Never infer a target or a permission from a partial screen.
static std::string rowUnit(std::string word) {
    if (word.size() > 2 && word.back() == 's') word.pop_back();
    if (word == "minute") return "min";
    if (word == "hour") return "hr";
    return word;
}

DesktopRowScope::DesktopRowScope(const std::string& request) {
    if (request.size() > 512) return;
    const auto text = detail::lowerAscii(request);
    static const std::regex filter(
        R"(\b([a-z]{2,24}) +(?:any|every|each|all) +((?:[a-z]{2,24} +){1,5}))"
        R"((over|more than|under|less than|at least|at most) +([0-9]{1,7}) +([a-z]{1,20})\b)");
    std::smatch match;
    if (!std::regex_search(text, match, filter)) return;
    // A second instruction can be a deliberate exception, even if it's
    // addressed to another app. Leave compound requests to the normal path.
    static const std::regex compound(
        R"(\b(?:not|never|except|excluding|without|unless|or|then|but|non|other|also|instead|plus)\b|n't|n’t|;)");
    static const std::regex join(R"(\band\b)");
    const auto end = text.find_first_of(".!?", static_cast<size_t>(match.position() + match.length()));
    if (std::regex_search(text, compound) || std::regex_search(text.substr(0, end), join) ||
        std::regex_search(match.suffix().str(), filter) ||
        text.find(match.str(1) + " ", static_cast<size_t>(match.position() + match.length())) != std::string::npos)
        return;
    verb_ = match.str(1);
    // "records that have more than ..." and "items with over ..." use
    // linking words, not column values.
    static const std::regex link(R"( (?:that (?:has|have)|with) $)");
    terms_ = std::regex_replace(" " + match.str(2), link, " ");
    compare_ = match.str(3);
    bound_ = std::stoi(match.str(4));
    unit_ = rowUnit(match.str(5));
}

void DesktopRowScope::invalidate() {
    rows_ = nullptr;
    excluded_ = nullptr;
    hasCandidate_ = false;
    examined_ = false;
}

void DesktopRowScope::observe(const json& rows) {
    invalidate();
    if (!active()) return;
    examined_ = true;
    if (!rows.is_array() || rows.empty() || rows.size() > 32) return;
    const auto width = rows.front().size();
    if (width < 3 || width > 16 || (!required_.empty() && required_.size() != width)) return;
    // Carry established columns forward even when the last matching row
    // leaves the queue. Only commit discoveries after checking the entire page.
    auto required = required_;
    required.resize(width);
    auto quantity = quantity_;
    static const std::regex amount(R"(([0-9]{1,7}) *([a-z]{1,20}))");
    static const std::regex label(R"([a-z]{2,24})");
    for (const auto& row : rows) {
        if (!row.is_array() || row.size() != width) return;
        for (size_t i = 0; i < width; ++i) {
            if (!row[i].is_string()) return;
            const auto& raw = row[i].get_ref<const std::string&>();
            if (raw.empty() || raw.size() > 96) return;
            if (!i || i + 1 == width) continue;
            const auto cell = detail::lowerAscii(raw);
            std::smatch value;
            if (std::regex_match(cell, value, amount) && rowUnit(value.str(2)) == unit_) {
                if (quantity && quantity != i) return;
                quantity = i;
            }
            if (std::regex_match(cell, label) && (terms_.find(" " + cell + " ") != std::string::npos ||
                                                 terms_.find(" " + cell + "s ") != std::string::npos)) {
                if (!required[i].empty() && required[i] != cell) return;
                required[i] = cell;
            }
        }
    }
    if (!quantity || !required[quantity].empty()) return;
    // A missing attribute is not a wildcard. Only generic collection
    // nouns at the end of the phrase may lack a corresponding cell.
    static const std::set<std::string> nouns{"row", "rows", "item", "items", "entry", "entries", "record", "records"};
    std::istringstream tokens(terms_);
    for (std::string word; tokens >> word;) {
        const bool seen = std::any_of(required.begin(), required.end(), [&](const std::string& value) {
            return !value.empty() && (word == value || word == value + "s");
        });
        if (!seen && !(nouns.count(word) && (tokens >> std::ws).eof())) return;
    }
    json excluded = json::array();
    bool candidate = false;
    bool observedAction = false;
    for (const auto& row : rows) {
        if (detail::lowerAscii(row.back().get_ref<const std::string&>()) != verb_) continue;
        observedAction = true;
        std::smatch value;
        const auto cell = detail::lowerAscii(row[quantity].get_ref<const std::string&>());
        if (!std::regex_match(cell, value, amount) || rowUnit(value.str(2)) != unit_) return;
        const int n = std::stoi(value.str(1));
        bool fits = compare_ == "at least" ? n >= bound_ : compare_ == "at most" ? n <= bound_ :
                    compare_ == "over" || compare_ == "more than" ? n > bound_ : n < bound_;
        for (size_t i = 1; i + 1 < width; ++i) {
            if (!required[i].empty() && detail::lowerAscii(row[i].get_ref<const std::string&>()) != required[i])
                fits = false;
        }
        if (fits) candidate = true;
        else excluded.push_back(row.front());
    }
    if (!observedAction && required_.empty()) return;
    required_ = std::move(required);
    quantity_ = quantity;
    rows_ = rows;
    excluded_ = std::move(excluded);
    hasCandidate_ = candidate;
}

json DesktopRowScope::exclusions() const {
    if (!rows_.is_array()) return {};
    return {{"action", verb_}, {"exclude", excluded_},
            {"note", hasCandidate_ ? "Skip excluded rows. Check every condition on the same row before clicking." :
                "No matching action among the rows read. Report only those rows now. "
                "Stop without scrolling or searching again unless asked to check more."}};
}

std::string DesktopRowScope::conflict(const json& cells) const {
    if (!active() || !cells.is_array() || cells.size() < 3 || !cells.back().is_string() ||
        detail::lowerAscii(cells.back().get_ref<const std::string&>()) != verb_) return {};
    if (examined_ && !rows_.is_array())
        return "Could not verify every required label and unit in the rows read. No click. Stop and report the gap.";
    if (!rows_.is_array() || std::find(rows_.begin(), rows_.end(), cells) == rows_.end())
        return "No current matching row. No click. Refresh visual overview before continuing.";
    if (std::find(excluded_.begin(), excluded_.end(), cells.front()) != excluded_.end())
        return "Row conflicts with the user filter. No click. Skip it. Report only the rows read.";
    return {};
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

json clickNamedTab(const std::string& app, const std::string& tab,
                   const std::function<json(const json&)>& dispatch,
                   const std::string& expectedLabel, bool verifyOnly) {
    const json missing = {{"status", "error"}, {"error", "No unique enabled tab."}};
    auto page = dispatch({{"operation", "controls"}, {"app", app}, {"query", tab}});
    if (page.contains("error")) return page;
    const auto owner = detail::lowerAscii(app);
    if (!page.is_object() || page["app"] != "app:" + owner || !page["results"].is_array() ||
        page["total"] != page["results"].size() || (page.contains("more") && page["more"] != false)) return missing;
    static const std::regex suffix(R"( \[[0-9a-f]{12}\])");
    std::string ref;
    bool selected = false;
    for (auto& row : page["results"]) {
        if (!row.is_object() || !row["name"].is_string() || !row["properties"].is_object()) return missing;
        const auto name = row["name"].get<std::string>();
        auto& props = row["properties"];
        const bool mode = app == "Claude";
        const bool status = mode && tab == "Code" && name == "Code, awaiting your input";
        if ((!status && detail::lowerAscii(name) != detail::lowerAscii(tab)) ||
            props["role"] != (mode ? "radio button" : "tab")) continue;
        if (!ref.empty() || props["app"] != owner || props["enabled"] != true ||
            !props["selected"].is_boolean() || !row["address"].is_string()) return missing;
        ref = row["address"].get<std::string>();
        if (ref.find(name) != 0 || !std::regex_match(ref.substr(name.size()), suffix)) return missing;
        selected = props["selected"];
        const auto& actions = row["actions"];
        if (!selected && (!actions.is_array() || std::find(actions.begin(), actions.end(), "click") == actions.end()))
            return missing;
    }
    if (ref.empty()) return missing;
    if (verifyOnly && !selected)
        return {{"status", "error"}, {"error", "Tab selection was not verified."}};
    auto checkLabel = [&](json receipt) {
        if (expectedLabel.empty()) return receipt;
        // This observation can fail independently of a verified selection.
        // Never turn a missed label into another click.
        auto read = dispatch({{"operation", "controls"}, {"app", page["app"]},
                              {"_selected_control", ref}, {"query", expectedLabel},
                              {"_reveal_selected", selected}});
        if (read.contains("error") &&
            (desktopInputError(read.at("error")) || read.at("error") == kWindowsPromptBlocked)) return read;
        // Reading a selected tab in the background is not enough to say
        // it opened. Losing focus after a click must also stop the route.
        const bool bound = read.is_object() && !read.contains("error") &&
                           !read.contains("unconfirmed_change") &&
                           read["app"] == page["app"] && read["control"] == ref;
        // Older workers prove focus through a stable label alone.
        const bool seen = bound && read["visible_label"] == expectedLabel;
        if (!bound || (read.contains("foreground_selected") ? read["foreground_selected"] != true : !seen)) {
            json failure = {{"status", "error"}, {"error", "Tab selection was not verified."}};
            if (!selected || read.contains("unconfirmed_change")) failure["unconfirmed_change"] = true;
            return failure;
        }
        if (seen) receipt["visible_label"] = expectedLabel;
        return receipt;
    };
    // A selected tab can still be hidden behind another application. The
    // label check already verifies focus. Without a label, ask for
    // foreground and selection evidence bound to the same live reference.
    if (selected && expectedLabel.empty()) {
        auto current = dispatch({{"operation", "controls"}, {"app", page["app"]}, {"query", tab},
                                 {"_selected_control", ref}, {"_reveal_selected", true}, {"_selection_only", true}});
        if (current.contains("error")) return current;
        if (!current.is_object() || current["app"] != page["app"] || current["control"] != ref ||
            current["foreground_selected"] != true || current.contains("unconfirmed_change"))
            return {{"status", "error"}, {"error", "Tab selection was not verified."}};
    }
    if (selected) return checkLabel({{"action", "controls"}, {"confirmed", true}, {"already_selected", true},
                                     {"now", "selected"}, {"address", ref}});
    auto result = dispatch({{"operation", "click"}, {"app", page["app"]}, {"control", ref}});
    if (result.contains("error")) return result;
    if (!result.is_object() || result.contains("unconfirmed_change") || result["action"] != "click" ||
        result["address"] != ref || result["confirmed"] != true || result["now"] != "selected")
        return {{"status", "error"}, {"unconfirmed_change", true}, {"error", "Tab selection was not verified."}};
    result.erase("visible_label");
    return checkLabel(std::move(result));
}

json searchWindowsSettings(const std::string& topic, const std::function<json(const json&)>& dispatch) {
    const json missing = {{"status", "error"}, {"error", "Could not identify the Settings search box."}};
    if (topic.empty()) return missing;
    auto opened = dispatch({{"operation", "open"}, {"query", "Settings"}});
    if (opened.contains("error")) return opened;
    if (!opened.is_object() || opened["address"] != "app:systemsettings" || opened["confirmed"] != true)
        return missing;
    auto page = dispatch({{"operation", "controls"}, {"app", "app:systemsettings"}, {"query", "Search box"}});
    if (page.contains("error")) return page;
    if (!page.is_object() || page["app"] != "app:systemsettings" || page["total"] != 1 ||
        !page["results"].is_array() || page["results"].size() != 1 || page.value("more", false)) return missing;
    auto& field = page["results"][0];
    if (!field.is_object() || !field["properties"].is_object() || !field["address"].is_string() ||
        field["properties"]["settings_search"] != true || field["properties"]["enabled"] != true ||
        field["properties"]["app"] != "systemsettings" || !field["actions"].is_array() ||
        std::find(field["actions"].begin(), field["actions"].end(), "type") == field["actions"].end())
        return missing;
    auto result = dispatch({{"operation", "type"}, {"app", page["app"]}, {"control", field["address"]}, {"value", topic}});
    if (result.contains("error")) return result;
    if (!result.is_object() || result["address"] != field["address"] || result["confirmed"] != true ||
        result["action"] != "type" || result["now"] != topic || !result["suggestions"].is_array() ||
        (result["suggestions"].empty() != (result["no_results"] == true)))
        return {{"status", "error"}, {"error", "Search suggestions not verified."}};
    return result;
}

json navigateTabs(const std::vector<NavigationStep>& steps, const std::function<json(const json&)>& dispatch,
                  const json& verified) {
    const bool resuming = !verified.is_null();
    json done = resuming ? verified : json::array();
    if (!done.is_array() || done.size() >= steps.size())
        return {{"status","error"}, {"error","Invalid navigation checkpoint."}};
    // Only input sent in this invocation belongs on its receipt. A resumed
    // route can have verified steps before this turn has touched anything.
    bool acted = false;
    for (size_t i = done.size(); i < steps.size(); ++i) {
        const auto& step = steps[i];
        // Resolve the interrupted tab again. Only subsequent steps may click.
        auto result = clickNamedTab(step.app, step.tab, dispatch, step.expected,
                                    resuming && i == verified.size());
        if (result.contains("error")) {
            if (acted) {
                result.erase("executed");  // only the last click was refused
                result["acted"] = true;
            }
            result["verified_steps"] = done;
            return result;
        }
        acted = acted || !result.value("already_selected", false);
        if (!step.expected.empty() && result.value("visible_label", "") != step.expected)
            return {{"status", "error"}, {"error", "Selected tab but could not verify label."},
                    {"acted", acted}, {"verified_steps", done}};
        done.push_back({{"app", step.app}, {"tab", step.tab}, {"visible_label", step.expected},
                        {"already_selected", result.value("already_selected", false)}});
    }
    return {{"confirmed", true}, {"acted", acted}, {"verified_steps", done}};
}

json clickWindowLabel(const std::string& app, const std::string& label,
                      const std::function<json(const json&)>& dispatch, bool icon) {
    const auto page = dispatch({{"operation", "controls"}, {"app", app}, {"query", (icon ? "visual icon " : "visual label ") + label}});
    if (page.contains("error")) return page;
    const bool settings = app == "Settings";
    const auto owner = settings ? "systemsettings" : app == "Paint" ? "mspaint" :
                       app == "Clock" ? "time" : app == "Calculator" ? "calculatorapp" : detail::lowerAscii(app);
    if (!icon && page.is_object() && page.contains("app") && page.at("app") == "app:" + owner &&
        page.contains("total") && page.at("total") == 0 && page.contains("results") &&
        page.at("results") == json::array() && (!page.contains("more") || page.at("more") == false))
        return {{"status", "error"}, {"error", "Exact screenshot label not found."}};
    const json missing = {{"status", "error"}, {"error", icon ? "No unique clickable icon in the window image." : settings ?
        "No unique clickable Settings section in the window image." : "No unique clickable label in the window image."}};
    if (!page.is_object() || !page.contains("app") || page.at("app") != "app:" + owner ||
        !page.contains("total") || page.at("total") != 1 || (page.contains("more") && page.at("more") != false) ||
        !page.contains("results") || !page.at("results").is_array() || page.at("results").size() != 1) return missing;
    const auto& row = page.at("results").front();
    if (!row.is_object() || !row.contains("properties") || !row.at("properties").is_object() ||
        !row.contains("name") || !row.at("name").is_string() ||
        detail::lowerAscii(row.at("name").get<std::string>()) != detail::lowerAscii(label) ||
        !row.contains("address") || !row.at("address").is_string()) return missing;
    const auto& props = row.at("properties");
    if (!props.contains("source") || props.at("source") != "window image" ||
        !props.contains("role") || props.at("role") != (icon ? "visual icon" : "visible text") ||
        !props.contains("enabled") || props.at("enabled") != true ||
        !props.contains("app") || props.at("app") != owner) return missing;
    const auto ref = row.at("address").get<std::string>();
    const auto prefix = row.at("name").get<std::string>() + " ";
    static const std::regex id(R"(\[[a-f0-9]{12}\])");
    if (ref.find(prefix) != 0 || !std::regex_match(ref.substr(prefix.size()), id)) return missing;

    if (props.contains("selected") && props.at("selected") == true) {
        if (row.contains("actions") && row.at("actions") != json::array()) return missing;
        return {{"confirmed", true}, {"action", "controls"}, {"already_selected", true}, {"address", ref}};
    }
    if (!row.contains("actions") || row.at("actions") != json::array({"click"})) return missing;
    auto result = dispatch({{"operation", "click"}, {"app", page.at("app")}, {"control", ref}, {"_image_request", true}});
    if (result.contains("error")) return result;
    if (!result.is_object() || result.contains("unconfirmed_change") ||
        !result.contains("action") || result.at("action") != "click" ||
        !result.contains("address") || result.at("address") != ref ||
        !result.contains("confirmed") || result.at("confirmed") != true ||
        (settings && (!result.contains("navigation_selected") || result.at("navigation_selected") != true)))
        return {{"status", "error"}, {"unconfirmed_change", true},
                {"error", settings ? "Settings selection was not verified." : "Visual selection was not verified."}};
    if (icon) {
        result.erase("navigation_open");
        if (app == "Clock" && (label == "navigation menu" || label == "three-line navigation menu" ||
                               label == "three line navigation menu")) {
            auto state = dispatch({{"operation", "controls"}, {"app", app}, {"query", "clock navigation"}});
            if (state.is_object() && !state.contains("error") && state["app"] == "app:time" &&
                state["navigation_open"].is_boolean() && state["section"].is_string())
                result["navigation_open"] = state["navigation_open"];
        }
    }
    // Carry the single measured region through live and persisted activity.
    result["results"] = page.at("results");
    return result;
}

std::string openClockSection(const std::string& request) {
    if (request.size() > 180) return {};
    static const std::regex apostrophe(R"(\xE2\x80\x99)");
    const auto text = std::regex_replace(detail::lowerAscii(detail::trim(request)), apostrophe, "'");
    static const std::regex open(
        R"(^(?:please |can you |could you )?open (?:the )?(?:windows )?clock(?: app)?(?: and |, )(?:show me|go to|switch to|select|open) (?:the )?(world clock|timer|alarm|stopwatch)(?: tab| section)?([.?!]?|[.,]? (?:and )?(?:tell me|check|see) (?:if|whether) (?:it's|it is|the stopwatch is) running[.?]?(?: (?:don't|do not) start or reset it[.]?)?)$)");
    std::smatch match;
    if (!std::regex_match(text, match, open) || (match[2].length() > 1 && match[1] != "stopwatch")) return {};
    auto section = match[1].str();
    section[0] = static_cast<char>(std::toupper(static_cast<unsigned char>(section[0])));
    return section;
}

json navigateClock(const std::string& section, const std::function<json(const json&)>& dispatch,
                   bool openFirst, const std::string& visible) {
    const json failed = {{"status", "error"}, {"error", "Clock navigation was not verified."}};
    if (openFirst) {
        const auto launched = dispatch({{"operation", "open"}, {"query", "Clock"}});
        if (launched.contains("error")) return launched;
        if (!launched.is_object() || !launched.value("confirmed", false) || launched.contains("unconfirmed_change") ||
            launched.value("address", "app:time") != "app:time") return failed;
    }
    const bool menu = section == "Navigation menu";
    auto read = [&]() {
        return dispatch({{"operation", "controls"}, {"app", "Clock"}, {"query", "clock navigation"}});
    };
    auto valid = [](json& state) {
        return state.is_object() && !state.contains("error") && state["app"] == "app:time" &&
               state["navigation_open"].is_boolean() && state["section"].is_string();
    };
    auto state = read();
    if (!valid(state)) return state.contains("error") ? state : failed;
    auto observed = [&](json result) {
        if (section == "Stopwatch" && state.contains("stopwatch_running") && state.at("stopwatch_running").is_boolean())
            result["stopwatch_running"] = state.at("stopwatch_running");
        if (visible.empty()) return result;
        auto image = dispatch({{"operation", "controls"}, {"app", "Clock"},
                               {"query", "visual question Is the " + visible +
                                         " visible? Answer only yes, no or unsure."}});
        if (!image.is_object() || image.contains("error") || image["app"] != "app:time" ||
            image["source"] != "local vision" || !image["observation"].is_string()) return result;
        auto value = detail::lowerAscii(detail::trim(image["observation"].get<std::string>()));
        if (!value.empty() && value.back() == '.') value.pop_back();
        if (value != "yes" && value != "no") return result;
        auto after = read();
        if (valid(after) && after["section"] == section) result["visible"] = value == "yes";
        return result;
    };
    if (menu ? state["navigation_open"] == true : state["section"] == section)
        return observed({{"action", "controls"}, {"confirmed", true}, {"already_selected", true}, {"clock_section", section}});

    // Only poll observations during transitions. Repeating a toggle would close the pane.
    auto verify = [&](bool pane) {
        for (int i = 0; i < 4; ++i) {
            std::this_thread::sleep_for(std::chrono::milliseconds(i ? 100 : 55));
            auto next = read();
            if (valid(next) && (pane ? next["navigation_open"] == true : next["section"] == section)) {
                state = std::move(next);
                return true;
            }
            if (next.contains("error") && next["error"] != "Clock navigation is not stable.") break;
        }
        return false;
    };
    if (state["navigation_open"] == false) {
        auto page = dispatch({{"operation", "controls"}, {"app", "Clock"}, {"query", "Toggle navigation"}});
        if (page.contains("error")) return page;
        if (!page.is_object() || page["app"] != "app:time" || page["total"] != 1 ||
            !page["results"].is_array() || page["results"].size() != 1) return failed;
        auto& row = page["results"][0];
        if (!row.is_object() || row["name"] != "Toggle navigation" || !row["address"].is_string() ||
            !row["properties"].is_object() || row["properties"]["role"] != "button" ||
            row["properties"]["enabled"] != true || row["properties"]["app"] != "time" ||
            !row["actions"].is_array() || std::find(row["actions"].begin(), row["actions"].end(), "click") == row["actions"].end())
            return failed;
        static const std::regex toggle(R"(Toggle navigation \[[a-f0-9]{12}\])");
        if (!std::regex_match(row["address"].get<std::string>(), toggle)) return failed;
        auto click = dispatch({{"operation", "click"}, {"app", "app:time"}, {"control", row["address"]}});
        if (click.contains("error")) return click;
        if (!click.is_object() || click["action"] != "click" || click["address"] != row["address"] || !verify(true))
            return failed;
        if (menu) return {{"action", "click"}, {"confirmed", true}, {"clock_section", section}};
        // UIA exposes all items before the XAML pane finishes sliding.
        // Let the new pixels settle before OCR binds a physical target.
        std::this_thread::sleep_for(std::chrono::milliseconds(300));
    }
    auto result = clickWindowLabel("Clock", section, dispatch);
    if (result.contains("error")) return result;
    if (!verify(false)) return failed;
    result["clock_section"] = section;
    result["detail"] = "Verified " + section + " in Clock.";
    return observed(std::move(result));
}

bool listedDesktopControl(const json& page, const std::string& control) {
    if (control.empty() || !page.is_object() || !page.contains("app") || !page.at("app").is_string() ||
        !page.contains("results") || !page.at("results").is_array()) return false;
    for (const auto& row : page.at("results")) {
        if (row.is_object() && row.contains("address") && row.at("address") == control) return true;
    }
    return false;
}

static bool simpleSettingsTask(const std::string& request, bool app);

bool settingsAppRequest(const std::string& request) {
    if (request.empty() || request.size() > 180) return false;
    const auto text = detail::lowerAscii(detail::trim(request));
    // An explicit app request should keep pc_app even when system tools are enabled.
    // Validate the remaining task with the same vocabulary as a direct settings turn.
    static const std::regex open(R"(^(?:please |can you |could you )?(?:open|launch|start) (?:the )?(?:windows )?settings(?: app)?(?:[.!?]?|(?:,? (?:and |then )?|,)(.+))$)");
    std::smatch match;
    if (std::regex_match(text, match, open))
        return !match[1].matched || simpleSettingsTask(match[1].str(), true);
    // Validate the entire task, including trailing constraints such as "don't change anything".
    static const std::regex within(R"( in (?:the )?(?:windows )?settings(?: app)?\b)");
    if (!std::regex_search(text, match, within)) return false;
    return simpleSettingsTask(match.prefix().str() + match.suffix().str(), true);
}

bool desktopSettingsRequest(const std::string& request) {
    return simpleSettingsTask(request, false);
}

static bool simpleSettingsTask(const std::string& request, bool app) {
    if (request.empty() || request.size() > 180) return false;
    const auto text = detail::lowerAscii(detail::trim(request));
    // Keep open-ended tasks, app-specific settings, files and schedules on the general path.
    static const std::regex setting(R"(\b(volume|dark mode|brightness|mute|unmute)\b)");
    static const std::regex intent(R"(^(?:please |can you |could you )?(?:set|turn|switch|raise|lower|increase|decrease|mute|unmute|enable|disable|check|what|is|if|wait)\b)");
    static const std::regex appToggle(R"(\b(night light|do not disturb)\b)");
    if (!std::regex_search(text, intent)) return false;
    if (!std::regex_search(text, setting) && !(app && std::regex_search(text, appToggle))) return false;
    static const std::set<std::string> words{
        "please", "can", "could", "you", "set", "turn", "switch", "switches", "raise", "lower", "increase",
        "decrease", "mute", "unmute", "enable", "disable", "check", "what", "is", "if", "wait", "for", "up",
        "down", "to", "by", "at", "within", "second", "seconds", "one", "two", "three", "the", "my", "pc",
        "system", "screen", "display", "speaker", "microphone", "mic", "volume", "dark", "mode", "brightness",
        "on", "off", "and", "then", "percent", "otherwise", "don't", "do", "not", "change", "anything",
        "now", "currently"};
    static const std::regex amount("[0-9]{1,3}%?");
    std::istringstream input(text);
    for (std::string word; input >> word;) {
        if (word.find_last_not_of(",.?!") != std::string::npos) word.erase(word.find_last_not_of(",.?!") + 1);
        if (app && (word == "night" || word == "light" || word == "disturb" || word == "slider")) continue;
        if (!words.count(word) && !std::regex_match(word, amount)) return false;
    }
    return true;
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
