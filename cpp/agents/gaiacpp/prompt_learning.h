// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <gaia/memory_store.h>

#include <set>
#include <string>
#include <vector>

namespace gaia {

/// Only these parameters of the prompt can change. No message, tool output or
/// free-form model response becomes executable code or a system instruction.
struct PromptCoach {
    enum Signal { Read = 1, Indexed = 2, Delegated = 4, Repeated = 8, Repaired = 16, LookedUp = 32, Prepared = 64, Git = 128,
                  Tabular = 256, Summarized = 512, MissingSource = 1 << 11, FormatRepair = 1 << 12, SkillLoaded = 1 << 13,
                  QuotedHandoff = 1 << 14, ParentReread = 1 << 15, SkillReloaded = 1 << 16,
                  ParentFirst = 1 << 17, AssignmentReview = 1 << 18, LocalFormat = 1 << 19 };

    static bool rejectsPreviousAnswer(const std::string& request);
    static std::string profile(const std::string& request);
    static std::string ruleFor(const std::string& profile);
    static std::string render(const std::string& rule);
    /// Offer constrained word choices during a review. Never echo prompt text or files.
    static json rewriteGuide(const std::string& request);
    static std::string reviewedRule(const std::string& text);
    static bool validText(const PromptVersion& version);
    static bool valid(const PromptVersion& version);
    static PromptVersion pin(const PromptHistory& history);
    static PromptDecision reflect(const PromptHistory& history, const PromptTrial& trial, const std::string& profile);
    /// Strict positive command grammar, independent from fuzzy task classification.
    static std::vector<std::string> requestedReads(const std::string& request);
    static bool allowsPreparation(const std::string& request);
    static std::string requestedSkill(const std::string& request);
    static const json* uniqueLookupHit(const json& found, const json& search, const std::string& request);
    static json requestedLookup(const std::string& request);
    static bool requiresSearchFirst(const std::string& request);
    static std::vector<std::string> requestedAssignments(const std::string& request);
    static bool requestsDiff(const std::string& request);
    /// Return a name only when the tool delivered the whole local source.
    static std::string completeRead(const std::string& folder, const json& args, const json& result);
    /// Only for a failed, authorized read of an explicitly named local file.
    static bool sourceAbsent(const std::string& folder, const std::string& path,
                             const std::vector<std::string>& requested);
    static bool helperNeedsProof(const PromptHistory& history);
    static bool parentRepeatedRead(const PromptHistory& history, int shape);
    static std::string helperBrief(bool repair);
    static std::string outputGuidance(const std::string& request);
    /// Output constraints after verified helper work. Never authorizes a tool call.
    static std::string handoffGuidance(const std::string& request);
    static std::string documentGuidance(const std::string& request);
    /// Optional, local checks for a single presentation rule. No skill text enters the journal.
    static std::string skillFormat(const std::string& request, const std::string& instructions);
    static bool matchesSkillFormat(const std::string& format, const std::string& answer);
    static std::string skillPresentation(const std::string& format, const std::string& answer);
    /// After verified one-step handoffs, bound only a short field-selection reply.
    static int handoffReplyCeiling(const std::string& request, const json& reports);
    /// A conservative check for a clearly incomplete, explicitly counted answer.
    static bool tooFewSentences(const std::string& request, const std::string& answer);
    static std::string formatIssue(const std::string& request, const std::string& answer,
                                   const std::set<std::string>& unmatched = {}, bool afterReview = false);
    /// Compare a draft with the complete, already authorized reads from this turn.
    static std::string evidenceIssue(const std::string& request, const std::string& answer,
                                     const std::vector<std::string>& sources, bool afterReview = false);
    /// Classify an observed result only. It never authorizes preparation.
    static std::string tableSource(const std::string& request);
    static json tableSummary(const std::string& data, char delimiter);
    static json groupRates(const std::string& request, const std::string& data, char delimiter);
    static json compactTotals(const json& summary);
    static bool summaryOnly(const std::string& request, const json& totals);
};

}  // namespace gaia
