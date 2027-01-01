// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "task_checks.h"
#include <gaia/security.h>
#include "text_regex.h"
#include "text_util.h"

#include <algorithm>
#include <array>
#include <cctype>
#include <ctime>
#include <filesystem>
#include <regex>
#include <set>
#include <sstream>
#include <utility>
#include <vector>

namespace gaia::task_checks {
namespace {

constexpr std::array<const char*, 7> kDays = {"Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"};
constexpr std::array<const char*, 7> kEnds = {"SAT", "SUN", "MON", "TUE", "WED", "THU", "FRI"};

std::optional<int> requestedStart(const std::string& request) {
    if (request.size() > 4096) return {};
    const std::string text = detail::lowerAscii(request);
    if (text.find("week") == std::string::npos) return {};
    // A calendar mentioned as an alternative or an exception is not a requirement.
    static const std::regex ambiguous(
        R"(\b(?:no|not|never|avoid|except|without|skip|non|don(?:'|\xE2\x80\x99)?t|instead of|rather than|versus|vs|compare|or)\b)"
        R"([^.!?\n]{0,48}\b(?:iso|weeks?)\b|\b(?:iso(?:[ -]8601)?[ -]weeks?|weeks? (?:starting|beginning) [a-z]+) (?:or|vs|versus|is wrong|is incorrect|are wrong|are incorrect)\b)");
    if (std::regex_search(text, ambiguous)) return {};
    static const std::regex iso(R"(\biso(?:[ -]8601)?[ -]weeks?\b)");
    static const std::regex starts(
        R"(\bweeks?[ -](?:start(?:s|ing)?|begin(?:s|ning)?|commenc(?:es|ing))(?: on| is)? )"
        R"((sunday|monday|tuesday|wednesday|thursday|friday|saturday)\b)");
    std::optional<int> start;
    if (std::regex_search(text, iso)) start = 1;
    for (std::sregex_iterator i(text.begin(), text.end(), starts), end; i != end; ++i) {
        for (int day = 0; day < 7; ++day) {
            if (detail::lowerAscii(kDays[day]) != (*i)[1].str()) continue;
            if (start && *start != day) return {}; // More than one calendar in the request.
            start = day;
        }
    }
    return start;
}

std::string weekRule(int start) {
    return std::string("Weeks start on ") + kDays[start] + ". Pandas weekly periods name the END day. "
           "On the original datetime series, compute starts = dates.dt.to_period('W-" + kEnds[start] +
           "').dt.start_time and group by starts directly. This requires no resampling. "
           "January 1 need not be a week boundary. "
           "Numeric weekday offsets passed to pandas.to_timedelta need unit='D' for days.";
}

// Only accept a real date. At local noon the weekday is independent of the DST
// offset. Ignore dates the C library cannot represent or normalises to another day.
std::optional<int> weekday(const std::string& date) {
    if (date.size() != 10 || date[4] != '-' || date[7] != '-') return {};
    for (size_t i = 0; i < date.size(); ++i) {
        if (i != 4 && i != 7 && (date[i] < '0' || date[i] > '9')) return {};
    }
    std::tm stamp{};
    stamp.tm_year = std::stoi(date.substr(0, 4)) - 1900;
    stamp.tm_mon = std::stoi(date.substr(5, 2)) - 1;
    stamp.tm_mday = std::stoi(date.substr(8, 2));
    stamp.tm_hour = 12;
    stamp.tm_isdst = -1;
    const auto input = stamp;
    if (std::mktime(&stamp) == std::time_t(-1) || input.tm_year != stamp.tm_year ||
        input.tm_mon != stamp.tm_mon || input.tm_mday != stamp.tm_mday) return {};
    return stamp.tm_wday;
}

const std::regex& noGitHubChanges() {
    static const std::regex noChanges(
        R"(\b(?:do not|don(?:'|\xE2\x80\x99)t|never)\s+(?:(?:change|modify|edit|update|post|write)\s+anything|make\s+(?:any\s+)?changes)\s+)"
        R"((?:on|to)\s+github\b(?=[ \t]*(?:[.,;!?\n-]|$)))");
    return noChanges;
}

bool readOnlyGitHub(const std::string& text) {
    static const std::regex report(
        R"(\b(?:(?:in|for) (?:the|your) (?:reply|answer|response|report)|(?:report|reply|read)[ -]only)\b)");
    return std::regex_search(text, noGitHubChanges()) || std::regex_search(text, report);
}

bool networkRestricted(const std::string& text) {
    static const std::regex restrictedNetwork(
        R"(\b(?:offline|locally|local[ -]only|local (?:files?|tracker)|on disk|without (?:connecting|browsing))\b)"
        R"(|\b(?:no|never|skip|avoid|without|do not|don(?:'|\xE2\x80\x99)?t|must not|cannot|can(?:'|\xE2\x80\x99)?t)\b)"
        R"([^\n]{0,64}\b(?:github|gh|network|web|internet|online|remote|external|browsing|urls?|connect\w*)\b)"
        R"(|\b(?:internet|network|github|web)\b[ -](?:is )?(?:off|disabled|unavailable|forbidden)\b)");
    // A ban on changing a GitHub repository still permits requested reads.
    // Keep other clauses intact, including explicit network and tool restrictions.
    return std::regex_search(std::regex_replace(text, noGitHubChanges(), ""), restrictedNetwork);
}

const std::regex& addTestsPattern() {
    static const std::regex add(
        R"(\b(?:add|write|create|include|implement)\s+(?:(?:a|an|new|some|one|more|unit|pytest|integration|regression|automated|failing)\s+){0,4}tests?\b)",
        std::regex::icase);
    return add;
}

std::string testInstructions(const std::string& request) {
    // A description of missing coverage can precede the request. Keep
    // restrictions and questions even when they span separate sentences.
    static const std::regex missing(R"(\b(?:has|have|there are)\s+no\s+tests?\b)", std::regex::icase);
    return std::regex_replace(request, missing, "tests");
}

bool noRun(const std::string& request) {
    static const std::regex restricted(
        R"(\b(?:no|never|skip|avoid|without|do not|don(?:'|\xE2\x80\x99)?t|must not|cannot|can(?:'|\xE2\x80\x99)?t)\b.{0,36})"
        R"(\b(?:run\w*|execut\w*|test\w*|pytest|unittest|python|commands?|shell|tools?)\b|\b(?:read[ -]only|plan only|advice only|how (?:do|can|would|should) (?:i|we)|do not (?:fix|edit)|explain only|edit first|fix first|before (?:testing|running))\b)"
        R"(|\b(?:unittest|tox|nox|nose2|only use|use only|instead of pytest|except pytest)\b)",
        std::regex::icase);
    return std::regex_search(testInstructions(request), restricted);
}

} // namespace

bool asksForTestRepair(const std::string& request) {
    if (request.size() > 4096 || noRun(request)) return false;
    static const std::regex action(R"(\b(?:fix|repair|debug|resolve)\b)", std::regex::icase);
    static const std::regex problem(R"(\b(?:fail(?:s|ed|ing|ures?)?|flaky|broken|breaks?|broke|red)\b)", std::regex::icase);
    static const std::regex tests(R"(\b(?:tests?|pytest|unittest|ctest|test suite|ci)\b)", std::regex::icase);
    return std::regex_search(request, action) && std::regex_search(request, problem) && std::regex_search(request, tests);
}

bool requiresPassingTests(const std::string& request) {
    static const std::regex maintain(R"(\b(?:keep|ensure|make sure|leave)\b.{0,48}\b(?:suite|tests?)\b.{0,24})"
                                     R"(\b(?:pass\w*|green|working)\b|\b(?:suite|tests?)\b[^\n]{0,48}\bmust (?:still )?pass\b)",
                                     std::regex::icase);
    return request.size() <= 4096 && std::regex_search(request, maintain) && !noRun(request);
}

bool requestsSuiteRun(const std::string& request) {
    static const std::regex run(R"(\b(?:run|execute)\b[^.!?\n]{0,48}\b(?:tests|test suite)\b)", std::regex::icase);
    return request.size() <= 4096 && std::regex_search(request, run) && !noRun(request) &&
           !asksForTestRepair(request) && !requiresPassingTests(request) && !requestsNewTests(request);
}

std::optional<std::string> pendingPytestItem(const std::string& command, const std::string& output) {
    // Never quote arbitrary output or combine the streams of several commands.
    static const std::regex runner(
        R"(^[ \t]*(?:(?:uv|poetry)[ \t]+run[ \t]+)?(?:(?:python[0-9.]*|py)[ \t]+-m[ \t]+)?py\.?test(?:[ \t]|$))",
        std::regex::icase);
    if (command.size() > 1024 || command.find_first_of(";&|<>`$\n\r") != std::string::npos ||
        !std::regex_search(command, runner) || output.find("collected ") == std::string::npos) return {};
    const auto end = output.find_last_not_of(" \t\r\n");
    if (end == std::string::npos) return {};
    const auto previous = output.rfind('\n', end);
    if (previous == std::string::npos || end - previous > 320) return {};
    const auto last = output.substr(previous + 1, end - previous);
    static const std::regex node(R"([\w./\\-]{1,150}\.py::(?:\w+::)?test\w*(?:\[[\w.-]+\])?)");
    if (!std::regex_match(last, node)) return {};
    return last;
}

std::optional<std::string> verifiedPytestProgress(const std::string& answer, const std::string& output) {
    if (answer.size() > 16384) return {};
    static const std::regex timeout(
        R"(\b(?:timed out|hung|stalled|hangs|(?:is|was|keeps) hanging)\b)"
        R"(|\b(?:hit|reached|encountered|exceeded|due to|because of|stopped by|interrupted by) (?:a |the |its )?timeout\b)"
        R"(|\btimeout (?:occurred|stopped|interrupted|expired)\b)", std::regex::icase);
    static const std::regex denied(
        R"(\b(?:no|not|nothing|never|without|didn['’]?t|hasn['’]?t|wasn['’]?t)\s+(?:have |hit )?(?:a |any )?(?:time[ds]? out|timeout|hangs?|hung|stalled)\b)",
        std::regex::icase);
    static const std::regex subset(
        R"(\b(?:following|these)\s+(?:individual\s+)?tests?\s+(?:completed successfully|pass(?:ed)?(?: successfully)?)\b)", std::regex::icase);
    if (!std::regex_search(answer, timeout) || std::regex_search(answer, denied)) return {};
    static const std::regex test(
        R"((?:^|\n)[ \t*+>-]{0,16}`?([\w./\\-]{1,160}\.py::[\w.:\[\]-]{1,160})`?[ \t]+PASSED\b)",
        std::regex::icase);
    std::set<std::string> observed;
    for (std::sregex_iterator it(output.begin(), output.end(), test), end; it != end; ++it)
        observed.insert((*it)[1].str());
    if (observed.empty()) return {};
    static const std::regex counted(
        R"(\b([1-9]\d{0,5}|one|two|three|four|five|six|seven|eight|nine|ten))"
        R"((?:(?:[ \t]{1,6}(?:out )?of[ \t]{1,6}(?:the )?|[ \t]{0,6}/[ \t]{0,6}))"
        R"(([1-9]\d{0,5}|one|two|three|four|five|six|seven|eight|nine|ten))?)"
        R"(\s+(?:(?:collected|discovered|individual)\s+)?tests?(?:\s+in\s+`?([\w./\\-]{1,160}\.py)`?)?)"
        R"(\s+(?:passed(?: successfully)?|completed successfully)\b)",
        std::regex::icase);
    std::string rest = answer;
    bool any = false;
    size_t listCount = 0;
    std::string listedFile;
    std::smatch count;
    if (std::regex_search(rest, count, counted)) {
        // A malformed or unsupported fraction must not match again as a
        // plain count starting at its denominator ("zero of 3 tests passed").
        static const std::regex fractionPrefix(R"((?:\bof(?:\s+the)?|/)\s*$)", std::regex::icase);
        const auto prefix = detail::trim(count.prefix().str());
        if (std::regex_search(prefix, fractionPrefix)) return {};
        const std::string file = count[3].str();
        const auto n = static_cast<size_t>(std::count_if(observed.begin(), observed.end(), [&](const auto& id) {
            return file.empty() || id.rfind(file + "::", 0) == 0;
        }));
        const auto number = [](const std::string& value) {
            static const std::vector<std::string> words = {
                "", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"};
            const auto found = std::find(words.begin(), words.end(), detail::lowerAscii(value));
            return found == words.end() ? value : std::to_string(found - words.begin());
        };
        if (!n || number(count[1].str()) != std::to_string(n)) return {};
        if (count[2].matched) {
            // Do not infer the suite size from a missing result. Require
            // pytest's actual collection line, without a deselection suffix.
            static const std::regex collected(
                R"((?:^|\n)(?:collecting \.\.\. )?collected ([1-9]\d{0,5}) items?[ \t]*\r?\n)");
            std::smatch total;
            if (!file.empty() || !std::regex_search(output, total, collected) ||
                number(count[2].str()) != total[1].str() || std::stoul(total[1].str()) < n) return {};
        }
        const auto end = rest.find_first_not_of(" \t*", static_cast<size_t>(count.position() + count.length()));
        const bool list = end != std::string::npos && rest[end] == ':';
        if (list) {
            listCount = n;
            listedFile = file;
        }
        rest.replace(static_cast<size_t>(count.position()), static_cast<size_t>(count.length()),
                     list ? "following tests passed" : "");
        any = true;
    }
    if (std::regex_search(rest, subset)) {
        // A shared heading can carry the outcome for bare node IDs. Verify
        // every name, whether comma-separated or on a line of its own.
        static const std::regex row(
            R"(^[ \t]{0,16}(?:(?:[-*+>]|[0-9]{1,4}[.)])[ \t]{1,12})?`?([\w./\\-]{1,160}\.py::[\w.:\[\]-]{1,160})`?)"
            R"((?:[ \t]{1,12}PASSED)?[ \t]{0,12}\r?$)", std::regex::icase);
        std::istringstream lines(rest);
        std::string line;
        bool listing = false, empty = false;
        std::set<std::string> listed;
        const auto verifiedRow = [&](const std::string& text) {
            std::smatch match;
            if (!std::regex_match(text, match, row)) return false;
            const auto id = match[1].str();
            return (listedFile.empty() || id.rfind(listedFile + "::", 0) == 0) &&
                   observed.count(id) && listed.insert(id).second;
        };
        while (std::getline(lines, line)) {
            std::smatch match;
            if (std::regex_search(line, match, subset)) {
                if (empty) return {};
                listing = empty = true;
                auto tail = detail::trim(match.suffix().str());
                if (tail.rfind("**", 0) == 0) tail = detail::trim(tail.substr(2));
                if (!tail.empty() && tail.front() == ':') tail = detail::trim(tail.substr(1));
                if (tail.rfind("**", 0) == 0) tail = detail::trim(tail.substr(2));
                if (tail.empty()) continue;
                const auto stop = tail.find(". ");
                if (stop != std::string::npos) tail.resize(stop);
                if (!tail.empty() && tail.back() == '.') tail.pop_back();
                if (tail.empty() || tail.back() == ',') return {};
                std::istringstream fields(tail);
                std::string field;
                while (std::getline(fields, field, ',')) {
                    field = detail::trim(field);
                    if (field.rfind("and ", 0) == 0) field.erase(0, 4);
                    if (!verifiedRow(field)) return {};
                }
            } else {
                if (!listing) continue;
                const auto start = line.find_first_not_of(" \t\r");
                if (start == std::string::npos) continue;
                if (!verifiedRow(line)) {
                    if (empty || std::string("-*+>`0123456789").find(line[start]) != std::string::npos ||
                        line.find(".py::", start) < line.find_first_of(" \t", start)) return {};
                    listing = false;
                    continue;
                }
            }
            empty = false;
            any = true;
        }
        if (empty || (listCount && listed.size() != listCount)) return {};
        rest = std::regex_replace(rest, subset, "");
    }
    if (!any) return {};
    for (std::sregex_iterator it(answer.begin(), answer.end(), test), end; it != end; ++it) {
        if (!observed.count((*it)[1].str())) return {};
    }
    return rest;
}

bool requestsNewTests(const std::string& request) {
    if (request.size() > 4096) return false;
    if (!std::regex_search(request, addTestsPattern())) return false;
    static const std::regex avoid(
        R"(\b(?:no|not|skip|avoid|without|never|don(?:'|\xE2\x80\x99)?t|how (?:to|(?:can|do|should|would|could) (?:i|we|you)))\b[^.!?\n]{0,60}\btests?\b)",
        std::regex::icase);
    // "No tests yet" can describe missing coverage when followed by "add
    // tests", but it is never permission to run a command.
    static const std::regex noneYet(R"((?:^|[.!?\n])\s*no tests yet\b)", std::regex::icase);
    return !std::regex_search(std::regex_replace(testInstructions(request), noneYet, "tests"), avoid);
}

bool misplacedPythonTest(const std::string& request, const std::string& path, const std::string& change) {
    if (change.size() > 65536 || !detail::endsWith(path, ".py") || !requestsNewTests(request)) return false;
    // Require an explicit destination. Some projects intentionally keep
    // tests alongside their implementation or use custom discovery rules.
    static const std::regex folder(
        R"(\btests?\s+(?:under|in|inside|into)\s+(?:the\s+)?[`'"]?(?:\.[/\\])?tests(?:[/\\]|\s+(?:folder|directory)\b))",
        std::regex::icase);
    static const std::regex test(R"((?:^|\n)[ \t]{0,64}(?:async )?def test_\w{1,120}[ \t]{0,16}\()");
    if (!std::regex_search(request, folder)) return false;
    std::string destination = detail::lowerAscii(path);
    std::replace(destination.begin(), destination.end(), '\\', '/');
    const auto normalized = std::filesystem::u8path(destination).lexically_normal();
    for (const auto& part : normalized.parent_path()) {
        if (part == "tests") return false;
    }
    if (std::regex_search(change, test)) return true;
    // A characterization test records the contract as it stands. Preserve
    // that implementation unless the user also asks to change it.
    static const std::regex preserve(
        R"(\b(?:pin|lock down|capture|preserve|document)\s+(?:(?:its|the|current|existing|original)\s+){0,3}behaviou?r\b)",
        std::regex::icase);
    if (!std::regex_search(request, preserve)) return false;
    // "Implement tests" concerns the test file. "Add logging and add
    // tests" also calls for source changes. Apply the same per-verb
    // negation check used for other code-edit requests to what remains.
    const auto rest = std::regex_replace(request, addTestsPattern(), "tests");
    static const std::regex addition(R"(\b(?:add|implement|extend|replace)(?=\s))", std::regex::icase);
    return !requestsCodeEdit(std::regex_replace(rest, addition, "modify"));
}

bool conditionalOption(const std::string& request) {
    if (request.size() > 4096 || request.find("--") == std::string::npos) return false;
    static const std::regex source(R"(\b(?:environment(?: variable)?|env[ -]?var|getenv|environ)\b)", std::regex::icase);
    static const std::regex conditional(
        R"(\b(?:optional (?:only )?(?:if|when|provided)|required unless|optional as long as)\b)",
        std::regex::icase);
    static const std::regex defaulted(
        R"(\b(?:optional (?:even|regardless)|default (?:if|when|to)|use (?:a |the )?defaults?|allow neither)\b)",
        std::regex::icase);
    return std::regex_search(request, source) && std::regex_search(request, conditional) &&
           !std::regex_search(request, defaulted);
}

bool removedRequirement(const std::string& before, const std::string& after) {
    static const std::regex required(R"(\brequired\s*=\s*True\b)");
    return before.size() <= 16384 && after.size() <= 16384 && before.find("add_argument") != std::string::npos &&
           std::regex_search(before, required) && !std::regex_search(after, required);
}

bool validatesMissingInput(const std::string& code) {
    static const std::regex check(
        R"(\b(?:required\s*=(?!\s*False\b)|raise\s+\w+|return\s+[1-9]|(?:error|exit)\s*\())");
    return code.size() > 16384 || std::regex_search(code, check);
}

bool onlyPythonImports(const std::string& code) {
    if (code.empty() || code.size() > 4096) return false;
    std::istringstream lines(code);
    std::string line;
    bool found = false;
    while (std::getline(lines, line)) {
        const auto p = line.find_first_not_of(" \t\r");
        if (p == std::string::npos || line[p] == '#') continue;
        if (line.find(';') != std::string::npos ||
            (line.compare(p, 7, "import ") != 0 && line.compare(p, 5, "from ") != 0)) return false;
        found = true;
    }
    return found;
}

namespace {

// A replacement that starts inside a block can accidentally move a
// following function-level return into that block. The match can be
// only the return line itself. Require a dedent when the snippet does
// include context and leave deliberate indentation repairs alone.
std::string displacedReturn(const std::string& before, const std::string& change) {
    if (before.size() > 16384 || before.find("return ") == std::string::npos ||
        change.find("return ") == std::string::npos) return {};
    std::string line, last;
    std::istringstream original(before);
    size_t previous = 0, depth = 0, lines = 0;
    while (std::getline(original, line)) {
        const auto pos = line.find_first_not_of(" \t\r");
        if (pos == std::string::npos || line[pos] == '#') continue;
        ++lines;
        previous = depth;
        depth = pos;
        last = line;
    }
    if (!depth || (lines > 1 && previous <= depth) || last.compare(depth, 7, "return ") != 0) return {};
    bool deeperReturn = false;
    std::istringstream proposed(change);
    while (std::getline(proposed, line)) {
        const auto pos = line.find_first_not_of(" \t\r");
        if (pos == std::string::npos || line[pos] == '#') continue;
        if (pos <= depth) return {};
        if (line.compare(pos, 7, "return ") == 0) deeperReturn = true;
    }
    return deeperReturn ? last : std::string{};
}

// A return moved into a branch may be an intentional repair when the
// following code handles its other path. Only insist on a different edit
// if the complete read shows this really is the last statement.
std::optional<bool> exitAfterEdit(const std::string& source, const std::string& before, size_t depth) {
    const auto at = source.find(before);
    if (at == std::string::npos || (at && source[at - 1] != '\n') ||
        source.find(before, at + 1) != std::string::npos) return {};
    size_t end = at + before.size();
    if (before.back() != '\n') {
        const auto tail = source.find_first_not_of(" \t\r", end);
        if (tail == std::string::npos) return false;
        if (source[tail] != '\n' && source[tail] != '#') return {};
        end = source.find('\n', tail);
        if (end == std::string::npos) return false;
    }
    std::istringstream lines(source.substr(end));
    std::string line;
    while (std::getline(lines, line)) {
        const auto pos = line.find_first_not_of(" \t\r");
        if (pos == std::string::npos || line[pos] == '#') continue;
        if (pos == 0) return false;
        static const std::regex exitStatement(R"(^[ \t]*(?:return|raise)\b)");
        if (pos <= depth && std::regex_search(line, exitStatement)) return true;
        return {};
    }
    return false;
}

// A fix at the last return can accidentally append a second copy of
// the branch immediately above it. Require both an identical condition
// and a repeated call, with no intervening statement at this level.
bool repeatsBranch(const std::string& source, const std::string& before, const std::string& change) {
    if (source.empty() || before.size() > 256 || before.find('\n') != std::string::npos ||
        !detail::startsWith(detail::trimAllSpace(before), "return ")) return false;
    const auto end = change.find('\n');
    if (end == std::string::npos || end > 256 || !detail::endsWith(detail::trimAllSpace(change), detail::trimAllSpace(before)))
        return false;
    const auto header = change.substr(0, end);
    const auto depth = header.find_first_not_of(" \t");
    if (depth == std::string::npos || header.compare(depth, 3, "if ") != 0 ||
        !detail::endsWith(detail::trimAllSpace(header), ":") || before.find_first_not_of(" \t") != depth) return false;
    const auto at = source.find(before);
    if (at == std::string::npos || at == 0 || source[at - 1] != '\n' ||
        source.find(before, at + 1) != std::string::npos) return false;
    const auto start = source.rfind(header + "\n", at);
    if (start == std::string::npos || at - start > 8192 || (start && source[start - 1] != '\n')) return false;
    std::istringstream lines(source.substr(start + end + 1, at - start - end - 1));
    std::string line;
    bool repeated = false;
    while (std::getline(lines, line)) {
        const auto pos = line.find_first_not_of(" \t\r");
        if (pos == std::string::npos || line[pos] == '#') continue;
        if (pos <= depth) return false;
        if (line.find('(') != std::string::npos && change.find("\n" + line + "\n") != std::string::npos)
            repeated = true;
    }
    return repeated;
}

// A substring edit inherits whitespace before old_string only on its first
// line. If the last statement escapes the block, the unchanged sibling
// following it becomes an unexpected indent. Leave ambiguous matches and
// block transitions alone.
bool losesLineIndent(const std::string& source, const std::string& before, const std::string& change) {
    if (source.empty() || before.empty() || before.find('\n') != std::string::npos ||
        change.find('\n') == std::string::npos || change.find("\"\"\"") != std::string::npos ||
        change.find(std::string(3, '\'')) != std::string::npos) return false;
    const auto at = source.find(before);
    if (at == std::string::npos || at == 0 || source.find(before, at + 1) != std::string::npos) return false;
    const auto line = source.rfind('\n', at - 1) + 1;
    if (at <= line || source.find_first_not_of(" \t", line) != at) return false;
    const auto next = source.find_first_not_of(" \t\r", at + before.size());
    if (next == std::string::npos || source[next] != '\n') return false;
    const auto indent = source.substr(line, at - line);
    if (source.compare(next + 1, indent.size(), indent) != 0) return false;
    const auto sibling = next + 1 + indent.size();
    if (sibling >= source.size() || !std::isalpha(static_cast<unsigned char>(source[sibling]))) return false;
    const auto last = change.find_last_not_of(" \t\r\n");
    if (last == std::string::npos || change[last] == ':' || change[last] == '\\') return false;
    const auto start = change.rfind('\n', last);
    if (start == std::string::npos) return false;
    const auto statement = change.find_first_not_of(" \t", start + 1);
    return statement - start - 1 < indent.size() &&
           std::isalpha(static_cast<unsigned char>(change[statement]));
}

}  // namespace

std::optional<std::string> pythonEditProblem(const std::string& request, const std::string& before,
                                             const std::string& change, bool fileWrite, const std::string& scratchName,
                                             const std::string& source, bool repeated) {
    if (request.empty() || request.size() > 4096 || change.empty() || change.size() > 65536) return {};
    // Do not interpret Python string contents. These patterns occur at the
    // beginning of a module, or in place of an entire Python definition.
    static const std::regex definition(R"(^\s{0,64}(?:async\s+)?(?:def|class)\s+)");
    static const std::regex escapedDefinition(R"(^[ \t\r\n]{0,64}(?:\\[nr]){1,8}[ \t]*(?:async )?(?:def|class) )");
    static const std::regex literal(
        R"(\b(?:verbatim|literal(?:ly)?|exact(?:ly)?|invalid (?:source|syntax)|syntax error|malformed|broken example)\b)",
        std::regex::icase);
    const auto first = change.find_first_not_of(" \t\r\n");
    if (first == std::string::npos) return {};
    static const std::regex indentation(R"(\b(?:re-?)?indent(?:s|ed|ing|ation|ationerror)?\b)", std::regex::icase);
    if (!fileWrite && !std::regex_search(request, indentation) && !std::regex_search(request, literal)) {
        const auto displaced = displacedReturn(before, change);
        if (!displaced.empty() && asksForTestRepair(request)) {
            const auto fallback = exitAfterEdit(source, before, displaced.find_first_not_of(" \t"));
            if (fallback.value_or(repeated)) return {};
            std::string hint = repeated ? "The same edit still loses the outer return. " : "";
            hint += "The last return moved to a deeper indentation. Skipping the branch could now return None. "
                    "Keep the return at the original indentation and check both paths.";
            static const std::regex simple(R"([ \t]{1,64}return[ \t]{1,16}([a-zA-Z_]\w{0,63})[ \t\r]{0,16})");
            std::smatch match;
            if (std::regex_match(displaced, match, simple) && match[1] != "None" &&
                match[1] != "True" && match[1] != "False") {
                hint += " Leave `return " + match[1].str() + "` out of old_string and new_string. "
                        "Edit just the assignment inside the branch so `" + match[1].str() +
                        "` holds the computed value before it is used.";
            }
            return hint;
        }
    }
    if (repeated) return {};
    if (!fileWrite && losesLineIndent(source, before, change) && !std::regex_search(request, literal) &&
        !std::regex_search(request, indentation)) {
        return "Only the first replacement line inherits the spaces before old_string. The last line would "
               "leave its block and the next unchanged line would be unexpectedly indented. Include the "
               "original leading whitespace in old_string and indent every replacement line inside the block.";
    }
    if (!fileWrite && repeatsBranch(source, before, change) && !std::regex_search(request, literal)) {
        return "The previous branch already tests this condition and does the same work. This would run "
               "the call twice. Update the existing branch or return the value it already stored, leaving "
               "the other path intact.";
    }
    // A CLI can be invoked more than once after importing its parser. A
    // module-level default would keep the environment of the first import.
    if (conditionalOption(request) && !std::regex_search(request, literal)) {
        static const std::regex snapshot(
            R"((?:^|\n)[a-zA-Z_]\w{0,80}[ \t]{0,16}=[ \t]{0,16}os\.(?:getenv\(|environ[.\[]))");
        static const std::regex localParser(
            R"((?:^|\n)[ \t]{1,64}[a-zA-Z_]\w{0,80}\.add_argument\()");
        static const std::regex deliberate(
            R"(\b(?:module[ -]level|import[ -]time|global|constant|snapshot)\b)", std::regex::icase);
        if (std::regex_search(change, snapshot) && !std::regex_search(request, deliberate) &&
            ((!fileWrite && onlyPythonImports(before)) || std::regex_search(change, localParser))) {
            return "Read the environment when parsing arguments. Putting the lookup in the imports can lose "
                   "a dependency or freeze the value at import time. Keep all imports. Replace the existing "
                   "add_argument line with two lines at its indentation: first read the environment, then "
                   "set default=env_value and required=not env_value on that argument.";
        }
    }
    if (!fileWrite && !source.empty() && before.size() <= 128 && change.size() <= 256 &&
        !std::regex_search(request, literal)) {
        // Adding a dependency sometimes replaces the adjacent import, even
        // though the module is still in use. A deliberate migration can
        // replace it, and adding an import alongside it is always fine.
        static const std::regex singleImport(R"(^(?:from[ \t]+[\w.]+[ \t]+)?import[ \t]+([a-zA-Z_]\w*)$)");
        static const std::regex assignment(R"(^[a-zA-Z_]\w*[ \t]*=[^=\n]+$)");
        static const std::regex migration(
            R"(\b(?:replace|remove|delete|swap|migrate|switch|rename|drop|instead of)\b)", std::regex::icase);
        const auto original = detail::trimAllSpace(before);
        const auto proposed = detail::trimAllSpace(change);
        std::smatch match, replacement;
        const bool importing = std::regex_match(proposed, replacement, singleImport);
        if (std::regex_match(original, match, singleImport) &&
            (importing ? replacement[1] != match[1] : std::regex_match(proposed, assignment)) &&
            source.find(original) != std::string::npos && !std::regex_search(request, migration)) {
            const auto name = match[1].str();
            const auto used = [&](const std::string& text) {
                for (size_t at = text.find(name); at != std::string::npos; at = text.find(name, at + name.size())) {
                    if (at && (std::isalnum(static_cast<unsigned char>(text[at - 1])) ||
                               text[at - 1] == '_' || text[at - 1] == '.')) continue;
                    const size_t end = at + name.size();
                    if (end < text.size() && (text[end] == '.' || text[end] == '(')) return true;
                }
                return false;
            };
            if (used(source) || used(proposed)) {
                std::string hint = "The file still uses " + name + ". This edit replaces its import. ";
                if (!importing) return hint + "Keep the import and add the assignment where its value is used.";
                hint += "Keep both imports on separate lines at the same indentation.";
                const auto at = source.find(original);
                if (before == original && (at == 0 || source[at - 1] == '\n') &&
                    source.find(original, at + 1) == std::string::npos)
                    hint += " Use this replacement:\n" + original + "\n" + proposed;
                return hint;
            }
        }
    }
    if (asksForTestRepair(request) && !std::regex_search(request, literal)) {
        if (!scratchName.empty() && change.find(scratchName) != std::string::npos &&
            before.find(scratchName) == std::string::npos && request.find(scratchName) == std::string::npos) {
            return "This would hardcode the agent's temporary scratch directory into the program. It disappears "
                   "after this session. Preserve the project's portable paths and check the failing assertion.";
        }
    }
    if (change.find("pytest.raises(SystemExit") != std::string::npos &&
        (change.find("sys.stdout") != std::string::npos || change.find("sys.stderr") != std::string::npos) &&
        change.find("patch(") != std::string::npos && requestsNewTests(request) &&
        !std::regex_search(request, literal)) {
        static const std::regex explicitMock(R"(\b(?:mock\w*|patch\w*|systemexit)\b)", std::regex::icase);
        if (!std::regex_search(request, explicitMock)) {
            return "Check whether the tested function returns a code or calls sys.exit. "
                   "Assert returned codes directly. pytest.raises(SystemExit) is only for a genuine exit. "
                   "Pass capsys to the test, call the function, then use captured = capsys.readouterr() "
                   "and check captured.out and captured.err. Patching the streams hides the printed text.";
        }
    }
    if (!fileWrite && before.size() <= 16384 && requestsNewTests(request)) {
        static const std::regex replace(R"(\b(?:replace|remove|delete|rename|rewrite|refactor)\b.{0,36}\btest)",
                                        std::regex::icase);
        const auto testNames = [](const std::string& source) {
            static const std::regex test(
                R"((?:^|\n)[ \t]{0,64}(?:async[ \t]{1,8})?def[ \t]{1,8}(test_\w{1,120})[ \t]{0,16}\()");
            std::set<std::string> names;
            for (std::sregex_iterator it(source.begin(), source.end(), test), end; it != end; ++it) {
                names.insert((*it)[1].str());
            }
            return names;
        };
        const auto after = testNames(change);
        if (!after.empty() && !std::regex_search(request, replace)) {
            for (const auto& name : testNames(before)) {
                if (!after.count(name)) {
                    return "This replacement would remove the existing test " + name +
                           ". Keep it. To add a separate test, use file_write with append=true, new_line=true and "
                           "only the new function in content. Use real line breaks, not literal backslash-n text.";
                }
            }
        }
    }
    const bool escapedDocstring = fileWrite && change.compare(first, 6, "\\\"\\\"\\\"") == 0;
    if ((escapedDocstring || ((fileWrite || std::regex_search(before.substr(0, 128), definition)) &&
                              std::regex_search(change.substr(0, 128), escapedDefinition))) &&
        !std::regex_search(request, literal)) {
        return "The proposed Python starts with a literal backslash outside a string. The text is double-escaped. "
               "Retry with real line breaks and Python quotes, escaping only once for the tool arguments.";
    }
    return {};
}

