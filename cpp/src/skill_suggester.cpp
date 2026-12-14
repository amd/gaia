// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/skill_suggester.h"

#include <algorithm>
#include <cmath>
#include <limits>
#include <regex>
#include <stdexcept>

#include "text_util.h"

namespace gaia {

namespace {

// Slack on a lead comparison, so a lead of exactly the margin counts: 0.58 - 0.55 is 0.0299999...
constexpr double kLeadEpsilon = 1e-6;

const char* const kLeadIn = "Skill hint from GAIA, not from the user:";
const char* const kClose = "Never mention this hint to the user.";

// "What is RSS?", "How do mortgages work?": a question about a topic.
const std::regex& topicQuestion() {
    static const std::regex re(
        R"(^\s*(?:)"
        R"((?:what|who)(?:\s+is|\s+are|'s|’s)\s+(?!(?:the|my|our|your|on|in|unread|new|due|left|happening|still|up|next)\b))"
        R"(|what\s+does\s+\S.*\bmean\b)"
        R"(|what(?:'s|’s|\s+is)\s+the\s+difference\b)"
        R"(|how\s+(?:does|do|did|is|are)\s+(?!(?:i|you|we|my|our)\b)(?:\S+\s+){0,6}?(?:work|works|happen|function)\b)"
        R"(|why\s+(?:do|does|did|is|are)\b)"
        R"(|(?:can\s+you\s+)?explain\s+(?:to\s+me\s+)?(?:how|what|why)\b))",
        std::regex::icase);
    return re;
}

// "Explain how GitHub issue triage works", asked without a question mark.
const std::regex& explains() {
    static const std::regex re(R"(^\s*(?:can\s+you\s+)?explain\s+(?:to\s+me\s+)?(?:how|what|why)\b)", std::regex::icase);
    return re;
}

// Anything after the question may only say how to answer it.
const std::regex& answerFormat() {
    static const std::regex re(
        R"(^\s*(?:please\s+)?(?:answer|reply|respond|keep\s+it|be\s+brief|briefly|)"
        R"(in\s+(?:one|two|three|a\s+few|\d+)\s+(?:sentences?|words?|lines?|paragraphs?|bullets?))\b[^?]*$)",
        std::regex::icase);
    return re;
}

// The user's own things, a file or a link: the question is about their work.
const std::regex& theirThings() {
    static const std::regex re(
        R"(\b(?:my|our|mine|ours|this|these|attached|here)\b|[\\/]|\b[\w-]+\.[a-z][a-z0-9]{1,4}\b)", std::regex::icase);
    return re;
}

// Matched at the start of `s` only, as Python's re.match: a pasted document is never scanned.
bool matchesAtStart(const std::string& s, const std::regex& re) {
    return std::regex_search(s, re, std::regex_constants::match_continuous);
}

size_t characterCount(const std::string& s) {
    size_t n = 0;
    for (unsigned char c : s) n += (c & 0xC0) != 0x80 ? 1 : 0;
    return n;
}

// The first `limit` characters of UTF-8 `s`.
std::string firstCharacters(const std::string& s, size_t limit) {
    size_t seen = 0;
    for (size_t i = 0; i < s.size(); ++i) {
        if ((static_cast<unsigned char>(s[i]) & 0xC0) == 0x80) continue;
        if (seen == limit) return s.substr(0, i);
        ++seen;
    }
    return s;
}

std::string withoutTrailingDots(std::string s) {
    while (!s.empty() && s.back() == '.') s.pop_back();
    return s;
}

std::vector<float> unitVector(const std::vector<float>& v) {
    double sum = 0;
    for (float x : v) sum += static_cast<double>(x) * x;
    const double norm = std::sqrt(sum);
    if (norm <= 0) throw std::runtime_error("the embedding model returned an empty or all-zero vector");
    std::vector<float> out(v.size());
    for (size_t i = 0; i < v.size(); ++i) out[i] = static_cast<float>(v[i] / norm);
    return out;
}

double dot(const std::vector<float>& a, const std::vector<float>& b) {
    if (a.size() != b.size()) {
        throw std::runtime_error("the embedding model returned vectors of different sizes (" + std::to_string(a.size()) +
                                 " and " + std::to_string(b.size()) + ")");
    }
    double sum = 0;
    for (size_t i = 0; i < a.size(); ++i) sum += static_cast<double>(a[i]) * b[i];
    return sum;
}

std::vector<std::string> pairsListed(const Skill& skill) {
    std::vector<std::string> out;
    const auto found = skill.gaia.extra.find("pairs_with");
    if (found == skill.gaia.extra.end() || !found->is_array()) return out;
    for (const auto& item : *found) {
        if (item.is_string()) out.push_back(item.get<std::string>());
    }
    return out;
}

bool holds(const std::vector<std::string>& names, const std::string& name) {
    return std::find(names.begin(), names.end(), name) != names.end();
}

// Best score first; names in order on a tie.
std::vector<std::pair<std::string, double>> ranked(const std::map<std::string, double>& scored) {
    std::vector<std::pair<std::string, double>> out(scored.begin(), scored.end());
    std::stable_sort(out.begin(), out.end(), [](const auto& a, const auto& b) { return a.second > b.second; });
    return out;
}

}  // namespace

SkillSuggester::SkillSuggester(EmbedFunction embed, Options options)
    : embed_(std::move(embed)), options_(std::move(options)) {
    if (!embed_) throw std::invalid_argument("SkillSuggester needs an embedding function");
    if (options_.topK < 1) throw std::invalid_argument("topK must be at least 1");
}

bool SkillSuggester::asksAboutATopic(const std::string& query) {
    const std::string text = detail::trim(query);
    const size_t mark = text.find('?');
    std::string head;
    std::string rest;
    if (mark != std::string::npos) {
        head = text.substr(0, mark);
        rest = text.substr(mark + 1);
    } else if (matchesAtStart(text.substr(0, 200), explains()) &&
               withoutTrailingDots(text).find('.') == std::string::npos) {
        head = withoutTrailingDots(text);
    } else {
        return false;
    }
    if (characterCount(head) > 160 || !matchesAtStart(head, topicQuestion())) return false;
    if (std::regex_search(head, theirThings())) return false;
    rest = detail::trim(rest);
    return rest.empty() || (characterCount(rest) <= 80 && matchesAtStart(rest, answerFormat()));
}

std::string SkillSuggester::matchText(const Skill& skill) {
    for (const std::string& line : detail::splitLines(skill.description)) {
        const std::string trimmed = detail::trim(line);
        if (!trimmed.empty()) return kDocPrompt + trimmed;
    }
    return kDocPrompt + skill.name;
}

std::vector<std::string> SkillSuggester::companions(const std::map<std::string, Skill>& skills,
                                                    const std::string& name) {
    std::vector<std::string> found;
    const auto self = skills.find(name);
    if (self == skills.end()) return found;
    for (const std::string& other : pairsListed(self->second)) {
        // A skill may name a companion the user has not installed.
        if (other != name && skills.count(other) && !holds(found, other)) found.push_back(other);
    }
    // std::map keeps names sorted, as the Python side sorts them.
    for (const auto& [other, skill] : skills) {
        if (other != name && !holds(found, other) && holds(pairsListed(skill), name)) found.push_back(other);
    }
    return found;
}

std::string SkillSuggester::renderSuggestion(const std::vector<std::string>& names, bool afterAutoload) {
    if (names.empty()) return "";
    if (afterAutoload) {
        return std::string(kLeadIn) + " also available: " + detail::join(names, ", ") +
               ". Call load_skill for one only if this request needs it. " + kClose;
    }
    std::string line = std::string(kLeadIn) + " call load_skill('" + names[0] +
                       "') before you start unless this request does not need it.";
    if (names.size() > 1) {
        line += " Others that may fit: " +
                detail::join(std::vector<std::string>(names.begin() + 1, names.end()), ", ") + ".";
    }
    return line + " " + kClose;
}

std::string SkillSuggester::renderAutoloaded(const std::vector<std::string>& names) {
    if (names.empty()) return "";
    if (names.size() == 1) {
        return "Loaded " + names[0] + " because it matches this request — its instructions are in the system prompt.";
    }
    return "Loaded " + detail::join(std::vector<std::string>(names.begin(), names.end() - 1), ", ") + " and " +
           names.back() + " because they match this request — their instructions are in the system prompt.";
}

std::map<std::string, double> SkillSuggester::scores(const std::string& query,
                                                     const std::map<std::string, Skill>& skills) {
    std::map<std::string, double> out;
    if (skills.empty()) return out;
    std::map<std::string, std::string> docs;
    std::vector<std::string> missing;
    std::vector<std::string> texts;
    for (const auto& [name, skill] : skills) {
        docs[name] = matchText(skill);
        if (!cache_.count({name, docs[name]})) {
            missing.push_back(name);
            texts.push_back(docs[name]);
        }
    }
    if (!missing.empty()) {
        const std::vector<std::vector<float>> vectors = embed_(texts);
        if (vectors.size() != missing.size()) {
            throw std::runtime_error("the embedding model returned " + std::to_string(vectors.size()) + " vectors for " +
                                     std::to_string(missing.size()) + " texts");
        }
        for (size_t i = 0; i < missing.size(); ++i) cache_[{missing[i], docs[missing[i]]}] = unitVector(vectors[i]);
    }
    const std::vector<std::vector<float>> asked = embed_({kQueryPrompt + firstCharacters(query, kQueryChars)});
    if (asked.size() != 1) {
        throw std::runtime_error("the embedding model returned " + std::to_string(asked.size()) +
                                 " vectors for the request");
    }
    const std::vector<float> request = unitVector(asked[0]);
    for (const auto& [name, doc] : docs) out[name] = dot(request, cache_.at({name, doc}));
    return out;
}

bool SkillSuggester::coolingDown() const {
    return std::chrono::steady_clock::now() < disabledUntil_;
}

std::string SkillSuggester::takeFailure() {
    std::string out;
    out.swap(failure_);
    return out;
}

std::pair<std::vector<std::string>, std::map<std::string, double>> SkillSuggester::match(
    const std::string& query, const std::map<std::string, Skill>& skills, const std::set<std::string>& loaded) {
    if (detail::trim(query).empty() || coolingDown() || asksAboutATopic(query)) return {};
    std::map<std::string, double> scored;
    try {
        scored = scores(query, skills);
    } catch (const std::exception& e) {
        // A suggestion is optional: the catalog still lists every skill. The caller reports it.
        disabledUntil_ = std::chrono::steady_clock::now() + std::chrono::seconds(kRetryCooldownSeconds);
        failure_ = e.what();
        return {};
    }
    if (scored.empty()) return {};

    const auto order = ranked(scored);
    const std::string& leader = order[0].first;
    const double best = order[0].second;
    const std::vector<std::string> mates = companions(skills, leader);
    double rival = -std::numeric_limits<double>::infinity();
    for (size_t i = 1; i < order.size(); ++i) {
        if (!holds(mates, order[i].first)) rival = std::max(rival, order[i].second);
    }
    // Two unrelated skills scoring alike is a guess.
    if (best - rival + kLeadEpsilon < options_.lead) return {std::vector<std::string>{}, scored};

    const double floor = std::max(options_.threshold, best - options_.margin);
    std::vector<std::string> picked;
    for (const auto& [name, score] : order) {
        if (picked.size() == options_.topK) break;
        if (score >= floor && !loaded.count(name)) picked.push_back(name);
    }
    std::vector<std::string> result = picked;
    for (const std::string& name : picked) {
        const std::vector<std::string> paired = companions(skills, name);
        for (size_t i = 0; i < paired.size() && i < kPairsShown; ++i) {
            const std::string& other = paired[i];
            const auto score = scored.find(other);
            if (!loaded.count(other) && !holds(result, other) && score != scored.end() &&
                score->second >= options_.companionThreshold) {
                result.push_back(other);
            }
        }
    }
    return {result, scored};
}

std::vector<std::string> SkillSuggester::autoLoads(const std::vector<std::string>& matched,
                                                   const std::map<std::string, double>& scored,
                                                   const std::map<std::string, Skill>& skills) const {
    if (!options_.autoloadThreshold || options_.maxAutoloads == 0) return {};
    std::vector<std::string> eligible;
    for (const auto& [name, score] : ranked(scored)) {
        if (score >= *options_.autoloadThreshold && holds(matched, name)) eligible.push_back(name);
    }
    if (eligible.empty()) return {};
    const std::string& leader = eligible[0];
    const std::vector<std::string> mates = companions(skills, leader);
    double runnerUp = -std::numeric_limits<double>::infinity();
    for (const auto& [name, score] : scored) {
        if (name != leader && !holds(mates, name)) runnerUp = std::max(runnerUp, score);
    }
    if (scored.at(leader) - runnerUp + kLeadEpsilon < options_.autoloadMargin) return {};
    // At most one companion: a second set of instructions is a lot of prompt to add unasked.
    for (size_t i = 1; i < eligible.size(); ++i) {
        const std::string& mate = eligible[i];
        if (!holds(mates, mate)) continue;
        double rest = -std::numeric_limits<double>::infinity();
        for (const auto& [name, score] : scored) {
            if (name != leader && name != mate) rest = std::max(rest, score);
        }
        if (scored.at(mate) - rest + kLeadEpsilon >= options_.autoloadMargin && options_.maxAutoloads >= 2) {
            return {leader, mate};
        }
        break;
    }
    return {leader};
}

std::vector<std::string> SkillSuggester::suggest(const std::string& query, const std::map<std::string, Skill>& skills,
                                                 const std::set<std::string>& loaded) {
    return match(query, skills, loaded).first;
}

SkillMatches SkillSuggester::select(const std::string& query, const std::map<std::string, Skill>& skills,
                                    const std::set<std::string>& loaded) {
    const auto [matched, scored] = match(query, skills, loaded);
    SkillMatches out;
    out.autoLoad = autoLoads(matched, scored, skills);
    for (const std::string& name : matched) {
        if (!holds(out.autoLoad, name)) out.suggest.push_back(name);
    }
    return out;
}

}  // namespace gaia
