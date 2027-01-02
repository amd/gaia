// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "task_checks.h"
#include <gaia/security.h>
#include <gaia/shell_guard.h>
#include "text_regex.h"
#include "text_util.h"

#include <algorithm>
#include <array>
#include <cctype>
#include <ctime>
#include <filesystem>
#include <map>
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
// An apostrophe in "there's" or "don't" does not open a quote.
const char* const kPathToken = R"((?:\B[`"']([^`"'\n]{1,200})[`"']|([\w.~/\\:@-]{1,200})))";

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

const std::string kEditAction =
    R"(\b(?:apply(?:ing)?|edit(?:ing)?|chang(?:e|ing)|updat(?:e|ing)|writ(?:e|ing)|)"
    R"(sav(?:e|ing)|modify(?:ing)?|fix(?:ing)?)\b)";

const std::regex& inPlaceModifier() {
    static const std::regex inPlace(
        R"((?:^|\s)in[ -]place(?=$|[,;!?]|\.(?:\s|$)|\s+(?:and|then|but)\b))", std::regex::icase);
    return inPlace;
}

// Blank a quote that tells someone to do something: the user is showing it, not asking for it.
void blankQuoted(std::string& text, const std::string& open, const std::string& close, bool acrossParagraphs) {
    static const std::regex instructs = detail::longTextRegex(
        R"(\b(?:do\s+not|don'?t|never|avoid|without|change|edit|modify|update|touch)\s|)"
        R"((?:^|\s)(?:fix|correct|implement|ask|wait\s+for|check\s+with\s+me|get\s+my|apply|applying)\s)",
        std::regex::icase);
    static const std::regex namesFile = detail::longTextRegex(
        "(?:" + kEditAction + R"(|\b(?:touch(?:ing)?|read|open|inspect|leave|file))\s+(?:)" + kPathToken +
            R"((?:\s*,\s*(?:(?:and|or)\s+)?|\s+(?:and|or)\s+)(?:the\s+)?)*$)", std::regex::icase);
    for (size_t at = 0; (at = text.find(open, at)) != std::string::npos;) {
        const size_t from = at + open.size();
        const size_t to = text.find(close, from);
        if (to == std::string::npos) return;
        if (!acrossParagraphs && text.find("\n\n", from) < to) {
            at = from;
            continue;
        }
        const std::string inside = text.substr(from, to - from);
        if (std::regex_search(inside, instructs)) {
            // A quoted name can be the first or a later object of the same edit.
            const auto start = at > 1024 ? at - 1024 : 0;
            if (inside.back() == '.' || inside.find('\n') != std::string::npos || pathNamed(inside, false).empty() ||
                !std::regex_search(text.substr(start, at - start), namesFile)) {
                text.replace(from, inside.size(), inside.size(), 'x');
                // In 'The guide says "Fix it." Don't edit ...', the full stop
                // also ends the user's sentence. Keep it outside the masked quote.
                const auto last = inside.find_last_not_of(" \t\n");
                if (last != std::string::npos && std::string(".!?").find(inside[last]) != std::string::npos &&
                    endsWordAt(text, to + close.size())) {
                    text.replace(to - 1, close.size() + 1, close + inside[last]);
                }
            }
        }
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
        if (std::string("\n;!?()").find(c) != std::string::npos ||
            (std::string(".,:").find(c) != std::string::npos && endsWordAt(text, from))) break;
    }
    return text.substr(from, at - from);
}

std::vector<std::string> joinedClauses(const std::string& text) {
    static const std::regex joint = detail::longTextRegex(R"(\b(?:and|but|then|so)\b|[,;:]\s)", std::regex::icase);
    const std::sregex_token_iterator first(text.begin(), text.end(), joint, -1), last;
    return std::vector<std::string>(first, last);
}

std::string lastClauseBefore(const std::string& text, size_t at) {
    return joinedClauses(clauseBefore(text, at) + " ").back();
}

// "Don't ever" does; "don't forget to" and "don't just" don't.
bool forbids(const std::string& clause) {
    static const std::regex no = detail::longTextRegex(
        R"(\b(?:not|never|ever|without|avoid|avoiding|cannot|nor|stop|dont|instead\s+of|rather\s+than|\w+n't|)"
        R"(no\s+(?:need|reason|circumstances))\b)", std::regex::icase);
    static const std::regex yes = detail::longTextRegex(
        R"(\b(?:not|never|don'?t)\s+(?:forget|hesitate|worry|be\s+afraid|mind|just|only)\b)", std::regex::icase);
    return std::regex_search(clause, no) && !std::regex_search(clause, yes);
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

// Keep an explicit folder distinct from a group ("tests folder" versus "test files").
const std::string kNamedObject = std::string(kPathToken) + R"((\s+(?:(folder|directory)|files?)\b)?)";

void markFolder(std::string& name) {
    if (!name.empty() && name.back() != '/' && name.back() != '\\') name.push_back('/');
}

enum class ObjectList { Paths, Folders, Edits };

// Reads "a.py, b.py and the tests" at the start of `rest`, and leaves in `rest` what follows it.
// When reading input paths, leave "and fix only b.py" for the next action.
std::vector<std::string> objectsNamed(std::string& rest, const std::regex* nextAction = nullptr,
                                      ObjectList list = ObjectList::Paths, size_t* firstShared = nullptr) {
    static const std::regex token(kNamedObject, std::regex::icase);
    static const std::regex next(
        R"(\s*(?:(?:,\s*)?(or)\s+|,\s*(?:and\s+)?|and\s+)(the\s+)?)", std::regex::icase);
    static const std::regex nextProblem = detail::longTextRegex(
        R"(^(?:(?:an?|another|other|remaining)\s+)?(?:(?:syntax|spelling|formatting|grammar)\s+)?)"
        R"((?:bugs?|typos?|errors?|issues?|mistakes?|problems?|crash(?:es)?|failures?|warnings?|)"
        R"(misspellings?|spelling|grammar|punctuation|formatting)\s+(?:in|inside|within|under)\s+(?:the\s+)?)",
        std::regex::icase);
    // "and the broken link in README.md" shares the edit verb. Stop
    // before references such as "the report about errors in b.py".
    static const std::regex sharedObject = detail::longTextRegex(
        R"(^(?:(?!(?:and|or|but|then|so|for|from|of|about|on|to|with|in|inside|under|within|)"
        R"(the|using|shown|described|reported|logged|documented|tracked|mentioned|recorded|listed|referenced|)"
        R"(covering|describing|explaining|showing|that|which|where)\b)[\w-]+\s+){1,7})"
        R"((?:in|inside|within|under)\s+(?:the\s+)?)", std::regex::icase);
    static const std::regex closes(
        R"(\s*(?:$|[.,;:!?)\n-]|(?:and|but|or|so|to|with|against|then|too|also|after|now|as|if|when|though|instead|)"
        R"(for|again|please|anyway|directly|in|because|shown\s+in|since|that|where|wherever|whenever|only|unless|except|myself|)"
        R"(once|until|from|using|via|under|inside|into|containing|holding|alone|unchanged|untouched|intact)\b))",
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
        if (list == ObjectList::Folders && m[4].matched) markFolder(name);
        out.push_back(std::move(name));
        rest = after;
        if (!matchesAtStart(after, am, next)) break;
        from = am.suffix().str();
        const bool alternatives = am[1].matched;
        const bool definite = am[2].matched;
        if (nextAction && matchesAtStart(from, am, *nextAction)) break;
        // "Fix the bug in a.py and the typo in b.py" shares one verb.
        // Don't extend it to another action such as "report the typo in b.py".
        if (list == ObjectList::Edits && !alternatives &&
            (matchesAtStart(from, am, nextProblem) || (definite && matchesAtStart(from, am, sharedObject)))) {
            if (firstShared && *firstShared == std::string::npos) *firstShared = out.size();
            from = am.suffix().str();
        }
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
    static const std::regex alone(
        R"(\s+(?:alone|unchanged|untouched|intact|read[- ]?only|as-is|as\s+(?:is|it\s+is|they\s+are))\b)", std::regex::icase);
    return alone;
}

struct Output {
    size_t at;
    std::string path;
};

// Where the message asks for output: "save the result to data/clean.csv" names data/clean.csv.
std::vector<Output> outputsNamed(const std::string& text, const std::vector<std::pair<size_t, size_t>>& bans) {
    static const std::regex produces = detail::longTextRegex(
        R"(\b(?:(save|store|put|place|goes?|belongs?)|(write|create|generate|output|dump)|)"
        R"(export|produce|download|convert|copy|move|rename|append|render)\b)",
        std::regex::icase);
    static const std::regex into = detail::longTextRegex(
        std::string(R"(\b(?:to|into|(as)|(in))\s+)") + kArticles, std::regex::icase);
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
    static const std::regex outputIs = detail::longTextRegex(
        R"(\boutput(?:\s+(?:file|path))?\s*(?::|=|is|should\s+be)\s+)", std::regex::icase);
    static const std::regex sentenceEnd = detail::longTextRegex(R"([.!?](?:\s|$)|\n)");
    std::vector<Output> out;
    const auto take = [&](size_t verb, size_t at) {
        const size_t before = out.size();
        std::string rest = text.substr(at, 1024);
        for (const auto& name : objectsNamed(rest)) {
            if (auto path = pathNamed(name, false); !path.empty()) out.push_back({verb, std::move(path)});
        }
        return out.size() > before;
    };
    for (std::sregex_iterator i(text.begin(), text.end(), produces), end; i != end; ++i) {
        const auto verb = static_cast<size_t>(i->position());
        if (insideAny(bans, verb) || forbids(lastClauseBefore(text, verb))) continue;
        const size_t from = verb + static_cast<size_t>(i->length());
        std::string window = text.substr(from, 160);
        std::smatch m;
        if (std::regex_search(window, m, sentenceEnd)) window.resize(static_cast<size_t>(m.position()));
        bool found = false;
        std::vector<size_t> inside;
        for (std::sregex_iterator p(window.begin(), window.end(), into); p != end; ++p) {
            const std::string before = window.substr(0, static_cast<size_t>(p->position()));
            const size_t at = from + static_cast<size_t>(p->position());
            if (forbids(lastClauseBefore(text, at))) continue;
            const size_t name = at + static_cast<size_t>(p->length());
            if ((*p)[2].matched) {
                if ((*i)[1].matched || ((*i)[2].matched && !std::regex_search(before, aboutWhatIsIn))) inside.push_back(name);
            } else if (!std::regex_search(before, (*p)[1].matched ? sameAs : refersTo)) {
                found = take(verb, name) || found;
            }
        }
        // "Save the rows in a.csv to b.csv" writes b.csv.
        if (!found) for (const size_t name : inside) take(verb, name);
    }
    for (std::sregex_iterator i(text.begin(), text.end(), outputIs), end; i != end; ++i) {
        const auto at = static_cast<size_t>(i->position());
        take(at, at + static_cast<size_t>(i->length()));
    }
    return out;
}

// "Write it to b.py" redirects the edit. "Write tests in test_a.py"
// asks for another deliverable while the original edit still stands.
bool savesEditedCopy(const std::smatch& save, const std::string& target, const std::vector<std::string>& inputs,
                     bool inferCopies) {
    const auto what = save.suffix().str();
    static const std::regex destination = detail::longTextRegex(
        R"((?:^|\s)(?:(to|into|as)|in|at|under|named|called)\s+)"
        R"((?:(?:(?:a|the)\s+)?(?:new\s+)?file\s+(?:(?:named|called)\s+)?)?[`'"]?$)", std::regex::icase);
    // Naming the contents of the output is different from guessing by the
    // path. "Save the rows to clean.csv" redirects the edit, even under -p.
    static const std::regex contents = detail::longTextRegex(
        R"(everything|(?:(?:all|the|these|those)\s+)?(?:(?:unique|remaining|valid|selected)\s+)?)"
        R"((?:rows?(?:\s+(?:with|without|where)\s+.{1,96})?|table|csv|tsv|spreadsheet))", std::regex::icase);
    static const std::string copy =
        R"(\b(?:cop(?:y|ies)|clone|duplicate)(?:\s+of\s+(?:it|them|the\s+(?:(?:original|input|source)(?:\s+file)?|file)))?)";
    static const std::regex copyOfInput(copy + "$", std::regex::icase);
    static const std::regex asCopy(R"([`'"]?\s+as\s+(?:[\w-]+\s+){0,3})" + copy + R"([.!?]?)", std::regex::icase);
    static const std::regex product = detail::longTextRegex(
        R"(it|them|this|that|the\s+fix(?:es)?|(?:the|this|that|my|your|its)\s+(?:final\s+)?(?:files?|scripts?)|)"
        R"((?:(?:a|an|the|these|those|my|your|its)\s+)?(?:(?:new|final)\s+)?(?:)"
        R"((?:[\w-]+ed|rewritten)\s+(?:version|file|script)|)"
        // These describe a separate part of the program. Treat other edits
        // ("simplified code", "patched version") as the requested result.
        R"((?!(?:shared|extracted|unused|duplicated|repeated|related|generated)\b)(?:[\w-]+ed|rewritten)\s+code|)"
        R"((?:clean|cleaned|converted|corrected|edited|fixed|filtered|modified|processed|revised|sorted|updated)\s+)"
        R"((?:[\w-]+\s+){0,2}[\w-]+|)"
        R"((?:results?|outputs?|cop(?:y|ies)|versions?|data|rows?|code|contents?)))", std::regex::icase);
    static const std::regex tests(
        R"(\b(?:tests?|specs?)(?:\s+(?:cases?|modules?|suites?|files?))?(?:\s+for\b|$))", std::regex::icase);
    static const std::regex changes(
        R"((?:(?:the|these|those|my|our|your|all)\s+)?(?:changes?|edits?|fix(?:es)?|patch|revisions?))",
        std::regex::icase);
    static const std::regex another(R"((?:an?|another|separate)\b(?!\s+(?:new\s+)?files?\b)\s+)", std::regex::icase);
    static const std::regex data(R"(\.(?:csv|tsv|xlsx?|ods|jsonl?|ndjson|parquet)$)", std::regex::icase);
    static const std::regex source(kSourceExtension + "$", std::regex::icase);
    static const std::regex documentation(R"(\.(?:mdx?|rst|txt)$)", std::regex::icase);
    const auto editsTests = [&] {
        return std::any_of(inputs.begin(), inputs.end(), [](const auto& input) {
            return matchesFileGroup(FileGroup::Tests, input);
        });
    };
    std::smatch m;
    bool savesChanges = false;
    const auto at = target.empty() ? std::string::npos : what.find(target);
    // "Create clean.csv as a corrected copy of the input" is explicit in either mode.
    if (at != std::string::npos && std::regex_match(what.cbegin() + at + target.size(), what.cend(), asCopy)) return true;
    const auto before = what.substr(0, at);
    // Keeping the old version is a second deliverable, not a destination
    // for the requested fix. An explicitly revised copy is still a redirect.
    static const std::regex backup = detail::longTextRegex(
        R"(^(?:(?:a|the)\s+)?(?:backup(?:\s+cop(?:y|ies))?|cop(?:y|ies)\s+of\s+(?:the\s+)?original(?:\s+file)?)\b)",
        std::regex::icase);
    if (target.empty() && std::regex_search(what, backup)) return false;
    // An unnamed destination still has an object. "Put the result in a new
    // file" redirects the edit, but "put the helper in a new file" doesn't.
    static const std::regex unnamed = detail::longTextRegex(
        std::string(R"((?:^|\s+)(?:only\s+)?(?:(?:in|into|to|as|on)\s+)?(?:only\s+)?(?:(?:an?|the)\s+)?)") +
            R"((?:(?:separate|new|another|other|different)\s+files?|)"
            R"((?:(?!(?:in|into|to|as|on|backup)\b)[\w-]+\s+){0,3})" +
            copy + R"()(?:\s+(?:(?:named|called)\s+.{1,512}|instead(?:\s+of\s+.{1,512})?|only))?[.!?]?$)",
        std::regex::icase);
    const bool redirected = std::regex_search(before, m, target.empty() ? unnamed : destination);
    if (target.empty() && !redirected) {
        // "A copy of the notes" can be a second item. Preserve the
        // restriction for a copy of the edit or an unspecified object.
        static const std::regex copyOf(R"(\bcop(?:y|ies)\s+of\s+(.{1,96}?)[.!?]?$)", std::regex::icase);
        if (!std::regex_search(what, m, copyOf)) return false;
        const auto object = m[1].str();
        return std::regex_match(object, product) || std::regex_match(object, changes);
    }
    // "Create b.json" names a second file. Under -p require an explicit
    // connection to the input, even when both files contain data.
    if (redirected || (!inferCopies && save[1].matched)) {
        const auto object = detail::trim(redirected ? m.prefix().str() : before);
        // An explicitly revised test can itself be the copy.
        if (std::regex_search(object, tests) && !editsTests()) return false;
        if ((object.empty() && redirected && (target.empty() || m[1].matched)) || std::regex_match(object, product) ||
            std::regex_search(object, copyOfInput)) return true;
        if (std::regex_match(object, contents) && std::any_of(inputs.begin(), inputs.end(), [](const auto& input) {
                return std::regex_search(input, data);
            })) return true;
        savesChanges = std::regex_match(object, changes);
        if (target.empty()) return savesChanges;
        // Where another deliverable goes is not enough to cancel the requested edit.
        if (!inferCopies && !savesChanges) return false;
    }
    if (matchesFileGroup(FileGroup::Tests, target) && !editsTests()) return false;

    // A sibling or the same name in a new folder suggests a copy. Data can change both folder and format.
    const auto normalized = [](std::string path) {
        std::replace(path.begin(), path.end(), '\\', '/');
        return std::filesystem::u8path(detail::lowerAscii(path)).lexically_normal();
    };
    const auto output = normalized(target);
    const bool exported = std::regex_search(target, data);
    const bool notes = std::regex_search(target, documentation);
    const bool newItem = matchesAtStart(what, m, another);
    return std::any_of(inputs.begin(), inputs.end(), [&](const auto& input) {
        if (pathNamed(input, false).empty()) return false;
        if (exported && std::regex_search(input, data)) return true;
        if (newItem || (notes && std::regex_search(input, source))) return false;
        const auto original = normalized(input);
        // "Save the changes" redirects the edit even for an unfamiliar file type.
        if (savesChanges && (!notes || original.extension() == output.extension())) return true;
        return original.parent_path() == output.parent_path() || original.filename() == output.filename();
    });
}

