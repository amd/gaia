// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/final_check.h"

#include <algorithm>
#include <cctype>
#include <regex>
#include <set>
#include <sstream>

namespace gaia {

namespace {

constexpr size_t kPointChars = 300;     // one decision point as replayed
constexpr size_t kPendingChars = 4000;  // a "sentence" with no end is cut from the front

std::string lowered(std::string s) {
    std::transform(s.begin(), s.end(), s.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    return s;
}

std::string trimmed(const std::string& s) {
    const size_t a = s.find_first_not_of(" \t\r\n*->#`\"'");
    if (a == std::string::npos) return "";
    const size_t b = s.find_last_not_of(" \t\r\n");
    return s.substr(a, b - a + 1);
}

// text cut to at most `max` bytes on a UTF-8 character boundary, marked when cut.
std::string clipped(const std::string& text, size_t max) {
    if (text.size() <= max) return text;
    size_t cut = max;
    while (cut > 0 && (static_cast<unsigned char>(text[cut]) & 0xC0) == 0x80) --cut;
    return text.substr(0, cut) + "...";
}

// The words of a sentence, for telling near-repeats apart ("Hmm, but..." looped in csstree).
std::set<std::string> wordsOf(const std::string& text) {
    std::set<std::string> out;
    std::string word;
    for (const char ch : text) {
        if (std::isalnum(static_cast<unsigned char>(ch)) || ch == '_') {
            word += static_cast<char>(std::tolower(static_cast<unsigned char>(ch)));
        } else if (!word.empty()) {
            if (word.size() > 2) out.insert(word);
            word.clear();
        }
    }
    if (word.size() > 2) out.insert(word);
    return out;
}

double overlap(const std::set<std::string>& a, const std::set<std::string>& b) {
    if (a.empty() || b.empty()) return 0;
    size_t shared = 0;
    for (const auto& w : a) shared += b.count(w);
    return static_cast<double>(shared) / static_cast<double>(std::min(a.size(), b.size()));
}

bool sentenceEnds(const std::string& text, size_t i) {
    const char ch = text[i];
    if (ch == '\n') return true;
    if (ch != '.' && ch != '?' && ch != '!') return false;
    // `a.b`, `1.5` and `...` inside a sentence are not its end.
    return i + 1 < text.size() && (text[i + 1] == ' ' || text[i + 1] == '\n' || text[i + 1] == '\t');
}

}  // namespace

int DecisionLedger::score(const std::string& sentence) {
    if (sentence.size() < 25) return 0;
    const std::string s = lowered(sentence);
    // Weighing one reading against another.
    static const std::regex weighing(
        R"(\b(?:alternatively|or should\b|or maybe\b|or does (?:it|the|this)|or is (?:it|the|this)|or would\b)"
        R"(|either\b.*\bor\b|either way|ambigu\w*|interpretation|could (?:also )?mean|could also be|)"
        R"(might (?:expect|want|check|test)|hidden tests?|the tests? (?:might|may|probably|could|would)|)"
        R"(not sure (?:whether|if|which)|unclear (?:whether|if|which)|on the other hand|hmm,? but|)"
        R"(two (?:options|ways|readings)|which one\b|should it (?:be|return|raise)|do they (?:want|mean)|)"
        R"(does the (?:spec|task) (?:mean|want|say)|or (?:instead|rather)\b))");
    // Settling a choice by taste rather than by evidence.
    static const std::regex settling(
        R"(\b(?:keep it simple|for simplicity|simpler (?:to|approach|option)|let me not worry|not worry about|)"
        R"(i'?ll (?:just )?assume|i will assume|let'?s assume|i'?ll go with|let'?s go with|let me go with|)"
        R"(judge?ment call|good enough|probably fine|edge case|i'?ll (?:leave|skip) (?:it|that)|)"
        R"((?:won'?t|don'?t) (?:bother|worry)))");
    // A question between two readings: "Should X live on A or on B?"
    static const std::regex either(
        R"(\b(?:should|does|do|is|are|would|will|can)\b[^?]*\bor\b[^?]*\?)");
    const bool weighs = std::regex_search(s, weighing) || std::regex_search(s, either);
    const bool settles = std::regex_search(s, settling);
    if (!weighs && !settles) return 0;
    int n = 2;
    if (weighs && settles) ++n;
    // Names something concrete: code, a path, a call, an option.
    static const std::regex concrete(R"(`|\w_\w|\w\(|::|\w/\w|\w\.\w|--\w)");
    if (std::regex_search(sentence, concrete)) ++n;
    return n;
}

void DecisionLedger::setStep(int step) {
    flush();
    step_ = step;
}

void DecisionLedger::feed(const std::string& piece) {
    pending_ += piece;
    size_t start = 0;
    for (size_t i = 0; i < pending_.size(); ++i) {
        if (!sentenceEnds(pending_, i)) continue;
        consider(pending_.substr(start, i + 1 - start));
        start = i + 1;
    }
    pending_.erase(0, start);
    if (pending_.size() > kPendingChars) pending_.erase(0, pending_.size() - kPendingChars / 2);
}

void DecisionLedger::flush() {
    if (!pending_.empty()) consider(pending_);
    pending_.clear();
}

void DecisionLedger::clear() {
    pending_.clear();
    points_.clear();
    step_ = 0;
}

void DecisionLedger::consider(const std::string& raw) {
    const std::string sentence = trimmed(raw);
    const int n = score(sentence);
    if (n == 0) return;
    const std::set<std::string> words = wordsOf(sentence);
    for (auto& p : points_) {
        if (overlap(words, wordsOf(p.text)) >= 0.7) {
            // A choice weighed again: keep the plainer telling, at the step it came back.
            if (n > p.score) p = {step_, clipped(sentence, kPointChars), n};
            return;
        }
    }
    DecisionPoint point{step_, clipped(sentence, kPointChars), n};
    if (points_.size() < kMaxPoints) {
        points_.push_back(std::move(point));
        return;
    }
    auto weakest = std::min_element(points_.begin(), points_.end(),
                                    [](const DecisionPoint& a, const DecisionPoint& b) { return a.score < b.score; });
    if (weakest->score < n) {
        points_.erase(weakest);
        points_.push_back(std::move(point));
    }
}

std::vector<DecisionPoint> DecisionLedger::forReplay(size_t maxItems) const {
    std::vector<DecisionPoint> out = points_;
    std::stable_sort(out.begin(), out.end(),
                     [](const DecisionPoint& a, const DecisionPoint& b) { return a.score > b.score; });
    if (out.size() > maxItems) out.resize(maxItems);
    std::stable_sort(out.begin(), out.end(),
                     [](const DecisionPoint& a, const DecisionPoint& b) { return a.step < b.step; });
    return out;
}

std::string openChoiceRules() {
    return "Where the task leaves a choice open, settle it by evidence, never by what is simpler: (a) look in "
           "this order: a standard, namespace or format the task names (an RFC, a spec, a protocol), then how "
           "sibling code in this repository does the same thing (where options like it live, how errors like it "
           "behave in each mode, the markup, class names and output shape existing code produces), then docs, "
           "examples and tests; (b) where both readings can hold at once (an extra route or alias, accepting both "
           "forms, a looser type), implement both; (c) otherwise take the reading the evidence supports, and name "
           "the choice in your answer. Extending existing code keeps its conventions. Never invent behaviour the "
           "task doesn't state (an extra tie-break, a special case, a new rule): fall back to the rule the task "
           "already gives.";
}

std::string decisionReplayNote(const std::vector<DecisionPoint>& points) {
    if (points.empty()) return "";
    std::string note =
        "[Check before finishing: open choices] While working you weighed these readings of the task (step, in "
        "your own words):\n";
    for (const auto& p : points) note += "- step " + std::to_string(p.step) + ": \"" + p.text + "\"\n";
    note += "For each one, say in a line which reading you took and what evidence, outside your own code, "
            "supports it; a choice made to keep the code simple, or because a test you wrote agrees, has none. " +
            openChoiceRules() +
            " Change the work where the evidence points the other way, test it, and run the whole suite again. "
            "Then give your whole final answer again.";
    return note;
}

std::vector<ChecklistItem> parseChecklist(const std::string& text) {
    std::vector<ChecklistItem> items;
    static const std::regex head(R"(^\s*(?:[-*]\s*)?(?:\[[ xX]?\]\s*)?\**\[?(R\d+)\]?\**\b)", std::regex::icase);
    static const std::regex testField(R"(^\s*tests?\s*:\s*(.*)$)", std::regex::icase);
    static const std::regex statusField(R"(^\s*status\s*:\s*([A-Za-z/-]*))", std::regex::icase);
    std::istringstream in(text);
    std::string line;
    while (std::getline(in, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        std::smatch m;
        if (!std::regex_search(line, m, head)) continue;
        ChecklistItem item;
        item.id = m[1].str();
        item.id[0] = 'R';
        item.line = clipped(trimmed(line), 240);
        std::string field;
        std::istringstream fields(line);
        while (std::getline(fields, field, '|')) {
            std::smatch f;
            if (std::regex_search(field, f, testField)) item.test = trimmed(f[1].str());
            if (std::regex_search(field, f, statusField)) item.status = lowered(f[1].str());
        }
        items.push_back(std::move(item));
    }
    return items;
}

std::string checklistGaps(const std::vector<ChecklistItem>& items, const std::string& path) {
    const std::string where = path.empty() ? "in your reply" : "in " + path;
    if (items.empty()) {
        return "There is no checklist " + where +
               ": no line starts with a requirement id (R1, R2, ...). Write it now, one line per requirement the "
               "task states, as `R1 | \"the task's words\" | test: <the test or command that checks it> | status: "
               "pass or fail`, check each item with a tool, then give your whole answer again.";
    }
    static const std::set<std::string> done = {"pass", "passed", "passes", "ok", "done", "n/a", "na"};
    static const std::set<std::string> noTest = {"", "none", "-", "n/a", "na", "tbd", "todo", "?"};
    std::vector<std::string> open;
    for (const auto& item : items) {
        const bool notApplicable = item.status == "n/a" || item.status == "na";
        if (!done.count(item.status)) {
            open.push_back(item.id + " (status: " + (item.status.empty() ? "none" : item.status) + ")");
        } else if (!notApplicable && noTest.count(lowered(item.test))) {
            open.push_back(item.id + " (no test named)");
        }
    }
    if (open.empty()) return "";
    std::string list;
    for (size_t i = 0; i < open.size() && i < 12; ++i) list += (i ? ", " : "") + open[i];
    if (open.size() > 12) list += " and " + std::to_string(open.size() - 12) + " more";
    return "Your checklist " + where + " still has requirements with no passing test: " + list +
           ". Take them one at a time: test each from the task's words, fix what fails, and update its line to "
           "status: pass (or n/a, with the reason, for one that is not behaviour, such as wording in a doc). Then "
           "give your whole answer again.";
}

std::string requirementsCheckNote(const std::string& checklistPath) {
    const std::string first =
        checklistPath.empty()
            ? std::string("1) First, briefly, list the checklist")
            : "1) First, with one tool call and little reasoning, write the checklist to the file " + checklistPath +
                  " (outside the project, so it is not part of your change)";
    return "[Check before finishing] Nobody can check this run's work after you, so check it once now, one item at "
           "a time. " +
           first +
           ": one line for every requirement, limit and expected output the task states (names, formats, numbers "
           "and ranges, files and where they go, each case, error, state or mode it names), as `R1 | \"the task's "
           "own words\" | test: <the test or command that checks it> | status: untested`. Then take the items in "
           "order, a few per reply: check each with a tool and set its status to pass or fail. 2) Check with tools: "
           "run the program, any checker or test the task names, and the project's whole existing test suite: every "
           "package of a workspace or monorepo (cargo test --workspace, not -p one package), not only the parts "
           "you changed or tests you wrote; confirm every output file the task names exists where it says; time "
           "the commands the task says will be run: meet any time limit it states with room to spare, and "
           "otherwise make each finish within a few seconds (graders often allow little more), never by doing "
           "less of the work, fewer iterations or samples, or a less exact result than the task asks for; compare "
           "every stated limit against the actual output. Hidden tests check what the task states, so test it "
           "from the task's words, not from your code: each expected value written from the task's wording before "
           "you run the code, never copied from what it returns, and every example the task gives as a test "
           "exactly as given where its wording fixes the values (an illustrative or shortened one isn't exact); "
           "one assertion for each exact format, field name, structure and order it gives; one test for each case, "
           "type or value it names (each kind of conflict, error, state or mode, in each situation it describes), "
           "and say in the answer which have none; the features it lists used together, not only one at a time; "
           "each new function, field or option also in its default case (the option off or unset, a plain setup, "
           "empty input, a single item), not only switched on; error and early-exit paths of every promise it "
           "makes (a resource closed, a task cancelled, cleanup done) as well as the success path; and, where it "
           "mentions threads, concurrency, simultaneous use or two ends (a client and a server, two peers), both "
           "ends running at once in threads: act from both sides at the same time, fill every buffer, window or "
           "limit and drain it again, send a payload far larger than any buffer or window (hundreds of KB) while "
           "the other side reads and compare the received bytes exactly, and close one side while the other is "
           "still busy, repeated. Use the repository's own test helpers and idioms, which check the value and the "
           "error together. Where the task gives an exact command, tool, flags or formula for a measurement, run "
           "exactly that on the final result and compare each number it prints with the stated limit: a "
           "requirement is checked only by such output. Read what you measure from the final output files "
           "themselves, finding each part the task defines (such as the part of a sequence that matches another) "
           "in them again, by the task's own definition, command or tool for it where it gives one, not from your "
           "own design's variables. A failure a check reports is real until the task's own wording shows "
           "otherwise: don't explain a failing check away, change the work. 3) Fix whatever fails or is missing. "
           "Test files you added only to check your work: remove them unless the task asks for tests (hidden "
           "tests may replace files of the same name), and any you keep must build on their own. Last, after any "
           "commit, rename or deletion, build and run the whole suite once more on exactly what you leave. Then "
           "give your whole final answer again, with the result itself in it, not only that it checks out.";
}

}  // namespace gaia
