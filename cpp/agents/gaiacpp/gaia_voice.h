// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// GAIA's voice and honesty floor, from the same gaia-voice SKILL.md the Python
// agent loads always-on. The file is compiled in, so every gaiacpp has it.

#pragma once

#include <string>

namespace gaia {

/// The gaia-voice SKILL.md exactly as it was at build time.
std::string gaiaVoiceSkillFile();

/// The rules as gaiacpp's system prompt carries them: the file's body without
/// its front matter. Two lines that name Python-only capabilities are adapted:
/// the `document-extract` skill gaiacpp does not have, and the `list_skills`
/// rule, kept only while `skillTools` is true. Throws std::runtime_error when
/// the file no longer has the shape this expects.
std::string gaiaVoicePrompt(bool skillTools);

/// The same, from a given SKILL.md text, for tests.
std::string gaiaVoicePromptFrom(const std::string& file, bool skillTools);

/// What a voice turn adds to its turn context: a short <spoken> lead to read aloud and a status
/// line before each tool call.
const std::string& voiceTurnNote();

} // namespace gaia