// "Leave the input file unchanged" still refers to the input after a request
// to fix it. Only "don't change anything else" exempts a requested edit.
struct InputFiles {
    std::set<std::string> names, edits;
    bool fixingProgram = false;
    bool readOnly(const std::string& path) const { return names.count(path) && !edits.count(path); }
};

// The capture distinguishes removing code from a file from adding examples from it.
const std::string kFileChange =
    R"((?:fix|correct|implement|simplify|optimize|clean\s+up|)"
    R"(make\s+(?:it|its|(?:the|this)\s+file)|edit|change|update|rewrite|refactor|modify|)"
    R"(add|(remove|delete|move)|replace|rename|format|reformat))";

const std::regex& withoutCopy() {
    static const std::regex pattern = detail::longTextRegex(
        R"(\s+without\s+(?:making|saving|creating|writing|keeping|using)\s+)"
        R"((?:an?\s+|any\s+)?(?:(?:backup\s+)?cop(?:y|ies)|duplicates?|(?:new|separate|different)\s+files?))"
        R"((?=[.!?]?(?:\s+otherwise)?\s*$))", std::regex::icase);
    return pattern;
}

const std::regex& separateTarget() {
    static const std::regex pattern(
        R"(\b(?:in|on|to|as)\s+(?:[\w-]+\s+){0,3}(?:cop(?:y|ies)|clone|duplicate)\b|)"
        R"(\b(?:cop(?:y|ies)|clone|duplicate|(?:new|another|other|different|separate)\s+files?))"
        R"((?=$|[.,;!?]|\s+(?:only|instead|of)\b))", std::regex::icase);
    return pattern;
}

