// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "learning.h"

#include <algorithm>
#include <atomic>
#include <cctype>
#include <cerrno>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <set>

#ifdef _WIN32
#include <process.h>
#include <windows.h>
#else
#include <signal.h>
#include <unistd.h>
#endif

#include <gaia/security.h>

#include "gaia_agent.h"

namespace gaia {

namespace fs = std::filesystem;

namespace {

constexpr const char* kVia = "gaiacpp-learning";

std::string trimmed(const std::string& s) {
    const size_t a = s.find_first_not_of(" \t\r\n");
    return a == std::string::npos ? "" : s.substr(a, s.find_last_not_of(" \t\r\n") - a + 1);
}

size_t charCount(const std::string& s) {
    size_t n = 0;
    for (unsigned char c : s) n += (c & 0xC0) != 0x80;
    return n;
}

bool wordByte(unsigned char c) { return std::isalnum(c) || c >= 0x80; }

// Lowercased runs of letters and digits; a non-ASCII byte counts as a letter.
std::set<std::string> wordsOf(const std::string& text) {
    std::set<std::string> out;
    std::string word;
    for (unsigned char c : text) {
        if (wordByte(c)) {
            word.push_back(static_cast<char>(std::tolower(c)));
        } else if (!word.empty()) {
            out.insert(std::move(word));
            word.clear();
        }
    }
    if (!word.empty()) out.insert(std::move(word));
    return out;
}

// One run of blanks for every run, so two quotes of the same words compare equal.
std::string squeezed(const std::string& text) {
    std::string out;
    bool gap = false;
    for (unsigned char c : trimmed(text)) {
        if (std::isspace(c)) {
            gap = true;
            continue;
        }
        if (gap) out += ' ';
        gap = false;
        out += static_cast<char>(c);
    }
    return out;
}

std::string textOf(const json& object, const char* key) {
    return object.is_object() && object.contains(key) && object[key].is_string() ? object[key].get<std::string>()
                                                                                 : std::string();
}

// A character that hides text, or reorders it, on the screen it is shown on: zero-width
// and bidirectional controls, the byte-order mark, the soft hyphen. `i` is its first byte.
size_t hiddenAt(const std::string& s, size_t i) {
    const auto b = [&](size_t k) { return i + k < s.size() ? static_cast<unsigned char>(s[i + k]) : 0; };
    if (b(0) == 0xC2 && b(1) == 0xAD) return 2;
    if (b(0) == 0xEF && b(1) == 0xBB && b(2) == 0xBF) return 3;
    if (b(0) == 0xE2 && b(1) == 0x80 && ((b(2) >= 0x8B && b(2) <= 0x8F) || (b(2) >= 0xAA && b(2) <= 0xAE))) return 3;
    if (b(0) == 0xE2 && b(1) == 0x81 && b(2) >= 0xA0 && b(2) <= 0xAF) return 3;
    return 0;
}

// Whether the place `snippet` names in `text` is one place, and whole words.
std::string onePlaceRefusal(const std::string& text, const std::string& snippet) {
    const auto spans = findSnippetSpans(text, snippet);
    if (spans.empty()) return "the words to replace are not in the section";
    if (spans.size() > 1) {
        return "the words to replace appear " + std::to_string(spans.size()) +
               " times in the section, and a suggestion changes one place";
    }
    const size_t a = spans[0].first, b = spans[0].second;
    const bool cutsStart = a > 0 && wordByte(static_cast<unsigned char>(text[a])) &&
                           wordByte(static_cast<unsigned char>(text[a - 1]));
    const bool cutsEnd = b < text.size() && b > 0 && wordByte(static_cast<unsigned char>(text[b - 1])) &&
                         wordByte(static_cast<unsigned char>(text[b]));
    return cutsStart || cutsEnd ? "the words to replace are part of a longer word" : "";
}

bool madeHere(const SkillDelta& d) { return textOf(d.provenance, "via") == kVia; }

// A suggestion whose chat is gone, or made before the user erased memory.
bool outlived(MemoryStore& store, const SkillDelta& d) {
    if (d.provenance.is_object() && d.provenance.contains("erase_count") &&
        d.provenance["erase_count"].is_number_integer() &&
        d.provenance["erase_count"].get<std::int64_t>() != store.eraseCount()) {
        return true;
    }
    const std::string session = textOf(d.provenance, "session");
    return !session.empty() && store.sessionDeleted(session);
}

// A suggestion this agent may act on: made here, staged and live, under one of its scopes.
std::optional<SkillDelta> waiting(MemoryStore& store, const std::string& id) {
    std::optional<SkillDelta> d = store.findDelta(id);
    const auto& scopes = GaiaAgent::learnedSkillScopes();
    if (!d || d->status != SkillDelta::kStaged || !d->supersededBy.empty() || !madeHere(*d) ||
        std::find(scopes.begin(), scopes.end(), d->scope) == scopes.end()) {
        return std::nullopt;
    }
    if (outlived(store, *d)) {
        store.archiveDelta(id);
        return std::nullopt;
    }
    return d;
}

// Why one side of a suggestion can't be shown exactly on a one-line card, or "".
std::string unshowable(const std::string& text) {
    if (charCount(text) > SkillLearner::kMaxShownChars) return "it is too long to show in full on the approval card";
    if (SkillLearner::onCard(text) != text) return "it holds line breaks or characters that don't show";
    return "";
}

// Why a waiting suggestion can't be applied as the card would show it, or "".
std::string unapprovable(MemoryStore& store, const SkillLibrary& skills, const SkillDelta& d) {
    // Only what the user said may become a standing instruction; a row that claims any other origin stays inert.
    if (textOf(d.provenance, "source") != "user_instruction") return "it did not come from the user's own words";
    if (d.kind != SkillDelta::kReplaceSnippet) return "it is not a change of words in one place";
    const std::string oldText = textOf(d.payload, "old"), newText = textOf(d.payload, "new");
    for (const std::string& side : {oldText, newText}) {
        const std::string why = unshowable(side);
        if (!why.empty()) return why;
    }
    Skill skill;
    try {
        skill = skills.loadFull(d.baseName);
    } catch (const std::exception& e) {
        return std::string("its skill can't be read: ") + e.what();
    }
    for (const SkillSection& section : parseSkillSections(skill.body)) {
        if (section.slug != d.anchorSection) continue;
        const std::string place = onePlaceRefusal(section.text, oldText);
        if (!place.empty()) return place;
        std::vector<SkillDelta> beside;
        const std::string key = supersessionKey(d);
        for (SkillDelta& active : store.searchDeltas(d.baseName, GaiaAgent::learnedSkillScopes(), SkillDelta::kActive)) {
            if (supersessionKey(active) != key) beside.push_back(std::move(active));
        }
        return skillDeltaRefusal(skill.body, d, beside);
    }
    return "the skill no longer has the section '" + SkillLearner::onCard(d.anchorSection) + "'";
}

}  // namespace

bool SkillLearner::enabledByEnvironment() {
    std::string v = trimmed(getEnvVar("GAIA_LEARNING"));
    std::transform(v.begin(), v.end(), v.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    return v == "1" || v == "true" || v == "yes" || v == "on";
}

bool SkillLearner::learnable(const std::string& rootLabel) {
    return rootLabel == "agent-bundled" || rootLabel == "user";
}

SkillLibrary SkillLearner::library() {
    std::vector<SkillRoot> roots;
    for (SkillRoot& root : SkillLibrary::defaultRoots()) {
        if (learnable(root.label)) roots.push_back(std::move(root));
    }
    return SkillLibrary(std::move(roots));
}

void SkillLearner::enqueue(LearningItem item) {
    item.userMessage = trimmed(item.userMessage);
    if (item.skills.empty() || item.userMessage.empty() || charCount(item.userMessage) > kMaxMessageChars) return;
    std::lock_guard<std::mutex> lock(mu_);
    queue_.push_back(std::move(item));
    if (queue_.size() > kMaxQueued) queue_.pop_front();
}

size_t SkillLearner::queued() const {
    std::lock_guard<std::mutex> lock(mu_);
    return queue_.size();
}

std::string SkillLearner::onCard(const std::string& text) {
    std::string out;
    for (size_t i = 0; i < text.size();) {
        if (const size_t hidden = hiddenAt(text, i)) {
            i += hidden;
            continue;
        }
        const unsigned char c = static_cast<unsigned char>(text[i++]);
        out += c < 0x20 || c == 0x7F ? ' ' : static_cast<char>(c);
    }
    return out;
}

std::string SkillLearner::systemPrompt() {
    return "You read one message a user sent to an AI assistant and decide whether it corrects how one of the "
           "assistant's skills should work from now on. A skill is a set of written instructions; you are given "
           "the skills in use, split into named sections.\n\n"
           "Answer with one JSON object and nothing else.\n\n"
           "Most messages are not corrections. A question, a new task, thanks, a request about this one result, or "
           "anything that does not say how the skill should work in future gets:\n"
           "{\"lesson\": null}\n\n"
           "When the message does say how a skill should work from now on, answer:\n"
           "{\"lesson\": {\"skill\": \"<skill name>\", \"section\": \"<section name>\", \"replaces\": \"<the exact "
           "words in that section that are wrong, copied from it>\", \"corrected_text\": \"<the words to put in "
           "their place>\"}}\n\n"
           "Rules:\n"
           "- Change only what the user asked for. Copy enough of the line into replaces that it names one place "
           "in the section, and keep it on one line.\n"
           "- Use only words from the user's message and from the section. Add no instruction the user did not give.\n"
           "- When the section says a part was already corrected and the user is revising that, give the same "
           "replaces text that correction used.\n"
           "- When unsure, answer {\"lesson\": null}.";
}

std::string SkillLearner::userPrompt(const LearningItem& item, MemoryStore& store, const SkillLibrary& skills) {
    std::string out = "USER MESSAGE:\n<<<\n" + item.userMessage + "\n>>>\n\nSKILLS IN USE:\n";
    size_t used = 0;
    bool any = false;
    for (const std::string& name : item.skills) {
        Skill skill;
        try {
            skill = skills.loadFull(name);
        } catch (const std::exception& e) {
            std::cerr << "learning: skill " << name << " is left out of the review: " << e.what() << std::endl;
            continue;
        }
        std::string block = "\n=== skill: " + name + " ===\n";
        for (const SkillSection& section : parseSkillSections(skill.body)) {
            block += "--- section: " + section.slug + " ---\n" + section.text + "\n";
        }
        for (const SkillDelta& d : store.searchDeltas(name, GaiaAgent::learnedSkillScopes(), SkillDelta::kActive)) {
            if (d.kind != SkillDelta::kReplaceSnippet) continue;
            block += "Already corrected in section " + d.anchorSection + ": \"" + textOf(d.payload, "old") +
                     "\" now reads \"" + textOf(d.payload, "new") + "\".\n";
        }
        if (used + block.size() > kMaxSkillBytes) {
            std::cerr << "learning: skill " << name << " is left out of the review: with it the skills are over "
                      << kMaxSkillBytes << " bytes" << std::endl;
            continue;
        }
        used += block.size();
        out += block;
        any = true;
    }
    return any ? out : std::string();
}

std::optional<LearningProposal> SkillLearner::parseReply(const std::string& reply) {
    const size_t open = reply.find('{'), close = reply.rfind('}');
    if (open == std::string::npos || close == std::string::npos || close < open) {
        throw std::invalid_argument("the reply holds no JSON object");
    }
    const json parsed = json::parse(reply.substr(open, close - open + 1), nullptr, false);
    if (!parsed.is_object() || !parsed.contains("lesson")) {
        throw std::invalid_argument("the reply is not a JSON object with a \"lesson\"");
    }
    const json& lesson = parsed["lesson"];
    if (lesson.is_null()) return std::nullopt;
    if (!lesson.is_object()) throw std::invalid_argument("\"lesson\" is neither null nor an object");
    LearningProposal p;
    for (auto [key, field] : {std::pair<const char*, std::string*>{"skill", &p.skill},
                              {"section", &p.section},
                              {"replaces", &p.replaces},
                              {"corrected_text", &p.correctedText}}) {
        if (!lesson.contains(key)) continue;
        if (!lesson[key].is_string()) throw std::invalid_argument(std::string("\"") + key + "\" is not text");
        *field = lesson[key].get<std::string>();
    }
    return p;
}

std::vector<std::string> SkillLearner::wordsFromNowhere(const std::string& correctedText,
                                                        const std::string& userMessage,
                                                        const std::string& sectionText) {
    // Joining words a rewording needs, which change no meaning on their own.
    static const std::set<std::string> glue = {"a", "an", "the", "and", "or", "to", "of", "in", "on", "for",
                                               "with", "by", "is", "are", "be", "it", "this", "that", "as", "at"};
    const std::set<std::string> said = wordsOf(userMessage), there = wordsOf(sectionText);
    std::vector<std::string> out;
    for (const std::string& word : wordsOf(correctedText)) {
        if (!said.count(word) && !there.count(word) && !glue.count(word)) out.push_back(word);
    }
    return out;
}

std::string SkillLearner::stage(const LearningItem& item, const LearningProposal& proposal, MemoryStore& store,
                                const SkillLibrary& skills, std::string* id) {
    if (std::find(item.skills.begin(), item.skills.end(), proposal.skill) == item.skills.end()) {
        return "it names a skill this chat did not use: '" + onCard(proposal.skill) + "'";
    }
    Skill skill;
    try {
        skill = skills.loadFull(proposal.skill);
    } catch (const std::exception& e) {
        return std::string("the skill can't be read: ") + e.what();
    }
    const std::vector<SkillSection> sections = parseSkillSections(skill.body);
    const SkillSection* section = findSkillSection(sections, proposal.section);
    if (!section) return "the skill has no section '" + onCard(proposal.section) + "'";
    if (trimmed(proposal.replaces).empty()) return "it does not say which words to replace";
    if (trimmed(proposal.correctedText).empty()) return "it would delete text instead of correcting it";
    if (squeezed(proposal.replaces) == squeezed(proposal.correctedText)) return "it changes nothing";
    for (const std::string& side : {proposal.replaces, proposal.correctedText}) {
        const std::string why = unshowable(side);
        if (!why.empty()) return why;
    }
    // Shell syntax the old words did not have turns a sentence into a command.
    for (const char symbol : std::string("|;&<>$`")) {
        if (proposal.correctedText.find(symbol) != std::string::npos &&
            proposal.replaces.find(symbol) == std::string::npos) {
            return std::string("it adds '") + symbol + "', which the words it replaces did not have";
        }
    }
    if (!MemoryStore::refusalFor(proposal.correctedText).empty()) return "it holds what looks like a credential";
    const std::vector<std::string> invented = wordsFromNowhere(proposal.correctedText, item.userMessage, section->text);
    if (!invented.empty()) {
        std::string list;
        for (size_t i = 0; i < invented.size() && i < 5; ++i) list += (i ? ", " : "") + invented[i];
        return "it uses words the user did not write: " + onCard(list);
    }
    const std::string place = onePlaceRefusal(section->text, proposal.replaces);
    if (!place.empty()) return place;

    SkillDelta delta;
    delta.baseName = proposal.skill;
    delta.scope = GaiaAgent::learnedSkillScopes().front();
    delta.kind = SkillDelta::kReplaceSnippet;
    delta.anchorSection = section->slug;
    delta.anchorDigest = section->digest();
    delta.payload = {{"old", proposal.replaces}, {"new", proposal.correctedText}};
    // The chat's id, never its text: memory holds the lesson, not the message it came from.
    delta.provenance = {{"source", "user_instruction"},
                        {"via", kVia},
                        {"session", item.sessionId},
                        {"erase_count", item.eraseCount}};

    const std::string key = supersessionKey(delta);
    std::vector<SkillDelta> beside;
    for (SkillDelta& d : store.searchDeltas(proposal.skill, GaiaAgent::learnedSkillScopes(), SkillDelta::kActive)) {
        if (supersessionKey(d) != key) {
            beside.push_back(std::move(d));
        } else if (squeezed(textOf(d.payload, "new")) == squeezed(proposal.correctedText)) {
            return "the skill already has this correction";
        }
    }
    const std::vector<SkillDelta> staged =
        store.searchDeltas(proposal.skill, GaiaAgent::learnedSkillScopes(), SkillDelta::kStaged);
    for (const SkillDelta& d : staged) {
        if (supersessionKey(d) == key && squeezed(textOf(d.payload, "new")) == squeezed(proposal.correctedText)) {
            return "this correction is already waiting for approval";
        }
    }
    const std::string why = skillDeltaRefusal(skill.body, delta, beside);
    if (!why.empty()) return why;

    const std::string stored = store.putDelta(delta, skill.root, skill.version ? *skill.version : "", item.eraseCount);
    if (stored.empty()) return "memory was erased after the message was sent";
    // A newer suggestion for the same words replaces the one still waiting.
    for (const SkillDelta& d : staged) {
        if (supersessionKey(d) == key) store.supersedeDelta(d.id, stored);
    }
    if (id) *id = stored;
    return "";
}

std::vector<SkillDelta> SkillLearner::pending(MemoryStore& store) {
    std::vector<SkillDelta> out;
    for (SkillDelta& d : store.searchDeltas("", GaiaAgent::learnedSkillScopes(), SkillDelta::kStaged)) {
        if (!madeHere(d)) continue;
        if (outlived(store, d)) {
            store.archiveDelta(d.id);
            continue;
        }
        out.push_back(std::move(d));
    }
    return out;
}

std::string SkillLearner::describe(MemoryStore& store, const SkillLibrary& skills, const std::string& id) {
    const std::optional<SkillDelta> d = waiting(store, id);
    if (!d) return "";
    const std::string why = unapprovable(store, skills, *d);
    if (!why.empty()) {
        return "This suggestion for the '" + onCard(d->baseName) + "' skill can't be applied: " + why +
               ". Allowing it changes nothing.";
    }
    const std::string key = supersessionKey(*d);
    bool revises = false;
    for (const SkillDelta& active : store.searchDeltas(d->baseName, GaiaAgent::learnedSkillScopes(), SkillDelta::kActive)) {
        revises = revises || supersessionKey(active) == key;
    }
    return "Change the '" + onCard(d->baseName) + "' skill, section '" + onCard(d->anchorSection) + "': replace \"" +
           textOf(d->payload, "old") + "\" with \"" + textOf(d->payload, "new") + "\"?" +
           (revises ? " This takes the place of an earlier correction to the same words." : "") +
           " The skill's file is not changed, and this can be undone.";
}

std::string SkillLearner::approve(MemoryStore& store, const SkillLibrary& skills, const std::string& id) {
    const std::optional<SkillDelta> d = waiting(store, id);
    if (!d) return "No skill suggestion with id '" + onCard(id) + "' is waiting.";
    const std::string why = unapprovable(store, skills, *d);
    if (!why.empty()) return "The suggestion can't be applied: " + why + ".";
    const std::string key = supersessionKey(*d);
    std::vector<SkillDelta> revised;
    for (SkillDelta& active : store.searchDeltas(d->baseName, GaiaAgent::learnedSkillScopes(), SkillDelta::kActive)) {
        if (supersessionKey(active) == key) revised.push_back(std::move(active));
    }
    if (!store.approveDelta(id)) return "The suggestion was changed elsewhere and could not be applied.";
    for (const SkillDelta& old : revised) store.supersedeDelta(old.id, id);
    return "";
}

bool SkillLearner::dismiss(MemoryStore& store, const std::string& id) {
    return waiting(store, id) && store.archiveDelta(id);
}

size_t SkillLearner::undoAll(MemoryStore& store, const std::string& skill) {
    size_t n = 0;
    for (const SkillDelta& d : store.searchDeltas(skill, GaiaAgent::learnedSkillScopes(), SkillDelta::kActive)) {
        n += store.archiveDelta(d.id) ? 1 : 0;
    }
    return n;
}

SkillLearner::Outcome SkillLearner::reviewNext(MemoryStore& store, const SkillLibrary& skills,
                                               const Complete& complete, const std::function<bool()>& interrupted,
                                               std::string* detail) {
    LearningItem item;
    {
        std::lock_guard<std::mutex> lock(mu_);
        if (queue_.empty()) return Outcome::Idle;
        item = std::move(queue_.front());
        queue_.pop_front();
    }
    auto say = [&](const std::string& text) {
        if (detail) *detail = text;
    };
    auto backToFront = [&] {
        std::lock_guard<std::mutex> lock(mu_);
        queue_.push_front(item);
        return Outcome::Interrupted;
    };
    auto failed = [&](const std::string& why) {
        say(why);
        if (++item.failures < kMaxFailures) {
            std::lock_guard<std::mutex> lock(mu_);
            queue_.push_back(item);
        }
        return Outcome::Failed;
    };
    auto gone = [&] {
        return (item.stillAllowed && !item.stillAllowed()) || store.eraseCount() != item.eraseCount ||
               store.sessionDeleted(item.sessionId);
    };

    if (interrupted()) return backToFront();
    if (gone()) return Outcome::Dropped;
    if (pending(store).size() >= kMaxPending) {
        say("enough suggestions are already waiting for the user");
        return Outcome::Refused;
    }
    const std::string user = userPrompt(item, store, skills);
    if (user.empty()) return Outcome::Nothing;

    std::optional<std::string> reply;
    try {
        reply = complete(item.modelId, systemPrompt(), user);
    } catch (const std::exception& e) {
        if (interrupted()) return backToFront();
        return failed(e.what());
    }
    if (!reply) return backToFront();

    std::optional<LearningProposal> proposal;
    try {
        proposal = parseReply(*reply);
    } catch (const std::invalid_argument& e) {
        return failed(e.what());
    }
    if (!proposal) return Outcome::Nothing;
    if (gone()) return Outcome::Dropped;

    std::string id;
    const std::string why = stage(item, *proposal, store, skills, &id);
    if (!why.empty()) {
        say(why);
        return Outcome::Refused;
    }
    say(id);
    return Outcome::Suggested;
}

namespace {

long long thisProcess() {
#ifdef _WIN32
    return static_cast<long long>(_getpid());
#else
    return static_cast<long long>(getpid());
#endif
}

bool processIsRunning(long long pid) {
#ifdef _WIN32
    const HANDLE process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, static_cast<DWORD>(pid));
    if (!process) return false;
    DWORD code = 0;
    const bool running = GetExitCodeProcess(process, &code) && code == STILL_ACTIVE;
    CloseHandle(process);
    return running;
#else
    return kill(static_cast<pid_t>(pid), 0) == 0 || errno == EPERM;
#endif
}

constexpr const char* kMarkerPrefix = "gaiacpp-turn-";

fs::path markerFolder() {
    const std::string home = gaiaHome();
    // Under cache/, which `gaia uninstall` already clears.
    return home.empty() ? fs::path() : fs::u8path(home) / "cache" / "gaiacpp-turns";
}

// Said once: every turn would say it again.
void sayOnce(std::atomic<bool>& said, const std::string& what) {
    if (!said.exchange(true)) std::cerr << "gaiacpp: " << what << std::endl;
}

}  // namespace

TurnMarker::TurnMarker() noexcept {
    static std::atomic<bool> said{false};
    try {
        const fs::path folder = markerFolder();
        if (folder.empty()) return;
        static std::atomic<unsigned> serial{0};
        std::error_code ec;
        fs::create_directories(folder, ec);
        const fs::path file =
            folder / (kMarkerPrefix + std::to_string(thisProcess()) + "-" + std::to_string(serial.fetch_add(1)));
        if (std::ofstream(file).put('1')) {
            path_ = file.u8string();
        } else {
            sayOnce(said, "could not write " + file.u8string() +
                              ", so another gaiacpp can't tell this one is mid-turn");
        }
    } catch (const std::exception& e) {
        sayOnce(said, std::string("could not mark this turn for other gaiacpp processes: ") + e.what());
    } catch (...) {
        sayOnce(said, "could not mark this turn for other gaiacpp processes");
    }
}

TurnMarker::~TurnMarker() {
    if (path_.empty()) return;
    std::error_code ec;
    fs::remove(fs::u8path(path_), ec);
}

bool anotherGaiacppIsBusy() noexcept {
    static std::atomic<bool> said{false};
    try {
        const fs::path folder = markerFolder();
        std::error_code ec;
        if (folder.empty() || !fs::is_directory(folder, ec)) return false;
        const long long own = thisProcess();
        bool busy = false;
        std::vector<fs::path> left;
        for (fs::directory_iterator it(folder, ec), end; !ec && it != end; it.increment(ec)) {
            const std::string name = it->path().filename().u8string();
            if (name.rfind(kMarkerPrefix, 0) != 0) continue;
            const std::string rest = name.substr(std::string(kMarkerPrefix).size());
            const size_t dash = rest.find('-');
            if (dash == 0 || dash == std::string::npos ||
                !std::all_of(rest.begin(), rest.begin() + static_cast<std::ptrdiff_t>(dash),
                             [](unsigned char c) { return std::isdigit(c); }) ||
                dash > 18) {
                continue;
            }
            const long long pid = std::stoll(rest.substr(0, dash));
            if (pid == own) continue;
            if (processIsRunning(pid)) busy = true;
            else left.push_back(it->path());
        }
        if (ec) sayOnce(said, "could not read " + folder.u8string() + " to see whether another gaiacpp is mid-turn: " + ec.message());
        // Left by a process that ended mid-turn.
        for (const fs::path& stale : left) fs::remove(stale, ec);
        return busy;
    } catch (const std::exception& e) {
        sayOnce(said, std::string("could not tell whether another gaiacpp is mid-turn: ") + e.what());
    } catch (...) {
        sayOnce(said, "could not tell whether another gaiacpp is mid-turn");
    }
    return false;
}

}  // namespace gaia
