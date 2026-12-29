// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// gaia/utf8.h: character boundaries, clipping and sequence validation.

#include <gtest/gtest.h>

#include <cstdint>
#include <random>
#include <string>

#include <gaia/utf8.h>

using namespace gaia;

namespace {

// A decoder written the long way round, to check utf8SequenceLength against:
// decode by the lead byte's length, then refuse what Unicode doesn't allow.
size_t referenceLength(const std::string& s, size_t i) {
    const auto byte = [&](size_t k) { return static_cast<uint32_t>(static_cast<unsigned char>(s[k])); };
    const uint32_t lead = byte(i);
    if (lead < 0x80) return 1;
    const size_t len = (lead >> 5) == 0x6 ? 2 : (lead >> 4) == 0xE ? 3 : (lead >> 3) == 0x1E ? 4 : 0;
    if (len == 0 || i + len > s.size()) return 0;
    uint32_t cp = lead & (0xFFu >> (len + 1));
    for (size_t k = 1; k < len; ++k) {
        if ((byte(i + k) >> 6) != 0x2) return 0;
        cp = (cp << 6) | (byte(i + k) & 0x3F);
    }
    const uint32_t smallest = len == 2 ? 0x80 : len == 3 ? 0x800 : 0x10000;
    if (cp < smallest || cp > 0x10FFFF || (cp >= 0xD800 && cp <= 0xDFFF)) return 0;
    return len;
}

bool wellFormed(const std::string& s) {
    for (size_t i = 0; i < s.size();) {
        const size_t len = utf8SequenceLength(s, i);
        if (len == 0) return false;
        i += len;
    }
    return true;
}

const std::string kEuro = "\xE2\x82\xAC";       // U+20AC, three bytes
const std::string kFace = "\xF0\x9F\x98\x80";   // U+1F600, four bytes

}  // namespace

TEST(Utf8, BoundaryMovesBackToTheStartOfACharacter) {
    const std::string s = "a" + kEuro + kFace;
    EXPECT_EQ(utf8Boundary(s, 0), 0u);
    EXPECT_EQ(utf8Boundary(s, 1), 1u);
    EXPECT_EQ(utf8Boundary(s, 2), 1u);
    EXPECT_EQ(utf8Boundary(s, 3), 1u);
    EXPECT_EQ(utf8Boundary(s, 4), 4u);
    EXPECT_EQ(utf8Boundary(s, 7), 4u);
    EXPECT_EQ(utf8Boundary(s, 8), 8u);
    EXPECT_EQ(utf8Boundary(s, 500), 8u);
    EXPECT_EQ(utf8Boundary("", 0), 0u);
    EXPECT_EQ(utf8Boundary("\x80\x80\x80", 2), 0u) << "only continuation bytes: back to the start";
}

TEST(Utf8, ClipNeverSplitsACharacter) {
    const std::string s = "ab" + kEuro + "c";
    EXPECT_EQ(utf8Clip(s, 100), s);
    EXPECT_EQ(utf8Clip(s, s.size()), s);
    EXPECT_EQ(utf8Clip(s, 5), "ab" + kEuro);
    EXPECT_EQ(utf8Clip(s, 4), "ab");
    EXPECT_EQ(utf8Clip(s, 3), "ab");
    EXPECT_EQ(utf8Clip(s, 2), "ab");
    EXPECT_EQ(utf8Clip(s, 0), "");
    EXPECT_EQ(utf8Clip(kFace, 3), "");
}

