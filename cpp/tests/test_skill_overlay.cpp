// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <gaia/skill_overlay.h>

#include <fstream>
#include <string>

using namespace gaia;

namespace {

// Written by tests/unit/test_cpp_skill_overlay_fixture.py from the Python overlay.
json pythonCases() {
    const std::string path = std::string(GAIA_REPO_FIXTURES_DIR) + "/skill_overlay_cases.json";
    std::ifstream in(path, std::ios::binary);
    if (!in) throw std::runtime_error("cannot read " + path);
    return json::parse(in);
}

SkillDelta fromRow(const json& row) {
    SkillDelta d;
    d.id = row.value("id", "");
    d.baseName = row.value("base_name", "");
    d.scope = row.value("scope", "");
    d.kind = row.value("kind", "");
    d.anchorSection = row.value("anchor_section", "");
    d.anchorDigest = row.value("anchor_digest", "");
    d.payload = row.value("payload", json::object());
    d.provenance = row.value("provenance", json::object());
    d.status = row.value("status", "");
    d.supersededBy = row["superseded_by"].is_string() ? row["superseded_by"].get<std::string>() : "";
    d.createdAt = row.value("created_at", "");
    return d;
}

const char* kSkill =
    "Intro line.\n\n## Brief shape\n\nOpen with three items, then\nlist the rest.\n\n## Commands\n\n"
    "Run `gh issue list --limit 20`.\n";

}  // namespace

TEST(SkillOverlayParity, SectionsMatchThePythonParser) {
    const json cases = pythonCases()["sections"];
    for (const auto& c : cases) {
        const std::string body = c["body"].get<std::string>();
        const auto sections = parseSkillSections(body);
        ASSERT_EQ(sections.size(), c["sections"].size()) << body;
        for (size_t i = 0; i < sections.size(); ++i) {
            const json& want = c["sections"][i];
            EXPECT_EQ(sections[i].slug, want["slug"].get<std::string>()) << body;
            EXPECT_EQ(sections[i].level, want["level"].get<int>()) << body;
            EXPECT_EQ(sections[i].heading, want["heading"].get<std::string>()) << body;
            EXPECT_EQ(sections[i].text, want["text"].get<std::string>()) << body;
            EXPECT_EQ(sections[i].digest(), want["digest"].get<std::string>()) << body;
        }
    }
}

TEST(SkillOverlayParity, DigestsMatchPythonAtEveryPaddingBoundary) {
    const json cases = pythonCases()["digests"];
    ASSERT_GE(cases.size(), 12u);
    for (const auto& c : cases) {
        const std::string text = c["text"].get<std::string>();
        EXPECT_EQ(sectionDigest(text), c["digest"].get<std::string>()) << text.size() << " bytes";
    }
}

TEST(SkillOverlayParity, SlugsMatchThePythonSlugger) {
    const json cases = pythonCases()["slugs"];
    for (const auto& c : cases) {
        EXPECT_EQ(slugifyHeading(c["heading"].get<std::string>()), c["slug"].get<std::string>())
            << c["heading"].get<std::string>();
    }
}

TEST(SkillOverlayParity, SnippetSpansMatchThePythonMatcher) {
    const json cases = pythonCases()["snippets"];
    for (const auto& c : cases) {
        const auto spans = findSnippetSpans(c["text"].get<std::string>(), c["snippet"].get<std::string>());
        json got = json::array();
        for (const auto& s : spans) got.push_back({s.first, s.second});
        EXPECT_EQ(got, c["spans"]) << c.dump();
    }
}

TEST(SkillOverlayParity, ResolvedBodiesMatchThePythonResolver) {
    const json cases = pythonCases()["resolve"];
    ASSERT_GE(cases.size(), 10u);
    for (const auto& c : cases) {
        std::vector<SkillDelta> deltas;
        for (const auto& row : c["rows"]) deltas.push_back(fromRow(row));
        const ResolvedSkill r = resolveSkillBody(c["body"].get<std::string>(), deltas);
        const std::string name = c["name"].get<std::string>();
        EXPECT_EQ(r.body, c["resolved"].get<std::string>()) << name;
        EXPECT_EQ(json(r.applied), c["applied"]) << name;
        json notes = json::array();
        for (const auto& n : r.notes) notes.push_back({n.deltaId, n.section, n.outcome});
        EXPECT_EQ(notes, c["notes"]) << name;
    }
}

TEST(SkillOverlay, ParsingIsLossless) {
    EXPECT_EQ(renderSkillSections(parseSkillSections(kSkill)), kSkill);
    const std::string windows = "Intro\r\n\r\n## One\r\n\r\n```\r\n# not a heading\r\n```\r\n## Two\r\n";
    EXPECT_EQ(renderSkillSections(parseSkillSections(windows)), windows);
    EXPECT_EQ(parseSkillSections(windows).size(), 3u);
}

TEST(SkillOverlay, ABrokenByteIsNeverReadAsABlank) {
    // 0x85 and 0xA0 alone are not characters; as code points they would be blanks.
    EXPECT_TRUE(findSnippetSpans("a\x85" "b", "a b").empty());
    EXPECT_TRUE(findSnippetSpans("a\xA0" "b", "a b").empty());
    EXPECT_EQ(parseSkillSections("\xA0\n# H\n").size(), 2u);
}

TEST(SkillOverlay, AMalformedRowNeverThrowsAndNeverApplies) {
    SkillDelta d;
    d.id = "d1";
    d.kind = SkillDelta::kReplaceSection;
    d.anchorSection = "commands";
    d.anchorDigest = parseSkillSections(kSkill)[2].digest();
    d.payload = json::array({1, 2});
    d.status = SkillDelta::kActive;
    ResolvedSkill r;
    EXPECT_NO_THROW(r = resolveSkillBody(kSkill, {d}));
    EXPECT_EQ(r.body, kSkill);
    d.payload = {{"body", json::array({"not", "text"})}};
    EXPECT_NO_THROW(r = resolveSkillBody(kSkill, {d}));
    EXPECT_EQ(r.body, kSkill);
    EXPECT_TRUE(r.applied.empty());
}
