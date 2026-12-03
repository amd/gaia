// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/final_check.h"

#include <algorithm>
#include <cctype>
#include <regex>
#include <map>
#include <set>
#include <sstream>

namespace gaia {

namespace {

constexpr size_t kPointChars = 300;     // one decision point as replayed
constexpr size_t kPendingChars = 4000;  // a "sentence" with no end is cut from the front
// A sentence is read for choices only up to as long as one is replayed, from its end: a decision is
// a short sentence, and the either/or pattern costs time that grows fast with length (813 ms at 4 KB).
constexpr size_t kSentenceChars = kPointChars;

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

namespace {

struct Marks {
    bool weighs = false;    // two readings set side by side
    bool settles = false;   // a choice settled by taste or by leaving something out
    bool accepts = false;   // a doubtful result taken as fine ("Good.", "it's the same")
    bool asks = false;      // a question to itself about what the code or task should do
    bool concrete = false;  // names code, a path, a call, an option
    bool aboutTask = false; // weighs it against the task, its words or its tests
};

Marks marksOf(const std::string& sentence) {
    Marks m;
    const std::string s = lowered(sentence);
    // Weighing one reading against another. "Hmm, but" alone is narration: in DeepSWE clack 7 of
    // the 8 replayed lines were "Hmm, but `x` does y", and the choice that failed was not among them.
    static const std::regex weighing(
        R"(\b(?:alternatively|or should\b|or maybe\b|or does (?:it|the|this)|or is (?:it|the|this)|or would\b)"
        R"(|either\b.*\bor\b|either way|ambigu\w*|interpretation|could (?:also )?mean|could also be|)"
        R"(might (?:expect|want|check)|hidden tests? (?:might|may|could|would|will probably|probably)|)"
        R"(not sure (?:whether|if|which)|unclear (?:whether|if|which)|on the other hand|)"
        R"(two (?:options|ways|readings)|which one\b|should it (?:be|return|raise)|do they (?:want|mean)|)"
        R"(does the (?:spec|task) (?:mean|want|say)|or (?:instead|rather)\b|maybe (?:it|we|i|this) should\b|)"
        R"(i'?m torn|on second thought))");
    // Settling by taste, by leaving something out, or by taking a doubtful result as fine.
    static const std::regex settling(
        R"(\b(?:keep it simple|for simplicity|simpler (?:to|approach|option)|let me not\b|let'?s not\b|)"
        R"(not worry about|i'?ll (?:just )?assume|i will assume|let'?s assume|i'?ll go with|let'?s go with|)"
        R"(let me go with|judge?ment call|good enough|probably fine|edge case|i'?ll (?:leave|skip) (?:it|that)|)"
        R"((?:won'?t|don'?t) (?:bother|worry)|let me (?:stop|skip|drop|leave)\b|no need to\b|to be safe|)"
        R"((?:final )?decision:|final decision|i'?ve decided|(?:that|this|it) seems (?:right|fine|ok|correct|reasonable)|)"
        R"(doesn'?t (?:mention|say|require|specify|ask)|(?:isn'?t|is not|not) (?:mentioned|required|specified|asked)))");
    // Taking an answer as fine with nothing checked: weaker, since a check read from the code ends
    // the same way, but it is how effect ("No. Good.") and etree ("it's the same. Good.") settled.
    static const std::regex accepting(R"((?:^|\. )(?:no|yes|ok)?\.? ?good\.?$|(?:that'?s|it'?s) (?:the same|fine)\b)");
    // A question about what the code or task should do: "Should we show the error?", "does `X`
    // have `Y`?" (effect, answered from memory, wrongly).
    static const std::regex asking(
        R"(\b(?:should|does|do|is|are|would|will|can|must|need)\b[^?]{6,}\?\s*$)");
    // A question between two readings: "Should X live on A or on B?"
    static const std::regex either(
        R"(\b(?:should|does|do|is|are|would|will|can)\b[^?]*\b(?:or|instead of|rather than)\b[^?]*\?)");
    m.asks = std::regex_search(s, asking);
    m.weighs = std::regex_search(s, weighing) || std::regex_search(s, either);
    m.settles = std::regex_search(s, settling);
    m.accepts = std::regex_search(s, accepting);
    static const std::regex concrete(R"(`|\w_\w|\w\(|::|\w/\w|\w\.\w|--\w)");
    m.concrete = std::regex_search(sentence, concrete);
    static const std::regex task(
        R"(\b(?:the (?:task|spec|requirements?|contract|description|instructions?|wording)|hidden tests?|a grader|)"
        R"((?:the|a) (?:hidden )?tests? (?:is|might|may|would|could|will|expects?|checks?)))");
    m.aboutTask = std::regex_search(s, task);
    return m;
}

// Sentences from a question to the one that settles it, cut to one point's length: the question's
// start and the settling end are what the replay needs.
std::string joined(const std::vector<std::string>& parts) {
    std::string all;
    for (const auto& p : parts) all += (all.empty() ? "" : " ") + p;
    if (all.size() <= kPointChars) return all;
    const std::string head = clipped(parts.front(), kPointChars / 2);
    std::string tail = parts.back();
    if (parts.size() > 2) tail = parts[parts.size() - 2] + " " + tail;
    const size_t room = kPointChars - (std::min)(head.size(), kPointChars / 2) - 5;
    if (tail.size() > room) {
        size_t from = tail.size() - room;
        while (from < tail.size() && (static_cast<unsigned char>(tail[from]) & 0xC0) == 0x80) ++from;
        tail = "..." + tail.substr(from);
    }
    return head + (head.size() > 3 && head.compare(head.size() - 3, 3, "...") == 0 ? " " : " ... ") + tail;
}

}  // namespace

int DecisionLedger::score(const std::string& sentence) {
    if (sentence.size() < 25) return 0;
    const Marks m = marksOf(sentence);
    if (!m.weighs && !m.settles) return 0;
    int n = 2;
    if (m.weighs && m.settles) ++n;
    if (m.concrete) ++n;
    if (m.aboutTask && (m.weighs || m.settles)) ++n;
    return n;
}

void DecisionLedger::setStep(int step) {
    flush();
    step_ = step;
    recent_.clear();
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
    recent_.clear();
    step_ = 0;
}

void DecisionLedger::consider(const std::string& raw) {
    // Reading the reasoning is a hint for the check, never a reason for the turn to fail.
    try {
        considerSentence(raw);
    } catch (const std::exception&) {
        recent_.clear();
    }
}

void DecisionLedger::considerSentence(const std::string& raw) {
    std::string sentence = trimmed(raw);
    if (sentence.size() > kSentenceChars) {
        size_t from = sentence.size() - kSentenceChars;
        while (from < sentence.size() && (static_cast<unsigned char>(sentence[from]) & 0xC0) == 0x80) ++from;
        sentence = trimmed(sentence.substr(from));
    }
    if (sentence.empty()) return;
    const Marks m = marksOf(sentence);
    // A question settled a few sentences later is one point, and the plainest kind: the model
    // asked what the task wants and answered from taste ("Let me not."), from its own code ("Since
    // Path == OldPath, it's the same. Good.") or from memory ("No. Good.").
    if ((m.settles || m.accepts) && !m.asks) {
        for (size_t j = recent_.size(); j-- > 0;) {
            const Marks q = marksOf(recent_[j]);
            if (!q.asks && !q.weighs) continue;
            std::vector<std::string> parts(recent_.begin() + static_cast<long>(j), recent_.end());
            parts.push_back(sentence);
            bool concrete = m.concrete;
            bool aboutTask = m.aboutTask;
            for (const auto& p : parts) {
                const Marks pm = marksOf(p);
                concrete = concrete || pm.concrete;
                aboutTask = aboutTask || pm.aboutTask;
            }
            // Settled by taste or by leaving it out: the plainest, more so against the task's words.
            // Taken as fine: plain only for a question about what the code or library does.
            const int n = m.settles ? 5 + (concrete ? 1 : 0) + (aboutTask ? 1 : 0) : (concrete ? 3 : 0);
            if (n > 0) keep({step_, joined(parts), n});
            recent_.clear();
            return;
        }
    }
    recent_.push_back(sentence);
    if (recent_.size() > 5) recent_.erase(recent_.begin());
    if (const int n = score(sentence)) keep({step_, clipped(sentence, kPointChars), n});
}

void DecisionLedger::keep(DecisionPoint point) {
    const std::set<std::string> words = wordsOf(point.text);
    for (auto& p : points_) {
        if (overlap(words, wordsOf(p.text)) >= 0.7) {
            // A choice weighed again: keep the plainer telling, at the step it came back.
            if (point.score >= p.score) p = std::move(point);
            return;
        }
    }
    if (points_.size() < kMaxPoints) {
        points_.push_back(std::move(point));
        return;
    }
    // Full: the earliest of the weakest goes, so later decisions are not shut out by early musing.
    auto weakest = std::min_element(points_.begin(), points_.end(),
                                    [](const DecisionPoint& a, const DecisionPoint& b) { return a.score < b.score; });
    if (weakest->score <= point.score) {
        points_.erase(weakest);
        points_.push_back(std::move(point));
    }
}

std::vector<DecisionPoint> DecisionLedger::forReplay(size_t maxItems) const {
    std::vector<DecisionPoint> ranked = points_;
    std::stable_sort(ranked.begin(), ranked.end(), [](const DecisionPoint& a, const DecisionPoint& b) {
        return a.score != b.score ? a.score > b.score : a.step > b.step;
    });
    std::vector<DecisionPoint> out;
    std::map<int, int> perStep;
    for (const auto& p : ranked) {
        if (out.size() >= maxItems) break;
        if (++perStep[p.step] > 2) continue;  // one step's musing doesn't crowd out the rest
        out.push_back(p);
    }
    std::stable_sort(out.begin(), out.end(),
                     [](const DecisionPoint& a, const DecisionPoint& b) { return a.step < b.step; });
    return out;
}

std::string openChoiceRules() {
    return "Where the task leaves a choice open, settle it by evidence, not by what is simpler: first a standard "
           "or format the task names, then how sibling code in this repository does the same thing (extending "
           "code keeps its conventions), then docs and tests. Where nothing decides and accepting both forms is "
           "harmless (an alias, a looser type), accept both; never add a rule the task doesn't state (a special "
           "case, an extra tie-break). Name each choice in your answer.";
}

std::string decisionReplayNote(const std::vector<DecisionPoint>& points) {
    if (points.empty()) return "";
    std::string note = "While working you weighed these readings of the task (step, in your own words):\n";
    for (const auto& p : points) note += "- step " + std::to_string(p.step) + ": \"" + p.text + "\"\n";
    note += "For each, say in a line which reading you took and the evidence for it outside your own code "
            "(keeping the code simple, or agreeing with a test you wrote, is none), and change the work where the "
            "evidence points the other way.";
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

std::string requirementsCheckNote(const std::string& checklistPath, const std::vector<DecisionPoint>& choices) {
    const std::string first =
        checklistPath.empty()
            ? std::string("1) First, briefly, list the checklist")
            : "1) First, with one tool call and little reasoning, write the checklist to the file " + checklistPath +
                  " (outside the project, so it is not part of your change)";
    const std::string replay = decisionReplayNote(choices);
    return "[Check before finishing] Nobody checks this run's work after you, so check it once now. " + first +
           ": one line for each requirement, limit and output the task states, as `R1 | \"the task's own words\" | "
           "test: <the test or command that checks it> | status: "
           "untested`. 2) Take the items a few per reply: test each with a tool and set its status to pass or "
           "fail. Test from the task's words, not from your code: each expected value written from the task "
           "before you run the code, never copied from what it returns; each example the task gives, exactly as "
           "given; each exact format and name it gives; each case it names, the default case (an option off, "
           "empty input) and the error paths as well as the main one; the features it lists used together; and, "
           "where it names concurrency or two ends, both running at once. Use the repository's own test helpers. "
           "Where the task gives a command or formula for a measurement, run exactly that on the final output. A "
           "failing check is real until the task's words show otherwise: change the work, don't explain it away. "
           "3) Confirm each output file the task names is where it says, meet any time limit it states (never by "
           "doing less of the work), and run the project's whole existing test suite, every package of it, not "
           "only your own tests, on exactly what you leave.\n\n" +
           (replay.empty() ? "" : replay + " ") + openChoiceRules() +
           "\n\nThen give your whole final answer again, with the result itself in it.";
}

}  // namespace gaia