TEST(Utf8, SequenceLengthAcceptsOnlyWellFormedSequences) {
    EXPECT_EQ(utf8SequenceLength("a", 0), 1u);
    EXPECT_EQ(utf8SequenceLength("\xC3\xA9", 0), 2u);
    EXPECT_EQ(utf8SequenceLength(kEuro, 0), 3u);
    EXPECT_EQ(utf8SequenceLength(kFace, 0), 4u);
    EXPECT_EQ(utf8SequenceLength("\xF4\x8F\xBF\xBF", 0), 4u) << "U+10FFFF, the last code point";

    EXPECT_EQ(utf8SequenceLength("", 0), 0u);
    EXPECT_EQ(utf8SequenceLength("a", 5), 0u);
    EXPECT_EQ(utf8SequenceLength("\x80", 0), 0u) << "a continuation byte alone";
    EXPECT_EQ(utf8SequenceLength("\xC0\xAF", 0), 0u) << "overlong '/'";
    EXPECT_EQ(utf8SequenceLength("\xE0\x80\xAF", 0), 0u) << "overlong, three bytes";
    EXPECT_EQ(utf8SequenceLength("\xF0\x80\x80\xAF", 0), 0u) << "overlong, four bytes";
    EXPECT_EQ(utf8SequenceLength("\xED\xA0\x80", 0), 0u) << "a surrogate";
    EXPECT_EQ(utf8SequenceLength("\xF4\x90\x80\x80", 0), 0u) << "past U+10FFFF";
    EXPECT_EQ(utf8SequenceLength("\xF8\x88\x80\x80\x80", 0), 0u) << "a five-byte form";
    EXPECT_EQ(utf8SequenceLength("\xFF", 0), 0u);
    EXPECT_EQ(utf8SequenceLength(kEuro.substr(0, 2), 0), 0u) << "cut short";
    EXPECT_EQ(utf8SequenceLength("\xE2\x28\xA1", 0), 0u) << "a bad continuation";
}

TEST(Utf8Fuzz, SequenceLengthAgreesWithAReferenceDecoderOnRandomBytes) {
    std::mt19937 rng(20261203);
    for (int round = 0; round < 20000; ++round) {
        std::string s(1 + rng() % 6, '\0');
        // Half the time start from a plausible lead byte, so multi-byte paths are reached often.
        for (char& ch : s) ch = static_cast<char>(rng() % 256);
        if (rng() % 2) s[0] = static_cast<char>(0xC0 + rng() % 0x38);
        if (rng() % 2) {
            for (size_t k = 1; k < s.size(); ++k) s[k] = static_cast<char>(0x80 + rng() % 0x40);
        }
        ASSERT_EQ(utf8SequenceLength(s, 0), referenceLength(s, 0)) << "round " << round;
    }
}

TEST(Utf8Fuzz, ClippedWellFormedTextStaysWellFormedAndLosesAtMostOneCharacter) {
    std::mt19937 rng(7);
    const std::string pieces[] = {"x", "\xC3\xA9", kEuro, kFace};
    for (int round = 0; round < 5000; ++round) {
        std::string s;
        const int n = static_cast<int>(rng() % 40);
        for (int k = 0; k < n; ++k) s += pieces[rng() % 4];
        const size_t max = rng() % (s.size() + 3);
        const std::string cut = utf8Clip(s, max);
        ASSERT_LE(cut.size(), max) << round;
        ASSERT_EQ(s.compare(0, cut.size(), cut), 0) << round;
        ASSERT_TRUE(wellFormed(cut)) << round;
        if (s.size() > max) ASSERT_GT(cut.size() + 4, max) << "more than one character was dropped, round " << round;
    }
}

TEST(Utf8Ends, KeepsBothEndsWholeInEveryScript) {
    const std::string note = " [cut] ";
    for (const std::string word : {"Straßenbahnhöfe ", "الريحان ", "🌿👩‍🌾 ", "盆栽", "a"}) {
        std::string paste;
        for (int i = 0; i < 4000; ++i) paste += word;
        const std::string s = "FIRST " + paste + " LAST";
        const std::string cut = utf8Ends(s, 1500, note);
        const size_t at = cut.find(note);
        ASSERT_NE(at, std::string::npos) << word;
        EXPECT_TRUE(wellFormed(cut)) << word;
        EXPECT_EQ(cut.substr(0, 6), "FIRST ") << word;
        EXPECT_EQ(cut.substr(cut.size() - 5), " LAST") << word;
        EXPECT_EQ(s.compare(0, at, cut, 0, at), 0) << word;
        EXPECT_LE(at, 1500u * 4) << word;
        // Where the text has spaces, whole words are kept, so a joined emoji stays joined.
        if (word.back() == ' ') EXPECT_EQ(cut.compare(at + note.size(), word.size(), word), 0) << word;
    }
}

TEST(Utf8Ends, LeavesAShorterTextAlone) {
    std::string s;
    for (int i = 0; i < 3000; ++i) s += "ß";
    EXPECT_EQ(utf8Ends(s, 1500, "[cut]"), s);
    EXPECT_NE(utf8Ends(s + "ß", 1500, "[cut]"), s + "ß");
    EXPECT_EQ(utf8Ends("", 1500, "[cut]"), "");
}
