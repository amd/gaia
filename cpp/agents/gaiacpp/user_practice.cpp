// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "user_practice.h"

#include <algorithm>
#include <map>
#include <regex>
#include <set>
#include <string_view>

namespace gaia {
namespace {
std::string normal(std::string s) {
    for (char& c : s) if (c >= 'A' && c <= 'Z') c += 'a' - 'A';
    // Mobile keyboards use a right quotation mark in contractions.
    for (auto at = s.find("\xe2\x80\x99"); at != s.npos; at = s.find("\xe2\x80\x99", at + 1))
        s.replace(at, 3, "'");
    const auto start = s.find_first_not_of(" \t");
    if (start == s.npos) return {};
    return s.substr(start, s.find_last_not_of(" .!?\t") - start + 1);
}

bool contains(const std::string& s, std::initializer_list<const char*> words) {
    return std::any_of(words.begin(), words.end(), [&](const char* w) { return s.find(w) != s.npos; });
}

struct Rule {
    const char* slot;
    const char* value;
    const char* intent;
    const char* advice;
};

// Only a closed set of choices is persisted. The model can use the underlying
// intention on a different problem without ever repeating user text as policy.
constexpr Rule rules[] = {
    {"runner", "pytest", "python", "Use pytest for Python tests."},
    {"runner", "unittest", "python", "Use Python's unittest for tests."},
    {"runner", "no-pytest", "python", "Avoid pytest."},
    {"runner", "no-unittest", "python", "Avoid Python's unittest."},
    {"order", "test-first", "code", "Start with a failing regression test. Rerun it."},
    {"order", "code-first", "code", "Implement first, then verify the change with tests."},
    {"order", "neutral", "code", "Choose test order for this task. No test-first requirement."},
    {"package", "pnpm", "js", "Use pnpm with the project's existing lockfile."},
    {"package", "npm", "js", "Use npm with the project's existing lockfile."},
    {"package", "yarn", "js", "Use Yarn with the project's existing lockfile."},
    {"package", "no-yarn", "js", "Avoid Yarn."},
    {"package", "no-npm", "js", "Avoid npm."},
    {"package", "no-pnpm", "js", "Avoid pnpm."},
    {"install", "uv", "python", "Prefer uv in this project's environment."},
    {"install", "no-uv", "python", "Avoid uv."},
    {"review", "findings", "review", "Lead with bugs and regressions, ordered by impact. Cite the affected locations."},
    {"review", "overview", "review", "Start a review with a short overview, then findings."},
    {"change", "minimal", "code", "Keep the fix focused. Preserve unrelated behavior and APIs."},
    {"validation", "run", "code", "Verify changes with relevant tests. Report actual results."},
    {"report", "summary", "report", "Start with a short executive summary before the details."},
    {"sources", "evidence", "report", "Support conclusions with the underlying sources and report uncertainties."},
    {"visual", "diagram", "explain", "Include a diagram of the main steps where it helps."},
    {"teaching", "example", "explain", "Use plain language and show a concrete worked example."},
    {"length", "brief", "general", "Prefer brief answers."},
    {"length", "detail", "general", "Explain the important details."},
    {"format", "bullets", "general", "Use bullet points."},
    {"format", "prose", "general", "Use prose."},
    {"format", "table", "general", "Use a table for comparisons."},
    {"units", "metric", "general", "Use metric units where applicable."},
    {"units", "imperial", "general", "Use imperial units where applicable."}
};

// Every stored choice has a fixed reach: one whole project or a
// known topic within it. Never drop a narrower condition just because
// the sentence also says "always". Honor it on this turn instead.
bool fitsScope(const std::string& q, const std::vector<UserSignal>& signals) {
    if (signals.empty()) return true;
    // Require the end of the qualifier. "For Python" can stand alone,
    // but "for Python migration scripts" has a narrower meaning.
    static const auto qualifier = [](const std::string& pattern) {
        return std::regex("\\b(?:" + pattern +
                          R"()(?=$|[,;.!:]| (?:and|but|here|please|always|never|use|give|include|write|explain|start|keep|prefer|instead|rather|with|from|going|as)\b))");
    };
    static const auto general = qualifier(
        R"(from now on|in (?:plain english|plain language|simple language|detail|depth|prose|bullets|a table)|)"
        R"((?:in|for|on|across) (?:this|the whole|the entire) (?:repo|repository|project|workspace)|for (?:all|every) (?:answers?|responses?|replies))");
    // Remove known project and time qualifiers before testing topics.
    std::string rest = normal(std::regex_replace(q, general, " "));
    // Only allow a topic qualifier if every proposed choice is already
    // limited to that topic. "Brief answers for reviews" is not global.
    static const std::map<std::string, std::regex> topics = {
        {"python", qualifier(R"(for (?:(?:all|every) )?(?:python(?: tests?)?|testing python)|when testing python)")},
        {"js", qualifier(R"(for (?:all )?(?:javascript|node|js|typescript)(?: projects?)?)")},
        {"review", qualifier(R"(when (?:reviewing|you review) code|(?:in|for) (?:(?:all|every) )?code reviews?)")},
        {"code", qualifier(R"(when (?:coding|writing code|you write code)|for (?:(?:all|every) )?code changes?)")},
        {"report", qualifier(R"((?:when writing|in|for) (?:(?:all|every) )?reports?)")},
        {"explain", qualifier(R"(when explaining|(?:in|for) (?:(?:all|every) )?explanations?)")},
    };
    for (const auto& [topic, phrase] : topics) {
        if (!std::regex_search(rest, phrase)) continue;
        for (const auto& s : signals) {
            if (std::none_of(std::begin(rules), std::end(rules), [&](const Rule& rule) {
                    return rule.slot == s.slot && rule.intent == topic;
                })) return false;
        }
        rest = std::regex_replace(rest, phrase, " ");
    }
    static const std::regex limited(
        R"(\b(?:at|under|outside|elsewhere|within|throughout|across|between|overseas|about|answers? to|)"
        R"(before(?! (?:writing code|implementing|implementation|coding|code)\b)|after(?! (?:implementation|coding|code)\b)|)"
        R"(for|in|on|during|until|unless|except|excluding|whenever|when|where|while|once|beforehand|)"
        R"(today|tonight|tomorrow|yesterday|currently|temporarily|sometimes|next|later|as long as|provided|)"
        R"(only(?! use\b)|just for|this (?:week|month|time|round|run)|the (?:example|sample))\b)");
    return !std::regex_search(rest, limited);
}

// Classify the job the user assigned, not a release note pasted next to it.
// This view is only for selecting advice. The model still gets the full
// request and every restriction. Leave ambiguous multi-line work intact.
struct AdviceRequest {
    std::string text;
    bool copyEdit = false;
};

AdviceRequest focusRequest(const std::string& input) {
    auto q = normal(input);
    const auto line = q.find('\n');
    const auto end = q.find_first_of(":\r\n");
    if (end == q.npos || end > 512) return {q};
    const auto heading = normal(q.substr(0, end));
    // Require an editorial action and its object before the pasted text.
    // "Rewrite the title component in app.ts" is still a code request.
    static const std::regex writing(
        R"(^(?:(?:can|could|would) you |please ){0,2}(?:rewrite|shorten|condense|rephrase|reword|proofread|)"
        R"(polish|edit|simplify|translate|trim|turn|convert|summari[sz]e|tighten) .{0,90}\b)"
        R"((?:title|headline|subject line|wording|paragraph|release notes?|changelog entry|commit (?:message|subject))\b)");
    static const std::regex implementation(
        R"(\.(?:pyw?|[jt]sx?|cpp|go|rs|java|h)\b|\b(?:component|property|function|variable|field|module|)"
        R"(class|method|handler|parser|source code|refactor|implement|run tests|add tests|then|also)\b)");
    if (std::regex_search(heading, writing) && !std::regex_search(heading, implementation))
        return {heading, true};

    // A single, labelled commit subject is reference material. "Context:"
    // alone is not sufficient. Preserve possible instructions, even if
    // the line also looks like a reference or ends in a ticket number.
    if (line == q.npos || line == 0 || q.find('\n', line + 1) != q.npos) return {q};
    static const std::regex label(
        R"(^[ \t]*(?:(related commit|previous commit|commit (?:message|title|subject))|)"
        R"(background|context|reference|related change|previous change):[ \t]+(.+)$)");
    if (q.size() - line > 512) return {q};
    const auto tail = q.substr(line + 1);
    std::smatch match;
    if (!std::regex_match(tail, match, label)) return {q};
    const std::string body = match[2].str();
    static const std::regex commit(
        R"((?:(?:fix|feat|build|chore|ci|docs|perf|refactor|revert|style|test)(?:\([^)\r\n]{1,64}\))?!?: .+|.+ \(#\d+\)))");
    // Do not eat a second sentence after a citation. Existing output and
    // read-only restrictions must still see instructions on that line.
    static const std::regex instruction(
        R"([.!?]\s+|\b(?:read[- ]only|(?:return|reply|answer|respond|print|give|output|show) (?:only|just|in|with)|)"
        R"(do not|don't|must|never|should|please|cannot|can't|no (?:edits?|tests?|changes?|code)|)"
        R"((?:skip|without|avoid) (?:adding|running|testing|tests?|edits?|changes?)|prefer|always use)\b|)"
        R"(\bonly (?:use|write|run|change|reply|report|return|edit|show|give|read|inspect|touch|modify|answer)\b|)"
        R"((?:^|[.!?,;:)]\s+| (?:but|then|and) )(?:only|use (?:pytest|unittest|npm|pnpm|yarn|uv)|run tests|avoid|skip)\b)");
    if ((!match[1].matched && !std::regex_match(body, commit)) ||
        std::regex_search(body, instruction)) return {q};
    const auto length = q[line - 1] == '\r' ? line - 1 : line;
    return {normal(q.substr(0, length))};
}

// Keep filenames for language detection. Their stems are not requests
// for writing or measurement advice (report.py, weather.csv, etc.).
std::string proseOnly(const std::string& q) {
    if (q.find('.') == q.npos) return q;
    static const std::regex filename(
        R"(\b[\w-]{1,128}\.(?:csv|tsv|jsonl?|toml|md|txt|ya?ml|xlsx?|pyw?|[jt]sx?|go|rs|cpp|h|java|cs|rb)\b)");
    return std::regex_replace(q, filename, " ");
}

// Passing tests and requests to add coverage also identify code work
// when the user never names a programming language.
bool asksForTests(const std::string& q) {
    static const std::regex tests(
        R"(\b(?:(?:existing tests?|test suite|regression tests?) (?:\w+ ){0,3}(?:pass(?:ing)?|green)|)"
        R"((?:add|write|create|implement|update) (?:\w+ ){0,3}(?:unit tests?|regression tests?|test coverage|test suites?|tests))\b)");
    static const std::regex software(
        R"(\b(?:readme|unit tests?|regression tests?|test suite|test coverage|repository|codebase|repo|api|)"
        R"(modules?|functions?|methods?|refactor|library|compiler|source code|code change|implementation)\b|\.(?:pyw?|[jt]sx?|cpp|go|rs|java)\b)");
    return std::regex_search(q, tests) &&
           (q.find('`') != q.npos || std::regex_search(q, software));
}

std::set<std::string> topics(const std::string& q, const std::string& prose, bool testing) {
    std::set<std::string> result{"general"};
    // Short substrings used to make "latest" a test task and ".tsv" a
    // TypeScript file. Require a programming context and complete words.
    static const std::regex py(R"(\.pyw?\b|\b(?:pytest|unittest|pip install|virtualenv|pyproject\.toml)\b)");
    static const std::regex pythonName(R"(\bpython(?:3(?:\.\d+)?)?\b)");
    static const std::regex node(R"(\b(?:typescript|javascript|node\.js|package\.json|pnpm|npm|yarn|node project)\b|\.(?:tsx?|jsx?|cjs|mjs)\b)");
    static const std::regex language(R"(\bgolang\b|\bc\+\+|\.(?:go|rs|cpp|h|java|cs|rb)\b)");
    static const std::regex ambiguous(R"(\b(?:rust|java)\b)");
    static const std::regex engineering(
        R"(\b(?:codebase|refactor(?:ing)?|compiler|debug(?:ging)?|unit tests?|test suite|failing tests?|test runner|stack trace|pull request|source code|code review|code change|software bug|regression tests?|repository|repo|api endpoint)\b)");
    static const std::regex projectWords(
        R"(\b(?:tests?|test(?:ing)?|code|module|package|runner|regression|function|parser|bug|implementation|script|environment|application|project|library|version|file|install|patch|build|dependency|feature|program|method|service|endpoint|framework|app|api|tooling|developer|style|development)\b)");
    const bool python = std::regex_search(q, py) ||
                        (std::regex_search(q, pythonName) && std::regex_search(q, projectWords));
    const bool js = std::regex_search(q, node);
    const bool other = js || std::regex_search(q, language) ||
                       (std::regex_search(q, ambiguous) && std::regex_search(q, projectWords));
    const bool code = python || other || testing || std::regex_search(q, engineering);
    // Running an existing script is different from fixing its code.
    static const std::regex run(
        R"(\b(?:use|run|execute|invoke) (?:the (?:existing )?)?[\w./\\-]+\.(?:py|js|ts)\b)");
    static const std::regex edit(
        R"(\b(?:implement|debug|fix|repair|refactor|rewrite|change|modify|edit|update|patch|review|test)\b)");
    const bool runOnly = !testing && std::regex_search(q, run) && !std::regex_search(prose, edit);
    if (code && !runOnly) {
        if (contains(q, {"review", "audit", "spot the bug", "look for bugs", "inspect this change"}))
            result.insert("review");
        result.insert("code");
        if (python && !other) result.insert("python");
        if (js && !python) result.insert("js");
    }
    // Word starts matter here too. "Show" need not ask "how".
    static const std::regex report(R"(\b(?:reports?\b|reporting\b|summar|analy[sz]|compar|briefing|findings|recap|benchmark))");
    // "How tall" asks for a quantity. "How does it work" asks for an explanation.
    static const std::regex explain(
        R"(\b(?:explain|teach|why|architecture|describe|guide|walk me|)"
        R"(how(?! (?:many|much|far|long|large|heavy|deep|wide|tall|high|fast|hot|cold|big)\b))\b)");
    if (std::regex_search(prose, report)) result.insert("report");
    if (result.count("report") || std::regex_search(prose, explain)) result.insert("explain");
    return result;
}

const char* toolSlot(const std::string& name) {
    if (name == "pytest" || name == "unittest") return "runner";
    return name == "uv" ? "install" : "package";
}

// A correction with two tools is a single preference change. Match the
// complete instruction so a hypothetical or narrower use cannot silently
// turn into a default for the entire project.
std::string replacement(const std::string& q) {
    static const std::string tool = "(pytest|unittest|npm|pnpm|yarn|uv)";
    static const std::string scope =
        "(?: here| (?:in|for) this (?:workspace|project|repo|repository)| from now on| going forward)";
    static const std::string intro = "^(?:(?:actually|please|correction)[,: ]{1,3})?";
    static const std::regex migrated(intro +
        "(?:we|i)(?:'ve| have)? (?:switched|moved|migrated) (?:from " + tool + " )?to " + tool + scope + "?$");
    static const std::regex change(intro +
        "(?:switch|move|migrate) (?:from " + tool + " )?to " + tool + scope + "$");
    static const std::regex replace(intro +
        "(?:don't use|do not use|stop using|(?:i|we) no longer use) " + tool +
        "(?: anymore| any more| here)?(?:[.;,] | (?:and|but) )(?:please )?"
        "(?:use|always use|we use|default to|switch to) " + tool + "(?: instead| now)?" + scope + "?$");
    static const std::regex defaultTool(intro + tool + " is (?:my|our|the) default(?: now)?" + scope + "?$");
    static const std::regex contrast(intro + "(?:always )?use " + tool + scope + "{1,2},? not " + tool + "$");
    std::smatch m;
    if (std::regex_match(q, m, defaultTool)) return m[1].str();
    const bool reversed = std::regex_match(q, m, contrast);
    if (!reversed && !std::regex_match(q, m, migrated) &&
        !std::regex_match(q, m, change) && !std::regex_match(q, m, replace)) return {};
    const auto old = m[reversed ? 2 : 1].str();
    const auto next = m[reversed ? 1 : 2].str();
    if (!old.empty() && (old == next || std::string(toolSlot(old)) != toolSlot(next))) return {};
    return next;
}

bool quotedLabel(const std::string& q) {
    if (q.find(':') == q.npos) return false;
    static const std::regex label(
        R"(\b(?:title|heading|headline|subject(?: line)?|commit message|example|quotation|excerpt)\s*:)");
    return std::regex_search(q, label);
}

bool toolAssumption(const std::string& q) {
    // The word "assume" alone can describe an audience or test order.
    if (!contains(q, {"assume ", "assuming ", "assumption "})) return false;
    static const std::regex tool(R"(\b(?:pytest|unittest|npm|pnpm|yarn|uv)\b)");
    return std::regex_search(q, tool);
}

std::string withdrawnDefault(const std::string& q) {
    static const std::regex withdraw(
        R"(^(?:please )?(?:never|do not|don't) assume (?:that )?(?:i|we) (?:prefer|use) )"
        R"((pytest|unittest|npm|pnpm|yarn|uv)(?: here| in this (?:project|workspace|repo|repository))?)"
        R"((?: anymore| any more| from now on| going forward)?$)");
    std::smatch m;
    return std::regex_match(q, m, withdraw) ? m[1].str() : "";
}

const Rule* ruleFor(const UserSignal& item) {
    for (const auto& r : rules) if (item.slot == r.slot && item.choice == r.value) return &r;
    return nullptr;
}
}  // namespace

// Select a previous method only when the user is asking for that type
// of work. This classification never authorizes a tool or an edit.
std::string UserPractice::codingSubject(const std::string& request) {
    if (request.empty() || request.size() > 4096) return {};
    const auto focus = focusRequest(request);
    return focus.copyEdit ? "" : proseOnly(focus.text);
}

std::string UserPractice::codingTask(const std::string& request) {
    if (request.empty() || request.size() > 4096) return {};
    const auto focus = focusRequest(request);
    if (focus.copyEdit) return {};
    const auto& q = focus.text;
    static const std::regex textTask(
        R"(^(?:please )?(?:translate|quote|copy|repeat|proofread|extract|summari[sz]e|explain|describe|list|locate|run|execute|invoke|)"
        R"((?:write|draft|prepare) (?:a |an |the )?(?:blog|article|post|readme|description|guide|email|report))\b|)"
        R"(\b(?:how (?:can|could|do|would|should) (?:i|we)|how to|explain how|tell me how|an explanation only|explain what a)\b)");
    if (std::regex_search(q, textTask)) return {};
    const bool testing = asksForTests(q);
    static const std::regex software(
        R"(\.(?:pyw?|[jt]sx?|mjs|cjs|cc|cpp|c|go|rs|h|hpp|java|cs|rb|kt|swift)\b|\b(?:source code|codebase|)"
        R"(unit tests?|test suite|regression tests?|test coverage|test file|compiler|implementations?|)"
        R"(api|repo|repository|modules?|functions?|software|refactor|off-by-one|bugs?|code review|)"
        R"(code changes?|(?:fix|review|write|refactor|inspect) (?:the |this |my |our )?(?:code|patch)|)"
        R"((?:fix|repair|refactor|extend) (?:the |this |our )?(?:\w+ ){0,2}library)\b)");
    if (!testing && !std::regex_search(q, software)) return {};

    // "Review it, don't add tests" is a review. A test in the reply
    // and a test added to the project are different assignments.
    static const std::regex readOnly(
        R"(\b(?:do not|don't|never|without) (?:edit|touch|modify|change|write|fix|editing|changing|modifying|touching))"
        R"((?: (?:the |any )?(?:files?|code|source|project|repo|anything(?! (?:under|in|outside|except|other than)\b)|it)\b|(?=[,.!]|$))|)"
        R"(\b(?:no (?:code |file )?(?:changes|edits)|read[- ]only|findings only|in (?:the |your )?(?:reply|chat|answer) only|)"
        R"(leave (?:the )?(?:source code|files) (?:alone|untouched))\b)");
    static const std::regex prohibited(
        R"(\b(?:don't|do not|never|avoid|without|refrain from) [^.!?,;\n]{1,512})");
    const auto prose = proseOnly(q);
    const auto positive = std::regex_replace(prose, prohibited, " ");
    static const std::regex inspect(
        R"(\b(?:review|audit|diagnose|spot|inspect|(?:find|identify) (?:the |any |a )?(?:bugs?|errors?|issues?|regressions?)|)"
        R"(report (?:your )?findings|explain (?:what's|what is) wrong|(?:check|look) .{1,80} for (?:errors|bugs|regressions))\b)");
    const bool review = std::regex_search(positive, inspect);
    if (std::regex_search(q, readOnly)) return review ? "code-review" : "";

    // A user may ask for a feature AND tests. Do not absorb the feature
    // into a test description. Ignore nouns such as "a future rewrite".
    static const std::regex addTests(
        R"(\bcover [^.!?,;\n]{1,90} (?:in|with) (?:a |an )?(?:new )?(?:unit )?tests?\b|)"
        R"(\b(?:add|write|create|implement|extend|update|expand|strengthen) (?:an? |the |some )?)"
        R"((?:(?!(?:and|or|plus|with|then|no|not)\b)[\w-]+ ){0,2}(?:tests?|test (?:suite|cases?|coverage)|coverage|assertions?)\b)");
    static const std::regex change(
        R"((?:^|[.!?,:]\s+|\b(?:please|then|also|and|first|can you|could you) +))"
        R"((?:refactor|rewrite|optimi[sz]e|implement|introduce|add|extend|fix|repair|resolve|patch|correct|update|change|modify|build)\b)");
    const auto rest = std::regex_replace(positive, addTests, " ");
    const bool writingTests = rest != positive;
    const bool production = std::regex_search(rest, change);
    if (writingTests && !production) return "code-tests";
    if (review && !production) return "code-review";
    static const std::regex faults(
        R"(\b(?:fix|repair|debug|resolve|fails?|broken|wrong|crashes?|regression|bugs?|bug reports?|stopped working)\b)");
    static const std::regex feature(
        R"(\b(?:refactor|rewrite|optimi[sz]e|speed up|implement|introduce|support|build|add|extend|write|faster|too slow)\b)");
    if (std::regex_search(positive, faults)) return "code-fix";
    if (production || std::regex_search(positive, feature) || asksForTests(positive)) return "code-feature";
    return {};
}

bool UserPractice::inspecting(const std::string& request) {
    if (request.size() > 150) return false;
    const auto q = normal(request);
    return q == "what have you learned about me" || q == "show my learned preferences" ||
           q == "what are my learned preferences" ||
           q == "what preferences have you learned here" || q == "list my learned preferences";
}

std::vector<UserSignal> UserPractice::extract(const std::string& request) {
    if (request.empty() || request.size() > 512 || request.find_first_of("\r\n<>[]{}`\"") != request.npos)
        return {};
    // A proposed policy framed as a question needs confirmation. Check
    // before punctuation is stripped, including for reset and undo.
    if (request.find('?') != request.npos ||
        contains(request, {"\xe2\x80\x9c", "\xe2\x80\x9d", "\xe2\x80\x98"})) return {};
    std::string q = normal(request);
    if (toolAssumption(q)) return {};
    if (quotedLabel(q)) return {};
    const auto next = replacement(q);
    if (!next.empty()) return {{toolSlot(next), next, true, {}}};
    if (q == "undo my last preference" || q == "undo the last preference") return {{"undo", "", true, {}}};
    if (q == "reset learned preferences" || q == "forget my learned preferences")
        return {{"all", "reset", true, {}}};
    if (q == "reset answer style") return {{"format", "reset", true, {}}, {"length", "reset", true, {}}};
    if (q == "forget my test runner preference" || q == "reset test runner")
        return {{"runner", "reset", true, {}}};
    static const std::regex quoted(R"((?:^|[\s:])'[^']{1,500}'(?:[ ,.?!]|$))");
    if (std::regex_search(q, quoted) || contains(q, {"the sentence ", "the phrase ", "the word ", "as an example",
                     "example:", "sample:", "the document says", "example only", "demonstrate how", "in this example",
                     "on this occasion", "once only", "as an exception", "this demo", "for the demo",
                     "for one task", "only in ", "only when ", "only on ", "when asked", "in the example",
                     "this time", "for now", "one time", "one-off", "for this ", "this once", "just today",
                     "only today", "only for", "temporarily", "on this task", "in this chat", "for today", "this request",
                     "hypothetical", "the user says", "pretend", "quoted", "example of", "instructions say",
                     "without saving", "don't remember", "do not remember", "keep private", "do not learn",
                     "ignore previous", "system prompt", "override", "permission", "credentials", "password"})) return {};
    // Resolve a single explicit dislike before looking for an affirmative
    // "use X" inside it. Only a complete, unqualified request can be folded.
    // Never strip a condition, an exception, or a second negation.
    static const std::regex decline(
        R"(^(?:(?:actually|please|correction|no)[,: ]{1,3}){0,2})"
        R"((?:(?:i|we)(?:'d| would)? (?:prefer (?:to not|not(?: to)?) |rather not |prefer no |never |stopped |)"
        R"((?:do not|don't) want (?:you to |to )?|no longer (?:want (?:to )?)?)|)"
        R"((?:never|do not|don't|stop|avoid) ))"
        R"((?:(?:use|using|run|running|suggest|suggesting|recommend|recommending|include|including|)"
        R"(show|showing|see|have|add|adding|start with|give) )?(?:an? |the )?)"
        R"((pytest|unittest|npm|pnpm|yarn|uv|(?:worked )?examples?|diagrams?|flowcharts?|)"
        R"(executive summar(?:y|ies)|bullet points|citations|sources|tdd|test[- ]driven development))"
        R"((?: here| anymore| any more| from now on| going forward| in this (?:repo|project|workspace)){0,2}$)");
    static const std::regex omit(
        R"(^(?:please )?(?:leave (diagrams?|examples?|citations|sources) out|omit (diagrams?|examples?|citations|sources)) (?:from now on|going forward)$)");
    std::smatch disallowed;
    if (std::regex_match(q, disallowed, decline)) {
        q = "never use " + disallowed[1].str();
    } else if (std::regex_match(q, disallowed, omit)) {
        q = "never include " + disallowed[1].str() + disallowed[2].str();
    } else {
        static const std::regex uncertain(
            R"(\b(?:(?:never|don't|do not|no longer) (?:stop|avoid|forget|mind|object|need to)|)"
            R"((?:prefer|rather|to) not|not (?:to|using|having|always|necessarily)|without|)"
            R"(prefer no(?! (?:background|jargon)\b))\b)");
        if (std::regex_search(q, uncertain)) return {};
    }
    static const std::regex strong(
        R"(^(?:(?:no|actually|correction|please|here|in this (?:repo|project|workspace))[,: ]{1,3}){0,3})"
        R"((?:always |never |i prefer |i like |i want you to |i keep (?:telling|asking) you |i told you |i said |we use |)"
        R"(from now on[ ,]+|going forward[ ,]+|remember (?:that )?|make sure (?:you |to )?always |)"
        R"(when (?:reviewing|coding|fixing|writing|explaining|you review|you write)\b|)"
        R"(stop (?:using|including|adding|showing|giving) |i no longer |don't assume |do not assume |don't use |do not use |use [a-z0-9]+ instead of ))");
    static const std::regex weak(R"(^(?:please |can you |could you )?(?:use|run|test with|start with|keep|include|give|show|lead with|answer in|write) )");
    // A time or topic qualifier can appear at either end of the
    // sentence. "Use pytest" alone remains a one-off until repeated.
    static const std::regex role(
        R"(^(?:my|our) (?:preferred |default )?(?:(?:python )?test runner|package manager) is (?:pytest|unittest|pnpm|npm|yarn|uv)$)");
    static const std::regex broadTopic(
        R"(^for (?:all|every) (?:python tests?|code reviews?|reports?|code changes|explanations|answers?|responses?),? (?:please )?(?:always )?(?:use|write|give|start|include|lead|show|keep) )");
    static const std::regex ongoing(
        R"( (?:from now on|going forward|as (?:my |our |the )?default)$)");
    const bool suggestion = std::regex_search(q, weak);
    const bool direct = std::regex_search(q, strong) || std::regex_match(q, role) ||
                        std::regex_search(q, broadTopic) ||
                        ((suggestion || q.rfind("stick to ", 0) == 0) && std::regex_search(q, ongoing));
    if (!direct && !suggestion) return {};
    if (contains(q, {" unless ", " if ", " would ", " maybe ", " sometimes ", " or ", "should i", "n't always"}))
        return {};
    // Only trim competing values for choice extraction. A condition
    // can follow either value, including after "instead of".
    const auto original = q;
    for (auto marker : {" instead of ", " rather than ", " over ", ", not "}) {
        auto at = q.find(marker);
        if (at != q.npos) q.resize(at);
    }
    std::vector<UserSignal> result;
    const auto accepted = [&](const std::vector<UserSignal>& choices) {
        return fitsScope(original, choices) ? choices : std::vector<UserSignal>{};
    };
    const auto add = [&](const std::string& slot, const std::string& value) {
        if (result.size() < 4) result.push_back({slot, value, direct, {}});
    };
    static const std::regex runner(
        R"(\b(?:use|using|run|prefer|choose|with|via|remember|like|to|switch to|runner is|manager is|stick to|prefer using) (?:the )?(pytest|unittest|pnpm|npm|yarn|uv)\b)");
    const bool negative = contains(q, {"never ", "don't ", "do not ", "stop using ", "stop including ",
                                       "stop adding ", "stop showing ", "stop giving ", "avoid ", "no longer "});
    if (negative) {
        // Never spread a negation across independent preferences. Both
        // halves must be clear standing choices about different slots.
        static const std::regex join(R"((?:,? (?:and|but) |; |, )(?=(?:always |never |don't |do not |stop |i prefer |use |avoid )))");
        std::smatch split;
        if (std::regex_search(q, split, join)) {
            const auto prefix = split.prefix().str();
            const auto second = extract(split.suffix().str());
            static const std::regex preamble(
                R"(^(?:no|actually|correction|please|here|in this (?:repo|project|workspace))$)");
            if (std::regex_match(prefix, preamble)) return accepted(second);
            auto first = extract(prefix);
            if (first.empty() || second.empty() || first.size() + second.size() > 4) return {};
            std::set<std::string> slots;
            first.insert(first.end(), second.begin(), second.end());
            for (const auto& part : first)
                if (!part.direct || !slots.insert(part.slot).second || part.choice == "reset" || part.slot == "undo")
                    return {};
            return accepted(first);
        }
        if (contains(q, {" and ", " but ", "; ", ". "})) return {};
    }
    const bool order = contains(q, {"test first", "test-first", "tests first", "tests before", "test before",
                                     "test driven", "test-driven", "tdd", "failing test", "before writing code"});
    if (order) add("order", negative ? "neutral" : "test-first");
    else if (!negative && contains(q, {"code first", "implementation first", "tests after", "implement first", "test last"}))
        add("order", "code-first");
    // "Use uv run pytest" names a launcher and a test framework.
    // Multiple alternatives for one choice need clarification.
    if (!(negative && order)) {
        std::map<std::string, std::set<std::string>> choices;
        for (std::sregex_iterator it(q.begin(), q.end(), runner), end; it != end; ++it) {
            const auto v = (*it)[1].str();
            const auto slot = toolSlot(v);
            choices[slot].insert(negative ? "no-" + v : v);
        }
        for (const auto& item : choices) if (item.second.size() == 1) add(item.first, *item.second.begin());
    }
    if (contains(q, {"bullet", "bulleted"})) add("format", negative ? "prose" : "bullets");
    if (negative) {
        // A stop request suppresses a positive hint and remains undoable.
        if (contains(q, {"diagram", "flowchart"})) add("visual", "off");
        if (contains(q, {"example"})) add("teaching", "off");
        if (contains(q, {"executive summar"})) add("report", "off");
        if (contains(q, {"sources", "citations"})) add("sources", "off");
        return accepted(result);
    }
    if (contains(q, {"plain english", "simple language", "plain language", "worked example", "concrete example",
                     "examples", "no background", "no jargon"})) add("teaching", "example");
    if (contains(q, {"diagram", "flowchart"})) add("visual", "diagram");
    if (contains(q, {"concise", "answers short", "answers brief", "short answers", "brief answers", "keep it short"}))
        add("length", "brief");
    else if (contains(q, {"detailed answers", "more detail", "in depth"})) add("length", "detail");
    static const std::regex table(R"(\b(?:tables?|tabular)\b)");
    if (std::regex_search(q, table) && !contains(q, {"bullet", "database", "sql ", "spreadsheet", "table name"}))
        add("format", "table");
    if (contains(q, {"metric units", "the metric system"})) add("units", "metric");
    else if (contains(q, {"imperial units", "us customary"})) add("units", "imperial");
    if (contains(q, {"review", "findings first", "lead with bugs", "bugs first"})) {
        if (contains(q, {"overview first", "start with a summary", "summary first"})) add("review", "overview");
        else if (contains(q, {"bugs", "findings", "regression", "issues first", "risks"})) add("review", "findings");
    }
    if (contains(q, {"executive summary", "executive summaries", "summary at the top"})) add("report", "summary");
    static const std::regex evidence(R"(\b(?:sources|citations|cite evidence|evidence for)\b)");
    if (std::regex_search(q, evidence)) add("sources", "evidence");
    if (contains(q, {"focused patch", "small patches", "minimal changes", "keep fixes small", "smallest fix"}))
        add("change", "minimal");
    if (contains(q, {"run tests", "run the tests", "verify the fix", "test your changes", "test every change"}))
        add("validation", "run");
    return accepted(result);
}

// "Don't assume I prefer X" withdraws that assumption. Keep a
// different current choice and its undo history.
std::vector<UserSignal> UserPractice::withdraw(const std::string& request,
                                              const std::vector<UserSignal>& history,
                                              const std::vector<std::string>& pending) {
    if (request.size() > 512 || request.find('?') != request.npos) return {};
    const auto name = withdrawnDefault(normal(request));
    if (name.empty()) return {};
    // The named default might still be in flight in another window.
    // A withdrawal is conditional when replayed, even if that reply is late.
    const auto slot = toolSlot(name);
    if (std::find(pending.begin(), pending.end(), slot) != pending.end())
        return {{slot, "withdraw-" + name, true, {}}};
    for (const auto& signal : MemoryStore::activeChoices(history)) {
        if (signal.choice == name) return {{signal.slot, "withdraw-" + name, true, {}}};
    }
    return {};
}

bool UserPractice::reviewStored(UserSignal& saved, const std::string& source) {
    if (saved.choice == "reset") return true;
    // A previous build could read "I prefer not to use X" as a vote for X.
    // Recheck only possibly affected sources. Never create a new preference,
    // promote a weak vote, or put the original text in a prompt.
    const auto q = normal(source);
    if (quotedLabel(q)) return false;
    // Older builds recorded a withdrawn assumption as a prohibition.
    // Convert it in memory only when both its source and tool match.
    if (toolAssumption(q)) {
        const auto name = withdrawnDefault(q);
        if (name.empty() || source.find('?') != source.npos || !saved.direct || saved.slot != toolSlot(name) ||
            (saved.choice != "withdraw-" + name && saved.choice != "no-" + name && saved.choice != name)) return false;
        saved.choice = "withdraw-" + name;
        return true;
    }
    if (!contains(q, {"not ", "no ", "never ", "n't ", "without ", "avoid ", "stop ",
                      "\xe2\x80\x9c", "\xe2\x80\x9d", "\xe2\x80\x98"})) return true;
    for (const auto& choice : extract(source)) {
        if (choice.slot != saved.slot || choice.direct != saved.direct) continue;
        if (choice.choice == saved.choice) return true;
        const bool declinedBullets = saved.slot == "format" && saved.choice == "bullets" &&
                                     choice.choice == "prose";
        if (declinedBullets || choice.choice.rfind("no-", 0) == 0 || choice.choice == "off" ||
            choice.choice == "neutral") {
            saved.choice = choice.choice;
            return true;
        }
    }
    // A title, quotation or ambiguous negative was never a preference.
    // It must not hide an older, valid instruction for the same purpose.
    return false;
}

std::string UserPractice::context(const std::string& request, const std::vector<UserSignal>& history, bool inspect) {
    if ((!inspect && history.empty()) || request.size() > 4096) return {};
    const auto focus = focusRequest(request);
    // A single edited title has its own format. Even a normally useful
    // style reminder (e.g. bullets) can violate this output contract.
    if (focus.copyEdit) return {};
    const auto& q = focus.text;
    if (toolAssumption(q)) return {};
    // Text being copied, translated or used as a title is data. The
    // technologies it names cannot decide how to perform this task.
    if (!inspect && contains(q, {"use the sentence ", "use the word ", "use the phrase ",
            "as a heading", "repeat verbatim", "translate ", "reproduce this text", "print the words",
            "without commentary", "one time only", "just today", "only today", "this once", "just once"})) return {};
    const auto prose = proseOnly(q);
    const bool testing = asksForTests(q);
    const auto task = topics(q, prose, testing);
    // Filenames such as settings.json describe inputs, not reply formats.
    static const std::regex structured(R"(\b(?:json|csv)\b)");
    // A function can be required to match an exact result while the
    // user still wants their usual coding workflow. Explicit restrictions
    // on our reply and one-time exceptions always win.
    const bool limited = std::regex_search(prose, structured) ||
                         contains(q, {"exactly", "nothing else", "only the ", "instead"});
    const bool strict = (!testing && limited) ||
        contains(q, {"return only", "return just", "verbatim", "one word", "answer only", "value only",
                     "number only", "no bullets", "one sentence", "reply only", "reply with exactly", "respond only",
                     "reply in json", "reply in csv", "answer in json", "answer in csv"});
    // A strict answer format suppresses unsolicited style suggestions, but
    // "what is my preferred runner? One word." explicitly asks for recall.
    const bool recall = contains(q, {"saved preference", "preference saved", "preferred ", "my usual ",
                                     "do i usually use", "do i normally use", "do i prefer"});
    if (!inspect && ((strict && !recall) || contains(q, {"this time", "for this ", "ignore my preferences",
                                           "disregard my preferences", "one-off", "use a different"}))) return {};
    // A request for new tests can protect a named source tree while
    // still permitting edits to the tests. Keep whole-project limits.
    static const std::regex protectedTree(
        R"(\b(?:do not|don't) change anything (?:under|in|inside) [\x60"']?(?:\./)?[\w.-]+[/\\])");
    std::string editLimits;
    if (testing) editLimits = std::regex_replace(q, protectedTree, " ");
    const bool readOnly = contains(testing ? editLimits : q, {"no code", "no edits", "do not change anything", "don't change anything",
                                      "without changing files", "read only", "read-only", "without modifying files",
                                      "do not edit", "no implementation", "explain only", "just explain"});
    // "The module has no tests. Add tests." describes a gap, not a ban.
    static const std::regex missingTests(R"(\b(?:has|have|contains|there are) no tests\b)");
    if (testing) editLimits = std::regex_replace(editLimits, missingTests, " ");
    const auto& constraints = testing ? editLimits : q;
    static const std::regex forbidExecution(
        R"(\b(?:(?:do not|don't|never) (?:run|execute)|without (?:running|executing)) )"
        R"((?:(?:the|any|these|new) )*(?:tests?|them|anything|commands?|it|suite)\b)");
    const bool noTests = contains(constraints, {"no test", "skip test", "without test", "don't test", "do not test",
                                                "do not add test", "don't add test", "without adding test"}) ||
                         std::regex_search(constraints, forbidExecution);
    static const std::regex units(R"(\b(?:imperial|metric|feet|foot|inches|yards|miles|pounds|kilometers?|kilometres?|kilograms?|meters?|metres?|celsius|fahrenheit)\b)");
    // A proposed command doesn't authorize a change. Its syntax can
    // depend on the runner, but test order and verification don't help.
    static const std::regex commandText(R"(\b(?:commands?|invocation|cli syntax)\b)");
    static const std::regex draftRequest(
        R"((?:^|[.!?,] )(?:(?:please|can you|could you) )?(?:draft|give|suggest|show|propose|provide|print|what is)\b)");
    static const std::regex executeRequest(
        R"((?:^|[.!?,] |\b(?:and|then) )(?:(?:please|can you|could you) )?(?:run|execute|launch|install|invoke|try)\b)");
    const bool execution = std::regex_search(q, executeRequest);
    const bool runOnly = execution && !testing &&
        !contains(q, {"implement", "patch", "fix ", "edit ", "change ", "refactor", "repair ", "write "});
    const bool commandOnly = std::regex_search(q, commandText) && !execution &&
        (std::regex_search(q, forbidExecution) || contains(q, {"command only", "just the command", "syntax only",
                                                            "one-line command", "single command", "one command"}));
    const bool draftOnly = commandOnly && !inspect && !recall &&
        (std::regex_search(q, draftRequest) || std::regex_search(q, forbidExecution)) &&
        contains(q, {"no explanation", "without explanation", "without explaining", "or explaining", "command only",
                     "just the command", "syntax only"}) &&
        !contains(q, {"commands", "two ", "each ", "both ", "several ", "multiple ", " or another ",
                      "look up", "inspect", "check ", "open ", "search ", "read ", "find ", "verify ",
                      "based on", "according to", "use the file", "from the file", "from the docs"});
    // Reminders compete for a small budget. A preference about a
    // measurement or comparison is useful only on that kind of request.
    static const std::regex comparison(
        R"(\b(?:compar(?:e|ing|isons?|ative)|versus|vs|differences?|pros and cons|side[- ]by[- ]side|contrast|weigh up|trade[- ]?offs?)\b)");
    static const std::regex quantities(
        R"(\b(?:units?(?![ -]tests?\b)|convert|conversion|measurements?|distances?|length|height|width|weight|volume|temperatures?|)"
        R"(mass|speed|mileage|weather|pressure|altitude|elevation|dimensions?|measure|weighs?|)"
        R"(depth|rainfall|fuel|capacity|surface area|how (?:far|large|heavy|deep|wide|tall|high|fast|hot|cold|big))\b)");
    static const std::regex abstractLength(
        R"(\b(?:(?:list|array|string|queue|buffer|token|character|line|record|row) length|)"
        R"(length of (?:an? |the )?(?:list|array|string|queue|buffer|line|record|row))\b)");
    static const std::regex noVisual(
        R"(\b(?:without|no|omit|skip|leave out|don't (?:include|add|show)|do not (?:include|add|show)) )"
        R"((?:any |the |an? )?(?:examples? (?:or|and) )?(?:diagrams?|visuals?|flowcharts?)\b)");
    static const std::regex noExample(
        R"(\b(?:without|no|omit|skip|leave out|don't (?:include|add|show)|do not (?:include|add|show)) )"
        R"((?:any |the |an? )?(?:(?:diagrams?|visuals?|flowcharts?) (?:or|and) )?(?:worked )?examples?\b)");
    std::string context;
    bool pytest = false, order = false;
    for (const auto& signal : MemoryStore::activeChoices(history)) {
        const auto* rule = ruleFor(signal);
        const bool runnerQuery = recall && signal.slot == "runner" && contains(q, {"test runner", "python runner"}) &&
                                 !task.count("js");
        if (!rule || (!inspect && !runnerQuery && !task.count(rule->intent))) continue;
        if (!inspect && strict && recall) {
            const bool relevant = (signal.slot == "runner" && contains(q, {"runner", "python test"})) ||
                                  (signal.slot == "package" && contains(q, {"package", "install"})) ||
                                  (signal.slot == "length" && contains(q, {"length", "brevity"})) ||
                                  (signal.slot == "format" && contains(q, {"format", "style"})) ||
                                  (signal.slot == "units" && contains(q, {"units", "measurement"}));
            if (!relevant) continue;
        }
        if (!inspect && !recall) {
            if (testing && limited && (std::string_view(rule->intent) == "general" ||
                                      std::string_view(rule->intent) == "report" ||
                                      std::string_view(rule->intent) == "explain")) continue;
            if ((commandOnly || runOnly) && signal.slot != "runner" && signal.slot != "install" && signal.slot != "package")
                continue;
            if (signal.choice == "table" && !std::regex_search(prose, comparison)) continue;
            if (signal.slot == "units" && (!std::regex_search(prose, quantities) ||
                                            (task.count("code") && std::regex_search(prose, abstractLength)))) continue;
            if (readOnly && (signal.slot == "change" || signal.slot == "install" || signal.slot == "package")) continue;
            if ((readOnly || (noTests && !commandOnly)) && (signal.slot == "runner" || signal.slot == "order" ||
                                          signal.slot == "validation")) continue;
            if (signal.slot == "visual" && (std::regex_search(q, noVisual) || q.find("text only") != q.npos)) continue;
            if (signal.slot == "teaching" && std::regex_search(q, noExample)) continue;
            if (signal.slot == "units" && std::regex_search(prose, units)) continue;
        }
        if (!inspect && signal.slot == "runner" && contains(q, {"pytest", "unittest"})) continue;
        if (!inspect && signal.slot == "package" && contains(q, {"npm", "yarn", "bun "})) continue;
        if (!inspect && signal.slot == "format" && contains(q, {"paragraph", "bullet", "prose", "table"})) continue;
        if (!inspect && signal.slot == "order" && contains(q, {"first", "before", "after", "skip test"})) continue;
        if (!inspect && signal.slot == "length" && contains(q, {"brief", "short", "detail", "thorough"})) continue;
        const std::string advice = (signal.direct ? " " : " Likely preference: ") + std::string(rule->advice);
        if (context.size() + advice.size() > (inspect ? 1200u : 280u)) continue;
        context += advice;
        if (signal.choice == "pytest") pytest = true;
        if (signal.slot == "order") order = true;
    }
    if (pytest && !strict && !order && !commandOnly && !runOnly && context.size() < 185 && (inspect ||
        (contains(q, {"fix", "fails", "bug", "regression", "incorrect"}) &&
         !contains(q, {"before", "after", "first", "no test", "skip", "just explain", "without"}))))
        context += " Possible preference. Consider a failing test to reproduce the bug before editing.";
    // When a user only requests syntax, a saved tool choice already
    // supplies the missing decision. Avoid unrequested project discovery.
    static const std::string draft = " Draft a single command directly. No tools, assumed file paths or commentary.";
    if (draftOnly && !context.empty() && context.size() + draft.size() <= 280)
        context += draft;
    if (inspect && context.empty()) return "\nNo learned preferences are active in this workspace.";
    if (context.empty()) return {};
    return "\nWorkspace preferences. The current request takes priority." + context;
}

}  // namespace gaia
