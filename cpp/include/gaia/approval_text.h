// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The words a person reads about a tool call: the approval card, the "always"
// label, and the one-line narration and preview of a call and its result.
// Shared by JsonEventOutputHandler, `gaiacpp --stdio` and the gaiacpp sidecar.

#pragma once

#include <string>
#include <utility>

#include <nlohmann/json.hpp>

#include "gaia/export.h"
#include "gaia/visible_text.h"  // visible(), Shown

namespace gaia {

using json = nlohmann::json;

/// The action name of a prompt to let a path in: its card has no `risk` and no "always".
constexpr const char* kPathAccessPrompt = "allow_path_access";

/// The action name of one prompt for several new files in one folder: `{"folder", "files": [{"path",
/// "content", "append"?, "new_line"?}]}`. Its own name, so a client that can't list them shows them raw.
constexpr const char* kWriteFilesPrompt = "write_files";

/// The card a skill's step waits on when its service signed the person out: {"skill"}.
constexpr const char* kSkillSignInPrompt = "skill_sign_in";

/// The call an approval card names. A skill tool that said what its card shows is named as its own
/// (`calendar/create_calendar_event`), with those arguments; any other call is named as it is.
struct CardCall {
    std::string tool;
    json args;
};
GAIA_API CardCall cardCall(const std::string& tool, const json& args);

/// The file a call would save, or "" where its paths name only what it reads.
GAIA_API std::string savedFileOf(const CardCall& call);

/// The body of an approval card: what the call will do, with no tool name or JSON,
/// and `shellNote` (see JsonEventOptions::shellNote) under a command.
GAIA_API std::string approvalSummary(const std::string& tool, const json& args,
                                     const std::string& shellNote = "");

/// The card's body with nothing cut, for a card's `full_summary`: the terminal UI shows this copy
/// and asks for it to be read to the end. "" when approvalSummary() cut nothing. Notes are not in it.
GAIA_API std::string approvalFullSummary(const std::string& tool, const json& args);

/// Short and expanded file approval text for HTTP. A chat may have a different
/// working folder from the server, so never open the target for a preview.
GAIA_API std::pair<std::string, std::string> fileApprovalText(const std::string& tool, const json& args);

/// The Agent UI card's question for a web_fetch that hands another site's address on
/// (WebTools::forwardedUrl): what goes where, with both one line each.
GAIA_API std::string forwardingQuestion(const json& args);

/// The card's risk line for a fetch that hands another address to a site; "" for a plain read.
/// The Agent UI matches this wording (riskNote.ts) to show it in the user's language.
GAIA_API std::string forwardingNote(const std::string& url);

/// A card's `risk`: execute, read or write.
GAIA_API std::string toolRisk(const std::string& tool);

/// What an "always" answer covers, as a card's `always_scope` says it, from its grant key.
GAIA_API std::string grantLabel(const std::string& key);

/// The same for an "always" that covers only the exact call on the card.
GAIA_API std::string exactAnswerLabel(const std::string& tool, const json& args);

/// The one-line `narration` of a tool_call event, "" for a tool with none.
GAIA_API std::string toolNarration(const std::string& tool, const json& args);

/// The `preview` of a tool_result event: one plain line on what the call did.
GAIA_API std::string toolResultPreview(const std::string& tool, const json& result);

} // namespace gaia
