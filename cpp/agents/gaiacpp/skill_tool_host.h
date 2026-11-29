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

/// What `command --probe` must print for the command to count (tests).
bool isSkillToolHostProbe(const std::string& output);

/// The MCP server entry that starts the host for the skill in `skillDir`, with
/// its tools held to `allowDirs`.
json skillToolHostConfig(const std::string& command, const std::string& skillDir,
                         const std::vector<std::string>& allowDirs, bool privateChat = false);

/// The MCP server name for a skill's host ("skill-rss-digest").
std::string skillToolHostServer(const std::string& skill);

/// The name a hosted tool is registered under ("mcp_skill-rss-digest_fetch_rss").
std::string skillToolHostToolName(const std::string& skill, const std::string& tool);

/// What running a hosted tool is called on an approval card ("Run fetch_rss from the rss-digest
/// skill"), or "" for a tool that is not a skill's hosted tool.
std::string skillToolHostLabel(const std::string& registeredName);

} // namespace gaia