const std::regex& fileFollowUp() {
    static const std::regex followUp = detail::longTextRegex(
        R"((?:\b(?:and|then|but)\s+|[.!?;,]\s+|\n)(?:then\s+)?)", std::regex::icase);
    return followUp;
}

// An execution step can have its own output. Track only the immediately
// preceding clause so "save the fix" and later redirects still protect the
// input. A .txt extension alone says nothing about what the user is saving.
bool savesRunOutput(const std::string& step, bool& ranCommand) {
    if (step.empty()) return false;  // ", and" leaves an empty clause.
    static const std::regex run = detail::longTextRegex(
        R"(^(?:please\s+)?(?:(?:re-?)?run|execute)\s+\S)", std::regex::icase);
    static const std::regex saveOutput = detail::longTextRegex(
        R"(^(?:please\s+)?(?:save|write|export|store|put)\s+(?:(?:the|its|their)\s+)?)"
        R"((?:test\s+)?(?:output|results|logs?|stdout|stderr)\s+(?:to|into|as|in|at|under)\b)", std::regex::icase);
    // A command may produce a copy instead of an in-place change. Keep
    // explicit restrictions visible to editDestination even for "output".
    static const std::regex restricted = detail::longTextRegex(
        R"(\b(?:instead\s+of|rather\s+than|without)\s+(?:[\w-]+\s+){0,2})"
        R"((?:edit|chang|modif|updat|touch|overwrit|replac)\w*\b|)"
        R"(\b(?:as|in|on|to|into)\s+(?:[\w-]+\s+){0,3}(?:cop(?:y|ies)|clone|duplicate)(?=$|[.!?](?:\s|$)|\s))",
        std::regex::icase);
    const bool output = ranCommand && std::regex_search(step, saveOutput) && !std::regex_search(step, restricted);
    ranCommand = std::regex_search(step, run);
    return output;
}

// A named destination, an unnamed copy (empty string), or no redirect.
// "Put the result in a separate file" moves the edit. Moving a helper or
// writing an additional report still leaves the edit in its original file.
std::optional<std::string> editDestination(const std::string& next, const std::vector<std::string>& targets,
                                           const std::vector<std::string>& names, bool inferCopies) {
    static const std::regex saveAs(
        R"((?:please\s+)?(?:only\s+)?(?:save|write|export|output|store|(create|produce|put))\s+)", std::regex::icase);
    static const std::regex additional(
        R"((?:please\s+)?[a-z][\w-]*\s+(?:(?:only|just|exclusively)\s+)?)", std::regex::icase);
    static const std::regex exclusive(
        R"(^(?:(only|just|exclusively)\s+)?(?:in|to|on|into|as)\s+)", std::regex::icase);
    std::smatch m;
    if (!targets.empty() && matchesAtStart(next, m, exclusive) && m[1].matched) {
        const auto rest = m.suffix().str();
        static const std::regex token(kPathToken);
        if (matchesAtStart(rest, m, token) &&
            pathNamed(m[1].matched ? m[1].str() : m[2].str(), false) == targets.front()) return targets.front();
    }
    if (!targets.empty() && matchesAtStart(next, m, saveAs)) {
        if (savesEditedCopy(m, targets.front(), names, inferCopies)) return targets.front();
        return std::nullopt;
    }
    // "Don't save a copy" negates the copy. "Save a copy instead of
    // editing the original" does not.
    if (!std::regex_search(next, m, separateTarget()) || forbids(m.prefix().str())) return std::nullopt;
    // "Fix the bug in a copy of it" explicitly locates the work in
    // the copy. "Save a copy of the original" just requests a backup.
    static const std::regex onCopy = detail::longTextRegex(
        std::string(R"(^(?:please\s+)?(?:work|apply|)") + kFileChange +
        R"()\s+[^.!?]{0,96}\b(?:in|on)\s+(?:a|the)\s+copy\s+of\s+(?:it|them|the\s+(?:input|original|source))\b)",
        std::regex::icase);
    // Testing or inspecting a copy is a separate task, even when
    // "it" refers to the file being fixed.
    static const std::regex inspect(R"(^(?:please\s+)?(?:review|inspect|test|check|validate|verify)\b)",
                                    std::regex::icase);
    if (std::regex_search(next, inspect)) return std::nullopt;
    if (std::regex_search(next, exclusive) || std::regex_search(next, onCopy) ||
        (matchesAtStart(next, m, additional) && savesEditedCopy(m, "", names, inferCopies))) return std::string{};
    return std::nullopt;
}

