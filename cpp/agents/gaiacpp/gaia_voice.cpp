// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia_voice.h"

#include <stdexcept>
#include <vector>

namespace gaia {

namespace {

const char* const kSource = "hub/agents/gaia/python/gaiapy/skills/gaia-voice/SKILL.md";

// gaiacpp has no document-extract skill; the rule it carries stays, minus the skill.
const char* const kDocumentExtract =
    "- When the user requests every item from a document, read the whole document,\n"
    "  not search passages; a summary is not an exhaustive inventory.\n";

[[noreturn]] void malformed(const std::string& why) {
    throw std::runtime_error(std::string("The GAIA voice rules in ") + kSource + " " + why +
                             ". Update gaiacpp's reading of them in cpp/agents/gaiacpp/gaia_voice.cpp.");
}

// A bullet and its indented continuation lines are one block; any other line is its own.
std::vector<std::string> blocks(const std::string& body) {
    std::vector<std::string> out;
    std::size_t pos = 0;
    while (pos < body.size()) {
        std::size_t end = body.find('\n', pos);
        end = end == std::string::npos ? body.size() : end + 1;
        const std::string line = body.substr(pos, end - pos);
        const bool continues = line.rfind("  ", 0) == 0 && !out.empty() && out.back().rfind("- ", 0) == 0;
        if (continues) {
            out.back() += line;
        } else {
            out.push_back(line);
        }
        pos = end;
    }
    return out;
}

std::size_t theBulletNaming(const std::vector<std::string>& parts, const std::string& name) {
    std::size_t found = parts.size();
    for (std::size_t i = 0; i < parts.size(); ++i) {
        if (parts[i].rfind("- ", 0) != 0 || parts[i].find(name) == std::string::npos) continue;
        if (found != parts.size()) malformed("have more than one rule naming " + name);
        found = i;
    }
    if (found == parts.size()) malformed("no longer have the rule naming " + name);
    return found;
}

} // namespace

std::string gaiaVoicePromptFrom(const std::string& file, bool skillTools) {
    std::string text;
    text.reserve(file.size());
    for (char c : file) {
        if (c != '\r') text += c;
    }
    if (text.rfind("---\n", 0) != 0) malformed("do not start with front matter");
    const std::size_t close = text.find("\n---\n", 3);
    if (close == std::string::npos) malformed("have front matter that never ends");
    std::string body = text.substr(close + 5);
    body.erase(0, body.find_first_not_of('\n'));
    body.erase(body.find_last_not_of(" \n") + 1);
    if (body.empty()) malformed("have no body");
    body += '\n';

    std::vector<std::string> parts = blocks(body);
    parts[theBulletNaming(parts, "`document-extract`")] = kDocumentExtract;
    const std::size_t listSkills = theBulletNaming(parts, "`list_skills`");
    if (!skillTools) parts.erase(parts.begin() + static_cast<std::ptrdiff_t>(listSkills));

    std::string out;
    for (const auto& part : parts) out += part;
    out.erase(out.find_last_not_of('\n') + 1);
    return out;
}

std::string gaiaVoicePrompt(bool skillTools) {
    static const std::string withSkills = gaiaVoicePromptFrom(gaiaVoiceSkillFile(), true);
    static const std::string withoutSkills = gaiaVoicePromptFrom(gaiaVoiceSkillFile(), false);
    return skillTools ? withSkills : withoutSkills;
}

} // namespace gaia
