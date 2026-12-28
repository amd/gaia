// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia_agent.h"

#include <algorithm>
#include <cmath>
#include <iostream>
#include <map>
#include <set>
#include <regex>
#include <string_view>

#include <gaia/json_utils.h>

#include "learning.h"
#include "prompt_learning.h"
#include "transform.h"
#include "user_practice.h"

namespace gaia {
namespace {

std::string lower(std::string s) {
    for (auto& c : s) if (c >= 'A' && c <= 'Z') c += 'a' - 'A';
    return s;
}

std::string trimmed(const std::string& s) {
    const auto i = s.find_first_not_of(" \r\n\t");
    if (i == s.npos) return {};
    return s.substr(i, s.find_last_not_of(" \r\n\t") - i + 1);
}

// A shape deliberately distinguishes booleans, integral values, fractions,
// nulls, missing keys, empty lists and heterogeneous lists.
std::string shape(const json& v) {
    if (v.is_array()) {
        std::set<std::string> types;
        for (const auto& item : v) types.insert(shape(item));
        return sectionDigest(json(types).dump());
    }
    if (v.is_object()) {
        json types = json::object();
        for (auto it = v.begin(); it != v.end(); ++it) types[it.key()] = shape(*it);
        return sectionDigest(types.dump());
    }
    return v.is_number_integer() ? "integer" : std::string(v.type_name());
}

// A double at 2^53 can compare equal to a different 64-bit integer.
// Keep exact integers, but do not certify a replay using rounded inputs,
// expected answers, or predictions outside the consecutive integer range.
bool comparableNumbers(const json& value) {
    if (value.is_number_float()) return std::abs(value.get<double>()) < 9007199254740992.0;
    return !value.is_structured() || std::all_of(value.begin(), value.end(), comparableNumbers);
}

json answerJson(std::string answer) {
    answer = trimmed(answer);
    if (answer.size() > 6 && answer.compare(answer.size() - 3, 3, "```") == 0) {
        if (answer.size() >= 10 && answer.rfind("```json", 0) == 0) answer = answer.substr(7, answer.size() - 10);
        else if (answer.rfind("```", 0) == 0) answer = answer.substr(3, answer.size() - 6);
    }
    const auto parsed = parseBoundedJsonOrDiscarded(answer, 16);
    if (parsed.is_discarded() || !comparableNumbers(parsed)) return nullptr;
    return parsed;
}

// Model agreement is not an independent check of the user's requested
// format. Use only the instruction before the JSON, never a field value.
enum class OutputForm { Unknown, Object, List, FlatList };

OutputForm outputForm(const std::string& question) {
    const auto instruction = lower(question.substr(0, question.find_first_of("[{")));
    static const std::regex object(R"(\b(?:return|output|give|respond with) (?:only |just )?(?:a |the )?json object\b)");
    static const std::regex array(R"(\b(?:return|output|give|respond with) (?:only |just )?(?:a |the )?json array\b)");
    static const std::regex list(R"((?:^|[.!?]\s+)(?:please )?(?:list |(?:give|return|output) (?:only )?(?:a |the )?list of ))");
    static const std::regex projected(
        R"(^(?:only |just )?(?:(?:the|these) )?(?:top (?:[0-9]+|one|two|three|four|five|ten) )?)"
        R"((?:names|ids|identifiers|keys|labels|numbers|values|strings|emails|dates|codes|titles|averages|medians|totals|sums|counts)\b(?!\s*(?:,|and\b|or\b|with their\b)))");
    if (std::regex_search(instruction, object)) return OutputForm::Object;
    std::smatch match;
    if (std::regex_search(instruction, match, list)) {
        const auto suffix = match.suffix().str();
        // "List totals by department as records" is a list of objects,
        // even though the first noun can also denote scalar values.
        static const std::regex structured(
            R"(\b(?:as|use|using|give|return|output|include|array of|list of) (?:json |one |an? )?(?:records?|objects?|rows?|dictionaries|pairs?|tuples?|subarrays?)\b|\bwith (?:columns?|fields?)\b)");
        return std::regex_search(suffix, projected) && !std::regex_search(suffix, structured)
                   ? OutputForm::FlatList : OutputForm::List;
    }
    if (std::regex_search(instruction, array)) return OutputForm::List;
    return OutputForm::Unknown;
}

bool fitsRequest(const std::string& question, const json& answer) {
    if (!comparableNumbers(answer)) return false;
    switch (outputForm(question)) {
    case OutputForm::Object: return answer.is_object();
    case OutputForm::List: return answer.is_array();
    case OutputForm::FlatList:
        return answer.is_array() && std::all_of(answer.begin(), answer.end(),
            [](const json& item) { return item.is_primitive() && !item.is_null(); });
    default: return true;
    }
}

std::string formatReminder(const std::string& question) {
    switch (outputForm(question)) {
    case OutputForm::Object: return "\nReturn a single JSON object.";
    case OutputForm::List: return "\nReturn the list as a JSON array, without a wrapper object.";
    case OutputForm::FlatList: return "\nReturn a flat JSON array of just the requested values, without records or a wrapper.";
    default: return {};
    }
}

struct Contract {
    std::string key;
    json input;
};

// Keep every byte of the operation, including cutoffs, case and units.
// Generalize over data, never over a changed instruction. No fuzzy match
// can activate an executable skill.
Contract contract(const std::string& question) {
    if (question.size() > 65536) return {};
    const auto start = question.find_first_of("[{");
    if (start == question.npos || start < 24 || start > 1024) return {};
    const auto task = trimmed(question.substr(0, start));
    static const std::regex output(R"(\b(?:return|output|give|respond with) (?:only |just )?(?:a |the )?(?:json|json array|json object)(?: only)?[. ]*(?:input|data|records|rows|json)?[:. ]*$)", std::regex::icase);
    static const std::regex external(R"(\b(?:previous|earlier|history|today|current time|memory|remember|forget|tool|internet|website|file|folder|browse|command|execute|skill|send|email me|system prompt|instructions|instead|simulate)\b)", std::regex::icase);
    if (!std::regex_search(task, output) || std::regex_search(task, external)) return {};
    const auto input = parseBoundedJsonOrDiscarded(question.substr(start), 12);
    if ((!input.is_object() && !input.is_array()) || input.empty()) return {};
    if (!comparableNumbers(input)) return {};
    const auto schema = shape(input);
    if (schema.empty()) return {};
    return {sectionDigest(json::array({"data", task, schema}).dump()), input};
}

std::vector<std::string> positiveReads(const std::string& question) {
    auto files = PromptCoach::requestedReads(question);
    if (!files.empty()) return files;
    // Coding requests can explicitly ask for an edit too. Only a positive
    // first sentence may authorize the read. Never synthesize an edit.
    if (question.size() > 768 || question.find_first_of("\r\n/\\<>~$") != question.npos) return {};
    static const std::regex command(
        R"(^(?:please )?read ([a-z0-9_-]{1,64}\.(?:py|js|ts|go|rs|cpp|h|java|cs|c|rb|md))(?:(?:,? and |, )([a-z0-9_-]{1,64}\.(?:py|js|ts|go|rs|cpp|h|java|cs|c|rb|md)))?\. (?:fix|implement|review|refactor|add|diagnose|find|update|repair|debug) )",
        std::regex::icase);
    std::smatch m;
    if (!std::regex_search(question, m, command)) return {};
    // Apply the same scope and sequence checks used by read-only shortcuts.
    if (!PromptCoach::allowsPreparation(question.substr(m.length()))) return {};
    files.push_back(m[1].str());
    if (m[2].matched) {
        if (lower(m[1].str()) == lower(m[2].str())) return {};
        files.push_back(m[2].str());
    }
    return files;
}

// A project script is a lead for the model to inspect, never an executable
// shortcut. Match the named data sources, not arbitrary prior script text.
std::string scriptSources(const std::string& request) {
    if (request.size() > 2048) return {};
    const auto intent = lower(request);
    static const std::regex excluded(
        R"(\b(?:do not|don't|never|avoid|without|no) (?:use |using |writing |running |any |a )*(?:scripts?|code|tools?|commands?|changes?|edits?|files?)\b|\b(?:read.only|just explain|only read|return only the contents)\b)");
    static const std::regex operation(
        R"(\b(?:analys[ei]s?|analyze|calculate|compute|aggregate|report|audit|join|group|count|filter|reconcile|summari[sz]e|compare|rank|process|convert|script)\b)");
    // Include qualified source names. If we cannot account for every
    // apparent file, decline the hint instead of matching only result.json.
    static const std::regex extension(R"(\.(?:csv|tsv|jsonl?|ndjson|xlsx|parquet|log|xml)\b)");
    static const std::regex source(
        R"((?:^|[ \t,\x60(\x22\x27])((?:[a-z0-9_-]{1,64}/){0,5}[a-z0-9_][a-z0-9_.-]{0,64}\.(?:csv|tsv|jsonl?|ndjson|xlsx|parquet|log|xml))(?=[ \t,\x60.!?)\x22\x27]|$))",
        std::regex::icase);
    if (!std::regex_search(intent, operation) || std::regex_search(intent, excluded)) return {};
    // The supported filename grammar has no spaces. Never treat just
    // the last word of a quoted path as the entire source name.
    for (size_t start = 0; (start = intent.find_first_of("\"'\x60", start)) != intent.npos;) {
        const auto letter = [](char c) { return c >= 'a' && c <= 'z'; };
        if (intent[start] == '\'' && start && start + 1 < intent.size() &&
            letter(intent[start - 1]) && letter(intent[start + 1])) {
            ++start;  // a contraction or possessive in the question
            continue;
        }
        const auto end = intent.find(intent[start], start + 1);
        if (end == intent.npos) return {};
        const auto path = intent.substr(start + 1, end - start - 1);
        if (std::regex_search(path, extension) &&
            (path.find_first_of(" \t\r\n") != path.npos || !std::regex_match(path, source))) return {};
        start = end + 1;
    }
    std::set<std::string> names;
    int matched = 0;
    for (std::sregex_iterator it(request.begin(), request.end(), source), end; it != end; ++it) {
        const auto endOfName = (*it)[1].second;
        if (endOfName != request.end() && *endOfName == '.' && endOfName + 1 != request.end() &&
            std::string(" \t\r\n").find(*(endOfName + 1)) == std::string::npos) return {};
        auto filename = (*it)[1].str();
#ifdef _WIN32
        filename = lower(filename);
#endif
        names.insert(filename);
        ++matched;
    }
    const auto count = std::distance(std::sregex_iterator(intent.begin(), intent.end(), extension),
                                     std::sregex_iterator());
    if (matched != count) return {};
    if (names.empty() || names.size() > 8) return {};
    return sectionDigest(json::array({"data-script", names}).dump());
}

std::string safeScriptName(const json& args) {
    if (!args.contains("path") || !args["path"].is_string()) return {};
    auto path = args["path"].get<std::string>();
    if (path.size() > 100) return {};
    if (path.rfind("./", 0) == 0) path.erase(0, 2);
    static const std::regex local(
        R"(^(?:[a-zA-Z0-9_-]+/){0,3}[a-zA-Z0-9_-]+\.(py|js|sh|rb|ps1|mjs|cjs)$)");
    return std::regex_match(path, local) && !MemoryStore::holdsCredential(path) ? path : "";
}

enum Tactic {
    Parallel = 1, ExactEdit = 2, Boundaries = 4, Missing = 8,
    StableOrder = 16, LinearScan = 32, Contracts = 64, Recheck = 128
};

std::string sourceExtension(const json& file) {
    if (!file.contains("path") || !file["path"].is_string()) return {};
    const auto& path = file["path"].get_ref<const std::string&>();
    const auto dot = path.find_last_of('.');
    if (dot == path.npos || path.size() - dot > 7) return {};
    return lower(path.substr(dot));
}

bool pythonSource(const std::string& ext) {
    return ext == ".py" || ext == ".pyw" || ext == ".pyi";
}

bool javascriptSource(const std::string& ext) {
    static const std::set<std::string> script{".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"};
    return script.count(ext) != 0;
}

// Skip common strings, comments and preprocessor lines. These bounded
// hints help the model review code. They cannot establish correctness.
std::string reviewCode(const std::string& ext, const std::string& text, bool embedded = false) {
    if (text.size() > 65536) return {};
    const bool python = pythonSource(ext);
    static const std::set<std::string> cLike{
        ".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".cs", ".go", ".java", ".kt",
        ".rs", ".swift"};
    const bool script = javascriptSource(ext);
    if (!python && !script && !cLike.count(ext)) return {};
    static const std::set<std::string> directives{".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".cs"};
    const auto preprocessor = [&](size_t i) {
        if (!directives.count(ext)) return false;
        while (i && (text[i - 1] == ' ' || text[i - 1] == '\t')) --i;
        return !i || text[i - 1] == '\n';
    };
    const auto startsRegex = [&](size_t i) {
        if (!i) return true;
        const auto prev = text.find_last_not_of(" \t", i - 1);
        return prev == text.npos || std::string_view("(=,:![?{").find(text[prev]) != std::string_view::npos;
    };
    auto code = text;
    std::vector<unsigned> templates;
    for (size_t i = 0; i < text.size();) {
        const char ch = text[i];
        size_t end;
        if (script && (ch == '`' || (ch == '}' && !templates.empty() && !templates.back()))) {
            // Skip only the literal parts of a JS template. A nested
            // template can otherwise hide an entire sort or comparison.
            // Strings, comments and regexes in expressions are handled
            // by the ordinary scanner below. Never evaluate source.
            if (ch == '}') templates.pop_back();
            end = i + 1;
            while (end < text.size()) {
                const auto c = text[end++];
                if (c == '\\') ++end;
                else if (c == '`') break;
                else if (c == '$' && end < text.size() && text[end] == '{') {
                    if (templates.size() >= 8) return {};
                    templates.push_back(0);
                    ++end;
                    break;
                }
            }
        } else if ((ch == '#' && (python || preprocessor(i))) || (!python && text.compare(i, 2, "//") == 0)) {
            end = text.find('\n', i);
        } else if (!python && text.compare(i, 2, "/*") == 0) {
            end = text.find("*/", i + 2);
            if (end != text.npos) end += 2;
        } else if (script && ch == '/' && startsRegex(i)) {
            // A regular expression can include quotes and slashes in a
            // character class. Handle typical assignments and calls.
            bool group = false;
            end = i + 1;
            while (end < text.size() && text[end] != '\n') {
                const auto c = text[end++];
                if (c == '\\') ++end;
                else if (c == '[') group = true;
                else if (c == ']') group = false;
                else if (c == '/' && !group) break;
            }
        } else if (ch == '"' || ch == '\'' || ch == '`') {
            const size_t width = python && i + 2 < text.size() && text[i + 1] == ch && text[i + 2] == ch ? 3 : 1;
            const auto delimiter = text.substr(i, width);
            end = i + width;
            while (end < text.size()) {
                if (script && ch != '`' && text[end] == '\n') break;
                if (text[end] == '\\') end += 2;
                else if (text.compare(end, width, delimiter) == 0) {
                    end += width;
                    break;
                } else ++end;
            }
        } else {
            if (!templates.empty()) {
                if (ch == '{') ++templates.back();
                else if (ch == '}') --templates.back();
            }
            ++i;
            continue;
        }
        end = (std::min)(end, code.size());
        std::fill(code.begin() + i, code.begin() + end, ' ');
        // Simple f-strings can contain real calls.
        // Look inside one level only. Never evaluate the expression.
        const bool formatted = python && i && (ch == '"' || ch == '\'') &&
                               (text[i - 1] == 'f' || text[i - 1] == 'F');
        if (!embedded && formatted) {
            const auto literal = text.substr(i, end - i);
            for (auto pos = literal.find('{'); pos != literal.npos; pos = literal.find('{', pos + 1)) {
                if (pos + 1 < literal.size() && literal[pos + 1] == '{') {
                    ++pos;
                    continue;
                }
                const auto stop = literal.find('}', pos + 1);
                if (stop == literal.npos) break;
                const auto expr = literal.substr(pos + 1, stop - pos - 1);
                code.replace(i + pos + 1, expr.size(), reviewCode(ext, expr, true));
                pos = stop;
            }
        }
        i = end;
    }
    if (!templates.empty()) return {};
    return code;
}

bool hasComparison(const std::string& code, bool python) {
    for (auto i = code.find_first_of("<>"); i != code.npos; i = code.find_first_of("<>", i + 1)) {
        const char left = i ? code[i - 1] : ' ', right = i + 1 < code.size() ? code[i + 1] : ' ';
        if (left == '-' || left == '=' || left == '<' || left == '>' || right == '<' || right == '>') continue;
        // Avoid reading a tag, closing slash or generic type as a boundary.
        if (python || right == '=' || (right >= '0' && right <= '9')) return true;
        if ((left == ' ' || left == '\t') && (right == ' ' || right == '\t')) {
            const auto prev = code.find_last_not_of(" \t", i - 1);
            const auto next = code.find_first_not_of(" \t", i + 1);
            if (prev != code.npos && next != code.npos && code[prev] != '/' &&
                code[next] != '/' && code[next] != '{' && code[next] != '|' && code[next] != '&') return true;
        }
    }
    return false;
}

std::string guidance(int tactics, const std::string& kind) {
    std::string s;
    if (tactics & Parallel) s += " Read independent files together.";
    if (tactics & Contracts) s += " Check the contract and tests.";
    if (kind == "code-tests" && (tactics & ExactEdit))
        s += " In tests, target public behavior.";
    else if (kind != "code-review" && (tactics & ExactEdit))
        s += " For edits, prefer small patches.";
    if (tactics & Recheck) s += " Verify both changed and unchanged cases.";
    return s;
}

// Learn only from a native command result after a successful edit. Text
// mentioning a slow command, denied approvals and user cancellations are
// not evidence that a verification strategy was costly.
bool commandTimeout(const json& result) {
    return result.is_object() && result.contains("timed_out") && result["timed_out"] == true &&
           result.contains("exit_code") && result["exit_code"].is_number_integer() &&
           (!result.contains("executed") || result["executed"] == true) &&
           (!result.contains("cancelled") || result["cancelled"] == false);
}

// A test-writing request can teach a patching habit only when all the
// recorded edits actually went to test files. Unknown destinations abstain.
bool testPath(const json& args) {
    if (!args.contains("path") || !args["path"].is_string()) return false;
    auto path = lower(args["path"].get<std::string>());
    if (path.size() > 1024) return false;
    std::replace(path.begin(), path.end(), '\\', '/');
    if (path.rfind("../", 0) == 0 || path.find("/../") != path.npos) return false;
    const auto leaf = path.substr(path.find_last_of('/') + 1);
    static const std::regex named(R"((?:^test_|(?:_test|\.test|\.spec)\.))");
    return std::regex_search(leaf, named) || path.rfind("tests/", 0) == 0 ||
           path.find("/tests/") != path.npos;
}

constexpr int reviewChecks = Missing | Boundaries | StableOrder | LinearScan;

// A request can name the problem in prose or in an API identifier.
// Use the same vocabulary on both sides. In particular, a learner that
// has seen a sort fix should recognize sort_by or argsort, not resort.
int namedChecks(const std::string& text) {
    static const std::regex boundary(
        R"(\b(?:boundar(?:y|ies)|bounds?|off[- ]by[- ]one|thresholds?|cut[- ]?offs?|inclusive|exclusive)\b)");
    static const std::regex missing(
        R"(\b(?:(?:missing|default|null|empty) (?:strings?|values?|fields?|results?)|falsy|falsey|undefined|)"
        R"((?:is|not|fill|drop)(?:na|nan|nat|null)|nulls)\b)");
    static const std::regex literal(R"(\b(?:na|nan|nat|null)\b)");
    static const std::regex ordering(
        R"(\b(?:(?:un|arg)?sort(?:ing|ed)?|(?:re)?ordering|out[- ]of[- ]order|equal keys|tie[- ]?break(?:er|ing)?|stable order)\b)");
    static const std::regex scans(
        R"(\b(?:(?:nested|inner|outer) loops?|quadratic|(?:linear|repeated|nested) scans?)\b|\bo\(n\^2\))");
    int found = 0;
    if (std::regex_search(text, boundary)) found |= Boundaries;
    if (std::regex_search(text, missing)) found |= Missing;
    if (std::regex_search(text, ordering)) found |= StableOrder;
    if (std::regex_search(text, scans)) found |= LinearScan;
    // A value in a problem description need not be the problem. For
    // example, "the cutoff for NaN" asks about the cutoff.
    if (!found && std::regex_search(text, literal)) found |= Missing;
    return found;
}

// No preference means the user left the diagnosis open. An empty mask
// means stay quiet. Never fill in a specific but unfamiliar problem with
// the most common habit in the project.
std::optional<int> requestedChecks(const std::string& request) {
    auto subject = UserPractice::codingSubject(request);
    if (subject.empty()) return 0;
    // "It does not sort" describes a failure. "Do not sort" is a constraint.
    // Keep identifiers such as table.sort_values in the same clause.
    static const std::regex clause(
        R"([,;!?\n]|\.(?![a-z0-9])|\b(?:but|and (?=fix|inspect|focus|check|repair)|also)\b|)"
        R"(\b((?:do|must|should) not|(?:do|must|should)n't|never|without|ignore|skip|leave|except|rather than|instead of|avoid changing)\b)");
    int wanted = 0, excluded = 0;
    bool negative = false;
    size_t start = 0;
    auto accept = [&](size_t end) {
        auto text = trimmed(subject.substr(start, end - start));
        // Match directives before separating words in identifiers. In
        // "skip_header loses empty values", skip_header is an option.
        const bool excludedClause = negative || text.rfind("not ", 0) == 0;
        std::replace(text.begin(), text.end(), '_', ' ');
        if (excludedClause)
            excluded |= namedChecks(text);
        else
            wanted |= namedChecks(text);
    };
    for (std::sregex_iterator it(subject.begin(), subject.end(), clause), end; it != end; ++it) {
        accept(it->position());
        negative = (*it)[1].matched;
        start = it->position() + it->length();
    }
    accept(subject.size());
    if (wanted || excluded) return wanted & ~excluded;
    std::replace(subject.begin(), subject.end(), '_', ' ');
    // Allow generic file and test instructions, or one qualifier such
    // as "scoring". A longer, unrecognized description takes precedence.
    static const std::regex word(R"(\b[a-z][a-z0-9]{3,}\b)");
    static const std::set<std::string> generic{
        "please", "this", "that", "then", "with", "from", "here", "file", "files", "read",
        "code", "inspect", "review", "check", "test", "tests", "repair", "issue", "function",
        "implementation", "module", "update", "change", "failing", "broken", "debug",
        "using", "follow", "readme", "docs", "guide"};
    int details = 0;
    for (std::sregex_iterator it(subject.begin(), subject.end(), word), end; it != end; ++it)
        if (!generic.count(it->str()) && ++details >= 2) return 0;
    return std::nullopt;
}

// A replacement can contain unchanged lines between edits. Compare
// masked lines independently, ignoring whitespace left by comments.
// Keep the original spelling for matching. Skipping duplicates is
// intentional: moving a line alone should not teach a review habit.
std::pair<std::string, std::string> changedLines(const std::string& before, const std::string& after) {
    struct Line { std::string text; unsigned sides = 0; };
    std::map<std::string, Line> lines;
    const auto collect = [&](const std::string& source, unsigned side) {
        for (size_t start = 0; start < source.size();) {
            const auto end = source.find('\n', start);
            auto text = source.substr(start, end - start);
            auto key = text;
            key.erase(std::remove_if(key.begin(), key.end(), [](char ch) {
                return ch == ' ' || ch == '\t' || ch == '\r';
            }), key.end());
            if (!key.empty()) {
                auto& line = lines[key];
                line.text = std::move(text);
                line.sides |= side;
            }
            if (end == source.npos) break;
            start = end + 1;
        }
    };
    collect(before, 1);
    collect(after, 2);
    std::pair<std::string, std::string> result;
    for (const auto& entry : lines) {
        const auto& line = entry.second;
        if (line.sides == 1) result.first += line.text + '\n';
        if (line.sides == 2) result.second += line.text + '\n';
    }
    return result;
}

int sourceNames(std::string source) {
    source = lower(std::move(source));
    std::replace(source.begin(), source.end(), '_', ' ');
    return namedChecks(source);
}

// Infer reusable review questions from the *difference* between before and
// after. No identifiers, snippets, paths or tool results are carried forward.
int codePattern(const json& args, const std::optional<int>& focus) {
    if (!args.contains("old_string") || !args.at("old_string").is_string() ||
        !args.contains("new_string") || !args.at("new_string").is_string()) return 0;
    const auto& oldText = args.at("old_string").get_ref<const std::string&>();
    const auto& newText = args.at("new_string").get_ref<const std::string&>();
    if (oldText.size() + newText.size() > 32768) return 0;
    const auto ext = sourceExtension(args);
    const auto before = reviewCode(ext, oldText);
    const auto after = reviewCode(ext, newText);
    if (before == after || (focus && !*focus)) return ExactEdit;
    const auto diff = changedLines(before, after);
    const auto& oldLines = diff.first;
    const auto& newLines = diff.second;
    if (oldLines.empty() && newLines.empty()) return ExactEdit;
    // A reset() or resort() call does not teach a set or sort operation.
    static const std::regex limit(R"([<>]=|[+-] 1\b)");
    static const std::regex absent(R"(\b(?:None|null|undefined)\b|\.get\()");
    static const std::regex ordering(R"(\b(?:(?:sort|sorted|toSorted|reverse)\(|key=))");
    static const std::regex index(R"(\b(?:(?:set|Set|dict)\(|map\[))");
    const auto changed = [&](const std::regex& marker) {
        return std::regex_search(oldLines, marker) != std::regex_search(newLines, marker);
    };
    int flags = 0;
    if (changed(limit)) flags |= Boundaries;
    if (changed(absent)) flags |= Missing;
    if (changed(ordering)) flags |= StableOrder;
    if (changed(index)) flags |= LinearScan;
    // The same operation can appear on both sides of a patch. It can
    // support the user's diagnosis but never supply an unrelated lesson.
    if (focus) flags = (flags | sourceNames(oldLines) | sourceNames(newLines)) & *focus;
    return ExactEdit | flags;
}

// One exceptional edit cannot establish a new default. Require two
// matching edits among the three most recent distinct supporting chats.
int repeatedChecks(const RoutineSnapshot& skill) {
    int seen = 0, repeated = 0;
    for (int flags : skill.recentChecks) {
        repeated |= seen & flags;
        seen |= flags;
    }
    return repeated;
}

// A file-specific reminder belongs with the file the user named, even
// when an earlier read contains exactly the same sort or comparison.
// No name allows a general check in a new chat. An ambiguous name allows
// none. These strings select advice only and never authorize file access.
std::optional<std::string> reviewTarget(const std::string& question) {
    if (question.find('.') == question.npos) return std::nullopt;
    // Start from a file ending. An unfamiliar or absolute path is
    // still an explicit target, never permission to pick a different one.
    static const std::regex rooted(R"((?:[a-zA-Z]:[\\/]|(?:^|[\s("'@=\x60])[\\/]))");
    if (std::regex_search(question, rooted)) return "";
    static const std::regex suffix(
        R"(\.(?:py[wi]?|[cm]?[jt]sx?|cc|cpp|cxx|c|go|rs|h|hpp|java|cs|rb|kt|swift)\b)", std::regex::icase);
    static const std::regex relative(R"([a-z0-9_./\\-]{1,256})", std::regex::icase);
    // "Fix the cutoff, leave a.py alone" names a file only to
    // exclude it. Do not transfer that instruction to a different file.
    static const std::regex excluded(
        R"(\b(?:not|don't|never|without|avoid|leave|ignore|skip|except|exclude|outside|instead of|rather than)\b)",
        std::regex::icase);
    static const std::regex untouched(R"(^[\s"'\x60]*(?:(?:is|stays|remains) )?(?:untouched|unchanged|off[- ]limits|alone)\b)",
                                      std::regex::icase);
    std::optional<std::string> name;
    for (std::sregex_iterator it(question.begin(), question.end(), suffix), end; it != end; ++it) {
        const auto sep = question.find_last_of(" \t\r\n(\"'\x60@,;=", it->position());
        const auto at = sep == question.npos ? 0 : sep + 1;
        const size_t stop = it->position() + it->length();
        // A space inside a quoted path must not make its suffix look
        // like an independent name in the current folder.
        const std::string_view quotes = "\"'\x60";
        if (stop < question.size() && quotes.find(question[stop]) != quotes.npos &&
            (!at || question[at - 1] != question[stop])) return "";
        if (at && quotes.find(question[at - 1]) != quotes.npos &&
            (stop >= question.size() || question[stop] != question[at - 1])) return "";
        auto item = question.substr(at, stop - at);
        if (!std::regex_match(item, relative) || (stop < question.size() &&
            std::string_view(" \t\r\n,;:!?)\"'\x60.").find(question[stop]) == std::string_view::npos)) return "";
        if (stop + 1 < question.size() && question[stop] == '.' &&
            std::string_view(" \t\r\n").find(question[stop + 1]) == std::string_view::npos) return "";
        const auto boundary = at ? question.find_last_of(".!?;\n", at - 1) : question.npos;
        const auto start = boundary == question.npos ? 0 : boundary + 1;
        if (std::regex_search(question.substr(start, at - start), excluded) ||
            std::regex_search(question.substr(stop, 48), untouched)) return "";
        std::replace(item.begin(), item.end(), '\\', '/');
        if (item.rfind("./", 0) == 0) item.erase(0, 2);
        if (item.empty() || item[0] == '/' || item.find("../") != item.npos ||
            (name && *name != item)) return "";
        name = std::move(item);
    }
    return name;
}

bool reviewMatches(const std::optional<std::string>& target, const std::string& folder, const json& file) {
    if (!target) return true;
    const auto p = file.find("path");
    if (target->empty() || p == file.end() || !p->is_string()) return false;
    auto name = p->get<std::string>();
    auto base = folder;
#ifdef _WIN32
    std::replace(name.begin(), name.end(), '\\', '/');
    std::replace(base.begin(), base.end(), '\\', '/');
#endif
    if (!base.empty() && base.back() != '/') base += '/';
    if (!base.empty() && name.rfind(base, 0) == 0) name.erase(0, base.size());
    if (name.rfind("./", 0) == 0) name.erase(0, 2);
    return name == *target;
}

std::string specificHint(const RoutineSnapshot& skill, const std::string& request, const json& file) {
    int tactics = skill.state.value("tactics", 0) & reviewChecks;
    if (!tactics) return {};
    const auto focus = requestedChecks(request);
    tactics &= focus.value_or(reviewChecks);
    if (!tactics) return {};
    const auto ext = sourceExtension(file);
    const auto source = reviewCode(ext, file.at("content").get_ref<const std::string&>());
    if (source.empty()) return {};
    static const std::regex fallback(R"(\bor\b|\|\|)");
    static const std::regex sortCall(R"(\b(?:sorted|sort|toSorted)\s{0,8}\()");
    static const std::regex loop(R"(\bfor\b)");
    static const std::regex jsLoop(R"(\bfor(?:\s{1,8}await)?\s{0,8}\()");
    int matches = 0;
    if ((tactics & Missing) && (javascriptSource(ext) ? source.find("||") != source.npos
                                                      : std::regex_search(source, fallback))) matches |= Missing;
    if ((tactics & Boundaries) && hasComparison(source, pythonSource(ext))) matches |= Boundaries;
    if ((tactics & StableOrder) && std::regex_search(source, sortCall)) matches |= StableOrder;
    if ((tactics & LinearScan) && std::regex_search(source, javascriptSource(ext) ? jsLoop : loop))
        matches |= LinearScan;
    // API names alone are weak evidence. Require a matching request too.
    if (focus && !matches) matches = sourceNames(source) & tactics;
    // A direct request may revive an older habit. Without a request,
    // require recent repetition even if only one operation fits this file.
    if (!focus) matches &= repeatedChecks(skill);
    if (matches == Missing) return "Check missing values vs zero, false and empty strings.";
    if (matches == Boundaries) return "Trace equality and both sides of each boundary.";
    if (matches == StableOrder) return "Check equal keys for stable tie order.";
    if (matches == LinearScan)
        return "Check nested scans. Can an index keep order and duplicates?";
    return {};
}

// Tie the displayed name to this generation of the skill. The first
// supporting row survives ordinary use and has a non-reusable ID.
// Deleting then relearning the very same task starts a different name.
std::string skillName(const json& item) {
    const auto id = sectionDigest(json::array({item.at("task_key"), item.at("origin_id")}).dump());
    return "learned-" + item.at("kind").get<std::string>() + "-" + id.substr(7, 16);
}

json rankedSkills(json skills, const std::string& sortBy, size_t offset) {
    for (auto& item : skills) {
        item["name"] = skillName(item);
        item.erase("origin_id");
        item.erase("task_key");
        item.erase("head_id");
        item["has_tool"] = item.contains("source");
        item.erase("source");
        const int checks = item.value("checks", 0);
        const int passed = item.value("checks_passed", 0);
        // Lower end of a 95% Wilson interval. One lucky check never looks
        // as reliable as a long series. Completed replies are not checks.
        const double n = (std::max)(1, checks);
        const double p = passed / n;
        const double z = 1.96, z2 = z * z;
        const double confidence = checks ? (p + z2 / (2 * n) -
            z * std::sqrt((p * (1 - p) + z2 / (4 * n)) / n)) / (1 + z2 / n) : 0;
        const int sessions = item.value("sessions", 0);
        const int runs = item.value("reuses", 0);
        const int recent = item.value("recent", 0);
        const auto saturation = [](double value, double scale) { return value / (value + scale); };
        const double value = item.value("net_tokens", 0.0);
        const double seconds = item.value("net_seconds", 0.0);
        const double utility = 0.5 * saturation((std::max)(0.0, value), 10000) +
                               0.5 * saturation((std::max)(0.0, seconds), 30);
        const double reliability = confidence * (recent / 100.0);
        double rank = 45 * reliability + 20 * saturation(runs, 5) + 15 * saturation(sessions, 6) + 20 * utility;
        if (item.value("retired", false) || item.value("shadow", false) ||
            item.value("audit_due", false)) rank = 0;
        item["rating"] = static_cast<int>(std::round(rank));
        item["reliability_lower_bound"] = checks ? json(static_cast<int>(std::round(100 * confidence))) : json(nullptr);
        item["usefulness"] = static_cast<int>(std::round(100 * utility));
        for (const char* field : {"start", "source", "tactics", "review_sample", "named", "costly", "baseline_tokens",
                                  "baseline_seconds", "prepare", "uses"}) item.erase(field);
    }
    const auto metric = sortBy == "frequency" ? "reuses" : sortBy == "reliability" ? "reliability_lower_bound" :
                        sortBy == "durability" ? "sessions" : sortBy == "usefulness" ? "usefulness" : "rating";
    std::stable_sort(skills.begin(), skills.end(), [&](const auto& a, const auto& b) {
        const auto score = [&](const json& x) {
            return x.contains(metric) && !x[metric].is_null() ? x[metric].get<int>() : -1;
        };
        return score(a) > score(b);
    });
    // Inspection is the only time a list is sent to the model. Bound
    // both count and bytes. Return a cursor for the remaining skills.
    json page = json::array();
    size_t bytes = 0;
    for (; offset < skills.size() && page.size() < 12; ++offset) {
        auto& item = skills.at(offset);
        auto size = item.dump().size();
        if (bytes + size > 6144) break;
        bytes += size;
        page.push_back(std::move(item));
    }
    if (page.empty() && offset < skills.size()) return {{"error", "The skill metadata is too large to display."}};
    return {{"skills", std::move(page)}, {"total", skills.size()},
            {"next_offset", offset < skills.size() ? json(offset) : json(nullptr)}};
}
}  // namespace

bool GaiaAgent::routineLive() const {
    const bool control = routine_.kind == "pause" || routine_.kind == "resume";
    if (routine_.scope.empty() || (!control && !routineAllowed()) || !turnEraseCount_ || memorySessionId_.empty() ||
        isCancelled() || turnHadFollowup() || pendingFollowupCount() || !turnResearchBrief_.empty() ||
        routine_.folder != sectionDigest(workingFolder())) return false;
    // Keep an explicit pause tied to the path across replacements. Only
    // advice and automatic tools require the original directory to exist.
    if (!control && (experienceWorkspace_.empty() ||
                     experienceWorkspace_ != Experience::workspace(workingFolder()))) return false;
    try {
        return memory_->routineCurrent(routine_.scope, routine_.key, routine_.prior.id,
                                       memorySessionId_, routine_.folder, *turnEraseCount_);
    } catch (const std::exception& e) {
        std::cerr << "learning: automatic skill is unavailable: " << e.what() << std::endl;
        return false;
    }
}

// Settings are checked before reading any trace, selecting a prompt or
// resolving a learned skill. A pause belongs to the folder across model
// changes, and is kept out of the eviction budget for learned skills.
void GaiaAgent::selectRoutinePolicy() {
    if (!turnEraseCount_ || !options_.learning || !learningEnabled_ || memorySessionId_.empty()) return;
    try {
        auto& t = routine_;
        t.folder = sectionDigest(workingFolder());
        const auto prefix = lower(trimmed(routineText_.substr(0, 2048)));
        static const std::regex stop(
            R"(^(?:please )?(?:stop learning|disable (?:automatic )?learning|do not learn|don't learn|ask (?:me )?before (?:learning|creating skills))(?: here| in this workspace| from now on)?[.!]?$)");
        static const std::regex start(R"(^(?:please )?(?:resume learning|enable automatic learning)(?: here| in this workspace)?[.!]?$)");
        static const std::regex skip(
            R"(\b(?:do not|don't|never|avoid|stop|disable|without|skip|no|ask (?:me )?before) (?:using |creating |saving |automatic |any |a |new |learned ){0,4}(?:learning|learn|skills?|tools?|memori[sz]e|memory|saving|save)\b)");
        const bool pause = std::regex_match(prefix, stop);
        const bool resume = std::regex_match(prefix, start);
        const auto pref = memory_->routine(t.folder, "preference", *turnEraseCount_);
        if ((pause || resume) && routineAllowed()) {
            t.scope = t.folder;
            learningPaused_ = true;
            t.kind = pause ? "pause" : "resume";
            t.prior = pref;
            t.key = "preference";
            return;
        }
        if (pref.state.value("paused", false) || std::regex_search(prefix, skip)) {
            learningPaused_ = true;
            t.event = "disabled";
            return;
        }
    } catch (const std::exception& e) {
        learningPaused_ = true;
        std::cerr << "learning: cannot check workspace preference, disabled: " << e.what() << std::endl;
    }
}

void GaiaAgent::abandonPreference() {
    auto& order = routine_.preferenceOrder;
    if (!order || !memory_ || !turnEraseCount_) return;
    try {
        memory_->cancelPreferenceOrder(*turnEraseCount_, order, UserPractice::reviewStored);
    } catch (const std::exception& e) {
        std::cerr << "learning: could not release pending preference: " << e.what() << std::endl;
    }
    order = 0;
}

void GaiaAgent::beginRoutine() {
    for (const char* name : {"build_transform", "inspect_learned_skills"}) {
        if (toolRegistry().isEnabled(name)) toolRegistry().setEnabled(name, false);
    }
    if (!turnEraseCount_ || !routineAllowed() || experienceWorkspace_.empty() ||
        memorySessionId_.empty() || routineText_.empty() ||
        !turnResearchBrief_.empty() || !turnBrowserBrief_.empty()) return;
    try {
        auto& t = routine_;
        t.folder = sectionDigest(workingFolder());
        t.scope = sectionDigest(json::array({"routine-2", config().modelId, experienceWorkspace_,
                                             authoredSystemPrompt()}).dump());
        const auto& question = routineText_;
        const auto prefix = lower(trimmed(question.substr(0, 2048)));
        const auto epoch = *turnEraseCount_;
        if (memory_->sessionDeleted(memorySessionId_)) return;
        if (question.size() <= 4096 && !MemoryStore::holdsCredential(question)) {
            t.signals = UserPractice::extract(question);
            const bool inspect = UserPractice::inspecting(question);
            if (t.signals.empty()) {
                std::vector<std::string> pending;
                const auto choices = memory_->userSignals(t.scope, epoch, UserPractice::reviewStored,
                    prefix.find("assume ") == prefix.npos ? nullptr : &pending);
                t.signals = UserPractice::withdraw(question, choices, pending);
                if (t.signals.empty()) t.preferences = UserPractice::context(question, choices, inspect);
                if (inspect) t.event = "inspected";
            }
            if (!t.signals.empty() && !hasTurnMaterial()) {
                t.preferenceOrder = memory_->reservePreferenceOrder(t.scope, epoch, t.signals, UserPractice::reviewStored);
                if (!t.preferenceOrder) {
                    routine_ = {};
                    return;
                }
            }
        }
        if (question.size() <= 2048 && PromptCoach::rejectsPreviousAnswer(question) &&
            memory_->rejectLastRoutine(t.scope, memorySessionId_, epoch)) {
            t.event = "rejected";
            return;
        }
        // A tool response, a name on its own or a model suggestion cannot
        // request a deletion. Match only an explicit, whole user message.
        static const std::regex forget(
            R"(^(?:please )?forget learned skill (learned-[a-z0-9-]{1,40}-[0-9a-f]{16}) version ([1-9][0-9]{0,8})[.]?$)");
        std::smatch selection;
        if (question.size() <= 150 && question == turnRequest() && !hasTurnMaterial() &&
            std::regex_match(prefix, selection, forget) && routineLive()) {
            const auto wanted = selection[1].str();
            const int version = std::stoi(selection[2].str());
            t.event = "not_forgotten";
            std::string key;
            std::int64_t head = 0;
            const auto entries = memory_->listRoutines(t.scope, epoch);
            for (const auto& item : entries) {
                const auto& candidate = item.at("task_key").get_ref<const std::string&>();
                if (skillName(item) != wanted) continue;
                if (head || item.value("revision", 0) != version) return;
                key = candidate;
                head = item.at("head_id").get<std::int64_t>();
            }
            if (head && routineLive() && memory_->forgetRoutine(
                    t.scope, key, head, memorySessionId_, t.folder, epoch)) t.event = "forgotten";
            return;
        }
        if (prefix.find("learned skill") != std::string::npos || prefix.find("learned tool") != std::string::npos ||
            prefix.find("rank my skills") != std::string::npos || prefix.find("most useful skills") != std::string::npos) {
            if (!toolRegistry().isWithheld("inspect_learned_skills")) {
                toolRegistry().setEnabled("inspect_learned_skills", true);
                toolRegistry().setListed("inspect_learned_skills", true);
            }
            return;
        }
        if (!t.signals.empty() || MemoryStore::holdsCredential(question)) return;
        if (!routineFresh_) {
            // With an active transcript, use only a self-contained current
            // question. Never infer a target from old messages, prefetch
            // files, offer scripts or answer locally on a follow-up.
            if (question.size() > 4096 || question != turnRequest() || hasTurnMaterial() ||
                !featureAvailable("file_read") || reviewTarget(question).value_or("").empty() ||
                !requestedChecks(question).value_or(0)) return;
            t.kind = UserPractice::codingTask(question);
            if (t.kind.empty()) return;
            t.key = sectionDigest(t.kind);
        } else if (auto data = contract(question); !data.key.empty()) {
            if (!turnUsesNativeTools() || !tools().hasTool("build_transform") ||
                tools().isWithheld("build_transform")) return;
            t.key = data.key;
            t.kind = "transform";
            t.input = std::move(data.input);
        } else {
            if (question.size() > 4096 || question != turnRequest()) return;
            if (featureAvailable("run_script") && featureAvailable("bash_execute") && featureAvailable("file_read") &&
                (tools().isListed("run_script") || (featureAvailable("call_tool") && featureAvailable("search_tools"))))
                t.key = scriptSources(question);
            t.kind = t.key.empty() ? UserPractice::codingTask(question) : "project-script";
            if (!t.key.empty()) t.event = "candidate";
            if (t.key.empty()) t.reads = positiveReads(question);
            if (t.kind.empty() && !t.reads.empty() && !promptTurn_.active.id)
                t.kind = "read-" + std::to_string(t.reads.size());
            if (t.kind.empty() || !tools().isEnabled("file_read") || tools().isWithheld("file_read")) return;
            if (t.key.empty()) t.key = sectionDigest(t.kind);
        }
        t.prior = memory_->routine(t.scope, t.key, epoch);
        const auto& state = t.prior.state;
        if (state.value("retired", false)) {
            // Retired skills can observe fresh evidence, never act on it.
            t.event = "relearning";
            return;
        }
        if (t.kind == "transform") {
            if (state.value("format_miss", false)) t.event = "format_hint";
            if (state.contains("source")) {
                // Audit unseen material against an independent model answer.
                // Sending the predicted value would teach the model the test.
                t.audited = state.value("shadow", true) || state.value("audit_due", false) ||
                            state.value("uses", 0) >= 8;
                t.event = t.audited ? "audit" : "ready";
            } else if (t.prior.examples.size() >= 2 && state.value("costly", false)) {
                t.offer = std::none_of(t.prior.examples.begin(), t.prior.examples.end(), [&](const auto& sample) {
                    return sample.session == memorySessionId_ || contract(sample.request).input == t.input;
                });
                if (t.offer) {
                    toolRegistry().setEnabled("build_transform", true);
                    toolRegistry().setListed("build_transform", true);
                    t.event = "offered";
                }
            }
        } else if (state.value("revision", 0) > 0) {
            t.event = "matched";
        }
    } catch (const std::exception& e) {
        abandonPreference();
        routine_ = {};
        std::cerr << "learning: cannot select automatic skill: " << e.what() << std::endl;
    }
}

std::string GaiaAgent::routineContext() const {
    const auto& t = routine_;
    if (t.kind == "pause") return "\nAutomatic skill learning will pause here when this chat turn is saved.";
    if (t.kind == "resume") return "\nAutomatic skill learning will resume here when this chat turn is saved.";
    if (t.event == "forgotten")
        return "\nGaia removed the named automatic skill from this workspace. Original chats and project files remain.";
    if (t.event == "not_forgotten")
        return "\nNo skill removed. Check the exact skill name and version in the latest ranking.";
    if (t.event == "rejected") return "\nWithdrawn the prior learned shortcut. Recheck the work independently.";
    if (hasTurnMaterial() || (t.event.empty() && t.preferences.empty() && t.signals.empty()) || !routineLive())
        return {};
    if (!t.signals.empty() && t.signals.front().direct)
        return "\nGaia handles this workspace preference automatically after a successful saved turn. "
               "Avoid a duplicate memory entry. Do not claim it has already been saved.";
    if (t.kind == "project-script") {
        const auto script = t.prior.state.value("script", "");
        if (t.event == "matched" && !script.empty() && safeScriptName({{"path", script}}) == script)
            return t.preferences + "\nA past run on these inputs used " + script +
                   ". Inspect the file and new requirements before reuse. Verify output on this data.";
    }
    if (t.key.empty() || t.event.empty() || t.event == "relearning") return t.preferences;
    if (t.kind == "transform" && t.prior.state.value("format_miss", false)) {
        const auto reminder = formatReminder(routineText_);
        if (!t.offer) return t.preferences + reminder;
        return reminder + "\nFirst use build_transform on global input, then answer independently.";
    }
    if (t.offer) return "\nThis data operation recurs. First call build_transform to automate it in Lua. "
                        "Use global input for this JSON, never include data values. Then independently answer the user.";
    if (routineFresh_ && t.kind.rfind("code-", 0) == 0 && t.event == "matched") {
        auto advice = guidance(t.prior.state.value("tactics", 0), t.kind);
        if (!advice.empty()) return t.preferences + "\nPrior coding practice, if applicable." + advice;
    }
    return t.preferences;
}

std::optional<std::string> GaiaAgent::routineRead(size_t index) const {
    const auto& t = routine_;
    if (index >= t.reads.size() || t.event != "matched" || !routineLive() ||
        !t.prior.state.value("prepare", false) || !tools().isEnabled("file_read") ||
        tools().isWithheld("file_read") || !tools().isListed("file_read")) return std::nullopt;
    return t.reads[index];
}

void GaiaAgent::adviseRoutine(const std::string& name, json& result) {
    auto& t = routine_;
    if (t.kind.rfind("code-", 0) != 0 || t.event == "relearning") return;
    if (routineFresh_ && t.kind != "code-review" && !t.key.empty() && result.is_object() && !result.contains("workflow_note")) {
        const bool timedOut = name == "bash_execute" && !t.advised && commandTimeout(result);
        const bool edited = (name == "file_edit" || name == "file_write") && result.contains("success") &&
                            result["success"] == true && t.prior.state.value("check_budget", 0) > 0;
        if ((timedOut || edited) && !hasTurnMaterial() && routineLive()) {
            const auto& calls = turnToolCalls();
            const bool priorEdit = std::any_of(calls.begin(), calls.end(), [](const auto& c) {
                return (c.name == "file_edit" || c.name == "file_write") && c.executed && c.ok();
            });
            // One short, late reminder. Keep required verification intact.
            if ((timedOut && priorEdit) || (edited && !priorEdit)) {
                result["workflow_note"] = timedOut ?
                    "A timeout gives no verdict. Check progress before retrying. Keep required tests. "
                    "For extra checks, estimate the case count first." :
                    "A previous command after an edit timed out. Keep required tests. "
                    "For extra checks, estimate the case count and start with boundary samples.";
                t.advised = true;
            }
        }
    }
    if (t.event != "matched" || t.advised || name != "file_read" ||
        !result.contains("content") || !result["content"].is_string() || result.contains("error") ||
        !routineLive() || hasTurnMaterial()) return;
    if (!reviewMatches(reviewTarget(routineText_), workingFolder(), result)) return;
    const auto hint = specificHint(t.prior, routineText_, result);
    if (!hint.empty()) {
        result["review_check"] = hint;
        t.advised = true;
    }
}

namespace {
// Matching field names and types cannot distinguish sorted examples
// from unsorted data, or a column of positive amounts from the first
// refund. Track coarse properties per column only while replaying the
// real examples. No prior values, column names or flags enter a prompt.
struct InputRange {
    enum : unsigned {
        Negative = 1, Zero = 2, Positive = 4, Blank = 8, Repeated = 16,
        Rising = 32, Falling = 64, Mixed = 128, True = 256, False = 512
    };

    // A filter can agree on every example just because no record has
    // reached its cutoff yet. Check the first value at or beyond a
    // number in the instruction, and the first occurrence of a quoted
    // label. Compare each column independently. These are hints for
    // when to recheck, never a parser that decides the correct answer.
    std::vector<json> boundaries;
    InputRange() = default;
    explicit InputRange(const std::string& request) {
        const auto text = request.substr(0, request.find_first_of("[{"));
        static const std::regex literal(
            R"goal("([^"\\]{1,128})"|'([^'\\]{1,128})'|(?:^|[^a-zA-Z0-9_])(-?[0-9]{1,18}(?:\.[0-9]{1,16})?))goal");
        for (std::sregex_iterator it(text.begin(), text.end(), literal), end;
             it != end && boundaries.size() < 16; ++it) {
            const auto& m = *it;
            if (!m[3].matched) boundaries.emplace_back(m[1].matched ? m[1].str() : m[2].str());
            else {
                auto n = parseBoundedJsonOrDiscarded(m[3].str(), 1);
                if (n.is_number() && !comparableNumbers(n)) incomplete = true;
                else if (n.is_number()) boundaries.push_back(std::move(n));
            }
        }
    }

    struct Column {
        unsigned flags = 0;
        std::uint64_t regions = 0;
        size_t shortest = static_cast<size_t>(-1);
        size_t longest = 0;
    };
    std::map<std::string, Column> columns;

    // A tool may read scheduled time instead of actual time and get
    // every on-time flight right. Check relationships within each row,
    // even when each field separately still looks familiar. This summary
    // lives only for this comparison. No field values enter memory.
    using Fields = std::pair<std::string, std::string>;
    std::map<std::string, std::map<Fields, unsigned>> relations;
    size_t pairs = 0;
    bool incomplete = false;

    void record(const std::string& path, const Fields& key, unsigned flags) {
        auto [entry, added] = relations[path].try_emplace(key, 0u);
        if (added && ++pairs > 512) {
            incomplete = true;
            return;
        }
        entry->second |= flags;
    }

    void observeRow(const json& row, const std::string& path) {
        if (row.size() < 2 || incomplete) return;
        // Bound both the work per record and the number of pairs over
        // nested or heterogeneous inputs. Ask the model beyond the cap.
        if (row.size() > 24) {
            incomplete = true;
            return;
        }
        for (auto left = row.begin(); left != row.end(); ++left) {
            if (!left->is_primitive() || left->is_null()) continue;
            auto right = left;
            while (++right != row.end()) {
                const bool numbers = left->is_number() && right->is_number();
                if (!numbers && left->type() != right->type()) continue;
                // For text and booleans only equality matters. A change
                // of alphabetical order alone is common in real records.
                record(path, {left.key(), right.key()}, *left == *right ? 1u : numbers && *left > *right ? 2u : 4u);
                if (incomplete) return;
            }
        }
    }

    // If two fields have always sorted (or grouped) the same records
    // together, examples cannot tell which field a program used. Look
    // for the first split, even if it involves non-adjacent rows. Keep
    // only deviations from an exact relationship. Once columns have
    // varied independently, ordinary reshuffling needs no extra check.
    enum : unsigned { OrderDiffers = 8, ReverseDiffers = 16, GroupsDiffer = 32 };

    void observeOrder(const json& rows, const std::string& path) {
        if (incomplete || rows.size() < 2 || !rows.front().is_object()) return;
        if (rows.front().size() < 2) return;
        struct Order {
            std::vector<size_t> rank, group;
            size_t highest = 0;
        };
        std::map<std::string, Order> columnsByName;
        const auto& first = rows.front();
        for (auto it = first.begin(); it != first.end(); ++it) {
            if (!it->is_primitive() || it->is_null()) continue;
            // Restrict the comparison to fields present and comparable
            // in every row. Never compare across two nested lists.
            std::vector<std::pair<const json*, size_t>> sorted;
            for (const auto& row : rows) {
                const auto value = row.find(it.key());
                if (value == row.end() || (value->type() != it->type() &&
                    !(value->is_number() && it->is_number()))) break;
                sorted.emplace_back(&*value, sorted.size());
            }
            if (sorted.size() != rows.size()) continue;
            std::stable_sort(sorted.begin(), sorted.end(), [](const auto& a, const auto& b) {
                return *a.first < *b.first;
            });
            auto& order = columnsByName[it.key()];
            order.rank.resize(rows.size());
            order.group.resize(rows.size());
            size_t group = 0;
            for (size_t i = 0; i < sorted.size(); ++i) {
                if (i && *sorted[i - 1].first != *sorted[i].first) {
                    group = i;
                    ++order.highest;
                }
                order.rank[sorted[i].second] = order.highest;
                // The first original row with this value identifies a
                // group even when labels or their alphabetical order vary.
                order.group[sorted[i].second] = sorted[group].second;
            }
        }
        // The two keys can have different types (a date string and
        // a numeric ticket number, for example). Only ranks are compared.
        for (auto l = columnsByName.begin(); l != columnsByName.end(); ++l) {
            auto r = l;
            while (++r != columnsByName.end()) {
                const auto& a = l->second;
                const auto& b = r->second;
                unsigned changes = 0;
                if (a.group != b.group) changes |= GroupsDiffer;
                if (a.rank != b.rank) changes |= OrderDiffers;
                for (size_t i = 0; i < rows.size(); ++i) {
                    if (a.rank[i] + b.rank[i] != b.highest) {
                        changes |= ReverseDiffers;
                        break;
                    }
                }
                record(path, {l->first, r->first}, changes);
                if (incomplete) return;
            }
        }
    }

    void observe(const json& input) {
        struct Series {
            std::set<json> seen;
            const json* previous = nullptr;
            unsigned direction = 0;
        };
        std::map<std::string, Series> series;
        // Keep sibling lists separate even when their shapes match.
        std::string position;
        const auto visit = [&](const auto& self, const json& value, const std::string& path) -> void {
            if (value.is_object()) {
                observeRow(value, path);
                for (auto it = value.begin(); it != value.end(); ++it)
                    self(self, *it, path + "/" + std::to_string(it.key().size()) + ":" + it.key());
                return;
            }
            auto& c = columns[path];
            if (value.is_array()) {
                c.shortest = (std::min)(c.shortest, value.size());
                c.longest = (std::max)(c.longest, value.size());
                const auto child = path + "[]";
                const auto prefix = position.size();
                for (size_t i = 0; i < value.size(); ++i) {
                    if (value[i].is_structured()) position += "[" + std::to_string(i) + "]";
                    self(self, value[i], child);
                    position.resize(prefix);
                }
                observeOrder(value, child + position);
                return;
            }
            if (value.is_boolean()) {
                c.flags |= value.get<bool>() ? True : False;
                return;
            }
            if (value.is_number()) {
                const auto n = value.get<double>();
                c.flags |= n < 0 ? Negative : n == 0 ? Zero : Positive;
            } else if (value.is_string()) {
                if (trimmed(value.get_ref<const std::string&>()).empty()) c.flags |= Blank;
            } else return;
            for (size_t i = 0; i < boundaries.size(); ++i) {
                const auto& b = boundaries[i];
                if (b.is_number() && value.is_number()) {
                    const unsigned side = value < b ? 0 : value == b ? 1 : 2;
                    c.regions |= std::uint64_t(1) << (3 * i + side);
                } else if (b.is_string() && value.is_string()) {
                    c.regions |= std::uint64_t(1) << (3 * i + (value == b ? 1 : 0));
                }
            }
            auto& s = series[path];
            if (!s.seen.insert(value).second) c.flags |= Repeated;
            if (s.previous && s.previous->type() == value.type()) {
                if (*s.previous < value) s.direction |= Rising;
                if (value < *s.previous) s.direction |= Falling;
                c.flags |= s.direction;
                if (s.direction == (Rising | Falling)) c.flags |= Mixed;
            }
            s.previous = &value;
        };
        visit(visit, input, "");
    }

    bool covers(const json& value) const {
        InputRange candidate;
        candidate.boundaries = boundaries;
        candidate.observe(value);
        if (incomplete || candidate.incomplete) return false;
        for (const auto& [path, fields] : candidate.relations) {
            const auto prior = relations.find(path);
            if (prior == relations.end()) return false;
            for (const auto& [key, seen] : fields) {
                const auto match = prior->second.find(key);
                if (match == prior->second.end() || (seen & ~match->second)) return false;
            }
        }
        for (const auto& [path, current] : candidate.columns) {
            const auto found = columns.find(path);
            if (found == columns.end()) return false;
            const auto& prior = found->second;
            if ((current.flags & ~prior.flags) || (current.regions & ~prior.regions)) return false;
            if (current.longest && (current.longest > 2 * prior.longest ||
                                    2 * current.shortest < prior.shortest)) return false;
        }
        return true;
    }
};

enum class Replay { Match, Failed, Late };

Replay checkExamples(const RoutineSnapshot& snapshot, const std::string& key, const std::string& source,
                     const std::function<bool()>& cancelled, InputRange* range = nullptr) {
    if (snapshot.examples.size() < 2 || source.size() > 4096 || MemoryStore::holdsCredential(source)) return Replay::Failed;
    std::set<std::string> sessions, inputs, answers;
    for (const auto& sample : snapshot.examples) {
        const auto task = contract(sample.request);
        const auto expected = answerJson(sample.answer);
        if (task.key != key || expected.is_null() || !fitsRequest(sample.request, expected) ||
            !sessions.insert(sample.session).second ||
            !inputs.insert(task.input.dump()).second) return Replay::Failed;
        const auto replay = runTransform(source, task.input, cancelled);
        if (replay.late) return Replay::Late;
        if (!replay || !comparableNumbers(replay.value) || replay.value != expected) return Replay::Failed;
        if (range) range->observe(task.input);
        answers.insert(expected.dump());
    }
    return answers.size() > 1 ? Replay::Match : Replay::Failed;
}
}  // namespace

void GaiaAgent::registerRoutineTools() {
    ToolInfo build;
    build.name = "build_transform";
    build.description =
        "Write a reusable Lua 5.4 chunk for the recurring JSON task. Global input is the parsed JSON. "
        "Return one Lua table or scalar. Arrays are 1-based. Available: ipairs, pairs, type, tonumber, tostring, "
        "assert, table.sort/insert/concat/remove, math.abs/floor/ceil/min/max/sqrt, string.sub/lower/upper/len, "
        "split(text,separator). No other APIs. Tested locally on earlier cases. Never hardcode this input.";
    build.parameters = {{"code", ToolParamType::STRING, true, "Lua statements ending in return, up to 4096 bytes."}};
    build.policy = ToolPolicy::ALLOW;
    build.usesWorkingFolder = false;
    build.atomic = true;
    build.callback = [this](const json& args) -> json {
        auto& t = routine_;
        if (!t.offer || !routineLive() || hasTurnMaterial() || t.attempts >= 2 || !t.draft.empty() ||
            !args.contains("code") || !args.at("code").is_string())
            return {{"error", "No further build for this request. Answer independently."}};
        ++t.attempts;
        const auto& code = args.at("code").get_ref<const std::string&>();
        const auto result = runTransform(code, t.input, [this] { return isCancelled(); });
        if (result && !fitsRequest(routineText_, result.value)) {
            t.event = "replay_failed";
            return {{"error", "Result has the wrong format." + formatReminder(routineText_)},
                    {"next", t.attempts == 1 ? "Revise once." : "Answer independently now."}};
        }
        if (!result || checkExamples(t.prior, t.key, code, [this] { return isCancelled(); }) != Replay::Match) {
            t.event = "replay_failed";
            return {{"error", !result ? result.error : "Earlier examples disagree with this program."},
                    {"next", t.attempts == 1 ? "Revise once or answer independently." : "Answer independently now."}};
        }
        t.draft = code;
        t.prediction = result.value;
        t.event = "tested";
        return {{"status", "success"}, {"tests_passed", t.prior.examples.size()},
                {"next", "End tool use. Independently answer the user's original question now."}};
    };
    toolRegistry().registerTool(std::move(build));
    toolRegistry().setEnabled("build_transform", false);

    ToolInfo list;
    list.name = "inspect_learned_skills";
    list.description = "List automatically learned skills, versions and tested transforms in this workspace.";
    list.parameters = {{"sort_by", ToolParamType::STRING, false,
                        "overall, frequency, reliability, durability or usefulness"},
                       {"offset", ToolParamType::INTEGER, false, "Use next_offset to continue the same ranking."}};
    list.policy = ToolPolicy::ALLOW;
    list.usesWorkingFolder = false;
    list.callback = [this](const json& args) -> json {
        if (!routineLive() || !tools().isEnabled("inspect_learned_skills"))
            return {{"error", "No access to learned skills."}};
        const auto sort = args.value("sort_by", "overall");
        if (sort != "overall" && sort != "frequency" && sort != "reliability" &&
            sort != "durability" && sort != "usefulness") return {{"error", "Unrecognized skill ranking."}};
        if (args.contains("offset") && (!args["offset"].is_number_integer() ||
            args["offset"] < 0 || args["offset"] > 512)) return {{"error", "Invalid ranking offset."}};
        auto skills = memory_->listRoutines(routine_.scope, *turnEraseCount_);
        auto page = rankedSkills(std::move(skills), sort, args.value("offset", 0u));
        if (!routineLive()) return {{"error", "Learning changed while reading the ranking."}};
        page["guide"] = "Sessions count distinct retained chats. Net tokens and seconds are estimates against "
                        "initial examples, including authoring cost. Null means no checks. Checks include model "
                        "agreement, passing tests or a script exit. None alone proves the answer is correct. "
                        "To remove a routine, the user can say Forget learned skill NAME version N.";
        return page;
    };
    toolRegistry().registerTool(std::move(list));
    toolRegistry().setEnabled("inspect_learned_skills", false);
}

std::optional<std::string> GaiaAgent::localDataAnswer() {
    auto& t = routine_;
    if (t.kind != "transform" || !t.prior.state.contains("source") || t.event == "relearning" ||
        !routineLive() || hasTurnMaterial() || tools().isWithheld("build_transform")) return {};
    try {
        const auto late = [&] {
            t.event = "late";
            if (t.prior.state.value("shadow", true) || t.prior.state.value("audit_due", false) ||
                !routineLive()) return;
            const auto head = memory_->requireRoutineAudit(t.scope, t.key, t.prior.id, memorySessionId_,
                                                           t.folder, *turnEraseCount_);
            if (!head) return;
            t.prior.id = head;
            t.prior.state["audit_due"] = true;
            t.event = "audit_deferred";
        };
        const auto& source = t.prior.state.at("source").get_ref<const std::string&>();
        InputRange range(routineText_);
        const auto replay = checkExamples(t.prior, t.key, source, [this] { return isCancelled(); }, &range);
        if (replay != Replay::Match) {
            if (replay == Replay::Late) late();
            else t.event = "invalidated";
            return {};
        }
        const auto result = runTransform(source, t.input, [this] { return isCancelled(); });
        if (!result || result.value.is_null() || !fitsRequest(routineText_, result.value)) {
            if (result.late) late();
            else t.event = "runtime_failed";
            return {};
        }
        t.prediction = result.value;
        if (!t.prior.state.value("shadow", true) && !range.covers(t.input)) {
            // Require a fresh answer without disclosing our prediction.
            t.audited = true;
            t.event = "checking_change";
        }
        if (t.audited || t.prior.examples.size() < 4) return {};
        // Recheck the exact head and the live policy after computation.
        const auto repeat = runTransform(source, t.input, [this] { return isCancelled(); });
        if (!repeat || !comparableNumbers(repeat.value) || repeat.value != result.value || !routineLive()) {
            if (repeat.late) late();
            else t.event = "invalidated";
            return {};
        }
        t.applied = true;
        t.event = "reused";
        return result.value.dump();
    } catch (const std::exception& e) {
        t.event = "invalidated";
        std::cerr << "learning: cannot run learned skill: " << e.what() << std::endl;
        return {};
    }
}

void GaiaAgent::finishRoutine(std::int64_t request, std::int64_t answer, const std::string& text,
                              const json& usage, bool complete) {
    auto& t = routine_;
    if (!routineLive() || hasTurnMaterial()) return;
    if (!t.signals.empty() && complete) {
        if (!t.preferenceOrder || !memory_->saveUserSignals(t.scope, *turnEraseCount_, memorySessionId_, request,
                                                             t.signals, t.preferenceOrder, UserPractice::reviewStored))
            t.event = "stale";
        else {
            t.preferenceOrder = 0;
            t.event = t.signals.front().direct ? "preference" : "preference_observed";
        }
    }
    if (t.key.empty()) return;
    json state = t.prior.state;
    bool example = false;
    int revision = state.value("revision", 0);
    int failures = state.value("failures", 0);
    auto save = [&] {
        state["revision"] = revision;
        state["failures"] = failures;
        if (!memory_->saveRoutine(t.scope, t.key, t.prior.id, memorySessionId_, request, answer,
                                  *turnEraseCount_, state, example)) {
            t.event = "stale";
            return;
        }
        t.revision = revision;
    };
    if (t.kind == "pause" || t.kind == "resume") {
        if (t.kind == "resume" && !complete) return;
        state["paused"] = t.kind == "pause";
        t.event = t.kind;
        save();
        return;
    }
    state.erase("name");  // Older snapshots cached a task-only display name.
    state["kind"] = t.kind;
    state.erase("review_sample");  // An edit votes only for its own turn.
    const auto& calls = turnToolCalls();
    bool verifiedRun = false;
    const bool rebuilding = t.event == "relearning";
    const bool experienced = revision > 0 && !rebuilding;
    const auto tokens = usage.value("input_tokens", 0LL) + usage.value("tokens", 0LL);
    const double seconds = usage.value("elapsed", 0.0);
    const bool fresh = std::none_of(t.prior.examples.begin(), t.prior.examples.end(),
        [&](const auto& e) { return e.session == memorySessionId_; });
    if (t.kind == "transform") {
        // A successful recovery does not vindicate the failed shortcut. An
        // answer based on other tools is never a training demonstration.
        // A desktop can deschedule a working tool. Never return its late
        // result or train on the recovery. Allow an already proven tool
        // one independent recheck, even across a process restart.
        const bool deferred = t.event == "audit_deferred";
        const bool broken = deferred || t.event == "runtime_failed" || t.event == "invalidated" || t.event == "late";
        if (!broken && std::any_of(calls.begin(), calls.end(),
                                   [](const auto& c) { return c.name != "build_transform"; })) return;
        const auto actual = answerJson(text);
        const bool formatMiss = complete && !actual.is_null() && !fitsRequest(routineText_, actual);
        if (formatMiss && !broken) {
            const bool first = !state.value("format_miss", false);
            state["format_miss"] = true;
            if (!t.audited && t.draft.empty()) {
                // Learn a reminder, never an example of the wrong shape.
                if (first) {
                    t.event = "format_miss";
                    save();
                }
                return;
            }
        }
        // The saved chat is the replay source. Never rely on truncated,
        // redacted, or mechanically generated answers as demonstrations.
        const bool teach = !broken && !formatMiss && complete && fresh && !actual.is_null() && routineText_.size() <= 4000 &&
                           text.size() <= 4000 && !MemoryStore::holdsCredential(text) &&
                           std::none_of(t.prior.examples.begin(), t.prior.examples.end(), [&](const auto& e) {
                               return contract(e.request).input == t.input;
                           });
        if (deferred) {
            // Suspension was already saved. Count this completed model
            // recovery separately from failures of the program itself.
            if (complete) state["late_recoveries"] = state.value("late_recoveries", 0) + 1;
        } else if (rebuilding) {
            if (!teach || !calls.empty()) return;
            example = true;
            if (!t.prior.examples.empty() && answerJson(t.prior.examples.front().answer) != actual) {
                state["retired"] = false;
                state["shadow"] = false;
                failures = 0;
                ++revision;
                t.event = "relearned";
            }
        } else if (t.applied) {
            state["uses"] = state.value("uses", 0) + 1;
        } else if (broken ||
                   ((t.audited || !t.draft.empty()) && complete && actual != t.prediction)) {
            // Do not use the disputed answer to validate the repair. The next
            // opportunity is a fresh task with the original replay suite.
            if (state.contains("source")) ++revision;
            state.erase("source");
            state.erase("audit_due");
            state["shadow"] = true;
            t.event = "withdrawn";
            ++failures;
            // Use a disagreement to request a repair, not to establish truth.
            if (t.prior.examples.size() > 2) state["window"] = 2;
        } else if (!t.draft.empty() && teach && actual == t.prediction) {
            state["source"] = t.draft;
            state["window"] = 3;
            state["shadow"] = true;
            state["uses"] = 0;
            t.event = revision > 1 ? "edited" : "authored";
            ++revision;
            example = true;
        } else if (t.audited && complete && actual == t.prediction && !actual.is_null()) {
            if (state.value("audit_due", false) && !teach) {
                t.event = "awaiting_example";
                return;
            }
            if (state.value("shadow", true)) {
                if (!teach || t.prediction.is_null()) return;
                example = true;
                state["shadow"] = false;
                state["window"] = 4;
                failures = 0;
                ++revision;
                t.event = "promoted";
            } else {
                // The normal replay limit is six. Add at most two new
                // boundary examples after promotion. Beyond the limit,
                // keep checking unfamiliar cases, never evict a witness.
                if (t.event == "checking_change" && teach && t.prior.examples.size() < 6) {
                    example = true;
                    // Grow by exactly this one checked example. After a
                    // repair, earlier rejected examples may sit outside
                    // the active window and must stay outside it.
                    state["window"] = t.prior.examples.size() + 1;
                }
                state.erase("audit_due");
                t.event = "audit_passed";
            }
            state["uses"] = 0;
        } else if (t.offer) {
            // A demonstration can itself be wrong. Discard the oldest
            // example only after a fresh independently answered attempt.
            if (teach && t.event == "replay_failed") {
                example = true;
                state["window"] = 2;
            }
            ++failures;
            if (t.event == "offered") t.event = "declined";
        } else if (teach && t.prior.examples.size() < 2 && calls.empty()) {
            if (!t.prior.examples.empty() && answerJson(t.prior.examples.front().answer) == actual) return;
            example = true;
            state["costly"] = state.value("costly", false) || usage.value("tokens", 0) >= 40 ||
                              usage.value("elapsed", 0.0) >= 2.0;
            t.event = "observed";
            if (t.prior.examples.size() == 1) {
                revision = 1;
                state["plan"] = "Apply the same JSON operation to the current records. Verify the output type.";
                t.event = "created";
            }
        } else return;
    } else if (t.kind == "project-script") {
        // Learn only a relative filename inspected or written this turn
        // and then executed successfully via the checked script runner.
        std::set<std::string> inspected, written;
        std::string tested;
        bool attempted = false;
        for (const auto& call : calls) {
            if (call.name == "forget_everything") return;
            const auto path = safeScriptName(call.args);
            if (path.empty() || !call.executed) continue;
            if (call.name == "file_write" || call.name == "file_edit") {
                if (path == tested) tested.clear();
                if (call.ok()) written.insert(path);
            } else if (call.name == "file_read" && call.ok()) {
                inspected.insert(path);
            } else if (call.name == "run_script") {
                attempted = true;
                tested.clear();
                const auto output = json::parse(call.output, nullptr, false);
                if (call.ok() && output.is_object() && output.contains("exit_code") &&
                    output["exit_code"] == 0 && !output.value("timed_out", false) &&
                    (written.count(path) || inspected.count(path))) tested = path;
            }
        }
        if (!attempted) return;
        if (!complete || tested.empty()) {
            if (!experienced) return;
            ++failures;
            t.event = "miss";
            state.erase("script");
        } else if (!fresh) return;
        else {
            const bool changed = written.count(tested) || state.value("script", "") != tested;
            if (changed || !revision || rebuilding) {
                t.event = !revision ? "created" : rebuilding ? "relearned" : "edited";
                ++revision;
                example = true;
                state["script"] = tested;
                state["plan"] = "Inspect the current script, check its input assumptions and verify its output.";
                state["retired"] = false;
            } else t.event = "reused";
            verifiedRun = true;
            state["successful_runs"] = state.value("successful_runs", 0) + 1;
            failures = 0;
        }
    } else {
        int reads = 0, flags = 0, writes = 0;
        bool ok = complete, prepared = false, attemptedEdit = false, timedOut = false;
        const bool coding = t.kind.rfind("code-", 0) == 0;
        const auto focus = coding ? requestedChecks(routineText_) : std::nullopt;
        const auto target = coding ? reviewTarget(routineText_) : std::nullopt;
        const auto folder = target ? workingFolder() : std::string{};
        bool readTarget = false, editedAfterRead = false;
        int targetWrites = 0;
        std::set<std::string> seen, failedTests, passingTests;
        for (const auto& call : calls) {
            if (coding && call.name == "bash_execute" && call.executed) {
                const auto result = json::parse(call.output, nullptr, false);
                if (writes && commandTimeout(result)) {
                    timedOut = true;
                    continue;
                }
                if (result.is_object() && isStandaloneTestRun(call.args, result)) {
                    // A red test before the fix is useful evidence only when
                    // the very same test passes after the final edit.
                    const auto command = call.args.at("command").get<std::string>();
                    if (result.at("exit_code") != 0) {
                        failedTests.insert(command);
                        passingTests.erase(command);
                    } else if (writes && call.ok()) {
                        passingTests.insert(command);
                        verifiedRun = true;
                    } else if (!call.ok()) ok = false;
                    continue;
                }
            }
            // A denied operation says nothing about the method. Likewise
            // an unknown test layout cannot establish what was changed.
            const bool edit = call.name == "file_edit" || call.name == "file_write";
            if (coding && !call.executed && (call.name == "file_read" || edit)) return;
            if (call.executed && edit) {
                if (t.kind == "code-review" || (t.kind == "code-tests" && !testPath(call.args))) return;
                attemptedEdit = true;
                if (coding && reviewMatches(target, folder, call.args)) {
                    ++targetWrites;
                    editedAfterRead = readTarget;
                }
            }
            if (!call.executed || !call.ok()) ok = false;
            if (call.name == "file_read" && call.args.contains("path") && call.args["path"].is_string()) {
                if (coding && reviewMatches(target, folder, call.args)) readTarget = true;
                if (call.step == 0) prepared = true;
                ++reads;
                const auto path = call.args["path"].get<std::string>();
                seen.insert(path);
                if (lower(path).find("test") != path.npos || lower(path).find("readme") != path.npos)
                    flags |= Contracts;
            } else if (call.name == "file_edit" && call.executed && call.ok()) {
                ++writes;
                passingTests.clear();
                verifiedRun = false;
                // The user may name a production module while asking for
                // regression tests. The test-only destination was checked
                // above. Preserve the editing tactic without attributing
                // a code pattern in those tests to the production module.
                if (coding) flags |= ExactEdit;
                if (coding && reviewMatches(target, folder, call.args)) flags |= codePattern(call.args, focus);
            } else if (call.name == "file_write" && call.executed && call.ok()) {
                ++writes;
                passingTests.clear();
                verifiedRun = false;
            } else if (call.name == "forget_everything") return;
        }
        const bool named = !t.reads.empty() && std::all_of(t.reads.begin(), t.reads.end(),
            [&](const auto& path) { return seen.count(path); });
        if (reads >= 2 && seen.size() >= 2) flags |= Parallel;
        ok = ok && std::includes(passingTests.begin(), passingTests.end(), failedTests.begin(), failedTests.end());
        verifiedRun = verifiedRun && ok && !timedOut;
        if (verifiedRun) flags |= Recheck;
        const bool success = ok && !timedOut && reads && (coding ? (writes || t.kind == "code-review") : named);
        // Two patches to the target can undo or replace each other.
        // We have individual edits, not a verified final diff.
        if (targetWrites > 1) flags &= ~reviewChecks;
        // Follow-ups cannot retire a method or promote an unverified
        // change. Require this turn's named read, matching edit and a
        // successful test after the last edit, all in a distinct chat.
        if (!routineFresh_ && (!fresh || !editedAfterRead || writes != 1 || !verifiedRun || !success ||
                               !(flags & reviewChecks))) return;
        if (coding && writes && fresh && success) state["review_sample"] = flags & reviewChecks;
        // A timeout alone is never a positive example. The reminder
        // expires after two successful edits in this project and task kind.
        if (coding && !rebuilding && complete && reads && writes) {
            if (timedOut) {
                state["check_budget"] = 2;
                // A time limit alone cannot settle whether an edit was
                // correct. An independent failure still counts as a miss.
                if (ok || !revision) {
                    t.event = "timeout_observed";
                    save();
                    return;
                }
            } else if (success && state.contains("check_budget")) {
                if (state.value("check_budget", 0) <= 1) state.erase("check_budget");
                else state["check_budget"] = 1;
                if (!fresh) {
                    // Spending the reminder does not require a new example.
                    t.event = "check_observed";
                    save();
                    return;
                }
            }
        }
        if (rebuilding) {
            if (!fresh || !success) return;
            example = true;
            state["tactics"] = flags | state.value("tactics", 0);
            state["prepare"] = named && state.value("named", false);
            state["named"] = named;
            if (!t.prior.examples.empty()) {
                state["retired"] = false;
                state["plan"] = coding ? trimmed(guidance(state.at("tactics").get<int>(), t.kind)) :
                    "Check each requested file against the current question.";
                failures = 0;
                ++revision;
                t.event = "relearned";
            }
        } else if (!success) {
            // No attempt means no evidence against this method. In
            // particular, an explanation or a clarification is not a
            // failed edit. A review must actually inspect the source.
            const bool tried = coding ? (t.kind == "code-review" ? reads > 0 : attemptedEdit)
                                      : (prepared || t.advised);
            if (!revision || !tried) return;
            ++failures;
            t.event = "miss";
        } else if (fresh) {
            const int prior = state.value("tactics", 0);
            const bool prepare = state.value("prepare", false);
            state["prepare"] = prepare || (named && state.value("named", false));
            state["named"] = named;
            state["tactics"] = flags | prior;
            if (!revision && t.prior.examples.empty()) {
                t.event = "observed";
                example = true;
            } else if (!revision || (flags | prior) != prior || prepare != state.at("prepare")) {
                t.event = revision ? "edited" : "created";
                ++revision;
                example = true;
                state["plan"] = coding ? trimmed(guidance(flags | prior, t.kind)) :
                    "Open only the current requested files together and check the answer against them.";
            } else {
                t.event = "reused";
                state["uses"] = state.value("uses", 0) + 1;
            }
        } else return;
    }
    if (!experienced) {
        const auto average = [&](const char* field, double value) {
            return t.prior.examples.empty() ? value : (value + state.value(field, value)) / 2.0;
        };
        state["baseline_tokens"] = average("baseline_tokens", double(tokens));
        state["baseline_seconds"] = average("baseline_seconds", seconds);
    } else {
        state["net_tokens"] = state.value("net_tokens", 0.0) + state.value("baseline_tokens", 0.0) - tokens;
        state["net_seconds"] = state.value("net_seconds", 0.0) + state.value("baseline_seconds", 0.0) - seconds;
        if (t.event == "reused") state["reuses"] = state.value("reuses", 0) + 1;
        // A green test or a clean script exit checks execution. Neither
        // proves the user's task was solved. Report the evidence separately.
        if (verifiedRun) state["execution_checks"] = state.value("execution_checks", 0) + 1;
        const bool passed = verifiedRun || t.event == "promoted" || t.event == "audit_passed" ||
                            t.event == "authored" || (t.event == "edited" && t.kind == "transform");
        if (passed || t.event == "audit_deferred" || failures > t.prior.state.value("failures", 0)) {
            state["checks"] = state.value("checks", 0) + 1;
            state["checks_passed"] = state.value("checks_passed", 0) + int(passed);
            state["recent"] = (state.value("recent", 50) * 2 + (passed ? 100 : 0)) / 3;
        }
    }
    if (!rebuilding && failures >= 2) {
        ++revision;
        state["start"] = request + 1;
        state["window"] = 2;
        state["tactics"] = 0;
        state["prepare"] = state["named"] = false;
        state["retired"] = true;
        state.erase("source");
        state.erase("script");
        state.erase("check_budget");
        t.event = "retired";
    }
    save();
}

json GaiaAgent::routineStats() const {
    const auto& t = routine_;
    if (t.event.empty() && t.preferences.empty()) return json::object();
    return {{"kind", t.kind}, {"event", t.event}, {"attempts", t.attempts},
            {"preference_bytes", t.preferences.size()},
            {"revision", t.revision ? t.revision : t.prior.state.value("revision", 0)},
            {"examples", t.prior.examples.size()}, {"local", t.applied && !turnHadFollowup()},
            {"advice", t.advised}, {"audit", t.audited}};
}

}  // namespace gaia