// A direct request to fix a.py can still send that fix elsewhere. Check
// all the instructions, including any after a separate deliverable.
bool redirectsEdit(const std::string& prior, const std::string& path, bool inferCopies) {
    static const std::regex token = detail::longTextRegex(kPathToken);
    std::sregex_iterator file(prior.begin(), prior.end(), token), end;
    for (; file != end; ++file) {
        if (pathNamed((*file)[1].matched ? (*file)[1].str() : (*file)[2].str(), false) == path) break;
    }
    if (file == end) return true;
    const std::vector<std::string> names{path};
    // A restriction can name several originals. Check the entire list
    // before splitting on "and" so the last file has the same protection.
    static const std::regex copiesOf(R"(\bcop(?:y|ies)\s+of\s+)", std::regex::icase);
    for (std::sregex_iterator i(prior.begin(), prior.end(), copiesOf); i != end; ++i) {
        auto rest = i->suffix().str();
        const auto files = objectsNamed(rest);
        if (files.size() < 2 || std::find(files.begin(), files.end(), path) == files.end()) continue;
        const auto at = static_cast<size_t>(i->position() + i->length());
        const auto instruction = detail::trim(lastClauseBefore(prior, at)) + " it";
        if (editDestination(instruction, {}, names, inferCopies)) return true;
    }
    // "Work only in a copy. Fix the bug in a.py." restricts the whole
    // task. A separate backup or a negated copy is still harmless.
    // Supply the object in "work only in a copy of a.py" without
    // interpreting the name itself as an instruction.
    // An iterator match's prefix starts at the previous token, often only
    // one space back. Include the instruction before the first mention.
    const auto prefix = prior.substr(0, static_cast<size_t>(file->position())) + "it";
    auto previous = prefix.cbegin();
    bool otherFile = false;
    for (std::sregex_token_iterator part(prefix.begin(), prefix.end(), fileFollowUp(), -1), last; part != last; ++part) {
        // A coordinated restriction belongs to the preceding file. A
        // sentence break starts a new instruction, and "a copy of <path>"
        // explicitly names this input even after a different one.
        if (std::any_of(previous, part->first, [](char c) {
                return c == '.' || c == ';' || c == '!' || c == '?' || c == '\n';
            })) otherFile = false;
        previous = part->second;
        const auto next = detail::trim(part->str());
        if (!pathsNamedIn(next).empty()) {
            otherFile = true;
            continue;
        }
        if (otherFile && part->second != prefix.cend()) continue;
        if (editDestination(next, {}, names, inferCopies)) return true;
    }
    const auto tail = file->suffix().str();
    bool ranCommand = false;
    for (std::sregex_token_iterator part(tail.begin(), tail.end(), fileFollowUp(), -1), last; part != last; ++part) {
        const auto next = detail::trim(part->str());
        if (savesRunOutput(next, ranCommand)) continue;
        const auto dest = editDestination(next, pathsNamedIn(next), names, inferCopies);
        if (dest && *dest != path) return true;
    }
    return false;
}

InputFiles inputFiles(const std::string& text, size_t ban, bool inferCopies) {
    static const std::regex modify = detail::longTextRegex(
        R"(\b(?:(?:can|could|would)\s+you\s+)?(?:please\s+)?(?:)" + kFileChange +
            R"(|(?:write|create)(?=\s+(?:(?:a|the|unit|regression|integration|new)\s+){0,3})"
            R"((?:(tests?)|(notes?|docs?|documentation))\b))\s+(?:only\s+)?)",
        std::regex::icase);
    static const std::regex inFile(
        R"((?:(?!(?:and|but|then|so)\b)[\w-]+\s+){1,8}(?:(from)|in|inside|under|within|(to))\s+(?:the\s+)?)",
        std::regex::icase);
    static const std::regex repair(R"(\b(?:fix|correct|edit|change|update|modify)\s+(?:only\s+)?$)", std::regex::icase);
    static const std::regex aboutProblem = detail::longTextRegex(
        R"(\b(?:(tests?|cases?)|(notes?|docs?|documentation)|examples?|reports?)\s+)"
        R"((?:for|about|on|covering|describing|explaining|showing)\b)", std::regex::icase);
    static const std::regex documentationFile = detail::longTextRegex(
        R"((?:^|[/\\])(?:readme|changelog|contributing|notes)(?:\.txt)?$|\.(?:mdx?|rst|adoc|asciidoc)$)",
        std::regex::icase);
    static const std::regex program(kSourceExtension + "$", std::regex::icase);
    InputFiles inputs;
    std::smatch m;
    for (std::sregex_iterator i(text.begin(), text.end(), modify), end; i != end; ++i) {
        if (!detail::trim(lastClauseBefore(text, static_cast<size_t>(i->position()))).empty()) continue;
        std::string rest = text.substr(static_cast<size_t>(i->position() + i->length()), 1024);
        bool testTarget = false, docTarget = false;
        if (matchesAtStart(rest, m, inFile)) {
            // "Add ... to" names a destination. With "in", check each path
            // separately: a test belongs in test_a.py, but the bug
            // it covers may be in a.py.
            const auto clause = m.str();
            std::smatch subject;
            if ((*i)[2].matched || (*i)[3].matched) {
                // "Write a test that reproduces X in ..." also names a test,
                // even when "for" does not immediately follow "test".
                testTarget = (*i)[2].matched;
                docTarget = (*i)[3].matched;
            } else if (!m[2].matched && std::regex_search(clause, subject, aboutProblem)) {
                testTarget = subject[1].matched;
                docTarget = subject[2].matched;
                if (!testTarget && !docTarget) continue;
            }
            // Removing or moving code from a.py edits it. Adding examples from it only reads it.
            if (m[1].matched && !(*i)[1].matched) continue;
            rest = m.suffix().str();
        }
        // Bind "only in copies" to the complete list after the edit
        // verb. An earlier read of the same path has a different tail.
        const auto list = std::regex_search(i->str(), repair) ? ObjectList::Edits : ObjectList::Paths;
        size_t firstShared = std::string::npos;
        const auto named = objectsNamed(rest, &modify, list, &firstShared);
        if (named.empty()) continue;
        const std::sregex_token_iterator first(rest.begin(), rest.end(), fileFollowUp(), -1), last;
        const auto suffix = first == last ? std::string{} : detail::trim(first->str());
        const auto targets = pathsNamedIn(suffix);
        const auto dest = editDestination(suffix, targets, named, inferCopies);
        // "and the typo in b.py only in a copy of b.py" names the
        // second edit again. Without that name, keep both originals.
        static const std::regex onlyCopy(R"(^only\s+(?:in|on)\s+(?:a|the)\s+copy\s+of\s+)", std::regex::icase);
        const bool lastOnly = firstShared < named.size() && firstShared + 1 == named.size() &&
                              targets.size() == 1 && targets.front() == pathNamed(named.back(), false) &&
                              std::regex_search(suffix, onlyCopy);
        bool foundTarget = false;
        for (size_t j = 0; j < named.size(); ++j) {
            // After "fix the test for X in test_a.py", "and the bug in a.py"
            // is a new edit. A list of source references grants no such edit.
            if (j == firstShared && foundTarget) testTarget = docTarget = false;
            auto path = pathNamed(named[j], false);
            if (path.empty()) continue;
            if (testTarget && (!matchesFileGroup(FileGroup::Tests, path) || !std::regex_search(path, program))) continue;
            if (docTarget && !std::regex_search(path, documentationFile)) continue;
            foundTarget = true;
            if (!dest || *dest == path || (lastOnly && j < firstShared && path != targets.front())) {
                inputs.edits.insert(std::move(path));
            }
        }
    }

    static const std::regex source = detail::longTextRegex(
        std::string(R"(\b(?:read|load|open|inspect|check|compare|review|analyze|summarize|look\s+at|using|use|)"
                    R"((?:find|identify|look\s+for)\s+(?:(?:any|the|all)\s+)?(?:bugs?|errors?|issues?|problems?)\s+in|)"
                    R"(copy|from|(save)|(convert)|(against)|there(?:'s|\s+is)\s+(?:\w+\s+){1,4}in)\s+)") +
            kArticles, std::regex::icase);
    static const std::regex destination(R"(\s+(?:to|as|into)\b)", std::regex::icase);
    static const std::regex with(R"(\s+(?:with|against)\s+)", std::regex::icase);
    static const std::regex investigate(R"((?:find|identify|locate|diagnose|look\s+for)\b)", std::regex::icase);
    // With several inputs, "it" or "only the first" does not authorize changing them all.
    static const std::regex oneInput(
        R"(\b(?:it|its|this|one|first|second|third|last|former|latter|either|single)\b)"
        R"(|\bthat\b(?=\s*(?:$|[.,;!?])|\s+(?:file|module|script|document|input|source)\b))"
        R"(|\b(?:only|just)\b(?!\s+(?:(?:the|any|all)\s+)?(?:bugs?|errors?|issues?|problems?|typos?)\b))",
        std::regex::icase);
    for (std::sregex_iterator i(text.begin(), text.end(), source), end; i != end; ++i) {
        const auto from = static_cast<size_t>(i->position() + i->length());
        std::string tail = text.substr(from, from < ban ? ban - from : std::string::npos);
        auto names = objectsNamed(tail, &modify);
        if ((*i)[1].matched && !matchesAtStart(tail, m, destination)) continue;
        const bool comparison = matchesAtStart(tail, m, with);
        if (comparison) {
            tail = m.suffix().str();
            for (auto& name : objectsNamed(tail, &modify)) names.push_back(std::move(name));
        }
        // "Find the bugs and fix them" can refer back to a list of inputs.
        // Another file, a comparison baseline or a separate task ends that reference.
        bool inPlace = (*i)[2].matched && pathsNamedIn(tail).empty();
        bool programTask = false;
        std::string output;
        if (!names.empty() && !comparison && !(*i)[3].matched) {
            for (std::sregex_token_iterator part(tail.begin(), tail.end(), fileFollowUp(), -1), last; part != last; ++part) {
                auto task = detail::trim(part->str());
                // "Fix it without making a copy" asks for an in-place edit.
                // Keep earlier restrictions, including "in a copy", intact.
                if (std::regex_search(task, m, withoutCopy())) task.resize(static_cast<size_t>(m.position()));
                if (!pathsNamedIn(task).empty() || std::regex_search(task, separateTarget()) || forbids(task)) break;
                if (part->first == tail.begin() || task.empty()) continue;
                // Only treat a source program as separate from its input data
                // when the task changes code or behavior. "Fix the typo" alone
                // still leaves the named file protected.
                static const std::regex feature(
                    R"(^(?:support|handle|improve|implement|accept|reject|make\s+(?:the|this)\s+(?:output|program|script))\s+)", std::regex::icase);
                // The requested edit itself supplies the evidence. Do not
                // require a particular feature name ("logging", a flag, etc.).
                // A text correction or data cleanup can still be about the
                // file as input. "Fix the formatting bug" changes behavior.
                static const std::regex textEdit = detail::longTextRegex(
                    R"(^(?:(?:please|only)\s+)*(?:(?:format|reformat)\b|)"
                    R"((?:fix|correct|edit|change|update|remove|clean\s+up)\s+)"
                    R"((?:(?:[\w-]+\s+){0,3}(?:typos?|misspellings?|spelling|grammar|punctuation|formatting)|)"
                    R"((?:(?!(?:bugs?|crash(?:es)?|failures?|errors?|issues?|problems?|exceptions?)\b)[\w-]+\s+){0,3})"
                    R"((?:dates?|rows?|values?|data))\b)"
                    R"((?!\s+(?:bugs?|issues?|logic|handling|parsing)\b)))", std::regex::icase);
                const bool codeChange = !std::regex_search(task, textEdit);
                // "Write tests for it" describes a separate output. It
                // cannot turn an earlier input into an in-place edit.
                if ((matchesAtStart(task, m, modify) && !m[2].matched && !m[3].matched) ||
                    (codeChange && matchesAtStart(task, m, feature) && names.size() == 1 &&
                     std::regex_search(names.front(), program))) {
                    if (names.size() > 1 && std::regex_search(task, oneInput)) break;
                    inPlace = true;
                    programTask = codeChange;
                    // "Fix the dates, sort the rows and write clean.csv" edits a copy.
                    // A separate report or an explicit in-place edit doesn't redirect the edit.
                    if (std::regex_search(task, inPlaceModifier())) break;
                    bool ranCommand = false;
                    while (++part != last) {
                        const auto next = detail::trim(part->str());
                        if (savesRunOutput(next, ranCommand)) continue;
                        const auto targets = pathsNamedIn(next);
                        if (auto dest = editDestination(next, targets, names, inferCopies)) {
                            output = *dest;
                            inPlace = !output.empty();
                        } else if (targets.empty() || ranCommand) {
                            continue;
                        }
                        break;
                    }
                    break;
                }
                if (!matchesAtStart(task, m, investigate)) break;
            }
        }
        for (const auto& name : names) {
            auto path = pathNamed(name, false);
            if (path.empty()) continue;
            // Saving to one of several inputs leaves the others read-only.
            if (inPlace && (output.empty() || output == path)) {
                inputs.edits.insert(path);
                if (programTask && std::regex_search(path, program)) inputs.fixingProgram = true;
            }
            inputs.names.insert(std::move(path));
        }
    }
    return inputs;
}

}  // namespace

