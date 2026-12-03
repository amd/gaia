// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The unattended check before finishing (gaiacpp -p), in stages: a requirement checklist the
// model keeps in a file, the either/or choices it weighed while working (read from its own
// reasoning), and what a fresh check of its final diff found.
//
// In DeepSWE v1.1, 12 of 19 failed tasks had the passing reading in the model's own reasoning
// and dropped it "to keep it simple". One long check message also made the model think past
// its reply limit before it wrote anything (cliffy, effect, expr).

#pragma once

#include <cstddef>
#include <string>
#include <vector>

#include "gaia/export.h"

namespace gaia {

/// How many weighed choices the check replays: enough for the few that decide a task, few enough
/// that musing doesn't fill the note.
inline constexpr size_t kReplayedChoices = 8;

/// A moment in the model's reasoning where it weighed two readings or settled one by taste.
struct DecisionPoint {
    int step = 0;      // the agent step whose reply held it
    std::string text;  // the sentence, clipped
    int score = 0;     // how plainly it is a choice: higher is plainer
};

/// Collects decision points from reasoning and answer text as it streams. Only the matching
/// sentences are kept, so a long run costs a few KB.
class GAIA_API DecisionLedger {
public:
    /// The step that the text fed next belongs to. Ends the sentence in progress.
    void setStep(int step);
    /// A piece of streamed text; sentences are read as they end.
    void feed(const std::string& piece);
    /// Reads the sentence in progress (the reply ended).
    void flush();
    void clear();

    const std::vector<DecisionPoint>& points() const { return points_; }

    /// Points to replay, at most `maxItems`: the plainest first (the later of equals), at most
    /// two from one step, then in step order.
    std::vector<DecisionPoint> forReplay(size_t maxItems) const;

    /// How plainly one sentence is a choice between readings, or one settled by taste (0 = not one).
    static int score(const std::string& sentence);

    /// The most points kept; later ones replace the weakest, or the earliest of the weakest.
    static constexpr size_t kMaxPoints = 60;

private:
    void consider(const std::string& sentence);
    void keep(DecisionPoint point);

    int step_ = 0;
    std::string pending_;
    std::vector<DecisionPoint> points_;
    // The last few sentences of this step: a question is often settled a sentence or four later
    // ("Should we show the error? The requirement doesn't mention it. Let me not.").
    void considerSentence(const std::string& sentence);
    std::vector<std::string> recent_;
};

/// The part of the check that replays the ledger's choices. "" when there is nothing to replay.
GAIA_API std::string decisionReplayNote(const std::vector<DecisionPoint>& points);

/// One requirement line of the checklist file: `R3 | "quote" | test: name | status: pass`.
struct ChecklistItem {
    std::string id;      // "R3"
    std::string line;    // the whole line, clipped
    std::string test;    // what tests it ("" when none named)
    std::string status;  // lower-cased: pass, fail, untested, ... ("" when none)
};

GAIA_API std::vector<ChecklistItem> parseChecklist(const std::string& text);

/// What the checklist still lacks: items with no test or no passing status. "" when every
/// item has both. `missing` = the file was not written or holds no item.
GAIA_API std::string checklistGaps(const std::vector<ChecklistItem>& items, const std::string& path);

/// Stage 1: requirements into the checklist at `checklistPath` ("" = in the reply), each tested;
/// then the choices the reasoning weighed, if any, and the rules for open choices.
GAIA_API std::string requirementsCheckNote(const std::string& checklistPath,
                                           const std::vector<DecisionPoint>& choices = {});

/// The rules for choices the task leaves open.
GAIA_API std::string openChoiceRules();

}  // namespace gaia
