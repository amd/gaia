// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// A port of src/gaia/agents/tools/app_help.py and app_help_tools.py. The search
// ranks the same way, so a topic finds the same sections on either agent;
// tests/fixtures/app_help_cases.json holds the Python answers this is tested to.

#include "app_help.h"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <cstddef>
#include <set>
#include <stdexcept>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

namespace gaia {

namespace {

struct SettingsTab {
    const char* id;
    const char* label;
};

struct PlaceEntry {
    const char* id;
    const char* name;
    const char* keywords;
};

struct ControlEntry {
    const char* id;
    const char* name;
    const char* place;
    const char* keywords;
    const char* choices;
};

struct SectionEntry {
    const char* app;
    const char* title;
    const char* text;
    const char* titlePlaces;
    const char* places;
};

#include "app_help_data.inc"

constexpr const char* kCardKind = "app_help";
constexpr const char* kCardKey = "app_card";
constexpr size_t kMaxCardItems = 4;
constexpr size_t kMaxControls = 2;
constexpr size_t kMaxPlaces = 2;
constexpr size_t kMaxSections = 3;

constexpr const char* kAgentUiDocs = "https://amd-gaia.ai/docs/guides/agent-ui";
constexpr const char* kTuiDocs = "https://amd-gaia.ai/docs/guides/tui";

constexpr const char* kAnswerRule =
    "Answer from these sections only, and name buttons and settings exactly as they are written here. If they "
    "don't cover the question, say so.";
constexpr const char* kCardRule =
    "Tell the user it is right here in the chat and they can use it now, and name where it lives in the app too. "
    "You changed nothing and cannot change app settings yourself.";
constexpr const char* kNoTerminalRule =
    "The user is in the desktop app and may have no terminal: give the way inside the app, never a command to "
    "type.";

std::vector<std::string> splitNames(const char* joined) {
    std::vector<std::string> out;
    const std::string all(joined);
    if (all.empty()) return out;
    size_t start = 0;
    for (size_t bar = all.find('|'); bar != std::string::npos; bar = all.find('|', start)) {
        out.push_back(all.substr(start, bar - start));
        start = bar + 1;
    }
    out.push_back(all.substr(start));
    return out;
}

bool endsWith(const std::string& word, const std::string& tail) {
    return word.size() >= tail.size() && word.compare(word.size() - tail.size(), tail.size(), tail) == 0;
}

std::string stem(std::string word) {
    if (word.size() > 4 && endsWith(word, "ing")) return word.substr(0, word.size() - 3);
    if (word.size() > 4 && endsWith(word, "ed")) return word.substr(0, word.size() - 2);
    if (word.size() > 4 && endsWith(word, "ies")) return word.substr(0, word.size() - 3) + "y";
    if (word.size() > 4 && (endsWith(word, "ses") || endsWith(word, "xes") || endsWith(word, "zes") ||
                            endsWith(word, "ches") || endsWith(word, "shes"))) {
        return word.substr(0, word.size() - 2);
    }
    if (word.size() > 3 && endsWith(word, "s") && !endsWith(word, "ss")) return word.substr(0, word.size() - 1);
    return word;
}

// The words of `text` the search counts: lower case, stop words dropped, stemmed.
std::vector<std::string> tokens(const std::string& text) {
    static const std::unordered_set<std::string> stop = {
        "a",   "an",   "and",  "are",   "as",     "at",      "be",       "can",  "do",   "does", "for",
        "from", "gaia", "how", "i",     "in",     "is",      "it",       "me",   "my",   "of",   "on",
        "or",  "s",    "set",  "setting", "settings", "so",  "t",        "that", "the",  "this", "to",
        "turn", "use", "what", "where", "which",  "with",    "you",      "your", "app",  "enable", "disable"};
    std::vector<std::string> out;
    std::string word;
    const auto flush = [&] {
        if (!word.empty() && !stop.count(word)) out.push_back(stem(word));
        word.clear();
    };
    for (unsigned char c : text) {
        if (c >= 'A' && c <= 'Z') {
            word += static_cast<char>(c - 'A' + 'a');
        } else if ((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9')) {
            word += static_cast<char>(c);
        } else {
            flush();
        }
    }
    flush();
    return out;
}

struct Place {
    std::string id;
    std::string name;
    std::vector<std::string> keywords;
};

struct Control {
    std::string id;
    std::string name;
    std::string place;
    std::vector<std::string> keywords;
    std::vector<std::string> choices;
};

struct Section {
    std::string app;
    std::string title;
    std::string text;
    std::unordered_set<std::string> titleWords;
    std::unordered_map<std::string, int> counts;
    size_t length = 1;
    std::vector<std::string> titlePlaces;
    std::vector<std::string> places;
};

struct Catalog {
    std::vector<std::pair<std::string, std::string>> tabs;
    std::vector<Place> places;
    std::vector<Control> controls;
    std::vector<Section> sections;

    const Place& place(const std::string& id) const {
        for (const auto& p : places) {
            if (p.id == id) return p;
        }
        throw std::logic_error("app_help names an unknown place: " + id);
    }
    const Control& control(const std::string& id) const {
        for (const auto& c : controls) {
            if (c.id == id) return c;
        }
        throw std::logic_error("app_help names an unknown control: " + id);
    }
    std::string tabLabel(const std::string& id) const {
        for (const auto& [tab, label] : tabs) {
            if (tab == id) return label;
        }
        return "";
    }
};

const Catalog& catalog() {
    static const Catalog built = [] {
        Catalog c;
        for (const auto& t : kSettingsTabs) c.tabs.emplace_back(t.id, t.label);
        for (const auto& p : kPlaces) c.places.push_back({p.id, p.name, splitNames(p.keywords)});
        for (const auto& k : kControls) {
            c.controls.push_back({k.id, k.name, k.place, splitNames(k.keywords), splitNames(k.choices)});
        }
        for (const auto& s : kSections) {
            Section section;
            section.app = s.app;
            section.title = s.title;
            section.text = s.text;
            for (auto& w : tokens(section.title)) section.titleWords.insert(std::move(w));
            const auto words = tokens(section.text);
            for (const auto& w : words) ++section.counts[w];
            section.length = words.empty() ? 1 : words.size();
            section.titlePlaces = splitNames(s.titlePlaces);
            section.places = splitNames(s.places);
            c.sections.push_back(std::move(section));
        }
        return c;
    }();
    return built;
}

// The Settings tab, or the page, `place` is in: its first two dotted parts.
std::string tabOf(const std::string& place) {
    const size_t first = place.find('.');
    if (first == std::string::npos) return place;
    return place.substr(0, place.find('.', first + 1));
}

template <typename T>
bool contains(const std::vector<T>& items, const T& item) {
    return std::find(items.begin(), items.end(), item) != items.end();
}

std::vector<const Section*> search(const std::string& topic, const std::vector<std::string>& apps,
                                   const std::vector<std::string>& prefer) {
    const Catalog& cat = catalog();
    std::vector<std::string> tabs;
    for (const auto& pid : prefer) {
        const std::string tab = tabOf(pid);
        if (!contains(tabs, tab)) tabs.push_back(tab);
    }
    // A topic that names a tab by another word ("Gmail") is also about the tab.
    std::string labels;
    for (size_t i = 0; i < tabs.size(); ++i) {
        const size_t dot = tabs[i].find('.');
        labels += (i ? " " : "") + (dot == std::string::npos ? std::string() : cat.tabLabel(tabs[i].substr(dot + 1)));
    }
    std::vector<std::string> query;
    for (auto& w : tokens(topic + " " + labels)) {
        if (!contains(query, w)) query.push_back(std::move(w));
    }
    std::vector<const Section*> pool;
    for (const auto& s : cat.sections) {
        if (contains(apps, s.app)) pool.push_back(&s);
    }
    if (query.empty() || pool.empty()) return {};
    size_t total = 0;
    for (const Section* s : pool) total += s->length;
    const double average = static_cast<double>(total) / static_cast<double>(pool.size());
    std::vector<std::pair<std::string, double>> idf;
    for (const auto& word : query) {
        size_t holders = 0;
        for (const Section* s : pool) holders += (s->counts.count(word) || s->titleWords.count(word)) ? 1 : 0;
        if (holders) {
            idf.emplace_back(word, std::log(1 + (static_cast<double>(pool.size() - holders) + 0.5) /
                                                    (static_cast<double>(holders) + 0.5)));
        }
    }
    double topWeight = 1.0;
    if (!idf.empty()) {
        topWeight = idf.front().second;
        for (const auto& [_, weight] : idf) topWeight = (std::max)(topWeight, weight);
    }
    std::vector<std::pair<double, const Section*>> scored;
    for (const Section* section : pool) {
        double score = 0.0;
        const double longness = 1.2 * (0.25 + 0.75 * static_cast<double>(section->length) / average);
        for (const auto& [word, weight] : idf) {
            const auto found = section->counts.find(word);
            const int seen = found == section->counts.end() ? 0 : found->second;
            score += weight * seen * 2.2 / (seen + longness);
            if (section->titleWords.count(word)) score += weight * 1.5;
        }
        const bool aboutTab = std::any_of(tabs.begin(), tabs.end(),
                                          [&](const std::string& t) { return contains(section->titlePlaces, t); });
        if (aboutTab) score = score * 1.5 + 2 * topWeight;
        if (score > 0) scored.emplace_back(score, section);
    }
    std::stable_sort(scored.begin(), scored.end(), [](const auto& a, const auto& b) { return a.first > b.first; });
    std::vector<const Section*> best;
    for (const auto& [_, section] : scored) {
        // One piece of a long section, so three results cover three subjects.
        const bool taken =
            std::any_of(best.begin(), best.end(), [&](const Section* s) { return s->title == section->title; });
        if (!taken) best.push_back(section);
    }
    if (best.size() > kMaxSections) best.resize(kMaxSections);
    return best;
}

// How many of `keywords` have every word in `words`, longer phrases counting more.
size_t matches(const std::vector<std::string>& keywords, const std::unordered_set<std::string>& words) {
    size_t total = 0;
    for (const auto& phrase : keywords) {
        const auto parts = tokens(phrase);
        if (!parts.empty() &&
            std::all_of(parts.begin(), parts.end(), [&](const std::string& p) { return words.count(p) > 0; })) {
            total += parts.size();
        }
    }
    return total;
}

std::unordered_set<std::string> wordSet(const std::string& topic) {
    std::unordered_set<std::string> words;
    for (auto& w : tokens(topic)) words.insert(std::move(w));
    return words;
}

template <typename Item>
std::vector<std::string> ranked(const std::vector<Item>& items, const std::string& topic) {
    const auto words = wordSet(topic);
    std::vector<std::pair<size_t, std::string>> scored;
    for (const auto& item : items) {
        const size_t score = matches(item.keywords, words);
        if (score) scored.emplace_back(score, item.id);
    }
    std::stable_sort(scored.begin(), scored.end(), [](const auto& a, const auto& b) { return a.first > b.first; });
    std::vector<std::string> out;
    for (auto& [_, id] : scored) out.push_back(std::move(id));
    return out;
}

std::vector<std::string> controlsFor(const std::string& topic) {
    auto found = ranked(catalog().controls, topic);
    if (found.size() > kMaxControls) found.resize(kMaxControls);
    return found;
}

std::vector<std::string> namedPlaces(const std::string& topic) { return ranked(catalog().places, topic); }

// Places to offer: those the topic named, then those its best section names.
std::vector<std::string> placesFor(const std::vector<std::string>& named, const std::vector<const Section*>& sections,
                                   const std::vector<std::string>& shown) {
    std::vector<std::string> homes;
    for (const auto& cid : shown) homes.push_back(catalog().control(cid).place);
    std::vector<std::string> candidates = named;
    if (!sections.empty()) {
        candidates.insert(candidates.end(), sections.front()->places.begin(), sections.front()->places.end());
    }
    std::vector<std::string> picked;
    for (const auto& pid : candidates) {
        // One button per tab: a setting inside a tab already opens that tab.
        const bool sameTab = std::any_of(picked.begin(), picked.end(),
                                         [&](const std::string& p) { return tabOf(p) == tabOf(pid); });
        if (contains(homes, pid) || sameTab) continue;
        picked.push_back(pid);
    }
    if (picked.size() > kMaxPlaces) picked.resize(kMaxPlaces);
    return picked;
}

json appHelpCard(const std::vector<std::string>& controls, const std::vector<std::string>& places) {
    json items = json::array();
    std::vector<std::string> seen;
    for (const auto& c : controls) {
        if (!contains(seen, c)) items.push_back({{"setting", c}});
        seen.push_back(c);
    }
    seen.clear();
    for (const auto& p : places) {
        if (!contains(seen, p)) items.push_back({{"open", p}});
        seen.push_back(p);
    }
    while (items.size() > kMaxCardItems) items.erase(items.size() - 1);
    return {{"kind", kCardKind}, {"items", items}};
}

std::string describeCard(const json& card) {
    std::string out;
    for (const auto& item : card["items"]) {
        if (!out.empty()) out += "; ";
        if (item.contains("setting")) {
            const Control& control = catalog().control(item["setting"].get<std::string>());
            std::string offers;
            for (const auto& choice : control.choices) offers += (offers.empty() ? "" : ", ") + choice;
            out += "a control for \"" + control.name + "\"" + (offers.empty() ? "" : " (" + offers + ")");
        } else {
            out += "a button that opens \"" + catalog().place(item["open"].get<std::string>()).name + "\"";
        }
    }
    return out;
}

// Guide text with its blocks of commands to type taken out.
std::string withoutCommands(const std::string& text) {
    static const std::set<std::string> shells = {"bash", "sh", "shell", "powershell", "console"};
    const auto wordChar = [](unsigned char c) { return std::isalnum(c) || c == '_' || c >= 0x80; };
    std::string kept;
    size_t i = 0;
    while (i < text.size()) {
        if (text.compare(i, 3, "```") == 0) {
            size_t end = i + 3;
            while (end < text.size() && wordChar(static_cast<unsigned char>(text[end]))) ++end;
            const size_t close = shells.count(text.substr(i + 3, end - i - 3)) ? text.find("```", end) : std::string::npos;
            if (close != std::string::npos) {
                i = close + 3;
                if (i < text.size() && text[i] == '\n') ++i;
                continue;
            }
        }
        kept += text[i++];
    }
    std::string out;
    size_t newlines = 0;
    for (char c : kept) {
        newlines = c == '\n' ? newlines + 1 : 0;
        if (newlines <= 2) out += c;
    }
    const char* space = " \t\n\r\v\f";
    const size_t first = out.find_first_not_of(space);
    if (first == std::string::npos) return "";
    return out.substr(first, out.find_last_not_of(space) - first + 1);
}

std::string trimmed(const std::string& text) {
    const char* space = " \t\n\r\v\f";
    const size_t first = text.find_first_not_of(space);
    if (first == std::string::npos) return "";
    return text.substr(first, text.find_last_not_of(space) - first + 1);
}

// `text` as Python's repr() writes a str, so the notes read as the Python agent's.
std::string pyRepr(const std::string& text) {
    const char quote = text.find('\'') != std::string::npos && text.find('"') == std::string::npos ? '"' : '\'';
    std::string out(1, quote);
    for (unsigned char c : text) {
        if (c == '\\' || c == static_cast<unsigned char>(quote)) {
            out += '\\';
            out += static_cast<char>(c);
        } else if (c == '\n') {
            out += "\\n";
        } else if (c == '\r') {
            out += "\\r";
        } else if (c == '\t') {
            out += "\\t";
        } else if (c < 0x20 || c == 0x7f) {
            static const char* hex = "0123456789abcdef";
            out += "\\x";
            out += hex[c >> 4];
            out += hex[c & 0xf];
        } else {
            out += static_cast<char>(c);
        }
    }
    return out + quote;
}

std::string pyRepr(const json& value) {
    if (value.is_string()) return pyRepr(value.get<std::string>());
    if (value.is_null()) return "None";
    if (value.is_boolean()) return value.get<bool>() ? "True" : "False";
    return value.dump();
}

const char* appName(const std::string& app) { return app == "tui" ? "GAIA terminal app" : "GAIA desktop app"; }

}  // namespace

json appHelp(const json& topicArg, const std::string& surface) {
    if (!topicArg.is_string() || trimmed(topicArg.get<std::string>()).empty()) {
        return {{"status", "error"},
                {"error", "app_help needs topic as a few words naming what the user asked about; got " +
                              pyRepr(topicArg) + ". Send e.g. topic=\"turn on dark mode\"."}};
    }
    const std::string topic = topicArg.get<std::string>();
    const std::vector<std::string> apps =
        surface == "agent_ui" ? std::vector<std::string>{"agent_ui"}
        : surface == "tui"    ? std::vector<std::string>{"tui"}
                              : std::vector<std::string>{"agent_ui", "tui"};
    const bool inApp = surface == "agent_ui";
    const std::vector<std::string> controls = inApp ? controlsFor(topic) : std::vector<std::string>{};
    const std::vector<std::string> named = contains(apps, std::string("agent_ui")) ? namedPlaces(topic)
                                                                                   : std::vector<std::string>{};
    std::vector<std::string> prefer;
    for (const auto& cid : controls) prefer.push_back(catalog().control(cid).place);
    prefer.insert(prefer.end(), named.begin(), named.end());
    const auto sections = search(topic, apps, prefer);

    json found = json::array();
    for (const Section* s : sections) {
        json where = json::array();
        for (const auto& p : s->places) where.push_back(catalog().place(p).name);
        found.push_back({{"app", appName(s->app)},
                         {"title", s->title},
                         {"where", where},
                         {"text", inApp ? withoutCommands(s->text) : s->text}});
    }
    json result = {{"status", "success"}, {"sections", found}};
    std::vector<std::string> notes;
    if (!sections.empty()) {
        notes.emplace_back(kAnswerRule);
        if (inApp) notes.emplace_back(kNoTerminalRule);
    } else {
        notes.push_back("No guide section matches " + pyRepr(trimmed(topic)) +
                        ". Try once with other words; if that finds nothing, tell the user you don't know and "
                        "point them to " +
                        (surface == "tui" ? kTuiDocs : kAgentUiDocs) + ". Do not guess.");
    }
    if (inApp) {
        const auto places = placesFor(named, sections, controls);
        if (!controls.empty() || !places.empty()) {
            json card = appHelpCard(controls, places);
            notes.push_back("GAIA is showing this in the chat, with your answer: " + describeCard(card) + ". " +
                            kCardRule);
            result[kCardKey] = std::move(card);
        }
    } else if (!sections.empty()) {
        notes.emplace_back("You cannot change app settings. Tell the user where to go, by the names written here.");
    }
    std::string note;
    for (const auto& n : notes) note += (note.empty() ? "" : " ") + n;
    result["note"] = note;
    return result;
}

ToolInfo appHelpTool(std::function<std::string()> surface) {
    ToolInfo info;
    info.name = "app_help";
    info.description =
        "Look up how the GAIA app itself works: its screens, settings, buttons and shortcuts. Call this before "
        "answering any question about using GAIA: where a setting is, how to turn something on or off, how to "
        "switch models, connect an account, pin or find a chat, or what a mode or button means. Never answer "
        "those from memory.";
    info.parameters = {{"topic", ToolParamType::STRING, true,
                        "What the user wants to do or find, in a few words, e.g. \"turn on dark mode\" or "
                        "\"connect Gmail\"."}};
    info.policy = ToolPolicy::ALLOW;
    info.callback = [surface = std::move(surface)](const json& args) -> json {
        return appHelp(args.contains("topic") ? args["topic"] : json(), surface ? surface() : std::string());
    };
    return info;
}

}  // namespace gaia
