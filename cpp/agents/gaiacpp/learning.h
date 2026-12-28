// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Skill learning: while no chat is running, gaiacpp reads what the user typed in
// a finished turn and, when it corrects how a skill should work, stores the
// correction as a suggestion. Nothing a suggestion says reaches the model until
// a person approves it.
//
// The reviewer is given the user's own words and the skill's text, and nothing
// a tool returned: a web page, a file or an email can't become a standing
// instruction by being read in the same chat.

#pragma once

#include <cstdint>
#include <deque>
#include <functional>
#include <mutex>
#include <optional>
#include <string>
#include <vector>

#include <gaia/memory_store.h>
#include <gaia/skill_library.h>

namespace gaia {

/// Recipes carry no user data. File searches always take new arguments from the current turn.
struct Experience {
    /// Bind learned behavior to a specific directory, not a recycled path.
    /// An empty result disables project learning for this turn.
    static std::string workspace(const std::string& folder);
    static std::string topic(const std::string& request);
    static std::string preference(const std::string& request);
    static std::string step(const std::string& name, const json& args);
    static std::vector<std::string> recipe(const std::string& topic, const std::vector<std::string>& recent);
    static bool addStep(std::vector<std::string>& steps, const std::string& step, int& redundant);
    static bool requestsFileLookup(const std::string& request);
    static bool canBundle(const std::vector<std::string>& steps);
    static std::string guidance(const std::vector<std::string>& steps, bool duplicate, bool bundle);
    static std::string format(const std::vector<std::string>& steps);
    static std::string styleHint(const std::string& preference);
    /// Compare against the faster direct trace. Never treat missing token metrics as savings.
    static bool worthBundling(const std::vector<TurnExperience>& traces);
};

/// One finished chat turn waiting to be read for a skill correction.
struct LearningItem {
    std::string sessionId;
    std::string userMessage;          // what the user typed, and nothing else
    std::vector<std::string> skills;  // skills whose instructions this chat was given
    std::string modelId;              // the chat's model, which reads it
    std::int64_t eraseCount = 0;      // the store's erase counter as the turn began
    // Asked again just before the review: false once the chat's memory was switched off or private. Unset = yes.
    std::function<bool()> stillAllowed;
    int failures = 0;
};

/// What the reviewing model proposed for one turn.
struct LearningProposal {
    std::string skill;
    std::string section;
    std::string replaces;
    std::string correctedText;
    bool wholeSection = false;  // Only an explicit tool call may request this, never an idle review.
};

class SkillLearner {
public:
    /// One model reply to a system and a user message. Throws when the request
    /// fails; returns std::nullopt when a chat turn ended it early.
    using Complete = std::function<std::optional<std::string>(const std::string& modelId, const std::string& system,
                                                              const std::string& user)>;

    enum class Outcome {
        Idle,         // nothing was waiting
        Nothing,      // read, and it was not a correction
        Suggested,    // a suggestion was stored for the user to approve
        Refused,      // the model proposed something that must not be stored
        Interrupted,  // a chat started: the turn went back to the front of the queue
        Failed,       // the model could not be reached or did not answer in the asked shape
        Dropped,      // memory was erased, or the chat deleted or made private, since the turn ended
    };

    static constexpr size_t kMaxQueued = 20;
    static constexpr size_t kMaxMessageChars = 4000;
    static constexpr size_t kMaxSkillBytes = 16000;
    static constexpr size_t kMaxPending = 20;
    static constexpr int kMaxFailures = 2;
    /// Single-line snippet limit. Section rewrites use the skill overlay payload limit.
    static constexpr size_t kMaxShownChars = 300;

    /// Whether GAIA_LEARNING turns learning on ("1", "true", "yes", "on").
    static bool enabledByEnvironment();

    /// The skills a suggestion may be about: the ones GAIA installed, under the agent
    /// and in the user's GAIA folder. A project's own .claude skills are not learned on.
    static SkillLibrary library();
    static bool learnable(const std::string& rootLabel);