namespace {
const std::regex& pythonInlinePrefix() {
    static const std::regex prefix(
        R"(^[ \t]{0,64}(?:python[0-9.]{0,8}|py)(?:\.exe)?[ \t]{1,16}-c[ \t]{1,16}["'])", std::regex::icase);
    return prefix;
}
}  // namespace

bool refusedPythonHeading(const std::string& command, const std::string& refusal) {
    // Only offer formatting advice on a refusal. A backslash sequence could
    // also refer to a network resource, so keep the entire check and error.
    if (command.size() > 16384 || !detail::startsWith(refusal, R"(Refused: \\n)")) return false;
    const auto end = refusal.find(" is outside the folders this agent may use");
    constexpr size_t begin = sizeof("Refused: ") - 1;
    if (end == std::string::npos || end <= begin + 3 || end > begin + 96) return false;
    const auto token = refusal.substr(begin, end - begin);
    if (token.find_first_of("\\/:", 2) != std::string::npos || !std::regex_search(command, pythonInlinePrefix()))
        return false;
    return command.find("print('" + token) != std::string::npos ||
           command.find("print(\"" + token) != std::string::npos;
}

bool commentedPythonStatements(const std::string& request, const std::string& command) {
    // Only a single, simple quoted -c invocation. Leave shell composition,
    // multiline programs and commands specified by the user alone.
    if (command.size() > 16384 || command.find('#') == std::string::npos ||
        command.find_first_of("\r\n") != std::string::npos || request.size() > 4096) return false;
    std::smatch match;
    if (!std::regex_search(command, match, pythonInlinePrefix())) return false;
    const auto begin = static_cast<size_t>(match.length());
    const char outer = command[begin - 1];
    const auto end = command.find_last_not_of(" \t");
    if (command.find(outer, begin) != end || end <= begin || command[end] != outer) return false;
    const auto code = command.substr(begin, end - begin);
    static const std::regex literal(R"(\b(?:verbatim|literal(?:ly)?|exact(?:ly)?|commented[ -]out)\b)",
                                    std::regex::icase);
    if (outer == '"' && code.find_first_of("$`") != std::string::npos) return false;
    if (request.find(code) != std::string::npos || std::regex_search(request, literal)) return false;
    char quote = 0;
    for (size_t i = 0; i < code.size(); ++i) {
        if (quote) {
            if (code[i] == '\\') ++i;
            else if (code[i] == quote) quote = 0;
        } else if (code[i] == '"' || code[i] == '\'') {
            quote = code[i];
        } else if (code[i] == '#') {
            const auto prev = i ? code.find_last_not_of(" \t", i - 1) : std::string::npos;
            if (prev != std::string::npos && code[prev] != ';') return false;
            // Require another statement after a separator, not a trailing note.
            static const std::regex statement(R"(;[ \t]{0,32}[a-zA-Z_][\w.]{0,128}[ \t]{0,16}(?:\(|=[^=]))");
            return std::regex_search(code.cbegin() + i, code.cend(), statement);
        }
    }
    return false;
}

bool partialConflictEdit(const std::string& request, const std::string& before, const std::string& after) {
    if (request.size() > 4096 || before.size() > 65536 || after.size() > 65536 ||
        before.find("=======") == std::string::npos) return false;
    static const std::regex resolving(
        R"(\b(?:resolve|fix|finish|complete|conclude)\b[^.!?\n]{0,48}\b(?:merge|conflicts?)\b)"
        R"(|\b(?:merge|conflicts?)\b[^.!?\n]{0,48}\bresolve\b)", std::regex::icase);
    if (!std::regex_search(request, resolving)) return false;
    // Only inspect the supplied edit. Do not read a file before approval or
    // infer a problem when an edit preserves the existing delimiters.
    auto markers = [](const std::string& text) {
        std::array<int, 3> counts{};
        std::istringstream lines(text);
        std::string line;
        while (std::getline(lines, line)) {
            if (!line.empty() && line.back() == '\r') line.pop_back();
            if (line.rfind("<<<<<<< ", 0) == 0) ++counts[0];
            if (line == "=======") ++counts[1];
            if (line.rfind(">>>>>>> ", 0) == 0) ++counts[2];
        }
        return counts;
    };
    const auto was = markers(before);
    const auto now = markers(after);
    const int removed = was[1] - now[1];
    return removed > 0 && (was[0] - now[0] < removed || was[2] - now[2] < removed);
}

bool dropsConflictSide(const std::string& request, const std::string& before, const std::string& after) {
    if (request.size() > 4096 || before.size() > 65536 || before.find("<<<<<<< ") == std::string::npos)
        return false;
    static const std::regex both(
        R"(\b(?:keep|preserve|retain|combine|include)\b[^.!?\n]{0,48}\bboth\b)"
        R"(|\bboth\b[^.!?\n]{0,48}\b(?:kept|preserved|retained|included|combined)\b)", std::regex::icase);
    static const std::regex contrary(
        R"(\b(?:avoid|never|do not|don['’]?t|instead of)\s+(?:keep|preserv|retain|combin|includ))"
        R"(|\b(?:use|take|choose|prefer|accept|keep|pick)\b[^.!?\n]{0,30}\b(?:ours|theirs)\b)", std::regex::icase);
    if (!std::regex_search(request, both) || std::regex_search(request, contrary)) return false;

    auto lf = [](std::string text) {
        text.erase(std::remove(text.begin(), text.end(), '\r'), text.end());
        return text;
    };
    const auto source = lf(before);
    const auto marker = source.find("<<<<<<< ");
    if (marker && source[marker - 1] != '\n') return false;
    const auto start = source.find('\n', marker);
    const auto divide = source.find("\n=======\n", start);
    const auto end = source.find("\n>>>>>>> ", divide);
    if (end == std::string::npos || source.find("<<<<<<< ", marker + 1) != std::string::npos) return false;
    const auto base = source.find("\n||||||| ", start);  // diff3 may include a common ancestor
    if ((std::min)(base, divide) <= start + 1 || end <= divide + 9) return false;
    const auto left = source.substr(start + 1, (std::min)(base, divide) - start - 1);
    const auto right = source.substr(divide + 9, end - divide - 9);
    if (left.empty() || right.empty() || left == right) return false;
    const auto suffix = source.find('\n', end + 1);
    const auto tail = suffix == std::string::npos ? "" : source.substr(suffix);
    const auto replacement = detail::trim(lf(after));
    const auto prefix = source.substr(0, marker);
    // One side can already include the other, with additional lines.
    // Warn only if keeping it would actually drop a non-empty line.
    const auto losesLines = [](const std::string& kept, const std::string& other) {
        std::istringstream have(kept), need(other);
        std::string line, wanted;
        while (std::getline(need, wanted)) {
            wanted = detail::trim(wanted);
            if (wanted.empty()) continue;
            while (std::getline(have, line) && detail::trim(line) != wanted) {}
            if (!have) return true;
        }
        return false;
    };
    return (replacement == detail::trim(prefix + left + tail) && losesLines(left, right)) ||
           (replacement == detail::trim(prefix + right + tail) && losesLines(right, left));
}

std::optional<std::string> cliRetryHint(const std::string& command, int exitCode, const std::string& request,
                                        bool canCheckGitHub) {
    if (command.size() > 4096 || !exitCode || request.empty() || request.size() > 4096 || noRun(request)) return {};
    if (exitCode == 5) {
        static const std::regex discover(
            R"(^[ \t]{0,64}(?:python[0-9.]*|py)(?:\.exe)?[ \t]+-m[ \t]+unittest(?:[ \t]+discover)?(?:[ \t]|$))",
            std::regex::icase);
        if (std::regex_search(command, discover)) {
            return "unittest found no tests. Read the project's test configuration or a test file. For top-level "
                   "def test_* functions, run python -m pytest -q from the project root. No runner script is needed.";
        }
    }
    if (!canCheckGitHub) return {};
    const auto text = detail::lowerAscii(request);
    if (networkRestricted(text)) return {};
    static const std::regex labels(R"(^[ \t]{0,64}gh(?:\.exe)?[ \t]+label[ \t]+([^\s]+))", std::regex::icase);
    static const std::regex setup(R"(^[ \t]{0,64}(?:gh(?:\.exe)?[ \t]+(?:triage[ \t]+)?)?check_cli_setup\b)", std::regex::icase);
    std::smatch match;
    if (!readOnlyGitHub(text) && std::regex_search(command, match, labels)) {
        const auto subcommand = detail::lowerAscii(match[1].str());
        if (subcommand.front() == '-' || subcommand == "clone" || subcommand == "create" ||
            subcommand == "delete" || subcommand == "edit" || subcommand == "list" ||
            subcommand == "ls" || subcommand == "help" || subcommand == "view") return {};
        return "gh label manages label definitions. See gh issue edit --help for assigning or removing labels. "
               "Only change labels the user requested.";
    }
    if (std::regex_search(command, setup)) {
        return "This command did not check the CLI. Call the check_cli_setup tool directly with the binary "
               "parameter (for GitHub: {\"binary\":\"gh\"}). A shell syntax error says nothing about sign-in.";
    }
    return {};
}

namespace {
const std::string kSourceExtension = R"(\.(?:py|go|rs|[cm]?[jt]sx?|c|cpp|h|java|rb|sh))";

bool trimsCharacters(const std::string& request) {
    if (request.size() > 4096 || request.find("strip(") == std::string::npos) return false;
    static const std::regex python(R"(\.py\b|\bpython\b|\bdef\s+\w{1,80}\()", std::regex::icase);
    static const std::regex chars(R"(\.[lr]?strip\([ \t]{0,16}['"][^'"\r\n]{1,64}['"][ \t]{0,16}\))");
    return std::regex_search(request, python) && std::regex_search(request, chars);
}

const char* trimGuidance() {
    return "\nPython string review: strip, lstrip and rstrip treat their argument as a set of characters. "
           "They remove the entire matching run at the indicated ends. Start with a known valid input "
           "matching the exact format, including separators. Vary only the marker. A doubled marker still "
           "passes a startswith or endswith check. Show the exact string left after each removal, then "
           "apply all later validation in both versions. Distinguish broader acceptance from correctness. "
           "If a malformed input now passes, report that risk unless the contract explicitly permits it.";
}
}  // namespace

std::optional<std::string> approvalReview(const std::string& request, const std::string& answer) {
    if (!trimsCharacters(request) || !reviewOnly(request) || answer.size() > 16000) return {};
    const auto text = detail::lowerAscii(answer);
    static const std::regex approval(R"(\b(?:approve[ds]?|lgtm|looks good|no (?:issues|problems|bugs))\b)");
    static const std::regex rejection(
        R"(\b(?:reject|decline[ds]?|disapprove[ds]?|changes requested|request(?:ed)? changes)\b)"
        R"(|(?:^|[.!?\n][ \t]{0,16})rejected\b)"
        R"(|\b(?:not|never|cannot|wouldn't|don't|can't)\s+(?:\w{1,20} ){0,2}approve[ds]?\b)");
    if (!std::regex_search(text, approval) || std::regex_search(text, rejection)) return {};
    // Noticing that the code accepts more inputs is only half the review.
    // Leave a conditional verdict or an explicit justification alone.
    static const std::regex scope(
        R"(\b(?:repeated|repeats?|multiple|arbitrary|any number|all trailing|all leading|partial)\b)");
    static const std::regex qualified(
        R"(\b(?:approve[ds]? (?:this |it |the (?:patch|change|proposal) )?(?:only )?(?:if|when)|assuming|provided that|as long as)\b)"
        R"(|\b(?:explicitly|specification|spec|documentation|requirements?|contract) (?:allows?|permits?|requires?|states?)\b)");
    if (std::regex_search(text, scope) && std::regex_search(text, qualified)) return {};
    return std::string(trimGuidance()) +
           " Reconsider the approval. Check for a previously rejected example. Cite any requirement for the "
           "new behavior. If the contract is unclear, state the uncertainty. Keep the review read-only.";
}

bool reviewOnly(const std::string& request) {
    if (request.empty() || request.size() > 4096) return false;
    // Code examples aren't instructions. Ask for an unambiguous review
    // clause, with only feedback requests before or after it. If the user
    // also asks for work ("then improve it"), leave the normal policy intact.
    std::string text, fence;
    for (const auto& line : detail::splitLines(request)) {
        const auto stripped = detail::trimAllSpace(line);
        if (!fence.empty()) {
            if (detail::startsWith(stripped, fence)) fence.clear();
            continue;
        }
        if (detail::startsWith(stripped, "```") || detail::startsWith(stripped, "~~~")) {
            fence = stripped.substr(0, 3);
            continue;
        }
        if (detail::startsWith(line, "    ") || detail::startsWith(line, "\t")) continue;
        if (!stripped.empty()) text += detail::lowerAscii(stripped) + "\n";
    }
    static const std::regex boundary(R"([,;:.!?][ \t\n]+|\n+|\s+\b(?:and|then|also|before|after)\b\s+)");
    static const std::regex subject(
        R"(^(?:(?:can|could|would) you )?(?:please )?(?:review|critique)\b)"
        R"(.{0,180}(?:\b(?:patch|diff|pull request|proposed change|pr|code)\b)"
        "|" + kSourceExtension + R"(\b))");
    // The clause boundary also splits a list such as "Review a.py and b.py".
    // Only a bare path can extend the list. "and run b.py" is an action.
    static const std::regex nextFile(R"([`'"]?[\w./\\-]{1,180})" + kSourceExtension + R"([`'"]?[.!?]?)");
    static const std::regex feedback(
        R"(^(?:(?:can|could|would) you )?(?:please )?(?:say|tell|explain|list|report|describe|summarize|)"
        R"(identify|flag|comment on|point out|suggest|recommend|assess|evaluate|what|why|how|whether|is|does|)"
        R"(would you (?:approve|recommend|accept|reject)|read[ -]only|do not|don't|no changes)\b)");
    static const std::regex order(
        R"(^(?:(?:most|least|highest|lowest) [a-z -]{1,32} (?:first|last)|by (?:severity|impact|priority))[.!?]?$)");
    bool review = false;
    for (std::sregex_token_iterator part(text.begin(), text.end(), boundary, -1), end; part != end; ++part) {
        const std::string clause = detail::trimAllSpace(part->str());
        if (clause.empty()) continue;
        if (std::regex_search(clause, subject)) review = true;
        else if (review && std::regex_match(clause, nextFile)) continue;
        else if (!review && detail::startsWith(clause, "you are ")) continue;
        else if (!std::regex_search(clause, feedback) && !std::regex_match(clause, order)) return false;
    }
    return review;
}

namespace {
bool sourceQuestion(const std::string& text) {
    static const std::regex question(
        R"(\b(?:what does|how does|explain|summarize|describe)\b[^\n?]{0,192})"
        "(?:" + kSourceExtension + R"(\b|\b[a-z_]\w*\([^\n()]{0,80}\))"
        // A name in code (parse_date), not part of a path or document name (reports/q3_summary.md).
        R"(|(?:^|[^\w\\/.-])[a-z][a-z0-9]{0,63}_[a-z0-9_]{1,96}\b(?![\\/-]|\.\w)))");
    static const std::regex quote(R"(\b(?:verbatim|literal(?:ly)?|quote|print (?:it|the file)|exact text)\b)");
    return std::regex_search(text, question) && !std::regex_search(text, quote);
}
}  // namespace

bool feedbackOnNamedSource(const std::string& request) {
    if (request.size() > 4096) return false;
    // A suffix or wildcard alone does not identify a source file. A directory
    // in its path or a name such as project.py does not widen the request.
    static const std::regex source(
        R"((?:^|[\s/\\`'"])[\w-][\w.-]{0,180})" + kSourceExtension + R"(\b(?![\\/]|\.\w))", std::regex::icase);
    static const std::regex wider(
        R"((?:^|[\s,;:(])(?:folders?|director(?:y|ies)|workspace|repo(?:sitory)?|project|codebase|documents?|)"
        R"(files|(?:each|every|any|another)\s+(?:[.\w-]+\s+)?file)\b(?![\\/]|\.\w))",
        std::regex::icase);
    return std::regex_search(request, source) && !std::regex_search(request, wider) &&
           (reviewOnly(request) || explanationOnly(request));
}

bool testingPythonCli(const std::string& request, const std::string& path, const std::string& content) {
    if (!detail::endsWith(path, ".py") || content.size() > 65536 || content.find("argparse") == std::string::npos ||
        content.find(".parse_args") == std::string::npos || !requestsNewTests(request) ||
        detail::lowerAscii(request).find("pytest") == std::string::npos) return false;
    static const std::regex direct(R"(\.parse_args\([ \t]{0,16}[A-Za-z_]\w{0,63}[ \t]{0,16}\))");
    return std::regex_search(content, direct);
}

bool explainingReturnValue(const std::string& request, const std::string& path, const std::string& content) {
    if (request.empty() || request.size() > 4096 || content.size() > 65536 ||
        content.find("return ") == std::string::npos) return false;
    const auto dot = path.rfind('.');
    if (dot == std::string::npos || path.size() - dot > 6) return false;
    static const std::regex source(kSourceExtension, std::regex::icase);
    return std::regex_match(path.substr(dot), source) && sourceQuestion(detail::lowerAscii(request));
}

bool requestsCodeEdit(const std::string& request) {
    // "What does update.py do?" and "Describe fix()" name code. Neither
    // warrants telling the model to edit a file to back up a false claim.
    static const std::regex verb(
        R"((?:^|[^\w./\\:`-])(?:fix|correct|repair|patch|change|update|modify|edit|rewrite|rename|refactor|resolve))"
        R"(\b(?!\(|\.\w|::|[/\\`-]))", std::regex::icase);
    static const std::regex negation(
        R"(\b(?:not|never|don(?:'|\xE2\x80\x99)?t|avoid|without)(?:\s+(?:actually|ever))?\s*$)", std::regex::icase);
    // "Which files did you edit?" asks about past work. Apply this per verb
    // so "What did you edit? Now fix the typo." still requires a new edit.
    static const std::regex pastQuestion(
        R"(\bdid\s+(?:you|we|I)(?:\s+(?:just|already|previously|actually|last|recently))?\s*$)",
        std::regex::icase);
    for (std::sregex_iterator i(request.begin(), request.end(), verb), end; i != end; ++i) {
        const auto pos = static_cast<size_t>(i->position());
        const auto prefix = request.substr(pos > 48 ? pos - 48 : 0, std::min<size_t>(pos, 48));
        if (!std::regex_search(prefix, negation) && !std::regex_search(prefix, pastQuestion)) return true;
    }
    return false;
}

bool explanationOnly(const std::string& request) {
    // Only a standalone question about source. A second instruction, even
    // a request to demonstrate the behaviour, keeps the normal tool policy.
    if (request.empty() || request.size() > 512) return false;
    auto text = detail::lowerAscii(detail::trimAllSpace(request));
    // Clients can prefix the question with the current working directory.
    // Treat only a location as context, never discard a preceding action.
    static const std::regex location(
        R"(^(?:(?:you are|we are|i am) (?:working )?in |(?:the |your )?(?:work(?:ing )?(?:space|folder|directory)|)"
        R"(project|repository|cwd)(?: is|:) )`?(?:[a-z]:[\\/]|/)([^,;\n]{1,360}?)`?(?:\.\s+|\n+))");
    // Imperatives can give a destination ("summarize x.py into notes.md").
    // Only take the read-only path for a single, unqualified subject.
    static const std::regex subject(
        R"(^(?:(?:can|could|would) you )?(?:please )?(?:explain|describe|summarize) )"
        R"((?:the (?:function|file) )?`?[\w./-]+(?:\([\w, .]{0,80}\))?`?[.?!]?$)");
    static const std::regex question(R"(^(?:what does|how does) )");
    static const std::regex action(
        R"(\b(?:and|then|also|after|before|try|show|demonstrate|run|execute|test|verify|reproduce|debug|build|make|)"
        R"(install|create|add|write|save|apply|implement|delete|remove|replace|improve|commit|push|send|open|put|)"
        R"(into|output|docstrings?|comments?|by\s+[a-z]+ing)\b|[;:\n]|[.?!]\s+\S)");
    std::smatch prefix;
    if (std::regex_search(text, prefix, location)) {
        const auto folder = prefix[1].str();
        if (requestsCodeEdit(folder)) return false;
        static const std::regex clause(R"(\s(?:and|then|also|please|run|execute|create|write|save|apply|make|add|delete|remove|commit|push)\s)");
        if (std::regex_search(folder, clause)) return false;
        text.erase(0, prefix.length());
    }
    if (!std::regex_match(text, subject) && !std::regex_search(text, question)) return false;
    return sourceQuestion(text) && !std::regex_search(text, action) && !requestsCodeEdit(text);
}

std::string reportedSourceChange(const std::string& request, const std::string& answer) {
    if (request.empty() || request.size() > 4096 || answer.find(':') == std::string::npos ||
        !sourceQuestion(detail::lowerAscii(request))) return {};
    // Treat descriptions of history or program output as quotations. Do not
    // tell the model to abandon an edit requested alongside the explanation.
    static const std::regex otherIntent(
        R"(\b(?:commits?|history|previous(?:ly)?|earlier|yesterday|last|before|was|were|has been|changelog|)"
        R"(diff|changes|pull request|prints?|outputs?|displays?|logs?|message|console|shows?|says?|)"
        R"(create|add|write|save|apply|implement|delete|remove|replace|improve)\b)", std::regex::icase);
    if (requestsCodeEdit(request) || std::regex_search(request, otherIntent)) return {};
    // Only an explicit final status line. A description of what the program
    // creates, an example, or a discussion of earlier changes is not a receipt.
    const auto text = detail::trim(answer);
    const auto nl = text.rfind('\n');
    const auto line = text.substr(nl == std::string::npos ? 0 : nl + 1);
    if (line.size() > 512 || line.find(':') == std::string::npos) return {};
    static const std::regex header(
        R"(^(?:the )?files? (?:was |were |has been |have been )?(?:created|updated|modified|edited|changed|written))"
        R"((?: and (?:updated|modified|edited|changed))?:[ \t]{0,16})", std::regex::icase);
    std::smatch match;
    if (!std::regex_search(line, match, header)) return {};
    auto path = match.suffix().str();
    if (!path.empty() && path.back() == '.') path.pop_back();
    if (path.size() >= 2 && path.front() == '`' && path.back() == '`') path = path.substr(1, path.size() - 2);
    return path;
}

std::string guidance(const std::string& request, bool canRun, bool canCheckGitHub, bool canRead) {
    if (request.size() > 4096) return {};
    std::string note;
    const bool execute = canRun && !noRun(request);
    if (const auto start = requestedStart(request)) {
        note = "\n" + weekRule(*start);
        if (execute) {
            note += " If the input is a file, read it directly without copying rows. In python -c omit "
                    "comments and decorative output. Use separate print calls instead of backslash escapes. "
                    "Verify all saved weekdays and totals against the input.";
        }
    }
    const auto text = detail::lowerAscii(request);
    static const std::regex logSource(R"(\b(?:logs?|logfile|logfiles)\b|\.\w*log\b)");
    static const std::regex aggregate(R"(\b(?:how many|counts?|total|most (?:common|frequent)|frequenc(?:y|ies))\b)");
    if (execute && canRead && std::regex_search(text, logSource) && std::regex_search(text, aggregate)) {
        note += "\nFor log counts, first call file_read with metadata=true on the .log file. "
                "Use log_summary.levels for the entire file when all lines and requested fields were parsed. "
                "If absent or incomplete, use the preview to identify the severity and component fields. "
                "Skip the timestamp. Use Python collections.Counter over the entire file and print counts by "
                "the requested field. Never infer totals from a clipped preview or a failed command. "
                "Keep the user's files unchanged. Use a direct command or the private scratch folder.";
    }
    static const std::regex finishMerge(
        R"(\b(?:conclude|finish|complete|commit|finalize)\b[^.!?\n]{0,36}\bmerge\b|\bmerge\s+commit\b)");
    if (execute && std::regex_search(text, finishMerge)) {
        note += "\nCheck git status for a pending merge and unmerged paths. Read both sides of each conflict. "
                "Replace each whole block from <<<<<<< through >>>>>>> including both labels. "
                "When both sides are required, integrate both behaviors and retain the tests from both sides. "
                "Check the staged diff against both parents. When the user explicitly asks for a merge commit, "
                "resolve the conflicts, verify the result, "
                "stage only the resolutions, then use git commit to conclude the existing merge. "
                "Staging alone leaves the merge pending. Confirm success with git status and git log -1. "
                "Respect approvals. Never change the user's Git identity.";
    }
    static const std::regex origin(
        R"(\b(?:which|what|find|identify|locate|trace|pinpoint|determine)\b[^\n.!?]{0,70}\b(?:commit|revision)\b)");
    static const std::regex regression(
        R"(\b(?:regressions?|regressed|introduced|broke|breakage|first bad|started failing)\b)");
    if (execute && std::regex_search(text, origin) && std::regex_search(text, regression)) {
        note += "\nTrace the failing behavior to the implementation first. Inspect local history with "
                "git log -p <known-good>..HEAD -- <implementation path> (omit the range if unknown). "
                "Find the diff that first changes that behavior. A commit touching only a test may just "
                "expose an older bug. Verify the candidate against its parent before reporting or saving "
                "the hash. Use git rev-parse to get the full ID. Keep the working tree at the requested revision.";
    }
    // A short explanation still needs to describe the contract of the
    // code. Compare proposals with the original before judging a patch.
    if (sourceQuestion(text)) {
        note += "\nFor a code explanation, name the relevant functions and describe the input, exact return types "
                "and important side effects shown by the code. Keep to the requested length.";
        if (explanationOnly(request)) {
            note += " Leave the project unchanged. Trace the stated case directly through the implementation, "
                    "including exceptions. Compare it with any documentation. Do not create test files.";
        }
    }
    static const std::regex review(R"(\b(?:review|approve|critique)\b)");
    static const std::regex patch(R"(\b(?:patch|diff|pull request|proposed change|pr #?\d+)\b)");
    const bool feedbackOnly = reviewOnly(request);
    if (feedbackOnNamedSource(request)) {
        note += "\nStay with the named source and directly related callers, tests or specifications. "
                "Do not read unrelated files to finish the review or explanation.";
    }
    if (feedbackOnly && trimsCharacters(request)) note += trimGuidance();
    if (feedbackOnly) {
        note += "\nReview only. Leave the files unchanged. Read the original, then report your findings. "
                "Do not implement or apply the proposal. For each bug, trace one exact input to its actual result. "
                "Compare related functions on the same input. Vary one condition at a time to isolate the cause. "
                "Check for information lost even on success. An exception alone is not proof of a crash.";
    }
    if (std::regex_search(text, review) && std::regex_search(text, patch)) {
        note += "\nCompare the proposed code with the original. Prioritize behavior changed by the patch. "
                "Trace boundary cases (empty, single, repeated or malformed input) through both versions. "
                "Check the exact semantics of any changed library call. Give a concrete example of each regression "
                "and separate it from pre-existing limitations. If validation changes, identify any newly accepted "
                "invalid input and explain whether it violates the contract before recommending approval. "
                "Trace the resulting value through later checks too. A branch passing is not proof the input is accepted.";
    }
    static const std::regex issueNumber(R"(\bissue[ \t]{0,8}#\d+\b)");
    static const std::regex repository(
        R"((?:^|\b(?:in|on|for|repo|repository) )`?[a-z0-9][a-z0-9-]{0,38}/[a-z0-9_][a-z0-9_-]{0,99}(?:`?[.,:!?]?(?:\s|$)))");
    const bool github = execute && canCheckGitHub && !networkRestricted(text);
    static const std::regex duplicates(R"(\b(?:duplicates?|dupes?|same (?:bug|issue|defect|problem|cause)|deduplicate)\b)");
    static const std::regex listIssues(
        R"(\b(?:list|classify|triage|summarize|categorize|show)\b[^\n.!?]{0,80}\bissues\b)");
    constexpr auto stateFilter = " Match the requested status with --state (open, closed or all).";
    if (github && text.find("github") != std::string::npos && std::regex_search(text, listIssues) &&
        !std::regex_search(text, duplicates) && text.find("label") == std::string::npos) {
        note += "\nFor GitHub issue triage, call the check_cli_setup tool with {\"binary\":\"gh\"}. "
                "Use search_tools and call_tool if deferred. Only gh commands belong in the shell. "
                "Read the issues with gh issue list --repo OWNER/REPO --json number,title,body,url. "
                "Classifying issues in a reply gives no permission to change them.";
        note += stateFilter;
    }
    if (github && text.find("issue") != std::string::npos && std::regex_search(text, duplicates) &&
        (text.find("github") != std::string::npos || std::regex_search(text, repository))) {
        note += "\nFor duplicate GitHub issues, check_cli_setup for gh, then compare the reports, not just titles. "
                "Use gh issue list --repo OWNER/REPO --json number,title,body,createdAt or read "
                "candidates with gh issue view. Compare triggers, symptoms and evidence. Explain which report is "
                "more useful to keep. A recommendation does not authorize a change.";
        note += stateFilter;
    }
    if (github && std::regex_search(text, issueNumber) &&
        (text.find("github") != std::string::npos ||
         (text.find("draft") != std::string::npos && std::regex_search(text, repository)))) {
        note += "\nFor GitHub, use the check_cli_setup tool with {\"binary\":\"gh\"}. "
                "If deferred, find it with search_tools and invoke it with call_tool. "
                "Use the shell only for actual gh commands such as gh issue view NUMBER --repo OWNER/REPO. "
                "Check the relevant source before drafting an answer. A draft stays in the reply.";
    }
    if (github && text.find("label") != std::string::npos && text.find("issue") != std::string::npos &&
        (text.find("github") != std::string::npos || text.find("gh ") != std::string::npos)) {
        note += "\nGitHub labels: github-triage is a skill, not a tool. Use check_cli_setup for gh. "
                "List issues with gh issue list --repo OWNER/REPO --json number,title,createdAt,labels.";
        note += stateFilter;
        // A label may be the object of a question. Give a write example only
        // for an affirmative instruction to apply one.
        static const std::regex assign(
            R"((?:^|[.,!\n][ \t]{0,16}|\bplease[ \t]{1,16})label\s+(?:the|issue|#|both|all|each|these|those)\b)"
            R"(|(?:^|[.,!\n][ \t]{0,16}|\bplease[ \t]{1,16})(?:add|apply)\s+[^.!?\n]{0,40}\blabels?\b)");
        static const std::regex restricted(
            R"(\b(?:remove|delete|replace|rename|unlabel|without|avoid|never|no|not|don(?:'|\xE2\x80\x99)?t)\b[^.!?\n]{0,50}\blabels?\b)");
        if (std::regex_search(text, assign) && !readOnlyGitHub(text) && !std::regex_search(text, restricted)) {
            note += " Only for an authorized label change, run gh issue edit NUMBER --repo OWNER/REPO "
                    "--add-label LABEL once per issue. This changes labels only. Verify the labels afterwards.";
        }
    }
    if (conditionalOption(request)) {
        note += "\nAn alternative source for a required option must preserve the error when neither source is "
                "set. Check three cases: explicit flag plus environment, environment alone, and neither. "
                "For argparse add import os alongside the other imports without removing any. Read the environment "
                "each time the parser runs. Replace the existing option line with these two lines at the same "
                "indentation inside the function (adapt names):\n"
                "    env_value = os.getenv('APP_PATH')\n"
                "    parser.add_argument('--path', default=env_value, required=not env_value)\n"
                "Use default= for the environment value. Preserve unrelated arguments and existing imports. "
                "Include the original indentation in old_string and every line of new_string.";
        if (execute) note += " Exercise the changed parser itself after the last edit. A passing suite may never import it.";
    }
    static const std::regex refactor(R"(\b(?:refactor\w*|deduplicat\w*|consolidat\w*)\b)");
    static const std::regex preserve(R"(\b(?:preserv\w*|unchanged|same behavio[u]?r|without changing)\b)");
    if (std::regex_search(text, refactor) && std::regex_search(text, preserve)) {
        note += "\nShare only the common operation. Keep each caller's original normalization and validation "
                "specific to that caller. Compare accepted inputs, rejected inputs, return values and exceptions. "
                "An input valid for one function may need to stay invalid for another.";
    }
    if (requestsNewTests(request)) {
        note += "\nThe request includes adding tests. Save a test that exercises the new behavior. Reading an "
                "existing test or changing only the implementation does not add coverage. Keep every existing "
                "test. To add a top-level test to a Python file, use file_write with append=true and "
                "new_line=true. Include only the new function, with real line breaks.";
        if (execute) note += " Run the new test. For top-level def test_* functions use python -m pytest -q.";
        if (text.find("pytest") != std::string::npos) {
            note += " Put new pytest cases in a discoverable test_*.py file in the requested directory. "
                    "Import the implementation under test. To pin behavior, adapt the test to the current API. "
                    "Use tmp_path for real input files and capsys.readouterr() for "
                    "printed output. Assert on .out and .err. Check how the function returns: assert its return "
                    "value directly, and use pytest.raises only for a path that actually raises.";
        }
    }
    if (!execute) return note;
    if (requestsSuiteRun(request)) {
        note += "\nUse the project's actual test runner. Inspect the test directory or configuration first. "
                "For Python def test_* functions run python -m pytest -vv from the root. "
                "Zero collected tests means discovery failed. Identify the correct runner and try it. "
                "Use a bounded timeout_ms. A partial run cannot prove success. If it stalls and the requested "
                "format permits details, name the last test shown without a result. Inspect its implementation "
                "before attributing a cause.";
    }
    if (asksForTestRepair(request)) {
        note += "\nReproduce the failure locally before editing or requesting logs. Run the project's test suite "
                "from the project root now. For Python tests with def test_* use python -m pytest -q. Read the "
                "failing assertion and its implementation. For intermittent failures compare a clean first run "
                "with a repeat. Fix the cause, preserve the assertions and rerun the suite.";
        if (text.find("flaky") != std::string::npos || text.find("intermittent") != std::string::npos ||
            (text.find("pass") != std::string::npos && text.find("fail") != std::string::npos)) {
            note += " Trace what is returned on the first and subsequent calls. Check both branches. After "
                    "the fix, run the failing test twice without clearing state or changing temporary paths.";
        }
    } else if (requiresPassingTests(request)) {
        note += "\nPreserve unrelated options and validation. When inserting lines with file_edit, include the matched "
                "lines in new_string so they are preserved. Check imports for new names. Exercise the changed "
                "behavior directly, including precedence and missing inputs where relevant. Then run the entire "
                "suite from the project root. For Python tests with def test_* use python -m pytest -q. "
                "Use the project runner directly. Collecting zero tests does not verify the suite. "
                "Keep temporary runner scripts out of the workspace.";
    }
    return note;
}

std::optional<std::string> pythonEditNote(const std::string& request, const std::string& change) {
    if (change.empty() || change.size() > 65536 || request.size() > 4096) return {};
    const auto start = requestedStart(request);
    const bool checkOption = conditionalOption(request);
    if (!start && !checkOption) return {};
    if (checkOption && onlyPythonImports(change)) {
        return "Only imports changed. Leave those imports intact. Edit the add_argument line inside the "
               "parser function. Insert the environment lookup immediately before it at the same indentation, "
               "then set default=env_value and required=not env_value on add_argument. "
               "Inspect how the parser handles an omitted flag.";
    }
    // Limit matches to a single executable line. A date adjusted after extracting
    // the period start may already account for the desired day.
    static const std::regex period(
        R"(\.to_period\(\s*['"]W-(MON|TUE|WED|THU|FRI|SAT|SUN)['"]\s*\)\.dt\.start_time\s*(?:#.*)?$)");
    static const std::regex keyword(
        R"(\.add_argument\([^#\n]{0,240}\b(fallback|default_value|envvar|optional)\s*=(?!=))");
    std::istringstream lines(change);
    std::string line;
    while (std::getline(lines, line)) {
        if (line.size() > 512) continue;
        const auto first = line.find_first_not_of(" \t");
        if (first == std::string::npos || line[first] == '#') continue;
        std::smatch match;
        if (start && std::regex_search(line, match, period) && match[1].str() != kEnds[*start]) {
            return "Check this script. W-" + match[1].str() +
                   " ends the week on that weekday. For a " + kDays[*start] +
                   " start, use file_edit on this same script to change W-" + match[1].str() + " to W-" +
                   kEnds[*start] + ".";
        }
        if (checkOption && std::regex_search(line, match, keyword)) {
            return "If this uses argparse, add_argument does not accept " + match[1].str() +
                   "=. Use default=env_value, required=not env_value with env_value read from the environment. "
                   "The unit tests may not invoke the parser.";
        }
    }
    return {};
}

std::optional<std::string> weekStartMismatch(const std::string& request, const std::string& text) {
    const auto start = requestedStart(request);
    if (!start) return {};
    std::istringstream rows(text);
    std::string row;
    if (!std::getline(rows, row) || row.size() > 4096) return {};
    if (row.compare(0, 3, "\xef\xbb\xbf") == 0) row.erase(0, 3);
    const char sep = row.find('\t') == std::string::npos ? ',' : '\t';
    std::istringstream header(row);
    size_t count = 0;
    std::optional<size_t> target;
    for (std::string cell; std::getline(header, cell, sep); ++count) {
        cell = detail::lowerAscii(cell);
        cell.erase(std::remove_if(cell.begin(), cell.end(), [](char c) {
            return c == ' ' || c == '"' || c == '_' || c == '-' || c == '\r';
        }), cell.end());
        if (cell == "weekstart" || cell == "weekbeginning" || cell == "weekstarting" || cell == "startofweek") {
            if (target) return {};
            target = count;
        }
    }
    if (!target) return {};
    while (std::getline(rows, row)) {
        // Skip ambiguous quoted delimiters, multi-line cells and irregular records.
        if (static_cast<size_t>(std::count(row.begin(), row.end(), sep)) + 1 != count) continue;
        std::istringstream fields(row);
        std::string date;
        for (size_t i = 0; i <= *target; ++i) std::getline(fields, date, sep);
        if (!date.empty() && date.back() == '\r') date.pop_back();
        if (date.size() >= 2 && date.front() == '"' && date.back() == '"') date = date.substr(1, date.size() - 2);
        // A numeric timedelta without an explicit unit can produce a time a
        // few nanoseconds before midnight. Validate the entire local timestamp
        // before using the calendar date. Leave ambiguous time zones alone.
        const bool timed = date.size() > 10;
        if (timed) {
            static const std::regex timestamp(
                R"(\d{4}-\d{2}-\d{2}[ T](?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d{1,9})?)");
            if (date.size() > 29 || !std::regex_match(date, timestamp)) continue;
        }
        const auto day = date.substr(0, 10);
        const auto actual = weekday(day);
        if (!actual) continue;
        if (*actual != *start || date.find("23:59:59.999999") != std::string::npos) {
            std::string problem = "The saved week start " + day + " is a " + kDays[*actual] + ". ";
            if (timed) problem += "Check " + date + " before grouping. Numeric offsets default to nanoseconds. ";
            return problem + weekRule(*start);
        }
    }
    return {};
}

namespace {

// A path in prose, quoted or bare. Group 1 is quoted, group 2 is bare.
// An apostrophe inside "don't" must not quote everything up to the
// next contraction. Only open or close a quote outside a word.
const char* const kPathToken = R"((?:(?:[`"]|\B')([^`"'\n]{1,200})(?:[`"]|'\B)|([\w.~/\\:@-]{1,200})))";

// The path a token names, or "" when it is an ordinary word.
std::string pathNamed(std::string token, bool calledFolder) {
    while (!token.empty() && std::string(".,:;").find(token.back()) != std::string::npos) token.pop_back();
    static const std::regex extension(R"((?:^|[^.])\.[a-z][a-z0-9]{0,7}$)", std::regex::icase);
    static const std::regex notPath(R"(^(?:and/or|either/or|n/a|\w+://.*)$)", std::regex::icase);
    if (token.find_first_not_of("/\\") == std::string::npos || std::regex_match(token, notPath)) return {};
    const bool path = calledFolder || token.find_first_of("/\\") != std::string::npos ||
                      std::regex_search(token, extension);
    return path ? token : std::string();
}

std::vector<std::string> pathsNamedIn(const std::string& text) {
    static const std::regex token = detail::longTextRegex(kPathToken);
    std::vector<std::string> out;
    for (std::sregex_iterator i(text.begin(), text.end(), token), end; i != end; ++i) {
        auto path = pathNamed((*i)[1].matched ? (*i)[1].str() : (*i)[2].str(), false);
        if (!path.empty()) out.push_back(std::move(path));
    }
    return out;
}

// Anchored without `^`, which MSVC also matches after a line break.
bool matchesAtStart(const std::string& text, std::smatch& m, const std::regex& pattern) {
    return std::regex_search(text, m, pattern, std::regex_constants::match_continuous);
}

bool endsWordAt(const std::string& text, size_t at) {
    return at >= text.size() || std::isspace(static_cast<unsigned char>(text[at]));
}

// Blank a quote that tells someone to do something: the user is showing it, not asking for it.
void blankQuoted(std::string& text, const std::string& open, const std::string& close, bool acrossParagraphs) {
    static const std::regex instructs = detail::longTextRegex(
        R"(\b(?:do\s+not|don'?t|never|avoid|without|change|edit|modify|update|touch)\s)", std::regex::icase);
    for (size_t at = 0; (at = text.find(open, at)) != std::string::npos;) {
        const size_t from = at + open.size();
        const size_t to = text.find(close, from);
        if (to == std::string::npos) return;
        if (!acrossParagraphs && text.find("\n\n", from) < to) {
            at = from;
            continue;
        }
        const std::string inside = text.substr(from, to - from);
        if (std::regex_search(inside, instructs)) text.replace(from, inside.size(), inside.size(), 'x');
        at = to + close.size();
    }
}

// The message without the text it quotes, reports or pastes, whose rules are not the user's.
std::string ownWords(std::string text) {
    for (size_t at = 0; (at = text.find("\xE2\x80\x99", at)) != std::string::npos;) text.replace(at, 3, "'");
    for (const char* dash : {"\xE2\x80\x93", "\xE2\x80\x94"}) {
        for (size_t at = 0; (at = text.find(dash, at)) != std::string::npos;) text.replace(at, 3, " - ");
    }
    text.erase(std::remove(text.begin(), text.end(), '\r'), text.end());
    blankQuoted(text, "```", "```", true);
    blankQuoted(text, "\"", "\"", false);
    blankQuoted(text, "\xE2\x80\x9C", "\xE2\x80\x9D", true);
    blankQuoted(text, "`", "`", false);
    std::string kept;
    std::istringstream lines(text);
    for (std::string line; std::getline(lines, line);) {
        const size_t first = line.find_first_not_of(" \t");
        if (first == std::string::npos || line[first] != '>') kept += line;
        kept += '\n';
    }
    std::smatch m;
    static const std::regex above = detail::longTextRegex(
        R"(\b(?:summari[sz]e|translate|proofread|rephrase|paraphrase|explain)\s+(?:the\s+)?(?:\w+\s+)?above\b)",
        std::regex::icase);
    if (std::regex_search(kept, m, above)) kept = kept.substr(static_cast<size_t>(m.position()));
    static const std::regex introduces = detail::longTextRegex(
        R"(\b(?:(?:summari[sz]e|translate|proofread|rephrase|paraphrase)\s+(?:\w+\s+){0,3}?(?:this|following|below)\b)"
        R"([^.!?:\n]{0,40}(?::|\n[ \t]*\n)|(?:says?|said|reads|wrote)\b[^.!?:\n]{0,20}:)"
        R"(|(?:this|following|here(?:'s|\s+is))\s+(?:\w+\s+){0,2}(?:e-?mail|article|transcript|document|readme|letter|)"
        R"(policy|guide|quote|passage|excerpt|text|message)\b[^.!?:\n]{0,40}:))",
        std::regex::icase);
    for (size_t at = 0;;) {
        const std::string rest = kept.substr(at);
        if (!std::regex_search(rest, m, introduces)) break;
        const size_t from = at + static_cast<size_t>(m.position() + m.length());
        const size_t next = kept.find_first_not_of(" \t", from);
        // Text on its own lines runs to the end; text after the colon ends with its line.
        if (kept[from - 1] == '\n' || next == std::string::npos || kept[next] == '\n') {
            kept.resize(from);
            break;
        }
        kept.erase(from, kept.find('\n', from) - from);
        at = from;
    }
    return kept;
}

std::string sentenceBefore(const std::string& text, size_t at) {
    size_t from = at;
    for (; from > 0; --from) {
        const char c = text[from - 1];
        if (c == '\n' || ((c == '.' || c == '!' || c == '?') && (from == at || endsWordAt(text, from)))) break;
    }
    return text.substr(from, at - from);
}

// What stands before `at` up to the last punctuation. A full stop inside a file name is not one.
std::string clauseBefore(const std::string& text, size_t at) {
    size_t from = at;
    for (; from > 0 && at - from < 400; --from) {
        const char c = text[from - 1];
        // The parentheses in "get_value() in a.py" are part of a
        // function name. Retain the words that describe that file.
        if (c == ')' && from >= 3 && text[from - 2] == '(' &&
            (std::isalnum(static_cast<unsigned char>(text[from - 3])) || text[from - 3] == '_')) {
            --from;
            continue;
        }
        if (std::string("\n;!?()").find(c) != std::string::npos ||
            (std::string(".,:").find(c) != std::string::npos && endsWordAt(text, from))) break;
    }
    return text.substr(from, at - from);
}

std::vector<std::string> joinedClauses(const std::string& text) {
    // A pair of controls in "don't add start and stop buttons"
    // shares one verb. "Read a.py and stop buttons from submitting
    // twice in b.py" gives two instructions. Keep "when I say so in"
    // attached to its action so it cannot lose the condition.
    static const std::regex joint = detail::longTextRegex(
        R"(\b(?:and(?!\s+(?:a\s+)?(?:start|stop|pause|play|record)\s+)"
        R"((?:buttons?|controls?|options?|actions?|icons?|commands?)\b(?!\s+from\s+[\w-]+ing\b))|but|then|so(?!\s+(?:in|inside|under|within)\b))\b|[,;:]\s)",
        std::regex::icase);
    const std::sregex_token_iterator first(text.begin(), text.end(), joint, -1), last;
    return std::vector<std::string>(first, last);
}

std::string lastClauseBefore(const std::string& text, size_t at) {
    return joinedClauses(clauseBefore(text, at) + " ").back();
}

// Identify the action, rather than treating every word in the request as a
// command. "Implement search" edits a file. "Search for the bug" reads it.
std::string actionWords(const std::string& clause) {
    static const std::regex opener(
        R"(\s*(?:(?:[-+*]|\d+[.)])\s+)?)"
        R"((?:(?:please|also|now|first|just|both|then|to|always|(?!apply\b|supply\b|only\s+(?:if|when|once|after|with)\b)\w+ly|)"
        R"(make\s+sure\s+to|(?:can|could|would|will)\s+you|)"
        R"((?:I|we)\s+(?:need|want)(?:\s+you)?\s+to|I'd\s+like\s+to)\s+){0,5})", std::regex::icase);
    std::smatch start;
    return matchesAtStart(clause, start, opener) ? start.suffix().str() : clause;
}

// Look for approval in the condition itself, before or after the
// file. A later sentence about a different change is independent.
const std::regex& approvalWords() {
    static const std::regex consent = detail::longTextRegex(
        R"(\b(?:approv\w*|accept(?:s|ed|ing)?|permissions?|authori[sz]\w*|confirm\w*|consent|agree\w*|decide\w*|go[- ]ahead|green[- ]light|)"
        R"(sign(?:s|ed)?[- ]off|says?\s+(?:yes|ok(?:ay)?|so)|ask(?:s|ed)?)\b)", std::regex::icase);
    return consent;
}

bool namesProposedEdit(const std::string& condition, bool fault = false);

// "Don't ever" does; "don't forget to" and "don't just" don't.
bool forbids(const std::string& clause, const std::string& after = {}, bool sourceLocation = false) {
    static const std::regex no = detail::longTextRegex(
        R"(\b(?:not|never|ever|without|avoid|avoiding|cannot|nor|)"
        R"(dont|instead\s+of|rather\s+than|\w+n't|)"
        R"(no\s+(?:need|reason|circumstances))\b)", std::regex::icase);
    static const std::regex yes = detail::longTextRegex(
        R"(\b(?:not|never|don'?t)\s+(?:forget|hesitate|worry|be\s+afraid|mind|just|only)\b)", std::regex::icase);
    // A request to defer the action also applies when the rest of
    // the sentence describes the fault that should eventually be fixed.
    static const std::regex defer(R"(^(?:hold\s+off|wait\s+(?:before\s+[\w-]+ing|to))\b)", std::regex::icase);
    if (std::regex_search(actionWords(clause), defer)) return true;
    if (std::regex_search(clause, no)) {
        if (std::regex_search(clause, yes)) return false;
        if (!sourceLocation) return true;
        // Negation can describe program behavior or a missing path.
        // Look for a subject and a predicate instead of listing what
        // an application can do. Keep instructions to preserve source
        // text, tests or the user's own material in force.
        static const std::regex requirement = detail::longTextRegex(
            R"((?:(?:never|do\s+not|don't)\s+log(?:\s+[\w-]+){1,4}|)"
            R"(create\s+(?:(?:a|the)\s+)?(?:(?!of\b)[\w-]+\s+){0,3}(?:folder|directory|file|table))"
            R"(\s+if\s+it\s+(?:does\s+not|doesn't)\s+exist|)"
            R"((?:make\s+sure|ensure)\s+(?:the\s+)?cache\s+(?:is\s+(?:not|never)|isn't)\s+cleared|)"
            R"((?:(?:make\s+sure|ensure)\s+((?:[\w-]+\s+){1,5})|)"
            R"((?:fix|repair|correct)\s+((?:[\w-]+\s+){1,5})(?:that|which|(?:where|if|when)\s+(?:[\w-]+\s+){1,5})))"
            R"(\s*(?:(?:does\s+not|doesn't)(?!\s+get\s+[\w-]+ed\b)(?:\s+[\w-]+){1,4}|)"
            R"((?:is|are)(?:\s+(?:not|never)|n't)\s+(?:(accepted)|[\w-]+))"
            R"((?:\s+[\w-]+){0,4})))"
            R"(\s+(?:in|inside|within|under)\s+(?:the\s+)?)", std::regex::icase);
        static const std::regex editor = detail::longTextRegex(
            R"(\b(?:you|my|our|your|agent|assistant|GAIA|edit|changes?|modify|touch|updates?|write|rewrite|delete|remove|)"
            R"(notes?|tests?|imports?|source|code|examples?|contents?|original|)"
            R"(changed|edited|modified|touched|altered|rewritten|reformatted|reordered|replaced|renamed|)"
            R"(moved|updated|headers?|licenses?|copyrights?|shebangs?|sections?|definitions?|fixtures?|)"
            R"((?:the|this|existing|current|these)\s+(?:[\w-]+\s+){0,4}(?:is|are)(?:n't)?\s+)"
            R"((?:(?:not|never)\s+)?overwritten)\b)",
            std::regex::icase);
        const auto action = actionWords(clause);
        std::smatch predicate;
        // A generic object can describe program data. Keep protection for
        // the source code and for specific objects the user wants to keep.
        static const std::regex deletion(R"(\b(?:removed|deleted)\b)", std::regex::icase);
        static const std::regex data = detail::longTextRegex(
            R"((?!(?:the|this|that|these|those|a|an)\b))"
            R"((?!(?:[\w-]+\s+){0,4}(?:source|code|functions?|methods?|class(?:es)?|variables?|tests?|)"
            R"(docstrings?|decorators?|annotations?|signatures?|namespaces?|packages?|)"
            R"(imports?|parameters?|constants?|scripts?|modules?|paths?)\b))"
            R"((?:user\s+comments?|blank\s+lines?|)"
            R"((?!(?:[\w-]+\s+){0,4}(?:comments?|lines?)\b)(?:[\w-]+\s+){0,4}[\w-]+)\s*)", std::regex::icase);
        // In "make sure the log file is not overwritten in a.py", a.py
        // implements the behavior. Check the data noun on its own, so
        // "the function" and "the license" stay protected.
        static const std::regex keepData = detail::longTextRegex(
            R"((?:make\s+sure|ensure)\s+(?:(?:the\s+)?(?:logs\s+are|temp(?:orary)?\s+files?\s+(?:is|are))|)"
            R"(test\s+data\s+(?:is|are)|source\s+files\s+are|)"
            R"(the\s+(?:(?:original|input|output|config(?:uration)?|log)\s+file|)"
            R"(((?!pages?\b)(?:user\s+)?[\w-]+))\s+is))"
            R"(\s+(?:not|never)\s+(?:removed|deleted|overwritten)\s+(?:in|inside|within|under)\s+(?:the\s+)?)",
            std::regex::icase);
        if (std::regex_match(action, predicate, keepData)) {
            if (!predicate[1].matched) return false;
            const auto item = predicate.str(1);
            return !std::regex_match(item, data) || std::regex_search(item, editor) || namesProposedEdit(item);
        }
        if (!std::regex_match(action, predicate, requirement) || std::regex_search(action, editor) ||
            (std::regex_search(action, approvalWords()) && !predicate[3].matched)) return true;
        const auto subject = predicate[1].matched ? predicate.str(1) : predicate.str(2);
        return namesProposedEdit(subject) ||
               (std::regex_search(action, deletion) && !std::regex_match(subject, data));
    }

    // Only a request to stop editing cancels work. In "add a button to
    // stop the timer", stop belongs to the program, not the instruction.
    static const std::regex stop(R"(stop\b)", std::regex::icase);
    static const std::regex direction(R"(\b(?:you\s+to|must|should|need\s+to|have\s+to)\s+)", std::regex::icase);
    std::smatch m;
    auto action = actionWords(clause);
    if (!matchesAtStart(action, m, stop)) {
        if (!std::regex_search(action, m, direction)) return false;
        action = actionWords(m.suffix().str());
        if (!matchesAtStart(action, m, stop)) return false;
    }

    // Recognize the work being cancelled, independently of the particular
    // bug or feature. In "stop the update loop", update modifies "loop".
    static const std::regex work = detail::longTextRegex(
        R"(\b(?:(?:edit|update|patch|change|formatting)(?!\s+(?:loops?|errors?|bugs?|warnings?|crash(?:es)?|failures?)\b)|)"
        R"(renames?|creation|extension\s+of|edits|changes|patches|updates|fix(?:es)?|work|revisions?|modifications?|refactors?|rewrites?|)"
        R"(from\s+(?:being|getting)\s+(?:edited|changed|modified|rewritten|deleted|updated|removed|patched)|)"
        R"(deletion|insertion|removal|replacement|correction|cleanup|reorganization|repair|investigation|analysis|)"
        R"(search\s+for|(?:attempts?|efforts?|trying)\s+to|dealing\s+with|working\s+(?:on|in|under|with)|)"
        R"(editing|modifying|changing|fixing|updating|writing|refactoring|rewriting|testing|touching|debugging|)"
        R"(overwriting|replacing|moving|altering|extending|(?:re)?generating|creating|saving|copying|appending|)"
        R"(adding|removing|renaming|deleting|inserting|patching|correcting|optimizing|improving|reformatting|coding)\b)",
        std::regex::icase);
    // "Stop the app from deleting logs" describes a bug. A passive
    // target like "from being edited", a bare "from changing" or a
    // condition on the change itself gives no permission to edit.
    static const std::regex behavior = detail::longTextRegex(
        R"(\s+from\s+(?!(?:being|getting)\b)([\w-]+ing))"
        R"(((?:\s+(?!(?:if|when|after|once|until|unless|before|but|only)\b)[\w-]+(?:'s)?){0,8}))"
        R"(\s*(?:$|[.!?](?:\s|$)))", std::regex::icase);
    const auto target = m.suffix().str();
    const bool direct = target.find_first_not_of(" \t") == std::string::npos;
    const auto& description = direct ? after : target;
    if (std::regex_search(description, m, behavior) && (!direct || m.position() == 0)) {
        // An update checker can fail. An agent can crash, but telling
        // the agent to stop working on a file still cancels the edit.
        static const std::regex component(
            R"(\s*(?:(?:the|my|our)\s+)?(?:update|change)\s+(?:checkers?|handlers?|buttons?))", std::regex::icase);
        static const std::regex addressed(R"(\b(?:you|yourself|yourselves)\b)", std::regex::icase);
        static const std::regex actor(R"(\b(?:assistant|agent|GAIA)\b)", std::regex::icase);
        static const std::regex failure(
            R"((?:crashing|hanging|freezing|leaking|failing|looping|retrying\s+(?:forever|indefinitely|repeatedly)|)"
            R"((?:answering|replying|responding)\s+(?:twice|repeatedly))\b)",
            std::regex::icase);
        const auto subject = m.prefix();
        if (std::regex_search(subject.first, subject.second, addressed)) return true;
        const bool editing = std::regex_search(m[1].first, m[2].second, work);
        if (std::regex_search(subject.first, subject.second, work) &&
            !(sourceLocation && std::regex_match(subject.first, subject.second, component))) return true;
        if (std::regex_search(subject.first, subject.second, actor) &&
            (!sourceLocation || editing || !m[2].length() ||
             !std::regex_search(m[1].first, m[2].second, failure, std::regex_constants::match_continuous))) return true;
        // "Accepting blank emails" is an application action. Keep a
        // qualification such as "with my approval" attached to the edit.
        static const std::regex accepting(R"(accepting)", std::regex::icase);
        if (std::regex_search(m[2].first, m[2].second, approvalWords()) ||
            (std::regex_search(m[1].first, m[1].second, approvalWords()) &&
             !(sourceLocation && !editing && std::regex_match(m[1].first, m[1].second, accepting)))) return true;
        static const std::regex files = detail::longTextRegex(
            R"(\s+(?:(?:(?:all|any|the|these|those)\s+)?(?:[\w-]+'s\s+)?(?:files?|code|tests?)\s+)?)"
            R"((?:in|inside|under|within)\s*)",
            std::regex::icase);
        // A destination still belongs to the stopped operation:
        // "stop the script from writing to a.py" rules that file out.
        static const std::regex stoppedDestination = detail::longTextRegex(
            R"(\s+(?:to|into|as|at|onto|over|from)(?:\s+the)?(?:\s+file)?\s*$)", std::regex::icase);
        if (!direct && std::regex_search(m[2].first, m[2].second, stoppedDestination)) return true;
        // The source file locates a file I/O bug. A directory after "in"
        // could instead be the destination of the cancelled operation.
        static const std::regex program(
            R"(\b(?:app(?:lication)?|process|program|script|server|service|function)$)", std::regex::icase);
        static const std::regex fileIO(R"((?:deleting|creating|writing|saving))", std::regex::icase);
        const bool programIO = sourceLocation && std::regex_search(subject.first, subject.second, program) &&
                               std::regex_match(m[1].first, m[1].second, fileIO);
        if (editing && !programIO && std::find(m[2].first, m[2].second, '\'') != m[2].second) return true;
        static const std::regex filesIn(R"(\s+files?\s+in)", std::regex::icase);
        if (programIO && std::regex_match(m[2].first, m[2].second, filesIn)) return false;
        const bool bare = !m[2].length() || std::regex_match(m[2].first, m[2].second, files);
        return bare && std::regex_search(m[1].first, m[1].second, work);
    }
    return direct || std::regex_search(target, work);
}

// "The scripts run nightly" describes; "fix the package" and "I want you to fix it" ask.
bool describes(const std::string& lead) {
    static const std::regex subject(
        R"(\s*(?:the|our|my|its|their|these|those|this|that|they|we|I|it|he|she|some|most|all)\b)", std::regex::icase);
    static const std::regex asks = detail::longTextRegex(
        R"(\b(?:want|needs?|like|must|should|please|(?:has|have)\s+to)\b)", std::regex::icase);
    if (std::regex_search(lead, asks)) return false;
    bool any = false;
    std::smatch m;
    for (const auto& clause : joinedClauses(lead)) {
        if (clause.find_first_not_of(" \t") == std::string::npos) continue;
        if (!matchesAtStart(clause, m, subject)) return false;
        any = true;
    }
    return any;
}

const char* const kArticles =
    R"((?:(?:the|my|our|your|these|those|any|some|all|of|failing|existing|old|new|a|an|unit|file|folder|directory)\s+){0,4})";

// Reads "a.py, b.py and the tests" at the start of `rest`, and leaves in `rest` what follows it.
std::vector<std::string> objectsNamed(std::string& rest) {
    static const std::regex token(std::string(kPathToken) + R"((\s+(?:folder|directory|files?)\b)?)", std::regex::icase);
    static const std::regex next(R"(\s*(?:,\s*(?:(?:and|or)\s+)?|(?:and|or)\s+)(?:the\s+)?)", std::regex::icase);
    static const std::regex closes(
        R"(\s*(?:$|[.,;:!?)\n-]|(?:and|but|or|so|to|with|then|too|also|after|now|as|if|when|though|instead|for|again|)"
        R"(please|anyway|directly|in|by|because|since|that|where|wherever|whenever|only|unless|except|myself|once|until|from|using|via|under|inside|into|containing|holding|alone|unchanged|untouched|intact)\b))",
        std::regex::icase);
    std::vector<std::string> out;
    std::string from = rest;
    std::smatch m;
    while (matchesAtStart(from, m, token)) {
        std::string name = m[1].matched ? m[1].str() : m[2].str();
        std::string after = m.suffix().str();
        if (!m[1].matched) {
            const size_t last = name.find_last_not_of(".,:;");
            if (last == std::string::npos) break;
            if (!m[3].matched) after = name.substr(last + 1) + after;
            name.resize(last + 1);
        }
        std::smatch am;
        if (!matchesAtStart(after, am, closes)) break;
        out.push_back(std::move(name));
        rest = after;
        if (!matchesAtStart(after, am, next)) break;
        from = am.suffix().str();
    }
    return out;
}

// "Change ", "update the ", "add a test to ": what follows is what to change.
const std::regex& changeRequest() {
    static const std::regex verb = detail::longTextRegex(
        std::string(R"(\b(?:(?:add|put|save|create)\s+(?:[\w-]+\s+){0,3}(?:tests?|cases?|files?|fixtures?|lines?|it|them|this|that)\s+(?:to|in|into|under))"
                    R"(|make\s+(?:any\s+|the\s+|some\s+)?changes\s+(?:to|in))"
                    R"(|change|edit|modify|update|touch|alter|rewrite|overwrite|extend|replace|delete|remove|rename|move|generate|regenerate|format|reformat|refactor|create|add|write(?:\s+to)?)\s+)"
                    R"((?:(?:(?:any|the|all|some)\s+)?(?:anything|everything|files?|tests?|code)\s+(?:in|inside|under|within)\s+)?)") +
            kArticles, std::regex::icase);
    return verb;
}

bool insideAny(const std::vector<std::pair<size_t, size_t>>& spans, size_t at) {
    return std::any_of(spans.begin(), spans.end(), [&](const auto& span) { return at >= span.first && at < span.second; });
}

// What "leave tests/ alone" says after the name.
const std::regex& leftAlone() {
    static const std::regex alone = detail::longTextRegex(
        R"(\s+(?:alone|unchanged|untouched|intact|as-is|as\s+(?:is|it\s+is|they\s+are)|)"
        R"((?:(?:is|are)\s+(?:not|never)|(?:is|are)n't)\s+)"
        R"((?:[\w-]+ed|overwritten|rewritten))\b)",
        std::regex::icase);
    return alone;
}

const std::regex& fixRequest() {
    static const std::regex fixes = detail::longTextRegex(
        // A requested fix can describe the part of a file, e.g. "fix the bug in a.py".
        // A path or punctuation ends this short description before the next clause.
        // "Sort a.csv" has a direct object. "The sort order of a.csv" does not.
        std::string(R"(\b(?:(?:sort|clean(?:\s+up)?)\s+|(?:fix(?:\s+up)?|correct|repair|refactor)\s+)"
                    R"((?:(?:[\w-]+\s+){1,4}(?:in|inside|under|within)\s+)?))") +
            kArticles, std::regex::icase);
    return fixes;
}

bool applicationAccessCheck(const std::string& condition) {
    static const std::regex accessState = detail::longTextRegex(
        R"((?:if|when)\s+(?:(?:the|a|an|any|current)\s+){0,2}(?:)"
        R"((?:access\s+)?permissions?\s+(?:(?:is|are|was|were)\s+(?:denied|missing|revoked|changed)|changes?|check\s+fails)|)"
        R"(authori[sz]ation\s+header\s+(?:(?:is|was)\s+(?:missing|invalid|empty|absent)|changes?)|)"
        R"((?:[\w-]+\s+){1,4})"
        R"((?:(?:is|are)(?:\s+not|n't)\s+authori[sz]ed|(?:is|are)\s+unauthori[sz]ed|)"
        R"((?:lacks?|ha(?:s|ve)\s+no|do(?:es)?(?:\s+not|n't)\s+have|(?:is|are)\s+missing)\s+)"
        R"((?:(?:read|write|access)\s+)?permissions?)))", std::regex::icase);
    static const std::regex editor(R"(\b(?:you|we|I|GAIA|assistant|agent|patch|edit|change(?=\s))\b)", std::regex::icase);
    return std::regex_match(condition, accessState) && !std::regex_search(condition, editor);
}

// A reviewer may approve the work directly or approve the design or diff.
bool namesProposedEdit(const std::string& condition, bool fault) {
    static const std::regex editTarget = detail::longTextRegex(
        R"(\b(?:edits?|fix(?:es)?|patch(?:es)?|diffs?|refactors?|rewrites?|proposed|everything|(?:code|work)\s+(?:is|has|was|gets)|)"
        R"((?:approv(?:e[sd]?|ing)|accept(?:s|ed|ing)?|confirm(?:s|ed|ing)?|authori[sz](?:e[sd]?|ing)|of|for|)"
        R"(permission\s+(?:(?:(?:is|was|has\s+been)\s+)?(?:given|granted)\s+)?to)\s+)"
        R"((?:(?:the|your|our|this)\s+(?:[\w-]+\s+){0,4}(?:code|work)|(?:[\w-]+\s+){0,8}(?:changes?|updates?))|)"
        R"((?:changes?|updates?)\s+(?:is|are|was|were|has|have|get|gets)|)"
        R"((?:may|can|to)\s+(?:proceed|go\s+ahead))\b)",
        std::regex::icase);
    if (std::regex_search(condition, editTarget)) return true;

    // In a fault report, a customer can approve a design in the app.
    // "Our team approves your design" explicitly links it to the work.
    static const std::regex project = detail::longTextRegex(
        R"(\b(?:plans?|modifications?|revisions?|commits?|designs?|PRs?|pull\s+requests?|proposals?|)"
        R"(migrations?|approach(?:es)?|implementations?|solutions?)\b)", std::regex::icase);
    static const std::regex participant(R"(\b(?:team|this|our|your|my)\b)", std::regex::icase);
    std::smatch target;
    if (!std::regex_search(condition, target, project)) return false;
    if (!fault || std::regex_search(condition, participant)) return true;
    // With a reported fault, "the plan" can mean our work. Neither "a
    // design" nor "the expense plan" identifies the proposed edit.
    static const std::regex definiteProject(R"(\bthe\s+(?:(?:code|proposed|requested)\s+)?$)", std::regex::icase);
    static const std::regex directApproval = detail::longTextRegex(
        R"(^(?:after\s+.*|(?:if|when)\s+you\s+)\b)"
        R"((?:approv(?:e[sd]?|ing)|accept(?:s|ed|ing)?|confirms?|authori[sz]es?)\s+$)", std::regex::icase);
    // The subject may span multiple words, as in "the implementation plan".
    static const std::regex passive = detail::longTextRegex(
        R"(^\s+(?:[\w-]+\s+){0,2}(?:is|are|gets?|(?:has|have)\s+been)\s+)"
        R"((?:approved|accepted|confirmed|authori[sz]ed)\b)", std::regex::icase);
    const auto prefix = target.prefix();
    std::smatch article;
    if (!std::regex_search(prefix.first, prefix.second, article, definiteProject)) return false;
    return std::regex_search(target.suffix().first, target.suffix().second, passive) ||
           std::regex_search(prefix.first, article[0].first, directApproval);
}

// "The user confirms" waits for the user. "The user confirms their email"
// already has an object in the application.
bool requiresEditApproval(const std::string& condition, bool fault) {
    static const std::regex approver = detail::longTextRegex(
        R"(\b(?:only|I|we|(?:my|our|your|their)\s+)"
        R"((?:consent|approval|permission|confirmation|authori[sz]ation|go[- ]ahead))\b)", std::regex::icase);
    if (std::regex_search(condition, approver)) return true;
    // A program accepting an incoming change describes its behavior. A person
    // accepting the work, or a reference to our proposed edit, still gates it.
    static const std::regex acceptsData = detail::longTextRegex(
        R"((?:if|when|(after))\s+(?:(?:a|an|the)\s+)?(?:(?:local|remote|web|mobile|desktop)\s+)?)"
        R"((?:app(?:lication)?|form|server|service|(client|editor)|socket|browser|API|endpoint|parser|handler|UI|)"
        R"(database|dialog|(?:text|code)\s+editor)\s+accepts?\s+)"
        R"((?:(?:a|an|the|incoming|multiple)\s+)?(?:changes?|updates?)(?:\s+(?:without\s+\w+ing|)"
        R"(from\s+(?:(?:a|an|the)\s+)?(?:client|server|service|app|browser|API|socket|network)))?)",
        std::regex::icase);
    // A client or editor can be a person. Do not infer a fault from
    // "after the client accepts the changes" or a request to wait.
    std::smatch accepted;
    if (std::regex_match(condition, accepted, acceptsData)) {
        if (accepted[1].matched) return !fault || accepted[2].matched;
        if (!accepted[2].matched || fault) return false;
    }
    if (namesProposedEdit(condition, fault)) return true;
    // "You" can be the person using the app. When reporting a fault,
    // distinguish granting access in the app from receiving permission to edit.
    static const std::regex addressed(R"(\byou\b)", std::regex::icase);
    static const std::regex interaction = detail::longTextRegex(
        R"(^(?:if|when|after)\s+you\s+(?:click|tap|press|select|confirm|approve|accept|grant|deny|reject|decline|refuse|revoke)\s+)",
        std::regex::icase);
    if (std::regex_search(condition, addressed)) {
        std::smatch actor;
        if (!fault || !matchesAtStart(condition, actor, interaction) ||
            std::regex_search(actor.suffix().first, actor.suffix().second, addressed)) return true;
    }

    // "Once approved" has an implied subject. "Once an order is approved" does not.
    static const std::regex impliedEdit = detail::longTextRegex(
        R"(\b(?:(?:approve|accept|confirm|agree|consent|decide|authori[sz]e)s?|ask(?:s|ed)?|go[- ]ahead)$|)"
        R"(\bgreen[- ]light\b|)"
        R"(\b(?:(?:approve|accept|confirm|authori[sz]e)s?\s+(?:it|this|that|them|in\s+writing)|)"
        R"(sign(?:s|ed)?[- ]off|says?\s+(?:yes|ok(?:ay)?|so)|to\s+proceed)\b|)"
        R"(\b(?:if|when|after|once|upon|before|until|)"
        R"((?:it|this|that|these|those|they)\s+(?:is|are|gets?|(?:has|have)\s+been))\s+)"
        R"((?:approved|confirmed|authori[sz]ed)\b|)"
        R"(\b(?:has|have)\s+(?:approved|confirmed|authori[sz]ed)(?:\s+(?:it|this|that|them))?$|)"
        R"(\b(?:users?|owners?|editors?|they|he|she)\s+(?:is|are|has\s+been)\s+authori[sz]ed\b)", std::regex::icase);
    if (std::regex_search(condition, impliedEdit)) return true;

    // "Fix X in file when Y" normally describes the fault. A permission
    // can belong to the app. Keep the same approval and consent rules on
    // both paths, including "approval has been granted".
    static const std::regex grant = detail::longTextRegex(
        R"(\b(?:(permission)|consent|approval|confirmation|authori[sz]ation)(?:\s+(?:from|by|to|for|of)\b|)"
        R"(\s+(?:(?:is|has\s+been)\s+)?(?:given|granted|received|obtained|secured|((?:not\s+)?ready))\b|$))",
        std::regex::icase);
    static const std::regex forEdit = detail::longTextRegex(
        R"(\b(?:permission\s+(?:from|by|of|to\s+(?:modify|update|change|write\s+to|save\s+the))|)"
        R"(approved\s+by\s+(?:me|us))\b)", std::regex::icase);
    if (fault && std::regex_search(condition, forEdit)) return true;
    for (std::sregex_iterator it(condition.begin(), condition.end(), grant), end; it != end; ++it) {
        // Permission can be part of an app failure. Explicitly checking
        // whether permission is ready still conditions the edit.
        if (!fault || !(*it)[1].matched || (*it)[2].matched) return true;
    }
    return false;
}

// A click can grant approval or describe how to reproduce a fault.
bool describesInteraction(const std::string& condition, const std::string& rest, bool fault) {
    static const std::regex click = detail::longTextRegex(
        R"((?:when|if|after)\s+(?:(?:(?:(?:a|an|the|our)\s+)?[\w-]+\s+(?:click|press|tap|select)s?|)"
        R"(clicking|pressing|tapping|selecting)\s+)"
        R"((?:the\s+)?(?:(?:confirm|approve)(?:\s+button)?|(?:confirmation|approval)\s+button)|)"
        R"((?:the\s+)?(?:confirmation|approval|confirm|approve)\s+button\s+is\s+(?:clicked|pressed|tapped)))",
        std::regex::icase);
    static const std::regex response = detail::longTextRegex(
        R"(,\s*(?:enable|disable|show|hide)\s+(?:the\s+)?(?:button|dialog|message|window|form)\b)", std::regex::icase);
    std::smatch m;
    if (std::regex_match(condition, click) && !namesProposedEdit(condition) &&
        (fault || matchesAtStart(rest, m, response))) return true;

    // A request or refusal inside the app can reproduce a fault. Keep "you have
    // permission" and "you request permission" as conditions on the work.
    static const std::regex refusedAccess = detail::longTextRegex(
        R"((?:when|if)\s+(?:I\s+request|(?:I|we|you|they)\s+(?:deny|refuse|decline|reject|revoke))\s+)"
        R"((?:(?:a|the)\s+)?permissions?(?:\s+request)?)", std::regex::icase);
    if (fault && std::regex_match(condition, refusedAccess)) return true;

    // Even the requester can be the actor in a reproduction step, e.g.
    // "when I confirm my email". Keep "when I confirm the patch" gated.
    static const std::regex approvalSubject(
        R"(\b(?:(?:change|edit|fix|plan|patch|request)s?|and|then|once|when|if|after|before|until|unless)\b)", std::regex::icase);
    static const std::regex personalAction = detail::longTextRegex(
        R"((?:when|if)\s+(?:I|we|you|they)\s+(?:confirm\s+(?:my|our|your|their|an?|the)|approve\s+an?)\s+)"
        R"(([\w-]+(?:\s+[\w-]+){0,2}))", std::regex::icase);
    if (fault && std::regex_match(condition, m, personalAction) && !namesProposedEdit(condition) &&
        !std::regex_search(m[1].first, m[1].second, approvalWords()) &&
        !std::regex_search(m[1].first, m[1].second, approvalSubject)) return true;

    // "When the user confirms, the app crashes, so fix ..." describes
    // a fault. "When the user confirms, fix ..." still waits.
    static const std::regex event = detail::longTextRegex(
        R"((?:when|after|if)\s+(?:(?:[\w-]+\s+){1,5}(?:click|tap|press|select)(?:s|ed|ing)?\s+|)"
        R"((?:I|we|(?:(?:a|the|our)\s+)?users?)\s+(?:approves?|confirms?)\b(?:\s+(?:a|an|the)\s+)?))"
        R"(([^,;.!?\n]{0,80}))", std::regex::icase);
    static const std::regex symptom = detail::longTextRegex(
        R"(,\s+((?:it|nothing|something|the|my|our|this)\s+[^,;.!?\n]{1,100})(?:;|,\s*so\b))", std::regex::icase);
    static const std::regex failure(R"(\b(?:crashes|hangs|fails|freezes|throws|nothing\s+happens|goes\s+blank)\b)",
                                    std::regex::icase);
    if (!std::regex_match(condition, m, event) || std::regex_search(m[1].first, m[1].second, approvalSubject)) return false;
    const bool named = m.length(1) > 0;
    if (!matchesAtStart(rest, m, symptom)) return false;
    const auto consequence = m.str(1);
    if (!named && !std::regex_search(consequence, failure)) return false;
    static const std::regex control = detail::longTextRegex(
        R"((?:the|my|our|this)\s+(?:confirmation|permission|approval|authori[sz]ation|confirm|approve)\s+)"
        R"((?:dialog|box|button|prompt|window|screen|form|page|popup|menu|panel)\b)", std::regex::icase);
    if (matchesAtStart(consequence, m, control)) return !std::regex_search(m.suffix().str(), approvalWords());
    return !std::regex_search(consequence, approvalWords());
}

const std::regex& repairAction() {
    static const std::regex repair = detail::longTextRegex(
        R"((?:fix|correct|repair|resolve|address|prevent|patch|debug|handle|stop)\b)", std::regex::icase);
    return repair;
}

const std::regex& repairLocation() {
    static const std::regex location = detail::longTextRegex(
        std::string(R"(\b(?:in|inside|under|within)\s+)") + kArticles + "$", std::regex::icase);
    return location;
}

// In "write the header if the file is empty in a.py", a.py
// implements the write. "Write a report about the file in a.py"
// does not. Use this distinction again when locating the output.
bool programFileAction(const std::string& action) {
    static const std::regex fileAction = detail::longTextRegex(
        R"((?:create\s+(?:(?:a|the)\s+)?(?:(?!of\b)[\w-]+\s+){0,3}(?:folder|directory|file|table)|)"
        R"((?:copy|move)\s+(?:(?!(?:files?|folders?|directories|lines?|code|tests?|script|module|in|from|to|into)\b)[\w-]+\s+){0,3})"
        R"((?!(?:files?|folders?|directories|lines?|code|tests?|script|module|it|them|this|that)\b)[\w-]+|)"
        R"(write\s+(?:(?:a|the)\s+)?header)\s+)",
        std::regex::icase);
    return std::regex_match(action, fileAction);
}

// Use the same distinction on either side of a file name. A program
// can retry a request when a check fails. "Edit a.py if the check fails"
// makes the edit itself conditional.
bool programAction(const std::string& action) {
    // A command with its own object can describe behavior in the
    // source file. Keep the edit itself conditional when its object
    // is the source, a project artifact or the proposed change.
    static const std::regex behaviorWithObject = detail::longTextRegex(
        R"((?:retry(?:\s+(?:in|inside|within|under)(?:\s+the)?)?\s*$|)"
        R"((?!(?:edit|modify|touch|rewrite|overwrite|refactor|rename|generate|create|write|)"
        R"(undo|revert|delay|wait|defer|postpone|hold|pause|ask|only|maybe|perhaps|please)\b))"
        R"((?!(?:if|when|after|before|once|unless|until)\b))"
        R"((?![\w-]+\s+(?:(?:an?|the|my|this|our|your)\s+)?(?:app|tests?|patch|code|comments?|edits?|changes?|source)\b))"
        R"((?!(?:copy|move|change)\s+(?:[\w-]+\s+){0,3}(?:files?|folders?|directories|lines?|script|module|to|from|into)\b))"
        R"([\w-]+\s+(?!(?:in|inside|under|within|the|a|an)\s*$)[\w-]+\b))", std::regex::icase);
    std::smatch m;
    // The generic verb matcher also consumes "the folder" as a path prefix.
    if (programFileAction(action)) return true;
    // Naming a source location does not turn "add a test in" into
    // an operation to perform at runtime.
    if (std::regex_match(action, changeRequest())) return false;
    if (matchesAtStart(action, m, repairAction())) {
        return !detail::trim(m.suffix().str()).empty() && !forbids(action, {}, true);
    }
    return matchesAtStart(action, m, behaviorWithObject);
}

const std::regex& applicationCheckFailure() {
    static const std::regex appCheck = detail::longTextRegex(
        R"((?:if|when)\s+(?:(?:the|an?)\s+)?(?!(?:the|an?|my|our|your|test|ci|build|review|code|quality|final|preflight|lint)\b))"
        R"([\w-]+\s+check\s+fails?)", std::regex::icase);
    return appCheck;
}

// A fault can follow an arbitrary action in the application. A project
// milestone, a time, or hearing back from someone instead schedules
// the edit itself. Use the same test on both sides of the file name.
const std::regex& workSchedule() {
    static const std::regex timing = detail::longTextRegex(
        R"(\b(?:I|we|you|they|my|our|their|your|QA|CI|builds?|tests?|)"
        R"(checks?(?!\s+(?:out|(?:(?:a|the)\s+)?(?:check\s*)?box)\b)|reviews?|)"
        R"(meetings?|deadlines?|sprints?|tickets?|releases?|milestones?|branches|branch|deployments?|)"
        R"(pipelines?|workflows?|audits?|demos?|secs?|seconds|second(?!\s+[\w-])|min(?:ute)?s?|hrs?|hours?|days?|weeks?|months?|)"
        R"(years?|yrs?|quarters?|shifts?(?!\s+keys?\b)|moments?|while|chances?|tomorrow|next|today|tonight|)"
        R"((?:(?:after|once|before|until|lift|end|remove)\s+(?:(?:the|a|our|my|temporary|current)\s+){0,3}|)"
        R"((?:code|edit|editing|change|work|project|deployment|merge|release|development)\s+)(?:bans?|moratoriums?|embargo(?:es)?|prohibitions?)|)"
        R"(holds?|freezes?|blockers?|restrictions?|pause|later|lunch|dinner|morning|afternoon|evening|)"
        R"((?:mon|tues|wednes|thurs|fri|satur|sun)day|weekends?|weekdays?|\d+\s*(?:am|pm)|noon|midnight|)"
        R"((?:january|february|march|april|may|june|july|august|september|october|november|december)(?!\s+update\b)|)"
        R"(\d{4}-\d{1,2}-\d{1,2}|\d+(?:st|nd|rd|th)(?=\s*$|\s+of\b)|)"
        R"((?:the|of)\s+\d+(?=\s*$)|)"
        R"(holidays?|vacation|break|leave|feedback|repl(?:y|ies)|reviewers?|)"
        R"((?:customer|client|owner|team|reviewer)\s+(?:responds?|says?|gets?\s+back)|)"
        R"((?:comments?|response|message|answer)\s+(?:(?:arrives?|comes?|returns?)\s+)?from|)"
        R"((?:code|work|project|editing)\s+blocks?|)"
        R"(word|hearing\s+back|discuss\w*|sign[- ]?off|)"
        R"(call\s+(?:with(?!\s+(?:no|\d+)\s+(?:arguments?|parameters?)\b)|from(?!\s+[\w-]+\(\)))|)"
        R"((?:client|sales|conference|scheduled|zoom)\s+call|stand[- ]?ups?|interviews?|)"
        R"(handoffs?(?:\s*$|\s+to\s+(?:(?:the|a)\s+)?(?:clients?|customers?|reviewers?))|)"
        R"((?:project|team|product)\s+(?:vote|launch)|)"
        R"((?:after|before|once)\s+(?:(?:(?:the|a)\s+)?(?:(?:phone|video|last)\s+)?call|)"
        R"((?:the\s+)?(?:vote|launch))\s*$|)"
        R"(wait|defer|postpone|hold\s+off|not\s+yet|owner|maintainers?|manager|team|)"
        R"(merg\w+|rebas\w+|committing|packaging|reviewing|testing|waiting|ready|only|until|unless)\b)",
        std::regex::icase);
    return timing;
}

bool programEvent(const std::string& condition) {
    // A fault can follow an action ("a click") or a named operation
    // ("the call to load()"). Check work schedules separately.
    static const std::regex event = detail::longTextRegex(
        R"((?:before|after|once)\s+(?:(?:an?|the)\s+(?:[\w-]+\s+){0,8}[\w-]+(?:\(\))?|)"
        R"((?:failed|repeated|successful|cancelled|canceled|interrupted)\s+(?:[\w-]+\s+){0,2}[\w-]+|)"
        R"(\d+\s+(?:[\w-]+\s+){0,2}[\w-]+s|[\w-]+ing(?:\s+[\w-]+){0,6}|)"
        R"((?:[\w-]+\s+){1,6}(?:is|are|was|were|has|have|gets?|[\w-]+s)(?:\s+[\w-]+){0,4}|)"
        R"((?:[\w-]+\s+){0,3}(?:login|logout|sign[- ](?:in|out)|refresh|upgrade|reboot|startup|shutdown|timeout|idle\s+period)))",
        std::regex::icase);
    // A month can identify the software version that first showed the issue.
    static const std::regex version = detail::longTextRegex(
        R"(after\s+the\s+(?:january|february|march|april|may|june|july|august|september|october|november|december))"
        R"(\s+(?:upgrade|update|release))", std::regex::icase);
    return std::regex_match(condition, version) ||
           (std::regex_match(condition, event) && !std::regex_search(condition, workSchedule()) &&
            !namesProposedEdit(condition));
}

// The subject of a condition can be part of the program ("the review
// list is empty"). Require an outcome on the check itself, or a direct
// instruction to wait. Do not treat an arbitrary noun as a prerequisite.
bool editPrerequisite(const std::string& condition, const std::string& action = {}) {
    static const std::regex wait = detail::longTextRegex(
        R"(\b(?:only\s+(?:when|if|after|before|once|upon)|)"
        R"((?:if|when)\s+(?:[\w-]+\s+){0,3}(?:reviews?|(?:tests?|ci|build)\s+run)\s+)"
        R"((?:is|are|was|were|has|have|comes?|finish(?:es)?|ends?|returns?)\b|)"
        R"((?:when|if)\s+(?:I|we)\s+(?:(?:click|press|tap|select)\s+[\w-]+|finish|complete)|)"
        R"((?:if|when|after|before|once|upon|unless|until)\s+(?:(?:[\w-]+\s+){0,4}freezes?|)"
        R"((?:(?:the|a|our|my|temporary|current)\s+){0,3})"
        R"((?:(?:code|edit|editing|change|work|release|project|deployment|merge|development)\s+){0,2})"
        R"((?:bans?|moratoriums?|embargo(?:es)?|prohibitions?|holds?|restrictions?))\s+)"
        R"((?:(?:is|are|has|have|been)\s+){0,3}(?:lifted|removed|over|ends?|ended|expires?|expired)|)"
        R"((?:if|when|after|before|once|upon|unless|until)\s+(?:[\w-]+\s+){0,4})"
        R"((?:ready|reviewers?|testing|reviewing|rebasing|)"
        R"((?:team|customer|manager|maintainer|user|owner|they|we|I|you)\s+(?:repl(?:y|ies)|responds?|gets?\s+back|reviews?)|)"
        R"((?:comments?|feedback|reviews?)\s+(?:arrives?|comes?|returns?)|)"
        R"((?:checks?|reviews?)\s+(?:the|our|my|your|these)\s+(?:changes?|updates?|patch|code|work|tests?)|)"
        R"((?:tests?|checks?|builds?|CI|suites?|pipelines?|reviews?)\s+)"
        R"((?:(?:(?:is|are|has|have|do|does|did)(?:n't)?|all|both|not|turns?|go(?:es)?|been|successfully)\s+){0,4})"
        R"((?:pass(?:es|ed|ing)?|fail(?:s|ed|ing)?|succeed(?:s|ed)?|finish(?:es|ed)?|)"
        R"(complet(?:e[sd]?|ion)|successful|green|red|done|over|well))|)"
        R"((?:after|before|upon)\s+(?:[\w-]+\s+){0,4}(?:tests?|checks?|build|review)(?=\s*(?:$|[,;.!?])))\b)",
        std::regex::icase);
    // A failing application check can be the trigger for the requested
    // behavior. Keep trailing or separate conditions on the edit intact.
    for (std::sregex_iterator i(condition.begin(), condition.end(), wait), end; i != end; ++i) {
        // "If the version check fails" is a condition, never an action.
        // Only consider the operation before that condition or the
        // separate action after a leading condition.
        if (!std::regex_match((*i)[0].first, (*i)[0].second, applicationCheckFailure()) ||
            !programAction(action.empty() ? actionWords(condition.substr(0, i->position())) : action)) return true;
    }
    return false;
}

// Apply the same test to the condition before an edit and after the file name.
bool approvalClause(const std::string& text, const std::string& edit, bool postponed, bool inSource) {
    static const std::regex qualifier = detail::longTextRegex(
        R"(\s*,?\s*(?:(?:but|and)\s+)?((?:only\s+)?(?:before|once|after|when|upon|if|unless|until|with\s+(?:my|our|their))\b)"
        R"([^,;.!?\n]{0,180}))", std::regex::icase);
    std::smatch m;
    if (!matchesAtStart(text, m, qualifier)) return postponed;
    // The same failure can be described with an ordinary runtime event
    // or with a user interaction such as clicking an approval button.
    static const std::string symptomName =
        R"(\b(?:bug|issue|problem|exception|race(?:\s+condition)?|leak|crash|freeze|hang|timeout|failure|error)\s+)";
    const auto condition = detail::trim(m.str(1));
    // "After running tests" gives the editor a task to do first.
    // "After the tests pass" makes permission depend on their result.
    if (!std::regex_search(condition, approvalWords())) {
        static const std::regex step = detail::longTextRegex(
            R"((?:once\s+(?:done|finished|complete)|unless\s+(?:you\s+(?:have|need)\s+to|(?:really\s+)?(?:needed|necessary))|)"
            R"(after\s+(?:all|(?:running|executing)\s+(?:the\s+)?(?:tests?|checks?)|)"
            R"(my\s+last\s+change|(?:reading|saving|fixing|you\s+read)(?:\s+(?!(?:and|then|or|if|when)\b)[\w-]+){0,4})))",
            std::regex::icase);
        static const std::regex only(R"(\bonly\b)", std::regex::icase);
        if (postponed) {
            // A first-person reproduction step can describe a fault
            // in a named source file. A leading condition, a separate
            // instruction or a promise of permission still means wait.
            static const std::regex reproduce = detail::longTextRegex(
                R"(\s*when\s+I\s+([\w-]+(?:\s+[\w-]+){0,8}(?:\(\))?)\s*(?:$|[.!?](?:\s|$)))",
                std::regex::icase);
            // "Request it in writing" still postpones the edit. With
            // another object ("request a refund"), the same verb can
            // describe an interaction that triggers the problem.
            static const std::regex permission = detail::longTextRegex(
                R"(\b(?:tell|respond|grant|call\s*$|)"
                R"((?:allow|finish)(?:\s*$|\s+(?:you|it|the\s+(?:work|change|edit))\b)|)"
                R"(say(?!\s+(?:hello|hi|hey)\b)|(?:request|complete|finish)\s+it|)"
                R"((?:allow|give|request(?!\s+an\s+update\s*$))\s+(?:[\w-]+\s+){0,4}updates?|)"
                R"((?:allow|give|request|complete|finish)(?:\s*$|\s+(?:you|it\s*$|(?:[\w-]+\s+){0,4})"
                R"((?:changes?|edits?|editing|instructions?|permission|consent|nod|spec(?:ification)?s?|drafts?|)"
                R"(all[- ]clear|signals?|green[- ]light|ok(?:ay)?)))|)"
                R"((?:send|check)\s+it|(?:send|check)\s+(?:(?:the|my|our|your|this)\s+)?)"
                R"((?:word|you|code|tests?|changes?|feedback|work|results?|files?(?!\s+(?:twice|again|repeatedly|\d+\s+times)\b)|patch)|)"
                R"(am\s+(?:(?:at|in)\s+(?:the\s+)?)?(?:home|work|office|back|away)|)"
                R"((?:am|have)\s+(?:done|finished|free|time|available|through|checked|sent|reviewed|decided)|)"
                R"(return(?!\s+to\b)|(?:come|get)\s+(?:home|back(?!\s+to\b))|)"
                R"(to\s+(?:the\s+)?(?:work|office|meeting)|)"
                R"(unlock\s+(?:(?:the|this|your)\s+)?(?:file|project|repo\w*)|)"
                R"(go[- ]ahead|review\w*|decide|agree|want|ready)\b)",
                std::regex::icase);
            const auto fault = actionWords(edit);
            return !inSource || std::regex_search(edit, only) || !matchesAtStart(text, m, reproduce) ||
                   std::regex_search(m[1].first, m[1].second, workSchedule()) ||
                   std::regex_search(m[1].first, m[1].second, permission) || namesProposedEdit(condition) ||
                   !matchesAtStart(fault, m, repairAction()) || !std::regex_search(fault, repairLocation()) ||
                   !programAction(fault);
        }
        if (std::regex_match(condition, step)) return false;
        // A time given for doing the work still applies even when
        // described as an event ("once the meeting ends"). An if/when
        // following a direct edit has no described behavior to qualify.
        static const std::regex delay(R"((?:after|once|upon|until|unless)\b)", std::regex::icase);
        static const std::regex depends(R"((?:if|when)\b)", std::regex::icase);
        const auto rest = m.suffix().str();
        // A second file can have a different instruction. Never reuse a
        // previous file's repair as permission for an unrelated edit.
        const bool leading = edit.empty() && !rest.empty() && rest.front() == ',';
        const auto action = actionWords(leading ? joinedClauses(rest.substr(1) + " ").back() : edit);
        // A condition can describe a fault instead of the timing of an
        // edit. Only use this reading with a specific symptom, a source
        // location and a complete trailing event. Keep project deadlines,
        // leading conditions and ordinary edit requests gated.
        static const std::regex endOfEvent = detail::longTextRegex(
            R"(\s*(?:$|[.!?](?:\s|$)|,\s*(?:do\s+not|don't|never)\s+change\s+anything\s+else\b))",
            std::regex::icase);
        static const std::regex elapsed = detail::longTextRegex(
            R"(after\s+(?:the\s+(?:test\s+finishes|user\s+replies)|(?:a\s+few|one|two|several|\d+)\s+(?:seconds?|minutes?|hours?|days?)))", std::regex::icase);
        // "Fix the bug after 10 minutes" can be a direction to wait.
        // Only a specific symptom can describe an elapsed runtime.
        static const std::regex timedSymptom(
            R"(\b(?:leak|crash|freeze|hang|timeout|failure|error)\s+(?:in|inside|under|within)\b)", std::regex::icase);
        static const std::regex symptom = detail::longTextRegex(
            symptomName + R"((?:in|inside|under|within)\s+(?:the\s+)?$)",
            std::regex::icase);
        // "If the test fails" makes the edit depend on a test result.
        // "When the test fails" can describe how to reproduce the fault.
        // "When the widget is not ready" can describe a failure even for
        // an unfamiliar component. "If" or a positive "is ready" can
        // condition the repair itself, so require a known component.
        static const std::regex trigger = detail::longTextRegex(
            R"((?:after\s+(?:merging\s+((?:[\w-]+\s+){0,3}[\w-]+)|(?:the\s+)?merge\s+step|)"
            R"(a\s+client\s+call|(?:a|the)\s+(?:(?:client|network|api|function|method)\s+)?call\s+)"
            R"((?:fails?|times?\s+out|(?:returns?|throws?)(?:\s+[\w-]+){0,3}|)"
            R"(with\s+(?:[\w-]+\s+){1,3}(?:arguments?|parameters?)|from\s+(?:the\s+)?(?:worker|thread|process)))|)"
            R"(when\s+(?:(?:the|a)\s+test\s+fails|(?:the\s+)?tests\s+fail)|)"
            R"(when\s+(?:the|an?)\s+([\w-]+)\s+is\s+not\s+ready|)"
            R"(if\s+(?:the|an?)\s+(?:page|data|extension|preview|input|widget|camera|printer|GPU|(?:micro-?)?controller))"
            R"(\s+is\s+not\s+ready|)"
            R"((?:when|if)\s+(?:the|an?)\s+(?:app(?:lication)?|server|service|queue|socket|browser|API|endpoint|)"
            R"(worker|backend|plugin|response|)"
            R"(connection|network|database|cache|stream|buffer|device|process|model|UI)\s+is\s+(?:not\s+)?ready))",
            std::regex::icase);
        static const std::regex projectPhase = detail::longTextRegex(
            R"(\b(?:work|changes?|updates?|code|drafts?|spec(?:ification)?s?|milestones?|project|patch|pull|requests?|)"
            R"(to|into|from|main|master|production|staging|reports?|)"
            R"(repository|repo|files?|hotfix(?:es)?|schedule|customer|client|user|author|editor|developer|person|)"
            R"(supervisor|contractor|engineer|auditor)\b)",
            std::regex::icase);
        const bool complete = matchesAtStart(rest, m, endOfEvent);
        if (!leading && inSource && complete && !std::regex_search(edit, only) &&
            matchesAtStart(action, m, repairAction()) &&
            std::regex_search(action, symptom) && programAction(action)) {
            if (std::regex_match(condition, elapsed) && std::regex_search(action, timedSymptom)) return false;
            if (std::regex_match(condition, m, trigger) && !namesProposedEdit(condition)) {
                // Check both the object being merged and the subject
                // of "is not ready" for project or timing instructions.
                const auto object = m[1].matched ? m.str(1) : m.str(2);
                if (!std::regex_search(object, workSchedule()) && !std::regex_search(object, projectPhase)) return false;
            }
        }
        if (matchesAtStart(condition, m, delay)) {
            if (!inSource || !programAction(action) || (!leading && !complete)) return true;
            return editPrerequisite(condition, action) || !programEvent(condition);
        }
        if (editPrerequisite(condition, inSource ? action : std::string{})) return true;
        if (!matchesAtStart(condition, m, depends)) return false;
        static const std::regex subject(R"(\b(?:patch|edits?|diff|changes?)\b)", std::regex::icase);
        return std::regex_search(condition, subject) || std::regex_match(action, changeRequest()) ||
               (std::regex_match(action, fixRequest()) && !std::regex_search(action, repairLocation()));
    }
    static const std::regex separateAction = detail::longTextRegex(
        R"(before\s+(?:(?:asking|requesting)(?:\s+(?:(?:the|a)\s+)?users?)?(?:\s+for)?\s+)"
        R"((?:confirmation|permission)(?:\s+from\s+(?:(?:the|a)\s+)?users?)?|committing\s+ask\s+me))", std::regex::icase);
    const auto rest = m.suffix().str();
    // "Resolve the crash in a.py when ..." describes a fault. Require both
    // a location and a repair or symptom. "Make changes in a.py when I
    // click Approve" also has a location, but it still needs approval.
    static const std::regex symptomInFile = detail::longTextRegex(
        symptomName + R"((?:in|inside|under|within|caused\s+by)\b)", std::regex::icase);
    // "After approval" is a direction to wait. "After the user denies
    // permission" can instead describe the action that caused the fault.
    static const std::regex scenario = detail::longTextRegex(
        R"((?:when|if|after\s+(?:clicking|pressing|tapping|selecting|)"
        R"((?:(?:a|an|the)\s+)?[\w-]+\s+(?:(?:confirm|accept|reject|refuse|grant|approve|decline|revoke)s?|den(?:y|ies))\s+|)"
        R"((?:(?:a|an|the)\s+)?[\w-]+\s+(?:press|click|tap|select)s?\s+(?:the\s+)?(?:\w+\s+)?button))\b)",
        std::regex::icase);
    static const std::regex errorHandler = detail::longTextRegex(
        std::string(R"(\b(?:error|exception|failure)\s+handling\s+(?:in|to|for)\s+)") + kArticles + "$", std::regex::icase);
    const auto action = actionWords(edit);
    const bool repair = std::regex_search(edit, repairLocation()) &&
                        (matchesAtStart(action, m, repairAction()) || std::regex_search(action, symptomInFile));
    const bool fault = matchesAtStart(condition, m, scenario) && (repair || std::regex_search(action, errorHandler));
    static const std::regex reviewer(R"(\b(?:GAIA|reviewers?|maintainers?)\b)", std::regex::icase);
    if (std::regex_search(condition, reviewer)) return true;
    if (std::regex_match(condition, separateAction) || describesInteraction(condition, rest, fault)) return false;
    if (postponed) return true;
    if (applicationAccessCheck(condition)) return false;

    // A button can be an instruction to wait. A following clause can
    // also make the authorization explicit ("the patch is authorized").
    static const std::regex decision = detail::longTextRegex(
        R"(\b(?:click|press|tap|select)(?:s|ed|ing)?\b|\b(?:is|was)\s+(?:clicked|pressed|tapped|selected)\b)",
        std::regex::icase);
    static const std::regex grantsEdit = detail::longTextRegex(
        R"(,\s*(?:the|our|my|your|this)\s+(?:patch|edit|change|fix)\s+(?:is|becomes|has\s+been)\s+)"
        R"((?:approved|authori[sz]ed|confirmed)\b)", std::regex::icase);
    return requiresEditApproval(condition, fault) || (!fault && std::regex_search(condition, decision)) ||
           matchesAtStart(rest, m, grantsEdit);
}

// "After I approve, edit ..." withholds permission across the comma.
bool awaitsApproval(const std::string& opening, bool inSource) {
    static const std::regex conditional = detail::longTextRegex(
        R"((?:unless|until|only\s+(?:if|when|after|once)|if\s+(?:needed|necessary|required|possible|ready))\b)",
        std::regex::icase);
    std::smatch m;
    if (!matchesAtStart(opening, m, conditional)) return approvalClause(opening, {}, false, inSource);

    // "If needed" leaves an explicit edit to GAIA's judgment. Do not
    // infer permission from a less specific "validate the input in ...".
    static const std::regex optional(R"(if\s+(?:needed|necessary|required|possible)\s*,\s*)", std::regex::icase);
    if (!matchesAtStart(opening, m, optional)) return true;
    const auto command = actionWords(m.suffix().str());
    return !matchesAtStart(command, m, changeRequest()) && !matchesAtStart(command, m, fixRequest());
}

// The condition must describe what breaks or what the code should do.
// A timing instruction to the editor still applies to the whole change.
bool runtimeCondition(const std::string& clause, const std::smatch& marker) {
    const auto action = actionWords(marker.prefix().str());
    const auto condition = marker.suffix().str();
    // A bounded subject and predicate can describe a state or an
    // event. The verb in "the server returns an error" is open ended.
    static const std::regex state = detail::longTextRegex(
        R"(\s+(?:online|offline|(?:[\w'-]+\s+){1,8}[\w'-]+))"
        R"(\s+(?:in|inside|within|under)\s+(?:the\s+)?)", std::regex::icase);
    static const std::regex sequence = detail::longTextRegex(
        R"((?:validate\s+(?:[\w-]+\s+){1,4}before\s+submitting|close\s+(?:[\w-]+\s+){1,4}after\s+reading))"
        R"(\s+(?:in|inside|within|under)\s+(?:the\s+)?)", std::regex::icase);
    static const std::regex gate = detail::longTextRegex(
        R"(\b(?:I|we|you|my|our|your|reviewers?|maintainers?|needed|necessary|required|possible|available|)"
        R"(provided|uploaded|received|ok(?:ay)?|allowed|permitted|testing|reviewing|editing|committing|merging|)"
        R"(go[- ]ahead)\b)",
        std::regex::icase);
    std::smatch m;
    if (std::regex_search(clause, approvalWords()) || std::regex_search(condition, gate) ||
        namesProposedEdit(condition)) return false;
    const auto word = detail::lowerAscii(marker.str());
    if (word == "before" || word == "after" || word == "once") {
        if (std::regex_match(actionWords(clause), sequence)) return true;
        if (!std::regex_search(condition, m, repairLocation())) return false;
        return programAction(action) && programEvent(detail::trim(word + m.prefix().str()));
    }
    return (word == "when" || word == "if") && programAction(action) && std::regex_match(condition, state);
}

bool describesNotice(const std::string& action) {
    // A message, banner or alert with an event in the application names
    // the behavior to implement. A request to show a result can still wait
    // for the build or the reviewer.
    static const std::regex notice = detail::longTextRegex(
        R"((?:show|display|print)\s+(?:an?\s+|the\s+)?(?:(?:error|status|warning)\s+)?)"
        R"((?:banner|message|notification|alert)\s+(?:if|when)\s+(?:(?:a|an|the)\s+)?)"
        R"((?:users?\s+(?:repl(?:y|ies)|responds?)|(?:calls?|sessions?)\s+ends?|builds?\s+fails?)\s+)"
        R"((?:in|inside|within)\s+(?:the\s+)?)", std::regex::icase);
    return std::regex_match(action, notice);
}

// "In a.py" identifies a source location. A following clause can
// still limit the edit, so only the complete form admits a new repair.
enum class SourceLocation { None, Qualified, Complete };

bool grantsChange(const std::string& text, size_t at, const std::string& after, const std::string& clause,
                  const std::string& command = {}, SourceLocation location = SourceLocation::None) {
    const bool inSource = location != SourceLocation::None;
    const bool sourceLocation = location == SourceLocation::Complete;
    static const std::regex condition = detail::longTextRegex(
        R"(\b(?:if|before|unless|until|when(?!\s+\w+ing\b)|whenever|whether|(?:once|after)(?!\s+(?:done|finished|complete)\b)|)"
        R"(how\s+to|(?:tried|trying|about|going|wanted|started)\s+to)\b)",
        std::regex::icase);
    static const std::regex someoneElse = detail::longTextRegex(
        R"(\b(?:I|we'll|we're|they|he|she|let\s+me)\b)", std::regex::icase);
    static const std::regex toGaia = detail::longTextRegex(
        R"(\b(?:you|ok|okay|fine|allowed|I(?:\s+(?:need|want)|(?:'d|\s+would)\s+like)\s+to)\b)", std::regex::icase);
    static const std::regex question(
        R"(\W*(?:did|does|do\s+(?:you|we|I|they)|is|are|was|were|should|why|how|what|who|has|have|would\s+it)\b)",
        std::regex::icase);
    static const std::regex later = detail::longTextRegex(
        R"(\s*,?\s*(?:myself|(?:but\s+)?(?:only\s+)?(?:after|once|when|if|until)\s+(?:I|we|they))\b)",
        std::regex::icase);
    static const std::regex unlessNeeded(
        R"(\s*,?\s*unless\s+(?:you|it|needed|necessary|absolutely|really)\b)", std::regex::icase);

    // Keep the question in "Did you read and save ...?" even after a conjunction.
    const std::string sentence = sentenceBefore(text, at);
    std::smatch m;
    // When the request starts with "Save", the preceding clause is empty.
    // A trailing "only after I review it" still applies to the output file.
    const bool postponed = matchesAtStart(after, m, later);
    if (matchesAtStart(sentence, m, question) ||
        approvalClause(after, command.empty() ? clause : command, postponed, inSource) ||
        awaitsApproval(actionWords(sentence), inSource)) return false;
    // Include the matched action for both a new task and a follow-up.
    // "Stop the" alone loses the cancellation in "stop the refactor of a.py".
    if (forbids(command.empty() ? clause : clause + command, after, sourceLocation)) {
        return matchesAtStart(after, m, unlessNeeded);
    }
    // A short description like "fix it if tests pass in" can be
    // consumed by the verb matcher before the source location is known.
    if ((editPrerequisite(clause) && !(sourceLocation && command.empty() && describesNotice(actionWords(clause)))) ||
        (!command.empty() && (std::regex_search(command, condition) || editPrerequisite(command)))) return false;
    if (std::regex_search(clause, m, condition) && (!sourceLocation || !runtimeCondition(clause, m))) return false;
    return !matchesAtStart(clause, m, question) &&
           (!std::regex_search(clause, someoneElse) || std::regex_search(clause, toGaia));
}

bool grantsChange(const std::string& text, size_t at, const std::string& after) {
    return grantsChange(text, at, after, lastClauseBefore(text, at));
}

// Keep the same distinction between a command and an observation for
// both output declarations and a file named as the location of input.
bool readsFile(const std::string& action) {
    static const std::regex reference = detail::longTextRegex(
        R"((?:read|review|inspect|examine|view|open|show|print|look|list|search|find|check|verify|summarize|)"
        R"(compare|compared|comparing|consult|see|refer|use|load|extract|take|fetch|collect|gather|pull|derive|)"
        R"(parse|analyze|study|scan|keep|leave|preserve|run|execute|explain|test|audit)\b)", std::regex::icase);
    std::smatch m;
    return matchesAtStart(action, m, reference);
}

bool asksForInformation(const std::string& action) {
    static const std::regex observe(
        R"((?:describe|display|discuss|evaluate|tell|give|count|calculate|estimate|notify|alert|illustrate|remind|)"
        R"(report|measure|identify|quote|summarise|determine|confirm|what|where|who|when|why|how|is|are)\b)", std::regex::icase);
    std::smatch m;
    return matchesAtStart(action, m, observe);
}

// A control or a triggering event can specify a program response.
// "Show the warning in a.py" alone still asks to read the file.
// A named source location and an event distinguish a display change
// from a request to show the user or reviewer information about a file.
bool describesDisplay(const std::string& action) {
    static const std::regex response = detail::longTextRegex(
        R"((?:show|display|print)\s+(?:an?\s+(?:start|stop)\s+(?:[\w-]+\s+)?(?:prompt|sign|button)|)"
        R"((?:(?:error|status)\s+code\s+|file\s+(?:count|name|size)\s+|)"
        R"((?!(?:me|us|my|our|you|diff|source|code|files?|changes?|edits?|patch|if|when)\b)[\w-]+\s+){1,5})"
        R"(((?:if|when)\s+(?:starting|stopping|online|offline|(?:[\w'-]+\s+){1,8}[\w'-]+))))"
        R"(\s+(?:in|inside|within)\s+(?:the\s+)?)",
        std::regex::icase);
    std::smatch displayed;
    if (!std::regex_match(action, displayed, response)) return false;
    // A label like "Build" can name a button or field. Check the
    // interaction before treating the label as a project milestone.
    if (!displayed[1].matched) return true;
    const auto event = displayed.str(1);
    static const std::regex interaction = detail::longTextRegex(
        R"((?:if|when)\s+(?:(?:[\w-]+\s+){1,5}field\s+is\s+(?:invalid|empty|missing)|)"
        R"((?:(?:the|a)\s+)?users?\s+(?:press(?:es)?|clicks?|taps?|selects?)\s+(?:[\w-]+\s+){0,3}[\w-]+))",
        std::regex::icase);
    if (describesNotice(action)) return true;
    return !namesProposedEdit(event) && !editPrerequisite(event, action) &&
           (!std::regex_search(event, workSchedule()) || applicationAccessCheck(event) ||
            std::regex_match(event, applicationCheckFailure()) || std::regex_match(event, interaction));
}

// Treat "show the total in a.py when the cart changes" like
// "show the total when the cart changes in a.py". Only move a
// complete trigger. A second instruction must keep its own scope.
void moveDisplayTrigger(std::string& lead, std::string& after, bool complete) {
    static const std::regex trailing = detail::longTextRegex(
        R"(\s+((?:when|if)\s+(?:[\w'-]+\s+){1,8}[\w'-]+)(?=\s*(?:[.!?](?:\s|$)|$)))",
        std::regex::icase);
    std::smatch trigger, location;
    if (!matchesAtStart(after, trigger, trailing) || !std::regex_search(lead, location, repairLocation())) return;
    if (!complete && trigger.suffix().str().find_first_of(".!?") == std::string::npos) return;
    const auto condition = trigger.str(1);
    const auto reordered = location.prefix().str() + condition + " " + location.str();
    if (!describesDisplay(actionWords(reordered))) return;
    const auto length = trigger.length();
    lead = reordered;
    after.erase(0, length);
}

bool describesProgramResponse(const std::string& text, size_t at, const std::string& action, bool sourceLocation) {
    if (sourceLocation && describesDisplay(action)) return true;
    static const std::regex warning(
        R"((?:show|display|print)\s+an?\s+(?:friendly\s+)?(?:warning|message|error)\s+(?:in|inside|within)\s+)",
        std::regex::icase);
    if (!std::regex_match(action, warning)) return false;
    const auto sentence = actionWords(sentenceBefore(text, at));
    const auto comma = sentence.find(',');
    if (comma == std::string::npos || detail::trim(sentence.substr(comma + 1)) != detail::trim(action)) return false;
    const auto condition = detail::trim(sentence.substr(0, comma));
    static const std::regex emptyState(
        R"((?:when|if)\s+(?:the\s+)?(?:[\w-]+\s+){0,3}(?:list|queue|input|field|form|account)\s+is\s+)"
        R"((?:empty|locked|invalid|missing))",
        std::regex::icase);
    return applicationAccessCheck(condition) ||
           (sourceLocation && (std::regex_match(condition, emptyState) ||
                               std::regex_match(condition, applicationCheckFailure())));
}

bool specifiesResponse(const std::string& action) {
    if (describesDisplay(action)) return true;
    // "Tell me" asks for information. A different recipient and an
    // event in a named file describe a notification by the program.
    static const std::regex showError = detail::longTextRegex(
        R"((?:(?:show|print|display|report)\s+(?:(?:a|an|the)\s+)?(?:error|warning|message|count)|use\s+(?:[\w-]+\s+){0,4}[\w-]+|)"
        R"((?:tell|notify|alert|remind)\s+(?!(?:me|us|my|our|you)\b)(?:[\w-]+\s+){0,3}[\w-]+))"
        R"(\s+(?:on|for|when|if)\s+|)"
        R"(report\s+(?:(?!(?:to|me|us|back)\b)[\w-]+\s+){1,4}(?:when|if)\s+(?!(?:the\s+)?input\b))", std::regex::icase);
    std::smatch m;
    return matchesAtStart(action, m, showError);
}

bool inspectsOutput(const std::string& action) {
    static const std::regex verify(R"((?:validate|assert|that|whether|if)\b)", std::regex::icase);
    std::smatch m;
    return readsFile(action) || asksForInformation(action) || matchesAtStart(action, m, verify);
}

const std::regex& outputVerb() {
    static const std::regex produces = detail::longTextRegex(
        R"(\b(?:(save|store|put|place|goes?|belongs?)|(write|create|generate|output|dump)|)"
        R"(export|produce|download|convert|copy|move|rename|append|render)\b)",
        std::regex::icase);
    return produces;
}

const std::regex& outputDeclaration() {
    static const std::regex outputIs = detail::longTextRegex(
        R"(\boutput(?:\s+(?:file|path))?\s*(?::|=|is|should\s+be)\s+)", std::regex::icase);
    return outputIs;
}

// Where the message asks for output: "save the result to data/clean.csv" names data/clean.csv.
std::vector<std::string> outputsNamed(const std::string& text,
                                      const std::vector<std::pair<size_t, size_t>>& bans) {
    static const std::regex into = detail::longTextRegex(
        std::string(R"(\b(?:to|into|(as)|(in))\s+)") + kArticles, std::regex::icase);
    // The encoding in "Save clean.csv in UTF-8" describes the output format.
    static const std::regex encoding(
        R"((?:utf-?(?:8|16|32)(?:be|le)?|ascii|latin-?1|windows-1252)(?=\s|[,;!?]|[.](?:\s|$)|$))",
        std::regex::icase);
    // Only the words right before "to" decide: "according to a.py", but "the matching rows to a.csv".
    static const std::regex refersTo = detail::longTextRegex(
        R"(\b(?:according|conform\w*|adher\w*|identical|similar|equal|equivalent|relative|related|compared|comparable|)"
        R"(correspond\w*|refer\w*|respect|next|close|(?:that|which|it)\s+(?:links?|points?)|linking|pointing|compare\s+(?:it|them|this|that|these|those|the\s+\w+))\s*$)",
        std::regex::icase);
    static const std::regex sameAs = detail::longTextRegex(
        R"(\b(?:same|such|(?:in|with|using|has|have)\s+the\s+same\s+(?:\w+\s+){1,2})\s*$)", std::regex::icase);
    // "Write the rows in a.csv" may name the output; "write code for the checks in a.csv" doesn't.
    static const std::regex aboutWhatIsIn = detail::longTextRegex(
        R"(\b(?:for|of|about|from|that|which|what|how|if|using|with|like|against|to|so|as|and|then|)"
        R"(showing|describing|explaining)\b|\w+ed\s*$)", std::regex::icase);
    static const std::regex fromInput = detail::longTextRegex(
        R"(\b(?:using|from|based\s+on|according\s+to|against|derived\s+from|matching)\s+)"
        R"((?:[\w-]+\s+){0,5}(?:input|output)(?:\s+file)?\s*$)", std::regex::icase);
    const auto& outputIs = outputDeclaration();
    static const std::regex sentenceEnd = detail::longTextRegex(R"([.!?](?:\s|$)|\n)");
    std::vector<std::string> out;
    const auto take = [&](size_t verb, size_t at) {
        std::string rest = text.substr(at, 1024);
        const auto names = objectsNamed(rest);
        const bool permitted = grantsChange(text, verb, rest);
        bool named = false;
        for (const auto& name : names) {
            auto path = pathNamed(name, false);
            if (path.empty()) continue;
            named = true;
            if (permitted) out.push_back(std::move(path));
        }
        // "Save the rows in a.csv to b.csv only after I approve" still names b.csv.
        return named;
    };
    for (std::sregex_iterator i(text.begin(), text.end(), outputVerb()), end; i != end; ++i) {
        const auto verb = static_cast<size_t>(i->position());
        if (insideAny(bans, verb)) continue;
        const auto lead = lastClauseBefore(text, verb);
        if (forbids(lead)) continue;
        // "Check the output in a.py" refers to an existing file. Only
        // parse "output" as a command when it starts the action. A verb
        // such as "save" or an explicit "output is ..." has its own rule.
        if (detail::lowerAscii(i->str()) == "output" && !actionWords(lead).empty()) continue;
        const size_t from = verb + static_cast<size_t>(i->length());
        std::string window = text.substr(from, 160);
        std::smatch m;
        if (std::regex_search(window, m, sentenceEnd)) window.resize(static_cast<size_t>(m.position()));
        const size_t direct = window.find_first_not_of(" \t");
        bool savingFile = false;
        if (direct != std::string::npos && direct > 0 && detail::lowerAscii(i->str()) == "save") {
            std::string rest = window.substr(direct);
            const auto names = objectsNamed(rest);
            savingFile = !names.empty() && !pathNamed(names.front(), false).empty();
        }
        bool found = false;
        bool destination = false;
        std::vector<size_t> inside;
        for (std::sregex_iterator p(window.begin(), window.end(), into); p != end; ++p) {
            const std::string before = window.substr(0, static_cast<size_t>(p->position()));
            const size_t at = from + static_cast<size_t>(p->position());
            // The "in" in "and don't change anything else in data/" belongs to the restriction.
            if (insideAny(bans, at) || forbids(lastClauseBefore(text, at))) continue;
            const size_t name = at + static_cast<size_t>(p->length());
            if ((*p)[2].matched || (*p)[1].matched) {
                const std::string format = text.substr(name, 48);
                std::smatch match;
                if (matchesAtStart(format, match, encoding)) continue;
            }
            // "Save a report based on the input in a.py" only reads a.py.
            if ((*p)[2].matched && std::regex_search(before, fromInput)) continue;
            // "Save b.csv with the rows in a.csv": the second file is a source.
            if (savingFile && (*p)[2].matched && std::regex_search(before, aboutWhatIsIn)) continue;
            if (!(*p)[2].matched && std::regex_search(before, (*p)[1].matched ? sameAs : refersTo)) continue;
            destination = true;
            if ((*p)[2].matched) {
                if ((*i)[1].matched || ((*i)[2].matched && !std::regex_search(before, aboutWhatIsIn))) inside.push_back(name);
            } else {
                found = take(verb, name) || found;
            }
        }
        // "Save the rows in a.csv to b.csv" writes b.csv.
        if (!found) for (const size_t name : inside) take(verb, name);
        // "Save b.csv" names its output directly. In "Save a.csv as b.csv" the first path is an input.
        if (!destination && savingFile) take(verb, from + direct);
    }
    // "The CSV output is a.csv" declares a target, whatever the format.
    // "Verify that the CSV output is a.csv" only asks about the file.
    for (std::sregex_iterator i(text.begin(), text.end(), outputIs), end; i != end; ++i) {
        const auto at = static_cast<size_t>(i->position());
        // In "Verify X and the CSV output is Y", the second clause
        // shares the first verb. A new sentence or command starts over.
        const auto lead = actionWords(lastClauseBefore(text, at));
        static const std::regex ensure(R"((?:ensure|make\s+sure)\b)", std::regex::icase);
        std::smatch m;
        if (inspectsOutput(lead)) continue;
        // A semicolon starts an independent command. A comma can
        // still connect several items governed by "verify".
        auto command = sentenceBefore(text, at);
        const auto separator = command.rfind(';');
        if (separator != std::string::npos) command.erase(0, separator + 1);
        // "Check the rows, output: a.csv" names a destination.
        // "Check that the rows match and the output is a.csv" asks
        // a question. A relative clause in "the rows that failed"
        // modifies the rows, not the output.
        static const std::regex verifies(
            R"((?:check|verify|confirm|validate|assert|inspect|test|determine|tell\s+me|find\s+out)\b)", std::regex::icase);
        static const std::regex question(
            R"((?:[\w-]+(?:\s+(?:me|us))?|find\s+out)\s+(?:whether|if|that)\b)", std::regex::icase);
        static const std::regex separateField(R"(,\s*(?:and\s+)?$)", std::regex::icase);
        const auto first = actionWords(command);
        const bool field = i->str().find_first_of(":=") != std::string::npos && std::regex_search(command, separateField);
        if (!matchesAtStart(lead, m, ensure) &&
            ((!field && matchesAtStart(first, m, verifies)) ||
             (inspectsOutput(first) && matchesAtStart(first, m, question)))) continue;
        take(at, at + static_cast<size_t>(i->length()));
    }
    return out;
}

// Distinguish the source of the data ("using the input in a.py") from
// where handling changes ("raise an error on bad input in a.py").
enum class FileUse { Other, Reference, ReadOnly, InputHandling, InputTests };

FileUse fileUse(const std::string& lead) {
    static const std::regex relation = detail::longTextRegex(
        R"(\b(?:using|based\s+on|according\s+to|referring\s+to|compared\s+(?:with|to)|against|like|with|)"
        R"((?:input|source|reference)(?:\s+file)?)\s+(?:(?:the|this|file|in|from)\s+)*$)", std::regex::icase);
    const auto action = actionWords(lead);
    std::smatch m;
    static const std::regex inputLocation = detail::longTextRegex(
        R"(\binput\s+in\s+(?:the\s+)?$)", std::regex::icase);
    if (!std::regex_search(action, inputLocation)) {
        // A conditional request for information ("notify me when the
        // input is empty") still reads the file. A program response such
        // as "report an error when input is empty" can change its code.
        static const std::regex conditional(R"(\b(?:when|if)\b)", std::regex::icase);
        if (asksForInformation(action) && std::regex_search(action, conditional) && !specifiesResponse(action)) {
            return FileUse::ReadOnly;
        }
        static const std::regex inspectOutput = detail::longTextRegex(
            R"(\boutput(?:\s+(?:file|path))?\s+(?:in|(is|should\s+be))\s+(?:the\s+)?$)", std::regex::icase);
        // Only outputsNamed can grant a declaration. Inferring it again
        // here would lose the verb governing a compound question.
        if (std::regex_search(action, m, inspectOutput) && (m[1].matched || inspectsOutput(action))) {
            return FileUse::ReadOnly;
        }
        // Validating a named file inspects it. "Validate the input
        // in a.py" below can be an instruction to implement validation.
        static const std::regex checkFile(
            R"((?:validate|confirm|assert|determine|tell\s+me)(?:\s+(?:that|whether|if))?\s+(?:the\s+)?(?:file\s+)?$)",
            std::regex::icase);
        if (readsFile(action) || matchesAtStart(action, m, checkFile) || std::regex_search(lead, relation)) {
            return FileUse::Reference;
        }
        return FileUse::Other;
    }

    // "Strip whitespace from the input" changes how input is handled.
    // "Derive the result from the input" uses supplied data.
    static const std::regex supplied = detail::longTextRegex(
        R"(\b(?:(?:using|based\s+on|according\s+to|referring\s+to|consulting|compared\s+(?:with|to)|)"
        R"(match(?:ing)?|(?:shown|described|specified)\s+by|via|like)\s+(?:[\w-]+\s+){0,5}|)"
        R"((?:sample|example|given|supplied|provided|reference|fixture|expected)\s+(?:[\w-]+\s+){0,2}|)"
        R"(tests?(?:\s+cases?)?\s+for\s+(?:(?:this|that|the|your|my|our)\s+)?)input\s+in\s+(?:the\s+)?$)",
        std::regex::icase);
    // A following "from", "against" or "with" generally supplies data.
    // It can also describe the operation itself, as in "strip spaces
    // from input", "guard against bad input" or "a crash with bad input".
    static const std::regex related = detail::longTextRegex(
        R"(\b(?:from|against|with)\s+(?:[\w-]+\s+){0,5}input\s+in\s+(?:the\s+)?$)", std::regex::icase);
    static const std::regex operation = detail::longTextRegex(
        R"((?:(?:strip|remove|trim|delete|discard|drop|filter)\s+(?:[\w-]+\s+){0,5}from|)"
        R"(stop\s+(?:[\w-]+\s+){1,5}from\s+accepting|)"
        R"((?:guard|protect|defend)\s+against|(?:fix|repair|resolve|correct|prevent|handle|avoid)\s+)"
        R"((?:[\w-]+\s+){1,7}(?:with|from)\s+(?!(?:the|this|that|your|my|our|an?|input)\b)[\w-]+))"
        R"(\s+(?:[\w-]+\s+){0,5}input\s+in\s+(?:the\s+)?)", std::regex::icase);
    // "Use a helper to parse the input" chooses an implementation.
    // "Use the input" and "use a tool to read the input" only read it.
    static const std::regex method(R"(use\s+(?:[\w-]+\s+){1,6}to\s+)", std::regex::icase);
    static const std::regex parse(R"(parse\b)", std::regex::icase);
    static const std::regex checkFor = detail::longTextRegex(
        R"(check\s+for\s+(?!(?:the|this|that)\b)(?:(?!(?:in|of|from|with|the)\b)[\w-]+\s+){1,5}input\s+in\s+(?:the\s+)?)",
        std::regex::icase);
    const bool usesMethod = matchesAtStart(action, m, method);
    const auto work = usesMethod ? m.suffix().str() : action;
    const bool inspect = readsFile(work) || asksForInformation(work);
    if ((inspect && !specifiesResponse(work) && !std::regex_match(work, checkFor) &&
         !(usesMethod && matchesAtStart(work, m, parse))) ||
        std::regex_search(action, supplied) ||
        (std::regex_search(work, related) && !std::regex_match(work, operation))) {
        return FileUse::ReadOnly;
    }
    static const std::regex inputKind = detail::longTextRegex(
        R"(\btests?(?:\s+cases?)?\s+for\s+(?:[\w-]+\s+){1,6}input\s+in\s+(?:the\s+)?$)", std::regex::icase);
    return std::regex_search(action, inputKind) ? FileUse::InputTests : FileUse::InputHandling;
}

bool namesAnInput(const std::string& lead) {
    // Only infer an edit when we can check that the named location is code.
    return fileUse(lead) != FileUse::Other;
}

// "Use logging instead of print" chooses an implementation. Remove
// only the comparison when testing this instruction for a prohibition.
std::string implementationClause(std::string clause) {
    static const std::regex comparison = detail::longTextRegex(
        R"(use\s+.+(\s+(?:instead\s+of|rather\s+than)\s+\S+))", std::regex::icase);
    auto action = actionWords(clause);
    std::smatch m;
    if (matchesAtStart(action, m, comparison) && pathsNamedIn(clause).empty()) {
        clause.erase(clause.size() - action.size() + static_cast<size_t>(m.position(1)),
                     static_cast<size_t>(m.length(1)));
        action = actionWords(clause);
    }
    // A runtime delay or a button press can describe the program. Keep
    // conditions on the edit itself, such as "after I approve", intact.
    static const std::regex duration = detail::longTextRegex(
        R"((make\s+(?:(?:the|a|an)\s+[\w-]+|it)\s+stop(?:\s+[\w-]+ing)?)\s+)"
        R"((?:after\s+(?:\d+\s+(?:milliseconds?|seconds?|minutes?|hours?)|it\s+expires)|)"
        R"(when\s+(?:the\s+)?[\w-]+\s+is\s+empty)\s+(in\s+(?:the\s+)?))", std::regex::icase);
    if (std::regex_match(action, m, duration)) return m.str(1) + " " + m.str(2);
    static const std::regex control = detail::longTextRegex(
        R"(((?:fix|prevent|resolve)\s+(?:the\s+)?(?:crash|error|hang|freeze))\s+when\s+(?:the\s+)?user\s+)"
        R"((?:presses|clicks|taps)\s+(?:the\s+)?stop(?:\s+button)?\s+(in\s+(?:the\s+)?))", std::regex::icase);
    if (std::regex_match(action, m, control)) return m.str(1) + " " + m.str(2);
    // The failure in "fix the crash when the input is empty in a.py"
    // is part of the request. A leading condition still gates the edit.
    static const std::regex failureState = detail::longTextRegex(
        R"(^((?:[\w-]+\s+){1,10})when\s+(?:the\s+)?input\s+is\s+)"
        R"((?!(?:not\s+)?(?:ready|available|provided|approved|uploaded|received)\b)(?:not\s+)?)"
        R"(((?:[\w-]+\s+){1,6})(in\s+(?:the\s+)?)$)",
        std::regex::icase);
    if (std::regex_match(action, m, failureState) && (!asksForInformation(action) || specifiesResponse(action))) {
        clause.replace(clause.size() - action.size(), action.size(),
                       m.str(1) + "on " + m.str(2) + "input " + m.str(3));
    }
    return clause;
}

// An output like "save the matching lines" need not be a copy of the
// program. It can still be the destination for processing its input.
enum class FollowingFile { Other, Result, Report, Output };

const std::regex& reportNoun() {
    static const std::regex separateReport(
        R"(\b(?:report|summary|notes?|log|changelog|documentation|docs|explanation|answer|response|diff|patch)\b)", std::regex::icase);
    return separateReport;
}

std::string fileName(const std::string& path) {
    const auto slash = path.find_last_of("/\\");
    return slash == std::string::npos ? path : path.substr(slash + 1);
}

bool namesSourceFile(const std::string& path) {
    static const std::regex sourceFile(kSourceExtension + "$", std::regex::icase);
    return std::regex_search(path, sourceFile);
}

bool namesTestFile(const std::string& path) {
    static const std::regex testFile = detail::longTextRegex(
        R"((?:^|[/\\])(?:tests?|specs?|__tests__)[/\\]|(?:^|[/\\_.-])(?:tests?[_.-]|(?:spec|conftest)[_.]))",
        std::regex::icase);
    return std::regex_search(path, testFile);
}

bool describesEdits(const std::string& suffix) {
    static const std::regex aboutChanges(
        R"(^\s+(?:of|on|about|describing|listing|covering)\s+(?:the\s+|my\s+|your\s+)?(?:changes?|edits?|fixes|what)\b)",
        std::regex::icase);
    return std::regex_search(suffix, aboutChanges);
}

// With a named destination, check what is being written. "Write a summary"
// adds a separate task. "Save the corrected copy of the report" does not.
bool separateReportRequested(const std::string& object, const std::string& input) {
    // "A corrected report" and "the corrected report" both name the
    // transformed input. Look for a separate deliverable, not a revision.
    static const std::regex reportLead(
        R"(\s*(?:(?:a|an|the)\s+)?(?:(?:detailed|(?!(?:of|copy|version|from|[\w-]+ed)\b)[\w-]+)\s+){0,3})",
        std::regex::icase);
    std::smatch report;
    if (!std::regex_search(object, report, reportNoun()) || !std::regex_match(report.prefix().str(), reportLead)) {
        return false;
    }
    // "Save the report" can refer back to report.md or annual-report.md.
    // "Write a report" and "save a summary of the changes" introduce new work.
    static const std::regex definite(R"(^\s*(?:the|this|that|these|those)\s+)", std::regex::icase);
    if (!std::regex_search(object, definite) || describesEdits(report.suffix().str())) return true;
    auto name = detail::lowerAscii(fileName(input));
    std::replace(name.begin(), name.end(), '_', ' ');
    std::smatch title;
    return !std::regex_search(name, title, reportNoun()) ||
           title.str() != detail::lowerAscii(report.str());
}

// Use the destination and its surrounding words. A test or change log is
// separate from a source edit. "Update clean.csv with the result" sends
// the transformation to clean.csv, just like "save the result to clean.csv".
struct FileGroup {
    size_t begin, end, first;
};

bool declaresOutput(const std::string& words) {
    static const std::regex resultGoes(
        R"((?:the\s+)?(?:results?|output)\s+(?:go(?:es)?|belongs?)\s+(?:to|into|in)\s+(?:the\s+)?)",
        std::regex::icase);
    return std::regex_match(words, resultGoes);
}

bool createsFile(const std::string& words) {
    static const std::regex newFile(
        R"((?:create|write|generate)\s+(?:(?:a|the)\s+)?(?:new\s+)?(?:(?:(?:unit\s+)?test\s+)?file\s+)?)",
        std::regex::icase);
    return std::regex_match(words, newFile);
}

// "Write a test for the bug in src/a.py" can describe where the bug is.
// A subject such as "the crash" doesn't identify the destination. Require
// a test filename or directory before accepting "in" as its destination.
bool namedDeliverable(const std::string& words, const std::string& path) {
    static const std::regex task(
        R"((?:write|create|generate)\s+(?:(?!(?:of|for|about)\b)[\w-]+\s+){0,4})"
        R"((?:(tests?)(?:\s+cases?)?\s+for\s+\S.{0,159}|)"
        R"(log\s+of\s+(?:the\s+)?tests?)\s+in\s+(?:the\s+)?)", std::regex::icase);
    static const std::regex logName(R"((?:^|[._-])logs?(?:[._-]|$))", std::regex::icase);
    std::smatch m;
    if (!std::regex_match(words, m, task)) return false;
    if (!m[1].matched) return std::regex_search(fileName(path), logName);
    // A location inside the subject still identifies an input, even
    // when it lives under tests/, e.g. "documented in tests/README.md".
    static const std::regex referenceIn = detail::longTextRegex(
        R"(\b(?:[\w-]+ed|found|written|shown|seen|present|occurs?|appears?|lives?)\s+in\s+(?:the\s+)?$)",
        std::regex::icase);
    return namesTestFile(path) && !std::regex_search(words, referenceIn);
}

// When a fix is followed by another deliverable, move the fix only if
// that deliverable is the changed source itself. Tests, examples and a
// patch are independent of the words used to describe them.
bool savesChangedSource(const std::string& object) {
    static const std::regex sourceResult(
        R"(\s*(?:(?!(?:for|about|of|from|on|what|how|with|using|test|tests)\b)[\w-]+\s+){0,4})"
        R"((?:it|them|results?|output|cop(?:y|ies)|versions?|changes?|edits?|fix(?:es)?|implementation|solution|)"
        R"(source|code|contents?|text|scripts?|modules?|files?|programs?|)"
        R"((?:updated|fixed|corrected|modified|revised)\s+(?:[\w-]+\s+){0,2}tests?(?:\s+(?:files?|suite))?))"
        R"(\s+(?:(?:of|with)\s+.+|(?:to|as|into|in)\s+(?:the\s+)?)?)", std::regex::icase);
    static const std::regex direct(R"(\s*(?:(?:to|into|as|in)\s+(?:the\s+)?)?)", std::regex::icase);
    return std::regex_match(object, direct) || std::regex_match(object, sourceResult);
}

// Look only between the two file mentions. "The output" after running
// tests is their output. After a conversion, "the TypeScript" refers to
// the requested format, whatever language the user chose.
FollowingFile earlierAction(const std::string& previous, const std::string& object) {
    static const std::regex runOutput(
        R"(\s+(?:the\s+)?(?:results?|output)\s+(?:(?:in|to|as|into)\s+(?:the\s+)?)?)", std::regex::icase);
    static const std::regex ranCommand = detail::longTextRegex(
        R"((?:^|[.,;!\n]|\b(?:and|then|but|so)\b)\s*(?:please\s+)?(?:run|execute)\s+)"
        R"((?:(?!(?:and|but|then|so)\b)[\w-]+\s+){0,6}[\w-]+[,.;!\s]+)"
        R"((?:(?:and|then|also)\s+){0,3}$)", std::regex::icase);
    if (std::regex_match(object, runOutput) && std::regex_search(previous, ranCommand)) {
        return FollowingFile::Report;
    }
    static const std::regex formatName(
        R"(\s+(?:the\s+)?([\w+#-]+)\s+(?:in|to|as|into)\s+(?:the\s+)?)", std::regex::icase);
    static const std::regex conversion = detail::longTextRegex(
        R"(\b(?:convert|translate|port|transpile|compile|turn|rewrite|migrate)\s+(?:[\w-]+\s+){0,6})"
        R"((?:to|into|in|as)\s+([\w+#-]+))", std::regex::icase);
    std::smatch name, target;
    if (std::regex_match(object, name, formatName) && std::regex_search(previous, target, conversion) &&
        detail::lowerAscii(name.str(1)) == detail::lowerAscii(target.str(1))) {
        return FollowingFile::Result;
    }
    return FollowingFile::Other;
}

// In "updated tests for the parser", the tests are a second task.
// In "updated parser for the tests", the parser goes in the new file.
// Consider the subject before "for", "of" or the destination.
bool companionRevision(const std::string& rest, const std::string& input, const std::string& path) {
    static const std::regex qualifier(
        R"(\s+(?:to|as|in|into|for|of|on|about|with|from|covering|describing)\s+)", std::regex::icase);
    std::smatch m;
    if (!std::regex_search(rest, m, qualifier)) return false;
    auto words = [](std::string name) {
        std::replace(name.begin(), name.end(), '_', ' ');
        std::replace(name.begin(), name.end(), '-', ' ');
        return detail::lowerAscii(name);
    };
    const auto subject = words(detail::trim(m.prefix().str()));
    auto canonical = [](const std::string& label) -> std::string {
        if (label == "configuration") return "config";
        if (label == "documentation") return "docs";
        return label;
    };
    auto stemOf = [&](const std::string& file) {
        const auto name = fileName(file);
        return canonical(words(name.substr(0, name.rfind('.'))));
    };
    const auto stem = stemOf(input);
    // "The config file" still names config.py. "The requirements file"
    // can be separate from the program that reads it.
    static const std::regex fileLabel(R"(\s+files?$)");
    const auto topic = std::regex_replace(subject, fileLabel, "");
    if (canonical(subject) == stem || canonical(topic) == stem) return false;
    static const std::regex testWork(
        R"(\btests?(?:\s+(?:cases?|fixtures?|files?|suite|results?|output))?$)");
    if (std::regex_search(subject, testWork)) {
        return !namesTestFile(input) && (!namesSourceFile(path) || namesTestFile(path));
    }
    static const std::regex companion(
        R"(\b(?:instructions?|guides?|readme|docs?|documentation|manual|tutorial|examples?|samples?|)"
        R"(change\s*log|release notes?|config(?:uration)?|settings|requirements|dependencies|dependency list|)"
        R"(commands?|steps|expected output|test results?)(?:\s+(?:files?|entry|entries))?$)");
    static const std::regex artifact(
        R"(\b(?:schemas?|translations?|snapshots?|descriptions?|performance numbers|release schedules?|)"
        R"(templates?|captions?|error messages?)(?:\s+files?)?$)");
    // "Save the updated settings to settings.py" names the second task.
    // "Save the updated settings to main_v2.py" can mean a copy instead.
    if (namesSourceFile(path)) {
        if (stemOf(path) == canonical(topic) &&
            (std::regex_search(subject, companion) || std::regex_search(subject, artifact))) {
            return true;
        }
        static const std::regex example(R"(\b(?:examples?|samples?)(?:\s+files?)?$)");
        static const std::regex demo(
            R"((?:^|[/\\_.-])(?:examples?|samples?|demos?)(?:[/\\_.-]|$))", std::regex::icase);
        return std::regex_search(subject, example) && std::regex_search(path, demo) &&
               !std::regex_search(input, demo);
    }
    if (std::regex_search(subject, companion)) return true;
    // A text extension alone says nothing about whether this is an export
    // of the original program or a separate document.
    static const std::regex document(
        R"(\.(?:json|toml|ya?ml|xml|ini|csv|tsv|md|rst|txt|po|pot|snap|html?)$)", std::regex::icase);
    return std::regex_search(subject, artifact) && std::regex_search(path, document);
}

FollowingFile followingFile(const std::string& text, size_t from, const FileGroup& next, const std::string& input,
                            const std::string& path, bool code) {
    static const std::regex update(R"((?:update|overwrite|replace|fill)\s+(?:(?:the|existing|file)\s+){0,3})",
                                   std::regex::icase);
    static const std::regex withResult(
        R"(\s+(?:with|using)\s+(?:the\s+)?(?:[\w-]+\s+){0,2}(?:results?|output|rows?|data|records?)\b)",
        std::regex::icase);
    // A test case or its output is separate work. "Save the corrected
    // test file as b.py" still makes a copy, as does "save test data".
    static const std::regex separateTest(
        R"((?:(create|write|generate)\s+(?:(?:a|an|the|new|unit|regression|integration)\s+){0,4}tests?(?:\s+file)?|)"
        R"((?:save|write|store|export)\s+(?:the\s+)?(?:(?:(?:unit|regression|automated|integration)\s+){0,3})"
        R"((?:tests?(?:\s+run)?|pytest|ctest|gtest|unittest|jest|vitest)\s+(?:results?|output)|)"
        R"((?:results?|output)\s+of\s+(?:[\w-]+\s+){0,4}(?:tests?|pytest|ctest|gtest|unittest|jest|vitest))))"
        R"(\s+(?:(?:in|to|into)\s+)?)", std::regex::icase);
    // The revision describes the source. Its noun can be anything from a
    // function to a whole application. "A test for the fixed parser" is
    // a different instruction because the revision qualifies the subject.
    static const std::regex revisedSubject(
        R"(^\s+(?:(?:a|an|the|this|that|those|these|newly|fully|now)\s+){0,3})"
        R"((?:(updated|modified|revised|edited)|fixed|corrected|patched|repaired|restored|refactored|rewritten|)"
        R"(cleaned|transformed|translated|converted|reformatted)\s+(?!(?:to|into|as|in)\b)(?=\w))", std::regex::icase);
    static const std::regex sameTest(
        R"(\s+(?:the|this|these|those)\s+(?:(?!(?:of|for|on|new|extra|additional)\b)[\w-]+\s+){0,2}tests?(?:\s+(?:files?|suite))?)"
        R"(\s+(?:(?:in|to|into|as)\s+)?)", std::regex::icase);
    static const std::regex recordChanges(
        R"((?:write|save|append|add)\s+(?:the\s+)?changes\s+(?:in|to|into)\s+)", std::regex::icase);
    static const std::regex changeLog(R"((?:^|[\\/])changelog(?:\.\w+)?$)", std::regex::icase);
    const auto tail = actionWords(lastClauseBefore(text, next.begin));
    std::smatch m;
    const auto after = text.substr(next.end, 100);
    // A colon starts a new clause. Inspect the original words too,
    // so "Load a.csv, clean it, output: b.csv" writes only b.csv.
    const auto between = text.substr(from, next.begin - from);
    if (declaresOutput(tail) || (std::regex_search(between, m, outputDeclaration()) && m.suffix().length() == 0) ||
        (std::regex_match(tail, update) && matchesAtStart(after, m, withResult))) {
        return FollowingFile::Result;
    }
    // "Write up the fix" explains a change. "Write the fix to b.py"
    // puts the revised code in b.py.
    static const std::regex writeUp(R"(write\s+up\s+\S)", std::regex::icase);
    if (matchesAtStart(tail, m, writeUp)) return FollowingFile::Report;
    if (!matchesAtStart(tail, m, outputVerb())) return FollowingFile::Other;
    const auto object = m.suffix().str();
    if (std::regex_search(object, m, revisedSubject)) {
        if (code && m[1].matched && companionRevision(m.suffix().str(), input, path)) return FollowingFile::Report;
        // "Updated documentation" can accompany a source edit. "The
        // updated documentation parser" is still the program itself.
        static const std::regex afterReport(R"(\s+(?:to|in|as|into)\s+(?:the\s+)?)", std::regex::icase);
        static const std::regex testTarget = detail::longTextRegex(
            R"(\btests?(?:\s+(?:files?|suite|cases?))?\s+(?:to|in|as|into)\s+(?:the\s+)?$)", std::regex::icase);
        if (code && !namesSourceFile(path) && std::regex_search(object, m, reportNoun()) &&
            (std::regex_match(m.suffix().str(), afterReport) || describesEdits(m.suffix().str()))) {
            return FollowingFile::Report;
        }
        if (code && !namesTestFile(input) && namesTestFile(path) && std::regex_search(object, testTarget)) {
            return FollowingFile::Report;
        }
        return FollowingFile::Result;
    }
    if (code && namesTestFile(input) && std::regex_match(object, sameTest)) return FollowingFile::Result;
    // A new test is independent of any edit. Test results can themselves
    // be the data being transformed, as in "save the results to clean.csv".
    const bool newTestOrRun = std::regex_match(tail, m, separateTest) && (m[1].matched || code);
    if (separateReportRequested(object, input) || newTestOrRun ||
        (std::regex_match(tail, recordChanges) && std::regex_search(path, changeLog))) {
        return FollowingFile::Report;
    }
    if (code) {
        // lastClauseBefore appends one space to the original words.
        const size_t span = next.begin - from;
        if (tail.size() <= span) {
            const auto before = text.substr(from, span + 1 - tail.size());
            const auto source = earlierAction(before, object);
            if (source != FollowingFile::Other) return source;
        }
        if (createsFile(tail)) return FollowingFile::Other;
        if (!savesChangedSource(object)) return FollowingFile::Output;
    }
    return FollowingFile::Result;
}

struct FileMention {
    bool several;
    bool subject;
    bool code;
    bool proposed;
    bool pluralProposal;
    FollowingFile following;
    std::vector<std::string>::const_iterator first, last;
};

// "Keep the rest of the file unchanged" protects only the part outside the proposed edit.
bool namesProposal(std::string object, const FileMention& file) {
    static const std::regex reference = detail::longTextRegex(
        R"((?:(?:any\s+of\s+)?(?:it|them|both)|anything|everything|disk|this|that|these|those|)"
        R"((?:even\s+)?(?:a\s+single|one|any)\s+(?:line|byte|character)|)"
        R"((?:(?:this|that|these|those)\s+(?:[\w-]+\s+){0,3}|)"
        R"((?:(?:an?|the|my|our|your|both|each|either|any|all|of|existing|current|actual|same|original|source|)"
        R"(proposed|suggested|drafted)\s+){0,5}))"
        R"((?:originals?|files?|source|code|modules?|scripts?|documents?|patch(?:es)?|diffs?|fix(?:es)?|)"
        R"(edits?|changes?|revisions?|modifications?|proposals?|previews?))(?:\s+(?:itself|themselves))?)");
    static const std::regex other(R"(\b(?:other|else|unrelated|another|different|rest\s+of)\b)");
    object = detail::lowerAscii(detail::trim(object));
    if (std::regex_search(object, other)) return false;
    static const std::regex extent(
        R"(^(?:(?:any|all|the|each|even|a|single|one)\s+){0,3}(?:parts?|contents?|lines?|bytes?|characters?)\s+of\s+)");
    object = std::regex_replace(object, extent, "");
    if (std::regex_match(object, reference)) return true;

    // A descriptive label can still identify a file such as config.py.
    static const std::regex labelPrefix(R"(^(?:(?:the|my|our|any|all|original)\s+){1,3})");
    static const std::regex fileLabel(R"(\s+(?:files?|scripts?|modules?|source|code)$)");
    const auto topic = std::regex_replace(std::regex_replace(object, labelPrefix, ""), fileLabel, "");
    return std::any_of(file.first, file.last, [&](const std::string& path) {
        if ((topic == "test" || topic == "tests") && namesTestFile(path)) return true;
        const auto name = detail::lowerAscii(fileName(path));
        const auto dot = name.rfind('.');
        const auto stem = name.substr(0, dot);
        if (topic == name || topic == stem || (topic == "configuration" && stem == "config")) return true;
        if (dot == std::string::npos) return false;
        const auto ext = name.substr(dot + 1);
        return topic == ext || (topic == "python" && ext == "py") || (topic == "rust" && ext == "rs") ||
               (topic == "javascript" && (ext == "js" || ext == "jsx")) ||
               (topic == "typescript" && (ext == "ts" || ext == "tsx")) ||
               (topic == "c++" && ext == "cpp") || (topic == "ruby" && ext == "rb") || (topic == "shell" && ext == "sh");
    });
}

bool coversProposal(const std::string& path, const FileMention& file) {
    const auto normalized = [](std::string name) {
        std::replace(name.begin(), name.end(), '\\', '/');
        return std::filesystem::u8path(detail::lowerAscii(name)).lexically_normal().generic_u8string();
    };
    const auto banned = normalized(path);
    if (banned.empty()) return true;
    const auto folder = banned.back() == '/' ? banned : banned + "/";
    return std::any_of(file.first, file.last, [&](const std::string& subject) {
        const auto name = normalized(subject);
        return name == banned || fileName(name) == banned || name.compare(0, folder.size(), folder) == 0;
    });
}

const std::regex& applyProposal() {
    // A follow-up such as "include a summary" still describes the draft.
    // Match a complete application request so "apply it in memory only"
    // cannot turn into permission to change the source file.
    static const std::regex action = detail::longTextRegex(
        R"((?:(?:apply|implement|make|commit)\s+(?:it|them|both|(?:the|this|these|both|your)\s+)"
        R"((?:(?:proposed|suggested|drafted)\s+)?(?:patch(?:es)?|diffs?|fix(?:es)?|edits?|changes?|revisions?))|)"
        R"((?:edit|update|modify|change|fix)\s+(?:it|them|both|the\s+files?)|fix\s+the\s+(?:bug|issue)|)"
        R"(save\s+(?:it|them)\s+(?:in[- ]place|to\s+the\s+files?)|open\s+a\s+(?:PR|pull\s+request)))"
        R"((?:\s+(?:in[- ]place|on\s+disk|to\s+(?:the|this)\s+(?:source\s+)?(?:files?|code)|)"
        R"(using\s+git\s+apply|with\s+tests|for\s+me))?)"
        R"((?:\s+(?:now|immediately|directly|right\s+away))?\s*)", std::regex::icase);
    return action;
}

// Match the entire step. "Commit or apply" still includes the edit.
bool separateProposalStep(const std::string& step) {
    static const std::regex otherFile = detail::longTextRegex(
        R"((?:edit(?:ing)?|chang(?:e|ing)|modify(?:ing)?|touch(?:ing)?|delet(?:e|ing))\s+)"
        R"((?:another|(?:(?:any|the)\s+)?other)\s+files?)", std::regex::icase);
    static const std::regex laterStep = detail::longTextRegex(
        R"((?:commit(?:ting)?|push(?:ing)?|publish(?:ing)?|deploy(?:ing)?|merg(?:e|ing)|)"
        R"(mak(?:e|ing)\s+a\s+commit|install(?:ing)?\s+(?:anything|dependencies|packages?)|)"
        R"((?:open(?:ing)?|creat(?:e|ing)|submit(?:ting)?)\s+(?:(?:a|the|this)\s+)?(?:PR|pull\s+request)|)"
        R"((?:run(?:ning)?\s+)?(?:(?:the|any)\s+)?tests?))"
        R"((?:\s+(?:it|them|(?:the|this|these|your|any)\s+(?:patch|fix|changes?|PR|pull\s+request)))?)"
        R"((?:\s+(?:to|into)\s+(?:[\w/-]+|(?:the\s+)?[\w/-]+\s+branch))?)", std::regex::icase);
    return std::regex_match(step, otherFile) || std::regex_match(step, laterStep);
}

// An approval request can target a later step. Inspect the action after
// "before" separately from the object being reviewed (often the patch).
bool separateApprovalStep(const std::string& action) {
    static const std::regex before = detail::longTextRegex(
        R"(^(?:(?:I|we|you)\s+(?:(?:should|must|need\s+to)\s+)?)?)"
        R"((?:(?:ask(?:\s+(?:me|us))?|wait|stop|check\s+with\s+(?:me|us)|confirm\s+with\s+(?:me|us))|)"
        R"((?:wait|ask(?:\s+(?:me|us))?)\s+for\s+(?:(?:my|our)\s+)?(?:approval|confirmation|permission)|)"
        R"((?:show(?:\s+(?:me|us))?|see|inspect|review|approve|preview)\s+)"
        R"((?:(?:the|this|these|your|proposed)\s+){0,2}(?:it|them|patch|diff|changes?|edits?|fix)))"
        R"(\s+before\s+(?:(?:you|we)\s+)?(.+)$)", std::regex::icase);
    std::smatch m;
    return std::regex_match(action, m, before) && separateProposalStep(m.str(1));
}

// A request for access by the running program describes its behavior.
// Keep the hold on unknown subjects or personal approval ("my permission").
bool describesAccess(const std::string& action) {
    static const std::regex runtime = detail::longTextRegex(
        R"((?:the|this|that|our)\s+(?:(?:new|sync|desktop|mobile|web|login)\s+){0,2})"
        R"((?:app|application|dialog|prompt|button|form|endpoint|server|client|service|API|function|script|upload)\s+)"
        R"((?:(?:should|must)\s+)?(?:asks?\s+(?:(?:me|us)\s+)?for\s+(?:permission|confirmation|approval)|)"
        R"((?:needs?|requires?)\s+(?:(?:(?:admin|read|write|access|elevated)\s+)?permissions?(?:\s+checks?)?|)"
        R"(confirmation|approval\s+on\s+(?:every\s+)?(?:launch|startup))))"
        R"((?:\s+(?:on\s+(?:every\s+)?(?:launch|startup)|to\s+read\s+files?))?)", std::regex::icase);
    return std::regex_match(action, runtime);
}

// A complete instruction about committing or editing elsewhere does not forbid the proposed edit.
std::string proposalEditClause(std::string clause, const FileMention& file) {
    static const std::regex waived = detail::longTextRegex(
        R"((?:(?:you\s+)?(?:don'?t|do\s+not)(?:\s+need\s+to)?|no\s+need\s+to)\s+)"
        R"((?:ask(?:\s+(?:me|us))?|(?:wait\s+for|ask(?:\s+(?:me|us))?\s+for|seek|request|require|need)\s+)"
        R"((?:(?:my|our|prior|explicit|further)\s+){0,2})"
        R"((?:approval|permission|confirmation|authorization|consent|sign[- ]off|go[- ]ahead))(?:\s+first)?)",
        std::regex::icase);
    static const std::regex noCommit = detail::longTextRegex(
        R"((?:(?:you\s+)?(?:don'?t|do\s+not|never)\s+(?:(?:make|create)\s+a\s+)?(?:git\s+)?)"
        R"((?:commit|push)(?:\s+or\s+(?:commit|push))?(?:\s+(?:it|them|anything|)"
        R"((?:the|this|these|your|any)\s+(?:patch|fix|changes?)))?)"
        R"((?:\s+to\s+(?:git|main|master|(?:the\s+)?[\w/-]+\s+branch))?(?:\s+(?:yet|until\s+(?:I|we)\s+(?:approve|confirm|say\s+so)))?)"
        R"(|no\s+(?:git\s+)?(?:commits?|push(?:es)?)))", std::regex::icase);
    static const std::regex clarification = detail::longTextRegex(
        R"(ask\s+(?:me|us)\s+(?:if\s+(?:(?:anything|something)\s+is\s+(?:unclear|ambiguous)|)"
        R"(you\s+have\s+(?:any\s+)?questions?|you\s+get\s+stuck|(?:the\s+)?tests?\s+fails?)|)"
        R"(what\s+to\s+do\s+next|which\s+tests\s+to\s+run)|)"
        R"((?:tell\s+(?:me|us)|let\s+(?:me|us)\s+know)\s+when\s+(?:you(?:'re|\s+are)\s+)?(?:done|finished))",
        std::regex::icase);
    static const std::regex returnsUnchanged = detail::longTextRegex(
        R"((?:it|(?:the|this)\s+[\w-]+)\s+(?:returns?|exits?|finishes)\s+with\s+no\s+changes)", std::regex::icase);
    static const std::regex elsewhere = detail::longTextRegex(
        R"((?:no|without\s+making|(?:don'?t|do\s+not|never)\s+make)\s+(?:(?:any|file|code|source)\s+){0,3})"
        R"((?:edits?|changes?|modifications?)\s+(?:anywhere\s+else|elsewhere|(?:outside(?:\s+of)?|beyond)\s+(.+)))",
        std::regex::icase);
    static const std::regex limitRewrite(
        R"((?:don'?t|do\s+not|never)\s+rewrite\s+(?:everything|the\s+(?:whole|entire)\s+file))", std::regex::icase);
    static const std::regex without = detail::longTextRegex(
        R"((?:^|\s+)without\s+(?:asking|(?:committing|pushing)(?:\s+or\s+pushing)?(?:\s+(?:it|them|anything))?))"
        R"((?=\s*(?:$|[,;:]|\b(?:and|then|but|so)\b)))",
        std::regex::icase);
    static const std::regex finish = detail::longTextRegex(
        R"((?:\s*,\s*|\s+)(?:then|and(?:\s+then)?)\s+(?:please\s+)?)"
        R"((?:stop(?:\s+(?:here|there))?|wait\s+for\s+(?:my|our)\s+feedback)\s*$)",
        std::regex::icase);
    clause = std::regex_replace(clause, without, "");
    std::smatch m;
    if (std::regex_search(clause, m, finish)) {
        auto prefix = m.prefix().str();
        const auto before = joinedClauses(prefix);
        // Intermediate steps like "run the tests" can separate the edit
        // from a final stop. Keep all intervening conditions for inspection.
        if (std::any_of(before.begin(), before.end(), [](const std::string& step) {
                return std::regex_match(actionWords(step), applyProposal());
            })) {
            clause = std::move(prefix);
        }
    }

    // A contrast or a new step ends an approval list. Split before
    // joinedClauses discards the difference between "and" and "but".
    // "Then applying it" continues "before committing", whereas
    // "then apply it" starts a new instruction.
    // "Don't commit, just apply it" also starts a new instruction.
    static const std::regex boundary = detail::longTextRegex(
        R"(\b(?:but|then(?!\s+(?:\w+ly\s+)?\w+ing\b))\b|;|)"
        R"(,\s+(?=just\s+(?:apply|implement|make|edit|update|modify|change|fix)\b))", std::regex::icase);
    // A separate request for a report doesn't extend the wait to the
    // edit. Leave the request in the text so any conditions still apply.
    static const std::regex followUp = detail::longTextRegex(
        R"(^(?:please$|(?:show|tell|summarize|describe|explain|report|list|give)\s+|)"
        R"((?:add|write|include)\s+(?:(?:a|the|some)\s+)?tests?\b))", std::regex::icase);
    std::vector<std::string> groups;
    bool changed = false;
    for (std::sregex_token_iterator group(clause.begin(), clause.end(), boundary, -1), end; group != end; ++group) {
        auto parts = joinedClauses(group->str());
        bool laterStepsOnly = true;
        for (auto it = parts.rbegin(); it != parts.rend(); ++it) {
            const auto action = detail::trim(actionWords(*it));
            if (std::regex_match(action, waived) ||
                (laterStepsOnly && (std::regex_match(action, noCommit) || separateApprovalStep(action))) ||
                std::regex_match(action, clarification) || std::regex_match(action, returnsUnchanged) ||
                describesAccess(action) || std::regex_match(action, limitRewrite) ||
                (std::regex_match(action, m, elsewhere) && (!m[1].matched || namesProposal(m.str(1), file)))) {
                it->clear();
                changed = true;
            } else if (laterStepsOnly && !action.empty() && !std::regex_search(action, followUp)) {
                // "Before committing and applying it" includes the edit.
                // A later unknown verb might also change the proposed file.
                laterStepsOnly = separateProposalStep(action);
            }
        }
        groups.push_back(detail::join(parts, ", "));
    }
    return changed ? detail::join(groups, ", ") : clause;
}

// A copy redirects "apply it". An explicit wait also protects the original when named again.
bool holdsProposedEdit(const std::string& sentence, const FileMention& file, bool& redirected) {
    static const std::regex separateTarget = detail::longTextRegex(
        R"(\b(?:(?:copy|duplicate|clone)\s+(?:it|them|the\s+original)|in[- ]memory|)"
        R"((?:^(?:(?:a|the|another|this|that|my|your)\s+)?|)"
        R"((?:to|on|in|into|from|for|with|against|make|create|take|keep|use|prepare|test|try|edit|modify|update|write|save))"
        R"(\s+(?:[\w-]+\s+){0,3}))"
        R"((?:cop(?:y|ies)|duplicates?|clones?|sandbox(?:es)?|replicas?|scratch(?:pads?|\s+files?))|)"
        R"((?:(?:use|work\s+with)\s+|)"
        R"((?:^|(?:apply|try|test|run|work|use|implement)\s+(?:[\w-]+\s+){0,4})(?:to|on|in|against)\s+))"
        R"((?:[\w-]+\s+){0,3}(?:examples?|samples?|fixtures?))\b)", std::regex::icase);
    static const std::regex copyOf = detail::longTextRegex(
        R"(^(?:use|make|take|create|keep|prepare)\s+(?:[\w-]+\s+){0,3})"
        R"((?:cop(?:y|ies)|duplicates?|clones?)\s+of\s+(.+)$)", std::regex::icase);
    static const std::regex preview = detail::longTextRegex(
        R"(\bonly\s+(?:(?:want|need)\s+)?(?:to\s+see\s+)?(?:a\s+)?(?:preview|dry[- ]run)\b|)"
        R"(\b(?:preview|dry[- ]run)\s+only\b)", std::regex::icase);
    // Use the original clause to identify the reviewer. actionWords turns both
    // "I want to review" and "I want you to review" into "review".
    static const std::regex userReview = detail::longTextRegex(
        R"(\b(?:(?:I|we)\s+(?:(?:want|need)\s+to|should|must)|I'd\s+like\s+to|(?:let|allow|send|give)\s+(?:me|us))\b)",
        std::regex::icase);
    static const std::regex present(R"(^(?:show|preview)\b)", std::regex::icase);
    static const std::regex reviewFirst = detail::longTextRegex(
        R"(^(?:(?:(?:let|allow)\s+(?:me|us)\s+(?:to\s+)?|(?:I|we)\s+(?:should|must)\s+)?)"
        R"((?:see|review|inspect|approve|preview)|)"
        R"(show(?:\s+(?:me|us))?|(?:send|give)\s+(?:me|us))\s+((?:[\w-]+\s+){1,8}))"
        R"((?:first|before\s+(?:(?:you|we)\s+)?)"
        R"((?:(?:start|begin)\s+(?:to\s+)?)?(.+))$)",
        std::regex::icase);
    // In "before the report is saved", the passive subject can be
    // unrelated to the patch the user wants to see.
    static const std::regex passiveEdit = detail::longTextRegex(
        R"((?:(?:(?:it|they)\s+|((?:[\w-]+\s+){1,8}))(?:is|are|gets?|(?:can|will)\s+be)|it's|they're)\s+)"
        R"((?:applied|implemented|committed|edited|modified|changed|updated|saved|written|overwritten)\b)",
        std::regex::icase);
    static const std::regex pause = detail::longTextRegex(
        R"(^(?:no|don'?t|do\s+not|never|not\s+(?:now|yet)|read[- ]only)$|)"
        R"(^(?:(?:make\s+sure|ensure)\s+(?:that\s+)?)?)"
        R"((?:(?:you|we)\s+(?:(?:must|should|need\s+to|have\s+to)\s+)?|(?:let's|let\s+us)\s+)?)"
        R"((?:(?:first|\w+ly)\s+)?)"
        R"((?:wait|pause|hold\s+(?:on|off)|ask(?=\s+(?:before|first)\b)|stop(?=\s*(?:$|)"
        R"((?:here|there|now|before|until|for|after|immediately|work|working|editing|applying)\b)))\b|)"
        R"(\b(?:(?:ask|(?:check|confirm)\s+with)\s+(?:me|us)|)"
        R"((?:get|obtain|request|seek|await|requires?|needs?|secure|ask\s+for)\s+(?:[\w-]+\s+){0,3})"
        R"((?:approval|permission|confirmation|authorization|consent|sign[- ]off|go[- ]ahead)|)"
        R"((?:approval|permission|confirmation|consent)\s+(?:is\s+)?(?:first|required|pending))\b)",
        std::regex::icase);
    static const std::regex preserve = detail::longTextRegex(
        R"(^(?:(?:leave|protect|preserve|keep)\s+)?((?:[\w-]+\s+){1,9}?))"
        R"((?:(?:must|should|is|are|be|left|remain|stay|completely|exactly)\s+){0,4})"
        R"((?:alone|unchanged|untouched|intact|preserved|read[- ]only|as[- ](?:is|it\s+is|they\s+are)|)"
        R"((?:not|never|cannot|can't|mustn't|shouldn't)\s+(?:be\s+)?)"
        R"((?:applied|edited|changed|modified|touched|updated|overwritten))\b|)"
        R"(^(?:leave|keep)\s+((?:the\s+)?originals?(?:\s+files?)?)\s*$|)"
        R"(^(?:protect|preserve)\s+(.+)$)", std::regex::icase);
    static const std::regex noEdits = detail::longTextRegex(
        R"(\b(?:no|without|(mak(?:e|ing)))\s+(?:(?:any|the|these|file|code|source|proposed|suggested)\s+){0,3})"
        R"((?:edits?|editing|changes?|modifications?|writes?|writing)\b(?:\s+(?:to|in)\s+(.+))?)",
        std::regex::icase);
    static const std::regex edit = detail::longTextRegex(
        R"(\b(?:apply(?:ing)?|implement(?:ing)?|commit(?:ting)?|edit(?:ing)?|touch(?:ing)?|)"
        R"(chang(?:e|ing)|modify(?:ing)?|alter(?:ing)?|updat(?:e|ing)|)"
        R"(sav(?:e|ing)|(?:re|over)?writ(?:e|ing)(?:\s+to)?|do(?:ing)?)\b)", std::regex::icase);
    static const std::regex proceed(R"(\b(?:proceed|go\s+ahead)\b)", std::regex::icase);
    static const std::regex unwanted = detail::longTextRegex(
        R"(\bwant\s+((?:[\w-]+\s+){1,8}?)(?:to\s+be\s+)?(?:edited|changed|modified|touched|updated|applied)\b)",
        std::regex::icase);
    static const std::regex endObject = detail::longTextRegex(
        R"((?:^|\s+)(?:yet|now|directly|immediately|at|for|in|into|to|on|under|until|before|unless|with|without|)"
        R"(or|please|first|only|instead|rather\s+than)\b)",
        std::regex::icase);
    const auto object = [&](const std::string& text) {
        static const std::regex pronoun(R"(^(?:it|them|both)\b)", std::regex::icase);
        if (std::regex_search(text, pronoun)) return true;
        std::smatch end;
        if (!std::regex_search(text, end, endObject)) return namesProposal(text, file);
        // A named restriction inside this span has already been checked against the proposal.
        if (!pathsNamedIn(end.suffix().str()).empty()) return false;
        return end.position() == 0 || namesProposal(end.prefix().str(), file);
    };
    for (const auto& part : joinedClauses(sentence)) {
        const auto action = detail::trim(actionWords(part));
        if (std::regex_search(part, preview) || std::regex_search(action, pause) ||
            awaitsApproval(action, false)) return true;
        std::smatch m;
        if (matchesAtStart(action, m, applyProposal()) && m.suffix().matched &&
            awaitsApproval(m.suffix().str(), false)) return true;
        if (std::regex_match(action, m, reviewFirst) &&
            (std::regex_search(part, userReview) || std::regex_search(action, present)) &&
            namesProposal(m.str(1), file)) {
            if (!m[2].matched) return true;
            const auto next = m.str(2);
            if (matchesAtStart(next, m, edit) || matchesAtStart(next, m, proceed) ||
                matchesAtStart(next, m, noEdits)) return true;
            if (matchesAtStart(next, m, passiveEdit) && (!m[1].matched || namesProposal(m.str(1), file))) return true;
        }
        if (std::regex_search(action, m, preserve)) {
            for (size_t i = 1; i < m.size(); ++i) {
                if (m[i].matched && namesProposal(m.str(i), file)) return true;
            }
        }
        if (std::regex_search(action, separateTarget) &&
            (!std::regex_search(action, m, copyOf) || object(m.str(1)))) redirected = true;
        const bool denied = forbids(action) && !describes(action);
        if (std::regex_search(action, m, noEdits) && (!m[1].matched || denied) &&
            (!m[2].matched || object(m.str(2)))) return true;
        if (!denied) continue;
        if (std::regex_search(action, proceed) ||
            (std::regex_search(action, m, unwanted) && namesProposal(m.str(1), file))) return true;
        for (std::sregex_iterator it(action.begin(), action.end(), edit), end; it != end; ++it) {
            const auto rest = detail::trim(it->suffix().str());
            if (rest.empty() || object(rest)) return true;
        }
    }
    return false;
}

enum class FollowupEdit { None, Requested, Redirected, Held };

// Only complete instructions before the next named path can act on
// this file. In "Read a.py and add comments to b.py", the last clause
// belongs to b.py. In "Read a.py and fix the bug", the edit is for a.py.
FollowupEdit followupEdit(const std::string& text, size_t from, size_t to, const FileMention& file) {
    static const std::regex separator = detail::longTextRegex(
        R"((?:,|\b(?:and|then|but|so)\b)\s*)", std::regex::icase);
    static const std::regex sentenceEnd = detail::longTextRegex(R"([.;!?](?=\s|$)|\n)", std::regex::icase);
    static const std::regex needsWork(R"(\s+(?:needs?|requires?)\s+\S)", std::regex::icase);
    static const std::regex modal(
        R"(\s+(?:should|must|(?:has|have|needs?)\s+to)\s+)", std::regex::icase);
    static const std::regex preserve = detail::longTextRegex(
        R"(\b(?:remain|stay|unchanged|untouched|intact|preserved|read[- ]only|left\s+alone|as\s+is|no|nothing)\b)",
        std::regex::icase);
    static const std::regex directQuestion(R"(\s*(?:can|could|would|will)\s+you\b)", std::regex::icase);
    static const std::regex pronoun(R"([a-z][a-z-]*\s+(?:it|them|both|each)\b)", std::regex::icase);
    // "Fix the typos" edits the document even when a separate summary
    // follows. "Group the rows and write a summary" only reads the table.
    static const std::regex refersToFile(
        R"(\bit\b|\bin[- ]place\b|^(?:fix|correct|repair|revise|edit|rewrite|proofread|shorten|expand|)"
        R"(rephrase|polish|reword|clarify|simplify|improve)\b|)"
        R"(^(?:add|remove|update|replace|insert|delete)\s+(?:[\w-]+\s+){0,3})"
        R"((?:sections?|chapters?|paragraphs?|instructions?|headings?|titles?|examples?|intro(?:duction)?|wording|text)\b)",
        std::regex::icase);
    static const std::regex singular(
        R"((?:^|\s)(?:it|its|one|the\s+(?:first|last|second|other))\b)", std::regex::icase);
    static const std::regex plural(R"(\b(?:them|both)\b)", std::regex::icase);
    static const std::regex instruction(R"([a-z][a-z-]*\s+\S)", std::regex::icase);
    static const std::regex observation = detail::longTextRegex(
        R"((?:there|here|one|a|an|for|with|in|by|from|as|of|about|to|you|thank|thanks|tell|describe|say|report|suggest|)"
        R"(propose|recommend|outline|identify|give|ask|flag|note|answer|discuss|plan|wait|let|save|export|copy|generate|)"
        R"(return|provide|send|calculate|count|confirm|validate|summarise)\b)", std::regex::icase);
    static const std::regex use(
        R"(use\s+(?!(?:it|its|them|their|this|that|the\s+(?:file|code|module))\b)\S)", std::regex::icase);
    static const std::regex explicitEdit(R"(\bin[- ]place\b)", std::regex::icase);
    const auto span = text.substr(from, std::min<size_t>(to - from, 400));
    bool redirected = false;
    auto intent = [&](size_t first, size_t last) {
        std::string clause = span.substr(first, last - first);
        std::smatch m;
        if (file.proposed) {
            // Read the full sentence before dropping introductory words
            // such as "with tests" or "without touching the original".
            clause = proposalEditClause(std::move(clause), file);
            if (holdsProposedEdit(clause, file, redirected)) return FollowupEdit::Held;
            if (redirected) return FollowupEdit::Redirected;
        }
        if (last < span.size() && span[last] == '?') {
            const auto sentence = sentenceBefore(text, from + last);
            if (!matchesAtStart(sentence, m, directQuestion)) return FollowupEdit::None;
        }
        if (first == 0) {
            // "a.py should use pathlib" starts at the file. In "read a.py
            // for errors and fix them", skip to the next instruction.
            if (file.subject && matchesAtStart(clause, m, modal)) {
                clause = m.suffix().str();
            } else if (!(file.subject && matchesAtStart(clause, m, needsWork))) {
                if (!std::regex_search(clause, m, separator)) return FollowupEdit::None;
                clause = m.suffix().str();
            }
        }
        if (file.following == FollowingFile::Result && !std::regex_search(clause, explicitEdit)) {
            return FollowupEdit::None;
        }
        clause = implementationClause(clause);
        if (forbids(clause) || std::regex_search(clause, preserve) ||
            !grantsChange(text, from + last, text.substr(from + last, 100), clause)) return FollowupEdit::None;

        const bool complete = last < span.size() || from + last == text.size();
        const auto parts = joinedClauses(clause);
        bool hasAction = false;
        for (size_t i = 0; i < parts.size(); ++i) {
            if (!complete && i + 1 == parts.size()) break;
            const auto action = actionWords(parts[i]);
            // "Then fix the bug" and "and then fix the bug" start with
            // empty parts. The first real instruction is still "fix".
            if (action.empty()) continue;
            if (file.proposed) {
                if (!std::regex_match(action, applyProposal())) continue;
                if (file.several && std::regex_search(action, singular)) continue;
                // "Edit them" can refer to multiple files or proposed changes,
                // but cannot authorize a single patch for one file.
                if (!file.several && !file.pluralProposal && std::regex_search(action, plural)) continue;
                return FollowupEdit::Requested;
            }
            // Keep noun lists ("report bugs and missing tests") together.
            // A pronoun can introduce a new request ("check and fix it").
            if (hasAction && !matchesAtStart(action, m, pronoun)) continue;
            hasAction = true;
            if (!matchesAtStart(action, m, instruction) || matchesAtStart(action, m, observation) ||
                describes(parts[i])) continue;
            if (namesAnInput(parts[i]) && !(file.code && matchesAtStart(action, m, use))) continue;
            // A standalone summary describes the file. Any adjectives
            // before the report noun ("a concise summary") are fine.
            if (matchesAtStart(action, m, outputVerb()) && (!file.code || std::regex_search(action, reportNoun()))) {
                continue;
            }
            if (file.following == FollowingFile::Report && !file.code && !std::regex_search(action, refersToFile)) continue;
            if (!file.several || !std::regex_search(action, singular)) return FollowupEdit::Requested;
        }
        return FollowupEdit::None;
    };
    size_t begin = 0;
    for (std::sregex_iterator i(span.begin(), span.end(), sentenceEnd), end; i != end; ++i) {
        const auto at = static_cast<size_t>(i->position());
        const auto result = intent(begin, at);
        // After a redirect, still check for an instruction to wait.
        if (result == FollowupEdit::Requested || result == FollowupEdit::Held) return result;
        begin = at + static_cast<size_t>(i->length());
    }
    return intent(begin, span.size());
}

const std::regex& proposalLead() {
    static const std::regex proposal = detail::longTextRegex(
        R"(\b(?:draft|propose|suggest|outline|prepare|recommend)\s+(?:[\w-]+\s+){0,4})"
        R"((patch(?:es)?|diffs?|fix(?:es)?|edits?|changes?|revisions?)\s+(?:for|to|of|in)\s+)"
        R"((?:(?:the|this|file)\s+){0,2})", std::regex::icase);
    return proposal;
}

// Group files before deciding their role. A list inherits one action, so
// "read a.py and b.py" and "add logging to a.py and b.py" stay consistent.
struct OtherFiles {
    std::vector<std::string> mentioned;
    std::vector<std::string> writable;
    std::vector<std::string> held;
};

OtherFiles relativeTargets(std::string text, const std::vector<std::pair<size_t, size_t>>& bans) {
    // Only the feature name loses its slash. A literal path named
    // start/stop must remain available in a file restriction.
    static const std::regex controlPair = detail::longTextRegex(
        R"(\bimplement\s+start(/)stop\s+(?:in|inside|within)\s+(?:the\s+)?\S{1,200})" + kSourceExtension + R"(\b)",
        std::regex::icase);
    for (std::sregex_iterator i(text.cbegin(), text.cend(), controlPair), end; i != end; ++i) {
        text[static_cast<size_t>(i->position(1))] = ' ';
    }
    static const std::regex token = detail::longTextRegex(kPathToken);
    static const std::regex list(
        R"(\s*(?:,\s*(?:(?:and|or)\s+)?|(?:and|or)\s+)(?:also\s+)?(?:the\s+)?)", std::regex::icase);
    static const std::regex situation(R"(\s*(?:there|here)\b)", std::regex::icase);
    static const std::regex nextAction = detail::longTextRegex(R"(\b(?:in\s+order\s+)?to\s+\S+\s+$)", std::regex::icase);
    static const std::regex inPlace = detail::longTextRegex(
        R"((?:rename|convert|move)\s+.+\s+(?:in|inside|within)\s+(?:the\s+)?$)", std::regex::icase);
    static const std::regex newClause = detail::longTextRegex(
        R"([.!?](?:\s|$)|[;\n]|\b(?:and|then|but)\s+\w+\s+)", std::regex::icase);
    static const std::regex implementation = detail::longTextRegex(
        R"((?:(?:use|extract)\s+.+\s+(?:in|within|inside)|extract\s+.+\s+into)\s+(?:the\s+)?$)", std::regex::icase);
    static const std::regex subjectOfFile(
        R"(\s+(?:for|from|using|based\s+on|about|covering)\s+)", std::regex::icase);
    static const std::regex referenceUse = detail::longTextRegex(
        R"(\s+(?:as|for|to|when|while|like|from|without)\b)", std::regex::icase);
    static const std::regex draftDestination(
        R"((?:draft|prepare)\s+(?:a\s+)?(?:patch|diff)\s+in\s+(?:the\s+)?$)", std::regex::icase);
    static const std::regex patchFile(R"(\.(?:diff|patch)$)", std::regex::icase);
    static const std::regex transfer = detail::longTextRegex(
        R"((?:(move)|extract)\s+.+\s+from\s+(?:the\s+)?$)", std::regex::icase);
    static const std::regex destination(R"(\s+(?:into|to)\s+(?:the\s+)?)", std::regex::icase);
    // A new exception for a runtime fault needs a complete source location.
    // Do not infer one for a folder or a request still waiting on a condition.
    // "Leaking the contents of a.py" names the data, not where to fix the bug.
    static const std::regex locationStart(R"(\b(?:in|inside|under|within)\s+(?:the\s+)?$)", std::regex::icase);
    static const std::regex locationEnd(
        R"(\s*(?:when\s+(?:offline|online)\s*)?(?:$|[.!?;](?:\s|$)|,\s*(?:do\s+not|don't|never)\b))",
        std::regex::icase);
    std::vector<FileGroup> groups;
    std::set<std::string> redirected;
    OtherFiles out;
    for (std::sregex_iterator i(text.begin(), text.end(), token), end; i != end; ++i) {
        auto path = pathNamed((*i)[1].matched ? (*i)[1].str() : (*i)[2].str(), false);
        if (path.empty()) continue;
        const auto at = static_cast<size_t>(i->position());
        if (insideAny(bans, at)) continue;
        // Keep the sentence punctuation consumed by a bare path.
        const size_t stop = at + ((*i)[1].matched ? static_cast<size_t>(i->length()) : path.size());
        if (!groups.empty() && std::regex_match(text.substr(groups.back().end, at - groups.back().end), list)) {
            groups.back().end = stop;
        } else {
            groups.push_back({at, stop, out.mentioned.size()});
        }
        out.mentioned.push_back(std::move(path));
    }
    for (size_t i = 0; i < groups.size(); ++i) {
        const auto& group = groups[i];
        const size_t next = i + 1 < groups.size() ? groups[i + 1].begin : text.size();
        const size_t last = i + 1 < groups.size() ? groups[i + 1].first : out.mentioned.size();
        auto after = text.substr(group.end, 100);
        std::smatch match;
        if (matchesAtStart(after, match, leftAlone())) continue;
        auto lead = implementationClause(lastClauseBefore(text, group.begin));
        const bool inSource = std::regex_search(lead, locationStart) &&
                              std::all_of(out.mentioned.begin() + group.first, out.mentioned.begin() + last,
                                          namesSourceFile);
        if (inSource) moveDisplayTrigger(lead, after, group.end + after.size() == text.size());
        const bool sourceLocation = inSource && matchesAtStart(after, match, locationEnd);
        const auto location = !inSource ? SourceLocation::None
                                      : sourceLocation ? SourceLocation::Complete : SourceLocation::Qualified;
        if (forbids(lead, after, sourceLocation) ||
            !grantsChange(text, group.begin, after, lead, {}, location)) continue;
        // "Use b.py as a reference to improve a.py" starts a new action after the input.
        std::smatch action;
        if (std::regex_search(lead, action, nextAction) && !pathsNamedIn(action.prefix().str()).empty()) {
            lead = action.str();
        }
        const auto words = actionWords(lead);
        // Extracting a helper into another source file edits both. Extracting
        // rows into a spreadsheet writes only the destination.
        if (i + 1 < groups.size() && matchesAtStart(words, match, transfer) &&
            std::regex_match(text.substr(group.end, next - group.end), destination)) {
            const auto target = text.substr(groups[i + 1].end, 100);
            if (!grantsChange(text, next, target) || matchesAtStart(target, action, leftAlone())) continue;
            const auto& input = out.mentioned[group.first];
            const auto& output = out.mentioned[last];
            if (match[1].matched ||
                (namesSourceFile(input) && namesSourceFile(output))) {
                out.writable.push_back(input);
            }
            out.writable.push_back(output);
            continue;
        }
        if (declaresOutput(words)) {
            for (size_t k = group.first; k < last; ++k) out.writable.push_back(out.mentioned[k]);
            continue;
        }
        const auto use = fileUse(lead);
        const bool testInput = use == FileUse::InputTests;
        const bool inputWork = testInput || use == FileUse::InputHandling;
        const bool programResponse = describesProgramResponse(text, group.begin, words, sourceLocation);
        if (inputWork || programResponse) {
            // "Validate the input in a.py without changing it" preserves
            // a.py. "Without crashing" and "without changing anything else"
            // do not refer to the named file.
            static const std::regex keepInput = detail::longTextRegex(
                R"(\b(?:read[- ]only|(?:as|for)\s+(?:a\s+)?reference|)"
                R"((?:without\s+(?:changing|editing|modifying|touching|overwriting|writing\s+to)|)"
                R"((?:do\s+not|don't|never)\s+(?:change|edit|modify|touch|overwrite|write\s+to)|)"
                R"(preserve|(?:keep|leave)(?=\s+(?:[\w-]+\s+){1,4})"
                R"((?:unchanged|untouched|intact|alone|as[- ](?:it\s+is|they\s+are|is)|read[- ]only)\b)))"
                R"(\s+(?:it|them|(?:the|this|that|both|these|those)\s+)"
                R"((?:originals?|inputs?|files?|sources?)))\b)", std::regex::icase);
            if (std::regex_search(text.substr(group.end, next - group.end), keepInput)) continue;
        }
        if (matchesAtStart(words, match, outputVerb())) {
            // A direct creation or an edit inside the file names its target
            // here. Otherwise the output parser locates the destination.
            const bool creating = testInput || createsFile(words) || namedDeliverable(words, out.mentioned[group.first]);
            // grantsChange already checked the condition. Only carry a
            // program operation through for a complete source location.
            static const std::regex trigger(R"(\b(?:if|when)\b)", std::regex::icase);
            const bool inProgram = sourceLocation && namesSourceFile(out.mentioned[group.first]) &&
                                   std::regex_search(words, match, trigger) && programFileAction(match.prefix().str());
            if (!creating && !inProgram && !matchesAtStart(words, match, inPlace)) continue;
            if (i + 1 < groups.size() && !(creating && matchesAtStart(after, match, subjectOfFile)) &&
                !std::regex_search(text.substr(group.end, next - group.end), newClause)) {
                continue;
            }
        }
        const bool code = namesSourceFile(out.mentioned[group.first]);
        const auto following = i + 1 < groups.size()
                                   ? followingFile(text, group.end, groups[i + 1], out.mentioned[group.first],
                                                   out.mentioned[last], code)
                                   : FollowingFile::Other;
        const bool several = last > group.first + 1;
        std::smatch proposalMatch;
        // A draft destination can receive the patch. Its subject needs a separate instruction to apply it.
        const bool proposed = std::regex_match(words, proposalMatch, proposalLead()) &&
                              (several || !matchesAtStart(words, match, draftDestination) ||
                               !std::regex_search(out.mentioned[group.first], patchFile));
        const bool pluralProposal = proposed && detail::lowerAscii(proposalMatch.str(1)).back() == 's';
        const FileMention file{several, words.empty(), code, proposed, pluralProposal, following,
                               out.mentioned.cbegin() + group.first, out.mentioned.cbegin() + last};
        // A path in a restriction on other files isn't a new task. Keep
        // following the proposal, stopping at a new subject or a ban on it.
        size_t followUntil = next;
        if (proposed) {
            static const std::regex elsewhere(R"(\b(?:other\s+files?|anything\s+else)\b)", std::regex::icase);
            static const std::regex leave(R"(\bleave\b)", std::regex::icase);
            for (size_t j = i + 1; j < groups.size() && followUntil - group.end < 400; ++j) {
                const auto& named = groups[j];
                const auto ban = std::find_if(bans.begin(), bans.end(), [&](const auto& span) {
                    return span.second == named.begin;
                });
                if (ban == bans.end()) break;
                const auto prefix = text.substr(ban->first, ban->second - ban->first);
                if (std::regex_search(prefix, leave) &&
                    !matchesAtStart(text.substr(named.end, 100), match, leftAlone())) break;
                const auto end = j + 1 < groups.size() ? groups[j + 1].first : out.mentioned.size();
                if (!std::regex_search(prefix, elsewhere) &&
                    std::any_of(out.mentioned.cbegin() + named.first, out.mentioned.cbegin() + end,
                                [&](const auto& path) { return coversProposal(path, file); })) break;
                followUntil = j + 1 < groups.size() ? groups[j + 1].begin : text.size();
            }
        }
        // "Use pathlib in a.py" changes the code. "Use the helper in a.py
        // as a reference" only reads it.
        const bool implement = use != FileUse::ReadOnly &&
                               (programResponse || (file.code && matchesAtStart(words, match, implementation))) &&
                               !matchesAtStart(after, match, referenceUse) && file.following != FollowingFile::Result;
        const bool inputTarget = inputWork && (file.following == FollowingFile::Other ||
                                                file.following == FollowingFile::Report);
        if (file.subject || file.proposed || (use != FileUse::Other && !implement && !inputTarget) ||
            !pathsNamedIn(lead).empty() || matchesAtStart(lead, match, situation) || describes(lead)) {
            const auto intent = followupEdit(text, group.end, followUntil, file);
            if (intent == FollowupEdit::Held) out.held.insert(out.held.end(), file.first, file.last);
            if (intent == FollowupEdit::Redirected) redirected.insert(file.first, file.last);
            if (intent != FollowupEdit::Requested) continue;
        }
        const bool namedEdit = !redirected.empty() &&
                               (std::regex_match(words, changeRequest()) || std::regex_match(words, fixRequest()) ||
                                (std::regex_search(words, match, destination) && !match.suffix().matched &&
                                 std::regex_match(match.prefix().str(), applyProposal())));
        for (size_t k = group.first; k < last; ++k) {
            const auto& path = out.mentioned[k];
            // A data file can live beside a test without being its destination.
            static const std::regex formOrSource(
                R"(\.(?:html?|php|vue|svelte|cs|kt|kts|swift|cc|cxx|hpp|hxx)$)", std::regex::icase);
            if (inputWork && !namesSourceFile(path) && !std::regex_search(path, formOrSource)) continue;
            if (programResponse && !namesSourceFile(path)) continue;
            if (testInput && !namesTestFile(path)) continue;
            if (namedEdit) redirected.erase(path);
            if (std::find(out.held.begin(), out.held.end(), path) != out.held.end()) continue;
            out.writable.push_back(path);
        }
    }
    out.held.insert(out.held.end(), redirected.begin(), redirected.end());
    return out;
}

bool protectsFile(const OffLimits& rule, const std::string& file) {
    const auto target = std::filesystem::u8path(file).lexically_normal();
    const auto covers = [&](const std::string& path) {
        const auto relative = target.lexically_relative(std::filesystem::u8path(path).lexically_normal());
        return !relative.empty() && *relative.begin() != "..";
    };
    return covers(rule.path) && std::none_of(rule.allowed.begin(), rule.allowed.end(), covers);
}

// "Except the first two test cases in test_a.py" can describe an arbitrarily
// specific part of a file. Start the exception list at its first path.
std::vector<std::string> exceptionFiles(const std::string& clause) {
    static const std::regex token = detail::longTextRegex(kPathToken);
    for (std::sregex_iterator i(clause.begin(), clause.end(), token), end; i != end; ++i) {
        if (pathNamed((*i)[1].matched ? (*i)[1].str() : (*i)[2].str(), false).empty()) continue;
        const auto at = static_cast<size_t>(i->position());
        if (clause.find_first_of(",;!?\n") < at) break;
        const std::string lead = clause.substr(0, at);
        if (forbids(lead) || namesAnInput(lead)) break;
        std::string rest = clause.substr(at);
        return objectsNamed(rest);
    }
    return {};
}

}  // namespace

std::vector<OffLimits> offLimitsPaths(const std::string& request) {
    if (request.empty() || request.size() > 16384) return {};
    const std::string text = ownWords(request);
    // "The tests don't change tests/data" describes code: a ban opens its clause.
    static const std::string opens =
        R"((?:(?:^|[.;:,!?()\n]|\s-|\b(?:and|but|please|then|so|also)\b)[\s*-]{0,8}(?:(?:please|just|kindly)\s+)?))";
    static const std::string change =
        R"((?:(?:chang|overwrit|rewrit|updat)(?:e|ing)|(?:modify|edit|touch|alter)(?:ing)?|)"
        R"(mak(?:e|ing)\s+(?:any\s+)?changes\s+(?:to|in)|writ(?:e|ing)\s+(?:(?:anything|files?)\s+)?(?:to|in|into)))";
    static const std::string other = R"((?:(?:delet|remov|creat|mov|renam|replac|writ)(?:e|ing)|add(?:ing)?))";
    static const std::string orElse = R"((?:\s*,\s*(?:or\s+)?|\s+or\s+))";
    // "Don't delete anything in src/" still allows edits, so a verb that means change must be among them.
    // Group 1: "leave". Groups 2 and 3: "other files" and "anything else".
    static const std::regex ban = detail::longTextRegex(
        R"((?:(?:)" + opens +
            R"((?:do\s+(?:\*\*)?not|don'?t|never|avoid|I\s+(?:do\s+not|don'?t)\s+want\s+you\s+to|)"
            R"(you\s+(?:(?:must|should|may)\s+not|mustn't|shouldn't)|you(?:'re|\s+are)\s+not\s+(?:allowed\s+)?to|)"
            R"((?:make|be)\s+sure\s+(?:you\s+(?:don't|do\s+not)|not\s+to))|\bwithout)(?:\*\*)?,?\s+(?:(?:you\s+)?(?:ever|even|dare)\s+)?)"
            R"((?:(?:(?:)" + change + "|" + other + ")" + orElse + "){0,3}" + change +
            "(?:" + orElse + "(?:" + change + "|" + other + R"()){0,3})|)" +
            opens + R"((leave))(?:\*\*)?\s+)"
            R"((?:(?:anything|(?:(?:any|all)(?:\s+of\s+the)?\s+|the\s+)?(?:(other\s+)?files?|tests?|code))\s+)"
            R"((else\s+)?(?:in|inside|under|within|to|from)\s+)?)"
            R"((?:(?:the|my|our)\s+)?(?:(?:file|folder|directory)\s+)?(?:\*\*)?)",
        std::regex::icase);
    static const std::regex token(std::string(kPathToken) + R"((\s+(?:folder|directory)\b|\s+file\b)?)",
                                  std::regex::icase);
    static const std::regex next(R"(\s*(?:,\s*(?:(?:and|or)\s+)?|(?:and|or)\s+)(?:the\s+)?)", std::regex::icase);
    // What may follow the name: "don't change the setup.py version" is about something else.
    static const std::regex closes(
        R"(\s*(?:$|[.,;:!?)*\n-]|(?:and|or|but|at\s+all|itself|please|except|other|apart|besides|aside|while|)"
        R"(even|because|since|as\s+(?:they|it)|in\s+any\s+way|under\s+any|no\s+matter|for\s+any|whatever|ever|again|anymore|)"
        R"(when|during|alone|unchanged|untouched|intact|as-is|as\s+is)\b))",
        std::regex::icase);
    // "Don't change app.py to make the test pass" asks for a better fix in app.py; for tests it is a ban.
    static const std::regex purpose(
        R"(\s+(?:just\s+)?(?:so|to\s+(?:make|get|fix|work|force|satisfy))\b)", std::regex::icase);
    static const std::regex pattern(R"(\*+\.?[\w/])");  // "tests/*.snap" is not all of tests/
    static const std::regex sentenceEnd = detail::longTextRegex(R"([.!?](?:\s|$)|\n)");
    static const std::regex conditional = detail::longTextRegex(
        R"(\b(?:until|till|unless|yet|before|ideally|preferably|for\s+now|together|at\s+once|in\s+(?:the\s+same|one|a\s+single)\s+(?:commit|pr|change|step|go)|)"
        R"(without\s+(?:asking|telling|my|checking|permission|approval|a\s+(?:good\s+)?reason)|)"
        R"((?:if|when|where|wherever|whenever)\s+(?:it's\s+|it\s+is\s+|at\s+all\s+)?(?:possible|needed|necessary|required|avoidable)|)"
        R"(if\s+you\s+(?:(?:can|could)\s+(?:help|avoid)|(?:have|need)\s+to|must|really))\b)", std::regex::icase);
    static const std::regex firm = detail::longTextRegex(
        R"(\beven\s+(?:if|when|though)\b|\b(?:because|since)\b.*)", std::regex::icase);
    static const std::regex ifNext(R"(\s*,?\s*if\b)", std::regex::icase);
    static const std::regex leadCondition = detail::longTextRegex(
        R"((?:(?:^|[,;(]\s)\s*(?:(?:and|but|so)\s+)?(?:unless|if)|\b(?:ideally|preferably))\b)", std::regex::icase);
    static const std::regex laterCondition(R"([.!?]?\s+(?:unless|except|only\s+if)\b)", std::regex::icase);
    static const std::regex exception = detail::longTextRegex(
        R"(\b(?:except(?:\s+for)?|other\s+than|apart\s+from|besides|aside\s+from)\s+)"
        R"((?:to\s+)?(?:(save|write|copy|export|convert|create)\s+)?)", std::regex::icase);
    static const std::regex addingAllowed = detail::longTextRegex(
        R"(\b(?:but|though|although|however)\b[^.!?\n]{0,40}\b(?:you\s+(?:can|may)|feel\s+free\s+to)\s+(?:still\s+|also\s+)?)"
        R"((?:add|create|change|edit|modify|update)\s+(?:(?:some|any|a|the|new|more|missing)\s+){0,3}(?:tests?|ones?|files?|them|it|cases?|fixtures?)\b)",
        std::regex::icase);
    // "Only a.py" and "but a.py is fine" name exceptions. More detailed
    // permissions after "but" follow the same rules as a later message.
    static const std::regex namedAllowed = detail::longTextRegex(
        std::string(R"(\b(?:but|though|although|however|only)\s+)") + kPathToken +
            R"(\s+(?:is|are)\s+(?:ok|okay|fine|allowed|fair\s+game)(?=\s*(?:$|[,;.!])))", std::regex::icase);
    static const std::regex contrast = detail::longTextRegex(
        R"(\b(?:but|though|although|however)\s+)", std::regex::icase);
    static const std::regex onlyPath(R"(\s*,?\s*(?:but\s+)?only\s+)", std::regex::icase);
    static const std::regex aboutYou = detail::longTextRegex(
        R"(\b(?:want\s+you|you\s+(?:must|should|may)|you(?:'re|\s+are))\b)", std::regex::icase);
    static const std::regex onlyThat(R"(\s+alone\b)", std::regex::icase);  // "don't change a.py alone"
    static const std::regex asksAbout(
        R"(\W*(?:(?:so|but|and)\s+)?(?:why|how|what|when|where|which|who|did|does|do|is|are|was|were|has|have|should|would\s+it)\b)",
        std::regex::icase);

    // "Don't create, modify or delete tests/" asks for none of them.
    std::vector<std::pair<size_t, size_t>> bans;
    for (std::sregex_iterator i(text.begin(), text.end(), ban), end; i != end; ++i) {
        bans.emplace_back(static_cast<size_t>(i->position()), static_cast<size_t>(i->position() + i->length()));
    }
    auto requested = outputsNamed(text, bans);
    std::vector<std::string> fixes;
    for (const std::regex* verb : {&changeRequest(), &fixRequest()}) {
        auto& paths = verb == &fixRequest() ? fixes : requested;
        for (std::sregex_iterator i(text.begin(), text.end(), *verb), end; i != end; ++i) {
            const auto at = static_cast<size_t>(i->position());
            if (insideAny(bans, at) || forbids(lastClauseBefore(text, at))) continue;
            std::string rest = text.substr(at + static_cast<size_t>(i->length()), 1024);
            const auto names = objectsNamed(rest);
            if (!grantsChange(text, at, rest, lastClauseBefore(text, at), i->str())) continue;
            for (const auto& name : names) {
                auto path = pathNamed(name, false);
                if (!path.empty() && std::find(paths.begin(), paths.end(), path) == paths.end()) {
                    paths.push_back(std::move(path));
                }
            }
        }
    }

    std::optional<OtherFiles> relative;
    std::vector<OffLimits> out;
    for (std::sregex_iterator i(text.begin(), text.end(), ban), end; i != end; ++i) {
        const auto at = static_cast<size_t>(i->position());
        const bool opensWithWord = std::isalpha(static_cast<unsigned char>(text[at])) != 0;
        const std::string lead = sentenceBefore(text, opensWithWord ? at : at + 1);
        const std::string opening = detail::lowerAscii(i->str());
        const bool without = opening.compare(0, 7, "without") == 0;
        const bool mayDescribe = without || opening.compare(0, 3, "and") == 0 || opening.compare(0, 3, "but") == 0;
        std::smatch m;
        if (std::regex_search(lead, leadCondition)) continue;
        if (mayDescribe && opening.find("please") == std::string::npos && describes(lead)) continue;
        // "Don't finish without updating docs/" asks for the update.
        if (without && forbids(clauseBefore(text, at))) continue;

        std::string rest = text.substr(at + static_cast<size_t>(i->length()), 1024);
        std::vector<std::string> named;
        bool afterComma = false;
        while (matchesAtStart(rest, m, token)) {
            const bool folder = m[3].matched && m[3].str().find("file") == std::string::npos;
            const std::string bare = m[2].str();
            auto path = pathNamed(m[1].matched ? m[1].str() : bare, folder);
            if (path.empty()) break;
            // The sentence's own full stop came along with a bare name.
            std::string after = m.suffix().str();
            if (!m[1].matched && !m[3].matched) after = bare.substr(path.size()) + after;
            std::smatch am;
            const bool firmFor = folder || path.back() == '/' || path.back() == '\\' || namesTestFile(path);
            if (!(matchesAtStart(after, am, closes) || (firmFor && matchesAtStart(after, am, purpose))) ||
                matchesAtStart(after, am, pattern)) {
                if (!afterComma) named.clear();  // "a.py and b.py by hand" rules out neither
                break;
            }
            named.push_back(std::move(path));
            rest = after;
            if (!matchesAtStart(after, am, next)) break;
            afterComma = am.str().find(',') != std::string::npos;
            rest = am.suffix().str();
        }
        if (named.empty() || !((*i)[1].matched ? matchesAtStart(rest, m, leftAlone()) : !matchesAtStart(rest, m, onlyThat))) continue;
        std::string sentence = rest;
        if (std::regex_search(rest, m, sentenceEnd)) {
            const std::string tail = rest.substr(static_cast<size_t>(m.position()));
            sentence.resize(rest.size() - tail.size());
            std::smatch tm;
            if (tail[0] == '?' && (std::regex_search(opening, aboutYou) || matchesAtStart(lead, tm, asksAbout))) continue;
            // "Don't change tests/. Unless you must."
            if (matchesAtStart(tail, tm, laterCondition)) {
                const std::string more = tail.substr(1);
                sentence += " " + (std::regex_search(more, tm, sentenceEnd) ? tm.prefix().str() : more);
            }
        }
        // "Even if they fail" is no condition, and a reason may say "yet".
        const std::string terms = std::regex_replace(sentence, firm, " ");
        if (std::regex_search(terms, conditional) || matchesAtStart(sentence, m, ifNext) ||
            std::regex_search(sentence, addingAllowed)) continue;
        std::vector<std::string> allowed = requested;
        const auto allow = [&](const std::string& name) {
            auto path = pathNamed(name, false);
            if (path.empty() || std::find(named.begin(), named.end(), path) != named.end()) return false;
            if (std::find(allowed.begin(), allowed.end(), path) == allowed.end()) allowed.push_back(std::move(path));
            return true;
        };
        bool vague = false;
        for (const std::string& part : {lead, sentence}) {
            if (std::regex_search(part, m, exception)) {
                // Stop at the end of the exception list, before "but read input.csv".
                // In "except to save a copy of a.csv as b.csv", the copy is b.csv.
                // A source alone is never a fallback destination.
                if (m[1].matched) {
                    const auto output = part.substr(static_cast<size_t>(m.position(1)));
                    const auto destinations = outputsNamed(output, {});
                    for (const auto& name : destinations) allow(name);
                    std::smatch edit;
                    if (destinations.empty() && matchesAtStart(output, edit, changeRequest())) {
                        std::string direct = edit.suffix().str();
                        for (const auto& name : objectsNamed(direct)) allow(name);
                    }
                    continue;
                }
                const std::string clause = m.suffix().str();
                for (const auto& name : exceptionFiles(clause)) allow(name);
                // "Except the broken ones" cannot be located. An explicit read
                // exception still leaves the named file protected against writes.
                vague = vague || pathsNamedIn(clause).empty();
            } else if (std::regex_search(part, m, namedAllowed)) {
                allow(m[1].matched ? m[1].str() : m[2].str());
            } else if (std::regex_search(part, m, contrast)) {
                std::string following = m.suffix().str();
                const auto permission = permittedChanges(following);
                for (const auto& name : permission.names) allow(name);
                // "But a.py" gives an exception, while "but read a.py" does not.
                for (const auto& name : objectsNamed(following)) allow(name);
            }
        }
        // "Don't change tests/, only a.py" names an exception. The word
        // "only" in "Read only b.py" before the restriction never does.
        if (matchesAtStart(sentence, m, onlyPath)) {
            std::string following = m.suffix().str();
            for (const auto& name : objectsNamed(following)) allow(name);
        }
        if (vague) continue;
        if ((*i)[2].matched || (*i)[3].matched) {
            // Direct requests also cover lists ("fix a.py and b.py") and
            // names of features ("fix the input parser in a.py").
            for (const auto& path : fixes) allow(path);
            if (!relative) relative = relativeTargets(text, bans);
            for (const auto& path : relative->writable) allow(path);
            // If the only names were inputs, keep the entire folder protected.
            if (allowed.empty() && std::none_of(relative->mentioned.begin(), relative->mentioned.end(), [&](const auto& path) {
                    return std::find(named.begin(), named.end(), path) == named.end();
                })) continue;
        }
        for (auto& path : named) out.push_back({std::move(path), allowed});
    }
    // "Wait for my approval" protects the proposed file even without a rule about other files.
    if (!relative && std::regex_search(text, proposalLead())) relative = relativeTargets(text, bans);
    if (relative) {
        for (const auto& file : relative->held) {
            const auto covered = [&](const auto& rule) { return protectsFile(rule, file); };
            if (std::none_of(out.begin(), out.end(), covered)) out.push_back({file, {}});
        }
    }
    return out;
}

Permission permittedChanges(const std::string& message) {
    if (message.empty() || message.size() > 16384) return {};
    const std::string text = ownWords(message);
    static const std::string object = std::string(kArticles) + kPathToken + R"((?:\s+(?:files?|folder|directory))?)";
    static const std::regex isFree = detail::longTextRegex(
        std::string(kPathToken) +
            R"((?:\s+(?:files?|folder|directory))?\s+(?:(?:can|may)\s+(?:now\s+|also\s+)?be\s+(?:changed|edited|modified|updated|rewritten))"
            R"(|(?:is|are)\s+(?:now\s+|also\s+)?(?:(?:ok|okay|fine|free)\s+to\s+(?:change|edit|modify|update|touch)|fair\s+game))\b)",
        std::regex::icase);
    static const std::regex changingIsFine = detail::longTextRegex(
        R"(\b(?:changing|editing|modifying|updating|touching)\s+)" + object +
            R"(\s+(?:is|would\s+be)\s+(?:now\s+|also\s+)?(?:ok|okay|fine|allowed)\b)", std::regex::icase);
    static const std::regex ruleDropped = detail::longTextRegex(
        R"(\b(?:ignore|forget|drop|lift|remove|scrap|never\s*mind)\s+(?:[\w']+\s+){0,4}(?:said|rule|restriction|ban|limit)\s+)"
        R"((?:about|on|for|regarding)\s+(?:(?:not|never)\s+(?:changing|editing|touching)\s+)?)" + object, std::regex::icase);
    static const std::regex anything = detail::longTextRegex(
        R"(\b(?:you\s+(?:can|may)|go\s+ahead\s+and|feel\s+free\s+to|(?:ok|okay|fine)\s+to)\s+(?:now\s+|also\s+|just\s+)?)"
        R"((?:change|edit|modify|update|touch)\s+(?:them|those|these|anything|everything|whatever\s+you\s+(?:need|want|like))(?:\s+files)?)"
        R"((?=\s*(?:$|[.,;!?)\n-]|(?:now|after|too|as|if|then|instead|though|and|so|to|but|just|except|other|apart|besides)\b)))",
        std::regex::icase);
    static const std::regex pronoun = detail::longTextRegex(
        R"(\b(?:change|edit|modify|update|touch|rewrite|replace|(fix))\s+(?:(it)|them|those|these)\b(?!\s+(?:in|inside|under|from)\b))",
        std::regex::icase);
    static const std::regex clauseEnd = detail::longTextRegex(
        R"(\b(?:and|but|then|so)\b|[,;:.!?]\s|\n)", std::regex::icase);
    static const std::regex fails = detail::longTextRegex(R"(\bfail(?:s|ed|ing)?\b)", std::regex::icase);
    static const std::regex bans = detail::longTextRegex(
        R"(\b(?:do\s+not|don'?t|never)\s+(?:\w+\s+)?(?:change|edit|modify|update|touch)\b)", std::regex::icase);
    static const std::regex except = detail::longTextRegex(
        std::string(R"(\b(?:not|except(?:\s+for)?|other\s+than|apart\s+from|besides|(?:any|every)thing\s+but)\s+)"
                    R"((?:(?:change|edit|modify|update|touch)\s+)?(?:(?:(?:anything|files?|tests?|code)\s+)?(?:in|inside|under|within)\s+)?)") +
            kArticles, std::regex::icase);
    static const std::regex leave = detail::longTextRegex(
        std::string(R"(\b(?:leave|keep)\s+)") + kArticles, std::regex::icase);

    Permission out;
    for (const std::regex* verb : {&changeRequest(), &fixRequest()}) {
        for (std::sregex_iterator i(text.begin(), text.end(), *verb), end; i != end; ++i) {
            std::string rest = text.substr(static_cast<size_t>(i->position() + i->length()), 1024);
            const auto names = objectsNamed(rest);
            const auto at = static_cast<size_t>(i->position());
            if (names.empty() || !grantsChange(text, at, rest, lastClauseBefore(text, at), i->str())) continue;
            // "Fix the failing tests", like "the tests fail, fix them", can mean the code they check.
            if (verb == &fixRequest() && detail::lowerAscii(i->str()).find("failing") != std::string::npos) continue;
            out.names.insert(out.names.end(), names.begin(), names.end());
        }
    }
    for (auto& output : outputsNamed(text, {})) out.names.push_back(std::move(output));
    // "The tests are wrong, update them": what the clause before it names.
    for (std::sregex_iterator i(text.begin(), text.end(), pronoun), end; i != end; ++i) {
        const auto at = static_cast<size_t>(i->position());
        if (!grantsChange(text, at, text.substr(at + static_cast<size_t>(i->length()), 64))) continue;
        const size_t from = at > 400 ? at - 400 : 0;
        const std::string before = text.substr(from, at - from) + " ";
        std::vector<std::string> clauses(std::sregex_token_iterator(before.begin(), before.end(), clauseEnd, -1),
                                         std::sregex_token_iterator{});
        clauses.pop_back();  // the pronoun's own
        while (!clauses.empty() && clauses.back().find_first_not_of(" \t") == std::string::npos) clauses.pop_back();
        if (clauses.empty() || std::regex_search(clauses.back(), bans) ||
            ((*i)[1].matched && std::regex_search(clauses.back(), fails))) continue;
        // A singular "it" cannot authorize every path in "Save a.csv as b.csv".
        if ((*i)[2].matched && pathsNamedIn(clauses.back()).size() != 1) continue;
        static const std::regex token = detail::longTextRegex(kPathToken);
        for (std::sregex_iterator t(clauses.back().begin(), clauses.back().end(), token); t != end; ++t) {
            std::string name = (*t)[1].matched ? (*t)[1].str() : (*t)[2].str();
            name.resize(name.find_last_not_of(".,:;") + 1);
            if (!name.empty() && (!(*i)[2].matched || !pathNamed(name, false).empty())) out.names.push_back(std::move(name));
        }
    }
    for (const std::regex* form : {&isFree, &changingIsFine, &ruleDropped, &anything}) {
        for (std::sregex_iterator i(text.begin(), text.end(), *form), end; i != end; ++i) {
            const auto at = static_cast<size_t>(i->position());
            if (!grantsChange(text, at, text.substr(at + static_cast<size_t>(i->length()), 64))) continue;
            if (form == &anything) {
                out.everything = true;
                continue;
            }
            std::string name = (*i)[1].matched ? (*i)[1].str() : (*i)[2].str();
            name.resize(name.find_last_not_of(".,:;") + 1);
            if (!name.empty()) out.names.push_back(std::move(name));
        }
    }
    if (out.names.empty() && !out.everything) return out;
    // "You can change anything, just not tests/."
    for (std::sregex_iterator i(text.begin(), text.end(), except), end; i != end; ++i) {
        std::string rest = text.substr(static_cast<size_t>(i->position() + i->length()), 1024);
        const auto names = objectsNamed(rest);
        out.kept.insert(out.kept.end(), names.begin(), names.end());
    }
    for (std::sregex_iterator i(text.begin(), text.end(), leave), end; i != end; ++i) {
        std::string rest = text.substr(static_cast<size_t>(i->position() + i->length()), 1024);
        const auto names = objectsNamed(rest);
        std::smatch m;
        if (matchesAtStart(rest, m, leftAlone())) out.kept.insert(out.kept.end(), names.begin(), names.end());
    }
    return out;
}

std::vector<std::string> unlistedChanges(const std::string& answer, const std::vector<std::string>& changed) {
    if (changed.empty()) return {};
    static const std::regex header(
        R"(^[\s#*_>-]{0,12}(?:(?:the|all)\s+)?(?:files?\s+(?:I\s+)?(?:changed|modified|updated|edited)|)"
        R"((?:changed|modified|updated|edited)\s+files?)[\s*_]*(?:\(\d+\))?[\s*_]*(:|$)[\s*_]*)",
        std::regex::icase);
    static const std::regex item(R"(^\s*(?:[-*+|]|\d+[.)]|`))");
    bool inList = false, listed = false;
    std::istringstream lines(answer);
    for (std::string line; !listed && std::getline(lines, line);) {
        if (line.size() > 2048) line.resize(2048);
        std::smatch m;
        if (std::regex_search(line, m, header)) {
            inList = true;
            listed = !pathsNamedIn(m.suffix().str()).empty();
        } else if (inList && line.find_first_not_of(" \t\r") != std::string::npos) {
            inList = std::regex_search(line, item);
            listed = inList && !pathsNamedIn(line).empty();
        }
    }
    if (!listed) return {};
    const std::string said = detail::lowerAscii(answer);
    std::vector<std::string> out;
    for (const auto& path : changed) {
        const auto name = detail::lowerAscii(std::filesystem::u8path(path).filename().u8string());
        if (!name.empty() && said.find(name) == std::string::npos) out.push_back(path);
    }
    return out;
}

} // namespace gaia::task_checks
