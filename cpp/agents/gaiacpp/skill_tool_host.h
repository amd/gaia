// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Running a skill's own tools. A skill may ship tools as Python (tools.py),
// which this agent cannot import. The GAIA command line can serve them:
// `gaia skill tool-host --skill-dir <dir>` loads the skill exactly as the
// Python agent does and answers as an MCP server on stdio. This agent starts
// one per loaded skill and connects to it like any other MCP server, so the
// tools arrive with their schemas, their approval cards and their wording.

#pragma once

#include <map>
#include <string>
#include <vector>

#include "gaia/types.h"

namespace gaia {

/// The GAIA command that can host skill tools, or "" when there is none: no
/// `gaia` on PATH, one too old to have `skill tool-host`, or GAIA_SKILL_HOST=0.
/// GAIA_SKILL_HOST names the command to use instead of the one on PATH.
/// Looked up and probed once per process.
std::string skillToolHostCommand();

/// Why skillToolHostCommand() is empty, as a sentence with what to do about it.
std::string skillToolHostProblem();

/// The longest one call to a hosted tool may take, in seconds: a skill may run a program
/// (a document conversion) for up to 15 minutes.
constexpr int kSkillToolCallSeconds = 930;

/// The Python agent's own tool sets the command can serve, with the tools each brings
/// ({"email": ["list_inbox", ...]}): what `command skill tool-host --list-tool-sets` prints.
/// Empty when there is no command or it serves none. Asked once per process.
const std::map<std::string, std::vector<std::string>>& skillToolHostSets();

/// That listing read from the command's output (tests); empty for anything but the JSON it prints.
std::map<std::string, std::vector<std::string>> parseToolSets(const std::string& output);

/// The MCP server entry that starts the host for one tool set.
json toolSetHostConfig(const std::string& command, const std::string& set,
                       const std::vector<std::string>& allowDirs, bool privateChat = false, bool webOff = false,
                       const std::string& model = "");

/// Why GAIA's local voice isn't offered on `platform` ("darwin", "win32", "linux"; "" = this PC), "" where it is.
/// Mirrors gaia.config.speech_output_unproven_reason.
std::string speechUnprovenReason(const std::string& platform = "");

/// The system-prompt block that says speech output is off on this PC; "" where the voice is offered.
/// Mirrors gaia.agents.base.model_features.platform_withheld_prompt.
std::string noSpeechPrompt(const std::string& platform = "");

/// Where under GAIA's home this set saves what it makes ("transcripts"), or "" for a set that
/// saves nothing there.
std::string toolSetOutputFolder(const std::string& set);

/// Whether every tool of this set goes online (web, mail): not served with the web off.
bool toolSetGoesOnline(const std::string& set);

/// Whether the Python agent withholds this set's tools from a compact model (mail, images).
bool toolSetWithheldWhenCompact(const std::string& set);

/// The MCP server name for a tool set's host ("gaia-email"), and the name one of its tools
/// is registered under ("mcp_gaia-email_list_inbox").
std::string toolSetServer(const std::string& set);
std::string toolSetToolName(const std::string& set, const std::string& tool);

/// What `command --probe` must print for the command to count (tests).
bool isSkillToolHostProbe(const std::string& output);

/// The MCP server entry that starts the host for the skill in `skillDir`, with
/// its tools held to `allowDirs`.
json skillToolHostConfig(const std::string& command, const std::string& skillDir,
                         const std::vector<std::string>& allowDirs, bool privateChat = false, bool webOff = false,
                         const std::string& model = "");

/// The MCP server name for a skill's host ("skill-rss-digest").
std::string skillToolHostServer(const std::string& skill);

/// The name a hosted tool is registered under ("mcp_skill-rss-digest_fetch_rss").
std::string skillToolHostToolName(const std::string& skill, const std::string& tool);

/// The tool behind a served name ("mcp_gaia-email_list_inbox" -> "list_inbox") given the sets
/// that are served, or "" for any other name.
std::string toolSetToolOf(const std::map<std::string, std::vector<std::string>>& sets, const std::string& registeredName);

/// A hosted tool's result as the tool itself returned it. The host sends it in MCP's envelope
/// ({"content": [{"type": "text", "text": "<json>"}]}); handed on like that, the model reads
/// JSON inside a string and the apps can't find the fields they draw from (a saved image's
/// path). A result that is not the host's shape comes back unchanged.
json hostedToolResult(const json& result);

/// What running a hosted tool is called on an approval card ("Run fetch_rss from the rss-digest
/// skill"), or "" for a tool that is not a skill's hosted tool.
std::string skillToolHostLabel(const std::string& registeredName);

} // namespace gaia