    /// Queues a turn; the oldest waiting one is dropped past kMaxQueued. A turn
    /// with no skill in play, or a message too long to be a correction, is not queued.
    void enqueue(LearningItem item);
    size_t queued() const;

    /// Reads the oldest queued turn. `store` and `skills` are opened by the caller for this one review.
    Outcome reviewNext(MemoryStore& store, const SkillLibrary& skills, const Complete& complete,
                       const std::function<bool()>& interrupted, std::string* detail = nullptr);

    static std::string systemPrompt();
    /// The turn and its skills as the reviewing model sees them; "" when none of the skills can be read.
    static std::string userPrompt(const LearningItem& item, MemoryStore& store, const SkillLibrary& skills);

    /// The proposal in a model reply: nullopt for "not a correction". Throws
    /// std::invalid_argument when the reply is not the asked JSON.
    static std::optional<LearningProposal> parseReply(const std::string& reply);

    /// Stores `proposal` as a staged change, or says why it must not be stored.
    /// Returns the new row's id in `id`; "" from the function means stored.
    static std::string stage(const LearningItem& item, const LearningProposal& proposal, MemoryStore& store,
                             const SkillLibrary& skills, std::string* id = nullptr);

    /// The suggestions made here that still wait for the user, oldest first. One whose
    /// chat was deleted, or made before memory was erased, is deleted and left out.
    static std::vector<SkillDelta> pending(MemoryStore& store);

    /// The approval card for suggestion `id`, on one line: exactly what approving it
    /// changes, or why it can't be applied. "" when no such suggestion is waiting.
    static std::string describe(MemoryStore& store, const SkillLibrary& skills, const std::string& id);

    /// Makes a waiting suggestion take effect, retiring the correction it revises.
    /// `shownCard` is describe() as the person saw it: when the card would read
    /// differently now, nothing is applied. Returns "" when applied, else why not.
    static std::string approve(MemoryStore& store, const SkillLibrary& skills, const std::string& id,
                               const std::string& shownCard);

    /// Throws a waiting suggestion away, text and all. false when none is waiting under `id`.
    static bool dismiss(MemoryStore& store, const std::string& id);

    /// Stops every learned change to `skill` applying; rows are kept. Returns how many.
    static size_t undoAll(MemoryStore& store, const std::string& skill);

    /// Words in `correctedText` that neither the user nor the section has. Text the user handed over
    /// (a long quote, labelled updates, a transcript) is not the user's; a word counts in any of its
    /// common English forms, and one way of saying no stands for another where both negate the same word.
    static std::vector<std::string> wordsFromNowhere(const std::string& correctedText, const std::string& userMessage,
                                                     const std::string& sectionText);

    /// `text` as a card shows it: on one line, with only characters that are drawn where they stand.
    static std::string onCard(const std::string& text);

private:
    Outcome reviewItem(LearningItem& item, MemoryStore& store, const SkillLibrary& skills, const Complete& complete,
                       const std::function<bool()>& interrupted, std::string* detail);

    mutable std::mutex mu_;
    std::deque<LearningItem> queue_;
};

/// Held by a gaiacpp process while a chat turn has the model, so another gaiacpp
/// sharing this GAIA folder does not start an idle review against the same model server.
class TurnMarker {
public:
    TurnMarker() noexcept;
    ~TurnMarker();
    TurnMarker(const TurnMarker&) = delete;
    TurnMarker& operator=(const TurnMarker&) = delete;

private:
    std::string path_;
    std::intptr_t handle_ = -1;  // the open marker: the system lets go of it when the process ends
};

/// Whether another gaiacpp process sharing this GAIA folder is mid-turn. A marker
/// no process holds any more is removed and not counted.
bool anotherGaiacppIsBusy() noexcept;
/// The same, as the process with id `self` would see it.
bool gaiacppBusyOtherThan(long long self) noexcept;

}  // namespace gaia
