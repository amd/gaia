// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Ported from Python: src/gaia/agents/base/plan_tracker.py. The scanners are
// written by hand: std::regex recurses per character and has no lookbehind.

#include "gaia/plan_tracker.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <stdexcept>

namespace gaia {

const char* const kPlanInstruction =
    "==== PLANS ====\n"
    "Every time the user sends a request that needs three or more steps, begin "
    "your reply to that request with the line 'Plan:' and a short numbered list "
    "of every step in plain words, naming the file or page each step works on. "
    "Make your first tool call in that same reply. This applies to each new "
    "request in a conversation, not only the first. Write no plan for simpler "
    "requests. If what you find changes the steps, open that reply with "
    "'Plan:' and the whole list again, done steps included; otherwise never "
    "repeat the plan.";

const char* const kPlanRevise =
    "[Agent note] This step of your plan failed: {step}\n"
    "If that changes what is left to do, open your next reply with 'Plan:' and "
    "the whole revised list, then continue with your next tool call.";

const char* const kPlanHint = "\n\n(If this takes three or more steps, open your reply with the Plan: list.)";

const char* const kPlanReminder =
    "[Agent note] The request you are working on now has several steps and has "
    "no plan yet. Start your next reply with the line 'Plan:' and a short "
    "numbered list of every step of this request in plain words, then continue "
    "with your next tool call in that same reply.";

namespace {

constexpr size_t kMinSteps = kPlanMinSteps;
constexpr size_t kMaxSteps = 12;
constexpr size_t kMaxStepChars = 120;
// A line longer than this is never a plan heading or step, and is not scanned.
constexpr size_t kMaxLine = 400;
// A whole plan on one line is longer than any heading or step line.
constexpr size_t kMaxInline = 2000;
// Tool calls into a request, with no plan, before the one reminder.
constexpr int kRemindAfterCalls = 2;

const char kThinkOpen[] = "<think>";
const char kThinkClose[] = "</think>";

// Bookkeeping tools: they neither count toward the reminder nor tick a step.
const std::set<std::string> kIgnoredTools = {"update_tasks", "load_tools", "load_skill", "read_tool_output"};
// What a tool works on, not what it does: never the verb a step is matched by.
const std::set<std::string> kToolNouns = {"file", "files", "web",  "git",   "bash",   "env",  "image", "task",
                                          "tasks", "code", "codebase", "skill", "skills", "tool", "output", "page"};
// Arguments that carry what is written, not what is worked on.
const std::set<std::string> kContentArgs = {"content", "new_content", "old_content", "text", "body",
                                            "code",    "data",        "old_string",  "new_string"};

const char* const kChangeWords[] = {"write",   "save",    "update",    "fix",    "create", "add",    "append", "edit",
                                    "modify",  "change",  "replace",   "delete", "remove", "rename", "move",   "correct",
                                    "adjust",  "rewrite", "overwrite", "patch",  "insert", "store",  "record"};
// A change step with one of these also reads something it names.
const char* const kReadWords[] = {"read", "open", "check", "compare", "review", "look",
                                  "scan", "search", "find", "from", "using", "based on"};

bool isSpace(char c) { return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\v' || c == '\f'; }
bool isAlpha(char c) { return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z'); }
bool isDigit(char c) { return c >= '0' && c <= '9'; }
bool isAsciiWord(char c) { return isAlpha(c) || isDigit(c) || c == '_'; }
// A letter of any script counts as part of a word, as it does for Python's \w.
bool isWord(char c) { return isAsciiWord(c) || (static_cast<unsigned char>(c) & 0x80) != 0; }
bool isContinuation(char c) { return (static_cast<unsigned char>(c) & 0xC0) == 0x80; }

std::string lower(std::string s) {
    for (auto& c : s) {
        if (c >= 'A' && c <= 'Z') c = static_cast<char>(c - 'A' + 'a');
    }
    return s;
}

std::string strip(const std::string& s) {
    size_t a = 0, b = s.size();
    while (a < b && isSpace(s[a])) ++a;
    while (b > a && isSpace(s[b - 1])) --b;
    return s.substr(a, b - a);
}

size_t codePoints(const std::string& s) {
    size_t n = 0;
    for (const char c : s) {
        if (!isContinuation(c)) ++n;
    }
    return n;
}

// One code point forward from `i`.
size_t nextPoint(const std::string& s, size_t i) {
    ++i;
    while (i < s.size() && isContinuation(s[i])) ++i;
    return i;
}

std::string collapse(const std::string& s) {
    std::string out;
    bool gap = false;
    for (const char c : s) {
        if (isSpace(c)) {
            gap = !out.empty();
            continue;
        }
        if (gap) out.push_back(' ');
        gap = false;
        out.push_back(c);
    }
    return out;
}

bool startsWithNoCase(const std::string& s, size_t at, const char* word) {
    size_t i = 0;
    for (; word[i] != '\0'; ++i) {
        if (at + i >= s.size()) return false;
        char c = s[at + i];
        if (c >= 'A' && c <= 'Z') c = static_cast<char>(c - 'A' + 'a');
        if (c != word[i]) return false;
    }
    return true;
}

// Whether `word` (lower case) stands in `text` (lower case) as a whole word.
bool hasWord(const std::string& text, const std::string& word) {
    if (word.empty()) return false;
    for (size_t at = text.find(word); at != std::string::npos; at = text.find(word, at + 1)) {
        const size_t end = at + word.size();
        if ((at == 0 || !isWord(text[at - 1])) && (end == text.size() || !isWord(text[end]))) return true;
    }
    return false;
}

std::vector<std::string> splitLines(const std::string& text, bool keepEnds) {
    std::vector<std::string> lines;
    size_t start = 0;
    for (size_t i = 0; i < text.size(); ++i) {
        if (text[i] != '\n' && text[i] != '\r') continue;
        size_t end = i + 1;
        if (text[i] == '\r' && end < text.size() && text[end] == '\n') ++end;
        lines.push_back(text.substr(start, (keepEnds ? end : i) - start));
        start = end;
        i = end - 1;
    }
    if (start < text.size()) lines.push_back(text.substr(start));
    return lines;
}

// Up to `most` non-word code points from `i`; returns the index after them.
size_t skipNonWord(const std::string& s, size_t i, size_t most) {
    for (size_t n = 0; n < most && i < s.size() && !isAsciiWord(s[i]); ++n) i = nextPoint(s, i);
    return i;
}

// "Plan", "**Plan:**", "## Plan" on a line of its own.
bool isHead(const std::string& rawLine) {
    if (codePoints(rawLine) > kMaxLine) return false;
    const std::string line = strip(rawLine);
    size_t i = skipNonWord(line, 0, 8);
    if (!startsWithNoCase(line, i, "plan")) return false;
    i += 4;
    return skipNonWord(line, i, 8) == line.size();
}

// The index where the steps of a one-line plan start ("Plan: 1. a 2. b"), if it is one.
std::optional<size_t> inlineHeadEnd(const std::string& line) {
    size_t i = skipNonWord(line, 0, 8);
    if (!startsWithNoCase(line, i, "plan")) return std::nullopt;
    i += 4;
    for (size_t a = 0; a <= 3; ++a) {
        const size_t colon = skipNonWord(line, i, a);
        if (colon >= line.size() || line[colon] != ':') continue;
        for (size_t b = 0; b <= 3; ++b) {
            const size_t one = skipNonWord(line, colon + 1, b);
            if (one + 2 < line.size() && line[one] == '1' && (line[one + 1] == '.' || line[one + 1] == ')') &&
                (line[one + 2] == ' ' || line[one + 2] == '\t')) {
                return one;
            }
        }
    }
    return std::nullopt;
}

// Whether a reply that starts with `text` may still turn out to open with a plan heading.
bool mayOpenWithPlan(const std::string& text) {
    size_t i = 0;
    while (i < text.size() && isSpace(text[i])) ++i;
    i = skipNonWord(text, i, 8);
    static const char kWord[] = "plan";
    for (size_t k = 0; k < 4; ++k, ++i) {
        if (i >= text.size()) return true;
        if (!startsWithNoCase(text, i, std::string(1, kWord[k]).c_str())) return false;
    }
    return i >= text.size() || !isAsciiWord(text[i]);
}

// "  3. Write the list" -> "Write the list".
std::optional<std::string> numbered(const std::string& line) {
    size_t i = 0;
    while (i < 3 && i < line.size() && line[i] == ' ') ++i;
    size_t digits = 0;
    while (i < line.size() && isDigit(line[i]) && digits < 3) {
        ++i;
        ++digits;
    }
    if (digits < 1 || digits > 2) return std::nullopt;
    if (i >= line.size() || (line[i] != '.' && line[i] != ')')) return std::nullopt;
    ++i;
    const size_t gap = i;
    while (i < line.size() && (line[i] == ' ' || line[i] == '\t')) ++i;
    if (i == gap) return std::nullopt;
    const std::string item = strip(line.substr(i));
    if (item.empty()) return std::nullopt;
    return item;
}

// "- Write the list" -> "Write the list".
std::optional<std::string> bullet(const std::string& line) {
    size_t i = 0;
    if (i < line.size() && line[i] == ' ') ++i;
    if (i >= line.size()) return std::nullopt;
    if (line[i] == '-' || line[i] == '*') {
        ++i;
    } else if (line.compare(i, 3, "\xE2\x80\xA2") == 0) {
        i += 3;
    } else {
        return std::nullopt;
    }
    const size_t gap = i;
    while (i < line.size() && (line[i] == ' ' || line[i] == '\t')) ++i;
    if (i == gap) return std::nullopt;
    const std::string item = strip(line.substr(i));
    if (item.empty()) return std::nullopt;
    return item;
}

// The steps of a plan written on one line. Only numbers counting up from 1
// split it, so a number inside a step ("Keep 2. versions") stays in that step.
std::vector<std::string> inlinePlan(const std::string& rawLine) {
    const std::string line = strip(rawLine);
    if (codePoints(line) > kMaxInline) return {};
    const std::optional<size_t> head = inlineHeadEnd(line);
    if (!head) return {};
    const std::string rest = line.substr(*head);
    std::vector<std::pair<size_t, size_t>> cuts;  // where each counted number starts and ends
    for (size_t p = 0; p < rest.size();) {
        if (!(p == 0 || isSpace(rest[p - 1])) || !isDigit(rest[p])) {
            ++p;
            continue;
        }
        size_t q = p;
        while (q < rest.size() && isDigit(rest[q])) ++q;
        size_t r = q;
        if (q - p <= 2 && r < rest.size() && (rest[r] == '.' || rest[r] == ')')) {
            ++r;
            const size_t gap = r;
            while (r < rest.size() && (rest[r] == ' ' || rest[r] == '\t')) ++r;
            if (r > gap) {
                if (std::stoul(rest.substr(p, q - p)) == cuts.size() + 1) cuts.emplace_back(p, r);
                p = r;
                continue;
            }
        }
        p = q;
    }
    std::vector<std::string> items;
    for (size_t i = 0; i < cuts.size(); ++i) {
        const size_t end = i + 1 < cuts.size() ? cuts[i + 1].first : rest.size();
        const std::string item = strip(rest.substr(cuts[i].second, end - cuts[i].second));
        if (!item.empty()) items.push_back(item);
    }
    return items;
}

// The list under the heading at `start`: its items and the index after it.
// The first item fixes the style; with numbered items, bullets are sub-points.
std::pair<std::vector<std::string>, size_t> block(const std::vector<std::string>& lines, size_t start) {
    std::vector<std::string> items;
    enum class Style { None, Numbered, Bullet } style = Style::None;
    size_t end = start + 1;
    for (size_t j = start + 1; j < lines.size(); ++j) {
        const std::string& line = lines[j];
        if (codePoints(line) > kMaxLine) break;
        const std::optional<std::string> num = numbered(line);
        const std::optional<std::string> bul = bullet(line);
        if (style == Style::None && (num || bul)) style = num ? Style::Numbered : Style::Bullet;
        const std::optional<std::string>& item = style == Style::Numbered ? num : bul;
        if (style != Style::None && item) {
            items.push_back(*item);
            end = j + 1;
        } else if (strip(line).empty() ||
                   (!items.empty() && (num || bul || line[0] == ' ' || line[0] == '\t'))) {
            if (!items.empty()) end = j + 1;
        } else {
            break;
        }
    }
    return {items, end};
}

// The plan that starts at line `i`, and the index after it; no plan is empty.
std::pair<std::vector<std::string>, size_t> planAt(const std::vector<std::string>& lines, size_t i) {
    if (isHead(lines[i])) return block(lines, i);
    return {inlinePlan(lines[i]), i + 1};
}

std::string stripWww(std::string host) {
    host = lower(std::move(host));
    return host.rfind("www.", 0) == 0 ? host.substr(4) : host;
}

std::string rstripSlashDot(std::string s) {
    while (!s.empty() && (s.back() == '/' || s.back() == '.')) s.pop_back();
    return s;
}

// `text` with each email address blanked: its domain is not a page to open.
std::string withoutEmails(std::string text) {
    const auto local = [](char c) { return isWord(c) || c == '.' || c == '+' || c == '-'; };
    const auto label = [](char c) { return isWord(c) || c == '-'; };
    for (size_t at = text.find('@'); at != std::string::npos; at = text.find('@', at + 1)) {
        size_t a = at;
        while (a > 0 && local(text[a - 1])) --a;
        size_t r = at + 1;
        while (r < text.size() && label(text[r])) ++r;
        if (a == at || r == at + 1) continue;
        int dots = 0;
        while (r + 1 < text.size() && text[r] == '.' && label(text[r + 1])) {
            ++r;
            while (r < text.size() && label(text[r])) ++r;
            ++dots;
        }
        if (dots == 0) continue;
        for (size_t i = a; i < r; ++i) text[i] = ' ';
        at = r - 1;
    }
    return text;
}

// File names in `text`, lower-cased: name.ext with a 2-5 letter extension.
std::vector<std::string> filesIn(const std::string& t) {
    std::vector<std::string> out;
    const auto inRun = [](char c) { return isWord(c) || c == '.' || c == '-'; };
    for (size_t i = 0; i < t.size();) {
        if (!isWord(t[i])) {
            ++i;
            continue;
        }
        size_t e = i;
        while (e < t.size() && inRun(t[e])) ++e;
        size_t found = 0;
        for (size_t b = e; b >= i + 4 && found == 0; --b) {
            if (b < t.size() && isWord(t[b])) continue;
            const size_t dot = t.rfind('.', b - 1);
            if (dot == std::string::npos || dot <= i) continue;
            const size_t ext = b - dot - 1;
            if (ext < 2 || ext > 5) continue;
            if (!std::all_of(t.begin() + static_cast<std::ptrdiff_t>(dot) + 1, t.begin() + static_cast<std::ptrdiff_t>(b),
                             isAlpha)) {
                continue;
            }
            if (t[dot - 1] == '.' || t.substr(i, dot - i).find("..") != std::string::npos) continue;
            found = b;
        }
        if (found == 0) {
            ++i;
            continue;
        }
        out.push_back(lower(t.substr(i, found - i)));
        i = found;
    }
    return out;
}

// Where the host that ends at `slash` starts, if the text before it is one (name.tld).
std::optional<size_t> hostStart(const std::string& t, size_t slash) {
    const auto inLabel = [](char c) { return isWord(c) || c == '-'; };
    size_t tld = slash;
    while (tld > 0 && isAlpha(t[tld - 1])) --tld;
    const size_t letters = slash - tld;
    if (letters < 2 || letters > 8 || tld == 0 || t[tld - 1] != '.') return std::nullopt;
    size_t start = tld;
    for (;;) {
        // One more label and its dot to the left of `start`.
        size_t a = start - 1;
        while (a > 0 && inLabel(t[a - 1])) --a;
        if (a == start - 1) break;
        start = a;
        if (start == 0 || t[start - 1] != '.') break;
    }
    if (start == tld) return std::nullopt;
    return start;
}

std::string truncateStep(const std::string& text) {
    if (codePoints(text) <= kMaxStepChars) return text;
    size_t i = 0;
    for (size_t n = 0; n < kMaxStepChars - 1 && i < text.size(); ++n) i = nextPoint(text, i);
    std::string cut = text.substr(0, i);
    while (!cut.empty() && isSpace(cut.back())) cut.pop_back();
    return cut + "\xE2\x80\xA6";
}

std::vector<std::string> wordsOf(const std::string& text);

// Whether a call's folder is the one a step named ("" is no folder given).
// "My Documents" is what a step means by "Documents/report.docx".
bool inFolder(const std::string& found, const std::string& named) {
    if (found.empty() || found == named) return true;
    if (found.size() <= named.size() || found.compare(found.size() - named.size(), named.size(), named) != 0) {
        return false;
    }
    return !isAsciiWord(found[found.size() - named.size() - 1]);
}

// Two step texts that differ only in case and punctuation.
bool sameWords(const std::string& a, const std::string& b) {
    return wordsOf(lower(a)) == wordsOf(lower(b));
}

std::vector<std::string> wordsOf(const std::string& text) {
    std::vector<std::string> out;
    for (size_t i = 0; i < text.size();) {
        if (!isWord(text[i])) {
            ++i;
            continue;
        }
        size_t e = i;
        while (e < text.size() && isWord(text[e])) ++e;
        out.push_back(text.substr(i, e - i));
        i = e;
    }
    return out;
}

std::vector<std::string> splitSpaces(const std::string& text) {
    std::vector<std::string> out;
    for (size_t i = 0; i < text.size();) {
        if (text[i] == ' ') {
            ++i;
            continue;
        }
        size_t e = text.find(' ', i);
        if (e == std::string::npos) e = text.size();
        out.push_back(text.substr(i, e - i));
        i = e;
    }
    return out;
}

// "Read it (done)", "Read it (done)." and "Read it (done above)" -> "Read it".
std::string withoutStatusSuffix(const std::string& text) {
    static const char* const kWords[] = {"done", "next", "completed", "complete", "in progress", "pending", "current"};
    std::string t = strip(text);
    // "(done)." is the same note with a full stop after it.
    if (t.size() > 1 && (t.back() == '.' || t.back() == '!') && t[t.size() - 2] == ')') t.pop_back();
    if (t.empty() || t.back() != ')') return text;
    const size_t open = t.rfind('(');
    if (open == std::string::npos) return text;
    std::string inside = collapse(lower(t.substr(open + 1, t.size() - open - 2)));
    for (const char* word : kWords) {
        if (inside == word) return strip(t.substr(0, open));
    }
    // A finished step may say a little more: "(already done)", "(done above)".
    if (inside.rfind("already ", 0) == 0) inside = inside.substr(8);
    for (const char* word : {"done", "completed", "complete"}) {
        const std::string status = word;
        if (inside.rfind(status, 0) != 0) continue;
        const std::string rest = inside.substr(status.size());
        if (!rest.empty() && rest[0] != ' ') continue;
        const std::vector<std::string> more = splitSpaces(rest);
        const bool words = std::all_of(more.begin(), more.end(), [](const std::string& w) {
            return std::all_of(w.begin(), w.end(), isWord);
        });
        if (more.size() <= 2 && words) return strip(t.substr(0, open));
    }
    return text;
}

bool intersects(const std::set<std::string>& a, const std::set<std::string>& b) {
    return std::any_of(a.begin(), a.end(), [&b](const std::string& x) { return b.count(x) > 0; });
}

bool subsetOf(const std::set<std::string>& a, const std::set<std::string>& b) {
    return std::all_of(a.begin(), a.end(), [&b](const std::string& x) { return b.count(x) > 0; });
}

double now() {
    const auto ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                        std::chrono::system_clock::now().time_since_epoch())
                        .count();
    return static_cast<double>(ms) / 1000.0;
}

std::vector<std::string> normalized(const std::vector<std::string>& items) {
    std::vector<std::string> out;
    for (size_t i = 0; i < items.size() && i < kMaxSteps; ++i) out.push_back(collapse(items[i]));
    return out;
}

// Length of `text`'s tail that may be the start of a closing think tag.
size_t partialClose(const std::string& text) {
    const std::string close = kThinkClose;
    for (size_t size = std::min(text.size(), close.size() - 1); size > 0; --size) {
        if (close.compare(0, size, text, text.size() - size, size) == 0) return size;
    }
    return 0;
}

} // namespace

bool plansEnabled() {
    const char* raw = std::getenv("GAIA_AGENT_PLANS");
    if (raw == nullptr || *raw == '\0') return true;
    const std::string value = lower(strip(raw));
    if (value == "1" || value == "true" || value == "yes" || value == "on") return true;
    if (value == "0" || value == "false" || value == "no" || value == "off") return false;
    throw std::invalid_argument(std::string("GAIA_AGENT_PLANS must be a boolean (1/0, true/false, on/off), got \"") +
                                raw + "\". Unset it to keep plans on.");
}

bool asksForPlan(const std::string& request) {
    const std::string text = lower(request);
    return hasWord(text, "plan") || hasWord(text, "plans") || hasWord(text, "planning");
}

std::optional<std::vector<std::string>> parsePlan(const std::string& text, size_t minSteps) {
    const std::vector<std::string> lines = splitLines(text, false);
    for (size_t i = 0; i < lines.size(); ++i) {
        std::vector<std::string> items = planAt(lines, i).first;
        if (!items.empty() && items.size() >= minSteps) {
            if (items.size() > kMaxSteps) items.resize(kMaxSteps);
            return items;
        }
    }
    return std::nullopt;
}

std::optional<std::vector<std::string>> planFromThinking(const std::string& text) {
    std::vector<std::string> best;
    std::vector<std::string> run;
    std::vector<std::string> lines = splitLines(text, false);
    lines.emplace_back();
    for (const std::string& line : lines) {
        const std::optional<std::string> item = codePoints(line) <= kMaxLine ? numbered(line) : std::nullopt;
        if (item) {
            run.push_back(*item);
            continue;
        }
        if (run.size() > best.size()) best = run;
        run.clear();
    }
    if (best.size() < kMinSteps) return std::nullopt;
    for (const std::string& item : best) {
        if (splitSpaces(collapse(item)).size() < 2) return std::nullopt;
    }
    if (best.size() > kMaxSteps) best.resize(kMaxSteps);
    return best;
}

std::string stripPlan(const std::string& text, const std::vector<std::string>* only, size_t minSteps) {
    const std::vector<std::string> lines = splitLines(text, true);
    std::vector<std::string> bare;
    bare.reserve(lines.size());
    for (const std::string& line : lines) {
        size_t end = line.size();
        while (end > 0 && (line[end - 1] == '\n' || line[end - 1] == '\r')) --end;
        bare.push_back(line.substr(0, end));
    }
    for (size_t i = 0; i < bare.size(); ++i) {
        const auto [items, end] = planAt(bare, i);
        if (items.empty() || items.size() < minSteps) continue;
        if (only != nullptr && normalized(items) != normalized(*only)) continue;
        std::string out;
        for (size_t j = 0; j < lines.size(); ++j) {
            if (j < i || j >= end) out += lines[j];
        }
        const size_t first = out.find_first_not_of('\n');
        return first == std::string::npos ? std::string() : out.substr(first);
    }
    return text;
}

std::set<std::string> planTargetsIn(const std::string& raw) {
    std::string text = withoutEmails(raw);
    std::set<std::string> out;
    const auto inPath = [](char c) { return isWord(c) || c == '.' || c == '/' || c == '-'; };
    for (size_t slash = text.find('/'); slash != std::string::npos; slash = text.find('/', slash + 1)) {
        const std::optional<size_t> start = hostStart(text, slash);
        if (!start) continue;
        size_t end = slash;
        while (end < text.size() && inPath(text[end])) ++end;
        out.insert(stripWww(text.substr(*start, slash - *start)) +
                   lower(rstripSlashDot(text.substr(slash, end - slash))));
        for (size_t i = *start; i < end; ++i) text[i] = ' ';
        slash = end - 1;
    }
    for (std::string& file : filesIn(text)) out.insert(std::move(file));
    return out;
}

std::set<std::string> planTargetsOf(const json& args) {
    std::set<std::string> out;
    if (!args.is_object()) return out;
    for (const auto& [key, held] : args.items()) {
        if (kContentArgs.count(key) > 0 || !held.is_string()) continue;
        const std::string value = held.get<std::string>();
        if (value.size() < 4 || codePoints(value) >= 300 || value.find('\n') != std::string::npos) continue;
        const std::string low = lower(value);
        if (low.rfind("http://", 0) == 0 || low.rfind("https://", 0) == 0) {
            const size_t from = value.find("//") + 2;
            const size_t hostEnd = std::min(value.find_first_of("/?#", from), value.size());
            const size_t pathEnd = std::min(value.find_first_of("?#", hostEnd), value.size());
            const std::string host = stripWww(value.substr(from, hostEnd - from));
            out.insert(host);
            out.insert(host + lower(rstripSlashDot(value.substr(hostEnd, pathEnd - hostEnd))));
        } else if (std::any_of(value.begin(), value.end(), isSpace) && value.find_first_of("\\/") == std::string::npos) {
            // A command line or a query: the files it names.
            for (std::string& file : filesIn(withoutEmails(value))) out.insert(std::move(file));
        } else {
            const size_t sep = value.find_last_of("\\/");
            out.insert(lower(strip(sep == std::string::npos ? value : value.substr(sep + 1))));
            for (std::string& file : filesIn(value)) out.insert(std::move(file));
        }
    }
    for (auto it = out.begin(); it != out.end();) {
        it = it->size() >= 4 ? std::next(it) : out.erase(it);
    }
    return out;
}

std::map<std::string, std::string> planFoldersIn(const std::string& raw) {
    std::string text = withoutEmails(raw);
    const auto inPath = [](char c) { return isWord(c) || c == '.' || c == '/' || c == '-'; };
    // Web addresses first, as planTargetsIn reads them: their paths are not folders.
    for (size_t slash = text.find('/'); slash != std::string::npos; slash = text.find('/', slash + 1)) {
        const std::optional<size_t> start = hostStart(text, slash);
        if (!start) continue;
        size_t end = slash;
        while (end < text.size() && inPath(text[end])) ++end;
        for (size_t i = *start; i < end; ++i) text[i] = ' ';
        slash = end - 1;
    }
    std::map<std::string, std::string> out;
    const auto inRun = [](char c) { return isWord(c) || c == '.' || c == '-'; };
    for (size_t sep = text.find_first_of("\\/"); sep != std::string::npos; sep = text.find_first_of("\\/", sep + 1)) {
        size_t from = sep;
        while (from > 0 && inRun(text[from - 1])) --from;
        size_t to = sep + 1;
        while (to < text.size() && inRun(text[to])) ++to;
        if (from == sep || to == sep + 1 || !isWord(text[sep + 1])) continue;
        const std::string run = lower(text.substr(sep + 1, to - sep - 1));
        const std::vector<std::string> files = filesIn(run);
        if (files.empty() || run.rfind(files.front(), 0) != 0) continue;
        out[files.front()] = lower(text.substr(from, sep - from));
    }
    return out;
}

std::map<std::string, std::string> planFoldersOf(const json& args) {
    std::map<std::string, std::string> out;
    if (!args.is_object()) return out;
    for (const auto& [key, held] : args.items()) {
        if (kContentArgs.count(key) > 0 || !held.is_string()) continue;
        const std::string value = strip(held.get<std::string>());
        if (value.size() < 4 || codePoints(value) >= 300 || value.find('\n') != std::string::npos) continue;
        const std::string low = lower(value);
        if (low.rfind("http://", 0) == 0 || low.rfind("https://", 0) == 0) continue;
        if (std::any_of(value.begin(), value.end(), isSpace) && value.find_first_of("\\/") == std::string::npos) continue;
        std::vector<std::string> parts;
        size_t at = 0;
        for (size_t sep = low.find_first_of("\\/"); ; sep = low.find_first_of("\\/", at)) {
            const std::string part = low.substr(at, sep == std::string::npos ? std::string::npos : sep - at);
            if (!part.empty()) parts.push_back(part);
            if (sep == std::string::npos) break;
            at = sep + 1;
        }
        if (!parts.empty()) out[parts.back()] = parts.size() > 1 ? parts[parts.size() - 2] : "";
    }
    return out;
}

std::string planSendBackNote(const std::vector<std::string>& steps) {
    std::string note = "[Agent note] These steps of your plan are not done yet:\n";
    for (const std::string& step : steps) note += "- " + step + "\n";
    note += "Carry them out now with your tools. If one is not needed, say so. Then "
            "give your complete answer again: it replaces the one you just gave.";
    return note;
}

// ---- PlanTextFilter ----

std::string PlanTextFilter::feed(const std::string& chunk) {
    held_ += chunk;
    std::string shown;
    for (;;) {
        const auto [out, again] = step();
        shown += out;
        if (!again) return shown;
    }
}

std::pair<std::string, bool> PlanTextFilter::step() {
    if (thinking_ || passing_) {
        if (rearmed_) {
            std::string out;
            out.swap(held_);
            return {out, false};
        }
        const size_t at = held_.find(kThinkClose);
        if (at != std::string::npos) {
            const size_t cut = at + sizeof kThinkClose - 1;
            std::string out = held_.substr(0, cut);
            held_ = held_.substr(cut);
            thinking_ = passing_ = false;
            rearmed_ = true;
            return {out, true};
        }
        const size_t keep = partialClose(held_);
        std::string out = held_.substr(0, held_.size() - keep);
        held_ = held_.substr(held_.size() - keep);
        return {out, false};
    }
    size_t lead = 0;
    while (lead < held_.size() && isSpace(held_[lead])) ++lead;
    if (!rearmed_ && lead < held_.size()) {
        const std::string open = kThinkOpen;
        const size_t rest = held_.size() - lead;
        if (held_.compare(lead, open.size(), open) == 0) {
            thinking_ = true;
            return {"", true};
        }
        if (rest < open.size() && open.compare(0, rest, held_, lead, rest) == 0) return {"", false};
    }
    const size_t from = std::min(held_.find_first_not_of("\r\n"), held_.size());
    const std::string first = held_.substr(from);
    const size_t newline = first.find('\n');
    const std::string line = first.substr(0, newline);
    if (newline == std::string::npos && codePoints(first) <= kMaxInline && mayOpenWithPlan(first)) {
        // Still the first line: wait while it could be a plan heading.
        if (codePoints(first) <= kMaxLine || inlineHeadEnd(strip(first))) return {"", false};
    }
    if (isHead(line) || inlineHeadEnd(strip(line))) return {"", false};
    passing_ = true;
    return {"", true};
}

std::string PlanTextFilter::flush(bool keepPlan, size_t minSteps) {
    std::string out;
    out.swap(held_);
    if (passing_ || thinking_ || keepPlan) return out;
    return stripPlan(out, nullptr, minSteps);
}

// ---- PlanTracker ----

void PlanTracker::configure(const std::set<std::string>& toolNames, const std::set<std::string>& changeTools) {
    toolNames_ = toolNames;
    changeTools_ = changeTools;
}

void PlanTracker::resetRequest() {
    read_.clear();
    written_.clear();
    failed_.clear();
    readIn_.clear();
    writtenIn_.clear();
    failedIn_.clear();
    changes_.clear();
    lastChangeFailed_.reset();
    okVerbs_.clear();
    okTools_.clear();
    okCalls_ = 0;
    failedCalls_ = 0;
    toolCalls_ = 0;
    reminded = false;
    sentBack = false;
    revised = false;
    reviseNoted = false;
    writtenPlans_.clear();
    plannedThisRequest_ = false;
}

std::string PlanTracker::clean(const std::string& raw) const {
    std::vector<std::string> tokens = splitSpaces(withoutStatusSuffix(collapse(raw)));
    const auto toolIn = [this](const std::string& token, std::string* rest) {
        // `name` with optional backticks, then what follows it in the token.
        size_t i = !token.empty() && token[0] == '`' ? 1 : 0;
        size_t e = i;
        while (e < token.size() && isWord(token[e])) ++e;
        const std::string name = token.substr(i, e - i);
        if (e < token.size() && token[e] == '`') ++e;
        *rest = token.substr(e);
        return toolNames_.count(name) > 0;
    };
    // "Read notes.txt using file_read." -> "Read notes.txt."
    for (size_t i = 1; i + 1 < tokens.size(); ++i) {
        if (tokens[i] != "using" && tokens[i] != "with" && tokens[i] != "via") continue;
        std::string rest;
        if (!toolIn(tokens[i + 1], &rest)) continue;
        if (!rest.empty() && rest[0] != '.' && rest[0] != ',') continue;
        tokens[i - 1] += rest;
        tokens.erase(tokens.begin() + static_cast<std::ptrdiff_t>(i), tokens.begin() + static_cast<std::ptrdiff_t>(i) + 2);
        --i;
    }
    // "Use file_search to locate the files" -> "Locate the files"
    if (tokens.size() >= 4) {
        const std::string verb = lower(tokens[0]);
        std::string rest;
        if ((verb == "use" || verb == "call" || verb == "run") && toolIn(tokens[1], &rest) && rest.empty() &&
            lower(tokens[2]) == "to" && isWord(tokens[3][0])) {
            tokens.erase(tokens.begin(), tokens.begin() + 3);
            char& first = tokens[0][0];
            if (first >= 'a' && first <= 'z') first = static_cast<char>(first - 'a' + 'A');
        }
    }
    std::string text;
    for (const std::string& token : tokens) {
        if (!text.empty()) text.push_back(' ');
        text += token;
    }
    text.erase(std::remove(text.begin(), text.end(), '`'), text.end());
    size_t a = 0, b = text.size();
    while (a < b && (text[a] == '*' || text[a] == ' ')) ++a;
    while (b > a && (text[b - 1] == '*' || text[b - 1] == ' ')) --b;
    return strip(text.substr(a, b - a));
}

bool PlanTracker::setSteps(const std::vector<std::string>& items) {
    const auto before = snapshot();
    // Progress carries over only within a request: an earlier request's
    // "Update notes.md" says nothing about this one's.
    const bool revising = plannedThisRequest_ && !steps_.empty();
    const std::vector<Step> old = revising ? steps_ : std::vector<Step>{};
    std::set<size_t> matched;
    std::vector<Step> steps;
    std::vector<std::string> raw;
    for (size_t n = 0; n < items.size() && n < kMaxSteps; ++n) {
        const std::string full = clean(items[n]);
        if (full.empty()) continue;
        Step step;
        step.text = truncateStep(full);
        const std::string low = lower(full);
        for (const char* word : kChangeWords) step.change = step.change || hasWord(low, word);
        for (const std::string& tool : changeTools_) step.change = step.change || hasWord(low, lower(tool));
        for (const std::string& word : wordsOf(items[n])) {
            if (toolNames_.count(word) > 0) step.tools.insert(word);
        }
        // From the whole step: the cut for display must not cut a name.
        step.targets = planTargetsIn(full);
        step.folders = planFoldersIn(full);
        if (step.change) {
            for (const char* word : kReadWords) step.reads = step.reads || hasWord(low, word);
        }
        // The step a revision restates keeps its progress: same words, or the same files.
        for (size_t i = 0; i < old.size(); ++i) {
            if (matched.count(i) == 0 && sameWords(old[i].text, step.text)) {
                matched.insert(i);
                step.status = old[i].status;
                break;
            }
        }
        if (step.status == Status::Open && !step.targets.empty()) {
            for (size_t i = 0; i < old.size(); ++i) {
                if (matched.count(i) == 0 && old[i].targets == step.targets && old[i].change == step.change) {
                    matched.insert(i);
                    step.status = old[i].status;
                    break;
                }
            }
        }
        steps.push_back(std::move(step));
        raw.push_back(collapse(items[n]));
    }
    if (revising) {
        // A revision that leaves out finished steps still shows them done.
        std::vector<Step> all;
        for (size_t i = 0; i < old.size(); ++i) {
            if (matched.count(i) == 0 && old[i].status == Status::Done) all.push_back(old[i]);
        }
        for (Step& s : steps) all.push_back(std::move(s));
        if (all.size() > kMaxSteps) all.resize(kMaxSteps);
        steps = std::move(all);
    }
    if (steps.empty() || (steps.size() < kMinSteps && !revising)) return false;
    steps_ = std::move(steps);
    if (!raw_.empty() && raw_ != raw) writtenPlans_.push_back(raw_);
    raw_ = std::move(raw);
    revised = revised || revising;
    plannedThisRequest_ = true;
    evaluate(false);
    return snapshot() != before;
}

bool PlanTracker::onToolResult(const std::string& tool, const json& args, bool ok) {
    if (kIgnoredTools.count(tool) > 0) return false;
    const auto before = snapshot();
    ++toolCalls_;
    const std::set<std::string> keys = planTargetsOf(args);
    const std::map<std::string, std::string> folders = planFoldersOf(args);
    const auto placed = [&folders](const std::string& key) {
        const auto it = folders.find(key);
        return (it == folders.end() ? std::string() : it->second) + "/" + key;
    };
    const bool change = changeTools_.count(tool) > 0;
    if (ok) {
        (change ? written_ : read_).insert(keys.begin(), keys.end());
        auto& foundIn = change ? writtenIn_ : readIn_;
        for (const std::string& key : keys) {
            const auto it = folders.find(key);
            foundIn[key].insert(it == folders.end() ? std::string() : it->second);
            failed_.erase(key);
            failedIn_.erase(placed(key));
        }
        ++okCalls_;
        // file_read and read_file both did a "read": either end of the name, never its noun.
        for (const std::string& part : {tool.substr(0, tool.find('_')), tool.substr(tool.rfind('_') + 1)}) {
            if (kToolNouns.count(lower(part)) == 0) okVerbs_.insert(lower(part));
        }
        okTools_.insert(tool);
        if (change) {
            changes_.push_back(keys);
            lastChangeFailed_.reset();
        }
    } else {
        failed_.insert(keys.begin(), keys.end());
        for (const std::string& key : keys) failedIn_.insert(placed(key));
        ++failedCalls_;
        if (change) lastChangeFailed_ = keys;
    }
    // An earlier request's plan is history: only this request's plan is ticked.
    if (plannedThisRequest_) evaluate(false);
    return snapshot() != before;
}

bool PlanTracker::finish() {
    const auto before = snapshot();
    if (plannedThisRequest_) evaluate(true);
    return snapshot() != before;
}

void PlanTracker::evaluate(bool final) {
    std::set<std::string> named;
    for (const Step& s : steps_) {
        if (s.change) named.insert(s.targets.begin(), s.targets.end());
    }
    int loose = 0;
    for (const auto& keys : changes_) {
        if (!intersects(keys, named)) ++loose;
    }
    const bool looseFailure = lastChangeFailed_.has_value() && !intersects(*lastChangeFailed_, named);
    std::map<std::string, std::set<std::string>> seenIn = readIn_;
    for (const auto& [key, dirs] : writtenIn_) seenIn[key].insert(dirs.begin(), dirs.end());
    // Every checkable step is worked out afresh from the evidence, never
    // carried: two steps with the same wording must not share one write.
    for (Step& s : steps_) {
        if (!s.targets.empty()) {
            // A call that gave no folder counts; one in another folder does not.
            const auto found = [&s](const std::string& target, const std::map<std::string, std::set<std::string>>& where) {
                const auto dirs = where.find(target);
                if (dirs == where.end()) return false;
                const auto want = s.folders.find(target);
                if (want == s.folders.end()) return true;
                for (const std::string& dir : dirs->second) {
                    if (inFolder(dir, want->second)) return true;
                }
                return false;
            };
            const auto all = [&](const auto& where) {
                return std::all_of(s.targets.begin(), s.targets.end(), [&](const std::string& t) { return found(t, where); });
            };
            bool reached;
            if (!s.change) {
                reached = all(seenIn);
            } else if (s.reads) {
                // "Read a.py and write b.md": all seen, and something written.
                reached = all(seenIn) && std::any_of(s.targets.begin(), s.targets.end(),
                                                     [&](const std::string& t) { return found(t, writtenIn_); });
            } else {
                reached = all(writtenIn_);
            }
            const bool failed = std::any_of(s.targets.begin(), s.targets.end(), [&](const std::string& t) {
                const auto want = s.folders.find(t);
                return want == s.folders.end() ? failed_.count(t) > 0 : failedIn_.count(want->second + "/" + t) > 0;
            });
            s.status = reached ? Status::Done : failed ? Status::Failed : Status::Open;
        } else if (s.change) {
            if (loose > 0) {
                --loose;
                s.status = Status::Done;
            } else {
                s.status = looseFailure ? Status::Failed : Status::Open;
            }
        }
    }
    int doneTo = -1;
    int failedTo = -1;
    bool allCheckedDone = true;
    for (size_t i = 0; i < steps_.size(); ++i) {
        const Step& s = steps_[i];
        if (s.targets.empty() && !s.change) continue;
        if (s.status == Status::Done) doneTo = static_cast<int>(i);
        // A failed step shows earlier thinking happened only if something else worked.
        if (s.status == Status::Failed && okCalls_ > 0) failedTo = static_cast<int>(i);
        allCheckedDone = allCheckedDone && s.status == Status::Done;
    }
    const bool clean = failed_.empty() && !looseFailure;
    for (size_t i = 0; i < steps_.size(); ++i) {
        Step& s = steps_[i];
        if (!s.targets.empty() || s.change) continue;
        const std::string low = lower(s.text);
        bool verbHit = false;
        for (const std::string& verb : okVerbs_) {
            verbHit = verbHit || hasWord(low, verb) || hasWord(low, verb + "s") || hasWord(low, verb + "ing") ||
                      hasWord(low, verb + "ed");
        }
        if (verbHit || intersects(s.tools, okTools_) || static_cast<int>(i) < std::max(doneTo, failedTo) ||
            (final && allCheckedDone && clean && okCalls_ > 0)) {
            s.status = Status::Done;
        }
    }
}

std::vector<std::pair<std::string, PlanTracker::Status>> PlanTracker::snapshot() const {
    std::vector<std::pair<std::string, Status>> out;
    out.reserve(steps_.size());
    for (const Step& s : steps_) out.emplace_back(s.text, s.status);
    return out;
}

std::vector<std::string> PlanTracker::unfinishedChecked() const {
    // A change step that names no file is asked for only when no change has
    // succeeded at all; once one has, there is no telling whose it was.
    std::vector<std::string> out;
    for (const Step& s : steps_) {
        if (s.status == Status::Open && (!s.targets.empty() || (s.change && changes_.empty()))) out.push_back(s.text);
    }
    return out;
}

bool PlanTracker::hasFailed() const {
    return std::any_of(steps_.begin(), steps_.end(), [](const Step& s) { return s.status == Status::Failed; });
}

std::optional<std::string> PlanTracker::revisionNote() {
    if (!plannedThisRequest_ || reviseNoted) return std::nullopt;
    for (const Step& s : steps_) {
        if (s.status != Status::Failed) continue;
        reviseNoted = true;
        std::string note = kPlanRevise;
        note.replace(note.find("{step}"), 6, s.text);
        return note;
    }
    return std::nullopt;
}

std::vector<std::vector<std::string>> PlanTracker::plansWritten() const {
    std::vector<std::vector<std::string>> out{raw_};
    out.insert(out.end(), writtenPlans_.rbegin(), writtenPlans_.rend());
    return out;
}

bool PlanTracker::needsReminder() const {
    return !plannedThisRequest_ && !reminded && toolCalls_ >= kRemindAfterCalls;
}

json PlanTracker::taskList() {
    const double at = std::round(now() * 1000) / 1000;
    const auto timesOf = [this](const std::string& text) {
        for (const auto& [known, times] : times_) {
            if (known == text) return times;
        }
        return Times{};
    };
    std::vector<std::pair<std::string, Times>> kept;
    json items = json::array();
    bool running = false;
    for (size_t i = 0; i < steps_.size(); ++i) {
        const Step& s = steps_[i];
        Times times = timesOf(s.text);
        std::string status = "pending";
        if (s.status == Status::Done) {
            status = "completed";
            if (times.started == 0) times.started = at;
            if (times.completed == 0) times.completed = at;
        } else {
            times.completed = 0;
            if (s.status == Status::Failed) {
                status = "failed";
            } else if (!running) {
                // The first open step is shown as the one in progress.
                running = true;
                status = "in_progress";
                if (times.started == 0) times.started = at;
            }
        }
        items.push_back({{"id", i + 1},
                         {"content", s.text},
                         {"status", status},
                         {"started_at", times.started == 0 ? json() : json(times.started)},
                         {"completed_at", times.completed == 0 ? json() : json(times.completed)}});
        kept.emplace_back(s.text, times);
    }
    times_ = std::move(kept);
    return {{"items", std::move(items)},
            {"source", "plan"},
            {"current_action", nullptr},
            {"action_started_at", nullptr},
            {"steps_since_update", 0},
            {"updated_at", at}};
}

} // namespace gaia
