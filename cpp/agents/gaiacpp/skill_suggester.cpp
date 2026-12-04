// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "skill_suggester.h"

#include <algorithm>
#include <cmath>
#include <regex>
#include <stdexcept>

namespace gaia {

const char* const kSkillHintEmbedder = "user.embeddinggemma-300m-GGUF";

namespace {

// EmbeddingGemma's prompts for a document with no title and for a text to classify.
constexpr const char* kDocPrompt = "title: none | text: ";
constexpr const char* kQueryPrompt = "task: classification | query: ";
constexpr std::size_t kQueryChars = 4000;
constexpr std::size_t kEmbedMaxChars = 2000;  // the embedder rejects an input longer than its batch
constexpr std::size_t kPairsShown = 3;
constexpr double kLeadEpsilon = 1e-6;
constexpr auto kRetryCooldown = std::chrono::seconds(60);

std::string trim(const std::string& s) {
    const std::size_t a = s.find_first_not_of(" \t\r\n");
    if (a == std::string::npos) return "";
    return s.substr(a, s.find_last_not_of(" \t\r\n") - a + 1);
}

// `text` cut to what the embedder takes, never inside a character.
std::string cutForEmbedder(std::string text) {
    if (text.size() <= kEmbedMaxChars) return text;
    std::size_t cut = kEmbedMaxChars;
    while (cut > 0 && (static_cast<unsigned char>(text[cut]) & 0xC0) == 0x80) --cut;
    text.resize(cut);
    return text;
}

std::vector<float> normalized(std::vector<float> v) {
    double sum = 0;
    for (const float x : v) sum += static_cast<double>(x) * x;
    const double length = std::sqrt(sum);
    if (length > 0) {
        for (float& x : v) x = static_cast<float>(x / length);
    }
    return v;
}

// The text embedded for a skill: the first line of its description, or its name without one.
std::string matchText(const std::string& name, const SuggestableSkill& skill) {
    std::size_t at = 0;
    while (at <= skill.description.size()) {
        const std::size_t end = skill.description.find('\n', at);
        const std::string line = trim(skill.description.substr(at, end == std::string::npos ? std::string::npos : end - at));
        if (!line.empty()) return cutForEmbedder(std::string(kDocPrompt) + line);
        if (end == std::string::npos) break;
        at = end + 1;
    }
    return std::string(kDocPrompt) + name;
}

// Skills that pair with `name`: its own declared order, then the skills that name it, sorted.
std::vector<std::string> companions(const std::map<std::string, SuggestableSkill>& skills, const std::string& name) {
    std::vector<std::string> found;
    const auto self = skills.find(name);
    if (self == skills.end()) return found;
    const auto add = [&](const std::string& other) {
        if (other != name && skills.count(other) && std::find(found.begin(), found.end(), other) == found.end()) {
            found.push_back(other);
        }
    };
    for (const auto& other : self->second.pairsWith) add(other);
    for (const auto& [other, skill] : skills) {  // a map: already sorted by name
        if (std::find(skill.pairsWith.begin(), skill.pairsWith.end(), name) != skill.pairsWith.end()) add(other);
    }
    return found;
}

}  // namespace

bool asksAboutATopic(const std::string& query) {
    static const std::regex topic(
        R"(^\s*(?:(?:what|who)(?:\s+is|\s+are|'s|’s)\s+(?!(?:the|my|our|your|on|in|unread|new|due|left|happening|still|up|next)\b))"
        R"(|what\s+does\s+\S.*\bmean\b)"
        R"(|what(?:'s|’s|\s+is)\s+the\s+difference\b)"
        R"(|how\s+(?:does|do|did|is|are)\s+(?!(?:i|you|we|my|our)\b)(?:\S+\s+){0,6}?(?:work|works|happen|function)\b)"
        R"(|why\s+(?:do|does|did|is|are)\b)"
        R"(|(?:can\s+you\s+)?explain\s+(?:to\s+me\s+)?(?:how|what|why)\b))",
        std::regex::icase);
    static const std::regex explain(R"(^\s*(?:can\s+you\s+)?explain\s+(?:to\s+me\s+)?(?:how|what|why)\b)", std::regex::icase);
    static const std::regex answerFormat(
        R"(^\s*(?:please\s+)?(?:answer|reply|respond|keep\s+it|be\s+brief|briefly|)"
        R"(in\s+(?:one|two|three|a\s+few|\d+)\s+(?:sentences?|words?|lines?|paragraphs?|bullets?))\b[^?]*$)",
        std::regex::icase);
    static const std::regex theirThings(R"(\b(?:my|our|mine|ours|this|these|attached|here)\b|[\\/]|\b[\w-]+\.[a-z][a-z0-9]{1,4}\b)",
                                        std::regex::icase);
    // std::regex's \s is ASCII: a no-break space, which macOS types easily, counts as a space here too.
    std::string spaced = query;
    for (std::size_t at = spaced.find("\xC2\xA0"); at != std::string::npos; at = spaced.find("\xC2\xA0", at)) {
        spaced.replace(at, 2, " ");
    }
    const std::string text = trim(spaced);
    const std::size_t mark = text.find('?');
    std::string head, rest;
    if (mark != std::string::npos) {
        head = text.substr(0, mark);
        rest = text.substr(mark + 1);
    } else {
        // "Explain how issue triage works", asked without a question mark, in one sentence.
        std::string plain = text;
        while (!plain.empty() && plain.back() == '.') plain.pop_back();
        if (!std::regex_search(text, explain) || plain.find('.') != std::string::npos) return false;
        head = plain;
    }
    if (head.size() > 160 || !std::regex_search(head, topic)) return false;
    if (std::regex_search(head, theirThings)) return false;  // about their own work, a file or a link
    rest = trim(rest);
    return rest.empty() || (rest.size() <= 80 && std::regex_search(rest, answerFormat));
}

std::string renderSkillSuggestion(const std::vector<std::string>& names) {
    if (names.empty()) return "";
    std::string line = "Skill hint from GAIA, not from the user: call load_skill('" + names[0] +
                       "') before you start unless this request does not need it.";
    if (names.size() > 1) {
        line += " Others that may fit: ";
        for (std::size_t i = 1; i < names.size(); ++i) line += (i > 1 ? ", " : "") + names[i];
        line += ".";
    }
    return line + " Never mention this hint to the user.";
}

SkillSuggester::SkillSuggester(Embed embed) : embed_(std::move(embed)) {}

std::map<std::string, double> SkillSuggester::scores(const std::string& query,
                                                     const std::map<std::string, SuggestableSkill>& skills) {
    std::map<std::string, double> out;
    if (skills.empty()) return out;
    std::lock_guard<std::mutex> lock(mutex_);
    // Each description is embedded once; a turn then costs one query embedding.
    std::vector<std::string> missingNames, missingTexts;
    for (const auto& [name, skill] : skills) {
        const std::string text = matchText(name, skill);
        if (!cache_.count({name, text})) {
            missingNames.push_back(name);
            missingTexts.push_back(text);
        }
    }
    if (!missingTexts.empty()) {
        const auto vectors = embed_(missingTexts);
        if (vectors.size() != missingTexts.size()) {
            throw std::runtime_error("embedding batch returned " + std::to_string(vectors.size()) + " vectors for " +
                                     std::to_string(missingTexts.size()) + " texts");
        }
        for (std::size_t i = 0; i < vectors.size(); ++i) cache_[{missingNames[i], missingTexts[i]}] = normalized(vectors[i]);
    }
    const auto asked = embed_({cutForEmbedder(std::string(kQueryPrompt) + query.substr(0, kQueryChars))});
    if (asked.size() != 1) throw std::runtime_error("the embedder returned no vector for the request");
    const std::vector<float> q = normalized(asked[0]);
    for (const auto& [name, skill] : skills) {
        const std::vector<float>& v = cache_.at({name, matchText(name, skill)});
        if (v.size() != q.size()) throw std::runtime_error("embedding sizes differ between a skill and the request");
        double dot = 0;
        for (std::size_t i = 0; i < q.size(); ++i) dot += static_cast<double>(q[i]) * v[i];
        out[name] = dot;
    }
    return out;
}

std::vector<std::string> SkillSuggester::suggest(const std::string& query,
                                                 const std::map<std::string, SuggestableSkill>& skills,
                                                 const std::set<std::string>& loaded) {
    if (!embed_ || trim(query).empty() || skills.empty() || asksAboutATopic(query)) return {};
    {
        std::lock_guard<std::mutex> lock(mutex_);
        if (std::chrono::steady_clock::now() < pausedUntil_) return {};
    }
    std::map<std::string, double> scored;
    try {
        scored = scores(query, skills);
    } catch (const std::exception& e) {
        // A hint is optional and the skill list is still in the prompt: one failed call a minute, not one a turn.
        std::lock_guard<std::mutex> lock(mutex_);
        pausedUntil_ = std::chrono::steady_clock::now() + kRetryCooldown;
        if (onFailure) onFailure(e.what());
        return {};
    }
    std::vector<std::pair<std::string, double>> ranked(scored.begin(), scored.end());
    std::sort(ranked.begin(), ranked.end(), [](const auto& a, const auto& b) {
        return a.second != b.second ? a.second > b.second : a.first < b.first;
    });
    const std::string& leader = ranked[0].first;
    const double best = ranked[0].second;
    // Two unrelated skills scoring alike is a guess: the best must lead every skill it does not pair with.
    const std::vector<std::string> mates = companions(skills, leader);
    double rival = -1e9;
    for (std::size_t i = 1; i < ranked.size(); ++i) {
        if (std::find(mates.begin(), mates.end(), ranked[i].first) == mates.end()) rival = std::max(rival, ranked[i].second);
    }
    if (best - rival + kLeadEpsilon < lead) return {};
    const double floor = std::max(threshold, best - margin);
    std::vector<std::string> picked;
    for (const auto& [name, score] : ranked) {
        if (score >= floor && !loaded.count(name) && picked.size() < topK) picked.push_back(name);
    }
    std::vector<std::string> result = picked;
    for (const auto& name : picked) {
        const std::vector<std::string> pairs = companions(skills, name);
        for (std::size_t i = 0; i < pairs.size() && i < kPairsShown; ++i) {
            const std::string& other = pairs[i];
            if (!loaded.count(other) && std::find(result.begin(), result.end(), other) == result.end() &&
                scored.at(other) >= companionThreshold) {
                result.push_back(other);
            }
        }
    }
    return result;
}

} // namespace gaia