bool matchesFileGroup(FileGroup group, const std::string& relativePath) {
    static const std::regex testFile = detail::longTextRegex(
        R"((?:^|[/\\])(?:tests?|specs?|__tests__)[/\\]|(?:^|[/\\_.-])(?:tests?|spec|conftest)[_.])", std::regex::icase);
    static const std::regex configFile = detail::longTextRegex(
        R"((?:^|[/\\_.-])(?:config|configuration|settings)(?:[_.-][^/\\]*)?$)", std::regex::icase);
    if (group == FileGroup::Tests) return std::regex_search(relativePath, testFile);
    return group == FileGroup::Config && std::regex_search(relativePath, configFile);
}

// A single output redirect can preserve an existing log. Use the shell's
// parsed operator and destination. A second command or output is a different request.
bool appendsToLog(const ShellJudgement& judged) {
    if (judged.compound || judged.unlisted || judged.commands.size() != 1 ||
        judged.writes.paths.size() != 1 || !judged.writes.into.empty() || !judged.writes.made.empty()) return false;
    const auto& part = judged.commands.front();
    if (!part.appendRedirect || part.expands || part.braces || part.words.empty()) return false;
    const auto& words = part.words;
    if (words[0] == "echo" || words[0] == "printf") return judged.opaque.empty();
    // Test code has unknown effects. We can still identify the destination
    // of its output. This leaves the shell judgement and approval intact.
    const size_t runner = words.size() >= 3 && (words[0] == "python" || words[0] == "python3") &&
                          words[1] == "-m" ? 2 : 0;
    if (words[runner] != "pytest") return false;
    // Allow test selectors and verbosity switches. Options that produce
    // files of their own need a separate check of those destinations.
    return std::all_of(words.begin() + runner + 1, words.end(), [](const std::string& arg) {
        return arg == "-q" || arg == "-v" || arg == "-vv" || arg == "--quiet" || arg == "--verbose" ||
               (!arg.empty() && arg.front() != '-' && arg.front() != '@');
    });
}

// "Append to log.md. Don't overwrite log.md." limits the operation.
// A separate ban, a list of verbs or a request for a copy still protects the original.
static LimitedEdit limitedEdit(const std::string& text, size_t at, const std::string& opening,
                               const std::string& path, bool inferCopies, LimitedEdit intent) {
    static const std::regex preserve(
        R"(\b(?:not|don'?t|never|avoid|without|mustn't|shouldn't)(?:\*\*)?\s+(?:overwrit|rewrit)(?:e|ing)\s+)"
        R"((?:(?:the|my|our)\s+)?(?:file\s+)?(?:\*\*)?$)", std::regex::icase);
    if (!std::regex_search(opening, preserve)) return LimitedEdit::None;
    // The change may follow the restriction. Only the shorthand for a
    // preceding sentence needs a nonempty prefix.
    const auto end = at ? text.find_last_not_of(" \t\r\n.,;:!", at - 1) : std::string::npos;
    const std::string prior = end == std::string::npos ? "" : sentenceBefore(text, end + 1);
    static const std::regex requested(
        std::string(R"(\s*(?:please\s+)?(?:(append|add)\s+(?:[^.;!?\n]{1,80}\s+)?to|)") +
        R"(edit|update|modify|patch|fix(?:\s+(?:the\s+)?(?:bug|typo)\s+in)?)\s+(?:the\s+)?(?:file\s+)?)" +
        kPathToken + R"(\s*)", std::regex::icase);
    std::smatch m;
    // The output and change requests already handle introductions and
    // trailing instructions, e.g. "Update a.py to handle empty input".
    const bool direct = std::regex_match(prior, m, requested) &&
                        pathNamed(m[2].matched ? m[2].str() : m[3].str(), false) == path;
    if ((!direct && intent == LimitedEdit::None) || redirectsEdit(text, path, inferCopies)) return LimitedEdit::None;
    if (intent == LimitedEdit::Append) return intent;
    if (direct && m[1].matched) {
        return detail::lowerAscii(m[1].str()) == "add" ? LimitedEdit::Insert : LimitedEdit::Append;
    }
    return intent == LimitedEdit::None ? LimitedEdit::Partial : intent;
}

