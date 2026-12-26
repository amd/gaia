// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Auto permission mode: which gated calls run unasked, and which ask the person.
// The prompt and the decisions are pinned, with src/gaia/ui/auto_mode.py's, by
// tests/fixtures/auto_mode_cases.json.

#pragma once

#include <functional>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include "gaia/export.h"

namespace gaia {

using json = nlohmann::json;

/// A check that takes longer than this asks the person.
constexpr int kAutoCheckSeconds = 60;

/// What Auto decided. A default one asks: only a rule or a read ALLOW sets `allow`.
struct GAIA_API AutoVerdict {
    bool allow = false;
    std::string reason;  // why the person is asked, one sentence
    std::string code;    // always_asked, too_long, no_model, check_failed, flagged or flagged_blank
    std::string detail;  // what went wrong, for check_failed
    /// The card's auto_reason fields; empty for a call that runs.
    json cardFields() const;
};

/// One gated call, as the host's own checks see it.
struct AutoCall {
    std::string tool;
    json args;
    std::string risk;          // toolRisk(); shown to the model, never decides alone
    bool needsPerson = false;  // only a person may answer this card
    bool editInside = false;   // every file it changes is one "accept edits" would save
};

/// Sends one prompt to the chat's model with a reply budget; throws when it can't.
using AutoAsk = std::function<std::string(const std::string& prompt, int maxTokens)>;

struct AutoContext {
    std::vector<std::string> said;  // the person's own words, oldest first; never tool or page text
    std::vector<std::string> folders;
    AutoAsk ask;                    // null = no model may judge, so what no rule settles asks
    std::function<bool()> stopped;  // ends the check between its two passes
};

/// Decide one call. Never throws: a check that can't finish asks.
GAIA_API AutoVerdict reviewAutoCall(const AutoCall& call, const AutoContext& context);

/// The material the model judges, without the question at its end.
GAIA_API std::string autoPrompt(const AutoCall& call, const AutoContext& context);

/// A command that only waits, for five minutes at most.
GAIA_API bool onlyWaits(const std::string& command);

/// The fixed prompt texts, for the test that compares them with the fixture.
GAIA_API json autoPromptTexts();

}  // namespace gaia
