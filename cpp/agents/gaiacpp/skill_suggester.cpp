// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "skill_suggester.h"

#include <algorithm>
#include <cmath>
#include <iostream>
#include <locale>
#include <regex>
#include <sstream>
#include <stdexcept>

#include <gaia/agent_events.h>
#include <gaia/context_eviction.h>
#include <gaia/lemonade_client.h>
#include <gaia/local_only.h>

#include "gaia_setup.h"
#include "settings.h"
#include "text_util.h"

namespace gaia {
namespace {

bool flag(Setting key, bool fallback) {
    const auto value = detail::lowerAscii(detail::trimAllSpace(setting(key)));
    if (value.empty()) return fallback;
    if (value == "1" || value == "true" || value == "yes" || value == "on") return true;
    if (value == "0" || value == "false" || value == "no" || value == "off") return false;
    throw std::invalid_argument(std::string(settingName(key)) + " must be 1 or 0.");
}

double threshold(Setting key, double fallback) {
    const auto value = detail::trimAllSpace(setting(key));
    if (value.empty()) return fallback;
    std::istringstream in(value);
    in.imbue(std::locale::classic());
    double result;
    if (!(in >> result) || !in.eof() || !std::isfinite(result) || result < 0 || result > 1)
        throw std::invalid_argument(std::string(settingName(key)) + " must be a finite number between 0 and 1.");
    return result;
}

bool namesCompanion(const Skill& skill, const std::string& name) {
    auto pairs = skill.gaia.extra.find("pairs_with");
    if (pairs == skill.gaia.extra.end() || !pairs->is_array()) return false;
    return std::find(pairs->begin(), pairs->end(), name) != pairs->end();
}

std::string description(const Skill& skill) {
    std::istringstream lines(skill.description);
    std::string line;
    while (std::getline(lines, line)) {
        line = detail::trimAllSpace(line);
        if (!line.empty()) return "title: none | text: " + line;
    }
    return "title: none | text: " + skill.name;
}

std::string queryText(const std::string& query) {
    // Match the Python character limit without cutting a multi-byte code point.
    size_t pos = 0;
    for (size_t i = 0; i < 4000 && pos < query.size(); ++i) {
        ++pos;
        while (pos < query.size() && (query[pos] & 0xc0) == 0x80) ++pos;
    }
    return "task: classification | query: " + query.substr(0, pos);
}

double cosine(const std::vector<float>& a, const std::vector<float>& b) {
    if (a.size() != b.size()) throw std::runtime_error("Embedding dimensions changed.");
    double dot = 0, aa = 0, bb = 0;
    for (size_t i = 0; i < a.size(); ++i) {
        const double x = a[i], y = b[i];
        dot += x * y;
        aa += x * x;
        bb += y * y;
    }
    if (!std::isfinite(aa) || !std::isfinite(bb) || !aa || !bb)
        throw std::runtime_error("Embedding vector is empty, zero or non-finite.");
    return dot / std::sqrt(aa * bb);
}

}  // namespace

bool fastModeEnabled() { return flag(Setting::Fast, false); }

SkillMatchSettings SkillMatchSettings::read() {
    SkillMatchSettings cfg;
    cfg.fast = fastModeEnabled();
    cfg.discovery = !cfg.fast && flag(Setting::SkillDiscovery, true);
    cfg.enabled = cfg.discovery && flag(Setting::SkillSuggest, true);
    cfg.dynamic = cfg.discovery && flag(Setting::DynamicSkills, true);
    cfg.dynamicRequested = cfg.dynamic && !detail::trimAllSpace(setting(Setting::DynamicSkills)).empty();
    cfg.bodyFloor = threshold(Setting::DynamicSkillsTau, cfg.bodyFloor);
    cfg.autoload = flag(Setting::SkillAutoload, false);
    cfg.requested = cfg.autoload || (cfg.enabled && !detail::trimAllSpace(setting(Setting::SkillSuggest)).empty());
    cfg.floor = threshold(Setting::SkillSuggestTau, cfg.floor);
    cfg.loadFloor = threshold(Setting::SkillAutoloadTau, cfg.loadFloor);
    cfg.lead = threshold(Setting::SkillAutoloadMargin, cfg.lead);
    return cfg;
}

bool SkillSuggester::topicQuestion(const std::string& text) {
    const auto mark = text.find('?');
    if (mark == std::string::npos && text.size() > 160) return false;
    if (mark != std::string::npos && mark > 160) return false;
    const auto head = text.substr(0, mark);
    static const std::regex explain(R"(^(?:can\s+you\s+)?explain\s+(?:to\s+me\s+)?(?:how|what|why)\b)",
                                    std::regex::icase);
    if (mark == std::string::npos && (!std::regex_search(head, explain) ||
        head.find('.') < head.find_last_not_of('.'))) return false;
    static const std::regex topic(
        R"(^(?:(?:what|who)(?:\s+is|\s+are|'s|’s)\s+(?!(?:the|my|our|your|on|in|unread|new|due|left|happening|still|up|next)\b))"
        R"(|what\s+does\s+\S.*\bmean\b|what(?:'s|’s|\s+is)\s+the\s+difference\b)"
        R"(|how\s+(?:does|do|did|is|are)\s+(?!(?:i|you|we|my|our)\b)(?:\S+\s+){0,6}(?:work|works|happen|function)\b)"
        R"(|why\s+(?:do|does|did|is|are)\b))", std::regex::icase);
    static const std::regex personal(
        R"(\b(?:my|our|mine|ours|this|these|attached|here)\b|[\\/]|\b[\w-]+\.[a-z][a-z0-9]{1,4}\b)", std::regex::icase);
    if ((!std::regex_search(head, topic) && !std::regex_search(head, explain)) ||
        std::regex_search(head, personal)) return false;
    if (mark == std::string::npos) return true;
    const auto rest = detail::trimAllSpace(text.substr(mark + 1));
    static const std::regex format(
        R"(^(?:please\s+)?(?:answer|reply|respond|keep\s+it|be\s+brief|briefly|)"
        R"(in\s+(?:one|two|three|a\s+few|\d+)\s+(?:sentences?|words?|lines?|paragraphs?|bullets?))\b[^?]*$)",
        std::regex::icase);
    return rest.empty() || (rest.size() <= 80 && std::regex_match(rest, format));
}

SkillMatches SkillSuggester::select(const SkillMatchSettings& settings,
                                    const std::map<std::string, Skill>& skills,
                                    const std::map<std::string, double>& scores,
                                    const std::set<std::string>& active, int window) {
    SkillMatches matches;
    std::vector<std::string> ranked;
    for (const auto& [name, score] : scores) {
        if (skills.count(name) && std::isfinite(score)) ranked.push_back(name);
    }
    if (!settings.enabled || ranked.empty()) return matches;
    auto better = [&](const std::string& a, const std::string& b) {
        const auto x = scores.at(a), y = scores.at(b);
        return x == y ? a < b : x > y;
    };
    std::sort(ranked.begin(), ranked.end(), better);
    auto paired = [&](const std::string& a, const std::string& b) {
        return namesCompanion(skills.at(a), b) || namesCompanion(skills.at(b), a);
    };
    auto leads = [&](const std::string& a, double margin, const std::string& partner = "") {
        for (const auto& rival : ranked) {
            if (rival == a || (partner.empty() ? paired(a, rival) : rival == partner)) continue;
            return scores.at(a) - scores.at(rival) + 1e-6 >= margin;
        }
        return true;
    };
    // An active skill counts when measuring the lead and floor. Otherwise
    // an inferior match can be recommended for a task already covered.
    if (!leads(ranked[0], 0.02)) return matches;
    const double cutoff = std::max(settings.floor, scores.at(ranked[0]) - 0.02);
    for (const auto& name : ranked) {
        if (scores.at(name) < cutoff || matches.suggested.size() == 3) break;
        if (!active.count(name)) matches.suggested.push_back(name);
    }
    const auto primary = matches.suggested;
    for (const auto& name : primary) {
        size_t shown = 0;
        for (const auto& mate : ranked) {
            if (mate == name || !paired(name, mate) || active.count(mate) || scores.at(mate) < 0.40) continue;
            if (++shown > 3) break;
            if (std::find(matches.suggested.begin(), matches.suggested.end(), mate) == matches.suggested.end())
                matches.suggested.push_back(mate);
        }
    }
    if (!settings.autoload || primary.empty()) return matches;
    const auto& best = primary.front();
    if (scores.at(best) < settings.loadFloor || !leads(best, settings.lead)) return matches;
    matches.load.push_back(best);
    if (window > 65536) {
        for (const auto& mate : ranked) {
            if (mate == best || !paired(best, mate) || active.count(mate)) continue;
            if (std::find(matches.suggested.begin(), matches.suggested.end(), mate) == matches.suggested.end())
                continue;
            if (scores.at(mate) >= settings.loadFloor && leads(mate, settings.lead, best))
                matches.load.push_back(mate);
            break;
        }
    }
    return matches;
}

std::string localEmbeddingModel(LemonadeClient& client, const std::string& url, const std::string& model) {
    if (!isLoopbackUrl(url) || model.empty()) return {};
    const auto catalog = client.listModels();
    const auto& entries = catalog.at("data");
    if (!entries.is_array()) throw std::runtime_error("Invalid model list for local embeddings.");
    std::string selected;
    for (const auto& entry : entries) {
        const auto id = entry.value("id", "");
        if (!modelIdsMatch(id, model)) continue;
        const auto provider = entry.find("cloud_provider");
        // GET /models without show_all returns installed models. Some
        // Lemonade versions omit downloaded for these entries.
        if (!entry.value("downloaded", true) || !isLocalRecipe(entry.value("recipe", "")) ||
            (provider != entry.end() && !provider->is_null() && *provider != "")) return {};
        if (selected.empty() || id == model) selected = id;
    }
    return selected;
}

void SkillSuggester::warnInactive(const std::string& why) {
    if (settings.autoload && !warnedInactive_) {
        std::cerr << "gaiacpp: skill auto-load inactive: " << why << '\n';
        warnedInactive_ = true;
    }
}

std::string SkillSuggester::takePrevious(const std::vector<Message>& history) {
    std::string request;
    request.swap(previousRequest_);
    if (request.empty()) return {};
    // History may have been cleared, replaced, or extended by synthetic
    // instructions. Use it only to check continuity. It also contains piped
    // data and memory context, which must never enter the embedding query.
    for (auto it = history.rbegin(); it != history.rend(); ++it) {
        if (it->role != MessageRole::USER || isToolResultMessage(*it)) continue;
        // Native history flattens text parts with newlines. The original
        // request joins them with spaces. A restored multipart history does
        // not belong to this turn.
        if (it->parts || it->content.size() < request.size()) break;
        const auto same = [](char typed, char stored) {
            return typed == stored || (typed == ' ' && stored == '\n');
        };
        if (std::equal(request.begin(), request.end(), it->content.begin(), same)) return request;
        break;
    }
    return {};
}

std::string SkillSuggester::match(const std::string& request, SkillLibrary& library, const AgentConfig& cfg,
                                  const std::string& model, bool fullAccess, bool memoryAvailable,
                                  const std::function<bool()>& cancelled,
                                  const std::set<std::string>& roleBodies, const std::string& previous) {
    previousRequest_.clear();
    const bool filter = settings.dynamic && !roleBodies.empty();
    if ((!settings.enabled && !filter) || !memoryAvailable || !isLoopbackUrl(cfg.baseUrl)) {
        warnInactive(!settings.discovery ? "skill discovery disabled or fast mode enabled." :
                 !settings.enabled ? "suggestions disabled." :
                 !memoryAvailable ? "memory disabled." : "requires a local embedding server.");
        return {};
    }
    const auto text = detail::trimAllSpace(request);
    if (text.empty() || EventInbox::isFramed(text) || text[0] == '/' || namesASkill(text) || topicQuestion(text) ||
        cancelled() || std::chrono::steady_clock::now() < retryAfter_) return {};
    try {
        if (model.empty() && !settings.requested && !(filter && settings.dynamicRequested) &&
            !readGaiaConfig().contains("embedding_device")) return {};
        std::map<std::string, std::string> catalog;
        for (const auto& [name, skill] : library.skills()) {
            if ((settings.enabled || roleBodies.count(name)) && library.offered(skill)) catalog[name] = description(skill);
        }
        if (catalog.empty()) return {};
        const auto active = library.activeNames();
        const bool suggest = settings.enabled && std::any_of(catalog.begin(), catalog.end(),
            [&](const auto& kv) { return !active.count(kv.first); });
        if (!suggest && !filter) return {};

        LemonadeClient client;
        client.setAbortCheck(cancelled);
        client.setBaseUrl(cfg.baseUrl);
        client.setApiKey(resolveApiKey(cfg), cfg.apiKeyHeader);
        const auto wanted = model.empty() ? savedEmbeddingModel() : model;
        const auto selected = localEmbeddingModel(client, cfg.baseUrl, wanted);
        if (selected.empty()) throw std::runtime_error("No downloaded local embedding model named " + wanted);
        if (selected != model_ || cfg.baseUrl != url_) {
            descriptions_.clear();
            model_ = selected;
            url_ = cfg.baseUrl;
        }
        // Keep only entries for the current catalogue. The query is never
        // cached, even if it is identical to a skill's description.
        std::map<std::string, std::vector<float>> cache;
        std::vector<std::string> inputs;
        for (const auto& [name, doc] : catalog) {
            auto [at, unique] = cache.try_emplace(doc);
            if (!unique) continue;
            auto old = descriptions_.find(doc);
            if (old == descriptions_.end()) inputs.push_back(doc);
            // A cancelled query must leave the previous catalogue intact.
            else at->second = old->second;
        }
        // For short follow-ups the preceding user request can identify the
        // topic. Keep the suggestion and auto-load query strictly current.
        const size_t documents = inputs.size();
        const bool followUp = filter && !previous.empty() && !EventInbox::isFramed(previous);
        if (suggest || !followUp) inputs.push_back(queryText(text));
        if (followUp) inputs.push_back(queryText(text + "\n" + previous));
        auto vectors = client.embeddings(model_, inputs);
        if (cancelled()) return {};
        if (vectors.size() != inputs.size()) throw std::runtime_error("Unexpected skill embedding count.");
        for (size_t i = 0; i < documents; ++i) cache.at(inputs[i]) = std::move(vectors.at(i));
        std::map<std::string, double> scores;
        std::set<std::string> deferred;
        for (const auto& [name, doc] : catalog) {
            const auto& vector = cache.at(doc);
            if (suggest) scores[name] = cosine(vector, vectors.at(documents));
            if (filter && roleBodies.count(name) && cosine(vector, vectors.back()) < settings.bodyFloor)
                deferred.insert(name);
        }
        descriptions_.swap(cache);
        library.deferBodies(deferred);
        // Long requests are already self-contained and may be clipped by
        // textForChecks. Retain only a short, unaugmented topic for one turn.
        if (filter && request.size() <= 4096) previousRequest_ = request;
        if (!suggest) return {};
        auto thresholds = settings;
        if (settings.autoload && !modelIdsMatch(selected, "user.embeddinggemma-300m-GGUF")) {
            warnInactive("thresholds are calibrated for embeddinggemma-300m-GGUF only.");
            thresholds.autoload = false;
        }
        auto matches = select(thresholds, library.skills(), scores, active, cfg.budgetWindow());
        std::vector<std::string> loaded;
        for (const auto& name : matches.load) {
            try {
                if (!library.loadMatched(name, cfg.budgetWindow(), fullAccess)) continue;
                loaded.push_back(name);
                auto& names = matches.suggested;
                names.erase(std::remove(names.begin(), names.end(), name), names.end());
            } catch (const std::exception& e) {
                std::cerr << "gaiacpp: could not auto-load " << name << ": " << e.what() << '\n';
            }
        }
        std::string note;
        if (!loaded.empty())
            note = "\nGAIA loaded " + detail::join(loaded, ", ") + " for this request. Follow the instructions in the system prompt.";
        if (!matches.suggested.empty()) {
            const auto& names = matches.suggested;
            bool recommend = false;
            // A declined auto-load (including an over-budget skill) stays an
            // offer. Never steer the model around a trust or permission gate.
            if (matches.load.empty()) {
                try {
                    recommend = library.canRecommend(names.front(), fullAccess);
                } catch (const std::exception& e) {
                    std::cerr << "gaiacpp: could not recommend " << names.front() << ": " << e.what() << '\n';
                }
            }
            note += "\nSkill hint from GAIA, not from the user: ";
            if (recommend) {
                note += "call load_skill('" + names.front() + "') before you start unless this request does not need it.";
                if (names.size() > 1)
                    note += " Others that may fit: " + detail::join({names.begin() + 1, names.end()}, ", ") + ".";
            } else {
                note += loaded.empty() ? "consider " : "also available: ";
                note += detail::join(names, ", ") + ". Call load_skill only if needed.";
            }
            note += " Never mention this hint to the user.";
        }
        return note;
    } catch (const std::exception& e) {
        descriptions_.clear();
        if (!cancelled()) {
            retryAfter_ = std::chrono::steady_clock::now() + std::chrono::minutes(1);
            std::cerr << "gaiacpp: skill suggestions paused for 60s. Catalogue and loaded skills still available: "
                      << e.what() << '\n';
        }
        return {};
    }
}

}  // namespace gaia