std::vector<OffLimits> offLimitsPaths(const std::string& request, bool inferCopies) {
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
    // Group 1: "leave" or "keep". Groups 2 and 3: "else" and "other files".
    static const std::regex ban = detail::longTextRegex(
        R"((?:(?:)" + opens +
            R"((?:do\s+(?:\*\*)?not|don'?t|never|avoid|I\s+(?:do\s+not|don'?t)\s+want\s+you\s+to|)"
            R"(you\s+(?:(?:must|should|may)\s+not|mustn't|shouldn't)|you(?:'re|\s+are)\s+not\s+(?:allowed\s+)?to|)"
            R"((?:make|be)\s+sure\s+(?:you\s+(?:don't|do\s+not)|not\s+to))|\bwithout)(?:\*\*)?,?\s+(?:(?:you\s+)?(?:ever|even|dare)\s+)?)"
            R"((?:(?:(?:)" + change + "|" + other + ")" + orElse + "){0,3}" + change +
            "(?:" + orElse + "(?:" + change + "|" + other + R"()){0,3})|)" +
            opens + R"((leave|keep))(?:\*\*)?\s+)"
            R"((?:(?:(?:anything|(?:any(?:\s+of\s+the)?\s+|the\s+)?(?:files?|tests?|code))\s+(else\s+)?|)"
            R"((?:(?:any|the|all)\s+)?(other\s+files?\s+))(?:in|inside|under|within|to|from)\s+)?)"
            R"((?:(?:the|my|our)\s+)?(?:(?:file|folder|directory)\s+)?(?:\*\*)?)",
        std::regex::icase);
    static const std::regex token(std::string(kPathToken) + R"((\s+(?:folder|directory)\b|\s+file\b)?)",
                                  std::regex::icase);
    static const std::regex next(R"(\s*(?:,\s*(?:(?:and|or)\s+)?|(?:and|or)\s+)(?:the\s+)?)", std::regex::icase);
    // What may follow the name: "don't change the setup.py version" is about something else.
    static const std::regex closes(
        R"(\s*(?:$|[.,;:!?)*\n-]|(?:and|or|but|at\s+all|itself|please|except|other|apart|besides|aside|while|)"
        R"(even|because|since|as\s+(?:they|it)|in\s+any\s+way|under\s+any|no\s+matter|for\s+any|whatever|ever|again|anymore|)"
        R"(when|during|alone|unchanged|untouched|intact|read[- ]?only|as-is|as\s+is)\b))",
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
        R"(\b(?:except|other\s+than|apart\s+from|besides|aside\s+from)\b)", std::regex::icase);
    static const std::regex addingAllowed = detail::longTextRegex(
        R"(\b(?:but|though|although|however)\b[^.!?\n]{0,40}\b(?:you\s+(?:can|may)|feel\s+free\s+to)\s+(?:still\s+|also\s+)?)"
        R"((?:add|create|change|edit|modify|update)\s+(?:(?:some|any|a|the|new|more|missing)\s+){0,3}(?:tests?|ones?|files?|them|it|cases?|fixtures?)\b)",
        std::regex::icase);
    static const std::regex namedAllowed = detail::longTextRegex(
        R"(\b(?:but|though|although|however|only)\b)", std::regex::icase);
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
    std::vector<std::string> requested;
    // Naming an edit in a question ("show me how to update a.py")
    // doesn't ask for it. Only a direct instruction can qualify a ban.
    static const std::regex directive = detail::longTextRegex(
        opens + R"((?:(?:can|could|would)\s+you\s+(?:please\s+)?|)"
                R"(you\s+should\s+|i\s+need\s+to\s+|)"
                R"((?:i\s+(?:need|want|would\s+like)|i'd\s+like)\s+you\s+to\s+)?$)", std::regex::icase);
    std::map<std::string, LimitedEdit> intents;
    const auto requestChange = [&](size_t at, const std::string& path) {
        requested.push_back(path);
        if (!std::regex_search(text.cbegin(), text.cbegin() + at, directive)) return;
        const auto verb = detail::lowerAscii(text.substr(at, 6));
        const auto how = verb == "append" ? LimitedEdit::Append :
                         verb.compare(0, 3, "add") == 0 ? LimitedEdit::Insert : LimitedEdit::Partial;
        // A specific request to append constrains an earlier "save".
        auto found = intents.emplace(path, how).first;
        if (how == LimitedEdit::Append) found->second = how;
    };
    const auto outputs = outputsNamed(text, bans);
    for (const auto& output : outputs) requestChange(output.at, output.path);
    for (std::sregex_iterator i(text.begin(), text.end(), changeRequest()), end; i != end; ++i) {
        if (insideAny(bans, static_cast<size_t>(i->position())) ||
            forbids(lastClauseBefore(text, static_cast<size_t>(i->position())))) continue;
        std::string rest = text.substr(static_cast<size_t>(i->position() + i->length()), 1024);
        for (const auto& name : objectsNamed(rest)) {
            if (auto path = pathNamed(name, false); !path.empty()) requestChange(static_cast<size_t>(i->position()), path);
        }
    }

    // "Save to log.md. Append to it." narrows the preceding destination
    // regardless of where the restriction appears. A named append to a
    // different file already has its own intent. Never grant a new edit.
    static const std::regex appendInstead = detail::longTextRegex(
        R"([,;.!?\n]\s*(?:please\s+)?append(?:\s+(?:[^,;.!?\n]{1,80}\s+)?(?:to\s+it|there))?)"
        R"((?:\s+(?:instead|only))?(?=\s*(?:[,;.!?]|\n|$)))", std::regex::icase);
    std::set<std::string> appendOnly;
    for (std::sregex_iterator i(text.begin(), text.end(), appendInstead), end; i != end; ++i) {
        const auto paths = pathsNamedIn(clauseBefore(text, static_cast<size_t>(i->position())));
        if (!paths.empty()) appendOnly.insert(paths.back());
    }

    // Only an approval about editing applies here. For "when I approve",
    // check the adjacent action, so "push when I approve" leaves edits alone.
    const auto& edit = kEditAction;
    static const std::regex approval = detail::longTextRegex(
        R"(\b(?:(?:please|kindly)\s+)?(?:(?:ask(?:\s+me|\s+for\s+my\s+(?:approval|permission))?|check\s+with\s+me|get\s+my\s+(?:approval|permission))\s+)"
        R"((?:first\b|before\s+(?:you\s+)?)" + edit + R"()|)"
        R"(wait\s+for\s+my\s+(?:approval|permission|confirmation)(?=\s*[,.;!?]|\s*$|\s+(?:to|before)\s+(?:you\s+)?)" + edit + R"()|)"
        R"(((?:once|after|when|until)\s+(?:approved\s+by\s+me|(approved)|I\s+(?:confirm|approve))"
        R"((?:\s+(?:it|(?:the|this)\s+(?:change|edit|patch|fix|diff)))?|(?:you\s+)?(?:get|have)\s+my\s+(?:approval|permission))))"
        R"((?=\s*[,.;!?]|\s*$)))", std::regex::icase);
    static const std::string applyPatch = R"(apply\s+(?:it|the\s+(?:patch|fix|change)))";
    static const std::regex applyProposal(R"(\s*(?:please\s+)?)" + applyPatch + R"((?:\s+only)?\s*)", std::regex::icase);
    // A new line is itself a clause boundary. Match only indentation
    // after it so a blank paragraph is scanned once.
    static const std::regex noApply = detail::longTextRegex(
        R"((?:^|[.,;!?\n][^\S\n]*|\bbut\s+)(?:please\s+)?(?:do\s+not|don'?t|never)\s+)" +
            applyPatch + R"((?:\s+yet)?(?=\s*[,.;!?]|\s*$|\s+until\b))",
        std::regex::icase);
    static const std::regex afterApproval(
        R"((?:,\s*(?:then\s+)?|before\s+(?:you\s+)?|to\s+)(?:please\s+)?)" + edit, std::regex::icase);
    static const std::regex beforeApproval = detail::longTextRegex(edit, std::regex::icase);
    std::vector<OffLimits> out;
    for (const auto* rule : {&approval, &noApply}) {
        for (std::sregex_iterator i(text.begin(), text.end(), *rule), end; i != end; ++i) {
            // Prefer the file in "ask before editing a.py". Otherwise "it"
            // refers to the preceding proposal, not a separate output file.
            auto at = static_cast<size_t>(i->position());
            std::vector<std::string> paths;
            static const std::regex applying(R"(\bapply(?:ing)?\b)", std::regex::icase);
            bool appliesPatch = rule == &noApply || std::regex_search(i->str(), applying);
            if (rule == &approval) {
                std::string after = detail::trim(i->suffix().str());
                std::smatch lead;
                if (matchesAtStart(after, lead, afterApproval)) {
                    appliesPatch = std::regex_search(lead.str(), applying);
                    after = detail::trim(lead.suffix().str());
                } else if ((*i)[1].matched) {
                    // Keep "edit a.py and b.py" and "edit a.py, but only"
                    // together. A new action ("and push") ends that edit.
                    const auto sentence = sentenceBefore(text, at);
                    if (!std::regex_search(sentence, beforeApproval)) continue;
                    auto clause = detail::trim(lastClauseBefore(text, at));
                    if (!std::regex_search(clause, beforeApproval)) {
                        static const std::regex only(R"((?:only|just)?)", std::regex::icase);
                        if (!std::regex_match(clause, only) &&
                            (!std::regex_match(clause, lead, token) ||
                             pathNamed(lead[1].matched ? lead[1].str() : lead[2].str(), false).empty())) continue;
                    }
                    if (forbids(clause)) {
                        if (pathsNamedIn(sentence).empty()) continue;
                    } else if (std::regex_match(sentence, applyProposal)) {
                        // "Apply it once approved" refers to the preceding proposal.
                        at -= sentence.size();
                        appliesPatch = true;
                    } else if ((*i)[2].matched) {
                        // "Edit a.py once approved" delays the edit. In "edit a.py to
                        // send the invoice once approved" the condition belongs to the feature.
                        const auto files = pathsNamedIn(clause);
                        if (!files.empty()) {
                            const auto& file = files.back();
                            const auto tail = clause.substr(clause.rfind(file) + file.size());
                            // The verb after "to" describes behavior unless it asks for an edit.
                            static const std::regex feature = detail::longTextRegex(
                                std::string(R"([`'"]?\s+(?:to\s+(?!)") + edit + "|" + kFileChange +
                                    R"(\b|make\b)|where\s+)[\w-]+(?:\s+[\w'"-]+){1,8})",
                                std::regex::icase);
                            static const std::regex limited(R"(\b(?:only|just)$)", std::regex::icase);
                            if (std::regex_match(tail, feature) && !std::regex_search(tail, limited)) continue;
                        }
                    }
                }
                // "In place" says how to edit, without naming a different file.
                if (std::regex_search(after, lead, inPlaceModifier())) after = lead.prefix().str();
                // Include the object of "changing the timeout in b.py",
                // without taking a path from the next instruction.
                static const std::regex inFile(
                    R"((?:(?!(?:and|but|then|so)\b)[\w-]+\s+){0,6}(?:in|inside|under|within|of|to)\s+(?:the\s+)?)",
                    std::regex::icase);
                const auto target = matchesAtStart(after, lead, inFile) ? lead.suffix().str() : after;
                auto object = target;
                for (const auto& name : objectsNamed(object)) {
                    if (auto path = pathNamed(name, false); !path.empty()) paths.push_back(std::move(path));
                }
                // A file group is its own target, even when the previous sentence
                // asks to fix one specific file. Never attach it to that file.
                static const std::string endOfObject = R"((?=\s*(?:$|[.,;!?]|(?:and|then|but)\b)))";
                static const std::regex group(
                    R"((?:(?:any|the|my|our|all)\s+)?(?:(?:unit\s+)?(test\s+files?|tests)|config(?:uration)?\s+files?))" +
                        endOfObject, std::regex::icase);
                if (paths.empty() && matchesAtStart(after, lead, group)) {
                    if (lead[1].matched) out.push_back({"tests", {}, true, FileGroup::Tests});
                    else out.push_back({"config", {}, true, FileGroup::Config});
                    continue;
                }
                static const std::regex outside(
                    R"((?:(?:any|the|all)\s+)?(?:files?|anything)\s+outside\s+(?:of\s+)?)" +
                        std::string(kPathToken) + endOfObject, std::regex::icase);
                if (matchesAtStart(after, lead, outside)) {
                    auto path = pathNamed(lead[1].matched ? lead[1].str() : lead[2].str(), false);
                    if (!path.empty()) out.push_back({".", {path}, true});
                    continue;
                }
                // Only refer back for an unqualified edit or the proposal itself.
                static const std::regex implicit(
                    R"((?:it|them|anything|this|that|(?:its|their)\s+contents?|)"
                    R"((?:(?:any|the|my|our|your|these|those|this|that|proposed|suggested)\s+){0,3})"
                    R"((?:changes?|edits?|patch(?:es)?|fix(?:es)?|diff|files?|code|original))?)" +
                        endOfObject, std::regex::icase);
                if (paths.empty() && !matchesAtStart(target, lead, implicit)) continue;
            }
            if (paths.empty() && at) {
                // "Save the patch as fix.diff. Don't apply it." refers to
                // the proposed change, even with a separate save request.
                size_t start = at;
                for (int pass = 0; pass < 2 && start; ++pass) {
                    const auto last = text.find_last_not_of(" \r\n\t.,;!?", start - 1);
                    if (last == std::string::npos) break;
                    const auto prior = sentenceBefore(text, last + 1);
                    start = last + 1 - prior.size();
                    paths = pathsNamedIn(prior);
                    if (paths.empty() || !appliesPatch) break;
                    const auto saved = [&](const std::string& path) {
                        return std::any_of(outputs.begin(), outputs.end(), [&](const auto& output) {
                            return output.at >= start && output.at <= last && output.path == path;
                        });
                    };
                    paths.erase(std::remove_if(paths.begin(), paths.end(), saved), paths.end());
                    if (!paths.empty()) break;
                }
            }
            for (auto& path : paths) out.push_back({std::move(path), {}, rule == &approval});
        }
    }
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
        static const std::regex inputFile(R"(input\s+file(?=\s))", std::regex::icase);
        if ((*i)[1].matched && matchesAtStart(rest, m, inputFile)) {
            const auto inputs = inputFiles(text.substr(0, at), at, inferCopies);
            // When fixing a parser, its input is a different file. A named
            // prohibition below still protects the parser itself.
            if (inputs.names.size() != 1 || inputs.fixingProgram) continue;
            named.push_back(*inputs.names.begin());
            rest = m.suffix().str();
        }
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
            const bool firmFor = folder || path.back() == '/' || path.back() == '\\' || matchesFileGroup(FileGroup::Tests, path);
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
        // "Keep a.py unchanged otherwise" preserves an edit requested for
        // a.py. It never grants an edit of a different or read-only file.
        if ((*i)[1].matched) {
            static const std::regex otherwiseFirst(R"(^\s*otherwise\s*,?\s*$)", std::regex::icase);
            static const std::regex otherwiseLast(R"(^\s*(?:unchanged|untouched|intact)\s+otherwise\b)", std::regex::icase);
            static const std::regex unchanged(R"(^\s*(?:unchanged|untouched|intact)\b)", std::regex::icase);
            if ((std::regex_match(lead, otherwiseFirst) && std::regex_search(rest, unchanged)) ||
                std::regex_search(rest, otherwiseLast)) {
                const auto prior = text.substr(0, at);
                const auto inputs = inputFiles(prior, at, inferCopies);
                named.erase(std::remove_if(named.begin(), named.end(), [&](const std::string& path) {
                    return inputs.edits.count(path) && !redirectsEdit(prior, path, inferCopies);
                }), named.end());
                if (named.empty()) continue;
            }
        }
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
        // An earlier edit cannot exempt the very file the user has put
        // off limits. Keep other files in the folder and any explicit
        // exceptions listed below.
        allowed.erase(std::remove_if(allowed.begin(), allowed.end(), [&](const auto& path) {
            return std::find(named.begin(), named.end(), path) != named.end();
        }), allowed.end());
        bool vague = false;
        for (const std::string& part : {lead, sentence}) {
            if (std::regex_search(part, m, exception)) {
                const auto excepted = pathsNamedIn(m.suffix().str());
                vague = vague || excepted.empty();
                allowed.insert(allowed.end(), excepted.begin(), excepted.end());
            } else if (std::regex_search(part, m, namedAllowed)) {
                const auto excepted = pathsNamedIn(m.suffix().str());
                allowed.insert(allowed.end(), excepted.begin(), excepted.end());
            }
        }
        if (vague) continue;
        if ((*i)[2].matched || (*i)[3].matched) {
            // "Anything else" exempts the named files. Ask before changing
            // an input, without trying to enumerate every possible edit verb.
            auto mentioned = pathsNamedIn(text);
            auto other = [&](const auto& path) {
                return std::find(named.begin(), named.end(), path) == named.end();
            };
            if (std::none_of(mentioned.begin(), mentioned.end(), other)) continue;
            const auto inputs = inputFiles(text, at, inferCopies);
            auto exceptions = allowed;
            for (const auto& path : mentioned) {
                if (!other(path) || std::find(allowed.begin(), allowed.end(), path) != allowed.end()) continue;
                if (!inputs.readOnly(path)) exceptions.push_back(path);
                allowed.push_back(path);
            }
            if (allowed.size() != exceptions.size()) {
                for (const auto& path : named) out.push_back({path, exceptions, /*ask=*/true});
            }
        }
        for (auto& path : named) {
            const auto found = intents.find(path);
            const auto intent = found == intents.end() ? LimitedEdit::None : found->second;
            auto edit = limitedEdit(text, at, opening, path, inferCopies, intent);
            if (edit != LimitedEdit::None && appendOnly.count(path)) edit = LimitedEdit::Append;
            out.push_back({std::move(path), allowed, false, FileGroup::Named, edit});
        }
    }
    return out;
}

Permission permittedChanges(const std::string& message) {
    if (message.empty() || message.size() > 16384) return {};
    const std::string text = ownWords(message);
    static const std::string object = std::string(kArticles) + kNamedObject;
    static const std::regex isFree = detail::longTextRegex(
        kNamedObject +
            R"(\s+(?:(?:can|may)\s+(?:now\s+|also\s+)?be\s+(?:changed|edited|modified|updated|rewritten))"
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
    static const std::regex fixes = detail::longTextRegex(
        std::string(R"(\bfix(?:\s+up)?\s+(?:(?:(?:any|the|all|some)\s+)?(?:files?|tests?|code)\s+(?:in|inside|under|within)\s+)?)") +
            kArticles, std::regex::icase);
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
    static const std::regex condition = detail::longTextRegex(
        R"(\b(?:if|before|unless|until|when|whenever|whether|once|after|how\s+to|(?:tried|trying|about|going|wanted|started)\s+to)\b)",
        std::regex::icase);
    static const std::regex someoneElse = detail::longTextRegex(
        R"(\b(?:I|we'll|we're|they|he|she|let\s+me)\b)", std::regex::icase);
    static const std::regex toGaia = detail::longTextRegex(R"(\b(?:you|ok|okay|fine|allowed)\b)", std::regex::icase);
    static const std::regex question(
        R"(\W*(?:did|does|do\s+(?:you|we|I|they)|is|are|was|were|should|why|how|what|who|has|have|would\s+it)\b)",
        std::regex::icase);
    static const std::regex later(R"(\s*,?\s*(?:myself|(?:only\s+)?(?:after|once|when|if|until)\s+(?:I|we|they))\b)",
                                  std::regex::icase);
    static const std::regex unlessNeeded(
        R"(\s*,?\s*unless\s+(?:you|it|needed|necessary|absolutely|really)\b)", std::regex::icase);

    // Not a ban, a question, a condition, or something the user or someone else will do.
    const auto granted = [&](size_t at, const std::string& after) {
        const std::string clause = lastClauseBefore(text, at);
        std::smatch m;
        if (matchesAtStart(after, m, later)) return false;
        if (forbids(clause)) return matchesAtStart(after, m, unlessNeeded);
        return !std::regex_search(clause, condition) && !matchesAtStart(clause, m, question) &&
               (!std::regex_search(clause, someoneElse) || std::regex_search(clause, toGaia));
    };

    const auto folderBefore = [&](size_t at) {
        if (!at || at > text.size()) return false;
        const auto last = text.find_last_not_of(" \t\r\n", at - 1);
        if (last == std::string::npos || last == at - 1) return false;
        const auto from = text.find_last_of(" \t\r\n", last) + 1;
        const auto word = detail::lowerAscii(text.substr(from, last + 1 - from));
        return word == "folder" || word == "directory";
    };
    Permission out;
    for (const std::regex* verb : {&changeRequest(), &fixes}) {
        for (std::sregex_iterator i(text.begin(), text.end(), *verb), end; i != end; ++i) {
            std::string rest = text.substr(static_cast<size_t>(i->position() + i->length()), 1024);
            auto names = objectsNamed(rest, nullptr, ObjectList::Folders);
            if (names.empty() || !granted(static_cast<size_t>(i->position()), rest)) continue;
            // "Fix the failing tests", like "the tests fail, fix them", can mean the code they check.
            if (verb == &fixes && detail::lowerAscii(i->str()).find("failing") != std::string::npos) continue;
            if (folderBefore(static_cast<size_t>(i->position() + i->length()))) markFolder(names.front());
            out.names.insert(out.names.end(), names.begin(), names.end());
        }
    }
    for (const auto& output : outputsNamed(text, {})) {
        if (granted(output.at, "")) out.names.push_back(output.path);
    }
    // "The tests are wrong, update them": what the clause before it names.
    for (std::sregex_iterator i(text.begin(), text.end(), pronoun), end; i != end; ++i) {
        const auto at = static_cast<size_t>(i->position());
        if (!granted(at, text.substr(at + static_cast<size_t>(i->length()), 64))) continue;
        const size_t from = at > 400 ? at - 400 : 0;
        const std::string before = text.substr(from, at - from) + " ";
        std::vector<std::string> clauses(std::sregex_token_iterator(before.begin(), before.end(), clauseEnd, -1),
                                         std::sregex_token_iterator{});
        clauses.pop_back();  // the pronoun's own
        while (!clauses.empty() && clauses.back().find_first_not_of(" \t") == std::string::npos) clauses.pop_back();
        if (clauses.empty() || std::regex_search(clauses.back(), bans) ||
            ((*i)[1].matched && std::regex_search(clauses.back(), fails))) continue;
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
            if (!granted(at, text.substr(at + static_cast<size_t>(i->length()), 64))) continue;
            if (form == &anything) {
                out.everything = true;
                continue;
            }
            std::string name = (*i)[1].matched ? (*i)[1].str() : (*i)[2].str();
            name.resize(name.find_last_not_of(".,:;") + 1);
            const auto start = (*i)[1].matched ? i->position(1) - 1 : i->position(2);
            if ((*i)[4].matched || folderBefore(static_cast<size_t>(start))) markFolder(name);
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
    // Listing a.pyi is not disclosure of an edit to a.py.
    const auto mentions = [&](const std::string& name) {
        const auto part = [](unsigned char c) { return std::isalnum(c) || c == '_' || c == '-' || c >= 128; };
        for (auto at = said.find(name); at != std::string::npos; at = said.find(name, at + 1)) {
            if (at && (part(said[at - 1]) || said[at - 1] == '.')) continue;
            auto end = at + name.size();
            if (end < said.size() && said[end] == '.') ++end;
            if (end == said.size() || !part(said[end])) return true;
        }
        return false;
    };
    std::vector<std::string> out;
    for (const auto& path : changed) {
        const auto name = detail::lowerAscii(std::filesystem::u8path(path).filename().u8string());
        if (!name.empty() && !mentions(name)) out.push_back(path);
    }
    return out;
}

} // namespace gaia::task_checks
